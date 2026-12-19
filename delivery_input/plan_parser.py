"""Parse the historical maintenance plan workbook into day blocks and process rows.

Contract highlights (from the Gemini review and 落实方案):
- Day spans come from the merged row-1 day header plus the row-2 date cell.  Text
  dates with parenthesised annotations are accepted; serial numbers use the Excel
  1900 system.  Nothing is inferred when a date is missing or broken.
- Broken formula caches (values degrading to 2..13), reversed dates, repeated day
  labels, wide (9-column) day blocks and incomplete slot labels are *retained* and
  reported as anomalies.
- Cross-day merged cells keep one source event plus its day span.
- Slot labels are kept verbatim and never reinterpreted as clock times.
- Free text, unknown car markers and move events are kept word for word.
"""
from __future__ import annotations

import datetime as _dt
import re

from .model import Anomaly, DayBlock, PlanSheet, ProcessRow, ScopeCell
from .xlsx import cell_map, col_to_index, index_to_col, load_workbook, merge_map, split_ref

_SERIAL_BASE = _dt.date(1899, 12, 30)
# Historical plans in this project run 2026-09..2026-12, so a cached formula value
# in 2..13 is unambiguously a broken cache, never a real date.
MIN_PLAUSIBLE_SERIAL = (_dt.date(2000, 1, 1) - _SERIAL_BASE).days
MAX_PLAUSIBLE_SERIAL = (_dt.date(2100, 1, 1) - _SERIAL_BASE).days
_TEXT_DATE_RE = re.compile(r'(\d{4})\s*[/年-]\s*(\d{1,2})\s*[/月-]\s*(\d{1,2})')
_ANNOTATION_RE = re.compile(r'[（(]([^）)]*)[）)]')
_DAY_LABEL_RE = re.compile(r'第\s*(\d+)\s*[天日]')
_SHORT_DAY_RE = re.compile(r'(?:D(?:AY)?\s*)?([1-9]\d{0,2})(?:\.0+)?(?:天|日)?', re.I)
_CAR_PREFIX_RE = re.compile(r'^(?:0?[1-9]|[1-9]\d)\s*-(.*)$')
_DATE_KINDS = ('serial', 'text', 'formula_cache_broken', 'empty', 'invalid')


def _parse_date(cell: dict | None) -> tuple[str | None, str | None, str, str | None]:
    """Return (raw, iso, kind, formula)."""
    if cell is None or cell.get('value') in (None, ''):
        return (None, None, 'empty', (cell or {}).get('formula'))
    raw = str(cell['value']).strip()
    formula = cell.get('formula')
    match = _TEXT_DATE_RE.search(raw)
    if match:
        year, month, day = (int(part) for part in match.groups())
        try:
            return (raw, _dt.date(year, month, day).isoformat(), 'text', formula)
        except ValueError:
            return (raw, None, 'invalid', formula)
    if re.fullmatch(r'-?\d+(\.0+)?', raw):
        serial = int(float(raw))
        plausible = MIN_PLAUSIBLE_SERIAL <= serial <= MAX_PLAUSIBLE_SERIAL
        if formula is not None and not plausible:
            return (raw, None, 'formula_cache_broken', formula)
        if plausible:
            return (raw, (_SERIAL_BASE + _dt.timedelta(days=serial)).isoformat(), 'serial', formula)
        return (raw, None, 'invalid', formula)
    return (raw, None, 'invalid', formula)


def _day_number(text: str | None) -> int | None:
    match = _DAY_LABEL_RE.search(text or '')
    return int(match.group(1)) if match else None


