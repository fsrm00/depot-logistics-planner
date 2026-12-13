"""Plant transport ProblemSnapshot compiler and static validator.

Implements the frozen data contract defined in:
- docs/数学讨论/物流规划系统-求解器架构与数学建模实施规范_v1.0.md
- docs/数学讨论/物流规划系统-厂内求解器测试案例与验证规范_v1.0.md

Zero ortools dependency.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from typing import Any

VERSION = '1.0.0'
MODE = 'plant_transport'

REQUIRED_UNITS = {'distance': 'm', 'time': 's', 'mass': 'kg'}
VALID_LOAD_STATES = ('empty', 'empty_with_tool', 'loaded')
VALID_TERMINAL_POLICIES = ('open', 'return_loc')
VALID_DUE_EVENTS = ('unload_end', 'load_start')
VALID_SCENARIO_KINDS = ('synthetic', 'field_sample', 'real')
VALID_OBJECTIVE_METRICS = (
    'max_optional_weight',
    'makespan_unload_end',
    'total_distance_m',
    'empty_distance_m',
    'total_travel_s',
    'used_vehicles',
)

# C1-C5 core rule codes supported in v1.0
CORE_RULES = (
    'C1.1',
    'C1.2',
    'C2.1',
    'C2.2',
    'C3.1',
    'C3.2',
    'C3.3',
    'C4.1',
    'C4.2',
    'C5.1',
    'C5.2',
)

# Explicitly unsupported v1.0 feature/rule tokens (must be rejected, never silently ignored)
UNSUPPORTED_RULE_PREFIXES = ('C6', 'C7')
UNSUPPORTED_FEATURE_FLAGS = (
    'split_batch',
    'restore_terminal_distribution',
    'soft_due',
    'tolerance_optimization',
)


class PlantProblemError(ValueError):
    """Structured error raised when a plant_transport input or snapshot is invalid."""

    def __init__(self, message: str, *, code: str = 'INPUT_INVALID', details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def ensure(condition: bool, message: str, *, code: str = 'INPUT_INVALID', details: dict[str, Any] | None = None) -> None:
    if not condition:
        raise PlantProblemError(message, code=code, details=details)


def _is_finite_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest_snapshot(payload: Any) -> str:
    return hashlib.sha256(_canonical_json(payload).encode('utf-8')).hexdigest()


def _validate_windows(windows: Any, label: str, *, allow_empty: bool = False) -> list[list[float]]:
    ensure(isinstance(windows, list), f'{label} must be a list of [start_s, end_s] windows')
    if not allow_empty:
        ensure(len(windows) > 0, f'{label} must contain at least one window')
    cleaned: list[list[float]] = []
    for idx, win in enumerate(windows):
        ensure(isinstance(win, (list, tuple)) and len(win) == 2, f'{label}[{idx}] must be a 2-element [start_s, end_s]')
        start_s, end_s = win[0], win[1]
        ensure(_is_finite_number(start_s) and _is_finite_number(end_s), f'{label}[{idx}] must contain finite numbers')
        ensure(float(start_s) <= float(end_s), f'{label}[{idx}] has start_s > end_s ({start_s} > {end_s})')
        cleaned.append([float(start_s), float(end_s)])
    cleaned.sort(key=lambda pair: (pair[0], pair[1]))
    return cleaned


def _check_predecessor_acyclic(tasks: list[dict[str, Any]]) -> None:
    adj: dict[str, list[str]] = {t['id']: [] for t in tasks}
    for task in tasks:
        for pred in task['predecessors']:
            adj[pred['task_id']].append(task['id'])
    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=visited

    def dfs(node: str) -> None:
        state[node] = 1
        for nxt in adj[node]:
            st = state.get(nxt, 0)
            if st == 1:
                raise PlantProblemError(f'Predecessor cycle detected involving task {nxt}')
            if st == 0:
                dfs(nxt)
        state[node] = 2

    for tid in adj:
        if state.get(tid, 0) == 0:
            dfs(tid)


def unsupported_rules(snapshot: dict[str, Any], supported: set[str] | tuple[str, ...] = CORE_RULES) -> list[str]:
    """Return any active_rules or feature flags requested by snapshot that are not supported."""
    supported_set = set(supported)
    bad: list[str] = []
    for rule in snapshot.get('active_rules', []):
        if rule not in supported_set:
            bad.append(str(rule))
    features = snapshot.get('features') or {}
    if isinstance(features, dict):
        for flag, enabled in features.items():
            if enabled and flag not in supported_set:
                bad.append(f'feature:{flag}')
    return sorted(set(bad))


def compile_plant_problem(raw: dict[str, Any]) -> dict[str, Any]:
    """Compile and validate a raw plant_transport specification into a frozen ProblemSnapshot."""
    ensure(isinstance(raw, dict), 'Problem specification must be a JSON object')
    mode = raw.get('mode', MODE)
    ensure(mode == MODE, f'Unsupported mode for plant compiler: {mode}')

    scenario_kind = raw.get('scenario_kind', 'synthetic')
    ensure(scenario_kind in VALID_SCENARIO_KINDS, f'Invalid scenario_kind: {scenario_kind}')

    units = raw.get('units')
    ensure(isinstance(units, dict) and units == REQUIRED_UNITS,
           f'units must explicitly equal {REQUIRED_UNITS}, got {units}')

    active_rules = raw.get('active_rules')
    if active_rules is None:
        active_rules = list(CORE_RULES)
    ensure(isinstance(active_rules, list) and all(isinstance(r, str) and r for r in active_rules),
           'active_rules must be a list of non-empty strings')

    features = raw.get('features') or {}
    ensure(isinstance(features, dict), 'features must be a dict if provided')
    for key, val in features.items():
        ensure(isinstance(key, str) and isinstance(val, bool), f'features.{key} must be a boolean')

    layout_ref = raw.get('layout_ref') or {
        'layout_id': raw.get('layout_id', 'inline'),
        'revision': 0,
        'content_hash': 'inline',
    }
    ensure(isinstance(layout_ref, dict) and 'layout_id' in layout_ref, 'layout_ref must be a dict with layout_id')

    # Horizon
    horizon_raw = raw.get('horizon') or {}
    ensure(isinstance(horizon_raw, dict), 'horizon must be a dict if provided')
    origin_s = float(horizon_raw.get('origin_s', 0.0))
    ensure(_is_finite_number(origin_s), 'horizon.origin_s must be finite')
    end_s_raw = horizon_raw.get('end_s')
    if end_s_raw is not None:
        ensure(_is_finite_number(end_s_raw) and float(end_s_raw) >= origin_s, 'horizon.end_s must be finite >= origin_s')
        end_s = float(end_s_raw)
    else:
        end_s = None

    # Locations
    raw_locations = raw.get('locations')
    ensure(isinstance(raw_locations, list) and len(raw_locations) > 0, 'locations must be a non-empty list')
    locations: list[dict[str, Any]] = []
    loc_ids: set[str] = set()
    for idx, loc in enumerate(raw_locations):
        ensure(isinstance(loc, dict), f'locations[{idx}] must be an object')
        lid = loc.get('id')
        ensure(isinstance(lid, str) and lid, f'locations[{idx}].id must be a non-empty string')
        ensure(lid not in loc_ids, f'Duplicate location id: {lid}')
        loc_ids.add(lid)
        open_windows = _validate_windows(
            loc.get('open_windows', [[origin_s, end_s if end_s is not None else 1e9]]),
            f'locations[{lid}].open_windows',
        )
        access_status = loc.get('access_status', 'confirmed')
        ensure(access_status in ('confirmed', 'pending', 'blocked'), f'Invalid access_status on {lid}: {access_status}')
        allowed_v = loc.get('allowed_vehicle_ids')
        if allowed_v is not None:
            ensure(isinstance(allowed_v, list) and all(isinstance(v, str) for v in allowed_v),
                   f'locations[{lid}].allowed_vehicle_ids must be a list of strings')
        allowed_t = loc.get('allowed_tool_types')
        if allowed_t is not None:
            ensure(isinstance(allowed_t, list) and all(isinstance(t, str) for t in allowed_t),
                   f'locations[{lid}].allowed_tool_types must be a list of strings')
        locations.append({
            'id': lid,
            'name': str(loc.get('name', lid)),
            'open_windows': open_windows,
            'access_status': access_status,
            'allowed_vehicle_ids': list(allowed_v) if allowed_v is not None else None,
            'allowed_tool_types': list(allowed_t) if allowed_t is not None else None,
        })

    # Vehicles
    raw_vehicles = raw.get('vehicles')
    ensure(isinstance(raw_vehicles, list), 'vehicles must be a list')
    vehicles: list[dict[str, Any]] = []
    veh_ids: set[str] = set()
    for idx, veh in enumerate(raw_vehicles):
        ensure(isinstance(veh, dict), f'vehicles[{idx}] must be an object')
        vid = veh.get('id')
        ensure(isinstance(vid, str) and vid, f'vehicles[{idx}].id must be a non-empty string')
        ensure(vid not in veh_ids, f'Duplicate vehicle id: {vid}')
        veh_ids.add(vid)
        init_loc = veh.get('init_loc_id')
        ensure(init_loc in loc_ids, f'vehicles[{vid}].init_loc_id unknown: {init_loc}')
        init_avail = veh.get('init_avail_s', origin_s)
        ensure(_is_finite_number(init_avail) and float(init_avail) >= origin_s,
               f'vehicles[{vid}].init_avail_s must be finite >= origin_s')
        cap_kg = veh.get('capacity_kg')
        if cap_kg is None and isinstance(veh.get('capacity'), dict):
            cap_kg = veh['capacity'].get('mass_kg')
        ensure(_is_finite_number(cap_kg) and float(cap_kg) > 0, f'vehicles[{vid}].capacity_kg must be positive finite')
        includes_tare = veh.get('includes_tool_tare', False)
        ensure(isinstance(includes_tare, bool), f'vehicles[{vid}].includes_tool_tare must be bool')
        shift_windows = _validate_windows(
            veh.get('shift_windows', [[float(init_avail), end_s if end_s is not None else 1e9]]),
            f'vehicles[{vid}].shift_windows',
        )
        tpol = veh.get('terminal_policy', 'open')
        ensure(tpol in VALID_TERMINAL_POLICIES, f'vehicles[{vid}].terminal_policy invalid: {tpol}')
        ret_loc = veh.get('return_loc_id')
        if tpol == 'return_loc':
            ensure(ret_loc in loc_ids, f'vehicles[{vid}].return_loc_id required and valid when terminal_policy=return_loc')
        else:
            ret_loc = None
        compat_tool_types = veh.get('compatible_tool_types')
        if compat_tool_types is not None:
            ensure(isinstance(compat_tool_types, list) and all(isinstance(t, str) for t in compat_tool_types),
                   f'vehicles[{vid}].compatible_tool_types must be list[str]')
        vehicles.append({
            'id': vid,
            'type_id': str(veh.get('type_id', vid)),
            'init_loc_id': init_loc,
            'init_avail_s': float(init_avail),
            'shift_windows': shift_windows,
            'capacity_kg': float(cap_kg),
            'includes_tool_tare': includes_tare,
            'terminal_policy': tpol,
            'return_loc_id': ret_loc,
            'compatible_tool_types': list(compat_tool_types) if compat_tool_types is not None else None,
        })

    # Carrier tools (optional)
    raw_tools = raw.get('carrier_tools') or []
    ensure(isinstance(raw_tools, list), 'carrier_tools must be a list')
    carrier_tools: list[dict[str, Any]] = []
    tool_ids: set[str] = set()
    for idx, tool in enumerate(raw_tools):
        ensure(isinstance(tool, dict), f'carrier_tools[{idx}] must be an object')
        tid = tool.get('id')
        ensure(isinstance(tid, str) and tid, f'carrier_tools[{idx}].id must be a non-empty string')
        ensure(tid not in tool_ids, f'Duplicate carrier_tool id: {tid}')
        tool_ids.add(tid)
        ttype = tool.get('type_id')
        ensure(isinstance(ttype, str) and ttype, f'carrier_tools[{tid}].type_id must be a non-empty string')
        init_loc = tool.get('init_loc_id')
        ensure(init_loc in loc_ids, f'carrier_tools[{tid}].init_loc_id unknown: {init_loc}')
        init_avail = tool.get('init_avail_s', origin_s)
        ensure(_is_finite_number(init_avail) and float(init_avail) >= origin_s,
               f'carrier_tools[{tid}].init_avail_s must be finite >= origin_s')
        net_cap = tool.get('net_capacity_kg')
        ensure(_is_finite_number(net_cap) and float(net_cap) > 0, f'carrier_tools[{tid}].net_capacity_kg must be > 0')
        tare_kg = tool.get('tare_kg', 0.0)
        ensure(_is_finite_number(tare_kg) and float(tare_kg) >= 0, f'carrier_tools[{tid}].tare_kg must be >= 0')
        compat_v = tool.get('compatible_vehicle_ids')
        if compat_v is None:
            compat_v = [v['id'] for v in vehicles]
        ensure(isinstance(compat_v, list) and all(isinstance(v, str) for v in compat_v),
               f'carrier_tools[{tid}].compatible_vehicle_ids must be list[str]')
        for vid in compat_v:
            ensure(vid in veh_ids, f'carrier_tools[{tid}].compatible_vehicle_ids references unknown vehicle {vid}')
        tpol = tool.get('terminal_policy', 'open')
        ensure(tpol in VALID_TERMINAL_POLICIES, f'carrier_tools[{tid}].terminal_policy invalid: {tpol}')
        ret_loc = tool.get('return_loc_id')
        if tpol == 'return_loc':
            ensure(ret_loc in loc_ids, f'carrier_tools[{tid}].return_loc_id required when terminal_policy=return_loc')
        else:
            ret_loc = None
        carrier_tools.append({
            'id': tid,
            'type_id': ttype,
            'init_loc_id': init_loc,
            'init_avail_s': float(init_avail),
            'net_capacity_kg': float(net_cap),
            'tare_kg': float(tare_kg),
            'compatible_vehicle_ids': list(compat_v),
            'terminal_policy': tpol,
            'return_loc_id': ret_loc,
        })

    # Tasks
    raw_tasks = raw.get('tasks')
    ensure(isinstance(raw_tasks, list) and len(raw_tasks) > 0, 'tasks must be a non-empty list')
    tasks: list[dict[str, Any]] = []
    task_ids: set[str] = set()
    for idx, task in enumerate(raw_tasks):
        ensure(isinstance(task, dict), f'tasks[{idx}] must be an object')
        jid = task.get('id')
        ensure(isinstance(jid, str) and jid, f'tasks[{idx}].id must be a non-empty string')
        ensure(jid not in task_ids, f'Duplicate task id: {jid}')
        task_ids.add(jid)
        orig_id = task.get('orig_id')
        dest_id = task.get('dest_id')
        ensure(orig_id in loc_ids, f'tasks[{jid}].orig_id unknown: {orig_id}')
        ensure(dest_id in loc_ids, f'tasks[{jid}].dest_id unknown: {dest_id}')
        mandatory = task.get('mandatory', True)
        ensure(isinstance(mandatory, bool), f'tasks[{jid}].mandatory must be bool')
        pweight = task.get('priority_weight', 1.0)
        ensure(_is_finite_number(pweight) and float(pweight) >= 0, f'tasks[{jid}].priority_weight must be >= 0')
        mass_kg = task.get('cargo_mass_kg')
        ensure(_is_finite_number(mass_kg) and float(mass_kg) >= 0, f'tasks[{jid}].cargo_mass_kg must be >= 0')
        load_s = task.get('load_s', 0.0)
        unload_s = task.get('unload_s', 0.0)
        release_s = task.get('release_s', origin_s)
        due_s = task.get('due_s')
        ensure(_is_finite_number(load_s) and float(load_s) >= 0, f'tasks[{jid}].load_s must be >= 0')
        ensure(_is_finite_number(unload_s) and float(unload_s) >= 0, f'tasks[{jid}].unload_s must be >= 0')
        ensure(_is_finite_number(release_s) and float(release_s) >= origin_s, f'tasks[{jid}].release_s must be >= origin_s')
        ensure(_is_finite_number(due_s) and float(due_s) >= float(release_s), f'tasks[{jid}].due_s must be finite >= release_s')
        due_event = task.get('due_event', 'unload_end')
        ensure(due_event in VALID_DUE_EVENTS, f'tasks[{jid}].due_event invalid: {due_event}')
        req_tool_type = task.get('required_tool_type')
        if req_tool_type is not None:
            ensure(isinstance(req_tool_type, str) and req_tool_type, f'tasks[{jid}].required_tool_type must be non-empty str')
        compat_tool_ids = task.get('compatible_tool_ids')
        if compat_tool_ids is not None:
            ensure(isinstance(compat_tool_ids, list) and all(t in tool_ids for t in compat_tool_ids),
                   f'tasks[{jid}].compatible_tool_ids must reference known carrier_tools')
        compat_veh_ids = task.get('compatible_vehicle_ids')
        if compat_veh_ids is not None:
            ensure(isinstance(compat_veh_ids, list) and all(v in veh_ids for v in compat_veh_ids),
                   f'tasks[{jid}].compatible_vehicle_ids must reference known vehicles')
        raw_preds = task.get('predecessors') or []
        ensure(isinstance(raw_preds, list), f'tasks[{jid}].predecessors must be a list')
        preds = []
        for p in raw_preds:
            ensure(isinstance(p, dict) and isinstance(p.get('task_id'), str), f'tasks[{jid}].predecessors invalid entry')
            lag = p.get('lag_s', 0.0)
            ensure(_is_finite_number(lag) and float(lag) >= 0, f'tasks[{jid}].predecessors lag_s must be >= 0')
            preds.append({'task_id': p['task_id'], 'lag_s': float(lag)})
        tasks.append({
            'id': jid,
            'demand_id': str(task.get('demand_id', jid)),
            'mandatory': mandatory,
            'priority_weight': float(pweight),
            'orig_id': orig_id,
            'dest_id': dest_id,
            'cargo_mass_kg': float(mass_kg),
            'required_tool_type': req_tool_type,
            'compatible_tool_ids': list(compat_tool_ids) if compat_tool_ids is not None else None,
            'compatible_vehicle_ids': list(compat_veh_ids) if compat_veh_ids is not None else None,
            'load_s': float(load_s),
            'unload_s': float(unload_s),
            'release_s': float(release_s),
            'due_s': float(due_s),
            'due_event': due_event,
            'predecessors': preds,
        })

    # Verify predecessor references & DAG
    for task in tasks:
        for pred in task['predecessors']:
            ensure(pred['task_id'] in task_ids, f"tasks[{task['id']}] predecessor unknown: {pred['task_id']}")
            ensure(pred['task_id'] != task['id'], f"tasks[{task['id']}] cannot depend on itself")
    _check_predecessor_acyclic(tasks)

    # Routing (PathRecords)
    raw_routing = raw.get('routing')
    ensure(isinstance(raw_routing, list), 'routing must be a list of PathRecord objects')
    routing: list[dict[str, Any]] = []
    path_ids: set[str] = set()
    for idx, rec in enumerate(raw_routing):
        ensure(isinstance(rec, dict), f'routing[{idx}] must be an object')
        pid = rec.get('path_id')
        ensure(isinstance(pid, str) and pid, f'routing[{idx}].path_id must be a non-empty string')
        ensure(pid not in path_ids, f'Duplicate path_id: {pid}')
        path_ids.add(pid)
        vid = rec.get('vehicle_id')
        ensure(vid in veh_ids, f'routing[{pid}].vehicle_id unknown: {vid}')
        f_loc = rec.get('from_loc_id')
        t_loc = rec.get('to_loc_id')
        ensure(f_loc in loc_ids and t_loc in loc_ids, f'routing[{pid}] references unknown location ({f_loc}->{t_loc})')
        lstate = rec.get('load_state')
        ensure(lstate in VALID_LOAD_STATES, f'routing[{pid}].load_state invalid: {lstate}')
        dist_m = rec.get('distance_m')
        trav_s = rec.get('travel_s')
        ensure(_is_finite_number(dist_m) and float(dist_m) >= 0, f'routing[{pid}].distance_m must be >= 0')
        ensure(_is_finite_number(trav_s) and float(trav_s) >= 0, f'routing[{pid}].travel_s must be >= 0')
        status = rec.get('status', 'confirmed')
        ensure(status in ('confirmed', 'pending'), f'routing[{pid}].status invalid: {status}')
        raw_segs = rec.get('timed_segments') or []
        ensure(isinstance(raw_segs, list), f'routing[{pid}].timed_segments must be a list')
        segs = []
        for s_idx, seg in enumerate(raw_segs):
            ensure(isinstance(seg, dict), f'routing[{pid}].timed_segments[{s_idx}] must be an object')
            off_in = seg.get('offset_in_s')
            off_out = seg.get('offset_out_s')
            ensure(_is_finite_number(off_in) and _is_finite_number(off_out)
                   and 0.0 <= float(off_in) <= float(off_out) <= float(trav_s) + 1e-9,
                   f'routing[{pid}].timed_segments[{s_idx}] offsets out of range [0, travel_s]')
            c_wins = _validate_windows(seg.get('closed_windows', []), f'routing[{pid}].timed_segments[{s_idx}].closed_windows', allow_empty=True)
            segs.append({
                'edge_id': str(seg.get('edge_id', f'{pid}:seg{s_idx}')),
                'offset_in_s': float(off_in),
                'offset_out_s': float(off_out),
                'closed_windows': c_wins,
            })
        routing.append({
            'path_id': pid,
            'vehicle_id': vid,
            'from_loc_id': f_loc,
            'to_loc_id': t_loc,
            'load_state': lstate,
            'distance_m': float(dist_m),
            'travel_s': float(trav_s),
            'speed_mps_used': float(rec['speed_mps_used']) if _is_finite_number(rec.get('speed_mps_used')) else (
                float(dist_m) / float(trav_s) if float(trav_s) > 0 else 0.0
            ),
            'status': status,
            'cells_or_arcs': deepcopy(rec.get('cells_or_arcs', [])),
            'timed_segments': segs,
        })

    # Unknown resources (epistemological gate)
    raw_unknowns = raw.get('unknown_resources') or []
    ensure(isinstance(raw_unknowns, list), 'unknown_resources must be a list')
    unknown_resources: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_unknowns):
        ensure(isinstance(item, dict), f'unknown_resources[{idx}] must be an object')
        kind = item.get('kind')
        ensure(kind in ('vehicle', 'carrier_tool'), f'unknown_resources[{idx}].kind invalid: {kind}')
        unknown_resources.append({
            'kind': kind,
            'type_id': str(item.get('type_id', f'unknown_{kind}_{idx}')),
            'count': None,
            'reason': str(item.get('reason', 'count_unknown')),
            'compatible_task_ids': list(item.get('compatible_task_ids', [])) if item.get('compatible_task_ids') is not None else None,
        })

    # Objectives
    raw_objectives = raw.get('objectives')
    if raw_objectives is None:
        raw_objectives = []
    ensure(isinstance(raw_objectives, list), 'objectives must be a list')
    objectives: list[dict[str, Any]] = []
    for idx, obj in enumerate(raw_objectives):
        ensure(isinstance(obj, dict), f'objectives[{idx}] must be an object')
        metric = obj.get('metric')
        sense = obj.get('sense')
        ensure(metric in VALID_OBJECTIVE_METRICS, f'objectives[{idx}].metric unsupported: {metric}')
        ensure(sense in ('min', 'max'), f'objectives[{idx}].sense must be min or max')
        weight = obj.get('weight', 1.0)
        ensure(_is_finite_number(weight) and float(weight) > 0, f'objectives[{idx}].weight must be > 0')
        objectives.append({'metric': metric, 'sense': sense, 'weight': float(weight)})

    # Compute default horizon end_s if omitted
    if end_s is None:
        candidates = [origin_s]
        for loc in locations:
            candidates.extend(w[1] for w in loc['open_windows'])
        for veh in vehicles:
            candidates.extend(w[1] for w in veh['shift_windows'])
        for task in tasks:
            candidates.append(task['due_s'])
        end_s = max(candidates)

    snapshot: dict[str, Any] = {
        'version': VERSION,
        'mode': MODE,
        'scenario_kind': scenario_kind,
        'layout_ref': deepcopy(layout_ref),
        'active_rules': list(active_rules),
        'features': deepcopy(features),
        'units': dict(REQUIRED_UNITS),
        'horizon': {'origin_s': origin_s, 'end_s': float(end_s)},
        'locations': locations,
        'vehicles': vehicles,
        'carrier_tools': carrier_tools,
        'tasks': tasks,
        'routing': routing,
        'unknown_resources': unknown_resources,
        'objectives': objectives,
    }
    snapshot['input_hash'] = digest_snapshot(snapshot)
    snapshot['problem_id'] = str(raw.get('problem_id') or f"plant-{snapshot['input_hash'][:16]}")
    return snapshot


def validate_plant_problem(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Re-verify an already compiled ProblemSnapshot for structural integrity and hash match."""
    ensure(isinstance(snapshot, dict), 'ProblemSnapshot must be a dict')
    ensure(snapshot.get('mode') == MODE, f"Invalid mode: {snapshot.get('mode')}")
    body = {k: v for k, v in snapshot.items() if k not in ('input_hash', 'problem_id')}
    expected_hash = digest_snapshot(body)
    ensure(snapshot.get('input_hash') == expected_hash, 'ProblemSnapshot input_hash mismatch')
    # Re-run structural compilation on body to guarantee no tampering
    recompiled = compile_plant_problem(body)
    ensure(recompiled['input_hash'] == expected_hash, 'ProblemSnapshot failed canonical recompilation')
    return snapshot


