import json
import re
from collections import defaultdict

from odoo.exceptions import ValidationError

from odoo.addons.nodo_draw.models.specification import FACES
from odoo.addons.nodo_draw.models.workbench import read_json

from .release_artifacts import candidate_file


def mount_identity(item):
    definition = item['definition']
    return ([item.get(key) for key in ('id', 'face', 'side', 'u', 'v', 'rotation', 'anchor', 'anchorV')],
            [definition.get(key) for key in ('code', 'version', 'assetHash')])


def read_quote_model(job, payload, dimensions):
    folder = job._folder()
    status = read_json(folder / 'status.json')
    if status.get('state') == 'failed':
        raise ValidationError('同版 CAD 批次生成失败，请技术核对。')
    if status.get('state') != 'done':
        return None
    run = status.get('run', '')
    if (job.payload != payload or read_json(folder / 'request.json') != payload
            or not re.fullmatch(r'run-[0-9a-f]{32}', run)
            or status.get('files', {}).get('mesh') != 'mesh.json'):
        raise ValidationError('CAD 成果与此报价的冻结批次不一致。')
    root = (folder / run).resolve()
    if not root.is_relative_to(folder.resolve()):
        raise ValidationError('CAD 成果目录与当前批次不一致。')
    body = candidate_file(root, 'mesh.json')
    mesh = json.loads(body)
    expected = payload['parameters']['accessories']
    actual = mesh['parameters']['accessories']
    if (mesh['dimensions'] != dimensions or mesh['parameters']['configuration']['templateId']
            != payload['parameters']['configuration']['templateId']
            or list(map(mount_identity, actual)) != list(map(mount_identity, expected))):
        raise ValidationError('CAD 成果中的尺寸、型号版本或挂载位置与此报价不一致。')
    if status.get('issues') or mesh['accessoryValidation']['issues']:
        raise ValidationError('CAD 装配仍有校核问题，请技术核对。')
    parts = mesh['parts']
    if (not parts or any(not part.get('valid') or not part.get('vertices') or not part.get('triangles') for part in parts)
            or len({part['id'] for part in parts}) != len(parts)):
        raise ValidationError('CAD 成果的几何或零件标识不完整。')
    faces = {face['id']: face for face in mesh['faces']}
    by_id = {part['id']: part for part in parts}
    grouped = defaultdict(list)
    for part in parts:
        if part.get('accessoryId'):
            grouped[part['accessoryId']].append(part)
    if set(grouped) != {item['id'] for item in expected}:
        raise ValidationError('CAD 成果中的装配实例数量与冻结清单不一致。')
    mounted = []
    for item in expected:
        face = faces[item['face']]
        host = by_id[face['part']]
        nodes = grouped[item['id']]
        definition = item['definition']
        if any((part['group'], part['code'], part['definitionVersion'])
               != (host['group'], definition['code'], definition['version']) for part in nodes):
            raise ValidationError('CAD 成果中的装配节点或随动板件与冻结清单不一致。')
        mounted.append(dict(key=item['id'], name=definition['name'], code=definition['code'],
                            model_version=definition['version'], asset_sha256=definition.get('assetHash'),
                            host=host['name'], side=item['side'], face=FACES[item['face']],
                            coordinates=[item['u'], item['v'], item['rotation']], group=host['group'],
                            nodes=[part['id'] for part in nodes], host_node=host['id']))
    hardware = []
    # The native CAD identifies these hinge tubes separately from purchased hinge kits.
    for group, label, host_id in (('door', '左门', 'door'), ('door_right', '右门', 'door_right')):
        hinges = [part for part in parts if part.get('code') == '30209000002' and part['group'] == group
                  and not part.get('accessoryId') and part['id'].startswith('hinge_')]
        if hinges and host_id in by_id:
            hardware.append(dict(key=f'hinge-{group}', name=f'{label}铰链管', code='30209000002',
                                 quantity=len(hinges), host=label, group=group,
                                 nodes=[part['id'] for part in hinges], host_node=host_id))
    return body, dict(mounted=mounted, hardware=hardware)


def archive_items(packet, manifest):
    mounted = defaultdict(list)
    used = set()
    for record in manifest.get('mounted', []):
        mounted[record['code'], record['model_version']].append(record)
    confirmed = packet.get('recipe', {}).get('assembly_confirmed')
    items = []
    for item in packet.get('items', []):
        row = {key: item.get(key) for key in ('name', 'code', 'specification', 'quantity', 'unit', 'category', 'status', 'review')}
        quantity = row['quantity']
        matching = mounted[item.get('model_code'), item.get('model_version')]
        if type(quantity) in (int, float) and quantity > 0 and quantity == int(quantity) and row['unit'] == 'piece':
            matching = [entry for entry in matching if entry['key'] not in used][:int(quantity)]
        else:
            matching = []
        if matching:
            used.update(entry['key'] for entry in matching)
            complete = len(matching) == quantity
            verified = confirmed and complete and not row['review'] and (row['category'] != 'auxiliary' or item.get('model_available'))
            row.update(instances=matching, shown=len(matching), model_version=matching[0]['model_version'],
                       status='模型装配已校核' if verified else '试装待确认' if complete else '部分装配 · 待核对',
                       review=not verified)
        elif row['category'] and not row['review']:
            row.update(status='待装配校核' if item.get('model_available') else '待关联可装配模型', review=True)
        items.append(row)
    for entry in manifest.get('mounted', []):
        if entry['key'] not in used:
            items.append(dict(name=entry['name'], code=entry['code'], unit='piece', category='model', shown=1,
                              model_version=entry['model_version'], instances=[entry],
                              status='未关联选配清单', review=True))
    return items
