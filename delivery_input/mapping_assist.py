"""Read-only mapping assistant: 工序 ↔ BOM candidate suggestions + day pilots.

Purpose
-------
The compiler only accepts explicitly configured mapping anchors, which is the
right safety property but leaves the reviewer with the question "which of the
100+ scheduled processes could be mapped next?".  This module answers that
question *without touching the authoritative mapping*:

* every active process (a process that owns at least one schedule cell) is put in
  exactly one of four buckets:
  - ``already_mapped``          the current ``mapping.json`` already anchors it;
  - ``exact_name_candidates``   unanchored, but its name equals a BOM node name;
  - ``fuzzy_candidates``        no exact name; top-3 similar BOM nodes, always
                                ``confirmed=false``;
  - ``unmatched_or_non_material`` no BOM candidate, or a move/region/milestone
                                row that carries no material package;
* every BOM candidate is described by sheet, level-2 branch, row, code, name,
  material line count (target row + descendants) and unit distribution, so the
  reviewer can judge it without opening the workbook;
* per ``(plan_sheet, day_index)`` a pilot score ranks the days that would make
  the most informative first real single-day pilot.

Hard rules
----------
* Suggestions are **never** written into ``mapping.json``; ``confirmed`` is
  ``false`` for every candidate and the report says so explicitly.
* Nothing is guessed: no location, load mass, vehicle type, duration or quantity
  is invented; quantities stay per node as written.
* Sources are read only; SHA-256 is compared before and after the scan.
"""
from __future__ import annotations

import datetime as _dt
import difflib
import json
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

from .bom_parser import unit_kind
from .mapping import Mapping
from .xlsx import sha256_file

ASSIST_VERSION = '1.0.0'
DEFAULT_FUZZY_CUTOFF = 0.55
MAX_FUZZY_CANDIDATES = 3
DEFAULT_PILOT_TOP_N = 10
CLASSES = (
    'already_mapped',
    'exact_name_candidates',
    'fuzzy_candidates',
    'unmatched_or_non_material',
)
DATE_ANOMALY_CODES = (
    'formula_cache_broken',
    'date_missing',
    'date_invalid',
    'date_backwards',
    'date_duplicate',
    'day_label_duplicate',
    'day_label_position_mismatch',
)
_MOVE_ONLY_STATUSES = {'move_event'}


def normalize_name(text: str | None) -> str:
    """NFKC + remove all whitespace, so a cell's line breaks never hide a match."""
    if not text:
        return ''
    return ''.join(unicodedata.normalize('NFKC', str(text)).split())


def _descendants(nodes: list, position: int) -> list:
    node = nodes[position]
    out = []
    for later in nodes[position + 1:]:
        if later.level <= node.level:
            break
        out.append(later)
    return out


def _node_records(bom: dict) -> list[dict]:
    """One record per BOM node with its descendant lines (source order)."""
    records: list[dict] = []
    for entry in bom['sheets']:
        nodes = entry['nodes']
        for position, node in enumerate(nodes):
            records.append({'node': node, 'descendants': _descendants(nodes, position)})
    return records


def describe_candidate(record: dict) -> dict:
    """Describe one BOM node as a mapping candidate (never a confirmed mapping)."""
    node = record['node']
    lines = [node] + list(record['descendants'])
    units = Counter(item.unit if item.unit not in (None, '') else '<none>' for item in lines)
    return {
        'bom_sheet': node.sheet,
        'l2_code': node.l2_code,
        'l2_name': node.l2_name,
        'row': node.row,
        'code': node.code,
        'name': node.name,
        'level': node.level,
        'qty': node.qty,
        'unit': node.unit,
        'unit_kind': unit_kind(node.unit),
        'material_line_count': len(lines),
        'unit_distribution': dict(sorted(units.items())),
        'material_line_note': '目标节点本身 + 其全部子孙节点（按 BOM 点号缩进层级），数量按原值记录',
        'confirmed': False,
        'requires_human_confirmation': True,
    }


def _mapping_targets(mapping: Mapping, plan_sheet: str, row: int) -> list[dict]:
    rule = mapping.instance_for(plan_sheet, row)
    if rule is None:
        return []
    return [
        {
            'bom_sheet': target.bom_sheet,
            'l2_code': target.l2_code,
            'target_code': target.target_code,
            'quantity_mode': target.quantity_mode,
            'unit_rule': target.unit_rule,
            'include_descendants': target.include_descendants,
        }
        for target in rule.targets
    ]


