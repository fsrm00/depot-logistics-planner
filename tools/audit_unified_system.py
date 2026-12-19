"""Comprehensive positive, negative, fool-proofing, and DB-consistency audit for the unified V2 system.

Runs exclusively against isolated copies under ``checks/debug_20261213_runs/``.
Never modifies ``data/logistics.sqlite3``.
"""
from __future__ import annotations

import base64
from contextlib import closing
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from delivery_api import (  # noqa: E402
    DEMO_BOM_ROWS,
    DEMO_DAY_SPECS,
    DEMO_PLAN_SHEET,
    DEMO_PROCESS_ROWS,
    _DAY_START_COLUMN,
    _DAY_WIDTH,
    _write_demo_workbook,
    demo_bom_sheet,
    demo_plan_sheet,
    index_to_col,
)
from local_data import DataError, LocalStore, validate_contents  # noqa: E402
from run_store import recover as recover_runs  # noqa: E402

RUN_ROOT = ROOT / 'checks' / 'debug_20261213_runs'
SANDBOX_CLEAN = RUN_ROOT / 'sandbox_clean'
SANDBOX_SEEDED = RUN_ROOT / 'sandbox_seeded'
FIXTURES_DIR = RUN_ROOT / 'fixtures'
AUDIT_WORK = RUN_ROOT / 'audit_work'
REPORT_PATH = RUN_ROOT / 'audit_report.json'
PYTHON = ROOT / '.venv' / 'Scripts' / 'python.exe'


class HttpClient:
    def __init__(self, origin: str):
        self.origin = origin.rstrip('/')
        self.opener = build_opener(ProxyHandler({}))
        with self.opener.open(self.origin + '/api/portal/bootstrap', timeout=10) as resp:
            self.token = json.load(resp)['token']

    def get(self, path: str, timeout: float = 15.0) -> tuple[int, dict]:
        req = Request(self.origin + path)
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode('utf-8-sig'))
        except HTTPError as exc:
            raw = exc.read().decode('utf-8-sig', errors='replace')
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, {'raw': raw}

    def post(self, route: str, data: dict, timeout: float = 30.0) -> tuple[int, dict]:
        req = Request(
            self.origin + '/api/' + route.lstrip('/'),
            json.dumps(data, ensure_ascii=False).encode('utf-8'),
            {'Content-Type': 'application/json', 'X-Editor-Token': self.token},
        )
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode('utf-8-sig'))
        except HTTPError as exc:
            raw = exc.read().decode('utf-8-sig', errors='replace')
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, {'raw': raw}


class IsolatedServer:
    def __init__(self, data_dir: Path, port: int = 0):
        self.data_dir = Path(data_dir).resolve()
        self.port = port
        self.proc: subprocess.Popen | None = None
        self.origin: str = ''

    def __enter__(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ('LOGISTICS_DATA_DIR', 'LOGISTICS_TEST_DATA_ROOT', 'HTTP_PROXY', 'HTTPS_PROXY')}
        env['NO_PROXY'] = '127.0.0.1,localhost,::1'
        cmd = [str(PYTHON), '-X', 'utf8', '-u', str(ROOT / 'app.py'),
               '--port', str(self.port), '--isolated-test', '--data-dir', str(self.data_dir), '--no-browser']
        self.proc = subprocess.Popen(
            cmd, cwd=str(ROOT), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace'
        )
        deadline = time.monotonic() + 20.0
        lines = []
        assert self.proc.stdout is not None
        while time.monotonic() < deadline:
            line = self.proc.stdout.readline()
            if not line:
                if self.proc.poll() is not None:
                    raise RuntimeError(f'Server exited early ({self.proc.returncode}): {"".join(lines)}')
                time.sleep(0.05)
                continue
            lines.append(line)
            m = re.search(r'http://127\.0\.0\.1:(\d+)', line)
            if m:
                self.origin = f'http://127.0.0.1:{m.group(1)}'
                out_pipe = self.proc.stdout

                def _drain_pipe(stream):
                    try:
                        for _ in stream:
                            pass
                    except Exception:
                        pass

                import threading
                threading.Thread(target=_drain_pipe, args=(out_pipe,), daemon=True).start()
                return self
        raise TimeoutError(f'Server failed to bind in time: {"".join(lines)}')

    def __exit__(self, exc_type, exc, tb):
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)


def clone_sandbox(source_dir: Path, name: str) -> Path:
    dest = AUDIT_WORK / name
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    src_db = source_dir / 'logistics.sqlite3'
    dst_db = dest / 'logistics.sqlite3'
    with closing(sqlite3.connect(src_db.as_uri() + '?mode=ro', uri=True)) as src, \
            closing(sqlite3.connect(dst_db)) as dst:
        src.backup(dst)
    if (source_dir / 'backups').is_dir():
        shutil.copytree(source_dir / 'backups', dest / 'backups')
    return dest


def build_fixtures() -> dict[str, Path]:
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}

    # 1. Non-xlsx & corrupt & empty-sheet
    txt = FIXTURES_DIR / 'bad_not_xlsx.txt'
    txt.write_text('not an excel file', encoding='utf-8')
    out['bad_txt'] = txt

    corrupt = FIXTURES_DIR / 'corrupt.xlsx'
    corrupt.write_bytes(b'PK\x03\x04corrupted-bytes-not-a-valid-zip')
    out['corrupt_xlsx'] = corrupt

    empty_xlsx = _write_demo_workbook(FIXTURES_DIR / 'empty_sheet.xlsx', [{'name': '空表', 'cells': {}, 'merges': []}])
    out['empty_xlsx'] = empty_xlsx

    # 2. Normal demo baseline
    out['demo_plan'] = _write_demo_workbook(FIXTURES_DIR / 'demo_plan_06.xlsx', [demo_plan_sheet()])
    out['demo_bom'] = _write_demo_workbook(FIXTURES_DIR / 'demo_bom.xlsx', [demo_bom_sheet()])

    # 3. BOM anomalies (0 qty, negative qty, non-numeric qty, missing unit) + matching plan
    bom_sheet = demo_bom_sheet()
    extra_bom = [
        ('...3', 'M_ZERO', '零数量测试物料', 0, 'PC', '物料'),
        ('...3', 'M_NEG', '负数量测试物料', -5, 'PC', '物料'),
        ('...3', 'M_TEXT_QTY', '文本数量测试物料', '待定', 'PC', '物料'),
        ('...3', 'M_NO_UNIT', '缺单位测试物料', 2, '', '物料'),
    ]
    start_row = 2 + len(DEMO_BOM_ROWS)
    for offset, (prefix, code, name, qty, unit, item_type) in enumerate(extra_bom):
        r = start_row + offset
        bom_sheet['cells'].update({
            f'A{r}': prefix, f'C{r}': item_type, f'D{r}': code,
            f'E{r}': name, f'G{r}': qty, f'H{r}': unit,
        })
    out['anom_bom'] = _write_demo_workbook(FIXTURES_DIR / 'anom_bom.xlsx', [bom_sheet])

    plan_sheet = demo_plan_sheet()
    for idx, name in enumerate(('零数量测试物料', '负数量测试物料', '文本数量测试物料', '缺单位测试物料'), start=11):
        plan_sheet['cells'][f'A{idx}'] = idx - 4
        plan_sheet['cells'][f'B{idx}'] = name
        plan_sheet['cells'][f'C{idx}'] = '测试班组'
        plan_sheet['cells'][f'E{idx}'] = 'TC'
        col = index_to_col(_DAY_START_COLUMN + 10 * _DAY_WIDTH)
        plan_sheet['cells'][f'{col}{idx}'] = '6-1'
        col2 = index_to_col(_DAY_START_COLUMN + 11 * _DAY_WIDTH)
        plan_sheet['cells'][f'{col2}{idx}'] = '6-2'
        col3 = index_to_col(_DAY_START_COLUMN + 11 * _DAY_WIDTH + 1)
        plan_sheet['cells'][f'{col3}{idx}'] = '6-3'
    out['anom_plan'] = _write_demo_workbook(FIXTURES_DIR / 'anom_plan.xlsx', [plan_sheet])

    # 4. Revised plan removing assigned row 5 vs unassigned row 7
    def plan_without_row(skip_row: int, fname: str) -> Path:
        cells = {}
        merges = []
        for position, spec in enumerate(DEMO_DAY_SPECS):
            start = _DAY_START_COLUMN + position * _DAY_WIDTH
            end = start + _DAY_WIDTH - 1
            columns = [index_to_col(index) for index in range(start, end + 1)]
            cells[f'{columns[0]}1'] = f'第{spec["index"]}天'
            merges.append(f'{columns[0]}1:{columns[-1]}1')
            if spec['date'] is not None:
                cells[f'{columns[0]}2'] = spec['date']
            for slot, letter in enumerate(columns, start=1):
                cells[f'{letter}3'] = slot
        cells['B4'] = '车体检修区'
        for row in DEMO_PROCESS_ROWS:
            if row['row'] == skip_row:
                continue
            ref = row['row']
            cells[f'B{ref}'] = row['name']
            cells[f'A{ref}'] = ref - 4
            cells[f'C{ref}'] = row['workstation']
            cells[f'E{ref}'] = 'TC'
            for day_index, value in row['scopes'].items():
                start = _DAY_START_COLUMN + (day_index - 1) * _DAY_WIDTH
                cells[f'{index_to_col(start)}{ref}'] = value
        return _write_demo_workbook(FIXTURES_DIR / fname, [{'name': DEMO_PLAN_SHEET, 'cells': cells, 'merges': merges}])

    out['plan_remove_used'] = plan_without_row(5, 'plan_remove_row5.xlsx')
    out['plan_remove_unused'] = plan_without_row(7, 'plan_remove_row7.xlsx')
    return out


