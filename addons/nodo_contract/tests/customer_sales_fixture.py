from base64 import b64encode
from datetime import datetime, timedelta
from io import BytesIO
from unittest.mock import patch

from odoo import Command, fields
from odoo.tests.common import new_test_user
from odoo.tools.pdf import PdfFileWriter

from ..models.workflow import workflow_change


class CustomerSalesFixture:
    """Issued revisions and signed orders created through the normal workflow."""

    def __init__(self, env, password=None):
        self.env = env
        self.company = env.company
        self.company.write({'currency_id': env.ref('base.CNY').id, 'tz': 'Asia/Shanghai'})
        self.year = fields.Date.context_today(env['res.company'].with_context(tz=self.company.tz)).year
        self.previous_year_end = datetime(self.year - 1, 12, 31, 15, 40)
        self.new_year_start = datetime(self.year - 1, 12, 31, 16, 20)
        self.sales = self._user('sales', '销售一组', password, login='customer-metrics@nodo.test')
        self.costing = self._user('costing', '成本核算组')
        self.approval = self._user('approval', '报价审批组')
        self.other = self._user('sales', '销售二组', login='customer-sales-other@nodo.test')
        self.customer, self.homonym = env['res.partner'].create([
            {'name': '澄屿成套设备有限公司', 'is_company': True, 'ref': 'CY-0212', 'city': '砚湾',
             'country_id': env.ref('base.cn').id, 'state_id': env.ref('base.state_cn_ZJ').id,
             'nodo_customer_alias': '澄屿机柜', 'user_id': self.sales.id,
             'nodo_customer_status': 'cooperating', 'nodo_key_customer': True, 'customer_rank': 1},
            {'name': '澄屿成套设备有限公司', 'is_company': True, 'ref': 'CY-0213', 'city': '杉汀',
             'country_id': env.ref('base.cn').id, 'state_id': env.ref('base.state_cn_JS').id,
             'nodo_customer_alias': '澄屿配电', 'user_id': self.other.id,
             'nodo_customer_status': 'following', 'customer_rank': 1},
        ])
        self.contact, contact = env['res.partner'].create([
            {'name': '商务部', 'parent_id': self.customer.id},
            {'name': '项目部', 'parent_id': self.homonym.id},
        ])
        self.customer.nodo_primary_contact_id = self.contact
        self.homonym.nodo_primary_contact_id = contact
        tax_group = env['account.tax.group'].create({'name': '柜体销售税', 'company_id': self.company.id})
        self.tax = env['account.tax'].create({
            'name': '柜体计价税额', 'type_tax_use': 'sale', 'amount_type': 'percent', 'amount': 25,
            'tax_group_id': tax_group.id, 'company_id': self.company.id, 'price_include_override': 'tax_excluded',
        })
        self.pricelist = env['product.pricelist'].create({
            'name': '人民币报价', 'currency_id': self.company.currency_id.id, 'company_id': self.company.id,
        })
        self.product = env['product.product'].create({'name': 'AE-202 双门柜', 'nodo_cabinet_series': 'JE'})

    def _user(self, role, name, password=None, login=None):
        values = {'password': password} if password else {}
        return new_test_user(
            self.env, login=login or f'customer-sales-{role}@nodo.test', name=name, lang='zh_CN', tz=self.company.tz,
            groups=f'nodo_base.group_role_{role}', context={'no_reset_password': True}, **values,
        )

    def make_quote(self, reference, customer=None, user=None):
        return self.env['sale.order'].with_user(user or self.sales).with_context(nodo_quote_entry=True).create({
            'partner_id': (customer or self.customer).id, 'pricelist_id': self.pricelist.id,
            'client_order_ref': reference, 'document_tax_mode': 'tax_included',
            'nodo_selection_ids': [Command.create({
                'product_id': self.product.id, 'product_uom_qty': 1, 'nodo_door': 'double_panel',
                'nodo_width': 1000, 'nodo_depth': 300, 'nodo_height': 801, 'tax_ids': [Command.set(self.tax.ids)],
            })],
        })

    def issue(self, quote, untaxed, when):
        with patch.object(fields.Datetime, 'now', return_value=when):
            quote.action_nodo_submit_costing()
            response = {quote.order_line.id: {
                'price_unit': untaxed, 'response': {'quote_line_id': 'customer-sales-fixture'},
                'item': {'quote_cost_display': {'values': {'材料成本': '600.00'}}},
            }}
            with patch.object(type(quote), '_nodo_calculate', return_value=response):
                quote.with_user(self.costing).action_nodo_calculate()
            quote.action_nodo_submit_approval()
            quote.with_user(self.approval).action_nodo_approve()
            quote.action_nodo_mark_sent()

    def accept(self, quote, when):
        with patch.object(fields.Datetime, 'now', return_value=when):
            quote.nodo_acceptance_note = '已核对客户确认的报价版本。'
            quote.action_nodo_accept()

    def signing_pdf(self, agreement):
        writer = PdfFileWriter()
        writer.add_blank_page(width=300, height=300)
        document = BytesIO()
        writer.write(document)
        return document.getvalue()

    def sign(self, quote, when):
        with patch.object(fields.Datetime, 'now', return_value=when):
            agreement = quote.nodo_agreement_id
            agreement.delivery_method = 'delivery'
            agreement.action_submit_review()
            agreement.with_user(self.approval).action_approve_review()
            quote.env['nodo.contract.agreement.sign'].create({
                'agreement_id': agreement.id, 'review_number': agreement.review_number,
                'signing_date': fields.Datetime.context_timestamp(quote, when).date(),
                'filename': '签订件.pdf', 'file': b64encode(self.signing_pdf(agreement)).decode(),
            }).action_sign()
        return agreement

    def confirm(self, quote, when):
        agreement = self.sign(quote, when)
        with patch.object(fields.Datetime, 'now', return_value=when):
            agreement.with_user(self.approval).action_confirm_order()

    def build(self):
        self.cross_year = self.make_quote('AE-202 跨年确认')
        self.issue(self.cross_year, 720, self.previous_year_end - timedelta(days=1))
        self.cross_year.with_user(self.approval).action_nodo_return_selection()
        self.issue(self.cross_year, 800, self.previous_year_end)
        self.accept(self.cross_year, self.new_year_start)
        self.confirm(self.cross_year, self.new_year_start)

        self.lost = self.make_quote('AE-202 失标归档')
        self.issue(self.lost, 800, self.previous_year_end)
        self.lost.env['nodo.contract.quote.followup'].create({
            'order_id': self.lost.id, 'version_id': self.lost.sudo().nodo_active_version_id.id,
            'kind': 'lost', 'note': '客户选用其他供应方案。',
        }).action_record()
        self.pending = self.make_quote('AE-202 客户确认待签', self.contact)
        self.issue(self.pending, 800, self.previous_year_end)
        self.accept(self.pending, self.new_year_start)

        self.older = self.make_quote('杉汀上年确认', self.homonym)
        self.issue(self.older, 2000, self.previous_year_end)
        self.accept(self.older, self.previous_year_end)
        self.confirm(self.older, self.previous_year_end)
        self.recent = self.make_quote('杉汀当年确认', self.homonym)
        self.issue(self.recent, 400, self.previous_year_end)
        recent_time = self.new_year_start + timedelta(minutes=15)
        self.accept(self.recent, recent_time)
        self.confirm(self.recent, recent_time)


def cancel_fixture_order(order):
    with workflow_change():
        order.sudo()._action_cancel()