def _scope_statuses(process) -> list[str]:
    return sorted({scope.parse_status for scope in process.scopes})


def _process_days(process) -> list[int]:
    days: set[int] = set()
    for scope in process.scopes:
        days.update(range(scope.day_index, scope.end_day_index + 1))
    return sorted(days)


def _process_cars(process, day: int | None = None) -> list[int]:
    cars: set[int] = set()
    for scope in process.scopes:
        if day is not None and not scope.day_index <= day <= scope.end_day_index:
            continue
        cars.update(scope.cars)
    return sorted(cars)


def _is_non_material(process) -> tuple[bool, str | None]:
    if process.serial_raw == '节点':
        return (True, 'milestone_row')
    statuses = set(_scope_statuses(process))
    if statuses and statuses <= _MOVE_ONLY_STATUSES:
        return (True, 'move_event_only')
    if statuses and statuses <= {'free_text'}:
        return (True, 'free_text_only')
    return (False, None)


def _classify_process(plan_sheet, process, mapping, name_index, cutoff: float) -> dict:
    base = {
        'plan_sheet': plan_sheet,
        'row': process.row,
        'process_name': process.name,
        'serial_raw': process.serial_raw,
        'workstation': process.workstation,
        'work_item': process.work_item,
        'car_type_raw': process.car_type_raw,
        'region_title': process.region_title,
        'day_indices': _process_days(process),
        'cars': _process_cars(process),
        'scope_statuses': _scope_statuses(process),
        'scope_count': len(process.scopes),
        'candidates': [],
        'matched_by': 'none',
        'reason': None,
        'confirmed': False,
    }
    targets = _mapping_targets(mapping, plan_sheet, process.row)
    if targets:
        base.update({'classification': 'already_mapped', 'matched_by': 'mapping_instance',
                     'mapping_targets': targets})
        return base

    non_material, reason = _is_non_material(process)
    if non_material:
        base.update({'classification': 'unmatched_or_non_material', 'reason': reason})
        return base

    key = normalize_name(process.name)
    exact = name_index['exact'].get(key, []) if key else []
    if exact:
        # A level-2 branch node can legitimately carry the same name as a leaf
        # package (the current mapping maps 贯通道检修 to the branch itself), so
        # both are offered; the deeper, tighter node is listed first.
        exact = sorted(exact, key=lambda record: (-record['node'].level, record['node'].sheet,
                                                  record['node'].row))
        base.update({
            'classification': 'exact_name_candidates',
            'matched_by': 'exact_name',
            'candidates': [describe_candidate(record) for record in exact],
            'ambiguous': len(exact) > 1,
            'reason': ('same name in several BOM branches/levels; pick the branch by car type'
                       if len(exact) > 1 else None),
        })
        return base

    scored: list[tuple[float, dict]] = []
    for record in name_index['records']:
        node_key = record['key']
        if not node_key:
            continue
        ratio = difflib.SequenceMatcher(None, key, node_key).ratio()
        if ratio > 0:
            scored.append((ratio, record))
    # One candidate per distinct BOM name keeps the top-3 informative: repeating
    # 客室空调机组 across four car branches would hide the other two suggestions.
    # Branch choice for a same-name node stays visible in exact_name_candidates.
    best_by_name: dict[str, tuple[float, dict]] = {}
    for ratio, record in scored:
        current = best_by_name.get(record['key'])
        if current is None or ratio > current[0]:
            best_by_name[record['key']] = (ratio, record)
    ranked = sorted(best_by_name.values(),
                    key=lambda item: (-item[0], item[1]['node'].sheet, item[1]['node'].row))
    kept = [(ratio, record) for ratio, record in ranked if ratio >= cutoff][:MAX_FUZZY_CANDIDATES]
    if kept:
        candidates = []
        for ratio, record in kept:
            candidate = describe_candidate(record)
            candidate.update({'similarity': round(ratio, 4), 'confirmed': False,
                              'match_kind': 'fuzzy_name'})
            candidates.append(candidate)
        base.update({
            'classification': 'fuzzy_candidates',
            'matched_by': 'fuzzy_name',
            'candidates': candidates,
            'ambiguous': len({(item['bom_sheet'], item['l2_code'], item['code']) for item in candidates}) > 1,
            'reason': f'no exact name; top-{len(candidates)} distinct names by similarity (cutoff {cutoff})',
        })
        return base

    best = ranked[0][0] if ranked else 0.0
    base.update({
        'classification': 'unmatched_or_non_material',
        'reason': 'no_bom_candidate',
        'best_similarity_below_cutoff': round(best, 4),
    })
    return base


