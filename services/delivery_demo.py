"""Deterministic read-only OOXML demo workbooks, constants, and synthetic parameter defaults."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any
import zipfile
from xml.sax.saxutils import escape

from delivery_input.mapping import OPTIONAL_TOP_LEVEL, REQUIRED_TOP_LEVEL
from delivery_input.xlsx import index_to_col

VERSION = '1.1.0'
DRAFT_VERSION = '1.0.0'
DRAFT_DIR = Path('projects') / 'delivery_drafts'
DRAFT_SUFFIX = '.json'
MAX_DRAFT_CHARS = 1_000_000
MAX_SOURCE_BYTES = 120_000_000
MAX_MAP_PROJECT_FILES = 300
MAX_MAP_PROJECTS = 40
MAX_MAP_PROJECT_BYTES = 50_000_000
MAX_NAMES_PER_PROJECT = 24
MAX_SNAPSHOTS = 50
SKIP_MAP_SUBDIRS = {'delivery_drafts', 'cad-workbench', 'cad-layer-reviews', 'cad-raw-overlays'}
ARCHIVE_MAP_PREFIXES = ('S3联调_', '标注验收_')
ARCHIVE_MAP_SUBDIRS = {
    '界面编辑验收', 'S5验收', 'S5标注验收', 'V1验收', '诊断边界',
    'cad-fitting', 'cad-pipeline-independent', 'business',
    '原图转系统独立复核', '系统图纸独立复核',
    '参考线脚本转格-20261203', 'Agent修复试验', '边线间通道修正V2', '验收副本',
}
DEFAULT_ROUTING_MODE = 'planned_roads'
SOURCE_MODES = ('real', 'builtin_demo', 'custom', 'preprocessed_json')
OVERRIDE_KEYS = REQUIRED_TOP_LEVEL | OPTIONAL_TOP_LEVEL

# The demo workbook is written with a fixed OOXML timestamp so rebuilding it
# yields byte-identical files (stable SHA-256) instead of a fresh random hash.
_DEMO_ZIP_TIME = (2026, 11, 1, 0, 0, 0)
_SHEET_NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
_REL_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
_PKG_REL_NS = 'http://schemas.openxmlformats.org/package/2006/relationships'
_WORKSHEET_TYPE = f'{_REL_NS}/worksheet'
_DRAFT_NAME_RE = re.compile(r'^[\w\u4e00-\u9fff（）()、·\- ]{1,80}$', re.UNICODE)
_BAD_NAME_CHARS = ('/', '\\', ':', '*', '?', '"', '<', '>', '|')



def _cell_xml(ref: str, value) -> str:
    if isinstance(value, bool):
        return f'<c r="{ref}" t="inlineStr"><is><t>{str(value).lower()}</t></is></c>'
    if isinstance(value, (int, float)):
        return f'<c r="{ref}"><v>{value}</v></c>'
    return f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>'


def _sheet_xml(sheet: dict) -> str:
    rows: dict[int, list[str]] = {}
    for ref, value in (sheet.get('cells') or {}).items():
        row = int(''.join(char for char in ref if char.isdigit()))
        rows.setdefault(row, []).append(_cell_xml(ref, value))
    body = ''.join(f'<row r="{row}">{"".join(items)}</row>' for row, items in sorted(rows.items()))
    merges = sheet.get('merges') or []
    merge_xml = ''
    if merges:
        merge_xml = (f'<mergeCells count="{len(merges)}">'
                     + ''.join(f'<mergeCell ref="{ref}"/>' for ref in merges)
                     + '</mergeCells>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<worksheet xmlns="{_SHEET_NS}"><dimension ref="A1:AZ200"/>'
            f'<sheetData>{body}</sheetData>{merge_xml}</worksheet>')


def _write_demo_workbook(path: Path, sheets: list[dict]) -> Path:
    workbook_sheets, rels = [], []
    for position, sheet in enumerate(sheets, start=1):
        state = sheet.get('state', 'visible')
        state_attr = '' if state == 'visible' else f' state="{state}"'
        workbook_sheets.append(
            f'<sheet name="{escape(sheet["name"])}" sheetId="{position}"{state_attr} r:id="rId{position}"/>')
        rels.append(f'<Relationship Id="rId{position}" Type="{_WORKSHEET_TYPE}" '
                    f'Target="worksheets/sheet{position}.xml"/>')
    workbook = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<workbook xmlns="{_SHEET_NS}" xmlns:r="{_REL_NS}"><sheets>'
                + ''.join(workbook_sheets) + '</sheets></workbook>')
    rels_xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<Relationships xmlns="{_PKG_REL_NS}">' + ''.join(rels) + '</Relationships>')

    def put(archive: zipfile.ZipFile, name: str, text: str) -> None:
        info = zipfile.ZipInfo(name, date_time=_DEMO_ZIP_TIME)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o644 << 16
        archive.writestr(info, text)

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        put(archive, 'xl/workbook.xml', workbook)
        put(archive, 'xl/_rels/workbook.xml.rels', rels_xml)
        for position, sheet in enumerate(sheets, start=1):
            put(archive, f'xl/worksheets/sheet{position}.xml', _sheet_xml(sheet))
    return path


DEMO_BOM_SHEET = 'BOM清单 (A批次普通)'
DEMO_PLAN_SHEET = '01车'
# The compiler identifies a day by its *day-block* index (``day_index``), so the
# demo keeps 12 blocks — the same shape as the real 01车 sheet — and puts the
# pilot schedule in blocks 11/12 (第11天/第12天).  Blocks 1..10 deliberately have
# no date and no schedule, mirroring the real workbook's retained day-header
# anomalies without inventing dates.
DEMO_DAY_SPECS = (
    [{'index': index, 'date': None} for index in range(1, 11)]
    + [{'index': 11, 'date': '2026/10/26'}, {'index': 12, 'date': '2026/10/27'}]
)
_DAY_START_COLUMN = 7  # column G
_DAY_WIDTH = 8
# 2 already-mapped processes (rows 5/6), 2 exact-name candidates (7/8),
# 1 fuzzy candidate (9) and one move-event row (10) that must stay non-material.
DEMO_PROCESS_ROWS = [
    {'row': 5, 'name': '蓄电池检修', 'workstation': '电气班组', 'scopes': {11: '6-1', 12: '6-6'}},
    {'row': 6, 'name': '贯通道检修', 'workstation': '装配班组', 'scopes': {11: '6-2'}},
    {'row': 7, 'name': '客室空调机组', 'workstation': '内装班组', 'scopes': {11: '6-1'}},
    {'row': 8, 'name': '牵引电机', 'workstation': '电气班组', 'scopes': {12: '6-3'}},
    {'row': 9, 'name': '制动闸片检修', 'workstation': '制动班组', 'scopes': {11: '6-1'}},
    {'row': 10, 'name': '迁车至15道', 'workstation': '调试班组', 'scopes': {12: '迁车'}},
]
DEMO_BOM_ROWS = [
    ('.1', 'M_ROOT', '市域轨交架修项目A批次BOM', 1, 'PC', '项目'),
    ('..2', 'M_BRANCH_TC', 'TC车架修A批次', 2, 'PC', '分支'),
    ('...3', 'M_BATTERY', '蓄电池检修', 4, 'KG', '物料'),
    ('....4', 'M_BATTERY_CELL', '蓄电池单节', 1, 'G', '物料'),
    ('...3', 'M_GUARD', '贯通道检修', 1, 'PC', '物料'),
    ('....4', 'M_GUARD_SEAL', '贯通道密封件', 1, 'PC', '物料'),
    ('...3', 'M_AC', '客室空调机组', 3, 'PC', '物料'),
    ('...3', 'M_MOTOR', '牵引电机', 1, 'PC', '物料'),
    ('...3', 'M_BRAKE', '制动闸片安装', 96, 'PC', '物料'),
]

# The daily demo backlog lists the plan and its package as separate work items.
# These links are specific to the fixed demo sheets, not a name-matching rule.
DEMO_BACKLOG_PACKAGES = {
    5: 'M_BATTERY', 6: 'M_GUARD', 7: 'M_AC', 8: 'M_MOTOR', 9: 'M_BRAKE',
}


def demo_plan_sheet() -> dict:
    cells: dict[str, Any] = {}
    merges: list[str] = []
    for position, spec in enumerate(DEMO_DAY_SPECS):
        start = _DAY_START_COLUMN + position * _DAY_WIDTH
        end = start + _DAY_WIDTH - 1
        columns = [index_to_col(index) for index in range(start, end + 1)]
        cells[f'{columns[0]}1'] = f'第{spec["index"]}天'
        merges.append(f'{columns[0]}1:{columns[-1]}1')
        if spec['date'] is not None:
            cells[f'{columns[0]}2'] = spec['date']
        for slot, letter in enumerate(columns, start=1):
            cells[f'{letter}3'] = slot
    cells['B4'] = '车体检修区'
    for row in DEMO_PROCESS_ROWS:
        ref = row['row']
        cells[f'B{ref}'] = row['name']
        cells[f'A{ref}'] = ref - 4
        cells[f'C{ref}'] = row['workstation']
        cells[f'E{ref}'] = 'TC'
        for day_index, value in row['scopes'].items():
            start = _DAY_START_COLUMN + (day_index - 1) * _DAY_WIDTH
            cells[f'{index_to_col(start)}{ref}'] = value
    return {'name': DEMO_PLAN_SHEET, 'cells': cells, 'merges': merges}


def demo_bom_sheet() -> dict:
    cells: dict[str, Any] = {'A1': '层级', 'C1': '类型', 'D1': '编码', 'E1': '名称',
                             'G1': '组件数量', 'H1': '单位', 'I1': '备注'}
    for position, (prefix, code, name, qty, unit, item_type) in enumerate(DEMO_BOM_ROWS, start=2):
        cells.update({f'A{position}': prefix, f'C{position}': item_type, f'D{position}': code,
                      f'E{position}': name, f'G{position}': qty, f'H{position}': unit})
    return {'name': DEMO_BOM_SHEET, 'cells': cells, 'merges': []}


def demo_mapping_payload() -> dict:
    return {
        'mapping_version': '1.0.0-builtin-demo',
        'notes': [
            '内置演示映射：仅两行已核对锚点（蓄电池检修 / 贯通道检修），其余同名行不自动生成物料包。',
            '演示数据为只读 OOXML，由 delivery_api 生成；不代表任何真实业务结论。',
        ],
        'plan': {'sheets': [{'sheet': DEMO_PLAN_SHEET, 'case_id': 'demo-06car'}],
                 'slot_index_is_clock_time': False,
                 'note': '第 11/12 天，槽位 1..8 只是日内序号，不解读为钟点。'},
        'bom': {'sheets': [DEMO_BOM_SHEET]},
        'branches': [{
            'bom_sheet': DEMO_BOM_SHEET, 'l2_code': 'M_BRANCH_TC', 'l2_name': 'TC车架修A批次',
            'car_scope': {'mode': 'explicit_cars', 'cars': [1, 2, 3, 4, 5, 6]},
            'evidence': '演示 BOM 第 2 层 TC车架修A批次；演示排程格使用 6-x 车位标记',
        }],
        'instances': [
            {'plan_sheet': DEMO_PLAN_SHEET, 'row': 5, 'process_name': '蓄电池检修',
             'targets': [{'bom_sheet': DEMO_BOM_SHEET, 'l2_code': 'M_BRANCH_TC',
                          'target_code': 'M_BATTERY', 'quantity_mode': 'per_node_as_written',
                          'unit_rule': 'as_written', 'include_descendants': True}],
             'cargo_mass_source': 'missing',
             'note': '演示锚点：第 11/12 天排程，BOM 内含 KG 与 G 两种单位'},
            {'plan_sheet': DEMO_PLAN_SHEET, 'row': 6, 'process_name': '贯通道检修',
             'targets': [{'bom_sheet': DEMO_BOM_SHEET, 'l2_code': 'M_BRANCH_TC',
                          'target_code': 'M_GUARD', 'quantity_mode': 'per_node_as_written',
                          'unit_rule': 'as_written', 'include_descendants': True}],
             'cargo_mass_source': 'missing',
             'note': '演示锚点：第 11 天排程'},
        ],
        'car_vehicle_types': {
            str(car): {'vehicle_type_id': 'DEMO_FORK_2T', 'source': '演示配置', 'confirmed': True}
            for car in range(1, 7)
        },
        'quantity_rules': {'mode': 'per_node_as_written', 'parent_child_multiplication': False,
                           'mass_conversion': 'KG/G only', 'note': '演示数值不是实测载荷'},
        'package_rules': {'dedup_mode': 'one_package_per_process', 'include_target_row': True,
                          'empty_package_policy': 'gap'},
        'delivery_rules': {'locations': {}, 'load_mass_source': None,
                           'candidate_policy': 'blocked_by_gaps',
                           'note': '演示未绑定图纸位置与工装流，缺项由参数门禁拦截'},
        'synthetic_overlay': None,
    }


def demo_defaults() -> dict:
    """The synthetic test parameter set the UI can fill with one click."""
    return {
        'scenario_kind': 'synthetic',
        'origin_s': 0.0,
        'end_s': 7200.0,
        'pickup_id': 'DEMO_STORE',
        'pickup_name': '演示取货点（合成）',
        'delivery_id': 'DEMO_STATION',
        'delivery_name': '演示送货点（合成）',
        'cargo_mass_kg': 120.0,
        'load_s': 300.0,
        'unload_s': 300.0,
        'release_s': 0.0,
        'due_s': 3600.0,
        'distance_m': 40.0,
        'travel_s': 60.0,
        'vehicle': {'id': 'DEMO_V1', 'type_id': 'DEMO_FORK_2T', 'capacity_kg': 1000.0},
        'tool': None,
        'notes': ['合成测试参数：不代表现场实测位置、载荷或时间窗。'],
    }
