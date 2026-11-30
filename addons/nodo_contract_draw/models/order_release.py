from collections import Counter
from pathlib import PurePath

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.binary import BinaryBytes

from odoo.addons.nodo_contract.models.workflow import ADMIN, has_role, internal_change, require_role, workflow_change
from odoo.addons.nodo_contract.services.drawing_reader import inspect_file

from .release_artifacts import digest, json_bytes, make_release_archive
from .sale_order import ENGINEERING


REVIEWER = 'nodo_contract_draw.group_role_drawing_release'
LOCKED_STATES = ('released', 'superseded')
RELEASE_STATES = [('draft', '技术校核'), ('review', '待复核'), ('released', '已放行'), ('superseded', '已替代')]
CHECKS = [
    ('source', '客户原图与改图', '核对客户原图及订单规格。确认铭牌等改图位置、孔位和固定方式，注明对应工程图或孔号。'),
    ('sheet', '柜体与板件', '核对实际尺寸、门型、板厚、材质和喷涂，检查门板及加强件的展开、折弯及孔位。'),
    ('a3', 'A3 资料盒', '确认右门内侧安装、隔距件、固定方式、加工孔和开门间隙。'),
    ('a4', 'A4 资料盒', '按订单数量逐件核对型号版次、安装面、定位、方向、紧固与干涉，附安装图。'),
    ('ms813', 'MS813 锁具', '核对实际锁体、方孔、锁舌进深和固定方式，附实物试装与开关门记录。'),
    ('ms821', 'MS821 锁具', '核对供货型号、门孔、杆长和料号、导向座、扣座，再核对锁闭、收杆、开关门与密封，附依据。'),
    ('bom', '图纸与 BOM', '逐项核对孔位及全部自制和外购物料、单位、单台与整单用量及套件包含范围。'),
]
FILE_CHECKS = {'a4', 'ms813', 'ms821'}
ORDER_CHECKS = {'a3': 'JN-ATT-010', 'a4': 'JN-ATT-011', 'ms813': '30102000002', 'ms821': '30104000002'}


