import os
import tempfile
import unittest
from pathlib import Path
from local_data import LocalStore
from map_library import save_map, open_map, list_maps
from plant_map_overlay import load_map_layout
from storage import load_project

_AUTO_TEST_TMP: tempfile.TemporaryDirectory | None = None
_PREV_ENV: dict[str, str | None] = {}


def setUpModule():
    global _AUTO_TEST_TMP, _PREV_ENV
    if not os.environ.get('LOGISTICS_TEST_DATA_ROOT') or not os.environ.get('LOGISTICS_DATA_DIR'):
        _AUTO_TEST_TMP = tempfile.TemporaryDirectory(prefix='unified_test_sandbox_', ignore_cleanup_errors=True)
        base = Path(_AUTO_TEST_TMP.name)
        _PREV_ENV = {
            k: os.environ.get(k)
            for k in ('LOGISTICS_TEST_DATA_ROOT', 'LOGISTICS_DATA_DIR', 'LOGISTICS_ISOLATED_TEST')
        }
        os.environ.setdefault('LOGISTICS_TEST_DATA_ROOT', str(base / 'test_root'))
        os.environ['LOGISTICS_DATA_DIR'] = str(base / 'default_data')
        os.environ['LOGISTICS_ISOLATED_TEST'] = '1'


def tearDownModule():
    global _AUTO_TEST_TMP, _PREV_ENV
    if _AUTO_TEST_TMP is not None:
        for k, v in _PREV_ENV.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        _AUTO_TEST_TMP.cleanup()
        _AUTO_TEST_TMP = None


