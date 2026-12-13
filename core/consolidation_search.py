"""Bounded pickup/delivery event search; each physical movement is recorded once.

The incumbent is the existing CP-SAT unit-load solution. Beam search explores
multi-order routes in original units. It never claims global optimality or
infeasibility. Tool locations remain independent of vehicle locations.
"""
from __future__ import annotations

from copy import deepcopy
import math
import time

from plant_problem import (classify_unknown_blockers, compile_plant_problem,
                           compatible_tools_for_task, compatible_vehicles_for_task,
                           index_snapshot, validate_plant_problem)
from core.consolidation_validation import audit_consolidated
from core.plant_math import _objective_tuple, earliest_valid_departure


def _audit_consolidated_snapshot(snapshot, actions):
    try:
        validate_plant_problem(snapshot)
    except Exception as exc:
        return ({'valid': False, 'violations': [f'Invalid snapshot: {exc}'], 'tolerance': 1e-7}, {}, {})
    return audit_consolidated(snapshot, actions, index_snapshot(snapshot))

def action_tools(action):
    return action.get('tool_ids', [action['tool_id']] if action.get('tool_id') else [])


def annotate_actions(snapshot, actions):
    """Also accepts the legacy singleton ledger, preserving its physical actions."""
    result = deepcopy(actions)
    cargo = {v['id']: set() for v in snapshot['vehicles']}
    masses = {j['id']: j['cargo_mass_kg'] for j in snapshot['tasks']}
    for a in result:
        aboard = cargo[a['vehicle_id']]
        jid = a.get('task_id')
        a.setdefault('tool_ids', action_tools(a))
        if a['kind'] == 'load':
            aboard.add(jid)
        if a['kind'] == 'move_loaded':
            a.setdefault('task_ids', sorted(aboard))
        if a['kind'] == 'unload':
            aboard.discard(jid)
        a['onboard_task_ids'] = sorted(aboard)
        a['load_kg'] = sum(masses[j] for j in aboard)
    return result


def summarize_trips(actions):
    """A trip starts when an empty vehicle loads, and ends when it is empty again."""
    trips, active = [], {}
    for a in actions:
        vid = a['vehicle_id']
        if a['kind'] == 'load' and vid not in active:
            active[vid] = {'trip_id': f'TRIP_{len(trips) + len(active) + 1:04d}',
                           'vehicle_id': vid, 'task_ids': [], 'stops': [],
                           't_start': a['t_start'], 'peak_load_kg': 0.0, 'distance_m': 0.0}
        trip = active.get(vid)
        if trip is None:
            continue
        a['trip_id'] = trip['trip_id']
        trip['peak_load_kg'] = max(trip['peak_load_kg'], a.get('load_kg', 0.0))
        trip['distance_m'] += a.get('distance_m', 0.0)
        if a['kind'] in ('load', 'unload'):
            if a['kind'] == 'load':
                trip['task_ids'].append(a['task_id'])
            trip['stops'].append({'kind': a['kind'], 'loc_id': a['to_loc_id'],
                                  'task_id': a['task_id'], 't_start': a['t_start'],
                                  't_end': a['t_end'], 'load_kg': a['load_kg']})
        if a['kind'] == 'unload' and not a.get('onboard_task_ids'):
            trip['t_end'] = a['t_end']
            trips.append(trip)
            del active[vid]
    return trips


