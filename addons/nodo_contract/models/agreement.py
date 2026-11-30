from hashlib import sha256
from pathlib import PurePath

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.mimetypes import guess_mimetype
from odoo.tools.misc import format_amount

from .workflow import APPROVAL, SALES, internal_change, require_role, workflow_change


AGREEMENT_STATES = [
    ('checking', '待校对'), ('review', '待评审'), ('to_sign', '待签订'),
    ('signed', '已签订'), ('confirmed', '已转单'), ('archived', '已归档'),
]
EDITABLE_TERMS = {'customer_reference', 'delivery_method', 'freight_bearer', 'terms_note'}
SIGNATURE_TYPES = {'.pdf': 'application/pdf', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg'}


class Agreement(models.Model):
    _name = 'nodo.contract.agreement'
    _description = '钣金销售合同'
    _order = 'id desc'
    _check_company_auto = True

    name = fields.Char(string='合同编号', required=True, readonly=True)
    order_id = fields.Many2one('sale.order', string='来源报价与订单', required=True, ondelete='restrict', index=True, check_company=True, readonly=True)
    company_id = fields.Many2one(related='order_id.company_id', store=True, index=True)
    version_id = fields.Many2one('nodo.contract.quote.version', string='客户确认版本', required=True, ondelete='restrict',
                                 check_company=True, readonly=True)
    source_reference = fields.Char(string='来源报价版本', required=True, readonly=True)
    partner_id = fields.Many2one('res.partner', string='客户', required=True, ondelete='restrict', check_company=True, readonly=True)
    buyer_name = fields.Char(string='需方', required=True, readonly=True)
    seller_name = fields.Char(string='供方', required=True, readonly=True)
    currency_id = fields.Many2one('res.currency', required=True, readonly=True)
    amount = fields.Monetary(string='合同金额', required=True, readonly=True)
    tax_mode = fields.Selection([('included', '含税'), ('excluded', '未税')], string='金额口径', required=True, readonly=True)
    document = fields.Json(string='签约订货快照', required=True, readonly=True)
    order_detail = fields.Html(string='订货明细', compute='_compute_order_detail', sanitize=True)
    acceptance_note = fields.Text(string='客户确认依据', readonly=True)
    accepted_at = fields.Datetime(string='客户确认时间', readonly=True)
    commitment_date = fields.Datetime(string='承诺交期', readonly=True)
    payment_terms = fields.Char(string='付款条款', readonly=True)
    customer_reference = fields.Char(string='客户合同编号')
    delivery_method = fields.Selection([('delivery', '送货上门'), ('pickup', '客户自提'), ('carrier', '第三方运输')], string='交付方式')
    freight_bearer = fields.Selection([('quote', '按报价约定'), ('seller', '供方承担'), ('buyer', '需方承担')],
                                      string='运费承担', required=True, default='quote')
    terms_note = fields.Text(string='补充条款')
    state = fields.Selection(AGREEMENT_STATES, string='合同状态', required=True, readonly=True, default='checking', index=True)
    checked_by = fields.Many2one('res.users', string='校对人', readonly=True)
    checked_at = fields.Datetime(string='校对时间', readonly=True)
    reviewed_by = fields.Many2one('res.users', string='评审人', readonly=True)
    reviewed_at = fields.Datetime(string='评审时间', readonly=True)
    review_number = fields.Integer(string='评审次数', readonly=True)
    signed_file = fields.Binary(string='签订件', attachment=False, readonly=True, copy=False)
    signed_filename = fields.Char(readonly=True, copy=False)
    signed_digest = fields.Char(readonly=True, copy=False)
    signing_date = fields.Date(string='签订日期', readonly=True)
    signed_by = fields.Many2one('res.users', string='签订登记人', readonly=True)
    signed_at = fields.Datetime(string='签订登记时间', readonly=True)
    confirmed_by = fields.Many2one('res.users', string='订单确认人', readonly=True)
    confirmed_at = fields.Datetime(string='订单确认时间', readonly=True)

    _unique_version = models.Constraint('UNIQUE(version_id)', '同一报价版本已有合同。')
    _unique_name = models.Constraint('UNIQUE(company_id, name)', '本公司已使用此合同编号。')
    _unique_signed_file = models.Constraint('UNIQUE(order_id, signed_digest)', '此签订件已在同单的其他合同版本登记。')

    @api.depends('document', 'currency_id')
    def _compute_order_detail(self):
        for agreement in self:
            rows = []
            for line in (agreement.document or {}).get('lines', []):
                accessories = Markup('<br/>').join(Markup('{}{} × {}').format(
                    item['name'], ' · ' + item['model'] if item['model'] else '', f"{item['quantity']:g}",
                ) for item in line['accessories'])
                rows.append(Markup('<tr><td><strong>{}</strong><br/>{}</td><td class="text-end">{} {}</td>'
                                   '<td class="text-end">{}</td><td class="text-end">{}</td><td>{}</td><td>{}</td></tr>').format(
                    line['name'], line['specification'], f"{line['quantity']:g}", line['unit'],
                    format_amount(self.env, line['unit_price'], agreement.currency_id),
                    format_amount(self.env, line['total'], agreement.currency_id), accessories or '—', line['remark'] or '—',
                ))
            agreement.order_detail = Markup(
                '<table class="table table-sm align-middle"><thead><tr><th scope="col">柜体与规格</th>'
                '<th scope="col" class="text-end">订货数量</th><th scope="col" class="text-end">单价</th>'
                '<th scope="col" class="text-end">金额</th><th scope="col">每台选配</th><th scope="col">报价说明</th>'
                '</tr></thead><tbody>{}</tbody></table>',
            ).format(Markup('').join(rows))

    @api.model_create_multi
    def create(self, values):
        if not internal_change():
            raise AccessError('请从客户已确认的报价生成合同。')
        return super().create(values)

    def write(self, values):
        if not internal_change():
            if values.keys() - EDITABLE_TERMS:
                raise AccessError('合同状态、订货快照及签订件由合同流程维护。')
            self.check_access('write')
            for agreement in self.sorted(lambda record: record.order_id.id):
                agreement._check_step(('checking',), SALES)
        return super().write(values)

    @api.ondelete(at_uninstall=False)
    def _unlink_agreement(self):
        raise UserError('合同须随原报价留档。')

    def _check_step(self, states, role):
        self.ensure_one()
        require_role(self.env, role)
        self.check_access('read')
        order = self.order_id
        order._nodo_check_stage(('accepted',), role)
        order._nodo_lock()
        order._nodo_check_stage(('accepted',), role)
        self.invalidate_recordset(['state', 'review_number', 'reviewed_at'])
        if order.nodo_agreement_id != self or order._nodo_current_version(approved=True) != self.version_id:
            raise UserError('此合同的来源报价已变化，请打开当前报价核对。')
        if self.state not in states:
            raise UserError('当前合同状态无法办理此步骤。')

    def _record_step(self, state, event, **values):
        self.ensure_one()
        with workflow_change():
            self.sudo().write(dict(values, state=state))
        self.order_id._nodo_log_quote_event(event, self.version_id, note=self.name)

    def _open(self):
        self.check_access('read')
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': '销售合同', 'res_model': self._name, 'res_id': self.id,
                'views': [(self.env.ref('nodo_contract.view_agreement_form').id, 'form')], 'target': 'current'}

    def action_open_order(self):
        self.ensure_one()
        self.check_access('read')
        self.order_id.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': '来源报价与订单', 'res_model': 'sale.order', 'res_id': self.order_id.id,
                'views': [(self.env.ref('sale.view_order_form').id, 'form')], 'target': 'current'}

    def action_submit_review(self):
        self._check_step(('checking',), SALES)
        if not self.delivery_method:
            raise ValidationError('请先核对交付方式，再提交合同评审。')
        self._record_step('review', 'agreement_checked', checked_by=self.env.uid, checked_at=fields.Datetime.now())
        return True

    def action_approve_review(self):
        self._check_step(('review',), APPROVAL)
        self._record_step('to_sign', 'agreement_reviewed', reviewed_by=self.env.uid,
                          reviewed_at=fields.Datetime.now(), review_number=self.review_number + 1)
        return True

    def action_return_checking(self):
        self._check_step(('review', 'to_sign'), APPROVAL)
        self._record_step('checking', 'agreement_returned', checked_at=False, checked_by=False, reviewed_at=False, reviewed_by=False)
        return True

    def action_open_signing(self):
        self._check_step(('to_sign',), SALES)
        return {'type': 'ir.actions.act_window', 'name': '登记合同签订', 'res_model': 'nodo.contract.agreement.sign',
                'views': [(self.env.ref('nodo_contract.view_agreement_sign_form').id, 'form')], 'target': 'new',
                'context': {'default_agreement_id': self.id, 'default_review_number': self.review_number}}

    def _record_signing(self, review, signing_date, filename, file):
        self._check_step(('to_sign',), SALES)
        if review != self.review_number or not self.reviewed_at:
            raise UserError('合同评审已更新，请重新打开签订登记。')
        if not signing_date or signing_date > fields.Date.context_today(self):
            raise ValidationError('请填写实际签订日期，日期须为今天或更早。')
        filename = PurePath((filename or '').replace('\\', '/')).name
        mimetype = SIGNATURE_TYPES.get(PurePath(filename).suffix.lower())
        if not file or not mimetype or not file.content or guess_mimetype(file.content) != mimetype:
            raise ValidationError('请上传有效的 PDF、PNG 或 JPG 签订件。')
        digest = sha256(file.content).hexdigest()
        if self.sudo().search_count([('order_id', '=', self.order_id.id), ('signed_digest', '=', digest)], limit=1):
            raise ValidationError('此签订件已在同单的其他合同版本登记。')
        self._record_step('signed', 'agreement_signed', signing_date=signing_date, signed_by=self.env.uid,
                          signed_at=fields.Datetime.now(), signed_file={'filename': filename, 'content': file},
                          signed_filename=filename, signed_digest=digest)

    def _check_conversion(self, version):
        if not self:
            raise UserError('请先生成合同并完成签订。')
        self.invalidate_recordset(['state'])
        if self.version_id != version:
            raise UserError('合同与客户确认的报价版本不一致。')
        if self.state != 'signed' or not (self.reviewed_at and self.signing_date and self.signed_at and self.signed_file):
            raise UserError('请完成合同校对、评审和签订，并上传签订件后再确认销售订单。')

    def action_confirm_order(self):
        self.ensure_one()
        self.check_access('read')
        order = self.order_id
        order._nodo_check_stage(('accepted', 'sale'), APPROVAL)
        order._nodo_lock()
        if order.nodo_agreement_id != self:
            raise UserError('请从当前有效合同确认销售订单。')
        order.action_confirm()
        return self.action_open_order()