class Recorder:
    def __init__(self):
        self.cases: list[dict] = []
        self.findings: list[dict] = []

    def record(self, category: str, name: str, passed: bool, detail: str = '', *, severity: str | None = None):
        self.cases.append({'category': category, 'name': name, 'passed': bool(passed), 'detail': detail})
        if not passed:
            self.findings.append({
                'severity': severity or 'P1',
                'category': category,
                'name': name,
                'detail': detail,
            })

    def check(self, category: str, name: str, cond: bool, detail: str = '', *, severity: str = 'P1'):
        self.record(category, name, cond, detail, severity=None if cond else severity)
        return cond


def upload_wb(client: HttpClient, kind: str, path: Path) -> tuple[int, dict]:
    b64 = base64.b64encode(path.read_bytes()).decode('ascii')
    return client.post('library/upload', {'kind': kind, 'name': path.name, 'content': b64})


def audit_category_a(rec: Recorder):
    work = clone_sandbox(SANDBOX_CLEAN, 'cat_a_positive')
    with IsolatedServer(work) as srv:
        c = HttpClient(srv.origin)
        st_code, st = c.post('data/status', {})
        rec.check('A_positive', 'cold_start_status_v2',
                  st_code == 200 and st['schema_version'] == 2 and Path(st['database_path']).resolve() == (work / 'logistics.sqlite3').resolve(),
                  f'status={st_code}')
        _, lib = c.post('library/list', {})
        rec.check('A_positive', 'foundation_copy_clean_bindings',
                  len(lib['files']) == 3 and len(lib['bindings']) == 0,
                  f'files={len(lib["files"])} bindings={len(lib["bindings"])}')
        _, maps = c.post('maps/list', {})
        _, params = c.post('parameters/list', {})
        rec.check('A_positive', 'foundation_copy_has_map_and_param',
                  len(maps['maps']) >= 1 and len(params['items']) >= 1,
                  f'maps={len(maps["maps"])} params={len(params["items"])}')

        # Activate 06 and 07
        files_by_name = {f['name']: f for f in lib['files']}
        p06 = next(f for n, f in files_by_name.items() if '06' in n and f['kind'] == 'plan')
        p07 = next(f for n, f in files_by_name.items() if '07' in n and f['kind'] == 'plan')
        bom = next(f for f in lib['files'] if f['kind'] == 'bom')

        # Re-upload idempotency test on 06 plan
        real_06 = ROOT / '系统输入' / p06['name']
        if real_06.is_file():
            up_code, up_res = upload_wb(c, 'plan', real_06)
            rec.check('A_positive', 'reupload_same_workbook_idempotent',
                      up_code == 200 and up_res['id'] == p06['id'], f'code={up_code}')

        trains_req = []
        for slot, tid, pfile, bsheet in (('A', '06', p06, 'BOM清单 (A批次普通)'), ('B', '07', p07, 'BOM清单（A批次轮缘）')):
            req = {'plan_version_id': pfile['id'], 'bom_version_id': bom['id'],
                   'plan_path': 'dbfile:' + pfile['id'], 'bom_path': 'dbfile:' + bom['id'], 'source_mode': 'custom',
                   'train_id': tid, 'plan_sheet': pfile['sheets'][0], 'bom_sheet': bsheet,
                   'new_batch': True, 'slot': slot}
            pc, prev = c.post('library/preview', req)
            ac, act = c.post('library/activate', dict(req, preview_hash=prev['preview_hash']))
            rec.check('A_positive', f'activate_train_{tid}', pc == 200 and ac == 200 and act.get('batch_id'),
                      f'pc={pc} ac={ac} {act}')
            lc, loaded = c.post('delivery/daily/load', dict(req, batch_id=act['batch_id'], new_batch=False))
            if lc != 200 or 'catalog' not in loaded:
                raise RuntimeError(f'daily/load failed for {tid}: {lc} {loaded}')
            op = next(i for i in loaded['catalog'] if i['name'] == '客室空调机组安装')
            if op.get('needs_review'):
                c.post('backlog/set-scope', {'task_id': op['task_id'], 'cars': [1, 2], 'reason': 'A类正向测试'})
            # Find a zero-material op if any
            zero_op = next((i for i in loaded['catalog'] if i['source'] == 'plan' and not i.get('outbound_bom_preview') and i['name'] != '客室空调机组安装' and not i.get('needs_review')), None)
            sels = [{'process_id': op['process_id'], 'cars': [1, 2], 'start_hour': 2, 'end_hour': 4, 'delivery_name': ''}]
            if zero_op and slot == 'A':
                sels.append({'process_id': zero_op['process_id'], 'cars': [1], 'start_hour': 5, 'end_hour': 6, 'delivery_name': ''})
            trains_req.append({
                'slot': slot, 'train_id': tid, 'batch_id': act['batch_id'],
                'source_id': loaded['source_id'], 'maintenance_day': 1, 'selections': sels,
            })

        # Save new parameter template
        _, presets = c.get('/api/delivery/presets')
        ov = deepcopy(presets['defaults']['synthetic_overlay'])
        ov.pop('vehicle', None)
        depot_map = next((m for m in maps['maps'] if '示范车间' in str(m.get('name', '')) or '通道' in str(m.get('name', ''))), maps['maps'][0])
        ov.update(
            pickup_id='STORE', delivery_id='STATION',
            pickup_name='物料库-发料接入点', delivery_name='车体检修区-全列接驳点',
            end_s=37800, due_s=34200, load_s=180, unload_s=180,
            vehicles=[{'id': v['spec_id'] + '_1', 'type_id': v['type_id'], 'capacity_kg': v['capacity_kg'],
                       'speed_mps': v['speed_mps'], 'depot_name': v['depot_name']}
                      for v in presets['defaults']['depot_field_preset']['fleet_specs'] if v.get('enabled')],
            map_binding={'map_path': depot_map['path'], 'pickup_name': '物料库-发料接入点',
                         'delivery_name': '车体检修区-全列接驳点', 'routing_mode': 'strict_ground_aisle', 'speed_mps': 1.5},
        )
        prm_code, prm = c.post('parameters/save', {'name': '审计正向模板', 'overlay_params': ov,
                                                    'solver': {'engine': 'ortools_cpsat', 'time_limit_s': 5}})
        rec.check('A_positive', 'save_parameter_template', prm_code == 200 and 'id' in prm, f'code={prm_code} {prm}')

        state = {'plan_date': '2027-04-01', 'trains': trains_req, 'parameter_version_id': prm['id']}
        req_id = uuid4().hex
        cc1, conf1 = c.post('delivery/daily/confirm', {'state': state, 'request_id': req_id})
        cc2, conf2 = c.post('delivery/daily/confirm', {'state': state, 'request_id': req_id})
        rec.check('A_positive', 'confirm_plan_and_idempotent_replay',
                  cc1 == 200 and cc2 == 200 and conf1 == conf2, f'cc1={cc1} cc2={cc2}')

        state['confirmed_plan_id'] = conf1['plan_id']
        bc, built = c.post('delivery/daily/build', state)
        rec.check('A_positive', 'build_delivery_snapshot', bc == 200 and built.get('ready'), f'bc={bc} {str(built)[:300]}')

        lc, loaded_case = c.post('plant/load_case', {'case_id': 'delivery:' + built['snapshot_id']})
        opts = {'problem_id': loaded_case['problem_id'], 'input_hash': loaded_case['input_hash'], 'time_limit_s': 5}
        pfc, pf = c.post('plant/preflight', opts)
        rec.check('A_positive', 'plant_preflight_ready', pfc == 200 and pf.get('ready'), f'pfc={pfc} {pf}')

        sc1, sol_cp = c.post('plant/solve', dict(opts, engine='ortools_cpsat'))
        sc2, sol_gr_cons = c.post('plant/solve', dict(opts, engine='greedy_baseline'))
        rec.check('A_positive', 'plant_solve_cpsat_ok',
                  sc1 == 200 and sol_cp.get('status') == 'FEASIBLE' and sol_cp['independent_validation']['valid'],
                  f'cp={sc1}:{sol_cp.get("status")}')
        # Real UX/contract finding: parameters/save allows greedy_baseline on daily-plan templates,
        # yet preflight blocks greedy_baseline on consolidation snapshots.
        rec.check('A_positive', 'greedy_baseline_supported_on_daily_consolidation_snapshot',
                  sc2 == 200 and sol_gr_cons.get('independent_validation', {}).get('valid') is True,
                  f'greedy_baseline on consolidation snapshot blocked: {sc2} {sol_gr_cons.get("issue", {}).get("message", "")}',
                  severity='P2')
        # Also run greedy_baseline on builtin:L1-T01 (non-consolidation) so 2 runs persist across restart
        _, l1 = c.post('plant/load_case', {'case_id': 'builtin:L1-T01'})
        sc_l1, sol_gr = c.post('plant/solve', {'problem_id': l1['problem_id'], 'input_hash': l1['input_hash'],
                                              'time_limit_s': 2, 'engine': 'greedy_baseline'})
        rec.check('A_positive', 'greedy_baseline_l1_t01_ok',
                  sc_l1 == 200 and sol_gr.get('independent_validation', {}).get('valid') is True,
                  f'sc_l1={sc_l1}')

        rc, rep = c.post('plant/save_replay', {'name': '正向审计回放', 'run_id': sol_cp['run_id']})
        rec.check('A_positive', 'save_replay', rc == 200 and rep.get('case_id') == 'saved:正向审计回放.bundle.json', f'rc={rc}')

    # Restart server and verify replay, runs, portal overview, and partial completion/release
    with IsolatedServer(work) as srv2:
        c2 = HttpClient(srv2.origin)
        rlc, runs = c2.post('runs/list', {})
        rec.check('A_positive', 'restart_runs_list_persisted',
                  rlc == 200 and len(runs['items']) == 3, f'runs={len(runs.get("items", []))}')
        rgc, run_detail = c2.post('runs/get', {'id': runs['items'][0]['id']})
        rec.check('A_positive', 'restart_runs_get_matches_hash',
                  rgc == 200 and run_detail['result']['input_hash'] == run_detail['request']['problem']['input_hash'],
                  f'rgc={rgc}')

        s_rc, s_rep = c2.post('plant/load_case', {'case_id': 'saved:正向审计回放.bundle.json'})
        r_rc, r_run = c2.post('plant/load_case', {'case_id': 'run:' + sol_cp['run_id']})
        rec.check('A_positive', 'restart_reload_saved_and_run_case',
                  s_rc == 200 and r_rc == 200 and s_rep['saved_result']['run_id'] == sol_cp['run_id']
                  and r_run['saved_result']['run_id'] == sol_cp['run_id'],
                  f's_rc={s_rc} r_rc={r_rc}')

        ovc, ov = c2.post('portal/overview', {'date': '2027-04-01'})
        rec.check('A_positive', 'portal_overview_counts_consistent',
                  ovc == 200 and ov['domains']['logistics']['snapshots'] == 1
                  and ov['domains']['logistics']['solved_results'] == 3
                  and ov['domains']['logistics']['saved_replays'] == 1,
                  f'logistics={ov.get("domains", {}).get("logistics")}')

        # Partial completion + partial delivery (1 delivered, 1 failed -> released, 1 in_transit -> held)
        dc, det = c2.post('completion/detail', {'plan_id': conf1['plan_id']})
        prod = []
        for o in det['operations']:
            for car in o['cars']:
                st_val = 'completed' if (o['train_id'] == '06' and car == 1) else 'in_progress'
                prod.append({'assignment_id': o['assignment_id'], 'car': car, 'status': st_val})
        dels = []
        held_req_id = None
        released_req_id = None
        for idx, a in enumerate(det['deliveries']):
            if idx == 0:
                dels.append({'allocation_id': a['allocation_id'], 'delivered_qty': '0', 'received_qty': '0', 'status': 'failed'})
                released_req_id = a['requirement_id']
            elif idx == 1:
                dels.append({'allocation_id': a['allocation_id'], 'delivered_qty': '0', 'received_qty': '0', 'status': 'in_transit'})
                held_req_id = a['requirement_id']
            else:
                dels.append({'allocation_id': a['allocation_id'], 'delivered_qty': a['planned_qty'],
                             'received_qty': a['planned_qty'], 'status': 'delivered'})
        cfc, _ = c2.post('completion/confirm', {
            'plan_id': conf1['plan_id'], 'request_id': uuid4().hex, 'base_version': det['review']['version'],
            'reason': '部分完工部分欠料审计', 'actual_date': '2027-04-01', 'production': prod, 'deliveries': dels,
        })
        rec.check('A_positive', 'partial_completion_confirm', cfc == 200, f'cfc={cfc}')

        _, mats = c2.post('backlog/materials', {})
        mat_map = {m['requirement_id']: m for m in mats['materials']}
        rel_m = mat_map[released_req_id]
        held_m = mat_map[held_req_id]
        rec.check('A_positive', 'failed_delivery_releases_and_intransit_holds',
                  rel_m['available_qty'] == rel_m['required_qty'] and held_m['available_qty'] == '0',
                  f'rel_avail={rel_m["available_qty"]}/{rel_m["required_qty"]} held_avail={held_m["available_qty"]}')

        _, bl = c2.post('backlog/list', {})
        by_tid = {t['task_id']: t for t in bl['tasks']}
        t06_op = next(o for o in det['operations'] if o['train_id'] == '06' and o['name'] == '客室空调机组安装')
        t07_op = next(o for o in det['operations'] if o['train_id'] == '07' and o['name'] == '客室空调机组安装')
        rec.check('A_positive', 'backlog_keeps_uncompleted_cars',
                  1 not in by_tid[t06_op['task_id']]['remaining_cars'] and 2 in by_tid[t06_op['task_id']]['remaining_cars']
                  and by_tid[t07_op['task_id']]['remaining_cars'] == [1, 2],
                  f'06_rem={by_tid[t06_op["task_id"]]["remaining_cars"]} 07_rem={by_tid[t07_op["task_id"]]["remaining_cars"]}')