def header_blocks(sheet: dict) -> list[DayBlock]:
    """Row-1 merged ranges carrying a 第N天 label, in column order."""
    merged = merge_map(sheet)
    cells = cell_map(sheet)
    blocks: list[DayBlock] = []
    seen: set[tuple[str, str]] = set()
    for (col, row), cell in sorted(cells.items(), key=lambda item: (col_to_index(item[0][0]), item[0][1])):
        if row != 1:
            continue
        text = str(cell.get('value') or '').strip()
        number = _day_number(text)
        if number is None:
            # A bare day number is meaningful only in the schedule area of
            # a process table, not in an unrelated numeric worksheet.
            short = _SHORT_DAY_RE.fullmatch(text)
            if (not short or col_to_index(col) < 7 or
                    '工序' not in str((cells.get(('B', 1)) or {}).get('value') or '')):
                continue
            number = int(short[1])
        span = merged.get((col, row))
        end_col = col
        if span is not None and span[1] == 1:
            end_col = span[0]
        if (col, end_col) in seen:
            continue
        seen.add((col, end_col))
        blocks.append(DayBlock(
            index=0,
            label_raw=text,
            label_number=number,
            start_col=col,
            end_col=end_col,
            width=col_to_index(end_col) - col_to_index(col) + 1,
            date_raw=None,
            date_iso=None,
            date_kind='empty',
            formula=None,
            slots=[],
        ))
    blocks.sort(key=lambda block: col_to_index(block.start_col))
    for position, block in enumerate(blocks, start=1):
        block.index = position
    return blocks


def _fill_dates(blocks: list[DayBlock], sheet: dict, has_date_row: bool = True) -> None:
    cells = cell_map(sheet)
    previous_iso: str | None = None
    seen_labels: dict[int, str] = {}
    seen_dates: dict[str, str] = {}
    for block in blocks:
        raw, iso, kind, formula = _parse_date(cells.get((block.start_col, 2)) if has_date_row else None)
        block.date_raw, block.date_iso, block.date_kind, block.formula = raw, iso, kind, formula
        label_ref = f'{block.start_col}1'
        date_ref = f'{block.start_col}2'
        if block.label_number is not None:
            if block.label_number in seen_labels:
                block.anomalies.append(Anomaly(
                    code='day_label_duplicate',
                    message=f'day label 第{block.label_number}天 repeats {seen_labels[block.label_number]}',
                    refs=[label_ref, seen_labels[block.label_number]],
                ))
            else:
                seen_labels[block.label_number] = label_ref
            if block.label_number != block.index:
                block.anomalies.append(Anomaly(
                    code='day_label_position_mismatch',
                    message=f'第{block.label_number}天 sits at block position {block.index}',
                    refs=[label_ref],
                ))
        if kind == 'formula_cache_broken':
            block.anomalies.append(Anomaly(
                code='formula_cache_broken',
                message=(f'cached value {raw!r} is not a plausible date; the formula is kept and '
                         'no replacement date is inferred'),
                refs=[date_ref],
                severity='error',
            ))
        elif kind == 'empty':
            block.anomalies.append(Anomaly(
                code='date_missing', message='no date in the day header; no substitute date is inferred',
                refs=[date_ref], severity='error'))
        elif kind == 'invalid':
            block.anomalies.append(Anomaly(
                code='date_invalid', message=f'date cell not parseable: {raw!r}', refs=[date_ref], severity='error'))
        if iso is not None:
            if previous_iso is not None and iso < previous_iso:
                block.anomalies.append(Anomaly(
                    code='date_backwards',
                    message=f'date {iso} precedes the previous block date {previous_iso}; kept as-is',
                    refs=[date_ref], severity='error'))
            if iso in seen_dates:
                block.anomalies.append(Anomaly(
                    code='date_duplicate', message=f'date {iso} already used by {seen_dates[iso]}', refs=[date_ref]))
            else:
                seen_dates[iso] = date_ref
            previous_iso = iso
        if block.width not in (8,):
            block.anomalies.append(Anomaly(
                code='day_width_nonstandard',
                message=f'day block {block.start_col}:{block.end_col} is {block.width} columns wide (usual 8)',
                refs=[f'{block.start_col}1:{block.end_col}1'],
            ))


