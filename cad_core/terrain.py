"""Rule-driven CAD reference geometry -> native one-metre terrain cells."""
from collections import Counter
from copy import deepcopy
import hashlib
import json
import math

from shapely import build_area, prepare, set_precision
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import linemerge, polygonize_full, unary_union

from core.domain_model import TERRAINS
from core.storage_codec import encode, load_project


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     allow_nan=False).encode('utf-8')).hexdigest()


def reference_paths(project):
    geometry = project['layout'].get('extensions', {}).get('drawing_geometry', {})
    paths = []
    for group in geometry.get('fitting_layers', []):
        for index, item in enumerate(group.get('paths', [])):
            paths.append(dict(item, group=group['id'], index=index))
    for role in ('walls', 'aisle_edges', 'routes', 'column_candidates'):
        for index, item in enumerate(geometry.get(role, [])):
            if 'points' in item:
                paths.append(dict(item, group=role, index=index))
    return paths


def inventory(project):
    counts = Counter((p['group'], p.get('cad_source', {}).get('layer', ''))
                     for p in reference_paths(project))
    return [dict(group=g, cad_layer=l, paths=n) for (g, l), n in sorted(counts.items())]


def matches(path, selector):
    allowed = {'group', 'cad_layer', 'feature_ids'}
    if not isinstance(selector, dict) or not selector or not set(selector) <= allowed:
        raise ValueError('match 必须指定 group、cad_layer 或 feature_ids，且不可含未知字段')
    for key, value in selector.items():
        if key == 'feature_ids':
            if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
                raise ValueError('feature_ids 必须是非空文本数组')
            if path.get('id') not in value:
                return False
        else:
            if not isinstance(value, str) or not value:
                raise ValueError(key + ' 必须为非空文本')
            actual = path['group'] if key == 'group' else path.get('cad_source', {}).get('layer')
            if actual != value:
                return False
    return True


def positive(value, name, allow_zero=False):
    if type(value) not in (float, int) or not math.isfinite(value) or value < 0 or (not allow_zero and value == 0):
        raise ValueError(name + ' 必须为有限' + ('非负数' if allow_zero else '正数'))
    return value


def close_gaps(lines, precision, gap):
    """Join only degree-one endpoints, nearest first, at an explicit maximum distance."""
    network = unary_union(set_precision(unary_union(lines), precision))
    if network.geom_type == 'LineString':
        merged = [network]
    else:
        merged_geometry = linemerge(network)
        merged = list(getattr(merged_geometry, 'geoms', [merged_geometry]))
    ends = Counter(tuple(p) for line in merged if not line.is_empty
                   for p in (line.coords[0], line.coords[-1]))
    endpoints = sorted(p for p, n in ends.items() if n == 1)
    choices = sorted((math.dist(a, b), a, b) for i, a in enumerate(endpoints)
                     for b in endpoints[i+1:] if 0 < math.dist(a, b) <= gap)
    used, bridges = set(), []
    for distance, a, b in choices:
        if a in used or b in used:
            continue
        bridge = LineString([a, b])
        intersection = bridge.intersection(network)
        # Do not bridge through another line or branch.
        if not intersection.difference(Point(a).buffer(1e-8).union(Point(b).buffer(1e-8))).is_empty:
            continue
        bridges.append(dict(start=list(a), end=list(b), length_m=distance))
        used.update((a, b))
    if bridges:
        network = unary_union([network, *[LineString([b['start'], b['end']]) for b in bridges]])
    return network, bridges


