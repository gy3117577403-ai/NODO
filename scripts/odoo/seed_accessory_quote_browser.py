import os
import re

from odoo.addons.nodo_draw.models import specification, workbench
from odoo.tests.common import new_test_user


if not re.fullmatch(r'nodo_test_[0-9]{14}', env.cr.dbname):
    raise RuntimeError('附件报价验收价档只能写入一次性测试库。')

env.company.name = 'NODO'
codes = {'JN-ATT-010', 'JN-ATT-011', 'JN-ATT-026'}
index = workbench.read_json(workbench.EXCHANGE / 'catalog' / 'jingneng-attachments.json')
items = [item for item in index.get('models', []) if item['code'] in codes]
if {item['code'] for item in items} != codes:
    raise RuntimeError('请先准备资料盒和壁挂件的本机目录。')
book = env['nodo.cost.accessory.price']
book._import_jingneng_attachments(dict(index, models=items, excluded=[]))
book.create([
    dict(code='JN-ATT-010', name='A3 资料盒', specification='A3 · 碳钢', unit='piece', price_per_unit=17.25),
    dict(code='JN-ATT-011', name='A4 资料盒', specification='A4 · 碳钢', unit='piece', price_per_unit=11),
])
sample = next(item for item in specification.SAMPLES if item['source'] == 'AE-202')
env['nodo.draw.design'].handoff_bom(dict(sample, lines=[]))
new_test_user(env, login='accessoryquote.engineering@nodo.test', name='技术员', lang='zh_CN',
              password=os.environ['NODO_DRAW_BROWSER_PASSWORD'], groups='nodo_base.group_role_engineering',
              context={'no_reset_password': True})
env.cr.commit()
