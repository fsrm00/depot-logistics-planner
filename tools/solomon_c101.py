"""Offline, provenance-checked C101 import; editor geometry is display-only."""
from collections import defaultdict
from copy import deepcopy
import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import math
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'examples' / 'solomon' / 'source_20261104' / 'C101_VROOM.txt'
EXPECTED_SHA256 = 'a6da75152d182d60ecd2c6f854296f5be452f92282d096adebcf5d99a7f16516'
OUTPUT = ROOT / 'examples' / 'solomon' / 'C101'
COLUMNS = ('source_node_id', 'x', 'y', 'demand', 'ready_time', 'due_time', 'service_time')


def sha256(content):
    return hashlib.sha256(content).hexdigest()


def numeric(token):
    try:
        value = Decimal(token)
    except InvalidOperation as error:
        raise ValueError('非法数值：' + token) from error
    if not value.is_finite():
        raise ValueError('禁止非有限数值')
    return int(value) if value == value.to_integral_value() else float(value)


def parse_instance(raw):
    lines = [(position + 1, line.strip()) for position, line in enumerate(raw.decode('utf-8-sig').splitlines()) if line.strip()]
    if lines[0][1].upper() != 'C101':
        raise ValueError('不是C101实例原文')
    vehicle = next(index for index, (_, line) in enumerate(lines) if line == 'VEHICLE')
    customer = next(index for index, (_, line) in enumerate(lines) if line == 'CUSTOMER')
    if lines[vehicle + 1][1].split() != ['NUMBER', 'CAPACITY']:
        raise ValueError('缺少车队表头')
    fleet_tokens = lines[vehicle + 2][1].split()
    if len(fleet_tokens) != 2:
        raise ValueError('车队定义须有2列')
    vehicle_count, capacity = map(numeric, fleet_tokens)
    if type(vehicle_count) is not int or vehicle_count <= 0 or capacity <= 0:
        raise ValueError('车队数量/容量无效')
    if not lines[customer + 1][1].startswith('CUST NO.'):
        raise ValueError('缺少客户表头')
    nodes = []
    for line_number, line in lines[customer + 2:]:
        tokens = line.split()
        if len(tokens) != 7:
            raise ValueError(f'第{line_number}行不是7列')
        values = [numeric(token) for token in tokens]
        source_id, coordinate_x, coordinate_y, demand, ready, due, service = values
        if type(source_id) is not int or source_id < 0 or min(demand, ready, due, service) < 0 or ready > due:
            raise ValueError(f'第{line_number}行节点/需求/时间窗无效')
        nodes.append(dict(id=f'C101:N{source_id:03d}', source_node_id=source_id,
                          role='depot' if source_id == 0 else 'customer',
                          coordinates=dict(x=coordinate_x, y=coordinate_y), demand=demand,
                          ready_time=ready, due_time=due, service_time=service,
                          source_line=line_number, raw_columns=dict(zip(COLUMNS, tokens))))
    ids = [node['source_node_id'] for node in nodes]
    if len(ids) != 101 or len(set(ids)) != 101 or set(ids) != set(range(101)):
        raise ValueError('须为101个唯一节点，ID完整覆盖0..100')
    if any(node['demand'] > capacity for node in nodes):
        raise ValueError('不可拆需求超过单车容量')
    return dict(instance_id='C101', vehicle_count=vehicle_count, capacity=capacity,
                raw_fleet_columns=fleet_tokens, source_header=lines[customer + 1][1],
                nodes=sorted(nodes, key=lambda node: node['source_node_id']))


def distance_matrix(nodes):
    return [[math.hypot(float(first['coordinates']['x']) - float(second['coordinates']['x']),
                        float(first['coordinates']['y']) - float(second['coordinates']['y']))
             for second in nodes] for first in nodes]


