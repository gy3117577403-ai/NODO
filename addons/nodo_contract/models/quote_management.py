from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain

from .workflow import ADMIN, APPROVAL, COSTING, SALES, has_role


MANAGED = Domain('nodo_contract', '=', True)
LOST = Domain('nodo_customer_feedback', '=', 'lost')
ACTIVE = Domain('state', 'in', ('draft', 'sent')) & ~LOST
CONVERTED = Domain('state', '=', 'sale')
CANCELLED = Domain('state', '=', 'cancel')
HISTORY = MANAGED & (CONVERTED | CANCELLED | LOST)
ACTIVE_STAGES = {
    'selection': ('待选型', 'pending'),
    'costing': ('待核算', 'pending'),
    'approval': ('待批准', 'info'),
    'approved': ('待发出', 'positive'),
    'sent': ('已发出', 'info'),
    'accepted': ('客户已确认', 'positive'),
    'legacy': ('旧流程', 'neutral'),
}
HISTORY_STAGES = {
    'converted': ('已转单', 'positive', CONVERTED),
    'lost': ('失标', 'neutral', LOST & ~CANCELLED & ~CONVERTED),
    'cancelled': ('已撤销', 'neutral', CANCELLED),
}
PAGE_SIZE = 15


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _nodo_quote_management_row(self, history, roles, agreement, followup_labels, timezone, now):
        self.ensure_one()
        date = fields.Datetime.context_timestamp(self.with_context(tz=timezone), self.create_date).date()
        followup = self.nodo_next_followup_at if not history else False
        version = self.sudo().nodo_active_version_id if self.nodo_contract else self.env['nodo.contract.quote.version']
        if history:
            key = {'sale': 'converted', 'cancel': 'cancelled'}.get(self.state, 'lost')
            label, tone, _domain = HISTORY_STAGES[key]
            if agreement and agreement.confirmed_at:
                version = agreement.sudo().version_id
            version = version or self._nodo_last_sent_version()
        elif self.nodo_contract:
            label, tone = ACTIVE_STAGES.get(self.nodo_quote_stage, ('阶段待核对', 'neutral'))
        else:
            state = '已发出' if self.state == 'sent' else '草稿'
            label, tone = '旧流程 · ' + state, 'neutral'

        document = (version.customer_document or {}) if version else {}
        amount, currency = document.get('total'), document.get('currency') or self.currency_id.name
        if self.nodo_contract:
            price_note = '含税' if document.get('tax_included') else '未税'
            if amount is None:
                price_note = '待核算' if not history and self.nodo_quote_stage in ('selection', 'costing') else '金额待核对'
            elif not version.approved_at:
                price_note = f'核算稿 · {price_note}'
        else:
            amount, price_note = self.amount_total, '含税'

        action, action_label = ('detail', '查看明细') if history else ('order', '查看原单')
        if self.nodo_contract and not history and (task := self._nodo_workbench_task(self, agreement, roles)):
            action, action_label = task[4:]
            if action == 'followup' and not self.has_access('write'):
                action, action_label = 'order', '查看报价'

        return {
            **self._nodo_workbench_doc(), 'managed': self.nodo_contract, 'date': fields.Date.to_string(date),
            'stage': label, 'tone': tone, 'version': f'V{version.number}' if version else '',
            'last_sent': self.nodo_followup_version or '',
            'feedback': followup_labels.get(self.nodo_customer_feedback, ''),
            'feedback_key': self.nodo_customer_feedback or '',
            'followup_at': fields.Datetime.context_timestamp(self.with_context(tz=timezone), followup).strftime(
                '%Y-%m-%d %H:%M',
            ) if followup else '',
            'overdue': bool(followup and followup < now),
            'amount': amount, 'currency': currency, 'price_note': price_note, 'owner': self.user_id.name or '',
            'action': action, 'action_label': action_label,
            'can_delete': roles['admin'] and self._nodo_is_deletable_quote(),
        }

    @api.model
    @api.readonly
    def get_nodo_quote_management(self, scope='', tab='active', stage='all', query='', page=0):
        customer = self.env['res.partner']
        customer._nodo_crm_access()
        sales = has_role(self.env, SALES)
        costing = has_role(self.env, COSTING)
        approval = has_role(self.env, APPROVAL)
        can_team = costing or approval or has_role(self.env, 'sales_team.group_sale_manager')
        scope = scope or ('team' if can_team and not sales else 'mine')
        if scope not in ('mine', 'team') or tab not in ('active', 'history') or type(page) is not int or page < 0:
            raise UserError('请选择有效的报价筛选。')
        if scope == 'team' and not can_team:
            raise AccessError('当前岗位只能查看自己的报价。')
        if not isinstance(query, str) or len(query) > 80:
            raise UserError('请输入 80 字以内的报价号、客户或型号。')

        domain = Domain('company_id', '=', self.env.company.id)
        domain &= Domain('partner_id.commercial_partner_id', 'any', customer._nodo_crm_customers_domain())
        if scope == 'mine':
            domain &= Domain('user_id', '=', self.env.uid)
        if term := query.strip():
            domain &= self._nodo_sales_search_domain(term)
        history = tab == 'history'
        base = domain & (HISTORY if history else ACTIVE)
        filters = {'all': ('全部', 'neutral', Domain.TRUE)}
        if history:
            filters.update(HISTORY_STAGES)
        else:
            filters.update({
                key: (label, tone, ~MANAGED if key == 'legacy' else MANAGED & Domain('nodo_quote_stage', '=', key))
                for key, (label, tone) in ACTIVE_STAGES.items()
            })
        if not isinstance(stage, str) or stage not in filters:
            raise UserError('请选择当前视图中的报价阶段。')

        categories = [
            {'key': key, 'label': label, 'tone': tone, 'count': self.search_count(base & condition)}
            for key, (label, tone, condition) in filters.items()
        ]
        total = next(item['count'] for item in categories if item['key'] == stage)
        page = min(page, max(0, (total - 1) // PAGE_SIZE))
        orders = self.search_fetch(base & filters[stage][2], [
            'name', 'create_date', 'client_order_ref', 'partner_id', 'user_id', 'state', 'currency_id', 'amount_total',
            'nodo_contract', 'nodo_quote_stage', 'nodo_customer_feedback', 'nodo_followup_version',
            'nodo_next_followup_at', 'nodo_agreement_id',
        ], order='create_date desc, id desc', offset=page * PAGE_SIZE, limit=PAGE_SIZE)
        agreements = self._nodo_workbench_agreements(orders)
        roles = {'sales': sales, 'admin': has_role(self.env, ADMIN)}
        followup_labels = dict(self._fields['nodo_customer_feedback']._description_selection(self.env))
        timezone, now = self.env.company.tz or 'UTC', fields.Datetime.now()
        return {
            'scope': scope, 'can_team': can_team, 'can_create': sales and self.has_access('create'),
            'tab_counts': {
                'active': categories[0]['count'] if not history else self.search_count(domain & ACTIVE),
                'history': categories[0]['count'] if history else self.search_count(domain & HISTORY),
            },
            'categories': categories, 'page': page, 'page_size': PAGE_SIZE, 'total': total,
            'rows': [
                order._nodo_quote_management_row(history, roles, agreements.get(order.id), followup_labels, timezone, now)
                for order in orders
            ],
        }
