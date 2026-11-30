from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from odoo.addons.nodo_contract.models.workflow import APPROVAL, SALES, workflow_change

from .order_handoff import RETURN_REASONS
from .sale_order import ENGINEERING


def wizard_action(env, title, view, context):
    form = env.ref(f'nodo_contract_draw.{view}').sudo()
    return {'type': 'ir.actions.act_window', 'name': title, 'res_model': form.model,
            'views': [(form.id, 'form')], 'target': 'new', 'context': context}


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    nodo_handoff_archive_label = fields.Text(string='交接图纸', compute='_compute_handoff_archive_label')

    @api.depends('order_line.nodo_handoff_drawing_id')
    def _compute_handoff_archive_label(self):
        for order in self:
            drawings = order._nodo_handoff_lines().nodo_handoff_drawing_id
            order.nodo_handoff_archive_label = '\n'.join(
                f'{file.number} · {file.revision} · {file.filename}' for file in drawings
            ) or '待归档客户确认原图'

    def action_nodo_archive_handoff_drawing(self):
        self.ensure_one()
        self._nodo_check_selection_edit()
        lines = self._nodo_handoff_lines()
        if not lines:
            raise UserError('请先保存 AE-202 的选型明细。')
        context = {'default_order_id': self.id}
        if len(lines) == 1:
            context['default_line_id'] = lines.id
            source = lines.nodo_handoff_drawing_id
            if source:
                context.update(default_drawing_number=source.number, default_drawing_revision=source.revision,
                               default_requirements=source.requirements)
        return wizard_action(self.env, '归档交接图纸', 'view_handoff_upload_form', context)


class OrderHandoff(models.Model):
    _inherit = 'nodo.contract.handoff'

    def action_open_return(self):
        record = self._check_workflow((ENGINEERING,))
        if record.state not in ('pending', 'missing', 'accepted'):
            raise UserError('当前交接状态无法退回。')
        return wizard_action(self.env, '退回交接', 'view_handoff_return_form', {'default_handoff_id': self.id})

    def _return_to_sales(self, reason, note):
        record = self._check_workflow((ENGINEERING,))
        if record.state not in ('pending', 'missing', 'accepted'):
            raise UserError('当前交接状态无法退回。')
        if not note or reason not in dict(RETURN_REASONS):
            raise ValidationError('请选择退回类别，并说明缺失的文件、字段或选配行。')
        values = dict(state='returned', return_kind=reason, return_note=note, received_by=False, received_at=False)
        if reason in ('missing', 'revision'):
            values['file_id'] = False
        self._event('技术退回', f'{dict(RETURN_REASONS)[reason]} · {note}', **values)

    def _check_supplement(self):
        record = self._check_workflow((SALES,))
        if record.order_id.user_id.id != self.env.uid and not self.env.user.has_group('base.group_system'):
            raise AccessError('请由该订单的销售负责人补交资料。')
        if record.state not in ('missing', 'returned'):
            raise UserError('交接状态已变化，请刷新后办理补件。')
        if record.return_kind == 'commercial':
            raise UserError('客户已确认内容需要变更，请先办理商务变更。')
        return record

    def action_open_supplement(self):
        record = self._check_supplement()
        return wizard_action(self.env, '补齐资料并重提', 'view_handoff_upload_form', dict(
            default_handoff_id=record.id, default_order_id=record.order_id.id, default_line_id=record.line_id.id,
            default_drawing_number=record.drawing_number, default_drawing_revision=record.drawing_revision,
        ))

    def action_verify_supplement(self):
        record = self._check_workflow((APPROVAL,))
        file = record.file_id
        if record.state != 'review' or not file or not record.supplement_evidence:
            raise UserError('暂无待复核的同版补件。')
        if file.line_id != record.line_id or file.number != record.drawing_number or file.revision != record.drawing_revision:
            raise UserError('补件与当前交接的图号、图版或柜体不一致。')
        self._event('批准人复核同版补件', record.supplement_evidence, expected_digest=file.digest, state='pending')
        if blockers := self._blocking_items(verify_file=True):
            raise UserError('\n'.join(blockers))
        return True


