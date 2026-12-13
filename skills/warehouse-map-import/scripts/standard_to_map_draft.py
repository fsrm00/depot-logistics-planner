"""Convert a reviewed StandardDrawing JSON into the existing MapDraft format."""

import argparse
from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
import re

from cad_inventory import json_bytes, write_json


TERRAIN = {'ground': 'T_GROUND', 'wall': 'T_WALL', 'obstacle': 'T_OBSTACLE',
           'column': 'T_OBSTACLE', 'aisle': 'T_AISLE'}
REFERENCE = {'reference', 'route_reference', 'wall_reference', 'aisle_reference',
             'label_reference', 'column_candidate', 'ignore'}
POINT_LABELS = {'station': 'workstation', 'access_point': 'access_point', 'drawing_label': 'drawing_label'}
LABELS = TERRAIN.keys() | REFERENCE | POINT_LABELS.keys() | {'zone', 'opening'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def has_text(value):
    return isinstance(value, str) and bool(value.strip())


def is_number(value):
    return type(value) in (float, int) and math.isfinite(value)


def coordinates(value, length):
    return isinstance(value, (list, tuple)) and len(value) == length and all(map(is_number, value))


def sha256_text(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def validate_geometry(geometry, identifier):
    def valid_path(path, minimum=2):
        return len(path) >= minimum and all(coordinates(point, 2) for point in path)

    kind = geometry['type']
    if kind == 'rect':
        bounds = geometry['bounds']
        require(coordinates(bounds, 4) and bounds[0] < bounds[2] and bounds[1] < bounds[3],
                f'INVALID_RECT: {identifier}')
    elif kind == 'point':
        require(coordinates(geometry['at'], 2), f'INVALID_POINT: {identifier}')
    elif kind in {'line', 'polyline'}:
        points = geometry['points']
        require(valid_path(points), f'INVALID_PATH: {identifier}')
        require(kind != 'line' or len(points) == 2, f'INVALID_LINE: {identifier}')
        require(kind != 'polyline' or type(geometry['closed']) is bool, f'INVALID_POLYLINE: {identifier}')
    elif kind == 'paths':
        require(geometry['paths'] and all(map(valid_path, geometry['paths'])), f'INVALID_PATHS: {identifier}')
    elif kind == 'surface':
        polygons = geometry['polygons']
        require(polygons and all(valid_path(ring, 4) and ring[0] == ring[-1]
                                 for polygon in polygons for ring in [polygon['outer'], *polygon['holes']]),
                f'INVALID_SURFACE: {identifier}')
    else:
        raise ValueError(f'GEOMETRY_TYPE_UNKNOWN: {identifier}')


def validate_standard(drawing):
    require(drawing['version'] == '0.1' and drawing['format'] == 'StandardDrawing', 'STANDARD_VERSION_UNSUPPORTED')
    source, frame = drawing['source'], drawing['frame']
    require(has_text(drawing['name']) and has_text(source['file_name']), 'DRAWING_NAME_REQUIRED')
    require(all(map(sha256_text, (source['sha256'], drawing['inventory_sha256'], drawing['mapping_sha256']))),
            'SOURCE_DIGEST_INVALID')
    require(frame['unit'] == 'm' and frame['x_axis'] == 'right' and frame['y_axis'] == 'down', 'FRAME_INVALID')
    extent = frame['extent_m']
    require(coordinates(extent, 2) and all(0 < side <= 500 for side in extent), 'FRAME_EXTENT_INVALID')
    config = drawing['calibration']
    scale = config['meters_per_unit']
    require(is_number(scale) and scale > 0 and coordinates(config['origin_wcs'], 2)
            and has_text(config['basis']), 'CALIBRATION_INVALID')
    check = config['independent_check']
    actual, expected, tolerance = (check[key] for key in ('drawing_units', 'expected_m', 'tolerance_m'))
    require(has_text(check['source_ref']) and all(map(is_number, (actual, expected, tolerance)))
            and actual > 0 and expected > 0 and 0 <= tolerance < expected, 'CALIBRATION_CHECK_INVALID')
    require(abs(actual * scale - expected) <= tolerance, 'CALIBRATION_CHECK_FAILED')
    identifiers = set()
    for feature in drawing['features']:
        identifier, label, source_ref = (feature[key] for key in ('id', 'label', 'source_ref'))
        require(has_text(identifier) and identifier not in identifiers, f'FEATURE_ID_INVALID: {identifier}')
        identifiers.add(identifier)
        require(label in LABELS - {'ignore'}, f'UNKNOWN_LABEL: {identifier}')
        origins = feature.get('source_refs', [source_ref])
        require(isinstance(origins, list) and source_ref in origins, f'FEATURE_SOURCE_INVALID: {identifier}')
        for origin in origins:
            require(all(has_text(origin[key]) for key in ('handle', 'layer', 'type', 'rule_id'))
                    and isinstance(origin['instance_path'], list) and all(map(has_text, origin['instance_path'])),
                    f'FEATURE_SOURCE_INVALID: {identifier}')
        if label in POINT_LABELS or label == 'zone':
            require(has_text(feature.get('name')), f'FEATURE_NAME_REQUIRED: {identifier}')
        geometry = feature['geometry']
        if geometry is None:
            require(label in REFERENCE, f'GEOMETRY_REQUIRED: {identifier}')
        else:
            validate_geometry(geometry, identifier)
    require(isinstance(drawing['issues'], list) and all(
        has_text(issue.get('code')) and type(issue.get('blocking')) is bool for issue in drawing['issues']),
        'STANDARD_ISSUES_INVALID')


def spans(cells):
    rows = defaultdict(list)
    for col, row in cells:
        rows[row].append(col)
    result = []
    for row, cols in sorted(rows.items()):
        first = last = min(cols)
        for col in sorted(cols)[1:]:
            if col != last + 1:
                result.append(dict(col_start=first, col_end=last, row_start=row, row_end=row))
                first = col
            last = col
        result.append(dict(col_start=first, col_end=last, row_start=row, row_end=row))
    return result


def drawing_paths(geometry):
    kind = geometry['type']
    if kind == 'rect':
        xmin, ymin, xmax, ymax = geometry['bounds']
        return [[(xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax), (xmin, ymin)]]
    if kind == 'paths':
        return geometry['paths']
    if kind == 'surface':
        return [ring for polygon in geometry['polygons'] for ring in [polygon['outer'], *polygon['holes']]]
    points = geometry['points']
    if geometry.get('closed') and points[0] != points[-1]:
        points = [*points, points[0]]
    return [points]


def footprint_shape(feature):
    from shapely.geometry import LineString, MultiPolygon, Polygon, box

    geometry = feature['geometry']
    kind = geometry['type']
    if kind == 'rect':
        return box(*geometry['bounds'])
    if kind == 'surface':
        return MultiPolygon([Polygon(polygon['outer'], polygon['holes']) for polygon in geometry['polygons']])
    if kind == 'polyline' and geometry['closed']:
        require(not geometry.get('centerline_only'), f"FOOTPRINT_UNRESOLVED: {feature['id']}")
        return Polygon(geometry['points'])
    if kind in {'line', 'polyline'} and feature['label'] == 'wall':
        wall_width = feature.get('width_m')
        require(is_number(wall_width) and wall_width > 0 and has_text(feature.get('basis')),
                f"WALL_WIDTH_EVIDENCE_REQUIRED: {feature['id']}")
        return LineString(geometry['points']).buffer(wall_width / 2, cap_style='flat', join_style='mitre')
    raise ValueError(f"CLOSED_FOOTPRINT_REQUIRED: {feature['id']}")


def feature_cells(feature, width, height):
    geometry = feature['geometry']
    kind = geometry['type']
    if kind != 'rect':
        from shapely.geometry import box
        from shapely import is_valid_reason
        shape = footprint_shape(feature)
        require(shape.is_valid and shape.area > 0, f"INVALID_FOOTPRINT: {feature['id']}: {is_valid_reason(shape)}")
        x0, y0, x1, y1 = shape.bounds
        area = shape.area
    else:
        x0, y0, x1, y1 = geometry['bounds']
        area = (x1 - x0) * (y1 - y0)
    require(0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height, f"FEATURE_OUTSIDE_FRAME: {feature['id']}")
    cells = {(col, row) for col in range(math.floor(x0), math.ceil(x1))
             for row in range(math.floor(y0), math.ceil(y1))
             if kind == 'rect' or shape.intersection(box(col, row, col + 1, row + 1)).area > 1e-12}
    require(cells, f"FEATURE_TOO_SMALL_TO_PROJECT: {feature['id']}")
    return cells, area


def make_draft(drawing, report):
    validate_standard(drawing)
    require(not any(issue['blocking'] for issue in drawing['issues']), 'STANDARD_HAS_BLOCKING_ISSUES')
    width, height = drawing['frame']['extent_m']
    config = drawing['calibration']
    scale, (left, top) = config['meters_per_unit'], config['origin_wcs']
    report['projection'] = dict(raster='positive_area_overlap', clipping='reject', cell_size_m=1)
    terrain, zones, locations, trace = defaultdict(set), [], [], {}
    openings, walls, projection_checks = {}, {}, {}
    for feature in sorted(drawing['features'], key=lambda item: item['id']):
        label, identifier, geometry = (feature[key] for key in ('label', 'id', 'geometry'))
        if label in REFERENCE:
            continue
        if label in POINT_LABELS:
            require(geometry['type'] == 'point', f'POINT_REQUIRED: {identifier}')
            x, y = geometry['at']
            require(0 <= x < width and 0 <= y < height, f'FEATURE_OUTSIDE_FRAME: {identifier}')
            col, row = math.floor(x), math.floor(y)
            trace[identifier] = spans({(col, row)})
            origin = feature['source_ref']
            locations.append(dict(id=identifier, text=feature['name'], kind=POINT_LABELS[label],
                                  anchor=dict(col=col, row=row), source_ref=f"DWG {origin['layer']} #{origin['handle']}"))
            continue
        cells, area = feature_cells(feature, width, height)
        trace[identifier] = spans(cells)
        projection_checks[identifier] = dict(vector_area_m2=area, grid_area_m2=len(cells),
                                             area_ratio=len(cells) / area)
        if label == 'zone':
            zones.append((cells, dict(id=identifier, name=feature['name'], category='cad',
                                      color='#5082a0', rects=trace[identifier])))
        elif label == 'opening':
            openings[identifier] = cells
        else:
            terrain[TERRAIN[label]].update(cells)
            if label == 'wall':
                walls[identifier] = cells
    ground = terrain['T_GROUND'].copy()
    require(ground, 'GROUND_BOUNDARY_REQUIRED')
    occupied = set()
    for kind in ('T_WALL', 'T_OBSTACLE', 'T_AISLE'):
        cells = terrain[kind]
        require(cells <= ground, f'TERRAIN_OUTSIDE_GROUND: {kind}')
        require(not cells & occupied, f'TERRAIN_COLLISION: {kind}')
        occupied |= cells
    opening_checks = {}
    for identifier, cells in openings.items():
        require(cells <= ground and not cells & terrain['T_WALL'], f'OPENING_NOT_PRESERVED: {identifier}')
        neighbors = {(x + dx, y + dy) for x, y in cells for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1))}
        opening_checks[identifier] = dict(
            adjacent_wall_ids=[wall_id for wall_id, wall in walls.items() if not wall.isdisjoint(neighbors)],
            obstacle_overlap_spans=spans(cells & terrain['T_OBSTACLE']),
        )
    terrain['T_GROUND'] -= occupied
    supported_anchors = terrain['T_GROUND'] | terrain['T_AISLE']
    for location in locations:
        anchor = location['anchor']
        require((anchor['col'], anchor['row']) in supported_anchors, f"LOCATION_ON_BLOCKED: {location['id']}")
    zone_cells = set()
    for cells, zone in zones:
        require(cells <= ground and not zone_cells & cells, f"ZONE_INVALID: {zone['id']}")
        zone_cells |= cells
    report['feature_grid_spans'] = trace
    report['terrain_cells'] = {kind: len(cells) for kind, cells in terrain.items()}
    report['opening_checks'] = opening_checks
    report['geometry_checks'] = projection_checks
    return dict(
        version='0.1.0', name=drawing['name'], source=drawing['source'],
        calibration=dict(basis=config['basis'], meters_per_source_unit=scale,
                         origin=dict(x=left, y=-top), y_axis='down'),
        grid=dict(columns=math.ceil(width), rows=math.ceil(height)),
        terrain=[dict(terrain_id=kind, rects=spans(terrain[kind]))
                 for kind in dict.fromkeys(TERRAIN.values()) if terrain[kind]],
        zones=[zone for _, zone in zones], locations=locations,
        unknowns=[dict(source_ref=issue.get('name') or issue.get('entity_id') or issue['code'],
                       reason=issue.get('reason') or issue['code'], blocking=False) for issue in drawing['issues']],
    )


