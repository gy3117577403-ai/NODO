"""AE reference BOM from the JA1/JA2 and JE1/JE2 workbook formulas."""

RULE_VERSION = 'AE-AUX-01'
RULE_SOURCE = '原 JA／JE 辅材表'

HINGE = '30209000001'
SEAL = '30215000004'
RING = '30315000020'
LOCK_SWITCH_HEIGHT = 800
RING_MIN_HEIGHT = 1000
LOCKS = {
    'MS813': ('30102000002',),
    'MS821': ('30104000002', '30199000155', '30199000156'),
}
PARTIAL_LOCK_NOTE = '锁具套件未齐，待技术核对。'
# The legacy hinge price belongs to 30209000001. The drawn hinge tube has a separate code.
ITEMS = {
    HINGE: ('AE 箱铰链配件', 'piece', True),
    SEAL: ('AE 箱双门密封胶', 'piece', False),
    RING: ('吊环', 'piece', True),
    '30102000002': ('MS813 小方锁', 'piece', True),
    '30104000002': ('MS821 大锁', 'piece', True),
    '30199000155': ('配套锁杆（155）', 'piece', False),
    '30199000156': ('配套锁杆（156）', 'piece', False),
}
MATERIAL_VARIANTS = {'cold_rolled': 'steel', 'galvanized': 'steel', 'stainless': 'stainless'}
DOOR_LABELS = {'single': '单开门', 'double': '双开门'}
STANDARD_QUANTITIES = {
    HINGE: {'single': 3, 'double': 6},
    SEAL: {'double': 2},
    RING: {'single': 2},
    **{code: dict.fromkeys(DOOR_LABELS, 1) for codes in LOCKS.values() for code in codes},
}

DIRECTORY_CATEGORIES = [
    ('lock', '锁具与门控'), ('hinge', '铰链与连接'), ('seal', '密封'),
    ('mounting', '吊装与固定'), ('ground', '接地'), ('other', '未分类'),
]
_DIRECTORY_BY_CODE = {
    HINGE: 'hinge', SEAL: 'seal', RING: 'mounting', 'AE-REF-EARTH-200': 'ground',
    **{code: 'lock' for codes in LOCKS.values() for code in codes},
}
_DIRECTORY_BY_CAD_CATEGORY = {
    **{label: key for key, label in DIRECTORY_CATEGORIES},
    '密封与紧固': 'seal', '安装与固定': 'mounting',
}
_DIRECTORY_METADATA = {key: dict(key=key, label=label, order=order)
                       for order, (key, label) in enumerate(DIRECTORY_CATEGORIES)}


def lock_condition(lock):
    return f'柜体高 {">" if lock == "MS821" else "≤"} {LOCK_SWITCH_HEIGHT} mm'


def ring_condition():
    return f'柜体高 > {RING_MIN_HEIGHT} mm'


def default_lock(height):
    if height is None:
        return ''
    return 'MS821' if height > LOCK_SWITCH_HEIGHT else 'MS813'


def standard_key(row):
    return f"{row['code']}:{row['variant']}"


def standard_usage(code, variant):
    item = ITEMS.get(code)
    if not item or variant not in (MATERIAL_VARIANTS.values() if item[2] else ('common',)):
        return None
    lock = next((name for name, codes in LOCKS.items() if code in codes), None)
    condition = lock_condition(lock) if lock else ring_condition() if code == RING else ''
    quantities = [dict(kind=DOOR_LABELS[kind], quantity=quantity)
                  for kind, quantity in STANDARD_QUANTITIES[code].items()]
    return dict(role='fixed' if code == HINGE else 'conditional', lock=lock,
                condition=condition, quantities=quantities, unit=item[1])


def directory_info(code, variant, cad_category=None, override=None):
    category = override or _DIRECTORY_BY_CODE.get(code) or _DIRECTORY_BY_CAD_CATEGORY.get(cad_category, 'other')
    return dict(category=_DIRECTORY_METADATA[category], standard=standard_usage(code, variant))


def standard_rows(kind, height, variant, lock, substituted):
    def row(code, condition='', source='fixed'):
        name, unit, by_material = ITEMS[code]
        by_door = STANDARD_QUANTITIES[code]
        quantity = by_door.get(kind, next(iter(by_door.values())))
        return dict(code=code, name=name, variant=variant if by_material else 'common',
                    unit=unit, quantity=quantity, condition=condition, source=source)

    rows = [row(HINGE)]
    if kind in STANDARD_QUANTITIES[SEAL]:
        rows.append(row(SEAL))
    if lock:
        if substituted:
            reason = '技术确认换配'
        else:
            reason = lock_condition(lock)
        rows.extend(row(code, reason, 'conditional') for code in LOCKS[lock])
    if kind in STANDARD_QUANTITIES[RING] and height is not None and height > RING_MIN_HEIGHT:
        rows.append(row(RING, f'{DOOR_LABELS[kind]}且{ring_condition()}', 'conditional'))
    return rows