def audit_category_b(rec: Recorder, fx: dict[str, Path]):
    # B1: Upload negative, unactivated source, cross-train, stale preview, field parameter bypass, review validation
    work = clone_sandbox(SANDBOX_CLEAN, 'cat_b_negative')
    with IsolatedServer(work) as srv:
        c = HttpClient(srv.origin)

        # Upload invalid files
        c_txt, _ = upload_wb(c, 'plan', fx['bad_txt'])
        c_cor, _ = upload_wb(c, 'plan', fx['corrupt_xlsx'])
        c_emp, _ = upload_wb(c, 'plan', fx['empty_xlsx'])
        rec.check('B_negative', 'reject_invalid_workbook_uploads',
                  c_txt == 400 and c_cor == 400 and c_emp == 400,
                  f'txt={c_txt} corrupt={c_cor} empty={c_emp}')

        # Unactivated train load -> 409 SOURCE_NOT_ACTIVE
        _, lib = c.post('library/list', {})
        p06 = next(f for f in lib['files'] if '06' in f['name'] and f['kind'] == 'plan')
        p07 = next(f for f in lib['files'] if '07' in f['name'] and f['kind'] == 'plan')
        bom = next(f for f in lib['files'] if f['kind'] == 'bom')
        lc_unact, res_unact = c.post('delivery/daily/load', {
            'slot': 'A', 'source_mode': 'custom', 'train_id': '06',
            'plan_path': 'dbfile:' + p06['id'], 'bom_path': 'dbfile:' + bom['id'],
            'plan_sheet': p06['sheets'][0], 'bom_sheet': 'BOM清单 (A批次普通)',
        })
        rec.check('B_negative', 'block_unactivated_load_409',
                  lc_unact == 409 and res_unact.get('issue', {}).get('code') == 'SOURCE_NOT_ACTIVE',
                  f'code={lc_unact} body={res_unact}')

        # Cross-train mismatch without confirmation must not pollute vehicle_progress
        req_cross = {'plan_version_id': p06['id'], 'bom_version_id': bom['id'],
                     'train_id': '07', 'plan_sheet': p06['sheets'][0], 'bom_sheet': 'BOM清单（A批次轮缘）', 'new_batch': True}
        _, prev_cross = c.post('library/preview', req_cross)
        ac_cross, res_cross = c.post('library/activate', dict(req_cross, preview_hash=prev_cross['preview_hash']))
        _, vp_after = c.post('completion/vehicle-progress', {})
        rec.check('B_negative', 'reject_cross_train_without_confirm_and_no_pollution',
                  ac_cross == 400 and vp_after['rows'] == [],
                  f'ac_cross={ac_cross} body={res_cross} vp_rows={len(vp_after["rows"])}')

        # Stale preview_hash -> 409 STALE_PREVIEW
        req_ok = {'plan_version_id': p06['id'], 'bom_version_id': bom['id'],
                  'train_id': '06', 'plan_sheet': p06['sheets'][0], 'bom_sheet': 'BOM清单 (A批次普通)', 'new_batch': True}
        _, prev_ok = c.post('library/preview', req_ok)
        ac_stale, res_stale = c.post('library/activate', dict(req_ok, preview_hash='0' * 64))
        rec.check('B_negative', 'reject_stale_preview_409',
                  ac_stale == 409 and res_stale.get('issue', {}).get('code') == 'STALE_PREVIEW',
                  f'code={ac_stale} body={res_stale}')

        # Parameter validation negative cases
        _, maps = c.post('maps/list', {})
        _, presets = c.get('/api/delivery/presets')
        base_ov = deepcopy(presets['defaults']['synthetic_overlay'])
        base_ov.pop('vehicle', None)
        p_bad_map, _ = c.post('parameters/save', {'name': '坏地图', 'overlay_params': dict(base_ov, map_binding={'map_path': 'dbmap:deadbeef'}),
                                                  'solver': {'engine': 'ortools_cpsat', 'time_limit_s': 5}})
        p_bad_eng, _ = c.post('parameters/save', {'name': '坏引擎', 'overlay_params': base_ov, 'solver': {'engine': 'magic', 'time_limit_s': 5}})
        p_bad_lim, _ = c.post('parameters/save', {'name': '超时限', 'overlay_params': base_ov, 'solver': {'engine': 'ortools_cpsat', 'time_limit_s': 999}})
        p_bad_wrk, _ = c.post('parameters/save', {'name': '零线程', 'overlay_params': base_ov, 'solver': {'engine': 'ortools_cpsat', 'num_workers': 0}})
        rec.check('B_negative', 'reject_invalid_parameter_templates',
                  all(code == 400 for code in (p_bad_map, p_bad_eng, p_bad_lim, p_bad_wrk)),
                  f'codes={(p_bad_map, p_bad_eng, p_bad_lim, p_bad_wrk)}')

        # Activate both trains properly to test build / field-param / review gates
        trains_req = []
        for slot, tid, pf, bs in (('A', '06', p06, 'BOM清单 (A批次普通)'), ('B', '07', p07, 'BOM清单（A批次轮缘）')):
            rq = {'plan_version_id': pf['id'], 'bom_version_id': bom['id'],
                  'plan_path': 'dbfile:' + pf['id'], 'bom_path': 'dbfile:' + bom['id'], 'source_mode': 'custom',
                  'train_id': tid, 'plan_sheet': pf['sheets'][0], 'bom_sheet': bs, 'new_batch': True, 'slot': slot}
            _, pv = c.post('library/preview', rq)
            _, ac = c.post('library/activate', dict(rq, preview_hash=pv['preview_hash']))
            lc_ok, ld = c.post('delivery/daily/load', dict(rq, batch_id=ac['batch_id'], new_batch=False))
            if lc_ok != 200:
                raise RuntimeError(f'B1 daily/load failed for {tid}: {lc_ok} {ld}')
            op = next(i for i in ld['catalog'] if i['name'] == '客室空调机组安装')
            if op.get('needs_review'):
                c.post('backlog/set-scope', {'task_id': op['task_id'], 'cars': [1], 'reason': 'B1负例基线范围确认'})
            trains_req.append({'slot': slot, 'train_id': tid, 'batch_id': ac['batch_id'],
                               'source_id': ld['source_id'], 'maintenance_day': 1,
                               'selections': [{'process_id': op['process_id'], 'cars': [1], 'start_hour': 2, 'end_hour': 4, 'delivery_name': ''}]})

        # Save field parameter template
        depot_map_b = next((m for m in maps['maps'] if '示范车间' in str(m.get('name', '')) or '通道' in str(m.get('name', ''))), maps['maps'][0])
        field_ov = dict(base_ov, scenario_kind='field', map_binding={'map_path': depot_map_b['path'], 'routing_mode': 'planned_roads', 'speed_mps': 1.5})
        pf_code, field_prm = c.post('parameters/save', {'name': '现场参数仅保存', 'overlay_params': field_ov,
                                                        'solver': {'engine': 'ortools_cpsat', 'time_limit_s': 5}})
        rec.check('B_negative', 'field_parameter_can_save', pf_code == 200, f'pf_code={pf_code}')

        # Confirm plan
        state_base = {'plan_date': '2027-04-02', 'trains': trains_req}
        cc_b, conf = c.post('delivery/daily/confirm', {'state': state_base, 'request_id': uuid4().hex})
        if cc_b != 200 or 'plan_id' not in conf:
            raise RuntimeError(f'B1 confirm failed: {cc_b} {conf}')

        # Build without confirmed_plan_id -> 409 PLAN_CONFIRM_REQUIRED
        unconf_state = deepcopy(state_base)
        bc_unconf, res_unconf = c.post('delivery/daily/build', unconf_state)
        rec.check('B_negative', 'block_build_without_confirmed_plan_id',
                  bc_unconf == 409 and res_unconf.get('issue', {}).get('code') == 'PLAN_CONFIRM_REQUIRED',
                  f'bc_unconf={bc_unconf} body={res_unconf}')

        # Build after changing selections -> 409 PLAN_CHANGED
        mod_state = deepcopy(state_base)
        mod_state['confirmed_plan_id'] = conf['plan_id']
        mod_state['trains'][0]['selections'][0]['end_hour'] = 5
        bc_chg, res_chg = c.post('delivery/daily/build', mod_state)
        rec.check('B_negative', 'block_build_after_unconfirmed_edit',
                  bc_chg == 409 and res_chg.get('issue', {}).get('code') == 'PLAN_CHANGED',
                  f'bc_chg={bc_chg} body={res_chg}')

        # Test field scenario solve block: (1) via parameter_version_id, (2) via direct overlay_params!
        s_via_id = dict(state_base, confirmed_plan_id=conf['plan_id'], parameter_version_id=field_prm['id'])
        bc_fid, res_fid = c.post('delivery/daily/build', s_via_id)
        rec.check('B_negative', 'block_field_parameter_via_id', bc_fid == 400, f'bc_fid={bc_fid} {res_fid}')

        s_via_ov = dict(state_base, confirmed_plan_id=conf['plan_id'], overlay_params=field_ov)
        bc_fov, res_fov = c.post('delivery/daily/build', s_via_ov)
        rec.check('B_negative', 'block_field_overlay_params_direct_post',
                  bc_fov == 400,
                  f'CRITICAL BUG: daily/build allowed scenario_kind=field via direct overlay_params! code={bc_fov} ready={res_fov.get("ready")} scenario={res_fov.get("scenario_kind")}',
                  severity='P1')

        # Review negative cases: qty hierarchy, request_id conflict, stale base_version, withdraw after review
        _, det = c.post('completion/detail', {'plan_id': conf['plan_id']})
        prod_ok = [{'assignment_id': o['assignment_id'], 'car': car, 'status': 'completed'}
                   for o in det['operations'] for car in o['cars']]
        dels_bad_recv = [{'allocation_id': a['allocation_id'], 'delivered_qty': '1', 'received_qty': '2', 'status': 'in_transit'}
                         for a in det['deliveries']]
        rc_recv, _ = c.post('completion/confirm', {
            'plan_id': conf['plan_id'], 'request_id': uuid4().hex, 'base_version': det['review']['version'],
            'reason': '越界签收', 'actual_date': '2027-04-02', 'production': prod_ok, 'deliveries': dels_bad_recv,
        })
        dels_bad_over = [{'allocation_id': a['allocation_id'], 'delivered_qty': '999999', 'received_qty': '0', 'status': 'delivered'}
                         for a in det['deliveries']]
        rc_over, _ = c.post('completion/confirm', {
            'plan_id': conf['plan_id'], 'request_id': uuid4().hex, 'base_version': det['review']['version'],
            'reason': '超额送达', 'actual_date': '2027-04-02', 'production': prod_ok, 'deliveries': dels_bad_over,
        })
        rec.check('B_negative', 'reject_invalid_delivery_review_quantities',
                  rc_recv == 400 and rc_over == 400, f'recv={rc_recv} over={rc_over}')

        dels_ok = [{'allocation_id': a['allocation_id'], 'delivered_qty': a['planned_qty'],
                    'received_qty': a['planned_qty'], 'status': 'delivered'} for a in det['deliveries']]
        rev_req_id = uuid4().hex
        rc_ok, _ = c.post('completion/confirm', {
            'plan_id': conf['plan_id'], 'request_id': rev_req_id, 'base_version': det['review']['version'],
            'reason': '正常确认', 'actual_date': '2027-04-02', 'production': prod_ok, 'deliveries': dels_ok,
        })
        # Same request_id, different payload -> 409 REQUEST_CONFLICT
        rc_idemp, res_idemp = c.post('completion/confirm', {
            'plan_id': conf['plan_id'], 'request_id': rev_req_id, 'base_version': det['review']['version'] + 1,
            'reason': '篡改重放', 'actual_date': '2027-04-02', 'production': prod_ok, 'deliveries': dels_ok,
        })
        # Stale base_version -> 409 REVISION_CONFLICT
        rc_stale, _ = c.post('completion/confirm', {
            'plan_id': conf['plan_id'], 'request_id': uuid4().hex, 'base_version': 0,
            'reason': '旧版本', 'actual_date': '2027-04-02', 'production': prod_ok, 'deliveries': dels_ok,
        })
        # Withdraw reviewed plan -> 400
        wc_rev, _ = c.post('completion/withdraw', {'plan_id': conf['plan_id'], 'revision': 1, 'reason': '尝试撤回已回顾'})
        rec.check('B_negative', 'review_idempotency_conflict_and_withdraw_gate',
                  rc_ok == 200 and rc_idemp == 409 and rc_stale == 409 and wc_rev == 400,
                  f'ok={rc_ok} idemp={rc_idemp}({res_idemp.get("issue",{}).get("code")}) stale={rc_stale} withdraw={wc_rev}')

    # B2: BOM anomalies (0, negative, text, missing unit) & revised plan removal tests
    work_b2 = clone_sandbox(SANDBOX_CLEAN, 'cat_b_anom_revision')
    with IsolatedServer(work_b2) as srv:
        c = HttpClient(srv.origin)
        _, up_p = upload_wb(c, 'plan', fx['anom_plan'])
        _, up_b = upload_wb(c, 'bom', fx['anom_bom'])
        _, up_p_demo = upload_wb(c, 'plan', fx['demo_plan'])
        _, up_b_demo = upload_wb(c, 'bom', fx['demo_bom'])

        # Activate anomalies for 06 and normal demo for 07
        rq6 = {'plan_version_id': up_p['id'], 'bom_version_id': up_b['id'],
               'plan_path': 'dbfile:' + up_p['id'], 'bom_path': 'dbfile:' + up_b['id'], 'source_mode': 'custom',
               'train_id': '06', 'plan_sheet': up_p['sheets'][0], 'bom_sheet': up_b['sheets'][0],
               'new_batch': True, 'cross_train_confirmed': True}
        _, pv6 = c.post('library/preview', rq6)
        _, ac6 = c.post('library/activate', dict(rq6, preview_hash=pv6['preview_hash']))
        lc6, ld6 = c.post('delivery/daily/load', dict(rq6, slot='A', batch_id=ac6['batch_id'], new_batch=False))
        if lc6 != 200:
            raise RuntimeError(f'B2 daily/load failed for 06: {lc6} {ld6}')

        rq7 = {'plan_version_id': up_p_demo['id'], 'bom_version_id': up_b_demo['id'],
               'plan_path': 'dbfile:' + up_p_demo['id'], 'bom_path': 'dbfile:' + up_b_demo['id'], 'source_mode': 'custom',
               'train_id': '07', 'plan_sheet': up_p_demo['sheets'][0], 'bom_sheet': up_b_demo['sheets'][0],
               'new_batch': True, 'cross_train_confirmed': True}
        _, pv7 = c.post('library/preview', rq7)
        _, ac7 = c.post('library/activate', dict(rq7, preview_hash=pv7['preview_hash']))
        lc7, ld7 = c.post('delivery/daily/load', dict(rq7, slot='B', batch_id=ac7['batch_id'], new_batch=False))
        if lc7 != 200:
            raise RuntimeError(f'B2 daily/load failed for 07: {lc7} {ld7}')

        # First confirm a clean assignment on train 07 (row 5, car 6) independent of train 06 BOM anomalies
        op6_ok = next(i for i in ld6['catalog'] if i['source'] == 'plan' and i['name'] == '蓄电池检修')
        op7 = next(i for i in ld7['catalog'] if i['source'] == 'plan' and i['name'] == '蓄电池检修')
        st_clean07 = {
            'plan_date': '2027-04-03',
            'trains': [
                {'slot': 'A', 'train_id': '06', 'batch_id': ac6['batch_id'], 'source_id': ld6['source_id'], 'maintenance_day': 11,
                 'selections': [{'process_id': op6_ok['process_id'], 'cars': [6], 'start_hour': 1, 'end_hour': 2, 'delivery_name': ''}]},
                {'slot': 'B', 'train_id': '07', 'batch_id': ac7['batch_id'], 'source_id': ld7['source_id'], 'maintenance_day': 11,
                 'selections': [{'process_id': op7['process_id'], 'cars': [6], 'start_hour': 1, 'end_hour': 2, 'delivery_name': ''}]},
            ],
        }
        cc_clean, _ = c.post('delivery/daily/confirm', {'state': st_clean07, 'request_id': uuid4().hex})
        if cc_clean != 200:
            raise RuntimeError(f'B2 clean07 confirm failed: {cc_clean}')

        # Check 1: BOM 0 / text qty / missing unit -> production confirm succeeds (200), delivery build blocks cleanly
        nonneg_names = {'零数量测试物料', '文本数量测试物料', '缺单位测试物料'}
        sels6_nonneg = [{'process_id': i['process_id'], 'cars': [1], 'start_hour': 3, 'end_hour': 4, 'delivery_name': ''}
                        for i in ld6['catalog'] if i['source'] == 'plan' and i['name'] in nonneg_names]
        st_nonneg = {
            'plan_date': '2027-04-04',
            'trains': [
                {'slot': 'A', 'train_id': '06', 'batch_id': ac6['batch_id'], 'source_id': ld6['source_id'], 'maintenance_day': 11, 'selections': sels6_nonneg},
                {'slot': 'B', 'train_id': '07', 'batch_id': ac7['batch_id'], 'source_id': ld7['source_id'], 'maintenance_day': 11,
                 'selections': [{'process_id': op7['process_id'], 'cars': [1], 'start_hour': 3, 'end_hour': 4, 'delivery_name': ''}]},
            ],
        }
        cc_a, conf_a = c.post('delivery/daily/confirm', {'state': st_nonneg, 'request_id': uuid4().hex})
        st_nonneg['confirmed_plan_id'] = conf_a.get('plan_id')
        bc_a, build_a = c.post('delivery/daily/build', st_nonneg)
        gap_msgs = [g.get('message', '') for g in build_a.get('blocking_gaps', [])]
        rec.check('B_negative', 'bom_missing_unit_and_text_qty_confirm_ok_build_blocks',
                  cc_a == 200 and bc_a == 200 and build_a.get('ready') is False and build_a.get('blocked') is True
                  and any('缺单位测试物料' in m for m in gap_msgs),
                  f'cc_a={cc_a} bc_a={bc_a} gaps={gap_msgs}')

        # Check 2: Negative BOM quantity (-5) -> real finding if production confirm crashes/rejects with 400 DATA_INVALID
        neg_op = next(i for i in ld6['catalog'] if i['source'] == 'plan' and i['name'] == '负数量测试物料')
        op7_guard = next(i for i in ld7['catalog'] if i['source'] == 'plan' and i['name'] == '贯通道检修')
        st_neg = {
            'plan_date': '2027-04-05',
            'trains': [
                {'slot': 'A', 'train_id': '06', 'batch_id': ac6['batch_id'], 'source_id': ld6['source_id'], 'maintenance_day': 11,
                 'selections': [{'process_id': neg_op['process_id'], 'cars': [1], 'start_hour': 5, 'end_hour': 6, 'delivery_name': ''}]},
                {'slot': 'B', 'train_id': '07', 'batch_id': ac7['batch_id'], 'source_id': ld7['source_id'], 'maintenance_day': 11,
                 'selections': [{'process_id': op7_guard['process_id'], 'cars': [2], 'start_hour': 5, 'end_hour': 6, 'delivery_name': ''}]},
            ],
        }
        cc_neg, conf_neg = c.post('delivery/daily/confirm', {'state': st_neg, 'request_id': uuid4().hex})
        rec.check('B_negative', 'bom_negative_qty_allows_production_confirm_and_blocks_only_delivery',
                  cc_neg == 200,
                  f'Negative BOM qty caused delivery/daily/confirm to fail ({cc_neg} {conf_neg}) instead of treating qty as unknown/blocked for delivery only',
                  severity='P1')

        # Revised workbook tests:
        # 1) On train 07 (row 5 has active assignment): removing row 5 -> must reject
        _, up_p7_rem5 = upload_wb(c, 'plan', fx['plan_remove_used'])
        rq7_rem5 = {'plan_version_id': up_p7_rem5['id'], 'bom_version_id': up_b_demo['id'], 'train_id': '07',
                    'plan_sheet': up_p7_rem5['sheets'][0], 'bom_sheet': up_b_demo['sheets'][0],
                    'batch_id': ac7['batch_id'], 'new_batch': False, 'cross_train_confirmed': True}
        _, pv_rem5 = c.post('library/preview', rq7_rem5)
        ac_rem5, res_rem5 = c.post('library/activate', dict(rq7_rem5, preview_hash=pv_rem5['preview_hash']))
        rec.check('B_negative', 'reject_revision_removing_assigned_task',
                  ac_rem5 == 400 and '已有安排' in str(res_rem5), f'ac_rem5={ac_rem5} {res_rem5}')

        # 2) On train 07 (has active assignment on unchanged row 5): removing ONLY unassigned row 7 still gets blocked?
        _, up_p7_rem7 = upload_wb(c, 'plan', fx['plan_remove_unused'])
        rq7_rem7 = {'plan_version_id': up_p7_rem7['id'], 'bom_version_id': up_b_demo['id'], 'train_id': '07',
                    'plan_sheet': up_p7_rem7['sheets'][0], 'bom_sheet': up_b_demo['sheets'][0],
                    'batch_id': ac7['batch_id'], 'new_batch': False, 'cross_train_confirmed': True}
        _, pv_rem7 = c.post('library/preview', rq7_rem7)
        ac_rem7_with_assign, res_rem7_with_assign = c.post('library/activate', dict(rq7_rem7, preview_hash=pv_rem7['preview_hash']))
        rec.check('B_negative', 'same_batch_revision_with_unchanged_assigned_row_allowed',
                  ac_rem7_with_assign == 200,
                  f'Removing ONLY unassigned row 7 while row 5 is unchanged & assigned got blocked: {ac_rem7_with_assign} {res_rem7_with_assign}',
                  severity='P1')

        # 3) On fresh train 08 (no active assignments): removing row 7 retires plan:7 cleanly
        rq8 = {'plan_version_id': up_p_demo['id'], 'bom_version_id': up_b_demo['id'], 'train_id': '08',
               'plan_sheet': up_p_demo['sheets'][0], 'bom_sheet': up_b_demo['sheets'][0],
               'new_batch': True, 'cross_train_confirmed': True}
        _, pv8 = c.post('library/preview', rq8)
        _, ac8 = c.post('library/activate', dict(rq8, preview_hash=pv8['preview_hash']))
        rq8_rem7 = {'plan_version_id': up_p7_rem7['id'], 'bom_version_id': up_b_demo['id'], 'train_id': '08',
                    'plan_sheet': up_p7_rem7['sheets'][0], 'bom_sheet': up_b_demo['sheets'][0],
                    'batch_id': ac8['batch_id'], 'new_batch': False, 'cross_train_confirmed': True}
        _, pv8_rem7 = c.post('library/preview', rq8_rem7)
        ac_rem8, _ = c.post('library/activate', dict(rq8_rem7, preview_hash=pv8_rem7['preview_hash']))
        _, bl8 = c.post('backlog/list', {'train_id': '08', 'batch_id': ac8['batch_id']})
        plan_names8 = {t['name'] for t in bl8['tasks'] if t['process_id'].startswith('plan:')}
        with sqlite3.connect(work_b2 / 'logistics.sqlite3') as con:
            retired_cnt = con.execute("SELECT count(*) FROM metadata WHERE key LIKE 'retired:%'").fetchone()[0]
        rec.check('B_negative', 'revision_retires_unassigned_task_on_unscheduled_batch',
                  ac_rem8 == 200 and '客室空调机组' not in plan_names8 and retired_cnt >= 1,
                  f'ac_rem8={ac_rem8} plan_names8={sorted(plan_names8)} retired={retired_cnt}')

    # B3: Multi-batch on seeded DB (06 is 508/508) + train_id '6' vs '06'
    work_b3 = clone_sandbox(SANDBOX_SEEDED, 'cat_b_multibatch_seeded')
    with IsolatedServer(work_b3) as srv:
        c = HttpClient(srv.origin)
        _, lib = c.post('library/list', {})
        p06 = next(f for f in lib['files'] if '06' in f['name'] and f['kind'] == 'plan')
        bom = next(f for f in lib['files'] if f['kind'] == 'bom')
        old_b06 = next((b for b in lib['bindings'] if b['train_id'] == '06'), None)
        if old_b06 is None:
            _, arch = c.post('archive/list', {'train_id': '06'})
            seeded_arch = next(b for b in arch.get('archived_batches', []) if b['train_id'] == '06')
            c.post('archive/unarchive-batch', {'batch_id': seeded_arch['batch_id'], 'reason': 'B3隔离沙箱恢复在修'})
            _, lib = c.post('library/list', {})
            old_b06 = next(b for b in lib['bindings'] if b['train_id'] == '06')

        rq_new = {'plan_version_id': p06['id'], 'bom_version_id': bom['id'],
                  'plan_path': 'dbfile:' + p06['id'], 'bom_path': 'dbfile:' + bom['id'], 'source_mode': 'custom',
                  'train_id': '06', 'plan_sheet': p06['sheets'][0], 'bom_sheet': 'BOM清单 (A批次普通)', 'new_batch': True}
        _, pv_new = c.post('library/preview', rq_new)
        ac_new, act_new = c.post('library/activate', dict(rq_new, preview_hash=pv_new['preview_hash']))

        # Load old batch using its own binding (plan_sheet='01车 (2)') AND test wrong-sheet rejection
        lc_mismatch, _ = c.post('delivery/daily/load', dict(rq_new, slot='A', batch_id=old_b06['batch_id'], new_batch=False))
        lc_old, ld_old = c.post('delivery/daily/load', dict(old_b06, slot='A', source_mode='custom', new_batch=False))
        lc_new, ld_new = c.post('delivery/daily/load', dict(rq_new, slot='A', train_id='6', batch_id=act_new['batch_id'], new_batch=False))
        old_rem = sum(len(x.get('remaining_cars', [])) for x in ld_old.get('catalog', []))
        new_rem = sum(len(x.get('remaining_cars', [])) for x in ld_new.get('catalog', []))
        _, vp_def = c.post('completion/vehicle-progress', {'train_ids': ['06']})
        _, vp_old = c.post('completion/vehicle-progress', {'train_ids': ['06'], 'batch_ids': {'06': old_b06['batch_id']}})
        rec.check('B_negative', 'seeded_new_batch_and_train_id_6_vs_06',
                  ac_new == 200 and lc_mismatch == 400 and lc_old == 200 and lc_new == 200 and old_rem == 0 and new_rem > 0
                  and vp_def['rows'][0]['batch_id'] == act_new['batch_id'] and vp_old['rows'][0]['completed'] == 508,
                  f'ac_new={ac_new} mismatch={lc_mismatch} lc_old={lc_old} lc_new={lc_new} old_rem={old_rem} new_rem={new_rem}')


