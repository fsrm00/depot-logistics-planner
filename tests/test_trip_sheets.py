"""Trip projection invariants using in-memory fixtures only."""
from copy import deepcopy
import csv
import io
import unittest

from plant_problem import compile_plant_problem
from solvers import cpsat_adapter
from tests.test_plant_solver import _base_t01_raw
from trip_sheets import (ACTION_LABELS_ZH, build_trip_sheets, export_trip_sheets_csv,
                         format_shift_clock, verify_material_conservation)


def fixture(consolidated=True):
    snapshot = dict(scenario_kind='field_verified', vehicles=[dict(id='V1', name='运输一号')],
                    locations=[dict(id=x, name=n) for x, n in [('A', '中文库房'), ('B', '一站'), ('C', '二站')]],
                    tasks=[dict(id=f'J{i}', mandatory=True, orig_id='A', dest_id=d, cargo_mass_kg=100)
                           for i, d in [(1, 'B'), (2, 'C')]])
    sidecar = dict(plan_id='计划一', plan_revision=2, plan_date='2026-12-13', trains=['06', '07'],
                   sidecar=dict(tasks=[]))
    for i in (1, 2):
        materials = [dict(requirement_id=f'R{i}-{n}', code='相同编码', name='螺栓', qty=q, unit=u)
                     for n, (q, u) in enumerate([('0.1', '个'), ('0.20', '套'), ('1.230', 'kg'), ('2', None), ('3', '')])]
        sidecar['sidecar']['tasks'].append(dict(task_id=f'J{i}', train_id=f'0{i+5}', car_label=f'0{i+5}车',
            process_name='组装工序', delivery_name='工位', outbound_bom_preview=materials))
    order = [('load', 'J1', 'A'), ('load', 'J2', 'A'), ('unload', 'J1', 'B'), ('unload', 'J2', 'C')]
    if not consolidated:
        order = [order[0], order[2], order[1], order[3]]
    actions = [dict(kind=k, task_id=j, vehicle_id='V1', to_loc_id=loc, from_loc_id=loc,
                    t_start=n*100, t_end=n*100+10, seq=n) for n, (k, j, loc) in enumerate(order)]
    actions.append(dict(kind='return_depot', vehicle_id='V1', task_id=None, to_loc_id='A', from_loc_id='C', t_start=400, t_end=450, distance_m=50))
    result = dict(status='FEASIBLE', independent_validation=dict(valid=True), actions=actions)
    return snapshot, result, sidecar


class TripSheetsTests(unittest.TestCase):
    def test_single_and_consolidated_conservation_and_no_mutation(self):
        for consolidated in (False, True):
            with self.subTest(consolidated=consolidated):
                args = fixture(consolidated)
                before = deepcopy(args)
                bundle = build_trip_sheets(*args, env_mode='production')
                self.assertEqual(args, before)
                self.assertTrue(bundle['eligible'], bundle['block_reason'])
                self.assertTrue(bundle['conservation']['valid'])
                self.assertEqual(bundle['summary']['trip_count'], 1 if consolidated else 2)
                stops = [s for t in bundle['vehicle_sheets'][0]['trips'] for s in t['stops'] if s['kind'] == 'unload']
                self.assertEqual([(s['loc_id'], s['tasks'][0]['task_id']) for s in stops], [('B', 'J1'), ('C', 'J2')])
                self.assertTrue(all(m['requirement_id'].startswith('R1-') for m in stops[0]['tasks'][0]['materials']))
                lines = bundle['picking_sheets'][0]['materials']
                self.assertEqual(len(lines), 7)
                self.assertEqual({m['unit']: m['qty'] for m in lines if not m['unit_missing']}, {'个': '0.2', '套': '0.4', 'kg': '2.46'})
                self.assertEqual(sum(m['unit_missing'] for m in lines), 4)
                self.assertEqual(bundle['vehicle_sheets'][0]['trips'][-1]['timeline'][-1]['kind'], 'return_depot')

    def test_tampering_and_admission(self):
        args = fixture()
        bundle = build_trip_sheets(*args)
        bundle['vehicle_sheets'][0]['trips'][0]['stops'][2]['tasks'][0]['materials'][0]['qty'] = '99'
        report = verify_material_conservation(*args, bundle['vehicle_sheets'], bundle['picking_sheets'])
        self.assertFalse(report['valid'])
        self.assertIn('不守恒', '；'.join(report['violations']))
        # Tamper with source action destination: independent validation's flag
        # alone cannot admit an inconsistent sheet.
        args[1]['actions'][2]['to_loc_id'] = 'C'
        invalid = build_trip_sheets(*args)
        self.assertFalse(invalid['eligible'])
        self.assertIn('站点错误', invalid['block_reason'])
        args = fixture()
        args[1]['independent_validation']['valid'] = False
        self.assertIn('独立校验未通过', build_trip_sheets(*args)['block_reason'])
        blocked = build_trip_sheets(*fixture(), preflight_status=dict(checks=[dict(status='blocked', code='PLAN_SUPERSEDED')]))
        self.assertFalse(blocked['eligible'])
        self.assertTrue(blocked['superseded'])
        self.assertEqual(blocked['watermark'], '[计划已改排失效·禁止派车]')

    def test_csv_clocks_and_watermarks(self):
        bundle = build_trip_sheets(*fixture())
        for kind, count, width in [('dispatch', 21, 15), ('picking', 8, 8)]:
            text = export_trip_sheets_csv(bundle, kind)
            self.assertTrue(text.startswith('\ufeff'))
            rows = list(csv.reader(io.StringIO(text.lstrip('\ufeff'))))
            self.assertEqual(len(rows), count)
            self.assertTrue(all(len(r) == width for r in rows))
            self.assertIn('螺栓', text)
            self.assertNotIn('[object Object]', text)
        self.assertEqual(format_shift_clock(60), '08:01')
        self.assertEqual(format_shift_clock(-1), '07:59')
        self.assertEqual(format_shift_clock(16*3600), '00:00(+1d)')
        self.assertEqual(len(ACTION_LABELS_ZH), 9)
        args = fixture()
        args[2]['overlay_params'] = dict(scenario_kind='field_trial')
        self.assertEqual(build_trip_sheets(*args, env_mode='trial')['watermark'], '[含估算项·仅供试运行核对]')

    def test_missing_mandatory_duplicate_and_bad_decimal(self):
        for change in ('missing', 'duplicate', 'decimal'):
            args = fixture()
            if change == 'missing':
                args[1]['actions'] = args[1]['actions'][:1]
            elif change == 'duplicate':
                args[1]['actions'].insert(1, deepcopy(args[1]['actions'][0]))
            else:
                args[2]['sidecar']['tasks'][0]['outbound_bom_preview'][0]['qty'] = 'NaN'
            self.assertFalse(build_trip_sheets(*args)['eligible'])

    def test_decimal_precision_and_plain_snapshot(self):
        args = fixture()
        for task in args[2]['sidecar']['tasks']:
            task['outbound_bom_preview'][0]['qty'] = '123456789012345678901234567890.123456789'
        bundle = build_trip_sheets(*args)
        self.assertTrue(bundle['eligible'], bundle['block_reason'])
        self.assertEqual(bundle['picking_sheets'][0]['materials'][0]['qty'], '246913578024691357802469135780.246913578')
        bare = build_trip_sheets(args[0], args[1])
        self.assertTrue(bare['eligible'], bare['block_reason'])
        self.assertEqual(bare['summary']['material_line_count'], 0)


