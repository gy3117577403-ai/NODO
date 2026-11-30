"""Build the two AE-202 engineering review copies with the pinned local CAD kernel."""

import argparse
import copy
import hashlib
import json
import math
import sys
from pathlib import Path
from unittest.mock import patch

from cadgen import build123d as bd
from cadgen.geometry import closest_points, overlap_volume
from shapely.geometry import Polygon, box as plane_box
from shapely.ops import unary_union


ROOT = Path(__file__).resolve().parents[2] / '.nodo-draw'
ENGINE = ROOT / 'engineering' / 'ae-cabinet'
EXCHANGE = ROOT / 'exchange'
sys.path.insert(0, str(ENGINE / 'src'))

import reference_models as native
from geometry import build_parts, hinge_point
from parameters import face_specs, validate
from process_rules import assumption


SOURCES = {
    'AE00.1000.700.300-AE箱双开门.dwg': '027125e38f1ef5773fcfbdf8220952b97556521b8d4a93a2dab985a527ffb13a',
    'AE04.1000.700.01-左门板.dwg': '2a5a4457ec83ad0552a656a42a95b9837ea6c2986ce23b4af9e368d71d095c4e',
    'AE05.1000.700.01-右门板.dwg': 'ceff5c615feff069be314c7c51a979b55b5ef181e92def5e7cc68076eb24c8ed',
}
ASSETS = {800: ('MS813', 'jn-ms813-zinc-v1'), 801: ('MS821', 'jn-ms821-plastic-v1')}
GUIDE_COLOR = (.12, .47, .55)
KEEPER_COLOR = (.73, .45, .13)
ROD_COLOR = (.14, .25, .42)
CAM_COLOR = (.77, .34, .11)
MS813_WORK_OFFSET = 1.0
MS813_TIP_START = -21
MS813_ROOT_START = -12


def read(path):
    return json.loads(path.read_text('utf-8'))


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')), 'utf-8')


def box(x, y, z, w, d, h):
    return bd.Solid.make_box(w, d, h, bd.Plane(origin=(x, y, z)))


def cylinder(start, end, radius):
    axis = bd.Vector(end) - bd.Vector(start)
    return bd.Solid.make_cylinder(radius, axis.length, bd.Plane(origin=start, z_dir=axis))


def measure_mesh(part, shape):
    vertices, triangles = shape.tessellate(.15, .2)
    bounds = shape.bounding_box()
    if not shape.is_valid or not shape.solids():
        raise ValueError(f"试装实体无效 {part['id']}")
    return dict(part, bounds=[list(bounds.min), list(bounds.max)], size=list(bounds.size),
                volume=shape.volume, valid=True, solids=len(shape.solids()),
                vertices=[list(v) for v in vertices], triangles=triangles)


def trial_part(key, name, color, group='door_right', **metadata):
    return dict(id=key, name=name, code='', group=group, color=color, explode=[0, 0, 0], **metadata)


def right_datum(p):
    face = next(f for f in face_specs(p) if f['id'] == 'door_right')
    return face, face['origin'][0] - (face['width'] - 35), face['origin'][2] + face['height'] / 2


def square_profiles(p):
    width = native.leaf_parameters(p)['width'] - 5
    origin = (width - 35, (p['height'] - 6) / 2, 0)
    return [bd.Face(bd.Wire.make_rect(22, 22, bd.Plane(origin=origin)))]


def right_hole_size(shape):
    front = max((f for f in shape.faces() if f.normal_at().Y < -.999 and abs(f.center().Y) < .001),
                key=lambda face: face.area)
    holes = front.inner_wires()
    if len(holes) != 1:
        raise ValueError('MS813 右门正面须有且仅有一个锁孔')
    bounds = holes[0].bounding_box()
    return bounds.size.X, bounds.size.Z, bounds.center()


