"""Assemble the frozen S1 preview without copying worktrees or old environments."""
import argparse
import datetime
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
FROZEN_UI = {
    'app.js': 'd479e997b70ad42f9a2a3efdebd898bc80141fc4e3c43b7cc152d30c5c877b95',
    'index.html': 'd99b439f0dbcb3f0a92f8b96f0cef3a6b4c4a73a39c4bbf1b792344dc0766b77',
    'style.css': '029b0cd4ed571c5be620bfd9892f895b547e075812432a35b6455063fb46fc00',
}
CPYTHON = Path(os.environ.get('LOGISTICS_BASE_PYTHON') or (Path(sys.base_prefix) / 'python.exe'))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def copy_ruff_runtime(destination, dependencies):
    original = ROOT / '.venv' / 'Scripts' / 'ruff.exe'
    target = destination / '.venv' / 'Scripts' / 'ruff.exe'
    if target.exists():
        assert digest(target) == digest(original)
    else:
        shutil.copyfile(original, target)
    assert digest(target) == digest(original)
    dependencies['ruff']['executable'] = dict(source=str(original), sha256=digest(target),
                                             path='.venv/Scripts/ruff.exe')


def finalize(destination):
    manifest = json.loads((destination / 'manifest.json').read_text(encoding='utf-8-sig'))
    for name, record in manifest['files'].items():
        assert digest(destination / name) == record['sha256'], name
    verification = {}
    for suite in ['environment', 'ui']:
        result_path = sorted((destination / 'checks').glob(suite + '_*_result.json'))[-1]
        result = json.loads(result_path.read_text(encoding='utf-8-sig'))
        assert result['exit_code'] == 0 and not result['timed_out']
        assert result['timeout_seconds'] == 60 and Path(result['cwd']) == destination
        for name, expected in FROZEN_UI.items():
            assert result['source_sha256']['ui/' + name] == expected
        verification[suite] = dict(result=result_path.relative_to(destination).as_posix(),
                                   sha256=digest(result_path), elapsed_seconds=result['elapsed_seconds'],
                                   exit_code=0, timed_out=False, timeout_seconds=60)
    ui_reports = sorted((destination / 'checks' / 'ui_runs').glob('*/ui_result.json'))
    ui = json.loads(ui_reports[-1].read_text(encoding='utf-8-sig'))
    assert len(ui['checks']) == 9 and all(item['status'] == '已通过' for item in ui['checks'])
    assert ui['page_errors'] == [] and '启动场地绘制.cmd' in ' '.join(ui['server_command'])
    assert Path(ui['saved_fixture']).is_relative_to(destination / 'projects')
    assert Path(ui['saved_fixture']).is_file()
    verification['ui']['details'] = ui_reports[-1].relative_to(destination).as_posix()
    verification['ui']['origin'] = ui['origin']
    verification['ui']['screenshots'] = ui['screenshots']
    port = int(ui['origin'].rsplit(':', 1)[1])
    try:
        connection = socket.create_connection(('127.0.0.1', port), timeout=1)
    except OSError:
        verification['server_stopped'] = True
    else:
        connection.close()
        raise AssertionError('本次冒烟端口仍在监听')
    domain_path = Path(manifest['domain_evidence'])
    domain = json.loads(domain_path.read_text(encoding='utf-8-sig'))
    assert domain['exit_code'] == 0 and not domain['timed_out']
    for name in ['app.py', 'domain/__init__.py', 'commands/__init__.py', 'storage/__init__.py']:
        assert domain['source_sha256'][name] == digest(destination / name), name
    verification['domain'] = dict(executed_this_round=False, evidence=str(domain_path),
                                  sha256=digest(domain_path), unchanged_core_sha256=True)
    assert not (destination / '.git').exists()
    manifest['verification'] = verification
    manifest['verified_at'] = datetime.datetime.now().astimezone().isoformat()
    manifest['status'] = 'S1试用目录重定位冒烟通过；完整验收仍待执行'
    write_json(destination / 'manifest.json', manifest)
    print(json.dumps(dict(destination=str(destination), status=manifest['status'], verification=verification),
                     ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--destination', required=True)
    parser.add_argument('--repair-runtime', action='store_true')
    parser.add_argument('--finalize', action='store_true')
    args = parser.parse_args()
    source = ROOT / '.cache' / 'S0联调_d963e60cc1a64d57b5dcf1b3652b98ab'
    manifest_source = json.loads((source / 'integration_manifest.json').read_text(encoding='utf-8-sig'))
    for name, expected in FROZEN_UI.items():
        assert digest(source / 'ui' / name) == expected, name
    destination = Path(args.destination).resolve()
    assert destination.parent == (ROOT / 'releases').resolve()
    if args.finalize:
        finalize(destination)
        return 0
    if args.repair_runtime:
        manifest = json.loads((destination / 'manifest.json').read_text(encoding='utf-8-sig'))
        assert manifest['ui_sha256'] == FROZEN_UI
        for name, expected in FROZEN_UI.items():
            assert digest(destination / 'ui' / name) == expected
        copy_ruff_runtime(destination, manifest['dependencies'])
        write_json(destination / 'manifest.json', manifest)
        print('已补齐局部 Ruff 可执行文件并更新来源哈希；原失败记录保留', flush=True)
        return 0
    existing = None
    if destination.exists():
        existing = dict(path=str(destination), manifest_sha256=(digest(destination / 'manifest.json')
                        if (destination / 'manifest.json').is_file() else None))
        destination = destination.with_name(destination.name + '-' + datetime.datetime.now().strftime('%H%M%S%f'))
    destination.mkdir(parents=True, exist_ok=False)
    origins = {}

    def copy_file(original, relative, role):
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        before = digest(original)
        shutil.copyfile(original, target)
        assert digest(target) == before == digest(original), str(original)
        origins[Path(relative).as_posix()] = dict(source=str(original), sha256=before, role=role)

    folders = ['domain', 'commands', 'storage', 'ui', 'examples', 'tests']
    for folder in folders:
        for original in sorted((source / folder).rglob('*')):
            if not original.is_file() or '__pycache__' in original.parts:
                continue
            assert not original.is_symlink()
            relative = original.relative_to(source)
            assert digest(original) == manifest_source['files'][str(relative)], str(relative)
            copy_file(original, relative, 'S1 frozen source')
    for name in ['app.py', 'requirements-dev.lock.txt', 'pyproject.toml']:
        assert digest(source / name) == manifest_source['files'][name], name
        copy_file(source / name, name, 'S1 frozen source')
    for name in ['check_runtime.py', 'prepare_environment.py', 'environment_checks.py']:
        copy_file(source / 'tools' / name, Path('tools') / name, 'verified verification tool')
    for name in ['run_checks.py', 'ui_checks.py']:
        copy_file(ROOT / 'tools' / name, Path('tools') / name, 'launcher relocation verification')

    launcher = destination / '启动场地绘制.cmd'
    launcher.write_bytes(('@echo off\r\nchcp 65001 >nul\r\ncd /d "%~dp0"\r\n'
                          'if not exist "%~dp0.venv\\Scripts\\python.exe" (\r\n'
                          '  echo 缺少本试用目录的局部环境，请联系交付人员恢复，不要改用全局 Python。\r\n'
                          '  pause\r\n  exit /b 1\r\n)\r\n'
                          '"%~dp0.venv\\Scripts\\python.exe" -X utf8 -u app.py --port 0 %*\r\n'
                          'set "APP_EXIT=%ERRORLEVEL%"\r\n'
                          'if "%~1"=="" pause\r\nexit /b %APP_EXIT%\r\n').encode('utf-8'))
    origins[launcher.name] = dict(source='generated by ' + str(Path(__file__).resolve()),
                                 sha256=digest(launcher), role='fixed preview launcher')
    (destination / 'projects').mkdir()
    instructions = (
        'S1 场地绘制试用版（2026-11-03）\n\n'
        '启动：双击同目录“启动场地绘制.cmd”。将自动打开浏览器，使用随机空闲本机端口。\n'
        '浏览器未自动打开时，复制黑色窗口里的 http://127.0.0.1:端口 地址。\n'
        '停止：先在页面保存，再在启动窗口按 Ctrl+C；仅关闭浏览器不会停止服务。\n'
        '保存：在页面输入中文文件名，例如“我的仓库.json”；项目保存在本目录 projects 文件夹。\n'
        '重开：使用页面“打开”选择已保存的项目 JSON；导出的“布局快照”不能作为项目重开。\n'
        'examples 文件夹为演示数据。projects 中“UI验收_”开头文件夹为本次冒烟自造样例。\n\n'
        '本机使用 CPython 3.12.10 和独立 .venv，无需激活或安装全局依赖。\n'
        '请保留本目录和原 CPython 安装路径；这不是可跨电脑直接移动的便携环境。\n'
        '验证（PowerShell 在本目录）：\n'
        '  .\\.venv\\Scripts\\python.exe -X utf8 -u tools/run_checks.py --environment --timeout 60\n'
        '  .\\.venv\\Scripts\\python.exe -X utf8 -u tools/run_checks.py --ui --launcher --timeout 60\n'
        '验证使用本机已安装 Chrome，结果和截图在 checks 中；每套真实预算60秒。\n\n'
        '仅包含已验证 S1 冻结版。未纳入 S2 页面内确认改动，未修改 master。\n'
        '完整 V01—V20、200×200 交互及用户接受仍待验；本版不含运筹求解器。\n'
    )
    (destination / '开始试用.txt').write_text(instructions, encoding='utf-8-sig')
    origins['开始试用.txt'] = dict(source='generated by ' + str(Path(__file__).resolve()),
                                sha256=digest(destination / '开始试用.txt'), role='customer instructions')

    subprocess.run([str(CPYTHON), '-X', 'utf8', '-m', 'venv', '--without-pip', str(destination / '.venv')],
                   timeout=30, check=True)
    packages = ROOT / '.venv' / 'Lib' / 'site-packages'
    included = ['pip', 'attrs', 'greenlet', 'jsonschema', 'jsonschema-specifications', 'playwright',
                'pyee', 'referencing', 'rpds-py', 'ruff', 'typing-extensions']
    distributions = {item.metadata['Name'].lower().replace('_', '-'): item
                     for item in importlib.metadata.distributions(path=[str(packages)])}
    dependencies = {}
    for name in included:
        distribution = distributions[name]
        copied = {}
        for entry in distribution.files:
            relative = Path(entry)
            if '..' in relative.parts or '__pycache__' in relative.parts or relative.suffix == '.pyc':
                continue
            original = packages / relative
            if not original.is_file():
                continue
            assert not original.is_symlink()
            target = destination / '.venv' / 'Lib' / 'site-packages' / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, target)
            copied[relative.as_posix()] = digest(original)
            assert digest(target) == copied[relative.as_posix()]
        dependencies[name] = dict(version=distribution.version, source=str(packages), files_sha256=copied)
    copy_ruff_runtime(destination, dependencies)
    manifest = dict(created=datetime.datetime.now().astimezone().isoformat(), destination=str(destination),
                    source_snapshot=str(source), base_head=manifest_source['base_head'],
                    ui_sha256=FROZEN_UI, files=origins, cpython=str(CPYTHON), cpython_sha256=digest(CPYTHON),
                    environment='fresh venv; offline reuse of explicitly selected verified distributions only',
                    dependencies=dependencies, retained_existing=existing,
                    domain_evidence=str(ROOT / 'docs/sprints/S0/evidence/integration_final/checks/'
                                        'domain_20261102-153733-459996_dee8a4_result.json'),
                    excluded=['S2 UI', '.git', 'old environments', 'cache history', 'user projects', 'secrets'],
                    pending=['complete V01-V20', '200x200 interaction', 'user acceptance'])
    write_json(destination / 'manifest.json', manifest)
    print(json.dumps(dict(destination=str(destination), ui_sha256=FROZEN_UI,
                          source_files=len(origins), dependencies={name: item['version']
                          for name, item in dependencies.items()}, manifest=str(destination / 'manifest.json')),
                     ensure_ascii=False), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
