"""OR-Tools CP-SAT adapter for plant_transport mode (C1-C5 core model).

Implements:
- NAME = 'ortools_cpsat'
- capabilities()
- solve(problem, options, wall_deadline=None, publish=None) -> SolveResult

Features:
- Location-aggregated relay formulation R(h, w) for O(N^2 * |L|) scaling while
  preserving 100% mathematical equivalence across in-place reuse, same-vehicle
  co-travel, cross-vehicle relay, and shared terminal return.
- Single-path fast path when a leg has a unique confirmed path without timed
  closures and full-horizon vehicle shift.
- Independent float64 audit via plant_validation.audit() before returning.
- Optional bounded diagnostics archival via solver_diagnostics.write_attempt().
"""
from __future__ import annotations

from copy import deepcopy
import importlib.metadata
import json
import math
import time
import traceback
from typing import Any
from uuid import uuid4

from plant_problem import (
    CORE_RULES,
    MODE,
    VERSION,
    PlantProblemError,
    classify_unknown_blockers,
    compatible_tools_for_task,
    compatible_vehicles_for_task,
    index_snapshot,
    is_vehicle_tool_task_compatible,
    unsupported_rules,
    validate_plant_problem,
)
from plant_validation import (
    audit,
    earliest_valid_departure,
    greedy_baseline,
)
from solver_diagnostics import write_attempt

NAME = 'ortools_cpsat'


def diagnose_infeasibility(snapshot: dict) -> list[dict[str, Any]]:
    """Static necessary-condition diagnostics, never a replacement for CP status.

    Confirmed paths alone establish connectivity. Optimistic travel and service
    lower bounds avoid calling a difficult but feasible schedule impossible.
    """
    idx = index_snapshot(snapshot)
    reasons = []
    budgets = []

    def add(code, category, message, jid=None):
        item = dict(code=code, category_zh=category, message_zh=message)
        if jid is not None:
            item['task_id'] = jid
        reasons.append(item)

    def shortest(vid, start, end, state):
        if start == end:
            return 0.0
        distance, pending = {start: 0.0}, [(0.0, start)]
        while pending:
            cost, loc = min(pending)
            pending.remove((cost, loc))
            if loc == end:
                return cost
            if cost > distance[loc]:
                continue
            for p in snapshot['routing']:
                if (p['status'] != 'confirmed' or p['vehicle_id'] != vid
                        or (state is not None and p['load_state'] != state) or p['from_loc_id'] != loc):
                    continue
                nxt, new = p['to_loc_id'], cost + p['travel_s']
                if new < distance.get(nxt, math.inf):
                    distance[nxt] = new
                    pending.append((new, nxt))
        return math.inf

    def service_start(ready, duration, loc, vehicle):
        horizon = snapshot['horizon']
        choices = [max(ready, a, c, horizon['origin_s'])
                   for a, b in loc['open_windows'] for c, d in vehicle['shift_windows']
                   if max(ready, a, c, horizon['origin_s']) + duration <= min(b, d, horizon['end_s']) + 1e-9]
        return min(choices, default=math.inf)

    for task in snapshot['tasks']:
        jid, mass = task['id'], task['cargo_mass_kg']
        orig, dest = (idx['locations'][task[k]] for k in ('orig_id', 'dest_id'))
        allowed = [v for v in snapshot['vehicles'] if task['compatible_vehicle_ids'] is None or v['id'] in task['compatible_vehicle_ids']]
        needs_tool = task['required_tool_type'] is not None or task['compatible_tool_ids'] is not None
        tools = [t for t in snapshot['carrier_tools']
                 if (task['required_tool_type'] is None or t['type_id'] == task['required_tool_type'])
                 and (task['compatible_tool_ids'] is None or t['id'] in task['compatible_tool_ids'])] if needs_tool else [None]
        pairs = [(v, t) for v in allowed for t in tools
                 if all(l['access_status'] == 'confirmed' and (l['allowed_vehicle_ids'] is None or v['id'] in l['allowed_vehicle_ids'])
                        and (t is None or l['allowed_tool_types'] is None or t['type_id'] in l['allowed_tool_types']) for l in (orig, dest))
                 and (t is None or (v['id'] in t['compatible_vehicle_ids'] and
                      (v['compatible_tool_types'] is None or t['type_id'] in v['compatible_tool_types'])))]
        if not pairs:
            add('TOOL_INCOMPATIBLE', '车型工装或点位不兼容', f'任务 {jid} 无同时满足工装要求、车型及起终点准入的组合。', jid)
            continue
        pairs = [(v, t) for v, t in pairs if mass + (t['tare_kg'] if t and v['includes_tool_tare'] else 0) <= v['capacity_kg'] + 1e-9
                 and (t is None or mass <= t['net_capacity_kg'] + 1e-9)]
        if not pairs:
            add('CAPACITY_OVERLOAD', '载重超限', f'任务 {jid} 货重或含工装自重超出所有允许组合载重/工装净载重。', jid)
            continue
        route_candidates = []
        for v, t in pairs:
            vid = v['id']
            # Other tasks may precede/follow this task: any confirmed load state
            # is an optimistic reachability bound for the first/last leg.
            initial = shortest(vid, v['init_loc_id'], task['orig_id'], None)
            travel = shortest(vid, task['orig_id'], task['dest_id'], 'loaded')
            ret = 0 if v['terminal_policy'] != 'return_loc' else shortest(vid, task['dest_id'], v['return_loc_id'], None)
            if math.isfinite(initial + travel + ret):
                route_candidates.append((v, travel, initial, ret))
        if not route_candidates:
            add('ROUTING_DISCONNECTED', '严格通道断连', f'任务 {jid} 对所有兼容车辆均缺少 confirmed 的起步、配送或规定回库连通路径。', jid)
            continue
        possible = []
        for v, travel, initial, ret in route_candidates:
            start = service_start(max(task['release_s'], v['init_avail_s'] + initial), task['load_s'], orig, v)
            end = service_start(start + task['load_s'] + travel, task['unload_s'], dest, v) + task['unload_s']
            due_time = end if task['due_event'] == 'unload_end' else start
            if due_time <= task['due_s'] + 1e-9 and end + ret <= snapshot['horizon']['end_s'] + 1e-9:
                possible.append(v['id'])
        if not possible:
            add('TIME_WINDOW_IMPOSSIBLE', '时间窗不可能', f'任务 {jid} 最早装运卸时刻超出交期、点位开放、车辆班次或全局时域。', jid)
        if task['mandatory']:
            budgets.append((set(v['id'] for v, *_ in route_candidates), task['load_s'] + task['unload_s'], min(r[1] for r in route_candidates)))
    # Check constrained fleet subsets as well as the entire fleet. Unioned shift
    # intervals avoid double counting overlapping windows.
    for fleet in {frozenset(b[0]) for b in budgets} | {frozenset(idx['vehicles'])}:
        group = [b for b in budgets if b[0] <= fleet]
        available = 0.0
        for vid in fleet:
            v = idx['vehicles'][vid]
            merged_end = -math.inf
            for a, b in sorted(v['shift_windows']):
                a = max(a, snapshot['horizon']['origin_s'], v['init_avail_s'])
                b = min(b, snapshot['horizon']['end_s'])
                available += max(0, b - max(a, merged_end))
                merged_end = max(merged_end, b)
        handling = sum(b[1] for b in group)
        travel = (max((b[2] for b in group), default=0) if snapshot.get('features', {}).get('consolidation') else sum(b[2] for b in group))
        if handling + travel > available + 1e-9:
            add('FLEET_TIME_BUDGET_EXCEEDED', '车队工时不足', f'必选任务最低装运卸工时 {handling + travel:g} 秒超过兼容车队班次 {available:g} 秒。')
            break
    return reasons


def engine_version() -> str | None:
    try:
        return importlib.metadata.version('ortools')
    except importlib.metadata.PackageNotFoundError:
        return None


def capabilities() -> dict[str, Any]:
    return {
        'name': NAME,
        'engine_version': engine_version(),
        'supported_modes': [MODE],
        'supported_rules': list(CORE_RULES),
        'supported_features': ['consolidation'],
        'max_time_limit_s': {MODE: 60},
        'seed_policy': 'supports deterministic single-worker or multi-worker CP-SAT with random_seed',
        'scale_range': [1, 1000],
        'integer_conversion': 'exact scale=1 when all input times are integers; otherwise ceil(durations/release/window_start/closure_end), floor(due/window_end/closure_start)',
        'optimality_claim': True,
        'asynchronous': False,
    }


def _all_times_integer(snapshot: dict[str, Any], tol: float = 1e-9) -> bool:
    def is_int(v: float) -> bool:
        return abs(v - round(v)) <= tol

    if not (is_int(snapshot['horizon']['origin_s']) and is_int(snapshot['horizon']['end_s'])):
        return False
    for loc in snapshot['locations']:
        for w in loc['open_windows']:
            if not (is_int(w[0]) and is_int(w[1])):
                return False
    for v in snapshot['vehicles']:
        if not is_int(v['init_avail_s']):
            return False
        for w in v['shift_windows']:
            if not (is_int(w[0]) and is_int(w[1])):
                return False
    for t in snapshot['carrier_tools']:
        if not is_int(t['init_avail_s']):
            return False
    for j in snapshot['tasks']:
        for f in ('load_s', 'unload_s', 'release_s', 'due_s'):
            if not is_int(j[f]):
                return False
        for p in j['predecessors']:
            if not is_int(p['lag_s']):
                return False
    for r in snapshot['routing']:
        if not is_int(r['travel_s']):
            return False
        for seg in r.get('timed_segments', []):
            if not (is_int(seg['offset_in_s']) and is_int(seg['offset_out_s'])):
                return False
            for cw in seg.get('closed_windows', []):
                if not (is_int(cw[0]) and is_int(cw[1])):
                    return False
    return True