class HandoffUpload(models.TransientModel):
    _name = 'nodo.contract.handoff.upload'
    _description = '归档或补交客户确认图纸'
    _check_company_auto = True

    order_id = fields.Many2one('sale.order', string='报价或订单', required=True, ondelete='cascade', check_company=True)
    company_id = fields.Many2one(related='order_id.company_id', store=True)
    line_id = fields.Many2one('sale.order.line', string='柜体明细', required=True, ondelete='cascade', check_company=True)
    handoff_id = fields.Many2one('nodo.contract.handoff', string='订单交接', ondelete='cascade', check_company=True)
    drawing_number = fields.Char(string='图号', required=True)
    drawing_revision = fields.Char(string='图版', required=True)
    filename = fields.Char(string='文件名')
    file_data = fields.Binary(string='客户确认原图', attachment=False)
    requirements = fields.Text(string='随图技术要求')
    use_selection_file = fields.Boolean(string='沿用本行选型 PDF')
    selection_file_available = fields.Boolean(compute='_compute_flags')
    has_baseline = fields.Boolean(related='handoff_id.has_baseline')
    has_drawing = fields.Boolean(related='handoff_id.has_drawing')
    supplement_note = fields.Text(string='补件说明')

    @api.depends('line_id', 'handoff_id')
    def _compute_flags(self):
        for wizard in self:
            line = wizard.line_id
            wizard.selection_file_available = bool(not wizard.handoff_id and line and line.has_access('read')
                                                   and line.nodo_source_drawing_id.file_kind == 'pdf')

    def _archive_quote(self):
        order = self.order_id
        order._nodo_check_selection_edit()
        if self.line_id not in order._nodo_handoff_lines():
            raise ValidationError('请选当前报价中的 AE-202 柜体明细。')
        linked = self.line_id.nodo_source_drawing_id
        if self.use_selection_file and (linked.order_id != order or linked.file_kind != 'pdf'):
            raise ValidationError('此柜体尚无已关联的选型 PDF。')
        name, pdf = (linked.name, linked.file_data) if self.use_selection_file else (self.filename, self.file_data)
        source = self.env['nodo.contract.handoff.drawing']._archive(
            self.line_id, self.drawing_number, self.drawing_revision, name, pdf, self.requirements or linked.selection_notes,
        )
        with workflow_change():
            self.line_id.sudo().write({'nodo_handoff_drawing_id': source.id})

    def _supplement_handoff(self):
        record = self.handoff_id._check_supplement()
        if self.order_id != record.order_id or self.line_id != record.line_id:
            raise ValidationError('补件须归到当前交接明细。')
        note = (self.supplement_note or '').strip()
        if not note:
            raise ValidationError('请填写补件说明及同版依据。')
        number, revision = (self.drawing_number or '').strip(), (self.drawing_revision or '').strip()
        if ((record.drawing_number and number != record.drawing_number)
                or (record.drawing_revision and revision != record.drawing_revision)):
            raise ValidationError('补件图号或图版与客户确认版本不一致。')
        file = record.file_id
        if self.file_data:
            file = self.env['nodo.contract.handoff.drawing']._archive(
                record.line_id, number, revision, self.filename, self.file_data, expected_digest=record.expected_digest,
            )
        if not file:
            raise ValidationError('请补交客户确认原图后重提。')
        self.handoff_id._event('销售补件重提', note, file_id=file.id, drawing_number=file.number, drawing_revision=file.revision,
                               supplement_evidence=note, state='pending' if record.expected_digest else 'review')
        if record.expected_digest and (blockers := self.handoff_id._blocking_items(verify_file=True)):
            raise UserError('\n'.join(blockers))

    def action_submit(self):
        self.ensure_one()
        self.check_access('write')
        if self.handoff_id:
            self._supplement_handoff()
        else:
            self._archive_quote()
        return {'type': 'ir.actions.act_window_close'}


class HandoffReturn(models.TransientModel):
    _name = 'nodo.contract.handoff.return'
    _description = '退回订单技术交接'
    _check_company_auto = True

    handoff_id = fields.Many2one('nodo.contract.handoff', required=True, check_company=True, ondelete='cascade')
    company_id = fields.Many2one(related='handoff_id.company_id', store=True)
    reason = fields.Selection(RETURN_REASONS, string='退回类别', required=True)
    note = fields.Text(string='具体原因', required=True)

    def action_return(self):
        self.ensure_one()
        self.check_access('write')
        self.handoff_id._return_to_sales(self.reason, (self.note or '').strip())
        return {'type': 'ir.actions.act_window_close'}
