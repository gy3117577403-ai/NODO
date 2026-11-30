from contextlib import contextmanager
from unittest.mock import patch

from lxml import etree

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

from odoo.addons.nodo_draw_cost.auxiliary_rules import HINGE, SEAL, standard_rows

from ..models.cost_trial import AE_PLATES
from ..models.sale_order import A3_ASSET, A3_CODE, A3_SPEC


GREY = 'RAL7035|gloss'
BLUE = 'RAL5015|orange'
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

    @contextmanager
    def cost_trial_mesh(self, line, sheet_review=0):
        model = self.job(line)
        parts = [dict(id=part, volume=500000) for _, identities in AE_PLATES.values() for part in identities]
        parts.append(dict(id='a1n1', accessoryId='a1n1', volume=2000000))

        def model_file(path):
            if path.name == 'status.json':
                return {'state': 'done', 'run': 'run-' + 'd' * 32, 'files': {'mesh': 'mesh.json'}}
            return {'parts': parts}

        with patch.object(type(model), '_info', return_value={'state': 'done', 'files': ['mesh']}), patch(
                'odoo.addons.nodo_contract_draw.models.cost_trial.read_json', side_effect=model_file), patch.object(
                type(model.design_id), '_sale_sheet_costs', return_value={
                    'amount': 309.18, 'billable': 61.835283, 'trial_count': 0, 'review_count': sheet_review,
                }), patch.object(type(model.design_id), '_sale_coating_costs', return_value={'amount': 31.81, 'reference_count': 0}):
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
            self.assertEqual(trial['labor']['reference']['weight'], 62.4)
            self.assertEqual(trial['labor']['parts'][-1]['quantity'], 4)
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
        design = self.env['nodo.draw.design'].search([('source', '=', 'AE-202')], limit=1)
        job = self.env['nodo.draw.job'].create(dict(
            design_id=design.id, company_id=design.company_id.id, operation='preview', version=0,
            edit_number=design.edit_number, payload=design._job_payload(design.settings, 'preview', 0),
        ))
        work = design.with_user(self.workbench_costing)
        draft = dict(mode='manual', manual=80, quote=1000)
        parts = [dict(id=part, volume=500000) for _, identities in AE_PLATES.values() for part in identities]
        status = {'state': 'done', 'run': 'run-' + 'b' * 32, 'files': {'mesh': 'mesh.json'}}

        def model_file(path):
            return status if path.name == 'status.json' else {'parts': parts}

        with patch.object(type(job), '_info', return_value={'state': 'done', 'files': ['mesh']}), patch(
                'odoo.addons.nodo_contract_draw.models.cost_trial.read_json', side_effect=model_file), patch.object(
                type(work), '_cabinet_sheet_costs', return_value={'amount': 275.32, 'billable': 55.063}), patch.object(
                type(work), '_quote_design_coating', return_value={'amount': 31.81}):
            first = work.workbench_quote_summary(design.edit_number, job.id, draft, 1)
            self.assertIsNone(first['sale'])
            self.assertTrue(first['can_save'])
            self.assertEqual(first['values']['labor']['amount'], 226.93)
            one = work.save_workbench_quote_version(
                design.edit_number, job.id, draft, 1, first['fingerprint'], first['basis_fingerprint'],
            )
            second = work.workbench_quote_summary(design.edit_number, job.id, draft, 2)
            self.assertAlmostEqual(second['values']['line'], 2 * first['values']['unit'])
            two = work.save_workbench_quote_version(
                design.edit_number, job.id, draft, 2, second['fingerprint'], second['basis_fingerprint'],
            )
            self.assertEqual((one['name'], two['name']), ('V01', 'V02'))
            self.assertEqual(work.workbench_quote_summary(design.edit_number, job.id)['current'], two)
            self.assertEqual(work.read_workbench_quote_version(one['id'])['values'], first['values'])
        self.assertFalse(self.env['nodo.contract.cost.trial'].search_count([]))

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
        line = self.save(sale, quantity=2)
        cost = sale.with_user(self.costing)
        approval = sale.with_user(self.approver)
        sale.action_nodo_submit_costing()
        self.assertEqual(sale.document_tax_mode, 'tax_included')
        with self.cost_trial_mesh(line):
            with self.assertRaisesRegex(UserError, '保存成本试算'):
                cost.action_nodo_calculate()
            first = self.save_local_input(cost, line)
            with self.assertRaises(AccessError):
                sale.action_nodo_calculate()
            cost.action_nodo_calculate()
            old = cost.nodo_active_version_id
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
