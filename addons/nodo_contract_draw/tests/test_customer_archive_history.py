from copy import deepcopy

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from .customer_archive_history_fixture import CustomerArchiveHistoryFixture


@tagged('nodo', 'post_install', '-at_install')
class TestCustomerArchiveHistory(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.case = CustomerArchiveHistoryFixture(cls.env)
        cls.case.build()
        cls.partner = cls.case.customer.with_user(cls.case.sales)
        cls.order = cls.case.cross_year
        cls.first, cls.second = cls.order.sudo().nodo_quote_versions.sorted('number')

    def test_frozen_two_version_prices_drawings_and_signature(self):
        data = self.partner.get_nodo_customer_archive_history(self.order.id, [self.first.id, self.second.id])
        before, after = data['versions']
        self.assertEqual([before['quote']['total'], after['quote']['total']], [900, 1000])
        self.assertEqual([before['drawings'][0]['revision'], after['drawings'][0]['revision']], ['A0', 'B1'])
        self.assertNotEqual(before['drawings'][0]['digest'], after['drawings'][0]['digest'])
        self.assertTrue(all(version['drawings'][0]['available'] for version in (before, after)))
        self.assertFalse(before['quote_pdf'])
        self.assertTrue(after['quote_pdf'].endswith('-V2-客户报价.pdf'))
        rows = [row for row in data['rows'] if row['state'] != 'same']
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['delta'], 100)
        self.assertEqual(rows[1]['detail'], '铭牌从左门移到右门。')
        self.assertTrue(rows[1]['from_note'])
        self.assertEqual(self.order.nodo_agreement_id.version_id, self.second)
        self.assertEqual(self.order.amount_total, 1000)
        for private in ('pricing_data', 'cost_summary', '材料成本', 'customer_details', 'recipe'):
            self.assertNotIn(private, str(data))

    def test_archive_access_is_limited_to_visible_issued_versions_of_one_order(self):
        given = self.case.pending.sudo().nodo_active_version_id
        with self.assertRaises(UserError):
            self.partner.get_nodo_customer_archive_history(self.order.id, [self.first.id, given.id])
        with self.assertRaises(UserError):
            self.case.homonym.with_user(self.case.sales).get_nodo_customer_archive_history(self.order.id, [self.second.id])
        with self.assertRaises(UserError):
            self.partner.with_user(self.case.other).get_nodo_customer_archive_history(self.order.id, [self.first.id])
        with self.assertRaises(UserError):
            self.partner.get_nodo_customer_archive_history(self.order.id, [self.first.id, self.first.id])
        unsent = self.second.copy(default={'name': f'{self.order.name} / V3', 'number': 3,
                                           'sent_at': False, 'accepted_at': False})
        with self.assertRaises(UserError):
            self.partner.get_nodo_customer_archive_history(self.order.id, [unsent.id])

    def test_missing_drawing_and_mismatched_quote_archive(self):
        pending = self.case.pending
        [data] = self.partner.get_nodo_customer_archive_history(
            pending.id, [pending.sudo().nodo_active_version_id.id],
        )['versions']
        self.assertFalse(any(drawing['available'] for drawing in data['drawings']))
        self.first.nodo_archive_quote_pdf_id = self.second.nodo_archive_quote_pdf_id
        [old] = self.partner.get_nodo_customer_archive_history(self.order.id, [self.first.id])['versions']
        self.assertFalse(old['quote_pdf'])

    def test_legacy_snapshot_and_inconsistent_file_digest(self):
        document = deepcopy(self.first.customer_document)
        document['lines'][0].pop('line_id')
        self.first.customer_document = document
        packets = deepcopy(self.first.nodo_handoff_snapshot)
        next(iter(packets.values()))['drawing']['digest'] = 'inconsistent'
        self.first.nodo_handoff_snapshot = packets
        data = self.partner.get_nodo_customer_archive_history(self.order.id, [self.first.id, self.second.id])
        self.assertEqual(data['rows'][0]['delta'], 100)
        self.assertFalse(data['versions'][0]['drawings'][0]['available'])
        drawing = next(row for row in data['rows'] if row['target'] == 'drawing')
        self.assertEqual(drawing['state'], 'review')

    def test_order_quote_details_use_each_archived_configuration_and_drawing(self):
        packets = deepcopy(self.first.nodo_handoff_snapshot)
        packet = next(iter(packets.values()))
        packet['dimensions']['height'] = 800
        packet['dimensions_label'] = '1000 × 300 × 800 mm'
        self.first.nodo_handoff_snapshot = packets
        before = self.partner.get_nodo_order_quote_version_detail(self.order.id, self.first.id)
        after = self.partner.get_nodo_order_quote_version_detail(self.order.id, self.second.id)
        self.assertFalse(before['previous'])
        self.assertEqual(before['changes'], [])
        self.assertEqual(after['previous']['id'], self.first.id)
        self.assertEqual(before['cabinets'][0]['dimensions']['height'], 800)
        [cabinet] = after['cabinets']
        self.assertEqual(cabinet['dimensions'], {'width': 1000, 'depth': 300, 'height': 801})
        self.assertTrue(cabinet['preview'])
        self.assertEqual((cabinet['kind'], cabinet['quantity']), ('double', 1))
        self.assertEqual(cabinet['door'], '前双开门后背板')
        self.assertTrue(any(item['review'] and 'MS821' in item['name'] for item in cabinet['items']))
        self.assertNotIn('recipe', str(cabinet))
        [difference] = after['changes']
        self.assertEqual([item['revision'] for item in difference['files']], ['A0', 'B1'])
        self.assertEqual(difference['detail'], '铭牌从左门移到右门。')

    def test_order_quote_details_respect_price_access_and_order_version(self):
        sales = self.partner.get_nodo_order_quote_version_detail(self.order.id, self.second.id)
        self.assertFalse(sales['costs'])
        approval = self.partner.with_user(self.case.approval).get_nodo_order_quote_version_detail(self.order.id, self.second.id)
        self.assertEqual(approval['costs'][0]['entries'], [{'label': '材料成本', 'value': '600.00'}])
        given = self.case.pending.sudo().nodo_active_version_id
        with self.assertRaises(UserError):
            self.partner.get_nodo_order_quote_version_detail(self.order.id, given.id)
        with self.assertRaises(UserError):
            self.partner.get_nodo_order_quote_version_detail(self.case.pending.id, given.id)
        with self.assertRaises(UserError):
            self.case.homonym.with_user(self.case.sales).get_nodo_order_quote_version_detail(self.order.id, self.second.id)

    def test_order_quote_details_report_unavailable_archives_without_guessing(self):
        self.first.nodo_handoff_snapshot = {}
        before = self.partner.get_nodo_order_quote_version_detail(self.order.id, self.first.id)
        self.assertNotIn('preview', before['cabinets'][0])
        after = self.partner.get_nodo_order_quote_version_detail(self.order.id, self.second.id)
        [difference] = after['changes']
        self.assertEqual(difference['state'], 'review')
        self.assertFalse(difference['files'][0])
        self.assertTrue(difference['files'][1]['available'])
