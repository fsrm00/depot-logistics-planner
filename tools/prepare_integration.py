"""Assemble immutable UI/core snapshots without changing either worktree."""
import argparse
import datetime
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from uuid import uuid4

from check_runtime import ROOT


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--ui-source', type=Path, required=True)
    args = parser.parse_args()
    source = args.ui_source.resolve()
    names = ['app.js', 'index.html', 'style.css']
    source_hashes = {name: digest(source / name) for name in names}
    destination = ROOT / '.cache' / ('S0联调_' + uuid4().hex)
    destination.mkdir(parents=True)
    ignore = shutil.ignore_patterns('__pycache__', '*.pyc')
    for directory in ['domain', 'commands', 'storage', 'examples', 'tests', 'tools']:
        shutil.copytree(ROOT / directory, destination / directory, ignore=ignore)
    for name in ['app.py', 'requirements-dev.lock.txt', 'requirements-dev.in', 'pyproject.toml', '启动场地绘制.cmd']:
        shutil.copy2(ROOT / name, destination / name)
    (destination / 'ui').mkdir()
    for name in names:
        shutil.copy2(source / name, destination / 'ui' / name)
        assert digest(source / name) == source_hashes[name] == digest(destination / 'ui' / name), 'UI快照期间来源变化'
    shutil.copytree(ROOT / '.venv', destination / '.venv', ignore=ignore)
    baseline = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, capture_output=True,
                              text=True, encoding='utf-8', timeout=5, check=True).stdout.strip()
    manifest = dict(created=datetime.datetime.now().astimezone().isoformat(), gpt_source=str(ROOT),
                    ds_ui_source=str(source), destination=str(destination), base_head=baseline,
                    environment='完整复制本任务已验证的局部venv（含site-packages）；不复制其他任务venv重定向器',
                    ds_ui_sha256=source_hashes,
                    files={str(path.relative_to(destination)): digest(path) for directory in
                           ['domain', 'commands', 'storage', 'examples', 'tests', 'tools', 'ui']
                           for path in (destination / directory).rglob('*') if path.is_file()})
    for name in ['app.py', 'requirements-dev.lock.txt', 'requirements-dev.in', 'pyproject.toml', '启动场地绘制.cmd']:
        manifest['files'][name] = digest(destination / name)
    encoded = json.dumps(manifest, ensure_ascii=False, indent=2) + '\n'
    (destination / 'integration_manifest.json').write_text(encoded, encoding='utf-8')
    (ROOT / 'docs/sprints/S0/evidence/integration_manifest.json').write_text(encoded, encoding='utf-8')
    print(json.dumps(dict(destination=str(destination), ds_ui_sha256=source_hashes), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
