"""Versioned business scenarios; no routing or scheduling implementation."""
from copy import deepcopy
import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from uuid import uuid4
from core.domain_model import OUTSIDE, cell_map, value


VERSION = '0.1.0'
KINDS = {'cargo', 'container', 'carrier_tool', 'vehicle', 'location', 'site', 'zone'}
RESOURCE_KINDS = {'container', 'carrier_tool', 'vehicle'}
PURPOSES = {'display', 'validation', 'eligibility', 'constraint', 'objective'}
COLLECTIONS = {'types', 'objects', 'tasks', 'constraints'}


class ScenarioError(Exception):
    def __init__(self, code, message, path='', status=400):
        self.issue = dict(code=code, message=message, severity='error', path=path, object_ids=[])
        self.status = status
        super().__init__(message)


def check(condition, message, path='', code='INVALID_SCHEMA'):
    if not condition:
        raise ScenarioError(code, message, path)


def shape(value, required, optional=(), path=''):
    check(isinstance(value, dict), '必须是对象', path)
    check(not (set(value) - set(required) - set(optional)), '存在未支持字段，未保存或丢弃该字段', path)
    check(set(required) <= set(value), '缺少必填字段：' + ','.join(sorted(set(required) - set(value))), path)


def text(value, path):
    check(isinstance(value, str) and bool(value.strip()), '必须是非空字符串', path)


def number(value):
    return type(value) is int or type(value) is float and math.isfinite(value)


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def layout_reference(project, *, legacy=True, without_marks=False):
    layout = deepcopy(project['layout'])
    revision = layout.pop('revision')
    layout.pop('editor_state', None)
    if not legacy or without_marks:
        extensions = layout.get('extensions')
        if isinstance(extensions, dict) and 'map_marks' in extensions:
            extensions.pop('map_marks')
            if not extensions:
                layout.pop('extensions')
    if not legacy:
        layout['annotations'] = [note for note in layout['annotations'] if note.get('kind') != 'drawing_label']
        extensions = layout.get('extensions')
        if isinstance(extensions, dict) and 'drawing_geometry' in extensions:
            extensions.pop('drawing_geometry')
            if not extensions:
                layout.pop('extensions')
    for name in ('terrain_types', 'zones', 'annotations'):
        layout[name].sort(key=lambda item: item['id'])
    layout['cells'].sort(key=lambda item: (item['row'], item['col']))
    return dict(layout_id=layout['id'], revision=revision,
                content_hash=hashlib.sha256(json_text(layout).encode('utf-8')).hexdigest(),
                hash_algorithm='sha256', canonicalization='layout-content-v1' if legacy else 'layout-content-v2')


def matches_layout(reference, project, current=None):
    current = current or layout_reference(project, legacy=False)
    if not isinstance(reference, dict) or reference.get('layout_id') != current['layout_id']:
        return False
    if type(reference.get('revision')) is not int or reference['revision'] < 0:
        return False
    if reference.get('canonicalization') == 'layout-content-v1':
        return any(reference == {**candidate, 'revision': reference.get('revision')}
                   for candidate in (layout_reference(project, legacy=True),
                                     layout_reference(project, legacy=True, without_marks=True)))
    return reference == {**current, 'revision': reference.get('revision')}


def content_hash(scenario):
    value = deepcopy(scenario)
    value.pop('revision')
    return hashlib.sha256(json_text(value).encode('utf-8')).hexdigest()


def empty_scenario(project, name='未命名业务场景'):
    return dict(schema_version=VERSION, scenario_id=uuid4().hex, name=name, revision=0,
                layout_ref=layout_reference(project, legacy=False), types=[], objects=[], tasks=[], constraints=[],
                day=dict(id=uuid4().hex, date=None, time_zone='Asia/Shanghai', resource_states=[], inventory=[]))


def quantity(value, unit, path, warnings, positive=False, integer=False):
    shape(value, ('value', 'unit'), path=path)
    text(value['unit'], path + '.unit')
    check(value['unit'] == unit, '单位不匹配；本版不自动换算', path + '.unit', 'UNIT_MISMATCH')
    amount = value['value']
    if amount is None:
        warnings.append(dict(code='UNKNOWN_VALUE', message='待补录；未知不按0处理', severity='warning', path=path + '.value', object_ids=[]))
        return
    check(number(amount) and (not integer or type(amount) is int), '数量必须为有限数值，资源数量须为整数', path + '.value')
    check(amount > 0 if positive else amount >= 0, '数量范围不合法', path + '.value')


def attribute_value(value, definition, path):
    shape(value, ('value', 'unit'), path=path)
    check(value['unit'] == definition['unit'], '属性单位不匹配', path + '.unit', 'UNIT_MISMATCH')
    actual = value['value']
    if actual is None:
        check(definition['nullable'], '此属性不允许null', path + '.value')
        return
    kind = definition['value_type']
    valid = (number(actual) if kind == 'number' else type(actual) is int if kind == 'integer'
             else isinstance(actual, str) if kind == 'string' else type(actual) is bool)
    check(valid, '属性值类型不匹配', path + '.value')


