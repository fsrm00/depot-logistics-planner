"""Parameterized L2 synthetic test-case generator reusing existing CAD base maps.

Base maps (read-only):
- community_warehouse: checks/通路中间转化-20261123/社区仓库/layout.json (85x55, Z01-Z06)
- depot_demo:         checks/示范车间算法演示-20261127/结果/演示输入画板.json (400x205, A/B + extra anchors)

All generated cases carry `scenario_kind = "synthetic"` and are compiled through
`plant_problem.compile_plant_problem()` to guarantee strict contract compliance.
"""
from __future__ import annotations

import argparse
from collections import deque
import json
import math
from pathlib import Path
import random
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plant_problem import CORE_RULES, compile_plant_problem, digest_snapshot  # noqa: E402

PASSABLE_TERRAINS = {'T_GROUND', 'T_AISLE'}

BASE_MAPS = {
    'community_warehouse': REPO_ROOT / 'checks' / '通路中间转化-20261123' / '社区仓库' / 'layout.json',
    'depot_demo': REPO_ROOT / 'checks' / '示范车间算法演示-20261127' / '结果' / '演示输入画板.json',
}

TIER_CONFIGS = {
    'tiny': {'n_tasks': 4, 'n_vehicles': 2, 'n_tools': 1},
    'small': {'n_tasks': 6, 'n_vehicles': 2, 'n_tools': 1},
    'medium': {'n_tasks': 25, 'n_vehicles': 5, 'n_tools': 2},
    'large': {'n_tasks': 60, 'n_vehicles': 8, 'n_tools': 4},
}


def _load_grid_passable(layout: dict[str, Any]) -> tuple[set[tuple[int, int]], dict[str, list[tuple[int, int]]], float]:
    cell_size = float(layout.get('grid', {}).get('cell_size_m', 1.0))
    passable: set[tuple[int, int]] = set()
    zone_cells: dict[str, list[tuple[int, int]]] = {}
    for cell in layout.get('cells', []):
        pos = (int(cell['col']), int(cell['row']))
        if cell.get('terrain_id') in PASSABLE_TERRAINS:
            passable.add(pos)
            zid = cell.get('zone_id')
            if zid:
                zone_cells.setdefault(zid, []).append(pos)
    return passable, zone_cells, cell_size


def _bfs_shortest_path(
    passable: set[tuple[int, int]],
    start: tuple[int, int],
    goal: tuple[int, int],
) -> list[tuple[int, int]] | None:
    if start == goal:
        return [start]
    if start not in passable or goal not in passable:
        return None
    q = deque([start])
    parent: dict[tuple[int, int], tuple[int, int] | None] = {start: None}
    while q:
        c, r = q.popleft()
        for dc, dr in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nxt = (c + dc, r + dr)
            if nxt in passable and nxt not in parent:
                parent[nxt] = (c, r)
                if nxt == goal:
                    path = [goal]
                    cur: tuple[int, int] | None = goal
                    while cur is not None:
                        cur = parent[cur]
                        if cur is not None:
                            path.append(cur)
                    path.reverse()
                    return path
                q.append(nxt)
    return None


def _nearest_passable(passable: set[tuple[int, int]], target: tuple[float, float]) -> tuple[int, int]:
    return min(passable, key=lambda p: ((p[0] - target[0]) ** 2 + (p[1] - target[1]) ** 2, p[0], p[1]))


