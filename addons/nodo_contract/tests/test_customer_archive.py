from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from .customer_sales_fixture import CustomerSalesFixture, cancel_fixture_order


@tagged('nodo', 'post_install', '-at_install')
class TestCustomerArchive(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sample = CustomerSalesFixture(cls.env)
        cls.sample.build()
        cls.primary = cls.sample.customer.with_user(cls.sample.sales)
        cls.secondary = cls.sample.homonym.with_env(cls.primary.env)

    def test_archive_groups_revisions_and_links_the_signed_contract(self):
        case = self.sample
        archive = self.primary.get_nodo_customer_archive({'kind': 'quote', 'keyword': 'AE-202'})
        self.assertEqual(archive['count'], 3)
        self.assertEqual({row['id'] for row in archive['rows']}, {case.cross_year.id, case.lost.id, case.pending.id})
        self.assertEqual(sum(row['id'] == case.cross_year.id for row in archive['rows']), 1)
        document = self.primary.get_nodo_customer_archive_document(case.cross_year.id)
        self.assertEqual([version['label'] for version in document['versions']], ['V2', 'V1'])
        self.assertTrue(document['versions'][0]['accepted_at'])
        self.assertFalse(document['versions'][1]['accepted_at'])
        contract, = document['agreements']
        self.assertEqual(contract['reference'], document['versions'][0]['reference'])
        self.assertEqual(contract['id'], case.cross_year.nodo_agreement_id.id)
        self.assertEqual(contract['filename'], '签订件.pdf')
        self.assertEqual((document['confirmed'], document['amount'], document['currency']), (True, 1000, 'CNY'))
        self.assertEqual(document['date'], f'{case.year}-01-01')
        self.assertNotIn('材料成本', str(document))

    def test_archive_scope_excludes_an_inaccessible_order_and_the_other_homonym(self):
        case = self.sample
        hidden = case.make_quote('不可见报价', user=case.other)
        case.issue(hidden, 800, case.new_year_start)
        self.assertEqual({row['id'] for row in self.secondary.get_nodo_customer_archive()['rows']},
                         {case.older.id, case.recent.id})
        for order in (case.older, hidden):
            with self.assertRaises(UserError):
                self.primary.get_nodo_customer_archive_document(order.id)
        with self.assertRaises(UserError):
            self.secondary.get_nodo_customer_archive_document(case.cross_year.id)
        self.assertEqual(self.primary.get_nodo_customer_archive({})['count'], 3)
        agreement_model = type(self.env['nodo.contract.agreement'])
        with patch.object(agreement_model, 'has_access', return_value=False):
            self.assertFalse(self.primary.get_nodo_customer_archive_document(case.cross_year.id)['agreements'])
            self.assertEqual(self.primary.get_nodo_customer_archive({'kind': 'contract'})['count'], 0)

    def test_archive_keeps_cancelled_order_and_filters_by_company_day(self):
        case = self.sample
        date = f'{case.year}-01-01'
        before = self.secondary.get_nodo_customer_archive({'kind': 'order', 'start': date, 'end': date})
        self.assertEqual([row['id'] for row in before['rows']], [case.recent.id])
        cancel_fixture_order(case.recent)
        rows = self.secondary.get_nodo_customer_archive({'kind': 'order', 'status': 'cancelled'})['rows']
        self.assertEqual([(row['id'], row['status']) for row in rows], [(case.recent.id, '已撤销')])
        self.assertEqual(self.secondary.get_nodo_customer_archive({'kind': 'order', 'status': 'confirmed'})['count'], 1)
        self.assertEqual(self.secondary.get_nodo_customer_sales_detail('total')['values']['nodo_customer_turnover'], 2500)
