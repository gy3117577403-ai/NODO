import csv
from decimal import Decimal
from io import BytesIO, StringIO
from zipfile import BadZipFile, ZipFile

from odoo.exceptions import ValidationError

from odoo.addons.nodo_contract_draw.models.release_artifacts import UNIT_LABELS, digest, json_bytes


BOM_COLUMNS = ['类别', '物料或零件', '型号 / 图号', '规格 / 材料', '板厚 mm', '单位', '每台用量', '订单总量', '依据']
REVIEW_CODES = {'JN-ATT-011': 'a4', '30102000002': 'ms813', '30104000002': 'ms821',
                '30199000155': 'ms821', '30199000156': 'ms821'}


def identity(kind, code, specification, unit):
    return digest(json_bytes([kind, code, specification, unit]))


def _purchased(name, code, specification, unit, quantity):
    return dict(key=identity('buy', code, specification, unit), kind='buy', name=name, code=code,
                specification=specification, unit=unit, bom_qty=quantity, review_code=REVIEW_CODES.get(code, False))


def preview_items(packet):
    return _combine(_purchased(row['name'], row['code'], row['specification'], UNIT_LABELS[row['unit']],
                               row['quantity'] * packet['quantity']) for row in packet['items'])


def _combine(rows):
    combined = {}
    for row in rows:
        if row['key'] in combined:
            combined[row['key']]['bom_qty'] += row['bom_qty']
        else:
            combined[row['key']] = row
    return list(combined.values())


def _number(value):
    number = Decimal(value)
    if not number.is_finite() or number <= 0:
        raise ValueError('invalid quantity')
    return number


def archived_asset(release, key):
    body = release.archive.content
    if release.state not in ('released', 'superseded') or not body or digest(body) != release.archive_digest:
        raise ValidationError('正式图包校验失败，请技术重新核对归档。')
    try:
        entry = release.manifest['files'][key]
        with ZipFile(BytesIO(body)) as archive:
            content = archive.read(entry['path'])
        if digest(content) != entry['sha256']:
            raise ValueError('wrong member digest')
    except (BadZipFile, KeyError, TypeError, ValueError) as error:
        raise ValidationError('同版归档文件校验失败。') from error
    return content


def released_bom(release):
    content = archived_asset(release, 'bom')
    try:
        rows = list(csv.reader(StringIO(content.decode('utf-8-sig'))))
        expected = [release.order_reference, release.quote_reference, release.drawing_number, release.drawing_revision,
                    release.name, str(release.handoff_id.quantity)]
        if rows[1] != expected or rows[3] != BOM_COLUMNS or not rows[4:]:
            raise ValueError('wrong BOM version')
        supply, self_made, raw = [], [], {}
        for category, name, code, spec, thickness, unit, per, total, source in rows[4:]:
            quantity = _number(total)
            if not name or not code or not source or _number(per) * release.handoff_id.quantity != quantity:
                raise ValueError('invalid BOM row')
            if category == '订单选配与辅材' and unit in UNIT_LABELS.values():
                supply.append(_purchased(name, code, spec, unit, float(quantity)))
            elif category == '柜体结构' and unit == '件':
                self_made.append([name, code, spec, thickness, unit, total])
                # Parts with a specified gauge need a material plan. The BOM
                # contains finished parts, whose counts cannot be used as stock counts.
                if spec and thickness and thickness.replace('.', '', 1).isdigit() and Decimal(thickness) > 0:
                    stock_code = f'{spec} · {thickness} mm'
                    key = identity('raw', stock_code, '', '张')
                    raw[key] = dict(key=key, kind='raw', name=f'{stock_code} 板材', code=stock_code,
                                    specification='', unit='张', bom_qty=0)
            else:
                raise ValueError('unknown BOM category')
    except (IndexError, KeyError, TypeError, ValueError, ArithmeticError, csv.Error) as error:
        raise ValidationError('工程 BOM 的来源、规格或数量校验失败，请核对同版归档。') from error
    return _combine(supply) + list(raw.values()), self_made
