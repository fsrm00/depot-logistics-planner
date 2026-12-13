"""Verify the interpreter, pinned check dependencies, and Chinese/BOM storage."""
import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import faulthandler


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    faulthandler.dump_traceback_later(25, repeat=False)
    parser = argparse.ArgumentParser()
    parser.add_argument('--interpreter-only', action='store_true')
    args = parser.parse_args()
    executable = Path(sys.executable)
    assert platform.python_implementation() == 'CPython'
    assert executable.is_file(), f'sys.executable 不是文件：{executable}'
    assert Path(sys.prefix).resolve() == (ROOT / '.venv').resolve(), '未使用本工作树虚拟环境'
    assert sys.prefix != sys.base_prefix, '未进入虚拟环境'
    child = subprocess.run([str(executable), '-X', 'utf8', '-c',
                            'import sys; print(sys.executable); print("中文子进程")'],
                           cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=10, check=True)
    assert '中文子进程' in child.stdout
    print(json.dumps(dict(python=sys.version, executable=sys.executable, prefix=sys.prefix,
                          base_prefix=sys.base_prefix, child_output=child.stdout), ensure_ascii=False), flush=True)
    if args.interpreter_only:
        return 0
    from playwright.sync_api import sync_playwright
    import jsonschema
    assert callable(sync_playwright) and callable(jsonschema.validate)
    lock = dict(line.split('==', 1) for line in (ROOT / 'requirements-dev.lock.txt').read_text(encoding='utf-8-sig').splitlines() if '==' in line)
    versions = {name: importlib.metadata.version(name) for name in ['playwright', 'jsonschema', 'ruff']}
    assert all(versions[name] == lock[name] for name in versions), versions
    print(json.dumps(dict(locked_dependencies=versions), ensure_ascii=False), flush=True)
    subprocess.run([str(executable), '-X', 'utf8', '-m', 'pip', 'check'], cwd=ROOT, timeout=20, check=True)
    subprocess.run([str(executable), '-X', 'utf8', '-m', 'ruff', '--version'], cwd=ROOT, timeout=10, check=True)
    if os.name == 'nt':
        launcher = subprocess.run([os.environ.get('COMSPEC', 'cmd.exe'), '/d', '/c',
                                   str(ROOT / '启动场地绘制.cmd'), '--help'],
                                  cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=10, check=True)
        assert '--port' in launcher.stdout and '--no-browser' in launcher.stdout
        print('中文路径启动脚本、局部解释器选择和命令参数透传：已通过', flush=True)
    from domain import new_project
    from storage import encode, load_project, save_project
    temporary = ROOT / '.cache' / 'tmp'
    temporary.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='环境中文路径_', dir=temporary) as directory:
        path = Path(directory) / '中文仓库方案.json'
        project = new_project('中文环境验收', 5, 3)
        save_project(project, path)
        assert load_project(b'\xef\xbb\xbf' + path.read_bytes()) == project
        assert load_project('\ufeff' + encode(project)) == project
        print('中文路径、中文文件名、UTF-8/BOM 保存与重开：已通过', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
