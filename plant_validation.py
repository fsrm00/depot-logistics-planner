"""Zero-ortools independent float64 auditor, forward evaluator, exact enumeration oracle,
and deterministic greedy baseline for plant_transport ProblemSnapshots.

STRICT INVARIANT: This module MUST NEVER import ortools.
"""
from __future__ import annotations

from copy import deepcopy
import itertools
import math
import time
from typing import Any

from plant_problem import (
    classify_unknown_blockers,
    compatible_tools_for_task,
    compatible_vehicles_for_task,
    index_snapshot,
    is_vehicle_tool_task_compatible,
    validate_plant_problem,
)

VALID_ACTION_KINDS = (
    'move_empty',
    'move_with_empty_tool',
    'load',
    'move_loaded',
    'unload',
    'wait',
    'return_depot',
)


def _is_finite(val: Any) -> bool:
    return type(val) in (int, float) and math.isfinite(val)


def interval_in_windows(start: float, end: float, windows: list[list[float]], tol: float = 1e-7) -> bool:
    """Return True iff [start, end) fits inside at least one [w_start, w_end] window."""
    for w_start, w_end in windows:
        if start >= w_start - tol and end <= w_end + tol:
            return True
    return False


def earliest_in_windows(t_earliest: float, duration: float, windows: list[list[float]], tol: float = 1e-9) -> float | None:
    """Return earliest start >= t_earliest such that [start, start + duration] fits in some window."""
    for w_start, w_end in windows:
        cand = max(t_earliest, w_start)
        if cand + duration <= w_end + tol:
            return cand
    return None


def path_respects_closures(t_start: float, path: dict[str, Any], tol: float = 1e-7) -> bool:
    """Check half-open closure avoidance: [t_start + off_in, t_start + off_out) cap [b_s, b_e) == empty."""
    for seg in path.get('timed_segments', []):
        seg_start = t_start + seg['offset_in_s']
        seg_end = t_start + seg['offset_out_s']
        if seg_end <= seg_start + tol:
            # Zero-duration point transit: disallowed strictly inside (b_s, b_e)
            for b_s, b_e in seg.get('closed_windows', []):
                if b_s + tol < seg_start < b_e - tol:
                    return False
        else:
            for b_s, b_e in seg.get('closed_windows', []):
                # Half-open intersection is non-empty iff seg_start < b_e and b_s < seg_end
                if seg_start < b_e - tol and b_s < seg_end - tol:
                    return False
    return True


def earliest_valid_departure(
    t_earliest: float,
    path: dict[str, Any],
    shift_windows: list[list[float]],
    tol: float = 1e-9,
) -> float | None:
    """Find exact earliest departure t >= t_earliest satisfying both shift_windows and timed_segments closures."""
    travel_s = float(path['travel_s'])
    t = float(t_earliest)
    # Collect forbidden departure intervals (lo, hi) from timed_segments:
    # A departure t is forbidden iff there is a segment and closed window [b_s, b_e)
    # such that t + off_in < b_e and t + off_out > b_s, i.e., b_s - off_out < t < b_e - off_in.
    forbidden: list[tuple[float, float]] = []
    for seg in path.get('timed_segments', []):
        off_in = float(seg['offset_in_s'])
        off_out = float(seg['offset_out_s'])
        for b_s, b_e in seg.get('closed_windows', []):
            if b_e > b_s + tol:
                forbidden.append((b_s - off_out, b_e - off_in))
    forbidden.sort()

    for _ in range(len(forbidden) + len(shift_windows) + 10):
        cand = earliest_in_windows(t, travel_s, shift_windows, tol=tol)
        if cand is None:
            return None
        pushed = False
        for lo, hi in forbidden:
            if lo + tol < cand < hi - tol:
                t = hi
                pushed = True
                break
        if not pushed:
            return cand
    return None


def _recompute_objective(
    snapshot: dict[str, Any],
    actions: list[dict[str, Any]],
    task_events: dict[str, dict[str, Any]],
    idx: dict[str, Any],
) -> dict[str, float | int]:
    executed_opt_weight = 0.0
    makespan = 0.0
    for tid, ev in task_events.items():
        task = idx['tasks'][tid]
        if not task['mandatory']:
            executed_opt_weight += float(task['priority_weight'])
        makespan = max(makespan, float(ev['t_unload_end']))
    total_dist = 0.0
    empty_dist = 0.0
    total_travel_s = 0.0
    used_vehicles: set[str] = set()
    for act in actions:
        vid = act.get('vehicle_id')
        kind = act.get('kind')
        if vid and kind != 'wait':
            used_vehicles.add(vid)
        dist = float(act.get('distance_m', 0.0))
        dur = float(act['t_end']) - float(act['t_start'])
        if kind in ('move_empty', 'move_with_empty_tool', 'move_loaded', 'return_depot'):
            total_dist += dist
            total_travel_s += dur
        if kind in ('move_empty', 'move_with_empty_tool', 'return_depot'):
            empty_dist += dist
    return {
        'max_optional_weight': round(executed_opt_weight, 9),
        'makespan_unload_end': round(makespan, 9),
        'total_distance_m': round(total_dist, 9),
        'empty_distance_m': round(empty_dist, 9),
        'total_travel_s': round(total_travel_s, 9),
        'used_vehicles': len(used_vehicles),
    }


