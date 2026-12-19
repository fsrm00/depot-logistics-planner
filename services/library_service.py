"""Workbook upload, parsing cache registration, and batch catalog binding service."""
from datetime import date, timedelta
import hashlib
from pathlib import Path
import re

from delivery_input.bom_parser import parse_bom
from delivery_input.plan_parser import parse_plan
from persistence.local_store import StoredFile, cached_parse, digest, now, require
from persistence.production_repo import ProductionData
from persistence.workbook_repo import bindings


def upload(store, kind, name, raw):
    require(kind in ('plan','bom') and name.lower().endswith('.xlsx'), '请选择计划或 BOM 的 xlsx 文件')
    sha=hashlib.sha256(raw).hexdigest()
    stored=StoredFile('dbfile:'+sha,raw)
    try:
        parsed=cached_parse(store,kind,stored,parse_plan if kind=='plan' else parse_bom)
        sheets=[s.name if kind=='plan' else s['name'] for s in parsed['sheets']]
    except Exception as exc:
        raise ValueError('工作簿解析失败 '+str(exc)) from exc
    require(sheets,'没有可用工作表')
    item=dict(id=sha,kind=kind,name=Path(name).name,sheets=sheets,created_at=now())
    key=kind+':'+sha
    if key in store.document_keys('workbooks'):
        return store.get_document('workbooks',key)
    with store.write() as con:
        if store.has_document_in_tx(con, 'workbooks', key):
            return store.get_document_in_tx(con, 'workbooks', key)
        store.archive_bytes_in_tx(con, item['name'], kind, raw)
        store.put_document_in_tx(con, 'workbooks', key, item)
        ProductionData(store).record_history(con, sha, 'workbook_parsed', item)
    return item



def _apply_plan_calendar(result, options):
    """Project a batch calendar onto a fresh catalog, never the shared workbook cache."""
    start = options.get('plan_start_date') or ''
    rebase = options.get('rebase_plan', False)
    require(isinstance(rebase, bool), '请明确是否仅按通用计划天数重排')
    require(start or not rebase, '按天数重排前请填写通用计划第 1 天日期')
    if not start:
        return {}  # Keep existing source hashes stable for ordinary dated workbooks.
    try:
        anchor = date.fromisoformat(start)
        if start != anchor.isoformat():
            raise ValueError
    except (TypeError, ValueError):
        require(False, '通用计划第 1 天须为有效日期，例如 2026-12-15')

    days = result['days']
    numbers = [d['number'] for d in days]
    by_position = (not all(n and n > 0 for n in numbers)
                   or any(a >= b for a, b in zip(numbers, numbers[1:])))
    projected = {}
    for day in days:
        if day['date_iso'] and not rebase:
            continue
        offset = day['index'] if by_position else day['number']
        require(offset <= (date.max - anchor).days + 1, '通用计划日期超出范围，请核对起点和天数')
        iso = (anchor + timedelta(days=offset - 1)).isoformat()
        day.update(original_date_iso=day['date_iso'], date_iso=iso, relative_day=offset)
        projected[day['index']] = day
    for item in result['catalog']:
        for scope in item.get('schedule', []):
            for part in scope.get('daily_slices', []):
                day = projected.get(part['day_index'])
                if day:
                    part.update(original_date_iso=part['date_iso'], date_iso=day['date_iso'],
                                relative_day=day['relative_day'], date_kind='relative')
    result.update(plan_start_date=start, rebase_plan=rebase,
                  day_number_fallback=bool(projected and by_position))
    return {'plan_start_date': start, 'rebase_plan': rebase}