def make_preview(drawing, report):
    from shapely.geometry import LineString, box

    validate_standard(drawing)
    width, height = drawing['frame']['extent_m']
    window = box(0, 0, width, height)
    config = drawing['calibration']
    left, top = config['origin_wcs']
    overlay = dict(version='1', walls=[], aisle_edges=[], routes=[], column_candidates=[], labels=[])
    roles = {'wall_reference': 'walls', 'wall': 'walls', 'aisle_reference': 'aisle_edges',
             'aisle': 'aisle_edges', 'route_reference': 'routes'}
    for feature in sorted(drawing['features'], key=lambda item: item['id']):
        label, identifier, geometry = (feature[key] for key in ('label', 'id', 'geometry'))
        if geometry is None:
            continue
        source = feature['source_ref']
        origin = f"DWG {source['layer']} #{'/'.join([*source['instance_path'], source['handle']])}"
        kind = geometry['type']
        if kind == 'point' and label in POINT_LABELS.keys() | {'label_reference'}:
            x, y = geometry['at']
            if 0 <= x < width and 0 <= y < height and has_text(feature.get('name')):
                overlay['labels'].append(dict(id=identifier, text=feature['name'], source_ref=origin,
                                              anchor=dict(col=math.floor(x), row=math.floor(y))))
        elif kind == 'rect' and label == 'column_candidate':
            xmin, ymin, xmax, ymax = geometry['bounds']
            if 0 <= xmin < xmax <= width and 0 <= ymin < ymax <= height:
                overlay['column_candidates'].append(dict(id=identifier, bounds=geometry['bounds'], source_ref=origin))
        elif label in roles and kind in {'line', 'polyline', 'rect', 'paths', 'surface'}:
            for points in drawing_paths(geometry):
                clipped = LineString(points).intersection(window)
                parts = clipped.geoms if hasattr(clipped, 'geoms') else [clipped]
                for part in parts:
                    if part.geom_type == 'LineString' and not part.is_empty:
                        overlay[roles[label]].append(dict(id=identifier, points=list(part.coords), source_ref=origin))
    require(any(overlay[key] for key in overlay if key != 'version'), 'PREVIEW_NO_SUPPORTED_GEOMETRY')
    report['source_issues'] = report['issues']
    report['issues'] = [dict(code='DRAWING_PREVIEW', blocking=False)]
    report['feature_grid_spans'] = {}
    report['drawing_geometry'] = overlay
    return dict(version='0.1.0', name=drawing['name'] + '｜CAD 对照底图', source=drawing['source'],
                calibration=dict(basis=config['basis'], meters_per_source_unit=config['meters_per_unit'],
                                 origin=dict(x=left, y=-top), y_axis='down'),
                grid=dict(columns=math.ceil(width), rows=math.ceil(height)),
                terrain=[], zones=[], locations=[],
                unknowns=[dict(source_ref='StandardDrawing', reason='CAD 对照底图。源图疑点见转换报告。', blocking=False)])


