from hashlib import sha256
from pathlib import PurePath

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain
from odoo.tools.misc import format_datetime

from odoo.addons.nodo_contract.models.workflow import ADMIN, APPROVAL, SALES, has_role, require_role
from odoo.addons.nodo_contract.services.drawing_reader import inspect_file
from odoo.addons.nodo_contract.services.quote_price import COATINGS, checked_number
from odoo.addons.nodo_draw.models import specification
from odoo.addons.nodo_draw_cost import auxiliary_rules

from .sale_order import AE_LOCAL_SOURCE, ENGINEERING


HANDOFF_STATES = [
    ('missing', '待补资料'), ('pending', '待接收'), ('returned', '已退回'),
    ('review', '待补件复核'), ('accepted', '已接收'),
]
RETURN_REASONS = [
    ('missing', '原图缺失或无法读取'), ('revision', '图版不符'), ('detail', '规格或选配需说明'),
    ('commercial', '需变更客户已确认内容'), ('other', '其他'),
]
UNIT_LABELS = {'piece': '件', 'set': '套', 'metre': '米'}
DRAWING_LABEL_LIMIT = 100


class HandoffDrawing(models.Model):
    _name = 'nodo.contract.handoff.drawing'
    _description = '订单交接图纸归档'
    _check_company_auto = True

    line_id = fields.Many2one('sale.order.line', ondelete='set null', check_company=True, index=True)
    company_id = fields.Many2one('res.company', required=True, index=True)
    number = fields.Char(required=True)
    revision = fields.Char(required=True)
    filename = fields.Char(required=True)
    digest = fields.Char(required=True, index=True)
    pdf = fields.Binary(required=True, attachment=False)
    requirements = fields.Text()

    @api.model
    def _archive(self, line, number, revision, filename, pdf, requirements='', expected_digest=''):
        try:
            number = specification.label(number, '图号', DRAWING_LABEL_LIMIT)
            revision = specification.label(revision, '图版', DRAWING_LABEL_LIMIT)
        except ValueError as error:
            raise ValidationError(str(error)) from error
        name = PurePath((filename or '').replace('\\', '/')).name
        content = pdf.content if pdf else b''
        if PurePath(name).suffix.lower() != '.pdf' or not content.startswith(b'%PDF-'):
            raise ValidationError('请上传可读取的客户确认 PDF 原图。')
        digest = sha256(content).hexdigest()
        if expected_digest and digest != expected_digest:
            raise ValidationError('文件内容与客户确认版本的归档原图不一致，请补交同版原件。')
        inspect_file(name, content)
        return self.sudo().create(dict(line_id=line.id, company_id=line.company_id.id, number=number, revision=revision, filename=name,
                                       digest=digest, pdf=pdf, requirements=(requirements or '').strip()))

    def _reference(self):
        self.ensure_one()
        return dict(id=self.id, number=self.number, revision=self.revision, filename=self.filename, digest=self.digest)


