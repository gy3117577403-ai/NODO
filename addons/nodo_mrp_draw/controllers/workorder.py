from io import BytesIO
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from werkzeug.exceptions import NotFound

from odoo import http
from odoo.http import request

from odoo.addons.nodo_contract.models.workflow import has_role
from odoo.addons.nodo_contract_draw.controllers.order_release import response
from odoo.addons.nodo_contract_draw.models.order_release import ENGINEERING
from odoo.addons.nodo_contract_draw.models.release_artifacts import digest, json_bytes

from ..models.engineering import PRODUCTION


class ProductionFiles(http.Controller):
    @http.route('/nodo/production/job/<int:job_id>/<string:mode>', type='http', auth='user', methods=['GET'])
    def job_pack(self, job_id, mode):
        record = request.env['nodo.mrp.execution'].search([('id', '=', job_id)], limit=1)
        if not record or record.company_id not in request.env.companies or mode not in ('work', 'archive'):
            raise NotFound()
        if mode == 'archive' and not has_role(request.env, PRODUCTION, ENGINEERING):
            raise NotFound()
        job = record.sudo()
        if mode == 'work' and job._drawing_issue():
            raise NotFound()
        release = job.source_id.release_id
        body = release.archive.content
        if digest(body) != release.archive_digest:
            raise NotFound('正式工程图包校验失败。')
        buffer = BytesIO()
        files = {}
        try:
            with ZipFile(BytesIO(body)) as source, ZipFile(buffer, 'w', ZIP_DEFLATED, compresslevel=3) as pack:
                for key in ('bom', *(job.asset_keys or [])):
                    if key == 'layout':
                        content = job.handoff_id.layout_pdf.content
                        entry = dict(path='板坯排版图.pdf', sha256=job.layout_digest)
                    else:
                        entry = release.manifest['files'][key]
                        content = source.read(entry['path'])
                    if digest(content) != entry['sha256']:
                        raise NotFound('工单附件校验失败。')
                    pack.writestr(entry['path'], content)
                    files[key] = entry
                pack.writestr('工单放行清单.json', json_bytes(dict(order=job.order_reference, job=job.name, quote=job.quote_reference,
                    customer_revision=job.drawing_revision, engineering_revision=job.version,
                    source_sha256=release.archive_digest, workorder=job.id, workshop_path=f'/odoo/workshop-jobs/{job.id}',
                    self_made=job._part_rows(), files=files)))
        except (BadZipFile, KeyError, TypeError) as error:
            raise NotFound('工单归档不完整。') from error
        return response(buffer.getvalue(), f'{job.order_reference}-{job.version}-工单{job.id}.zip')