class EventSearch:
    def __init__(self, snapshot, deadline, width=48):
        self.snapshot = snapshot
        self.idx = index_snapshot(snapshot)
        self.deadline = deadline
        self.width = width
        self.expanded = 0
        self.generated = 0
        self.expired = False
        self.task_ids = sorted(self.idx['tasks'])
        self.mandatory = {j['id'] for j in snapshot['tasks'] if j['mandatory']}
        self.compat = {j['id']: compatible_vehicles_for_task(snapshot, j, self.idx)
                       for j in snapshot['tasks']}
        self.tool_compat = {j['id']: compatible_tools_for_task(snapshot, j, self.idx)
                            for j in snapshot['tasks']}

    def initial(self):
        return {'vehicles': {v['id']: [v['init_loc_id'], v['init_avail_s'], {}, []]
                              for v in self.snapshot['vehicles']},
                'tools': {h['id']: [h['init_loc_id'], h['init_avail_s']]
                          for h in self.snapshot['carrier_tools']},
                'done': {}, 'loads': {}, 'actions': [], 'distance': 0.0}

    def owner(self, state, tid):
        return next((vid for vid, v in state['vehicles'].items() if tid in v[2].values()), None)

    def capacity(self, cargo, tids, vid):
        vehicle = self.idx['vehicles'][vid]
        mass = sum(self.idx['tasks'][j]['cargo_mass_kg'] for j in cargo)
        gross = mass
        for tid in tids:
            tool = self.idx['tools'][tid]
            if vid not in tool['compatible_vehicle_ids']:
                return False
            if vehicle['compatible_tool_types'] is not None and tool['type_id'] not in vehicle['compatible_tool_types']:
                return False
            net = sum(self.idx['tasks'][j]['cargo_mass_kg'] for j, h in cargo.items() if h == tid)
            if net > tool['net_capacity_kg'] + 1e-9:
                return False
            if vehicle['includes_tool_tare']:
                gross += tool['tare_kg']
        return gross <= vehicle['capacity_kg'] + 1e-9

    def location_ok(self, loc, vid, tids):
        target = self.idx['locations'][loc]
        return (target['access_status'] == 'confirmed'
                and (target['allowed_vehicle_ids'] is None or vid in target['allowed_vehicle_ids'])
                and (target['allowed_tool_types'] is None
                     or all(self.idx['tools'][h]['type_id'] in target['allowed_tool_types'] for h in tids)))

    def add(self, state, vid, kind, target, start, end, tids, jid=None, path=None):
        v = state['vehicles'][vid]
        if end > self.snapshot['horizon']['end_s'] + 1e-9:
            return False
        a = {'action_id': f'EV_{len(state["actions"]) + 1:05d}', 'kind': kind,
             'vehicle_id': vid, 'tool_id': (state['loads'][jid][1] if jid else (tids[0] if len(tids) == 1 else None)),
             'tool_ids': sorted(tids), 'task_id': jid, 'from_loc_id': v[0],
             'to_loc_id': target, 't_start': start, 't_end': end,
             'distance_m': path['distance_m'] if path else 0.0,
             'path_id': path['path_id'] if path else None}
        if kind == 'move_loaded':
            a['task_ids'] = sorted(v[2])
        a['onboard_task_ids'] = sorted(v[2])
        a['load_kg'] = sum(self.idx['tasks'][j]['cargo_mass_kg'] for j in v[2])
        state['actions'].append(a)
        state['distance'] += a['distance_m']
        v[0], v[1], v[3] = target, end, sorted(tids)
        for tid in tids:
            state['tools'][tid] = [target, end]
        return True

    def move(self, state, vid, target, extra_tools=(), path_rank=0, terminal=False):
        v = state['vehicles'][vid]
        tids = sorted({h for h in v[2].values() if h is not None} | set(extra_tools))
        if not self.capacity(v[2], tids, vid) or not self.location_ok(target, vid, tids):
            return False
        ready = v[1]
        for h in tids:
            if state['tools'][h][0] != v[0] or self.owner(state, h) not in (None, vid):
                return False
            ready = max(ready, state['tools'][h][1])
        if v[0] == target:
            v[1] = ready
            v[3] = tids
            return True
        load_state = 'loaded' if v[2] else ('empty_with_tool' if tids else 'empty')
        paths = self.idx['confirmed_by_key'].get((vid, v[0], target, load_state), [])
        feasible = []
        for p in paths:
            departure = earliest_valid_departure(ready, p, self.idx['vehicles'][vid]['shift_windows'])
            if departure is not None:
                feasible.append((departure + p['travel_s'], p['distance_m'], p['path_id'], departure, p))
        feasible.sort(key=(lambda x: (x[1], x[0], x[2])) if path_rank else (lambda x: x[:3]))
        if not feasible:
            return False
        arrival, _, _, departure, p = feasible[0]
        kind = 'move_loaded' if v[2] else ('move_with_empty_tool' if tids else 'move_empty')
        if terminal:
            kind = 'return_depot'
        return self.add(state, vid, kind, target, departure, arrival, tids, path=p)

    def service_time(self, earliest, duration, vehicle_windows, location_windows):
        # Intersection of finite, sorted window lists; no open-ended retry loop.
        for a, b in vehicle_windows:
            for c, d in location_windows:
                start = max(earliest, a, c)
                if start + duration <= min(b, d) + 1e-9:
                    return start
        return None

    def event(self, state, vid, jid, load, tid, keep_empty, path_rank):
        s = deepcopy(state)
        v = s['vehicles'][vid]
        j = self.idx['tasks'][jid]
        carried = {h for h in v[2].values() if h is not None}
        extra = {h for h in v[3] if self.owner(s, h) is None
                 and s['tools'][h][0] == v[0]} if keep_empty else set()
        if load and tid is not None:
            owner = self.owner(s, tid)
            if owner not in (None, vid):
                return None
            if s['tools'][tid][0] != v[0]:
                if not self.move(s, vid, s['tools'][tid][0], extra, path_rank):
                    return None
                extra = set()  # Empty tools left at their previous location.
            extra.add(tid)
        target = j['orig_id'] if load else j['dest_id']
        if not self.move(s, vid, target, extra, path_rank):
            return None
        tids = sorted(carried | extra)
        if not self.location_ok(target, vid, tids):
            return None
        earliest = v[1]
        if load:
            if any(p['task_id'] not in s['done'] for p in j['predecessors']):
                return None
            earliest = max(earliest, j['release_s'],
                           max((s['done'][p['task_id']] + p['lag_s'] for p in j['predecessors']), default=earliest))
            v[2][jid] = tid
            s['loads'][jid] = [vid, tid]
        elif v[2].get(jid, object()) != tid:
            return None
        if not self.capacity(v[2], tids, vid):
            return None
        duration = j['load_s'] if load else j['unload_s']
        start = self.service_time(earliest, duration, self.idx['vehicles'][vid]['shift_windows'],
                                  self.idx['locations'][target]['open_windows'])
        if start is None:
            return None
        end = start + duration
        if (load and j['due_event'] == 'load_start' and start > j['due_s'] + 1e-9
                or not load and j['due_event'] == 'unload_end' and end > j['due_s'] + 1e-9):
            return None
        if not load:
            del v[2][jid]
            s['done'][jid] = end
        if not self.add(s, vid, 'load' if load else 'unload', target, start, end, tids, jid=jid):
            return None
        return s

    def finish(self, state):
        if not self.mandatory <= state['done'].keys() or any(v[2] for v in state['vehicles'].values()):
            return None
        s = deepcopy(state)
        used_tools = {h for a in s['actions'] for h in a['tool_ids']}
        for h in sorted(used_tools):
            tool = self.idx['tools'][h]
            if tool['terminal_policy'] != 'return_loc' or s['tools'][h][0] == tool['return_loc_id']:
                continue
            candidates = []
            for vid in tool['compatible_vehicle_ids']:
                candidate = deepcopy(s)
                if (self.move(candidate, vid, candidate['tools'][h][0])
                        and self.move(candidate, vid, tool['return_loc_id'], [h], terminal=True)):
                    candidates.append(candidate)
            if not candidates:
                return None
            s = min(candidates, key=lambda c: (max(v[1] for v in c['vehicles'].values()), c['distance']))
        used = {a['vehicle_id'] for a in s['actions']}
        for vid in sorted(used):
            vehicle = self.idx['vehicles'][vid]
            if vehicle['terminal_policy'] == 'return_loc' and not self.move(s, vid, vehicle['return_loc_id'], terminal=True):
                return None
        report, events, objective = audit_consolidated(self.snapshot, s['actions'], self.idx)
        return (s['actions'], events, objective, report) if report['valid'] else None

    def rank(self, state):
        # Optimistic direct completion estimates guide search, never prove bounds.
        estimates = list(state['done'].values())
        for j in self.snapshot['tasks']:
            jid = j['id']
            if jid in state['done'] or not j['mandatory']:
                continue
            estimates_j = []
            for vid in self.compat[jid]:
                loc, available, cargo, _ = state['vehicles'][vid]
                if jid in state['loads'] and jid not in cargo:
                    continue
                source = loc if jid in cargo else j['orig_id']
                paths = self.idx['confirmed_by_key'].get((vid, source, j['dest_id'], 'loaded'), [])
                travel = min((p['travel_s'] for p in paths), default=0.0)
                estimates_j.append(max(available, j['release_s']) + travel + j['unload_s']
                                   + (0 if jid in cargo else j['load_s']))
            estimates.append(min(estimates_j, default=math.inf))
        optional = sum(self.idx['tasks'][j]['priority_weight'] for j in state['loads']
                       if not self.idx['tasks'][j]['mandatory'])
        proxy = {'makespan_unload_end': max(estimates, default=0.0),
                 'total_distance_m': state['distance'], 'empty_distance_m': sum(
                     a['distance_m'] for a in state['actions'] if a['kind'] in ('move_empty', 'move_with_empty_tool', 'return_depot')),
                 'total_travel_s': sum(a['t_end'] - a['t_start'] for a in state['actions'] if a.get('path_id')),
                 'max_optional_weight': optional,
                 'used_vehicles': len({a['vehicle_id'] for a in state['actions']})}
        return _objective_tuple(self.snapshot, proxy) + (state['distance'], max(estimates, default=0.0))

    def fingerprint(self, s):
        return (tuple(sorted(s['done'].items())), tuple(sorted(s['loads'])),
                tuple((vid, v[0], round(v[1], 7), tuple(sorted(v[2].items())), tuple(v[3]))
                      for vid, v in sorted(s['vehicles'].items())),
                tuple((h, x[0], round(x[1], 7)) for h, x in sorted(s['tools'].items())), round(s['distance'], 7))

    def run(self):
        frontier = [self.initial()]
        best = None
        for _ in range(2 * len(self.task_ids) + 1):
            next_states = {}
            for state in frontier:
                if time.perf_counter() >= self.deadline:
                    self.expired = True
                    break
                self.expanded += 1
                candidate = self.finish(state)
                if candidate and (best is None or self.score(candidate[2]) < self.score(best[2])):
                    best = candidate
                for vid, v in state['vehicles'].items():
                    events = [(j, False, h) for j, h in v[2].items()]
                    for jid in self.task_ids:
                        if jid in state['loads'] or vid not in self.compat[jid]:
                            continue
                        j = self.idx['tasks'][jid]
                        if any(p['task_id'] not in state['done'] for p in j['predecessors']):
                            continue
                        needs_tool = j['required_tool_type'] is not None or j['compatible_tool_ids'] is not None
                        events.extend((jid, True, h) for h in (self.tool_compat[jid] if needs_tool else [None]))
                    for jid, load, tid in events:
                        if time.perf_counter() >= self.deadline:
                            self.expired = True
                            break
                        for keep in ((False, True) if v[3] else (False,)):
                            for path_rank in (0, 1):
                                child = self.event(state, vid, jid, load, tid, keep, path_rank)
                                self.generated += 1
                                if child is not None:
                                    next_states.setdefault(self.fingerprint(child), child)
            if self.expired or not next_states:
                break
            ranked = sorted(next_states.values(), key=self.rank)
            # Reserve diversity across completed/onboard counts; a serial prefix
            # must not crowd all load-before-delivery prefixes out of the beam.
            buckets = {}
            for s in ranked:
                key = (len(s['done']), sum(len(v[2]) for v in s['vehicles'].values()))
                buckets.setdefault(key, []).append(s)
            frontier = []
            while buckets and len(frontier) < self.width:
                for key in list(buckets):
                    frontier.append(buckets[key].pop(0))
                    if not buckets[key]:
                        del buckets[key]
                    if len(frontier) >= self.width:
                        break
        return best

    def score(self, objective):
        return _objective_tuple(self.snapshot, objective) + (objective['total_distance_m'], objective['makespan_unload_end'])




