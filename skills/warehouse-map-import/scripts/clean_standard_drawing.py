"""Merge reviewed, compatible CAD features before projecting them to the system view."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

from cad_inventory import json_bytes, write_json
from standard_to_map_draft import (
    REFERENCE, has_text, is_number, require, validate_standard, drawing_paths, footprint_shape,
)


def merge_features(items, geometry_kind):
    from shapely import line_merge, normalize, union_all
    from shapely.geometry import LineString

    if geometry_kind == 'path':
        parts = [LineString(path) for item in items for path in drawing_paths(item['geometry'])]
        require(all(not part.is_empty and part.length > 0 for part in parts), 'INVALID_MERGE_PATH')
        union = normalize(line_merge(union_all(parts)))
        lines = list(union.geoms) if union.geom_type == 'MultiLineString' else [union]
        geometry = dict(type='paths', paths=[list(line.coords) for line in lines])
        return geometry, dict(metric='length_m', before=sum(part.length for part in parts), after=union.length)

    parts = [footprint_shape(item) for item in items]
    require(all(part.is_valid and part.area > 0 for part in parts), 'INVALID_MERGE_SURFACE')
    union = normalize(union_all(parts))
    polygons = list(union.geoms) if union.geom_type == 'MultiPolygon' else [union]
    require(all(polygon.geom_type == 'Polygon' and polygon.is_valid for polygon in polygons), 'INVALID_SURFACE_UNION')
    geometry = dict(type='surface', polygons=[
        dict(outer=list(polygon.exterior.coords), holes=[list(ring.coords) for ring in polygon.interiors])
        for polygon in polygons])
    return geometry, dict(metric='area_m2', before=sum(part.area for part in parts), after=union.area)


def clean(drawing, source_hash):
    validate_standard(drawing)
    require('cleaning' not in drawing, 'DRAWING_ALREADY_CLEANED')
    ordered = sorted(drawing['features'], key=lambda item: item['id'])
    grouped, output, changes, repairs = defaultdict(list), [], [], []
    for item in ordered:
        key, shape = item.get('merge_group'), item['geometry']
        if not key or shape is None or shape['type'] == 'point':
            output.append(item)
            continue
        require(has_text(key), f"INVALID_MERGE_GROUP: {item['id']}")
        kind = shape['type']
        if item['label'] in REFERENCE:
            require(item['label'] in {'wall_reference', 'aisle_reference', 'route_reference', 'reference'},
                    f"UNSUPPORTED_REFERENCE_MERGE: {item['id']}")
            mode = 'path'
            paths = drawing_paths(shape)
            valid_paths = [path for path in paths if len(set(map(tuple, path))) >= 2]
            if len(valid_paths) != len(paths):
                repair = dict(code='ZERO_LENGTH_REFERENCE_PATH', entity_id=item['id'], blocking=False,
                              source_ref=item['source_ref'], removed_parts=len(paths) - len(valid_paths),
                              reason='参考线段的所有点重合，已从显示几何移出。原实体仍可追溯。')
                repairs.append(repair)
                item = {**item, 'geometry': dict(type='paths', paths=valid_paths) if valid_paths else None}
                if not valid_paths:
                    output.append(item)
                    continue
        else:
            require(item['label'] in {'ground', 'wall', 'column', 'obstacle', 'aisle', 'zone'},
                    f"UNSUPPORTED_SURFACE_MERGE: {item['id']}")
            require(kind in {'rect', 'surface'} or (kind == 'polyline' and shape['closed'] and not shape.get('centerline_only')),
                    f"MERGE_FOOTPRINT_REQUIRED: {item['id']}")
            mode = 'surface'
        # A name identifies a real area or named path, even inside the same source category.
        plane = item.get('plane_m')
        require(is_number(plane), f"MERGE_PLANE_REQUIRED: {item['id']}")
        group = (item['label'], key, item.get('name') or '', plane, mode)
        grouped[group].append(item)
    for group, items in sorted(grouped.items()):
        if len(items) == 1:
            output.extend(items)
            continue
        shape, measures = merge_features(items, group[-1])
        identifier = 'merge-' + hashlib.sha256(json_bytes([group, [item['id'] for item in items]])).hexdigest()[:20]
        origins = [item['source_ref'] for item in items]
        output.append({**items[0], 'id': identifier, 'geometry': shape, 'source_refs': origins})
        changes.append(dict(id=identifier, label=group[0], merge_group=group[1], plane_m=group[3], measures=measures,
                            members=[dict(id=item['id'], source_ref=item['source_ref']) for item in items]))
    result = dict(drawing, features=sorted(output, key=lambda item: item['id']),
                  issues=[*drawing['issues'], *repairs],
                  cleaning=dict(version='0.1', input_sha256=source_hash, merge_count=len(changes)))
    validate_standard(result)
    require(len(output) + sum(len(change['members']) - 1 for change in changes) == len(ordered),
            'MERGE_MEMBER_COUNT_MISMATCH')
    return result, dict(input_sha256=source_hash, before=len(ordered), after=len(output), merges=changes,
                        repairs=repairs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--standard', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    try:
        require(len({path.resolve() for path in (args.standard, args.output, args.report)}) == 3, 'PATHS_MUST_DIFFER')
        require(not args.output.exists() and not args.report.exists(), 'OUTPUT_ALREADY_EXISTS')
        raw = args.standard.read_bytes()
        result, report = clean(json.loads(raw.decode('utf-8-sig')), hashlib.sha256(raw).hexdigest())
        report['output_sha256'] = hashlib.sha256(json_bytes(result)).hexdigest()
        write_json(args.report, report)
        write_json(args.output, result)
    except (ImportError, OSError, TypeError, KeyError, AttributeError, ValueError) as error:
        parser.exit(2, f'CLEAN_DRAWING_INVALID: {error}\n')


if __name__ == '__main__':
    main()
