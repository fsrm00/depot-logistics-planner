"""Controlled layout extension and atomic drawing operations for benchmark nodes."""
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
import math
import re

UNITS = dict(coordinates='solomon_coordinate_unit', distance='solomon_distance_unit',
             demand='solomon_demand_unit', capacity='solomon_demand_unit', time='solomon_time_unit',
             service_time='solomon_time_unit', physical_interpretation=None)
ATTRIBUTES = {'source_node_id', 'role', 'demand', 'ready_time', 'due_time', 'service_time'}
SCENE_COMMANDS = {'configure_solomon_scene', 'edit_solomon_settings', 'add_solomon_node', 'add_solomon_nodes', 'move_solomon_node', 'edit_solomon_node'}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def check(condition, message):
    if not condition:
        raise ValueError(message)


def fields(value, required, optional=()):
    check(isinstance(value, dict) and set(required) <= value.keys() <= set(required) | set(optional), '场景字段缺失、类型错误或包含未支持字段')


def number(value, nonnegative=True):
    try:
        return type(value) in (int, float) and math.isfinite(value) and (not nonnegative or value >= 0)
    except OverflowError:
        return False


def scene_extension(layout):
    extensions = layout.get('extensions', {})
    return extensions.get('solomon_scene') if isinstance(extensions, dict) else None


def coordinates(anchor, mapping):
    scale = Decimal(str(mapping['cells_per_unit']))
    return dict(x=float(Decimal(str(mapping['origin_x'])) + (Decimal(anchor['col']) - Decimal(mapping['offset_col'])) / scale),
                y=float(Decimal(str(mapping['origin_y'])) - (Decimal(anchor['row']) - Decimal(mapping['offset_row'])) / scale))


def validate_scene_layout(layout, complete=False):
    scene = scene_extension(layout)
    check(scene is not None, '项目没有solomon_scene绘图属性')
    fields(scene, ('version', 'mode', 'instance_id', 'mapping', 'units', 'fleet', 'nodes', 'provenance', 'import_baseline_hash'))
    check(scene['version'] == '0.1.0' and scene['mode'] == 'solomon_vrptw' and scene['instance_id'] == 'C101', '未支持的场景版本或模式')
    mapping = scene['mapping']
    fields(mapping, ('version', 'origin_x', 'origin_y', 'offset_col', 'offset_row', 'cells_per_unit', 'y_axis'))
    check(mapping['version'] == 'grid-to-abstract-v1' and mapping['y_axis'] == 'up', '未支持的坐标逆变换')
    check(number(mapping['origin_x'], False) and number(mapping['origin_y'], False) and
          type(mapping['offset_col']) is int and type(mapping['offset_row']) is int and
          number(mapping['cells_per_unit']) and mapping['cells_per_unit'] > 0, '坐标逆变换参数无效')
    check(scene['units'] == UNITS, '单位必须明确为Solomon抽象坐标/需求/时间单位，不能替换为现场米、kg或分钟')
    fleet = scene['fleet']
    fields(fleet, ('vehicle_count', 'capacity', 'homogeneous'))
    check(type(fleet['vehicle_count']) is int and 1 <= fleet['vehicle_count'] <= 100 and
          type(fleet['capacity']) is int and fleet['capacity'] > 0 and fleet['homogeneous'] is True, '同质车队数量/容量无效')
    provenance = scene['provenance']
    check(isinstance(provenance, dict) and isinstance(provenance.get('source_sha256'), str) and
          re.fullmatch('[0-9a-f]{64}', provenance['source_sha256']) is not None, '导入来源SHA256缺失')
    check(isinstance(scene['import_baseline_hash'], str) and re.fullmatch('[0-9a-f]{64}', scene['import_baseline_hash']) is not None, '导入对照摘要缺失')
    check(isinstance(scene['nodes'], list) and len(scene['nodes']) <= 101, '节点属性须为数组，C101最多101节点')
    annotations = layout['annotations']
    check(isinstance(annotations, list) and all(isinstance(node, dict) for node in annotations), '节点几何数组无效')
    ids = [node.get('id') for node in annotations]
    check(all(isinstance(node_id, str) for node_id in ids) and len(ids) == len(set(ids)), '几何节点ID为空或重复')
    geometry = {node['id']: node for node in annotations}
    property_ids = []
    for node in scene['nodes']:
        fields(node, ATTRIBUTES | {'id'})
        node_id = node['id']
        check(type(node['source_node_id']) is int and 0 <= node['source_node_id'] <= 100 and
              node_id == f"C101:N{node['source_node_id']:03d}", '节点稳定ID/source_node_id不匹配')
        check(node['role'] == ('depot' if node['source_node_id'] == 0 else 'customer'), '仓库0/客户角色不匹配')
        check(type(node['demand']) is int and 0 <= node['demand'] <= fleet['capacity'], '需求须为已知非负整数且不超过容量；null不当0')
        check(all(number(node[key]) for key in ('ready_time', 'due_time', 'service_time')) and node['ready_time'] <= node['due_time'], '时间窗或服务时长无效')
        check(node['source_node_id'] != 0 or node['demand'] == 0, '仓库需求须为0')
        check(node_id in geometry, '节点属性没有对应绘图几何')
        anchor = geometry[node_id].get('anchor')
        fields(anchor, ('col', 'row'))
        check(type(anchor['col']) is int and type(anchor['row']) is int and 0 <= anchor['col'] < layout['grid']['columns'] and
              0 <= anchor['row'] < layout['grid']['rows'], '节点接入格越界或非整格')
        check(all(number(value, False) for value in coordinates(anchor, mapping).values()), '逆变换坐标无效')
        property_ids.append(node_id)
    check(len(property_ids) == len(set(property_ids)), '节点属性ID重复')
    check(set(property_ids) == set(ids), '绘图节点缺属性或属性缺几何')
    if complete:
        check({node['source_node_id'] for node in scene['nodes']} == set(range(101)), 'C101场景须有仓库0和完整100客户；不得丢点')
    return scene


