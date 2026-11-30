"""Extract the visible preview meshes in a pinned Blender scene."""
import json
import re
import sys
from pathlib import Path

import bpy


def color(material):
    if not material:
        return [0.65, 0.68, 0.7]
    if material.node_tree:
        for node in material.node_tree.nodes:
            if node.type == 'BSDF_PRINCIPLED':
                return list(node.inputs['Base Color'].default_value[:3])
    return list(material.diffuse_color[:3])


def mesh_parts(mesh, obj, transform, scale):
    all_vertices = [[round(axis * scale, 6) for axis in transform @ vert.co] for vert in mesh.vertices]
    mirrored = transform.to_3x3().determinant() < 0
    groups = {}
    for triangle in mesh.loop_triangles:
        order = triangle.vertices[::-1] if mirrored else triangle.vertices
        groups.setdefault(triangle.material_index, []).append(list(order))
    for index, faces in groups.items():
        used = sorted({vertex for face in faces for vertex in face})
        indices = {original: offset for offset, original in enumerate(used)}
        vertices = [all_vertices[vertex] for vertex in used]
        axes = list(zip(*vertices, strict=True))
        lower = [min(axis) for axis in axes]
        upper = [max(axis) for axis in axes]
        material = mesh.materials[index] if index < len(mesh.materials) else None
        yield dict(name=obj.name, code='', valid=True, solids=0, group='body', explode=[0, 0, 0], thickness=None,
                   bounds=[lower, upper], size=[b - a for a, b in zip(lower, upper, strict=True)],
                   vertices=vertices, triangles=[[indices[v] for v in face] for face in faces], color=color(material))


def preview_limits(objects, graph, scale, triangle_limit):
    import numpy as np

    counts, bounds = [], []
    for obj in objects:
        evaluated = obj.evaluated_get(graph)
        mesh = evaluated.data
        mesh.calc_loop_triangles()
        counts.append(len(mesh.loop_triangles))
        if mesh.vertices:
            vertices = np.empty((len(mesh.vertices), 3), dtype=np.float32)
            mesh.vertices.foreach_get('co', vertices.ravel())
            transform = np.asarray(evaluated.matrix_world, dtype=float)
            vertices = vertices @ transform[:3, :3].T + transform[:3, 3]
            bounds.append((vertices.min(axis=0) * scale, vertices.max(axis=0) * scale))
    total = sum(counts)
    if total <= triangle_limit:
        return None
    for obj, count in zip(objects, counts, strict=True):
        ratio = min(1., max(128, triangle_limit * count / total) / max(count, 1))
        if ratio < 1.:
            modifier = obj.modifiers.new('Catalogue preview', 'DECIMATE')
            modifier.ratio = ratio
            modifier.use_collapse_triangulate = True
    bpy.context.view_layer.update()
    return [np.min([lo for lo, _ in bounds], axis=0).tolist(),
            np.max([hi for _, hi in bounds], axis=0).tolist()]


def export_mesh(source, triangle_limit=None):
    bpy.ops.wm.open_mainfile(filepath=source, load_ui=False, use_scripts=False)
    scene = bpy.context.scene
    if scene.unit_settings.system != 'METRIC':
        raise ValueError('预览源文件须声明公制单位')
    scale = 1000 * scene.unit_settings.scale_length
    graph = bpy.context.evaluated_depsgraph_get()
    objects = [obj for obj in sorted(scene.objects, key=lambda item: item.name)
               if obj.type == 'MESH' and not obj.hide_render and obj.visible_get()
               and not re.search(r'_不导出(?:\.\d+)?$', obj.name)]
    source_bounds = preview_limits(objects, graph, scale, triangle_limit) if triangle_limit else None
    if source_bounds:
        graph = bpy.context.evaluated_depsgraph_get()
    parts = []
    for obj in objects:
        evaluated = obj.evaluated_get(graph)
        mesh = evaluated.to_mesh()
        try:
            mesh.calc_loop_triangles()
            if not mesh.loop_triangles:
                continue
            for part in mesh_parts(mesh, obj, evaluated.matrix_world, scale):
                parts.append(dict(part, id=f'mesh-{len(parts)}'))
        finally:
            evaluated.to_mesh_clear()
    if not parts:
        raise ValueError('源文件没有可见的三维网格')
    result = {'units': 'mm', 'parts': parts}
    if source_bounds:
        lower = [min(part['bounds'][0][axis] for part in parts) for axis in range(3)]
        upper = [max(part['bounds'][1][axis] for part in parts) for axis in range(3)]
        if any(abs(actual - original) > max(.3, .003 * (hi - lo))
               for corner, source in zip((lower, upper), source_bounds, strict=True)
               for actual, original, lo, hi in zip(corner, source, *source_bounds, strict=True)):
            raise ValueError('轻量预览外廓同原模型不符')
        result['sourceBoundsMm'] = source_bounds
    return result


if __name__ == '__main__':
    for job in json.loads(Path(sys.argv[sys.argv.index('--') + 1]).read_text('utf-8')):
        Path(job['output']).write_text(json.dumps(export_mesh(job['source'], job.get('triangle_limit')), allow_nan=False,
                                                 ensure_ascii=False), 'utf-8')