def audit(
    snapshot: dict[str, Any],
    actions: list[dict[str, Any]],
    *,
    reported_task_events: dict[str, Any] | None = None,
    reported_objective: dict[str, Any] | None = None,
    tol: float = 1e-7,
    check_mandatory: bool = True,
    validate_snapshot: bool = True,
    idx: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, float | int]]:
    """Independently verify an action ledger against ProblemSnapshot in original float64 units.

    Returns (validation_report, reconstructed_task_events, recomputed_objective).
    """
    violations: list[str] = []
    if validate_snapshot:
        try:
            validate_plant_problem(snapshot)
        except Exception as exc:
            return (
                {'valid': False, 'violations': [f'Invalid snapshot: {exc}'], 'tolerance': tol},
                {},
                {},
            )

    idx = idx or index_snapshot(snapshot)
    if not isinstance(actions, list):
        return (
            {'valid': False, 'violations': ['actions must be a list'], 'tolerance': tol},
            {},
            {},
        )

    if snapshot.get('features', {}).get('consolidation'):
        from plant_consolidation_validation import audit_consolidated
        return audit_consolidated(snapshot, actions, idx,
                                  reported_task_events=reported_task_events,
                                  reported_objective=reported_objective, tol=tol,
                                  check_mandatory=check_mandatory)

    # 1. Basic structural validation of each action
    parsed: list[tuple[int, dict[str, Any]]] = []
    seen_action_ids: set[str] = set()
    for seq, act in enumerate(actions):
        if not isinstance(act, dict):
            violations.append(f'actions[{seq}] is not a dict')
            continue
        aid = act.get('action_id')
        if not isinstance(aid, str) or not aid:
            violations.append(f'actions[{seq}] missing valid action_id')
        elif aid in seen_action_ids:
            violations.append(f'Duplicate action_id: {aid}')
        else:
            seen_action_ids.add(aid)
        kind = act.get('kind')
        if kind not in VALID_ACTION_KINDS:
            violations.append(f'actions[{aid}] invalid kind: {kind}')
            continue
        t_start = act.get('t_start')
        t_end = act.get('t_end')
        dist_m = act.get('distance_m', 0.0)
        if not (_is_finite(t_start) and _is_finite(t_end) and _is_finite(dist_m)):
            violations.append(f'actions[{aid}] has non-finite timestamps or distance')
            continue
        if float(t_start) > float(t_end) + tol:
            violations.append(f'actions[{aid}] has t_start > t_end ({t_start} > {t_end})')
            continue
        if float(dist_m) < -tol:
            violations.append(f'actions[{aid}] has negative distance_m ({dist_m})')
        vid = act.get('vehicle_id')
        tid = act.get('tool_id')
        jid = act.get('task_id')
        f_loc = act.get('from_loc_id')
        t_loc = act.get('to_loc_id')
        if vid not in idx['vehicles']:
            violations.append(f'actions[{aid}] unknown vehicle_id: {vid}')
            continue
        if tid is not None and tid not in idx['tools']:
            violations.append(f'actions[{aid}] unknown tool_id: {tid}')
            continue
        if jid is not None and jid not in idx['tasks']:
            violations.append(f'actions[{aid}] unknown task_id: {jid}')
            continue
        if f_loc not in idx['locations'] or t_loc not in idx['locations']:
            violations.append(f'actions[{aid}] unknown location ({f_loc} -> {t_loc})')
            continue
        parsed.append((seq, act))

    if violations:
        return ({'valid': False, 'violations': violations, 'tolerance': tol}, {}, {})

    # 2. Vehicle timeline continuity, shift windows, and path/closure verification
    veh_actions: dict[str, list[tuple[int, dict[str, Any]]]] = {vid: [] for vid in idx['vehicles']}
    tool_actions: dict[str, list[tuple[int, dict[str, Any]]]] = {tid: [] for tid in idx['tools']}
    task_actions: dict[str, list[dict[str, Any]]] = {}

    for seq, act in parsed:
        veh_actions[act['vehicle_id']].append((seq, act))
        if act.get('tool_id') is not None:
            tool_actions[act['tool_id']].append((seq, act))
        if act.get('task_id') is not None:
            task_actions.setdefault(act['task_id'], []).append(act)

    used_vehicles: set[str] = set()
    for vid, vlist in veh_actions.items():
        veh = idx['vehicles'][vid]
        vlist.sort(key=lambda pair: (float(pair[1]['t_start']), float(pair[1]['t_end']), pair[0]))
        cur_loc = veh['init_loc_id']
        cur_t = float(veh['init_avail_s'])
        for _, act in vlist:
            aid = act['action_id']
            kind = act['kind']
            t_s = float(act['t_start'])
            t_e = float(act['t_end'])
            f_loc = act['from_loc_id']
            t_loc = act['to_loc_id']
            if kind != 'wait':
                used_vehicles.add(vid)
            if t_s < cur_t - tol:
                violations.append(f'Vehicle {vid} action {aid} overlaps previous end ({t_s} < {cur_t})')
            if f_loc != cur_loc:
                violations.append(f'Vehicle {vid} spatial discontinuity before {aid}: at {cur_loc}, action starts at {f_loc}')
            if not interval_in_windows(t_s, t_e, veh['shift_windows'], tol=tol):
                violations.append(f'Vehicle {vid} action {aid} [{t_s}, {t_e}) outside shift_windows {veh["shift_windows"]}')

            # Verify movement actions against confirmed PathRecords
            if kind in ('move_empty', 'move_with_empty_tool', 'move_loaded', 'return_depot'):
                pid = act.get('path_id')
                expected_state = (
                    'loaded' if kind == 'move_loaded'
                    else ('empty_with_tool' if (kind == 'move_with_empty_tool' or (kind == 'return_depot' and act.get('tool_id') is not None))
                          else 'empty')
                )
                if f_loc == t_loc and pid is None:
                    if abs(t_e - t_s) > tol or abs(float(act.get('distance_m', 0.0))) > tol:
                        violations.append(f'Action {aid} zero-move has non-zero duration or distance')
                else:
                    path = idx['paths_by_id'].get(pid)
                    if path is None:
                        violations.append(f'Action {aid} references unknown path_id: {pid}')
                    else:
                        if path['status'] != 'confirmed':
                            violations.append(f'Action {aid} uses unconfirmed path {pid} (status={path["status"]})')
                        if (path['vehicle_id'], path['from_loc_id'], path['to_loc_id'], path['load_state']) != (vid, f_loc, t_loc, expected_state):
                            violations.append(
                                f'Action {aid} path {pid} mismatch: expected {(vid, f_loc, t_loc, expected_state)}, '
                                f'got {(path["vehicle_id"], path["from_loc_id"], path["to_loc_id"], path["load_state"])}'
                            )
                        if abs(float(act.get('distance_m', 0.0)) - float(path['distance_m'])) > tol:
                            violations.append(f'Action {aid} distance_m {act.get("distance_m")} != path {pid} distance_m {path["distance_m"]}')
                        if abs((t_e - t_s) - float(path['travel_s'])) > tol:
                            violations.append(f'Action {aid} duration {t_e - t_s} != path {pid} travel_s {path["travel_s"]}')
                        if not path_respects_closures(t_s, path, tol=tol):
                            violations.append(f'Action {aid} on path {pid} starting at {t_s} violates timed_segments closed_windows')
            elif kind in ('load', 'unload', 'wait'):
                if f_loc != t_loc:
                    violations.append(f'Stationary action {aid} ({kind}) changes location {f_loc} -> {t_loc}')
                if abs(float(act.get('distance_m', 0.0))) > tol:
                    violations.append(f'Stationary action {aid} ({kind}) has non-zero distance_m')

            if act.get('tool_id') is not None:
                tool = idx['tools'][act['tool_id']]
                if vid not in tool['compatible_vehicle_ids']:
                    violations.append(f'Action {aid}: vehicle {vid} is not compatible with tool {tool["id"]}')

            cur_loc = t_loc
            cur_t = t_e

        if vid in used_vehicles and veh['terminal_policy'] == 'return_loc':
            if cur_loc != veh['return_loc_id']:
                violations.append(f'Vehicle {vid} ended at {cur_loc}, required return_loc_id {veh["return_loc_id"]}')

    # 3. Carrier tool timeline continuity & terminal return
    used_tools: set[str] = set()
    for tid, tlist in tool_actions.items():
        tool = idx['tools'][tid]
        tlist.sort(key=lambda pair: (float(pair[1]['t_start']), float(pair[1]['t_end']), pair[0]))
        cur_loc = tool['init_loc_id']
        cur_t = float(tool['init_avail_s'])
        for _, act in tlist:
            aid = act['action_id']
            kind = act['kind']
            if kind != 'wait':
                used_tools.add(tid)
            t_s = float(act['t_start'])
            t_e = float(act['t_end'])
            f_loc = act['from_loc_id']
            t_loc = act['to_loc_id']
            if t_s < cur_t - tol:
                violations.append(f'Tool {tid} action {aid} overlaps previous end ({t_s} < {cur_t})')
            if f_loc != cur_loc:
                violations.append(f'Tool {tid} spatial discontinuity before {aid}: tool is at {cur_loc}, action starts at {f_loc}')
            cur_loc = t_loc
            cur_t = t_e

        if tid in used_tools and tool['terminal_policy'] == 'return_loc':
            if cur_loc != tool['return_loc_id']:
                violations.append(f'Tool {tid} ended at {cur_loc}, required return_loc_id {tool["return_loc_id"]}')

    # 4. Task-level lifecycle, windows, compatibility, mandatory & predecessors
    reconstructed_events: dict[str, dict[str, Any]] = {}
    for jid, task in idx['tasks'].items():
        j_acts = task_actions.get(jid, [])
        if not j_acts:
            if check_mandatory and task['mandatory']:
                violations.append(f'Mandatory task {jid} is not executed')
            continue

        loads = [a for a in j_acts if a['kind'] == 'load']
        moves = [a for a in j_acts if a['kind'] == 'move_loaded']
        unloads = [a for a in j_acts if a['kind'] == 'unload']
        other = [a for a in j_acts if a['kind'] not in ('load', 'move_loaded', 'unload')]
        if other:
            violations.append(f'Task {jid} has unexpected task-bound action kinds: {[a["kind"] for a in other]}')
        if len(loads) != 1 or len(unloads) != 1:
            violations.append(f'Task {jid} must have exactly 1 load and 1 unload (got {len(loads)} load, {len(unloads)} unload)')
            continue
        if task['orig_id'] != task['dest_id'] and len(moves) != 1:
            violations.append(f'Task {jid} ({task["orig_id"]}->{task["dest_id"]}) must have exactly 1 move_loaded (got {len(moves)})')
            continue
        if len(moves) > 1:
            violations.append(f'Task {jid} has multiple move_loaded actions ({len(moves)})')
            continue

        load_act = loads[0]
        unload_act = unloads[0]
        move_act = moves[0] if moves else None

        vid = load_act['vehicle_id']
        tid = load_act.get('tool_id')
        if unload_act['vehicle_id'] != vid or (move_act and move_act['vehicle_id'] != vid):
            violations.append(f'Task {jid} split across multiple vehicles (unit_load requires single vehicle)')
        if unload_act.get('tool_id') != tid or (move_act and move_act.get('tool_id') != tid):
            violations.append(f'Task {jid} changed tool_id during execution')

        # Tool requirement & C2.1/C2.2 compatibility
        needs_tool = task['required_tool_type'] is not None or task['compatible_tool_ids'] is not None
        if needs_tool and tid is None:
            violations.append(f'Task {jid} requires a carrier_tool but tool_id is None')
        if not needs_tool and tid is not None:
            violations.append(f'Task {jid} does not require a carrier_tool but bound tool_id={tid}')

        if vid not in compatible_vehicles_for_task(snapshot, task, idx):
            violations.append(f'Task {jid} assigned statically incompatible vehicle {vid}')
        tool_obj = idx['tools'][tid] if tid is not None else None
        if needs_tool and tid is not None:
            if tid not in compatible_tools_for_task(snapshot, task, idx):
                violations.append(f'Task {jid} assigned statically incompatible tool {tid}')
        if not is_vehicle_tool_task_compatible(idx['vehicles'][vid], tool_obj, task):
            violations.append(f'Task {jid} violates vehicle-tool-cargo compatibility ({vid}, {tid})')

        # Locations & durations
        if load_act['from_loc_id'] != task['orig_id']:
            violations.append(f'Task {jid} load at {load_act["from_loc_id"]} != orig_id {task["orig_id"]}')
        if unload_act['from_loc_id'] != task['dest_id']:
            violations.append(f'Task {jid} unload at {unload_act["from_loc_id"]} != dest_id {task["dest_id"]}')
        if move_act and (move_act['from_loc_id'] != task['orig_id'] or move_act['to_loc_id'] != task['dest_id']):
            violations.append(f'Task {jid} move_loaded endpoints mismatch')

        t_load_s = float(load_act['t_start'])
        t_load_e = float(load_act['t_end'])
        t_depart = float(move_act['t_start']) if move_act else t_load_e
        t_arrive = float(move_act['t_end']) if move_act else t_load_e
        t_unload_s = float(unload_act['t_start'])
        t_unload_e = float(unload_act['t_end'])

        if (t_load_e - t_load_s) < task['load_s'] - tol:
            violations.append(f'Task {jid} load duration {t_load_e - t_load_s} < required {task["load_s"]}')
        if (t_unload_e - t_unload_s) < task['unload_s'] - tol:
            violations.append(f'Task {jid} unload duration {t_unload_e - t_unload_s} < required {task["unload_s"]}')
        if t_depart < t_load_e - tol or t_unload_s < t_arrive - tol:
            violations.append(f'Task {jid} internal sequence out of order')

        # Location open windows (C5.2)
        orig_loc = idx['locations'][task['orig_id']]
        dest_loc = idx['locations'][task['dest_id']]
        if orig_loc['access_status'] != 'confirmed':
            violations.append(f'Task {jid} orig_id {orig_loc["id"]} access_status is {orig_loc["access_status"]}')
        if dest_loc['access_status'] != 'confirmed':
            violations.append(f'Task {jid} dest_id {dest_loc["id"]} access_status is {dest_loc["access_status"]}')
        if not interval_in_windows(t_load_s, t_load_e, orig_loc['open_windows'], tol=tol):
            violations.append(f'Task {jid} load [{t_load_s}, {t_load_e}) outside {orig_loc["id"]} open_windows')
        if not interval_in_windows(t_unload_s, t_unload_e, dest_loc['open_windows'], tol=tol):
            violations.append(f'Task {jid} unload [{t_unload_s}, {t_unload_e}) outside {dest_loc["id"]} open_windows')

        # Event time windows (C5.1)
        if t_load_s < task['release_s'] - tol:
            violations.append(f'Task {jid} t_load_start {t_load_s} < release_s {task["release_s"]}')
        due_check_val = t_unload_e if task['due_event'] == 'unload_end' else t_load_s
        if due_check_val > task['due_s'] + tol:
            violations.append(f'Task {jid} {task["due_event"]} {due_check_val} > due_s {task["due_s"]}')

        reconstructed_events[jid] = {
            'vehicle_id': vid,
            'tool_id': tid,
            't_load_start': t_load_s,
            't_depart': t_depart,
            't_arrive': t_arrive,
            't_unload_start': t_unload_s,
            't_unload_end': t_unload_e,
        }

    # 4b. Contiguous task-span occupancy check (C3.2: unit_load vehicle & tool cannot interleave other tasks/actions mid-task)
    veh_spans: dict[str, list[tuple[float, float, str]]] = {}
    tool_spans: dict[str, list[tuple[float, float, str]]] = {}
    for jid, ev in reconstructed_events.items():
        veh_spans.setdefault(ev['vehicle_id'], []).append((ev['t_load_start'], ev['t_unload_end'], jid))
        if ev['tool_id'] is not None:
            tool_spans.setdefault(ev['tool_id'], []).append((ev['t_load_start'], ev['t_unload_end'], jid))

    for vid, spans in veh_spans.items():
        spans.sort()
        for i in range(len(spans) - 1):
            if spans[i][1] > spans[i + 1][0] + tol:
                violations.append(
                    f'Vehicle {vid} interleaves tasks {spans[i][2]} [{spans[i][0]}, {spans[i][1]}) '
                    f'and {spans[i + 1][2]} [{spans[i + 1][0]}, {spans[i + 1][1]}) (violates C3.2 unit_load occupancy)'
                )
        for _, act in veh_actions[vid]:
            a_s, a_e = float(act['t_start']), float(act['t_end'])
            for sp_s, sp_e, sp_jid in spans:
                if act.get('task_id') == sp_jid:
                    continue
                if a_s < sp_e - tol and sp_s < a_e - tol:
                    violations.append(
                        f'Vehicle {vid} action {act["action_id"]} ({act["kind"]}) [{a_s}, {a_e}) '
                        f'interleaves active task {sp_jid} span [{sp_s}, {sp_e})'
                    )

    for tid, spans in tool_spans.items():
        spans.sort()
        for i in range(len(spans) - 1):
            if spans[i][1] > spans[i + 1][0] + tol:
                violations.append(
                    f'Tool {tid} interleaves tasks {spans[i][2]} [{spans[i][0]}, {spans[i][1]}) '
                    f'and {spans[i + 1][2]} [{spans[i + 1][0]}, {spans[i + 1][1]})'
                )
        for _, act in tool_actions[tid]:
            a_s, a_e = float(act['t_start']), float(act['t_end'])
            for sp_s, sp_e, sp_jid in spans:
                if act.get('task_id') == sp_jid:
                    continue
                if a_s < sp_e - tol and sp_s < a_e - tol:
                    violations.append(
                        f'Tool {tid} action {act["action_id"]} ({act["kind"]}) [{a_s}, {a_e}) '
                        f'interleaves active task {sp_jid} span [{sp_s}, {sp_e})'
                    )

    # 5. Predecessors (C3.3)
    for jid, ev in reconstructed_events.items():
        task = idx['tasks'][jid]
        for pred in task['predecessors']:
            pid = pred['task_id']
            lag = float(pred['lag_s'])
            if pid not in reconstructed_events:
                violations.append(f'Task {jid} executed without predecessor {pid}')
            else:
                req_t = reconstructed_events[pid]['t_unload_end'] + lag
                if ev['t_load_start'] < req_t - tol:
                    violations.append(f'Task {jid} t_load_start {ev["t_load_start"]} < predecessor {pid} unload_end+lag ({req_t})')

    recomputed_obj = _recompute_objective(snapshot, actions, reconstructed_events, idx)

    # 6. Compare against reported summaries if supplied
    if reported_task_events is not None:
        if set(reported_task_events.keys()) != set(reconstructed_events.keys()):
            violations.append('reported_task_events keys mismatch reconstructed executed tasks')
        else:
            for jid, rev in reconstructed_events.items():
                rep = reported_task_events[jid]
                for field in ('vehicle_id', 'tool_id'):
                    if rep.get(field) != rev[field]:
                        violations.append(f'reported_task_events[{jid}].{field} mismatch')
                for field in ('t_load_start', 't_depart', 't_arrive', 't_unload_start', 't_unload_end'):
                    if not _is_finite(rep.get(field)) or abs(float(rep[field]) - float(rev[field])) > tol:
                        violations.append(f'reported_task_events[{jid}].{field} mismatch ({rep.get(field)} vs {rev[field]})')

    if reported_objective is not None:
        for k, v in recomputed_obj.items():
            if k in reported_objective:
                rv = reported_objective[k]
                if not _is_finite(rv) or abs(float(rv) - float(v)) > tol:
                    violations.append(f'reported_objective.{k} mismatch ({rv} vs {v})')

    return (
        {'valid': len(violations) == 0, 'violations': violations, 'tolerance': tol},
        reconstructed_events,
        recomputed_obj,
    )