class Unified(unittest.TestCase):
    def test_maps(self):
        root = Path(os.environ['LOGISTICS_TEST_DATA_ROOT'])/'测试地图'
        store = LocalStore(root)
        project = load_project(Path('examples/20米仓库.json').read_bytes())
        first = save_map(store,project)
        self.assertEqual(first,save_map(store,project))
        project['name']='中文图纸'
        second=save_map(store,project)
        self.assertEqual(2,second['version'])
        self.assertEqual(2,len(list_maps(store)))
        self.assertEqual(first['id'],load_map_layout(first['path'],root)['source_sha256'])
        backup=store.backup()
        store.put_document('notes','temp',{'text':'仅测试'})
        store.restore(backup['name'],True)
        restored=LocalStore(root)
        self.assertEqual(project,open_map(restored,second['id']))
        self.assertFalse(restored.document_keys('notes'))

    def test_library(self):
        from app import Workspace
        from local_data import DataError
        from delivery_api import DeliveryApiError
        import base64
        w=Workspace()
        plan,bom,_=w.delivery._build_demo()
        def upload(kind,path):
            data=dict(kind=kind,name='中文-'+path.name,content=base64.b64encode(path.read_bytes()).decode())
            a=w.dispatch('library/upload',data)
            self.assertEqual(a,w.dispatch('library/upload',data))
            self.assertEqual(path.read_bytes(),w.delivery.local_store.content(a['id']))
            return a
        p=upload('plan',plan)
        b=upload('bom',bom)
        req=dict(plan_version_id=p['id'],bom_version_id=b['id'],train_id='01',plan_sheet=p['sheets'][0],bom_sheet=b['sheets'][0])
        def preview(req):
            return w.dispatch('library/preview',req)['preview_hash']
        h=preview(req)
        self.assertFalse(w.production_data.batches()['batches'])
        w.dispatch('library/activate',dict(req,preview_hash=h))
        progress=w.production_data.vehicle_progress({})
        wrong=dict(req,train_id='02')
        with self.assertRaises((DataError,DeliveryApiError)):
            w.dispatch('library/activate',dict(wrong,preview_hash=preview(wrong)))
        self.assertEqual(progress,w.production_data.vehicle_progress({}))
        with self.assertRaises(DataError):
            w.dispatch('library/activate',dict(req,preview_hash=h))
        w.dispatch('library/activate',dict(req,preview_hash=preview(req)))
        self.assertEqual(1,len(w.production_data.batches()['batches']))
        from tools.foundation_copy import create_copy
        from library_api import bindings, sources
        dest = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / '正式启用副本'
        clean = create_copy(w.delivery.local_store.path, dest)
        self.assertEqual([], bindings(clean))
        self.assertEqual(2, len(sources(clean)))
        self.assertEqual(plan.read_bytes(), clean.content(p['id']))
        with self.assertRaises(FileExistsError):
            create_copy(w.delivery.local_store.path, dest)
        binding=w.dispatch('library/list',{})['bindings'][0]
        self.assertEqual(binding['source_id'],Workspace().dispatch('delivery/daily/load',dict(binding,slot='A'))['source_id'])

    def test_restart_and_missing_output(self):
        from local_data import DataError, validate_contents
        from run_store import run, recover
        root = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / '运行恢复'
        store = LocalStore(root)
        store.put_document('run_inputs', 'lost', {'problem': {}})
        store.put_document('runs', 'lost', {'status': 'running'})
        run(store, 'grid', {'options': {}}, lambda key: {'status': 'FEASIBLE', 'run_id': 'ok'})
        with self.assertRaises(ValueError):
            run(store, 'grid', {}, lambda key: int('错误'))
        store = LocalStore(root)
        recover(store)
        self.assertEqual('interrupted', store.get_document('runs', 'lost')['status'])
        self.assertEqual({'failed', 'interrupted', 'FEASIBLE'}, {
            store.get_document('runs', key)['status'] for key in store.document_keys('runs')})
        with store.connection() as con:
            validate_contents(con)
            orphans = con.execute(
                'SELECT count(*) FROM objects WHERE hash NOT IN (SELECT hash FROM files UNION SELECT hash FROM documents)'
            ).fetchone()[0]
            self.assertEqual(orphans, 0)
            con.execute("DELETE FROM documents WHERE namespace='run_outputs'")
            with self.assertRaisesRegex(DataError, '运行结果缺失'):
                validate_contents(con)

    def test_v2_fixes_regressions(self):
        """Regression tests for P1-1, P1-2, P1-3, and P2-6 fixes."""
        import base64
        from uuid import uuid4
        from app import Workspace
        from delivery_api import DeliveryApiError, _write_demo_workbook, demo_bom_sheet, demo_defaults, demo_plan_sheet
        from local_data import DataError, quantity

        # P1-3: negative BOM quantity should yield None when unknown=True and preserve DataError otherwise
        self.assertIsNone(quantity(-5, unknown=True))
        self.assertIsNone(quantity('-5.5', unknown=True))
        with self.assertRaises(DataError):
            quantity(-5)

        w = Workspace()
        # P1-1: non-demo dispatch('daily/build') requires confirmed_plan_id; field overlay_params blocked
        plan_wb = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / 'regress_plan.xlsx'
        bom_wb = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / 'regress_bom.xlsx'
        _write_demo_workbook(plan_wb, [demo_plan_sheet()])
        _write_demo_workbook(bom_wb, [demo_bom_sheet()])
        p_up = w.dispatch('library/upload', {'kind': 'plan', 'name': 'regress_plan.xlsx',
                                              'content': base64.b64encode(plan_wb.read_bytes()).decode()})
        b_up = w.dispatch('library/upload', {'kind': 'bom', 'name': 'regress_bom.xlsx',
                                             'content': base64.b64encode(bom_wb.read_bytes()).decode()})
        req6 = {'plan_version_id': p_up['id'], 'bom_version_id': b_up['id'], 'train_id': '06',
                'plan_sheet': p_up['sheets'][0], 'bom_sheet': b_up['sheets'][0], 'cross_train_confirmed': True}
        pv6 = w.dispatch('library/preview', req6)
        w.dispatch('library/activate', dict(req6, preview_hash=pv6['preview_hash']))
        req7 = dict(req6, train_id='07')
        pv7 = w.dispatch('library/preview', req7)
        w.dispatch('library/activate', dict(req7, preview_hash=pv7['preview_hash']))
        ld6 = w.dispatch('delivery/daily/load', {'slot': 'A', 'train_id': '06', 'source_mode': 'custom',
                                                'plan_path': 'dbfile:' + p_up['id'], 'bom_path': 'dbfile:' + b_up['id']})
        ld7 = w.dispatch('delivery/daily/load', {'slot': 'B', 'train_id': '07', 'source_mode': 'custom',
                                                'plan_path': 'dbfile:' + p_up['id'], 'bom_path': 'dbfile:' + b_up['id']})
        op6 = next(i for i in ld6['catalog'] if i['source'] == 'plan' and i['row'] == 5)
        op7 = next(i for i in ld7['catalog'] if i['source'] == 'plan' and i['row'] == 6)
        state = {
            'plan_date': '2027-05-01',
            'trains': [
                {'slot': 'A', 'train_id': '06', 'batch_id': ld6['batch_id'], 'source_id': ld6['source_id'],
                 'maintenance_day': 1, 'selections': [{'process_id': op6['process_id'], 'cars': [1], 'start_hour': 1, 'end_hour': 2, 'delivery_name': ''}]},
                {'slot': 'B', 'train_id': '07', 'batch_id': ld7['batch_id'], 'source_id': ld7['source_id'],
                 'maintenance_day': 1, 'selections': [{'process_id': op7['process_id'], 'cars': list(op7['available_cars']), 'start_hour': 1, 'end_hour': 2, 'delivery_name': ''}]},
            ],
            'overlay_params': dict(demo_defaults(), end_s=37800, load_s=30, unload_s=30),
        }
        with self.assertRaises(DeliveryApiError) as err:
            w.dispatch('delivery/daily/build', state)
        self.assertEqual(err.exception.code, 'PLAN_CONFIRM_REQUIRED')
        conf = w.dispatch('delivery/daily/confirm', {'state': state, 'request_id': uuid4().hex})
        state['confirmed_plan_id'] = conf['plan_id']
        with self.assertRaises(DeliveryApiError):
            w.dispatch('delivery/daily/build', dict(state, overlay_params={'scenario_kind': 'field'}))
        built = w.dispatch('delivery/daily/build', state)
        self.assertTrue(built['ready'])

        # P2-6: greedy_baseline passes preflight and solves consolidation snapshot cleanly
        loaded_case = w.dispatch('plant/load_case', {'snapshot': built['snapshot']})
        opts = {'problem_id': loaded_case['problem_id'], 'input_hash': loaded_case['input_hash'], 'engine': 'greedy_baseline', 'time_limit_s': 5}
        self.assertTrue(w.dispatch('plant/preflight', opts)['ready'])
        solved = w.dispatch('plant/solve', opts)
        self.assertEqual(solved['status'], 'FEASIBLE')
        self.assertTrue(solved['independent_validation']['valid'])

        # P1-2: same-batch revision removing ONLY unassigned row while assigned row 5 is unchanged
        sheet_rev = demo_plan_sheet()
        sheet_rev['cells'] = {k: v for k, v in sheet_rev['cells'].items() if not k.endswith('7') or k == 'A7'}
        rev_wb = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / 'regress_plan_rev.xlsx'
        _write_demo_workbook(rev_wb, [sheet_rev])
        rev_up = w.dispatch('library/upload', {'kind': 'plan', 'name': 'regress_plan_rev.xlsx',
                                               'content': base64.b64encode(rev_wb.read_bytes()).decode()})
        req_rev = dict(req6, plan_version_id=rev_up['id'], batch_id=ld6['batch_id'], new_batch=False)
        pv_rev = w.dispatch('library/preview', req_rev)
        act_rev = w.dispatch('library/activate', dict(req_rev, preview_hash=pv_rev['preview_hash']))
        reloaded6 = w.dispatch('delivery/daily/load', {'slot': 'A', 'train_id': '06', 'source_mode': 'custom',
                                                      'plan_path': 'dbfile:' + rev_up['id'], 'bom_path': 'dbfile:' + b_up['id'],
                                                      'batch_id': ld6['batch_id']})
        reloaded_op6 = next(i for i in reloaded6['catalog'] if i['source'] == 'plan' and i['row'] == 5)
        self.assertEqual(reloaded_op6['task_id'], op6['task_id'])
        self.assertFalse(reloaded_op6['needs_review'])
        self.assertEqual(act_rev['batch_id'], ld6['batch_id'])

        # Also test trailing assigned row (row 6) when earlier unassigned row 5 is removed
        sheet_rev7 = demo_plan_sheet()
        sheet_rev7['cells'] = {k: v for k, v in sheet_rev7['cells'].items() if ''.join(c for c in k if c.isdigit()) != '5'}
        rev_wb7 = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / 'regress_plan_rev7.xlsx'
        _write_demo_workbook(rev_wb7, [sheet_rev7])
        rev_up7 = w.dispatch('library/upload', {'kind': 'plan', 'name': 'regress_plan_rev7.xlsx',
                                                'content': base64.b64encode(rev_wb7.read_bytes()).decode()})
        req_rev7 = dict(req7, plan_version_id=rev_up7['id'], batch_id=ld7['batch_id'], new_batch=False)
        pv_rev7 = w.dispatch('library/preview', req_rev7)
        w.dispatch('library/activate', dict(req_rev7, preview_hash=pv_rev7['preview_hash']))
        reloaded7 = w.dispatch('delivery/daily/load', {'slot': 'B', 'train_id': '07', 'source_mode': 'custom',
                                                       'plan_path': 'dbfile:' + rev_up7['id'], 'bom_path': 'dbfile:' + b_up['id'],
                                                       'batch_id': ld7['batch_id']})
        reloaded_op7 = next(i for i in reloaded7['catalog'] if i['source'] == 'plan' and i['row'] == 6)
        self.assertEqual(reloaded_op7['task_id'], op7['task_id'])
        self.assertFalse(reloaded_op7['needs_review'])

    def test_w1_1_env_mode_rev_preflight_and_single_train(self):
        import base64
        from datetime import datetime, timedelta
        from uuid import uuid4
        from zoneinfo import ZoneInfo
        from app import Workspace
        from delivery_api import _write_demo_workbook, demo_bom_sheet, demo_defaults, demo_plan_sheet
        from local_data import DataError
        from plant_problem import PlantProblemError
        from tools.foundation_copy import create_copy

        w = Workspace()
        plan_wb = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / 'w1_1_plan.xlsx'
        bom_wb = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / 'w1_1_bom.xlsx'
        _write_demo_workbook(plan_wb, [demo_plan_sheet()])
        _write_demo_workbook(bom_wb, [demo_bom_sheet()])
        p_up = w.dispatch('library/upload', {'kind': 'plan', 'name': 'w1_1_plan.xlsx',
                                             'content': base64.b64encode(plan_wb.read_bytes()).decode()})
        b_up = w.dispatch('library/upload', {'kind': 'bom', 'name': 'w1_1_bom.xlsx',
                                             'content': base64.b64encode(bom_wb.read_bytes()).decode()})

        # foundation_copy initializes trial mode + WAL
        trial_dir = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / f'trial_copy_{uuid4().hex[:8]}'
        trial_store = create_copy(w.delivery.local_store.path, trial_dir)
        self.assertEqual(trial_store.env_mode(), 'trial')
        self.assertEqual(trial_store.status()['journal_mode'], 'wal')
        trial_store.close_all()

        # Switch workspace to trial mode and test 1-train scheduling (no 2-train A/B lock!)
        w.dispatch('data/set-env-mode', {'env_mode': 'trial', 'dataset_label': '单测现场试运行库'})
        self.assertEqual(w.dispatch('data/status', {})['env_mode'], 'trial')
        self.assertEqual(w.portal.bootstrap()['env_mode'], 'trial')

        req6 = {'plan_version_id': p_up['id'], 'bom_version_id': b_up['id'], 'train_id': '16',
                'plan_sheet': p_up['sheets'][0], 'bom_sheet': b_up['sheets'][0], 'cross_train_confirmed': True, 'new_batch': True}
        pv6 = w.dispatch('library/preview', req6)
        act16 = w.dispatch('library/activate', dict(req6, preview_hash=pv6['preview_hash']))
        ld6 = w.dispatch('delivery/daily/load', {'slot': 'A', 'train_id': '16', 'source_mode': 'custom',
                                                 'batch_id': act16['batch_id'],
                                                 'plan_path': 'dbfile:' + p_up['id'], 'bom_path': 'dbfile:' + b_up['id']})
        op6 = next(i for i in ld6['catalog'] if i['source'] == 'plan' and i['row'] == 5)
        today_dt = datetime.now(ZoneInfo('Asia/Shanghai')).date()
        today_iso = today_dt.isoformat()
        tomorrow_iso = (today_dt + timedelta(days=1)).isoformat()

        # Save a valid map with pickup & delivery points on walkable cells so production preflight passes
        walkable = [c for c in (w.editor.layout.get('cells') or [])
                    if c.get('terrain_id') in ('T_AISLE', 'T_GROUND')]
        c0 = walkable[0] if walkable else {'col': 1, 'row': 1}
        c1 = walkable[-1] if len(walkable) > 1 else {'col': 2, 'row': 1}
        w.editor.project['layout']['annotations'] = [
            {'id': 'PT_STORE', 'kind': 'access_point', 'text': '物料库发料点', 'anchor': {'col': c0['col'], 'row': c0['row']}},
            {'id': 'PT_STN', 'kind': 'workstation', 'text': '检修工位接驳点', 'anchor': {'col': c1['col'], 'row': c1['row']}},
        ]
        saved_map = w.dispatch('maps/save', {'document_id': w.document_id})

        single_state = {
            'plan_date': today_iso,
            'trains': [
                {'slot': 'A', 'train_id': '16', 'batch_id': ld6['batch_id'], 'source_id': ld6['source_id'],
                 'maintenance_day': 1,
                 'selections': [{'process_id': op6['process_id'], 'cars': [1], 'start_hour': 1, 'end_hour': 2, 'delivery_name': ''}]},
            ],
            'overlay_params': dict(
                demo_defaults(),
                end_s=37800, load_s=30, unload_s=30,
                pickup_name='物料库发料点', delivery_name='检修工位接驳点',
                map_binding={'map_path': saved_map['path'], 'pickup_name': '物料库发料点',
                             'delivery_name': '检修工位接驳点', 'routing_mode': 'strict_ground_aisle', 'speed_mps': 1.5},
            ),
        }
        conf1 = w.dispatch('delivery/daily/confirm', {'state': single_state, 'request_id': uuid4().hex})
        self.assertEqual(conf1['revision'], 1)
        single_state['confirmed_plan_id'] = conf1['plan_id']
        built1 = w.dispatch('delivery/daily/build', single_state)
        self.assertTrue(built1['ready'])
        self.assertEqual(built1['provenance']['confirmed_plan_revision'], 1)

        loaded1 = w.dispatch('plant/load_case', {'case_id': 'delivery:' + built1['snapshot_id']})
        pf1 = w.dispatch('plant/preflight', {'problem_id': loaded1['problem_id'], 'input_hash': loaded1['input_hash']})
        self.assertTrue(pf1['ready'])

        # Re-plan to Rev 2 -> old snapshot built1 must be blocked with PLAN_SUPERSEDED!
        rev2_state = dict(single_state)
        rev2_state['trains'] = [dict(single_state['trains'][0], selections=[
            {'process_id': op6['process_id'], 'cars': [1], 'start_hour': 3, 'end_hour': 4, 'delivery_name': ''}
        ])]
        conf2 = w.dispatch('delivery/daily/confirm', {
            'plan_id': conf1['plan_id'], 'base_revision': 1, 'state': rev2_state, 'request_id': uuid4().hex,
        })
        self.assertEqual(conf2['revision'], 2)
        pf1_stale = w.dispatch('plant/preflight', {'problem_id': loaded1['problem_id'], 'input_hash': loaded1['input_hash']})
        self.assertFalse(pf1_stale['ready'])
        self.assertTrue(any(c['code'] == 'PLAN_SUPERSEDED' and c['status'] == 'blocked' for c in pf1_stale['checks']))
        with self.assertRaises(PlantProblemError) as solve_err:
            w.dispatch('plant/solve', {'problem_id': loaded1['problem_id'], 'input_hash': loaded1['input_hash'], 'time_limit_s': 2})
        self.assertEqual(solve_err.exception.code, 'PREFLIGHT_BLOCKED')

        # Future actual_date in trial mode must raise 400 FUTURE_ACTUAL_FORBIDDEN
        det = w.dispatch('completion/detail', {'plan_id': conf1['plan_id']})
        prod_rows = [{'assignment_id': o['assignment_id'], 'car': c, 'status': 'completed'}
                     for o in det['operations'] for c in o['cars']]
        del_rows = [{'allocation_id': a['allocation_id'], 'delivered_qty': a['planned_qty'],
                     'received_qty': a['planned_qty'], 'status': 'delivered'} for a in det['deliveries']]
        with self.assertRaises(DataError) as fut_err:
            w.dispatch('completion/confirm', {
                'plan_id': conf1['plan_id'], 'request_id': uuid4().hex, 'base_version': det['review']['version'],
                'reason': '测试未来日期拦截', 'actual_date': tomorrow_iso,
                'production': prod_rows, 'deliveries': del_rows,
            })
        self.assertEqual(fut_err.exception.status, 400)
        self.assertEqual(fut_err.exception.issue['code'], 'FUTURE_ACTUAL_FORBIDDEN')

        # Today's actual_date succeeds cleanly in trial mode
        ok_rev = w.dispatch('completion/confirm', {
            'plan_id': conf1['plan_id'], 'request_id': uuid4().hex, 'base_version': det['review']['version'],
            'reason': '', 'actual_date': today_iso,
            'production': prod_rows, 'deliveries': del_rows,
        })
        self.assertEqual(ok_rev['plan']['status'], 'reviewed')

        # Also verify 3-train dynamic scheduling (slots A, B, C)
        for slot_k, tid_k in (('B', '17'), ('C', '18')):
            rk = dict(req6, train_id=tid_k, new_batch=True)
            pvk = w.dispatch('library/preview', rk)
            w.dispatch('library/activate', dict(rk, preview_hash=pvk['preview_hash']))
        ld7 = w.dispatch('delivery/daily/load', {'slot': 'B', 'train_id': '17', 'source_mode': 'custom',
                                                 'plan_path': 'dbfile:' + p_up['id'], 'bom_path': 'dbfile:' + b_up['id']})
        ld8 = w.dispatch('delivery/daily/load', {'slot': 'C', 'train_id': '18', 'source_mode': 'custom',
                                                 'plan_path': 'dbfile:' + p_up['id'], 'bom_path': 'dbfile:' + b_up['id']})
        op6_alt = next(i for i in ld6['catalog'] if i['source'] == 'plan' and i['row'] == 6)
        op7 = next(i for i in ld7['catalog'] if i['source'] == 'plan' and i['row'] == 6)
        op8 = next(i for i in ld8['catalog'] if i['source'] == 'plan' and i['row'] == 5)
        three_state = {
            'plan_date': today_iso,
            'trains': [
                {'slot': 'A', 'train_id': '16', 'batch_id': ld6['batch_id'], 'source_id': ld6['source_id'],
                 'maintenance_day': 2, 'selections': [{'process_id': op6_alt['process_id'], 'cars': [op6_alt['available_cars'][0]], 'start_hour': 1, 'end_hour': 2}]},
                {'slot': 'B', 'train_id': '17', 'batch_id': ld7['batch_id'], 'source_id': ld7['source_id'],
                 'maintenance_day': 1, 'selections': [{'process_id': op7['process_id'], 'cars': [op7['available_cars'][0]], 'start_hour': 1, 'end_hour': 2}]},
                {'slot': 'C', 'train_id': '18', 'batch_id': ld8['batch_id'], 'source_id': ld8['source_id'],
                 'maintenance_day': 1, 'selections': [{'process_id': op8['process_id'], 'cars': [op8['available_cars'][0]], 'start_hour': 3, 'end_hour': 4}]},
            ],
        }
        prev3 = w.dispatch('delivery/daily/preview', three_state)
        self.assertEqual(prev3['trains'], ['16', '17', '18'])
        w.delivery.local_store.close_all()

    def test_w1_2_route_2c_parameter_regime_and_5way_anomalies(self):
        import base64
        from uuid import uuid4
        from app import Workspace
        from delivery_api import (
            DeliveryApiError, _DAY_START_COLUMN, _write_demo_workbook,
            demo_bom_sheet, demo_defaults, demo_plan_sheet, index_to_col,
        )

        w = Workspace()
        # Add an unmapped row 12 to plan sheet to test 5-category process anomaly disposition
        psheet = demo_plan_sheet()
        psheet['cells']['A12'] = 8
        psheet['cells']['B12'] = '转向架委外返厂检测特项'
        psheet['cells']['C12'] = '转向架班'
        psheet['cells']['E12'] = 'TC'
        psheet['cells'][f'{index_to_col(_DAY_START_COLUMN)}12'] = '6-1'

        plan_wb = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / 'w1_2_plan.xlsx'
        bom_wb = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / 'w1_2_bom.xlsx'
        _write_demo_workbook(plan_wb, [psheet])
        _write_demo_workbook(bom_wb, [demo_bom_sheet()])
        p_up = w.dispatch('library/upload', {'kind': 'plan', 'name': 'w1_2_plan.xlsx',
                                             'content': base64.b64encode(plan_wb.read_bytes()).decode()})
        b_up = w.dispatch('library/upload', {'kind': 'bom', 'name': 'w1_2_bom.xlsx',
                                             'content': base64.b64encode(bom_wb.read_bytes()).decode()})
        walkable = [c for c in (w.editor.layout.get('cells') or [])
                    if c.get('terrain_id') in ('T_AISLE', 'T_GROUND')]
        c0 = walkable[0] if walkable else {'col': 1, 'row': 1}
        c1 = walkable[-1] if len(walkable) > 1 else {'col': 2, 'row': 1}
        w.editor.project['layout']['annotations'] = [
            {'id': 'PT_STORE', 'kind': 'access_point', 'text': '物料库发料点', 'anchor': {'col': c0['col'], 'row': c0['row']}},
            {'id': 'PT_STN', 'kind': 'workstation', 'text': '检修工位接驳点', 'anchor': {'col': c1['col'], 'row': c1['row']}},
        ]
        map_saved = w.dispatch('maps/save', {'document_id': w.document_id})

        # Unresolved row 12 -> mapping_pending_review with 5 dispositions
        req_base = {'plan_version_id': p_up['id'], 'bom_version_id': b_up['id'], 'train_id': '26',
                    'plan_sheet': p_up['sheets'][0], 'bom_sheet': b_up['sheets'][0], 'cross_train_confirmed': True, 'new_batch': True}
        pv_unres = w.dispatch('library/preview', req_base)
        unmapped_items = pv_unres['reconciliation']['plan_unmapped_items']
        row12_item = next(x for x in unmapped_items if x['row'] == 12)
        self.assertEqual(row12_item['anomaly_category'], 'mapping_pending_review')
        self.assertFalse(row12_item['resolved'])
        self.assertEqual(set(pv_unres['reconciliation']['process_anomaly_categories']), {
            'no_delivery_needed', 'vendor_supplied', 'outsourced_no_delivery',
            'outsourced_needs_delivery', 'mapping_pending_review',
        })

        # Resolve row 12 as vendor_supplied and activate
        req_res = dict(req_base, reconciliation_resolutions={'plan_unmapped': {'12': {'action': 'vendor_supplied'}}})
        pv_res = w.dispatch('library/preview', req_res)
        row12_res = next(x for x in pv_res['reconciliation']['plan_unmapped_items'] if x['row'] == 12)
        self.assertTrue(row12_res['resolved'])
        self.assertEqual(row12_res['anomaly_category'], 'vendor_supplied')
        act26 = w.dispatch('library/activate', dict(req_res, preview_hash=pv_res['preview_hash']))
        ld6 = w.dispatch('delivery/daily/load', dict(req_res, slot='A', source_mode='custom', new_batch=False,
                                                     batch_id=act26['batch_id'],
                                                     plan_path='dbfile:' + p_up['id'], bom_path='dbfile:' + b_up['id']))
        op5 = next(i for i in ld6['catalog'] if i['source'] == 'plan' and i['row'] == 5)
        op12 = next(i for i in ld6['catalog'] if i['source'] == 'plan' and i['row'] == 12)

        state = {
            'plan_date': '2027-06-01',
            'trains': [{
                'slot': 'A', 'train_id': '26', 'batch_id': ld6['batch_id'], 'source_id': ld6['source_id'],
                'maintenance_day': 1,
                'selections': [
                    {'process_id': op5['process_id'], 'cars': [1], 'start_hour': 1, 'end_hour': 2},
                    {'process_id': op12['process_id'], 'cars': [1], 'start_hour': 3, 'end_hour': 4},
                ],
            }],
        }
        prev = w.dispatch('delivery/daily/preview', state)
        self.assertEqual(prev['blocking_gaps'], [])
        conf = w.dispatch('delivery/daily/confirm', {'state': state, 'request_id': uuid4().hex})
        state['confirmed_plan_id'] = conf['plan_id']

        # Build 2C base field overlay with valid vehicles + strict_ground_aisle map + shift window
        p_pt, d_pt = '物料库发料点', '检修工位接驳点'
        field_base = dict(
            demo_defaults(),
            pickup_id='STORE', delivery_id='STATION',
            pickup_name=p_pt, delivery_name=d_pt,
            origin_s=0, end_s=37800,
            vehicles=[{'id': 'AGV_01', 'type_id': 'FORKLIFT_2T', 'capacity_kg': 2000.0, 'speed_mps': 1.5}],
            map_binding={'map_path': map_saved['path'], 'pickup_name': p_pt, 'delivery_name': d_pt,
                         'routing_mode': 'strict_ground_aisle', 'speed_mps': 1.5},
        )
        field_base.pop('vehicle', None)

        # 1) field_verified without measured task mass -> precise block naming process
        with self.assertRaises(DeliveryApiError) as err_fv:
            w.dispatch('delivery/daily/build', dict(state, overlay_params=dict(field_base, scenario_kind='field_verified')))
        self.assertEqual(err_fv.exception.code, 'FIELD_VERIFIED_MISSING_MEASUREMENT')
        self.assertIn(op5['name'], str(err_fv.exception))

        # 2) field_trial without allow_tier_estimates -> block
        with self.assertRaises(DeliveryApiError) as err_ft:
            w.dispatch('delivery/daily/build', dict(state, overlay_params=dict(field_base, scenario_kind='field_trial')))
        self.assertEqual(err_ft.exception.code, 'FIELD_ESTIMATES_UNCONFIRMED')

        # 3) field_trial WITH allow_tier_estimates=True -> builds cleanly with estimated_fields recorded!
        built_ft = w.dispatch('delivery/daily/build', dict(
            state, overlay_params=dict(field_base, scenario_kind='field_trial', allow_tier_estimates=True),
        ))
        self.assertTrue(built_ft['ready'])
        self.assertEqual(built_ft['provenance']['parameter_regime'], 'field_trial')
        self.assertTrue(built_ft['provenance']['has_estimates'])
        self.assertGreaterEqual(len(built_ft['provenance']['estimated_fields']), 1)

        # 4) field_verified WITH explicit measured process parameters -> builds with 0 estimated_fields!
        verified_ov = dict(
            field_base,
            scenario_kind='field_verified',
            candidate_deliveries={op5['name']: {'cargo_mass_kg': 88.5, 'load_s': 150.0, 'unload_s': 120.0}},
        )
        built_fv = w.dispatch('delivery/daily/build', dict(state, overlay_params=verified_ov))
        self.assertTrue(built_fv['ready'])
        self.assertEqual(built_fv['snapshot']['scenario_kind'], 'real')
        self.assertEqual(built_fv['provenance']['parameter_regime'], 'field_verified')
        self.assertEqual(built_fv['provenance']['estimated_fields'], [])
        w.delivery.local_store.close_all()

    def test_w1_4_concurrent_read_and_cancel_during_subprocess_solve(self):
        import json
        import threading
        import time
        from urllib.error import HTTPError
        from urllib.request import ProxyHandler, Request, build_opener
        import app as app_mod

        old_ws = getattr(app_mod, 'WORKSPACE', None)
        test_ws = app_mod.Workspace()
        app_mod.WORKSPACE = test_ws
        server = app_mod.bind_server(app_mod.Handler, 0)
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()
        origin = f'http://127.0.0.1:{server.server_port}'
        opener = build_opener(ProxyHandler({}))
        try:
            with opener.open(origin + '/api/portal/bootstrap', timeout=5) as resp:
                boot = json.load(resp)
            token = boot['token']

            def post(route, payload, timeout=20.0):
                req = Request(
                    origin + '/api/' + route,
                    json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                    {'Content-Type': 'application/json', 'X-Editor-Token': token},
                )
                try:
                    with opener.open(req, timeout=timeout) as r:
                        return r.status, json.loads(r.read().decode('utf-8-sig'))
                except HTTPError as exc:
                    return exc.code, json.loads(exc.read().decode('utf-8-sig'))

            # Build an asymmetric multi-location 22-task snapshot so CP-SAT search runs for multiple seconds
            locs = [{'id': 'L0', 'name': '主库房', 'open_windows': [[0.0, 7200.0]], 'access_status': 'confirmed'}] + [
                {'id': f'L{k}', 'name': f'工位{k}', 'open_windows': [[0.0, 7200.0]], 'access_status': 'confirmed'}
                for k in range(1, 7)
            ]
            tasks = [
                {
                    'id': f'J{i:02d}', 'mandatory': True, 'orig_id': 'L0', 'dest_id': f'L{(i % 6) + 1}',
                    'cargo_mass_kg': float(300 + (i * 37) % 350), 'load_s': float(12 + i % 7),
                    'unload_s': float(14 + (i * 3) % 9),
                    'release_s': float((i * 19) % 180), 'due_s': 7200.0,
                }
                for i in range(1, 23)
            ]
            loc_ids = [loc['id'] for loc in locs]
            heavy_raw = {
                'problem_id': 'heavy-cancel-bench',
                'mode': 'plant_transport',
                'scenario_kind': 'synthetic',
                'units': {'distance': 'm', 'time': 's', 'mass': 'kg'},
                'horizon': {'origin_s': 0.0, 'end_s': 7200.0},
                'locations': locs,
                'vehicles': [
                    {'id': 'V1', 'type_id': 'AGV', 'init_loc_id': 'L0', 'init_avail_s': 0.0,
                     'capacity_kg': 1000.0, 'shift_windows': [[0.0, 7200.0]], 'terminal_policy': 'open'},
                    {'id': 'V2', 'type_id': 'AGV', 'init_loc_id': 'L0', 'init_avail_s': 0.0,
                     'capacity_kg': 1000.0, 'shift_windows': [[0.0, 7200.0]], 'terminal_policy': 'open'},
                ],
                'carrier_tools': [],
                'tasks': tasks,
                'routing': [
                    {'path_id': f'P_{v}_{src}_{dst}_{st}', 'vehicle_id': v, 'from_loc_id': src, 'to_loc_id': dst,
                     'load_state': st,
                     'distance_m': float(40 + ((idx_s * 17 + idx_d * 29) % 130)),
                     'travel_s': float(25 + ((idx_s * 13 + idx_d * 23) % 95)),
                     'status': 'confirmed'}
                    for v in ('V1', 'V2')
                    for idx_s, src in enumerate(loc_ids)
                    for idx_d, dst in enumerate(loc_ids)
                    if src != dst
                    for st in ('loaded', 'empty')
                ],
                'objectives': [
                    {'metric': 'makespan_unload_end', 'sense': 'min'},
                    {'metric': 'total_distance_m', 'sense': 'min'},
                    {'metric': 'empty_distance_m', 'sense': 'min'},
                ],
            }
            lc_code, loaded = post('plant/load_case', {'snapshot': heavy_raw})
            self.assertEqual(lc_code, 200)

            solve_outcome = {}

            def _bg_solve():
                solve_outcome['result'] = post('plant/solve', {
                    'problem_id': loaded['problem_id'],
                    'input_hash': loaded['input_hash'],
                    'engine': 'ortools_cpsat',
                    'time_limit_s': 25.0,
                    'use_greedy_hint': False,
                    'num_workers': 2,
                }, timeout=35.0)

            t_solve = threading.Thread(target=_bg_solve, daemon=True)
            t_solve.start()

            # Wait up to 3s for subprocess worker to appear in solve_status
            deadline = time.perf_counter() + 3.0
            running_seen = False
            while time.perf_counter() < deadline:
                _, st = post('plant/solve_status', {})
                if st.get('running'):
                    running_seen = True
                    break
                if not t_solve.is_alive():
                    break
                time.sleep(0.05)

            # Concurrent read while solve is running (or right after) must be < 150ms
            t0 = time.perf_counter()
            ov_code, _ = post('portal/overview', {})
            ov_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(ov_code, 200)
            self.assertLess(ov_ms, 150.0)

            self.assertTrue(running_seen, 'Expected subprocess solve to be observed running before cancellation')
            t_cancel0 = time.perf_counter()
            c_code, c_res = post('plant/cancel', {})
            t_solve.join(timeout=2.5)
            cancel_elapsed = time.perf_counter() - t_cancel0
            self.assertEqual(c_code, 200)
            self.assertTrue(c_res['cancelled'])
            self.assertLess(cancel_elapsed, 2.0)
            s_code, s_body = solve_outcome['result']
            self.assertEqual(s_code, 409)
            self.assertEqual(s_body['issue']['code'], 'SOLVE_CANCELLED')

            self.assertTrue((app_mod.ROOT / 'runtime' / 'logs' / 'app.log').is_file())
        finally:
            server.shutdown()
            server.server_close()
            test_ws.delivery.local_store.close_all()
            if old_ws is not None:
                app_mod.WORKSPACE = old_ws

    def test_w1_audit_regressions_and_trip_sheets_endpoint(self):
        """Regression tests for non-author audit findings C-1, H-2, H-4, H-6B, and W1-3 HTTP integration."""
        import base64
        from uuid import uuid4
        from app import Workspace
        from delivery_api import (
            _DAY_START_COLUMN, _write_demo_workbook,
            demo_bom_sheet, demo_defaults, demo_plan_sheet, index_to_col,
        )
        from local_data import DataError

        # C-1a: nested write() inside write() uses SAVEPOINT cleanly without OperationalError
        root_c1 = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / f'c1_nested_{uuid4().hex[:8]}'
        store = LocalStore(root_c1)
        with store.write():
            store.put_document('notes', 'outer', {'v': 1})
            try:
                with store.write():
                    store.put_document('notes', 'inner_fail', {'v': 2})
                    raise DataError('INNER_ABORT', '触发内层保存点回滚')
            except DataError:
                pass
            store.put_document('notes', 'inner_ok', {'v': 3})
        self.assertEqual(store.get_document('notes', 'outer')['v'], 1)
        self.assertEqual(store.get_document('notes', 'inner_ok')['v'], 3)
        self.assertNotIn('inner_fail', store.document_keys('notes'))

        # C-1b: write() inside an active read connection() commits/rolls back independently without partial commit
        with store.connection():
            with self.assertRaises(DataError):
                with store.write() as wcon:
                    store.put_document_in_tx(wcon, 'notes', 'partial_leak', {'bad': True})
                    raise DataError('WRITE_FAIL', '写事务回滚不得被外层读连接误提交')
        self.assertNotIn('partial_leak', store.document_keys('notes'))
        store.close_all()

        # H-4 + H-2 + H-6B + W1-3 trip_sheets endpoint end-to-end
        w = Workspace()
        w.dispatch('data/set-env-mode', {'env_mode': 'production', 'dataset_label': '审计回归正式库'})
        psheet = demo_plan_sheet()
        psheet['cells']['A12'] = 8
        psheet['cells']['B12'] = '未绑目标的委外件工序'
        psheet['cells']['C12'] = '总装班'
        psheet['cells']['E12'] = 'TC'
        psheet['cells'][f'{index_to_col(_DAY_START_COLUMN)}12'] = '6-1'

        plan_wb = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / 'audit_plan.xlsx'
        bom_wb = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / 'audit_bom.xlsx'
        _write_demo_workbook(plan_wb, [psheet])
        _write_demo_workbook(bom_wb, [demo_bom_sheet()])
        p_up = w.dispatch('library/upload', {'kind': 'plan', 'name': 'audit_plan.xlsx',
                                             'content': base64.b64encode(plan_wb.read_bytes()).decode()})
        b_up = w.dispatch('library/upload', {'kind': 'bom', 'name': 'audit_bom.xlsx',
                                             'content': base64.b64encode(bom_wb.read_bytes()).decode()})

        # H-4: outsourced_needs_delivery without valid BOM node MUST remain resolved=False!
        bad_res_req = {
            'plan_version_id': p_up['id'], 'bom_version_id': b_up['id'], 'train_id': '36',
            'plan_sheet': p_up['sheets'][0], 'bom_sheet': b_up['sheets'][0],
            'cross_train_confirmed': True, 'new_batch': True,
            'reconciliation_resolutions': {'plan_unmapped': {'12': {'action': 'outsourced_needs_delivery'}}},
        }
        pv_bad = w.dispatch('library/preview', bad_res_req)
        r12_bad = next(x for x in pv_bad['reconciliation']['plan_unmapped_items'] if x['row'] == 12)
        self.assertFalse(r12_bad['resolved'])
        self.assertEqual(r12_bad['anomaly_category'], 'mapping_pending_review')

        # Activate properly with row 12 resolved as no_delivery_needed
        good_req = dict(bad_res_req, reconciliation_resolutions={'plan_unmapped': {'12': {'action': 'no_delivery_needed'}}})
        pv_good = w.dispatch('library/preview', good_req)
        act36 = w.dispatch('library/activate', dict(good_req, preview_hash=pv_good['preview_hash']))
        ld36 = w.dispatch('delivery/daily/load', dict(good_req, slot=' A ', source_mode='custom', new_batch=False,
                                                      batch_id=act36['batch_id'],
                                                      plan_path='dbfile:' + p_up['id'], bom_path='dbfile:' + b_up['id']))
        op5 = next(i for i in ld36['catalog'] if i['source'] == 'plan' and i['row'] == 5)

        walkable = [c for c in (w.editor.layout.get('cells') or []) if c.get('terrain_id') in ('T_AISLE', 'T_GROUND')]
        c0, c1, c2 = walkable[0], walkable[len(walkable) // 2], walkable[-1]
        w.editor.project['layout']['annotations'] = [
            {'id': 'PT_STORE', 'kind': 'access_point', 'text': '物料库发料点', 'anchor': {'col': c0['col'], 'row': c0['row']}},
            {'id': 'PT_STN1', 'kind': 'workstation', 'text': '默认工位点', 'anchor': {'col': c1['col'], 'row': c1['row']}},
            {'id': 'PT_STN2', 'kind': 'workstation', 'text': '特指蓄电池工位', 'anchor': {'col': c2['col'], 'row': c2['row']}},
        ]
        map_saved = w.dispatch('maps/save', {'document_id': w.document_id})

        # H-2 + M-1: slot with whitespace (' A ') + explicit delivery_name='特指蓄电池工位' + field_verified per-process mass!
        verified_ov = dict(
            demo_defaults(),
            scenario_kind='field_verified',
            pickup_id='STORE', delivery_id='STATION',
            pickup_name='物料库发料点', delivery_name='默认工位点',
            origin_s=0, end_s=37800,
            vehicles=[{'id': 'AGV_01', 'type_id': 'FORKLIFT_2T', 'capacity_kg': 2000.0, 'speed_mps': 1.5}],
            map_binding={'map_path': map_saved['path'], 'pickup_name': '物料库发料点', 'delivery_name': '默认工位点',
                         'routing_mode': 'strict_ground_aisle', 'speed_mps': 1.5},
            candidate_deliveries={op5['name']: {'cargo_mass_kg': 88.5, 'load_s': 150.0, 'unload_s': 120.0}},
        )
        verified_ov.pop('vehicle', None)

        state_r1 = {
            'plan_date': '2026-12-13',
            'trains': [{
                'slot': ' A ', 'train_id': '36', 'batch_id': ld36['batch_id'], 'source_id': ld36['source_id'],
                'maintenance_day': 1,
                'selections': [{'process_id': op5['process_id'], 'cars': [1], 'start_hour': 1, 'end_hour': 2,
                                'delivery_name': '特指蓄电池工位'}],
            }],
            'overlay_params': verified_ov,
        }
        conf_r1 = w.dispatch('delivery/daily/confirm', {'state': state_r1, 'request_id': uuid4().hex})
        state_r1['confirmed_plan_id'] = conf_r1['plan_id']
        built_r1 = w.dispatch('delivery/daily/build', state_r1)
        self.assertTrue(built_r1['ready'])
        self.assertEqual(built_r1['snapshot']['tasks'][0]['cargo_mass_kg'], 88.5)

        loaded_r1 = w.dispatch('plant/load_case', {'case_id': 'delivery:' + built_r1['snapshot_id']})
        solved_r1 = w.dispatch('plant/solve', {
            'problem_id': loaded_r1['problem_id'], 'input_hash': loaded_r1['input_hash'], 'time_limit_s': 3,
        })
        sheet_r1 = w.dispatch('plant/trip_sheets', {'run_id': solved_r1['run_id']})
        self.assertTrue(sheet_r1['eligible'])
        self.assertIsNone(sheet_r1['watermark'])
        self.assertEqual(sheet_r1['plan_id'], conf_r1['plan_id'])
        self.assertEqual(sheet_r1['plan_revision'], 1)
        self.assertEqual(sheet_r1['trains'], ['36'])
        csv_exp = w.dispatch('plant/trip_sheets/export', {'run_id': solved_r1['run_id'], 'kind': 'dispatch'})
        self.assertTrue(csv_exp['csv'].startswith('\ufeff'))
        self.assertIn('特指蓄电池工位', csv_exp['csv'])
        self.assertNotIn('36/36-', csv_exp['csv'])

        # H-6B: Replan to Rev 2 AND load Rev 2 into PlantWorkspace (same problem_id!),
        # then verify trip_sheets(run_id=solved_r1['run_id']) STILL catches PLAN_SUPERSEDED on Rev 1!
        state_r2 = dict(state_r1)
        state_r2['trains'] = [dict(state_r1['trains'][0], selections=[
            {'process_id': op5['process_id'], 'cars': [1], 'start_hour': 3, 'end_hour': 4, 'delivery_name': '特指蓄电池工位'},
        ])]
        conf_r2 = w.dispatch('delivery/daily/confirm', {
            'plan_id': conf_r1['plan_id'], 'base_revision': 1, 'state': state_r2, 'request_id': uuid4().hex,
        })
        self.assertEqual(conf_r2['revision'], 2)
        built_r2 = w.dispatch('delivery/daily/build', state_r2)
        loaded_r2 = w.dispatch('plant/load_case', {'case_id': 'delivery:' + built_r2['snapshot_id']})
        self.assertEqual(loaded_r2['problem_id'], loaded_r1['problem_id'])

        stale_r1 = w.dispatch('plant/trip_sheets', {'run_id': solved_r1['run_id']})
        self.assertFalse(stale_r1['eligible'])
        self.assertTrue(stale_r1['superseded'])
        self.assertEqual(stale_r1['watermark'], '[计划已改排失效·禁止派车]')

        solved_r2 = w.dispatch('plant/solve', {
            'problem_id': loaded_r2['problem_id'], 'input_hash': loaded_r2['input_hash'], 'time_limit_s': 3,
        })
        fresh_r2 = w.dispatch('plant/trip_sheets', {'run_id': solved_r2['run_id']})
        self.assertTrue(fresh_r2['eligible'])
        self.assertEqual(fresh_r2['plan_revision'], 2)
        w.delivery.local_store.close_all()

    def test_weekly_auto_backup_and_rolling_retention(self):
        from local_data import LocalStore
        with tempfile.TemporaryDirectory(prefix='weekly_bk_') as td:
            st = LocalStore(Path(__file__).resolve().parent.parent, Path(td) / 'weekly_bk')
            try:
                backups_dir = st.directory / 'backups'
                # Seed 10 fake historical weekly zips + 1 manual zip to verify rolling retention preserves manual zips.
                for wk in range(1, 11):
                    (backups_dir / f'weekly-2025-W{wk:02d}.zip').write_bytes(b'old-weekly')
                manual = st.backup('manual')
                st.set_env_mode('trial')
                weekly_files = sorted(backups_dir.glob('weekly-*.zip'))
                daily_files = list(backups_dir.glob('daily-*.zip'))
                self.assertEqual(daily_files, [])
                self.assertEqual(len(weekly_files), 8)
                self.assertTrue((backups_dir / manual['name']).is_file())

                info = st.status()
                ab = info['auto_backup']
                self.assertTrue(ab['enabled'])
                self.assertEqual(ab['cadence'], 'weekly')
                self.assertTrue(ab['current_week_backed_up'])
                self.assertEqual(ab['keep_count'], 8)
                self.assertEqual(ab['weekly_count'], 8)
                self.assertTrue(str(ab['latest_weekly']).startswith('weekly-'))
            finally:
                st.close_all()

    def test_vehicle_scope_restrictions_and_field_verified_watermark_free_sheets(self):
        import base64
        from uuid import uuid4
        from app import Workspace
        from delivery_api import (
            DeliveryApiError, _write_demo_workbook,
            demo_bom_sheet, demo_defaults, demo_plan_sheet,
        )

        w = Workspace()
        plan_wb = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / 'agv_scope_plan.xlsx'
        bom_wb = Path(os.environ['LOGISTICS_TEST_DATA_ROOT']) / 'agv_scope_bom.xlsx'
        _write_demo_workbook(plan_wb, [demo_plan_sheet()])
        _write_demo_workbook(bom_wb, [demo_bom_sheet()])
        p_up = w.dispatch('library/upload', {'kind': 'plan', 'name': 'agv_scope_plan.xlsx',
                                             'content': base64.b64encode(plan_wb.read_bytes()).decode()})
        b_up = w.dispatch('library/upload', {'kind': 'bom', 'name': 'agv_scope_bom.xlsx',
                                             'content': base64.b64encode(bom_wb.read_bytes()).decode()})
        walkable = [c for c in (w.editor.layout.get('cells') or [])
                    if c.get('terrain_id') in ('T_AISLE', 'T_GROUND')]
        c0 = walkable[0] if walkable else {'col': 1, 'row': 1}
        c1 = walkable[-1] if len(walkable) > 1 else {'col': 2, 'row': 1}
        w.editor.project['layout']['annotations'] = [
            {'id': 'PT_STORE', 'kind': 'access_point', 'text': '物料库发料点', 'anchor': {'col': c0['col'], 'row': c0['row']}},
            {'id': 'PT_STN', 'kind': 'workstation', 'text': 'L-18架修线-卸货点', 'anchor': {'col': c1['col'], 'row': c1['row']}},
        ]
        map_saved = w.dispatch('maps/save', {'document_id': w.document_id})
        req = {'plan_version_id': p_up['id'], 'bom_version_id': b_up['id'], 'train_id': '29',
               'plan_sheet': p_up['sheets'][0], 'bom_sheet': b_up['sheets'][0], 'cross_train_confirmed': True, 'new_batch': True}
        pv = w.dispatch('library/preview', req)
        act = w.dispatch('library/activate', dict(req, preview_hash=pv['preview_hash']))
        ld = w.dispatch('delivery/daily/load', dict(req, slot='A', source_mode='custom', new_batch=False,
                                                    batch_id=act['batch_id'],
                                                    plan_path='dbfile:' + p_up['id'], bom_path='dbfile:' + b_up['id']))
        op5 = next(i for i in ld['catalog'] if i['source'] == 'plan' and i['row'] == 5)
        state = {
            'plan_date': '2027-06-05',
            'trains': [{
                'slot': 'A', 'train_id': '29', 'batch_id': ld['batch_id'], 'source_id': ld['source_id'],
                'maintenance_day': 1,
                'selections': [{'process_id': op5['process_id'], 'cars': [1], 'start_hour': 1, 'end_hour': 2}],
            }],
        }
        conf = w.dispatch('delivery/daily/confirm', {'state': state, 'request_id': uuid4().hex})
        state['confirmed_plan_id'] = conf['plan_id']

        p_pt, d_pt = '物料库发料点', 'L-18架修线-卸货点'
        base_ov = dict(
            demo_defaults(),
            parameter_regime='field_trial',
            scenario_kind='field_trial',
            allow_tier_estimates=True,
            pickup_id='STORE', delivery_id='STATION',
            pickup_name=p_pt, delivery_name=d_pt,
            origin_s=0, end_s=37800,
            map_binding={'map_path': map_saved['path'], 'pickup_name': p_pt, 'delivery_name': d_pt,
                         'routing_mode': 'strict_ground_aisle', 'speed_mps': 1.5},
        )
        base_ov.pop('vehicle', None)

        # 1) AGV restricted to C-tier only -> excluded from this non-C task while FORK_2T_01 remains eligible
        ov_tier_scope = dict(base_ov, vehicles=[
            {'id': 'FORK_2T_01', 'type_id': 'FORK_2T', 'capacity_kg': 2000.0, 'speed_mps': 3.0},
            {'id': 'AGV_1T_01', 'type_id': 'AGV_1T', 'capacity_kg': 1000.0, 'speed_mps': 1.5,
             'allowed_tiers': 'C', 'allowed_zones': '18道'},
        ])
        built_scope = w.dispatch('delivery/daily/build', dict(state, overlay_params=ov_tier_scope))
        self.assertTrue(built_scope['ready'])
        t0 = built_scope['snapshot']['tasks'][0]
        t_tier = built_scope['provenance']['sidecar']['tasks'][0]['tier_key']
        if t_tier.startswith('C_'):
            self.assertIn('AGV_1T_01', t0['compatible_vehicle_ids'])
        else:
            self.assertNotIn('AGV_1T_01', t0['compatible_vehicle_ids'])
            self.assertIn('FORK_2T_01', t0['compatible_vehicle_ids'])

        # 2) AGV restricted to non-matching zone ("19道") -> excluded from "L-18架修线-卸货点" task
        ov_zone_scope = dict(base_ov, vehicles=[
            {'id': 'FORK_2T_01', 'type_id': 'FORK_2T', 'capacity_kg': 2000.0, 'speed_mps': 3.0},
            {'id': 'AGV_1T_01', 'type_id': 'AGV_1T', 'capacity_kg': 1000.0, 'speed_mps': 1.5,
             'allowed_zones': '19道,20道'},
        ])
        built_z = w.dispatch('delivery/daily/build', dict(state, overlay_params=ov_zone_scope))
        self.assertEqual(built_z['snapshot']['tasks'][0]['compatible_vehicle_ids'], ['FORK_2T_01'])

        # 3) AGV matching zone ("L-18") -> included alongside FORK_2T_01
        ov_zone_ok = dict(base_ov, vehicles=[
            {'id': 'FORK_2T_01', 'type_id': 'FORK_2T', 'capacity_kg': 2000.0, 'speed_mps': 3.0},
            {'id': 'AGV_1T_01', 'type_id': 'AGV_1T', 'capacity_kg': 1000.0, 'speed_mps': 1.5,
             'allowed_zones': 'L-18'},
        ])
        built_ok = w.dispatch('delivery/daily/build', dict(state, overlay_params=ov_zone_ok))
        self.assertEqual(set(built_ok['snapshot']['tasks'][0]['compatible_vehicle_ids']), {'FORK_2T_01', 'AGV_1T_01'})

        # 4) All vehicles excluded by scope -> NO_COMPATIBLE_VEHICLE with scope explanation
        ov_blocked = dict(base_ov, vehicles=[
            {'id': 'AGV_1T_01', 'type_id': 'AGV_1T', 'capacity_kg': 1000.0, 'speed_mps': 1.5,
             'allowed_zones': '不存在的99道'},
        ])
        with self.assertRaises(DeliveryApiError) as err_scope:
            w.dispatch('delivery/daily/build', dict(state, overlay_params=ov_blocked))
        self.assertEqual(err_scope.exception.code, 'NO_COMPATIBLE_VEHICLE')
        self.assertIn('限定分级/限定区域', str(err_scope.exception))

        # 5) Transition to field_verified with per-process measured overrides in production env -> watermark-free trip sheets!
        w.delivery.local_store.set_env_mode('production')
        loaded_ft = w.dispatch('plant/load_case', {'case_id': 'delivery:' + built_ok['snapshot_id']})
        solved_ft = w.dispatch('plant/solve', {'problem_id': loaded_ft['problem_id'], 'input_hash': loaded_ft['input_hash'], 'time_limit_s': 3})
        sheets_ft = w.dispatch('plant/trip_sheets', {'run_id': solved_ft['run_id']})
        self.assertEqual(sheets_ft.get('watermark'), '[含估算项·仅供试运行核对]')

        ov_verified = dict(
            base_ov,
            parameter_regime='field_verified',
            scenario_kind='field_verified',
            allow_tier_estimates=False,
            vehicles=ov_zone_ok['vehicles'],
            candidate_deliveries={op5['name']: {'cargo_mass_kg': 92.0, 'load_s': 110.0, 'unload_s': 95.0, 'delivery_name': d_pt}},
        )
        built_fv = w.dispatch('delivery/daily/build', dict(state, overlay_params=ov_verified))
        self.assertTrue(built_fv['ready'])
        self.assertFalse(built_fv['provenance']['has_estimates'])
        loaded_fv = w.dispatch('plant/load_case', {'case_id': 'delivery:' + built_fv['snapshot_id']})
        solved_fv = w.dispatch('plant/solve', {'problem_id': loaded_fv['problem_id'], 'input_hash': loaded_fv['input_hash'], 'time_limit_s': 3})
        sheets_fv = w.dispatch('plant/trip_sheets', {'run_id': solved_fv['run_id']})
        self.assertTrue(sheets_fv['eligible'])
        self.assertEqual(sheets_fv.get('watermark') or '', '')
        w.delivery.local_store.close_all()
