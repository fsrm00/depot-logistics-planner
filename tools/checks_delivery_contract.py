"""Self-containment evidence for the delivery workbench deliverable.

Replays the read-only/contract checks that an independent reviewer would make and
writes a machine-checkable record next to the browser evidence.  It never writes
outside its own output directory plus the transient draft it removes afterwards.
"""
from __future__ import annotations

import ast
import hashlib
import json
import sys
import threading
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from check_runtime import ROOT

sys.path.insert(0, str(ROOT))

BASELINE = {
    'checks/input-review-20261130/DSH-integration/mapping.json':
        '8ac76f6294a1d59faf6bcf7960a4e7fe2a6f1d41cabfbe19e9a87a182c06ef74',
    '系统输入/01车计划.xlsx':
        'bffa8405a8e093d78a4c989991f64efd10a539d74e51e91a7c00e602ea978ea4',
    '系统输入/市域轨交架修项目一期Bom清单20261105(1).xlsx':
        'e87e2c2cad8bc5983450e8c3a8070cd7ca308a763b8c8efa1aa4f558275edd49',
}
PROBLEM_CODES = ('bom_branch_missing', 'bom_branch_not_level2', 'bom_branch_name_mismatch',
                 'bom_target_missing', 'bom_l2_missing', 'bom_target_branch_mismatch')


