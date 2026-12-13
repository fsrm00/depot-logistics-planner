"""Business regressions for consolidated, paired multi-stop pickup/delivery."""
from copy import deepcopy
import itertools
import json
from pathlib import Path
import random
import tempfile
import unittest

from plant_problem import compile_plant_problem, CORE_RULES
from plant_validation import audit
from solvers.cpsat_adapter import solve


def fixture(origins=('仓库', '仓库'), destinations=('甲', '乙'), masses=(100, 150), capacity=1000):
    ids = sorted(set(origins + destinations + ('仓库',)))
    positions = {'仓库': 0, '甲': 10, '乙': 20, '丙': 5}
    return {
        'mode': 'plant_transport', 'scenario_kind': 'synthetic',
        'units': {'distance': 'm', 'time': 's', 'mass': 'kg'},
        'active_rules': list(CORE_RULES), 'features': {'consolidation': True},
        'horizon': {'origin_s': 0, 'end_s': 1000},
        'locations': [{'id': loc, 'open_windows': [[0, 1000]], 'access_status': 'confirmed'} for loc in ids],
        'vehicles': [{'id': '车一', 'type_id': '叉车', 'init_loc_id': '仓库', 'init_avail_s': 0,
                      'shift_windows': [[0, 1000]], 'capacity_kg': capacity,
                      'terminal_policy': 'open', 'includes_tool_tare': False}],
        'carrier_tools': [],
        'tasks': [{'id': f'订单{i+1}', 'orig_id': orig, 'dest_id': dest,
                   'cargo_mass_kg': mass, 'release_s': 0, 'due_s': 900,
                   'load_s': 2, 'unload_s': 2, 'mandatory': True}
                  for i, (orig, dest, mass) in enumerate(zip(origins, destinations, masses))],
        'routing': [{'path_id': f'{a}-{b}-{state}', 'vehicle_id': '车一',
                     'from_loc_id': a, 'to_loc_id': b, 'load_state': state,
                     'distance_m': abs(positions[a]-positions[b]),
                     'travel_s': abs(positions[a]-positions[b]), 'status': 'confirmed'}
                    for a in ids for b in ids if a != b for state in ('loaded', 'empty', 'empty_with_tool')],
        'objectives': [{'metric': 'makespan_unload_end', 'sense': 'min'},
                       {'metric': 'total_distance_m', 'sense': 'min'}],
    }


