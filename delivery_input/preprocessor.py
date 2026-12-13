"""Deterministic fixed-template preprocessor for maintenance plan + BOM inputs.

Design contract
---------------
* Purely rule-driven against fixed template columns (plan: 工序名称/适用车型/工位/排程格;
  BOM: 层级/行项目类型/物料号/名称/组件数量/单位/备注).  No heuristic/AI guessing.
* Never silently drops BOM rows (including rows whose remark says "删除" or
  "厂家自带" or whose qty is 0).  Instead, extracts structured remark flags and
  highlight levels so downstream UIs can surface remarks prominently.
* Embeddable in-process via ``preprocess_loaded(plan, bom, ...)`` or standalone
  via ``preprocess_files(plan_path, bom_path, ...)`` and CLI
  ``python -m delivery_input.preprocessor``.
* Produces a strict ``mapping.json``-compatible dictionary (validated by
  ``delivery_input.mapping.parse_mapping``) plus tiered transport parameter
  templates (A/B/C) ready for ``delivery_input.compiler`` and ``/delivery-workbench``.
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter, OrderedDict
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

from .bom_parser import parse_bom, subtree, target_node, unit_kind
from .mapping import parse_mapping, validate_against_sources
from .plan_parser import extract_hourly_plan, parse_plan, shift_slot_window_s

PREPROCESSOR_VERSION = '1.1.0'

PROCESS_ANOMALY_CATEGORIES: dict[str, dict[str, Any]] = {
    'no_delivery_needed': {
        'code': 'no_delivery_needed',
        'label': '纯作业无需配送',
        'description': '拆卸、清洁、检查、测量或调试工序，不领用库房物料，放行排产且不生成配送任务',
        'requires_bom_target': False,
        'generates_delivery': False,
        'blocks_build': False,
    },
    'vendor_supplied': {
        'code': 'vendor_supplied',
        'label': '厂家直供/甲供到工位',
        'description': '物料由供应商直达现场工位，不走厂内物料库发料，放行排产且不生成库房配送单',
        'requires_bom_target': False,
        'generates_delivery': False,
        'blocks_build': False,
    },
    'outsourced_no_delivery': {
        'code': 'outsourced_no_delivery',
        'label': '委外修（无厂内配送）',
        'description': '部件外委或由委外方自提自装，本班次不占用厂内配送车队',
        'requires_bom_target': False,
        'generates_delivery': False,
        'blocks_build': False,
    },
    'outsourced_needs_delivery': {
        'code': 'outsourced_needs_delivery',
        'label': '委外件需厂内转运（绑定BOM包）',
        'description': '委外返厂件或关联部件需由库房/暂存区配送至工位，须指定对应 BOM 物料包',
        'requires_bom_target': True,
        'generates_delivery': True,
        'blocks_build': False,
    },
    'mapping_pending_review': {
        'code': 'mapping_pending_review',
        'label': '未关联待人工核对',
        'description': '尚未确认是否需要库房配送或未绑定 BOM 物料包，生成配送快照前须完成核对',
        'requires_bom_target': False,
        'generates_delivery': False,
        'blocks_build': True,
    },
}

NON_DELIVERY_RESOLUTION_ACTIONS = frozenset({
    'confirm_no_bom',
    'no_delivery_needed',
    'vendor_supplied',
    'outsourced_no_delivery',
})
BOM_BIND_RESOLUTION_ACTIONS = frozenset({
    'bind_bom_node',
    'outsourced_needs_delivery',
})
DEFAULT_RULES_PATH = Path(__file__).with_name('template_rules.json')

_LEVEL_RANK = {'danger': 3, 'warn': 2, 'info': 1, 'note': 0, 'none': -1}
_TRAIN_NO_RE = re.compile(r'(?:^|[^\d])0?([1-9]\d?)\s*车')


def load_template_rules(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path else DEFAULT_RULES_PATH
    payload = json.loads(target.read_text(encoding='utf-8-sig'))
    if not isinstance(payload, dict) or 'process_mapping_rules' not in payload:
        raise ValueError(f'Invalid template rules file: {target}')
    return payload


def _normalize_car_formation(raw: dict[Any, Any] | None, rules: dict[str, Any]) -> dict[int, str]:
    source = raw if raw is not None else rules.get('car_formation', {})
    formation: dict[int, str] = {}
    for k, v in source.items():
        formation[int(k)] = str(v).strip().upper()
    return formation


def annotate_remark(remark: str | None, qty: float | None, rules: dict[str, Any]) -> dict[str, Any]:
    """Classify a BOM row's remark & zero-quantity status without dropping the row."""
    text = (remark or '').strip()
    flags: list[str] = []
    labels: list[str] = []
    best_level = 'none'

    for rule in rules.get('remark_highlight_rules', []):
        keywords = rule.get('keywords') or []
        if text and any(kw in text for kw in keywords):
            flags.append(rule['flag'])
            labels.append(rule['label'])
            lvl = rule.get('level', 'info')
            if _LEVEL_RANK.get(lvl, 0) > _LEVEL_RANK.get(best_level, -1):
                best_level = lvl

    if qty is not None and qty == 0:
        flags.append('qty_zero')
        labels.append('数量为0')
        if _LEVEL_RANK['warn'] > _LEVEL_RANK.get(best_level, -1):
            best_level = 'warn'

    if text and not flags:
        flags.append('has_remark')
        labels.append('含备注')
        best_level = 'note'

    return {
        'raw_remark': text,
        'flags': flags,
        'labels': labels,
        'level': best_level,
        'highlighted': best_level in ('danger', 'warn', 'info'),
    }


def evaluate_remark_outbound(remark: str | None, qty: float | None, rules: dict[str, Any]) -> dict[str, Any]:
    """Determine whether a BOM line ships from warehouse store under user-confirmed remark policy."""
    ann = annotate_remark(remark, qty, rules)
    policy = rules.get('remark_outbound_policy') or {}
    flags = ann['flags']

    outbound_included = True
    policy_key = 'default'
    policy_label = '正常计入物料库发料'

    if 'vendor_supplied' in flags:
        cfg = policy.get('vendor_supplied') or {}
        outbound_included = bool(cfg.get('outbound_included', False))
        policy_key = 'vendor_supplied'
        policy_label = cfg.get('policy_label') or '厂家自带/提供，不由物料库发料'
    elif 'qty_zero' in flags:
        cfg = policy.get('qty_zero') or {}
        outbound_included = bool(cfg.get('outbound_included', False))
        policy_key = 'qty_zero'
        policy_label = cfg.get('policy_label') or '数量为0不计入出库（保留提示）'
    elif 'delete_marked' in flags:
        cfg = policy.get('delete_marked') or {}
        outbound_included = bool(cfg.get('outbound_included', True))
        policy_key = 'delete_marked'
        policy_label = cfg.get('policy_label') or '备注含删除（已按规则无视，正常计入发料）'
    elif 'changed_or_added' in flags:
        cfg = policy.get('changed_or_added') or {}
        outbound_included = bool(cfg.get('outbound_included', True))
        policy_key = 'changed_or_added'
        policy_label = cfg.get('policy_label') or '新增/修订照常发料（蓝标提醒）'

    return {
        **ann,
        'outbound_included': outbound_included,
        'policy_key': policy_key,
        'policy_label': policy_label,
    }