def semantic_input(layout):
    scene = validate_scene_layout(layout, complete=True)
    geometry = {node['id']: node for node in layout['annotations']}
    nodes = sorted(scene['nodes'], key=lambda node: node['source_node_id'])
    return dict(nodes=[dict(node, coordinates=coordinates(geometry[node['id']]['anchor'], scene['mapping'])) for node in nodes],
                fleet=deepcopy(scene['fleet']), units=deepcopy(scene['units']))


def scene_reference(project):
    value = deepcopy(project)
    value.pop('editor_state', None)
    layout = value['layout']
    for collection in ('terrain_types', 'zones', 'annotations'):
        layout[collection].sort(key=lambda item: item['id'])
    layout['cells'].sort(key=lambda item: (item['row'], item['col']))
    return dict(project_id=project['project_id'], layout_id=layout['id'], revision=layout['revision'],
                scene_hash=digest(value), canonicalization='scene-file-v1')


def apply_scene_command(layout, kind, payload):
    if kind == 'configure_solomon_scene':
        fields(payload, ('scene',))
        check(scene_extension(layout) is None and not layout['annotations'], '场景已初始化或已有未关联注释，不能重置来源基线')
        layout.setdefault('extensions', {})['solomon_scene'] = deepcopy(payload['scene'])
        check(payload['scene'].get('nodes') == [], '初始化不接受直接写好的节点；请用新增节点绘图命令')
    else:
        scene = validate_scene_layout(layout)
        if kind == 'edit_solomon_settings':
            fields(payload, ('fleet', 'mapping'))
            scene['fleet'] = deepcopy(payload['fleet'])
            scene['mapping'] = deepcopy(payload['mapping'])
        elif kind in ('add_solomon_node', 'add_solomon_nodes'):
            fields(payload, ('node',) if kind == 'add_solomon_node' else ('nodes',))
            incoming = [payload['node']] if kind == 'add_solomon_node' else payload['nodes']
            check(isinstance(incoming, list) and bool(incoming), '新增节点数组不能为空')
            for node in incoming:
                fields(node, ('id', 'text', 'anchor', 'attributes'))
                fields(node['attributes'], ATTRIBUTES)
                check(isinstance(node['text'], str), '节点文本须为字符串')
                layout['annotations'].append(dict(id=node['id'], text=node['text'], anchor=deepcopy(node['anchor'])))
                scene['nodes'].append(dict(id=node['id'], **deepcopy(node['attributes'])))
        elif kind == 'move_solomon_node':
            fields(payload, ('id', 'anchor'))
            matches = [node for node in layout['annotations'] if node['id'] == payload['id']]
            check(len(matches) == 1, '移动的节点不存在或重复')
            matches[0]['anchor'] = deepcopy(payload['anchor'])
        elif kind == 'edit_solomon_node':
            fields(payload, ('id', 'attributes'))
            fields(payload['attributes'], (), ATTRIBUTES - {'source_node_id'})
            check(bool(payload['attributes']), '属性修改不能为空')
            matches = [node for node in scene['nodes'] if node['id'] == payload['id']]
            check(len(matches) == 1, '编辑的节点不存在或重复')
            matches[0].update(deepcopy(payload['attributes']))
        else:
            raise ValueError('未知场景绘图命令')
    validate_scene_layout(layout)
