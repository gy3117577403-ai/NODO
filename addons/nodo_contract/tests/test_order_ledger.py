from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged

from .customer_sales_fixture import CustomerSalesFixture, cancel_fixture_order


@tagged('nodo', 'post_install', '-at_install')
class TestOrderLedger(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.case = CustomerSalesFixture(cls.env)
        cls.case.build()
        cls.sales = cls.env['sale.order'].with_user(cls.case.sales)
        cls.approval = cls.env['sale.order'].with_user(cls.case.approval)

    def test_order_ledger_uses_confirmations_and_current_filters(self):
        order = self.case.cross_year
        start = f'{self.case.year}-01-01'
        filters = dict(query=order.nodo_agreement_id.name, dateFrom=start, dateTo=start, customer=self.case.customer.id,
                       owner=self.case.sales.id, page=8)
        result = self.sales.get_nodo_order_ledger(filters)
        self.assertEqual((result['scope'], result['page'], result['total']), ('mine', 0, 1))
        row, = result['rows']
        self.assertEqual((row['id'], row['version'], row['confirmation'], row['deadline']), (order.id, 'V2', start, '待补交期'))
        self.assertEqual(result['amounts'], [{'currency': 'CNY', 'amount': 1000}])
        self.assertEqual({item['key']: item['count'] for item in result['categories']},
                         {'all': 1, 'pending': 0, 'supplement': 0, 'risk': 1, 'invoice': 1})
        self.assertEqual(self.sales.get_nodo_order_ledger(dict(filters, stage='supplement'))['amounts'], [])
        self.assertEqual(self.sales.get_nodo_order_ledger(dict(filters, customer=self.case.homonym.id))['total'], 0)
        self.assertEqual(self.sales.get_nodo_order_ledger(dict(filters, dateFrom='', dateTo=f'{self.case.year - 1}-12-31'))['total'], 0)

        details = order.with_user(self.case.sales).get_nodo_order_ledger_details()
        self.assertEqual(details['lines'][0]['amount'], 1000)
        self.assertIn('确认销售订单', [item['label'] for item in details['activity']])
        archive = self.case.customer.with_user(self.case.sales).get_nodo_customer_archive_document(order.id)
        self.assertEqual([entry['label'] for entry in archive['versions']], ['V2', 'V1'])
        self.assertEqual(archive['agreements'][0]['filename'], '签订件.pdf')

        with self.assertRaises(UserError):
            self.sales.get_nodo_order_ledger({'dateFrom': '2026-02-30'})
        cancel_fixture_order(order)
        self.assertEqual(self.sales.get_nodo_order_ledger(filters)['total'], 0)

    def test_order_ledger_enforces_company_owner_and_team_scope(self):
        now = fields.Datetime.now()
        other = self.case.make_quote('异负责人订单', self.case.homonym, self.case.other)
        self.case.issue(other, 800, now)
        self.case.accept(other, now)
        self.case.confirm(other, now)
        self.assertEqual(self.sales.get_nodo_order_ledger({'query': other.name})['total'], 0)
        with self.assertRaises(AccessError):
            self.sales.get_nodo_order_ledger({'scope': 'team'})
        with self.assertRaises(AccessError):
            other.with_user(self.case.sales).get_nodo_order_ledger_details()
        team = self.approval.get_nodo_order_ledger({'scope': 'team', 'query': other.name})
        self.assertEqual([row['id'] for row in team['rows']], [other.id])
        self.assertFalse(team['can_create'])
        self.assertEqual(other.with_user(self.case.approval).get_nodo_order_ledger_details('team')['row']['id'], other.id)

        company = self.env['res.company'].create({'name': '银砚成套设备'})
        self.case.approval.sudo().company_ids += company
        self.assertFalse(self.approval.with_company(company).get_nodo_order_ledger({'scope': 'team', 'query': other.name})['rows'])
        with self.assertRaises(AccessError):
            other.with_user(self.case.approval).with_company(company).get_nodo_order_ledger_details('team')
        old_list = self.sales.action_nodo_order_ledger_standard('mine')
        self.assertEqual(old_list['views'][0], (self.env.ref('sale.sale_order_list_with_dashboard').id, 'list'))