def solve_consolidated_with_incumbent(snapshot, options, run_id, started, wall_deadline=None, *, unit_solver, build_base_result):
    deadline = min(wall_deadline or math.inf, started + float(options['time_limit_s']))
    # Preserve the legacy solution as an incumbent without changing source inputs.
    legacy_raw = deepcopy(snapshot)
    legacy_raw['features']['consolidation'] = False
    legacy = compile_plant_problem(legacy_raw)
    legacy_budget = max(0.01, min(1.5, (deadline - time.perf_counter()) * 0.3))
    baseline = unit_solver(legacy, {**options, 'time_limit_s': legacy_budget,
                              'diagnostics_root': None}, wall_deadline=min(deadline, time.perf_counter() + legacy_budget))
    search = EventSearch(snapshot, deadline, width=int(options.get('consolidation_beam_width', 48)))
    best = None
    source = None
    if baseline.get('independent_validation', {}).get('valid'):
        actions = annotate_actions(snapshot, baseline['actions'])
        report, events, objective = _audit_consolidated_snapshot(snapshot, actions)
        if report['valid']:
            best = (actions, events, objective, report)
            source = 'unit_load_incumbent'
    # Construct a complete route before spending the remaining budget widening
    # prefixes. This gives larger inputs a usable consolidated incumbent early.
    quick = EventSearch(snapshot, deadline, width=1)
    candidate = quick.run()
    if candidate and (best is None or search.score(candidate[2]) < search.score(best[2])):
        best, source = candidate, 'pickup_delivery_event_search'
    candidate = search.run()
    if candidate and (best is None or search.score(candidate[2]) < search.score(best[2])):
        best, source = candidate, 'pickup_delivery_event_search'
    scope = {'model': 'multi_order_pickup_delivery_beam', 'exact_model': False,
             'optimality_proven': False, 'candidate_paths_pruned': True,
             'search_complete': False, 'incumbent_source': source,
             'consolidation': True, 'multi_pickup': True, 'multi_delivery': True,
             'beam_width': search.width, 'budget_exhausted': search.expired}
    blockers = classify_unknown_blockers(snapshot)
    scope['unknowns_unused'] = best is not None and blockers['has_unknowns']
    diagnostics = {'expanded_states': search.expanded + quick.expanded,
                   'generated_events': search.generated + quick.generated,
                   'unit_load_status': baseline['status'], 'unit_load_objective': baseline.get('objective', {})}
    if best is None:
        return build_base_result(snapshot, run_id, 'UNKNOWN_DEPENDENT' if blockers['has_unknowns'] else 'NO_SOLUTION_WITHIN_BUDGET', started, options,
                                  scope=scope, diagnostics=diagnostics,
                                  unknown_blockers=blockers if blockers['has_unknowns'] else None,
                                  validation={'valid': False, 'violations': ['No audited plan found in the bounded search'], 'tolerance': 1e-7})
    actions, events, objective, report = best
    trips = summarize_trips(actions)
    result = build_base_result(snapshot, run_id, 'FEASIBLE', started, options,
                                scope=scope, diagnostics=diagnostics, actions=actions,
                                task_events=events, objective=objective, validation=report)
    result['unknown_blockers'] = blockers if blockers['has_unknowns'] else None
    result['trips'] = trips
    result['delivery_summary'] = {'order_count': len(events), 'trip_count': len(trips),
                                  'consolidated_trip_count': sum(len(t['task_ids']) > 1 for t in trips)}
    return result
