"""CAD 中间转化：从已识别图层推导建筑地面与通路网络。

输入是图层整理链（CAD 专业模型试验台 / 中间处理工作台）已经产出的实体清单和
人工确认的图层角色。本模块不重新识别图层用途，也不推测单位，只做中间一步：
把「墙、货架、柱、分区、门」转成 1 米格的地面 / 通路 / 墙体 / 障碍，
并给出通路连通性、分区可达和门洞通行报告。

输出：
- layout.json  现有画板项目格式（schema 0.2.0），可直接打开
- preview.svg  同坐标预览（通路浅蓝、地面灰、障碍褐、墙体深灰）
- report.json  事实与未决项，不把推断写成验收

口径：
- 通路 = 建筑内部、未压在障碍上、且距障碍不超过 lane_clearance_m 的畅通格；
  开放大地面（分区内部远离障碍的部分）记为普通地面。
- 只有显式给出的单位换算参与计算；缺省不按层名或图框猜比例。
"""
from collections import defaultdict, deque
from copy import deepcopy
import argparse
import hashlib
import json
import math
from pathlib import Path

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import polygonize, unary_union

TERRAIN = [
    dict(id='T_OUTSIDE', name='场外', kind='outside', color='#F3F4F6'),
    dict(id='T_GROUND', name='地面', kind='ground', color='#D1D5DB'),
    dict(id='T_WALL', name='墙体', kind='wall', color='#374151'),
    dict(id='T_OBSTACLE', name='障碍', kind='obstacle', color='#92400E'),
    dict(id='T_AISLE', name='通道', kind='aisle', color='#BAE6FD'),
]
KINDS = {item['id']: item['kind'] for item in TERRAIN}
NEIGHBORS = ((1, 0), (-1, 0), (0, 1), (0, -1))


class MiddleConversionError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise MiddleConversionError(message)


def points_of(signature):
    """实体清单 position_signature → 顶点序列（源图单位）。"""
    kind = signature[0]
    if kind == 'LINE':
        return [(float(signature[1]), float(signature[2])), (float(signature[3]), float(signature[4]))], False
    if kind in {'SOLID', 'POLYLINE'}:
        raw = signature[2] if kind == 'POLYLINE' else signature[1]
        closed = kind == 'SOLID' or signature[1] == 'True'
        nums = [float(v) for v in raw.strip('()').split(',') if v.strip()]
        require(len(nums) >= 4 and len(nums) % 2 == 0, f'INVALID_POINTS: {signature[:2]}')
        return [(nums[i], nums[i + 1]) for i in range(0, len(nums), 2)], closed
    return None, False


def load_entities(path):
    """读取实体 JSONL；只接受几何实体，文字/尺寸留给后续标注链路。"""
    entities = []
    for line in Path(path).read_text(encoding='utf-8-sig').splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        points, closed = points_of(row['position_signature'])
        if not points:
            continue
        entities.append(dict(id=f"E{len(entities):05d}", layer=row['layer'], type=row['type'],
                             points=points, closed=closed, index=row.get('index')))
    return entities


def _scaled(entity, scale):
    points = [(round(x * scale, 6), round(y * scale, 6)) for x, y in entity['points']]
    if entity['closed'] and len(points) >= 3:
        polygon = Polygon(points).buffer(0)
        return polygon if not polygon.is_empty else None
    if len(points) >= 2:
        line = LineString(points)
        return line if not line.is_empty else None
    return None


def _union(shapes):
    shapes = [s for s in shapes if s is not None and not s.is_empty]
    return unary_union(shapes) if shapes else None


def _interior(wall_shape):
    require(wall_shape is not None, 'WALLS_REQUIRED')
    rings = list(polygonize(wall_shape.boundary))
    if rings:
        outer = max(rings, key=lambda item: item.area)
    else:
        outer = box(*wall_shape.bounds)
    floor = outer.difference(wall_shape)
    require(not floor.is_empty and floor.area > 1, 'INTERIOR_EMPTY')
    return floor


