"""Reuse the local AE-202 measurements in the disposable quote acceptance database."""
import json
import os
import re
from shutil import copyfile

from odoo import Command, SUPERUSER_ID, api, fields
from odoo.orm.registry import Registry
from odoo.tests.common import new_test_user

from odoo.addons.nodo_draw.models.workbench import EXCHANGE, read_json
from odoo.addons.nodo_draw_cost.auxiliary_rules import ITEMS


database = env.cr.dbname
if not re.fullmatch(r'nodo_test_[0-9]{14}', database):
    raise RuntimeError('AE-202 报价验收只写入一次性测试库。')
env = env(context=dict(env.context, lang='zh_CN', tz='Asia/Shanghai'))
manifest = EXCHANGE / f'{database}-ae-quote-jobs.txt'
fixture_note = 'AE-202 隔离验收取值'
summary = os.environ.get('NODO_DRAW_BROWSER_QUOTE_SUMMARY') == '1'
followup = os.environ.get('NODO_DRAW_BROWSER_QUOTE_FOLLOWUP') == '1'
handoff = os.environ.get('NODO_DRAW_BROWSER_ORDER_HANDOFF') == '1'
order_release = os.environ.get('NODO_DRAW_BROWSER_ORDER_RELEASE') == '1'
procurement = os.environ.get('NODO_DRAW_BROWSER_ORDER_PROCUREMENT') == '1'
production = os.environ.get('NODO_DRAW_BROWSER_ORDER_PRODUCTION') == '1'
created = []


def values(record, *names):
    record.ensure_one()
    return {name: record[name] for name in names}


def job_output(source_job, kind):
    folder = source_job._folder()
    status = read_json(folder / 'status.json')
    name = status.get('files', {}).get(kind)
    run = status.get('run', '')
    if (status.get('state') != 'done' or not re.fullmatch(r'run-[0-9a-f]{32}', run)
            or name != f'{kind}.json'):
        raise RuntimeError(f'AE-202 缺少已完成的 {kind} 数据。')
    files = {kind: name}
    if summary and kind == 'usage':
        files.update({key: filename for key, filename in status['files'].items()
                      if re.fullmatch(r'[a-z_]+\.svg', filename)})
    return {**status, 'files': files}, folder / run / name


def install_output(target, output, *, review=False):
    status, source = output
    folder = target._folder()
    folder.mkdir()
    created.append(target.token)
    manifest.write_text('\n'.join(created), encoding='utf-8')
    run = folder / status['run']
    run.mkdir()
    if review:
        data = read_json(source)
        # The isolated fixture exercises the approved path with the measured values.
        for row in data['rows']:
            row['needs_review'] = False
        (run / source.name).write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    else:
        copyfile(source, run / source.name)
    for filename in status['files'].values():
        if filename != source.name:
            copyfile(source.parent / filename, run / filename)
    (folder / 'status.json').write_text(json.dumps(status, ensure_ascii=False), encoding='utf-8')
    target.final_state = 'done'


