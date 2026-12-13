"""Tests for deterministic fixed-template preprocessing and workbench embedding."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from delivery_api import DeliveryApiError, DeliveryWorkspace
from delivery_input.bom_parser import parse_bom
from delivery_input.compiler import compile_inputs
from delivery_input.mapping import parse_mapping, validate_against_sources
from delivery_input.plan_parser import parse_plan, shift_slot_window_s
from delivery_input.preprocessor import (
    annotate_remark,
    build_train_bom_index,
    evaluate_remark_outbound,
    load_template_rules,
    main as preprocessor_main,
    preprocess_files,
    resolve_train_bom_profile,
)
from plant_api import PlantWorkspace
from plant_validation import audit

ROOT = Path(__file__).resolve().parent.parent
REAL_PLAN = Path(os.environ.get('LOGISTICS_REAL_PLAN_PATH') or (ROOT / '系统输入' / '01车计划.xlsx'))
_BOM_CANDIDATES = (
    ROOT / '系统输入' / '市域轨交架修项目一期Bom清单20261201.xlsx',
    ROOT / '系统输入' / '市域轨交架修项目一期Bom清单20261105(1).xlsx',
)
REAL_BOM = Path(
    os.environ.get('LOGISTICS_REAL_BOM_PATH')
    or next((p for p in _BOM_CANDIDATES if p.is_file()), _BOM_CANDIDATES[0])
)


class TestRemarkAnnotation(unittest.TestCase):
    def setUp(self):
        self.rules = load_template_rules()

    def test_remark_flags_preserve_all_rows_and_highlight_levels(self):
        del_row = annotate_remark('两侧裙板不拆卸删除', 24, self.rules)
        self.assertEqual(del_row['level'], 'none')
        self.assertIn('delete_marked', del_row['flags'])
        self.assertFalse(del_row['highlighted'])

        vendor_row = annotate_remark('厂家自带', 8, self.rules)
        self.assertEqual(vendor_row['level'], 'warn')
        self.assertIn('vendor_supplied', vendor_row['flags'])

        zero_row = annotate_remark('', 0, self.rules)
        self.assertEqual(zero_row['level'], 'warn')
        self.assertIn('qty_zero', zero_row['flags'])

        changed_row = annotate_remark('数量2改为4', 4, self.rules)
        self.assertEqual(changed_row['level'], 'info')
        self.assertIn('changed_or_added', changed_row['flags'])

        plain_row = annotate_remark('接线盒', 12, self.rules)
        self.assertEqual(plain_row['level'], 'note')
        self.assertIn('has_remark', plain_row['flags'])
        self.assertFalse(plain_row['highlighted'])

        empty_row = annotate_remark('', 4, self.rules)
        self.assertEqual(empty_row['level'], 'none')
        self.assertEqual(empty_row['flags'], [])


class TestShiftModelAndHourlyWindows(unittest.TestCase):
    def test_4_plus_4_with_lunch_break_math(self):
        am = shift_slot_window_s(1, 4)
        self.assertEqual(am['work_start_s'], 0)
        self.assertEqual(am['work_end_s'], 14400)
        self.assertEqual(am['delivery_release_s'], 0)
        self.assertEqual(am['delivery_due_s'], 14400)
        self.assertFalse(am['crosses_lunch'])

        pm = shift_slot_window_s(5, 8)
        self.assertEqual(pm['work_start_s'], 19800)
        self.assertEqual(pm['work_end_s'], 34200)
        self.assertEqual(pm['delivery_release_s'], 18900)
        self.assertEqual(pm['delivery_due_s'], 34200)
        self.assertFalse(pm['crosses_lunch'])

        full = shift_slot_window_s(1, 8)
        self.assertEqual(full['work_start_s'], 0)
        self.assertEqual(full['work_end_s'], 34200)
        self.assertTrue(full['crosses_lunch'])


class TestEmbeddedDeliveryPreprocess(unittest.TestCase):
    def test_workspace_preprocess_requires_load_then_applies_and_exposes_day_preprocess(self):
        ws = DeliveryWorkspace(ROOT)
        with self.assertRaises(DeliveryApiError) as ctx:
            ws.dispatch('preprocess', {})
        self.assertEqual(ctx.exception.code, 'NOT_LOADED')

        loaded = ws.dispatch('load', {'source_mode': 'builtin_demo'})
        case_id = loaded['cases'][0]['case_id']
        res = ws.dispatch('preprocess', {'apply_mapping': True})
        self.assertTrue(res['applied'])
        pre = res['preprocess']
        self.assertEqual(pre['summary']['validation_problem_count'], 0)
        self.assertGreaterEqual(pre['summary']['material_delivery_mapped'], 2)

        day_idx = loaded['recommended_days'][0]['day_index']
        filtered = ws.dispatch('filter-day', {'case_id': case_id, 'days': [day_idx]})
        dp = filtered['day_preprocess']
        self.assertIsNotNone(dp)
        self.assertIn('processes_by_row', dp)
        self.assertIn('day_remarks', dp)
        self.assertIn('calendar_days', dp)
        self.assertIn('hourly_material_events', dp)
        self.assertIn('reconciliation_summary', dp)
        self.assertGreaterEqual(len(dp['hourly_material_events']), 1)
        self.assertIsNotNone(dp['recommended_tier_template'])
        self.assertEqual(dp['recommended_tier_template']['source'], 'template_tier_rule')

        snap_res = ws._compile_snapshot({
            'case_id': case_id,
            'days': [day_idx],
            'overlay_params': {
                'scenario_kind': 'synthetic',
                'pickup_id': 'STORE',
                'pickup_name': '物料库',
                'delivery_id': 'STATION',
                'delivery_name': '工位',
                'cargo_mass_kg': 120.0,
                'load_s': 60,
                'unload_s': 60,
                'release_s': 0,
                'due_s': 34200,
                'distance_m': 30.0,
                'travel_s': 20.0,
                'vehicle': {'id': 'V1', 'type_id': 'FORK_2T', 'capacity_kg': 2000.0},
                'use_hourly_windows': True,
            },
        })
        self.assertTrue(snap_res['ready'])
        snapshot = ws.get_snapshot(snap_res['snapshot_id'])['snapshot']
        self.assertTrue(all(t['due_s'] <= 34200 for t in snapshot['tasks']))
        self.assertIsNotNone(snapshot)
        audit_ok = audit(snapshot, {'routes': [], 'objective': {}, 'status': 'IDLE'})
        self.assertIsNotNone(audit_ok)

    def test_step1_auto_preprocess_and_preprocessed_json_load_modes(self):
        ws = DeliveryWorkspace(ROOT)
        # Default load without auto_preprocess remains unchanged
        legacy = ws.dispatch('load', {'source_mode': 'builtin_demo'})
        self.assertIsNone(legacy.get('preprocess'))

        # Step 1 auto_preprocess=True runs preprocessing directly on load
        auto_res = ws.dispatch('load', {'source_mode': 'builtin_demo', 'auto_preprocess': True})
        self.assertIn('preprocess', auto_res)
        pre = auto_res['preprocess']
        self.assertEqual(pre['summary']['validation_problem_count'], 0)
        self.assertGreaterEqual(pre['summary']['material_delivery_mapped'], 2)

        # Reload via preprocessed_json payload (without touching external files)
        json_res = ws.dispatch('load', {
            'source_mode': 'preprocessed_json',
            'preprocessed_payload': pre,
            'plan_path': auto_res['sources']['plan']['path'],
            'bom_path': auto_res['sources']['bom']['path'],
        })
        self.assertEqual(json_res['source_mode'], 'preprocessed_json')
        self.assertIn('preprocess', json_res)
        self.assertEqual(json_res['preprocess']['bom_sheet'], pre['bom_sheet'])


@unittest.skipUnless(REAL_PLAN.is_file() and REAL_BOM.is_file(), 'Real 01车 workbooks not present')
class TestReal06CarPreprocess(unittest.TestCase):
    def test_real_06car_full_rule_coverage_and_compiler_compatibility(self):
        result = preprocess_files(REAL_PLAN, REAL_BOM)
        self.assertEqual(result['summary']['validation_problem_count'], 0)
        self.assertEqual(result['car_formation'], {'1': 'TC', '2': 'M1', '3': 'M2', '4': 'M3', '5': 'M1', '6': 'TC'})

        s2 = result['classified_by_sheet']['01车 (2)']
        mapped_s2 = [r for r in s2 if r['category'] == 'material_delivery']
        self.assertGreaterEqual(len(mapped_s2), 30)
        self.assertGreater(result['summary']['bom_remark_total'], 0)

        # Verify generated_mapping compiles cleanly with zero validation problems.
        plan = parse_plan(str(REAL_PLAN))
        bom = parse_bom(str(REAL_BOM))
        mapping = parse_mapping(result['generated_mapping'])
        self.assertEqual(validate_against_sources(mapping, plan, bom), [])
        compiled = compile_inputs(plan, bom, mapping)
        case2 = next(c for c in compiled['cases'] if c['case_id'] == '06car-2')
        self.assertGreaterEqual(len(case2['delivery_candidates']), 30)
        self.assertTrue(any(c.get('hour_windows') for c in case2['delivery_candidates']))

        # 1) Plan hourly breakdown check (53 day blocks, exact start/end hour spans)
        sheet2 = next(s for s in plan['sheets'] if s.name == '01车 (2)')
        self.assertEqual(len(sheet2.day_blocks), 53)
        r6 = next(p for p in sheet2.processes if p.row == 6)
        self.assertEqual(r6.scopes[0].start_hour, 5)
        self.assertEqual(r6.scopes[0].end_hour, 8)
        self.assertEqual(r6.scopes[0].duration_hours, 4)
        r11 = next(p for p in sheet2.processes if p.row == 11)
        self.assertEqual(r11.scopes[0].start_hour, 1)
        self.assertEqual(r11.scopes[0].end_hour, 4)
        self.assertEqual(r11.scopes[0].duration_hours, 4)

        # 2) Bi-directional reconciliation check
        rec2 = result['reconciliation_by_sheet']['01车 (2)']
        self.assertEqual(rec2['counts']['exact_match'], 9)
        self.assertEqual(rec2['counts']['rule_aligned'], 25)
        bom_gaps = rec2['bom_only_or_unscheduled']
        self.assertEqual(len(bom_gaps), 7)
        gap_names = {g['name']: g['reason_code'] for g in bom_gaps}
        self.assertEqual(gap_names.get('司控器安装'), 'plan_row_unscheduled')
        self.assertEqual(gap_names.get('TC车客室空调机组安装'), 'plan_row_unscheduled')
        self.assertEqual(gap_names.get('闸片'), 'missing_in_plan')

        # 3) Hourly material binding routes strictly by slice cars (TC-only vs M1-only)
        hm2 = result['hourly_material_by_sheet']['01车 (2)']
        self.assertEqual(len(hm2['calendar_days']), 53)
        r39_d7 = next(e for e in hm2['events'] if e['process_row'] == 39 and e['day_index'] == 7)
        self.assertEqual(r39_d7['cars'], [6])
        self.assertEqual(r39_d7['routed_car_types'], ['TC'])
        self.assertEqual(r39_d7['bom_line_count'], 7)
        r39_d9 = next(e for e in hm2['events'] if e['process_row'] == 39 and e['day_index'] == 9)
        self.assertEqual(r39_d9['cars'], [2])
        self.assertEqual(r39_d9['routed_car_types'], ['M1'])
        self.assertEqual(r39_d9['bom_line_count'], 7)

        # 4) Verify real 01车 Day-11 build-snapshot succeeds without Duplicate task id
        ws = DeliveryWorkspace(ROOT)
        ws.dispatch('load', {
            'source_mode': 'real',
            'plan_path': str(REAL_PLAN),
            'bom_path': str(REAL_BOM),
        })
        ws.dispatch('preprocess', {'apply_mapping': True})
        snap_res = ws._compile_snapshot({
            'case_id': '06car',
            'days': [11],
            'overlay_params': {
                'scenario_kind': 'synthetic',
                'pickup_id': 'STORE',
                'pickup_name': '物料库',
                'delivery_id': 'STATION',
                'delivery_name': '工位',
                'cargo_mass_kg': 350.0,
                'load_s': 300,
                'unload_s': 300,
                'release_s': 0,
                'due_s': 34200,
                'distance_m': 40.0,
                'travel_s': 60.0,
                'vehicle': {'id': 'V1', 'type_id': 'FORK_2T', 'capacity_kg': 2000.0},
                'use_hourly_windows': True,
            },
        })
        self.assertTrue(snap_res['ready'])

    def test_cli_outputs_intermediate_and_expanded_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc = preprocessor_main([
                '--plan', str(REAL_PLAN),
                '--bom', str(REAL_BOM),
                '--out-dir', tmp,
            ])
            self.assertEqual(rc, 0)
            inter = json.loads((Path(tmp) / 'preprocessed_intermediate.json').read_text(encoding='utf-8'))
            mp = json.loads((Path(tmp) / 'expanded_mapping.json').read_text(encoding='utf-8'))
            s1 = json.loads((Path(tmp) / '01_plan_hourly_breakdown.json').read_text(encoding='utf-8'))
            s2 = json.loads((Path(tmp) / '02_plan_bom_reconciliation.json').read_text(encoding='utf-8'))
            s3 = json.loads((Path(tmp) / '03_hourly_material_schedule.json').read_text(encoding='utf-8'))
            self.assertEqual(inter['summary']['validation_problem_count'], 0)
            self.assertGreaterEqual(len(mp['instances']), 60)
            self.assertEqual(s1['daily_shift_model']['lunch_break_s'], 5400)
            self.assertIn('01车 (2)', s2['reconciliation_by_sheet'])
            self.assertGreater(s3['hourly_material_by_sheet']['01车 (2)']['summary']['total_bom_lines_bound'], 1000)

    def test_step1_custom_excel_without_mapping_and_wheel_flange_bom_sheet(self):
        ws = DeliveryWorkspace(ROOT)
        res = ws.dispatch('load', {
            'source_mode': 'custom',
            'plan_path': str(REAL_PLAN),
            'bom_path': str(REAL_BOM),
            'auto_preprocess': True,
            'bom_sheet': 'BOM清单（A批次轮缘）',
        })
        pre = res['preprocess']
        self.assertEqual(pre['bom_sheet'], 'BOM清单（A批次轮缘）')
        self.assertIn('BOM清单 (A批次普通)', pre['available_bom_sheets'])
        self.assertIn('BOM清单（A批次轮缘）', pre['available_bom_sheets'])
        self.assertEqual(pre['summary']['validation_problem_count'], 0)
        self.assertGreaterEqual(pre['summary']['material_delivery_mapped'], 60)

        with tempfile.TemporaryDirectory() as tmp:
            jpath = Path(tmp) / 'inter.json'
            jpath.write_text(json.dumps(pre, ensure_ascii=False), encoding='utf-8')
            loaded_json = ws.dispatch('load', {
                'source_mode': 'preprocessed_json',
                'preprocessed_path': str(jpath),
                'plan_path': str(REAL_PLAN),
                'bom_path': str(REAL_BOM),
            })
            self.assertEqual(loaded_json['preprocess']['bom_sheet'], 'BOM清单（A批次轮缘）')

    def test_train_bom_index_and_remark_outbound_policy(self):
        rules = load_template_rules()
        index = build_train_bom_index(rules)
        self.assertEqual(len(index), 50)
        by_num = {row['train_no']: row for row in index}
        self.assertEqual(by_num[1]['expected_profile'], 'A批次轮缘')
        self.assertEqual(by_num[6]['expected_profile'], 'A批次普通')
        self.assertEqual(by_num[28]['expected_profile'], 'B批次轮缘')
        self.assertEqual(by_num[30]['expected_profile'], 'B批次普通')

        plan = parse_plan(str(REAL_PLAN))
        bom = parse_bom(str(REAL_BOM))
        selected, profile = resolve_train_bom_profile(plan, bom, rules=rules)
        self.assertEqual(profile['train_no'], 6)
        self.assertEqual(selected['name'], 'BOM清单 (A批次普通)')
        self.assertEqual(profile['selected_bom_sheet'], 'BOM清单 (A批次普通)')

        del_pol = evaluate_remark_outbound('两侧裙板不拆卸删除', 24, rules)
        self.assertTrue(del_pol['outbound_included'])
        self.assertEqual(del_pol['policy_key'], 'delete_marked')

        vendor_pol = evaluate_remark_outbound('厂家自带', 8, rules)
        self.assertFalse(vendor_pol['outbound_included'])
        self.assertEqual(vendor_pol['policy_key'], 'vendor_supplied')

    def test_reconciliation_resolutions_and_depot_strict_hourly_solve(self):
        pre0 = preprocess_files(plan_path=REAL_PLAN, bom_path=REAL_BOM)
        ag = pre0['reconciliation_by_sheet']['01车 (2)']['alert_groups']
        bom_groups = {g['group_key']: g for g in ag['bom_unscheduled_groups']}
        self.assertIn('制动闸片安装', bom_groups)
        ac_key = next((k for k in bom_groups if '空调' in k), None)
        self.assertIsNotNone(ac_key)
        unmapped_item = ag['plan_unmapped_items'][0]
        bom_l3_target = ag['available_bom_l3_targets'][0]

        resolutions = {
            'bom_unscheduled': {
                '制动闸片安装': {
                    'action': 'merge_into_process',
                    'target_process_name': '落车',
                },
                ac_key: {
                    'action': 'schedule_on_day',
                    'day_index': 28,
                    'start_hour': 1,
                    'end_hour': 2,
                    'cars': [1, 6],
                },
            },
            'plan_unmapped': {
                f"01车 (2):{unmapped_item['row']}": {
                    'action': 'bind_bom_node',
                    'l2_code': bom_l3_target['l2_code'],
                    'target_code': bom_l3_target['code'],
                    'tier_key': 'B_medium_component',
                },
            },
        }
        pre = preprocess_files(
            plan_path=REAL_PLAN,
            bom_path=REAL_BOM,
            reconciliation_resolutions=resolutions,
        )
        hm2 = pre['hourly_material_by_sheet']['01车 (2)']
        d28_events = [e for e in hm2['events'] if e['day_index'] == 28]
        d28_names = {e['process_name'] for e in d28_events}
        self.assertIn(ac_key, d28_names)
        drop_evt = next(e for e in d28_events if e['process_name'] == '落车')
        self.assertIn('制动闸片安装', drop_evt.get('merged_bom_packages') or [])
        collector_evt = next(e for e in d28_events if e['process_name'] == '受流器安装')
        self.assertGreater(collector_evt['outbound_bom_line_count'], 0)
        self.assertGreater(collector_evt['vendor_excluded_count'], 0)

        ws = DeliveryWorkspace(ROOT)
        defaults = ws.presets()['defaults']
        self.assertEqual(defaults['default_routing_mode'], 'planned_roads')
        from map_library import save_map
        project=json.loads(next((ROOT/'projects/最终版').rglob('*补墙.json')).read_bytes())
        map_path=save_map(ws.local_store,project)['path']
        self.assertIn(map_path,[m['path'] for m in ws._scan_map_projects()])

        preset = defaults['depot_field_preset']
        zone_cfg = defaults['zone_dropoff_rules']
        pickup_name = zone_cfg['pickup']['preferred_names'][0]
        zone_rules = zone_cfg['zones']
        extra_destinations = [z['preferred_names'][0] for z in zone_rules]
        vehicles = []
        v_seq = 1
        for spec in preset['fleet_specs']:
            for _ in range(int(spec['count'])):
                vehicles.append({
                    'id': f'V{v_seq}',
                    'type_id': spec['type_id'],
                    'capacity_kg': spec['capacity_kg'],
                    'speed_mps': spec['speed_mps'],
                    'depot_id': spec['depot_id'],
                    'depot_name': spec['depot_name'],
                })
                v_seq += 1
        extra_depots = sorted({v['depot_name'] for v in vehicles if v.get('depot_name')})
        route_res = ws.map_route({
            'map_path': map_path,
            'routing_mode': defaults['default_routing_mode'],
            'pickup_name': pickup_name,
            'delivery_name': zone_rules[0]['preferred_names'][0],
            'depot_name': vehicles[0]['depot_name'],
            'extra_destinations': extra_destinations,
            'extra_depots': extra_depots,
        })
        self.assertEqual(route_res['routing_mode'], 'planned_roads')
        self.assertTrue(route_res['connected'])

        ws.dispatch('load', {
            'source_mode': 'real',
            'plan_path': str(REAL_PLAN),
            'bom_path': str(REAL_BOM),
            'auto_preprocess': True,
            'reconciliation_resolutions': resolutions,
        })
        zone_deliveries = {
            z['zone_key']: {
                'location_id': z['loc_id'],
                'location_name': z['preferred_names'][0],
            }
            for z in zone_rules
        }
        snap_res = ws._compile_snapshot({
            'case_id': '06car-2',
            'days': [28],
            'overlay_params': {
                'scenario_kind': 'synthetic',
                'use_hourly_events': True,
                'use_hourly_windows': True,
                'lunch_break_forbidden': False,
                'pickup_id': zone_cfg['pickup']['loc_id'],
                'pickup_name': pickup_name,
                'delivery_id': zone_rules[0]['loc_id'],
                'delivery_name': zone_rules[0]['preferred_names'][0],
                'depot_name': vehicles[0]['depot_name'],
                'vehicles': vehicles,
                'zone_deliveries': zone_deliveries,
                'map_binding': {
                    'map_path': map_path,
                    'routing_mode': defaults['default_routing_mode'],
                    'pickup_name': pickup_name,
                    'delivery_name': zone_rules[0]['preferred_names'][0],
                    'depot_name': vehicles[0]['depot_name'],
                },
            },
        })
        self.assertTrue(snap_res['ready'])
        snap_id = snap_res['snapshot_id']
        try:
            pws = PlantWorkspace(ROOT, delivery_workspace=ws)
            loaded = pws.load_case({'case_id': f'delivery:{snap_id}'})
            # Direct BOM snapshots are no longer accepted by the production endpoint.
            from plant_problem import PlantProblemError
            with self.assertRaises(PlantProblemError):
                pws.dispatch('solve',dict(problem_id=loaded['problem_id'],input_hash=loaded['input_hash']))
            import solvers
            solved=solvers.solve(loaded['snapshot'],dict(engine='ortools_cpsat',time_limit_s=6,use_greedy_hint=True))
            self.assertEqual(solved['status'], 'FEASIBLE')
            self.assertTrue(solved['independent_validation']['valid'])
        finally:
            draft_file = ws.drafts_dir / f'{snap_id}.json'
            if draft_file.exists():
                draft_file.unlink()

    def test_flange_lubrication_auto_maps_for_07_train(self):
        rules = load_template_rules()
        rule = next((r for r in rules['process_mapping_rules'] if r['rule_id'] == 'R37_FLANGE_LUBRICATION'), None)
        self.assertIsNotNone(rule)
        self.assertEqual(rule['category'], 'material_delivery')
        bom_path = ROOT / '系统输入/市域轨交架修项目一期Bom清单20261201.xlsx'
        plan_07 = ROOT / 'examples/dual_train_test_data/02车计划（双列测试）.xlsx'
        if bom_path.is_file() and plan_07.is_file():
            pre = preprocess_files(plan_path=plan_07, bom_path=bom_path)
            self.assertEqual(pre['bom_sheet'], 'BOM清单（A批次轮缘）')
            rec = next((r for r in pre['classified_by_sheet']['02车'] if r['process_name'] == '轮缘润滑装置系统检修'), None)
            self.assertIsNotNone(rec)
            self.assertEqual(rec['category'], 'material_delivery')
            self.assertEqual(rec['rule_id'], 'R37_FLANGE_LUBRICATION')

    def test_phase2_cloned_bom_and_confirmed_agv_tier_rules(self):
        from types import SimpleNamespace
        from tools.build_phase2_test_bom import build_phase2_test_bom

        rules = load_template_rules()
        self.assertEqual(rules['daily_shift_model']['lead_time_s'], 900)
        tiers = rules['material_tiers']
        self.assertEqual((tiers['A_heavy_major']['load_s'], tiers['A_heavy_major']['unload_s']), (180, 180))
        self.assertEqual((tiers['B_medium_component']['load_s'], tiers['B_medium_component']['unload_s']), (120, 120))
        self.assertEqual((tiers['C_light_consumable']['load_s'], tiers['C_light_consumable']['unload_s']), (120, 120))

        fleet = rules['depot_field_preset']['fleet_specs']
        self.assertEqual(sum(int(v['count']) for v in fleet if v.get('enabled', True)), 10)
        by_type = {v['type_id']: v for v in fleet}
        self.assertEqual(by_type['FORK_2T']['speed_mps'], 3.0)
        self.assertEqual(by_type['FORK_5T']['speed_mps'], 3.0)
        self.assertEqual(by_type['PALLET_MANUAL_2T']['speed_mps'], 1.0)
        self.assertIn('AGV_1T', by_type)
        self.assertEqual(by_type['AGV_1T']['capacity_kg'], 1000.0)
        self.assertEqual(by_type['AGV_1T']['speed_mps'], 1.5)
        self.assertEqual(by_type['AGV_1T']['depot_name'], '运输车辆待命点-AGV')

        bom_src = ROOT / '系统输入/市域轨交架修项目一期Bom清单20261201.xlsx'
        if bom_src.is_file():
            with tempfile.TemporaryDirectory() as td:
                out_bom = Path(td) / 'phase12_test_bom.xlsx'
                res = build_phase2_test_bom(bom_src, out_bom)
                self.assertEqual(len(res['sheets']), 4)
                parsed = parse_bom(out_bom)
                for sheet_title, expected_sheet in (
                    ('01车', 'BOM清单 (A批次普通)'),
                    ('02车', 'BOM清单（A批次轮缘）'),
                    ('28车', 'BOM清单（B批次轮缘）'),
                    ('30车', 'BOM清单 (B批次普通)'),
                ):
                    fake_plan = {'sheets': [SimpleNamespace(name=sheet_title)], 'path': f'{sheet_title}计划.xlsx'}
                    selected, profile = resolve_train_bom_profile(fake_plan, parsed, rules=rules)
                    self.assertEqual(selected['name'], expected_sheet)
                    self.assertIsNone(profile['warning'])


if __name__ == '__main__':
    unittest.main()
