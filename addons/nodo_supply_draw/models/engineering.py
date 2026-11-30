from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain

from odoo.addons.nodo_contract.models.workflow import ADMIN, has_role, require_role
from odoo.addons.nodo_contract_draw.models.order_release import ENGINEERING

from .release_bom import preview_items, released_bom


FLOW_STATES = [('tracking', '提前跟进'), ('revision', '改版暂缓'), ('to_transfer', '待移交采购'),
               ('sent', '待采购接收'), ('ready', '已接收')]


def can_buy(env, capability='view'):
    user = env.user
    return env.su or (user._nodo_purchase_companywide() and user._nodo_purchase_permission_values()[capability])


def require_buyer(env, capability='view'):
    if not can_buy(env, capability):
        raise AccessError('需要采购或采购经理的相应权限。')


def can_read_handoffs(env):
    return has_role(env, ENGINEERING) or can_buy(env)


class EngineeringPurchase(models.Model):
    _name = 'nodo.supply.engineering'
    _description = '订单工程采购交接'
    _check_company_auto = True
    _order = 'id desc'

    name = fields.Char(string='交接明细', required=True, readonly=True)
    line_id = fields.Many2one('sale.order.line', required=True, ondelete='restrict', check_company=True, groups=ADMIN)
    company_id = fields.Many2one(related='line_id.company_id', store=True, index=True)
    handoff_id = fields.Many2one('nodo.contract.handoff', required=True, readonly=True, ondelete='restrict',
                                check_company=True, groups=ADMIN)
    order_reference = fields.Char(related='handoff_id.order_reference', string='销售订单', store=True)
    quote_reference = fields.Char(related='handoff_id.quote_reference', string='客户确认报价')
    drawing_number = fields.Char(related='handoff_id.drawing_number', string='客户图号')
    drawing_revision = fields.Char(related='handoff_id.drawing_revision', string='客户图版')
    product_name = fields.Char(related='handoff_id.product_name', string='柜体')
    delivery_date = fields.Datetime(related='handoff_id.delivery_date', string='对客承诺交期')
    material_ids = fields.One2many('nodo.supply.engineering.material', 'flow_id', string='外购与备料')
    transfer_ids = fields.One2many('nodo.supply.engineering.version', 'flow_id', string='版本交接记录')
    current_transfer_id = fields.Many2one('nodo.supply.engineering.version', string='当前采购来源', ondelete='restrict',
                                          readonly=True, check_company=True)
    state = fields.Selection(FLOW_STATES, compute='_compute_gate', string='采购交接状态')
    engineering_number = fields.Char(compute='_compute_gate', string='最新工程版')
    gate_note = fields.Text(compute='_compute_gate', string='采购限制')
    can_receive = fields.Boolean(compute='_compute_gate')
    ledger_revision = fields.Integer(default=0, groups=ADMIN, readonly=True)

    _unique_line = models.Constraint('UNIQUE(line_id)', '该订单明细已有工程采购交接。')

    @api.model
    def _access_domain(self, operation):
        return super()._access_domain(operation) if can_read_handoffs(self.env) else Domain.FALSE

    def _latest_release(self):
        self.ensure_one()
        return self.env['nodo.draw.order.release'].sudo().search([('handoff_id', '=', self.sudo().handoff_id.id)],
                                                               order='revision desc', limit=1)

    def _gate(self, latest):
        flow = self.sudo()
        if flow.handoff_id.state != 'accepted':
            return 'tracking', '技术交接待重新接收，当前可继续跟进交期。'
        if latest.state != 'released':
            state = 'revision' if flow.current_transfer_id else 'tracking'
            message = '工程改版期间暂缓请购和确认采购单。' if state == 'revision' else '工程放行后可移交采购，当前可提前跟进。'
            return state, '\n'.join(filter(None, (message, latest.blockers)))
        transfer = flow.current_transfer_id
        if transfer.release_id != latest:
            return 'to_transfer', '最新工程版已放行，等待技术移交。'
        if not transfer.received_at:
            return 'sent', '请核对本版差异并接收工程交接。'
        return 'ready', False

    @api.depends('handoff_id.state', 'current_transfer_id.received_at', 'ledger_revision')
    @api.depends_context('uid')
    def _compute_gate(self):
        for flow in self:
            latest = flow._latest_release()
            state, note = flow._gate(latest)
            flow.state = state
            flow.gate_note = note
            flow.engineering_number = latest.name
            flow.can_receive = state == 'sent' and can_buy(self.env)

    def _lock_ledger(self):
        self.ensure_one()
        self.check_access('read')
        flow = self.sudo()
        if flow.company_id not in self.env.companies:
            raise AccessError('请切换到订单所属公司。')
        source = flow.handoff_id._check_workflow((ENGINEERING,))
        if source.state != 'accepted':
            raise UserError('请先完成技术接收。')
        flow.invalidate_recordset()
        # Touch the same record on each purchase mutation so that concurrent
        # sessions retry the transaction before using a stale available balance.
        flow.write({'ledger_revision': flow.ledger_revision + 1})
        return flow

    def _require_ready(self):
        current = self._latest_release()
        state, note = self._gate(current)
        if state != 'ready':
            raise UserError(note)
        return self.sudo().current_transfer_id

    def _sync_materials(self, rows):
        self.ensure_one()
        materials = self.env['nodo.supply.engineering.material'].sudo()
        previous = {line.key: line for line in self.sudo().material_ids}
        changes = []
        for row in rows:
            line = previous.pop(row['key'], materials)
            quantity = row['bom_qty']
            if not line or not line.needed:
                changes.append(f"新增 {row['name']}" + (f" · {quantity:g} {row['unit']}" if quantity else ' · 待核采购用量'))
            elif quantity != line.bom_qty:
                changes.append(f"{row['name']} · {line.bom_qty:g} → {quantity:g} {row['unit']}")
            if line:
                line._change(name=row['name'], bom_qty=quantity, needed=True)
            else:
                materials.create(dict(row, flow_id=self.id))
        for line in previous.values():
            if line.needed:
                changes.append(f'移除 {line.name} · 请核对既有采购安排')
                line._change(needed=False, disposition=False)
        return '\n'.join(changes) or '物料规格及 BOM 数量无变化。已关联草稿与采购订单继续计入覆盖量。'

    def _transfer(self, release):
        flow = self._lock_ledger()
        if release != flow._latest_release() or release.state != 'released' or release.handoff_id != flow.handoff_id:
            raise UserError('仅可移交当前已放行的工程版。')
        current = flow.current_transfer_id
        if current.release_id == release:
            return flow
        items, self_made = released_bom(release)
        note = flow._sync_materials(items)
        transfer = self.env['nodo.supply.engineering.version'].sudo().create(dict(
            flow_id=flow.id, release_id=release.id, name=release.name, sent_by=self.env.uid,
            sent_at=fields.Datetime.now(), snapshot=self_made, differences=note,
        ))
        flow.write({'current_transfer_id': transfer.id})
        affected = self.env['purchase.order'].sudo().search([('nodo_engineering_flow_id', '=', flow.id)])
        affected._nodo_clear_review()
        return flow

    def action_receive_transfer(self):
        require_buyer(self.env)
        flow = self._lock_ledger()
        state, _note = flow._gate(flow._latest_release())
        if state == 'ready':
            return True
        if state != 'sent':
            raise UserError('当前工程版尚未移交或已进入改版。')
        flow.current_transfer_id.write(dict(received_by=self.env.uid, received_at=fields.Datetime.now()))
        return True

    def action_read_current_version(self):
        self.ensure_one()
        self.check_access('read')
        if not self.current_transfer_id:
            raise UserError('暂无工程移交记录。')
        return self.current_transfer_id._open()

    def _open(self):
        self.ensure_one()
        self.check_access('read')
        return dict(self.env['ir.actions.actions']._for_xml_id('nodo_supply_draw.action_engineering'),
                    res_id=self.id, views=[(self.env.ref('nodo_supply_draw.view_engineering_form').id, 'form')])


