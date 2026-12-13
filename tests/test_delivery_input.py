"""Regression tests for the delivery-input layer.

Everything here is self-contained: the workbooks are generated in ``tempfile``
directories by a tiny OOXML writer, so the suite never depends on the original
Excel files being present.  The cases mirror the review checklist:

1. day blocks, text dates, broken formula caches and backwards dates;
2. BOM ``(sheet, l2_code, target_code)`` branch disambiguation;
3. candidate gaps carry ``candidate_id``/``demand_id`` into case *and* global gaps;
4. ``G``/``KG``/``T``/``TON`` mass conversion and ``TO1`` heterogeneous refusal;
5. ``one_package_per_process`` is an explicit refusal, not a silent fallback;
6. a synthetic overlay is forced to ``scenario_kind='synthetic'`` and
   ``mandatory=True``;
7. ``days=[...]`` / ``--day`` keeps only the selected day;
8. ``mapping_assist`` four-bucket grouping and the single-day pilot ranking;
9. ``process_dict`` reports hidden worksheets as explicitly ignored.
"""
from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from delivery_input.bom_parser import MASS_UNITS, parse_bom, qty_to_kg, subtree, target_node, unit_kind
from delivery_input.compiler import compile_case, compile_inputs
from delivery_input.mapping import parse_mapping, validate_against_sources
from delivery_input.model import BomNode
from delivery_input.mapping_assist import build_mapping_assist, normalize_name
from delivery_input.plan_parser import parse_plan
from delivery_input.process_dict import parse_process_dictionary
from delivery_input.synthetic import build_raw_snapshot

_SHEET_NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
_REL_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
_PKG_REL_NS = 'http://schemas.openxmlformats.org/package/2006/relationships'
_WORKSHEET_TYPE = f'{_REL_NS}/worksheet'


# --------------------------------------------------------------------------- #
# minimal read-only OOXML writer (only what delivery_input.xlsx reads)
# --------------------------------------------------------------------------- #
def _cell_xml(ref: str, value) -> str:
    if isinstance(value, dict):
        formula = value.get('formula')
        cached = value.get('value')
        parts = [f'<f>{escape(str(formula))}</f>'] if formula is not None else []
        if cached is not None:
            parts.append(f'<v>{escape(str(cached))}</v>')
        return f'<c r="{ref}">{"".join(parts)}</c>'
    if isinstance(value, bool):
        return f'<c r="{ref}" t="inlineStr"><is><t>{str(value).lower()}</t></is></c>'
    if isinstance(value, (int, float)):
        return f'<c r="{ref}"><v>{value}</v></c>'
    return f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>'


def _sheet_xml(sheet: dict) -> str:
    cells = sheet.get('cells') or {}
    rows: dict[int, list[str]] = {}
    for ref, value in cells.items():
        row = int(''.join(char for char in ref if char.isdigit()))
        rows.setdefault(row, []).append(_cell_xml(ref, value))
    body = ''.join(
        f'<row r="{row}">{"".join(items)}</row>' for row, items in sorted(rows.items())
    )
    merges = sheet.get('merges') or []
    merge_xml = ''
    if merges:
        merge_xml = (f'<mergeCells count="{len(merges)}">'
                     + ''.join(f'<mergeCell ref="{ref}"/>' for ref in merges)
                     + '</mergeCells>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{_SHEET_NS}"><dimension ref="A1:AZ200"/>'
        f'<sheetData>{body}</sheetData>{merge_xml}</worksheet>'
    )


def write_workbook(path: Path, sheets: list[dict]) -> Path:
    """Write a minimal .xlsx with inline strings; hidden state is honoured."""
    workbook_sheets = []
    rels = []
    for position, sheet in enumerate(sheets, start=1):
        state = sheet.get('state', 'visible')
        state_attr = '' if state == 'visible' else f' state="{state}"'
        workbook_sheets.append(
            f'<sheet name="{escape(sheet["name"])}" sheetId="{position}"{state_attr} r:id="rId{position}"/>'
        )
        rels.append(f'<Relationship Id="rId{position}" Type="{_WORKSHEET_TYPE}" '
                    f'Target="worksheets/sheet{position}.xml"/>')
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{_SHEET_NS}" xmlns:r="{_REL_NS}"><sheets>'
        + ''.join(workbook_sheets) + '</sheets></workbook>'
    )
    rels_xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<Relationships xmlns="{_PKG_REL_NS}">' + ''.join(rels) + '</Relationships>')
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('xl/workbook.xml', workbook)
        archive.writestr('xl/_rels/workbook.xml.rels', rels_xml)
        for position, sheet in enumerate(sheets, start=1):
            archive.writestr(f'xl/worksheets/sheet{position}.xml', _sheet_xml(sheet))
    return path


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #
def plan_cells(day_specs: list[dict], process_rows: list[dict]) -> dict:
    """Build plan-worksheet cells: day header row 1, dates row 2, slots row 3, body 4+."""
    cells: dict = {}
    merges: list[str] = []
    for position, spec in enumerate(day_specs):
        start = spec['start_col']
        end = spec['end_col']
        cells[f'{start}1'] = f'第{spec["index"]}天'
        merges.append(f'{start}1:{end}1')
        if spec.get('date') is not None:
            cells[f'{start}2'] = spec['date']
        slots = spec.get('slots') or ['1', '2', '3', '4', '5', '6', '7', '8']
        letters = _columns(start, end)
        for index, letter in enumerate(letters):
            cells[f'{letter}3'] = slots[index] if index < len(slots) else ''
    for row in process_rows:
        ref = row['row']
        if row.get('region') is not None:
            cells[f'B{ref}'] = row['region']
            continue
        cells[f'B{ref}'] = row['name']
        if row.get('serial') is not None:
            cells[f'A{ref}'] = row['serial']
        if row.get('workstation') is not None:
            cells[f'C{ref}'] = row['workstation']
        if row.get('work_item') is not None:
            cells[f'D{ref}'] = row['work_item']
        for cell_ref, value in (row.get('scopes') or {}).items():
            cells[cell_ref] = value
    return {'cells': cells, 'merges': merges}


def _columns(start: str, end: str) -> list[str]:
    def number(letters: str) -> int:
        value = 0
        for char in letters:
            value = value * 26 + (ord(char) - 64)
        return value

    def letters(value: int) -> str:
        out = ''
        while value:
            value, remainder = divmod(value - 1, 26)
            out = chr(65 + remainder) + out
        return out

    return [letters(index) for index in range(number(start), number(end) + 1)]