class OrderDrawingRelease(models.Model):
    _name = 'nodo.draw.order.release'
    _description = '订单工程图纸及 BOM 放行'
    _check_company_auto = True
    _order = 'handoff_id, revision desc'

    handoff_id = fields.Many2one('nodo.contract.handoff', required=True, readonly=True, check_company=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='handoff_id.company_id', store=True, index=True)
    design_id = fields.Many2one('nodo.draw.design', required=True, readonly=True, check_company=True, ondelete='restrict', index=True)
    name = fields.Char(string='工程版', required=True, readonly=True)
    revision = fields.Integer(required=True, readonly=True)
    order_reference = fields.Char(related='handoff_id.order_reference', string='销售订单', store=True)
    quote_reference = fields.Char(related='handoff_id.quote_reference', string='客户确认报价')
    drawing_number = fields.Char(related='handoff_id.drawing_number', string='客户图号')
    drawing_revision = fields.Char(related='handoff_id.drawing_revision', string='客户图版')
    product_name = fields.Char(related='handoff_id.product_name', string='柜体')
    state = fields.Selection(RELEASE_STATES, string='放行状态', default='draft', required=True, readonly=True, index=True)
    check_ids = fields.One2many('nodo.draw.order.release.check', 'release_id', string='必检项目')
    blockers = fields.Text(string='待完成', compute='_compute_release_progress')
    job_id = fields.Many2one('nodo.draw.job', string='候选出图批次', readonly=True, check_company=True, ondelete='restrict')
    job_state = fields.Selection([('queued', '等待出图'), ('running', '出图中'), ('done', '候选图包已生成'),
                                  ('failed', '生成失败')], string='CAD 状态', compute='_compute_release_progress')
    job_note = fields.Char(string='生成结果', compute='_compute_release_progress')
    design_edit = fields.Integer(string='设计修订', readonly=True)
    submission_digest = fields.Char(groups=ADMIN)
    submitted_by = fields.Many2one('res.users', string='技术提交人', readonly=True)
    submitted_at = fields.Datetime(string='提交时间', readonly=True)
    released_by = fields.Many2one('res.users', string='放行负责人', readonly=True)
    released_at = fields.Datetime(string='放行时间', readonly=True)
    return_note = fields.Text(string='上次退回说明', readonly=True)
    archive = fields.Binary(attachment=False, readonly=True, copy=False, groups=ADMIN)
    archive_digest = fields.Char(string='正式图包 SHA-256', readonly=True, copy=False)
    manifest = fields.Json(readonly=True, copy=False)

    _unique_release = models.Constraint('UNIQUE(handoff_id, revision)', '该交接已有这个工程版。')

    def _lock_release(self):
        self.ensure_one()
        self.check_access('read')
        self.flush_recordset()
        self.env.cr.execute('SELECT id FROM nodo_draw_order_release WHERE id = %s FOR UPDATE', [self.id])
        self.invalidate_recordset(flush=False)
        return self.sudo()

    def _change(self, **values):
        with workflow_change():
            self.sudo().write(values)

    def write(self, values):
        if not internal_change():
            self.check_access('write')
            require_role(self.env, ENGINEERING)
            if set(values) != {'check_ids'}:
                raise AccessError('工程版次、复核和正式归档由放行流程维护。')
            for release in self:
                record = release._lock_release()
                if record.state != 'draft' or any(cmd[0] != Command.UPDATE or cmd[1] not in record.check_ids.ids
                                                  for cmd in values['check_ids']):
                    raise AccessError('只能修改当前草稿中的已有校核项目。')
        return super().write(values)

    def _source(self):
        self.ensure_one()
        handoff = self.handoff_id._check_workflow((ENGINEERING,))
        if handoff.state != 'accepted' or handoff.design_id != self.design_id:
            raise UserError('请先完成同版技术交接并打开本订单工程副本。')
        if errors := handoff._blocking_items(verify_file=True):
            raise UserError('\n'.join(errors))
        return handoff

    def _build_payload(self, revision):
        handoff = self.handoff_id
        design = self.design_id
        return dict(design._job_payload(design.settings, 'build', revision), quantity=handoff.quantity,
                    coating={'order_spec': handoff.packet['finish'], 'revision': design.coating_revision,
                             'plan': design.coating_plan or {}})

    def _design_signature(self):
        release = self.sudo()
        return digest(json_bytes(dict(handoff=release.handoff_id.id, customer_file=release.handoff_id.expected_digest,
                                      edit=release.design_id.edit_number, payload=release._build_payload(0),
                                      selected_auxiliary=release.design_id.auxiliary_choices or {})))

    def _check_blockers(self, signature):
        return [f'{check.name} · {"待核对" if check.verdict == "pending" else "未通过" if check.verdict == "failed" else "设计已变化，需复核"}'
                for check in self.sudo().check_ids if check.verdict != 'passed' or check.checked_digest != signature]

    @api.depends('state', 'check_ids.verdict', 'check_ids.checked_digest', 'design_id.edit_number', 'design_id.coating_revision', 'job_id')
    def _compute_release_progress(self):
        for release in self:
            record = release.sudo()
            blockers = []
            if record.state == 'draft':
                blockers = record._check_blockers(record._design_signature())
            elif record.state == 'review' and record.submission_digest != record._design_signature():
                blockers = ['设计已变化，请退回后重新校核。']
            progress = record.job_id._info() if record.job_id and record.state == 'review' else {}
            release.blockers = '\n'.join(blockers)
            release.job_state = progress.get('state', False)
            release.job_note = progress.get('error') or progress.get('stage')

    def _check_approved_scope(self):
        handoff = self.handoff_id
        packet = handoff.packet
        design = self.design_id
        settings = design.settings
        if settings['kind'] != packet['kind'] or any(settings[axis] != value for axis, value in packet['dimensions'].items()):
            raise UserError('工程柜型或宽深高与客户已确认规格不一致。')
        before = packet['recipe'].get('settings', {})
        def selected(saved):
            return Counter((row['code'], row['specification'], row['unit'], row['quantity']) for row in saved.get('accessory_picks', []))
        if (selected(settings) != selected(before)
                or (design.auxiliary_choices or {}) != (packet['recipe'].get('auxiliary_choices') or {})):
            raise UserError('选配和辅材与客户确认的订单配置不一致，请先核对商务变更。')
        ordered = Counter()
        for row in settings.get('accessory_picks', []):
            ordered[row['code']] += row['quantity']
        installed = Counter(item['code'] for item in settings.get('instances', []))
        if (installed['JN-ATT-010'] != ordered['JN-ATT-010']
                or any(code not in ordered or count != ordered[code] for code, count in installed.items())):
            raise UserError('已三维安装的附件与订单每台用量不一致，请核对逐件装配。')

    def action_submit_release(self):
        record = self._lock_release()
        if record.state != 'draft':
            raise UserError('请在工程草稿中提交技术校核。')
        self._source()
        design = self.design_id
        design._lock_design_revision(design.edit_number)
        signature = record._design_signature()
        if blockers := record._check_blockers(signature):
            raise UserError('\n'.join(blockers))
        record._check_approved_scope()
        job = self.env['nodo.draw.job'].sudo().create(dict(
            design_id=design.id, company_id=record.company_id.id, edit_number=design.edit_number, operation='build',
            version=record.revision, payload=record._build_payload(record.revision), order_release_id=record.id,
        ))
        self._change(state='review', job_id=job.id, design_edit=design.edit_number, submission_digest=signature,
                     submitted_by=self.env.uid, submitted_at=fields.Datetime.now())
        self.env.ref('nodo_draw.cron_dispatch').sudo()._trigger()
        return True

    def _review(self):
        require_role(self.env, REVIEWER)
        record = self._lock_release()
        if record.state != 'review':
            raise UserError('工程版尚未完成提交，无法复核放行。')
        if record.submitted_by.id == self.env.uid:
            raise AccessError('请由另一位具有放行权限的技术负责人复核。')
        return record

    def _trace_identity(self, reviewer, released_at):
        handoff = self.handoff_id
        return dict(order=self.order_reference, order_line=handoff.name, quote=self.quote_reference,
                    drawing=self.drawing_number, drawing_revision=self.drawing_revision, source_sha256=handoff.expected_digest,
                    contract=handoff.agreement_reference, engineering_revision=self.name, design_edit=self.design_edit,
                    cad_job=self.job_id.id, submitted_by=self.submitted_by.name, approved_by=reviewer,
                    released_at=fields.Datetime.to_string(released_at))

    def action_approve_release(self):
        record = self._review()
        handoff = self._source()
        design = self.design_id
        design._lock_design_revision(record.design_edit)
        signature = record._design_signature()
        if record.submission_digest != signature or record._check_blockers(signature):
            raise UserError('当前设计或技术校核已变化，请退回并重新提交。')
        record._check_approved_scope()
        job = record.job_id
        if job.order_release_id != record or job.payload != record._build_payload(record.revision):
            raise UserError('候选图包与本工程版不一致。')
        reviewed_at = fields.Datetime.now()
        identity = record._trace_identity(self.env.user.name, reviewed_at)
        checks = [check._evidence_snapshot() for check in record.check_ids]
        proofs = {check.code: check.evidence_pdf.content for check in record.check_ids if check.evidence_pdf}
        body, manifest = make_release_archive(job, handoff.packet, identity, checks, handoff.file_id.pdf.content, proofs)
        prior = self.sudo().search([('handoff_id', '=', handoff.id), ('state', '=', 'released'), ('id', '!=', self.id)])
        prior._change(state='superseded')
        self._change(state='released', released_by=self.env.uid, released_at=reviewed_at, manifest=manifest,
                     archive=BinaryBytes(body, filename=record._archive_name()), archive_digest=digest(body))
        return True

    def action_return_release(self):
        record = self._lock_release()
        require_role(self.env, ENGINEERING)
        if record.state != 'review' or (record.submitted_by.id != self.env.uid and not has_role(self.env, REVIEWER)):
            raise UserError('请由提交人或技术负责人退回待复核工程版。')
        with workflow_change():
            record.check_ids.write(dict(verdict='pending', checked_digest=False, checked_by=False, checked_at=False))
        self._change(state='draft', job_id=False, submission_digest=False,
                     return_note=f'{self.env.user.name}退回技术校核。')
        return True

    def action_next_release(self):
        self.ensure_one()
        self.check_access('read')
        require_role(self.env, ENGINEERING)
        if self.state not in LOCKED_STATES:
            raise UserError('请从已放行的工程版本发起改版。')
        return self.handoff_id._open_engineering_release(next_revision=True)

    def _archive_name(self):
        return f'{self.handoff_id.name.replace(" · ", "-")}-{self.name}-正式工程图包.zip'

    def _open_release(self):
        self.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': '技术校核与放行', 'res_model': self._name, 'res_id': self.id,
                'views': [(self.env.ref('nodo_contract_draw.view_order_release_form').id, 'form')], 'target': 'current'}

    def _release_url(self, kind, key, target):
        self.ensure_one()
        self.check_access('read')
        return {'type': 'ir.actions.act_url', 'url': f'/nodo/draw/order-release/{self.id}/{kind}/{key}', 'target': target}

    def action_preview_candidate(self):
        return self._release_url('candidate', 'assembly', 'new')

    def action_refresh_release(self):
        self.ensure_one()
        self.check_access('read')
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_candidate_bom(self):
        return self._release_url('candidate', 'bom', 'download')

    def action_download_release(self):
        return self._release_url('formal', 'bundle', 'download')

    def action_download_release_bom(self):
        return self._release_url('formal', 'bom', 'download')

    def action_download_release_drawing(self):
        self.ensure_one()
        self.check_access('read')
        sheet = next((row for row in (self.manifest or {}).get('drawings', []) if row['category'] == 'assembly'), None)
        if not sheet:
            raise UserError('正式工程图包暂无总装图。')
        return self._release_url('formal', sheet['key'], 'download')


