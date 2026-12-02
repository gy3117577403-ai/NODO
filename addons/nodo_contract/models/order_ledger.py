from collections import defaultdict
from datetime import date, timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain

from .workflow import APPROVAL, has_role


PAGE_SIZE = 15
RISK_DAYS = 7
SHORTCUTS = {
    'all': ('全部', 'neutral'),
    'pending': ('待技术接收', 'info'),
    'supplement': ('待补件', 'pending'),
    'risk': ('交期风险', 'pending'),
    'invoice': ('待开票', 'priority'),
}
HANDOFF_TONES = {'returned': 'pending', 'missing': 'pending', 'review': 'priority',
                 'pending': 'info', 'accepted': 'positive'}
HANDOFF_ROLES = {'sales': '销售', 'engineering': '技术'}
INVOICE_STATUS = {'to invoice': ('待开票', 'priority'), 'invoiced': ('已开票', 'positive'),
                  'upselling': ('开票待核对', 'pending'), 'no': ('暂无待开票', 'neutral')}
ORDER_EVENTS = ('accepted', 'agreement_created', 'agreement_checked', 'agreement_reviewed',
                'agreement_returned', 'agreement_signed', 'order_confirmed')


def filter_day(value):
    if value in (None, ''):
        return None
    try:
        day = date.fromisoformat(value)
        if day.isoformat() == value:
            return day
    except (TypeError, ValueError):
        pass
    raise UserError('请输入有效的确认日期。')


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _nodo_order_ledger_scope(self, scope):
        scope = scope or ('team' if has_role(self.env, APPROVAL, 'sales_team.group_sale_manager') else 'mine')
        domain, roles = self._nodo_workbench_scope(scope)
        return scope, domain & Domain('state', '=', 'sale'), roles

    def _nodo_ledger_confirmation_day(self, agreement):
        effective_time = agreement.confirmed_at or self.date_order
        return fields.Datetime.context_timestamp(self, effective_time).date() if effective_time else None

    def _nodo_order_ledger_row(self, agreement, source, today, confirmed):
        self.ensure_one()
        state = source.get('state', '')
        promised = self._nodo_workbench_commitment(self, agreement)
        try:
            due = date.fromisoformat(promised) if promised else None
        except (TypeError, ValueError):
            due = None
        deadline, deadline_tone = ('待补交期', 'neutral') if not due else ('', 'neutral')
        rank, risk = (3, True) if not due else (4, False)
        if source.get('attention'):
            rank = 1
        if due and source.get('pending'):
            if due < today:
                deadline, deadline_tone, rank, risk = '已过承诺日', 'overdue', 0, True
            elif due <= today + timedelta(days=RISK_DAYS):
                days = (due - today).days
                deadline = f'距交期 {days} 天' if days else '今日交期'
                deadline_tone, rank, risk = 'pending', min(rank, 2), True
        invoice, invoice_tone = INVOICE_STATUS.get(self.invoice_status, ('开票待核对', 'neutral'))
        status = source.get('status') or '已确认订单'
        action = '查看补件' if source.get('attention') else '查看交接' if state in ('pending', 'review') else '查看明细'
        version = agreement.source_reference.rsplit(' / ', 1)[-1] if agreement.source_reference else self.nodo_followup_version
        return {
            **self._nodo_workbench_doc(), 'version': version or '',
            'agreement': agreement.name or '', 'confirmation': fields.Date.to_string(confirmed),
            'commitment': fields.Date.to_string(due), 'deadline': deadline, 'deadline_tone': deadline_tone,
            'status': status, 'stage': state, 'status_tone': HANDOFF_TONES.get(state, 'neutral'),
            'subnote': source.get('reason') or '', 'attention': bool(source.get('attention')),
            'pending': source.get('pending') or 0, 'role': HANDOFF_ROLES.get(source.get('role'), ''),
            'amount': self.amount_total, 'currency': self.currency_id.name, 'currency_id': self.currency_id.id,
            'owner': self.user_id.name or '', 'invoice': invoice, 'invoice_tone': invoice_tone,
            'invoice_due': self.invoice_status == 'to invoice', 'risk': risk, 'rank': rank, 'action': action,
        }

    @api.model
    @api.readonly
    def get_nodo_order_ledger(self, filters=None):
        if filters is None:
            filters = {}
        if not isinstance(filters, dict):
            raise UserError('请选择有效的订单筛选。')
        scope, domain, roles = self._nodo_order_ledger_scope(filters.get('scope', ''))
        query, stage, page = (filters.get('query', ''), filters.get('stage', 'all'), filters.get('page', 0))
        customer_id, owner_id = filters.get('customer', 0), filters.get('owner', 0)
        if (not isinstance(query, str) or len(query) > 80 or not isinstance(stage, str) or stage not in SHORTCUTS
                or any(type(value) is not int or value < 0 for value in (page, customer_id, owner_id))):
            raise UserError('请选择有效的筛选，搜索词须在 80 字以内。')
        start, end = filter_day(filters.get('dateFrom')), filter_day(filters.get('dateTo'))
        if start and end and start > end:
            raise UserError('确认日期的结束日须晚于或等于开始日。')
        if term := query.strip():
            domain &= self._nodo_sales_search_domain(term)

        local = self.with_context(tz=self.env.company.tz or 'UTC')
        orders = local.search_fetch(domain, [
            'name', 'date_order', 'commitment_date', 'client_order_ref', 'partner_id', 'user_id',
            'invoice_status', 'amount_total', 'currency_id', 'nodo_agreement_id', 'nodo_followup_version',
        ], order='date_order desc, id desc')
        customers = orders.partner_id.commercial_partner_id.sorted(lambda row: (row.name or '', row.ref or '', row.id))
        owners = orders.user_id.sorted(lambda row: (row.name or '', row.id))
        if customer_id:
            orders = orders.filtered(lambda row: row.partner_id.commercial_partner_id.id == customer_id)
        if owner_id:
            orders = orders.filtered(lambda row: row.user_id.id == owner_id)

        agreements = local._nodo_workbench_agreements(orders)
        empty_agreement = local.env['nodo.contract.agreement'].browse()
        confirmations = {order.id: order._nodo_ledger_confirmation_day(agreements.get(order.id, empty_agreement))
                         for order in orders}
        if start or end:
            orders = orders.filtered(lambda order: confirmations[order.id]
                                     and (not start or confirmations[order.id] >= start)
                                     and (not end or confirmations[order.id] <= end))
        handoffs = local._nodo_workbench_handoffs(Domain('id', 'in', orders.ids), None) if orders else {}
        today = fields.Date.context_today(local)
        subsets = {key: [] for key in SHORTCUTS}
        for order in orders:
            row = order._nodo_order_ledger_row(agreements.get(order.id, empty_agreement), handoffs.get(order.id, {}),
                                               today, confirmations[order.id])
            subsets['all'].append(row)
            if row['attention']:
                subsets['supplement'].append(row)
            if row['stage'] == 'pending':
                subsets['pending'].append(row)
            if row['risk']:
                subsets['risk'].append(row)
            if row['invoice_due']:
                subsets['invoice'].append(row)

        matches = subsets[stage]
        matches.sort(key=lambda row: (row['rank'], row['commitment'] or '9999-12-31'))
        total = len(matches)
        page = min(page, max(0, (total - 1) // PAGE_SIZE))
        amounts = defaultdict(float)
        for row in matches:
            amounts[row['currency_id']] += row['amount']
        totals = [{'currency': currency.name, 'amount': currency.round(amounts[currency.id])}
                  for currency in self.env['res.currency'].browse(list(amounts)).sorted('name')]
        return {
            'scope': scope, 'can_team': roles['team'], 'can_create': roles['sales'] and self.has_access('create'),
            'categories': [{'key': key, 'label': label, 'tone': tone, 'count': len(subsets[key])}
                           for key, (label, tone) in SHORTCUTS.items()],
            'customers': [{'id': item.id, 'name': item.name, 'ref': item.ref or ''} for item in customers],
            'owners': [{'id': item.id, 'name': item.name} for item in owners],
            'page': page, 'page_size': PAGE_SIZE, 'total': total, 'amounts': totals,
            'rows': matches[page * PAGE_SIZE:(page + 1) * PAGE_SIZE],
        }

    def _nodo_order_ledger_handoff_details(self):
        return [], []

    @api.readonly
    def get_nodo_order_ledger_details(self, scope=''):
        self.ensure_one()
        _scope, domain, _roles = self._nodo_order_ledger_scope(scope)
        local = self.with_context(tz=self.env.company.tz or 'UTC')
        order = local.search(domain & Domain('id', '=', self.id), limit=1)
        if not order:
            raise AccessError('当前范围找不到可查看的已确认订单。')
        agreement = local._nodo_workbench_agreements(order).get(order.id, local.env['nodo.contract.agreement'].browse())
        handoff = local._nodo_workbench_handoffs(Domain('id', '=', order.id), None).get(order.id, {})
        summary = order._nodo_order_ledger_row(agreement, handoff, fields.Date.context_today(local),
                                               order._nodo_ledger_confirmation_day(agreement))
        source = order.partner_id.commercial_partner_id.get_nodo_customer_archive_source(order.id)
        parts, activity = order._nodo_order_ledger_handoff_details()
        events = order.env['nodo.contract.quote.event']
        if events.has_access('read'):
            labels = dict(events._fields['kind']._description_selection(order.env))
            for entry in events.search([('order_id', '=', order.id), ('kind', 'in', ORDER_EVENTS),
                                        ('company_id', '=', order.company_id.id)]):
                activity.append({'label': labels[entry.kind], 'at': fields.Datetime.to_string(entry.occurred_at),
                                 'actor': entry.actor_id.name or '', 'note': entry.note or '', 'ref': entry.version_label or ''})
        activity.sort(key=lambda item: item['at'], reverse=True)
        return {'row': summary, 'lines': source['lines'], 'parts': parts, 'activity': activity,
                'address': source['delivery'], 'reference': source['customer_reference']}

    @api.model
    @api.readonly
    def action_nodo_order_ledger_standard(self, scope=''):
        _scope, domain, _roles = self._nodo_order_ledger_scope(scope)
        action = self.env['ir.actions.actions']._for_xml_id('sale.action_orders')
        action.pop('id', None)
        action.pop('path', None)
        action.update(name='销售订单原列表', domain=list(domain),
                      views=[(self.env.ref('sale.sale_order_list_with_dashboard').id, 'list'), *action['views'][1:]])
        return action
