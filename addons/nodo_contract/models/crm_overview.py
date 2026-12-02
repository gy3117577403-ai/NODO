import re
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from dateutil.relativedelta import relativedelta
from pytz import timezone, utc

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain

from .customer import CUSTOMER_SUBJECT
from .crm_insights import customer_insights, management_summary
from .crm_reports import SalesReports, month_key
from .crm_cash_example import cash_report
from .quote_followup import FEEDBACK_EVENTS
from .workflow import APPROVAL, COSTING, SALES, has_role


STAGES = {
    'agreement_created': '待校对',
    'agreement_checked': '待评审',
    'agreement_reviewed': '待签订',
    'agreement_returned': '待校对',
    'agreement_signed': '已签订',
    'agreement_archived': '已归档',
    'order_confirmed': '已转单',
}


class ResPartner(models.Model):
    _inherit = 'res.partner'

    nodo_business_focus = fields.Char(string='主营业务')
    nodo_purchasing_mode = fields.Selection([
        ('project', '项目采购'), ('framework', '框架采购'), ('mixed', '项目与框架并用'), ('other', '其他'),
    ], string='采购模式')

    def _nodo_crm_access(self):
        if not has_role(self.env, SALES, COSTING, APPROVAL, 'sales_team.group_sale_salesman') or not self.env[
            'sale.order'
        ].has_access('read'):
            raise AccessError('当前岗位没有销售报表读取权限。')

    def _nodo_crm_customers_domain(self):
        return CUSTOMER_SUBJECT & Domain('company_id', 'in', [False, self.env.company.id])

    def _nodo_crm_find_customer(self, customer_id):
        if type(customer_id) is not int:
            raise UserError('请选择客户主体档案。')
        customer = self.with_context(active_test=False).search(
            self._nodo_crm_customers_domain() & Domain('id', '=', customer_id), limit=1
        )
        if not customer:
            raise AccessError('当前公司找不到可查看的客户档案。')
        return customer

    def _nodo_crm_today(self):
        return fields.Date.context_today(self.with_context(tz=self.env.company.tz or 'UTC'))

    @api.model
    @api.readonly
    def get_nodo_crm_customers(self, keyword=''):
        self._nodo_crm_access()
        domain = self._nodo_crm_customers_domain()
        term = str(keyword or '').strip()[:80]
        if term:
            domain &= (
                Domain('name', 'ilike', term)
                | Domain('ref', 'ilike', term)
                | Domain('nodo_customer_alias', 'ilike', term)
            )
        customers = self.search_fetch(domain, ['name', 'ref'], order='name, ref, id', limit=40)
        return [{'id': c.id, 'name': c.name, 'ref': c.ref or ''} for c in customers]

    @api.model
    @api.readonly
    def get_nodo_crm_overview(self, mode='sign', period=None, customer_id=False, demo=False, owner_id=False):
        self._nodo_crm_access()
        if mode not in ('cash', 'sign', 'quote', 'order', 'summary') or type(demo) is not bool or (demo and mode != 'cash'):
            raise UserError('请选择有效的业务视图。')
        if mode == 'summary' and not has_role(self.env, APPROVAL, 'sales_team.group_sale_manager'):
            raise AccessError('当前岗位没有经营汇总读取权限。')
        if owner_id is not False and (mode != 'summary' or type(owner_id) is not int or owner_id < -1):
            raise UserError('请选择有效的销售负责人。')
        today = self._nodo_crm_today()
        period = period or month_key(today)
        if period != 'all' and (
            not isinstance(period, str) or not re.fullmatch(r'(?:19|20)\d{2}-(?:0[1-9]|1[0-2])', period)
        ):
            raise UserError('请选择有效的统计月份。')
        if period != 'all' and period > month_key(today):
            raise UserError('请选择已经开始的统计月份。')
        customer = self._nodo_crm_find_customer(customer_id) if customer_id and not demo else self.browse()
        end = (
            min(today, date.fromisoformat(period + '-01') + relativedelta(months=1, days=-1))
            if period != 'all'
            else today
        )
        if mode == 'cash':
            result = cash_report(demo, period)
        elif mode == 'summary':
            data = self._nodo_crm_read_sources(mode, period, end, customer)
            start = None if period == 'all' else date.fromisoformat(period + '-01')
            result = dict(management_summary(data, start, end, today, owner_id), mode=mode, period=period, demo=False)
        else:
            data = self._nodo_crm_read_sources(mode, period, end, customer)
            result = SalesReports(data, period, end, today, mode).report()
        return dict(
            result,
            current_month=month_key(today),
            today=str(today),
            company=self.env.company.id,
            timezone=self.env.company.tz or 'UTC',
            customer={'id': customer.id, 'name': customer.name, 'ref': customer.ref or ''} if customer else False,
        )

    @api.readonly
    def get_nodo_customer_insights(self, year=0, compact=False):
        self.ensure_one()
        self._nodo_crm_access()
        customer = self._nodo_crm_find_customer(self.id)
        today = self._nodo_crm_today()
        if type(compact) is not bool or type(year) is not int or (year and not 1900 <= year <= today.year):
            raise UserError('请选择有效的统计年度。')
        start = date(year, 1, 1) if year else today.replace(day=1) - relativedelta(months=11)
        last_month = date(year, 12, 1) if year else today.replace(day=1)
        end = min(today, last_month + relativedelta(months=1, days=-1))
        data = self._nodo_crm_read_sources('insights', month_key(end), end, customer,
                                           start_date=start if compact else start - relativedelta(years=1))
        return dict(
            customer_insights(data, start, end, today, last_month, compact),
            start=str(start), end=str(end), today=str(today), timezone=self.env.company.tz or 'UTC',
            years=list(range(today.year, max(1899, min(today.year - 5, (year or today.year) - 1)), -1)),
        )

    @api.readonly
    def get_nodo_customer_quote_reference(self, company_id):
        self.ensure_one()
        if type(company_id) is not int or company_id not in self.env.companies.ids:
            raise AccessError('当前账号无权查看该公司报价参考。')
        customer = self.with_company(company_id)
        customer._nodo_crm_access()
        customer = customer._nodo_crm_find_customer(customer.id)
        order = customer.env['sale.order'].search(
            [('company_id', '=', company_id), ('partner_id.commercial_partner_id', '=', customer.id), ('state', '=', 'sale')],
            order='date_order desc, id desc', limit=1,
        )
        result = {'payment_terms': customer.property_payment_term_id.name or '', 'order': None}
        if not order:
            return result
        agreements = customer.env['nodo.contract.agreement']
        agreement = agreements.search([('id', '=', order.nodo_agreement_id.id)], limit=1) if agreements.has_access('read') else agreements.browse()
        lines = customer.env['sale.order.line']
        cabinet_lines = lines.search(
            [('order_id', '=', order.id), ('display_type', '=', False), ('product_id.nodo_cabinet_series', '!=', False)],
            order='sequence, id', limit=3,
        ) if lines.has_access('read') else lines.browse()
        confirmed = agreement.confirmed_at or order.date_order
        result['order'] = {
            'id': order.id, 'number': order.name, 'customer_id': customer.id, 'customer': customer.name,
            'ref': customer.ref or '', 'version': order.nodo_followup_version or '',
            'date': fields.Datetime.context_timestamp(order.with_context(tz=customer.env.company.tz or 'UTC'), confirmed).date().isoformat() if confirmed else '',
            'amount': order.amount_total, 'currency': order.currency_id.name,
            'agreement': agreement.name or '', 'lines': [
                {'name': line.nodo_customer_name or line.product_id.name, 'spec': line.nodo_specification or ''}
                for line in cabinet_lines
            ],
        }
        return result

    def _nodo_crm_read_sources(self, mode, period, end, customer, start_date=None, *, owner_id=None):
        company = self.env.company
        tz = timezone(company.tz or 'UTC')

        def local(value):
            return utc.localize(value).astimezone(tz).date().isoformat() if value else ''

        orders = self.env['sale.order']
        versions = self.env['nodo.contract.quote.version']
        contracts = self.env['nodo.contract.agreement']
        events = self.env['nodo.contract.quote.event']
        can_versions = versions.has_access('read')
        can_contracts = contracts.has_access('read')
        can_events = events.has_access('read')
        insights = mode in ('insights', 'summary')
        workbench = mode == 'workbench'
        read_quotes = mode in ('quote', 'sign') or insights or (workbench and can_versions)
        read_signing = mode == 'sign' or insights
        if (read_quotes and not can_versions) or (read_signing and not can_contracts):
            raise AccessError('当前岗位缺少本视图所需的报价版本或合同读取权限。')
        partners = Domain('partner_id.commercial_partner_id', 'any', self._nodo_crm_customers_domain())
        if customer:
            partners &= Domain('partner_id.commercial_partner_id', '=', customer.id)
        domain = Domain('company_id', '=', company.id) & partners
        if owner_id is not None:
            domain &= Domain('user_id', '=', owner_id)
        domain &= (
            Domain('state', 'in', ('sale', 'cancel'))
            | Domain('nodo_followup_version', '!=', False)
            | Domain('nodo_agreement_id', '!=', False)
        )
        if period != 'all':
            first = start_date or date.fromisoformat(period + '-01') - relativedelta(years=1, months=5)

            def boundary(d):
                return tz.localize(datetime.combine(d, time.min)).astimezone(utc).replace(tzinfo=None)

            start, stop = boundary(first), boundary(end + timedelta(days=1))

            def within(field):
                return Domain(field, '>=', start) & Domain(field, '<', stop)

            def matching_orders(model, criteria):
                criteria &= Domain('company_id', '=', company.id)
                if customer:
                    criteria &= Domain('order_id.partner_id.commercial_partner_id', '=', customer.id)
                if owner_id is not None:
                    criteria &= Domain('order_id.user_id', '=', owner_id)
                groups = model._read_group(criteria, ['order_id'])
                return Domain('id', 'in', [order.id for (order,) in groups])

            relevant = within('date_order')
            if can_versions and read_quotes:
                relevant |= matching_orders(versions, within('sent_at'))
            if can_contracts:
                agreement_range = (
                    within('confirmed_at')
                    | within('accepted_at')
                    | (Domain('signing_date', '>=', first) & Domain('signing_date', '<=', end))
                )
                if read_signing:
                    agreement_range |= Domain('accepted_at', '<', stop) & (
                        Domain('signed_at', '=', False) | Domain('signed_at', '>=', start)
                    )
                relevant |= matching_orders(contracts, agreement_range)
            if can_events and read_signing:
                relevant |= matching_orders(events, within('occurred_at') & Domain(
                    'kind', 'in', [*STAGES, *FEEDBACK_EVENTS] if insights else list(STAGES),
                ))
            domain &= relevant
        items = orders.search_fetch(
            domain,
            [
                'name',
                'client_order_ref',
                'partner_id',
                'state',
                'date_order',
                'currency_id',
                'amount_total',
                'nodo_agreement_id',
            ] + (['user_id', 'nodo_next_followup_at', 'nodo_followup_version'] if insights else []),
            order='id',
        )
        scoped = [('company_id', '=', company.id), ('order_id', 'in', items.ids)]
        docs = {}
        for o in items:
            owner = o.partner_id.commercial_partner_id
            docs[o.id] = {
                'id': o.id,
                'number': o.name,
                'reference': o.client_order_ref or '',
                'customer_id': owner.id,
                'customer': owner.name,
                'ref': owner.ref or '',
            }
            if insights:
                docs[o.id].update(
                    owner_id=o.user_id.id or 0, owner=o.user_id.name or '未分配', state=o.state,
                    next_followup=local(o.nodo_next_followup_at),
                )

        target = self.env.ref('base.CNY')

        def converted(amount, currency, day):
            if amount is None or not currency or not day:
                return None
            return self._nodo_sales_amount_in_currency(amount, currency, company, target, fields.Date.to_date(day))

        quotes = defaultdict(list)
        if can_versions and read_quotes:
            issued = versions.search_fetch(
                scoped + [('sent_at', '!=', False), ('approved_at', '!=', False)],
                ['number', 'sent_at', 'accepted_at', 'order_id'],
                order='order_id, sent_at, id',
            )
            snapshots = {v.id: v.sudo().customer_document or {} for v in issued} if not (insights or workbench) else {}
            codes = {snap['currency'] for snap in snapshots.values() if snap.get('currency')}
            currencies = {
                c.name: c
                for c in self.env['res.currency'].with_context(active_test=False).search([('name', 'in', list(codes))])
            }
            for v in issued:
                day = local(v.sent_at)
                # The record has passed sale-order and issued-version rules. Only public document totals leave this method.
                snap = snapshots.get(v.id, {})
                is_gross = snap.get('tax_included') is True
                amount = converted(snap.get('total'), currencies.get(snap.get('currency')), day) if is_gross else None
                quotes[v.order_id.id].append(
                    {
                        'id': v.id,
                        'label': 'V%d' % v.number,
                        'day': day,
                        'accepted': local(v.accepted_at),
                        'amount': amount,
                    }
                )
        timeline = defaultdict(list)
        feedback = defaultdict(list)
        if can_events and read_quotes and not workbench:
            kinds = list(STAGES) + list(FEEDBACK_EVENTS)
            records = events.search_fetch(
                scoped + [('kind', 'in', kinds)],
                ['order_id', 'version_label', 'occurred_at', 'kind'],
                order='occurred_at,id',
            )
            for event in records:
                key = (event.order_id.id, event.version_label)
                if event.kind in STAGES:
                    timeline[key].append((local(event.occurred_at), STAGES[event.kind]))
                else:
                    feedback[key].append((local(event.occurred_at), event.kind))
        agreements, confirmation = [], {}
        if can_contracts:
            records = contracts.search_fetch(
                scoped,
                [
                    'name',
                    'order_id',
                    'version_id',
                    'source_reference',
                    'state',
                    'amount',
                    'currency_id',
                    'tax_mode',
                    'accepted_at',
                    'checked_at',
                    'reviewed_at',
                    'signing_date',
                    'signed_at',
                    'signed_digest',
                    'confirmed_at',
                ],
            )
            for ag in records:
                oid = ag.order_id.id
                label = 'V%d' % ag.version_id.sudo().number
                steps = list(timeline[oid, label])
                signed = bool(ag.signed_at and ag.signing_date and ag.signed_digest)
                signed_day = str(ag.signing_date) if signed else ''
                # A business signing date can precede the day its proof was registered.
                for at, name in (
                    (ag.accepted_at, '待校对'),
                    (ag.checked_at, '待评审'),
                    (ag.reviewed_at, '待签订'),
                    (ag.signed_at, '已签订'),
                    (ag.confirmed_at, '已转单'),
                ):
                    day = local(at)
                    if day and not any(stage == name and event_day <= day for event_day, stage in steps):
                        steps.append((day, name))
                steps.sort(key=lambda entry: entry[0])
                day = signed_day or local(ag.accepted_at)
                agreements.append(
                    {
                        'id': ag.id,
                        'number': ag.name,
                        'doc': docs[oid],
                        'version': label,
                        'version_id': ag.version_id.id,
                        'signed': signed_day,
                        'effective': signed
                        and ag.state in ('signed', 'confirmed')
                        and ag.order_id.nodo_agreement_id == ag,
                        'state': ag.state,
                        'current': ag.order_id.nodo_agreement_id == ag,
                        'amount': converted(ag.amount, ag.currency_id, day) if ag.tax_mode == 'included' else None,
                        'steps': steps,
                    }
                )
                if ag.confirmed_at:
                    confirmation[oid] = max(confirmation.get(oid, ''), local(ag.confirmed_at))
        deals, line_details = [], defaultdict(list)
        if mode in ('order', 'workbench') or insights:
            lines = self.env['sale.order.line']
            eligible = items.filtered(lambda o: o.state == 'sale' or (o.state == 'cancel' and o.id in confirmation))
            breakdown = defaultdict(list)
            if mode not in ('summary', 'workbench') and lines.has_access('read'):
                lines = lines.search_fetch(
                    [('order_id', 'in', eligible.ids), ('display_type', '=', False)],
                    ['order_id', 'product_id', 'price_total'] + (['nodo_specification'] if insights else []),
                )
                for line in lines:
                    product = line.product_id
                    cabinet = product.nodo_cabinet_series
                    name = product.display_name if cabinet else '其他项目'
                    breakdown[line.order_id.id].append((product.id if cabinet else 0, name, line.price_total))
                    if insights and cabinet:
                        line_details[line.order_id.id].append({
                            'product': product.id, 'name': name, 'spec': line.nodo_specification or '',
                        })
            for o in eligible:
                day = confirmation.get(o.id) or local(o.date_order)
                groups = defaultdict(float)
                for pid, name, subtotal in breakdown[o.id]:
                    groups[pid, name] += subtotal
                remainder = o.currency_id.round(o.amount_total - sum(groups.values()))
                if remainder or not groups:
                    groups[False, '未归类或舍入差额'] += remainder
                amount = converted(o.amount_total, o.currency_id, day)
                parts = [
                    (name, converted(value, o.currency_id, day), str(pid)) for (pid, name), value in groups.items()
                ]
                if amount is not None:
                    rounding = target.round(amount - sum(value for _, value, _ in parts))
                    if rounding:
                        parts.append(('折算舍入差额', rounding, 'currency-rounding'))
                deals.append(
                    {
                        'doc': docs[o.id],
                        'day': day,
                        'active': o.state == 'sale',
                        'amount': amount,
                        'parts': parts,
                        'version': o.nodo_followup_version if insights else '',
                    }
                )
        visible_ids = {a['id'] for a in agreements}
        return {
            'docs': docs,
            'quotes': quotes,
            'agreements': agreements,
            'orders': deals,
            'lines': line_details,
            'feedback': feedback,
            'unknown_contracts': {
                o.id for o in items if o.nodo_agreement_id and o.nodo_agreement_id.id not in visible_ids
            },
        }