with Registry('nodo_dev').cursor() as cursor:
    cursor.execute('SET TRANSACTION READ ONLY')
    source = api.Environment(cursor, SUPERUSER_ID, {'lang': 'zh_CN', 'tz': 'Asia/Shanghai'})
    sample = source['sale.order'].search([('client_order_ref', '=', 'AE-202 销售装配核对')], limit=1)
    line = sample.order_line
    line.ensure_one()
    assert (line.nodo_width, line.nodo_depth, line.nodo_height) == (1000, 300, 801)
    sample_values = values(line, 'nodo_width', 'nodo_depth', 'nodo_height', 'nodo_thickness', 'nodo_material',
                           'nodo_coating', 'nodo_color')
    status = line._nodo_draw_assembly_status()
    total = status['costs']['total']
    assert total == 419.84, (total, [status['costs'][key]['label'] for key in
                                   ('sheet', 'auxiliary', 'accessory', 'coating')])
    design = line.nodo_draw_design_id
    source_model = design._sale_model_job()
    mesh = job_output(source_model, 'mesh')
    usage = job_output(design.sale_sheet_usage_id, 'usage')
    coating_plan, coating_revision = design.coating_plan, design.coating_revision
    base, _message = line._nodo_draw_basis()
    base_values = values(base, 'name', 'source', 'source_version', 'bom', 'settings', 'library')
    stocks = {tuple(row['stock']) for row in status['costs']['sheet']['rows']}
    sheet_rates = [values(row, 'category', 'grade', 'supply_condition', 'thickness_mm', 'price_per_kg', 'basis', 'source_note') for row in
                   source['nodo.cost.sheet.price']._rates_for(sample.company_id, stocks).values()]
    aux_ids = [row['rate_id'] for row in status['costs']['auxiliary']['rows']]
    auxiliary_rates = [values(row, 'code', 'name', 'variant', 'scope', 'unit', 'price_per_unit', 'basis', 'source_note') for row in
                       source['nodo.cost.auxiliary.price'].browse(aux_ids)]
    coating_rates = [values(row, 'color_code', 'color_name', 'finish', 'price_per_m2', 'effective_from', 'basis', 'source_note') for row in
                     source['nodo.cost.coating.price'].browse([color['rate']['id'] for color in status['costs']['coating']['colors']])]
    accessory_rates = [values(row, 'code', 'name', 'specification', 'unit', 'price_per_unit', 'basis', 'source_note',
                              'freight_weight_state', 'freight_weight_kg') for row in
                       source['nodo.cost.accessory.price'].browse([row['rate_id'] for row in status['rows']])]
    accessory_models = source['nodo.cost.accessory.price'].with_company(sample.company_id)._company_models([
        ('code', 'in', [row['code'] for row in accessory_rates]),
    ])
    model_records = [values(row, 'code', 'name', 'version', 'category', 'state', 'definition', 'preview_key')
                     for row in accessory_models]
    allocations = [dict(name=row['name'], quantity=row['quantity']) for row in status['rows']]
    assert {row['name']: row['quantity'] for row in allocations} == {'A3 资料盒': 1, 'A4 资料盒': 2}

company = env.company
company.name = 'NODO'
env['nodo.draw.design'].create(dict(base_values, company_id=company.id))


def price_fixture(row):
    if not summary:
        row = dict(row, basis='business', source_note=fixture_note)
    return dict(row, company_id=company.id)


for model, rows in [('sheet', sheet_rates), ('auxiliary', auxiliary_rates), ('coating', coating_rates)]:
    env[f'nodo.cost.{model}.price'].create([price_fixture(row) for row in rows])
accessories = env['nodo.cost.accessory.price'].create([price_fixture(row) for row in accessory_rates])
env['nodo.draw.accessory'].create([dict(row, company_id=company.id) for row in model_records])
products = env['product.product']
piece_unit = env['uom.uom'].create(dict(name='件', relative_uom_id=env.ref('uom.product_uom_unit').id,
                                        relative_factor=1)) if production else False
for rate in accessories:
    products.create(dict(company_id=company.id, default_code=rate.code, name=rate.name, sale_ok=False,
                         nodo_quote_accessory_name=rate.name, nodo_quote_accessory_category='柜内安装',
                         nodo_draw_accessory_price_id=rate.id,
                         **({'is_storable': True, 'uom_id': piece_unit.id} if production else {})))
tax_group = env['account.tax.group'].create({'name': '销售税'})
tax = env['account.tax'].create({'name': '销售税 10%', 'amount': 10, 'tax_group_id': tax_group.id})
cabinet = products.create(dict(company_id=company.id, default_code='AE-202-QUOTE', name='AE-202 双门柜',
                               nodo_cabinet_series='JE', nodo_draw_profile='ae_202', taxes_id=[Command.set(tax.ids)]))
partner = env['res.partner'].create(dict(name='槐序装备', company_id=company.id, lang='zh_CN'))
pricelist = env['product.pricelist'].create(dict(name='人民币', currency_id=env.ref('base.CNY').id, company_id=company.id))
roles = {}
accounts = [('sales', '销售员'), ('costing', '核算员'), ('approval', '批准人')]
if handoff:
    accounts.append(('engineering', '技术员'))
if order_release:
    accounts.append(('release', '技术负责人'))
if procurement:
    accounts.append(('buyer', '采购经办'))
    env['res.partner'].create(dict(name='澄野物料', company_id=company.id, supplier_rank=1))
    sheet_unit = env['uom.uom'].create(dict(name='张', relative_uom_id=env.ref('uom.product_uom_unit').id, relative_factor=1))
    products.create(dict(name='冷轧板 · 1.5 mm' if production else 'AE-202 排版原板',
                         default_code='AE-SHEET-PURCHASE-01', company_id=company.id,
                         sale_ok=False, purchase_ok=True, is_storable=True, uom_id=sheet_unit.id))