class EngineeringPurchaseVersion(models.Model):
    _name = 'nodo.supply.engineering.version'
    _description = '采购交接的工程版记录'
    _check_company_auto = True
    _order = 'id desc'

    name = fields.Char(string='工程版', required=True, readonly=True)
    flow_id = fields.Many2one('nodo.supply.engineering', required=True, readonly=True, ondelete='restrict', check_company=True, index=True)
    company_id = fields.Many2one(related='flow_id.company_id', store=True, index=True)
    release_id = fields.Many2one('nodo.draw.order.release', required=True, readonly=True, ondelete='restrict',
                                 check_company=True, groups=ADMIN)
    order_reference = fields.Char(related='release_id.order_reference', string='销售订单')
    quote_reference = fields.Char(related='release_id.quote_reference', string='客户确认报价')
    drawing_number = fields.Char(related='release_id.drawing_number', string='客户图号')
    drawing_revision = fields.Char(related='release_id.drawing_revision', string='客户图版')
    digest = fields.Char(related='release_id.archive_digest', string='正式图包 SHA-256')
    sent_by = fields.Many2one('res.users', string='技术移交人', readonly=True)
    sent_at = fields.Datetime(string='移交时间', readonly=True)
    received_by = fields.Many2one('res.users', string='采购接收人', readonly=True)
    received_at = fields.Datetime(string='接收时间', readonly=True)
    differences = fields.Text(string='物料变更', readonly=True)
    snapshot = fields.Json(readonly=True, groups=ADMIN)
    manufacturing = fields.Html(string='自制件', compute='_compute_manufacturing')

    _unique_release = models.Constraint('UNIQUE(release_id)', '该工程版已移交采购。')

    @api.model
    def _access_domain(self, operation):
        return super()._access_domain(operation) if can_read_handoffs(self.env) else Domain.FALSE

    @api.depends('snapshot')
    def _compute_manufacturing(self):
        for version in self:
            version.manufacturing = Markup(
                '<table class="table table-sm"><thead><tr><th>零件</th><th>图号</th><th>材质</th><th>板厚 mm</th>'
                '<th>单位</th><th>订单用量</th></tr></thead><tbody>{}</tbody></table>'
            ).format(Markup('').join(Markup('<tr>{}</tr>').format(Markup('').join(
                Markup('<td>{}</td>').format(value) for value in row
            )) for row in version.sudo().snapshot or []))

    def _open(self):
        self.ensure_one()
        self.check_access('read')
        return dict(type='ir.actions.act_window', name='工程采购来源', res_model=self._name,
                    res_id=self.id, views=[(self.env.ref('nodo_supply_draw.view_engineering_version_form').id, 'form')], target='current')

    def action_open_version(self):
        return self._open()

    def action_download_bom(self):
        self.ensure_one()
        self.check_access('read')
        return {'type': 'ir.actions.act_url', 'url': f'/nodo/supply/engineering/{self.id}/bom', 'target': 'download'}

    def action_open_engineering_version(self):
        self.ensure_one()
        self.check_access('read')
        require_role(self.env, ENGINEERING)
        return self.sudo().release_id.with_env(self.env)._open_release()


