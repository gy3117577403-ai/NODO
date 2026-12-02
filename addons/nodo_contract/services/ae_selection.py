"""Editable part of the AE drawing selection. Geometry evidence has its own history."""

import re

from odoo.exceptions import ValidationError

from .quote_price import checked_number


AE_CABINETS = {
    'single': ('JA', 'single_panel'),
    'double': ('JE', 'double_panel'),
}
REVIEWABLE_FIELDS = ('width_mm', 'depth_mm', 'height_mm', 'material', 'thickness_mm',
                     'coating_type', 'display_color')
AE_VISION_FIELDS = ('width_mm', 'depth_mm', 'height_mm', 'overall_height_mm', 'cabinet_height_mm',
                    'base_height_mm', 'material', 'thickness_mm', 'coating', 'display_color')


def selection_data(value):
    if not value:
        return {}
    if not isinstance(value, dict) or value.keys() - {'kind', 'reviewed', 'accessories', 'auxiliary', 'excluded_auxiliary'}:
        raise ValidationError('AE 选型记录无效，请重新打开图纸。')
    kind, reviewed = value.get('kind') or '', value.get('reviewed', [])
    if kind not in ('', *AE_CABINETS) or (not isinstance(reviewed, list) or len(reviewed) > len(REVIEWABLE_FIELDS)
                                         or any(key not in REVIEWABLE_FIELDS for key in reviewed)):
        raise ValidationError('请核对 AE 门型和规格。')
    data = dict(kind=kind, reviewed=[key for key in REVIEWABLE_FIELDS if key in reviewed])
    excluded = value.get('excluded_auxiliary', [])
    if (not isinstance(excluded, list) or len(excluded) > 24
            or any(not isinstance(key, str) or not re.fullmatch(r'[0-9]{11}:(steel|stainless|common)', key) for key in excluded)
            or len(set(excluded)) != len(excluded)):
        raise ValidationError('标配辅料移除记录无效，请重新核对选型。')
    if excluded:
        data['excluded_auxiliary'] = sorted(excluded)
    for group in ('accessories', 'auxiliary'):
        rows = value.get(group, [])
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValidationError('每台柜体的选配记录格式无效。')
        identities = set()
        picks = []
        for row in rows:
            if not isinstance(row, dict) or set(row) != {'id', 'quantity'}:
                raise ValidationError('请在选料弹窗核对型号和每台用量。')
            identity, quantity = row['id'], row['quantity']
            valid_id = (type(identity) is int and 0 < identity <= 2147483647) if group == 'auxiliary' else (
                isinstance(identity, str) and len(identity) <= 24 and identity.startswith(('model:', 'rate:'))
                and identity.partition(':')[2].isascii() and identity.partition(':')[2].isdigit()
                and 0 < int(identity.partition(':')[2]) <= 2147483647)
            if not valid_id or identity in identities or not checked_number(quantity) or not .001 <= quantity <= 10000:
                raise ValidationError('请核对选配型号和每台用量，同一规格的用量填在一行。')
            picks.append(dict(id=identity, quantity=quantity))
            identities.add(identity)
        data[group] = picks
    return data
