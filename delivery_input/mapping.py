"""Explicit mapping configuration between plan instances and BOM material packages.

Design rules taken from the review
----------------------------------
* A material package is generated **only** for a ``(bom_sheet, l2_code,
  target_code)`` triple that the configuration names explicitly.  Name matches are
  never promoted to a mapping on their own.
* Quantities are written per node exactly as the source states them; a parent
  quantity is never multiplied down the hierarchy.
* Units stay heterogeneous unless a rule is configured; unconvertible units are a
  gap, never silently summed.
* Car number -> vehicle type, pickup/delivery location and load mass each need an
  explicit source (field, file or ``test_config``), otherwise they are gaps.

The parser validates the file strictly: unknown keys, dangling codes, duplicate
anchors and unconfirmed quantity modes are rejected with a specific message.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REQUIRED_TOP_LEVEL = {
    'mapping_version',
    'plan',
    'bom',
    'branches',
    'instances',
    'car_vehicle_types',
    'quantity_rules',
    'package_rules',
    'delivery_rules',
}
OPTIONAL_TOP_LEVEL = {'notes', 'synthetic_overlay'}

QUANTITY_MODES = ('per_node_as_written',)
UNIT_RULES = ('as_written', 'mass_to_kg', 'count_only')
CAR_SCOPE_MODES = ('explicit_cars', 'all_cars')
PACKAGE_DEDUP_MODES = ('one_package_per_process',)


class MappingError(ValueError):
    def __init__(self, message: str, *, code: str = 'MAPPING_INVALID', details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def _require(obj: dict, key: str, kind: type | tuple[type, ...], where: str):
    if key not in obj:
        raise MappingError(f'{where}.{key} is required', code='MAPPING_MISSING_FIELD', details={'where': where})
    value = obj[key]
    if not isinstance(value, kind):
        raise MappingError(f'{where}.{key} must be {kind}, got {type(value).__name__}',
                           code='MAPPING_BAD_FIELD', details={'where': where, 'field': key})
    return value


def _reject_unknown(obj: dict, allowed: set[str], where: str) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise MappingError(f'{where} has unknown keys: {unknown}; allowed: {sorted(allowed)}',
                           code='MAPPING_UNKNOWN_KEY', details={'where': where, 'keys': unknown})


@dataclass
class BranchRule:
    bom_sheet: str
    l2_code: str
    l2_name: str
    car_scope_mode: str
    cars: list[int]
    evidence: str


@dataclass
class TargetRule:
    bom_sheet: str
    l2_code: str
    target_code: str
    quantity_mode: str
    unit_rule: str
    include_descendants: bool


@dataclass
class InstanceRule:
    plan_sheet: str
    row: int
    process_name: str
    targets: list[TargetRule]
    cargo_mass_source: str | None
    note: str | None


@dataclass
class Mapping:
    raw: dict[str, Any]
    plan_sheets: list[dict[str, Any]]
    bom_sheets: list[str]
    branches: list[BranchRule]
    instances: list[InstanceRule]
    car_vehicle_types: dict[str, dict[str, Any]]
    quantity_rules: dict[str, Any]
    package_rules: dict[str, Any]
    delivery_rules: dict[str, Any]
    notes: list[str] = field(default_factory=list)
    synthetic_overlay: str | None = None

    def instance_for(self, plan_sheet: str, row: int) -> InstanceRule | None:
        for rule in self.instances:
            if rule.plan_sheet == plan_sheet and rule.row == row:
                return rule
        return None

    @property
    def digest_source(self) -> dict[str, Any]:
        return self.raw


def _parse_targets(raw: list, where: str) -> list[TargetRule]:
    targets: list[TargetRule] = []
    seen: set[tuple[str, str, str]] = set()
    for position, item in enumerate(raw):
        label = f'{where}.targets[{position}]'
        if not isinstance(item, dict):
            raise MappingError(f'{label} must be an object', code='MAPPING_BAD_FIELD', details={'where': label})
        _reject_unknown(item, {'bom_sheet', 'l2_code', 'target_code', 'quantity_mode', 'unit_rule',
                                'include_descendants', 'evidence'}, label)
        bom_sheet = _require(item, 'bom_sheet', str, label)
        l2_code = _require(item, 'l2_code', str, label)
        target_code = _require(item, 'target_code', str, label)
        quantity_mode = item.get('quantity_mode', 'per_node_as_written')
        unit_rule = item.get('unit_rule', 'as_written')
        include_descendants = item.get('include_descendants', True)
        if quantity_mode not in QUANTITY_MODES:
            raise MappingError(f'{label}.quantity_mode {quantity_mode!r} unsupported (allowed {QUANTITY_MODES})',
                               code='MAPPING_QUANTITY_MODE', details={'where': label})
        if unit_rule not in UNIT_RULES:
            raise MappingError(f'{label}.unit_rule {unit_rule!r} unsupported (allowed {UNIT_RULES})',
                               code='MAPPING_UNIT_RULE', details={'where': label})
        if not isinstance(include_descendants, bool):
            raise MappingError(f'{label}.include_descendants must be bool', code='MAPPING_BAD_FIELD',
                               details={'where': label})
        key = (bom_sheet, l2_code, target_code)
        if key in seen:
            raise MappingError(f'{label} duplicates target {key}', code='MAPPING_DUPLICATE_TARGET',
                               details={'where': label})
        seen.add(key)
        targets.append(TargetRule(bom_sheet, l2_code, target_code, quantity_mode, unit_rule, include_descendants))
    if not targets:
        raise MappingError(f'{where}.targets must not be empty', code='MAPPING_MISSING_FIELD', details={'where': where})
    return targets


def parse_mapping(payload: dict[str, Any]) -> Mapping:
    if not isinstance(payload, dict):
        raise MappingError('mapping must be a JSON object', code='MAPPING_INVALID')
    _reject_unknown(payload, REQUIRED_TOP_LEVEL | OPTIONAL_TOP_LEVEL, 'mapping')
    for key in sorted(REQUIRED_TOP_LEVEL):
        if key not in payload:
            raise MappingError(f'mapping.{key} is required', code='MAPPING_MISSING_FIELD', details={'where': 'mapping'})

    plan = payload['plan']
    if not isinstance(plan, dict):
        raise MappingError('mapping.plan must be an object', code='MAPPING_BAD_FIELD')
    _reject_unknown(plan, {'sheets', 'time_origin', 'slot_index_is_clock_time', 'note'}, 'mapping.plan')
    plan_sheets = []
    for position, item in enumerate(_require(plan, 'sheets', list, 'mapping.plan')):
        label = f'mapping.plan.sheets[{position}]'
        if not isinstance(item, dict):
            raise MappingError(f'{label} must be an object', code='MAPPING_BAD_FIELD')
        _reject_unknown(item, {'sheet', 'case_id', 'note'}, label)
        plan_sheets.append({'sheet': _require(item, 'sheet', str, label),
                            'case_id': _require(item, 'case_id', str, label),
                            'note': item.get('note')})
    if plan.get('slot_index_is_clock_time', False) is not True:
        plan['slot_index_is_clock_time'] = False

    bom = payload['bom']
    if not isinstance(bom, dict):
        raise MappingError('mapping.bom must be an object', code='MAPPING_BAD_FIELD')
    _reject_unknown(bom, {'sheets', 'note'}, 'mapping.bom')
    bom_sheets = list(_require(bom, 'sheets', list, 'mapping.bom'))
    if not bom_sheets or not all(isinstance(item, str) and item for item in bom_sheets):
        raise MappingError('mapping.bom.sheets must be non-empty strings', code='MAPPING_BAD_FIELD')

    branches = []
    for position, item in enumerate(_require(payload, 'branches', list, 'mapping')):
        label = f'mapping.branches[{position}]'
        if not isinstance(item, dict):
            raise MappingError(f'{label} must be an object', code='MAPPING_BAD_FIELD')
        _reject_unknown(item, {'bom_sheet', 'l2_code', 'l2_name', 'car_scope', 'evidence'}, label)
        car_scope = item.get('car_scope') or {}
        if not isinstance(car_scope, dict):
            raise MappingError(f'{label}.car_scope must be an object', code='MAPPING_BAD_FIELD')
        _reject_unknown(car_scope, {'mode', 'cars'}, f'{label}.car_scope')
        mode = car_scope.get('mode', 'explicit_cars')
        if mode not in CAR_SCOPE_MODES:
            raise MappingError(f'{label}.car_scope.mode {mode!r} unsupported', code='MAPPING_CAR_SCOPE',
                               details={'where': label})
        cars = car_scope.get('cars', [])
        if not isinstance(cars, list) or not all(isinstance(car, int) and 1 <= car <= 12 for car in cars):
            raise MappingError(f'{label}.car_scope.cars must be integers 1..12', code='MAPPING_CAR_SCOPE',
                               details={'where': label})
        if mode == 'explicit_cars' and not cars:
            raise MappingError(f'{label}.car_scope.cars must not be empty in explicit mode',
                               code='MAPPING_CAR_SCOPE', details={'where': label})
        branches.append(BranchRule(
            bom_sheet=_require(item, 'bom_sheet', str, label),
            l2_code=_require(item, 'l2_code', str, label),
            l2_name=_require(item, 'l2_name', str, label),
            car_scope_mode=mode,
            cars=list(cars),
            evidence=str(item.get('evidence') or ''),
        ))
    if not branches:
        raise MappingError('mapping.branches must not be empty', code='MAPPING_MISSING_FIELD')

    instances = []
    anchors: set[tuple[str, int]] = set()
    for position, item in enumerate(_require(payload, 'instances', list, 'mapping')):
        label = f'mapping.instances[{position}]'
        if not isinstance(item, dict):
            raise MappingError(f'{label} must be an object', code='MAPPING_BAD_FIELD')
        _reject_unknown(item, {'plan_sheet', 'row', 'process_name', 'targets', 'cargo_mass_source', 'note'}, label)
        plan_sheet = _require(item, 'plan_sheet', str, label)
        row = _require(item, 'row', int, label)
        anchor = (plan_sheet, row)
        if anchor in anchors:
            raise MappingError(f'{label} duplicates anchor {anchor}', code='MAPPING_DUPLICATE_ANCHOR',
                               details={'where': label})
        anchors.add(anchor)
        instances.append(InstanceRule(
            plan_sheet=plan_sheet,
            row=row,
            process_name=_require(item, 'process_name', str, label),
            targets=_parse_targets(_require(item, 'targets', list, label), label),
            cargo_mass_source=item.get('cargo_mass_source'),
            note=item.get('note'),
        ))

    car_vehicle_types = _require(payload, 'car_vehicle_types', dict, 'mapping')
    for key, value in car_vehicle_types.items():
        if not isinstance(value, dict):
            raise MappingError(f'mapping.car_vehicle_types.{key} must be an object', code='MAPPING_BAD_FIELD')
        _reject_unknown(value, {'vehicle_type_id', 'source', 'confirmed'}, f'mapping.car_vehicle_types.{key}')

    quantity_rules = _require(payload, 'quantity_rules', dict, 'mapping')
    _reject_unknown(quantity_rules, {'mode', 'parent_child_multiplication', 'mass_conversion', 'note'},
                    'mapping.quantity_rules')
    if quantity_rules.get('mode') not in QUANTITY_MODES:
        raise MappingError(f"mapping.quantity_rules.mode must be one of {QUANTITY_MODES}",
                           code='MAPPING_QUANTITY_MODE')
    if quantity_rules.get('parent_child_multiplication', False) is not False:
        raise MappingError('mapping.quantity_rules.parent_child_multiplication must stay false '
                           '(no confirmed basis for multiplying quantities down the tree)',
                           code='MAPPING_QUANTITY_MODE')

    package_rules = _require(payload, 'package_rules', dict, 'mapping')
    _reject_unknown(package_rules, {'dedup_mode', 'include_target_row', 'empty_package_policy', 'note'},
                    'mapping.package_rules')
    if package_rules.get('dedup_mode') not in PACKAGE_DEDUP_MODES:
        raise MappingError(f'mapping.package_rules.dedup_mode must be one of {PACKAGE_DEDUP_MODES}',
                           code='MAPPING_PACKAGE_MODE')

    delivery_rules = _require(payload, 'delivery_rules', dict, 'mapping')
    _reject_unknown(delivery_rules, {'locations', 'load_mass_source', 'candidate_policy', 'note'},
                    'mapping.delivery_rules')

    notes = payload.get('notes') or []
    if not isinstance(notes, list) or not all(isinstance(item, str) for item in notes):
        raise MappingError('mapping.notes must be a list of strings', code='MAPPING_BAD_FIELD')
    overlay = payload.get('synthetic_overlay')
    if overlay is not None and not isinstance(overlay, str):
        raise MappingError('mapping.synthetic_overlay must be a path string', code='MAPPING_BAD_FIELD')

    return Mapping(
        raw=payload,
        plan_sheets=plan_sheets,
        bom_sheets=bom_sheets,
        branches=branches,
        instances=instances,
        car_vehicle_types=car_vehicle_types,
        quantity_rules=quantity_rules,
        package_rules=package_rules,
        delivery_rules=delivery_rules,
        notes=notes,
        synthetic_overlay=overlay,
    )


def load_mapping(path: str | Path) -> Mapping:
    path = Path(path)
    try:
        payload = json.loads(path.read_text(encoding='utf-8-sig'))
    except json.JSONDecodeError as exc:
        raise MappingError(f'{path} is not valid JSON: {exc}', code='MAPPING_NOT_JSON') from exc
    return parse_mapping(payload)


def validate_against_sources(mapping: Mapping, plan: dict, bom: dict) -> list[dict]:
    """Cross-check every configured anchor/code against the parsed sources.

    Returns a list of structured problems (never raises) so the CLI can report all
    of them at once instead of failing on the first.
    """
    from .bom_parser import target_node
    problems: list[dict] = []
    plan_by_name = {sheet.name: sheet for sheet in plan['sheets']}
    for entry in mapping.plan_sheets:
        sheet = plan_by_name.get(entry['sheet'])
        if sheet is None:
            problems.append({'code': 'plan_sheet_missing', 'sheet': entry['sheet'],
                             'message': f"plan sheet {entry['sheet']!r} not found"})
            continue
        rows = {process.row: process for process in sheet.processes}
        for rule in mapping.instances:
            if rule.plan_sheet != entry['sheet']:
                continue
            process = rows.get(rule.row)
            if process is None:
                problems.append({'code': 'plan_row_missing', 'sheet': entry['sheet'], 'row': rule.row,
                                 'message': f'row {rule.row} holds no process name'})
                continue
            if process.name != rule.process_name:
                problems.append({'code': 'plan_row_name_mismatch', 'sheet': entry['sheet'], 'row': rule.row,
                                 'expected': rule.process_name, 'actual': process.name,
                                 'message': f'row {rule.row} is {process.name!r}, mapping says {rule.process_name!r}'})
        anchors = {entry['sheet']: {rule.row for rule in mapping.instances if rule.plan_sheet == entry['sheet']}}
        for row, process in rows.items():
            if anchors[entry['sheet']] and row not in anchors[entry['sheet']] and process.scopes:
                pass  # unmapped processes are expected and reported as gaps by the compiler

    bom_branches = {(entry['name'], node.code): node
                    for entry in bom['sheets'] for node in entry['nodes'] if node.code}
    for branch in mapping.branches:
        node = bom_branches.get((branch.bom_sheet, branch.l2_code))
        if node is None:
            problems.append({'code': 'bom_branch_missing', 'sheet': branch.bom_sheet,
                             'bom_code': branch.l2_code, 'l2_code': branch.l2_code,
                             'message': f'branch code {branch.l2_code} not in {branch.bom_sheet}'})
        elif node.level != 2:
            problems.append({'code': 'bom_branch_not_level2', 'sheet': branch.bom_sheet,
                             'bom_code': branch.l2_code, 'l2_code': branch.l2_code,
                             'level': node.level,
                             'message': f'{branch.l2_code} is level {node.level}, expected a level-2 branch'})
        elif node.name != branch.l2_name:
            problems.append({'code': 'bom_branch_name_mismatch', 'sheet': branch.bom_sheet,
                             'bom_code': branch.l2_code, 'l2_code': branch.l2_code,
                             'expected': branch.l2_name, 'actual': node.name,
                             'message': f'{branch.l2_code} is {node.name!r}, mapping says {branch.l2_name!r}'})
    for rule in mapping.instances:
        for target in rule.targets:
            try:
                node = target_node(bom, target.bom_sheet, target.l2_code, target.target_code)
            except ValueError as exc:
                problems.append({'code': 'bom_target_ambiguous', 'message': str(exc)})
                continue
            if node is None:
                problems.append({'code': 'bom_target_missing', 'sheet': target.bom_sheet,
                                 'bom_code': target.target_code, 'l2_code': target.l2_code,
                                 'message': f'target code {target.target_code} not in {target.bom_sheet}'})
                continue
            if (target.bom_sheet, target.l2_code) not in bom_branches:
                problems.append({'code': 'bom_l2_missing', 'sheet': target.bom_sheet,
                                 'bom_code': target.target_code, 'l2_code': target.l2_code,
                                 'message': f'l2 code {target.l2_code} not in {target.bom_sheet}'})
                continue
            actual_branch = node.code if node.level == 2 else node.l2_code
            if actual_branch != target.l2_code:
                problems.append({'code': 'bom_target_branch_mismatch', 'sheet': target.bom_sheet,
                                 'bom_code': target.target_code, 'l2_code': target.l2_code,
                                 'expected': target.l2_code, 'actual': node.l2_code,
                                 'message': f'{target.target_code} belongs to {node.l2_code}, mapping says '
                                            f'{target.l2_code}'})
    return problems