def bind(planner, result, request, bom, mapping, action):
    store=planner.owner.local_store
    prod=ProductionData(store)
    train=result['train_id']
    rows=prod.batches(train)['batches']
    batch=None if request.get('new_batch') else request.get('batch_id') or next((r['batch_id'] for r in rows if r['status']=='active'),None)
    current=next((b for b in bindings(store) if b['batch_id']==batch),None)
    config={k:result[k] for k in ('train_id','plan_sheet','bom_sheet','reconciliation_resolutions')}
    # Loading, including an inline BOM correction, always uses the activated
    # batch calendar. Only the preview/activate workflow can change it.
    calendar = current if current and (action == 'load' or 'plan_start_date' not in request) else request
    config.update(_apply_plan_calendar(result, calendar))
    for kind in ('plan','bom'):
        config[kind+'_version_id']=result['sources'][kind]['sha256']
        config[kind+'_path']='dbfile:'+config[kind+'_version_id']
    config['mapping_version_id']=digest(mapping)
    version=digest(config)
    # Keep the confirmation flag out of the source identity. The selected
    # worksheet can be an automatic fallback, even after activation.
    config.update(source_id=version, batch_id=batch, bom_confirmed=result['bom_confirmed'])
    if current and action=='load' and current['source_id']!=version:
        same_sources = all(
            current.get(k) == config.get(k)
            for k in ('train_id', 'plan_sheet', 'bom_sheet', 'plan_version_id', 'bom_version_id')
        )
        if request.get('inline_reconcile') is True and same_sources:
            prod.register_catalog(result, dict(request, batch_id=batch), bom, mapping, binding=config)
            current = config
        else:
            require(False,'资料版本已变化，请在基础信息域重新核对')
    result.update(source_id=version,mapping_version_id=config['mapping_version_id'])
    if action in ('preview','activate'):
        scoped, prior = prod.batch_catalog_diff_context(batch)
        new={r['process_id']:r for r in result['catalog']}
        diff=dict(added=[new[k]['name'] for k in sorted(new.keys()-prior.keys())],
                  removed=[prior[k]['name'] for k in sorted(prior.keys()-new.keys())],
                  changed=[new[k]['name'] for k in sorted(prior.keys()&new.keys()) if new[k]!=prior[k]],
                  unresolved=[r['name'] for r in new.values() if r['source']=='plan' and r['process_id'] not in scoped and not any(sc.get('cars') for sc in r['schedule'])])
        result['diff']=diff
        result['bom_lines']=[n.as_dict() for sh in bom['sheets'] if sh['name']==result['bom_sheet'] for n in sh['nodes']]
        result['preview_hash']=digest([current,config,diff,request.get('new_batch',False)])
        if action=='preview':
            return
        require(result['preview_hash']==request.get('preview_hash'),'版本已变化，请重新预览','STALE_PREVIEW',409)
        match=re.search(r'(\d{1,2})\s*车',result['plan_sheet'])
        require(not match or int(match[1])==int(train) or request.get('cross_train_confirmed') is True,
                '车号与计划工作表不一致，请显式确认跨车复用')
        if not current or current['source_id']!=version or (result['bom_confirmed'] and current.get('bom_confirmed') is False):
            prod.register_catalog(result,dict(request,batch_id=batch),bom,mapping,binding=config)
            return
    require(current and current['source_id']==version,'请先在基础信息域核对并启用该车的资料版本','SOURCE_NOT_ACTIVE',409)
    result.update(batch_id=batch, batch_label=next(r['label'] for r in rows if r['batch_id']==batch))
    # A load may omit the worksheet explicitly chosen at activation, or
    # include the fallback name copied from a saved draft. Trust the binding.
    result['bom_confirmed'] = current.get('bom_confirmed', True)
    prod.resolve_catalog_tasks(batch, config, result['catalog'])


def list_library(store):
    from persistence.workbook_repo import sources
    files = sources(store)
    active_raw = bindings(store)
    closed_raw = []
    for raw in store.list_metadata_prefix('closed_binding:'):
        try:
            closed_raw.append(__import__('json').loads(raw))
        except Exception:
            pass
    with store.connection() as con:
        batch_map = {
            r['id']: dict(r)
            for r in con.execute('SELECT id, train_id, label, status, created_at FROM batches').fetchall()
        }
        usage_map = {}
        for r in con.execute(
            'SELECT t.batch_id, COUNT(DISTINCT a.plan_id) AS plan_count '
            'FROM tasks t JOIN assignments a ON a.task_id=t.id GROUP BY t.batch_id'
        ).fetchall():
            usage_map[r['batch_id']] = int(r['plan_count'])
        for r in con.execute(
            'SELECT rq.batch_id, COUNT(DISTINCT al.plan_id) AS plan_count '
            'FROM requirements rq JOIN allocations al ON al.requirement_id=rq.id GROUP BY rq.batch_id'
        ).fetchall():
            usage_map[r['batch_id']] = max(usage_map.get(r['batch_id'], 0), int(r['plan_count']))

    def enrich(item, default_status):
        bid = item.get('batch_id')
        b = batch_map.get(bid) or {}
        out = dict(item)
        out['batch_label'] = b.get('label') or (f"{out.get('train_id', '')}车 · {str(bid or '')[:6]}" if bid else '未记录')
        out['batch_status'] = b.get('status') or default_status
        out['plan_count'] = usage_map.get(bid, 0)
        return out

    active_list = [enrich(b, 'active') for b in active_raw]
    closed_list = [enrich(b, 'closed') for b in closed_raw]
    return dict(files=files, bindings=active_list, closed_bindings=closed_list)


