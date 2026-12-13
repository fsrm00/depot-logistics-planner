"""Prepare this worktree only; preserve the retained environment and lockfile."""
import argparse
from pathlib import Path
import platform
import sys

from check_runtime import ROOT, project_python, run_recorded, succeeded


def step(name, command, timeout):
    result = run_recorded(name, command, timeout, ROOT / 'checks' / 'environment')
    if not succeeded(result):
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--install-timeout', type=int, default=180)
    parser.add_argument('--index-url', default='https://pypi.org/simple')
    parser.add_argument('--full', action='store_true')
    args = parser.parse_args()
    executable = Path(sys.executable)
    if platform.python_implementation() != 'CPython' or not executable.is_file():
        parser.error('必须使用明确、可执行的 CPython；不可使用 sys.executable 指向目录的 LibreOffice Python')
    destination = ROOT / '.venv'
    if not destination.exists():
        step('01_venv', [str(executable), '-X', 'utf8', '-m', 'venv', str(destination)], 30)
    try:
        python = str(project_python())
    except RuntimeError as error:
        parser.error(str(error) + '；现有目录已保留，未自动删除或重建')
    step('01_interpreter', [python, '-X', 'utf8', '-u', 'tools/environment_checks.py', '--interpreter-only'], 30)
    step('01_pip', [python, '-X', 'utf8', '-m', 'ensurepip', '--upgrade'], 30)
    requirements = ['-r', 'requirements-dev.lock.txt'] if args.full else [
        '-c', 'requirements-dev.lock.txt', 'playwright', 'jsonschema', 'ruff']
    step('02_install', [python, '-X', 'utf8', '-m', 'pip', 'install', '--disable-pip-version-check',
                        '--timeout', '20', '--retries', '1', '--index-url', args.index_url, *requirements], args.install_timeout)
    step('03_environment', [python, '-X', 'utf8', '-u', 'tools/environment_checks.py'], 60)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
