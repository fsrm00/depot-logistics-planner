"""Install the optional pinned Routing adapter locally, retaining failure evidence."""
import importlib.metadata
import json
from pathlib import Path
import sys

from check_runtime import ROOT, run_recorded, succeeded


def main():
    result = run_recorded('solver_dependency_install', [sys.executable, '-X', 'utf8', '-m', 'pip', 'install',
                          '--disable-pip-version-check', '--timeout', '10', '--retries', '0',
                          '-r', 'requirements-solver.txt'], 60)
    versions = {item.metadata['Name']: item.version for item in importlib.metadata.distributions()}
    report = dict(install_succeeded=succeeded(result), versions=versions, install_result=result)
    (ROOT / 'checks' / 'solver_dependency.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    if succeeded(result):
        Path(ROOT / 'requirements-solver.lock.txt').write_text(
            '\n'.join(f'{name}=={version}' for name, version in sorted(versions.items(), key=lambda item: item[0].lower())) + '\n', encoding='utf-8')
    return 0 if succeeded(result) else 1


if __name__ == '__main__':
    raise SystemExit(main())
