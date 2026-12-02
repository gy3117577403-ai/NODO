from werkzeug.exceptions import NotFound

from odoo import http
from odoo.exceptions import AccessError, UserError
from odoo.http import request

from odoo.addons.nodo_draw.controllers.files import artifact_response


class ConfigurationFiles(http.Controller):
    @http.route('/nodo/product-base/<string:key>/mesh/<int:job_id>', type='http', auth='user', methods=['GET'], readonly=True)
    def base_mesh(self, key, job_id):
        try:
            configurations = request.env['nodo.product.configuration']
            job = configurations._base_preview_job(key, job_id)
            path = configurations._base_mesh_path(job)
        except (AccessError, UserError):
            raise NotFound() from None
        if not path:
            raise NotFound()
        return artifact_response(path, '基础柜体.json')

    @http.route('/nodo/product-configuration/<int:configuration_id>/file/<string:key>',
                type='http', auth='user', methods=['GET'], readonly=True)
    def file(self, configuration_id, key):
        try:
            configuration = request.env['nodo.product.configuration']._entry(configuration_id)
            item = configuration._checked_file(key)
        except (AccessError, UserError):
            raise NotFound() from None
        if not item:
            raise NotFound()
        name, content = item
        mime = 'image/svg+xml' if name.endswith('.svg') else 'application/json'
        headers = [('Content-Type', mime), ('Cache-Control', 'private, no-store'), ('X-Content-Type-Options', 'nosniff'),
                   ('Content-Security-Policy', "sandbox; default-src 'none'; style-src 'unsafe-inline'")]
        if key in ('source', 'bom'):
            headers.append(('Content-Disposition', http.content_disposition(name)))
        return request.make_response(content, headers)
