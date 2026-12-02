from base64 import b64encode
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

from .customer_sales_fixture import CustomerSalesFixture, cancel_fixture_order


@tagged('nodo', 'post_install', '-at_install')
class TestSalesWorkbench(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.case = CustomerSalesFixture(cls.env)
        cls.case.build()
        cls.sales = cls.env['sale.order'].with_user(cls.case.sales)
        cls.approval = cls.env['sale.order'].with_user(cls.case.approval)

    def row(self, order, group='all', model=None, deadline='all'):
        board = (model if model is not None else self.sales).get_nodo_sales_workbench(
            group=group, deadline=deadline,
        )
        return next(row for row in board['tasks'] if row['id'] == order.id)

    def test_workflow_moves_one_quote_across_queues(self):
        quote = self.case.make_quote('AE-202 铭牌位置核对')
        now = fields.Datetime.now()
        selection = self.row(quote)
        self.assertEqual((selection['status'], selection['status_tone'], selection['show_reason']),
                         ('待选型', 'pending', False))
        self.assertEqual((selection['customer'], selection['ref'], selection['reference']),
                         (self.case.customer.name, self.case.customer.ref, 'AE-202 铭牌位置核对'))
        self.case.issue(quote, 720, now - timedelta(hours=2))
        first = quote.sudo().nodo_active_version_id
        self.assertEqual((self.row(quote, 'feedback')['version'], self.row(quote, 'feedback')['deadline']), ('V1', 'none'))
        followup = self.sales.browse(quote.id).action_nodo_sales_workbench_open('followup')
        self.assertEqual(followup['context']['default_version_id'], first.id)

        quote._nodo_record_feedback(first, 'drawing_change', '铭牌从左门移到右门。', now - timedelta(days=1))
        row = self.row(quote, 'quote', model=self.approval, deadline='overdue')
        self.assertEqual((row['status'], row['role'], row['version']), ('客户要求改图', '批准岗', 'V1'))
        self.assertEqual((row['status_tone'], row['show_reason']), ('supplement', True))
        self.assertIn('铭牌从左门移到右门', row['reason'])
        board = self.approval.get_nodo_sales_workbench(group='contract')
        self.assertEqual(board['deadlines']['overdue'], 0)
        self.assertEqual(board['alerts']['overdue'], 1)
        self.assertEqual(self.approval.get_nodo_sales_workbench(deadline='overdue')['tasks'][0]['id'], quote.id)
        quote.with_user(self.case.approval).action_nodo_return_selection()
        self.assertEqual(self.row(quote)['deadline'], 'none')
        self.case.issue(quote, 800, now - timedelta(minutes=30))
        self.assertEqual(self.row(quote, 'feedback')['version'], 'V2')
        self.assertNotIn('铭牌从左门', self.row(quote, 'feedback')['reason'])

        self.case.accept(quote, now - timedelta(minutes=20))
        row = self.row(quote, 'contract')
        self.assertEqual((row['status'], row['version']), ('待校对', 'V2'))
        self.case.sign(quote, now - timedelta(minutes=10))
        self.assertEqual(self.row(quote, 'contract', model=self.approval)['status'], '已签待转单')
        self.assertFalse(self.approval.get_nodo_sales_workbench()['can_create'])
        self.assertEqual(self.approval.browse(quote.id).action_nodo_sales_workbench_open('agreement')['res_id'],
                         quote.nodo_agreement_id.id)
        quote.nodo_agreement_id.with_user(self.case.approval).action_confirm_order()
        board = self.sales.get_nodo_sales_workbench()
        self.assertNotIn(quote.id, {item['id'] for item in board['tasks']})
        self.assertIn(quote.id, {item['id'] for item in board['orders']})
        self.assertEqual(self.sales.browse(quote.id).nodo_followup_version, 'V2')

    def test_quote_cohort_and_confirmed_order_month(self):
        december = f'{self.case.year - 1}-12'
        january = f'{self.case.year}-01'
        previous = self.sales.get_nodo_sales_workbench_metrics(period=december)
        self.assertEqual([item['value'] for item in previous['metrics'][:2]], [1, 2500])
        self.assertAlmostEqual(previous['metrics'][2]['value'], 100 * 3 / 5)
        self.assertEqual(len([f for f in previous['metrics'][2]['facts'] if f['doc']['id'] == self.case.cross_year.id]), 1)
        current = self.sales.get_nodo_sales_workbench_metrics(period=january)
        self.assertEqual([item['value'] for item in current['metrics']], [2, 1500, None])
        cancel_fixture_order(self.case.cross_year)
        after_cancel = self.sales.get_nodo_sales_workbench_metrics(period=january)
        self.assertEqual([item['value'] for item in after_cancel['metrics'][:2]], [1, 500])

    def test_daily_chart_counts_first_send_once(self):
        quote = self.case.make_quote('AE-202 日报价核对')
        now = fields.Datetime.now()
        self.case.issue(quote, 720, now - timedelta(days=2))
        quote.with_user(self.case.approval).action_nodo_return_selection()
        self.case.issue(quote, 800, now - timedelta(days=1))
        report = self.sales.get_nodo_sales_workbench_metrics()
        self.assertEqual(len(report['days']), 7)
        facts = [fact for day in report['days'] for fact in day['facts'] if fact['doc']['id'] == quote.id]
        self.assertEqual(len(facts), 1)
        self.assertTrue(facts[0]['value'].endswith('V1'))

    def test_search_scope_and_actions_respect_record_permissions(self):
        hidden = self.case.make_quote('仅另组可见的铭牌需求', self.case.homonym, self.case.other)
        self.assertEqual(self.sales.get_nodo_sales_workbench_search('仅另组可见'), [])
        team_matches = self.approval.get_nodo_sales_workbench_search('仅另组可见', 'team')
        self.assertEqual([row['id'] for row in team_matches], [hidden.id])
        results = self.sales.get_nodo_sales_workbench_search(self.case.cross_year.nodo_agreement_id.name)
        self.assertEqual([row['id'] for row in results], [self.case.cross_year.id])
        self.assertIn(self.case.cross_year.id, {row['id'] for row in self.sales.get_nodo_sales_workbench_search('AE-202')})
        with self.assertRaises(AccessError):
            self.sales.get_nodo_sales_workbench(scope='team')
        with self.assertRaises(UserError):
            self.sales.get_nodo_sales_workbench(supplement_only='true')
        with self.assertRaises(AccessError):
            self.sales.browse(hidden.id).action_nodo_sales_workbench_open('order')
        with self.assertRaises(AccessError):
            self.approval.action_nodo_sales_workbench_link('new')
        with self.assertRaises(UserError):
            self.sales.get_nodo_sales_workbench_metrics(period=f'{self.case.year + 1}-01')
        self.assertTrue(self.sales.action_nodo_sales_workbench_link('new')['context']['nodo_quote_entry'])

    def test_quote_management_filters_and_archive_sources(self):
        draft = self.case.make_quote('AE-202 选型阶段核对')
        board = self.sales.get_nodo_quote_management(stage='selection', query='选型阶段核对')
        self.assertEqual((board['scope'], board['total']), ('mine', 1))
        row, = board['rows']
        self.assertEqual((row['id'], row['stage'], row['action_label']), (draft.id, '待选型', '继续选型'))
        self.assertEqual((row['amount'], row['price_note'], row['feedback']), (None, '待核算', ''))
        self.assertEqual(self.sales.browse(draft.id).action_nodo_sales_workbench_open(row['action'])['res_id'], draft.id)

        original = self.case.cross_year
        self.assertEqual(self.sales.get_nodo_quote_management(query=original.name)['total'], 0)
        history = self.sales.get_nodo_quote_management(tab='history', stage='converted', query=original.name)
        (row,) = history['rows']
        self.assertEqual((row['stage'], row['version'], row['amount'], row['price_note']), ('已转单', 'V2', 1000, '含税'))
        customer = self.case.customer.with_user(self.case.sales)
        detail = customer.get_nodo_customer_archive_document(original.id)
        self.assertEqual([version['label'] for version in detail['versions']], ['V2', 'V1'])
        agreement, = detail['agreements']
        self.assertTrue(agreement['converted'])
        self.assertEqual(customer.get_nodo_customer_archive_source(original.id, agreement['id'])['amount'], 1000)
        self.assertEqual(customer.get_nodo_customer_archive_source(original.id)['amount'], 1000)

    def test_quote_management_preserves_scope_and_standard_order_entry(self):
        hidden = self.case.make_quote('排他报价筛选', self.case.homonym, self.case.other)
        self.assertEqual(self.sales.get_nodo_quote_management(query='排他报价筛选')['total'], 0)
        with self.assertRaises(AccessError):
            self.sales.get_nodo_quote_management(scope='team')
        visible = self.approval.get_nodo_quote_management(scope='team', query='排他报价筛选')
        self.assertEqual([row['id'] for row in visible['rows']], [hidden.id])
        self.assertFalse(visible['can_create'])
        with self.assertRaises(UserError):
            self.sales.get_nodo_quote_management(tab='history', stage='selection')

        ordinary = self.env['sale.order'].sudo().create({
            'nodo_contract': False, 'partner_id': self.case.customer.id, 'user_id': self.case.sales.id,
            'pricelist_id': self.case.pricelist.id, 'client_order_ref': '原生销售订单边界', 'state': 'sale',
        })
        self.assertEqual(self.env['sale.order'].sudo().get_nodo_quote_management(
            scope='team', tab='history', query=ordinary.name)['total'], 0)
        quote_action = self.env.ref('sale.sale_order_action_view_quotation_tree')
        order_action = self.env.ref('sale.sale_order_action_view_order_tree')
        self.assertEqual(quote_action.view_id, self.env.ref('nodo_contract.view_nodo_quote_management_list'))
        self.assertEqual(quote_action.act_window_id.path, 'sales')
        self.assertEqual(order_action.view_id, self.env.ref('nodo_contract.view_nodo_order_ledger_list'))
        self.assertEqual(order_action.act_window_id.path, 'orders')

    def test_quote_permanent_delete_checks_role_and_removes_owned_records(self):
        quote = self.case.make_quote('柜体报价删除核对')
        self.case.issue(quote, 800, fields.Datetime.now())
        stored = quote.sudo()
        version = stored.nodo_active_version_id
        events = stored.nodo_quote_event_ids
        lines = stored.order_line
        attachment = self.env['ir.attachment'].create({
            'name': '随报价资料.txt', 'raw': b'Owned by this quotation only',
            'res_model': quote._name, 'res_id': quote.id, 'company_id': stored.company_id.id,
        })
        admin = new_test_user(self.env, login='quote-delete-admin@nodo.test', groups='base.group_system')
        managed = quote.with_user(admin)
        board = self.sales.get_nodo_quote_management(query=quote.name)
        self.assertFalse(board['rows'][0]['can_delete'])
        admin_board = managed.browse().get_nodo_quote_management(scope='team', query=quote.name)
        self.assertTrue(admin_board['rows'][0]['can_delete'])
        with self.assertRaises(AccessError):
            quote.get_nodo_quote_delete_impact()
        impact = managed.get_nodo_quote_delete_impact()
        self.assertFalse(impact['blocker'])
        self.assertIn({'label': '报价版本', 'count': 1}, impact['items'])
        with self.assertRaises(AccessError):
            quote.with_context(nodo_deleting_quote=True).action_nodo_permanently_delete_quote(impact['token'])
        with self.assertRaises(UserError):
            managed.sudo().unlink()
        quote._nodo_log_quote_event('contact', version, note='新登记的客户反馈')
        with self.assertRaisesRegex(UserError, '资料已变化'):
            managed.action_nodo_permanently_delete_quote(impact['token'])
        self.assertTrue(stored.exists())
        impact = managed.get_nodo_quote_delete_impact()
        self.assertTrue(managed.action_nodo_permanently_delete_quote(impact['token']))
        for record in (stored, version, events, lines, attachment):
            self.assertFalse(record.exists())
        self.assertTrue(self.case.customer.exists())
        self.assertTrue(self.case.lost.exists())
        board_after = managed.browse().get_nodo_quote_management(scope='team', query=impact['number'])
        self.assertEqual(board_after['total'], 0)

    def test_quote_delete_keeps_contracts_and_confirmed_orders(self):
        pending = self.case.pending.sudo()
        confirmed = self.case.cross_year.sudo()
        for order, reason in ((pending, '关联合同'), (confirmed, '销售订单')):
            impact = order.get_nodo_quote_delete_impact()
            self.assertIn(reason, impact['blocker'])
            with self.assertRaisesRegex(UserError, reason):
                order.action_nodo_permanently_delete_quote(impact['token'])
            self.assertTrue(order.exists() and order.nodo_agreement_id.exists())

    def test_quote_delete_removes_unconfirmed_drawing_files(self):
        quote = self.sales.with_context(nodo_quote_entry=True).create({
            'partner_id': self.case.customer.id, 'pricelist_id': self.case.pricelist.id,
            'client_order_ref': '图纸待选型删除核对',
        })
        file = {'filename': '柜体原图.pdf', 'content': b64encode(self.case.signing_pdf(False)).decode()}
        drawing = self.env['nodo.contract.drawing'].with_user(self.case.sales).create({
            'order_id': quote.id, 'name': file['filename'], 'file_data': file,
        })
        archived = self.env['nodo.contract.drawing.technical.archive'].create({
            'order_id': quote.id, 'original_drawing_id': drawing.id, 'name': drawing.name,
            'sha256': drawing.sha256, 'file_data': drawing.file_data,
        })
        attachments = self.env['ir.attachment'].search([
            ('res_model', 'in', (drawing._name, archived._name)), ('res_id', 'in', (drawing.id, archived.id)),
            ('res_field', '=', 'file_data'),
        ])
        self.assertEqual(len(attachments), 2)
        admin = quote.sudo()
        impact = admin.get_nodo_quote_delete_impact()
        self.assertIn({'label': '历史图纸', 'count': 1}, impact['items'])
        admin.action_nodo_permanently_delete_quote(impact['token'])
        for record in (quote, drawing, archived, attachments):
            self.assertFalse(record.exists())
