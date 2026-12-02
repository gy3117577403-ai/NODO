from collections import defaultdict

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain

from .quote_followup import FEEDBACK_EVENTS
from .workflow import SALES, require_role


CUSTOMER_SUBJECT = (
    Domain('type', '=', 'contact') & Domain('partner_share', '=', True)
    & Domain('nodo_operating_company_ids', '=', False)
    & (Domain('is_company', '=', True) | Domain('parent_id', '=', False))
)
DEFAULT_DETAILS = {
    'contact': 'nodo_primary_contact_id',
    'invoice': 'nodo_default_invoice_id',
    'delivery': 'nodo_default_delivery_id',
}


class ResPartner(models.Model):
    _inherit = 'res.partner'

    nodo_operating_company_ids = fields.One2many('res.company', 'partner_id', string='所属运营公司')
    nodo_customer_alias = fields.Char(string='简称', index=True)
    nodo_customer_status = fields.Selection(
        [('following', '跟进中'), ('cooperating', '合作中')],
        string='合作状态', default='following', index=True,
    )
    nodo_key_customer = fields.Boolean(string='重点客户', index=True)
    nodo_primary_contact_id = fields.Many2one('res.partner', string='主联系人', check_company=True)
    nodo_default_invoice_id = fields.Many2one('res.partner', string='默认开票地址', check_company=True)
    nodo_default_delivery_id = fields.Many2one('res.partner', string='默认送货地址', check_company=True)
    nodo_same_customer_id = fields.Many2one('res.partner', compute='_compute_nodo_same_customer')
    nodo_primary_name = fields.Char(compute='_compute_nodo_primary_contact_summary')
    nodo_primary_phone = fields.Char(compute='_compute_nodo_primary_contact_summary')

    nodo_customer_next_at = fields.Datetime(string='下次跟进', compute='_compute_nodo_customer_overview')
    nodo_customer_next_order_id = fields.Many2one('sale.order', compute='_compute_nodo_customer_overview')
    nodo_customer_recent_id = fields.Many2one('sale.order', string='最近单据', compute='_compute_nodo_customer_overview')
    nodo_customer_pending = fields.Boolean(
        compute='_compute_nodo_customer_overview', search='_search_nodo_customer_pending',
    )
    nodo_customer_order_ids = fields.Many2many('sale.order', compute='_compute_nodo_customer_history')
    nodo_customer_feedback_ids = fields.Many2many(
        'nodo.contract.quote.event', compute='_compute_nodo_customer_history',
    )

    def _nodo_detail_candidates(self, kind):
        self.ensure_one()
        customer = self.commercial_partner_id
        details = customer.child_ids.filtered(lambda row: row.active and row.type == kind and not row.is_company)
        if kind == 'contact' and not details and customer.active and not customer.is_company:
            details |= customer
        return details

    def _nodo_default_detail(self, kind, candidates):
        self.ensure_one()
        preferred = self.commercial_partner_id[DEFAULT_DETAILS[kind]]
        if preferred in candidates:
            return preferred
        return candidates if len(candidates) == 1 else self.browse()

    @api.depends('nodo_primary_contact_id', 'child_ids.name', 'child_ids.phone', 'child_ids.is_company',
                 'child_ids.active', 'child_ids.type', 'name', 'phone', 'is_company', 'active')
    def _compute_nodo_primary_contact_summary(self):
        for customer in self:
            contact = customer._nodo_default_detail('contact', customer._nodo_detail_candidates('contact'))
            customer.nodo_primary_name = contact.name
            customer.nodo_primary_phone = contact.phone

    @api.constrains('nodo_primary_contact_id', 'nodo_default_invoice_id', 'nodo_default_delivery_id')
    def _check_nodo_default_customer_details(self):
        for customer in self:
            for kind, field in DEFAULT_DETAILS.items():
                if customer[field] and customer[field] not in customer._nodo_detail_candidates(kind):
                    raise ValidationError('默认联系人和地址必须是本客户有效的联系人或相应地址。')

    @api.depends('name', 'company_id', 'type', 'parent_id')
    @api.depends_context('uid', 'company')
    def _compute_nodo_same_customer(self):
        for customer in self:
            customer.nodo_same_customer_id = self.browse()
            if customer.name and customer.type == 'contact' and not customer.parent_id:
                customer.nodo_same_customer_id = self.search(
                    CUSTOMER_SUBJECT & Domain('name', '=ilike', customer.name.strip())
                    & Domain('id', '!=', customer._origin.id)
                    & Domain('company_id', 'in', [False, (customer.company_id or self.env.company).id]), limit=1,
                )

    @api.model
    def _search_display_name(self, operator, value):
        domain = super()._search_display_name(operator, value)
        if not self.env.context.get('nodo_customer_search') or operator not in ('ilike', 'like', '=ilike', '=like'):
            return domain
        return (
            Domain(domain) | Domain('nodo_customer_alias', operator, value)
            | Domain('child_ids', 'any', Domain('active', '=', True) & Domain('type', '=', 'contact')
                     & Domain('name', operator, value))
        )

    @api.depends('ref', 'city', 'state_id.name', 'type', 'parent_id', 'is_company')
    @api.depends_context('nodo_customer_search')
    def _compute_display_name(self):
        super()._compute_display_name()
        if not self.env.context.get('nodo_customer_search'):
            return
        for partner in self:
            if partner.type != 'contact' or (partner.parent_id and not partner.is_company):
                continue
            identifier = partner.ref or (f'档案 {partner.id}' if partner.id else '')
            detail = ' · '.join(filter(None, (identifier, partner.city or partner.state_id.name)))
            if detail:
                partner.display_name = f'{partner.display_name} · {detail}'

    @api.model
    def _nodo_customer_orders_domain(self, customer_ids=None):
        domain = Domain('state', '!=', 'cancel') & Domain('company_id', 'in', self.env.companies.ids)
        if customer_ids is not None:
            domain &= Domain('partner_id.commercial_partner_id', 'in', customer_ids)
        return domain

    @api.depends_context('uid', 'company')
    def _compute_nodo_customer_overview(self):
        orders = self.env['sale.order']
        recent, next_contact = {}, {}
        if orders.has_access('read'):
            for order in orders.search_fetch(
                self._nodo_customer_orders_domain(self.ids), ['partner_id', 'nodo_next_followup_at'],
                order='date_order desc, id desc',
            ):
                key = order.partner_id.commercial_partner_id.id
                recent.setdefault(key, order)
                if order.nodo_next_followup_at and (
                    key not in next_contact or order.nodo_next_followup_at < next_contact[key].nodo_next_followup_at
                ):
                    next_contact[key] = order
        for customer in self:
            followup = next_contact.get(customer.id, orders)
            customer.nodo_customer_recent_id = recent.get(customer.id, orders)
            customer.nodo_customer_next_order_id = followup
            customer.nodo_customer_next_at = followup.nodo_next_followup_at if followup else False
            customer.nodo_customer_pending = bool(followup)

    @api.model
    def _search_nodo_customer_pending(self, operator, value):
        if operator not in ('in', 'not in'):
            return NotImplemented
        values = set(value)
        if values == {True, False}:
            return Domain(operator == 'in')
        if values != {True}:
            return NotImplemented
        orders = self.env['sale.order']
        customer_ids = orders.search_fetch(
            self._nodo_customer_orders_domain() & Domain('nodo_next_followup_at', '!=', False), ['partner_id'],
        ).partner_id.commercial_partner_id.ids if orders.has_access('read') else []
        return Domain('id', operator, customer_ids)

    @api.depends_context('uid', 'company')
    def _compute_nodo_customer_history(self):
        orders = self.env['sale.order']
        events = self.env['nodo.contract.quote.event']
        orders_by_customer, events_by_customer = defaultdict(list), defaultdict(list)
        if orders.has_access('read'):
            documents = orders.search_fetch(
                self._nodo_customer_orders_domain(self.ids), ['partner_id'], order='date_order desc, id desc',
            )
            for order in documents:
                orders_by_customer[order.partner_id.commercial_partner_id.id].append(order.id)
            if documents and events.has_access('read'):
                for event in events.search_fetch(
                    [('order_id', 'in', documents.ids), ('kind', 'in', FEEDBACK_EVENTS)], ['order_id'],
                ):
                    events_by_customer[event.order_id.partner_id.commercial_partner_id.id].append(event.id)
        for customer in self:
            customer.nodo_customer_order_ids = orders.browse(orders_by_customer[customer.id])
            customer.nodo_customer_feedback_ids = events.browse(events_by_customer[customer.id])

    def action_nodo_open_customer_archive(self):
        self.ensure_one()
        self.check_access('read')
        if not self.filtered_domain(CUSTOMER_SUBJECT):
            raise UserError('请选择客户主体档案。')
        action = self.env['ir.actions.actions']._for_xml_id('nodo_contract.action_nodo_customer_management')
        return dict(action, res_id=self.id, views=[(self.env.ref('nodo_contract.nodo_customer_form').id, 'form')],
                    view_mode='form')

    def action_nodo_new_customer_quote(self):
        self.ensure_one()
        self.check_access('read')
        require_role(self.env, SALES)
        if self.company_id and self.company_id not in self.env.companies:
            raise AccessError('当前公司范围内无法使用此客户。')
        if not self.active or not self.filtered_domain(CUSTOMER_SUBJECT):
            raise UserError('请选择未归档的客户主体。')
        action = self.env['ir.actions.actions']._for_xml_id('sale.action_quotations_with_onboarding')
        action.update(
            views=[(self.env.ref('sale.view_order_form').id, 'form')], view_mode='form',
            context={
                'nodo_quote_entry': True, 'default_partner_id': self.id,
                'default_company_id': (self.company_id or self.env.company).id,
                'default_user_id': self.env.uid,
            },
        )
        return action
