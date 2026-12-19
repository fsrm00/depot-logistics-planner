"""Embedded, portable local storage. Business history is never a disposable cache."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import MutableMapping
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import threading
from uuid import uuid4
import weakref
import zipfile


SCHEMA_VERSION = 2
_STORES_LOCK = threading.Lock()
_ALL_STORES: weakref.WeakSet[LocalStore] = weakref.WeakSet()
VALID_ENV_MODES = ('demo', 'trial', 'production')
ENV_MODE_LABELS = {
    'demo': '演示验证库',
    'trial': '现场试运行库',
    'production': '车间正式生产库',
}


class DataError(ValueError):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.status = status
        self.issue = {'code': code, 'message': message}


def require(ok, message, code='DATA_INVALID', status=400):
    if not ok:
        raise DataError(code, message, status)


def now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(dumps(value).encode('utf-8')).hexdigest()


def quantity(value, *, unknown=False):
    if unknown:
        if isinstance(value, bool) or value is None or str(value).strip() == '' or len(str(value)) > 80:
            return None
        try:
            result = Decimal(str(value))
        except InvalidOperation:
            return None
        if not result.is_finite() or result < 0:
            return None
        return format(result, 'f')
    require(not isinstance(value, bool) and value is not None and str(value).strip() != '', '数量必须为非负十进制数')
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise DataError('QUANTITY_INVALID', '数量必须为非负十进制数') from None
    require(result.is_finite() and result >= 0 and len(str(value)) <= 80, '数量必须为有限非负十进制数')
    return format(result, 'f')


def _dir_is_writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / f'.write_probe_{os.getpid()}'
        probe.write_bytes(b'ok')
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def data_directory(root):
    test_root = os.environ.get('LOGISTICS_TEST_DATA_ROOT')
    if test_root:
        return Path(test_root).resolve() / hashlib.sha256(str(Path(root).resolve()).encode('utf-8')).hexdigest()[:20]
    override = os.environ.get('LOGISTICS_DATA_DIR')
    if override:
        return Path(override).resolve()
    if getattr(sys, 'frozen', False):
        exe_data = Path(sys.executable).resolve().parent / 'data'
        if _dir_is_writable(exe_data):
            return exe_data
        local_app = os.environ.get('LOCALAPPDATA') or str(Path.home())
        return Path(local_app).resolve() / '架修物流规划系统' / 'data'
    return Path(root).resolve() / 'data'


def validate_contents(con):
    require(con.execute("PRAGMA application_id").fetchone()[0] == 1280264009, '数据库标识不符')
    for sha, raw in con.execute("SELECT r.hash, b.body FROM (SELECT hash FROM files UNION SELECT hash FROM documents) r LEFT JOIN objects b ON b.hash=r.hash"):
        require(raw is not None and hashlib.sha256(raw).hexdigest()==sha, '库内内容校验失败 '+sha, 'ARTIFACT_CHANGED')

    require(not con.execute('PRAGMA foreign_key_check').fetchone(), '业务外键引用失效')
    keys = {
        tuple(r) for r in con.execute('SELECT namespace,id FROM documents')}
    for value, in con.execute("SELECT value FROM metadata WHERE key LIKE 'binding:%'"):
        binding = json.loads(value)
        for kind in ('plan', 'bom'):
            sha = binding[kind + '_version_id']
            require(('workbooks', kind + ':' + sha) in keys, '批次引用的工作簿不存在 ' + sha)
    for ns, key, body in con.execute(
            "SELECT namespace,id,body FROM documents JOIN objects USING(hash) "
            "WHERE namespace IN ('runs','workbooks','parameters')"):
        record = json.loads(body)
        if ns == 'runs':
            require(('run_inputs', key) in keys, '运行输入缺失 ' + key)
            if record.get('run_id'):
                require(('run_outputs', key) in keys, '运行结果缺失 ' + key)
        elif ns == 'workbooks':
            require(con.execute('SELECT 1 FROM files WHERE hash=?', (record['id'],)).fetchone(),
                    '工作簿原件缺失 ' + key)
        else:
            path = record['overlay_params'].get('map_binding', {}).get('map_path')
            require(not path or ('native_maps', path.removeprefix('dbmap:')) in keys, '模板引用的地图不存在 ' + key)


class StoredFile:
    def __init__(self, name, raw):
        self.name = name
        self.raw = raw

    def __str__(self):
        return self.name

    def read_bytes(self):
        return self.raw

    def read_text(self, encoding='utf-8-sig'):
        return self.raw.decode(encoding)


SCHEMA = """
CREATE TABLE IF NOT EXISTS objects(hash TEXT PRIMARY KEY,body BLOB NOT NULL);


CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
INSERT OR IGNORE INTO metadata VALUES('revision','0');
CREATE TABLE IF NOT EXISTS files(hash TEXT PRIMARY KEY,original_path TEXT NOT NULL,
 relative_path TEXT NOT NULL,kind TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS batches(id TEXT PRIMARY KEY,train_id TEXT NOT NULL,label TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'active',created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS batch_train ON batches(train_id,status,created_at);
CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,batch_id TEXT NOT NULL REFERENCES batches(id),
 process_id TEXT NOT NULL,name TEXT NOT NULL,source_hash TEXT NOT NULL,source_sheet TEXT NOT NULL,
 scope_json TEXT NOT NULL,source_json TEXT NOT NULL,catalog_json TEXT NOT NULL,needs_review INTEGER NOT NULL DEFAULT 0,
 UNIQUE(batch_id,source_hash,source_sheet,process_id));
CREATE TABLE IF NOT EXISTS task_aliases(batch_id TEXT NOT NULL REFERENCES batches(id),
 source_hash TEXT NOT NULL,source_sheet TEXT NOT NULL,process_id TEXT NOT NULL,
 task_id TEXT NOT NULL REFERENCES tasks(id),PRIMARY KEY(batch_id,source_hash,source_sheet,process_id));
CREATE TABLE IF NOT EXISTS bom_lines(source_hash TEXT NOT NULL REFERENCES files(hash),sheet TEXT NOT NULL,
 source_row INTEGER NOT NULL,code TEXT,branch_code TEXT,name TEXT NOT NULL,unit TEXT,qty_raw TEXT,
 line_json TEXT NOT NULL,PRIMARY KEY(source_hash,sheet,source_row));
CREATE INDEX IF NOT EXISTS bom_code_branch ON bom_lines(source_hash,sheet,branch_code,code);
CREATE TABLE IF NOT EXISTS mappings(batch_id TEXT NOT NULL REFERENCES batches(id),source_hash TEXT NOT NULL,
 source_sheet TEXT NOT NULL,content_hash TEXT NOT NULL,payload_json TEXT NOT NULL,created_at TEXT NOT NULL,
 PRIMARY KEY(batch_id,source_hash,source_sheet,content_hash));
CREATE TABLE IF NOT EXISTS plans(id TEXT PRIMARY KEY,plan_date TEXT NOT NULL,revision INTEGER NOT NULL,
 status TEXT NOT NULL,state_json TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS plan_versions(plan_id TEXT NOT NULL REFERENCES plans(id),revision INTEGER NOT NULL,
 payload_json TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(plan_id,revision));
CREATE TABLE IF NOT EXISTS assignments(id TEXT PRIMARY KEY,plan_id TEXT NOT NULL REFERENCES plans(id),
 task_id TEXT NOT NULL REFERENCES tasks(id),cars_json TEXT NOT NULL,start_hour INTEGER NOT NULL,
 end_hour INTEGER NOT NULL,active INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS assignment_task ON assignments(task_id,active);
CREATE TABLE IF NOT EXISTS requirements(id TEXT PRIMARY KEY,batch_id TEXT NOT NULL REFERENCES batches(id),
 material_key TEXT NOT NULL,name TEXT NOT NULL,code TEXT,unit TEXT,required_qty TEXT,
 source_json TEXT NOT NULL,UNIQUE(batch_id,material_key));
CREATE TABLE IF NOT EXISTS task_requirements(task_id TEXT NOT NULL REFERENCES tasks(id),
 requirement_id TEXT NOT NULL REFERENCES requirements(id),PRIMARY KEY(task_id,requirement_id));
CREATE TABLE IF NOT EXISTS allocations(id TEXT PRIMARY KEY,plan_id TEXT NOT NULL REFERENCES plans(id),
 requirement_id TEXT NOT NULL REFERENCES requirements(id),planned_qty TEXT NOT NULL,
 delivered_qty TEXT NOT NULL DEFAULT '0',received_qty TEXT NOT NULL DEFAULT '0',
 status TEXT NOT NULL DEFAULT 'pending',active INTEGER NOT NULL DEFAULT 1,
 UNIQUE(plan_id,requirement_id));
CREATE TABLE IF NOT EXISTS reviews(plan_id TEXT PRIMARY KEY REFERENCES plans(id),version INTEGER NOT NULL,
 confirmed INTEGER NOT NULL,payload_json TEXT NOT NULL,confirmed_json TEXT,updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS car_actuals(assignment_id TEXT NOT NULL REFERENCES assignments(id),
 car INTEGER NOT NULL,status TEXT NOT NULL,actual_date TEXT NOT NULL,
 PRIMARY KEY(assignment_id,car));
CREATE TABLE IF NOT EXISTS history(id TEXT PRIMARY KEY,entity_id TEXT NOT NULL,kind TEXT NOT NULL,
 payload_json TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY,kind TEXT NOT NULL,input_hash TEXT NOT NULL,result_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS documents(namespace TEXT NOT NULL,id TEXT NOT NULL,relative_path TEXT NOT NULL,
 hash TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(namespace,id));
CREATE TABLE IF NOT EXISTS migrations(source_path TEXT PRIMARY KEY,source_hash TEXT NOT NULL,
 kind TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS archive_records(id TEXT PRIMARY KEY,batch_id TEXT NOT NULL REFERENCES batches(id),
 train_id TEXT NOT NULL,title TEXT NOT NULL,record_type TEXT NOT NULL DEFAULT 'delivery_sheet',
 file_name TEXT NOT NULL,mime_type TEXT NOT NULL DEFAULT 'application/octet-stream',
 size_bytes INTEGER NOT NULL DEFAULT 0,content_hash TEXT NOT NULL REFERENCES objects(hash),
 notes TEXT NOT NULL DEFAULT '',uploaded_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS archive_records_batch ON archive_records(batch_id,uploaded_at DESC);
CREATE INDEX IF NOT EXISTS archive_records_train ON archive_records(train_id,uploaded_at DESC);
"""

ADDITIVE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS archive_records(id TEXT PRIMARY KEY,batch_id TEXT NOT NULL REFERENCES batches(id),
 train_id TEXT NOT NULL,title TEXT NOT NULL,record_type TEXT NOT NULL DEFAULT 'delivery_sheet',
 file_name TEXT NOT NULL,mime_type TEXT NOT NULL DEFAULT 'application/octet-stream',
 size_bytes INTEGER NOT NULL DEFAULT 0,content_hash TEXT NOT NULL REFERENCES objects(hash),
 notes TEXT NOT NULL DEFAULT '',uploaded_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS archive_records_batch ON archive_records(batch_id,uploaded_at DESC);
CREATE INDEX IF NOT EXISTS archive_records_train ON archive_records(train_id,uploaded_at DESC);
"""


def _ensure_additive_schema(con: sqlite3.Connection) -> None:
    if not con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_records'"
    ).fetchone():
        con.executescript("BEGIN IMMEDIATE;" + ADDITIVE_SCHEMA_SQL + "COMMIT;")


class LocalStore:
    def __init__(self, root, directory=None):
        self.root = Path(root).resolve()
        self.directory = Path(directory).resolve() if directory else data_directory(root)
        self.path = self.directory / 'logistics.sqlite3'
        self.lock = threading.RLock()
        self._conn_lock = threading.Lock()
        self._rw_cond = threading.Condition(threading.Lock())
        self._active_ops = 0
        self._restoring = False
        self._local = threading.local()
        self._open_connections: set[sqlite3.Connection] = set()
        with _STORES_LOCK:
            _ALL_STORES.add(self)
        self.memory = OrderedDict()
        self.memory_bytes = 0
        self.memory_limit = 128 * 1024 * 1024
        self.disk_limit = 1024 * 1024 * 1024
        self.restored = False
        try:
            for folder in ('cache', 'backups'):
                (self.directory / folder).mkdir(parents=True, exist_ok=True)
            if (
                getattr(sys, 'frozen', False)
                and not self.path.exists()
                and not os.environ.get('LOGISTICS_TEST_DATA_ROOT')
                and not os.environ.get('LOGISTICS_DATA_DIR')
            ):
                seed_db = Path(sys.executable).resolve().parent / 'seed_data' / 'logistics.sqlite3'
                if seed_db.is_file():
                    tmp_seed = self.directory / '.seed_init.sqlite3.tmp'
                    shutil.copy2(seed_db, tmp_seed)
                    os.replace(tmp_seed, self.path)
            with self.connection() as con:
                version = con.execute('PRAGMA user_version').fetchone()[0]
                require(version <= SCHEMA_VERSION, '数据库版本高于当前程序，请使用匹配版本', 'DATABASE_NEWER')
                if version < SCHEMA_VERSION:
                    if version:
                        self.backup('before-upgrade')
                    app_id = con.execute('PRAGMA application_id').fetchone()[0]
                    require(app_id in (0, 1280264009), '其他应用的数据库')
                    require(version or not con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone(), '未知数据库结构')
                    con.executescript("BEGIN IMMEDIATE;" + SCHEMA)
                    con.execute('PRAGMA application_id=1280264009')
                    con.execute("INSERT OR IGNORE INTO metadata VALUES('database_id',?)", (uuid4().hex,))
                    con.execute("CREATE INDEX IF NOT EXISTS task_batch ON tasks(batch_id,source_sheet,source_hash)")
                    con.execute("CREATE INDEX IF NOT EXISTS plan_day ON plans(plan_date)")
                    for rel, sha in con.execute("SELECT relative_path,hash FROM files UNION SELECT relative_path,hash FROM documents"):
                        if con.execute('SELECT 1 FROM objects WHERE hash=?', (sha,)).fetchone():
                            continue
                        target = (self.directory / rel).resolve()
                        require(target.is_relative_to(self.directory) and target.is_file(), '不合法或缺失的迁移路径')
                        raw = target.read_bytes()
                        require(hashlib.sha256(raw).hexdigest() == sha, '来源迁移校验失败')
                        con.execute('INSERT OR IGNORE INTO objects VALUES(?,?)', (sha, raw))
                    con.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
                    if con.in_transaction:
                        con.execute('COMMIT')
                require(con.execute('PRAGMA application_id').fetchone()[0] == 1280264009, '数据库身份无效')
                _ensure_additive_schema(con)
                self.database_id = con.execute("SELECT value FROM metadata WHERE key='database_id'").fetchone()[0]
        except OSError as exc:
            raise DataError('DATA_DIRECTORY_UNWRITABLE', f'数据目录不可写，请用 --data-dir 选择可写位置：{self.directory}') from exc

    def _open_sqlite_connection(self, *, autocommit: bool = False) -> sqlite3.Connection:
        con = sqlite3.connect(
            self.path,
            timeout=5.0,
            isolation_level=None if autocommit else 'DEFERRED',
            check_same_thread=False,
        )
        con.row_factory = sqlite3.Row
        con.execute('PRAGMA foreign_keys=ON')
        con.execute('PRAGMA busy_timeout=5000')
        con.execute('PRAGMA journal_mode=WAL')
        con.execute('PRAGMA synchronous=FULL')
        with self._conn_lock:
            self._open_connections.add(con)
        return con

    @contextmanager
    def _op_guard(self):
        with self._rw_cond:
            while self._restoring:
                self._rw_cond.wait(timeout=0.1)
            self._active_ops += 1
        try:
            yield
        finally:
            with self._rw_cond:
                self._active_ops -= 1
                if self._active_ops == 0:
                    self._rw_cond.notify_all()

    @staticmethod
    def _close_all_for_path(target_path: Path):
        resolved = Path(target_path).resolve()
        with _STORES_LOCK:
            peers = [s for s in list(_ALL_STORES) if getattr(s, 'path', None) == resolved]
        for peer in peers:
            peer.close_all()

    def close_all(self):
        with self.lock:
            with self._conn_lock:
                conns = list(self._open_connections)
                self._open_connections.clear()
                self._local = threading.local()
            checkpointed = False
            for con in conns:
                try:
                    if con.in_transaction:
                        con.rollback()
                    if not checkpointed and self.path.is_file():
                        con.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                        checkpointed = True
                except sqlite3.Error:
                    pass
                finally:
                    try:
                        con.close()
                    except sqlite3.Error:
                        pass

    @contextmanager
    def connection(self):
        # 1. If already inside an active write() on this thread, reuse write_con directly
        # so inner reads see uncommitted changes and never commit early.
        wcon = getattr(self._local, 'write_con', None)
        if wcon is not None:
            yield wcon
            return
        # 2. If already inside an active read connection() on this thread, reuse read_con.
        rcon = getattr(self._local, 'read_con', None)
        if rcon is not None:
            yield rcon
            return
        # 3. Outermost read connection under _op_guard (coordinates safely with restore()).
        with self._op_guard():
            con = self._open_sqlite_connection(autocommit=True)
            self._local.read_con = con
            try:
                yield con
            finally:
                self._local.read_con = None
                with self._conn_lock:
                    self._open_connections.discard(con)
                try:
                    if con.in_transaction:
                        con.execute('ROLLBACK')
                except sqlite3.Error:
                    pass
                finally:
                    try:
                        con.close()
                    except sqlite3.Error:
                        pass

    @contextmanager
    def write(self):
        with self.lock:
            require(not self.restored, '数据已恢复，请重启本地服务后继续操作', 'RESTART_REQUIRED', 409)
            wcon = getattr(self._local, 'write_con', None)
            wdepth = getattr(self._local, 'write_depth', 0)
            if wcon is not None and wdepth > 0:
                sp = f'sp_{wdepth + 1}'
                wcon.execute(f'SAVEPOINT {sp}')
                self._local.write_depth = wdepth + 1
                try:
                    yield wcon
                    wcon.execute(f'RELEASE SAVEPOINT {sp}')
                except Exception:
                    try:
                        wcon.execute(f'ROLLBACK TO SAVEPOINT {sp}')
                        wcon.execute(f'RELEASE SAVEPOINT {sp}')
                    except sqlite3.Error:
                        pass
                    raise
                finally:
                    self._local.write_depth = wdepth
                return

            # A consistent weekly snapshot (ISO week) is made before the first business write of the week.
            self.ensure_weekly_backup()

            with self._op_guard():
                con = self._open_sqlite_connection(autocommit=True)
                self._local.write_con = con
                self._local.write_depth = 1
                try:
                    con.execute('BEGIN IMMEDIATE')
                    yield con
                    con.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='revision'")
                    con.execute('COMMIT')
                except Exception:
                    try:
                        if con.in_transaction:
                            con.execute('ROLLBACK')
                    except sqlite3.Error:
                        pass
                    raise
                finally:
                    self._local.write_con = None
                    self._local.write_depth = 0
                    with self._conn_lock:
                        self._open_connections.discard(con)
                    try:
                        con.close()
                    except sqlite3.Error:
                        pass

    def revision(self):
        with self.connection() as con:
            return int(con.execute("SELECT value FROM metadata WHERE key='revision'").fetchone()[0])

    def _atomic(self, path, raw):
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name('.' + uuid4().hex + '.tmp')
        try:
            with temp.open('wb') as file:
                file.write(raw)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)

    def _archive_bytes(self, con, path, kind, raw):
        path = Path(path)
        sha = hashlib.sha256(raw).hexdigest()
        relative = f'blob/{sha}{path.suffix.lower()}'
        con.execute('INSERT OR IGNORE INTO objects VALUES(?,?)', (sha, raw))
        con.execute('INSERT OR IGNORE INTO files VALUES(?,?,?,?,?)', (sha, str(path), relative, kind, now()))
        return sha

    def archive(self, path, kind, raw=None):
        path = Path(path)
        raw = path.read_bytes() if raw is None else raw
        with self.write() as con:
            return self._archive_bytes(con, path, kind, raw)

    def content(self, sha):
        with self.connection() as con:
            row = con.execute('SELECT body FROM objects WHERE hash=?',(sha,)).fetchone()
        require(row and hashlib.sha256(row[0]).hexdigest()==sha,'库内对象不存在或校验失败','SOURCE_CHANGED')
        return row[0]

    def archived_path(self, sha):
        return StoredFile('dbfile:'+sha, self.content(sha))

    def _delete_unreferenced_object(self, con, sha):
        if sha:
            con.execute(
                'DELETE FROM objects WHERE hash=? '
                'AND NOT EXISTS (SELECT 1 FROM files WHERE hash=?) '
                'AND NOT EXISTS (SELECT 1 FROM documents WHERE hash=?)',
                (sha, sha, sha),
            )

    def _write_document(self, con, namespace, key, value):
        raw = dumps(value).encode('utf-8')
        sha = hashlib.sha256(raw).hexdigest()
        relative = f'artifacts/{sha}.json'
        old = con.execute('SELECT hash FROM documents WHERE namespace=? AND id=?', (namespace, str(key))).fetchone()
        con.execute('INSERT OR IGNORE INTO objects VALUES(?,?)', (sha, raw))
        con.execute('INSERT INTO documents VALUES(?,?,?,?,?) ON CONFLICT(namespace,id) DO UPDATE SET '
                    'relative_path=excluded.relative_path,hash=excluded.hash,created_at=excluded.created_at',
                    (namespace, str(key), relative, sha, now()))
        if old and old[0] != sha:
            self._delete_unreferenced_object(con, old[0])
        return sha

    def prune_orphan_objects(self):
        with self.write() as con:
            return con.execute(
                'DELETE FROM objects WHERE hash NOT IN '
                '(SELECT hash FROM files UNION SELECT hash FROM documents)'
            ).rowcount

    def put_document(self, namespace, key, value):
        with self.write() as con:
            self._write_document(con, namespace, key, value)

    def put_document_in_tx(self, con, namespace, key, value):
        return self._write_document(con, namespace, key, value)

    def delete_document_in_tx(self, con, namespace, key) -> bool:
        old = con.execute('SELECT hash FROM documents WHERE namespace=? AND id=?', (namespace, str(key))).fetchone()
        if old is None:
            return False
        con.execute('DELETE FROM documents WHERE namespace=? AND id=?', (namespace, str(key)))
        self._delete_unreferenced_object(con, old[0])
        return True

    def delete_document(self, namespace, key) -> bool:
        with self.write() as con:
            deleted = self.delete_document_in_tx(con, namespace, key)
        if deleted:
            self.clear_cache()
        return deleted

    def has_document_in_tx(self, con, namespace, key) -> bool:
        return bool(con.execute('SELECT 1 FROM documents WHERE namespace=? AND id=?', (namespace, str(key))).fetchone())

    def get_document_in_tx(self, con, namespace, key):
        row = con.execute('SELECT hash FROM documents WHERE namespace=? AND id=?', (namespace, str(key))).fetchone()
        if row is None:
            raise KeyError(key)
        raw = con.execute('SELECT body FROM objects WHERE hash=?', (row['hash'],)).fetchone()
        require(raw is not None and hashlib.sha256(raw[0]).hexdigest() == row['hash'],
                '库内对象不存在或校验失败 ' + row['hash'], 'ARTIFACT_CHANGED')
        return json.loads(raw[0].decode('utf-8-sig'))

    def archive_bytes_in_tx(self, con, path, kind, raw):
        return self._archive_bytes(con, path, kind, raw)

    def get_metadata(self, key: str, default: str | None = None) -> str | None:
        with self.connection() as con:
            row = con.execute('SELECT value FROM metadata WHERE key=?', (str(key),)).fetchone()
        return row[0] if row else default

    def set_metadata(self, key: str, value: str) -> None:
        with self.write() as con:
            con.execute('INSERT INTO metadata VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                        (str(key), str(value)))

    def list_metadata_prefix(self, prefix: str) -> list[str]:
        with self.connection() as con:
            return [r[0] for r in con.execute('SELECT value FROM metadata WHERE key LIKE ? ORDER BY rowid DESC',
                                              (str(prefix) + '%',))]

    def env_mode(self) -> str:
        stored = self.get_metadata('env_mode')
        if stored in VALID_ENV_MODES:
            return stored
        env_override = os.environ.get('LOGISTICS_ENV_MODE')
        if env_override in VALID_ENV_MODES:
            return env_override
        return 'demo'

    def set_env_mode(self, mode: str, *, dataset_label: str | None = None) -> dict:
        clean = str(mode or '').strip()
        require(clean in VALID_ENV_MODES, f"环境模式须为 {' / '.join(VALID_ENV_MODES)}")
        with self.write() as con:
            con.execute("INSERT INTO metadata VALUES('env_mode',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (clean,))
            if dataset_label is not None:
                con.execute("INSERT INTO metadata VALUES('dataset_label',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (str(dataset_label).strip(),))
        self.clear_cache()
        return {'env_mode': clean, 'env_mode_label': ENV_MODE_LABELS[clean]}

    def reference_document(self, namespace, key, source_hash):
        """Index archived JSON without duplicating large drawings or replay bundles."""
        with self.write() as con:
            row = con.execute('SELECT relative_path FROM files WHERE hash=?', (source_hash,)).fetchone()
            require(row, '归档来源不存在')
            old = con.execute('SELECT hash FROM documents WHERE namespace=? AND id=?', (namespace, str(key))).fetchone()
            con.execute('INSERT INTO documents VALUES(?,?,?,?,?) ON CONFLICT(namespace,id) DO UPDATE SET '
                        'relative_path=excluded.relative_path,hash=excluded.hash,created_at=excluded.created_at',
                        (namespace, str(key), row[0], source_hash, now()))
            if old and old[0] != source_hash:
                self._delete_unreferenced_object(con, old[0])

    def get_document(self, namespace, key):
        return json.loads(self.document_raw(namespace, key).decode('utf-8-sig'))

    def document_raw(self, namespace: str, key: str) -> bytes:
        with self.connection() as con:
            row = con.execute('SELECT hash FROM documents WHERE namespace=? AND id=?', (namespace, str(key))).fetchone()
        if row is None:
            raise KeyError(key)
        return self.content(row['hash'])

    def document_keys(self, namespace):
        with self.connection() as con:
            return [r[0] for r in con.execute('SELECT id FROM documents WHERE namespace=? ORDER BY created_at,id', (namespace,))]

    def document_entries(self, namespace: str, *, limit: int | None = None, desc: bool = False,
                         since: str | None = None, until: str | None = None) -> list[dict[str, str]]:
        """Lightweight metadata listing without reading or hashing multi-megabyte objects blobs."""
        clauses = ['namespace=?']
        params: list = [str(namespace)]
        if since is not None:
            clauses.append('created_at>=?')
            params.append(str(since))
        if until is not None:
            clauses.append('created_at<=?')
            params.append(str(until))
        order = 'created_at DESC, id DESC' if desc else 'created_at ASC, id ASC'
        sql = f"SELECT id, relative_path, hash, created_at FROM documents WHERE {' AND '.join(clauses)} ORDER BY {order}"
        if limit is not None:
            sql += ' LIMIT ?'
            params.append(max(1, int(limit)))
        with self.connection() as con:
            return [dict(id=r['id'], relative_path=r['relative_path'], hash=r['hash'], created_at=r['created_at'])
                    for r in con.execute(sql, tuple(params))]

    def document_count(self, namespace: str, *, since: str | None = None, until: str | None = None) -> int:
        clauses = ['namespace=?']
        params: list = [str(namespace)]
        if since is not None:
            clauses.append('created_at>=?')
            params.append(str(since))
        if until is not None:
            clauses.append('created_at<=?')
            params.append(str(until))
        sql = f"SELECT count(*) FROM documents WHERE {' AND '.join(clauses)}"
        with self.connection() as con:
            row = con.execute(sql, tuple(params)).fetchone()
        return int(row[0] or 0)

    def cache_get(self, key):
        with self.lock:
            if key in self.memory:
                raw = self.memory.pop(key)
                self.memory[key] = raw
                return json.loads(raw)
            path = self.directory / 'cache' / (digest(key) + '.json')
            try:
                packet = json.loads(path.read_text(encoding='utf-8-sig'))
                require(packet['key'] == key and packet['hash'] == digest(packet['value']), '缓存校验失败')
                path.touch()
                self._remember(key, packet['value'])
                return packet['value']
            except (OSError, ValueError, KeyError, TypeError):
                path.unlink(missing_ok=True)
                return None

    def _remember(self, key, value):
        raw = dumps(value).encode('utf-8')
        if key in self.memory:
            self.memory_bytes -= len(self.memory.pop(key))
        if len(raw) <= self.memory_limit:
            self.memory[key] = raw
            self.memory_bytes += len(raw)
        while self.memory_bytes > self.memory_limit:
            _, removed = self.memory.popitem(last=False)
            self.memory_bytes -= len(removed)

    def cache_put(self, key, value):
        with self.lock:
            self._remember(key, value)
            raw = dumps({'key': key, 'value': value, 'hash': digest(value)}).encode('utf-8')
            if len(raw) <= self.disk_limit:
                self._atomic(self.directory / 'cache' / (digest(key) + '.json'), raw)
            files = sorted((self.directory / 'cache').glob('*.json'), key=lambda p: p.stat().st_mtime_ns)
            size = sum(p.stat().st_size for p in files)
            for path in files:
                if size <= self.disk_limit:
                    break
                size -= path.stat().st_size
                path.unlink()

    def clear_cache(self):
        with self.lock:
            self.memory.clear()
            self.memory_bytes = 0
            for path in (self.directory / 'cache').glob('*.json'):
                path.unlink()
        return {'cleared': True}

    @staticmethod
    def _weekly_backup_keep() -> int:
        raw = os.environ.get('LOGISTICS_WEEKLY_BACKUP_KEEP', '8').strip()
        try:
            val = int(raw)
        except ValueError:
            val = 8
        return max(1, min(52, val))

    @staticmethod
    def _current_iso_week_key() -> str:
        iso = datetime.now().astimezone().isocalendar()
        return f'{iso.year}-W{iso.week:02d}'

    def ensure_weekly_backup(self, keep: int | None = None):
        """Ensure one consistent SQLite backup exists for the current ISO week; keep latest N weeks."""
        with self.lock:
            week_key = self._current_iso_week_key()
            target = self.directory / 'backups' / f'weekly-{week_key}.zip'
            created = False
            if not target.exists():
                self.backup(f'weekly-{week_key}', exact=True)
                created = True
            keep_n = self._weekly_backup_keep() if keep is None else max(1, min(52, int(keep)))
            weekly = sorted((self.directory / 'backups').glob('weekly-*.zip'))
            for old in weekly[:-keep_n]:
                old.unlink(missing_ok=True)
            return {'created': created, 'week': week_key, 'name': target.name, 'keep_count': keep_n}

    def backup(self, label='manual', exact=False):
        with self.lock:
            name = label + '.zip' if exact else label + '-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.zip'
            temporary = self.directory / 'backups' / ('.' + uuid4().hex + '.sqlite3')
            target = self.directory / 'backups' / name
            temp_zip = target.with_suffix('.tmp')
            try:
                with self.connection() as source:
                    destination = sqlite3.connect(temporary)
                    try:
                        source.backup(destination)
                        destination.execute('PRAGMA journal_mode=DELETE')
                    finally:
                        destination.close()
                manifest = {}
                with zipfile.ZipFile(temp_zip, 'w', zipfile.ZIP_DEFLATED) as bundle:
                    paths = [(temporary, 'logistics.sqlite3')]
                    # Include immutable files reachable at the backup snapshot.
                    con = sqlite3.connect(temporary)
                    try:
                        ver = con.execute('pragma user_version').fetchone()[0]
                        if ver == SCHEMA_VERSION:
                            validate_contents(con)
                        refs = {} if ver==SCHEMA_VERSION else {r[0]: r[1] for r in con.execute('SELECT relative_path,hash FROM files UNION SELECT relative_path,hash FROM documents')}
                    finally:
                        con.close()
                    paths += [(self.directory / rel, rel) for rel in sorted(refs)]
                    for path, rel in paths:
                        raw = path.read_bytes()
                        sha = hashlib.sha256(raw).hexdigest()
                        require(rel == 'logistics.sqlite3' or sha == refs[rel], '归档附件校验失败，未生成备份：' + rel, 'BACKUP_SOURCE_CHANGED')
                        manifest[rel] = sha
                        bundle.writestr(rel, raw)
                    bundle.writestr('manifest.json', dumps({'schema_version': ver, 'files': manifest}))
                os.replace(temp_zip, target)
            finally:
                temporary.unlink(missing_ok=True)
                temp_zip.unlink(missing_ok=True)
            return {'name': name, 'path': str(target)}

    def restore(self, name, confirmed=False):
        require(confirmed is True, '请确认要恢复的数据包')
        require(isinstance(name, str) and Path(name).name == name and name.endswith('.zip'), '备份名称无效')
        source = self.directory / 'backups' / name
        require(source.is_file(), '备份不存在')
        with self.lock:
            staging = self.directory / ('.restore-' + uuid4().hex)
            staging.mkdir()
            try:
                with zipfile.ZipFile(source) as bundle:
                    manifest = json.loads(bundle.read('manifest.json'))
                    require(manifest['schema_version'] == SCHEMA_VERSION, '备份版本与当前程序不匹配')
                    for rel, sha in manifest['files'].items():
                        dest = (staging / rel).resolve()
                        require(dest.is_relative_to(staging.resolve()) and
                                (rel == 'logistics.sqlite3' or rel.startswith(('archive/', 'artifacts/'))), '备份路径无效')
                        raw = bundle.read(rel)
                        require(hashlib.sha256(raw).hexdigest() == sha, '备份校验失败')
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(raw)
                con = sqlite3.connect(staging / 'logistics.sqlite3')
                try:
                    require(con.execute('PRAGMA integrity_check').fetchone()[0] == 'ok', '备份数据库完整性检查失败')
                    require(not con.execute('PRAGMA foreign_key_check').fetchall(), '备份数据库引用检查失败')
                    require(con.execute('pragma user_version').fetchone()[0]==SCHEMA_VERSION,'实际数据库版本不匹配')
                    validate_contents(con)
                finally:
                    con.close()
                self.backup('before-restore')
                with self._rw_cond:
                    self._restoring = True
                    while self._active_ops > 0:
                        self._rw_cond.wait(timeout=0.1)
                try:
                    self._close_all_for_path(self.path)
                    for suffix in ('-wal', '-shm'):
                        self.path.with_name(self.path.name + suffix).unlink(missing_ok=True)
                    os.replace(staging / 'logistics.sqlite3', self.path)
                    self.clear_cache()
                    self.restored = True
                finally:
                    with self._rw_cond:
                        self._restoring = False
                        self._rw_cond.notify_all()
                with self.connection() as con:
                    _ensure_additive_schema(con)
            finally:
                shutil.rmtree(staging)
        return {'restored': True, 'restart_required': True}

    def delete_backup(self, name):
        require(isinstance(name, str) and bool(name.strip()) and Path(name).name == name and name.endswith('.zip'),
                '备份名称无效')
        backups_dir = (self.directory / 'backups').resolve()
        target = (backups_dir / name).resolve()
        require(target.parent == backups_dir and target.is_file(), '备份不存在')
        with self.lock:
            target.unlink()
        return {'deleted': True, 'name': name}

    def rename_backup(self, name, new_name):
        require(isinstance(name, str) and bool(name.strip()) and Path(name).name == name and name.endswith('.zip'),
                '原备份名称无效')
        clean = str(new_name or '').strip()
        if clean and not clean.lower().endswith('.zip'):
            clean += '.zip'
        require(bool(clean) and len(clean) <= 100 and Path(clean).name == clean
                and not any(ch in clean for ch in ('/', '\\', ':', '*', '?', '"', '<', '>', '|')),
                '新备份名称无效（请勿包含路径或特殊符号）')
        backups_dir = (self.directory / 'backups').resolve()
        source = (backups_dir / name).resolve()
        target = (backups_dir / clean).resolve()
        require(source.parent == backups_dir and source.is_file(), '原备份不存在')
        require(target.parent == backups_dir, '新备份路径无效')
        if source != target:
            require(not target.exists(), '已存在同名备份文件，请换一个名称')
            with self.lock:
                os.replace(source, target)
        return {'renamed': True, 'old_name': name, 'name': clean}

    def status(self):
        with self.connection() as con:
            migrations = con.execute('SELECT kind,count(*) AS count FROM migrations GROUP BY kind').fetchall()
            label = con.execute("SELECT value FROM metadata WHERE key='dataset_label'").fetchone()
            jmode = con.execute('PRAGMA journal_mode').fetchone()[0]
        mode = self.env_mode()
        week_key = self._current_iso_week_key()
        keep_n = self._weekly_backup_keep()
        backups_dir = self.directory / 'backups'
        weekly_zips = sorted(backups_dir.glob('weekly-*.zip'), reverse=True)
        latest_weekly = weekly_zips[0] if weekly_zips else None
        return {'dataset_label': label[0] if label else '', 'env_mode': mode, 'env_mode_label': ENV_MODE_LABELS[mode],
                'journal_mode': str(jmode or '').lower(),
                'database_id':self.database_id,'size_bytes':self.path.stat().st_size,'updated_at':datetime.fromtimestamp(self.path.stat().st_mtime,timezone.utc).isoformat(),'data_dir': str(self.directory), 'database_path': str(self.path), 'schema_version': SCHEMA_VERSION,
                'revision': self.revision(), 'cache': {'memory_bytes': self.memory_bytes,
                'disk_bytes': sum(p.stat().st_size for p in (self.directory / 'cache').glob('*.json'))},
                'restart_required': self.restored,
                'backups': [{'name': p.name, 'size_bytes': p.stat().st_size,
                             'created_at': datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat()}
                            for p in sorted(backups_dir.glob('*.zip'), reverse=True)],
                'auto_backup': {
                    'enabled': True,
                    'cadence': 'weekly',
                    'label': f'每周自动热备份（保留最近 {keep_n} 周）',
                    'current_week': week_key,
                    'current_week_backed_up': (backups_dir / f'weekly-{week_key}.zip').is_file(),
                    'keep_count': keep_n,
                    'weekly_count': len(weekly_zips),
                    'latest_weekly': latest_weekly.name if latest_weekly else None,
                    'latest_weekly_at': datetime.fromtimestamp(latest_weekly.stat().st_mtime, timezone.utc).isoformat() if latest_weekly else None,
                },
                'migration': {r['kind']: r['count'] for r in migrations}}


class DurableMapping(MutableMapping):
    """Small hot set with durable cold reads; no business-history eviction."""
    def __init__(self, store, namespace, hot_limit=16):
        self.store, self.namespace, self.hot_limit = store, namespace, hot_limit
        self.hot = OrderedDict()

    def __getitem__(self, key):
        token = dumps(['document', self.namespace, str(key)])
        with self.store.lock:
            if token in self.store.memory:
                raw = self.store.memory.pop(token)
                self.store.memory[token] = raw
                return json.loads(raw)
        value = self.store.get_document(self.namespace, key)
        self._hot(key, value)
        return value

    def _hot(self, key, value):
        with self.store.lock:
            self.hot[key] = True
            self.store._remember(dumps(['document', self.namespace, str(key)]), value)
            while len(self.hot) > self.hot_limit:
                old, _ = self.hot.popitem(last=False)
                raw = self.store.memory.pop(dumps(['document', self.namespace, str(old)]), None)
                if raw is not None:
                    self.store.memory_bytes -= len(raw)

    def __setitem__(self, key, value):
        self.store.put_document(self.namespace, key, value)
        self._hot(key, deepcopy(value))

    def __delitem__(self, key):
        with self.store.write() as con:
            old = con.execute('SELECT hash FROM documents WHERE namespace=? AND id=?', (self.namespace, str(key))).fetchone()
            cursor = con.execute('DELETE FROM documents WHERE namespace=? AND id=?', (self.namespace, str(key)))
            if not cursor.rowcount:
                raise KeyError(key)
            if old:
                self.store._delete_unreferenced_object(con, old[0])
        with self.store.lock:
            self.hot.pop(key, None)
            raw = self.store.memory.pop(dumps(['document', self.namespace, str(key)]), None)
            if raw is not None:
                self.store.memory_bytes -= len(raw)

    def __iter__(self):
        return iter(self.store.document_keys(self.namespace))

    def __len__(self):
        return len(self.store.document_keys(self.namespace))


def cached_parse(store, kind, path, parser):
    """JSON codec for the known parser dataclasses, never pickle or dynamic imports."""
    from dataclasses import fields, is_dataclass
    from delivery_input import model
    classes = {name: getattr(model, name) for name in ('Anomaly', 'DayBlock', 'ScopeCell', 'ProcessRow', 'PlanSheet', 'BomNode')}

    def encode(obj):
        if is_dataclass(obj):
            return {'__record__': type(obj).__name__, 'fields': {f.name: encode(getattr(obj, f.name)) for f in fields(obj)}}
        if isinstance(obj, dict):
            return {k: encode(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [encode(v) for v in obj]
        return obj

    def decode(obj):
        if isinstance(obj, dict):
            if obj.get('__record__') in classes and set(obj) == {'__record__', 'fields'}:
                return classes[obj['__record__']](**{k: decode(v) for k, v in obj['fields'].items()})
            return {k: decode(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [decode(v) for v in obj]
        return obj

    path = path if isinstance(path, StoredFile) else Path(path)
    source_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    code = Path(__file__).resolve().parents[1] / 'delivery_input'
    code_entries: list[tuple] = [
        (p.name, hashlib.sha256(p.read_bytes()).hexdigest())
        for p in sorted(code.glob('*.py'))
    ]
    self_file = Path(__file__)
    if self_file.is_file():
        code_entries.append(('codec', hashlib.sha256(self_file.read_bytes()).hexdigest()))
    else:
        exe = Path(sys.executable).resolve()
        st = exe.stat() if exe.is_file() else None
        code_entries.append(('frozen', exe.name, st.st_size if st else 0, int(st.st_mtime) if st else 0))
    code_sha = digest(code_entries)
    key = dumps([kind, source_sha, code_sha])
    key = digest([key, "parsed-1"])
    try:
        cached = store.get_document('parsed_'+kind,key) if isinstance(path, StoredFile) else store.cache_get(key)
    except KeyError:
        cached = None
    if cached is not None:
        try:
            result = decode(cached)
            require(result.get('sha256') == source_sha, '缓存来源不匹配')
            return result
        except (ValueError, TypeError, KeyError):
            pass
    result = parser(path if isinstance(path,StoredFile) else str(path))
    if isinstance(path,StoredFile):
        store.put_document('parsed_'+kind,key,encode(result))
    else:
        store.cache_put(key, encode(result))
    return result
