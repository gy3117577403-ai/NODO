import re
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from odoo import fields, models
from odoo.exceptions import UserError, ValidationError

from odoo.addons.nodo_contract.models.workflow import ADMIN
from odoo.addons.nodo_contract_draw.models.quote_model_artifacts import archive_items, read_quote_model
from odoo.addons.nodo_contract_draw.models.release_artifacts import digest, json_bytes
from odoo.addons.nodo_draw.models import specification
from odoo.addons.nodo_draw.models.standard_drawings import sheet_profile
from odoo.addons.nodo_draw.models.workbench import online
from odoo.addons.nodo_draw_cost.models.coating_template import match_part, part_recipe


def capture_coating(design, model):
    stored = design.coating_plan or {}
    if not stored.get('sale_measurement') or stored.get('model_token') != model.token:
        return {}
    jobs = design.env['nodo.draw.job'].sudo().search([
        ('design_id', '=', design.id), ('operation', '=', 'coating_geometry'),
        ('edit_number', '=', model.edit_number),
    ], order='id desc')
    for job in jobs:
        if job.payload.get('model_token') != model.token:
            continue
        try:
            geometry = design._read_coating_geometry(job)
        except UserError:
            continue
        if geometry['signature'] == stored.get('geometry'):
            selected = stored['plan']['parts']
            recipes = {part['id']: part_recipe(part, selected[part['id']]) for part in geometry['parts']
                       if part['id'] in selected}
            return dict(saved=stored, parts=recipes)
    return dict(saved=stored)


def capture_bundle(design, packet):
    model, usage, ready, output = design._sale_quote_output()
    if not ready:
        return {}, []
    try:
        result = read_quote_model(model, model.payload, packet['dimensions'])
    except (ValidationError, OSError, ValueError, KeyError, TypeError):
        return {}, []
    if not result:
        return {}, []
    mesh, manifest = result
    basis = dict(parameters=model.payload['parameters'], batch=model.id, edit=model.edit_number,
                 items=archive_items(packet, manifest), hardware=manifest['hardware'],
                 coating=capture_coating(design, model))
    files = [('mesh', '柜体装配.json', mesh)]
    if output.get('state') == 'done':
        measured, _parameters, profile = design._native_sheet_inputs(usage.id, shared=True)
        flats = design._sale_quote_flats(usage)
        basis.update(usage=usage.id, sheet_profile=profile, review=usage.nodo_quote_flat_review,
                     measurements=measured, flat_keys=[row['key'] for row, _ in flats])
        files.extend((row['key'], f'{row["code"]}-{row["name"]}-展开.svg', path.read_bytes())
                     for row, path in flats)
    return basis, files


class QuoteVersion(models.Model):
    _inherit = 'nodo.contract.quote.version'

    def _nodo_store_quote_engineering(self, packages):
        super()._nodo_store_quote_engineering(packages)
        archive = []
        for packet in self.nodo_quote_engineering:
            design, model, usage, flats = packages[packet['line']]
            data, _parameters, profile = design._native_sheet_inputs(usage.id, shared=True)
            archive.append(dict(packet, measurements=data, sheet_profile=profile,
                                flat_keys=[row['key'] for row, _ in flats], coating=capture_coating(design, model)))
        self.nodo_quote_engineering = archive


