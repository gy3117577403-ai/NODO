from psycopg2 import IntegrityError

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('nodo', 'post_install', '-at_install')
class TestAccessoryPrice(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.admin = new_test_user(cls.env, login='accessory.book.admin@nodo.test', groups='base.group_system')
        cls.costing = new_test_user(cls.env, login='accessory.book.cost@nodo.test',
                                    groups='nodo_base.group_role_costing')
        cls.engineer = new_test_user(cls.env, login='accessory.book.eng@nodo.test',
                                     groups='nodo_base.group_role_engineering')
        cls.book = cls.env['nodo.cost.accessory.price'].with_user(cls.costing)

    def test_price_identity_and_units_are_bound_to_one_specification(self):
        values = dict(code=' xn-base ', name='固定底座', specification='普钢  RAL7035', unit='set')
        rate = self.book.create(values)
        self.assertEqual((rate.code, rate.specification), ('XN-BASE', '普钢 RAL7035'))
        rate.write({'price_per_unit': 126.75, 'basis': 'business'})
        with self.assertRaises(IntegrityError):
            self.book.create(dict(values, specification='普钢 ral7035'))
        for changes in ({'unit': 'piece'}, {'specification': '不锈钢'}, {'code': 'OTHER-BASE'}):
            with self.assertRaises(ValidationError):
                rate.write(changes)
        second = self.book.create(dict(values, specification='不锈钢', unit='piece'))
        self.assertEqual((rate.price_per_unit, second.price_per_unit, second.unit), (126.75, 0.0, 'piece'))
        with self.assertRaises(IntegrityError):
            self.book.create(dict(values, code='XN-NEGATIVE', price_per_unit=-1))

    def test_company_and_roles_are_enforced_on_writes(self):
        foreign = self.env['res.company'].create({'name': '附件档案隔离乙'})
        self.costing.company_ids = [Command.link(foreign.id)]
        book = self.book.with_context(allowed_company_ids=[self.company.id, foreign.id])
        data = dict(code='XN-BASE', name='固定底座', unit='set')
        with self.assertRaises(AccessError):
            book.create(dict(data, company_id=foreign.id))
        foreign_rate = book.with_company(foreign).create(data)
        with self.assertRaises(AccessError):
            book.browse(foreign_rate.id).write({'price_per_unit': 50})
        rate = book.create(data)
        with self.assertRaises(AccessError):
            rate.with_user(self.engineer).with_context(allowed_company_ids=[self.company.id]).write({'price_per_unit': 1})
        with self.assertRaises(AccessError):
            rate.write({'category': 'base'})
        with self.assertRaises(AccessError):
            rate.active = False
        admin = rate.with_user(self.admin).with_context(allowed_company_ids=[self.company.id])
        with self.assertRaises(ValidationError), self.cr.savepoint():
            admin.write({'standard_role': 'conditional'})
        admin.write({'category': 'base', 'standard_role': 'conditional', 'selection_note': '按已确认规则取用'})
        admin.active = False
        self.assertFalse(admin.active)
        admin.active = True
        self.assertTrue(admin.active)

    def test_only_admin_can_delete_an_archive_in_the_current_company(self):
        data = dict(code='LIB-DELETE', name='安装板', unit='piece')
        rate = self.book.create(data)
        with self.assertRaises(AccessError):
            rate.accessory_price_management()
        with self.assertRaises(AccessError):
            rate.unlink()

        other = self.env['res.company'].create({'name': '附件档案隔离丙'})
        self.admin.company_ids = [Command.link(other.id)]
        admin_rate = rate.with_user(self.admin).with_context(allowed_company_ids=[self.company.id, other.id])
        self.assertEqual(admin_rate.accessory_price_management(), {'active': True, 'references': []})
        with self.assertRaises(AccessError):
            admin_rate.with_company(other).accessory_price_management()
        with self.assertRaises(AccessError):
            admin_rate.with_company(other).unlink()
        self.assertTrue(admin_rate.unlink())
        self.assertFalse(rate.exists())
