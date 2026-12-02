from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('nodo', 'post_install', '-at_install')
class TestPackagingPrice(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.book = cls.env['nodo.cost.packaging.price']
        cls.values = dict(name='缠绕膜', specification='透明 500 mm', unit='米',
                          price_per_unit=0.0125, source_note='包装单价验收样例')
        cls.costing = new_test_user(cls.env, login='packaging.costing@nodo.test',
                                    groups='nodo_base.group_role_costing')
        cls.approval = new_test_user(cls.env, login='packaging.approval@nodo.test',
                                     groups='nodo_base.group_role_approval')
        cls.sales = new_test_user(cls.env, login='packaging.sales@nodo.test', groups='nodo_base.group_role_sales')

    def test_register_and_archive_packaging_price(self):
        book = self.book.with_user(self.costing)
        entry = book.create(self.values)
        self.assertEqual((entry.unit, entry.price_per_unit, entry.source_note),
                         ('米', 0.0125, self.values['source_note']))
        entry.write({'price_per_unit': 0.0168})
        self.assertEqual(entry.with_user(self.approval).price_per_unit, 0.0168)
        entry.write({'active': False})
        self.assertFalse(book.search([('id', '=', entry.id)]))
        self.assertEqual(book.with_context(active_test=False).search([('id', '=', entry.id)]), entry)
        action = self.env.ref('nodo_cost.action_packaging_prices')
        self.assertEqual((action.res_model, action.path), (book._name, 'packaging-prices'))

    def test_packaging_price_permissions_and_company(self):
        entry = self.book.with_user(self.costing).create(self.values)
        with self.assertRaises(AccessError):
            entry.with_user(self.approval).write({'price_per_unit': 2})
        with self.assertRaises(AccessError):
            entry.with_user(self.sales).read(['price_per_unit'])
        company = self.env['res.company'].create({'name': '岚屿包装核对'})
        foreign = self.book.create({**self.values, 'company_id': company.id})
        self.assertNotIn(foreign.id, self.book.with_user(self.costing).search([]).ids)
        with self.assertRaises(AccessError):
            entry.write({'company_id': company.id})
        with self.assertRaises(AccessError):
            self.book.with_user(self.costing).create({**self.values, 'company_id': company.id})

    def test_invalid_packaging_price_and_unit(self):
        book = self.book.with_user(self.costing)
        for amount in (0, -1, float('inf'), float('nan')):
            with self.subTest(amount=amount), self.assertRaises(ValidationError):
                book.create({**self.values, 'price_per_unit': amount})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            book.create({**self.values, 'unit': ' '})
