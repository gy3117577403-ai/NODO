from datetime import datetime, time, timedelta

from pytz import timezone, utc

from odoo import fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain

from .customer import CUSTOMER_SUBJECT
from .quote_followup import FEEDBACK_EVENTS
from .workflow import SALES, has_role


PAGE_SIZE = 20
AGREEMENT_FIELDS = ['order_id', 'version_id', 'name', 'source_reference', 'state', 'signing_date',
                    'signed_filename', 'signed_digest', 'confirmed_at']
ORDER_FIELDS = ['name', 'state', 'date_order', 'client_order_ref', 'currency_id', 'amount_total',
                'nodo_contract', 'nodo_quote_stage', 'nodo_followup_version', 'nodo_customer_feedback',
                'nodo_agreement_id']
ORDER_CONFIRMED = Domain('state', '=', 'sale')
ORDER_CANCELLED = Domain('state', '=', 'cancel')
QUOTE = Domain('nodo_contract', '=', True) | Domain('state', 'in', ('draft', 'sent'))
LOST = Domain('nodo_customer_feedback', '=', 'lost') & ~ORDER_CANCELLED
FOLLOWUP = (
    Domain('nodo_contract', '=', True) & Domain('nodo_followup_version', '!=', False)
    & Domain('nodo_quote_stage', 'not in', ('accepted', 'sale')) & ~ORDER_CANCELLED & ~LOST
)
STATES = {'': Domain.TRUE, 'open': ~ORDER_CONFIRMED & ~ORDER_CANCELLED & ~LOST,
          'confirmed': ORDER_CONFIRMED, 'cancelled': ORDER_CANCELLED, 'lost': LOST}


