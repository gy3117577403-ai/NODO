from odoo import http
from odoo.exceptions import AccessError, ValidationError
from odoo.http import request

from odoo.addons.nodo_contract.controllers.customer_archive import CustomerArchiveController

from .order_release import response
from ..models.quote_model_artifacts import read_quote_model
from ..models.release_artifacts import digest


class QuoteModelFiles(CustomerArchiveController):
    @http.route('/nodo/contract/customer-archive/<int:customer_id>/<int:order_id>/<int:version_id>/cabinet/<int:line_id>',
                type='http', auth='user', methods=['GET'], readonly=True)
    def cabinet(self, customer_id, order_id, version_id, line_id, company_id=None):
        version = self._version(customer_id, order_id, version_id, company_id)
        if not version or version.order_id.state != 'sale':
            raise request.not_found()
        archive = request.env['nodo.contract.quote.model.archive']._for_version(version).filtered(
            lambda record: record.source_line_id == line_id)
        body = archive._published_mesh() if archive else b''
        if not body:
            raise request.not_found()
        result = response(body, '柜体三维归档.json', download=False)
        result.headers['X-Content-Type-Options'] = 'nosniff'
        return result


class QuoteWorkbenchFiles(http.Controller):
    @staticmethod
    def _order(order_id):
        order = request.env['sale.order'].browse(order_id).exists()
        if not order:
            raise request.not_found()
        order._nodo_check_quote_workbench()
        return order

    @http.route('/nodo/contract/quote-workbench/<int:order_id>/line/<int:line_id>/job/<int:job_id>/mesh',
                type='http', auth='user', methods=['GET'], readonly=True)
    def live_mesh(self, order_id, line_id, job_id):
        try:
            order = self._order(order_id)
            line = order._nodo_draw_assembly_line(line_id).sudo()
            design = line._nodo_current_draw_design()
            if order.nodo_quote_stage != 'costing' or not design:
                raise request.not_found()
            job = design._sale_model_job()
            if job.id != job_id:
                raise request.not_found()
            dimensions = dict(width=line.nodo_width, depth=line.nodo_depth, height=line.nodo_height)
            model = read_quote_model(job, design._job_payload(design.settings, 'preview', 0), dimensions)
        except (AccessError, ValidationError, OSError, ValueError, KeyError, TypeError):
            raise request.not_found() from None
        return self._mesh_response(model[0] if model else None)

    @http.route('/nodo/contract/quote-workbench/<int:order_id>/line/<int:line_id>/version/<int:version_id>/mesh',
                type='http', auth='user', methods=['GET'], readonly=True)
    def version_mesh(self, order_id, line_id, version_id):
        try:
            version = self._order(order_id)._nodo_workbench_version(version_id)
            archive = request.env['nodo.contract.quote.model.archive']._for_version(version).filtered(
                lambda item: item.source_line_id == line_id)
            if not archive:
                raise request.not_found()
            if archive.archive_kind:
                return self._mesh_response(archive._published_mesh())
            packet = version.nodo_handoff_snapshot[str(line_id)]
            job = archive.job_id
            if (not job or job.design_id.id != packet['recipe']['design_id'] or job.company_id != version.company_id
                    or job.preview_user_id or job.operation != 'preview' or job.edit_number != archive.design_edit):
                raise request.not_found()
            model = read_quote_model(job, archive.payload, packet['dimensions'])
        except (AccessError, ValidationError, OSError, ValueError, KeyError, TypeError):
            raise request.not_found() from None
        return self._mesh_response(model[0] if model else None)

    @http.route('/nodo/contract/quote-workbench/<int:order_id>/version/<int:version_id>/drawing/<int:drawing_id>',
                type='http', auth='user', methods=['GET'], readonly=True)
    def version_drawing(self, order_id, version_id, drawing_id):
        try:
            version = self._order(order_id)._nodo_workbench_version(version_id)
            for entry, drawing in version._nodo_archive_drawing_entries():
                if entry['id'] == drawing_id and drawing:
                    return response(drawing.pdf.content, drawing.filename, download=False)
        except AccessError:
            raise request.not_found() from None
        raise request.not_found()

    @http.route('/nodo/contract/quote-workbench/<int:order_id>/version/<int:version_id>/source/<int:attachment_id>',
                type='http', auth='user', methods=['GET'], readonly=True)
    def version_source(self, order_id, version_id, attachment_id, preview='0'):
        try:
            version = self._order(order_id)._nodo_workbench_version(version_id)
            entry = next((source for source in version.nodo_workbench_drawings or []
                          if source.get('attachment_id') == attachment_id), None)
            if entry:
                if attachment := version._nodo_workbench_source(attachment_id):
                    unfold = entry.get('category') == 'unfold'
                    if unfold and digest(attachment.raw.content) != entry['sha256']:
                        raise request.not_found()
                    stream = request.env['ir.binary']._get_stream_from(attachment, 'raw')
                    artifact = stream.get_response(as_attachment=unfold and preview != '1')
                    artifact.headers['Cache-Control'] = 'private, no-store'
                    artifact.headers['X-Content-Type-Options'] = 'nosniff'
                    if unfold:
                        artifact.headers['Content-Security-Policy'] = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
                    return artifact
        except AccessError:
            raise request.not_found() from None
        raise request.not_found()

    @staticmethod
    def _mesh_response(body):
        if not body:
            raise request.not_found()
        artifact = response(body, '柜体三维.json', download=False)
        artifact.headers['X-Content-Type-Options'] = 'nosniff'
        return artifact
