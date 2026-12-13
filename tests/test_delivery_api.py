"""HTTP + workflow tests for the delivery workbench (/api/delivery/*).

The suite drives the real ``app.Handler`` on a loopback port, so token handling,
JSON shapes and error envelopes are exercised exactly as the browser sees them.
Every test that touches disk uses the builtin demo or a temp directory; the
baseline ``mapping.json`` and the original workbooks are only read.
"""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import app
from plant_api import PlantWorkspace

ROOT = Path(__file__).resolve().parent.parent
BASELINE_MAPPING = ROOT / 'checks' / 'input-review-20261130' / 'DSH-integration' / 'mapping.json'
DRAFT_DIR = ROOT / 'projects' / 'delivery_drafts'


def _sha256(path: Path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


class DeliveryApiHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.WORKSPACE = app.Workspace()
        from map_library import save_map
        save_map(app.WORKSPACE.delivery.local_store,dict(project_id='probe',layout=dict(zones=[dict(name='区域')],annotations=[dict(kind='workstation',text='工位')])) )
        cls.server = app.bind_server(app.Handler, 0)
        cls.base_url = f'http://127.0.0.1:{cls.server.server_port}'
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def setUp(self):
        self.baseline_hash = _sha256(BASELINE_MAPPING)
        self.created_drafts: list[str] = []

    def tearDown(self):
        for relative in self.created_drafts:
            (ROOT / relative).unlink(missing_ok=True)
        self.assertEqual(_sha256(BASELINE_MAPPING), self.baseline_hash,
                         '基准 mapping.json 必须保持逐字节不变')

    # ------------------------------------------------------------------ #
    # transport helpers
    # ------------------------------------------------------------------ #
    def _get(self, path: str):
        with urlopen(self.base_url + path, timeout=15) as resp:
            return resp.status, resp.read()

    def _get_json(self, path: str) -> dict:
        status, body = self._get(path)
        self.assertEqual(status, 200)
        return json.loads(body.decode('utf-8'))

    def _post_raw(self, path: str, payload: dict, token: str | None):
        headers = {'Content-Type': 'application/json'}
        if token is not None:
            headers['X-Editor-Token'] = token
        request = Request(self.base_url + path, data=json.dumps(payload).encode('utf-8'),
                          headers=headers, method='POST')
        with urlopen(request, timeout=90) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))

    def token(self) -> str:
        return self._get_json('/api/delivery/presets')['token']

    def post(self, path: str, payload: dict, token: str | None = None) -> dict:
        status, body = self._post_raw(path, payload, self.token() if token is None else token)
        self.assertEqual(status, 200)
        return body

    def post_error(self, path: str, payload: dict) -> tuple[int, dict]:
        with self.assertRaises(HTTPError) as ctx:
            self._post_raw(path, payload, self.token())
        return ctx.exception.code, json.loads(ctx.exception.read().decode('utf-8'))

    # ------------------------------------------------------------------ #
    # helpers shared by workflow tests
    # ------------------------------------------------------------------ #
    def load_demo(self) -> dict:
        return self.post('/api/delivery/load', {'source_mode': 'builtin_demo'})

    @staticmethod
    def exact_entry_with_candidates(payload: dict) -> dict | None:
        for entry in payload['mapping_assist']['classes']['exact_name_candidates']:
            if entry.get('candidates'):
                return entry
        return None

    def add_exact_mapping(self, loaded: dict) -> tuple[dict, dict]:
        """Return (mapping with one more instance, the entry that was added)."""
        entry = self.exact_entry_with_candidates(loaded)
        self.assertIsNotNone(entry, '内置演示必须包含至少一个精确同名候选')
        candidate = entry['candidates'][0]
        mapping = json.loads(json.dumps(loaded['mapping']))
        mapping['instances'].append({
            'plan_sheet': entry['plan_sheet'],
            'row': entry['row'],
            'process_name': entry['process_name'],
            'targets': [{
                'bom_sheet': candidate['bom_sheet'],
                'l2_code': candidate['l2_code'],
                'target_code': candidate['code'],
                'quantity_mode': 'per_node_as_written',
                'unit_rule': 'as_written',
                'include_descendants': True,
            }],
            'cargo_mass_source': 'missing',
        })
        return mapping, entry

    @staticmethod
    def synthetic_params(**overrides) -> dict:
        params = {
            'scenario_kind': 'synthetic',
            'pickup_id': 'TEST_STORE',
            'pickup_name': '测试取货点',
            'delivery_id': 'TEST_STATION',
            'delivery_name': '测试送货点',
            'cargo_mass_kg': 100.0,
            'load_s': 30.0,
            'unload_s': 30.0,
            'release_s': 0.0,
            'due_s': 600.0,
            'distance_m': 20.0,
            'travel_s': 20.0,
            'vehicle': {'id': 'TEST_V1', 'type_id': 'TEST_FORK', 'capacity_kg': 1000.0},
            'tool': None,
            'notes': ['单测合成参数'],
        }
        params.update(overrides)
        return params

    # ------------------------------------------------------------------ #
    # 1. presets + pages
    # ------------------------------------------------------------------ #
    def test_presets_shape_and_read_only_map_projects(self):
        payload = self._get_json('/api/delivery/presets')
        self.assertTrue(payload['token'])
        for key in ('defaults', 'drafts', 'map_projects', 'workflow'):
            self.assertIn(key, payload)
        self.assertIn(payload['defaults']['source_mode'], ('real', 'builtin_demo'))
        self.assertIn('plan', payload['defaults']['real_sources'])
        self.assertIn('bom', payload['defaults']['real_sources'])
        self.assertIn('synthetic_overlay', payload['defaults'])
        self.assertGreaterEqual(len(payload['workflow']), 4)
        for project in payload['map_projects']:
            self.assertFalse(project['path'].replace('\\', '/').startswith('projects/delivery_drafts/'),
                             '草稿目录不得被当作地图项目')
            for key in ('workstations', 'access_points', 'zones'):
                self.assertIsInstance(project[key], list)
        names = [name for project in payload['map_projects'] for name in project['workstations']]
        self.assertTrue(any(name.strip() for name in names),
                        '至少一个既有布局应提供可参考的工位名称（标注标签在 annotations[].text）')
        self.assertTrue(any(project['zones'] for project in payload['map_projects']),
                        '至少一个既有布局应提供分区名称')

    def test_static_pages_and_navigation_return_200(self):
        from urllib.request import HTTPRedirectHandler, build_opener

        class _NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        no_redirect = build_opener(_NoRedirect)

        for route in ('/', '/workbench', '/map-editor', '/map-editor?embed=1',
                      '/plant-viewer?embed=1', '/cad-workbench?embed=1',
                      '/portal-nav.js', '/plant-viewer.js', '/style.css',
                      '/workbench/shell.css', '/workbench/api-client.js', '/workbench/shell.js'):
            status, body = self._get(route)
            self.assertEqual(status, 200, route)
            self.assertGreater(len(body), 100, route)

        index_html = self._get('/')[1].decode('utf-8')
        self.assertIn('架修车间生产与物流统一工作台', index_html)
        for view_id in ('overview', 'daily-ops', 'review-calendar',
                        'transport-dispatch', 'foundation-config', 'system-admin'):
            self.assertIn(f'data-wb-nav="{view_id}"', index_html)

        expected_redirects = {
            '/foundation': '/?view=foundation-config',
            '/library': '/?view=foundation-config&tab=library',
            '/parameters': '/?view=foundation-config&tab=params',
            '/delivery-workbench': '/?view=foundation-config&tab=library',
            '/delivery-workbench?domain=logistics': '/?view=foundation-config&tab=params&domain=logistics',
            '/production': '/?view=daily-ops',
            '/daily-plan?draft=demo1': '/?view=daily-ops&draft=demo1',
            '/completion-review?plan_id=p1': '/?view=review-calendar&tab=review&plan_id=p1',
            '/completion-calendar?month=2026-12': '/?view=review-calendar&tab=calendar&month=2026-12',
            '/logistics': '/?view=transport-dispatch',
            '/plant-viewer?delivery_snapshot=s1': '/?view=transport-dispatch&delivery_snapshot=s1',
        }
        for legacy_route, expected_loc in expected_redirects.items():
            try:
                no_redirect.open(self.base_url + legacy_route, timeout=5)
                self.fail(f'Expected 302 redirect for {legacy_route}')
            except HTTPError as err:
                self.assertEqual(err.code, 302, legacy_route)
                self.assertEqual(err.headers.get('Location'), expected_loc, legacy_route)
            # Following the redirect lands on the 200 Unified Workbench HTML
            status, body = self._get(legacy_route)
            self.assertEqual(status, 200, legacy_route)
            self.assertIn('架修车间生产与物流统一工作台', body.decode('utf-8'))

        embedded_viewer = self._get('/plant-viewer?embed=1')[1].decode('utf-8')
        self.assertIn('/plant-viewer.js', embedded_viewer)

    # ------------------------------------------------------------------ #
    # 2. load
    # ------------------------------------------------------------------ #
    def test_load_builtin_demo_has_two_mapped_two_exact_one_fuzzy_and_days_11_12(self):
        payload = self.load_demo()
        self.assertEqual(payload['source_mode'], 'builtin_demo')
        for side in ('plan', 'bom', 'mapping'):
            self.assertEqual(len(payload['sources'][side]['sha256']), 64)
        case = payload['cases'][0]
        self.assertEqual(case['plan_sheet'], '01车')
        # The compiler keys a day by its day-block index, so the demo keeps 12
        # blocks like the real 01车 sheet and puts the schedule in 11/12.
        self.assertEqual([block['index'] for block in case['day_blocks']], list(range(1, 13)))
        self.assertEqual([block['label_raw'] for block in case['day_blocks']][-2:], ['第11天', '第12天'])
        self.assertEqual([block['date_iso'] for block in case['day_blocks']][-2:],
                         ['2026-10-26', '2026-10-27'])
        classes = payload['mapping_assist']['classes']
        self.assertEqual(len(classes['already_mapped']), 2)
        self.assertEqual(len(classes['exact_name_candidates']), 2)
        self.assertEqual(len(classes['fuzzy_candidates']), 1)
        self.assertEqual(len(payload['recommended_days']), 10, '推荐试点日按 Top-10 返回')
        self.assertEqual([item['day_index'] for item in payload['recommended_days'][:2]], [11, 12])
        self.assertTrue(all(item['date_iso'] for item in payload['recommended_days'][:2]))
        self.assertEqual(payload['parsed_summary']['mapping']['instance_count'], 2)
        self.assertEqual(payload['mapping']['mapping_version'], '1.0.0-builtin-demo')

    def test_builtin_demo_hash_is_stable_across_reloads(self):
        first = self.load_demo()['sources']
        second = self.load_demo()['sources']
        self.assertEqual(first['plan']['sha256'], second['plan']['sha256'])
        self.assertEqual(first['bom']['sha256'], second['bom']['sha256'])
        self.assertEqual(first['mapping']['sha256'], second['mapping']['sha256'])

    def test_load_rejects_unknown_mode_and_missing_custom_path(self):
        status, body = self.post_error('/api/delivery/load', {'source_mode': 'ftp'})
        self.assertEqual(status, 400)
        self.assertEqual(body['issue']['code'], 'SOURCE_MODE_INVALID')
        status, body = self.post_error('/api/delivery/load',
                                       {'source_mode': 'custom', 'plan_path': str(ROOT / 'no-such.xlsx'),
                                        'bom_path': str(ROOT / 'no-such.xlsx')})
        self.assertEqual(status, 400)
        self.assertIn(body['issue']['code'], ('SOURCE_NOT_FOUND', 'MISSING_FIELD'))

    def test_load_requires_token(self):
        with self.assertRaises(HTTPError) as ctx:
            self._post_raw('/api/delivery/load', {'source_mode': 'builtin_demo'}, token=None)
        self.assertEqual(ctx.exception.code, 403)

    # ------------------------------------------------------------------ #
    # 3. filter-day
    # ------------------------------------------------------------------ #
    def test_filter_day_returns_only_that_day(self):
        self.load_demo()
        payload = self.post('/api/delivery/filter-day', {'case_id': 'demo-06car', 'days': [11]})
        self.assertEqual(payload['days'], [11])
        self.assertEqual([block['index'] for block in payload['case']['day_blocks']], [11])
        records = payload['case']['day_records']
        self.assertEqual([record['row'] for record in records], [5, 6, 7, 9])
        self.assertEqual(payload['case']['summary']['filtered_days'], [11])
        self.assertEqual(len(payload['case']['delivery_candidates']), 2)
        self.assertEqual(payload['compiled_summary']['unmatched_requested_days'], [])
        for gap in payload['gaps']:
            self.assertIn('code', gap)
        self.assertIn('load_mass_missing', payload['gap_codes'])
        self.assertEqual(payload['mapping_problems'], [])
        self.assertTrue(payload['day_mapping_assist']['exact_name_candidates'])

    def test_filter_day_day_12_keeps_only_second_block(self):
        self.load_demo()
        payload = self.post('/api/delivery/filter-day', {'case_id': 'demo-06car', 'days': [12]})
        self.assertEqual([block['index'] for block in payload['case']['day_blocks']], [12])
        self.assertEqual([record['row'] for record in payload['case']['day_records']], [5, 8, 10])
        self.assertEqual(len(payload['case']['delivery_candidates']), 1)
        self.assertEqual(payload['case']['delivery_candidates'][0]['process_row'], 5)

    def test_filter_day_rejects_bad_days_and_unknown_case(self):
        self.load_demo()
        status, body = self.post_error('/api/delivery/filter-day',
                                       {'case_id': 'demo-06car', 'days': [0]})
        self.assertEqual(status, 400)
        self.assertEqual(body['issue']['code'], 'DAYS_INVALID')
        status, body = self.post_error('/api/delivery/filter-day', {'case_id': 'nope', 'days': [11]})
        self.assertEqual(body['issue']['code'], 'CASE_NOT_FOUND')

    def test_filter_day_requires_loaded_sources(self):
        app.WORKSPACE.delivery = type(app.WORKSPACE.delivery)(ROOT)
        status, body = self.post_error('/api/delivery/filter-day', {'case_id': 'demo-06car', 'days': [11]})
        self.assertEqual(status, 400)
        self.assertEqual(body['issue']['code'], 'NOT_LOADED')

    # ------------------------------------------------------------------ #
    # 4. exact-name mapping is applied to the in-memory copy only
    # ------------------------------------------------------------------ #
    def test_applying_exact_candidate_adds_demand_without_touching_baseline(self):
        loaded = self.load_demo()
        mapping, entry = self.add_exact_mapping(loaded)
        self.assertEqual(len(mapping['instances']), 3)
        payload = self.post('/api/delivery/filter-day', {
            'case_id': 'demo-06car', 'days': [11], 'mapping_override': mapping,
        })
        self.assertEqual(payload['mapping_problems'], [])
        self.assertEqual(len(payload['case']['delivery_candidates']), 3)
        self.assertIn(entry['row'], [candidate['process_row'] for candidate in payload['case']['delivery_candidates']])
        refreshed = self.post('/api/delivery/load', {'source_mode': 'builtin_demo'})
        self.assertEqual(refreshed['parsed_summary']['mapping']['instance_count'], 2,
                         '重新载入演示必须回到演示映射，证明改动只在内存副本')
        self.assertIn('1.0.0-20261202', BASELINE_MAPPING.read_text(encoding='utf-8'),
                      '基准 mapping.json 仍是原版本内容')

    def test_mapping_override_rejects_unknown_key(self):
        self.load_demo()
        status, body = self.post_error('/api/delivery/filter-day', {
            'case_id': 'demo-06car', 'days': [11], 'mapping_override': {'not_a_key': 1},
        })
        self.assertEqual(status, 400)
        self.assertEqual(body['issue']['code'], 'MAPPING_OVERRIDE_INVALID')

    def test_partial_override_does_not_become_standing_state(self):
        """A one-off partial override must not silently persist into later requests."""
        loaded = self.load_demo()
        self.assertEqual(loaded['parsed_summary']['mapping']['instance_count'], 2)
        first = self.post('/api/delivery/filter-day', {
            'case_id': 'demo-06car', 'days': [11],
            'mapping_override': {'instances': [rule for rule in loaded['mapping']['instances'] if rule['row'] == 5]},
        })
        self.assertEqual(len(first['case']['delivery_candidates']), 1)
        second = self.post('/api/delivery/filter-day', {'case_id': 'demo-06car', 'days': [11]})
        self.assertEqual(len(second['case']['delivery_candidates']), 2,
                         '不带 override 的后续请求必须回到完整工作映射')

    def test_complete_override_replaces_working_copy(self):
        """The UI's 「应用到当前视图」 sends a complete mapping and that one sticks."""
        loaded = self.load_demo()
        mapping, entry = self.add_exact_mapping(loaded)
        self.post('/api/delivery/filter-day', {
            'case_id': 'demo-06car', 'days': [11], 'mapping_override': mapping,
        })
        following = self.post('/api/delivery/filter-day', {'case_id': 'demo-06car', 'days': [11]})
        self.assertEqual(len(following['case']['delivery_candidates']), 3)
        self.assertEqual(following['mapping_version'], loaded['mapping']['mapping_version'])

    # ------------------------------------------------------------------ #
    # 5. drafts
    # ------------------------------------------------------------------ #
    def _draft_state(self, mapping=None, **extra) -> dict:
        state = {
            'source_mode': 'builtin_demo',
            'case_id': 'demo-06car',
            'days': [11],
            'mapping': mapping,
            'overlay_params': self.synthetic_params(),
        }
        state.update(extra)
        return state

    def test_save_and_restore_draft_round_trip(self):
        loaded = self.load_demo()
        mapping, entry = self.add_exact_mapping(loaded)
        name = '单测_草稿往返'
        result = self.post('/api/delivery/save-draft',
                           {'draft_name': name, 'state': self._draft_state(mapping)})

        self.assertEqual(result['draft_name'], name)
        self.assertEqual(result['saved_path'], 'draft:'+name)
        saved = app.WORKSPACE.delivery._read_draft(name)
        self.assertEqual(saved['draft_version'], '1.0.0')
        self.assertEqual(saved['state']['days'], [11])

        presets = self._get_json('/api/delivery/presets')
        self.assertIn(name, [item['draft_name'] for item in presets['drafts']])

        restored = self.post('/api/delivery/load', {'draft_name': name})
        self.assertEqual(restored['draft_state']['draft_name'], name)
        self.assertEqual(restored['source_mode'], 'builtin_demo')
        self.assertEqual(restored['draft_state']['state']['days'], [11])
        self.assertEqual(restored['parsed_summary']['mapping']['instance_count'], 3)
        self.assertEqual(restored['draft_filter']['days'], [11])
        self.assertEqual(len(restored['draft_filter']['case']['delivery_candidates']), 3)
        self.assertEqual(restored['draft_state']['state']['overlay_params']['pickup_id'], 'TEST_STORE')

    def test_draft_path_traversal_is_rejected(self):
        for name in ('../越界草稿', '..\\越界草稿', 'a/b', 'a\\b', '/绝对路径', '..', '.',
                     'C:\\Windows\\x', '名称含*号', 'x' * 81):
            with self.subTest(name=name):
                status, body = self.post_error('/api/delivery/save-draft',
                                               {'draft_name': name, 'state': {'k': 1}})
                self.assertEqual(status, 400)
                self.assertEqual(body['issue']['code'], 'DRAFT_NAME_INVALID')
        # nothing escaped the draft directory
        escaped = list(ROOT.glob('*越界草稿*'))
        self.assertEqual(escaped, [])
        self.assertFalse((ROOT / 'projects' / '..' ).resolve().joinpath('越界草稿.json').exists())

    def test_draft_restore_rejects_traversal_and_missing_draft(self):
        status, body = self.post_error('/api/delivery/load', {'draft_name': '../mapping'})
        self.assertEqual(status, 400)
        self.assertEqual(body['issue']['code'], 'DRAFT_NAME_INVALID')
        status, body = self.post_error('/api/delivery/load', {'draft_name': '单测_不存在的草稿'})
        self.assertEqual(status, 404)
        self.assertEqual(body['issue']['code'], 'DRAFT_NOT_FOUND')

    def test_save_draft_rejects_non_object_state(self):
        status, body = self.post_error('/api/delivery/save-draft',
                                       {'draft_name': '单测_坏草稿', 'state': [1, 2]})
        self.assertEqual(status, 400)
        self.assertEqual(body['issue']['code'], 'DRAFT_STATE_INVALID')

    # ------------------------------------------------------------------ #
    # 6. build-snapshot gate
    # ------------------------------------------------------------------ #
    def test_build_snapshot_blocks_when_parameters_are_missing(self):
        self.load_demo()
        payload = self.post('/api/delivery/build-snapshot',
                            {'case_id': 'demo-06car', 'days': [11], 'overlay_params': {}})
        self.assertFalse(payload['ready'])
        self.assertTrue(payload['blocked'])
        codes = {item['code'] for item in payload['blocking_gaps']}
        for expected in ('scenario_kind_not_synthetic', 'pickup_delivery_missing', 'load_mass_missing',
                         'load_duration_missing', 'unload_duration_missing', 'time_window_missing',
                         'vehicle_missing'):
            self.assertIn(expected, codes)
        self.assertIn('未生成快照', payload['reason'])
        self.assertNotIn('snapshot', payload)

    def test_build_snapshot_blocks_non_synthetic_params(self):
        self.load_demo()
        params = self.synthetic_params()
        params.pop('scenario_kind')
        payload = self.post('/api/delivery/build-snapshot',
                            {'case_id': 'demo-06car', 'days': [11], 'overlay_params': params})
        self.assertFalse(payload['ready'])
        self.assertIn('scenario_kind_not_synthetic',
                      {item['code'] for item in payload['blocking_gaps']})

    def test_build_snapshot_blocks_when_day_has_no_candidate(self):
        self.load_demo()
        mapping = json.loads(json.dumps(self.load_demo()['mapping']))
        mapping['instances'] = [rule for rule in mapping['instances'] if rule['row'] != 5]
        payload = self.post('/api/delivery/build-snapshot', {
            'case_id': 'demo-06car', 'days': [12], 'mapping_override': mapping,
            'overlay_params': self.synthetic_params(),
        })
        self.assertFalse(payload['ready'])
        self.assertIn('no_delivery_candidate', {item['code'] for item in payload['blocking_gaps']})

    def test_build_snapshot_ready_solves_and_audits(self):
        loaded = self.load_demo()
        mapping, entry = self.add_exact_mapping(loaded)
        built = self.post('/api/delivery/build-snapshot', {
            'case_id': 'demo-06car', 'days': [11], 'mapping_override': mapping,
            'overlay_params': self.synthetic_params(),
        })
        self.assertTrue(built['ready'])
        self.assertFalse(built['blocked'])
        self.assertEqual(built['scenario_kind'], 'synthetic')
        self.assertEqual(len(built['input_hash']), 64)
        self.assertEqual(built['snapshot']['scenario_kind'], 'synthetic')
        self.assertEqual(len(built['snapshot']['tasks']), 3)
        for task in built['snapshot']['tasks']:
            self.assertIs(task['mandatory'], True, '试点任务必须强制 mandatory')
        provenance = built['provenance']
        self.assertEqual(provenance['scenario_kind'], 'synthetic')
        self.assertEqual(provenance['days'], [11])
        self.assertEqual(provenance['case_id'], 'demo-06car')
        self.assertEqual(provenance['sidecar']['scenario_kind'], 'synthetic')
        self.assertIn('mapping_sha256', provenance)

        # The snapshot must be reachable read-only through GET …
        fetched = self._get_json(f"/api/delivery/snapshot?snapshot_id={built['snapshot_id']}")
        self.assertEqual(fetched['problem_id'], built['problem_id'])
        self.assertEqual(fetched['input_hash'], built['input_hash'])
        self.assertEqual(fetched['snapshot'], built['snapshot'])

        # … and it must solve with a valid independent audit.
        plant = PlantWorkspace(ROOT)
        loaded_case = plant.load_case({'snapshot': built['snapshot']})
        solved = plant.solve({'problem_id': loaded_case['problem_id'],
                              'input_hash': loaded_case['input_hash'],
                              'engine': 'ortools_cpsat', 'time_limit_s': 5})
        self.assertIn(solved['status'], ('PROVEN_OPTIMAL', 'FEASIBLE'))
        self.assertTrue(solved['independent_validation']['valid'], solved['independent_validation'])
        self.assertGreater(len(solved['actions']), 0)
        self.assertEqual(solved['scenario_kind'], 'synthetic')

    def test_snapshot_endpoint_404_for_unknown_id(self):
        with self.assertRaises(HTTPError) as ctx:
            self._get('/api/delivery/snapshot?snapshot_id=does-not-exist')
        self.assertEqual(ctx.exception.code, 404)
        body = json.loads(ctx.exception.read().decode('utf-8'))
        self.assertEqual(body['issue']['code'], 'SNAPSHOT_NOT_FOUND')

    def test_snapshot_endpoint_rejects_empty_id_and_returns_token(self):
        with self.assertRaises(HTTPError) as ctx:
            self._get('/api/delivery/snapshot?snapshot_id=')
        self.assertEqual(ctx.exception.code, 400)
        body = json.loads(ctx.exception.read().decode('utf-8'))
        self.assertEqual(body['issue']['code'], 'SNAPSHOT_ID_REQUIRED')
        self.assertTrue(self._get_json('/api/delivery/presets')['token'])

    def test_build_snapshot_rejects_invalid_overlay(self):
        self.load_demo()
        params = self.synthetic_params()
        params['pickup_id'] = params['delivery_id'] = 'SAME'
        status, body = self.post_error('/api/delivery/build-snapshot', {
            'case_id': 'demo-06car', 'days': [11], 'overlay_params': params,
        })
        self.assertEqual(status, 400)
        self.assertEqual(body['issue']['code'], 'OVERLAY_BAD_FIELD')

    def test_snapshot_hot_memory_is_capped_but_history_remains_readable(self):
        """Hot entries are bounded; durable links survive memory eviction."""
        from delivery_api import MAX_SNAPSHOTS
        loaded = self.load_demo()
        params = self.synthetic_params()
        snapshot_ids = []
        for _ in range(MAX_SNAPSHOTS + 3):
            built = self.post('/api/delivery/build-snapshot', {
                'case_id': 'demo-06car', 'days': [11], 'overlay_params': params,
            })
            self.assertTrue(built['ready'], built.get('blocking_gaps'))
            snapshot_ids.append(built['snapshot_id'])
        self.assertLessEqual(len(app.WORKSPACE.delivery.snapshots.hot), app.WORKSPACE.delivery.snapshots.hot_limit)
        self.assertIn(snapshot_ids[0], app.WORKSPACE.delivery.snapshots)
        self.assertEqual(app.WORKSPACE.delivery.get_snapshot(snapshot_ids[0])['snapshot_id'], snapshot_ids[0])
        self.assertIn(snapshot_ids[-1], app.WORKSPACE.delivery.snapshots)
        self.assertEqual(loaded['source_mode'], 'builtin_demo')

    def test_day_mass_from_mapping_is_used_when_present(self):
        loaded = self.load_demo()
        mapping = json.loads(json.dumps(loaded['mapping']))
        for rule in mapping['instances']:
            rule['cargo_mass_source'] = 'test_config:250'
        params = self.synthetic_params(cargo_mass_kg=None)
        built = self.post('/api/delivery/build-snapshot', {
            'case_id': 'demo-06car', 'days': [11], 'mapping_override': mapping,
            'overlay_params': params,
        })
        self.assertTrue(built['ready'], built.get('blocking_gaps'))
        masses = sorted(task['cargo_mass_kg'] for task in built['snapshot']['tasks'])
        self.assertEqual(masses, [250.0, 250.0])


