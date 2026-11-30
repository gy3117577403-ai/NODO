from collections import defaultdict

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from odoo.addons.nodo_contract.models.workflow import ADMIN, has_role, internal_change, workflow_change
from odoo.addons.nodo_contract.services.drawing_reader import inspect_file
from odoo.addons.nodo_contract_draw.models.order_release import ENGINEERING, REVIEWER
from odoo.addons.nodo_contract_draw.models.release_artifacts import digest, json_bytes
from odoo.addons.nodo_supply_draw.models.release_bom import released_bom

from .engineering import OPERATOR, PRODUCTION, moved_mount_holes, operation_artifacts, prepared_materials, validate_template


def require_production_role(env, *roles):
    if not has_role(env, *roles):
        raise AccessError('当前岗位无权执行生产交接操作。')


class ProductionHandoff(models.Model):
    _name = 'nodo.mrp.handoff'
    _description = '订单生产交接'
    _check_company_auto = True
    _order = 'id desc'

    name = fields.Char(string='生产批次', required=True, readonly=True)
    supply_id = fields.Many2one('nodo.supply.engineering', required=True, ondelete='restrict', check_company=True, groups=ADMIN)
    company_id = fields.Many2one(related='supply_id.company_id', store=True, index=True)
    source_id = fields.Many2one('nodo.supply.engineering.version', required=True, ondelete='restrict', check_company=True, groups=ADMIN)
    order_reference = fields.Char(related='source_id.order_reference', string='销售订单', store=True)
    quote_reference = fields.Char(related='source_id.quote_reference', string='客户确认报价')
    drawing_revision = fields.Char(related='source_id.drawing_revision', string='客户图版')
    version = fields.Char(related='source_id.name', string='已接收工程版')
    latest_version = fields.Char(compute='_compute_controls', string='最新工程版')
    warehouse_id = fields.Many2one('stock.warehouse', string='备料仓库', check_company=True, ondelete='restrict')
    template_id = fields.Many2one('mrp.bom', string='工序模板', check_company=True, ondelete='restrict',
                                 groups=f'{PRODUCTION},{ADMIN}')
    template_name = fields.Char(related='template_id.display_name', string='工序模板名称', groups='')
    operator_id = fields.Many2one('res.users', string='车间操作工', check_company=True)
    intake_location_id = fields.Many2one('stock.location', string='待检料位', readonly=True, ondelete='restrict',
                                        check_company=True, index=True)
    ready_location_id = fields.Many2one('stock.location', string='合格备料位', readonly=True, ondelete='restrict', check_company=True)
    layout_pdf = fields.Binary(string='板坯排版图 PDF', attachment=False)
    layout_note = fields.Text(string='排版及后加工依据')
    reviewed_by = fields.Many2one('res.users', string='工艺核定人', readonly=True)
    reviewed_at = fields.Datetime(string='核定时间', readonly=True)
    approved_digest = fields.Char(groups=ADMIN, copy=False)
    frozen_materials = fields.Json(groups=ADMIN, copy=False)
    production_id = fields.Many2one('mrp.production', string='制造单', readonly=True, ondelete='restrict', check_company=True,
                                    groups=f'{PRODUCTION},{ADMIN}')
    production_name = fields.Char(related='production_id.name', string='制造单号', groups='')
    job_ids = fields.One2many('nodo.mrp.execution', 'handoff_id', string='工单发放')
    intake_ids = fields.One2many('nodo.mrp.intake', 'handoff_id', string='分批收货与检验')
    planned_on = fields.Datetime(string='拟开工时间')
    planned_at = fields.Datetime(string='最近预排时间', readonly=True)
    change_basis = fields.Text(string='改版处置依据', copy=False)
    change_note = fields.Text(string='上次改版结果', readonly=True)
    stage = fields.Selection([('draft', '待接收'), ('setup', '待核工艺'), ('active', '工单已生成'), ('revision', '改版暂停')],
                             compute='_compute_controls', string='交接状态')
    gate_note = fields.Char(compute='_compute_controls', string='执行限制')
    has_production = fields.Boolean(compute='_compute_controls')
    can_reissue = fields.Boolean(compute='_compute_controls')

    _one_order_batch = models.Constraint('UNIQUE(supply_id)', '该订单明细已有生产批次。')

    def _change(self, **values):
        with workflow_change():
            self.sudo().write(values)

    def _lock(self):
        self.ensure_one()
        self.check_access('read')
        if self.company_id not in self.env.companies:
            raise AccessError('请切换到制造单所属公司。')
        record = self.sudo()
        supply = record.supply_id._lock_ledger()
        record.invalidate_recordset()
        return record, supply

    def _latest(self):
        return self.sudo().supply_id._latest_release()

    def _revision_issue(self):
        record = self.sudo()
        latest = record._latest()
        if not latest or latest.state != 'released' or latest != record.source_id.release_id:
            return '工程改版或尚未接收现行放行版，车间执行暂缓。'
        status, _note = record.supply_id._gate(latest)
        if status != 'ready':
            return '现行工程版待采购交接接收，车间执行暂缓。'
        return False

    @api.depends('supply_id.ledger_revision', 'source_id', 'intake_location_id', 'production_id')
    @api.depends_context('uid')
    def _compute_controls(self):
        for handoff in self:
            record = handoff.sudo()
            latest = record._latest()
            issue = record._revision_issue()
            handoff.latest_version = latest.name
            handoff.gate_note = issue
            handoff.has_production = bool(record.production_id)
            handoff.stage = ('revision' if issue else 'active' if record.production_id
                             else 'setup' if record.intake_location_id else 'draft')
            handoff.can_reissue = bool(record.production_id and issue and latest.state == 'released'
                                       and record.supply_id._gate(latest)[0] == 'ready' and has_role(self.env, REVIEWER))

    def write(self, values):
        if internal_change() or self.env.su:
            return super().write(values)
        self.check_access('write')
        scheduling = {'warehouse_id', 'template_id', 'operator_id', 'planned_on'}
        engineering = {'layout_pdf', 'layout_note', 'change_basis'}
        if values.keys() - (scheduling | engineering):
            raise AccessError('生产来源、放行和工单由交接流程维护。')
        if values.keys() & scheduling:
            require_production_role(self.env, PRODUCTION)
        if values.keys() & engineering:
            require_production_role(self.env, REVIEWER)
        for handoff in self.sorted('id'):
            record, _supply = handoff._lock()
            proposed = dict(values)
            process_fields = {'template_id', 'operator_id', 'layout_pdf', 'layout_note'}
            if record.production_id and process_fields & values.keys():
                raise UserError('制造单已生成，工艺和排版随生产批次归档。')
            if 'warehouse_id' in values and record.intake_location_id and values['warehouse_id'] != record.warehouse_id.id:
                raise UserError('已创建该批次的待检及备料位。')
            if process_fields & values.keys():
                proposed.update(reviewed_by=False, reviewed_at=False, approved_digest=False)
            record._change(**proposed)
        return True

    def action_accept(self):
        require_production_role(self.env, PRODUCTION)
        record, supply = self._lock()
        source = supply._require_ready()
        if record.intake_location_id:
            return True
        warehouse = record.warehouse_id
        if not warehouse or not warehouse.manu_type_id:
            raise UserError('请选择有制造作业类型的仓库。')
        storage = self.env['stock.location'].sudo().with_company(record.company_id)
        locations = storage.create([dict(name=f'{record.name} · {label}', location_id=warehouse.view_location_id.id,
                                         company_id=record.company_id.id, usage='internal') for label in ('待检', '合格备料')])
        record._change(source_id=source.id, intake_location_id=locations[0].id, ready_location_id=locations[1].id)
        return True

    def _process(self, supply, source):
        self.ensure_one()
        if not self.ready_location_id or not self.template_id or not self.operator_id:
            raise UserError('请先接收生产批次并指定工序模板和操作工。')
        operator = self.operator_id
        if not operator.active or not operator.has_group(OPERATOR) or self.company_id not in operator.company_ids:
            raise ValidationError('请选择本公司有车间操作权限的在岗操作工。')
        product = supply.line_id.product_id
        template = self.template_id
        if (not template.active or template.product_tmpl_id != product.product_tmpl_id
                or (template.product_id and template.product_id != product)):
            raise ValidationError('所选工序模板与订单产品不一致。')
        if not self.layout_pdf or not (self.layout_note or '').strip():
            raise ValidationError('请上传板坯排版图，并说明后加工孔的工序归属。')
        inspect_file('生产排版图.pdf', self.layout_pdf.content)
        materials = prepared_materials(supply)
        release = source.release_id
        _, parts = released_bom(release)
        operations, named = validate_template(template, parts)
        route = [dict(name=operation.name, workcenter_id=operation.workcenter_id.id, sequence=operation.sequence,
                      time_cycle_manual=operation.time_cycle_manual, nodo_scope=operation.nodo_scope,
                      nodo_part_name=operation.nodo_part_name or False) for operation in operations]
        signatures = [operation_artifacts(release, operation, parts, named) for operation in operations]
        signature = digest(json_bytes(dict(version=release.archive_digest, layout=digest(self.layout_pdf.content),
                                           materials=materials, route=route, files=signatures, note=self.layout_note)))
        return product, materials, route, signatures, signature

    def action_review_process(self):
        require_production_role(self.env, REVIEWER)
        record, supply = self._lock()
        source = supply._require_ready()
        if record.production_id:
            raise UserError('本批已备份工艺，改版请走工单换发。')
        _product, _materials, _route, _files, signature = record._process(supply, source)
        record._change(source_id=source.id, approved_digest=signature, reviewed_by=self.env.uid, reviewed_at=fields.Datetime.now())
        return True

    def action_create_manufacturing(self):
        require_production_role(self.env, PRODUCTION)
        record, supply = self._lock()
        if record.production_id:
            return True
        source = supply._require_ready()
        product, materials, route, keys, signature = record._process(supply, source)
        if record.approved_digest != signature or not record.reviewed_by:
            raise UserError('请由技术负责人确认当前工程版的工序、排版和备料清单。')
        company = record.company_id
        quantity = source.release_id.handoff_id.quantity
        build_env = record.with_company(company).env
        with workflow_change():
            bom = build_env['mrp.bom'].create(dict(company_id=company.id, product_tmpl_id=product.product_tmpl_id.id,
                product_id=product.id, product_qty=quantity, uom_id=product.uom_id.id, active=False,
                code=f'{record.name} / {source.name}', nodo_frozen_handoff_id=record.id,
                operation_ids=[Command.create(values) for values in route]))
            operations = bom.with_context(active_test=False).operation_ids.sorted(lambda op: (op.sequence, op.id))
            by_scope = {op.nodo_scope: op.id for op in operations}
            grouped = defaultdict(float)
            for row in materials:
                grouped[row['product'], row['unit'], row['scope']] += row['quantity']
            build_env['mrp.bom.line'].create([dict(bom_id=bom.id, product_id=product_id, uom_id=unit, product_qty=amount,
                                                   operation_id=by_scope[scope]) for (product_id, unit, scope), amount in grouped.items()])
            manufacturing = build_env['mrp.production'].create(dict(company_id=company.id, product_id=product.id,
                product_qty=quantity, uom_id=product.uom_id.id, bom_id=bom.id, origin=record.name,
                picking_type_id=record.warehouse_id.manu_type_id.id, location_src_id=record.ready_location_id.id,
                location_dest_id=record.warehouse_id.lot_stock_id.id, nodo_handoff_id=record.id))
            manufacturing.action_confirm()
            order_by_operation = {job.operation_id.id: job for job in manufacturing.workorder_ids}
            if len(order_by_operation) != len(operations) or set(order_by_operation) != set(operations.ids):
                raise ValidationError('生成的制造工序与已审核模板不一致。')
            build_env['nodo.mrp.execution'].create([dict(handoff_id=record.id, source_id=source.id, operator_id=record.operator_id.id,
                workorder_id=order_by_operation[operation.id].id, asset_keys=asset_keys,
                layout_digest=digest(record.layout_pdf.content)) for operation, asset_keys in zip(operations, keys)])
            record._change(source_id=source.id, production_id=manufacturing.id, frozen_materials=materials)
        return True

    def action_preplan(self):
        require_production_role(self.env, PRODUCTION)
        record, _supply = self._lock()
        if not record.planned_on or not record.production_id:
            raise UserError('请先生成工单并填写拟开工时间。')
        record._change(planned_at=fields.Datetime.now())
        return True

    def action_reassign_stock(self):
        require_production_role(self.env, PRODUCTION)
        record, _supply = self._lock()
        if not record.production_id:
            raise UserError('请先生成制造单。')
        record.production_id.action_assign()
        return True

    def action_reissue(self):
        require_production_role(self.env, REVIEWER)
        record, supply = self._lock()
        following = supply._require_ready()
        if not record.production_id or following == record.source_id:
            raise UserError('当前没有需要换发的新版工单。')
        if prepared_materials(supply) != record.frozen_materials:
            raise UserError('新版备料或用量发生变化，请先评估物料影响，暂缓换发。')
        holes = moved_mount_holes(record.source_id.release_id, following.release_id)
        active = record.job_ids.filtered(lambda job: not job.replaced_by_id)
        affected = active.filtered(lambda job: job.scope == 'part' and job.part_name == '安装板') if holes else active.browse()
        if holes and (not affected or affected.filtered(lambda job: job.workorder_id.state == 'done' or job.workorder_id.qty_produced)):
            raise UserError('安装板工序缺失或已有完工数量，请先核定在制件处置。')
        if holes and not (record.change_basis or '').strip():
            raise UserError('请填写安装板在制件处置依据和后加工孔换发说明。')
        _, parts = released_bom(following.release_id)
        with workflow_change():
            for old in affected:
                worker = old.workorder_id
                keys = operation_artifacts(following.release_id, worker.operation_id, parts, [])
                worker.action_cancel()
                replacement = worker.env['mrp.workorder'].create(dict(production_id=worker.production_id.id,
                    operation_id=worker.operation_id.id, workcenter_id=worker.workcenter_id.id, name=worker.name))
                transfer = old.create(dict(handoff_id=record.id, source_id=following.id, operator_id=old.operator_id.id,
                                           workorder_id=replacement.id, asset_keys=keys, layout_digest=old.layout_digest))
                old.write({'replaced_by_id': transfer.id, 'retired_at': fields.Datetime.now()})
            record._change(source_id=following.id, change_note=f'{record.source_id.name} → {following.name}\n'
                + (f"安装板孔位 {'、'.join(holes)} 换发 {len(affected)} 张工单。\n{record.change_basis}" if holes else '工艺与用量一致，沿用现有工单。'))
        return True

    def _open(self):
        self.ensure_one()
        self.check_access('read')
        return dict(self.env['ir.actions.actions']._for_xml_id('nodo_mrp_draw.action_handoff'), res_id=self.id,
                    views=[(self.env.ref('nodo_mrp_draw.view_handoff_form').id, 'form')])


