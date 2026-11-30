import json
from collections import Counter

from odoo.exceptions import UserError, ValidationError

from odoo.addons.nodo_supply_draw.models.release_bom import archived_asset, released_bom


PRODUCTION = 'nodo_base.group_role_production'
OPERATOR = 'nodo_base.group_role_operator'
QUALITY = 'nodo_base.group_role_quality'
SCOPES = [('cut', '板坯统一下料'), ('part', '指定板件加工'), ('remaining', '其余自制件'), ('assemble', '柜体总装')]


def prepared_materials(flow):
    """Capture physical material demand, without treating procurement credits as stock."""
    rows, issues = [], []
    for material in flow.material_ids.filtered('needed'):
        if material.included_in_id and material._item_issue() == '随套件供货':
            continue
        if (not material._required() or material.included_in_id or material._matching_issue()
                or material._disposition_issue()):
            issues.append(material.name)
            continue
        if not material.product_id.is_storable:
            issues.append(f'{material.name}（须启用库存跟踪）')
            continue
        rows.append(dict(key=material.key, product=material.product_id.id, unit=material.product_id.uom_id.id,
                         quantity=material._required(), scope='cut' if material.kind == 'raw' else 'assemble'))
    if issues:
        raise UserError('请先核准以下物料的用量、规格和库存料号\n' + '\n'.join(issues))
    if not any(row['scope'] == 'cut' for row in rows) or not any(row['scope'] == 'assemble' for row in rows):
        raise UserError('缺少经核定的下料板材或总装外购物料。')
    return sorted(rows, key=lambda row: row['key'])


def _design_without_holes(release):
    payload = json.loads(archived_asset(release, 'inputs'))
    params = payload['parameters']
    params.pop('revision')
    holes = {hole['id']: hole for hole in params.pop('holes')}
    return payload, holes


def moved_mount_holes(previous, current):
    """Accept the pilot's narrow revision: move holes on the same mount plate."""
    old, old_holes = _design_without_holes(previous)
    new, new_holes = _design_without_holes(current)
    if old != new or old_holes.keys() != new_holes.keys() or released_bom(previous) != released_bom(current):
        raise UserError('此改版涉及规格、材料、BOM 或其他工艺，请先评估影响，当前工单暂缓。')
    changed = sorted(key for key in old_holes if old_holes[key] != new_holes[key])
    for key in changed:
        before, after = old_holes[key], new_holes[key]
        if before.get('face') != 'mount' or ({k: v for k, v in before.items() if k not in ('u', 'v')}
                                             != {k: v for k, v in after.items() if k not in ('u', 'v')}):
            raise UserError('本入口只承接安装板后加工孔的移位，请先核准其他工序影响。')
    return changed


def matches_part_drawing(sheet, part_name):
    if sheet['category'] not in ('formed', 'flat'):
        return False
    if part_name in ('左门·门板', '右门·门板'):
        part_name = part_name.replace('·门', '')
    if part_name.endswith('加强件'):
        return sheet['title'].startswith(('加强件', '弯角件'))
    return sheet['title'].startswith(part_name)


def operation_artifacts(release, operation, parts, separately_routed):
    sheets = release.manifest['drawings']
    scope = operation.nodo_scope
    if scope == 'cut':
        return ('layout',)
    if scope == 'assemble':
        keys = tuple(sheet['key'] for sheet in sheets if sheet['category'] == 'assembly')
    else:
        names = [operation.nodo_part_name] if scope == 'part' else sorted({row[0] for row in parts} - set(separately_routed))
        excluded = separately_routed if scope == 'remaining' else ()
        keys = tuple(sheet['key'] for sheet in sheets if not any(matches_part_drawing(sheet, name) for name in excluded)
                     and (any(matches_part_drawing(sheet, name) for name in names)
                          or (scope == 'remaining' and sheet['category'] == 'weld')))
    if not keys:
        raise ValidationError(f'{operation.name} 缺少对应的单件或总装图。')
    if scope == 'part' and operation.nodo_part_name == '安装板':
        if not any(sheet['key'] in keys and sheet['category'] == 'flat' for sheet in sheets):
            raise ValidationError('工程版缺少安装板展开图。')
        return (*keys, 'holes')
    return keys


def validate_template(template, parts):
    operations = template.operation_ids.sorted(lambda op: (op.sequence, op.id))
    scopes = Counter(operations.mapped('nodo_scope'))
    explicit = operations.filtered(lambda op: op.nodo_scope == 'part').mapped('nodo_part_name')
    names = {row[0] for row in parts}
    if (not operations or operations[0].nodo_scope != 'cut' or operations[-1].nodo_scope != 'assemble'
            or scopes['cut'] != 1 or scopes['assemble'] != 1 or False in scopes or len(set(explicit)) != len(explicit)
            or not set(explicit) <= names or scopes['remaining'] != int(bool(names - set(explicit)))):
        raise ValidationError('工序模板须以板坯下料起始、总装结束，并明确每组自制件所属工序。')
    return operations, explicit
