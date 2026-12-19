"""Business acceptance scenarios with isolated Chinese paths and actual disk reopen."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from library_fixture import activated
from uuid import uuid4

from daily_planning import DailyPlanningWorkspace
from delivery_api import DeliveryWorkspace, demo_defaults
from local_data import DataError, DurableMapping, LocalStore
from production_data import ProductionData


class DataScenarios(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='数据库中文路径_')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.owner = DeliveryWorkspace(self.root)
        self.daily = DailyPlanningWorkspace(self.owner)
        self.loaded = [self.daily.load({'slot': s, 'source_mode': 'builtin_demo', 'train_id': str(i + 6)})
                       for i, s in enumerate(('A', 'B'))]
        self.service = ProductionData(self.owner.local_store)
        self.state = {'plan_date': '2026-12-09', 'trains': []}
        for item in self.loaded:
            self.state['trains'].append({'slot': item['slot'], 'source_id': item['source_id'], 'train_id': item['train_id'],
                'source': {k: item[k] for k in ('source_mode', 'plan_path', 'bom_path', 'plan_sheet', 'bom_sheet', 'sources', 'batch_id')},
                'selections': [{'process_id': 'plan:5', 'cars': [1], 'start_hour': 1, 'end_hour': 2}]})
        self.state['overlay_params'] = dict(demo_defaults(), end_s=37800, load_s=30, unload_s=30)

    def confirm(self, state=None):
        return self.daily.dispatch('confirm', {'state': state or self.state, 'request_id': uuid4().hex})

    def payload(self, plan_id, complete=True):
        detail = self.service.detail(plan_id)
        return {'plan_id': plan_id, 'base_version': detail['review']['version'], 'request_id': uuid4().hex,
                'actual_date': detail['plan']['plan_date'], 'reason': '' if complete else '现场作业未完成，剩余待续办',
                'production': [{'assignment_id': o['assignment_id'], 'car': c, 'status': 'completed' if complete else 'not_started'}
                               for o in detail['operations'] for c in o['cars']],
                'deliveries': [{'allocation_id': a['allocation_id'], 'delivered_qty': a['planned_qty'] if complete else '0',
                                'received_qty': '0', 'status': 'delivered' if complete else 'failed'} for a in detail['deliveries']]}

    def test_build_by_confirmed_id_reopens_sql_and_rejects_stale_versions(self):
        plan = self.confirm()
        request = dict(confirmed_plan_id=plan['plan_id'], confirmed_plan_revision=plan['revision'])
        self.owner.local_store.close_all()
        reopened = DeliveryWorkspace(self.root)
        self.addCleanup(reopened.local_store.close_all)
        with self.assertRaises(DataError) as err:
            reopened.dispatch('daily/build-confirmed', dict(request, confirmed_plan_revision=0))
        self.assertEqual(err.exception.issue['code'], 'REVISION_CONFLICT')
        self.assertFalse(reopened.list_snapshots())
        built = reopened.dispatch('daily/build-confirmed', dict(request, trains=[], plan_date='2020-01-01'))
        self.assertTrue(built['ready'])
        self.assertNotIn('snapshot', built)
        reopened.local_store.close_all()
        another = DeliveryWorkspace(self.root)
        self.addCleanup(another.local_store.close_all)
        from services.plant_workspace_service import PlantWorkspace
        plant = PlantWorkspace(self.root, delivery_workspace=another)
        case = plant.list_cases()['cases'][0]
        self.assertEqual(case['case_id'], 'delivery:' + built['snapshot_id'])
        self.assertEqual(case['plan_id'], plan['plan_id'])
        self.assertEqual(case['revision'], 1)
        self.assertIn('2026-12-09', case['label'])
        self.assertIn('07车', case['label'])
        loaded = plant.load_case({'case_id': case['case_id']})
        self.assertEqual(loaded['provenance']['daily_plan']['plan_date'], self.state['plan_date'])
        self.assertEqual(len(loaded['snapshot']['tasks']), built['task_count'])
        identity = dict(problem_id=loaded['problem_id'], input_hash=loaded['input_hash'],
                        delivery_snapshot_id=built['snapshot_id'])
        other = plant.dispatch('preflight', dict(identity, delivery_snapshot_id='other'))
        self.assertEqual(other['checks'][0]['status'], 'blocked')
        desired = not loaded['snapshot']['features'].get('consolidation', False)
        result = plant.dispatch('configure_consolidation', dict(identity, enable_consolidation=desired))
        self.assertEqual(result['snapshot']['features']['consolidation'], desired)
        self.assertEqual(result['provenance']['confirmed_plan_id'], plan['plan_id'])
        self.assertEqual(result['provenance']['delivery_snapshot_id'], built['snapshot_id'])
        self.assertEqual(another.get_snapshot(built['snapshot_id'])['input_hash'], loaded['input_hash'])

    def test_vehicle_progress_unique_scope_and_staggered_train_spans(self):
        first = deepcopy(self.state)
        first['trains'][1]['selections'] = []
        plan = self.confirm(first)
        payload = self.payload(plan['plan_id'], False)
        payload['production'][0]['status'] = 'in_progress'
        self.service.review(payload, True)
        second = deepcopy(first)
        second['plan_date'] = '2026-12-11'
        later = self.confirm(second)
        self.service.review(self.payload(later['plan_id']), True)
        third = deepcopy(self.state)
        third['plan_date'] = '2026-12-16'
        third['trains'][0]['selections'] = []
        other = self.confirm(third)
        self.service.review(self.payload(other['plan_id']), True)
        rows = {r['train_id']: r for r in self.service.vehicle_progress({})['rows']}
        self.assertEqual(rows['06']['completed'], 1)  # one task/car, two reviews
        self.assertEqual(rows['06']['duration_days'], 3)  # includes silent 12/10
        self.assertEqual([d['completed'] for d in rows['06']['days']], [0, 1])
        self.assertEqual(rows['07']['start_date'], '2026-12-16')
        self.assertEqual(rows['07']['duration_days'], 1)
        self.assertGreater(rows['06']['total'], 1)  # includes unselected plan work
        self.assertGreater(rows['06']['unreported'], 0)
        self.assertEqual(rows['06']['remaining'], rows['06']['total'] - 1)

    def test_vehicle_progress_last_confirmation_and_batch_isolation(self):
        plan = self.confirm()
        done = self.service.review(self.payload(plan['plan_id']), True)
        correction = self.payload(plan['plan_id'], False)
        correction['actual_date'] = '2026-12-10'
        draft = self.service.review(correction)
        before = self.service.vehicle_progress({})['rows'][0]
        self.assertEqual(before['completed'], 1)
        self.assertEqual(before['last_actual_date'], '2026-12-09')
        correction.update(base_version=draft['review']['version'], request_id=uuid4().hex)
        self.service.review(correction, True)
        after = self.service.vehicle_progress({})['rows'][0]
        self.assertEqual(after['completed'], 0)
        self.assertEqual(after['last_actual_date'], '2026-12-10')
        new = self.daily.load({'slot':'A', 'source_mode':'builtin_demo', 'train_id':'06', 'new_batch':True})
        fresh = self.service.vehicle_progress({'train_ids':['06']})['rows']
        self.assertEqual(len(fresh), 1)
        self.assertEqual(fresh[0]['batch_id'], new['batch_id'])
        self.assertIsNone(fresh[0]['start_date'])
        old = self.service.vehicle_progress({'train_ids':['06'], 'batch_ids':{'06': self.loaded[0]['batch_id']}})['rows'][0]
        self.assertEqual(old['last_actual_date'], '2026-12-10')
        self.assertEqual(done['plan']['plan_id'], plan['plan_id'])
        with self.assertRaises(DataError):
            self.service.vehicle_progress({'batch_ids':{'07': new['batch_id']}})

    def test_vehicle_progress_excludes_material_only_and_withdrawn_dates(self):
        plan = self.confirm()
        self.service.review(self.payload(plan['plan_id']), True)
        requirement = self.service.detail(plan['plan_id'])['deliveries'][0]['requirement_id']
        self.service.supplement({'requirement_id':requirement, 'delta':'1', 'reason':'额外补送', 'request_id':uuid4().hex})
        material = self.service.dispatch_material({'requirement_id':requirement, 'qty':'1',
            'plan_date':'2026-12-20', 'reason':'独立补送', 'request_id':uuid4().hex})
        self.service.review(self.payload(material['plan_id']), True)
        next_state = deepcopy(self.state)
        next_state['plan_date'] = '2026-12-25'
        for train in next_state['trains']:
            train['selections'][0]['cars'] = [6]
        withdrawn = self.confirm(next_state)
        self.service.withdraw({'plan_id':withdrawn['plan_id'], 'revision':1, 'reason':'取消测试安排'})
        rows = self.service.vehicle_progress({})['rows']
        self.assertEqual([r['end_date'] for r in rows], ['2026-12-09', '2026-12-09'])
        self.assertEqual([r['completed'] for r in rows], [1, 1])

    def test_vehicle_progress_unknown_scope_never_claims_all_complete(self):
        batch = self.loaded[0]['batch_id']
        row = self.service.vehicle_progress({'train_ids':['06']})['rows'][0]
        self.assertEqual(row['batch_id'], batch)
        self.assertIsNone(row['start_date'])
        self.assertEqual(row['completed'], 0)
        self.assertGreater(row['unknown_tasks'], 0)
        self.assertNotEqual(row['status'], 'completed')
        self.assertGreater(row['optional_tasks'], 0)
        with self.assertRaises(DataError):
            self.service.vehicle_progress({'train_ids':'06'})

    def test_import_idempotent_and_distinct_maintenance_batch(self):
        first = self.loaded[0]
        again = self.daily.load({'slot': 'A', 'source_mode': 'builtin_demo', 'train_id': '06'})
        self.assertEqual(first['batch_id'], again['batch_id'])
        self.assertEqual([p['task_id'] for p in first['catalog']], [p['task_id'] for p in again['catalog']])
        new = self.daily.load({'slot': 'A', 'source_mode': 'builtin_demo', 'train_id': '06', 'new_batch': True})
        self.assertNotEqual(first['batch_id'], new['batch_id'])
        self.assertNotEqual(first['catalog'][0]['task_id'], new['catalog'][0]['task_id'])

    def test_confirm_idempotency_and_conflicting_assignment(self):
        request = {'state': self.state, 'request_id': uuid4().hex}
        first = self.daily.dispatch('confirm', request)
        self.assertEqual(first, self.daily.dispatch('confirm', request))
        with self.assertRaises(DataError) as raised:
            self.confirm()
        self.assertEqual(raised.exception.issue['code'], 'ASSIGNMENT_CONFLICT')
        self.assertEqual(len(self.service.plans()['plans']), 1)

    def test_draft_does_not_update_completion_and_stale_save_conflicts(self):
        plan = self.confirm()
        payload = self.payload(plan['plan_id'])
        saved = self.service.review(payload)
        self.assertFalse(saved['review']['confirmed'])
        task = next(t for t in self.service.backlog({})['tasks'] if t['task_id'] == saved['operations'][0]['task_id'])
        self.assertEqual(task['completed_cars'], [])
        with self.assertRaises(DataError):
            self.service.review(dict(payload, request_id=uuid4().hex))
        payload.update(base_version=saved['review']['version'], request_id=uuid4().hex)
        self.assertTrue(self.service.review(payload, True)['review']['confirmed'])

    def test_unreported_is_not_implicitly_unfinished(self):
        plan = self.confirm()
        detail = self.service.detail(plan['plan_id'])
        self.assertEqual(detail['review']['production'], [])
        payload = self.payload(plan['plan_id'])
        payload['production'] = []
        with self.assertRaises(DataError):
            self.service.review(payload, True)

    def test_actual_calendar_uses_confirmed_actual_date_and_ignores_correction_draft(self):
        plan = self.confirm()
        payload = self.payload(plan['plan_id'])
        payload['actual_date'] = '2026-12-10'
        saved = self.service.review(payload)
        calendar = self.service.calendar({'month': '2026-12'})
        self.assertTrue(all(not day['plans'] for day in calendar['days']))
        payload.update(base_version=saved['review']['version'], request_id=uuid4().hex)
        confirmed = self.service.review(payload, True)
        calendar = self.service.calendar({'month': '2026-12'})
        self.assertEqual(calendar['days'][8]['production']['completed'], 0)
        self.assertEqual(calendar['days'][9]['production']['completed'], 2)
        self.assertEqual(calendar['days'][9]['completed_operations'], 2)
        payload.update(base_version=confirmed['review']['version'], request_id=uuid4().hex,
                       actual_date='2026-12-11', reason='更正草稿，待核对后确认')
        for actual in payload['production']:
            actual['status'] = 'in_progress'
        draft = self.service.review(payload)
        calendar = self.service.calendar({'month': '2026-12'})
        self.assertEqual(calendar['days'][9]['production']['completed'], 2)
        self.assertEqual(calendar['days'][10]['plans'], [])
        payload.update(base_version=draft['review']['version'], request_id=uuid4().hex)
        self.service.review(payload, True)
        calendar = self.service.calendar({'month': '2026-12'})
        self.assertEqual(calendar['days'][9]['plans'], [])
        self.assertEqual(calendar['days'][10]['production']['in_progress'], 2)

    def test_actual_calendar_filters_train_batch_and_handles_material_only(self):
        plan = self.confirm()
        self.service.review(self.payload(plan['plan_id']), True)
        batch = self.loaded[0]['batch_id']
        filtered = self.service.calendar({'month': '2026-12', 'train_id': '06', 'batch_id': batch})
        self.assertEqual(filtered['days'][8]['production']['completed'], 1)
        mismatch = self.service.calendar({'month': '2026-12', 'train_id': '07', 'batch_id': batch})
        self.assertTrue(all(not day['plans'] for day in mismatch['days']))
        requirement = self.service.detail(plan['plan_id'])['deliveries'][0]['requirement_id']
        self.service.supplement({'requirement_id': requirement, 'delta': '1.25', 'reason': '演示补送', 'request_id': uuid4().hex})
        material = self.service.dispatch_material({'requirement_id': requirement, 'qty': '1.25',
            'plan_date': '2026-12-10', 'reason': '独立补送', 'request_id': uuid4().hex})
        self.service.review(self.payload(material['plan_id']), True)
        day = self.service.calendar({'month': '2026-12'})['days'][9]
        self.assertEqual(day['operations'], 0)
        self.assertEqual(day['production']['completed'], 0)
        self.assertEqual(day['deliveries']['delivered'], 1)
        self.assertIn('物料补送', day['plans'][0]['display_name'])

    def test_actual_calendar_validates_month_and_ignores_withdrawn_plans(self):
        for month in ['2026-13', '2026-1', 'bad']:
            with self.assertRaises(DataError):
                self.service.calendar({'month': month})
        self.assertEqual(len(self.service.calendar({'month': '2028-02'})['days']), 29)
        plan = self.confirm()
        self.service.withdraw({'plan_id': plan['plan_id'], 'revision': 1, 'reason': '取消安排'})
        self.assertTrue(all(not d['plans'] for d in self.service.calendar({'month': '2026-12'})['days']))

    def test_readable_names_do_not_replace_stable_identity(self):
        plan = self.confirm()
        first = self.service.detail(plan['plan_id'])
        self.assertNotIn(plan['plan_id'], first['plan']['display_name'])
        self.assertIn('06', first['plan']['display_name'])
        self.assertIn('计划第', first['operations'][0]['source_label'])
        batch = self.service.batches('06')['batches'][0]
        self.assertNotIn(batch['batch_id'], batch['label'])
        original_ids = [o['task_id'] for o in first['operations']]
        self.service.review(self.payload(plan['plan_id']), True)
        next_state = deepcopy(self.state)
        for train in next_state['trains']:
            train['selections'][0]['cars'] = [6]
        second = self.service.detail(self.confirm(next_state)['plan_id'])
        self.assertEqual(original_ids, [o['task_id'] for o in second['operations']])
        self.assertNotEqual(first['plan']['display_name'], second['plan']['display_name'])

    def test_partial_car_completion_and_unselected_work_stays_in_pool(self):
        catalog = self.loaded[0]['catalog']
        process = next(p for p in catalog if p['process_id'] == 'plan:5')
        # Explicitly verify the test's larger applicability rather than infer from a name.
        with self.owner.local_store.write() as con:
            con.execute('UPDATE tasks SET scope_json=? WHERE id=?', ('[1,2,3]', process['task_id']))
        self.state['trains'][0]['selections'][0]['cars'] = [1, 2]
        plan = self.confirm()
        payload = self.payload(plan['plan_id'], False)
        first = payload['production'][0]
        first['status'] = 'completed'
        self.service.review(payload, True)
        task = self.service.task(process['task_id'])['task']
        self.assertEqual(task['completed_cars'], [1])
        self.assertEqual(task['available_cars'], [2, 3])
        self.assertEqual(task['status'], 'partial')
        next_day = deepcopy(self.state)
        next_day['plan_date'] = '2026-12-10'
        next_day['trains'][0]['selections'][0]['cars'] = [2]
        next_day['trains'][1]['selections'] = []
        self.confirm(next_day)
        self.assertEqual(self.service.task(process['task_id'])['task']['available_cars'], [3])

    def test_delivery_carryover_excludes_sent_and_releases_failed_remainder(self):
        plan = self.confirm()
        payload = self.payload(plan['plan_id'], False)
        self.assertTrue(payload['deliveries'], 'fixture must exercise actual material lines')
        first = payload['deliveries'][0]
        first.update(delivered_qty='0.5', received_qty='0.25', status='failed')
        detail = self.service.review(payload, True)
        qty = next(a['planned_qty'] for a in detail['deliveries'] if a['allocation_id'] == first['allocation_id'])
        next_state = deepcopy(self.state)
        next_state['plan_date'] = '2026-12-10'
        next_plan = self.confirm(next_state)
        next_detail = self.service.detail(next_plan['plan_id'])
        rid = next(a['requirement_id'] for a in detail['deliveries'] if a['allocation_id'] == first['allocation_id'])
        next_line = next(a for a in next_detail['deliveries'] if a['requirement_id'] == rid)
        from decimal import Decimal
        self.assertEqual(Decimal(next_line['planned_qty']), Decimal(qty) - Decimal('0.5'))

    def test_all_delivered_does_not_repeat_even_when_production_unfinished(self):
        plan = self.confirm()
        payload = self.payload(plan['plan_id'], False)
        for line, actual in zip(self.service.detail(plan['plan_id'])['deliveries'], payload['deliveries']):
            actual.update(delivered_qty=line['planned_qty'], status='delivered')
        self.service.review(payload, True)
        self.state['plan_date'] = '2026-12-10'
        next_plan = self.confirm()
        self.assertEqual(self.service.detail(next_plan['plan_id'])['deliveries'], [])

    def test_delivery_overcount_rolls_back_whole_confirmation(self):
        plan = self.confirm()
        payload = self.payload(plan['plan_id'])
        payload['deliveries'][0]['received_qty'] = '999999'
        with self.assertRaises(DataError):
            self.service.review(payload, True)
        detail = self.service.detail(plan['plan_id'])
        self.assertEqual(detail['review']['version'], 0)
        self.assertTrue(all(a['delivered_qty'] == '0' for a in detail['deliveries']))

    def test_withdraw_releases_pool_and_does_not_delete_history(self):
        plan = self.confirm()
        self.service.withdraw(dict(plan, reason='排程调整'))
        self.assertEqual(self.service.detail(plan['plan_id'])['plan']['status'], 'withdrawn')
        self.confirm()
        self.assertEqual(len(self.service.plans()['plans']), 2)

    def test_reopen_retains_plan_actual_and_snapshot(self):
        plan = self.confirm()
        self.state['confirmed_plan_id'] = plan['plan_id']
        built = self.daily.build(self.state)
        self.assertTrue(built['ready'])
        self.service.review(self.payload(plan['plan_id']), True)
        reopened = DeliveryWorkspace(self.root)
        restored = reopened.get_snapshot(built['snapshot_id'])
        self.assertEqual(restored['provenance']['daily_plan']['operations'][0]['task_id'], self.loaded[0]['catalog'][0]['task_id'])
        ledger = ProductionData(reopened.local_store)
        self.assertTrue(ledger.detail(plan['plan_id'])['review']['confirmed'])

    def test_backup_restore_portability_and_clear_cache(self):
        plan = self.confirm()
        store = self.owner.local_store
        store.cache_put('中文缓存', {'数据': [1, 2]})
        backup = store.backup()
        self.service.review(self.payload(plan['plan_id']), True)
        self.assertTrue(store.clear_cache()['cleared'])
        self.assertIsNone(store.cache_get('中文缓存'))
        store.restore(backup['name'], True)
        reopened = LocalStore(self.root)
        self.assertEqual(ProductionData(reopened).detail(plan['plan_id'])['review']['version'], 0)
        with self.assertRaises(DataError):
            with store.write():
                pass
        # Relocate the whole managed data directory; archived files use relative references.
        import shutil
        target = self.root / '迁移后的中文数据'
        shutil.copytree(store.directory, target)
        moved = LocalStore(self.root, target)
        self.assertEqual(len(ProductionData(moved).plans()['plans']), 1)
        for info in self.loaded[0]['sources'].values():
            self.assertEqual(hashlib.sha256(moved.content(info['sha256'])).hexdigest(),info['sha256'])

    def test_cache_corruption_is_rebuilt_and_business_survives(self):
        store = self.owner.local_store
        store.cache_put('坏缓存', {'ok': True})
        store.memory.clear()
        store.memory_bytes = 0
        (store.directory / 'cache' / (hashlib.sha256(json.dumps('坏缓存', ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest() + '.json')).write_text('bad', encoding='utf-8')
        self.assertIsNone(store.cache_get('坏缓存'))
        self.assertTrue(self.service.backlog({})['tasks'])

    def test_legacy_migration_preserves_original_and_is_idempotent(self):
        folder = self.root / 'projects' / 'delivery_drafts'
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / '中文旧草稿.json'
        path.write_text('\ufeff' + json.dumps({'state': {'draft_kind': 'daily_two_train_v1'}}, ensure_ascii=False), encoding='utf-8')
        before = path.read_bytes()
        result = self.service.migrate()
        self.assertEqual(result['imported'], 1)
        self.assertEqual(self.service.migrate()['skipped'], 1)
        self.assertEqual(before, path.read_bytes())
        self.assertEqual(self.service.plans()['plans'], [])

    def test_hot_eviction_reloads_history(self):
        values = DurableMapping(self.owner.local_store, 'test_history', hot_limit=1)
        values['甲'] = {'value': 1}
        values['乙'] = {'value': 2}
        self.assertEqual(len(values.hot), 1)
        self.assertEqual(values['甲'], {'value': 1})

    def test_replanning_removes_superseded_material_allocations(self):
        first = self.confirm()
        self.state['trains'][1]['selections'] = []
        updated = self.daily.dispatch('confirm', {'state': self.state, 'plan_id': first['plan_id'],
                                      'base_revision': first['revision'], 'request_id': uuid4().hex})
        detail = self.service.detail(updated['plan_id'])
        self.assertEqual({o['train_id'] for o in detail['operations']}, {'06'})
        self.assertEqual({a['train_id'] for a in detail['deliveries']}, {'06'})

    def test_sign_receipt_after_followup_without_changing_production(self):
        first = self.confirm()
        payload = self.payload(first['plan_id'], False)
        for item, line in zip(payload['deliveries'], self.service.detail(first['plan_id'])['deliveries']):
            item.update(delivered_qty=line['planned_qty'], status='delivered')
        confirmed = self.service.review(payload, True)
        self.state['plan_date'] = '2026-12-10'
        self.confirm()
        payload.update(base_version=confirmed['review']['version'], request_id=uuid4().hex, reason='补录签收')
        for item in payload['deliveries']:
            item['received_qty'] = item['delivered_qty']
        self.assertTrue(self.service.review(payload, True)['review']['confirmed'])

    def test_backup_rejects_corrupt_business_artifact(self):
        store = self.owner.local_store
        store.put_document('验收', '记录', {'ok': True})
        with store.connection() as con:
            con.execute("UPDATE objects SET body=? WHERE hash IN (SELECT hash FROM documents WHERE namespace='验收')",(b'bad',))
        with self.assertRaises(DataError):
            store.backup()

    def test_no_delivery_rebuilt_after_full_delivery(self):
        plan = self.confirm()
        payload = self.payload(plan['plan_id'], False)
        for item, line in zip(payload['deliveries'], self.service.detail(plan['plan_id'])['deliveries']):
            item.update(delivered_qty=line['planned_qty'], status='delivered')
        self.service.review(payload, True)
        self.state['plan_date'] = '2026-12-10'
        result = self.daily.build(self.state)
        self.assertFalse(result['ready'])
        self.assertFalse(result['blocked'])
        self.assertIn('没有需要新生成', result['message'])

    def test_unknown_material_and_nonmaterial_do_not_block_production_plan(self):
        prepared = self.daily.prepare(self.state)
        prepared['events'] = []
        prepared['blocking_gaps'] = [{'code': 'daily_process_unmapped', 'message': '需配送的待核对'}]
        result = self.service.confirm_plan(self.state, prepared, {'request_id': uuid4().hex})
        self.assertEqual(len(self.service.detail(result['plan_id'])['operations']), 2)
        self.assertEqual(self.service.detail(result['plan_id'])['deliveries'], [])

    def test_unknown_scope_requires_explicit_confirmation(self):
        task = next(t for t in self.service.backlog({})['tasks'] if t['status'] == 'needs_review')
        verified = self.service.set_scope({'task_id': task['task_id'], 'cars': [1, 6], 'reason': '按适用编组核对'})
        self.assertEqual(verified['task']['available_cars'], [1, 6])

    def test_restore_rechecks_live_revision_and_assignment_times(self):
        plan = self.confirm()
        state = dict(deepcopy(self.state), confirmed_plan=plan)
        for end, expected in [(2, True), (3, False)]:
            state['trains'][0]['selections'][0]['end_hour'] = end
            self.daily.dispatch('save', {'draft_name': '跨版排产', 'state': state})
            result = self.daily.dispatch('restore', {'draft_name': '跨版排产'})
            self.assertIs(result['confirmation_current'], expected)
            state = result['state']
        self.daily.dispatch('confirm', {'state': state, 'request_id': uuid4().hex,
            'plan_id': plan['plan_id'], 'base_revision': plan['revision']})
        from delivery_api import DeliveryApiError
        with self.assertRaisesRegex(DeliveryApiError, '计划已更新'):
            self.daily.dispatch('restore', {'draft_name': '跨版排产'})

    def test_partial_delivery_draft_never_changes_effective_review(self):
        pid = self.confirm()['plan_id']
        payload = self.payload(pid)
        payload['deliveries'][0].update(status='', delivered_qty='0.5', received_qty='')
        saved = self.service.review(payload)
        self.assertTrue(saved['plan']['has_draft'])
        self.assertIsNone(saved['effective_review'])
        self.assertEqual(saved['review']['deliveries'][0], payload['deliveries'][0])
        with self.assertRaises(DataError):
            self.service.review(dict(payload, base_version=1, request_id=uuid4().hex), True)
        approved = self.service.review(self.payload(pid), True)
        self.assertEqual(approved['effective_review']['version'], 2)
        correction = self.payload(pid, False)
        correction['reason'] = ''
        draft = self.service.review(correction)
        self.assertEqual(draft['effective_review'], approved['effective_review'])
        self.assertTrue(draft['plan']['has_draft'])
        self.assertEqual(draft['review']['version'], 3)
        self.assertTrue(all(b['pending_plan_count'] == 1 for b in self.service.archive_list({})['active_batches']))
        with self.assertRaisesRegex(DataError, '更正'):
            self.service.review(dict(correction, base_version=3, request_id=uuid4().hex), True)
        with self.assertRaisesRegex(DataError, '二次确认'):
            self.service.delete_plan({'plan_id': pid})

    def test_partial_work_is_not_delivery(self):
        pid = self.confirm()['plan_id']
        self.service.review(self.payload(pid), True)
        rows = self.service.archive_list({})['active_batches']
        for row in rows:
            self.assertFalse(row['can_archive'])
            self.assertIsNone(row['delivered_date'])
            self.assertEqual(row['pending_plan_count'], 0)
            self.assertTrue(row['archive_block_reason'])
            with self.assertRaises(DataError):
                self.service.archive_batch({'batch_id': row['batch_id']})

    def test_restore_draft_from_database_when_legacy_folder_missing(self):
        self.daily.dispatch('save', {'state': self.state, 'draft_name': '中文日计划'})
        path = self.root / 'projects' / 'delivery_drafts' / '中文日计划.json'
        self.assertFalse(path.exists())
        reopened = DeliveryWorkspace(self.root)
        restored = DailyPlanningWorkspace(reopened).dispatch('restore', {'draft_name': '中文日计划'})
        self.assertEqual(restored['loaded'][0]['batch_id'], self.loaded[0]['batch_id'])

    def test_same_mtime_changed_source_requires_reconciliation(self):
        from delivery_api import _write_demo_workbook, demo_plan_sheet
        path = self.root / '改版计划.xlsx'
        original = demo_plan_sheet()
        original['cells']['A1'] = '源表第一版'
        _write_demo_workbook(path, [original])
        first = activated(self.daily, {'slot': 'A', 'source_mode': 'custom', 'train_id': '06', 'plan_path': str(path),
                                 'bom_path': self.loaded[0]['bom_path'], 'new_batch': True})
        import os
        st = path.stat()
        original['cells']['A1'] = '源表第二版'
        _write_demo_workbook(path, [original])
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        second = activated(self.daily, {'slot': 'A', 'source_mode': 'custom', 'train_id': '06', 'plan_path': str(path),
                                  'bom_path': self.loaded[0]['bom_path'], 'batch_id': first['batch_id']})
        self.assertNotEqual(first['sources']['plan']['sha256'], second['sources']['plan']['sha256'])
        self.assertNotEqual(first['catalog'][0]['task_id'], second['catalog'][0]['task_id'])
        self.assertTrue(second['catalog'][0]['needs_review'])

    def test_supplement_after_production_complete_has_independent_delivery_loop(self):
        plan = self.confirm()
        self.service.review(self.payload(plan['plan_id']), True)
        before = self.service.detail(plan['plan_id'])
        rid = before['deliveries'][0]['requirement_id']
        adjustment = {'requirement_id': rid, 'delta': '1.25', 'reason': '现场损耗补送', 'request_id': uuid4().hex}
        self.service.supplement(adjustment)
        self.service.supplement(adjustment)
        material = next(m for m in self.service.materials()['materials'] if m['requirement_id'] == rid)
        self.assertEqual(material['available_qty'], '1.25')
        delivery = self.service.dispatch_material({'requirement_id': rid, 'qty': '1.25', 'plan_date': '2026-12-10',
                                                   'reason': '补送', 'request_id': uuid4().hex})
        detail = self.service.detail(delivery['plan_id'])
        self.assertEqual(detail['operations'], [])
        payload = self.payload(delivery['plan_id'])
        payload['deliveries'][0]['received_qty'] = '1.25'
        result = self.service.review(payload, True)
        self.assertTrue(result['review']['confirmed'])
        self.assertEqual(result['deliveries'][0]['delivered_qty'], '1.25')
        self.assertEqual(next(m for m in self.service.materials()['materials'] if m['requirement_id'] == rid)['available_qty'], '0')

    def test_shared_memory_budget_covers_durable_mappings(self):
        store = self.owner.local_store
        store.clear_cache()
        store.memory_limit = 100
        left, right = DurableMapping(store, 'left'), DurableMapping(store, 'right')
        left['large'] = {'text': '甲' * 30}
        right['large'] = {'text': '乙' * 30}
        self.assertLessEqual(store.memory_bytes, 100)
        self.assertEqual(left['large'], {'text': '甲' * 30})
        self.assertLessEqual(store.memory_bytes, 100)

    def test_unknown_quantity_can_be_resolved_without_overwriting_bom(self):
        prepared = self.daily.prepare(self.state)
        prepared['events'][0]['bom_lines'][0].update(qty=None, unit=None)
        confirmed = self.service.confirm_plan(self.state, prepared, {'request_id': uuid4().hex})
        detail = self.service.detail(confirmed['plan_id'])
        missing = detail['unresolved_materials'][0]
        self.assertIsNone(missing['required_qty'])
        self.service.resolve_material({'requirement_id': missing['id'], 'qty': '2.25', 'unit': '件', 'reason': '现场确认需求'})
        revised = self.service.confirm_plan(self.state, prepared, {'plan_id': confirmed['plan_id'],
                        'base_revision': confirmed['revision'], 'request_id': uuid4().hex})
        lines = self.service.detail(revised['plan_id'])['deliveries']
        self.assertEqual(next(a['planned_qty'] for a in lines if a['requirement_id'] == missing['id']), '2.25')
        events = self.service.remaining_events(prepared, confirmed['plan_id'])
        self.assertFalse(any(g['code'] == 'material_quantity_unknown' for g in events['blocking_gaps']))

    def test_same_problem_id_keeps_each_run_original_input_and_replay(self):
        from plant_api import PlantWorkspace
        first = self.daily.build(self.state)
        plant = PlantWorkspace(self.root, self.owner)
        # This exercises immutable run storage, using an explicit standalone
        # synthetic case. Production solve now additionally requires a map.
        loaded = plant.load_case({'snapshot': first['snapshot']})
        snap = loaded['snapshot']
        solved = plant.solve({'problem_id': snap['problem_id'], 'input_hash': snap['input_hash'], 'engine': 'greedy_baseline'})
        self.state['trains'][0]['selections'][0].update(start_hour=3, end_hour=4)
        second = self.daily.build(self.state)
        plant.load_case({'snapshot': second['snapshot']})
        self.assertNotEqual(first['input_hash'], second['input_hash'])
        replay = plant.save_replay({'name': '首轮历史回放', 'run_id': solved['run_id']})
        self.assertEqual(replay['saved_path'], 'replay:' + replay['file'])
        packet = plant.local_store.get_document('legacy_replays', replay['file'])
        self.assertEqual(packet['snapshot']['input_hash'], first['input_hash'])
        reopened = PlantWorkspace(self.root, DeliveryWorkspace(self.root))
        restored = reopened.load_case({'case_id': 'run:' + solved['run_id']})
        self.assertEqual(restored['snapshot']['input_hash'], first['input_hash'])

    def test_archived_map_is_discoverable_when_original_path_is_missing(self):
        from plant_map_overlay import load_map_layout
        source = Path(__file__).resolve().parents[1] / 'examples' / '20米仓库.json'
        project = json.loads(source.read_text(encoding='utf-8-sig'))
        project['layout']['annotations'] = [{'id': '中文点位', 'kind': 'access_point', 'text': '物料接入点',
                                             'anchor': {'col': 1, 'row': 1}}]
        path = self.root / 'projects' / '中文地图.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(project, ensure_ascii=False), encoding='utf-8-sig')
        from map_library import save_map
        uri=save_map(self.owner.local_store,project)['path']
        path.unlink()
        self.assertEqual(load_map_layout(uri, self.root)['layout_path'], uri)
        maps = self.owner._scan_map_projects()
        self.assertTrue(any(m['path'] == uri for m in maps))

    def test_migrated_replay_can_open_without_legacy_folder(self):
        from plant_api import PlantWorkspace
        plant = PlantWorkspace(self.root, self.owner)
        loaded = plant.load_case({'case_id': 'builtin:L1-T01'})
        path = self.root / 'outputs/plant_cases/saved_replays/中文旧回放.bundle.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'snapshot': loaded['snapshot'], 'label': '中文旧回放'}, ensure_ascii=False), encoding='utf-8-sig')
        self.service.migrate()
        path.unlink()
        reopened = PlantWorkspace(self.root, DeliveryWorkspace(self.root))
        case_id = 'saved:' + path.name
        self.assertTrue(any(c['case_id'] == case_id for c in reopened.list_cases()['cases']))
        self.assertEqual(reopened.load_case({'case_id': case_id})['snapshot']['input_hash'], loaded['snapshot']['input_hash'])

    def test_http_confirmation_review_and_version_error_envelope(self):
        import app
        import threading
        import urllib.request
        from urllib.error import HTTPError
        previous = getattr(app, 'WORKSPACE', None)
        workspace = app.Workspace()
        workspace.delivery = self.owner
        workspace.delivery.daily_planning = self.daily
        workspace.production_data = self.service
        app.WORKSPACE = workspace
        server = app.bind_server(app.Handler, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def post(route, data, token=None):
            request = urllib.request.Request(f'http://127.0.0.1:{server.server_port}/api/{route}',
                data=json.dumps(data, ensure_ascii=False).encode('utf-8'),
                headers={'Content-Type': 'application/json', 'X-Editor-Token': token or app.TOKEN})
            with opener.open(request, timeout=5) as response:
                return json.load(response)

        try:
            with self.assertRaises(HTTPError) as bad:
                post('completion/plans', {}, 'wrong-token')
            self.assertEqual(bad.exception.code, 403)
            plan = post('delivery/daily/confirm', {'state': self.state, 'request_id': uuid4().hex})
            actual = self.payload(plan['plan_id'])
            saved = post('completion/save', actual)
            actual.update(base_version=saved['review']['version'], request_id=uuid4().hex)
            confirmed = post('completion/confirm', actual)
            self.assertTrue(confirmed['review']['confirmed'])
            actual.update(request_id=uuid4().hex)
            with self.assertRaises(HTTPError) as stale:
                post('completion/confirm', actual)
            self.assertEqual(stale.exception.code, 409)
            self.assertEqual(json.load(stale.exception)['issue']['code'], 'REVISION_CONFLICT')
            self.assertTrue(post('backlog/list', {})['tasks'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
            app.WORKSPACE = previous


if __name__ == '__main__':
    unittest.main()