def _extract_anchors(map_name: str, project: dict[str, Any]) -> tuple[list[dict[str, Any]], set[tuple[int, int]], float]:
    layout = project['layout']
    passable, zone_cells, cell_size = _load_grid_passable(layout)
    anchors: list[dict[str, Any]] = []

    if map_name == 'community_warehouse':
        # Extract 6 zone centroids (Z01..Z06) in passable cells
        zone_names = {
            'Z01': '收货月台',
            'Z02': '原料暂存区',
            'Z03': '产线工位1',
            'Z04': '产线工位2',
            'Z05': '产线工位3',
            'Z06': '车队与工装驻点',
        }
        for zid in sorted(zone_cells.keys()):
            cells = zone_cells[zid]
            cx = sum(p[0] for p in cells) / len(cells)
            cy = sum(p[1] for p in cells) / len(cells)
            pt = _nearest_passable(set(cells), (cx, cy))
            anchors.append({'id': zid, 'name': zone_names.get(zid, zid), 'cell': pt})
    else:
        # Depot demo: preserve annotations A and B, plus 3 distributed passable points
        seen_pts: set[tuple[int, int]] = set()
        for ann in layout.get('annotations', []):
            anc = ann.get('anchor', {})
            pt = _nearest_passable(passable, (float(anc.get('col', 0)), float(anc.get('row', 0))))
            anchors.append({'id': str(ann['id']), 'name': str(ann.get('text', ann['id'])), 'cell': pt})
            seen_pts.add(pt)
        sorted_pass = sorted(passable)
        if len(sorted_pass) >= 3:
            extra_indices = [0, len(sorted_pass) // 2, len(sorted_pass) - 1]
            for idx_i, name in zip(extra_indices, ('C_BUFFER', 'D_LINE', 'DEPOT')):
                pt = sorted_pass[idx_i]
                if pt not in seen_pts:
                    anchors.append({'id': name, 'name': name, 'cell': pt})
                    seen_pts.add(pt)

    return anchors, passable, cell_size


def _build_fleet(tier: str, depot_loc: str, horizon_s: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, float]]:
    # Heterogeneous vehicle templates (aligned with S3 discussion draft)
    templates = [
        ('V_FLAT_1', 'flatbed_500kg', 500.0, False, 1.8),
        ('V_FORK2_1', 'forklift_2t', 2000.0, True, 1.5),
        ('V_PALLET_1', 'pallet_jack_2t', 2000.0, False, 1.2),
        ('V_AGV_1', 'agv_2t', 2000.0, True, 1.4),
        ('V_FORK5_1', 'forklift_5t', 5000.0, True, 1.3),
        ('V_FLAT_2', 'flatbed_500kg', 500.0, False, 1.8),
        ('V_FORK2_2', 'forklift_2t', 2000.0, True, 1.5),
        ('V_FORK5_2', 'forklift_5t', 5000.0, True, 1.3),
    ]
    cfg = TIER_CONFIGS[tier]
    vehicles: list[dict[str, Any]] = []
    speeds: dict[str, float] = {}
    for vid, vtype, cap, inc_tare, spd in templates[:cfg['n_vehicles']]:
        vehicles.append({
            'id': vid,
            'type_id': vtype,
            'init_loc_id': depot_loc,
            'init_avail_s': 0.0,
            'shift_windows': [[0.0, horizon_s]],
            'capacity_kg': cap,
            'includes_tool_tare': inc_tare,
            'terminal_policy': 'open',
        })
        speeds[vid] = spd

    all_vids = [v['id'] for v in vehicles]
    # Heavy/AGV/Forklift vehicles can carry dedicated carrier tools; if tier is tiny/small all vehicles can carry H1
    tool_compat = [v['id'] for v in vehicles if v['capacity_kg'] >= 2000.0] or all_vids
    if tier in ('tiny', 'small'):
        tool_compat = all_vids

    tools: list[dict[str, Any]] = []
    for i in range(cfg['n_tools']):
        tools.append({
            'id': f'H{i + 1}',
            'type_id': 'STD_RACK',
            'init_loc_id': depot_loc,
            'init_avail_s': 0.0,
            'net_capacity_kg': 1800.0,
            'tare_kg': 120.0,
            'compatible_vehicle_ids': list(tool_compat),
            'terminal_policy': 'open',
        })
    return vehicles, tools, speeds


