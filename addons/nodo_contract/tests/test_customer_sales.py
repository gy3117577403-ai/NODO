from datetime import datetime, timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.fields import Domain
from odoo.tests import TransactionCase, tagged

from .customer_sales_fixture import CustomerSalesFixture, cancel_fixture_order
from ..models.customer_sales import SALES_DATA, SALES_FIELDS


@tagged('nodo', 'post_install', '-at_install')
class TestCustomerSales(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sample = CustomerSalesFixture(cls.env)
        cls.sample.build()
        cls.customer = cls.sample.customer.with_user(cls.sample.sales)
        cls.homonym = cls.sample.homonym.with_env(cls.customer.env)

    def _values(self, customer=None, metric='total'):
        return (customer or self.customer).get_nodo_customer_sales_detail(metric)['values']

    def test_revisions_and_signed_agreements_use_one_original_quote(self):
        case = self.sample
        self.assertEqual(case.cross_year.sudo().nodo_quote_versions.mapped('number'), [2, 1])
        values = self._values()
        self.assertEqual(values['nodo_customer_order_count'], 1)
        self.assertEqual(values['nodo_customer_quote_count'], 3)
        self.assertAlmostEqual(values['nodo_customer_signing_rate'], 100 / 3)
        self.assertEqual((values[SALES_DATA]['signed'], values[SALES_DATA]['issued']), (1, 3))
        activity = self.customer.get_nodo_customer_sales_detail('activity')
        self.assertEqual({row['id'] for row in activity['quotes']}, {case.cross_year.id, case.lost.id, case.pending.id})
        version = next(row['version'] for row in activity['quotes'] if row['id'] == case.cross_year.id)
        self.assertEqual(version, 'V2')
        outcomes = self.customer.get_nodo_customer_sales_detail('signing')
        by_id = {row['id']: row for row in outcomes['quotes']}
        self.assertEqual({order_id: row['signing_label'] for order_id, row in by_id.items()}, {
            case.cross_year.id: '已签约', case.lost.id: '失标', case.pending.id: '客户已确认 · 待签约',
        })
        signed = by_id[case.cross_year.id]
        self.assertEqual(signed['agreement_number'], case.cross_year.nodo_agreement_id.name)
        self.assertEqual(signed['signing_date'], f'{case.year}-01-01')
        self.assertNotIn('材料成本', str(activity))

    def test_confirmed_amount_and_year_use_company_local_confirmation_date(self):
        current = self.customer.get_nodo_customer_sales_detail('year')
        deal = current['orders'][0]
        self.assertEqual(deal['date'], f'{self.sample.year}-01-01')
        self.assertEqual(deal['confirmed_at'][:10], f'{self.sample.year - 1}-12-31')
        self.assertEqual((self.sample.cross_year.amount_untaxed, deal['amount']), (800, 1000))
        self.assertEqual(current['values']['nodo_customer_turnover'], 1000)
        self.assertEqual(current['values']['nodo_customer_year_turnover'], 1000)
        same_name = self._values(self.homonym, 'year')
        self.assertEqual(same_name['nodo_customer_turnover'], 3000)
        self.assertEqual(same_name['nodo_customer_year_turnover'], 500)
        self.assertEqual(same_name[SALES_DATA]['last_order_id'], self.sample.recent.id)

    def test_cancellation_recalculates_deals_and_keeps_issued_history(self):
        case = self.sample
        cancel_fixture_order(case.recent)
        values = self._values(self.homonym)
        self.assertEqual((values['nodo_customer_turnover'], values['nodo_customer_year_turnover']), (2500, 0))
        self.assertEqual((values['nodo_customer_order_count'], values['nodo_customer_quote_count']), (1, 2))
        self.assertEqual(values[SALES_DATA]['last_order_id'], case.older.id)
        self.assertEqual(values['nodo_customer_last_deal'], f'{case.year - 1}-12-31')
        self.assertEqual(values[SALES_DATA]['signed'], 2)
        self.assertEqual(values['nodo_customer_signing_rate'], 100)
        self.assertEqual(self._values()['nodo_customer_turnover'], 1000)

    def test_revised_quote_counts_as_signed_only_after_registration_before_order(self):
        case = self.sample
        quote = case.pending
        original = quote.nodo_agreement_id
        self.assertEqual(original.state, 'checking')
        quote.with_user(case.approval).action_nodo_return_selection()
        self.assertEqual(original.state, 'archived')
        returned = self._values()
        self.assertEqual((returned[SALES_DATA]['signed'], returned['nodo_customer_quote_count']), (1, 3))

        revised_at = case.new_year_start + timedelta(hours=1)
        case.issue(quote, 800, revised_at)
        case.accept(quote, revised_at)
        self.assertAlmostEqual(self._values()['nodo_customer_signing_rate'], 100 / 3)
        agreement = case.sign(quote, revised_at)
        self.assertEqual(agreement.state, 'signed')
        self.assertEqual(quote.state, 'sent')
        signed = self._values()
        self.assertAlmostEqual(signed['nodo_customer_signing_rate'], 200 / 3)
        self.assertEqual((signed[SALES_DATA]['signed'], signed['nodo_customer_quote_count']), (2, 3))
        self.assertEqual((signed['nodo_customer_order_count'], signed['nodo_customer_turnover']), (1, 1000))

    def test_inaccessible_agreement_reports_unknown_signing_status_without_details(self):
        agreement_model = type(self.env['nodo.contract.agreement'])
        with patch.object(agreement_model, 'has_access', return_value=False):
            details = self.customer.get_nodo_customer_sales_detail('signing')
        state = details['values'][SALES_DATA]
        self.assertEqual((state['signed'], state['issued'], state['signing_unavailable']), (0, 3, 2))
        by_id = {row['id']: row for row in details['quotes']}
        self.assertTrue(by_id[self.sample.cross_year.id]['signing_unavailable'])
        self.assertEqual(by_id[self.sample.cross_year.id]['agreement_number'], '')

    def test_filters_whole_result_sort_and_record_access(self):
        case = self.sample
        private = case.make_quote('其他销售员报价', user=case.other)
        case.issue(private, 800, case.new_year_start)
        case.accept(private, case.new_year_start)
        case.sign(private, case.new_year_start)
        directory = self.customer.env['res.partner']
        domain = [('id', 'in', (self.customer | self.homonym).ids)]
        result = directory.web_search_read(domain, {field: {} for field in SALES_FIELDS}, limit=1,
                                           order='nodo_customer_turnover DESC')
        self.assertEqual([row['id'] for row in result['records']], self.homonym.ids)
        self.assertEqual(result['length'], 2)
        self.assertEqual(result['nodo_customer_totals']['nodo_customer_turnover'], 4000)
        self.assertEqual(result['nodo_customer_totals']['nodo_customer_quote_count'], 5)
        self.assertEqual(result['nodo_customer_totals'][SALES_DATA]['signed'], 3)
        visible = self._values()
        self.assertEqual((visible['nodo_customer_quote_count'], visible[SALES_DATA]['signed']), (3, 1))
        filtered = directory.get_nodo_customer_sales_detail('year', [('id', '=', self.customer.id)])
        self.assertEqual([row['id'] for row in filtered['orders']], [case.cross_year.id])
        self.assertNotIn(private.id, [row['id'] for row in self.customer.get_nodo_customer_sales_detail('activity')['quotes']])

    def test_customer_filter_counts_and_drilldown_share_the_filtered_population(self):
        base = Domain('id', 'in', (self.customer | self.homonym).ids)
        priority = base & Domain('nodo_key_customer', '=', True)
        selection = priority & Domain('nodo_customer_status', '=', 'cooperating')
        directory = self.customer.env['res.partner']
        filtered = directory.with_context(nodo_customer_filter_scope={
            'base': list(base), 'without_status': list(priority), 'filtered': True,
        })
        result = filtered.web_search_read(list(selection), {SALES_DATA: {}}, limit=1)
        self.assertEqual([row['id'] for row in result['records']], self.customer.ids)
        totals = result['nodo_customer_totals']
        self.assertEqual(totals['filters'], {
            'all': 1, 'cooperating': 1, 'following': 0, 'key_customers': 1,
            'my_customers': 1, 'pending_followup': 0, 'matched': 1, 'total': 2, 'filtered': True,
        })
        with patch.object(type(directory), '_nodo_customer_sales_values', side_effect=AssertionError('unexpected sales totals')):
            contacts = filtered.web_search_read(list(selection), {'name': {}}, limit=1)
        self.assertEqual(contacts['nodo_customer_totals'], {'filters': totals['filters']})
        self.assertEqual([row['id'] for row in contacts['records']], self.customer.ids)
        detail = directory.get_nodo_customer_sales_detail('total', list(selection))
        self.assertEqual(totals['nodo_customer_turnover'], 1000)
        self.assertEqual(detail['values']['nodo_customer_turnover'], 1000)
        self.assertEqual([row['id'] for row in detail['orders']], [self.sample.cross_year.id])
        self.assertFalse(directory.search(priority & Domain('nodo_customer_status', '=', 'following')))
        choices = directory.get_nodo_customer_filter_options(list(base))
        self.assertEqual(set(choices['cities']), {'砚湾', '杉汀'})
        self.assertEqual({owner_id for owner_id, _label in choices['owners']}, {self.sample.sales.id, self.sample.other.id})
        self.assertEqual({state for state, _label in choices['states']}, {self.customer.state_id.id, self.homonym.state_id.id})

    def test_customer_fields_and_filters_belong_to_their_respective_views(self):
        view = self.env.ref
        directory = view('nodo_contract.nodo_customer_list')._get_combined_arch()
        archive = view('nodo_contract.nodo_customer_form')._get_combined_arch()
        report = view('nodo_contract.nodo_customer_sales_list')._get_combined_arch()
        self.assertFalse(set(directory.xpath('//field/@name')) & SALES_FIELDS)
        self.assertFalse(set(archive.xpath('//field/@name')) & SALES_FIELDS)
        self.assertTrue(SALES_FIELDS.issubset(report.xpath('//field/@name')))
        self.assertEqual(report.get('create'), '0')
        self.assertEqual(report.get('delete'), '0')
        search = view('nodo_contract.nodo_customer_search')._get_combined_arch()
        sales_search = view('nodo_contract.nodo_customer_sales_search')._get_combined_arch()
        self.assertFalse(search.xpath("//filter[@name='agreements_pending']"))
        self.assertTrue(sales_search.xpath("//filter[@name='agreements_pending']"))

    def test_pending_contract_filter_uses_the_visible_current_agreement(self):
        case = self.sample
        directory = self.customer.env['res.partner']
        base = Domain('id', 'in', (self.customer | self.homonym).ids)

        def matching(flag):
            return directory.search(base & Domain('nodo_customer_sales_filters', 'in', [flag]))

        self.assertEqual(matching('pending_agreement'), self.customer)
        self.assertEqual(set(matching('signed_agreement').ids), set((self.customer | self.homonym).ids))
        self.assertFalse(matching('unissued'))
        private = case.make_quote('杉汀其他销售待签单', case.homonym, user=case.other)
        case.issue(private, 800, case.new_year_start)
        case.accept(private, case.new_year_start)
        self.assertEqual(matching('pending_agreement'), self.customer)
        pending_detail = self.customer.get_nodo_customer_sales_detail('signing')
        self.assertEqual([row['id'] for row in pending_detail['quotes'] if row['pending_signing']], [case.pending.id])
        case.sign(case.pending, case.new_year_start)
        self.assertFalse(matching('pending_agreement'))

    def test_followup_period_uses_earliest_open_deadline_and_local_day(self):
        case = self.sample
        directory = self.customer.env['res.partner']
        base = Domain('id', 'in', (self.customer | self.homonym).ids)
        now = datetime(case.year, 2, 2, 15, 30)

        def schedule(quote, at):
            quote.env['nodo.contract.quote.followup'].create({
                'order_id': quote.id, 'version_id': quote.sudo().nodo_active_version_id.id,
                'kind': 'contact', 'note': '等待确认交期。', 'followup_at': at,
            }).action_record()

        def matching(period):
            return directory.search(base & Domain('nodo_customer_followup_period', '=', period))

        first = case.make_quote('砚湾跟进')
        later = case.make_quote('砚湾后续跟进')
        second = case.make_quote('杉汀跟进', case.homonym)
        for quote in (first, later, second):
            case.issue(quote, 800, now - timedelta(days=1))
        with patch.object(fields.Datetime, 'now', return_value=now):
            self.assertEqual(set(matching('unscheduled').ids), set((self.customer | self.homonym).ids))
            schedule(first, now - timedelta(minutes=5))
            schedule(later, now + timedelta(days=1))
            schedule(second, now + timedelta(minutes=30))
            self.assertEqual(matching('overdue'), self.customer)
            self.assertFalse(matching('today'))
            self.assertEqual(matching('next_week'), self.homonym)
            schedule(first, now + timedelta(minutes=15))
            self.assertEqual(matching('today'), self.customer)
            self.assertFalse(matching('unscheduled'))

    def test_deal_filters_respect_the_company_date_window_and_cancelled_orders(self):
        case = self.sample
        directory = self.customer.env['res.partner']
        base = Domain('id', 'in', (self.customer | self.homonym).ids)

        def matching(flag):
            return directory.search(base & Domain('nodo_customer_sales_filters', 'in', [flag]))

        first_day = fields.Date.to_date(f'{case.year}-01-01')
        with patch.object(fields.Date, 'context_today', return_value=first_day + timedelta(days=89)):
            self.assertEqual(set(matching('deal_this_year').ids), set((self.customer | self.homonym).ids))
            self.assertEqual(set(matching('deal_recent').ids), set((self.customer | self.homonym).ids))
        with patch.object(fields.Date, 'context_today', return_value=first_day + timedelta(days=90)):
            self.assertFalse(matching('deal_recent'))
        cancel_fixture_order(case.recent)
        self.assertEqual(matching('deal_this_year'), self.customer)

    def test_foreign_currency_requires_a_known_rate_on_the_confirmation_day(self):
        case = self.sample
        day = fields.Date.to_date(f'{case.year}-01-01')
        currency = self.env['res.currency'].create({'name': 'XZZ', 'symbol': 'X', 'rounding': 0.01})
        pricelist = self.env['product.pricelist'].create({'name': '外币报价', 'currency_id': currency.id})
        order = self.env['sale.order'].create({
            'partner_id': self.customer.id, 'state': 'sale', 'date_order': case.new_year_start,
            'pricelist_id': pricelist.id, 'order_line': [Command.create({
                'product_id': case.product.id, 'product_uom_qty': 1, 'price_unit': 50, 'tax_ids': [Command.clear()],
            })],
        })
        rates = self.env['res.currency.rate']
        rates.create({'currency_id': currency.id, 'company_id': case.company.id, 'name': day + timedelta(days=1), 'rate': 0.3})
        details = self.customer.sudo().get_nodo_customer_sales_detail('year')
        self.assertIsNone(next(row['amount'] for row in details['orders'] if row['id'] == order.id))
        self.assertEqual(details['values'][SALES_DATA]['year_pending_rates'], 1)
        rates.create({'currency_id': currency.id, 'company_id': case.company.id, 'name': day, 'rate': 0.2})
        self.env.cr.cache.pop('res.currency.rate.values', None)
        values = self._values(self.customer.sudo())
        self.assertEqual(values['nodo_customer_turnover'], 1250)
        self.assertEqual(values[SALES_DATA]['pending_rates'], 0)

    def test_directory_reports_cny_for_a_non_cny_company(self):
        case = self.sample
        usd = self.env.ref('base.USD')
        case.company.currency_id = usd
        self.assertEqual(case.cross_year.currency_id, self.env.ref('base.CNY'))
        values = self._values()
        self.assertEqual(values[SALES_DATA]['currency'], 'CNY')
        self.assertEqual(values['nodo_customer_turnover'], 1000)

        pricelist = self.env['product.pricelist'].create({'name': '美元报价', 'currency_id': usd.id})
        order = self.env['sale.order'].create({
            'partner_id': self.customer.id, 'state': 'sale', 'date_order': case.new_year_start,
            'pricelist_id': pricelist.id, 'order_line': [Command.create({
                'product_id': case.product.id, 'product_uom_qty': 1, 'price_unit': 50, 'tax_ids': [Command.clear()],
            })],
        })
        customer = self.customer.sudo()
        details = customer.get_nodo_customer_sales_detail('year')
        self.assertIsNone(next(row['amount'] for row in details['orders'] if row['id'] == order.id))
        self.env['res.currency.rate'].create({
            'currency_id': self.env.ref('base.CNY').id, 'company_id': case.company.id,
            'name': f'{case.year}-01-01', 'rate': 7.0,
        })
        self.env.cr.cache.pop('res.currency.rate.values', None)
        self.assertEqual(self._values(customer)['nodo_customer_turnover'], 1350)
