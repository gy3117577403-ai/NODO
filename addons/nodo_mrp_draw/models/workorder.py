from collections import defaultdict

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from odoo.addons.nodo_contract.models.workflow import ADMIN, has_role, internal_change, workflow_change
from odoo.addons.nodo_contract_draw.models.order_release import ENGINEERING

from .engineering import OPERATOR, PRODUCTION, SCOPES, matches_part_drawing
from .handoff import require_production_role


JOB_STATES = [('missing', '缺料待备'), ('queued', '待前序'), ('ready', '可下达'), ('issued', '已下达'),
              ('running', '加工中'), ('done', '已完工'), ('hold', '改版暂停'), ('retired', '停用已换发')]
MANUFACTURING_FIELDS = {'bom_id', 'product_id', 'product_qty', 'uom_id', 'location_src_id', 'location_dest_id',
                       'move_raw_ids', 'workorder_ids', 'company_id', 'nodo_handoff_id', 'state'}
TASK_FIELDS = {'name', 'workcenter_id', 'operation_id', 'production_id', 'qty_produced', 'qty_producing', 'state'}


class ProductionExecution(models.Model):
    _name = 'nodo.mrp.execution'
    _description = '订单车间工单'
    _check_company_auto = True
    _order = 'id asc'

    handoff_id = fields.Many2one('nodo.mrp.handoff', string='生产批次', required=True, check_company=True, ondelete='restrict', groups=ADMIN)
    company_id = fields.Many2one(related='handoff_id.company_id', store=True, index=True)
    source_id = fields.Many2one('nodo.supply.engineering.version', required=True, check_company=True, ondelete='restrict', groups=ADMIN)
    workorder_id = fields.Many2one('mrp.workorder', required=True, check_company=True, ondelete='restrict', groups=ADMIN, index=True)
    operator_id = fields.Many2one('res.users', string='车间操作工', required=True, check_company=True, ondelete='restrict', index=True)
    name = fields.Char(related='workorder_id.name', string='工序', store=True)
    order_reference = fields.Char(related='source_id.order_reference', string='销售订单')
    quote_reference = fields.Char(related='source_id.quote_reference', string='客户确认报价')
    drawing_number = fields.Char(related='source_id.drawing_number', string='客户图号')
    drawing_revision = fields.Char(related='source_id.drawing_revision', string='客户图版')
    version = fields.Char(related='source_id.name', string='工单工程版', store=True)
    scope = fields.Selection(related='workorder_id.operation_id.nodo_scope', string='工序范围', store=True)
    part_name = fields.Char(related='workorder_id.operation_id.nodo_part_name', string='指定板件', store=True)
    finished_qty = fields.Float(related='workorder_id.qty_produced', string='完成批量（台套）')
    finished_at = fields.Datetime(compute='_compute_finished_at', compute_sudo=True, string='完工时间')
    issued_by = fields.Many2one('res.users', string='下达人', readonly=True)
    issued_at = fields.Datetime(string='下达时间', readonly=True)
    replaced_by_id = fields.Many2one('nodo.mrp.execution', string='新版工单', check_company=True, ondelete='restrict', readonly=True)
    retired_at = fields.Datetime(string='停用时间', readonly=True)
    asset_keys = fields.Json(required=True, groups=ADMIN, readonly=True)
    layout_digest = fields.Char(readonly=True, groups=ADMIN)
    archive_digest = fields.Char(related='source_id.digest', string='来源图包 SHA-256')
    material_facts = fields.Html(string='本工序领料', compute='_compute_progress')
    part_facts = fields.Html(string='本工序自制件', compute='_compute_part_facts')
    block_note = fields.Text(string='执行限制', compute='_compute_progress')
    status = fields.Selection(JOB_STATES, string='车间状态', compute='_compute_progress')
    can_issue = fields.Boolean(compute='_compute_progress')
    can_start = fields.Boolean(compute='_compute_progress')
    can_report = fields.Boolean(compute='_compute_progress')
    can_get_pack = fields.Boolean(compute='_compute_progress')

    _unique_worker_order = models.Constraint('UNIQUE(workorder_id)', '该工单已有锁版和发放记录。')

    def _can_operate(self):
        return has_role(self.env, PRODUCTION) or (has_role(self.env, OPERATOR) and self.operator_id == self.env.user)

    @api.depends('workorder_id.state', 'workorder_id.date_finished')
    def _compute_finished_at(self):
        for job in self:
            job.finished_at = job.workorder_id.date_finished if job.workorder_id.state == 'done' else False

    def _part_rows(self):
        record = self.sudo()
        rows = record.source_id.snapshot or []
        if record.scope == 'part':
            return [row for row in rows if row[0] == record.part_name]
        if record.scope == 'remaining':
            operations = record.workorder_id.production_id.bom_id.operation_ids
            routed = set(operations.filtered(lambda operation: operation.nodo_scope == 'part').mapped('nodo_part_name'))
            drawings = [sheet for sheet in record.source_id.release_id.manifest['drawings'] if sheet['key'] in record.asset_keys]
            return [row for row in rows if row[0] not in routed and any(matches_part_drawing(sheet, row[0]) for sheet in drawings)]
        return []

    @api.depends('source_id', 'workorder_id.state', 'scope', 'part_name')
    def _compute_part_facts(self):
        for job in self:
            rows = job._part_rows()
            job.part_facts = Markup(
                '<table class="table table-sm"><thead><tr><th>零件</th><th>同版图号</th><th>材质</th>'
                '<th>板厚 mm</th><th>单位</th><th>本批数量</th></tr></thead><tbody>{}</tbody></table>'
            ).format(Markup('').join(Markup('<tr>{}</tr>').format(Markup('').join(
                Markup('<td>{}</td>').format(value) for value in row
            )) for row in rows)) if rows else False

    def _physical_available(self, moves, production, location):
        """Return physically usable quantities in each product's base unit."""
        products = moves.product_id
        available = defaultdict(float)
        if not products:
            return available
        quant_domain = [('location_id', '=', location.id), ('product_id', 'in', products.ids), ('owner_id', '=', False)]
        for product, quantity in self.env['stock.quant'].sudo()._read_group(quant_domain, ['product_id'], ['quantity:sum']):
            available[product.id] = quantity
        other_reservations = self.env['stock.move.line'].sudo().search([
            ('location_id', '=', location.id), ('product_id', 'in', products.ids), ('owner_id', '=', False),
            ('state', 'in', ('waiting', 'confirmed', 'partially_available', 'assigned')),
            ('move_id.raw_material_production_id', '!=', production.id),
        ])
        for line in other_reservations:
            available[line.product_id.id] -= line.quantity_product_uom
        current = self.sudo().workorder_id.operation_id
        previous = production.move_raw_ids.filtered(lambda move: move.product_id in products and move.state not in ('done', 'cancel')
                                                    and move.operation_id and (move.operation_id.sequence, move.operation_id.id)
                                                    < (current.sequence, current.id))
        for move in previous:
            available[move.product_id.id] -= move.uom_id._compute_quantity(move.product_uom_qty, move.product_id.uom_id, round=False)
        return available

    def _material_status(self):
        self.ensure_one()
        record = self.sudo()
        workorder = record.workorder_id
        production = workorder.production_id
        location = record.handoff_id.ready_location_id
        moves = production.move_raw_ids.filtered(lambda move: move.operation_id == workorder.operation_id)
        physical = record._physical_available(moves, production, location)
        frozen, required_now = defaultdict(float), defaultdict(float)
        for component in record.handoff_id.frozen_materials or []:
            if component['scope'] == record.scope:
                frozen[component['product'], component['unit']] += component['quantity']
        rows, gaps = [], []
        for move in moves:
            required = move.product_uom_qty
            required_now[move.product_id.id, move.uom_id.id] += required
            reserved = 0.0
            if move.location_id == location:
                if move.state == 'done':
                    reserved = min(required, move.quantity)
                elif move.state not in ('draft', 'cancel'):
                    product = move.product_id
                    usable = product.uom_id._compute_quantity(max(0, physical[product.id]), move.uom_id, round=False)
                    reserved = min(required, move.quantity, usable)
                    physical[product.id] -= move.uom_id._compute_quantity(reserved, product.uom_id, round=False)
            short = max(0, required - reserved)
            rows.append((move.product_id.display_name, f'{required:g}', f'{reserved:g}', f'{short:g}', move.uom_id.name))
            if move.uom_id.compare(short, 0) > 0:
                gaps.append(f'{move.product_id.name} 缺 {short:g} {move.uom_id.name}')
        units = self.env['uom.uom'].sudo()
        if frozen.keys() != required_now.keys() or any(units.browse(unit).compare(required_now[p, unit], amount) != 0
                                                       for (p, unit), amount in frozen.items()):
            gaps.insert(0, '本工序领料与锁定的备料数量不一致。')
        return rows, gaps

    def _drawing_issue(self):
        record = self.sudo()
        if record.replaced_by_id or record.workorder_id.state == 'cancel':
            return f'原工单已停用，请使用 {record.replaced_by_id.version or "现行工程版"} 新工单。'
        return record.handoff_id._revision_issue()

    def _block(self, gaps):
        record = self.sudo()
        if issue := record._drawing_issue():
            return 'hold', issue
        if gaps:
            return 'missing', '\n'.join(gaps)
        active = record.handoff_id.job_ids.filtered(lambda job: not job.replaced_by_id)
        relevant = (active.filtered(lambda job: job.scope != 'assemble') if record.scope == 'assemble'
                    else active.filtered(lambda job: job.scope == 'cut' and job != record))
        if relevant.filtered(lambda job: job.workorder_id.state != 'done'):
            return 'queued', '请先完成已发放的前序工单。'
        return False, False

    @api.depends('handoff_id.supply_id.ledger_revision', 'handoff_id.source_id', 'issued_at', 'replaced_by_id',
                 'workorder_id.state', 'workorder_id.production_id.move_raw_ids.quantity', 'handoff_id.job_ids.workorder_id.state')
    @api.depends_context('uid')
    def _compute_progress(self):
        for job in self:
            record = job.sudo()
            rows, gaps = record._material_status()
            stage, note = record._block(gaps)
            native_state = record.workorder_id.state
            if record.replaced_by_id or native_state == 'cancel':
                stage = 'retired'
            elif native_state == 'done':
                stage, note = 'done', False
            elif not stage:
                stage = 'running' if native_state == 'progress' else 'issued' if record.issued_at else 'ready'
            job.status = stage
            job.block_note = note
            job.can_issue = stage == 'ready' and has_role(self.env, PRODUCTION)
            job.can_start = stage in ('issued', 'running') and job._can_operate()
            job.can_report = stage == 'running' and job._can_operate()
            job.can_get_pack = bool(not record._drawing_issue() and record.asset_keys)
            job.material_facts = Markup(
                '<table class="table table-sm"><thead><tr><th>物料</th><th>需求</th><th>实料预留</th>'
                '<th>缺口</th><th>单位</th></tr></thead><tbody>{}</tbody></table>'
            ).format(Markup('').join(Markup('<tr>{}</tr>').format(Markup('').join(
                Markup('<td>{}</td>').format(value) for value in row
            )) for row in rows)) if rows else False

    def _locked(self):
        self.ensure_one()
        self.check_access('read')
        record = self.sudo()
        if record.company_id not in self.env.companies:
            raise AccessError('请切换至工单所属公司。')
        record.handoff_id._lock()
        record.invalidate_recordset()
        return record

    def _check_execution(self, record):
        if issue := record._drawing_issue():
            raise UserError(issue)
        _rows, gaps = record._material_status()
        stage, message = record._block(gaps)
        if stage:
            raise UserError(message)

    def action_issue(self):
        require_production_role(self.env, PRODUCTION)
        record = self._locked()
        if record.workorder_id.state in ('done', 'cancel'):
            raise UserError('已完工或已停用的工单不能下达。')
        if issue := record._drawing_issue():
            raise UserError(issue)
        record.workorder_id.production_id.action_assign()
        self._check_execution(record)
        if not record.issued_at:
            record.write(dict(issued_by=self.env.uid, issued_at=fields.Datetime.now()))
        return True

    def action_start_work(self):
        record = self._locked()
        if not self._can_operate():
            raise AccessError('只能操作分配给自己的工单。')
        self._check_execution(record)
        if not record.issued_at or record.workorder_id.state in ('done', 'cancel'):
            raise UserError('请先由生产人员下达可开工的工单。')
        with workflow_change():
            record.workorder_id.button_start()
        return True

    def action_report_finished(self):
        record = self._locked()
        if not self._can_operate():
            raise AccessError('只能报工分配给自己的工单。')
        self._check_execution(record)
        if not record.issued_at or record.workorder_id.state != 'progress':
            raise UserError('请先开工再报完工。')
        with workflow_change():
            record.workorder_id.button_finish()
        return True

    def action_open_execution(self):
        self.ensure_one()
        self.check_access('read')
        return dict(self.env['ir.actions.actions']._for_xml_id('nodo_mrp_draw.action_shop_jobs'),
                    res_id=self.id, views=[(self.env.ref('nodo_mrp_draw.view_execution_form').id, 'form')])

    def action_download_pack(self):
        self.ensure_one()
        self.check_access('read')
        if issue := self._drawing_issue():
            raise UserError(issue)
        return {'type': 'ir.actions.act_url', 'url': f'/nodo/production/job/{self.id}/work', 'target': 'download'}

    def action_archive_pack(self):
        self.ensure_one()
        self.check_access('read')
        require_production_role(self.env, PRODUCTION, ENGINEERING)
        return {'type': 'ir.actions.act_url', 'url': f'/nodo/production/job/{self.id}/archive', 'target': 'download'}


