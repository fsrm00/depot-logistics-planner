"""Non-author checks using the real workspace and an entirely isolated data root."""
from pathlib import Path
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import app
from daily_planning import DailyPlanningWorkspace
from delivery_api import demo_defaults
from domain import new_project
from local_data import DataError
from storage import save_project


class PortalIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='门户真实接口中文_')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / 'examples').mkdir()
        source = Path(__file__).resolve().parents[1] / 'examples' / '20米仓库.json'
        shutil.copy2(source, self.root / 'examples' / source.name)
        root_patch = patch.object(app, 'ROOT', self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        environment = patch.dict(os.environ, {'LOGISTICS_DATA_DIR': str(self.root / 'data')})
        environment.start()
        self.addCleanup(environment.stop)
        self.owner = app.Workspace()

    def test_new_unsaved_painted_map_cannot_be_replaced_without_confirmation(self):
        self.owner.dispatch('new', {'document_id': self.owner.document_id,
                                   'name': '刚新建且未保存的中文画板', 'columns': 8, 'rows': 6})
        self.owner.dispatch('command', {'document_id': self.owner.document_id, 'command': {
            'type': 'paint_terrain', 'base_revision': self.owner.editor.layout['revision'],
            'payload': {'cells': [{'col': 1, 'row': 1}], 'terrain_id': 'T_GROUND'}}})
        self.assertEqual(self.owner.path, '')
        self.assertIsNone(self.owner.saved)
        target = self.root / 'projects' / '另一个已保存图纸.json'
        save_project(new_project('另一个已保存图纸', 5, 4), target)
        before = self.owner.document_id
        with self.assertRaises(DataError) as denied:
            self.owner.portal.resume({'kind': 'map', 'id': target.name})
        self.assertEqual(denied.exception.issue['code'], 'UNSAVED_PROJECT')
        self.assertEqual(self.owner.document_id, before)
        self.assertEqual(self.owner.editor.project['name'], '刚新建且未保存的中文画板')
        resumed = self.owner.portal.resume({'kind': 'map', 'id': target.name, 'discard_confirmed': True})
        self.assertEqual(resumed['state']['project']['name'], '另一个已保存图纸')

    def test_portal_matches_persisted_plan_actuals_draft_and_snapshot(self):
        daily = DailyPlanningWorkspace(self.owner.delivery)
        loaded = [daily.load({'slot': slot, 'source_mode': 'builtin_demo', 'train_id': number})
                  for slot, number in [('A', '06'), ('B', '07')]]
        state = {'plan_date': '2026-12-11', 'trains': [],
                 'overlay_params': dict(demo_defaults(), end_s=37800, load_s=30, unload_s=30)}
        for index, item in enumerate(loaded):
            state['trains'].append({
                'slot': item['slot'], 'source_id': item['source_id'], 'train_id': item['train_id'],
                'maintenance_day': 11 + index,
                'source': {k: item[k] for k in ['source_mode', 'plan_path', 'bom_path', 'plan_sheet',
                                              'bom_sheet', 'sources', 'batch_id']},
                'selections': [{'process_id': 'plan:5', 'cars': [1], 'start_hour': 1 + index,
                                'end_hour': 4, 'delivery_name': ''}]})
        daily.dispatch('save', {'draft_name': '中文双车草稿', 'state': state})
        snapshot = daily.build(state)
        self.assertTrue(snapshot['ready'])
        confirmed = daily.dispatch('confirm', {'state': state, 'request_id': uuid4().hex})
        detail = self.owner.production_data.detail(confirmed['plan_id'])
        actual = {'plan_id': confirmed['plan_id'], 'base_version': detail['review']['version'],
                  'actual_date': state['plan_date'], 'request_id': uuid4().hex, 'reason': '独立验收：另一列车仍在作业，配送尚未完成',
                  'production': [{'assignment_id': op['assignment_id'], 'car': car,
                                  'status': 'completed' if index == 0 else 'in_progress'}
                                 for index, op in enumerate(detail['operations']) for car in op['cars']],
                  'deliveries': [{'allocation_id': line['allocation_id'], 'delivered_qty': '0',
                                  'received_qty': '0', 'status': 'pending'}
                                 for line in detail['deliveries']]}
        self.owner.production_data.review(actual, True)
        overview = self.owner.portal.overview({'date': state['plan_date']})
        self.assertEqual(overview['day']['production']['confirmed_count'], 1)
        self.assertEqual(overview['day']['actual']['production']['completed'], 1)
        self.assertEqual(overview['day']['actual']['production']['in_progress'], 1)
        self.assertEqual(overview['overall']['completed'], 1)
        self.assertTrue(all(block['status'] != 'error' for block in overview['day'].values()))
        items = self.owner.portal.recent({'domain': 'production'})['items']
        self.assertIn('中文双车草稿', [item['id'] for item in items])
        self.assertIn(confirmed['plan_id'], [item['id'] for item in items])
        self.assertIn(snapshot['snapshot_id'], [item['id'] for item in
                      self.owner.portal.recent({'domain': 'logistics'})['items']])


if __name__ == '__main__':
    unittest.main()
