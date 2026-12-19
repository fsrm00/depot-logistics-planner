"""End-to-end tests for delete & edit/adjust capabilities across all modules."""
from __future__ import annotations

import base64
import os
import tempfile
import unittest
from pathlib import Path

from core.domain_model import LayoutError
from persistence.local_store import DataError
from services.delivery_demo import _write_demo_workbook, demo_bom_sheet, demo_plan_sheet
from services.plant_workspace_service import PlantProblemError
from web_api.app_server import Workspace


class CrudManageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name) / 'data'
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._old_data_dir = os.environ.get('LOGISTICS_DATA_DIR')
        os.environ['LOGISTICS_DATA_DIR'] = str(self.data_dir)
        self.ws = Workspace()
        self.plan_xlsx = Path(self.tmp.name) / 'demo_plan.xlsx'
        self.bom_xlsx = Path(self.tmp.name) / 'demo_bom.xlsx'
        _write_demo_workbook(self.plan_xlsx, [demo_plan_sheet()])
        _write_demo_workbook(self.bom_xlsx, [demo_bom_sheet()])

    def tearDown(self):
        try:
            self.ws.delivery.local_store.close_all()
        finally:
            if self._old_data_dir is None:
                os.environ.pop('LOGISTICS_DATA_DIR', None)
            else:
                os.environ['LOGISTICS_DATA_DIR'] = self._old_data_dir
            self.tmp.cleanup()

    def _upload(self, kind: str, path: Path) -> dict:
        raw = base64.b64encode(path.read_bytes()).decode('ascii')
        return self.ws.dispatch('library/upload', {'kind': kind, 'name': path.name, 'content': raw})

    def _activate_train(self, train_id: str = '06') -> tuple[dict, dict, dict]:
        plan_item = self._upload('plan', self.plan_xlsx)
        bom_item = self._upload('bom', self.bom_xlsx)
        req = {
            'train_id': train_id,
            'plan_version_id': plan_item['id'],
            'plan_sheet': plan_item['sheets'][0],
            'bom_version_id': bom_item['id'],
            'bom_sheet': bom_item['sheets'][0],
            'cross_train_confirmed': True,
        }
        preview = self.ws.dispatch('library/preview', req)
        activated = self.ws.dispatch('library/activate', dict(req, preview_hash=preview['preview_hash']))
        return plan_item, bom_item, activated

    def test_library_workbook_and_binding_rename_close_restore_delete(self):
        plan_item, bom_item, activated = self._activate_train('06')
        batch_id = activated['batch_id']

        # Rename workbook
        renamed = self.ws.dispatch('library/rename', {
            'kind': 'plan', 'id': plan_item['id'], 'name': '06车正式架修计划',
        })
        self.assertEqual(renamed['name'], '06车正式架修计划.xlsx')

        # Deleting a workbook in use must be blocked
        with self.assertRaises(DataError) as ctx:
            self.ws.dispatch('library/delete', {'kind': 'plan', 'id': plan_item['id']})
        self.assertEqual(ctx.exception.issue['code'], 'WORKBOOK_IN_USE')

        # Rename batch
        batch_renamed = self.ws.dispatch('library/rename-batch', {
            'batch_id': batch_id, 'label': '06车2026年12月架修批次',
        })
        self.assertEqual(batch_renamed['label'], '06车2026年12月架修批次')
        listed = self.ws.dispatch('library/list', {})
        self.assertEqual(listed['bindings'][0]['batch_label'], '06车2026年12月架修批次')
        self.assertEqual(listed['bindings'][0]['plan_count'], 0)

        # Close and restore batch
        self.ws.dispatch('library/delete-binding', {'batch_id': batch_id, 'mode': 'close'})
        listed = self.ws.dispatch('library/list', {})
        self.assertEqual(len(listed['bindings']), 0)
        self.assertEqual(len(listed['closed_bindings']), 1)

        self.ws.dispatch('library/restore-batch', {'batch_id': batch_id})
        listed = self.ws.dispatch('library/list', {})
        self.assertEqual(len(listed['bindings']), 1)
        self.assertEqual(len(listed['closed_bindings']), 0)

        # Delete empty binding & batch, then delete workbooks
        self.ws.dispatch('library/delete-binding', {'batch_id': batch_id, 'mode': 'delete'})
        listed = self.ws.dispatch('library/list', {})
        self.assertEqual(len(listed['bindings']), 0)

        self.ws.dispatch('library/delete', {'kind': 'plan', 'id': plan_item['id']})
        self.ws.dispatch('library/delete', {'kind': 'bom', 'id': bom_item['id']})
        listed = self.ws.dispatch('library/list', {})
        self.assertEqual(len(listed['files']), 0)

    def test_parameters_update_and_delete_and_map_rename_delete(self):
        # Save map
        saved_map = self.ws.dispatch('maps/save', {})
        map_id = saved_map['id']
        renamed_map = self.ws.dispatch('maps/rename', {'id': map_id, 'name': '示范车间测试地图'})
        self.assertEqual(renamed_map['name'], '示范车间测试地图')

        # Save parameter template referencing the map
        overlay = {
            'scenario_kind': 'synthetic',
            'parameter_regime': 'synthetic',
            'origin_s': 0,
            'end_s': 7200,
            'map_binding': {'map_path': 'dbmap:' + map_id, 'routing_mode': 'planned_roads', 'speed_mps': 1.5},
        }
        solver = {'engine': 'ortools_cpsat', 'time_limit_s': 10, 'num_workers': 4, 'use_greedy_hint': True}
        param = self.ws.dispatch('parameters/save', {'name': '初始模板', 'overlay_params': overlay, 'solver': solver})

        # Deleting a map referenced by an active parameter template is blocked
        with self.assertRaises(LayoutError) as ctx:
            self.ws.dispatch('maps/delete', {'id': map_id})
        self.assertEqual(ctx.exception.issue['code'], 'MAP_IN_USE')

        # In-place update parameter template (same id, new name & cleared map_binding)
        overlay2 = dict(overlay, map_binding={})
        updated = self.ws.dispatch('parameters/update', {
            'id': param['id'], 'name': '已调整模板', 'overlay_params': overlay2, 'solver': solver,
        })
        self.assertEqual(updated['id'], param['id'])
        self.assertEqual(updated['name'], '已调整模板')
        self.assertEqual(len(self.ws.dispatch('parameters/list', {})['items']), 1)

        # Now map is no longer referenced, so deleting it succeeds
        self.ws.dispatch('maps/delete', {'id': map_id})
        self.assertEqual(self.ws.dispatch('maps/list', {})['maps'], [])

        # Delete parameter template
        self.ws.dispatch('parameters/delete', {'id': param['id']})
        self.assertEqual(self.ws.dispatch('parameters/list', {})['items'], [])

    def test_backlog_draft_plan_snapshot_backup_and_runs_crud(self):
        _plan_item, _bom_item, activated = self._activate_train('06')
        batch_id = activated['batch_id']

        # Backlog update & retire
        tasks = self.ws.dispatch('backlog/list', {})['tasks']
        self.assertGreaterEqual(len(tasks), 1)
        t0 = tasks[0]
        upd_task = self.ws.dispatch('backlog/update-task', {
            'task_id': t0['task_id'],
            'name': t0['name'] + '（已调整）',
            'owner': '张工',
            'tech': '李技',
            'region': 'A区',
        })['task']
        self.assertIn('（已调整）', upd_task['name'])

        # Confirm a daily plan & build a snapshot
        loaded = self.ws.dispatch('delivery/daily/load', {
            'slot': 'T1', 'train_id': '06', 'source_mode': 'custom',
            'plan_path': 'dbfile:' + _plan_item['id'], 'plan_sheet': _plan_item['sheets'][0],
            'bom_path': 'dbfile:' + _bom_item['id'], 'bom_sheet': _bom_item['sheets'][0],
            'batch_id': batch_id,
        })
        first_proc = next(p for p in loaded['catalog'] if p.get('available_cars'))
        state = {
            'plan_date': '2026-12-14',
            'trains': [{
                'slot': 'T1',
                'train_id': '06',
                'batch_id': batch_id,
                'source_id': loaded['source_id'],
                'source': {
                    'source_mode': 'custom',
                    'plan_path': 'dbfile:' + _plan_item['id'],
                    'plan_sheet': _plan_item['sheets'][0],
                    'bom_path': 'dbfile:' + _bom_item['id'],
                    'bom_sheet': _bom_item['sheets'][0],
                    'batch_id': batch_id,
                    'sources': loaded['sources'],
                },
                'selections': [{
                    'process_id': first_proc['process_id'],
                    'cars': first_proc['available_cars'][:1],
                    'start_hour': 1,
                    'end_hour': 2,
                }],
            }],
        }

        # Draft save, rename, delete
        self.ws.dispatch('delivery/daily/save', {'draft_name': '测试草稿A', 'state': state})
        self.ws.dispatch('delivery/daily/rename-draft', {'draft_name': '测试草稿A', 'new_name': '测试草稿B'})
        draft_names = [d['draft_name'] for d in self.ws.dispatch('delivery/presets', {})['drafts']]
        self.assertIn('测试草稿B', draft_names)
        self.assertNotIn('测试草稿A', draft_names)
        self.ws.dispatch('delivery/daily/delete-draft', {'draft_name': '测试草稿B'})
        draft_names = [d['draft_name'] for d in self.ws.dispatch('delivery/presets', {})['drafts']]
        self.assertNotIn('测试草稿B', draft_names)

        # Confirm plan -> cannot hard-delete batch while plan exists
        confirmed = self.ws.dispatch('delivery/daily/confirm', {'request_id': 'req-crud-1', 'state': state})
        plan_id = confirmed['plan_id']
        with self.assertRaises(DataError) as ctx:
            self.ws.dispatch('library/delete-binding', {'batch_id': batch_id, 'mode': 'delete'})
        self.assertEqual(ctx.exception.issue['code'], 'BATCH_HAS_PLANS')

        # Update plan date & label
        upd_plan = self.ws.dispatch('completion/update-plan', {
            'plan_id': plan_id, 'revision': confirmed['revision'],
            'plan_date': '2026-12-15', 'label': '06车周二早班调整版',
        })
        self.assertEqual(upd_plan['plan']['plan_date'], '2026-12-15')
        self.assertEqual(upd_plan['plan']['display_name'], '06车周二早班调整版')

        # Build snapshot -> rename & delete via plant/rename_case & plant/delete_case
        snap_res = self.ws.dispatch('delivery/daily/build', dict(
            state,
            plan_date='2026-12-15',
            confirmed_plan_id=plan_id,
            overlay_params=self.ws.dispatch('delivery/presets', {})['defaults']['synthetic_overlay'],
        ))
        self.assertTrue(snap_res.get('ready'))
        case_id = 'delivery:' + snap_res['snapshot_id']
        self.ws.dispatch('plant/rename_case', {'case_id': case_id, 'label': '早班配送快照V1'})
        cases = self.ws.dispatch('plant/cases', {})['cases']
        self.assertTrue(any(c['case_id'] == case_id and c['label'] == '早班配送快照V1' for c in cases))
        self.ws.dispatch('plant/delete_case', {'case_id': case_id})
        cases = self.ws.dispatch('plant/cases', {})['cases']
        self.assertFalse(any(c['case_id'] == case_id for c in cases))

        # Builtin case cannot be deleted
        with self.assertRaises(PlantProblemError):
            self.ws.dispatch('plant/delete_case', {'case_id': 'builtin:L1-T01'})

        # Delete plan -> releases batch so empty batch can now be deleted, and retire unassigned task
        self.ws.dispatch('completion/delete-plan', {'plan_id': plan_id, 'reason': '清理测试计划'})
        self.assertEqual(self.ws.dispatch('completion/plans', {})['plans'], [])
        if len(tasks) > 1:
            self.ws.dispatch('backlog/delete-task', {'task_id': tasks[1]['task_id'], 'reason': '不再需要'})
            remaining_ids = {t['task_id'] for t in self.ws.dispatch('backlog/list', {})['tasks']}
            self.assertNotIn(tasks[1]['task_id'], remaining_ids)

        # Backup rename & delete
        bk = self.ws.dispatch('data/backup', {})
        ren_bk = self.ws.dispatch('data/rename-backup', {'name': bk['name'], 'new_name': '测试基线备份'})
        self.assertEqual(ren_bk['name'], '测试基线备份.zip')
        self.ws.dispatch('data/delete-backup', {'name': '测试基线备份.zip'})
        bk_names = [b['name'] for b in self.ws.dispatch('data/status', {})['backups']]
        self.assertNotIn('测试基线备份.zip', bk_names)

        # Runs delete & clear
        store = self.ws.delivery.local_store
        store.put_document('runs', 'run-finished-1', {'id': 'run-finished-1', 'kind': 'plant', 'status': 'optimal', 'created_at': '2026-12-14T00:00:00Z'})
        store.put_document('runs', 'run-finished-2', {'id': 'run-finished-2', 'kind': 'plant', 'status': 'failed', 'created_at': '2026-12-14T00:01:00Z'})
        self.ws.dispatch('runs/delete', {'id': 'run-finished-1'})
        self.assertEqual([r['id'] for r in self.ws.dispatch('runs/list', {})['items']], ['run-finished-2'])
        cleared = self.ws.dispatch('runs/clear', {})
        self.assertEqual(cleared['removed'], 1)
        self.assertEqual(self.ws.dispatch('runs/list', {})['items'], [])


if __name__ == '__main__':
    unittest.main()
