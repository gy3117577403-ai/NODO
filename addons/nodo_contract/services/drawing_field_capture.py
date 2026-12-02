import re
import unicodedata
from collections import Counter

from .drawing_selection import accessory_overlap, chinese_characters, drawing_part_numbers
from .quote_price import CABINET_SERIES, COATINGS, DOORS


FIELD_LABELS = {
    'width_mm': '宽度', 'depth_mm': '深度', 'overall_height_mm': '外形总高',
    'cabinet_height_mm': '柜体净高', 'base_height_mm': '底座高度', 'height_mm': '报价高度',
    'quantity': '数量', 'thickness_mm': '箱体料厚', 'product_series': '柜体系列',
    'material': '箱体材质', 'door_type': '门型', 'display_color': '色号', 'coating_type': '表面处理',
}
PART_FIELDS = ('material', 'thickness_mm')
PARTS = {'cabinet': '箱体', 'door': '门板', 'mounting': '安装板', 'base': '底座', 'unknown': '待核对'}
PART_PATTERNS = {
    'cabinet': r'箱体|箱壳|柜体|柜壳|机箱|壳体', 'door': r'门板|柜门|箱门',
    'mounting': r'安装板|背板', 'base': r'底座|底脚',
}
ACCESSORY_PARTS = {'name': '附件名称', 'model_code': '附件型号', 'quantity': '附件用量'}
BASIS_TYPES = ('per_cabinet', 'order', 'unknown')
NUMERIC_LABELS = {
    'width_mm': r'(?:整柜|柜体|箱体)?(?:总宽|宽度|宽)(?![度])',
    'depth_mm': r'(?:整柜|柜体|箱体)?(?:总深|深度|深)(?![度])',
    'overall_height_mm': r'外形(?:总高|高度)|整柜(?:总高|高度)|总高(?!度)',
    'cabinet_height_mm': r'(?:柜体|箱体|柜|箱)(?:净高|高度)|净高',
    'base_height_mm': r'底座(?:高度|高)', 'height_mm': r'(?:柜体|箱体)(?:净高|高度|高)|报价高度',
    'thickness_mm': r'(?:板|料)?厚度?|[tT](?=\s*[:=])',
}
NUMBER = r'(\d+(?:\.\d+)?)(?![\d.]|[。，,]\s*\d)'
NUMBER_PREFIX = r'(?<![\d.])(?<!\d[。，,])'
MM = r'(?:mm|毫米)'
ACCESSORY_UNIT = r'(件|只|套|个|根|条|pcs?)'
MATERIAL = r'(?:(?<![A-Z0-9])(?:SECC|SPCC|SGCC|SUS\s*(?:304|316L?)|Q\s*235[A-D]?|Q\s*345[A-E]?)(?![A-Z0-9])|冷轧钢板|镀锌钢板|不锈钢板)'
COLOR = r'(?<![A-Z0-9])RAL\s*[-－]?\s*(\d{4})(?!\d)'


def only(values):
    distinct = list(dict.fromkeys(values))
    return distinct[0] if len(distinct) == 1 else None


def _part(text):
    return only(key for key, pattern in PART_PATTERNS.items() if re.search(pattern, text)) or 'unknown'


def _recognition_text(raw):
    text = unicodedata.normalize('NFKC', raw).strip()
    return re.sub(r'(?<=\d[。，,])\s+(?=\d)', '', text)


def _dimension(text, field):
    label = NUMERIC_LABELS[field]
    found = re.findall(rf'(?:{label})\s*[:=]?\s*{NUMBER}\s*(?:{MM})?', text, re.I)
    if found:
        return only(float(value) for value in found)
    simple = re.fullmatch(rf'{NUMBER}\s*(?:{MM})?', text, re.I)
    if simple:
        return float(simple[1])
    if field == 'thickness_mm':
        # Thickness in a material sentence needs a real thickness unit and material description.
        match = re.search(rf'{NUMBER_PREFIX}{NUMBER}\s*{MM}\s*(?:厚)?\s*(?:钢板|不锈钢|铝板|镀锌板|冷轧板)', text, re.I)
        if match:
            return float(match[1])
        if re.search(MATERIAL, text, re.I):
            return only(float(value) for value in re.findall(rf'{NUMBER_PREFIX}{NUMBER}\s*{MM}', text, re.I))
    return None


