"""Detached two-process acceptance with an isolated copy of a seeded database."""
import os
import json
import threading
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError
import sqlite3
import subprocess
import shutil
import sys
from pathlib import Path
from uuid import uuid4


def detached():
    root=Path(__file__).resolve().parents[1]
    dest=Path(os.environ['LOGISTICS_TEST_DATA_ROOT'])/'单库验收'
    source=Path(os.environ.get('FLOW_DB',root/'data/logistics.sqlite3')).resolve()
    (dest/'data').mkdir(parents=True)
    for item in root.glob('*.py'):
        shutil.copy2(item,dest)
    for name in ('commands','domain','delivery_input','storage','solvers','ui'):
        shutil.copytree(root/name,dest/name,ignore=shutil.ignore_patterns('__pycache__'))
    (dest/'examples').mkdir()
    shutil.copy2(root/'examples/20米仓库.json',dest/'examples')
    shutil.copy2(__file__,dest/'accept.py')
    with sqlite3.connect(source.as_uri()+'?mode=ro',uri=True) as src,sqlite3.connect(dest/'data/logistics.sqlite3') as db:
        src.backup(db)
    print('仅程序、内置空场景和数据库',dest)
    env={k:v for k,v in os.environ.items() if k not in ('LOGISTICS_DATA_DIR','LOGISTICS_TEST_DATA_ROOT','FLOW_DB','PYTHONPATH')}
    for phase in ('solve','resume'):
        subprocess.run([sys.executable,'-X','utf8','-u','accept.py',phase],cwd=dest,env=env,check=True,timeout=60)


def prepare_trains(w):
    sources = w.dispatch('library/list', {})['bindings']
    trains=[]
    for slot,number in zip('AB',['06','07']):
        a=next(x for x in sources if x['train_id']==number)
        req=dict(a,new_batch=True,batch_id=None,slot=slot)
        preview=w.dispatch('library/preview',req)
        enabled=w.dispatch('library/activate',dict(req,preview_hash=preview['preview_hash']))
        current=w.dispatch('delivery/daily/load',dict(req,batch_id=enabled['batch_id'],new_batch=False))
        item=next(i for i in current['catalog'] if i['name']=='客室空调机组安装')
        if item['needs_review']:
            w.dispatch('backlog/set-scope',dict(task_id=item['task_id'],cars=[1],reason='单库合成验收仅安排1车厢'))
        trains.append(dict(slot=slot,train_id=number,batch_id=enabled['batch_id'],source_id=current['source_id'],
                           maintenance_day=1,selections=[dict(process_id=item['process_id'],cars=[1],start_hour=2,end_hour=4,delivery_name='')]))
    return trains


def prepare_template(w):
    preset=w.dispatch('delivery/presets', {})['defaults']
    p=preset['synthetic_overlay']
    p.pop('vehicle',None)
    p.update(pickup_id='STORE',delivery_id='STATION',pickup_name='物料库-发料接入点',delivery_name='车体检修区-全列接驳点',
             end_s=37800,due_s=34200,load_s=180,unload_s=180,
             vehicles=[dict(id=v['spec_id']+'_1',type_id=v['type_id'],capacity_kg=v['capacity_kg'],speed_mps=v['speed_mps'],depot_name=v['depot_name'])
                       for v in preset['depot_field_preset']['fleet_specs'] if v.get('enabled')],
             map_binding=dict(map_path=preset['default_map_path'],pickup_name='物料库-发料接入点',delivery_name='车体检修区-全列接驳点',routing_mode='strict_ground_aisle',speed_mps=1.5))
    return w.dispatch('parameters/save',dict(name='示范车间联调',overlay_params=p,solver=dict(engine='ortools_cpsat',time_limit_s=5)))


