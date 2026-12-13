"""Small, synthetic audit regressions, not Solomon data or factory evidence."""
from copy import deepcopy
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

from solomon_solver import options_checked
from solomon_problem import BenchmarkError
from solomon_validation import audit, validate_result


class IndependentAuditTests(unittest.TestCase):
    def setUp(self):
        self.problem = dict(version='0.1.0', mode='solomon_vrptw', problem_id='synthetic', input_hash='example',
                            scene_hash='synthetic-scene', geometry_source='synthetic-geometry', attributes_source='synthetic-attributes',
                            node_ids=['depot', 'a', 'b'], coordinates=[dict(x=0, y=0), dict(x=3, y=4), dict(x=6, y=8)],
                            demands=[0, 2, 3], windows=[[0, 40], [10, 15], [0, 30]], service=[0, 2, 3],
                            fleet=dict(vehicle_ids=['v1', 'v2'], capacity=5), units=dict(distance='abstract_distance'))
        self.routes = [dict(vehicle_id='v1', node_ids=['depot', 'a', 'b', 'depot'])]

    def test_wait_service_capacity_and_return(self):
        validation, routes, objective = audit(self.problem, self.routes)
        self.assertTrue(validation['valid'])
        self.assertEqual(objective['distance'], 20)
        self.assertEqual(routes[0]['stops'][1]['arrival'], 5)
        self.assertEqual(routes[0]['stops'][1]['wait'], 5)
        self.assertEqual(routes[0]['stops'][1]['departure'], 12)
        self.assertEqual([stop['load'] for stop in routes[0]['stops']], [5, 3, 0, 0])
        self.assertEqual(routes[0]['stops'][-1]['arrival'], 30)

    def test_each_hard_constraint_rejected(self):
        for field, value in [('capacity', 4), ('customer_due', 9), ('return_due', 29)]:
            with self.subTest(field=field):
                problem = deepcopy(self.problem)
                if field == 'capacity':
                    problem['fleet']['capacity'] = value
                elif field == 'customer_due':
                    problem['windows'][1][1] = value
                else:
                    problem['windows'][0][1] = value
                self.assertFalse(audit(problem, self.routes)[0]['valid'])

    def test_missing_duplicate_depot_vehicle_and_unknown_rejected(self):
        for ids in [['depot', 'a', 'depot'], ['depot', 'a', 'a', 'b', 'depot'],
                    ['a', 'b', 'depot'], ['depot', 'a', 'depot', 'b', 'depot'], ['depot', 'x', 'depot']]:
            with self.subTest(ids=ids):
                self.assertFalse(audit(self.problem, [dict(vehicle_id='v1', node_ids=ids)])[0]['valid'])
        self.assertFalse(audit(self.problem, self.routes + self.routes)[0]['valid'])

    def test_tampered_objective_timeline_and_nonfinite_rejected(self):
        validation, routes, objective = audit(self.problem, self.routes)
        result = dict(version='0.1.0', mode='solomon_vrptw', problem_id='synthetic', input_hash='example', run_id='test',
                      scene_hash=self.problem['scene_hash'], geometry_source=self.problem['geometry_source'], attributes_source=self.problem['attributes_source'],
                      status='FEASIBLE', objective=objective, routes=routes, unserved=[], independent_validation=validation,
                      engine={}, elapsed_s=0, warnings=[])
        self.assertTrue(validate_result(self.problem, result)['valid'])
        for value in [0, float('nan'), float('inf'), 10**1000]:
            invalid = deepcopy(result)
            invalid['objective']['distance'] = value
            self.assertFalse(validate_result(self.problem, invalid)['valid'])
        invalid = deepcopy(result)
        invalid['routes'][0]['stops'][1]['wait'] = 0
        self.assertFalse(validate_result(self.problem, invalid)['valid'])

    def test_options_unknown_and_bad_values_rejected(self):
        for value in [[], {'engine': 'unknown'}, {'time_limit_s': None}, {'time_limit_s': 61}, {'time_limit_s': float('nan')},
                      {'seed': 1}, {'scale': 0}, {'unsupported': True}]:
            with self.subTest(value=value), self.assertRaises(BenchmarkError):
                options_checked(value)

    def test_outer_timeout_retains_and_revalidates_persisted_incumbent(self):
        from benchmark_api import BenchmarkWorkspace

        validation, routes, objective = audit(self.problem, self.routes)
        incumbent = dict(version='0.1.0', mode='solomon_vrptw', problem_id='synthetic', input_hash='example', run_id='retained',
                         scene_hash=self.problem['scene_hash'], geometry_source=self.problem['geometry_source'], attributes_source=self.problem['attributes_source'],
                         status='FEASIBLE', objective=objective, routes=routes, unserved=[], independent_validation=validation,
                         engine=dict(search={}), elapsed_s=0, warnings=[])
        process = Mock(pid=987654321, returncode=-9)
        process.wait.side_effect = [subprocess.TimeoutExpired('synthetic-worker', 20), -9]

        def start(command, **kwargs):
            from local_data import LocalStore
            LocalStore('.',Path(command[-3]).parent).put_document('worker_results',command[-2],incumbent)
            return process

        with patch('benchmark_api.subprocess.Popen', side_effect=start), patch('benchmark_api.subprocess.run'):
            result = BenchmarkWorkspace().run(self.problem, options_checked({}))
        self.assertEqual(result['status'], 'FEASIBLE')
        self.assertEqual(result['engine']['search']['termination_reason'], 'wall_clock_cutoff_incumbent_retained')
        self.assertTrue(validate_result(self.problem, result)['valid'])
        self.assertEqual(result['routes'], incumbent['routes'])