def _best_confirmed_path(
    idx: dict[str, Any],
    vid: str,
    f_loc: str,
    t_loc: str,
    load_state: str,
    t_earliest: float,
    shift_windows: list[list[float]],
    preferred_path_id: str | None = None,
) -> tuple[dict[str, Any] | None, float | None]:
    """Select the earliest-arriving confirmed path (or preferred_path_id) for a vehicle move."""
    if f_loc == t_loc and preferred_path_id is None:
        return None, t_earliest
    if preferred_path_id is not None:
        p = idx['paths_by_id'].get(preferred_path_id)
        if p is None or p['status'] != 'confirmed':
            return None, None
        dep = earliest_valid_departure(t_earliest, p, shift_windows)
        return (p, dep) if dep is not None else (None, None)

    cands = idx['confirmed_by_key'].get((vid, f_loc, t_loc, load_state), [])
    best_pair: tuple[float, float, dict[str, Any], float] | None = None
    for p in cands:
        dep = earliest_valid_departure(t_earliest, p, shift_windows)
        if dep is None:
            continue
        arr = dep + float(p['travel_s'])
        score = (arr, float(p['distance_m']))
        if best_pair is None or score < (best_pair[0], best_pair[1]):
            best_pair = (arr, float(p['distance_m']), p, dep)
    if best_pair is None:
        return None, None
    return best_pair[2], best_pair[3]