BOM_SHEET = 'BOM清单 (A批次普通)'

BOM_ROWS = [
    # (level prefix, code, name, qty, unit, type)
    ('.1', 'M_ROOT', '市域轨交架修项目A批次BOM', 1, 'PC', '项目'),
    ('..2', 'M_BRANCH_TC', 'TC车架修A批次', 2, 'PC', '分支'),
    ('...3', 'M_TC_BATTERY', '蓄电池检修', 4, 'KG', '物料'),
    ('....4', 'M_TC_BATTERY_CELL', '蓄电池单节', 1, 'G', '物料'),
    ('...3', 'M_DUP', 'TC电机', 1, 'T', '物料'),
    ('..2', 'M_BRANCH_M1', 'M1车架修A批次', 1, 'PC', '分支'),
    ('...3', 'M_DUP', 'M1电机', 1, 'TON', '物料'),
    ('...3', 'M_M1_CLEAN', '客室空调机组', 3, 'PC', '物料'),
    ('..2', 'M_BRANCH_GUARD', '贯通道检修', 1, 'PC', '分支'),
    ('...3', 'M_GUARD_KIT', '贯通道检修', 1, 'PC', '物料'),
    ('....4', 'M_GUARD_AMB', '贯通道密封件', 1, 'TO1', '物料'),
    ('....4', 'M_GUARD_PC', '贯通道棚布', 6, 'PC', '物料'),
]


def bom_cells(rows: list[tuple]) -> dict:
    cells = {
        'A1': '层级', 'C1': '类型', 'D1': '编码', 'E1': '名称',
        'G1': '组件数量', 'H1': '单位', 'I1': '备注',
    }
    for position, (prefix, code, name, qty, unit, item_type) in enumerate(rows, start=2):
        cells[f'A{position}'] = prefix
        cells[f'C{position}'] = item_type
        cells[f'D{position}'] = code
        cells[f'E{position}'] = name
        cells[f'G{position}'] = qty
        cells[f'H{position}'] = unit
    return {'cells': cells, 'merges': []}


def base_mapping_payload(instances: list[dict], *, dedup_mode: str = 'one_package_per_process',
                         branches: list[dict] | None = None,
                         plan_sheets: list[dict] | None = None) -> dict:
    return {
        'mapping_version': 'test-1.0.0',
        'plan': {'sheets': plan_sheets or [{'sheet': '01车', 'case_id': 'case-a'}],
                 'slot_index_is_clock_time': False},
        'bom': {'sheets': [BOM_SHEET]},
        'branches': branches or [
            {'bom_sheet': BOM_SHEET, 'l2_code': 'M_BRANCH_TC', 'l2_name': 'TC车架修A批次',
             'car_scope': {'mode': 'explicit_cars', 'cars': [1, 6]}},
            {'bom_sheet': BOM_SHEET, 'l2_code': 'M_BRANCH_M1', 'l2_name': 'M1车架修A批次',
             'car_scope': {'mode': 'explicit_cars', 'cars': [2, 3, 4, 5]}},
            {'bom_sheet': BOM_SHEET, 'l2_code': 'M_BRANCH_GUARD', 'l2_name': '贯通道检修',
             'car_scope': {'mode': 'all_cars', 'cars': [1, 2, 3, 4, 5, 6]}},
        ],
        'instances': instances,
        'car_vehicle_types': {},
        'quantity_rules': {'mode': 'per_node_as_written', 'parent_child_multiplication': False},
        'package_rules': {'dedup_mode': dedup_mode, 'include_target_row': True,
                          'empty_package_policy': 'gap'},
        'delivery_rules': {'locations': {}, 'load_mass_source': None},
    }


def target(branch: str, code: str, include_descendants: bool = True) -> dict:
    return {'bom_sheet': BOM_SHEET, 'l2_code': branch, 'target_code': code,
            'quantity_mode': 'per_node_as_written', 'unit_rule': 'as_written',
            'include_descendants': include_descendants}


