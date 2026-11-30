import csv
import json
import re
from hashlib import sha256
from io import BytesIO, StringIO
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from odoo.exceptions import UserError, ValidationError

from odoo.addons.nodo_draw.models.workbench import read_json


UNIT_LABELS = {'piece': '件', 'set': '套', 'metre': '米'}
INSTALLATION_PROOFS = {'JN-ATT-011': 'a4', '30102000002': 'ms813', '30104000002': 'ms821',
                       '30199000155': 'ms821', '30199000156': 'ms821'}


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()


def digest(value):
    return sha256(value).hexdigest()


def read_candidate(job):
    """Read the files generated for this exact job, inside its own completed run."""
    job.ensure_one()
    folder = job._folder()
    status = read_json(folder / 'status.json')
    if status.get('state') != 'done':
        raise UserError('候选图包尚未生成完成。')
    run = status.get('run', '')
    if not re.fullmatch(r'run-[0-9a-f]{32}', run) or read_json(folder / 'request.json') != job.payload:
        raise ValidationError('CAD 成果与提交的工程参数不一致。')
    root = (folder / run).resolve()
    if not root.is_relative_to(folder.resolve()):
        raise ValidationError('CAD 成果目录与当前批次不一致。')
    files = status.get('files', {})
    if not {'step', 'bom', 'holes', 'bundle', 'mesh'} <= files.keys():
        raise ValidationError('候选图包缺少 STEP、BOM、孔位表或三维结果。')
    if not status.get('sheets') or not status.get('cut_count'):
        raise ValidationError('候选图包缺少总装或切割图。')
    return root, status