def project(drawing, standard_hash, report, reference_preview=False):
    report['standard_sha256'] = standard_hash
    report['merged_sources'] = {item['id']: item['source_refs'] for item in drawing.get('features', [])
                                if 'source_refs' in item}
    try:
        draft = make_preview(drawing, report) if reference_preview else make_draft(drawing, report)
    except (ImportError, AttributeError, KeyError, TypeError, ValueError, OverflowError) as error:
        report['issues'].append(dict(code='DRAFT_BLOCKED', detail=str(error), blocking=True))
        return None
    report['draft_sha256'] = hashlib.sha256(json_bytes(draft)).hexdigest()
    return draft


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--standard', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--draft', type=Path, required=True)
    parser.add_argument('--reference-preview', action='store_true', help='write reference overlays, leaving all cells unassigned')
    args = parser.parse_args()
    try:
        require(len({path.resolve() for path in (args.standard, args.report, args.draft)}) == 3, 'PATHS_MUST_DIFFER')
        require(not args.draft.exists(), 'DRAFT_ALREADY_EXISTS')
        raw = args.standard.read_bytes()
        drawing = json.loads(raw.decode('utf-8-sig'))
        report = dict(version='0.1', source=drawing['source'], inventory_sha256=drawing['inventory_sha256'],
                      mapping_sha256=drawing['mapping_sha256'], issues=list(drawing['issues']))
        draft = project(drawing, hashlib.sha256(raw).hexdigest(), report, args.reference_preview)
        write_json(args.report, report)
        if draft is None:
            parser.exit(2, 'CAD_DRAFT_BLOCKED: see report\n')
        write_json(args.draft, draft)
    except (OSError, AttributeError, KeyError, TypeError, ValueError) as error:
        parser.exit(2, f'STANDARD_INVALID: {error}\n')


if __name__ == '__main__':
    main()
