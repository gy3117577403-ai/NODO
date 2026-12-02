"""Extract review candidates and source locations from a PDF's text layer or local OCR."""

import re
import subprocess
import unicodedata
from difflib import SequenceMatcher
from hashlib import sha256
from time import monotonic
from xml.etree import ElementTree

from .drawing_field_capture import MATERIAL, NUMBER, PARTS, accessory_suggestion, field_suggestions
from .drawing_reader import rotate_rect
from .drawing_vision import FIELD_LABELS, FIELD_TARGETS, NUMERAL, confirmed_millimetres, valid_region
from .drawing_page_vision import CRITICAL_FIELDS, reading_text_key
from .technical_note_reader import _pdf_layout, _render_crop, paddle_request, worker_ready


TEXT_FIELDS = ('display_color', 'material', 'thickness_mm', 'coating', 'accessory', 'requirement')
HEIGHT_FIELDS = ('overall_height_mm', 'cabinet_height_mm', 'height_mm')
NOTE_NUMBER = re.compile(r'^\s*(?:[（(]?\d{1,2}[)）、]|[1-9]\d?[.。](?!\d))\s*')
NOTE_HEADING = re.compile(r'^(?:技术要求|技术说明|工艺要求|技术条件|说明|备注)\s*[:：]?$')
FIELD_MARKS = {
    'material': re.compile(MATERIAL, re.I),
    'display_color': re.compile(r'RAL\s*[-－]?\s*\d{4}(?!\d)', re.I),
    'thickness_mm': re.compile(r'厚(?:度)?\s*[:=]?\s*\d|\d+(?:\.\d+)?\s*(?:mm|毫米)(?=\s*(?:厚|钢板|不锈钢|铝板|镀锌板|冷轧板))', re.I),
}
SIZE_LABELS = {'width_mm': '宽度|总宽', 'depth_mm': '深度|总深', 'overall_height_mm': '外形总高|整柜总高|总高'}
NAME_MARK = re.compile(r'附件名称|^名称\s*[:=]|^附件\s*[:=]|随柜(?:供货|附带|配置)')
BASIS_MARK = re.compile(r'每[台柜]|单台|/\s*[台柜]|整单|共计|总计|合计|总量')
QUANTITY_MARK = re.compile(r'用量|数量|\d+(?:\.\d+)?\s*(?:件|只|套|个|根|条|pcs?)|每[台柜]')
MODEL_MARK = re.compile(r'型号|料号|规格', re.I)
SUPPLIED_PART = re.compile(r'(?:供应商|随柜|供货).{0,9}?(?:配置|配|附)(?=[^，。；;,])|^配(?=门锁|柜锁|铰链)')
SUSPECT_COLOR = re.compile(r'RAL\s*([0-9OIL]{4})(?![A-Z0-9])', re.I)
SUSPECT_THICKNESS = re.compile(r'(\d)[。，,]\s*(\d+)(?=\s*(?:mm|毫米))', re.I)


def union(rectangles):
    left = min(rect[0] for rect in rectangles)
    top = min(rect[1] for rect in rectangles)
    right = max(rect[0] + rect[2] for rect in rectangles)
    bottom = max(rect[1] + rect[3] for rect in rectangles)
    return [left, top, right - left, bottom - top]


def same_region(first, second):
    left, top, width, height = first
    x, y, w, h = second
    across = max(0, min(left + width, x + w) - max(left, x))
    down = max(0, min(top + height, y + h) - max(top, y))
    return across * down >= .55 * min(width * height, w * h)


def _compact(text):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text)).casefold()


def _entry(text, rect, score=1):
    return {'text': text, 'rect': rect, 'score': score}


def _native_words(content, page, rotation):
    layout = _pdf_layout(content, page)
    if layout is None:
        return []
    w, h = float(layout.get('width')), float(layout.get('height'))
    words = []
    for word in layout.iterfind('.//{*}word'):
        text = ''.join(word.itertext()).strip()
        if not text or '\ufffd' in text:
            continue
        x0, y0, x1, y1 = (float(word.get(key)) for key in ('xMin', 'yMin', 'xMax', 'yMax'))
        if 0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h:
            rect = [x0 / w, y0 / h, (x1 - x0) / w, (y1 - y0) / h]
            words.append(_entry(text, list(rotate_rect(rect, rotation))))
    return words


def _unique_paddle(lines):
    selected = []
    # Overlapping tiles may read a shorter piece of a line. Prefer the complete piece.
    for line in sorted(lines, key=lambda row: (-len(_compact(row['text'])), -row['score'])):
        if any(same_region(line['rect'], found['rect']) and _compact(line['text']) in _compact(found['text'])
               for found in selected):
            continue
        selected.append(line)
    return selected


