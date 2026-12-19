"""Read-only HTTP workspace for plant_transport solver & replay (/api/plant/*).

Never modifies user layout files or saved project progress on disk.
Diagnostics are archived to `runtime/solver_runs/` via `solver_diagnostics`.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import re
import sys
from typing import Any

import solvers
from persistence.run_repo import plant_run_ids
from services.plant_map_overlay_service import (
    MODE_LABELS,
    ROUTING_MODES,
    MapOverlayError,
    compute_paths_for_specs,
    load_map_layout,
)
from plant_problem import (
    CORE_RULES,
    MODE,
    VERSION,
    PlantProblemError,
    compile_plant_problem,
    ensure,
    unsupported_rules,
)
from plant_validation import greedy_baseline


def _safe_replay_filename(raw_name: Any) -> tuple[str, str]:
    """Sanitize replay name into (<display_name>, <clean>.bundle.json); forbid traversal."""
    ensure(isinstance(raw_name, str), 'Replay name must be a string')
    name = raw_name.strip()
    if name.lower().endswith('.bundle.json'):
        name = name[:-12].strip()
    elif name.lower().endswith('.json'):
        name = name[:-5].strip()
    ensure(bool(name), '回放名称不能为空')
    ensure(len(name) <= 80, '回放名称过长（最多 80 字）')
    ensure(not name.startswith('.'), '回放名称不能以点号开头')
    ensure('..' not in name and '/' not in name and '\\' not in name, '回放名称不能包含路径或 ..')
    ensure(not re.search(r'[:*?"<>|\x00-\x1f]', name), '回放名称包含非法文件名字符')
    return name, f'{name}.bundle.json'


def _builtin_l1_presets() -> dict[str, dict[str, Any]]:
    """Lightweight built-in L1 synthetic presets for immediate interactive verification."""
    t01 = {
        'problem_id': 'L1-T01-cotravel',
        'mode': MODE,
        'scenario_kind': 'synthetic',
        'active_rules': list(CORE_RULES),
        'units': {'distance': 'm', 'time': 's', 'mass': 'kg'},
        'horizon': {'origin_s': 0.0, 'end_s': 200.0},
        'locations': [
            {'id': 'A', 'name': '取货点 A', 'open_windows': [[0.0, 200.0]], 'access_status': 'confirmed'},
            {'id': 'B', 'name': '送货点 B', 'open_windows': [[0.0, 200.0]], 'access_status': 'confirmed'},
        ],
        'vehicles': [
            {
                'id': 'V1', 'type_id': 'STD_VEH', 'init_loc_id': 'A', 'init_avail_s': 0.0,
                'shift_windows': [[0.0, 200.0]], 'capacity_kg': 1000.0, 'includes_tool_tare': False,
                'terminal_policy': 'open',
            }
        ],
        'carrier_tools': [
            {
                'id': 'H1', 'type_id': 'T_CARRIER', 'init_loc_id': 'A', 'init_avail_s': 0.0,
                'net_capacity_kg': 1000.0, 'tare_kg': 100.0, 'compatible_vehicle_ids': ['V1'],
                'terminal_policy': 'open',
            }
        ],
        'tasks': [
            {'id': 'J1', 'mandatory': True, 'orig_id': 'A', 'dest_id': 'B', 'cargo_mass_kg': 500.0, 'required_tool_type': 'T_CARRIER', 'load_s': 5.0, 'unload_s': 5.0, 'release_s': 0.0, 'due_s': 30.0, 'due_event': 'unload_end'},
            {'id': 'J2', 'mandatory': True, 'orig_id': 'A', 'dest_id': 'B', 'cargo_mass_kg': 500.0, 'required_tool_type': 'T_CARRIER', 'load_s': 5.0, 'unload_s': 5.0, 'release_s': 0.0, 'due_s': 80.0, 'due_event': 'unload_end'},
        ],
        'routing': [
            {'path_id': 'P_V1_AB_L', 'vehicle_id': 'V1', 'from_loc_id': 'A', 'to_loc_id': 'B', 'load_state': 'loaded', 'distance_m': 20.0, 'travel_s': 20.0, 'status': 'confirmed'},
            {'path_id': 'P_V1_BA_E', 'vehicle_id': 'V1', 'from_loc_id': 'B', 'to_loc_id': 'A', 'load_state': 'empty', 'distance_m': 20.0, 'travel_s': 20.0, 'status': 'confirmed'},
            {'path_id': 'P_V1_BA_T', 'vehicle_id': 'V1', 'from_loc_id': 'B', 'to_loc_id': 'A', 'load_state': 'empty_with_tool', 'distance_m': 20.0, 'travel_s': 20.0, 'status': 'confirmed'},
        ],
        'objectives': [{'metric': 'makespan_unload_end', 'sense': 'min'}],
    }

    t07b = {
        'problem_id': 'L1-T07B-relay',
        'mode': MODE,
        'scenario_kind': 'synthetic',
        'active_rules': list(CORE_RULES),
        'units': {'distance': 'm', 'time': 's', 'mass': 'kg'},
        'horizon': {'origin_s': 0.0, 'end_s': 200.0},
        'locations': [
            {'id': 'A', 'name': '原料区 A', 'open_windows': [[0.0, 200.0]], 'access_status': 'confirmed'},
            {'id': 'B', 'name': '产线 B', 'open_windows': [[0.0, 200.0]], 'access_status': 'confirmed'},
            {'id': 'C', 'name': '成品区 C', 'open_windows': [[0.0, 200.0]], 'access_status': 'confirmed'},
        ],
        'vehicles': [
            {'id': 'V1', 'type_id': 'FORK_2T', 'init_loc_id': 'A', 'init_avail_s': 0.0, 'shift_windows': [[0.0, 200.0]], 'capacity_kg': 1000.0},
            {'id': 'V2', 'type_id': 'AGV_2T', 'init_loc_id': 'B', 'init_avail_s': 0.0, 'shift_windows': [[0.0, 200.0]], 'capacity_kg': 1000.0},
        ],
        'carrier_tools': [
            {'id': 'H1', 'type_id': 'T_CARRIER', 'init_loc_id': 'A', 'init_avail_s': 0.0, 'net_capacity_kg': 1000.0, 'tare_kg': 100.0, 'compatible_vehicle_ids': ['V1', 'V2']},
        ],
        'tasks': [
            {'id': 'J1', 'mandatory': True, 'orig_id': 'A', 'dest_id': 'B', 'cargo_mass_kg': 500.0, 'required_tool_type': 'T_CARRIER', 'load_s': 5.0, 'unload_s': 5.0, 'release_s': 0.0, 'due_s': 30.0},
            {'id': 'J3', 'mandatory': True, 'orig_id': 'B', 'dest_id': 'C', 'cargo_mass_kg': 500.0, 'compatible_vehicle_ids': ['V1'], 'load_s': 5.0, 'unload_s': 5.0, 'release_s': 30.0, 'due_s': 50.0},
            {'id': 'J2', 'mandatory': True, 'orig_id': 'A', 'dest_id': 'B', 'cargo_mass_kg': 500.0, 'required_tool_type': 'T_CARRIER', 'load_s': 5.0, 'unload_s': 5.0, 'release_s': 0.0, 'due_s': 80.0},
        ],
        'routing': [
            {'path_id': 'P_V1_AB_L', 'vehicle_id': 'V1', 'from_loc_id': 'A', 'to_loc_id': 'B', 'load_state': 'loaded', 'distance_m': 20.0, 'travel_s': 20.0},
            {'path_id': 'P_V1_BC_L', 'vehicle_id': 'V1', 'from_loc_id': 'B', 'to_loc_id': 'C', 'load_state': 'loaded', 'distance_m': 10.0, 'travel_s': 10.0},
            {'path_id': 'P_V2_BA_T', 'vehicle_id': 'V2', 'from_loc_id': 'B', 'to_loc_id': 'A', 'load_state': 'empty_with_tool', 'distance_m': 20.0, 'travel_s': 20.0},
            {'path_id': 'P_V2_AB_L', 'vehicle_id': 'V2', 'from_loc_id': 'A', 'to_loc_id': 'B', 'load_state': 'loaded', 'distance_m': 20.0, 'travel_s': 20.0},
            {'path_id': 'P_V2_BA_E', 'vehicle_id': 'V2', 'from_loc_id': 'B', 'to_loc_id': 'A', 'load_state': 'empty', 'distance_m': 20.0, 'travel_s': 20.0},
        ],
        'objectives': [{'metric': 'makespan_unload_end', 'sense': 'min'}],
    }

    t08 = {
        'problem_id': 'L1-T08-closure',
        'mode': MODE,
        'scenario_kind': 'synthetic',
        'active_rules': list(CORE_RULES),
        'units': {'distance': 'm', 'time': 's', 'mass': 'kg'},
        'horizon': {'origin_s': 0.0, 'end_s': 200.0},
        'locations': [
            {'id': 'A', 'name': '原料区 A', 'open_windows': [[0.0, 200.0]], 'access_status': 'confirmed'},
            {'id': 'B', 'name': '产线 B', 'open_windows': [[0.0, 200.0]], 'access_status': 'confirmed'},
        ],
        'vehicles': [
            {'id': 'V1', 'type_id': 'STD_VEH', 'init_loc_id': 'A', 'init_avail_s': 0.0, 'shift_windows': [[0.0, 200.0]], 'capacity_kg': 1000.0},
        ],
        'carrier_tools': [],
        'tasks': [
            {'id': 'J1', 'mandatory': True, 'orig_id': 'A', 'dest_id': 'B', 'cargo_mass_kg': 300.0, 'load_s': 5.0, 'unload_s': 5.0, 'release_s': 0.0, 'due_s': 30.0},
            {'id': 'J2', 'mandatory': True, 'orig_id': 'A', 'dest_id': 'B', 'cargo_mass_kg': 300.0, 'load_s': 5.0, 'unload_s': 5.0, 'release_s': 0.0, 'due_s': 100.0, 'predecessors': [{'task_id': 'J1', 'lag_s': 5.0}]},
            {'id': 'J_OPT', 'mandatory': False, 'priority_weight': 10.0, 'orig_id': 'A', 'dest_id': 'B', 'cargo_mass_kg': 300.0, 'load_s': 5.0, 'unload_s': 5.0, 'release_s': 0.0, 'due_s': 10.0},
        ],
        'routing': [
            {
                'path_id': 'P_AB_CLOSED', 'vehicle_id': 'V1', 'from_loc_id': 'A', 'to_loc_id': 'B', 'load_state': 'loaded',
                'distance_m': 20.0, 'travel_s': 20.0,
                'timed_segments': [{'edge_id': 'E1', 'offset_in_s': 0.0, 'offset_out_s': 20.0, 'closed_windows': [[25.0, 45.0]]}],
            },
            {'path_id': 'P_BA_E', 'vehicle_id': 'V1', 'from_loc_id': 'B', 'to_loc_id': 'A', 'load_state': 'empty', 'distance_m': 10.0, 'travel_s': 10.0},
        ],
        'objectives': [{'metric': 'makespan_unload_end', 'sense': 'min'}],
    }
    return {
        'builtin:L1-T01': compile_plant_problem(t01),
        'builtin:L1-T07B': compile_plant_problem(t07b),
        'builtin:L1-T08': compile_plant_problem(t08),
    }


def capabilities() -> dict[str, Any]:
    caps = solvers.capabilities().get('ortools_cpsat', {})
    unsupported = [
        'C6_shared_aisle_or_station_queue',
        'C7_charging_or_rolling_replan',
        'split_batch',
        'soft_due',
    ]
    return {
        'version': VERSION,
        'mode': MODE,
        'implemented': True,
        'read_only_replay': True,
        'engines': ['ortools_cpsat', 'greedy_baseline'],
        'cpsat_capabilities': caps,
        'supported_rules': list(CORE_RULES),
        'supported_features': ['consolidation'],
        'consolidation_scope': '多单拼载、多点取送；有界事件搜索与单批CP-SAT对照，返回独立验算的可行解，不声明全局最优。',
        'unsupported': unsupported,
        'limitations': [
            {
                'id': f'plant.{item}',
                'item': item,
                'reason': '厂内模式首版（v1.0）未启用该扩展，请求时将返回 UNSUPPORTED_CONSTRAINT',
                'evidence': 'plant_api.capabilities.unsupported',
            }
            for item in unsupported
        ],
    }


class PlantWorkspace:
    def __init__(self, root: Path, delivery_workspace: Any = None):
        import threading
        self.root = Path(root)
        self.cases_dir = self.root / 'outputs' / 'plant_cases'
        self.saved_replays_dir = self.cases_dir / 'saved_replays'
        self._delivery = delivery_workspace
        self._presets = _builtin_l1_presets()
        self._lock = threading.RLock()
        self._active_jobs: dict[str, dict[str, Any]] = {}
        self._replay_summary_cache: dict[str, dict[str, Any]] = {}
        self._run_ctx_cache: dict[str, dict[str, Any]] = {}
        from persistence.local_store import LocalStore, DurableMapping
        self.local_store = delivery_workspace.local_store if delivery_workspace is not None else LocalStore(self.root)
        self.snapshots = DurableMapping(self.local_store, 'plant_snapshots')
        self.map_contexts = DurableMapping(self.local_store, 'plant_map_contexts')
        self.provenances = DurableMapping(self.local_store, 'plant_provenances')
        self.results = DurableMapping(self.local_store, 'plant_results')

    def list_cases(self) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        if self._delivery is not None and hasattr(self._delivery, 'list_snapshots'):
            for rec in self._delivery.list_snapshots():
                items.append({
                    'case_id': f"delivery:{rec['snapshot_id']}",
                    'snapshot_id': rec['snapshot_id'],
                    'label': rec['label'],
                    'source': 'delivery_snapshot',
                    'plan_id': rec.get('plan_id'),
                    'revision': rec.get('revision'),
                    'plan_date': rec.get('plan_date'),
                    'category': 'delivery',
                    'scenario_kind': rec.get('scenario_kind', 'synthetic'),
                    'plan_sheet': rec.get('plan_sheet'),
                    'delivery_case_id': rec.get('delivery_case_id'),
                    'days': rec.get('days') or [],
                    'tasks': rec.get('tasks'),
                    'vehicles': rec.get('vehicles'),
                    'tools': rec.get('tools'),
                    'has_map': bool(rec.get('has_map')),
                    'built_at': rec.get('built_at'),
                })
        seen = {item['case_id'] for item in items}
        for entry in self.local_store.document_entries('legacy_replays'):
            key = entry['id']
            fname = Path(key).name
            case_id = 'saved:' + fname
            if case_id in seen:
                continue
            cached = self._replay_summary_cache.get(entry['hash'])
            if cached is None:
                bundle = self.local_store.get_document('legacy_replays', key)
                snap = bundle.get('snapshot') or {}
                cached = {
                    'case_id': case_id, 'label': bundle.get('label') or fname,
                    'source': 'saved_replay', 'category': 'saved', 'file': fname,
                    'scenario_kind': snap.get('scenario_kind', 'synthetic'),
                    'tasks': len(snap.get('tasks') or []), 'vehicles': len(snap.get('vehicles') or []),
                    'tools': len(snap.get('carrier_tools') or []), 'has_map': bool(bundle.get('map_context')),
                }
                self._replay_summary_cache[entry['hash']] = deepcopy(cached)
            items.append(dict(cached, case_id=case_id, file=fname))
        items.extend([
            {
                'case_id': 'builtin:L1-T01',
                'label': 'L1-T01 · 单车单工装同车回收基线（2单）',
                'source': 'builtin_l1',
                'category': 'benchmark',
                'scenario_kind': 'synthetic',
                'tasks': 2,
                'vehicles': 1,
                'tools': 1,
            },
            {
                'case_id': 'builtin:L1-T07B',
                'label': 'L1-T07B · 稀缺工装异车接力回收（3单 2车 1工装）',
                'source': 'builtin_l1',
                'category': 'benchmark',
                'scenario_kind': 'synthetic',
                'tasks': 3,
                'vehicles': 2,
                'tools': 1,
            },
            {
                'case_id': 'builtin:L1-T08',
                'label': 'L1-T08 · 前置依赖 + 时段封路 [25,45) + 可选任务',
                'source': 'builtin_l1',
                'category': 'benchmark',
                'scenario_kind': 'synthetic',
                'tasks': 3,
                'vehicles': 1,
                'tools': 0,
            },
        ])
        recorded = plant_run_ids(self.local_store)
        for entry in self.local_store.document_entries('plant_run_context', desc=True):
            run_id = entry['id']
            if run_id not in recorded:
                continue
            cached_ctx = self._run_ctx_cache.get(entry['hash'])
            if cached_ctx is None:
                context = self.local_store.get_document('plant_run_context', run_id)
                cached_ctx = {'has_map': bool(context.get('map_context')), 'label': str(context.get('custom_label') or '').strip()}
                self._run_ctx_cache[entry['hash']] = cached_ctx
            items.append({'case_id': 'run:' + run_id, 'label': cached_ctx.get('label') or ('历史求解 · ' + run_id[:12]),
                          'source': 'saved_replay', 'category': 'saved',
                          'scenario_kind': 'synthetic', 'has_map': cached_ctx['has_map']})
        return {'version': VERSION, 'mode': MODE, 'cases': items}

    def load_case(self, data: dict[str, Any]) -> dict[str, Any]:
        case_id = data.get('case_id')
        raw_snapshot = data.get('snapshot')
        ensure(bool(case_id) ^ (raw_snapshot is not None), 'Must provide exactly one of case_id or snapshot')

        map_context = deepcopy(data.get('map_context')) if isinstance(data.get('map_context'), dict) else None
        provenance = deepcopy(data.get('provenance')) if isinstance(data.get('provenance'), dict) else None
        saved_result = None
        if case_id:
            ensure(isinstance(case_id, str), 'case_id must be a string')
            if case_id in self._presets:
                snap = deepcopy(self._presets[case_id])
            elif case_id.startswith('delivery:'):
                sid = case_id.removeprefix('delivery:')
                ensure(
                    self._delivery is not None and isinstance(sid, str),
                    f'配送快照不存在或已失效：{sid}（请回到计划与BOM导入页重新生成快照）',
                )
                rec = self._delivery.get_snapshot(sid)
                snap = compile_plant_problem(rec['snapshot'])
                if isinstance(rec.get('map_context'), dict):
                    map_context = deepcopy(rec['map_context'])
                if isinstance(rec.get('provenance'), dict):
                    provenance = deepcopy(rec['provenance'])
                    provenance['delivery_snapshot_id'] = sid
            elif case_id.startswith('run:'):
                run_id = case_id.removeprefix('run:')
                ensure(run_id in plant_run_ids(self.local_store), '历史求解不存在', code='RUN_NOT_FOUND')
                try:
                    context = self.local_store.get_document('plant_run_context', run_id)
                    snap = compile_plant_problem(self.local_store.get_document('plant_input_versions', context['input_hash']))
                    saved_result = deepcopy(self.results[run_id])
                    map_context, provenance = context.get('map_context'), context.get('provenance')
                except KeyError:
                    raise PlantProblemError('历史求解不存在', code='RUN_NOT_FOUND') from None
            elif case_id.startswith('saved:'):
                fname = case_id.removeprefix('saved:')
                ensure('/' not in fname and '\\' not in fname and '..' not in fname, 'Invalid saved replay file name')
                key = next((k for k in self.local_store.document_keys('legacy_replays') if Path(k).name == fname), None)
                ensure(key is not None, f'Saved replay not found: {fname}')
                bundle = self.local_store.get_document('legacy_replays', key)
                snap = compile_plant_problem(bundle['snapshot'])
                if isinstance(bundle.get('map_context'), dict):
                    map_context = deepcopy(bundle['map_context'])
                if isinstance(bundle.get('provenance'), dict):
                    provenance = deepcopy(bundle['provenance'])
                if isinstance(bundle.get('solve_result'), dict):
                    saved_result = deepcopy(bundle['solve_result'])
                    if saved_result.get('run_id'):
                        self.results[saved_result['run_id']] = deepcopy(saved_result)
            else:
                raise PlantProblemError(f'Unknown case_id: {case_id}')
        else:
            snap = compile_plant_problem(raw_snapshot)

        self.snapshots[snap['problem_id']] = deepcopy(snap)
        if map_context is not None:
            self.map_contexts[snap['problem_id']] = deepcopy(map_context)
        else:
            self.map_contexts.pop(snap['problem_id'], None)
        if provenance is not None:
            self.provenances[snap['problem_id']] = deepcopy(provenance)
        else:
            self.provenances.pop(snap['problem_id'], None)
        out: dict[str, Any] = {
            'version': VERSION,
            'problem_id': snap['problem_id'],
            'input_hash': snap['input_hash'],
            'scenario_kind': snap['scenario_kind'],
            'snapshot': snap,
        }
        if case_id:
            out['case_id'] = case_id
        if map_context is not None:
            out['map_context'] = map_context
        if provenance is not None:
            out['provenance'] = provenance
        if saved_result is not None:
            out['saved_result'] = saved_result
        return out

    def solve(self, data: dict[str, Any]) -> dict[str, Any]:
        import time
        from uuid import uuid4
        from services.plant_preflight_service import inspect
        pre_job_id = uuid4().hex
        with self._lock:
            report = inspect(self, data)
            if not report['ready']:
                raise PlantProblemError('求解前检查未通过：' + '；'.join(c['message'] for c in report['checks'] if c['status'] == 'blocked'), code='PREFLIGHT_BLOCKED')
            snap = deepcopy(self.snapshots.get(data.get('problem_id')))
            self._active_jobs[pre_job_id] = {
                'job_id': pre_job_id,
                'problem_id': snap['problem_id'],
                'proc': None,
                'started_at': time.monotonic(),
                'time_limit_s': float(data.get('time_limit_s', 6.0)),
                'cancelled': False,
            }
        from persistence.run_repo import run
        try:
            return run(self.local_store, 'plant', dict(problem=snap, options=data),
                       lambda key: self._solve(data, job_id=pre_job_id))
        finally:
            with self._lock:
                self._active_jobs.pop(pre_job_id, None)

    def _run_cpsat_subprocess(self, snap: dict[str, Any], options: dict[str, Any], job_id: str) -> dict[str, Any]:
        import json
        import shutil
        import subprocess
        import time
        from core.solver_diagnostics import SolverExecutionFailed

        code_root = Path(__file__).resolve().parents[1]
        is_frozen = bool(getattr(sys, 'frozen', False))
        if is_frozen:
            work_dir = self.local_store.directory / 'solve_jobs' / job_id
        else:
            work_dir = self.root / 'runtime' / 'solve_jobs' / job_id
        work_dir.mkdir(parents=True, exist_ok=True)
        in_path = work_dir / 'input.json'
        out_path = work_dir / 'output.json'
        try:
            in_path.write_text(json.dumps({'snapshot': snap, 'options': options}, ensure_ascii=False, allow_nan=False), encoding='utf-8')
            worker_script = code_root / 'tools' / 'solve_worker.py'
            if is_frozen:
                worker_cmd = [sys.executable, '--plant-worker', str(in_path), str(out_path)]
                worker_cwd = str(Path(sys.executable).resolve().parent)
            else:
                worker_cmd = [sys.executable, '-X', 'utf8', str(worker_script), '--plant', str(in_path), str(out_path)]
                worker_cwd = str(code_root)
            with self._lock:
                job_rec = self._active_jobs.get(job_id)
                if job_rec is None:
                    job_rec = {
                        'job_id': job_id,
                        'problem_id': snap['problem_id'],
                        'proc': None,
                        'started_at': time.monotonic(),
                        'time_limit_s': float(options.get('time_limit_s', 6.0)),
                        'cancelled': False,
                    }
                    self._active_jobs[job_id] = job_rec
                if job_rec['cancelled']:
                    raise PlantProblemError('求解已由用户取消', code='SOLVE_CANCELLED')
                # CP-SAT controls its own parallelism. Avoid a second pool per
                # worker when NumPy loads OpenBLAS on memory-limited machines.
                worker_env = os.environ.copy()
                worker_env.setdefault('OPENBLAS_NUM_THREADS', '1')
                popen_kwargs: dict[str, Any] = {
                    'env': worker_env,
                    'cwd': worker_cwd,
                    'stdout': subprocess.PIPE,
                    'stderr': subprocess.PIPE,
                    'text': True,
                    'encoding': 'utf-8',
                    'errors': 'replace',
                }
                if hasattr(subprocess, 'CREATE_NO_WINDOW'):
                    popen_kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
                proc = subprocess.Popen(worker_cmd, **popen_kwargs)
                job_rec['proc'] = proc

            hard_timeout = float(options.get('time_limit_s', 6.0)) + 25.0
            try:
                _, stderr_txt = proc.communicate(timeout=hard_timeout)
            except subprocess.TimeoutExpired as exc:
                try:
                    proc.kill()
                except OSError:
                    pass
                proc.communicate()
                if job_rec['cancelled']:
                    raise PlantProblemError('求解已由用户取消', code='SOLVE_CANCELLED') from None
                raise SolverExecutionFailed('厂内求解子进程硬超时已强制中止') from exc
            if job_rec['cancelled']:
                raise PlantProblemError('求解已由用户取消', code='SOLVE_CANCELLED')
            if proc.returncode != 0 or not out_path.is_file():
                raise SolverExecutionFailed(
                    f'厂内求解子进程异常退出（exit={proc.returncode}）',
                    details={'stderr': (stderr_txt or '')[-1500:]},
                )
            return json.loads(out_path.read_text(encoding='utf-8-sig'))
        finally:
            with self._lock:
                self._active_jobs.pop(job_id, None)
            shutil.rmtree(work_dir, ignore_errors=True)

    def cancel_solve(self, data: dict[str, Any]) -> dict[str, Any]:
        raw_job = data.get('job_id')
        raw_prob = data.get('problem_id')
        has_job_filter = isinstance(raw_job, str) and bool(raw_job.strip())
        has_prob_filter = isinstance(raw_prob, str) and bool(raw_prob.strip())
        target_job = raw_job.strip() if has_job_filter else ''
        target_prob = raw_prob.strip() if has_prob_filter else ''
        stopped: list[str] = []
        with self._lock:
            if has_job_filter:
                job_obj = self._active_jobs.get(target_job)
                targets = [job_obj] if (job_obj is not None and (not has_prob_filter or job_obj.get('problem_id') == target_prob)) else []
            elif has_prob_filter:
                targets = [j for j in self._active_jobs.values() if j.get('problem_id') == target_prob]
            else:
                targets = list(self._active_jobs.values())
            for job in targets:
                job['cancelled'] = True
                proc = job.get('proc')
                if proc is not None:
                    try:
                        proc.terminate()
                    except OSError:
                        pass
                stopped.append(job['job_id'])
        return {'cancelled': bool(stopped), 'stopped_jobs': len(stopped), 'job_ids': stopped}

    def solve_status(self) -> dict[str, Any]:
        import time
        now_m = time.monotonic()
        with self._lock:
            jobs = [
                {
                    'job_id': j['job_id'],
                    'problem_id': j['problem_id'],
                    'elapsed_s': round(max(0.0, now_m - j['started_at']), 2),
                    'time_limit_s': j['time_limit_s'],
                }
                for j in self._active_jobs.values()
                if not j.get('cancelled') and (j.get('proc') is None or j['proc'].poll() is None)
            ]
        return {'running': bool(jobs), 'jobs': jobs}

    def _solve(self, data, *, job_id: str | None = None):
        from uuid import uuid4
        pid = data.get('problem_id')
        ihash = data.get('input_hash')
        with self._lock:
            ensure(isinstance(pid, str) and pid in self.snapshots, f'Unknown problem_id: {pid} (load a case first)')
            snap = deepcopy(self.snapshots[pid])
            map_ctx = deepcopy(self.map_contexts.get(pid))
            prov_ctx = deepcopy(self.provenances.get(pid))
        ensure(ihash == snap['input_hash'], 'input_hash mismatch with loaded snapshot')

        engine = data.get('engine', 'ortools_cpsat')
        ensure(engine in ('ortools_cpsat', 'greedy_baseline'), f'Unsupported engine: {engine}')
        time_limit_s = float(data.get('time_limit_s', 6.0))
        ensure(0.5 <= time_limit_s <= 60.0, 'time_limit_s must be in [0.5, 60]')
        use_hint = bool(data.get('use_greedy_hint', True))
        num_workers = int(data.get('num_workers', 4))
        ensure(1 <= num_workers <= 16, 'num_workers must be in [1, 16]')

        if engine == 'greedy_baseline':
            from uuid import uuid4
            run_id = uuid4().hex
            bad_rules = unsupported_rules(snap, set(CORE_RULES) | {'consolidation'})
            if bad_rules:
                result = {
                    'version': VERSION,
                    'run_id': run_id,
                    'problem_id': snap['problem_id'],
                    'input_hash': snap['input_hash'],
                    'mode': MODE,
                    'scenario_kind': snap['scenario_kind'],
                    'active_rules': deepcopy(snap['active_rules']),
                    'status': 'UNSUPPORTED_CONSTRAINT',
                    'engine': {'name': 'greedy_baseline', 'version': VERSION, 'options': {}},
                    'elapsed_s': 0.0,
                    'scope': {'model': 'greedy_baseline', 'supported_rules': list(CORE_RULES) + ['consolidation']},
                    'actions': [],
                    'task_events': {},
                    'objective': {},
                    'layer_reports': [],
                    'independent_validation': {'valid': False, 'violations': [f'Unsupported rules/features: {bad_rules}'], 'tolerance': 1e-7},
                    'unknown_blockers': None,
                    'unsupported_rules': bad_rules,
                    'diagnostics': {},
                }
                self._persist_run(snap, result, map_context=map_ctx, provenance=prov_ctx)
                return result
            g = greedy_baseline(snap)
            result = {
                'version': VERSION,
                'run_id': run_id,
                'problem_id': snap['problem_id'],
                'input_hash': snap['input_hash'],
                'mode': MODE,
                'scenario_kind': snap['scenario_kind'],
                'active_rules': deepcopy(snap['active_rules']),
                'status': g['status'],
                'engine': {'name': 'greedy_baseline', 'version': VERSION, 'options': {}},
                'elapsed_s': g['elapsed_s'],
                'scope': {
                    'model': 'greedy_baseline',
                    'exact_model': False,
                    'consolidation': bool(snap.get('features', {}).get('consolidation')),
                },
                'actions': g['actions'],
                'task_events': g['task_events'],
                'objective': g['objective'],
                'layer_reports': [],
                'independent_validation': g['independent_validation'],
                'unknown_blockers': None,
                'unsupported_rules': [],
                'diagnostics': {},
            }
        else:
            result = self._run_cpsat_subprocess(
                snap,
                {
                    'engine': 'ortools_cpsat',
                    'time_limit_s': time_limit_s,
                    'use_greedy_hint': use_hint,
                    'num_workers': num_workers,
                    'diagnostics_root': str(self.local_store.directory if getattr(sys, 'frozen', False) else self.root),
                },
                job_id or uuid4().hex,
            )

        self._persist_run(snap, result, map_context=map_ctx, provenance=prov_ctx)
        return result

    def _persist_run(self, snap, result, *, map_context=None, provenance=None):
        with self._lock:
            self.results[result['run_id']] = deepcopy(result)
            mc = map_context if map_context is not None else self.map_contexts.get(snap['problem_id'])
            pv = provenance if provenance is not None else self.provenances.get(snap['problem_id'])
            self.local_store.put_document('plant_input_versions', snap['input_hash'], snap)
            self.local_store.put_document('plant_run_context', result['run_id'], {
                'problem_id': snap['problem_id'], 'input_hash': snap['input_hash'],
                'map_context': mc,
                'provenance': pv})

    def get_result(self, run_id: str) -> dict[str, Any]:
        ensure(isinstance(run_id, str) and run_id in self.results, f'Unknown run_id: {run_id}')
        return deepcopy(self.results[run_id])

    def save_replay(self, data: dict[str, Any]) -> dict[str, Any]:
        """Atomically persist a solved snapshot + optional map_context bundle into saved_replays/."""
        display_name, fname = _safe_replay_filename(data.get('name'))
        run_id = data.get('run_id')
        ensure(isinstance(run_id, str) and run_id in self.results, '请先运行求解并获得结果后，再保存可视化回放')
        solve_result = deepcopy(self.results[run_id])
        pid = solve_result.get('problem_id')
        ensure(isinstance(pid, str) and pid in self.snapshots, '找不到对应的求解快照，请重新载入并求解')
        try:
            run_context = self.local_store.get_document('plant_run_context', run_id)
            snap = self.local_store.get_document('plant_input_versions', run_context['input_hash'])
        except KeyError:
            run_context = {}
            snap = deepcopy(self.snapshots[pid])
        ensure(solve_result.get('input_hash') == snap.get('input_hash'), '求解结果与当前快照哈希不一致')

        # Never let the open browser tab substitute another run's map or sources.
        map_context = deepcopy(run_context.get('map_context', self.map_contexts.get(pid)))
        provenance = deepcopy(run_context.get('provenance', self.provenances.get(pid)))
        raw_label = data.get('label')
        label = str(raw_label).strip() if isinstance(raw_label, str) and raw_label.strip() else f'已保存可视化 · {display_name}'

        bundle = {
            'bundle_version': '1.0.0',
            'label': label,
            'saved_at': datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
            'snapshot': snap,
            'map_context': map_context,
            'provenance': provenance,
            'solve_result': solve_result,
        }
        self.local_store.put_document('legacy_replays',fname,bundle)

        return {
            'version': VERSION,
            'case_id': f'saved:{fname}',
            'file': fname,
            'label': label,
            'saved_path': 'replay:'+fname,
        }

    def list_maps(self) -> dict[str, Any]:
        """Return read-only list of available layout JSONs under projects/."""
        if self._delivery is not None and hasattr(self._delivery, '_scan_map_projects'):
            delivery = self._delivery
        else:
            from services.delivery_workspace_service import DeliveryWorkspaceService as DeliveryWorkspace
            delivery = DeliveryWorkspace(self.root)
        map_projects = delivery._scan_map_projects()
        default_map_path = delivery._default_map_path(map_projects)
        return {
            'version': VERSION,
            'default_map_path': default_map_path,
            'default_routing_mode': 'planned_roads',
            'map_projects': map_projects,
        }

    def configure_consolidation(self, data):
        """Apply a solver option to the loaded, routed input without accepting a client copy."""
        pid = data.get('problem_id')
        wanted = data.get('enable_consolidation')
        ensure(isinstance(wanted, bool), '请选择是否启用拼载')
        snap = self.snapshots.get(pid) if isinstance(pid, str) else None
        ensure(snap and snap.get('input_hash') == data.get('input_hash'), '输入已变化，请重新载入案例')
        provenance = self.provenances.get(pid)
        ensure(not data.get('delivery_snapshot_id') or
               (provenance or {}).get('delivery_snapshot_id') == data['delivery_snapshot_id'],
               '当前快照已变化，请重新载入案例')
        raw = deepcopy(snap)
        raw.pop('problem_id', None)
        raw.pop('input_hash', None)
        raw['features'] = dict(raw.get('features') or {}, consolidation=wanted)
        return self.load_case({'snapshot': raw, 'map_context': self.map_contexts.get(pid), 'provenance': provenance})

    def bind_map(self, data: dict[str, Any]) -> dict[str, Any]:
        """Bind or switch a read-only plant layout onto an already-loaded snapshot."""
        pid = data.get('problem_id')
        ihash = data.get('input_hash')
        ensure(isinstance(pid, str) and pid in self.snapshots, f'Unknown problem_id: {pid} (load a case first)')
        snap = self.snapshots[pid]
        ensure(ihash == snap['input_hash'], 'input_hash mismatch with loaded snapshot')

        ensure(not data.get('delivery_snapshot_id') or
               (self.provenances.get(pid) or {}).get('delivery_snapshot_id') == data['delivery_snapshot_id'],
               '当前快照已变化，请重新载入案例')
        layout_info = load_map_layout(data.get('map_path', ''), self.root, store=self.local_store)
        routing_mode = str(data.get('routing_mode') or 'planned_roads').strip()
        if routing_mode not in ROUTING_MODES:
            raise MapOverlayError('INVALID_ROUTING_MODE', f'不支持的地铁路由模式：{routing_mode!r}')

        raw_speed = data.get('speed_mps', 1.5)
        try:
            speed_mps = float(1.5 if raw_speed in (None, '') else raw_speed)
        except (TypeError, ValueError) as exc:
            raise MapOverlayError('INVALID_SPEED_MPS', f'行车速度 speed_mps 无效：{raw_speed!r}') from exc
        if isinstance(raw_speed, bool) or not math.isfinite(speed_mps) or speed_mps <= 0:
            raise MapOverlayError('INVALID_SPEED_MPS', f'行车速度 speed_mps 必须是正数，收到 {raw_speed!r}')

        raw_mapping = data.get('location_mapping')
        location_mapping = raw_mapping if isinstance(raw_mapping, dict) else {}
        point_by_name = {pt['name']: pt for pt in layout_info['points']}

        location_specs: list[dict[str, str]] = []
        unmatched_locations: list[dict[str, str]] = []
        for loc in snap.get('locations') or []:
            if not isinstance(loc, dict):
                continue
            loc_id = str(loc.get('id') or '').strip()
            if not loc_id:
                continue
            loc_name = str(loc.get('name') or loc_id).strip()
            mapped_name = str(location_mapping.get(loc_id) or '').strip()
            resolved_name = ''
            if mapped_name:
                if mapped_name in point_by_name:
                    resolved_name = mapped_name
            elif loc_name in point_by_name:
                resolved_name = loc_name
            elif loc_id in point_by_name:
                resolved_name = loc_id

            if resolved_name:
                location_specs.append({'loc_id': loc_id, 'name': resolved_name})
            else:
                unmatched_locations.append({'loc_id': loc_id, 'name': loc_name})

        if unmatched_locations:
            return {
                'version': VERSION,
                'bound': False,
                'needs_mapping': True,
                'layout_path': layout_info['layout_path'],
                'layout_name': layout_info['layout_name'],
                'routing_mode': routing_mode,
                'routing_mode_label': MODE_LABELS[routing_mode],
                'unmatched_locations': unmatched_locations,
                'available_points': layout_info['points'],
                'reason': (
                    f"地图「{layout_info['layout_name']}」中未按同名找到 {len(unmatched_locations)} 个案例点位："
                    + '、'.join(f"{u['loc_id']}({u['name']})" for u in unmatched_locations)
                ),
            }

        computed = compute_paths_for_specs(
            layout_info,
            location_specs,
            routing_mode=routing_mode,
            speed_mps=speed_mps,
        )
        if not computed['connected']:
            return {
                'version': VERSION,
                'bound': False,
                'needs_mapping': False,
                'connected': False,
                'layout_path': layout_info['layout_path'],
                'layout_name': layout_info['layout_name'],
                'routing_mode': computed['routing_mode'],
                'routing_mode_label': computed['routing_mode_label'],
                'reason': computed['reason'],
                'diagnostics': computed['diagnostics'],
            }

        warnings = list(computed.get('warnings') or [])
        paths = computed['paths']
        dist_mismatch = False
        for route in snap.get('routing') or []:
            if not isinstance(route, dict):
                continue
            f_id = str(route.get('from_loc_id') or '').strip()
            t_id = str(route.get('to_loc_id') or '').strip()
            if not f_id or not t_id or f_id == t_id:
                continue
            edge = paths.get(f'{f_id}->{t_id}')
            if edge is None:
                continue
            try:
                snap_dist = float(route.get('distance_m', 0.0))
            except (TypeError, ValueError):
                continue
            if abs(snap_dist - float(edge['distance_m'])) > 0.5:
                dist_mismatch = True
                break
        if dist_mismatch:
            warnings.append('提示：原快照距离矩阵与当前所选底图实测路径长度不同；本底图仅作只读轨迹叠加，不改写原求解里程与耗时。')

        map_context = {
            'version': '1.0.0',
            'source_sha256': layout_info['source_sha256'],
            'layout_path': layout_info['layout_path'],
            'layout_name': layout_info['layout_name'],
            'grid': layout_info['grid'],
            'default_kind': layout_info['default_kind'],
            'cells_by_kind': layout_info['cells_by_kind'],
            'all_points': layout_info['points'],
            'routing_mode': computed['routing_mode'],
            'routing_mode_label': computed['routing_mode_label'],
            'speed_mps': computed['speed_mps'],
            'locations': computed['locations'],
            'paths': paths,
            'warnings': warnings,
        }
        configured = None
        if data.get('apply_routing') is True:
            raw = deepcopy(snap)
            raw.pop('input_hash', None)
            raw.pop('problem_id', None)
            # Preserve vehicle/load-state availability and speed, but replace
            # geometry and durations together. Timed arcs refer to the old map.
            ensure(not any(r.get('timed_segments') for r in raw['routing']),
                   '当前案例含时段道路约束，需从配送工作台重新生成，不能直接替换道路')
            for route in raw['routing']:
                edge = paths.get(f"{route['from_loc_id']}->{route['to_loc_id']}")
                ensure(edge is not None, '所选地图缺少求解所需道路')
                old_distance = route['distance_m']
                old_time = route['travel_s']
                speed = route.get('speed_mps_used') or (old_distance / old_time if old_time > 0 and old_distance > 0 else speed_mps)
                route['distance_m'] = edge['distance_m']
                route['travel_s'] = round(edge['distance_m'] / speed, 2)
                route['cells_or_arcs'] = []
            for loc in raw['locations']:
                loc['name'] = computed['locations'][loc['id']]['name']
            configured = self.load_case({'snapshot': raw, 'map_context': map_context,
                                         'provenance': self.provenances.get(pid)})
            map_context['warnings'] = list(computed.get('warnings') or [])
            self.map_contexts[configured['problem_id']] = deepcopy(map_context)
            configured['map_context'] = map_context
        else:
            self.map_contexts[pid] = deepcopy(map_context)
        return {
            'version': VERSION,
            'bound': True,
            'connected': True,
            'needs_mapping': False,
            'map_context': map_context,
            'configured_case': configured,
        }

    def trip_sheets(self, data: dict[str, Any], *, export_csv: bool = False) -> dict[str, Any]:
        from types import SimpleNamespace
        from services.plant_preflight_service import inspect
        from core.trip_sheets import build_trip_sheets, export_trip_sheets_csv

        run_id = data.get('run_id')
        map_ctx = None
        if isinstance(run_id, str) and run_id.strip():
            run_id = run_id.strip()
            ensure(run_id in self.results, f'未知求解记录 run_id: {run_id}')
            solve_result = deepcopy(self.results[run_id])
            try:
                ctx = self.local_store.get_document('plant_run_context', run_id)
                snap = self.local_store.get_document('plant_input_versions', ctx['input_hash'])
                provenance = ctx.get('provenance')
                map_ctx = ctx.get('map_context')
            except KeyError:
                pid = solve_result.get('problem_id')
                with self._lock:
                    ensure(isinstance(pid, str) and pid in self.snapshots, '找不到该求解记录对应的快照')
                    snap = deepcopy(self.snapshots[pid])
                    provenance = deepcopy(self.provenances.get(pid))
                    map_ctx = deepcopy(self.map_contexts.get(pid))
        else:
            pid = data.get('problem_id')
            with self._lock:
                ensure(isinstance(pid, str) and pid in self.snapshots, '请提供 run_id 或已载入的 problem_id')
                snap = deepcopy(self.snapshots[pid])
                provenance = deepcopy(self.provenances.get(pid))
                map_ctx = deepcopy(self.map_contexts.get(pid))
            solve_result = deepcopy(data.get('solve_result') or {})
            ensure(bool(solve_result), '请提供 run_id 或 solve_result')

        # Evaluate preflight strictly against THIS run's frozen snapshot/provenance/map_context
        # without mutating live self.snapshots or colliding across Rev 1 / Rev 2 sharing problem_id!
        ro_view = SimpleNamespace(
            root=self.root,
            local_store=self.local_store,
            snapshots={snap['problem_id']: snap},
            provenances={snap['problem_id']: provenance} if provenance is not None else {},
            map_contexts={snap['problem_id']: map_ctx} if map_ctx is not None else {},
        )
        preflight_report = inspect(ro_view, {'problem_id': snap['problem_id'], 'input_hash': snap['input_hash']})

        shift_origin = str(data.get('shift_origin_hhmm') or '08:00').strip() or '08:00'
        bundle = build_trip_sheets(
            snap,
            solve_result,
            provenance,
            env_mode=self.local_store.env_mode(),
            preflight_status=preflight_report,
            shift_origin_hhmm=shift_origin,
        )
        if not export_csv:
            return bundle
        kind = str(data.get('kind') or 'dispatch').strip()
        ensure(kind in ('dispatch', 'picking'), '导出类型须为 dispatch（派车单）或 picking（库房拣货单）')
        csv_text = export_trip_sheets_csv(bundle, kind=kind)
        date_tag = bundle.get('plan_date') or 'case'
        prefix = '配送任务单' if kind == 'dispatch' else '库房拣货单'
        return {
            'kind': kind,
            'filename': f"{prefix}_{date_tag}_{(run_id or snap['problem_id'])[:8]}.csv",
            'content_type': 'text/csv; charset=utf-8',
            'csv': csv_text,
            'eligible': bundle.get('eligible'),
            'watermark': bundle.get('watermark'),
        }

    def dispatch(self, route: str, data: dict[str, Any]) -> dict[str, Any]:
        if route == 'preflight':
            from services.plant_preflight_service import inspect
            with self._lock:
                return inspect(self, data)
        if route == 'capabilities':
            return capabilities()
        if route == 'cases':
            return self.list_cases()
        if route == 'maps':
            return self.list_maps()
        if route == 'load_case':
            with self._lock:
                return self.load_case(data)
        if route == 'configure_consolidation':
            with self._lock:
                return self.configure_consolidation(data)
        if route == 'bind_map':
            with self._lock:
                return self.bind_map(data)
        if route == 'solve':
            return self.solve(data)
        if route == 'cancel':
            return self.cancel_solve(data)
        if route == 'solve_status':
            return self.solve_status()
        if route == 'trip_sheets':
            return self.trip_sheets(data, export_csv=False)
        if route == 'trip_sheets/export':
            return self.trip_sheets(data, export_csv=True)
        if route == 'result':
            return self.get_result(data.get('run_id', ''))
        if route == 'save_replay':
            with self._lock:
                return self.save_replay(data)
        if route == 'rename_case':
            with self._lock:
                return self.rename_case(data)
        if route == 'delete_case':
            with self._lock:
                return self.delete_case(data)
        raise PlantProblemError(f'Unknown plant endpoint: {route}')

    def rename_case(self, data: dict[str, Any]) -> dict[str, Any]:
        case_id = str(data.get('case_id') or '').strip()
        label = str(data.get('label') or '').strip()
        if not case_id:
            raise PlantProblemError('缺少 case_id')
        if not label or len(label) > 120:
            raise PlantProblemError('案例名称须为 1～120 个字符')
        if case_id.startswith('builtin:'):
            raise PlantProblemError('内置基准算例为只读，不能重命名')
        if case_id.startswith('delivery:'):
            snap_id = case_id.removeprefix('delivery:')
            if self._delivery is None:
                raise PlantProblemError('未挂载排产快照服务')
            res = self._delivery.rename_snapshot({'snapshot_id': snap_id, 'label': label})
            return {'renamed': True, 'case_id': case_id, 'label': res['label']}
        if case_id.startswith('saved:'):
            fname = Path(case_id.removeprefix('saved:')).name
            key = next((k for k in self.local_store.document_keys('legacy_replays') if Path(k).name == fname), None)
            if key is None:
                raise PlantProblemError(f'未找到保存的回放案例：{fname}')
            bundle = dict(self.local_store.get_document('legacy_replays', key))
            bundle['label'] = label
            self.local_store.put_document('legacy_replays', key, bundle)
            self._replay_summary_cache.clear()
            return {'renamed': True, 'case_id': case_id, 'label': label}
        if case_id.startswith('run:'):
            run_id = case_id.removeprefix('run:')
            if run_id not in self.local_store.document_keys('plant_run_context'):
                raise PlantProblemError(f'未找到历史求解记录：{run_id}')
            ctx = dict(self.local_store.get_document('plant_run_context', run_id))
            ctx['custom_label'] = label
            self.local_store.put_document('plant_run_context', run_id, ctx)
            self._run_ctx_cache.clear()
            return {'renamed': True, 'case_id': case_id, 'label': label}
        raise PlantProblemError(f'不支持重命名该案例类型：{case_id}')

    def delete_case(self, data: dict[str, Any]) -> dict[str, Any]:
        case_id = str(data.get('case_id') or '').strip()
        if not case_id:
            raise PlantProblemError('缺少 case_id')
        if case_id.startswith('builtin:'):
            raise PlantProblemError('内置基准算例为只读，不能删除')
        if case_id.startswith('delivery:'):
            snap_id = case_id.removeprefix('delivery:')
            if self._delivery is None:
                raise PlantProblemError('未挂载排产快照服务')
            self._delivery.delete_snapshot({'snapshot_id': snap_id})
            return {'deleted': True, 'case_id': case_id}
        if case_id.startswith('saved:'):
            fname = Path(case_id.removeprefix('saved:')).name
            key = next((k for k in self.local_store.document_keys('legacy_replays') if Path(k).name == fname), None)
            if key is None:
                raise PlantProblemError(f'未找到保存的回放案例：{fname}')
            self.local_store.delete_document('legacy_replays', key)
            self._replay_summary_cache.clear()
            return {'deleted': True, 'case_id': case_id}
        if case_id.startswith('run:'):
            run_id = case_id.removeprefix('run:')
            if run_id not in self.local_store.document_keys('plant_run_context'):
                raise PlantProblemError(f'未找到历史求解记录：{run_id}')
            self.local_store.delete_document('plant_run_context', run_id)
            self._run_ctx_cache.clear()
            return {'deleted': True, 'case_id': case_id}
        raise PlantProblemError(f'不支持删除该案例类型：{case_id}')
