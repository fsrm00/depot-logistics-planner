"""Parse the BOM workbooks into an explicit node tree.

The BOM uses a dotted hierarchy in column A (``.1``, ``．．2``, ``．．．3``,
``．．．．.5``...), so a node's depth is the number of dot characters.  Quantities
are kept exactly as written: a parent quantity is *never* multiplied down into its
children, because the source gives no basis for doing so (e.g. 制动闸片安装 96 PC
with children that are each 96 PC).
"""
from __future__ import annotations

import re
from collections import defaultdict

from .model import Anomaly, BomNode
from .xlsx import cell_map, load_workbook

_DOT_RE = re.compile(r'[．.。]')
MASS_UNITS = {'KG': 1.0, 'G': 0.001, 'T': 1000.0, 'TON': 1000.0}
COUNT_UNITS = {'PC', 'BOT', 'JAN', 'SET', 'EA'}
VOLUME_UNITS = {'ML', 'L'}
LENGTH_UNITS = {'M', '米', 'MM'}
AMBIGUOUS_UNITS = {'TO1'}
_HEADER_NAME = '名称'


def depth(prefix: str | None) -> int:
    return len(_DOT_RE.findall(prefix or ''))


def _level(prefix: str | None) -> int:
    return depth(prefix)


def unit_kind(unit: str | None) -> str:
    if unit is None or not str(unit).strip():
        return 'missing'
    token = str(unit).strip().upper()
    if token in MASS_UNITS:
        return 'mass'
    if token in COUNT_UNITS:
        return 'count'
    if token in VOLUME_UNITS:
        return 'volume'
    if token in LENGTH_UNITS:
        return 'length'
    if token in AMBIGUOUS_UNITS:
        return 'ambiguous'
    return 'unknown'


def qty_to_kg(qty: float | None, unit: str | None) -> float | None:
    """Convert a mass quantity to kg; return None for non-mass or ambiguous units."""
    if qty is None or unit is None:
        return None
    token = str(unit).strip().upper()
    if token not in MASS_UNITS:
        return None
    return float(qty) * MASS_UNITS[token]


def _parse_qty(raw, ref: str) -> tuple[float | None, list[Anomaly]]:
    anomalies: list[Anomaly] = []
    if raw is None or str(raw).strip() == '':
        return (None, [Anomaly(code='quantity_missing', message=f'{ref} has no 组件数量; not replaced by zero',
                                refs=[ref], severity='error')])
    text = str(raw).strip()
    try:
        value = float(text)
    except ValueError:
        return (None, [Anomaly(code='quantity_unparsable', message=f'{ref} quantity {text!r} is not numeric',
                                refs=[ref], severity='error')])
    if value == 0:
        anomalies.append(Anomaly(code='quantity_zero', message=f'{ref} quantity is a real zero (kept)', refs=[ref]))
    if value < 0:
        anomalies.append(Anomaly(code='quantity_negative', message=f'{ref} quantity is negative ({value})',
                                 refs=[ref], severity='error'))
    return (value, anomalies)