def _name_index(bom: dict) -> dict:
    """Index BOM nodes by normalized name; the level-1 project root is not a package."""
    records = [record for record in _node_records(bom) if record['node'].level >= 2]
    exact: dict[str, list[dict]] = {}
    for record in records:
        key = normalize_name(record['node'].name)
        record['key'] = key
        if key:
            exact.setdefault(key, []).append(record)
    return {'records': records, 'exact': exact}


def _day_blocks(plan: dict) -> list[dict]:
    blocks: list[dict] = []
    for sheet in plan['sheets']:
        for block in sheet.day_blocks:
            blocks.append({'sheet': sheet, 'block': block})
    return blocks


def _day_pilot_entry(sheet, block, classification_by_row: dict[int, dict], processes_by_row: dict) -> dict:
    day = block.index
    active_rows = []
    mapped_rows = []
    exact_rows = []
    fuzzy_rows = []
    non_material_rows = []
    cars: set[int] = set()
    workstations: set[str] = set()
    for process in sheet.processes:
        if not any(scope.day_index <= day <= scope.end_day_index for scope in process.scopes):
            continue
        entry = classification_by_row.get(process.row)
        if entry is None:
            continue
        active_rows.append(process.row)
        cars.update(_process_cars(process, day))
        if process.workstation:
            workstations.add(process.workstation)
        bucket = entry['classification']
        if bucket == 'already_mapped':
            mapped_rows.append(process.row)
        elif bucket == 'exact_name_candidates':
            exact_rows.append(process.row)
        elif bucket == 'fuzzy_candidates':
            fuzzy_rows.append(process.row)
        else:
            non_material_rows.append(process.row)

    date_anomalies = [
        {'code': item.code, 'message': item.message, 'severity': item.severity}
        for item in block.anomalies if item.code in DATE_ANOMALY_CODES
    ]
    mappable = len(mapped_rows) + len(exact_rows) + len(fuzzy_rows)
    score = 4 * len(mapped_rows) + 2 * len(exact_rows) + 1 * len(fuzzy_rows)
    if block.date_iso is None:
        score -= 10
    score -= 2 * len(date_anomalies)
    return {
        'plan_sheet': sheet.name,
        'day_index': day,
        'day_label': block.label_raw,
        'date_iso': block.date_iso,
        'date_raw': block.date_raw,
        'date_kind': block.date_kind,
        'date_anomaly': bool(date_anomalies) or block.date_iso is None,
        'date_anomalies': date_anomalies,
        'active_process_count': len(active_rows),
        'mappable_process_count': mappable,
        'already_mapped_count': len(mapped_rows),
        'exact_candidate_count': len(exact_rows),
        'fuzzy_candidate_count': len(fuzzy_rows),
        'non_material_count': len(non_material_rows),
        'pilot_score': score,
        'pilot_score_breakdown': '4*already_mapped + 2*exact - 1*fuzzy - 2*date_anomaly (-10 when no date)',
        'active_process_rows': sorted(active_rows),
        'mapped_processes': [
            {'row': row, 'process_name': processes_by_row[row].name,
             'classification': 'already_mapped'}
            for row in sorted(mapped_rows)
        ],
        'exact_candidate_processes': [
            {'row': row, 'process_name': processes_by_row[row].name,
             'classification': 'exact_name_candidates'}
            for row in sorted(exact_rows)
        ],
        'fuzzy_candidate_processes': [
            {'row': row, 'process_name': processes_by_row[row].name,
             'classification': 'fuzzy_candidates'}
            for row in sorted(fuzzy_rows)
        ],
        'non_material_processes': [
            {'row': row, 'process_name': processes_by_row[row].name,
             'classification': 'unmatched_or_non_material'}
            for row in sorted(non_material_rows)
        ],
        'workstations': sorted(workstations),
        'cars': sorted(cars),
    }


