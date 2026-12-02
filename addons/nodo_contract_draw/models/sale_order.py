import hashlib
import json
from decimal import Decimal

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from odoo.addons.nodo_contract.models.workflow import APPROVAL, COSTING, has_role, internal_change, require_role, workflow_change
from odoo.addons.nodo_cost.models.accessory_price import DEFAULT_SPECIFICATION
from odoo.addons.nodo_draw.models import sheet_settings, specification
from odoo.addons.nodo_draw.models.workbench import online
from odoo.addons.nodo_draw_cost import auxiliary_rules
from odoo.addons.nodo_draw_cost.models.auxiliary_cost import money

from .ae_selection import BODY_MATERIAL, CABINET_SOURCE
from .cost_trial import trial_fingerprint


ENGINEERING = 'nodo_base.group_role_engineering'
AE_LOCAL_SOURCE = 'ae_202'
AE_202_TRIAL_HEIGHTS = (700, 801)
INTERNAL_DRAW_FIELDS = {'nodo_draw_design_id', 'nodo_draw_cost_version_id', 'nodo_ae_stock_snapshot'}
A3_CODE = 'JN-ATT-010'
A3_SPEC = 'A3 · 碳钢'
A3_ASSET = '463081a78537e88c74bf93fbe20cd7d462ce1793738217518d081560c7990731'
A3_TRIAL_RULE = {
    'id': 'jn-att-010', 'name': 'A3 资料盒', 'kind': 'step', 'version': 1,
    'assetHash': A3_ASSET, 'code': A3_CODE, 'size': [342.1, 430.8, 90],
    'bounds': [[-171.05, 0, -20], [171.05, 430.8, 70]],
    'source': '京能 STEP V01 · AE-202 右门内侧试装定位',
    'face': 'door_right', 'faces': ['door_right'], 'cabinetKinds': ['double'],
    'height': 430.8, 'thickness': 2, 'overhang': 0, 'maxQuantity': 1,
    'mount': dict(unit='mm', datum=[0, 215.4, -20], normal='z', up='y', throughPanel=False, clearance=0),
    'placement': dict(anchor='center', anchorV='center', side='inside', u=0, v=0),
    'rules': dict(minThickness=2, maxThickness=2), 'holes': [],
}


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    nodo_draw_profile = fields.Selection([('ae_202', 'AE-202 双门柜')], string='装配核对模板', groups='base.group_system')
    nodo_draw_accessory_price_id = fields.Many2one(
        'nodo.cost.accessory.price', string='附件成本规格', check_company=True, ondelete='restrict',
        domain="[('company_id', '=', company_id), ('unit', '=', 'piece')]", groups='base.group_system',
    )

    @api.model
    def _nodo_catalog_fields(self):
        return super()._nodo_catalog_fields() | {'nodo_draw_profile', 'nodo_draw_accessory_price_id'}

    @api.constrains('nodo_draw_profile', 'nodo_draw_accessory_price_id', 'company_id',
                    'nodo_cabinet_series', 'nodo_quote_accessory_name')
    def _check_nodo_draw_catalog(self):
        for template in self.sudo():
            rate = template.nodo_draw_accessory_price_id
            if template.nodo_draw_profile and template.nodo_cabinet_series not in ('JA', 'JE'):
                raise ValidationError('AE-202 试装模板需要对应 JA 或 JE 原报价系列。')
            if rate and (not template.nodo_quote_accessory_name or rate.company_id != template.company_id or rate.unit != 'piece'):
                raise ValidationError('请为当前公司的原报价附件选择按件计价的对应采购规格。')


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def action_nodo_submit_costing(self):
        result = super().action_nodo_submit_costing()
        lines = self.sudo().order_line.filtered(lambda line: not line.display_type)
        if self.document_tax_mode != 'tax_included' and all(line._nodo_uses_local_ae_price() for line in lines):
            self._nodo_write({'document_tax_mode': 'tax_included'})
        return result

    def _nodo_calculate(self, rows, overrides):
        lines = self.sudo().with_company(self.company_id).order_line.filtered(lambda line: not line.display_type)
        local = lines.filtered(lambda line: line._nodo_uses_local_ae_price())
        for line in lines - local:
            stock = line.nodo_ae_stock_snapshot or {}
            if stock.get('auxiliary') or stock.get('accessories') or stock.get('excluded_auxiliary'):
                raise UserError('当前规格的加配待纳入核算，请从报价与成本核对选配和适用的核算版本。')
        if not local:
            return super()._nodo_calculate(rows, overrides)
        if self.document_tax_mode != 'tax_included':
            raise UserError('本地核算使用含税折后价。请撤回到选型，将对客金额口径设为含税。')
        self._nodo_check_cost_edit()
        local.invalidate_recordset(['nodo_draw_cost_version_id'])
        results = {line.id: line._nodo_ae_price_result() for line in local}
        remaining = [row for row in rows if row['line'] not in results]
        if remaining:
            results.update(super()._nodo_calculate(remaining, overrides))
        return results

    def _nodo_valid_price_source(self, result):
        if result.get('source') == AE_LOCAL_SOURCE:
            return bool(result.get('cost_version_id') and result.get('cost_fingerprint'))
        return super()._nodo_valid_price_source(result)

    def _nodo_current_version(self, approved=False):
        version = super()._nodo_current_version(approved=approved)
        if not approved:
            sources = version.sudo().pricing_data
            for line in self.sudo().with_company(self.company_id).order_line:
                result = sources.get(str(line.id), {})
                if result.get('source') != AE_LOCAL_SOURCE:
                    continue
                try:
                    current = line._nodo_ae_price_result(allow_legacy=True)
                except UserError:
                    raise UserError('同版成本依据已变化，请退回核算并重新计算报价。') from None
                if current['cost_fingerprint'] != result['cost_fingerprint']:
                    raise UserError('同版成本依据已变化，请退回核算并重新计算报价。')
        return version

    def _nodo_apply_cabinet(self, line, product, values, drawing=None, candidate=None, *, stock=None, prepare=True):
        if drawing:
            stock = drawing._ae_stock_snapshot(values)
        line = super()._nodo_apply_cabinet(line, product, values, drawing, candidate)
        if stock is not None and (stock or line.nodo_ae_stock_snapshot):
            with workflow_change():
                line.sudo().write({'nodo_ae_stock_snapshot': stock or False})
        if prepare:
            line._nodo_sync_draw_assembly()
        return line

    @api.readonly
    def get_selection_table(self):
        data = super().get_selection_table()
        assembly_lines = self.order_line.sudo().filtered(lambda line: line._nodo_sale_assembly_kind()).ids
        for row in data['rows']:
            row['draw_assembly'] = row.get('line_id') in assembly_lines and row.get('state') == 'confirmed'
        return data

    @api.readonly
    def get_nodo_draw_assembly(self, line_id, trial_draft=None):
        return self._nodo_draw_assembly_line(line_id)._nodo_draw_assembly_status(trial_draft)

    @api.readonly
    def read_nodo_cost_trial(self, line_id, version_id):
        require_role(self.env, COSTING, APPROVAL)
        line = self._nodo_draw_assembly_line(line_id)
        version = self.env['nodo.contract.cost.trial'].search([('line_id', '=', line.id), ('id', '=', version_id)], limit=1)
        if not version:
            raise AccessError('试算版本不属于当前报价行。')
        return dict(header=version._header(), values=version.payload, basis=version.basis_snapshot)

    def save_nodo_cost_trial(self, line_id, draft, fingerprint, basis_fingerprint=None):
        return self._save_nodo_cost_trial(line_id, draft, fingerprint, basis_fingerprint=basis_fingerprint)

    def _save_nodo_cost_trial(self, line_id, draft, fingerprint, *, basis_fingerprint=None):
        require_role(self.env, COSTING)
        line = self._nodo_draw_assembly_line(line_id)
        self._nodo_check_cost_edit()
        line.flush_recordset(['nodo_draw_cost_version_id'])
        self.env.cr.execute('SELECT id FROM sale_order_line WHERE id=%s FOR UPDATE', [line.id])
        line.invalidate_recordset(['nodo_draw_cost_version_id'], flush=False)
        status = line._nodo_draw_assembly_status(draft)
        trial = status['trial']
        pricing = trial['values'].get('pricing') if trial else None
        if pricing and pricing['error']:
            raise ValidationError(pricing['error'])
        if not trial or not trial['can_save']:
            raise UserError('请先保存当前报价行选型并核对成本。')
        if fingerprint != trial['fingerprint']:
            raise UserError('数量、版次或成本已变化，请刷新后重新核对。')
        design = line.sudo().nodo_draw_design_id
        basis = design._quote_basis_snapshot(status['costs'], status['rows'], design.sale_sheet_usage_id)
        if basis_fingerprint is not None and basis_fingerprint != trial_fingerprint(basis):
            raise UserError('量测或价格依据已变化，请刷新后重新核对。')
        last = line.nodo_draw_cost_version_id
        if last and last.fingerprint == fingerprint and (basis_fingerprint is None or last.basis_snapshot == basis):
            return last._header()
        version = self.env['nodo.contract.cost.trial'].sudo().create({
            'line_id': line.id, 'number': (last.number or 0) + 1, 'fingerprint': fingerprint, 'payload': trial['values'],
            'basis_snapshot': basis,
        })
        # Updating the locked line lets concurrent saves retry with the current version.
        with workflow_change():
            line.sudo().write({'nodo_draw_cost_version_id': version.id})
        active = self.sudo().nodo_active_version_id
        if active and active.pricing_data.get(str(line.id), {}).get('source') == AE_LOCAL_SOURCE:
            self._nodo_clear_price()
        return version._header()

    def request_nodo_draw_sheet_usage(self, line_id):
        require_role(self.env, COSTING, APPROVAL)
        line = self._nodo_draw_assembly_line(line_id).sudo().with_company(self.company_id)
        base, pending = line._nodo_draw_basis()
        design = line._nodo_current_draw_design()
        if not base or not design:
            raise UserError(pending or '请先保存当前报价行的柜体选型。')
        return design._request_sale_sheet_usage()

    def _nodo_draw_assembly_line(self, line_id):
        self.ensure_one()
        self.check_access('read')
        if not self.nodo_contract or self.company_id != self.env.company:
            raise AccessError('请在柜体所属公司的报价上查看装配。')
        line = self.order_line.filtered(lambda item: item.id == line_id)
        if len(line) != 1:
            raise AccessError('明细不属于当前报价。')
        return line


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    nodo_draw_design_id = fields.Many2one('nodo.draw.design', string='当前装配核对版', readonly=True,
                                         check_company=True, copy=False, ondelete='restrict')
    nodo_ae_stock_snapshot = fields.Json(string='AE 选配规则快照', readonly=True, copy=False)

    def _nodo_uses_local_ae_price(self):
        if self._nodo_sale_assembly_kind() and self.sudo().nodo_draw_design_id.sale_quote_requested:
            return True
        return (self.product_id.product_tmpl_id.nodo_draw_profile == AE_LOCAL_SOURCE
                and self.product_id.nodo_cabinet_series == 'JE'
                and (self.nodo_width, self.nodo_depth, self.nodo_height) == (1000, 300, 801)
                and self.nodo_material == 'SECC' and not self.nodo_base_height
                and self._nodo_effective_door() == 'double_panel')

    def _nodo_ae_price_result(self, status=None, *, allow_legacy=False):
        status = status if status is not None else self._nodo_draw_assembly_status()
        trial = status['trial']
        if not self._nodo_uses_local_ae_price() or not trial:
            raise UserError('请核对柜体选型及同版装配成本。')
        values = trial['values']
        if values['labor'].get('base') is not None and not allow_legacy:
            raise UserError('请按当前柜体重新核对人工实测或估算，并保存新版成本。')
        pricing = values.get('pricing')
        if not pricing:
            raise UserError('请在装配状态填写每台含税折后价，并保存成本试算。')
        if pricing['error']:
            raise UserError(pricing['error'])
        costs = status['costs']
        if values['unit'] is None:
            pending = [label for key, label in (('sheet', '板料'), ('auxiliary', '辅材'), ('coating', '喷涂原料'))
                       if costs[key]['amount'] is None]
            if status['missing']:
                pending.append('附件价格')
            if values['labor']['amount'] is None:
                pending.append('人工')
            if values['freight']['amount'] is None:
                pending.append('成本运费')
            raise UserError('请核对缺失成本：' + '、'.join(pending) + '。')

        sheet = costs['sheet']
        provisional = [label for required, label in (
            (sheet.get('review_count'), '板料展开面积待校核'),
            (sheet.get('trial_count'), '板料含试算价'),
            (costs['auxiliary']['reference_count'], '辅材含参考价'),
            (any(row['basis'] == 'reference' for row in status['rows']), '附件含参考价'),
            (costs['coating']['reference_count'], '喷涂原料含参考价'),
            (values['labor'].get('kind') == 'reference', '人工含试算参考'),
        ) if required]
        if provisional:
            raise UserError('请先核准正式成本：' + '；'.join(provisional) + '。')
        if not trial['current']:
            raise UserError('成本、数量或模型已变化。请重开核算，核对并重新保存成本试算。')

        design = self.nodo_draw_design_id
        quote = values['options']['quote']
        snapshot = dict(trial=values, costs=costs, attachments=status['rows'], design_version=design.source_version,
                        sheet_usage=design.sale_sheet_usage_id.id, version_id=trial['current']['id'])
        remark = '、'.join(f"{row['name']} × {row['quantity']:g}" for row in status['rows'])
        summary = {
            '计价来源': f"{design.source.split('/', 1)[0]} 本地核算", '成本试算版本': trial['current']['name'],
            '含税折后价（元/台，含运费）': f'{quote:.2f}',
            '板料（元/台）': f"{values['components']['sheet']:.2f}",
            '辅材（元/台）': f"{values['components']['auxiliary']:.2f}",
            '附件（元/台）': f"{values['components']['accessory']:.2f}",
            '喷涂原料（元/台）': f"{values['components']['coating']:.2f}",
            '人工（元/台）': f"{values['labor']['amount']:.2f}",
            '人工依据': values['labor']['label'],
            '制造成本（元/台）': f"{pricing['manufacturing']:.2f}",
            '管理费（元/台）': f"{pricing['management']:.2f}",
            '税费（元/台）': f"{pricing['tax']:.2f}",
            '成本运费（元/台）': f"{values['freight']['amount']:.2f}",
            '成本单价（元/台）': f"{values['unit']:.2f}", '成本行合计（元）': f"{values['line']:.2f}",
            '毛利率': f"{pricing['gross_margin']:.2f}%", '净利率': f"{pricing['net_margin']:.2f}%",
        }
        return dict(source=AE_LOCAL_SOURCE, price_unit=quote, cost_version_id=trial['current']['id'],
                    cost_fingerprint=trial_fingerprint(snapshot), cost_snapshot=snapshot,
                    customer_total=money(Decimal(str(quote)) * values['quantity']),
                    remark=f'每台选配 {remark}。' if remark else '', item={'quote_cost_display': {'values': summary}})

    def _nodo_customer_row(self):
        row = super()._nodo_customer_row()
        if self._nodo_uses_local_ae_price():
            row['unit'] = '台'
            row['remark'] = '\n'.join(filter(None, (row['remark'], '柜价已含运费。')))
        return row

    @api.model_create_multi
    def create(self, vals_list):
        if not internal_change() and (
                any(f'default_{name}' in self.env.context for name in INTERNAL_DRAW_FIELDS)
                or any(INTERNAL_DRAW_FIELDS & vals.keys() for vals in vals_list)):
            raise AccessError('装配和成本试算版本由报价流程生成。')
        return super().create(vals_list)

    def write(self, vals):
        if not internal_change() and INTERNAL_DRAW_FIELDS & vals.keys():
            raise AccessError('装配和成本试算版本由报价流程生成。')
        result = super().write(vals)
        if not internal_change() and vals.keys() & {
            'product_id', 'nodo_width', 'nodo_height', 'nodo_depth', 'nodo_door', 'nodo_thickness',
            'nodo_base_height', 'nodo_material', 'nodo_attachments',
        }:
            for line in self.filtered('order_id.nodo_contract'):
                line._nodo_sync_draw_assembly()
        return result

    def _nodo_selection_values(self):
        values = super()._nodo_selection_values()
        values['draw_assembly'] = bool(self._nodo_sale_assembly_kind())
        return values

    def _nodo_sale_assembly_kind(self):
        line = self.sudo()
        if line.display_type:
            return ''
        if line.product_id.product_tmpl_id.nodo_draw_profile == AE_LOCAL_SOURCE:
            return 'double'
        if line.nodo_cabinet_series == 'JA' and (line.nodo_ae_stock_snapshot or {}).get('kind') == 'single':
            return 'single'
        return ''

    def _nodo_draw_basis(self):
        self.ensure_one()
        line = self.sudo()
        designs = self.env['nodo.draw.design'].sudo().with_company(line.company_id)
        kind = line._nodo_sale_assembly_kind()
        if not kind:
            return designs.browse(), '当前选型待匹配建模模板'
        source = CABINET_SOURCE[kind]
        base = designs.search([
            ('company_id', '=', line.company_id.id), ('source', '=', source),
        ], order='id desc', limit=1)
        if not base or base.bom.get('kind') != kind:
            return designs.browse(), f'待准备 {source} 基础柜'
        if kind == 'single':
            if line._nodo_effective_door() != 'single_panel' or line.nodo_base_height:
                return designs.browse(), '当前门板结构或底座待匹配 AE-101 模板'
            if line.nodo_material not in BODY_MATERIAL or not all(1 <= size <= 10000 for size in (
                    line.nodo_width, line.nodo_depth, line.nodo_height)):
                return designs.browse(), '当前尺寸或材质待核对'
            try:
                sheet_settings.edit(line._nodo_sale_sheets(base, kind))
            except ValueError as error:
                return designs.browse(), str(error)
            return base, ''
        if (line._nodo_effective_door() != 'double_panel' or line.nodo_width != 1000 or line.nodo_depth != 300
                or line.nodo_height not in AE_202_TRIAL_HEIGHTS or line.nodo_base_height or line.nodo_material != 'SECC'
                or line.nodo_thickness != sheet_settings.panel_thickness(base.settings, 'wrap')
                or sheet_settings.panel_thickness(base.settings, 'door') != 2):
            return base.browse(), '当前规格待工程确认，AE-202 试装规则适用于 1000 × 300 × 700 或 801 mm 普钢双门柜'
        return base, ''

    def _nodo_sale_sheets(self, base, kind):
        sheets = sheet_settings.for_design(base.settings)
        if kind == 'single':
            # Apply the selected cabinet body stock and keep the AE-101 template's other panels.
            sheets['materials']['body'] = {'category': BODY_MATERIAL[self.nodo_material], 'grade': self.nodo_material}
            sheets['thickness']['body'] = self.nodo_thickness
            sheets['materials'].get('parts', {}).pop('wrap', None)
            sheets['thickness'].get('parts', {}).pop('wrap', None)
        return sheets

    def _nodo_draw_selected_rows(self):
        line = self.sudo()
        rows = []
        for item in line.nodo_attachments.filtered('selected'):
            rate = item.product_id.product_tmpl_id.nodo_draw_accessory_price_id
            valid_rate = rate and rate.company_id == line.company_id and rate.unit == 'piece'
            units = item.quantity
            allowed_quantity = not item.quantity_pending and 1 <= units <= 10000 and units == int(units)
            issue = ''
            if not valid_rate:
                issue = '待匹配附件成本规格'
            elif not allowed_quantity:
                issue = '待核对每台件数'
            elif item.model_code and item.model_code.strip().upper() != rate.code:
                issue = '填写的型号与附件成本规格待核对'
            rows.append(dict(attachment=item.id, code=rate.code if valid_rate else '',
                             name=item.product_id.nodo_quote_accessory_name, specification=rate.specification if valid_rate else '',
                             quantity=None if item.quantity_pending else units, rate_id=rate.id if valid_rate else False,
                             requested_model=item.model_code or '', issue=issue, candidate=False))
        for index, pick in enumerate((line.nodo_ae_stock_snapshot or {}).get('accessories', [])):
            rows.append(dict(attachment=f'ae-{index}', code=pick['code'], name=pick['name'],
                             specification=pick['specification'], quantity=pick['quantity'], rate_id=pick['rate_id'],
                             requested_model=pick['code'], issue='', candidate=False,
                             model_id=pick['model_id'], unit=pick['measure']))
        return rows

    def _nodo_set_draw_design(self, design):
        with workflow_change():
            self.sudo().write({'nodo_draw_design_id': design.id or False})

    def _nodo_quote_auxiliary_picks(self, base, dimensions, sheets, selected, library, *, excluded=()):
        materials = sheets['materials']
        wrap = materials.get('parts', {}).get('wrap') or materials.get('body', {})
        category = wrap.get('category', sheet_settings.MATERIALS['groups']['body'])
        report = base._auxiliary_calculation(dict(dimensions, material=category), {'items': selected, 'lock': None},
                                             excluded_auxiliary=excluded)
        partial_lock = auxiliary_rules.LOCKS[report['selected_lock']] if report['lock_partial'] else ()
        picks = []
        for row in report['standard'] + report['optional']:
            rate = self.env['nodo.cost.auxiliary.price'].browse(row['rate_id'])
            model = rate.cad_model_id
            definition = model.definition or {}
            eligible = (model.state == 'available' and model.company_id == self.company_id
                        and row['code'] not in partial_lock
                        and definition.get('auxiliary') == [row['code'], row['variant']]
                        and definition.get('kind') != 'mesh' and definition.get('placement')
                        and row['unit'] == 'piece' and int(row['quantity']) == row['quantity'])
            if eligible:
                library[model.code] = definition
            picks.append(dict(code=model.code if model else row['code'], specification=row['variant_label'],
                              unit=row['unit'], quantity=row['quantity'] if row['unit'] != 'piece' else int(row['quantity']),
                              source_index=None, model_id=model.id or 0, version=model.version or 0, name=row['name'],
                              model_state='available' if eligible else 'pending' if model else 'unlinked'))
        return picks

    def _nodo_quote_lock(self):
        self.ensure_one()
        lock = auxiliary_rules.default_lock(self.nodo_height)
        stock = self.sudo().nodo_ae_stock_snapshot or {}
        if stock.get('excluded_auxiliary') and not any(row['code'] in auxiliary_rules.LOCKS.get(lock, ())
                                                      for row in stock['standard'] if row['type'] == 'auxiliary'):
            return ''
        return lock

    def _nodo_sync_draw_assembly(self):
        self.ensure_one()
        line = self.sudo()
        base, _pending = self._nodo_draw_basis()
        kind = line._nodo_sale_assembly_kind()
        if not base or (kind == 'single' and line.order_id.nodo_quote_stage != 'costing'):
            if line.nodo_draw_design_id:
                line._nodo_set_draw_design(base.browse())
            return
        rows = line._nodo_draw_selected_rows()
        company = line.company_id
        designs = self.env['nodo.draw.design'].sudo().with_company(company)
        catalog = self.env['nodo.cost.accessory.price'].sudo().with_company(company)._company_models([
            ('code', 'in', [row['code'] for row in rows if row['code']]),
        ])
        models_by_code = {}
        for model in catalog:
            models_by_code.setdefault(model.code, model)
        library, picks, picked_rows = dict(base.library), [], []
        a3_count = sum(row['quantity'] or 0 for row in rows if row['code'] == A3_CODE)
        for row in rows:
            if row.get('model_id'):
                model = catalog.browse(row['model_id']).exists().filtered(
                    lambda item: item.company_id == company and item.code == row['code'] and item.state != 'retired')
            else:
                model = models_by_code.get(row['code'])
            if row['issue']:
                continue
            signed_a3 = (kind == 'double' and row['code'] == A3_CODE and row['specification'] == A3_SPEC and a3_count == 1
                         and model and model.version == 1 and model.definition.get('assetHash') == A3_ASSET)
            unit = row.get('unit', 'piece')
            definition = model.definition if model else {}
            model_spec = definition.get('catalogSpecification') or DEFAULT_SPECIFICATION
            approved = (model and model.state == 'available' and definition.get('placement') and unit == 'piece'
                        and row['quantity'] == int(row['quantity']) and model_spec.casefold() == row['specification'].casefold())
            available = bool(signed_a3 or approved)
            row['candidate'] = available
            row['issue'] = '' if available else '待工程核对' if model else '待关联三维模型'
            if signed_a3:
                library[A3_CODE] = A3_TRIAL_RULE
            elif approved:
                library[model.code] = definition
            quantity = row['quantity'] if unit == 'metre' else int(row['quantity'])
            picks.append(dict(code=row['code'], specification=row['specification'], unit=unit,
                              quantity=quantity, source_index=None,
                              model_id=model.id if model else 0, version=model.version if model else 0,
                              name=model.name if model else row['name'],
                              model_state='available' if available else 'pending' if model else 'unlinked'))
            picked_rows.append(row)
        dimensions = dict(width=line.nodo_width, depth=line.nodo_depth, height=line.nodo_height)
        sheets = line._nodo_sale_sheets(base, kind)
        stock = line.nodo_ae_stock_snapshot or {}
        auxiliary = stock.get('auxiliary', [])
        excluded = stock.get('excluded_auxiliary', [])
        cabinet = CABINET_SOURCE[kind]
        source = f'{cabinet}/报价行/{line.id}'
        auxiliary_picks = line._nodo_quote_auxiliary_picks(base, dimensions, sheets, auxiliary, library, excluded=excluded)
        settings = dict(specification.initial(dict(dimensions, kind=kind)), **sheets, accessory_picks=picks,
                        auxiliary_picks=auxiliary_picks)
        ready, slots = [], []
        for index, pick in enumerate(picks + auxiliary_picks):
            if pick['model_state'] != 'available':
                continue
            mount = dict(code=pick['code'], face=library[pick['code']]['face'], quantity=pick['quantity'])
            if issues := specification.assemble(settings, ready + [mount], library):
                pick['model_state'] = 'pending'
                if index < len(picked_rows):
                    picked_rows[index].update(candidate=False, issue='；'.join(issues))
            else:
                ready.append(mount)
                slots.append(index)
        for instance in settings['instances']:
            old_row = instance['row']
            row = slots[old_row]
            instance.update(row=row, id=instance['id'].replace(f'a{old_row + 1}n', f'a{row + 1}n', 1))
        identity = [dimensions, sheets, library, picks, rows, *([auxiliary] if auxiliary else [])]
        choices = dict(items=auxiliary, lock=None)
        if excluded:
            choices['excluded_auxiliary'] = excluded
            identity.append(dict(excluded_auxiliary=excluded))
        # Preserve the identity of existing configurations unless the physical assembly expands.
        if any(pick['model_state'] == 'available' for pick in auxiliary_picks):
            identity.append(auxiliary_picks)
        signature = json.dumps(identity, ensure_ascii=False, sort_keys=True)
        version = hashlib.sha256(signature.encode()).hexdigest()[:30]
        existing = designs.search([('company_id', '=', company.id), ('source', '=', source),
                                   ('source_version', '=', version)], limit=1)
        if existing:
            if line.nodo_draw_design_id != existing:
                line._nodo_set_draw_design(existing)
            return
        # An engineering preview represents one cabinet. Sales quantity stays on the quotation.
        bom = specification.intake(dict(source=source, source_version=version, title=f'{cabinet} · {line.order_id.name}',
                                        kind=kind, quantity=1, lines=[], **dimensions))
        design = designs.create(dict(company_id=company.id, name=bom['title'], source=source, source_version=version,
                                     bom=bom, library=library, settings=settings,
                                     sale_assembly_preview=True, sale_assembly_rows=rows,
                                     auxiliary_choices=choices if auxiliary or excluded else False))
        # Persist the request in the same transaction as the saved selection. The cron
        # hands it to the worker after commit, including when the worker is offline.
        line._nodo_set_draw_design(design)
        design._create_sale_model_job()

    def _nodo_current_draw_design(self):
        self.ensure_one()
        design = self.nodo_draw_design_id
        if design:
            source = CABINET_SOURCE.get(design.bom.get('kind'))
            if (not source or design.company_id != self.company_id or design.source != f'{source}/报价行/{self.id}'
                    or not design.sale_assembly_preview):
                raise AccessError('装配版本不属于当前报价行。')
        return design

    def _nodo_draw_assembly_status(self, trial_draft=None, preview_quantity=None):
        self.ensure_one()
        line = self.sudo().with_company(self.company_id)
        base, pending = line._nodo_draw_basis()
        design = line._nodo_current_draw_design()
        job = design._sale_model_job() if base and design else self.env['nodo.draw.job']
        info = job._info() if job else {}
        state = info.get('state')
        issues = info.get('issues', [])
        status = pending or {
            'queued': '等待后台装配' if online() else '等待 CAD 服务恢复',
            'running': '后台装配中', 'done': '装配预览已生成' if not issues else '装配发现干涉',
            'failed': '后台装配失败',
        }.get(state, '保存选型后生成柜体预览')
        show_cost = has_role(self.env, COSTING, APPROVAL)
        rows, total, missing = [], Decimal(0), 0
        for saved in (design.sale_assembly_rows or []) if base and design else []:
            rate = self.env['nodo.cost.accessory.price'].sudo().browse(saved['rate_id']).exists()
            valid_price = rate and rate.company_id == line.company_id and rate.active and rate.price_per_unit > 0
            valid_choice = saved['issue'] not in ('待核对每台件数', '填写的型号与附件成本规格待核对')
            unit_price = Decimal(str(rate.price_per_unit)) if valid_price and valid_choice else None
            amount = unit_price * Decimal(str(saved['quantity'])) if unit_price is not None else None
            if amount is None:
                missing += 1
            else:
                total += amount
            if saved['candidate']:
                row_status = '已自动装配 · 待技术确认' if state == 'done' and not issues else status
            else:
                row_status = saved['issue']
            row = {key: saved[key] for key in ('attachment', 'name', 'code', 'specification', 'quantity')}
            row.update(unit=saved.get('unit', 'piece'), status=row_status,
                       price_state='待补价' if amount is None else '参考价' if rate.basis == 'reference' else '已取价')
            if show_cost:
                row.update(price=money(unit_price) if unit_price is not None else None,
                           amount=money(amount) if amount is not None else None, rate_id=rate.id if valid_price else None,
                           basis=rate.basis if valid_price else '', source=rate.source_note or '' if valid_price else '')
            rows.append(row)
        lock = line._nodo_quote_lock() if base and design else ''
        unlock_item = 'MS821 · 孔型、锁杆和扣座待核对' if lock == 'MS821' else ''
        saved_auxiliary = (line.nodo_ae_stock_snapshot or {}).get('auxiliary', [])
        costs = design._sale_cost_report(job, info, rows, money(total), missing, saved_auxiliary) if show_cost and base and design else None
        trial = self._nodo_cost_trial(design, job, info, costs, trial_draft, preview_quantity) if costs else None
        return dict(status=status, state=state, rows=rows, missing=missing, show_cost=show_cost,
                    subtotal=money(total) if show_cost else None, costs=costs, trial=trial, lock=unlock_item,
                    local_pricing=bool(trial and line._nodo_uses_local_ae_price()),
                    detail='；'.join(issues) or ('请技术人员查看计算记录。' if state == 'failed' else ''),
                    workbench=f'/odoo/technical-workbench?design={design.id}' if base and design and has_role(self.env, ENGINEERING) else None)


class SelectionAttachment(models.Model):
    _inherit = 'nodo.contract.selection.attachment'

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        if not internal_change():
            for line in records.line_id:
                line._nodo_sync_draw_assembly()
        return records

    def write(self, vals):
        before = self.line_id
        result = super().write(vals)
        if not internal_change() and vals.keys() & {'line_id', 'product_id', 'selected', 'quantity', 'quantity_pending', 'model_code'}:
            for line in before | self.line_id:
                line._nodo_sync_draw_assembly()
        return result

    def unlink(self):
        before = self.line_id
        result = super().unlink()
        if not internal_change():
            for line in before.exists():
                line._nodo_sync_draw_assembly()
        return result
