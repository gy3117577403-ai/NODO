import re

from odoo import api, fields, models
from odoo.exceptions import UserError

from odoo.addons.nodo_contract.models.workflow import ADMIN, COSTING, has_role, require_role
from odoo.addons.nodo_draw.models import specification
from odoo.addons.nodo_draw.models.workbench import online, read_json

from .cost_trial import trial_fingerprint
from .release_artifacts import digest


class DrawDesign(models.Model):
    _inherit = 'nodo.draw.design'

    sale_quote_requested = fields.Boolean(string='已生成报价工程', readonly=True, copy=False)

    def _sale_quote_line(self):
        lines = self.env['sale.order.line'].sudo()
        if not self.sale_assembly_preview or self.company_id != self.env.company:
            return lines.browse()
        line = lines.search([('nodo_draw_design_id', '=', self.id), ('company_id', '=', self.company_id.id)], limit=1)
        return line if line and line._nodo_current_draw_design() == self.sudo() else lines.browse()

    def _sale_quote_open(self, expected):
        self._check_quote_design(expected)
        line = self._sale_quote_line()
        if not line:
            raise UserError('此柜体已换版，请从原报价打开当前技术工程。')
        order = line.order_id
        order._nodo_lock()
        if (order.nodo_quote_stage != 'costing' or order.nodo_customer_feedback == 'lost' or order.state == 'cancel'
                or line._nodo_current_draw_design() != self.sudo()):
            raise UserError('此报价当前不能修改技术核算工程。')
        self._lock_design_revision(expected)
        return line

    def action_nodo_generate_quote_drawings(self, expected, holes):
        line = self._sale_quote_open(expected)
        if not isinstance(holes, list):
            raise UserError('请核对当前版本的孔位。')
        if not online():
            raise UserError('CAD 计算服务尚未就绪，请启动本机技术工作台服务后重试。')
        settings = self.settings
        try:
            # Sales owns size, stock and selections. Only engineering holes come from this request.
            checked = specification.edit(dict(settings, instances=[]), dict(settings, holes=holes, matches={}), [], {})
        except ValueError as error:
            raise UserError(str(error)) from error
        if checked['holes'] != settings['holes']:
            self.sudo().write(dict(settings=dict(settings, holes=checked['holes']), edit_number=self.edit_number + 1))
            line.order_id._nodo_clear_price()
        design = self.sudo()
        if not design.sale_quote_requested:
            design.sale_quote_requested = True
        order = line.order_id
        lines = order.order_line.filtered(lambda item: not item.display_type)
        if order.document_tax_mode != 'tax_included' and all(item._nodo_uses_local_ae_price() for item in lines):
            order._nodo_write({'document_tax_mode': 'tax_included'})
        model = design._sale_model_job()
        if not model or model._info()['state'] == 'failed':
            model = design._create_sale_model_job()
        design._prepare_sale_sheet_usage(model)
        usage = design._current_sale_usage(model)
        if usage and usage._info()['state'] == 'failed':
            design._request_sale_sheet_usage()
        return True

    def _sale_quote_output(self):
        model = self._sale_model_job()
        info = model._info() if model else {}
        usage = self._current_sale_usage(model)
        mesh_ready = info.get('state') == 'done' and 'mesh' in info.get('files', ()) and not info.get('issues')
        output = usage._info() if usage else {}
        return model, usage, mesh_ready, output

    def _sale_quote_flats(self, usage):
        measurements, _parameters, _profile = self._native_sheet_inputs(usage.id, shared=True)
        folder = usage._folder()
        status = read_json(folder / 'status.json')
        run = status.get('run', '')
        if not re.fullmatch(r'run-[0-9a-f]{32}', run):
            raise UserError('同版展开图文件尚未就绪。')
        result = []
        for row in measurements['rows']:
            key = row['key']
            name = status.get('files', {}).get(key)
            if not re.fullmatch(r'[a-z_]+', key) or name != f'{key}.svg':
                raise UserError('同版展开图文件尚未齐备，请重新生成。')
            path = folder / run / name
            if not path.is_file():
                raise UserError('同版展开图文件尚未齐备，请重新生成。')
            result.append((row, path))
        return result

    def action_nodo_confirm_quote_flats(self, expected, usage_id):
        self._sale_quote_open(expected)
        _model, usage, mesh_ready, output = self._sale_quote_output()
        if not mesh_ready or usage.id != usage_id or output.get('state') != 'done':
            raise UserError('请打开当前柜体的同版板件展开后再确认。')
        flats = self._sale_quote_flats(usage)
        if not usage.sudo().nodo_quote_flat_review and any(row['needs_review'] for row, _path in flats):
            usage.sudo().nodo_quote_flat_review = dict(
                edit=self.edit_number, user=self.env.uid, time=fields.Datetime.to_string(fields.Datetime.now()),
            )
        return True

    def _sale_sheet_costs(self, model, info):
        costs = super()._sale_sheet_costs(model, info)
        usage = self._current_sale_usage(model)
        review = usage.sudo().nodo_quote_flat_review
        if review and costs.get('review_count'):
            costs['rows'] = [dict(row, needs_review=False, area_review=review) if row['needs_review'] else row
                             for row in costs['rows']]
            costs.update(review_count=0, label=' · '.join(label for label in costs['label'].split(' · ')
                                                        if not label.endswith('面积待校核')))
        return costs

    def _assembly_lines(self):
        picks = self.settings.get('auxiliary_picks')
        if picks is None and (line := self._sale_quote_line()):
            dimensions = {key: self.settings[key] for key in ('width', 'depth', 'height')}
            stock = line.nodo_ae_stock_snapshot or {}
            picks = line._nodo_quote_auxiliary_picks(self.sudo(), dimensions, self.settings, stock.get('auxiliary', []),
                                                     dict(self.library), excluded=stock.get('excluded_auxiliary', ()))
            picks = [dict(pick, model_state='pending' if pick['version'] else 'unlinked') for pick in picks]
        return ([dict(row, sale_category='附件') for row in super()._assembly_lines()] if self.sale_assembly_preview
                else super()._assembly_lines()) + [dict(self._accessory_assembly_line(pick), sale_category='辅料')
                                                  for pick in picks or []]

    def workspace(self):
        result = super().workspace()
        if not self.sale_assembly_preview:
            return result
        result['jobs'] = [item for item in result['jobs'] if item['edit_number'] == self.edit_number]
        if not (line := self._sale_quote_line()):
            return result
        order = line.order_id
        model, usage, mesh_ready, output = self._sale_quote_output()
        active = order.nodo_quote_stage == 'costing' and order.nodo_customer_feedback != 'lost' and order.state != 'cancel'
        result['sale_quote'] = dict(
            number=order.name, line=line.id, stage=order.nodo_quote_stage, active=active,
            url=f'/odoo/sales/{order.id}' if order.with_user(self.env.uid).sudo(False).has_access('read') else '',
            mesh_ready=mesh_ready, usage=usage.id or None, draw_state=output.get('state', 'waiting'),
            drawing_ready=mesh_ready and output.get('state') == 'done' and len(output.get('files', ())) > 1,
            review=bool(usage.sudo().nodo_quote_flat_review), model=model.id or None,
            posted=bool(order.nodo_active_version_id.nodo_quote_engineering),
        )
        return result

    def action_nodo_post_engineering_quote(self, expected, model_id, basis_fingerprint):
        require_role(self.env, COSTING)
        selected = self._sale_quote_open(expected).with_user(self.env.uid).sudo(False)
        order = selected.order_id
        order._nodo_check_cost_edit()
        summary = self.workbench_quote_summary(expected, model_id)
        if (not summary.get('current') or summary['values']['model'] != model_id
                or summary['basis_fingerprint'] != basis_fingerprint):
            raise UserError('请保存当前柜体的同版核算结果后再回填。')
        self.sudo().sale_quote_requested = True
        order.action_nodo_calculate()
        return {'type': 'ir.actions.act_url', 'url': f'/odoo/sales/{order.id}', 'target': 'self'}