def _assign_unique_ranks(pilots: list[dict], pilot_top_n: int) -> None:
    """Rank days so one calendar day (both plan sheets) never fills the whole top-N.

    The two plan sheets describe the same calendar days, so a plain sort would put
    e.g. 01车 第11天 and 01车 (2) 第11天 back to back and waste pilot slots.  Each
    date therefore contributes its best-scoring sheet to the head of the ranking;
    the remaining same-date sheets follow afterwards and are flagged as
    alternatives so a reviewer still sees both cases.
    """
    ordered = sorted(pilots, key=lambda item: (
        item['date_iso'] or '9999-12-31',
        -item['pilot_score'],
        -item['mappable_process_count'],
        item['plan_sheet'],
        item['day_index'],
    ))
    primary: list[dict] = []
    primary_ids: set[int] = set()
    seen_dates: set[str | None] = set()
    by_date_best: dict[str | None, dict] = {}
    for item in ordered:
        key = item['date_iso']
        if key in seen_dates:
            continue
        seen_dates.add(key)
        by_date_best[key] = item
        primary.append(item)
        primary_ids.add(id(item))
    dupes = [item for item in ordered if id(item) not in primary_ids]
    primary.sort(key=lambda item: (-item['pilot_score'], -item['mappable_process_count'],
                                   item['date_iso'] or '9999-12-31', item['plan_sheet'],
                                   item['day_index']))
    dupes.sort(key=lambda item: (-item['pilot_score'], -item['mappable_process_count'],
                                 item['date_iso'] or '9999-12-31', item['plan_sheet'],
                                 item['day_index']))
    ranked = primary + dupes
    pilots[:] = ranked
    sheets_per_date: dict[str | None, set[str]] = {}
    for item in ranked:
        sheets_per_date.setdefault(item['date_iso'], set()).add(item['plan_sheet'])
    for rank, item in enumerate(ranked, start=1):
        item['rank'] = rank
        item['recommended'] = rank <= pilot_top_n
        item['same_date_other_sheets'] = sorted(sheets_per_date[item['date_iso']] - {item['plan_sheet']})
        item['primary_for_date'] = by_date_best.get(item['date_iso']) is item


