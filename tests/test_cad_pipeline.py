import base64
from copy import deepcopy
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cad_workbench import CadWorkbench, modules, raw_json


ROOT = Path(__file__).resolve().parents[1]


def fixture():
    def feature(identifier, points):
        return dict(id=identifier, label='aisle_reference', plane_m=0,
                    geometry=dict(type='polyline', points=points, closed=False),
                    source_ref=dict(handle=identifier, layer='通道边线', type='LWPOLYLINE',
                                    rule_id=identifier, instance_path=[]), basis='合成用例')
    return dict(format='StandardDrawing',version='0.1',name='处置流合成图',
                source=dict(file_name='合成图.dwg',sha256='a'*64),inventory_sha256='b'*64,mapping_sha256='c'*64,
                frame=dict(unit='m',x_axis='right',y_axis='down',extent_m=[22,15]),
                calibration=dict(origin_wcs=[0,15],meters_per_unit=1,basis='合成标定',
                                 independent_check=dict(source_ref='测试尺寸',drawing_units=15,expected_m=15,tolerance_m=.01)),
                features=[feature('上边线',[[1,5],[21,5]]),feature('下边线',[[1,8],[21,8]])],issues=[])


class CadPipelineTests(unittest.TestCase):
    def test_saved_script_output_then_agent_repair(self):
        from domain import LayoutError
        with TemporaryDirectory(prefix='中间层处置-') as directory, patch('cad_workbench.modules', lambda _: modules(ROOT)):
            wb = CadWorkbench(ROOT)
            wb.root = Path(directory)
            standard = fixture()
            state = wb.load(dict(standard_b64=base64.b64encode(raw_json(standard)).decode()))
            reference = dict(id=state['id'],revision=state['revision'])
            result = wb.process(dict(**reference,output_kind='reference'))
            packet = dict(format='CadFittingLayers', version='0.1', source=standard['source'],
                          workspace_id=state['id'],revision=state['revision'],result_id=result['result_id'],
                          frame=standard['frame'],calibration=standard['calibration'],
                          layers=[dict(id='passage',name='通道',features=standard['features'])])
            generated = wb.fitting_generate(dict(**reference,result_id=result['result_id'],packet=packet))
            output = Path(generated['path'])
            raw = output.read_bytes()
            self.assertTrue(output.is_file())
            self.assertEqual(generated['repair_task']['input_sha256'],hashlib.sha256(raw).hexdigest())
            self.assertEqual(generated['project']['layout']['extensions']['cad_pipeline']['script_stage'],'complete')
            cells = {(c['col'],c['row']) for c in generated['project']['layout']['cells']}
            self.assertIn((10,6), cells)
            self.assertNotIn((10,3), cells)
            plan = dict(format='CadAgentRepairPlan',version='0.1',input_sha256=hashlib.sha256(raw).hexdigest(),
                        repairs=[dict(id='测试端部补格',terrain_id='T_AISLE',expected_terrain_id='T_OUTSIDE',
                                      cells=[dict(col=0,row=6)],source_refs=['合成测试端部'],basis='仅验证流程，非现场',
                                      classification='inferred_from_drawing')],unresolved=[])
            repaired = wb.dispatch('apply-output-repair',dict(**reference,result_id=wb.result['result_id'],plan=plan))
            self.assertEqual(repaired['repair_report']['changed_cell_count'],1)
            self.assertEqual(output.read_bytes(),raw)
            self.assertTrue(Path(repaired['path']).is_file())
            self.assertEqual(repaired['project']['layout']['extensions']['cad_pipeline']['agent_stage'],'repaired_pending_review')
            with self.assertRaises(LayoutError):
                wb.dispatch('apply-output-repair',dict(**reference,result_id=wb.result['result_id'],plan=deepcopy(plan)))


if __name__ == '__main__':
    unittest.main()
