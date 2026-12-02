import re
from collections import Counter, defaultdict
from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain

from .crm_reports import SalesReports, evidence, month_key
from .quote_followup import FEEDBACK_EVENTS
from .workflow import APPROVAL, COSTING, SALES, has_role


TASK_GROUPS = ('quote', 'feedback', 'contract', 'handoff')
REWORK = {'drawing_change': '客户要求改图', 'price_change': '客户要求改价'}
QUOTE_STEPS = {
    'selection': ('待选型', '核对图纸、规格和选配后提交核算。', 'sales', '继续选型'),
    'costing': ('待核算', '核对成本明细及折后价，生成当版报价。', 'costing', '查看核算'),
    'approval': ('待批准', '核对待批准版本及报价金额。', 'approval', '查看待批准报价'),
    'approved': ('已批准待发出', '向客户发送批准版本，再登记实际发出。', 'sales', '查看批准版'),
}
CONTRACT_STEPS = {
    'checking': ('待校对', '核对客户确认版、合同条款和承诺交期。', 'sales', '查看校对'),
    'review': ('待评审', '核对合同条款和对应报价版本。', 'approval', '查看评审'),
    'to_sign': ('待签订', '收齐双方签订件后登记到本合同。', 'sales', '查看待签合同'),
    'signed': ('已签待转单', '复核签订件后由批准岗确认销售订单。', 'approval', '查看待转单合同'),
}
ROLE_LABELS = {'costing': '核算岗', 'approval': '批准岗'}
DEADLINE_TONES = {'overdue': 'overdue', 'today': 'pending', 'soon': 'info'}
PAGE_SIZE = 8


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _nodo_workbench_scope(self, scope, *, tasks=False):
        customer = self.env['res.partner']
        customer._nodo_crm_access()
        roles = {
            'sales': has_role(self.env, SALES),
            'costing': has_role(self.env, COSTING),
            'approval': has_role(self.env, APPROVAL),
            'team': has_role(self.env, APPROVAL, 'sales_team.group_sale_manager'),
        }
        if scope not in ('mine', 'team'):
            raise UserError('请选择有效的业务范围。')
        if scope == 'team' and not roles['team']:
            raise AccessError('当前岗位只能查看自己的业务范围。')
        domain = Domain('company_id', '=', self.env.company.id)
        domain &= Domain('partner_id.commercial_partner_id', 'any', customer._nodo_crm_customers_domain())
        if scope == 'mine':
            mine = Domain('user_id', '=', self.env.uid)
            queues = Domain.FALSE
            if tasks and roles['costing']:
                queues |= Domain('nodo_quote_stage', '=', 'costing')
            if tasks and roles['approval']:
                queues |= (
                    Domain('nodo_quote_stage', '=', 'approval')
                    | (Domain('nodo_quote_stage', '=', 'sent') & Domain('nodo_customer_feedback', 'in', tuple(REWORK)))
                    | (Domain('nodo_quote_stage', '=', 'accepted')
                       & Domain('nodo_agreement_id', 'any', [('state', 'in', ('review', 'signed'))]))
                )
            domain &= mine | (Domain('nodo_contract', '=', True) & queues)
        return domain, roles

    def _nodo_workbench_doc(self):
        customer = self.partner_id.commercial_partner_id
        return {
            'id': self.id, 'number': self.name, 'reference': self.client_order_ref or '',
            'customer_id': customer.id, 'customer': customer.name, 'ref': customer.ref or '',
        }

    def _nodo_workbench_handoffs(self, domain, recent_ids):
        return {}

    def _nodo_workbench_agreements(self, orders):
        agreement = self.env['nodo.contract.agreement']
        if not agreement.has_access('read'):
            return {}
        current = agreement.search_fetch(
            [('company_id', '=', self.env.company.id), ('id', 'in', orders.nodo_agreement_id.ids)],
            ['name', 'order_id', 'state', 'confirmed_at', 'commitment_date', 'document'],
        )
        return {item.order_id.id: item for item in current}

    def _nodo_workbench_commitment(self, order, agreement):
        if agreement and (promised := (agreement.document or {}).get('delivery')):
            return promised
        value = (agreement.commitment_date if agreement else False) or order.commitment_date
        return fields.Datetime.context_timestamp(order, value).date().isoformat() if value else ''

    def _nodo_workbench_feedback(self, orders):
        events = self.env['nodo.contract.quote.event']
        versions = {order.id: order.nodo_followup_version for order in orders if order.nodo_quote_stage == 'sent'}
        if not versions or not events.has_access('read'):
            return {}
        found = {}
        records = events.search_fetch(
            [('company_id', '=', self.env.company.id), ('order_id', 'in', list(versions)),
             ('kind', 'in', FEEDBACK_EVENTS)],
            ['order_id', 'version_label', 'note'], order='occurred_at desc, id desc',
        )
        for event in records:
            order_id = event.order_id.id
            if event.version_label == versions[order_id]:
                found.setdefault(order_id, (event.note or '').strip()[:280])
        return found

    def _nodo_workbench_task(self, order, agreement, roles):
        stage = order.nodo_quote_stage
        feedback = order.nodo_customer_feedback
        if stage in QUOTE_STEPS:
            label, reason, role, button = QUOTE_STEPS[stage]
            return 'quote', label, reason, role, 'order', button
        if stage == 'sent' and order.nodo_followup_version:
            if feedback in REWORK:
                return ('quote', REWORK[feedback], '核对客户反馈后提交退回选型，由批准岗启动新版。',
                        'approval', 'order', '查看改版要求')
            if feedback in ('pending', 'contact'):
                action = 'followup' if roles['sales'] else 'order'
                return ('feedback', '待客户反馈' if feedback == 'pending' else '客户跟进中',
                        '核对已发版本和最近反馈，登记客户回复或下次跟进时间。',
                        'sales', action, '登记跟进' if action == 'followup' else '查看报价')
        if stage == 'accepted':
            if not order.nodo_agreement_id:
                return ('contract', '待建立合同', '使用客户已确认版建立合同。',
                        'sales', 'order', '查看确认报价')
            if agreement and agreement.state in CONTRACT_STEPS:
                label, reason, role, button = CONTRACT_STEPS[agreement.state]
                return 'contract', label, reason, role, 'agreement', button
            return ('contract', '合同状态待核对', '从来源报价核对当前合同。',
                    'sales', 'order', '查看确认报价')
        return None

    def _nodo_workbench_rows(self, task_scope, owner_scope, roles, recent, now, today):
        pending = self.search_fetch(
            task_scope & Domain('nodo_contract', '=', True)
            & Domain('state', 'in', ('draft', 'sent')) & Domain('nodo_customer_feedback', '!=', 'lost'),
            ['name', 'client_order_ref', 'partner_id', 'user_id', 'nodo_quote_stage', 'nodo_customer_feedback',
             'nodo_followup_version', 'nodo_version_number', 'nodo_next_followup_at', 'nodo_agreement_id'],
        )
        handoffs = self._nodo_workbench_handoffs(owner_scope, recent.ids)
        handoff_ids = [key for key, source in handoffs.items() if source['pending']]
        blocked = self.search_fetch(
            owner_scope & Domain('state', '=', 'sale') & Domain('id', 'in', handoff_ids),
            ['name', 'client_order_ref', 'partner_id', 'user_id', 'nodo_followup_version', 'commitment_date'],
        ) if handoff_ids else self.browse()
        agreements = self._nodo_workbench_agreements(pending | blocked | recent)
        feedback_notes = self._nodo_workbench_feedback(pending)
        local = self.with_context(tz=self.env.company.tz or 'UTC')

        def stamp(value, pattern):
            return fields.Datetime.context_timestamp(local, value).strftime(pattern) if value else ''

        rows = []
        for order in pending | blocked:
            source = handoffs.get(order.id) if order.state == 'sale' else None
            agreement = agreements.get(order.id)
            if source:
                task = ('handoff', source['status'], source['reason'], source['role'], 'handoff', '查看交接')
            else:
                task = self._nodo_workbench_task(order, agreement, roles)
            if not task:
                continue
            group, status, reason, role, action, label = task
            note = feedback_notes.get(order.id)
            if note:
                reason = note + ' · ' + reason
            due = order.nodo_next_followup_at if order.nodo_quote_stage == 'sent' else False
            due_day = stamp(due, '%Y-%m-%d')
            if due and due < now:
                deadline = 'overdue'
            elif due_day == str(today):
                deadline = 'today'
            elif due_day and due_day <= str(today + timedelta(days=7)):
                deadline = 'soon'
            else:
                deadline = 'later' if due_day else 'none'
            needs_supplement = bool(source and source['attention'])
            needs_revision = group == 'quote' and order.nodo_quote_stage == 'sent'
            status_tone = None
            if needs_supplement or needs_revision:
                status_tone = 'supplement'
            elif group == 'quote' and order.nodo_quote_stage in ('selection', 'costing'):
                status_tone = 'pending'
            owner = order.user_id.name or '未分配'
            version = order.nodo_followup_version if group in ('feedback', 'handoff', 'contract') or order.nodo_quote_stage == 'sent' else (
                f'V{order.nodo_version_number}' if order.nodo_version_number and order.nodo_quote_stage in ('approval', 'approved') else ''
            )
            rows.append({
                **order._nodo_workbench_doc(), 'group': group, 'status': status, 'reason': reason,
                'role': ROLE_LABELS.get(role, owner if role == 'sales' else '技术岗'), 'owner': owner,
                'action': action, 'action_label': label, 'version': version or '',
                'agreement': agreement.name if agreement else '',
                'due': stamp(due, '%Y-%m-%d %H:%M'), 'deadline': deadline,
                'due_tone': DEADLINE_TONES.get(deadline, 'neutral'),
                'status_tone': status_tone,
                'show_reason': needs_supplement or needs_revision or (deadline == 'overdue' and bool(note)),
                'needs_supplement': needs_supplement,
                'late_days': (today - date.fromisoformat(due_day)).days if deadline == 'overdue' else 0,
                'commitment': self._nodo_workbench_commitment(order, agreement) if source else '',
            })

        rank = {key: index for index, key in enumerate(('overdue', 'today', 'supplement', 'soon', 'later', 'none'))}

        def task_priority(row):
            due_rank = rank[row['deadline']]
            if row['needs_supplement']:
                due_rank = min(due_rank, rank['supplement'])
            return due_rank, row['due'], -row['id']

        rows.sort(key=task_priority)
        orders = []
        for order in recent:
            agreement = agreements.get(order.id)
            source = handoffs.get(order.id)
            orders.append({
                **order._nodo_workbench_doc(), 'date': stamp(agreement.confirmed_at if agreement and agreement.confirmed_at
                                                           else order.date_order, '%Y-%m-%d'),
                'commitment': self._nodo_workbench_commitment(order, agreement), 'amount': order.amount_total,
                'currency': order.currency_id.name, 'version': order.nodo_followup_version or '',
                'status': source['status'] if source else '已确认订单',
                'handoff': bool(source), 'attention': bool(source and source['attention']),
            })
        return rows, orders

    @api.model
    @api.readonly
    def get_nodo_sales_workbench(self, scope='mine', group='all', deadline='all', page=0, *, supplement_only=False):
        domain, roles = self._nodo_workbench_scope(scope)
        task_domain, _roles = self._nodo_workbench_scope(scope, tasks=True)
        if (group not in ('all', *TASK_GROUPS) or deadline not in ('all', *DEADLINE_TONES)
                or type(page) is not int or page < 0 or type(supplement_only) is not bool):
            raise UserError('请选择有效的待办筛选。')
        now = fields.Datetime.now()
        today = self.env['res.partner']._nodo_crm_today()
        recent = self.search_fetch(
            domain & Domain('state', '=', 'sale'),
            ['name', 'partner_id', 'client_order_ref', 'date_order', 'commitment_date',
             'amount_total', 'currency_id', 'nodo_agreement_id', 'nodo_followup_version'],
            order='date_order desc, id desc', limit=6,
        )
        rows, orders = self._nodo_workbench_rows(task_domain, domain, roles, recent, now, today)
        counts = Counter(row['group'] for row in rows)
        group_rows = rows if group == 'all' else [row for row in rows if row['group'] == group]
        deadlines = Counter(row['deadline'] for row in group_rows)
        filtered = [row for row in group_rows
                    if (deadline == 'all' or row['deadline'] == deadline)
                    and (not supplement_only or row['needs_supplement'])]
        page = min(page, max(0, (len(filtered) - 1) // PAGE_SIZE))
        return {
            'counts': {'all': len(rows), **{key: counts[key] for key in TASK_GROUPS}},
            'deadlines': {key: deadlines[key] for key in DEADLINE_TONES},
            'alerts': {
                'overdue': sum(row['deadline'] == 'overdue' for row in rows),
                'supplement': sum(row['needs_supplement'] for row in rows),
            },
            'total': len(filtered), 'page': page, 'page_size': PAGE_SIZE,
            'tasks': filtered[page * PAGE_SIZE:(page + 1) * PAGE_SIZE], 'orders': orders,
            'today': str(today), 'company': self.env.company.name, 'timezone': self.env.company.tz or 'UTC',
            'can_team': roles['team'], 'can_create': roles['sales'] and self.has_access('create'),
            'can_agreements': self.env['nodo.contract.agreement'].has_access('read'),
        }

    @api.model
    @api.readonly
    def get_nodo_sales_workbench_metrics(self, scope='mine', period=None):
        self._nodo_workbench_scope(scope)
        customer = self.env['res.partner']
        today = customer._nodo_crm_today()
        period = period or month_key(today)
        if not isinstance(period, str) or not re.fullmatch(r'(?:19|20)\d{2}-(?:0[1-9]|1[0-2])', period) or period > month_key(today):
            raise UserError('请选择已经开始的统计月份。')
        start = date.fromisoformat(period + '-01')
        end = min(today, start + relativedelta(months=1, days=-1))
        seven_days = today - timedelta(days=6)
        owner = self.env.uid if scope == 'mine' else None
        data = customer._nodo_crm_read_sources(
            'workbench', month_key(today), today, customer.browse(), start_date=min(start, seven_days), owner_id=owner,
        )
        amount, count, _customers = SalesReports(data, period, end, today, 'order')._metrics(period, end)
        can_quotes = self.env['nodo.contract.quote.version'].has_access('read')
        can_sign = can_quotes and self.env['nodo.contract.agreement'].has_access('read')
        if can_sign:
            _value, _contracts, sign = SalesReports(data, period, end, today, 'sign')._metrics(period, end)
        else:
            sign = {'label': '签约率', 'value': None, 'unit': '%', 'caption': '缺少报价版本或合同读取权限', 'facts': []}
        days = defaultdict(list)
        for order_id, versions in data['quotes'].items():
            day = versions[0]['day']
            if str(seven_days) <= day <= str(today):
                doc = data['docs'][order_id]
                days[day].append(evidence(doc['number'], f"{doc['customer']} · {versions[0]['label']}", doc))
        return {
            'period': period, 'today': str(today), 'metrics': [count, amount, sign], 'can_quotes': can_quotes,
            'days': [
                {'date': day, 'count': len(days[day]), 'facts': days[day]}
                for day in ((seven_days + timedelta(days=offset)).isoformat() for offset in range(7))
            ],
        }

    def _nodo_sales_search_domain(self, term):
        matches = Domain.OR(Domain(name, 'ilike', term) for name in (
            'name', 'client_order_ref', 'partner_id.commercial_partner_id.name',
            'partner_id.commercial_partner_id.ref', 'partner_id.commercial_partner_id.nodo_customer_alias',
        ))
        if self.env['sale.order.line'].has_access('read'):
            matches |= Domain('order_line', 'any', Domain.OR(Domain(name, 'ilike', term) for name in (
                'product_id.name', 'product_id.default_code', 'nodo_customer_name',
            )))
        if self.env['nodo.contract.agreement'].has_access('read'):
            matches |= Domain('nodo_agreement_id', 'any', [('name', 'ilike', term)])
        return matches

    @api.model
    @api.readonly
    def get_nodo_sales_workbench_search(self, query, scope='mine'):
        domain, _roles = self._nodo_workbench_scope(scope, tasks=True)
        if not isinstance(query, str) or len(query) > 80:
            raise UserError('请输入 80 字以内的单号、客户或型号。')
        term = query.strip()
        if not term:
            return []
        matches = self._nodo_sales_search_domain(term)
        orders = self.search_fetch(domain & matches, [
            'name', 'partner_id', 'client_order_ref', 'state', 'nodo_followup_version',
        ], order='date_order desc, id desc', limit=20)
        state_names = dict(self._fields['state']._description_selection(self.env))
        return [{
            **order._nodo_workbench_doc(), 'state': state_names.get(order.state, order.state),
            'version': order.nodo_followup_version or '',
        } for order in orders]

    @api.model
    @api.readonly
    def action_nodo_sales_workbench_link(self, target, scope='mine'):
        _domain, roles = self._nodo_workbench_scope(scope)
        identifiers = {
            'quotes': 'sale.action_quotations_with_onboarding', 'orders': 'sale.action_orders',
            'agreements': 'nodo_contract.action_nodo_sales_agreements',
            'customers': 'nodo_contract.action_nodo_customer_management',
            'overview': 'nodo_contract.action_customer_sales_overview',
            'new': 'sale.action_quotations_with_onboarding',
        }
        if target not in identifiers:
            raise UserError('请选择有效的销售入口。')
        action = self.env['ir.actions.actions']._for_xml_id(identifiers[target])
        if target == 'new':
            if not roles['sales'] or not self.has_access('create'):
                raise AccessError('当前岗位无权新建报价。')
            action.update(
                name='新建报价', views=[(self.env.ref('sale.view_order_form').id, 'form')], view_mode='form',
                context={'nodo_quote_entry': True, 'default_company_id': self.env.company.id},
            )
        if target == 'agreements':
            self.env['nodo.contract.agreement'].check_access('read')
            action['domain'] = [('company_id', '=', self.env.company.id)]
            if scope == 'mine' and not roles['approval']:
                action['domain'].append(('order_id.user_id', '=', self.env.uid))
        return action

    @api.readonly
    def action_nodo_sales_workbench_open(self, target):
        self.ensure_one()
        self.env['res.partner']._nodo_crm_access()
        self.check_access('read')
        if self.company_id != self.env.company:
            raise AccessError('请切换到单据所属公司后查看。')
        if target == 'followup':
            return self.action_nodo_open_followup()
        if target == 'agreement':
            return self.action_nodo_open_agreement()
        if target == 'handoff' and hasattr(self, 'action_nodo_open_handoffs'):
            self.env['nodo.contract.handoff'].check_access('read')
            return self.action_nodo_open_handoffs()
        if target != 'order':
            raise UserError('请选择有效的单据操作。')
        return {
            'type': 'ir.actions.act_window', 'name': '销售订单' if self.state == 'sale' else '报价单',
            'res_model': self._name, 'res_id': self.id, 'views': [(self.env.ref('sale.view_order_form').id, 'form')],
            'target': 'current',
        }
