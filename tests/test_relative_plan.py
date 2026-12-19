"""Generic maintenance calendars, including DB round trips and shared workbooks."""
import base64
from datetime import date, timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from delivery_input.plan_parser import parse_plan
from persistence.local_store import DataError
from services.delivery_demo import _write_demo_workbook, demo_bom_sheet, demo_plan_sheet
from web_api.app_server import Workspace


class RelativePlanTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix='通用计划_')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, LOGISTICS_TEST_DATA_ROOT=str(self.root / '隔离库'),
                         LOGISTICS_ISOLATED_TEST='1')
        env.start()
        self.addCleanup(env.stop)
        self.ws = self.open_workspace()

    def open_workspace(self):
        ws = Workspace()
        self.addCleanup(ws.delivery.local_store.close_all)
        return ws

    def upload(self, plan):
        def send(kind, name, sheet):
            path = _write_demo_workbook(self.root / name, [sheet])
            return self.ws.dispatch('library/upload', dict(
                kind=kind, name=name, content=base64.b64encode(path.read_bytes()).decode('ascii')))

        p = send('plan', '通用检修计划.xlsx', plan)
        b = send('bom', '物料表.xlsx', demo_bom_sheet())
        return dict(plan_version_id=p['id'], plan_sheet=p['sheets'][0],
                    train_id=p['sheets'][0].removesuffix('车'),
                    bom_version_id=b['id'], bom_sheet=b['sheets'][0])

    def activate(self, request):
        preview = self.ws.dispatch('library/preview', request)
        return self.ws.dispatch('library/activate', dict(request, preview_hash=preview['preview_hash']))

    def test_compact_day_columns_accept_missing_header_rows_and_preserve_first_process(self):
        plan = dict(name='06车', cells={
            'B1': '工序名称', 'G1': 1, 'H1': '第3日', 'I1': 'D5',
            'B2': '蓄电池检修', 'G2': '6-1', 'H2': '6-6', 'B3': '贯通道检修', 'I3': '6-2',
        }, merges=[])
        req = dict(self.upload(plan), plan_start_date='2028-02-27')
        out = self.activate(req)
        self.assertEqual(['2028-02-27', '2028-02-29', '2028-03-02'], [d['date_iso'] for d in out['days']])
        tasks = {t['process_id']: t for t in self.ws.production_data.backlog({})['tasks']}
        self.assertEqual('2028-02-29', tasks['plan:2']['planned_end_date'])
        self.assertEqual([1, 6], tasks['plan:2']['cars'])
        self.assertEqual(5, tasks['plan:3']['planned_end_day'])

    def test_omitted_date_row_keeps_slot_labels_and_merged_day_slices(self):
        plan = dict(name='06车', cells={
            'G1': '第1天', 'O1': '第2天', 'G2': 1, 'H2': 2, 'N2': 8, 'O2': 1,
            'B3': '蓄电池检修', 'C3': '电气班组', 'N3': '6-1',
        }, merges=['G1:N1', 'O1:V1', 'N3:O3'])
        path = _write_demo_workbook(self.root / '无日期行.xlsx', [plan])
        sheet = parse_plan(path)['sheets'][0]
        self.assertEqual('empty', sheet.day_blocks[0].date_kind)
        self.assertEqual('8', sheet.day_blocks[0].slots[-1])
        self.assertEqual(3, sheet.processes[0].row)
        req = dict(self.upload(plan), plan_start_date='2026-12-31')
        out = self.activate(req)
        self.assertEqual(['2026-12-31', '2027-01-01'], [
            s['date_iso'] for s in out['catalog'][0]['schedule'][0]['daily_slices']])

    def test_unknown_then_bound_then_rebased_keeps_tasks_and_confirmed_cars(self):
        plan = demo_plan_sheet()
        plan['cells'] = {k: v for k, v in plan['cells'].items() if not k.endswith('2')}
        req = self.upload(plan)
        out = self.activate(req)
        task_id = out['catalog'][0]['task_id']
        get_task = lambda: self.ws.production_data.task(task_id)['task']
        self.assertIsNone(get_task()['planned_end_date'])
        self.assertFalse(get_task()['is_overdue'])
        self.assertTrue(get_task()['missing_plan_end'])
        bound = self.ws.dispatch('library/list', {})['bindings'][0]
        loaded = self.ws.dispatch('delivery/daily/load', dict(bound, slot='A'))
        self.ws.dispatch('delivery/daily/confirm', {
            'request_id': '通用日历-确认',
            'state': dict(plan_date=date.today().isoformat(), trains=[
                dict(slot='A', train_id=req['train_id'], source_id=loaded['source_id'], batch_id=out['batch_id'],
                     maintenance_day=11, selections=[dict(process_id='plan:5', cars=[1], start_hour=1, end_hour=4)])])})
        anchor = date.today() - timedelta(days=15)
        req.update(batch_id=out['batch_id'], plan_start_date=anchor.isoformat())
        updated = self.activate(req)
        self.assertNotEqual(updated['source_id'], out['source_id'])
        self.assertEqual(updated['source_id'], self.activate(req)['source_id'])
        self.assertEqual(task_id, updated['catalog'][0]['task_id'])
        self.assertEqual([1], get_task()['scheduled_cars'])
        self.assertEqual(4, get_task()['overdue_days'])
        self.assertEqual(12, get_task()['planned_end_day'])
        self.ws.delivery.local_store.close_all()
        self.ws = self.open_workspace()
        current = self.ws.dispatch('library/list', {})['bindings'][0]
        self.assertEqual(anchor.isoformat(), current['plan_start_date'])
        loaded = self.ws.dispatch('delivery/daily/load', dict(current, slot='A', plan_start_date='2099-01-01'))
        self.assertEqual(get_task()['planned_end_date'], loaded['days'][-1]['date_iso'])
        self.assertEqual(4, get_task()['overdue_days'])
        self.activate(dict(req, plan_start_date=date.today().isoformat()))
        self.assertFalse(get_task()['is_overdue'])
        self.assertEqual([1], get_task()['scheduled_cars'])
        self.activate(dict(req, plan_start_date=''))
        self.assertIsNone(get_task()['planned_end_date'])

    def test_explicit_dates_win_without_override_and_never_leak_across_trains(self):
        req = dict(self.upload(demo_plan_sheet()), plan_start_date='2026-12-01')
        a = self.activate(req)
        b = self.activate(dict(req, train_id='08', cross_train_confirmed=True, rebase_plan=True))
        self.assertEqual('2026-10-27', a['days'][-1]['date_iso'])
        self.assertEqual('2026-10-27', b['days'][-1]['original_date_iso'])
        self.assertEqual('2026-12-12', b['days'][-1]['date_iso'])
        loaded = self.ws.dispatch('delivery/daily/load', dict(a, slot='A'))
        self.assertEqual('2026-10-27', loaded['days'][-1]['date_iso'])
        self.assertEqual('2026-12-01', loaded['days'][0]['date_iso'])
        preview = self.ws.dispatch('library/preview', req)
        with self.assertRaisesRegex(DataError, '重新预览'):
            self.ws.dispatch('library/activate', dict(req, rebase_plan=True, preview_hash=preview['preview_hash']))

    def test_duplicate_labels_are_reported_and_use_order_only_when_requested(self):
        plan = demo_plan_sheet()
        plan['cells']['O1'] = '第1天'
        req = self.upload(plan)
        for invalid in ('', '2026-02-30', '9999-12-31'):
            with self.assertRaises(DataError):
                self.ws.dispatch('library/preview', dict(req, rebase_plan=True, plan_start_date=invalid))
        result = self.activate(dict(req, rebase_plan=True, plan_start_date='2026-12-01'))
        self.assertTrue(result['day_number_fallback'])
        self.assertEqual('2026-12-02', result['days'][1]['date_iso'])