def _scale_up(val: float, scale: int) -> int:
    scaled = val * scale
    if abs(scaled - round(scaled)) <= 1e-9:
        return int(round(scaled))
    return int(math.ceil(scaled - 1e-12))


def _scale_down(val: float, scale: int) -> int:
    scaled = val * scale
    if abs(scaled - round(scaled)) <= 1e-9:
        return int(round(scaled))
    return int(math.floor(scaled + 1e-12))


def _valid_departure_intervals_int(
    path: dict[str, Any],
    shift_windows: list[list[float]],
    scale: int,
    horizon_int: int,
) -> list[tuple[int, int]]:
    dur_int = _scale_up(path['travel_s'], scale)
    allowed: list[tuple[int, int]] = []
    for ws, we in shift_windows:
        lo = max(0, _scale_up(ws, scale))
        hi = min(horizon_int - dur_int, _scale_down(we, scale) - dur_int)
        if lo <= hi:
            allowed.append((lo, hi))
    if not allowed:
        return []

    for seg in path.get('timed_segments', []):
        off_in = seg['offset_in_s']
        off_out = seg['offset_out_s']
        for b_s, b_e in seg.get('closed_windows', []):
            if b_e <= b_s + 1e-9:
                continue
            f_lo_raw = (b_s - off_out) * scale
            f_hi_raw = (b_e - off_in) * scale
            f_lo = int(math.floor(f_lo_raw + 1e-9)) + 1
            f_hi = int(math.ceil(f_hi_raw - 1e-9)) - 1
            if f_lo > f_hi:
                continue
            next_allowed: list[tuple[int, int]] = []
            for a_lo, a_hi in allowed:
                if f_hi < a_lo or f_lo > a_hi:
                    next_allowed.append((a_lo, a_hi))
                else:
                    if a_lo <= f_lo - 1:
                        next_allowed.append((a_lo, f_lo - 1))
                    if f_hi + 1 <= a_hi:
                        next_allowed.append((f_hi + 1, a_hi))
            allowed = next_allowed
            if not allowed:
                return []
    return allowed


def _window_start_intervals_int(windows: list[list[float]], dur_int: int, scale: int, horizon_int: int) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for ws, we in windows:
        lo = max(0, _scale_up(ws, scale))
        hi = min(horizon_int - dur_int, _scale_down(we, scale) - dur_int)
        if lo <= hi:
            out.append((lo, hi))
    return out


def _is_full_horizon_shift(shift_windows: list[list[float]], scale: int, horizon_int: int) -> bool:
    if len(shift_windows) != 1:
        return False
    ws, we = shift_windows[0]
    return _scale_up(ws, scale) <= 0 and _scale_down(we, scale) >= horizon_int


def _is_simple_single_path(paths: list[dict[str, Any]], full_shift: bool) -> bool:
    return full_shift and len(paths) == 1 and not paths[0].get('timed_segments')


def _choose_best_path_for_leg(
    idx: dict[str, Any],
    vid: str,
    f_loc: str,
    t_loc: str,
    load_state: str,
) -> list[dict[str, Any]]:
    if f_loc == t_loc:
        return []
    return idx['confirmed_by_key'].get((vid, f_loc, t_loc, load_state), [])


def _build_base_result(
    snapshot: dict[str, Any] | None,
    run_id: str,
    status: str,
    started: float,
    options: dict[str, Any],
    *,
    scope: dict[str, Any] | None = None,
    actions: list[dict[str, Any]] | None = None,
    task_events: dict[str, Any] | None = None,
    objective: dict[str, Any] | None = None,
    layer_reports: list[dict[str, Any]] | None = None,
    validation: dict[str, Any] | None = None,
    unknown_blockers: dict[str, Any] | None = None,
    unsupported: list[str] | None = None,
    diagnostics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        'version': VERSION,
        'run_id': run_id,
        'problem_id': snapshot.get('problem_id') if isinstance(snapshot, dict) else None,
        'input_hash': snapshot.get('input_hash') if isinstance(snapshot, dict) else None,
        'mode': MODE,
        'scenario_kind': snapshot.get('scenario_kind') if isinstance(snapshot, dict) else None,
        'active_rules': deepcopy(snapshot.get('active_rules', [])) if isinstance(snapshot, dict) else [],
        'status': status,
        'engine': {
            'name': NAME,
            'version': engine_version(),
            'options': deepcopy(options),
        },
        'elapsed_s': time.perf_counter() - started,
        'scope': scope or {},
        'actions': actions or [],
        'task_events': task_events or {},
        'objective': objective or {},
        'layer_reports': layer_reports or [],
        'independent_validation': validation or {'valid': False, 'violations': [], 'tolerance': 1e-7},
        'unknown_blockers': unknown_blockers,
        'unsupported_rules': unsupported or [],
        'diagnostics': diagnostics or {},
    }


def _archive_diagnostics_if_requested(result: dict[str, Any], opts: dict[str, Any], log_lines: list[str]) -> None:
    diag_root = opts.get('diagnostics_root')
    if not diag_root:
        return
    meta = {
        'mode': MODE,
        'engine': NAME,
        'run_id': result['run_id'],
        'problem_id': result['problem_id'],
        'input_hash': result['input_hash'],
        'scenario_kind': result['scenario_kind'],
        'status': result['status'],
        'elapsed_s': round(result['elapsed_s'], 6),
        'scope': result.get('scope', {}),
        'objective': result.get('objective', {}),
        'layer_reports': result.get('layer_reports', []),
        'validation_valid': bool(result.get('independent_validation', {}).get('valid')),
        'diagnostics': result.get('diagnostics', {}),
    }
    log_text = '\n'.join(log_lines) + ('\n' if log_lines else '')
    attempt_dir = write_attempt(diag_root, result['run_id'], meta, log_text)
    if attempt_dir:
        result.setdefault('diagnostics', {})['attempt_dir'] = attempt_dir


def solve(
    problem: dict[str, Any],
    options: dict[str, Any] | None = None,
    wall_deadline: float | None = None,
    publish: Any = None,
) -> dict[str, Any]:
    """Solve a plant_transport ProblemSnapshot using OR-Tools CP-SAT."""
    started = time.perf_counter()
    run_id = uuid4().hex
    opts = dict(
        engine=NAME,
        time_limit_s=20.0,
        seed=0,
        scale=None,
        use_greedy_hint=True,
        num_workers=1,
        diagnostics_root=None,
    )
    if options:
        opts.update(options)
    opts['interleave_search'] = bool(int(opts.get('num_workers', 1)) > 1 and opts.get('interleave_search', True))
    log_lines: list[str] = [f'[cpsat] run_id={run_id} start time_limit_s={opts["time_limit_s"]} workers={opts["num_workers"]}']
    result: dict[str, Any] | None = None

    try:
        # 1. Validate snapshot
        try:
            validate_plant_problem(problem)
        except PlantProblemError as exc:
            log_lines.append(f'[cpsat] INPUT_INVALID: {exc}')
            result = _build_base_result(
                problem if isinstance(problem, dict) else None,
                run_id,
                'INPUT_INVALID',
                started,
                opts,
                validation={'valid': False, 'violations': [str(exc)], 'tolerance': 1e-7},
            )
            return result
        except Exception as exc:
            log_lines.append(f'[cpsat] INPUT_INVALID: {exc}')
            result = _build_base_result(
                problem if isinstance(problem, dict) else None,
                run_id,
                'INPUT_INVALID',
                started,
                opts,
                validation={'valid': False, 'violations': [f'Invalid input: {exc}'], 'tolerance': 1e-7},
            )
            return result

        # 2. Capability handshake
        bad_rules = unsupported_rules(problem, (*CORE_RULES, 'consolidation'))
        if bad_rules:
            log_lines.append(f'[cpsat] UNSUPPORTED_CONSTRAINT: {bad_rules}')
            result = _build_base_result(
                problem,
                run_id,
                'UNSUPPORTED_CONSTRAINT',
                started,
                opts,
                scope={'supported_rules': list(CORE_RULES)},
                unsupported=bad_rules,
                validation={'valid': False, 'violations': [f'Unsupported rules/features: {bad_rules}'], 'tolerance': 1e-7},
            )
            return result

        try:
            from ortools.sat.python import cp_model
        except ImportError as exc:
            log_lines.append(f'[cpsat] ImportError: {exc}')
            result = _build_base_result(
                problem,
                run_id,
                'SOLVER_EXECUTION_FAILED',
                started,
                opts,
                diagnostics={'error': f'ortools import failed: {exc}'},
            )
            return result

        try:
            if problem.get('features', {}).get('consolidation'):
                from core.consolidation_search import solve_consolidated_with_incumbent
                result = solve_consolidated_with_incumbent(
                    problem, opts, run_id, started, wall_deadline,
                    unit_solver=solve, build_base_result=_build_base_result,
                )
            else:
                result = _solve_cpsat_impl(problem, opts, run_id, started, wall_deadline, cp_model, log_lines)
            return result
        except Exception as exc:
            tb = traceback.format_exc()
            log_lines.append(f'[cpsat] SOLVER_EXECUTION_FAILED: {exc}\n{tb}')
            result = _build_base_result(
                problem,
                run_id,
                'SOLVER_EXECUTION_FAILED',
                started,
                opts,
                diagnostics={'error': str(exc), 'traceback': tb},
            )
            return result
    finally:
        if result is not None:
            if result['status'] in {'GLOBAL_MODEL_INFEASIBLE', 'SUBSPACE_INFEASIBLE',
                                    'INFEASIBLE', 'UNKNOWN', 'NO_SOLUTION',
                                    'NO_SOLUTION_WITHIN_BUDGET', 'UNKNOWN_DEPENDENT'}:
                diagnosis = diagnose_infeasibility(problem)
                if not diagnosis:
                    diagnosis = [{'code': 'FLEET_TIME_BUDGET_EXCEEDED', 'category_zh': '车队与求解预算瓶颈提示',
                                  'message_zh': '当前预算内未获得有效可行解；请核对车队班次、任务耦合和求解时限，此提示不构成业务无解证明。'}]
                result.setdefault('diagnostics', {})['infeasibility_diagnosis'] = diagnosis
                result['diagnostics']['summary_zh'] = '；'.join(d['message_zh'] for d in diagnosis)
            _archive_diagnostics_if_requested(result, opts, log_lines)