class ResPartner(models.Model):
    _inherit = 'res.partner'

    def _nodo_archive_domain(self):
        self.ensure_one()
        self.check_access('read')
        if not self.filtered_domain(CUSTOMER_SUBJECT):
            raise UserError('请选择客户主体档案。')
        return (Domain('partner_id.commercial_partner_id', '=', self.id)
                & Domain('company_id', '=', self.env.company.id))

    def _nodo_archive_orders(self, domain, filters):
        kind = filters.get('kind', '')
        status = filters.get('status', '')
        if kind not in ('', 'quote', 'contract', 'order', 'followup') or status not in STATES:
            raise UserError('请选择有效的往来类型和状态。')
        if kind == 'quote':
            domain &= QUOTE
        if kind in ('contract', 'order'):
            agreements = self.env['nodo.contract.agreement']
            agreement_domain = Domain('order_id', 'any', domain)
            if kind == 'order':
                agreement_domain &= Domain('confirmed_at', '!=', False)
            matches = agreements.search_fetch(agreement_domain, ['order_id']).order_id.ids if agreements.has_access('read') else []
            contract_orders = Domain('id', 'in', matches)
            domain &= contract_orders if kind == 'contract' else ORDER_CONFIRMED | (ORDER_CANCELLED & contract_orders)
        if kind == 'followup':
            domain &= FOLLOWUP if has_role(self.env, SALES) else Domain.FALSE
        domain &= STATES[status]
        if keyword := filters.get('keyword', '').strip()[:80]:
            domain &= (Domain('name', 'ilike', keyword) | Domain('client_order_ref', 'ilike', keyword)
                       | Domain('order_line', 'any', Domain('product_id.display_name', 'ilike', keyword)))
        start = fields.Date.to_date(filters.get('start') or False)
        end = fields.Date.to_date(filters.get('end') or False)
        if start and end and start > end:
            raise UserError('结束日期须晚于或等于开始日期。')
        local = timezone(self.env.company.tz or 'UTC')
        if start:
            domain &= Domain('date_order', '>=', local.localize(datetime.combine(start, time.min)).astimezone(utc).replace(tzinfo=None))
        if end:
            exclusive_end = local.localize(datetime.combine(end + timedelta(days=1), time.min)).astimezone(utc).replace(tzinfo=None)
            domain &= Domain('date_order', '<', exclusive_end)
        return domain

    def _nodo_archive_agreements(self, orders):
        agreements = self.env['nodo.contract.agreement']
        if orders and agreements.has_access('read'):
            return agreements.search_fetch([('order_id', 'in', orders.ids)], AGREEMENT_FIELDS)
        return agreements.browse()

    def _nodo_archive_row(self, order, agreements):
        agreement = agreements.filtered(lambda item: item.id == order.nodo_agreement_id.id)
        kind = 'quote'
        if order.state == 'sale' or (order.state == 'cancel' and any(agreements.mapped('confirmed_at'))):
            kind = 'order'
        elif agreement:
            kind = 'contract'
        if order.state == 'sale':
            status, tone = '已确认', 'positive'
        elif order.state == 'cancel':
            status, tone = '已撤销', 'neutral'
        elif order.nodo_customer_feedback == 'lost':
            status, tone = '失标', 'neutral'
        elif agreement:
            status = dict(agreement._fields['state']._description_selection(self.env))[agreement.state]
            tone = self._nodo_archive_agreement_tone(agreement)
        elif order.nodo_contract:
            status = dict(order._fields['nodo_quote_stage']._description_selection(self.env)).get(order.nodo_quote_stage, '报价')
            if order.nodo_quote_stage == 'accepted':
                status = '客户已确认'
            tone = 'positive' if order.nodo_quote_stage in ('accepted', 'approved') else 'pending'
        else:
            status, tone = ('已发出', 'pending') if order.state == 'sent' else ('草稿', 'neutral')
        local = self.with_context(tz=self.env.company.tz or 'UTC')
        day = fields.Datetime.context_timestamp(local, order.date_order).date() if order.date_order else False
        return {
            'id': order.id, 'number': order.name, 'reference': order.client_order_ref or '',
            'version': order.nodo_followup_version or '', 'agreement': (agreement or agreements[:1]).name or '',
            'kind': kind, 'status': status, 'tone': tone, 'confirmed': order.state == 'sale',
            'date': fields.Date.to_string(day),
            'amount': order.amount_total, 'currency': order.currency_id.name,
        }

    def _nodo_archive_agreement_tone(self, agreement):
        if agreement.state in ('signed', 'confirmed'):
            return 'positive'
        return 'neutral' if agreement.state == 'archived' else 'pending'

    def _nodo_archive_followup(self, domain):
        orders = self.env['sale.order']
        next_order = orders.search(domain & ~ORDER_CANCELLED & Domain('nodo_next_followup_at', '!=', False),
                                   order='nodo_next_followup_at asc, id asc', limit=1)
        events = self.env['nodo.contract.quote.event']
        event = events.browse()
        if events.has_access('read'):
            event = events.search(Domain('order_id', 'any', domain) & Domain('kind', 'in', FEEDBACK_EVENTS), limit=1)
        return {
            'next_at': fields.Datetime.to_string(next_order.nodo_next_followup_at),
            'order': next_order.name or '', 'order_id': next_order.id,
            'owner': next_order.user_id.name or '',
            'latest': {'note': event.note or '', 'version': event.version_label or '',
                       'date': fields.Datetime.to_string(event.occurred_at)} if event else False,
            'can_followup': has_role(self.env, SALES) and bool(orders.search(domain & FOLLOWUP, limit=1)),
        }

    def get_nodo_customer_archive(self, filters=None, offset=0):
        domain = self._nodo_archive_domain()
        orders = self.env['sale.order']
        in_overview = filters is None
        result = {'available': orders.has_access('read'), 'rows': [], 'count': 0, 'page_size': PAGE_SIZE}
        if in_overview:
            addresses = {}
            for kind in ('invoice', 'delivery'):
                candidates = self._nodo_detail_candidates(kind)
                address = self._nodo_default_detail(kind, candidates)
                if address:
                    addresses[kind] = ' · '.join(filter(None, (
                        address.name, address._display_address(without_name=True, separator=' '),
                    )))
                elif candidates:
                    addresses[kind] = '按报价选择'
                elif self.street or self.street2:
                    addresses[kind] = f'主体地址 · {self._display_address(without_name=True, separator=" ")}'
                else:
                    addresses[kind] = '待补充'
            result['addresses'] = addresses
        if not result['available']:
            return result
        if not in_overview:
            domain = self._nodo_archive_orders(domain, filters)
        records = orders.search_fetch(domain, ORDER_FIELDS, order='date_order desc, id desc',
                                      limit=4 if in_overview else PAGE_SIZE, offset=max(0, offset))
        by_order = self._nodo_archive_agreements(records).grouped('order_id')
        agreement = self.env['nodo.contract.agreement']
        result['rows'] = [self._nodo_archive_row(order, by_order.get(order, agreement)) for order in records]
        result['count'] = orders.search_count(domain)
        if in_overview:
            result['followup'] = self._nodo_archive_followup(domain)
        return result

    def _nodo_archive_order(self, order_id):
        domain = self._nodo_archive_domain()
        order = self.env['sale.order'].search_fetch(domain & Domain('id', '=', order_id), ORDER_FIELDS, limit=1)
        if not order:
            raise UserError('此客户档案找不到这笔可查看的业务单据。')
        return order

    def _nodo_archive_versions(self, order, version_ids=None):
        versions = self.env['nodo.contract.quote.version']
        if not versions.has_access('read'):
            return versions.browse()
        domain = [('order_id', '=', order.id), ('company_id', '=', order.company_id.id),
                  ('sent_at', '!=', False), ('approved_at', '!=', False)]
        if version_ids is not None:
            domain.append(('id', 'in', version_ids))
        return versions.search_fetch(domain, ['number', 'name', 'sent_at', 'accepted_at'])

    def get_nodo_customer_archive_document(self, order_id):
        order = self._nodo_archive_order(order_id)
        agreements = self._nodo_archive_agreements(order)
        labels = dict(agreements._fields['state']._description_selection(self.env))
        return {
            **self._nodo_archive_row(order, agreements),
            'versions': [version._nodo_archive_summary() for version in self._nodo_archive_versions(order)],
            'agreements': [{
                'id': agreement.id, 'number': agreement.name, 'reference': agreement.source_reference,
                'status': labels[agreement.state], 'tone': self._nodo_archive_agreement_tone(agreement),
                'signing_date': fields.Date.to_string(agreement.signing_date),
                'converted': order.state == 'sale' and agreement.id == order.nodo_agreement_id.id and agreement.state == 'confirmed',
                'filename': agreement.signed_filename if agreement.signed_digest and agreement.signing_date else '',
            } for agreement in agreements],
            'can_followup': order.nodo_can_record_followup and order.has_access('write'),
        }

    def get_nodo_customer_archive_source(self, order_id, agreement_id=None):
        order = self._nodo_archive_order(order_id)
        agreements = self._nodo_archive_agreements(order)
        if agreement_id:
            agreement = agreements.filtered(lambda item: item.id == agreement_id)
            if not agreement:
                raise UserError('此客户档案找不到这份可查看的合同。')
            return {
                'buyer': agreement.buyer_name, 'seller': agreement.seller_name,
                'amount': agreement.amount, 'currency': agreement.currency_id.name,
                'tax_label': '含税合同金额' if agreement.tax_mode == 'included' else '未税合同金额',
                'payment_terms': agreement.payment_terms or '', 'customer_reference': agreement.customer_reference or '',
                'terms': agreement.terms_note or '',
                'lines': [{
                    'name': line['name'], 'specification': line.get('specification') or '',
                    'quantity': line['quantity'], 'unit': line['unit'], 'amount': line['total'],
                } for line in (agreement.document or {}).get('lines', [])],
            }
        return {
            **self._nodo_archive_row(order, agreements),
            'buyer': order.partner_id.name, 'seller': order.company_id.name,
            'contact': order.nodo_quote_contact_id.name or '',
            'invoice': order.partner_invoice_id._display_address(without_name=True, separator=' ') if order.partner_invoice_id else '',
            'delivery': order.partner_shipping_id._display_address(without_name=True, separator=' ') if order.partner_shipping_id else '',
            'payment_terms': order.payment_term_id.name or '', 'customer_reference': order.client_order_ref or '',
            'tax_label': '含税订单金额' if order.state == 'sale' else '含税报价金额',
            'lines': [{
                'name': line.nodo_customer_name or line.name or line.product_id.name,
                'specification': line.nodo_specification or '', 'quantity': line.product_uom_qty,
                'unit': line.product_uom_id.name, 'amount': line.price_total,
            } for line in order.order_line if not line.display_type],
        }
