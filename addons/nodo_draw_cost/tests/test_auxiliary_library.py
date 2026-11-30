from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged

from .. import auxiliary_rules as rules


@tagged('nodo', 'post_install', '-at_install')
class TestAuxiliaryLibrary(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = new_test_user(cls.env, login='aux.library.admin@nodo.test', groups='base.group_system')
        cls.engineer = new_test_user(
            cls.env, login='aux.library.eng@nodo.test', groups='nodo_base.group_role_engineering',
        )
        cls.costing = new_test_user(
            cls.env, login='aux.library.cost@nodo.test', groups='nodo_base.group_role_costing',
        )
        cls.rate = cls.env['nodo.cost.auxiliary.price'].with_user(cls.costing).create(dict(
            code='AUX-MOUNT-FIXTURE', name='安装固定件', price_per_unit=3.25,
        ))
        cls.versions = cls.env['nodo.draw.accessory'].sudo().create([
            cls.model_values(cls.env.company, version) for version in (1, 2)
        ])

    @classmethod
    def model_values(cls, company, version):
        return dict(company_id=company.id, code='AUX-MOUNT', name='安装固定件', version=version, category='安装与固定',
                    state='available', definition={'kind': 'step', 'face': 'mount'}, preview_key=f'aux-mount-v{version}')

    def test_exact_version_and_rules_are_available_to_engineering(self):
        self.assertEqual(self.rate.cad_model_status, 'unlinked')
        self.assertEqual(self.rate.with_user(self.engineer).auxiliary_model_preview(), {'status': 'unlinked'})
        first, second = self.versions
        names = self.versions.with_user(self.admin).name_search('AUX-MOUNT')
        self.assertEqual(dict(names), {first.id: 'AUX-MOUNT · 安装固定件 · V01', second.id: 'AUX-MOUNT · 安装固定件 · V02'})
        self.rate.with_user(self.admin).write({'cad_model_id': first.id})

        engineering = self.rate.with_user(self.engineer)
        self.assertEqual(engineering.cad_model_status, 'available')
        self.assertEqual(engineering.cad_model_label, 'AUX-MOUNT · 安装固定件 · V01')
        action = engineering.action_open_cad_model()
        self.assertEqual((action['tag'], action['params']['modelId']), ('nodo_draw.accessory_library', first.id))
        preview = engineering.auxiliary_model_preview()
        self.assertEqual((preview['status'], preview['model']['id']), ('no_mesh', first.id))
        self.assertEqual(preview['model']['faces'], ['mount'])
        with patch.object(type(first), '_preview_path', lambda model, kind: kind == 'mesh'):
            preview = engineering.auxiliary_model_preview()
            self.assertEqual(preview['status'], 'ready')
            self.assertEqual(preview['model']['mesh'], f'/nodo/draw/accessory/{first.id}/mesh')
        self.assertEqual(self.rate.price_per_unit, 3.25)

        first.state = 'retired'
        self.assertEqual(engineering.cad_model_status, 'retired')
        self.assertEqual(self.rate.with_user(self.admin).cad_model_id.id, first.id)
        self.assertEqual(engineering.auxiliary_model_preview(), {'status': 'retired'})
        with self.assertRaises(UserError):
            engineering.action_open_cad_model()

    def test_costing_edits_price_and_reads_model_status(self):
        self.rate.with_user(self.admin).write({'cad_model_id': self.versions[0].id})
        self.rate.price_per_unit = 4.50
        self.assertEqual(self.rate.cad_model_status, 'available')
        self.assertEqual(self.rate.cad_model_label, 'AUX-MOUNT · 安装固定件 · V01')
        with self.assertRaises(AccessError):
            self.rate.action_open_cad_model()
        with self.assertRaises(AccessError):
            self.rate.auxiliary_model_preview()
        with self.assertRaises(AccessError):
            self.rate.write({'cad_model_id': self.versions[1].id})
        with self.assertRaises(AccessError):
            self.rate.with_user(self.engineer).write({'price_per_unit': 1.25})
        self.assertEqual(self.rate.with_user(self.admin).cad_model_id.id, self.versions[0].id)

    def test_matching_hold_preserves_price(self):
        rate = self.rate.with_user(self.admin)
        rate.write({'cad_match_note': '待确认锁杆长度。'})
        engineering = rate.with_user(self.engineer)
        self.assertEqual(engineering.cad_model_status, 'unmatched')
        self.assertEqual(engineering.auxiliary_model_preview(), {'status': 'unmatched', 'note': '待确认锁杆长度。'})
        self.assertEqual(engineering.price_per_unit, 3.25)
        with self.assertRaises(AccessError):
            self.rate.write({'cad_match_note': '已确认'})
        rate.write({'cad_model_id': self.versions[0].id})
        self.assertEqual(engineering.cad_model_status, 'available')

    def test_preview_mesh_cannot_enter_assembly_library(self):
        mesh = self.versions.create(dict(self.model_values(self.env.company, 1), code='AUX-PREVIEW-MESH',
                                         preview_key='aux-preview-mesh-v1', state='pending',
                                         definition={'kind': 'mesh'}))
        self.rate.with_user(self.admin).write({'cad_model_id': mesh.id})
        self.assertEqual(self.rate.cad_model_status, 'pending')
        self.assertEqual(mesh._card()['model_type'], '预览网格')
        self.assertNotIn(mesh.code, mesh._assembly_library())
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            mesh.write({'state': 'available'})

    def test_dedicated_model_resolves_from_auxiliary_and_is_absent_from_accessory_list(self):
        mesh = self.versions.create(dict(self.model_values(self.env.company, 1), code='AUX-DEDICATED',
                                         preview_key='aux-dedicated-v1', state='pending',
                                         definition={'kind': 'mesh', 'auxiliary': [self.rate.code, 'common']}))
        self.rate.with_user(self.admin).write({'cad_model_id': mesh.id})
        engineering = self.rate.with_user(self.engineer)
        visible = {item['id'] for item in self.versions.with_user(self.engineer).list_accessory_models()}
        self.assertNotIn(mesh.id, visible)
        self.assertIn(self.versions[0].id, visible)
        self.assertEqual(engineering.auxiliary_model_preview()['model']['id'], mesh.id)
        action = engineering.action_open_cad_model()
        self.assertEqual(action['tag'], 'nodo_draw_cost.auxiliary_model_view')
        self.assertEqual(action['target'], 'new')
        self.assertEqual(action['params'], {'rateId': self.rate.id})

    def test_model_catalog_includes_unmatched_versions_and_original_registration_time(self):
        mesh = self.versions.create(dict(self.model_values(self.env.company, 1), code='AUX-UNMATCHED',
                                         preview_key='aux-unmatched-v1', state='pending',
                                         definition={'kind': 'mesh', 'auxiliary': {'matchNote': '核对规格。'}}))
        engineering = self.rate.with_user(self.engineer)
        [card] = engineering.list_auxiliary_models()
        self.assertEqual(card['id'], mesh.id)
        self.assertEqual(card['match_note'], '核对规格。')
        self.assertEqual(card['imported_at'], fields.Datetime.to_string(mesh.create_date))
        self.assertFalse(card['linked'])
        self.assertFalse(self.rate.cad_imported_at)
        own = self.rate.with_user(self.admin).create(dict(code=mesh.code, name=mesh.name, cad_model_id=mesh.id))
        self.assertEqual(own.cad_imported_at, mesh.create_date)
        self.assertTrue(engineering.list_auxiliary_models()[0]['linked'])
        self.assertEqual(engineering.list_auxiliary_models()[0]['imported_at'], card['imported_at'])
        with self.assertRaises(AccessError):
            self.rate.list_auxiliary_models()

    def test_model_binding_rejects_another_company_or_retired_version(self):
        other_company = self.env['res.company'].create({'name': '辅料库隔离乙'})
        foreign = self.versions.create(self.model_values(other_company, 1))
        admin_rate = self.rate.with_user(self.admin)
        with self.assertRaises(UserError):
            admin_rate.write({'cad_model_id': foreign.id})
        retired = self.versions[0]
        retired.state = 'retired'
        with self.assertRaises(ValidationError):
            admin_rate.write({'cad_model_id': retired.id})
        self.assertEqual(admin_rate.cad_model_status, 'unlinked')

    def own_price_model(self, code='AUX-OWN', version=1, company=None, legacy=None):
        return self.versions.create(dict(
            self.model_values(company or self.env.company, version), code=code,
            preview_key=f'{code.lower()}-v{version}', state='pending',
            definition={'kind': 'mesh', 'auxiliary': legacy or {'matchNote': '源型号'}},
        ))

    def test_model_price_is_independent_from_same_named_material(self):
        model = self.own_price_model()
        costing = self.rate.with_user(self.costing)
        [before] = costing.list_auxiliary_model_prices()
        self.assertEqual(before['code'], model.code)
        self.assertNotIn('rate', before)
        self.assertNotIn('mesh', before)
        original = self.rate.price_per_unit
        data = {'unit': 'piece', 'price': 6.2, 'basis': 'reference', 'note': '型号参考价'}
        id_ = costing.save_auxiliary_model_price(model.id, None, data)
        own = costing.browse(id_)
        self.assertEqual((own.code, own.name, own.price_per_unit, own.unit),
                         (model.code, model.name, 6.2, 'piece'))
        self.assertEqual(own.sudo().cad_model_id, model)
        self.assertEqual(self.rate.price_per_unit, original)
        [after] = costing.list_auxiliary_model_prices()
        self.assertEqual((after['rate']['id'], after['rate']['price']), (id_, 6.2))
        with self.assertRaisesRegex(UserError, '已更新'):
            costing.save_auxiliary_model_price(model.id, None, data)
        with self.assertRaisesRegex(ValidationError, '计价单位固定'):
            costing.save_auxiliary_model_price(model.id, after['rate']['revision'], dict(data, unit='set'))
        costing.save_auxiliary_model_price(model.id, after['rate']['revision'], dict(data, price=0))
        self.assertEqual(own.price_per_unit, 0)
        self.assertEqual(self.rate.price_per_unit, original)

    def test_existing_confirmed_price_and_model_revision_are_reused(self):
        first = self.own_price_model(legacy=[self.rate.code, 'common'])
        admin = self.rate.with_user(self.admin)
        admin.write({'cad_model_id': first.id})
        second = self.own_price_model(version=2, legacy=[self.rate.code, 'common'])
        rows = admin.list_auxiliary_model_prices()
        self.assertEqual({row['rate']['id'] for row in rows}, {self.rate.id})
        self.assertEqual({row['rate']['model_id'] for row in rows}, {first.id})
        second_card = next(row for row in rows if row['id'] == second.id)
        data = dict(unit='piece', price=4.5, basis='business', note='已核采购价')
        result = self.rate.with_user(self.costing).save_auxiliary_model_price(
            second.id, second_card['rate']['revision'], data,
        )
        self.assertEqual(result, self.rate.id)
        self.assertEqual((admin.cad_model_id, admin.code, admin.price_per_unit),
                         (first, self.rate.code, 4.5))
        admin.active = False
        [card, _] = admin.list_auxiliary_model_prices()
        self.assertFalse(card['rate']['active'])
        with self.assertRaisesRegex(UserError, '已归档'):
            admin.save_auxiliary_model_price(first.id, card['rate']['revision'], data)

    def test_model_price_checks_company_role_and_own_identity(self):
        model = self.own_price_model()
        data = dict(unit='piece', price=1.2, basis='reference', note='')
        with self.assertRaises(AccessError):
            self.rate.with_user(self.engineer).save_auxiliary_model_price(model.id, None, data)
        admin = self.rate.with_user(self.admin)
        costing = self.rate.with_user(self.costing)
        with self.assertRaisesRegex(ValidationError, '独立单价'):
            admin.write({'cad_model_id': model.id})
        other_company = self.env['res.company'].create({'name': '辅料定价隔离乙'})
        foreign = self.own_price_model(company=other_company)
        with self.assertRaisesRegex(UserError, '当前公司'):
            costing.save_auxiliary_model_price(foreign.id, None, data)
        with self.assertRaisesRegex(ValidationError, '非负金额'):
            costing.save_auxiliary_model_price(model.id, None, dict(data, price=-1))
        model.state = 'retired'
        with self.assertRaisesRegex(UserError, '已停用'):
            costing.save_auxiliary_model_price(model.id, None, data)

    def test_directory_uses_the_registered_ae_identity_for_both_roles(self):
        model = self.own_price_model(code='JN-LOCK-COSTING', legacy=[rules.LOCKS['MS821'][0], 'steel'])
        independent = self.own_price_model(code='JN-INDEPENDENT-ROD')
        independent.category = '锁具与门控'
        book = self.rate.with_user(self.admin)
        book.create(dict(code=rules.LOCKS['MS821'][0], name='MS821', variant='steel', cad_model_id=model.id))
        wrong_variant = book.create(dict(code=rules.HINGE, name='铰链通用规格'))
        self.assertFalse(wrong_variant.directory_info['standard'])
        self.assertEqual(wrong_variant.directory_info['category']['key'], 'hinge')

        for user in (self.engineer, self.costing):
            cards = {item['code']: item for item in book.with_user(user).list_auxiliary_model_prices()}
            info = cards[model.code]['directory_info']
            self.assertEqual(info['category']['key'], 'lock')
            self.assertEqual(info['standard']['lock'], 'MS821')
            self.assertEqual(info['standard']['role'], 'conditional')
            self.assertEqual(info['standard']['condition'], '柜体高 > 800 mm')
            self.assertEqual([row['quantity'] for row in info['standard']['quantities']], [1, 1])
            nonstandard = cards[independent.code]
            self.assertEqual(nonstandard['directory_info']['category']['key'], 'lock')
            self.assertFalse(nonstandard['directory_info']['standard'])
            self.assertNotIn('rate', nonstandard)
        self.assertNotIn('mesh', cards[model.code])

    def test_directory_category_can_be_set_by_admin_without_changing_ae_usage(self):
        book = self.rate.with_user(self.admin)
        hinge = book.create(dict(code=rules.HINGE, name='铰链配件', variant='stainless'))
        self.assertEqual(hinge.directory_info['standard']['role'], 'fixed')
        self.assertEqual([row['quantity'] for row in hinge.directory_info['standard']['quantities']], [3, 6])
        with self.assertRaises(AccessError):
            self.rate.with_user(self.costing).write({'directory_category': 'ground'})
        self.assertEqual(book.directory_info['category']['key'], 'other')
        book.directory_category = 'ground'
        self.assertEqual(book.with_user(self.costing).directory_info['category']['key'], 'ground')
        self.assertFalse(book.directory_info['standard'])
        self.assertTrue(hinge.auxiliary_material_management()['references'])

    def test_material_management_reports_standard_handoff_and_saved_references(self):
        book = self.rate.with_user(self.admin)
        rule = book.create(dict(code='30199000155', name='配套锁杆（155）'))
        handed = book.create(dict(code='AUX-HANDOFF', name='支撑件'))
        saved = book.create(dict(code='AUX-SAVED', name='安装扣', price_per_unit=2))
        sample = dict(source='AE-AUX-MENU', title='双开门基础柜', kind='double', width=1000, height=700,
                      depth=300, quantity=1, lines=[dict(code=' aux-handoff ', quantity=1)])
        designs = self.env['nodo.draw.design']
        design = designs.browse(designs.handoff_bom(sample)['design_id']).with_user(self.engineer)
        state = design.preview_auxiliary_costs()
        state = design.save_auxiliary_choices(state['spec_edit'], state['revision'],
                                              dict(items=[dict(id=saved.id, quantity=1)], lock=None))

        for rate, reason in ((rule, 'MS821 锁具组合'), (handed, '交接清单'), (saved, '已保存自选')):
            self.assertIn(reason, ' '.join(rate.auxiliary_material_management()['references']))
            with self.assertRaisesRegex(UserError, reason):
                rate.unlink()
            with self.assertRaisesRegex(UserError, reason):
                rate.active = False
            self.assertTrue(rate.active)

        design.save_auxiliary_choices(state['spec_edit'], state['revision'], dict(items=[], lock=None))
        self.assertEqual(saved.auxiliary_material_management()['references'], [])
        saved.unlink()
        self.assertFalse(saved.exists())