class DeliveryWorkspaceUnitTests(unittest.TestCase):
    """Direct-module tests for the pieces that are awkward to reach over HTTP."""

    def setUp(self):
        self.workspace = app.Workspace().delivery
        self.baseline_hash = _sha256(BASELINE_MAPPING)

    def tearDown(self):
        self.assertEqual(_sha256(BASELINE_MAPPING), self.baseline_hash)

    def test_safe_draft_name_normalizes_extension_and_rejects_paths(self):
        from delivery_api import DeliveryApiError, _safe_draft_name
        self.assertEqual(_safe_draft_name('试点草稿')[0], '试点草稿')
        self.assertEqual(_safe_draft_name('试点草稿.json')[0], '试点草稿')
        self.assertEqual(_safe_draft_name('  试点 草稿（1） ')[0], '试点 草稿（1）')
        for bad in ('', '   ', '..', '../a', 'a/b', 'a\\b', 'x:y', 'a*b', '.hidden'):
            with self.subTest(bad=bad):
                with self.assertRaises(DeliveryApiError):
                    _safe_draft_name(bad)

    def test_draft_write_is_atomic_and_leaves_no_temp_file(self):
        target = self.workspace.save_draft({'draft_name': '单测_原子写入', 'state': {'k': 1}})
        self.assertEqual(self.workspace._read_draft(target['draft_name'])['draft_name'],target['draft_name'])
        self.assertFalse((DRAFT_DIR/(target['draft_name']+'.json')).exists())

    def test_map_project_scan_skips_draft_directory(self):
        DRAFT_DIR.mkdir(parents=True, exist_ok=True)
        probe = DRAFT_DIR / '单测_不应出现在地图参考.json'
        probe.write_text(json.dumps({'layout': {'name': '草稿',
                                                'zones': [{'id': 'Z1', 'name': '草稿分区'}],
                                                'annotations': []}}), encoding='utf-8')
        try:
            self.workspace._map_projects_cache = None
            projects = self.workspace._scan_map_projects()
            paths = {item['path'] for item in projects}
            self.assertNotIn('projects/delivery_drafts/单测_不应出现在地图参考.json', paths)
        finally:
            probe.unlink(missing_ok=True)

    def test_map_project_scan_reads_annotation_text_field(self):
        """A layout annotation keeps its label in ``text``, not ``name``."""
        projects_root = ROOT / 'projects'
        probe = projects_root / '单测_工位扫描.json'
        probe.write_text(json.dumps({
            'schema_version': '0.2.0',
            'layout': {
                'name': '单测工位扫描布局',
                'zones': [{'id': 'Z1', 'name': '单测分区'}],
                'annotations': [
                    {'id': 'a1', 'kind': 'workstation', 'text': '单测工位甲',
                     'anchor': {'col': 1, 'row': 1}},
                    {'id': 'a2', 'kind': 'access_point', 'text': '单测接入点乙',
                     'anchor': {'col': 2, 'row': 1}},
                    {'id': 'a3', 'kind': 'workstation', 'name': '旧字段工位丙',
                     'anchor': {'col': 3, 'row': 1}},
                ],
            },
        }, ensure_ascii=False), encoding='utf-8')
        from map_library import save_map
        uri=save_map(self.workspace.local_store,dict(json.loads(probe.read_text(encoding='utf8')),project_id=probe.stem))['path']
        try:
            self.workspace._map_projects_cache = None
            projects = self.workspace._scan_map_projects()
            entry = next(item for item in projects if item['path']==uri)
            self.assertIn('单测工位甲', entry['workstations'])
            self.assertIn('单测接入点乙', entry['access_points'])
            self.assertIn('旧字段工位丙', entry['workstations'])
            self.assertIn('单测分区', entry['zones'])
        finally:
            probe.unlink(missing_ok=True)
            self.workspace._map_projects_cache = None

    def test_map_project_scan_detects_new_file_without_restart_and_orders_newest_first(self):
        from delivery_api import MAX_MAP_PROJECT_BYTES
        self.assertGreaterEqual(MAX_MAP_PROJECT_BYTES, 50_000_000)
        before_paths = {item['path'] for item in self.workspace._scan_map_projects()}
        probe = ROOT / 'projects' / '单测_新保存示范车间工位.json'
        probe.write_text(json.dumps({
            'schema_version': '0.2.0',
            'layout': {
                'name': '单测新保存布局',
                'zones': [],
                'annotations': [
                    {'id': 'a1', 'kind': 'workstation', 'text': '单测新工位',
                     'anchor': {'col': 10, 'row': 20}},
                ],
            },
        }, ensure_ascii=False), encoding='utf-8')
        from map_library import save_map
        uri=save_map(self.workspace.local_store,dict(json.loads(probe.read_text(encoding='utf8')),project_id=probe.stem))['path']
        try:
            projects = self.workspace._scan_map_projects()
            self.assertTrue(projects)
            self.assertEqual(projects[0]['path'], uri)
            self.assertIn('单测新工位', projects[0]['workstations'])
            self.assertNotIn(uri, before_paths)
        finally:
            probe.unlink(missing_ok=True)
            self.workspace._map_file_cache.pop(str(probe), None)

    def test_draft_directory_is_the_only_write_target(self):
        before = {path.relative_to(ROOT).as_posix()
                  for path in ROOT.glob('projects/**/*.json')}
        target = self.workspace.save_draft({'draft_name': '单测_写盘边界', 'state': {'k': 1}})
        after={path.relative_to(ROOT).as_posix() for path in ROOT.glob('projects/**/*.json')}
        self.assertEqual(after,before)
        self.assertEqual(self.workspace._read_draft(target['draft_name'])['state'],{'k':1})

    def test_scan_local_xlsx_excludes_lock_files(self):
        from delivery_api import DeliveryWorkspace
        with tempfile.TemporaryDirectory(prefix='local_xlsx_') as tmp:
            root = Path(tmp)
            sys_in = root / '系统输入'
            dual_dir = root / 'examples' / 'dual_train_test_data'
            sys_in.mkdir(parents=True)
            dual_dir.mkdir(parents=True)
            (sys_in / '~$01车计划.xlsx').write_bytes(b'lock')
            (sys_in / '01车计划.xlsx').write_bytes(b'plan')
            (sys_in / '示范线路Bom清单.xlsx').write_bytes(b'bom')
            (dual_dir / '02车计划.xlsx').write_bytes(b'plan2')
            ws = DeliveryWorkspace(root)
            res = ws._scan_local_xlsx()
            self.assertEqual([x['name'] for x in res['bom_files']], [])
            plan_names = {x['name'] for x in res['plan_files']}
            self.assertEqual(plan_names, set())
            self.assertNotIn('~$01车计划.xlsx', plan_names)


if __name__ == '__main__':
    unittest.main()
