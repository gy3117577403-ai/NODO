"""Check AE-202 inner and outer main faces against an independent cut area."""
import json
import math
import sys
from pathlib import Path

from coating_geometry import ENGINE_SRC, native_faces


def verify(source_path):
    sys.path.insert(0, str(ENGINE_SRC))
    from geometry import build_parts
    from parameters import face_specs

    model = json.loads(source_path.read_text('utf-8'))
    assert model['dimensions'] == {'width': 1000, 'depth': 300, 'height': 700}
    p = model['parameters']
    assert not p['holes'] and not p.get('accessories')
    part_id = 'door_right'

    def side_areas(parameters):
        part, = build_parts(parameters, only={part_id})
        planes = [plane for plane in face_specs(parameters) if plane['part'] == part_id]
        faces = native_faces(part, planes)
        areas = {key: sum(area for _sort, _face, side, _plane, area, _view in faces if side == key)
                 for key in ('outer', 'inner', 'other')}
        assert math.isclose(sum(areas.values()), part['shape'].area, abs_tol=1e-4)
        return areas

    original = side_areas(p)
    assert math.isclose(original['outer'], 336666.25, abs_tol=.01)
    assert math.isclose(original['inner'], 336666.25, abs_tol=.01)
    hole = dict(id='H_COATING', face=part_id, type='circle', u=120, v=185, diameter=18, anchor='start', anchorV='start')
    changed = side_areas({**p, 'holes': [hole]})
    expected = math.pi * 9 ** 2
    outer_delta = original['outer'] - changed['outer']
    inner_delta = original['inner'] - changed['inner']
    assert math.isclose(outer_delta, expected, abs_tol=1e-5)
    assert math.isclose(inner_delta, expected, abs_tol=1e-5)
    # The costing scope can add the bore wall as a separate face.
    wall = changed['other'] - original['other']
    assert math.isclose(wall, math.pi * 18 * 2, abs_tol=1e-5)
    return dict(outer_area_mm2=original['outer'], inner_area_mm2=original['inner'],
                outer_cut_mm2=outer_delta, inner_cut_mm2=inner_delta, bore_wall_mm2=wall)


if __name__ == '__main__':
    print(json.dumps(verify(Path(sys.argv[1])), ensure_ascii=False))
