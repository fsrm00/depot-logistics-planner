"""Pure adapter tests with real saved r3 inputs and clearly synthetic boundaries."""
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from plan_projection import (ProjectionError, ProjectionStore, build_projection, canonical, compare_projections,
                             digest, events_query, inspect_element, state_at)
from tools.visualization_fixtures import synthetic_fixture

ROOT=Path(__file__).resolve().parents[1]
REAL=ROOT/'examples/solomon/r3-20261104-183926-964590'


class ProjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.real={group:(json.loads((REAL/(group+'_problem_snapshot.json')).read_text(encoding='utf-8-sig')),
                         json.loads((REAL/(group+'_solve_result.json')).read_text(encoding='utf-8-sig'))) for group in ('A','B')}
        cls.projections={group:build_projection(*pair) for group,pair in cls.real.items()}

    def test_real_sources_immutable_and_no_compile_or_solver(self):
        snapshot,result=deepcopy(self.real['A'])
        before=(canonical(snapshot),canonical(result))
        with patch('solomon_problem.compile_problem',side_effect=AssertionError('must not compile')),patch('solomon_solver.solve',side_effect=AssertionError('must not solve')):
            projection=build_projection(snapshot,result)
        self.assertEqual(before,(canonical(snapshot),canonical(result)))
        self.assertEqual(projection['summary']['used_vehicles'],10)
        self.assertEqual(len(projection['legs']),110)
        self.assertEqual(len(projection['stops']),120)
        self.assertEqual(projection['summary']['total_service'],9000)
        self.assertFalse(projection['search_metadata']['trace_available'])
        self.assertIsNone(projection['plan_clock']['calendar_anchor'])
        self.assertEqual(projection['identity'],build_projection(snapshot,result)['identity'])

    def test_real_boundaries_load_and_discrete_default(self):
        projection=self.projections['A'];unit=projection['units']['time']
        for time,phase in [(0,'TRAVEL'),(5,'TRAVEL'),(10,'SERVICE'),(100,'TRAVEL')]:
            state=state_at(projection,time,unit)['resources'][0]
            self.assertEqual(state['phase'],phase)
            if phase=='TRAVEL': self.assertIsNone(state['position'])
        load=state_at(projection,10,unit)['resources'][0]['load']
        self.assertEqual((load['current'],load['before_service'],load['after_service']),(None,170,160))
        self.assertEqual(state_at(projection,100,unit)['resources'][0]['load']['current'],160)
        self.assertEqual(state_at(projection,5,unit)['resources'][10]['phase'],'UNASSIGNED')

    def test_outside_horizon_and_interpolation_are_explicit(self):
        projection=self.projections['A'];unit=projection['units']['time']
        before=state_at(projection,-10,unit)
        self.assertEqual((before['t_requested'],before['t_draw'],before['before_plan']),(-10,0,True))
        self.assertEqual(before['resources'][0]['phase'],'NOT_STARTED')
        after=state_at(projection,2000,unit)
        self.assertEqual(after['t_requested'],2000)
        self.assertTrue(after['after_plan'])
        self.assertTrue(all(item['phase'] in ('COMPLETED','UNASSIGNED') for item in after['resources']))
        moving=state_at(projection,5,unit,'illustrative_linear')
        self.assertEqual(moving['resources'][0]['position_source'],'illustrative_interpolation')
        self.assertTrue(moving['warnings'])

    def test_synthetic_positive_wait_and_zero_service_distance(self):
        projection=build_projection(*synthetic_fixture())
        self.assertEqual(projection['data_kind'],'synthetic')
        self.assertEqual(state_at(projection,7,projection['units']['time'])['resources'][0]['phase'],'WAIT')
        self.assertEqual(state_at(projection,10,projection['units']['time'])['resources'][0]['phase'],'SERVICE')
        zero=build_projection(*synthetic_fixture(zero_service=True,zero_distance=True))
        self.assertTrue(any(event['kind']=='travel' and event['temporal_kind']=='instant' for event in zero['events']))
        instant=state_at(zero,10,zero['units']['time'])
        self.assertEqual(instant['resources'][0]['phase'],'TRAVEL')
        ordered=[event['causal_seq'] for event in instant['instant_events'] if event['resource_id']=='C101:V001']
        self.assertEqual(ordered,sorted(ordered))
        self.assertEqual(len({stop['id'] for stop in zero['stops']}),4)
        self.assertNotEqual(zero['stops'][0]['id'],zero['stops'][-1]['id'])
        self.assertTrue(all('/' not in event['id'] for event in zero['events']))

    def test_timeout_keeps_feasible_and_bad_validation_is_diagnostic(self):
        snapshot,result=synthetic_fixture()
        result['engine']['search']['termination_reason']='wall_clock_cutoff_incumbent_retained'
        projection=build_projection(snapshot,result)
        self.assertTrue(projection['renderable'] and projection['search_truncated'])
        result['independent_validation']['valid']=False
        result['independent_validation']['violations']=['synthetic recorded validation failure']
        diagnostic=build_projection(snapshot,result)
        self.assertFalse(diagnostic['renderable'])
        self.assertIn('unavailable_reason',state_at(diagnostic,10,diagnostic['units']['time']))

    def test_no_solution_has_no_fabricated_timeline(self):
        snapshot,result=synthetic_fixture()
        result.update(status='NO_SOLUTION_FOUND',routes=[],objective=None,unserved=snapshot['node_ids'][1:])
        result['independent_validation']=dict(valid=False,violations=['synthetic no solution'],tolerance=1e-7)
        projection=build_projection(snapshot,result)
        self.assertFalse(projection['renderable'])
        self.assertEqual(projection['events'],[])
        self.assertIsNone(projection['summary']['completion_t'])

    def test_identity_mismatch_and_malicious_fields_rejected(self):
        for field in ('input_hash','scene_hash','problem_id'):
            snapshot,result=deepcopy(self.real['A']);result[field]='wrong'
            with self.subTest(field=field),self.assertRaises(ProjectionError): build_projection(snapshot,result)
        snapshot,result=synthetic_fixture();snapshot['input_hash']='tampered'
        with self.assertRaises(ProjectionError): build_projection(snapshot,result)
        snapshot,result=synthetic_fixture();result['__proto__']={'polluted':True}
        with self.assertRaises(ProjectionError): build_projection(snapshot,result)
        snapshot,result=synthetic_fixture();result['run_id']='<script>alert(1)</script>'
        with self.assertRaises(ProjectionError): build_projection(snapshot,result)
        snapshot,result=synthetic_fixture();result['routes'][0]['stops'][1]['departure']=0
        with self.assertRaises(ProjectionError): build_projection(snapshot,result)

    def test_nonfinite_wrong_units_and_request_shapes_rejected(self):
        projection=self.projections['A']
        for value in (float('nan'),float('inf'),-float('inf'),True,None,'10',10**1000):
            with self.subTest(value=str(value)[:20]),self.assertRaises(ProjectionError): state_at(projection,value,projection['units']['time'])
        with self.assertRaises(ProjectionError): state_at(projection,10,'min')
        with self.assertRaises(ProjectionError): events_query(projection,unit='min')
        with self.assertRaises(ProjectionError): inspect_element(projection,[],None)
        for payload in ([],{'version':'9'},{'version':'0.1.0','path':'C:/secret.json'}, {'version':'0.1.0','snapshot':{},'result':{},'__proto__':{}}):
            with self.assertRaises(ProjectionError): ProjectionStore().dispatch('load',payload)

    def test_returned_copies_cannot_corrupt_sources_or_store(self):
        snapshot,result=deepcopy(self.real['A']);before=(digest(snapshot),digest(result))
        store=ProjectionStore();returned=store.dispatch('load',dict(version='0.1.0',snapshot=snapshot,result=result));key=returned['identity']['projection_id']
        returned['sources']['result']['objective']['distance']=0;returned['stops'].clear();snapshot['demands'][1]=999
        intact=store.get(key)
        self.assertEqual(len(intact['stops']),120)
        self.assertEqual((intact['identity']['source_snapshot_hash'],intact['identity']['source_result_hash']),before)
        state=store.dispatch('state',dict(version='0.1.0',projection_id=key,t=10,unit=intact['units']['time']))
        state['resources'][0]['load']['before_service']=999
        self.assertEqual(state_at(store.get(key),10,intact['units']['time'])['resources'][0]['load']['before_service'],170)

    def test_inspect_events_task_and_pagination(self):
        projection=build_projection(*synthetic_fixture())
        stop=projection['stops'][1]
        inspected=inspect_element(projection,'stop',stop['id'])
        self.assertEqual(inspected['source_values'][0]['value']['node_id'],stop['node_id'])
        inspected['source_values'][0]['value']['load']=999
        self.assertNotEqual(projection['sources']['result']['routes'][0]['stops'][1]['load'],999)
        events=events_query(projection,task_id=stop['task_id'],time_range=[5,10],unit=projection['units']['time'],limit=1)
        self.assertEqual(len(events['items']),1)
        self.assertTrue(events['total']>=1)
        self.assertFalse(any(event['t_start']==10 for event in events['items']))

    def test_compare_same_input_conditions_and_ab_scenarios(self):
        first,second=self.projections['A'],self.projections['B']
        comparison=compare_projections(first,second,'scenario')
        self.assertTrue(comparison['comparable'])
        self.assertFalse(comparison['overlay_allowed'])
        self.assertEqual(len(comparison['input_differences']),2)
        self.assertAlmostEqual(comparison['deltas']['distance'],0.3983456376682)
        self.assertFalse(compare_projections(first,second,'algorithm')['comparable'])
        self.assertTrue(compare_projections(first,first,'algorithm')['comparable'])
        snapshot,result=deepcopy(self.real['A']);result['engine']['options']['time_limit_s']=10
        changed=build_projection(snapshot,result)
        self.assertIn('TIME_LIMIT_S_MISMATCH',compare_projections(first,changed,'algorithm')['reasons'])
        result['engine']['options'].pop('seed')
        unknown=build_projection(snapshot,result)
        self.assertIn('SEED_UNKNOWN',compare_projections(unknown,unknown,'algorithm')['reasons'])
