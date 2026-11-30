from werkzeug.exceptions import NotFound

from odoo import http
from odoo.exceptions import ValidationError
from odoo.http import request

from odoo.addons.nodo_contract_draw.controllers.order_release import response

from ..models.release_bom import archived_asset


class EngineeringFiles(http.Controller):
    @http.route('/nodo/supply/engineering/<int:version_id>/bom', type='http', auth='user', methods=['GET'])
    def bom(self, version_id):
        version = request.env['nodo.supply.engineering.version'].search([('id', '=', version_id)], limit=1)
        if not version:
            raise NotFound()
        try:
            content = archived_asset(version.sudo().release_id, 'bom')
        except ValidationError as error:
            raise NotFound() from error
        return response(content, f'{version.order_reference}-{version.name}-工程BOM.csv')
