"""Business file integrity and version/reference checks, no optimizer claims."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from business import (BusinessWorkspace, ScenarioError, capabilities, content_hash, layout_reference,
                      parse_scenario, save_scenario, validate_scenario)
from storage import load_project
from tools.business_example import example


class BusinessTests(unittest.TestCase):
    def setUp(self):
        self.project, self.scenario = example()
        self.temporary = tempfile.TemporaryDirectory(prefix='业务中文测试_')
        self.addCleanup(self.temporary.cleanup)
        self.workspace = BusinessWorkspace(self.project, Path(self.temporary.name))
        self.workspace.scenario = deepcopy(self.scenario)

    def request(self, route, **payload):
        if route == 'state':
            return self.workspace.dispatch(route, payload, self.project, 'layout-doc')
        data = dict(document_id=self.workspace.document_id, layout_document_id='layout-doc')
        if route in ('new', 'upsert', 'delete', 'save', 'open', 'rebind'):
            data['base_revision'] = self.workspace.scenario['revision']
        data.update(payload)
        return self.workspace.dispatch(route, data, self.project, 'layout-doc')

    def errors(self, candidate):
        return [issue for issue in validate_scenario(candidate, self.project) if issue['severity'] == 'error']

    def test_example_and_old_layout_are_valid(self):
        self.assertEqual([], self.errors(self.scenario))
        self.assertEqual(self.project, load_project(json.dumps(self.project)))
        self.assertEqual(2, sum(item['type_id'] == 'type-location' for item in self.scenario['objects']))
        self.assertFalse(capabilities()['implemented'])

    def test_layout_hash_scope_and_sorting(self):
        original = layout_reference(self.project)
        changed = deepcopy(self.project)
        changed['name'] = '项目封套名称不参与布局hash'
        changed['layout']['revision'] += 1
        changed['layout']['cells'].reverse()
        changed['layout']['zones'].reverse()
        self.assertEqual(original['content_hash'], layout_reference(changed)['content_hash'])
        changed['layout']['cells'][0]['terrain_id'] = 'T_WALL'
        self.assertNotEqual(original['content_hash'], layout_reference(changed)['content_hash'])

    def test_unknown_null_and_zero_are_distinct(self):
        candidate = deepcopy(self.scenario)
        count = candidate['day']['resource_states'][0]['count']
        count['value'] = None
        self.assertFalse(self.errors(candidate))
        self.assertIn('UNKNOWN_VALUE', [issue['code'] for issue in validate_scenario(candidate, self.project)])
        count['value'] = 0
        result = self.request('upsert', collection='day', object=candidate['day'])
        self.assertEqual(0, result['scenario']['day']['resource_states'][0]['count']['value'])
        self.assertFalse(result['validation']['ready_for_solver'])

    def test_units_and_invalid_numbers(self):
        for value in [True, -1, float('inf')]:
            candidate = deepcopy(self.scenario)
            candidate['tasks'][0]['quantity']['value'] = value
            self.assertTrue(self.errors(candidate), value)
        candidate = deepcopy(self.scenario)
        candidate['tasks'][0]['quantity']['unit'] = 'kg'
        self.assertEqual('UNIT_MISMATCH', self.errors(candidate)[0]['code'])

    def test_reference_and_access_boundary(self):
        for field, value in [('zone_id', 'missing'), ('access_points', [dict(col=8, row=0)])]:
            candidate = deepcopy(self.scenario)
            candidate['objects'][0][field] = value
            self.assertTrue(self.errors(candidate))
        candidate = deepcopy(self.scenario)
        candidate['tasks'][0]['to_location_id'] = 'vehicle-1'
        self.assertEqual('UNKNOWN_REFERENCE', self.errors(candidate)[0]['code'])

    def test_delete_referenced_objects_and_types_is_atomic(self):
        before = deepcopy(self.workspace.scenario)
        for collection, object_id in [('types', 'type-vehicle'), ('objects', 'loc-A'), ('objects', 'cargo-1')]:
            with self.assertRaises(ScenarioError):
                self.request('delete', collection=collection, id=object_id)
            self.assertEqual(before, self.workspace.scenario)

    def test_type_and_instance_are_not_state_containers(self):
        candidate = deepcopy(self.scenario)
        candidate['types'][2]['count'] = 1
        self.assertTrue(self.errors(candidate))
        candidate = deepcopy(self.scenario)
        candidate['objects'][3]['location_id'] = 'loc-A'
        self.assertTrue(self.errors(candidate))

    def test_reject_unknown_fields_and_preserve_state(self):
        candidate = deepcopy(self.scenario['objects'][0])
        candidate['future_field'] = '不得静默丢弃'
        before = deepcopy(self.workspace.scenario)
        with self.assertRaises(ScenarioError):
            self.request('upsert', collection='objects', object=candidate)
        self.assertEqual(before, self.workspace.scenario)

    def test_noop_and_revision_guards(self):
        self.request('upsert', collection='objects', object=self.scenario['objects'][0])
        self.assertEqual(0, self.workspace.scenario['revision'])
        for overrides in [dict(base_revision=True), dict(base_revision=99), dict(document_id='old'), dict(layout_document_id='old')]:
            with self.assertRaises(ScenarioError):
                self.request('upsert', collection='day', object=self.scenario['day'], **overrides)

    def test_layout_changes_are_explicit_conflicts(self):
        self.project['layout']['revision'] += 1
        self.project['layout']['cells'][0]['terrain_id'] = 'T_WALL'
        self.assertFalse(self.workspace.state(self.project, 'layout-doc')['layout_matches'])
        with self.assertRaises(ScenarioError):
            self.request('save', path='不应写出.json')
        self.assertFalse((Path(self.temporary.name) / 'projects').exists())

    def test_display_marks_preserve_legacy_and_current_business_binding(self):
        self.scenario['layout_ref'] = layout_reference(self.project)
        self.workspace.scenario = deepcopy(self.scenario)
        self.project['layout']['revision'] += 1
        self.project['layout'].setdefault('extensions', {})['map_marks'] = [
            dict(id='line', name='示例虚线', points=[dict(col=1, row=1), dict(col=2, row=1)])]
        self.assertTrue(self.request('state')['layout_matches'])
        target = self.request('state')['current_layout_ref']
        rebound = self.request('rebind', target_layout_ref=target)
        self.assertEqual(self.scenario['objects'], rebound['scenario']['objects'])
        self.assertEqual(self.scenario['tasks'], rebound['scenario']['tasks'])
        del self.project['layout']['extensions']['map_marks']
        self.project['layout']['extensions']['drawing_geometry'] = {'version': '1'}
        self.assertTrue(self.request('state')['layout_matches'])

    def test_rebind_validates_target_and_new_access_points(self):
        self.project['layout']['id'] = '另一个场地'
        self.project['layout']['cells'][0]['terrain_id'] = 'T_WALL'
        with self.assertRaises(ScenarioError):
            self.request('rebind', target_layout_ref=self.scenario['layout_ref'])
        self.assertEqual(self.scenario, self.workspace.scenario)
        target = self.request('state')['current_layout_ref']
        rebound = self.request('rebind', target_layout_ref=target)
        self.assertEqual(self.scenario['objects'], rebound['scenario']['objects'])
        self.assertEqual(self.scenario['day'], rebound['scenario']['day'])
        location = deepcopy(self.scenario['objects'][0])
        location['access_points'] = [dict(col=0, row=0)]
        with self.assertRaises(ScenarioError) as error:
            self.request('upsert', collection='objects', object=location)
        self.assertEqual('BLOCKED_ACCESS_POINT', error.exception.issue['code'])

    def test_utf8_bom_save_open_and_document_switch(self):
        saved = self.request('save', path='中文子目录/业务场景.json')
        path = Path(saved['receipt']['path'])
        self.assertFalse(saved['dirty'])
        old_id = self.workspace.document_id
        result = self.request('open', content='\ufeff' + path.read_text(encoding='utf-8'))
        self.assertEqual(self.scenario, result['scenario'])
        self.assertNotEqual(old_id, result['document_id'])
        self.assertEqual(self.scenario, parse_scenario(b'\xef\xbb\xbf' + path.read_bytes(), self.project))
        self.assertEqual(content_hash(self.scenario), content_hash(result['scenario']))

    def test_atomic_save_failure_keeps_previous_file(self):
        path = Path(self.temporary.name) / '旧业务.json'
        path.write_text('旧内容', encoding='utf-8')
        with patch('business.os.replace', side_effect=OSError('模拟替换失败')):
            with self.assertRaises(ScenarioError):
                save_scenario(self.scenario, path, self.project)
        self.assertEqual('旧内容', path.read_text(encoding='utf-8'))
        self.assertEqual([path], list(path.parent.iterdir()))

    def test_bad_file_or_path_does_not_mutate(self):
        before = deepcopy(self.workspace.scenario)
        for content in ['[]', '{}', '不是JSON', '{"value":NaN}', json.dumps(dict(self.scenario, extra=1))]:
            with self.assertRaises(ScenarioError):
                self.request('open', content=content)
            self.assertEqual(before, self.workspace.scenario)
        with self.assertRaises(ScenarioError):
            self.request('save', path='../禁止写出.json')

    def test_enabled_unsupported_rules_are_visible_and_never_executed(self):
        result = self.request('upsert', collection='constraints', object=dict(id='r1', type='充电', enabled=True, parameters={'limit': 1}))
        self.assertTrue(any(issue['code'] == 'UNSUPPORTED_FEATURE' for issue in result['validation']['issues']))
        with self.assertRaises(ScenarioError) as caught:
            self.request('problem_snapshot')
        self.assertEqual(501, caught.exception.status)

    def test_malformed_shapes_are_validation_errors(self):
        for candidate in [[], None, dict(self.scenario, types=[dict(id='x', kind=[], name='x', attributes=[])]),
                          dict(self.scenario, objects=[dict(id='x', type_id=[], name='x', attributes={})])]:
            self.assertTrue(self.errors(candidate))


if __name__ == '__main__':
    unittest.main()