def generate_case(
    map_name: str = 'community_warehouse',
    tier: str = 'small',
    alpha: float = 1.5,
    seed: int = 20261129,
) -> dict[str, Any]:
    """Generate a compiled, validated synthetic ProblemSnapshot from a real CAD base map."""
    if map_name not in BASE_MAPS:
        raise ValueError(f'Unknown map_name: {map_name} (choose from {list(BASE_MAPS)})')
    if tier not in TIER_CONFIGS:
        raise ValueError(f'Unknown tier: {tier} (choose from {list(TIER_CONFIGS)})')

    map_path = BASE_MAPS[map_name]
    pair_dist: dict[tuple[str, str], float] = {}
    pair_cells: dict[tuple[str, str], list[list[int]]] = {}
    if map_path.is_file():
        project = json.loads(map_path.read_text(encoding='utf-8'))
        anchors, passable, cell_size = _extract_anchors(map_name, project)
        loc_ids = [a['id'] for a in anchors]
        depot_loc = loc_ids[-1]
        for a in anchors:
            for b in anchors:
                if a['id'] == b['id']:
                    pair_dist[(a['id'], b['id'])] = 0.0
                    pair_cells[(a['id'], b['id'])] = [[a['cell'][0], a['cell'][1]]]
                    continue
                path = _bfs_shortest_path(passable, a['cell'], b['cell'])
                if path is not None:
                    pair_dist[(a['id'], b['id'])] = float((len(path) - 1) * cell_size)
                    pair_cells[(a['id'], b['id'])] = [[c, r] for c, r in path]
        layout_ref = {
            'layout_id': project.get('layout', {}).get('id', map_name),
            'revision': project.get('layout', {}).get('revision', 0),
            'content_hash': digest_snapshot({
                'grid': project.get('layout', {}).get('grid', {}),
                'cells': project.get('layout', {}).get('cells', []),
                'annotations': project.get('layout', {}).get('annotations', []),
            }),
        }
    else:
        archived_case = REPO_ROOT / 'outputs' / 'plant_cases' / f'{map_name}_small_a150.json'
        cached = json.loads(archived_case.read_text(encoding='utf-8'))
        layout_ref = dict(cached['layout_ref'])
        anchors = [{'id': loc['id'], 'name': loc['name']} for loc in cached['locations']]
        loc_ids = [a['id'] for a in anchors]
        depot_loc = loc_ids[-1]
        origin_cell_by_id: dict[str, list[int]] = {}
        for rec in cached.get('routing', []):
            if rec.get('load_state') == 'empty':
                u, w = rec['from_loc_id'], rec['to_loc_id']
                if (u, w) not in pair_dist:
                    pair_dist[(u, w)] = float(rec['distance_m'])
                    cells = [list(pt) for pt in (rec.get('cells_or_arcs') or [])]
                    pair_cells[(u, w)] = cells
                    if cells and u not in origin_cell_by_id:
                        origin_cell_by_id[u] = cells[0]
        for lid in loc_ids:
            pair_dist[(lid, lid)] = 0.0
            pair_cells[(lid, lid)] = [origin_cell_by_id.get(lid, [0, 0])]

    rng = random.Random(f'{map_name}:{tier}:{alpha}:{seed}')
    cfg = TIER_CONFIGS[tier]
    horizon_s = 7200.0 if tier in ('tiny', 'small') else (14400.0 if tier == 'medium' else 28800.0)
    vehicles, tools, speeds = _build_fleet(tier, depot_loc, horizon_s)

    # Build confirmed routing PathRecords (integer seconds for clean exactness)
    routing: list[dict[str, Any]] = []
    for v in vehicles:
        vid = v['id']
        spd = speeds[vid]
        for u in loc_ids:
            for w in loc_ids:
                if u == w or (u, w) not in pair_dist:
                    continue
                dist_m = pair_dist[(u, w)]
                for lstate, factor in (('empty', 1.0), ('empty_with_tool', 1.05), ('loaded', 1.2)):
                    trav_s = float(max(1, int(math.ceil(dist_m / spd * factor))))
                    routing.append({
                        'path_id': f'P_{vid}_{u}_{w}_{lstate}',
                        'vehicle_id': vid,
                        'from_loc_id': u,
                        'to_loc_id': w,
                        'load_state': lstate,
                        'distance_m': dist_m,
                        'travel_s': trav_s,
                        'speed_mps_used': dist_m / trav_s if trav_s > 0 else spd,
                        'status': 'confirmed',
                        'cells_or_arcs': pair_cells[(u, w)],
                        'timed_segments': [],
                    })

    # Generate tasks with staggered releases and alpha-scaled deadlines
    tasks: list[dict[str, Any]] = []
    valid_pairs = [(u, w) for u in loc_ids for w in loc_ids if u != w and (u, w) in pair_dist]
    tool_cap_max = max((t['net_capacity_kg'] for t in tools), default=0.0)
    veh_cap_max = max(v['capacity_kg'] for v in vehicles)

    for i in range(cfg['n_tasks']):
        orig, dest = rng.choice(valid_pairs)
        needs_tool = (i % 2 == 0) and len(tools) > 0
        if needs_tool:
            mass = float(rng.choice([200, 350, 800, 1200]))
            if tier in ('tiny', 'small'):
                mass = float(rng.choice([200, 350]))
            mass = min(mass, tool_cap_max)
        else:
            mass = float(rng.choice([250, 450, 1500, 3500]))
            mass = min(mass, veh_cap_max)

        load_s = float(rng.choice([10, 15, 20]))
        unload_s = float(rng.choice([10, 15, 20]))
        est_travel = float(max(10, int(math.ceil(pair_dist[(orig, dest)] / 1.2))))
        release_s = float((i // max(1, len(vehicles))) * int(est_travel * 0.8))
        base_span = (load_s + est_travel + unload_s) * 2.2 + (i // max(1, len(vehicles))) * (est_travel + 30.0)
        due_s = float(min(horizon_s, int(math.ceil(release_s + max(load_s + est_travel + unload_s + 20.0, alpha * base_span)))))

        tasks.append({
            'id': f'J{i + 1:02d}',
            'demand_id': f'D{i + 1:02d}',
            'mandatory': True,
            'priority_weight': 1.0,
            'orig_id': orig,
            'dest_id': dest,
            'cargo_mass_kg': mass,
            'required_tool_type': 'STD_RACK' if needs_tool else None,
            'load_s': load_s,
            'unload_s': unload_s,
            'release_s': release_s,
            'due_s': due_s,
            'due_event': 'unload_end',
            'predecessors': [],
        })

    raw_spec = {
        'problem_id': f'syn-{map_name}-{tier}-a{int(round(alpha * 100))}-s{seed}',
        'mode': 'plant_transport',
        'scenario_kind': 'synthetic',
        'layout_ref': layout_ref,
        'active_rules': list(CORE_RULES),
        'units': {'distance': 'm', 'time': 's', 'mass': 'kg'},
        'horizon': {'origin_s': 0.0, 'end_s': horizon_s},
        'locations': [
            {'id': a['id'], 'name': a['name'], 'open_windows': [[0.0, horizon_s]], 'access_status': 'confirmed'}
            for a in anchors
        ],
        'vehicles': vehicles,
        'carrier_tools': tools,
        'tasks': tasks,
        'routing': routing,
        'objectives': [
            {'metric': 'makespan_unload_end', 'sense': 'min'},
            {'metric': 'empty_distance_m', 'sense': 'min'},
        ],
    }
    return compile_plant_problem(raw_spec)


def main() -> None:
    parser = argparse.ArgumentParser(description='Generate L2 synthetic plant_transport test cases.')
    parser.add_argument('--out', type=Path, default=REPO_ROOT / 'outputs' / 'plant_cases')
    parser.add_argument('--seed', type=int, default=20261129)
    parser.add_argument('--maps', nargs='+', default=list(BASE_MAPS.keys()))
    parser.add_argument('--tiers', nargs='+', default=['small', 'medium', 'large'])
    parser.add_argument('--alphas', nargs='+', type=float, default=[1.5, 1.05, 0.85])
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    manifest = []
    for map_name in args.maps:
        for tier in args.tiers:
            for alpha in args.alphas:
                snap = generate_case(map_name, tier, alpha, args.seed)
                fname = f'{map_name}_{tier}_a{int(round(alpha * 100))}.json'
                out_path = args.out / fname
                out_path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding='utf-8')
                manifest.append({
                    'file': fname,
                    'problem_id': snap['problem_id'],
                    'input_hash': snap['input_hash'],
                    'map': map_name,
                    'tier': tier,
                    'alpha': alpha,
                    'tasks': len(snap['tasks']),
                    'vehicles': len(snap['vehicles']),
                    'tools': len(snap['carrier_tools']),
                    'scenario_kind': snap['scenario_kind'],
                })
    (args.out / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'Generated {len(manifest)} synthetic plant cases in {args.out}')


if __name__ == '__main__':
    main()