class DrawDesign(models.Model):
    _inherit = 'nodo.draw.design'

    def _create_sale_model_job(self):
        job = super()._create_sale_model_job()
        line = self._sale_quote_line()
        if not line or self.edit_number != 1 or not line.nodo_product_history_id or line.nodo_product_reuse_mode != 'exact':
            return job
        archive = line.nodo_product_history_id
        basis, mesh, flats = archive._engineering_bundle()
        if not basis or not mesh or not flats:
            return job
        archived = basis['parameters']
        parameters = job.payload['parameters']
        # A repeat keeps the validated hole layout if the same panels and mounts still apply.
        settings = self.settings
        if parameters != archived and parameters == dict(archived, holes=parameters['holes']):
            recipe = archive._archived_recipe()
            candidate = dict(settings, holes=recipe.get('settings', {}).get('holes', []))
            if specification.parameters(candidate, self.library, 0) == archived:
                self.sudo().write({'settings': candidate})
                job.sudo().write({'payload': self._job_payload(candidate, 'preview', 0)})
                parameters = job.payload['parameters']
        profile = sheet_profile(self.bom, self.settings['kind'])
        if parameters != archived or profile != basis['sheet_profile']:
            return job
        job.sudo()._store_reused_output({'mesh': ('mesh.json', mesh)})
        usage = self.env['nodo.draw.job'].sudo().create(dict(
            design_id=self.id, company_id=self.company_id.id, operation='sheet_usage', edit_number=self.edit_number,
            version=0, payload=dict(operation='sheet_usage', model_token=job.token, sheet_profile=profile,
                                    source=self.source, source_version=self.source_version),
            nodo_quote_flat_review=basis.get('review') or False,
        ))
        usage._store_reused_output(dict(usage=('usage.json', json_bytes(basis['measurements'])), **flats))
        vals = {'sale_sheet_usage_id': usage.id}
        coating = basis.get('coating', {}).get('saved')
        if coating:
            vals.update(coating_plan=dict(coating, model_token=job.token), coating_revision=1)
        self.sudo().write(vals)
        line._nodo_attach_repeat_original()
        return job

    def _prepare_sale_sheet_usage(self, job):
        super()._prepare_sale_sheet_usage(job)
        line = self._sale_quote_line()
        template = line.nodo_product_configuration_id if line else False
        template = template.sudo() if template else False
        if (not template or self.coating_plan or not online() or
                template.selection['display_color'] != line.nodo_color or template.selection['coating_type'] != line.nodo_coating or
                job._info().get('state') != 'done' or not template.baseline.get('coating', {}).get('parts')):
            return
        jobs = self.env['nodo.draw.job'].sudo()
        payload = dict(operation='coating_geometry', model_token=job.token, source=self.source,
                       source_version=self.source_version, schema=2)
        if not jobs.search_count([('design_id', '=', self.id), ('operation', '=', payload['operation']),
                                  ('edit_number', '=', self.edit_number), ('preview_user_id', '=', False)], limit=1):
            jobs.create(dict(design_id=self.id, company_id=self.company_id.id, operation=payload['operation'],
                             edit_number=self.edit_number, version=0, payload=payload))
            self.env.ref('nodo_draw.cron_dispatch').sudo()._trigger()

    def _apply_product_coating(self, job):
        line = self._sale_quote_line()
        template = line.nodo_product_configuration_id if line else False
        template = template.sudo() if template else False
        if (not template or self.coating_plan or line.order_id.nodo_quote_stage != 'costing'
                or template.selection['display_color'] != line.nodo_color or template.selection['coating_type'] != line.nodo_coating
                or job.edit_number != self.edit_number or job.payload.get('model_token') != self._sale_model_job().token):
            return
        recipe = template.baseline.get('coating', {})
        if not recipe.get('parts'):
            return
        geometry = self._read_coating_geometry(job)
        plan = dict(default_rate=recipe['saved']['plan']['default_rate'], parts={})
        issues = {}
        for part in geometry['parts']:
            picked, issue = match_part(part, recipe['parts'].get(part['id']))
            if issue:
                issues[part['id']] = issue
            else:
                plan['parts'][part['id']] = picked
        if plan['parts']:
            self._store_coating_plan(geometry, plan, {'name': template.name, 'version': template.number},
                                     issues, model_token=job.payload['model_token'])


class DrawJob(models.Model):
    _inherit = 'nodo.draw.job'

    nodo_reused_files = fields.Json(string='复购同版核算成果', readonly=True, copy=False, groups=ADMIN)

    def _store_reused_output(self, files):
        self.ensure_one()
        attachments = self.env['ir.attachment'].sudo().create([
            dict(name=name, raw=body, type='binary', company_id=self.company_id.id, res_model=self._name, res_id=self.id,
                 res_field='nodo_reused_files')
            for name, body in files.values()
        ])
        self.nodo_reused_files = {key: dict(name=name, attachment_id=attachment.id, sha256=digest(body))
                                  for (key, (name, body)), attachment in zip(files.items(), attachments)}

    def _restore_reused_output(self):
        self.ensure_one()
        folder = self._folder()
        if folder.is_dir():
            return
        files = self.nodo_reused_files
        attachments = self.env['ir.attachment'].sudo()
        folder.parent.mkdir(parents=True, exist_ok=True)
        # Publish the finished request as one directory so the CAD worker cannot pick up a partial import.
        with TemporaryDirectory(prefix='.archive-', dir=folder.parent) as temporary:
            target = Path(temporary) / self.token
            run = target / ('run-' + uuid4().hex)
            run.mkdir(parents=True)
            for row in files.values():
                name = row['name']
                if not re.fullmatch(r'[a-z_]+\.(json|svg)', name):
                    raise UserError('复购成果文件格式无效。')
                attachment = attachments.browse(row['attachment_id']).exists()
                body = attachment.raw.content if attachment.raw else b''
                if not body or digest(body) != row['sha256']:
                    raise UserError('复购成果缺失或已变化。')
                (run / name).write_bytes(body)
            (target / 'request.json').write_bytes(json_bytes(self.payload))
            (target / 'status.json').write_bytes(json_bytes(dict(state='done', stage='复用同版成果', progress=100,
                run=run.name, files={key: row['name'] for key, row in files.items()}, issues=[])))
            try:
                target.rename(folder)
            except FileExistsError:
                if not folder.is_dir():
                    raise

    def _dispatch(self):
        jobs = self._lock_dispatch_batch()
        for job in jobs.sudo().filtered('nodo_reused_files'):
            try:
                job._restore_reused_output()
            except (OSError, UserError):
                # A damaged archive can be regenerated by the normal engineering queue.
                job.nodo_reused_files = False
        jobs = super(DrawJob, jobs)._dispatch()
        for job in jobs.sudo().filtered(
                lambda row: row.operation == 'coating_geometry' and row.final_state == 'done' and not row.preview_user_id):
            try:
                with self.env.cr.savepoint():
                    job.design_id._apply_product_coating(job)
            except UserError:
                # The current model remains available for manual coating review.
                continue
        return jobs
