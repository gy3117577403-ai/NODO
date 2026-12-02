import os
import re

from odoo.addons.nodo_contract.tests.customer_sales_fixture import CustomerSalesFixture, cancel_fixture_order


if not re.fullmatch(r'nodo_test_[0-9]{14}', env.cr.dbname):
    raise RuntimeError('客户成交样本只能写入一次性测试库。')

if os.environ.get('NODO_CUSTOMER_BROWSER_CANCEL') == '1':
    order = env['sale.order'].search([
        ('client_order_ref', '=', '杉汀当年确认'), ('partner_id.ref', '=', 'CY-0213'), ('state', '=', 'sale'),
    ])
    order.ensure_one()
    cancel_fixture_order(order)
else:
    env.company.name = 'NODO'
    fixture_class = CustomerSalesFixture
    if os.environ.get('NODO_CUSTOMER_BROWSER_HISTORY') == '1':
        from odoo.addons.nodo_contract_draw.tests.customer_archive_history_fixture import CustomerArchiveHistoryFixture
        fixture_class = CustomerArchiveHistoryFixture
    fixture = fixture_class(env, os.environ['NODO_CUSTOMER_BROWSER_PASSWORD'])
    fixture.build()
    if os.environ.get('NODO_CUSTOMER_BROWSER_ARCHIVE') == '1':
        for company in (fixture.customer, fixture.homonym):
            invoice, delivery = env['res.partner'].create([
                {'name': f'{company.city}财务部', 'parent_id': company.id, 'type': 'invoice',
                 'city': company.city, 'street': '协作路 18 号'},
                {'name': f'{company.city}收货区', 'parent_id': company.id, 'type': 'delivery',
                 'city': company.city, 'street': '制造路 26 号'},
            ])
            company.write({'nodo_default_invoice_id': invoice.id, 'nodo_default_delivery_id': delivery.id})
env.cr.commit()
