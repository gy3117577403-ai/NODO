import copy
import hashlib
import json
import os
import shutil
import uuid

from odoo.addons.nodo_draw.models.workbench import EXCHANGE


if env.cr.dbname != 'nodo_dev':
    raise RuntimeError('AE-202 试装快照仅登记在本机开发库。')

designs = env['nodo.draw.design'].sudo()
revision = os.environ.get('NODO_AE202_TRIAL_REVISION')
if revision not in (None, 'ms813-offset'):
    raise RuntimeError('未登记的锁具试装版本。')
offset = revision == 'ms813-offset'
domain = [('company_id', '=', env.company.id), ('source', '=', 'AE-202-MS813-试装' if offset else 'AE-202')]
if offset:
    domain.append(('source_version', '=', '锁具试装首版'))
original = designs.search(domain, limit=1)
if not original or original.settings['kind'] != 'double' or original.bom['lines']:
    raise RuntimeError('找不到用于试装的 AE-202 原工程快照。')

folder = EXCHANGE / 'ae202-lock-trials'
if offset:
    folder = folder / revision
report = json.loads((folder / 'report.json').read_text('utf-8'))
expected = [(800, 'MS813')] if offset else [(800, 'MS813'), (801, 'MS821')]
if [(item['height'], item['lock']) for item in report['cases']] != expected:
    raise RuntimeError('对应试装成果尚未准备完成。')

for case in report['cases']:
    height, scheme = case['height'], case['lock']
    mesh_source = folder / f'{height}.json'
    checksum = hashlib.sha256(mesh_source.read_bytes()).hexdigest()
    if checksum != case['mesh_sha256']:
        raise RuntimeError('试装模型与量测成果的校验值不一致。')
    mesh = json.loads(mesh_source.read_text('utf-8'))
    if mesh['dimensions'] != {'width': 1000, 'height': height, 'depth': 300}:
        raise RuntimeError('试装模型与 AE-202 样柜规格不一致。')
    if offset and (case.get('baseline_mesh_sha256') != (original.bom.get('lock_trial') or {}).get('mesh_sha256')
                   or case.get('work_offset') != 1 or case.get('key_minimum') != .5):
        raise RuntimeError('锁舌进深版与已登记的 MS813 首版不匹配。')
    source = f'AE-202-{scheme}-试装'
    version = '锁舌进深 +1.0 mm' if offset else '锁具试装首版'
    title = f'{height} mm 进深版' if offset else f'{height} mm 右门'
    design = designs.search([('company_id', '=', original.company_id.id), ('source', '=', source),
                             ('source_version', '=', version)], limit=1)
    if design:
        if design.bom.get('lock_trial') != case:
            raise RuntimeError('现有试装版本的成果不同，请登记新的试装版本。')
        job = env['nodo.draw.job'].search([('design_id', '=', design.id), ('operation', '=', 'preview')], limit=1)
        status = job._info() if job else {}
        if status.get('state') != 'done' or 'mesh' not in status.get('files', []):
            raise RuntimeError('已登记试装版本缺少预览。')
    else:
        settings = copy.deepcopy(original.settings)
        settings.update(height=height, confirmed_assembly=None)
        bom = dict(original.bom, source=source, title=title, source_version=version, lock_trial=case)
        design = designs.create(dict(company_id=original.company_id.id, source=source, source_version=version,
                                     name=title, bom=bom, library=original.library, settings=settings))
        payload = design._job_payload(settings, 'preview', 1)
        job = env['nodo.draw.job'].sudo().create(dict(design_id=design.id, company_id=design.company_id.id,
                                                operation='preview', edit_number=design.edit_number,
                                                version=1, payload=payload, final_state='done'))
        run = 'run-' + uuid.uuid4().hex
        run_folder = job._folder() / run
        run_folder.mkdir(parents=True)
        shutil.copyfile(mesh_source, run_folder / 'mesh.json')
        status = dict(state='done', run=run, stage='试装已生成', progress=100, files={'mesh': 'mesh.json'})
        (job._folder() / 'status.json').write_text(json.dumps(status, ensure_ascii=False), 'utf-8')
    print(f'{scheme} design={design.id} job={job.id}')

env.cr.commit()
