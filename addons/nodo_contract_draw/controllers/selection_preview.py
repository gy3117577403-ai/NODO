from odoo import http
from odoo.http import request

from odoo.addons.nodo_draw.controllers.files import artifact_response


class QuoteSelectionPreview(http.Controller):
    @http.route('/nodo/contract/drawing/<int:drawing_id>/selection-preview/<int:model_id>/<string:kind>',
                type='http', auth='user', methods=['GET'], readonly=True)
    def selection_preview(self, drawing_id, model_id, kind):
        drawing = request.env['nodo.contract.drawing'].search([('id', '=', drawing_id)], limit=1)
        asset = drawing._ae_selection_preview_file(model_id, kind) if drawing else None
        if not asset:
            raise request.not_found()
        result = artifact_response(*asset)
        result.headers['X-Content-Type-Options'] = 'nosniff'
        return result
