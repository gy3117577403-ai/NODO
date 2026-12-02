from base64 import b64encode
from io import BytesIO
from unittest.mock import patch

from lxml import etree

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user
from odoo.tools.pdf import PdfFileWriter


@tagged('nodo', 'post_install', '-at_install')
class TestContract(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.currency = cls.env.ref('base.CNY')
        cls.company = cls.env['res.company'].create({'name': '岚格柜体', 'currency_id': cls.currency.id})
        cls.env = cls.env(context={**cls.env.context, 'allowed_company_ids': [cls.company.id]})
        for role in ('sales', 'costing', 'approval'):
            setattr(cls, role, new_test_user(
                cls.env, login=f'{role}-contract@nodo.test', groups=f'nodo_base.group_role_{role}',
                company_id=cls.company.id, company_ids=[Command.set(cls.company.ids)],
            ))
        cls.another_seller = new_test_user(
            cls.env, login='another-contract@nodo.test', groups='nodo_base.group_role_sales',
            company_id=cls.company.id, company_ids=[Command.set(cls.company.ids)],
        )
        cls.customer = cls.env['res.partner'].create({'name': '砚湾设备'})
        cls.pricelist = cls.env['product.pricelist'].create({
            'name': '人民币报价', 'currency_id': cls.currency.id, 'company_id': cls.company.id,
        })
        cls.product = cls.env['product.product'].create({
            'name': 'JA 单柜', 'nodo_cabinet_series': 'JA', 'list_price': 999, 'taxes_id': [Command.clear()],
        })
        cls.accessory = cls.env['product.product'].create({
            'name': '安装板', 'nodo_quote_accessory_name': '安装板', 'nodo_quote_accessory_category': '通用附件',
        })
        cls.orders = cls.env['sale.order']

    def _quote(self):
        return self.orders.with_user(self.sales).with_context(default_nodo_contract=True).create({
            'partner_id': self.customer.id, 'pricelist_id': self.pricelist.id,
            'nodo_selection_ids': [Command.create({
                'product_id': self.product.id, 'product_uom_qty': 2,
                'nodo_width': 900, 'nodo_depth': 400, 'nodo_height': 1800,
                'nodo_manual_remark': True, 'nodo_remark': '每台配安装板。',
                'tax_ids': [Command.clear()],
                'nodo_attachments': [Command.create({
                    'product_id': self.accessory.id, 'quantity': 1, 'actual_dimensions': '{"长度": 600}',
                })],
            })],
        })

    def _calculate_with_service_result(self, costing_quote):
        line = costing_quote.order_line
        result = {
            line.id: {
                'price_unit': 1234.50,
                'response': {'quote_line_id': 'contract-test-price'},
                'item': {'quote_cost_display': {'values': {'材料成本': '650.00'}}},
            },
        }
        # Supply a fixed response for workflow assertions. The genuine pricing
        # rules and their numerical results require the separate original service.
        with patch.object(type(costing_quote), '_nodo_calculate', return_value=result):
            costing_quote.action_nodo_calculate()

    def _send_quote_version(self, quote):
        quote.action_nodo_submit_costing()
        self._calculate_with_service_result(quote.with_user(self.costing))
        quote.action_nodo_submit_approval()
        quote.with_user(self.approval).action_nodo_approve()
        quote.action_nodo_mark_sent()
        return quote.sudo().nodo_active_version_id

    def _followup(self, quote, version, kind, note, date=False):
        return quote.env['nodo.contract.quote.followup'].create({
            'order_id': quote.id, 'version_id': version.id, 'kind': kind, 'note': note, 'followup_at': date,
        }).action_record()

    def _accept_quote(self, quote):
        quote.write({'nodo_acceptance_note': '客户确认已发出版本。'})
        quote.action_nodo_accept()
        return quote.nodo_agreement_id

    def _signing(self, agreement):
        writer = PdfFileWriter()
        writer.add_blank_page(width=300, height=300)
        output = BytesIO()
        writer.write(output)
        return agreement.env['nodo.contract.agreement.sign'].create({
            'agreement_id': agreement.id, 'review_number': agreement.review_number,
            'filename': '合同签订件.pdf', 'file': b64encode(output.getvalue()).decode(),
        })

    def test_selection_survives_missing_pricing_and_cannot_be_issued(self):
        quote = self._quote()
        self.assertEqual(quote.order_line.price_unit, 0)
        self.assertEqual(quote.order_line.nodo_effective_door, '前双开门后背板')
        self.assertEqual(quote.order_line.nodo_attachments._nodo_dimensions(), {'长度': 600})
        self.assertFalse(quote.with_user(self.another_seller).has_access('read'))
        with self.assertRaises(AccessError):
            quote.order_line.write({'price_unit': 1})
        with self.assertRaises(AccessError):
            quote.write({'nodo_quote_stage': 'approved'})
        quote.action_nodo_submit_costing()
        costing_quote = quote.with_user(self.costing)
        with self.assertRaisesRegex(UserError, '未配置原报价服务'):
            costing_quote.action_nodo_calculate()
        self.assertEqual(quote.nodo_quote_stage, 'costing')
        self.assertFalse(quote.nodo_quote_ready)
        with self.assertRaises(UserError):
            quote.action_nodo_submit_approval()
        with self.assertRaises(UserError):
            quote.action_nodo_quote_pdf()
        with self.assertRaises(UserError):
            quote.action_nodo_quote_excel()
        with self.assertRaises(UserError):
            quote.with_user(self.approval).action_confirm()

    def test_sales_quotation_form_excludes_unreadable_native_cost_columns(self):
        view_id = self.env.ref('sale.view_order_form').id
        arch = etree.fromstring(self.orders.with_user(self.sales).get_view(view_id, 'form')['arch'])
        self.assertTrue(arch.xpath(".//field[@name='nodo_quote_drawing_ids']"))
        self.assertTrue(arch.xpath(".//field[@name='tax_totals']"))
        self.assertFalse(arch.xpath(".//field[@name='invoice_count' or @name='journal_id']"))
        names = {node.get('name') for node in arch.xpath(".//field[@name='order_line']//field")}
        self.assertFalse(names & {'margin', 'margin_percent', 'purchase_price'})

    def test_approval_view_loads_only_available_sales_features(self):
        orders = self.orders.with_user(self.approval)
        form = etree.fromstring(orders.get_view(self.env.ref('sale.view_order_form').id, 'form')['arch'])
        self.assertTrue(form.xpath('.//button[@name="action_nodo_approve"]'))
        self.assertFalse(form.xpath('.//field[@name="sale_order_template_id"]'))
        listing = etree.fromstring(orders.get_view(self.env.ref('sale.view_quotation_tree_with_onboarding').id, 'list')['arch'])
        self.assertNotEqual(listing.get('js_class'), 'sale_dashboard_list')
        quote = self._quote()
        quote.action_nodo_submit_costing()
        self._calculate_with_service_result(quote.with_user(self.costing))
        totals = quote.with_user(self.approval).read(['extra_total_fields'])[0]['extra_total_fields']
        self.assertTrue(totals)
        self.assertTrue(all(not group['lines'] for group in totals))

    def test_selected_version_is_approved_issued_accepted_and_confirmed(self):
        quote = self._quote()
        quote.action_nodo_submit_costing()
        self._calculate_with_service_result(quote.with_user(self.costing))
        quote.action_nodo_submit_approval()
        with self.assertRaises(AccessError):
            quote.action_nodo_approve()

        approver_quote = quote.with_user(self.approval)
        approver_quote.action_nodo_approve()
        version = approver_quote.nodo_active_version_id
        self.assertEqual(version.approved_by, self.approval)
        self.assertFalse(version.with_user(self.sales).has_access('read'))
        document = quote._nodo_customer_document()
        self.assertEqual(document['lines'][0]['unit_price'], 1234.50)
        self.assertEqual(document['lines'][0]['remark'], '每台配安装板。')
        self.assertEqual(document['total'], 2469)
        self.assertNotIn('材料成本', str(document))
        self.assertEqual(quote.action_nodo_quote_pdf()['report_name'], 'nodo_contract.customer_quote_pdf')
        self.assertTrue(quote.action_nodo_quote_excel()['url'].endswith(f'/{quote.id}/xlsx'))

        quote.action_nodo_mark_sent()
        with self.assertRaises(ValidationError):
            quote.action_nodo_accept()
        agreement = self._accept_quote(quote)
        self.assertEqual((agreement.version_id, agreement.state, agreement.amount), (version, 'checking', 2469))
        self.assertEqual(agreement.document['lines'][0]['accessories'][0]['name'], '安装板')
        self.assertEqual(quote.action_nodo_generate_agreement()['res_id'], agreement.id)
        with self.assertRaises(AccessError):
            quote.action_confirm()
        with self.assertRaisesRegex(UserError, '完成合同校对'):
            approver_quote.action_confirm()
        agreement.write({'delivery_method': 'delivery'})
        agreement.action_submit_review()
        with self.assertRaisesRegex(UserError, '完成合同校对'):
            approver_quote.action_confirm()
        with self.assertRaises(AccessError):
            agreement.action_approve_review()
        agreement.with_user(self.approval).action_approve_review()
        with self.assertRaisesRegex(UserError, '上传签订件'):
            approver_quote.action_confirm()
        signing = self._signing(agreement)
        signing.action_sign()
        self.assertEqual(agreement.signed_file.content, signing.file.content)
        with self.assertRaisesRegex(UserError, '已登记签订'):
            approver_quote.action_nodo_return_selection()
        with self.assertRaises(AccessError):
            agreement.write({'signed_file': False})
        with self.assertRaises(AccessError):
            agreement.with_user(self.another_seller).read(['signed_file'])

        order_ref = quote.name
        approver_quote.action_confirm()
        approver_quote.action_confirm()
        self.assertEqual((quote.state, quote.nodo_quote_stage), ('sale', 'sale'))
        self.assertEqual((quote.name, quote.nodo_agreement_id, agreement.state), (order_ref, agreement, 'confirmed'))
        self.assertEqual(agreement.confirmed_by, self.approval)
        self.assertEqual(len(quote.nodo_quote_event_ids.filtered(lambda event: event.kind == 'order_confirmed')), 1)
        self.assertEqual(quote.amount_total, document['total'])
        self.assertEqual(quote._nodo_customer_document(), document)

    def test_contract_review_invalidates_the_previous_signing_form(self):
        quote = self._quote()
        self._send_quote_version(quote)
        agreement = self._accept_quote(quote)
        with self.assertRaises(ValidationError):
            agreement.action_submit_review()
        agreement.write({'delivery_method': 'delivery'})
        agreement.action_submit_review()
        approved_by = agreement.with_user(self.approval)
        approved_by.action_approve_review()
        signing = self._signing(agreement)
        with self.assertRaises(UserError):
            agreement.write({'terms_note': '评审后调整条款'})
        approved_by.action_return_checking()
        agreement.write({'terms_note': '校对后的交付说明'})
        agreement.action_submit_review()
        approved_by.action_approve_review()
        with self.assertRaisesRegex(UserError, '评审已更新'):
            signing.action_sign()
        self.assertFalse(agreement.signed_file)

    def test_unsigned_contract_is_archived_when_the_quote_is_revised(self):
        quote = self._quote()
        first_version = self._send_quote_version(quote)
        first = self._accept_quote(quote)
        quote.with_user(self.approval).action_nodo_return_selection()
        self.assertEqual(first.state, 'archived')
        self.assertFalse(quote.nodo_agreement_id)
        second_version = self._send_quote_version(quote)
        second = self._accept_quote(quote)
        self.assertEqual((first.version_id, second.version_id), (first_version, second_version))
        self.assertNotEqual(first.name, second.name)
        self.assertEqual(len(quote.nodo_agreement_ids), 2)
        with self.assertRaises(UserError):
            first.with_user(self.approval).action_confirm_order()

    def test_returned_version_is_kept_and_cost_override_clears_active_amount(self):
        quote = self._quote()
        quote.action_nodo_submit_costing()
        costing_quote = quote.with_user(self.costing)
        self._calculate_with_service_result(costing_quote)
        costing_quote.order_line.write({'nodo_coefficient': 0.95})
        self.assertFalse(quote.nodo_quote_ready)
        self.assertEqual(quote.order_line.price_unit, 0)
        self._calculate_with_service_result(costing_quote)
        quote.action_nodo_submit_approval()
        quote.with_user(self.approval).action_nodo_return_selection()
        self.assertEqual(quote.nodo_quote_stage, 'selection')
        self.assertEqual(set(costing_quote.nodo_quote_versions.mapped('number')), {1, 2})
        self.assertFalse(quote.nodo_quote_ready)

    def test_feedback_is_version_bound_when_revising_and_sending_again(self):
        quote = self._quote()
        with self.assertRaises(UserError):
            quote.action_nodo_open_followup()
        first = self._send_quote_version(quote)
        self.assertEqual(quote.action_nodo_open_followup()['context']['default_version_id'], first.id)
        date = fields.Datetime.add(fields.Datetime.now(), days=2)
        self._followup(quote, first, 'drawing_change', '更新 B1 图纸。', date)
        self.assertEqual((quote.nodo_quote_stage, quote.nodo_customer_feedback, quote.nodo_next_followup_at),
                         ('sent', 'drawing_change', date))
        with self.assertRaises(AccessError):
            quote.action_nodo_return_selection()
        quote.with_user(self.approval).action_nodo_return_selection()
        self.assertEqual(quote.nodo_followup_version, 'V1')
        self.assertEqual(quote.nodo_next_followup_at, date)
        second = self._send_quote_version(quote)
        self.assertEqual((first.number, second.number), (1, 2))
        self.assertEqual((quote.nodo_followup_version, quote.nodo_customer_feedback, quote.nodo_next_followup_at),
                         ('V2', 'pending', False))
        self._followup(quote, first, 'contact', '补登 V1 沟通记录。', date)
        self.assertEqual((quote.nodo_customer_feedback, quote.nodo_next_followup_at), ('pending', False))
        with self.assertRaisesRegex(UserError, '当前已发出的有效报价版本'):
            self._followup(quote, first, 'lost', 'V1 已被替代。')
        events = quote.nodo_quote_event_ids
        self.assertEqual(events.filtered(lambda event: event.kind == 'drawing_change').version_label, 'V1')
        self.assertEqual(set(events.filtered(lambda event: event.kind == 'approve').mapped('version_label')), {'V1', 'V2'})
        self.assertEqual(events.filtered(lambda event: event.kind == 'return_selection').actor_id, self.approval)

    def test_loss_closes_followup_and_uses_reason_without_converting(self):
        quote = self._quote()
        version = self._send_quote_version(quote)
        self._followup(quote, version, 'contact', '待确认采购结果。', fields.Datetime.add(fields.Datetime.now(), days=1))
        self.assertTrue(quote.nodo_next_followup_at)
        with self.assertRaises(ValidationError):
            self._followup(quote, version, 'lost', '  ')
        self.assertEqual(quote.nodo_customer_feedback, 'contact')
        self._followup(quote, version, 'lost', '客户取消本批采购。')
        lost = quote.nodo_feedback_event_ids.filtered(lambda event: event.kind == 'lost')
        self.assertEqual((lost.version_label, lost.note, lost.actor_id), ('V1', '客户取消本批采购。', self.sales))
        self.assertEqual((quote.state, quote.nodo_quote_stage, quote.nodo_customer_feedback), ('sent', 'sent', 'lost'))
        self.assertFalse(quote.nodo_next_followup_at or quote.nodo_can_record_acceptance or version.accepted_at)
        for action in (quote.action_nodo_accept, quote.with_user(self.approval).action_confirm,
                       quote.with_user(self.approval).action_nodo_return_selection):
            with self.assertRaisesRegex(UserError, '失标'):
                action()
        with self.assertRaises(UserError):
            quote.action_nodo_open_followup()

    def test_feedback_permissions_and_sent_version_fields(self):
        quote = self._quote()
        version = self._send_quote_version(quote)
        visible_version = version.with_user(self.sales)
        self.assertEqual(visible_version.read(['number', 'sent_at'])[0]['number'], 1)
        with self.assertRaises(AccessError):
            visible_version.read(['pricing_data'])
        with self.assertRaises(AccessError):
            version.with_user(self.another_seller).read(['name'])
        for user in (self.another_seller, self.costing, self.approval):
            with self.assertRaises(AccessError):
                quote.with_user(user).action_nodo_open_followup()
        with self.assertRaises(AccessError):
            quote.nodo_quote_event_ids[:1].write({'note': '替换历史记录'})
        other_quote = self._quote()
        other_version = self._send_quote_version(other_quote)
        with self.assertRaises(ValidationError):
            self._followup(quote, other_version, 'contact', '错误报价单的版本。')
        self.assertFalse(quote.nodo_feedback_event_ids)
