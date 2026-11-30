import hashlib
import json
import re
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

from odoo import api, fields, models
from odoo.exceptions import UserError

from odoo.addons.nodo_draw.models import specification
from odoo.addons.nodo_draw.models.workbench import read_json


RATE_KEY = re.compile(r'[A-Z0-9][A-Z0-9 ./_-]{0,39}\|(gloss|orange)\Z')


def money(value):
    return float(value.quantize(Decimal('.01'), rounding=ROUND_HALF_UP))


def face_area(faces):
    return sum(Decimal(str(face['area_mm2'])) for face in faces) / 1_000_000


def raw_row_amount(row):
    if not row or not row['rate']:
        return Decimal(0)
    return face_area(row['faces']) * Decimal(str(row['rate']['price']))


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def validate_plan(plan, geometry):
    if not isinstance(plan, dict) or set(plan) != {'default_rate', 'parts'}:
        raise UserError('喷涂选面格式无效。')
    parts = plan['parts']
    if not isinstance(parts, dict):
        raise UserError('喷涂零件清单无效。')
    allowed = {part['id']: {face['id'] for face in part['faces']} for part in geometry['parts']}
    if not parts.keys() <= allowed.keys():
        raise UserError('选中的喷涂零件已变化，请按当前模型重新选面。')

    def valid_color(key):
        return isinstance(key, str) and (not key or RATE_KEY.fullmatch(key))

    if not valid_color(plan['default_rate']):
        raise UserError('请选择有效的喷涂色号及纹理。')
    for part, faces in parts.items():
        if not isinstance(faces, dict) or not faces.keys() <= allowed[part]:
            raise UserError('喷涂面已变化，请按当前模型重新核对。')
        if any(not valid_color(color) for color in faces.values()):
            raise UserError('喷涂面的色号或纹理无效。')
    return plan


def coating_report(geometry, plan, rates):
    rows = []
    groups = defaultdict(lambda: [Decimal(0), Decimal(0)])
    area = subtotal = Decimal(0)
    pending = missing = reference = 0
    for part in geometry['parts']:
        assignments = plan['parts'].get(part['id'])
        identity = dict(part=part['id'], name=part['name'], code=part['code'])
        if not assignments:
            pending += assignments is None
            rows.append({**identity, 'key': part['id'], 'faces': [], 'area': 0, 'scope': '免喷' if assignments == {} else '待选面',
                         'rate_key': '', 'rate': None, 'amount': 0 if assignments == {} else None,
                         'issue': '待选面' if assignments is None else ''})
            continue
        by_color = defaultdict(list)
        for face in part['faces']:
            if face['id'] in assignments:
                by_color[assignments[face['id']]].append(face)
        for key, faces in by_color.items():
            measured = face_area(faces)
            rate = rates.get(key)
            amount = measured * Decimal(str(rate['price'])) if rate else None
            area += measured
            groups[key][0] += measured
            if amount is not None:
                subtotal += amount
                groups[key][1] += amount
                reference += rate['basis'] == 'reference'
            else:
                missing += 1
            outer, inner = ('正面', '背面') if part['id'] == 'mount' else ('外侧', '内侧')
            scopes = [('outer', outer), ('inner', inner), ('other', '其他面')]
            scope = '、'.join(label for side, label in scopes if any(face['side'] == side for face in faces))
            rows.append({**identity, 'key': f'{part["id"]}:{key}', 'faces': faces, 'area': float(measured),
                         'scope': scope, 'rate_key': key, 'rate': rate, 'amount': money(amount) if amount is not None else None,
                         'issue': '' if rate else '待补价' if key else '待选颜色'})
    colors = [dict(key=key, rate=rates.get(key), area=float(value[0]),
                   amount=money(value[1]) if key in rates else None) for key, value in sorted(groups.items())]
    rows.sort(key=lambda row: 0 if row['faces'] else 1 if row['issue'] else 2)
    displayed = money(subtotal)
    row_sum = sum(Decimal(str(row['amount'])) for row in rows if row['amount'] is not None)
    return dict(rows=rows, colors=colors, area=float(area), subtotal=displayed, pending=pending, missing=missing,
                reference=reference, rounding=money(Decimal(str(displayed)) - row_sum),
                total=None if pending or missing else displayed)