def rename_workbook(store, kind, workbook_id, new_name):
    require(kind in ('plan', 'bom'), '资料类别无效')
    sha = str(workbook_id or '').strip()
    key = kind + ':' + sha
    require(key in store.document_keys('workbooks'), '工作簿不存在')
    clean = str(new_name or '').strip()
    require(1 <= len(clean) <= 120, '新文件名称须为 1 至 120 个字符')
    require(not any(c in '/\\:*?"<>|' or ord(c) < 32 for c in clean),
            '新文件名称不能包含 / \\ : * ? " < > | 或控制字符')
    if not clean.lower().endswith('.xlsx'):
        clean += '.xlsx'
    with store.write() as con:
        item = dict(store.get_document_in_tx(con, 'workbooks', key))
        old_name = item.get('name', '')
        item['name'] = clean
        item['updated_at'] = now()
        store.put_document_in_tx(con, 'workbooks', key, item)
        ProductionData(store).record_history(con, sha, 'workbook_renamed', dict(kind=kind, old_name=old_name, name=clean))
    store.clear_cache()
    return item


def delete_workbook(store, kind, workbook_id):
    require(kind in ('plan', 'bom'), '资料类别无效')
    sha = str(workbook_id or '').strip()
    key = kind + ':' + sha
    require(key in store.document_keys('workbooks'), '工作簿不存在')
    in_use = [
        f"{b.get('train_id', '?')}车（{b.get(kind + '_sheet', '')}）"
        for b in bindings(store, include_archived=True)
        if b.get(kind + '_version_id') == sha
    ]
    require(not in_use, '该工作簿正被已启用或已归档车辆使用：' + '、'.join(in_use) + '；请先切换或删除/停用对应车辆绑定后再删', 'WORKBOOK_IN_USE', 409)
    with store.write() as con:
        item = store.get_document_in_tx(con, 'workbooks', key)
        store.delete_document_in_tx(con, 'workbooks', key)
        other_kind = 'bom' if kind == 'plan' else 'plan'
        still_workbook = store.has_document_in_tx(con, 'workbooks', other_kind + ':' + sha)
        still_bom = bool(con.execute('SELECT 1 FROM bom_lines WHERE source_hash=? LIMIT 1', (sha,)).fetchone())
        still_task = bool(con.execute('SELECT 1 FROM tasks WHERE source_hash=? LIMIT 1', (sha,)).fetchone())
        still_map = bool(con.execute('SELECT 1 FROM mappings WHERE source_hash=? LIMIT 1', (sha,)).fetchone())
        if not (still_workbook or still_bom or still_task or still_map):
            con.execute('DELETE FROM files WHERE hash=?', (sha,))
            store._delete_unreferenced_object(con, sha)
        ProductionData(store).record_history(con, sha, 'workbook_deleted', dict(kind=kind, name=item.get('name', '')))
    store.clear_cache()
    return dict(deleted=True, id=sha, kind=kind)


def rename_batch(store, batch_id, label):
    bid = str(batch_id or '').strip()
    clean = str(label or '').strip()
    require(bool(bid), '缺少检修批次 ID')
    require(bool(clean) and len(clean) <= 80, '批次名称须为 1～80 个字符')
    with store.write() as con:
        row = con.execute('SELECT * FROM batches WHERE id=?', (bid,)).fetchone()
        require(row is not None, '检修批次不存在')
        con.execute('UPDATE batches SET label=? WHERE id=?', (clean, bid))
        ProductionData(store).record_history(con, bid, 'batch_renamed', dict(old_label=row['label'], label=clean))
    store.clear_cache()
    return dict(batch_id=bid, train_id=row['train_id'], label=clean, status=row['status'])


