"""Confine the AE-202 acceptance prices and scheme to the temporary test database."""
import os
import re

from odoo.addons.nodo_draw.models import specification
from odoo.tests.common import new_test_user


if not re.fullmatch(r'nodo_test_[0-9]{14}', env.cr.dbname):
    raise RuntimeError('喷涂验收数据只能写入一次性测试库。')

env.company.name = 'NODO'
sample = next(item for item in specification.SAMPLES if item['source'] == 'AE-202')
env['nodo.draw.design'].handoff_bom(sample)
env['nodo.cost.coating.price'].create([
    dict(color_code='RAL7035', color_name='浅灰', finish='gloss', price_per_m2=10, source_note='AE-202 原料参考价'),
    dict(color_code='RAL5015', color_name='天蓝', finish='orange', price_per_m2=16, source_note='AE-202 原料参考价'),
])
for role, name in [('engineering', '技术员'), ('costing', '核算员')]:
    new_test_user(env, login=f'coating.{role}@nodo.test', name=name, lang='zh_CN',
                  password=os.environ['NODO_DRAW_BROWSER_PASSWORD'], groups='nodo_base.group_role_' + role,
                  context={'no_reset_password': True})
env.cr.commit()
