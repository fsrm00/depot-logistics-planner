"""Saved-board four-neighbour routing. No original benchmark files or Euclidean fallback."""
from collections import deque
from copy import deepcopy

from core.benchmark_scene import canonical, digest, scene_reference, validate_scene_layout
from core.business_model import layout_reference
from core.domain_model import LayoutError
from core.routing_profile import GridError, fields, profile_checked, require  # noqa: F401
from core.storage_codec import load_project

VERSION = '0.1.0'
PASSABLE = ('ground', 'aisle')
NEIGHBOURS = ((1, 0), (0, 1), (-1, 0), (0, -1))
MAX_TOTAL_PATH_CELLS = 1000000
MAX_PATH_JSON_BYTES = 32 * 1024 * 1024


def path_limit(value, maximum, dimension):
    require(value <= maximum, '完整路径超过首版体积边界；请使用默认path_refs', 'PATH_LIMIT_EXCEEDED', 413,
            details=dict(dimension=dimension, actual=value, maximum=maximum))


def check_full_paths(paths, node_count):
    require(isinstance(paths, list) and len(paths) == node_count, 'paths须为node_count×node_count二维路径数组')
    total, encoded_bytes = 0, 2
    for row_index, row in enumerate(paths):
        require(isinstance(row, list) and len(row) == node_count, 'paths矩阵尺寸不匹配')
        for path in row:
            require(isinstance(path, list) and bool(path), 'paths中的路径须为非空cell数组')
            total += len(path)
            path_limit(total, MAX_TOTAL_PATH_CELLS, 'total_path_cells')
            for cell in path:
                require(isinstance(cell, dict) and set(cell) == {'col','row'} and
                        all(type(cell[axis]) is int and 0 <= cell[axis] < 500 for axis in ('col','row')), 'paths包含非法格坐标')
        encoded_bytes += len(canonical(row).encode('utf-8')) + (1 if row_index else 0)
        path_limit(encoded_bytes, MAX_PATH_JSON_BYTES, 'paths_json_bytes')
    return dict(total_path_cells=total, paths_json_bytes=encoded_bytes)


PATH_MODEL_VERSION = 'grid-bfs-v1'


def _kinds_and_walkable(project):
    layout = project['layout']
    kinds = {terrain['id']: terrain['kind'] for terrain in layout['terrain_types']}
    walkable = {(cell['col'], cell['row']) for cell in layout['cells'] if kinds[cell['terrain_id']] in PASSABLE}
    return kinds, walkable


def grid_data(project):
    load_project(canonical(project))
    layout = project['layout']
    profile = profile_checked(layout.get('extensions', {}).get('routing_profile'))
    kinds, walkable = _kinds_and_walkable(project)
    require(bool(walkable), '没有铺设可通行地面/通道', 'MISSING_GROUND', 422)
    identity = dict(grid=deepcopy(layout['grid']), terrain_kinds=kinds, passable_cells=[list(cell) for cell in sorted(walkable)],
                    profile=profile, adjacency=4)
    return profile, walkable, digest(identity)


def topology_identity(project):
    """只描述「拓扑身份」，**不含 travel_time_per_step**。

    `grid_hash` 的身份包含 profile，因此只改时间系数也会得到新 hash；但距离矩阵与
    父指针只依赖拓扑，与时间系数无关。路径数据集按本函数算出的 hash 缓存，可避免
    仅时间系数变化时白算一遍（时间在读取时由 distance × per_step 派生）。
    """
    layout = project['layout']
    kinds, walkable = _kinds_and_walkable(project)
    require(bool(walkable), '没有铺设可通行地面/通道', 'MISSING_GROUND', 422)
    return dict(grid=deepcopy(layout['grid']), terrain_kinds=kinds,
                passable_cells=[list(cell) for cell in sorted(walkable)],
                adjacency=4, path_model=PATH_MODEL_VERSION), walkable


def topology_hash(project):
    identity, _ = topology_identity(project)
    return digest(identity)


def bfs(walkable, start, allowed_edge=None):
    parents = {start: None}
    distances = {start: 0}
    pending = deque([start])
    while pending:
        col, row = pending.popleft()
        for dc, dr in NEIGHBOURS:
            target = col + dc, row + dr
            if (target in walkable and target not in parents
                    and (allowed_edge is None or allowed_edge((col, row), target))):
                parents[target] = (col, row)
                distances[target] = distances[(col, row)] + 1
                pending.append(target)
    return distances, parents