def forward_eval(
    snapshot: dict[str, Any],
    steps: list[dict[str, Any]],
    *,
    idx: dict[str, Any] | None = None,
    check_mandatory: bool = True,
) -> tuple[bool, list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, float | int], list[str]]:
    """Deterministic float64 forward rollout for an ordered list of task assignments.

    Each step dict: {
        'task_id': str,
        'vehicle_id': str,
        'tool_id': str | None,
        'relay_vehicle_id': str | None (optional, used when tool is elsewhere and another vehicle fetches it),
        'loaded_path_id': str | None (optional),
    }
    Returns (valid, actions, task_events, objective, violations).
    """
    idx = idx or index_snapshot(snapshot)
    veh_loc = {vid: v['init_loc_id'] for vid, v in idx['vehicles'].items()}
    veh_t = {vid: float(v['init_avail_s']) for vid, v in idx['vehicles'].items()}
    veh_used: set[str] = set()
    tool_loc = {tid: t['init_loc_id'] for tid, t in idx['tools'].items()}
    tool_t = {tid: float(t['init_avail_s']) for tid, t in idx['tools'].items()}
    tool_used: set[str] = set()

    actions: list[dict[str, Any]] = []
    act_counter = 0
    done_unload_end: dict[str, float] = {}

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
        nonlocal act_counter
        act_counter += 1
        actions.append({
            'action_id': f'A{act_counter:04d}',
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

    for step in steps:
        jid = step['task_id']
        vid = step['vehicle_id']
        tid = step.get('tool_id')
        relay_vid = step.get('relay_vehicle_id')
        task = idx['tasks'][jid]
        veh = idx['vehicles'][vid]
        orig_id = task['orig_id']
        dest_id = task['dest_id']
        orig_loc = idx['locations'][orig_id]
        dest_loc = idx['locations'][dest_id]

        # Predecessor check
        pred_ready = float(task['release_s'])
        for pred in task['predecessors']:
            if pred['task_id'] not in done_unload_end:
                return False, [], {}, {}, [f'Predecessor {pred["task_id"]} not yet scheduled before {jid}']
            pred_ready = max(pred_ready, done_unload_end[pred['task_id']] + float(pred['lag_s']))

        # 1. Bring vehicle & tool (if needed) to orig_id
        if tid is None:
            # Just move vehicle empty to orig_id if needed
            if veh_loc[vid] != orig_id:
                path, dep = _best_confirmed_path(idx, vid, veh_loc[vid], orig_id, 'empty', veh_t[vid], veh['shift_windows'])
                if path is None or dep is None:
                    return False, [], {}, {}, [f'No valid empty path for {vid} {veh_loc[vid]}->{orig_id}']
                arr = dep + float(path['travel_s'])
                add_act('move_empty', vid, veh_loc[vid], orig_id, dep, arr, pid=path['path_id'], dist=path['distance_m'])
                veh_loc[vid] = orig_id
                veh_t[vid] = arr
                veh_used.add(vid)
            ready_at_orig = max(veh_t[vid], pred_ready)
        else:
            tool = idx['tools'][tid]
            t_cur = tool_loc[tid]
            if t_cur == orig_id:
                # Tool already at orig_id; only move vehicle empty if needed
                if veh_loc[vid] != orig_id:
                    path, dep = _best_confirmed_path(idx, vid, veh_loc[vid], orig_id, 'empty', veh_t[vid], veh['shift_windows'])
                    if path is None or dep is None:
                        return False, [], {}, {}, [f'No valid empty path for {vid} {veh_loc[vid]}->{orig_id}']
                    arr = dep + float(path['travel_s'])
                    add_act('move_empty', vid, veh_loc[vid], orig_id, dep, arr, pid=path['path_id'], dist=path['distance_m'])
                    veh_loc[vid] = orig_id
                    veh_t[vid] = arr
                    veh_used.add(vid)
                ready_at_orig = max(veh_t[vid], tool_t[tid], pred_ready)
            else:
                # Tool is at t_cur != orig_id; fetch it using relay_vid (if provided) or vid
                fetcher = relay_vid if relay_vid is not None else vid
                if fetcher not in tool['compatible_vehicle_ids']:
                    return False, [], {}, {}, [f'Fetcher {fetcher} incompatible with tool {tid}']
                f_veh = idx['vehicles'][fetcher]
                if veh_loc[fetcher] != t_cur:
                    p1, dep1 = _best_confirmed_path(idx, fetcher, veh_loc[fetcher], t_cur, 'empty', veh_t[fetcher], f_veh['shift_windows'])
                    if p1 is None or dep1 is None:
                        return False, [], {}, {}, [f'No valid empty path for fetcher {fetcher} {veh_loc[fetcher]}->{t_cur}']
                    arr1 = dep1 + float(p1['travel_s'])
                    add_act('move_empty', fetcher, veh_loc[fetcher], t_cur, dep1, arr1, pid=p1['path_id'], dist=p1['distance_m'])
                    veh_loc[fetcher] = t_cur
                    veh_t[fetcher] = arr1
                    veh_used.add(fetcher)
                t_fetch_ready = max(veh_t[fetcher], tool_t[tid])
                p2, dep2 = _best_confirmed_path(idx, fetcher, t_cur, orig_id, 'empty_with_tool', t_fetch_ready, f_veh['shift_windows'])
                if p2 is None or dep2 is None:
                    return False, [], {}, {}, [f'No valid empty_with_tool path for {fetcher} {t_cur}->{orig_id}']
                arr2 = dep2 + float(p2['travel_s'])
                add_act('move_with_empty_tool', fetcher, t_cur, orig_id, dep2, arr2, tid=tid, pid=p2['path_id'], dist=p2['distance_m'])
                veh_loc[fetcher] = orig_id
                veh_t[fetcher] = arr2
                veh_used.add(fetcher)
                tool_loc[tid] = orig_id
                tool_t[tid] = arr2
                tool_used.add(tid)
                # If relay_vid != vid, still need vid to arrive at orig_id
                if fetcher != vid and veh_loc[vid] != orig_id:
                    p3, dep3 = _best_confirmed_path(idx, vid, veh_loc[vid], orig_id, 'empty', veh_t[vid], veh['shift_windows'])
                    if p3 is None or dep3 is None:
                        return False, [], {}, {}, [f'No valid empty path for {vid} {veh_loc[vid]}->{orig_id}']
                    arr3 = dep3 + float(p3['travel_s'])
                    add_act('move_empty', vid, veh_loc[vid], orig_id, dep3, arr3, pid=p3['path_id'], dist=p3['distance_m'])
                    veh_loc[vid] = orig_id
                    veh_t[vid] = arr3
                    veh_used.add(vid)
                ready_at_orig = max(veh_t[vid], tool_t[tid], pred_ready)

        # 2. Load at orig_id (must fit both vehicle shift_windows and orig_loc open_windows)
        t_load_s = ready_at_orig
        while True:
            c1 = earliest_in_windows(t_load_s, task['load_s'], veh['shift_windows'])
            if c1 is None:
                return False, [], {}, {}, [f'Task {jid} load cannot fit vehicle {vid} shift_windows']
            c2 = earliest_in_windows(c1, task['load_s'], orig_loc['open_windows'])
            if c2 is None:
                return False, [], {}, {}, [f'Task {jid} load cannot fit {orig_id} open_windows']
            if abs(c2 - c1) <= 1e-9:
                t_load_s = c2
                break
            t_load_s = c2
        t_load_e = t_load_s + float(task['load_s'])
        add_act('load', vid, orig_id, orig_id, t_load_s, t_load_e, tid=tid, jid=jid)
        veh_used.add(vid)
        if tid is not None:
            tool_used.add(tid)

        # 3. Move loaded orig_id -> dest_id
        if orig_id != dest_id:
            lp, dep = _best_confirmed_path(
                idx, vid, orig_id, dest_id, 'loaded', t_load_e, veh['shift_windows'],
                preferred_path_id=step.get('loaded_path_id'),
            )
            if lp is None or dep is None:
                return False, [], {}, {}, [f'Task {jid} no valid loaded path for {vid} {orig_id}->{dest_id}']
            t_arr = dep + float(lp['travel_s'])
            add_act('move_loaded', vid, orig_id, dest_id, dep, t_arr, tid=tid, jid=jid, pid=lp['path_id'], dist=lp['distance_m'])
        else:
            t_arr = t_load_e

        # 4. Unload at dest_id
        t_un_s = t_arr
        while True:
            c1 = earliest_in_windows(t_un_s, task['unload_s'], veh['shift_windows'])
            if c1 is None:
                return False, [], {}, {}, [f'Task {jid} unload cannot fit vehicle {vid} shift_windows']
            c2 = earliest_in_windows(c1, task['unload_s'], dest_loc['open_windows'])
            if c2 is None:
                return False, [], {}, {}, [f'Task {jid} unload cannot fit {dest_id} open_windows']
            if abs(c2 - c1) <= 1e-9:
                t_un_s = c2
                break
            t_un_s = c2
        t_un_e = t_un_s + float(task['unload_s'])
        add_act('unload', vid, dest_id, dest_id, t_un_s, t_un_e, tid=tid, jid=jid)

        veh_loc[vid] = dest_id
        veh_t[vid] = t_un_e
        if tid is not None:
            tool_loc[tid] = dest_id
            tool_t[tid] = t_un_e
        done_unload_end[jid] = t_un_e

        due_val = t_un_e if task['due_event'] == 'unload_end' else t_load_s
        if due_val > task['due_s'] + 1e-7:
            return False, [], {}, {}, [f'Task {jid} missed due_s ({due_val} > {task["due_s"]})']

    # 5. Terminal return policies (tools first so vehicle can co-carry tool on shared return!)
    for tid in sorted(tool_used):
        tool = idx['tools'][tid]
        if tool['terminal_policy'] == 'return_loc' and tool_loc[tid] != tool['return_loc_id']:
            ret_loc = tool['return_loc_id']
            # Prefer a compatible vehicle already at tool_loc[tid] that also needs to return to ret_loc
            candidates = sorted(
                tool['compatible_vehicle_ids'],
                key=lambda v: (
                    0 if (veh_loc[v] == tool_loc[tid] and idx['vehicles'][v]['return_loc_id'] == ret_loc) else 1,
                    0 if veh_loc[v] == tool_loc[tid] else 1,
                    veh_t[v],
                ),
            )
            returned = False
            for vid in candidates:
                veh = idx['vehicles'][vid]
                if veh_loc[vid] != tool_loc[tid]:
                    p1, dep1 = _best_confirmed_path(idx, vid, veh_loc[vid], tool_loc[tid], 'empty', veh_t[vid], veh['shift_windows'])
                    if p1 is None or dep1 is None:
                        continue
                    t_at = dep1 + float(p1['travel_s'])
                else:
                    p1, dep1, t_at = None, None, veh_t[vid]
                p2, dep2 = _best_confirmed_path(idx, vid, tool_loc[tid], ret_loc, 'empty_with_tool', max(t_at, tool_t[tid]), veh['shift_windows'])
                if p2 is None or dep2 is None:
                    continue
                if p1 is not None and dep1 is not None:
                    add_act('move_empty', vid, veh_loc[vid], tool_loc[tid], dep1, t_at, pid=p1['path_id'], dist=p1['distance_m'])
                arr2 = dep2 + float(p2['travel_s'])
                add_act('return_depot', vid, tool_loc[tid], ret_loc, dep2, arr2, tid=tid, pid=p2['path_id'], dist=p2['distance_m'])
                veh_loc[vid] = ret_loc
                veh_t[vid] = arr2
                veh_used.add(vid)
                tool_loc[tid] = ret_loc
                tool_t[tid] = arr2
                returned = True
                break
            if not returned:
                return False, [], {}, {}, [f'Tool {tid} cannot return to {ret_loc}']

    for vid in sorted(veh_used):
        veh = idx['vehicles'][vid]
        if veh['terminal_policy'] == 'return_loc' and veh_loc[vid] != veh['return_loc_id']:
            ret_loc = veh['return_loc_id']
            p, dep = _best_confirmed_path(idx, vid, veh_loc[vid], ret_loc, 'empty', veh_t[vid], veh['shift_windows'])
            if p is None or dep is None:
                return False, [], {}, {}, [f'Vehicle {vid} cannot return to {ret_loc}']
            arr = dep + float(p['travel_s'])
            add_act('return_depot', vid, veh_loc[vid], ret_loc, dep, arr, pid=p['path_id'], dist=p['distance_m'])
            veh_loc[vid] = ret_loc
            veh_t[vid] = arr

    val_report, events, obj = audit(
        snapshot, actions, check_mandatory=check_mandatory, validate_snapshot=False, idx=idx
    )
    return val_report['valid'], actions, events, obj, val_report['violations']


def _objective_tuple(snapshot: dict[str, Any], obj: dict[str, float | int]) -> tuple[float, ...]:
    """Convert objective dict into a lexicographic minimization tuple."""
    if not snapshot.get('objectives'):
        return (0.0,)
    key: list[float] = []
    for item in snapshot['objectives']:
        val = float(obj[item['metric']])
        key.append(-val if item['sense'] == 'max' else val)
    return tuple(key)


def greedy_baseline(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Deterministic greedy constructive heuristic (earliest-due-date topological order)."""
    started = time.perf_counter()
    validate_plant_problem(snapshot)
    if snapshot.get('features', {}).get('consolidation'):
        from plant_consolidation import EventSearch, annotate_actions
        from plant_problem import compile_plant_problem
        legacy_raw = deepcopy(snapshot)
        legacy_raw['features']['consolidation'] = False
        legacy = compile_plant_problem(legacy_raw)
        unit_res = greedy_baseline(legacy)
        if unit_res['status'] == 'FEASIBLE':
            actions = annotate_actions(snapshot, unit_res['actions'])
            rep, evs, obj = audit(snapshot, actions)
            if rep['valid']:
                return {
                    'status': 'FEASIBLE',
                    'engine': 'greedy_baseline',
                    'elapsed_s': time.perf_counter() - started,
                    'actions': actions,
                    'task_events': evs,
                    'objective': obj,
                    'steps': unit_res['steps'],
                    'independent_validation': rep,
                }
        cand = EventSearch(snapshot, started + 5.0, width=1).run()
        if cand is not None:
            actions, evs, obj, rep = cand
            return {
                'status': 'FEASIBLE',
                'engine': 'greedy_baseline',
                'elapsed_s': time.perf_counter() - started,
                'actions': actions,
                'task_events': evs,
                'objective': obj,
                'steps': [],
                'independent_validation': rep,
            }
        return {
            'status': 'NO_SOLUTION_WITHIN_BUDGET',
            'engine': 'greedy_baseline',
            'elapsed_s': time.perf_counter() - started,
            'actions': [],
            'task_events': {},
            'objective': {},
            'steps': unit_res.get('steps', []),
            'independent_validation': unit_res['independent_validation'],
        }
    idx = index_snapshot(snapshot)

    # Topological EDD ordering (mandatory tasks first, then optional by priority_weight desc)
    remaining = {t['id'] for t in snapshot['tasks']}
    ordered_tasks: list[dict[str, Any]] = []
    scheduled_ids: set[str] = set()
    while remaining:
        ready = [
            idx['tasks'][tid]
            for tid in remaining
            if all(p['task_id'] in scheduled_ids for p in idx['tasks'][tid]['predecessors'])
        ]
        ready.sort(key=lambda t: (0 if t['mandatory'] else 1, t['due_s'], -t['priority_weight'], t['release_s'], t['id']))
        chosen = ready[0]
        ordered_tasks.append(chosen)
        scheduled_ids.add(chosen['id'])
        remaining.remove(chosen['id'])

    # Incrementally build step sequence, picking best (vehicle, tool, relay_vehicle) per task
    steps: list[dict[str, Any]] = []
    executed_ids: set[str] = set()
    for task in ordered_tasks:
        if any(p['task_id'] not in executed_ids for p in task['predecessors']):
            if task['mandatory']:
                break
            continue
        compat_v = compatible_vehicles_for_task(snapshot, task, idx)
        needs_tool = task['required_tool_type'] is not None or task['compatible_tool_ids'] is not None
        compat_t = compatible_tools_for_task(snapshot, task, idx) if needs_tool else [None]

        best_cand: tuple[tuple[float, ...], dict[str, Any]] | None = None
        for vid in compat_v:
            veh = idx['vehicles'][vid]
            for tid in compat_t:
                tool_obj = idx['tools'][tid] if tid is not None else None
                if not is_vehicle_tool_task_compatible(veh, tool_obj, task):
                    continue
                relay_opts: list[str | None] = [None]
                if tool_obj is not None:
                    relay_opts.extend([rv for rv in tool_obj['compatible_vehicle_ids'] if rv != vid])
                for rvid in relay_opts:
                    cand_step = {'task_id': task['id'], 'vehicle_id': vid, 'tool_id': tid, 'relay_vehicle_id': rvid}
                    ok, _, evs, obj, _ = forward_eval(snapshot, steps + [cand_step], idx=idx, check_mandatory=False)
                    if ok:
                        score = (evs[task['id']]['t_unload_end'], obj['total_distance_m'])
                        if best_cand is None or score < best_cand[0]:
                            best_cand = (score, cand_step)
        if best_cand is not None:
            steps.append(best_cand[1])
            executed_ids.add(task['id'])
        elif task['mandatory']:
            return {
                'status': 'NO_SOLUTION_WITHIN_BUDGET',
                'engine': 'greedy_baseline',
                'elapsed_s': time.perf_counter() - started,
                'actions': [],
                'task_events': {},
                'objective': {},
                'steps': steps,
                'independent_validation': {'valid': False, 'violations': [f'Greedy failed to place mandatory task {task["id"]}']},
            }

    ok, actions, events, obj, violations = forward_eval(snapshot, steps, idx=idx)
    return {
        'status': 'FEASIBLE' if ok else 'NO_SOLUTION_WITHIN_BUDGET',
        'engine': 'greedy_baseline',
        'elapsed_s': time.perf_counter() - started,
        'actions': actions if ok else [],
        'task_events': events if ok else {},
        'objective': obj if ok else {},
        'steps': steps if ok else [],
        'independent_validation': {'valid': ok, 'violations': violations, 'tolerance': 1e-7},
    }


def enumerate_exact_oracle(
    snapshot: dict[str, Any],
    *,
    max_tasks: int = 6,
    allow_relay: bool = True,
) -> dict[str, Any]:
    """Exhaustive exact enumeration oracle for tiny instances (zero ortools dependency).

    Enumerates all valid subsets of optional tasks, all topological task permutations,
    all compatible (vehicle, tool, relay_vehicle, loaded_path) assignments, evaluating each
    in exact float64 via forward_eval() + audit().
    """
    started = time.perf_counter()
    validate_plant_problem(snapshot)
    idx = index_snapshot(snapshot)
    tasks = snapshot['tasks']
    if len(tasks) > max_tasks:
        raise ValueError(f'enumerate_exact_oracle supports at most {max_tasks} tasks (got {len(tasks)})')

    mandatory_ids = [t['id'] for t in tasks if t['mandatory']]
    optional_ids = [t['id'] for t in tasks if not t['mandatory']]

    # Precompute per-task choices: (vehicle_id, tool_id, relay_vehicle_id, loaded_path_id)
    task_choices: dict[str, list[tuple[str, str | None, str | None, str | None]]] = {}
    for task in tasks:
        jid = task['id']
        compat_v = compatible_vehicles_for_task(snapshot, task, idx)
        needs_tool = task['required_tool_type'] is not None or task['compatible_tool_ids'] is not None
        compat_t = compatible_tools_for_task(snapshot, task, idx) if needs_tool else [None]
        opts: list[tuple[str, str | None, str | None, str | None]] = []
        for vid in compat_v:
            veh = idx['vehicles'][vid]
            if task['orig_id'] == task['dest_id']:
                loaded_paths: list[str | None] = [None]
            else:
                loaded_paths = [p['path_id'] for p in idx['confirmed_by_key'].get((vid, task['orig_id'], task['dest_id'], 'loaded'), [])]
            for tid in compat_t:
                tool_obj = idx['tools'][tid] if tid is not None else None
                if not is_vehicle_tool_task_compatible(veh, tool_obj, task):
                    continue
                relays: list[str | None] = [None]
                if allow_relay and tool_obj is not None:
                    relays.extend([rv for rv in tool_obj['compatible_vehicle_ids'] if rv != vid])
                for rvid in relays:
                    for lpid in loaded_paths:
                        opts.append((vid, tid, rvid, lpid))
        task_choices[jid] = opts

    best_score: tuple[float, ...] | None = None
    best_bundle: tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, float | int]] | None = None
    evaluated = 0
    pure_feasibility = len(snapshot.get('objectives', [])) == 0

    for r in range(len(optional_ids), -1, -1):
        for opt_subset in itertools.combinations(optional_ids, r):
            chosen_set = set(mandatory_ids) | set(opt_subset)
            # Predecessor closure check
            if any(any(p['task_id'] not in chosen_set for p in idx['tasks'][jid]['predecessors']) for jid in chosen_set):
                continue
            if any(len(task_choices[jid]) == 0 for jid in chosen_set):
                continue
            for perm in itertools.permutations(sorted(chosen_set)):
                # Check topological validity of perm
                pos = {jid: i for i, jid in enumerate(perm)}
                if any(any(pos[p['task_id']] > pos[jid] for p in idx['tasks'][jid]['predecessors']) for jid in perm):
                    continue
                for combo in itertools.product(*(task_choices[jid] for jid in perm)):
                    evaluated += 1
                    steps = [
                        {
                            'task_id': jid,
                            'vehicle_id': c[0],
                            'tool_id': c[1],
                            'relay_vehicle_id': c[2],
                            'loaded_path_id': c[3],
                        }
                        for jid, c in zip(perm, combo)
                    ]
                    ok, actions, events, obj, _ = forward_eval(snapshot, steps, idx=idx)
                    if ok:
                        score = _objective_tuple(snapshot, obj)
                        if best_score is None or score < best_score:
                            best_score = score
                            best_bundle = (actions, events, obj)
                        if pure_feasibility:
                            break
                if pure_feasibility and best_bundle is not None:
                    break
            if pure_feasibility and best_bundle is not None:
                break
        if pure_feasibility and best_bundle is not None:
            break

    blockers = classify_unknown_blockers(snapshot)
    # Check whether transfer path choices are uniquely determined (if multiple empty/empty_with_tool paths
    # exist for the same (vid, u, w), forward_eval's earliest-arrival rule restricts the search space).
    multi_transfer_paths = any(
        len(plist) > 1
        for (vid, u, w, lstate), plist in idx['confirmed_by_key'].items()
        if lstate in ('empty', 'empty_with_tool')
    )
    has_closures = any(bool(p.get('timed_segments')) for p in snapshot['routing'])
    has_non_earliest_objective = any(
        obj['sense'] == 'max' and obj['metric'] in ('makespan_unload_end', 'total_travel_s')
        for obj in snapshot.get('objectives', [])
    )
    oracle_exact = (not multi_transfer_paths) and (not has_closures) and (not has_non_earliest_objective) and allow_relay
    scope = {
        'oracle': 'enumerate_exact_oracle',
        'exact_model': oracle_exact,
        'oracle_scope': 'exhaustive_all_choices' if oracle_exact else 'restricted_earliest_time_and_transfer_policy',
        'evaluated_candidates': evaluated,
        'allow_relay': allow_relay,
        'unknowns_unused': best_bundle is not None and blockers['has_unknowns'],
    }
    if best_bundle is not None:
        actions, events, obj = best_bundle
        val_report, events, obj = audit(snapshot, actions, reported_task_events=events, reported_objective=obj)
        out_status = 'FEASIBLE' if (pure_feasibility or not oracle_exact) else 'PROVEN_OPTIMAL'
        return {
            'status': out_status,
            'engine': 'enumerate_exact_oracle',
            'elapsed_s': time.perf_counter() - started,
            'scope': scope,
            'actions': actions,
            'task_events': events,
            'objective': obj,
            'independent_validation': val_report,
            'unknown_blockers': blockers if blockers['has_unknowns'] else None,
        }

    if blockers['has_unknowns']:
        status = 'UNKNOWN_DEPENDENT'
    elif oracle_exact:
        status = 'GLOBAL_MODEL_INFEASIBLE'
    else:
        status = 'SUBSPACE_INFEASIBLE'
    return {
        'status': status,
        'engine': 'enumerate_exact_oracle',
        'elapsed_s': time.perf_counter() - started,
        'scope': scope,
        'actions': [],
        'task_events': {},
        'objective': {},
        'independent_validation': {'valid': False, 'violations': ['No feasible schedule found'], 'tolerance': 1e-7},
        'unknown_blockers': blockers if blockers['has_unknowns'] else None,
    }
