"""Unit and HTTP integration tests for plant_map_overlay and I09 map replay flow."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import app
import plant_map_overlay as pmo
from delivery_api import DeliveryWorkspace
from plant_api import PlantWorkspace


def _write_sample_layout(path: Path, *, paved: bool) -> None:
    cells = [
        {'col': 2, 'row': 0, 'terrain_id': 'T_WALL'},
        {'col': 2, 'row': 1, 'terrain_id': 'T_WALL'},
    ]
    if paved:
        for col, row in ((1, 1), (1, 2), (2, 2), (3, 2), (3, 1)):
            cells.append({'col': col, 'row': row, 'terrain_id': 'T_AISLE'})
    payload = {
        'layout': {
            'name': path.stem,
            'grid': {
                'columns': 6,
                'rows': 5,
                'cell_size_m': 1.0,
                'default_terrain_id': 'T_OUTSIDE',
            },
            'terrain_types': [
                {'id': 'T_OUTSIDE', 'kind': 'outside'},
                {'id': 'T_WALL', 'kind': 'wall'},
                {'id': 'T_AISLE', 'kind': 'aisle'},
            ],
            'cells': cells,
            'annotations': [
                {'id': 'P_STORE', 'kind': 'access_point', 'text': '发料点', 'anchor': {'col': 1, 'row': 1}},
                {'id': 'P_DEST', 'kind': 'workstation', 'text': '工位点', 'anchor': {'col': 3, 'row': 1}},
                {'id': 'P_DEPOT', 'kind': 'access_point', 'text': '待命点', 'anchor': {'col': 1, 'row': 2}},
            ],
        }
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')


class PlantMapOverlayUnitTests(unittest.TestCase):
    def test_planned_roads_avoids_ground_shortcut_and_rejects_broken_road(self):
        roads = {(0, r) for r in range(4)} | {(4, r) for r in range(4)} | {(c, 3) for c in range(5)}
        ground = {(c, r) for c in range(1, 4) for r in range(3)}
        info = {'grid': {'columns': 5, 'rows': 4, 'cell_size_m': 1},
                'default_kind': 'outside', 'layout_name': '道路与地面测试',
                'cell_kind': {**{xy: 'aisle' for xy in roads}, **{xy: 'ground' for xy in ground}},
                'points': [{'name': name, 'kind': 'access_point', 'col': col, 'row': 0}
                           for name, col in [('发料点', 0), ('送货点', 4)]]}
        specs = [{'loc_id': 'A', 'name': '发料点'}, {'loc_id': 'B', 'name': '送货点'}]
        direct = pmo.compute_paths_for_specs(info, specs, routing_mode='strict_ground_aisle')
        planned = pmo.compute_paths_for_specs(info, specs, routing_mode='planned_roads')
        self.assertEqual(direct['paths']['A->B']['distance_m'], 4)
        self.assertEqual(planned['paths']['A->B']['distance_m'], 10)
        for edge in planned['paths'].values():
            self.assertTrue(all(tuple(xy) in roads for xy in edge['cells']))
            for a, b in zip(edge['cells'], edge['cells'][1:]):
                self.assertEqual(abs(a[0]-b[0])+abs(a[1]-b[1]), 1)
        info['cell_kind'][(2, 3)] = 'ground'
        self.assertFalse(pmo.compute_paths_for_specs(info, specs, routing_mode='planned_roads')['connected'])

    def test_planned_roads_ground_endpoint_access(self):
        info = {'grid': {'columns': 4, 'rows': 3, 'cell_size_m': 1},
                'default_kind': 'outside', 'layout_name': '接驳测试',
                'cell_kind': {(0, 1): 'ground', (1, 1): 'ground', (2, 1): 'aisle', (3, 1): 'aisle'},
                'points': [{'name': 'A', 'kind': 'access_point', 'col': 0, 'row': 1},
                           {'name': 'B', 'kind': 'access_point', 'col': 3, 'row': 1}]}
        specs = [{'loc_id': k, 'name': k} for k in ['A', 'B']]
        res = pmo.compute_paths_for_specs(info, specs, routing_mode='planned_roads')
        self.assertEqual(res['paths']['A->B']['cells'], [[0, 1], [1, 1], [2, 1], [3, 1]])

    def test_ground_access_spurs_cannot_bridge_separate_roads(self):
        info = {'grid': {'columns': 5, 'rows': 1, 'cell_size_m': 1},
                'default_kind': 'outside', 'layout_name': '断路接驳',
                'cell_kind': {(c, 0): ('aisle' if c in (0, 4) else 'ground') for c in range(5)},
                'points': [{'name': str(c), 'kind': 'access_point', 'col': c, 'row': 0} for c in (1, 2, 3)]}
        specs = [{'loc_id': str(c), 'name': str(c)} for c in (1, 2, 3)]
        self.assertFalse(pmo.compute_paths_for_specs(info, specs, routing_mode='planned_roads')['connected'])

    def test_strict_ground_aisle_connected_vs_unpaved_diagnostic(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / 'projects'
            proj.mkdir(parents=True, exist_ok=True)
            paved_file = proj / 'paved.json'
            unpaved_file = proj / 'unpaved.json'
            _write_sample_layout(paved_file, paved=True)
            _write_sample_layout(unpaved_file, paved=False)

            res_strict_ok = pmo.compute_map_route(
                'projects/paved.json',
                root,
                pickup_name='发料点',
                delivery_name='工位点',
                depot_name='待命点',
                routing_mode='strict_ground_aisle',
                speed_mps=1.5,
            )
            self.assertTrue(res_strict_ok['connected'])
            self.assertEqual(res_strict_ok['routing_mode'], 'strict_ground_aisle')
            self.assertEqual(res_strict_ok['distance_m'], 4.0)
            self.assertEqual(res_strict_ok['travel_s'], 2.67)
            self.assertEqual(res_strict_ok['path_steps'], 5)

            ctx = pmo.build_map_context(
                'projects/paved.json',
                root,
                pickup_name='发料点',
                delivery_name='工位点',
                depot_name='待命点',
                routing_mode='strict_ground_aisle',
                speed_mps=1.5,
            )
            cells = ctx['paths']['STORE->STATION']['cells']
            for c1, c2 in zip(cells, cells[1:]):
                self.assertEqual(abs(c2[0] - c1[0]) + abs(c2[1] - c1[1]), 1)

            res_strict_bad = pmo.compute_map_route(
                'projects/unpaved.json',
                root,
                pickup_name='发料点',
                delivery_name='工位点',
                routing_mode='strict_ground_aisle',
                speed_mps=1.5,
            )
            self.assertFalse(res_strict_bad['connected'])
            self.assertIn('outside', res_strict_bad['reason'])

    def test_avoid_walls_only_four_neighbour_no_wall_crossing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / 'projects'
            proj.mkdir(parents=True, exist_ok=True)
            unpaved_file = proj / 'unpaved.json'
            _write_sample_layout(unpaved_file, paved=False)

            ctx = pmo.build_map_context(
                'projects/unpaved.json',
                root,
                pickup_name='发料点',
                delivery_name='工位点',
                depot_name='待命点',
                routing_mode='avoid_walls_only',
                speed_mps=1.5,
            )
            blocked = {(c, r) for c, r in ctx['cells_by_kind']['wall'] + ctx['cells_by_kind']['obstacle']}
            self.assertIn((2, 0), blocked)
            self.assertIn((2, 1), blocked)
            edge = ctx['paths']['STORE->STATION']
            self.assertEqual(edge['distance_m'], 4.0)
            self.assertNotIn((edge['cells'][0][0], edge['cells'][0][1]), blocked)
            for c1, c2 in zip(edge['cells'], edge['cells'][1:]):
                self.assertEqual(abs(c2[0] - c1[0]) + abs(c2[1] - c1[1]), 1)
                self.assertNotIn((c2[0], c2[1]), blocked)

    def test_real_depot_layout_route_when_present(self):
        root = Path(__file__).resolve().parent.parent
        candidates = [
            'projects/示范车间01车-后续依据-测试图.json',
            'projects/示范检修库设备平面布置图(1) · 系统图纸.json',
        ]
        depot_rel = None
        ok_res = None
        for rel in candidates:
            if not (root / rel).is_file():
                continue
            res = pmo.compute_map_route(
                rel,
                root,
                pickup_name='物料库-发料接入点',
                delivery_name='车体检修区-TC端接驳点',
                routing_mode='avoid_walls_only',
                speed_mps=1.5,
            )
            if res.get('connected'):
                depot_rel = rel
                ok_res = res
                break
        if depot_rel is None or ok_res is None:
            self.skipTest('Real Depot layout with required pickup/delivery points not present')

        self.assertTrue(ok_res['connected'])
        self.assertGreater(ok_res['distance_m'], 0.0)
        self.assertEqual(ok_res['travel_s'], round(ok_res['distance_m'] / 1.5, 2))
        self.assertEqual(ok_res['path_steps'], int(ok_res['distance_m']) + 1)

        strict_res = pmo.compute_map_route(
            depot_rel,
            root,
            pickup_name='物料库-发料接入点',
            delivery_name='车体检修区-TC端接驳点',
            routing_mode='strict_ground_aisle',
            speed_mps=1.5,
        )
        if strict_res['connected']:
            self.assertGreaterEqual(strict_res['distance_m'], ok_res['distance_m'])
            self.assertEqual(strict_res['travel_s'], round(strict_res['distance_m'] / 1.5, 2))
        else:
            self.assertTrue(strict_res.get('reason') or strict_res.get('error'))


class PlantMapOverlayHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        proj = cls.root / 'projects'
        proj.mkdir(parents=True, exist_ok=True)
        _write_sample_layout(proj / 'demo_map.json', paved=True)
        _write_sample_layout(proj / 'unpaved_map.json', paved=False)

        ws = app.Workspace()
        ws.delivery = DeliveryWorkspace(cls.root)
        ws.plant = PlantWorkspace(cls.root)
        from map_library import save_map
        for key in ('demo_map','unpaved_map'):
            p=json.loads((proj/(key+'.json')).read_text(encoding='utf8'))
            p['project_id']=key
            setattr(cls,key,save_map(ws.delivery.local_store,p)['path'])
        app.WORKSPACE = ws
        cls.server = app.bind_server(app.Handler, 0)
        cls.base_url = f'http://127.0.0.1:{cls.server.server_port}'
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)
        app.WORKSPACE = app.Workspace()
        cls._tmp.cleanup()

    def _get_json(self, path: str):
        with urlopen(self.base_url + path, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))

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

    def test_http_map_route_traversal_and_valid(self):
        _, presets = self._get_json('/api/delivery/presets')
        token = presets['token']

        with self.assertRaises(HTTPError) as ctx:
            self._post(
                '/api/delivery/map-route',
                {
                    'map_path': '../outside.json',
                    'pickup_name': '发料点',
                    'delivery_name': '工位点',
                    'routing_mode': 'avoid_walls_only',
                },
                token=token,
            )
        self.assertEqual(ctx.exception.code, 400)

        status, res = self._post(
            '/api/delivery/map-route',
            {
                'map_path': self.unpaved_map,
                'pickup_name': '发料点',
                'delivery_name': '工位点',
                'depot_name': '待命点',
                'routing_mode': 'avoid_walls_only',
                'speed_mps': 1.5,
            },
            token=token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(res['connected'])
        self.assertEqual(res['distance_m'], 4.0)
        self.assertEqual(res['travel_s'], 2.67)
        self.assertEqual(res['path_steps'], 5)

    def test_http_build_snapshot_map_binding_and_saved_replay(self):
        _, presets = self._get_json('/api/delivery/presets')
        token = presets['token']
        self.assertGreaterEqual(len(presets['map_projects']), 1)
        demo_entry = next(item for item in presets['map_projects'] if item['path'] == self.demo_map)
        self.assertEqual(len(demo_entry['points']), 3)

        status, loaded = self._post('/api/delivery/load', {'source_mode': 'builtin_demo'}, token=token)
        self.assertEqual(status, 200)
        case_id = loaded['cases'][0]['case_id']

        status, built = self._post(
            '/api/delivery/build-snapshot',
            {
                'case_id': case_id,
                'days': [11],
                'overlay_params': {
                    'scenario_kind': 'synthetic',
                    'pickup_id': 'STORE',
                    'pickup_name': '发料点',
                    'delivery_id': 'STATION',
                    'delivery_name': '工位点',
                    'cargo_mass_kg': 200.0,
                    'load_s': 20.0,
                    'unload_s': 20.0,
                    'release_s': 0.0,
                    'due_s': 1000.0,
                    'distance_m': 4.0,
                    'travel_s': 2.67,
                    'vehicle': {'id': 'FORK_01', 'type_id': 'FORK_2T', 'capacity_kg': 1000.0},
                    'map_binding': {
                        'map_path': self.demo_map,
                        'routing_mode': 'strict_ground_aisle',
                        'pickup_name': '发料点',
                        'delivery_name': '工位点',
                        'depot_name': '待命点',
                        'speed_mps': 1.5,
                    },
                },
            },
            token=token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(built['ready'], built.get('blocking_gaps'))
        self.assertTrue(all(v['terminal_policy'] == 'return_loc' and v['return_loc_id'] == 'STORE'
                            for v in built['snapshot']['vehicles']))
        self.assertIn('map_context', built)
        self.assertEqual(built['map_context']['routing_mode'], 'strict_ground_aisle')
        self.assertIn('STORE->STATION', built['map_context']['paths'])

        _, fetched = self._get_json(f"/api/delivery/snapshot?snapshot_id={built['snapshot_id']}")
        self.assertEqual(fetched['map_context']['layout_path'], self.demo_map)

        _, plant_loaded = self._post(
            '/api/plant/load_case',
            {'snapshot': fetched['snapshot'], 'map_context': fetched['map_context']},
            token=token,
        )
        self.assertIn('map_context', plant_loaded)
        _, solved = self._post(
            '/api/plant/solve',
            {
                'problem_id': plant_loaded['problem_id'],
                'input_hash': plant_loaded['input_hash'],
                'engine': 'ortools_cpsat',
                'time_limit_s': 5.0,
            },
            token=token,
        )
        self.assertEqual(solved['status'], 'FEASIBLE')
        self.assertTrue(solved['scope']['consolidation'])
        self.assertFalse(solved['scope']['exact_model'])
        self.assertTrue(solved['independent_validation']['valid'])
        for vehicle in fetched['snapshot']['vehicles']:
            acts = [a for a in solved['actions'] if a['vehicle_id'] == vehicle['id']]
            if acts:
                self.assertEqual(acts[-1]['to_loc_id'], 'STORE')

        # Saved replay bundle discovery and loading in PlantWorkspace
        replays_dir = self.root / 'outputs' / 'plant_cases' / 'saved_replays'
        replays_dir.mkdir(parents=True, exist_ok=True)
        bundle_path = replays_dir / 'sample_replay.bundle.json'
        bundle_path.write_text(
            json.dumps(
                {
                    'bundle_version': '1.0.0',
                    'label': '样例回放包',
                    'snapshot': fetched['snapshot'],
                    'map_context': fetched['map_context'],
                    'solve_result': solved,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding='utf-8',
        )
        pw = PlantWorkspace(self.root)
        pw.local_store.put_document('legacy_replays',bundle_path.name,json.loads(bundle_path.read_bytes()))
        bundle_path.unlink()
        cases = pw.list_cases()['cases']
        saved_item = next((c for c in cases if c['case_id'] == 'saved:sample_replay.bundle.json'), None)
        self.assertIsNotNone(saved_item)
        replay_loaded = pw.load_case({'case_id': 'saved:sample_replay.bundle.json'})
        self.assertEqual(replay_loaded['map_context']['layout_path'], self.demo_map)
        self.assertEqual(replay_loaded['saved_result']['status'], 'FEASIBLE')

    def test_http_multi_dest_map_route_snapshot_solve_and_save_replay(self):
        # Create a paved 4-point layout in temp projects/
        multi_path = self.root / 'projects' / 'multi_dest.json'
        cells = [
            {'col': 2, 'row': 0, 'terrain_id': 'T_WALL'},
            {'col': 2, 'row': 1, 'terrain_id': 'T_WALL'},
        ]
        for col, row in ((1, 1), (1, 2), (2, 2), (3, 2), (3, 1), (4, 2)):
            cells.append({'col': col, 'row': row, 'terrain_id': 'T_AISLE'})
        multi_path.write_text(
            json.dumps({
                'layout': {
                    'name': 'multi_dest',
                    'grid': {'columns': 6, 'rows': 5, 'cell_size_m': 1.0, 'default_terrain_id': 'T_OUTSIDE'},
                    'terrain_types': [
                        {'id': 'T_OUTSIDE', 'kind': 'outside'},
                        {'id': 'T_WALL', 'kind': 'wall'},
                        {'id': 'T_AISLE', 'kind': 'aisle'},
                    ],
                    'cells': cells,
                    'annotations': [
                        {'id': 'P_STORE', 'kind': 'access_point', 'text': '发料点', 'anchor': {'col': 1, 'row': 1}},
                        {'id': 'P_TC', 'kind': 'workstation', 'text': 'TC工位', 'anchor': {'col': 3, 'row': 1}},
                        {'id': 'P_FULL', 'kind': 'workstation', 'text': '全列工位', 'anchor': {'col': 4, 'row': 2}},
                        {'id': 'P_DEPOT', 'kind': 'access_point', 'text': '叉车待命', 'anchor': {'col': 1, 'row': 2}},
                    ],
                }
            }, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )

        _, presets = self._get_json('/api/delivery/presets')
        token = presets['token']

        status, mres = self._post(
            '/api/delivery/map-route',
            {
                'map_path': 'projects/multi_dest.json',
                'pickup_name': '发料点',
                'delivery_name': 'TC工位',
                'depot_name': '叉车待命',
                'extra_destinations': [{'loc_id': 'FULL_TRAIN', 'name': '全列工位'}],
                'routing_mode': 'strict_ground_aisle',
                'speed_mps': 1.5,
            },
            token=token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(mres['connected'])
        self.assertEqual(mres['legs']['DEPOT->STORE']['distance_m'], 1.0)
        self.assertEqual(mres['legs']['STORE->STATION']['distance_m'], 4.0)
        self.assertEqual(mres['legs']['STORE->FULL_TRAIN']['distance_m'], 4.0)

        _, loaded = self._post('/api/delivery/load', {'source_mode': 'builtin_demo'}, token=token)
        case_id = loaded['cases'][0]['case_id']
        filtered = self._post('/api/delivery/filter-day', {'case_id': case_id, 'days': [11]}, token=token)[1]
        cands = filtered['case']['delivery_candidates']
        self.assertGreaterEqual(len(cands), 2)

        p1, p2 = cands[0]['process_name'], cands[1]['process_name']
        status, built = self._post(
            '/api/delivery/build-snapshot',
            {
                'case_id': case_id,
                'days': [11],
                'overlay_params': {
                    'scenario_kind': 'synthetic',
                    'pickup_id': 'STORE',
                    'pickup_name': '发料点',
                    'delivery_id': 'TC_END',
                    'delivery_name': 'TC工位',
                    'depot_name': '叉车待命',
                    'cargo_mass_kg': 200.0,
                    'load_s': 20.0,
                    'unload_s': 20.0,
                    'release_s': 0.0,
                    'due_s': 1000.0,
                    'distance_m': 4.0,
                    'travel_s': 2.67,
                    'vehicle': {'id': 'FORK_01', 'type_id': 'FORK_2T', 'capacity_kg': 1000.0},
                    'candidate_deliveries': {
                        p1: {'delivery_id': 'TC_END', 'delivery_name': 'TC工位'},
                        p2: {'delivery_id': 'FULL_TRAIN', 'delivery_name': '全列工位'},
                    },
                    'map_binding': {
                        'map_path': 'projects/multi_dest.json',
                        'routing_mode': 'strict_ground_aisle',
                        'pickup_name': '发料点',
                        'delivery_name': 'TC工位',
                        'depot_name': '叉车待命',
                        'speed_mps': 1.5,
                    },
                },
            },
            token=token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(built['ready'], built.get('blocking_gaps'))
        dest_ids = {t['dest_id'] for t in built['snapshot']['tasks']}
        self.assertEqual(dest_ids, {'TC_END', 'FULL_TRAIN'})
        self.assertEqual(built['snapshot']['vehicles'][0]['init_loc_id'], 'DEPOT')
        self.assertIn('DEPOT->STORE', built['map_context']['paths'])
        self.assertIn('STORE->FULL_TRAIN', built['map_context']['paths'])

        _, plant_loaded = self._post(
            '/api/plant/load_case',
            {'snapshot': built['snapshot'], 'map_context': built['map_context']},
            token=token,
        )
        _, solved = self._post(
            '/api/plant/solve',
            {
                'problem_id': plant_loaded['problem_id'],
                'input_hash': plant_loaded['input_hash'],
                'engine': 'ortools_cpsat',
                'time_limit_s': 5.0,
            },
            token=token,
        )
        self.assertEqual(solved['status'], 'FEASIBLE')
        self.assertTrue(solved['scope']['consolidation'])
        self.assertFalse(solved['scope']['exact_model'])
        self.assertTrue(solved['independent_validation']['valid'])

        # Reject invalid/traversal replay names
        for bad_name in ('', '../evil', 'sub/name', 'bad:name'):
            with self.subTest(bad_name=bad_name):
                with self.assertRaises(HTTPError) as ctx:
                    self._post(
                        '/api/plant/save_replay',
                        {'name': bad_name, 'run_id': solved['run_id'], 'map_context': built['map_context']},
                        token=token,
                    )
                self.assertEqual(ctx.exception.code, 400)

        # Save valid replay bundle and reload it via HTTP
        status, saved = self._post(
            '/api/plant/save_replay',
            {'name': '多终点测试回放', 'run_id': solved['run_id'], 'map_context': built['map_context']},
            token=token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(saved['case_id'], 'saved:多终点测试回放.bundle.json')
        _, cases_payload = self._get_json('/api/plant/cases')
        self.assertTrue(any(c['case_id'] == saved['case_id'] for c in cases_payload['cases']))
        _, reloaded = self._post('/api/plant/load_case', {'case_id': saved['case_id']}, token=token)
        self.assertEqual(reloaded['map_context']['layout_path'], 'projects/multi_dest.json')
        self.assertEqual(reloaded['saved_result']['status'], 'FEASIBLE')

    def test_http_plant_list_maps_and_manual_bind_map_with_mapping_and_mode_switch(self):
        _, maps_payload = self._get_json('/api/plant/maps')
        self.assertIn('map_projects', maps_payload)
        map_paths = [m['path'] for m in maps_payload['map_projects']]
        self.assertIn(self.demo_map, map_paths)
        self.assertIn(self.unpaved_map, map_paths)

        _, cases_payload = self._get_json('/api/plant/cases')
        token = cases_payload['token']
        _, l1_loaded = self._post('/api/plant/load_case', {'case_id': 'builtin:L1-T01'}, token=token)
        pid = l1_loaded['problem_id']
        ihash = l1_loaded['input_hash']

        # Missing token rejected with 403
        with self.assertRaises(HTTPError) as ctx_403:
            self._post(
                '/api/plant/bind_map',
                {'problem_id': pid, 'input_hash': ihash, 'map_path': self.demo_map},
                token=None,
            )
        self.assertEqual(ctx_403.exception.code, 403)

        # Path traversal rejected with 400
        with self.assertRaises(HTTPError) as ctx_trav:
            self._post(
                '/api/plant/bind_map',
                {'problem_id': pid, 'input_hash': ihash, 'map_path': '../outside.json'},
                token=token,
            )
        self.assertEqual(ctx_trav.exception.code, 400)

        # Tampered input_hash rejected with 400
        with self.assertRaises(HTTPError) as ctx_hash:
            self._post(
                '/api/plant/bind_map',
                {'problem_id': pid, 'input_hash': 'tampered', 'map_path': self.demo_map},
                token=token,
            )
        self.assertEqual(ctx_hash.exception.code, 400)

        # Unmatched point names trigger needs_mapping=True without fabricating coords
        _, need_map = self._post(
            '/api/plant/bind_map',
            {
                'problem_id': pid,
                'input_hash': ihash,
                'map_path': self.demo_map,
                'routing_mode': 'strict_ground_aisle',
            },
            token=token,
        )
        self.assertFalse(need_map['bound'])
        self.assertTrue(need_map['needs_mapping'])
        self.assertGreaterEqual(len(need_map['unmatched_locations']), 1)
        self.assertEqual(len(need_map['available_points']), 3)

        # Provide explicit location_mapping for L1-T01 (DEPOT / WH -> STORE -> LINE_1)
        loc_map = {}
        for loc in l1_loaded['snapshot']['locations']:
            lid = loc['id']
            if 'WH' in lid or 'STORE' in lid:
                loc_map[lid] = '发料点'
            elif 'LINE' in lid or 'ST' in lid:
                loc_map[lid] = '工位点'
            else:
                loc_map[lid] = '待命点'

        _, bound_ok = self._post(
            '/api/plant/bind_map',
            {
                'problem_id': pid,
                'input_hash': ihash,
                'map_path': self.demo_map,
                'routing_mode': 'strict_ground_aisle',
                'location_mapping': loc_map,
            },
            token=token,
        )
        self.assertTrue(bound_ok['bound'])
        self.assertTrue(bound_ok['connected'])
        self.assertEqual(bound_ok['map_context']['layout_path'], self.demo_map)
        self.assertEqual(bound_ok['map_context']['routing_mode'], 'strict_ground_aisle')

        # Binding unpaved map in strict mode returns connected=False diagnostic
        _, unpaved_strict = self._post(
            '/api/plant/bind_map',
            {
                'problem_id': pid,
                'input_hash': ihash,
                'map_path': self.unpaved_map,
                'routing_mode': 'strict_ground_aisle',
                'location_mapping': loc_map,
            },
            token=token,
        )
        self.assertFalse(unpaved_strict['bound'])
        self.assertFalse(unpaved_strict['needs_mapping'])
        self.assertFalse(unpaved_strict['connected'])

        # Switching to avoid_walls_only succeeds on unpaved map
        _, unpaved_est = self._post(
            '/api/plant/bind_map',
            {
                'problem_id': pid,
                'input_hash': ihash,
                'map_path': self.unpaved_map,
                'routing_mode': 'avoid_walls_only',
                'location_mapping': loc_map,
            },
            token=token,
        )
        self.assertTrue(unpaved_est['bound'])
        self.assertEqual(unpaved_est['map_context']['routing_mode'], 'avoid_walls_only')

        # Solve and save_replay persists server-cached bound map_context even when omitted in POST body
        _, solved = self._post(
            '/api/plant/solve',
            {'problem_id': pid, 'input_hash': ihash, 'engine': 'ortools_cpsat', 'time_limit_s': 5.0},
            token=token,
        )
        self.assertEqual(solved['status'], 'PROVEN_OPTIMAL')
        _, saved = self._post(
            '/api/plant/save_replay',
            {'name': '手动绑图回放', 'run_id': solved['run_id']},
            token=token,
        )
        _, reloaded = self._post('/api/plant/load_case', {'case_id': saved['case_id']}, token=token)
        self.assertEqual(reloaded['map_context']['layout_path'], self.unpaved_map)

    def test_apply_map_recompiles_solver_routes_without_changing_original(self):
        workspace = PlantWorkspace(self.root)
        loaded = workspace.load_case({'case_id': 'builtin:L1-T01'})
        original = loaded['snapshot']
        mapping = {'A': '发料点', 'B': '工位点'}
        bound = workspace.bind_map({'problem_id': loaded['problem_id'], 'input_hash': loaded['input_hash'],
                                    'map_path': self.demo_map, 'routing_mode': 'planned_roads',
                                    'location_mapping': mapping, 'apply_routing': True})
        configured = bound['configured_case']
        self.assertNotEqual(configured['input_hash'], loaded['input_hash'])
        self.assertEqual(workspace.snapshots[loaded['problem_id']], original)
        for route in configured['snapshot']['routing']:
            edge = bound['map_context']['paths'][f"{route['from_loc_id']}->{route['to_loc_id']}"]
            self.assertEqual(route['distance_m'], edge['distance_m'])
            self.assertEqual(route['travel_s'], 4.0)  # Preserve original 1m/s, use new 4m road.
        self.assertNotIn('saved_result', configured)
        self.assertEqual(bound['map_context']['warnings'], [])


if __name__ == '__main__':
    unittest.main()
