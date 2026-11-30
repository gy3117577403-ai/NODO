from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare

from odoo.addons.nodo_contract.models.workflow import internal_change, workflow_change

from .engineering import require_buyer


SOURCE_FIELDS = {'nodo_engineering_source_id', 'nodo_engineering_review_version_id'}
LINK = 'nodo_engineering_material_id'
ENGINEERING_LINE_FIELDS = {LINK, 'product_id', 'product_qty', 'uom_id', 'name', 'order_id', 'display_type'}


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    nodo_engineering_source_id = fields.Many2one('nodo.supply.engineering.version', string='采购来源工程版',
                                                check_company=True, readonly=True, copy=False, ondelete='restrict', index=True)
    nodo_engineering_flow_id = fields.Many2one(related='nodo_engineering_source_id.flow_id', store=True, index=True)
    nodo_engineering_review_version_id = fields.Many2one('nodo.supply.engineering.version', string='采购规格核对版',
                                                        check_company=True, readonly=True, copy=False, ondelete='restrict')
    nodo_origin_sale = fields.Char(related='nodo_engineering_source_id.order_reference', string='来源销售订单')
    nodo_origin_quote = fields.Char(related='nodo_engineering_source_id.quote_reference', string='客户确认报价')
    nodo_origin_drawing = fields.Char(string='客户原图', compute='_compute_engineering_drawing')
    nodo_origin_version = fields.Char(related='nodo_engineering_source_id.name', string='来源工程版')
    nodo_reviewed_version = fields.Char(related='nodo_engineering_review_version_id.name', string='规格核对工程版')

    @api.depends('nodo_engineering_source_id.drawing_number', 'nodo_engineering_source_id.drawing_revision')
    def _compute_engineering_drawing(self):
        for purchase in self:
            origin = purchase.nodo_engineering_source_id.sudo()
            purchase.nodo_origin_drawing = ' / '.join(filter(None, (origin.drawing_number, origin.drawing_revision)))

    @api.model_create_multi
    def create(self, vals_list):
        if not internal_change() and (any(key in values for values in vals_list for key in SOURCE_FIELDS)
                                     or any(f'default_{key}' in self.env.context for key in SOURCE_FIELDS)):
            raise AccessError('工程采购来源由正式交接生成。')
        return super().create(vals_list)

    def write(self, vals):
        if not internal_change():
            if vals.keys() & SOURCE_FIELDS:
                raise AccessError('工程采购来源和复核版本由交接流程维护。')
            if vals.keys() & {'partner_id', 'company_id', 'origin'} and self.sudo().filtered('nodo_engineering_source_id'):
                raise UserError('工程采购单的供应商和来源由已确认的物料需求带入。')
            if not self.env.su and vals.get('state') in ('to approve', 'purchase') and self.sudo().filtered('nodo_engineering_source_id'):
                raise UserError('请使用采购确认动作，以核对工程版、规格及需求数量。')
        return super().write(vals)

    def unlink(self):
        if self.sudo().filtered('nodo_engineering_source_id'):
            raise UserError('工程采购单须保留来源记录，请使用取消操作。')
        return super().unlink()

    def copy(self, default=None):
        if self.sudo().filtered('nodo_engineering_source_id'):
            raise UserError('请从工程采购需求按缺口追加。')
        return super().copy(default)

    def _open_engineering_purchase(self):
        self.ensure_one()
        self.check_access('read')
        action = self.env['ir.actions.actions']._for_xml_id('nodo_supply.action_purchase_collaboration')
        return dict(action, res_id=self.id, views=[(self.env.ref('nodo_supply.purchase_collaboration_form').id, 'form')])

    def action_engineering_purchase_source(self):
        self.ensure_one()
        self.check_access('read')
        if not self.nodo_engineering_source_id:
            raise UserError('此单暂无工程采购来源。')
        return self.nodo_engineering_source_id._open()

    def _engineering_purchase_check(self, need_review):
        self.ensure_one()
        flow = self.nodo_engineering_flow_id._lock_ledger()
        current = flow._require_ready()
        if need_review and (not self.nodo_reviewed_at or self.sudo().nodo_engineering_review_version_id != current):
            raise UserError('请先由负责技术人员按现行工程版核对采购规格。')
        for po_line in self.sudo().order_line:
            material = po_line.nodo_engineering_material_id
            if not material or material.flow_id != flow or material._item_issue():
                raise UserError('本采购单有待处理或已替代的物料，请核对工程采购交接。')
            if (material.product_id != po_line.product_id or po_line.uom_id != material._unit()
                    or self.partner_id != material.supplier_id):
                raise UserError('采购物料、单位或供应商与工程交接不一致。')
            covered = material.stock_qty + sum(material._counts(exclude_order=self))
            if float_compare(po_line.product_qty + covered, material._required(), precision_digits=material._precision()) > 0:
                raise UserError('已有关联采购或库存抵扣，当前数量超过本版需求，请核对差额。')
        return current

    def action_nodo_review_specs(self):
        self.ensure_one()
        if not self.nodo_engineering_source_id:
            return super().action_nodo_review_specs()
        self._nodo_require_purchase_action('review', '你没有技术核对权限。')
        version = self._engineering_purchase_check(need_review=False)
        result = super().action_nodo_review_specs()
        with workflow_change():
            self.sudo().write({'nodo_engineering_review_version_id': version.id})
        return result

    def _check_confirm_engineering_purchase(self):
        linked = self.filtered(lambda order: order.nodo_engineering_source_id and order.state in ('draft', 'sent', 'to approve'))
        if linked:
            linked._nodo_require_purchase_action('confirm', '你没有最终确认采购单的权限。')
        for order in linked.sorted('nodo_engineering_flow_id'):
            order._engineering_purchase_check(need_review=True)

    def button_confirm(self):
        self._check_confirm_engineering_purchase()
        return super().button_confirm()

    def button_approve(self, force=False):
        self._check_confirm_engineering_purchase()
        return super().button_approve(force=force)

    def action_cancel_engineering_draft(self):
        self.ensure_one()
        require_buyer(self.env, 'draft')
        self.check_access('read')
        if not self.nodo_engineering_source_id or self.state not in ('draft', 'sent', 'to approve'):
            raise UserError('仅可取消未确认的工程采购草稿。')
        self.nodo_engineering_flow_id._lock_ledger()
        return self.sudo().button_cancel()


