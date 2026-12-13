"""Plan one dated, point-to-point transport job on a saved warehouse layout."""
import argparse
from datetime import date
import json
from pathlib import Path
import sys

from benchmark_scene import digest
from domain import LayoutError
from grid_routing import PASSABLE, bfs, reconstruct
from storage import load_project
from tools.check_region_links import LinkError, load_json, validate


def region_edges(handoff, layout, walkable):
    check(isinstance(handoff, dict), '跨区交接必须是 JSON 对象')
    check(handoff.get('layout_ref') == dict(layout_id=layout['id'], revision=layout['revision'],
                                           layout_hash=digest(layout)),
          '跨区交接与当前保存画板不匹配')
    report = validate({key: value for key, value in handoff.items() if key != 'layout_ref'})
    check(report['ok'], '跨区交接无效：' + ', '.join(issue['code'] for issue in report['errors']))
    owners = {}
    grid = layout['grid']
    for region in report['regions']:
        x0, y0, x1, y1 = region['global_rect']
        check(0 <= x0 <= x1 < grid['columns'] and 0 <= y0 <= y1 < grid['rows'],
              f"区域 {region['id']} 超出画板")
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                owners[x, y] = region['id']
    crossings = {}
    for link in report['links']:
        if link['status'] != 'confirmed':
            continue
        a, b = (tuple(link[side]['global_cell']) for side in ('a', 'b'))
        check(a in walkable and b in walkable, f"连接 {link['id']} 的端点不可通行")
        crossings[frozenset((a, b))] = link['id']
    return owners, crossings


def check(condition, message):
    if not condition:
        raise ValueError(message)


def plan(project, job, handoff=None):
    fields = {'scenario_kind', 'date', 'job_id', 'vehicle_id', 'pickup_id', 'delivery_id', 'load_kg', 'capacity_kg',
              'step_seconds', 'load_seconds', 'unload_seconds', 'release_s', 'due_s', 'two_way_confirmed'}
    check(isinstance(job, dict), '试点任务必须是 JSON 对象')
    check(job.keys() == fields, f'试点任务字段不符，缺少 {sorted(fields - job.keys())}，多出 {sorted(job.keys() - fields)}')
    layout = project['layout']
    check(job['scenario_kind'] == 'synthetic' and
          (layout.get('extensions') or {}).get('transport_pilot_fixture') == 'synthetic',
          '本入口只接受同时标记为 synthetic 的合成项目和任务')
    date.fromisoformat(job['date'])
    for field in ('job_id', 'vehicle_id', 'pickup_id', 'delivery_id'):
        check(isinstance(job[field], str) and job[field].strip(), f'{field} 须为非空 ID')
    for field in ('load_kg', 'capacity_kg', 'step_seconds'):
        check(type(job[field]) is int and job[field] > 0, f'{field} 须为正整数')
    for field in ('load_seconds', 'unload_seconds', 'release_s', 'due_s'):
        check(type(job[field]) is int and job[field] >= 0, f'{field} 须为非负整数')
    check(job['release_s'] <= job['due_s'] <= 86400, '任务时间窗须在同一规划日内')
    check(job['two_way_confirmed'] is True, '须先确认试点范围内的双向通行规则')
    check(job['pickup_id'] != job['delivery_id'], '取货与送达位置 ID 须不同')

    annotations = {node['id']: node['anchor'] for node in layout['annotations']}
    check(all(job[field] in annotations for field in ('pickup_id', 'delivery_id')), '任务位置 ID 不在保存画板中')
    start, end = [(annotations[job[field]]['col'], annotations[job[field]]['row'])
                  for field in ('pickup_id', 'delivery_id')]
    kinds = {terrain['id']: terrain['kind'] for terrain in layout['terrain_types']}
    walkable = {(cell['col'], cell['row']) for cell in layout['cells']
                if kinds[cell['terrain_id']] in PASSABLE}
    allowed_edge = None
    if handoff is not None:
        owners, crossings = region_edges(handoff, layout, walkable)
        walkable.intersection_update(owners)

        def allowed_edge(a, b):
            return owners[a] == owners[b] or frozenset((a, b)) in crossings

    result = dict(mode='single_transport_pilot', scenario_kind='synthetic', project_id=project['project_id'],
                  layout_id=layout['id'], layout_revision=layout['revision'],
                  input_hash=digest([layout, job] if handoff is None else [layout, job, handoff]),
                  date=job['date'], job_id=job['job_id'],
                  vehicle_id=job['vehicle_id'], pickup_id=job['pickup_id'], delivery_id=job['delivery_id'],
                  time_unit='s_since_midnight', distance_unit='m')

    def rejected(reason):
        return dict(result, status='INFEASIBLE', reason=reason, route=None)

    if job['load_kg'] > job['capacity_kg']:
        return rejected('OVER_CAPACITY')
    if start not in walkable or end not in walkable:
        return rejected('ACCESS_BLOCKED')
    distances, parents = bfs(walkable, start, allowed_edge)
    if end not in distances:
        if handoff is not None and owners[start] != owners[end] and not crossings:
            return rejected('NO_CONFIRMED_CROSSING')
        return rejected('UNREACHABLE')
    distance = distances[end]
    depart = job['release_s'] + job['load_seconds']
    arrive = depart + distance * job['step_seconds']
    finish = arrive + job['unload_seconds']
    if finish > job['due_s']:
        return rejected('MISSES_DEADLINE')
    route = reconstruct(parents, end)
    if handoff is not None:
        cells = [(cell['col'], cell['row']) for cell in route]
        result['crossings_used'] = [crossings[edge] for a, b in zip(cells, cells[1:])
                                    if (edge := frozenset((a, b))) in crossings]
    return dict(result, status='FEASIBLE', distance_m=distance, route=route,
                events_s=dict(load_start=job['release_s'], depart=depart, arrive=arrive, unload_complete=finish))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--handoff', type=Path)
    args = parser.parse_args()
    try:
        project = load_project(args.project.read_bytes())
        job = json.loads(args.job.read_text(encoding='utf-8-sig'))
        handoff = load_json(args.handoff) if args.handoff else None
        print(json.dumps(plan(project, job, handoff), ensure_ascii=False, indent=2, allow_nan=False))
    except (OSError, ValueError, TypeError, LayoutError, LinkError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