class DiagnosisTests(unittest.TestCase):
    def test_real_infeasible_status_and_diagnosis(self):
        for code in ('CAPACITY_OVERLOAD', 'TOOL_INCOMPATIBLE', 'ROUTING_DISCONNECTED', 'TIME_WINDOW_IMPOSSIBLE'):
            with self.subTest(code=code):
                raw = _base_t01_raw()
                if code == 'CAPACITY_OVERLOAD':
                    raw['tasks'][0]['cargo_mass_kg'] = 2000
                elif code == 'TOOL_INCOMPATIBLE':
                    raw['tasks'][0]['required_tool_type'] = '不存在的工装'
                elif code == 'ROUTING_DISCONNECTED':
                    raw['routing'] = [p for p in raw['routing'] if p['load_state'] != 'loaded']
                else:
                    raw['tasks'][0]['due_s'] = 10
                result = cpsat_adapter.solve(compile_plant_problem(raw), dict(num_workers=4, time_limit_s=3, use_greedy_hint=False))
                self.assertIn(result['status'], ('GLOBAL_MODEL_INFEASIBLE', 'SUBSPACE_INFEASIBLE'), result)
                self.assertTrue(result['engine']['options']['interleave_search'])
                self.assertIn(code, [d['code'] for d in result['diagnostics']['infeasibility_diagnosis']])
                self.assertTrue(result['diagnostics']['summary_zh'])

    def test_interleave_opt_out_and_no_false_due_event(self):
        raw = _base_t01_raw()
        raw['tasks'][0].update(due_event='load_start', due_s=1)
        snapshot = compile_plant_problem(raw)
        self.assertNotIn('TIME_WINDOW_IMPOSSIBLE', [d['code'] for d in cpsat_adapter.diagnose_infeasibility(snapshot)])
        result = cpsat_adapter.solve(snapshot, dict(num_workers=4, interleave_search=False, time_limit_s=3))
        self.assertFalse(result['engine']['options']['interleave_search'])
        self.assertEqual(result['status'], 'FEASIBLE')

    def test_tare_net_capacity_location_and_fleet(self):
        for change, code in [('tare', 'CAPACITY_OVERLOAD'), ('net', 'CAPACITY_OVERLOAD'),
                             ('location', 'TOOL_INCOMPATIBLE'), ('shift', 'TIME_WINDOW_IMPOSSIBLE'),
                             ('fleet', 'FLEET_TIME_BUDGET_EXCEEDED')]:
            raw = _base_t01_raw()
            if change == 'tare':
                raw['vehicles'][0]['includes_tool_tare'] = True
                raw['carrier_tools'][0]['tare_kg'] = 600
            elif change == 'net':
                raw['carrier_tools'][0]['net_capacity_kg'] = 400
            elif change == 'location':
                raw['locations'][1]['allowed_tool_types'] = []
            elif change == 'shift':
                raw['vehicles'][0]['shift_windows'] = [[100, 200]]
            else:
                raw['vehicles'][0]['shift_windows'] = [[0, 50]]
            reasons = cpsat_adapter.diagnose_infeasibility(compile_plant_problem(raw))
            self.assertIn(code, [d['code'] for d in reasons], (change, reasons))


if __name__ == '__main__':
    unittest.main()
