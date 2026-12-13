from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from cad_agent_repair import apply_repair_plan
from domain import new_project
from storage import encode


class AgentRepairTests(unittest.TestCase):
    def setUp(self):
        self.project = new_project('中文修复图', 10, 10)
        self.project['layout']['cells'] = [dict(col=2, row=3, terrain_id='T_OBSTACLE', zone_id=None)]
        self.sha = hashlib.sha256(encode(self.project).encode('utf-8')).hexdigest()
        self.plan = dict(format='CadAgentRepairPlan', version='0.1', input_sha256=self.sha,
                         repairs=[dict(id='缺口', terrain_id='T_AISLE', expected_terrain_id='T_OUTSIDE',
                                       cells=[dict(col=1, row=3)], source_refs=['源图 #边线A / #边线B'],
                                       basis='两侧边线连续，量化遗漏一格', classification='inferred_from_drawing')],
                         unresolved=[dict(id='缺少边线', reason='无图面依据，不补')])

    def test_apply_tracks_changes_preserves_original_and_pending_items(self):
        before = deepcopy(self.project)
        result, report = apply_repair_plan(self.project, self.plan, self.sha)
        self.assertEqual(self.project, before)
        self.assertEqual(report['changed_cell_count'], 1)
        self.assertTrue(report['existing_cells_unchanged'])
        self.assertEqual(report['unresolved'], self.plan['unresolved'])
        self.assertEqual(report['repairs'][0]['changes'][0]['before'], 'T_OUTSIDE')
        self.assertEqual(len(result['layout']['cells']), 2)

    def test_wrong_version_source_missing_evidence_and_protected_cells(self):
        bad_plans = []
        plan = deepcopy(self.plan)
        plan['input_sha256'] = '0' * 64
        bad_plans.append(plan)
        plan = deepcopy(self.plan)
        plan['repairs'][0]['source_refs'] = []
        bad_plans.append(plan)
        plan = deepcopy(self.plan)
        plan['repairs'][0]['cells'] = [dict(col=2, row=3)]
        bad_plans.append(plan)
        plan = deepcopy(self.plan)
        plan['repairs'][0]['cells'] = [dict(col=10, row=3)]
        bad_plans.append(plan)
        for plan in bad_plans:
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                apply_repair_plan(self.project, plan, self.sha)

    def test_chinese_bom_cli_roundtrip(self):
        with TemporaryDirectory(prefix='中文Agent修复-') as folder:
            root = Path(folder)
            source, plan_path, output = [root / p for p in ('原图.json', '修复计划.json', '修复图.json')]
            source.write_text(encode(self.project), encoding='utf-8-sig')
            plan = deepcopy(self.plan)
            plan['input_sha256'] = hashlib.sha256(source.read_bytes()).hexdigest()
            plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding='utf-8-sig')
            command = [sys.executable, '-X', 'utf8', '-u', 'tools/apply_cad_agent_repair.py',
                       '--input', str(source), '--plan', str(plan_path), '--output', str(output)]
            result = subprocess.run(command, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8'))
            saved = output.read_bytes()
            self.assertEqual(json.loads(saved)['layout']['extensions']['cad_agent_repair']['changed_cell_count'], 1)
            result = subprocess.run(command, capture_output=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output.read_bytes(), saved)


if __name__ == '__main__':
    unittest.main()
