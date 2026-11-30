"""Measure and tessellate the same CAD faces for coating estimation and picking."""
import hashlib
import json
import math
import sys
from pathlib import Path


ENGINE_SRC = Path(__file__).resolve().parents[2] / '.nodo-draw/engineering/ae-cabinet/src'
PLATE_IDS = {'wrap', 'top', 'bottom', 'mount', 'door', 'door_right'}
SIDE_ORDER = {'outer': 0, 'inner': 1, 'other': 2}
AXIS_VIEWS = (('left', 'right'), ('door', 'back'), ('bottom', 'top'))


def vec(value, digits=6):
    return tuple(round(float(point), digits) for point in value)


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def plane_side(center, normal, planes):
    for plane in planes:
        out = plane['normal']
        distance = dot(center, out) - dot(plane['origin'], out)
        alignment = dot(normal, out)
        if alignment > .99999 and abs(distance) < .005:
            return 'outer', plane['name']
        if alignment < -.99999 and abs(distance + plane['thickness']) < .005:
            return 'inner', plane['name']
    return 'other', ''


def native_faces(part, planes):
    records = []
    for face in part['shape'].faces():
        area = round(float(face.area), 6)
        if not math.isfinite(area) or area <= 0:
            raise ValueError(f"{part['name']} 包含无效实体面")
        center = vec(face.center())
        kind = face.geom_type.name
        normal = vec(face.normal_at())
        side, plane = plane_side(center, normal, planes) if kind == 'PLANE' else ('other', '')
        box = face.bounding_box()
        axis = max(range(3), key=lambda index: abs(normal[index]))
        view = AXIS_VIEWS[axis][int(normal[axis] > 0)]
        sort = (SIDE_ORDER[side], plane, -area, center, vec(box.min), vec(box.max), kind, normal)
        records.append((sort, face, side, plane, area, view))
    return sorted(records, key=lambda record: record[0])


def build_geometry(original, destination):
    from geometry import build_parts
    from parameters import face_specs

    parameters = original['parameters']
    if parameters.get('configuration', {}).get('templateId') not in {'AE-SINGLE-02', 'AE-DOUBLE-02'}:
        raise ValueError('当前模型未登记 AE 柜喷涂面。')
    entries = {part['id']: part for part in original['parts']
               if part['id'] in PLATE_IDS or part['id'].startswith('brace_')}
    plates = build_parts(parameters, only=set(entries))
    if not entries or {plate['id'] for plate in plates} != set(entries):
        raise ValueError('原预览与当前计算的喷涂板件不一致。')
    planes = face_specs(parameters)
    measured, overlays = [], {}
    signature_parts = []
    for plate in plates:
        part_id = plate['id']
        source = entries[part_id]
        shape = plate['shape']
        bounds = shape.bounding_box()
        if (plate['code'] != source['code'] or not math.isclose(shape.volume, source['volume'], rel_tol=1e-7)
                or [vec(bounds.min, 4), vec(bounds.max, 4)] != [vec(values, 4) for values in source['bounds']]):
            raise ValueError(f"{plate['name']} 与当前三维版次的几何不一致。")

        part_planes = [plane for plane in planes if plane['part'] == part_id]
        vertices, triangles, mapping, faces, shapes = [], [], [], [], []
        for index, (sort, face, side, plane, area, view) in enumerate(native_faces(plate, part_planes), 1):
            identity = f'{part_id}:{index:03d}'
            vertex_list, triangle_list = face.tessellate(.15, .2)
            if not triangle_list:
                raise ValueError(f"{plate['name']} 存在无法在三维定位的实体面。")
            offset = len(vertices)
            start = len(triangles)
            vertices.extend(list(vertex) for vertex in vertex_list)
            triangles.extend([offset + point for point in tri] for tri in triangle_list)
            mapping.append(dict(id=identity, start=start, end=len(triangles)))
            if side == 'other':
                name = f'其他面 {index:02d}'
            elif part_id == 'mount':
                name = '安装板正面' if side == 'outer' else '安装板背面'
            else:
                name = f"{plane} · {'外侧' if side == 'outer' else '内侧'}"
            faces.append(dict(id=identity, name=name, side=side, area_mm2=area, view=view))
            shapes.append(sort)

        signature_parts.append([part_id, source['code'], shapes])
        part_signature = hashlib.sha256(json.dumps(signature_parts[-1], ensure_ascii=False,
                                                   allow_nan=False).encode()).hexdigest()
        measured.append(dict(id=part_id, name=plate['name'].replace('·门板', '板'), code=plate['code'],
                             internal=part_id == 'mount' or part_id.startswith('brace_'),
                             signature=part_signature, faces=faces))
        overlays[part_id] = {**source, 'vertices': vertices, 'triangles': triangles, 'coatingFaces': mapping}

    identity = {key: value for key, value in parameters.items() if key != 'revision'}
    encoded = json.dumps([2, identity, signature_parts], sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    geometry = dict(signature=hashlib.sha256(encoded).hexdigest(), parts=measured, dimensions=original['dimensions'])
    mesh = {**original, 'parts': [overlays.get(part['id'], part) for part in original['parts']]}
    for key, value in [('coating', geometry), ('mesh', mesh)]:
        (destination / f'{key}.json').write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), 'utf-8')


if __name__ == '__main__':
    sys.path.insert(0, str(ENGINE_SRC))
    source_path, output = map(Path, sys.argv[1:])
    build_geometry(json.loads(source_path.read_text('utf-8')), output)