def asset_parts(asset, x, z, origin_y, skip_cam=False):
    result = []
    for item in asset['parts']:
        if skip_cam and item['name'].startswith('R_锁舌_'):
            continue
        vertices = [[x + u, -d, z + v - origin_y] for u, v, d in item['vertices']]
        low, high = [list(map(bound, zip(*vertices))) for bound in (min, max)]
        result.append(dict(item, id='trial-hardware-' + item['id'], group='door_right', vertices=vertices,
                           bounds=[low, high], size=[b - a for a, b in zip(low, high)]))
    return result


def cam_solid(asset, x, z, work_offset=0):
    item = next(part for part in asset['parts'] if part['name'].startswith('R_锁舌_'))
    low, high = item['bounds']
    vertices = item['vertices']
    # The pinned cam is a straight extrusion. Read the actual plan from its machined end.
    end = high[2]
    polygons = [Polygon([vertices[i][:2] for i in triangle]) for triangle in item['triangles']
                if all(abs(vertices[i][2] - end) < .0001 for i in triangle)]
    profile = unary_union([pg for pg in polygons if pg.area > .000001])
    if profile.geom_type != 'Polygon' or not profile.is_valid or abs(high[2] - low[2] - 4.5) > .0001:
        raise ValueError('MS813 锁舌轮廓或厚度与登记版本不符')

    def extrude(section, shift):
        def wire(contour):
            return bd.Wire.make_polygon([(x + u, -end + shift(u), z + v) for u, v in list(contour.coords)[:-1]])

        face = bd.Face(wire(section.exterior), [wire(loop) for loop in section.interiors])
        return bd.Solid.extrude(face, (0, high[2] - low[2], 0))

    if not work_offset:
        return extrude(profile, lambda u: 0)

    def span(start, stop):
        return profile.intersection(plane_box(start, low[1] - 1, stop, high[1] + 1))

    # The contact end moves axially. Keep the shaft and fastener seat at their original depth.
    tip = extrude(span(low[0] - 1, MS813_TIP_START), lambda u: work_offset)
    ramp = extrude(span(MS813_TIP_START, MS813_ROOT_START),
                   lambda u: work_offset * (MS813_ROOT_START - u) / (MS813_ROOT_START - MS813_TIP_START))
    root = extrude(span(MS813_ROOT_START, high[0] + 1), lambda u: 0)
    return tip.fuse(ramp, root)


def volume(a, b):
    return sum(overlap_volume(left, right) for left in a.solids() for right in b.solids())


def ms813(p, parts, shapes, asset, x, z):
    size_x, size_z, center = right_hole_size(shapes['door_right'])
    if max(abs(size_x - 22), abs(size_z - 22), abs(center.X - x), abs(center.Z - z)) > .001:
        raise ValueError('试装右门孔的尺寸或位置与批准值不符')
    if not all(shapes['door_right'].is_inside((x, 1, z + d)) for d in (-30, 30)):
        raise ValueError('原来的上下异形孔仍在试装门板上')
    cam = cam_solid(asset, x, z)
    released = cam.rotate(bd.Axis((x, 0, z), (0, 1, 0)), 90)
    left = shapes['door']
    locked_overlap, released_overlap = volume(cam, left), volume(released, left)
    interference = cam & left if locked_overlap > .001 else None
    projected = x - cam.bounding_box().min.X
    hardware = asset_parts(asset, x, z, 0, skip_cam=True)
    cam_part = measure_mesh(trial_part('trial-cam', 'MS813 锁舌', CAM_COLOR, cam_pivot=[x, z]), cam)
    hardware.append(cam_part)
    cropped = []
    view = box(x - 70, -1, z - 64, 137, 42, 128)
    for key in ('door', 'door_right'):
        part = next(item for item in parts if item['id'] == key)
        cutaway = shapes[key] & view
        cropped.append(measure_mesh(dict(part, id='trial-section-' + key), cutaway))
    note = dict(lock='MS813', height=800, datum=[x, 0, z], hole=[round(size_x, 4), round(size_z, 4)],
                cam_length=round(projected, 3), projected_past_edge=round(projected - 35, 3),
                engaged_volume=round(locked_overlap, 4), released_volume=round(released_overlap, 4),
                interference_depth=round(interference.bounding_box().size.Y, 3) if interference else 0,
                cam_depth=list(map(lambda pt: round(pt.Y, 3), (cam.bounding_box().min, cam.bounding_box().max))),
                result='锁舌与左门搭边干涉' if locked_overlap > .001 else '咬合待用实物确认',
                pending=['按实物核对锁舌进深、压板和挂接余量'])
    return hardware, cropped, note