def middle_convert(entities, roles, meters_per_unit, lane_clearance_m=1.6, cell_size_m=1.0,
                   doors_open=True, name='CAD 中间转化'):
    require(meters_per_unit > 0, 'SCALE_REQUIRED')
    require(cell_size_m > 0, 'CELL_SIZE_INVALID')
    require(0 < lane_clearance_m <= 20, 'LANE_CLEARANCE_INVALID')
    role_sets = {key: set(value) for key, value in roles.items()}
    require(role_sets.get('wall'), 'WALL_ROLE_REQUIRED')
    groups = defaultdict(list)
    for entity in entities:
        for role in ('wall', 'obstacle', 'zone', 'door'):
            if entity['layer'] in role_sets.get(role, ()):
                shape = _scaled(entity, meters_per_unit)
                if shape is not None:
                    groups[role].append(shape)
    walls = _union(groups['wall'])
    obstacles = _union(groups['obstacle'])
    zones = groups['zone']
    doors = groups['door']
    floor = _interior(walls)
    blocking = walls if obstacles is None else unary_union([walls, obstacles])

    minx, miny, maxx, maxy = unary_union([floor, walls]).bounds
    columns = max(1, math.ceil((maxx - minx) / cell_size_m))
    rows = max(1, math.ceil((maxy - miny) / cell_size_m))
    require(columns * rows <= 250000, 'GRID_TOO_LARGE')
    cells, terrain, zone_of = [], defaultdict(int), {}
    passable = set()
    for row in range(rows):
        for col in range(columns):
            x = minx + (col + 0.5) * cell_size_m
            y = maxy - (row + 1) * cell_size_m + cell_size_m / 2
            point = Point(x, y)
            patch = box(minx + col * cell_size_m, maxy - (row + 1) * cell_size_m,
                        minx + (col + 1) * cell_size_m, maxy - row * cell_size_m)
            if patch.intersects(walls):
                kind = 'T_WALL'
            elif obstacles is not None and point.intersects(obstacles):
                kind = 'T_OBSTACLE'
            elif point.within(floor):
                clear = point.distance(blocking)
                kind = 'T_AISLE' if clear <= lane_clearance_m else 'T_GROUND'
                passable.add((col, row))
            else:
                kind = 'T_OUTSIDE'
            zone_id = None
            if kind in {'T_GROUND', 'T_AISLE'}:
                for number, zone in enumerate(zones):
                    if point.within(zone):
                        zone_id = f'Z{number + 1:02d}'
                        zone_of[(col, row)] = zone_id
                        break
            terrain[kind] += 1
            cells.append(dict(col=col, row=row, terrain_id=kind, zone_id=zone_id))

    component = {}
    components = []
    for start in sorted(passable):
        if start in component:
            continue
        index = len(components)
        queue = deque([start])
        component[start] = index
        members = []
        while queue:
            col, row = queue.popleft()
            members.append((col, row))
            for dc, dr in NEIGHBORS:
                nxt = (col + dc, row + dr)
                if nxt in passable and nxt not in component:
                    component[nxt] = index
                    queue.append(nxt)
        components.append(members)
    sizes = [len(members) for members in components]
    main = max(range(len(components)), key=lambda i: sizes[i]) if components else None
    zone_report = []
    for number, zone in enumerate(zones):
        zone_id = f'Z{number + 1:02d}'
        own = [cell for cell in cells if cell['zone_id'] == zone_id]
        ids = {component[(cell['col'], cell['row'])] for cell in own
               if (cell['col'], cell['row']) in component}
        zone_report.append(dict(id=zone_id, cells=len(own), area_m2=round(zone.area, 1),
                                components=sorted(ids),
                                connected=bool(ids) and ids == {main}))
    door_report = []
    for number, door in enumerate(doors):
        reachable = False
        for cell in cells:
            if cell['terrain_id'] not in {'T_GROUND', 'T_AISLE'}:
                continue
            x = minx + (cell['col'] + 0.5) * cell_size_m
            y = maxy - (cell['row'] + 0.5) * cell_size_m
            if door.distance(Point(x, y)) <= door.boundary.length / 2 + cell_size_m:
                reachable = True
                break
        door_report.append(dict(id=f'D{number + 1:02d}', reachable=reachable))
    report = dict(
        name=name, scale=dict(meters_per_unit=meters_per_unit, source='显式参数'),
        grid=dict(columns=columns, rows=rows, cell_size_m=cell_size_m,
                  origin=(round(minx, 3), round(maxy, 3)), y_axis='down'),
        counts=({kind: terrain.get(kind, 0) for kind in KINDS}),
        areas_m2={kind: round(terrain.get(kind, 0) * cell_size_m ** 2, 1) for kind in KINDS},
        passable_cells=len(passable), components=sizes,
        largest_component=sizes[main] if main is not None else 0,
        zones=zone_report, doors=door_report,
        rule=dict(lane_clearance_m=lane_clearance_m,
                  aisle='内部未压障碍且距障碍≤阈值的畅通格',
                  ground='内部畅通但距障碍大于阈值的格',
                  doors_open=doors_open),
        warnings=[
            '通路按网格距离推导，不代替现场通行验收，也不含门常开、消防与工艺开口判断。',
            '分区与门的名称未从图纸文字自动套用；编号仅用于本轮报告。',
        ],
    )
    layout = make_layout(cells, columns, rows, zones, cell_size_m, minx, maxy, name)
    return dict(layout=layout, report=report, cells=cells, zones=zones,
                doors=doors, floor=floor, walls=walls, obstacles=obstacles,
                bounds=(minx, miny, maxx, maxy))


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