def _solve_cpsat_impl(
    snapshot: dict[str, Any],
    opts: dict[str, Any],
    run_id: str,
    started: float,
    wall_deadline: float | None,
    cp_model: Any,
    log_lines: list[str],
) -> dict[str, Any]:
    idx = index_snapshot(snapshot)
    blockers = classify_unknown_blockers(snapshot)
    deadline = wall_deadline if wall_deadline is not None else started + float(opts['time_limit_s'])

    exact_int = _all_times_integer(snapshot)
    if opts.get('scale') is not None:
        scale = int(opts['scale'])
        exact_int = exact_int and (scale >= 1)
    else:
        scale = 1 if exact_int else 100

    if not exact_int:
        exact_int = _all_times_integer(
            {
                **snapshot,
                'horizon': {'origin_s': snapshot['horizon']['origin_s'] * scale, 'end_s': snapshot['horizon']['end_s'] * scale},
                'locations': [{'open_windows': [[w[0] * scale, w[1] * scale] for w in l['open_windows']]} for l in snapshot['locations']],
                'vehicles': [{'init_avail_s': v['init_avail_s'] * scale, 'shift_windows': [[w[0] * scale, w[1] * scale] for w in v['shift_windows']]} for v in snapshot['vehicles']],
                'carrier_tools': [{'init_avail_s': t['init_avail_s'] * scale} for t in snapshot['carrier_tools']],
                'tasks': [{
                    'load_s': j['load_s'] * scale, 'unload_s': j['unload_s'] * scale,
                    'release_s': j['release_s'] * scale, 'due_s': j['due_s'] * scale,
                    'predecessors': [{'lag_s': p['lag_s'] * scale} for p in j['predecessors']],
                } for j in snapshot['tasks']],
                'routing': [{
                    'travel_s': r['travel_s'] * scale,
                    'timed_segments': [{
                        'offset_in_s': s['offset_in_s'] * scale, 'offset_out_s': s['offset_out_s'] * scale,
                        'closed_windows': [[c[0] * scale, c[1] * scale] for c in s.get('closed_windows', [])],
                    } for s in r.get('timed_segments', [])],
                } for r in snapshot['routing']],
            }
        )

    horizon_s = float(snapshot['horizon']['end_s'])
    horizon_int = max(1, _scale_up(horizon_s, scale))
    dist_scale = 1000

    tasks = snapshot['tasks']
    vehicles = snapshot['vehicles']
    tools = snapshot['carrier_tools']
    task_ids = [t['id'] for t in tasks]

    veh_full_shift = {v['id']: _is_full_horizon_shift(v['shift_windows'], scale, horizon_int) for v in vehicles}

    # Optional greedy warm start
    greedy_res = None
    if opts.get('use_greedy_hint', True):
        try:
            greedy_res = greedy_baseline(snapshot)
            log_lines.append(
                f'[cpsat] greedy status={greedy_res.get("status")} elapsed={greedy_res.get("elapsed_s", 0):.4f}s '
                f'obj={json.dumps(greedy_res.get("objective", {}), ensure_ascii=False)}'
            )
        except Exception as exc:
            log_lines.append(f'[cpsat] greedy failed: {exc}')
            greedy_res = None

    build_start = time.perf_counter()
    model = cp_model.CpModel()

    # ---- 1. Task decision variables ----
    exec_var: dict[str, Any] = {}
    assign_v: dict[tuple[str, str], Any] = {}
    assign_t: dict[tuple[str, str], Any] = {}
    loaded_path_var: dict[tuple[str, str, str], Any] = {}

    t_load_s: dict[str, Any] = {}
    t_depart: dict[str, Any] = {}
    t_arrive: dict[str, Any] = {}
    t_unload_s: dict[str, Any] = {}
    t_unload_e: dict[str, Any] = {}

    total_dist_terms: list[Any] = []
    empty_dist_terms: list[Any] = []
    total_travel_terms: list[Any] = []

    for task in tasks:
        jid = task['id']
        orig_loc = idx['locations'][task['orig_id']]
        dest_loc = idx['locations'][task['dest_id']]
        loc_confirmed = orig_loc['access_status'] == 'confirmed' and dest_loc['access_status'] == 'confirmed'

        e_var = model.NewConstant(1) if task['mandatory'] else model.NewBoolVar(f'exec_{jid}')
        exec_var[jid] = e_var
        if not loc_confirmed:
            model.Add(e_var == 0)

        t_load_s[jid] = model.NewIntVar(0, horizon_int, f't_ls_{jid}')
        t_depart[jid] = model.NewIntVar(0, horizon_int, f't_dep_{jid}')
        t_arrive[jid] = model.NewIntVar(0, horizon_int, f't_arr_{jid}')
        t_unload_s[jid] = model.NewIntVar(0, horizon_int, f't_us_{jid}')
        t_unload_e[jid] = model.NewIntVar(0, horizon_int, f't_ue_{jid}')

        load_int = _scale_up(task['load_s'], scale)
        unload_int = _scale_up(task['unload_s'], scale)
        rel_int = _scale_up(task['release_s'], scale)
        due_int = _scale_down(task['due_s'], scale)

        model.Add(t_depart[jid] >= t_load_s[jid] + load_int).OnlyEnforceIf(e_var)
        model.Add(t_unload_s[jid] >= t_arrive[jid]).OnlyEnforceIf(e_var)
        model.Add(t_unload_e[jid] == t_unload_s[jid] + unload_int).OnlyEnforceIf(e_var)
        model.Add(t_load_s[jid] >= rel_int).OnlyEnforceIf(e_var)
        if task['due_event'] == 'unload_end':
            model.Add(t_unload_e[jid] <= due_int).OnlyEnforceIf(e_var)
        else:
            model.Add(t_load_s[jid] <= due_int).OnlyEnforceIf(e_var)

        orig_dom_ivs = _window_start_intervals_int(orig_loc['open_windows'], load_int, scale, horizon_int)
        dest_dom_ivs = _window_start_intervals_int(dest_loc['open_windows'], unload_int, scale, horizon_int)
        if orig_dom_ivs:
            if not (len(orig_dom_ivs) == 1 and orig_dom_ivs[0][0] <= 0 and orig_dom_ivs[0][1] >= horizon_int - load_int):
                model.AddLinearExpressionInDomain(t_load_s[jid], cp_model.Domain.FromIntervals(orig_dom_ivs)).OnlyEnforceIf(e_var)
        else:
            model.Add(e_var == 0)
        if dest_dom_ivs:
            if not (len(dest_dom_ivs) == 1 and dest_dom_ivs[0][0] <= 0 and dest_dom_ivs[0][1] >= horizon_int - unload_int):
                model.AddLinearExpressionInDomain(t_unload_s[jid], cp_model.Domain.FromIntervals(dest_dom_ivs)).OnlyEnforceIf(e_var)
        else:
            model.Add(e_var == 0)

        cv = compatible_vehicles_for_task(snapshot, task, idx)
        needs_tool = task['required_tool_type'] is not None or task['compatible_tool_ids'] is not None
        ct = compatible_tools_for_task(snapshot, task, idx) if needs_tool else []

        valid_v: list[str] = []
        for vid in cv:
            veh = idx['vehicles'][vid]
            if task['orig_id'] != task['dest_id']:
                if not _choose_best_path_for_leg(idx, vid, task['orig_id'], task['dest_id'], 'loaded'):
                    continue
            if needs_tool and not any(is_vehicle_tool_task_compatible(veh, idx['tools'][tid], task) for tid in ct):
                continue
            valid_v.append(vid)

        v_vars = []
        for vid in valid_v:
            av = model.NewBoolVar(f'av_{jid}_{vid}')
            assign_v[(jid, vid)] = av
            v_vars.append(av)
            veh = idx['vehicles'][vid]
            full_shift = veh_full_shift[vid]

            if not full_shift:
                v_load_ivs = _window_start_intervals_int(veh['shift_windows'], load_int, scale, horizon_int)
                v_un_ivs = _window_start_intervals_int(veh['shift_windows'], unload_int, scale, horizon_int)
                if v_load_ivs and v_un_ivs:
                    model.AddLinearExpressionInDomain(t_load_s[jid], cp_model.Domain.FromIntervals(v_load_ivs)).OnlyEnforceIf(av)
                    model.AddLinearExpressionInDomain(t_unload_s[jid], cp_model.Domain.FromIntervals(v_un_ivs)).OnlyEnforceIf(av)
                else:
                    model.Add(av == 0)

            if task['orig_id'] == task['dest_id']:
                model.Add(t_arrive[jid] == t_depart[jid]).OnlyEnforceIf(av)
            else:
                lpaths = _choose_best_path_for_leg(idx, vid, task['orig_id'], task['dest_id'], 'loaded')
                if _is_simple_single_path(lpaths, full_shift):
                    p = lpaths[0]
                    trav_int = _scale_up(p['travel_s'], scale)
                    d_int = int(round(float(p['distance_m']) * dist_scale))
                    model.Add(t_arrive[jid] == t_depart[jid] + trav_int).OnlyEnforceIf(av)
                    total_dist_terms.append(d_int * av)
                    total_travel_terms.append(trav_int * av)
                else:
                    p_vars = []
                    for p in lpaths:
                        pv = model.NewBoolVar(f'lp_{jid}_{vid}_{p["path_id"]}')
                        loaded_path_var[(jid, vid, p['path_id'])] = pv
                        p_vars.append(pv)
                        dep_ivs = _valid_departure_intervals_int(p, veh['shift_windows'], scale, horizon_int)
                        if dep_ivs:
                            model.AddLinearExpressionInDomain(t_depart[jid], cp_model.Domain.FromIntervals(dep_ivs)).OnlyEnforceIf(pv)
                            trav_int = _scale_up(p['travel_s'], scale)
                            d_int = int(round(float(p['distance_m']) * dist_scale))
                            model.Add(t_arrive[jid] == t_depart[jid] + trav_int).OnlyEnforceIf(pv)
                            total_dist_terms.append(d_int * pv)
                            total_travel_terms.append(trav_int * pv)
                        else:
                            model.Add(pv == 0)
                    model.Add(sum(p_vars) == av)

        model.Add(sum(v_vars) == e_var)

        if needs_tool:
            t_vars = []
            for tid in ct:
                at = model.NewBoolVar(f'at_{jid}_{tid}')
                assign_t[(jid, tid)] = at
                t_vars.append(at)
            model.Add(sum(t_vars) == e_var)
            for vid in valid_v:
                veh = idx['vehicles'][vid]
                for tid in ct:
                    if not is_vehicle_tool_task_compatible(veh, idx['tools'][tid], task):
                        model.Add(assign_v[(jid, vid)] + assign_t[(jid, tid)] <= 1)

    for task in tasks:
        jid = task['id']
        for pred in task['predecessors']:
            pid = pred['task_id']
            lag_int = _scale_up(pred['lag_s'], scale)
            model.AddImplication(exec_var[jid], exec_var[pid])
            model.Add(t_load_s[jid] >= t_unload_e[pid] + lag_int).OnlyEnforceIf(exec_var[jid])

    # ---- 2. Tool chains & location-aggregated Relay nodes R(h, w) ----
    t_arc: dict[tuple[str, str, str], Any] = {}
    relay_keys: list[tuple[str, str]] = []
    relay_active: dict[tuple[str, str], Any] = {}
    relay_assign_v: dict[tuple[str, str, str], Any] = {}
    relay_t_start: dict[tuple[str, str], Any] = {}
    relay_t_end: dict[tuple[str, str], Any] = {}
    relay_src_arc: dict[tuple[str, str, str], Any] = {}
    relay_loc_var: dict[tuple[str, str, str], Any] = {}  # (tid, w_key, src_loc) -> BoolVar
    relay_locs_for: dict[tuple[str, str], list[str]] = {}
    co_travel_arc: dict[tuple[str, str, str, str], Any] = {}
    relay_path_var: dict[tuple[str, str, str, str, str], Any] = {}  # (tid, src_loc, w_key, vid, path_id) -> BoolVar

    tool_node_tasks: dict[str, list[str]] = {}
    for tool in tools:
        tid = tool['id']
        compat_tasks = [jid for jid in task_ids if (jid, tid) in assign_t]
        tool_node_tasks[tid] = compat_tasks
        t_used = model.NewBoolVar(f't_used_{tid}')

        nodes = ['__DEPOT__'] + compat_tasks
        node_idx = {n: i for i, n in enumerate(nodes)}
        circuit_arcs = []

        depot_self = model.NewBoolVar(f't_self_{tid}')
        model.Add(depot_self + t_used == 1)
        circuit_arcs.append((0, 0, depot_self))

        for jid in compat_tasks:
            not_used_j = model.NewBoolVar(f't_skip_{tid}_{jid}')
            model.Add(not_used_j + assign_t[(jid, tid)] == 1)
            circuit_arcs.append((node_idx[jid], node_idx[jid], not_used_j))

        for u in nodes:
            for w in nodes:
                if u == w:
                    continue
                u_key = '__START__' if u == '__DEPOT__' else u
                w_key = '__END__' if w == '__DEPOT__' else w
                arc = model.NewBoolVar(f'tarc_{tid}_{u_key}_{w_key}')
                t_arc[(tid, u_key, w_key)] = arc
                circuit_arcs.append((node_idx[u], node_idx[w], arc))

        model.AddCircuit(circuit_arcs)

        dest_keys = list(compat_tasks) + (['__END__'] if tool['terminal_policy'] == 'return_loc' else [])
        for w_key in dest_keys:
            rkey = (tid, w_key)
            relay_keys.append(rkey)
            ra = model.NewBoolVar(f'r_act_{tid}_{w_key}')
            relay_active[rkey] = ra
            relay_t_start[rkey] = model.NewIntVar(0, horizon_int, f'r_ts_{tid}_{w_key}')
            relay_t_end[rkey] = model.NewIntVar(0, horizon_int, f'r_te_{tid}_{w_key}')
            rv_vars = []
            for vid in tool['compatible_vehicle_ids']:
                rv = model.NewBoolVar(f'r_av_{tid}_{w_key}_{vid}')
                relay_assign_v[(tid, w_key, vid)] = rv
                rv_vars.append(rv)
            model.Add(sum(rv_vars) == ra)

    # ---- 3. Vehicle circuits ----
    v_arc: dict[tuple[str, str, str], Any] = {}
    v_used_var: dict[str, Any] = {}
    v_move_path_var: dict[tuple[str, str, str, str, str], Any] = {}

    def _node_end_loc(node: str, vid: str) -> str | None:
        if node == '__START__':
            return idx['vehicles'][vid]['init_loc_id']
        if node.startswith('T:'):
            return idx['tasks'][node[2:]]['dest_id']
        if node.startswith('R:'):
            _, tid, w_key = node.split(':', 2)
            return idx['tools'][tid]['return_loc_id'] if w_key == '__END__' else idx['tasks'][w_key]['orig_id']
        return None

    def _node_start_loc(node: str, vid: str) -> str | None:
        if node == '__END__':
            veh = idx['vehicles'][vid]
            return veh['return_loc_id'] if veh['terminal_policy'] == 'return_loc' else None
        if node.startswith('T:'):
            return idx['tasks'][node[2:]]['orig_id']
        return None

    def _node_end_time(node: str, vid: str) -> Any:
        if node == '__START__':
            return _scale_up(idx['vehicles'][vid]['init_avail_s'], scale)
        if node.startswith('T:'):
            return t_unload_e[node[2:]]
        if node.startswith('R:'):
            _, tid, w_key = node.split(':', 2)
            return relay_t_end[(tid, w_key)]
        return 0

    def _node_start_time(node: str, vid: str) -> Any:
        if node.startswith('T:'):
            return t_load_s[node[2:]]
        if node.startswith('R:'):
            _, tid, w_key = node.split(':', 2)
            return relay_t_start[(tid, w_key)]
        return None

    def _tool_end_loc(tid: str, u_key: str) -> str:
        return idx['tools'][tid]['init_loc_id'] if u_key == '__START__' else idx['tasks'][u_key]['dest_id']

    def _tool_start_loc(tid: str, w_key: str) -> str:
        return idx['tools'][tid]['return_loc_id'] if w_key == '__END__' else idx['tasks'][w_key]['orig_id']

    def _tool_end_time(tid: str, u_key: str) -> Any:
        return _scale_up(idx['tools'][tid]['init_avail_s'], scale) if u_key == '__START__' else t_unload_e[u_key]

    def _tool_start_time(tid: str, w_key: str) -> Any:
        return None if w_key == '__END__' else t_load_s[w_key]

    veh_nodes_map: dict[str, list[str]] = {}
    for veh in vehicles:
        vid = veh['id']
        v_used = model.NewBoolVar(f'v_used_{vid}')
        v_used_var[vid] = v_used

        v_task_nodes = [f'T:{jid}' for jid in task_ids if (jid, vid) in assign_v]
        v_relay_nodes = [f'R:{tid}:{w_key}' for (tid, w_key) in relay_keys if (tid, w_key, vid) in relay_assign_v]
        nodes = ['__DEPOT__'] + v_task_nodes + v_relay_nodes
        veh_nodes_map[vid] = nodes
        nidx = {n: i for i, n in enumerate(nodes)}
        circuit_arcs = []

        v_self = model.NewBoolVar(f'v_self_{vid}')
        model.Add(v_self + v_used == 1)
        circuit_arcs.append((0, 0, v_self))

        for jid in task_ids:
            if (jid, vid) in assign_v:
                skip = model.NewBoolVar(f'v_skip_{vid}_T_{jid}')
                model.Add(skip + assign_v[(jid, vid)] == 1)
                circuit_arcs.append((nidx[f'T:{jid}'], nidx[f'T:{jid}'], skip))

        for (tid, w_key) in relay_keys:
            if (tid, w_key, vid) in relay_assign_v:
                skip = model.NewBoolVar(f'v_skip_{vid}_R_{tid}_{w_key}')
                model.Add(skip + relay_assign_v[(tid, w_key, vid)] == 1)
                circuit_arcs.append((nidx[f'R:{tid}:{w_key}'], nidx[f'R:{tid}:{w_key}'], skip))

        for u in nodes:
            for w in nodes:
                if u == w:
                    continue
                u_key = '__START__' if u == '__DEPOT__' else u
                w_key = '__END__' if w == '__DEPOT__' else w
                arc = model.NewBoolVar(f'varc_{vid}_{u_key}_{w_key}')
                v_arc[(vid, u_key, w_key)] = arc
                circuit_arcs.append((nidx[u], nidx[w], arc))

        model.AddCircuit(circuit_arcs)

    # ---- 4. Link tool transitions (Case 1 in-place, Case 2 co-travel, Case 3 location-aggregated relay) ----
    varc_cotravel_list: dict[tuple[str, str, str], list[tuple[str, Any]]] = {}

    for tool in tools:
        tid = tool['id']
        compat_tasks = tool_node_tasks[tid]
        src_keys = ['__START__'] + compat_tasks
        dest_keys = list(compat_tasks) + (['__END__'] if tool['terminal_policy'] == 'return_loc' else [])

        for w_key in dest_keys:
            w_loc = _tool_start_loc(tid, w_key)
            rkey = (tid, w_key)
            rsrc_by_loc: dict[str, list[Any]] = {}

            for u_key in src_keys:
                if u_key == w_key or (u_key == '__START__' and w_key == '__END__'):
                    continue
                ta = t_arc.get((tid, u_key, w_key))
                if ta is None:
                    continue
                u_loc = _tool_end_loc(tid, u_key)

                if u_loc == w_loc:
                    if w_key != '__END__':
                        model.Add(_tool_start_time(tid, w_key) >= _tool_end_time(tid, u_key)).OnlyEnforceIf(ta)
                    continue

                co_vars: list[Any] = []
                u_vnode = '__START__' if u_key == '__START__' else f'T:{u_key}'
                w_vnode = '__END__' if w_key == '__END__' else f'T:{w_key}'
                for vid in tool['compatible_vehicle_ids']:
                    veh = idx['vehicles'][vid]
                    if u_key == '__START__' and veh['init_loc_id'] != u_loc:
                        continue
                    if w_key == '__END__' and (veh['terminal_policy'] != 'return_loc' or veh['return_loc_id'] != w_loc):
                        continue
                    va = v_arc.get((vid, u_vnode, w_vnode))
                    if va is None:
                        continue
                    if not _choose_best_path_for_leg(idx, vid, u_loc, w_loc, 'empty_with_tool'):
                        continue
                    ct_var = model.NewBoolVar(f'cotrav_{tid}_{u_key}_{w_key}_{vid}')
                    co_travel_arc[(tid, u_key, w_key, vid)] = ct_var
                    model.AddImplication(ct_var, ta)
                    model.AddImplication(ct_var, va)
                    co_vars.append(ct_var)
                    varc_cotravel_list.setdefault((vid, u_vnode, w_vnode), []).append((tid, ct_var))

                rs_var = model.NewBoolVar(f'rsrc_{tid}_{u_key}_{w_key}')
                relay_src_arc[(tid, u_key, w_key)] = rs_var
                model.AddImplication(rs_var, ta)
                model.AddImplication(rs_var, relay_active[rkey])
                model.Add(sum(co_vars) + rs_var == ta)
                model.Add(relay_t_start[rkey] >= _tool_end_time(tid, u_key)).OnlyEnforceIf(rs_var)
                rsrc_by_loc.setdefault(u_loc, []).append(rs_var)

            if w_key != '__END__':
                model.Add(_tool_start_time(tid, w_key) >= relay_t_end[rkey]).OnlyEnforceIf(relay_active[rkey])

            # Aggregate relay sources by u_loc (O(|L|) instead of O(N_tasks))
            loc_vars_list = []
            relay_locs_for[rkey] = sorted(rsrc_by_loc.keys())
            for u_loc in relay_locs_for[rkey]:
                lvar = model.NewBoolVar(f'rloc_{tid}_{w_key}_{u_loc}')
                model.Add(lvar == sum(rsrc_by_loc[u_loc]))
                relay_loc_var[(tid, w_key, u_loc)] = lvar
                loc_vars_list.append(lvar)

                for vid in tool['compatible_vehicle_ids']:
                    veh = idx['vehicles'][vid]
                    if veh['compatible_tool_types'] is not None and tool['type_id'] not in veh['compatible_tool_types']:
                        continue
                    if veh['includes_tool_tare'] and tool['tare_kg'] > veh['capacity_kg'] + 1e-9:
                        continue
                    u_loc_obj = idx['locations'][u_loc]
                    w_loc_obj = idx['locations'][w_loc]
                    if (u_loc_obj['allowed_vehicle_ids'] is not None and vid not in u_loc_obj['allowed_vehicle_ids']) or (
                        w_loc_obj['allowed_vehicle_ids'] is not None and vid not in w_loc_obj['allowed_vehicle_ids']
                    ):
                        continue
                    rv = relay_assign_v[(tid, w_key, vid)]
                    both = model.NewBoolVar(f'rboth_{tid}_{u_loc}_{w_key}_{vid}')
                    model.AddBoolAnd([lvar, rv]).OnlyEnforceIf(both)
                    model.AddBoolOr([lvar.Not(), rv.Not()]).OnlyEnforceIf(both.Not())
                    ewt_paths = _choose_best_path_for_leg(idx, vid, u_loc, w_loc, 'empty_with_tool')
                    if not ewt_paths:
                        model.Add(both == 0)
                        continue
                    if _is_simple_single_path(ewt_paths, veh_full_shift[vid]):
                        p = ewt_paths[0]
                        trav_int = _scale_up(p['travel_s'], scale)
                        d_int = int(round(float(p['distance_m']) * dist_scale))
                        model.Add(relay_t_end[rkey] == relay_t_start[rkey] + trav_int).OnlyEnforceIf(both)
                        total_dist_terms.append(d_int * both)
                        empty_dist_terms.append(d_int * both)
                        total_travel_terms.append(trav_int * both)
                    else:
                        p_vars = []
                        for p in ewt_paths:
                            pv = model.NewBoolVar(f'rp_{tid}_{u_loc}_{w_key}_{vid}_{p["path_id"]}')
                            relay_path_var[(tid, u_loc, w_key, vid, p['path_id'])] = pv
                            p_vars.append(pv)
                            dep_ivs = _valid_departure_intervals_int(p, veh['shift_windows'], scale, horizon_int)
                            if dep_ivs:
                                model.AddLinearExpressionInDomain(relay_t_start[rkey], cp_model.Domain.FromIntervals(dep_ivs)).OnlyEnforceIf(pv)
                                trav_int = _scale_up(p['travel_s'], scale)
                                d_int = int(round(float(p['distance_m']) * dist_scale))
                                model.Add(relay_t_end[rkey] == relay_t_start[rkey] + trav_int).OnlyEnforceIf(pv)
                                total_dist_terms.append(d_int * pv)
                                empty_dist_terms.append(d_int * pv)
                                total_travel_terms.append(trav_int * pv)
                            else:
                                model.Add(pv == 0)
                        model.Add(sum(p_vars) == both)

            model.Add(relay_active[rkey] == sum(loc_vars_list))

    # ---- 5. Vehicle inter-node transition timing, paths & closures ----
    for veh in vehicles:
        vid = veh['id']
        full_shift = veh_full_shift[vid]
        nodes = veh_nodes_map[vid]
        for u in nodes:
            for w in nodes:
                if u == w:
                    continue
                u_key = '__START__' if u == '__DEPOT__' else u
                w_key = '__END__' if w == '__DEPOT__' else w
                va = v_arc[(vid, u_key, w_key)]

                if w_key == '__END__' and veh['terminal_policy'] == 'open':
                    continue

                u_loc = _node_end_loc(u_key, vid)
                u_t = _node_end_time(u_key, vid)

                # Case A: w_key is relay node R:r_tid:r_wkey -> iterate over aggregated target_loc (O(|L|))!
                if w_key.startswith('R:'):
                    _, r_tid, r_wkey = w_key.split(':', 2)
                    r_t = relay_t_start[(r_tid, r_wkey)]
                    for target_loc in relay_locs_for.get((r_tid, r_wkey), []):
                        lvar = relay_loc_var[(r_tid, r_wkey, target_loc)]
                        cond = model.NewBoolVar(f'v2r_{vid}_{u_key}_{r_tid}_{r_wkey}_{target_loc}')
                        model.AddBoolAnd([va, lvar]).OnlyEnforceIf(cond)
                        model.AddBoolOr([va.Not(), lvar.Not()]).OnlyEnforceIf(cond.Not())
                        if u_loc == target_loc:
                            model.Add(r_t >= u_t).OnlyEnforceIf(cond)
                        else:
                            epaths = _choose_best_path_for_leg(idx, vid, u_loc, target_loc, 'empty')
                            if not epaths:
                                model.Add(cond == 0)
                            elif _is_simple_single_path(epaths, full_shift):
                                p = epaths[0]
                                trav_int = _scale_up(p['travel_s'], scale)
                                d_int = int(round(float(p['distance_m']) * dist_scale))
                                model.Add(r_t >= u_t + trav_int).OnlyEnforceIf(cond)
                                total_dist_terms.append(d_int * cond)
                                empty_dist_terms.append(d_int * cond)
                                total_travel_terms.append(trav_int * cond)
                            else:
                                dep_var = model.NewIntVar(0, horizon_int, f'vdep_{vid}_{u_key}_{r_tid}_{r_wkey}_{target_loc}')
                                p_vars = []
                                for p in epaths:
                                    pv = model.NewBoolVar(f'vp_{vid}_{u_key}_{w_key}_{target_loc}_{p["path_id"]}')
                                    v_move_path_var[(vid, u_key, f'{w_key}@{target_loc}', 'empty', p['path_id'])] = pv
                                    p_vars.append(pv)
                                    dep_ivs = _valid_departure_intervals_int(p, veh['shift_windows'], scale, horizon_int)
                                    if dep_ivs:
                                        model.AddLinearExpressionInDomain(dep_var, cp_model.Domain.FromIntervals(dep_ivs)).OnlyEnforceIf(pv)
                                        trav_int = _scale_up(p['travel_s'], scale)
                                        d_int = int(round(float(p['distance_m']) * dist_scale))
                                        model.Add(dep_var >= u_t).OnlyEnforceIf(pv)
                                        model.Add(r_t >= dep_var + trav_int).OnlyEnforceIf(pv)
                                        total_dist_terms.append(d_int * pv)
                                        empty_dist_terms.append(d_int * pv)
                                        total_travel_terms.append(trav_int * pv)
                                    else:
                                        model.Add(pv == 0)
                                model.Add(sum(p_vars) == cond)
                    continue

                # Case B: w_key is T:jid or __END__ (with return_loc)
                w_loc = _node_start_loc(w_key, vid)
                w_t = _node_start_time(w_key, vid)

                if u_loc == w_loc:
                    if w_t is not None:
                        model.Add(w_t >= u_t).OnlyEnforceIf(va)
                    continue

                ct_entries = varc_cotravel_list.get((vid, u_key, w_key), [])
                if ct_entries:
                    model.Add(sum(cv for _, cv in ct_entries) <= va)
                    is_cotrav = model.NewBoolVar(f'isct_{vid}_{u_key}_{w_key}')
                    model.Add(is_cotrav == sum(cv for _, cv in ct_entries))
                    is_empty_only = model.NewBoolVar(f'isem_{vid}_{u_key}_{w_key}')
                    model.Add(is_cotrav + is_empty_only == va)
                else:
                    is_cotrav = None
                    is_empty_only = va

                epaths = _choose_best_path_for_leg(idx, vid, u_loc, w_loc, 'empty')
                if not epaths:
                    model.Add(is_empty_only == 0)
                elif _is_simple_single_path(epaths, full_shift):
                    p = epaths[0]
                    trav_int = _scale_up(p['travel_s'], scale)
                    d_int = int(round(float(p['distance_m']) * dist_scale))
                    if w_t is not None:
                        model.Add(w_t >= u_t + trav_int).OnlyEnforceIf(is_empty_only)
                    total_dist_terms.append(d_int * is_empty_only)
                    empty_dist_terms.append(d_int * is_empty_only)
                    total_travel_terms.append(trav_int * is_empty_only)
                else:
                    dep_var = model.NewIntVar(0, horizon_int, f'vdep_{vid}_{u_key}_{w_key}_e')
                    p_vars = []
                    for p in epaths:
                        pv = model.NewBoolVar(f'vp_{vid}_{u_key}_{w_key}_empty_{p["path_id"]}')
                        v_move_path_var[(vid, u_key, w_key, 'empty', p['path_id'])] = pv
                        p_vars.append(pv)
                        dep_ivs = _valid_departure_intervals_int(p, veh['shift_windows'], scale, horizon_int)
                        if dep_ivs:
                            model.AddLinearExpressionInDomain(dep_var, cp_model.Domain.FromIntervals(dep_ivs)).OnlyEnforceIf(pv)
                            trav_int = _scale_up(p['travel_s'], scale)
                            d_int = int(round(float(p['distance_m']) * dist_scale))
                            model.Add(dep_var >= u_t).OnlyEnforceIf(pv)
                            if w_t is not None:
                                model.Add(w_t >= dep_var + trav_int).OnlyEnforceIf(pv)
                            total_dist_terms.append(d_int * pv)
                            empty_dist_terms.append(d_int * pv)
                            total_travel_terms.append(trav_int * pv)
                        else:
                            model.Add(pv == 0)
                    model.Add(sum(p_vars) == is_empty_only)

                if is_cotrav is not None:
                    ewt_paths = _choose_best_path_for_leg(idx, vid, u_loc, w_loc, 'empty_with_tool')
                    if not ewt_paths:
                        model.Add(is_cotrav == 0)
                    elif _is_simple_single_path(ewt_paths, full_shift):
                        p = ewt_paths[0]
                        trav_int = _scale_up(p['travel_s'], scale)
                        d_int = int(round(float(p['distance_m']) * dist_scale))
                        if w_t is not None:
                            model.Add(w_t >= u_t + trav_int).OnlyEnforceIf(is_cotrav)
                            for ct_tid, ct_var in ct_entries:
                                ct_u = '__START__' if u_key == '__START__' else u_key[2:]
                                model.Add(w_t >= _tool_end_time(ct_tid, ct_u) + trav_int).OnlyEnforceIf(ct_var)
                        total_dist_terms.append(d_int * is_cotrav)
                        empty_dist_terms.append(d_int * is_cotrav)
                        total_travel_terms.append(trav_int * is_cotrav)
                    else:
                        dep_var = model.NewIntVar(0, horizon_int, f'vdep_{vid}_{u_key}_{w_key}_t')
                        p_vars = []
                        for p in ewt_paths:
                            pv = model.NewBoolVar(f'vp_{vid}_{u_key}_{w_key}_ewt_{p["path_id"]}')
                            v_move_path_var[(vid, u_key, w_key, 'empty_with_tool', p['path_id'])] = pv
                            p_vars.append(pv)
                            dep_ivs = _valid_departure_intervals_int(p, veh['shift_windows'], scale, horizon_int)
                            if dep_ivs:
                                model.AddLinearExpressionInDomain(dep_var, cp_model.Domain.FromIntervals(dep_ivs)).OnlyEnforceIf(pv)
                                trav_int = _scale_up(p['travel_s'], scale)
                                d_int = int(round(float(p['distance_m']) * dist_scale))
                                model.Add(dep_var >= u_t).OnlyEnforceIf(pv)
                                if w_t is not None:
                                    model.Add(w_t >= dep_var + trav_int).OnlyEnforceIf(pv)
                                total_dist_terms.append(d_int * pv)
                                empty_dist_terms.append(d_int * pv)
                                total_travel_terms.append(trav_int * pv)
                            else:
                                model.Add(pv == 0)
                        model.Add(sum(p_vars) == is_cotrav)
                        for ct_tid, ct_var in ct_entries:
                            ct_u = '__START__' if u_key == '__START__' else u_key[2:]
                            model.Add(dep_var >= _tool_end_time(ct_tid, ct_u)).OnlyEnforceIf(ct_var)

    # ---- 6. Warm-start hints from greedy_baseline ----
    if greedy_res and greedy_res.get('status') == 'FEASIBLE':
        g_events = greedy_res.get('task_events', {})
        for jid, task in idx['tasks'].items():
            if jid in g_events:
                ev = g_events[jid]
                if not task['mandatory']:
                    model.AddHint(exec_var[jid], 1)
                if (jid, ev['vehicle_id']) in assign_v:
                    model.AddHint(assign_v[(jid, ev['vehicle_id'])], 1)
                if ev['tool_id'] is not None and (jid, ev['tool_id']) in assign_t:
                    model.AddHint(assign_t[(jid, ev['tool_id'])], 1)
                model.AddHint(t_load_s[jid], _scale_up(ev['t_load_start'], scale))
                model.AddHint(t_unload_e[jid], _scale_up(ev['t_unload_end'], scale))
            elif not task['mandatory']:
                model.AddHint(exec_var[jid], 0)

    # ---- 7. Objective expressions & lexicographic solving ----
    makespan_var = model.NewIntVar(0, horizon_int, 'makespan_unload_end')
    eff_ue_vars: list[Any] = [model.NewConstant(0)]
    for jid in task_ids:
        if idx['tasks'][jid]['mandatory']:
            eff_ue_vars.append(t_unload_e[jid])
        else:
            ev = model.NewIntVar(0, horizon_int, f'eff_ue_{jid}')
            model.Add(ev == t_unload_e[jid]).OnlyEnforceIf(exec_var[jid])
            model.Add(ev == 0).OnlyEnforceIf(exec_var[jid].Not())
            eff_ue_vars.append(ev)
    model.AddMaxEquality(makespan_var, eff_ue_vars)

    weight_scale = 1000
    exact_dist = all(abs(float(r['distance_m']) * dist_scale - round(float(r['distance_m']) * dist_scale)) <= 1e-9 for r in snapshot['routing'])
    exact_weight = all(abs(float(t['priority_weight']) * weight_scale - round(float(t['priority_weight']) * weight_scale)) <= 1e-9 for t in tasks if not t['mandatory'])

    opt_weight_expr = sum(
        int(round(float(t['priority_weight']) * weight_scale)) * exec_var[t['id']]
        for t in tasks if not t['mandatory']
    )
    total_dist_expr = sum(total_dist_terms) if total_dist_terms else 0
    empty_dist_expr = sum(empty_dist_terms) if empty_dist_terms else 0
    total_travel_expr = sum(total_travel_terms) if total_travel_terms else 0
    used_veh_expr = sum(v_used_var.values()) if v_used_var else 0

    metric_expr_map = {
        'max_optional_weight': (opt_weight_expr, weight_scale, exact_weight),
        'makespan_unload_end': (makespan_var, scale, exact_int),
        'total_distance_m': (total_dist_expr, dist_scale, exact_dist),
        'empty_distance_m': (empty_dist_expr, dist_scale, exact_dist),
        'total_travel_s': (total_travel_expr, scale, exact_int),
        'used_vehicles': (used_veh_expr, 1, True),
    }

    build_s = time.perf_counter() - build_start
    solve_start = time.perf_counter()
    log_lines.append(f'[cpsat] model built in {build_s:.4f}s (tasks={len(tasks)}, vehicles={len(vehicles)}, tools={len(tools)})')

    objectives = snapshot.get('objectives', [])
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = int(opts.get('num_workers', 1))
    solver.parameters.interleave_search = bool(solver.parameters.num_search_workers > 1 and opts.get('interleave_search', True))
    opts['interleave_search'] = bool(solver.parameters.interleave_search)
    solver.parameters.random_seed = int(opts.get('seed', 0))

    layer_reports: list[dict[str, Any]] = []
    last_status = None
    all_layers_optimal = True
    all_layers_exact = exact_int
    has_feasible = False
    best_snapshot_values: dict[str, Any] | None = None

    def _capture_solution() -> dict[str, Any]:
        return {
            'exec': {jid: solver.Value(exec_var[jid]) for jid in task_ids},
            'assign_v': {k: solver.Value(v) for k, v in assign_v.items()},
            'assign_t': {k: solver.Value(v) for k, v in assign_t.items()},
            'loaded_path': {k: solver.Value(v) for k, v in loaded_path_var.items()},
            'v_arc': {k: solver.Value(v) for k, v in v_arc.items()},
            't_arc': {k: solver.Value(v) for k, v in t_arc.items()},
            'co_travel': {k: solver.Value(v) for k, v in co_travel_arc.items()},
            'relay_src': {k: solver.Value(v) for k, v in relay_src_arc.items()},
            'relay_assign_v': {k: solver.Value(v) for k, v in relay_assign_v.items()},
            'relay_path': {k: solver.Value(v) for k, v in relay_path_var.items()},
            'v_move_path': {k: solver.Value(v) for k, v in v_move_path_var.items()},
            't_load_s': {jid: solver.Value(t_load_s[jid]) for jid in task_ids},
            't_depart': {jid: solver.Value(t_depart[jid]) for jid in task_ids},
            't_arrive': {jid: solver.Value(t_arrive[jid]) for jid in task_ids},
            't_unload_s': {jid: solver.Value(t_unload_s[jid]) for jid in task_ids},
            't_unload_e': {jid: solver.Value(t_unload_e[jid]) for jid in task_ids},
            'relay_t_start': {k: solver.Value(v) for k, v in relay_t_start.items()},
            'relay_t_end': {k: solver.Value(v) for k, v in relay_t_end.items()},
        }

    if not objectives:
        rem = max(0.05, deadline - time.perf_counter())
        solver.parameters.max_time_in_seconds = rem
        st = solver.Solve(model)
        last_status = st
        log_lines.append(f'[cpsat] feasibility solve -> {solver.StatusName(st)} ({solver.WallTime():.4f}s)')
        if st in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            has_feasible = True
            best_snapshot_values = _capture_solution()
    else:
        for layer_idx, obj_cfg in enumerate(objectives):
            rem = deadline - time.perf_counter()
            if rem <= 0.02:
                all_layers_optimal = False
                layer_reports.append({
                    'layer': layer_idx,
                    'metric': obj_cfg['metric'],
                    'sense': obj_cfg['sense'],
                    'status': 'TIME_LIMIT',
                    'optimality_proven': False,
                })
                break
            solver.parameters.max_time_in_seconds = rem
            expr, mscale, metric_exact = metric_expr_map[obj_cfg['metric']]
            if not metric_exact:
                all_layers_exact = False
            if obj_cfg['sense'] == 'max':
                model.Maximize(expr)
            else:
                model.Minimize(expr)
            st = solver.Solve(model)
            last_status = st
            log_lines.append(
                f'[cpsat] layer {layer_idx} ({obj_cfg["sense"]} {obj_cfg["metric"]}) -> '
                f'{solver.StatusName(st)} ({solver.WallTime():.4f}s)'
            )
            if st in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                has_feasible = True
                best_snapshot_values = _capture_solution()
                obj_val_int = int(round(solver.ObjectiveValue()))
                bound_val = solver.BestObjectiveBound() / mscale
                layer_opt = (st == cp_model.OPTIMAL) and all_layers_optimal
                if st != cp_model.OPTIMAL:
                    all_layers_optimal = False
                layer_reports.append({
                    'layer': layer_idx,
                    'metric': obj_cfg['metric'],
                    'sense': obj_cfg['sense'],
                    'feasible_value': obj_val_int / mscale,
                    'best_bound': bound_val,
                    'optimality_proven': layer_opt and exact_int and all_layers_exact,
                    'metric_exact_integerization': metric_exact,
                    'cumulative_exact_integerization': all_layers_exact,
                    'scale': mscale,
                })
                if obj_cfg['sense'] == 'max':
                    model.Add(expr >= obj_val_int)
                else:
                    model.Add(expr <= obj_val_int)
            else:
                all_layers_optimal = False
                layer_reports.append({
                    'layer': layer_idx,
                    'metric': obj_cfg['metric'],
                    'sense': obj_cfg['sense'],
                    'status': solver.StatusName(st),
                    'optimality_proven': False,
                })
                break

    solve_s = time.perf_counter() - solve_start
    diag_info = {
        'build_s': round(build_s, 6),
        'solve_s': round(solve_s, 6),
        'greedy_status': greedy_res.get('status') if greedy_res else None,
        'greedy_elapsed_s': round(greedy_res.get('elapsed_s', 0.0), 6) if greedy_res else None,
    }

    scope = {
        'model': 'cpsat_c1_c5_unit_load',
        'scale': scale,
        'exact_integerization': exact_int,
        'exact_time': exact_int,
        'exact_distance': exact_dist,
        'exact_weight': exact_weight,
        'all_objectives_exact': all_layers_exact,
        'exact_model': exact_int and all_layers_exact,
        'candidate_paths_pruned': False,
        'unknowns_unused': has_feasible and blockers['has_unknowns'],
        'greedy_hint_used': bool(greedy_res and greedy_res.get('status') == 'FEASIBLE'),
    }

    if not has_feasible or best_snapshot_values is None:
        if last_status == cp_model.INFEASIBLE:
            if blockers['has_unknowns']:
                status_out = 'UNKNOWN_DEPENDENT'
            elif exact_int:
                status_out = 'GLOBAL_MODEL_INFEASIBLE'
            else:
                status_out = 'SUBSPACE_INFEASIBLE'
        elif greedy_res and greedy_res.get('status') == 'FEASIBLE' and greedy_res.get('independent_validation', {}).get('valid'):
            # Retain independently audited greedy incumbent on CP-SAT budget exhaustion
            g_actions = greedy_res['actions']
            g_val, g_events, g_obj = audit(snapshot, g_actions)
            if g_val['valid']:
                scope['incumbent_source'] = 'greedy_baseline_fallback'
                scope['cpsat_timed_out'] = True
                return _build_base_result(
                    snapshot,
                    run_id,
                    'FEASIBLE',
                    started,
                    opts,
                    scope=scope,
                    actions=g_actions,
                    task_events=g_events,
                    objective=g_obj,
                    layer_reports=layer_reports,
                    validation=g_val,
                    unknown_blockers=blockers if blockers['has_unknowns'] else None,
                    diagnostics=diag_info,
                )
            status_out = 'NO_SOLUTION_WITHIN_BUDGET'
        else:
            status_out = 'NO_SOLUTION_WITHIN_BUDGET'
        return _build_base_result(
            snapshot,
            run_id,
            status_out,
            started,
            opts,
            scope=scope,
            layer_reports=layer_reports,
            unknown_blockers=blockers if blockers['has_unknowns'] else None,
            validation={'valid': False, 'violations': [f'CP-SAT status: {solver.StatusName(last_status) if last_status is not None else "TIMEOUT"}'], 'tolerance': 1e-7},
            diagnostics=diag_info,
        )

    # ---- 8. Reconstruct float64 action ledger & independently audit ----
    actions = _reconstruct_actions_float64(snapshot, idx, best_snapshot_values, scale)
    val_report, recon_events, recon_obj = audit(snapshot, actions)
    if not val_report['valid']:
        diag_info['reason'] = 'Independent float64 audit rejected CP-SAT output'
        return _build_base_result(
            snapshot,
            run_id,
            'SOLVER_OUTPUT_INVALID',
            started,
            opts,
            scope=scope,
            actions=actions,
            task_events=recon_events,
            objective=recon_obj,
            layer_reports=layer_reports,
            validation=val_report,
            diagnostics=diag_info,
        )

    if not objectives:
        final_status = 'FEASIBLE'
    elif all_layers_optimal and all_layers_exact:
        final_status = 'PROVEN_OPTIMAL'
    else:
        final_status = 'FEASIBLE'

    return _build_base_result(
        snapshot,
        run_id,
        final_status,
        started,
        opts,
        scope=scope,
        actions=actions,
        task_events=recon_events,
        objective=recon_obj,
        layer_reports=layer_reports,
        validation=val_report,
        unknown_blockers=blockers if blockers['has_unknowns'] else None,
        diagnostics=diag_info,
    )


