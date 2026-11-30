"""Prepare private accessory previews from the pinned CAD and Blender sources."""
import argparse
import hashlib
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from urllib.parse import quote
from urllib.request import ProxyHandler, build_opener

from worker import ENGINE, EXCHANGE, HARDWARE, install_assets, publish, read
from catalog_thumbnail import write_thumbnail


SAMPLE = {'width': 420, 'height': 340, 'depth': 235}
PREVIEW_KEY = re.compile(r'[a-z0-9][a-z0-9_-]{0,100}-v[1-9][0-9]*')
CATEGORIES = {'locks': '锁具与门控', 'hinges': '铰链与连接', 'bases': '底座与支撑',
              'protection': '防护与通风', 'mounting': '安装与固定', 'fasteners': '密封与紧固'}
JINGNENG_MANIFEST = Path(__file__).with_name('jingneng_ae202_catalog.json')
JINGNENG_ATTACHMENTS = Path(__file__).with_name('jingneng_attachment_catalog.json')


def generate(work, source, *mode):
    output = work / 'preview.json'
    subprocess.run([sys.executable, str(ENGINE / 'src' / 'accessory_io.py'), str(source), str(output), *mode],
                   cwd=work, check=True, timeout=120)
    return read(output)


def builtin_preview(definition, work):
    if definition['kind'] == 'step':
        asset = 'library/' + definition['assetHash'] + '.step'
        install_assets(work, {'accessories': [{'definition': {**definition, 'assetPath': asset}}]})
        return generate(work, work / asset)['preview']
    model = {**definition, 'status': 'pending', 'holes': []}
    if model['kind'] == 'lock':
        model['holes'] = [dict(type='circle', u=0, v=0, diameter=model['diameter'])]
    params = dict(**SAMPLE, revision='V00', configuration={'kind': 'single', 'version': 2,
                  'seam': 5, 'templateId': 'AE-SINGLE-02'}, holes=[], materials={}, thickness={},
                  accessories=[dict(id='apreview', definition=model, face=model['face'], u=0, v=0,
                                    rotation=0, anchor='center', anchorV='center', side='outside',
                                    **{key: model[key] for key in ('thickness', 'height', 'overhang')})])
    source = work / 'preview-input.json'
    publish(source, params)
    return generate(work, source, '--accessory')


def store(meshes, model, mesh):
    key = f"{model['id']}-v{model['version']}"
    if not PREVIEW_KEY.fullmatch(key):
        raise ValueError('附件型号预览编号不符合格式')
    needs_solids = model['kind'] != 'mesh'
    if not mesh['parts'] or not all(part['valid'] and (part['solids'] or not needs_solids) for part in mesh['parts']):
        raise ValueError(f"{model['code']} 缺少有效模型预览")
    write_thumbnail(meshes.parent / 'thumbnails' / (key + '.png'), mesh)
    publish(meshes / (key + '.json'), {**mesh, 'model': model['name'], 'faces': [], 'parameters': {}})


def stage_pending(desktop, work, meshes):
    entries = []
    for item in read(desktop / 'index.json'):
        if item.get('archived') or item.get('kind') != 'step':
            continue
        digest = item['assetId']
        if not re.fullmatch(r'[a-f0-9]{64}', digest):
            raise ValueError('京能附件原文件摘要格式无效')
        source = desktop / (digest + '.step')
        if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
            raise ValueError(f"{item['code']} STEP 与桌面库索引的摘要不同")
        model = {key: item[key] for key in ('id', 'code', 'name', 'version', 'kind', 'source', 'rules') if key in item}
        model.update(assetHash=digest, categoryName=CATEGORIES.get(item.get('category'), '其他附件'))
        store(meshes, model, generate(work, source)['preview'])
        entries.append(model)
    return entries


