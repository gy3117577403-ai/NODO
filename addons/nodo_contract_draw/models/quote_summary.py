from decimal import Decimal

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from odoo.addons.nodo_contract.models.quote_deletion import deleting_quote
from odoo.addons.nodo_contract.models.workflow import APPROVAL, COSTING, COST_GROUPS, has_role, require_role
from odoo.addons.nodo_contract.services.quote_price import checked_number
from odoo.addons.nodo_draw_cost.models.accessory_quote import price_key
from odoo.addons.nodo_draw_cost.models.auxiliary_cost import money

from .cost_trial import PRICING_RATES, calculate_trial, saved_legacy_labor, trial_fingerprint, trial_options


class DesignCostVersion(models.Model):
    _name = 'nodo.draw.quote.cost.version'
    _description = '柜体报价核算版本'
    _order = 'number desc'
    _rec_name = 'number'
    _check_company_auto = True

    design_id = fields.Many2one('nodo.draw.design', required=True, index=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one(related='design_id.company_id', store=True, index=True)
    number = fields.Integer(required=True)
    fingerprint = fields.Char(required=True, groups=COST_GROUPS)
    payload = fields.Json(required=True, groups=COST_GROUPS)
    basis_snapshot = fields.Json(required=True, groups=COST_GROUPS)
    _unique_number = models.Constraint('UNIQUE(design_id, number)', '该柜体的核算版次已存在。')

    def write(self, vals):
        raise UserError('已保存的核算版本只读。')

    @api.ondelete(at_uninstall=False)
    def _unlink_except_uninstall(self):
        if not deleting_quote():
            raise UserError('已保存的核算版本须保留。')

    def _header(self):
        self.ensure_one()
        return dict(id=self.id, name=f'V{self.number:02}', quantity=self.payload['quantity'],
                    mode=self.payload['options']['mode'])


class DrawDesign(models.Model):
    _inherit = 'nodo.draw.design'

    quote_cost_sequence = fields.Integer(readonly=True, copy=False)

    def _check_quote_design(self, expected=None):
        self._check_read()
        if self.company_id != self.env.company:
            raise AccessError('请切换到柜体所属公司后核对成本。')
        if expected is not None and expected != self.edit_number:
            raise UserError('柜体版次已变化，请重新打开后再核对。')

    def _quote_sale_line(self):
        line = self.env['sale.order.line'].search([('nodo_draw_design_id', '=', self.id)], limit=1)
        if not line or line.sudo()._nodo_current_draw_design().id != self.id:
            raise UserError('当前柜体已不在可核算的销售报价行，请从报价重新打开。')
        return line.order_id._nodo_draw_assembly_line(line.id)

    def _quote_basis_snapshot(self, costs, accessories, usage):
        sheet = costs['sheet']
        rates = self.env['nodo.cost.sheet.price']._rates_for(
            self.company_id, [tuple(row['stock']) for row in sheet.get('rows', [])])
        board_rows = []
        for row in sheet.get('rows', []):
            rate = rates.get(tuple(row['stock']))
            board_rows.append(dict(row, price_source=rate.source_note or '' if rate else ''))
        return dict(
            design=self.name, edit=self.edit_number, source_version=self.source_version,
            size=[self.settings[key] for key in ('width', 'depth', 'height')],
            sheet_usage=usage.id or None,
            costs=dict(costs, sheet=dict(sheet, rows=board_rows),
                       accessory=dict(costs['accessory'], rows=accessories)),
        )

    def _quote_design_measurements(self, model_id):
        jobs = self.env['nodo.draw.job']
        if not model_id:
            return jobs, {}, jobs
        try:
            model = self._coating_source(id=model_id)
        except UserError:
            return jobs, {}, jobs
        usage = jobs.search([
            ('design_id', '=', self.id), ('edit_number', '=', self.edit_number),
            ('operation', '=', 'sheet_usage'), ('preview_user_id', '=', self.env.uid),
        ], order='id desc').filtered(lambda item: item.payload.get('model_token') == model.token)[:1]
        return model, model._info(), usage

    def _quote_design_coating(self, model):
        stored = self.coating_plan or {}
        measured = stored.get('cost_measurement')
        # Older plans can still be priced using the exact geometry already calculated in this session.
        if not measured and model and stored.get('model_token') == model.token:
            geometries = self.env['nodo.draw.job'].search([
                ('design_id', '=', self.id), ('edit_number', '=', self.edit_number),
                ('operation', '=', 'coating_geometry'), ('preview_user_id', '=', self.env.uid),
            ], order='id desc')
            for geometry in geometries:
                if geometry.payload.get('model_token') == model.token and geometry._info()['state'] == 'done':
                    measured = self._read_coating_geometry(geometry)
                    if measured['signature'] == stored['geometry']:
                        break
        return self._cabinet_coating_costs(model, measured)

    def _quote_design_trial(self, model_id, draft, quantity):
        versions = self.env['nodo.draw.quote.cost.version'].search([('design_id', '=', self.id)])
        latest = versions[:1]
        previous = latest.payload or {}
        options = (previous.get('options') or dict(mode='auto', manual=None)) if draft is None else trial_options(draft)
        quantity = previous.get('quantity', self.bom['quantity']) if quantity is None else quantity
        if not checked_number(quantity) or quantity < 1 or quantity != int(quantity):
            raise ValidationError('试算台数须为正整数。')
        quantity = int(quantity)
        model, info, usage = self._quote_design_measurements(model_id)
        sheet = self._cabinet_sheet_costs(model, info, usage, shared=False)
        auxiliary = self._cabinet_auxiliary_costs(standard_only=False)
        selected = self.accessory_quote()
        offers = {(price_key(row), row['unit']): row for row in selected['offers'] if row.get('id')}
        accessories = [
            dict(row, rate_id=(offers.get((price_key(row), row.get('unit')), {}).get('id') if not row['issue'] else None))
            for row in selected['rows']
        ]
        accessory = dict(amount=selected['subtotal'], label=(
            f"{selected['missing']} 项待补价或核对" if selected['missing'] else
            '含参考价' if selected['reference'] else '' if accessories else '未选配'))
        costs = self._cabinet_cost_rollup(sheet, auxiliary, accessory, self._quote_design_coating(model),
                                          selected['missing'])
        legacy = saved_legacy_labor(previous, self, model, info, quantity) if draft is None else None
        values = calculate_trial(self, model, info, costs, options, quantity, accessories, legacy_labor=legacy)
        basis = self._quote_basis_snapshot(costs, accessories, usage)
        fingerprint = trial_fingerprint(values)
        editable = has_role(self.env, COSTING)
        trial = dict(values=values, fingerprint=fingerprint,
                     versions=[version._header() for version in versions],
                     current=latest._header() if latest and latest.fingerprint == fingerprint else None,
                     editable=editable, can_save=bool(editable and values['labor'].get('key')
                                                      and not values.get('pricing', {}).get('error')))
        return self._quote_summary_view(trial, basis, latest)

    def _quote_summary_view(self, trial, basis, latest, *, sale=None):
        previous_basis = latest.basis_snapshot if latest else {}
        current = trial['current'] if previous_basis == basis else None
        return dict(allowed=True, can_preview=has_role(self.env, COSTING),
                    **dict(trial, current=current), basis=basis, sale=sale,
                    rates=PRICING_RATES,
                    basis_fingerprint=trial_fingerprint(basis),
                    updated=bool(latest and not current), legacy=bool(latest and not previous_basis))

    @api.readonly
    def workbench_quote_summary(self, expected, model_id, draft=None, quantity=None):
        self._check_quote_design(expected)
        if not has_role(self.env, COSTING, APPROVAL):
            return dict(allowed=False)
        if draft is not None or quantity is not None:
            require_role(self.env, COSTING)
        if not self.sale_assembly_preview:
            return self._quote_design_trial(model_id, draft, quantity)
        if quantity is not None:
            raise ValidationError('关联设计按销售报价行的台数核算。')
        line = self._quote_sale_line()
        order = line.order_id
        result = order.get_nodo_draw_assembly(line.id, draft)
        if not result['costs']:
            raise UserError(result['status'])
        basis = self._quote_basis_snapshot(result['costs'], result['rows'], self.sale_sheet_usage_id)
        latest = line.nodo_draw_cost_version_id
        local = result['local_pricing']
        result = self._quote_summary_view(result['trial'], basis, latest,
                                          sale=dict(id=order.id, name=order.name, stage=order.nodo_quote_stage))
        if not local:
            result['return_issue'] = '先生成报价图与核算，再将完整核算回填原报价。'
        elif result['editable'] and draft is None:
            _job, _usage, mesh_ready, output = self.sudo()._sale_quote_output()
            issue = ''
            if not mesh_ready or output.get('state') != 'done':
                issue = '待生成当前柜体的三维和展开图。'
            else:
                try:
                    line.sudo()._nodo_ae_price_result()
                except UserError as error:
                    issue = error.args[0]
            result['return_issue'] = issue
            result['can_post'] = not issue and bool(result['current'])
        return result

    @api.readonly
    def read_workbench_quote_version(self, version_id):
        require_role(self.env, COSTING, APPROVAL)
        self._check_quote_design()
        if self.sale_assembly_preview:
            line = self._quote_sale_line()
            return line.order_id.read_nodo_cost_trial(line.id, version_id)
        version = self.env['nodo.draw.quote.cost.version'].search([
            ('design_id', '=', self.id), ('id', '=', version_id),
        ], limit=1)
        if not version:
            raise AccessError('核算版本不属于当前柜体。')
        return dict(header=version._header(), values=version.payload, basis=version.basis_snapshot)

    def save_workbench_quote_version(self, expected, model_id, draft, quantity, fingerprint, basis_fingerprint):
        require_role(self.env, COSTING)
        self._check_quote_design(expected)
        if not isinstance(basis_fingerprint, str) or len(basis_fingerprint) != 64:
            raise ValidationError('请先重算并核对当前成本依据。')
        if self.sale_assembly_preview:
            if quantity is not None:
                raise ValidationError('关联设计按销售报价行的台数核算。')
            line = self._quote_sale_line()
            return line.order_id._save_nodo_cost_trial(line.id, draft, fingerprint, basis_fingerprint=basis_fingerprint)
        self._lock_editor(expected)
        trial = self._quote_design_trial(model_id, draft, quantity)
        if error := trial['values'].get('pricing', {}).get('error'):
            raise ValidationError(error)
        if not trial['can_save']:
            raise UserError('请保存柜体规格并更新同版三维模型。')
        if (fingerprint, basis_fingerprint) != (trial['fingerprint'], trial['basis_fingerprint']):
            raise UserError('数量、版次或成本依据已变化，请刷新后重新核对。')
        if trial['current']:
            return trial['current']
        number = self.quote_cost_sequence + 1
        self.sudo().write({'quote_cost_sequence': number})
        return self.env['nodo.draw.quote.cost.version'].sudo().create(dict(
            design_id=self.id, number=number, fingerprint=fingerprint,
            payload=trial['values'], basis_snapshot=trial['basis'],
        ))._header()
