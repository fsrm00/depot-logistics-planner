"""Real HTTP drawing/save/reopen/grid compile/solve/audit with bounded scenario suites."""
import argparse
from copy import deepcopy
import datetime
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
import traceback
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.check_runtime import run_root as _run_root  # noqa: E402


def main():
    import app
    from benchmark_scene import canonical
    from grid_validation import validate_result
    from tools.grid_fixtures import PAIR, SOURCE, WALL_COL, import_operations, wall_cells

    parser = argparse.ArgumentParser()
    parser.add_argument('--group', choices=['A','B','C'], required=True)
    parser.add_argument('--run-root', type=Path,
                        default=_run_root('grid_runs') / datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    args = parser.parse_args()
    output = args.run_root
    evidence = output / ('evidence_'+args.group)
    evidence.mkdir(parents=True, exist_ok=False)
    started = time.perf_counter()
    report = dict(group=args.group, start=datetime.datetime.now().astimezone().isoformat(), checks=[], cli=[])
    exchanges, operations = [], []
    sources = [SOURCE, *SOURCE.parent.glob('*_problem_snapshot.json'), *SOURCE.parent.glob('*_solve_result.json')]
    originals = {str(path):hashlib.sha256(path.read_bytes()).hexdigest() for path in sources}

    def deny_original(event, arguments):
        if event == 'open' and isinstance(arguments[0], (str, bytes)):
            name = str(arguments[0]).replace('\\','/').lower()
            if name.endswith(('/c101_vroom.txt','/benchmark_case.json')):
                raise PermissionError('S5 compile must use saved drawing scene, not original text/case')

    sys.addaudithook(deny_original)
    app.WORKSPACE = app.Workspace()
    server = app.ThreadingHTTPServer(('127.0.0.1',0), app.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f'http://127.0.0.1:{server.server_port}'
    report['origin'] = origin
    state = None
    exit_code = 1

    def write(path, value, bom=False):
        path.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8-sig' if bom else 'utf-8')

    def check(label, condition=True):
        assert condition,label
        report['checks'].append(dict(label=label,status='passed'))
        print(label+': passed',flush=True)

    def request(route, payload=None, expected=200, token=True):
        headers = {'Content-Type':'application/json'}
        if token: headers['X-Editor-Token'] = app.TOKEN
        body = None if payload is None else json.dumps(payload,ensure_ascii=False,allow_nan=False).encode('utf-8-sig')
        try: response = urlopen(Request(origin+'/api/'+route,data=body,headers=headers),timeout=28)
        except HTTPError as error: response = error
        with response: status, value = response.status,json.loads(response.read())
        safe = deepcopy(value)
        if isinstance(safe,dict) and 'token' in safe: safe['token'] = '<redacted>'
        index = len(exchanges)
        write(evidence/f'{index:02d}_request.json',payload)
        write(evidence/f'{index:02d}_response.json',safe)
        exchanges.append(dict(route=route,status=status,request_file=f'{index:02d}_request.json',response_file=f'{index:02d}_response.json'))
        assert status == expected,(route,status,str(value)[:1000])
        return value

    def command(kind, payload, accepted=True):
        nonlocal state
        request_body = dict(document_id=state['document_id'],command=dict(type=kind,base_revision=state['project']['layout']['revision'],payload=payload))
        next_state = request('command',request_body)
        operations.append(dict(request=request_body,receipt=next_state['result']))
        assert bool(next_state['result']['applied']) == accepted,next_state['result']
        if accepted: assert not next_state['result']['issues']
        else: assert next_state['project'] == state['project']
        state = next_state

    def save_reopen(label):
        nonlocal state
        filename = args.group+'_'+label+'_中文场景.json'
        state = request('save',dict(document_id=state['document_id'],base_revision=state['project']['layout']['revision'],path=output.name+'/'+filename))
        saved = Path(state['receipt']['path'])
        (output/filename).write_bytes(saved.read_bytes())
        before = canonical(state['project'])
        state = request('new',dict(document_id=state['document_id'],name='空白后重开',columns=2,rows=2))
        state = request('open',dict(document_id=state['document_id'],content='\ufeff'+saved.read_text(encoding='utf-8-sig')))
        check(label+'：保存→空白→BOM重开',before == canonical(state['project']) and not state['dirty'])
        return output/filename

    def compile_current(expected=200, **overrides):
        body = dict(version='0.1.0',document_id=state['document_id'],base_revision=state['project']['layout']['revision'],scene_hash=state['scene_ref']['scene_hash'])
        body.update(overrides)
        return request('grid/compile',body,expected)

    def cli(arguments, label):
        command_line = [sys.executable,'-X','utf8','-u','tools/grid_plan.py',*map(str,arguments)]
        start = time.perf_counter()
        process = subprocess.run(command_line,cwd=ROOT,capture_output=True,text=True,encoding='utf-8',timeout=12)
        report['cli'].append(dict(command=command_line,cwd=str(ROOT),elapsed_s=time.perf_counter()-start,exit_code=process.returncode,
                                  timed_out=False,stdout=process.stdout,stderr=process.stderr))
        check(label,process.returncode == 0)

    try:
        state = request('state')
        check('真实GET/POST能力一致',request('grid/capabilities') == request('grid/capabilities',{}))
        grid, imports = import_operations()
        state = request('new',dict(document_id=state['document_id'],name='C101派生障碍测试，非原Solomon成绩',columns=grid['columns'],rows=grid['rows']))
        for kind,payload in imports: command(kind,payload)
        if args.group in ('B','C'): command('paint_terrain',dict(terrain_id='T_WALL',cells=wall_cells(args.group=='C')))
        check('实际Editor绘图命令建立101节点与地形',len(state['project']['layout']['annotations'])==101)
        check('dirty编译拒绝',compile_current(409)['issue']['code']=='REVISION_CONFLICT')
        scene_path = save_reopen('初始')
        check('文档/版本冲突拒绝',compile_current(409,base_revision=-1)['issue']['code']=='REVISION_CONFLICT')
        check('场景hash冲突拒绝',compile_current(409,scene_hash='0'*64)['issue']['code']=='SCENE_HASH_MISMATCH')
        if args.group == 'C':
            failure = compile_current(422)
            write(output/'C_封路拒绝.json',failure)
            check('完整封墙结构化不可达，不掉点或直线回退',failure['issue']['code']=='UNREACHABLE_NODES' and failure['issue']['node_ids'])
            command('paint_terrain',dict(terrain_id='T_GROUND',cells=[dict(col=WALL_COL,row=48)]))
            save_reopen('开缺口')
            reopened = compile_current()
            pair_indices = [reopened['node_ids'].index(node) for node in PAIR]
            check('墙开一个缺口恢复路径',reopened['matrices']['distance'][pair_indices[0]][pair_indices[1]]==20)
            write(output/'C_开缺口_snapshot.json',reopened)
            full = compile_current(include_paths=True)
            check('完整Snapshot.paths显式可导出且默认compact保持',len(full['paths'])==101 and full['paths'][0][1][0]==full['routing']['anchors'][0] and 'paths' not in reopened)
            with patch('grid_routing.MAX_TOTAL_PATH_CELLS',1):
                limited = compile_current(413,include_paths=True)
            check('真实HTTP合成低总格数预算拒绝',limited['issue']['code']=='PATH_LIMIT_EXCEEDED' and limited['issue']['details']['dimension']=='total_path_cells')
            with patch('grid_routing.MAX_PATH_JSON_BYTES',1):
                limited = compile_current(413,include_paths=True)
            check('真实HTTP合成低JSON体积预算拒绝',limited['issue']['code']=='PATH_LIMIT_EXCEEDED' and limited['issue']['details']['dimension']=='paths_json_bytes')
            check('完整路径坏选项明确拒绝',compile_current(400,include_paths='yes')['issue']['code']=='INVALID_GRID_INPUT')
            command('paint_terrain',dict(terrain_id='T_OBSTACLE',cells=[dict(col=43,row=38)]))
            save_reopen('仓库接入阻塞')
            check('接入格障碍明确拒绝',compile_current(422)['issue']['code']=='NODE_ACCESS_BLOCKED')
            command('paint_terrain',dict(terrain_id='T_OUTSIDE',cells=[dict(col=col,row=row) for row in range(grid['rows']) for col in range(grid['columns'])]))
            save_reopen('缺地面')
            check('缺地面明确拒绝',compile_current(422)['issue']['code']=='MISSING_GROUND')
            command('configure_routing_profile',dict(profile=dict(version='0.1.0',mode='grid_vrptw',speed=2)),False)
            check('未支持速度字段命令原子拒绝',state['result']['issues'])
        else:
            problem = compile_current()
            write(output/(args.group+'_problem_snapshot.json'),problem)
            check('只取保存画板的grid模式与抽象单位',problem['mode']=='grid_vrptw' and problem['units']['distance']=='grid_step' and problem['units']['physical_interpretation'] is None)
            path = request('grid/path',dict(version='0.1.0',problem_id=problem['problem_id'],input_hash=problem['input_hash'],from_node_id=PAIR[0],to_node_id=PAIR[1]))
            write(output/(args.group+'_指定节点对路径.json'),path)
            check('指定节点对A20步/B绕墙24步',path['steps']==(20 if args.group=='A' else 24))
            wall_set = {(cell['col'],cell['row']) for cell in state['project']['layout']['cells'] if cell['terrain_id']=='T_WALL'}
            check('保存画板墙格可回查',len(wall_set)==(0 if args.group=='A' else 20))
            if args.group == 'B':
                previous = json.loads((output/'A_problem_snapshot.json').read_text(encoding='utf-8-sig'))
                check('改墙改变grid/scene/input编译身份',all(problem[field] != previous[field] for field in ('scene_hash','input_hash','problem_id')) and problem['routing']['grid_hash'] != previous['routing']['grid_hash'])
            solve_request = dict(version='0.1.0',problem_id=problem['problem_id'],input_hash=problem['input_hash'],options=dict(engine='ortools_routing',time_limit_s=20,seed=0,scale=1000))
            write(output/(args.group+'_solve_request.json'),solve_request)
            result = request('grid/solve',solve_request)
            write(output/(args.group+'_solve_result.json'),result)
            validation = validate_result(problem,result)
            write(evidence/'independent_validation.json',validation)
            check('真实20秒级OR-Tools完整100客户候选与独立网格验算',result['status']=='FEASIBLE' and result['unserved']==[] and validation['valid'] and result['elapsed_s']<20)
            check('每leg四邻接/通行/端点/BFS步数/原时窗容量覆盖有效',all(len(leg['cells'])==leg['steps']+1 and not any((cell['col'],cell['row']) in wall_set for cell in leg['cells']) for route in result['routes'] for leg in route['legs']))
            identity = dict(version='0.1.0',problem_id=problem['problem_id'],input_hash=problem['input_hash'])
            check('真实HTTP validate',request('grid/validate',dict(identity,result=result))['valid'])
            check('GET及POST结果可取回',request('grid/result?run_id='+result['run_id']) == result and request('grid/result',dict(run_id=result['run_id'])) == result)
            collection = request('grid/solution_set',dict(run_id=result['run_id']))
            write(output/(args.group+'_solution_set.json'),collection)
            check('有限候选集合非枚举最优解集',collection['exhaustive'] is False and collection['candidates']==[result] and request('grid/solution_set?run_id='+result['run_id']) == collection)
            tampered = deepcopy(result)
            tampered['routes'][0]['legs'][0]['cells'].insert(1,dict(col=44,row=38) if args.group=='B' else dict(col=-1,row=-1))
            rejected = request('grid/validate',dict(identity,result=tampered))
            write(evidence/'tampered_validation.json',rejected)
            check('篡改穿墙/场外路径独立拒绝',not rejected['valid'] and rejected['violations'])
            tampered = deepcopy(result);tampered['routes'][0]['stops'][1]['service_start'] += 1
            check('篡改时序独立拒绝',not request('grid/validate',dict(identity,result=tampered))['valid'])
            check('grid不误入旧欧氏投影',request('visualization/load',dict(version='0.1.0',snapshot=problem,result=result),400)['issue'])
            old = dict(version='0.1.0',document_id=state['document_id'],base_revision=state['project']['layout']['revision'],scene_hash=state['scene_ref']['scene_hash'])
            check('选grid场景禁止旧编译旁路忽略墙',request('benchmark/compile_scene',old,400)['issue'])
            bom_snapshot = evidence/'中文快照_BOM.json'
            write(bom_snapshot,problem,bom=True)
            offline = evidence/'中文离线编译.json'
            cli(['compile','--input',scene_path,'--output',offline],'离线中文场景同一编译器')
            check('离线编译/保存重开与HTTP Snapshot完全相同',json.loads(offline.read_text(encoding='utf-8-sig'))==problem)
            offline_audit = evidence/'离线验算.json'
            cli(['validate','--input',bom_snapshot,'--result',output/(args.group+'_solve_result.json'),'--output',offline_audit],'离线BOM快照/结果重开独立验算')
            check('离线验算结果一致',json.loads(offline_audit.read_text(encoding='utf-8-sig'))==validation)
            state = request('new',dict(document_id=state['document_id'],name='当前空白不是旧方案场景',columns=2,rows=2))
            expected_view = dict(version='0.1.0',snapshot=problem,result=result,solution_set=collection)
            with patch('grid_api.compile_problem',side_effect=AssertionError('view must not compile')), patch.object(app.WORKSPACE.grid,'run',side_effect=AssertionError('view must not solve')):
                view = request('grid/view',dict(run_id=result['run_id']))
            check('view切换当前画板后仍返回该run原场景且不编译求解',view==expected_view and view['snapshot']['scene_payload']!=state['project'])
            write(output/(args.group+'_view.json'),view)
            view['snapshot']['scene_payload']['layout']['cells'].clear()
            view['result']['routes'].clear()
            view['solution_set']['candidates'].clear()
            check('view返回对象篡改不污染缓存',request('grid/view',dict(run_id=result['run_id']))==expected_view)
            unknown = request('grid/view',dict(run_id='unknown-run'),404)
            check('view未知run明确404',unknown['issue']['code']=='UNKNOWN_RUN')
            check('view不接受任意路径或无token',request('grid/view',dict(run_id=result['run_id'],path='C:/secret.json'),400)['issue'] and request('grid/view',dict(run_id=result['run_id']),403,token=False))
            report['objective'] = result['objective']
            report['solver_elapsed_s'] = result['elapsed_s']
        check('r3冻结输入字节SHA256未变',all(hashlib.sha256(Path(path).read_bytes()).hexdigest()==value for path,value in originals.items()))
        report['frozen_source_sha256'] = originals
        exit_code = 0
    except Exception:
        report['error'] = traceback.format_exc(); print(report['error'],flush=True)
    finally:
        server.shutdown();server.server_close();thread.join(timeout=3)
        report.update(exit_code=exit_code,status='passed' if exit_code==0 else 'failed',end=datetime.datetime.now().astimezone().isoformat(),elapsed_s=time.perf_counter()-started)
        write(evidence/'commands.json',operations);write(evidence/'http.json',exchanges);write(evidence/'result.json',report)
        print(json.dumps(dict(report,artifacts=str(evidence)),ensure_ascii=False),flush=True)
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
