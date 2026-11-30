from datetime import timedelta
from math import isfinite

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain
from odoo.tools import float_compare, float_is_zero

from odoo.addons.nodo_contract.models.workflow import ADMIN, has_role, internal_change, require_role, workflow_change
from odoo.addons.nodo_contract_draw.models.order_release import REVIEWER
from odoo.addons.nodo_supply.models.purchase_order import PURCHASE_SUPPLIER_DOMAIN, without_other_defaults

from .engineering import can_buy, can_read_handoffs, require_buyer


FOLLOWUP_FIELDS = {'supplier_id', 'lead_days', 'buffer_days', 'needed_on', 'lead_confirmed', 'buyer_id', 'follow_on', 'lead_basis'}
MAPPING_FIELDS = {'product_id', 'supplier_id', 'mapping_basis', 'included_in_id'}
BUYER_FIELDS = FOLLOWUP_FIELDS | MAPPING_FIELDS | {'stock_qty', 'stock_reference', 'disposition'}
PLAN_FIELDS = {'planned_qty', 'plan_basis'}
COMMITMENT_STATES = ('draft', 'sent', 'to approve', 'purchase', 'done')


class EngineeringMaterial(models.Model):
    _name = 'nodo.supply.engineering.material'
    _description = '订单工程物料与采购缺口'
    _check_company_auto = True
    _order = 'kind, id'

    flow_id = fields.Many2one('nodo.supply.engineering', string='交接明细', required=True, readonly=True,
                              ondelete='restrict', check_company=True, index=True)
    company_id = fields.Many2one(related='flow_id.company_id', store=True, index=True)
    engineering_number = fields.Char(related='flow_id.engineering_number', string='当前工程版')
    key = fields.Char(required=True, readonly=True, groups=ADMIN)
    kind = fields.Selection([('buy', '外购辅件'), ('raw', '外购原料')], required=True, readonly=True, string='分类')
    name = fields.Char(string='物料', required=True, readonly=True)
    code = fields.Char(string='工程型号 / 材料', required=True, readonly=True)
    specification = fields.Char(string='工程规格', readonly=True)
    unit = fields.Char(string='单位', required=True, readonly=True)
    review_code = fields.Char(readonly=True, groups=ADMIN)
    bom_qty = fields.Float(string='工程 BOM 用量', digits='Product Unit', readonly=True)
    needed = fields.Boolean(default=True, readonly=True)
    planned_qty = fields.Float(string='原料采购依据数量', digits='Product Unit')
    plan_basis = fields.Text(string='排版或备料依据')
    planned_release_id = fields.Many2one('nodo.draw.order.release', readonly=True, ondelete='restrict', check_company=True, groups=ADMIN)
    plan_version = fields.Char(related='planned_release_id.name', string='原料核定工程版')
    product_id = fields.Many2one('product.product', string='采购物料', check_company=True, ondelete='restrict')
    supplier_id = fields.Many2one('res.partner', string='跟进供应商', check_company=True, ondelete='restrict', domain=list(PURCHASE_SUPPLIER_DOMAIN))
    mapping_basis = fields.Text(string='料号、规格或套件确认依据')
    included_in_id = fields.Many2one('nodo.supply.engineering.material', string='随该套件供货', ondelete='restrict', check_company=True)
    buyer_id = fields.Many2one('res.users', string='采购负责人', check_company=True)
    lead_confirmed = fields.Boolean(string='供应商已确认交期')
    lead_days = fields.Integer(string='到厂周期（自然日）')
    buffer_days = fields.Integer(string='检验与缓冲（自然日）')
    needed_on = fields.Date(string='需求到料日')
    follow_on = fields.Date(string='下次跟进')
    lead_basis = fields.Text(string='询期或资料记录')
    due_on = fields.Date(string='最晚下单日', compute='_compute_lead')
    lead_state = fields.Selection([('future', '按期跟进'), ('urgent', '到期或已超期'), ('pending', '待核交期')],
                                  string='交期状态', compute='_compute_lead')
    stock_qty = fields.Float(string='已分配库存', digits='Product Unit')
    stock_reference = fields.Char(string='仓库分配凭证号')
    disposition = fields.Text(string='旧版物料处置记录')
    purchase_line_ids = fields.One2many('purchase.order.line', 'nodo_engineering_material_id')
    required_qty = fields.Float(string='本版需求', digits='Product Unit', compute='_compute_purchase')
    ordered_qty = fields.Float(string='已订未到', digits='Product Unit', compute='_compute_purchase')
    received_qty = fields.Float(string='已到货', digits='Product Unit', compute='_compute_purchase')
    draft_qty = fields.Float(string='草稿占用', digits='Product Unit', compute='_compute_purchase')
    gap_qty = fields.Float(string='可追加采购量', digits='Product Unit', compute='_compute_purchase')
    status = fields.Char(string='采购状态', compute='_compute_purchase')
    can_draft = fields.Boolean(compute='_compute_purchase')
    can_manage = fields.Boolean(compute='_compute_purchase')
    can_plan = fields.Boolean(compute='_compute_purchase')

    _unique_material = models.Constraint('UNIQUE(flow_id, key)', '该订单明细已有同规格物料需求。')
    _unique_stock = models.Constraint('UNIQUE(company_id, product_id, stock_reference)', '这份仓库分配凭证已用于同款物料需求。')
    _quantities_positive = models.Constraint('CHECK(lead_days >= 0 AND buffer_days >= 0 AND planned_qty >= 0 AND stock_qty >= 0)',
                                             '周期、缓冲和备料数量均须大于或等于零。')

    @api.model
    def _access_domain(self, operation):
        return super()._access_domain(operation) if can_read_handoffs(self.env) else Domain.FALSE

    def _change(self, **values):
        with workflow_change():
            self.sudo().write(values)

    def _unit(self):
        return self.sudo().product_id.uom_id

    def _precision(self):
        return self.env['decimal.precision'].precision_get('Product Unit')

    def _commitments(self):
        return self.sudo().purchase_line_ids.filtered(lambda line: line.order_id.state in COMMITMENT_STATES)

    def _counts(self, exclude_order=None):
        draft, incoming, received = 0.0, 0.0, 0.0
        for line in self._commitments():
            if exclude_order and line.order_id.id == exclude_order.id:
                continue
            if line.order_id.state in ('draft', 'sent', 'to approve'):
                draft += line.product_qty
            else:
                arrived = max(0, min(line.qty_received, line.product_qty))
                received += arrived
                incoming += line.product_qty - arrived
        return draft, incoming, received

    def _required(self):
        record = self.sudo()
        if not record.needed:
            return 0.0
        if record.kind == 'buy':
            return record.bom_qty
        if record.planned_release_id == record.flow_id.current_transfer_id.release_id:
            return record.planned_qty
        return 0.0

    def _matching_issue(self):
        line = self.sudo()
        if not line.product_id or not line.supplier_id or not (line.mapping_basis or '').strip():
            return '待匹配采购物料、供应商和规格依据'
        product = line.product_id
        standard = line.env.ref('uom.product_uom_meter' if line.unit == '米' else 'uom.product_uom_unit')
        unit = line._unit()
        if (not product.active or not product.purchase_ok or not unit.active or not unit._has_common_reference(standard)
                or float_compare(unit.factor, standard.factor, precision_digits=6) != 0):
            return '采购物料、启用状态或单位待核对'
        domain = PURCHASE_SUPPLIER_DOMAIN & Domain(line.env['res.partner']._check_company_domain(line.company_id))
        if not line.supplier_id.filtered_domain(domain):
            return '采购供应商待核对'
        return False

    def _disposition_issue(self):
        if any(line._commitments() and not (line.disposition or '').strip()
               for line in self.sudo().flow_id.material_ids if not line.needed):
            return '存在旧版已请购物料，请先登记处置依据。'
        return False

    def _item_issue(self):
        if not self.needed:
            return '已从新版移除'
        if self.included_in_id:
            kit = self.included_in_id
            if not kit.needed or kit.included_in_id or self._required() > kit._required():
                return '套件与当前需求不一致，请核对供货范围'
            return '随套件供货'
        if not self._required():
            return '待技术核定本版原料用量'
        return self._matching_issue() or self._disposition_issue() or ('待填写需求到料日' if not self.needed_on else False)

    @api.depends('lead_confirmed', 'lead_days', 'buffer_days', 'supplier_id', 'needed_on')
    @api.depends_context('tz')
    def _compute_lead(self):
        today = fields.Date.context_today(self)
        for line in self:
            day = line.needed_on
            if day and line.lead_confirmed and line.supplier_id:
                line.due_on = day - timedelta(days=line.lead_days + line.buffer_days)
                line.lead_state = 'urgent' if line.due_on <= today else 'future'
            else:
                line.due_on = False
                line.lead_state = 'pending'

    @api.depends('flow_id.ledger_revision', 'needed', 'bom_qty', 'planned_qty', 'plan_basis', 'planned_release_id',
                 'product_id', 'supplier_id', 'mapping_basis', 'included_in_id', 'stock_qty', 'disposition',
                 'purchase_line_ids.state', 'purchase_line_ids.product_qty', 'purchase_line_ids.qty_received')
    @api.depends_context('uid')
    def _compute_purchase(self):
        for flow, lines in self.grouped('flow_id').items():
            latest = flow._latest_release()
            gate, _note = flow._gate(latest)
            pending = {check.code for check in latest.sudo().check_ids if check.verdict != 'passed'}
            if latest and latest.state == 'draft':
                signature = latest._design_signature()
                pending |= {check.code for check in latest.sudo().check_ids if check.checked_digest != signature}
            for line in lines:
                record = line.sudo()
                required = record._required()
                draft, incoming, received = record._counts()
                gap = max(0.0, required - record.stock_qty - draft - incoming - received)
                line.required_qty, line.draft_qty = required, draft
                line.ordered_qty, line.received_qty = incoming, received
                line.gap_qty = gap if gate == 'ready' and record.needed and not record.included_in_id else 0.0
                issue = False
                if not record.needed:
                    issue = '已从新版移除'
                elif record.review_code and (not latest or record.review_code in pending):
                    issue = '待工程校核'
                elif gate != 'ready':
                    issue = '可跟进交期 · 待正式交接'
                else:
                    issue = record._item_issue()
                line.status = issue or ('有采购缺口' if gap else '需求已覆盖')
                line.can_manage = can_buy(self.env)
                line.can_plan = record.kind == 'raw' and gate == 'ready' and has_role(self.env, REVIEWER)
                line.can_draft = bool(not issue and not float_is_zero(gap, precision_digits=self._precision()) and can_buy(self.env, 'draft'))

    def write(self, vals):
        if internal_change() or self.env.su:
            return super().write(vals)
        self.check_access('write')
        vendor_fields = vals.keys() & BUYER_FIELDS
        plan_fields = vals.keys() & PLAN_FIELDS
        if vals.keys() - (BUYER_FIELDS | PLAN_FIELDS):
            raise AccessError('工程来源、用量和采购状态由交接流程维护。')
        if vendor_fields:
            require_buyer(self.env)
        if plan_fields:
            require_role(self.env, REVIEWER)
        for line in self.sorted('flow_id'):
            flow = line.flow_id._lock_ledger()
            record = line.sudo()
            record.invalidate_recordset()
            proposed = dict(vals)
            if plan_fields:
                transfer = flow._require_ready()
                qty = proposed.get('planned_qty', record.planned_qty)
                if (record.kind != 'raw' or not record.needed or not isfinite(qty) or qty <= 0 or int(qty) != qty
                        or not (proposed.get('plan_basis', record.plan_basis) or '').strip()):
                    raise ValidationError('请为本版原料填入排版依据和大于零的整张数量。')
                proposed['planned_release_id'] = transfer.release_id.id
            mapping_changed = any(proposed[key] != record[key].id for key in {'product_id', 'supplier_id', 'included_in_id'} & vals.keys())
            if mapping_changed and (record._commitments() or record.stock_qty):
                raise UserError('已有采购关联，先处理原采购单再变更物料、供货方式或供应商。')
            stock = proposed.get('stock_qty', record.stock_qty)
            if (not isfinite(stock) or stock < 0 or (record.unit != '米' and int(stock) != stock)
                    or (stock and not (proposed.get('product_id', record.product_id.id)
                                       and (proposed.get('stock_reference', record.stock_reference) or '').strip()))):
                raise ValidationError('库存抵扣须填写采购物料和仓库已分配本单的数量及凭证号。')
            if 'stock_reference' in proposed:
                proposed['stock_reference'] = (proposed['stock_reference'] or '').strip() or False
            if ('stock_qty' in proposed or 'stock_reference' in proposed) and stock:
                flow._require_ready()
            if 'stock_qty' in proposed and not stock:
                proposed['stock_reference'] = False
            record._change(**proposed)
            kit = record.included_in_id
            if kit and (record.kind != 'buy' or kit.kind != 'buy' or kit.flow_id != flow or kit == record or kit.included_in_id
                        or bool(record.sudo().search_count([('included_in_id', '=', record.id)]))
                        or not (record.mapping_basis or '').strip() or stock):
                raise ValidationError('随套件采购须指定本单中的有效套件、填写供货依据并清空单独库存抵扣。')
        return True

    def action_open_detail(self):
        self.ensure_one()
        self.check_access('read')
        return dict(type='ir.actions.act_window', name=self.name, res_model=self._name, res_id=self.id,
                    views=[(self.env.ref('nodo_supply_draw.view_engineering_material_form').id, 'form')], target='current')

    def action_open_linked_purchases(self):
        self.ensure_one()
        self.check_access('read')
        return dict(self.env['ir.actions.actions']._for_xml_id('nodo_supply.action_purchase_collaboration'),
                    domain=[('id', 'in', self.sudo().purchase_line_ids.order_id.ids)])

    def action_create_purchase_draft(self):
        self.ensure_one()
        require_buyer(self.env, 'draft')
        self.check_access('read')
        flow = self.flow_id._lock_ledger()
        transfer = flow._require_ready()
        line = self.sudo()
        line.invalidate_recordset()
        if issue := line._item_issue():
            raise UserError(issue)
        draft, incoming, received = line._counts()
        difference = line._required() - line.stock_qty - draft - incoming - received
        orders = self.env['purchase.order']
        if float_compare(difference, 0, precision_digits=self._precision()) <= 0:
            raise UserError('本版需求已由库存或原采购记录覆盖，无需新增采购草稿。')
        description = f'{line.name} · {line.code}' + (f' · {line.specification}' if line.specification else '')
        with workflow_change():
            order = without_other_defaults(orders, set()).sudo().with_company(flow.company_id).create(dict(
                company_id=flow.company_id.id, partner_id=line.supplier_id.id, origin=flow.name,
                nodo_technical_user_id=flow.handoff_id.received_by.id, nodo_engineering_source_id=transfer.id,
                order_line=[Command.create(dict(product_id=line.product_id.id, uom_id=line._unit().id,
                                                product_qty=difference, name=description, date_planned=line.needed_on,
                                                nodo_engineering_material_id=line.id))],
            ))
        return order.with_env(self.env)._open_engineering_purchase()
