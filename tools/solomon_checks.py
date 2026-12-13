"""Full offline-source C101 HTTP pipeline; parent enforces a real 60s budget."""
import argparse
from copy import deepcopy
import datetime
from decimal import Decimal, localcontext
import hashlib
import json
from pathlib import Path
import sys
import threading
import time
import traceback
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

def main():
    from business import layout_reference
    from solomon_problem import BenchmarkError, compile_problem, validate_problem
    from solomon_validation import validate_result
    from storage import load_project
    from tools.solomon_c101 import build, EXPECTED_SHA256, parse_instance

    parser = argparse.ArgumentParser()
    parser.add_argument('--data-only', action='store_true')
    args = parser.parse_args()
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    artifacts = ROOT / 'checks' / 'solomon_runs' / stamp
    artifacts.mkdir(parents=True)
    started = time.perf_counter()
    report = dict(start=datetime.datetime.now().astimezone().isoformat(), checks=[], output=None)
    exchanges = []
    server = None
    worker = None
    exit_code = 1

    def save(name, value, bom=False):
        (artifacts / name).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8-sig' if bom else 'utf-8')

    def checked(label, condition):
        assert condition, label
        report['checks'].append(dict(label=label, status='已通过'))
        print(label + '：已通过', flush=True)

    def refused(label, operation):
        try:
            operation()
        except (BenchmarkError, ValueError):
            checked(label, True)
        else:
            raise AssertionError('Invalid input accepted: ' + label)

    try:
        output, _, project, case = build()
        report['output'] = str(output)
        raw = (output / 'source' / 'C101_VROOM.txt').read_bytes()
        parsed = parse_instance(raw)
        checked('来源SHA256、101唯一节点0..100、七列、25车容量200',
                hashlib.sha256(raw).hexdigest() == EXPECTED_SHA256 and len(parsed['nodes']) == 101 and
                len({node['id'] for node in parsed['nodes']}) == 101 and parsed['vehicle_count'] == 25 and parsed['capacity'] == 200 and
                all(len(node['raw_columns']) == 7 for node in case['nodes']))
        with localcontext() as context:
            context.prec = 50
            for first_index, first in enumerate(parsed['nodes']):
                for second_index, second in enumerate(parsed['nodes']):
                    delta_x = Decimal(first['raw_columns']['x']) - Decimal(second['raw_columns']['x'])
                    delta_y = Decimal(first['raw_columns']['y']) - Decimal(second['raw_columns']['y'])
                    expected = float((delta_x * delta_x + delta_y * delta_y).sqrt())
                    actual = case['matrices']['distance'][first_index][second_index]
                    assert abs(actual - expected) <= 1e-13
                    assert case['matrices']['travel_time'][first_index][second_index] == actual
        checked('10201条原坐标欧氏边独立Decimal高精度比对，无逐边取整', True)
        loaded = load_project(b'\xef\xbb\xbf' + (output / 'Solomon_C101_场地.json').read_bytes())
        checked('旧0.2.0布局加载、101注释及无障碍显示、不混物理单位', loaded == project and len(loaded['layout']['annotations']) == 101 and
                all(cell['terrain_id'] == 'T_GROUND' for cell in loaded['layout']['cells']) and case['units']['physical_interpretation'] is None)
        problem = compile_problem(case, loaded)
        validate_problem(problem)
        save('problem_snapshot.json', problem)
        checked('case+layout编译关联，原坐标/矩阵/布局SHA保留', problem['source_sha256'] == EXPECTED_SHA256 and problem['layout_ref'] == layout_reference(loaded))
        for label, mutate in [
            ('缺节点拒绝', lambda value: value['nodes'].pop()),
            ('重复ID拒绝', lambda value: value['nodes'][1].update(id=value['nodes'][0]['id'])),
            ('显示映射篡改拒绝', lambda value: value['display_mapping'].update(padding_cells=4)),
            ('原始需求篡改拒绝', lambda value: value['nodes'][1].update(demand=0)),
        ]:
            invalid = deepcopy(case)
            mutate(invalid)
            refused(label, lambda: compile_problem(invalid, loaded))
        for label, mutate in [
            ('布局身份错配拒绝', lambda value: value['layout'].update(id='different-layout')),
            ('布局revision错配拒绝', lambda value: value['layout'].update(revision=value['layout']['revision'] + 1)),
            ('移动显示标记拒绝旧关联且不改变数学案例', lambda value: value['layout']['annotations'][0]['anchor'].update(col=0)),
        ]:
            invalid = deepcopy(loaded)
            mutate(invalid)
            refused(label, lambda: compile_problem(case, invalid))
        if not args.data_only:
            import app

            app.WORKSPACE = app.Workspace()
            # 走 app.bind_server：避开 Chrome 判定为不安全的端口，防止浏览器验收假失败。
            server = app.bind_server(app.Handler, 0)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            origin = f'http://127.0.0.1:{server.server_port}'
            report['origin'] = origin

            def request(route, payload=None, expected=200, authenticated=True):
                headers = {'Content-Type': 'application/json'}
                if authenticated:
                    headers['X-Editor-Token'] = app.TOKEN
                body = None if payload is None else json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
                try:
                    response = urlopen(Request(origin + '/api/' + route, data=body, headers=headers), timeout=35)
                except HTTPError as error:
                    response = error
                with response:
                    status = response.status
                    value = json.loads(response.read())
                safe = dict(value)
                if 'token' in safe:
                    safe['token'] = '<redacted>'
                exchanges.append(dict(route=route, request=payload, status=status, response=safe))
                assert status == expected, (route, status, str(value)[:2000])
                return value

            drawing = request('state')
            drawing = request('open', dict(document_id=drawing['document_id'], content='\ufeff' + json.dumps(loaded, ensure_ascii=False)))
            drawing = request('save', dict(document_id=drawing['document_id'], base_revision=loaded['layout']['revision'], path=f'Solomon验证/{stamp}/中文场地.json'))
            path = Path(drawing['receipt']['path'])
            drawing = request('new', dict(document_id=drawing['document_id'], name='空白', columns=2, rows=2))
            drawing = request('open', dict(document_id=drawing['document_id'], content='\ufeff' + path.read_text(encoding='utf-8-sig')))
            checked('真实旧HTTP中文保存、新建、BOM重开后内容/关联不变', drawing['project'] == loaded)
            compile_request = dict(version='0.1.0', document_id=drawing['document_id'], base_revision=loaded['layout']['revision'], case=case)
            received = request('benchmark/compile', compile_request)
            checked('真实HTTP编译ProblemSnapshot与离线完全相同', received == problem)
            request('benchmark/compile', dict(compile_request, document_id='stale'), 400)
            request('benchmark/compile', dict(compile_request, base_revision=-1), 400)
            bad_case = deepcopy(case)
            bad_case['nodes'].pop()
            request('benchmark/compile', dict(compile_request, case=bad_case), 400)
            request('benchmark/compile', [], 400)
            request('benchmark/compile', {}, 403, authenticated=False)
            checked('HTTP缺点/数组/token/document/revision拒绝且非500', True)
            solve_request = dict(version='0.1.0', problem_id=problem['problem_id'], input_hash=problem['input_hash'],
                                 options=dict(engine='ortools_routing', time_limit_s=20, seed=0, scale=1000))
            save('solve_request.json', solve_request)
            for invalid in [dict(solve_request, input_hash='tampered'), dict(solve_request, options=dict(time_limit_s=61)),
                            dict(solve_request, options=dict(unsupported_constraint=True))]:
                request('benchmark/solve', invalid, 400)
            checked('篡改输入SHA/超预算/未支持选项明确拒绝', True)
            print('开始C101全部100客户真实OR-Tools求解，wall-clock预算20秒', flush=True)
            result = request('benchmark/solve', solve_request)
            save('solve_result.json', result)
            validation = validate_result(problem, result)
            save('independent_validation.json', validation)
            checked('100客户完整真实求解及原精度独立验算', result['status'] == 'FEASIBLE' and validation['valid'] and result['unserved'] == [])
            checked('20秒总预算内早返回、首解已验算、GLS最多2秒', result['elapsed_s'] < 20 and
                    result['engine']['search']['improvement_limit_s'] == 2 and
                    any(attempt.get('first_independently_feasible_elapsed_s', 20) < 20 for attempt in result['engine']['search']['attempts']))
            report['solution'] = dict(status=result['status'], objective=result['objective'], engine=result['engine'], elapsed_s=result['elapsed_s'])
            checked('GET/POST结果回读一致', request('benchmark/result?run_id=' + result['run_id']) == result and request('benchmark/result', dict(run_id=result['run_id'])) == result)
            validate_request = dict(version='0.1.0', problem_id=problem['problem_id'], input_hash=problem['input_hash'], result=result)
            checked('真实HTTP独立validate通过', request('benchmark/validate', validate_request)['valid'])
            for label, mutate in [
                ('篡改距离拒绝', lambda value: value['objective'].update(distance=0)),
                ('删去客户伪可行拒绝', lambda value: value['routes'][0]['node_ids'].pop(1)),
                ('篡改服务时刻拒绝', lambda value: value['routes'][0]['stops'][1].update(service_start=0)),
                ('伪造验算通过拒绝', lambda value: value.update(independent_validation=dict(valid=True, violations=['ignored'], tolerance=1e-7))),
            ]:
                invalid = deepcopy(result)
                mutate(invalid)
                checked(label, not request('benchmark/validate', dict(validate_request, result=invalid))['valid'])
            for name, value in [('中文案例_BOM.json', case), ('中文求解结果_BOM.json', result)]:
                save(name, value, bom=True)
                checked(name + '序列化重开', json.loads((artifacts / name).read_text(encoding='utf-8-sig')) == value)
            checked('工厂编译器仍501且基准能力独立', not request('business/solver/capabilities')['implemented'] and request('benchmark/solver/capabilities')['implemented'])
            (output / 'problem_snapshot.json').write_bytes((artifacts / 'problem_snapshot.json').read_bytes())
            (output / 'solve_request.json').write_bytes((artifacts / 'solve_request.json').read_bytes())
            (output / 'solve_result.json').write_bytes((artifacts / 'solve_result.json').read_bytes())
        else:
            report['solve_status'] = '未执行（显式 --data-only）'
        exit_code = 0
    except Exception:
        report['error'] = traceback.format_exc()
        print(report['error'], flush=True)
    finally:
        if server:
            server.shutdown()
            server.server_close()
        if worker:
            worker.join(timeout=3)
        report.update(end=datetime.datetime.now().astimezone().isoformat(), elapsed_s=time.perf_counter() - started,
                      status='已通过' if exit_code == 0 else '失败', exit_code=exit_code, artifacts=str(artifacts))
        save('http_exchanges.json', exchanges)
        save('result.json', report)
        if report['output']:
            output = Path(report['output'])
            manifest_path = output / 'manifest.json'
            manifest = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
            manifest.update(validation_report=str(artifacts / 'result.json'), solve_status=report.get('solution', {}).get('status', 'not_run'))
            manifest['files_sha256'] = {str(path.relative_to(output)).replace('\\', '/'): hashlib.sha256(path.read_bytes()).hexdigest()
                                        for path in output.rglob('*') if path.is_file() and path != manifest_path}
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False), flush=True)
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