def parse_bom(path: str, sheet_names: list[str] | None = None) -> dict:
    workbook = load_workbook(path)
    wanted = set(sheet_names or [])
    sheets = []
    for sheet in workbook['sheets']:
        if wanted and sheet['name'] not in wanted:
            continue
        cells = cell_map(sheet)
        max_row = max((row for _, row in cells), default=0)
        header = {letter: (cells.get((letter, 1)) or {}).get('value') for letter in 'ABCDEFGHI'}
        if str(header.get('E') or '').strip() != _HEADER_NAME:
            # Not a BOM sheet (hidden process sheets etc.); kept but marked.
            sheets.append({
                'name': sheet['name'],
                'state': sheet.get('state', 'visible'),
                'skipped': True,
                'reason': f'header not a BOM sheet (E1={header.get("E")!r})',
                'nodes': [],
                'anomalies': [],
            })
            continue
        nodes: list[BomNode] = []
        stack: list[BomNode] = []
        anomalies: list[Anomaly] = []
        seen_codes: dict[str, int] = {}
        for row in range(2, max_row + 1):
            name = (cells.get(('E', row)) or {}).get('value')
            prefix = (cells.get(('A', row)) or {}).get('value')
            if name in (None, ''):
                continue
            name = str(name).strip()
            level = _level(None if prefix is None else str(prefix))
            if level < 1:
                anomalies.append(Anomaly(
                    code='level_unparsable', message=f'E{row} has no dotted level prefix ({prefix!r})',
                    refs=[f'A{row}'], severity='error'))
                level = (stack[-1].level + 1) if stack else 1
            while stack and stack[-1].level >= level:
                stack.pop()
            parent = stack[-1] if stack else None
            code = (cells.get(('D', row)) or {}).get('value')
            code = None if code in (None, '') else str(code).strip()
            raw_qty = (cells.get(('G', row)) or {}).get('value')
            qty, qty_anomalies = _parse_qty(raw_qty, f'G{row}')
            unit = (cells.get(('H', row)) or {}).get('value')
            unit = None if unit in (None, '') else str(unit).strip()
            kind = unit_kind(unit)
            node_anomalies = list(qty_anomalies)
            if kind == 'missing':
                node_anomalies.append(Anomaly(
                    code='unit_missing', message=f'H{row} has no unit', refs=[f'H{row}'], severity='error'))
            elif kind in ('ambiguous', 'unknown'):
                node_anomalies.append(Anomaly(
                    code='unit_heterogeneous',
                    message=f'H{row} unit {unit!r} is not convertible without a confirmed rule',
                    refs=[f'H{row}'],
                ))
            if code is None:
                node_anomalies.append(Anomaly(
                    code='code_missing', message=f'D{row} has no material code', refs=[f'D{row}']))
            elif code in seen_codes:
                node_anomalies.append(Anomaly(
                    code='code_duplicate',
                    message=f'material code {code} also on row {seen_codes[code]}',
                    refs=[f'D{seen_codes[code]}', f'D{row}'],
                ))
            else:
                seen_codes[code] = row
            ancestors = list(stack)
            if len(ancestors) > 1:
                l2 = ancestors[1]
            elif ancestors and level == 1:
                l2 = ancestors[0]
            else:
                l2 = None
            if level == 2:
                # A level-2 node *is* the branch; its own code/name describe the branch.
                l2_code, l2_name = code, name
            else:
                l2_code, l2_name = (l2.code if l2 is not None else None), (l2.name if l2 is not None else None)
            node = BomNode(
                sheet=sheet['name'],
                row=row,
                level=level,
                code=code,
                name=name,
                qty_raw=None if raw_qty in (None, '') else str(raw_qty).strip(),
                qty=qty,
                unit=unit,
                item_type=None if (cells.get(('C', row)) or {}).get('value') in (None, '') else
                str((cells.get(('C', row)) or {}).get('value')).strip(),
                remark=None if (cells.get(('I', row)) or {}).get('value') in (None, '') else
                str((cells.get(('I', row)) or {}).get('value')).strip(),
                parent_code=parent.code if parent is not None else None,
                l2_code=l2_code,
                l2_name=l2_name,
                path=[item.name for item in ancestors],
                anomalies=node_anomalies,
            )
            nodes.append(node)
            stack.append(node)
        sheets.append({
            'name': sheet['name'],
            'state': sheet.get('state', 'visible'),
            'skipped': False,
            'nodes': nodes,
            'anomalies': [item for node in nodes for item in node.anomalies],
        })
    return {
        'path': workbook['path'],
        'sha256': workbook['sha256'],
        'source_unchanged': workbook['source_unchanged'],
        'sheets': sheets,
    }


def node_index(bom: dict) -> dict[tuple[str, str, str], list[BomNode]]:
    index = defaultdict(list)
    for sheet in bom['sheets']:
        for node in sheet['nodes']:
            if node.code:
                branch = node.code if node.level == 2 else node.l2_code
                index[(sheet['name'], branch, node.code)].append(node)
    return index


def target_node(bom: dict, sheet: str, l2_code: str, target_code: str) -> BomNode | None:
    matches = node_index(bom).get((sheet, l2_code, target_code), [])
    if len(matches) > 1:
        raise ValueError(f'ambiguous BOM target {sheet}|{l2_code}|{target_code}, rows {[n.row for n in matches]}')
    return matches[0] if matches else None


def subtree(bom: dict, sheet: str, target_code: str, l2_code: str) -> list[BomNode]:
    """Return the target node plus every descendant (source order)."""
    selected = target_node(bom, sheet, l2_code, target_code)
    if selected is None:
        return []
    for entry in bom['sheets']:
        if entry['name'] != sheet:
            continue
        nodes = entry['nodes']
        for position, node in enumerate(nodes):
            if node.row != selected.row:
                continue
            out = [node]
            for later in nodes[position + 1:]:
                if later.level <= node.level:
                    break
                out.append(later)
            return out
    return []


def l2_summary(bom: dict) -> dict[str, list[dict]]:
    """Group nodes by branch (level-2 ancestor) for reporting."""
    summary: dict[str, list[dict]] = defaultdict(list)
    for entry in bom['sheets']:
        for node in entry['nodes']:
            summary[f"{entry['name']}|{node.l2_code}|{node.l2_name}"].append({
                'row': node.row, 'level': node.level, 'code': node.code, 'name': node.name,
                'qty': node.qty, 'unit': node.unit,
            })
    return {key: value[:40] for key, value in summary.items()}


def parent_child_quantity_flags(bom: dict) -> list[dict]:
    """Flag parent/child quantity coincidences that must not be multiplied."""
    flags: list[dict] = []
    for entry in bom['sheets']:
        nodes = entry['nodes']
        for position, node in enumerate(nodes):
            children = []
            for later in nodes[position + 1:]:
                if later.level <= node.level:
                    break
                children.append(later)
            if not children:
                continue
            same = [child for child in children if child.qty is not None and node.qty is not None
                    and abs(child.qty - node.qty) < 1e-12]
            if same:
                flags.append({
                    'sheet': entry['name'],
                    'row': node.row,
                    'code': node.code,
                    'name': node.name,
                    'qty': node.qty,
                    'unit': node.unit,
                    'children_with_same_qty': [{'row': child.row, 'code': child.code, 'name': child.name,
                                                'qty': child.qty, 'unit': child.unit} for child in same],
                    'rule': 'no layer-by-layer multiplication; quantities stay per node as written',
                })
    return flags
