from psycopg2 import IntegrityError

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('nodo', 'post_install', '-at_install')
class TestAuxiliaryPrice(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.costing = new_test_user(cls.env, login='aux.book@nodo.test', groups='nodo_base.group_role_costing')
        cls.admin = new_test_user(cls.env, login='aux.manager@nodo.test', groups='base.group_system')
        cls.book = cls.env['nodo.cost.auxiliary.price'].with_user(cls.costing)

    def test_prices_can_change_while_purchasing_identity_stays_fixed(self):
        row = self.book.create(dict(code=' aux-001 ', name='接地带', price_per_unit=2.5))
        self.assertEqual(row.code, 'AUX-001')
        row.write(dict(price_per_unit=3.25, basis='business'))
        self.assertEqual(row.price_per_unit, 3.25)
        with self.assertRaises(ValidationError):
            row.write(dict(unit='metre'))
        row.with_user(self.admin).active = False
        with self.assertRaises(IntegrityError):
            self.book.create(dict(code='aux-001', name='接地带'))
        row.with_user(self.admin).active = True
        with self.assertRaises(IntegrityError):
            self.book.create(dict(code='AUX-002', name='接地带', price_per_unit=-1))

    def test_costing_cannot_create_for_an_unavailable_company(self):
        foreign = self.env['res.company'].create(dict(name='辅材核对乙'))
        with self.assertRaises(AccessError):
            self.book.create(dict(code='AUX-003', name='接地带', company_id=foreign.id))

    def test_auxiliary_lifecycle_requires_system_admin(self):
        row = self.book.create(dict(code='AUX-MANAGE', name='独立压扣'))
        for operation in (row.auxiliary_material_management, lambda: row.write({'active': False}), row.unlink):
            with self.assertRaises(AccessError):
                operation()
        manager = row.with_user(self.admin)
        self.assertEqual(manager.auxiliary_material_management(), {'active': True, 'references': []})
        manager.active = False
        with self.assertRaises(AccessError):
            row.active = True
        self.assertFalse(manager.auxiliary_material_management()['active'])
        manager.active = True
        manager.unlink()
        self.assertFalse(row.exists())

    def test_manager_requires_the_material_company_to_be_current(self):
        foreign = self.env['res.company'].create(dict(name='辅料档案隔离乙'))
        self.admin.company_ids = [Command.link(foreign.id)]
        book = self.book.with_user(self.admin).with_context(allowed_company_ids=[self.env.company.id, foreign.id])
        row = book.create(dict(code='AUX-MANAGE-FOREIGN', name='独立压扣', company_id=foreign.id))
        with self.assertRaisesRegex(AccessError, '切换'):
            row.auxiliary_material_management()
        with self.assertRaisesRegex(AccessError, '切换'):
            row.unlink()
        self.assertTrue(row.with_company(foreign).auxiliary_material_management()['active'])

    def test_library_uses_the_same_records_and_its_own_views(self):
        price = self.env.ref('nodo_cost.action_auxiliary_prices')
        library = self.env.ref('nodo_cost.action_auxiliary_library')
        self.assertEqual(library.res_model, price.res_model)
        self.assertEqual(library.views, [
            [self.env.ref('nodo_cost.auxiliary_library_list').id, 'list'],
            [self.env.ref('nodo_cost.auxiliary_library_form').id, 'form'],
        ])
        self.assertEqual(self.env.ref('nodo_cost.menu_auxiliary_library').action, library)