def _rows(tokens):
    rows = []
    for token in sorted(tokens, key=lambda item: item['rect'][1] + item['rect'][3] / 2):
        _, top, _, height = token['rect']
        middle = top + height / 2
        row = next((row for row in reversed(rows[-6:]) if abs(middle - row[0]) <= .5 * min(height, row[1])), None)
        if row:
            row[2].append(token)
        else:
            rows.append((middle, height, [token]))
    result = []
    for _, _, line in rows:
        group = []
        for token in sorted(line, key=lambda item: item['rect'][0]):
            if group:
                x, _, w, _ = group[-1]['rect']
                if token['rect'][0] - x - w > .065:
                    result.append(_row(group))
                    group = []
            group.append(token)
        if group:
            result.append(_row(group))
    return sorted(result, key=lambda row: (row['rect'][1], row['rect'][0]))


def _row(tokens):
    # Poppler can split individual Han characters. Spacing there is layout, not text.
    text = ''
    for token in tokens:
        word = token['text']
        separate = text and not re.fullmatch(r'[\u3400-\u9fff]{2}', text[-1] + word[0])
        text += (' ' if separate else '') + word
    return {**_entry(text, union([token['rect'] for token in tokens]), min(token['score'] for token in tokens)),
            'tokens': tokens}


def _candidate(field, row, reader, *, value='', unit='', candidate=None, status='explicit', kind='', **extra):
    text = row['text'][:800]
    rect = [round(n, 8) for n in row['rect']]
    identity = repr((reader, field, value, unit, text, rect)).encode()
    return {'id': 'text-' + sha256(identity).hexdigest()[:24], 'field': field, 'label': FIELD_LABELS[field],
            'text': text, 'value': value, 'unit': unit, 'candidate': candidate, 'status': status,
            'target': FIELD_TARGETS.get(field), 'rect': rect, 'source_kind': kind, 'reader': reader, **extra}


def _requirements(rows, reader):
    headings = {}
    for row in rows:
        for entry in [row, *row['tokens']]:
            if NOTE_HEADING.fullmatch(_compact(entry['text'])):
                headings[tuple(entry['rect'])] = entry
    for heading in headings.values():
        left, top, _, _ = heading['rect']
        column = []
        for row in rows:
            if 0 < row['rect'][1] - top < .28:
                words = [token for token in row['tokens'] if left - .022 <= token['rect'][0]]
                if words and words[0]['rect'][0] < left + .07:
                    column.append(_row(words))
        yield from _numbered_requirements(column, reader)


def _numbered_requirements(rows, reader):
    numbered = [row for row in rows if NOTE_NUMBER.match(row['text'])]
    for line in numbered:
        x, y, w, h = line['rect']
        if len(re.findall(r'[\u3400-\u9fff]', line['text'])) < 3:
            continue
        end = min((other['rect'][1] for other in numbered if 0 < other['rect'][1] - y
                   and abs(other['rect'][0] - x) < .07), default=y + 3.3 * h)
        continuation = [other for other in rows if y + .55 * h < other['rect'][1] < end
                        and other['rect'][1] - y < 3.3 * h and -h < other['rect'][0] - x < 4 * h
                        and not NOTE_NUMBER.match(other['text']) and re.search(r'[\u3400-\u9fff]', other['text'])
                        and not re.search(r'(?:标题|材料|数量|日期|图号)\s*[:：]', other['text'])]
        if continuation and not line['text'].endswith(('。', '；', ';')):
            line = {**_row([*line['tokens'], *[token for part in continuation for token in part['tokens']]]),
                    'text': '\n'.join([line['text'], *(part['text'] for part in continuation)])}
        color = SUSPECT_COLOR.search(line['text'])
        suspect = (color and not color[1].isdigit()) or SUSPECT_THICKNESS.search(line['text'])
        yield _candidate('requirement', line, reader, kind='requirements',
                         status='explicit' if line['score'] >= .8 and not suspect else 'unclear')


