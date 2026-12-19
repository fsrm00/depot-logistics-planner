"""Plan/actual/backlog ledger. Quantities are Decimal strings; solver output is not actuals."""
from __future__ import annotations

from copy import deepcopy
import base64
import calendar as month_calendar
from datetime import date
from decimal import Decimal
import hashlib
import json
import re
from uuid import uuid4

from persistence.local_store import DataError, digest, dumps, now, quantity, require


STATUSES = {'not_started', 'in_progress', 'blocked', 'completed'}
DELIVERY_STATUSES = {'pending', 'in_transit', 'delivered', 'failed'}
_CATALOG_VOLATILE_KEYS = {'task_id', 'scope_cars', 'remaining_cars', 'available_cars', 'needs_review'}


def _catalog_sig(item):
    return {k: v for k, v in (item or {}).items() if k not in _CATALOG_VOLATILE_KEYS}


def civil_date(raw):
    try:
        return date.fromisoformat(raw).isoformat()
    except (ValueError, TypeError):
        raise DataError('DATE_REQUIRED', '请选择有效日期') from None


class ProductionData:
    def __init__(self, store):
        self.store = store

    def _batch_name(self, con, batch_id):
        row = con.execute('SELECT rowid,* FROM batches WHERE id=?', (batch_id,)).fetchone()
        if not row:
            return '未标检修批次'
        label = row['label'] or ''
        if label and not re.fullmatch(r'\d{2}车 · \d{4}-\d{2}-\d{2} · [a-f0-9]{6}', label):
            return label
        sequence = con.execute('SELECT count(*) FROM batches WHERE train_id=? AND rowid<=?',
                               (row['train_id'], row['rowid'])).fetchone()[0]
        # Automatically generated labels contain the local business date.
        # created_at is in UTC and may still be on the preceding day.
        day = label.split(' · ')[1] if label else row['created_at'][:10]
        return f"{row['train_id']}车 · 第{sequence}次检修 · {day}"

    def _plan_info(self, con, row):
        batches = con.execute(
            'SELECT b.train_id,b.status,t.source_json FROM assignments a '
            'JOIN tasks t ON t.id=a.task_id JOIN batches b ON b.id=t.batch_id WHERE a.plan_id=? AND a.active=1 '
            'UNION ALL SELECT b.train_id,b.status,NULL FROM allocations a JOIN requirements r ON r.id=a.requirement_id '
            'JOIN batches b ON b.id=r.batch_id WHERE a.plan_id=?', (row['id'], row['id'])).fetchall()
        trains = sorted({r['train_id'] for r in batches})
        state = json.loads(row['state_json'])
        archived = any(r['status'] == 'archived' for r in batches)
        readonly = '关联车辆已归档，请先恢复在修再修改' if archived else ''
        if not readonly and self.store.env_mode() == 'production' and (
                any(json.loads(r['source_json'] or '{}').get('source_mode') == 'builtin_demo' for r in batches)
                or any((t.get('source') or {}).get('source_mode') == 'builtin_demo' for t in state.get('trains', []))):
            readonly = '正式生产库中的演示计划仅供查阅'
        draft = con.execute('SELECT 1 FROM reviews WHERE plan_id=? AND confirmed=0', (row['id'],)).fetchone()
        if not trains:
            trains = sorted({t['train_id'] for t in state.get('trains', [])})
        op_rows = con.execute(
            'SELECT t.name FROM assignments a JOIN tasks t ON t.id=a.task_id WHERE a.plan_id=? AND a.active=1 ORDER BY a.rowid',
            (row['id'],),
        ).fetchall()
        op_names = []
        for r in op_rows:
            if r[0] and r[0] not in op_names:
                op_names.append(r[0])
        seq = con.execute('SELECT count(*) FROM plans WHERE plan_date=? AND rowid<= '
                          '(SELECT rowid FROM plans WHERE id=?)', (row['plan_date'], row['id'])).fetchone()[0]
        kind = '物料补送' if state.get('plan_kind') == 'material_only' else '生产安排'
        custom_label = str(state.get('custom_label') or '').strip()
        label = custom_label or f"{row['plan_date']} · {' / '.join(trains)}车 · {kind}{seq:02d}"
        return {'plan_id': row['id'], 'plan_date': row['plan_date'], 'revision': row['revision'],
                'status': row['status'], 'train_ids': trains, 'display_name': label,
                'custom_label': custom_label, 'archived': archived, 'readonly_reason': readonly, 'has_draft': bool(draft),
                'op_count': len(op_rows),
                'op_preview': op_names[:3],
                'created_at': row['created_at']}

    def _history(self, con, entity, kind, payload):
        con.execute('INSERT INTO history VALUES(?,?,?,?,?)', (uuid4().hex, entity, kind, dumps(payload), now()))

    def _retry(self, con, request_id, kind, payload):
        require(isinstance(request_id, str) and 1 <= len(request_id) <= 160, '缺少有效请求标识')
        row = con.execute('SELECT * FROM requests WHERE id=?', (request_id,)).fetchone()
        if row:
            require(row['kind'] == kind and row['input_hash'] == digest(payload), '请求标识已用于其他内容', 'REQUEST_CONFLICT', 409)
            return json.loads(row['result_json'])

    def _remember(self, con, request_id, kind, payload, result):
        con.execute('INSERT INTO requests VALUES(?,?,?,?)', (request_id, kind, digest(payload), dumps(result)))

    def batches(self, train_id=None):
        with self.store.connection() as con:
            rows = con.execute('SELECT * FROM batches WHERE (? IS NULL OR train_id=?) ORDER BY created_at DESC',
                               (train_id, train_id)).fetchall()
            result = [{'batch_id': r['id'], 'label': self._batch_name(con, r['id']),
                       'train_id': r['train_id'], 'status': r['status']} for r in rows]
        return {'batches': result}

    def register_catalog(self, result, request, bom=None, mapping=None, binding=None):
        """Import exact source versions; never join a revised workbook on row/name."""
        require(result['source_mode'] != 'builtin_demo' or self.store.env_mode() != 'production',
                '正式生产库禁止导入内置演示数据，请使用已启用的车辆资料', 'DEMO_FORBIDDEN')
        for kind, info in result['sources'].items():
            if info['path'].startswith('dbfile:'):
                require(info['path']=='dbfile:'+info['sha256'],'原件哈希不符')
                continue
            archived_hash = self.store.archive(info['path'], kind)
            require(archived_hash == info['sha256'], '来源在导入期间发生改变，请重新载入核对', 'SOURCE_CHANGED')
        with self.store.write() as con:
            batch_id = request.get('batch_id')
            batch = con.execute('SELECT * FROM batches WHERE id=?', (batch_id,)).fetchone() if batch_id else None
            if request.get('new_batch'):
                require(not batch_id, '新建批次不能同时指定已有批次')
            elif not batch_id:
                batch = con.execute("SELECT * FROM batches WHERE train_id=? AND status='active' ORDER BY created_at DESC LIMIT 1",
                                    (result['train_id'],)).fetchone()
            if batch:
                require(batch['train_id'] == result['train_id'] and batch['status'] == 'active', '批次与车号不匹配或已关闭')
                batch_id = batch['id']
            else:
                require(not batch_id, '检修批次不存在')
                batch_id = uuid4().hex
                label = str(request.get('batch_label') or f"{result['train_id']}车 · {date.today().isoformat()} · {batch_id[:6]}").strip()
                con.execute('INSERT INTO batches VALUES(?,?,?,?,?)', (batch_id, result['train_id'], label, 'active', now()))
                self._history(con, batch_id, 'batch_created', {'label': label})
            batch = con.execute('SELECT * FROM batches WHERE id=?', (batch_id,)).fetchone()
            source = {k: deepcopy(result[k]) for k in ('source_mode', 'plan_path', 'bom_path', 'plan_sheet', 'bom_sheet', 'sources', 'train_id')}
            source['batch_id'] = batch_id
            source['bom_confirmed'] = result.get('bom_confirmed', False)
            if result.get('plan_start_date'):
                source.update(plan_start_date=result['plan_start_date'], rebase_plan=result['rebase_plan'])
            source['reconciliation_resolutions'] = deepcopy(result.get('reconciliation_resolutions') or {})
            if bom:
                for sheet in bom['sheets']:
                    for node in sheet.get('nodes', []):
                        con.execute('INSERT OR IGNORE INTO bom_lines VALUES(?,?,?,?,?,?,?,?,?)',
                            (bom['sha256'], sheet['name'], node.row, node.code, node.l2_code, node.name,
                             node.unit, node.qty_raw, dumps(node.as_dict())))
            if mapping:
                con.execute('INSERT OR IGNORE INTO mappings VALUES(?,?,?,?,?,?)',
                    (batch_id, result['sources']['plan']['sha256'], result['plan_sheet'], digest(mapping), dumps(mapping), now()))
            stale_old_ids, protected_ids, pending_items = set(), set(), []
            for item in result['catalog']:
                sha = result['sources']['plan' if item['source'] == 'plan' else 'bom']['sha256']
                sheet = result['plan_sheet'] if item['source'] == 'plan' else result['bom_sheet']
                existing = con.execute('SELECT t.* FROM task_aliases a JOIN tasks t ON t.id=a.task_id '
                                       'WHERE a.batch_id=? AND a.source_hash=? AND a.source_sheet=? AND a.process_id=?',
                                       (batch_id, sha, sheet, item['process_id'])).fetchone()
                if existing is None:
                    raw_scope = sorted({car for sc in item.get('schedule', []) for car in sc.get('cars', [])})
                    candidates = con.execute(
                        "SELECT * FROM tasks WHERE batch_id=? AND source_sheet=? AND process_id=? "
                        "AND id NOT IN (SELECT value FROM metadata WHERE key LIKE 'retired:%')",
                        (batch_id, sheet, item['process_id']),
                    ).fetchall()
                    reusable = (
                        candidates[0]
                        if len(candidates) == 1
                        and con.execute('SELECT 1 FROM assignments WHERE task_id=?', (candidates[0]['id'],)).fetchone()
                        and _catalog_sig(json.loads(candidates[0]['catalog_json'])) == _catalog_sig(item)
                        and (not raw_scope or json.loads(candidates[0]['scope_json']) == raw_scope)
                        else None
                    )
                    if reusable is not None:
                        task_id = reusable['id']
                        scope = json.loads(reusable['scope_json'])
                        protected_ids.add(task_id)
                        con.execute('INSERT OR IGNORE INTO task_aliases VALUES(?,?,?,?,?)',
                                    (batch_id, sha, sheet, item['process_id'], task_id))
                        con.execute('UPDATE tasks SET source_json=?,catalog_json=?,source_hash=? WHERE id=?',
                                    (dumps(source), dumps(item), sha, task_id))
                    else:
                        # A changed or unassigned source creates an unresolved version. No automatic identity transfer.
                        old = con.execute('SELECT id FROM tasks WHERE batch_id=? AND source_sheet=? AND process_id LIKE ? AND source_hash<>?',
                                          (batch_id, sheet, item['source'].split(':')[0] + ':%', sha)).fetchall()
                        scope = raw_scope
                        task_id = uuid4().hex
                        needs_review = bool(old) or not scope
                        con.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?)',
                                    (task_id, batch_id, item['process_id'], item['name'], sha, sheet, dumps(scope), dumps(source), dumps(item), int(needs_review)))
                        con.execute('INSERT INTO task_aliases VALUES(?,?,?,?,?)', (batch_id, sha, sheet, item['process_id'], task_id))
                        stale_old_ids.update(r['id'] for r in old)
                else:
                    task_id = existing['id']
                    scope = json.loads(existing['scope_json'])
                    protected_ids.add(task_id)
                    con.execute('UPDATE tasks SET source_json=?,catalog_json=? WHERE id=?', (dumps(source), dumps(item), task_id))
                pending_items.append((item, task_id, scope))
            to_flag = [(tid,) for tid in stale_old_ids if tid not in protected_ids]
            if to_flag:
                con.executemany('UPDATE tasks SET needs_review=1 WHERE id=?', to_flag)
            for item, task_id, scope in pending_items:
                actual = self._task(con, task_id)
                item.update(task_id=task_id, scope_cars=scope, remaining_cars=actual['remaining_cars'],
                            available_cars=actual['available_cars'], needs_review=actual['status'] == 'needs_review')
            if binding is not None:
                binding=dict(binding,batch_id=batch_id)
                active={i['task_id'] for i in result['catalog']}
                for row in con.execute('SELECT id FROM tasks WHERE batch_id=?',(batch_id,)):
                    tid=row[0]
                    if tid in active:
                        con.execute('DELETE FROM metadata WHERE key=?',('retired:'+tid,))
                    else:
                        require(not con.execute('SELECT 1 FROM assignments WHERE task_id=? AND active=1',(tid,)).fetchone(),
                                '改版影响已有安排，请新建检修批次或先核对既有安排')
                        con.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',('retired:'+tid,tid))
                con.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',('binding:'+batch_id,dumps(binding)))
                self._history(con,batch_id,'source_activated',binding)
            result.update(batch_id=batch_id, batch_label=self._batch_name(con, batch_id))
        return result

    def _task(self, con, task_id):
        row = con.execute('SELECT t.*,b.train_id,b.label,b.status AS batch_status FROM tasks t JOIN batches b ON b.id=t.batch_id WHERE t.id=?',
                          (task_id,)).fetchone()
        require(row is not None, '任务不存在', 'TASK_NOT_FOUND', 404)
        cars = json.loads(row['scope_json'])
        completed, blocked, in_progress, not_started = set(), set(), set(), set()
        latest_unfinished_date, latest_unfinished_plan_date, latest_review_reason = None, None, ''
        for car in cars:
            latest = con.execute('SELECT c.status, c.actual_date, p.plan_date, r.confirmed_json AS payload_json FROM car_actuals c '
                                 'JOIN assignments a ON a.id=c.assignment_id '
                                 'JOIN plans p ON p.id=a.plan_id '
                                 'LEFT JOIN reviews r ON r.plan_id=p.id '
                                 'WHERE a.task_id=? AND c.car=? AND p.status<>? '
                                 'ORDER BY c.actual_date DESC,p.plan_date DESC,p.created_at DESC LIMIT 1',
                                 (task_id, car, 'withdrawn')).fetchone()
            if not latest:
                continue
            st = latest['status']
            if st == 'completed':
                completed.add(car)
            else:
                if st == 'blocked':
                    blocked.add(car)
                elif st == 'in_progress':
                    in_progress.add(car)
                elif st == 'not_started':
                    not_started.add(car)
                ad = latest['actual_date'] or ''
                pd = latest['plan_date'] or ''
                if ad and (not latest_unfinished_date or ad >= latest_unfinished_date):
                    latest_unfinished_date = ad
                    latest_unfinished_plan_date = pd or latest_unfinished_plan_date
                    if latest['payload_json']:
                        try:
                            reason = str(json.loads(latest['payload_json']).get('reason') or '').strip()
                            if reason:
                                latest_review_reason = reason
                        except (TypeError, ValueError):
                            pass
        scheduled = set()
        assignments = con.execute("SELECT a.cars_json FROM assignments a JOIN plans p ON p.id=a.plan_id WHERE a.task_id=? AND a.active=1 AND p.status='confirmed'", (task_id,)).fetchall()
        for assignment in assignments:
            scheduled.update(json.loads(assignment[0]))
        remaining = sorted(set(cars) - completed)
        scheduled -= completed
        state = ('needs_review' if row['needs_review'] else 'completed' if cars and not remaining else
                 'blocked' if blocked else 'partial' if completed else 'scheduled' if scheduled else 'unplanned')
        planned_dates = []
        last_slice = {}
        relative_days = {}
        try:
            catalog_obj = json.loads(row['catalog_json'] or '{}')
        except (TypeError, ValueError):
            catalog_obj = {}
        for sc in (catalog_obj.get('schedule') or []):
            if not isinstance(sc, dict):
                continue
            for sl in (sc.get('daily_slices') or []):
                if not isinstance(sl, dict):
                    continue
                if (sl.get('day_index') or 0) > (last_slice.get('day_index') or 0):
                    last_slice = sl
                if sl.get('date_iso'):
                    planned_dates.append(str(sl['date_iso']))
                    if sl.get('relative_day'):
                        relative_days[sl['date_iso']] = sl['relative_day']
            if sc.get('date_iso'):
                planned_dates.append(str(sc['date_iso']))
        planned_dates = sorted({d for d in planned_dates if re.fullmatch(r'\d{4}-\d{2}-\d{2}', d)})
        planned_start_date = planned_dates[0] if planned_dates else None
        # An earlier dated segment is not a deadline for an undated final segment.
        missing_end = bool(last_slice and not last_slice.get('date_iso'))
        planned_end_date = planned_dates[-1] if planned_dates and not missing_end else None
        returned_cars = sorted((blocked | in_progress | not_started) - completed)
        today_str = date.today().isoformat()
        is_overdue = bool(remaining and planned_end_date and planned_end_date < today_str)
        overdue_days = (date.fromisoformat(today_str) - date.fromisoformat(planned_end_date)).days if is_overdue else 0
        source_request = dict(json.loads(row['source_json']), slot='A')
        if source_request.get('bom_confirmed') is False:
            source_request.pop('bom_sheet', None)
        return {'task_id': task_id, 'batch_id': row['batch_id'], 'batch_label': self._batch_name(con, row['batch_id']), 'train_id': row['train_id'],
                'process_id': row['process_id'], 'source_sheet': row['source_sheet'], 'name': row['name'], 'cars': cars,
                'completed_cars': sorted(completed), 'remaining_cars': remaining, 'scheduled_cars': sorted(scheduled),
                'available_cars': sorted(set(remaining) - scheduled), 'status': state,
                'blocked_cars': sorted(blocked - completed),
                'in_progress_cars': sorted(in_progress - completed),
                'not_started_cars': sorted(not_started - completed),
                'returned_cars': returned_cars,
                'planned_start_date': planned_start_date,
                'planned_end_date': planned_end_date,
                'planned_end_day': relative_days.get(planned_end_date),
                'missing_plan_end': missing_end,
                'is_overdue': is_overdue,
                'overdue_days': overdue_days,
                'latest_review_date': latest_unfinished_date,
                'latest_plan_date': latest_unfinished_plan_date,
                'latest_review_reason': latest_review_reason,
                'source_request': source_request}

    def backlog(self, data):
        revision = self.store.revision()
        cache_key = dumps(['backlog-v5-source', revision, date.today().isoformat(), data])
        cached = self.store.cache_get(cache_key)
        if cached is not None:
            return cached
        with self.store.connection() as con:
            rows = con.execute("SELECT t.id FROM tasks t JOIN batches b ON b.id=t.batch_id WHERE b.status='active' AND t.id NOT IN (SELECT value FROM metadata WHERE key LIKE 'retired:%') AND (?='' OR b.train_id=?) ORDER BY b.train_id,t.rowid",
                               (str(data.get('train_id') or ''), str(data.get('train_id') or ''))).fetchall()
            tasks = [self._task(con, r[0]) for r in rows]
        if data.get('batch_id'):
            tasks = [t for t in tasks if t['batch_id'] == data['batch_id']]
        if data.get('status'):
            tasks = [t for t in tasks if t['status'] == data['status']]
        result = {'tasks': tasks, 'revision': revision}
        self.store.cache_put(cache_key, result)
        return result

    def task(self, task_id):
        with self.store.connection() as con:
            task = self._task(con, task_id)
        return {'task': task, 'source_request': task['source_request']}

    def _require_editable_batch(self, con, batch_id):
        batch = con.execute('SELECT status FROM batches WHERE id=?', (batch_id,)).fetchone()
        require(batch and batch['status'] != 'archived',
                '关联车辆已归档，请先恢复在修再修改', 'BATCH_ARCHIVED', 409)
        if self.store.env_mode() == 'production':
            modes = con.execute('SELECT DISTINCT source_json FROM tasks WHERE batch_id=?', (batch_id,))
            require(not any(json.loads(r[0]).get('source_mode') == 'builtin_demo' for r in modes),
                    '正式生产库中的演示批次仅供查阅', 'DEMO_FORBIDDEN', 409)

    def set_scope(self, data):
        cars = data.get('cars')
        require(isinstance(cars, list) and cars and len(set(cars)) == len(cars) and
                all(type(c) is int and 1 <= c <= 6 for c in cars), '请明确工序适用车厢（1至6）')
        require(str(data.get('reason') or '').strip(), '请填写范围核对依据')
        with self.store.write() as con:
            row = con.execute('SELECT * FROM tasks WHERE id=?', (data.get('task_id'),)).fetchone()
            require(row is not None, '任务不存在')
            self._require_editable_batch(con, row['batch_id'])
            # Changing identity of an existing historical operation requires explicit alias binding instead.
            require(not con.execute('SELECT 1 FROM assignments WHERE task_id=?', (row['id'],)).fetchone(), '已有历史安排不能直接改任务范围')
            con.execute('UPDATE tasks SET scope_json=?,needs_review=0 WHERE id=?', (dumps(sorted(cars)), row['id']))
            self._history(con, row['id'], 'scope_confirmed', data)
        return self.task(data['task_id'])

    def update_task(self, data):
        task_id = str(data.get('task_id') or '').strip()
        require(bool(task_id), '缺少任务 ID')
        with self.store.write() as con:
            row = con.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
            require(row is not None, '任务不存在')
            self._require_editable_batch(con, row['batch_id'])
            cat = json.loads(row['catalog_json'])
            new_name = str(data.get('name')).strip() if data.get('name') is not None else row['name']
            require(bool(new_name) and len(new_name) <= 120, '工序名称须为 1～120 个字符')
            cat['name'] = new_name
            if data.get('owner') is not None:
                cat['owner'] = str(data.get('owner')).strip()[:60]
            if data.get('tech') is not None:
                cat['tech'] = str(data.get('tech')).strip()[:60]
            if data.get('region') is not None:
                cat['region'] = str(data.get('region')).strip()[:60]
            con.execute('UPDATE tasks SET name=?, catalog_json=? WHERE id=?', (new_name, dumps(cat), task_id))
            self._history(con, task_id, 'task_updated', dict(name=new_name, owner=cat.get('owner'), tech=cat.get('tech'), region=cat.get('region'), reason=str(data.get('reason') or '').strip()))
        self.store.clear_cache()
        return self.task(task_id)

    def retire_task(self, data):
        task_id = str(data.get('task_id') or '').strip()
        require(bool(task_id), '缺少任务 ID')
        with self.store.write() as con:
            row = con.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
            require(row is not None, '任务不存在')
            self._require_editable_batch(con, row['batch_id'])
            require(not con.execute('SELECT 1 FROM assignments WHERE task_id=? AND active=1', (task_id,)).fetchone(),
                    '该工序已排入当前计划，不能直接移出待办；请先调整或删除对应计划', 'TASK_ASSIGNED', 409)
            con.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)', ('retired:' + task_id, task_id))
            self._history(con, task_id, 'task_retired', dict(name=row['name'], reason=str(data.get('reason') or '').strip()))
        self.store.clear_cache()
        return {'retired': True, 'task_id': task_id}

    def bind_source(self, data):
        """Explicit reconciliation links a new version to the reviewed business identity."""
        require(str(data.get('reason') or '').strip(), '请填写版本对应依据')
        with self.store.write() as con:
            old = con.execute('SELECT * FROM tasks WHERE id=?', (data.get('task_id'),)).fetchone()
            new = con.execute('SELECT * FROM tasks WHERE id=?', (data.get('new_task_id'),)).fetchone()
            require(old and new and old['batch_id'] == new['batch_id'] and old['id'] != new['id'], '请选择同批次的两个不同任务')
            self._require_editable_batch(con, old['batch_id'])
            require(not con.execute('SELECT 1 FROM assignments WHERE task_id=?', (new['id'],)).fetchone(), '新版本已有历史安排，不能合并')
            require(json.loads(old['scope_json']) == json.loads(new['scope_json']), '适用车厢不同，请先核对范围')
            con.execute('UPDATE task_aliases SET task_id=? WHERE task_id=?', (old['id'], new['id']))
            con.execute('DELETE FROM tasks WHERE id=?', (new['id'],))
            con.execute('UPDATE tasks SET source_json=?,catalog_json=?,source_hash=?,source_sheet=?,process_id=?,needs_review=0 WHERE id=?',
                        (new['source_json'], new['catalog_json'], new['source_hash'], new['source_sheet'], new['process_id'], old['id']))
            self._history(con, old['id'], 'source_bound', data)
        return self.task(data['task_id'])

    def material_specs(self, prepared):
        """BOM-as-written package quantities, not multiplied by a guessed car count."""
        specs = []
        for ev in prepared['events']:
            meta = ev['daily_meta']
            source = prepared['sources'][meta['slot']]['bom']
            lines = ev.get('bom_lines', [])
            for line in lines:
                if not line.get('outbound_included'):
                    continue
                # Existing outbound policy excludes X main assemblies; retain only outbound lines.
                if line.get('item_type') == 'X':
                    continue
                bom_sheet = meta.get('bom_sheet') or next((t.get('bom_sheet') for t in ev.get('targets', []) if t.get('bom_sheet')), None)
                specs.append({'task_id': meta['task_id'], 'batch_id': meta['batch_id'], 'event_id': ev['event_id'],
                    'key': digest([source['sha256'], bom_sheet, line.get('l2_code'), line['bom_row']]),
                    'name': line['name'], 'code': line.get('code'), 'unit': line.get('unit'),
                    'qty': quantity(line.get('qty'), unknown=True),
                    'source': {'bom_hash': source['sha256'], 'bom_sheet': bom_sheet, **deepcopy(line)}})
        return specs

    @staticmethod
    def _assignments_match(con, plan_id, prepared):
        current = {(r['task_id'], tuple(json.loads(r['cars_json'])), r['start_hour'], r['end_hour'])
                   for r in con.execute('SELECT * FROM assignments WHERE plan_id=? AND active=1', (plan_id,))}
        requested = {(r['task_id'], tuple(sorted(r['cars'])), r['start_hour'], r['end_hour'])
                     for r in prepared['operations']}
        return current == requested

    def confirmation_current(self, prepared, confirmed):
        if not isinstance(confirmed, dict) or not confirmed.get('plan_id'):
            return False
        with self.store.connection() as con:
            plan = con.execute('SELECT * FROM plans WHERE id=?', (confirmed['plan_id'],)).fetchone()
            return bool(plan and plan['status'] == 'confirmed' and plan['revision'] == confirmed.get('revision')
                        and plan['plan_date'] == prepared['plan_date']
                        and self._assignments_match(con, plan['id'], prepared))

    def remaining_events(self, prepared, plan_id=None):
        """Keep unfulfilled material only; leave the production intent intact."""
        result = deepcopy(prepared)
        by_event = {}
        for spec in self.material_specs(prepared):
            by_event.setdefault(spec['event_id'], []).append(spec)
        events, notices, gaps, consumed = [], [], [], set()
        with self.store.connection() as con:
            if plan_id:
                for op in prepared.get('operations', []):
                    tid = op.get('task_id')
                    if tid and con.execute('SELECT 1 FROM tasks WHERE id=?', (tid,)).fetchone():
                        task = self._task(con, tid)
                        require(task['status'] != 'needs_review', f"{task['name']} 的来源或适用车厢待核对，请在待办池确认", 'TASK_NEEDS_REVIEW')
                plan = con.execute('SELECT * FROM plans WHERE id=?', (plan_id,)).fetchone()
                require(plan and plan['status'] == 'confirmed' and plan['plan_date'] == prepared['plan_date'], '请先确认当前日期的今日安排')
                result['confirmed_plan_revision'] = int(plan['revision'])
                require(self._assignments_match(con, plan_id, prepared), '当前工序或时段已修改，请重新确认今日安排再生成配送', 'PLAN_CHANGED', 409)
            for event in result['events']:
                specs = by_event.get(event['event_id'], [])
                lines, quantities = [], []
                for spec in specs:
                    rid = digest([spec['batch_id'], spec['key']])
                    if rid in consumed:
                        continue
                    existing = con.execute('SELECT * FROM requirements WHERE id=?', (rid,)).fetchone()
                    effective_qty = existing['required_qty'] if existing else spec['qty']
                    effective_unit = existing['unit'] if existing else spec['unit']
                    if effective_qty is None or not effective_unit:
                        gaps.append({'code': 'material_quantity_unknown', 'message': f"{spec['name']} 数量或单位未确认，不能生成配送"})
                        continue
                    if plan_id:
                        allocation = con.execute('SELECT * FROM allocations WHERE plan_id=? AND requirement_id=? AND active=1', (plan_id, rid)).fetchone()
                        available = Decimal(allocation['planned_qty']) - Decimal(allocation['delivered_qty']) if allocation else Decimal(0)
                    else:
                        available = self._remaining(con, rid) if existing else Decimal(effective_qty)
                    if available is not None and available > 0:
                        lines.append(dict(spec['source'], qty=quantity(available)))
                        quantities.append({'requirement_id': rid, 'name': spec['name'], 'code': spec['code'],
                                           'qty': quantity(available), 'unit': effective_unit})
                        consumed.add(rid)
                if not specs:
                    notices.append(f"{event['process_name']} 没有物料库出库明细")
                elif not lines:
                    notices.append(f"{event['process_name']} 配送需求已送达或已由其他有效安排占用")
                else:
                    event['bom_lines'] = lines
                    event['remaining_materials'] = quantities
                    event['outbound_bom_preview'] = quantities
                    event['outbound_bom_line_count'] = len(lines)
                    events.append(event)
        result['events'] = events
        result['blocking_gaps'].extend(gaps)
        result['delivery_notices'] = notices
        return result

    def confirmed_input(self, plan_id, revision):
        """Only the confirmed, editable revision is a source for new dispatch snapshots."""
        with self.store.connection() as con:
            row = con.execute('SELECT * FROM plans WHERE id=?', (plan_id,)).fetchone()
            require(row and row['status'] == 'confirmed', '计划已回顾、撤回或不存在，请刷新计划清单', 'PLAN_INACTIVE', 409)
            require(type(revision) is int and revision == row['revision'],
                    '计划版本已更新，请刷新并核对最新版本', 'REVISION_CONFLICT', 409)
            info = self._plan_info(con, row)
            require(not info['readonly_reason'], info['readonly_reason'], 'PLAN_READONLY', 409)
            state = json.loads(row['state_json'])
            require(state.get('trains') and info['op_count'], '该安排没有可生成运输快照的生产工序')
            state['plan_date'] = row['plan_date']
            return state

    def confirm_plan(self, state, prepared, data):
        request_id = data.get('request_id')
        kind = 'confirm_plan'
        with self.store.write() as con:
            retry = self._retry(con, request_id, kind, data)
            if retry:
                return retry
            plan_id = data.get('plan_id') or uuid4().hex
            old = con.execute('SELECT * FROM plans WHERE id=?', (plan_id,)).fetchone()
            if old:
                require(data.get('base_revision') == old['revision'], '计划已改变，请重新载入后修改', 'REVISION_CONFLICT', 409)
                require(old['status'] == 'confirmed', '已回顾或撤回的计划不能覆盖，请新建当日安排')
                require(not con.execute('SELECT 1 FROM reviews WHERE plan_id=?', (plan_id,)).fetchone(), '已有回顾草稿，请先完成回顾，不能覆盖原计划')
                revision = old['revision'] + 1
                con.execute('UPDATE assignments SET active=0 WHERE plan_id=?', (plan_id,))
                con.execute('UPDATE allocations SET active=0 WHERE plan_id=?', (plan_id,))
            else:
                require(not data.get('plan_id'), '原计划不存在，请刷新')
                revision = 1
                con.execute('INSERT INTO plans VALUES(?,?,?,?,?,?)', (plan_id, prepared['plan_date'], revision, 'confirmed', dumps(state), now()))
            con.execute('UPDATE plans SET plan_date=?,revision=?,state_json=? WHERE id=?', (prepared['plan_date'], revision, dumps(state), plan_id))
            con.execute('INSERT INTO plan_versions VALUES(?,?,?,?)', (plan_id, revision, dumps(prepared['operations']), now()))
            checked_batches = set()
            for operation in prepared['operations']:
                task = self._task(con, operation['task_id'])
                if task['batch_id'] not in checked_batches:
                    self._require_editable_batch(con, task['batch_id'])
                    checked_batches.add(task['batch_id'])
                require(task['status'] != 'needs_review', f"{task['name']} 的来源或适用车厢待核对，请在待办池确认", 'TASK_NEEDS_REVIEW')
                require(set(operation['cars']) <= set(task['remaining_cars']), f"{task['name']} 存在已完成或不适用车厢")
                require(not (set(operation['cars']) & set(task['scheduled_cars'])), f"{task['name']} 的所选车厢已有有效安排，请先回顾或撤回", 'ASSIGNMENT_CONFLICT', 409)
                con.execute('INSERT INTO assignments VALUES(?,?,?,?,?,?,1)', (uuid4().hex, plan_id, operation['task_id'],
                            dumps(sorted(operation['cars'])), operation['start_hour'], operation['end_hour']))
            requirements = set()
            for spec in self.material_specs(prepared):
                rid = digest([spec['batch_id'], spec['key']])
                con.execute('INSERT OR IGNORE INTO requirements VALUES(?,?,?,?,?,?,?,?)',
                            (rid, spec['batch_id'], spec['key'], spec['name'], spec['code'], spec['unit'], spec['qty'], dumps(spec['source'])))
                con.execute('INSERT OR IGNORE INTO task_requirements VALUES(?,?)', (spec['task_id'], rid))
                requirements.add(rid)
            for rid in requirements:
                req = con.execute('SELECT * FROM requirements WHERE id=?', (rid,)).fetchone()
                if req['required_qty'] is None or not req['unit']:
                    continue  # A production plan is valid; unresolved delivery quantities remain blocked.
                available = self._remaining(con, rid, exclude_plan=plan_id)
                if available > 0:
                    con.execute('INSERT INTO allocations(id,plan_id,requirement_id,planned_qty) VALUES(?,?,?,?) '
                                'ON CONFLICT(plan_id,requirement_id) DO UPDATE SET planned_qty=excluded.planned_qty,active=1',
                                (uuid4().hex, plan_id, rid, quantity(available)))
            if old:
                # No actuals/review can exist during replanning; remove superseded zero allocations.
                con.execute('DELETE FROM allocations WHERE plan_id=? AND active=0', (plan_id,))
            result = {'plan_id': plan_id, 'revision': revision, 'plan_date': prepared['plan_date'], 'status': 'confirmed',
                      'review_url': f'/completion-review?plan_id={plan_id}'}
            self._history(con, plan_id, 'plan_confirmed', {'revision': revision, 'state': state})
            self._remember(con, request_id, kind, data, result)
        return result

    def _remaining(self, con, requirement_id, exclude_plan=None):
        req = con.execute('SELECT required_qty FROM requirements WHERE id=?', (requirement_id,)).fetchone()
        if req is None or req[0] is None:
            return None
        spent = Decimal(0)
        for row in con.execute('SELECT * FROM allocations WHERE requirement_id=?', (requirement_id,)):
            if row['plan_id'] == exclude_plan:
                continue
            spent += Decimal(row['delivered_qty'])
            if row['active']:
                spent += Decimal(row['planned_qty']) - Decimal(row['delivered_qty'])
        return max(Decimal(0), Decimal(req[0]) - spent)

    def record_history(self, con, entity_id, kind, payload):
        self._history(con, entity_id, kind, payload)

    def batch_catalog_diff_context(self, batch_id):
        if not batch_id:
            return set(), {}
        with self.store.connection() as con:
            scoped = {r[0] for r in con.execute(
                "SELECT process_id FROM tasks WHERE batch_id=? AND scope_json!='[]' AND needs_review=0",
                (batch_id,),
            )}
            prior = {r['process_id']: json.loads(r['catalog_json']) for r in con.execute(
                'SELECT * FROM tasks WHERE batch_id=? AND id NOT IN (SELECT value FROM metadata WHERE key LIKE ?)',
                (batch_id, 'retired:%'),
            )}
        return scoped, prior

    def resolve_catalog_tasks(self, batch_id, config, catalog):
        with self.store.connection() as con:
            for item in catalog:
                src = item['source']
                row = con.execute(
                    'SELECT task_id FROM task_aliases WHERE batch_id=? AND source_hash=? AND source_sheet=? AND process_id=?',
                    (batch_id, config[src + '_version_id'], config[src + '_sheet'], item['process_id']),
                ).fetchone()
                require(row, '当前解析结果与启用版本不符，请重新核对')
                task = self._task(con, row[0])
                item.update(
                    task_id=row[0],
                    scope_cars=task['cars'],
                    remaining_cars=task['remaining_cars'],
                    available_cars=task['available_cars'],
                    needs_review=task['status'] == 'needs_review',
                )

    def plan_status(self, plan_id):
        if not isinstance(plan_id, str) or not plan_id.strip():
            return None
        with self.store.connection() as con:
            row = con.execute('SELECT id, plan_date, revision, status FROM plans WHERE id=?', (plan_id.strip(),)).fetchone()
        return dict(row) if row else None

    def plans(self):
        with self.store.connection() as con:
            rows = con.execute('SELECT * FROM plans ORDER BY plan_date DESC,created_at DESC').fetchall()
            result = [self._plan_info(con, r) for r in rows]
        return {'plans': result}

    def _detail(self, con, plan_id):
        plan = con.execute('SELECT * FROM plans WHERE id=?', (plan_id,)).fetchone()
        require(plan is not None, '计划不存在', 'PLAN_NOT_FOUND', 404)
        operations = []
        for row in con.execute('SELECT a.*,t.name,t.process_id,t.source_sheet,t.batch_id,b.train_id FROM assignments a JOIN tasks t ON t.id=a.task_id '
                               'JOIN batches b ON b.id=t.batch_id WHERE a.plan_id=? AND a.active=1', (plan_id,)):
            operations.append({'assignment_id': row['id'], 'task_id': row['task_id'], 'train_id': row['train_id'], 'name': row['name'],
                               'cars': json.loads(row['cars_json']), 'start_hour': row['start_hour'], 'end_hour': row['end_hour'],
                               'batch_label': self._batch_name(con, row['batch_id']),
                               'source_label': f"{row['source_sheet']} · {'BOM' if row['process_id'].startswith('bom:') else '计划'}第{row['process_id'].split(':')[-1]}行",
                               'display_name': f"{row['train_id']}车 · {row['name']}"})
        deliveries = []
        op_names_by_req = {}
        for link in con.execute(
            'SELECT tr.requirement_id, t.name FROM task_requirements tr '
            'JOIN assignments asg ON asg.task_id=tr.task_id AND asg.plan_id=? AND asg.active=1 '
            'JOIN tasks t ON t.id=tr.task_id ORDER BY asg.rowid',
            (plan_id,),
        ):
            op_names_by_req.setdefault(link['requirement_id'], [])
            if link['name'] not in op_names_by_req[link['requirement_id']]:
                op_names_by_req[link['requirement_id']].append(link['name'])
        for row in con.execute('SELECT a.*,r.name,r.code,r.unit,r.required_qty,r.source_json,b.train_id FROM allocations a '
                               'JOIN requirements r ON r.id=a.requirement_id JOIN batches b ON b.id=r.batch_id WHERE a.plan_id=?', (plan_id,)):
            src = {}
            try:
                src = json.loads(row['source_json'] or '{}') if row['source_json'] else {}
            except (TypeError, ValueError):
                src = {}
            l2_name = str(src.get('l2_name') or '').strip()
            op_names = op_names_by_req.get(row['requirement_id'], [])
            package_name = ' / '.join(op_names) if op_names else (l2_name or '独立配送物料包')
            package_key = f"{row['train_id']}::{package_name}"
            deliveries.append({'allocation_id': row['id'], 'requirement_id': row['requirement_id'], 'train_id': row['train_id'],
                'name': row['name'], 'code': row['code'], 'unit': row['unit'], 'planned_qty': row['planned_qty'],
                'delivered_qty': row['delivered_qty'], 'received_qty': row['received_qty'], 'status': row['status'],
                'remaining_qty': quantity(Decimal(row['planned_qty']) - Decimal(row['delivered_qty'])),
                'package_key': package_key, 'package_name': package_name,
                'l2_name': l2_name, 'operation_names': op_names})
        row = con.execute('SELECT * FROM reviews WHERE plan_id=?', (plan_id,)).fetchone()
        review = dict(json.loads(row['payload_json']), version=row['version'], confirmed=bool(row['confirmed'])) if row else {
            'version': 0, 'confirmed': False, 'actual_date': plan['plan_date'], 'reason': '', 'production': [], 'deliveries': []}
        history = [dict(r, payload=json.loads(r['payload_json'])) for r in con.execute('SELECT * FROM history WHERE entity_id=? ORDER BY created_at', (plan_id,))]
        unresolved = [dict(r) for r in con.execute('SELECT DISTINCT r.id,r.name,r.unit,r.required_qty FROM requirements r '
                     'JOIN task_requirements tr ON tr.requirement_id=r.id JOIN assignments a ON a.task_id=tr.task_id '
                     'WHERE a.plan_id=? AND (r.required_qty IS NULL OR r.unit IS NULL OR r.unit=?)', (plan_id, ''))]
        effective = None
        if row and row['confirmed_json']:
            version = max((h['payload']['version'] for h in history if h['kind'] == 'review_confirm'
                           and 'version' in h['payload']), default=row['version'] if row['confirmed'] else None)
            effective = dict(json.loads(row['confirmed_json']), version=version, confirmed=True)
        return {'plan': self._plan_info(con, plan),
                'effective_review': effective, 'review': review, 'operations': operations, 'deliveries': deliveries, 'history': history,
                'unresolved_materials': unresolved}

    def detail(self, plan_id):
        with self.store.connection() as con:
            return self._detail(con, plan_id)

    def calendar(self, data):
        month = str(data.get('month') or date.today().isoformat()[:7])
        try:
            first = date.fromisoformat(month + '-01')
            require(len(month) == 7, '请选择有效月份')
        except (ValueError, TypeError):
            raise DataError('MONTH_REQUIRED', '请选择有效月份') from None
        train_id, batch_id = str(data.get('train_id') or ''), str(data.get('batch_id') or '')
        key = dumps(['actual-calendar-v1', self.store.revision(), month, train_id, batch_id])
        cached = self.store.cache_get(key)
        if cached is not None:
            return cached
        def empty_day(day):
            return {'date': f'{month}-{day:02d}', 'production': dict.fromkeys(sorted(STATUSES), 0),
                    'deliveries': dict.fromkeys(sorted(DELIVERY_STATUSES), 0), 'operations': 0,
                    'completed_operations': 0, 'plans': [], 'train_ids': []}
        days = {f'{month}-{d:02d}': empty_day(d) for d in range(1, month_calendar.monthrange(first.year, first.month)[1] + 1)}
        latest = None
        with self.store.connection() as con:
            batches = [{'batch_id': r['id'], 'train_id': r['train_id'], 'label': self._batch_name(con, r['id'])}
                       for r in con.execute('SELECT * FROM batches ORDER BY created_at, rowid')]
            operations = {r['id']: dict(r) for r in con.execute('SELECT a.id,t.batch_id,b.train_id FROM assignments a '
                'JOIN tasks t ON t.id=a.task_id JOIN batches b ON b.id=t.batch_id')}
            deliveries = {r['id']: dict(r) for r in con.execute('SELECT a.id,r.batch_id,b.train_id FROM allocations a '
                'JOIN requirements r ON r.id=a.requirement_id JOIN batches b ON b.id=r.batch_id')}
            def matches(meta):
                return meta and (not train_id or meta['train_id'] == train_id) and (not batch_id or meta['batch_id'] == batch_id)
            for row in con.execute('SELECT p.*,r.confirmed_json FROM plans p JOIN reviews r ON r.plan_id=p.id '
                                   'WHERE p.status<>? AND r.confirmed_json IS NOT NULL ORDER BY p.plan_date,p.created_at', ('withdrawn',)):
                # A saved correction draft must not replace the last confirmed actuals.
                actual = json.loads(row['confirmed_json'])
                prod = [p for p in actual['production'] if matches(operations.get(p['assignment_id']))]
                sent = [p for p in actual['deliveries'] if matches(deliveries.get(p['allocation_id']))]
                if not prod and not sent:
                    continue
                actual_date = actual['actual_date']
                latest = max(latest or actual_date, actual_date)
                if actual_date not in days:
                    continue
                target = days[actual_date]
                by_operation = {}
                for p in prod:
                    target['production'][p['status']] += 1
                    by_operation.setdefault(p['assignment_id'], []).append(p['status'])
                target['operations'] += len(by_operation)
                target['completed_operations'] += sum(all(s == 'completed' for s in values) for values in by_operation.values())
                for p in sent:
                    target['deliveries'][p['status']] += 1
                trains = {operations[p['assignment_id']]['train_id'] for p in prod} | {deliveries[p['allocation_id']]['train_id'] for p in sent}
                target['train_ids'] = sorted(set(target['train_ids']) | trains)
                info = self._plan_info(con, row)
                target['plans'].append({'plan_id': row['id'], 'display_name': info['display_name'],
                    'plan_date': row['plan_date'], 'actual_date': actual_date,
                    'completed_cars': sum(p['status'] == 'completed' for p in prod), 'total_cars': len(prod),
                    'delivery_lines': len(sent), 'review_url': f"/completion-review?plan_id={row['id']}"})
        result = {'month': month, 'days': list(days.values()), 'batches': batches, 'latest_actual_date': latest,
                  'basis': '已确认实际日期；更正草稿不计入；同工序按当日回顾的车厢范围统计'}
        self.store.cache_put(key, result)
        return result

    def _archive_meta(self, con, batch_id):
        row = con.execute('SELECT value FROM metadata WHERE key=?', ('archive:' + batch_id,)).fetchone()
        if not row:
            return {}
        try:
            obj = json.loads(row[0])
            return obj if isinstance(obj, dict) else {}
        except (TypeError, ValueError):
            return {}

    def _batch_progress_row(self, con, batch, assignments, reviews):
        bid = batch['id']
        tid = batch['train_id']
        tasks = [dict(r) for r in con.execute("SELECT * FROM tasks WHERE batch_id=? AND id NOT IN (SELECT value FROM metadata WHERE key LIKE 'retired:%') ORDER BY rowid", (bid,))]
        batch_assignments = {aid: a for aid, a in assignments.items() if a['batch_id'] == bid}
        assigned_tasks = {a['task_id'] for a in batch_assignments.values()}
        scope_tasks = [t for t in tasks if t['process_id'].startswith('plan:') or t['id'] in assigned_tasks]
        unknown = [t for t in scope_tasks if t['needs_review'] or not json.loads(t['scope_json'])]
        scope = {(t['id'], c) for t in scope_tasks if t not in unknown for c in json.loads(t['scope_json'])}
        latest, days = {}, {}
        for review in reviews:
            actual = json.loads(review['confirmed_json'])
            production = [p for p in actual['production'] if p['assignment_id'] in batch_assignments]
            if not production:
                continue
            day = days.setdefault(actual['actual_date'], {'date': actual['actual_date'],
                'production': dict.fromkeys(sorted(STATUSES), 0), 'plans': []})
            for p in production:
                pair = (batch_assignments[p['assignment_id']]['task_id'], p['car'])
                if pair in scope:
                    latest[pair] = (p['status'], actual['actual_date'])
                    day['production'][p['status']] += 1
            day['completed'] = sum(s[0] == 'completed' for s in latest.values())
            info = self._plan_info(con, review)
            day['plans'].append({'plan_id': review['id'], 'display_name': info['display_name'],
                                 'review_url': f"/completion-review?plan_id={review['id']}"})
        counts = {s: sum(v[0] == s for v in latest.values()) for s in sorted(STATUSES)}
        total, completed = len(scope), counts['completed']
        fully_completed = bool(total) and completed == total and not unknown
        dates = [a['plan_date'] for a in batch_assignments.values()] + list(days)
        start, end = (min(dates), max(dates)) if dates else (None, None)
        finish = max((v[1] for v in latest.values()), default=None) if fully_completed else None
        arch = self._archive_meta(con, bid)
        rec_count = con.execute('SELECT count(*) FROM archive_records WHERE batch_id=?', (bid,)).fetchone()[0]
        return {'train_id': tid, 'batch_id': bid, 'batch_label': self._batch_name(con, bid),
            'batch_status': batch['status'],
            'archived_at': arch.get('archived_at'),
            'delivered_date': arch.get('delivered_date'),
            'archive_note': arch.get('note', ''),
            'record_count': rec_count,
            'source_modes': sorted({json.loads(t['source_json']).get('source_mode', 'unknown') for t in tasks}),
            'start_date': start, 'end_date': end,
            'duration_days': (date.fromisoformat(end) - date.fromisoformat(start)).days + 1 if dates else 0,
            'total': total, 'completed': completed, 'remaining': total - completed,
            'unreported': total - len(latest), 'statuses': counts, 'unknown_tasks': len(unknown),
            'optional_tasks': len(tasks) - len(scope_tasks),
            'percent': round(completed * 100 / total, 1) if total else None,
            'status': 'completed' if fully_completed else 'needs_review' if unknown else 'in_progress' if latest else 'planned' if dates else 'unplanned',
            'completed_date': finish, 'last_actual_date': max(days, default=None),
            'created_at': batch['created_at'],
            'days': list(days.values())}

    def vehicle_progress(self, data):
        """One maintenance batch per train; unique task/car progress, read-only history."""
        train_ids = data.get('train_ids') or []
        selected = data.get('batch_ids') or {}
        batch_status = str(data.get('batch_status') or '').strip()
        require(isinstance(train_ids, list) and all(isinstance(t, str) for t in train_ids), '车辆筛选格式不正确')
        require(isinstance(selected, dict) and all(isinstance(k, str) and isinstance(v, str)
                for k, v in selected.items()), '检修批次筛选格式不正确')
        key = dumps(['vehicle-progress-v3', self.store.revision(), sorted(set(train_ids)), selected, batch_status])
        cached = self.store.cache_get(key)
        if cached is not None:
            return cached
        with self.store.connection() as con:
            batches = [dict(r) for r in con.execute('SELECT rowid,* FROM batches ORDER BY created_at DESC,rowid DESC')]
            chosen = {}
            for b in batches:
                tid = b['train_id']
                if train_ids and tid not in train_ids:
                    continue
                if batch_status and b['status'] != batch_status:
                    continue
                if tid in selected and selected[tid] != b['id']:
                    continue
                if tid not in chosen:
                    chosen[tid] = b
            for tid, bid in selected.items():
                require(any(b['id'] == bid and b['train_id'] == tid for b in batches), '车辆与检修批次不匹配')
            assignments = {r['id']: dict(r) for r in con.execute('SELECT a.*,p.plan_date,p.created_at,'
                't.batch_id FROM assignments a JOIN plans p ON p.id=a.plan_id JOIN tasks t ON t.id=a.task_id '
                "WHERE p.status<>'withdrawn' AND a.active=1")}
            reviews = [dict(r) for r in con.execute('SELECT p.*,r.confirmed_json FROM reviews r '
                "JOIN plans p ON p.id=r.plan_id WHERE p.status<>'withdrawn' AND r.confirmed_json IS NOT NULL")]
            reviews.sort(key=lambda r: (json.loads(r['confirmed_json'])['actual_date'], r['plan_date'], r['created_at'], r['id']))
            rows = [self._batch_progress_row(con, batch, assignments, reviews) for _, batch in sorted(chosen.items())]
            starts = [r['start_date'] for r in rows if r['start_date']]
            ends = [r['end_date'] for r in rows if r['end_date']]
            result = {'rows': rows, 'start_date': min(starts, default=None), 'end_date': max(ends, default=None),
                'batches': [{'batch_id': b['id'], 'train_id': b['train_id'], 'label': self._batch_name(con, b['id']), 'status': b['status']} for b in batches],
                'basis': '每车一行，同车默认最新检修批次；条长为首次有效生产安排至最后生产安排/确认实际的自然日跨度（首尾均计）。完成量按当前任务车厢范围去重，只采用最近确认回顾；待核对范围另列，未选BOM候选不计。空白日期表示无确认生产记录，配送补送不延长生产周期。'}
        self.store.cache_put(key, result)
        return result

    def review(self, data, confirm=False):
        plan_id = data.get('plan_id')
        kind = 'review_confirm' if confirm else 'review_save'
        with self.store.write() as con:
            retry = self._retry(con, data.get('request_id'), kind, data)
            if retry:
                return retry
            detail = self._detail(con, plan_id)
            require(not detail['plan']['readonly_reason'], detail['plan']['readonly_reason'], 'PLAN_READONLY', 409)
            require(detail['plan']['status'] != 'withdrawn', '已撤回计划不能回顾')
            current = con.execute('SELECT * FROM reviews WHERE plan_id=?', (plan_id,)).fetchone()
            version = current['version'] if current else 0
            require(data.get('base_version') == version, '回顾已被更新，请重新载入', 'REVISION_CONFLICT', 409)
            reason = str(data.get('reason') or '').strip()
            actual_date = civil_date(data.get('actual_date'))
            require(actual_date >= detail['plan']['plan_date'], '实际日期不能早于计划日期')
            if confirm and self.store.env_mode() != 'demo':
                from datetime import datetime
                from zoneinfo import ZoneInfo
                from persistence.local_store import ENV_MODE_LABELS
                today_cn = datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
                mode = self.store.env_mode()
                require(actual_date <= today_cn,
                        f"当前为{ENV_MODE_LABELS.get(mode, mode)}（{mode}），禁止确认未来日期（{actual_date} > 今日 {today_cn}）的完成实绩",
                        'FUTURE_ACTUAL_FORBIDDEN', 400)
            if confirm and current and current['confirmed_json']:
                require(reason, '更正已确认记录必须填写原因')
            production = data.get('production')
            deliveries = data.get('deliveries')
            require(isinstance(production, list) and isinstance(deliveries, list), '回顾明细格式不正确')
            expected = {(o['assignment_id'], c) for o in detail['operations'] for c in o['cars']}
            seen = set()
            clean_production = []
            for item in production:
                key = (item.get('assignment_id'), item.get('car'))
                require(type(item.get('car')) is int and key in expected and key not in seen, '工序或车厢重复、不属于本计划')
                require(item.get('status') in STATUSES, '工序完成状态无效')
                seen.add(key)
                clean_production.append({'assignment_id': key[0], 'car': key[1], 'status': item['status']})
            if confirm:
                require(seen == expected, '还有工序车厢未回顾，请逐项填写，不能默认完成或未完成')
                if any(i['status'] != 'completed' for i in clean_production):
                    require(reason, '未完成或受阻请填写原因')
            allocation_by_id = {a['allocation_id']: a for a in detail['deliveries']}
            seen = set()
            clean_deliveries = []
            for item in deliveries:
                aid = item.get('allocation_id')
                require(aid in allocation_by_id and aid not in seen, '配送记录重复或不属于本计划')
                seen.add(aid)
                old = allocation_by_id[aid]
                if not confirm:
                    status = item.get('status') or ''
                    require(status == '' or status in DELIVERY_STATUSES, '配送状态无效')
                    draft = {'allocation_id': aid, 'status': status}
                    for field in ('delivered_qty', 'received_qty'):
                        value = item.get(field)
                        draft[field] = '' if value in (None, '') else quantity(value)
                    clean_deliveries.append(draft)
                    continue
                delivered, received = quantity(item.get('delivered_qty')), quantity(item.get('received_qty'))
                status = item.get('status')
                require(status in DELIVERY_STATUSES, '配送状态无效')
                require(Decimal(received) <= Decimal(delivered) <= Decimal(old['planned_qty']), '须满足：签收数量 ≤ 送达数量 ≤ 本次配送数量')
                require(status != 'delivered' or Decimal(delivered) == Decimal(old['planned_qty']), '已送达状态要求本次数量全部送达')
                clean_deliveries.append({'allocation_id': aid, 'delivered_qty': delivered, 'received_qty': received, 'status': status})
            if confirm:
                require(seen == set(allocation_by_id), '还有配送明细未回顾，请逐项填写')
                if any(i['status'] != 'delivered' for i in clean_deliveries):
                    require(reason, '欠料、未配送或在途请填写原因')
            payload = {'actual_date': actual_date, 'reason': reason, 'production': clean_production, 'deliveries': clean_deliveries}
            confirmed_json = dumps(payload) if confirm else current['confirmed_json'] if current else None
            # Reversing an earlier confirmation after follow-up work exists must not overbook material.
            if confirm:
                for item in clean_deliveries:
                    con.execute('UPDATE allocations SET delivered_qty=?,received_qty=?,status=?,active=? WHERE id=?',
                                (item['delivered_qty'], item['received_qty'], item['status'], int(item['status'] == 'in_transit'), item['allocation_id']))
                for aid in allocation_by_id:
                    rid = allocation_by_id[aid]['requirement_id']
                    req = con.execute('SELECT required_qty FROM requirements WHERE id=?', (rid,)).fetchone()
                    used = sum((Decimal(r['planned_qty']) if r['active'] else Decimal(r['delivered_qty'])
                                for r in con.execute('SELECT * FROM allocations WHERE requirement_id=?', (rid,))), Decimal(0))
                    require(used <= Decimal(req[0]), '更正后与后续配送占用冲突，请先调整后续配送', 'DELIVERY_CONFLICT', 409)
                for item in clean_production:
                    # Do not rewrite an earlier result underneath subsequent planning.
                    assignment = con.execute('SELECT task_id FROM assignments WHERE id=?', (item['assignment_id'],)).fetchone()
                    previous_actual = con.execute('SELECT status,actual_date FROM car_actuals WHERE assignment_id=? AND car=?',
                                                  (item['assignment_id'], item['car'])).fetchone()
                    changed = previous_actual and (previous_actual['status'] != item['status'] or previous_actual['actual_date'] != actual_date)
                    if current and current['confirmed_json'] and changed:
                        subsequent = con.execute('SELECT a.cars_json FROM assignments a JOIN plans p ON p.id=a.plan_id '
                            'WHERE a.task_id=? AND a.plan_id<>? AND p.status<>? AND p.plan_date>=?',
                            (assignment[0], plan_id, 'withdrawn', detail['plan']['plan_date'])).fetchall()
                        require(not any(item['car'] in json.loads(a[0]) for a in subsequent),
                                '该车厢已有后续安排，请先撤回后续安排再更正', 'ACTUAL_CONFLICT', 409)
                    con.execute('INSERT INTO car_actuals VALUES(?,?,?,?) ON CONFLICT(assignment_id,car) DO UPDATE SET status=excluded.status,actual_date=excluded.actual_date',
                                (item['assignment_id'], item['car'], item['status'], actual_date))
                con.execute("UPDATE plans SET status='reviewed' WHERE id=?", (plan_id,))
            con.execute('INSERT INTO reviews VALUES(?,?,?,?,?,?) ON CONFLICT(plan_id) DO UPDATE SET '
                        'version=excluded.version,confirmed=excluded.confirmed,payload_json=excluded.payload_json,confirmed_json=excluded.confirmed_json,updated_at=excluded.updated_at',
                        (plan_id, version + 1, int(confirm), dumps(payload), confirmed_json, now()))
            self._history(con, plan_id, kind, dict(payload, version=version + 1))
            result = self._detail(con, plan_id)
            if confirm:
                op_meta = {o['assignment_id']: o for o in detail['operations']}
                returned_map = {}
                for item in clean_production:
                    if item['status'] == 'completed':
                        continue
                    op = op_meta.get(item['assignment_id']) or {}
                    key = op.get('task_id') or item['assignment_id']
                    entry = returned_map.setdefault(key, {
                        'task_id': op.get('task_id'),
                        'train_id': op.get('train_id'),
                        'name': op.get('name') or op.get('display_name') or '',
                        'cars': [],
                    })
                    if item['car'] not in entry['cars']:
                        entry['cars'].append(item['car'])
                for entry in returned_map.values():
                    entry['cars'].sort()
                result['returned_to_backlog'] = list(returned_map.values())
            self._remember(con, data['request_id'], kind, data, result)
        return result

    def withdraw(self, data):
        require(str(data.get('reason') or '').strip(), '请填写撤回原因')
        with self.store.write() as con:
            row = con.execute('SELECT * FROM plans WHERE id=?', (data.get('plan_id'),)).fetchone()
            require(row and row['revision'] == data.get('revision'), '计划版本已改变', 'REVISION_CONFLICT', 409)
            readonly = self._plan_info(con, row)['readonly_reason']
            require(not readonly, readonly, 'PLAN_READONLY', 409)
            require(not con.execute('SELECT 1 FROM reviews WHERE plan_id=?', (row['id'],)).fetchone(), '已有回顾记录，不能撤回原计划')
            con.execute("UPDATE plans SET status='withdrawn',revision=revision+1 WHERE id=?", (row['id'],))
            con.execute('UPDATE allocations SET active=0 WHERE plan_id=?', (row['id'],))
            self._history(con, row['id'], 'plan_withdrawn', data)
        return {'withdrawn': True}

    def update_plan(self, data):
        plan_id = str(data.get('plan_id') or '').strip()
        require(bool(plan_id), '缺少计划 ID')
        new_date = data.get('plan_date')
        new_label = data.get('label')
        require(new_date is not None or new_label is not None, '请指定要调整的计划日期或名称')
        if new_date is not None:
            new_date = civil_date(new_date)
        clean_label = None
        if new_label is not None:
            clean_label = str(new_label).strip()
            require(len(clean_label) <= 100, '计划名称不能超过 100 个字符')
        with self.store.write() as con:
            row = con.execute('SELECT * FROM plans WHERE id=?', (plan_id,)).fetchone()
            require(row is not None, '计划不存在', 'PLAN_NOT_FOUND', 404)
            readonly = self._plan_info(con, row)['readonly_reason']
            require(not readonly, readonly, 'PLAN_READONLY', 409)
            if data.get('revision') is not None:
                require(row['revision'] == data.get('revision'), '计划版本已改变，请刷新后再调整', 'REVISION_CONFLICT', 409)
            if new_date is not None and new_date != row['plan_date']:
                rev = con.execute('SELECT confirmed_json FROM reviews WHERE plan_id=?', (plan_id,)).fetchone()
                require(not (rev and rev['confirmed_json']), '已正式确认实绩的计划不能直接修改计划日期；如需更正请点击「更正本次回顾」调整实际日期')
            state = json.loads(row['state_json'])
            target_date = new_date if new_date is not None else row['plan_date']
            state['plan_date'] = target_date
            if clean_label is not None:
                if clean_label:
                    state['custom_label'] = clean_label
                else:
                    state.pop('custom_label', None)
            next_rev = int(row['revision']) + 1
            con.execute('UPDATE plans SET plan_date=?, revision=?, state_json=? WHERE id=?',
                        (target_date, next_rev, dumps(state), plan_id))
            con.execute('INSERT INTO plan_versions VALUES(?,?,?,?)', (plan_id, next_rev, dumps(state), now()))
            self._history(con, plan_id, 'plan_updated', dict(
                old_date=row['plan_date'], plan_date=target_date, label=clean_label,
                reason=str(data.get('reason') or '').strip(), revision=next_rev))
            detail = self._detail(con, plan_id)
        self.store.clear_cache()
        return detail

    def delete_plan(self, data):
        plan_id = str(data.get('plan_id') or '').strip()
        require(bool(plan_id), '缺少计划 ID')
        with self.store.write() as con:
            row = con.execute('SELECT * FROM plans WHERE id=?', (plan_id,)).fetchone()
            require(row is not None, '计划不存在', 'PLAN_NOT_FOUND', 404)
            readonly = self._plan_info(con, row)['readonly_reason']
            require(not readonly, readonly, 'PLAN_READONLY', 409)
            rev = con.execute('SELECT confirmed_json FROM reviews WHERE plan_id=?', (plan_id,)).fetchone()
            if rev and rev['confirmed_json']:
                require(data.get('confirmed') is True, '该计划已正式确认实绩，彻底删除将同时清除实绩记录并释放车厢回待办池，请二次确认', 'DELETE_REVIEWED_CONFIRM', 409)
            con.execute('DELETE FROM car_actuals WHERE assignment_id IN (SELECT id FROM assignments WHERE plan_id=?)', (plan_id,))
            con.execute('DELETE FROM reviews WHERE plan_id=?', (plan_id,))
            con.execute('DELETE FROM allocations WHERE plan_id=?', (plan_id,))
            con.execute('DELETE FROM assignments WHERE plan_id=?', (plan_id,))
            con.execute('DELETE FROM plan_versions WHERE plan_id=?', (plan_id,))
            con.execute('DELETE FROM plans WHERE id=?', (plan_id,))
            self._history(con, plan_id, 'plan_deleted', dict(
                plan_date=row['plan_date'], status=row['status'], reason=str(data.get('reason') or '').strip()))
        self.store.clear_cache()
        return {'deleted': True, 'plan_id': plan_id}

    def supplement(self, data):
        require(str(data.get('reason') or '').strip(), '请填写补送或退回原因')
        delta = data.get('delta')
        try:
            delta = Decimal(str(delta))
        except Exception:
            raise DataError('QUANTITY_INVALID', '调整量必须是有效十进制数') from None
        require(delta.is_finite() and delta != 0, '调整量必须是非零有限数')
        with self.store.write() as con:
            retry = self._retry(con, data.get('request_id'), 'supplement', data)
            if retry:
                return retry
            row = con.execute('SELECT * FROM requirements WHERE id=?', (data.get('requirement_id'),)).fetchone()
            require(row and row['required_qty'] is not None, '需求数量尚未确认')
            self._require_editable_batch(con, row['batch_id'])
            revised = Decimal(row['required_qty']) + delta
            used = Decimal(row['required_qty']) - self._remaining(con, row['id'])
            require(revised >= used, '调整后需求不能少于已送达及已占用量')
            con.execute('UPDATE requirements SET required_qty=? WHERE id=?', (quantity(revised), row['id']))
            self._history(con, row['id'], 'requirement_adjusted', data)
            result = {'adjusted': True}
            self._remember(con, data['request_id'], 'supplement', data, result)
        return result

    def materials(self):
        result = []
        with self.store.connection() as con:
            for row in con.execute('SELECT r.*,b.train_id,b.label FROM requirements r JOIN batches b ON b.id=r.batch_id ORDER BY b.train_id,r.name'):
                allocations = con.execute('SELECT * FROM allocations WHERE requirement_id=?', (row['id'],)).fetchall()
                delivered = sum((Decimal(a['delivered_qty']) for a in allocations), Decimal(0))
                reserved = sum((Decimal(a['planned_qty']) - Decimal(a['delivered_qty']) for a in allocations if a['active']), Decimal(0))
                available = self._remaining(con, row['id'])
                result.append({'requirement_id': row['id'], 'name': row['name'], 'code': row['code'], 'unit': row['unit'],
                               'train_id': row['train_id'], 'batch_label': self._batch_name(con, row['batch_id']), 'required_qty': row['required_qty'],
                               'delivered_qty': quantity(delivered), 'reserved_qty': quantity(reserved),
                               'available_qty': quantity(available) if available is not None else None})
        return {'materials': result}

    def resolve_material(self, data):
        amount = quantity(data.get('qty'))
        unit = str(data.get('unit') or '').strip()
        require(unit and len(unit) <= 40 and str(data.get('reason') or '').strip(), '请填写数量、单位及核对依据')
        with self.store.write() as con:
            row = con.execute('SELECT * FROM requirements WHERE id=?', (data.get('requirement_id'),)).fetchone()
            require(row, '物料需求不存在')
            self._require_editable_batch(con, row['batch_id'])
            require(not con.execute('SELECT 1 FROM allocations WHERE requirement_id=?', (row['id'],)).fetchone(),
                    '已有配送历史，不能直接覆盖数量或单位；请用补送调整')
            con.execute('UPDATE requirements SET required_qty=?,unit=? WHERE id=?', (amount, unit, row['id']))
            self._history(con, row['id'], 'material_resolved', data)
        return {'resolved': True}

    def dispatch_material(self, data):
        """Independent shortage/supplement delivery, even after production has finished."""
        plan_date = civil_date(data.get('plan_date'))
        amount = Decimal(quantity(data.get('qty')))
        require(amount > 0, '配送数量应大于零')
        with self.store.write() as con:
            retry = self._retry(con, data.get('request_id'), 'dispatch_material', data)
            if retry:
                return retry
            row = con.execute('SELECT r.*,b.train_id FROM requirements r JOIN batches b ON b.id=r.batch_id WHERE r.id=?', (data.get('requirement_id'),)).fetchone()
            require(row and row['required_qty'] is not None and row['unit'], '需求数量或单位待确认')
            self._require_editable_batch(con, row['batch_id'])
            require(amount <= self._remaining(con, row['id']), '超过当前可安排配送数量，请刷新', 'DELIVERY_CONFLICT', 409)
            plan_id = uuid4().hex
            state = {'plan_kind': 'material_only', 'trains': [{'train_id': row['train_id'], 'batch_id': row['batch_id']}],
                     'reason': str(data.get('reason') or '欠料/补送独立配送')}
            con.execute('INSERT INTO plans VALUES(?,?,?,?,?,?)', (plan_id, plan_date, 1, 'confirmed', dumps(state), now()))
            con.execute('INSERT INTO plan_versions VALUES(?,?,?,?)', (plan_id, 1, dumps(state), now()))
            con.execute('INSERT INTO allocations(id,plan_id,requirement_id,planned_qty) VALUES(?,?,?,?)',
                        (uuid4().hex, plan_id, row['id'], quantity(amount)))
            result = {'plan_id': plan_id, 'revision': 1, 'plan_date': plan_date, 'status': 'confirmed',
                      'review_url': f'/completion-review?plan_id={plan_id}'}
            self._history(con, plan_id, 'material_dispatched', data)
            self._remember(con, data['request_id'], 'dispatch_material', data, result)
        return result

    def migrate(self):
        imported, skipped, issues = 0, 0, []
        skip_dirs = {'delivery_drafts', 'cad-workbench', 'cad-layer-reviews', 'cad-raw-overlays'}
        proj_dir = self.store.root / 'projects'
        map_paths = [
            p for p in ( sorted(proj_dir.rglob('*.json')) if proj_dir.is_dir() else [] )
            if not (set(p.relative_to(proj_dir).parts[:-1]) & skip_dirs)
        ]
        groups = [('legacy_drafts', self.store.root / 'projects' / 'delivery_drafts', '*.json'),
                  ('legacy_replays', self.store.root / 'outputs' / 'plant_cases' / 'saved_replays', '*.bundle.json'),
                  ('input_excel', self.store.root / '系统输入', '*.xlsx'),
                  ('legacy_maps', self.store.root / 'projects', '*.json')]
        for kind, folder, pattern in groups:
            paths = map_paths if kind == 'legacy_maps' else folder.glob(pattern)
            for path in sorted(paths):
                if path.name.startswith('~$'):
                    continue
                if kind == 'legacy_maps' and 'delivery_drafts' in path.relative_to(folder).parts[:-1]:
                    continue
                try:
                    raw = path.read_bytes()
                    sha = hashlib.sha256(raw).hexdigest()
                    relative = str(path.relative_to(self.store.root))
                    with self.store.connection() as con:
                        old = con.execute('SELECT source_hash FROM migrations WHERE source_path=?', (relative,)).fetchone()
                    if old and old[0] == sha:
                        skipped += 1
                        continue
                    if kind == 'input_excel':
                        self.store.archive(path, kind, raw=raw)
                        with self.store.write() as con:
                            con.execute('INSERT INTO migrations VALUES(?,?,?,?) ON CONFLICT(source_path) DO UPDATE SET '
                                        'source_hash=excluded.source_hash,created_at=excluded.created_at', (relative, sha, kind, now()))
                        imported += 1
                        continue
                    value = json.loads(raw.decode('utf-8-sig'))
                    require(isinstance(value, dict), '不是对象格式')
                    if kind == 'legacy_maps' and not isinstance(value.get('layout'), dict):
                        continue
                    self.store.archive(path, kind, raw=raw)
                    self.store.reference_document(kind, relative, sha)
                    if kind == 'legacy_drafts' and isinstance(value.get('state'), dict):
                        self.store.reference_document('delivery_drafts', value.get('draft_name') or path.stem, sha)
                    with self.store.write() as con:
                        con.execute('INSERT INTO migrations VALUES(?,?,?,?) ON CONFLICT(source_path) DO UPDATE SET '
                                    'source_hash=excluded.source_hash,created_at=excluded.created_at', (relative, sha, kind, now()))
                    imported += 1
                except (OSError, ValueError, KeyError) as exc:
                    issues.append({'path': str(path), 'message': str(exc)})
        return {'imported': imported, 'skipped': skipped, 'issues': issues}

    def _archive_eligibility(self, con, summary):
        # Include material-only plans and unfinished corrections. A confirmed
        # prior version still counts as actuals while its correction is a draft.
        bid = summary['batch_id']
        count, pending = con.execute(
            "SELECT count(*),count(CASE WHEN p.status='confirmed' OR v.confirmed=0 THEN 1 END) "
            "FROM plans p LEFT JOIN reviews v ON v.plan_id=p.id WHERE p.status<>'withdrawn' AND p.id IN ("
            "SELECT a.plan_id FROM assignments a JOIN tasks t ON t.id=a.task_id WHERE t.batch_id=? AND a.active=1 "
            "UNION SELECT a.plan_id FROM allocations a JOIN requirements r ON r.id=a.requirement_id WHERE r.batch_id=?)",
            (bid, bid)).fetchone()
        reason = ''
        if summary['batch_status'] != 'active':
            reason = '仅在修批次可办理交付'
        elif 'builtin_demo' in summary['source_modes'] and self.store.env_mode() == 'production':
            reason = '正式生产库不能归档演示批次'
        elif pending:
            reason = f'尚有 {pending} 份待回顾计划或未提交更正，请先处理'
        elif summary['unknown_tasks']:
            reason = f"有 {summary['unknown_tasks']} 道工序范围待核对，请先在待办池核对"
        elif not summary['total']:
            reason = '尚无可核实的工序车厢范围'
        elif summary['remaining']:
            reason = f"尚有 {summary['remaining']} 项工序车厢未完工，请先完成排产和实绩回顾"
        summary.update(plan_count=count, pending_plan_count=pending, can_archive=not reason, archive_block_reason=reason)

    def archive_list(self, data):
        train_filter = str((data or {}).get('train_id') or '').strip()
        with self.store.connection() as con:
            batches = [dict(r) for r in con.execute('SELECT rowid,* FROM batches ORDER BY created_at DESC,rowid DESC')]
            assignments = {r['id']: dict(r) for r in con.execute('SELECT a.*,p.plan_date,p.created_at,'
                't.batch_id FROM assignments a JOIN plans p ON p.id=a.plan_id JOIN tasks t ON t.id=a.task_id '
                "WHERE p.status<>'withdrawn' AND a.active=1")}
            reviews = [dict(r) for r in con.execute('SELECT p.*,r.confirmed_json FROM reviews r '
                "JOIN plans p ON p.id=r.plan_id WHERE p.status<>'withdrawn' AND r.confirmed_json IS NOT NULL")]
            reviews.sort(key=lambda r: (json.loads(r['confirmed_json'])['actual_date'], r['plan_date'], r['created_at'], r['id']))
            active_batches, archived_batches = [], []
            for batch in batches:
                if train_filter and batch['train_id'] != train_filter:
                    continue
                row = self._batch_progress_row(con, batch, assignments, reviews)
                self._archive_eligibility(con, row)
                if batch['status'] == 'archived':
                    archived_batches.append(row)
                elif batch['status'] == 'active':
                    active_batches.append(row)
            archived_batches.sort(key=lambda r: (r.get('delivered_date') or '', r.get('archived_at') or '', r.get('end_date') or ''), reverse=True)
            active_batches.sort(key=lambda r: (r.get('end_date') or '', r.get('last_actual_date') or '', r.get('created_at') or ''), reverse=True)
            total_records = con.execute('SELECT count(*) FROM archive_records').fetchone()[0]
        return {'active_batches': active_batches, 'archived_batches': archived_batches, 'total_records': total_records}

    def archive_batch(self, data):
        batch_id = str((data or {}).get('batch_id') or '').strip()
        require(bool(batch_id), '缺少要归档的车辆批次 ID')
        delivered_date = str((data or {}).get('delivered_date') or '').strip()
        if delivered_date:
            delivered_date = civil_date(delivered_date)
        else:
            delivered_date = date.today().isoformat()
        note = str((data or {}).get('note') or '').strip()
        require(len(note) <= 300, '归档备注不能超过 300 字')
        with self.store.write() as con:
            batch = con.execute('SELECT * FROM batches WHERE id=?', (batch_id,)).fetchone()
            require(batch is not None, '检修批次不存在', 'BATCH_NOT_FOUND', 404)
            require(batch['status'] != 'archived', '该车辆批次已归档，无需重复归档')
            summary = self.archive_detail({'batch_id': batch_id})['summary']
            require(summary['can_archive'], summary['archive_block_reason'], 'ARCHIVE_NOT_READY', 409)
            require(delivered_date >= summary['completed_date'], '交付日期不能早于实际完工日期')
            meta = {'archived_at': now(), 'delivered_date': delivered_date, 'note': note}
            con.execute("UPDATE batches SET status='archived' WHERE id=?", (batch_id,))
            con.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)', ('archive:' + batch_id, dumps(meta)))
            self._history(con, batch_id, 'batch_archived', dict(meta, train_id=batch['train_id']))
        self.store.clear_cache()
        return {'archived': True, 'batch_id': batch_id, 'train_id': batch['train_id'], **meta}

    def unarchive_batch(self, data):
        batch_id = str((data or {}).get('batch_id') or '').strip()
        require(bool(batch_id), '缺少要恢复的车辆批次 ID')
        reason = str((data or {}).get('reason') or '').strip()
        with self.store.write() as con:
            batch = con.execute('SELECT * FROM batches WHERE id=?', (batch_id,)).fetchone()
            require(batch is not None, '检修批次不存在', 'BATCH_NOT_FOUND', 404)
            require(batch['status'] == 'archived', '该车辆批次当前未处于归档状态')
            con.execute("UPDATE batches SET status='active' WHERE id=?", (batch_id,))
            con.execute('DELETE FROM metadata WHERE key=?', ('archive:' + batch_id,))
            self._history(con, batch_id, 'batch_unarchived', {'train_id': batch['train_id'], 'reason': reason})
        self.store.clear_cache()
        return {'unarchived': True, 'batch_id': batch_id, 'train_id': batch['train_id']}

    def archive_detail(self, data):
        batch_id = str((data or {}).get('batch_id') or '').strip()
        require(bool(batch_id), '缺少车辆批次 ID')
        with self.store.connection() as con:
            batch = con.execute('SELECT rowid,* FROM batches WHERE id=?', (batch_id,)).fetchone()
            require(batch is not None, '检修批次不存在', 'BATCH_NOT_FOUND', 404)
            batch_dict = dict(batch)
            assignments = {r['id']: dict(r) for r in con.execute('SELECT a.*,p.plan_date,p.created_at,'
                't.batch_id FROM assignments a JOIN plans p ON p.id=a.plan_id JOIN tasks t ON t.id=a.task_id '
                "WHERE p.status<>'withdrawn' AND a.active=1 AND t.batch_id=?", (batch_id,))}
            reviews = [dict(r) for r in con.execute('SELECT p.*,r.confirmed_json FROM reviews r '
                "JOIN plans p ON p.id=r.plan_id WHERE p.status<>'withdrawn' AND r.confirmed_json IS NOT NULL")]
            reviews.sort(key=lambda r: (json.loads(r['confirmed_json'])['actual_date'], r['plan_date'], r['created_at'], r['id']))
            summary = self._batch_progress_row(con, batch_dict, assignments, reviews)
            self._archive_eligibility(con, summary)
            plan_rows = con.execute(
                "SELECT DISTINCT p.* FROM plans p JOIN assignments a ON a.plan_id=p.id "
                "JOIN tasks t ON t.id=a.task_id WHERE t.batch_id=? AND a.active=1 AND p.status<>'withdrawn' "
                "ORDER BY p.plan_date DESC, p.created_at DESC",
                (batch_id,),
            ).fetchall()
            plans = []
            for p in plan_rows:
                info = self._plan_info(con, p)
                rev = con.execute('SELECT confirmed_json FROM reviews WHERE plan_id=?', (p['id'],)).fetchone()
                actual_date = None
                completed_cars, total_cars = 0, 0
                if rev and rev['confirmed_json']:
                    actual = json.loads(rev['confirmed_json'])
                    actual_date = actual.get('actual_date')
                    prod = [item for item in actual.get('production', []) if item['assignment_id'] in assignments]
                    total_cars = len(prod)
                    completed_cars = sum(1 for item in prod if item.get('status') == 'completed')
                plans.append(dict(info, actual_date=actual_date, completed_cars=completed_cars, total_cars=total_cars))
            task_rows = con.execute(
                "SELECT id FROM tasks WHERE batch_id=? AND id NOT IN (SELECT value FROM metadata WHERE key LIKE 'retired:%') ORDER BY rowid",
                (batch_id,),
            ).fetchall()
            tasks = []
            for tr in task_rows:
                tk = self._task(con, tr[0])
                if tk['process_id'].startswith('plan:') or tk['completed_cars'] or tk['scheduled_cars']:
                    tasks.append({
                        'task_id': tk['task_id'], 'name': tk['name'], 'process_id': tk['process_id'],
                        'cars': tk['cars'], 'completed_cars': tk['completed_cars'],
                        'remaining_cars': tk['remaining_cars'], 'status': tk['status'],
                    })
            records = [dict(r) for r in con.execute(
                'SELECT id, batch_id, train_id, title, record_type, file_name, mime_type, size_bytes, content_hash, notes, uploaded_at '
                'FROM archive_records WHERE batch_id=? ORDER BY uploaded_at DESC',
                (batch_id,),
            )]
        return {'summary': summary, 'plans': plans, 'tasks': tasks, 'records': records}

    def upload_archive_record(self, data):
        payload = data or {}
        batch_id = str(payload.get('batch_id') or '').strip()
        train_id = str(payload.get('train_id') or '').strip().removesuffix('车')
        title = str(payload.get('title') or '').strip()
        record_type = str(payload.get('record_type') or 'delivery_sheet').strip() or 'delivery_sheet'
        raw_name = str(payload.get('file_name') or '').strip()
        mime_type = str(payload.get('mime_type') or 'application/octet-stream').strip() or 'application/octet-stream'
        notes = str(payload.get('notes') or '').strip()
        content_b64 = payload.get('content_base64')
        require(bool(raw_name), '请提供记录单文件名')
        safe_name = re.sub(r'[\\/:*?"<>|]+', '_', raw_name.split('/')[-1].split('\\')[-1]).strip()
        require(bool(safe_name) and len(safe_name) <= 180, '文件名无效或过长')
        if not title:
            title = safe_name
        require(len(title) <= 120, '记录单标题不能超过 120 字')
        require(len(notes) <= 400, '备注不能超过 400 字')
        require(isinstance(content_b64, str) and bool(content_b64.strip()), '缺少记录单文件内容（content_base64）')
        b64_clean = content_b64.split(',', 1)[1] if content_b64.startswith('data:') and ',' in content_b64 else content_b64
        try:
            raw_bytes = base64.b64decode(b64_clean, validate=True)
        except Exception:
            raise DataError('INVALID_BASE64', '记录单文件内容编码无效') from None
        require(0 < len(raw_bytes) <= 20 * 1024 * 1024, '记录单文件不能为空且不能超过 20 MB')
        content_hash = hashlib.sha256(raw_bytes).hexdigest()
        with self.store.write() as con:
            if batch_id:
                batch = con.execute('SELECT * FROM batches WHERE id=?', (batch_id,)).fetchone()
                require(batch is not None, '关联的车辆批次不存在', 'BATCH_NOT_FOUND', 404)
            else:
                require(bool(train_id), '请指定关联的车辆批次（batch_id）或车号（train_id）')
                if train_id.isdecimal():
                    train_id = f'{int(train_id):02d}'
                batch = con.execute(
                    "SELECT * FROM batches WHERE train_id=? ORDER BY CASE WHEN status='archived' THEN 0 ELSE 1 END, created_at DESC LIMIT 1",
                    (train_id,),
                ).fetchone()
                require(batch is not None, f'未找到 {train_id} 车对应的检修批次', 'BATCH_NOT_FOUND', 404)
                batch_id = batch['id']
            resolved_train = batch['train_id']
            con.execute('INSERT OR IGNORE INTO objects VALUES(?,?)', (content_hash, raw_bytes))
            record_id = uuid4().hex
            uploaded_at = now()
            con.execute(
                'INSERT INTO archive_records VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (record_id, batch_id, resolved_train, title, record_type, safe_name, mime_type, len(raw_bytes), content_hash, notes, uploaded_at),
            )
            self._history(con, batch_id, 'archive_record_uploaded', {
                'record_id': record_id, 'train_id': resolved_train, 'title': title, 'file_name': safe_name, 'size_bytes': len(raw_bytes),
            })
        return {
            'record': {
                'id': record_id, 'batch_id': batch_id, 'train_id': resolved_train, 'title': title,
                'record_type': record_type, 'file_name': safe_name, 'mime_type': mime_type,
                'size_bytes': len(raw_bytes), 'content_hash': content_hash, 'notes': notes, 'uploaded_at': uploaded_at,
            }
        }

    def list_archive_records(self, data):
        payload = data or {}
        batch_id = str(payload.get('batch_id') or '').strip()
        train_id = str(payload.get('train_id') or '').strip().removesuffix('车')
        if train_id.isdecimal():
            train_id = f'{int(train_id):02d}'
        with self.store.connection() as con:
            rows = con.execute(
                'SELECT r.id, r.batch_id, r.train_id, r.title, r.record_type, r.file_name, r.mime_type, '
                'r.size_bytes, r.content_hash, r.notes, r.uploaded_at, b.status AS batch_status '
                'FROM archive_records r JOIN batches b ON b.id=r.batch_id '
                'WHERE (?="" OR r.batch_id=?) AND (?="" OR r.train_id=?) '
                'ORDER BY r.uploaded_at DESC',
                (batch_id, batch_id, train_id, train_id),
            ).fetchall()
            items = [dict(r, batch_label=self._batch_name(con, r['batch_id'])) for r in rows]
        return {'records': items}

    def download_archive_record(self, data):
        record_id = str((data or {}).get('record_id') or '').strip()
        require(bool(record_id), '缺少记录单 ID')
        with self.store.connection() as con:
            row = con.execute(
                'SELECT r.*, o.body FROM archive_records r JOIN objects o ON o.hash=r.content_hash WHERE r.id=?',
                (record_id,),
            ).fetchone()
            require(row is not None, '记录单不存在', 'RECORD_NOT_FOUND', 404)
        return {
            'id': row['id'], 'batch_id': row['batch_id'], 'train_id': row['train_id'],
            'title': row['title'], 'record_type': row['record_type'],
            'file_name': row['file_name'], 'mime_type': row['mime_type'], 'size_bytes': row['size_bytes'],
            'notes': row['notes'], 'uploaded_at': row['uploaded_at'],
            'content_base64': base64.b64encode(bytes(row['body'])).decode('ascii'),
        }

    def delete_archive_record(self, data):
        record_id = str((data or {}).get('record_id') or '').strip()
        require(bool(record_id), '缺少记录单 ID')
        with self.store.write() as con:
            row = con.execute('SELECT * FROM archive_records WHERE id=?', (record_id,)).fetchone()
            require(row is not None, '记录单不存在', 'RECORD_NOT_FOUND', 404)
            con.execute('DELETE FROM archive_records WHERE id=?', (record_id,))
            self._history(con, row['batch_id'], 'archive_record_deleted', {'record_id': record_id, 'file_name': row['file_name']})
        return {'deleted': True, 'record_id': record_id}

    def dispatch(self, route, data):
        if route == 'archive/list':
            return self.archive_list(data)
        if route == 'archive/archive-batch':
            return self.archive_batch(data)
        if route == 'archive/unarchive-batch':
            return self.unarchive_batch(data)
        if route == 'archive/detail':
            return self.archive_detail(data)
        if route == 'archive/upload-record':
            return self.upload_archive_record(data)
        if route == 'archive/records':
            return self.list_archive_records(data)
        if route == 'archive/download-record':
            return self.download_archive_record(data)
        if route == 'archive/delete-record':
            return self.delete_archive_record(data)
        if route == 'completion/vehicle-progress':
            return self.vehicle_progress(data)
        if route == 'completion/calendar':
            return self.calendar(data)
        if route == 'backlog/list':
            return self.backlog(data)
        if route == 'backlog/get':
            return self.task(data.get('task_id'))
        if route == 'backlog/batches':
            return self.batches(data.get('train_id'))
        if route == 'backlog/materials':
            return self.materials()
        if route == 'backlog/set-scope':
            return self.set_scope(data)
        if route == 'backlog/update-task':
            return self.update_task(data)
        if route == 'backlog/delete-task':
            return self.retire_task(data)
        if route == 'backlog/bind-source':
            return self.bind_source(data)
        if route == 'completion/plans':
            return self.plans()
        if route == 'completion/detail':
            return self.detail(data.get('plan_id'))
        if route in ('completion/save', 'completion/confirm'):
            return self.review(data, route.endswith('/confirm'))
        if route == 'completion/withdraw':
            return self.withdraw(data)
        if route == 'completion/update-plan':
            return self.update_plan(data)
        if route == 'completion/delete-plan':
            return self.delete_plan(data)
        if route == 'completion/supplement':
            return self.supplement(data)
        if route == 'completion/dispatch':
            return self.dispatch_material(data)
        if route == 'completion/resolve-material':
            return self.resolve_material(data)
        if route == 'data/status':
            return self.store.status()
        if route == 'data/set-env-mode':
            return self.store.set_env_mode(data.get('env_mode'), dataset_label=data.get('dataset_label'))
        if route == 'data/backup':
            return self.store.backup()
        if route == 'data/delete-backup':
            return self.store.delete_backup(data.get('name'))
        if route == 'data/rename-backup':
            return self.store.rename_backup(data.get('name'), data.get('new_name'))
        if route == 'data/clear-cache':
            return self.store.clear_cache()
        if route == 'data/restore':
            return self.store.restore(data.get('name'), data.get('confirmed'))
        if route == 'data/migrate':
            return self.migrate()
        raise DataError('UNKNOWN_ENDPOINT', '未知数据操作', 404)
