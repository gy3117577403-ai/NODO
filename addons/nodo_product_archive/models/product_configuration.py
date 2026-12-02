from uuid import uuid4

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain

from odoo.addons.nodo_contract.models.customer import CUSTOMER_SUBJECT
from odoo.addons.nodo_contract.models.workflow import ADMIN, APPROVAL, COSTING, SALES, has_role, require_role
from odoo.addons.nodo_contract.services.ae_selection import AE_CABINETS, REVIEWABLE_FIELDS, selection_data
from odoo.addons.nodo_contract.services.drawing_selection import cabinet_values
from odoo.addons.nodo_contract_draw.models.cost_trial import PRICING_RATES
from odoo.addons.nodo_contract_draw.models.release_artifacts import digest, json_bytes
from odoo.addons.nodo_contract_draw.models.sale_order import ENGINEERING

from .draw_bundle import capture_bundle


AXES = ('width_mm', 'depth_mm', 'height_mm')
PAGE_SIZE = 20


def configuration_values(selection, dimensions=None, quantity=1):
    adjusted = dict(selection, **(dimensions or {}), quantity=quantity)
    adjusted['width_expression'] = ''
    values = cabinet_values(adjusted)
    if any(not 1 <= values[key] <= 10000 for key in AXES):
        raise ValidationError('请填写 1 至 10000 mm 的宽度、深度和高度。')
    return values


def selection_options(kind, stock):
    accessories = [dict(id=row['id'], quantity=row['quantity'])
                   for row in stock.get('accessories', []) if row.get('source') != 'standard']
    return selection_data(dict(kind=kind, reviewed=list(REVIEWABLE_FIELDS), accessories=accessories,
                               auxiliary=stock.get('auxiliary', []), excluded_auxiliary=stock.get('excluded_auxiliary', [])))


