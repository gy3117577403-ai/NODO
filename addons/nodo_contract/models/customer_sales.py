from collections import defaultdict
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain

from .customer import CUSTOMER_SUBJECT


SALES_DATA = 'nodo_customer_sales_data'
SALES_SORT_FIELDS = frozenset({
    'nodo_customer_turnover', 'nodo_customer_year_turnover', 'nodo_customer_order_count',
    'nodo_customer_signing_rate', 'nodo_customer_last_deal',
})
SALES_FIELDS = SALES_SORT_FIELDS | {'nodo_customer_quote_count', SALES_DATA}


class ResPartner(models.Model):
    _inherit = 'res.partner'

    nodo_customer_turnover = fields.Float(string='累计成交', compute='_compute_nodo_customer_sales')
    nodo_customer_year_turnover = fields.Float(string='本年成交', compute='_compute_nodo_customer_sales')
    nodo_customer_order_count = fields.Integer(string='订单／报价', compute='_compute_nodo_customer_sales')
    nodo_customer_quote_count = fields.Integer(string='已发报价数', compute='_compute_nodo_customer_sales')
    nodo_customer_signing_rate = fields.Float(string='签约率', compute='_compute_nodo_customer_sales',
                                              help='已签约的原报价份数 ÷ 已发报价份数。')
    nodo_customer_last_deal = fields.Date(string='最近成交', compute='_compute_nodo_customer_sales')
    nodo_customer_sales_data = fields.Json(compute='_compute_nodo_customer_sales')

    def _nodo_customer_sales_rows(self, *, include_amount=True):
        company = self.env.company
        documents = self.env['sale.order']
        by_customer = defaultdict(list)
        if not self or not documents.has_access('read'):
            return by_customer

        documents = documents.search_fetch(
            Domain('company_id', '=', company.id)
            & Domain('partner_id.commercial_partner_id', 'in', self.ids)
            & (Domain('state', '=', 'sale') | Domain('nodo_followup_version', '!=', False)),
            ['name', 'client_order_ref', 'partner_id', 'state', 'date_order', 'currency_id', 'amount_total',
             'nodo_followup_version', 'nodo_customer_feedback', 'nodo_quote_stage', 'nodo_agreement_id'],
        )
        confirmed = documents.filtered(lambda order: order.state == 'sale')
        agreements = self.env['nodo.contract.agreement']
        current_agreement_ids = documents.nodo_agreement_id.ids
        agreements_by_id = {}
        confirmed_dates = {}
        if (confirmed or current_agreement_ids) and agreements.has_access('read'):
            confirmation_domain = (Domain('order_id', 'in', confirmed.ids) & Domain('state', '=', 'confirmed')
                                   & Domain('confirmed_at', '!=', False))
            visible_agreements = agreements.search_fetch(
                Domain('company_id', '=', company.id)
                & (Domain('id', 'in', current_agreement_ids) | confirmation_domain),
                ['order_id', 'name', 'state', 'confirmed_at', 'signing_date', 'signed_at', 'signed_digest'],
                order='confirmed_at, id',
            )
            agreements_by_id = {record.id: record for record in visible_agreements}
            confirmed_dates = {record.order_id.id: record.confirmed_at for record in visible_agreements
                               if record.state == 'confirmed' and record.confirmed_at}

        feedback_labels = dict(documents._fields['nodo_customer_feedback']._description_selection(self.env))
        local = self.with_context(tz=company.tz or 'UTC')
        currency = self.env.ref('base.CNY')
        for document in documents:
            owner = document.partner_id.commercial_partner_id
            issued_version = document.nodo_followup_version or ''
            feedback = document.nodo_customer_feedback
            agreement_id = document.nodo_agreement_id.id
            agreement = agreements_by_id.get(agreement_id)
            if agreement and agreement.order_id != document:
                agreement = None
            signed = bool(issued_version and agreement and agreement.state in ('signed', 'confirmed')
                          and agreement.signing_date and agreement.signed_at and agreement.signed_digest)
            pending_signing = bool(issued_version and agreement and agreement.state in ('checking', 'review', 'to_sign')
                                   and document.state != 'cancel' and document.nodo_quote_stage == 'accepted' and feedback == 'accepted')
            signing_unavailable = bool(issued_version and agreement_id and not agreement)
            confirmed_at = confirmed_dates.get(document.id, document.date_order) if document.state == 'sale' else False
            day = fields.Datetime.context_timestamp(local, confirmed_at).date() if confirmed_at else False
            amount = self._nodo_customer_deal_amount(document, company, currency, day) if day and include_amount else None
            if document.state == 'cancel':
                label = '已撤销'
            elif feedback == 'accepted':
                label = '客户已确认' if document.nodo_quote_stage in ('accepted', 'sale') else '待重新确认'
            else:
                label = feedback_labels.get(feedback, '待回复')
            signing_label = label
            if signed:
                signing_label = '已签约'
            elif signing_unavailable:
                signing_label = '合同状态待核对'
            elif agreement and agreement.state == 'archived':
                signing_label = '合同已归档'
            elif label == '客户已确认':
                signing_label = '客户已确认 · 待签约'
            by_customer[owner.id].append({
                'id': document.id, 'number': document.name, 'reference': document.client_order_ref or '',
                'customer': owner.name, 'customer_ref': owner.ref or '',
                'version': issued_version, 'feedback': label,
                'signed': signed, 'signing_label': signing_label, 'signing_unavailable': signing_unavailable,
                'pending_signing': pending_signing,
                'agreement_number': agreement.name if signed else '',
                'signing_date': fields.Date.to_string(agreement.signing_date) if signed else '',
                'confirmed_at': fields.Datetime.to_string(confirmed_at) if confirmed_at else '',
                'date': fields.Date.to_string(day) if day else '', 'amount': amount,
                'original_amount': document.amount_total if day else None,
                'original_currency': document.currency_id.name,
            })
        return by_customer

    @api.model
    def _nodo_customer_deal_amount(self, order, company, currency, day):
        return self._nodo_sales_amount_in_currency(order.amount_total, order.currency_id, company, currency, day)

    @api.model
    def _nodo_sales_amount_in_currency(self, amount, source, company, currency, day):
        if source == currency:
            return currency.round(amount)
        # The standard lookup uses an exclusive date and may fall back to
        # a future rate. Include the confirmation day and require a known rate.
        rates = self.env['res.currency']._get_rates(company, day + timedelta(days=1))
        source_rate, source_date = rates[source.id]
        target_rate, target_date = rates[currency.id]
        base_currency = company.root_id.currency_id
        if source == base_currency:
            source_rate, source_date = 1.0, day
        if currency == base_currency:
            target_rate, target_date = 1.0, day
        if not source_date or source_date > day or not target_date or target_date > day:
            return None
        return currency.round(amount * target_rate / source_rate)

    @api.model
    def _nodo_customer_sales_values(self, rows):
        company = self.env.company
        currency = self.env.ref('base.CNY')
        year = str(fields.Date.context_today(self.with_context(tz=company.tz or 'UTC')).year)
        deals = [row for row in rows if row['confirmed_at']]
        year_deals = [row for row in deals if row['date'].startswith(year + '-')]
        issued = sum(bool(row['version']) for row in rows)
        signed = sum(row['signed'] for row in rows)
        signing_unavailable = sum(row['signing_unavailable'] for row in rows)
        latest = max(deals, key=lambda row: (row['confirmed_at'], row['id']), default={})
        return {
            'nodo_customer_turnover': currency.round(sum(row['amount'] for row in deals if row['amount'] is not None)),
            'nodo_customer_year_turnover': currency.round(sum(row['amount'] for row in year_deals if row['amount'] is not None)),
            'nodo_customer_order_count': len(deals),
            'nodo_customer_quote_count': issued,
            'nodo_customer_signing_rate': 100 * signed / issued if issued and not signing_unavailable else 0,
            'nodo_customer_last_deal': latest.get('date', False),
            SALES_DATA: {
                'available': self.env['sale.order'].has_access('read'),
                'company': company.name, 'currency': currency.name, 'year': year,
                'signed': signed, 'issued': issued, 'signing_unavailable': signing_unavailable,
                'pending_rates': sum(row['amount'] is None for row in deals),
                'year_pending_rates': sum(row['amount'] is None for row in year_deals),
                'last_order_id': latest.get('id', False), 'last_order_number': latest.get('number', ''),
            },
        }

    @api.depends_context('uid', 'company')
    def _compute_nodo_customer_sales(self):
        rows = self._nodo_customer_sales_rows()
        for customer in self:
            for field, value in self._nodo_customer_sales_values(rows[customer.id]).items():
                customer[field] = value

    @api.model
    @api.readonly
    def web_search_read(self, domain, specification, offset=0, limit=None, order=None, count_limit=None):
        scope = self.env.context.get('nodo_customer_filter_scope')
        if SALES_DATA not in specification:
            result = super().web_search_read(domain, specification, offset, limit, order, count_limit)
            if scope:
                customers = self.search(CUSTOMER_SUBJECT & Domain(domain), order='id')
                result['nodo_customer_totals'] = {'filters': customers._nodo_customer_filter_counts(scope)}
            return result

        first_order = (order or '').split(',')[0].split()
        sort_field = first_order[0] if first_order else ''
        metric_sort = sort_field in SALES_SORT_FIELDS
        customers = self.search(CUSTOMER_SUBJECT & Domain(domain), order='name asc, id asc' if metric_sort else order)
        rows = customers._nodo_customer_sales_rows()
        values = {customer.id: self._nodo_customer_sales_values(rows[customer.id]) for customer in customers}
        if metric_sort:
            available = customers
            if sort_field == 'nodo_customer_signing_rate':
                available = customers.filtered(lambda customer: values[customer.id][SALES_DATA]['issued']
                                               and not values[customer.id][SALES_DATA]['signing_unavailable'])
            elif sort_field == 'nodo_customer_last_deal':
                available = customers.filtered(lambda customer: values[customer.id][sort_field])
            descending = len(first_order) > 1 and first_order[1].lower() == 'desc'
            customers = available.sorted(lambda customer: values[customer.id][sort_field], reverse=descending) + (customers - available)

        page = customers[offset:offset + limit] if limit else customers[offset:]
        records = page.web_read({name: spec for name, spec in specification.items() if name not in SALES_FIELDS})
        for record in records:
            record.update({name: value for name, value in values[record['id']].items() if name in specification})
        totals = self._nodo_customer_sales_values([row for bucket in rows.values() for row in bucket])
        if scope:
            totals['filters'] = customers._nodo_customer_filter_counts(scope)
        return {
            'length': len(customers), 'records': records,
            'nodo_customer_totals': totals,
        }

    @api.readonly
    def get_nodo_customer_sales_detail(self, metric, domain=None):
        if metric not in ('total', 'year', 'activity', 'signing'):
            raise UserError('请选择可查看的成交指标。')
        if domain is None:
            self.ensure_one()
            self.check_access('read')
            customers = self.filtered_domain(CUSTOMER_SUBJECT)
            label = ' · '.join(filter(None, (self.name, self.ref, self.city)))
        else:
            if self or metric not in ('total', 'year'):
                raise UserError('请选择筛选结果的成交金额。')
            customers = self.search(CUSTOMER_SUBJECT & Domain(domain))
            label = '筛选结果'

        rows = [row for bucket in customers._nodo_customer_sales_rows().values() for row in bucket]
        values = self._nodo_customer_sales_values(rows)
        year = values[SALES_DATA]['year']
        orders = sorted((row for row in rows if row['confirmed_at']),
                        key=lambda row: (row['confirmed_at'], row['id']), reverse=True)
        if metric == 'year':
            orders = [row for row in orders if row['date'].startswith(year + '-')]
        quotes = sorted((row for row in rows if row['version']),
                        key=lambda row: row['id'], reverse=True)
        return {
            'label': label, 'multiple': domain is not None, 'values': values,
            'orders': orders if metric != 'signing' else [], 'quotes': quotes if metric in ('activity', 'signing') else [],
        }
