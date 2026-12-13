"""Read-only dispatch projection and independent, standard-library material audit.

Stops retain per-task materials. Missing units are isolated by task and BOM line;
they never participate in an aggregate with another unknown unit.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
import csv
from decimal import Decimal, InvalidOperation, localcontext
import io
import math

ACTION_LABELS_ZH = dict(load='库房装车', move_loaded='重载行驶', unload='工位卸货',
                        move_empty='空驶调拨', move_with_empty_tool='携空工装调拨',
                        return_depot='回库停靠', pickup_tool='取工装', drop_tool='放工装', wait='等待')


def format_shift_clock(seconds: float | int, shift_origin_hhmm: str = '08:00') -> str:
    """Floor absolute shift time to minutes, including negative offsets."""
    h, m = map(int, shift_origin_hhmm.split(':'))
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError('班次起点须为 HH:MM')
    minutes = h * 60 + m + math.floor(seconds / 60)
    day, minute = divmod(minutes, 1440)
    return f'{minute // 60:02d}:{minute % 60:02d}' + (f'({day:+d}d)' if day else '')


def _qty(value):
    number = Decimal(str(value))
    if not number.is_finite() or number < 0:
        raise ValueError('物料数量须为非负有限十进制数')
    return number


def _decimal_text(value):
    text = format(value, 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def _add(a, b):
    """Exact decimal addition even when BOM precision exceeds context defaults."""
    with localcontext() as ctx:
        ctx.prec = max(a.adjusted(), b.adjusted(), 0) - min(a.as_tuple().exponent, b.as_tuple().exponent, 0) + 3
        return a + b


def _sidecar(provenance):
    return {t['task_id']: t for t in (provenance or {}).get('sidecar', {}).get('tasks', [])}


def _materials(task, side):
    return deepcopy(side.get(task['id'], task).get('outbound_bom_preview') or [])


def _key(material, task_id, line, requirement=False):
    unit = material.get('unit')
    # Empty string and None both mean unknown, but neither means the same unit
    # as another unknown BOM line.
    unit_key = unit if unit else ('missing', task_id, line)
    key = (material.get('code'), material.get('name'), unit_key)
    return (material.get('requirement_id'),) + key if requirement else key


def _totals(materials, task_id, requirement=False):
    out = defaultdict(Decimal)
    for i, m in enumerate(materials):
        key = _key(m, task_id, i, requirement)
        out[key] = _add(out[key], _qty(m['qty']))
    return dict(out)


def verify_material_conservation(snapshot, solve_result, provenance, vehicle_sheets, picking_sheets) -> dict:
    """Recompute quantities from source BOM, action ledger, stops and picks.

    Does not trust the bundle's eligible flag, solve validation or summary.
    """
    violations = []
    tasks = {t['id']: t for t in snapshot.get('tasks', [])}
    side = _sidecar(provenance)
    executed = {a.get('task_id') for a in solve_result.get('actions', [])
                if a.get('kind') in ('load', 'unload')}
    executed |= {j for j, e in solve_result.get('task_events', {}).items() if e.get('executed')}
    expected = executed | {j for j, t in tasks.items() if t.get('mandatory')}
    loads, unloads = Counter(), Counter()
    quantities = {'load': defaultdict(Decimal), 'unload': defaultdict(Decimal)}
    by_origin = defaultdict(lambda: defaultdict(Decimal))
    expected_trip_picks, actual_trip_picks = defaultdict(Decimal), defaultdict(Decimal)
    checked_lines = 0
    try:
        for vehicle in vehicle_sheets:
            for trip in vehicle['trips']:
                trip_loads, trip_unloads = Counter(), Counter()
                onboard = set()
                for stop in trip['stops']:
                    kind = stop['kind']
                    if kind not in quantities:
                        continue
                    for entry in stop['tasks']:
                        jid = entry['task_id']
                        if jid not in tasks or jid not in expected:
                            violations.append(f'未知或未执行任务 {jid} 出现在单据中')
                            continue
                        task = tasks[jid]
                        (loads if kind == 'load' else unloads)[jid] += 1
                        (trip_loads if kind == 'load' else trip_unloads)[jid] += 1
                        if kind == 'load':
                            if jid in onboard:
                                violations.append(f'任务 {jid} 重复装车')
                            onboard.add(jid)
                        else:
                            if jid not in onboard:
                                violations.append(f'任务 {jid} 未在本车本趟装车即卸货')
                            onboard.discard(jid)
                        correct_loc = task['orig_id'] if kind == 'load' else task['dest_id']
                        if stop['loc_id'] != correct_loc:
                            violations.append(f'任务 {jid} {ACTION_LABELS_ZH[kind]}站点错误，应为 {correct_loc}')
                        if _totals(entry['materials'], jid, True) != _totals(_materials(task, side), jid, True):
                            violations.append(f'任务 {jid} {ACTION_LABELS_ZH[kind]}物料与原始 BOM 数量不守恒')
                        checked_lines += len(entry['materials'])
                        for key, qty in _totals(entry['materials'], jid).items():
                            quantities[kind][key] = _add(quantities[kind][key], qty)
                            if kind == 'load':
                                origin = by_origin[stop['loc_id']]
                                origin[key] = _add(origin[key], qty)
                                tk = (stop['loc_id'], key, vehicle['vehicle_id'], trip['trip_id'], jid)
                                expected_trip_picks[tk] = _add(expected_trip_picks[tk], qty)
                if trip_loads != trip_unloads:
                    violations.append(f'趟次 {trip["trip_id"]} 装卸任务不一致')
        for jid in sorted(expected, key=str):
            if loads[jid] != 1 or unloads[jid] != 1:
                violations.append(f'任务 {jid} 须恰好装车一次并在目的站卸货一次（装 {loads[jid]} / 卸 {unloads[jid]}）')
        picks = defaultdict(Decimal)
        pick_origins = defaultdict(lambda: defaultdict(Decimal))
        for sheet in picking_sheets:
            for m in sheet['materials']:
                key = _key(m, m.get('task_id'), m.get('material_index', 0))
                q = _qty(m['qty'])
                picks[key] = _add(picks[key], q)
                origin = pick_origins[sheet['orig_id']]
                origin[key] = _add(origin[key], q)
                trip_qty = Decimal(0)
                for x in m['by_trip']:
                    part = _qty(x['qty'])
                    trip_qty = _add(trip_qty, part)
                    tk = (sheet['orig_id'], key, x['vehicle_id'], x['trip_id'], x['task_id'])
                    actual_trip_picks[tk] = _add(actual_trip_picks[tk], part)
                if trip_qty != q:
                    violations.append('拣货分趟数量与汇总不守恒')
        if dict(picks) != dict(quantities['load']) or dict(picks) != dict(quantities['unload']):
            violations.append('库房拣货、趟次装车与分站卸货汇总数量不守恒')
        if dict(pick_origins) != dict(by_origin):
            violations.append('各起点库房拣货数量不守恒')
        if dict(actual_trip_picks) != dict(expected_trip_picks):
            violations.append('库房拣货分车分趟明细与装车任务不守恒')
    except (InvalidOperation, ValueError, KeyError, TypeError) as exc:
        violations.append(f'物料守恒数据无效：{exc}')
    return dict(valid=not violations, violations=violations, checked_task_count=len(expected),
                checked_material_lines=checked_lines)


def _is_superseded(value):
    if isinstance(value, dict):
        if any(value.get(k) is True for k in ('superseded', 'plan_superseded', 'is_superseded')):
            return True
        if value.get('status') in ('superseded', 'withdrawn', 'invalidated') or value.get('plan_status') in ('superseded', 'withdrawn', 'invalidated'):
            return True
        if value.get('code') == 'PLAN_SUPERSEDED' and value.get('status', 'blocked') == 'blocked':
            return True
        return any(_is_superseded(v) for v in value.values())
    return isinstance(value, list) and any(_is_superseded(v) for v in value)


def build_trip_sheets(snapshot: dict, solve_result: dict, provenance: dict | None = None, *,
                      env_mode='demo', preflight_status=None, shift_origin_hhmm='08:00') -> dict:
    provenance = provenance or {}
    tasks = {t['id']: t for t in snapshot.get('tasks', [])}
    side = _sidecar(provenance)
    vehicles = {v['id']: v for v in snapshot.get('vehicles', [])}
    locations = {l['id']: l.get('name', l['id']) for l in snapshot.get('locations', [])}
    actions_by_vehicle = defaultdict(list)
    for seq, a in enumerate(solve_result.get('actions', [])):
        actions_by_vehicle[a['vehicle_id']].append((a.get('t_start', 0), a.get('seq', seq), a))
    sheets, picking = [], {}
    for vid in sorted(actions_by_vehicle):
        trips, onboard, current = [], set(), None
        for _, _, action in sorted(actions_by_vehicle[vid], key=lambda x: x[:2]):
            a = deepcopy(action)
            kind, jid = a['kind'], a.get('task_id')
            if kind == 'load' and not onboard:
                current = dict(trip_id=f'{vid}-T{len(trips)+1:03d}', trip_no=len(trips)+1,
                               vehicle_id=vid, task_ids=[], stops=[], timeline=[], t_start=a['t_start'])
                trips.append(current)
            if current is None:
                continue
            current['timeline'].append(a)
            current['t_end'] = a['t_end']
            if kind not in ('load', 'unload'):
                continue
            task = tasks.get(jid, {'id': jid})
            entry = deepcopy(side.get(jid, {}))
            entry.update(task_id=jid, materials=_materials(task, side), cargo_mass_kg=task.get('cargo_mass_kg', 0))
            loc = a.get('to_loc_id')
            current['stops'].append(dict(stop_no=len(current['stops'])+1, kind=kind,
                action_zh=ACTION_LABELS_ZH[kind], loc_id=loc, loc_name=locations.get(loc, loc),
                t_start=a['t_start'], t_end=a['t_end'], arrival_time=format_shift_clock(a['t_start'], shift_origin_hhmm),
                departure_time=format_shift_clock(a['t_end'], shift_origin_hhmm), tasks=[entry]))
            if kind == 'load':
                onboard.add(jid)
                current['task_ids'].append(jid)
                origin = task.get('orig_id', loc)
                pick = picking.setdefault(origin, dict(orig_id=origin, orig_name=locations.get(origin, origin), materials={}))
                for i, m in enumerate(entry['materials']):
                    key = _key(m, jid, i)
                    line = pick['materials'].setdefault(key, dict(code=m.get('code'), name=m.get('name'),
                        unit=m.get('unit'), unit_missing=not bool(m.get('unit')), task_id=jid,
                        material_index=i, qty=Decimal(0), by_trip=[]))
                    try:
                        qty = _qty(m['qty'])
                    except (InvalidOperation, ValueError, KeyError):
                        qty = Decimal(0)  # The independent verifier blocks invalid source quantities.
                    line['qty'] = _add(line['qty'], qty)
                    line['by_trip'].append(dict(vehicle_id=vid, trip_id=current['trip_id'], task_id=jid, qty=_decimal_text(qty)))
            else:
                onboard.discard(jid)
        if trips:
            sheets.append(dict(vehicle_id=vid, vehicle_name=vehicles.get(vid, {}).get('name', vid), trips=trips))
    picks = []
    for sheet in picking.values():
        sheet['materials'] = list(sheet['materials'].values())
        for m in sheet['materials']:
            m['qty'] = _decimal_text(m['qty'])
        picks.append(sheet)
    conservation = verify_material_conservation(snapshot, solve_result, provenance, sheets, picks)
    superseded = _is_superseded(preflight_status) or _is_superseded(provenance)
    raw_scen = (provenance.get('parameter_regime')
                or provenance.get('overlay_params', {}).get('parameter_regime')
                or provenance.get('overlay_params', {}).get('scenario_kind')
                or snapshot.get('scenario_kind', 'synthetic'))
    scenario = {'field_sample': 'field_trial', 'real': 'field_verified'}.get(raw_scen, raw_scen)
    estimates = bool(provenance.get('estimated_fields') or provenance.get('has_estimates'))
    reason = None
    if superseded:
        reason = '计划已改排失效，禁止派车（PLAN_SUPERSEDED）'
    elif solve_result.get('status') not in ('PROVEN_OPTIMAL', 'OPTIMAL', 'FEASIBLE'):
        reason = '求解结果无有效可行解，禁止生成有效单据'
    elif solve_result.get('independent_validation', {}).get('valid') is not True:
        reason = '独立校验未通过，禁止生成有效单据'
    elif not conservation['valid']:
        reason = '物料守恒校验未通过：' + '；'.join(conservation['violations'])
    watermark = ('[计划已改排失效·禁止派车]' if superseded else
                 '[演示环境样单·禁止用于现场派车]' if env_mode == 'demo' or scenario == 'synthetic' else
                 '[含估算项·仅供试运行核对]' if scenario == 'field_trial' or estimates else
                 f'[单据校验未通过·禁止派车：{reason}]' if reason else None)
    trips = [t for v in sheets for t in v['trips']]
    acts = solve_result.get('actions', [])
    distance = sum(a.get('distance_m', 0) for a in acts)
    empty = sum(a.get('distance_m', 0) for a in acts if a['kind'] in ('move_empty', 'move_with_empty_tool', 'return_depot'))
    ids = {j for t in trips for j in t['task_ids']}
    daily_meta = provenance.get('daily_plan') if isinstance(provenance.get('daily_plan'), dict) else {}
    metadata = {k: deepcopy(provenance.get(k, daily_meta.get(k, provenance.get('sidecar', {}).get(k, snapshot.get(k)))))
                for k in ('plan_id', 'plan_revision', 'plan_date', 'trains')}
    if metadata['plan_id'] is None:
        metadata['plan_id'] = provenance.get('confirmed_plan_id')
    metadata['trains'] = metadata['trains'] or []
    if metadata['plan_revision'] is None:
        metadata['plan_revision'] = provenance.get('confirmed_plan_revision')
    return dict(eligible=reason is None, superseded=superseded, block_reason=reason, env_mode=env_mode,
                scenario_kind=scenario, has_estimates=estimates, watermark=watermark, **metadata,
                summary=dict(vehicle_count=len(sheets), trip_count=len(trips), stop_count=sum(len(t['stops']) for t in trips),
                    task_count=len(ids), material_line_count=sum(len(_materials(tasks[j], side)) for j in ids if j in tasks),
                    total_cargo_mass_kg=sum(tasks[j].get('cargo_mass_kg', 0) for j in ids if j in tasks),
                    total_distance_m=distance, empty_distance_m=empty, empty_ratio=empty/distance if distance else 0),
                vehicle_sheets=sheets, picking_sheets=picks, conservation=conservation)


def export_trip_sheets_csv(bundle: dict, kind: str = 'dispatch') -> str:
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    note = '；'.join(x for x in (bundle.get('watermark'), bundle.get('block_reason')) if x)
    if kind == 'dispatch':
        writer.writerow(['车号', '趟次', '停靠序号', '动作', '地点', '到达时间', '离开时间', '列车/车厢', '工序名称', '物料编码', '物料名称', '数量', '单位', '单包重量kg', '备注/水印'])
        for vehicle in bundle['vehicle_sheets']:
            for trip in vehicle['trips']:
                for stop in trip['stops']:
                    for task in stop['tasks']:
                        tid_txt = str(task.get('train_id') or '').strip()
                        car_txt = str(task.get('car_label') or '').strip()
                        if car_txt and tid_txt and (car_txt.startswith(f'{tid_txt}-') or car_txt.startswith(f'{tid_txt}车')):
                            train_car = car_txt
                        else:
                            train_car = '/'.join(x for x in (tid_txt, car_txt) if x)
                        for m in task['materials'] or [{}]:
                            writer.writerow([vehicle['vehicle_id'], trip['trip_id'], stop['stop_no'], stop['action_zh'],
                                stop['loc_name'], stop['arrival_time'], stop['departure_time'],
                                train_car, task.get('process_name'),
                                m.get('code'), m.get('name'), m.get('qty'), m.get('unit'), task.get('cargo_mass_kg'), note])
    elif kind == 'picking':
        writer.writerow(['库房地点', '物料编码', '物料名称', '汇总数量', '单位', '单位缺失警告', '涉及趟次明细', '备注/水印'])
        for sheet in bundle['picking_sheets']:
            for m in sheet['materials']:
                detail = '；'.join(f'{x["vehicle_id"]}/{x["trip_id"]}/{x["task_id"]}: {x["qty"]}' for x in m['by_trip'])
                writer.writerow([sheet['orig_name'], m['code'], m['name'], m['qty'], m['unit'], '单位缺失，单列' if m['unit_missing'] else '', detail, note])
    else:
        raise ValueError('kind 须为 dispatch 或 picking')
    return '\ufeff' + stream.getvalue()
