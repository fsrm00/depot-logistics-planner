"""Read-only, aggregated solve gate. Production enters through the daily plan."""
from datetime import date
import hashlib
import math
from pathlib import Path
from persistence.local_store import DataError

from plant_problem import compile_plant_problem, unsupported_rules, CORE_RULES, compatible_vehicles_for_task, compatible_tools_for_task
from services.plant_map_overlay_service import resolve_map_path


def digest(path):
    if hasattr(path,'raw'):
        return hashlib.sha256(path.raw).hexdigest()
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def inspect(workspace, data):
    checks = []
    def add(group, code, message, ok, href='/daily-plan', warning=False):
        checks.append(dict(group=group, code=code, message=message,
                           status='passed' if ok else 'warning' if warning else 'blocked', href=href))
    pid = data.get('problem_id')
    snap = workspace.snapshots.get(pid) if isinstance(pid, str) else None
    prov = (workspace.provenances.get(pid) or {}) if snap else {}
    matches = bool(snap and data.get('input_hash') == snap.get('input_hash') and
                   (not data.get('delivery_snapshot_id') or data['delivery_snapshot_id'] == prov.get('delivery_snapshot_id')))
    add('快照', 'SNAPSHOT_IDENTITY', '已载入且快照版本一致' if matches else '请重新载入当前快照，输入版本已失效', matches, '/plant-viewer')
    if not snap:
        return dict(ready=False, mode='unknown', checks=checks)
    production = bool(prov.get('sources') or prov.get('daily_plan') or prov.get('source_mode'))
    daily = prov.get('daily_plan') or {}
    if production:
        valid_date = False
        try:
            date.fromisoformat(daily.get('plan_date', ''))
            valid_date = True
        except (ValueError, TypeError):
            pass
        add('生产', 'DAILY_PRODUCTION_REQUIRED', '生产来源：当日生产安排' if valid_date and daily.get('trains') and daily.get('operations') else '旧BOM直入快照缺少当日生产安排；请从生产安排选择工序和车厢后重新生成', bool(valid_date and daily.get('trains') and daily.get('operations')))
        trains = daily.get('trains') or []
        operations = daily.get('operations') or []
        consistent = bool(trains and len(trains) == len(set(trains)) and operations)
        for operation in operations:
            consistent = consistent and operation.get('train_id') in trains and operation.get('plan_date') == daily.get('plan_date')
            cars = operation.get('cars') or []
            consistent = consistent and bool(cars) and all(type(c) is int and 1 <= c <= 6 for c in cars)
            start, end = operation.get('start_hour'), operation.get('end_hour')
            consistent = consistent and type(start) is int and type(end) is int and 1 <= start <= end <= 24
        add('生产', 'OPERATION_BINDING', '车辆、工序、车厢、日期及时段对应一致' if consistent else '车辆/工序/车厢/日期或时段不一致，请重新生成生产需求', bool(consistent))
        sources = []
        def visit(obj):
            if isinstance(obj, dict):
                if obj.get('sha256') and obj.get('path'): sources.append(obj)
                else:
                    for value in obj.values(): visit(value)
        visit(prov.get('sources'))
        add('生产', 'SOURCE_TRACE', '计划与BOM来源版本已登记' if sources else '缺少计划与BOM的来源版本，请重新导入并生成', bool(sources))
        for source in sources:
            try:
                if str(source['path']).startswith('dbfile:'):
                    ok = digest(workspace.local_store.archived_path(source['sha256']))==source['sha256']
                else:
                    path = Path(source['path'])
                    ok = digest(path if path.is_file() else workspace.local_store.archived_path(source['sha256']))==source['sha256']
            except (OSError,DataError):
                ok = False
            add('生产', 'SOURCE_VERSION', ('来源版本一致：' if ok else '来源缺失或已改变，请重新核对：') + Path(source['path']).name, ok)
        sidecar = (prov.get('sidecar') or {}).get('tasks') or []
        by_event = {s.get('event_id'): s for s in sidecar}
        trace_ok = bool(sidecar and len(by_event) == len(sidecar) == len(snap.get('tasks', [])))
        for task in snap.get('tasks', []):
            item = by_event.get(task.get('demand_id')) or {}
            production_id = item.get('production_task_id') or item.get('task_id')
            operation = next((o for o in operations if o.get('task_id') == production_id), {})
            linked = bool(item and operation and (item.get('task_id') == task['id'] or (not item.get('production_task_id') and item.get('task_id') == production_id)))
            for key in ('train_id', 'plan_date', 'cars', 'start_hour', 'end_hour', 'process_id', 'batch_id'):
                linked = linked and item.get(key) == operation.get(key)
            linked = linked and item.get('delivery_id') == task.get('dest_id')
            trace_ok = trace_ok and linked
        add('生产', 'TASK_TRACE', '配送任务与工序物料来源一一对应' if trace_ok else '配送任务、物料事件与生产工序关联不一致，请重新生成', bool(trace_ok))
        confirmed_pid = prov.get('confirmed_plan_id')
        if confirmed_pid:
            from persistence.production_repo import ProductionData
            plan_info = ProductionData(workspace.local_store).plan_status(confirmed_pid)
            frozen_rev = prov.get('confirmed_plan_revision')
            withdrawn = (plan_info is None) or (plan_info.get('status') == 'withdrawn')
            rev_mismatch = (not withdrawn) and (
                (int(plan_info['revision']) != int(frozen_rev)) if frozen_rev is not None
                else (int(plan_info['revision']) > 1)
            )
            if withdrawn or rev_mismatch:
                current_desc = '计划已撤回或不存在' if withdrawn else f"库内已升至 Rev {plan_info['revision']}"
                frozen_desc = f"Rev {frozen_rev}" if frozen_rev is not None else '未冻结旧版（默认 Rev 1）'
                add('生产', 'PLAN_SUPERSEDED',
                    f"关联生产安排已变更失效（快照绑定 {frozen_desc}，{current_desc}）；禁止继续按旧快照派车，请重新生成配送快照",
                    False, '/daily-plan')
            else:
                add('生产', 'PLAN_REVISION_CURRENT',
                    f"关联生产安排版本有效（Rev {plan_info['revision']}）",
                    True, '/daily-plan')
                if plan_info.get('status') == 'reviewed':
                    add('生产', 'PLAN_ALREADY_REVIEWED',
                        '关联生产安排已完成实绩回顾并结案；当前仅可只读查看回放，请勿重复现场派车',
                        False, '/completion-review?plan_id=' + str(confirmed_pid), warning=True)
        est_fields = prov.get('estimated_fields') or []
        if prov.get('parameter_regime') == 'field_trial' and est_fields:
            add('参数', 'FIELD_ESTIMATES_NOTICE',
                f"当前采用现场试算模式，含 {len(est_fields)} 项分级估算参数 [含估算项·仅供试运行核对]",
                False, '/parameters', warning=True)
    else:
        add('生产', 'CASE_ONLY', '当前为独立案例验证，不代表生产排期或现场实绩', False, '/logistics', warning=True)

    context = workspace.map_contexts.get(pid) or {}
    add('地图', 'MAP_REQUIRED', '已绑定地图' if context else '生产配送必须绑定已保存地图、取送点和路由', bool(context), '/daily-plan#transport', warning=not production)
    if context:
        mode = context.get('routing_mode')
        speed = context.get('speed_mps')
        add('地图', 'MAP_SPEED', '地图行驶速度有效' if type(speed) in (int, float) and math.isfinite(speed) and speed > 0 else '地图车速须为有限正数', type(speed) in (int, float) and math.isfinite(speed) and speed > 0, '/daily-plan#transport', warning=not production)
        add('地图', 'MAP_ROUTING_MODE', '地图路由：' + str(mode), mode in ('planned_roads', 'strict_ground_aisle'), '/plant-viewer#mapReplayPanel', warning=not production)
        expected = context.get('source_sha256')
        try:
            current = digest(resolve_map_path(context.get('layout_path', ''), workspace.root, store=workspace.local_store))
        except (OSError,ValueError,DataError):
            current = None
        add('地图', 'MAP_VERSION', '地图版本一致' if expected and current == expected else '地图缺少绑定版本、已修改或文件缺失；请重新绑定地图并应用路由', bool(expected and current == expected), '/plant-viewer#mapReplayPanel', warning=not production)
        points, paths = context.get('locations') or {}, context.get('paths') or {}
        missing = [loc['id'] for loc in snap.get('locations', []) if loc['id'] not in points]
        add('地图', 'MAP_POINTS', '地图包含全部作业与资源点位' if not missing else '地图缺少点位：' + ', '.join(missing), not missing, '/plant-viewer#mapReplayPanel', warning=not production)
        mismatch = []
        for route in snap.get('routing', []):
            if route['from_loc_id'] == route['to_loc_id']: continue
            edge = paths.get(route['from_loc_id'] + '->' + route['to_loc_id'])
            if not edge or not math.isclose(float(edge['distance_m']), float(route['distance_m']), abs_tol=0.05):
                mismatch.append(route['path_id'])
        add('地图', 'MAP_PATHS', '路由距离与绑定地图一致' if not mismatch else '地图与求解路由不一致：' + ', '.join(mismatch[:8]), not mismatch, '/plant-viewer#mapReplayPanel', warning=not production)
    try:
        compiled = compile_plant_problem(snap)
        add('运输', 'SCHEMA', '任务、车辆、工装、点位、载荷、装卸、时间窗与单位结构检查通过', compiled['input_hash'] == snap['input_hash'], '/daily-plan#transport')
        incompatible = []
        for task in compiled['tasks']:
            if not compatible_vehicles_for_task(compiled, task): incompatible.append(task['id'])
            if (task.get('required_tool_type') or task.get('compatible_tool_ids')) and not compatible_tools_for_task(compiled, task): incompatible.append(task['id'])
        add('运输', 'RESOURCE_COMPATIBILITY', '任务载荷、车型与工装存在兼容资源' if not incompatible else '任务没有兼容车辆或工装：' + ', '.join(sorted(set(incompatible))[:8]), not incompatible, '/daily-plan#transport', warning=not production)
    except (ValueError, TypeError, KeyError) as exc:
        add('运输', 'SCHEMA', str(exc), False, '/daily-plan#transport')
    add('运输', 'TASKS_REQUIRED', '配送任务 ' + str(len(snap.get('tasks', []))) + ' 单', bool(snap.get('tasks')))
    unknown = [loc['id'] for loc in snap.get('locations', []) if loc.get('access_status') != 'confirmed']
    unknown += [r['path_id'] for r in snap.get('routing', []) if r.get('status', 'confirmed') != 'confirmed']
    add('运输', 'ACCESS_CONFIRMED', '点位和路径已确认' if not unknown else '存在待确认的点位或路径：' + ', '.join(unknown[:8]), not unknown, '/daily-plan#transport', warning=not production)
    supported = set(CORE_RULES)
    if data.get('engine', 'ortools_cpsat') in ('ortools_cpsat', 'greedy_baseline'):
        supported.add('consolidation')
    unsupported = unsupported_rules(snap, supported)
    add('约束', 'SUPPORTED_RULES', '约束在引擎支持范围内' if not unsupported else '不支持的约束：' + ', '.join(unsupported), not unsupported, '/plant-viewer', warning=not production)
    valid_options = data.get('engine', 'ortools_cpsat') in ('ortools_cpsat', 'greedy_baseline')
    try:
        limit = data.get('time_limit_s', 6)
        workers = data.get('num_workers', 4)
        valid_options = valid_options and not isinstance(limit, bool) and math.isfinite(float(limit)) and .5 <= float(limit) <= 60
        valid_options = valid_options and not isinstance(workers, bool) and float(workers).is_integer() and 1 <= int(workers) <= 16
    except (ValueError, TypeError, OverflowError):
        valid_options = False
    add('求解', 'ENGINE_OPTIONS', '引擎、时限和线程参数有效' if valid_options else '引擎无效、时限须0.5–60秒、线程须1–16整数；不可为空或非有限数', valid_options, '/plant-viewer')
    return dict(ready=not any(c['status'] == 'blocked' for c in checks), mode='production' if production else 'case', checks=checks, problem_id=pid, input_hash=snap['input_hash'])
