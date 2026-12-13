"""HTTP integration tests for /api/plant/* and /plant-viewer assets."""
from __future__ import annotations

import json
import threading
import unittest
import os
import tempfile
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import app


class PlantApiHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix='厂内接口隔离_')
        cls.previous_data_dir = os.environ.get('LOGISTICS_DATA_DIR')
        os.environ['LOGISTICS_DATA_DIR'] = cls.temporary.name
        app.WORKSPACE = app.Workspace()
        cls.server = app.bind_server(app.Handler, 0)
        cls.base_url = f'http://127.0.0.1:{cls.server.server_port}'
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)
        if cls.previous_data_dir is None:
            os.environ.pop('LOGISTICS_DATA_DIR', None)
        else:
            os.environ['LOGISTICS_DATA_DIR'] = cls.previous_data_dir
        cls.temporary.cleanup()

    def _get(self, path: str):
        with urlopen(self.base_url + path, timeout=5) as resp:
            return resp.status, resp.read()

    def _post(self, path: str, payload: dict, token: str | None = None):
        headers = {'Content-Type': 'application/json'}
        if token is not None:
            headers['X-Editor-Token'] = token
        req = Request(
            self.base_url + path,
            data=json.dumps(payload).encode('utf-8'),
            headers=headers,
            method='POST',
        )
        with urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))

    def test_static_assets_and_capabilities(self):
        for route in ('/plant-viewer', '/plant-viewer.js', '/plant-viewer.css'):
            status, body = self._get(route)
            self.assertEqual(status, 200)
            self.assertGreater(len(body), 50)

        status, raw = self._get('/api/plant/capabilities')
        self.assertEqual(status, 200)
        caps = json.loads(raw.decode('utf-8'))
        self.assertEqual(caps['mode'], 'plant_transport')
        self.assertIn('ortools_cpsat', caps['engines'])
        self.assertTrue(caps['token'])

    def test_load_solve_replay_and_guardrails(self):
        status, raw = self._get('/api/plant/cases')
        self.assertEqual(status, 200)
        cases_resp = json.loads(raw.decode('utf-8'))
        token = cases_resp['token']
        case_ids = [c['case_id'] for c in cases_resp['cases']]
        self.assertIn('builtin:L1-T01', case_ids)
        self.assertIn('builtin:L1-T07B', case_ids)

        # POST without token rejected with 403
        with self.assertRaises(HTTPError) as ctx:
            self._post('/api/plant/load_case', {'case_id': 'builtin:L1-T01'}, token=None)
        self.assertEqual(ctx.exception.code, 403)

        # Load built-in L1-T07B relay preset
        st, loaded = self._post('/api/plant/load_case', {'case_id': 'builtin:L1-T07B'}, token=token)
        self.assertEqual(st, 200)
        self.assertEqual(loaded['scenario_kind'], 'synthetic')

        # Solve with ortools_cpsat
        st, solved = self._post(
            '/api/plant/solve',
            {
                'problem_id': loaded['problem_id'],
                'input_hash': loaded['input_hash'],
                'engine': 'ortools_cpsat',
                'time_limit_s': 5,
            },
            token=token,
        )
        self.assertEqual(st, 200)
        self.assertEqual(solved['status'], 'PROVEN_OPTIMAL')
        self.assertTrue(solved['independent_validation']['valid'])
        self.assertGreater(len(solved['actions']), 0)

        # Retrieve cached result via GET /api/plant/result
        st, raw_res = self._get(f"/api/plant/result?run_id={solved['run_id']}")
        self.assertEqual(st, 200)
        cached = json.loads(raw_res.decode('utf-8'))
        self.assertEqual(cached['run_id'], solved['run_id'])
        self.assertEqual(cached['objective'], solved['objective'])

        # Solve with greedy_baseline
        st, g_solved = self._post(
            '/api/plant/solve',
            {
                'problem_id': loaded['problem_id'],
                'input_hash': loaded['input_hash'],
                'engine': 'greedy_baseline',
            },
            token=token,
        )
        self.assertEqual(st, 200)
        self.assertEqual(g_solved['status'], 'FEASIBLE')
        self.assertTrue(g_solved['independent_validation']['valid'])

        # Tampered input_hash rejected with 400
        with self.assertRaises(HTTPError) as ctx2:
            self._post(
                '/api/plant/solve',
                {
                    'problem_id': loaded['problem_id'],
                    'input_hash': 'tampered-hash',
                    'engine': 'ortools_cpsat',
                },
                token=token,
            )
        self.assertEqual(ctx2.exception.code, 400)

    def test_delivery_snapshot_surfaces_in_plant_cases_and_preserves_provenance(self):
        st, raw = self._get('/api/delivery/presets')
        self.assertEqual(st, 200)
        presets = json.loads(raw.decode('utf-8'))
        token = presets['token']
        overlay = presets['defaults']['synthetic_overlay']

        st, loaded_del = self._post('/api/delivery/load', {'source_mode': 'builtin_demo'}, token=token)
        self.assertEqual(st, 200)
        case_id = loaded_del['cases'][0]['case_id']

        st, built = self._post(
            '/api/delivery/build-snapshot',
            {
                'case_id': case_id,
                'days': [11],
                'overlay_params': overlay,
            },
            token=token,
        )
        self.assertEqual(st, 200)
        self.assertTrue(built['ready'])
        sid = built['snapshot_id']

        # GET /api/delivery/snapshots lists the built snapshot
        st, raw_snaps = self._get('/api/delivery/snapshots')
        self.assertEqual(st, 200)
        snaps = json.loads(raw_snaps.decode('utf-8'))['snapshots']
        self.assertTrue(any(item['snapshot_id'] == sid for item in snaps))

        # GET /api/plant/cases exposes delivery:<snapshot_id> at the top
        st, raw_cases = self._get('/api/plant/cases')
        self.assertEqual(st, 200)
        cases = json.loads(raw_cases.decode('utf-8'))['cases']
        self.assertEqual(cases[0]['case_id'], f'delivery:{sid}')
        self.assertEqual(cases[0]['source'], 'delivery_snapshot')

        # POST /api/plant/load_case with delivery:<snapshot_id> preserves provenance
        st, loaded_case = self._post('/api/plant/load_case', {'case_id': f'delivery:{sid}'}, token=token)
        self.assertEqual(st, 200)
        self.assertEqual(loaded_case['case_id'], f'delivery:{sid}')
        self.assertEqual(loaded_case['problem_id'], built['problem_id'])
        self.assertIn('provenance', loaded_case)
        self.assertEqual(loaded_case['provenance']['case_id'], case_id)
        self.assertEqual(loaded_case['provenance']['days'], [11])


if __name__ == '__main__':
    unittest.main()