def audit_category_c(rec: Recorder):
    # C1: Tampered blob raises ARTIFACT_CHANGED / SOURCE_CHANGED
    work_tamper = clone_sandbox(SANDBOX_CLEAN, 'cat_c_tamper')
    with sqlite3.connect(work_tamper / 'logistics.sqlite3') as con:
        row = con.execute('SELECT hash FROM objects LIMIT 1').fetchone()
        con.execute("UPDATE objects SET body=X'deadbeef' WHERE hash=?", (row[0],))
    tamper_caught = False
    try:
        with sqlite3.connect(work_tamper / 'logistics.sqlite3') as con:
            validate_contents(con)
    except DataError as exc:
        tamper_caught = exc.issue['code'] == 'ARTIFACT_CHANGED'
    rec.check('C_db_consistency', 'tampered_object_detected', tamper_caught, f'caught={tamper_caught}')

    # C2: V2 Backup -> Mutate -> Restore -> 409 RESTART_REQUIRED -> Restart -> Restored OK
    work_bk = clone_sandbox(SANDBOX_CLEAN, 'cat_c_backup_restore')
    with IsolatedServer(work_bk) as srv:
        c = HttpClient(srv.origin)
        bc, bk = c.post('data/backup', {})
        _, presets = c.get('/api/delivery/presets')
        ov = deepcopy(presets['defaults']['synthetic_overlay'])
        ov.pop('vehicle', None)
        pc, _ = c.post('parameters/save', {'name': '恢复前临时模板', 'overlay_params': ov, 'solver': {'engine': 'greedy_baseline'}})
        rc, rres = c.post('data/restore', {'name': bk['name'], 'confirmed': True})
        # Write after restore must fail with 409 RESTART_REQUIRED
        wc, wres = c.post('parameters/save', {'name': '恢复后禁写', 'overlay_params': ov, 'solver': {'engine': 'greedy_baseline'}})
        sc, sres = c.post('data/status', {})
        rec.check('C_db_consistency', 'restore_locks_writes_with_409_until_restart',
                  bc == 200 and pc == 200 and rc == 200 and rres.get('restart_required') is True
                  and wc == 409 and wres.get('issue', {}).get('code') == 'RESTART_REQUIRED' and sc == 200,
                  f'bc={bc} rc={rc} wc={wc}({wres}) sc={sc}')
    with IsolatedServer(work_bk) as srv2:
        c2 = HttpClient(srv2.origin)
        _, params = c2.post('parameters/list', {})
        names = [p['name'] for p in params['items']]
        with sqlite3.connect(work_bk / 'logistics.sqlite3') as con:
            validate_contents(con)
        rec.check('C_db_consistency', 'post_restart_restore_removes_mutated_template',
                  '恢复前临时模板' not in names, f'param_names={names}')

    # C3: .service.lock & --data-dir guard
    work_lock = clone_sandbox(SANDBOX_CLEAN, 'cat_c_lock')
    clean_cli_env = {
        k: v for k, v in os.environ.items()
        if k not in ('LOGISTICS_DATA_DIR', 'LOGISTICS_TEST_DATA_ROOT')
    }
    bad_cli = subprocess.run(
        [str(PYTHON), '-X', 'utf8', str(ROOT / 'app.py'), '--data-dir', str(work_lock), '--no-browser'],
        cwd=str(ROOT), env=clean_cli_env, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=10,
    )
    with IsolatedServer(work_lock):
        dup_cli = subprocess.run(
            [str(PYTHON), '-X', 'utf8', str(ROOT / 'app.py'), '--port', '0', '--isolated-test', '--data-dir', str(work_lock), '--no-browser'],
            cwd=str(ROOT), capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=10,
        )
    dup_msg = dup_cli.stderr + dup_cli.stdout
    dup_handled = (
        (dup_cli.returncode == 0 and '检测到当前数据目录已有服务运行' in dup_msg)
        or (dup_cli.returncode != 0 and '已经有服务运行' in dup_msg)
    )
    rec.check('C_db_consistency', 'cli_isolated_guard_and_service_lock',
              bad_cli.returncode != 0 and dup_handled,
              f'bad_rc={bad_cli.returncode} dup_rc={dup_cli.returncode} msg={dup_msg.strip()[:160]}')

    # C4: run_store.recover marks orphaned running as interrupted
    work_rec = clone_sandbox(SANDBOX_CLEAN, 'cat_c_recover')
    st = LocalStore(ROOT, work_rec)
    st.put_document('run_inputs', 'crashed1', {'problem': {}})
    st.put_document('runs', 'crashed1', {'id': 'crashed1', 'kind': 'plant', 'status': 'running', 'created_at': '2026-12-13T00:00:00Z'})
    recover_runs(st)
    rec.check('C_db_consistency', 'run_store_recover_marks_interrupted',
              st.get_document('runs', 'crashed1')['status'] == 'interrupted',
              f'status={st.get_document("runs", "crashed1")["status"]}')

    # C5: Single-source audit on cloned seeded DB copy after run_store recovery & pruning
    work_seeded = clone_sandbox(SANDBOX_SEEDED, 'cat_c_seeded_recovered')
    recover_runs(LocalStore(ROOT, work_seeded))
    with sqlite3.connect(work_seeded / 'logistics.sqlite3') as con:
        orphans = con.execute('SELECT count(*) FROM objects WHERE hash NOT IN (SELECT hash FROM files UNION SELECT hash FROM documents)').fetchone()[0]
        retired = con.execute("SELECT count(*) FROM metadata WHERE key LIKE 'retired:%'").fetchone()[0]
        rec.check('C_db_consistency', 'seeded_db_zero_orphan_objects',
                  orphans == 0,
                  f'Found {orphans} unreferenced orphan row(s) in objects table (retired={retired})',
                  severity='P2')

    # Check app.py /api/save dual map_versions namespace vs maps/save
    work_map = clone_sandbox(SANDBOX_CLEAN, 'cat_c_map_source')
    with IsolatedServer(work_map) as srv:
        c = HttpClient(srv.origin)
        _, maps_before = c.post('maps/list', {})
        _, state0 = c.get('/api/state')
        c.post('maps/save', {})
        _, maps_after_lib = c.post('maps/list', {})
        _, presets_after = c.get('/api/delivery/presets')
        rec.check('C_db_consistency', 'maps_save_visible_in_library_and_presets',
                  len(maps_after_lib['maps']) >= len(maps_before['maps'])
                  and any('仓库试画样例' in m['name'] for m in maps_after_lib['maps'])
                  and any('仓库试画样例' in m['name'] for m in presets_after['map_projects']),
                  f'maps={len(maps_after_lib["maps"])} map_projects={[m["name"] for m in presets_after["map_projects"]]}')

    # C6: Non-WAL concurrency stress (solve_worker subprocess + concurrent HTTP reads)
    work_conc = clone_sandbox(SANDBOX_CLEAN, 'cat_c_concurrency')
    c101_scene = ROOT / 'examples/solomon/r3-20261104-183926-964590/A_原始绘图场景.json'
    with IsolatedServer(work_conc) as srv:
        c = HttpClient(srv.origin)
        solve_future_res = None
        def worker_hit(i: int):
            hc = HttpClient(srv.origin)
            s1, _ = hc.post('portal/overview', {'date': '2026-12-12'})
            s2, _ = hc.post('parameters/list', {})
            return (s1, s2)
        if c101_scene.is_file():
            _, st0 = c.get('/api/state')
            oc, opened = c.post('open', {'content': c101_scene.read_text(encoding='utf-8-sig'), 'document_id': st0['document_id']})
            if oc != 200 or 'document_id' not in opened:
                raise RuntimeError(f'C6 open failed: {oc} {opened}')
            cc, compiled = c.post('benchmark/compile_scene', {
                'version': '0.1.0',
                'document_id': opened['document_id'],
                'base_revision': opened['project']['layout']['revision'],
                'scene_hash': opened['scene_ref']['scene_hash'],
            })
            if cc != 200:
                raise RuntimeError(f'C6 benchmark/compile_scene failed: {cc} {compiled}')
            def run_bench():
                hc = HttpClient(srv.origin)
                return hc.post('benchmark/solve', {
                    'version': compiled['version'],
                    'problem_id': compiled['problem_id'],
                    'input_hash': compiled['input_hash'],
                    'options': {'engine': 'ortools_routing', 'time_limit_s': 2},
                }, timeout=30.0)
            with ThreadPoolExecutor(max_workers=6) as pool:
                fut = pool.submit(run_bench) if (oc == 200 and cc == 200) else None
                results = list(pool.map(worker_hit, range(12)))
                solve_future_res = fut.result() if fut else None
        else:
            with ThreadPoolExecutor(max_workers=6) as pool:
                results = list(pool.map(worker_hit, range(12)))
        rec.check('C_db_consistency', 'concurrent_solve_worker_and_http_no_lock_errors',
                  all(a == 200 and b == 200 for a, b in results) and (solve_future_res is None or solve_future_res[0] == 200),
                  f'http={set(results)} bench={solve_future_res[0] if solve_future_res else "skipped"}')


