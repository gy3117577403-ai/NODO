from io import BytesIO
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

from werkzeug.exceptions import NotFound

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request
from odoo.http.stream import Stream

from odoo.addons.nodo_contract.models.workflow import has_role
from odoo.addons.nodo_draw.controllers.files import DrawFiles

from ..models.order_release import ENGINEERING, LOCKED_STATES
from ..models.release_artifacts import candidate_file, checked_results, digest, engineering_bom, read_candidate


MIME_TYPES = {'.csv': 'text/csv; charset=utf-8', '.zip': 'application/zip', '.pdf': 'application/pdf',
              '.svg': 'image/svg+xml', '.json': 'application/json'}


def response(body, filename, *, download=True):
    ext = PurePosixPath(filename).suffix
    stream = Stream(type='data', data=body, size=len(body), download_name=filename, public=False,
                    mimetype=MIME_TYPES.get(ext, 'application/octet-stream'))
    artifact = stream.get_response(as_attachment=download)
    artifact.headers['Cache-Control'] = 'private, no-store'
    if ext == '.svg':
        artifact.headers['Content-Security-Policy'] = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
    return artifact


class OrderReleaseFiles(DrawFiles):
    @http.route()
    def artifact(self, job_id, key, **kwargs):
        job = request.env['nodo.draw.job'].browse(job_id).exists()
        if job:
            job.check_access('read')
            if job.order_release_id:
                raise NotFound()
        return super().artifact(job_id, key, **kwargs)

    @http.route('/nodo/draw/order-release/<int:release_id>/<string:kind>/<string:key>', type='http', auth='user', methods=['GET'])
    def release_file(self, release_id, kind, key):
        release = request.env['nodo.draw.order.release'].search([('id', '=', release_id)], limit=1)
        if not release:
            raise NotFound()
        record = release.sudo()
        if kind == 'formal':
            if release.state not in LOCKED_STATES or not record.archive:
                raise NotFound()
            body = record.archive.content
            if digest(body) != record.archive_digest:
                raise NotFound('归档图包校验失败。')
            if key == 'bundle':
                return response(body, record._archive_name())
            if key not in record.manifest['files']:
                raise NotFound()
            entry = record.manifest['files'][key]
            try:
                with ZipFile(BytesIO(body)) as archive:
                    member = archive.read(entry['path'])
            except (BadZipFile, KeyError) as error:
                raise NotFound('归档文件缺失。') from error
            if digest(member) != entry['sha256']:
                raise NotFound('归档文件校验失败。')
            return response(member, f'{release.order_reference}-{release.name}-{PurePosixPath(entry["path"]).name}')
        if kind != 'candidate' or not has_role(request.env, ENGINEERING) or release.state != 'review':
            raise NotFound()
        if not record.job_id or record.submission_digest != record._design_signature():
            raise NotFound()
        try:
            root, status = read_candidate(record.job_id)
            if key == 'assembly':
                view = next(row for row in status['sheets'] if row['category'] == 'assembly')
                return response(candidate_file(root, status['files'][view['key'] + 'p']), '待复核-总装图.svg', download=False)
            if key == 'bom':
                packet = record.handoff_id.packet
                parts, rows = checked_results(root, status, packet)
                identity = record._trace_identity('', False)
                return response(engineering_bom(packet, parts, rows, identity), '待复核-工程BOM.csv')
        except (UserError, KeyError, StopIteration) as error:
            raise NotFound('候选成果暂不可用。') from error
        raise NotFound()