def _field_readings(row, reader):
    text = unicodedata.normalize('NFKC', row['text'])
    suggestions = {}
    for key, marker in FIELD_MARKS.items():
        if marker.search(text):
            suggestions.update(field_suggestions(text, key))
    for key, data in suggestions.items():
        value, part = data['value'], data['part']
        if value is None:
            continue
        field = 'coating' if key == 'coating_type' else key
        scoped = not part or part == 'cabinet'
        status = 'explicit' if scoped and row['score'] >= .8 else 'unclear'
        yield _candidate(field, row, reader, value=f'{value:g}' if isinstance(value, float) else value,
                         unit='mm' if key == 'thickness_mm' else '', candidate=value if status == 'explicit' else None,
                         status=status, kind='finish' if not part else 'material', part=part)
    if not suggestions.get('display_color', {}).get('value') and (colour := SUSPECT_COLOR.search(text)):
        code = colour[1].upper().translate(str.maketrans('OIL', '011'))
        yield _candidate('display_color', row, reader, value=f'RAL{code}', status='unclear', kind='finish')
    if not suggestions.get('thickness_mm', {}).get('value') and SUSPECT_THICKNESS.search(text):
        reading = field_suggestions(SUSPECT_THICKNESS.sub(r'\1.\2', text), 'thickness_mm')['thickness_mm']
        if reading['value']:
            yield _candidate('thickness_mm', row, reader, value=f"{reading['value']:g}", unit='mm',
                             status='unclear', kind='material', part=reading['part'])
    # Use text dimensions only when the enclosing row explicitly labels a cabinet
    # dimension and its unit. Unlabelled arrows still use the existing vision reader.
    if (reader != 'pdf' or not re.search(r'整柜|柜体|箱体|外形总高', text)
            or re.search(r'门板|孔|底座|安装板|材质|料厚', text)):
        return
    for field in CRITICAL_FIELDS:
        label = SIZE_LABELS[field]
        match = re.search(rf'(?:^|[\s，,；;])(?:整柜|柜体|箱体|外形)?(?:{label})\s*[:=]\s*{NUMBER}\s*(?:mm|毫米)', text, re.I)
        if match and 0 < float(match[1]) <= 100_000 and float(match[1]) == round(float(match[1]), 2):
            value = float(match[1])
            yield _candidate(field, row, reader, value=match[1], unit='mm', candidate=value, kind='specification')


def _accessory_readings(rows, catalog, reader):
    names = [(_compact(name), name) for name in catalog]
    for index, row in enumerate(rows):
        text = row['text']
        compact = _compact(text)
        if not (NAME_MARK.search(text) or any(key in compact for key, _ in names)):
            supply = SUPPLIED_PART.search(text)
            if supply:
                wording = re.split(r'[，。；;,]', text[supply.end():], 1)[0]
                for name in ('铰链', '门锁', '柜锁', '密封条', '接地编织带'):
                    if name in wording:
                        accessory = accessory_suggestion(name, catalog, 'name')
                        yield _candidate('accessory', row, reader, value=name, kind='accessories', status='unclear',
                                         accessory=accessory, model_code='', quantity=None, parts={'name': row['rect']})
            continue
        if (re.search(r'柜门|箱门|门板|箱体|技术要求', text) and not re.search(r'随柜|附件|每[台柜]', text)
                and not MODEL_MARK.search(text)):
            continue
        parsed = accessory_suggestion(text, catalog)
        if not parsed['name'] and not parsed['model_code']:
            continue
        x, y, w, h = row['rect']
        nearby = []
        for detail in rows[index + 1:]:
            lx, ly, _, _ = detail['rect']
            if ly - y > 4 * h:
                break
            if not y + .5 * h < ly or not x - .018 <= lx < x + max(w, .065):
                continue
            if NAME_MARK.search(detail['text']) or any(key in _compact(detail['text']) for key, _ in names):
                break
            if (MODEL_MARK.search(detail['text']) or QUANTITY_MARK.search(detail['text'])
                    or BASIS_MARK.search(detail['text'])) and not NOTE_NUMBER.match(detail['text']):
                nearby.append(detail)
        if nearby:
            accessory = accessory_suggestion(text + '\n' + '\n'.join(detail['text'] for detail in nearby), catalog)
        else:
            accessory = parsed
        if not accessory['name']:
            continue
        tokens = [*row['tokens'], *[token for detail in nearby for token in detail['tokens']]]
        source = {**_row(tokens), 'text': '\n'.join([text, *(detail['text'] for detail in nearby)])}
        parts = {}
        for part, marker in [('name', NAME_MARK), ('model_code', MODEL_MARK), ('quantity', QUANTITY_MARK)]:
            value = accessory[part]
            if value is None or not value:
                continue
            # Exact text boxes on a text PDF, and line boxes on a scan.
            if part == 'quantity':
                picks = [token for token in tokens if QUANTITY_MARK.search(token['text']) or BASIS_MARK.search(token['text'])]
                if len(picks) != len(tokens):
                    picks.extend(token for token in tokens if _compact(token['text']) in
                                 {f"{value:g}", accessory['unit'].casefold()})
            else:
                key = _compact(str(value))
                picks = [token for token in tokens if key in _compact(token['text'])
                         or _compact(token['text']) in key]
                if not picks:
                    picks = [token for token in tokens if marker.search(token['text'])]
            if picks:
                parts[part] = union([token['rect'] for token in picks])
        complete = accessory['quantity'] and accessory['basis'] == 'per_cabinet' and accessory['model_code']
        trusted = source['score'] >= .8
        quantity = (f"{accessory['quantity']:g} {accessory['unit']}" +
                    ('/台' if accessory['basis'] == 'per_cabinet' else '（口径待核对）')) if accessory['quantity'] else None
        yield _candidate('accessory', source, reader, value=accessory['name'], kind='accessories',
                         status='explicit' if complete and trusted else 'unclear', model_code=accessory['model_code'],
                         quantity=quantity, accessory=accessory, parts=parts, text_uncertain=not trusted)


