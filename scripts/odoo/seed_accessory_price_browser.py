import os
import re

from odoo.addons.nodo_draw.models import specification
from odoo.tests.common import new_test_user


if not re.fullmatch(r'nodo_test_[0-9]{14}', env.cr.dbname):
    raise RuntimeError('附件价格验收数据只能写入一次性测试库。')

env.company.name = 'NODO'
catalog = env['nodo.draw.accessory']
catalog._seed_catalog(include_local=True)
visible = ['JN-FIXED-BASE', 'FC-CORNER-2020', 'FJ.AE.DZ.800.100.350.02', 'EX-COVER']
catalog.search([('company_id', '=', env.company.id), ('code', 'not in', visible)]).write({'state': 'retired'})
if set(catalog.search([('company_id', '=', env.company.id), ('state', '!=', 'retired')]).mapped('code')) != set(visible):
    raise RuntimeError('请先准备固定底座及附件样件的本机预览。')

sample = next(item for item in specification.SAMPLES if item['source'] == 'AE-202')
env['nodo.draw.design'].handoff_bom(dict(sample, title='双开门基础柜', lines=[
    {'code': 'ATTACH-FIT', 'name': '防护附件', 'quantity': 1},
]))
env['nodo.draw.design'].handoff_bom(dict(sample, source='ATTACHMENT-REF', title='防护附件柜', lines=[
    {'code': 'EX-COVER', 'name': '平板防尘罩', 'quantity': 1},
]))
env['nodo.cost.accessory.price'].create(dict(code='EX-COVER', name='平板防尘罩', unit='piece', price_per_unit=30))
for role, name in [('engineering', '技术员'), ('costing', '核算员'), ('admin', '管理员')]:
    groups = 'base.group_system' if role == 'admin' else 'nodo_base.group_role_' + role
    new_test_user(env, login=f'accessoryprice.{role}@nodo.test', name=name, lang='zh_CN',
                  password=os.environ['NODO_DRAW_BROWSER_PASSWORD'], groups=groups,
                  context={'no_reset_password': True})
env.cr.commit()