def trial_guide(x, y, z):
    return box(x - 14, 2, z - 7, 28, y + 11 - 2, 14).cut(
        cylinder((x, y, z - 8), (x, y, z + 8), 5.5))


def trial_keeper(x, y):
    base = box(x - 14, 24, 1.5, 28, 20, 2)
    legs = [box(x + offset, 24, 3.5, 3, 20, 21.5) for offset in (-14, 11)]
    bridge = box(x - 14, 23, 25, 28, 19, 3).cut(cylinder((x, y, 24), (x, y, 29), 5.5))
    return base.fuse(*legs, bridge)


def trial_rod(x, y, z, z_tip):
    # Bent connector envelope links the central drive to the offset guide axis.
    start = (x, 15, z)
    bend = (x, y, z - 20)
    end = (x, y, z_tip)
    middle = bd.Solid.make_sphere(3.5, bd.Plane(origin=bend))
    return cylinder(start, bend, 3.5).fuse(middle, cylinder(bend, end, 3.5))


def bounds_gap(a, b):
    return math.sqrt(sum(max(alo - bhi, blo - ahi, 0) ** 2 for alo, ahi, blo, bhi in zip(a.min, a.max, b.min, b.max)))


def sweep_right(p, moving, fixed):
    hinge_x, hinge_y, _ = hinge_point(p)
    pivot_x = p['width'] - hinge_x
    axis = bd.Axis((pivot_x, hinge_y, 0), (0, 0, 1))
    body = [(ident, solid, solid.bounding_box()) for ident, solid in fixed.items()]
    smallest = None
    collisions = []
    for angle in range(91):
        for ident, solid in moving.items():
            posed = solid.rotate(axis, angle)
            bounds = posed.bounding_box()
            for other, obstacle, obstacle_bounds in body:
                gap = bounds_gap(bounds, obstacle_bounds)
                if gap < .001:
                    common = volume(posed, obstacle)
                    if common > .001:
                        collisions.append(dict(angle=angle, part=ident, obstacle=other, volume=round(common, 4)))
                        continue
                if smallest is not None and gap >= smallest['gap']:
                    continue
                clearance = closest_points(posed, obstacle).distance
                point = dict(angle=angle, part=ident, obstacle=other, gap=clearance)
                if smallest is None or clearance < smallest['gap']:
                    smallest = point
    boxes = [solid.bounding_box() for solid in moving.values()]
    radius = max(math.hypot(x - pivot_x, y - hinge_y) for bounds in boxes
                 for x in (bounds.min.X, bounds.max.X) for y in (bounds.min.Y, bounds.max.Y))
    # Every intermediate pose is at most half a degree from a checked pose.
    lower_bound = smallest['gap'] - 2 * radius * math.sin(math.radians(.25)) if not collisions else 0
    return dict(samples=91, angle_max=90, collisions=collisions, minimum=smallest,
                between_samples_bound=round(max(0, lower_bound), 3))


def check_ms813_pull(p, cam, left, x):
    hinge_x, hinge_y, _ = hinge_point(p)
    pivot = p['width'] - hinge_x
    axis = bd.Axis((pivot, hinge_y, 0), (0, 0, 1))
    limit = .2
    overlap = volume(cam.rotate(axis, limit), left)
    if overlap < .01:
        raise ValueError('拉门时锁舌未形成有效限位')
    free, contact = 0, limit
    for _ in range(18):
        angle = (free + contact) / 2
        if closest_points(cam.rotate(axis, angle), left).distance > .00001:
            free = angle
        else:
            contact = angle
    contact_gap = closest_points(cam.rotate(axis, free), left).distance
    return dict(pull_angle=free, pull_travel=round((pivot - x) * math.sin(math.radians(free)), 3),
                pull_gap=round(contact_gap, 6), pull_stop_probe=limit, pull_probe_overlap=round(overlap, 4))