class OrderDrawingCheck(models.Model):
    _name = 'nodo.draw.order.release.check'
    _description = '工程放行必检项目'
    _check_company_auto = True
    _order = 'id'

    release_id = fields.Many2one('nodo.draw.order.release', required=True, check_company=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='release_id.company_id', store=True, index=True)
    code = fields.Char(required=True, readonly=True)
    name = fields.Char(string='核对项', required=True, readonly=True)
    criterion = fields.Char(string='核对要求', required=True, readonly=True)
    verdict = fields.Selection([('pending', '待核对'), ('passed', '已通过'), ('failed', '未通过')],
                               string='结果', default='pending', required=True)
    evidence = fields.Text(string='核对依据与结果')
    evidence_pdf = fields.Binary(string='安装图或量测依据', attachment=False)
    filename = fields.Char(string='依据文件名')
    checked_by = fields.Many2one('res.users', string='核对人', readonly=True)
    checked_at = fields.Datetime(string='核对时间', readonly=True)
    checked_digest = fields.Char(groups=ADMIN)

    _unique_check = models.Constraint('UNIQUE(release_id, code)', '这个工程版本已有该校核项。')

    def write(self, values):
        if internal_change():
            return super().write(values)
        self.check_access('write')
        require_role(self.env, ENGINEERING)
        if values.keys() - {'verdict', 'evidence', 'evidence_pdf', 'filename'}:
            raise AccessError('校核身份及设计签名由工程放行流程维护。')
        for check in self.sorted('id'):
            release = check.release_id._lock_release()
            if release.state != 'draft':
                raise UserError('请在工程草稿中核对项目。')
            design = check.release_id.design_id
            design._lock_design_revision(design.edit_number)
            proposed = dict(values)
            if 'evidence_pdf' in proposed:
                upload = proposed['evidence_pdf']
                name = upload.get('filename') if isinstance(upload, dict) else getattr(upload, 'filename', '')
                fallback = proposed.get('filename', check.filename)
                proposed['filename'] = PurePath((name or fallback or '').replace('\\', '/')).name if upload else False
            verdict = proposed.get('verdict', check.verdict)
            if verdict == 'passed':
                if not (proposed.get('evidence', check.evidence) or '').strip():
                    raise ValidationError(f'{check.name}须填写核对依据和实测结果。')
                if check.code in FILE_CHECKS and not proposed.get('evidence_pdf', check.evidence_pdf):
                    raise ValidationError(f'{check.name}须附对应安装图或量测依据。')
            super(OrderDrawingCheck, check).write(proposed)
            if check.evidence_pdf and {'evidence_pdf', 'filename'} & proposed.keys():
                if PurePath(check.filename or '').suffix.lower() != '.pdf':
                    raise ValidationError('请上传 PDF 格式的安装图或量测依据。')
                inspect_file(check.filename, check.evidence_pdf.content)
            signature = release._design_signature() if verdict == 'passed' else False
            with workflow_change():
                check.sudo().write(dict(checked_digest=signature, checked_by=self.env.uid if verdict != 'pending' else False,
                                        checked_at=fields.Datetime.now() if verdict != 'pending' else False))
        return True

    def _evidence_snapshot(self):
        self.ensure_one()
        return dict(code=self.code, name=self.name, verdict=self.verdict, evidence=self.evidence, filename=self.filename,
                    proof_sha256=digest(self.evidence_pdf.content) if self.evidence_pdf else False,
                    checked_by=self.checked_by.name, checked_at=fields.Datetime.to_string(self.checked_at))