def pinned_source(catalog, manifest, item):
    root = catalog / 'sources' / manifest['commit']
    root.mkdir(parents=True, exist_ok=True)
    source = root / (item['sha256'] + Path(item['path']).suffix.lower())
    if source.is_file():
        data = source.read_bytes()
    else:
        url = f"https://media.githubusercontent.com/media/{manifest['repository']}/{manifest['commit']}/"
        opener = build_opener(ProxyHandler({}))
        with opener.open(url + quote(item['path'], safe='/'), timeout=30) as response:
            data = response.read(item['size'] + 1)
    if len(data) != item['size'] or hashlib.sha256(data).hexdigest() != item['sha256']:
        raise ValueError(f"{item['path']} 与京能源文件的大小或摘要不符")
    if not source.exists():
        source.write_bytes(data)
    return source


def preview_span(mesh):
    vertices = [point for part in mesh['parts'] for point in part['vertices']]
    span = [round(max(axis) - min(axis), 3) for axis in zip(*vertices, strict=True)]
    if len(span) != 3 or not all(value > 0 for value in span):
        raise ValueError('源模型没有可核对的三维外廓')
    return span


def stage_jingneng(catalog, work, blender, manifest):
    for item in manifest.get('nativeFiles', []):
        pinned_source(catalog, manifest, item)
    sources = []
    for item in manifest['models']:
        source = pinned_source(catalog, manifest, item)
        if item.get('previewAsset'):
            source = pinned_source(catalog, manifest, item['previewAsset'])
        sources.append((item, source))
    jobs = {item['id']: dict(source=str(source), output=str(work / (item['id'] + '.json')),
                            triangle_limit=item.get('previewTriangleLimit'))
            for item, source in sources if item['kind'] == 'mesh' or item.get('previewAsset')}
    batch = work / 'blender_jobs.json'
    publish(batch, list(jobs.values()))
    subprocess.run([str(blender.resolve()), '--background', '--factory-startup', '--disable-autoexec',
                    '--python-exit-code', '1', '--python', str(Path(__file__).with_name('blender_catalog_mesh.py')),
                    '--', str(batch)], check=True, timeout=max(120, len(jobs) * 45))
    meshes = work / 'meshes'
    meshes.mkdir()
    models = []
    preview_cache = {}
    source_counts = Counter(source for _, source in sources)
    for item, source in sources:
        print(f"读取附件 {item['code']} ({len(models) + 1}/{len(sources)})", flush=True)
        from_blender = item['id'] in jobs
        mesh_only = from_blender or item.get('surfacePreview')
        if source in preview_cache:
            mesh = preview_cache[source]
        else:
            if from_blender:
                mesh = read(Path(jobs[item['id']]['output']))
            elif item.get('surfacePreview'):
                from catalog_surface_preview import surface_preview
                mesh = surface_preview(source)
            else:
                mesh = generate(work, source)['preview']
            if source_counts[source] > 1:
                preview_cache[source] = mesh
        source_counts[source] -= 1
        if not source_counts[source]:
            preview_cache.pop(source, None)
        span = preview_span(mesh)
        if mesh_only:
            width, depth, height = span
            mesh.update(key=source.stem, dimensions=dict(width=width, depth=depth, height=height),
                        hinge=[0, 0, 0], mountBack=0)
        source_bounds = mesh.get('sourceBoundsMm')
        source_span = [round(hi - lo, 3) for lo, hi in zip(*source_bounds, strict=True)] if source_bounds else span
        dimensions = ' × '.join(f'{value:g}' for value in source_span)
        source_asset = {key: manifest[key] for key in ('repository', 'commit')}
        source_asset.update({key: item[key] for key in ('path', 'sha256', 'size')})
        model = {key: item[key] for key in ('id', 'code', 'name', 'version', 'kind', 'categoryName')}
        evidence = f'源模型外廓（X × Y × Z）为 {dimensions} mm，安装规格待工程核对。'
        model.update(source=f"京能 · {manifest['commit'][:7]}", sourceAsset=source_asset, previewBoundsMm=span,
                     rules={'evidence': evidence + item.get('reviewNote', '')})
        for field in ('catalogSpecification', 'aliases'):
            if field in item:
                model[field] = item[field]
        if item.get('previewAsset'):
            model['previewAsset'] = dict(item['previewAsset'], repository=manifest['repository'], commit=manifest['commit'])
        if mesh_only:
            model['kind'] = 'mesh'
        if model['kind'] == 'step':
            model['assetHash'] = item['sha256']
        if 'auxiliary' in item:
            model['auxiliary'] = item['auxiliary']
        store(meshes, model, mesh)
        models.append(model)
    return models


