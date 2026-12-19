from pathlib import Path
import tempfile
import unittest
from library_fixture import activated
import os
from copy import deepcopy

from daily_planning import DailyPlanningWorkspace, parse_owner_tech
from delivery_api import DeliveryWorkspace, DeliveryApiError, demo_defaults
from plant_api import PlantWorkspace


class DailyPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='两列车计划_')
        self.addCleanup(self.temp.cleanup)
        prior = os.environ.get('LOGISTICS_TEST_DATA_ROOT')
        os.environ['LOGISTICS_TEST_DATA_ROOT'] = str(Path(self.temp.name) / 'isolated-data')
        def restore_environment():
            if prior is None: os.environ.pop('LOGISTICS_TEST_DATA_ROOT', None)
            else: os.environ['LOGISTICS_TEST_DATA_ROOT'] = prior
        self.addCleanup(restore_environment)
        self.owner = DeliveryWorkspace(Path(self.temp.name))
        self.daily = DailyPlanningWorkspace(self.owner)
        self.loaded = [self.daily.load({'slot': s, 'source_mode': 'builtin_demo', 'train_id': str(6 + i)}) for i, s in enumerate(('A', 'B'))]
        self.data = {'plan_date': '2026-12-08', 'trains': []}
        for i, src in enumerate(self.loaded):
            self.data['trains'].append({'slot': src['slot'], 'source_id': src['source_id'],
                'train_id': ['06', '07'][i], 'maintenance_day': 11 + i,
                'source': {k: src[k] for k in ('source_mode', 'plan_path', 'bom_path', 'plan_sheet', 'bom_sheet', 'sources')},
                'selections': [{'process_id': 'plan:5', 'cars': [1], 'start_hour': 2 + i, 'end_hour': 4, 'delivery_name': ''}]})
        self.data['overlay_params'] = dict(demo_defaults(), end_s=37800, load_s=30, unload_s=30)

    def test_production_refuses_demo_load_and_previously_open_demo(self):
        self.owner.local_store.set_env_mode('production')
        with self.assertRaisesRegex(DeliveryApiError, '正式生产库'):
            self.daily.load({'slot': 'C', 'source_mode': 'builtin_demo', 'train_id': '08'})
        with self.assertRaisesRegex(DeliveryApiError, '正式生产库'):
            self.daily.dispatch('confirm', {'state': self.data, 'request_id': 'demo-no-write'})
        with self.owner.local_store.connection() as con:
            self.assertEqual(con.execute('SELECT count(*) FROM plans').fetchone()[0], 0)

    def test_legacy_synthetic_template_without_map_builds(self):
        data = deepcopy(self.data)
        data['overlay_params'].update(parameter_regime='synthetic',
                                      map_binding={'routing_mode': 'planned_roads', 'speed_mps': 1.5})
        self.assertTrue(self.daily.build(data)['ready'])

    def test_two_trains_keep_distinct_events_and_shared_fleet(self):
        before = deepcopy(self.daily.sources['A']['workspace'].plan['sheets'][0].as_dict())
        result = self.daily.build(self.data)
        self.assertTrue(result['ready'])
        snap = result['snapshot']
        self.assertEqual(len(snap['tasks']), 2)
        self.assertEqual(len(snap['vehicles']), 1)
        self.assertEqual(len({t['id'] for t in snap['tasks']}), 2)
        self.assertEqual(len({t['demand_id'] for t in snap['tasks']}), 2)
        sidecar = result['provenance']['sidecar']['tasks']
        self.assertEqual({t['train_id'] for t in sidecar}, {'06', '07'})
        self.assertEqual({t['process_id'] for t in sidecar}, {'plan:5'})
        self.assertTrue(all(t['planned_status'] == 'planned' for t in sidecar))
        self.assertEqual(before, self.daily.sources['A']['workspace'].plan['sheets'][0].as_dict())
        plant = PlantWorkspace(Path(self.temp.name), delivery_workspace=self.owner)
        loaded = plant.dispatch('load_case', {'case_id': 'delivery:' + result['snapshot_id']})
        self.assertEqual(loaded['snapshot']['input_hash'], snap['input_hash'])
        # Production inputs without a map must now be blocked. Keep the fleet
        # compiler/solver assertion below as an explicitly standalone case.
        report = plant.dispatch('preflight', {'problem_id': snap['problem_id'], 'input_hash': snap['input_hash']})
        self.assertFalse(report['ready'])
        self.assertTrue(any(c['code'] == 'MAP_REQUIRED' and c['status'] == 'blocked' for c in report['checks']))
        plant.load_case({'snapshot': snap})
        solved = plant.solve({'problem_id': snap['problem_id'], 'input_hash': snap['input_hash'], 'time_limit_s': 2})
        self.assertIn(solved['status'], ('FEASIBLE', 'PROVEN_OPTIMAL', 'OPTIMAL'))
        self.assertTrue(solved['independent_validation']['valid'])

    def test_manual_bom_process_and_single_active_train(self):
        self.data['trains'][0]['selections'][0]['process_id'] = 'bom:4'
        self.data['trains'][1]['selections'] = []
        result = self.daily.build(self.data)
        self.assertTrue(result['ready'])
        self.assertEqual(len(result['snapshot']['tasks']), 1)
        self.assertEqual(result['provenance']['sidecar']['tasks'][0]['process_id'], 'bom:4')

    def test_duplicate_plan_and_bom_selection_is_blocked(self):
        item = deepcopy(self.data['trains'][0]['selections'][0])
        item['process_id'] = 'bom:4'
        self.data['trains'][0]['selections'].append(item)
        result = self.daily.build(self.data)
        self.assertFalse(result['ready'])
        self.assertIn('daily_duplicate_material', {g['code'] for g in result['blocking_gaps']})

    def test_demo_backlog_reopens_eleven_operations_without_duplicate_delivery(self):
        from production_data import ProductionData

        repo = ProductionData(self.owner.local_store)
        src = self.loaded[0]
        train = self.data['trains'][0]
        train['source']['batch_id'] = src['batch_id']
        train['selections'] = []
        for item in src['catalog']:
            cars = item['scope_cars']
            if not cars:
                cars = [1]
                repo.set_scope({'task_id': item['task_id'], 'cars': cars, 'reason': '演示范围核对'})
            train['selections'].append(dict(process_id=item['process_id'], cars=cars, origin='backlog',
                                            start_hour=1, end_hour=4, delivery_name=''))
        state = {'plan_date': '2026-10-26', 'trains': [train]}
        preview = self.daily.preview(state)
        self.assertEqual(preview['blocking_gaps'], [])
        self.assertEqual(len(preview['operations']), 11)
        self.assertEqual(sum(len(op['cars']) for op in preview['operations']), 12)
        self.assertEqual(len(preview['events']), 5)
        self.assertCountEqual([line['code'] for event in preview['events'] for line in event['bom_lines']],
                              ['M_BATTERY', 'M_BATTERY_CELL', 'M_GUARD', 'M_GUARD_SEAL', 'M_AC', 'M_MOTOR', 'M_BRAKE'])
        plan = self.daily.dispatch('confirm', {'state': state, 'request_id': 'demo-backlog'})
        self.assertEqual(len(repo.detail(plan['plan_id'])['deliveries']), 7)
        self.owner.local_store.close_all()
        reopened = DeliveryWorkspace(Path(self.temp.name))
        self.addCleanup(reopened.local_store.close_all)
        built = reopened.dispatch('daily/build-confirmed', dict(confirmed_plan_id=plan['plan_id'],
                                                               confirmed_plan_revision=1))
        self.assertTrue(built['ready'], built)
        self.assertEqual(built['task_count'], 5)
        prov = reopened.get_snapshot(built['snapshot_id'])['provenance']
        self.assertEqual(len(prov['daily_plan']['operations']), 11)
        self.assertEqual({t['process_id'] for t in prov['sidecar']['tasks']},
                         {'plan:5', 'plan:6', 'plan:7', 'plan:8', 'plan:9'})

    def test_demo_backlog_different_destinations_still_conflict(self):
        train = self.data['trains'][0]
        train['selections'][0]['origin'] = 'backlog'
        train['selections'].append(dict(train['selections'][0], process_id='bom:4', delivery_name='另一个工位'))
        gaps = self.daily.preview(self.data)['blocking_gaps']
        self.assertIn('daily_duplicate_material', {g['code'] for g in gaps})

    def test_demo_backlog_merge_boundaries_and_real_plan_isolation(self):
        # 1. Demo backlog paired items with overlapping non-identical hours still conflict.
        non_identical = deepcopy(self.data)
        tr = non_identical['trains'][0]
        tr['selections'] = [
            {'process_id': 'plan:5', 'cars': [1], 'origin': 'backlog', 'start_hour': 1, 'end_hour': 4, 'delivery_name': ''},
            {'process_id': 'bom:4', 'cars': [1], 'origin': 'backlog', 'start_hour': 2, 'end_hour': 4, 'delivery_name': ''},
        ]
        gaps = self.daily.preview(non_identical)['blocking_gaps']
        self.assertIn('daily_duplicate_material', {g['code'] for g in gaps})

        # 2. Mixed daily + backlog selections on demo still conflict.
        mixed_origin = deepcopy(non_identical)
        mixed_origin['trains'][0]['selections'][0]['origin'] = 'daily'
        mixed_origin['trains'][0]['selections'][1]['start_hour'] = 1
        gaps = self.daily.preview(mixed_origin)['blocking_gaps']
        self.assertIn('daily_duplicate_material', {g['code'] for g in gaps})

        # 3. Explicit user non-material resolution on demo backlog is preserved (not overridden).
        explicit_res = deepcopy(self.data)
        explicit_res['trains'][0]['selections'] = [
            {'process_id': 'plan:9', 'cars': [1], 'origin': 'backlog', 'start_hour': 1, 'end_hour': 4, 'delivery_name': ''},
            {'process_id': 'bom:10', 'cars': [1], 'origin': 'backlog', 'start_hour': 1, 'end_hour': 4, 'delivery_name': ''},
        ]
        explicit_res['trains'][0]['reconciliation_resolutions'] = {
            'plan_unmapped': {'9': {'action': 'no_delivery_needed'}},
            'bom_unscheduled': {},
        }
        explicit_res['trains'][1]['selections'] = []
        preview = self.daily.preview(explicit_res)
        self.assertEqual(preview['blocking_gaps'], [])
        self.assertEqual([e['daily_meta']['process_id'] for e in preview['events']], ['bom:10'])

        # 4. Custom/real workbooks NEVER invoke demo backlog merging, even if sheet/rows/origin match.
        from library_api import upload
        demo_plan_path, demo_bom_path, _ = self.owner._build_demo()
        real_owner = DeliveryWorkspace(Path(self.temp.name) / '自定义计划边界隔离')
        self.addCleanup(real_owner.local_store.close_all)
        upload(real_owner.local_store, 'plan', '01车自定义计划.xlsx', Path(demo_plan_path).read_bytes())
        upload(real_owner.local_store, 'bom', '自定义BOM.xlsx', Path(demo_bom_path).read_bytes())
        real_daily = DailyPlanningWorkspace(real_owner)
        src = activated(real_daily, {'slot': 'A', 'train_id': '01', 'source_mode': 'custom',
                                     'plan_path': str(demo_plan_path), 'bom_path': str(demo_bom_path)})
        self.assertEqual(src['source_mode'], 'custom')
        real_state = {
            'plan_date': '2026-10-26',
            'trains': [{
                'slot': 'A', 'source_id': src['source_id'], 'batch_id': src['batch_id'],
                'train_id': '01', 'maintenance_day': 11,
                'source': {k: src[k] for k in ('source_mode', 'plan_path', 'bom_path', 'plan_sheet', 'bom_sheet', 'sources', 'batch_id')},
                'selections': [
                    {'process_id': 'plan:5', 'cars': [1], 'origin': 'backlog', 'start_hour': 1, 'end_hour': 4, 'delivery_name': ''},
                    {'process_id': 'bom:4', 'cars': [1], 'origin': 'backlog', 'start_hour': 1, 'end_hour': 4, 'delivery_name': ''},
                ],
            }],
        }
        real_gaps = real_daily.preview(real_state)['blocking_gaps']
        self.assertIn('daily_duplicate_material', {g['code'] for g in real_gaps})

    def test_real_workbook_as_two_templates_uses_independent_bom_profiles(self):
        root = Path(__file__).resolve().parents[1]
        from delivery_input.xlsx import sha256_file
        from library_api import upload
        # The isolated library starts empty. Import copies via the normal API;
        # dbfile: identifiers are not paths to the original Excel files.
        inputs = root / '系统输入'
        paths = {'plan': inputs / '01车计划.xlsx', 'bom': inputs / '市域轨交架修项目一期Bom清单20261201.xlsx'}
        if not all(path.is_file() for path in paths.values()):
            self.skipTest('未提供双车型回归用的计划和 BOM 工作簿')
        owner = DeliveryWorkspace(Path(self.temp.name) / '真实资料隔离')
        hashes = {k: sha256_file(path) for k, path in paths.items()}
        for kind, path in paths.items():
            upload(owner.local_store, kind, path.name, path.read_bytes())
        daily = DailyPlanningWorkspace(owner)
        data = deepcopy(self.data)
        # Reuse the real 06-car plan as a template, not an assertion of a real 07-car schedule.
        for idx, (slot, number) in enumerate((('A', '06'), ('B', '07'))):
            result = activated(daily, {'slot': slot, 'train_id': number, 'source_mode': 'real'})
            self.assertIn('普通' if slot == 'A' else '轮缘', result['bom_sheet'])
            proc = next(p for p in result['catalog'] if p['source'] == 'plan' and p['name'] == '蓄电池检修')
            t = data['trains'][idx]
            t.update(source_id=result['source_id'], train_id=number)
            t['selections'][0]['process_id'] = proc['process_id']
        result = daily.build(data)
        self.assertTrue(result['ready'], result)
        self.assertEqual({t['train_id'] for t in result['provenance']['sidecar']['tasks']}, {'06', '07'})
        for k in ('plan', 'bom'):
            self.assertEqual(sha256_file(paths[k]), hashes[k])
        # The local workbook currently has no 02-lot sheet: fallback needs manual confirmation.
        missing = activated(daily, {'slot': 'B', 'train_id': '29', 'source_mode': 'real'})
        if missing['train_bom_profile'].get('warning'):
            data['trains'][1].update(source_id=missing['source_id'], train_id='29')
            blocked = daily.build(data)
            self.assertFalse(blocked['ready'])
            self.assertIn('daily_bom_profile_unconfirmed', {g['code'] for g in blocked['blocking_gaps']})
            selected = activated(daily, {'slot': 'B', 'train_id': '29', 'source_mode': 'real',
                                         'bom_sheet': missing['bom_sheet']})
            self.assertTrue(selected['bom_confirmed'])
            data['trains'][1]['source_id'] = selected['source_id']
            self.assertTrue(daily.build(data)['ready'])
        for kind, path in paths.items():
            self.assertEqual(sha256_file(path), hashes[kind])

    def test_validation(self):
        for change in ('same_train', 'empty_cars', 'bad_time', 'unknown', 'duplicate', 'no_selection', 'stale'):
            with self.subTest(change=change):
                d = deepcopy(self.data)
                s = d['trains'][0]['selections'][0]
                if change == 'same_train': d['trains'][1]['train_id'] = '06'
                elif change == 'empty_cars': s['cars'] = []
                elif change == 'bad_time': s['start_hour'] = 8; s['end_hour'] = 1
                elif change == 'unknown': s['process_id'] = 'plan:999999'
                elif change == 'duplicate': d['trains'][0]['selections'].append(deepcopy(s))
                elif change == 'no_selection':
                    for t in d['trains']: t['selections'] = []
                elif change == 'stale': d['trains'][0]['source_id'] = 'old'
                with self.assertRaises(DeliveryApiError): self.daily.prepare(d)

    def test_chinese_bom_draft_round_trip_and_source_change(self):
        self.daily.dispatch('save', {'draft_name': '两列车今日计划', 'state': self.data})
        self.assertFalse((self.owner.drafts_dir / '两列车今日计划.json').exists())
        saved = self.owner.local_store.get_document('delivery_drafts','两列车今日计划')
        self.assertEqual(saved['state']['trains'][1]['train_id'], '07')
        restored = self.daily.dispatch('restore', {'draft_name': '两列车今日计划'})
        self.assertEqual(restored['state']['trains'][0]['selections'], self.data['trains'][0]['selections'])
        self.assertTrue(self.daily.build(restored['state'])['ready'])
        saved['state']['trains'][0]['source']['sources']['plan']['sha256'] = 'changed'
        self.owner.local_store.put_document('delivery_drafts','两列车今日计划',saved)
        with self.assertRaises(DeliveryApiError): self.daily.dispatch('restore', {'draft_name': '两列车今日计划'})

    def test_blank_delivery_name_preserves_resolved_destination(self):
        result = self.daily.build(self.data)
        self.assertTrue(result['ready'])
        sidecar = result['provenance']['sidecar']['tasks']
        self.assertEqual([t['delivery_name'] for t in sidecar], ['演示送货点（合成）', '演示送货点（合成）'])

    def test_car_scope_mismatch_reports_distinct_gap_code(self):
        # Genuinely unmapped fuzzy row in demo still reports daily_process_unmapped.
        unmapped_data = deepcopy(self.data)
        unmapped_data['trains'][0]['selections'][0]['process_id'] = 'plan:9'
        unmapped_res = self.daily.build(unmapped_data)
        self.assertFalse(unmapped_res['ready'])
        self.assertIn('daily_process_unmapped', {g['code'] for g in unmapped_res['blocking_gaps']})

        root = Path(__file__).resolve().parents[1]
        owner = DeliveryWorkspace(root)
        detected = owner._detect_real_sources()
        if not (detected['plan']['exists'] and detected['bom']['exists']):
            return
        daily = DailyPlanningWorkspace(owner)
        loaded_a = activated(daily, {'slot': 'A', 'train_id': '06', 'source_mode': 'real'})
        loaded_b = activated(daily, {'slot': 'B', 'train_id': '07', 'source_mode': 'real'})
        proc = next(p for p in loaded_a['catalog'] if p['source'] == 'plan' and p['name'] == '蓄电池检修')
        data = deepcopy(self.data)
        data['trains'][0].update(source_id=loaded_a['source_id'], train_id='06',
                                selections=[{'process_id': proc['process_id'], 'cars': [2], 'start_hour': 1, 'end_hour': 2, 'delivery_name': ''}])
        data['trains'][1].update(source_id=loaded_b['source_id'], train_id='07', selections=[])
        res = daily.build(data)
        self.assertFalse(res['ready'])
        gaps = res['blocking_gaps']
        self.assertIn('daily_car_scope_mismatch', {g['code'] for g in gaps})
        self.assertNotIn('daily_process_unmapped', {g['code'] for g in gaps})
        self.assertIn('1/6厢', gaps[0]['message'])

    def test_save_draft_with_external_drafts_dir(self):
        with tempfile.TemporaryDirectory(prefix='外置草稿_') as ext_dir:
            owner = DeliveryWorkspace(Path(self.temp.name))
            owner.drafts_dir = Path(ext_dir)
            daily = DailyPlanningWorkspace(owner)
            a = daily.load({'slot': 'A', 'source_mode': 'builtin_demo', 'train_id': '06'})
            b = daily.load({'slot': 'B', 'source_mode': 'builtin_demo', 'train_id': '07'})
            data = deepcopy(self.data)
            data['trains'][0]['source_id'] = a['source_id']
            data['trains'][1]['source_id'] = b['source_id']
            res = daily.dispatch('save', {'draft_name': '外置目录草稿', 'state': data})
            self.assertIn(res['draft_name'],owner.local_store.document_keys('delivery_drafts'))

    def test_auto_zone_deliveries_resolves_multi_zone_destinations_on_map_binding(self):
        root = Path(__file__).resolve().parents[1]
        dual_xlsx = root / 'examples/dual_train_test_data/双列工况测试计划_01车与02车.xlsx'
        bom_xlsx = root / '系统输入/市域轨交架修项目一期Bom清单20261201.xlsx'
        map_json = root / 'projects/最终版/最终版（真的）/示范车间-通道带布局V3.json'
        if not (dual_xlsx.is_file() and bom_xlsx.is_file() and map_json.is_file()):
            self.skipTest('双列测试Excel或正式地图不存在')
        owner = DeliveryWorkspace(root)
        presets = owner.presets()
        daily = DailyPlanningWorkspace(owner)
        src_a = activated(daily, {'slot': 'A', 'train_id': '06', 'source_mode': 'custom',
                            'plan_path': str(dual_xlsx), 'bom_path': str(bom_xlsx), 'plan_sheet': '01车'})
        src_b = activated(daily, {'slot': 'B', 'train_id': '07', 'source_mode': 'custom',
                            'plan_path': str(dual_xlsx), 'bom_path': str(bom_xlsx), 'plan_sheet': '02车'})
        sel_a = [{'process_id': p['process_id'], 'cars': p['schedule'][0]['cars'],
                  'start_hour': p['schedule'][0]['start_hour'], 'end_hour': p['schedule'][0]['end_hour'], 'delivery_name': ''}
                 for p in src_a['catalog'] if p['source'] == 'plan' and any(sc['day_index'] == 2 for sc in p['schedule'])]
        sel_b = [{'process_id': p['process_id'], 'cars': next(sc for sc in p['schedule'] if sc['day_index'] == 2)['cars'],
                  'start_hour': next(sc for sc in p['schedule'] if sc['day_index'] == 2)['start_hour'],
                  'end_hour': next(sc for sc in p['schedule'] if sc['day_index'] == 2)['end_hour'], 'delivery_name': ''}
                 for p in src_b['catalog'] if p['source'] == 'plan' and any(sc['day_index'] == 2 for sc in p['schedule'])]
        params = dict(presets['defaults']['synthetic_overlay'])
        params.pop('vehicle', None)
        params.update({
            'pickup_id': 'STORE', 'delivery_id': 'STATION',
            'pickup_name': '物料库-发料接入点', 'delivery_name': '车体检修区-全列接驳点',
            'end_s': 37800, 'due_s': 34200, 'load_s': 180, 'unload_s': 180,
            'vehicles': [{'id': f"{v['spec_id']}_1", 'type_id': v['type_id'], 'capacity_kg': v['capacity_kg'],
                          'speed_mps': v['speed_mps'], 'depot_name': v['depot_name']}
                         for v in presets['defaults']['depot_field_preset']['fleet_specs'] if v.get('enabled')],
            'map_binding': {
                'map_path': str(map_json.relative_to(root)).replace('\\', '/'),
                'pickup_name': '物料库-发料接入点',
                'delivery_name': '车体检修区-全列接驳点',
                'routing_mode': 'strict_ground_aisle',
                'speed_mps': 1.5,
            },
        })
        data = {
            'plan_date': '2026-12-09',
            'trains': [
                {'slot': 'A', 'train_id': '06', 'source_id': src_a['source_id'], 'maintenance_day': 2, 'selections': sel_a},
                {'slot': 'B', 'train_id': '07', 'source_id': src_b['source_id'], 'maintenance_day': 2, 'selections': sel_b},
            ],
            'overlay_params': params,
        }
        built = daily.build(data)
        if not built['ready'] and any(g['code'] == 'material_quantity_unknown' for g in built.get('blocking_gaps', [])):
            # The actual BOM has a missing mechanical-coupling qty/unit. Verify that gate,
            # then supply explicitly synthetic numbers only for this routing fixture.
            self.assertTrue(built['blocked'])
            prepared = daily.prepare(data)
            for event in prepared['events']:
                for line in event.get('bom_lines', []):
                    if line.get('qty') is None or not line.get('unit'):
                        line.update(qty=1, unit='件')
            from unittest.mock import patch
            with patch.object(daily, 'prepare', return_value=prepared):
                built = daily.build(data)
        self.assertTrue(built['ready'], built)
        loc_names = {loc['id']: loc['name'] for loc in built['snapshot']['locations']}
        dests = {loc_names[t['dest_id']] for t in built['snapshot']['tasks']}
        self.assertEqual(len(dests), 5, dests)

    def test_inspect_bom_returns_sheets_and_l3_counts(self):
        demo = self.daily.dispatch('inspect-bom', {'source_mode': 'builtin_demo'})
        self.assertEqual(demo['source_mode'], 'builtin_demo')
        self.assertTrue(demo['sheets'])
        self.assertGreaterEqual(demo['sheets'][0]['l3_count'], 1)
        root = Path(__file__).resolve().parents[1]
        real_bom = root / '系统输入/市域轨交架修项目一期Bom清单20261201.xlsx'
        if real_bom.is_file():
            ws = DailyPlanningWorkspace(DeliveryWorkspace(root))
            res = ws.dispatch('inspect-bom', {'source_mode': 'custom', 'bom_path': str(real_bom)})
            names = {s['name']: s['l3_count'] for s in res['sheets']}
            self.assertIn('BOM清单 (A批次普通)', names)
            self.assertIn('BOM清单（A批次轮缘）', names)
            self.assertGreaterEqual(names['BOM清单 (A批次普通)'], 70)

    def test_inspect_bom_includes_train_index_and_remark_audit(self):
        root = Path(__file__).resolve().parents[1]
        real_bom = root / '系统输入/市域轨交架修项目一期Bom清单20261201.xlsx'
        if not real_bom.is_file():
            self.skipTest('正式 BOM 文件不存在')
        ws = DailyPlanningWorkspace(DeliveryWorkspace(root))
        res = ws.dispatch('inspect-bom', {'source_mode': 'custom', 'bom_path': str(real_bom)})
        idx = res.get('train_bom_index') or []
        self.assertEqual(len(idx), 50)
        self.assertEqual(idx[0]['train_label'], '01车')
        self.assertEqual(idx[-1]['train_label'], '50车')
        self.assertTrue(any(row.get('is_flange') for row in idx))
        self.assertTrue(any('A批次' in str(row.get('expected_profile', '')) for row in idx))
        self.assertTrue(any('B批次' in str(row.get('expected_profile', '')) for row in idx))
        audit = res.get('remark_audit') or {}
        by_sheet = audit.get('by_sheet') or {}
        self.assertTrue(by_sheet)
        first_sheet = next(iter(by_sheet.values()))
        self.assertTrue(first_sheet.get('rows'))

    def test_reconciliation_resolutions_apply_and_round_trip_in_draft(self):
        root = Path(__file__).resolve().parents[1]
        dual_xlsx = root / 'examples/dual_train_test_data/双列工况测试计划_01车与02车.xlsx'
        bom_xlsx = root / '系统输入/市域轨交架修项目一期Bom清单20261201.xlsx'
        if not (dual_xlsx.is_file() and bom_xlsx.is_file()):
            self.skipTest('双列测试Excel或正式BOM不存在')
        with tempfile.TemporaryDirectory() as draft_tmp:
            owner = DeliveryWorkspace(root)
            owner.drafts_dir = Path(draft_tmp)
            ws = DailyPlanningWorkspace(owner)
            base_a = activated(ws, {
                'slot': 'A', 'train_id': '06', 'source_mode': 'custom',
                'plan_path': str(dual_xlsx), 'bom_path': str(bom_xlsx), 'plan_sheet': '01车',
            })
            rec = base_a.get('reconciliation') or {}
            bom_groups = rec.get('bom_unscheduled_groups') or []
            plan_unmapped = rec.get('plan_unmapped_items') or []
            self.assertTrue(bom_groups or plan_unmapped)
            resolutions = {'bom_unscheduled': {}, 'plan_unmapped': {}}
            sched_names = [p['process_name'] for p in (rec.get('scheduled_processes') or [])]
            target_proc = '落车' if '落车' in sched_names else (sched_names[0] if sched_names else '')
            if bom_groups and target_proc:
                g0 = bom_groups[0]
                resolutions['bom_unscheduled'][g0['group_key']] = {
                    'action': 'merge_into_process',
                    'target_process_name': target_proc,
                }
            if plan_unmapped:
                u0 = plan_unmapped[0]
                resolutions['plan_unmapped'][f"{base_a['plan_sheet']}:{u0['row']}"] = {
                    'action': 'confirm_non_material',
                }
            resolved_a = activated(ws, {
                'slot': 'A', 'train_id': '06', 'source_mode': 'custom',
                'plan_path': str(dual_xlsx), 'bom_path': str(bom_xlsx), 'plan_sheet': '01车',
                'reconciliation_resolutions': resolutions,
            })
            resolved_b = activated(ws, {
                'slot': 'B', 'train_id': '07', 'source_mode': 'custom',
                'plan_path': str(dual_xlsx), 'bom_path': str(bom_xlsx), 'plan_sheet': '02车',
            })
            if bom_groups and target_proc:
                matched_proc = next((c for c in resolved_a['catalog'] if c['name'] == target_proc), None)
                self.assertIsNotNone(matched_proc)
                self.assertGreaterEqual(matched_proc.get('merged_bom_packages', 0), 1)
            self.assertEqual(resolved_a.get('reconciliation_resolutions'), resolutions)
            sel_a = next(c for c in resolved_a['catalog'] if c['source'] == 'plan' and c['schedule'])
            sel_b = next(c for c in resolved_b['catalog'] if c['source'] == 'plan' and c['schedule'])
            draft_state = {
                'plan_date': '2026-12-09',
                'trains': [
                    {
                        'slot': 'A', 'train_id': '06', 'source_id': resolved_a['source_id'],
                        'maintenance_day': sel_a['schedule'][0]['day_index'],
                        'selections': [{'process_id': sel_a['process_id'], 'cars': [1], 'start_hour': 1, 'end_hour': 2, 'delivery_name': ''}],
                        'reconciliation_resolutions': resolutions,
                        'source': {
                            'source_mode': 'custom', 'plan_path': str(dual_xlsx),
                            'bom_path': str(bom_xlsx), 'plan_sheet': '01车',
                            'bom_sheet': resolved_a['bom_sheet'],
                            'bom_confirmed': True,
                            'sources': resolved_a['sources'],
                        },
                    },
                    {
                        'slot': 'B', 'train_id': '07', 'source_id': resolved_b['source_id'],
                        'maintenance_day': sel_b['schedule'][0]['day_index'],
                        'selections': [{'process_id': sel_b['process_id'], 'cars': [1], 'start_hour': 1, 'end_hour': 2, 'delivery_name': ''}],
                        'reconciliation_resolutions': {'bom_unscheduled': {}, 'plan_unmapped': {}},
                        'source': {
                            'source_mode': 'custom', 'plan_path': str(dual_xlsx),
                            'bom_path': str(bom_xlsx), 'plan_sheet': '02车',
                            'bom_sheet': resolved_b['bom_sheet'],
                            'bom_confirmed': True,
                            'sources': resolved_b['sources'],
                        },
                    },
                ],
                'overlay_params': ws.owner.presets()['defaults']['synthetic_overlay'],
            }
            ws.dispatch('save', {'draft_name': '核对处置测试草稿', 'state': draft_state})
            restored = ws.dispatch('restore', {'draft_name': '核对处置测试草稿'})
            restored_a = next(s for s in restored['loaded'] if s['slot'] == 'A')
            self.assertEqual(restored_a.get('reconciliation_resolutions'), resolutions)

    def test_visual_transport_params_lunch_and_tier_overrides_reach_snapshot(self):
        root = Path(__file__).resolve().parents[1]
        dual_xlsx = root / 'examples/dual_train_test_data/双列工况测试计划_01车与02车.xlsx'
        bom_xlsx = root / '系统输入/市域轨交架修项目一期Bom清单20261201.xlsx'
        if not (dual_xlsx.is_file() and bom_xlsx.is_file()):
            self.skipTest('双列测试Excel或正式BOM不存在')
        owner = DeliveryWorkspace(root)
        presets = owner.presets()
        daily = DailyPlanningWorkspace(owner)
        src_a = activated(daily, {'slot': 'A', 'train_id': '06', 'source_mode': 'custom',
                            'plan_path': str(dual_xlsx), 'bom_path': str(bom_xlsx), 'plan_sheet': '01车'})
        src_b = activated(daily, {'slot': 'B', 'train_id': '07', 'source_mode': 'custom',
                            'plan_path': str(dual_xlsx), 'bom_path': str(bom_xlsx), 'plan_sheet': '02车'})
        proc_a = next(p for p in src_a['catalog'] if p.get('tier_key') == 'B_medium_component' and p.get('schedule'))
        proc_b = next(p for p in src_b['catalog'] if p.get('tier_key') == 'B_medium_component' and p.get('schedule'))
        params = dict(presets['defaults']['synthetic_overlay'])
        params.pop('vehicle', None)
        params.update({
            'pickup_id': 'STORE',
            'delivery_id': 'STATION',
            'end_s': 37800,
            'due_s': 34200,
            'lunch_break_forbidden': True,
            'vehicles': [
                {'id': 'flat_cart_1', 'type_id': 'flat_cart', 'capacity_kg': 450, 'speed_mps': 1.1},
                {'id': 'tractor_1', 'type_id': 'tractor', 'capacity_kg': 1600, 'speed_mps': 1.4},
            ],
            'tier_overrides': {
                'B_medium_component': {'cargo_mass_kg': 177.0, 'load_s': 245.0, 'unload_s': 195.0},
            },
        })
        built = daily.build({
            'plan_date': '2026-12-09',
            'trains': [
                {
                    'slot': 'A', 'train_id': '06', 'source_id': src_a['source_id'],
                    'maintenance_day': proc_a['schedule'][0]['day_index'],
                    'selections': [{'process_id': proc_a['process_id'], 'cars': proc_a['schedule'][0]['cars'],
                                    'start_hour': proc_a['schedule'][0]['start_hour'],
                                    'end_hour': proc_a['schedule'][0]['end_hour'], 'delivery_name': ''}],
                },
                {
                    'slot': 'B', 'train_id': '07', 'source_id': src_b['source_id'],
                    'maintenance_day': proc_b['schedule'][0]['day_index'],
                    'selections': [{'process_id': proc_b['process_id'], 'cars': proc_b['schedule'][0]['cars'],
                                    'start_hour': proc_b['schedule'][0]['start_hour'],
                                    'end_hour': proc_b['schedule'][0]['end_hour'], 'delivery_name': ''}],
                },
            ],
            'overlay_params': params,
        })
        snap = built['snapshot']
        self.assertEqual(len(snap['vehicles']), 2)
        for v in snap['vehicles']:
            self.assertEqual(len(v['shift_windows']), 2)
            self.assertEqual(v['shift_windows'][0], [0.0, 14400.0])
            self.assertEqual(v['shift_windows'][1][0], 19800.0)
        b_tasks = [t for t in snap['tasks'] if t.get('cargo_mass_kg') == 177.0]
        self.assertTrue(b_tasks, snap['tasks'])
        self.assertEqual(b_tasks[0]['load_s'], 245.0)
        self.assertEqual(b_tasks[0]['unload_s'], 195.0)

    def test_production_brief_persists_in_draft_and_build_provenance(self):
        a = self.daily.load({'slot': 'A', 'source_mode': 'builtin_demo', 'train_id': '06'})
        b = self.daily.load({'slot': 'B', 'source_mode': 'builtin_demo', 'train_id': '07'})
        data = deepcopy(self.data)
        data['trains'][0]['source_id'] = a['source_id']
        data['trains'][1]['source_id'] = b['source_id']
        data['production_brief'] = {
            'title': '01车与02车今日生产组织卡',
            'lead': '白班调度 · 张工',
            'note': '1. 车体区上午优先发料；\n2. 转向架区注意错峰接驳。',
            'theme': 'dark',
        }
        self.daily.dispatch('save', {'draft_name': '含卡片说明草稿', 'state': data})
        restored = self.daily.dispatch('restore', {'draft_name': '含卡片说明草稿'})
        self.assertEqual(restored['state']['production_brief'], data['production_brief'])

        presets = self.owner.presets()
        params = dict(presets['defaults']['synthetic_overlay'])
        params.update({'pickup_id': 'STORE', 'delivery_id': 'STATION'})
        data['trains'][0]['source_id'] = restored['loaded'][0]['source_id']
        data['trains'][1]['source_id'] = restored['loaded'][1]['source_id']
        data['overlay_params'] = params
        built = self.daily.build(data)
        self.assertTrue(built['ready'], built)
        self.assertEqual(built['provenance']['daily_plan']['production_brief'], data['production_brief'])

    def test_parse_owner_tech_and_catalog_extracts_owner_and_tech(self):
        self.assertEqual(parse_owner_tech('负责人：王昊龙\n技术：徐伟程'), {'owner': '王昊龙', 'tech': '徐伟程'})
        self.assertEqual(parse_owner_tech('负责人:罗润林\n技术：卫道明'), {'owner': '罗润林', 'tech': '卫道明'})
        self.assertEqual(parse_owner_tech('负责人：于雷\n制动厂家：陈泉'), {'owner': '于雷', 'tech': '陈泉（制动厂家）'})
        self.assertEqual(parse_owner_tech('负责人：罗润林\n时代厂家: 蒋宇'), {'owner': '罗润林', 'tech': '蒋宇（时代厂家）'})
        self.assertEqual(parse_owner_tech(''), {'owner': '', 'tech': ''})

        root = Path(__file__).resolve().parents[1]
        dual_xlsx = root / 'examples/dual_train_test_data/双列工况测试计划_01车与02车.xlsx'
        bom_xlsx = root / '系统输入/市域轨交架修项目一期Bom清单20261201.xlsx'
        if not (dual_xlsx.is_file() and bom_xlsx.is_file()):
            self.skipTest('双列测试Excel或正式BOM不存在')
        owner = DeliveryWorkspace(Path(self.temp.name))
        ws = DailyPlanningWorkspace(owner)
        src_a = activated(ws, {'slot': 'A', 'train_id': '06', 'source_mode': 'custom',
                         'plan_path': str(dual_xlsx), 'bom_path': str(bom_xlsx), 'plan_sheet': '01车'})
        src_b = activated(ws, {'slot': 'B', 'train_id': '07', 'source_mode': 'custom',
                         'plan_path': str(dual_xlsx), 'bom_path': str(bom_xlsx), 'plan_sheet': '02车'})
        owned_a = [p for p in src_a['catalog'] if p['source'] == 'plan' and p.get('owner') and p.get('tech')]
        self.assertTrue(owned_a, '01车应提取到工序负责人与负责技术')
        sample_a = owned_a[0]
        sample_b = next(p for p in src_b['catalog'] if p['source'] == 'plan' and p.get('owner') and p.get('tech'))
        prep = ws.prepare({
            'plan_date': '2026-12-09',
            'trains': [
                {'slot': 'A', 'train_id': '06', 'source_id': src_a['source_id'], 'maintenance_day': 1,
                 'selections': [{'process_id': sample_a['process_id'], 'cars': [1], 'start_hour': 1, 'end_hour': 2, 'delivery_name': ''}]},
                {'slot': 'B', 'train_id': '07', 'source_id': src_b['source_id'], 'maintenance_day': 1,
                 'selections': [{'process_id': sample_b['process_id'], 'cars': [1], 'start_hour': 1, 'end_hour': 2, 'delivery_name': ''}]},
            ],
        })
        op_a = prep['operations'][0]
        self.assertEqual(op_a['owner'], sample_a['owner'])
        self.assertEqual(op_a['tech'], sample_a['tech'])
        self.assertIn('workstation', op_a)

    def test_non_material_process_does_not_block_or_alter_solver_tasks(self):
        root = Path(__file__).resolve().parents[1]
        plan_06 = root / '系统输入/01车计划.xlsx'
        dual_xlsx = root / 'examples/dual_train_test_data/双列工况测试计划_01车与02车.xlsx'
        bom_xlsx = root / '系统输入/市域轨交架修项目一期Bom清单20261201.xlsx'
        if not (plan_06.is_file() and dual_xlsx.is_file() and bom_xlsx.is_file()):
            self.skipTest('正式计划或BOM文件不存在')
        owner = DeliveryWorkspace(Path(self.temp.name))
        ws = DailyPlanningWorkspace(owner)
        src_a = activated(ws, {'slot': 'A', 'train_id': '06', 'source_mode': 'custom',
                         'plan_path': str(plan_06), 'bom_path': str(bom_xlsx), 'plan_sheet': '01车'})
        src_b = activated(ws, {'slot': 'B', 'train_id': '07', 'source_mode': 'custom',
                         'plan_path': str(dual_xlsx), 'bom_path': str(bom_xlsx), 'plan_sheet': '02车'})
        non_mat = next((p for p in src_a['catalog']
                        if p['source'] == 'plan' and p.get('category') in ('disassembly', 'cleaning_inspection') and p.get('owner')), None)
        mat_b = next(p for p in src_b['catalog'] if p['source'] == 'plan' and p.get('name') == '蓄电池检修')
        self.assertIsNotNone(non_mat)
        presets = owner.presets()
        params = dict(presets['defaults']['synthetic_overlay'])
        params.update({'pickup_id': 'STORE', 'delivery_id': 'STATION'})
        built = ws.build({
            'plan_date': '2026-12-09',
            'trains': [
                {'slot': 'A', 'train_id': '06', 'source_id': src_a['source_id'], 'maintenance_day': 1,
                 'selections': [{'process_id': non_mat['process_id'], 'cars': [1, 2], 'start_hour': 1, 'end_hour': 3, 'delivery_name': ''}]},
                {'slot': 'B', 'train_id': '07', 'source_id': src_b['source_id'], 'maintenance_day': 1,
                 'selections': [{'process_id': mat_b['process_id'], 'cars': [1, 6], 'start_hour': 1, 'end_hour': 4, 'delivery_name': ''}]},
            ],
            'overlay_params': params,
        })
        self.assertTrue(built['ready'], built)
        self.assertEqual(len(built['snapshot']['tasks']), 1)
        self.assertEqual(len(built['provenance']['daily_plan']['operations']), 2)
        self.assertEqual(built['provenance']['daily_plan']['operations'][0]['owner'], non_mat['owner'])


if __name__ == '__main__':
    unittest.main()
