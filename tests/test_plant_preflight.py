import os
import tempfile
import unittest
from pathlib import Path
from copy import deepcopy

from plant_api import PlantWorkspace
from plant_problem import PlantProblemError


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='求解前检查_')
        self.previous = os.environ.get('LOGISTICS_DATA_DIR')
        os.environ['LOGISTICS_DATA_DIR'] = self.temp.name
        self.ws = PlantWorkspace(Path(self.temp.name))
        self.loaded = self.ws.load_case({'case_id': 'builtin:L1-T01'})
        self.request = {k: self.loaded[k] for k in ('problem_id', 'input_hash')}

    def tearDown(self):
        if self.previous is None: os.environ.pop('LOGISTICS_DATA_DIR', None)
        else: os.environ['LOGISTICS_DATA_DIR'] = self.previous
        self.temp.cleanup()

    def test_case_mode_is_explicit_and_does_not_claim_production(self):
        report = self.ws.dispatch('preflight', self.request)
        self.assertTrue(report['ready'])
        self.assertEqual(report['mode'], 'case')
        self.assertTrue(any(c['code'] == 'CASE_ONLY' and c['status'] == 'warning' for c in report['checks']))

    def test_bad_options_and_stale_identity_block_direct_solve(self):
        for extra in ({'time_limit_s': float('nan')}, {'time_limit_s': True}, {'time_limit_s': ''},
                      {'num_workers': 1.5}, {'num_workers': False}, {'engine': 'unknown'}, {'input_hash': 'stale'}):
            request = dict(self.request, **extra)
            self.assertFalse(self.ws.dispatch('preflight', request)['ready'], extra)
            with self.assertRaises(PlantProblemError) as blocked:
                self.ws.solve(request)
            self.assertEqual(blocked.exception.code, 'PREFLIGHT_BLOCKED')

    def test_old_bom_production_snapshot_lists_all_missing_groups(self):
        self.ws.provenances[self.loaded['problem_id']] = {'source_mode': 'custom', 'sources': {'plan': {'path': '不存在.xlsx', 'sha256': '0'*64}}}
        report = self.ws.dispatch('preflight', self.request)
        self.assertFalse(report['ready'])
        blocked = {c['code'] for c in report['checks'] if c['status'] == 'blocked'}
        self.assertTrue({'DAILY_PRODUCTION_REQUIRED', 'SOURCE_VERSION', 'MAP_REQUIRED', 'TASK_TRACE'} <= blocked)

    def test_cpsat_consolidation_is_supported(self):
        raw = deepcopy(self.loaded['snapshot']); raw['features'] = {'consolidation': True}
        raw.pop('input_hash', None)
        loaded = self.ws.load_case({'snapshot': raw})
        request = {k: loaded[k] for k in ('problem_id', 'input_hash')}
        self.assertTrue(self.ws.dispatch('preflight', request)['ready'])

if __name__ == '__main__': unittest.main()