def build_mapping_assist(plan: dict, bom: dict, mapping: Mapping, *,
                         fuzzy_cutoff: float = DEFAULT_FUZZY_CUTOFF,
                         pilot_top_n: int = DEFAULT_PILOT_TOP_N) -> dict:
    """Build the four-bucket candidate report plus the single-day pilot ranking."""
    if not 0.0 < fuzzy_cutoff <= 1.0:
        raise ValueError(f'fuzzy_cutoff must be in (0, 1], got {fuzzy_cutoff!r}')
    if pilot_top_n < 1:
        raise ValueError(f'pilot_top_n must be >= 1, got {pilot_top_n!r}')
    name_index = _name_index(bom)
    buckets: dict[str, list[dict]] = {name: [] for name in CLASSES}
    entries_by_sheet: dict[str, dict[int, dict]] = {}
    processes_by_sheet: dict[str, dict[int, Any]] = {}
    for sheet in plan['sheets']:
        entries_by_sheet[sheet.name] = {}
        processes_by_sheet[sheet.name] = {process.row: process for process in sheet.processes}
        for process in sheet.processes:
            if not process.scopes:
                continue  # only processes with schedule cells are "active"
            entry = _classify_process(sheet.name, process, mapping, name_index, fuzzy_cutoff)
            entries_by_sheet[sheet.name][process.row] = entry
            buckets[entry['classification']].append(entry)

    pilots = [
        _day_pilot_entry(item['sheet'], item['block'], entries_by_sheet[item['sheet'].name],
                         processes_by_sheet[item['sheet'].name])
        for item in _day_blocks(plan)
    ]
    _assign_unique_ranks(pilots, pilot_top_n)

    counts = {name: len(buckets[name]) for name in CLASSES}
    return {
        'assist_version': ASSIST_VERSION,
        'generated_at': _dt.datetime.now().astimezone().isoformat(timespec='seconds'),
        'inputs': {
            'plan': {'path': plan.get('path'), 'sha256': plan.get('sha256'),
                     'source_unchanged': plan.get('source_unchanged')},
            'bom': {'path': bom.get('path'), 'sha256': bom.get('sha256'),
                    'source_unchanged': bom.get('source_unchanged')},
            'mapping_version': mapping.raw.get('mapping_version'),
            'mapping_plan_sheets': [entry['sheet'] for entry in mapping.plan_sheets],
            'mapping_instance_count': len(mapping.instances),
        },
        'rules': {
            'normalization': 'NFKC + 去除全部空白后比较名称；不做同义词推断',
            'confirmed': '所有候选的 confirmed 恒为 false；本工具绝不写入正式 mapping.json',
            'exact_name': '工序名与 BOM 节点名在归一化后完全相等',
            'fuzzy_name': f'名称相似度 Top-{MAX_FUZZY_CANDIDATES}，阈值 {fuzzy_cutoff}，仅作人工复核线索',
            'material_line_count': '目标节点本身 + 全部子孙节点',
            'pilot_score': '4*已映射 + 2*精确同名 - 1*模糊 - 2*日期异常；无日期再 -10',
            'no_guessing': '不猜地点/载荷/时间/车型；数量按 BOM 原值，不做父子相乘',
        },
        'summary': {
            'plan_sheet_count': len(plan['sheets']),
            'bom_sheet_count': sum(1 for entry in bom['sheets'] if not entry.get('skipped')),
            'bom_node_count': len(name_index['records']),
            'day_block_count': len(pilots),
            'active_process_count': sum(counts.values()),
            'class_counts': counts,
            'exact_candidate_node_count': sum(len(item['candidates']) for item in buckets['exact_name_candidates']),
            'fuzzy_candidate_node_count': sum(len(item['candidates']) for item in buckets['fuzzy_candidates']),
            'recommended_day_count': min(pilot_top_n, len(pilots)),
        },
        'classes': buckets,
        'day_pilots': {
            'top_n': pilot_top_n,
            'total_day_blocks': len(pilots),
            'top': [item for item in pilots if item['recommended']],
            'all_ranked': [
                {key: item[key] for key in ('rank', 'plan_sheet', 'day_index', 'day_label', 'date_iso',
                                            'date_anomaly', 'pilot_score', 'active_process_count',
                                            'mappable_process_count', 'already_mapped_count',
                                            'exact_candidate_count', 'fuzzy_candidate_count',
                                            'non_material_count')}
                for item in pilots
            ],
        },
    }


def _md_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    lines = ['| ' + ' | '.join(headers) + ' |',
             '| ' + ' | '.join('---' for _ in headers) + ' |']
    for row in rows:
        lines.append('| ' + ' | '.join(cell.replace('|', '\\|') for cell in row) + ' |')
    return lines


def _fmt_candidate(candidate: dict) -> str:
    units = ', '.join(f'{unit}×{count}' for unit, count in candidate['unit_distribution'].items())
    branch = f"{candidate['l2_code'] or '-'} {candidate['l2_name'] or ''}".strip()
    similarity = f" ({candidate['similarity']:.3f})" if 'similarity' in candidate else ''
    return (f"r{candidate['row']} `{candidate['code'] or '-'}` {candidate['name']} "
            f"[{branch}] 明细 {candidate['material_line_count']} 行 / 单位 {units}{similarity}")