class DrawJob(models.Model):
    _inherit = 'nodo.draw.job'

    nodo_quote_flat_review = fields.Json(string='报价展开核对', readonly=True, copy=False, groups=ADMIN)


class QuoteVersion(models.Model):
    _inherit = 'nodo.contract.quote.version'

    nodo_quote_engineering = fields.Json(string='同版报价图归档', readonly=True, copy=False, groups=ADMIN)

    def _nodo_quote_engineering_files(self):
        root = f'/nodo/contract/quote-workbench/{self.order_id.id}/version/{self.id}/source'
        return [dict(id=file.id, name=file.name, edit=packet['edit'], url=f'{root}/{file.id}')
                for packet in self.sudo().nodo_quote_engineering or [] for row in packet['drawings']
                if (file := self.sudo()._nodo_workbench_source(row['attachment_id']))]

    def _nodo_archive_snapshot(self):
        snapshot = super()._nodo_archive_snapshot()
        snapshot['engineering_drawings'] = self._nodo_quote_engineering_files()
        return snapshot

    def _nodo_store_quote_engineering(self, packages):
        self.ensure_one()
        archive = []
        for line_id, (design, model, usage, flats) in packages.items():
            files = self.env['ir.attachment'].create([
                dict(name=f'{row["code"]}-{row["name"]}-展开.svg', raw=path.read_bytes(), type='binary',
                     company_id=self.company_id.id, res_model=self._name, res_id=self.id)
                for row, path in flats
            ])
            drawing_entries = [dict(line_id=line_id, attachment_id=file.id, kind='svg', category='unfold',
                                    sha256=digest(file.raw.content)) for file in files]
            self.nodo_workbench_drawings = (self.nodo_workbench_drawings or []) + drawing_entries
            archive.append(dict(line=line_id, edit=design.edit_number, model=model.id, usage=usage.id,
                                source_version=design.source_version, review=usage.nodo_quote_flat_review,
                                drawings=drawing_entries))
        self.nodo_quote_engineering = archive
        for item in self.env['nodo.contract.quote.model.archive']._for_version(self):
            if item.source_line_id in packages and not item._take_model('original', self.env.uid):
                raise UserError(item.issue or '同版三维归档失败，请重新核对工程成果。')


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _nodo_quote_engineering_packages(self):
        packages = {}
        for line in self.sudo().order_line.filtered(lambda item: not item.display_type):
            if not line._nodo_uses_local_ae_price():
                raise UserError(f'{line.product_id.name} 的同版计价规则待核对。')
            design = line._nodo_current_draw_design()
            if not design:
                raise UserError('本单还有柜体明细待生成报价图。')
            model, usage, mesh_ready, output = design._sale_quote_output()
            if not mesh_ready or output.get('state') != 'done':
                raise UserError('本单还有柜体明细待生成同版展开图。')
            line._nodo_ae_price_result()
            packages[line.id] = (design, model, usage, design._sale_quote_flats(usage))
        return packages

    def action_nodo_calculate(self):
        self.ensure_one()
        if not self.nodo_contract or not self.sudo().order_line.nodo_draw_design_id.filtered('sale_quote_requested'):
            return super().action_nodo_calculate()
        self._nodo_check_cost_edit()
        packages = self._nodo_quote_engineering_packages()
        active = self.sudo().nodo_active_version_id
        if active.nodo_quote_engineering:
            try:
                self._nodo_current_version()
                return {'type': 'ir.actions.client', 'tag': 'reload'}
            except UserError:
                pass
        result = super().action_nodo_calculate()
        self.sudo().nodo_active_version_id._nodo_store_quote_engineering(packages)
        return result

    @api.readonly
    def get_nodo_sales_quote_cost_lines(self):
        result = super().get_nodo_sales_quote_cost_lines()
        if result.get('formal'):
            result['formal']['engineering_drawings'] = self.sudo().nodo_active_version_id._nodo_quote_engineering_files()
        return result
