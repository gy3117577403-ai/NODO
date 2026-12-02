import os
import re

from odoo import fields
from odoo.addons.nodo_contract.models.workflow import workflow_change
from odoo.tests.common import new_test_user


if not re.fullmatch(r'nodo_test_[0-9]{14}', env.cr.dbname):
    raise RuntimeError('客户管理验收数据只能写入一次性测试库。')

env.company.name = 'NODO'
seller = new_test_user(
    env, login='customer-sales@nodo.test', name='林祁', lang='zh_CN', tz='Asia/Shanghai',
    password=os.environ['NODO_CUSTOMER_BROWSER_PASSWORD'], groups='nodo_base.group_role_sales,base.group_partner_manager',
    context={'no_reset_password': True},
)
manager = new_test_user(
    env, login='customer-owner@nodo.test', name='程宁', lang='zh_CN',
    groups='nodo_base.group_role_sales', context={'no_reset_password': True},
)
partners = env['res.partner']
customer, homonym = partners.create([
    {'name': '澄屿成套设备', 'is_company': True, 'ref': 'CY-0212', 'city': '砚湾', 'customer_rank': 1,
     'phone': '0571-00000020', 'email': 'sales@chengyu.nodo.test',
     'nodo_customer_alias': '澄屿机柜', 'nodo_key_customer': True, 'nodo_customer_status': 'cooperating', 'user_id': seller.id},
    {'name': '澄屿成套设备', 'is_company': True, 'ref': 'CY-0213', 'city': '杉汀', 'customer_rank': 1,
     'nodo_customer_alias': '澄屿配电', 'user_id': manager.id},
])
primary, _, invoice, delivery, _ = partners.create([
    {'name': name, 'type': kind, 'parent_id': customer.id, 'city': '砚湾', 'street': street, 'phone': phone}
    for name, kind, street, phone in (
        ('顾航', 'contact', False, '0571-00000021'), ('沈遥', 'contact', False, '0571-00000022'),
        ('开票处', 'invoice', '砚湾路 6 号', False),
        ('一号收货点', 'delivery', '砚湾路 12 号', False),
        ('二号收货点', 'delivery', '砚湾路 18 号', False),
    )
])
customer.write({'nodo_primary_contact_id': primary.id, 'nodo_default_invoice_id': invoice.id,
                'nodo_default_delivery_id': delivery.id})
partners.create([
    {'name': '姚衡', 'type': 'contact', 'parent_id': homonym.id, 'phone': '0571-00000023'},
    {'name': '杉汀收货点', 'type': 'delivery', 'parent_id': homonym.id, 'street': '杉汀路 16 号'},
])

quote = env['sale.order'].with_user(seller).with_context(nodo_quote_entry=True).create({
    'partner_id': customer.id, 'client_order_ref': '柜体改图跟进',
})
sent_time = fields.Datetime.subtract(fields.Datetime.now(), days=1)
version = env['nodo.contract.quote.version'].create({
    'order_id': quote.id, 'number': 1, 'name': 'V1', 'fingerprint': 'customer-browser-fixture',
    'customer_document': quote._nodo_document(1), 'pricing_data': {'lines': []},
    'calculated_by': seller.id, 'approved_at': sent_time, 'sent_at': sent_time, 'sent_by': seller.id,
})
with workflow_change():
    quote.sudo().write({'nodo_quote_stage': 'sent', 'nodo_active_version_id': version.id})
quote._nodo_log_quote_event('drawing_change', version, note='客户要求调整门板开孔，约定两天后核对改图。',
                          followup_at=fields.Datetime.add(fields.Datetime.now(), days=2))
env.cr.commit()