class ManufacturingOrder(models.Model):
    _inherit = 'mrp.production'

    nodo_handoff_id = fields.Many2one('nodo.mrp.handoff', string='工程生产交接', check_company=True, ondelete='restrict', copy=False)

    @api.model_create_multi
    def create(self, values):
        if not internal_change() and (any('nodo_handoff_id' in vals for vals in values) or 'default_nodo_handoff_id' in self.env.context):
            raise AccessError('工程制造单由生产交接生成。')
        return super().create(values)

    def write(self, values):
        if not self.env.su and not internal_change() and values.keys() & MANUFACTURING_FIELDS and self.sudo().filtered('nodo_handoff_id'):
            raise UserError('工程制造单的 BOM、数量和工单状态由生产交接维护。')
        return super().write(values)

    def button_plan(self, *args, **kwargs):
        if self.sudo().filtered('nodo_handoff_id'):
            raise UserError('请从生产交接预排工程制造单。')
        return super().button_plan(*args, **kwargs)

    def button_mark_done(self):
        for order in self.filtered('nodo_handoff_id'):
            require_production_role(self.env, PRODUCTION)
            record, _supply = order.nodo_handoff_id._lock()
            active = record.job_ids.filtered(lambda job: not job.replaced_by_id)
            if record._revision_issue() or not active or any(job.workorder_id.state != 'done' for job in active):
                raise UserError('请先完成现行版全部工单。')
            if any(job._material_status()[1] for job in active):
                raise UserError('备料实物或预留已变化，请核对后再提交制造完工。')
        with workflow_change():
            return super().button_mark_done()