if production:
    accounts.extend([('planner', '生产计划员'), ('operator', '车间操作工'), ('quality', '质检员'), ('warehouse', '仓库员')])
    material_products = products.create([dict(name=label, default_code=code, company_id=company.id,
                                               is_storable=True, sale_ok=False, purchase_ok=True)
                                         for code, (label, _unit, _variant) in ITEMS.items()])
    material_products |= products.create([dict(name=f'AE-202 同批板料 {i:02d}', default_code=f'AE-SHEET-PROD-{i:02d}',
                                                company_id=company.id, is_storable=True, sale_ok=False, purchase_ok=True,
                                                uom_id=sheet_unit.id) for i in range(1, 7)])
    material_products |= products.search([('default_code', '=', 'JN-ATT-010'), ('company_id', '=', company.id)])
    warehouse = env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
    warehouse.name = '主仓库'
    for material in material_products:
        env['stock.quant']._update_available_quantity(material, warehouse.lot_stock_id, 20)
    workcenter = env['mrp.workcenter'].create(dict(name='柜体加工工位', company_id=company.id))
    env['mrp.bom'].create(dict(company_id=company.id, product_tmpl_id=cabinet.product_tmpl_id.id, product_qty=1,
        code='AE-202-生产工序', operation_ids=[Command.create(dict(name=name, sequence=sequence, workcenter_id=workcenter.id,
                                            nodo_scope=scope, nodo_part_name=part)) for sequence, (name, scope, part) in enumerate([
            ('板坯统一下料', 'cut', False), ('围板及其余自制件加工', 'remaining', False),
            ('安装板后加工孔', 'part', '安装板'), ('柜体总装', 'assemble', False)], 1)]))
for role, name in accounts:
    groups = {'release': 'nodo_contract_draw.group_role_drawing_release', 'buyer': 'nodo_supply.group_purchase_buyer',
              'planner': 'nodo_base.group_role_production', 'warehouse': 'stock.group_stock_manager'}.get(role, 'nodo_base.group_role_' + role)
    if summary and role == 'costing':
        groups += ',nodo_base.group_role_engineering'
    roles[role] = new_test_user(env, login=f'ae-quote.{role}@nodo.test', name=name, lang='zh_CN', tz='Asia/Shanghai',
                               password=os.environ['NODO_DRAW_BROWSER_PASSWORD'], groups=groups,
                               context={'no_reset_password': True})

for quantity in ((1,) if summary or followup else (1, 2)):
    order = env['sale.order'].with_user(roles['sales']).with_context(nodo_quote_entry=True).create(dict(
        company_id=company.id, partner_id=partner.id, pricelist_id=pricelist.id, document_tax_mode='tax_excluded',
        client_order_ref=f'AE-202 本地核算 · {quantity} 台', commitment_date=fields.Datetime.add(fields.Datetime.now(), days=14),
    ))
    order.save_selection_line(dict(
        product_id=cabinet.id, width_mm=sample_values['nodo_width'], depth_mm=sample_values['nodo_depth'],
        height_mm=sample_values['nodo_height'], thickness_mm=sample_values['nodo_thickness'],
        material=sample_values['nodo_material'], coating=sample_values['nodo_coating'], color=sample_values['nodo_color'],
        quantity=quantity, accessory_selection_data=dict(choices={row['name']: True for row in allocations}, allocations=allocations),
    ))
    line = order.sudo().order_line
    line.tax_ids = tax
    design = line.nodo_draw_design_id
    model = design._sale_model_job()
    install_output(model, mesh)
    usage_job = env['nodo.draw.job'].create(dict(design_id=design.id, company_id=company.id, edit_number=design.edit_number,
                                                operation='sheet_usage', version=0, payload=design._sheet_usage_payload(model)))
    install_output(usage_job, usage, review=not summary)
    design.write(dict(sale_sheet_usage_id=usage_job.id, coating_revision=coating_revision,
                      coating_plan=dict(coating_plan, model_token=model.token)))
    if quantity == 1:
        labor = env['nodo.cost.labor.measurement'].with_context(labor_model_batch=model.id).create(dict(
            name='AE-202 浏览器验收人工', design_id=design.id, scope='常规板件加工及装配',
            source_note=fixture_note, pricing_mode='unit', regular_unit=247.81, max_quantity=2,
        ))
        labor.action_approve()
    assert line._nodo_draw_assembly_status()['trial']['values']['labor']['amount'] == 247.81
    result = line._nodo_draw_assembly_status()['costs']
    assert [result[key]['amount'] for key in ('sheet', 'auxiliary', 'accessory', 'coating')] == [309.18, 39.60, 39.25, 31.81]
    print(f'AE-202 {quantity} 台 {order.name}')

env.cr.commit()
