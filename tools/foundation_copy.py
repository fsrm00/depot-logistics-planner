"""Prepare a new, unbound foundation database without changing the live database."""
import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from local_data import LocalStore, validate_contents  # noqa: E402


def create_copy(source, destination, *, env_mode='trial', dataset_label='现场试运行库'):
    source = Path(source).resolve(strict=True)
    destination = Path(destination).resolve()
    destination.mkdir(exist_ok=False)
    target = LocalStore(ROOT, destination)
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        db.execute('BEGIN')
        validate_contents(db)
        for namespace, key, body in db.execute(
                "SELECT namespace,id,body FROM documents JOIN objects USING(hash) "
                "WHERE namespace IN ('workbooks','native_maps','native_map_index','parameters') ORDER BY created_at,id"):
            item = json.loads(body)
            if namespace == 'workbooks':
                raw, = db.execute('SELECT body FROM objects WHERE hash=?', (item['id'],)).fetchone()
                target.archive(item['name'], item['kind'], raw=raw)
            target.put_document(namespace, key, item)
    target.set_env_mode(env_mode, dataset_label=dataset_label)
    with target.connection() as db:
        validate_contents(db)
    target.backup('foundation')
    return target


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='复制基础资料到全新目录，保留原业务库')
    parser.add_argument('destination', type=Path, help='尚不存在的独立目录')
    print(create_copy(ROOT / 'data/logistics.sqlite3', parser.parse_args().destination).path)