class OrderHandoff(models.Model):
    _name = 'nodo.contract.handoff'
    _description = '订单技术交接'
    _order = 'id desc'
    _check_company_auto = True

    name = fields.Char(string='交接明细', required=True, readonly=True)
    line_id = fields.Many2one('sale.order.line', required=True, ondelete='restrict', check_company=True, index=True)
    order_id = fields.Many2one(related='line_id.order_id', store=True, index=True)
    company_id = fields.Many2one(related='line_id.company_id', store=True, index=True)
    version_id = fields.Many2one('nodo.contract.quote.version', required=True, ondelete='restrict', check_company=True)
    agreement_id = fields.Many2one('nodo.contract.agreement', required=True, ondelete='restrict', check_company=True)
    order_reference = fields.Char(string='销售订单', required=True, readonly=True)
    quote_reference = fields.Char(string='客户确认报价', required=True, readonly=True)
    agreement_reference = fields.Char(string='合同编号', required=True, readonly=True)
    customer_name = fields.Char(string='客户', required=True, readonly=True)
    product_name = fields.Char(string='柜体', required=True, readonly=True)
    quantity = fields.Integer(string='台数', required=True, readonly=True)
    salesperson_id = fields.Many2one('res.users', string='销售负责人', readonly=True)
    delivery_date = fields.Datetime(string='承诺交期', readonly=True)
    file_id = fields.Many2one('nodo.contract.handoff.drawing', ondelete='restrict', check_company=True, groups=ADMIN)
    drawing_number = fields.Char(string='图号', readonly=True)
    drawing_revision = fields.Char(string='图版', readonly=True)
    expected_digest = fields.Char(groups=ADMIN)
    has_baseline = fields.Boolean(compute='_compute_document')
    drawing_filename = fields.Char(string='图纸文件', compute='_compute_document')
    has_drawing = fields.Boolean(compute='_compute_document')
    drawing_pdf = fields.Binary(string='客户确认原图', compute='_compute_document', attachment=False)
    packet = fields.Json(required=True, groups=ADMIN)
    facts = fields.Html(string='柜体规格', compute='_compute_details')
    items = fields.Html(string='选配清单', compute='_compute_details')
    requirements = fields.Text(string='客户技术要求', compute='_compute_details')
    pending_note = fields.Text(string='资料核对', compute='_compute_details')
    state = fields.Selection(HANDOFF_STATES, string='交接状态', required=True, readonly=True, default='pending', index=True)
    received_by = fields.Many2one('res.users', string='技术负责人', readonly=True)
    received_at = fields.Datetime(string='接收时间', readonly=True)
    return_kind = fields.Selection(RETURN_REASONS, string='退回类别', readonly=True)
    return_note = fields.Text(string='退回原因', readonly=True)
    supplement_evidence = fields.Text(string='同版补件依据', readonly=True)
    events = fields.Json(groups=ADMIN)
    timeline = fields.Html(string='交接记录', compute='_compute_timeline')
    design_id = fields.Many2one('nodo.draw.design', string='订单工程副本', ondelete='restrict', check_company=True, groups=ADMIN)

    _unique_handoff = models.Constraint('UNIQUE(line_id, version_id)', '这条订单明细已有同一版本的技术交接。')

    @api.depends('file_id', 'expected_digest')
    def _compute_document(self):
        for record in self:
            source = record.sudo().file_id
            record.has_baseline = bool(record.sudo().expected_digest)
            record.drawing_filename = source.filename if source else False
            record.has_drawing = bool(source)
            record.drawing_pdf = source.pdf if source else False

    def _blocking_items(self, *, verify_file=False):
        self.ensure_one()
        handoff = self.sudo()
        errors = list(handoff.packet['issues'])
        file = handoff.file_id
        if not file:
            return ['缺少客户确认原图。', *errors]
        if not handoff.expected_digest:
            return ['补交原图待批准人核对客户确认依据。', *errors]
        if (file.line_id != handoff.line_id or file.number != handoff.drawing_number
                or file.revision != handoff.drawing_revision or file.digest != handoff.expected_digest):
            return ['原图图号、图版或内容与客户确认版本不一致。', *errors]
        if verify_file:
            pdf = file.pdf
            if not pdf or not pdf.content:
                errors.insert(0, '客户确认原图缺失，请退回补交。')
            elif sha256(pdf.content).hexdigest() != handoff.expected_digest:
                errors.insert(0, '原图内容与客户确认版本不一致。')
        return errors

    @api.depends('packet', 'file_id', 'expected_digest')
    def _compute_details(self):
        layout = Markup('<div class="nd-handoff-fact"><dt>{}</dt><dd>{}</dd></div>')
        for record in self:
            packet = record.sudo().packet
            if not packet:
                record.facts = record.items = record.requirements = record.pending_note = False
                continue
            fact_rows = [('宽 × 深 × 高', packet['dimensions_label']), ('门型', packet['door']),
                         ('柜体材质与板厚', packet['material']), ('颜色与表面', packet['finish'])]
            if packet['plinth']:
                fact_rows.append(('底座及外形总高', packet['plinth']))
            record.facts = Markup('<dl class="nd-handoff-facts">{}</dl>').format(
                Markup('').join(layout.format(label, value or '待补资料') for label, value in fact_rows),
            )
            rows = []
            for item in packet['items']:
                qty = item['quantity']
                unit = UNIT_LABELS.get(item['unit'], '')
                per = f'{qty:g} {unit}' if qty else '待补'
                total = f'{qty * record.quantity:g} {unit}' if qty else '—'
                rows.append(Markup('<tr><td><strong>{}</strong><small>{}</small></td>'
                                   '<td class="text-end">{}</td><td class="text-end">{}</td>'
                                   '<td><span class="{}">{}</span></td></tr>').format(
                    item['name'], ' · '.join(filter(None, (item['code'], item['specification']))), per, total,
                    'nd-handoff-review' if item['review'] else 'text-muted', item['status'],
                ))
            record.items = Markup('<table class="table table-sm align-middle nd-handoff-items"><thead><tr>'
                                  '<th scope="col">物料与规格</th><th scope="col" class="text-end">每台</th>'
                                  '<th scope="col" class="text-end">整单</th><th scope="col">工程状态</th>'
                                  '</tr></thead><tbody>{}</tbody></table>').format(Markup('').join(rows)) if rows else False
            record.requirements = packet['requirements'] or record.sudo().file_id.requirements
            record.pending_note = '\n'.join(record._blocking_items())

    @api.depends('events')
    def _compute_timeline(self):
        for record in self:
            record.timeline = Markup('<ol class="nd-handoff-history">{}</ol>').format(Markup('').join(
                Markup('<li><strong>{}</strong><small>{} · {}</small><p>{}</p></li>').format(
                    event['action'], event['actor'], format_datetime(record.env, event['at'], dt_format='short'), event['note'],
                ) for event in reversed(record.sudo().events or [])
            ))

    def _check_workflow(self, roles):
        self.ensure_one()
        require_role(self.env, *roles)
        self.check_access('read')
        handoff = self.sudo()
        if handoff.company_id not in self.env.companies:
            raise AccessError('当前公司无法办理此订单交接。')
        self.flush_recordset()
        self.env.cr.execute('SELECT id FROM nodo_contract_handoff WHERE id = %s FOR UPDATE', [self.id])
        self.invalidate_recordset(flush=False)
        if (handoff.order_id.state != 'sale' or handoff.order_id.nodo_agreement_id != handoff.agreement_id
                or handoff.agreement_id.state != 'confirmed' or handoff.agreement_id.version_id != handoff.version_id):
            raise UserError('订单与已签约的客户确认版本不一致，请先核对来源。')
        return handoff

    def _event(self, action, note='', **values):
        self.ensure_one()
        record = self.sudo()
        events = [*(record.events or []), dict(action=action, note=note, actor=self.env.user.name,
                                                actor_id=self.env.uid, at=fields.Datetime.to_string(fields.Datetime.now()))]
        record.write(dict(values, events=events))

    def action_receive(self):
        record = self._check_workflow((ENGINEERING,))
        if blockers := self._blocking_items(verify_file=True):
            raise UserError('\n'.join(blockers))
        if record.state != 'pending':
            raise UserError('请等待销售重提交接资料。')
        design = record.design_id or record._prepare_design()
        self._event('技术接收', state='accepted', received_by=self.env.uid, received_at=fields.Datetime.now(), design_id=design.id)
        return True

    def _prepare_design(self):
        self.ensure_one()
        packet = self.packet
        recipe = packet['recipe']
        source = f'订单行/{self.line_id.id}'
        title = f"{self.order_reference} · {self.product_name} · V{self.version_id.number}"
        bom = specification.intake(dict(source=source, source_version=f'V{self.version_id.number}', title=title,
                                        kind=packet['kind'], quantity=1, lines=[], **packet['dimensions']))
        design = self.env['nodo.draw.design'].with_company(self.company_id).create(dict(
            company_id=self.company_id.id, name=title, source=source, source_version=bom['source_version'], bom=bom,
            library=recipe.get('library', {}), settings=recipe.get('settings') or specification.initial(bom),
            auxiliary_choices=recipe.get('auxiliary_choices'), order_handoff_id=self.id,
        ))
        self.env['nodo.draw.job'].create(dict(design_id=design.id, company_id=self.company_id.id, operation='preview',
                                             edit_number=design.edit_number, version=0,
                                             payload=design._job_payload(design.settings, 'preview', 0)))
        self.env.ref('nodo_draw.cron_dispatch')._trigger()
        return design

    def action_open_design(self):
        record = self._check_workflow((ENGINEERING,))
        if record.state != 'accepted' or not record.design_id:
            raise UserError('请完成技术接收后打开订单工程副本。')
        if record.company_id != self.env.company:
            raise UserError('请切换到订单所属公司再打开工程副本。')
        return {'type': 'ir.actions.act_url', 'url': f'/odoo/technical-workbench?design={record.design_id.id}', 'target': 'self'}

    def action_open_origin_order(self):
        self.ensure_one()
        require_role(self.env, SALES, APPROVAL)
        self.check_access('read')
        order = self.order_id
        order.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': '来源销售订单', 'res_model': 'sale.order', 'res_id': order.id,
                'views': [(self.env.ref('sale.view_order_form').id, 'form')], 'target': 'current'}

    def action_download_drawing(self):
        self.ensure_one()
        self.check_access('read')
        if not self.sudo().file_id:
            raise UserError('暂无归档原图。')
        return {'type': 'ir.actions.act_url', 'target': 'download',
                'url': f'/web/content?model={self._name}&id={self.id}&field=drawing_pdf&filename_field=drawing_filename&download=true'}