def _reconstruct_actions_float64(
    snapshot: dict[str, Any],
    idx: dict[str, Any],
    sol: dict[str, Any],
    scale: int,
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    counter = 0

    def add_act(
        kind: str,
        vid: str,
        f_loc: str,
        t_loc: str,
        t_s: float,
        t_e: float,
        *,
        tid: str | None = None,
        jid: str | None = None,
        pid: str | None = None,
        dist: float = 0.0,
    ) -> None:
        nonlocal counter
        counter += 1
        actions.append({
            'action_id': f'A{counter:04d}',
            'kind': kind,
            'task_id': jid,
            'vehicle_id': vid,
            'tool_id': tid,
            'from_loc_id': f_loc,
            'to_loc_id': t_loc,
            'path_id': pid,
            't_start': float(t_s),
            't_end': float(t_e),
            'distance_m': float(dist),
        })

    cotrav_tool_on_varc: dict[tuple[str, str, str], str] = {}
    for (tid, u_key, w_key, vid), val in sol['co_travel'].items():
        if val == 1:
            u_vn = '__START__' if u_key == '__START__' else f'T:{u_key}'
            w_vn = '__END__' if w_key == '__END__' else f'T:{w_key}'
            cotrav_tool_on_varc[(vid, u_vn, w_vn)] = tid

    relay_src_for: dict[tuple[str, str], str] = {}
    for (tid, u_key, w_key), val in sol['relay_src'].items():
        if val == 1:
            relay_src_for[(tid, w_key)] = u_key

    task_tool: dict[str, str | None] = {t['id']: None for t in snapshot['tasks']}
    for (jid, tid), val in sol['assign_t'].items():
        if val == 1:
            task_tool[jid] = tid

    for veh in snapshot['vehicles']:
        vid = veh['id']
        next_node: dict[str, str] = {}
        for (v2, u_k, w_k), val in sol['v_arc'].items():
            if v2 == vid and val == 1:
                next_node[u_k] = w_k
        if '__START__' not in next_node:
            continue

        cur = '__START__'
        cur_loc = veh['init_loc_id']
        cur_t = float(veh['init_avail_s'])

        while True:
            nxt = next_node[cur]
            if nxt == '__END__':
                if veh['terminal_policy'] == 'return_loc' and cur_loc != veh['return_loc_id']:
                    ret_loc = veh['return_loc_id']
                    ct_tid = cotrav_tool_on_varc.get((vid, cur, nxt))
                    lstate = 'empty_with_tool' if ct_tid is not None else 'empty'
                    pid = _find_selected_vpath(sol['v_move_path'], idx, vid, cur, nxt, cur_loc, ret_loc, lstate)
                    p = idx['paths_by_id'][pid]
                    dep_min = cur_t
                    if ct_tid is not None:
                        ct_u = '__START__' if cur == '__START__' else cur[2:]
                        if ct_u == '__START__':
                            dep_min = max(dep_min, float(idx['tools'][ct_tid]['init_avail_s']))
                    dep = earliest_valid_departure(dep_min, p, veh['shift_windows'])
                    assert dep is not None
                    arr = dep + float(p['travel_s'])
                    add_act('return_depot', vid, cur_loc, ret_loc, dep, arr, tid=ct_tid, pid=pid, dist=p['distance_m'])
                break

            if nxt.startswith('R:'):
                _, r_tid, r_wkey = nxt.split(':', 2)
                r_ukey = relay_src_for[(r_tid, r_wkey)]
                r_src_loc = idx['tools'][r_tid]['init_loc_id'] if r_ukey == '__START__' else idx['tasks'][r_ukey]['dest_id']
                r_dst_loc = idx['tools'][r_tid]['return_loc_id'] if r_wkey == '__END__' else idx['tasks'][r_wkey]['orig_id']
                if cur_loc != r_src_loc:
                    pid = _find_selected_vpath(sol['v_move_path'], idx, vid, cur, f'{nxt}@{r_src_loc}', cur_loc, r_src_loc, 'empty')
                    p = idx['paths_by_id'][pid]
                    dep = earliest_valid_departure(cur_t, p, veh['shift_windows'])
                    assert dep is not None
                    arr = dep + float(p['travel_s'])
                    add_act('move_empty', vid, cur_loc, r_src_loc, dep, arr, pid=pid, dist=p['distance_m'])
                    cur_loc = r_src_loc
                    cur_t = arr
                r_pid = _find_selected_rpath(sol['relay_path'], idx, r_tid, r_src_loc, r_dst_loc, r_wkey, vid)
                rp = idx['paths_by_id'][r_pid]
                r_ts_int = sol['relay_t_start'][(r_tid, r_wkey)] / scale
                dep_r = earliest_valid_departure(max(cur_t, r_ts_int), rp, veh['shift_windows'])
                assert dep_r is not None
                arr_r = dep_r + float(rp['travel_s'])
                kind_r = 'return_depot' if r_wkey == '__END__' else 'move_with_empty_tool'
                add_act(kind_r, vid, r_src_loc, r_dst_loc, dep_r, arr_r, tid=r_tid, pid=r_pid, dist=rp['distance_m'])
                cur_loc = r_dst_loc
                cur_t = arr_r
                cur = nxt
                continue

            jid = nxt[2:]
            task = idx['tasks'][jid]
            orig_id = task['orig_id']
            dest_id = task['dest_id']
            tid = task_tool[jid]

            if cur_loc != orig_id:
                ct_tid = cotrav_tool_on_varc.get((vid, cur, nxt))
                lstate = 'empty_with_tool' if ct_tid is not None else 'empty'
                pid = _find_selected_vpath(sol['v_move_path'], idx, vid, cur, nxt, cur_loc, orig_id, lstate)
                p = idx['paths_by_id'][pid]
                dep_min = cur_t
                if ct_tid is not None:
                    ct_u = '__START__' if cur == '__START__' else cur[2:]
                    if ct_u == '__START__':
                        dep_min = max(dep_min, float(idx['tools'][ct_tid]['init_avail_s']))
                dep = earliest_valid_departure(dep_min, p, veh['shift_windows'])
                assert dep is not None
                arr = dep + float(p['travel_s'])
                kind_m = 'move_with_empty_tool' if ct_tid is not None else 'move_empty'
                add_act(kind_m, vid, cur_loc, orig_id, dep, arr, tid=ct_tid, pid=pid, dist=p['distance_m'])
                cur_loc = orig_id
                cur_t = arr

            t_ls = sol['t_load_s'][jid] / scale
            t_le = t_ls + float(task['load_s'])
            add_act('load', vid, orig_id, orig_id, t_ls, t_le, tid=tid, jid=jid)

            if orig_id != dest_id:
                lpid = _find_selected_lpath(sol['loaded_path'], idx, jid, vid, orig_id, dest_id)
                lp = idx['paths_by_id'][lpid]
                t_dep = sol['t_depart'][jid] / scale
                t_arr = t_dep + float(lp['travel_s'])
                add_act('move_loaded', vid, orig_id, dest_id, t_dep, t_arr, tid=tid, jid=jid, pid=lpid, dist=lp['distance_m'])
            else:
                t_arr = t_le

            t_us = sol['t_unload_s'][jid] / scale
            t_ue = t_us + float(task['unload_s'])
            add_act('unload', vid, dest_id, dest_id, t_us, t_ue, tid=tid, jid=jid)

            cur_loc = dest_id
            cur_t = t_ue
            cur = nxt

    return actions


def _find_selected_vpath(
    v_move_path: dict[tuple[str, str, str, str, str], int],
    idx: dict[str, Any],
    vid: str,
    u: str,
    w: str,
    f_loc: str,
    t_loc: str,
    lstate: str,
) -> str:
    for (v2, u2, w2, ls2, pid), val in v_move_path.items():
        if val == 1 and v2 == vid and u2 == u and w2 == w and ls2 == lstate:
            return pid
    cands = idx['confirmed_by_key'].get((vid, f_loc, t_loc, lstate), [])
    if len(cands) == 1:
        return cands[0]['path_id']
    raise RuntimeError(f'Missing selected vehicle path for {(vid, u, w, lstate)}')


def _find_selected_rpath(
    relay_path: dict[tuple[str, str, str, str, str], int],
    idx: dict[str, Any],
    tid: str,
    src_loc: str,
    dst_loc: str,
    w: str,
    vid: str,
) -> str:
    for (t2, loc2, w2, v2, pid), val in relay_path.items():
        if val == 1 and t2 == tid and loc2 == src_loc and w2 == w and v2 == vid:
            return pid
    cands = idx['confirmed_by_key'].get((vid, src_loc, dst_loc, 'empty_with_tool'), [])
    if len(cands) == 1:
        return cands[0]['path_id']
    raise RuntimeError(f'Missing selected relay path for {(tid, src_loc, w, vid)}')


def _find_selected_lpath(
    loaded_path: dict[tuple[str, str, str], int],
    idx: dict[str, Any],
    jid: str,
    vid: str,
    orig_id: str,
    dest_id: str,
) -> str:
    for (j2, v2, pid), val in loaded_path.items():
        if val == 1 and j2 == jid and v2 == vid:
            return pid
    cands = idx['confirmed_by_key'].get((vid, orig_id, dest_id, 'loaded'), [])
    if len(cands) == 1:
        return cands[0]['path_id']
    raise RuntimeError(f'Missing selected loaded path for {(jid, vid)}')
