from odoo import fields, models

from .workflow import COST_GROUPS


class QuoteVersion(models.Model):
    _name = 'nodo.contract.quote.version'
    _description = '单柜报价版本'
    _order = 'order_id, number desc'
    _rec_name = 'name'
    _check_company_auto = True

    order_id = fields.Many2one('sale.order', string='报价', required=True, ondelete='restrict', index=True, check_company=True)
    company_id = fields.Many2one(related='order_id.company_id', store=True, index=True)
    number = fields.Integer(string='版本号', required=True)
    name = fields.Char(string='版本', required=True)
    fingerprint = fields.Char(required=True, groups=COST_GROUPS)
    calculated_by = fields.Many2one('res.users', string='核算员', required=True)
    approved_by = fields.Many2one('res.users', string='批准人')
    approved_at = fields.Datetime(string='批准时间')
    sent_by = fields.Many2one('res.users', string='发出登记人')
    sent_at = fields.Datetime(string='发出时间')
    accepted_by = fields.Many2one('res.users', string='客户确认登记人')
    accepted_at = fields.Datetime(string='客户确认时间')
    acceptance_note = fields.Text(string='客户确认依据')
    customer_document = fields.Json(string='对客快照', required=True, groups=COST_GROUPS)
    nodo_archive_quote_pdf_id = fields.Many2one('ir.attachment', string='归档对客报价 PDF', readonly=True,
                                               copy=False, ondelete='restrict', groups=COST_GROUPS)
    pricing_data = fields.Json(string='计价快照', groups=COST_GROUPS, required=True)
    cost_summary = fields.Html(string='报价与成本', sanitize=True, groups=COST_GROUPS)

    _unique_order_number = models.Constraint('UNIQUE(order_id, number)', '此报价的版本号已经存在。')

    def _nodo_archive_summary(self):
        self.ensure_one()
        return {
            'id': self.id, 'label': f'V{self.number}', 'reference': self.name,
            'sent_at': fields.Datetime.to_string(self.sent_at),
            'accepted_at': fields.Datetime.to_string(self.accepted_at),
        }

    def _nodo_archive_quote_pdf(self):
        self.ensure_one()
        attachment = self.sudo().nodo_archive_quote_pdf_id
        if (attachment.exists() and attachment.type == 'binary' and attachment.mimetype == 'application/pdf' and attachment.file_size
                and attachment.company_id.id == self.company_id.id
                and attachment.res_model == self._name and attachment.res_id == self.id):
            return attachment
        return self.env['ir.attachment'].browse()

    def _nodo_archive_drawing_entries(self):
        return []

    def _nodo_archive_snapshot(self):
        self.ensure_one()
        document = self.sudo().customer_document or {}
        quote = {key: document.get(key) for key in ('number', 'version', 'seller', 'buyer', 'date', 'delivery',
                                                     'currency', 'tax_included', 'payment_terms', 'total')}
        quote['currency'] = quote['currency'] or 'CNY'
        quote['lines'] = [{key: row.get(key) for key in ('line_id', 'name', 'specification', 'quantity', 'unit',
                                                         'unit_price', 'total', 'remark')}
                          for row in document.get('lines') or []]
        attachment = self._nodo_archive_quote_pdf()
        return {**self._nodo_archive_summary(), 'company_id': self.company_id.id, 'quote': quote if document else False,
                'quote_pdf': attachment.name if attachment else False,
                'drawings': [item for item, _file in self._nodo_archive_drawing_entries()]}
