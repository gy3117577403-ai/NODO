from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.addons.nodo_contract.models.workflow import ADMIN, SALES, internal_change, require_role, workflow_change
from odoo.addons.nodo_contract.services.ae_selection import AE_CABINETS
from odoo.addons.nodo_contract.services.drawing_selection import DOOR_KEYS
from odoo.addons.nodo_contract_draw.models.sale_order import BODY_MATERIAL

from .base_models import BASE_PRESETS
from .product_configuration import AXES, configuration_values, selection_options


SOURCE_FIELDS = {'nodo_product_configuration_id', 'nodo_product_history_id', 'nodo_product_reuse_mode',
                 'nodo_product_apply_token', 'nodo_product_original_id'}
PHYSICAL_FIELDS = (*AXES, 'door_type', 'material', 'thickness_mm', 'base_height_mm', 'coating_type', 'display_color',
                   'accessory_selection_data')


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    nodo_product_source_id = fields.Many2one(
        'nodo.product.archive', string='产品档案来源', copy=False, readonly=True,
        check_company=True, ondelete='restrict',
    )

    def _nodo_quote_history_entries(self):
        return self.env['nodo.product.archive'].search([('version_id', 'in', self.nodo_quote_versions.ids)])

    def _nodo_quote_delete_blocker(self):
        if blocker := super()._nodo_quote_delete_blocker():
            return blocker
        history = self._nodo_quote_history_entries()
        if history and (
            self.search_count([('id', '!=', self.id), ('nodo_product_source_id', 'in', history.ids)], limit=1)
            or self.env['sale.order.line'].search_count([
                ('order_id', '!=', self.id), ('nodo_product_history_id', 'in', history.ids),
            ], limit=1)
        ):
            return '此报价的历史产品已被其他报价或订单复用，请先核对引用。'
        return ''

    def _nodo_quote_delete_records(self):
        return [('历史产品记录', self._nodo_quote_history_entries()), *super()._nodo_quote_delete_records()]

    def action_nodo_mark_sent(self):
        result = super().action_nodo_mark_sent()
        self.env['nodo.product.archive']._index_version(self.sudo().nodo_active_version_id, just_issued=True)
        return result

    def write(self, values):
        if 'nodo_product_source_id' in values and not internal_change():
            raise AccessError('产品档案来源由系统登记。')
        return super().write(values)

    @api.constrains('nodo_product_source_id', 'partner_id', 'company_id')
    def _check_nodo_product_source(self):
        for order in self.sudo().filtered('nodo_product_source_id'):
            source = order.nodo_product_source_id
            if source.customer_id != order.partner_id.commercial_partner_id or source.company_id != order.company_id:
                raise ValidationError('此配置属于来源客户。其他客户请从自己的产品档案发起报价。')

    @api.constrains('partner_id', 'company_id')
    def _check_nodo_configuration_customer(self):
        self.sudo().order_line._check_product_source_scope()

    def _nodo_product_stock(self, options, values):
        kind = options['kind']
        if DOOR_KEYS.get(values['door_type']) != AE_CABINETS[kind][1] or values['material'] not in BODY_MATERIAL:
            raise ValidationError('请核对模板的门型和箱体材质。')
        model = self.env['nodo.contract.drawing'].sudo().with_company(self.company_id)
        draft = model.new({'order_id': self.id, 'ae_selection_data': options})
        return draft._ae_stock_snapshot(values)

    def _nodo_apply_cabinet(self, line, product, values, drawing=None, candidate=None, *, stock=None, prepare=True):
        source = line.sudo()
        template = source.nodo_product_configuration_id
        history = source.nodo_product_history_id
        existing_stock = source.nodo_ae_stock_snapshot or {}
        base_key = existing_stock.get('base_model')
        if not drawing and (template or history or base_key) and stock is None:
            expected_product = (template or history).product_id if template or history else source.product_id
            if product != expected_product:
                raise UserError('请用所需柜型另加明细，当前行保留产品来源。')
            selected = configuration_values(values, quantity=values.get('quantity', 1))
            source_options = (template.options if template else history.ae_options if history
                              else selection_options(existing_stock['kind'], existing_stock))
            if source_options:
                stock = self._nodo_product_stock(source_options, selected)
                if base_key:
                    stock['base_model'] = base_key
            before = source._nodo_selection_values()
            if source.nodo_product_reuse_mode == 'exact' and any(before[key] != selected[key] for key in PHYSICAL_FIELDS):
                changes = {'nodo_product_reuse_mode': 'configuration'}
                if source.nodo_handoff_drawing_id == source.nodo_product_original_id:
                    changes['nodo_handoff_drawing_id'] = False
                with workflow_change():
                    source.write(changes)
            values = selected
        return super()._nodo_apply_cabinet(line, product, values, drawing, candidate, stock=stock, prepare=prepare)

    @api.readonly
    def get_product_sources(self, source_type, filters=None):
        self.ensure_one()
        self.check_access('read')
        require_role(self.env, SALES)
        if not self.nodo_contract or self.company_id != self.env.company:
            raise AccessError('请在报价所属公司调用产品。')
        if source_type == 'template':
            return self.env['nodo.product.configuration'].get_catalog(filters, self.id)
        if source_type == 'base':
            return self.env['nodo.product.configuration'].get_base_quote_options((filters or {}).get('query', ''))
        if source_type == 'history':
            return self.env['nodo.product.archive'].get_catalog(dict(filters or {}, customer=self.partner_id.commercial_partner_id.id))
        raise ValidationError('请选择产品模板或历史档案。')

    def apply_product_source(self, source_type, source_id, inputs=None):
        self.ensure_one()
        self._nodo_check_selection_edit()
        if self.company_id != self.env.company:
            raise AccessError('请在报价所属公司调用产品。')
        if self.nodo_quote_drawing_ids:
            raise UserError('当前报价已按图纸选型，请在独立报价中套用产品。')
        inputs = {} if inputs is None else inputs
        if not isinstance(inputs, dict) or set(inputs) - {*AXES, 'quantity', 'mode', 'token'}:
            raise ValidationError('请核对规格及数量。')
        document = self.partner_id.commercial_partner_id
        mode = inputs.get('mode') or 'configuration'
        template = history = False
        if source_type == 'base':
            if mode != 'configuration':
                raise ValidationError('基础模型按模板规格建单。')
            product, selected, addons = self.env['nodo.product.configuration']._base_quote_values(source_id)
        elif source_type == 'template':
            template = self.env['nodo.product.configuration']._entry(source_id)
            if not template._can_apply(document) or mode != 'configuration':
                raise AccessError('请选择当前客户可用的已启用模板。')
            product, selected, addons = template.product_id, template.sudo().selection, template.sudo().options
        elif source_type == 'history':
            history = self.env['nodo.product.archive']._entry(source_id)
            if (history.customer_id != document or not history._copy_ready() or mode not in ('exact', 'configuration')):
                raise AccessError('请选择当前客户已确认且有配置的产品版本。')
            if mode == 'exact' and (not history._reuse_ready() or not history._engineering_packet().get('measurements')):
                raise UserError('所选版本缺少可复用的同版成果，请选择「沿用配置」。')
            product, selected, addons = history.product_id, history.sudo().draft_selection, history.sudo().ae_options
        else:
            raise ValidationError('请选择产品模板或历史档案。')
        dimensions = {key: inputs[key] for key in AXES if key in inputs}
        checked = configuration_values(selected, dimensions, inputs.get('quantity', 1))
        if source_type == 'base' and any(checked[axis] != selected[axis] for axis in AXES):
            raise ValidationError('请先套用已定义的规格，其他尺寸在报价选型中核对。')
        if mode == 'exact' and any(checked[axis] != selected[axis] for axis in AXES):
            raise ValidationError('规格已修改，请选择「沿用配置」。')
        token = inputs.get('token') or False
        if token and (not isinstance(token, str) or len(token) > 64):
            raise ValidationError('此调用已失效，请重新选择产品。')
        duplicate = self.order_line.sudo().filtered(lambda item: token and item.nodo_product_apply_token == token)
        if duplicate:
            return {'line_id': duplicate.id}
        stock = self._nodo_product_stock(addons, checked) if addons else None
        if source_type == 'base':
            stock['base_model'] = source_id
        line = self._nodo_apply_cabinet(self.env['sale.order.line'], product, checked, stock=stock, prepare=False)
        with workflow_change():
            line.sudo().write(dict(nodo_product_configuration_id=template.id if template else False,
                                   nodo_product_history_id=history.id if history else False,
                                   nodo_product_reuse_mode=mode, nodo_product_apply_token=token))
        line._nodo_sync_draw_assembly()
        return {'line_id': line.id}

    @api.readonly
    def get_selection_table(self):
        result = super().get_selection_table()
        lines = {line.id: line for line in self.order_line.sudo()}
        for row in result['rows']:
            line = lines.get(row.get('line_id'))
            if line:
                row['product_source'] = line._nodo_product_origin()
        return result

    @api.readonly
    def get_nodo_sales_quote_cost_lines(self):
        result = super().get_nodo_sales_quote_cost_lines()
        lines = {line.id: line for line in self.order_line.sudo()}
        for row in result['rows']:
            source = lines[row['id']]._nodo_product_origin()
            if source and source['type'] == 'history':
                currency = self.currency_id
                tax_label = '含税' if result['tax_included'] else '未税'
                comparable = row['unit'] is not None and (source['currency'], source['tax_label']) == (currency.name, tax_label)
                source.update(current_currency=currency.name,
                              delta=currency.round(row['unit'] - source['price']) if comparable else None)
            row['product_source'] = source
        return result


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    nodo_product_configuration_id = fields.Many2one('nodo.product.configuration', readonly=True, copy=False,
                                                   check_company=True, ondelete='restrict', groups=ADMIN)
    nodo_product_history_id = fields.Many2one('nodo.product.archive', readonly=True, copy=False,
                                             check_company=True, ondelete='restrict', groups=ADMIN)
    nodo_product_reuse_mode = fields.Selection([('configuration', '沿用配置'), ('exact', '原样复购')],
                                               readonly=True, copy=False, groups=ADMIN)
    nodo_product_apply_token = fields.Char(readonly=True, copy=False, groups=ADMIN)
    nodo_product_original_id = fields.Many2one('nodo.contract.handoff.drawing', readonly=True, copy=False,
                                               check_company=True, ondelete='set null', groups=ADMIN)
    _unique_product_apply = models.Constraint('UNIQUE(order_id, nodo_product_apply_token)', '该产品配置已加入报价。')

    @api.model_create_multi
    def create(self, vals_list):
        if not internal_change() and (any(SOURCE_FIELDS & vals.keys() for vals in vals_list)
                                      or any(f'default_{key}' in self.env.context for key in SOURCE_FIELDS)):
            raise AccessError('产品配置来源由报价选型流程登记。')
        return super().create(vals_list)

    def write(self, vals):
        if not internal_change() and SOURCE_FIELDS & vals.keys():
            raise AccessError('产品配置来源由报价选型流程登记。')
        return super().write(vals)

    @api.constrains('nodo_product_configuration_id', 'nodo_product_history_id', 'order_id')
    def _check_product_source_scope(self):
        for line in self.sudo():
            source = line.nodo_product_configuration_id or line.nodo_product_history_id
            if source and (source.company_id != line.company_id or source.customer_id
                           and source.customer_id != line.order_id.partner_id.commercial_partner_id):
                raise ValidationError('此配置属于其他客户，无法换到当前报价。')

    def _nodo_product_origin(self):
        self.ensure_one()
        line = self.sudo()
        if template := line.nodo_product_configuration_id:
            return dict(type='template', id=template.id, name=template.name, version=f'T{template.number:02d}')
        if archive := line.nodo_product_history_id:
            design = line.nodo_draw_design_id
            job = design._sale_model_job() if design else False
            reused = bool(job and job.nodo_reused_files)
            return dict(type='history', id=archive.id, name=archive.version_id.name, mode=line.nodo_product_reuse_mode,
                        reused=reused, price=archive.unit_price, currency=archive.currency_code,
                        tax_label='含税' if archive.tax_included else '未税')
        key = (line.nodo_ae_stock_snapshot or {}).get('base_model')
        if key in BASE_PRESETS:
            preset = BASE_PRESETS[key]
            header = self.env['nodo.product.configuration']._base_header(key, preset)
            return dict(type='base', id=key, name=header['name'], specification=header['specification'])
        return False

    def _nodo_attach_repeat_original(self):
        self.ensure_one()
        line = self.sudo()
        archive = line.nodo_product_history_id
        packet = (archive.version_id.nodo_handoff_snapshot or {}).get(str(archive.source_line_id), {})
        drawing = packet.get('drawing', {})
        if not drawing.get('id') or line.nodo_handoff_drawing_id:
            return
        originals = self.env['nodo.contract.handoff.drawing'].sudo()
        source = originals.search([('id', '=', drawing['id']), ('company_id', '=', line.company_id.id),
                                   ('line_id', '=', archive.source_line_id), ('digest', '=', drawing['digest'])], limit=1)
        if source:
            original = originals._archive(line, source.number, source.revision, source.filename, source.pdf,
                                          source.requirements, expected_digest=drawing['digest'])
            with workflow_change():
                line.write({'nodo_handoff_drawing_id': original.id, 'nodo_product_original_id': original.id})

    def _nodo_handoff_snapshot(self):
        packet = super()._nodo_handoff_snapshot()
        if source := self._nodo_product_origin():
            packet['product_source'] = source
        return packet
