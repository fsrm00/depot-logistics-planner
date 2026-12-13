"""Unit and oracle-parity tests for plant_transport solver (T01-T12 + L2 CAD base maps)."""
from __future__ import annotations

import ast
from copy import deepcopy
from pathlib import Path
import unittest

import solvers
from plant_problem import CORE_RULES, compile_plant_problem
from plant_validation import audit, enumerate_exact_oracle, greedy_baseline
from tools.generate_plant_cases import generate_case

REPO_ROOT = Path(__file__).resolve().parent.parent


def _base_t01_raw() -> dict:
    """Common L1 baseline (T01-T05) defined in Test Case Spec v1.0 Section 2.1."""
    return {
        'problem_id': 'L1-T01',
        'mode': 'plant_transport',
        'scenario_kind': 'synthetic',
        'active_rules': list(CORE_RULES),
        'units': {'distance': 'm', 'time': 's', 'mass': 'kg'},
        'horizon': {'origin_s': 0.0, 'end_s': 1000.0},
        'locations': [
            {'id': 'A', 'name': '取货点A', 'open_windows': [[0.0, 1000.0]], 'access_status': 'confirmed'},
            {'id': 'B', 'name': '送货点B', 'open_windows': [[0.0, 1000.0]], 'access_status': 'confirmed'},
        ],
        'vehicles': [
            {
                'id': 'V1',
                'type_id': 'STD_VEH',
                'init_loc_id': 'A',
                'init_avail_s': 0.0,
                'shift_windows': [[0.0, 1000.0]],
                'capacity_kg': 1000.0,
                'includes_tool_tare': False,
                'terminal_policy': 'open',
            }
        ],
        'carrier_tools': [
            {
                'id': 'H1',
                'type_id': 'T_CARRIER',
                'init_loc_id': 'A',
                'init_avail_s': 0.0,
                'net_capacity_kg': 1000.0,
                'tare_kg': 100.0,
                'compatible_vehicle_ids': ['V1'],
                'terminal_policy': 'open',
            }
        ],
        'tasks': [
            {
                'id': 'J1',
                'mandatory': True,
                'orig_id': 'A',
                'dest_id': 'B',
                'cargo_mass_kg': 500.0,
                'required_tool_type': 'T_CARRIER',
                'load_s': 5.0,
                'unload_s': 5.0,
                'release_s': 0.0,
                'due_s': 30.0,
                'due_event': 'unload_end',
            },
            {
                'id': 'J2',
                'mandatory': True,
                'orig_id': 'A',
                'dest_id': 'B',
                'cargo_mass_kg': 500.0,
                'required_tool_type': 'T_CARRIER',
                'load_s': 5.0,
                'unload_s': 5.0,
                'release_s': 0.0,
                'due_s': 80.0,
                'due_event': 'unload_end',
            },
        ],
        'routing': [
            {'path_id': 'P_V1_AB_L', 'vehicle_id': 'V1', 'from_loc_id': 'A', 'to_loc_id': 'B', 'load_state': 'loaded', 'distance_m': 20.0, 'travel_s': 20.0, 'status': 'confirmed'},
            {'path_id': 'P_V1_BA_E', 'vehicle_id': 'V1', 'from_loc_id': 'B', 'to_loc_id': 'A', 'load_state': 'empty', 'distance_m': 20.0, 'travel_s': 20.0, 'status': 'confirmed'},
            {'path_id': 'P_V1_BA_T', 'vehicle_id': 'V1', 'from_loc_id': 'B', 'to_loc_id': 'A', 'load_state': 'empty_with_tool', 'distance_m': 20.0, 'travel_s': 20.0, 'status': 'confirmed'},
            {'path_id': 'P_V1_AB_E', 'vehicle_id': 'V1', 'from_loc_id': 'A', 'to_loc_id': 'B', 'load_state': 'empty', 'distance_m': 20.0, 'travel_s': 20.0, 'status': 'confirmed'},
            {'path_id': 'P_V1_AB_T', 'vehicle_id': 'V1', 'from_loc_id': 'A', 'to_loc_id': 'B', 'load_state': 'empty_with_tool', 'distance_m': 20.0, 'travel_s': 20.0, 'status': 'confirmed'},
        ],
        'objectives': [],
    }


