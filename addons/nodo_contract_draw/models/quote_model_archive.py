from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools.binary import BinaryBytes

from odoo.addons.nodo_contract.models.quote_deletion import deleting_quote
from odoo.addons.nodo_contract.models.workflow import ADMIN, require_role, has_role
from odoo.addons.nodo_draw.models import specification
from odoo.addons.nodo_draw.models.workbench import DRAWING_FORMAT

from .quote_model_artifacts import archive_items, read_quote_model
from .release_artifacts import digest
from .sale_order import ENGINEERING


class QuoteModelArchive(models.Model):
    _name = 'nodo.contract.quote.model.archive'
    _description = '报价版本三维归档'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True)
    version_id = fields.Many2one('nodo.contract.quote.version', required=True, check_company=True,
                                readonly=True, ondelete='restrict', index=True)
    source_line_id = fields.Integer(required=True, readonly=True)
    job_id = fields.Many2one('nodo.draw.job', check_company=True, readonly=True, ondelete='set null', groups=ADMIN)
    payload = fields.Json(required=True, readonly=True, groups=ADMIN)
    design_edit = fields.Integer(required=True, readonly=True)
    archive_kind = fields.Selection([('original', '已归档三维'), ('supplement', '同版补档')], readonly=True)
    archived_at = fields.Datetime(readonly=True)
    archived_by = fields.Many2one('res.users', readonly=True)
    mesh = fields.Binary(attachment=True, readonly=True, copy=False, groups=ADMIN)
    mesh_sha256 = fields.Char(readonly=True, copy=False)
    manifest = fields.Json(readonly=True, copy=False, groups=ADMIN)
    issue = fields.Char(readonly=True)

    _one_per_line_revision = models.Constraint('UNIQUE(version_id, source_line_id)', '报价柜体行的三维归档已存在。')

    def write(self, values):
        if any(self.mapped('archive_kind')):
            raise UserError('已归档的报价三维禁止修改。')
        return super().write(values)

    @api.ondelete(at_uninstall=False)
    def _unlink_frozen_archive(self):
        if not deleting_quote() and any(self.mapped('archive_kind')):
            raise UserError('已归档的报价三维禁止删除。')

    @api.model
    def _for_version(self, version):
        return self.sudo().search([('company_id', '=', version.company_id.id), ('version_id', '=', version.id)])

    def _take_model(self, kind, user_id):
        self.ensure_one()
        self.env.cr.execute('SELECT id FROM nodo_contract_quote_model_archive WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset(['archive_kind', 'job_id', 'issue'])
        if self.archive_kind:
            return True
        packet = (self.version_id.nodo_handoff_snapshot or {}).get(str(self.source_line_id), {})
        job = self.job_id
        try:
            if (not job or not packet or job.company_id != self.company_id or job.edit_number != self.design_edit
                    or job.design_id.id != packet['recipe'].get('design_id') or job.preview_user_id or job.operation != 'preview'):
                raise ValidationError('同版 CAD 批次缺失或已变更。')
            result = read_quote_model(job, self.payload, packet['dimensions'])
            if result is None:
                return False
            body, manifest = result
            manifest['job_id'] = job.id
            manifest['items'] = archive_items(packet, manifest)
        except ValidationError as error:
            self.issue = str(error)
            return False
        except (OSError, ValueError, KeyError, TypeError):
            self.issue = '同版 CAD 成果无法读取或格式有误。'
            return False
        self.write(dict(archive_kind=kind, archived_by=user_id, archived_at=fields.Datetime.now(),
                        mesh=BinaryBytes(body, filename=f'{self.version_id.name.replace(" / ", "-")}-mesh.json'),
                        mesh_sha256=digest(body), manifest=manifest, issue=False))
        return True

    def _archive_details(self, can_supplement):
        self.ensure_one()
        order = self.version_id.order_id
        if not self.archive_kind:
            return dict(state='pending', issue=self.issue or '发出时三维未归档，等待核对同版成果。',
                        can_supplement=bool(self.job_id and can_supplement))
        return dict(state=self.archive_kind, archived_at=fields.Datetime.to_string(self.archived_at),
                    batch=self.manifest['job_id'], design_edit=self.design_edit, hardware=self.manifest.get('hardware', []),
                    mounted_count=len(self.manifest.get('mounted', [])),
                    src=f'/nodo/contract/customer-archive/{order.partner_id.commercial_partner_id.id}/{order.id}/'
                        f'{self.version_id.id}/cabinet/{self.source_line_id}?company_id={self.company_id.id}')

    def _published_mesh(self):
        self.ensure_one()
        content = self.mesh.content if self.archive_kind and self.mesh else b''
        return content if content and digest(content) == self.mesh_sha256 else b''

    def _supplement(self, user_id):
        self.ensure_one()
        if not self.version_id.sent_at or not self.version_id.approved_at:
            raise UserError('请先登记此报价版本已发出。')
        if not self._take_model('supplement', user_id):
            raise UserError(self.issue or '同版 CAD 批次尚未完成。')


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    def _nodo_prepare_quote_models(self, version):
        jobs = self.env['nodo.draw.job'].sudo()
        archives = self.env['nodo.contract.quote.model.archive'].sudo()
        packets = version.nodo_handoff_snapshot
        for line in self:
            recipe = packets[str(line.id)]['recipe']
            if not recipe:
                continue
            design = line._nodo_current_draw_design()
            if design.id != recipe['design_id']:
                continue
            payload = dict(operation='preview', drawing_format=DRAWING_FORMAT, quantity=design.bom['quantity'],
                           source=recipe['source'], source_version=recipe['source_version'],
                           parameters=specification.parameters(recipe['settings'], recipe['library'], 0))
            job = design._sale_model_job()
            if job.payload != payload or job.edit_number != recipe['design_edit'] or job.final_state == 'failed':
                job = jobs.create(dict(design_id=design.id, company_id=line.company_id.id, operation='preview',
                                       edit_number=recipe['design_edit'], version=0, payload=payload))
                self.env.ref('nodo_draw.cron_dispatch').sudo()._trigger()
            archives.create(dict(company_id=line.company_id.id, version_id=version.id, source_line_id=line.id,
                                 job_id=job.id, payload=payload, design_edit=recipe['design_edit']))


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _nodo_archive_before_send(self, version):
        super()._nodo_archive_before_send(version)
        for archive in self.env['nodo.contract.quote.model.archive']._for_version(version):
            archive._take_model('original', self.env.uid)


class ResPartner(models.Model):
    _inherit = 'res.partner'

    def action_nodo_supplement_quote_model(self, order_id, version_id, line_id):
        require_role(self.env, ENGINEERING)
        if any(type(record_id) is not int or record_id <= 0 for record_id in (order_id, version_id, line_id)):
            raise UserError('请选择对应销售订单、报价版本和柜体行。')
        order = self._nodo_archive_order(order_id)
        version = self._nodo_archive_versions(order, [version_id])
        if order.state != 'sale' or not version:
            raise UserError('此销售订单找不到所选的已发报价版本。')
        archive = self.env['nodo.contract.quote.model.archive']._for_version(version).filtered(
            lambda record: record.source_line_id == line_id)
        if not archive:
            raise UserError('此柜体行没有可补档的冻结 CAD 批次。')
        archive._supplement(self.env.uid)
        return True


class OrderHandoff(models.Model):
    _inherit = 'nodo.contract.handoff'

    quote_model_can_supplement = fields.Boolean(compute='_compute_quote_model_can_supplement')

    def _quote_model_archive(self):
        self.ensure_one()
        return self.env['nodo.contract.quote.model.archive']._for_version(self.sudo().version_id).filtered(
            lambda record: record.source_line_id == self.line_id.id)

    def _compute_quote_model_can_supplement(self):
        permitted = has_role(self.env, ENGINEERING)
        for handoff in self:
            archive = handoff._quote_model_archive() if permitted else False
            handoff.quote_model_can_supplement = bool(archive and archive.job_id and not archive.archive_kind)

    def action_nodo_supplement_quote_model(self):
        self.ensure_one()
        require_role(self.env, ENGINEERING)
        self.check_access('read')
        if self.company_id != self.env.company:
            raise UserError('请在此交接对应的公司中补档。')
        archive = self._quote_model_archive()
        if not archive:
            raise UserError('此交接没有可补档的冻结 CAD 批次。')
        archive._supplement(self.env.uid)
        return {'type': 'ir.actions.client', 'tag': 'reload'}
