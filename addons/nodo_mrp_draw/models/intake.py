from odoo import fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from odoo.addons.nodo_contract.models.workflow import ADMIN, internal_change, workflow_change
from odoo.addons.nodo_contract_draw.models.order_release import REVIEWER

from .engineering import QUALITY
from .handoff import require_production_role


class ProductionIntake(models.Model):
    _name = 'nodo.mrp.intake'
    _description = '生产来料检验'
    _check_company_auto = True
    _order = 'id desc'

    handoff_id = fields.Many2one('nodo.mrp.handoff', string='生产批次', required=True, check_company=True, ondelete='restrict')
    company_id = fields.Many2one(related='handoff_id.company_id', store=True, index=True)
    line_id = fields.Many2one('stock.move.line', required=True, check_company=True, ondelete='restrict', groups=ADMIN)
    picking_id = fields.Many2one(related='line_id.picking_id', string='原收货单', store=True, index=True)
    name = fields.Char(related='picking_id.name', string='收货单', store=True)
    product_id = fields.Many2one(related='line_id.product_id', string='来料')
    lot_name = fields.Char(related='line_id.lot_id.name', string='批号')
    quantity = fields.Float(string='实收量', required=True, readonly=True)
    uom_id = fields.Many2one('uom.uom', string='实收单位', required=True, readonly=True, ondelete='restrict')
    received_at = fields.Datetime(related='picking_id.date_done', string='收货时间')
    state = fields.Selection([('pending', '待检'), ('passed', '合格已入备料位'), ('failed', '不合格隔离')],
                             string='来料状态', default='pending', required=True, readonly=True)
    checked_by = fields.Many2one('res.users', string='判定人', readonly=True)
    checked_at = fields.Datetime(string='判定时间', readonly=True)
    release_move_id = fields.Many2one('stock.move', string='合格转入记录', readonly=True, check_company=True,
                                      ondelete='restrict', groups=ADMIN)

    _one_receipt_line = models.Constraint('UNIQUE(line_id)', '该收料明细已有检验记录。')

    def _review(self):
        self.ensure_one()
        self.check_access('read')
        require_production_role(self.env, QUALITY, REVIEWER)
        if self.company_id not in self.env.companies:
            raise AccessError('请切换到收货所属公司。')
        record = self.sudo()
        record.handoff_id._lock()
        record.invalidate_recordset()
        if record.state != 'pending':
            raise UserError('该批次已判定，请查看收货记录。')
        return record

    def action_accept_quality(self):
        record = self._review()
        source = record.line_id
        handoff = record.handoff_id
        if source.state != 'done' or source.location_dest_id != handoff.intake_location_id:
            raise ValidationError('实收记录与本批次待检料位不一致。')
        move = self.env['stock.move'].sudo().with_company(handoff.company_id).create(dict(
            product_id=source.product_id.id, product_uom_qty=record.quantity, uom_id=record.uom_id.id,
            company_id=handoff.company_id.id, location_id=handoff.intake_location_id.id,
            location_dest_id=handoff.ready_location_id.id, origin=source.picking_id.name))
        move._action_confirm(merge=False)
        quantity = record.uom_id._compute_quantity(record.quantity, source.product_id.uom_id)
        if not move.move_line_ids:
            move._update_reserved_quantity(quantity, handoff.intake_location_id, lot_id=source.lot_id,
                                           package_id=source.result_package_id, owner_id=source.owner_id, strict=True)
        if (record.uom_id.compare(move.quantity, record.quantity) != 0 or any(
                row.lot_id != source.lot_id or row.package_id != source.result_package_id or row.owner_id != source.owner_id
                for row in move.move_line_ids)):
            raise UserError('待检料位的同批数量不足，请核对库存及收货批次。')
        move.picked = True
        with workflow_change():
            move._action_done()
        record.write(dict(state='passed', checked_by=self.env.uid, checked_at=fields.Datetime.now(), release_move_id=move.id))
        handoff.production_id.action_assign()
        return True

    def action_reject_quality(self):
        record = self._review()
        record.write(dict(state='failed', checked_by=self.env.uid, checked_at=fields.Datetime.now()))
        return True

    def action_open_intake(self):
        self.ensure_one()
        self.check_access('read')
        return dict(self.env['ir.actions.actions']._for_xml_id('nodo_mrp_draw.action_intake'), res_id=self.id,
                    views=[(self.env.ref('nodo_mrp_draw.view_intake_form').id, 'form')])


class PurchaseReceipt(models.Model):
    _inherit = 'stock.picking'

    def _action_done(self):
        to_check = {}
        handoffs = self.env['nodo.mrp.handoff'].sudo()
        for picking in self.filtered(lambda row: row.picking_type_id.code == 'incoming' and row.state not in ('done', 'cancel')):
            receipt = picking.sudo()
            moves = receipt.move_ids.filtered(lambda row: row.state not in ('done', 'cancel'))
            sources = moves.purchase_line_id.order_id.nodo_engineering_flow_id
            batches = handoffs.search([('supply_id', 'in', sources.ids), ('intake_location_id', '!=', False)]) if sources else handoffs
            if not batches:
                continue
            if (len(batches) != 1 or len(sources) != 1 or any(not move.purchase_line_id.nodo_engineering_material_id for move in moves)
                    or receipt.picking_type_id.warehouse_id != batches.warehouse_id
                    or any(move.location_dest_id not in (batches.warehouse_id.lot_stock_id, batches.intake_location_id) for move in moves)
                    or moves.move_dest_ids):
                raise UserError('请按生产批次独立收货。当前生产交接使用单步到厂收货。')
            batches._lock()
            target = batches.intake_location_id
            receipt.location_dest_id = target
            moves.write({'location_dest_id': target.id})
            moves.move_line_ids.write({'location_dest_id': target.id})
            to_check[picking.id] = batches
        result = super()._action_done()
        intakes = self.env['nodo.mrp.intake'].sudo()
        for picking in self.sudo():
            batch = to_check.get(picking.id)
            if batch:
                lines = picking.move_line_ids.filtered(lambda row: row.state == 'done' and row.quantity > 0
                                                       and row.location_dest_id == batch.intake_location_id)
                intakes.create([dict(handoff_id=batch.id, line_id=line.id, quantity=line.quantity, uom_id=line.uom_id.id) for line in lines])
        return result


class ProductionStockMove(models.Model):
    _inherit = 'stock.move'

    def _action_done(self, cancel_backorder=False):
        if self and not internal_change():
            moves = self.sudo()
            outgoing = (moves.location_id | moves.move_line_ids.location_id).filtered(lambda location: location.usage == 'internal')
            if outgoing and self.env['nodo.mrp.handoff'].sudo().search_count([('intake_location_id', 'in', outgoing.ids)], limit=1):
                raise UserError('待检料位的物料须从来料检验放行，请核对对应收货单。')
        return super()._action_done(cancel_backorder=cancel_backorder)
