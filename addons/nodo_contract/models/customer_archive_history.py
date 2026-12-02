from collections import Counter

from odoo import models
from odoo.exceptions import UserError


def _comparison_row(key, label, before, after, target='quote', **extra):
    return {'key': key, 'label': label, 'before': before, 'after': after, 'target': target,
            'state': 'same' if before == after else 'changed', **extra}


def _line_pairs(before, after):
    if len(before) == len(after) == 1 and not (before[0]['line_id'] and after[0]['line_id']):
        return [(before[0], after[0])]
    if not before or not after:
        return [(line, None) for line in before] + [(None, line) for line in after]
    if all(line['line_id'] for line in (*before, *after)):
        key = lambda line: line['line_id']
    else:
        key = lambda line: (line['name'], line['unit'])
    if any(count > 1 for lines in (before, after) for count in Counter(map(key, lines)).values()):
        return None
    old, new = ({key(line): line for line in lines} for lines in (before, after))
    return [(old.get(identity), new.get(identity)) for identity in dict.fromkeys([*new, *old])]


def _quote_comparison(before, after):
    if not before or not after:
        return [{**_comparison_row('quote', '报价快照', '已归档' if before else '未归档', '已归档' if after else '未归档'),
                 'state': 'review', 'detail': '缺报价快照'}]
    old_basis, new_basis = (before['currency'], before['tax_included']), (after['currency'], after['tax_included'])
    amount = _comparison_row('amount', '含税报价' if old_basis[1] and new_basis[1] else '报价合计',
                             before['total'], after['total'], money=True)
    if old_basis != new_basis or any(value is None for value in (before['total'], after['total'])):
        amount.update(state='review', detail='金额口径待核对')
    else:
        amount['delta'] = round(after['total'] - before['total'], 2)
    rows = [amount]
    for key, label in (('delivery', '交付日期'), ('payment_terms', '付款条款')):
        rows.append(_comparison_row(key, label, before[key], after[key]))
    pairs = _line_pairs(before['lines'], after['lines'])
    if pairs is None:
        return rows + [{**_comparison_row('lines', '柜体明细', '见报价', '见报价'),
                        'state': 'review', 'detail': '旧版明细待匹配'}]
    for index, (old, new) in enumerate(pairs):
        if not old or not new:
            rows.append(_comparison_row(f'line-{index}', '柜体明细', old and old['name'], new and new['name'],
                                        detail='新增' if new else '删除'))
            continue
        qualifier = f" · {new['name']}" if len(pairs) > 1 else ''
        for key, label in (('name', '名称'), ('specification', '规格'), ('quantity', '数量'),
                           ('unit', '单位'), ('remark', '报价备注')):
            rows.append(_comparison_row(f'line-{index}-{key}', label + qualifier, old[key], new[key]))
        if old['unit_price'] != before['total'] or new['unit_price'] != after['total']:
            price = _comparison_row(f'line-{index}-unit-price', '折后单价' + qualifier,
                                    old['unit_price'], new['unit_price'], money=True)
            if old_basis != new_basis and price['state'] == 'changed':
                price.update(state='review', detail='金额口径待核对')
            rows.append(price)
    return rows


def _drawing_label(drawing):
    if not drawing:
        return '未归档'
    return f"{drawing['number']}／{drawing['revision']}" if drawing['id'] else '未归档'


def _drawing_comparison(before, after):
    old, new = ({drawing['key']: drawing for drawing in drawings} for drawings in (before, after))
    rows = []
    for key in dict.fromkeys([*new, *old]) or ('original',):
        first, second = old.get(key), new.get(key)
        label = '客户原图'
        if len(old) > 1 or len(new) > 1:
            label += f" · {(second or first)['product']}"
        row = _comparison_row(f'drawing-{key}', label, _drawing_label(first), _drawing_label(second),
                              target='drawing', files=[drawing or False for drawing in (first, second)])
        if not all(drawing and drawing['available'] for drawing in (first, second)):
            row.update(state='review', detail='同版原图缺档或不可用')
        elif first['digest'] != second['digest']:
            note = second['requirements'] if first['requirements'] != second['requirements'] else ''
            row.update(state='changed', detail=note or '原图已更换 · 具体位置待核对', from_note=bool(note))
        elif row['state'] == 'changed':
            row['detail'] = '图号或图版有更新 · 文件内容一致'
        rows.append(row)
    return rows


class ResPartner(models.Model):
    _inherit = 'res.partner'

    def get_nodo_customer_archive_history(self, order_id, version_ids):
        if (not isinstance(version_ids, (list, tuple)) or not 1 <= len(version_ids) <= 2
                or any(type(version_id) is not int for version_id in version_ids) or len(set(version_ids)) != len(version_ids)):
            raise UserError('请选择一份或两份不同的已发报价。')
        order = self._nodo_archive_order(order_id)
        versions = {version.id: version for version in self._nodo_archive_versions(order, version_ids)}
        if set(versions) != set(version_ids):
            raise UserError('此客户档案找不到所选的已发报价版本。')
        snapshots = [versions[version_id]._nodo_archive_snapshot() for version_id in version_ids]
        result = {'versions': snapshots}
        if len(snapshots) == 2:
            first, second = snapshots
            result['rows'] = (_quote_comparison(first['quote'], second['quote'])
                              + _drawing_comparison(first['drawings'], second['drawings']))
        return result