class AgreementSign(models.TransientModel):
    _name = 'nodo.contract.agreement.sign'
    _description = '登记钣金销售合同签订'
    _check_company_auto = True

    agreement_id = fields.Many2one('nodo.contract.agreement', string='合同', required=True, check_company=True, ondelete='cascade')
    company_id = fields.Many2one(related='agreement_id.company_id', store=True, index=True)
    source_reference = fields.Char(related='agreement_id.source_reference')
    review_number = fields.Integer(required=True)
    signing_date = fields.Date(string='签订日期', required=True, default=fields.Date.context_today)
    file = fields.Binary(string='签订件', required=True, attachment=False)
    filename = fields.Char(string='文件名')

    def action_sign(self):
        self.ensure_one()
        self.check_access('write')
        self.agreement_id._record_signing(self.review_number, self.signing_date, self.filename, self.file)
        return {'type': 'ir.actions.act_window_close'}


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    nodo_agreement_id = fields.Many2one('nodo.contract.agreement', string='当前合同', check_company=True, ondelete='restrict', readonly=True, copy=False)
    nodo_agreement_state = fields.Selection(related='nodo_agreement_id.state', string='合同状态')
    nodo_agreement_ids = fields.One2many('nodo.contract.agreement', 'order_id', string='合同记录', copy=False)

    def _nodo_create_agreement(self, version):
        self.ensure_one()
        if self.nodo_agreement_id:
            if self.nodo_agreement_id.version_id != version:
                raise UserError('现有合同与客户确认的报价版本不一致。')
            return self.nodo_agreement_id
        if version.order_id != self or not (version.approved_at and version.sent_at and version.accepted_at):
            raise UserError('请先登记客户接受的报价版本。')
        order = self.sudo().with_context(lang='zh_CN')
        document = version.customer_document
        order_lines = order.order_line.filtered(lambda line: not line.display_type).sorted(lambda line: (line.sequence, line.id))
        if not document or len(document['lines']) != len(order_lines):
            raise UserError('报价订货明细与确认版本不一致。')
        lines = []
        for row, line in zip(document['lines'], order_lines):
            accessories = [dict(name=item.product_id.nodo_quote_accessory_name,
                                model=item.model_code or item.product_id.default_code or '', quantity=item.quantity)
                           for item in line.nodo_attachments.filtered('selected')]
            lines.append(dict(row, accessories=accessories))
        number = self.env['ir.sequence'].sudo().with_company(self.company_id).next_by_code('nodo.contract.agreement')
        if not number:
            raise UserError('请先配置销售合同编号。')
        with workflow_change():
            agreement = self.env['nodo.contract.agreement'].sudo().create({
                'name': number, 'order_id': order.id, 'version_id': version.id, 'source_reference': version.name,
                'partner_id': order.partner_id.id, 'currency_id': order.currency_id.id, 'amount': document['total'],
                'buyer_name': document['buyer'], 'seller_name': document['seller'],
                'tax_mode': 'included' if document['tax_included'] else 'excluded', 'document': dict(document, lines=lines),
                'accepted_at': version.accepted_at, 'acceptance_note': version.acceptance_note,
                'commitment_date': order.commitment_date, 'payment_terms': document.get('payment_terms'),
            })
        self._nodo_write({'nodo_agreement_id': agreement.id})
        self._nodo_log_quote_event('agreement_created', version, note=agreement.name)
        return agreement.with_env(self.env)

    def action_nodo_generate_agreement(self):
        self.ensure_one()
        self._nodo_check_stage(('accepted',), SALES, APPROVAL)
        self._nodo_lock()
        self._nodo_check_stage(('accepted',), SALES, APPROVAL)
        return self._nodo_create_agreement(self._nodo_current_version(approved=True))._open()

    def action_nodo_open_agreement(self):
        self.ensure_one()
        self.check_access('read')
        if not self.nodo_agreement_id:
            raise UserError('该报价暂无关联合同。')
        return self.nodo_agreement_id._open()
