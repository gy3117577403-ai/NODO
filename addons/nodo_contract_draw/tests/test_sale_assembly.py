import base64
from contextlib import contextmanager
from csv import reader
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from lxml import etree
from reportlab.pdfgen import canvas

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

from odoo.addons.nodo_contract.models.workflow import workflow_change
from odoo.addons.nodo_draw_cost.auxiliary_rules import HINGE, LOCKS, PARTIAL_LOCK_NOTE, SEAL, standard_rows

from ..models.cost_trial import trial_fingerprint
from ..models.release_artifacts import engineering_bom, json_bytes
from ..models.sale_order import A3_ASSET, A3_CODE, A3_SPEC, A3_TRIAL_RULE
from .test_quote_model_archive import preview_mesh


GREY = 'RAL7035|gloss'
BLUE = 'RAL5015|orange'
AE_SINGLE_PARTS = ('wrap', 'top', 'bottom', 'door', 'mount', 'brace_left', 'brace_right')
AE_DOUBLE_PARTS = (*AE_SINGLE_PARTS, 'door_right', 'brace_left_right', 'brace_right_right')
COATING_GEOMETRY = dict(signature='sales-preview-coating', parts=[
    dict(id='door_right', name='右门板', code='AE-R', signature='door-801', faces=[
        dict(id='door_right:001', side='outer', area_mm2=500000),
        dict(id='door_right:002', side='inner', area_mm2=250000),
    ]),
    dict(id='mount', name='安装板', code='AE-M', signature='mount-801', faces=[]),
])
COATING_PLAN = dict(default_rate=GREY, parts={
    'door_right': {'door_right:001': GREY, 'door_right:002': BLUE}, 'mount': {},
})