def make_ms813_offset(raw, baseline_folder, target):
    """Replace one mesh in the recorded 800 mm snapshot and measure the posed solids."""
    report = read(baseline_folder / 'report.json')
    source = next(case for case in report['cases'] if case['lock'] == 'MS813')
    mesh_path = baseline_folder / '800.json'
    if hashlib.sha256(mesh_path.read_bytes()).hexdigest() != source['mesh_sha256']:
        raise ValueError('800 mm 试装首版校验失败')
    mesh = read(mesh_path)
    p = validate(dict(raw, height=800))
    if p != mesh['parameters'] or source['hole'] != [22, 22]:
        raise ValueError('当前参数与 800 mm 试装首版不一致')
    _, x, z = right_datum(p)
    fixed = ('door', 'top', 'bottom', 'wrap', 'mount')
    near = ('door_right', 'brace_right_right', 'brace_left_right')
    with patch.object(native, 'lock_profiles', square_profiles):
        parts = build_parts(p, only=set(fixed + near))
    shapes = {part['id']: part['shape'] for part in parts}
    w, h, center = right_hole_size(shapes['door_right'])
    if max(abs(w - 22), abs(h - 22), abs(center.X - x), abs(center.Z - z)) > .001:
        raise ValueError('800 mm 方孔偏离试装基准')

    asset = read(EXCHANGE / 'catalog' / 'meshes' / 'jn-ms813-zinc-v1.json')
    old_cam = cam_solid(asset, x, z)
    cam = cam_solid(asset, x, z, MS813_WORK_OFFSET)
    root = box(x - 12, 20, z - 11, 22, 8, 22)
    before, after = old_cam & root, cam & root
    if (len(cam.solids()) != 1 or not cam.is_valid or abs(cam.volume - old_cam.volume) > .001 or
            abs(before.volume - volume(before, after)) > .001 or abs(after.volume - before.volume) > .001):
        raise ValueError('调整后的锁舌实体或固定端与试装基准不符')

    tip = cam & box(x - 45, 20, z - 11, 45 + MS813_TIP_START, 8, 22)
    old_tip = old_cam & box(x - 45, 20, z - 11, 45 + MS813_TIP_START, 8, 22)
    work_offset = tip.bounding_box().min.Y - old_tip.bounding_box().min.Y
    left = shapes['door']
    # The work end clears along Y. The ramp and root stay outside the lip along X
    # throughout rotation because their full radius is below the seam distance.
    box_cam = cam.bounding_box()
    max_half_width = max(abs(box_cam.min.Z - z), abs(box_cam.max.Z - z))
    root_radius = math.hypot(max(-MS813_TIP_START, box_cam.max.X - x), max_half_width)
    left_bounds = left.bounding_box()
    key_bound = min(tip.bounding_box().min.Y - left_bounds.max.Y, x - root_radius - left_bounds.max.X)
    if abs(work_offset - 1.0) > .001 or abs(key_bound - .5) > .001:
        raise ValueError('锁舌工作面偏距或旋转净距与验收值不符')
    if any(box_cam.min.Y - shapes[key].bounding_box().max.Y <= 0 for key in near):
        raise ValueError('锁舌与本门折边或加强件需复核')
    axis = bd.Axis((x, 0, z), (0, 1, 0))
    poses = [cam.rotate(axis, angle) for angle in range(91)]
    key_minimum = min(closest_points(part, left).distance for part in poses)
    if abs(key_minimum - .5) > .001:
        raise ValueError('解锁行程最小净距与验收值不符')
    released = poses[-1]
    motion = sweep_right(p, {'trial-cam': released}, {name: shapes[name] for name in fixed})
    if motion['collisions'] or motion['between_samples_bound'] <= 0:
        raise ValueError('解锁后的开关门轨迹存在待核对的干涉')
    pull = check_ms813_pull(p, cam, left, x)

    cam_data = measure_mesh(trial_part('trial-cam', 'MS813 锁舌 · 进深 +1.0 mm', CAM_COLOR, cam_pivot=[x, z]), cam)
    baseline_parts = mesh['parts']
    if sum(part['id'] == 'trial-cam' for part in baseline_parts) != 1:
        raise ValueError('试装首版缺少原锁舌')
    mesh.update(model='AE-202 MS813 锁舌进深核对',
                parts=[cam_data if part['id'] == 'trial-cam' else part for part in baseline_parts])
    write(target / '800.json', mesh)
    return dict(source, baseline_mesh_sha256=source['mesh_sha256'], work_offset=round(work_offset, 3),
                engaged_volume=0, interference_depth=0, released_volume=0,
                cam_depth=[round(b.Y, 3) for b in (box_cam.min, box_cam.max)],
                work_depth=[round(b.Y, 3) for b in (tip.bounding_box().min, tip.bounding_box().max)],
                key_minimum=round(key_minimum, 4), key_samples=len(poses), sweep=motion, **pull,
                result='拉门可限位 · 锁舌运动无干涉',
                pending=['备件固定端、实物锁闭回差与密封压紧待核对'])