class SupplyOrder(models.Model):
    _inherit = 'nodo.supply.engineering'

    def _manufacturing_handoff(self):
        supply = self._lock_ledger()
        source = supply._require_ready()
        cases = self.env['nodo.mrp.handoff'].sudo()
        case = cases.search([('supply_id', '=', supply.id)], limit=1)
        if not case:
            warehouses = self.env['stock.warehouse'].sudo().search([('company_id', '=', supply.company_id.id)], limit=2)
            case = cases.create(dict(name=supply.name, supply_id=supply.id, source_id=source.id,
                                     warehouse_id=warehouses.id if len(warehouses) == 1 else False))
        return case.with_env(self.env)

    def action_receive_transfer(self):
        result = super().action_receive_transfer()
        self._manufacturing_handoff()
        return result

    def action_open_manufacturing_handoff(self):
        require_production_role(self.env, ENGINEERING, PRODUCTION)
        return self._manufacturing_handoff()._open()


class TechnicalHandoff(models.Model):
    _inherit = 'nodo.contract.handoff'

    def _open_engineering_release(self, next_revision=False):
        action = super()._open_engineering_release(next_revision=next_revision)
        if next_revision:
            handoffs = self.env['nodo.mrp.handoff'].sudo().search([('supply_id.handoff_id', '=', self.id)])
            jobs = handoffs.job_ids.filtered(lambda job: not job.replaced_by_id and job.workorder_id.state == 'progress')
            jobs.workorder_id.end_all()
        return action
