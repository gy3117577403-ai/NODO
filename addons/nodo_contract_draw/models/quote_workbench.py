from collections import defaultdict
from decimal import Decimal

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain

from odoo.addons.nodo_contract.models.workflow import ADMIN, APPROVAL, COSTING, SALES, has_role, require_role
from odoo.addons.nodo_contract.services.quote_price import COATINGS
from odoo.addons.nodo_draw.models.workbench import online
from odoo.addons.nodo_draw_cost import auxiliary_rules
from odoo.addons.nodo_draw_cost.models.auxiliary_cost import money

from .order_handoff import UNIT_LABELS
from .sale_order import ENGINEERING


PAGE_SIZE = 18
MODEL_STATES = {
    'setup': ('待匹配模板', 'pending'),
    'new': ('待生成', 'pending'),
    'offline': ('等待 CAD 恢复', 'pending'),
    'queued': ('排队中', 'progress'),
    'running': ('建模中', 'progress'),
    'review': ('装配待核对', 'pending'),
    'ready': ('三维已就绪', 'ready'),
    'failed': ('建模失败', 'danger'),
}


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _nodo_check_quote_workbench(self):
        self.ensure_one()
        require_role(self.env, SALES, COSTING, APPROVAL, ENGINEERING)
        self.check_access('read')
        if not self.nodo_contract or self.company_id != self.env.company:
            raise AccessError('请在报价所属公司查看建模与核算。')

    def action_nodo_submit_costing(self):
        self._nodo_check_quote_workbench()
        require_role(self.env, SALES)
        self._nodo_lock()
        if self.nodo_quote_stage != 'costing':
            super().action_nodo_submit_costing()
        self._nodo_prepare_quote_workbench()
        return self._nodo_quote_workbench_action()

    def action_nodo_open_quote_workbench(self):
        self._nodo_check_quote_workbench()
        if (self.nodo_quote_stage == 'costing' and self.nodo_customer_feedback != 'lost' and self.state != 'cancel'
                and has_role(self.env, SALES, COSTING)):
            self._nodo_prepare_quote_workbench()
        return self._nodo_quote_workbench_action()

    def _nodo_quote_workbench_action(self):
        designs = self.sudo().order_line.filtered('nodo_draw_design_id').mapped('nodo_draw_design_id')
        if designs and has_role(self.env, ENGINEERING):
            return {'type': 'ir.actions.act_url', 'target': 'self',
                    'url': f'/odoo/technical-workbench?design={designs[0].id}'}
        lines = self.sudo().order_line.filtered(lambda line: not line.display_type)
        labels = [MODEL_STATES[line._nodo_workbench_model()[0]][0] for line in lines]
        status = '、'.join(dict.fromkeys(labels))
        message = f'技术工作台已收到 {self.name}，当前{status}。'
        if not designs:
            message = '；'.join(dict.fromkeys(line._nodo_draw_basis()[1] for line in lines)) or '待技术匹配柜体模板。'
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'type': 'info' if designs else 'warning', 'message': message,
                           'next': {'type': 'ir.actions.client', 'tag': 'reload'}}}

    def _nodo_prepare_quote_workbench(self, retry_line=None):
        self._nodo_check_quote_workbench()
        self._nodo_check_stage(('costing',), SALES, COSTING)
        self._nodo_lock()
        self._nodo_check_stage(('costing',), SALES, COSTING)
        if self.state == 'cancel':
            raise UserError('此报价已取消。')
        lines = retry_line or self.order_line.filtered(lambda line: not line.display_type)
        for line in lines.sudo():
            # Matching designs and their jobs are pinned to this confirmed selection.
            if not line._nodo_current_draw_design():
                line._nodo_sync_draw_assembly()
            design = line._nodo_current_draw_design()
            if not design:
                continue
            job = design._sale_model_job()
            if not job or (retry_line and job._info()['state'] == 'failed'):
                job = design._create_sale_model_job()
            design._prepare_sale_sheet_usage(job)

    def action_nodo_prepare_quote_workbench_line(self, line_id):
        line = self._nodo_draw_assembly_line(line_id)
        if line.display_type:
            raise UserError('请选择报价的柜体明细。')
        self._nodo_prepare_quote_workbench(line)
        return True

    @api.model
    @api.readonly
    def get_nodo_quote_workbench(self, scope='current', query='', page=0):
        require_role(self.env, SALES, COSTING, APPROVAL)
        if scope not in ('current', 'history') or not isinstance(query, str) or type(page) is not int or page < 0:
            raise ValidationError('请选择有效的核算筛选。')
        domain = Domain('nodo_contract', '=', True) & Domain('company_id', '=', self.env.company.id)
        domain &= Domain('state', '!=', 'cancel')
        if scope == 'current':
            domain &= Domain('nodo_quote_stage', '=', 'costing') & Domain('nodo_customer_feedback', '!=', 'lost')
        else:
            domain &= Domain('nodo_quote_versions', '!=', False)
        if query := query.strip()[:120]:
            domain &= (Domain('name', 'ilike', query) | Domain('partner_id.name', 'ilike', query)
                       | Domain('order_line.product_id.name', 'ilike', query))
        total = self.search_count(domain)
        page = min(page, max(0, (total - 1) // PAGE_SIZE))
        orders = self.search(domain, order='id desc', offset=page * PAGE_SIZE, limit=PAGE_SIZE)
        return dict(rows=[order._nodo_quote_workbench_row() for order in orders], page=page, total=total, size=PAGE_SIZE)

    def _nodo_quote_original_configured(self):
        return bool(self.env['ir.config_parameter'].sudo().get_str(f'nodo_contract.pricing.config.{self.company_id.id}'))

    def _nodo_quote_workbench_row(self):
        order = self.sudo()
        lines = order.order_line.filtered(lambda line: not line.display_type)
        version = order.nodo_active_version_id
        missing_source = any(not line._nodo_uses_local_ae_price() for line in lines) and not self._nodo_quote_original_configured()
        price = ('已核算', 'ready') if version else ('价源待接入', 'pending') if missing_source else ('待核算', 'pending')
        models = [line._nodo_workbench_model()[0] for line in lines] if self.nodo_quote_stage == 'costing' else []
        priority = ('failed', 'setup', 'review', 'offline', 'running', 'queued', 'new', 'ready')
        model = next((MODEL_STATES[state] for state in priority if state in models), ('按报价版本查看', 'muted'))
        return dict(id=self.id, number=self.name, customer=self.partner_id.commercial_partner_id.display_name,
                    owner=self.user_id.name, stage=self.nodo_quote_stage, version=f'V{version.number}' if version else '',
                    lines=len(lines), cabinet=lines[:1].product_id.name or '', spec=lines[:1].nodo_specification or '',
                    quantity=sum(lines.mapped('product_uom_qty')), model=model, price=price)

    def _nodo_workbench_version(self, version_id):
        version = self.sudo().nodo_quote_versions.filtered(lambda row: row.id == version_id)
        if not version:
            raise AccessError('报价版本不属于当前单据。')
        return version

    @api.readonly
    def get_nodo_quote_workbench_detail(self, version_id=None):
        self._nodo_check_quote_workbench()
        order = self.sudo().with_company(self.company_id)
        versions = order.nodo_quote_versions.sorted('number', reverse=True)
        costing = self.nodo_quote_stage == 'costing' and self.nodo_customer_feedback != 'lost' and self.state != 'cancel'
        show_cost = has_role(self.env, COSTING, APPROVAL)
        if version_id is None and not costing and versions:
            version_id = (order.nodo_active_version_id or versions[0]).id
        version = self._nodo_workbench_version(version_id) if version_id is not None else None
        if version:
            rows = self._nodo_workbench_history_rows(version, show_cost)
        elif costing:
            drawings = defaultdict(list)
            for drawing in order.nodo_quote_drawing_ids:
                drawings[drawing.order_line_id.id].append(drawing._nodo_workbench_drawing())
            rows = [line.with_user(self.env.uid)._nodo_workbench_live_row(drawings[line.id], show_cost)
                    for line in order.order_line if not line.display_type]
        else:
            rows = []
        return dict(
            order=self._nodo_quote_workbench_row(), rows=rows, selected_version=version.id if version else None,
            versions=[dict(id=item.id, label=f'V{item.number}') for item in versions],
            show_cost=show_cost, tax_included=self.document_tax_mode == 'tax_included' if not version
            else version.customer_document.get('tax_included'),
            can_prepare=costing and not version and has_role(self.env, SALES, COSTING),
            can_calculate=costing and not version and not order.nodo_active_version_id and has_role(self.env, COSTING) and bool(rows)
            and all(not row['pricing_issue'] for row in rows),
            can_approve=costing and not version and bool(order.nodo_active_version_id) and has_role(self.env, SALES, COSTING),
            active=costing, version_price=(version or order.nodo_active_version_id).customer_document.get('total')
            if (version or order.nodo_active_version_id) else None,
        )

    def _nodo_workbench_history_rows(self, version, show_cost):
        stored = version.nodo_handoff_snapshot or {}
        archives = {archive.source_line_id: archive for archive in self.env['nodo.contract.quote.model.archive']._for_version(version)}
        drawn = defaultdict(list)
        for source in version.nodo_workbench_drawings or []:
            if attachment := version._nodo_workbench_source(source.get('attachment_id')):
                base = f'/nodo/contract/quote-workbench/{self.id}/version/{version.id}/source'
                drawn[source['line_id']].append(dict(name=attachment.name, kind=source['kind'], src=f'{base}/{attachment.id}'))
            elif source.get('id'):
                drawing = self.sudo().nodo_quote_drawing_ids.filtered(
                    lambda item: item.id == source['id'] and item.sha256 == source['sha256'],
                )
                if drawing:
                    drawn[source['line_id']].append(drawing._nodo_workbench_drawing())
        for entry, drawing in version._nodo_archive_drawing_entries():
            if drawing:
                line_id = int(entry['key'])
                url = f'/nodo/contract/quote-workbench/{self.id}/version/{version.id}/drawing/{drawing.id}'
                drawn[line_id].append(dict(name=drawing.filename, kind='pdf', src=url))
        rows = []
        for sale in version.customer_document.get('lines', []):
            line_id = sale['line_id']
            packet = stored.get(str(line_id), {})
            archive = archives.get(line_id)
            manifest = archive.manifest if archive and archive.archive_kind else {}
            job = archive.job_id if archive else None
            info = job._info() if job and not (archive and archive.archive_kind) else {}
            same_batch = info.get('state') == 'done' and not info.get('issues') and 'mesh' in info.get('files', ())
            mesh = dict(state=archive.archive_kind or 'version', batch=job.id if job else manifest.get('job_id'),
                        src=self._nodo_quote_workbench_mesh_url(line_id, version_id=version.id)) if (
                archive and (archive.archive_kind or same_batch)) else None
            result = (version.pricing_data or {}).get(str(line_id), {}) if show_cost else {}
            costs = result.get('item', {}).get('quote_cost_display', {}).get('values', {})
            rows.append(dict(id=line_id, name=sale['name'], spec=sale['specification'], quantity=sale['quantity'],
                             door=packet.get('door'), material=packet.get('material'), finish=packet.get('finish'),
                             drawings=drawn[line_id], mesh=mesh, items=manifest.get('items', packet.get('items', [])),
                             notes=packet.get('issues', []), state='ready' if mesh else 'review',
                             label='当版三维' if mesh else '本版缺三维', subtotal=sale['total'], unit_price=sale['unit_price'],
                             history_costs=[(label, value) for label, value in costs.items()
                                            if value is None or isinstance(value, (str, float, int))]))
        return rows

    def _nodo_quote_workbench_mesh_url(self, line_id, job_id=None, version_id=None):
        root = f'/nodo/contract/quote-workbench/{self.id}/line/{line_id}'
        return f'{root}/version/{version_id}/mesh' if version_id else f'{root}/job/{job_id}/mesh'

    def action_nodo_calculate(self):
        result = super().action_nodo_calculate()
        if not self.nodo_contract:
            return result
        order = self.sudo()
        version = order.nodo_active_version_id
        drawings = order.nodo_quote_drawing_ids.filtered('order_line_id')
        files = order.env['ir.attachment'].create([
            dict(name=drawing.name, raw=drawing.file_data.content, type='binary', company_id=order.company_id.id,
                 res_model=version._name, res_id=version.id) for drawing in drawings
        ])
        version.nodo_workbench_drawings = [
            dict(line_id=drawing.order_line_id.id, attachment_id=file.id, kind=drawing.file_kind)
            for drawing, file in zip(drawings, files)
        ]
        return result


class QuoteVersion(models.Model):
    _inherit = 'nodo.contract.quote.version'

    nodo_workbench_drawings = fields.Json(string='核算版原图来源', readonly=True, copy=False, groups=ADMIN)

    def _nodo_workbench_source(self, attachment_id):
        if not attachment_id:
            return self.env['ir.attachment'].browse()
        return self.env['ir.attachment'].search([
            ('id', '=', attachment_id), ('res_model', '=', self._name), ('res_id', '=', self.id),
            ('company_id', '=', self.company_id.id), ('type', '=', 'binary'),
        ], limit=1)


class QuoteDrawing(models.Model):
    _inherit = 'nodo.contract.drawing'

    def _nodo_workbench_drawing(self):
        return dict(name=self.name, kind=self.file_kind, src=f'/web/content/{self._name}/{self.id}/file_data')


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    def _nodo_workbench_model(self):
        line = self.sudo()
        design = line._nodo_current_draw_design()
        if not design:
            base, reason = line._nodo_draw_basis()
            return 'new' if base else 'setup', {}, reason
        job = design._sale_model_job()
        info = job._info() if job else {}
        state = info.get('state', 'new')
        if state == 'queued' and not online():
            state = 'offline'
        if state == 'done':
            stock = line.nodo_ae_stock_snapshot or {}
            pending = (info.get('issues') or 'mesh' not in info.get('files', ())
                       or any(not row['candidate'] for row in design.sale_assembly_rows or [])
                       or stock.get('auxiliary')
                       or (design.bom.get('kind') == 'single' and any(row['type'] == 'auxiliary' for row in stock.get('standard', [])))
                       or line._nodo_quote_lock() == 'MS821')
            state = 'review' if pending else 'ready'
        return state, info, '；'.join(info.get('issues') or []) or ('请技术查看计算记录。' if state == 'failed' else '')

    def _nodo_workbench_live_row(self, drawings, show_cost):
        line = self.sudo()
        state, info, reason = line._nodo_workbench_model()
        label, tone = MODEL_STATES[state]
        design = line._nodo_current_draw_design()
        job = design._sale_model_job() if design else None
        mesh = (dict(state='live', batch=job.id, src=line.order_id._nodo_quote_workbench_mesh_url(line.id, job.id))
                if info.get('state') == 'done' and not info.get('issues') and 'mesh' in info.get('files', ()) else None)
        status = self._nodo_draw_assembly_status()
        costs = status['costs'] if show_cost else None
        mounts = defaultdict(list)
        if mesh:
            for instance in job.payload['parameters']['accessories']:
                mounts[instance['definition']['code']].append(instance['id'])
        items = [dict(name=row['name'], code=row['code'], specification=row['specification'], quantity=row['quantity'],
                      unit=UNIT_LABELS.get(row['unit'], row['unit']), category='accessory', status=row['status'],
                      price_state=row['price_state'], mount_ids=mounts.get(row['code'], [])) for row in status['rows']]
        if design:
            auxiliary = design._auxiliary_calculation(None, {'items': (line.nodo_ae_stock_snapshot or {}).get('auxiliary', []), 'lock': None})
            items += [dict(name=row['name'], code=row['code'], specification=row['variant_label'], quantity=row['quantity'],
                           unit=row['unit_label'], category='auxiliary', status=('工程待核对 · 孔型、锁杆和扣座'
                           if row['code'] in auxiliary_rules.LOCKS['MS821'] else '安装待核对'
                           if design.bom.get('kind') == 'single' or row['source'] == 'manual'
                           else row.get('condition', '')),
                           price_state='待补价' if row['issue'] else '参考价' if row.get('basis') == 'reference' else '已取价')
                      for row in auxiliary['standard'] + auxiliary['optional']]
        notes = [reason] if reason else []
        local = line._nodo_uses_local_ae_price()
        pricing_issue = ''
        if local and show_cost:
            try:
                line._nodo_ae_price_result(status)
            except (UserError, ValidationError) as error:
                pricing_issue = str(error)
        elif not local and not self.order_id._nodo_quote_original_configured():
            pricing_issue = f'{line.nodo_cabinet_series} 原计价服务待接入'
        stock = line.nodo_ae_stock_snapshot or {}
        if not local and (stock.get('auxiliary') or stock.get('accessories') or stock.get('excluded_auxiliary')):
            pricing_issue = '当前选配待纳入原计价规则'
        cost_items = []
        if costs:
            for key, title, source in (
                ('sheet', '板料', '同版板件展开与板材成本库'),
                ('auxiliary', '辅料', '辅材单价库与每台用量'),
                ('accessory', '附件', '附件价格库与每台用量'),
                ('coating', '喷涂原料', '同版确认喷涂面与色价'),
            ):
                item = costs[key]
                parts = []
                if key == 'sheet':
                    for part in item.get('rows', []):
                        issues = []
                        if part.get('unit') is None:
                            issues.append('待补价')
                        if part.get('needs_review'):
                            issues.append('面积待校核')
                        if issues:
                            parts.append(dict(name=part['name'], material=part.get('material'), thickness=part['thickness'],
                                              issue=' · '.join(issues)))
                cost_items.append(dict(key=key, label=title, amount=item['amount'], reason=item.get('label', ''),
                                       source=source, parts=parts))
        amounts = [Decimal(str(item['amount'])) for item in cost_items if item['amount'] is not None]
        return dict(
            id=line.id, name=line.product_id.name, spec=line.nodo_specification, quantity=line.product_uom_qty,
            door=line.nodo_effective_door, material=f'{line.nodo_material} · {line.nodo_thickness:g} mm',
            finish=' · '.join(filter(None, (line.nodo_color, dict(COATINGS).get(line.nodo_coating)))),
            state=state, label=label, tone=tone, notes=notes, drawings=drawings, mesh=mesh, items=items,
            stage=info.get('stage', ''), progress=info.get('progress'), local=local, pricing_issue=pricing_issue,
            cost_items=cost_items, cost_total=money(sum(amounts)) if amounts else None,
            workbench=status['workbench'], sheet=costs['sheet'].get('state') if costs else None,
        )
