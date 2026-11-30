from collections import Counter

from odoo import api, fields, models
from odoo.exceptions import UserError

from .coating import coating_report, fingerprint, validate_plan


def main_face_key(face):
    # CAD names identify the design plane, and side distinguishes its two surfaces.
    return f"{face['side']}:{face['name']}"


def part_recipe(part, assignments):
    main = {face['id']: main_face_key(face) for face in part['faces'] if face['side'] != 'other'}
    counts = Counter(main.values())
    roles = None
    if all(face_id in main and counts[main[face_id]] == 1 for face_id in assignments):
        roles = {main[face_id]: color for face_id, color in assignments.items()}
    return dict(name=part['name'], code=part['code'], signature=part['signature'], selected=assignments, roles=roles)


def match_part(part, recipe):
    if not recipe:
        return None, '模板未包含此板件'
    # The AE double-door occurrence ID names the part role. Its drawing number includes dimensions.
    if recipe.get('name') not in (None, part['name']):
        return None, '板件类型已变化'
    selected = recipe['selected']
    if not selected:
        return {}, ''
    if part['signature'] == recipe['signature'] and selected.keys() <= {face['id'] for face in part['faces']}:
        return selected, ''
    roles = recipe['roles']
    if roles is None:
        return None, '其他面或分片面有变化，请逐面核对'
    current = [face for face in part['faces'] if face['side'] != 'other' and main_face_key(face) in roles]
    if len(current) != len(roles) or len({main_face_key(face) for face in current}) != len(roles):
        return None, '主面无法唯一对应，请逐面核对'
    return {face['id']: roles[main_face_key(face)] for face in current}, ''


class CoatingTemplate(models.Model):
    _name = 'nodo.draw.coating.template'
    _description = 'AE 双门柜喷涂模板'
    _order = 'id desc'

    company_id = fields.Many2one('res.company', required=True, index=True)
    name = fields.Char(required=True)
    note = fields.Char(string='喷涂依据')
    payload = fields.Json(required=True)
    _unique_name = models.Constraint('UNIQUE(company_id, name)', '公司内已有同名喷涂模板。')

    def _header(self):
        return dict(id=self.id, name=self.name, note=self.note or '', **self.payload['origin'])

    def write(self, vals):
        raise UserError('喷涂模板须保留原记录。调整后可另存为新模板。')

    @api.ondelete(at_uninstall=False)
    def _unlink_except_uninstall(self):
        raise UserError('已保存的喷涂模板须保留。')


class CoatingTemplateDesign(models.Model):
    _inherit = 'nodo.draw.design'

    def _coating_template_domain(self):
        return [('company_id', '=', self.company_id.id)]

    def _coating_templates(self):
        if self.settings['kind'] != 'double':
            return None
        templates = self.env['nodo.draw.coating.template'].search(self._coating_template_domain())
        return [item._header() for item in templates]

    def _check_template_kind(self):
        if self.settings['kind'] != 'double':
            raise UserError('喷涂模板适用于 AE 双门柜。')

    def save_coating_template(self, expected, geometry_id, revision, name, note=''):
        self._lock_coating(expected, revision)
        self._check_template_kind()
        name = name.strip() if isinstance(name, str) else ''
        if not name or len(name) > 80 or not isinstance(note, str) or len(note.strip()) > 200:
            raise UserError('请填写模板名称，限 80 字。喷涂依据限 200 字。')
        geometry = self._coating_geometry(geometry_id)
        stored = self.coating_plan or {}
        if stored.get('geometry') != geometry['signature']:
            raise UserError('请先保存当前三维的喷涂方案。')
        plan = validate_plan(stored['plan'], geometry)
        if len(plan['parts']) != len(geometry['parts']) or any(
                not color for colors in plan['parts'].values() for color in colors.values()):
            raise UserError('请逐件确认喷涂范围，并为选中的面指定颜色。')
        payload = dict(origin=dict(source=self.source, source_version=self.source_version, edit=self.edit_number),
                       default_rate=plan['default_rate'], parts={
                           part['id']: part_recipe(part, plan['parts'][part['id']]) for part in geometry['parts']})
        return self.env['nodo.draw.coating.template'].sudo().create(dict(
            company_id=self.company_id.id, name=name, note=note.strip(), payload=payload))._header()

    def _preview_coating_template(self, geometry, template_id):
        self._check_template_kind()
        if type(template_id) is not int or template_id < 1:
            raise UserError('请选择有效的喷涂模板。')
        template = self.env['nodo.draw.coating.template'].search([
            *self._coating_template_domain(), ('id', '=', template_id)], limit=1)
        if not template:
            raise UserError('找不到此公司的喷涂模板。')
        recipe = template.payload
        plan = dict(default_rate=recipe['default_rate'], parts={})
        issues = {}
        for part in geometry['parts']:
            part_id = part['id']
            assignments, issue = match_part(part, recipe['parts'].get(part_id))
            if issue:
                issues[part_id] = issue
            else:
                plan['parts'][part_id] = assignments
        return dict(template=template._header(), plan=plan, issues=issues,
                    omitted=len(recipe['parts'].keys() - {part['id'] for part in geometry['parts']}),
                    token=fingerprint([template.id, geometry['signature'], plan]))

    def preview_coating_template(self, geometry_id, template_id):
        geometry = self._coating_geometry(geometry_id)
        result = self._preview_coating_template(geometry, template_id)
        rates = self.env['nodo.cost.coating.price']._coating_rates(self.company_id)
        return {**result, 'report': coating_report(geometry, result['plan'], rates)}

    def _checked_coating_template(self, geometry, template_id, token):
        preview = self._preview_coating_template(geometry, template_id)
        if preview['token'] != token:
            raise UserError('喷涂模板或三维已变化，请重新预览后再应用。')
        if not preview['plan']['parts']:
            raise UserError('模板未匹配到当前板件，请重新选择。')
        return preview

    def apply_coating_template(self, expected, geometry_id, revision, template_id, token):
        self._lock_coating(expected, revision)
        job = self._coating_geometry_job(geometry_id)
        geometry = self._read_coating_geometry(job)
        preview = self._checked_coating_template(geometry, template_id, token)
        current, _snapshot = self._coating_workbench(geometry)
        plan = {**preview['plan'], 'parts': {**preview['plan']['parts'], **current['plan']['parts']}}
        template = preview['template']
        if plan != preview['plan']:
            template = {**template, 'adjusted': True}
        return self._store_coating_plan(geometry, plan, template, {**current['review'], **preview['issues']},
                                        model_token=job.payload['model_token'])
