"""Independent original-unit ledger audit for consolidated pickup/delivery.

No solver imports and no reliance on the search's capacity or state functions.
"""
from __future__ import annotations

from plant_problem import compatible_tools_for_task, compatible_vehicles_for_task
from core.plant_math import (VALID_ACTION_KINDS, _is_finite, _recompute_objective,
                             interval_in_windows, path_respects_closures)


def audit_consolidated(snapshot, actions, idx, *, reported_task_events=None,
                       reported_objective=None, tol=1e-7, check_mandatory=True):
    violations, events = [], {}
    vehicle_actions = {v: [] for v in idx['vehicles']}
    tool_actions = {h: [] for h in idx['tools']}
    identifiers = set()
    for seq, a in enumerate(actions):
        if not isinstance(a, dict):
            violations.append(f'actions[{seq}] must be an object')
            continue
        aid = a.get('action_id')
        if not isinstance(aid, str) or not aid or aid in identifiers:
            violations.append(f'Invalid or duplicate action_id: {aid}')
        identifiers.add(str(aid))
        valid = (a.get('kind') in VALID_ACTION_KINDS
                 and a.get('vehicle_id') in idx['vehicles']
                 and a.get('from_loc_id') in idx['locations']
                 and a.get('to_loc_id') in idx['locations']
                 and all(_is_finite(a.get(k)) for k in ('t_start', 't_end', 'distance_m')))
        tids = a.get('tool_ids')
        if not isinstance(tids, list) or any(not isinstance(h, str) or h not in idx['tools'] for h in tids):
            valid = False
        elif len(tids) != len(set(tids)):
            valid = False
        if not valid:
            violations.append(f'Action {aid} has invalid kind, resource, location, tool_ids, or numeric fields')
            continue
        if a['t_start'] > a['t_end'] + tol or a['distance_m'] < -tol:
            violations.append(f'Action {aid} has negative duration or distance')
        if a['t_start'] < snapshot['horizon']['origin_s'] - tol or a['t_end'] > snapshot['horizon']['end_s'] + tol:
            violations.append(f'Action {aid} outside planning horizon')
        if a.get('tool_id') is not None and a['tool_id'] not in tids:
            violations.append(f'Action {aid} tool_id missing from tool_ids')
        vehicle_actions[a['vehicle_id']].append((seq, a))
        for h in tids:
            tool_actions[h].append((seq, a))
    if violations:
        return {'valid': False, 'violations': violations, 'tolerance': tol}, {}, {}

    seen_loads, seen_unloads = set(), set()
    for vid, ordered in vehicle_actions.items():
        ordered.sort(key=lambda pair: (pair[1]['t_start'], pair[0]))
        vehicle = idx['vehicles'][vid]
        location, available = vehicle['init_loc_id'], vehicle['init_avail_s']
        cargo = {}  # task -> assigned tool (None means no tool needed)
        last_arrival = {}
        departures = {}
        for _, a in ordered:
            aid, kind = a['action_id'], a['kind']
            start, end = a['t_start'], a['t_end']
            tids = a['tool_ids']
            jid = a.get('task_id')
            if start < available - tol:
                violations.append(f'Vehicle {vid} overlap before {aid}')
            if a['from_loc_id'] != location:
                violations.append(f'Vehicle {vid} spatial discontinuity before {aid}')
            if not interval_in_windows(start, end, vehicle['shift_windows'], tol):
                violations.append(f'Action {aid} outside vehicle shift windows')
            for loc_id in (a['from_loc_id'], a['to_loc_id']):
                loc = idx['locations'][loc_id]
                if loc['access_status'] != 'confirmed':
                    violations.append(f'Action {aid} uses unconfirmed location {loc_id}')
                if loc['allowed_vehicle_ids'] is not None and vid not in loc['allowed_vehicle_ids']:
                    violations.append(f'Action {aid} vehicle not allowed at {loc_id}')
                if loc['allowed_tool_types'] is not None and any(idx['tools'][h]['type_id'] not in loc['allowed_tool_types'] for h in tids):
                    violations.append(f'Action {aid} tool not allowed at {loc_id}')
            for h in tids:
                tool = idx['tools'][h]
                if vid not in tool['compatible_vehicle_ids'] or (vehicle['compatible_tool_types'] is not None
                        and tool['type_id'] not in vehicle['compatible_tool_types']):
                    violations.append(f'Action {aid} incompatible vehicle/tool {h}')
            for h in cargo.values():
                if h is not None and h not in tids:
                    violations.append(f'Action {aid} left an occupied tool behind: {h}')
            before_mass = sum(idx['tasks'][j]['cargo_mass_kg'] for j in cargo)
            before_gross = before_mass + (sum(idx['tools'][h]['tare_kg'] for h in tids)
                                         if vehicle['includes_tool_tare'] else 0.0)
            if before_gross > vehicle['capacity_kg'] + tol:
                violations.append(f'Action {aid} exceeds vehicle capacity before service')

            moving = kind in ('move_loaded', 'move_empty', 'move_with_empty_tool', 'return_depot')
            if moving:
                expected_state = 'loaded' if cargo else ('empty_with_tool' if tids else 'empty')
                expected_kind = 'move_loaded' if cargo else ('move_with_empty_tool' if tids else 'move_empty')
                if kind != expected_kind and not (kind == 'return_depot' and not cargo):
                    violations.append(f'Action {aid} incorrect load-state kind')
                if cargo and a.get('task_ids') != sorted(cargo):
                    violations.append(f'Action {aid} task_ids do not match actual onboard orders')
                path = idx['paths_by_id'].get(a.get('path_id'))
                if a['from_loc_id'] == a['to_loc_id'] and path is None:
                    if abs(end - start) > tol or abs(a['distance_m']) > tol:
                        violations.append(f'Action {aid} nonzero same-location movement')
                elif path is None:
                    violations.append(f'Action {aid} unknown path')
                else:
                    if (path['vehicle_id'], path['from_loc_id'], path['to_loc_id'], path['load_state'], path['status']) != (
                            vid, a['from_loc_id'], a['to_loc_id'], expected_state, 'confirmed'):
                        violations.append(f'Action {aid} path/load-state mismatch')
                    if abs(end - start - path['travel_s']) > tol or abs(a['distance_m'] - path['distance_m']) > tol:
                        violations.append(f'Action {aid} path duration/distance mismatch')
                    if not path_respects_closures(start, path, tol):
                        violations.append(f'Action {aid} violates a timed closure')
                for onboard in cargo:
                    departures.setdefault(onboard, start)
                    last_arrival[onboard] = end
            else:
                if a['from_loc_id'] != a['to_loc_id'] or abs(a['distance_m']) > tol:
                    violations.append(f'Stationary action {aid} moves or has a distance')
                if kind in ('load', 'unload'):
                    task = idx['tasks'].get(jid)
                    if task is None:
                        violations.append(f'Action {aid} unknown service task {jid}')
                        continue
                    tool_id = a.get('tool_id')
                    required = task['required_tool_type'] is not None or task['compatible_tool_ids'] is not None
                    if required != (tool_id is not None):
                        violations.append(f'Task {jid} missing/unrequested assigned tool')
                    if required and tool_id not in compatible_tools_for_task(snapshot, task, idx):
                        violations.append(f'Task {jid} incompatible assigned tool')
                    if vid not in compatible_vehicles_for_task(snapshot, task, idx):
                        violations.append(f'Task {jid} incompatible assigned vehicle')
                    expected_loc = task['orig_id'] if kind == 'load' else task['dest_id']
                    if location != expected_loc:
                        violations.append(f'Task {jid} wrong {kind} location')
                    duration = task['load_s'] if kind == 'load' else task['unload_s']
                    if end - start < duration - tol:
                        violations.append(f'Task {jid} insufficient {kind} time')
                    if not interval_in_windows(start, end, idx['locations'][expected_loc]['open_windows'], tol):
                        violations.append(f'Task {jid} {kind} outside location windows')
                    if kind == 'load':
                        if jid in seen_loads:
                            violations.append(f'Task {jid} loaded twice')
                        seen_loads.add(jid)
                        cargo[jid] = tool_id
                        if start < task['release_s'] - tol or (task['due_event'] == 'load_start' and start > task['due_s'] + tol):
                            violations.append(f'Task {jid} violates pickup time window')
                        events[jid] = {'vehicle_id': vid, 'tool_id': tool_id,
                                       't_load_start': start, 't_load_end': end}
                    else:
                        if jid not in cargo or cargo.get(jid) != tool_id or jid in seen_unloads:
                            violations.append(f'Task {jid} unloaded without its matching onboard load')
                        seen_unloads.add(jid)
                        cargo.pop(jid, None)
                        if task['due_event'] == 'unload_end' and end > task['due_s'] + tol:
                            violations.append(f'Task {jid} delivered late')
                        ev = events.get(jid)
                        if ev is None or ev['vehicle_id'] != vid:
                            violations.append(f'Task {jid} changed vehicle or lacks pickup')
                        else:
                            if task['orig_id'] != task['dest_id'] and jid not in departures:
                                violations.append(f'Task {jid} has no physical loaded transport')
                            ev.update(t_depart=departures.get(jid, ev['t_load_end']),
                                      t_arrive=last_arrival.get(jid, ev['t_load_end']),
                                      t_unload_start=start, t_unload_end=end)
            # Recompute cargo totals after every event, not from claimed load_kg.
            mass = sum(idx['tasks'][j]['cargo_mass_kg'] for j in cargo)
            gross = mass + (sum(idx['tools'][h]['tare_kg'] for h in tids) if vehicle['includes_tool_tare'] else 0.0)
            if gross > vehicle['capacity_kg'] + tol:
                violations.append(f'Action {aid} exceeds combined vehicle capacity')
            for h in tids:
                net = sum(idx['tasks'][j]['cargo_mass_kg'] for j, tool_id in cargo.items() if tool_id == h)
                if net > idx['tools'][h]['net_capacity_kg'] + tol:
                    violations.append(f'Action {aid} exceeds combined tool capacity {h}')
            if a.get('onboard_task_ids') != sorted(cargo) or not _is_finite(a.get('load_kg')) or abs(a['load_kg'] - mass) > tol:
                violations.append(f'Action {aid} incorrect onboard/load summary')
            location, available = a['to_loc_id'], end
        if cargo:
            violations.append(f'Vehicle {vid} ended with undelivered orders')
        if ordered and vehicle['terminal_policy'] == 'return_loc' and location != vehicle['return_loc_id']:
            violations.append(f'Vehicle {vid} did not return to its required location')

    # Tool movement and availability are checked across all vehicles.
    for h, ordered in tool_actions.items():
        tool = idx['tools'][h]
        location, available = tool['init_loc_id'], tool['init_avail_s']
        ordered.sort(key=lambda pair: (pair[1]['t_start'], pair[0]))
        for _, a in ordered:
            if a['t_start'] < available - tol or a['from_loc_id'] != location:
                violations.append(f'Tool {h} overlaps or has spatial discontinuity at {a["action_id"]}')
            location, available = a['to_loc_id'], a['t_end']
        if ordered and tool['terminal_policy'] == 'return_loc' and location != tool['return_loc_id']:
            violations.append(f'Tool {h} did not return to its required location')
        reservations = [(ev['t_load_start'], ev['t_unload_end'], ev['vehicle_id'])
                        for ev in events.values() if ev.get('tool_id') == h and 't_unload_end' in ev]
        for start, end, vid in reservations:
            for _, a in ordered:
                if a['vehicle_id'] != vid and a['t_start'] < end - tol and start < a['t_end'] - tol:
                    violations.append(f'Tool {h} used by another vehicle while carrying an order')

    completed = {j: ev for j, ev in events.items() if 't_unload_end' in ev}
    for jid, task in idx['tasks'].items():
        if jid not in completed:
            if (check_mandatory and task['mandatory']) or jid in seen_loads:
                violations.append(f'Task {jid} is not delivered')
            continue
        ev = completed[jid]
        for pred in task['predecessors']:
            prev = completed.get(pred['task_id'])
            if prev is None or ev['t_load_start'] < prev['t_unload_end'] + pred['lag_s'] - tol:
                violations.append(f'Task {jid} violates predecessor {pred["task_id"]}')
    objective = _recompute_objective(snapshot, actions, completed, idx)
    if reported_task_events is not None:
        if set(reported_task_events) != set(completed):
            violations.append('reported_task_events keys mismatch')
        for jid, ev in completed.items():
            reported = reported_task_events.get(jid, {})
            for key in ('vehicle_id', 'tool_id', 't_load_start', 't_depart', 't_arrive', 't_unload_start', 't_unload_end'):
                actual = ev[key]
                value = reported.get(key)
                if (key in ('vehicle_id', 'tool_id') and actual != value
                        or key not in ('vehicle_id', 'tool_id') and (not _is_finite(value) or abs(actual - value) > tol)):
                    violations.append(f'reported_task_events[{jid}].{key} mismatch')
    if reported_objective is not None:
        for key, value in objective.items():
            if key in reported_objective and (not _is_finite(reported_objective[key]) or abs(value - reported_objective[key]) > tol):
                violations.append(f'reported_objective.{key} mismatch')
    return {'valid': not violations, 'violations': violations, 'tolerance': tol}, completed, objective