class Handoff(models.Model):
    _inherit = 'nodo.contract.handoff'

    def _supply_followup(self):
        source = self.sudo()
        flows = self.env['nodo.supply.engineering'].sudo()
        flow = flows.search([('line_id', '=', source.line_id.id)], limit=1)
        if not flow:
            flow = flows.create(dict(line_id=source.line_id.id, name=source.name, handoff_id=source.id))
            flow._sync_materials(preview_items(source.packet))
        elif flow.handoff_id != source:
            flow.write(dict(handoff_id=source.id, name=source.name, ledger_revision=flow.ledger_revision + 1))
        return flow.with_env(self.env)

    def action_receive(self):
        result = super().action_receive()
        self._supply_followup()
        return result

    def action_open_purchase_followup(self):
        record = self._check_workflow((ENGINEERING,))
        if record.state != 'accepted':
            raise UserError('请先完成技术接收。')
        return self._supply_followup()._open()

    def _open_engineering_release(self, next_revision=False):
        action = super()._open_engineering_release(next_revision=next_revision)
        for flow in self.env['nodo.supply.engineering'].sudo().search([('handoff_id', '=', self.id)]):
            flow.write({'ledger_revision': flow.ledger_revision + 1})
        return action


class DrawingRelease(models.Model):
    _inherit = 'nodo.draw.order.release'

    def action_approve_release(self):
        result = super().action_approve_release()
        for flow in self.env['nodo.supply.engineering'].sudo().search([('handoff_id', '=', self.handoff_id.id)]):
            flow.write({'ledger_revision': flow.ledger_revision + 1})
        return result

    def action_transfer_purchase(self):
        release = self.sudo()
        source = self._source()
        if release.state != 'released':
            raise UserError('工程版完成放行后才能移交采购。')
        flow = source.with_env(self.env)._supply_followup()
        return flow._transfer(release).with_env(self.env)._open()