def _field_value(text, key):
    if key in NUMERIC_LABELS:
        return _dimension(text, key)
    if key == 'quantity':
        value = re.fullmatch(r'(?:数量\s*[:=]?\s*)?(\d+)\s*台?', text)
        return int(value[1]) if value else None
    if key == 'display_color':
        code = only(re.findall(COLOR, text, re.I))
        return f'RAL{code}' if code else None
    if key == 'material':
        return only(re.sub(r'\s+', '', match).upper() for match in re.findall(MATERIAL, text, re.I))
    if key == 'coating_type':
        return only(code for code, label in (*COATINGS, ('orange', '桔纹'), ('none', '无喷塑')) if label in text)
    if key == 'product_series':
        return only(code for code, _ in CABINET_SERIES if re.search(rf'(?<![A-Z0-9]){re.escape(code)}(?![A-Z0-9 -])', text, re.I))
    if key == 'door_type':
        return only(value[0] for value in DOORS.values() if value[0] in text)
    return None


def field_suggestions(raw, requested):
    text = _recognition_text(raw)
    related = ('display_color', 'coating_type') if requested in ('display_color', 'coating_type') else (
        PART_FIELDS if requested in PART_FIELDS else ())
    result = {}
    for key in dict.fromkeys([requested, *related]):
        value = _field_value(text, key)
        if key == requested or value is not None:
            result[key] = {'value': value, 'part': _part(text) if key in PART_FIELDS else ''}
    return result


def _accessory_names(text, catalog):
    tokens = drawing_part_numbers(text)
    counts = Counter(chinese_characters(text))
    compact = re.sub(r'\s+', '', text).casefold()
    exact = []
    similar = []
    for name, entry in catalog.items():
        code = next((value for value in entry['part_numbers'] if value.upper() in tokens), '')
        name_match = re.sub(r'\s+', '', name).casefold() in compact
        row = {'name': name, 'code': code, 'codes': entry['part_numbers']}
        if code or name_match:
            exact.append(row)
        else:
            overlap = accessory_overlap(name, counts)
            if overlap and overlap['matched_count'] >= 2 and overlap['rate'] >= 65:
                similar.append((overlap['rate'], row))
    return exact[:10], [item for _, item in sorted(similar, key=lambda row: -row[0])[:6]]


def accessory_suggestion(raw, catalog, part=''):
    text = _recognition_text(raw)
    exact, similar = _accessory_names(text, catalog) if text else ([], [])
    match = exact[0] if len(exact) == 1 else {}
    name = re.search(r'(?:附件名称|名称)\s*[:=]\s*([^\n;,，；]+?)'
                     r'(?=\s*(?:型号|规格|用量|数量|总量)\s*[:=]|\s+(?:型号|规格|每台|用量|数量|总量)|$|[\n;,，；])', text)
    code = re.search(r'(?:型号|规格|料号|model)\s*[:=]?\s*([A-Z0-9][A-Z0-9_.\-/]{0,79})', text, re.I)
    details = re.findall(rf'{NUMBER_PREFIX}{NUMBER}\s*{ACCESSORY_UNIT}', text, re.I)
    quantity = only((float(value), unit) for value, unit in details)
    if part == 'quantity' and not quantity and re.fullmatch(NUMBER, text):
        quantity = (float(text), '')
    per_cabinet = bool(re.search(r'每(?:台|柜)|单台|/(?:台|柜)', text))
    whole_order = bool(re.search(r'整单|共计|总计|合计|总量', text))
    basis = 'unknown' if per_cabinet == whole_order else 'per_cabinet' if per_cabinet else 'order'
    return {
        'name': name[1].strip() if name else match.get('name', '') or (text[:120] if part == 'name' else ''),
        'model_code': code[1].upper() if code else match.get('code', '') or (
            text.upper() if part == 'model_code' and re.fullmatch(r'[A-Z0-9_.\-/]{1,80}', text, re.I) else ''),
        'quantity': quantity[0] if quantity else None, 'unit': quantity[1] if quantity else '', 'basis': basis,
        'catalog_name': match.get('name', ''), 'matches': exact or similar,
    }