def index_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Build fast lookup indices over a validated ProblemSnapshot."""
    locs = {loc['id']: loc for loc in snapshot['locations']}
    vehs = {v['id']: v for v in snapshot['vehicles']}
    tools = {t['id']: t for t in snapshot['carrier_tools']}
    tasks = {j['id']: j for j in snapshot['tasks']}
    paths_by_id = {p['path_id']: p for p in snapshot['routing']}
    paths_by_key: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    confirmed_by_key: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    pending_by_key: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for p in snapshot['routing']:
        key = (p['vehicle_id'], p['from_loc_id'], p['to_loc_id'], p['load_state'])
        paths_by_key.setdefault(key, []).append(p)
        if p['status'] == 'confirmed':
            confirmed_by_key.setdefault(key, []).append(p)
        else:
            pending_by_key.setdefault(key, []).append(p)
    return {
        'locations': locs,
        'vehicles': vehs,
        'tools': tools,
        'tasks': tasks,
        'paths_by_id': paths_by_id,
        'paths_by_key': paths_by_key,
        'confirmed_by_key': confirmed_by_key,
        'pending_by_key': pending_by_key,
    }


def compatible_vehicles_for_task(snapshot: dict[str, Any], task: dict[str, Any], idx: dict[str, Any] | None = None) -> list[str]:
    """Return vehicle IDs statically compatible with task cargo, locations, and tool requirements."""
    idx = idx or index_snapshot(snapshot)
    orig = idx['locations'][task['orig_id']]
    dest = idx['locations'][task['dest_id']]
    allowed_ids = set(task['compatible_vehicle_ids']) if task['compatible_vehicle_ids'] is not None else set(idx['vehicles'].keys())
    if orig['allowed_vehicle_ids'] is not None:
        allowed_ids &= set(orig['allowed_vehicle_ids'])
    if dest['allowed_vehicle_ids'] is not None:
        allowed_ids &= set(dest['allowed_vehicle_ids'])

    result: list[str] = []
    for vid in sorted(allowed_ids):
        v = idx['vehicles'][vid]
        if task['cargo_mass_kg'] > v['capacity_kg'] + 1e-9:
            continue
        result.append(vid)
    return result


def compatible_tools_for_task(snapshot: dict[str, Any], task: dict[str, Any], idx: dict[str, Any] | None = None) -> list[str]:
    """Return carrier_tool IDs statically compatible with task (empty if no tool required)."""
    idx = idx or index_snapshot(snapshot)
    req_type = task['required_tool_type']
    compat_ids = task['compatible_tool_ids']
    if req_type is None and compat_ids is None:
        return []
    orig = idx['locations'][task['orig_id']]
    dest = idx['locations'][task['dest_id']]
    candidates = set(compat_ids) if compat_ids is not None else set(idx['tools'].keys())
    out: list[str] = []
    for tid in sorted(candidates):
        tool = idx['tools'][tid]
        if req_type is not None and tool['type_id'] != req_type:
            continue
        if orig['allowed_tool_types'] is not None and tool['type_id'] not in orig['allowed_tool_types']:
            continue
        if dest['allowed_tool_types'] is not None and tool['type_id'] not in dest['allowed_tool_types']:
            continue
        if task['cargo_mass_kg'] > tool['net_capacity_kg'] + 1e-9:
            continue
        out.append(tid)
    return out


def is_vehicle_tool_task_compatible(
    vehicle: dict[str, Any],
    tool: dict[str, Any] | None,
    task: dict[str, Any],
) -> bool:
    """Check C2.1 + C2.2 combined mass and vehicle-tool compatibility."""
    if tool is None:
        return task['cargo_mass_kg'] <= vehicle['capacity_kg'] + 1e-9
    if vehicle['id'] not in tool['compatible_vehicle_ids']:
        return False
    if vehicle['compatible_tool_types'] is not None and tool['type_id'] not in vehicle['compatible_tool_types']:
        return False
    if task['cargo_mass_kg'] > tool['net_capacity_kg'] + 1e-9:
        return False
    total_mass = task['cargo_mass_kg'] + (tool['tare_kg'] if vehicle['includes_tool_tare'] else 0.0)
    return total_mass <= vehicle['capacity_kg'] + 1e-9


def classify_unknown_blockers(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Identify pending paths, pending locations, and unknown resources present in the snapshot."""
    pending_locations = [loc['id'] for loc in snapshot['locations'] if loc['access_status'] == 'pending']
    pending_paths = [
        {
            'path_id': p['path_id'],
            'vehicle_id': p['vehicle_id'],
            'from_loc_id': p['from_loc_id'],
            'to_loc_id': p['to_loc_id'],
            'load_state': p['load_state'],
            'travel_s': p['travel_s'],
        }
        for p in snapshot['routing']
        if p['status'] == 'pending'
    ]
    unknown_resources = deepcopy(snapshot.get('unknown_resources', []))
    has_unknowns = bool(pending_locations or pending_paths or unknown_resources)
    return {
        'has_unknowns': has_unknowns,
        'pending_locations': pending_locations,
        'pending_paths': pending_paths,
        'unknown_resources': unknown_resources,
    }
