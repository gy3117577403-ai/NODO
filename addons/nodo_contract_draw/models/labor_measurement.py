import hashlib
import json
import re
from decimal import Decimal

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from odoo.addons.nodo_contract.models.workflow import COSTING, require_role
from odoo.addons.nodo_contract.services.quote_price import checked_number
from odoo.addons.nodo_draw.models import sheet_settings
from odoo.addons.nodo_draw.models.workbench import read_json
from odoo.addons.nodo_draw_cost.models.auxiliary_cost import money
from odoo.addons.nodo_draw_cost.models.workbench import part_stock


STEEL_KG_PER_MM3 = Decimal('0.00000785')
PROTECTED = {'state', 'approved_by', 'approved_at', 'basis', 'configuration_key', 'cabinet_model',
             'configuration', 'net_weight', 'model_batch', 'design_revision', 'unit_amount'}
GEOMETRY_FIELDS = {'revision', 'holes', 'accessories'}


def _key(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _selection(rows):
    return sorted([str(row.get('code') or row.get('requested_model') or row.get('name') or ''),
                   str(row.get('specification') or row.get('variant') or ''),
                   float(row['quantity']) if checked_number(row.get('quantity')) else -1,
                   str(row.get('unit') or row.get('measure') or 'piece')] for row in rows)


def _normalized(value):
    if isinstance(value, dict):
        return {key: _normalized(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalized(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _sheet_kind(code):
    if code.startswith('brace_'):
        return 'brace'
    return 'door' if code == 'door_right' else code


def labor_geometry(design, job, info):
    if not job or info.get('state') != 'done' or info.get('issues') or 'mesh' not in info.get('files', ()):
        return None
    job = job.sudo()
    folder = job._folder()
    status = read_json(folder / 'status.json')
    run = status.get('run') or ''
    if not re.fullmatch(r'run-[a-f0-9]{32}', run) or status.get('files', {}).get('mesh') != 'mesh.json':
        return None
    mesh = read_json(folder / run / 'mesh.json')
    sheet_parts = sheet_settings.SHEETS['parts']
    intrinsic = [part for part in mesh.get('parts', []) if not part.get('accessoryId')]
    members = [part for part in intrinsic if _sheet_kind(part['id']) in sheet_parts]
    if not members or not all(checked_number(part.get('volume')) and part['volume'] > 0 for part in members):
        return None
    parts = []
    for item in members:
        part = item['id']
        parts.append(dict(code=part, name=item.get('name') or sheet_parts[_sheet_kind(part)]['name'], quantity=1,
                          weight=float(Decimal(str(item['volume'])) * STEEL_KG_PER_MM3)))
    settings = design.settings
    parameters = job.payload['parameters']
    model = design.source.split('/', 1)[0]
    plan = (design.coating_plan or {}).get('plan', {}).get('parts', {})
    choices = design.auxiliary_choices or {}
    accessory_rows = design.sale_assembly_rows if design.sale_assembly_preview else settings.get('accessory_picks')
    line = design._sale_quote_line()
    drawing = line.nodo_source_drawing_id
    notes = [note['text'] for note in drawing.technical_notes or () if not note.get('deleted')]
    if drawing.selection_notes:
        notes.append(drawing.selection_notes)
    # Keep technical inputs, including work that is not yet represented by a mounted component.
    signature = dict(
        model=model,
        drawing=_normalized({key: value for key, value in parameters.items() if key not in GEOMETRY_FIELDS}),
        holes=sorted(_key(_normalized({key: value for key, value in hole.items() if key != 'id'}))
                     for hole in parameters.get('holes', ())),
        mounts=sorted(_key(_normalized({key: value for key, value in mount.items() if key != 'id'}))
                      for mount in parameters.get('accessories', ())),
        accessories=_selection(accessory_rows or ()),
        standard_auxiliary=_selection(settings.get('auxiliary_picks', ())),
        auxiliary=_selection(choices.get('items', ())),
        excluded_auxiliary=sorted(choices.get('excluded_auxiliary', ())),
        auxiliary_lock=choices.get('lock'),
        surfaces={part: {face: rate.partition('|')[2] for face, rate in faces.items()} for part, faces in plan.items()},
        requirements=sorted({' '.join(note.split()) for note in notes if note.strip()}),
        volumes={item['id']: round(float(item['volume']), 3) for item in members},
        hardware=sorted([item['id'], item.get('code') or ''] for item in intrinsic if item not in members),
    )
    size = ' × '.join(f'{settings[key]:g}' for key in ('width', 'depth', 'height'))
    gauge = sheet_settings.panel_thickness(settings, 'wrap')
    category, grade, _condition, _gauge = part_stock(parameters, 'wrap', gauge)
    material = grade.upper() if grade else sheet_settings.MATERIALS['categories'][category]['name']
    return dict(key=_key(signature), cabinet_model=model, configuration=f'{size} mm · {material} · {gauge:g} mm',
                design=design.name, edit=design.edit_number, model_batch=job.id,
                net_weight=round(sum(part['weight'] for part in parts), 6), parts=parts)


def measurement_labor(design, job, info, options, quantity):
    empty = dict(amount=None, net_weight=None, parts=[], kind='pending', label='待生成同版三维')
    geometry = labor_geometry(design, job, info)
    if not geometry:
        return empty
    result = dict(empty, key=geometry['key'], net_weight=geometry['net_weight'], parts=geometry['parts'])
    book = design.env['nodo.cost.labor.measurement'].sudo()
    domain = [('company_id', '=', design.company_id.id), ('state', '=', 'approved'),
              ('cabinet_model', '=', geometry['cabinet_model'])]
    same = [*domain, ('configuration_key', '=', geometry['key'])]
    eligible = [*same, ('min_quantity', '<=', quantity), ('max_quantity', '>=', quantity)] if quantity else []
    record = book.search([*eligible, ('nature', '=', 'actual')], limit=1) if eligible else book.browse()
    if record:
        return dict(result, kind='measured', label='已核准实测', amount=record.unit_amount, evidence=record._labor_evidence())
    estimate = options.get('labor_estimate')
    if estimate and estimate['key'] == geometry['key'] and estimate['quantity'] == quantity:
        return dict(result, kind='estimate', label='人工估算', amount=estimate['amount'],
                    evidence={'source_note': estimate['reason']})
    reference = book.search([*eligible, ('nature', '=', 'reference')], limit=1) if eligible else book.browse()
    if reference:
        return dict(result, kind='reference', label='人工试算参考', amount=reference.unit_amount,
                    evidence=reference._labor_evidence())
    label = ('人工估算待核对' if estimate else '人工批量待核对' if book.search_count(same, limit=1)
             else '人工适用性待核对' if book.search_count(domain, limit=1) else '待录入实测人工')
    return dict(result, label=label)


class LaborMeasurement(models.Model):
    _name = 'nodo.cost.labor.measurement'
    _description = '柜体人工实测'
    _order = 'measured_date desc, approved_at desc, id desc'
    _check_company_auto = True

    name = fields.Char(string='实测批次／记录号', required=True, size=100)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    design_id = fields.Many2one('nodo.draw.design', string='来源柜体', check_company=True, ondelete='set null', copy=False)
    cabinet_model = fields.Char(string='柜型', readonly=True, index=True)
    configuration = fields.Char(string='规格与箱体用料', readonly=True)
    display_configuration = fields.Char(string='规格与箱体用料', compute='_compute_display_configuration')
    model_batch = fields.Integer(string='三维批次', readonly=True)
    design_revision = fields.Integer(string='设计修订', readonly=True)
    net_weight = fields.Float(string='三维净重（kg/台）', digits=(16, 6), readonly=True)
    basis = fields.Json(string='同版板件依据', readonly=True)
    configuration_key = fields.Char(readonly=True, index=True)
    measured_date = fields.Date(string='实测日期', default=fields.Date.context_today, required=True)
    scope = fields.Char(string='加工范围', size=250, required=True)
    source_note = fields.Text(string='费用依据', required=True)
    nature = fields.Selection([('actual', '实测人工'), ('reference', '试算参考')],
                              string='记录性质', default='actual', required=True)
    pricing_mode = fields.Selection([('unit', '按台登记'), ('batch', '按批登记')],
                                    string='录入方式', default='batch', required=True)
    measured_quantity = fields.Integer(string='对应完工台数', default=1, required=True)
    regular_unit = fields.Monetary(string='每台常规人工')
    regular_total = fields.Monetary(string='本批常规人工总额')
    exception_total = fields.Monetary(string='另计首件、工装或返工费用')
    unit_amount = fields.Monetary(string='核算人工（元/台）', compute='_compute_unit_amount', store=True)
    min_quantity = fields.Integer(string='适用起始台数', default=1, required=True)
    max_quantity = fields.Integer(string='适用最大台数', default=1, required=True)
    state = fields.Selection([('draft', '待核准'), ('approved', '已核准'), ('retired', '已停用')],
                             string='状态', default='draft', required=True, index=True, copy=False)
    approved_by = fields.Many2one('res.users', string='核准人', readonly=True, copy=False)
    approved_at = fields.Datetime(string='核准时间', readonly=True, copy=False)

    @api.depends('configuration')
    def _compute_display_configuration(self):
        default = sheet_settings.MATERIALS['groups']['body']
        label = sheet_settings.MATERIALS['categories'][default]['name']
        for entry in self:
            entry.display_configuration = (entry.configuration or '').replace(' ·  · ', f' · {label} · ')

    @api.depends('pricing_mode', 'regular_unit', 'regular_total', 'measured_quantity')
    def _compute_unit_amount(self):
        for entry in self:
            amount = (Decimal(str(entry.regular_total)) / entry.measured_quantity
                      if entry.pricing_mode == 'batch' and entry.measured_quantity else Decimal(str(entry.regular_unit)))
            entry.unit_amount = money(amount)

    @api.constrains('measured_quantity', 'min_quantity', 'max_quantity', 'regular_unit', 'regular_total', 'exception_total')
    def _check_measurement(self):
        for entry in self:
            if entry.measured_quantity < 1 or not 1 <= entry.min_quantity <= entry.max_quantity:
                raise ValidationError('请填写正整数完工台数和有效的适用批量。')
            if any(not checked_number(amount) or not 0 <= amount < 10**14
                   for amount in (entry.regular_unit, entry.regular_total, entry.exception_total)):
                raise ValidationError('人工费用须为有效的非负金额。')

    @api.model_create_multi
    def create(self, vals_list):
        require_role(self.env, COSTING)
        context = {key: value for key, value in self.env.context.items() if key.removeprefix('default_') not in PROTECTED}
        captured = []
        for values in vals_list:
            if PROTECTED & values.keys():
                raise AccessError('三维依据和核准状态由人工实测流程登记。')
            design_id = values.get('design_id') or context.get('default_design_id')
            design = self.env['nodo.draw.design'].browse(design_id).exists()
            if not design:
                raise ValidationError('请先选择有同版三维的来源柜体。')
            design.check_access('read')
            if design.company_id != self.env.company:
                raise AccessError('请切换到来源柜体所属公司后登记实测。')
            if design.sale_assembly_preview:
                line = design._quote_sale_line().with_user(self.env.uid).sudo(False)
                if not line:
                    raise UserError('此报价柜体已换版，请从原报价打开当前技术工程。')
                line.order_id._nodo_draw_assembly_line(line.id)
            if values.get('company_id', design.company_id.id) != design.company_id.id:
                raise AccessError('实测人工与来源柜体须属于同一公司。')
            source = context.get('labor_model_batch')
            design.flush_recordset(['edit_number'])
            design.lock_for_update()
            design.invalidate_recordset(['edit_number', 'settings', 'coating_plan', 'auxiliary_choices'])
            if source and type(source) is not int:
                raise ValidationError('三维批次无效。')
            jobs = self.env['nodo.draw.job'].sudo().search([
                ('design_id', '=', design.id), ('company_id', '=', design.company_id.id),
                ('edit_number', '=', design.edit_number), ('operation', 'in', ('build', 'preview')),
                *([('id', '=', source)] if type(source) is int else []),
            ], order='id desc', limit=12)
            basis = None
            for job in jobs:
                try:
                    model = design._coating_source(id=job.id) if job.preview_user_id else design.sudo()._coating_source(id=job.id)
                except (UserError, AccessError):
                    continue
                basis = labor_geometry(design, model, model._info())
                if basis:
                    break
            if not basis:
                raise UserError('请先在技术工作台生成并保存当前柜体的三维模型。')
            captured.append(dict(values, design_id=design.id, company_id=design.company_id.id, state='draft',
                                 approved_by=False, approved_at=False, basis=basis, configuration_key=basis['key'],
                                 cabinet_model=basis['cabinet_model'], configuration=basis['configuration'],
                                 net_weight=basis['net_weight'], model_batch=basis['model_batch'], design_revision=basis['edit']))
        return super(LaborMeasurement, self.with_context(context)).create(captured)

    def write(self, vals):
        require_role(self.env, COSTING)
        self.check_access('write')
        self.lock_for_update()
        self.invalidate_recordset(['state'])
        if ((PROTECTED | {'design_id', 'company_id'}) & vals.keys()
                or any(row.state != 'draft' or row.company_id != self.env.company for row in self)):
            raise UserError('来源柜体和已核准记录已锁定，请另建实测记录。')
        return super().write(vals)

    def action_approve(self):
        self._check_transition('draft')
        if any(not all((text or '').strip() for text in (entry.name, entry.scope, entry.source_note))
               or entry.unit_amount <= 0 for entry in self):
            raise ValidationError('请填写实测批次、加工范围、费用依据及大于零的单台人工。')
        result = super().write(dict(state='approved', approved_by=self.env.uid, approved_at=fields.Datetime.now()))
        self._notify_labor_prices()
        return result

    def action_retire(self):
        self._check_transition('approved')
        result = super().write({'state': 'retired'})
        self._notify_labor_prices()
        return result

    @api.ondelete(at_uninstall=False)
    def _keep_approved_measurements(self):
        if self.filtered(lambda entry: entry.state != 'draft'):
            raise UserError('已核准人工实测须保留。')

    def _notify_labor_prices(self):
        roles = (self.env.ref(COSTING) | self.env.ref('nodo_base.group_role_approval')
                 | self.env.ref('base.group_system'))
        roles._bus_send('nodo.cost/labor_prices_changed', {})

    def _check_transition(self, expected):
        require_role(self.env, COSTING)
        self.check_access('write')
        self.lock_for_update()
        self.invalidate_recordset(['state'])
        if any(entry.state != expected or entry.company_id != self.env.company for entry in self):
            raise UserError('请在记录所属公司核对当前状态。')

    def _labor_evidence(self):
        self.ensure_one()
        return dict(id=self.id, name=self.name, measured_date=fields.Date.to_string(self.measured_date),
                    source_note=self.source_note, scope=self.scope, sample_quantity=self.measured_quantity,
                    batch_total=self.regular_total if self.pricing_mode == 'batch' else None,
                    exception_total=self.exception_total, min_quantity=self.min_quantity, max_quantity=self.max_quantity,
                    configuration=self.configuration, model_batch=self.model_batch, net_weight=self.net_weight)