def rasterize_reference(project, config):
    project = load_project(encode(project))
    original_hash = digest(project)
    if config.get('version') != '0.1' or not isinstance(config.get('rules'), list) or not config['rules']:
        raise ValueError('规则必须包含 version=0.1 和非空 rules 数组')
    if set(config) - {'version', 'base', 'rules', 'note'}:
        raise ValueError('规则配置含未知字段')
    base = config.get('base', 'empty')
    if base not in ('empty', 'existing'):
        raise ValueError('base 仅支持 empty 或 existing')
    result = deepcopy(project)
    layout = result['layout']
    grid = layout['grid']
    viewport = box(0, 0, grid['columns'], grid['rows'])
    paths = reference_paths(project)
    cells = {(c['col'], c['row']): deepcopy(c) for c in layout['cells']} if base == 'existing' else {}
    # Empty means no inherited terrain or zones. Reference geometry and notes remain inspectable.
    if base == 'empty':
        layout['zones'] = []
        layout['annotations'] = []
        layout.get('extensions', {}).pop('map_marks', None)
    winners, rule_reports, seen = {}, [], set()
    terrain_ids = {t['id'] for t in TERRAINS}
    for rule in config['rules']:
        allowed = {'id', 'match', 'polygon_m', 'source_ref', 'terrain_id', 'mode',
                   'width_m', 'coverage', 'precision_m', 'gap_m', 'min_area_m2', 'seed_points', 'basis', 'open_only',
                   'min_width_m', 'max_width_m', 'clip_polygon_m', 'junction_radius_m'}
        if not isinstance(rule, dict) or set(rule) - allowed:
            raise ValueError('转换规则含未知字段')
        identifier = rule.get('id')
        if not isinstance(identifier, str) or not identifier or identifier in seen:
            raise ValueError('规则 id 为空或重复')
        seen.add(identifier)
        terrain = rule.get('terrain_id')
        if terrain not in terrain_ids:
            raise ValueError(identifier + ': terrain_id 必须是系统内置五种类型之一')
        mode = rule.get('mode', 'fill')
        if mode not in ('fill', 'enclosed', 'stroke', 'trace', 'between_edges'):
            raise ValueError(identifier + ': mode 仅支持 fill/enclosed/stroke/trace/between_edges')
        if mode == 'trace' and terrain not in ('T_WALL', 'T_OBSTACLE', 'T_OUTSIDE'):
            raise ValueError(identifier + ': trace 仅用于非通行类型；通行线请明确宽度后用 stroke')
        coverage = rule.get('coverage', 'any' if terrain in ('T_WALL', 'T_OBSTACLE') else 'full')
        if coverage not in ('any', 'full', 'center'):
            raise ValueError(identifier + ': coverage 仅支持 any/full/center')
        precision = positive(rule.get('precision_m', 0.001), 'precision_m')
        gap = positive(rule.get('gap_m', 0), 'gap_m', allow_zero=True)
        minimum = positive(rule.get('min_area_m2', 0), 'min_area_m2', allow_zero=True)
        bridges, unused_length, skipped = [], 0, 0
        edge_pairs = []
        selected = []
        if 'polygon_m' in rule:
            if 'match' in rule or mode != 'fill' or not rule.get('source_ref'):
                raise ValueError(identifier + ': 显式范围需 mode=fill、source_ref 且不能同时使用 match')
            shape = Polygon(rule['polygon_m'])
            if not shape.is_valid or shape.is_empty:
                raise ValueError(identifier + ': 显式多边形无效')
        else:
            selected = [p for p in paths if matches(p, rule.get('match'))]
            if not selected:
                raise ValueError(identifier + ': 没有命中参考路径，请先运行 --inventory')
            lines = [LineString(p['points']) for p in selected]
            if rule.get('open_only'):
                paired = [(p, line) for p, line in zip(selected, lines)
                          if len(line.coords) < 4 or math.dist(line.coords[0], line.coords[-1]) > precision]
                selected = [p for p, _ in paired]
                lines = [line for _, line in paired]
            if mode == 'between_edges':
                from cad_core.corridor import paired_edge_bands
                low = positive(rule.get('min_width_m'), 'min_width_m')
                high = positive(rule.get('max_width_m'), 'max_width_m')
                if low > high:
                    raise ValueError(identifier + ': min_width_m 不得大于 max_width_m')
                shape, edge_pairs = paired_edge_bands(selected, low, high)
                junction_radius = positive(rule.get('junction_radius_m', 0), 'junction_radius_m', allow_zero=True)
                if junction_radius:
                    # Parallel edge runs stop at junctions. Join their middle
                    # bands locally, while excluding the enclosed work islands.
                    network, bridges = close_gaps(lines, precision, gap)
                    faces, cuts, dangles, invalid = polygonize_full(network)
                    unused_length = cuts.length + dangles.length + invalid.length
                    islands = unary_union(list(faces.geoms))
                    joined = shape.buffer(junction_radius).buffer(-junction_radius)
                    shape = shape.union(joined).difference(islands)
                if gap:
                    # Repair sub-gap slivers left by discretized curved edge pairs.
                    shape = shape.buffer(gap/2, join_style='mitre').buffer(-gap/2, join_style='mitre')
            elif mode == 'trace':
                shape = unary_union(lines)
            elif mode == 'stroke':
                width = positive(rule.get('width_m'), 'width_m')
                shape = unary_union(lines).buffer(width/2, cap_style='flat', join_style='mitre')
            elif mode == 'enclosed':
                network, bridges = close_gaps(lines, precision, gap)
                faces, cuts, dangles, invalid = polygonize_full(network)
                unused_length = cuts.length + dangles.length + invalid.length
                seeds = [Point(p) for p in rule.get('seed_points', [])]
                chosen = [p for p in faces.geoms if p.area >= minimum and
                          (not seeds or any(p.covers(seed) for seed in seeds))]
                shape = unary_union(chosen)
            else:
                grouped = {}
                for path, line in zip(selected, lines):
                    if len(line.coords) < 4 or math.dist(line.coords[0], line.coords[-1]) > precision:
                        skipped += 1
                        continue
                    coords = list(line.coords)
                    coords[-1] = coords[0]
                    # Keep holes belonging to one entity, without cutting holes in overlapping entities.
                    source = path.get('cad_source', {})
                    key = (path['group'], path.get('id'), tuple(source.get('instance_path', [])))
                    grouped.setdefault(key, []).append(LineString(coords))
                shape = unary_union([build_area(unary_union(parts)) for parts in grouped.values()])
        if 'clip_polygon_m' in rule:
            clip = Polygon(rule['clip_polygon_m'])
            if clip.is_empty or not clip.is_valid:
                raise ValueError(identifier + ': clip_polygon_m 无效')
            shape = shape.intersection(clip)
        shape = shape.intersection(viewport)
        if not shape.is_empty and not shape.is_valid:
            raise ValueError(identifier + ': 几何无效')
        mapped = []
        if not shape.is_empty:
            prepare(shape)
            x0, y0, x1, y1 = shape.bounds
            if mode == 'trace':
                x0, y0, x1, y1 = x0-1e-8, y0-1e-8, x1+1e-8, y1+1e-8
            for row in range(max(0, math.floor(y0)), min(grid['rows'], math.ceil(y1))):
                for col in range(max(0, math.floor(x0)), min(grid['columns'], math.ceil(x1))):
                    square = box(col, row, col+1, row+1)
                    accepted = (shape.intersection(square).length > 1e-9 if mode == 'trace' else
                                shape.covers(Point(col+.5, row+.5)) if coverage == 'center' else
                                shape.covers(square) if coverage == 'full' else
                                shape.intersects(square) and shape.intersection(square).area > 1e-9)
                    if accepted:
                        key = (col, row)
                        mapped.append([col, row])
                        winners[key] = identifier
                        zone = cells.get(key, {}).get('zone_id') if terrain != 'T_OUTSIDE' else None
                        cells[key] = dict(col=col, row=row, terrain_id=terrain, zone_id=zone)
        sources = [dict(group=p['group'], id=p.get('id'), index=p['index'],
                        source_ref=p.get('source_ref'), cad_source=deepcopy(p.get('cad_source')))
                   for p in selected]
        rule_reports.append(dict(id=identifier, terrain_id=terrain, mode=mode, coverage=coverage,
                                 source_paths=sources, source_ref=rule.get('source_ref'),
                                 area_m2=shape.area, cells=mapped, generated_cell_count=len(mapped),
                                 edge_pairs=edge_pairs,
                                 bridges=bridges, unused_line_length_m=unused_length,
                                 skipped_open_paths=skipped))
    layout['cells'] = [c for k, c in sorted(cells.items(), key=lambda pair: (pair[0][1], pair[0][0]))
                       if c['terrain_id'] != 'T_OUTSIDE' or c.get('zone_id') is not None]
    counts = Counter(c['terrain_id'] for c in layout['cells'])
    counts['T_OUTSIDE'] = grid['columns'] * grid['rows'] - len(layout['cells'])
    report = dict(format='CadTerrainRasterization', version='0.1', status='editable_draft',
                  input_sha256=original_hash, rules_sha256=digest(config), base=base,
                  inherited_cell_count=len(project['layout']['cells']) if base == 'existing' else 0,
                  terrain_counts={t['id']: counts[t['id']] for t in TERRAINS}, rules=rule_reports,
                  cell_sources=[dict(col=c, row=r, rule_id=rule) for (c, r), rule in sorted(winners.items())],
                  transport_approved=False)
    layout.setdefault('extensions', {})['cad_terrain'] = dict(report=report, rules=deepcopy(config))
    layout['revision'] += 1
    return load_project(encode(result)), report