def render_markdown(report: dict, *, max_rows_per_class: int = 50) -> str:
    """Render the human-readable companion of ``mapping-candidates.json``."""
    summary = report['summary']
    counts = summary['class_counts']
    lines = ['# 工序 ↔ BOM 映射候选建议与单日试点推荐', '',
             f"- 生成时间：{report['generated_at']}",
             f"- 计划表：`{report['inputs']['plan']['path']}` (SHA-256 `{report['inputs']['plan']['sha256']}`)",
             f"- BOM：`{report['inputs']['bom']['path']}` (SHA-256 `{report['inputs']['bom']['sha256']}`)",
             f"- 现行 mapping 版本：`{report['inputs']['mapping_version']}`，"
             f"已登记实例 {report['inputs']['mapping_instance_count']} 条",
             '',
             '> 所有候选 `confirmed=false`；本工具只读、只建议，绝不写入正式 `mapping.json`。',
             '> 不猜地点/载荷/时间/车型；数量按 BOM 原值，不做父子逐层相乘。',
             '',
             '## 1. 总览', '']
    lines += _md_table(['分类', '数量', '说明'], [
        ['already_mapped', str(counts['already_mapped']), '现行 mapping 已登记（不再重复建议）'],
        ['exact_name_candidates', str(counts['exact_name_candidates']), '未登记但与 BOM 节点精确同名'],
        ['fuzzy_candidates', str(counts['fuzzy_candidates']), '无精确同名，Top-3 相似名称，需人工确认'],
        ['unmatched_or_non_material', str(counts['unmatched_or_non_material']),
         '无 BOM 候选 / 转场 / 自由文本 / 节点行'],
    ])
    lines += ['', f"活跃工序合计 **{summary['active_process_count']}** 条，"
                  f"BOM 节点 {summary['bom_node_count']} 个，日块 {summary['day_block_count']} 个。", '']

    lines += ['## 2. 已映射（现行 mapping 锚点）', '']
    rows = []
    for entry in report['classes']['already_mapped'][:max_rows_per_class]:
        targets = ', '.join(
            f"{target['bom_sheet']}|{target['l2_code']}|{target['target_code']}"
            for target in entry.get('mapping_targets') or []
        )
        rows.append([f"{entry['plan_sheet']}!{entry['row']}", entry['process_name'],
                     entry['workstation'] or '-', targets])
    lines += _md_table(['锚点', '工序', '班组', 'BOM 目标'], rows) if rows else ['（无）']

    lines += ['', '## 3. 精确同名候选（未登记）', '']
    rows = []
    for entry in report['classes']['exact_name_candidates'][:max_rows_per_class]:
        for candidate in entry['candidates']:
            rows.append([f"{entry['plan_sheet']}!{entry['row']}", entry['process_name'],
                         entry['workstation'] or '-', _fmt_candidate(candidate),
                         '是' if entry.get('ambiguous') else '否'])
    lines += _md_table(['来源行', '工序', '班组', 'BOM 候选', '多分支歧义'], rows) if rows else ['（无）']

    lines += ['', '## 4. 模糊候选（无精确同名，Top-3，confirmed=false）', '']
    rows = []
    for entry in report['classes']['fuzzy_candidates'][:max_rows_per_class]:
        for position, candidate in enumerate(entry['candidates'], start=1):
            rows.append([f"{entry['plan_sheet']}!{entry['row']}", entry['process_name'],
                         str(position), _fmt_candidate(candidate), '否'])
    lines += _md_table(['来源行', '工序', '序', 'BOM 候选', '已确认'], rows) if rows else ['（无）']

    lines += ['', '## 5. 未匹配 / 非物料行', '']
    rows = []
    for entry in report['classes']['unmatched_or_non_material'][:max_rows_per_class]:
        rows.append([f"{entry['plan_sheet']}!{entry['row']}", entry['process_name'],
                     entry['workstation'] or '-', entry['reason'] or '-',
                     ', '.join(entry['scope_statuses']) or '-'])
    lines += _md_table(['来源行', '工序', '班组', '原因', '排程格类型'], rows) if rows else ['（无）']

    lines += ['', f"## 6. 单日试点推荐 Top-{report['day_pilots']['top_n']}", '',
              f"共 {report['day_pilots']['total_day_blocks']} 个日块参与排序；"
              f"评分：{report['rules']['pilot_score']}。", '']
    rows = []
    for item in report['day_pilots']['top']:
        rows.append([
            str(item['rank']), item['plan_sheet'], f"第{item['day_index']}天", item['day_label'],
            item['date_iso'] or '（无日期）', '异常' if item['date_anomaly'] else '正常',
            str(item['active_process_count']), str(item['already_mapped_count']),
            str(item['exact_candidate_count']), str(item['fuzzy_candidate_count']),
            ', '.join(item['workstations']) or '-',
            ','.join(str(car) for car in item['cars']) or '-',
        ])
    lines += _md_table(['#', '计划表', '日序', '标签', '日期', '日期状态', '活跃工序',
                        '已映射', '精确同名', '模糊', '班组', '车位'], rows)

    lines += ['', '### 推荐日的可映射工序明细', '']
    for item in report['day_pilots']['top']:
        lines.append(f"#### 第 {item['rank']} 位 · {item['plan_sheet']} · 第{item['day_index']}天 "
                     f"{item['day_label']}（{item['date_iso'] or '无日期'}）")
        lines.append('')
        if item['date_anomalies']:
            lines.append('- 日期异常：' + '；'.join(
                f"{entry['code']}: {entry['message']}" for entry in item['date_anomalies']))
        for label, key in (('已映射', 'mapped_processes'),
                           ('精确同名候选', 'exact_candidate_processes'),
                           ('模糊候选', 'fuzzy_candidate_processes'),
                           ('非物料/未匹配', 'non_material_processes')):
            names = '、'.join(f"r{entry['row']} {entry['process_name']}" for entry in item[key]) or '（无）'
            lines.append(f'- {label}：{names}')
        lines.append('')
    return '\n'.join(lines).rstrip() + '\n'