class ConsolidationTests(unittest.TestCase):
    def run_case(self, raw, seconds=2):
        snapshot = compile_plant_problem(raw)
        result = solve(snapshot, {'time_limit_s': seconds, 'num_workers': 1})
        self.assertEqual(result['status'], 'FEASIBLE', result)
        self.assertTrue(result['independent_validation']['valid'], result)
        report, _, _ = audit(snapshot, result['actions'], reported_task_events=result['task_events'],
                             reported_objective=result['objective'])
        self.assertTrue(report['valid'], report)
        self.assertFalse(result['scope']['exact_model'])
        return snapshot, result

    def test_same_destination_one_physical_leg(self):
        _, r = self.run_case(fixture(destinations=('甲', '甲')))
        self.assertEqual(r['delivery_summary']['trip_count'], 1)
        self.assertEqual(r['objective']['total_distance_m'], 10)
        self.assertEqual(r['objective']['makespan_unload_end'], 18)
        moves = [a for a in r['actions'] if a['kind'] == 'move_loaded']
        self.assertEqual(len(moves), 1)
        self.assertEqual(len(moves[0]['task_ids']), 2)

    def test_one_pickup_multiple_deliveries(self):
        _, r = self.run_case(fixture())
        self.assertEqual(r['delivery_summary']['trip_count'], 1)
        self.assertEqual(r['objective']['total_distance_m'], 20)
        self.assertEqual(r['objective']['makespan_unload_end'], 28)
        moves = [a for a in r['actions'] if a['kind'] == 'move_loaded']
        self.assertEqual([a['load_kg'] for a in moves], [250, 150])
        self.assertEqual(r['diagnostics']['unit_load_objective']['total_distance_m'], 40)

    def test_multiple_pickups_and_deliveries(self):
        _, r = self.run_case(fixture(origins=('仓库', '丙')))
        self.assertEqual(r['delivery_summary']['trip_count'], 1)
        self.assertEqual(r['objective']['total_distance_m'], 20)
        self.assertTrue(any(a['kind'] == 'load' and a['from_loc_id'] == '丙' for a in r['actions']))

    def test_capacity_requires_separate_trips(self):
        _, r = self.run_case(fixture(capacity=200))
        self.assertEqual(r['delivery_summary']['trip_count'], 2)
        self.assertTrue(all(a['load_kg'] <= 200 for a in r['actions']))

    def test_urgent_order_does_not_wait_for_unreleased_order(self):
        raw = fixture(destinations=('甲', '甲'))
        raw['tasks'][0]['due_s'] = 14
        raw['tasks'][1]['release_s'] = 50
        _, r = self.run_case(raw)
        self.assertLessEqual(r['task_events']['订单1']['t_unload_end'], 14)
        self.assertEqual(r['delivery_summary']['trip_count'], 2)

    def test_consolidation_can_make_legacy_infeasible_case_feasible(self):
        raw = fixture(destinations=('甲', '甲'))
        for j in raw['tasks']:
            j['due_s'] = 18
        _, r = self.run_case(raw)
        self.assertEqual(r['objective']['makespan_unload_end'], 18)
        self.assertNotIn(r['diagnostics']['unit_load_status'], ('FEASIBLE', 'PROVEN_OPTIMAL'))

    def test_shared_tool_capacity_tare_and_return(self):
        raw = fixture()
        raw['carrier_tools'] = [{'id': '工装', 'type_id': '料架', 'init_loc_id': '仓库',
            'net_capacity_kg': 300, 'tare_kg': 50, 'compatible_vehicle_ids': ['车一'],
            'terminal_policy': 'return_loc', 'return_loc_id': '仓库'}]
        raw['vehicles'][0].update(capacity_kg=300, includes_tool_tare=True,
                                   terminal_policy='return_loc', return_loc_id='仓库')
        for j in raw['tasks']:
            j['required_tool_type'] = '料架'
        _, r = self.run_case(raw)
        self.assertEqual(r['delivery_summary']['trip_count'], 1)
        self.assertEqual(r['objective']['total_distance_m'], 40)
        self.assertEqual(r['actions'][-1]['to_loc_id'], '仓库')
        self.assertIn('工装', r['actions'][-1]['tool_ids'])

    def test_tool_net_capacity_forces_split(self):
        raw = fixture(destinations=('甲', '甲'))
        raw['carrier_tools'] = [{'id': '工装', 'type_id': '料架', 'init_loc_id': '仓库',
            'net_capacity_kg': 200, 'tare_kg': 0, 'compatible_vehicle_ids': ['车一']}]
        for j in raw['tasks']:
            j['required_tool_type'] = '料架'
        _, r = self.run_case(raw)
        self.assertEqual(r['delivery_summary']['trip_count'], 2)

    def test_predecessor_is_not_co_loaded(self):
        raw = fixture()
        raw['tasks'][1]['predecessors'] = [{'task_id': '订单1', 'lag_s': 5}]
        _, r = self.run_case(raw)
        self.assertGreaterEqual(r['task_events']['订单2']['t_load_start'],
                                r['task_events']['订单1']['t_unload_end'] + 5)

    def test_auditor_rejects_hidden_order_and_false_load(self):
        snapshot, r = self.run_case(fixture())
        for field, value in [('task_ids', ['订单1']), ('load_kg', 1)]:
            actions = deepcopy(r['actions'])
            next(a for a in actions if a['kind'] == 'move_loaded')[field] = value
            report, _, _ = audit(snapshot, actions)
            self.assertFalse(report['valid'], (field, report))

    def test_no_global_infeasibility_claim_for_bounded_search(self):
        raw = fixture(capacity=50)
        r = solve(compile_plant_problem(raw), {'time_limit_s': 1})
        self.assertEqual(r['status'], 'NO_SOLUTION_WITHIN_BUDGET')
        self.assertFalse(r['scope']['exact_model'])

    def test_multiple_vehicles_capacity_split(self):
        raw = fixture(capacity=150)
        second = deepcopy(raw['vehicles'][0])
        second['id'] = '车二'
        raw['vehicles'].append(second)
        for p in list(raw['routing']):
            raw['routing'].append({**p, 'path_id': '二-' + p['path_id'], 'vehicle_id': '车二'})
        _, r = self.run_case(raw)
        self.assertEqual(r['objective']['used_vehicles'], 2)
        self.assertEqual(r['objective']['makespan_unload_end'], 24)

    def test_two_different_tools_can_be_carried_together(self):
        raw = fixture()
        raw['carrier_tools'] = [
            {'id': f'工装{i}', 'type_id': f'料架{i}', 'init_loc_id': '仓库',
             'net_capacity_kg': 200, 'tare_kg': 20, 'compatible_vehicle_ids': ['车一']}
            for i in (1, 2)]
        for i, j in enumerate(raw['tasks'], 1):
            j['required_tool_type'] = f'料架{i}'
        snapshot, r = self.run_case(raw)
        self.assertEqual(r['delivery_summary']['trip_count'], 1)
        self.assertTrue(any(len(a['tool_ids']) == 2 for a in r['actions']))
        actions = deepcopy(r['actions'])
        next(a for a in actions if a['kind'] == 'move_loaded')['tool_ids'] = []
        self.assertFalse(audit(snapshot, actions)[0]['valid'])

    def test_closure_calendar_and_fractional_service(self):
        raw = fixture(destinations=('甲', '甲'))
        for j in raw['tasks']:
            j.update(load_s=0.25, unload_s=0.75)
        for p in raw['routing']:
            if p['from_loc_id'] == '仓库' and p['to_loc_id'] == '甲' and p['load_state'] == 'loaded':
                p['timed_segments'] = [{'edge_id': '门', 'offset_in_s': 0,
                    'offset_out_s': 10, 'closed_windows': [[0, 30]]}]
        raw['locations'][next(i for i, l in enumerate(raw['locations']) if l['id'] == '甲')]['open_windows'] = [[45, 1000]]
        snapshot, r = self.run_case(raw)
        first_move = next(a for a in r['actions'] if a['kind'] == 'move_loaded')
        self.assertGreaterEqual(first_move['t_start'], 30)
        self.assertTrue(all(ev['t_unload_start'] >= 45 for ev in r['task_events'].values()))
        actions = deepcopy(r['actions'])
        moving = next(a for a in actions if a['kind'] == 'move_loaded')
        moving.update(t_start=10, t_end=20)
        self.assertFalse(audit(snapshot, actions)[0]['valid'])

    def test_zero_duration_and_unicode_bom_roundtrip(self):
        raw = fixture(destinations=('甲', '甲'), masses=(0, 0))
        for j in raw['tasks']:
            j.update(load_s=0, unload_s=0)
        with tempfile.TemporaryDirectory(prefix='拼载中文路径_') as directory:
            path = Path(directory) / '多单配送_带BOM.json'
            path.write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8-sig')
            self.assertTrue(path.read_bytes().startswith(b'\xef\xbb\xbf'))
            _, r = self.run_case(json.loads(path.read_text(encoding='utf-8-sig')))
        self.assertEqual(r['objective']['makespan_unload_end'], 10)
        self.assertEqual(r['delivery_summary']['trip_count'], 1)

    def test_small_random_instances_against_independent_event_permutations(self):
        # Independent exhaustive arithmetic, no production search/evaluator calls.
        rng = random.Random(20261207)
        coords = {'仓库': 0, '甲': 10, '乙': 20, '丙': 5}
        for _ in range(4):
            origins = tuple(rng.choice(['仓库', '丙']) for _ in range(3))
            destinations = tuple(rng.choice(['甲', '乙']) for _ in range(3))
            masses = tuple(rng.choice([50, 100, 150]) for _ in range(3))
            cap = rng.choice([200, 300])
            events = [(i, kind) for i in range(3) for kind in ('L', 'U')]
            best_distance = float('inf')
            for route in itertools.permutations(events):
                aboard, done, location, weight, distance = set(), set(), '仓库', 0, 0
                for i, kind in route:
                    if kind == 'L':
                        if i in aboard or i in done or weight + masses[i] > cap:
                            break
                        target = origins[i]
                        aboard.add(i)
                        weight += masses[i]
                    else:
                        if i not in aboard:
                            break
                        target = destinations[i]
                        aboard.remove(i)
                        done.add(i)
                        weight -= masses[i]
                    distance += abs(coords[location] - coords[target])
                    location = target
                else:
                    best_distance = min(best_distance, distance)
            _, r = self.run_case(fixture(origins, destinations, masses, cap))
            self.assertEqual(r['objective']['total_distance_m'], best_distance)
            self.assertEqual(r['objective']['makespan_unload_end'], best_distance + 12)

    def test_ten_orders_get_a_consolidated_incumbent_within_budget(self):
        raw = fixture(origins=('仓库',) * 10, destinations=('甲', '乙') * 5,
                      masses=(50,) * 10, capacity=1000)
        _, r = self.run_case(raw, seconds=2)
        self.assertEqual(r['delivery_summary']['order_count'], 10)
        self.assertLess(r['delivery_summary']['trip_count'], 10)
        self.assertLess(r['objective']['total_distance_m'], 100)


if __name__ == '__main__':
    unittest.main()