def delete_binding(store, batch_id, mode='delete'):
    bid = str(batch_id or '').strip()
    require(bool(bid), '缺少检修批次 ID')
    require(mode in ('delete', 'close'), '操作类型无效')
    with store.write() as con:
        row = con.execute('SELECT * FROM batches WHERE id=?', (bid,)).fetchone()
        require(row is not None, '检修批次不存在')
        require(row['status'] != 'archived', '已归档批次请先恢复在修')
        if mode == 'close':
            raw_binding = con.execute('SELECT value FROM metadata WHERE key=?', ('binding:' + bid,)).fetchone()
            require(raw_binding is not None, '该批次未处于已启用状态')
            con.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)', ('closed_binding:' + bid, raw_binding['value']))
            con.execute('DELETE FROM metadata WHERE key=?', ('binding:' + bid,))
            con.execute("UPDATE batches SET status='closed' WHERE id=?", (bid,))
            ProductionData(store).record_history(con, bid, 'batch_closed', dict(train_id=row['train_id'], label=row['label']))
            result = dict(closed=True, batch_id=bid, train_id=row['train_id'])
        else:
            has_assign = bool(con.execute(
                'SELECT 1 FROM assignments a JOIN tasks t ON t.id=a.task_id WHERE t.batch_id=? LIMIT 1', (bid,)
            ).fetchone())
            has_alloc = bool(con.execute(
                'SELECT 1 FROM allocations al JOIN requirements r ON r.id=al.requirement_id WHERE r.batch_id=? LIMIT 1', (bid,)
            ).fetchone())
            require(not (has_assign or has_alloc),
                    '该车辆批次已有排产或配送计划记录，不能直接删除；请改用「停用」隐藏，或先在实绩回顾中删除关联计划后再删',
                    'BATCH_HAS_PLANS', 409)
            con.execute('DELETE FROM task_aliases WHERE batch_id=?', (bid,))
            con.execute('DELETE FROM task_requirements WHERE task_id IN (SELECT id FROM tasks WHERE batch_id=?) '
                        'OR requirement_id IN (SELECT id FROM requirements WHERE batch_id=?)', (bid, bid))
            con.execute('DELETE FROM requirements WHERE batch_id=?', (bid,))
            con.execute("DELETE FROM metadata WHERE key IN (SELECT 'retired:' || id FROM tasks WHERE batch_id=?)", (bid,))
            con.execute('DELETE FROM tasks WHERE batch_id=?', (bid,))
            con.execute('DELETE FROM mappings WHERE batch_id=?', (bid,))
            con.execute('DELETE FROM metadata WHERE key IN (?,?)', ('binding:' + bid, 'closed_binding:' + bid))
            con.execute('DELETE FROM batches WHERE id=?', (bid,))
            ProductionData(store).record_history(con, bid, 'batch_deleted', dict(train_id=row['train_id'], label=row['label']))
            result = dict(deleted=True, batch_id=bid, train_id=row['train_id'])
    store.clear_cache()
    return result


def restore_batch(store, batch_id):
    bid = str(batch_id or '').strip()
    require(bool(bid), '缺少检修批次 ID')
    with store.write() as con:
        row = con.execute('SELECT * FROM batches WHERE id=?', (bid,)).fetchone()
        require(row is not None, '检修批次不存在')
        raw_closed = con.execute('SELECT value FROM metadata WHERE key=?', ('closed_binding:' + bid,)).fetchone()
        require(raw_closed is not None, '未找到可恢复的停用绑定记录')
        con.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)', ('binding:' + bid, raw_closed['value']))
        con.execute('DELETE FROM metadata WHERE key=?', ('closed_binding:' + bid,))
        con.execute("UPDATE batches SET status='active' WHERE id=?", (bid,))
        ProductionData(store).record_history(con, bid, 'batch_restored', dict(train_id=row['train_id'], label=row['label']))
    store.clear_cache()
    return dict(restored=True, batch_id=bid, train_id=row['train_id'])