def ms821(p, parts, shapes, asset, x, z):
    y, stroke = 29, 15
    lower = trial_rod(x, y, z - 33, 20)
    guide = trial_guide(x, y, 66)
    keeper = trial_keeper(x, y)
    mirror = bd.Plane(origin=(0, 0, z))
    lower_nodes = dict(rod=lower, guide=guide, keeper=keeper)
    moving, fixed = {}, {key: shapes[key] for key in ('door', 'top', 'bottom', 'wrap', 'mount')}
    hardware = asset_parts(asset, x, z, 58.5)
    for name, shape in lower_nodes.items():
        label, color = {'rod': ('锁杆', ROD_COLOR), 'guide': ('导向座', GUIDE_COLOR),
                        'keeper': ('扣座', KEEPER_COLOR)}[name]
        for suffix, text, component in [('lower', '下', shape), ('upper', '上', shape.mirror(mirror))]:
            ident = f'{name}-{suffix}'
            host = 'body' if name == 'keeper' else 'door_right'
            retraction = (stroke if suffix == 'lower' else -stroke) if name == 'rod' else 0
            data = trial_part(ident, text + label + ' · 试装', color, host, retraction=retraction)
            hardware.append(measure_mesh(data, component))
            if name == 'keeper':
                fixed[ident] = component
            else:
                moving[ident] = component.translate((0, 0, retraction)) if retraction else component
    for key, panel in (('keeper-lower', 'bottom'), ('keeper-upper', 'top')):
        if volume(fixed[key], shapes[panel]) > .001 or closest_points(fixed[key], shapes[panel]).distance > .001:
            raise ValueError('扣座试装体须贴合顶板或底板内侧')
    # Guides and the temporary rod envelopes are checked over their closed-door retract stroke.
    closed = []
    host = [(key, shapes[key]) for key in ('door_right', 'brace_right_right', 'brace_left_right')]
    for sign, rod, guide_part, keeper_part in [(1, lower, guide, keeper),
                                                (-1, lower.mirror(mirror), guide.mirror(mirror), keeper.mirror(mirror))]:
        for name, part in host:
            common = volume(guide_part, part)
            if common > .001:
                closed.append(dict(position=0, part='guide', obstacle=name, side=sign, volume=round(common, 4)))
        for travel in range(stroke + 1):
            positioned = rod.translate((0, 0, travel * sign))
            for name, fit in [('guide', guide_part), ('keeper', keeper_part), *host]:
                if bounds_gap(positioned.bounding_box(), fit.bounding_box()) > .001:
                    continue
                common = volume(positioned, fit)
                if common > .001:
                    closed.append(dict(position=travel, part=name, side=sign, volume=round(common, 4)))
    motion = sweep_right(p, moving, fixed)
    locked_entry = keeper.bounding_box().max.Z - lower.bounding_box().min.Z
    release_gap = moving['rod-lower'].bounding_box().min.Z - keeper.bounding_box().max.Z
    source_plate = next(item for item in asset['parts'] if item['name'].startswith('H_后安装板_'))
    lo, hi = source_plate['bounds']
    rear_plate_envelope = box(x + lo[0], -hi[2], z + lo[1] - 58.5,
                              hi[0] - lo[0], hi[2] - lo[2], hi[1] - lo[1])
    panel_overlap = volume(rear_plate_envelope, shapes['door_right'])
    note = dict(lock='MS821', height=801, datum=[x, 0, z], rod_axis_y=y, stroke=stroke,
                guide_z=[66, p['height'] - 66], keeper_z=[[25, 28], [p['height'] - 28, p['height'] - 25]],
                insertion=round(locked_entry, 3), release_gap=round(release_gap, 3), retraction_collisions=closed,
                sweep=motion, panel_overlap=round(panel_overlap, 3),
                result='试装布置存在运动干涉' if closed or motion['collisions'] else '暂定杆件在抽样角度未见干涉',
                pending=['上下杆有效长度及采购编码待核对', '右门锁体孔型及中间锁舌待核对', '导向座与扣座固定方式待实物核对'])
    return hardware, [], note


