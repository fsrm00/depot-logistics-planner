"""Exercise the CAD skill through its CLI and the production MapDraft importer."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from check_runtime import ROOT


SKILL = ROOT / 'skills' / 'warehouse-map-import' / 'scripts'


def rect(handle, layer, bounds):
    x, y, u, v = bounds
    vertices = ' '.join(f'(10 {a} {b})' for a, b in [(x, y), (u, y), (u, v), (x, v)])
    return f'((0 . "LWPOLYLINE") (5 . "{handle}") (8 . "{layer}") (70 . 1) {vertices})'


def check(root):
    source = root / '模拟车间.dwg.fixture'
    source.write_text('模拟 DWG 输入，仅用于取数契约测试', encoding='utf-8')
    raw = root / '模拟CAD提取.txt'
    raw.write_text('\n'.join([
        '("HEADER" "25.1" 4)', '("LAYER" "总图边界" 0 7)', '("LAYER" "杂项" 0 7)', '("LAYER" "开口" 0 7)',
        rect('10', '总图边界', (0, 0, 8000, 6000)),
        rect('11', '杂项', (3000, 2000, 4000, 6000)),
        rect('12', '杂项', (3000, 0, 4000, 1000)),
        rect('13', '杂项', (5000, 3000, 6000, 4000)),
        '((0 . "LINE") (5 . "14") (8 . "杂项") (10 0 0 0) (11 2000 2000 0))',
        '((0 . "TEXT") (5 . "15") (8 . "杂项") (10 1000 1000 0) (1 . "接货工位"))',
        '((0 . "TEXT") (5 . "16") (8 . "杂项") (10 2000 1000 0) (1 . "库区文字"))',
        rect('17', '开口', (3000, 1000, 4000, 2000)),
        '("END" 8)',
    ]) + '\n', encoding='utf-8-sig')

    def invoke(script, *args, expected=0):
        run = subprocess.run([sys.executable, '-X', 'utf8', '-B', '-u', str(script), *map(str, args)],
                             cwd=ROOT, capture_output=True, text=True, encoding='utf-8')
        assert run.returncode == expected, (run.returncode, run.stdout, run.stderr)
        return run

    inv = root / '图层清单.json'
    invoke(SKILL / 'cad_inventory.py', '--source', source, '--extract', raw, '--output', inv)
    rules = [
        {'id': 'boundary', 'match': {'layer': '总图边界'}, 'label': 'ground', 'basis': '小样明确的库房内边界'},
        {'id': 'mixed', 'match': {'layer': '杂项'}, 'label': 'reference'},
        {'id': 'wall', 'match': {'layer': '杂项', 'type': 'LWPOLYLINE'}, 'label': 'wall'},
        {'id': 'candidate', 'match': {'id': '13'}, 'label': 'column_candidate'},
        {'id': 'route', 'match': {'id': '14'}, 'label': 'route_reference'},
        {'id': 'station', 'match': {'id': '15'}, 'label': 'station', 'name': '接货工位'},
        {'id': 'text', 'match': {'id': '16'}, 'label': 'drawing_label'},
        {'id': 'opening', 'match': {'layer': '开口'}, 'label': 'opening'},
    ]
    mapping = dict(version='0.1', name='混合图层小样',
                   inventory_sha256=hashlib.sha256(inv.read_bytes()).hexdigest(), rules=rules,
                   grid=dict(origin_wcs=[0, 6000], columns=8, rows=6, meters_per_unit=0.001,
                             basis='小样横向 8000 单位等于 8 米',
                             independent_check=dict(source_ref='小样纵向', drawing_units=6000,
                                                    expected_m=6, tolerance_m=0.01)))

    def run_map(name, config, expected=0, inventory=inv):
        config_path = root / f'{name}规则.json'
        config_path.write_text(json.dumps(config, ensure_ascii=False), encoding='utf-8-sig')
        report, draft = [root / f'{name}{kind}.json' for kind in ('报告', '草稿')]
        invoke(SKILL / 'cad_map.py', '--inventory', inventory, '--mapping', config_path,
               '--report', report, '--draft', draft, expected=expected)
        if expected:
            assert not draft.exists()
        return report, draft

    report, draft = run_map('正例', mapping)
    repeat_report, repeat_draft = run_map('重跑', mapping)
    assert report.read_bytes() == repeat_report.read_bytes() and draft.read_bytes() == repeat_draft.read_bytes()
    decisions = {d['id']: d for d in json.loads(report.read_bytes())['decisions']}
    assert decisions['11']['rule_ids'] == ['wall'] and decisions['13']['label'] == 'column_candidate'
    assert decisions['14']['label'] == 'route_reference'
    standard = root / '标准图形数据.json'
    standard_report = root / '标准化报告.json'
    invoke(SKILL / 'cad_map.py', '--inventory', inv, '--mapping', root / '正例规则.json',
           '--report', standard_report, '--standard', standard)
    drawing = json.loads(standard.read_bytes())
    assert drawing['format'] == 'StandardDrawing' and drawing['frame']['extent_m'] == [8, 6]
    by_id = {feature['id']: feature for feature in drawing['features']}
    assert by_id['11']['geometry']['bounds'] == [3, 0, 4, 4]
    assert by_id['17']['label'] == 'opening' and by_id['17']['source_ref']['handle'] == '17'
    standalone = root / '独立转换'
    standalone.mkdir()
    handoff = standalone / '交接.json'
    handoff.write_bytes(standard.read_bytes())
    split_report, split_draft = standalone / '转换报告.json', standalone / 'MapDraft.json'
    converter = SKILL / 'standard_to_map_draft.py'
    invoke(converter, '--standard', handoff, '--report', split_report, '--draft', split_draft)
    assert split_draft.read_bytes() == draft.read_bytes()
    assert json.loads(split_report.read_bytes())['opening_checks']['17'] == dict(
        adjacent_wall_ids=['11', '12'], obstacle_overlap_spans=[])

    obstruction = json.loads(standard.read_bytes())
    pillar = next(feature for feature in obstruction['features'] if feature['id'] == '13')
    pillar.update(label='column', geometry=dict(type='rect', bounds=[3, 4, 4, 5]))
    column_path = standalone / '门洞内物件.json'
    column_path.write_text(json.dumps(obstruction, ensure_ascii=False), encoding='utf-8')
    column_report = standalone / '门洞内物件报告.json'
    invoke(converter, '--standard', column_path, '--report', column_report,
           '--draft', standalone / '门洞内物件草稿.json')
    assert json.loads(column_report.read_bytes())['opening_checks']['17']['obstacle_overlap_spans']

    def check_blocked(name, change, expected_message):
        invalid_drawing = json.loads(standard.read_bytes())
        change(invalid_drawing)
        path = standalone / f'{name}.json'
        path.write_text(json.dumps(invalid_drawing, ensure_ascii=False), encoding='utf-8-sig')
        invalid_report = standalone / f'{name}报告.json'
        invalid_draft = standalone / f'{name}草稿.json'
        invoke(converter, '--standard', path, '--report', invalid_report, '--draft', invalid_draft, expected=2)
        assert expected_message in invalid_report.read_text(encoding='utf-8') and not invalid_draft.exists()

    check_blocked('无溯源', lambda data: data['features'][0]['source_ref'].update(handle=''), 'FEATURE_SOURCE_INVALID')
    check_blocked('疑点未解决', lambda data: data['issues'].append(dict(code='VERIFY', blocking=True)),
                  'STANDARD_HAS_BLOCKING_ISSUES')
    check_blocked('门洞被墙覆盖', lambda data: data['features'][-1]['geometry'].update(bounds=[3, 3, 4, 5]),
                  'OPENING_NOT_PRESERVED')
    importer = ROOT / 'tools' / 'import_map_draft.py'
    project_path = root / '可编辑画板.json'
    invoke(importer, '--input', split_draft, '--cad-report', split_report, '--output', project_path)
    project = json.loads(project_path.read_bytes())['layout']
    cells = {(item['col'], item['row']): item['terrain_id'] for item in project['cells']}
    assert cells[(3, 3)] == 'T_WALL' and cells[(3, 4)] == 'T_GROUND' and cells[(3, 5)] == 'T_WALL'
    assert cells[(5, 2)] == 'T_GROUND' and project['annotations'][0]['text'] == '接货工位'
    assert project['annotations'][1]['kind'] == 'drawing_label'
    trace = project['extensions']['map_import']['cad']
    assert trace['report_sha256'] == hashlib.sha256(split_report.read_bytes()).hexdigest()
    assert trace['standard_sha256'] == hashlib.sha256(standard.read_bytes()).hexdigest()
    assert {'11', '12', '15', '17'} <= trace['feature_grid_spans'].keys() and '13' not in trace['feature_grid_spans']
    invalid = root / '篡改草稿.json'
    invalid.write_bytes(draft.read_bytes() + b' ')
    failure = invoke(importer, '--input', invalid, '--cad-report', report,
                     '--output', root / '拦截的画板.json', expected=1)
    assert 'CAD_REPORT_MISMATCH' in failure.stderr
    conflict_report, _ = run_map('同级冲突', dict(mapping, rules=rules + [
        dict(id='conflict', match=dict(layer='杂项', type='LWPOLYLINE'), label='obstacle')]), expected=2)
    assert 'CONFLICT' in conflict_report.read_text(encoding='utf-8')
    unmatched_report, _ = run_map('未匹配', dict(mapping, rules=rules[1:]), expected=2)
    assert 'UNMATCHED' in unmatched_report.read_text(encoding='utf-8')
    grid = dict(mapping['grid'], meters_per_unit=0.0254)
    unit_report, _ = run_map('单位冲突', dict(mapping, grid=grid), expected=2)
    assert 'CALIBRATION_CHECK_FAILED' in unit_report.read_text(encoding='utf-8')
    external = json.loads(inv.read_bytes())
    external['references'] = [dict(name='缺失图纸')]
    xinv = root / '含外参清单.json'
    xinv.write_text(json.dumps(external, ensure_ascii=False), encoding='utf-8')
    xref_report, _ = run_map('外参未核', dict(mapping, inventory_sha256=hashlib.sha256(xinv.read_bytes()).hexdigest()),
                             expected=2, inventory=xinv)
    assert 'XREF_UNINSPECTED' in xref_report.read_text(encoding='utf-8')
    allowed_report, allowed_draft = run_map(
        '外参在范围外',
        dict(mapping, inventory_sha256=hashlib.sha256(xinv.read_bytes()).hexdigest(),
             xref_exclusions={'缺失图纸': '小样的外参在另一个楼层'}),
        inventory=xinv)
    invoke(importer, '--input', allowed_draft, '--cad-report', allowed_report, '--output', root / '排除外参画板.json')
    broken = json.loads(inv.read_bytes())
    del broken['layers'][0]['on']
    binv = root / '图层状态缺失.json'
    binv.write_text(json.dumps(broken, ensure_ascii=False), encoding='utf-8')
    layer_report, _ = run_map('图层状态缺失', dict(mapping, inventory_sha256=hashlib.sha256(binv.read_bytes()).hexdigest()),
                              expected=2, inventory=binv)
    assert 'LAYER_STATE_UNKNOWN' in layer_report.read_text(encoding='utf-8')
    scope_report, _ = run_map('抽样仅审阅', dict(mapping, entity_ids=['10', '11']), expected=2)
    assert json.loads(scope_report.read_bytes())['scope']['excluded_by_layer'] == {
        '杂项': {'LINE': 1, 'LWPOLYLINE': 2, 'TEXT': 2}, '开口': {'LWPOLYLINE': 1}}
    blocks = json.loads(inv.read_bytes())
    blocks['entities'].append(dict(id='18', layer='杂项', type='INSERT', geometry=None))
    blocks_inv = root / '含块引用清单.json'
    blocks_inv.write_text(json.dumps(blocks, ensure_ascii=False), encoding='utf-8')
    blocks_config = dict(mapping, inventory_sha256=hashlib.sha256(blocks_inv.read_bytes()).hexdigest())
    blocks_report, _ = run_map('未核块', blocks_config, expected=2, inventory=blocks_inv)
    assert 'BLOCK_USE_UNREVIEWED' in blocks_report.read_text(encoding='utf-8')
    truncated = root / '模拟CAD提取_缺尾.txt'
    truncated.write_text(raw.read_text(encoding='utf-8-sig').removesuffix('("END" 8)\n'), encoding='utf-8')
    invoke(SKILL / 'cad_inventory.py', '--source', source, '--extract', truncated,
           '--output', root / '拦截的不完整清单.json', expected=2)
    print('CAD 小样通过：标准接口独立交接、字节一致、画板回读、门洞、中文 BOM、溯源及异常拦截')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    check(args.output)