def pending_models(catalog):
    index = catalog / 'pending.json'
    return read(index)['models'] if index.is_file() else []


def publish_jingneng(catalog, work, models):
    current = {(item['code'], item['version']): item for item in pending_models(catalog)}
    for model in models:
        key = model['code'], model['version']
        if key in current and current[key] != model:
            raise ValueError(f'{key[0]} 的同版登记与当前源文件不同，请登记新版本')
        current[key] = model
    publish_previews(catalog, work)
    publish(catalog / 'pending.json', {'models': list(current.values())})


def publish_previews(catalog, work):
    for kind in ('meshes', 'thumbnails'):
        destination = catalog / kind
        destination.mkdir(exist_ok=True)
        for source in (work / kind).iterdir():
            source.replace(destination / source.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--desktop-library', type=Path, help='京能桌面版附件库索引和 STEP 所在目录')
    mode.add_argument('--thumbnails-only', action='store_true', help='只从已有附件网格生成缩略图')
    mode.add_argument('--jingneng-ae202', action='store_true', help='准备京能全套辅材及固定底座预览')
    mode.add_argument('--jingneng-attachments', action='store_true', help='准备京能附件价格库源模型预览')
    parser.add_argument('--blender', type=Path, help='京能辅材预览所用的 Blender 可执行文件')
    args = parser.parse_args()
    catalog = EXCHANGE / 'catalog'
    meshes = catalog / 'meshes'
    meshes.mkdir(parents=True, exist_ok=True)
    if args.jingneng_ae202 or args.jingneng_attachments:
        if not args.blender or not args.blender.is_file():
            parser.error('准备京能预览需要通过 --blender 指定 Blender 可执行文件')
        manifest = read(JINGNENG_ATTACHMENTS if args.jingneng_attachments else JINGNENG_MANIFEST)
        with tempfile.TemporaryDirectory(prefix='.jingneng-preview-', dir=catalog) as temporary:
            work = Path(temporary)
            models = stage_jingneng(catalog, work, args.blender, manifest)
            if args.jingneng_attachments:
                prepared = {key: manifest[key] for key in ('repository', 'commit', 'excluded')}
                publish_previews(catalog, work)
                publish(catalog / 'jingneng-attachments.json', dict(prepared, models=models))
            else:
                publish_jingneng(catalog, work, models)
        print(f'已准备 {len(models)} 个京能型号预览及原件校验记录。')
        return
    if args.thumbnails_only:
        sources = sorted(source for source in meshes.glob('*.json') if PREVIEW_KEY.fullmatch(source.stem))
        if not sources:
            raise FileNotFoundError('缺少可生成缩略图的附件网格')
        for source in sources:
            write_thumbnail(catalog / 'thumbnails' / (source.stem + '.png'), read(source))
        print(f'已从已有 CAD 网格生成 {len(sources)} 张附件缩略图。')
        return
    builtins = read(HARDWARE.parent / 'library.json')
    with tempfile.TemporaryDirectory(prefix='nodo-catalog-') as temporary:
        work = Path(temporary)
        for code, definition in builtins.items():
            model = {**definition, 'code': code}
            store(meshes, model, builtin_preview(model, work))
        pending = stage_pending(args.desktop_library.resolve(), work, meshes)
    vendor = [entry for entry in pending_models(catalog) if entry.get('sourceAsset')]
    publish(catalog / 'pending.json', {'models': pending + vendor})
    print(f'附件模型预览已准备：{len(builtins)} 个内置型号，{len(pending)} 个待工程核对型号。')


if __name__ == '__main__':
    main()
