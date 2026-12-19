"""Unit tests for vehicle archiving, record upload/download/delete, and dashboard endpoint."""
from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path

from persistence.local_store import DataError
from web_api import app_server


class ArchiveAndDashboardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.prev_root = app_server.os.environ.get('LOGISTICS_TEST_DATA_ROOT')
        app_server.os.environ['LOGISTICS_TEST_DATA_ROOT'] = self._tmp.name
        self.prev_env = app_server.os.environ.get('LOGISTICS_DATA_DIR')
        app_server.os.environ['LOGISTICS_DATA_DIR'] = str(Path(self._tmp.name) / 'data')
        self.ws = app_server.Workspace()

    def tearDown(self):
        try:
            self.ws.delivery.local_store.close()
        except Exception:
            pass
        if self.prev_env is None:
            app_server.os.environ.pop('LOGISTICS_DATA_DIR', None)
        else:
            app_server.os.environ['LOGISTICS_DATA_DIR'] = self.prev_env
        if self.prev_root is None:
            app_server.os.environ.pop('LOGISTICS_TEST_DATA_ROOT', None)
        else:
            app_server.os.environ['LOGISTICS_TEST_DATA_ROOT'] = self.prev_root
        self._tmp.cleanup()

    def _confirm_demo_train(self, train_id: str, plan_date: str):
        loaded = self.ws.dispatch('delivery/daily/load', {
            'slot': 'T1', 'train_id': train_id, 'source_mode': 'builtin_demo',
        })
        tasks = self.ws.dispatch('backlog/list', {'batch_id': loaded['batch_id']})['tasks']
        planned = []
        for task in tasks:
            if not task['process_id'].startswith('plan:'):
                continue
            if task['status'] == 'needs_review':
                task = self.ws.dispatch('backlog/set-scope', {
                    'task_id': task['task_id'], 'cars': [1], 'reason': '测试用例已核对适用范围',
                })['task']
            planned.append(task)
        state = {
            'plan_date': plan_date,
            'trains': [{
                'slot': 'T1', 'train_id': train_id, 'source_id': loaded['source_id'],
                'batch_id': loaded['batch_id'], 'maintenance_day': 11,
                'selections': [{
                    'process_id': task['process_id'],
                    'cars': task['available_cars'],
                    'start_hour': 1, 'end_hour': 4, 'delivery_name': '',
                } for task in planned],
                'source': {
                    'source_mode': 'builtin_demo', 'plan_path': loaded['plan_path'],
                    'bom_path': loaded['bom_path'], 'plan_sheet': loaded['plan_sheet'],
                    'bom_sheet': loaded['bom_sheet'], 'batch_id': loaded['batch_id'],
                    'sources': loaded['sources'],
                },
            }],
        }
        conf = self.ws.dispatch('delivery/daily/confirm', {
            'request_id': f'confirm-{train_id}-{plan_date}', 'state': state,
        })
        return loaded, conf

    def test_archive_lifecycle_and_record_upload_interface(self):
        loaded, conf = self._confirm_demo_train('06', '2026-12-10')
        batch_id = loaded['batch_id']

        # Pending unreviewed plan blocks archiving
        with self.assertRaises(DataError):
            self.ws.dispatch('archive/archive-batch', {'batch_id': batch_id, 'delivered_date': '2026-12-10'})

        # Confirm review so batch becomes archivable
        det = self.ws.dispatch('completion/detail', {'plan_id': conf['plan_id']})
        prod = [{'assignment_id': op['assignment_id'], 'car': c, 'status': 'completed'}
                for op in det['operations'] for c in op['cars']]
        dels = [{'allocation_id': d['allocation_id'], 'delivered_qty': d['planned_qty'],
                 'received_qty': d['planned_qty'], 'status': 'delivered'} for d in det['deliveries']]
        self.ws.dispatch('completion/confirm', {
            'plan_id': conf['plan_id'], 'base_version': 0, 'request_id': 'rev-06',
            'actual_date': '2026-12-10', 'reason': '完工交付', 'production': prod, 'deliveries': dels,
        })

        # Archive the delivered vehicle
        arch = self.ws.dispatch('archive/archive-batch', {
            'batch_id': batch_id, 'delivered_date': '2026-12-11', 'note': '06车验收合格交付',
        })
        self.assertTrue(arch['archived'])
        self.assertEqual(arch['delivered_date'], '2026-12-11')

        held = self.ws.dispatch('completion/detail', {'plan_id': conf['plan_id']})
        self.assertTrue(held['plan']['archived'])
        self.assertTrue(held['plan']['readonly_reason'])
        with self.assertRaises(DataError):
            self.ws.dispatch('completion/save', {'plan_id': conf['plan_id'], 'request_id': 'locked',
                'actual_date': '2026-12-10', 'base_version': 1, 'production': prod, 'deliveries': dels})
        with self.assertRaisesRegex(DataError, '已归档'):
            self.ws.dispatch('backlog/update-task', {'task_id': det['operations'][0]['task_id'], 'name': '误改归档工序'})
        self.assertTrue(det['deliveries'])
        with self.assertRaisesRegex(DataError, '已归档'):
            self.ws.dispatch('completion/supplement', {'requirement_id': det['deliveries'][0]['requirement_id'],
                'reason': '误改归档物料', 'delta': '1', 'request_id': 'closed-material'})
        # Archived vehicle leaves active backlog and appears in archive/list
        backlog = self.ws.dispatch('backlog/list', {})
        self.assertFalse(any(t['batch_id'] == batch_id for t in backlog['tasks']))
        listing = self.ws.dispatch('archive/list', {})
        self.assertEqual(len(listing['archived_batches']), 1)
        self.assertEqual(listing['archived_batches'][0]['batch_id'], batch_id)

        # Upload record sheet via API (using train_id resolution AND batch_id)
        sample_bytes = b'Depot Delivery Record Sheet 06-Train\nOK'
        up = self.ws.dispatch('archive/upload-record', {
            'train_id': '06',
            'title': '06车完工交付单',
            'record_type': 'delivery_sheet',
            'file_name': '06车完工交付单.txt',
            'mime_type': 'text/plain',
            'content_base64': base64.b64encode(sample_bytes).decode('ascii'),
            'notes': '三方会签完成',
        })
        rec = up['record']
        self.assertEqual(rec['batch_id'], batch_id)
        self.assertEqual(rec['train_id'], '06')
        self.assertEqual(rec['size_bytes'], len(sample_bytes))

        # Detail & download round-trip
        detail = self.ws.dispatch('archive/detail', {'batch_id': batch_id})
        self.assertEqual(len(detail['records']), 1)
        self.assertEqual(len(detail['plans']), 1)
        dl = self.ws.dispatch('archive/download-record', {'record_id': rec['id']})
        self.assertEqual(base64.b64decode(dl['content_base64']), sample_bytes)

        # Dashboard summarizes archived completed work + system today work
        today_str = app_server.PortalWorkspace(self.ws).bootstrap()['date']
        self._confirm_demo_train('07', today_str)
        dash = self.ws.dispatch('portal/dashboard', {})
        self.assertEqual(dash['project_progress'], dict(capacity=43, archived_trains=1, remaining_trains=42, percent=2.33))
        self.assertEqual(dash['completed_work']['archived_count'], 1)
        self.assertEqual(dash['completed_work']['total_records'], 1)
        self.assertEqual(dash['today_work']['date'], today_str)
        self.assertEqual(dash['today_work']['plan_count'], 1)
        self.assertIn('07', dash['today_work']['train_ids'])
        self.assertGreaterEqual(len(dash['today_work']['operations']), 1)

        # Delete record & unarchive batch
        self.ws.dispatch('archive/delete-record', {'record_id': rec['id']})
        self.assertEqual(len(self.ws.dispatch('archive/records', {'batch_id': batch_id})['records']), 0)
        unarch = self.ws.dispatch('archive/unarchive-batch', {'batch_id': batch_id, 'reason': '测试恢复'})
        self.assertTrue(unarch['unarchived'])
        self.assertEqual(self.ws.dispatch('portal/dashboard', {})['project_progress']['percent'], 0)

    def test_receipt_and_delivery_are_counted_separately(self):
        day = '2026-12-04'
        _, plan = self._confirm_demo_train('08', day)
        detail = self.ws.dispatch('completion/detail', {'plan_id': plan['plan_id']})
        deliveries = [{'allocation_id': d['allocation_id'], 'delivered_qty': d['planned_qty'],
                       'received_qty': d['planned_qty'] if i else '0', 'status': 'delivered'}
                      for i, d in enumerate(detail['deliveries'])]
        self.assertGreater(len(deliveries), 1)
        self.ws.dispatch('completion/confirm', {
            'plan_id': plan['plan_id'], 'base_version': 0, 'request_id': 'rev-08',
            'actual_date': day, 'reason': '首条待签收', 'deliveries': deliveries,
            'production': [{'assignment_id': op['assignment_id'], 'car': car, 'status': 'completed'}
                           for op in detail['operations'] for car in op['cars']],
        })
        totals = self.ws.dispatch('portal/dashboard', {'date': day})['today_work']['deliveries']
        self.assertEqual(totals['delivered'], len(deliveries))
        self.assertEqual(totals['received'], len(deliveries) - 1)

    def test_progress_counts_distinct_archived_trains_before_paging(self):
        from services.portal_service import project_progress
        batches = [{'train_id': i} for i in range(1, 44)] + [{'train_id': '06'}, {'train_id': '06车'}]
        self.assertEqual(project_progress(batches), dict(capacity=43, archived_trains=43, remaining_trains=0, percent=100))
        self.assertEqual(project_progress(batches[:-3])['percent'], 97.67)
        partial = [{'train_id': '06'}, {'train_id': '07'}, {'train_id': '06车'}]
        self.assertEqual(project_progress(partial), dict(capacity=43, archived_trains=2, remaining_trains=41, percent=4.65))

    def test_existing_v2_db_auto_creates_archive_records_table(self):
        import sqlite3
        from persistence.local_store import LocalStore
        # Simulate an older v2 database that existed before archive_records was added
        db_path = self.ws.delivery.local_store.path
        data_dir = self.ws.delivery.local_store.directory
        self.ws.delivery.local_store.close_all()
        con = sqlite3.connect(db_path)
        try:
            con.execute('DROP TABLE IF EXISTS archive_records')
            con.commit()
        finally:
            con.close()
        reopened = LocalStore(app_server.ROOT, directory=data_dir)
        try:
            with reopened.connection() as rcon:
                exists = rcon.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_records'"
                ).fetchone()
            self.assertIsNotNone(exists)
        finally:
            reopened.close_all()


if __name__ == '__main__':
    unittest.main()
