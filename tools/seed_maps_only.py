"""Build a clean map-only SQLite seed database from the live DB (read-only).

Strictly migrates ONLY map library data (excluding sample/scratch maps unless
--include-all-maps is specified). Does NOT migrate workbooks, bindings,
parameters, daily plans, reviews, solver runs, drafts, or backups.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from persistence.local_store import LocalStore, validate_contents  # noqa: E402
from persistence.map_repo import save_map  # noqa: E402

SAMPLE_MAP_NAMES = frozenset({'仓库试画样例', '20米仓库', '新建场地'})


def create_map_only_seed(
    source_db: Path,
    dest_dir: Path,
    *,
    env_mode: str = 'trial',
    dataset_label: str = '示范架修车间',
    include_all_maps: bool = False,
) -> dict:
    source = Path(source_db).resolve(strict=True)
    destination = Path(dest_dir).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    db_file = destination / 'logistics.sqlite3'
    if db_file.exists():
        raise FileExistsError(f'目标数据库已存在，拒绝覆盖：{db_file}')

    selected_projects: list[dict] = []
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        db.execute('BEGIN')
        validate_contents(db)
        indexes = []
        for doc_id, body in db.execute(
            "SELECT d.id, o.body FROM documents d JOIN objects o USING(hash) "
            "WHERE d.namespace='native_map_index' ORDER BY d.created_at, d.id"
        ):
            indexes.append((doc_id, json.loads(body)))

        for _, idx in indexes:
            versions = list(idx.get('versions') or [])
            if not versions:
                continue
            latest = sorted(versions, key=lambda v: (int(v.get('version') or 0), str(v.get('saved_at') or '')))[-1]
            name = str(latest.get('name') or '').strip()
            if not include_all_maps and name in SAMPLE_MAP_NAMES:
                continue
            row = db.execute(
                "SELECT o.body FROM documents d JOIN objects o USING(hash) "
                "WHERE d.namespace='native_maps' AND d.id=?",
                (latest['id'],),
            ).fetchone()
            if not row:
                continue
            project = json.loads(row[0])
            layout = project.get('layout') if isinstance(project, dict) else None
            if not include_all_maps and not (isinstance(layout, dict) and isinstance(layout.get('grid'), dict)):
                continue
            selected_projects.append(project)

    if not selected_projects:
        raise RuntimeError(f'源数据库 {source} 中未找到可迁移的正式场地图纸')

    target = LocalStore(ROOT, destination)
    migrated: list[dict] = []
    try:
        for project in selected_projects:
            receipt = save_map(target, project)
            ann_count = len(((project.get('layout') or {}).get('annotations') or []))
            migrated.append({
                'id': receipt['id'],
                'name': receipt['name'],
                'version': receipt['version'],
                'path': receipt['path'],
                'annotations': ann_count,
            })
        target.set_env_mode(env_mode, dataset_label=dataset_label)
        with target.connection() as db:
            validate_contents(db)
            ns_counts = {
                ns: cnt
                for ns, cnt in db.execute('SELECT namespace, COUNT(*) FROM documents GROUP BY namespace')
            }
            files_count = db.execute('SELECT COUNT(*) FROM files').fetchone()[0]
            plans_count = db.execute('SELECT COUNT(*) FROM plans').fetchone()[0]
            batches_count = db.execute('SELECT COUNT(*) FROM batches').fetchone()[0]
    finally:
        target.close_all()

    # Remove any auto-generated weekly backup zip from the seed folder so the seed
    # package ships only the single clean logistics.sqlite3 file.
    backups_dir = destination / 'backups'
    if backups_dir.is_dir():
        for zf in backups_dir.glob('*.zip'):
            zf.unlink(missing_ok=True)

    return {
        'source_db': str(source),
        'seed_db': str(db_file),
        'size_bytes': db_file.stat().st_size,
        'env_mode': env_mode,
        'dataset_label': dataset_label,
        'migrated_maps': migrated,
        'document_namespaces': ns_counts,
        'files_count': files_count,
        'plans_count': plans_count,
        'batches_count': batches_count,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description='仅迁移地图数据，生成干净的初始业务数据库')
    parser.add_argument('destination', type=Path, help='输出目录（将在其下创建 logistics.sqlite3）')
    parser.add_argument('--source', type=Path, default=ROOT / 'data' / 'logistics.sqlite3')
    parser.add_argument('--env-mode', default='trial', choices=('demo', 'trial', 'production'))
    parser.add_argument('--label', default='示范架修车间')
    parser.add_argument('--include-all-maps', action='store_true')
    args = parser.parse_args()
    summary = create_map_only_seed(
        args.source,
        args.destination,
        env_mode=args.env_mode,
        dataset_label=args.label,
        include_all_maps=args.include_all_maps,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