def _fill_slots(blocks: list[DayBlock], sheet: dict, slot_row: int = 3) -> None:
    cells = cell_map(sheet)
    for block in blocks:
        slots: list[str] = []
        missing: list[str] = []
        for column in range(col_to_index(block.start_col), col_to_index(block.end_col) + 1):
            letter = index_to_col(column)
            cell = cells.get((letter, slot_row))
            value = None if cell is None else cell.get('value')
            if value in (None, ''):
                missing.append(f'{letter}{slot_row}')
                slots.append('')
            else:
                slots.append(str(value).strip())
        block.slots = slots
        if missing:
            block.anomalies.append(Anomaly(
                code='slot_labels_incomplete',
                message=(f'{len(missing)}/{block.width} slot labels absent; positions stay column-bound '
                         'and are never read as clock time'),
                refs=missing[:8],
            ))


def day_columns(blocks: list[DayBlock]) -> dict[str, DayBlock]:
    lookup: dict[str, DayBlock] = {}
    for block in blocks:
        for column in range(col_to_index(block.start_col), col_to_index(block.end_col) + 1):
            lookup[index_to_col(column)] = block
    return lookup


def _car_scope(text: str) -> tuple[list[int], bool, list[str], str]:
    """Return (cars, unknown_marker, annotations, status)."""
    annotations = [item.strip() for item in _ANNOTATION_RE.findall(text) if item.strip()]
    body = _ANNOTATION_RE.sub('', text).strip()
    if not body:
        return ([], False, annotations, 'free_text')
    if '迁车' in body:
        return ([], False, annotations, 'move_event')
    match = _CAR_PREFIX_RE.match(body)
    if not match:
        return ([], False, annotations, 'free_text')
    tail = match.group(1).strip()
    unknown = False
    if tail.startswith('/') or '//' in tail:
        unknown = True
        tail = tail.lstrip('/')
    cars: list[int] = []
    for token in re.split(r'[/、,，\s]+', tail):
        if not token:
            unknown = True
            continue
        if not re.fullmatch(r'\d+', token):
            return ([], False, annotations, 'free_text')
        value = int(token)
        if not 1 <= value <= 12:
            return ([], False, annotations, 'free_text')
        cars.append(value)
    if not cars:
        return ([], True, annotations, 'cars_with_unknown')
    return (cars, unknown, annotations, 'cars_with_unknown' if unknown else 'cars')


def _scope_cell(
    cell: dict,
    ref: str,
    lookup: dict[str, DayBlock],
    merge_ref: str | None,
    blocks: list[DayBlock] | None = None,
) -> ScopeCell:
    text = str(cell.get('value') or '').strip()
    start_col, _ = split_ref(ref)
    end_col = start_col
    start_block = lookup[start_col]
    end_block = start_block
    if merge_ref:
        end_letter, _ = split_ref(merge_ref.split(':')[1])
        end_col = end_letter
        end_block = lookup.get(end_letter, start_block)

    start_hour = max(1, col_to_index(start_col) - col_to_index(start_block.start_col) + 1)
    end_hour = max(1, col_to_index(end_col) - col_to_index(end_block.start_col) + 1)
    duration_hours = max(1, col_to_index(end_col) - col_to_index(start_col) + 1)
    start_slot_label = (start_block.slots[start_hour - 1]
                        if 1 <= start_hour <= len(start_block.slots) else None)
    end_slot_label = (end_block.slots[end_hour - 1]
                      if 1 <= end_hour <= len(end_block.slots) else None)

    daily_slices: list[dict] = []
    for d_idx in range(start_block.index, end_block.index + 1):
        if blocks and 1 <= d_idx <= len(blocks):
            blk = blocks[d_idx - 1]
        elif d_idx == start_block.index:
            blk = start_block
        else:
            blk = end_block
        sh = start_hour if d_idx == start_block.index else 1
        eh = end_hour if d_idx == end_block.index else max(1, blk.width)
        daily_slices.append({
            'day_index': d_idx,
            'day_label': blk.label_raw,
            'date_iso': blk.date_iso,
            'date_kind': blk.date_kind,
            'start_hour': sh,
            'end_hour': eh,
            'hours': max(1, eh - sh + 1),
        })

    cars, unknown, annotations, status = _car_scope(text)
    return ScopeCell(
        ref=ref,
        text=text,
        day_index=start_block.index,
        day_label=start_block.label_raw,
        end_day_index=end_block.index,
        end_day_label=end_block.label_raw,
        cars=cars,
        unknown_car_marker=unknown,
        annotations=annotations,
        parse_status=status,
        merge_ref=merge_ref,
        start_col=start_col,
        end_col=end_col,
        start_hour=start_hour,
        end_hour=end_hour,
        start_slot_label=start_slot_label,
        end_slot_label=end_slot_label,
        duration_hours=duration_hours,
        daily_slices=daily_slices,
    )


