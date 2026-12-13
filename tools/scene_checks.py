"""r3 drawing-driven A/B/C and browser checks, separately parent-bounded."""
import argparse
from copy import deepcopy
import datetime
import hashlib
import io
import json
from pathlib import Path
import sys
import threading
import time
import traceback
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    import app
    from solomon_problem import compile_problem, validate_problem
    from solomon_validation import validate_result

    parser = argparse.ArgumentParser()
    parser.add_argument('--group', choices=['A', 'B', 'C', 'browser'], required=True)
    parser.add_argument('--run-root', type=Path, required=True)
    parser.add_argument('--browser', default='chrome')
    parser.add_argument('--data-only', action='store_true')
    args = parser.parse_args()
    output = args.run_root
    output.mkdir(parents=True, exist_ok=True)
    artifacts = output / ('evidence_' + args.group)
    artifacts.mkdir(exist_ok=False)
    started = time.perf_counter()
    report = dict(group=args.group, start=datetime.datetime.now().astimezone().isoformat(), checks=[])
    exchanges, commands = [], []
    app.WORKSPACE = app.Workspace()
    # 走 app.bind_server：避开 Chrome 判定为不安全的端口，防止浏览器验收假失败。
    server = app.bind_server(app.Handler, 0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    origin = f'http://127.0.0.1:{server.server_port}'
    report['origin'] = origin
    state = None
    exit_code = 1

    def write(path, value, bom=False):
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf-8-sig' if bom else 'utf-8')

    def checked(label, condition=True):
        assert condition, label
        report['checks'].append(dict(label=label, status='passed'))
        print(label + ': passed', flush=True)

    def request(route, payload=None, expected=200):
        headers = {'X-Editor-Token': app.TOKEN, 'Content-Type': 'application/json'}
        body = None if payload is None else json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
        try:
            response = urlopen(Request(origin+'/api/'+route, data=body, headers=headers), timeout=32)
        except HTTPError as error:
            response = error
        with response:
            status, result = response.status, json.loads(response.read())
        safe = deepcopy(result)
        if 'token' in safe:
            safe['token'] = '<redacted>'
        exchanges.append(dict(route=route, request=payload, status=status, response=safe))
        assert status == expected, (route, status, str(result)[:1500])
        return result

    def command(kind, payload, accepted=True, locked=()):
        nonlocal state
        revision = state['project']['layout']['revision']
        body = dict(document_id=state['document_id'], locked=list(locked), command=dict(command_id=f'r3-{args.group}-{len(commands)}', type=kind, base_revision=revision, payload=payload))
        next_state = request('command', body)
        commands.append(dict(request=body, receipt=next_state['result']))
        if accepted:
            assert next_state['result']['applied'] and not next_state['result']['issues'], next_state['result']
        else:
            assert not next_state['result']['applied'] and next_state['result']['issues']
            assert next_state['project'] == state['project']
        state = next_state

    def reopen(path):
        nonlocal state
        state = request('open', dict(document_id=state['document_id'], content='\ufeff'+path.read_text(encoding='utf-8-sig')))

    def save_reopen(name):
        nonlocal state
        state = request('save', dict(document_id=state['document_id'], base_revision=state['project']['layout']['revision'], path=f'{output.name}/{name}'))
        saved_path = Path(state['receipt']['path'])
        (output/name).write_bytes(saved_path.read_bytes())
        report['saved_scene'] = dict(path=str(saved_path), copied_to=str(output/name), sha256=hashlib.sha256(saved_path.read_bytes()).hexdigest())
        before = deepcopy(state['project'])
        state = request('new', dict(document_id=state['document_id'], name='重开前空白', columns=2, rows=2))
        reopen(output/name)
        checked('中文保存→空白→BOM重开，完整场景一致', state['project'] == before and not state['dirty'])

    def compile_current(expected=200, **overrides):
        body = dict(version='0.1.0', document_id=state['document_id'], base_revision=state['project']['layout']['revision'], scene_hash=state['scene_ref']['scene_hash'])
        body.update(overrides)
        return request('benchmark/compile_scene', body, expected)

    def solve(problem):
        solve_request = dict(version='0.1.0', problem_id=problem['problem_id'], input_hash=problem['input_hash'], options=dict(engine='ortools_routing', time_limit_s=20, seed=0, scale=1000))
        write(output/f'{args.group}_solve_request.json', solve_request)
        result = request('benchmark/solve', solve_request)
        write(output/f'{args.group}_solve_result.json', result)
        validation = validate_result(problem, result)
        write(artifacts/'independent_validation.json', validation)
        checked('20秒预算100客户完整真实求解、独立验算', result['status']=='FEASIBLE' and result['unserved']==[] and validation['valid'] and result['elapsed_s']<20)
        checked('结果包含场景hash与几何/属性来源', result['scene_hash']==problem['scene_hash'] and result['geometry_source']==problem['geometry_source'] and result['attributes_source']==problem['attributes_source'])
        checked('真实GET及POST结果取回一致', request('benchmark/result?run_id='+result['run_id'])==result and request('benchmark/result',dict(run_id=result['run_id']))==result)
        validation_request = dict(version='0.1.0', problem_id=problem['problem_id'], input_hash=problem['input_hash'], result=result)
        checked('真实HTTP validate通过', request('benchmark/validate',validation_request)['valid'])
        bad = deepcopy(result)
        bad['objective']['distance'] = 0
        checked('篡改结果拒绝', not request('benchmark/validate',dict(validation_request,result=bad))['valid'])
        write(artifacts/'中文结果_BOM.json', result, bom=True)
        checked('中文结果BOM序列化重开一致', json.loads((artifacts/'中文结果_BOM.json').read_text(encoding='utf-8-sig'))==result)
        report['solution'] = dict(objective=result['objective'], elapsed_s=result['elapsed_s'], scene_hash=result['scene_hash'])
        return result

    try:
        state = request('state')
        if args.group=='A':
            from tools.solomon_scene import drawing_import

            project, operations, raw, metadata, parsed = drawing_import()
            (output/'source').mkdir(exist_ok=False)
            (output/'source'/'C101_VROOM.txt').write_bytes(raw)
            (output/'source'/'source.json').write_bytes(metadata)
            state = request('new', dict(document_id=state['document_id'], name=project['name'], columns=project['layout']['grid']['columns'], rows=project['layout']['grid']['rows']))
            checked('真实Editor新建空白，无直接成品project导入', not state['project']['layout']['cells'] and not state['project']['layout']['annotations'])
            for operation in operations:
                command(operation['type'], operation['payload'])
            checked('地面/配置/101节点均由绘图命令建立且有回执', len(commands)==3 and len(state['project']['layout']['annotations'])==101 and state['project']['layout']['revision']==3)
            compile_current(400)
            checked('未保存场景拒绝编译')
            save_reopen('A_原始绘图场景.json')
            problem = compile_current()
            checked('编译几何与需求来自保存场景，无损匹配初始七列', problem['coordinates']==[node['coordinates'] for node in parsed['nodes']] and problem['demands']==[node['demand'] for node in parsed['nodes']] and problem['benchmark_variant']=='matches_import_baseline')
            checked('矩阵保留原坐标欧氏精度', abs(problem['matrices']['distance'][0][1]-18.681541692269406)<1e-12)
            write(output/'A_problem_snapshot.json', problem)
            write(artifacts/'source_comparison.json',dict(source_sha256=hashlib.sha256(raw).hexdigest(), original_nodes=parsed['nodes'], geometry_source=problem['geometry_source'], attributes_source=problem['attributes_source']))
            if not args.data_only:
                solve(problem)
        elif args.group=='B':
            reopen(output/'A_原始绘图场景.json')
            original = json.loads((output/'A_problem_snapshot.json').read_text(encoding='utf-8-sig'))
            node_id = 'C101:N001'
            anchor = next(node['anchor'] for node in state['project']['layout']['annotations'] if node['id']==node_id)
            command('move_solomon_node', dict(id=node_id,anchor=dict(col=anchor['col']+1,row=anchor['row'])))
            command('edit_solomon_node', dict(id=node_id,attributes=dict(demand=original['demands'][1]+1)))
            save_reopen('B_移动改需求绘图场景.json')
            problem = compile_current()
            checked('移动1格及需求修改确实进入新Snapshot', problem['coordinates'][1]['x']==original['coordinates'][1]['x']+1 and problem['coordinates'][1]['y']==original['coordinates'][1]['y'] and problem['demands'][1]==original['demands'][1]+1)
            checked('新场景hash/输入hash/原精度距离边实际改变', problem['scene_hash']!=original['scene_hash'] and problem['input_hash']!=original['input_hash'] and problem['matrices']['distance'][0][1]!=original['matrices']['distance'][0][1] and problem['benchmark_variant']=='edited_scene')
            write(output/'B_problem_snapshot.json',problem)
            solve(problem)
            old_result=json.loads((output/'A_solve_result.json').read_text(encoding='utf-8-sig'))
            checked('旧结果不得冒充新场景结果',not request('benchmark/validate',dict(version='0.1.0',problem_id=problem['problem_id'],input_hash=problem['input_hash'],result=old_result))['valid'])
        elif args.group=='C':
            reopen(output/'A_原始绘图场景.json')
            valid_project=deepcopy(state['project'])
            original_read_text,original_read_bytes=Path.read_text,Path.read_bytes
            original_open=io.open

            def forbidden(path):
                return str(path).replace('\\','/').lower().endswith(('/c101_vroom.txt','/benchmark_case.json'))

            def read_text(path,*arguments,**kwargs):
                if forbidden(path): raise AssertionError('Forbidden original data read')
                return original_read_text(path,*arguments,**kwargs)

            def read_bytes(path,*arguments,**kwargs):
                if forbidden(path): raise AssertionError('Forbidden original data read')
                return original_read_bytes(path,*arguments,**kwargs)

            def open_guard(path,*arguments,**kwargs):
                if forbidden(path): raise AssertionError('Forbidden original data read')
                return original_open(path,*arguments,**kwargs)

            with patch.object(Path,'read_text',read_text),patch.object(Path,'read_bytes',read_bytes),patch('io.open',open_guard):
                problem=compile_current()
                validate_problem(problem)
                checked('断开原txt/case读取仍能从保存场景编译及重验Snapshot')
                result=solve(problem)
                checked('solve子进程审计钩子禁止原txt/case读取', 'denied' in result['engine']['search']['source_data_access'])
            for label,mutate in [
                ('缺属性',lambda value:value['layout']['extensions']['solomon_scene']['nodes'][1].pop('demand')),
                ('越界',lambda value:value['layout']['annotations'][1]['anchor'].update(col=9999)),
                ('重复节点',lambda value:value['layout']['annotations'].append(deepcopy(value['layout']['annotations'][1]))),
                ('无效单位',lambda value:value['layout']['extensions']['solomon_scene']['units'].update(capacity='kg')),
                ('缺客户',lambda value:(value['layout']['annotations'].pop(),value['layout']['extensions']['solomon_scene']['nodes'].pop())),
            ]:
                invalid=deepcopy(valid_project)
                mutate(invalid)
                try: compile_problem(invalid)
                except ValueError: checked(label+'场景明确拒绝')
                else: raise AssertionError(label+' accepted')
            for overrides in [dict(document_id='stale'),dict(base_revision=-1),dict(scene_hash='wrong'),dict(version='9.0.0')]:
                compile_current(400,**overrides)
            checked('文档/版本/hash冲突拒绝')
            node_id='C101:N001'
            command('move_solomon_node',dict(id=node_id,anchor=dict(col=9999,row=0)),accepted=False)
            command('edit_solomon_node',dict(id=node_id,attributes=dict(demand=None)),accepted=False)
            command('edit_solomon_node',dict(id=node_id,attributes=dict(unknown=1)),accepted=False)
            command('move_solomon_node',dict(id=node_id,anchor=dict(col=1,row=1)),accepted=False,locked=['annotations'])
            checked('坏绘图命令/节点锁拒绝且状态原子不变')
            before=deepcopy(state['project'])
            demand=next(node['demand'] for node in state['project']['layout']['extensions']['solomon_scene']['nodes'] if node['id']==node_id)
            command('edit_solomon_node',dict(id=node_id,attributes=dict(demand=demand+1)))
            state=request('undo',dict(document_id=state['document_id'],locked=[]))
            restored=deepcopy(state['project']);restored['layout']['revision']=before['layout']['revision']
            checked('撤销属性扩展完整恢复且revision继续递增',restored==before and state['project']['layout']['revision']>before['layout']['revision'])
            state=request('redo',dict(document_id=state['document_id'],locked=[]))
            checked('重做属性确实恢复',next(node['demand'] for node in state['project']['layout']['extensions']['solomon_scene']['nodes'] if node['id']==node_id)==demand+1)
            altered=deepcopy(problem);altered['demands'][1]+=1
            try: validate_problem(altered)
            except ValueError: checked('Snapshot脱离保存场景篡改拒绝')
            else: raise AssertionError('Snapshot tamper accepted')
        else:
            from playwright.sync_api import sync_playwright

            errors=[]
            with sync_playwright() as playwright:
                browser=playwright.chromium.launch(channel=args.browser,headless=True)
                context=browser.new_context(viewport=dict(width=1440,height=1000))
                context.tracing.start(screenshots=True,snapshots=True,sources=True)
                page=context.new_page();page.on('pageerror',lambda error:errors.append(str(error)))
                page.goto(origin+'/scene-editor',wait_until='networkidle')
                page.locator('#file').set_input_files(str(output/'A_原始绘图场景.json'))
                page.wait_for_function("document.querySelector('#nodes').options.length===101")
                page.screenshot(path=str(artifacts/'01_真实打开绘图场景.png'),full_page=True)
                page.locator('#nodes').select_option('C101:N001')
                page.screenshot(path=str(artifacts/'02_选中节点.png'),full_page=True)
                view=page.evaluate('getSceneView()')
                anchor=next(node['anchor'] for node in view['annotations'] if node['id']=='C101:N001')
                bounds=page.locator('#canvas').bounding_box()
                x=bounds['x']+view['x']+(anchor['col']+.5)*view['scale'];y=bounds['y']+view['y']+(anchor['row']+.5)*view['scale']
                revision=view['revision']
                page.mouse.move(x,y);page.mouse.down();page.mouse.move(x+view['scale'],y,steps=4);page.mouse.up()
                page.wait_for_function('(revision)=>getSceneView().revision>revision',arg=revision)
                checked('真实浏览器开图/选择/拖动1格成功',int(page.locator('#col').input_value())==anchor['col']+1)
                page.screenshot(path=str(artifacts/'03_拖动节点后.png'),full_page=True)
                page.locator('#demand').fill('11');page.locator('#editNode').click()
                page.wait_for_function('(revision)=>getSceneView().revision>revision+1',arg=revision)
                page.locator('#savePath').fill(f'{output.name}/浏览器移动节点场景.json');page.locator('#save').click()
                page.wait_for_function("document.querySelector('#status').textContent.includes('已保存')")
                page.screenshot(path=str(artifacts/'04_浏览器保存场景.png'),full_page=True)
                checked('真实浏览器属性编辑/中文保存，无page error',not errors)
                final_state=request('state');final_state.pop('token',None)
                write(artifacts/'browser_state.json',final_state)
                report['page_errors']=errors
                context.tracing.stop(path=str(artifacts/'trace.zip'));browser.close()
        exit_code=0
    except Exception:
        report['error']=traceback.format_exc()
        print(report['error'],flush=True)
    finally:
        server.shutdown();server.server_close();worker.join(timeout=3)
        report.update(exit_code=exit_code,status='passed' if exit_code==0 else 'failed',elapsed_s=time.perf_counter()-started,end=datetime.datetime.now().astimezone().isoformat())
        write(artifacts/'http_exchanges.json',exchanges)
        write(artifacts/'drawing_commands.json',commands)
        write(artifacts/'result.json',report)
        files={str(path.relative_to(output)).replace('\\','/'):hashlib.sha256(path.read_bytes()).hexdigest() for path in output.rglob('*') if path.is_file() and path.name!='manifest.json'}
        write(output/'manifest.json',dict(release='r3-drawing-scene',scene_authority='saved project annotations and controlled extension',files_sha256=files))
        print(json.dumps(dict(report,artifacts=str(artifacts)),ensure_ascii=False),flush=True)
    return exit_code


if __name__=='__main__':
    raise SystemExit(main())