class PurchaseOrderLine(models.Model):
    _inherit = 'purchase.order.line'

    nodo_engineering_material_id = fields.Many2one('nodo.supply.engineering.material', string='采购需求来源',
                                                  check_company=True, readonly=True, copy=False, ondelete='restrict', index=True)

    _unique_material_in_purchase = models.Constraint('UNIQUE(order_id, nodo_engineering_material_id)',
                                                     '同一采购单已有该工程需求。')

    @api.model_create_multi
    def create(self, vals_list):
        if not internal_change():
            if any(LINK in values for values in vals_list) or f'default_{LINK}' in self.env.context:
                raise AccessError('工程需求关联由生成采购草稿动作维护。')
            orders = self.env['purchase.order'].sudo().browse({values.get('order_id') or self.env.context.get('default_order_id')
                                                              for values in vals_list} - {False, None})
            if orders.filtered('nodo_engineering_source_id'):
                raise UserError('请从工程交接按缺口追加采购。')
        return super().create(vals_list)

    def write(self, vals):
        if not internal_change() and (LINK in vals or (vals.keys() & ENGINEERING_LINE_FIELDS and self.sudo().filtered(LINK))):
            raise UserError('工程明细的型号和数量由已确认的需求生成，请按缺口追加。')
        return super().write(vals)

    def unlink(self):
        if self.sudo().filtered(LINK):
            raise UserError('请取消工程采购草稿，保留采购来源记录。')
        return super().unlink()