class Handoff(models.Model):
    _inherit = 'nodo.contract.handoff'

    def _open_engineering_release(self, next_revision=False):
        handoff = self._check_workflow((ENGINEERING,))
        if handoff.state != 'accepted' or not handoff.design_id:
            raise UserError('请先完成订单技术交接。')
        releases = self.env['nodo.draw.order.release'].sudo()
        latest = releases.search([('handoff_id', '=', self.id)], order='revision desc', limit=1)
        if not latest or (next_revision and latest.state in LOCKED_STATES):
            number = (latest.revision or 0) + 1
            ordered = {item['code'] for item in handoff.packet['items'] if item['quantity']}
            latest = releases.create(dict(handoff_id=handoff.id, design_id=handoff.design_id.id, revision=number, name=f'V{number:02}',
                                          check_ids=[Command.create(dict(code=code, name=name, criterion=criterion))
                                                     for code, name, criterion in CHECKS
                                                     if code not in ORDER_CHECKS or ORDER_CHECKS[code] in ordered]))
        return latest.with_env(self.env)._open_release()

    def action_open_engineering_release(self):
        return self._open_engineering_release()

    def action_open_release_history(self):
        self.ensure_one()
        self.check_access('read')
        action = self.env['ir.actions.actions']._for_xml_id('nodo_contract_draw.action_engineering_release_history')
        return dict(action, domain=[('handoff_id', '=', self.id)])


class DrawJob(models.Model):
    _inherit = 'nodo.draw.job'

    order_release_id = fields.Many2one('nodo.draw.order.release', readonly=True, check_company=True, ondelete='restrict', index=True)


class DrawDesign(models.Model):
    _inherit = 'nodo.draw.design'

    def workspace(self):
        response = super().workspace()
        if self.order_handoff_id:
            # Candidate and released outputs are exposed through their controlled version record.
            response['jobs'] = [job for job in response['jobs'] if job['operation'] != 'build']
        return response