def make_layout(cells, columns, rows, zones, cell_size_m, minx, maxy, name):
    zone_cells = defaultdict(set)
    for cell in cells:
        if cell['zone_id']:
            zone_cells[cell['zone_id']].add((cell['col'], cell['row']))
    zone_rows = []
    for number, zone in enumerate(zones):
        zone_id = f'Z{number + 1:02d}'
        if zone_cells[zone_id]:
            zone_rows.append(dict(id=zone_id, name=f'CAD 分区 {number + 1}', category='cad',
                                  color='#5082a0', rects=spans(zone_cells[zone_id])))
    return dict(schema_version='0.2.0', project_id=hashlib.sha1(name.encode('utf-8') + repr((columns, rows)).encode()).hexdigest()[:32],
                name=name,
                layout=dict(
                    id=f'aisle-middle-{columns}x{rows}', name=name, revision=1,
                    grid=dict(columns=columns, rows=rows, cell_size_m=cell_size_m,
                              origin='top_left', axis='x_right_y_down',
                              default_terrain_id='T_OUTSIDE'),
                    terrain_types=deepcopy(TERRAIN), zones=zone_rows, cells=cells,
                    annotations=[]))


def preview_svg(result, path):
    minx, miny, maxx, maxy = result['bounds']
    width, height = maxx - minx, maxy - miny
    scale = 12
    side = result['report']['grid']['cell_size_m']
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width * scale:.0f}" '
             f'height="{height * scale:.0f}" viewBox="0 0 {width:.3f} {height:.3f}">'
             f'<rect width="100%" height="100%" fill="#f7f9f7"/>']
    for cell in result['cells']:
        if cell['terrain_id'] == 'T_OUTSIDE':
            continue
        color = next(item['color'] for item in TERRAIN if item['id'] == cell['terrain_id'])
        parts.append(f'<rect x="{cell["col"] * side:.3f}" y="{cell["row"] * side:.3f}" '
                     f'width="{side:.3f}" height="{side:.3f}" fill="{color}"/>')
    for zone in result['zones']:
        coords = ' '.join(f'{x - minx:.3f},{maxy - y:.3f}' for x, y in zone.exterior.coords)
        parts.append(f'<polygon points="{coords}" fill="none" stroke="#d97706" stroke-width="0.15" stroke-dasharray="0.5 0.3"/>')
    for door in result['doors']:
        point = door.representative_point()
        parts.append(f'<circle cx="{point.x - minx:.3f}" cy="{maxy - point.y:.3f}" r="0.55" fill="#16a34a" opacity="0.85"/>')
    parts.append(f'<text x="0.6" y="1.6" font-size="1.6" fill="#111827">'
                 f'通路 {result["report"]["areas_m2"]["T_AISLE"]:.0f} m² · '
                 f'地面 {result["report"]["areas_m2"]["T_GROUND"]:.0f} m² · '
                 f'分区 {len(result["zones"])} · 门 {len(result["doors"])}（绿点）</text>')
    parts.append('</svg>')
    Path(path).write_text(''.join(parts), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--entities', type=Path, required=True, help='图层整理链产出的实体 JSONL')
    parser.add_argument('--roles', type=Path, required=True,
                        help='角色 JSON：{"wall":["WALLS"],"obstacle":["RACKING","COLUMNS"],"zone":["ZONES"],"door":["DOORS"]}')
    parser.add_argument('--meters-per-unit', type=float, required=True, help='显式单位换算，例如毫米图为 0.001')
    parser.add_argument('--lane-clearance', type=float, default=1.6, help='通路判定：距障碍不超过该米数')
    parser.add_argument('--cell', type=float, default=1.0, help='网格边长（米）')
    parser.add_argument('--name', default='CAD 中间转化 · 通路')
    parser.add_argument('--out', type=Path, required=True, help='输出目录（必须不存在）')
    args = parser.parse_args()
    try:
        require(not args.out.exists(), 'OUTPUT_EXISTS')
        roles = json.loads(args.roles.read_text(encoding='utf-8-sig'))
        entities = load_entities(args.entities)
        result = middle_convert(entities, roles, args.meters_per_unit,
                                lane_clearance_m=args.lane_clearance, cell_size_m=args.cell,
                                name=args.name)
        args.out.mkdir(parents=True)
        (args.out / 'layout.json').write_text(
            json.dumps(result['layout'], ensure_ascii=False, indent=1), encoding='utf-8')
        (args.out / 'report.json').write_text(
            json.dumps(result['report'], ensure_ascii=False, indent=1), encoding='utf-8')
        preview_svg(result, args.out / 'preview.svg')
        print(json.dumps(dict(out=str(args.out), aisle=result['report']['areas_m2']['T_AISLE'],
                              ground=result['report']['areas_m2']['T_GROUND'],
                              zones=len(result['report']['zones']),
                              components=result['report']['components']), ensure_ascii=False))
    except (MiddleConversionError, OSError, KeyError, TypeError) as error:
        parser.exit(2, f'AISLE_MIDDLE_BLOCKED: {error}\n')


if __name__ == '__main__':
    main()