@tagged('nodo', 'post_install', '-at_install')
class TestSaleAssembly(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.seller = new_test_user(cls.env, login='assembly-sales@nodo.test', groups='nodo_base.group_role_sales')
        cls.other = new_test_user(cls.env, login='assembly-other@nodo.test', groups='nodo_base.group_role_sales')
        cls.costing = new_test_user(cls.env, login='assembly-cost@nodo.test', groups='nodo_base.group_role_costing')
        cls.approver = new_test_user(cls.env, login='assembly-approve@nodo.test', groups='nodo_base.group_role_approval')
        cls.engineer = new_test_user(cls.env, login='assembly-engineer@nodo.test', groups='nodo_base.group_role_engineering')
        cls.workbench_costing = new_test_user(
            cls.env, login='assembly-workbench-cost@nodo.test',
            groups='nodo_base.group_role_engineering,nodo_base.group_role_costing',
        )
        cls.workbench_approval = new_test_user(
            cls.env, login='assembly-workbench-approve@nodo.test',
            groups='nodo_base.group_role_engineering,nodo_base.group_role_approval',
        )
        cls.customer = cls.env['res.partner'].create({'name': '沐原设备'})
        cls.pricelist = cls.env['product.pricelist'].create({'name': '人民币', 'currency_id': cls.env.ref('base.CNY').id})
        company = cls.env.company.id
        cls.cabinet = cls.env['product.product'].create(dict(
            name='AE-202 双门柜', company_id=company, nodo_cabinet_series='JE', nodo_draw_profile='ae_202',
        ))
        cls.book = cls.env['nodo.cost.accessory.price'].create([
            dict(code=A3_CODE, name='A3 资料盒', specification=A3_SPEC, unit='piece', price_per_unit=17.25),
            dict(code='JN-ATT-011', name='A4 资料盒', specification='A4 · 碳钢', unit='piece', price_per_unit=11),
        ])
        for index, rate in enumerate(cls.book):
            cls.env['product.product'].create(dict(name=rate.name, company_id=company,
                                                 nodo_quote_accessory_name=rate.name, nodo_draw_accessory_price_id=rate.id))
            cls.env['nodo.draw.accessory'].create(dict(
                company_id=company, code=rate.code, name=rate.name, version=1, category='柜内安装', state='pending',
                preview_key=f'assembly-part-{index}-v1',
                definition={'kind': 'step', 'assetHash': A3_ASSET if index == 0 else 'a' * 64},
            ))
        cls.env['nodo.draw.design'].handoff_bom({
            'source': 'AE-202', 'title': '双门基础柜', 'kind': 'double', 'quantity': 1, 'lines': [],
            'width': 1000, 'depth': 300, 'height': 700,
        })
        cls.sheet_rate = cls.env['nodo.cost.sheet.price'].create(dict(
            category='cold_rolled', thickness_mm=1.5, price_per_kg=5, basis='trial',
        ))
        auxiliary_prices = {HINGE: 2, SEAL: 3.5, '30102000002': 5.2,
                            '30104000002': 9, '30199000155': 5.8, '30199000156': 5.8}
        cls.env['nodo.cost.auxiliary.price'].create([
            dict(code=row['code'], name=row['name'], unit=row['unit'], variant=row['variant'],
                 basis='reference', price_per_unit=auxiliary_prices[row['code']])
            for row in (standard_rows('double', 801, 'steel', 'MS821', False)
                        + standard_rows('double', 700, 'steel', 'MS813', False)[2:])
        ])
        cls.grey, cls.blue = cls.env['nodo.cost.coating.price'].create([
            dict(color_code='RAL7035', color_name='浅灰', finish='gloss', price_per_m2=10),
            dict(color_code='RAL5015', color_name='天蓝', finish='orange', price_per_m2=16),
        ])

    def order(self):
        return self.env['sale.order'].with_user(self.seller).with_context(nodo_quote_entry=True).create({
            'partner_id': self.customer.id, 'pricelist_id': self.pricelist.id,
        })

    def save(self, order, a3=1, a4=2, line_id=False, height=801, quantity=1):
        choices = {'A3 资料盒': bool(a3), 'A4 资料盒': bool(a4)}
        order.save_selection_line(dict(
            line_id=line_id, product_id=self.cabinet.id, width_mm=1000, depth_mm=300, height_mm=height, quantity=quantity,
            accessory_selection_data=dict(choices=choices, allocations=[
                {'name': 'A3 资料盒', 'quantity': a3 or 1}, {'name': 'A4 资料盒', 'quantity': a4 or 2},
            ]),
        ))
        return order.order_line

    def job(self, line):
        return self.env['nodo.draw.job'].search([
            ('design_id', '=', line.sudo().nodo_draw_design_id.id), ('operation', '=', 'preview'),
            ('preview_user_id', '=', False),
        ])

    def drawing(self, order):
        output = BytesIO()
        pdf = canvas.Canvas(output)
        pdf.drawString(40, 600, 'AE-202 enclosure')
        pdf.save()
        return self.env['nodo.contract.drawing'].with_user(self.seller).create({
            'order_id': order.id, 'name': 'AE-202.pdf',
            'file_data': {'filename': 'AE-202.pdf', 'content': base64.b64encode(output.getvalue()).decode()},
        })

    def test_quote_workbench_prepares_single_drawing_once_with_missing_ja_price_source(self):
        self.env['product.product'].create(dict(name='JA 单柜', company_id=self.env.company.id, nodo_cabinet_series='JA'))
        self.env['nodo.draw.design'].handoff_bom(dict(
            source='AE-101', title='单门基础柜', kind='single', quantity=1, lines=[], width=380, depth=210, height=300,
        ))
        order = self.order()
        drawing = self.drawing(order)
        drawing.write(dict(width_mm=260, depth_mm=150, height_mm=260, material='SECC', thickness_mm=1.5,
                           coating_type='gloss', quantity=1, ae_selection_data=dict(
                               kind='single', reviewed=['width_mm', 'depth_mm', 'height_mm', 'material', 'coating_type'])))
        drawing.action_confirm_selection()
        line = drawing.order_line_id
        self.assertFalse(line.nodo_draw_design_id)
        action = order.action_nodo_submit_costing()
        self.assertEqual(action['tag'], 'display_notification')
        self.assertIn(order.name, action['params']['message'])
        job = self.job(line)
        self.assertEqual(len(job), 1)
        self.assertEqual(job.design_id.bom['kind'], 'single')
        parameters = job.payload['parameters']
        self.assertEqual((parameters['width'], parameters['depth'], parameters['height']), (260, 150, 260))
        self.assertEqual(parameters['materials']['body']['grade'], 'SECC')
        self.assertEqual(parameters['thickness']['body'], 1.5)
        self.assertEqual(order.action_nodo_submit_costing()['tag'], 'display_notification')
        self.assertEqual(order.action_nodo_open_quote_workbench()['tag'], 'display_notification')
        self.assertEqual(order.with_user(self.workbench_costing).action_nodo_open_quote_workbench()['url'],
                         f'/odoo/technical-workbench?design={job.design_id.id}')
        self.assertFalse(self.env.ref('nodo_contract_draw.menu_quote_workbench', raise_if_not_found=False).active)
        self.assertEqual(self.job(line), job)
        detail = order.with_user(self.costing).get_nodo_quote_workbench_detail()
        self.assertEqual(detail['rows'][0]['pricing_issue'], 'JA 原计价服务待接入')
        self.assertTrue(detail['rows'][0]['drawings'][0]['src'].endswith('/file_data'))
        self.assertFalse(detail['can_calculate'])
        summary = job.design_id.with_user(self.workbench_costing).workbench_quote_summary(job.edit_number, job.id)
        self.assertIn('先生成报价图与核算', summary['return_issue'])
        self.assertFalse(summary['can_save'])
        cost = order.with_user(self.costing)
        self.assertEqual(cost.get_nodo_sales_quote_cost_lines()['rows'][0]['kind'], 'ae')
        preview = cost.preview_nodo_sales_quote_cost(line.id)
        self.assertIn('先在技术工作台生成报价图', preview['return_issue'])
        self.assertEqual(preview['values']['labor']['label'], '待生成同版三维')
        with self.assertRaisesRegex(UserError, '未配置原报价服务'):
            order.with_user(self.costing).action_nodo_calculate()
        self.assertFalse(order.sudo().nodo_active_version_id)

    def qualified_hinge(self):
        rate = self.env['nodo.cost.auxiliary.price'].search([('code', '=', HINGE), ('variant', '=', 'steel')])
        code = 'NODO-HINGE-QUALIFIED'
        definition = dict(A3_TRIAL_RULE, id='nodo-hinge-qualified', code=code, name=rate.name,
                          auxiliary=[HINGE, 'steel'], maxQuantity=6,
                          placement=dict(A3_TRIAL_RULE['placement'], spacing={'u': 0, 'v': 25}))
        model = self.env['nodo.draw.accessory'].create(dict(
            company_id=self.env.company.id, code=code, name=rate.name, version=1, category='铰链与连接',
            state='available', definition=definition, preview_key='nodo-hinge-qualified-v1',
        ))
        rate.cad_model_id = model
        return model

    def test_quote_engineering_pins_approved_auxiliary_revision_and_mounts(self):
        model = self.qualified_hinge()
        code, definition = model.code, model.definition
        a4 = self.env['nodo.draw.accessory'].search([('code', '=', 'JN-ATT-011')])
        a4.write(dict(state='available', definition=dict(definition, code=a4.code, id='a4-other-stock',
                                                        auxiliary=False, catalogSpecification='A4 · 不锈钢')))
        order = self.order()
        line = self.save(order)
        order.action_nodo_submit_costing()
        design = line.sudo().nodo_draw_design_id
        mounts = self.job(line).payload['parameters']['accessories']
        self.assertEqual([row['definition']['code'] for row in mounts], [A3_CODE] + 6 * [code])
        self.assertTrue(all(row['face'] == 'door_right' for row in mounts))
        self.assertTrue(all(row['definition']['version'] == 1 for row in mounts))
        picks = design.settings['auxiliary_picks']
        self.assertFalse(any(row['model_state'] == 'available' for row in picks if row['code'] != code))
        model.state = 'retired'
        self.assertEqual(self.job(line).payload['parameters']['accessories'], mounts)

    def test_quote_engineering_same_batch_flats_review_return_and_revision(self):
        self.verified_local_rates()
        self.sheet_rate.basis = 'business'
        order = self.order()
        line = self.save(order, quantity=2)
        order.action_nodo_submit_costing()
        model = self.job(line)
        design = model.design_id.with_user(self.workbench_costing)
        expected = design.edit_number
        order = order.with_user(self.workbench_costing)
        with TemporaryDirectory() as directory, patch('odoo.addons.nodo_draw.models.workbench.EXCHANGE', Path(directory)), \
                patch('odoo.addons.nodo_contract_draw.models.quote_engineering.online', return_value=True), \
                patch.object(type(design), '_sale_coating_costs', return_value={'amount': 31.81, 'reference_count': 0}):
            def put_result(job, files):
                run = 'run-' + 'a' * 32
                folder = job._folder()
                (folder / run).mkdir(parents=True, exist_ok=True)
                (folder / 'request.json').write_bytes(json_bytes(job.payload))
                (folder / 'status.json').write_bytes(json_bytes(dict(state='done', run=run, files=files)))
                return folder / run

            with self.assertRaises(AccessError):
                design.with_user(self.seller).action_nodo_generate_quote_drawings(expected, [])
            mesh = preview_mesh(model.payload)
            existing = {part['id']: part for part in mesh['parts']}
            for identity in AE_DOUBLE_PARTS:
                if identity not in existing:
                    mesh['parts'].append(dict(mesh['parts'][0], id=identity))
            for part in mesh['parts']:
                part['volume'] = 500000
            (put_result(model, {'mesh': 'mesh.json'}) / 'mesh.json').write_bytes(json_bytes(mesh))
            self.assertTrue(design.action_nodo_generate_quote_drawings(expected, []))
            usage = design.sale_sheet_usage_id
            self.assertEqual(usage.payload['model_token'], model.token)
            self.assertEqual(usage.edit_number, expected)
            self.assertEqual(self.job(line), model)
            with self.assertRaisesRegex(UserError, '同版展开图'):
                order.action_nodo_calculate()
            svg = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="40" height="40"/></svg>'
            output = put_result(usage, {'usage': 'usage.json', 'wrap': 'wrap.svg'})
            measurement = dict(key='wrap', code='AE-W', name='围板', thickness=1.5, quantity=1, weight=10,
                               needs_review=True, material='冷轧板', area=10 / (1.5 * 7.85))
            (output / 'usage.json').write_bytes(json_bytes(dict(rows=[measurement], weight=10, pieces=1,
                                                               sheet_profile=usage.payload['sheet_profile'])))
            (output / 'wrap.svg').write_bytes(svg)
            self.assertTrue(design.workspace()['sale_quote']['drawing_ready'])
            with self.assertRaisesRegex(UserError, '同版板件展开'):
                design.action_nodo_confirm_quote_flats(expected, model.id)
            design.action_nodo_confirm_quote_flats(expected, usage.id)
            checked = order.get_nodo_draw_assembly(line.id)['costs']['sheet']
            self.assertEqual(checked['review_count'], 0)
            self.assertEqual(checked['rows'][0]['area_review']['user'], self.workbench_costing.id)
            self.record_labor(model)
            self.save_local_input(order, line)
            summary = design.workbench_quote_summary(expected, model.id)
            self.assertTrue(summary['can_post'], summary['return_issue'] or summary['current'])
            self.assertEqual(summary['basis']['costs']['accessory']['amount'], 39.25)
            self.assertEqual(design.action_nodo_post_engineering_quote(expected, model.id, summary['basis_fingerprint'])['url'],
                             f'/odoo/sales/{order.id}')
            version = order.sudo().nodo_active_version_id
            self.assertEqual(version.customer_document['total'], 2000)
            self.assertTrue(order.nodo_quote_ready)
            [document] = version.nodo_quote_engineering
            self.assertEqual((document['model'], document['usage'], document['edit']), (model.id, usage.id, expected))
            drawing = version._nodo_workbench_source(document['drawings'][0]['attachment_id'])
            self.assertEqual(drawing.raw.content, svg)
            model_archive = self.env['nodo.contract.quote.model.archive']._for_version(version)
            self.assertEqual(model_archive.manifest['mounted'][0]['group'], 'door_right')
            design.action_nodo_post_engineering_quote(expected, model.id, summary['basis_fingerprint'])
            self.assertEqual(order.sudo().nodo_quote_versions, version)

            hole = dict(id='H1', face='mount', type='circle', u=80, v=90, diameter=10)
            design.action_nodo_generate_quote_drawings(expected, [hole])
            self.assertEqual(design.edit_number, expected + 1)
            self.assertFalse(order.sudo().nodo_active_version_id)
            self.assertFalse(line.price_unit)
            self.assertEqual(design.sudo()._sale_model_job().payload['parameters']['holes'][0]['id'], 'H1')
            with self.assertRaisesRegex(UserError, '待生成同版展开图'):
                order.action_nodo_calculate()
            self.assertEqual(version.customer_document['total'], 2000)
            self.assertEqual(drawing.raw.content, svg)
            self.assertTrue(model_archive._published_mesh())

    def test_quote_workbench_scope_and_revision_keeps_jobs_separate(self):
        order = self.order()
        line = self.save(order)
        order.action_nodo_submit_costing()
        job = self.job(line)
        self.assertEqual(len(job), 1)
        costing = order.with_user(self.costing)
        row = costing.get_nodo_quote_workbench('current', order.name)['rows'][0]
        self.assertEqual((row['id'], row['lines'], row['quantity']), (order.id, 1, 1))
        self.assertFalse(order.with_user(self.other).get_nodo_quote_workbench('current', order.name)['rows'])
        with self.assertRaises(AccessError):
            order.with_user(self.other).get_nodo_quote_workbench_detail()
        detail = order.get_nodo_quote_workbench_detail()
        self.assertFalse(detail['show_cost'])
        self.assertFalse(detail['rows'][0]['cost_items'])
        self.assertFalse(detail['can_calculate'])
        order.action_nodo_return_selection()
        with self.assertRaises(UserError):
            order.action_nodo_prepare_quote_workbench_line(line.id)
        self.save(order, a3=0, a4=1, line_id=line.id)
        order.action_nodo_submit_costing()
        new_job = self.job(line)
        self.assertEqual(len(new_job), 1)
        self.assertNotEqual(new_job, job)
        self.assertTrue(job.exists())
        with patch.object(type(new_job), '_info', return_value={'state': 'failed'}):
            order.action_nodo_prepare_quote_workbench_line(line.id)
        self.assertEqual(len(self.job(line)), 2)
        order.action_nodo_prepare_quote_workbench_line(line.id)
        self.assertEqual(len(self.job(line)), 2)

    def test_ae_drawing_selection_preserves_optional_rows_and_body_height(self):
        order = self.order()
        drawing = self.drawing(order)
        extra = self.env['nodo.cost.auxiliary.price'].create(dict(code='AE-EARTH-DRAFT', name='接地编织带',
                                                               unit='piece', variant='common', selectable=True,
                                                               price_per_unit=3, basis='business'))
        base = self.env['nodo.draw.accessory'].create(dict(
            company_id=order.company_id.id, code='AE-PLINTH-01', name='固定底座', version=1, category='底座与支撑',
            state='pending', preview_key='ae-standard-selection-plinth', definition={'kind': 'step', 'assetHash': 'c' * 64},
        ))
        spec = dict(width_mm=1000, depth_mm=300, height_mm=800, material='SECC')
        data = dict(kind='double', reviewed=['material', 'coating_type'],
                    accessories=[dict(id=f'model:{base.id}', quantity=1)], auxiliary=[dict(id=extra.id, quantity=1)])
        for height, lock in ((800, 'MS813'), (801, 'MS821')):
            preview = drawing.get_ae_selection_addons(dict(spec, height_mm=height), data, True)
            self.assertTrue(preview['ready'])
            self.assertEqual(preview['lock'], lock)
            self.assertEqual([row['quantity'] for row in preview['standard'] if row['code'] in (HINGE, SEAL)], [6, 2])
            accessory = next(row for row in preview['catalog']['accessory'] if row['name'] == 'A3 资料盒')
            auxiliary = next(row for row in preview['catalog']['auxiliary'] if row['id'] == extra.id)
            self.assertEqual((accessory['type'], accessory['rate_id']), ('accessory', self.book[0].id))
            self.assertEqual((auxiliary['type'], auxiliary['code']), ('auxiliary', extra.code))
            self.assertEqual(preview['accessories'][0]['issue'], '待补价')
            self.assertEqual(preview['auxiliary'][0]['quantity'], 1)
            self.assertFalse(any('price' in row or 'amount' in row for row in preview['standard'] + preview['auxiliary']))
        with self.assertRaises(AccessError):
            drawing.with_user(self.other).get_ae_selection_addons(spec, data)

        drawing.write({**spec, 'height_mm': 801, 'coating_type': 'gloss', 'quantity': 2, 'ae_selection_data': data,
                       'accessory_selection_data': {'allocations': [{'name': 'A3 资料盒', 'model_code': A3_CODE, 'quantity': 1}],
                                                    'choices': {'A3 资料盒': True}}})
        self.assertEqual(drawing.product_template_id, self.cabinet.product_tmpl_id)
        with self.assertRaisesRegex(ValidationError, '确认柜体高'):
            drawing.action_confirm_selection()
        drawing.write({'ae_selection_data': dict(data, reviewed=[*data['reviewed'], 'height_mm'])})
        drawing.action_confirm_selection()
        line = drawing.order_line_id.sudo()
        self.assertEqual((line.product_uom_qty, line.nodo_height, line.nodo_base_height), (2, 801, 0))
        self.assertEqual(line.nodo_effective_door, '前双开门后背板')
        self.assertEqual(line.nodo_attachments.quantity, 1)
        snapshot = line.nodo_ae_stock_snapshot
        self.assertEqual(snapshot['accessories'][0]['code'], base.code)
        self.assertEqual(snapshot['auxiliary'], data['auxiliary'])
        self.assertTrue(line.nodo_draw_design_id)
        self.assertEqual(line.nodo_draw_design_id.auxiliary_choices['items'], data['auxiliary'])
        assembly = order.with_user(self.costing).get_nodo_draw_assembly(line.id)
        self.assertEqual(assembly['subtotal'], 17.25)
        quote_rows = line.nodo_draw_design_id._cabinet_auxiliary_costs(standard_only=True, selection=snapshot['auxiliary'])
        self.assertEqual(next(row['amount'] for row in quote_rows['rows'] if row['code'] == extra.code), 3)

    def test_ae_standard_removal_reopens_and_follows_matched_lock_and_material(self):
        order = self.order()
        drawing = self.drawing(order)
        spec = dict(width_mm=1000, depth_mm=300, height_mm=800, material='SECC')
        data = dict(kind='double', reviewed=['material', 'coating_type'])
        drawing.write({**spec, 'coating_type': 'gloss', 'ae_selection_data': data})
        initial = drawing.get_ae_selection_addons(spec, drawing.ae_selection_data)
        self.assertEqual(initial['lock'], 'MS813')
        lock = next(row for row in initial['standard'] if row['code'] in LOCKS['MS813'])
        key = lock['removal_key']
        with self.assertRaisesRegex(ValidationError, '当前标配辅料'):
            drawing.write({'ae_selection_data': dict(data, excluded_auxiliary=['99999999999:steel'])})
        with self.assertRaises(AccessError):
            drawing.with_user(self.other).write({'ae_selection_data': dict(data, excluded_auxiliary=[key])})
        drawing.write({'ae_selection_data': dict(data, excluded_auxiliary=[key])})
        drawing.invalidate_recordset(['ae_selection_data'])
        saved = drawing.get_ae_selection_addons(spec, drawing.ae_selection_data)
        self.assertEqual([row['key'] for row in saved['removed_auxiliary']], [key])
        self.assertNotIn(lock['code'], {row['code'] for row in saved['standard']})
        drawing.action_confirm_selection()
        line = drawing.order_line_id.sudo()
        self.assertEqual(line.nodo_ae_stock_snapshot['excluded_auxiliary'], [key])
        self.assertNotIn(lock['code'], {row['code'] for row in line._nodo_handoff_snapshot()['items']})

        drawing.write({'height_mm': 801})
        higher = drawing.get_ae_selection_addons(dict(spec, height_mm=801), drawing.ae_selection_data)
        self.assertEqual(higher['lock'], 'MS821')
        self.assertFalse(higher['removed_auxiliary'])
        self.assertTrue(set(LOCKS['MS821']) <= {row['code'] for row in higher['standard']})
        stainless = drawing.get_ae_selection_addons(dict(spec, material='SUS304'), drawing.ae_selection_data)
        self.assertIn(lock['code'], {row['code'] for row in stainless['standard']})
        drawing.write({'height_mm': 800, 'ae_selection_data': data})
        restored = drawing.get_ae_selection_addons(spec, drawing.ae_selection_data)
        self.assertFalse(restored['removed_auxiliary'])
        self.assertIn(lock['code'], {row['code'] for row in restored['standard']})

    def test_ae_standard_group_removal_keeps_cost_mounts_and_bom_in_sync(self):
        model = self.qualified_hinge()
        order = self.order()
        drawing = self.drawing(order)
        spec = dict(width_mm=1000, depth_mm=300, height_mm=801, material='SECC')
        data = dict(kind='double', reviewed=['material', 'coating_type'])
        drawing.write({**spec, 'coating_type': 'gloss', 'quantity': 2, 'ae_selection_data': data})

        def mesh(link, kind):
            return Path('hinge-mesh.json') if link.id == model.id and kind == 'mesh' else None

        with patch.object(type(model), '_preview_path', mesh):
            preview = drawing.get_ae_selection_addons(spec, drawing.ae_selection_data)
        by_code = {row['code']: row for row in preview['standard']}
        self.assertTrue(by_code[HINGE]['has_3d'])
        self.assertFalse(by_code[SEAL]['has_3d'])
        self.assertTrue(all(by_code[code]['lock_group'] == 'MS821' for code in LOCKS['MS821']))
        group = [by_code[code]['removal_key'] for code in LOCKS['MS821']]
        drawing.action_confirm_selection()
        line = drawing.order_line_id
        initial = self.job(line)
        self.assertEqual(len(initial.payload['parameters']['accessories']), 6)

        cost_order = order.with_user(self.costing)
        def save(keys):
            drawing.write({'ae_selection_data': dict(data, excluded_auxiliary=keys)})
            drawing.action_confirm_selection()
            assembly = cost_order.get_nodo_draw_assembly(line.id)
            return assembly['costs']['auxiliary'], assembly['lock']

        partial, _lock = save(group[:1])
        self.assertIn(PARTIAL_LOCK_NOTE, partial['label'])
        self.assertIsNone(partial['amount'])
        after_group, lock = save(group)
        self.assertFalse(lock)
        self.assertEqual(after_group['amount'], 19.0)
        self.assertEqual([row['code'] for row in after_group['rows']], [HINGE, SEAL])
        self.assertEqual(len(self.job(line).payload['parameters']['accessories']), 6)
        self.assertEqual({row['name'] for row in line.sudo().nodo_draw_design_id._assembly_lines()},
                         {by_code[code]['name'] for code in (HINGE, SEAL)})

        remaining, _lock = save([*group, by_code[HINGE]['removal_key']])
        self.assertEqual(remaining['amount'], 7.0)
        self.assertFalse(self.job(line).payload['parameters']['accessories'])
        packet = line.sudo()._nodo_handoff_snapshot()
        self.assertEqual([row['code'] for row in packet['items']], [SEAL])
        identity = dict(order=order.name, quote='V1', drawing='AE-202', drawing_revision='A0', engineering_revision='V01')
        csv_rows = list(reader(StringIO(engineering_bom(packet, [], [], identity).decode('utf-8-sig'))))
        self.assertEqual([(row[2], row[6], row[7]) for row in csv_rows[4:]], [(SEAL, '2', '4')])
        self.assertEqual(len(initial.payload['parameters']['accessories']), 6)

        whole, lock = save([])
        self.assertEqual(whole['amount'], 39.6)
        self.assertIn('MS821', lock)
        self.assertEqual(self.job(line), initial)

    def test_ae_picker_previews_match_purchase_spec_and_auxiliary_variant(self):
        order = self.order()
        drawing = self.drawing(order)
        models = self.env['nodo.draw.accessory']
        a3, a4 = (models.search([('code', '=', row.code)], limit=1) for row in self.book)
        a3.definition = dict(a3.definition, catalogSpecification='A3')
        a4.definition = dict(a4.definition, catalogSpecification='A4 · 碳钢')
        mismatched = self.env['nodo.cost.accessory.price'].create(dict(
            code=a3.code, name=a3.name, specification='A3 · 不锈钢', unit='piece',
        ))
        stock = self.env['nodo.cost.auxiliary.price']
        lock_code = '30102000002'
        steel = stock.search([('code', '=', lock_code), ('variant', '=', 'steel')], limit=1)
        stainless = stock.create(dict(code=lock_code, name=steel.name, variant='stainless', unit='piece', price_per_unit=23))
        for rate in (steel, stainless):
            code = f'LOCK-{rate.variant}'
            rate.cad_model_id = models.create(dict(
                company_id=order.company_id.id, code=code, name=rate.name, version=1, category='锁具',
                state='pending', preview_key=f'lock-{rate.variant}-v1',
                definition={'kind': 'mesh', 'auxiliary': [rate.code, rate.variant]},
            ))
        unlinked = stock.create(dict(code='AE-EARTH-PREVIEW', name='接地编织带', unit='piece', price_per_unit=3))
        foreign_company = self.env['res.company'].create({'name': '松越成套'})
        foreign = models.create(dict(company_id=foreign_company.id, code='AE-OTHER-PREVIEW', name='资料盒', version=1,
                                     category='柜内安装', state='pending', preview_key='ae-other-v1', definition={'kind': 'mesh'}))

        def asset(model, kind):
            extension = {'mesh': 'json', 'thumbnail': 'png'}.get(kind)
            return Path(f'{model.preview_key}.{extension}') if extension else None

        spec = dict(width_mm=1000, depth_mm=300, height_mm=800, material='SECC')
        data = dict(kind='double', reviewed=['material'])
        with patch.object(type(models), '_preview_path', asset):
            catalog = drawing.get_ae_selection_addons(spec, data, True)['catalog']
            accessories = {row['id']: row['preview'] for row in catalog['accessory']}
            self.assertEqual(accessories['sale:A3 资料盒']['mesh'], f'/nodo/contract/drawing/{drawing.id}/selection-preview/{a3.id}/mesh')
            self.assertEqual(accessories['sale:A4 资料盒']['code'], a4.code)
            self.assertEqual(accessories[f'rate:{mismatched.id}']['issue'], '待匹配模型')
            auxiliary = {row['id']: row['preview'] for row in catalog['auxiliary']}
            self.assertEqual(auxiliary[steel.id]['code'], steel.cad_model_id.code)
            self.assertEqual(auxiliary[unlinked.id], {'issue': '暂无三维'})
            self.assertNotIn(stainless.id, auxiliary)
            switched = drawing.get_ae_selection_addons(dict(spec, material='SUS304'), data, True)['catalog']['auxiliary']
            self.assertEqual(next(row['preview']['code'] for row in switched if row['id'] == stainless.id), stainless.cad_model_id.code)
            self.assertEqual(drawing._ae_selection_preview_file(a3.id, 'thumbnail')[0], asset(a3, 'thumbnail'))
            self.assertEqual(drawing._ae_selection_preview_file(steel.cad_model_id.id, 'mesh')[0], asset(steel.cad_model_id, 'mesh'))
            self.assertIsNone(drawing._ae_selection_preview_file(foreign.id, 'mesh'))
            self.assertIsNone(drawing._ae_selection_preview_file(a3.id, 'source'))
            with self.assertRaises(AccessError):
                drawing.with_user(self.other)._ae_selection_preview_file(a3.id, 'mesh')

    @contextmanager
    def coating_geometry(self, design, model):
        status = {'state': 'done', 'files': {'coating': 'coating.json'}, 'run': 'run-' + 'a' * 32}

        def coating_output(path):
            return status if path.name == 'status.json' else COATING_GEOMETRY

        with patch.object(type(model), '_info', return_value={'state': 'done', 'files': ['mesh']}), patch(
                'odoo.addons.nodo_draw.models.workbench.online', return_value=True), patch(
                'odoo.addons.nodo_draw_cost.models.coating.read_json', side_effect=coating_output):
            yield design.request_coating_geometry(design.edit_number, model.id)

    def test_saved_sale_selection_queues_partial_preview_offline(self):
        order = self.order()
        with patch('odoo.addons.nodo_draw.models.workbench.online', return_value=False):
            line = self.save(order)
        job = self.job(line)
        self.assertEqual(len(job), 1)
        self.assertEqual(job.operation, 'preview')
        self.assertFalse(job.preview_user_id)
        [item] = job.payload['parameters']['accessories']
        self.assertEqual((item['definition']['code'], item['face'], item['side']), (A3_CODE, 'door_right', 'inside'))
        self.assertFalse(item['definition']['holes'])
        self.assertEqual(len(line.sudo().nodo_attachments.filtered('selected')), 2)
        status = order.sudo().get_nodo_draw_assembly(line.id)
        self.assertEqual(status['subtotal'], 39.25)
        self.assertIn('MS821', status['lock'])
        self.assertEqual(status['rows'][1]['status'], '待工程核对')
        self.assertEqual(len(self.job(self.save(order, line_id=line.id))), 1)
        self.assertEqual(self.job(line), job)
        preview = job.design_id.with_user(self.engineer)
        with self.assertRaisesRegex(UserError, '装配核对版'):
            preview.apply_design(preview.edit_number, {}, 'generate')

    def test_price_readback_and_model_switch(self):
        order = self.order()
        line = self.save(order)
        original = self.job(line)
        self.book[0].price_per_unit = 18.25
        self.assertEqual(order.sudo().get_nodo_draw_assembly(line.id)['subtotal'], 40.25)
        self.save(order, line_id=line.id)
        self.assertEqual(self.job(line), original)
        self.save(order, a3=0, a4=3, line_id=line.id)
        current = self.job(line)
        self.assertNotEqual(current, original)
        self.assertEqual(current.payload['parameters']['accessories'], [])
        self.assertEqual(A3_CODE, original.payload['parameters']['accessories'][0]['definition']['code'])
        status = order.sudo().get_nodo_draw_assembly(line.id)
        self.assertEqual(status['subtotal'], 33)
        self.assertEqual([row['code'] for row in status['rows']], ['JN-ATT-011'])

    def test_sales_cost_visibility_and_original_workflow(self):
        order = self.order()
        line = self.save(order)
        status = order.get_nodo_draw_assembly(line.id)
        self.assertFalse(status['show_cost'])
        self.assertIsNone(status['subtotal'])
        self.assertIsNone(status['costs'])
        self.assertIsNone(status['workbench'])
        self.assertNotIn('price', status['rows'][0])
        with self.assertRaises(AccessError):
            order.with_user(self.other).get_nodo_draw_assembly(line.id)
        with self.assertRaises(AccessError):
            order.request_nodo_draw_sheet_usage(line.id)
        order.action_nodo_submit_costing()
        self.assertEqual(order.nodo_quote_stage, 'costing')
        statuses = order.sudo()._nodo_rows()[0]['attachments']
        self.assertEqual([(row['name'], row['quantity']) for row in statuses], [('A3 资料盒', 1), ('A4 资料盒', 2)])

    def test_sheet_usage_and_current_costs_on_sales_quote(self):
        order = self.order()
        line = self.save(order)
        order.action_nodo_submit_costing()
        costing = order.with_user(self.costing)
        view = etree.fromstring(costing.get_view(self.env.ref('sale.view_order_form').id, 'form')['arch'])
        self.assertTrue(view.xpath(".//field[@name='nodo_quote_drawing_ids']"))
        self.assertFalse(view.xpath(".//field[@name='invoice_count']"))
        model = self.job(line)
        pending = costing.get_nodo_draw_assembly(line.id)['costs']
        self.assertIsNone(pending['sheet']['amount'])
        self.assertEqual(pending['auxiliary']['amount'], 39.60)
        self.assertIsNone(pending['subtotal'])
        with self.assertRaises(AccessError):
            costing.request_nodo_draw_sheet_usage(line.id + 10000)
        with self.assertRaises(UserError):
            costing.request_nodo_draw_sheet_usage(line.id)

        worker_state = {'sheet_usage': {'state': 'queued'}}

        def job_info(job):
            return worker_state.get(job.operation, {'state': 'done', 'files': ['mesh']})

        def sheet_output(path):
            return {'state': 'done', 'run': 'run-' + 'a' * 32, 'files': {'usage': 'usage.json'}} if path.name == 'status.json' else measure

        with patch.object(type(model), '_info', autospec=True, side_effect=job_info), patch(
                'odoo.addons.nodo_draw_cost.models.workbench.read_json', side_effect=sheet_output):
            usage_id = costing.request_nodo_draw_sheet_usage(line.id)
            usage = self.env['nodo.draw.job'].browse(usage_id)
            self.assertFalse(usage.preview_user_id)
            self.assertEqual(usage.payload['model_token'], model.token)
            self.assertEqual((usage.edit_number, model.payload['parameters']['height']), (model.edit_number, 801))
            self.assertEqual(costing.request_nodo_draw_sheet_usage(line.id), usage_id)
            self.assertEqual(costing.get_nodo_draw_assembly(line.id)['costs']['sheet']['state'], 'queued')
            measure = dict(rows=[dict(key='wrap', name='围板', thickness=1.5, quantity=1, weight=10,
                                      needs_review=True)], weight=10, pieces=1, sheet_profile=usage.payload['sheet_profile'])
            worker_state['sheet_usage'] = {'state': 'done'}
            current = costing.get_nodo_draw_assembly(line.id)['costs']
            self.assertEqual(current['sheet']['amount'], 60)
            self.assertEqual(current['sheet']['rows'][0]['billable_weight'], 12)
            self.assertIn('含试算价', current['sheet']['label'])
            self.assertEqual(current['subtotal'], 138.85)
            self.sheet_rate.price_per_kg = 6
            changed = costing.get_nodo_draw_assembly(line.id)['costs']
            self.assertEqual((changed['sheet']['amount'], changed['subtotal']), (72, 150.85))
            self.assertEqual(costing.request_nodo_draw_sheet_usage(line.id), usage_id)
            self.sheet_rate.active = False
            missing = costing.get_nodo_draw_assembly(line.id)['costs']
            self.assertIsNone(missing['subtotal'])
            self.assertIn('待补价', missing['sheet']['label'])
        self.assertEqual(order.nodo_quote_stage, 'costing')
        self.assertEqual(line.price_unit, 0)
        self.assertFalse(order.sudo().nodo_active_version_id)

    def test_unselected_accessories_and_short_cabinet_standard_prices(self):
        order = self.order()
        line = self.save(order, a3=0, a4=0, height=700)
        self.assertEqual(self.job(line).payload['parameters']['accessories'], [])
        status = order.with_user(self.costing).get_nodo_draw_assembly(line.id)
        self.assertEqual(status['costs']['auxiliary']['amount'], 24.20)
        self.assertEqual(status['costs']['accessory'], {'amount': 0, 'label': '未选配'})
        self.assertIn('MS813 小方锁', [row['name'] for row in status['costs']['auxiliary']['rows']])

    def test_sales_coating_reopens_and_prices_saved_faces(self):
        order = self.order()
        line = self.save(order)
        order.action_nodo_submit_costing()
        model = self.job(line)
        design = model.design_id.with_user(self.engineer)
        costing = order.with_user(self.costing)
        with patch.object(type(design), '_sale_sheet_costs', return_value={'amount': 309.18}):
            initial = costing.get_nodo_draw_assembly(line.id)['costs']
            self.assertEqual(initial['subtotal'], 388.03)
            self.assertIsNone(initial['total'])
            self.assertEqual(initial['coating']['label'], '待确认喷涂面')
            with self.coating_geometry(design, model) as geometry_id:
                args = (design.edit_number, geometry_id)
                result = design.save_coating(*args, 0, COATING_PLAN)
                saved = design.save_coating_version(*args, result['fingerprint'])
                self.assertEqual((result['revision'], saved['total']), (1, 9))
                with self.assertRaises(AccessError):
                    design.with_user(self.costing).save_coating(*args, 1, COATING_PLAN)
            # Reading the sale costs uses the saved measurements after the private CAD output is gone.
            priced = costing.get_nodo_draw_assembly(line.id)['costs']
            self.assertEqual((priced['coating']['area'], priced['coating']['amount'], priced['total']), (.75, 9, 397.03))
            self.assertEqual([(row['key'], row['scope'], row['amount']) for row in priced['coating']['colors']],
                             [(BLUE, '内侧', 4), (GREY, '外侧', 5)])
            self.grey.price_per_m2 = 12
            self.assertEqual(costing.get_nodo_draw_assembly(line.id)['costs']['total'], 398.03)
            self.assertEqual(design.read_coating_version(saved['id'])['snapshot']['total'], 9)
            self.blue.active = False
            missing_rate = costing.with_context(active_test=False).get_nodo_draw_assembly(line.id)['costs']
            self.assertIsNone(missing_rate['total'])
            self.assertIn('1 个色价待补', missing_rate['coating']['label'])
            self.assertEqual(missing_rate['coating']['issues'][0]['issue'], '待补价')
        self.assertIsNone(order.get_nodo_draw_assembly(line.id)['costs'])
        self.assertEqual((order.nodo_quote_stage, line.price_unit), ('costing', 0))

    def test_sales_coating_requires_current_model_and_all_parts(self):
        order = self.order()
        line = self.save(order)
        model = self.job(line)
        design = model.design_id.with_user(self.engineer)
        other_preview = model.copy({'preview_user_id': self.engineer.id})
        with self.coating_geometry(design, model) as geometry_id:
            with self.assertRaisesRegex(UserError, '当前报价行的三维版本'):
                design.request_coating_geometry(design.edit_number, other_preview.id)
            incomplete = dict(default_rate=GREY, parts={'door_right': {'door_right:001': GREY}})
            result = design.save_coating(design.edit_number, geometry_id, 0, incomplete)
            with self.assertRaisesRegex(UserError, '全部板件'):
                design.save_coating_version(design.edit_number, geometry_id, result['fingerprint'])
        costing = order.with_user(self.costing)
        current = costing.get_nodo_draw_assembly(line.id)['costs']['coating']
        self.assertIsNone(current['amount'])
        self.assertEqual(current['issues'][0]['name'], '安装板')
        self.assertIn('1 件待选面', current['label'])
        self.save(order, a3=0, a4=3, line_id=line.id)
        self.assertEqual(costing.get_nodo_draw_assembly(line.id)['costs']['coating']['label'], '待确认喷涂面')
        self.save(order, line_id=line.id)
        self.assertEqual(costing.get_nodo_draw_assembly(line.id)['costs']['coating'], current)

    def record_labor(self, job, user=None, **amounts):
        book = self.env['nodo.cost.labor.measurement']
        if user:
            book = book.with_user(user)
        record = book.with_context(labor_model_batch=job.id).create({
            'design_id': job.design_id.id, 'name': '沐原设备常规加工核对',
            'scope': '板件加工及装配', 'source_note': '对应生产记录及班组核准金额',
            'pricing_mode': 'unit', 'regular_unit': 226.93, 'max_quantity': 5,
            **amounts,
        })
        record.action_approve()
        return record

    @contextmanager
    def labor_mesh(self, job, parts):
        def model_file(path):
            if path.name == 'status.json':
                return {'state': 'done', 'run': 'run-' + 'd' * 32, 'files': {'mesh': 'mesh.json'}}
            return {'parts': parts}

        with patch.object(type(job), '_info', return_value={'state': 'done', 'files': ['mesh']}), patch(
                'odoo.addons.nodo_contract_draw.models.labor_measurement.read_json', side_effect=model_file):
            yield

    @contextmanager
    def cost_trial_mesh(self, line, sheet_review=0, *, register=True):
        model = self.job(line)
        parts = [dict(id=part, volume=500000) for part in AE_DOUBLE_PARTS]
        parts.append(dict(id='a1n1', accessoryId='a1n1', volume=2000000))
        with self.labor_mesh(model, parts), patch.object(
                type(model.design_id), '_sale_sheet_costs', return_value={
                    'amount': 309.18, 'billable': 61.835283, 'trial_count': 0, 'review_count': sheet_review,
                }), patch.object(type(model.design_id), '_sale_coating_costs', return_value={'amount': 31.81, 'reference_count': 0}):
            if register and not self.env['nodo.cost.labor.measurement'].search_count([('model_batch', '=', model.id)]):
                self.record_labor(model, self.costing)
            yield model

    def test_labor_and_internal_freight_versions_keep_per_cabinet_amounts(self):
        sale = self.order()
        line = self.save(sale)
        cost = sale.with_user(self.costing)
        sale.action_nodo_submit_costing()
        manual = {'mode': 'manual', 'manual': 80}
        with self.cost_trial_mesh(line) as job:
            first = cost.get_nodo_draw_assembly(line.id)['trial']
            trial = first['values']
            self.assertEqual((trial['labor']['net_weight'], trial['labor']['amount']), (39.25, 226.93))
            self.assertEqual(trial['labor']['kind'], 'measured')
            self.assertEqual(len(trial['labor']['parts']), 10)
            self.assertEqual(trial['freight']['known'], 61.84)
            self.assertEqual([row['state'] for row in trial['freight']['rows']], ['pending', 'pending'])
            self.assertIsNone(trial['freight']['amount'])
            self.assertIsNone(trial['unit'])
            self.assertEqual(trial['prior'], 419.84)
            auto = cost.save_nodo_cost_trial(line.id, trial['options'], first['fingerprint'])
            self.assertEqual(auto['name'], 'V01')
            priced = cost.get_nodo_draw_assembly(line.id, manual)['trial']
            self.assertEqual((priced['values']['unit'], priced['values']['line']), (726.77, 726.77))
            saved = cost.save_nodo_cost_trial(line.id, manual, priced['fingerprint'])
            self.assertEqual(saved['name'], 'V02')
            self.assertEqual(cost.save_nodo_cost_trial(line.id, manual, priced['fingerprint']), saved)
            with self.assertRaises(AccessError):
                sale.read_nodo_cost_trial(line.id, saved['id'])
            with self.assertRaises(AccessError):
                sale.save_nodo_cost_trial(line.id, manual, priced['fingerprint'])
            with self.assertRaises(ValidationError):
                cost.get_nodo_draw_assembly(line.id, {'mode': 'manual', 'manual': -0.01})
            sale.action_nodo_return_selection()
            self.save(sale, line_id=line.id, quantity=2)
            sale.action_nodo_submit_costing()
            with self.assertRaisesRegex(UserError, '已变化'):
                cost.save_nodo_cost_trial(line.id, manual, priced['fingerprint'])
            two = cost.get_nodo_draw_assembly(line.id)['trial']['values']
            self.assertEqual((two['quantity'], two['model']), (2, job.id))
            self.assertEqual((two['labor']['line'], two['freight']['line'], two['freight']['known_line']), (453.86, 160, 123.68))
            self.assertEqual((two['unit'], two['line']), (726.77, 1453.54))
            self.assertEqual(cost.read_nodo_cost_trial(line.id, auto['id'])['values']['quantity'], 1)
            self.assertEqual(cost.read_nodo_cost_trial(line.id, saved['id'])['values']['line'], 726.77)
        accounting = line.with_user(self.costing)
        self.assertEqual((accounting.nodo_freight_mode, accounting.nodo_freight, accounting.price_unit), ('AUTO', 0, 0))
        self.assertFalse(sale.sudo().nodo_active_version_id)

    def test_auto_cost_freight_counts_only_confirmed_accessory_weights(self):
        sale = self.order()
        line = self.save(sale)
        with self.cost_trial_mesh(line):
            self.book[0].write({'freight_weight_state': 'include', 'freight_weight_kg': 1.5})
            self.book[1].freight_weight_state = 'exclude'
            trial = sale.with_user(self.costing).get_nodo_draw_assembly(line.id)['trial']['values']
            self.assertEqual([row['state'] for row in trial['freight']['rows']], ['include', 'exclude'])
            self.assertEqual(trial['freight']['amount'], 63.34)
            self.assertEqual(trial['unit'], 710.11)

    def test_trial_quote_calculates_cost_and_margins_and_preserves_versions(self):
        sale = self.order()
        line = self.save(sale)
        cost = sale.with_user(self.costing)
        sale.action_nodo_submit_costing()
        manual = dict(mode='manual', manual=80)
        draft = dict(manual, quote=1000)
        with self.cost_trial_mesh(line) as job:
            legacy = cost.get_nodo_draw_assembly(line.id, manual)['trial']
            old = cost.save_nodo_cost_trial(line.id, manual, legacy['fingerprint'])
            pending = cost.get_nodo_draw_assembly(line.id, dict(mode='auto', manual=None, quote=1000))['trial']['values']
            self.assertEqual((pending['options']['quote'], pending['pricing']['tax_base'], pending['unit']), (1000, None, None))
            first = cost.get_nodo_draw_assembly(line.id, draft)['trial']
            priced = first['values']
            self.assertEqual(priced['pricing'], dict(
                rates=dict(manufacturing=4, management=5, tax=15), manufacturing=40, management=50,
                tax_base=500.16, tax=75.02, gross_margin=23.32, net_margin=10.82, error='',
            ))
            self.assertEqual((priced['unit'], priced['line']), (891.79, 891.79))
            one = cost.save_nodo_cost_trial(line.id, draft, first['fingerprint'])
            self.assertEqual(cost.get_nodo_draw_assembly(line.id)['trial']['current'], one)
            sale.action_nodo_return_selection()
            self.save(sale, line_id=line.id, quantity=2)
            sale.action_nodo_submit_costing()
            second = cost.get_nodo_draw_assembly(line.id)['trial']
            two = cost.save_nodo_cost_trial(line.id, draft, second['fingerprint'])
            reopened = cost.read_nodo_cost_trial(line.id, two['id'])['values']
            self.assertEqual((reopened['quantity'], reopened['model'], reopened['unit'], reopened['line']),
                             (2, job.id, 891.79, 1783.58))
            self.assertEqual(reopened['options'], draft)
            self.assertEqual(reopened['pricing'], priced['pricing'])
            self.assertEqual(cost.read_nodo_cost_trial(line.id, one['id'])['values'], priced)
            self.assertEqual(cost.read_nodo_cost_trial(line.id, old['id'])['values'], legacy['values'])
            self.assertNotIn('pricing', legacy['values'])
        self.assertEqual(line.price_unit, 0)
        self.assertFalse(sale.sudo().nodo_active_version_id)

    def test_trial_quote_rejects_negative_tax_base_and_accepts_zero(self):
        sale = self.order()
        line = self.save(sale)
        cost = sale.with_user(self.costing)
        sale.action_nodo_submit_costing()
        with self.cost_trial_mesh(line):
            draft = dict(mode='manual', manual=80, quote=499.83)
            trial = cost.get_nodo_draw_assembly(line.id, draft)['trial']
            self.assertFalse(trial['can_save'])
            self.assertEqual(trial['values']['pricing']['tax_base'], -0.01)
            self.assertIsNone(trial['values']['unit'])
            with self.assertRaisesRegex(ValidationError, '税基为负'):
                cost.save_nodo_cost_trial(line.id, draft, trial['fingerprint'])
            self.assertFalse(line.sudo().nodo_draw_cost_version_id)
            with self.assertRaisesRegex(ValidationError, '大于零'):
                cost.get_nodo_draw_assembly(line.id, dict(draft, quote=0))
            zero = dict(draft, quote=499.84)
            trial = cost.get_nodo_draw_assembly(line.id, zero)['trial']
            pricing = trial['values']['pricing']
            self.assertEqual((pricing['tax_base'], pricing['tax'], pricing['error']), (0, 0, ''))
            self.assertLess(pricing['net_margin'], 0)
            self.assertEqual(cost.save_nodo_cost_trial(line.id, zero, trial['fingerprint'])['name'], 'V01')
            self.book[1].price_per_unit = 0
            incomplete = cost.get_nodo_draw_assembly(line.id)['trial']['values']
            self.assertEqual(incomplete['components']['accessory'], 17.25)
            self.assertIsNone(incomplete['pricing']['tax_base'])
            self.assertIsNone(incomplete['unit'])

    def test_sales_quote_cost_access_and_unselected_rows(self):
        sale = self.order()
        cost = sale.with_user(self.costing)
        self.assertEqual(cost.get_nodo_sales_quote_cost_lines()['rows'], [])
        with self.assertRaises(AccessError):
            sale.get_nodo_sales_quote_cost_lines()
        sale.save_selection_line(dict(product_id=self.cabinet.id, quantity=1))
        pending = cost.get_nodo_sales_quote_cost_lines()['rows'][0]
        self.assertEqual((pending['kind'], pending['spec'], pending['amount']), ('selection', '', None))
        legacy_line = self.save(sale, height=700).filtered(lambda line: line.nodo_height == 700)
        original = cost.get_nodo_sales_quote_cost_lines()['rows'][-1]
        self.assertEqual((original['id'], original['kind'], original['coefficient']), (legacy_line.id, 'original', 1))
        with self.assertRaises(AccessError):
            cost.preview_nodo_sales_quote_cost(self.save(self.order()).id)

    def test_sales_quote_cost_previews_quantity_and_keeps_saved_versions(self):
        sale = self.order()
        line = self.save(sale)
        cost = sale.with_user(self.costing)
        approval = sale.with_user(self.approver)
        draft = dict(mode='manual', manual=80, quote=1000)
        tax = self.env['account.tax'].create(dict(
            name='报价拆税验收', amount_type='percent', amount=13, type_tax_use='sale',
            price_include_override='tax_included',
        ))
        # Fixture tax settings match a price-inclusive sale; trial calculation itself reads the line's taxes.
        self.cabinet.taxes_id = tax
        line._compute_tax_ids()
        self.assertEqual(cost.get_nodo_sales_quote_cost_lines()['rows'][0]['kind'], 'ae')
        with self.cost_trial_mesh(line):
            one = cost.preview_nodo_sales_quote_cost(line.id, draft)
            self.assertTrue(one['can_preview'])
            self.assertFalse(one['can_save'])
            self.assertEqual((one['values']['quantity'], one['values']['line']), (1, 891.79))
            sale.action_nodo_submit_costing()
            one = cost.preview_nodo_sales_quote_cost(line.id, draft)
            saved = cost.save_nodo_cost_trial(line.id, draft, one['fingerprint'], one['basis_fingerprint'])
            self.assertEqual(one['customer_totals']['total'], 1000)
            self.assertAlmostEqual(one['customer_totals']['untaxed'] + one['customer_totals']['tax'], 1000)
            two = cost.preview_nodo_sales_quote_cost(line.id, draft, 2)
            self.assertEqual((two['values']['quantity'], two['values']['unit'], two['values']['line']), (2, 891.79, 1783.58))
            self.assertEqual(two['customer_totals']['total'], 2000)
            self.assertFalse(two['can_save'])
            with self.assertRaisesRegex(UserError, '数量、版次或成本已变化'):
                cost.save_nodo_cost_trial(line.id, draft, two['fingerprint'], two['basis_fingerprint'])
            changed = cost.preview_nodo_sales_quote_cost(line.id, dict(mode='manual', manual=100, quote=1050))
            self.assertEqual(changed['values']['unit'], 920.79)
            self.assertEqual(changed['values']['pricing']['tax_base'], 530.16)
            self.assertGreater(changed['values']['pricing']['net_margin'], one['values']['pricing']['net_margin'])
            restored = cost.preview_nodo_sales_quote_cost(line.id)
            self.assertEqual(restored['values'], one['values'])
            self.assertEqual(restored['current'], saved)
            self.assertEqual(approval.read_nodo_cost_trial(line.id, saved['id'])['basis'], restored['basis'])
            self.assertFalse(approval.preview_nodo_sales_quote_cost(line.id)['can_preview'])
            with self.assertRaises(AccessError):
                approval.preview_nodo_sales_quote_cost(line.id, draft, 2)
            with self.assertRaisesRegex(ValidationError, '正整数'):
                cost.preview_nodo_sales_quote_cost(line.id, draft, 1.5)
        self.assertEqual((line.product_uom_qty, line.price_unit), (1, 0))
        self.assertEqual(line.sudo().nodo_draw_cost_version_id.id, saved['id'])
        self.assertFalse(sale.sudo().nodo_active_version_id)

    def test_workbench_uses_the_same_sale_version_and_freezes_review_basis(self):
        sale = self.order()
        line = self.save(sale)
        design = line.sudo().nodo_draw_design_id
        work = design.with_user(self.workbench_costing)
        cost = sale.with_user(self.costing)
        draft = dict(mode='manual', manual=80, quote=1000)
        edit = design.edit_number
        with self.cost_trial_mesh(line, sheet_review=5) as model:
            data = work.workbench_quote_summary(edit, model.id, draft)
            self.assertTrue(data['can_preview'])
            self.assertFalse(data['editable'])
            self.assertFalse(data['can_save'])
            self.assertEqual(data['values'], cost.get_nodo_draw_assembly(line.id, draft)['trial']['values'])
            self.assertEqual(design.with_user(self.engineer).workbench_quote_summary(edit, model.id), {'allowed': False})
            sale.action_nodo_submit_costing()
            data = work.workbench_quote_summary(edit, model.id, draft)
            self.assertTrue(data['can_save'])
            with self.assertRaisesRegex(ValidationError, '销售报价行的台数'):
                work.workbench_quote_summary(edit, model.id, draft, 2)
            with self.assertRaises(AccessError):
                design.with_user(self.workbench_approval).save_workbench_quote_version(
                    edit, model.id, draft, None, data['fingerprint'], data['basis_fingerprint'],
                )
            version = work.save_workbench_quote_version(
                edit, model.id, draft, None, data['fingerprint'], data['basis_fingerprint'],
            )
            self.assertEqual(version, line.sudo().nodo_draw_cost_version_id._header())
            saved = work.read_workbench_quote_version(version['id'])
            self.assertEqual(saved, cost.read_nodo_cost_trial(line.id, version['id']))
            self.assertEqual(saved['basis']['costs']['sheet']['review_count'], 5)
            self.assertEqual(work.workbench_quote_summary(edit, model.id)['current'], version)
            self.book[0].source_note = '新采购依据'
            with self.assertRaisesRegex(UserError, '量测或价格依据已变化'):
                work.save_workbench_quote_version(
                    edit, model.id, draft, None, data['fingerprint'], data['basis_fingerprint'],
                )
            self.assertEqual(work.read_workbench_quote_version(version['id']), saved)
            approval = design.with_user(self.workbench_approval)
            approval_view = approval.workbench_quote_summary(edit, model.id)
            self.assertFalse(approval_view['can_preview'])
            self.assertFalse(approval_view['editable'])
            with self.assertRaises(AccessError):
                approval.workbench_quote_summary(edit, model.id, draft)
            self.assertEqual(approval.read_workbench_quote_version(version['id']), saved)

            sale.action_nodo_return_selection()
            temporary = dict(draft, quote=1050, manual=100)
            preview = work.workbench_quote_summary(edit, model.id, temporary)
            self.assertTrue(preview['can_preview'])
            self.assertFalse(preview['can_save'])
            self.assertEqual(preview['values']['unit'], 920.79)
            self.assertEqual(preview['values']['options'], temporary)
            with self.assertRaisesRegex(UserError, '当前报价阶段'):
                work.save_workbench_quote_version(
                    edit, model.id, temporary, None, preview['fingerprint'], preview['basis_fingerprint'],
                )
            restored = work.workbench_quote_summary(edit, model.id)
            self.assertEqual(restored['values'], saved['values'])
            self.assertEqual(restored['versions'], [version])
            self.assertEqual(work.read_workbench_quote_version(version['id']), saved)
        self.verify_empty_formal_quote(cost, line)

    def test_independent_design_saves_internal_versions_by_cabinet(self):
        DrawDesign = self.env['nodo.draw.design']
        design = DrawDesign.browse(DrawDesign.handoff_bom(dict(
            source='AE-101', title='沐原单门基础柜', kind='single', quantity=1, lines=[], width=380, depth=210, height=300,
        ))['design_id'])
        job = design._create_sale_model_job()
        work = design.with_user(self.workbench_costing)
        draft = dict(mode='manual', manual=80, quote=1000)
        parts = [dict(id=part, volume=500000) for part in AE_SINGLE_PARTS]
        parts.extend([dict(id='hinge_top', thickness=1.5, volume=697),
                      dict(id='stud_0', volume=1608)])
        with self.labor_mesh(job, parts), patch.object(
                type(work), '_cabinet_sheet_costs', return_value={'amount': 275.32, 'billable': 55.063}), patch.object(
                type(work), '_quote_design_coating', return_value={'amount': 31.81}):
            measurement = self.record_labor(job, self.workbench_costing, pricing_mode='batch', regular_total=200,
                                            measured_quantity=2, max_quantity=2, exception_total=30)
            first = work.workbench_quote_summary(design.edit_number, job.id, draft, 1)
            self.assertIsNone(first['sale'])
            self.assertTrue(first['can_save'])
            self.assertEqual((first['values']['labor']['amount'], first['values']['labor']['line']), (100, 100))
            self.assertEqual(len(first['values']['labor']['parts']), 7)
            self.assertEqual(first['values']['labor']['net_weight'], 27.475)
            self.assertEqual(first['values']['labor']['evidence']['id'], measurement.id)
            one = work.save_workbench_quote_version(
                design.edit_number, job.id, draft, 1, first['fingerprint'], first['basis_fingerprint'],
            )
            second = work.workbench_quote_summary(design.edit_number, job.id, draft, 2)
            self.assertEqual((second['values']['labor']['amount'], second['values']['labor']['line']), (100, 200))
            self.assertAlmostEqual(second['values']['line'], 2 * first['values']['unit'])
            two = work.save_workbench_quote_version(
                design.edit_number, job.id, draft, 2, second['fingerprint'], second['basis_fingerprint'],
            )
            self.assertEqual((one['name'], two['name']), ('V01', 'V02'))
            self.assertEqual(work.workbench_quote_summary(design.edit_number, job.id)['current'], two)
            unmatched = work.workbench_quote_summary(design.edit_number, job.id, draft, 3)
            self.assertEqual(unmatched['values']['labor']['label'], '人工批量待核对')
            hole = dict(id='H1', face='mount', type='circle', u=80, v=90, diameter=10)
            design.write(dict(edit_number=2, settings=dict(design.settings, holes=[hole])))
            revised = design._create_sale_model_job()
            changed = work.workbench_quote_summary(design.edit_number, revised.id, draft, 1)
            self.assertEqual(changed['values']['labor']['label'], '人工适用性待核对')
            self.assertIsNone(changed['values']['labor']['amount'])
            self.assertNotEqual(changed['values']['labor']['key'], first['values']['labor']['key'])
            measurement.action_retire()
            reopened = work.read_workbench_quote_version(one['id'])['values']
            self.assertEqual(reopened, first['values'])
            self.assertEqual(reopened['labor']['evidence']['exception_total'], 30)
        self.assertFalse(self.env['nodo.contract.cost.trial'].search_count([]))

    def test_labor_estimate_and_reference_keep_sale_and_workbench_in_sync(self):
        self.verified_local_rates()
        sale = self.order()
        line = self.save(sale)
        sale.action_nodo_submit_costing()
        cost = sale.with_user(self.costing)
        fixed = dict(mode='manual', manual=80, quote=1000)
        with self.cost_trial_mesh(line, register=False) as job:
            pending = cost.preview_nodo_sales_quote_cost(line.id, fixed)
            labor = pending['values']['labor']
            self.assertEqual(labor['label'], '待录入实测人工')
            self.assertIsNone(pending['values']['unit'])
            reference = self.record_labor(job, self.costing, nature='reference', regular_unit=100)
            self.save_local_input(cost, line)
            with self.assertRaisesRegex(UserError, '人工含试算参考'):
                cost.action_nodo_calculate()
            with self.assertRaises(UserError):
                reference.regular_unit = 1
            with self.assertRaises(AccessError):
                reference.with_user(self.seller).read(['unit_amount'])
            with self.assertRaises(AccessError):
                reference.with_user(self.approver).action_retire()
            reference.action_retire()

            draft = dict(fixed, labor_estimate=dict(amount=120, reason='按沐原设备同类板件加工记录估算',
                                                   key=labor['key'], quantity=1))
            with self.assertRaises(AccessError):
                sale.with_user(self.approver).get_nodo_draw_assembly(line.id, draft)
            work = job.design_id.with_user(self.workbench_costing)
            estimate = work.workbench_quote_summary(job.edit_number, job.id, draft)
            self.assertEqual(estimate['values'], cost.preview_nodo_sales_quote_cost(line.id, draft)['values'])
            self.assertEqual(estimate['values']['labor']['kind'], 'estimate')
            self.assertIsNone(cost.preview_nodo_sales_quote_cost(line.id, draft, 2)['values']['labor']['amount'])
            saved = work.save_workbench_quote_version(job.edit_number, job.id, draft, None, estimate['fingerprint'],
                                                      estimate['basis_fingerprint'])
            self.assertEqual(cost.read_nodo_cost_trial(line.id, saved['id'])['values']['labor']['amount'], 120)
            cost.action_nodo_calculate()
            self.assertEqual(sale.nodo_quote_stage, 'costing')
            self.assertEqual(sale.sudo().nodo_active_version_id.pricing_data[str(line.id)]['cost_snapshot']['trial']
                             ['labor']['evidence']['source_note'], draft['labor_estimate']['reason'])
            actual = self.record_labor(job, self.costing, regular_unit=112)
            next_sale = self.order()
            next_line = self.save(next_sale, quantity=2)
            next_sale.action_nodo_submit_costing()
            self.assertNotEqual(self.job(next_line), job)
            next_trial = next_sale.with_user(self.costing).preview_nodo_sales_quote_cost(next_line.id, fixed)
            reused = next_trial['values']['labor']
            self.assertEqual((reused['amount'], reused['line'], reused['evidence']['id']), (112, 224, actual.id))

    def test_legacy_labor_snapshot_remains_readable_for_existing_trial(self):
        sale = self.order()
        line = self.save(sale)
        sale.action_nodo_submit_costing()
        cost = sale.with_user(self.costing)
        with self.cost_trial_mesh(line, register=False):
            draft = dict(mode='manual', manual=80, quote=1000)
            values = cost.get_nodo_draw_assembly(line.id, draft)['trial']['values']
            values['labor'] = dict(base=20, rate=2, adjustment=1, amount=100, line=100, label='规则试算',
                                   net_weight=40, parts=[], reference={'weight': 62.4})
            version = self.env['nodo.contract.cost.trial'].create(dict(
                line_id=line.id, number=1, payload=values, fingerprint=trial_fingerprint(values),
            ))
            with workflow_change():
                line.sudo().write({'nodo_draw_cost_version_id': version.id})
            self.assertEqual(cost.read_nodo_cost_trial(line.id, version.id)['values'], values)
            self.assertEqual(cost.get_nodo_draw_assembly(line.id)['trial']['values']['labor'], values['labor'])
            self.assertIsNone(cost.get_nodo_draw_assembly(line.id, draft)['trial']['values']['labor']['amount'])
            with self.assertRaisesRegex(UserError, '重新核对人工'):
                cost.action_nodo_calculate()

    def verified_local_rates(self):
        # Prices take their numeric values from the isolated fixtures above.
        self.book.write({'basis': 'business'})
        self.env['nodo.cost.auxiliary.price'].search([('company_id', '=', self.env.company.id)]).write({'basis': 'business'})

    def save_local_input(self, order, line, quote=1000):
        draft = dict(mode='manual', manual=80, quote=quote)
        trial = order.get_nodo_draw_assembly(line.id, draft)['trial']
        return order.save_nodo_cost_trial(line.id, draft, trial['fingerprint'])

    def test_existing_calculate_accepts_ae_local_costs_and_freezes_approved_quote(self):
        self.verified_local_rates()
        sale = self.order()
        drawing = self.drawing(sale)
        drawing.write(dict(width_mm=1000, depth_mm=300, height_mm=801, quantity=2,
                           ae_selection_data=dict(kind='double', reviewed=['height_mm', 'material', 'coating_type']),
                           accessory_selection_data=dict(choices={'A3 资料盒': True, 'A4 资料盒': True},
                               allocations=[dict(name='A3 资料盒', quantity=1), dict(name='A4 资料盒', quantity=2)])))
        drawing.action_confirm_selection()
        line = drawing.order_line_id
        cost = sale.with_user(self.costing)
        approval = sale.with_user(self.approver)
        sale.action_nodo_submit_costing()
        self.assertEqual(sale.document_tax_mode, 'tax_included')
        with self.cost_trial_mesh(line) as job:
            with self.assertRaisesRegex(UserError, '保存成本试算'):
                cost.action_nodo_calculate()
            first = self.save_local_input(cost, line)
            detail = cost.get_nodo_quote_workbench_detail()
            self.assertTrue(detail['can_calculate'])
            self.assertEqual(detail['rows'][0]['mesh']['batch'], job.id)
            component = next(item for item in detail['rows'][0]['cost_items'] if item['key'] == 'accessory')
            self.assertEqual(component['amount'], 39.25)
            with self.assertRaises(AccessError):
                sale.action_nodo_calculate()
            cost.action_nodo_calculate()
            old = cost.nodo_active_version_id
            source = old.sudo().nodo_workbench_drawings[0]
            self.assertEqual(old.sudo()._nodo_workbench_source(source['attachment_id']).raw.content, drawing.file_data.content)
            self.assertEqual(old.pricing_data[str(line.id)]['cost_version_id'], first['id'])
            self.assertEqual(line.price_total, 2000)
            self.assertEqual(old.customer_document['total'], 2000)
            self.assertEqual(old.customer_document['lines'][0]['unit'], '台')
            self.assertIn('柜价已含运费', old.customer_document['lines'][0]['remark'])
            result = old.pricing_data[str(line.id)]
            self.assertEqual(result['source'], 'ae_202')
            self.assertEqual(result['cost_snapshot']['trial']['unit'], 891.79)
            self.assertEqual(result['cost_snapshot']['trial']['line'], 1783.58)
            self.assertIn('23.32%', old.cost_summary)
            with self.assertRaises(UserError):
                sale.action_nodo_quote_excel()
            self.save_local_input(cost, line, 1020)
            self.assertFalse(cost.nodo_active_version_id)
            self.assertEqual(line.price_unit, 0)
            cost.action_nodo_calculate()
            self.assertEqual(self.job(line), job)
            old_view = cost.get_nodo_quote_workbench_detail(old.id)
            self.assertEqual(old_view['version_price'], 2000)
            self.assertEqual(old_view['rows'][0]['subtotal'], 2000)
            self.assertTrue(old_view['rows'][0]['drawings'][0]['src'].endswith(f"/source/{source['attachment_id']}"))
            self.assertTrue(old_view['rows'][0]['history_costs'])
            self.assertFalse(old_view['can_calculate'])
            self.assertFalse(sale.get_nodo_quote_workbench_detail(old.id)['rows'][0]['history_costs'])
            sale.action_nodo_submit_approval()
            self.book[0].price_per_unit = 18.25
            with self.assertRaisesRegex(UserError, '成本依据已变化'):
                approval.action_nodo_approve()
            self.book[0].price_per_unit = 17.25
            approval.action_nodo_approve()
            self.book[0].price_per_unit = 18.25
            self.assertEqual(sale._nodo_customer_document()['total'], 2040)
            self.assertEqual(old.customer_document['total'], 2000)
            self.assertFalse(old.with_user(self.seller).has_access('read'))
            frozen = approval.preview_nodo_sales_quote_cost(line.id)
            self.assertFalse(frozen['can_preview'])
            self.assertEqual(frozen['frozen'], approval.nodo_active_version_id.name)
            self.assertEqual(frozen['values']['unit'],
                             approval.nodo_active_version_id.pricing_data[str(line.id)]['cost_snapshot']['trial']['unit'])
            self.assertEqual(approval.get_nodo_sales_quote_cost_lines()['formal']['included'], 2040)

    def test_existing_calculate_blocks_provisional_costs_even_after_save(self):
        sale = self.order()
        line = self.save(sale)
        cost = sale.with_user(self.costing)
        sale.action_nodo_submit_costing()
        with self.cost_trial_mesh(line, sheet_review=1):
            self.save_local_input(cost, line)
            with self.assertRaisesRegex(UserError, '板料展开面积待校核.*辅材含参考价.*附件含参考价'):
                cost.action_nodo_calculate()
            self.verify_empty_formal_quote(cost, line)
            self.verified_local_rates()
            with self.assertRaisesRegex(UserError, '板料展开面积待校核'):
                cost.action_nodo_calculate()
        with self.cost_trial_mesh(line):
            self.book[1].price_per_unit = 0
            with self.assertRaisesRegex(UserError, '附件价格'):
                cost.action_nodo_calculate()
            self.verify_empty_formal_quote(cost, line)

    def verify_empty_formal_quote(self, cost, line):
        self.assertFalse(cost.nodo_active_version_id)
        self.assertEqual(line.price_unit, 0)
