"""Compile parsed plan/BOM sources into day records, demands, candidates and gaps.

Nothing here invents business data.  Every field of a delivery candidate either
comes from a named source (``field:`` / ``file:`` / ``test_config``) or is listed
in ``gaps`` with a concrete reason.  A material package exists only for an
explicitly mapped instance; parent quantities are never multiplied downwards.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
from collections import Counter, OrderedDict
from typing import Any

from .bom_parser import target_node, subtree, unit_kind, qty_to_kg
from .mapping import Mapping
from .plan_parser import shift_slot_window_s

COMPILER_VERSION = '1.0.0'

FIELD_SOURCES = ('field', 'file', 'test_config')


def _digest(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                      separators=(',', ':')).encode('utf-8')).hexdigest()


def _gap(code: str, message: str, *, refs: list[str] | None = None, extra: dict | None = None) -> dict:
    gap = {'code': code, 'message': message, 'refs': list(refs or [])}
    if extra:
        gap.update(extra)
    return gap


def _provenance(field: str, source: str | None, detail: str | None = None) -> dict:
    """Return an explicit provenance record for one candidate field."""
    if source is None:
        return {'field': field, 'source': 'missing', 'detail': detail or 'no source configured'}
    if source.startswith('field:'):
        return {'field': field, 'source': 'source_field', 'detail': source}
    if source.startswith('file:'):
        return {'field': field, 'source': 'mapping_file', 'detail': source}
    if source == 'test_config':
        return {'field': field, 'source': 'synthetic_test_config', 'detail': detail or source}
    return {'field': field, 'source': 'mapping_file', 'detail': source}


def _day_records(sheet, mapping_instance_rows: dict[int, Any]) -> tuple[list[dict], list[dict]]:
    """One record per process with its schedule span, plus flattened day assignments."""
    records: list[dict] = []
    assignments: list[dict] = []
    for process in sheet.processes:
        days: "OrderedDict[int, dict]" = OrderedDict()
        slots: list[dict] = []
        cars: set[int] = set()
        unknown_marker = False
        free_text: list[dict] = []
        move_events: list[dict] = []
        cross_day: list[dict] = []
        for scope in process.scopes:
            for day_index in range(scope.day_index, scope.end_day_index + 1):
                block = sheet.day_blocks[day_index - 1]
                days.setdefault(day_index, {
                    'day_index': day_index,
                    'day_label': block.label_raw,
                    'date_raw': block.date_raw,
                    'date_iso': block.date_iso,
                    'date_kind': block.date_kind,
                })
                assignments.append({
                    'process_row': process.row,
                    'process_name': process.name,
                    'day_index': day_index,
                    'day_label': block.label_raw,
                    'date_iso': block.date_iso,
                    'date_kind': block.date_kind,
                    'source_ref': scope.ref,
                })
            slots.append({
                'ref': scope.ref,
                'day_index': scope.day_index,
                'end_day_index': scope.end_day_index,
                'parse_status': scope.parse_status,
                'cars': list(scope.cars),
                'text': scope.text,
                'merge_ref': scope.merge_ref,
                'start_col': getattr(scope, 'start_col', ''),
                'end_col': getattr(scope, 'end_col', ''),
                'start_hour': getattr(scope, 'start_hour', 1),
                'end_hour': getattr(scope, 'end_hour', 1),
                'start_slot_label': getattr(scope, 'start_slot_label', None),
                'end_slot_label': getattr(scope, 'end_slot_label', None),
                'duration_hours': getattr(scope, 'duration_hours', 1),
                'daily_slices': list(getattr(scope, 'daily_slices', [])),
            })
            cars.update(scope.cars)
            unknown_marker = unknown_marker or scope.unknown_car_marker
            if scope.parse_status == 'free_text':
                free_text.append({'ref': scope.ref, 'text': scope.text})
            if scope.parse_status == 'move_event':
                move_events.append({'ref': scope.ref, 'text': scope.text})
            if scope.end_day_index != scope.day_index:
                cross_day.append({
                    'ref': scope.ref,
                    'merge_ref': scope.merge_ref,
                    'day_index': scope.day_index,
                    'end_day_index': scope.end_day_index,
                    'start_date_iso': sheet.day_blocks[scope.day_index - 1].date_iso,
                    'end_date_iso': sheet.day_blocks[scope.end_day_index - 1].date_iso,
                })
        record = {
            'plan_sheet': sheet.name,
            'row': process.row,
            'serial_raw': process.serial_raw,
            'process_name': process.name,
            'workstation': process.workstation,
            'work_item': process.work_item,
            'car_type_raw': process.car_type_raw,
            'owner_raw': process.owner_raw,
            'region_title': process.region_title,
            'days': list(days.values()),
            'slot_cells': slots,
            'cars': sorted(cars),
            'unknown_car_marker': unknown_marker,
            'free_text_scopes': free_text,
            'move_events': move_events,
            'cross_day_merges': cross_day,
            'schedule_empty': not process.scopes,
            'anomalies': [item.as_dict() for item in process.anomalies],
            'mapped': process.row in mapping_instance_rows,
        }
        records.append(record)
    return records, assignments


def _package_lines(bom: dict, rule) -> tuple[list[dict], list[dict]]:
    """Expand one target into per-node lines exactly as the source states them."""
    lines: list[dict] = []
    problems: list[dict] = []
    node = target_node(bom, rule.bom_sheet, rule.l2_code, rule.target_code)
    if node is None:
        problems.append(_gap('bom_target_missing',
                             f'target {rule.target_code} not found in {rule.bom_sheet}',
                             refs=[rule.bom_sheet]))
        return (lines, problems)
    nodes = subtree(bom, rule.bom_sheet, rule.target_code, rule.l2_code) if rule.include_descendants else [node]
    for item in nodes:
        kind = unit_kind(item.unit)
        lines.append({
            'level': item.level,
            'row': item.row,
            'code': item.code,
            'name': item.name,
            'qty': item.qty,
            'qty_raw': item.qty_raw,
            'unit': item.unit,
            'unit_kind': kind,
            'item_type': item.item_type,
            'remark': item.remark,
            'parent_code': item.parent_code,
            'l2_code': item.l2_code,
            'l2_name': item.l2_name,
            'path': item.path,
            'quantity_rule': rule.quantity_mode,
            'unit_rule': rule.unit_rule,
            'multiplied_by_parent': False,
        })
        if item.qty is None:
            problems.append(_gap('quantity_missing',
                                 f'{rule.bom_sheet}!G{item.row} ({item.name}) has no quantity; '
                                 'not replaced by zero', refs=[f'{rule.bom_sheet}!G{item.row}']))
        elif kind in ('missing', 'ambiguous', 'unknown'):
            problems.append(_gap('unit_heterogeneous',
                                 f'{rule.bom_sheet}!H{item.row} ({item.name}) unit {item.unit!r} '
                                 'cannot be converted without a confirmed rule',
                                 refs=[f'{rule.bom_sheet}!H{item.row}'],
                                 extra={'node_code': item.code, 'unit': item.unit}))
    return (lines, problems)


def _quantity_summary(lines: list[dict], mass_override_kg: float | None, mass_source: str | None) -> dict:
    by_unit: Counter = Counter()
    for line in lines:
        by_unit[f"{line['unit'] if line['unit'] is not None else '<none>'}"] += 1
    mass_lines = [line for line in lines if line['unit_kind'] == 'mass' and line['qty'] is not None]
    mass_total = round(sum(qty_to_kg(line['qty'], line['unit']) for line in mass_lines), 6) if mass_lines else None
    return {
        'count_by_unit': dict(sorted(by_unit.items())),
        'mass_kg_from_lines': mass_total,
        'mass_kg_override': mass_override_kg,
        'mass_kg_override_source': mass_source,
        'mass_total_provenance': ('synthetic_test_config' if mass_override_kg is not None else
                                  ('bom_units' if mass_total is not None else 'missing')),
        'note': 'mass units are converted to kg; this subtotal is not the whole package gross mass',
    }


def _normalize_days(days: list[int] | None) -> list[int] | None:
    """Validate an optional day filter; ``None`` keeps the whole-run behaviour."""
    if days is None:
        return None
    if isinstance(days, (str, bytes)) or not isinstance(days, (list, tuple)):
        raise ValueError(f'days must be a list of positive integers or None, got {days!r}')
    normalized: list[int] = []
    for value in days:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f'days must contain integers only, got {value!r}')
        if value < 1:
            raise ValueError(f'day_index starts at 1, got {value!r}')
        if value not in normalized:
            normalized.append(value)
    if not normalized:
        raise ValueError('days must not be an empty list; pass None to compile every day')
    return sorted(normalized)


def _span_hits_day(days: list[dict], wanted: set[int]) -> bool:
    return any(day.get('day_index') in wanted for day in days)


def _filter_by_days(case: dict, wanted: set[int]) -> dict:
    """Keep only the artifacts that touch one of ``wanted`` day indices."""
    day_records = [record for record in case['day_records'] if _span_hits_day(record['days'], wanted)]
    kept_rows = {record['row'] for record in day_records}
    assignments = [item for item in case['day_assignments'] if item['day_index'] in wanted]
    demands = []
    for item in case['material_demands']:
        if item['process_row'] not in kept_rows or not _span_hits_day(item['days'], wanted):
            continue
        trimmed = dict(item)
        trimmed['days'] = [day for day in item['days'] if day.get('day_index') in wanted]
        trimmed['hour_windows'] = [w for w in item.get('hour_windows', []) if w.get('day_index') in wanted]
        trimmed['day_span'] = ([trimmed['days'][0]['day_index'], trimmed['days'][-1]['day_index']]
                               if trimmed['days'] else [])
        demands.append(trimmed)
    demand_ids = {item['demand_id'] for item in demands}
    candidates = []
    for item in case['delivery_candidates']:
        if item['demand_id'] not in demand_ids:
            continue
        trimmed = dict(item)
        trimmed['days'] = [day for day in item['days'] if day.get('day_index') in wanted]
        trimmed['hour_windows'] = [w for w in item.get('hour_windows', []) if w.get('day_index') in wanted]
        trimmed['day_span'] = ([trimmed['days'][0]['day_index'], trimmed['days'][-1]['day_index']]
                               if trimmed['days'] else [])
        candidates.append(trimmed)
    candidate_ids = {item['candidate_id'] for item in candidates}
    day_blocks = [block for block in case['day_blocks'] if block['index'] in wanted]
    day_block_ids = {block['index'] for block in day_blocks}
    kept_day_records = []
    for record in day_records:
        trimmed = dict(record)
        trimmed['days'] = [day for day in record['days'] if day.get('day_index') in wanted]
        trimmed['slot_cells'] = [slot for slot in record['slot_cells']
                                 if _scope_touches_days(slot, wanted)]
        trimmed['cross_day_merges'] = [item for item in record['cross_day_merges']
                                       if _merge_touches_days(item, wanted)]
        kept_day_records.append(trimmed)

    def _gap_kept(gap: dict) -> bool:
        candidate_id = gap.get('candidate_id')
        demand_id = gap.get('demand_id')
        if candidate_id is not None and candidate_id not in candidate_ids:
            return False
        if demand_id is not None and demand_id not in demand_ids:
            return False
        return True

    filtered = dict(case)
    filtered['day_blocks'] = day_blocks
    filtered['day_records'] = kept_day_records
    filtered['day_assignments'] = assignments
    filtered['material_demands'] = demands
    filtered['delivery_candidates'] = candidates
    filtered['gaps'] = [gap for gap in case['gaps'] if _gap_kept(gap)]
    filtered['summary'] = {
        'process_count': len(kept_day_records),
        'mapped_process_count': sum(1 for item in kept_day_records if item['mapped']),
        'demand_count': len(demands),
        'package_line_count': sum(len(item['lines']) for item in demands),
        'day_block_count': len(day_blocks),
        'unmapped_with_schedule': sum(1 for item in kept_day_records
                                      if not item['mapped'] and not item['schedule_empty']),
        'filtered_days': sorted(wanted),
        'source_process_count': len(case['day_records']),
        'source_demand_count': len(case['material_demands']),
        'source_candidate_count': len(case['delivery_candidates']),
        'source_gap_count': len(case['gaps']),
        'source_day_block_count': len(case['day_blocks']),
    }
    filtered['filter'] = {
        'days': sorted(wanted),
        'kept_day_block_indices': sorted(day_block_ids),
        'dropped_process_rows': sorted({record['row'] for record in case['day_records']} - kept_rows),
        'rule': ('仅保留 days 覆盖到的工序记录/物料需求/配送候选/缺项；'
                 'day_blocks 只保留被选中的日块；跨日排程格按命中日裁剪'),
    }
    return filtered


def _scope_touches_days(slot: dict, wanted: set[int]) -> bool:
    start = slot.get('day_index')
    end = slot.get('end_day_index', start)
    if start is None:
        return False
    return any(day in wanted for day in range(start, end + 1))


def _merge_touches_days(item: dict, wanted: set[int]) -> bool:
    start = item.get('day_index')
    end = item.get('end_day_index', start)
    if start is None:
        return False
    return any(day in wanted for day in range(start, end + 1))


def compile_case(case: dict, mapping: Mapping, plan: dict, bom: dict,
                 days: list[int] | None = None) -> dict:
    selected_days = _normalize_days(days)
    if mapping.package_rules.get('dedup_mode') != 'one_package_per_process':
        raise ValueError('only one_package_per_process is supported; per-day package generation needs confirmed instance rules')
    sheet = next((item for item in plan['sheets'] if item.name == case['sheet']), None)
    if sheet is None:
        raise ValueError(f"plan sheet {case['sheet']!r} not found")
    instance_rows = {rule.row: rule for rule in mapping.instances if rule.plan_sheet == sheet.name}
    day_records, assignments = _day_records(sheet, instance_rows)

    gaps: list[dict] = []
    material_demands: list[dict] = []
    delivery_candidates: list[dict] = []
    seen_demand_ids: set[str] = set()
    branch_by_bom = {(branch.bom_sheet, branch.l2_code): branch for branch in mapping.branches}

    for rule in mapping.instances:
        if rule.plan_sheet != sheet.name:
            continue
        record = next((item for item in day_records if item['row'] == rule.row), None)
        if record is None:
            gaps.append(_gap('plan_row_missing',
                             f'row {rule.row} carries no process in {sheet.name}',
                             refs=[f'{sheet.name}!B{rule.row}']))
            continue
        if record['schedule_empty']:
            gaps.append(_gap('schedule_empty',
                             f'{sheet.name}!B{rule.row} ({rule.process_name}) has no schedule cell; '
                             'day span and car scope cannot be derived from the source',
                             refs=[f'{sheet.name}!B{rule.row}']))
        for target in rule.targets:
            branch = branch_by_bom.get((target.bom_sheet, target.l2_code))
            lines, line_problems = _package_lines(bom, target)
            gaps.extend(line_problems)
            if branch is None:
                gaps.append(_gap('branch_unmapped',
                                 f'{target.bom_sheet}|{target.l2_code} has no branch rule; '
                                 'package generated anyway but car scope is unknown',
                                 refs=[target.bom_sheet]))
            process_cars = set(record['cars'])
            branch_cars = set(branch.cars) if branch is not None else set()
            if branch is not None and branch.car_scope_mode == 'explicit_cars':
                effective = sorted(process_cars & branch_cars)
                if process_cars and not effective:
                    gaps.append(_gap('car_scope_conflict',
                                     f'{sheet.name}!B{rule.row} schedules cars {sorted(process_cars)} but branch '
                                     f'{branch.l2_code} allows {sorted(branch_cars)}; demand left unassigned',
                                     refs=[f'{sheet.name}!B{rule.row}']))
            elif branch is not None:
                effective = sorted(process_cars)
            else:
                effective = sorted(process_cars)
            cargo_source = rule.cargo_mass_source
            mass_override = None
            if cargo_source and cargo_source.startswith('test_config:'):
                mass_override = float(cargo_source.split(':', 1)[1])
            elif cargo_source and cargo_source.startswith('field:'):
                gaps.append(_gap('cargo_mass_source_unresolved',
                                 f'cargo mass source {cargo_source!r} names a schedule field that carries no mass',
                                 refs=[f'{sheet.name}!B{rule.row}']))
            elif cargo_source and cargo_source.startswith('file:'):
                gaps.append(_gap('cargo_mass_source_unresolved',
                                 f'cargo mass source {cargo_source!r} is not loaded by this compiler run',
                                 refs=[f'{sheet.name}!B{rule.row}']))
            summary = _quantity_summary(lines, mass_override, cargo_source)
            hour_windows: list[dict] = []
            for sc in record.get('slot_cells') or []:
                sc_cars = sorted(set(sc.get('cars') or []) & set(effective)) if effective else list(sc.get('cars') or [])
                if effective and sc.get('cars') and not sc_cars:
                    continue
                slices = sc.get('daily_slices') or [{
                    'day_index': sc['day_index'],
                    'day_label': None,
                    'date_iso': None,
                    'start_hour': sc.get('start_hour', 1),
                    'end_hour': sc.get('end_hour', 1),
                    'hours': sc.get('duration_hours', 1),
                }]
                for sl in slices:
                    win = shift_slot_window_s(sl['start_hour'], sl['end_hour'])
                    hour_windows.append({
                        'day_index': sl['day_index'],
                        'date_iso': sl.get('date_iso'),
                        'start_hour': win['start_hour'],
                        'end_hour': win['end_hour'],
                        'hours': sl.get('hours', win['end_hour'] - win['start_hour'] + 1),
                        'cars': sc_cars or list(sc.get('cars') or []),
                        'work_start_s': win['work_start_s'],
                        'work_end_s': win['work_end_s'],
                        'preferred_ready_by_s': win['preferred_ready_by_s'],
                        'delivery_release_s': win['delivery_release_s'],
                        'delivery_due_s': win['delivery_due_s'],
                        'crosses_lunch': win['crosses_lunch'],
                        'source_ref': sc['ref'],
                    })
            base_demand_id = f"MD-{sheet.name}-{rule.row}-{target.target_code}"
            demand_id = base_demand_id
            if demand_id in seen_demand_ids:
                demand_id = f"{base_demand_id}-{target.l2_code}"
                seq = 2
                while demand_id in seen_demand_ids:
                    demand_id = f"{base_demand_id}-{target.l2_code}-{seq}"
                    seq += 1
            seen_demand_ids.add(demand_id)
            demand = {
                'demand_id': demand_id,
                'case_id': case['case_id'],
                'plan_sheet': sheet.name,
                'process_row': rule.row,
                'process_name': rule.process_name,
                'serial_raw': record['serial_raw'],
                'workstation': record['workstation'],
                'region_title': record['region_title'],
                'day_span': [record['days'][0]['day_index'], record['days'][-1]['day_index']] if record['days'] else [],
                'days': record['days'],
                'hour_windows': hour_windows,
                'cars': effective,
                'source_cars': sorted(process_cars),
                'branch': {
                    'bom_sheet': target.bom_sheet,
                    'l2_code': target.l2_code,
                    'l2_name': branch.l2_name if branch else None,
                    'car_scope_mode': branch.car_scope_mode if branch else None,
                    'cars': sorted(branch_cars) if branch else [],
                },
                'target': {
                    'bom_sheet': target.bom_sheet,
                    'target_code': target.target_code,
                    'quantity_mode': target.quantity_mode,
                    'unit_rule': target.unit_rule,
                    'include_descendants': target.include_descendants,
                },
                'lines': lines,
                'quantity_summary': summary,
                'provenance': {
                    'process': f"plan:{sheet.name}!B{rule.row}",
                    'days': f"plan:{sheet.name}!{sheet.day_blocks[0].start_col}1..",
                    'cars': (f"plan:{sheet.name}!scopes+{target.bom_sheet}|{target.l2_code}"),
                    'quantity': f"bom:{target.bom_sheet} rows of {target.target_code} (per node as written)",
                    'package': 'mapping.instances explicit anchor',
                },
                'anomalies': list(record['anomalies']) + [gap for gap in line_problems],
            }
            material_demands.append(demand)
            delivery_candidates.append(_candidate(demand, mapping, case, gaps))

    result = {
        'case_id': case['case_id'],
        'plan_sheet': sheet.name,
        'source': {
            'plan_path': plan['path'],
            'plan_sha256': plan['sha256'],
            'bom_path': bom['path'],
            'bom_sha256': bom['sha256'],
        },
        'day_blocks': [
            {
                'index': block.index,
                'label_raw': block.label_raw,
                'date_iso': block.date_iso,
                'date_kind': block.date_kind,
                'start_col': block.start_col,
                'end_col': block.end_col,
                'width': block.width,
                'slots': block.slots,
                'anomalies': [item.as_dict() for item in block.anomalies],
            }
            for block in sheet.day_blocks
        ],
        'regions': sheet.regions,
        'day_records': day_records,
        'day_assignments': assignments,
        'material_demands': material_demands,
        'delivery_candidates': delivery_candidates,
        'gaps': gaps,
        'summary': {
            'process_count': len(day_records),
            'mapped_process_count': sum(1 for item in day_records if item['mapped']),
            'demand_count': len(material_demands),
            'package_line_count': sum(len(item['lines']) for item in material_demands),
            'day_block_count': len(sheet.day_blocks),
            'unmapped_with_schedule': sum(1 for item in day_records
                                           if not item['mapped'] and not item['schedule_empty']),
        },
    }
    if selected_days is None:
        result['summary']['filtered_days'] = None
        result['filter'] = None
        return result
    return _filter_by_days(result, set(selected_days))


def _candidate(demand: dict, mapping: Mapping, case: dict, gaps: list[dict]) -> dict:
    """Build one delivery candidate with per-field provenance or an explicit gap."""
    rules = mapping.delivery_rules
    locations = rules.get('locations') or {}
    candidate_id = f"DC-{demand['demand_id']}"
    field_sources: dict[str, dict] = {}
    gaps_for_candidate: list[dict] = []
    refs = [f"{demand['plan_sheet']}!B{demand['process_row']}"]

    # --- pickup / delivery locations: only a stable business location may be used.
    region = demand.get('region_title')
    loc_rule = locations.get(region) if isinstance(locations, dict) else None
    pickup = None
    if not isinstance(locations, dict) or not locations:
        gaps_for_candidate.append(_gap('location_binding_missing',
                                        'no delivery_rules.locations configured; the drawing/road-map binding is absent',
                                        refs=refs))
    elif loc_rule is None:
        gaps_for_candidate.append(_gap('location_binding_missing',
                                        f'region {region!r} has no explicit location binding in '
                                        'delivery_rules.locations', refs=refs, extra={'region': region}))
    elif not isinstance(loc_rule, dict) or not loc_rule.get('pickup_id') or not loc_rule.get('delivery_id'):
        gaps_for_candidate.append(_gap('location_binding_incomplete',
                                        f'location rule for {region!r} lacks pickup_id/delivery_id',
                                        refs=refs))
    else:
        pickup = {'pickup_id': loc_rule['pickup_id'], 'delivery_id': loc_rule['delivery_id'],
                  'source': loc_rule.get('source', 'mapping.delivery_rules.locations')}
        field_sources['pickup_id'] = _provenance('pickup_id', f"file:delivery_rules.locations[{region}]")
        field_sources['delivery_id'] = _provenance('delivery_id', f"file:delivery_rules.locations[{region}]")

    # --- cargo mass
    mass_kg = demand['quantity_summary'].get('mass_kg_override')
    mass_source = demand['quantity_summary'].get('mass_kg_override_source')
    if mass_kg is None:
        gaps_for_candidate.append(_gap('load_mass_missing',
                                       'no confirmed load mass: BOM mass lines are absent or units are '
                                       'not convertible, and no test_config override is set', refs=refs))
        field_sources['cargo_mass_kg'] = _provenance('cargo_mass_kg', None)
    else:
        field_sources['cargo_mass_kg'] = _provenance('cargo_mass_kg', mass_source,
                                                     detail='explicit test configuration, not a measured mass')

    # --- vehicle type per car
    car_types = mapping.car_vehicle_types or {}
    vehicle_types: dict[str, str] = {}
    for car in demand['cars']:
        entry = car_types.get(str(car))
        if isinstance(entry, dict) and entry.get('vehicle_type_id') and entry.get('confirmed') is True:
            vehicle_types[str(car)] = entry['vehicle_type_id']
        elif isinstance(entry, dict) and entry.get('vehicle_type_id'):
            vehicle_types[str(car)] = entry['vehicle_type_id']
            gaps_for_candidate.append(_gap('vehicle_type_unconfirmed',
                                            f'car {car} vehicle type {entry["vehicle_type_id"]!r} is not marked '
                                            'confirmed', refs=refs))
        else:
            gaps_for_candidate.append(_gap('vehicle_type_missing',
                                            f'car {car} has no explicit car_vehicle_types entry', refs=refs))
    if not demand['cars']:
        gaps_for_candidate.append(_gap('car_scope_missing',
                                        'no car could be derived from the schedule cells for this process',
                                        refs=refs))
    if vehicle_types:
        field_sources['vehicle_type_id'] = _provenance('vehicle_type_id', 'file:car_vehicle_types')

    # --- loading time / release / due
    if not isinstance(rules.get('load_mass_source'), str) or not rules.get('load_mass_source'):
        gaps_for_candidate.append(_gap('load_duration_missing',
                                        'no configured load/unload duration source (工装/工具资料缺失)', refs=refs))
        field_sources['load_s'] = _provenance('load_s', None)
        field_sources['unload_s'] = _provenance('unload_s', None)
    days = demand['days']
    if days and all(day.get('date_iso') for day in days):
        field_sources['release_date'] = _provenance('release_date', 'field:day header date')
    else:
        gaps_for_candidate.append(_gap('release_date_missing',
                                        'one or more day headers carry no usable date (see day anomalies)',
                                        refs=refs))
        field_sources['release_date'] = _provenance('release_date', None)
    gaps_for_candidate.append(_gap('clock_time_missing',
                                    'slot labels are not clock times; no release/due time-of-day source exists',
                                    refs=refs))
    field_sources['release_s'] = _provenance('release_s', None)
    field_sources['due_s'] = _provenance('due_s', None)

    # --- resources (工装流 / 工具共享池) are explicitly deferred
    gaps_for_candidate.append(_gap('resource_pool_missing',
                                    '工装流 and shared tool pool data are not available; no carrier tool or vehicle '
                                    'fleet can be bound', refs=refs))
    field_sources['carrier_tool_id'] = _provenance('carrier_tool_id', None)
    field_sources['vehicle_fleet'] = _provenance('vehicle_fleet', None)

    for gap in gaps_for_candidate:
        gap['candidate_id'] = candidate_id
        gap['demand_id'] = demand['demand_id']
    gaps.extend(gaps_for_candidate)
    status = 'blocked_by_gaps' if gaps_for_candidate else 'complete'
    return {
        'candidate_id': candidate_id,
        'case_id': case['case_id'],
        'demand_id': demand['demand_id'],
        'plan_sheet': demand['plan_sheet'],
        'process_row': demand['process_row'],
        'process_name': demand['process_name'],
        'day_span': demand['day_span'],
        'days': demand['days'],
        'hour_windows': list(demand.get('hour_windows') or []),
        'cars': demand['cars'],
        'pickup_id': pickup['pickup_id'] if pickup else None,
        'delivery_id': pickup['delivery_id'] if pickup else None,
        'mass_kg': mass_kg,
        'mass_source': mass_source,
        'vehicle_types': vehicle_types,
        'field_provenance': list(field_sources.values()),
        'gaps': gaps_for_candidate,
        'status': status,
        'line_count': len(demand['lines']),
    }


def compile_inputs(plan: dict, bom: dict, mapping: Mapping, days: list[int] | None = None) -> dict:
    selected_days = _normalize_days(days)
    cases = [compile_case(case, mapping, plan, bom, days=selected_days) for case in mapping.plan_sheets]
    gaps = [gap for case in cases for gap in case['gaps']]
    all_candidates = [item for case in cases for item in case['delivery_candidates']]
    blocked = [item['candidate_id'] for item in all_candidates if item['status'] != 'complete']
    summary = {
        'case_count': len(cases),
        'demand_count': sum(len(case['material_demands']) for case in cases),
        'candidate_count': len(all_candidates),
        'candidate_blocked_count': len(blocked),
        'gap_count': len(gaps),
        'production_snapshot_ready': False,
        'production_snapshot_reason': ('real delivery candidates still lack location/time/resource bindings; '
                                        'a plant_transport snapshot requires an explicit --synthetic-overlay'),
        'gap_codes': dict(sorted(Counter(gap['code'] for gap in gaps).items())),
        'filtered_days': None if selected_days is None else list(selected_days),
    }
    if selected_days is None:
        summary['requested_days'] = None
    else:
        summary['requested_days'] = list(selected_days)
        summary['unmatched_requested_days'] = sorted(
            day for day in selected_days
            if not any(block['index'] == day for case in cases for block in case['day_blocks'])
        )
    return {
        'compiler': {
            'name': 'compile_delivery_input',
            'version': COMPILER_VERSION,
            'generated_at': _dt.datetime.now().astimezone().isoformat(timespec='seconds'),
            'mapping_sha256': _digest(mapping.raw),
            'inputs': {
                'plan': {'path': plan['path'], 'sha256': plan['sha256']},
                'bom': {'path': bom['path'], 'sha256': bom['sha256']},
            },
        },
        'cases': cases,
        'gaps': gaps,
        'summary': summary,
    }