def index_items(items, path):
    check(isinstance(items, list), '必须是列表', path)
    result = {}
    for position, item in enumerate(items):
        item_path = f'{path}[{position}]'
        check(isinstance(item, dict), '列表元素必须是对象', item_path)
        text(item.get('id'), item_path + '.id')
        check(item['id'] not in result, 'ID重复', item_path + '.id', 'DUPLICATE_ID')
        result[item['id']] = item
    return result


def validate_scenario(scenario, project):
    warnings = []
    try:
        json_text(scenario)
        _validate(scenario, project, warnings)
    except ScenarioError as error:
        return [error.issue, *warnings]
    except (TypeError, ValueError, KeyError, RecursionError):
        return [dict(code='INVALID_SCHEMA', message='字段形状或数值无效', severity='error', path='', object_ids=[]), *warnings]
    return warnings


def _validate(scenario, project, warnings):
    shape(scenario, ('schema_version', 'scenario_id', 'name', 'revision', 'layout_ref', 'types', 'objects', 'day', 'tasks', 'constraints'))
    check(scenario['schema_version'] == VERSION, '业务协议仅支持0.1.0', 'schema_version', 'UNSUPPORTED_VERSION')
    text(scenario['scenario_id'], 'scenario_id')
    text(scenario['name'], 'name')
    check(type(scenario['revision']) is int and scenario['revision'] >= 0, 'revision须为非负整数', 'revision')
    check(matches_layout(scenario['layout_ref'], project), '布局内容或身份已改变，请重新绑定或打开原布局', 'layout_ref', 'LAYOUT_CONFLICT')
    types = index_items(scenario['types'], 'types')
    definitions = {}
    for type_id, item in types.items():
        path = 'types.' + type_id
        shape(item, ('id', 'kind', 'name', 'attributes'), ('quantity_unit',), path)
        check(item['kind'] in KINDS, '未知对象角色；设备名称请放name或自定义属性', path + '.kind')
        text(item['name'], path + '.name')
        if item['kind'] == 'cargo':
            text(item.get('quantity_unit'), path + '.quantity_unit')
        else:
            check('quantity_unit' not in item, '资源数量属于day，不属于类型', path + '.quantity_unit')
        check(isinstance(item['attributes'], list), '属性定义须为列表', path + '.attributes')
        definition_map = {}
        for definition in item['attributes']:
            definition_path = path + '.attributes'
            shape(definition, ('key', 'label', 'value_type', 'unit', 'nullable', 'required', 'purposes'), ('default',), definition_path)
            text(definition['key'], definition_path + '.key')
            text(definition['label'], definition_path + '.label')
            check(definition['key'] not in definition_map, '属性key重复', definition_path + '.key', 'DUPLICATE_ID')
            check(definition['value_type'] in ('number', 'integer', 'string', 'boolean'), '未知属性类型', definition_path)
            check(type(definition['nullable']) is bool and type(definition['required']) is bool, 'nullable/required须为布尔', definition_path)
            purposes = definition['purposes']
            check(isinstance(purposes, list) and purposes and all(isinstance(purpose, str) and purpose in PURPOSES for purpose in purposes), '属性用途须明确', definition_path + '.purposes')
            if definition['value_type'] in ('number', 'integer'):
                text(definition['unit'], definition_path + '.unit')
            else:
                check(definition['unit'] is None, '文字/布尔属性unit须为null', definition_path + '.unit')
            if 'default' in definition:
                attribute_value(definition['default'], definition, definition_path + '.default')
            definition_map[definition['key']] = definition
            if set(purposes) & {'eligibility', 'constraint', 'objective'}:
                warnings.append(dict(code='UNSUPPORTED_FEATURE', severity='warning', path=definition_path + '.' + definition['key'],
                                     message='属性已保存；资源筛选/约束/目标尚未执行，不代表求解生效', object_ids=[type_id]))
        definitions[type_id] = definition_map
    objects = index_items(scenario['objects'], 'objects')
    locations = {item['id'] for item in objects.values() if types.get(item.get('type_id'), {}).get('kind') == 'location'}
    zones = {zone['id'] for zone in project['layout']['zones']}
    grid = project['layout']['grid']
    cells = cell_map(project['layout'])
    workstations = {note['id'] for note in project['layout']['annotations'] if note.get('kind') == 'workstation'}
    for object_id, item in objects.items():
        path = 'objects.' + object_id
        shape(item, ('id', 'type_id', 'name', 'attributes'), ('zone_id', 'access_points', 'workstation_id'), path)
        check(isinstance(item['type_id'], str) and item['type_id'] in types, '类型引用不存在', path + '.type_id', 'UNKNOWN_REFERENCE')
        text(item['name'], path + '.name')
        kind = types[item['type_id']]['kind']
        if kind in ('location', 'zone'):
            check('zone_id' in item, '业务位置/区域须明确zone_id（可为null）', path + '.zone_id')
            check(item['zone_id'] is None or isinstance(item['zone_id'], str) and item['zone_id'] in zones,
                  '分区引用不存在', path + '.zone_id', 'UNKNOWN_REFERENCE')
            if kind == 'zone':
                check(item['zone_id'] is not None, '区域属性必须关联布局分区', path + '.zone_id')
        else:
            check('zone_id' not in item, '此角色不使用zone_id，时态位置保存在day', path)
        if kind == 'location':
            if 'workstation_id' in item:
                text(item['workstation_id'], path + '.workstation_id')
                if item['workstation_id'] not in workstations:
                    warnings.append(dict(code='UNKNOWN_REFERENCE', severity='warning', path=path+'.workstation_id',
                                         message='关联工位已不存在，请重新选择或解除关联', object_ids=[object_id]))
            points = item.get('access_points')
            check(isinstance(points, list) and points, '业务位置须有至少一个接入格', path + '.access_points')
            for point in points:
                shape(point, ('col', 'row'), path=path + '.access_points')
                check(type(point['col']) is int and type(point['row']) is int and
                      0 <= point['col'] < grid['columns'] and 0 <= point['row'] < grid['rows'],
                      '接入格越界或非整数', path + '.access_points', 'OUT_OF_BOUNDS')
                if value(cells, (point['col'], point['row']))[0] not in ('T_GROUND', 'T_AISLE'):
                    warnings.append(dict(code='BLOCKED_ACCESS_POINT', severity='warning', path=path+'.access_points',
                                         message='已有接入格位于场外或障碍，请移到地面或通道', object_ids=[object_id]))
        else:
            check('access_points' not in item and 'workstation_id' not in item, '仅业务位置使用接入格和工位关联', path)
        check(isinstance(item['attributes'], dict), '实例属性须为对象', path + '.attributes')
        declared = definitions[item['type_id']]
        for key, actual in item['attributes'].items():
            check(key in declared, '实例包含未定义属性', path + '.attributes.' + key, 'UNKNOWN_ATTRIBUTE')
            attribute_value(actual, declared[key], path + '.attributes.' + key)
            if actual['value'] is None:
                warnings.append(dict(code='UNKNOWN_VALUE', severity='warning', message='属性待补录，未按0处理', path=path + '.attributes.' + key, object_ids=[object_id]))
        for key, definition in declared.items():
            if definition['required'] and key not in item['attributes'] and 'default' not in definition:
                warnings.append(dict(code='MISSING_REQUIRED_VALUE', severity='warning', message='必需属性待补录；禁止据此宣称计算可行', path=path + '.attributes.' + key, object_ids=[object_id]))
    day = scenario['day']
    shape(day, ('id', 'date', 'time_zone', 'resource_states', 'inventory'), path='day')
    text(day['id'], 'day.id')
    check(day['date'] is None or isinstance(day['date'], str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', day['date']), '日期须为YYYY-MM-DD或null', 'day.date')
    if day['date'] is not None:
        try:
            datetime.date.fromisoformat(day['date'])
        except ValueError as error:
            raise ScenarioError('INVALID_SCHEMA', '日期不存在', 'day.date') from error
    text(day['time_zone'], 'day.time_zone')
    check(isinstance(day['resource_states'], list), '资源状态须为列表', 'day.resource_states')
    resource_ids = set()
    for state in day['resource_states']:
        path = 'day.resource_states'
        shape(state, ('object_id', 'count', 'location_id', 'available'), path=path)
        reference = state['object_id']
        check(isinstance(reference, str) and reference in objects and types[objects[reference]['type_id']]['kind'] in RESOURCE_KINDS, '资源实例引用不存在或角色不符', path + '.object_id', 'UNKNOWN_REFERENCE')
        check(reference not in resource_ids, '资源状态重复', path, 'DUPLICATE_ID')
        resource_ids.add(reference)
        check(state['location_id'] is None or isinstance(state['location_id'], str) and state['location_id'] in locations, '资源位置引用不存在', path + '.location_id', 'UNKNOWN_REFERENCE')
        check(state['available'] is None or type(state['available']) is bool, '可用性须为布尔或null', path + '.available')
        quantity(state['count'], 'unit', path + '.count', warnings, integer=True)
    inventory = index_items(day['inventory'], 'day.inventory')
    for inventory_id, item in inventory.items():
        path = 'day.inventory.' + inventory_id
        shape(item, ('id', 'cargo_id', 'location_id', 'quantity'), path=path)
        cargo = item['cargo_id']
        check(isinstance(cargo, str) and cargo in objects and types[objects[cargo]['type_id']]['kind'] == 'cargo', '货物引用不存在', path + '.cargo_id', 'UNKNOWN_REFERENCE')
        check(isinstance(item['location_id'], str) and item['location_id'] in locations, '库存位置不存在', path + '.location_id', 'UNKNOWN_REFERENCE')
        quantity(item['quantity'], types[objects[cargo]['type_id']]['quantity_unit'], path + '.quantity', warnings)
    tasks = index_items(scenario['tasks'], 'tasks')
    for task_id, item in tasks.items():
        path = 'tasks.' + task_id
        shape(item, ('id', 'name', 'from_location_id', 'to_location_id', 'cargo_id', 'quantity', 'resource_requirements'), path=path)
        text(item['name'], path + '.name')
        for field in ('from_location_id', 'to_location_id'):
            check(isinstance(item[field], str) and item[field] in locations, '任务起终点引用不存在', path + '.' + field, 'UNKNOWN_REFERENCE')
        cargo = item['cargo_id']
        check(isinstance(cargo, str) and cargo in objects and types[objects[cargo]['type_id']]['kind'] == 'cargo', '任务货物引用不存在', path + '.cargo_id', 'UNKNOWN_REFERENCE')
        quantity(item['quantity'], types[objects[cargo]['type_id']]['quantity_unit'], path + '.quantity', warnings, positive=True)
        check(isinstance(item['resource_requirements'], list), '资源需求须为列表', path + '.resource_requirements')
        for requirement in item['resource_requirements']:
            shape(requirement, ('type_id', 'count'), path=path + '.resource_requirements')
            type_id = requirement['type_id']
            check(isinstance(type_id, str) and type_id in types and types[type_id]['kind'] in RESOURCE_KINDS, '资源需求类型不存在或角色不符', path + '.resource_requirements', 'UNKNOWN_REFERENCE')
            quantity(requirement['count'], 'unit', path + '.resource_requirements.count', warnings, positive=True, integer=True)
    for rule_id, rule in index_items(scenario['constraints'], 'constraints').items():
        shape(rule, ('id', 'type', 'enabled', 'parameters'), path='constraints.' + rule_id)
        text(rule['type'], 'constraints.' + rule_id + '.type')
        check(type(rule['enabled']) is bool and isinstance(rule['parameters'], dict), '规则开关/参数格式错误', 'constraints.' + rule_id)
        if rule['enabled']:
            warnings.append(dict(code='UNSUPPORTED_FEATURE', severity='warning', path='constraints.' + rule_id,
                                 message='规则仅保留输入，尚未执行或求解', object_ids=[rule_id]))


def require_valid(scenario, project):
    issues = validate_scenario(scenario, project)
    for issue in issues:
        if issue['severity'] == 'error':
            raise ScenarioError(issue['code'], issue['message'], issue['path'])
    return issues


def passable_component(project):
    """从面积最大的连通块出发，返回真正可到达的通行格集合。

    仅看单格地形是不够的：地面格被障碍围成孤岛时，单格判定「是地面」会漏报，
    业务侧却已经无法到达。这里用四邻接 BFS 取最大连通块作为可达判据。
    """
    cells = cell_map(project['layout'])
    passable = {(c, r) for (c, r), (terrain, _) in cells.items()
                if terrain in ('T_GROUND', 'T_AISLE')}
    best = set()
    while passable:
        seed = passable.pop()
        component, stack = {seed}, [seed]
        while stack:
            c, r = stack.pop()
            for neighbour in ((c + 1, r), (c - 1, r), (c, r + 1), (c, r - 1)):
                if neighbour in passable:
                    passable.discard(neighbour)
                    component.add(neighbour)
                    stack.append(neighbour)
        if len(component) > len(best):
            best = component
    return best


def nearest_passable(project, point, limits=8):
    """在给定格附近找最近的通行格（地面/通道），限定搜索半径内的矩形环。

    返回 None 表示范围内没有通行格——调用方必须按「无法自动修复」上报，
    不允许用越界格或障碍格顶替。
    """
    cells = cell_map(project['layout'])
    grid = project['layout']['grid']
    col, row = point['col'], point['row']
    for radius in range(limits + 1):
        candidates = []
        for dc in range(-radius, radius + 1):
            for dr in range(-radius, radius + 1):
                if max(abs(dc), abs(dr)) != radius:
                    continue
                c, r = col + dc, row + dr
                if not (0 <= c < grid['columns'] and 0 <= r < grid['rows']):
                    continue
                if cells.get((c, r), (OUTSIDE, None))[0] in ('T_GROUND', 'T_AISLE'):
                    candidates.append((dc * dc + dr * dr, c, r))
        if candidates:
            _, c, r = min(candidates)
            return dict(col=c, row=r)
    return None


def layout_impact(scenario, project):
    """解释业务对象相对当前布局受哪些影响，而不是只给一句绑定冲突。

    纯只读派生：不写场景、不改布局、不进哈希。每条都带受影响对象与可修复性。
    """
    layout = project['layout']
    grid, zones = layout['grid'], layout['zones']
    zone_ids = {zone['id'] for zone in zones}
    zone_cells = {}
    for cell in layout['cells']:
        if cell.get('zone_id'):
            zone_cells[cell['zone_id']] = zone_cells.get(cell['zone_id'], 0) + 1
    workstations = {note['id'] for note in layout['annotations'] if note.get('kind') == 'workstation'}
    current = layout_reference(project, legacy=False)
    reachable = passable_component(project)
    issues = []
    for item in scenario['objects']:
        object_id, path = item['id'], 'objects.' + item['id']
        zone_id = item.get('zone_id')
        if zone_id and zone_id not in zone_ids:
            issues.append(dict(code='ZONE_MISSING', severity='needs_choice', path=path + '.zone_id',
                               message='引用的分区在当前布局中已不存在，需要重新指定分区或删除该对象',
                               object_ids=[object_id], repairable=False, fix=None,
                               details=dict(zone_id=zone_id)))
        elif zone_id and not zone_cells.get(zone_id):
            issues.append(dict(code='ZONE_EMPTY', severity='warning', path=path + '.zone_id',
                               message='分区仍存在但已没有归属格，接入格无法据此校验',
                               object_ids=[object_id], repairable=False, fix=None,
                               details=dict(zone_id=zone_id)))
        workstation_id = item.get('workstation_id')
        if workstation_id and workstation_id not in workstations:
            issues.append(dict(code='WORKSTATION_MISSING', severity='warning', path=path + '.workstation_id',
                               message='关联工位在当前布局中已不存在，可解除关联后重新指定',
                               object_ids=[object_id], repairable=True,
                               fix=dict(action='disconnect_workstation', object_id=object_id, workstation_id=workstation_id),
                               details=dict(workstation_id=workstation_id)))
        points = item.get('access_points') or []
        for index, point in enumerate(points):
            inside = (type(point.get('col')) is int and type(point.get('row')) is int
                      and 0 <= point['col'] < grid['columns'] and 0 <= point['row'] < grid['rows'])
            if not inside:
                issues.append(dict(code='ACCESS_OUT_OF_BOUNDS', severity='needs_choice',
                                   path='%s.access_points[%d]' % (path, index),
                                   message='接入格已越界（布局被缩小），需要重新指定或删除该接入格',
                                   object_ids=[object_id], repairable=False, fix=None,
                                   details=dict(index=index, point=dict(point))))
                continue
            blocked = cell_map(layout).get((point['col'], point['row']), (OUTSIDE, None))[0] not in ('T_GROUND', 'T_AISLE')
            isolated = not blocked and (point['col'], point['row']) not in reachable
            if not blocked and not isolated:
                continue
            target = nearest_passable(project, point)
            if target is not None and (target['col'], target['row']) not in reachable:
                target = None      # 只接受真正可到达的通行格，不把孤岛当修复目标
            reason = '接入格已落在障碍或场外' if blocked else '接入格被障碍围成孤岛，已无法到达'
            if target is None:
                issues.append(dict(code='ACCESS_BLOCKED', severity='needs_choice',
                                   path='%s.access_points[%d]' % (path, index),
                                   message=reason + '，且附近没有可到达的通行格，需要人工指定',
                                   object_ids=[object_id], repairable=False, fix=None,
                                   details=dict(index=index, point=dict(point), isolated=isolated)))
                continue
            usage = sum(1 for other in scenario['objects']
                        for value_point in (other.get('access_points') or [])
                        if value_point == target and other['id'] != object_id)
            issues.append(dict(code='ACCESS_BLOCKED', severity='warning',
                               path='%s.access_points[%d]' % (path, index),
                               message=reason + '；可移到最近通行格 %d,%d' % (target['col'], target['row'])
                                       + ('（该格已被其他业务对象使用）' if usage else ''),
                               object_ids=[object_id], repairable=True,
                               fix=dict(action='move_access_point', object_id=object_id, index=index,
                                        **target, from_point=dict(point)),
                               details=dict(index=index, point=dict(point), target=target,
                                            isolated=isolated, shared=bool(usage))))
    signals = [dict(code=code, label=label, count=sum(1 for issue in issues if issue['code'] == code))
               for code, label in (('ACCESS_BLOCKED', '接入格被挡或需移动'),
                                   ('ACCESS_OUT_OF_BOUNDS', '接入格越界'),
                                   ('ZONE_MISSING', '分区已不存在'),
                                   ('ZONE_EMPTY', '分区已空'),
                                   ('WORKSTATION_MISSING', '关联工位已不存在'))]
    signals = [signal for signal in signals if signal['count']]
    repairable = [issue for issue in issues if issue['repairable']]
    return dict(layout_matches=matches_layout(scenario['layout_ref'], project, current),
                current_layout_ref=current, bound_layout_ref=deepcopy(scenario['layout_ref']),
                issues=issues, signals=signals,
                counts=dict(total=len(issues), repairable=len(repairable),
                            needs_choice=len(issues) - len(repairable)),
                scope='业务引用与接入格跟随；不改变业务语义，不推断布局意图')


def repair_scenario(scenario, project, fixes):
    """按影响清单执行最小修复：只移动接入格、只解除失效关联。

    不新增对象、不改类型属性、不改数量单位，绝不把未知值填成 0。
    修复结果必须重新通过业务校验，否则整体拒绝。
    """
    known = {issue['fix']['object_id'] + '|' + issue['fix']['action']: issue
             for issue in layout_impact(scenario, project)['issues'] if issue['repairable']}
    candidate = deepcopy(scenario)
    applied, refused = [], []
    by_id = {item['id']: item for item in candidate['objects']}
    for request in fixes:
        # 影响清单里的 fix 会带 col/row/from_point 等诊断字段：这里接受整张修复单，
        # 只按 object_id + action 定位，其余字段仅作复核，不参与写入。
        shape(request, ('object_id', 'action'), ('index', 'col', 'row', 'from_point'))
        key = request['object_id'] + '|' + request['action']
        issue = known.get(key)
        if issue is None:
            refused.append(dict(**request, reason='该修复在当前影响清单中不存在，可能布局已再次变化'))
            continue
        item = by_id.get(request['object_id'])
        if item is None:
            refused.append(dict(**request, reason='对象已不存在'))
            continue
        if request['action'] == 'move_access_point':
            index = issue['details']['index']
            target = issue['details']['target']
            points = list(item.get('access_points') or [])
            if not (0 <= index < len(points)) or points[index] != issue['details']['point']:
                refused.append(dict(**request, reason='接入格已变化，请刷新影响清单'))
                continue
            points[index] = dict(target)
            item['access_points'] = points
            applied.append(dict(object_id=request['object_id'], action=request['action'],
                                **target, from_point=issue['details']['point']))
        elif request['action'] == 'disconnect_workstation':
            item.pop('workstation_id', None)
            applied.append(dict(**request))
        else:
            refused.append(dict(**request, reason='未支持的修复动作'))
    candidate['revision'] += 1
    # 修复的语义就是「接受当前布局」：布局一变，原 layout_ref 必然不再匹配，
    # 因此这里连同 layout_ref 一起更新，否则修复后的场景仍然过不了校验。
    candidate['layout_ref'] = layout_reference(project, legacy=False)
    issues = validate_scenario(candidate, project)
    errors = [issue for issue in issues if issue['severity'] == 'error']
    if errors:
        raise ScenarioError(errors[0]['code'], '修复后业务校验未通过：' + errors[0]['message'], errors[0]['path'])
    check(applied, '没有可执行的修复；请先在影响清单里选择要修复的项', code='NOTHING_TO_REPAIR')
    return candidate, applied, refused


def parse_scenario(content, project, target=None):
    check(isinstance(content, (str, bytes)), 'content须为UTF-8 JSON文本', 'content')
    try:
        if isinstance(content, bytes):
            content = content.decode('utf-8-sig')
        scenario = json.loads(content.lstrip('\ufeff'), parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
    except (ValueError, UnicodeError) as error:
        raise ScenarioError('INVALID_SCHEMA', '不是有效的UTF-8 JSON业务文件', 'content') from error
    if target is not None:
        check(isinstance(scenario, dict) and isinstance(scenario.get('layout_ref'), dict),
              '业务文件缺少有效布局引用', 'layout_ref')
        check(type(scenario.get('revision')) is int and scenario['revision'] >= 0, '业务文件版本无效', 'revision')
        scenario = {**scenario, 'layout_ref': target, 'revision': scenario['revision'] + 1}
    require_valid(scenario, project)
    return scenario


def save_scenario(scenario, path, project):
    require_valid(scenario, project)
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False, suffix='.tmp') as stream:
            temporary = Path(stream.name)
            json.dump(scenario, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        return dict(path=str(path), bytes=path.stat().st_size)
    except OSError as error:
        raise ScenarioError('SAVE_FAILED', '保存失败，旧文件保留：' + str(error), 'path') from error
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def capabilities():
    return dict(schema_version=VERSION, implemented=False, supported_modes=[], supported_constraints=[],
                problem_snapshot_implemented=False, message='仅业务录入/结构引用单位检查；未实现编译、约束求值或求解',
                limitations=[dict(id='business.solver', item='业务求解/编译/约束求值',
                                  reason='只有结构/引用/单位校验，没有编译、约束求值或求解',
                                  evidence='business.capabilities.implemented')])


class BusinessWorkspace:
    def __init__(self, project, root):
        self.root = Path(root)
        self.scenario = empty_scenario(project)
        self.document_id = uuid4().hex
        self.saved = None
        self.path = ''

    def state(self, project, layout_document_id):
        issues = validate_scenario(self.scenario, project)
        current = layout_reference(project, legacy=False)
        return dict(scenario=deepcopy(self.scenario), document_id=self.document_id,
                    layout_document_id=layout_document_id, current_layout_ref=current,
                    layout_matches=matches_layout(self.scenario['layout_ref'], project, current), path=self.path,
                    dirty=self.saved != content_hash(self.scenario),
                    validation=dict(valid=not any(issue['severity'] == 'error' for issue in issues),
                                    ready_for_solver=False, level='structure_references_units_only', issues=issues))

    def dispatch(self, route, data, project, layout_document_id):
        check(isinstance(data, dict), '请求须为JSON对象')
        if route == 'state':
            shape(data, (), ('document_id',))
            return self.state(project, layout_document_id)
        if route == 'solver/capabilities':
            shape(data, ())
            return capabilities()
        writes = {'new', 'upsert', 'delete', 'save', 'open', 'rebind', 'repair'}
        check(route in writes | {'validate', 'problem_snapshot', 'impact', 'reachability'}, '未知业务接口', code='INVALID_COMMAND')
        common = ('document_id', 'layout_document_id')
        fields = {'new': ('name',), 'upsert': ('collection', 'object'), 'delete': ('collection', 'id'),
                  'save': ('path',), 'open': ('content',), 'rebind': ('target_layout_ref',),
                  'validate': (), 'problem_snapshot': (), 'impact': (), 'repair': ('fixes',),
                  'reachability': ()}
        required = (*common, *fields[route], *(('base_revision',) if route in writes else ()))
        optional = {'save': ('overwrite',), 'open': ('target_layout_ref',)}
        shape(data, required, optional.get(route, ()))
        check(data['document_id'] == self.document_id, '业务文档已切换，请刷新', 'document_id', 'REVISION_CONFLICT')
        check(data['layout_document_id'] == layout_document_id, '绘图文档已切换，请刷新', 'layout_document_id', 'REVISION_CONFLICT')
        if route in writes:
            check(type(data['base_revision']) is int and data['base_revision'] == self.scenario['revision'], '业务版本已改变，请刷新', 'base_revision', 'REVISION_CONFLICT')
        if route == 'validate':
            return self.state(project, layout_document_id)['validation']
        if route == 'impact':
            return layout_impact(self.scenario, project)
        if route == 'reachability':
            return task_reachability(self.scenario, project)
        if route == 'repair':
            check(isinstance(data['fixes'], list) and data['fixes'], 'fixes 必须是非空列表', 'fixes')
            candidate, applied, refused = repair_scenario(self.scenario, project, data['fixes'])
            self.scenario = candidate
            return dict(**self.state(project, layout_document_id),
                        receipt=dict(applied=applied, refused=refused,
                                     scope='仅移动接入格与解除失效关联；未改动业务语义与数量单位'))
        if route == 'problem_snapshot':
            raise ScenarioError('NOT_IMPLEMENTED', 'ProblemSnapshot编译与求解未实现', status=501)
        if route == 'new':
            text(data['name'], 'name')
            self.scenario = empty_scenario(project, data['name'])
            self.document_id = uuid4().hex
            self.saved, self.path = None, ''
        elif route == 'open':
            target = data.get('target_layout_ref')
            if 'target_layout_ref' in data:
                check(target == layout_reference(project, legacy=False), '当前布局已变化，请刷新后再绑定',
                      'target_layout_ref', 'REVISION_CONFLICT')
            candidate = parse_scenario(data['content'], project, target)
            self.scenario = candidate
            self.document_id = uuid4().hex
            self.saved, self.path = (None if target is not None else content_hash(candidate)), ''
        elif route == 'rebind':
            target = layout_reference(project, legacy=False)
            check(data['target_layout_ref'] == target, '当前布局已变化，请刷新后再绑定',
                  'target_layout_ref', 'REVISION_CONFLICT')
            candidate = {**self.scenario, 'layout_ref': target}
            require_valid(candidate, project)
            if target != self.scenario['layout_ref']:
                if target['layout_id'] != self.scenario['layout_ref']['layout_id']:
                    self.path = ''
                self.scenario = {**candidate, 'revision': candidate['revision'] + 1}
        else:
            require_valid(self.scenario, project)
            if route == 'save':
                text(data['path'], 'path')
                if 'overwrite' in data:
                    check(type(data['overwrite']) is bool, 'overwrite须为布尔', 'overwrite')
                base = (self.root / 'projects' / 'business').resolve()
                path = Path(data['path'])
                path = (path if path.is_absolute() else base / path).resolve()
                check(path.is_relative_to(base) and path.suffix.lower() == '.json', '请保存到projects/business内的.json文件', 'path', 'SAVE_FAILED')
                check(not path.exists() or str(path) == self.path or data.get('overwrite') is True, '同名文件已存在，需要明确覆盖', 'path', 'FILE_EXISTS')
                receipt = save_scenario(self.scenario, path, project)
                self.saved, self.path = content_hash(self.scenario), str(path)
                return dict(**self.state(project, layout_document_id), receipt=receipt)
            collection = data['collection']
            check(isinstance(collection, str) and collection in COLLECTIONS | {'day'}, '未知业务集合', 'collection')
            candidate = deepcopy(self.scenario)
            if route == 'upsert' and collection == 'day':
                candidate['day'] = deepcopy(data['object'])
            else:
                check(collection in COLLECTIONS, 'day不能删除', 'collection')
                item = data['object'] if route == 'upsert' else dict(id=data['id'])
                check(isinstance(item, dict), 'object须为对象', 'object')
                text(item.get('id'), 'object.id')
                existing = next((entry for entry in candidate[collection] if entry['id'] == item['id']), None)
                if route == 'delete':
                    check(existing is not None, '待删除对象不存在', 'id', 'UNKNOWN_REFERENCE')
                if route == 'upsert' and collection == 'types' and existing:
                    check(item.get('kind') == existing['kind'], '类型kind不能原地改变，请新建类型', 'object.kind', 'IMMUTABLE_FIELD')
                if route == 'delete':
                    candidate[collection] = [entry for entry in candidate[collection] if entry['id'] != item['id']]
                elif existing is not None:
                    candidate[collection] = [deepcopy(item) if entry['id'] == item['id'] else entry for entry in candidate[collection]]
                else:
                    candidate[collection].append(deepcopy(item))
            require_valid(candidate, project)
            if route == 'upsert' and collection == 'objects' and 'access_points' in item:
                previous = existing or {}
                cells = cell_map(project['layout'])
                points = item['access_points']
                check(len({(p['col'], p['row']) for p in points}) == len(points),
                      '接入格不能重复', 'object.access_points')
                check(all(p in previous.get('access_points', []) or
                          value(cells, (p['col'], p['row']))[0] in ('T_GROUND', 'T_AISLE') for p in points),
                      '新接入格须落在地面或通道', 'object.access_points', 'BLOCKED_ACCESS_POINT')
                if item.get('workstation_id') != previous.get('workstation_id') and 'workstation_id' in item:
                    check(any(note.get('kind') == 'workstation' and note['id'] == item['workstation_id']
                              for note in project['layout']['annotations']),
                          '关联工位不存在', 'object.workstation_id', 'UNKNOWN_REFERENCE')
            if content_hash(candidate) != content_hash(self.scenario):
                candidate['revision'] += 1
                self.scenario = candidate
        return self.state(project, layout_document_id)


TASK_REACHABILITY_CODES = ('REACHABLE', 'UNREACHABLE', 'MISSING_REFERENCE', 'UNKNOWN', 'UNSUPPORTED')


def task_reachability(scenario, project):
    """只读的任务可达性检查：按任务真实起终点与接入格，在同一张保存画板上做两点可达。

    与 layout_impact 的区别：impact 判断「业务引用是否仍被布局支持」；这里回答
    「这条任务的两个业务位置，在当前通行图上是否真的连得通」，因此必须按
    from/to 两组接入格做真实 BFS，**不能用最大连通块代替两点可达性**。

    不修改任务与资源，不进入求解，不推断路径长度或时间。
    """
    layout = project['layout']
    cells = cell_map(layout)
    passable = {(c, r) for (c, r), (terrain, _) in cells.items()
                if terrain in ('T_GROUND', 'T_AISLE')}
    grid = layout['grid']
    objects = {item['id']: item for item in scenario['objects']}
    type_kinds = {item['id']: item.get('kind') for item in scenario['types']}

    def location_points(location_id):
        if not isinstance(location_id, str) or location_id not in objects:
            return None, 'missing'
        kind = type_kinds.get(objects[location_id].get('type_id'))
        if kind != 'location':
            return None, 'unsupported'
        points = objects[location_id].get('access_points') or []
        usable = []
        for point in points:
            col, row = point.get('col'), point.get('row')
            if type(col) is not int or type(row) is not int:
                continue
            if not (0 <= col < grid['columns'] and 0 <= row < grid['rows']):
                continue
            if (col, row) not in passable:
                continue
            usable.append((col, row))
        if not usable:
            return None, 'unknown'
        return usable, None

    def two_point_reachable(starts, goals):
        if set(starts) & set(goals):
            return True
        seen = set(starts)
        stack = list(starts)
        while stack:
            col, row = stack.pop()
            for neighbour in ((col + 1, row), (col - 1, row), (col, row + 1), (col, row - 1)):
                if neighbour in goals:
                    return True
                if neighbour in passable and neighbour not in seen:
                    seen.add(neighbour)
                    stack.append(neighbour)
        return False

    results = []
    for task in scenario['tasks']:
        from_points, from_reason = location_points(task.get('from_location_id'))
        to_points, to_reason = location_points(task.get('to_location_id'))
        if from_reason == 'missing' or to_reason == 'missing':
            code, reason = 'MISSING_REFERENCE', '任务起终点引用的业务位置不存在'
        elif from_reason == 'unsupported' or to_reason == 'unsupported':
            code, reason = 'UNSUPPORTED', '起点或终点不是业务位置角色，本检查不覆盖'
        elif from_reason == 'unknown' or to_reason == 'unknown':
            code, reason = 'UNKNOWN', '起点或终点没有落在可通行格上的接入格，无法判断'
        elif two_point_reachable(from_points, to_points):
            code, reason = 'REACHABLE', '两组接入格在同一通行图上连得通'
        else:
            code, reason = 'UNREACHABLE', '两组接入格在同一通行图上不连通'
        results.append(dict(task_id=task.get('id'), name=task.get('name'), code=code, reason=reason,
                            from_location_id=task.get('from_location_id'),
                            to_location_id=task.get('to_location_id'),
                            from_points_count=len(from_points or []),
                            to_points_count=len(to_points or [])))
    counts = {code: 0 for code in TASK_REACHABILITY_CODES}
    for item in results:
        counts[item['code']] = counts.get(item['code'], 0) + 1
    return dict(checked_tasks=len(results), counts=counts, tasks=results,
                scope='只读两点可达性；不推断路径长度/时间，不修改任务或资源，不进入求解')
