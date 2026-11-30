"""Render a preview from the source faces of a reference STEP with degenerate surfaces."""
from cadgen import build123d as bd
from OCP.BRep import BRep_Tool
from OCP.TopAbs import TopAbs_Orientation
from OCP.TopLoc import TopLoc_Location


def surface_preview(path):
    shape = bd.import_step(path)
    faces = shape.faces()
    surface = sum(abs(face.area) for face in faces)
    if surface <= 0:
        raise ValueError('参考 STEP 缺少三维曲面。')
    shape.mesh(.15, .2)
    vertices, triangles = [], []
    missing_surface = 0
    for face in faces:
        location = TopLoc_Location()
        mesh = BRep_Tool.Triangulation_s(face.wrapped, location)
        if mesh is None or not mesh.NbTriangles():
            missing_surface += abs(face.area)
            continue
        transform = location.Transformation()
        reverse = face.wrapped.Orientation() == TopAbs_Orientation.TopAbs_REVERSED
        offset = len(vertices) - 1
        for i in range(1, mesh.NbNodes() + 1):
            point = mesh.Node(i).Transformed(transform)
            vertices.append([point.X(), point.Y(), point.Z()])
        for triangle in mesh.Triangles():
            order = (1, 3, 2) if reverse else (1, 2, 3)
            triangles.append([triangle.Value(i) + offset for i in order])
    if not triangles or missing_surface / surface > .0001:
        raise ValueError('参考 STEP 有明显无法预览的曲面。')
    shape_bounds = shape.bounding_box()
    axes = list(zip(*vertices, strict=True))
    lower, upper = [min(axis) for axis in axes], [max(axis) for axis in axes]
    size = [high - low for low, high in zip(lower, upper, strict=True)]
    if any(abs(mesh_axis - actual_axis) > .3 for mesh_axis, actual_axis in zip(size, shape_bounds.size, strict=True)):
        raise ValueError('参考 STEP 预览外廓与原件不符。')
    return dict(units='mm', parts=[
        dict(id='source', name='原 STEP 曲面', code='', valid=True, solids=0,
             group='body', explode=[0, 0, 0], thickness=None, bounds=[lower, upper], size=size,
             vertices=vertices, triangles=triangles, color=[.5, .6, .7]),
    ])