def audit_category_d(rec: Recorder):
    work = clone_sandbox(SANDBOX_SEEDED, 'cat_d_legacy_perf')
    with IsolatedServer(work) as srv:
        c = HttpClient(srv.origin)

        # Measure latency of key endpoints
        timings = {}
        for label, fn in (
            ('portal/overview', lambda: c.post('portal/overview', {'date': '2026-12-12'})),
            ('portal/recent', lambda: c.post('portal/recent', {})),
            ('delivery/presets', lambda: c.get('/api/delivery/presets')),
            ('delivery/snapshots', lambda: c.get('/api/delivery/snapshots')),
            ('completion/plans', lambda: c.post('completion/plans', {})),
            ('completion/vehicle-progress', lambda: c.post('completion/vehicle-progress', {})),
        ):
            t0 = time.perf_counter()
            code, body = fn()
            timings[label] = {'status': code, 'ms': round((time.perf_counter() - t0) * 1000, 1)}
            rec.check('D_legacy_perf', f'endpoint_{label}_ok', code == 200, f'code={code} ms={timings[label]["ms"]}')

        # Test /delivery-workbench API in real mode (using dbfile: detected sources) & preprocess & build-snapshot gate
        lc, ld = c.post('delivery/load', {'source_mode': 'real'})
        pc, pp = c.post('delivery/preprocess', {'bom_sheet': 'BOM清单 (A批次普通)'}) if lc == 200 else (0, {})
        fc, flt = c.post('delivery/filter-day', {'case_id': ld['cases'][0]['case_id'], 'days': [11]}) if lc == 200 else (0, {})
        bc, bld = c.post('delivery/build-snapshot', {'case_id': ld['cases'][0]['case_id'], 'days': [11]}) if lc == 200 else (0, {})
        rec.check('D_legacy_perf', 'delivery_workbench_real_mode_and_snapshot_gate',
                  lc == 200 and pc == 200 and fc == 200 and bc == 400 and bld.get('issue', {}).get('code') == 'UNIFIED_PRODUCTION_ENTRY',
                  f'load={lc} pre={pc} filter={fc} build={bc}({bld.get("issue",{}).get("code")})')

        # Test all 55 historical drafts via delivery/daily/restore vs delivery/load(draft_name)
        _, presets = c.get('/api/delivery/presets')
        drafts = presets['drafts']
        draft_stats = {'total': len(drafts), 'daily_ok': 0, 'daily_4xx': [], 'workbench_ok': 0, 'workbench_4xx': [], 'errors_500': []}
        for d in drafts:
            name = d['draft_name']
            if d.get('draft_kind') == 'daily_two_train_v1':
                code, res = c.post('delivery/daily/restore', {'draft_name': name})
                if code == 200:
                    draft_stats['daily_ok'] += 1
                elif code >= 500:
                    draft_stats['errors_500'].append({'name': name, 'code': code, 'res': res})
                else:
                    draft_stats['daily_4xx'].append({'name': name, 'code': code, 'msg': res.get('issue', {}).get('message', '')})
            else:
                code, res = c.post('delivery/load', {'draft_name': name})
                if code == 200:
                    draft_stats['workbench_ok'] += 1
                elif code >= 500:
                    draft_stats['errors_500'].append({'name': name, 'code': code, 'res': res})
                else:
                    draft_stats['workbench_4xx'].append({'name': name, 'code': code, 'msg': res.get('issue', {}).get('message', '')})

        rec.check('D_legacy_perf', 'historical_55_drafts_no_500_errors',
                  len(draft_stats['errors_500']) == 0,
                  f'stats={json.dumps(draft_stats, ensure_ascii=False)[:400]}')

        # Reload legacy replay
        _, cases = c.get('/api/plant/cases')
        saved_cases = [x['case_id'] for x in cases['cases'] if x['case_id'].startswith('saved:')]
        replay_ok = True
        replay_detail = ''
        for cid in saved_cases:
            rc, rbody = c.post('plant/load_case', {'case_id': cid})
            if rc != 200:
                replay_ok = False
                replay_detail = f'{cid} -> {rc} {rbody}'
                break
        rec.check('D_legacy_perf', 'legacy_replays_loadable', replay_ok and bool(saved_cases),
                  f'count={len(saved_cases)} {replay_detail}')

        rec.extra = {'timings_ms': timings, 'draft_stats': draft_stats}


