from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

from .customer_sales_fixture import CustomerSalesFixture, cancel_fixture_order


@tagged('nodo', 'post_install', '-at_install')
class TestCrmOverview(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.case = CustomerSalesFixture(cls.env)
        cls.case.build()
        cls.sales = cls.env['res.partner'].with_user(cls.case.sales)
        cls.december = f'{cls.case.year - 1}-12'
        cls.january = f'{cls.case.year}-01'

    def report(self, mode, period=None):
        return self.sales.get_nodo_crm_overview(mode, period or self.december, self.case.customer.id)

    def test_issued_versions_and_customer_boundaries(self):
        report = self.report('quote')
        self.assertEqual([m['value'] for m in report['metrics']], [3, 1, 3])
        (row,) = report['tables'][1]['rows']
        self.assertEqual(row['values'], [900, 1000])
        self.assertEqual(row['cells'][-1], '+¥100.00')
        self.assertEqual(row['version_ids'], self.case.cross_year.sudo().nodo_quote_versions.sorted('number').ids)
        other = self.sales.get_nodo_crm_overview('quote', 'all', self.case.homonym.id)
        self.assertEqual(other['metrics'][0]['value'], 2)
        self.assertEqual({r['docs'][0]['ref'] for r in other['tables'][0]['rows']}, {'CY-0213'})
        hidden = self.case.make_quote('其他销售员已发报价', customer=self.case.homonym, user=self.case.other)
        self.case.issue(hidden, 800, self.case.previous_year_end)
        visible = self.sales.get_nodo_crm_overview('quote', 'all', self.case.homonym.id)
        self.assertEqual(visible['metrics'][0]['value'], 2)
        admin = self.env['res.partner'].get_nodo_crm_overview('quote', 'all', self.case.homonym.id)
        self.assertEqual(admin['metrics'][0]['value'], 3)
        self.assertEqual({r['docs'][0]['ref'] for r in admin['tables'][0]['rows']}, {'CY-0213'})

    def test_signing_cohort_and_date(self):
        report = self.report('sign')
        self.assertEqual(report['metrics'][0]['value'], 0)
        self.assertAlmostEqual(report['metrics'][2]['value'], 100 / 3)
        report = self.report('sign', self.january)
        self.assertEqual(report['metrics'][0]['value'], 1000)
        self.assertEqual(report['metrics'][1]['value'], 1)
        self.assertIsNone(report['metrics'][2]['value'])
        (waiting,) = report['tables'][1]['rows']
        self.assertEqual(waiting['status'], '待校对')
        self.assertEqual(waiting['docs'][0]['id'], self.case.pending.id)

    def test_order_dates_cancellation_and_model_amount(self):
        self.assertEqual(self.report('order')['metrics'][0]['value'], 0)
        live = self.report('order', self.january)
        self.assertEqual([m['value'] for m in live['metrics']], [1000, 1, 1])
        self.assertEqual(live['tables'][2]['rows'][0]['values'], [1000])
        cancel_fixture_order(self.case.cross_year)
        changed = self.report('order', self.january)
        self.assertEqual(changed['metrics'][0]['value'], 0)
        self.assertEqual(changed['tables'][0]['rows'][0]['status'], '已撤销')
        self.assertFalse(changed['tables'][2]['rows'])

    def test_cash_demo_separate_and_unknown_due(self):
        active = self.report('cash')
        self.assertTrue(active['unavailable'])
        self.assertTrue(all(m['value'] is None for m in active['metrics']))
        self.assertFalse(any(t['rows'] for t in active['tables']))
        example = self.sales.get_nodo_crm_overview('cash', self.january, self.case.customer.id, demo=True)
        self.assertFalse(example['customer'])
        self.assertEqual([m['value'] for m in example['metrics']], [2400, 1200, 600])
        (late,) = example['tables'][2]['rows']
        self.assertEqual(late['cells'][1], '15 天')
        self.assertNotIn('A2', {r['key'] for r in example['tables'][2]['rows']})
        self.assertEqual(next(r for r in example['tables'][1]['rows'] if r['key'] == 'A2')['status'], '到期日待确认')
        self.assertFalse(self.report('cash')['demo'])

    def test_foreign_order_waits_for_a_verified_confirmation_day_rate(self):
        case = self.case
        currency = self.env['res.currency'].create({'name': 'XQR', 'symbol': 'Q', 'rounding': 0.01})
        pricelist = self.env['product.pricelist'].create({'name': '柜体外币价', 'currency_id': currency.id})
        order = self.env['sale.order'].create(
            {
                'partner_id': case.customer.id,
                'user_id': case.sales.id,
                'state': 'sale',
                'date_order': case.previous_year_end,
                'pricelist_id': pricelist.id,
                'order_line': [
                    Command.create(
                        {
                            'product_id': case.product.id,
                            'product_uom_qty': 1,
                            'price_unit': 50,
                            'tax_ids': [Command.clear()],
                        }
                    )
                ],
            }
        )

        self.assertNotIn(order.id, [r['docs'][0]['id'] for r in self.report('order')['tables'][0]['rows']])

        def row():
            report = self.env['res.partner'].get_nodo_crm_overview('order', self.december, case.customer.id)
            return next(r for r in report['tables'][0]['rows'] if r['docs'][0]['id'] == order.id)

        self.assertIsNone(row()['values'][0])
        self.env['res.currency.rate'].create(
            {
                'currency_id': currency.id,
                'company_id': case.company.id,
                'name': case.previous_year_end.date(),
                'rate': 0.2,
            }
        )
        self.env.cr.cache.pop('res.currency.rate.values', None)
        self.assertEqual(row()['values'], [250])

    def test_source_permissions_company_and_invalid_parameters(self):
        user = new_test_user(self.env, login='overview-reader@nodo.test', groups='base.group_user')
        with self.assertRaises(AccessError):
            self.env['res.partner'].with_user(user).get_nodo_crm_overview('quote', self.december)
        foreign = self.env['res.company'].create({'name': '澄屿异地事业部'})
        subject = self.env['res.partner'].create(
            {'name': '澄屿异地客户主体', 'is_company': True, 'company_id': foreign.id}
        )
        with self.assertRaises(AccessError):
            self.sales.get_nodo_crm_overview('order', 'all', subject.id)
        with self.assertRaises(UserError):
            self.sales.get_nodo_crm_overview('quote', '2026-13')
        with self.assertRaises(UserError):
            self.sales.get_nodo_crm_overview('order', 'all', demo=True)

    def test_customer_and_sales_menus(self):
        crm = self.env.ref('crm.crm_menu_root')
        sales = self.env.ref('sale.sale_menu_root')
        directory = self.env.ref('nodo_contract.menu_nodo_customer_management')
        overview = self.env.ref('nodo_contract.menu_customer_sales_overview')
        report = self.env.ref('nodo_contract.menu_customer_sales_report')
        workbench = self.env.ref('nodo_contract.menu_nodo_sales_workbench')
        quotations = self.env.ref('sale.menu_sale_quotations')
        pipeline = self.env.ref('crm.crm_menu_sales')
        menus = self.env['ir.ui.menu'].with_user(self.case.sales).load_web_menus(False)
        self.assertEqual(menus[crm.id]['actionPath'], 'customer-management')
        self.assertEqual(menus[crm.id]['children'], [directory.id])
        self.assertEqual(menus[overview.id]['actionPath'], 'customer-sales-overview')
        self.assertEqual(menus[report.id]['actionPath'], 'customer-sales-report')
        self.assertEqual(menus[sales.id]['actionID'], self.env.ref('nodo_contract.action_nodo_sales_workbench').id)
        self.assertEqual(menus[sales.id]['actionPath'], 'sales-workbench')
        self.assertEqual(menus[quotations.id]['actionID'], self.env.ref('sale.action_quotations_with_onboarding').id)
        self.assertIn(overview.id, menus[sales.id]['children'])
        self.assertIn(report.id, menus[sales.id]['children'])
        self.assertFalse(self.env.ref('sale.res_partner_menu').active)
        self.assertEqual(pipeline.parent_id, sales)
        for xmlid in ('crm.crm_menu_leads', 'crm.crm_menu_report', 'crm.crm_menu_config'):
            self.assertEqual(self.env.ref(xmlid).parent_id, pipeline)
        if self.env['res.lang']._lang_get('zh_CN'):
            self.assertEqual(pipeline.with_context(lang='zh_CN').name, '商机')
            self.assertEqual(self.env.ref('crm.crm_menu_report').with_context(lang='zh_CN').name, '商机报表')
        self.assertEqual(self.env.ref('crm.crm_lead_action_pipeline').path, 'crm')
        for colleague in (self.case.costing, self.case.approval):
            visible = self.env['ir.ui.menu'].with_user(colleague)._visible_menu_ids()
            self.assertIn(workbench.id, visible)
            self.assertIn(overview.id, visible)
            self.assertIn(report.id, visible)
        viewer = new_test_user(self.env, login='no-sales-menus@nodo.test', groups='base.group_user',
                               context={'no_reset_password': True})
        visible = self.env['ir.ui.menu'].with_user(viewer)._visible_menu_ids()
        self.assertFalse({workbench.id, overview.id, report.id} & visible)

    def test_trend_sources(self):
        report = self.report('quote', self.january)
        self.assertEqual(len(report['trend']['rows']), 6)
        last = report['comparators']['previous']
        self.assertEqual((last['period'], last['value']), (self.december, 3))
        all_months = self.report('order', 'all')['trend']['rows']
        self.assertEqual(all_months[-1]['key'], self.january)
        self.assertEqual(all_months[-1]['refs'][0]['right'][1], '无业务记录')

    def test_customer_insights_use_original_quotes_company_dates_and_customer_ids(self):
        customer = self.sales.browse(self.case.customer.id)
        history = customer.get_nodo_customer_insights(self.case.year - 1)
        self.assertEqual(len(history['months']), 12)
        december = history['months'][-1]
        self.assertEqual(december['month'], self.december)
        self.assertEqual((december['current']['quote'], december['current']['revision']), (3, 1))
        self.assertEqual(december['current']['order'], 0)
        self.assertEqual({fact['doc']['ref'] for fact in december['facts']['quote']}, {'CY-0212'})
        self.assertAlmostEqual(history['metrics'][1]['value'], 100 / 3)
        self.assertEqual(history['opportunity']['doc']['id'], self.case.pending.id)

        january = customer.get_nodo_customer_insights(self.case.year)['months'][0]
        self.assertEqual(january['month'], self.january)
        self.assertEqual((january['current']['sign'], january['current']['order']), (1, 1000))
        self.assertEqual(january['facts']['sign'][0]['agreement_id'], self.case.cross_year.nodo_agreement_id.id)

        homonym = self.sales.browse(self.case.homonym.id).get_nodo_customer_insights(self.case.year - 1)
        self.assertEqual(homonym['totals']['quote'], 2)
        self.assertEqual({fact['doc']['ref'] for fact in homonym['months'][-1]['facts']['quote']}, {'CY-0213'})
        with self.assertRaises(UserError):
            customer.get_nodo_customer_insights(self.case.year + 1)

    def test_management_summary_reuses_financial_totals_and_enforces_role(self):
        with self.assertRaises(AccessError):
            self.sales.get_nodo_crm_overview('summary', self.december)
        managers = self.env['res.partner'].with_user(self.case.approval)
        result = managers.get_nodo_crm_overview('summary', self.december, self.case.customer.id)
        self.assertEqual(result['metrics'][0]['value'], self.report('order')['metrics'][0]['value'])
        self.assertEqual(result['metrics'][1]['value'], self.report('sign')['metrics'][2]['value'])
        self.assertEqual([m['value'] for m in result['activity']], [3, 1, 0, 0])
        self.assertEqual(result['opportunity_count'], 1)
        self.assertEqual(result['opportunities'][0]['status'], '待校对')
        self.assertEqual(result['opportunities'][0]['doc']['id'], self.case.pending.id)
        other_owner = managers.get_nodo_crm_overview('summary', self.december, self.case.customer.id,
                                                    owner_id=self.case.other.id)
        self.assertEqual([m['value'] for m in other_owner['activity']], [0, 0, 0, 0])
        self.assertFalse(other_owner['opportunities'])
        with self.assertRaises(UserError):
            managers.get_nodo_crm_overview('summary', self.december, owner_id='1')

    def test_quote_reference_returns_latest_confirmed_order_under_sales_rules(self):
        customer = self.sales.browse(self.case.customer.id)
        result = customer.get_nodo_customer_quote_reference(self.case.company.id)['order']
        self.assertEqual((result['number'], result['amount'], result['version']), (self.case.cross_year.name, 1000, 'V2'))
        self.assertEqual(result['lines'][0]['spec'], '1000 × 300 × 801')
        self.assertNotIn('材料成本', str(result))
        other = customer.with_user(self.case.other)
        self.assertFalse(other.get_nodo_customer_quote_reference(self.case.company.id)['order'])
        with self.assertRaises(AccessError):
            customer.get_nodo_customer_quote_reference(0)