def display_project(parsed):
    from domain import new_project

    nodes = parsed['nodes']
    minimum_x = min(node['coordinates']['x'] for node in nodes)
    maximum_x = max(node['coordinates']['x'] for node in nodes)
    minimum_y = min(node['coordinates']['y'] for node in nodes)
    maximum_y = max(node['coordinates']['y'] for node in nodes)
    scale, padding = 1, 3
    mapping = dict(version='c101-display-v1', display_cells_per_original_coordinate_unit=scale,
                   padding_cells=padding, original_x_min=minimum_x, original_y_max=maximum_y,
                   original_bounds=dict(x_min=minimum_x, x_max=maximum_x, y_min=minimum_y, y_max=maximum_y),
                   col_formula='padding + round_half_up((x - x_min) * scale)',
                   row_formula='padding + round_half_up((y_max - y) * scale)',
                   editor_center_formula='(col + 0.5, row + 0.5)',
                   inverse_before_rounding=dict(x='x_min + (col-padding)/scale', y='y_max - (row-padding)/scale'),
                   axis='original_y_up_to_editor_row_down',
                   editor_cell_size_m=1.0, physical_interpretation=None,
                   warning='编辑器的1m格仅为显示容器；原坐标/容量/时间不是现场m/kg/min；不得用显示格计算基准距离')
    anchors = {}
    groups = defaultdict(list)
    for node in nodes:
        column = padding + int((Decimal(str(node['coordinates']['x'])) - Decimal(str(minimum_x))).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
        row = padding + int((Decimal(str(maximum_y)) - Decimal(str(node['coordinates']['y']))).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
        anchors[node['id']] = dict(col=column, row=row)
        groups[(column, row)].append(node)
    columns = max(point['col'] for point in anchors.values()) + padding + 1
    rows = max(point['row'] for point in anchors.values()) + padding + 1
    project = new_project('Solomon C101（抽象单位显示，非现场米制）', columns, rows)
    project['project_id'] = 'project-C101-' + EXPECTED_SHA256[:16]
    layout = project['layout']
    layout['id'] = 'layout-C101-display-v1-' + EXPECTED_SHA256[:16]
    zone_keys = {}
    for (column, row), members in groups.items():
        source_ids = [node['source_node_id'] for node in members]
        zone_id = 'marker-C101-' + '-'.join(f'{source_id:03d}' for source_id in source_ids)
        zone_keys[(column, row)] = zone_id
        layout['zones'].append(dict(id=zone_id,
                                    name='0仓库' if source_ids == [0] else '/'.join(f'C{source_id:03d}' for source_id in source_ids),
                                    category='benchmark_display_only', color='#DC2626' if 0 in source_ids else '#2563EB',
                                    note='仅节点显示标记，非物理分区/障碍。业务节点在benchmark_case.json：' + ','.join(node['id'] for node in members)))
    layout['cells'] = [dict(col=column, row=row, terrain_id='T_GROUND', zone_id=zone_keys.get((column, row)))
                       for row in range(rows) for column in range(columns)]
    layout['annotations'] = [dict(id=node['id'], text=f"{node['source_node_id']} {'仓库' if node['role'] == 'depot' else '客户'}（抽象坐标）",
                                  anchor=anchors[node['id']]) for node in nodes]
    layout['extensions'] = dict(benchmark_display=dict(mode='solomon_vrptw', benchmark_case_file='benchmark_case.json',
                                                      source_sha256=EXPECTED_SHA256, display_only=True, mapping=mapping))
    collisions = [[node['id'] for node in members] for members in groups.values() if len(members) > 1]
    return project, mapping, anchors, collisions


def documents(raw, provenance):
    from business import layout_reference
    from storage import load_project

    if sha256(raw) != EXPECTED_SHA256 or provenance.get('sha256') != EXPECTED_SHA256:
        raise ValueError('原文或来源记录SHA256与已授权源不符')
    if not provenance.get('url') or not provenance.get('retrieved_at'):
        raise ValueError('来源缺少URL或获取时间')
    parsed = parse_instance(raw)
    project, mapping, anchors, collisions = display_project(parsed)
    project = load_project(json.dumps(project, ensure_ascii=False))
    distances = distance_matrix(parsed['nodes'])
    nodes = deepcopy(parsed['nodes'])
    for node in nodes:
        node['display_anchor'] = anchors[node['id']]
    case = dict(schema_version='0.1.0', document_type='benchmark_case', mode='solomon_vrptw', instance_id='C101',
                source=dict(provenance, local_file='source/C101_VROOM.txt', metadata_file='source/source.json',
                            direct_sintef_download=False, original_bytes=len(raw)),
                source_column_names=list(COLUMNS), source_header=parsed['source_header'],
                units=dict(coordinates='solomon_coordinate_unit', distance='solomon_distance_unit',
                           demand='solomon_demand_unit', capacity='solomon_demand_unit',
                           time='solomon_time_unit', service_time='solomon_time_unit', physical_interpretation=None),
                fleet=dict(vehicle_count=parsed['vehicle_count'], capacity=parsed['capacity'],
                           capacity_unit='solomon_demand_unit', homogeneous=True, raw_columns=parsed['raw_fleet_columns']),
                nodes=nodes, display_mapping=mapping, layout_ref=layout_reference(project),
                mapping_report=dict(source_nodes=101, mapped_nodes=len(anchors), unmapped_ids=[],
                                    duplicate_ids=[], out_of_bounds=[], display_collision_groups=collisions),
                matrices=dict(node_ids=[node['id'] for node in nodes], dtype='float64', metric='euclidean_original_coordinates',
                              distance_unit='solomon_distance_unit', travel_time_unit='solomon_time_unit',
                              travel_time_per_distance=1.0, rounding='none_per_arc',
                              distance=distances, travel_time=deepcopy(distances)),
                standard_profile=dict(single_depot=True, homogeneous_fleet=True, split_demands=False,
                                      customers_served_exactly_once=True, waiting_allowed=True,
                                      time_window_event='service_start', service_time_included=True,
                                      route_start_and_end='C101:N000', depot_return_deadline=nodes[0]['due_time'],
                                      objective_order=['min_used_vehicles', 'min_total_euclidean_distance']),
                solve_status='not_run')
    return project, case


def unique_directory(path):
    if path.exists():
        path = path.with_name(path.name + '-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    path.mkdir(parents=True, exist_ok=False)
    return path


def write_json(path, value):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def build(output_path=OUTPUT, preview_root=None):
    raw = SOURCE.read_bytes()
    metadata_path = SOURCE.with_name('source.json')
    metadata_bytes = metadata_path.read_bytes()
    provenance = json.loads(metadata_bytes.decode('utf-8-sig'))
    project, case = documents(raw, provenance)
    output = unique_directory(output_path)
    (output / 'source').mkdir()
    (output / 'source' / SOURCE.name).write_bytes(raw)
    (output / 'source' / 'source.json').write_bytes(metadata_bytes)
    write_json(output / 'Solomon_C101_场地.json', project)
    write_json(output / 'benchmark_case.json', case)
    preview = unique_directory(preview_root / 'projects' / 'Solomon_C101_20261104') if preview_root is not None else None
    if preview is not None:
        for name in ('Solomon_C101_场地.json', 'benchmark_case.json'):
            (preview / name).write_bytes((output / name).read_bytes())
    open_instruction = (f'打开：启动S1-preview-20261103，在页面“打开”选择其projects/{preview.name}/Solomon_C101_场地.json。\n'
                        if preview is not None else '打开候选：现有编辑器选择本目录Solomon_C101_场地.json；尚未发布到试用目录，浏览器验收未执行。\n')
    instructions = ('Solomon C101 显示场地与独立基准\n\n'
                    '来源：主控提供的VROOM公开镜像；不是本轮直接从SINTEF下载。source内逐字节保留原文及来源记录。\n'
                    + open_instruction +
                    'benchmark_case.json是独立基准输入，不是编辑器项目或厂内业务场景，不能用项目打开按钮加载。\n'
                    '红色0为仓库，蓝色C001—C100为服务点。底图全部地面，无墙体/道路限制；节点着色仅显示标记。\n'
                    '旧UI不绘制annotations，因此同时用兼容的显示分区标记点；101个独立业务节点仍在benchmark_case.nodes。\n'
                    '显示：每原坐标单位映射1格，左/上留3格；col=3+(x-x_min)，row=3+(y_max-y)，格心为(col+.5,row+.5)。\n'
                    '1m编辑格仅为显示容器，不代表原坐标是真实米。容量200不是kg，时间窗/服务时长不是现场分钟。\n'
                    '矩阵直接用原坐标欧氏float64，未按边取整，travel_time数值等于distance；不走网格绕行，不含等待/服务时间。\n'
                    '完整原始七列、车队、原单位与稳定节点ID均独立保留；同一显示格不合并业务节点。\n'
                    '生成时尚未求解；求解结果以独立验证通过的 solve_result.json 为准。不引用未经核实的BKS。\n'
                    '保存到编辑器projects内，停止前先保存，然后在启动窗口Ctrl+C。旧场地、UI和源文件未改。\n')
    (output / '打开与单位说明.txt').write_text(instructions, encoding='utf-8-sig')
    files = {str(path.relative_to(output)).replace('\\', '/'): sha256(path.read_bytes())
             for path in output.rglob('*') if path.is_file()}
    manifest = dict(created_at=datetime.datetime.now().astimezone().isoformat(), source_path=str(SOURCE),
                    source_sha256=EXPECTED_SHA256, provenance=provenance, output=str(output),
                    preview_copy=str(preview) if preview is not None else None, layout_ref=case['layout_ref'], files_sha256=files,
                    counts=dict(nodes=101, customers=100, depots=1, vehicles=case['fleet']['vehicle_count'], capacity=case['fleet']['capacity']),
                    no_network=True, solve_status='not_run')
    write_json(output / 'manifest.json', manifest)
    return output, preview, project, case


if __name__ == '__main__':
    sys.path.insert(0, str(ROOT))
    output, preview, _, _ = build()
    print(json.dumps(dict(output=str(output), preview=str(preview)), ensure_ascii=False), flush=True)
