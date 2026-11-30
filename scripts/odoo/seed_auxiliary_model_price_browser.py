import os
import re

from odoo.addons.nodo_draw.models import specification
from odoo.addons.nodo_draw_cost import auxiliary_rules as rules
from odoo.tests.common import new_test_user


if not re.fullmatch(r'nodo_test_[0-9]{14}', env.cr.dbname):
    raise RuntimeError('型号单价验收数据只能写入一次性测试库。')

env.company.name = 'NODO'
sample = next(item for item in specification.SAMPLES if item['source'] == 'AE-202')
env['nodo.draw.design'].handoff_bom(dict(sample, title='双开门基础柜', lines=[]))
catalog = env['nodo.draw.accessory']
catalog._seed_catalog(include_local=True)
source = catalog.search([('company_id', '=', env.company.id), ('state', '!=', 'retired')])
bindings = {tuple(item.definition['auxiliary']): item for item in source
            if isinstance(item.definition.get('auxiliary'), list)}
rates = {
    (rules.HINGE, 'steel'): 2, (rules.HINGE, 'stainless'): 5,
    (rules.SEAL, 'common'): 3.5, ('30102000002', 'steel'): 5.2, ('30102000002', 'stainless'): 23,
    ('30104000002', 'steel'): 9, ('30104000002', 'stainless'): 23,
    ('30199000155', 'common'): 5.8, ('30199000156', 'common'): 5.8,
    (rules.RING, 'steel'): 1.6, (rules.RING, 'stainless'): 5.5,
}
prices = env['nodo.cost.auxiliary.price']
for (code, variant), amount in rates.items():
    name, unit, _ = rules.ITEMS[code]
    scope = 'single' if code == rules.RING else 'double' if code == rules.SEAL else 'any'
    model = bindings.get((code, variant))
    prices.create(dict(code=code, name=name, variant=variant, unit=unit, scope=scope, price_per_unit=amount,
                       source_note='AE 柜参考价', cad_model_id=model.id if model else False))

for role, name in [('engineering', '技术员'), ('costing', '核算员'), ('admin', '管理员')]:
    groups = 'base.group_system' if role == 'admin' else 'nodo_base.group_role_' + role
    new_test_user(env, login=f'auxpricing.{role}@nodo.test', name=name, lang='zh_CN',
                  password=os.environ['NODO_DRAW_BROWSER_PASSWORD'], groups=groups,
                  context={'no_reset_password': True})
env.cr.commit()
