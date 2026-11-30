from odoo.addons.nodo_draw.models import workbench

if env.cr.dbname != 'nodo_dev':
    raise RuntimeError('京能附件只能通过本命令登记到本机开发库。')

index = workbench.read_json(workbench.EXCHANGE / 'catalog' / 'jingneng-attachments.json')
result = env['nodo.cost.accessory.price']._import_jingneng_attachments(index)
env.cr.commit()
print(f"京能附件新增 {len(result['created'])} 个型号，保留已有 {len(result['kept'])} 个，"
      f"复用原档案 {len(result['reused'])} 个。")
