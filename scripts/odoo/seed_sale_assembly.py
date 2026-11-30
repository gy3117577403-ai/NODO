"""Prepare a reproducible sales sample against the existing local price book."""

from odoo.addons.nodo_draw.models import standard_drawings


if env.cr.dbname != 'nodo_dev':
    raise RuntimeError('销售装配核对样单只写入本机开发库。')

company = env.company
reference = 'AE-202 销售装配核对'
prices = env['nodo.cost.accessory.price']
products = env['product.product']
sales = env['res.users'].search([('login', '=', 'sales@nodo.test')], limit=1)
if not sales or company not in sales.company_ids:
    raise RuntimeError('请先准备当前公司的本机销售账号。')
if not env['nodo.draw.design'].search_count([('company_id', '=', company.id), ('source', '=', 'AE-202')]):
    raise RuntimeError('请先准备本机 AE-202 基础柜。')

for code, name, spec in [
    ('JN-ATT-010', 'A3 资料盒', 'A3 · 碳钢'),
    ('JN-ATT-011', 'A4 资料盒', 'A4 · 碳钢'),
]:
    price = prices.search([('company_id', '=', company.id), ('code', '=', code),
                           ('specification', '=', spec), ('unit', '=', 'piece')], limit=1)
    if not price or not price.price_per_unit:
        raise RuntimeError(f'缺少已导入的价格档案 {code} · {spec}。')
    if not env['nodo.draw.accessory'].search_count([('company_id', '=', company.id), ('code', '=', code)]):
        raise RuntimeError(f'缺少本机模型 {code}。')
    product = products.search([('company_id', '=', company.id), ('default_code', '=', code)], limit=1)
    if not product:
        products.create(dict(company_id=company.id, default_code=code, name=name, sale_ok=False,
                             nodo_quote_accessory_name=name, nodo_quote_accessory_category='柜内安装',
                             nodo_draw_accessory_price_id=price.id))
    elif product.nodo_quote_accessory_name != name or product.product_tmpl_id.nodo_draw_accessory_price_id != price:
        raise RuntimeError(f'{code} 已有不同的产品目录映射，请先核对。')

cabinet = products.search([('company_id', '=', company.id), ('default_code', '=', 'AE-202-QUOTE')], limit=1)
if not cabinet:
    cabinet = products.create(dict(company_id=company.id, default_code='AE-202-QUOTE', name='AE-202 双门柜',
                                   nodo_cabinet_series='JE', nodo_draw_profile='ae_202'))
elif cabinet.product_tmpl_id.nodo_draw_profile != 'ae_202' or cabinet.nodo_cabinet_series != 'JE':
    raise RuntimeError('AE-202 样单的柜体目录映射已有变化。')

orders = env['sale.order']
order = orders.search([('company_id', '=', company.id), ('client_order_ref', '=', reference)], limit=1)
if not order:
    partner = env['res.partner'].search([('name', '=', '槐序装备'), ('company_id', '=', company.id)], limit=1)
    if not partner:
        partner = env['res.partner'].create(dict(name='槐序装备', company_id=company.id))
    currency = env.ref('base.CNY')
    pricelist = env['product.pricelist'].search([('company_id', '=', company.id), ('currency_id', '=', currency.id)], limit=1)
    if not pricelist:
        pricelist = env['product.pricelist'].create(dict(name='人民币', currency_id=currency.id, company_id=company.id))
    order = orders.with_user(sales).with_context(nodo_quote_entry=True).create(dict(
        partner_id=partner.id, pricelist_id=pricelist.id, company_id=company.id, client_order_ref=reference,
    ))
    dims = standard_drawings.STANDARDS['double']['dimensions']
    order.save_selection_line(dict(product_id=cabinet.id, width_mm=dims['width'], depth_mm=dims['depth'], height_mm=801,
                                   thickness_mm=1.5, material='SECC'))
    order = order.sudo()
if not order.nodo_contract or order.user_id != sales or len(order.order_line) != 1 or order.order_line.product_id != cabinet:
    raise RuntimeError('现有核对样单已分配给其他配置，请保留原单并另建。')
env.cr.commit()
print(f'销售装配核对样单 {order.name} http://127.0.0.1:8079/odoo/sales/{order.id}')
