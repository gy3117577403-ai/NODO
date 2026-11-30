from odoo.addons.nodo_draw.models import workbench
from odoo.addons.nodo_draw_cost import auxiliary_rules as rules

if env.cr.dbname != 'nodo_dev':
    raise RuntimeError('京能 AE-202 模型只登记到本机开发库。')

index = workbench.read_json(workbench.EXCHANGE / 'catalog' / 'pending.json')
sources = [item for item in (index or {}).get('models', [])
           if item.get('sourceAsset', {}).get('repository') == 'daidai1007/jingneng-odoo']
auxiliary_models = [item for item in sources if item.get('auxiliary')]
bindings = {tuple(item['auxiliary']): item for item in auxiliary_models if isinstance(item['auxiliary'], list)}
expected = {(code, variant) for code in (rules.LOCKS['MS813'][0], rules.LOCKS['MS821'][0])
            for variant in ('steel', 'stainless')} | {(rules.SEAL, 'common')}
if set(bindings) != expected or len(auxiliary_models) != 9 or len(sources) != 10:
    raise RuntimeError('请先准备京能的九个辅料型号和固定底座预览。')

catalog = env['nodo.draw.accessory']
catalog._seed_catalog(include_local=True)
company = env.company
registered = {(item.code, item.version): item for item in catalog.search([
    ('company_id', '=', company.id), ('code', 'in', [source['code'] for source in sources]),
])}
for source in sources:
    model = registered.get((source['code'], source['version']))
    if (not model or model.definition != source or model.state != 'pending'
            or not all(model._preview_path(kind) for kind in ('mesh', 'thumbnail'))):
        raise RuntimeError(f"{source['code']} 的来源、工程核对状态或预览文件不符。")

unmatched = {(rules.HINGE, variant): '核对采购铰链配件的范围及其与焊接件的对应关系。'
             for variant in ('steel', 'stainless')}
unmatched.update({(code, 'common'): '核对本物料编码对应的锁杆长度。' for code in rules.LOCKS['MS821'][1:]})
unmatched.update({(rules.RING, variant): '已登记吊环源模型，待核对供货规格和材质。'
                  for variant in ('steel', 'stainless')})
keys = expected | set(unmatched)
rates = {(rate.code, rate.variant): rate for rate in env['nodo.cost.auxiliary.price'].search([
    ('company_id', '=', company.id), ('code', 'in', list({key[0] for key in keys})),
])}
for key in sorted(keys):
    rate = rates.get(key)
    if not rate:
        raise RuntimeError(f'缺少辅料档案 {key[0]} / {key[1]}。')
    if key in bindings:
        source = bindings[key]
        model = registered[(source['code'], source['version'])]
        if rate.cad_model_id and rate.cad_model_id != model:
            raise RuntimeError(f'{rate.code} 已绑定其他型号版本，请先核对。')
        if rate.cad_model_id != model:
            rate.write({'cad_model_id': model.id})
    else:
        if rate.cad_model_id:
            raise RuntimeError(f'{rate.code} 已关联型号，请先核对待匹配范围。')
        if rate.cad_match_note != unmatched[key]:
            rate.write({'cad_match_note': unmatched[key]})

env.cr.commit()
print(f'京能辅料型号 {len(auxiliary_models)} 个，已绑定 {len(bindings)} 个，'
      f'待匹配 {len(auxiliary_models) - len(bindings)} 个。')