class PlantSolverTests(unittest.TestCase):
    def test_00_zero_ortools_import_in_validation(self):
        tree = ast.parse((REPO_ROOT / 'plant_validation.py').read_text(encoding='utf-8'))
        imported = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)
        self.assertFalse(any('ortools' in name for name in imported), f'plant_validation must not import ortools: {imported}')

    def test_00_registry_and_capabilities(self):
        self.assertIn('ortools_cpsat', solvers.engines())
        self.assertIn('ortools_routing', solvers.engines())
        caps = solvers.capabilities()
        self.assertTrue(caps['ortools_cpsat']['available'])
        self.assertIn('plant_transport', caps['ortools_cpsat']['supported_modes'])

    def test_t01_feasible_single_cotravel_return(self):
        snap = compile_plant_problem(_base_t01_raw())
        oracle = enumerate_exact_oracle(snap)
        res = solvers.solve(snap, {'engine': 'ortools_cpsat', 'time_limit_s': 5})
        self.assertEqual(oracle['status'], 'FEASIBLE')
        self.assertEqual(res['status'], 'FEASIBLE')
        self.assertTrue(res['independent_validation']['valid'])
        self.assertAlmostEqual(res['objective']['makespan_unload_end'], 80.0, places=6)
        # Exactly one move_with_empty_tool [30, 50) carrying H1 from B to A, no duplicate empty move
        cotrav = [a for a in res['actions'] if a['kind'] == 'move_with_empty_tool']
        self.assertEqual(len(cotrav), 1)
        self.assertEqual(cotrav[0]['vehicle_id'], 'V1')
        self.assertEqual(cotrav[0]['tool_id'], 'H1')
        self.assertEqual((cotrav[0]['from_loc_id'], cotrav[0]['to_loc_id']), ('B', 'A'))
        self.assertAlmostEqual(cotrav[0]['t_start'], 30.0, places=6)
        self.assertAlmostEqual(cotrav[0]['t_end'], 50.0, places=6)
        self.assertEqual([a for a in res['actions'] if a['kind'] == 'move_empty'], [])

    def test_t02_tight_due_infeasible(self):
        raw = _base_t01_raw()
        raw['tasks'][1]['due_s'] = 79.0
        snap = compile_plant_problem(raw)
        oracle = enumerate_exact_oracle(snap)
        res = solvers.solve(snap, {'engine': 'ortools_cpsat', 'time_limit_s': 5})
        self.assertEqual(oracle['status'], 'GLOBAL_MODEL_INFEASIBLE')
        self.assertEqual(res['status'], 'GLOBAL_MODEL_INFEASIBLE')
        self.assertTrue(res['scope']['exact_model'])

    def test_t03_two_vehicles_one_scarce_tool_infeasible(self):
        raw = _base_t01_raw()
        raw['tasks'][1]['due_s'] = 79.0
        v2 = deepcopy(raw['vehicles'][0])
        v2['id'] = 'V2'
        raw['vehicles'].append(v2)
        raw['carrier_tools'][0]['compatible_vehicle_ids'].append('V2')
        for r in list(raw['routing']):
            r2 = deepcopy(r)
            r2['path_id'] = r['path_id'].replace('V1', 'V2')
            r2['vehicle_id'] = 'V2'
            raw['routing'].append(r2)
        snap = compile_plant_problem(raw)
        oracle = enumerate_exact_oracle(snap)
        res = solvers.solve(snap, {'engine': 'ortools_cpsat', 'time_limit_s': 5})
        self.assertEqual(oracle['status'], 'GLOBAL_MODEL_INFEASIBLE')
        self.assertEqual(res['status'], 'GLOBAL_MODEL_INFEASIBLE')

    def test_t04_terminal_return_and_shift_boundary(self):
        raw = _base_t01_raw()
        raw['vehicles'][0]['terminal_policy'] = 'return_loc'
        raw['vehicles'][0]['return_loc_id'] = 'A'
        raw['vehicles'][0]['shift_windows'] = [[0.0, 90.0]]
        raw['carrier_tools'][0]['terminal_policy'] = 'return_loc'
        raw['carrier_tools'][0]['return_loc_id'] = 'A'
        snap_inf = compile_plant_problem(raw)
        self.assertEqual(enumerate_exact_oracle(snap_inf)['status'], 'GLOBAL_MODEL_INFEASIBLE')
        self.assertEqual(solvers.solve(snap_inf, {'engine': 'ortools_cpsat', 'time_limit_s': 5})['status'], 'GLOBAL_MODEL_INFEASIBLE')

        # Extend shift to 100s -> feasible via single shared return_depot carrying H1
        raw['vehicles'][0]['shift_windows'] = [[0.0, 100.0]]
        snap_ok = compile_plant_problem(raw)
        res = solvers.solve(snap_ok, {'engine': 'ortools_cpsat', 'time_limit_s': 5})
        self.assertEqual(res['status'], 'FEASIBLE')
        self.assertTrue(res['independent_validation']['valid'])
        rets = [a for a in res['actions'] if a['kind'] == 'return_depot']
        self.assertEqual(len(rets), 1)
        self.assertEqual(rets[0]['tool_id'], 'H1')
        self.assertAlmostEqual(rets[0]['t_end'], 100.0, places=6)

    def test_t05_negative_audit_catches_missing_tool_return(self):
        snap = compile_plant_problem(_base_t01_raw())
        res = solvers.solve(snap, {'engine': 'ortools_cpsat', 'time_limit_s': 5})
        # Fabricate illegal ledger: drop [30, 50) move_with_empty_tool and pull J2 to start at 30
        bad_actions = [deepcopy(a) for a in res['actions'] if a['kind'] != 'move_with_empty_tool']
        for a in bad_actions:
            if a['task_id'] == 'J2':
                a['t_start'] -= 20.0
                a['t_end'] -= 20.0
        report, _, _ = audit(snap, bad_actions)
        self.assertFalse(report['valid'])
        self.assertTrue(any('Tool H1 spatial discontinuity' in v for v in report['violations']), report['violations'])

    def test_t06_vehicle_class_routing_access(self):
        raw = {
            'problem_id': 'L1-T06',
            'mode': 'plant_transport',
            'scenario_kind': 'synthetic',
            'active_rules': list(CORE_RULES),
            'units': {'distance': 'm', 'time': 's', 'mass': 'kg'},
            'horizon': {'origin_s': 0.0, 'end_s': 200.0},
            'locations': [
                {'id': 'A', 'open_windows': [[0.0, 200.0]]},
                {'id': 'B', 'open_windows': [[0.0, 200.0]]},
            ],
            'vehicles': [
                {'id': 'V_FLAT', 'type_id': 'flatbed', 'init_loc_id': 'A', 'init_avail_s': 0.0, 'shift_windows': [[0.0, 200.0]], 'capacity_kg': 500.0},
                {'id': 'V_FORK5', 'type_id': 'fork5t', 'init_loc_id': 'A', 'init_avail_s': 0.0, 'shift_windows': [[0.0, 200.0]], 'capacity_kg': 5000.0},
            ],
            'carrier_tools': [],
            'tasks': [
                {'id': 'J_LIGHT', 'mandatory': True, 'orig_id': 'A', 'dest_id': 'B', 'cargo_mass_kg': 300.0, 'load_s': 5.0, 'unload_s': 5.0, 'release_s': 0.0, 'due_s': 25.0},
                {'id': 'J_HEAVY', 'mandatory': True, 'orig_id': 'A', 'dest_id': 'B', 'cargo_mass_kg': 4000.0, 'load_s': 5.0, 'unload_s': 5.0, 'release_s': 0.0, 'due_s': 50.0},
            ],
            'routing': [
                {'path_id': 'P_FLAT_SHORT', 'vehicle_id': 'V_FLAT', 'from_loc_id': 'A', 'to_loc_id': 'B', 'load_state': 'loaded', 'distance_m': 10.0, 'travel_s': 10.0},
                {'path_id': 'P_FORK_DETOUR', 'vehicle_id': 'V_FORK5', 'from_loc_id': 'A', 'to_loc_id': 'B', 'load_state': 'loaded', 'distance_m': 35.0, 'travel_s': 35.0},
            ],
            'objectives': [{'metric': 'makespan_unload_end', 'sense': 'min'}],
        }
        snap_ok = compile_plant_problem(raw)
        res_ok = solvers.solve(snap_ok, {'engine': 'ortools_cpsat', 'time_limit_s': 5})
        self.assertEqual(res_ok['status'], 'PROVEN_OPTIMAL')
        self.assertAlmostEqual(res_ok['objective']['makespan_unload_end'], 45.0, places=6)

        # Tighten heavy due below detour time (5+35+5=45 > 30) -> infeasible
        raw['tasks'][1]['due_s'] = 30.0
        snap_inf = compile_plant_problem(raw)
        self.assertEqual(solvers.solve(snap_inf, {'engine': 'ortools_cpsat', 'time_limit_s': 5})['status'], 'GLOBAL_MODEL_INFEASIBLE')

    def test_t07_tare_overload_and_cross_vehicle_relay(self):
        # Subcase A: includes_tool_tare overload (950 + 100 = 1050 > 1000)
        raw_a = _base_t01_raw()
        raw_a['vehicles'][0]['includes_tool_tare'] = True
        raw_a['tasks'] = [raw_a['tasks'][0]]
        raw_a['tasks'][0]['cargo_mass_kg'] = 950.0
        snap_a = compile_plant_problem(raw_a)
        self.assertEqual(solvers.solve(snap_a, {'engine': 'ortools_cpsat', 'time_limit_s': 5})['status'], 'GLOBAL_MODEL_INFEASIBLE')

        # Subcase B: Cross-vehicle relay!
        # V1 starts at A, does J1(A->B, 0..30) with H1, then must immediately do J3(B->C, due=50, no tool).
        # V2 starts at B (idle), relays H1 from B->A (30..50) and executes J2(A->B, 50..80) with H1!
        raw_b = {
            'problem_id': 'L1-T07B',
            'mode': 'plant_transport',
            'scenario_kind': 'synthetic',
            'active_rules': list(CORE_RULES),
            'units': {'distance': 'm', 'time': 's', 'mass': 'kg'},
            'horizon': {'origin_s': 0.0, 'end_s': 200.0},
            'locations': [
                {'id': 'A', 'open_windows': [[0.0, 200.0]]},
                {'id': 'B', 'open_windows': [[0.0, 200.0]]},
                {'id': 'C', 'open_windows': [[0.0, 200.0]]},
            ],
            'vehicles': [
                {'id': 'V1', 'init_loc_id': 'A', 'init_avail_s': 0.0, 'shift_windows': [[0.0, 200.0]], 'capacity_kg': 1000.0},
                {'id': 'V2', 'init_loc_id': 'B', 'init_avail_s': 0.0, 'shift_windows': [[0.0, 200.0]], 'capacity_kg': 1000.0},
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
        snap_b = compile_plant_problem(raw_b)
        oracle_b = enumerate_exact_oracle(snap_b)
        res_b = solvers.solve(snap_b, {'engine': 'ortools_cpsat', 'time_limit_s': 5})
        self.assertEqual(oracle_b['status'], 'PROVEN_OPTIMAL')
        self.assertEqual(res_b['status'], 'PROVEN_OPTIMAL')
        self.assertTrue(res_b['independent_validation']['valid'])
        self.assertAlmostEqual(res_b['objective']['makespan_unload_end'], oracle_b['objective']['makespan_unload_end'], places=6)
        # Verify V2 performed the relay move_with_empty_tool for H1
        relays = [a for a in res_b['actions'] if a['kind'] == 'move_with_empty_tool']
        self.assertEqual(len(relays), 1)
        self.assertEqual(relays[0]['vehicle_id'], 'V2')
        self.assertEqual(relays[0]['tool_id'], 'H1')

    def test_t08_predecessor_timed_closure_and_optional_task(self):
        raw = {
            'problem_id': 'L1-T08',
            'mode': 'plant_transport',
            'scenario_kind': 'synthetic',
            'active_rules': list(CORE_RULES),
            'units': {'distance': 'm', 'time': 's', 'mass': 'kg'},
            'horizon': {'origin_s': 0.0, 'end_s': 200.0},
            'locations': [
                {'id': 'A', 'open_windows': [[0.0, 200.0]]},
                {'id': 'B', 'open_windows': [[0.0, 200.0]]},
            ],
            'vehicles': [
                {'id': 'V1', 'init_loc_id': 'A', 'init_avail_s': 0.0, 'shift_windows': [[0.0, 200.0]], 'capacity_kg': 1000.0},
            ],
            'carrier_tools': [],
            'tasks': [
                {'id': 'J1', 'mandatory': True, 'orig_id': 'A', 'dest_id': 'B', 'cargo_mass_kg': 300.0, 'load_s': 5.0, 'unload_s': 5.0, 'release_s': 0.0, 'due_s': 30.0},
                {
                    'id': 'J2', 'mandatory': True, 'orig_id': 'A', 'dest_id': 'B', 'cargo_mass_kg': 300.0,
                    'load_s': 5.0, 'unload_s': 5.0, 'release_s': 0.0, 'due_s': 100.0,
                    'predecessors': [{'task_id': 'J1', 'lag_s': 5.0}],
                },
                {
                    'id': 'J_OPT', 'mandatory': False, 'priority_weight': 10.0, 'orig_id': 'A', 'dest_id': 'B',
                    'cargo_mass_kg': 300.0, 'load_s': 5.0, 'unload_s': 5.0, 'release_s': 0.0, 'due_s': 10.0,  # impossible window -> skipped
                },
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
        snap = compile_plant_problem(raw)
        oracle = enumerate_exact_oracle(snap)
        res = solvers.solve(snap, {'engine': 'ortools_cpsat', 'time_limit_s': 5})
        self.assertEqual(oracle['status'], 'FEASIBLE')
        self.assertFalse(oracle['scope']['exact_model'])
        self.assertEqual(res['status'], 'PROVEN_OPTIMAL')
        self.assertTrue(res['independent_validation']['valid'])
        # J1 leaves at 5, arrives at 25 (boundary of [25, 45) -> ALLOWED!), unloads [25, 30)
        self.assertAlmostEqual(res['task_events']['J1']['t_unload_end'], 30.0, places=6)
        # V1 returns B->A [30, 40), J2 loads [40, 45), departs at 45 (boundary of [25, 45) -> ALLOWED!), unloads [65, 70)
        self.assertGreaterEqual(res['task_events']['J2']['t_load_start'], 35.0 - 1e-6)
        self.assertAlmostEqual(res['task_events']['J2']['t_depart'], 45.0, places=6)
        self.assertAlmostEqual(res['objective']['makespan_unload_end'], oracle['objective']['makespan_unload_end'], places=6)
        self.assertNotIn('J_OPT', res['task_events'])

    def test_t09_unknown_dependent_epistemology(self):
        # Subcase A: infeasible with knowns + unknown vehicle count -> UNKNOWN_DEPENDENT
        raw_a = _base_t01_raw()
        raw_a['tasks'][1]['due_s'] = 79.0
        raw_a['unknown_resources'] = [{'kind': 'carrier_tool', 'type_id': 'T_CARRIER', 'count': None, 'reason': 'field_count_missing'}]
        snap_a = compile_plant_problem(raw_a)
        res_a = solvers.solve(snap_a, {'engine': 'ortools_cpsat', 'time_limit_s': 5})
        self.assertEqual(res_a['status'], 'UNKNOWN_DEPENDENT')
        self.assertEqual(len(res_a['unknown_blockers']['unknown_resources']), 1)

        # Subcase B: infeasible with confirmed paths + pending shortcut -> UNKNOWN_DEPENDENT
        raw_b = _base_t01_raw()
        raw_b['tasks'][1]['due_s'] = 79.0
        raw_b['routing'].append({
            'path_id': 'P_V1_BA_T_PENDING', 'vehicle_id': 'V1', 'from_loc_id': 'B', 'to_loc_id': 'A',
            'load_state': 'empty_with_tool', 'distance_m': 10.0, 'travel_s': 10.0, 'status': 'pending',
        })
        snap_b = compile_plant_problem(raw_b)
        res_b = solvers.solve(snap_b, {'engine': 'ortools_cpsat', 'time_limit_s': 5})
        self.assertEqual(res_b['status'], 'UNKNOWN_DEPENDENT')
        self.assertEqual(len(res_b['unknown_blockers']['pending_paths']), 1)

        # Subcase C: feasible with knowns even though unknown_resources exist -> FEASIBLE + unknowns_unused=True
        raw_c = _base_t01_raw()
        raw_c['unknown_resources'] = [{'kind': 'vehicle', 'type_id': 'EXTRA_FORK', 'count': None, 'reason': 'optional_backup'}]
        snap_c = compile_plant_problem(raw_c)
        res_c = solvers.solve(snap_c, {'engine': 'ortools_cpsat', 'time_limit_s': 5})
        self.assertEqual(res_c['status'], 'FEASIBLE')
        self.assertTrue(res_c['scope']['unknowns_unused'])

    def test_t10_unsupported_constraint_rejected(self):
        for bad_rule in ('C6.1', 'C7.1'):
            raw = _base_t01_raw()
            raw['active_rules'] = list(CORE_RULES) + [bad_rule]
            snap = compile_plant_problem(raw)
            res = solvers.solve(snap, {'engine': 'ortools_cpsat', 'time_limit_s': 5})
            self.assertEqual(res['status'], 'UNSUPPORTED_CONSTRAINT')
            self.assertIn(bad_rule, res['unsupported_rules'])

        raw_f = _base_t01_raw()
        raw_f['features'] = {'split_batch': True}
        snap_f = compile_plant_problem(raw_f)
        res_f = solvers.solve(snap_f, {'engine': 'ortools_cpsat', 'time_limit_s': 5})
        self.assertEqual(res_f['status'], 'UNSUPPORTED_CONSTRAINT')

    def test_t11_fractional_seconds_and_subspace_infeasible(self):
        raw = _base_t01_raw()
        raw['tasks'] = [raw['tasks'][0]]
        raw['tasks'][0]['load_s'] = 5.0
        raw['tasks'][0]['unload_s'] = 5.0
        raw['routing'][0]['travel_s'] = 10.4
        raw['tasks'][0]['due_s'] = 20.4  # exact float feasible (5 + 10.4 + 5 = 20.4)
        snap = compile_plant_problem(raw)
        # With coarse scale=1, ceil(10.4)=11, floor(20.4)=20 -> 5+11+5=21 > 20 -> SUBSPACE_INFEASIBLE (NOT global!)
        res_coarse = solvers.solve(snap, {'engine': 'ortools_cpsat', 'time_limit_s': 5, 'scale': 1})
        self.assertEqual(res_coarse['status'], 'SUBSPACE_INFEASIBLE')
        self.assertFalse(res_coarse['scope']['exact_integerization'])
        # With default scale=100, exact -> FEASIBLE and audited in float64!
        res_fine = solvers.solve(snap, {'engine': 'ortools_cpsat', 'time_limit_s': 5})
        self.assertEqual(res_fine['status'], 'FEASIBLE')
        self.assertTrue(res_fine['independent_validation']['valid'])
        self.assertAlmostEqual(res_fine['objective']['makespan_unload_end'], 20.4, places=6)

    def test_t12_lexicographic_objectives_match_oracle(self):
        raw = _base_t01_raw()
        raw['tasks'][1]['mandatory'] = False
        raw['tasks'][1]['priority_weight'] = 5.0
        raw['objectives'] = [
            {'metric': 'max_optional_weight', 'sense': 'max'},
            {'metric': 'makespan_unload_end', 'sense': 'min'},
            {'metric': 'empty_distance_m', 'sense': 'min'},
        ]
        snap = compile_plant_problem(raw)
        oracle = enumerate_exact_oracle(snap)
        res = solvers.solve(snap, {'engine': 'ortools_cpsat', 'time_limit_s': 5})
        self.assertEqual(oracle['status'], 'PROVEN_OPTIMAL')
        self.assertEqual(res['status'], 'PROVEN_OPTIMAL')
        self.assertEqual(res['objective'], oracle['objective'])
        self.assertEqual(len(res['layer_reports']), 3)
        self.assertTrue(all(lr['optimality_proven'] for lr in res['layer_reports']))

    def test_l2_cad_basemaps_oracle_parity_and_small_solve(self):
        for map_name in ('community_warehouse', 'depot_demo'):
            with self.subTest(map_name=map_name):
                snap_tiny = generate_case(map_name=map_name, tier='tiny', alpha=1.5, seed=20261129)
                self.assertEqual(snap_tiny['scenario_kind'], 'synthetic')
                oracle = enumerate_exact_oracle(snap_tiny, max_tasks=4)
                res = solvers.solve(snap_tiny, {'engine': 'ortools_cpsat', 'time_limit_s': 10})
                self.assertEqual(res['status'], oracle['status'])
                if res['status'] in ('FEASIBLE', 'PROVEN_OPTIMAL'):
                    self.assertTrue(res['independent_validation']['valid'])
                    self.assertAlmostEqual(res['objective']['makespan_unload_end'], oracle['objective']['makespan_unload_end'], places=6)
                    self.assertAlmostEqual(res['objective']['empty_distance_m'], oracle['objective']['empty_distance_m'], places=6)

        snap_small = generate_case(map_name='community_warehouse', tier='small', alpha=1.5, seed=20261129)
        g_res = greedy_baseline(snap_small)
        self.assertEqual(g_res['status'], 'FEASIBLE')
        c_res = solvers.solve(snap_small, {'engine': 'ortools_cpsat', 'time_limit_s': 10})
        self.assertIn(c_res['status'], ('FEASIBLE', 'PROVEN_OPTIMAL'))
        self.assertTrue(c_res['independent_validation']['valid'])
        self.assertLessEqual(c_res['objective']['makespan_unload_end'], g_res['objective']['makespan_unload_end'] + 1e-6)

    def test_t13_audit_rejects_interleaved_task_occupancy(self):
        # GPT Audit Finding 2: interleaving J2 mid-way between J1's load and move_loaded violates C3.2
        raw = _base_t01_raw()
        raw['carrier_tools'] = []
        for t in raw['tasks']:
            t['required_tool_type'] = None
        raw['tasks'][1]['orig_id'] = 'A'
        raw['tasks'][1]['dest_id'] = 'A'
        raw['tasks'][0]['due_s'] = 200.0
        raw['tasks'][1]['due_s'] = 200.0
        snap = compile_plant_problem(raw)
        interleaved = [
            {'action_id': 'A1', 'kind': 'load', 'task_id': 'J1', 'vehicle_id': 'V1', 'tool_id': None, 'from_loc_id': 'A', 'to_loc_id': 'A', 'path_id': None, 't_start': 0.0, 't_end': 5.0, 'distance_m': 0.0},
            {'action_id': 'A2', 'kind': 'load', 'task_id': 'J2', 'vehicle_id': 'V1', 'tool_id': None, 'from_loc_id': 'A', 'to_loc_id': 'A', 'path_id': None, 't_start': 5.0, 't_end': 10.0, 'distance_m': 0.0},
            {'action_id': 'A3', 'kind': 'unload', 'task_id': 'J2', 'vehicle_id': 'V1', 'tool_id': None, 'from_loc_id': 'A', 'to_loc_id': 'A', 'path_id': None, 't_start': 10.0, 't_end': 15.0, 'distance_m': 0.0},
            {'action_id': 'A4', 'kind': 'move_loaded', 'task_id': 'J1', 'vehicle_id': 'V1', 'tool_id': None, 'from_loc_id': 'A', 'to_loc_id': 'B', 'path_id': 'P_V1_AB_L', 't_start': 15.0, 't_end': 35.0, 'distance_m': 20.0},
            {'action_id': 'A5', 'kind': 'unload', 'task_id': 'J1', 'vehicle_id': 'V1', 'tool_id': None, 'from_loc_id': 'B', 'to_loc_id': 'B', 'path_id': None, 't_start': 35.0, 't_end': 40.0, 'distance_m': 0.0},
        ]
        report, _, _ = audit(snap, interleaved)
        self.assertFalse(report['valid'])
        self.assertTrue(any('interleaves' in v for v in report['violations']), report['violations'])

    def test_t14_makespan_max_strict_equality(self):
        # GPT Audit Finding 1: makespan_var with sense='max' must equal actual max t_unload_end, not float to horizon
        raw = _base_t01_raw()
        raw['tasks'] = [raw['tasks'][0]]
        raw['tasks'][0]['due_s'] = 30.0
        raw['objectives'] = [{'metric': 'makespan_unload_end', 'sense': 'max'}]
        snap = compile_plant_problem(raw)
        res = solvers.solve(snap, {'engine': 'ortools_cpsat', 'time_limit_s': 5, 'use_greedy_hint': False})
        self.assertEqual(res['status'], 'PROVEN_OPTIMAL')
        self.assertAlmostEqual(res['layer_reports'][0]['feasible_value'], res['objective']['makespan_unload_end'], places=6)
        self.assertAlmostEqual(res['objective']['makespan_unload_end'], 30.0, places=6)

    def test_t15_distance_rounding_does_not_claim_proven_optimal(self):
        # GPT Audit Finding 3: 10.0001 vs 10.0004 collapsed under dist_scale=1000 must NOT claim PROVEN_OPTIMAL
        raw = _base_t01_raw()
        raw['tasks'] = [raw['tasks'][0]]
        raw['tasks'][0]['due_s'] = 100.0
        raw['routing'][0]['distance_m'] = 10.0004
        p2 = deepcopy(raw['routing'][0])
        p2.update(path_id='SHORTER', distance_m=10.0001, travel_s=21.0)
        raw['routing'].append(p2)
        raw['objectives'] = [{'metric': 'total_distance_m', 'sense': 'min'}]
        snap = compile_plant_problem(raw)
        res = solvers.solve(snap, {'engine': 'ortools_cpsat', 'time_limit_s': 5, 'use_greedy_hint': False})
        self.assertEqual(res['status'], 'FEASIBLE')
        self.assertFalse(res['scope']['exact_distance'])
        self.assertFalse(res['layer_reports'][0]['optimality_proven'])

    def test_t16_oracle_scope_downgrades_on_multiple_transfer_paths(self):
        # GPT Audit Finding 4: multiple empty_with_tool paths downgrade oracle exact_model to False
        raw = _base_t01_raw()
        alt = deepcopy(raw['routing'][2])
        alt.update(path_id='P_V1_BA_T_ALT', distance_m=15.0, travel_s=25.0)
        raw['routing'].append(alt)
        raw['objectives'] = [{'metric': 'total_distance_m', 'sense': 'min'}]
        snap = compile_plant_problem(raw)
        oracle = enumerate_exact_oracle(snap)
        self.assertFalse(oracle['scope']['exact_model'])
        self.assertEqual(oracle['scope']['oracle_scope'], 'restricted_earliest_time_and_transfer_policy')
        self.assertEqual(oracle['status'], 'FEASIBLE')

    def test_t17_diagnostics_archival_writes_meta_and_log(self):
        import tempfile
        snap = compile_plant_problem(_base_t01_raw())
        with tempfile.TemporaryDirectory() as tmpdir:
            res = solvers.solve(snap, {'engine': 'ortools_cpsat', 'time_limit_s': 5, 'diagnostics_root': tmpdir})
            self.assertEqual(res['status'], 'FEASIBLE')
            attempt_dir = Path(res['diagnostics']['attempt_dir'])
            self.assertTrue((attempt_dir / 'meta.json').exists())
            self.assertTrue((attempt_dir / 'worker.log').exists())

    def test_t18_oracle_downgrades_on_max_makespan(self):
        # GPT 2nd-Round Finding 1: earliest-time oracle cannot prove optimality when maximizing makespan
        raw = _base_t01_raw()
        raw['tasks'] = [raw['tasks'][0]]
        raw['tasks'][0]['due_s'] = 100.0
        raw['objectives'] = [{'metric': 'makespan_unload_end', 'sense': 'max'}]
        snap = compile_plant_problem(raw)
        oracle = enumerate_exact_oracle(snap)
        res = solvers.solve(snap, {'engine': 'ortools_cpsat', 'time_limit_s': 5, 'use_greedy_hint': False})
        self.assertFalse(oracle['scope']['exact_model'])
        self.assertEqual(oracle['status'], 'FEASIBLE')
        self.assertEqual(res['status'], 'PROVEN_OPTIMAL')
        self.assertAlmostEqual(res['objective']['makespan_unload_end'], 100.0, places=6)

    def test_t19_greedy_api_rejects_unsupported_rules(self):
        # GPT 2nd-Round Finding 2: PlantWorkspace.solve(engine='greedy_baseline') must reject C6.1
        from plant_api import PlantWorkspace
        w = PlantWorkspace(REPO_ROOT)
        raw = _base_t01_raw()
        raw['active_rules'] = list(CORE_RULES) + ['C6.1']
        loaded = w.load_case({'snapshot': raw})
        r = w.solve({'problem_id': loaded['problem_id'], 'input_hash': loaded['input_hash'], 'engine': 'greedy_baseline'})
        self.assertEqual(r['status'], 'UNSUPPORTED_CONSTRAINT')
        self.assertIn('C6.1', r['unsupported_rules'])
        self.assertFalse(r['independent_validation']['valid'])

    def test_t20_lexicographic_layer_exactness_propagates(self):
        # GPT 2nd-Round Finding 3: earlier layer rounding loss must propagate optimality_proven=False to later layers
        raw = _base_t01_raw()
        raw['tasks'] = [raw['tasks'][0]]
        raw['tasks'][0]['due_s'] = 100.0
        raw['routing'][0]['distance_m'] = 10.0004
        raw['objectives'] = [
            {'metric': 'total_distance_m', 'sense': 'min'},
            {'metric': 'makespan_unload_end', 'sense': 'min'},
        ]
        snap = compile_plant_problem(raw)
        res = solvers.solve(snap, {'engine': 'ortools_cpsat', 'time_limit_s': 5, 'use_greedy_hint': False})
        self.assertEqual(res['status'], 'FEASIBLE')
        self.assertFalse(res['layer_reports'][0]['optimality_proven'])
        self.assertFalse(res['layer_reports'][1]['optimality_proven'])
        self.assertFalse(res['layer_reports'][1]['cumulative_exact_integerization'])


if __name__ == '__main__':
    unittest.main()