def _region_rows(cells: dict, rows: range) -> dict[int, str]:
    """Rows whose B holds a region/area title and that carry no work-item text."""
    regions: dict[int, str] = {}
    for row in rows:
        name = (cells.get(('B', row)) or {}).get('value')
        station = (cells.get(('C', row)) or {}).get('value')
        work = (cells.get(('D', row)) or {}).get('value')
        if name in (None, ''):
            continue
        if station not in (None, '') or work not in (None, ''):
            continue
        regions[row] = str(name).strip()
    return regions


def _process_rows(sheet_name: str, sheet: dict, blocks: list[DayBlock], first_row: int = 4) -> tuple[list[ProcessRow], list[dict]]:
    cells = cell_map(sheet)
    merged = merge_map(sheet)
    lookup = day_columns(blocks)
    last_column = col_to_index(blocks[-1].end_col) if blocks else 6
    max_row = max((row for _, row in cells), default=3)
    region_rows = _region_rows(cells, range(first_row, max_row + 1))
    processes: list[ProcessRow] = []
    regions: list[dict] = []
    current_region: str | None = None
    for row in range(first_row, max_row + 1):
        if row in region_rows and not any((cells.get((col, row)) or {}).get('value') for col in lookup):
            current_region = region_rows[row]
            regions.append({'row': row, 'title': current_region, 'ref': f'B{row}'})
            continue
        name = (cells.get(('B', row)) or {}).get('value')
        if name in (None, ''):
            continue
        serial = (cells.get(('A', row)) or {}).get('value')
        station = (cells.get(('C', row)) or {}).get('value')
        work = (cells.get(('D', row)) or {}).get('value')
        car_type = (cells.get(('E', row)) or {}).get('value')
        owner = (cells.get(('F', row)) or {}).get('value')
        process = ProcessRow(
            plan_sheet=sheet_name,
            row=row,
            serial_raw=None if serial in (None, '') else str(serial).strip(),
            name=str(name).strip(),
            workstation=None if station in (None, '') else str(station).strip(),
            work_item=None if work in (None, '') else str(work).strip(),
            car_type_raw=None if car_type in (None, '') else str(car_type).strip(),
            owner_raw=None if owner in (None, '') else str(owner).strip(),
            region_title=current_region,
        )
        if process.serial_raw == '节点':
            process.anomalies.append(Anomaly(
                code='milestone_row',
                message='row marked 节点 (milestone move), not a work process; no demand is generated',
                refs=[f'A{row}'],
            ))
        if process.serial_raw is None and process.work_item is not None:
            process.anomalies.append(Anomaly(
                code='serial_missing',
                message='process row carries no 序号; kept by source row reference',
                refs=[f'B{row}'],
            ))
        if process.region_title is None:
            process.anomalies.append(Anomaly(
                code='region_title_absent',
                message='no preceding region header; region_title stays null',
                refs=[f'B{row}'],
            ))
        for column in range(7, last_column + 1):
            letter = index_to_col(column)
            if letter not in lookup:
                continue
            cell = cells.get((letter, row))
            if cell is None or cell.get('value') in (None, ''):
                continue
            span = merged.get((letter, row))
            merge_ref = None
            if span is not None:
                merge_ref = span[2]
                if span[1] != row:
                    continue  # a vertically merged block is recorded at its top row only
            scope = _scope_cell(cell, f'{letter}{row}', lookup, merge_ref, blocks)
            process.scopes.append(scope)
            if scope.parse_status == 'cars_with_unknown':
                process.anomalies.append(Anomaly(
                    code='unknown_car_marker',
                    message=f'{scope.ref} uses an unknown/irregular car marker: {scope.text!r}',
                    refs=[scope.ref],
                ))
            elif scope.parse_status == 'free_text':
                process.anomalies.append(Anomaly(
                    code='free_text_scope',
                    message=f'{scope.ref} is free text and is not auto-mapped to cars: {scope.text[:80]!r}',
                    refs=[scope.ref],
                ))
            elif scope.parse_status == 'move_event':
                process.anomalies.append(Anomaly(
                    code='move_event',
                    message=f'{scope.ref} records a move event: {scope.text!r}',
                    refs=[scope.ref],
                ))
            if merge_ref and scope.end_day_index != scope.day_index:
                process.anomalies.append(Anomaly(
                    code='cross_day_merge',
                    message=(f'{scope.ref} spans {scope.day_label}..{scope.end_day_label} '
                             f'({scope.day_index}->{scope.end_day_index}); one source event kept'),
                    refs=[scope.ref, merge_ref],
                ))
        if not process.scopes:
            process.anomalies.append(Anomaly(
                code='schedule_empty',
                message='no schedule cell in this row; day span cannot be derived from the row',
                refs=[f'B{row}'],
            ))
        processes.append(process)
    return processes, regions


