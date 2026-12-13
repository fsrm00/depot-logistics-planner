"""Bounded real-HTTP/browser capability checks and in-memory mutation controls."""
import argparse
from contextlib import ExitStack
from copy import deepcopy
import datetime
import hashlib
import importlib
import json
from pathlib import Path
import re
import sys
import threading
import time
import traceback
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from check_runtime import ROOT, run_recorded, succeeded


ENDPOINTS = {
    'benchmark': '/api/benchmark/solver/capabilities',
    'grid': '/api/grid/capabilities',
    'business': '/api/business/solver/capabilities',
    'drawing': '/api/drawing/capabilities',
}
MODULES = {'benchmark': 'benchmark_api', 'grid': 'grid_api', 'business': 'business', 'drawing': 'drawing_api'}
CHIP = '[data-capability="business-solver"]'


def sanitized(value):
    if isinstance(value, dict):
        return {key: '<redacted>' if key == 'token' else sanitized(item) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitized(item) for item in value]
    return value


def write_json(path, value):
    path.write_text(json.dumps(sanitized(value), ensure_ascii=False, indent=2, allow_nan=False) + '\n',
                    encoding='utf-8-sig')


def without_token(value):
    return {key: item for key, item in value.items() if key != 'token'}


def same_json(left, right):
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(right, sort_keys=True, allow_nan=False)


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def worker(args):
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(args.root))
    app = importlib.import_module('app')
    require(Path(app.__file__).resolve() == args.root / 'app.py', 'Wrong application imported')
    if not args.http_only:
        from playwright.sync_api import expect, sync_playwright

    args.output.mkdir(parents=True, exist_ok=False)
    started = time.perf_counter()
    watched = ['app.py', 'ui/app.js', 'ui/index.html', 'benchmark_api.py', 'grid_api.py', 'business.py', 'drawing_api.py']
    hashes = {name: hashlib.sha256((args.root / name).read_bytes()).hexdigest() for name in watched}
    report = dict(start=datetime.datetime.now().astimezone().isoformat(), source_root=str(args.root),
                  source_sha256=hashes, python=sys.executable, checks=[], observations=[],
                  check_contract='four_surfaces_and_authoritative_limitations_v2',
                  suite_scope='http_only' if args.http_only else 'http_and_chrome',
                  browser_status='not_executed_http_only' if args.http_only else 'pending',
                  script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  evidence_kind='Real loopback HTTP only; browser explicitly not executed' if args.http_only else
                  'Real loopback HTTP and Chrome; synthetic providers/mutations explicitly labeled')
    report['scope_limits'] = ['Document evidence paths and bytes are checked, not natural-language truth.',
                              'Changing an authoritative declaration and every copy consistently requires semantic review.']
    document_hashes = {}
    exchanges = []
    fault = {'ui_constant': False, 'outage': False}
    original_script = (args.root / 'ui/app.js').read_text(encoding='utf-8-sig')
    pattern = r'function bizSolverCapability\(\)\s*\{[\s\S]*?(?=async function loadCapabilities\()'
    mutant_script, replacements = re.subn(
        pattern, "function bizSolverCapability(){return {known:true,implemented:false,"
        "text:'求解未执行',detail:''};}\n", original_script)
    require(replacements == 1, 'UI mutation anchor changed; update test, do not skip mutation')
    app.WORKSPACE = app.Workspace()

    class TestHandler(app.Handler):
        def do_GET(self):
            if fault['ui_constant'] and self.path.split('?')[0] == '/app.js':
                return self.reply(200, mutant_script.encode('utf-8'), 'text/javascript; charset=utf-8')
            return super().do_GET()

        def do_POST(self):
            if fault['outage'] and self.path == '/api/capabilities' and self.headers.get('X-Editor-Token') == app.TOKEN:
                return self.reply(503, {'issue': {'code': 'SYNTHETIC_OUTAGE', 'message': '合成能力服务故障'}})
            return super().do_POST()

    server = app.bind_server(TestHandler, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = 'http://127.0.0.1:' + str(server.server_port)
    report['origin'] = origin
    exit_code = 1
    phase = 'baseline'

    def request(path, method='POST', payload=None, token='valid', status=200):
        headers = {'Content-Type': 'application/json'}
        if token == 'valid':
            headers['X-Editor-Token'] = app.TOKEN
        elif token == 'invalid':
            headers['X-Editor-Token'] = 'SYNTHETIC_INVALID_TOKEN'
        body = None if method == 'GET' else json.dumps(payload or {}, ensure_ascii=False).encode('utf-8-sig')
        try:
            response = urlopen(Request(origin + path, data=body, headers=headers, method=method), timeout=4)
        except HTTPError as error:
            response = error
        with response:
            actual_status = response.status
            value = json.loads(response.read().decode('utf-8-sig'))
        exchanges.append(dict(phase=phase, method=method, path=path, token_kind=token,
                              request=payload, status=actual_status, response=sanitized(value)))
        write_json(args.output / 'http_真实请求.json', exchanges)
        require(actual_status == status, f'{path}: expected {status}, got {actual_status}: {value}')
        return value

    def record(label, operation, expected_rejection=''):
        began = time.perf_counter()
        try:
            operation()
            require(not expected_rejection, 'Mutation escaped the acceptance oracle')
            item = dict(label=label, status='passed', phase=phase)
        except AssertionError as error:
            if not expected_rejection or expected_rejection not in str(error):
                raise
            item = dict(label=label, status='passed', phase=phase, expected_rejection=True, rejection=str(error))
        item['elapsed_s'] = round(time.perf_counter() - began, 4)
        report['checks'].append(item)
        write_json(args.output / 'result_能力验收.json', report)
        print(label + ': passed', flush=True)

    def state():
        return dict(drawing=without_token(request('/api/state', 'GET')),
                    business=without_token(request('/api/business/state', 'GET')))

    def limitations_union(surfaces):
        entries = []
        identifiers = set()
        for surface in ENDPOINTS:
            capability = surfaces[surface]
            limitations = capability.get('limitations')
            require(isinstance(limitations, list), surface + ' limitations must be a list')
            for entry in limitations:
                require(isinstance(entry, dict) and set(entry) == {'id', 'item', 'reason', 'evidence'},
                        'Invalid limitation fields: ' + surface)
                require(all(isinstance(value, str) and value.strip() for value in entry.values()),
                        'Limitation values must be nonempty strings')
                identifier = entry['id']
                require(identifier.startswith(surface + '.'), 'Limitation id has wrong surface prefix')
                require(identifier not in identifiers, 'Duplicate limitation id: ' + identifier)
                identifiers.add(identifier)
                evidence = entry['evidence']
                if surface == 'grid':
                    require(evidence == 'grid_api.capabilities.unsupported', 'Unrecognized grid evidence')
                    require(identifier == 'grid.' + entry['item'] and entry['item'] in capability['unsupported'],
                            'Grid limitation is not supported by unsupported field')
                elif surface == 'benchmark':
                    require(evidence == 'benchmark_api.capabilities.factory_compiler_implemented'
                            and identifier == 'benchmark.factory_compiler'
                            and capability.get('factory_compiler_implemented') is False,
                            'Benchmark limitation contradicts authority field')
                elif surface == 'business':
                    require(evidence == 'business.capabilities.implemented' and identifier == 'business.solver'
                            and capability.get('implemented') is False, 'Business limitation contradicts authority field')
                else:
                    relative_path = Path(evidence.split('#', 1)[0])
                    require(not relative_path.is_absolute() and '..' not in relative_path.parts,
                            'Unsafe document evidence path')
                    document = (args.root / relative_path).resolve()
                    require(document.is_relative_to(args.root) and document.suffix.lower() == '.md'
                            and document.is_file(), 'Missing document evidence: ' + evidence)
                    digest = hashlib.sha256(document.read_bytes()).hexdigest()
                    previous = document_hashes.setdefault(str(relative_path), digest)
                    require(previous == digest, 'Document evidence changed during checks')
                    if identifier == 'drawing.photo_import':
                        require(capability.get('raster_or_photo_import') is False,
                                'Photo limitation contradicts authority field')
                entries.append(deepcopy(entry))
            if surface == 'grid':
                unsupported = capability.get('unsupported')
                require(isinstance(unsupported, list) and all(isinstance(item, str) for item in unsupported),
                        'Invalid legacy grid unsupported')
                require(len(unsupported) == len(set(unsupported)), 'Duplicate legacy grid unsupported')
                require({entry['id'] for entry in limitations} == {'grid.' + item for item in unsupported},
                        'Grid limitation coverage differs from legacy unsupported')
            required_flag = {'benchmark': ('factory_compiler_implemented', 'benchmark.factory_compiler'),
                             'business': ('implemented', 'business.solver')}.get(surface)
            if required_flag is not None:
                field, identifier = required_flag
                require(type(capability.get(field)) is bool, 'Unknown authority boolean: ' + field)
                require((identifier in identifiers) == (capability[field] is False),
                        'Missing or contradictory limitation for ' + identifier)
        return entries

    def aggregate_matches():
        aggregate = request('/api/capabilities')
        require(aggregate.get('read_only') is True, 'read_only must be true')
        require(set(ENDPOINTS) == set(aggregate.get('surfaces', {})), 'Missing or unexpected surface')
        authorities = {}
        for surface, endpoint in ENDPOINTS.items():
            direct = request(endpoint)
            authorities[surface] = direct
            require(same_json(aggregate['surfaces'][surface], direct), f'Aggregate differs from {surface} authority')
            require(aggregate.get('sources', {}).get(surface) == endpoint, f'Wrong source for {surface}')
        expected = limitations_union(authorities)
        actual = aggregate.get('unsupported')
        require(isinstance(actual, list) and all(isinstance(entry, dict) for entry in actual),
                'Unsupported union must be a list of objects')
        actual_ids = [entry.get('id') for entry in actual]
        require(all(isinstance(identifier, str) for identifier in actual_ids), 'Invalid unsupported id')
        require(len(actual_ids) == len(set(actual_ids)), 'Duplicate unsupported id')
        require(same_json(sorted(actual, key=lambda entry: entry['id']), sorted(expected, key=lambda entry: entry['id'])),
                'Unsupported union differs from authoritative limitations')
        report['document_evidence_sha256'] = deepcopy(document_hashes)
        return aggregate

    def readonly_oracle():
        before = state()
        request('/api/capabilities')
        require(state() == before, 'Capability request mutated drawing/business state')

    def providers(values):
        stack = ExitStack()
        for surface, module_name in MODULES.items():
            module = importlib.import_module(module_name)
            stack.enter_context(patch.object(module, 'capabilities', lambda surface=surface: deepcopy(values[surface])))
        return stack

    try:
        initial_state = state()
        def method_oracle(endpoint):
            issue = request(endpoint, 'GET', token='none', status=405).get('issue', {})
            require(issue.get('code') == 'METHOD_NOT_ALLOWED', 'Wrong 405 issue')
            require(issue.get('details', {}).get('allowed') == ['POST'], 'Wrong allowed methods')
        record('GET聚合明确405及允许方法', lambda: method_oracle('/api/capabilities'))
        record('GET绘图权威明确405及允许方法', lambda: method_oracle('/api/drawing/capabilities'))
        record('缺失token明确403', lambda: request('/api/capabilities', token='none', status=403))
        record('错误token明确403', lambda: request('/api/capabilities', token='invalid', status=403))
        record('绘图权威缺失token明确403', lambda: request('/api/drawing/capabilities', token='none', status=403))
        record('绘图权威错误token明确403', lambda: request('/api/drawing/capabilities', token='invalid', status=403))
        record('真实四面聚合与限制清单逐字段一致', aggregate_matches)
        baseline = {surface: request(endpoint) for surface, endpoint in ENDPOINTS.items()}
        for surface, endpoint in ENDPOINTS.items():
            if surface == 'drawing':
                continue
            record(surface + '既有GET兼容POST（只剔除传输token）', lambda surface=surface, endpoint=endpoint: require(
                same_json(without_token(request(endpoint, 'GET', token='none')), baseline[surface]),
                'GET/POST mismatch'))
        record('真实能力查询不改变绘图及完整业务State', readonly_oracle)
        record('405与403负路径同样不改变状态', lambda: require(state() == initial_state, 'Negative path mutated state'))

        sentinel = 'SYNTHETIC_CAP_' + uuid4().hex
        synthetic = deepcopy(baseline)
        synthetic['grid']['max_nodes'] = 73
        synthetic['benchmark']['max_time_limit_s'] = 37
        synthetic['business']['message'] = sentinel
        synthetic['business']['implemented'] = False
        require(type(baseline['drawing']['map_marks']) is bool
                and type(baseline['drawing']['promote_drawing_geometry']) is bool, 'Unknown drawing booleans')
        synthetic['drawing']['map_marks'] = not baseline['drawing']['map_marks']
        synthetic['drawing']['promote_drawing_geometry'] = not baseline['drawing']['promote_drawing_geometry']
        phase = 'synthetic_provider_false'
        with providers(synthetic):
            record('四面供应方变化含drawing两布尔字段必须穿过HTTP聚合', aggregate_matches)
            if args.http_only:
                synthetic['business']['implemented'] = True
                synthetic['business']['problem_snapshot_implemented'] = True
                synthetic['business']['limitations'] = []
                phase = 'synthetic_provider_true'
                record('业务供应方启用后限制项同步退出聚合', aggregate_matches)
            else:
                with sync_playwright() as driver:
                    options = dict(headless=True, timeout=12000)
                    if args.browser != 'chromium':
                        options['channel'] = args.browser
                    browser = driver.chromium.launch(**options)
                    report['browser_version'] = browser.version
                    context = browser.new_context(viewport=dict(width=1440, height=1000), locale='zh-CN')
                    context.set_default_timeout(2500)
                    page_errors = []
                    try:
                        def browser_oracle(implemented, screenshot):
                            page = context.new_page()
                            page.on('pageerror', lambda error: page_errors.append(str(error)))
                            try:
                                with page.expect_response(lambda response: response.url == origin + '/api/capabilities') as pending:
                                    page.goto(origin + '/map-editor', wait_until='networkidle', timeout=8000)
                                require(pending.value.status == 200, 'Browser did not fetch live capabilities')
                                require(pending.value.json()['surfaces']['business']['message'] == sentinel,
                                        'Browser response did not carry provider sentinel')
                                exchanges.append(dict(phase=phase, method='POST', path='/api/capabilities',
                                                      transport='browser', status=pending.value.status,
                                                      response=sanitized(pending.value.json())))
                                write_json(args.output / 'http_真实请求.json', exchanges)
                                page.locator('#capabilityPanel > summary').click()
                                expect(page.locator('#capabilityBody')).to_contain_text(sentinel)
                                page.screenshot(path=str(args.output / (Path(screenshot).stem + '_能力面板.png')), full_page=True)
                                page.locator('[data-mode="biz"]').click()
                                chip = page.locator(CHIP)
                                expect(chip).to_have_count(1)
                                try:
                                    expect(chip).to_have_text('求解可用' if implemented else '求解未执行')
                                    expect(chip).to_have_attribute('title', re.compile(re.escape(sentinel)))
                                except AssertionError as error:
                                    raise AssertionError('UI_CAPABILITY_MISMATCH: ' + str(error)) from error
                                page.screenshot(path=str(args.output / screenshot), full_page=True)
                            except Exception:
                                try:
                                    page.screenshot(path=str(args.output / (phase + '_失败现场.png')),
                                                    full_page=True, timeout=2000)
                                except Exception as error:
                                    report['observations'].append('Failure screenshot unavailable: ' + str(error))
                                raise
                            finally:
                                page.close()
    
                        record('真实Chrome显示供应方哨兵及false能力', lambda: browser_oracle(False, '01_接口哨兵.png'))
                        synthetic['business']['implemented'] = True
                        synthetic['business']['problem_snapshot_implemented'] = True
                        synthetic['business']['limitations'] = []
                        phase = 'synthetic_provider_true'
                        record('业务供应方启用后限制项同步退出聚合', aggregate_matches)
                        record('切换后端implemented=true必须改变业务chip', lambda: browser_oracle(True, '02_能力切换.png'))
                        phase = 'synthetic_mutant_ui_constant'
                        fault['ui_constant'] = True
                        try:
                            record('破坏性控制：UI改回常量必须被浏览器判据拒绝',
                                   lambda: browser_oracle(True, 'unexpected_mutant_pass.png'), 'UI_CAPABILITY_MISMATCH:')
                            require(not page_errors, 'UI mutation must fail semantic check, not crash JS')
                        finally:
                            fault['ui_constant'] = False
                        phase = 'synthetic_outage_after_cached_success'
                        page = context.new_page()
                        try:
                            page.goto(origin + '/map-editor', wait_until='networkidle', timeout=8000)
                            page.locator('#capabilityPanel > summary').click()
                            expect(page.locator('#capabilityBody')).to_contain_text('已实现求解')
                            fault['outage'] = True
                            with page.expect_response(lambda response: response.url == origin + '/api/capabilities') as pending:
                                page.locator('#reloadCapabilities').click()
                            require(pending.value.status == 503, 'Synthetic outage was not exercised')
                            exchanges.append(dict(phase=phase, method='POST', path='/api/capabilities',
                                                  transport='browser', status=503, response=pending.value.json()))
                            write_json(args.output / 'http_真实请求.json', exchanges)
                            expect(page.locator('#capabilityBody')).to_contain_text('能力未知')
                            page.locator('[data-mode="biz"]').click()
                            expect(page.locator(CHIP)).to_have_text('求解能力未知')
                            page.screenshot(path=str(args.output / '03_故障不沿用旧能力.png'), full_page=True)
                            record('接口503后丢弃旧能力并降级未知', lambda: require(not page_errors, str(page_errors)))
                        finally:
                            fault['outage'] = False
                            page.close()
                        report['page_errors'] = page_errors
                        report['browser_status'] = 'passed'
                    finally:
                        context.close()
                        browser.close()
    
        original_report = app.capabilities_report
        phase = 'synthetic_mutant_aggregate'
        def wrong_aggregate():
            value = original_report()
            value['surfaces']['grid']['max_nodes'] = -123
            return value
        with patch.object(app, 'capabilities_report', wrong_aggregate):
            record('破坏性控制：聚合层篡改权威字段必须被拒绝', aggregate_matches,
                   'Aggregate differs from grid authority')

        phase = 'synthetic_mutant_drawing_capabilities'
        def wrong_drawing():
            value = original_report()
            drawing = value['surfaces']['drawing']
            drawing['map_marks'] = not drawing['map_marks']
            drawing['promote_drawing_geometry'] = not drawing['promote_drawing_geometry']
            return value
        with patch.object(app, 'capabilities_report', wrong_drawing):
            record('破坏性控制：drawing能力谎报必须被拒绝', aggregate_matches,
                   'Aggregate differs from drawing authority')

        phase = 'synthetic_mutant_limitation_reason'
        def wrong_reason():
            value = original_report()
            require(bool(value['unsupported']), 'Limitation reason mutation has no target')
            value['unsupported'][0]['reason'] = 'SYNTHETIC_LIE_' + uuid4().hex
            return value
        with patch.object(app, 'capabilities_report', wrong_reason):
            record('破坏性控制：unsupported理由被篡改必须被拒绝', aggregate_matches,
                   'Unsupported union differs from authoritative limitations')

        phase = 'synthetic_mutant_extra_limitation'
        def extra_limitation():
            value = original_report()
            value['unsupported'].append(dict(id='drawing.synthetic_unfounded', item='SYNTHETIC_UNFOUNDED',
                                             reason='No authority supplied this entry', evidence='SYNTHETIC_NO_SOURCE'))
            return value
        with patch.object(app, 'capabilities_report', extra_limitation):
            record('破坏性控制：unsupported混入无依据项必须被拒绝', aggregate_matches,
                   'Unsupported union differs from authoritative limitations')

        phase = 'synthetic_mutant_missing_limitation'
        def missing_limitation():
            value = original_report()
            require(bool(value['unsupported']), 'Omission mutation has no target')
            value['unsupported'].pop()
            return value
        with patch.object(app, 'capabilities_report', missing_limitation):
            record('破坏性控制：unsupported漏项必须被拒绝', aggregate_matches,
                   'Unsupported union differs from authoritative limitations')

        phase = 'synthetic_mutant_duplicate_limitation'
        def duplicate_limitation():
            value = original_report()
            require(bool(value['unsupported']), 'Duplicate mutation has no target')
            value['unsupported'].append(deepcopy(value['unsupported'][0]))
            return value
        with patch.object(app, 'capabilities_report', duplicate_limitation):
            record('破坏性控制：unsupported重复id必须被拒绝', aggregate_matches, 'Duplicate unsupported id')

        phase = 'synthetic_mutant_authority_flag_contradiction'
        contradictory = deepcopy(baseline)
        contradictory['business']['implemented'] = True
        with providers(contradictory):
            record('破坏性控制：权威声明与自身限制矛盾也必须被拒绝', aggregate_matches,
                   'Business limitation contradicts authority field')

        phase = 'synthetic_mutant_drawing_write'
        original_name = app.WORKSPACE.editor.project['name']
        def mutating_report():
            app.WORKSPACE.editor.project['name'] = 'SYNTHETIC_FORBIDDEN_MUTATION'
            return original_report()
        try:
            with patch.object(app, 'capabilities_report', mutating_report):
                record('破坏性控制：查询偷偷改绘图必须被拒绝', readonly_oracle,
                       'Capability request mutated drawing/business state')
        finally:
            app.WORKSPACE.editor.project['name'] = original_name

        phase = 'synthetic_mutant_business_write'
        original_name = app.WORKSPACE.business.scenario['name']
        def mutating_business_report():
            app.WORKSPACE.business.scenario['name'] = 'SYNTHETIC_FORBIDDEN_BUSINESS_MUTATION'
            return original_report()
        try:
            with patch.object(app, 'capabilities_report', mutating_business_report):
                record('破坏性控制：查询偷偷改业务必须被拒绝', readonly_oracle,
                       'Capability request mutated drawing/business state')
        finally:
            app.WORKSPACE.business.scenario['name'] = original_name
        phase = 'restored_baseline'
        record('撤除合成变异后真实权威及只读性恢复', lambda: (aggregate_matches(), readonly_oracle()))
        record('被测源文件字节未改写', lambda: require(all(
            hashlib.sha256((args.root / name).read_bytes()).hexdigest() == value for name, value in hashes.items()),
            'Source files changed during checks'))
        record('所引文档字节未改写', lambda: require(all(
            hashlib.sha256((args.root / name).read_bytes()).hexdigest() == value
            for name, value in document_hashes.items()), 'Document evidence changed during checks'))
        exit_code = 0
    except Exception:
        report['error'] = traceback.format_exc()
        report['failed_phase'] = phase
        print(report['error'], flush=True)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        status = 'partial_http_only' if exit_code == 0 and args.http_only else 'passed' if exit_code == 0 else 'failed'
        report.update(exit_code=exit_code, status=status,
                      end=datetime.datetime.now().astimezone().isoformat(),
                      elapsed_s=round(time.perf_counter() - started, 4))
        write_json(args.output / 'result_能力验收.json', report)
        print(json.dumps(dict(report, artifacts=str(args.output)), ensure_ascii=False), flush=True)
    return exit_code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT, help='Read-only application source root under review')
    parser.add_argument('--browser', choices=['chrome', 'msedge', 'chromium'], default='chrome')
    parser.add_argument('--timeout', type=int, default=60, choices=range(1, 61))
    parser.add_argument('--output', type=Path)
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--http-only', action='store_true', help='Explicit partial suite: browser remains not executed')
    args = parser.parse_args()
    args.root = args.root.resolve()
    if args.output is None:
        stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        args.output = ROOT / 'checks/capabilities_runs' / stamp
    args.output = args.output.resolve()
    if args.worker:
        return worker(args)
    command = [sys.executable, '-B', '-X', 'utf8', '-u', str(Path(__file__).resolve()), '--worker',
               '--root', str(args.root), '--browser', args.browser, '--output', str(args.output)]
    if args.http_only:
        command.append('--http-only')
    result = run_recorded('capabilities_http' if args.http_only else 'capabilities', command, args.timeout)
    return 0 if succeeded(result) else 1


if __name__ == '__main__':
    raise SystemExit(main())