def reconstruct(parents, target):
    path = []
    while target is not None:
        path.append(dict(col=target[0], row=target[1]))
        target = parents[target]
    return path[::-1]


def cached_matrices(project, dataset_dir=None):
    """读取并校验可复用的距离矩阵；不可用时返回 (None, 原因)。永不抛异常。

    数据集只提供 `distance`（拓扑决定）；`travel_time` 仍由 profile 派生，
    因此只改时间系数不会让缓存失效（见 topology_hash）。校验 identity_hash、
    node_ids 与矩阵形状，任何不符都退回现算而不是冒险使用。
    """
    import json
    from pathlib import Path as _Path
    try:
        identity, _ = topology_identity(project)
        expected = digest(identity)
        directory = _Path(dataset_dir) if dataset_dir else _Path(__file__).resolve().parents[1] / 'runtime' / 'path_datasets'
        target = directory / (expected + '.json')
        if not target.is_file():
            return None, 'no_dataset'
        dataset = json.loads(target.read_text(encoding='utf-8'))
        if dataset.get('topology_hash') != expected:
            return None, 'topology_hash_mismatch'
        scene = validate_scene_layout(project['layout'], complete=True)
        ids = [node['id'] for node in sorted(scene['nodes'], key=lambda node: node['source_node_id'])]
        if dataset.get('node_ids') != ids:
            return None, 'node_ids_mismatch'
        distance = dataset.get('distance')
        if not isinstance(distance, list) or len(distance) != len(ids) or any(len(row) != len(ids) for row in distance):
            return None, 'shape_mismatch'
        if dataset.get('unreachable_pairs'):
            return None, 'has_unreachable_pairs'
        return distance, 'path_dataset:' + expected[:16]
    except Exception as error:  # noqa: BLE001 - 缓存不可用不得影响正常编译
        return None, 'dataset_error:' + type(error).__name__