def parse_plan(path: str, sheet_names: list[str] | None = None) -> dict:
    """Parse the plan workbook, keeping every anomaly verbatim."""
    workbook = load_workbook(path)
    wanted = set(sheet_names or [])
    sheets = []
    for sheet in workbook['sheets']:
        if wanted and sheet['name'] not in wanted:
            continue
        blocks = header_blocks(sheet)
        if not blocks:
            continue
        # A generic template may omit the date row or both header rows.
        # Keep the actual worksheet row numbers, including the first operation.
        cells = cell_map(sheet)
        first_row = next((r for r in (2, 3) if (cells.get(('B', r)) or {}).get('value')), 4)
        start = col_to_index(blocks[0].start_col)
        shifted_slots = first_row > 2 and blocks[0].width >= 2 and all(
            str((cells.get((index_to_col(start + i), 2)) or {}).get('value') or '').upper()
            in (str(i + 1), f'H{i + 1}') for i in (0, 1))
        _fill_dates(blocks, sheet, first_row > 2 and not shifted_slots)
        slot_row = 2 if shifted_slots else 3
        if slot_row < first_row:
            _fill_slots(blocks, sheet, slot_row)
        processes, regions = _process_rows(sheet['name'], sheet, blocks, first_row)
        anomalies = [item for block in blocks for item in block.anomalies]
        anomalies.extend(item for process in processes for item in process.anomalies)
        sheets.append(PlanSheet(
            name=sheet['name'],
            visible=sheet.get('state', 'visible') == 'visible',
            day_blocks=blocks,
            processes=processes,
            regions=regions,
            anomalies=anomalies,
        ))
    return {
        'path': workbook['path'],
        'sha256': workbook['sha256'],
        'source_unchanged': workbook['source_unchanged'],
        'sheets': sheets,
    }


def shift_slot_window_s(
    start_hour: int,
    end_hour: int,
    *,
    am_slots: int = 4,
    hour_s: int = 3600,
    lunch_break_s: int = 5400,
    lead_time_s: int = 900,
) -> dict[str, int | bool]:
    """Convert 1-based intra-day slot span [start_hour, end_hour] under 4+4+lunch shift model."""
    sh = max(1, int(start_hour))
    eh = max(sh, int(end_hour))
    am_offset = 0 if sh <= am_slots else lunch_break_s
    pm_offset = 0 if eh <= am_slots else lunch_break_s
    work_start_s = (sh - 1) * hour_s + am_offset
    work_end_s = eh * hour_s + pm_offset
    delivery_release_s = max(0, work_start_s - lead_time_s)
    return {
        'start_hour': sh,
        'end_hour': eh,
        'work_start_s': work_start_s,
        'work_end_s': work_end_s,
        'preferred_ready_by_s': work_start_s,
        'delivery_release_s': delivery_release_s,
        'delivery_due_s': work_end_s,
        'crosses_lunch': bool(sh <= am_slots < eh),
    }