class WorkOrder(models.Model):
    _inherit = 'mrp.workorder'

    def _execution_records(self):
        return self.env['nodo.mrp.execution'].sudo().search([('workorder_id', 'in', self.ids)])

    def button_start(self, raise_on_invalid_state=False):
        if internal_change():
            return super().button_start(raise_on_invalid_state=raise_on_invalid_state)
        jobs = self._execution_records()
        for job in jobs.with_env(self.env):
            job.action_start_work()
        return super(WorkOrder, self - jobs.workorder_id.with_env(self.env)).button_start(raise_on_invalid_state=raise_on_invalid_state)

    def button_finish(self):
        if internal_change():
            return super().button_finish()
        jobs = self._execution_records()
        for job in jobs.with_env(self.env):
            job.action_report_finished()
        return super(WorkOrder, self - jobs.workorder_id.with_env(self.env)).button_finish()

    def write(self, values):
        if not internal_change() and not self.env.su and values.keys() & TASK_FIELDS and self._execution_records():
            raise UserError('工程工单的开工、报工和版次由生产交接维护。')
        return super().write(values)

    def action_cancel(self):
        if not internal_change() and self._execution_records():
            raise UserError('请通过生产交接办理工程工单停用。')
        return super().action_cancel()


class Bom(models.Model):
    _inherit = 'mrp.bom'

    nodo_frozen_handoff_id = fields.Many2one('nodo.mrp.handoff', string='锁定生产批次', check_company=True, ondelete='restrict', copy=False)

    def write(self, values):
        if not internal_change() and self.sudo().filtered('nodo_frozen_handoff_id'):
            raise UserError('工程 BOM 已随制造单冻结。')
        return super().write(values)


