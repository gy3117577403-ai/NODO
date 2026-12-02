"""Install the CAD preview supplement alongside an existing NODO 1.01 checkout."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
from pathlib import Path, PurePosixPath
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


PACKAGE = Path(__file__).resolve().parent
INSTALL_NAME = 'cad-1.01'


def digest(path, normalize_lines=False):
    if normalize_lines:
        return hashlib.sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest()
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify_payload(folder, files):
    for name, expected in files.items():
        relative = PurePosixPath(name)
        if relative.is_absolute() or '..' in relative.parts or ':' in name or '\\' in name:
            raise ValueError(f'补充包文件路径无效：{name}')
        path = folder.joinpath(*relative.parts)
        if not path.is_file() or digest(path) != expected:
            raise ValueError(f'补充包文件缺失或校验失败：{name}')


def get_project(override):
    if override:
        return override.resolve(strict=True)
    for parent in PACKAGE.parents:
        if (parent / 'scripts' / 'nodo.ps1').is_file():
            return parent
    powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    command = """
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        Add-Type -AssemblyName System.Windows.Forms
        $folder = [Windows.Forms.FolderBrowserDialog]::new()
        $folder.Description = '请选择已安装的 NODO 1.01 项目目录'
        $folder.ShowNewFolderButton = $false
        if ($folder.ShowDialog() -eq [Windows.Forms.DialogResult]::OK) {
            [Console]::Write($folder.SelectedPath)
        }
    """
    output = subprocess.check_output(
        [str(powershell), '-NoProfile', '-STA', '-Command', command], encoding='utf-8',
    ).strip()
    return Path(output).resolve(strict=True) if output else None


def install(project):
    manifest_path = PACKAGE / 'manifest.json'
    manifest = json.loads(manifest_path.read_text('utf-8'))
    for name, expected in manifest['release_files'].items():
        version_file = project / name
        if not version_file.is_file() or digest(version_file, normalize_lines=True) != expected:
            raise ValueError('请选择从 1.01 发布页解压并安装的 NODO 项目目录。')

    area = project / '.nodo-draw'
    area.mkdir(exist_ok=True)
    target = area / INSTALL_NAME
    if target.is_dir():
        installed_manifest = target / manifest_path.name
        if not installed_manifest.is_file() or digest(installed_manifest) != digest(manifest_path):
            raise ValueError('该目录已有另一版 CAD 补充包，请核对现有版本。')
        verify_payload(target, manifest['files'])
        return target

    with tempfile.TemporaryDirectory(prefix='.cad-1.01-install-', dir=area) as scratch:
        staging = Path(scratch) / INSTALL_NAME
        shutil.copytree(PACKAGE / 'payload', staging)
        verify_payload(staging, manifest['files'])
        shutil.copyfile(manifest_path, staging / manifest_path.name)
        staging.rename(target)
    return target


def observe_heartbeat(path):
    try:
        return float(json.loads(path.read_text('utf-8'))['time'])
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0


def start_worker(project, installed):
    area = project / '.nodo-draw'
    heartbeat = area / 'exchange' / 'worker.json'
    started = time.time()
    log_path = area / 'cad-preview.log'
    running = started - observe_heartbeat(heartbeat) < 10
    if running:
        # Confirm a new pulse before accepting a possibly stale heartbeat.
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if observe_heartbeat(heartbeat) >= started:
                return
            time.sleep(.25)
    with log_path.open('ab') as output:
        process = subprocess.Popen(
            [str(installed / 'python' / 'python.exe'), '-E', '-s', '-B', '-X', 'utf8',
             str(installed / 'worker.py')],
            cwd=project, stdout=output, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        if observe_heartbeat(heartbeat) >= started:
            return
        if process.poll() not in (None, 0):
            break
        time.sleep(.25)
    raise RuntimeError(f'CAD 服务未写入就绪心跳，启动日志在 {log_path}')


def open_workbench(project):
    port = 8079
    env_file = project / '.env'
    if env_file.is_file():
        settings = env_file.read_text(encoding='utf-8-sig').splitlines()
        for setting in settings:
            key, separator, value = setting.partition('=')
            if separator and key.strip() == 'NODO_HTTP_PORT':
                port = int(value.strip().strip('"\''))
                break
    if not 1 <= port <= 65535:
        raise ValueError('NODO 的本机端口无效。')
    address = f'http://127.0.0.1:{port}'
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(address + '/web/health', timeout=4):
            pass
    except (URLError, TimeoutError):
        print(f'CAD 已就绪。启动现有 NODO 后打开 {address}/odoo/technical-workbench。')
        return
    webbrowser.open(address + '/odoo/technical-workbench')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--target', type=Path)
    parser.add_argument('--no-open', action='store_true')
    options = parser.parse_args()
    try:
        project = get_project(options.target)
        if project is None:
            return 0
        print('正在核对并补装 NODO 1.01 的 CAD 文件…', flush=True)
        installed = install(project)
        start_worker(project, installed)
        print('CAD 预览服务已就绪。', flush=True)
        if not options.no_open:
            open_workbench(project)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f'CAD 补装失败：{error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
