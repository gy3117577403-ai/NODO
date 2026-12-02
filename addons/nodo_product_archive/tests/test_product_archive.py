from contextlib import contextmanager
from functools import partial
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged

from odoo.addons.nodo_contract_draw.models.release_artifacts import digest, json_bytes
from odoo.addons.nodo_contract_draw.models.quote_deletion import remove_quote_cad_output
from odoo.addons.nodo_contract_draw.models.sale_order import A3_ASSET, A3_CODE, A3_SPEC, AE_LOCAL_SOURCE
from odoo.tools.binary import BinaryBytes
from odoo.addons.nodo_contract_draw.tests.customer_archive_history_fixture import HISTORY_REFERENCE, CustomerArchiveHistoryFixture
from odoo.addons.nodo_contract_draw.tests.test_quote_model_archive import preview_mesh
from odoo.addons.nodo_contract.models.workflow import workflow_change
from odoo.addons.nodo_draw.models.standard_drawings import sheet_profile


@tagged('nodo', 'post_install', '-at_install')
class TestProductArchive(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.case = CustomerArchiveHistoryFixture(cls.env)
        cls.case.product.taxes_id = cls.case.tax
        cls.archive = cls.env['nodo.product.archive']
        cls.env['nodo.draw.design'].handoff_bom(dict(
            source='AE-202', title='双门基础柜', kind='double', quantity=1,
            width=1000, depth=300, height=700, lines=[],
        ))
        for code, name, specification in ((A3_CODE, 'A3 资料盒', A3_SPEC), ('JN-ATT-011', 'A4 资料盒', 'A4 · 碳钢')):
            price = cls.env['nodo.cost.accessory.price'].create(dict(
                code=code, name=name, specification=specification, unit='piece', price_per_unit=10,
            ))
            cls.env['product.product'].create(dict(
                name=name, company_id=cls.env.company.id, nodo_quote_accessory_name=name,
                nodo_draw_accessory_price_id=price.id,
            ))
            cls.env['nodo.draw.accessory'].create(dict(
                code=code, name=name, company_id=cls.env.company.id, version=1, category='柜内安装',
                state='pending', preview_key=f'{code.lower()}-v1', definition={'kind': 'step', 'assetHash': A3_ASSET},
            ))
        cls.first_order = cls.case.make_quote(HISTORY_REFERENCE)
        cls.issue(cls.first_order, 720)
        cls.first_order.with_user(cls.case.approval).action_nodo_return_selection()
        cls.issue(cls.first_order, 768, with_a3=True)
        cls.case.accept(cls.first_order, cls.case.new_year_start)
        cls.case.confirm(cls.first_order, cls.case.new_year_start)
        cls.other_order = cls.case.make_quote(HISTORY_REFERENCE, cls.case.homonym, cls.case.other)
        cls.issue(cls.other_order, 800, with_model=False)
        cls.other_order_v1 = cls.archive.search([('order_id', '=', cls.other_order.id)])
        cls.v2, cls.v1 = cls.archive.search([('order_id', '=', cls.first_order.id)])

    @classmethod
    def issue(cls, order, price, *, with_a3=False, with_model=True):
        order.save_selection_line(dict(
            line_id=order.order_line.id, product_id=cls.case.product.id,
            width_mm=1000, depth_mm=300, height_mm=801, quantity=1,
            accessory_selection_data=dict(
                choices={'A3 资料盒': with_a3, 'A4 资料盒': with_a3},
                allocations=[dict(name='A3 资料盒', quantity=1), dict(name='A4 资料盒', quantity=2)],
            ),
        ))
        with cls.model_ready(order, with_model):
            cls.case.issue(order, price, cls.case.previous_year_end)

    @classmethod
    @contextmanager
    def model_ready(cls, order, ready):
        if not ready:
            yield
            return

        def mesh_record():
            return cls.env['nodo.contract.quote.model.archive']._for_version(order.sudo().nodo_active_version_id)

        def read(path):
            if path.name == 'status.json':
                return dict(state='done', run='run-' + 'a' * 32, files={'mesh': 'mesh.json'})
            return mesh_record().job_id.payload

        module = 'odoo.addons.nodo_contract_draw.models.quote_model_artifacts'
        with (patch(f'{module}.read_json', side_effect=read),
              patch(f'{module}.candidate_file', side_effect=lambda *_: json_bytes(preview_mesh(mesh_record().payload)))):
            yield

    def test_menu_moved_with_native_product_action(self):
        root = self.env.ref('nodo_product_archive.menu_root')
        self.assertFalse(root.parent_id)
        self.assertEqual(self.env.ref('sale.product_menu_catalog').parent_id, root)
        self.assertFalse(self.env.ref('sale.product_menu_catalog').active)
        self.assertEqual(self.env.ref('sale.menu_product_template_action').action, self.env.ref('sale.product_template_action'))
        menu = self.env.ref('nodo_product_archive.menu_base_models')
        self.assertEqual(menu.parent_id, root)
        self.assertEqual(menu.action.path, 'base-cabinet-models')

    def test_quote_delete_removes_versions_drawings_and_private_cad_outputs(self):
        quote = self.case.make_quote(HISTORY_REFERENCE)
        self.issue(quote, 740, with_a3=True)
        order = quote.sudo()
        version = order.nodo_active_version_id
        design = order.order_line.nodo_draw_design_id
        job = design._sale_model_job()
        product_history = self.archive.search([('version_id', '=', version.id)])
        model_archive = self.env['nodo.contract.quote.model.archive']._for_version(version)
        originals = order.order_line.nodo_handoff_drawing_id
        self.assertTrue(model_archive.archive_kind and originals and product_history)
        summary = self.env['nodo.draw.quote.cost.version'].create(dict(
            design_id=design.id, number=1, fingerprint='quote-delete', payload={'design': design.id}, basis_snapshot={'source': 'quote'},
        ))
        trial = self.env['nodo.contract.cost.trial'].create(dict(
            line_id=order.order_line.id, number=1, fingerprint='quote-delete', payload={'design': design.id},
        ))
        with TemporaryDirectory() as directory, patch('odoo.addons.nodo_draw.models.workbench.EXCHANGE', Path(directory)):
            queued = job._folder()
            queued.mkdir()
            (queued / 'request.json').write_bytes(json_bytes(job.payload))
            self.assertIn('CAD', order.get_nodo_quote_delete_impact()['blocker'])
            with self.assertRaisesRegex(UserError, 'CAD'):
                order.action_nodo_permanently_delete_quote('')
            self.assertTrue(order.exists())
            (queued / 'status.json').write_bytes(json_bytes({'state': 'done'}))
            untouched = self.first_order.sudo().order_line.nodo_draw_design_id._sale_model_job()._folder()
            untouched.mkdir()
            impact = order.get_nodo_quote_delete_impact()
            self.assertFalse(impact['blocker'])
            self.assertIn({'label': '报价工程', 'count': 1}, impact['items'])
            callbacks = type(self.env.cr.postcommit)
            with patch.object(callbacks, 'add', autospec=True) as register:
                order.action_nodo_permanently_delete_quote(impact['token'])
            cleanup, = (task for _queue, task in (call.args for call in register.call_args_list)
                        if isinstance(task, partial) and task.func is remove_quote_cad_output)
            self.assertTrue(queued.is_dir())
            cleanup()
            self.assertFalse(queued.exists())
            self.assertTrue(untouched.exists())

        for record in (order, version, design, job, originals, model_archive, summary, trial, product_history):
            self.assertFalse(record.exists())
        self.assertTrue(self.first_order.exists() and self.v2.exists())

    def test_quote_delete_reports_history_used_by_another_quote(self):
        following = self.case.make_quote('复用原报价配置', self.case.homonym).sudo()
        with workflow_change():
            following.write({'nodo_product_source_id': self.other_order_v1.id})
        source = self.other_order.sudo()
        impact = source.get_nodo_quote_delete_impact()
        self.assertIn('其他报价或订单复用', impact['blocker'])
        with self.assertRaisesRegex(UserError, '其他报价或订单复用'):
            source.action_nodo_permanently_delete_quote(impact['token'])
        self.assertTrue(source.exists() and following.exists())

    def test_model_and_customer_search_respect_order_access(self):
        admin = self.archive.get_catalog({'query': 'AE-202'})
        self.assertEqual((admin['total'], len(admin['customers'])), (2, 2))
        self.assertEqual({row['code'] for row in admin['customers']}, {'CY-0212', 'CY-0213'})
        records = self.archive.get_catalog({'query': 'CY-0212', 'customer': self.case.customer.id})
        self.assertEqual([row['id'] for row in records['rows']], [self.v2.id])
        sales = self.archive.with_user(self.case.sales)
        self.assertEqual(sales.get_catalog({'customer': self.case.homonym.id})['total'], 0)
        self.assertEqual(sales.get_catalog()['total'], 1)
        with self.assertRaises(UserError):
            sales.get_detail(self.other_order_v1.id)
        with self.assertRaises(UserError):
            self.archive.compare_versions(self.v1.id, self.other_order_v1.id)

    def test_version_quotes_changes_and_originals(self):
        first = self.archive.get_detail(self.v1.id)
        second = self.archive.get_detail(self.v2.id)
        self.assertEqual([row['version'] for row in second['versions']], ['V2', 'V1'])
        self.assertEqual((first['header']['unit_price'], second['header']['unit_price']), (900, 960))
        self.assertEqual([first['snapshot']['drawing']['revision'], second['snapshot']['drawing']['revision']], ['A0', 'B1'])
        a3 = next(row for row in second['snapshot']['cabinet']['items'] if row['code'] == A3_CODE)
        self.assertEqual((a3['shown'], a3['instances'][0]['group']), (1, 'door_right'))
        self.assertFalse(any(row.get('shown') for row in first['snapshot']['cabinet']['items']))
        self.assertTrue(next(row for row in second['snapshot']['cabinet']['items'] if row['code'] == '30104000002')['review'])
        self.assertTrue(next(row for row in second['snapshot']['cabinet']['items'] if row['code'] == 'JN-ATT-011')['review'])
        changes = self.archive.compare_versions(self.v1.id, self.v2.id)
        self.assertTrue(any(row['label'] == 'A3 资料盒' and '右门板' in row['after'] for row in changes['rows']))
        self.assertTrue(all(drawing.get('src') for drawing in changes['drawings']))
        sales_view = self.archive.with_user(self.case.sales).get_detail(self.v2.id)
        self.assertFalse(sales_view['snapshot']['can_read_costs'])
        self.assertFalse(sales_view['snapshot']['costs'])

    def test_missing_mesh_keeps_drawing_and_reindex_is_idempotent(self):
        first_count = self.archive.search_count([])
        self.archive._index_history()
        self.assertEqual(self.archive.search_count([]), first_count)
        detail = self.archive.get_detail(self.other_order_v1.id)
        self.assertFalse(detail['header']['model_state'])
        self.assertTrue(detail['snapshot']['drawing']['src'])
        count = self.archive.get_catalog({'status': 'missing'})
        self.assertEqual([row['id'] for row in count['rows']], [self.other_order_v1.id])

    def test_drawing_evidence_preserves_progress_permissions_and_exact_version(self):
        pending = self.archive.get_detail(self.v2.id)['drawings']
        self.assertEqual(pending['handoff']['label'], '待技术接收')
        self.assertFalse(pending['releases'])
        handoff = self.env['nodo.contract.handoff'].search([('version_id', '=', self.v2.version_id.id)])
        release = self.env['nodo.draw.order.release'].create({
            'handoff_id': handoff.id, 'design_id': self.first_order.order_line.nodo_draw_design_id.id,
            'name': 'V01', 'revision': 1,
        })
        self.assertEqual(self.archive.get_detail(self.v2.id)['drawings']['releases'][0]['state'], 'draft')
        sales = self.archive.with_user(self.case.sales)
        self.assertFalse(sales.get_detail(self.v2.id)['drawings']['releases'])

        files = {'bom': '工程BOM.csv', 'main': 'dwg/assembly.dwg', 'mainp': 'preview/assembly.svg',
                 'flat1': 'dwg/plate.dwg', 'flat1c': 'cuts/plate.dxf'}
        bundle = BytesIO()
        with ZipFile(bundle, 'w') as archive:
            for filename in files.values():
                archive.writestr(filename, filename)
        release._change(
            state='released', archive=BinaryBytes(bundle.getvalue(), filename='evidence.zip'),
            archive_digest=digest(bundle.getvalue()), manifest={
                'files': {key: {'path': name, 'sha256': digest(name.encode())} for key, name in files.items()},
                'drawings': [
                    {'key': 'main', 'title': '柜体总装图', 'category': 'assembly'},
                    {'key': 'flat1', 'title': '门板展开', 'category': 'flat'},
                ],
            },
        )
        [formal] = sales.get_detail(self.v2.id)['drawings']['releases']
        self.assertEqual(formal['bom'], f'/nodo/draw/order-release/{release.id}/formal/bom')
        self.assertEqual([row['category'] for row in formal['drawings']], ['总装图', '展开图'])
        self.assertEqual([row['format'] for row in formal['drawings'][1]['files']], ['DWG', 'DXF'])
        self.assertFalse(sales.get_detail(self.v1.id)['drawings']['releases'])

    def test_cost_evidence_uses_pinned_trial_and_archived_amounts(self):
        trials = self.env['nodo.contract.cost.trial']
        pinned, _later = trials.create([
            {'line_id': self.v2.source_line_id, 'number': number, 'fingerprint': str(number),
             'payload': {'components': {'sheet': amount}}, 'basis_snapshot': {'costs': {'sheet': {'amount': amount}}}}
            for number, amount in ((1, 61.25), (2, 70))
        ])
        partial = self.archive.get_detail(self.v2.id)
        self.assertEqual(partial['snapshot']['costs'], [{'label': '材料成本', 'value': '600.00'}])
        self.assertFalse(partial['cost_evidence'])

        version = self.v2.version_id
        key = str(self.v2.source_line_id)
        priced = {**version.pricing_data[key], 'source': AE_LOCAL_SOURCE, 'cost_version_id': pinned.id,
                  'item': {'quote_cost_display': {'values': {'板料（元/台）': '61.25', '成本运费（元/台）': '0.00'}}}}
        version.pricing_data = {**version.pricing_data, key: priced}
        frozen = self.archive.get_detail(self.v2.id)
        self.assertEqual(frozen['cost_evidence']['values']['components']['sheet'], 61.25)
        self.assertIn({'label': '成本运费（元/台）', 'value': '0.00'}, frozen['snapshot']['costs'])
        sales = self.archive.with_user(self.case.sales).get_detail(self.v2.id)
        self.assertFalse(sales['snapshot']['costs'])
        self.assertFalse(sales['cost_evidence'])

    def test_reuse_creates_owned_draft_only_and_keeps_source(self):
        sales = self.archive.with_user(self.case.sales)
        with self.assertRaises(UserError):
            sales.create_quote(self.v1.id)
        with self.assertRaises(AccessError):
            self.archive.with_user(self.case.costing).create_quote(self.v2.id)
        before = self.v2.version_id.customer_document
        action = sales.create_quote(self.v2.id)
        draft = self.env['sale.order'].with_user(self.case.sales).browse(action['res_id'])
        line = draft.order_line
        self.assertEqual((draft.nodo_quote_stage, draft.state, draft.user_id, draft.partner_id, draft.nodo_product_source_id),
                         ('selection', 'draft', self.case.sales, self.case.customer, self.v2))
        self.assertEqual((line.nodo_width, line.nodo_depth, line.nodo_height, line.product_uom_qty), (1000, 300, 801, 1))
        self.assertEqual({row['name']: row['quantity'] for row in line._nodo_draw_selected_rows()},
                         {'A3 资料盒': 1, 'A4 资料盒': 2})
        self.assertFalse(draft.sudo().nodo_quote_versions)
        self.assertEqual(line.price_unit, 0)
        self.assertEqual(self.v2.version_id.customer_document, before)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            draft.write({'partner_id': self.case.homonym.id})

    def _freeze_drawings(self, entry):
        model = entry.model_archive_id
        design = model.job_id.design_id
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="40" height="40"/></svg>'
        version = entry.version_id
        profile = sheet_profile(design.bom, design.settings['kind'])
        row = dict(key='wrap', code='AE-W', name='围板', thickness=1.5, quantity=1,
                   weight=10, material='镀锌板', area=.85, needs_review=False)
        measured = dict(rows=[row],
                        area=.85, weight=10, pieces=1, sheet_profile=profile)
        usage = self.env['nodo.draw.job'].create(dict(
            design_id=design.id, company_id=design.company_id.id, edit_number=design.edit_number,
            version=0, operation='sheet_usage', payload=dict(model_token=model.job_id.token, sheet_profile=profile)))
        with TemporaryDirectory() as directory, patch.object(type(usage), '_folder', lambda job: Path(directory) / job.token):
            folder = usage._folder()
            run = folder / ('run-' + 'a' * 32)
            run.mkdir(parents=True)
            flat = run / 'wrap.svg'
            flat.write_bytes(svg)
            (run / 'usage.json').write_bytes(json_bytes(measured))
            (folder / 'status.json').write_bytes(json_bytes(dict(state='done', run=run.name,
                                                               files={'wrap': 'wrap.svg', 'usage': 'usage.json'})))
            version._nodo_store_quote_engineering({entry.source_line_id: (design, model.job_id, usage, [(row, flat)])})
        return svg

    def test_same_version_repurchase_restores_artifacts_and_requires_new_price(self):
        svg = self._freeze_drawings(self.v2)
        self.assertTrue(self.archive.get_detail(self.v2.id)['header']['exact'])
        self.assertEqual(len(self.archive.get_detail(self.v2.id)['drawings']['flats']), 1)
        sales = self.archive.with_user(self.case.sales)
        new = sales.create_quote(self.v2.id, {'mode': 'exact', 'quantity': 2})
        order = self.env['sale.order'].browse(new['res_id'])
        line = order.order_line
        design = line._nodo_current_draw_design()
        model = design._sale_model_job()
        usage = design.sale_sheet_usage_id
        self.assertTrue(model.nodo_reused_files)
        self.assertEqual(line.nodo_handoff_drawing_id.revision, 'B1')
        self.assertEqual((line.product_uom_qty, line.price_unit, order.nodo_quote_stage), (2, 0, 'selection'))
        with TemporaryDirectory() as directory, patch.object(type(model), '_folder', lambda job: Path(directory) / job.token):
            # Archived results restore the files needed by the existing workbench, without the original job.
            (model | usage)._dispatch()
            self.assertEqual((model._info()['state'], usage._info()['state']), ('done', 'done'))
            [(_row, flat)] = design._sale_quote_flats(usage)
            self.assertEqual(flat.read_bytes(), svg)
            self.assertEqual((usage.payload['model_token'], usage.design_id), (model.token, design))
            self.assertTrue(order.get_selection_table()['rows'][0]['product_source']['reused'])
            self.assertEqual(order.get_nodo_sales_quote_cost_lines()['rows'][0]['product_source']['price'], self.v2.unit_price)
            self.assertEqual(design._sale_quote_output()[2], True)
        order.save_selection_line(dict(line_id=line.id, product_id=line.product_id.id, height_mm=700))
        self.assertEqual(line.nodo_product_reuse_mode, 'configuration')
        self.assertFalse(line.nodo_handoff_drawing_id)
        self.assertFalse(line._nodo_current_draw_design()._sale_model_job().nodo_reused_files)
        self.assertEqual(self.v2.version_id.customer_document['lines'][0]['unit_price'], self.v2.unit_price)

    def test_real_template_assets_customer_and_revision(self):
        svg = self._freeze_drawings(self.v2)
        templates = self.env['nodo.product.configuration']
        trial = self.env['nodo.contract.cost.trial'].create(dict(line_id=self.v2.source_line_id, number=1,
            fingerprint='basis', payload=dict(unit=650.0, components=dict(sheet=60.0)), basis_snapshot={}))
        version = self.v2.version_id
        priced = dict(version.pricing_data[str(self.v2.source_line_id)], source=AE_LOCAL_SOURCE, cost_version_id=trial.id)
        version.pricing_data = {str(self.v2.source_line_id): priced}
        draft = templates.save_draft('双开门 · 澄序柜体 · 控制箱', 'customer', archive_id=self.v2.id)
        entry = templates.browse(draft['id'])
        with self.assertRaises(AccessError):
            templates.with_user(self.case.sales).get_detail(entry.id)
        templates.change_state(entry.id, 'published')
        read = templates.get_detail(entry.id)
        self.assertEqual((draft['version'], read['header']['has_mesh'], read['header']['has_flats']), ('T01', True, True))
        self.assertEqual(read['prices']['values']['unit'], 650)
        self.assertEqual(entry._checked_file('wrap')[1], svg)
        self.assertEqual(entry._checked_file('mesh')[1], self.v2.model_archive_id._published_mesh())
        sales = templates.with_user(self.case.sales)
        self.assertFalse(sales.get_detail(entry.id)['prices'])
        with self.assertRaises(AccessError):
            sales._entry(entry.id)._checked_file('source')
        with self.assertRaises(AccessError):
            templates.with_user(self.case.other).get_detail(entry.id)
        with self.assertRaises(AccessError):
            templates.create_quote(entry.id, self.case.homonym.id)
        new = sales.create_quote(entry.id, self.case.customer.id, {'height_mm': 700, 'quantity': 2, 'token': 'first'})
        order = self.env['sale.order'].with_user(self.case.sales).browse(new['res_id'])
        line = order.sudo().order_line
        self.assertEqual(order.apply_product_source('template', entry.id,
            {'height_mm': 700, 'quantity': 2, 'token': 'first'})['line_id'], line.id)
        self.assertEqual((line.nodo_height, line.product_uom_qty, line.nodo_color, line.price_unit),
                         (700, 2, entry.color, 0.0))
        self.assertEqual(line.nodo_ae_stock_snapshot['kind'], 'double')
        self.assertEqual({row['name']: row['quantity'] for row in line._nodo_draw_selected_rows()},
                         {'A3 资料盒': 1, 'A4 资料盒': 2})
        self.assertEqual(order.get_selection_table()['rows'][0]['product_source']['version'], 'T01')
        revised = templates.save_draft('双开门 · 澄序柜体 · 控制箱', 'customer', previous_id=entry.id, archive_id=self.v2.id)
        templates.change_state(revised['id'], 'published')
        self.assertEqual((entry.state, revised['version']), ('retired', 'T02'))
        self.assertEqual(order.get_selection_table()['rows'][0]['product_source']['id'], entry.id)
        self.assertEqual(entry._checked_file('wrap')[1], svg)

    def test_single_door_template_resizes_and_keeps_auxiliary_and_coating(self):
        self.env['nodo.draw.design'].handoff_bom(dict(source='AE-101', title='单门基础柜', kind='single', quantity=1,
                                                     width=380, depth=210, height=300, lines=[]))
        product = self.env['product.product'].create(dict(name='AE-101 单开门柜', nodo_cabinet_series='JA'))
        rate = self.env['nodo.cost.auxiliary.price'].create(dict(code='AE-EARTH', name='接地编织带', unit='piece',
                                                               variant='common', selectable=True, price_per_unit=3))
        order = self.case.make_quote('单门模板基准')
        options = dict(kind='single', reviewed=['material', 'coating_type'],
                       accessories=[], auxiliary=[dict(id=rate.id, quantity=2)])
        selected = dict(width_mm=380, width_expression='380', depth_mm=210, height_mm=300, door_type='前单开门后背板',
                        coating_type='gloss', display_color='RAL7035 浅灰', material='SECC', thickness_mm=1.5,
                        cabinet_configuration=dict(cabinets=[dict(door_type='前单开门后背板', door_manual=True)]))
        order.save_selection_line(dict(selected, line_id=order.order_line.id, product_id=product.id))
        with workflow_change():
            order.order_line.nodo_ae_stock_snapshot = order._nodo_product_stock(options, selected)
        templates = self.env['nodo.product.configuration']
        draft = templates.save_draft('单开门 · 砚川控制 · 控制箱', 'customer', order.order_line.id)
        with self.assertRaisesRegex(UserError, '同版展开'):
            templates.change_state(draft['id'], 'published')
        order.action_nodo_submit_costing()
        design = order.order_line.sudo()._nodo_current_draw_design()
        model = design._sale_model_job()
        with TemporaryDirectory() as directory, patch.object(type(model), '_folder', lambda job: Path(directory) / job.token):
            def done(job, files):
                folder = job._folder()
                output = folder / ('run-' + 'a' * 32)
                output.mkdir(parents=True)
                (folder / 'request.json').write_bytes(json_bytes(job.payload))
                (folder / 'status.json').write_bytes(json_bytes(dict(state='done', run=output.name, files=files)))
                return output

            (done(model, {'mesh': 'mesh.json'}) / 'mesh.json').write_bytes(json_bytes(preview_mesh(model.payload)))
            usage = self.env['nodo.draw.job'].browse(design._request_sale_sheet_usage())
            output = done(usage, {'usage': 'usage.json', 'wrap': 'wrap.svg'})
            (output / 'wrap.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding='utf-8')
            (output / 'usage.json').write_bytes(json_bytes(dict(
                rows=[dict(key='wrap', code='AE-W', name='围板', thickness=1.5, weight=1, quantity=1, area=.1,
                           needs_review=False, material='镀锌板')], pieces=1, area=.1, weight=1,
                sheet_profile=usage.payload['sheet_profile'])))
            templates.refresh_draft(draft['id'])
        templates.change_state(draft['id'], 'published')
        result = templates.create_quote(draft['id'], self.case.customer.id,
                                        {'width_mm': 480, 'depth_mm': 250, 'height_mm': 400, 'quantity': 1})
        new = self.env['sale.order'].browse(result['res_id'])
        line = new.order_line
        self.assertEqual((line.nodo_width, line.nodo_depth, line.nodo_height, line.nodo_color, line.nodo_coating),
                         (480, 250, 400, 'RAL7035 浅灰', 'gloss'))
        self.assertEqual(line.nodo_ae_stock_snapshot['auxiliary'], options['auxiliary'])
        new.action_nodo_submit_costing()
        self.assertEqual(line._nodo_current_draw_design().settings['width'], 480)
        self.assertEqual(line._nodo_current_draw_design().settings['kind'], 'single')
        self.assertEqual(templates.get_detail(draft['id'])['header']['specification'], '380 × 210 × 300')

    def test_base_models_keep_ae_presets_and_size_specific_parts(self):
        base = self.env['nodo.product.configuration'].with_user(self.case.sales)
        families = base.get_base_models()
        self.assertEqual([row['model'] for row in families], ['AE-101', 'AE-202'])
        self.assertEqual([row['specification'] for row in families[0]['variants']],
                         ['380 × 210 × 300', '260 × 150 × 260'])
        self.assertEqual([row['dimensions']['height_mm'] for row in families[1]['variants']], [700, 800, 801])
        single = base.get_base_model('ae101-reference')
        lower = base.get_base_model('ae202-800')
        taller = base.get_base_model('ae202-801')
        self.assertEqual([row['quantity'] for row in single['auxiliary']], [3, 1])
        self.assertEqual((lower['lock'], taller['lock']), ('MS813', 'MS821'))
        self.assertEqual([row['quantity'] for row in lower['auxiliary']], [6, 2, 1])
        self.assertEqual([row['quantity'] for row in taller['auxiliary']], [6, 2, 1, 1, 1])
        self.assertFalse(lower['can_quote'])
        self.assertTrue(taller['can_quote'])
        self.assertNotIn(A3_CODE, {row['code'] for row in lower['accessories']})
        self.assertEqual({row['code']: (row['usage'], row['quantity']) for row in taller['accessories']}[A3_CODE],
                         ('选配', None))
        a4 = next(row for row in taller['accessories'] if row['code'] == 'JN-ATT-011')
        self.assertEqual(a4['installation'], '安装待核对')
        self.assertTrue(all('price' not in row for row in taller['auxiliary'] + taller['accessories']))
        with self.assertRaises(UserError):
            base.get_base_model('GGD')

    def test_base_preset_creates_draft_and_marks_preview_owner(self):
        base = self.env['nodo.product.configuration'].with_user(self.case.sales)
        with patch('odoo.addons.nodo_draw.models.workbench.online', return_value=True):
            job_id = base.request_base_preview('ae202-801')
        job = base._base_preview_job('ae202-801', job_id)
        self.assertEqual(job.payload['parameters']['height'], 801)
        self.assertFalse(job.payload['parameters']['accessories'])
        with self.assertRaises(AccessError):
            base._base_preview_job('ae202-reference', job_id)
        with self.assertRaises(AccessError):
            base.with_user(self.case.other)._base_preview_job('ae202-801', job_id)
        with self.assertRaisesRegex(UserError, '报价配置待核对'):
            base.create_base_quote('ae202-800', self.case.customer.id)
        action = base.create_base_quote('ae202-801', self.case.customer.id, {'quantity': 2})
        order = self.env['sale.order'].with_user(self.case.sales).browse(action['res_id'])
        self.assertEqual((order.nodo_quote_stage, order.order_line.nodo_height, order.order_line.product_uom_qty),
                         ('selection', 801, 2))
        self.assertEqual(order.order_line.price_unit, 0)
        self.assertEqual(order.get_selection_table()['rows'][0]['product_source']['specification'], '1000 × 300 × 801')
        self.assertFalse(order.order_line._nodo_draw_selected_rows())

        line = order.order_line
        order.save_selection_line(dict(line_id=line.id, product_id=line.product_id.id, height_mm=700))
        stock = line.sudo().nodo_ae_stock_snapshot
        self.assertIn('30102000002', {row['code'] for row in stock['standard']})
        self.assertNotIn('30104000002', {row['code'] for row in stock['standard']})
