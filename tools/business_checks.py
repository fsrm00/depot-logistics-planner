"""Actual loopback HTTP samples and Chinese business save/open smoke."""
import datetime
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import traceback
from urllib.error import HTTPError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    import app
    from business import layout_reference
    from tools.business_example import example

    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    artifacts = ROOT / 'checks' / 'business_runs' / stamp
    artifacts.mkdir(parents=True)
    started = time.perf_counter()
    exchanges = []
    report = dict(start=datetime.datetime.now().astimezone().isoformat(), checks=[], evidence_kind='自造小例；真实HTTP；非现场、非Solomon')
    server = None
    worker = None
    original_root = app.ROOT
    exit_code = 1
    try:
        with tempfile.TemporaryDirectory(prefix='业务中文保存_', dir=artifacts) as directory:
            app.WORKSPACE = app.Workspace()
            app.WORKSPACE.business.root = Path(directory)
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
                operation = Request(origin + '/api/' + route, data=body, headers=headers)
                try:
                    response = urlopen(operation, timeout=5)
                except HTTPError as error:
                    response = error
                with response:
                    status = response.status
                    result = json.loads(response.read())
                safe = dict(result)
                if 'token' in safe:
                    safe['token'] = '<redacted>'
                exchanges.append(dict(route=route, request=payload, status=status, response=safe))
                assert status == expected, (route, status, result)
                return result

            def checked(label, condition):
                assert condition, label
                report['checks'].append(dict(label=label, status='已通过'))
                print(label + '：已通过', flush=True)

            project, scenario = example()
            drawing = request('state')
            drawing = request('open', dict(document_id=drawing['document_id'], content=json.dumps(project, ensure_ascii=False)))
            current = request('business/state')

            def write(route, **payload):
                nonlocal current
                request_body = dict(document_id=current['document_id'], layout_document_id=drawing['document_id'],
                                    base_revision=current['scenario']['revision'], **payload)
                current = request('business/' + route, request_body)
                return current

            write('new', name=scenario['name'])
            for collection in ('types', 'objects'):
                for item in scenario[collection]:
                    write('upsert', collection=collection, object=item)
            write('upsert', collection='day', object=scenario['day'])
            for item in scenario['tasks']:
                write('upsert', collection='tasks', object=item)
            checked('真实HTTP创建类型/实例/单日数量/两个位置和一个任务', len(current['scenario']['tasks']) == 1 and current['validation']['valid'])
            checked('布局SHA256/版本引用明确，旧协议仍为0.2.0', current['scenario']['layout_ref'] == layout_reference(project, legacy=False) and drawing['project']['schema_version'] == '0.2.0')
            write('save', path='中文用例/业务场景.json')
            path = Path(current['receipt']['path'])
            saved = current['scenario']
            checked('中文路径整体原子保存，dirty清除', path.is_file() and not current['dirty'] and json.loads(path.read_text(encoding='utf-8-sig')) == saved)
            document_before = current['document_id']
            write('new', name='临时空白')
            write('open', content='\ufeff' + path.read_text(encoding='utf-8'))
            checked('新建后带BOM重开，全业务内容/未知值/单位保持', current['scenario'] == saved and current['document_id'] != document_before and not current['dirty'])
            reference_state = current
            bad = dict(document_id=current['document_id'], layout_document_id=drawing['document_id'], base_revision=current['scenario']['revision'], collection='objects', object=dict(saved['objects'][0], extra='拒绝而非丢弃'))
            request('business/upsert', bad, 400)
            checked('无效字段拒绝且业务文档与revision不变', request('business/state')['scenario'] == reference_state['scenario'])
            request('business/upsert', dict(bad, document_id='old'), 400)
            request('business/upsert', dict(bad, base_revision=-1), 400)
            request('business/upsert', dict(bad, layout_document_id='old'), 400)
            request('business/upsert', [], 400)
            request('business/new', {}, 403, authenticated=False)
            checked('token、双文档和revision保护；数组载荷不是500', True)
            invalid_type = dict(saved['types'][0], id='temporary-type', name='删除测试')
            write('upsert', collection='types', object=invalid_type)
            write('delete', collection='types', id='temporary-type')
            checked('无引用类型可增删，其他业务数据保持', current['scenario']['objects'] == saved['objects'])
            validation = request('business/validate', dict(document_id=current['document_id'], layout_document_id=drawing['document_id']))
            checked('结构校验与求解能力明确分开', validation['valid'] and not validation['ready_for_solver'] and not request('business/solver/capabilities')['implemented'])
            request('business/problem_snapshot', dict(document_id=current['document_id'], layout_document_id=drawing['document_id']), 501)
            (artifacts / '自造布局_0.2.0.json').write_text(json.dumps(project, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            (artifacts / '自造业务场景_0.1.0.json').write_text(json.dumps(saved, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            exit_code = 0
    except Exception:
        report['error'] = traceback.format_exc()
        print(report['error'], flush=True)
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        if worker is not None:
            worker.join(timeout=5)
        app.ROOT = original_root
        report.update(end=datetime.datetime.now().astimezone().isoformat(), elapsed_seconds=round(time.perf_counter() - started, 3),
                      exit_code=exit_code, status='已通过' if exit_code == 0 else '失败')
        (artifacts / 'http_examples.json').write_text(json.dumps(exchanges, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        (artifacts / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(dict(report, artifacts=str(artifacts)), ensure_ascii=False), flush=True)
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