def generate(raw, height, target):
    p = validate(dict(raw, height=height))
    face, x, z = right_datum(p)
    if face['thickness'] != 2 or p['configuration']['templateId'] != 'AE-DOUBLE-02':
        raise ValueError('试装基准须为 AE-202 原图版 2 mm 双门')
    if height == 800:
        with patch.object(native, 'lock_profiles', square_profiles):
            built = build_parts(p)
    else:
        built = build_parts(p)
    shapes = {part['id']: part['shape'] for part in built}
    metadata = [{key: value for key, value in part.items() if key != 'shape'} for part in built]
    scheme, model_key = ASSETS[height]
    asset = read(EXCHANGE / 'catalog' / 'meshes' / (model_key + '.json'))
    if asset['units'] != 'mm':
        raise ValueError('锁具源网格须使用毫米')
    checks = ms813 if height == 800 else ms821
    hardware, inspection, report = checks(p, metadata, shapes, asset, x, z)
    parts = [measure_mesh(part, shapes[part['id']]) for part in metadata] + hardware
    mesh = dict(model=f'AE-202 {scheme} 右门试装', dimensions={k: p[k] for k in ('width', 'height', 'depth')},
                parameters=p, hinge=hinge_point(p), mountBack=assumption(p, 'mountBack'),
                faces=face_specs(p), parts=parts, lockInspection=inspection)
    write(target / f'{height}.json', mesh)
    return report


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument('basis', type=Path, help='AE-202 原工况的现有 CAD 请求文件')
    cli.add_argument('--ms813-offset', action='store_true', help='从 800 mm 首版派生锁舌进深加 1 mm 的试装')
    options = cli.parse_args()
    raw = copy.deepcopy(read(options.basis)['parameters'])
    if (raw['width'], raw['depth']) != (1000, 300) or raw.get('holes') or raw.get('accessories'):
        raise ValueError('请使用无追加改造的 AE-202 原结构基准')

    def source_facts():
        return {name: hashlib.sha256((ENGINE / 'source' / name).read_bytes()).hexdigest() for name in SOURCES}

    if source_facts() != SOURCES:
        raise ValueError('原图与 AE-202 试装依据不一致')
    baseline = EXCHANGE / 'ae202-lock-trials'
    target = baseline / 'ms813-offset' if options.ms813_offset else baseline
    target.mkdir(parents=True, exist_ok=True)
    records = []
    for height in (800,) if options.ms813_offset else ASSETS:
        result = make_ms813_offset(raw, baseline, target) if options.ms813_offset else generate(raw, height, target)
        mesh = target / f'{height}.json'
        record = dict(result, mesh_sha256=hashlib.sha256(mesh.read_bytes()).hexdigest())
        records.append(record)
        print(json.dumps(record, ensure_ascii=False), flush=True)
    if source_facts() != SOURCES:
        raise ValueError('完成后原图的字节核对失败')
    write(target / 'report.json', dict(sources=SOURCES, cases=records))


if __name__ == '__main__':
    main()