def candidate_file(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValidationError('候选图包文件缺失或目录不一致。')
    content = path.read_bytes()
    if not content:
        raise ValidationError('候选图包包含空文件。')
    return content


def checked_results(root, status, packet):
    result = json.loads(candidate_file(root, 'result.json'))
    checks = result['validation']
    step = checks['stepReadback']
    expected = [packet['dimensions'][axis] for axis in ('width', 'depth', 'height')]
    actual = checks['cabinetSize']
    if (not checks['valid'] or not step['valid'] or not checks['package']['crcVerified']
            or len(actual) != 3 or any(abs(a - b) > .01 for a, b in zip(actual, expected))):
        raise ValidationError('候选图包未通过柜体尺寸、实体或原出图包回读校验。')
    native_bom = list(csv.reader(StringIO(candidate_file(root, status['files']['bom']).decode('utf-8-sig'))))[1:]
    native_dwg = [row for sheet in result['drawings'] if sheet['category'] == 'bom' for row in sheet['coordinates'][1:]]
    parts = result['parts']
    if not parts or not (len(parts) == len(native_bom) == len(native_dwg) == step['solids']):
        raise ValidationError('STEP、DWG 明细和 CAD 零件清单的数量不一致。')
    for row, drawn in zip(native_bom, native_dwg):
        if len(row) != 8 or row[:6] != [str(value) for value in drawn[:6]] or row[7] != str(drawn[6]):
            raise ValidationError('DWG 明细与 CAD 零件清单的逐项数据不一致。')
        if int(row[6]) != int(row[5]) * packet['quantity']:
            raise ValidationError('候选零件清单的每台用量或订单总量不一致。')
    return parts, native_bom


def engineering_bom(packet, parts, native_bom, identity):
    output = StringIO(newline='')
    csv_file = csv.writer(output)
    csv_file.writerow(['订单', '报价版本', '客户图号', '客户图版', '工程版', '订单台数'])
    csv_file.writerow([identity['order'], identity['quote'], identity['drawing'], identity['drawing_revision'],
                       identity['engineering_revision'], packet['quantity']])
    csv_file.writerow([])
    csv_file.writerow(['类别', '物料或零件', '型号 / 图号', '规格 / 材料', '板厚 mm', '单位', '每台用量', '订单总量', '依据'])
    for part, row in zip(parts, native_bom):
        if part.get('accessoryId'):
            continue
        _index, name, code, material, thickness, per, total, _basis = row
        csv_file.writerow(['柜体结构', name, code, material, thickness, '件', per, total, '同版 CAD 零件明细'])
    for item in packet['items']:
        if not item['code'] or item['unit'] not in UNIT_LABELS or not item['quantity'] or item['quantity'] <= 0:
            raise ValidationError('交接物料缺少工程 BOM 所需的型号、单位或数量。')
        per = item['quantity']
        proof = INSTALLATION_PROOFS.get(item['code'])
        csv_file.writerow(['订单选配与辅材', item['name'], item['code'], item['specification'], '',
                           UNIT_LABELS[item['unit']], f'{per:g}', f"{per * packet['quantity']:g}",
                           f'校核/{proof}.pdf' if proof else '已确认交接与工程校核'])
    return output.getvalue().encode('utf-8-sig')


def make_release_archive(job, packet, identity, checks, drawing, proofs):
    root, status = read_candidate(job)
    parts, rows = checked_results(root, status, packet)
    cover = '\n'.join([
        'NODO 工程放行单', f"订单明细　{identity['order_line']}", f"客户确认报价　{identity['quote']}",
        f"客户原图　{identity['drawing']} / {identity['drawing_revision']}",
        f"正式工程版　{identity['engineering_revision']}（设计修订 {identity['design_edit']}）",
        f"提交人　{identity['submitted_by']}", f"放行负责人　{identity['approved_by']}", f"放行时间（UTC）　{identity['released_at']}",
        '本版图纸、工程 BOM 和安装依据以工程放行清单的文件摘要为准。',
    ]).encode('utf-8-sig')
    contents = {
        'cover': ('工程放行单.txt', cover),
        'bom': ('工程BOM.csv', engineering_bom(packet, parts, rows, identity)),
        'cad_bom': ('CAD零件清单.csv', candidate_file(root, status['files']['bom'])),
        'step': ('整柜.step', candidate_file(root, status['files']['step'])),
        'holes': ('孔位表.csv', candidate_file(root, status['files']['holes'])),
        'mesh': ('三维/mesh.json', candidate_file(root, status['files']['mesh'])),
        'source_pdf': ('来源/客户确认原图.pdf', drawing),
        'checks': ('校核/技术校核记录.json', json_bytes(checks)),
        'inputs': ('校核/工程参数.json', json_bytes(job.payload)),
    }
    contents.update({f'proof_{code}': (f'校核/{code}.pdf', content) for code, content in proofs.items()})
    drawing_rows = []
    for sheet in status['sheets']:
        key = sheet['key']
        keys = [key, key + 'p']
        if sheet['category'] == 'flat':
            keys.append(key + 'c')
        for file_key in keys:
            name = status['files'].get(file_key)
            if not name or not re.fullmatch(r'(dwg|preview|cuts)/[\w-]+\.(dwg|svg|dxf)', name, re.ASCII):
                raise ValidationError('候选图纸及展开文件的目录不完整。')
            contents[file_key] = (name, candidate_file(root, name))
        drawing_rows.append(dict(key=key, title=sheet['name'], category=sheet['category']))
    source_zip = candidate_file(root, status['files']['bundle'])
    try:
        with ZipFile(BytesIO(source_zip)) as cad_archive:
            for key, (name, body) in contents.items():
                member = {'step': 'model.step', 'holes': 'hole-coordinates.csv', 'cad_bom': '零件清单.csv'}.get(key)
                if re.fullmatch(r'd\d+c?', key):
                    member = name
                if member and cad_archive.read(member) != body:
                    raise ValidationError('单独图纸与候选整套图包的内容不一致。')
            for name in cad_archive.namelist():
                if name.startswith(('licenses/', 'library/')) and not name.endswith('/'):
                    if not re.fullmatch(r'(licenses/[\w-]+/[\w.-]+|library/[a-f0-9]{64}\.step)', name):
                        raise ValidationError('候选图包的模型或许可文件路径无效。')
                    contents[name] = (name, cad_archive.read(name))
    except (BadZipFile, KeyError) as error:
        raise ValidationError('候选整套图包回读失败。') from error
    files = {key: dict(path=name, sha256=digest(body), size=len(body)) for key, (name, body) in contents.items()}
    manifest = dict(identity, drawings=drawing_rows, files=files)
    buffer = BytesIO()
    with ZipFile(buffer, 'w', ZIP_DEFLATED, compresslevel=3) as archive:
        for name, body in contents.values():
            archive.writestr(name, body)
        archive.writestr('工程放行清单.json', json_bytes(manifest))
    return buffer.getvalue(), manifest