def _extract(tokens, catalog, reader):
    rows = _rows(tokens)
    items = [item for row in rows for item in _field_readings(row, reader)]
    items.extend(_requirements(rows, reader))
    items.extend(_accessory_readings(rows, catalog, reader))
    return list({item['id']: item for item in items}.values())


def same_reading(first, second):
    if first['field'] != second['field'] or not same_region(first['rect'], second['rect']):
        return False
    field = first['field']
    if field == 'requirement':
        lhs, rhs = (reading_text_key(item)[1] for item in (first, second))
        return bool(lhs and rhs and (lhs in rhs or rhs in lhs or SequenceMatcher(None, lhs, rhs).ratio() >= .82))
    if field == 'accessory':
        return _compact(str(first['value'])) == _compact(str(second['value'])) and (
            not first.get('model_code') or not second.get('model_code') or first['model_code'] == second['model_code'])
    return _compact(str(first['value'])) == _compact(str(second['value'])) and (
        not first.get('part') or not second.get('part') or first['part'] == second['part'])


def combine_readings(preferred, other):
    merged = list(preferred)
    for item in other:
        if not any(same_reading(existing, item) for existing in merged):
            merged.append(item)
    return merged


def has_height_reading(items):
    return any(row['field'] in HEIGHT_FIELDS and row['status'] == 'explicit' and row.get('decision') != 'keep'
               and (row['candidate'] is not None or confirmed_millimetres(row) is not None) for row in items)


def reread_cabinet_height(image, items, deadline):
    anchors = [row for row in items if row['field'] == 'width_mm' and row.get('source_kind') == 'front'
               and row['status'] == 'explicit' and row.get('decision') != 'keep' and valid_region(row['rect'])]
    seconds = min(8, deadline - monotonic() - .25)
    if len(anchors) != 1 or seconds < 2 or not worker_ready():
        return None
    try:
        response = paddle_request(image, 'height.png', seconds, evidence={'width_rect': anchors[0]['rect']}) or {}
        mark = response.get('height') or {}
        value = mark.get('text', '')
        if not NUMERAL.fullmatch(value) or not 0 < float(value) <= 100_000 or not valid_region(mark.get('rect')):
            return None
    except (OSError, ValueError, TypeError):
        return None
    return _candidate('overall_height_mm', mark, 'paddle', value=value, kind='front')


def read_native_text(content, page, rotation, catalog):
    try:
        return _extract(_native_words(content, page, rotation), catalog, 'pdf')
    except (OSError, ValueError, subprocess.SubprocessError, ElementTree.ParseError):
        return []


def read_drawing_text(content, page, rotation, ocr_rotation, catalog, native, deadline):
    if not worker_ready() or deadline - monotonic() < 3:
        return native
    # A text-rich drawing provides real word boxes. Render / OCR for scans and gaps,
    # but skip the extra pass when the text layer already covered every requested item.
    strong = {item['field'] for item in native if item['status'] == 'explicit'}
    if set(TEXT_FIELDS).issubset(strong):
        return native
    try:
        image = _render_crop(content, page, (0, 0, 1, 1), ocr_rotation)
        response = paddle_request(image, 'page.png', min(29, max(.1, deadline - monotonic())))
        if response and response.get('lines'):
            scanned = _extract(_unique_paddle(response['lines']), catalog, 'paddle')
            delta = (rotation - ocr_rotation) % 360
            if delta:
                for item in scanned:
                    item['rect'] = list(rotate_rect(item['rect'], delta))
                    if 'parts' in item:
                        item['parts'] = {part: list(rotate_rect(rect, delta)) for part, rect in item['parts'].items()}
            return combine_readings(native, scanned)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    return native
