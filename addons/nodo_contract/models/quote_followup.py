from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .workflow import COST_GROUPS, SALES, has_role, require_role


FEEDBACK_KINDS = [
    ('contact', '跟进中'), ('drawing_change', '客户要求改图'),
    ('price_change', '客户要求改价'), ('lost', '失标'),
]
FEEDBACK_EVENTS = [kind for kind, _label in FEEDBACK_KINDS] + ['accepted']
EVENT_KINDS = [
    ('submit_costing', '提交核算'), ('calculate', '生成报价版本'), ('submit_approval', '提交批准'),
    ('approve', '批准报价'), ('send', '登记已发出'), ('return_selection', '退回选型'),
    ('accepted', '客户确认'),
    ('agreement_created', '生成合同'), ('agreement_checked', '合同校对'), ('agreement_reviewed', '合同评审通过'),
    ('agreement_returned', '退回合同校对'), ('agreement_signed', '登记合同签订'), ('agreement_archived', '合同归档'),
    ('order_confirmed', '确认销售订单'),
] + FEEDBACK_KINDS


class QuoteEvent(models.Model):
    _name = 'nodo.contract.quote.event'
    _description = '报价流转记录'
    _order = 'occurred_at desc, id desc'
    _check_company_auto = True

    order_id = fields.Many2one('sale.order', required=True, ondelete='cascade', index=True, check_company=True)
    company_id = fields.Many2one(related='order_id.company_id', store=True, index=True)
    version_id = fields.Many2one('nodo.contract.quote.version', ondelete='restrict', check_company=True, groups=COST_GROUPS)
    version_label = fields.Char(string='报价版本', compute='_compute_version_label', compute_sudo=True)
    kind = fields.Selection(EVENT_KINDS, string='事项', required=True)
    occurred_at = fields.Datetime(string='办理时间', required=True, default=fields.Datetime.now)
    actor_id = fields.Many2one('res.users', string='记录人', ondelete='set null')
    note = fields.Text(string='记录内容')
    followup_at = fields.Datetime(string='下次跟进时间')

    @api.depends('version_id.number')
    def _compute_version_label(self):
        for event in self:
            event.version_label = f'V{event.version_id.number}' if event.version_id else False


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    nodo_quote_event_ids = fields.One2many('nodo.contract.quote.event', 'order_id', string='流转记录', copy=False)
    nodo_feedback_event_ids = fields.One2many(
        'nodo.contract.quote.event', 'order_id', string='客户反馈记录', domain=[('kind', 'in', FEEDBACK_EVENTS)], copy=False,
    )
    nodo_customer_feedback = fields.Selection(
        [('pending', '待回复'), ('accepted', '已接受')] + FEEDBACK_KINDS,
        string='客户反馈', compute='_compute_nodo_followup', store=True,
    )
    nodo_followup_version = fields.Char(string='最近发出版本', compute='_compute_nodo_followup', store=True)
    nodo_next_followup_at = fields.Datetime(
        string='下次跟进时间', compute='_compute_nodo_followup', store=True, index=True,
    )
    nodo_can_record_followup = fields.Boolean(compute='_compute_nodo_can_record_followup')

    @api.depends('nodo_quote_versions.sent_at', 'nodo_quote_versions.accepted_at', 'nodo_feedback_event_ids.kind',
                 'nodo_feedback_event_ids.version_id', 'nodo_feedback_event_ids.followup_at')
    def _compute_nodo_followup(self):
        for order in self:
            version = order._nodo_last_sent_version()
            feedback = order.nodo_feedback_event_ids.filtered(lambda event: event.version_id == version).sorted(
                key=lambda event: (event.occurred_at, event.id), reverse=True,
            )[:1]
            order.nodo_followup_version = f'V{version.number}' if version else False
            order.nodo_customer_feedback = ('accepted' if version.accepted_at else feedback.kind or 'pending') if version else False
            order.nodo_next_followup_at = feedback.followup_at if order.nodo_customer_feedback not in ('accepted', 'lost') else False

    @api.depends('nodo_contract', 'nodo_quote_stage', 'state', 'nodo_followup_version', 'nodo_customer_feedback')
    @api.depends_context('uid')
    def _compute_nodo_can_record_followup(self):
        seller = has_role(self.env, SALES)
        for order in self:
            order.nodo_can_record_followup = (
                seller and order.nodo_contract and bool(order.nodo_followup_version)
                and order.state != 'cancel' and order.nodo_quote_stage not in ('accepted', 'sale')
                and order.nodo_customer_feedback != 'lost'
            )

    def _nodo_log_quote_event(self, kind, version=None, **values):
        self.ensure_one()
        return self.env['nodo.contract.quote.event'].sudo().create({
            'order_id': self.id, 'version_id': version.id if version else False,
            'kind': kind, 'actor_id': self.env.uid, **values,
        })

    def _nodo_check_followup(self):
        self.ensure_one()
        require_role(self.env, SALES)
        self.check_access('write')
        if self.company_id not in self.env.companies:
            raise AccessError('你无权操作此报价所属公司。')
        if not self.nodo_can_record_followup:
            raise UserError('请选择已有发出记录且跟进未结束的报价。')

    def _nodo_last_sent_version(self):
        self.ensure_one()
        return self.sudo().nodo_quote_versions.filtered('sent_at').sorted('number', reverse=True)[:1]

    def action_nodo_open_followup(self):
        self._nodo_check_followup()
        version = self._nodo_last_sent_version()
        return {
            'type': 'ir.actions.act_window', 'name': '登记客户反馈', 'res_model': 'nodo.contract.quote.followup',
            'views': [(self.env.ref('nodo_contract.view_quote_followup_form').id, 'form')], 'target': 'new',
            'context': {'default_order_id': self.id, 'default_version_id': version.id},
        }

    def _nodo_record_feedback(self, version, kind, note, followup_at):
        self._nodo_check_followup()
        self._nodo_lock()
        self.invalidate_recordset(['nodo_can_record_followup', 'nodo_followup_version'], flush=False)
        self._nodo_check_followup()
        version = version.sudo()
        if not version.exists() or version.order_id != self or not version.sent_at or not version.approved_at:
            raise ValidationError('请选择当前报价中已发出的版本。')
        if kind not in dict(FEEDBACK_KINDS) or not (note := (note or '').strip()):
            raise ValidationError('请选择反馈类型并填写情况说明。')
        if kind == 'lost' and (self.nodo_quote_stage != 'sent' or version != self._nodo_current_version(approved=True)):
            raise UserError('请对当前已发出的有效报价版本登记失标。')
        self._nodo_log_quote_event(kind, version, note=note, followup_at=False if kind == 'lost' else followup_at)


class QuoteFollowup(models.TransientModel):
    _name = 'nodo.contract.quote.followup'
    _description = '登记报价客户反馈'
    _check_company_auto = True

    order_id = fields.Many2one('sale.order', string='报价单', required=True, ondelete='cascade', check_company=True)
    company_id = fields.Many2one(related='order_id.company_id', store=True, index=True)
    version_id = fields.Many2one('nodo.contract.quote.version', string='已发出版本', required=True, check_company=True)
    kind = fields.Selection(FEEDBACK_KINDS, string='反馈类型', required=True, default='contact')
    note = fields.Text(string='情况说明', required=True)
    followup_at = fields.Datetime(string='下次跟进时间')

    def action_record(self):
        self.ensure_one()
        self.check_access('write')
        self.order_id._nodo_record_feedback(self.version_id, self.kind, self.note, self.followup_at)
        return {'type': 'ir.actions.act_window_close'}
