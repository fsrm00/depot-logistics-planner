"""Give this worktree a local CPython base; preserve its venv packages and backups."""
import datetime
import hashlib
import importlib.metadata
import json
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def main():
    source = Path(sys.base_prefix).resolve()
    assert Path(sys.executable).is_file() and sys.implementation.name == 'cpython'
    target = ROOT / '.runtime' / ('cpython-' + '.'.join(map(str, sys.version_info[:3])))
    backup = ROOT / '.cache' / ('python_before_' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    backup.mkdir(parents=True)
    environment = ROOT / '.venv'
    for name in ('pyvenv.cfg', 'Scripts/python.exe', 'Scripts/pythonw.exe'):
        original = environment / name
        if original.is_file():
            destination = backup / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, destination)
    packages = environment / 'Lib' / 'site-packages'
    versions = {item.metadata['Name']: item.version for item in importlib.metadata.distributions(path=[str(packages)])}
    (backup / 'dependencies.json').write_text(json.dumps(versions, indent=2), encoding='utf-8')
    if not target.exists():
        target.mkdir(parents=True)
        for path in source.iterdir():
            if path.is_file() and path.suffix.lower() in ('.exe', '.dll'):
                shutil.copyfile(path, target / path.name)
        for name in ('Lib', 'DLLs'):
            shutil.copytree(source / name, target / name,
                            ignore=shutil.ignore_patterns('site-packages', '__pycache__', '*.pyc'))
    executable = target / 'python.exe'
    assert executable.is_file()
    subprocess.run([str(executable), '-X', 'utf8', '-m', 'venv', '--without-pip', '--upgrade', str(environment)],
                   timeout=30, check=True)
    result = dict(source=str(source), local_base=str(target), backup=str(backup),
                  base_executable_sha256=hashlib.sha256(executable.read_bytes()).hexdigest(),
                  preserved_dependencies=versions, pyvenv=(environment / 'pyvenv.cfg').read_text(encoding='utf-8-sig'))
    (ROOT / 'checks' / 'project_python_repair.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