class ProductConfiguration(models.Model):
    _name = 'nodo.product.configuration'
    _description = '产品配置模板'
    _rec_name = 'name'
    _order = 'id desc'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True)
    customer_id = fields.Many2one('res.partner', string='适用客户', check_company=True, readonly=True, ondelete='restrict')
    product_id = fields.Many2one('product.product', string='基础产品', required=True, check_company=True,
                                 readonly=True, ondelete='restrict')
    name = fields.Char(required=True, readonly=True, index=True)
    color = fields.Char(readonly=True)
    kind = fields.Selection([('single', 'AE 单开门'), ('double', 'AE 双开门')], required=True, readonly=True, index=True)
    series_key = fields.Char(required=True, readonly=True, index=True)
    number = fields.Integer(required=True, readonly=True)
    previous_id = fields.Many2one('nodo.product.configuration', readonly=True, check_company=True, ondelete='restrict')
    state = fields.Selection([('draft', '草稿'), ('published', '已启用'), ('retired', '已停用')],
                             required=True, default='draft', readonly=True)
    published_at = fields.Datetime(readonly=True)
    source_line_id = fields.Many2one('sale.order.line', groups=ADMIN, readonly=True, check_company=True, ondelete='set null')
    source_archive_id = fields.Many2one('nodo.product.archive', groups=ADMIN, readonly=True,
                                        check_company=True, ondelete='set null')
    selection = fields.Json(required=True, readonly=True, groups=ADMIN)
    options = fields.Json(required=True, readonly=True, groups=ADMIN)
    baseline = fields.Json(required=True, readonly=True, groups=ADMIN)
    price_snapshot = fields.Json(readonly=True, groups=ADMIN)
    asset_index = fields.Json(readonly=True, groups=ADMIN)

    _unique_number = models.Constraint('UNIQUE(series_key, number)', '该产品模板版本已存在。')

    @api.model
    def _entry(self, configuration_id):
        if type(configuration_id) is not int or configuration_id < 1:
            raise UserError('请选择产品模板。')
        record = self.search([('id', '=', configuration_id), ('company_id', '=', self.env.company.id)], limit=1)
        if not record:
            raise AccessError('当前账号找不到这份产品模板。')
        return record

    def _can_apply(self, customer=None):
        self.ensure_one()
        return bool(self.state == 'published' and self.product_id.active and self.product_id.sale_ok
                    and (not self.customer_id or self.customer_id.active and (not customer or self.customer_id == customer)))

    def _header(self):
        self.ensure_one()
        saved = self.sudo()
        baseline, price = saved.baseline, saved.price_snapshot or {}
        selection = saved.selection
        product = self.product_id
        return dict(id=self.id, name=self.name, version=f'T{self.number:02d}', state=self.state,
                    kind=self.kind, model='AE-101' if self.kind == 'single' else 'AE-202',
                    product=product.name, color=self.color or '', coating=selection['coating_type'],
                    specification=' × '.join(f'{selection[axis]:g}' for axis in AXES),
                    dimensions={axis: selection[axis] for axis in AXES},
                    customer=dict(id=self.customer_id.id, name=self.customer_id.name, code=self.customer_id.ref)
                    if self.customer_id else None,
                    accessories=len(saved.options.get('accessories', [])) +
                    sum(row['selected'] for row in selection.get('accessory_selection_data', {}).get('allocations', [])),
                    auxiliary=len(saved.options.get('auxiliary', [])),
                    has_mesh='mesh' in (saved.asset_index or {}), has_flats=bool(baseline.get('flat_keys')),
                    has_cost=bool(price.get('values', {}).get('unit') is not None), can_apply=self._can_apply(),
                    can_publish=bool(self.state == 'draft' and baseline.get('flat_keys') and 'mesh' in (saved.asset_index or {})
                                     and has_role(self.env, ENGINEERING)),
                    can_manage=has_role(self.env, ENGINEERING), can_create=has_role(self.env, SALES),
                    published_at=fields.Datetime.to_string(self.published_at))

    @api.model
    @api.readonly
    def get_catalog(self, filters=None, order_id=0):
        filters = filters or {}
        if not isinstance(filters, dict) or type(order_id) is not int:
            raise ValidationError('产品模板筛选条件无效。')
        query = str(filters.get('query') or '').strip()[:120]
        state = filters.get('state') or ''
        kind = filters.get('kind') or ''
        page = filters.get('page') or 1
        if state not in ('', 'draft', 'published', 'retired') or kind not in ('', *AE_CABINETS) or type(page) is not int or page < 1:
            raise ValidationError('产品模板筛选条件无效。')
        domain = Domain('company_id', '=', self.env.company.id)
        if order_id:
            order = self.env['sale.order'].browse(order_id).exists()
            order.check_access('read')
            if not order or not order.nodo_contract or order.company_id != self.env.company:
                raise AccessError('请在报价所属公司选择模板。')
            domain &= Domain('state', '=', 'published') & Domain('customer_id', 'in', [False, order.partner_id.commercial_partner_id.id])
        if query:
            choices = [Domain(key, 'ilike', query) for key in (
                'name', 'color', 'product_id.name', 'product_id.default_code', 'customer_id.name', 'customer_id.ref',
            )]
            if query.upper() == 'AE-101':
                choices.append(Domain('kind', '=', 'single'))
            if query.upper() == 'AE-202':
                choices.append(Domain('kind', '=', 'double'))
            domain &= Domain.OR(choices)
        if kind:
            domain &= Domain('kind', '=', kind)
        records = self.search(domain)
        counts = {group: len(records.filtered(lambda row: row.state == group)) for group in ('draft', 'published', 'retired')}
        if state or not order_id:
            records = records.filtered(lambda row: row.state == state if state else row.state != 'retired')
        total = len(records)
        page = min(page, max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE))
        start = (page - 1) * PAGE_SIZE
        return dict(rows=[row._header() for row in records[start:start + PAGE_SIZE]], total=total,
                    page=page, page_size=PAGE_SIZE, counts=counts, can_manage=has_role(self.env, ENGINEERING))

    @api.model
    @api.readonly
    def get_detail(self, configuration_id):
        record = self._entry(configuration_id)
        saved = record.sudo()
        asset_index = saved.asset_index or {}
        baseline = saved.baseline
        versions = self.search([('company_id', '=', record.company_id.id), ('series_key', '=', record.series_key)])
        files = [record._file_entry(key, item) for key, item in asset_index.items() if key != 'mesh'
                 and (key != 'source' or has_role(self.env, ENGINEERING))]
        return dict(header=record._header(), versions=[entry._header() for entry in versions],
                    dimensions={axis.removesuffix('_mm'): saved.selection[axis] for axis in AXES},
                    material=saved.selection['material'], thickness=saved.selection['thickness_mm'],
                    source=baseline.get('profile', {}), batch=baseline.get('batch'), edit=baseline.get('edit'),
                    coating=bool(baseline.get('coating', {}).get('parts')), files=files,
                    sheets=[{key: row.get(key) for key in ('key', 'name', 'code', 'material', 'thickness', 'quantity', 'area')}
                            for row in baseline.get('measurements', {}).get('rows', [])],
                    model_archive=dict(src=record._file_entry('mesh', asset_index['mesh'])['url'],
                                       batch=baseline['batch'], hardware=baseline.get('hardware', []))
                    if 'mesh' in asset_index else None, items=baseline.get('items', []),
                    can_read_cost=has_role(self.env, COSTING, APPROVAL),
                    prices=saved.price_snapshot if has_role(self.env, COSTING, APPROVAL) else False,
                    source_name=saved.source_line_id.order_id.name if has_role(self.env, ENGINEERING)
                    and saved.source_line_id.with_env(self.env).has_access('read') else '',
                    can_refresh=bool(record.state == 'draft' and has_role(self.env, ENGINEERING)
                                     and (saved.source_line_id or saved.source_archive_id)))

    def _file_entry(self, key, item):
        return dict(key=key, name=item['name'], url=f'/nodo/product-configuration/{self.id}/file/{key}',
                    format=item['name'].rsplit('.', 1)[-1].upper())

    def _checked_file(self, key):
        if key == 'source':
            require_role(self.env, ENGINEERING)
        item = (self.sudo().asset_index or {}).get(key)
        if not item:
            return None
        file = self.env['ir.attachment'].sudo().search([
            ('id', '=', item['id']), ('res_model', '=', self._name), ('res_id', '=', self.id),
            ('company_id', '=', self.company_id.id), ('type', '=', 'binary'),
        ], limit=1)
        content = file.raw.content if file.raw else b''
        return (item['name'], content) if content and digest(content) == item['sha256'] else None

    @api.model
    @api.readonly
    def get_sources(self, query=''):
        require_role(self.env, ENGINEERING)
        query = str(query or '').strip()[:100]
        domain = Domain('company_id', '=', self.env.company.id) & Domain('order_id.nodo_contract', '=', True)
        domain &= Domain('order_id.state', '!=', 'cancel') & Domain('display_type', '=', False)
        domain &= Domain('nodo_width', '>', 0) & Domain('nodo_depth', '>', 0) & Domain('nodo_height', '>', 0)
        if query:
            domain &= Domain.OR(Domain(key, 'ilike', query) for key in ('order_id.name', 'product_id.name', 'order_partner_id.name'))
        lines = self.env['sale.order.line'].search(domain, order='id desc', limit=50)
        return [dict(id=line.id, order=line.order_id.name, customer=line.order_id.partner_id.display_name,
                     product=line.product_id.name, spec=line.nodo_specification)
                for line in lines if line._nodo_sale_assembly_kind()]

    @api.model
    @api.readonly
    def get_customers(self, query=''):
        require_role(self.env, SALES)
        query = str(query or '').strip()[:100]
        domain = CUSTOMER_SUBJECT & Domain('company_id', 'in', [False, self.env.company.id])
        if query:
            domain &= Domain.OR(Domain(key, 'ilike', query) for key in ('name', 'ref', 'nodo_customer_alias'))
        return [dict(id=partner.id, name=partner.name, code=partner.ref or f'档案 {partner.id}')
                for partner in self.env['res.partner'].search(domain, order='name, id', limit=40)]

    @api.model
    def create_quote(self, configuration_id, customer_id, inputs=None):
        require_role(self.env, SALES)
        template = self._entry(configuration_id)
        if type(customer_id) is not int:
            raise ValidationError('请选择客户档案。')
        customer = self.env['res.partner'].search(CUSTOMER_SUBJECT & Domain('id', '=', customer_id)
                                                 & Domain('company_id', 'in', [False, template.company_id.id]), limit=1)
        if not customer or not template._can_apply(customer):
            raise AccessError('请选择使用此模板的有效客户档案。')
        action = customer.action_nodo_new_customer_quote()
        order = self.env['sale.order'].with_context(action['context']).create(dict(
            nodo_contract=True, partner_id=customer.id, company_id=template.company_id.id,
        ))
        order.apply_product_source('template', template.id, inputs)
        return dict(action, res_id=order.id, target='current')

    @api.model
    def save_draft(self, name, scope, line_id=0, previous_id=0, archive_id=0):
        require_role(self.env, ENGINEERING)
        name = name.strip() if isinstance(name, str) else ''
        if not name or len(name) > 100 or scope not in ('customer', 'common'):
            raise ValidationError('请填写模板名称和适用范围，名称限 100 字。')
        previous = self._entry(previous_id).sudo() if previous_id else self.sudo().browse()
        if previous:
            previous._lock_version()
            if previous.state != 'published' or self.sudo().search_count([('previous_id', '=', previous.id)], limit=1):
                raise UserError('该版已有修订，请打开现有修订继续。')
        archive_id = archive_id or (previous.source_archive_id.id if previous and not line_id else 0)
        if archive_id:
            archive = self.env['nodo.product.archive']._entry(archive_id)
            values, files = archive._template_capture()
        else:
            lineage = previous.source_line_id.id if previous else 0
            line = self._source_line(line_id or lineage)
            values, files = self._capture_line(line)
        if scope == 'common':
            values['customer_id'] = False
        if previous and (previous.customer_id.id or False) != values['customer_id']:
            raise ValidationError('修订须沿用模板的客户范围。')
        record = self.sudo().create(dict(values, name=name, kind=values['options']['kind'], previous_id=previous.id,
                                       series_key=previous.series_key or uuid4().hex, number=previous.number + 1))
        record._store_assets(files)
        return record.with_env(self.env)._header()

    def _source_line(self, line_id):
        if type(line_id) is not int or line_id <= 0:
            raise UserError('请先在销售报价准备基准配置，再选择已保存的明细。')
        line = self.env['sale.order.line'].search([('id', '=', line_id), ('company_id', '=', self.env.company.id)], limit=1)
        if not line or line.display_type or not line.order_id.nodo_contract or line.order_id.state == 'cancel':
            raise AccessError('当前账号找不到这条有效报价明细。')
        return line

    def _capture_line(self, source):
        line = source.sudo().with_company(self.env.company)
        kind = line._nodo_sale_assembly_kind()
        if not kind:
            raise UserError('此基准需要已匹配技术工作台的 AE 单开门或双开门柜。')
        selected = configuration_values(line._nodo_selection_values())
        options = selection_options(kind, line.nodo_ae_stock_snapshot or {})
        design = line._nodo_current_draw_design()
        packet = line._nodo_handoff_snapshot()
        basis, files = capture_bundle(design, packet) if design else ({}, [])
        basis.setdefault('items', packet['items'])
        basis['profile'] = basis.get('sheet_profile', {})
        # The baseline exposes the generator input independently of CAD service availability.
        if basis.get('parameters'):
            files.append(('source', '参数化出图配置.json', json_bytes(
                {key: basis.get(key) for key in ('parameters', 'sheet_profile', 'coating')})))
        if basis.get('measurements'):
            files.append(('bom', '基准核算与装配清单.json', json_bytes(
                dict(sheets=basis['measurements']['rows'], assembly=basis['items']))))
        trial = line.nodo_draw_cost_version_id
        prices = dict(date=fields.Datetime.to_string(fields.Datetime.now()))
        if trial and trial.payload.get('design') == design.id and trial.payload.get('model') == basis.get('batch'):
            prices.update(values=trial.payload, basis=trial.basis_snapshot,
                          rates=trial.payload.get('pricing', {}).get('rates', PRICING_RATES),
                          date=fields.Datetime.to_string(trial.create_date))
        elif basis.get('batch'):
            status = line._nodo_draw_assembly_status()
            if status['costs']:
                prices['partial'] = design._quote_basis_snapshot(status['costs'], status['rows'], design.sale_sheet_usage_id)
        return dict(company_id=line.company_id.id, customer_id=line.order_id.partner_id.commercial_partner_id.id,
                    product_id=line.product_id.id, source_line_id=line.id, selection=selected, options=options,
                    color=selected['display_color'], baseline=basis, price_snapshot=prices), files

    def _store_assets(self, files):
        if not files:
            return
        records = self.env['ir.attachment'].sudo().create([
            dict(name=name, raw=body, type='binary', company_id=self.company_id.id, res_model=self._name, res_id=self.id,
                 res_field='asset_index')
            for _key, name, body in files
        ])
        self.asset_index = {key: dict(id=file.id, name=name, sha256=digest(body))
                            for (key, name, body), file in zip(files, records)}

    def _lock_version(self):
        self.env.cr.execute('SELECT id FROM nodo_product_configuration WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset(['state'])

    @api.model
    def refresh_draft(self, configuration_id):
        require_role(self.env, ENGINEERING)
        record = self._entry(configuration_id).sudo()
        record._lock_version()
        if record.state != 'draft':
            raise UserError('已启用的模板按版保留，请新建修订。')
        if record.source_archive_id:
            archive = self.env['nodo.product.archive']._entry(record.source_archive_id.id)
            values, files = archive._template_capture()
        else:
            values, files = self._capture_line(self._source_line(record.source_line_id.id))
        if record.customer_id and record.customer_id.id != values['customer_id']:
            raise ValidationError('基准明细已换客户，请重新建模板。')
        if not files and record.asset_index:
            raise UserError('当前基准三维尚未就绪，请完成工程计算后再更新。')
        values['customer_id'] = record.customer_id.id or False
        record.write(dict(values, kind=values['options']['kind']))
        record._store_assets(files)
        return record.with_env(self.env)._header()

    @api.model
    def change_state(self, configuration_id, state):
        require_role(self.env, ENGINEERING)
        record = self._entry(configuration_id).sudo()
        record._lock_version()
        if state == 'published' and record.state == 'draft':
            if not record.baseline.get('flat_keys') or 'mesh' not in (record.asset_index or {}):
                raise UserError('请先归档基准规格的三维与同版展开。')
            if record.previous_id:
                record.previous_id._lock_version()
                if record.previous_id.state != 'published':
                    raise UserError('上一版已停用，请重新确认此模板。')
                record.previous_id.state = 'retired'
            record.write(dict(state='published', published_at=fields.Datetime.now()))
        elif state == 'retired' and record.state == 'published':
            record.state = 'retired'
        else:
            raise UserError('模板状态已变化，请刷新后重试。')
        return record.with_env(self.env)._header()
