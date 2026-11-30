"""Create a standalone AE-202 draft with fictional prices and a schematic."""

import os
import re
from base64 import b64encode
from io import BytesIO

from odoo import Command
from reportlab.pdfgen import canvas

from odoo.addons.nodo_draw.models.standard_drawings import STANDARDS
from odoo.addons.nodo_draw_cost.auxiliary_rules import ITEMS, RING, SEAL


if (os.environ.get('NODO_COLLEAGUE_TRIAL') != '1'
        or not re.fullmatch(r'nodo_dev|nodo_test_[0-9]{14}', env.cr.dbname)):
    raise RuntimeError('样柜初始化只供完整试用安装和一次性验收库。')
if env['sale.order'].search_count([], limit=1) or env['nodo.draw.design'].search_count([], limit=1):
    raise RuntimeError('试用样柜只能从尚无报价或柜体的空库初始化。')

company = env.company
source_note = 'AE-202 样柜参考值'
for code, kind, title in [('AE-101', 'single', '单开门基础柜'), ('AE-202', 'double', '双开门基础柜')]:
    env['nodo.draw.design'].handoff_bom(dict(source=code, kind=kind, title=title, quantity=1, lines=[],
                                           **STANDARDS[kind]['dimensions']))

env['nodo.cost.sheet.price'].create([
    dict(category=category, thickness_mm=thickness, price_per_kg=5, basis='trial', source_note=source_note)
    for category, thickness in [('cold_rolled', 1.5), ('cold_rolled', 2), ('galvanized', 2.5)]
])
env['nodo.cost.auxiliary.price'].create([
    dict(code=code, name=name, unit=unit, variant=variant, price_per_unit=index + 1,
         scope='single' if code == RING else 'double' if code == SEAL else 'any', source_note=source_note)
    for index, (code, (name, unit, by_material)) in enumerate(ITEMS.items())
    for variant in (('steel', 'stainless') if by_material else ('common',))
])
env['nodo.cost.coating.price'].create(dict(color_code='RAL7035', color_name='浅灰', finish='orange',
                                          price_per_m2=4, source_note=source_note))

products = env['product.product']
accessories = [('JN-ATT-010', 'A3 资料盒', 'A3 · 碳钢', 17.25, 1), ('JN-ATT-011', 'A4 资料盒', 'A4 · 碳钢', 11, 2)]
piece = env['uom.uom'].create(dict(name='件', relative_uom_id=env.ref('uom.product_uom_unit').id, relative_factor=1))
sheet = env['uom.uom'].create(dict(name='张', relative_uom_id=env.ref('uom.product_uom_unit').id, relative_factor=1))
for code, name, specification, price, _qty in accessories:
    rate = env['nodo.cost.accessory.price'].create(dict(code=code, name=name, specification=specification, unit='piece',
                                                       price_per_unit=price, source_note=source_note))
    products.create(dict(company_id=company.id, default_code=code, name=name, is_storable=True, sale_ok=False,
                         uom_id=piece.id, nodo_quote_accessory_name=name, nodo_quote_accessory_category='柜内安装',
                         nodo_draw_accessory_price_id=rate.id))
products.create([dict(company_id=company.id, default_code=code, name=name, is_storable=True, sale_ok=False, uom_id=piece.id)
                 for code, (name, _unit, _by_material) in ITEMS.items()])
products.create([dict(company_id=company.id, default_code=code, name=name, is_storable=True, sale_ok=False, uom_id=sheet.id)
                 for code, name in [('CR-15', '冷轧板 · 1.5 mm'), ('CR-20', '冷轧板 · 2 mm'), ('GI-25', '镀锌板 · 2.5 mm')]])
env['res.partner'].create(dict(company_id=company.id, name='澜砾物资', supplier_rank=1))

cabinet = products.create(dict(company_id=company.id, name='AE-202 双门柜', default_code='AE-202-QUOTE',
                               is_storable=True, nodo_cabinet_series='JE', nodo_draw_profile='ae_202'))
workcenter = env['mrp.workcenter'].create(dict(company_id=company.id, name='柜体加工工位'))
env['mrp.bom'].create(dict(company_id=company.id, product_tmpl_id=cabinet.product_tmpl_id.id, product_qty=1,
    code='AE-202-生产工序', operation_ids=[Command.create(dict(name=name, sequence=sequence, workcenter_id=workcenter.id,
        nodo_scope=scope, nodo_part_name=part)) for sequence, (name, scope, part) in enumerate([
            ('板坯统一下料', 'cut', False), ('围板及其余自制件加工', 'remaining', False),
            ('安装板后加工孔', 'part', '安装板'), ('柜体总装', 'assemble', False)], 1)]))

customer = env['res.partner'].create(dict(company_id=company.id, name='川屿配套', lang='zh_CN'))
pricelist = env['product.pricelist'].create(dict(company_id=company.id, name='人民币', currency_id=company.currency_id.id))
sales = env['res.users'].search([('login', '=', 'sales@nodo.test')], limit=1)
if not sales:
    raise RuntimeError('请先准备试用岗位账号。')
order = env['sale.order'].with_user(sales).with_context(nodo_quote_entry=True).create(dict(company_id=company.id,
    partner_id=customer.id, pricelist_id=pricelist.id, client_order_ref='AE-202 样柜报价'))

stream = BytesIO()
drawing = canvas.Canvas(stream, invariant=True)
drawing.drawString(60, 748, 'JE / AE-202 / B1    Cabinet layout    mm')
drawing.rect(75, 422, 250, 200)
drawing.line(200, 422, 200, 622)
drawing.rect(385, 422, 75, 200)
drawing.drawString(163, 641, '1000')
drawing.drawString(401, 641, '300')
drawing.drawString(36, 516, '801')
drawing.drawString(75, 390, 'Front view / two doors')
drawing.drawString(385, 390, 'Side view')
drawing.drawString(75, 342, 'SECC 1.5 / RAL7035 / A3 x1 / A4 x2')
drawing.save()

attachment = env['nodo.contract.drawing'].with_user(sales).create(dict(order_id=order.id,
    upload_files=[dict(name='AE-202-B1.pdf', content=b64encode(stream.getvalue()).decode('ascii'))]))
attachment.write(dict(product_template_id=cabinet.product_tmpl_id.id, width_mm=1000, depth_mm=300, height_mm=801,
    accessory_selection_data=dict(choices={row[1]: True for row in accessories},
                                  allocations=[dict(name=row[1], quantity=row[4]) for row in accessories])))
env.cr.commit()
print(f'AE-202 已准备好：{order.name}，资料和尺寸已填，销售可从图纸与选型开始核对。')
