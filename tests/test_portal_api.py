"""Author tests for the three-domain portal read model."""
import json
import tempfile
import unittest
from pathlib import Path

from commands import Editor
from domain import new_project
from local_data import DataError, LocalStore
from map_library import save_map
from portal_api import PortalWorkspace
from storage import fingerprint


class FakeDelivery:
    def __init__(self, root, drafts=None):
        self.root = Path(root)
        # Use the same default resolution as resolve_map_path/LocalStore(root)
        # so dbmap ids written by save_map are visible to resume.
        self._store = LocalStore(self.root)
        self.drafts = list(drafts or [])

    @property
    def local_store(self):
        return self._store

    def _list_drafts(self):
        return [dict(item) for item in self.drafts]


class FakeProduction:
    def __init__(self, plans=None, calendar_days=None, batches=None, fail_overall=False):
        self._plans = list(plans or [])
        self._calendar = list(calendar_days or [])
        self._batches = list(batches or [])
        self.fail_overall = fail_overall

    def vehicle_progress(self, data):
        if self.fail_overall:
            raise RuntimeError('进度索引不可用')
        return {'rows': [], 'basis': '测试口径'}

    def plans(self):
        return {'plans': [dict(item) for item in self._plans]}

    def calendar(self, data):
        return {'month': str(data.get('month')), 'days': [dict(item) for item in self._calendar]}

    def batches(self):
        return {'batches': [dict(item) for item in self._batches]}


class Owner:
    def __init__(self, root, delivery=None, production=None):
        self.delivery = delivery or FakeDelivery(root)
        self.production_data = production or FakeProduction()
        self.editor = Editor(new_project('当前画板', 4, 3))
        self.saved = None
        self.path = ''
        self.document_id = 'doc-current'
        self.cad_workbench = None

    def state(self):
        return {'project': self.editor.project, 'path': self.path,
                'document_id': self.document_id, 'dirty': fingerprint(self.editor.project) != self.saved}


class PortalTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / 'projects' / 'cad-workbench' / 'abc').mkdir(parents=True)
        (self.root / 'projects' / 'delivery_drafts').mkdir(parents=True, exist_ok=True)
        (self.root / 'outputs' / 'plant_cases' / 'saved_replays').mkdir(parents=True)
        (self.root / 'projects' / 'cad-workbench' / 'abc' / '处理项目-r1-aaaa.json').write_text(
            json.dumps({'format': 'CadWorkbench'}), encoding='utf-8')
        (self.root / 'outputs' / 'plant_cases' / 'saved_replays' / '演示_回放.bundle.json').write_text(
            json.dumps({'label': '演示回放'}), encoding='utf-8')

    def tearDown(self):
        self._tmp.cleanup()

    def owner(self, **kwargs):
        return Owner(self.root, **kwargs)

    def test_overview_empty_state_never_invents_completion(self):
        owner = self.owner()
        save_map(owner.delivery.local_store, new_project('测试图', 4, 3))
        portal = PortalWorkspace(owner)
        result = portal.overview({'date': '2026-12-11'})
        self.assertEqual(result['date'], '2026-12-11')
        self.assertEqual(result['overall']['status'], 'empty')
        self.assertIsNone(result['overall']['percent'])
        self.assertEqual(result['day']['actual']['status'], 'empty')
        self.assertIn('不代表全部未完成', result['day']['actual']['message'])
        self.assertEqual(result['domains']['foundation']['status'], 'ok')
        self.assertEqual(result['domains']['foundation']['maps'], 1)
        self.assertEqual(result['domains']['foundation']['cad_progress'], 1)

    def test_overall_error_is_isolated_from_other_blocks(self):
        portal = PortalWorkspace(self.owner(production=FakeProduction(fail_overall=True)))
        result = portal.overview({'date': '2026-12-11'})
        self.assertEqual(result['overall']['status'], 'error')
        self.assertIn('进度索引不可用', result['overall']['message'])
        self.assertNotEqual(result['day']['actual']['status'], 'error')
        self.assertNotEqual(result['domains']['foundation']['status'], 'error')

    def test_overview_calendar_and_plans_for_selected_date(self):
        plans = [{'plan_id': 'p1', 'plan_date': '2026-12-10', 'revision': 2, 'status': 'confirmed',
                  'train_ids': ['06'], 'display_name': '2026-12-10 · 01车', 'created_at': '2026-12-09T10:00:00+00:00'}]
        day = {'date': '2026-12-10',
               'production': {'not_started': 0, 'in_progress': 1, 'blocked': 0, 'completed': 2},
               'deliveries': {'pending': 1, 'in_transit': 0, 'delivered': 3, 'failed': 0},
               'operations': 2, 'completed_operations': 1, 'plans': [],
               'train_ids': ['06']}
        portal = PortalWorkspace(self.owner(production=FakeProduction(plans=plans, calendar_days=[day])))
        result = portal.overview({'date': '2026-12-10'})
        self.assertEqual(result['day']['production']['count'], 1)
        self.assertEqual(result['day']['production']['confirmed_count'], 1)
        self.assertEqual(result['day']['actual']['status'], 'ok')
        self.assertEqual(result['day']['actual']['production']['completed'], 2)
        self.assertTrue(result['day']['production']['items'][0]['review_url'].startswith('/completion-review?plan_id=p1'))

    def test_recent_scans_persisted_objects_and_filters_domain(self):
        drafts = [
            {'draft_name': '资料核对草稿', 'saved_at': '2026-12-10T10:00:00+00:00', 'readable': True,
             'draft_kind': None, 'plan_date': None},
            {'draft_name': '当日草稿', 'saved_at': '2026-12-11T10:00:00+00:00', 'readable': True,
             'draft_kind': 'daily_two_train_v1', 'plan_date': '2026-12-11'},
        ]
        plans = [{'plan_id': 'p1', 'plan_date': '2026-12-11', 'revision': 1, 'status': 'reviewed',
                  'train_ids': ['06'], 'display_name': '2026-12-11 · 01车', 'created_at': '2026-12-11T02:00:00+00:00'}]
        owner = self.owner(delivery=FakeDelivery(self.root, drafts=drafts),
                           production=FakeProduction(plans=plans))
        save_map(owner.delivery.local_store, new_project('测试图', 4, 3))
        owner.delivery.local_store.put_document('legacy_replays','演示回放.bundle.json',{'label':'演示'})
        owner.delivery.local_store.put_document(
            'delivery_snapshots', 'snap-1',
            {'snapshot': {'tasks': [{}, {}]}, 'scenario_kind': 'synthetic',
             'provenance': {'plan_sheet': '01车', 'days': [11]}})
        portal = PortalWorkspace(owner)

        foundation = portal.recent({'domain': 'foundation', 'limit': 5})
        kinds = {item['kind'] for item in foundation['items']}
        self.assertIn('map', kinds)
        self.assertIn('cad', kinds)
        self.assertIn('delivery_draft', kinds)
        self.assertNotIn('delivery_snapshot', kinds)
        for item in foundation['items']:
            self.assertTrue(item['resume'].startswith('/'))
            self.assertEqual(item['domain'], 'foundation')

        production = portal.recent({'domain': 'production', 'limit': 5})
        kinds = {item['kind'] for item in production['items']}
        self.assertIn('plan', kinds)
        self.assertIn('daily_draft', kinds)

        logistics = portal.recent({'domain': 'logistics', 'limit': 5})
        kinds = {item['kind'] for item in logistics['items']}
        self.assertIn('delivery_snapshot', kinds)
        self.assertIn('saved_replay', kinds)
        self.assertIn('delivery_draft', kinds)
        self.assertTrue(all(item['domain'] == 'logistics' for item in logistics['items']))
        draft = next(item for item in logistics['items'] if item['kind'] == 'delivery_draft')
        self.assertIn('domain=logistics', draft['resume'])
        snapshot = next(item for item in logistics['items'] if item['kind'] == 'delivery_snapshot')
        self.assertIn('01车', snapshot['title'])
        self.assertIn('（合成）', snapshot['status'])
        self.assertTrue(snapshot['resume'].startswith('/plant-viewer?delivery_snapshot='))

    def test_recent_limit_is_capped_home_and_domain(self):
        portal = PortalWorkspace(self.owner())
        self.assertEqual(portal.recent({'limit': 999})['limit'], 10)
        self.assertEqual(portal.recent({'domain': 'foundation', 'limit': 999})['limit'], 5)

    def test_recent_missing_snapshot_artifact_is_a_warning_not_a_total_failure(self):
        owner = self.owner()
        owner.delivery.local_store.put_document(
            'delivery_snapshots', 'broken',
            {'snapshot': {'tasks': []}, 'provenance': {'plan_sheet': 'x'}})
        # Remove the immutable content while keeping the index row.
        with owner.delivery.local_store.write() as con:
            row = con.execute("SELECT hash FROM documents WHERE id='broken'").fetchone()
            con.execute('DELETE FROM objects WHERE hash=?', (row[0],))
        portal = PortalWorkspace(owner)
        result = portal.recent({'domain': 'logistics', 'limit': 5})
        snapshot = next(item for item in result['items'] if item['kind'] == 'delivery_snapshot')
        self.assertIn('摘要不可读', snapshot['status'])

    def test_recent_rejects_unknown_domain(self):
        portal = PortalWorkspace(self.owner())
        with self.assertRaises(DataError) as raised:
            portal.recent({'domain': 'unknown'})
        self.assertEqual(raised.exception.issue['code'], 'DATA_INVALID')

    def test_map_resume_uses_map_library_and_guards_unsaved_work(self):
        owner = self.owner()
        entry = save_map(owner.delivery.local_store, new_project('可恢复图纸', 5, 4))
        map_id = 'dbmap:' + entry['id']
        owner.path = str(self.root / 'projects' / '旧图纸.json')
        owner.saved = fingerprint(owner.editor.project)
        portal = PortalWorkspace(owner)

        # No unsaved edits: reopening proceeds and replaces the current editor.
        result = portal.resume({'kind': 'map', 'id': map_id})
        self.assertEqual(result['state']['project']['name'], '可恢复图纸')
        self.assertEqual(result['path'], map_id)

        # Unsaved edits must require an explicit discard confirmation.
        owner.editor.project['name'] = '有未保存改动'
        with self.assertRaises(DataError) as raised:
            portal.resume({'kind': 'map', 'id': map_id})
        self.assertEqual(raised.exception.issue['code'], 'UNSAVED_PROJECT')
        self.assertEqual(raised.exception.status, 409)

        confirmed = portal.resume({'kind': 'map', 'id': map_id, 'discard_confirmed': True})
        self.assertEqual(confirmed['state']['project']['name'], '可恢复图纸')

    def test_resume_guards_new_unsaved_painted_canvas(self):
        owner = self.owner()
        entry = save_map(owner.delivery.local_store, new_project('可恢复图纸', 5, 4))
        # New project: path empty and saved is None.  Painting must still be
        # recognised as unsaved work because layout.revision advances.
        painted = owner.editor.apply_command(dict(
            command_id='test-paint', type='paint_terrain', base_revision=0,
            payload=dict(cells=[{'col': 0, 'row': 0}], terrain_id='T_WALL')))
        self.assertFalse(painted['issues'])
        self.assertGreater(owner.editor.project['layout']['revision'], 0)
        portal = PortalWorkspace(owner)
        with self.assertRaises(DataError) as raised:
            portal.resume({'kind': 'map', 'id': 'dbmap:' + entry['id']})
        self.assertEqual(raised.exception.issue['code'], 'UNSAVED_PROJECT')
        confirmed = portal.resume({'kind': 'map', 'id': 'dbmap:' + entry['id'], 'discard_confirmed': True})
        self.assertEqual(confirmed['state']['project']['name'], '可恢复图纸')

    def test_resume_rejects_legacy_path_and_missing_map(self):
        portal = PortalWorkspace(self.owner())
        with self.assertRaises(DataError) as raised:
            portal.resume({'kind': 'map', 'id': '../outside.json'})
        self.assertEqual(raised.exception.issue['code'], 'REOPEN_NOT_FOUND')
        with self.assertRaises(DataError) as missing:
            portal.resume({'kind': 'map', 'id': 'dbmap:不存在'})
        self.assertEqual(missing.exception.issue['code'], 'REOPEN_NOT_FOUND')

    def test_map_scan_lists_map_library_versions_only(self):
        owner = self.owner()
        first = save_map(owner.delivery.local_store, new_project('测试图', 4, 3))
        second = save_map(owner.delivery.local_store, new_project('另一张图', 5, 3))
        portal = PortalWorkspace(owner)
        titles = [item['title'] for item in portal._maps()]
        self.assertIn('测试图', titles)
        self.assertIn('另一张图', titles)
        self.assertEqual({item['id'] for item in portal._maps()},
                         {'dbmap:' + first['id'], 'dbmap:' + second['id']})


if __name__ == '__main__':
    unittest.main()