class BomLine(models.Model):
    _inherit = 'mrp.bom.line'

    @api.model_create_multi
    def create(self, values):
        boms = self.env['mrp.bom'].sudo().browse([row['bom_id'] for row in values if row.get('bom_id')])
        if not internal_change() and boms.filtered('nodo_frozen_handoff_id'):
            raise UserError('工程 BOM 已随制造单冻结。')
        return super().create(values)

    def write(self, values):
        if not internal_change() and self.sudo().bom_id.filtered('nodo_frozen_handoff_id'):
            raise UserError('工程 BOM 已随制造单冻结。')
        return super().write(values)

    def unlink(self):
        if not internal_change() and self.sudo().bom_id.filtered('nodo_frozen_handoff_id'):
            raise UserError('工程 BOM 已随制造单冻结。')
        return super().unlink()


class Operation(models.Model):
    _inherit = 'mrp.routing.workcenter'

    nodo_scope = fields.Selection(SCOPES, string='工程生产范围', copy=True)
    nodo_part_name = fields.Char(string='工程板件名称', copy=True)

    @api.model_create_multi
    def create(self, values):
        boms = self.env['mrp.bom'].sudo().browse([row['bom_id'] for row in values if row.get('bom_id')])
        if not internal_change() and boms.filtered('nodo_frozen_handoff_id'):
            raise UserError('工程工序已随制造单冻结。')
        return super().create(values)

    def write(self, values):
        if not internal_change() and self.sudo().bom_id.filtered('nodo_frozen_handoff_id'):
            raise UserError('工程工序已随制造单冻结。')
        return super().write(values)

    def unlink(self):
        if not internal_change() and self.sudo().bom_id.filtered('nodo_frozen_handoff_id'):
            raise UserError('工程工序已随制造单冻结。')
        return super().unlink()