def extract_hourly_plan(plan_sheet: PlanSheet, shift_cfg: dict | None = None) -> dict:
    """Break a PlanSheet down into a full-horizon day calendar and hour-level events."""
    cfg = shift_cfg or {}
    am_slots = int(cfg.get('am_slots', 4))
    hour_s = int(cfg.get('hour_s', 3600))
    lunch_break_s = int(cfg.get('lunch_break_s', 5400))
    lead_time_s = int(cfg.get('lead_time_s', 900))

    day_proc_rows: dict[int, set[int]] = {b.index: set() for b in plan_sheet.day_blocks}
    day_event_counts: dict[int, int] = {b.index: 0 for b in plan_sheet.day_blocks}
    hourly_events: list[dict] = []

    for proc in plan_sheet.processes:
        for sc in proc.scopes:
            slices = sc.daily_slices or [{
                'day_index': sc.day_index,
                'day_label': sc.day_label,
                'date_iso': (plan_sheet.day_blocks[sc.day_index - 1].date_iso
                             if 1 <= sc.day_index <= len(plan_sheet.day_blocks) else None),
                'date_kind': (plan_sheet.day_blocks[sc.day_index - 1].date_kind
                              if 1 <= sc.day_index <= len(plan_sheet.day_blocks) else 'empty'),
                'start_hour': sc.start_hour,
                'end_hour': sc.end_hour,
                'hours': sc.duration_hours,
            }]
            for sl in slices:
                d_idx = int(sl['day_index'])
                win = shift_slot_window_s(
                    int(sl['start_hour']),
                    int(sl['end_hour']),
                    am_slots=am_slots,
                    hour_s=hour_s,
                    lunch_break_s=lunch_break_s,
                    lead_time_s=lead_time_s,
                )
                day_proc_rows.setdefault(d_idx, set()).add(proc.row)
                day_event_counts[d_idx] = day_event_counts.get(d_idx, 0) + 1
                hourly_events.append({
                    'plan_sheet': plan_sheet.name,
                    'process_row': proc.row,
                    'serial_raw': proc.serial_raw,
                    'process_name': proc.name,
                    'workstation': proc.workstation,
                    'region_title': proc.region_title,
                    'car_type_raw': proc.car_type_raw,
                    'owner_raw': proc.owner_raw,
                    'day_index': d_idx,
                    'day_label': sl['day_label'],
                    'date_iso': sl.get('date_iso'),
                    'date_kind': sl.get('date_kind'),
                    'start_hour': int(sl['start_hour']),
                    'end_hour': int(sl['end_hour']),
                    'hours': int(sl['hours']),
                    'cars': list(sc.cars),
                    'parse_status': sc.parse_status,
                    'annotations': list(sc.annotations),
                    'source_ref': sc.ref,
                    'merge_ref': sc.merge_ref,
                    'text': sc.text,
                    'time_window': win,
                })

    hourly_events.sort(key=lambda e: (e['day_index'], e['start_hour'], e['end_hour'], e['process_row']))

    calendar_days = []
    for block in plan_sheet.day_blocks:
        calendar_days.append({
            'day_index': block.index,
            'label_raw': block.label_raw,
            'label_number': block.label_number,
            'date_raw': block.date_raw,
            'date_iso': block.date_iso,
            'date_kind': block.date_kind,
            'width': block.width,
            'anomaly_codes': [a.code for a in block.anomalies],
            'active_process_count': len(day_proc_rows.get(block.index, set())),
            'hourly_event_count': day_event_counts.get(block.index, 0),
        })

    return {
        'plan_sheet': plan_sheet.name,
        'day_block_count': len(plan_sheet.day_blocks),
        'process_count': len(plan_sheet.processes),
        'hourly_event_count': len(hourly_events),
        'calendar_days': calendar_days,
        'hourly_events': hourly_events,
    }
