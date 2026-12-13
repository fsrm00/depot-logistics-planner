"""Check real DXF geometry, nested inserts and polygon projection through the CAD skill."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys

import ezdxf

from check_runtime import ROOT


SKILL = ROOT / 'skills' / 'warehouse-map-import/scripts'


def fixture(path):
    drawing = ezdxf.new('R2018', units=4)
    for layer in ('建筑底板', '柱', '测绘曲线'):
        drawing.layers.new(layer)
    model = drawing.modelspace()
    model.add_lwpolyline([(0, 0), (10000, 0), (10000, 8000), (0, 8000)],
                         close=True, dxfattribs={'layer': '建筑底板'})
    size = 900 / math.sqrt(2)
    detail = drawing.blocks.new('柱轮廓')
    outline = detail.add_lwpolyline([(-size, -size), (size, -size), (size, size), (-size, size)], close=True)
    group = drawing.blocks.new('柱组')
    inner = group.add_blockref('柱轮廓', (1000, 0), dxfattribs={'rotation': 45})
    attribute = inner.add_attrib('MARK', '柱标', (1000, 200))
    first = model.add_blockref('柱组', (5500, 2500), dxfattribs={'layer': '柱', 'rotation': 90})
    second = model.add_blockref('柱组', (2500, 500), dxfattribs={'layer': '柱', 'rotation': 90})
    curve = model.add_lwpolyline([(1000, 7000, 1), (3000, 7000, 0)], format='xyb',
                                 dxfattribs={'layer': '测绘曲线', 'const_width': 30})
    drawing.saveas(path)
    return first.dxf.handle, second.dxf.handle, inner.dxf.handle, outline.dxf.handle, curve.dxf.handle, attribute.dxf.handle


def check(folder):
    fixture_path = folder / '旋转块和圆弧.dxf'
    first, second, inner, outline, curve, attribute = fixture(fixture_path)

    def invoke(script, *args):
        result = subprocess.run([sys.executable, '-X', 'utf8', '-B', str(script), *map(str, args)],
                                cwd=ROOT, capture_output=True, text=True, encoding='utf-8')
        assert result.returncode == 0, (result.stdout, result.stderr)

    inventory = folder / '图层实体清单.json'
    invoke(SKILL / 'cad_dxf_inventory.py', '--source', fixture_path, '--dxf', fixture_path,
           '--expand-layer', '柱', '--curve-tolerance', 10, '--output', inventory)
    data = json.loads(inventory.read_bytes())
    assert not data['issues']
    entities = {entry['id']: entry for entry in data['entities']}
    instance = entities[f'{first}/{inner}/{outline}']
    other = entities[f'{second}/{inner}/{outline}']
    assert instance['handle'] == other['handle'] == outline
    assert instance['layer'] == '柱' and instance['original_layer'] == '0'
    assert instance['instance_path'] == [first, inner]
    assert entities[f'{first}/{inner}/{attribute}']['geometry']['at'] == [5300, 3500]
    curve_points = entities[curve]['geometry']['points']
    assert entities[curve]['geometry']['centerline_only']
    assert len(curve_points) > 4 and all(abs(math.hypot(x - 2000, y - 7000) - 1000) < 1
                                        for x, y in curve_points)
    rules = dict(
        version='0.1', name='旋转块和圆弧原图测试',
        inventory_sha256=hashlib.sha256(inventory.read_bytes()).hexdigest(),
        grid=dict(origin_wcs=[0, 8000], columns=10, rows=8, meters_per_unit=0.001,
                  basis='样图 10000 单位对应 10 m',
                  independent_check=dict(source_ref='样图纵向', drawing_units=8000,
                                         expected_m=8, tolerance_m=0.001)),
        rules=[
            dict(id='floor', match=dict(layer='建筑底板'), label='ground', basis='闭合的图示地面轮廓'),
            dict(id='column', match=dict(layer='柱', type='LWPOLYLINE'), label='column'),
            dict(id='block', match=dict(layer='柱', type='INSERT'), label='reference', reason='子实体已展开'),
            dict(id='attribute', match=dict(layer='柱', type='ATTRIB'), label='label_reference'),
            dict(id='curve', match=dict(layer='测绘曲线'), label='route_reference'),
        ],
    )
    mapping = folder / '映射规则.json'
    mapping.write_text(json.dumps(rules, ensure_ascii=False), encoding='utf-8')
    standard, draft, report = (folder / name for name in ('标准图形.json', '草稿.json', '转换报告.json'))
    invoke(SKILL / 'cad_map.py', '--inventory', inventory, '--mapping', mapping,
           '--standard', standard, '--report', folder / '分类报告.json')
    invoke(SKILL / 'standard_to_map_draft.py', '--standard', standard, '--draft', draft, '--report', report)
    project = folder / '可编辑画板.json'
    invoke(ROOT / 'tools/import_map_draft.py', '--input', draft, '--cad-report', report, '--output', project)
    cells = {(cell['col'], cell['row']) for cell in json.loads(project.read_bytes())['layout']['cells']
             if cell['terrain_id'] == 'T_OBSTACLE'}
    assert cells == {(x + dx, y + dy) for x, y in [(5, 4), (2, 6)]
                     for dx, dy in [(0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)]}, cells
    diagnostic = json.loads(report.read_bytes())['geometry_checks'][instance['id']]
    assert diagnostic['grid_area_m2'] == 5 and math.isclose(diagnostic['vector_area_m2'], 1.62)
    preview_draft, preview_report = folder / '对照草稿.json', folder / '对照报告.json'
    invoke(SKILL / 'standard_to_map_draft.py', '--standard', standard, '--draft', preview_draft,
           '--report', preview_report, '--reference-preview')
    preview = folder / '对照画板.json'
    invoke(ROOT / 'tools/import_map_draft.py', '--input', preview_draft, '--cad-report', preview_report,
           '--output', preview)
    layout = json.loads(preview.read_bytes())['layout']
    assert not layout['cells'] and not layout['annotations']
    assert layout['extensions']['drawing_geometry']['labels'][0]['text'] == '柱标'
    assert layout['extensions']['drawing_geometry']['routes']

    # Independent CAD layers can share one approved group. An actual gap must survive.
    combined = json.loads(standard.read_bytes())
    inputs = [
        ('道路甲', 'aisle_reference', '路缘', dict(type='line', points=[[0, 1], [2, 1]])),
        ('道路乙', 'aisle_reference', '路缘', dict(type='line', points=[[3, 1], [1, 1]])),
        ('道路乙', 'aisle_reference', '路缘', dict(type='line', points=[[6, 1], [7, 1]])),
        ('库区甲', 'zone', '同一区域', dict(type='rect', bounds=[7, 0, 9, 2])),
        ('库区乙', 'zone', '同一区域', dict(type='rect', bounds=[8, 0, 10, 2])),
    ]
    for index, (layer, label, name, geometry) in enumerate(inputs):
        identifier = 'extra-' + str(index)
        combined['features'].append(dict(id=identifier, label=label, name=name, merge_group=name, geometry=geometry, plane_m=0,
                                         source_ref=dict(handle=identifier, layer=layer, type='fixture',
                                                         rule_id=identifier, instance_path=[])))
    preclean = folder / '归并前.json'
    preclean.write_text(json.dumps(combined, ensure_ascii=False), encoding='utf-8-sig')
    clean, clean_report = folder / '归并后.json', folder / '归并报告.json'
    invoke(SKILL / 'clean_standard_drawing.py', '--standard', preclean, '--output', clean, '--report', clean_report)
    stats = {group['label']: group for group in json.loads(clean_report.read_bytes())['merges']}
    assert stats['aisle_reference']['measures'] == dict(metric='length_m', before=5, after=4)
    assert stats['zone']['measures'] == dict(metric='area_m2', before=8, after=6)
    assert {member['source_ref']['layer'] for member in stats['zone']['members']} == {'库区甲', '库区乙'}
    merged = {item['id']: item for item in json.loads(clean.read_bytes())['features']}
    assert len(merged[stats['aisle_reference']['id']]['geometry']['paths']) == 2
    draft, report = folder / '归并后草稿.json', folder / '归并后转换报告.json'
    invoke(SKILL / 'standard_to_map_draft.py', '--standard', clean, '--draft', draft, '--report', report)
    board = folder / '归并后画板.json'
    invoke(ROOT / 'tools/import_map_draft.py', '--input', draft, '--cad-report', report, '--output', board)
    layout = json.loads(board.read_bytes())['layout']
    assert [zone['name'] for zone in layout['zones']] == ['同一区域']
    assert sum(cell.get('zone_id') == stats['zone']['id'] for cell in layout['cells']) == 6
    assert len(layout['extensions']['map_import']['cad']['merged_sources'][stats['zone']['id']]) == 2
    print('真实 DXF 小图通过：旋转块实例、非包围盒投影、弧段近似、中文图层与画板回读')
    print('语义归并通过：跨层线重叠去重、空隙保留、分区并集、多源追溯及画板回读')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    check(args.output)
