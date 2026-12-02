import hashlib
import json

from lxml import etree
from markupsafe import Markup

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain

from ..services.quote_price import OriginalPricing, SETTINGS, checked_number
from .workflow import (
    APPROVAL, COSTING, COST_GROUPS, OUTPUT_STAGES, SALES, has_role, internal_change,
    require_role, workflow_change,
)


STAGES = [
    ('selection', '待选型'), ('costing', '待核算'), ('approval', '待批准'),
    ('approved', '已批准'), ('sent', '已发出'), ('accepted', '合同'), ('sale', '销售订单'),
]
COST_FIELDS = set(SETTINGS.values()) | {'nodo_cost_line_ids'}
HEADER_FIELDS = {
    'partner_id', 'nodo_quote_contact_id', 'partner_invoice_id', 'partner_shipping_id', 'client_order_ref',
    'commitment_date', 'validity_date', 'date_order', 'pricelist_id',
    'currency_id', 'payment_term_id', 'note', 'fiscal_position_id', 'document_tax_mode',
    'order_line', 'nodo_selection_ids', 'nodo_drawing_ids', 'team_id', 'warehouse_id', 'picking_policy',
}
CLIENT_FIELDS = HEADER_FIELDS | COST_FIELDS | {'nodo_acceptance_note', 'message_main_attachment_id'}
COST_TOTAL_FIELDS = {'margin', 'margin_percent'}


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    @api.model
    def get_view(self, view_id=None, view_type='form', **options):
        result = super().get_view(view_id, view_type, **options)
        if view_type in ('list', 'kanban') and not self.env['sale.report'].has_access('read'):
            arch = etree.fromstring(result['arch'])
            if arch.get('js_class') == f'sale_dashboard_{view_type}':
                del arch.attrib['js_class']
                return {**result, 'arch': etree.tostring(arch, encoding='unicode')}
        if view_type != 'form':
            return result
        lines = self.env['sale.order.line']
        restricted = {name for name in COST_TOTAL_FIELDS | {'purchase_price'}
                      if name in lines._fields and not lines.has_field_access(lines._fields[name], 'read')}
        can_read_invoices = self.env['account.move'].has_access('read')
        can_read_templates = self.env['sale.order.template'].has_access('read')
        if not restricted and can_read_invoices and can_read_templates:
            return result
        # Optional sale_margin fields can occur in a nested product column.
        # Remove unavailable fields before the browser parses the embedded list.
        arch = etree.fromstring(result['arch'])
        for field in arch.xpath(".//field[@name='order_line']//field[@name]"):
            if field.get('name') in restricted:
                field.getparent().remove(field)
        # The optional totals widget invokes sale_margin's computed summary.
        # Ordinary sales retain the public tax totals above it.
        if (margin := self._fields.get('margin')) and not self.has_field_access(margin, 'read'):
            for field in arch.xpath(".//field[@name='extra_total_fields']"):
                field.getparent().remove(field)
        if not can_read_invoices:
            # The accounting journal's readonly expression also uses the invoice counter.
            for node in arch.xpath(".//button[@name='action_view_invoice'] | .//field[@name='journal_id']"):
                node.getparent().remove(node)
        if not can_read_templates:
            for field in arch.xpath(".//field[@name='sale_order_template_id']"):
                field.getparent().remove(field)
        return {**result, 'arch': etree.tostring(arch, encoding='unicode')}

    nodo_contract = fields.Boolean(string='单柜报价', index=True, copy=False, default=lambda self: self._nodo_default_contract())
    nodo_quote_stage = fields.Selection(STAGES, string='报价阶段', default='selection', index=True, copy=False, readonly=True)
    nodo_customer_entity_id = fields.Many2one(related='partner_id.commercial_partner_id')
    nodo_quote_contact_id = fields.Many2one(
        'res.partner', string='报价联系人', check_company=True, copy=False, precompute=True,
        compute='_compute_nodo_quote_contact', store=True, readonly=False,
    )
    nodo_quote_contact_phone = fields.Char(related='nodo_quote_contact_id.phone', compute_sudo=False)
    nodo_quote_customer_prompt = fields.Char(compute='_compute_nodo_quote_customer_prompt')
    nodo_quote_frozen_customer = fields.Text(string='版本客户资料', compute='_compute_nodo_quote_frozen_customer')
    nodo_selection_ids = fields.One2many('sale.order.line', 'order_id', string='单柜选型', copy=False)
    nodo_cost_line_ids = fields.One2many('sale.order.line', 'order_id', string='报价参数', groups=COST_GROUPS, copy=False)
    nodo_drawing_ids = fields.Many2many(
        'ir.attachment', 'nodo_contract_order_drawing_rel', 'order_id', 'attachment_id', string='报价图纸', copy=False,
    )
    nodo_active_version_id = fields.Many2one(
        'nodo.contract.quote.version', string='当前核算版本', groups=COST_GROUPS, check_company=True, copy=False,
    )
    nodo_quote_versions = fields.One2many(
        'nodo.contract.quote.version', 'order_id', string='核算与报价版本', groups=COST_GROUPS, copy=False,
    )
    nodo_version_number = fields.Integer(string='报价版本', copy=False, readonly=True)
    nodo_quote_ready = fields.Boolean(string='已核算', compute='_compute_nodo_quote_ready')
    nodo_can_edit_selection = fields.Boolean(compute='_compute_nodo_editable')
    nodo_can_open_opportunity = fields.Boolean(compute='_compute_nodo_can_open_opportunity')
    nodo_can_edit_costs = fields.Boolean(compute='_compute_nodo_editable')
    nodo_can_record_acceptance = fields.Boolean(compute='_compute_nodo_editable')
    nodo_acceptance_note = fields.Text(string='客户确认凭据', copy=False)
    nodo_carbon_price = fields.Float(string='SECC 碳钢价（元/千克）', groups=COST_GROUPS, digits=(16, 4))
    nodo_galvanized_price = fields.Float(string='SGCC 镀锌板价（元/千克）', groups=COST_GROUPS, digits=(16, 4))
    nodo_stainless_304_price = fields.Float(string='SUS304 价格（元/千克）', groups=COST_GROUPS, digits=(16, 4))
    nodo_stainless_316_price = fields.Float(string='SUS316 价格（元/千克）', groups=COST_GROUPS, digits=(16, 4))
    nodo_waste_factor = fields.Float(string='废料系数', groups=COST_GROUPS, digits=(16, 4))

    @api.model
    def _access_domain(self, operation):
        domain = super()._access_domain(operation)
        if has_role(self.env, COSTING, APPROVAL):
            return domain
        scope = Domain('nodo_contract', '=', False)
        if has_role(self.env, SALES):
            scope |= Domain('user_id', '=', self.env.uid)
        return domain & scope

    @api.model
    def has_field_access(self, field, operation):
        if field.name in COST_TOTAL_FIELDS and has_role(self.env, SALES) and not has_role(self.env, COSTING, APPROVAL):
            return False
        return super().has_field_access(field, operation)

    @api.model
    def check_field_access(self, field, operation):
        if field.name in COST_TOTAL_FIELDS and not self.has_field_access(field, operation):
            raise AccessError('当前岗位无权查看成本与利润。')
        return super().check_field_access(field, operation)

    @api.depends_context('uid', 'lang')
    def _compute_extra_total_fields(self):
        hidden = self if has_role(self.env, SALES) and not has_role(self.env, COSTING, APPROVAL) else self.filtered('nodo_contract')
        super(SaleOrder, self - hidden)._compute_extra_total_fields()
        for order in hidden:
            # An empty JSON list becomes False. Optional sale_margin expects an iterable of groups.
            order.extra_total_fields = [{'sequence': 1, 'name': 'nodo_contract', 'lines': []}]

    @api.depends('nodo_active_version_id')
    def _compute_nodo_quote_ready(self):
        for order in self:
            order.nodo_quote_ready = bool(order.sudo().nodo_active_version_id)

    @api.depends('nodo_contract', 'nodo_quote_stage', 'nodo_customer_feedback')
    @api.depends_context('uid')
    def _compute_nodo_editable(self):
        seller = has_role(self.env, SALES)
        costing = has_role(self.env, COSTING)
        for order in self:
            order.nodo_can_edit_selection = order.nodo_contract and seller and order.nodo_quote_stage == 'selection'
            order.nodo_can_edit_costs = order.nodo_contract and costing and order.nodo_quote_stage == 'costing'
            order.nodo_can_record_acceptance = (
                order.nodo_contract and seller and order.nodo_quote_stage == 'sent' and order.nodo_customer_feedback != 'lost'
            )

    @api.model
    def _nodo_default_contract(self):
        return bool(self.env.context.get('nodo_quote_entry') and has_role(self.env, SALES))

    @api.depends('nodo_contract', 'opportunity_id')
    @api.depends_context('uid', 'company')
    def _compute_nodo_can_open_opportunity(self):
        for order in self:
            order.nodo_can_open_opportunity = bool(
                order.nodo_contract and order.opportunity_id and order.opportunity_id.has_access('read')
            )

    def action_nodo_open_opportunity(self):
        self.ensure_one()
        self.check_access('read')
        lead = self.opportunity_id
        if not self.nodo_contract or not lead:
            raise UserError('这笔报价暂无关联商机。')
        lead.check_access('read')
        return {
            'type': 'ir.actions.act_window', 'name': '来源商机', 'res_model': 'crm.lead',
            'res_id': lead.id, 'views': [(self.env.ref('crm.crm_lead_view_form').id, 'form')], 'target': 'current',
        }

    @api.depends('partner_id')
    def _compute_user_id(self):
        super()._compute_user_id()
        for order in self.filtered(lambda row: row.nodo_contract and not row._origin.id):
            order.user_id = self.env.user

    @api.depends('partner_id', 'nodo_contract')
    def _compute_nodo_quote_contact(self):
        for order in self:
            order.nodo_quote_contact_id = False
            if order.partner_id and order.nodo_contract and order.nodo_quote_stage in (False, 'selection'):
                contacts = order.partner_id._nodo_detail_candidates('contact')
                order.nodo_quote_contact_id = order.partner_id._nodo_default_detail('contact', contacts)

    @api.depends('partner_id')
    def _compute_partner_invoice_id(self):
        super()._compute_partner_invoice_id()
        for order in self.filtered(lambda row: row.nodo_contract and row.partner_id):
            addresses = order.partner_id._nodo_detail_candidates('invoice')
            default = order.partner_id._nodo_default_detail('invoice', addresses)
            order.partner_invoice_id = default or order.partner_id

    @api.depends('partner_id')
    def _compute_partner_shipping_id(self):
        super()._compute_partner_shipping_id()
        for order in self.filtered(lambda row: row.nodo_contract and row.partner_id):
            addresses = order.partner_id._nodo_detail_candidates('delivery')
            default = order.partner_id._nodo_default_detail('delivery', addresses)
            order.partner_shipping_id = default or order.partner_id

    @api.depends('partner_id', 'nodo_quote_contact_id', 'partner_invoice_id', 'partner_shipping_id', 'nodo_quote_stage')
    def _compute_nodo_quote_customer_prompt(self):
        for order in self:
            order.nodo_quote_customer_prompt = False
            if order.nodo_contract and order.partner_id and order.nodo_quote_stage == 'selection':
                to_select = []
                for kind, selected, label in (
                    ('contact', order.nodo_quote_contact_id, '报价联系人'),
                    ('invoice', order.partner_invoice_id, '开票地址'),
                    ('delivery', order.partner_shipping_id, '送货地址'),
                ):
                    candidates = order.partner_id._nodo_detail_candidates(kind)
                    if len(candidates) > 1 and selected not in candidates:
                        to_select.append(label)
                if to_select:
                    order.nodo_quote_customer_prompt = '请确认本单的' + '、'.join(to_select) + '。'

    @api.depends('nodo_quote_stage', 'nodo_active_version_id')
    def _compute_nodo_quote_frozen_customer(self):
        for order in self:
            order.nodo_quote_frozen_customer = False
            if order.nodo_quote_stage in OUTPUT_STAGES:
                document = order.sudo().nodo_active_version_id.customer_document or {}
                details = document.get('customer_details')
                if details:
                    contact = ' · '.join(filter(None, (details['contact'], details['phone'])))
                    order.nodo_quote_frozen_customer = '\n'.join(
                        f'{label}　{value}' for label, value in (
                            ('客户', document.get('buyer')), ('报价联系人', contact),
                            ('开票地址', details['invoice']), ('送货地址', details['delivery']),
                        ) if value
                    )

    @api.constrains('partner_id', 'nodo_quote_contact_id')
    def _check_nodo_quote_contact_customer(self):
        for order in self.filtered('nodo_contract'):
            if not order.partner_id.active:
                raise ValidationError('已归档的客户不能用于新报价。')
            if order.nodo_quote_contact_id and order.nodo_quote_contact_id not in order.partner_id._nodo_detail_candidates('contact'):
                raise ValidationError('报价联系人必须是所选客户的有效联系人。')

    @api.constrains('partner_id', 'partner_invoice_id', 'partner_shipping_id')
    def _check_nodo_quote_address_customer(self):
        for order in self.filtered('nodo_contract'):
            addresses = order.partner_invoice_id | order.partner_shipping_id
            if addresses.filtered(lambda address: address.commercial_partner_id != order.partner_id.commercial_partner_id):
                raise ValidationError('报价地址必须属于所选客户。')

    @api.model
    def default_get(self, field_names):
        managed = self.env.context.get('default_nodo_contract', self._nodo_default_contract())
        if managed and 'quotation_document_ids' in field_names:
            # Optional standard PDF builder defaults require the native
            # salesperson group. Managed quotes use the approved NODO report.
            defaults = super().default_get([name for name in field_names if name != 'quotation_document_ids'])
            defaults['quotation_document_ids'] = []
            return defaults
        return super().default_get(field_names)

    @api.model_create_multi
    def create(self, vals_list):
        default_contract = self.env.context.get('default_nodo_contract', self._nodo_default_contract())
        if not any(vals.get('nodo_contract', default_contract) for vals in vals_list):
            return super().create(vals_list)
        require_role(self.env, SALES)
        allowed = HEADER_FIELDS | {'nodo_contract', 'user_id', 'company_id', 'opportunity_id'}
        portal_defaults = {'require_signature', 'prepayment_percent', 'prepayment_amount'}
        records = self.browse()
        clean = self.with_context({k: v for k, v in self.env.context.items() if not k.startswith('default_')})
        for vals in vals_list:
            if not vals.get('nodo_contract', default_contract):
                records += super().create(vals)
                continue
            # The standard form also sends empty defaults for its hidden tabs.
            # Keep only the draft inputs, and explicitly set the portal defaults.
            if any(value for name, value in vals.items() if name not in allowed | portal_defaults):
                raise AccessError('新建报价只能保存选型草稿。')
            vals = {name: value for name, value in vals.items() if name in allowed}
            company = vals.get('company_id') or self.env.context.get('default_company_id') or clean.env.company.id
            if company not in self.env.companies.ids or (vals.get('user_id') and vals['user_id'] != self.env.uid):
                raise AccessError('只能在有权操作的公司创建本人的报价。')
            prepared = {**vals, 'nodo_contract': True, 'state': 'draft', 'user_id': self.env.uid,
                        'company_id': company, 'require_signature': False, 'prepayment_percent': 0}
            opportunity_id = vals.get('opportunity_id') or self.env.context.get('default_opportunity_id')
            if opportunity_id:
                lead = self.env['crm.lead'].browse(opportunity_id).exists()
                if not lead:
                    raise UserError('来源商机已不可用，请重新打开商机。')
                lead.check_access('read')
                if lead.type != 'opportunity' or not lead.active:
                    raise ValidationError('请从有效商机发起报价。')
                if lead.company_id and lead.company_id.id != company:
                    raise ValidationError('来源商机必须属于当前报价公司。')
                prepared['opportunity_id'] = lead.id
            if 'quotation_document_ids' in self._fields:
                prepared['quotation_document_ids'] = []
            records += super(SaleOrder, clean).create(prepared).with_env(self.env)
        return records

    def write(self, vals):
        if internal_change():
            return super().write(vals)
        if 'nodo_contract' in vals:
            raise AccessError('报价归属由创建入口确定。')
        managed = self.filtered('nodo_contract')
        if not managed or not vals:
            return super().write(vals)
        managed.check_access('write')
        if vals.keys() - CLIENT_FIELDS:
            raise AccessError('请使用报价流程按钮修改阶段与版本。')
        if HEADER_FIELDS & vals.keys():
            managed._nodo_check_selection_edit()
        if COST_FIELDS & vals.keys():
            managed._nodo_check_cost_edit()
        if any(command[0] != Command.UPDATE or command[1] not in managed.order_line.ids
               for command in (vals.get('nodo_cost_line_ids') or [])):
            raise AccessError('核算只能修改原有选型行的系数和运费。')
        if 'nodo_acceptance_note' in vals:
            managed._nodo_lock()
            managed._nodo_check_stage(('sent',), SALES)
        result = super().write(vals)
        if COST_FIELDS & vals.keys():
            managed._nodo_clear_price()
        return result

    def _nodo_check_stage(self, stages, *roles):
        require_role(self.env, *roles)
        self.check_access('write')
        for order in self:
            if order.nodo_customer_feedback == 'lost':
                raise UserError('当前报价已登记失标，跟进已结束。')
            if not order.nodo_contract or order.nodo_quote_stage not in stages:
                raise UserError('当前报价阶段不允许此操作。')
            if order.company_id not in self.env.companies:
                raise AccessError('你无权操作此报价所属公司。')

    def _nodo_check_selection_edit(self):
        if self and not internal_change():
            self._nodo_check_stage(('selection',), SALES)
            self._nodo_lock()
            self._nodo_check_stage(('selection',), SALES)
            if any(self.mapped('locked')):
                raise UserError('当前报价已锁定。')

    def _nodo_check_cost_edit(self):
        if self and not internal_change():
            self._nodo_check_stage(('costing',), COSTING)
            self._nodo_lock()
            self._nodo_check_stage(('costing',), COSTING)

    def copy_data(self, default=None):
        if self.filtered('nodo_contract'):
            raise UserError('请新建单柜报价，重新核算和批准。')
        return super().copy_data(default=default)

    @api.constrains('nodo_drawing_ids')
    def _nodo_check_drawing_links(self):
        for order in self.filtered('nodo_contract'):
            if order.nodo_drawing_ids.filtered(
                lambda attachment: attachment.res_model != 'sale.order' or attachment.res_id != order.id
                or (attachment.company_id and attachment.company_id != order.company_id)
            ):
                raise ValidationError('只能关联从当前报价上传的图纸。')

    def _nodo_lock(self):
        if self:
            fields_to_refresh = ['nodo_quote_stage', 'nodo_customer_feedback', 'state', 'nodo_active_version_id', 'nodo_agreement_id']
            self.flush_recordset(fields_to_refresh)
            self.env.cr.execute(
                'SELECT id FROM sale_order WHERE id IN %s ORDER BY id FOR UPDATE', [tuple(self.ids)],
            )
            self.invalidate_recordset(fields_to_refresh, flush=False)

    def _nodo_write(self, vals):
        with workflow_change():
            return self.sudo().write(vals)

    def _nodo_clear_price(self):
        with workflow_change():
            orders = self.sudo()
            for order in orders.filtered('nodo_active_version_id'):
                order.order_line.filtered(lambda line: not line.display_type).write({
                    'price_unit': 0, 'technical_price_unit': 0, 'discount': 0,
                    'nodo_generated_remark': False,
                })
            orders.write({'nodo_active_version_id': False, 'nodo_version_number': 0})

    def _nodo_overrides(self):
        self.ensure_one()
        result = {}
        for key, name in SETTINGS.items():
            amount = self.sudo()[name]
            if amount and (not checked_number(amount) or amount <= 0):
                raise ValidationError('材料价格及废料系数须为正数。')
            if amount:
                result[key] = amount
        return result

    @api.constrains(*SETTINGS.values())
    def _check_nodo_overrides(self):
        for order in self.filtered('nodo_contract'):
            order._nodo_overrides()

    def _nodo_rows(self):
        self.ensure_one()
        for drawing in self.nodo_quote_drawing_ids:
            candidates = drawing._current_candidates()
            if drawing.recognition_state in ('queued', 'processing') or (
                not drawing.selection_row_hidden and (drawing.state != 'confirmed' if not candidates else
                                                      any(row.review_state != 'confirmed' for row in candidates))
            ):
                raise ValidationError(f'请先完成图纸「{drawing.name}」的产品选型。')
        products = self.order_line.filtered(lambda line: not line.display_type)
        if not products:
            raise ValidationError('请添加至少一条单柜产品明细。')
        if self.currency_id.name != 'CNY':
            raise ValidationError('原计价服务以人民币计价，请选择人民币价目表。')
        return [line._nodo_pricing_row() for line in products.sorted(lambda r: (r.sequence, r.id))]

    def _nodo_fingerprint(self):
        self.ensure_one()
        order = self.sudo().with_context(lang='zh_CN')
        rows = order._nodo_rows()
        for row in rows:
            # The rule calculation date is captured in the raw request. An
            # approved quote must remain reproducible on subsequent days.
            row.pop('date', None)
        payload = {
            'company': order.company_id.id, 'customer': order.partner_id.id,
            'currency': order.currency_id.id, 'pricelist': order.pricelist_id.id,
            'tax_mode': order.document_tax_mode, 'delivery': str(order.commitment_date or ''),
            'reference': order.client_order_ref or '', 'drawings': sorted(order.nodo_drawing_ids.ids),
            'validity': str(order.validity_date or ''), 'terms': order.payment_term_id.id,
            'note': str(order.note or ''), 'overrides': order._nodo_overrides(), 'rows': rows,
            'amounts': [(line.id, line.price_unit, line.discount, line.price_subtotal, line.price_total, sorted(line.tax_ids.ids))
                        for line in order.order_line.sorted('id') if not line.display_type],
        }
        if order.nodo_quote_drawing_ids:
            payload['drawing_review'] = [(drawing.id, drawing.sha256, drawing.recognition_token)
                                         for drawing in order.nodo_quote_drawing_ids]
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()).hexdigest()

    def _nodo_document(self, number):
        self.ensure_one()
        order = self.sudo().with_context(lang='zh_CN')
        lines = [line._nodo_customer_row() for line in order.order_line.sorted(lambda r: (r.sequence, r.id))
                 if not line.display_type]
        tax_included = order.document_tax_mode == 'tax_included'
        total = order.currency_id.round(sum(line['total'] for line in lines))
        if order.currency_id.compare_amounts(total, order.amount_total if tax_included else order.amount_untaxed):
            raise ValidationError('对客明细合计与订单金额不同，请核对税种和舍入规则后重新核算。')
        return {
            'number': order.name,
            'version': number, 'seller': order.company_id.name, 'buyer': order.partner_id.name,
            'date': fields.Datetime.context_timestamp(self, order.date_order).strftime('%Y-%m-%d'),
            'delivery': fields.Datetime.context_timestamp(self, order.commitment_date).strftime('%Y-%m-%d') if order.commitment_date else '',
            'currency': 'CNY', 'tax_included': tax_included,
            'payment_terms': order.payment_term_id.name or '',
            'customer_details': {
                'contact': order.nodo_quote_contact_id.name or '',
                'phone': order.nodo_quote_contact_phone or '',
                'invoice': order.partner_invoice_id.contact_address_inline or '',
                'delivery': order.partner_shipping_id.contact_address_inline or '',
            },
            'lines': lines, 'total': total,
        }

    def _nodo_calculate(self, rows, overrides):
        key = f'nodo_contract.pricing.config.{self.company_id.id}'
        config_path = self.env['ir.config_parameter'].sudo().get_str(key)
        return OriginalPricing(config_path).calculate(rows, overrides)

    def _nodo_valid_price_source(self, result):
        return bool(result.get('response', {}).get('quote_line_id'))

    def action_nodo_submit_costing(self):
        self.ensure_one()
        self._nodo_check_stage(('selection',), SALES)
        self._nodo_lock()
        self._nodo_check_stage(('selection',), SALES)
        self._nodo_rows()
        self._nodo_write({'nodo_quote_stage': 'costing'})
        self._nodo_log_quote_event('submit_costing')
        return True

    def action_nodo_calculate(self):
        self.ensure_one()
        self._nodo_check_stage(('costing',), COSTING)
        fingerprint = self._nodo_fingerprint()
        rows = self.with_context(lang='zh_CN')._nodo_rows()
        results = self._nodo_calculate(rows, self._nodo_overrides())
        self._nodo_lock()
        self._nodo_check_stage(('costing',), COSTING)
        if fingerprint != self._nodo_fingerprint() or set(results) != {row['line'] for row in rows}:
            raise ValidationError('选型或计价条件已经变化，请核对后重新计算。')
        if any(not checked_number(result.get('price_unit')) or result['price_unit'] <= 0
               or not self._nodo_valid_price_source(result) for result in results.values()):
            raise ValidationError('计价未返回完整有效的价格。')
        versions = self.env['nodo.contract.quote.version'].sudo()
        number = (versions.search([('order_id', '=', self.id)], order='number desc', limit=1).number or 0) + 1
        with workflow_change():
            for line in self.sudo().order_line.filtered(lambda item: item.id in results):
                result = results[line.id]
                price = result['price_unit']
                line.write({'price_unit': price, 'technical_price_unit': price, 'discount': 0,
                            'nodo_generated_remark': result.get('remark') or False})
                if ('customer_total' in result
                        and line.currency_id.compare_amounts(line.price_total, result['customer_total'])):
                    raise ValidationError('核算含税金额与订单税额计算不一致，请核对销售税的含税设置。')
        cost_groups = []
        for row in rows:
            values = results[row['line']]['item']['quote_cost_display']['values']
            detail = Markup('').join(Markup('<li>{}：{}</li>').format(label, val if val is not None else '—')
                                     for label, val in values.items())
            cost_groups.append(Markup('<h4>{}</h4><ul>{}</ul>').format(row['name'], detail))
        version = versions.create({
            'order_id': self.id, 'name': f'{self.name} / V{number}', 'number': number,
            'fingerprint': self._nodo_fingerprint(), 'calculated_by': self.env.uid,
            'customer_document': self._nodo_document(number),
            'pricing_data': {str(line_id): result for line_id, result in results.items()},
            'cost_summary': Markup('').join(cost_groups),
        })
        self._nodo_write({'nodo_active_version_id': version.id, 'nodo_version_number': number})
        self._nodo_log_quote_event('calculate', version, occurred_at=version.create_date)
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'type': 'success', 'message': '报价计算完成，报价版本已保存。',
                           'next': {'type': 'ir.actions.client', 'tag': 'reload'}}}

    def _nodo_current_version(self, approved=False):
        self.ensure_one()
        version = self.sudo().nodo_active_version_id
        if not version or version.fingerprint != self._nodo_fingerprint() or (approved and not version.approved_at):
            raise UserError('当前单柜规格或金额缺少有效报价版本，请先核算并完成批准。')
        return version

    def action_nodo_submit_approval(self):
        self.ensure_one()
        self._nodo_check_stage(('costing',), SALES, COSTING)
        self._nodo_lock()
        self._nodo_check_stage(('costing',), SALES, COSTING)
        version = self._nodo_current_version()
        self._nodo_write({'nodo_quote_stage': 'approval'})
        self._nodo_log_quote_event('submit_approval', version)
        return True

    def action_nodo_approve(self):
        self.ensure_one()
        self._nodo_check_stage(('approval',), APPROVAL)
        self._nodo_lock()
        self._nodo_check_stage(('approval',), APPROVAL)
        version = self._nodo_current_version()
        version.write({'approved_by': self.env.uid, 'approved_at': fields.Datetime.now()})
        self._nodo_write({'nodo_quote_stage': 'approved'})
        self._nodo_log_quote_event('approve', version, occurred_at=version.approved_at)
        return True

    def action_nodo_return_selection(self):
        self.ensure_one()
        self.check_access('write')
        self._nodo_lock()
        roles = (SALES, COSTING, APPROVAL) if self.nodo_quote_stage == 'costing' else (APPROVAL,)
        self._nodo_check_stage(('costing', 'approval', 'approved', 'sent', 'accepted'), *roles)
        version = self.sudo().nodo_active_version_id
        agreement = self.nodo_agreement_id
        if agreement:
            agreement.invalidate_recordset(['state'])
            if agreement.state in ('signed', 'confirmed'):
                raise UserError('合同已登记签订，请按已签合同的变更流程处理。')
            agreement._record_step('archived', 'agreement_archived')
        self._nodo_clear_price()
        self._nodo_write({'nodo_quote_stage': 'selection', 'state': 'draft', 'nodo_acceptance_note': False, 'nodo_agreement_id': False})
        self._nodo_log_quote_event('return_selection', version)
        return True

    def action_nodo_mark_sent(self):
        self.ensure_one()
        self._nodo_check_stage(('approved',), SALES)
        self._nodo_lock()
        self._nodo_check_stage(('approved',), SALES)
        version = self._nodo_current_version(approved=True)
        self._nodo_archive_before_send(version)
        version.write({'sent_by': self.env.uid, 'sent_at': fields.Datetime.now()})
        self._nodo_write({'nodo_quote_stage': 'sent', 'state': 'sent'})
        self._nodo_log_quote_event('send', version, occurred_at=version.sent_at)
        return True

    def _nodo_archive_before_send(self, version):
        """Freeze any ready files under the same order lock as the issued revision."""

    def action_nodo_accept(self):
        self.ensure_one()
        self._nodo_check_stage(('sent',), SALES)
        self._nodo_lock()
        self._nodo_check_stage(('sent',), SALES)
        note = (self.nodo_acceptance_note or '').strip()
        if not note:
            raise ValidationError('请填写客户确认依据。')
        version = self._nodo_current_version(approved=True)
        version.write({
            'accepted_by': self.env.uid, 'accepted_at': fields.Datetime.now(), 'acceptance_note': note,
        })
        self._nodo_write({'nodo_quote_stage': 'accepted'})
        self._nodo_log_quote_event('accepted', version, occurred_at=version.accepted_at, note=note)
        self._nodo_create_agreement(version)
        return True

    def action_confirm(self):
        managed = self.filtered('nodo_contract')
        if not managed:
            return super().action_confirm()
        managed._nodo_check_stage(('accepted', 'sale'), APPROVAL)
        managed._nodo_lock()
        managed._nodo_check_stage(('accepted', 'sale'), APPROVAL)
        pending = managed.filtered(lambda order: order.nodo_quote_stage == 'accepted')
        for order in pending:
            version = order._nodo_current_version(approved=True)
            if not version.sent_at or not version.accepted_at:
                raise UserError('请先登记客户接受的报价版本。')
            order.nodo_agreement_id._check_conversion(version)
        standard = self - managed
        result = True
        if standard:
            result = super(SaleOrder, standard).action_confirm()
        if pending:
            with workflow_change():
                result = super(SaleOrder, pending.with_context(send_email=False).sudo()).action_confirm()
                pending.sudo().write({'nodo_quote_stage': 'sale'})
            for order in pending:
                order.nodo_agreement_id._record_step('confirmed', 'order_confirmed', confirmed_by=self.env.uid,
                                                     confirmed_at=fields.Datetime.now())
        return result

    def _nodo_customer_document(self):
        self.ensure_one()
        self.check_access('read')
        require_role(self.env, SALES, COSTING, APPROVAL)
        if not self.nodo_contract or self.nodo_quote_stage not in OUTPUT_STAGES:
            raise UserError('请先批准报价，再生成对客文件。')
        return self._nodo_current_version(approved=True).customer_document

    def action_nodo_quote_pdf(self):
        self._nodo_customer_document()
        return self.env.ref('nodo_contract.action_customer_quote_pdf').report_action(self, config=False)

    def action_nodo_quote_excel(self):
        self._nodo_customer_document()
        return {'type': 'ir.actions.act_url', 'url': f'/nodo/contract/quotes/{self.id}/xlsx', 'target': 'download'}

    def action_quotation_send(self):
        if self.filtered('nodo_contract'):
            raise UserError('请下载已批准的客户报价，发送后在报价上登记。')
        return super().action_quotation_send()

    def action_quotation_sent(self):
        if self.filtered('nodo_contract'):
            raise UserError('请使用 NODO 报价的登记发送按钮。')
        return super().action_quotation_sent()

    def action_preview_sale_order(self):
        if self.filtered('nodo_contract'):
            raise UserError('请使用 NODO 报价的对客文件入口。')
        return super().action_preview_sale_order()

    def _portal_ensure_token(self):
        if self.filtered('nodo_contract'):
            raise UserError('NODO 单柜报价通过已批准的对客文件交付。')
        return super()._portal_ensure_token()

    def _nodo_check_native_report(self):
        self.ensure_one()
        if self.nodo_contract and self.nodo_quote_stage != 'sale':
            raise UserError('请使用已批准的 NODO 客户报价文件。')
        return True