def build_train_bom_index(rules: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Build deterministic 1-50 train -> BOM lot (A批次/B批次) & flange lubrication (1+3x) lookup table."""
    rules = rules or load_template_rules()
    cfg = rules.get('train_bom_index_rule') or {}
    min_t = int(cfg.get('min_train', 1))
    max_t = int(cfg.get('max_train', 50))
    lot1_max = int(cfg.get('lot1_max_train', 27))
    lot1_label = str(cfg.get('lot1_label') or 'A批次')
    lot2_label = str(cfg.get('lot2_label') or 'B批次')
    flange_mod = int(cfg.get('flange_mod', 3))
    flange_rem = int(cfg.get('flange_rem', 1))
    flange_label = str(cfg.get('flange_label') or '轮缘')
    normal_label = str(cfg.get('normal_label') or '普通')

    entries: list[dict[str, Any]] = []
    for num in range(min_t, max_t + 1):
        lot = lot1_label if num <= lot1_max else lot2_label
        is_flange = (num % flange_mod == flange_rem)
        lubrication = flange_label if is_flange else normal_label
        entries.append({
            'train_no': num,
            'train_label': f'{num:02d}车',
            'lot': lot,
            'is_flange': is_flange,
            'lubrication': lubrication,
            'expected_profile': f'{lot}{lubrication}',
        })
    return entries


def _detect_train_number(plan: dict[str, Any]) -> int | None:
    for psheet in plan.get('sheets') or []:
        m = _TRAIN_NO_RE.search(psheet.name or '')
        if m:
            n = int(m.group(1))
            if 1 <= n <= 99:
                return n
    path_str = str(plan.get('path') or '')
    if path_str:
        m = _TRAIN_NO_RE.search(Path(path_str).name)
        if m:
            n = int(m.group(1))
            if 1 <= n <= 99:
                return n
    return None


def resolve_train_bom_profile(
    plan: dict[str, Any],
    bom: dict[str, Any],
    *,
    bom_sheet_name: str | None = None,
    rules: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve train number (1..50), expected BOM lot/flange sheet, and select matching BOM sheet."""
    rules = rules or load_template_rules()
    sheets = bom.get('sheets') or []
    if not sheets:
        raise ValueError('BOM contains no valid sheets')

    train_no = _detect_train_number(plan)
    index_rows = build_train_bom_index(rules)
    matched_entry = next((item for item in index_rows if item['train_no'] == train_no), None)
    if matched_entry is None and train_no is not None:
        cfg = rules.get('train_bom_index_rule') or {}
        lot = str(cfg.get('lot1_label') or 'A批次') if train_no <= int(cfg.get('lot1_max_train', 27)) else str(cfg.get('lot2_label') or 'B批次')
        is_flange = (train_no % int(cfg.get('flange_mod', 3)) == int(cfg.get('flange_rem', 1)))
        lubrication = str(cfg.get('flange_label') or '轮缘') if is_flange else str(cfg.get('normal_label') or '普通')
        matched_entry = {
            'train_no': train_no,
            'train_label': f'{train_no:02d}车',
            'lot': lot,
            'is_flange': is_flange,
            'lubrication': lubrication,
            'expected_profile': f'{lot}{lubrication}',
        }

    warning: str | None = None
    explicit = bool(bom_sheet_name and str(bom_sheet_name).strip())
    selected: dict[str, Any] | None = None

    if explicit:
        req = str(bom_sheet_name).strip()
        selected = next((s for s in sheets if s['name'] == req), None)
        if selected is None:
            raise ValueError(f'Requested BOM sheet {req!r} not found (available: {[s["name"] for s in sheets]})')
        if matched_entry:
            sname = selected['name']
            if (matched_entry['lot'] not in sname or matched_entry['lubrication'] not in sname) and len(sheets) > 1:
                warning = (
                    f"当前识别为 {matched_entry['train_label']}（按 1-50 车索引应匹配 {matched_entry['expected_profile']}），"
                    f"但当前人工选用了「{sname}」。"
                )
    elif matched_entry:
        lot = matched_entry['lot']
        lub = matched_entry['lubrication']
        selected = next((s for s in sheets if lot in s['name'] and lub in s['name']), None)
        if selected is None:
            selected = next((s for s in sheets if lub in s['name']), None)
            if selected is not None:
                warning = (
                    f"识别为 {matched_entry['train_label']}（应配 {matched_entry['expected_profile']}），"
                    f"当前 BOM 文件缺少「{lot}」工作表，已自动回退到同类型「{selected['name']}」。"
                )
            else:
                selected = sheets[0]
                warning = (
                    f"识别为 {matched_entry['train_label']}（应配 {matched_entry['expected_profile']}），"
                    f"当前 BOM 文件未匹配到对应标段/车型表，已回退「{selected['name']}」。"
                )
    else:
        selected = next((s for s in sheets if '普通' in s['name']), sheets[0])

    profile = {
        'train_no': train_no,
        'train_label': matched_entry['train_label'] if matched_entry else '未识别车号',
        'expected_lot': matched_entry['lot'] if matched_entry else None,
        'expected_lubrication': matched_entry['lubrication'] if matched_entry else None,
        'expected_profile': matched_entry['expected_profile'] if matched_entry else None,
        'is_flange': matched_entry['is_flange'] if matched_entry else None,
        'selected_bom_sheet': selected['name'],
        'selection_mode': 'manual_override' if explicit else ('auto_train_index' if matched_entry else 'fallback_normal'),
        'warning': warning,
    }
    return selected, profile


def _select_bom_sheet(bom: dict[str, Any], preferred: str | None = None) -> dict[str, Any]:
    sheets = bom.get('sheets') or []
    if not sheets:
        raise ValueError('BOM contains no valid sheets')
    if preferred:
        for s in sheets:
            if s['name'] == preferred:
                return s
        raise ValueError(f'Requested BOM sheet {preferred!r} not found (available: {[s["name"] for s in sheets]})')
    for s in sheets:
        if '普通' in s['name']:
            return s
    return sheets[0]


def _resolve_l2_branches(bom_sheet: dict[str, Any], rules: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Map logical branch keys (TC, M1, ALL_GANGWAY, ...) to actual L2 nodes in this BOM sheet."""
    l2_nodes = [n for n in bom_sheet['nodes'] if n.level == 2]
    patterns = rules.get('branch_l2_patterns', {})
    resolved: dict[str, dict[str, Any]] = {}
    for branch_key, kw_list in patterns.items():
        for node in l2_nodes:
            name = (node.name or '').strip()
            if any(kw in name for kw in kw_list):
                resolved[branch_key] = {
                    'branch_key': branch_key,
                    'l2_code': node.code,
                    'l2_name': name,
                    'row': node.row,
                }
                break
    return resolved


def _parse_car_types_from_field(car_type_raw: str | None, cars: list[int], formation: dict[int, str]) -> set[str]:
    """Determine which vehicle-type branches (TC/M1/M2/M3) apply from fixed plan fields."""
    types: set[str] = set()
    raw = (car_type_raw or '').strip().upper()
    if raw:
        if '全列' in raw or '全车' in raw:
            types.update(formation.values())
        else:
            for token in ('TC', 'M1', 'M2', 'M3'):
                if token in raw:
                    types.add(token)
    if cars:
        car_derived = {formation[c] for c in cars if c in formation}
        if car_derived:
            # When explicit cars are scheduled on the row, intersect if car_type_raw gave a superset,
            # otherwise trust the scheduled cars' fixed formation types.
            types = (types & car_derived) if (types and (types & car_derived)) else car_derived
    if not types:
        types.update(formation.values())
    return types


def _find_target_nodes(
    bom_sheet: dict[str, Any],
    l2_code: str,
    target_names: list[str],
) -> list[Any]:
    """Find exact-name BOM nodes under a specific L2 branch (level >= 2)."""
    wanted = [t.strip() for t in target_names if t and t.strip()]
    matched: list[Any] = []
    seen_codes: set[str] = set()
    for target_name in wanted:
        for node in bom_sheet['nodes']:
            if node.l2_code != l2_code:
                continue
            if (node.name or '').strip() == target_name and node.code and node.code not in seen_codes:
                matched.append(node)
                seen_codes.add(node.code)
                break
    return matched


def _find_target_nodes_any_branch(bom_sheet: dict[str, Any], target_names: list[str]) -> list[Any]:
    """Fallback for minimal/demo BOMs where a shared package sits under another L2 branch."""
    wanted = [t.strip() for t in target_names if t and t.strip()]
    matched: list[Any] = []
    seen: set[tuple[str, str]] = set()
    for target_name in wanted:
        for node in bom_sheet['nodes']:
            if (node.name or '').strip() == target_name and node.code and node.l2_code:
                key = (node.l2_code, node.code)
                if key not in seen:
                    matched.append(node)
                    seen.add(key)
                    break
    return matched


def classify_material_tier(
    process_name: str,
    nodes: list[Any],
    rules: dict[str, Any],
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Classify a material package into A/B/C tier purely from fixed BOM fields."""
    tiers = rules.get('material_tiers', {})
    heavy_kws = rules.get('heavy_process_keywords', [])

    x_items = [n for n in nodes if (n.item_type or '').strip().upper() == 'X']
    units = Counter((n.unit or '<none>').strip().upper() for n in nodes)
    has_ton = any(u in ('TON', 'T') for u in units)
    has_heavy_kw = any(kw in process_name for kw in heavy_kws)
    has_mid_unit = any(u in ('KG', 'TAO', 'M', '米') for u in units)

    if x_items or has_ton or has_heavy_kw:
        tier_key = 'A_heavy_major'
        reasons = []
        if x_items:
            reasons.append(f'含{len(x_items)}个X类主件')
        if has_ton:
            reasons.append('含TON级大宗物料')
        if has_heavy_kw:
            reasons.append('属固定模板重型总成工序')
    elif len(nodes) >= 8 or has_mid_unit:
        tier_key = 'B_medium_component'
        reasons = []
        if len(nodes) >= 8:
            reasons.append(f'BOM明细{len(nodes)}行(>=8)')
        if has_mid_unit:
            reasons.append('含KG/TAO/M类成套件')
    else:
        tier_key = 'C_light_consumable'
        reasons = [f'无X主件且明细{len(nodes)}行(<8)']

    tier_cfg = deepcopy(tiers[tier_key])
    tier_cfg['tier_key'] = tier_key
    tier_cfg['source'] = 'template_tier_rule'
    tier_cfg['reason'] = '；'.join(reasons)
    stats = {
        'line_count': len(nodes),
        'x_item_count': len(x_items),
        'x_item_names': [n.name for n in x_items],
        'unit_counts': dict(sorted(units.items())),
    }
    return tier_key, tier_cfg, stats


def _classify_non_material(process: Any, rules: dict[str, Any]) -> tuple[str, str]:
    nm = (process.name or '').strip()
    cfg = rules.get('non_material_classification', {})
    if any(sc.parse_status == 'move_event' for sc in process.scopes) and not any(sc.cars for sc in process.scopes):
        return 'transfer_milestone', '仅含转场/迁车事件'
    if any(kw in nm for kw in cfg.get('transfer_milestone_keywords', [])):
        return 'transfer_milestone', '固定字段判定为转场/里程碑工序'
    if any(kw in nm for kw in cfg.get('disassembly_keywords', [])):
        return 'disassembly', '固定字段判定为拆卸/解编工序（非正向发料）'
    if any(kw in nm for kw in cfg.get('inspection_cleaning_test_keywords', [])):
        return 'cleaning_inspection', '固定字段判定为检查/清洁/试验/调试工序（无BOM发料）'
    if process.scopes and all(sc.parse_status == 'free_text' for sc in process.scopes):
        return 'external_or_unmapped', '仅含自由文本排程（委外/厂家自备件）'
    return 'external_or_unmapped', 'BOM中无对应固定节点'


def _summarize_nodes_with_policy(
    process_name: str,
    matched_nodes_all: list[Any],
    rules: dict[str, Any],
) -> tuple[str, dict[str, Any], dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Evaluate remark outbound policies, retain all BOM rows, and classify tier from outbound items."""
    bom_lines: list[dict[str, Any]] = []
    highlights: list[dict[str, Any]] = []
    outbound_nodes: list[Any] = []
    vendor_excluded = 0
    delete_included = 0
    qty_zero_excluded = 0

    for n in matched_nodes_all:
        pol = evaluate_remark_outbound(n.remark, n.qty, rules)
        if pol['outbound_included']:
            outbound_nodes.append(n)
        if pol['policy_key'] == 'vendor_supplied' and not pol['outbound_included']:
            vendor_excluded += 1
        elif pol['policy_key'] == 'qty_zero' and not pol['outbound_included']:
            qty_zero_excluded += 1
        if 'delete_marked' in pol['flags'] and pol['outbound_included']:
            delete_included += 1

        bom_lines.append({
            'bom_row': n.row,
            'level': n.level,
            'item_type': n.item_type,
            'code': n.code,
            'name': n.name,
            'qty': n.qty,
            'unit': n.unit,
            'l2_code': n.l2_code,
            'l2_name': n.l2_name,
            'remark': pol['raw_remark'],
            'remark_flags': pol['flags'],
            'remark_labels': pol['labels'],
            'highlight_level': pol['level'],
            'outbound_included': pol['outbound_included'],
            'outbound_policy_key': pol['policy_key'],
            'outbound_policy_label': pol['policy_label'],
        })
        if pol['level'] in ('danger', 'warn', 'info'):
            highlights.append({
                'row': n.row,
                'code': n.code,
                'name': n.name,
                'qty': n.qty,
                'unit': n.unit,
                'remark': pol['raw_remark'],
                'flags': pol['flags'],
                'labels': pol['labels'],
                'level': pol['level'],
                'outbound_included': pol['outbound_included'],
                'outbound_policy_label': pol['policy_label'],
            })

    tier_nodes = outbound_nodes if outbound_nodes else matched_nodes_all
    tier_key, tier_cfg, pkg_stats = classify_material_tier(process_name, tier_nodes, rules)
    pkg_stats.update({
        'total_bom_lines': len(bom_lines),
        'outbound_line_count': len(outbound_nodes),
        'vendor_excluded_count': vendor_excluded,
        'delete_included_count': delete_included,
        'qty_zero_excluded_count': qty_zero_excluded,
    })
    return tier_key, tier_cfg, pkg_stats, bom_lines, highlights


def preprocess_loaded(
    plan: dict[str, Any],
    bom: dict[str, Any],
    *,
    rules: dict[str, Any] | None = None,
    bom_sheet_name: str | None = None,
    car_formation: dict[Any, Any] | None = None,
    include_empty_schedule: bool = False,
    base_mapping: Any = None,
    reconciliation_resolutions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run deterministic fixed-template preprocessing on already-parsed plan & BOM."""
    rules = rules or load_template_rules()
    formation = _normalize_car_formation(car_formation, rules)
    bom_sheet, train_bom_profile = resolve_train_bom_profile(
        plan, bom, bom_sheet_name=bom_sheet_name, rules=rules,
    )
    bom_sheet_title = bom_sheet['name']
    l2_map = _resolve_l2_branches(bom_sheet, rules)
    bom_node_by_key = {(n.l2_code, n.code): n for n in bom_sheet['nodes'] if n.l2_code and n.code}

    resolutions = reconciliation_resolutions if isinstance(reconciliation_resolutions, dict) else {}
    plan_unmapped_res = resolutions.get('plan_unmapped') if isinstance(resolutions.get('plan_unmapped'), dict) else {}
    bom_unscheduled_res = resolutions.get('bom_unscheduled') if isinstance(resolutions.get('bom_unscheduled'), dict) else {}

    # Index process mapping rules by exact process name.
    rule_by_name: dict[str, dict[str, Any]] = {}
    for rule in rules.get('process_mapping_rules', []):
        for pname in rule.get('process_names', []):
            rule_by_name[pname.strip()] = rule

    # Audit every BOM row's remark & qty_zero without dropping anything.
    bom_remark_audit: list[dict[str, Any]] = []
    remark_counts: Counter = Counter()
    for node in bom_sheet['nodes']:
        pol = evaluate_remark_outbound(node.remark, node.qty, rules)
        if pol['level'] != 'none':
            for fl in pol['flags']:
                remark_counts[fl] += 1
            bom_remark_audit.append({
                'bom_sheet': bom_sheet_title,
                'row': node.row,
                'level': node.level,
                'item_type': node.item_type,
                'code': node.code,
                'name': node.name,
                'qty': node.qty,
                'unit': node.unit,
                'l2_code': node.l2_code,
                'l2_name': node.l2_name,
                'remark': pol['raw_remark'],
                'flags': pol['flags'],
                'labels': pol['labels'],
                'highlight_level': pol['level'],
                'outbound_included': pol['outbound_included'],
                'outbound_policy_label': pol['policy_label'],
            })

    # Build branches list for generated mapping.json (only branches present in this BOM).
    type_to_cars: dict[str, list[int]] = {}
    for car_num, vtype in sorted(formation.items()):
        type_to_cars.setdefault(vtype, []).append(car_num)
    all_cars = sorted(formation.keys())

    used_l2_codes: dict[str, dict[str, Any]] = OrderedDict()

    def _register_branch(l2_code: str, l2_name: str, branch_key: str | None) -> None:
        if l2_code in used_l2_codes:
            return
        if branch_key in ('TC', 'M1', 'M2', 'M3'):
            cars = type_to_cars.get(branch_key, all_cars)
            used_l2_codes[l2_code] = {
                'bom_sheet': bom_sheet_title,
                'l2_code': l2_code,
                'l2_name': l2_name,
                'car_scope': {'mode': 'explicit_cars', 'cars': cars},
                'evidence': f'固定编组规则：{branch_key} -> 车厢 {cars}',
            }
        else:
            used_l2_codes[l2_code] = {
                'bom_sheet': bom_sheet_title,
                'l2_code': l2_code,
                'l2_name': l2_name,
                'car_scope': {'mode': 'all_cars', 'cars': all_cars},
                'evidence': f'固定模板全列共享分支：{l2_name}',
            }

    classified_by_sheet: dict[str, list[dict[str, Any]]] = OrderedDict()
    generated_instances: list[dict[str, Any]] = []
    manual_binds_by_sheet_row: dict[tuple[str, int], dict[str, Any]] = {}
    category_counts: Counter = Counter()
    tier_counts: Counter = Counter()
    plan_sheet_entries: list[dict[str, Any]] = []

    base_case_ids: dict[str, str] = {}
    if base_mapping is not None:
        raw_sheets = getattr(base_mapping, 'plan_sheets', None) or []
        for entry in raw_sheets:
            if isinstance(entry, dict) and entry.get('sheet') and entry.get('case_id'):
                base_case_ids[str(entry['sheet'])] = str(entry['case_id'])

    for idx, psheet in enumerate(plan['sheets']):
        sheet_name = psheet.name
        case_id = base_case_ids.get(sheet_name)
        if not case_id:
            if sheet_name == '01车':
                case_id = '06car'
            elif sheet_name == '01车 (2)':
                case_id = '06car-2'
            else:
                case_id = f'case-{idx + 1}'
        plan_sheet_entries.append({
            'sheet': sheet_name,
            'case_id': case_id,
            'note': f'由固定模板预处理器 v{PREPROCESSOR_VERSION} 自动识别',
        })

        sheet_records: list[dict[str, Any]] = []
        for process in psheet.processes:
            if not include_empty_schedule and not process.scopes:
                continue
            pname = (process.name or '').strip()
            cars = sorted({c for sc in process.scopes for c in sc.cars})
            rule = rule_by_name.get(pname)

            targets: list[dict[str, Any]] = []
            seen_target_keys: set[tuple[str, str, str]] = set()
            matched_nodes_all: list[Any] = []
            applied_rule_id: str | None = None

            if rule is not None:
                active_types = _parse_car_types_from_field(process.car_type_raw, cars, formation)
                for branch_key, target_names in (rule.get('branch_targets') or {}).items():
                    if branch_key in ('TC', 'M1', 'M2', 'M3') and branch_key not in active_types:
                        continue
                    branch_info = l2_map.get(branch_key)
                    if branch_info is not None:
                        found = _find_target_nodes(bom_sheet, branch_info['l2_code'], target_names)
                    else:
                        found = _find_target_nodes_any_branch(bom_sheet, target_names)
                    for node in found:
                        tkey = (bom_sheet_title, node.l2_code, node.code)
                        if tkey in seen_target_keys:
                            continue
                        seen_target_keys.add(tkey)
                        _register_branch(node.l2_code, node.l2_name or branch_key,
                                         branch_key if branch_info is not None else None)
                        targets.append({
                            'bom_sheet': bom_sheet_title,
                            'l2_code': node.l2_code,
                            'target_code': node.code,
                            'quantity_mode': 'per_node_as_written',
                            'unit_rule': 'as_written',
                            'include_descendants': True,
                            'evidence': f"模板规则 {rule['rule_id']} ({branch_key}) -> BOM r{node.row} {node.name}",
                        })
                        sub = subtree(bom, bom_sheet_title, node.code, node.l2_code)
                        matched_nodes_all.extend(sub)
                if targets:
                    applied_rule_id = rule['rule_id']
            else:
                manual_cfg = (
                    plan_unmapped_res.get(f'{sheet_name}:{process.row}')
                    or plan_unmapped_res.get(str(process.row))
                    or plan_unmapped_res.get(pname)
                )
                if isinstance(manual_cfg, dict) and manual_cfg.get('action') in BOM_BIND_RESOLUTION_ACTIONS:
                    m_l2 = str(manual_cfg.get('l2_code') or '').strip()
                    m_code = str(manual_cfg.get('target_code') or '').strip()
                    node = bom_node_by_key.get((m_l2, m_code))
                    if node is not None:
                        _register_branch(node.l2_code, node.l2_name or node.l2_code, None)
                        act_label = ('委外件转运绑定' if manual_cfg.get('action') == 'outsourced_needs_delivery'
                                     else '双向核对人工绑定')
                        targets.append({
                            'bom_sheet': bom_sheet_title,
                            'l2_code': node.l2_code,
                            'target_code': node.code,
                            'quantity_mode': 'per_node_as_written',
                            'unit_rule': 'as_written',
                            'include_descendants': True,
                            'evidence': f"{act_label} -> BOM r{node.row} {node.name}",
                        })
                        matched_nodes_all.extend(subtree(bom, bom_sheet_title, node.code, node.l2_code))
                        applied_rule_id = 'MANUAL_RECONCILE_BIND'
                        manual_binds_by_sheet_row[(sheet_name, process.row)] = {
                            'l2_code': node.l2_code,
                            'l2_name': node.l2_name,
                            'target_code': node.code,
                            'target_name': node.name,
                            'bom_row': node.row,
                            'anomaly_category': manual_cfg.get('action'),
                        }

            if targets and applied_rule_id:
                tier_key, tier_cfg, pkg_stats, _bom_lines, highlights = _summarize_nodes_with_policy(
                    pname, matched_nodes_all, rules,
                )
                category_counts['material_delivery'] += 1
                tier_counts[tier_key] += 1
                generated_instances.append({
                    'plan_sheet': sheet_name,
                    'row': process.row,
                    'process_name': pname,
                    'targets': targets,
                    'cargo_mass_source': 'missing',
                    'note': f"规则 {applied_rule_id} · {tier_cfg['label']}（{tier_cfg['reason']}）",
                })
                sheet_records.append({
                    'plan_sheet': sheet_name,
                    'row': process.row,
                    'process_name': pname,
                    'workstation': process.workstation,
                    'region_title': process.region_title,
                    'car_type_raw': process.car_type_raw,
                    'cars': cars,
                    'category': 'material_delivery',
                    'category_label': '正向发料/检修',
                    'rule_id': applied_rule_id,
                    'targets': targets,
                    'tier_key': tier_key,
                    'transport_template': tier_cfg,
                    'package_stats': pkg_stats,
                    'remark_highlights': highlights,
                    'highlighted_remark_count': sum(1 for h in highlights if h['level'] in ('danger', 'warn', 'info')),
                })
                continue

            cat, reason = _classify_non_material(process, rules)
            category_counts[cat] += 1
            cat_labels = {
                'disassembly': '拆卸/解编（非正向发料）',
                'cleaning_inspection': '检查/清洁/调试（无料）',
                'transfer_milestone': '转场/节点',
                'external_or_unmapped': '委外/无BOM对应',
            }
            sheet_records.append({
                'plan_sheet': sheet_name,
                'row': process.row,
                'process_name': pname,
                'workstation': process.workstation,
                'region_title': process.region_title,
                'car_type_raw': process.car_type_raw,
                'cars': cars,
                'category': cat,
                'category_label': cat_labels.get(cat, cat),
                'reason': reason,
                'rule_id': None,
                'targets': [],
                'tier_key': None,
                'transport_template': None,
                'package_stats': None,
                'remark_highlights': [],
                'highlighted_remark_count': 0,
            })

        classified_by_sheet[sheet_name] = sheet_records

    # Ensure at least one branch exists in generated_mapping even if no targets matched.
    if not used_l2_codes:
        first_l2 = next((n for n in bom_sheet['nodes'] if n.level == 2), None)
        if first_l2 is not None:
            _register_branch(first_l2.code, first_l2.name or first_l2.code, None)

    car_vehicle_types = {
        str(car_num): {
            'vehicle_type_id': vtype,
            'source': f'file:template_rules.json (固定编组 {car_num}->{vtype})',
            'confirmed': True,
        }
        for car_num, vtype in sorted(formation.items())
    }

    generated_mapping = {
        'mapping_version': f"1.0.0-preprocessed-{rules.get('rules_version', '1.0.0')}",
        'notes': [
            '由固定模板标准化中间处理模块（delivery_input/preprocessor.py）按固定字段规则自动生成。',
            'BOM所有明细行（含备注删除/厂家自带/数量=0）均完整保留，不做静默剔除；备注高亮信息独立记录。',
            '数量一律按 BOM 节点原值记录，不做父子逐层相乘。',
        ],
        'plan': {
            'sheets': plan_sheet_entries,
            'slot_index_is_clock_time': False,
            'note': '第 1/2 行为合并日块，第 3 行为 1..8 槽位序号，不解读为钟点。',
        },
        'bom': {
            'sheets': [bom_sheet_title],
            'note': f'当前选定 BOM 表：{bom_sheet_title}（可通过 bom_sheet 参数或车号索引自动切换普通标/轮缘标）。',
        },
        'branches': list(used_l2_codes.values()),
        'instances': generated_instances,
        'car_vehicle_types': car_vehicle_types,
        'quantity_rules': {
            'mode': 'per_node_as_written',
            'parent_child_multiplication': False,
        },
        'package_rules': {
            'dedup_mode': 'one_package_per_process',
        },
        'delivery_rules': {
            'locations': {},
        },
    }

    # Self-validate generated mapping against the loaded sources.
    parsed_mapping = parse_mapping(generated_mapping)
    validation_problems = validate_against_sources(parsed_mapping, plan, bom)

    total_active = sum(len(v) for v in classified_by_sheet.values())
    shift_cfg = deepcopy(rules.get('daily_shift_model') or {
        'mode': '4_plus_4_with_lunch',
        'am_slots': 4,
        'pm_slots': 4,
        'hour_s': 3600,
        'lunch_break_s': 5400,
        'lead_time_s': 900,
        'full_day_end_s': 34200,
    })

    # Stage 1 (per sheet): full 50+ day x 8-hour breakdown
    hourly_plan_by_sheet: dict[str, Any] = OrderedDict()
    for psheet in plan['sheets']:
        hourly_plan_by_sheet[psheet.name] = extract_hourly_plan(psheet, shift_cfg)

    # Stage 2 (per sheet): bi-directional Plan <-> BOM reconciliation + alert groups
    reconciliation_by_sheet = _build_reconciliation_by_sheet(
        plan,
        bom_sheet,
        classified_by_sheet,
        rule_by_name,
        l2_map,
        rules,
        plan_unmapped_res=plan_unmapped_res,
        bom_unscheduled_res=bom_unscheduled_res,
    )

    # Stage 3 (per sheet): bind BOM materials onto hourly plan slices (+ merge / supplementary resolutions)
    hourly_material_by_sheet = _build_hourly_material_by_sheet(
        plan,
        bom,
        bom_sheet,
        hourly_plan_by_sheet,
        rule_by_name,
        l2_map,
        formation,
        rules,
        shift_cfg,
        manual_binds_by_sheet_row=manual_binds_by_sheet_row,
        reconciliation_by_sheet=reconciliation_by_sheet,
        bom_unscheduled_res=bom_unscheduled_res,
    )

    summary = {
        'total_active_processes': total_active,
        'material_delivery_mapped': category_counts['material_delivery'],
        'disassembly': category_counts['disassembly'],
        'cleaning_inspection': category_counts['cleaning_inspection'],
        'transfer_milestone': category_counts['transfer_milestone'],
        'external_or_unmapped': category_counts['external_or_unmapped'],
        'tier_counts': dict(sorted(tier_counts.items())),
        'bom_remark_total': len(bom_remark_audit),
        'bom_remark_flags': dict(sorted(remark_counts.items())),
        'validation_problem_count': len(validation_problems),
        'total_hourly_events': sum(v['hourly_event_count'] for v in hourly_plan_by_sheet.values()),
        'total_hourly_material_events': sum(v['summary']['material_event_count'] for v in hourly_material_by_sheet.values()),
        'unresolved_alert_count': sum(
            v.get('alert_groups', {}).get('unresolved_alert_count', 0)
            for v in reconciliation_by_sheet.values()
        ),
    }

    return {
        'preprocessor_version': PREPROCESSOR_VERSION,
        'rules_version': rules.get('rules_version'),
        'generated_at': datetime.now().astimezone().isoformat(timespec='seconds'),
        'bom_sheet': bom_sheet_title,
        'available_bom_sheets': [s['name'] for s in bom.get('sheets') or []],
        'train_bom_profile': train_bom_profile,
        'train_bom_index': build_train_bom_index(rules),
        'remark_outbound_policy': deepcopy(rules.get('remark_outbound_policy') or {}),
        'zone_dropoff_rules': deepcopy(rules.get('zone_dropoff_rules') or {}),
        'depot_field_preset': deepcopy(rules.get('depot_field_preset') or {}),
        'reconciliation_resolutions': deepcopy(resolutions),
        'car_formation': {str(k): v for k, v in sorted(formation.items())},
        'daily_shift_model': shift_cfg,
        'summary': summary,
        'material_tiers': rules.get('material_tiers', {}),
        'classified_by_sheet': classified_by_sheet,
        'hourly_plan_by_sheet': hourly_plan_by_sheet,
        'reconciliation_by_sheet': reconciliation_by_sheet,
        'hourly_material_by_sheet': hourly_material_by_sheet,
        'bom_remark_audit': bom_remark_audit,
        'generated_mapping': generated_mapping,
        'validation_problems': validation_problems,
    }


def _build_reconciliation_by_sheet(
    plan: dict[str, Any],
    bom_sheet: dict[str, Any],
    classified_by_sheet: dict[str, list[dict[str, Any]]],
    rule_by_name: dict[str, dict[str, Any]],
    l2_map: dict[str, dict[str, Any]],
    rules: dict[str, Any],
    *,
    plan_unmapped_res: dict[str, Any] | None = None,
    bom_unscheduled_res: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Produce a 4-bucket bi-directional reconciliation report + alert groups per plan sheet."""
    bom_nodes = bom_sheet['nodes']
    node_by_key = {(n.l2_code, n.code): n for n in bom_nodes if n.l2_code and n.code}
    car_l2_codes = {l2_map[k]['l2_code'] for k in ('TC', 'M1', 'M2', 'M3') if k in l2_map}
    available_bom_l3_targets = [
        {
            'bom_row': n.row,
            'l2_code': n.l2_code,
            'l2_name': n.l2_name,
            'code': n.code,
            'name': n.name,
        }
        for n in bom_nodes
        if n.level == 3 and n.l2_code and n.code
    ]
    p_res_map = plan_unmapped_res if isinstance(plan_unmapped_res, dict) else {}
    b_res_map = bom_unscheduled_res if isinstance(bom_unscheduled_res, dict) else {}
    reconciliation: dict[str, Any] = OrderedDict()

    for psheet in plan['sheets']:
        sname = psheet.name
        records = classified_by_sheet.get(sname, [])
        exact_match: list[dict[str, Any]] = []
        rule_aligned: list[dict[str, Any]] = []
        plan_only: list[dict[str, Any]] = []
        used_codes: set[tuple[str, str]] = set()
        available_scheduled_processes: list[dict[str, Any]] = []

        for rec in records:
            if rec['category'] == 'material_delivery':
                available_scheduled_processes.append({
                    'row': rec['row'],
                    'process_name': rec['process_name'],
                    'workstation': rec['workstation'],
                    'region_title': rec.get('region_title'),
                })
                target_details = []
                all_same_name = True
                for t in rec['targets']:
                    used_codes.add((t['l2_code'], t['target_code']))
                    bnode = node_by_key.get((t['l2_code'], t['target_code']))
                    bname = (bnode.name or '').strip() if bnode else ''
                    if bname != rec['process_name']:
                        all_same_name = False
                    target_details.append({
                        'bom_sheet': t['bom_sheet'],
                        'l2_code': t['l2_code'],
                        'l2_name': bnode.l2_name if bnode else None,
                        'target_code': t['target_code'],
                        'target_name': bname or None,
                        'bom_row': bnode.row if bnode else None,
                    })
                entry = {
                    'row': rec['row'],
                    'process_name': rec['process_name'],
                    'workstation': rec['workstation'],
                    'car_type_raw': rec['car_type_raw'],
                    'cars': rec['cars'],
                    'rule_id': rec['rule_id'],
                    'tier_key': rec['tier_key'],
                    'targets': target_details,
                }
                if all_same_name and len(target_details) >= 1 and all(
                    td['target_name'] == rec['process_name'] for td in target_details
                ):
                    entry['alignment_type'] = 'exact_name'
                    exact_match.append(entry)
                else:
                    entry['alignment_type'] = ('composite_1toN' if len(target_details) > 1 else 'renamed_1to1')
                    rule_aligned.append(entry)
            else:
                plan_only.append({
                    'row': rec['row'],
                    'process_name': rec['process_name'],
                    'workstation': rec['workstation'],
                    'region_title': rec.get('region_title'),
                    'car_type_raw': rec['car_type_raw'],
                    'cars': rec['cars'],
                    'sub_category': rec['category'],
                    'sub_category_label': rec['category_label'],
                    'reason': rec.get('reason'),
                })

        # Unscheduled plan rows (rows in the plan sheet with empty schedule cells)
        unscheduled_rows: list[dict[str, Any]] = []
        unscheduled_target_codes: set[tuple[str, str]] = set()
        unscheduled_names: set[str] = set()
        unscheduled_by_target: dict[tuple[str, str], dict[str, Any]] = {}
        unscheduled_by_name: dict[str, dict[str, Any]] = {}
        for proc in psheet.processes:
            if proc.scopes:
                continue
            pname = (proc.name or '').strip()
            unscheduled_names.add(pname)
            rule = rule_by_name.get(pname)
            matched_targets = []
            if rule is not None:
                for bkey, tnames in (rule.get('branch_targets') or {}).items():
                    binfo = l2_map.get(bkey)
                    found = (_find_target_nodes(bom_sheet, binfo['l2_code'], tnames)
                             if binfo else _find_target_nodes_any_branch(bom_sheet, tnames))
                    for fn in found:
                        unscheduled_target_codes.add((fn.l2_code, fn.code))
                        matched_targets.append({
                            'l2_code': fn.l2_code,
                            'l2_name': fn.l2_name,
                            'code': fn.code,
                            'name': fn.name,
                            'row': fn.row,
                        })
            u_entry = {
                'row': proc.row,
                'process_name': pname,
                'workstation': proc.workstation,
                'region_title': proc.region_title,
                'car_type_raw': proc.car_type_raw,
                'has_bom_candidate': bool(matched_targets),
                'bom_targets': matched_targets,
            }
            unscheduled_rows.append(u_entry)
            unscheduled_by_name[pname] = u_entry
            for mt in matched_targets:
                unscheduled_by_target[(mt['l2_code'], mt['code'])] = u_entry

        # Reverse scan BOM L3 nodes against active + unscheduled plan rows
        bom_only_or_unscheduled: list[dict[str, Any]] = []
        l4_children_by_parent: dict[tuple[str, str], list[Any]] = {}
        for n in bom_nodes:
            if n.level == 4 and n.l2_code and n.parent_code:
                l4_children_by_parent.setdefault((n.l2_code, n.parent_code), []).append(n)

        for n in bom_nodes:
            if n.level != 3 or not n.l2_code or not n.code:
                continue
            l2_used = (n.l2_code, n.l2_code) in used_codes
            self_used = (n.l2_code, n.code) in used_codes
            children = l4_children_by_parent.get((n.l2_code, n.code), [])
            child_used = any((c.l2_code, c.code) in used_codes for c in children)
            if l2_used or self_used or child_used:
                continue

            is_unscheduled = (
                (n.l2_code, n.code) in unscheduled_target_codes
                or (n.l2_code, n.l2_code) in unscheduled_target_codes
                or (n.name or '').strip() in unscheduled_names
                or (n.l2_name or '').strip() in unscheduled_names
            )
            reason_code = 'plan_row_unscheduled' if is_unscheduled else 'missing_in_plan'
            reason_label = (
                '计划表存在工序行，但甘特图未排程（空排程）'
                if is_unscheduled else 'BOM存在独立物料包，但计划表未单列对应工序'
            )
            bom_only_or_unscheduled.append({
                'bom_sheet': bom_sheet['name'],
                'bom_row': n.row,
                'level': n.level,
                'l2_code': n.l2_code,
                'l2_name': n.l2_name,
                'code': n.code,
                'name': n.name,
                'reason_code': reason_code,
                'reason_label': reason_label,
            })

        # Group BOM-side alerts cleanly by functional package / unscheduled row name
        grouped_bom: OrderedDict[str, dict[str, Any]] = OrderedDict()
        for item in bom_only_or_unscheduled:
            key_pair = (item['l2_code'], item['code'])
            u_entry = (
                unscheduled_by_target.get(key_pair)
                or unscheduled_by_name.get((item['name'] or '').strip())
                or unscheduled_by_name.get((item['l2_name'] or '').strip())
            )
            if u_entry is not None:
                gname = u_entry['process_name']
            elif item['l2_code'] not in car_l2_codes and item.get('l2_name'):
                gname = str(item['l2_name']).strip()
            else:
                gname = str(item['name'] or item['code']).strip()

            grp = grouped_bom.setdefault(gname, {
                'group_key': gname,
                'group_name': gname,
                'reason_code': item['reason_code'],
                'reason_label': item['reason_label'],
                'plan_row': u_entry['row'] if u_entry else None,
                'suggested_region': (u_entry.get('region_title') if u_entry else None) or '车体检修区',
                'nodes': [],
            })
            grp['nodes'].append({
                'bom_row': item['bom_row'],
                'l2_code': item['l2_code'],
                'l2_name': item['l2_name'],
                'code': item['code'],
                'name': item['name'],
            })

        bom_unscheduled_groups: list[dict[str, Any]] = []
        for gname, grp in grouped_bom.items():
            res = b_res_map.get(gname)
            resolved = bool(isinstance(res, dict) and res.get('action'))
            grp['resolution'] = deepcopy(res) if resolved else None
            grp['resolved'] = resolved
            bom_unscheduled_groups.append(grp)

        plan_unmapped_items: list[dict[str, Any]] = []
        for item in plan_only:
            if item.get('sub_category') != 'external_or_unmapped':
                continue
            res = (
                p_res_map.get(f"{sname}:{item['row']}")
                or p_res_map.get(str(item['row']))
                or p_res_map.get(item['process_name'])
            )
            act = res.get('action') if isinstance(res, dict) else None
            # Valid BOM_BIND_RESOLUTION_ACTIONS already moved out of plan_only into material_delivery.
            # Any item still in plan_only is only resolved if explicitly confirmed as a non-delivery disposition!
            resolved = bool(act in NON_DELIVERY_RESOLUTION_ACTIONS)
            if resolved:
                if act == 'confirm_no_bom':
                    anom_cat = str(res.get('anomaly_category') or 'no_delivery_needed')
                    if anom_cat not in NON_DELIVERY_RESOLUTION_ACTIONS or anom_cat == 'confirm_no_bom':
                        anom_cat = 'no_delivery_needed'
                else:
                    anom_cat = act
            else:
                anom_cat = 'mapping_pending_review'
            cat_meta = PROCESS_ANOMALY_CATEGORIES[anom_cat]
            plan_unmapped_items.append({
                'item_key': str(item['row']),
                'row': item['row'],
                'source_sheet': sname,
                'source_row': item['row'],
                'process_id': f"plan:{item['row']}",
                'process_name': item['process_name'],
                'workstation': item.get('workstation'),
                'region_title': item.get('region_title'),
                'cars': item.get('cars') or [],
                'reason': item.get('reason'),
                'anomaly_category': anom_cat,
                'anomaly_label': cat_meta['label'],
                'generates_delivery': bool(cat_meta.get('generates_delivery')),
                'resolution': deepcopy(res) if resolved else None,
                'resolved': resolved,
            })

        # Any manual_bind item has moved out of plan_only into material_delivery; also surface how many are resolved.
        manual_bound_count = sum(1 for r in rule_aligned + exact_match if r.get('rule_id') == 'MANUAL_RECONCILE_BIND')
        unresolved_count = (
            sum(1 for g in bom_unscheduled_groups if not g['resolved'])
            + sum(1 for it in plan_unmapped_items if not it['resolved'])
        )
        resolved_count = (
            sum(1 for g in bom_unscheduled_groups if g['resolved'])
            + sum(1 for it in plan_unmapped_items if it['resolved'])
            + manual_bound_count
        )

        plan_only_subcounts = Counter(item['sub_category'] for item in plan_only)
        bom_gap_counts = Counter(item['reason_code'] for item in bom_only_or_unscheduled)
        reconciliation[sname] = {
            'plan_sheet': sname,
            'bom_sheet': bom_sheet['name'],
            'counts': {
                'exact_match': len(exact_match),
                'rule_aligned': len(rule_aligned),
                'plan_only_total': len(plan_only),
                'plan_only_by_category': dict(sorted(plan_only_subcounts.items())),
                'unscheduled_plan_rows': len(unscheduled_rows),
                'bom_only_or_unscheduled_total': len(bom_only_or_unscheduled),
                'bom_only_by_reason': dict(sorted(bom_gap_counts.items())),
                'unresolved_alert_count': unresolved_count,
                'resolved_alert_count': resolved_count,
            },
            'exact_match': exact_match,
            'rule_aligned': rule_aligned,
            'plan_only': plan_only,
            'unscheduled_plan_rows': unscheduled_rows,
            'bom_only_or_unscheduled': bom_only_or_unscheduled,
            'alert_groups': {
                'bom_unscheduled_groups': bom_unscheduled_groups,
                'plan_unmapped_items': plan_unmapped_items,
                'available_bom_l3_targets': available_bom_l3_targets,
                'available_scheduled_processes': available_scheduled_processes,
                'process_anomaly_categories': deepcopy(PROCESS_ANOMALY_CATEGORIES),
                'unresolved_alert_count': unresolved_count,
                'resolved_alert_count': resolved_count,
            },
        }

    return reconciliation


def reconcile_plan_and_bom(
    plan: dict[str, Any],
    bom: dict[str, Any],
    *,
    rules: dict[str, Any] | None = None,
    bom_sheet_name: str | None = None,
    car_formation: dict[Any, Any] | None = None,
) -> dict[str, Any]:
    """Public standalone helper for Stage 2: Plan <-> BOM bi-directional reconciliation."""
    res = preprocess_loaded(
        plan,
        bom,
        rules=rules,
        bom_sheet_name=bom_sheet_name,
        car_formation=car_formation,
    )
    return {
        'bom_sheet': res['bom_sheet'],
        'reconciliation_by_sheet': res['reconciliation_by_sheet'],
    }


def _build_outbound_preview(bom_lines: list[dict[str, Any]], limit: int = 10) -> list[str]:
    """Concise human-readable summary of outbound-included BOM items for solver viewer."""
    out_lines = [ln for ln in bom_lines if ln.get('outbound_included', True)]
    if not out_lines:
        return []
    # Prefer detail lines (level >= 4) when available, else include level 3.
    leaves = [ln for ln in out_lines if int(ln.get('level') or 0) >= 4]
    chosen = leaves if leaves else out_lines
    preview: list[str] = []
    for ln in chosen[:limit]:
        qty = ln.get('qty')
        qty_str = f'{qty:g}' if isinstance(qty, (int, float)) else str(qty or '—')
        unit = f" {ln['unit']}" if ln.get('unit') else ''
        preview.append(f"{ln.get('name') or ln.get('code')} ×{qty_str}{unit}")
    if len(chosen) > limit:
        preview.append(f"…等共 {len(chosen)} 项实际出库物料")
    return preview


def _build_hourly_material_by_sheet(
    plan: dict[str, Any],
    bom: dict[str, Any],
    bom_sheet: dict[str, Any],
    hourly_plan_by_sheet: dict[str, Any],
    rule_by_name: dict[str, dict[str, Any]],
    l2_map: dict[str, dict[str, Any]],
    formation: dict[int, str],
    rules: dict[str, Any],
    shift_cfg: dict[str, Any],
    *,
    manual_binds_by_sheet_row: dict[tuple[str, int], dict[str, Any]] | None = None,
    reconciliation_by_sheet: dict[str, Any] | None = None,
    bom_unscheduled_res: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Stage 3: bind BOM packages, remark outbound policy & alert resolutions onto hourly slices."""
    bom_sheet_title = bom_sheet['name']
    manual_binds = manual_binds_by_sheet_row or {}
    b_res_map = bom_unscheduled_res if isinstance(bom_unscheduled_res, dict) else {}
    car_l2_to_type = {l2_map[k]['l2_code']: k for k in ('TC', 'M1', 'M2', 'M3') if k in l2_map}
    schedule_by_sheet: dict[str, Any] = OrderedDict()

    am_slots = int(shift_cfg.get('am_slots', 4))
    hour_s = int(shift_cfg.get('hour_s', 3600))
    lunch_break_s = int(shift_cfg.get('lunch_break_s', 5400))
    lead_time_s = int(shift_cfg.get('lead_time_s', 900))

    for psheet in plan['sheets']:
        sname = psheet.name
        hplan = hourly_plan_by_sheet[sname]
        rec_info = (reconciliation_by_sheet or {}).get(sname) or {}
        bom_groups = (rec_info.get('alert_groups') or {}).get('bom_unscheduled_groups') or []

        # Index BOM unscheduled groups targeted to merge into existing processes or scheduled independently.
        merges_by_proc: dict[str, list[dict[str, Any]]] = {}
        supplementary_groups: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for grp in bom_groups:
            res = grp.get('resolution') or b_res_map.get(grp.get('group_key'))
            if not isinstance(res, dict):
                continue
            action = res.get('action')
            if action == 'merge_into_process' and res.get('target_process_name'):
                merges_by_proc.setdefault(str(res['target_process_name']).strip(), []).append(grp)
            elif action == 'schedule_on_day' and res.get('day_index'):
                supplementary_groups.append((grp, res))

        material_events: list[dict[str, Any]] = []
        day_mat_counts: Counter = Counter()
        day_bom_line_counts: Counter = Counter()
        day_hl_counts: Counter = Counter()

        for ev in hplan['hourly_events']:
            pname = ev['process_name']
            rule = rule_by_name.get(pname)
            manual_bind = manual_binds.get((sname, ev['process_row']))
            if rule is None and manual_bind is None:
                continue

            slice_cars = list(ev.get('cars') or [])
            # Route strictly by this slice's actual scheduled cars (fallback to row car_type_raw if cars empty)
            active_types = _parse_car_types_from_field(ev.get('car_type_raw'), slice_cars, formation)
            matched_targets: list[dict[str, Any]] = []
            matched_nodes_all: list[Any] = []
            seen_tkeys: set[tuple[str, str, str]] = set()
            applied_rule_id = rule['rule_id'] if rule is not None else 'MANUAL_RECONCILE_BIND'

            if rule is not None:
                for bkey, tnames in (rule.get('branch_targets') or {}).items():
                    if bkey in ('TC', 'M1', 'M2', 'M3') and bkey not in active_types:
                        continue
                    binfo = l2_map.get(bkey)
                    found = (_find_target_nodes(bom_sheet, binfo['l2_code'], tnames)
                             if binfo else _find_target_nodes_any_branch(bom_sheet, tnames))
                    for node in found:
                        tkey = (bom_sheet_title, node.l2_code, node.code)
                        if tkey in seen_tkeys:
                            continue
                        seen_tkeys.add(tkey)
                        matched_targets.append({
                            'branch_key': bkey,
                            'bom_sheet': bom_sheet_title,
                            'l2_code': node.l2_code,
                            'l2_name': node.l2_name,
                            'target_code': node.code,
                            'target_name': node.name,
                        })
                        matched_nodes_all.extend(subtree(bom, bom_sheet_title, node.code, node.l2_code))
            elif manual_bind is not None:
                tkey = (bom_sheet_title, manual_bind['l2_code'], manual_bind['target_code'])
                seen_tkeys.add(tkey)
                matched_targets.append({
                    'branch_key': 'MANUAL',
                    'bom_sheet': bom_sheet_title,
                    'l2_code': manual_bind['l2_code'],
                    'l2_name': manual_bind.get('l2_name'),
                    'target_code': manual_bind['target_code'],
                    'target_name': manual_bind.get('target_name'),
                })
                matched_nodes_all.extend(
                    subtree(bom, bom_sheet_title, manual_bind['target_code'], manual_bind['l2_code'])
                )

            merged_packages: list[str] = []
            for mgrp in merges_by_proc.get(pname, []):
                added_any = False
                for gnode in mgrp.get('nodes') or []:
                    ctype = car_l2_to_type.get(gnode['l2_code'])
                    if ctype and ctype not in active_types:
                        continue
                    tkey = (bom_sheet_title, gnode['l2_code'], gnode['code'])
                    if tkey in seen_tkeys:
                        continue
                    seen_tkeys.add(tkey)
                    matched_targets.append({
                        'branch_key': f"MERGED:{mgrp['group_name']}",
                        'bom_sheet': bom_sheet_title,
                        'l2_code': gnode['l2_code'],
                        'l2_name': gnode.get('l2_name'),
                        'target_code': gnode['code'],
                        'target_name': gnode.get('name'),
                    })
                    matched_nodes_all.extend(subtree(bom, bom_sheet_title, gnode['code'], gnode['l2_code']))
                    added_any = True
                if added_any:
                    merged_packages.append(mgrp['group_name'])

            if not matched_targets:
                continue

            tier_key, tier_cfg, pkg_stats, bom_lines, highlights = _summarize_nodes_with_policy(
                pname, matched_nodes_all, rules,
            )
            outbound_preview = _build_outbound_preview(bom_lines)
            d_idx = ev['day_index']
            day_mat_counts[d_idx] += 1
            day_bom_line_counts[d_idx] += len(bom_lines)
            day_hl_counts[d_idx] += len(highlights)

            material_events.append({
                'event_id': f"HE-{sname}-R{ev['process_row']}-D{d_idx}-H{ev['start_hour']}_{ev['end_hour']}",
                'plan_sheet': sname,
                'process_row': ev['process_row'],
                'process_name': pname,
                'workstation': ev.get('workstation'),
                'region_title': ev.get('region_title'),
                'day_index': d_idx,
                'day_label': ev['day_label'],
                'date_iso': ev.get('date_iso'),
                'start_hour': ev['start_hour'],
                'end_hour': ev['end_hour'],
                'hours': ev['hours'],
                'shift_period': ('cross_lunch' if ev['time_window']['crosses_lunch']
                                 else ('AM' if ev['end_hour'] <= am_slots else 'PM')),
                'time_window': ev['time_window'],
                'cars': slice_cars,
                'routed_car_types': sorted(active_types),
                'source_ref': ev['source_ref'],
                'rule_id': applied_rule_id,
                'tier_key': tier_key,
                'transport_template': tier_cfg,
                'package_stats': pkg_stats,
                'targets': matched_targets,
                'merged_bom_packages': merged_packages,
                'bom_line_count': len(bom_lines),
                'outbound_bom_line_count': pkg_stats['outbound_line_count'],
                'vendor_excluded_count': pkg_stats['vendor_excluded_count'],
                'delete_included_count': pkg_stats['delete_included_count'],
                'outbound_bom_preview': outbound_preview,
                'highlighted_remark_count': len(highlights),
                'remark_highlights': highlights,
                'bom_lines': bom_lines,
            })

        cal_by_idx = {int(d['day_index']): d for d in hplan['calendar_days']}
        for sup_idx, (grp, res_cfg) in enumerate(supplementary_groups, start=1):
            try:
                d_idx = int(res_cfg.get('day_index'))
            except (TypeError, ValueError):
                continue
            cal_day = cal_by_idx.get(d_idx)
            if cal_day is None:
                continue
            sh = max(1, min(8, int(res_cfg.get('start_hour') or 1)))
            eh = max(sh, min(8, int(res_cfg.get('end_hour') or 4)))
            raw_cars = res_cfg.get('cars')
            sup_cars = [int(c) for c in raw_cars] if isinstance(raw_cars, list) and raw_cars else sorted(formation)
            active_types = _parse_car_types_from_field(None, sup_cars, formation)
            matched_targets = []
            matched_nodes_all = []
            seen_tkeys = set()
            for gnode in grp.get('nodes') or []:
                ctype = car_l2_to_type.get(gnode['l2_code'])
                if ctype and ctype not in active_types:
                    continue
                tkey = (bom_sheet_title, gnode['l2_code'], gnode['code'])
                if tkey in seen_tkeys:
                    continue
                seen_tkeys.add(tkey)
                matched_targets.append({
                    'branch_key': f"SUPP:{grp['group_name']}",
                    'bom_sheet': bom_sheet_title,
                    'l2_code': gnode['l2_code'],
                    'l2_name': gnode.get('l2_name'),
                    'target_code': gnode['code'],
                    'target_name': gnode.get('name'),
                })
                matched_nodes_all.extend(subtree(bom, bom_sheet_title, gnode['code'], gnode['l2_code']))
            if not matched_targets:
                # Fallback: include all group nodes if car filter matched nothing
                for gnode in grp.get('nodes') or []:
                    tkey = (bom_sheet_title, gnode['l2_code'], gnode['code'])
                    if tkey in seen_tkeys:
                        continue
                    seen_tkeys.add(tkey)
                    matched_targets.append({
                        'branch_key': f"SUPP:{grp['group_name']}",
                        'bom_sheet': bom_sheet_title,
                        'l2_code': gnode['l2_code'],
                        'l2_name': gnode.get('l2_name'),
                        'target_code': gnode['code'],
                        'target_name': gnode.get('name'),
                    })
                    matched_nodes_all.extend(subtree(bom, bom_sheet_title, gnode['code'], gnode['l2_code']))
            if not matched_targets:
                continue

            tier_key, tier_cfg, pkg_stats, bom_lines, highlights = _summarize_nodes_with_policy(
                grp['group_name'], matched_nodes_all, rules,
            )
            outbound_preview = _build_outbound_preview(bom_lines)
            win = shift_slot_window_s(
                sh, eh, am_slots=am_slots, hour_s=hour_s, lunch_break_s=lunch_break_s, lead_time_s=lead_time_s,
            )
            day_mat_counts[d_idx] += 1
            day_bom_line_counts[d_idx] += len(bom_lines)
            day_hl_counts[d_idx] += len(highlights)
            region_title = str(res_cfg.get('region_title') or grp.get('suggested_region') or '车体检修区').strip()
            material_events.append({
                'event_id': f"HE-{sname}-SUPP{sup_idx}-D{d_idx}-H{sh}_{eh}",
                'plan_sheet': sname,
                'process_row': int(grp.get('plan_row') or (900 + sup_idx)),
                'process_name': grp['group_name'],
                'workstation': '补排处置',
                'region_title': region_title,
                'day_index': d_idx,
                'day_label': cal_day['label_raw'],
                'date_iso': cal_day.get('date_iso'),
                'start_hour': sh,
                'end_hour': eh,
                'hours': eh - sh + 1,
                'shift_period': ('cross_lunch' if win['crosses_lunch'] else ('AM' if eh <= am_slots else 'PM')),
                'time_window': win,
                'cars': sup_cars,
                'routed_car_types': sorted(active_types),
                'source_ref': 'RECONCILE_SUPPLEMENT',
                'rule_id': 'RECONCILE_SCHEDULE_SUPPLEMENT',
                'tier_key': tier_key,
                'transport_template': tier_cfg,
                'package_stats': pkg_stats,
                'targets': matched_targets,
                'merged_bom_packages': [],
                'bom_line_count': len(bom_lines),
                'outbound_bom_line_count': pkg_stats['outbound_line_count'],
                'vendor_excluded_count': pkg_stats['vendor_excluded_count'],
                'delete_included_count': pkg_stats['delete_included_count'],
                'outbound_bom_preview': outbound_preview,
                'highlighted_remark_count': len(highlights),
                'remark_highlights': highlights,
                'bom_lines': bom_lines,
            })

        material_events.sort(key=lambda e: (e['day_index'], e['start_hour'], e['end_hour'], e['process_row']))

        enriched_calendar = []
        for day in hplan['calendar_days']:
            d_idx = day['day_index']
            enriched_calendar.append({
                **day,
                'material_event_count': day_mat_counts.get(d_idx, 0),
                'bom_line_count': day_bom_line_counts.get(d_idx, 0),
                'highlighted_remark_count': day_hl_counts.get(d_idx, 0),
            })

        schedule_by_sheet[sname] = {
            'plan_sheet': sname,
            'bom_sheet': bom_sheet_title,
            'shift_model': shift_cfg,
            'summary': {
                'day_block_count': len(enriched_calendar),
                'total_hourly_events': hplan['hourly_event_count'],
                'material_event_count': len(material_events),
                'total_bom_lines_bound': sum(e['bom_line_count'] for e in material_events),
                'total_outbound_bom_lines': sum(e['outbound_bom_line_count'] for e in material_events),
                'days_with_material_events': sum(1 for d in enriched_calendar if d['material_event_count'] > 0),
            },
            'calendar_days': enriched_calendar,
            'events': material_events,
        }

    return schedule_by_sheet


def bind_bom_to_hourly_plan(
    plan: dict[str, Any],
    bom: dict[str, Any],
    *,
    rules: dict[str, Any] | None = None,
    bom_sheet_name: str | None = None,
    car_formation: dict[Any, Any] | None = None,
) -> dict[str, Any]:
    """Public standalone helper for Stage 3: bind BOM materials onto hourly plan slices."""
    res = preprocess_loaded(
        plan,
        bom,
        rules=rules,
        bom_sheet_name=bom_sheet_name,
        car_formation=car_formation,
    )
    return {
        'bom_sheet': res['bom_sheet'],
        'daily_shift_model': res['daily_shift_model'],
        'hourly_material_by_sheet': res['hourly_material_by_sheet'],
    }


def preprocess_files(
    plan_path: str | Path,
    bom_path: str | Path,
    *,
    rules_path: str | Path | None = None,
    bom_sheet_name: str | None = None,
    car_formation: dict[Any, Any] | None = None,
    reconciliation_resolutions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Standalone file-based entry point for the fixed-template preprocessor."""
    rules = load_template_rules(rules_path)
    plan = parse_plan(str(plan_path))
    bom = parse_bom(str(bom_path))
    result = preprocess_loaded(
        plan,
        bom,
        rules=rules,
        bom_sheet_name=bom_sheet_name,
        car_formation=car_formation,
        reconciliation_resolutions=reconciliation_resolutions,
    )
    result['source_files'] = {
        'plan_path': str(plan_path),
        'bom_path': str(bom_path),
        'rules_path': str(rules_path or DEFAULT_RULES_PATH),
    }
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='固定模板（生产计划 + 物料包BOM）标准化中间处理脚本',
    )
    parser.add_argument('--plan', required=True, help='生产计划 .xlsx 路径（只读）')
    parser.add_argument('--bom', required=True, help='物料包 BOM .xlsx 路径（只读）')
    parser.add_argument('--rules', default=None, help='规则配置 JSON（默认 delivery_input/template_rules.json）')
    parser.add_argument('--bom-sheet', default=None, help='指定 BOM sheet 名称（默认优先普通标）')
    parser.add_argument('--out-dir', required=True, help='输出目录（写入 preprocessed_intermediate.json 与 expanded_mapping.json）')
    args = parser.parse_args(argv)

    result = preprocess_files(args.plan, args.bom, rules_path=args.rules, bom_sheet_name=args.bom_sheet)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    intermediate_path = out_dir / 'preprocessed_intermediate.json'
    mapping_path = out_dir / 'expanded_mapping.json'
    stage1_path = out_dir / '01_plan_hourly_breakdown.json'
    stage2_path = out_dir / '02_plan_bom_reconciliation.json'
    stage3_path = out_dir / '03_hourly_material_schedule.json'
    intermediate_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    mapping_path.write_text(json.dumps(result['generated_mapping'], ensure_ascii=False, indent=2), encoding='utf-8')
    stage1_path.write_text(json.dumps({
        'daily_shift_model': result['daily_shift_model'],
        'hourly_plan_by_sheet': result['hourly_plan_by_sheet'],
    }, ensure_ascii=False, indent=2), encoding='utf-8')
    stage2_path.write_text(json.dumps({
        'bom_sheet': result['bom_sheet'],
        'reconciliation_by_sheet': result['reconciliation_by_sheet'],
    }, ensure_ascii=False, indent=2), encoding='utf-8')
    stage3_path.write_text(json.dumps({
        'bom_sheet': result['bom_sheet'],
        'daily_shift_model': result['daily_shift_model'],
        'hourly_material_by_sheet': result['hourly_material_by_sheet'],
    }, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({
        'status': 'ok',
        'bom_sheet': result['bom_sheet'],
        'summary': result['summary'],
        'intermediate_path': str(intermediate_path),
        'mapping_path': str(mapping_path),
        'stage1_path': str(stage1_path),
        'stage2_path': str(stage2_path),
        'stage3_path': str(stage3_path),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
