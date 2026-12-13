"""Read-only map pathfinding and replay overlay for plant_transport.

Reuses ``grid_routing.bfs`` and ``grid_routing.reconstruct`` to compute
4-neighbour obstacle-avoiding cell polylines over saved ``projects/`` layouts.
Never invents coordinates, never draws straight lines across walls, and never
modifies any saved layout file.
"""
from __future__ import annotations

import json
from collections import deque
import math
from pathlib import Path
import threading
from typing import Any

import core.grid_routing as grid_routing

ROUTING_MODES = ('planned_roads', 'avoid_walls_only', 'strict_ground_aisle')
MODE_LABELS = {
    'planned_roads': '按规划通道（仅通道行驶，地面仅作端点接驳）',
    'strict_ground_aisle': '地面与通道自由通行（含非通道地面）',
    'avoid_walls_only': '避墙估算（非已确认通道）',
}
TERRAIN_ZH = {
    'outside': '场外(outside)',
    'ground': '地面(ground)',
    'aisle': '通道(aisle)',
    'wall': '墙体(wall)',
    'obstacle': '障碍(obstacle)',
}
POINT_KINDS = {'workstation', 'access_point', 'door'}
MAX_LAYOUT_BYTES = 50_000_000


class MapOverlayError(ValueError):
    """Structured error for invalid map bindings or unreachable routes."""

    def __init__(self, code: str, message: str, status: int = 400, *, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details or {}


_FALLBACK_LOCK = threading.Lock()
_FALLBACK_STORES: dict[Path, Any] = {}


def _resolve_store(root_path: Path, store: Any = None) -> Any:
    if store is not None:
        return store
    from persistence.local_store import LocalStore, data_directory
    target_dir = data_directory(root_path)
    with _FALLBACK_LOCK:
        cached = _FALLBACK_STORES.get(target_dir)
        if cached is None or cached.restored:
            cached = LocalStore(root_path, target_dir)
            _FALLBACK_STORES[target_dir] = cached
        return cached


def resolve_map_path(map_path: str | Path, root: Path, *, store: Any = None) -> Path:
    """Resolve ``map_path`` strictly inside ``root/projects`` (skipping drafts) or SQLite map store."""
    if not isinstance(map_path, (str, Path)) or not str(map_path).strip():
        raise MapOverlayError('MAP_PATH_REQUIRED', '缺少地图文件路径')
    root_path = Path(root).resolve()
    if str(map_path).startswith('dbmap:'):
        from persistence.local_store import StoredFile
        target_store = _resolve_store(root_path, store)
        map_id = str(map_path)[6:].strip()
        try:
            return StoredFile(str(map_path), target_store.document_raw('native_maps', map_id))
        except KeyError:
            raise MapOverlayError('MAP_NOT_FOUND', '地图库中没有该版本') from None
    if str(map_path).startswith('archive-map:'):
        # Only content-addressed, registered source copies may bypass projects/.
        sha = str(map_path).removeprefix('archive-map:')
        if len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
            raise MapOverlayError('MAP_NOT_FOUND', '归档地图标识无效')
        candidate = _resolve_store(root_path, store).archived_path(sha)
        if len(candidate.raw) > MAX_LAYOUT_BYTES:
            raise MapOverlayError('MAP_NOT_FOUND', '归档文件不是有效地图')
        return candidate
    projects_root = (root_path / 'projects').resolve()
    drafts_root = (projects_root / 'delivery_drafts').resolve()
    raw = Path(str(map_path).strip())
    candidate = raw.resolve() if raw.is_absolute() else (root_path / raw).resolve()
    try:
        candidate.relative_to(projects_root)
    except ValueError as exc:
        raise MapOverlayError('MAP_PATH_OUTSIDE_PROJECTS', f'地图路径必须位于 projects/ 目录内：{map_path}') from exc
    try:
        candidate.relative_to(drafts_root)
        raise MapOverlayError('MAP_PATH_FORBIDDEN', '不能将草稿目录作为地图布局读取')
    except ValueError:
        pass
    if candidate.suffix.lower() != '.json' or not candidate.is_file():
        raise MapOverlayError('MAP_NOT_FOUND', f'地图文件不存在：{map_path}', status=404)
    if candidate.stat().st_size > MAX_LAYOUT_BYTES:
        raise MapOverlayError('MAP_TOO_LARGE', f'地图文件超过体积上限：{map_path}')
    return candidate


def _extract_grid(layout: dict[str, Any]) -> dict[str, Any]:
    grid = layout.get('grid')
    if not isinstance(grid, dict):
        raise MapOverlayError('MAP_GRID_MISSING', '地图缺少 grid 元数据')
    columns = grid.get('columns')
    rows = grid.get('rows')
    cell_size = grid.get('cell_size_m', 1.0)
    if (not isinstance(columns, int) or isinstance(columns, bool) or columns <= 0
            or not isinstance(rows, int) or isinstance(rows, bool) or rows <= 0):
        raise MapOverlayError('MAP_GRID_INVALID', '地图 grid.columns / rows 非法')
    if not isinstance(cell_size, (int, float)) or isinstance(cell_size, bool) or not math.isfinite(cell_size) or cell_size <= 0:
        raise MapOverlayError('MAP_CELL_SIZE_INVALID', '地图 grid.cell_size_m 必须是正数')
    return {
        'columns': columns,
        'rows': rows,
        'cell_size_m': float(cell_size),
        'default_terrain_id': str(grid.get('default_terrain_id') or 'T_OUTSIDE'),
        'origin': str(grid.get('origin') or 'top_left'),
        'axis': str(grid.get('axis') or 'x_right_y_down'),
    }


def load_map_layout(map_path: str | Path, root: Path, *, store: Any = None) -> dict[str, Any]:
    """Read a saved project layout and extract grid, terrains, and point anchors."""
    resolved = resolve_map_path(map_path, root, store=store)
    try:
        source_bytes = resolved.read_bytes()
        payload = json.loads(source_bytes.decode('utf-8-sig'))
    except (OSError, ValueError) as exc:
        raise MapOverlayError('MAP_NOT_JSON', f'地图文件无法解析：{exc}') from exc
    layout = payload.get('layout') if isinstance(payload, dict) else None
    if not isinstance(layout, dict):
        raise MapOverlayError('MAP_LAYOUT_MISSING', '地图 JSON 缺少 layout 对象')

    grid = _extract_grid(layout)
    cols, rows = grid['columns'], grid['rows']
    terrain_kind_by_id = {
        str(t.get('id')): str(t.get('kind') or '')
        for t in (layout.get('terrain_types') or [])
        if isinstance(t, dict) and t.get('id')
    }
    default_kind = terrain_kind_by_id.get(grid['default_terrain_id'], 'outside')

    cells_by_kind: dict[str, list[list[int]]] = {'wall': [], 'obstacle': [], 'ground': [], 'aisle': []}
    cell_kind: dict[tuple[int, int], str] = {}
    for cell in layout.get('cells') or []:
        if not isinstance(cell, dict):
            continue
        col, row = cell.get('col'), cell.get('row')
        if col is None and isinstance(cell.get('key'), str) and ',' in cell['key']:
            parts = cell['key'].split(',', 1)
            try:
                col, row = int(parts[0]), int(parts[1])
            except ValueError:
                continue
        if (not isinstance(col, int) or isinstance(col, bool)
                or not isinstance(row, int) or isinstance(row, bool)):
            continue
        if not (0 <= col < cols and 0 <= row < rows):
            continue
        tid = str(cell.get('terrain_id') or cell.get('terrain') or '')
        kind = terrain_kind_by_id.get(tid, '')
        if not kind:
            continue
        cell_kind[(col, row)] = kind
        if kind in cells_by_kind:
            cells_by_kind[kind].append([col, row])

    points: list[dict[str, Any]] = []
    for ann in layout.get('annotations') or []:
        if not isinstance(ann, dict):
            continue
        kind = str(ann.get('kind') or '')
        if kind not in POINT_KINDS:
            continue
        raw_name = ann.get('text') or ann.get('name')
        name = str(raw_name).strip() if raw_name else ''
        anchor = ann.get('anchor')
        if not name or not isinstance(anchor, dict):
            continue
        col, row = anchor.get('col'), anchor.get('row')
        if (not isinstance(col, int) or isinstance(col, bool)
                or not isinstance(row, int) or isinstance(row, bool)):
            continue
        if not (0 <= col < cols and 0 <= row < rows):
            continue
        points.append({
            'id': str(ann.get('id') or name),
            'kind': kind,
            'name': name,
            'col': col,
            'row': row,
        })

    rel_path = str(map_path) if str(map_path).startswith(('dbmap:', 'archive-map:')) else str(resolved.relative_to(Path(root).resolve())).replace('\\', '/')
    return {
        'layout_path': rel_path,
        'source_sha256': __import__('hashlib').sha256(source_bytes).hexdigest(),
        'layout_name': str(layout.get('name') or payload.get('name') or resolved.name),
        'grid': grid,
        'default_kind': default_kind,
        'cell_kind': cell_kind,
        'cells_by_kind': cells_by_kind,
        'points': points,
    }


def _walkable_set(layout_info: dict[str, Any], routing_mode: str) -> set[tuple[int, int]]:
    grid = layout_info['grid']
    cols, rows = grid['columns'], grid['rows']
    cell_kind = layout_info['cell_kind']
    default_kind = layout_info['default_kind']
    if routing_mode in ('strict_ground_aisle', 'planned_roads'):
        walkable = {xy for xy, kind in cell_kind.items() if kind in ('ground', 'aisle')}
        if default_kind in ('ground', 'aisle'):
            for col in range(cols):
                for row in range(rows):
                    if (col, row) not in cell_kind:
                        walkable.add((col, row))
        return walkable
    blocked = {xy for xy, kind in cell_kind.items() if kind in ('wall', 'obstacle')}
    return {
        (col, row)
        for col in range(cols)
        for row in range(rows)
        if (col, row) not in blocked
    }


def _planned_road_cells(layout_info, resolved, walkable):
    """Keep roads plus shortest ground access spurs for off-road endpoints.

    Each spur stops at its first road; ground cannot bridge disconnected roads.
    """
    kinds = layout_info['cell_kind']
    default = layout_info['default_kind']
    roads = {xy for xy in walkable if kinds.get(xy, default) == 'aisle'}
    access = {}
    for loc_id, point in resolved.items():
        start = (point['col'], point['row'])
        if start in roads:
            access[loc_id] = [list(start)]
            continue
        parents = {start: None}
        pending = deque([start])
        target = None
        while pending and target is None:
            current = pending.popleft()
            for dc, dr in grid_routing.NEIGHBOURS:
                nxt = (current[0] + dc, current[1] + dr)
                if nxt not in walkable or nxt in parents:
                    continue
                parents[nxt] = current
                if nxt in roads:
                    target = nxt
                    break
                pending.append(nxt)
        if target is None:
            raise MapOverlayError('MAP_ROAD_ACCESS_MISSING',
                                  f"点位「{point['name']}」无法接入已规划的通道，请补齐道路或接驳位置")
        access[loc_id] = [[cell['col'], cell['row']] for cell in grid_routing.reconstruct(parents, target)]
    return roads, access


def _validate_mode_and_speed(routing_mode: str, speed_mps: float) -> tuple[str, float]:
    mode = str(routing_mode or 'strict_ground_aisle').strip()
    if mode not in ROUTING_MODES:
        raise MapOverlayError('INVALID_ROUTING_MODE', f'不支持的地铁路由模式：{routing_mode!r}')
    if isinstance(speed_mps, bool) or not isinstance(speed_mps, (int, float)) or not math.isfinite(speed_mps) or speed_mps <= 0:
        raise MapOverlayError('INVALID_SPEED_MPS', f'行车速度 speed_mps 必须是正数，收到 {speed_mps!r}')
    return mode, float(speed_mps)


def _find_point(points: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    target = str(name or '').strip()
    for pt in points:
        if pt['name'] == target:
            return pt
    return None


def _diagnose_blocked_point(point: dict[str, Any], terrain_kind: str, routing_mode: str) -> dict[str, Any]:
    terrain_label = TERRAIN_ZH.get(terrain_kind, terrain_kind)
    if routing_mode in ('strict_ground_aisle', 'planned_roads'):
        hint = '当前模式仅允许已铺地面或通道点位，可回场地绘制(/)铺设道路或调整接驳点。'
    else:
        hint = '该点位落在墙体或障碍格上，请回场地绘制(/)将该点位挪到非墙体格。'
    return {
        'name': point['name'],
        'col': point['col'],
        'row': point['row'],
        'terrain_kind': terrain_kind,
        'message': f"点位「{point['name']}」({point['col']}, {point['row']}) 所在网格为{terrain_label}，不可通行；{hint}",
    }


def _resolve_location_specs(
    layout_info: dict[str, Any],
    location_specs: list[dict[str, str]],
    routing_mode: str,
) -> tuple[dict[str, dict[str, Any]], set[tuple[int, int]], list[dict[str, Any]]]:
    points = layout_info['points']
    cell_kind = layout_info['cell_kind']
    default_kind = layout_info['default_kind']
    walkable = _walkable_set(layout_info, routing_mode)

    resolved: dict[str, dict[str, Any]] = {}
    diagnostics: list[dict[str, Any]] = []
    for spec in location_specs:
        loc_id = str(spec['loc_id']).strip()
        name = str(spec['name']).strip()
        pt = _find_point(points, name)
        if pt is None:
            diagnostics.append({
                'loc_id': loc_id,
                'name': name,
                'message': f"在地图「{layout_info['layout_name']}」中找不到点位「{name}」（仅检索带坐标锚点的工位/接入点/门）",
            })
            continue
        xy = (pt['col'], pt['row'])
        terrain_kind = cell_kind.get(xy, default_kind)
        if xy not in walkable:
            diag = _diagnose_blocked_point(pt, terrain_kind, routing_mode)
            diag['loc_id'] = loc_id
            diagnostics.append(diag)
            continue
        resolved[loc_id] = {
            'loc_id': loc_id,
            'name': pt['name'],
            'kind': pt['kind'],
            'col': pt['col'],
            'row': pt['row'],
            'terrain_kind': terrain_kind,
        }
    return resolved, walkable, diagnostics


def compute_paths_for_specs(
    layout_info: dict[str, Any],
    location_specs: list[dict[str, str]],
    *,
    routing_mode: str = 'strict_ground_aisle',
    speed_mps: float = 1.5,
) -> dict[str, Any]:
    """Compute pairwise 4-neighbour obstacle-avoiding paths for named points."""
    mode, speed = _validate_mode_and_speed(routing_mode, speed_mps)
    resolved, walkable, diagnostics = _resolve_location_specs(layout_info, location_specs, mode)
    if diagnostics:
        return {
            'connected': False,
            'routing_mode': mode,
            'routing_mode_label': MODE_LABELS[mode],
            'reason': diagnostics[0]['message'],
            'diagnostics': diagnostics,
        }

    loc_ids = list(resolved.keys())
    access = None
    if mode == 'planned_roads':
        walkable, access = _planned_road_cells(layout_info, resolved, walkable)
    bfs_cache: dict[tuple[int, int], tuple[dict, dict]] = {}
    paths: dict[str, dict[str, Any]] = {}
    cell_size = layout_info['grid']['cell_size_m']

    for from_id in loc_ids:
        start_xy = (resolved[from_id]['col'], resolved[from_id]['row'])
        if access is not None:
            start_xy = tuple(access[from_id][-1])
        if start_xy not in bfs_cache:
            bfs_cache[start_xy] = grid_routing.bfs(walkable, start_xy)
        distances, parents = bfs_cache[start_xy]
        for to_id in loc_ids:
            if from_id == to_id:
                continue
            target_xy = (resolved[to_id]['col'], resolved[to_id]['row'])
            if access is not None:
                target_xy = tuple(access[to_id][-1])
            if target_xy not in distances:
                reason = (
                    f"点位「{resolved[from_id]['name']}」({start_xy[0]}, {start_xy[1]}) "
                    f"与「{resolved[to_id]['name']}」({target_xy[0]}, {target_xy[1]}) 在当前模式下不连通"
                )
                return {
                    'connected': False,
                    'routing_mode': mode,
                    'routing_mode_label': MODE_LABELS[mode],
                    'reason': reason,
                    'diagnostics': [{
                        'from_loc_id': from_id,
                        'to_loc_id': to_id,
                        'from_name': resolved[from_id]['name'],
                        'to_name': resolved[to_id]['name'],
                        'message': reason,
                    }],
                }
            raw_cells = grid_routing.reconstruct(parents, target_xy)
            cells = [[item['col'], item['row']] for item in raw_cells]
            if access is not None:
                cells = access[from_id][:-1] + cells + list(reversed(access[to_id]))[1:]
            distance_m = round((len(cells) - 1) * cell_size, 2)
            travel_s = round(distance_m / speed, 2) if distance_m > 0 else 0.0
            paths[f'{from_id}->{to_id}'] = {
                'from_loc_id': from_id,
                'to_loc_id': to_id,
                'cells': cells,
                'steps': len(cells),
                'distance_m': distance_m,
                'travel_s': travel_s,
            }

    warnings = []
    if mode == 'avoid_walls_only':
        warnings.append('避墙估算预览：仅避开墙体/障碍格计算四邻接绕行路径，不代表全路径已铺设地面或通道。')

    return {
        'connected': True,
        'routing_mode': mode,
        'routing_mode_label': MODE_LABELS[mode],
        'speed_mps': speed,
        'locations': resolved,
        'paths': paths,
        'warnings': warnings,
    }


def _specs_from_names(
    *,
    pickup_name: str,
    delivery_name: str,
    depot_name: str | None = None,
    pickup_id: str = 'STORE',
    delivery_id: str = 'STATION',
    depot_id: str = 'DEPOT',
) -> list[dict[str, str]]:
    specs = [
        {'loc_id': pickup_id, 'name': pickup_name},
        {'loc_id': delivery_id, 'name': delivery_name},
    ]
    if depot_name and str(depot_name).strip() and str(depot_name).strip() != str(pickup_name).strip():
        specs.append({'loc_id': depot_id, 'name': str(depot_name).strip()})
    return specs


def compute_map_route(
    map_path: str | Path,
    root: Path,
    *,
    pickup_name: str,
    delivery_name: str,
    depot_name: str | None = None,
    extra_destinations: list[dict[str, str]] | None = None,
    extra_depots: list[dict[str, str]] | None = None,
    routing_mode: str = 'strict_ground_aisle',
    speed_mps: float = 1.5,
    store: Any = None,
) -> dict[str, Any]:
    """API-facing route check between pickup, delivery, and optional depot / extra destinations."""
    if not str(pickup_name or '').strip() or not str(delivery_name or '').strip():
        raise MapOverlayError('ROUTE_POINTS_REQUIRED', '必须同时提供取货点名称与送货点名称')
    if str(pickup_name).strip() == str(delivery_name).strip():
        raise MapOverlayError('ROUTE_POINTS_IDENTICAL', '取货点与送货点名称不能相同')

    layout_info = load_map_layout(map_path, root, store=store)
    specs = _specs_from_names(
        pickup_name=pickup_name,
        delivery_name=delivery_name,
        depot_name=depot_name,
    )
    seen_ids = {s['loc_id'] for s in specs}
    for idx, extra in enumerate(extra_destinations or [], start=1):
        if not isinstance(extra, dict):
            continue
        ename = str(extra.get('name') or '').strip()
        if not ename or ename == str(pickup_name).strip() or ename == str(delivery_name).strip():
            continue
        eid = str(extra.get('loc_id') or f'DEST_{idx}').strip() or f'DEST_{idx}'
        if eid in seen_ids:
            continue
        seen_ids.add(eid)
        specs.append({'loc_id': eid, 'name': ename})
    for idx, dep in enumerate(extra_depots or [], start=1):
        if not isinstance(dep, dict):
            continue
        dname = str(dep.get('name') or '').strip()
        if not dname:
            continue
        did = str(dep.get('loc_id') or f'DEPOT_{idx}').strip() or f'DEPOT_{idx}'
        if did in seen_ids:
            continue
        seen_ids.add(did)
        specs.append({'loc_id': did, 'name': dname})

    computed = compute_paths_for_specs(
        layout_info,
        specs,
        routing_mode=routing_mode,
        speed_mps=speed_mps,
    )
    if not computed['connected']:
        return {
            'connected': False,
            'layout_path': layout_info['layout_path'],
            'layout_name': layout_info['layout_name'],
            'routing_mode': computed['routing_mode'],
            'routing_mode_label': computed['routing_mode_label'],
            'reason': computed['reason'],
            'diagnostics': computed['diagnostics'],
            'error_detail': computed['reason'],
        }

    primary = computed['paths']['STORE->STATION']
    locs = computed['locations']
    legs = {
        key: {
            'from_loc_id': val['from_loc_id'],
            'to_loc_id': val['to_loc_id'],
            'from_name': locs[val['from_loc_id']]['name'],
            'to_name': locs[val['to_loc_id']]['name'],
            'distance_m': val['distance_m'],
            'travel_s': val['travel_s'],
            'steps': val['steps'],
        }
        for key, val in computed['paths'].items()
    }
    return {
        'connected': True,
        'layout_path': layout_info['layout_path'],
        'layout_name': layout_info['layout_name'],
        'routing_mode': computed['routing_mode'],
        'routing_mode_label': computed['routing_mode_label'],
        'speed_mps': computed['speed_mps'],
        'distance_m': primary['distance_m'],
        'travel_s': primary['travel_s'],
        'path_steps': primary['steps'],
        'pickup': locs['STORE'],
        'delivery': locs['STATION'],
        'depot': locs.get('DEPOT'),
        'locations': locs,
        'legs': legs,
        'warnings': computed['warnings'],
    }


def build_map_context(
    map_path: str | Path,
    root: Path,
    *,
    location_specs: list[dict[str, str]] | None = None,
    pickup_name: str | None = None,
    delivery_name: str | None = None,
    depot_name: str | None = None,
    pickup_id: str = 'STORE',
    delivery_id: str = 'STATION',
    depot_id: str = 'DEPOT',
    routing_mode: str = 'strict_ground_aisle',
    speed_mps: float = 1.5,
    store: Any = None,
) -> dict[str, Any]:
    """Build full read-only ``map_context`` for ``/plant-viewer`` canvas replay."""
    layout_info = load_map_layout(map_path, root, store=store)
    if location_specs is None:
        if not pickup_name or not delivery_name:
            raise MapOverlayError('ROUTE_POINTS_REQUIRED', 'build_map_context 需要提供点位列表或取/送货点名称')
        location_specs = _specs_from_names(
            pickup_name=pickup_name,
            delivery_name=delivery_name,
            depot_name=depot_name,
            pickup_id=pickup_id,
            delivery_id=delivery_id,
            depot_id=depot_id,
        )

    computed = compute_paths_for_specs(
        layout_info,
        location_specs,
        routing_mode=routing_mode,
        speed_mps=speed_mps,
    )
    if not computed['connected']:
        raise MapOverlayError(
            'MAP_ROUTE_UNREACHABLE',
            computed['reason'],
            details={'diagnostics': computed['diagnostics'], 'routing_mode': computed['routing_mode']},
        )

    return {
        'version': '1.0.0',
        'source_sha256': layout_info['source_sha256'],
        'layout_path': layout_info['layout_path'],
        'layout_name': layout_info['layout_name'],
        'grid': layout_info['grid'],
        'default_kind': layout_info['default_kind'],
        'cells_by_kind': layout_info['cells_by_kind'],
        'all_points': layout_info['points'],
        'routing_mode': computed['routing_mode'],
        'routing_mode_label': computed['routing_mode_label'],
        'speed_mps': computed['speed_mps'],
        'locations': computed['locations'],
        'paths': computed['paths'],
        'warnings': computed['warnings'],
    }


def cached_map_call(store, function, map_path, root, **params):
    import hashlib
    import sys
    from persistence.local_store import dumps
    path = resolve_map_path(map_path, root, store=store)
    module = Path(__file__).resolve()
    if module.is_file():
        mod_sig = hashlib.sha256(module.read_bytes()).hexdigest()
    else:
        exe = Path(sys.executable).resolve()
        st = exe.stat() if exe.is_file() else None
        mod_sig = f'frozen:{exe.name}:{st.st_size if st else 0}:{int(st.st_mtime) if st else 0}'
    key = dumps(['map-query-v1', function.__name__, str(path), hashlib.sha256(path.read_bytes()).hexdigest(),
                 mod_sig, params])
    result = store.cache_get(key)
    if result is None:
        result = function(map_path, root, store=store, **params)
        store.cache_put(key, result)
    return result