class CoatingDesign(models.Model):
    _inherit = 'nodo.draw.design'

    coating_plan = fields.Json(string='喷涂方案', copy=False, readonly=True)
    coating_revision = fields.Integer(string='喷涂方案版次', copy=False, readonly=True)
    coating_sequence = fields.Integer(string='喷涂核算版次', copy=False, readonly=True)

    def _coating_source(self, **domain):
        job = self.env['nodo.draw.job'].search([
            ('design_id', '=', self.id), ('edit_number', '=', self.edit_number),
            ('operation', 'in', ('build', 'preview')), *[(key, '=', value) for key, value in domain.items()],
        ], limit=1)
        if not job:
            raise UserError('请保存柜体并更新当前三维模型。')
        saved = specification.parameters(self.settings, self.library, 0)
        current = job.payload['parameters']
        # A cabinet-only preview has the same board properties without the accessory assembly.
        if not current.get('accessories'):
            saved['accessories'] = []
        if {key: value for key, value in current.items() if key != 'revision'} != {
                key: value for key, value in saved.items() if key != 'revision'}:
            raise UserError('请为已保存的柜体重新生成当前预览。')
        info = job._info()
        if info['state'] != 'done' or 'mesh' not in info.get('files', []) or info.get('issues'):
            raise UserError('请先完成三维预览并处理工程校核问题。')
        return job

    def request_coating_geometry(self, expected, model_id):
        self._lock_coating_design(expected)
        source = self._coating_source(id=model_id)
        return self._private_preview(dict(operation='coating_geometry', model_token=source.token,
                                          source=self.source, source_version=self.source_version, schema=2))

    def _coating_geometry(self, geometry_id):
        return self._read_coating_geometry(self._coating_geometry_job(geometry_id))

    def _coating_geometry_job(self, geometry_id):
        self._check_read()
        job = self.env['nodo.draw.job'].search([
            ('id', '=', geometry_id), ('design_id', '=', self.id), ('edit_number', '=', self.edit_number),
            ('operation', '=', 'coating_geometry'), ('preview_user_id', '=', self.env.uid),
        ], limit=1)
        if not job:
            raise UserError('请重新打开当前版本的喷涂选面。')
        self._coating_source(token=job.payload['model_token'])
        return job

    def _read_coating_geometry(self, job):
        folder = job._folder()
        status = read_json(folder / 'status.json')
        if (status.get('state') != 'done' or status.get('files', {}).get('coating') != 'coating.json'
                or not re.fullmatch(r'run-[a-f0-9]{32}', status.get('run', ''))):
            raise UserError('喷涂面积尚未就绪，请重新读取。')
        data = read_json(folder / status['run'] / 'coating.json')
        if not data.get('signature') or not data.get('parts'):
            raise UserError('未读到可对应当前三维的喷涂面。')
        return data

    def _coating_workbench(self, geometry):
        stored = self.coating_plan or {}
        matching = stored.get('geometry') == geometry['signature']
        saved = stored.get('plan', {'default_rate': '', 'parts': {}})
        signatures = stored.get('part_signatures', {})
        plan = saved if matching else {
            'default_rate': saved['default_rate'],
            'parts': {part['id']: saved['parts'][part['id']] for part in geometry['parts']
                      if part['id'] in saved['parts'] and part.get('signature')
                      and signatures.get(part['id']) == part['signature']},
        }
        rates = self.env['nodo.cost.coating.price']._coating_rates(self.company_id)
        report = coating_report(geometry, plan, rates)
        snapshot = dict(source=self.source, source_version=self.source_version, edit=self.edit_number,
                        geometry=geometry['signature'], plan=plan, **report)
        template = stored.get('template')
        if template:
            snapshot['template'] = template
        versions = self.env['nodo.draw.coating.version'].search([('design_id', '=', self.id)])
        snapshot_key = fingerprint(snapshot)
        return dict(plan=plan, rates=rates, geometry=geometry, stale=bool(stored) and not matching,
                    review=self._coating_review(geometry, stored, plan),
                    template=template, templates=self._coating_templates(),
                    revision=self.coating_revision, report=report, fingerprint=snapshot_key,
                    current_version=bool(matching and versions and versions[0].fingerprint == snapshot_key),
                    versions=[version._header() for version in versions]), snapshot

    def read_coating(self, geometry_id):
        data, _snapshot = self._coating_workbench(self._coating_geometry(geometry_id))
        return data

    def preview_coating_plan(self, geometry_id, plan):
        geometry = self._coating_geometry(geometry_id)
        rates = self.env['nodo.cost.coating.price']._coating_rates(self.company_id)
        return coating_report(geometry, validate_plan(plan, geometry), rates)

    def _coating_review(self, geometry, stored, plan):
        reasons = dict(stored.get('review', {}))
        if stored.get('geometry') != geometry['signature']:
            previous = stored.get('plan', {}).get('parts', {})
            reasons.update({part['id']: '模型有变化，请重新核对本件喷涂面。'
                            for part in geometry['parts'] if part['id'] in previous and part['id'] not in plan['parts']})
        return {part['id']: reasons[part['id']] for part in geometry['parts']
                if part['id'] in reasons and part['id'] not in plan['parts']}

    def _lock_coating_design(self, expected):
        self._lock_editor(expected)

    def _lock_coating(self, expected, revision):
        self._lock_coating_design(expected)
        self.invalidate_recordset(['coating_revision', 'coating_plan'])
        if type(revision) is not int or revision != self.coating_revision:
            raise UserError('另一窗口已保存喷涂方案，请重新载入后核对。')

    def _coating_plan_values(self, geometry, plan, model_token):
        return dict(geometry=geometry['signature'], plan=plan, model_token=model_token,
                    part_signatures={part['id']: part.get('signature') for part in geometry['parts']})

    def _store_coating_plan(self, geometry, plan, template=None, review=None, *, model_token):
        updated = self._coating_plan_values(geometry, plan, model_token)
        if template:
            updated['template'] = template
        unresolved = {part: reason for part, reason in (review or {}).items() if part not in plan['parts']}
        if unresolved:
            updated['review'] = unresolved
        if updated != self.coating_plan:
            self.sudo().write(dict(coating_plan=updated, coating_revision=self.coating_revision + 1))
        return self._coating_workbench(geometry)[0]

    def save_coating(self, expected, geometry_id, revision, plan, template_id=None, preview_token=None):
        self._lock_coating(expected, revision)
        job = self._coating_geometry_job(geometry_id)
        geometry = self._read_coating_geometry(job)
        stored = self.coating_plan or {}
        plan = validate_plan(plan, geometry)
        template = stored.get('template')
        review = self._coating_review(geometry, stored, plan)
        if template_id is not None:
            preview = self._checked_coating_template(geometry, template_id, preview_token)
            template = {**preview['template'], 'adjusted': plan['parts'] != preview['plan']['parts']}
            review.update(preview['issues'])
        elif template and (plan != stored['plan'] or geometry['signature'] != stored['geometry']):
            template = {**template, 'adjusted': True}
        return self._store_coating_plan(geometry, plan, template, review, model_token=job.payload['model_token'])

    def save_coating_version(self, expected, geometry_id, version_fingerprint):
        self._lock_coating_design(expected)
        self.invalidate_recordset(['coating_plan', 'coating_revision', 'coating_sequence'])
        data, snapshot = self._coating_workbench(self._coating_geometry(geometry_id))
        if data['stale'] or data['report']['total'] is None:
            raise UserError('请确认全部板件的喷涂范围和原料单价后再保存核算版本。')
        if data['fingerprint'] != version_fingerprint:
            raise UserError('喷涂面积或价格已变化，请刷新核对后再保存。')
        versions = self.env['nodo.draw.coating.version']
        latest = versions.search([('design_id', '=', self.id)], limit=1)
        if latest and latest.fingerprint == version_fingerprint:
            return latest._header()
        number = (latest.number or 0) + 1
        self.sudo().write({'coating_sequence': number})
        return versions.sudo().create(dict(design_id=self.id, company_id=self.company_id.id, number=number,
                                           fingerprint=version_fingerprint, payload=snapshot))._header()

    def read_coating_version(self, version_id):
        self._check_read()
        versions = self.env['nodo.draw.coating.version']
        selected = versions.search([('id', '=', version_id), ('design_id', '=', self.id)], limit=1)
        if not selected:
            raise UserError('未找到该柜的喷涂核算版本。')
        previous = versions.search([('design_id', '=', self.id), ('number', '<', selected.number)], limit=1)
        changes = {'delta': None, 'rows': []}
        if previous:
            old = {row['key']: row for row in previous.payload['rows']}
            new = {row['key']: row for row in selected.payload['rows']}
            for key in dict.fromkeys([*new, *old]):
                before, after = old.get(key), new.get(key)
                delta = money(raw_row_amount(after) - raw_row_amount(before))
                if delta:
                    row = after or before
                    changes['rows'].append(dict(key=key, name=row['name'], rate_key=row['rate_key'], delta=delta))
            changes['delta'] = money(Decimal(str(selected.payload['total'])) - Decimal(str(previous.payload['total'])))
        return {**selected._header(), 'snapshot': selected.payload, 'changes': changes}


class CoatingVersion(models.Model):
    _name = 'nodo.draw.coating.version'
    _description = '喷涂核算版本'
    _order = 'number desc'
    _rec_name = 'number'
    _check_company_auto = True

    design_id = fields.Many2one('nodo.draw.design', required=True, index=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one('res.company', required=True, index=True)
    number = fields.Integer(required=True)
    fingerprint = fields.Char(required=True)
    payload = fields.Json(required=True)
    _unique_number = models.Constraint('UNIQUE(design_id, number)', '该柜体的喷涂核算版次已存在。')

    def write(self, vals):
        raise UserError('已保存的喷涂核算版本只读。')

    @api.ondelete(at_uninstall=False)
    def _unlink_except_uninstall(self):
        raise UserError('已保存的喷涂核算版本须保留。')

    def _header(self):
        return dict(id=self.id, number=self.number, total=self.payload['total'],
                    saved_at=fields.Datetime.to_string(self.create_date))
