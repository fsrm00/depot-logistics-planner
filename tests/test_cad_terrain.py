import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from cad_terrain import rasterize_reference
from domain import new_project
from storage import encode, load_project


def fixture():
    project = new_project('中文测试图', 12, 8)
    paths = [dict(id='边界', points=[[0, 0], [10, 0], [10, 7], [0, 7], [0, 0]]),
             dict(id='墙', points=[[2, 0], [3, 0], [3, 7], [2, 7], [2, 0]]),
             dict(id='小断口', points=[[4, 1], [7, 1], [7, 5], [4, 5], [4, 1.05]]),
             dict(id='洞', points=[[5, 2], [6, 2], [6, 3], [5, 3], [5, 2]])]
    project['layout']['cells'] = [dict(col=11, row=7, terrain_id='T_WALL', zone_id=None)]
    project['layout']['extensions'] = {'drawing_geometry': {'fitting_layers': [
        dict(id='测试', paths=paths)]}}
    return project


def rule(identifier, terrain, **kwargs):
    return dict(id=identifier, terrain_id=terrain, **kwargs)


class TerrainConversionTests(unittest.TestCase):
    def test_corridor_is_between_edges_not_in_work_islands(self):
        p = new_project('双边线', 22, 15)
        p['layout']['extensions'] = {'drawing_geometry': {'fitting_layers': [dict(id='passage', paths=[
            dict(id='上作业区', points=[[1, 1], [21, 1], [21, 6], [1, 6], [1, 1]]),
            dict(id='下作业区', points=[[1, 9], [21, 9], [21, 14], [1, 14], [1, 9]])])]}}
        config = dict(version='0.1', rules=[rule('双边线通道', 'T_AISLE', mode='between_edges',
                      match={'group': 'passage'}, min_width_m=2.5, max_width_m=3.5)])
        result, report = rasterize_reference(p, config)
        keys = {(c['col'], c['row']) for c in result['layout']['cells']}
        self.assertEqual(keys, {(c, r) for c in range(1, 21) for r in (6, 7, 8)})
        self.assertNotIn((10, 3), keys)
        self.assertNotIn((10, 11), keys)
        self.assertTrue(report['rules'][0]['edge_pairs'])
        config['rules'][0]['junction_radius_m'] = 1.75
        joined, _ = rasterize_reference(p, config)
        self.assertEqual({(c['col'], c['row']) for c in joined['layout']['cells']}, keys)

    def test_pairing_does_not_jump_intermediate_edge(self):
        from cad_corridor import paired_edge_bands
        shape, _ = paired_edge_bands([dict(points=[[0, y], [10, y]]) for y in (0, 1, 3)], 2.5, 3.5)
        self.assertTrue(shape.is_empty)

    def test_five_types_precedence_empty_and_source_preservation(self):
        original = fixture()
        before = encode(original)
        config = dict(version='0.1', rules=[
            rule('地面', 'T_GROUND', match={'feature_ids': ['边界']}),
            rule('通道', 'T_AISLE', match={'feature_ids': ['小断口']}, mode='enclosed', gap_m=.1),
            rule('墙', 'T_WALL', match={'feature_ids': ['墙']}),
            rule('障碍', 'T_OBSTACLE', polygon_m=[[8, 2], [9, 2], [9, 3], [8, 3]], source_ref='测试坑区'),
            rule('场外', 'T_OUTSIDE', polygon_m=[[0, 0], [1, 0], [1, 1], [0, 1]], source_ref='测试剔除')])
        result, report = rasterize_reference(original, config)
        cells = {(c['col'], c['row']): c['terrain_id'] for c in result['layout']['cells']}
        self.assertNotIn((11, 7), cells)
        self.assertNotIn((0, 0), cells)
        self.assertEqual(cells[1, 1], 'T_GROUND')
        self.assertEqual(cells[4, 2], 'T_AISLE')
        self.assertEqual(cells[2, 2], 'T_WALL')
        self.assertEqual(cells[8, 2], 'T_OBSTACLE')
        self.assertTrue(all(n > 0 for n in report['terrain_counts'].values()))
        self.assertEqual(report['inherited_cell_count'], 0)
        self.assertEqual(len(report['rules'][1]['bridges']), 1)
        self.assertEqual(encode(original), before)
        self.assertEqual(result['layout']['extensions']['drawing_geometry'],
                         original['layout']['extensions']['drawing_geometry'])
        self.assertEqual(load_project(encode(result)), result)

    def test_no_bridge_above_limit_and_no_assumed_open_width(self):
        p = fixture()
        r = rule('不补大缺口', 'T_GROUND', match={'feature_ids': ['小断口']}, mode='enclosed', gap_m=.01)
        result, report = rasterize_reference(p, dict(version='0.1', rules=[r]))
        self.assertEqual(result['layout']['cells'], [])
        self.assertGreater(report['rules'][0]['unused_line_length_m'], 0)
        r['mode'] = 'stroke'
        with self.assertRaises(ValueError):
            rasterize_reference(p, dict(version='0.1', rules=[r]))

    def test_holes_and_touch_only_edges(self):
        p = fixture()
        paths = p['layout']['extensions']['drawing_geometry']['fitting_layers'][0]['paths']
        paths[3]['id'] = paths[0]['id']
        r = rule('面含洞', 'T_OBSTACLE', match={'feature_ids': ['边界']})
        result, _ = rasterize_reference(p, dict(version='0.1', rules=[r]))
        keys = {(c['col'], c['row']) for c in result['layout']['cells']}
        self.assertNotIn((5, 2), keys)
        self.assertNotIn((10, 2), keys)
        self.assertIn((4, 2), keys)

    def test_stroke_and_bad_selector(self):
        p = fixture()
        p['layout']['extensions']['drawing_geometry']['fitting_layers'][0]['paths'] = [
            dict(id='中心线', points=[[1, 2], [6, 2]])]
        config = dict(version='0.1', rules=[rule('定宽', 'T_AISLE', mode='stroke', width_m=2,
                                               match={'feature_ids': ['中心线']})])
        result, _ = rasterize_reference(p, config)
        self.assertEqual(len(result['layout']['cells']), 10)
        config['rules'][0]['match'] = {'cad_layre': '拼错'}
        with self.assertRaises(ValueError):
            rasterize_reference(p, config)

    def test_trace_wall_without_inventing_width(self):
        p = fixture()
        p['layout']['extensions']['drawing_geometry']['fitting_layers'][0]['paths'] = [
            dict(id='开放墙线', points=[[1.2, 2.2], [6.7, 2.2]])]
        config = dict(version='0.1', rules=[rule('墙线落格', 'T_WALL', mode='trace',
                                               match={'feature_ids': ['开放墙线']})])
        result, _ = rasterize_reference(p, config)
        self.assertEqual({(c['col'], c['row']) for c in result['layout']['cells']},
                         {(c, 2) for c in range(1, 7)})
        p['layout']['extensions']['drawing_geometry']['fitting_layers'][0]['paths'][0]['points'] = [[2, 1], [2, 6]]
        result, _ = rasterize_reference(p, config)
        self.assertEqual({(c['col'], c['row']) for c in result['layout']['cells']},
                         {(c, r) for c in (1, 2) for r in range(1, 6)})

    def test_chinese_bom_cli_and_refuse_overwrite(self):
        with TemporaryDirectory(prefix='中文转换-') as folder:
            root = Path(folder)
            source, rules, output = [root / name for name in ['原图.json', '规则.json', '新图.json']]
            source.write_text(encode(fixture()), encoding='utf-8-sig')
            rules.write_text(json.dumps(dict(version='0.1', rules=[rule('地面', 'T_GROUND',
                                  match={'feature_ids': ['边界']})]), ensure_ascii=False), encoding='utf-8-sig')
            command = [sys.executable, '-X', 'utf8', 'tools/rasterize_cad_reference.py',
                       '--input', str(source), '--rules', str(rules), '--output', str(output)]
            first = subprocess.run(command, capture_output=True, timeout=15)
            self.assertEqual(first.returncode, 0, first.stderr.decode('utf-8'))
            saved = output.read_bytes()
            self.assertEqual(load_project(saved)['name'], '新图')
            second = subprocess.run(command, capture_output=True, timeout=15)
            self.assertNotEqual(second.returncode, 0)
            self.assertEqual(output.read_bytes(), saved)
            self.assertTrue(source.read_bytes().startswith(b'\xef\xbb\xbf'))


if __name__ == '__main__':
    unittest.main()
