import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
from domain import LayoutError, OUTSIDE, cell_map, connected, inspect_selection, new_project, validate_layout, value
from commands import Editor
from storage import encode, export_layout, fingerprint, load_project, save_project

def rect(c0,r0,c1,r1):
    return [dict(col=c,row=r) for r in range(r0,r1) for c in range(c0,c1)]

class EditorTests(unittest.TestCase):
    def setUp(self): self.e=Editor(new_project('中文仓库',20,10))
    def cmd(self,kind,**payload):
        return self.e.apply_command(dict(type=kind,base_revision=self.e.layout['revision'],payload=payload))
    def paint(self,cells,tid='T_GROUND',**kw): return self.cmd('paint_terrain',cells=cells,terrain_id=tid,**kw)
    def zone(self,cells,zid='Z1'):
        self.cmd('upsert_zone',zone=dict(id=zid,name='收货区',category='receiving',color='#FBBF24'))
        return self.cmd('assign_zone',cells=cells,zone_id=zid)
    def test_V01_V02_area_and_half_open_rectangle(self):
        self.assertEqual(self.e.layout['grid']['columns']*self.e.layout['grid']['rows'],200)
        self.paint(rect(2,3,7,7)); self.assertEqual(len(self.e.layout['cells']),20)
        self.assertEqual(inspect_selection(self.e.layout,rect(2,3,7,7))['area_m2'],20)
    def test_V04_invalid_coordinates_are_atomic(self):
        for c,r in [(20,0),(0,10),(-1,0),(0,-1)]:
            result=self.paint([dict(col=0,row=0),dict(col=c,row=r)])
            self.assertEqual(result['issues'][0]['code'],'OUT_OF_BOUNDS')
            self.assertEqual(self.e.layout['cells'],[])
    def test_V05_V16_history_revision_noop_and_branch(self):
        initial=fingerprint(self.e.project); self.paint(rect(0,0,10,1))
        self.assertEqual(len(self.e.past),1); self.e.history()
        self.assertEqual(fingerprint(self.e.project),initial); self.assertEqual(self.e.layout['revision'],2)
        self.e.history(True); self.assertEqual(len(self.e.layout['cells']),10)
        self.assertFalse(self.paint(rect(0,0,10,1))['applied'])
        self.e.history(); self.paint(rect(1,2,2,3)); self.assertFalse(self.e.future)
    def test_V06_V07_V08_zone_area_and_erase(self):
        region=rect(2,3,7,7); self.paint(region); self.paint(region[:2],'T_OBSTACLE'); self.zone(region)
        s=inspect_selection(self.e.layout,region)
        self.assertEqual(s['area_m2'],20); self.assertEqual(s['terrain_counts']['T_OBSTACLE'],2)
        self.cmd('assign_zone',cells=region,zone_id=None); self.assertTrue(all(v['zone_id'] is None for v in self.e.layout['cells']))
        self.e.history(); self.assertEqual(self.paint(region,'T_OUTSIDE')['issues'][0]['code'],'ZONE_OVERLAP')
        self.paint(region,'T_OUTSIDE',outside_zone_policy='clear'); self.assertFalse(self.e.layout['cells'])
        self.e.history(); self.assertEqual(len(self.e.layout['cells']),20)
        self.assertTrue(all(v['zone_id']=='Z1' for v in self.e.layout['cells']))
    def test_V09_four_neighbors(self):
        self.paint([dict(col=0,row=0),dict(col=1,row=1)])
        self.assertEqual(connected(self.e.layout,(0,0),'terrain'),[dict(col=0,row=0)])
    def test_V10_overlap(self):
        region=rect(0,0,2,2); self.paint(region); self.zone(region); self.zone([], 'Z2')
        r=self.cmd('assign_zone',cells=region,zone_id='Z2'); self.assertEqual(r['issues'][0]['code'],'ZONE_OVERLAP')
        self.cmd('assign_zone',cells=region,zone_id='Z2',overlap_policy='replace'); self.assertTrue(all(v['zone_id']=='Z2' for v in self.e.layout['cells']))
    def test_V11_move_overlap_and_conflict(self):
        region=rect(0,0,3,1); self.paint(region); self.paint(rect(1,0,2,1),'T_WALL')
        self.cmd('move_selection',cells=region,delta_col=1,delta_row=0)
        m=cell_map(self.e.layout); self.assertEqual(value(m,(0,0)),(OUTSIDE,None)); self.assertEqual(m[(2,0)][0],'T_WALL')
        self.e.history(); self.assertEqual(cell_map(self.e.layout)[(1,0)][0],'T_WALL')
        self.assertEqual(self.cmd('move_selection',cells=region,delta_col=-1,delta_row=0)['issues'][0]['code'],'OUT_OF_BOUNDS')
    def test_V12_all_commands_respect_cascaded_locks(self):
        region=rect(0,0,1,1); self.paint(region); self.zone(region)
        result=self.e.apply_command(dict(type='paint_terrain',base_revision=self.e.layout['revision'],payload=dict(cells=region,terrain_id=OUTSIDE,outside_zone_policy='clear')),['zones'])
        self.assertEqual(result['issues'][0]['code'],'LAYER_LOCKED'); self.assertEqual(self.e.layout['cells'][0]['zone_id'],'Z1')
    def test_V13_V18_BOM_chinese_path_and_snapshot(self):
        self.paint(rect(2,3,7,7)); self.zone(rect(2,3,7,7))
        with tempfile.TemporaryDirectory(prefix='中文路径_') as d:
            path=Path(d)/'仓库方案.json'; save_project(self.e.project,path)
            restored=load_project(b'\xef\xbb\xbf'+path.read_bytes()); self.assertEqual(restored,self.e.project)
        snap=export_layout(self.e.project); self.assertEqual(validate_layout(json.loads(encode(snap))['layout']),[])
        self.assertNotIn('editor_state',snap)
    def test_V14_invalid_load(self):
        self.paint(rect(0,0,1,1)); p=deepcopy(self.e.project)
        cases=[('DUPLICATE_CELL',lambda p:p['layout']['cells'].append(deepcopy(p['layout']['cells'][0]))),
               ('UNKNOWN_TERRAIN',lambda p:p['layout']['cells'][0].update(terrain_id='wrong')),
               ('UNKNOWN_ZONE',lambda p:p['layout']['cells'][0].update(zone_id='wrong')),
               ('UNSUPPORTED_VERSION',lambda p:p.update(schema_version='9'))]
        for code,mutate in cases:
            bad=deepcopy(p); mutate(bad)
            with self.assertRaises(LayoutError) as err: load_project(encode(bad))
            self.assertEqual(err.exception.issue['code'],code)
    def test_V15_crop_and_undo(self):
        self.paint(rect(19,9,20,10)); self.e.layout['annotations']=[dict(id='A1',text='预留位',anchor=dict(col=19,row=9))]
        self.assertEqual(self.cmd('resize_grid',columns=5,rows=5)['issues'][0]['code'],'CROP_REQUIRED')
        self.cmd('resize_grid',columns=5,rows=5,crop_policy='discard'); self.assertFalse(self.e.layout['cells']); self.assertFalse(self.e.layout['annotations'])
        self.e.history(); self.assertEqual(self.e.layout['grid']['columns'],20); self.assertEqual(len(self.e.layout['annotations']),1)
    def test_V17_exact_task_example(self):
        self.e=Editor(load_project(Path('examples/任务书5乘3.json').read_bytes()))
        self.assertEqual(len(self.e.layout['cells']),4)
        self.paint([dict(col=1,row=1),dict(col=2,row=1)])
        self.assertEqual(len(self.e.layout['cells']),6); self.assertEqual(sum(v['zone_id']=='Z01' for v in self.e.layout['cells']),2)
    def test_V19_save_failure_preserves_previous_file(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'方案.json'; save_project(self.e.project,path); old=path.read_bytes()
            self.paint(rect(0,0,1,1))
            with patch('storage.os.replace',side_effect=OSError('模拟磁盘失败')):
                with self.assertRaises(LayoutError) as err: save_project(self.e.project,path)
            self.assertEqual(err.exception.issue['code'],'SAVE_FAILED'); self.assertEqual(path.read_bytes(),old)
            self.assertEqual(len(self.e.layout['cells']),1); self.assertEqual(len(list(Path(d).glob('*.tmp'))),0)
    def test_stale_revision_and_unknown_terrain_rejected(self):
        self.paint(rect(0,0,1,1)); before=deepcopy(self.e.project)
        r=self.e.apply_command(dict(type='paint_terrain',base_revision=0,payload=dict(cells=rect(0,0,1,1),terrain_id='T_WALL')))
        self.assertEqual(r['issues'][0]['code'],'REVISION_CONFLICT'); self.assertEqual(self.e.project,before)
        self.assertEqual(self.paint(rect(1,0,2,1),'bad')['issues'][0]['code'],'UNKNOWN_TERRAIN')

if __name__=='__main__': unittest.main()