def _ensure_sandboxes() -> None:
    from tools.foundation_copy import create_copy

    RUN_ROOT.mkdir(parents=True, exist_ok=True)
    live_db = (ROOT / 'data' / 'logistics.sqlite3').resolve(strict=True)
    if not (SANDBOX_SEEDED / 'logistics.sqlite3').is_file():
        if SANDBOX_SEEDED.exists():
            shutil.rmtree(SANDBOX_SEEDED)
        SANDBOX_SEEDED.mkdir(parents=True)
        # Byte-copy to sandbox without opening the live SQLite file
        shutil.copy2(live_db, SANDBOX_SEEDED / 'logistics.sqlite3')
        live_backups = ROOT / 'data' / 'backups'
        if live_backups.is_dir():
            (SANDBOX_SEEDED / 'backups').mkdir(exist_ok=True)
            latest_zips = sorted(live_backups.glob('*.zip'), key=lambda p: p.stat().st_mtime)[-2:]
            for zp in latest_zips:
                shutil.copy2(zp, SANDBOX_SEEDED / 'backups' / zp.name)
    if SANDBOX_CLEAN.exists():
        shutil.rmtree(SANDBOX_CLEAN)
    store = create_copy(SANDBOX_SEEDED / 'logistics.sqlite3', SANDBOX_CLEAN, env_mode='demo')
    store.close_all()


def main():
    _ensure_sandboxes()
    fx = build_fixtures()
    rec = Recorder()
    rec.extra = {}
    summary = None
    try:
        audit_category_a(rec)
        audit_category_b(rec, fx)
        audit_category_c(rec)
        audit_category_d(rec)

        summary = {
            'total_checks': len(rec.cases),
            'passed': sum(1 for c in rec.cases if c['passed']),
            'failed': sum(1 for c in rec.cases if not c['passed']),
            'findings': rec.findings,
            'cases': rec.cases,
            **rec.extra,
        }
        REPORT_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f"AUDIT_DONE total={summary['total_checks']} passed={summary['passed']} failed={summary['failed']}")
        for f in rec.findings:
            print(f"  [{f['severity']}] {f['category']}.{f['name']}: {f['detail']}")
        return 0 if summary['failed'] == 0 else 1
    finally:
        if summary is not None and summary['failed'] == 0:
            for temp_dir in (AUDIT_WORK, FIXTURES_DIR, SANDBOX_CLEAN, SANDBOX_SEEDED):
                shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == '__main__':
    raise SystemExit(main())
