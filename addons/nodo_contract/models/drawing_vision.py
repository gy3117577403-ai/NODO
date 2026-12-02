import logging
from copy import deepcopy
from datetime import timedelta
from time import monotonic, time
from uuid import uuid4

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from ..services.ae_selection import AE_VISION_FIELDS, REVIEWABLE_FIELDS
from ..services.drawing_page_vision import (
    CRITICAL_FIELDS, DOCUMENT_FIELDS, FINISH_FIELDS, FIRST_READ_SECONDS, MIN_REFINE_SECONDS, WAIT_SECONDS,
    include_requirement_evidence, read_drawing_page, reading_text_key, render_drawing_page,
    reread_drawing_details, reread_drawing_page, unread_fields,
)
from ..services.drawing_page_text import TEXT_FIELDS, same_reading
from ..services.drawing_reader import rotate_rect
from ..services.drawing_vision import FIELD_LABELS, confirmed_millimetres, normalize_crop, read_region, valid_region, vision_config


_logger = logging.getLogger(__name__)
ACTIVE = ('queued', 'processing')


class DrawingVision(models.Model):
    _inherit = 'nodo.contract.drawing'

    vision_state = fields.Selection([
        ('queued', '识图排队中'), ('processing', '正在识图'), ('ready', '候选待复核'), ('failed', '识图未完成'),
    ], readonly=True, index=True, copy=False)
    vision_job = fields.Json(readonly=True, copy=False, groups='base.group_system')
    vision_history = fields.Json(readonly=True, copy=False)
    vision_started_at = fields.Datetime(readonly=True, copy=False)

    def _vision_config(self):
        path = self.env['ir.config_parameter'].sudo().get_str(f'nodo_contract.vision.config.{self.company_id.id}')
        return vision_config(path)

    def _vision_source(self):
        return {'sha256': self.sha256, 'candidate_id': self.active_recognition_id.id or 0,
                'recognition_token': self.recognition_token or ''}

    @api.readonly
    def get_drawing_vision(self):
        self.ensure_one()
        self.check_access('read')
        source = self._vision_source()
        job = self.sudo().vision_job or {}
        active = job.get('source') == source
        problem = ''
        try:
            self._vision_config()
        except UserError as error:
            problem = str(error)
        runs = deepcopy([run for run in (self.vision_history or []) if run['source'] == source][-8:])
        for run in runs:
            for item in run['items']:
                if self._matching_technical_note(run, item):
                    item['saved_note'] = True
        state = self.vision_state if active else False
        error = job.get('error', '') if active else ''
        notice = job.get('notice', '') if active else ''
        if state in ACTIVE and job.get('deadline_at', time() + 1) <= time():
            if any(run['id'] == job['id'] for run in runs):
                state, notice = 'ready', '识图已到等待上限，保留已返回的候选。'
            else:
                state, error = 'failed', '识图已到等待上限，可重新点击识图。'
        return {
            'source': source, 'configured': not problem, 'configuration_message': problem,
            'page_enabled': self.file_kind == 'pdf',
            'state': state, 'stage': job.get('stage', '') if active else '',
            'error': error, 'notice': notice, 'runs': runs,
        }

    def queue_drawing_vision_page(self, source, page, rotation, ae_selection=False):
        self.ensure_one()
        self._check_editable()
        self.invalidate_recordset()
        if (self.file_kind != 'pdf' or type(page) is not int or not 1 <= page <= self.page_count
                or type(rotation) is not int or rotation not in (0, 90, 180, 270)
                or self.page_count > 1 and self.file_data_page != page):
            raise ValidationError('请打开当前选型对应的 PDF 页后识图。')
        if source != self._vision_source():
            raise ValidationError('原图或选型项目已变化，请重新打开后识图。')
        job = self.sudo().vision_job or {}
        if self.vision_state in ACTIVE and job.get('deadline_at', time() + 1) > time():
            if job.get('source') == source and job.get('page') == page:
                return self.get_drawing_vision()
            raise UserError('这份图纸已有识图任务，请等待完成。')
        self._vision_config()
        self._trusted_write({
            'vision_state': 'queued', 'vision_started_at': False,
            'vision_job': {
                'id': uuid4().hex, 'mode': 'page', 'provider': 'openai', 'source': source, 'page': page, 'rotation': rotation,
                'rect': [0, 0, 1, 1], 'requested_by': self.env.uid, 'deadline_at': time() + WAIT_SECONDS,
                'ae_selection': ae_selection is True,
            },
        })
        self.env.ref('nodo_contract.ir_cron_drawing_vision').sudo()._trigger()
        return self.get_drawing_vision()

    def queue_drawing_vision(self, source, page, rotation, rect, crop):
        self.ensure_one()
        self._check_editable()
        self.invalidate_recordset()
        if (self.file_kind != 'pdf' or type(page) is not int or not 1 <= page <= self.page_count
                or type(rotation) is not int or rotation not in (0, 90, 180, 270)
                or not valid_region(rect) or rect[2] * rect[3] >= 0.88):
            raise ValidationError('请在当前 PDF 页内框选要补读的局部。')
        if source != self._vision_source():
            raise ValidationError('原图或选型项目已变化，请重新框选。')
        if self.vision_state in ACTIVE:
            raise UserError('这份图纸已有待处理的补读，请等候结果。')
        self._vision_config()
        self._trusted_write({
            'vision_state': 'queued', 'vision_started_at': False,
            'vision_job': {
                'id': uuid4().hex, 'source': self._vision_source(), 'page': page, 'rotation': rotation,
                'rect': rect, 'crop': normalize_crop(crop), 'requested_by': self.env.uid,
            },
        })
        self.env.ref('nodo_contract.ir_cron_drawing_vision').sudo()._trigger()
        return self.get_drawing_vision()

    @api.model
    def _cron_process_drawing_vision(self):
        pending = [('vision_state', '=', 'queued')]
        stale = self.sudo().search([('vision_state', '=', 'processing'),
                                   ('vision_started_at', '<', fields.Datetime.now() - timedelta(minutes=4))])
        for drawing in stale.try_lock_for_update():
            drawing.invalidate_recordset()
            if drawing.vision_state == 'processing':
                drawing._finish_drawing_vision(drawing.vision_job, error='补读已中断，请重新提交选区。')
        drawing = self.sudo().search(pending, limit=1)
        if not drawing:
            return
        cron = self.env['ir.cron']
        job = drawing.vision_job
        try:
            with self.env.cr.savepoint():
                drawing.with_user(job['requested_by']).with_context(
                    allowed_company_ids=[drawing.company_id.id],
                )._check_editable()
                drawing.invalidate_recordset()
                if drawing.vision_state != 'queued' or drawing.vision_job['id'] != job['id']:
                    return
                if job['source'] != drawing._vision_source():
                    raise UserError('原图或选型项目已变化，请重新打开后识图。')
                if job.get('deadline_at', time() + 1) <= time():
                    raise UserError('识图已到等待上限，请重新点击识图。')
                config = drawing._vision_config()
                drawing._trusted_write({'vision_state': 'processing', 'vision_started_at': fields.Datetime.now()})
        except (AccessError, UserError) as error:
            drawing._finish_drawing_vision(job, error=str(error))
            return
        cron._commit_progress(remaining=1)
        result, error = None, ''
        try:
            if job.get('mode') == 'page':
                drawing._process_page_vision(config, job, cron)
            else:
                result = read_region(config, job['crop'], job['rect'])
        except UserError as exc:
            error = str(exc)
        except Exception as exc:
            _logger.warning('NODO drawing vision failed on %s: %s', drawing.id, type(exc).__name__)
            error = '识图异常结束，请重新点击识图。'
        if job.get('mode') != 'page' or error:
            existing = next((run for run in drawing.vision_history or [] if run['id'] == job['id']), None)
            if existing and existing['items']:
                drawing._publish_vision(job, notice=error)
            else:
                drawing._publish_vision(job, result, error)
        cron._commit_progress(1, remaining=self.sudo().search_count(pending))

    def _process_page_vision(self, config, job, cron):
        deadline = monotonic() + job['deadline_at'] - time()
        image = render_drawing_page(self.file_data.content, job['page'], job['rotation'], deadline)
        first_deadline = min(deadline, monotonic() + FIRST_READ_SECONDS)
        ae_selection = job.get('ae_selection')
        displayed_details = FINISH_FIELDS if ae_selection else DOCUMENT_FIELDS
        first_ready_ms = None

        def publish_dimensions(partial):
            nonlocal first_ready_ms
            if ae_selection:
                partial['items'] = [item for item in partial['items'] if item['field'] in AE_VISION_FIELDS]
            if not partial['items']:
                return
            first_ready_ms = round((WAIT_SECONDS - (deadline - monotonic())) * 1000)
            if self._publish_vision(job, {**partial, 'first_ready_ms': first_ready_ms}, stage='overview'):
                cron._commit_progress(remaining=1)

        result, regions, areas = read_drawing_page(config, image, first_deadline, publish_dimensions,
                                                   document_fields=displayed_details if ae_selection else None)
        if ae_selection:
            result['items'] = [item for item in result['items'] if item['field'] in AE_VISION_FIELDS]
        if any(item['field'] in CRITICAL_FIELDS for item in result['items']):
            result['first_ready_ms'] = first_ready_ms or round((WAIT_SECONDS - (deadline - monotonic())) * 1000)
        result['details_ready_ms'] = round((WAIT_SECONDS - (deadline - monotonic())) * 1000)
        reread_notice = ''
        if areas and deadline - monotonic() >= MIN_REFINE_SECONDS:
            if not self._publish_vision(job, result, stage='reread'):
                return
            if cron._commit_progress(remaining=1):
                try:
                    items, request_id = reread_drawing_page(config, image, regions, areas, deadline)
                except UserError:
                    reread_notice = '局部尺寸复读未完成，保留整页候选。'
                else:
                    for index, item in enumerate(items, len(result['items']) + 1):
                        item['id'] = str(index)
                    found = {item['field'] for item in items}
                    result.update(items=[*items, *result['items']], reread_request_id=request_id,
                                  missing_fields=[field for field in result['missing_fields'] if field not in found])
        wanted = unread_fields(result, displayed_details)
        if not ae_selection and result.get('partial_overview'):
            wanted = [field for field in (*DOCUMENT_FIELDS, *FINISH_FIELDS) if field not in result['missing_fields']]
        if wanted and deadline - monotonic() >= MIN_REFINE_SECONDS:
            if not self._publish_vision(job, result, stage='details'):
                return
            if cron._commit_progress(remaining=1):
                try:
                    details = reread_drawing_details(config, image, wanted, deadline)
                except UserError:
                    pass
                else:
                    originals = result['items']
                    seen = {reading_text_key(item) for item in originals}
                    items = []
                    for item in details['items']:
                        key = reading_text_key(item)
                        if key not in seen:
                            seen.add(key)
                            items.append(item)
                    for index, item in enumerate(items, len(originals) + 1):
                        item['id'] = str(index)
                    combined = [*originals, *items]
                    read = {item['field'] for item in combined if item['status'] == 'explicit'}
                    missing = dict.fromkeys([*result['missing_fields'], *details['missing_fields']])
                    result.update(items=combined, detail_request_id=details['request_id'],
                                  missing_fields=[field for field in missing if field not in read])
        if not ae_selection:
            include_requirement_evidence(result)
        unread = unread_fields(result, displayed_details)
        result['unread_detail_fields'] = unread
        if ae_selection:
            unread = [field for field in unread if field not in ('material', 'coating')]
        notice = ''
        if unread:
            notice = '、'.join(FIELD_LABELS[field] for field in unread) + '未读清，可右键框取或核对原图。'
        elif result.get('partial_overview'):
            notice = ('已保留可核对的识图结果，其他未识别项请对照原图。' if 'detail_request_id' in result
                      else '已保留收到的候选，可对照原图核对是否齐全。')
        if ae_selection:
            explicit = {item['field'] for item in result['items'] if item['status'] == 'explicit'
                        and item.get('decision') != 'keep' and (item['candidate'] is not None or confirmed_millimetres(item))}
            missing_sizes = [label for label, found in (
                ('宽度', self.width_mm or 'width_mm' in explicit), ('深度', self.depth_mm or 'depth_mm' in explicit),
                ('柜体高', self.height_mm or explicit.intersection(('overall_height_mm', 'cabinet_height_mm', 'height_mm'))),
            ) if not found]
            if missing_sizes:
                notice = '、'.join(missing_sizes) + '未读清，可右键框取原图。'
            reviewed = (self.ae_selection_data or {}).get('reviewed', [])
            choice_review = [FIELD_LABELS[field] for field, target in (('material', 'material'), ('coating', 'coating_type'))
                             if field not in explicit and target not in reviewed]
            if choice_review:
                notice += '、'.join(choice_review) + '待核对，请对照原图选择。'
        if not result['items']:
            self._publish_vision(job, error='OpenAI 未读到可定位的信息，可在字段上右键框取原图。')
            return
        self._publish_vision(job, result, notice=notice + reread_notice)

    def _publish_vision(self, job, result=None, error='', *, stage='', notice=''):
        self.env.invalidate_all()
        if not self.exists():
            return False
        self.order_id._nodo_lock()
        self.invalidate_recordset()
        if self.vision_state != 'processing' or self.vision_job['id'] != job['id']:
            return False
        if job['source'] != self._vision_source():
            self._finish_drawing_vision(job, error='原图或选型项目已变化，请重新打开后识图。')
            return False
        self._finish_drawing_vision(job, result, error, stage=stage, notice=notice)
        return True

    def _finish_drawing_vision(self, job, result=None, error='', *, stage='', notice=''):
        job = {key: value for key, value in job.items() if key != 'crop'}
        state = 'processing' if stage else 'failed' if error else 'ready'
        values = {'vision_job': {**job, 'error': error, 'stage': stage, 'notice': notice}, 'vision_state': state}
        if result is not None:
            history = self.vision_history or []
            previous = next((run for run in history if run['id'] == job['id']), {})
            decisions = {item['id']: item for item in previous.get('items', []) if item.get('decision')}
            run = {
                **job, **result, 'created_at': fields.Datetime.to_string(fields.Datetime.now()),
                'items': [decisions.get(item['id'], item) for item in result['items']],
            }
            values['vision_history'] = [*(run for run in history if run['id'] != job['id']), run]
        self._trusted_write(values)

    def review_drawing_vision(self, run_id, item_id, decision, expected=None, ae_selection=False):
        self.ensure_one()
        self._check_editable()
        self.invalidate_recordset()
        if decision not in ('apply', 'apply_mm', 'keep', 'note'):
            raise ValidationError('请选择有效的复核操作。')
        history = deepcopy(self.vision_history or [])
        run = next((entry for entry in history if entry['id'] == run_id and entry['source'] == self._vision_source()), None)
        item = next((entry for entry in run['items'] if entry['id'] == item_id), None) if run else None
        if not item:
            raise ValidationError('这条补读证据不属于当前选型。')
        if item.get('decision'):
            raise UserError('此项已复核，请刷新查看记录。')
        scoped = ae_selection is True or run.get('ae_selection')
        if decision in ('apply', 'apply_mm'):
            target = item['target']
            if scoped and (item['field'] not in AE_VISION_FIELDS or target not in REVIEWABLE_FIELDS):
                raise ValidationError('请使用 AE 选型栏选择配置，底座可从附件添加。')
            if item.get('reader') and item['field'] in TEXT_FIELDS:
                raise ValidationError('请在规格表核对图纸值，再绑定该项的原图位置。')
            candidate = confirmed_millimetres(item) if decision == 'apply_mm' else item['candidate']
            if not target or candidate is None:
                raise ValidationError('此补读项需要按原图人工核对，可保存为备注。')
            if (self[target] or None) != expected:
                raise UserError('选型值已变化，请核对当前值后再采用。')
            vals = {target: candidate}
            if scoped and target in REVIEWABLE_FIELDS:
                if item['field'] in ('overall_height_mm', 'height_mm') and (
                        self.base_height_mm or self._ae_has_plinth(self._values()) or '含底座' in item['text']
                        or any(row['field'] == 'base_height_mm' for row in run['items'])):
                    raise ValidationError('图纸有独立底座，请对照原图填写柜体高。')
                selected = self.ae_selection_data or {}
                vals['ae_selection_data'] = {**selected, 'reviewed': list({*selected.get('reviewed', []), target})}
            self.write(vals)
            if decision == 'apply_mm':
                item.update(reviewed_unit='mm', reviewed_value=candidate)
                decision = 'apply'
        elif decision == 'note':
            if scoped:
                raise ValidationError('请在图纸与选型中框取技术要求。')
            if item['status'] != 'explicit':
                raise ValidationError('此项原文待核，请对照原图后手工填写。')
            if item.get('reader') and item['field'] == 'requirement':
                if not self._matching_technical_note(run, item):
                    note = self._sign_vision_evidence(run, item, item['rect'])
                    self.write({'technical_notes': [*(self.technical_notes or []), note]})
            else:
                note = f"第 {run['page']} 页 · {item['label']}：{item['text']}"
                notes = (self.selection_notes or '').splitlines()
                if note not in notes:
                    self.write({'selection_notes': '\n'.join([*notes, note])})
        item.update(decision=decision, reviewed_by=self.env.uid,
                    reviewed_at=fields.Datetime.to_string(fields.Datetime.now()))
        self._trusted_write({'vision_history': history})
        return self.get_drawing_vision()

    def _matching_technical_note(self, run, item):
        if item['field'] != 'requirement':
            return False
        for note in self.technical_notes or []:
            if note['page'] == run['page'] and same_reading(item, {
                'field': 'requirement', 'status': item['status'], 'text': note['raw'] or note['text'],
                'rect': rotate_rect(note['rect'], run['rotation']),
            }):
                return note
        return False

    def _sign_vision_evidence(self, run, item, rect):
        self._check_note_region(run['page'], rect, run['rotation'])
        evidence = {'id': uuid4().hex, 'page': run['page'], 'rotation': run['rotation'],
                    'rect': list(rotate_rect(rect, (-run['rotation']) % 360)),
                    'source': item['reader'], 'raw': item['text'], 'text': item['text']}
        evidence['proof'] = self._technical_note_signature(evidence)
        return evidence

    @api.readonly
    def get_drawing_vision_evidence(self, run_id, item_id):
        self.ensure_one()
        self._check_editable()
        run = next((run for run in self.vision_history or [] if run['id'] == run_id
                    and run['source'] == self._vision_source()), None)
        item = next((item for item in run['items'] if item['id'] == item_id), None) if run else None
        if not item or item.get('reader') not in ('pdf', 'paddle'):
            raise ValidationError('此原图证据已失效，请重新打开图纸。')
        result = {'note': self._sign_vision_evidence(run, item, item['rect'])}
        if item['field'] == 'accessory':
            catalog = self.order_id._nodo_accessory_catalog()
            return {**result, 'accessory': item['accessory'], 'parts': {
                part: self._sign_vision_evidence(run, item, rect) for part, rect in item['parts'].items()
            }, 'catalog': [{'name': name, 'codes': row['part_numbers']} for name, row in catalog.items()]}
        field = item['target']
        if field not in ('material', 'thickness_mm', 'display_color', 'coating_type'):
            raise ValidationError('请选择可核对的材质、料厚、色号或表面处理。')
        value = item['value']
        return {**result, 'fields': {field: {'value': value, 'part': item.get('part', '')}}}
