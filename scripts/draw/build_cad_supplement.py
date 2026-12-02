"""Build a NODO 1.01 CAD preview ZIP from the allowlisted local engineering resources."""

import argparse
import hashlib
import json
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from install_cad_supplement import digest


PROJECT = Path(__file__).resolve().parents[2]
DRAW = PROJECT / '.nodo-draw'
RELEASE_COMMIT = 'b79fa4109471724466014ab1e0492c86a760a846'
CADGEN = 'cadgen==0.7.26'
RELEASE_FILES = ('scripts/draw/worker.py', 'addons/nodo_draw/models/workbench.py', 'docker-compose.yml')
ENGINE_FILES = (
    'ae-cabinet/src/*.py', 'ae-cabinet/*.json', 'ae-cabinet/rules/*.json',
    'ae-cabinet/converted/*.dxf', 'ae-cabinet/vendor/freecad-library/fc-plate-t5/*.step',
    'ae-cabinet/vendor/freecad-library/ATTRIBUTION.md',
    'ae-cabinet/vendor/freecad-library/LICENSE-Assets.txt',
    'top-panel/core.py', 'top-panel/templates/*.dxf',
)
LAUNCHER = '''@echo off
setlocal
chcp 65001 >nul
"%~dp0payload\\python\\python.exe" -I -B -X utf8 "%~dp0install_cad_supplement.py" %*
if errorlevel 1 (
    if "%~1"=="" pause
    exit /b 1
)
'''
INSTRUCTIONS = '''# NODO 1.01 CAD 三维预览补充包

解压后双击「安装 CAD 补充包.cmd」。如弹出目录选择框，选择已安装的 NODO 1.01 项目根目录。
启动后进入「技术工作台 → 柜体设计」，可以修改 AE-101 或 AE-202 的尺寸并预览三维。
日后需要启动 CAD 时，可以再次双击原入口。已有试用库、配置和报价数据保留在原安装。

本包使用京能 0.57.3 工程资源和随包 Python 运行时。正式 DWG 出图单独配置已授权的工程资源和转换器。
这是本机验收用构建。京能工程脚本、转换后图纸及第三方依赖按各自许可确认下载范围。
'''


def runtime_inventory():
    code = (
        'import importlib.metadata as md,json,sys,sysconfig;'
        'print(json.dumps(dict(home=sys.base_prefix,python=sys.version.split()[0],'
        'site=sysconfig.get_paths()["purelib"],'
        'packages=sorted((d.metadata["Name"],d.version) for d in md.distributions()))))'
    )
    result = subprocess.check_output(
        ['uv', 'tool', 'run', '--offline', '--no-config', '--managed-python',
         '--python', '3.13', '--from', CADGEN, 'python', '-c', code], encoding='utf-8',
    )
    return json.loads(result)


def copy_runtime(payload, inventory):
    home = Path(inventory['home'])
    target = payload / 'python'
    target.mkdir()
    ignore = shutil.ignore_patterns('__pycache__', '*.pyc', 'site-packages', '_virtualenv.*')
    for directory in ('DLLs', 'Lib'):
        shutil.copytree(home / directory, target / directory, ignore=ignore)
    for name in ('python.exe', 'LICENSE.txt', *[path.name for path in home.glob('*.dll')]):
        shutil.copyfile(home / name, target / name)
    shutil.copytree(Path(inventory['site']), target / 'Lib' / 'site-packages', ignore=ignore)
    lock = ''.join(f'{name}=={version}\n' for name, version in inventory['packages'])
    (payload / 'requirements-lock.txt').write_text(lock, 'utf-8')


def copy_engine(payload):
    manifest = json.loads((DRAW / 'engine-manifest.json').read_text('utf-8'))
    chosen = {name: checksum for name, checksum in manifest.items()
              if any(PurePosixPath(name).match(pattern) for pattern in ENGINE_FILES)}
    required = {'ae-cabinet/src/accessory_io.py', 'top-panel/core.py', 'top-panel/templates/reference-flat.dxf'}
    if not required.issubset(chosen) or not any(name.startswith('ae-cabinet/converted/') for name in chosen):
        raise ValueError('缺少已核对的京能 0.57.3 柜体预览脚本或 DXF 模板。')
    for name, checksum in sorted(chosen.items()):
        source = DRAW / 'engineering' / name
        if digest(source) != checksum:
            raise ValueError(f'京能工程资源校验失败：{name}')
        destination = payload / 'engineering' / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    return len(chosen)


def build(destination):
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    inventory = runtime_inventory()
    print(f'准备 Python {inventory["python"]} 和 {len(inventory["packages"])} 个已锁定依赖。', flush=True)
    with tempfile.TemporaryDirectory(prefix='nodo-cad-build-', dir=destination.parent) as scratch:
        folder = Path(scratch) / 'NODO-1.01-CAD'
        payload = folder / 'payload'
        payload.mkdir(parents=True)
        engineering_count = copy_engine(payload)
        copy_runtime(payload, inventory)
        shutil.copyfile(PROJECT / 'scripts/draw/worker.py', payload / 'worker.py')
        shutil.copyfile(Path(__file__).with_name('install_cad_supplement.py'), folder / 'install_cad_supplement.py')
        (folder / '安装 CAD 补充包.cmd').write_text(LAUNCHER, encoding='ascii', newline='\r\n')
        (folder / '使用说明.md').write_text(INSTRUCTIONS, 'utf-8')

        release_hashes = {
            name: hashlib.sha256(subprocess.check_output(
                ['git', 'show', f'{RELEASE_COMMIT}:{name}'], cwd=PROJECT,
            ).replace(b'\r\n', b'\n')).hexdigest() for name in RELEASE_FILES
        }
        files = sorted(path for path in payload.rglob('*') if path.is_file())
        manifest = {
            'nodo_commit': RELEASE_COMMIT, 'engine_version': '0.57.3', 'python': inventory['python'],
            'release_files': release_hashes,
            'files': {path.relative_to(payload).as_posix(): digest(path) for path in files},
        }
        (folder / 'manifest.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + '\n', 'utf-8')
        print(f'压缩 {engineering_count} 个工程资源及运行环境。', flush=True)
        temporary_zip = Path(scratch) / destination.name
        with zipfile.ZipFile(temporary_zip, 'w', zipfile.ZIP_DEFLATED, compresslevel=2) as archive:
            for path in sorted(folder.rglob('*')):
                if path.is_file():
                    archive.write(path, path.relative_to(folder.parent).as_posix())
        temporary_zip.rename(destination)
    print(f'补充包 {destination}，SHA-256 {digest(destination)}', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    build(parser.parse_args().output.resolve())
