from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('nodo', 'post_install', '-at_install')
class TestAccessoryPriceLibrary(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.costing = new_test_user(cls.env, login='accessory.library.cost@nodo.test',
                                    groups='nodo_base.group_role_costing')
        cls.engineer = new_test_user(cls.env, login='accessory.library.eng@nodo.test',
                                     groups='nodo_base.group_role_engineering')
        cls.operator = new_test_user(cls.env, login='accessory.library.other@nodo.test', groups='base.group_user')
        cls.company = cls.env.company
        cls.book = cls.env['nodo.cost.accessory.price']
        cls.models = cls.env['nodo.draw.accessory'].sudo().create([
            cls.model_values(cls.company, 'LIB-FIXED', version=1),
            cls.model_values(cls.company, 'LIB-FIXED', version=2),
            cls.model_values(cls.company, 'LIB-AUX', auxiliary=True),
        ])

    @classmethod
    def model_values(cls, company, code, version=1, auxiliary=False):
        definition = dict(kind='step', face='bottom')
        if auxiliary:
            definition['auxiliary'] = True
        return dict(company_id=company.id, code=code, name='固定底座', version=version,
                    category='底座与支撑', state='pending', definition=definition,
                    preview_key=f'{code.lower()}-v{version}')

    def data(self, **overrides):
        return dict(dict(specification='普钢 800 mm', unit='set', price=100, basis='reference', note='参考报价'), **overrides)

    def test_versions_share_one_rate_while_other_specs_and_auxiliary_models_stay_separate(self):
        first, second, auxiliary = self.models
        book = self.book.with_user(self.costing)
        first_rate = book.save_accessory_price(first.id, False, None, self.data())
        other_rate = book.save_accessory_price(first.id, False, None, self.data(specification='不锈钢 800 mm', price=135))
        self.assertNotEqual(first_rate, other_rate)

        catalog = book.list_accessory_price_catalog()
        versions = [model for model in catalog['models'] if model['code'] == first.code]
        self.assertEqual([item['id'] for item in versions], [second.id, first.id])
        self.assertEqual([item['state'] for item in versions], ['pending', 'pending'])
        self.assertNotIn(auxiliary.id, {item['id'] for item in catalog['models']})
        price = next(row for row in catalog['rates'] if row['id'] == first_rate)
        self.assertEqual(book.save_accessory_price(second.id, first_rate, price['revision'], self.data(price=120)), first_rate)
        self.assertEqual(self.book.browse([first_rate, other_rate]).mapped('price_per_unit'), [120, 135])
        self.assertNotIn(first.code, self.env['nodo.draw.accessory']._assembly_library())
        with self.assertRaisesRegex(UserError, '已更新'):
            book.save_accessory_price(second.id, first_rate, 'old revision', self.data())
        with self.assertRaises(UserError):
            book.save_accessory_price(auxiliary.id, False, None, self.data())
        with self.assertRaises(ValidationError):
            book.save_accessory_price(first.id, False, None, self.data(unit=[]))

    def test_catalog_projects_only_current_company_and_permitted_preview(self):
        other = self.env['res.company'].create({'name': '附件目录隔离乙'})
        self.costing.company_ids = [Command.link(other.id)]
        foreign = self.models.create(self.model_values(other, 'LIB-FOREIGN'))
        book = self.book.with_user(self.costing).with_context(allowed_company_ids=[self.company.id, other.id])
        foreign_rate = book.with_company(other).save_accessory_price(foreign.id, False, None, self.data())
        with self.assertRaises(UserError):
            book.save_accessory_price(foreign.id, False, None, self.data())
        with self.assertRaises(UserError):
            book.save_accessory_price(False, foreign_rate, None, self.data())
        with self.assertRaises(AccessError):
            self.book.with_user(self.operator).list_accessory_price_catalog()
        with self.assertRaises(AccessError):
            self.book.with_user(self.engineer).save_accessory_price(self.models[0].id, False, None, self.data())

        with patch.object(type(self.models), '_preview_path', lambda model, kind: kind == 'mesh'):
            pricing = book.list_accessory_price_catalog()
            cards = {item['id']: item for item in pricing['models']}
            self.assertNotIn(foreign.id, cards)
            self.assertFalse(pricing['rates'])
            self.assertNotIn('mesh', cards[self.models[0].id])
            engineering = self.book.with_user(self.engineer).list_accessory_price_catalog()
            visible = next(model for model in engineering['models'] if model['id'] == self.models[0].id)
            self.assertEqual(visible['mesh'], f'/nodo/draw/accessory/{visible["id"]}/mesh')

    def test_cost_menu_points_to_new_library_and_legacy_action_still_exists(self):
        price_menu = self.env.ref('nodo_cost.menu_accessory_prices')
        self.assertEqual(price_menu.parent_id, self.env.ref('nodo_cost.menu_root'))
        self.assertEqual(price_menu.action, self.env.ref('nodo_draw_cost.action_accessory_price_library'))
        self.assertFalse(self.env.ref('nodo_draw.menu_accessory_library').active)
        self.assertEqual(self.env.ref('nodo_draw.action_accessory_library').path, 'accessory-library')

    def test_price_management_protects_saved_handoff_and_assembly_model_codes(self):
        model = self.models[0]
        rates = self.book.create([
            dict(code=model.code, name=model.name, specification='普钢', unit='piece'),
            dict(code=model.code, name=model.name, specification='不锈钢', unit='piece'),
            dict(code='LIB-MOUNTED', name='安装件', unit='piece'),
            dict(code='LIB-FOREIGN', name='其他型号', unit='piece'),
        ])
        designs = self.env['nodo.draw.design']
        payload = dict(source='LIB-PRICE-REFERENCES', title='附件柜', quantity=1, kind='single',
                       lines=[dict(code=model.code.lower(), quantity=1)])
        design = designs.browse(designs.handoff_bom(payload)['design_id'])
        design.write({'settings': dict(design.settings, matches={'0': {'code': rates[2].code}})})
        for rate in rates[:2]:
            self.assertEqual(rate.accessory_price_management()['references'], ['1 份柜体交接清单使用此型号'])
        self.assertEqual(rates[2].accessory_price_management()['references'], ['1 份柜体已保存此型号的装配选型'])
        design.write({'settings': dict(design.settings, matches={}, instances=[{'code': rates[2].code}])})
        self.assertEqual(rates[2].accessory_price_management()['references'], ['1 份柜体已保存此型号的装配选型'])
        with self.assertRaisesRegex(UserError, '交接清单'):
            rates[0].active = False
        with self.assertRaisesRegex(UserError, '装配选型'):
            rates[2].unlink()
        rates[0].price_per_unit = 15
        self.assertEqual(rates[0].price_per_unit, 15)

        other = self.env['res.company'].create({'name': '附件引用隔离乙'})
        designs.with_company(other).handoff_bom(dict(payload, lines=[dict(code=rates[3].code, quantity=1)]))
        self.assertEqual(rates[3].accessory_price_management()['references'], [])
        rates[3].unlink()
        self.assertFalse(rates[3].exists())

    def test_jingneng_import_reuses_source_without_merging_distinct_specifications(self):
        repository = 'daidai1007/jingneng-odoo'
        revision = 'a' * 40
        def entry(code, path):
            return dict(id=code.lower(), code=code, name='安装板', version=1, kind='step',
                        categoryName='柜内安装', catalogSpecification=code,
                        sourceAsset=dict(repository=repository, path=f'附件模型/{path}',
                                         commit=revision, sha256='b' * 64))

        items = [entry('JN-TEST-001', '002/安装板.STEP'), entry('JN-TEST-002', '024/JK安装板.STEP')]
        source = dict(repository=repository, commit=revision, models=items)
        book = self.book.sudo()
        with patch.object(type(self.models), '_preview_path', lambda *args: True):
            first = book._import_jingneng_attachments(source)
            rate = book.create(dict(code='JN-TEST-001', name='安装板', unit='piece', price_per_unit=8))
            second = book._import_jingneng_attachments(source)
            conflict = dict(items[0], sourceAsset=dict(items[0]['sourceAsset'], sha256='c' * 64))
            with self.assertRaisesRegex(UserError, '已有不同源文件'):
                book._import_jingneng_attachments(dict(source, models=[conflict]))
        self.assertEqual(first['created'], ['JN-TEST-001', 'JN-TEST-002'])
        self.assertFalse(second['created'])
        self.assertEqual(second['kept'], first['created'])
        self.assertEqual(rate.price_per_unit, 8)
        cards = self.book.with_user(self.costing).list_accessory_price_catalog()['models']
        matched = {card['code']: card for card in cards if card['code'] in first['created']}
        self.assertEqual(set(matched), set(first['created']))
        self.assertEqual(matched['JN-TEST-001']['catalog_specification'], 'JN-TEST-001')
        self.assertEqual(matched['JN-TEST-002']['state'], 'pending')
        self.assertNotEqual(matched['JN-TEST-001']['family_key'], matched['JN-TEST-002']['family_key'])
        self.assertFalse(matched['JN-TEST-001']['shared_reference'])
        with self.assertRaises(AccessError):
            self.book.with_user(self.engineer)._import_jingneng_attachments(source)

    def test_family_shares_reference_without_combining_model_rows(self):
        models = []
        for specification, digest in [('GD-60-F-PUS', 'a'), ('GD-100-F-PUS', 'a'), ('GD-60-F-PEU', 'b')]:
            values = self.model_values(self.company, specification)
            values.update(name='福马轮', category='挂装与移动')
            values['definition'].update(catalogSpecification=specification, previewBoundsMm=[111, 85, 82],
                sourceAsset=dict(repository='daidai1007/jingneng-odoo', sha256=digest * 64,
                                 path=f'附件模型/037_福马轮/{specification}.STP'))
            models.append(values)
        self.models.create(models)
        catalog = self.book.with_user(self.costing).list_accessory_price_catalog()
        wheels = {card['catalog_specification']: card for card in catalog['models'] if card['name'] == '福马轮'}
        self.assertEqual(len(wheels), 3)
        self.assertEqual(len({card['family_key'] for card in wheels.values()}), 1)
        self.assertEqual(wheels['GD-60-F-PEU']['series'], 'GD-60')
        self.assertEqual(wheels['GD-60-F-PEU']['model_bounds_mm'], [111, 85, 82])
        self.assertIsNone(wheels['GD-60-F-PEU']['model_length_mm'])
        self.assertNotIn('mesh', wheels['GD-60-F-PEU'])
        self.assertFalse(wheels['GD-60-F-PEU']['shared_reference'])
        self.assertTrue(wheels['GD-60-F-PUS']['shared_reference'])
        self.assertTrue(wheels['GD-100-F-PUS']['shared_reference'])
