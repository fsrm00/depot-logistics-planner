"""Middle-layer native output: script conversion, then a separate Agent task."""
from copy import deepcopy
import json
from pathlib import Path

from cad_core.native import build_native_project
from cad_core.terrain import rasterize_reference
from core.domain_model import TERRAINS


def default_rules(packet):
    rules = []
    by_label = {}
    for group in packet['layers']:
        for feature in group['features']:
            by_label.setdefault(feature.get('label'), []).append(feature['id'])
    def add(identifier, labels, terrain, mode='fill', **options):
        ids = sorted({identifier for label in labels for identifier in by_label.get(label, [])})
        if ids:
            rules.append(dict(id=identifier, match=dict(feature_ids=ids), terrain_id=terrain,
                              mode=mode, **options))
    add('明确地面范围', ['ground'], 'T_GROUND')
    add('相邻通道边线之间', ['aisle_reference'], 'T_AISLE', 'between_edges',
        min_width_m=2.5, max_width_m=5.5, gap_m=.1, junction_radius_m=2.75)
    add('明确通道面', ['aisle'], 'T_AISLE')
    wall_labels = ['wall', 'wall_reference']
    add('闭合墙面', wall_labels, 'T_WALL')
    add('开放墙线', wall_labels, 'T_WALL', 'trace', open_only=True)
    add('柱和明确障碍', ['column', 'column_candidate', 'obstacle'], 'T_OBSTACLE')
    return dict(version='0.1', base='empty', rules=rules,
                note='脚本输出草稿；通道在双边线之间；随后由Agent对输出图纸整改')


def matching_profile(packet):
    directory = Path(__file__).resolve().parents[1] / 'cad_profiles'
    groups = {g['id'] for g in packet['layers']}
    for path in sorted(directory.glob('*.json')):
        profile = json.loads(path.read_text(encoding='utf-8-sig'))
        binding = profile['binding']
        calibration = packet['calibration']
        if (packet['source'].get('sha256') == binding['source_sha256'] and
                packet['frame']['extent_m'] == binding['extent_m'] and
                calibration.get('origin_wcs') == binding['origin_wcs'] and
                calibration.get('meters_per_unit') == binding['meters_per_unit'] and
                set(binding['required_groups']) <= groups):
            return profile
    return None


def build_script_output(packet, rules=None):
    # Retain the existing point-label interpretation. Terrain is rebuilt by the
    # integrated script; no cells or candidate area marks are inherited.
    reference, legacy = build_native_project(packet)
    profile = matching_profile(packet) if rules is None else None
    config = deepcopy(rules if rules is not None else profile['rules'] if profile else default_rules(packet))
    if config.get('base', 'empty') != 'empty':
        raise ValueError('中间层脚本输出从空白格网生成，转格规则base须为empty')
    if config['rules']:
        project, report = rasterize_reference(reference, config)
    else:
        project = reference
        project['layout']['cells'] = []
        project['layout']['extensions'].pop('map_marks', None)
        report = dict(format='CadTerrainRasterization', version='0.1', rules=[],
                      terrain_counts={t['id']: 0 for t in TERRAINS}, inherited_cell_count=0)
        grid = project['layout']['grid']
        report['terrain_counts']['T_OUTSIDE'] = grid['columns'] * grid['rows']
    layout = project['layout']
    layout['annotations'] = deepcopy(reference['layout']['annotations'])
    report.update(annotation_count=len(layout['annotations']), candidate_mark_count=0,
                  profile=profile['name'] if profile else 'custom' if rules is not None else 'default',
                  pending=deepcopy([p for p in legacy['pending'] if p['layer'] not in ('architecture', 'passage')]),
                  transport_review=dict(status='not_approved'))
    report['pending_count'] = len(report['pending'])
    report = json.loads(json.dumps(report, ensure_ascii=False, allow_nan=False))
    layout['extensions']['cad_native']['import_report'] = deepcopy(report)
    layout['extensions']['cad_pipeline'] = dict(version='0.1', script_stage='complete',
                                               agent_stage='pending_output_review',
                                               rules=deepcopy(config), profile=report['profile'])
    return project, report