@dataclass
class Evidence:
    checks: list[dict] = field(default_factory=list)

    def add(self, name: str, ok: bool, detail: str) -> None:
        self.checks.append({'check': name, 'status': 'passed' if ok else 'failed', 'detail': detail})
        print(('通过：' if ok else '失败：') + f'{name}（{detail}）', flush=True)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    import app
    from delivery_api import DeliveryApiError, _safe_draft_name

    out_dir = ROOT / 'checks' / 'delivery_workbench_runs' / 'contract-evidence'
    out_dir.mkdir(parents=True, exist_ok=True)
    evidence = Evidence()

    # 1) baseline files untouched
    for raw, expected in BASELINE.items():
        path = Path(raw) if Path(raw).is_absolute() else (ROOT / raw)
        evidence.add(f'基准文件未变：{path.name}', path.is_file() and sha256(path) == expected,
                     sha256(path) if path.is_file() else 'missing')

    # 2) no duplicate literal keys anywhere in delivery_input
    duplicates = []
    for path in sorted((ROOT / 'delivery_input').glob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                seen = set()
                for key in node.keys:
                    if isinstance(key, ast.Constant):
                        if key.value in seen:
                            duplicates.append(f'{path.name}:{key.lineno}:{key.value}')
                        seen.add(key.value)
    evidence.add('delivery_input 无重复字面键（F601 等价检查）', not duplicates, str(duplicates))

    # 3) validate_against_sources keeps problem code in ``code`` and BOM code in ``bom_code``
    source = (ROOT / 'delivery_input' / 'mapping.py').read_text(encoding='utf-8')
    shape_ok = all(f"'code': '{code}'" in source for code in PROBLEM_CODES)
    shape_ok = shape_ok and source.count("'bom_code':") == 6
    evidence.add('6 类 BOM 问题保留 code=问题码 / bom_code=BOM 编码', shape_ok,
                 f"problem codes={shape_ok}, bom_code occurrences={source.count(chr(39) + 'bom_code' + chr(39) + ':')}")

    # 4) draft name guard cannot escape the draft directory
    blocked = []
    for bad in ('../x', 'a/b', 'a\\b', '/abs', '..', '.', 'x' * 90, 'a*b', 'a:b'):
        try:
            _safe_draft_name(bad)
        except DeliveryApiError:
            blocked.append(bad)
    evidence.add('草稿名越界/非法字符全部被拒', len(blocked) == 9, f'{len(blocked)}/9 rejected')

    # 5) HTTP contract over a real loopback port
    app.WORKSPACE = app.Workspace()
    server = app.bind_server(app.Handler, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    draft_path = ROOT / 'projects' / 'delivery_drafts' / '契约自测_临时草稿.json'

    def get(path):
        with urlopen(base + path, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))

    def get_raw(path):
        with urlopen(base + path, timeout=60) as resp:
            return resp.status, resp.read()

    def post(path, payload, token):
        request = Request(base + path, data=json.dumps(payload).encode('utf-8'),
                          headers={'Content-Type': 'application/json', 'X-Editor-Token': token},
                          method='POST')
        with urlopen(request, timeout=180) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))

    try:
        status, presets = get('/api/delivery/presets')
        token = presets['token']
        evidence.add('GET /api/delivery/presets 返回 token/defaults/drafts/map_projects',
                     status == 200 and {'defaults', 'drafts', 'map_projects'} <= set(presets),
                     f'status={status}, projects={len(presets["map_projects"])}')
        workstation_names = [n for project in presets['map_projects'] for n in project['workstations']]
        evidence.add('地图参考包含工位/接入点名称（annotations[].text）', bool(workstation_names),
                     f'{len(workstation_names)} 个工位名，例如 {workstation_names[:2]}')

        for route in ('/', '/plant-viewer', '/delivery-workbench',
                      '/delivery-workbench.js', '/delivery-workbench.css'):
            status, body = get_raw(route)
            evidence.add(f'页面/静态资源 200：{route}', status == 200 and len(body) > 100, f'{len(body)} bytes')

        status, loaded = post('/api/delivery/load', {'source_mode': 'builtin_demo'}, token)
        classes = loaded['mapping_assist']['classes']
        evidence.add('内置演示：2 已映射 / 2 精确同名 / 1 模糊 / 第 11、12 天',
                     status == 200 and len(classes['already_mapped']) == 2
                     and len(classes['exact_name_candidates']) == 2
                     and len(classes['fuzzy_candidates']) == 1
                     and [d['day_index'] for d in loaded['recommended_days'][:2]] == [11, 12],
                     f'classes={ {k: len(v) for k, v in classes.items()} }')

        status, filtered = post('/api/delivery/filter-day',
                                {'case_id': 'demo-06car', 'days': [11]}, token)
        evidence.add('单日过滤只保留第 11 天', status == 200
                     and [b['index'] for b in filtered['case']['day_blocks']] == [11]
                     and len(filtered['case']['delivery_candidates']) == 2,
                     f'candidates={len(filtered["case"]["delivery_candidates"])}, gaps={len(filtered["gaps"])}')

        status, blocked_payload = post('/api/delivery/build-snapshot',
                                       {'case_id': 'demo-06car', 'days': [11], 'overlay_params': {}}, token)
        codes = {item['code'] for item in blocked_payload['blocking_gaps']}
        evidence.add('缺参时拒绝生成快照且逐条列出缺项',
                     status == 200 and blocked_payload['blocked'] and 'load_mass_missing' in codes
                     and 'snapshot' not in blocked_payload,
                     f'{len(codes)} 类缺项：{sorted(codes)}')

        params = {'scenario_kind': 'synthetic', 'pickup_id': 'EVID_STORE', 'delivery_id': 'EVID_STATION',
                  'cargo_mass_kg': 50.0, 'load_s': 10.0, 'unload_s': 10.0, 'release_s': 0.0,
                  'due_s': 600.0, 'distance_m': 15.0, 'travel_s': 20.0,
                  'vehicle': {'id': 'EVID_V1', 'type_id': 'EVID_FORK', 'capacity_kg': 500.0}, 'tool': None}
        status, built = post('/api/delivery/build-snapshot',
                             {'case_id': 'demo-06car', 'days': [11], 'overlay_params': params}, token)
        mandatory = all(task['mandatory'] is True for task in built['snapshot']['tasks'])
        evidence.add('参数齐备后生成 synthetic 快照且任务强制 mandatory',
                     status == 200 and built['ready'] and built['scenario_kind'] == 'synthetic' and mandatory,
                     f'snapshot_id={built.get("snapshot_id")}, problem_id={built.get("problem_id")}')

        status, fetched = get(f'/api/delivery/snapshot?snapshot_id={built["snapshot_id"]}')
        evidence.add('GET /api/delivery/snapshot 只读回读同一快照',
                     status == 200 and fetched['input_hash'] == built['input_hash'],
                     f'input_hash={fetched["input_hash"][:12]}…')

        from plant_api import PlantWorkspace
        plant = PlantWorkspace(ROOT)
        case = plant.load_case({'snapshot': built['snapshot']})
        solved = plant.solve({'problem_id': case['problem_id'], 'input_hash': case['input_hash'],
                              'engine': 'ortools_cpsat', 'time_limit_s': 5})
        evidence.add('快照经 PlantWorkspace.solve 求解且 audit.valid=True',
                     solved['status'] in ('PROVEN_OPTIMAL', 'FEASIBLE')
                     and solved['independent_validation']['valid'] and len(solved['actions']) > 0,
                     f'status={solved["status"]}, actions={len(solved["actions"])}')

        status, saved = post('/api/delivery/save-draft',
                             {'draft_name': '契约自测_临时草稿',
                              'state': {'source_mode': 'builtin_demo', 'case_id': 'demo-06car', 'days': [11]}},
                             token)
        evidence.add('草稿写入 projects/delivery_drafts/ 且可恢复',
                     status == 200 and saved['saved_path'] == 'projects/delivery_drafts/契约自测_临时草稿.json'
                     and draft_path.is_file(), saved.get('saved_path', ''))
        status, restored = post('/api/delivery/load', {'draft_name': '契约自测_临时草稿'}, token)
        evidence.add('恢复草稿返回 draft_state 且不改原始文件',
                     status == 200 and restored['draft_state']['draft_name'] == '契约自测_临时草稿',
                     f'days={restored["draft_state"]["state"]["days"]}')

        try:
            urlopen(Request(base + '/api/delivery/load',
                            data=b'{"source_mode":"builtin_demo"}',
                            headers={'Content-Type': 'application/json'}, method='POST'), timeout=10)
            no_token = 'accepted'
        except HTTPError as exc:
            no_token = exc.code
        evidence.add('POST 无 X-Editor-Token 被 403 拒绝', no_token == 403, f'status={no_token}')
    except Exception:
        evidence.add('接口契约取证异常', False, traceback.format_exc().strip().splitlines()[-1])
    finally:
        server.shutdown()
        server.server_close()
        draft_path.unlink(missing_ok=True)

    for raw, expected in BASELINE.items():
        path = Path(raw) if Path(raw).is_absolute() else (ROOT / raw)
        evidence.add(f'取证后基准文件仍一致：{path.name}', path.is_file() and sha256(path) == expected, expected[:12])

    failed = [item for item in evidence.checks if item['status'] != 'passed']
    report = {'status': 'passed' if not failed else 'failed',
              'checks': evidence.checks,
              'baseline_sha256': {Path(k).name: v for k, v in BASELINE.items()}}
    (out_dir / 'contract-evidence.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'\n合计 {len(evidence.checks)} 项，失败 {len(failed)} 项；产物 {out_dir / "contract-evidence.json"}', flush=True)
    return 0 if not failed else 1


if __name__ == '__main__':
    raise SystemExit(main())