class QuoteVersion(models.Model):
    _inherit = 'nodo.contract.quote.version'

    nodo_handoff_snapshot = fields.Json(string='技术交接快照', groups=ADMIN, readonly=True, copy=False)

    def _nodo_order_archive_cabinets(self, lines):
        cabinets = super()._nodo_order_archive_cabinets(lines)
        packets = self.sudo().nodo_handoff_snapshot or {}
        archives = {item.source_line_id: item for item in self.env['nodo.contract.quote.model.archive']._for_version(self)}
        for cabinet in cabinets:
            packet = packets.get(str(cabinet['line_id']))
            if not packet:
                continue
            sizes = packet.get('dimensions') or {}
            dimensions = {axis: sizes.get(axis) for axis in ('width', 'depth', 'height')}
            archive = archives.get(cabinet['line_id'])
            items = archive.manifest['items'] if archive and archive.archive_kind else packet.get('items') or []
            items = [{**{key: item.get(key) for key in ('name', 'code', 'specification', 'quantity', 'status', 'review',
                                                       'category', 'instances', 'shown', 'model_version')},
                      'unit': UNIT_LABELS.get(item.get('unit'), item.get('unit') or '')} for item in items]
            cabinet.update(archived=True, kind=packet.get('kind'), dimensions=dimensions,
                           specification=packet.get('dimensions_label') or cabinet['specification'],
                           door=packet.get('door'),
                           material=packet.get('material'), finish=packet.get('finish'),
                           plinth=packet.get('plinth'), items=items, issues=packet.get('issues') or [],
                           model_archive=archive._archive_details(has_role(self.env, ENGINEERING)) if archive else False,
                           preview=packet.get('kind') in ('single', 'double')
                           and all(checked_number(size) and size > 0 for size in dimensions.values()))
        return cabinets

    def _nodo_archive_drawing_entries(self):
        self.ensure_one()
        packets = self.sudo().nodo_handoff_snapshot or {}
        ids = [drawing['id'] for packet in packets.values() if (drawing := packet.get('drawing')) and drawing.get('id')]
        files = {file.id: file for file in self.env['nodo.contract.handoff.drawing'].sudo().search([
            ('id', 'in', ids), ('company_id', '=', self.company_id.id),
        ])}
        entries = []
        for key, packet in packets.items():
            source = packet.get('drawing') or {}
            file = files.get(source.get('id'))
            available = bool(file and (file.number, file.revision, file.digest) ==
                             (source.get('number'), source.get('revision'), source.get('digest'))
                             and (not file.line_id or (str(file.line_id.id) == key and file.line_id.order_id.id == self.order_id.id)))
            entries.append(({
                'key': key, 'id': source.get('id') or False, 'product': packet.get('product', ''),
                'number': source.get('number', ''), 'revision': source.get('revision', ''),
                'filename': source.get('filename', ''), 'digest': source.get('digest', ''),
                'requirements': packet.get('requirements') or '', 'available': available,
            }, file if available else None))
        return entries


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    nodo_handoff_count = fields.Integer(compute='_compute_handoff_count')
    nodo_can_archive_drawing = fields.Boolean(compute='_compute_can_archive_drawing')

    def _nodo_workbench_handoffs(self, domain, recent_ids):
        sources = self.env['nodo.contract.handoff']
        if not sources.has_access('read'):
            return {}
        scope = domain & Domain('state', '=', 'sale')
        criteria = Domain('company_id', '=', self.env.company.id) & Domain('order_id', 'any', scope)
        if recent_ids is not None:
            criteria &= Domain('state', '!=', 'accepted') | Domain('order_id', 'in', recent_ids)
        records = sources.search_fetch(criteria, ['order_id', 'state', 'return_note', 'pending_note'])
        steps = {
            'returned': ('技术退回补件', 'sales', '核对退回原因后提交同版资料。'),
            'missing': ('技术待补资料', 'sales', '补齐已确认版本的图纸或规格。'),
            'review': ('补件待复核', 'engineering', '已补资料，等待技术复核。'),
            'pending': ('待技术接收', 'engineering', '等待技术核对订单资料。'),
            'accepted': ('技术已接收', 'engineering', ''),
        }
        rank = {state: index for index, state in enumerate(steps)}
        result = {}
        for order, parts in records.grouped('order_id').items():
            item = min(parts, key=lambda record: (rank[record.state], record.id))
            status, role, reason = steps[item.state]
            note = item.return_note if item.state == 'returned' else (item.pending_note if item.state == 'missing' else False)
            pending = sum(part.state != 'accepted' for part in parts)
            result[order.id] = {
                'state': item.state, 'status': status, 'role': role, 'pending': pending,
                'reason': (note or reason)[:280] + (f' · {pending} 项待处理' if pending > 1 else ''),
                'attention': item.state in ('returned', 'missing'),
            }
        return result

    def _nodo_order_ledger_handoff_details(self):
        parts, activity = super()._nodo_order_ledger_handoff_details()
        handoffs = self.env['nodo.contract.handoff']
        if not handoffs.has_access('read'):
            return parts, activity
        for handoff in handoffs.search([('company_id', '=', self.company_id.id), ('order_id', '=', self.id)], order='id'):
            source = handoff.sudo()
            items = [{'name': item['name'], 'specification': item.get('specification') or item.get('code') or '',
                      'quantity': item['quantity'], 'unit': UNIT_LABELS.get(item['unit'], ''),
                      'status': item['status'], 'review': item['review']} for item in (source.packet or {}).get('items', [])]
            parts.append({'id': handoff.id, 'name': handoff.product_name, 'reference': handoff.quote_reference,
                          'drawing': '／'.join(filter(None, (handoff.drawing_number, handoff.drawing_revision))),
                          'items': items})
            activity.extend({'label': event['action'], 'at': event['at'], 'actor': event['actor'],
                             'note': event['note'], 'ref': handoff.name} for event in source.events or [])
        return parts, activity

    @api.depends('state')
    def _compute_handoff_count(self):
        counts = dict(self.env['nodo.contract.handoff']._read_group(
            [('order_id', 'in', self.filtered(lambda order: order.state == 'sale').ids)], ['order_id'], ['__count'],
        ))
        for order in self:
            order.nodo_handoff_count = counts.get(order, 0)

    @api.depends('nodo_can_edit_selection', 'order_line.product_id')
    def _compute_can_archive_drawing(self):
        for order in self:
            order.nodo_can_archive_drawing = order.nodo_can_edit_selection and bool(order._nodo_handoff_lines())

    def _nodo_handoff_lines(self):
        return self.sudo().order_line.filtered(
            lambda line: not line.display_type and line.product_id.nodo_draw_profile == AE_LOCAL_SOURCE,
        )

    def action_nodo_calculate(self):
        response = super().action_nodo_calculate()
        order = self.sudo().with_context(lang='zh_CN')
        lines = order._nodo_handoff_lines() | order.order_line.filtered('nodo_draw_design_id')
        if lines:
            order.nodo_active_version_id.nodo_handoff_snapshot = {
                str(line.id): line._nodo_handoff_snapshot() for line in lines
            }
            lines._nodo_prepare_quote_models(order.nodo_active_version_id)
        return response

    def action_confirm(self):
        response = super().action_confirm()
        for order in self.sudo().filtered(lambda row: row.nodo_contract and row.nodo_agreement_state == 'confirmed'):
            order.with_user(self.env.uid)._nodo_create_order_handoffs()
        return response

    def _nodo_create_order_handoffs(self):
        self.ensure_one()
        order = self.sudo().with_context(lang='zh_CN')
        agreement = order.nodo_agreement_id
        version = agreement.version_id
        # The order row is locked by the contract confirmation, including repeated calls.
        handoffs = order.env['nodo.contract.handoff']
        lines = order._nodo_handoff_lines()
        if not lines:
            return
        existing = handoffs.search([('order_id', '=', order.id), ('version_id', '=', version.id)]).line_id
        order_lines = order.order_line.filtered(lambda line: not line.display_type).sorted(lambda line: (line.sequence, line.id))
        for line_number, line in enumerate(order_lines, 1):
            if line not in lines or line in existing:
                continue
            packet = (version.nodo_handoff_snapshot or {}).get(str(line.id))
            if packet is None:
                packet = dict(line._nodo_handoff_snapshot(), drawing={})
            drawing = packet['drawing']
            handoff = handoffs.create(dict(
                name=f'{order.name} · {line_number:02d}', line_id=line.id, version_id=version.id, agreement_id=agreement.id,
                order_reference=order.name, quote_reference=version.name, agreement_reference=agreement.name,
                customer_name=agreement.buyer_name, salesperson_id=order.user_id.id, delivery_date=agreement.commitment_date,
                product_name=packet['product'], quantity=packet['quantity'], packet=packet, file_id=drawing.get('id'),
                drawing_number=drawing.get('number'), drawing_revision=drawing.get('revision'), expected_digest=drawing.get('digest'),
            )).with_env(self.env)
            blockers = handoff._blocking_items(verify_file=True)
            handoff._event('销售订单确认', '\n'.join(blockers), state='missing' if blockers else 'pending')

    def action_nodo_open_handoffs(self):
        self.ensure_one()
        self.check_access('read')
        records = self.env['nodo.contract.handoff'].search([('order_id', '=', self.id)])
        action = self.env['ir.actions.actions']._for_xml_id('nodo_contract_draw.action_order_handoffs')
        action.update(domain=[('id', 'in', records.ids)])
        if len(records) == 1:
            action.update(res_id=records.id, views=[(self.env.ref('nodo_contract_draw.view_order_handoff_form').id, 'form')])
        return action


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    nodo_handoff_drawing_id = fields.Many2one('nodo.contract.handoff.drawing', check_company=True, copy=False,
                                            ondelete='restrict', groups=ADMIN)

    def _nodo_handoff_snapshot(self):
        self.ensure_one()
        dimensions = dict(width=self.nodo_width, depth=self.nodo_depth, height=self.nodo_height)
        kind = 'double' if self._nodo_effective_door() == 'double_panel' else 'single'
        design = self._nodo_current_draw_design()
        drawing = self.nodo_handoff_drawing_id
        packet = dict(product=self.nodo_customer_name or self.product_id.name, drawing=drawing._reference() if drawing else {},
                      quantity=int(self.product_uom_qty), kind=kind, door=self.nodo_effective_door, dimensions=dimensions,
                      dimensions_label=f'{self.nodo_specification} mm', material=f'{self.nodo_material} · {self.nodo_thickness:g} mm',
                      finish=' · '.join(filter(None, (self.nodo_color, dict(COATINGS).get(self.nodo_coating)))),
                      plinth=(f'{self.nodo_base_height:g} mm · 总高 {self.nodo_height + self.nodo_base_height:g} mm'
                              if self.nodo_base_height else ''), requirements=drawing.requirements or '',
                      recipe=dict(settings=design.settings, library=design.library, auxiliary_choices=design.auxiliary_choices,
                                  design_id=design.id, design_edit=design.edit_number,
                                  source=design.source, source_version=design.source_version,
                                  assembly_confirmed=design._assembly_validated(design.settings)) if design else {},
                      items=[], issues=[])
        if not all((self.nodo_effective_door, self.nodo_material, self.nodo_thickness, self.nodo_color, self.nodo_coating,
                    self.product_uom_qty, *dimensions.values())):
            packet['issues'].append('柜体规格缺项，请核对客户确认资料。')
        choices = design.settings.get('accessory_picks', []) if design else []
        for row in (design.sale_assembly_rows if design and design.sale_assembly_rows else self._nodo_draw_selected_rows()):
            code = row.get('requested_model') or row['code']
            if not code or not row['quantity'] or row['issue'] == '填写的型号与附件成本规格待核对':
                packet['issues'].append(f"{row['name']} 的型号或每台用量待确认。")
            pick = next((item for item in choices if item['code'] == row['code']), {})
            status = (f"右门内侧试装 · V{pick['version']:02d}" if row['candidate'] and pick.get('version')
                      else row['issue'] or '工程待核对')
            packet['items'].append(dict(name=row['name'], code=code, specification=row['specification'],
                                        unit='piece', quantity=row['quantity'], status=status, review=not row['candidate'],
                                        category='accessory', model_code=pick.get('code'), model_version=pick.get('version')))
        lock = auxiliary_rules.default_lock(self.nodo_height)
        standard = auxiliary_rules.standard_rows(kind, self.nodo_height, 'steel', lock, False)
        auxiliary = standard
        stock = self.sudo().nodo_ae_stock_snapshot or {}
        if design:
            result = design._auxiliary_calculation(None, None)
        elif stock.get('excluded_auxiliary'):
            drawing = self.env['nodo.contract.drawing'].sudo().new({'order_id': self.order_id.id})
            proposed = {**{f'{axis}_mm': size for axis, size in dimensions.items()}, 'material': self.nodo_material}
            result = drawing._ae_auxiliary_report(proposed, dict(stock, reviewed=['material']))
        else:
            result = None
        if result:
            auxiliary = (result['standard'] if result['standard'] or result['removed'] else standard) + result['optional']
            if result['lock_partial']:
                packet['issues'].append(auxiliary_rules.PARTIAL_LOCK_NOTE)
        for row in auxiliary:
            ms821 = row['code'] in auxiliary_rules.LOCKS['MS821']
            if row['source'] in ('manual', 'handoff') and not all((row['code'], row['quantity'], row['unit'])):
                packet['issues'].append(f"{row['name']} 的型号或每台用量待确认。")
            category = {'fixed': '固定标配', 'conditional': '条件标配'}.get(row['source'], '自选辅材')
            model = self.env['nodo.cost.auxiliary.price'].sudo().browse(row.get('rate_id')).cad_model_id
            packet['items'].append(dict(name=row['name'], code=row['code'], unit=row['unit'], quantity=row['quantity'],
                                        specification=' · '.join(filter(None, (category, row.get('condition')))),
                                        category='auxiliary', model_code=model.code, model_version=model.version,
                                        review=ms821, model_available=model.state == 'available',
                                        status='工程待核对 · 孔型、锁杆和扣座' if ms821 else category))
        return packet


class DrawDesign(models.Model):
    _inherit = 'nodo.draw.design'

    order_handoff_id = fields.Many2one('nodo.contract.handoff', string='订单技术交接', check_company=True, ondelete='restrict')

    def _lock_editor(self, expected):
        super()._lock_editor(expected)
        if self.order_handoff_id and self.order_handoff_id.sudo().state != 'accepted':
            raise UserError('该订单交接已退回，请完成技术接收后继续修改工程副本。')

    def apply_design(self, expected, values, operation, preview_id=None):
        if operation == 'generate':
            self._check_read()
            if self.order_handoff_id:
                raise UserError('此订单工程副本用于技术核对，正式出图尚未开放。')
        return super().apply_design(expected, values, operation, preview_id)

    def workspace(self):
        response = super().workspace()
        self.ensure_one()
        if handoff := self.order_handoff_id:
            handoff.check_access('read')
            response['order_handoff'] = dict(id=handoff.id, quote=handoff.quote_reference, drawing=handoff.drawing_revision)
        return response
