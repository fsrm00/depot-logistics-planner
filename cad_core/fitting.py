"""Convert selected cleaned CAD layers to the system's reference drawing format."""
from copy import deepcopy
import math

from core.domain_model import new_project, require
from core.storage_codec import load_project


def build_fitting_project(packet):
    from cad_core.bridge import modules, raw_json, sha
    from pathlib import Path
    from shapely.geometry import LineString, box

    _, _, converter = modules(Path(__file__).resolve().parents[1])
    require(packet.get('format') == 'CadFittingLayers' and packet.get('version') == '0.1',
            'CAD_FITTING_INVALID', '请选择清洗后导出的拟合图层文件')
    width, height = packet['frame']['extent_m']
    require(all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 0 < v <= 500
                for v in (width, height)), 'CAD_FITTING_INVALID', '图幅须在 500 米内')
    groups = packet['layers']
    require(isinstance(groups, list) and groups, 'CAD_FITTING_EMPTY', '请至少选择一个图层')
    ids = [group['id'] for group in groups]
    allowed = {'architecture','passage','track','route','equipment','equipment_points','annotation','other'}
    require(len(set(ids)) == len(ids) and set(ids) <= allowed, 'CAD_FITTING_INVALID', '拟合图层编号无效')
    overlay = dict(version='1', walls=[], aisle_edges=[], routes=[], column_candidates=[], labels=[],
                   fitting_layers=[])
    viewport = box(0, 0, width, height)
    seen = set()
    projection_counts = []
    for group in groups:
        layer = dict(id=group['id'], name=group['name'], paths=[], points=[])
        outside_points = 0
        invisible_paths = 0
        for item in group['features']:
            identifier = item['id']
            require(isinstance(identifier, str) and identifier and identifier not in seen,
                    'CAD_FITTING_INVALID', '拟合对象编号重复或为空')
            seen.add(identifier)
            source = item['source_ref']
            require(isinstance(source.get('handle'), str) and source['handle'] and
                    isinstance(source.get('instance_path'), list), 'CAD_FITTING_INVALID', '对象缺少原图定位')
            geometry = item['geometry']
            converter.validate_geometry(geometry, identifier)
            origin = 'DWG ' + source['layer'] + ' #' + '/'.join([*source['instance_path'],source['handle']])
            common = dict(id=identifier, source_ref=origin, cad_source=deepcopy(source))
            if geometry['type'] == 'point':
                x, y = geometry['at']
                if 0 <= x < width and 0 <= y < height:
                    layer['points'].append(dict(common, at=[x,y], text=item.get('name') or identifier,
                                                source_feature_ids=item.get('source_feature_ids', []),
                                                basis=item.get('basis')))
                else:
                    outside_points += 1
                continue
            for index, points in enumerate(converter.drawing_paths(geometry)):
                if len(set(map(tuple, points))) < 2:
                    continue
                clipped = LineString(points).intersection(viewport)
                if clipped.is_empty:
                    invisible_paths += 1
                for part in getattr(clipped, 'geoms', [clipped]):
                    if part.geom_type == 'LineString' and not part.is_empty:
                        layer['paths'].append(dict(common, part=index, points=list(part.coords)))
        overlay['fitting_layers'].append(layer)
        projection_counts.append(dict(layer=group['id'], input_features=len(group['features']),
                                      shown_paths=len(layer['paths']), shown_points=len(layer['points']),
                                      outside_points=outside_points, outside_paths=invisible_paths))
    project = new_project(Path(packet['source']['file_name']).stem + ' · 系统图纸',
                          columns=math.ceil(width), rows=math.ceil(height))
    project['layout'].setdefault('extensions', {})
    project['layout']['extensions']['drawing_geometry'] = overlay
    project['layout']['extensions']['cad_fitting'] = dict(
        source=deepcopy(packet['source']), frame=deepcopy(packet['frame']), calibration=deepcopy(packet['calibration']),
        input_sha256=sha(raw_json(packet)), selected_layers=ids,
        workspace_id=packet.get('workspace_id'), revision=packet.get('revision'), result_id=packet.get('result_id'),
        missing_equipment_sources=deepcopy(packet.get('missing_equipment_sources', [])),
        projection_counts=projection_counts,
        purpose='清洗矢量对照，设备点位候选与通路线待核')
    return load_project(raw_json(project))