def compile_problem(project, include_paths=False, matrices=None):
    """编译问题；`matrices` 可传入已校验的距离矩阵以免重复 BFS。

    复用是**完全透明**的：problem 里不多任何字段，`input_hash` 与现算路径逐字节相同。
    """
    try:
        require(type(include_paths) is bool, 'include_paths须为boolean')
        require(not (include_paths and matrices is not None), 'include_paths 与矩阵复用不能同时使用（复用不含父指针）',
                'PATH_EXPANSION_UNAVAILABLE')
        profile, walkable, grid_hash = grid_data(project)
        layout = project['layout']
        scene = validate_scene_layout(layout, complete=True)
        require(scene['fleet']['capacity'] <= 1000000000 and all(node[key] <= 1000000000 for node in scene['nodes'] for key in ('ready_time','due_time','service_time')), '数值超出首版整数引擎安全范围')
        nodes = sorted(scene['nodes'], key=lambda node: node['source_node_id'])
        geometry = {node['id']: node for node in layout['annotations']}
        ids = [node['id'] for node in nodes]
        anchors = [deepcopy(geometry[node_id]['anchor']) for node_id in ids]
        for node_id, anchor in zip(ids, anchors):
            require((anchor['col'], anchor['row']) in walkable, '节点接入格不通行', 'NODE_ACCESS_BLOCKED', 422,
                    cells=[anchor], node_ids=[node_id])
        matrix, paths = [], []
        total_path_cells, path_bytes = 0, 2
        reuse = matrices if (matrices is not None and len(matrices) == len(ids)
                             and all(len(row) == len(ids) for row in matrices)) else None
        for index, anchor in enumerate(anchors):
            if reuse is not None:
                # 复用数据集：它已由 cached_matrices 校验过 identity/node_ids/形状，
                # 且保证无不达对；这里不再重跑 BFS。
                matrix.append(list(reuse[index]))
                continue
            distances, parents = bfs(walkable, (anchor['col'], anchor['row']))
            missing = [ids[target] for target, cell in enumerate(anchors) if (cell['col'], cell['row']) not in distances]
            require(not missing, '节点不在同一通行分量', 'UNREACHABLE_NODES', 422,
                    node_ids=missing, details=dict(from_node_id=ids[index]))
            matrix.append([distances[(cell['col'], cell['row'])] for cell in anchors])
            if include_paths:
                total_path_cells += sum(steps + 1 for steps in matrix[-1])
                path_limit(total_path_cells, MAX_TOTAL_PATH_CELLS, 'total_path_cells')
                row = [reconstruct(parents, (cell['col'], cell['row'])) for cell in anchors]
                path_bytes += len(canonical(row).encode('utf-8')) + (1 if index else 0)
                path_limit(path_bytes, MAX_PATH_JSON_BYTES, 'paths_json_bytes')
                paths.append(row)
        units = deepcopy(scene['units'])
        units.update(coordinates='grid_cell', distance='grid_step')
        ref = scene_reference(project)
        constraints = dict(single_depot=True, homogeneous_fleet=True, split_demands=False, customers_served_exactly_once=True,
                           waiting_allowed=True, time_window_event='service_start', service_time_included=True,
                           route_start_and_end=ids[0], depot_return_deadline=nodes[0]['due_time'],
                           objective_order=['min_used_vehicles', 'min_total_grid_steps'])
        problem = dict(version=VERSION, mode='grid_vrptw', instance_id=scene['instance_id'], scene_payload=deepcopy(project),
                       scene_ref=ref, scene_hash=ref['scene_hash'], layout_ref=layout_reference(project),
                       geometry_source='layout.annotations[].anchor (saved board access cell)',
                       attributes_source='layout.extensions.solomon_scene.nodes/fleet; routing_profile overrides travel model',
                       benchmark_variant='derived_grid_obstacle_test', source_sha256=scene['provenance']['source_sha256'],
                       node_ids=ids, coordinates=[dict(x=cell['col'], y=cell['row']) for cell in anchors],
                       demands=[node['demand'] for node in nodes], windows=[[node['ready_time'], node['due_time']] for node in nodes],
                       service=[node['service_time'] for node in nodes], units=units,
                       fleet=dict(vehicle_ids=[f'C101:V{index + 1:03d}' for index in range(scene['fleet']['vehicle_count'])],
                                  capacity=scene['fleet']['capacity'], homogeneous=True),
                       routing=dict(profile=profile, grid_hash=grid_hash, adjacency=4, algorithm='BFS',
                                    passable_kinds=list(PASSABLE), neighbour_order=['right', 'down', 'left', 'up'], anchors=anchors,
                                    path_model='grid-bfs-v1; path_ref=grid:<grid_hash>:<from_index>:<to_index>; reconstruct from saved board'),
                       matrices=dict(node_ids=ids, dtype='float64', metric='shortest_4_neighbour_grid_steps',
                                     distance_unit='grid_step', travel_time_unit=units['time'], rounding='none_per_arc',
                                     distance=matrix, travel_time=[[steps * profile['travel_time_per_step'] for steps in row] for row in matrix],
                                     path_refs=[[f'grid:{grid_hash}:{first}:{second}' for second in range(len(ids))] for first in range(len(ids))]),
                       hard_constraints=constraints, objectives=constraints['objective_order'])
        if include_paths:
            problem['paths'] = paths
        problem['input_hash'] = digest(problem)
        problem['problem_id'] = 'grid-' + problem['input_hash'][:24]
        return problem
    except GridError:
        raise
    except (LayoutError, KeyError, ValueError, TypeError, OverflowError, RecursionError) as error:
        raise GridError('INVALID_GRID_INPUT', '无效保存画板: ' + str(error)) from error


def validate_problem(problem):
    require(isinstance(problem, dict) and 'scene_payload' in problem, '缺少自包含保存场景')
    if 'paths' in problem:
        require(isinstance(problem.get('node_ids'), list) and 1 < len(problem['node_ids']) <= 101, '非法节点数')
        check_full_paths(problem['paths'], len(problem['node_ids']))
    expected = compile_problem(problem['scene_payload'], include_paths='paths' in problem)
    require(canonical(problem) == canonical(expected), 'Snapshot与保存场景/网格矩阵/hash不一致')
    return problem


def shortest_path(problem, from_id, to_id):
    require(from_id in problem['node_ids'] and to_id in problem['node_ids'], '未知路径节点')
    _, walkable, grid_hash = grid_data(problem['scene_payload'])
    first, second = problem['node_ids'].index(from_id), problem['node_ids'].index(to_id)
    start, target = problem['routing']['anchors'][first], problem['routing']['anchors'][second]
    distances, parents = bfs(walkable, (start['col'], start['row']))
    key = target['col'], target['row']
    require(key in distances, '保存画板中无通路', 'UNREACHABLE_NODES', 422, node_ids=[from_id, to_id])
    return dict(from_node_id=from_id, to_node_id=to_id, grid_hash=grid_hash, cells=reconstruct(parents, key),
                steps=distances[key], travel_time=distances[key] * problem['routing']['profile']['travel_time_per_step'])
