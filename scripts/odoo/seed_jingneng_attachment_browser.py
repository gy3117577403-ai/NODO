import os
import re

from odoo.addons.nodo_draw.models import specification, workbench
from odoo.tests.common import new_test_user

if not re.fullmatch(r'nodo_test_[0-9]{14}', env.cr.dbname):
    raise RuntimeError('京能附件验收数据只能写入一次性测试库。')

env.company.name = 'NODO'
assets = env['nodo.draw.accessory']
assets._seed_catalog(include_local=True)
assets.search([('company_id', '=', env.company.id), ('code', 'in', list(specification.LIBRARY))]).write({'state': 'retired'})
index = workbench.read_json(workbench.EXCHANGE / 'catalog' / 'jingneng-attachments.json')
book = env['nodo.cost.accessory.price']
initial = book._import_jingneng_attachments(index)
repeat = book._import_jingneng_attachments(index)
expected = {entry['code'] for entry in index['models']}
if (set(initial['created']) != expected or repeat['created']
        or set(repeat['kept']) != expected or len(repeat['reused']) != 2):
    raise RuntimeError('附件验收库导入两次的记录需核对。')
if book.search_count([]):
    raise RuntimeError('导入附件模型时出现未经登记的价格。')

for role, name in [('engineering', '技术员'), ('costing', '核算员')]:
    new_test_user(env, login=f'jingnengattachment.{role}@nodo.test', name=name, lang='zh_CN',
                  password=os.environ['NODO_DRAW_BROWSER_PASSWORD'], groups='nodo_base.group_role_' + role,
                  context={'no_reset_password': True})
env.cr.commit()
print(f"重复导入新增 {len(repeat['created'])} 个，保留 {len(repeat['kept'])} 个，复用原入库档案 {len(repeat['reused'])} 个。")