def solve(w):
    trains = prepare_trains(w)
    template = prepare_template(w)
    state=dict(plan_date='2027-03-01',trains=trains,parameter_version_id=template['id'])
    conf=w.dispatch('delivery/daily/confirm',dict(state=state,request_id=uuid4().hex))
    state['confirmed_plan_id']=conf['plan_id']
    print('已确认', conf['plan_id'])
    built=w.dispatch('delivery/daily/build',state)
    assert built['ready'],str(built)[:650]
    loaded=w.dispatch('plant/load_case',dict(case_id='delivery:'+built['snapshot_id']))
    opts=dict(problem_id=loaded['problem_id'],input_hash=loaded['input_hash'],**template['solver'])
    report=w.dispatch('plant/preflight',opts)
    assert report['ready'],[c for c in report['checks'] if c['status']=='blocked']
    solved=w.dispatch('plant/solve',opts)
    print('求解',solved['status'],solved['independent_validation']['valid'])
    assert solved['status']=='FEASIBLE' and solved['independent_validation']['valid']
    w.dispatch('plant/save_replay',dict(name='重启验收',run_id=solved['run_id']))


def resume(w):
    replay=w.dispatch('plant/load_case',dict(case_id='saved:重启验收.bundle.json'))
    assert replay['saved_result']['independent_validation']['valid']
    runs = w.dispatch('runs/list', {})['items']
    row = next(r for r in runs if r.get('run_id') == replay['saved_result']['run_id'])
    restored = w.dispatch('runs/get', {'id': row['id']})
    assert restored['result']['input_hash'] == restored['request']['problem']['input_hash']
    pid=replay['provenance']['confirmed_plan_id']
    d=w.dispatch('completion/detail', {'plan_id': pid})
    assert d['deliveries'] and len(d['operations'])==2
    prod=[dict(assignment_id=o['assignment_id'],car=c,status='completed' if i==0 else 'not_started')
          for i,o in enumerate(d['operations']) for c in o['cars']]
    deliveries=[dict(allocation_id=a['allocation_id'],delivered_qty=a['planned_qty'],received_qty=a['planned_qty'],status='delivered') for a in d['deliveries']]
    w.dispatch('completion/confirm',dict(plan_id=pid,request_id=uuid4().hex,base_version=d['review']['version'],
               reason='跨日续排测试',actual_date='2027-03-01',production=prod,deliveries=deliveries))
    tasks={x['task_id']:x for x in w.dispatch('backlog/list',{})['tasks']}
    for i,o in enumerate(d['operations']):
        assert (1 in tasks[o['task_id']]['remaining_cars'])==bool(i)
    print('重启回放、确认回顾和次日待办通过',len(deliveries))


class Client:
    def __init__(self, port):
        self.url = f'http://127.0.0.1:{port}/api/'
        self.opener = build_opener(ProxyHandler({}))
        with self.opener.open(self.url + 'portal/bootstrap', timeout=5) as response:
            self.token = json.load(response)['token']

    def dispatch(self, route, data):
        req = Request(self.url + route, json.dumps(data).encode(),
                      {'Content-Type': 'application/json', 'X-Editor-Token': self.token})
        try:
            with self.opener.open(req, timeout=30) as response:
                return json.load(response)
        except HTTPError as exc:
            raise RuntimeError(route, exc.read().decode()[:500]) from exc


if __name__ == '__main__':
    if len(sys.argv) == 1:
        detached()
    else:
        import app
        import run_store
        app.WORKSPACE = app.Workspace()
        run_store.recover(app.WORKSPACE.delivery.local_store)
        with app.bind_server(app.Handler, int(os.environ.get('FLOW_PORT', '0'))) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                client = Client(server.server_port)
                status = client.dispatch('data/status', {})
                assert Path(status['database_path']).resolve() == (Path.cwd() / 'data/logistics.sqlite3').resolve()
                print('进程', os.getpid(), sys.argv[1], client.url, status['database_id'])
                (solve if sys.argv[1] == 'solve' else resume)(client)
            finally:
                server.shutdown()
