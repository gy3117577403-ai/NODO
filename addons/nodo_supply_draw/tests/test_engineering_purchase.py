from io import BytesIO
from zipfile import ZipFile

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user
from odoo.tools.binary import BinaryBytes

from odoo.addons.nodo_contract_draw.models.release_artifacts import digest, engineering_bom
from odoo.addons.nodo_contract_draw.tests import test_order_handoff as handoff_tests


@tagged('nodo', 'post_install', '-at_install')
class TestEngineeringPurchase(handoff_tests.TestOrderHandoff):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.buyer = new_test_user(cls.env, login='engineering-buy@nodo.test', groups='nodo_supply.group_purchase_buyer')
        cls.lead = new_test_user(cls.env, login='engineering-lead@nodo.test', groups='nodo_contract_draw.group_role_drawing_release')
        cls.vendor = cls.env['res.partner'].create(dict(name='澄野物料', supplier_rank=1, company_id=cls.env.company.id))
        cls.sheet = cls.env['product.product'].create(dict(name='排版原板', company_id=cls.env.company.id, purchase_ok=True))

    def _flow(self, release):
        return self.env['nodo.supply.engineering'].with_user(self.buyer).search([('order_reference', '=', release.order_reference)])

    def _fixture_archive(self, release, name=None):
        record = release.sudo()
        identity = record._trace_identity(self.lead.name, fields.Datetime.now())
        if name:
            identity['engineering_revision'] = name
        native_bom = [['1', '安装板', 'AE-MP', 'SECC', '1.50', '1', '1', '展开']]
        csv = engineering_bom(record.handoff_id.packet, [{}], native_bom, identity)
        buffer = BytesIO()
        with ZipFile(buffer, 'w') as bundle:
            bundle.writestr('工程BOM.csv', csv)
        body = buffer.getvalue()
        record._change(state='released', manifest={'files': {'bom': {'path': '工程BOM.csv', 'sha256': digest(csv)}}},
                       archive=BinaryBytes(body), archive_digest=digest(body))

    def _received(self, release):
        release.action_transfer_purchase()
        flow = self._flow(release)
        flow.action_receive_transfer()
        return flow

    def _material(self, flow, code=None):
        return flow.material_ids.filtered(lambda line: line.code == code if code else line.kind == 'raw')

    def _map(self, line):
        line.write(dict(product_id=self.sheet.id, supplier_id=self.vendor.id, mapping_basis='隔离采购规格',
                        needed_on=fields.Date.add(fields.Date.today(), days=14)))

    def _draft(self, line):
        action = line.action_create_purchase_draft()
        return self.env['purchase.order'].with_user(self.buyer).browse(action['res_id'])

    def test_pending_engineering_allows_followup_and_blocks_draft(self):
        release = self._engineering_draft()
        flow = self._flow(release)
        self.assertEqual(flow.state, 'tracking')
        for code in ('JN-ATT-011', '30104000002'):
            line = self._material(flow, code)
            self.assertEqual(line.status, '待工程校核')
            needed = fields.Date.add(fields.Date.today(), days=25)
            line.write(dict(supplier_id=self.vendor.id, needed_on=needed, lead_days=18, buffer_days=2,
                            lead_confirmed=True, lead_basis='仅反馈交期'))
            self.assertEqual(line.due_on, fields.Date.subtract(needed, days=20))
            with self.assertRaisesRegex(UserError, '工程放行'):
                line.action_create_purchase_draft()
            with self.assertRaises(AccessError):
                line.with_user(self.roles['engineering']).write(dict(lead_days=6))
        with self.assertRaisesRegex(UserError, '完成放行'):
            release.action_transfer_purchase()

    def test_transfer_reads_bound_bom_and_reuses_original_record(self):
        release = self._engineering_draft()
        self._fixture_archive(release, name='V99')
        with self.assertRaisesRegex(ValidationError, '同版归档'):
            release.action_transfer_purchase()
        self.assertFalse(self._flow(release).transfer_ids)
        self._fixture_archive(release)
        flow = self._received(release)
        release.action_transfer_purchase()
        self.assertEqual(len(flow.transfer_ids), 1)
        self.assertEqual(self._material(flow, 'JN-ATT-011').required_qty, 2)
        self.assertEqual(self._material(flow, '30104000002').required_qty, 1)
        self.assertEqual(flow.current_transfer_id.name, 'V01')
        self.assertIn('安装板', flow.current_transfer_id.manufacturing)

    def test_purchase_confirmation_and_revision_difference(self):
        release = self._engineering_draft()
        self._fixture_archive(release)
        flow = self._received(release)
        raw = self._material(flow)
        self._map(raw)
        raw.with_user(self.lead).write(dict(planned_qty=2, plan_basis='首版排版 2 张'))
        purchase = self._draft(raw)
        self.assertEqual((purchase.nodo_origin_drawing, purchase.nodo_origin_version), ('AE-202-GA / B1', 'V01'))
        with self.assertRaisesRegex(UserError, '核对采购规格'):
            purchase.button_confirm()
        with self.assertRaisesRegex(UserError, '按缺口追加'):
            purchase.order_line.write({'product_qty': 3})
        next_release = release.browse(release.action_next_release()['res_id'])
        with self.assertRaisesRegex(UserError, '改版期间'):
            raw.action_create_purchase_draft()
        self._fixture_archive(next_release)
        release._change(state='superseded')
        self._received(next_release)
        self.assertEqual(raw.status, '待技术核定本版原料用量')
        raw.with_user(self.lead).write(dict(planned_qty=2, plan_basis='改孔版沿用 2 张原板'))
        self.assertEqual((raw.draft_qty, raw.gap_qty), (2, 0))
        purchase.with_user(self.roles['engineering']).action_nodo_review_specs()
        purchase.button_confirm()
        self.assertEqual((purchase.state, purchase.nodo_origin_version, purchase.nodo_reviewed_version), ('purchase', 'V01', 'V02'))
        raw.with_user(self.lead).write(dict(planned_qty=3, plan_basis='备料补充核定为 3 张'))
        extra = self._draft(raw)
        self.assertEqual((extra.order_line.product_qty, extra.nodo_origin_version, raw.ordered_qty, raw.gap_qty), (1, 'V02', 2, 0))
        with self.assertRaisesRegex(UserError, '无需新增'):
            self._draft(raw)
