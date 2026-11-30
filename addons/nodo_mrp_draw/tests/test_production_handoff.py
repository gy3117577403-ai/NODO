from io import BytesIO
from zipfile import ZipFile

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user
from odoo.tools.binary import BinaryBytes

from odoo.addons.nodo_contract_draw.models.release_artifacts import digest, engineering_bom, json_bytes
from odoo.addons.nodo_contract_draw.tests.test_order_handoff import pdf_file
from odoo.addons.nodo_supply_draw.tests import test_engineering_purchase as purchase_tests


@tagged('nodo', 'post_install', '-at_install')
class TestProductionHandoff(purchase_tests.TestEngineeringPurchase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.planner = new_test_user(cls.env, login='production-planner@nodo.test', groups='nodo_base.group_role_production')
        cls.worker = new_test_user(cls.env, login='production-operator@nodo.test', groups='nodo_base.group_role_operator')
        cls.inspector = new_test_user(cls.env, login='production-quality@nodo.test', groups='nodo_base.group_role_quality')
        location = cls.env['stock.warehouse'].search([('company_id', '=', cls.env.company.id)], limit=1)
        cls.warehouse = location
        cls.sheet.is_storable = True
        cls.components = cls.env['product.product'].create([
            dict(name=f'采购物料 {code}', default_code=code, company_id=cls.env.company.id, is_storable=True, purchase_ok=True)
            for code in ('JN-ATT-010', 'JN-ATT-011', '30209000001', '30215000004', '30104000002', '30199000155', '30199000156')
        ])
        workcenter = cls.env['mrp.workcenter'].create(dict(name='板件工位', company_id=cls.env.company.id))
        cls.template = cls.env['mrp.bom'].create(dict(company_id=cls.env.company.id, product_tmpl_id=cls.product.product_tmpl_id.id,
            product_qty=1, operation_ids=[Command.create(dict(name=name, sequence=number, workcenter_id=workcenter.id,
                   nodo_scope=scope, nodo_part_name=part)) for number, (name, scope, part) in enumerate([
                       ('统一下料', 'cut', False), ('围板成形', 'remaining', False),
                       ('安装板孔位', 'part', '安装板'), ('柜体总装', 'assemble', False)], 1)]))

    def _production_release(self, release, u):
        record = release.sudo()
        identity = record._trace_identity(self.lead.name, fields.Datetime.now())
        native_bom = [['1', '安装板', 'AE-MP', '冷轧板', '1.5', '1', '1', '展开'],
                      ['2', '围板', 'AE-BP', '冷轧板', '1.5', '1', '1', '展开'],
                      ['3', '左门·门板', 'AE-LD', '冷轧板', '1.5', '1', '1', '展开']]
        bom = engineering_bom(record.handoff_id.packet, [{}, {}, {}], native_bom, identity)
        drawing_rows = [dict(key=key, title=title, category=category) for key, title, category in (
            ('d1', '安装板展开图', 'flat'), ('d2', '围板成形', 'formed'), ('d3', '总装图', 'assembly'),
            ('d4', '左门板展开图', 'flat'), ('d5', '左门焊接设计图', 'weld'))]
        data = {'bom': ('工程BOM.csv', bom), 'd1': ('dwg/mount.dwg', str(u).encode()), 'd2': ('dwg/body.dwg', b'body'),
                'd3': ('dwg/assembly.dwg', b'assembly'), 'd4': ('dwg/door.dwg', b'door'), 'd5': ('dwg/door_weld.dwg', b'weld'),
                'holes': ('孔位表.csv', str(u).encode()),
                'inputs': ('校核/工程参数.json', json_bytes(dict(parameters=dict(revision=record.name, width=1000,
                    holes=[dict(id='H3', face='mount', type='circle', u=u, v=94, diameter=6)]))))}
        buffer = BytesIO()
        with ZipFile(buffer, 'w') as pack:
            for key, body in data.values():
                pack.writestr(key, body)
        content = buffer.getvalue()
        record._change(state='released', archive=BinaryBytes(content), archive_digest=digest(content),
                       manifest=dict(drawings=drawing_rows, files={key: dict(path=name, sha256=digest(body))
                                                                 for key, (name, body) in data.items()}))

    def _prepare_production(self):
        release = self._engineering_draft()
        self._production_release(release, 132)
        supply = self._received(release)
        for item in supply.material_ids:
            product = self.sheet if item.kind == 'raw' else self.components.filtered(lambda part: part.default_code == item.code)
            item.write(dict(product_id=product.id, supplier_id=self.vendor.id, mapping_basis='采购规格已对照工程材料'))
            if item.kind == 'raw':
                item.with_user(self.lead).write(dict(planned_qty=3, plan_basis='板坯排版核定三张'))
        case = self.env['nodo.mrp.handoff'].with_user(self.planner).search([('order_reference', '=', release.order_reference)], limit=1)
        case.write(dict(warehouse_id=self.warehouse.id, template_id=self.template.id, operator_id=self.worker.id))
        case.action_accept()
        case.with_user(self.lead).write(dict(layout_pdf=pdf_file('Blanks without downstream mounting holes'),
                                             layout_note='安装板工艺孔留至独立工位加工。'))
        case.with_user(self.lead).action_review_process()
        case.action_create_manufacturing()
        return release, case, supply

    def test_preplan_and_material_readiness(self):
        _release, case, _supply = self._prepare_production()
        cut = case.job_ids.filtered(lambda job: job.scope == 'cut')
        self.env['stock.quant']._update_available_quantity(self.sheet, case.ready_location_id, 2)
        case.action_reassign_stock()
        case.write({'planned_on': fields.Datetime.now()})
        case.action_preplan()
        self.assertTrue(case.planned_at)
        self.assertEqual(cut.status, 'missing')
        with self.assertRaisesRegex(UserError, '缺 1'):
            cut.with_user(self.worker).action_start_work()
        self.env['stock.quant']._update_available_quantity(self.sheet, case.intake_location_id, 1)
        case.action_reassign_stock()
        self.assertEqual(cut.status, 'missing')
        self.env['stock.quant']._update_available_quantity(self.sheet, case.ready_location_id, 1)
        case.action_reassign_stock()
        cut.action_issue()
        cut.with_user(self.worker).action_start_work()
        self.assertFalse(cut.with_user(self.worker).finished_at)
        cut.with_user(self.worker).action_report_finished()
        self.assertEqual(cut.status, 'done')
        self.assertTrue(cut.with_user(self.worker).finished_at)
        assembly = case.job_ids.filtered(lambda job: job.scope == 'assemble')
        with self.assertRaisesRegex(UserError, '缺 2'):
            assembly.with_user(self.worker).action_start_work()
        with self.assertRaisesRegex(UserError, '请先完成现行版全部工单'):
            case.production_id.button_mark_done()

    def test_mount_revision_retains_unaffected_completed_job(self):
        release, case, supply = self._prepare_production()
        self.env['stock.quant']._update_available_quantity(self.sheet, case.ready_location_id, 3)
        case.action_reassign_stock()
        cut = case.job_ids.filtered(lambda job: job.scope == 'cut')
        side = case.job_ids.filtered(lambda job: job.scope == 'remaining')
        mount = case.job_ids.filtered(lambda job: job.scope == 'part')
        for job in (cut, side, mount):
            job.action_issue()
            job.with_user(self.worker).action_start_work()
            if job != mount:
                job.with_user(self.worker).action_report_finished()
        revision = release.browse(release.action_next_release()['res_id'])
        with self.assertRaisesRegex(UserError, '暂缓'):
            mount.with_user(self.worker).action_report_finished()
        self._production_release(revision, 152)
        release._change(state='superseded')
        self._received(revision)
        supply.material_ids.filtered(lambda item: item.kind == 'raw').with_user(self.lead).write(dict(planned_qty=3, plan_basis='沿用原板坯'))
        case.with_user(self.lead).write({'change_basis': '尚未加工安装板孔，核准原坯按新孔位继续加工。'})
        case.with_user(self.lead).action_reissue()
        self.assertEqual((side.status, side.version, mount.status, mount.replaced_by_id.version), ('done', 'V01', 'retired', 'V02'))
        self.assertEqual(len(case.job_ids), 5)
        self.assertEqual(side.with_user(self.worker)._part_rows(), [['围板', 'AE-BP', '冷轧板', '1.5', '件', '1'],
                                                                   ['左门·门板', 'AE-LD', '冷轧板', '1.5', '件', '1']])
        self.assertEqual(mount._part_rows(), [['安装板', 'AE-MP', '冷轧板', '1.5', '件', '1']])
        self.assertIn('AE-BP', side.with_user(self.worker).part_facts)
        self.assertEqual(side.sudo().asset_keys, ['d2', 'd4', 'd5'])
        with self.assertRaisesRegex(UserError, '停用'):
            mount.with_user(self.worker).action_start_work()
        with self.assertRaisesRegex(UserError, '停用'):
            mount.with_user(self.worker).action_report_finished()

    def test_native_receipt_stays_out_of_ready_stock_until_release(self):
        _release, case, supply = self._prepare_production()
        raw = supply.material_ids.filtered(lambda item: item.kind == 'raw')
        raw.write({'needed_on': fields.Date.today()})
        purchase = self._draft(raw)
        purchase.with_user(self.roles['engineering']).action_nodo_review_specs()
        purchase.button_confirm()
        receipt = purchase.sudo().picking_ids
        receipt.move_ids.write({'quantity': 3, 'picked': True})
        receipt.button_validate()
        lot = self.env['nodo.mrp.intake'].with_user(self.inspector).search([('picking_id', '=', receipt.id)])
        self.assertEqual(lot.ids, case.intake_ids.ids)
        self.assertEqual((receipt.state, receipt.location_dest_id, lot.quantity, lot.state),
                         ('done', case.intake_location_id, 3, 'pending'))
        transfer = self.env['stock.move'].create(dict(product_id=self.sheet.id, product_uom_qty=1, uom_id=self.sheet.uom_id.id,
            company_id=case.company_id.id, location_id=case.intake_location_id.id, location_dest_id=case.ready_location_id.id))
        with self.assertRaisesRegex(UserError, '须从来料检验放行'):
            transfer._action_done()
        transfer._action_cancel()
        cut = case.job_ids.filtered(lambda job: job.scope == 'cut')
        self.assertEqual(cut.status, 'missing')
        lot.action_accept_quality()
        self.assertEqual((lot.state, cut.status), ('passed', 'ready'))