def _json_write(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + '\n',
                    encoding='utf-8')


EXPECTED_SOURCES = {
    'plan': 'bffa8405a8e093d78a4c989991f64efd10a539d74e51e91a7c00e602ea978ea4',
    'bom': 'e87e2c2cad8bc5983450e8c3a8070cd7ca308a763b8c8efa1aa4f558275edd49',
}


def write_outputs(report: dict, out_dir: str | Path, *, source_hashes: dict) -> dict:
    """Write ``mapping-candidates.json`` / ``.md`` / ``source-hashes.json``."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    _json_write(out / 'mapping-candidates.json', report)
    (out / 'mapping-candidates.md').write_text(render_markdown(report), encoding='utf-8')
    _json_write(out / 'source-hashes.json', source_hashes)
    return {
        'mapping_candidates_json': str(out / 'mapping-candidates.json'),
        'mapping_candidates_md': str(out / 'mapping-candidates.md'),
        'source_hashes_json': str(out / 'source-hashes.json'),
    }


def run(plan, bom, mapping, out_dir: str | Path, *, plan_path: str | Path, bom_path: str | Path,
        mapping_path: str | Path, fuzzy_cutoff: float = DEFAULT_FUZZY_CUTOFF,
        pilot_top_n: int = DEFAULT_PILOT_TOP_N, process_dictionary: dict | None = None) -> dict:
    """Build the report, verify sources stayed untouched, then write the artifacts."""
    before = {
        'plan': sha256_file(plan_path),
        'bom': sha256_file(bom_path),
        'mapping': sha256_file(mapping_path),
    }
    report = build_mapping_assist(plan, bom, mapping, fuzzy_cutoff=fuzzy_cutoff, pilot_top_n=pilot_top_n)
    if process_dictionary is not None:
        report['process_dictionary'] = {
            'path': process_dictionary.get('path'),
            'sha256': process_dictionary.get('sha256'),
            'hidden_sheet_names': process_dictionary.get('hidden_sheet_names') or [],
            'ignored_hidden_sheets': process_dictionary.get('ignored_hidden_sheets') or [],
            'visible_sheet_names': process_dictionary.get('visible_sheet_names') or [],
            'name_counts': {entry['name']: len(entry.get('names') or [])
                            for entry in process_dictionary.get('sheets') or []},
            'note': process_dictionary.get('note'),
        }
    after = {
        'plan': sha256_file(plan_path),
        'bom': sha256_file(bom_path),
        'mapping': sha256_file(mapping_path),
    }
    unchanged = {key: before[key] == after[key] for key in before}
    source_hashes = {
        'generated_at': report['generated_at'],
        'before': before,
        'after': after,
        'unchanged': unchanged,
        'all_unchanged': all(unchanged.values()),
        'expected': EXPECTED_SOURCES,
        'matches_expected': {key: before[key] == value for key, value in EXPECTED_SOURCES.items()},
    }
    # Attach the hashes before writing so the JSON report is self-describing and
    # carries the same evidence as source-hashes.json.
    report['source_hashes'] = source_hashes
    outputs = write_outputs(report, out_dir, source_hashes=source_hashes)
    report['outputs'] = outputs
    return report