class DeliveryFixture(unittest.TestCase):
    """Shared temp directory plus plan/BOM parsing helpers."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def plan(self, sheets: list[dict], name: str = 'plan.xlsx') -> dict:
        path = write_workbook(self.tmp / name, sheets)
        return parse_plan(str(path))

    def bom(self, name: str = 'bom.xlsx') -> dict:
        path = write_workbook(self.tmp / name, [{'name': BOM_SHEET, 'cells': bom_cells(BOM_ROWS)['cells']}])
        return parse_bom(str(path))


# --------------------------------------------------------------------------- #
# 1. day blocks and anomalous dates
# --------------------------------------------------------------------------- #
class PlanDayBlockTests(DeliveryFixture):
    def test_text_date_and_broken_formula_cache_are_kept_as_anomalies(self):
        plan = self.plan([{
            'name': '01车',
            **plan_cells([
                {'index': 1, 'start_col': 'G', 'end_col': 'N', 'date': '2026/10/26（周一）'},
                {'index': 2, 'start_col': 'O', 'end_col': 'V', 'date': {'formula': 'O1+1', 'value': 5}},
                {'index': 3, 'start_col': 'W', 'end_col': 'AD', 'date': '2026/10/20'},
            ], [
                {'row': 4, 'region': '车体区域'},
                {'row': 5, 'name': '车辆预检', 'workstation': '调试班组', 'work_item': '预检',
                 'scopes': {'G5': '6-1/6-2'}},
            ]),
        }])
        sheet = plan['sheets'][0]
        self.assertEqual([block.index for block in sheet.day_blocks], [1, 2, 3])
        first, second, third = sheet.day_blocks
        self.assertEqual((first.date_iso, first.date_kind), ('2026-10-26', 'text'))
        self.assertEqual(second.date_kind, 'formula_cache_broken')
        self.assertIsNone(second.date_iso, 'a broken cache must never become a guessed date')
        self.assertEqual(second.formula, 'O1+1')
        codes = [item.code for item in second.anomalies]
        self.assertIn('formula_cache_broken', codes)
        self.assertEqual(third.date_iso, '2026-10-20')
        self.assertIn('date_backwards', [item.code for item in third.anomalies])
        self.assertTrue(all(block.width == 8 for block in sheet.day_blocks))

    def test_missing_date_is_reported_not_inferred(self):
        plan = self.plan([{
            'name': '01车',
            **plan_cells([{'index': 1, 'start_col': 'G', 'end_col': 'N'}], [
                {'row': 5, 'name': '车辆预检', 'workstation': '调试班组', 'scopes': {'G5': '6-1'}},
            ]),
        }])
        block = plan['sheets'][0].day_blocks[0]
        self.assertEqual(block.date_kind, 'empty')
        self.assertIn('date_missing', [item.code for item in block.anomalies])
        self.assertIsNone(block.date_iso)

    def test_cross_day_merge_keeps_one_event_and_its_span(self):
        sheet_cells = plan_cells([
            {'index': 1, 'start_col': 'G', 'end_col': 'N', 'date': '2026/10/26'},
            {'index': 2, 'start_col': 'O', 'end_col': 'V', 'date': '2026/10/27'},
        ], [
            {'row': 5, 'name': '车辆吹扫', 'workstation': '装配班组', 'scopes': {'G5': '6-1'}},
        ])
        sheet_cells['merges'].append('G5:V5')
        plan = self.plan([{'name': '01车', **sheet_cells}])
        process = plan['sheets'][0].processes[0]
        self.assertEqual(len(process.scopes), 1)
        scope = process.scopes[0]
        self.assertEqual((scope.day_index, scope.end_day_index), (1, 2))
        self.assertIn('cross_day_merge', [item.code for item in process.anomalies])


# --------------------------------------------------------------------------- #
# 2. BOM branch disambiguation
# --------------------------------------------------------------------------- #
class BomBranchTests(DeliveryFixture):
    def test_same_code_in_two_branches_is_not_mis_resolved(self):
        bom = self.bom()
        tc = target_node(bom, BOM_SHEET, 'M_BRANCH_TC', 'M_DUP')
        m1 = target_node(bom, BOM_SHEET, 'M_BRANCH_M1', 'M_DUP')
        self.assertIsNotNone(tc)
        self.assertIsNotNone(m1)
        self.assertNotEqual(tc.row, m1.row)
        self.assertEqual(tc.name, 'TC电机')
        self.assertEqual(m1.name, 'M1电机')
        self.assertIsNone(target_node(bom, BOM_SHEET, 'M_BRANCH_GUARD', 'M_DUP'))

    def test_subtree_stays_inside_its_branch(self):
        bom = self.bom()
        nodes = subtree(bom, BOM_SHEET, 'M_GUARD_KIT', 'M_BRANCH_GUARD')
        self.assertEqual([node.code for node in nodes],
                         ['M_GUARD_KIT', 'M_GUARD_AMB', 'M_GUARD_PC'])
        self.assertNotIn('M_TC_BATTERY', [node.code for node in nodes])

    def test_duplicate_code_inside_one_branch_raises(self):
        cells = bom_cells(BOM_ROWS)['cells']
        cells['D99'] = 'M_GUARD_KIT'
        cells['E99'] = '贯通道检修（重复登记）'
        cells['A99'] = '...3'
        cells['G99'] = 1
        cells['H99'] = 'PC'
        path = write_workbook(self.tmp / 'dup.xlsx', [{'name': BOM_SHEET, 'cells': cells}])
        bom = parse_bom(str(path))
        with self.assertRaisesRegex(ValueError, 'ambiguous BOM target'):
            target_node(bom, BOM_SHEET, 'M_BRANCH_GUARD', 'M_GUARD_KIT')


# --------------------------------------------------------------------------- #
# 2b. validate_against_sources problem shape (structured code + BOM code)
# --------------------------------------------------------------------------- #
class MappingValidationProblemTests(DeliveryFixture):
    """Every BOM problem keeps its *problem code* in ``code`` and the BOM code in ``bom_code``.

    Before the fix each of these dicts wrote the BOM code into ``code`` as well, so
    the second literal key silently overwrote the problem code (ruff F601).  The
    consumer could then no longer tell a missing branch from a missing target.
    """

    def _plan(self):
        return self.plan([{
            'name': '01车',
            **plan_cells([{'index': 1, 'start_col': 'G', 'end_col': 'N', 'date': '2026/10/26'}], [
                {'row': 5, 'name': '贯通道检修', 'workstation': '装配班组', 'scopes': {'G5': '6-1'}},
            ]),
        }])

    def _mapping(self, branches, target_rule):
        return parse_mapping(base_mapping_payload([
            {'plan_sheet': '01车', 'row': 5, 'process_name': '贯通道检修',
             'targets': [target_rule], 'cargo_mass_source': None},
        ], branches=branches))

    def _branch(self, code, name='TC车架修A批次'):
        return {'bom_sheet': BOM_SHEET, 'l2_code': code, 'l2_name': name,
                'car_scope': {'mode': 'all_cars', 'cars': []}}

    def _only(self, problems, code):
        matches = [item for item in problems if item['code'] == code]
        self.assertEqual(len(matches), 1, f'expected exactly one {code} problem, got {problems}')
        return matches[0]

    def test_bom_branch_missing_keeps_problem_code_and_bom_code(self):
        bom = self.bom()
        mapping = self._mapping([self._branch('M_NOT_A_BRANCH')],
                                target('M_NOT_A_BRANCH', 'M_TC_BATTERY'))
        problem = self._only(validate_against_sources(mapping, self._plan(), bom), 'bom_branch_missing')
        self.assertEqual(problem['bom_code'], 'M_NOT_A_BRANCH')
        self.assertEqual(problem['l2_code'], 'M_NOT_A_BRANCH')

    def test_bom_branch_not_level2_keeps_problem_code_and_bom_code(self):
        bom = self.bom()
        mapping = self._mapping([self._branch('M_TC_BATTERY')],
                                target('M_TC_BATTERY', 'M_TC_BATTERY'))
        problem = self._only(validate_against_sources(mapping, self._plan(), bom), 'bom_branch_not_level2')
        self.assertEqual(problem['bom_code'], 'M_TC_BATTERY')
        self.assertEqual(problem['level'], 3)

    def test_bom_branch_name_mismatch_keeps_problem_code_and_bom_code(self):
        bom = self.bom()
        mapping = self._mapping([self._branch('M_BRANCH_TC', name='写错的名称')],
                                target('M_BRANCH_TC', 'M_TC_BATTERY'))
        problem = self._only(validate_against_sources(mapping, self._plan(), bom), 'bom_branch_name_mismatch')
        self.assertEqual(problem['bom_code'], 'M_BRANCH_TC')
        self.assertEqual(problem['expected'], '写错的名称')
        self.assertEqual(problem['actual'], 'TC车架修A批次')

    def test_bom_target_missing_keeps_problem_code_and_bom_code(self):
        bom = self.bom()
        mapping = self._mapping([self._branch('M_BRANCH_TC')],
                                target('M_BRANCH_TC', 'M_NO_SUCH_TARGET'))
        problem = self._only(validate_against_sources(mapping, self._plan(), bom), 'bom_target_missing')
        self.assertEqual(problem['bom_code'], 'M_NO_SUCH_TARGET')
        self.assertEqual(problem['l2_code'], 'M_BRANCH_TC')

    def test_bom_l2_missing_keeps_problem_code_and_bom_code(self):
        # A parsed BOM index always exposes the branch code it was found under, so
        # this defensive branch is exercised with a target_node stub that resolves
        # a node even though the mapping's l2 code is absent from the BOM index.
        from unittest import mock
        from delivery_input.mapping import validate_against_sources as validate
        bom = self.bom()
        mapping = self._mapping([self._branch('M_BRANCH_TC')],
                                target('M_UNLISTED_L2', 'M_TC_BATTERY'))
        node = target_node(bom, BOM_SHEET, 'M_BRANCH_TC', 'M_TC_BATTERY')
        with mock.patch('delivery_input.bom_parser.target_node', return_value=node):
            problem = self._only(validate(mapping, self._plan(), bom), 'bom_l2_missing')
        self.assertEqual(problem['bom_code'], 'M_TC_BATTERY')
        self.assertEqual(problem['l2_code'], 'M_UNLISTED_L2')

    def test_bom_target_branch_mismatch_keeps_problem_code_and_bom_code(self):
        # Same reasoning as above: the index is branch-keyed, so a resolved node
        # whose l2_code disagrees with the request can only appear through a stub.
        from unittest import mock
        from delivery_input.mapping import validate_against_sources as validate
        bom = self.bom()
        mapping = self._mapping([self._branch('M_BRANCH_TC')],
                                target('M_BRANCH_TC', 'M_TC_BATTERY'))
        node = target_node(bom, BOM_SHEET, 'M_BRANCH_TC', 'M_TC_BATTERY')
        mixed = BomNode(node.sheet, node.row, node.level, node.code, node.name, node.qty_raw, node.qty,
                        node.unit, node.item_type, node.remark, node.parent_code,
                        'M_BRANCH_M1', 'M1车架修A批次', list(node.path))
        with mock.patch('delivery_input.bom_parser.target_node', return_value=mixed):
            problem = self._only(validate(mapping, self._plan(), bom), 'bom_target_branch_mismatch')
        self.assertEqual(problem['bom_code'], 'M_TC_BATTERY')
        self.assertEqual(problem['expected'], 'M_BRANCH_TC')
        self.assertEqual(problem['actual'], 'M_BRANCH_M1')

    def test_no_duplicate_literal_keys_in_mapping_module(self):
        """ruff F601 proxy: no dict literal may repeat a literal key."""
        import ast
        source = (Path(__file__).resolve().parent.parent / 'delivery_input' / 'mapping.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        duplicates = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            seen = set()
            for key in node.keys:
                if isinstance(key, ast.Constant):
                    if key.value in seen:
                        duplicates.append((key.value, key.lineno))
                    seen.add(key.value)
        self.assertEqual(duplicates, [], f'duplicate dict keys in delivery_input/mapping.py: {duplicates}')


# --------------------------------------------------------------------------- #
# 3. quantity/unit conversion and TO1 refusal
# --------------------------------------------------------------------------- #
class UnitConversionTests(unittest.TestCase):
    def test_mass_units_convert_to_kg(self):
        self.assertEqual(MASS_UNITS, {'KG': 1.0, 'G': 0.001, 'T': 1000.0, 'TON': 1000.0})
        self.assertEqual(qty_to_kg(2, 'KG'), 2.0)
        self.assertEqual(qty_to_kg(2000, 'G'), 2.0)
        self.assertEqual(qty_to_kg(0.002, 'T'), 2.0)
        self.assertEqual(qty_to_kg(2, 'ton'), 2000.0)
        self.assertIsNone(qty_to_kg(2, 'PC'))
        self.assertIsNone(qty_to_kg(2, 'TO1'))
        self.assertIsNone(qty_to_kg(None, 'KG'))

    def test_to1_stays_heterogeneous_and_is_never_summed(self):
        self.assertEqual(unit_kind('TO1'), 'ambiguous')
        self.assertEqual(unit_kind('G'), 'mass')
        self.assertIsNone(qty_to_kg(3, 'TO1'))


class CompilerUnitGapTests(DeliveryFixture):
    def _guard_case(self):
        bom = self.bom()
        mapping = parse_mapping(base_mapping_payload([
            {'plan_sheet': '01车', 'row': 5, 'process_name': '贯通道检修',
             'targets': [target('M_BRANCH_GUARD', 'M_GUARD_KIT')], 'cargo_mass_source': None},
        ]))
        plan = self.plan([{
            'name': '01车',
            **plan_cells([{'index': 1, 'start_col': 'G', 'end_col': 'N', 'date': '2026/10/26'}], [
                {'row': 5, 'name': '贯通道检修', 'workstation': '装配班组', 'scopes': {'G5': '6-1/6-2'}},
            ]),
        }])
        return compile_inputs(plan, bom, mapping), mapping

    def test_to1_line_raises_unit_heterogeneous_gap(self):
        compiled, _ = self._guard_case()
        codes = [gap['code'] for gap in compiled['gaps']]
        self.assertIn('unit_heterogeneous', codes)
        gap = next(gap for gap in compiled['gaps'] if gap['code'] == 'unit_heterogeneous')
        self.assertEqual(gap['unit'], 'TO1')
        self.assertEqual(gap['node_code'], 'M_GUARD_AMB')
        demand = compiled['cases'][0]['material_demands'][0]
        self.assertEqual(demand['quantity_summary']['mass_kg_from_lines'], None)
        self.assertEqual(demand['quantity_summary']['count_by_unit'], {'PC': 2, 'TO1': 1})

    def test_mass_lines_are_summed_across_g_kg_t_ton(self):
        bom = self.bom()
        mapping = parse_mapping(base_mapping_payload([
            {'plan_sheet': '01车', 'row': 5, 'process_name': '蓄电池检修',
             'targets': [target('M_BRANCH_TC', 'M_TC_BATTERY')], 'cargo_mass_source': None},
        ]))
        plan = self.plan([{
            'name': '01车',
            **plan_cells([{'index': 1, 'start_col': 'G', 'end_col': 'N', 'date': '2026/10/26'}], [
                {'row': 5, 'name': '蓄电池检修', 'workstation': '电气班组', 'scopes': {'G5': '6-1'}},
            ]),
        }])
        compiled = compile_inputs(plan, bom, mapping)
        demand = compiled['cases'][0]['material_demands'][0]
        # 4 KG + 1 G (0.001) -> 4.001 kg; quantity stays per node as written.
        self.assertAlmostEqual(demand['quantity_summary']['mass_kg_from_lines'], 4.001, places=6)
        self.assertEqual([line['qty'] for line in demand['lines']], [4.0, 1.0])
        self.assertTrue(all(line['multiplied_by_parent'] is False for line in demand['lines']))
        self.assertNotIn('unit_heterogeneous', [gap['code'] for gap in compiled['gaps']])


# --------------------------------------------------------------------------- #
# 4. package rule refusal
# --------------------------------------------------------------------------- #
class PackageRuleTests(DeliveryFixture):
    def test_one_package_per_process_is_explicitly_required(self):
        payload = base_mapping_payload([
            {'plan_sheet': '01车', 'row': 5, 'process_name': '贯通道检修',
             'targets': [target('M_BRANCH_GUARD', 'M_GUARD_KIT')], 'cargo_mass_source': None},
        ], dedup_mode='one_package_per_day')
        with self.assertRaisesRegex(ValueError, 'one_package_per_process'):
            parse_mapping(payload)

    def test_compile_case_rejects_other_dedup_mode(self):
        bom = self.bom()
        mapping = parse_mapping(base_mapping_payload([
            {'plan_sheet': '01车', 'row': 5, 'process_name': '贯通道检修',
             'targets': [target('M_BRANCH_GUARD', 'M_GUARD_KIT')], 'cargo_mass_source': None},
        ]))
        mapping.package_rules['dedup_mode'] = 'one_package_per_day'
        plan = self.plan([{
            'name': '01车',
            **plan_cells([{'index': 1, 'start_col': 'G', 'end_col': 'N', 'date': '2026/10/26'}], [
                {'row': 5, 'name': '贯通道检修', 'workstation': '装配班组', 'scopes': {'G5': '6-1'}},
            ]),
        }])
        with self.assertRaisesRegex(ValueError, 'one_package_per_process'):
            compile_case({'sheet': '01车', 'case_id': 'case-a'}, mapping, plan, bom)


# --------------------------------------------------------------------------- #
# 5. candidate gap gate
# --------------------------------------------------------------------------- #
class CandidateGapGateTests(DeliveryFixture):
    def test_every_candidate_gap_carries_candidate_and_demand_id(self):
        bom = self.bom()
        mapping = parse_mapping(base_mapping_payload([
            {'plan_sheet': '01车', 'row': 5, 'process_name': '贯通道检修',
             'targets': [target('M_BRANCH_GUARD', 'M_GUARD_KIT')], 'cargo_mass_source': None},
        ]))
        plan = self.plan([{
            'name': '01车',
            **plan_cells([{'index': 1, 'start_col': 'G', 'end_col': 'N', 'date': '2026/10/26'}], [
                {'row': 5, 'name': '贯通道检修', 'workstation': '装配班组', 'scopes': {'G5': '6-1'}},
            ]),
        }])
        compiled = compile_inputs(plan, bom, mapping)
        case = compiled['cases'][0]
        demand = case['material_demands'][0]
        candidate = case['delivery_candidates'][0]
        self.assertEqual(candidate['demand_id'], demand['demand_id'])
        self.assertEqual(candidate['candidate_id'], f"DC-{demand['demand_id']}")
        self.assertTrue(candidate['gaps'])
        self.assertEqual(candidate['status'], 'blocked_by_gaps')
        for gap in candidate['gaps']:
            self.assertEqual(gap['candidate_id'], candidate['candidate_id'])
            self.assertEqual(gap['demand_id'], demand['demand_id'])
            self.assertIn(gap, case['gaps'], 'candidate gaps must also land in the case gap list')
            self.assertIn(gap, compiled['gaps'], 'and in the global gap list')
        for expected in ('location_binding_missing', 'load_mass_missing', 'clock_time_missing',
                         'resource_pool_missing', 'vehicle_type_missing'):
            self.assertIn(expected, [gap['code'] for gap in candidate['gaps']])
        self.assertEqual(compiled['summary']['candidate_blocked_count'], 1)


# --------------------------------------------------------------------------- #
# 6. synthetic overlay contract
# --------------------------------------------------------------------------- #
class SyntheticOverlayTests(DeliveryFixture):
    def _compiled_with_candidate(self):
        return {
            'cases': [{
                'case_id': 'case-a',
                'plan_sheet': '01车',
                'delivery_candidates': [{
                    'candidate_id': 'DC-MD-1',
                    'demand_id': 'MD-1',
                    'plan_sheet': '01车',
                    'process_row': 5,
                    'process_name': '贯通道检修',
                    'pickup_id': 'P1',
                    'delivery_id': 'D1',
                    'days': [{'day_index': 1, 'date_iso': '2026-10-26'}],
                }],
                'day_records': [{'row': 5, 'region_title': '车体区域'}],
            }],
        }

    def _overlay(self, mandatory):
        return {
            'overlay_version': 'test',
            'scenario_kind': 'synthetic',
            'units': {'distance': 'm', 'time': 's', 'mass': 'kg'},
            'origin': {'date': '2026-10-26', 'origin_s': 0.0},
            'locations': [{'id': 'P1', 'name': 'pickup'}, {'id': 'D1', 'name': 'delivery'}],
            'vehicles': [{'id': 'V1', 'type_id': 'T1'}],
            'travel_matrix': [{'from_loc_id': 'P1', 'to_loc_id': 'D1', 'distance_m': 10, 'travel_s': 30}],
            'region_targets': {
                '车体区域': {'pickup_id': 'P1', 'delivery_id': 'D1', 'cargo_mass_kg': 100,
                             'due_s': 3600, 'mandatory': mandatory},
            },
        }

    def test_overlay_is_always_synthetic_and_mandatory(self):
        mapping = parse_mapping(base_mapping_payload([]))
        for requested in (True, False):
            raw, sidecar = build_raw_snapshot(self._overlay(requested), mapping,
                                              self._compiled_with_candidate(), ['case-a'])
            self.assertEqual(raw['scenario_kind'], 'synthetic')
            self.assertEqual(len(raw['tasks']), 1)
            task = raw['tasks'][0]
            self.assertIs(task['mandatory'], True,
                          'a pilot task may never be silently optional')
            self.assertIs(task['mandatory_requested'], requested)
            provenance = sidecar['field_provenance'][0]
            self.assertEqual(provenance['mandatory'], True)
            self.assertIs(provenance['mandatory_requested'], requested)
            self.assertEqual(sidecar['scenario_kind'], 'synthetic')

    def test_non_synthetic_scenario_kind_is_refused(self):
        from delivery_input.synthetic import OverlayError
        overlay = self._overlay(True)
        overlay['scenario_kind'] = 'production'
        mapping = parse_mapping(base_mapping_payload([]))
        with self.assertRaises(OverlayError):
            build_raw_snapshot(overlay, mapping, self._compiled_with_candidate(), ['case-a'])


# --------------------------------------------------------------------------- #
# 7. days filter
# --------------------------------------------------------------------------- #
TWO_DAY_PLAN = {
    'cells': plan_cells([
        {'index': 1, 'start_col': 'G', 'end_col': 'N', 'date': '2026/10/26'},
        {'index': 2, 'start_col': 'O', 'end_col': 'V', 'date': '2026/10/27'},
    ], [
        {'row': 5, 'name': '贯通道检修', 'workstation': '装配班组', 'scopes': {'G5': '6-1'}},
        {'row': 6, 'name': '蓄电池检修', 'workstation': '电气班组', 'scopes': {'O6': '6-6'}},
    ])['cells'],
    'merges': plan_cells([], [])['merges'],
}


class DayFilterTests(DeliveryFixture):
    def _two_day_inputs(self):
        cells = plan_cells([
            {'index': 1, 'start_col': 'G', 'end_col': 'N', 'date': '2026/10/26'},
            {'index': 2, 'start_col': 'O', 'end_col': 'V', 'date': '2026/10/27'},
        ], [
            {'row': 5, 'name': '贯通道检修', 'workstation': '装配班组', 'scopes': {'G5': '6-1'}},
            {'row': 6, 'name': '蓄电池检修', 'workstation': '电气班组', 'scopes': {'O6': '6-6'}},
        ])
        plan = self.plan([{'name': '01车', **cells}])
        bom = self.bom()
        mapping = parse_mapping(base_mapping_payload([
            {'plan_sheet': '01车', 'row': 5, 'process_name': '贯通道检修',
             'targets': [target('M_BRANCH_GUARD', 'M_GUARD_KIT')], 'cargo_mass_source': None},
            {'plan_sheet': '01车', 'row': 6, 'process_name': '蓄电池检修',
             'targets': [target('M_BRANCH_TC', 'M_TC_BATTERY')], 'cargo_mass_source': None},
        ]))
        return plan, bom, mapping

    def test_no_filter_keeps_previous_behaviour(self):
        plan, bom, mapping = self._two_day_inputs()
        full = compile_inputs(plan, bom, mapping)
        self.assertIsNone(compile_inputs(plan, bom, mapping, days=None)['cases'][0]['summary']['filtered_days'])
        case = full['cases'][0]
        self.assertEqual(case['summary']['process_count'], 2)
        self.assertEqual(len(case['material_demands']), 2)
        self.assertEqual([block['index'] for block in case['day_blocks']], [1, 2])
        self.assertEqual(len(case['day_assignments']), 2)

    def test_single_day_keeps_only_that_day(self):
        plan, bom, mapping = self._two_day_inputs()
        compiled = compile_inputs(plan, bom, mapping, days=[2])
        case = compiled['cases'][0]
        self.assertEqual(compiled['summary']['filtered_days'], [2])
        self.assertEqual(case['summary']['filtered_days'], [2])
        self.assertEqual([block['index'] for block in case['day_blocks']], [2])
        self.assertEqual([record['row'] for record in case['day_records']], [6])
        self.assertEqual([demand['process_row'] for demand in case['material_demands']], [6])
        self.assertEqual([candidate['process_row'] for candidate in case['delivery_candidates']], [6])
        self.assertTrue(all(item['day_index'] == 2 for item in case['day_assignments']))
        self.assertEqual(case['summary']['process_count'], 1)
        self.assertEqual(compiled['summary']['unmatched_requested_days'], [])
        self.assertEqual(compiled['summary']['gap_count'], len(case['gaps']))
        self.assertTrue(all(gap.get('demand_id') in {None, 'MD-06車-6-M_TC_BATTERY',
                                                     'MD-01车-6-M_TC_BATTERY'}
                            for gap in compiled['gaps']))

    def test_multiple_days_and_invalid_values(self):
        plan, bom, mapping = self._two_day_inputs()
        compiled = compile_inputs(plan, bom, mapping, days=[1, 2])
        self.assertEqual(compiled['summary']['filtered_days'], [1, 2])
        self.assertEqual(compiled['cases'][0]['summary']['process_count'], 2)
        with self.assertRaisesRegex(ValueError, 'day_index starts at 1'):
            compile_inputs(plan, bom, mapping, days=[0])
        with self.assertRaisesRegex(ValueError, 'must not be an empty list'):
            compile_inputs(plan, bom, mapping, days=[])
        with self.assertRaisesRegex(ValueError, 'integers only'):
            compile_inputs(plan, bom, mapping, days=['1'])

    def test_unmatched_day_is_reported(self):
        plan, bom, mapping = self._two_day_inputs()
        compiled = compile_inputs(plan, bom, mapping, days=[11])
        self.assertEqual(compiled['summary']['unmatched_requested_days'], [11])
        self.assertEqual(compiled['cases'][0]['day_records'], [])


# --------------------------------------------------------------------------- #
# 8. mapping assist
# --------------------------------------------------------------------------- #
ASSIST_ROWS = [
    {'row': 5, 'name': '蓄电池检修', 'workstation': '电气班组', 'scopes': {'G5': '6-1'}},
    {'row': 6, 'name': '贯通道检修', 'workstation': '装配班组', 'scopes': {'G6': '6-2'}},    {'row': 7, 'name': '空调机组拆卸', 'workstation': '内装班组', 'scopes': {'W7': '6-1'}},
    {'row': 8, 'name': '迁车至15道', 'workstation': '调试班组', 'scopes': {'G8': '迁车'}},
    {'row': 9, 'name': '客室空调机组检修', 'workstation': '内装班组', 'scopes': {'W9': '6-1'}},
]


class MappingAssistTests(DeliveryFixture):
    def _assist(self, **kwargs):
        plan = self.plan([{
            'name': '01车',
            **plan_cells([
                {'index': 1, 'start_col': 'G', 'end_col': 'N', 'date': '2026/10/26'},
                {'index': 2, 'start_col': 'O', 'end_col': 'V', 'date': '2026/10/27'},
                {'index': 3, 'start_col': 'W', 'end_col': 'AD', 'date': '2026/10/28'},
            ], ASSIST_ROWS),
        }])
        bom = self.bom()
        mapping = parse_mapping(base_mapping_payload([
            {'plan_sheet': '01车', 'row': 5, 'process_name': '蓄电池检修',
             'targets': [target('M_BRANCH_TC', 'M_TC_BATTERY')], 'cargo_mass_source': None},
        ]))
        return build_mapping_assist(plan, bom, mapping, **kwargs)

    def test_four_buckets_are_exclusive_and_complete(self):
        report = self._assist()
        classes = report['classes']
        self.assertEqual(set(classes), {'already_mapped', 'exact_name_candidates',
                                        'fuzzy_candidates', 'unmatched_or_non_material'})
        rows_by_class = {name: {entry['row'] for entry in entries} for name, entries in classes.items()}
        self.assertEqual(rows_by_class['already_mapped'], {5})
        self.assertEqual(rows_by_class['exact_name_candidates'], {6})
        self.assertEqual(rows_by_class['fuzzy_candidates'], {7, 9})
        self.assertEqual(rows_by_class['unmatched_or_non_material'], {8})
        total = sum(len(entries) for entries in classes.values())
        self.assertEqual(total, report['summary']['active_process_count'])
        all_rows = [row for rows in rows_by_class.values() for row in rows]
        self.assertEqual(len(all_rows), len(set(all_rows)), 'a process belongs to exactly one bucket')

    def test_candidate_descriptions_expose_branch_row_code_and_units(self):
        report = self._assist()
        exact = report['classes']['exact_name_candidates'][0]
        self.assertEqual(exact['matched_by'], 'exact_name')
        self.assertFalse(exact['confirmed'])
        candidate = exact['candidates'][0]
        for field in ('bom_sheet', 'l2_code', 'l2_name', 'row', 'code', 'name',
                      'material_line_count', 'unit_distribution', 'confirmed'):
            self.assertIn(field, candidate)
        self.assertEqual(candidate['l2_code'], 'M_BRANCH_GUARD')
        self.assertEqual(candidate['code'], 'M_GUARD_KIT')
        self.assertEqual(candidate['material_line_count'], 3)
        self.assertEqual(candidate['unit_distribution'], {'PC': 2, 'TO1': 1})
        self.assertFalse(candidate['confirmed'])

    def test_fuzzy_candidates_are_top3_confirmed_false(self):
        report = self._assist()
        fuzzy = report['classes']['fuzzy_candidates']
        self.assertTrue(fuzzy)
        for entry in fuzzy:
            self.assertLessEqual(len(entry['candidates']), 3)
            self.assertEqual(entry['matched_by'], 'fuzzy_name')
            for candidate in entry['candidates']:
                self.assertFalse(candidate['confirmed'])
                self.assertEqual(candidate['match_kind'], 'fuzzy_name')
                self.assertIn('similarity', candidate)
            scores = [candidate['similarity'] for candidate in entry['candidates']]
            self.assertEqual(scores, sorted(scores, reverse=True))

    def test_fuzzy_cutoff_is_a_real_filter(self):
        strict = self._assist(fuzzy_cutoff=0.99)
        self.assertEqual(strict['classes']['fuzzy_candidates'], [])
        self.assertTrue(any(entry['reason'] == 'no_bom_candidate'
                            for entry in strict['classes']['unmatched_or_non_material']))

    def test_move_event_rows_never_become_material_candidates(self):
        report = self._assist()
        entry = next(item for item in report['classes']['unmatched_or_non_material']
                     if item['row'] == 8)
        self.assertEqual(entry['reason'], 'move_event_only')
        self.assertEqual(entry['candidates'], [])

    def test_day_pilot_ranking_prefers_confirmable_days(self):
        report = self._assist()
        pilots = report['day_pilots']
        self.assertEqual(pilots['total_day_blocks'], 3)
        self.assertEqual(len(pilots['top']), 3)
        self.assertEqual([item['rank'] for item in pilots['top']], [1, 2, 3])
        best = pilots['top'][0]
        self.assertEqual(best['day_index'], 1)
        self.assertEqual(best['pilot_score'], 4 + 2)
        for field in ('day_index', 'day_label', 'date_iso', 'date_anomaly',
                      'mapped_processes', 'exact_candidate_processes',
                      'fuzzy_candidate_processes', 'non_material_processes',
                      'workstations', 'cars'):
            self.assertIn(field, best)
        self.assertEqual(best['date_iso'], '2026-10-26')
        self.assertFalse(best['date_anomaly'])
        self.assertEqual([item['row'] for item in best['mapped_processes']], [5])
        self.assertEqual([item['row'] for item in best['non_material_processes']], [8])
        # 06-1 (蓄电池检修) and 06-2 (贯通道检修) both start on day 1.
        self.assertEqual(best['cars'], [1, 2])
        self.assertEqual(pilots['all_ranked'][0]['day_index'], 1)
        self.assertFalse(any(item['date_anomaly'] for item in pilots['top']))

    def test_anomalous_date_loses_points(self):
        plan = self.plan([{
            'name': '01车',
            **plan_cells([
                {'index': 1, 'start_col': 'G', 'end_col': 'N', 'date': {'formula': 'G1+1', 'value': 5}},
                {'index': 2, 'start_col': 'O', 'end_col': 'V', 'date': '2026/10/26'},
            ], ASSIST_ROWS),
        }])
        bom = self.bom()
        mapping = parse_mapping(base_mapping_payload([
            {'plan_sheet': '01车', 'row': 5, 'process_name': '蓄电池检修',
             'targets': [target('M_BRANCH_TC', 'M_TC_BATTERY')], 'cargo_mass_source': None},
        ]))
        report = build_mapping_assist(plan, bom, mapping)
        by_day = {item['day_index']: item for item in report['day_pilots']['top']}
        self.assertTrue(by_day[1]['date_anomaly'])
        self.assertEqual(by_day[1]['date_iso'], None)
        self.assertLessEqual(by_day[1]['pilot_score'], 0)

    def test_name_normalization_ignores_whitespace(self):
        self.assertEqual(normalize_name('转向架 与车体\n连接'), '转向架与车体连接')
        self.assertEqual(normalize_name(None), '')


# --------------------------------------------------------------------------- #
# 9. process dictionary
# --------------------------------------------------------------------------- #
class ProcessDictionaryTests(DeliveryFixture):
    def test_hidden_sheets_are_explicitly_ignored(self):
        path = write_workbook(self.tmp / 'process.xlsx', [
            {'name': '工艺流程表', 'cells': {
                'A1': '序号', 'B1': '工序名称',
                'A2': 1, 'B2': '车辆吹扫',
                'A3': 2, 'B3': '车辆预检',
                'A4': 3, 'B4': '车辆吹扫',
            }},
            {'name': '转向架', 'cells': {
                'A1': '序号2', 'C1': '标准\n工序名称',
                'A2': 1, 'C2': '转向架整体分解',
            }},
            {'name': '委外清单', 'state': 'hidden', 'cells': {
                'B1': '工序名称', 'B2': '不应出现的隐藏表工序',
            }},
            {'name': '工艺文件清单', 'state': 'veryHidden', 'cells': {
                'B1': '工序名称', 'B2': '同样必须忽略',
            }},
        ])
        result = parse_process_dictionary(str(path))
        self.assertEqual(result['hidden_sheet_names'], ['委外清单', '工艺文件清单'])
        self.assertEqual(result['visible_sheet_names'], ['工艺流程表', '转向架'])
        self.assertEqual([entry['name'] for entry in result['ignored_hidden_sheets']],
                         ['委外清单', '工艺文件清单'])
        for entry in result['ignored_hidden_sheets']:
            self.assertEqual(entry['reason'], 'hidden worksheet ignored by design')
        visible_names = {entry['name']: entry['names'] for entry in result['sheets']
                         if not entry['hidden']}
        self.assertEqual(visible_names['工艺流程表'], ['车辆吹扫', '车辆预检'])
        self.assertEqual(visible_names['转向架'], ['转向架整体分解'])
        for entry in result['sheets']:
            if entry['hidden']:
                self.assertTrue(entry['ignored'])
                self.assertEqual(entry['names'], [])
        self.assertTrue(result['source_unchanged'])

    def test_visible_only_false_reads_hidden_sheets(self):
        path = write_workbook(self.tmp / 'process.xlsx', [
            {'name': '委外清单', 'state': 'hidden', 'cells': {'B1': '工序名称', 'B2': '受电弓维修'}},
        ])
        result = parse_process_dictionary(str(path), visible_only=False)
        self.assertEqual(result['hidden_sheet_names'], ['委外清单'])
        self.assertEqual(result['ignored_hidden_sheets'], [])
        self.assertEqual(result['sheets'][0]['names'], ['受电弓维修'])

    def test_workbook_without_header_yields_no_names(self):
        path = write_workbook(self.tmp / 'process.xlsx', [
            {'name': '无表头', 'cells': {'A1': '随便', 'B2': '不该被读成工序'}},
        ])
        result = parse_process_dictionary(str(path))
        self.assertEqual(result['sheets'][0]['header'], None)
        self.assertEqual(result['sheets'][0]['names'], [])


# --------------------------------------------------------------------------- #
# 10. report serialisation
# --------------------------------------------------------------------------- #
class ReportSerialisationTests(DeliveryFixture):
    def test_report_is_strict_json(self):
        plan = self.plan([{
            'name': '01车',
            **plan_cells([{'index': 1, 'start_col': 'G', 'end_col': 'N', 'date': '2026/10/26'}],
                         ASSIST_ROWS),
        }])
        bom = self.bom()
        mapping = parse_mapping(base_mapping_payload([]))
        report = build_mapping_assist(plan, bom, mapping)
        text = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
        self.assertIn('already_mapped', text)
        self.assertEqual(json.loads(text)['assist_version'], report['assist_version'])

    def test_multi_train_car_prefix_and_non_car_free_text(self):
        path = write_workbook(self.tmp / 'multi_train.xlsx', [{
            'name': '02车',
            **plan_cells([{'index': 1, 'start_col': 'G', 'end_col': 'N', 'date': '2026/10/26'}], [
                {'row': 5, 'name': '蓄电池检修', 'workstation': '电气班组', 'scopes': {'G5': '7-1'}},
                {'row': 6, 'name': '贯通道检修', 'workstation': '装配班组', 'scopes': {'G6': '07-1/6'}},
                {'row': 7, 'name': '阀类安装', 'workstation': '装配班组', 'scopes': {'G7': '12-6/5/4/3/2/1'}},
                {'row': 8, 'name': '门板作业', 'workstation': '内装班组', 'scopes': {'G8': '2026-10-26'}},
                {'row': 9, 'name': '中文说明', 'workstation': '内装班组', 'scopes': {'G9': '1.车门安装调整（1车）'}},
            ]),
        }])
        parsed = parse_plan(str(path))
        procs = {p.row: p.scopes[0] for p in parsed['sheets'][0].processes}
        self.assertEqual((procs[5].parse_status, procs[5].cars), ('cars', [1]))
        self.assertEqual((procs[6].parse_status, procs[6].cars), ('cars', [1, 6]))
        self.assertEqual((procs[7].parse_status, procs[7].cars), ('cars', [6, 5, 4, 3, 2, 1]))
        self.assertEqual((procs[8].parse_status, procs[8].cars), ('free_text', []))
        self.assertEqual((procs[9].parse_status, procs[9].cars), ('free_text', []))


if __name__ == '__main__':
    unittest.main()
