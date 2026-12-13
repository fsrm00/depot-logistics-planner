"""Record a solver request before starting computation. No long transactions."""
from uuid import uuid4
from persistence.local_store import digest, now, require, DurableMapping


def parameters(store, route, data):
    if route=='list':
        return dict(items=[store.get_document('parameters',k) for k in reversed(store.document_keys('parameters'))])
    if route=='archive':
        key=str(data.get('id','')).strip()
        require(key in store.document_keys('parameters'),'参数版本不存在')
        item=dict(store.get_document('parameters',key))
        item['archived']=bool(data.get('archived',True))
        item['updated_at']=now()
        store.put_document('parameters',key,item)
        return item
    require(route=='save','未知参数操作')
    name=str(data.get('name','')).strip()
    overlay=data.get('overlay_params')
    solver=data.get('solver',{})
    require(name and isinstance(overlay,dict) and isinstance(solver,dict),'参数模板格式无效')
    require(set(solver)<=set(('engine','time_limit_s','use_greedy_hint','num_workers')) and
            solver.get('engine','ortools_cpsat') in ('ortools_cpsat','greedy_baseline') and
            0.5<=float(solver.get('time_limit_s',6))<=60 and type(solver.get('num_workers',4)) is int and
            1<=solver.get('num_workers',4)<=16 and isinstance(solver.get('use_greedy_hint',True),bool),'引擎、时限或线程数无效')
    path=overlay.get('map_binding',{}).get('map_path')
    if path:
        require(path.startswith('dbmap:') and path[6:] in store.document_keys('native_maps'),'请选择库内地图')
    key=digest([name,overlay,solver])
    if key in store.document_keys('parameters'):
        existing=dict(store.get_document('parameters',key))
        if existing.get('archived'):
            existing['archived']=False
            existing['updated_at']=now()
            store.put_document('parameters',key,existing)
        return existing
    item=dict(id=key,name=name,created_at=now(),overlay_params=overlay,solver=solver)
    store.put_document('parameters',key,item)
    return item


def connect(workspace, store, kind):
    workspace.store=store
    workspace.kind=kind
    workspace.problems=DurableMapping(store,kind+'_problems')
    workspace.results=DurableMapping(store,kind+'_results')
    if kind=='grid':
        workspace._run_views=DurableMapping(store,'grid_views')


def recover(store):
    for key in store.document_keys('runs'):
        item=store.get_document('runs',key)
        if item['status']=='running':
            store.put_document('runs',key,dict(item,status='interrupted',ended_at=now()))
    store.prune_orphan_objects()


def run(store, kind, request, calculate):
    key=uuid4().hex
    store.put_document('run_inputs',key,request)
    item=dict(id=key,kind=kind,status='running',created_at=now())
    store.put_document('runs',key,item)
    try:
        result=calculate(key)
        store.put_document('run_outputs',key,result)
        item.update(status=result['status'],run_id=result['run_id'])
        return result
    except Exception as exc:
        status_val = 'cancelled' if getattr(exc, 'code', '') == 'SOLVE_CANCELLED' else 'failed'
        item.update(status=status_val,error=str(exc))
        raise
    finally:
        store.put_document('runs',key,dict(item,ended_at=now()))
