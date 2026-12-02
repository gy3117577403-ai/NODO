from hashlib import sha256

from odoo import http
from odoo.exceptions import AccessError, MissingError, UserError
from odoo.http import request
from odoo.http.stream import content_disposition


class CustomerArchiveController(http.Controller):
    def _version(self, customer_id, order_id, version_id, company_id):
        partners = request.env['res.partner']
        if company_id is not None:
            try:
                company = int(company_id)
            except (TypeError, ValueError):
                raise request.not_found() from None
            if company not in request.env.user.company_ids.ids:
                raise request.not_found()
            partners = partners.with_context(allowed_company_ids=[company])
        customer = partners.browse(customer_id).exists()
        if customer:
            try:
                order = customer._nodo_archive_order(order_id)
                return customer._nodo_archive_versions(order, [version_id])
            except (AccessError, MissingError, UserError):
                return None
        return None

    def _pdf(self, content, filename, download):
        if not content.startswith(b'%PDF-'):
            raise request.not_found()
        return request.make_response(content, headers=[
            ('Content-Type', 'application/pdf'),
            ('Content-Disposition', content_disposition(filename, 'attachment' if download == '1' else 'inline')),
            ('Cache-Control', 'private, no-store'),
            ('X-Content-Type-Options', 'nosniff'),
        ])

    @http.route('/nodo/contract/customer-archive/<int:customer_id>/<int:order_id>/<int:version_id>/quote',
                type='http', auth='user', methods=['GET'], readonly=True)
    def quote_pdf(self, customer_id, order_id, version_id, download=None, company_id=None):
        version = self._version(customer_id, order_id, version_id, company_id)
        attachment = version and version._nodo_archive_quote_pdf()
        pdf = attachment and attachment.raw
        if not pdf:
            raise request.not_found()
        return self._pdf(pdf.content, attachment.name, download)

    @http.route('/nodo/contract/customer-archive/<int:customer_id>/<int:order_id>/<int:version_id>/drawing/<int:drawing_id>',
                type='http', auth='user', methods=['GET'], readonly=True)
    def drawing_pdf(self, customer_id, order_id, version_id, drawing_id, download=None, company_id=None):
        version = self._version(customer_id, order_id, version_id, company_id)
        if version:
            for entry, file in version._nodo_archive_drawing_entries():
                if entry['id'] == drawing_id and file:
                    pdf = file.pdf
                    content = pdf.content if pdf else b''
                    if sha256(content).hexdigest() == entry['digest']:
                        return self._pdf(content, entry['filename'], download)
        raise request.not_found()
