"""Workbook upload, parsing cache registration, and batch catalog binding service."""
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



def bind(planner, result, request, bom, mapping, action):
    store=planner.owner.local_store
    prod=ProductionData(store)
    train=result['train_id']
    rows=prod.batches(train)['batches']
    batch=None if request.get('new_batch') else request.get('batch_id') or next((r['batch_id'] for r in rows if r['status']=='active'),None)
    current=next((b for b in bindings(store) if b['batch_id']==batch),None)
    config={k:result[k] for k in ('train_id','plan_sheet','bom_sheet','reconciliation_resolutions')}
    for kind in ('plan','bom'):
        config[kind+'_version_id']=result['sources'][kind]['sha256']
        config[kind+'_path']='dbfile:'+config[kind+'_version_id']
    config['mapping_version_id']=digest(mapping)
    version=digest(config)
    config.update(source_id=version,batch_id=batch)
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
        if not current or current['source_id']!=version:
            prod.register_catalog(result,dict(request,batch_id=batch),bom,mapping,binding=config)
            return
    require(current and current['source_id']==version,'请先在基础信息域核对并启用该车的资料版本','SOURCE_NOT_ACTIVE',409)
    result.update(batch_id=batch,batch_label=next(r['label'] for r in rows if r['batch_id']==batch),bom_confirmed=True)
    prod.resolve_catalog_tasks(batch, config, result['catalog'])
