"""Generate Excel test workbooks and verified 3-scenario dual-train test data.

Source workbooks and map files in 系统输入/ and projects/最终版/ remain strictly read-only.
Outputs:
- examples/dual_train_test_data/02车计划（双列测试）.xlsx (53-day full schedule for 02车)
- examples/dual_train_test_data/双列工况测试计划_01车与02车.xlsx (3-day dual-sheet scenario workbook)
- projects/delivery_drafts/双列工况01_*.json .. 03_*.json (restorable in /daily-plan)
- outputs/plant_cases/saved_replays/双列工况01_*.bundle.json .. 03_*.bundle.json (openable in /plant-viewer)
- examples/dual_train_test_data/*.json, manifest.json, verification_report.json, README.md
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import re
import sys
import zipfile
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from daily_planning import DailyPlanningWorkspace
from delivery_api import DeliveryWorkspace
from delivery_input.plan_parser import parse_plan
from delivery_input.preprocessor import preprocess_loaded
from delivery_input.xlsx import index_to_col, sha256_file
from plant_api import PlantWorkspace
from plant_problem import compile_plant_problem

PLAN_REL = '系统输入/01车计划.xlsx'
BOM_REL = '系统输入/市域轨交架修项目一期Bom清单20261201.xlsx'
MAP_REL = 'projects/最终版/最终版（真的）/示范车间-通道带布局V3.json'

WORKBOOK_07_REL = 'examples/dual_train_test_data/02车计划（双列测试）.xlsx'
WORKBOOK_DUAL_REL = 'examples/dual_train_test_data/双列工况测试计划_01车与02车.xlsx'

_SHEET_NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
_REL_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
_PKG_REL_NS = 'http://schemas.openxmlformats.org/package/2006/relationships'
_WORKSHEET_TYPE = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet'
_STYLES_TYPE = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles'
_FIXED_ZIP_TIME = (2026, 12, 8, 17, 25, 0)


def _styles_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<styleSheet xmlns="{_SHEET_NS}">'
        '<fonts count="4">'
        '<font><sz val="10"/><name val="Microsoft YaHei"/></font>'
        '<font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="Microsoft YaHei"/></font>'
        '<font><b/><sz val="10"/><color rgb="FF1E3A5F"/><name val="Microsoft YaHei"/></font>'
        '<font><sz val="9"/><color rgb="FF0F5132"/><name val="Microsoft YaHei"/></font>'
        '</fonts>'
        '<fills count="6">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FF1E3A5F"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFD9E2EC"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFEEF2F6"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFD1E7DD"/></patternFill></fill>'
        '</fills>'
        '<borders count="2">'
        '<border><left/><right/><top/><bottom/><diagonal/></border>'
        '<border>'
        '<left style="thin"><color rgb="FFCBD5E1"/></left>'
        '<right style="thin"><color rgb="FFCBD5E1"/></right>'
        '<top style="thin"><color rgb="FFCBD5E1"/></top>'
        '<bottom style="thin"><color rgb="FFCBD5E1"/></bottom>'
        '<diagonal/></border>'
        '</borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="6">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
        '<xf numFmtId="0" fontId="2" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>'
        '<xf numFmtId="0" fontId="2" fillId="4" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>'
        '<xf numFmtId="0" fontId="3" fillId="5" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
        '</cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        '</styleSheet>'
    )


def _cell_xml(ref: str, value, style_idx: int) -> str:
    if isinstance(value, bool):
        text = 'TRUE' if value else 'FALSE'
        return f'<c r="{ref}" t="inlineStr" s="{style_idx}"><is><t>{text}</t></is></c>'
    if isinstance(value, (int, float)):
        return f'<c r="{ref}" s="{style_idx}"><v>{value}</v></c>'
    text = escape(str(value))
    return f'<c r="{ref}" t="inlineStr" s="{style_idx}"><is><t xml:space="preserve">{text}</t></is></c>'


def _build_sheet_xml(sheet: dict) -> str:
    num_days = int(sheet['num_days'])
    last_col_idx = 6 + num_days * 8
    last_col = index_to_col(last_col_idx)
    max_row = max((r for (_, r) in sheet['cells']), default=3)

    cols_xml = [
        '<col min="1" max="1" width="6" customWidth="1"/>',
        '<col min="2" max="2" width="24" customWidth="1"/>',
        '<col min="3" max="3" width="12" customWidth="1"/>',
        '<col min="4" max="4" width="38" customWidth="1"/>',
        '<col min="5" max="5" width="10" customWidth="1"/>',
        '<col min="6" max="6" width="18" customWidth="1"/>',
    ]
    if last_col_idx >= 7:
        cols_xml.append(f'<col min="7" max="{last_col_idx}" width="6.5" customWidth="1"/>')

    by_row: dict[int, list[tuple[int, str, object, int]]] = {}
    for (col_idx, row_idx), (val, style_idx) in sheet['cells'].items():
        if val is None or val == '':
            continue
        by_row.setdefault(row_idx, []).append((col_idx, index_to_col(col_idx), val, style_idx))

    row_nodes = []
    for r_idx in range(1, max_row + 1):
        ht = ' ht="22" customHeight="1"' if r_idx <= 3 else ''
        items = sorted(by_row.get(r_idx, []), key=lambda x: x[0])
        c_xml = ''.join(_cell_xml(f'{col_l}{r_idx}', val, s_idx) for _, col_l, val, s_idx in items)
        row_nodes.append(f'<row r="{r_idx}"{ht}>{c_xml}</row>')

    merges_xml = ''
    if sheet['merges']:
        m_tags = ''.join(f'<mergeCell ref="{m}"/>' for m in sheet['merges'])
        merges_xml = f'<mergeCells count="{len(sheet["merges"])}">{m_tags}</mergeCells>'

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{_SHEET_NS}">'
        f'<dimension ref="A1:{last_col}{max_row}"/>'
        '<sheetViews><sheetView tabSelected="1" workbookViewId="0">'
        '<pane xSplit="6" ySplit="3" topLeftCell="G4" activePane="bottomRight" state="frozen"/>'
        '</sheetView></sheetViews>'
        '<sheetFormatPr defaultRowHeight="20"/>'
        f'<cols>{"".join(cols_xml)}</cols>'
        f'<sheetData>{"".join(row_nodes)}</sheetData>'
        f'{merges_xml}'
        '</worksheet>'
    )


def write_xlsx_workbook(path: Path, sheets: list[dict]) -> Path:
    """Write a standards-compliant OOXML workbook using stdlib zipfile."""
    sheet_tags = []
    rel_tags = []
    content_overrides = [
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
    ]
    for idx, sh in enumerate(sheets, start=1):
        sheet_tags.append(f'<sheet name="{escape(sh["name"])}" sheetId="{idx}" r:id="rId{idx}"/>')
        rel_tags.append(f'<Relationship Id="rId{idx}" Type="{_WORKSHEET_TYPE}" Target="worksheets/sheet{idx}.xml"/>')
        content_overrides.append(
            f'<Override PartName="/xl/worksheets/sheet{idx}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
    rel_tags.append(f'<Relationship Id="rId{len(sheets) + 1}" Type="{_STYLES_TYPE}" Target="styles.xml"/>')

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'{"".join(content_overrides)}'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_PKG_REL_NS}">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{_SHEET_NS}" xmlns:r="{_REL_NS}"><sheets>{"".join(sheet_tags)}</sheets></workbook>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_PKG_REL_NS}">{"".join(rel_tags)}</Relationships>'
    )

    def _put(arc: zipfile.ZipFile, arc_name: str, text: str) -> None:
        info = zipfile.ZipInfo(arc_name, date_time=_FIXED_ZIP_TIME)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o644 << 16
        arc.writestr(info, text.encode('utf-8'))

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as arc:
        _put(arc, '[Content_Types].xml', content_types)
        _put(arc, '_rels/.rels', root_rels)
        _put(arc, 'xl/workbook.xml', workbook_xml)
        _put(arc, 'xl/_rels/workbook.xml.rels', wb_rels)
        _put(arc, 'xl/styles.xml', _styles_xml())
        for idx, sh in enumerate(sheets, start=1):
            _put(arc, f'xl/worksheets/sheet{idx}.xml', _build_sheet_xml(sh))
    return path


def _init_sheet_header(name: str, day_dates: list[str]) -> dict:
    cells: dict[tuple[int, int], tuple[object, int]] = {}
    merges: list[str] = []
    headers = ['序号', '工序名称', '工位', '工序工作项点', '适用车型', '工序负责人']
    for col_idx, h in enumerate(headers, start=1):
        cells[(col_idx, 1)] = (h, 1)
        col_l = index_to_col(col_idx)
        merges.append(f'{col_l}1:{col_l}3')
    for d_idx, iso in enumerate(day_dates, start=1):
        start_c = 7 + (d_idx - 1) * 8
        end_c = start_c + 7
        sc_l, ec_l = index_to_col(start_c), index_to_col(end_c)
        cells[(start_c, 1)] = (f'第{d_idx}天', 1)
        merges.append(f'{sc_l}1:{ec_l}1')
        cells[(start_c, 2)] = (iso, 2)
        merges.append(f'{sc_l}2:{ec_l}2')
        for slot in range(1, 9):
            cells[(start_c + slot - 1, 3)] = (slot, 2)
    return {'name': name, 'num_days': len(day_dates), 'cells': cells, 'merges': merges}


def _rewrite_07_text(text: str) -> str:
    txt = re.sub(r'(?m)^6\s*-', '7-', text)
    return txt.replace('01车', '02车')


def _put_scope(sheet: dict, row_idx: int, day_idx: int, start_h: int, end_h: int, text: str, end_day_idx: int | None = None) -> None:
    d_end = day_idx if end_day_idx is None else end_day_idx
    sc = 7 + (day_idx - 1) * 8 + (max(1, min(8, start_h)) - 1)
    ec = 7 + (d_end - 1) * 8 + (max(1, min(8, end_h)) - 1)
    sheet['cells'][(sc, row_idx)] = (text, 4)
    if ec > sc:
        sheet['merges'].append(f'{index_to_col(sc)}{row_idx}:{index_to_col(ec)}{row_idx}')


def build_07_full_workbook(plan_06: dict) -> dict:
    """Build 53-day 02车 workbook from 01车 (2), shifted +10 days + 轮缘润滑装置系统检修."""
    s2 = next(s for s in plan_06['sheets'] if s.name == '01车 (2)')
    base_start = date.fromisoformat(s2.day_blocks[0].date_iso) + timedelta(days=10)
    day_dates = [(base_start + timedelta(days=i)).isoformat() for i in range(len(s2.day_blocks))]
    sh = _init_sheet_header('02车', day_dates)

    # Group processes by region order while preserving row 4 (region=None) and region transitions
    last_region = None
    row_cursor = 4
    flange_inserted = False

    def _add_region_banner(title: str) -> None:
        nonlocal row_cursor
        sh['cells'][(2, row_cursor)] = (title, 3)
        end_c = index_to_col(6 + len(day_dates) * 8)
        sh['merges'].append(f'B{row_cursor}:{end_c}{row_cursor}')
        row_cursor += 1

    def _add_flange_row() -> None:
        nonlocal row_cursor
        sh['cells'][(1, row_cursor)] = ('85a', 5)
        sh['cells'][(2, row_cursor)] = ('轮缘润滑装置系统检修', 0)
        sh['cells'][(3, row_cursor)] = ('装配班组', 5)
        sh['cells'][(4, row_cursor)] = ('轮缘润滑装置气动泵、分配器、控制电磁阀及软管检修更换（02车轮缘润滑专属）', 0)
        sh['cells'][(5, row_cursor)] = ('TC', 5)
        sh['cells'][(6, row_cursor)] = ('负责人：于雷\n技术：周博', 0)
        _put_scope(sh, row_cursor, 19, 5, 8, '7-1/6')
        _put_scope(sh, row_cursor, 20, 1, 4, '7-1/6')
        row_cursor += 1

    for proc in s2.processes:
        if proc.region_title and proc.region_title != last_region:
            if last_region == '车体检修区' and not flange_inserted:
                _add_flange_row()
                flange_inserted = True
            _add_region_banner(proc.region_title)
            last_region = proc.region_title

        vals = [
            (1, proc.serial_raw, 5),
            (2, proc.name, 0),
            (3, proc.workstation, 5),
            (4, proc.work_item, 0),
            (5, proc.car_type_raw, 5),
            (6, proc.owner_raw, 0),
        ]
        for c_i, val, st in vals:
            if val not in (None, ''):
                sh['cells'][(c_i, row_cursor)] = (val, st)
        for sc in proc.scopes:
            _put_scope(
                sh, row_cursor, sc.day_index, sc.start_hour, sc.end_hour,
                _rewrite_07_text(sc.text), end_day_idx=sc.end_day_index,
            )
        row_cursor += 1

    if not flange_inserted:
        _add_flange_row()
    return sh


def build_dual_3day_workbook(plan_06: dict) -> dict:
    """Build concise 3-day dual-sheet workbook (01车 & 02车) matching 工况01/02/03."""
    s2 = next(s for s in plan_06['sheets'] if s.name == '01车 (2)')
    meta_by_name = {}
    for pr in s2.processes:
        meta_by_name.setdefault(pr.name, pr)

    dates = ['2026-12-08', '2026-12-09', '2026-12-10']

    def _populate_sheet(sheet_name: str, regions: list[tuple[str, list[dict]]]) -> dict:
        sh = _init_sheet_header(sheet_name, dates)
        r = 4
        serial = 1
        end_c = index_to_col(6 + len(dates) * 8)
        for region_name, procs in regions:
            sh['cells'][(2, r)] = (region_name, 3)
            sh['merges'].append(f'B{r}:{end_c}{r}')
            r += 1
            for item in procs:
                pname = item['name']
                ref = meta_by_name.get(pname)
                sh['cells'][(1, r)] = (serial, 5)
                sh['cells'][(2, r)] = (pname, 0)
                sh['cells'][(3, r)] = (item.get('workstation') or (ref.workstation if ref else '装配班组'), 5)
                sh['cells'][(4, r)] = (item.get('work_item') or (ref.work_item if ref else pname), 0)
                sh['cells'][(5, r)] = (item.get('car_type') or (ref.car_type_raw if ref else '全列'), 5)
                if ref and ref.owner_raw:
                    sh['cells'][(6, r)] = (ref.owner_raw, 0)
                for day_idx, sh_h, eh_h, marker in item['schedules']:
                    _put_scope(sh, r, day_idx, sh_h, eh_h, marker)
                r += 1
                serial += 1
        return sh

    sheet_06 = _populate_sheet('01车', [
        ('车体检修区', [
            {'name': '贯通道折棚安装', 'schedules': [(2, 5, 8, '6-2/3/4/5/6')]},
            {'name': '撒砂控制单元安装', 'schedules': [(1, 1, 4, '6-1/2/5/6'), (3, 1, 4, '6-1/2/5/6')]},
            {'name': '制动控制单元安装', 'schedules': [(1, 1, 4, '6-4/5/6'), (3, 5, 6, '6-4/5/6')]},
            {'name': '制动系统阀类安装', 'schedules': [(1, 5, 8, '6-1/2/3/4/5/6'), (3, 5, 8, '6-1/2/3/4/5/6')]},
        ]),
        ('L-16&L-17架车区', [
            {'name': '受流器安装', 'schedules': [(2, 1, 4, '6-1/2/3/4/5/6')]},
            {'name': '落车', 'schedules': [(1, 1, 4, '6-3/4'), (2, 1, 4, '6-2'), (3, 1, 2, '6-4')]},
        ]),
        ('L-15车顶作业区', [
            {'name': '司机室空调安装', 'schedules': [(2, 5, 8, '6-1')]},
        ]),
        ('L-16落车称重区', [
            {'name': '落车调整', 'schedules': [(1, 1, 4, '6-5/6'), (2, 1, 4, '6-4'), (3, 1, 4, '6-6')]},
            {'name': '转向架与车体机械连接', 'schedules': [(1, 1, 4, '6-5/6'), (2, 1, 4, '6-4'), (3, 1, 4, '6-6')]},
            {'name': '转向架与车体电气连接', 'schedules': [(1, 5, 8, '6-5/6'), (2, 5, 8, '6-3'), (3, 5, 8, '6-5')]},
        ]),
    ])

    sheet_07 = _populate_sheet('02车', [
        ('车体检修区', [
            {'name': '客室风道检修', 'schedules': [(1, 1, 4, '7-5/6')]},
            {'name': '蓄电池检修', 'schedules': [(1, 1, 4, '7-1/6'), (2, 1, 4, '7-1/6'), (3, 5, 6, '7-1/6')]},
            {'name': '车下电气检修', 'schedules': [(1, 1, 4, '7-2')]},
            {'name': '制动电阻安装', 'schedules': [(2, 5, 8, '7-2/3'), (3, 5, 8, '7-2/3')]},
            {'name': '司控台面板改造', 'schedules': [(1, 1, 4, '7-1/6')]},
            {'name': '司机室、客室内装检修', 'schedules': [(1, 5, 8, '7-5/6')]},
            {'name': 'PIS系统检修', 'schedules': [(1, 5, 8, '7-4/5/6')]},
            {'name': '撒砂装置检修', 'schedules': [(1, 5, 8, '7-5')]},
            {'name': '制动系统检修', 'schedules': [(1, 5, 8, '7-5')]},
            {
                'name': '轮缘润滑装置系统检修',
                'workstation': '装配班组',
                'work_item': '轮缘润滑装置气动泵、分配器、控制电磁阀及软管检修更换（02车轮缘润滑专属）',
                'car_type': 'TC',
                'schedules': [(1, 5, 8, '7-1/6'), (2, 6, 8, '7-1/6'), (3, 6, 8, '7-1/6')],
            },
        ]),
        ('L-16&L-17架车区', [
            {'name': '受流器安装', 'schedules': [(3, 1, 2, '7-1/2/3/4/5/6')]},
        ]),
        ('L-15车顶作业区', [
            {'name': '司机室空调安装', 'schedules': [(3, 5, 6, '7-1')]},
        ]),
        ('L-20&L-21静调线', [
            {'name': '列车机械连挂', 'schedules': [(2, 1, 2, '7-5'), (3, 1, 2, '7-5')]},
            {'name': '列车电气连挂', 'schedules': [(2, 3, 5, '7-4'), (3, 3, 4, '7-4')]},
        ]),
    ])

    return {'sheets': [sheet_06, sheet_07]}


def _pick_day_selections_from_src(src: dict, day: int, overrides: dict[str, dict] | None = None) -> list[dict]:
    """Mimic UI 「带入该日工序」 for material_delivery plan rows, with optional per-process overrides."""
    overrides = overrides or {}
    picked = []
    for p in src['catalog']:
        if p['source'] != 'plan' or p.get('category') != 'material_delivery':
            continue
        scopes = [sc for sc in p['schedule'] if sc['day_index'] <= day <= sc['end_day_index']]
        if not scopes:
            continue
        cars = list(dict.fromkeys(c for sc in scopes for c in sc['cars']))
        slices = [sl for sc in scopes for sl in (sc.get('daily_slices') or []) if sl['day_index'] == day]
        hrs = slices if slices else scopes
        item = {
            'process_id': p['process_id'],
            'cars': cars or [1, 2, 3, 4, 5, 6],
            'start_hour': min(x['start_hour'] for x in hrs),
            'end_hour': max(x['end_hour'] for x in hrs),
            'delivery_name': '',
        }
        if p['name'] in overrides:
            item.update(overrides[p['name']])
        picked.append(item)
    return picked


def _build_overlay_params(presets: dict, fleet_mode: str, routing_mode: str) -> dict:
    fp = presets['defaults']['depot_field_preset']
    vehicles = []
    for v in fp.get('fleet_specs') or []:
        if not v.get('enabled'):
            continue
        if fleet_mode == 'tight_2':
            if v['spec_id'] not in ('fork_2t', 'pallet_elec'):
                continue
            count = 1
        else:
            count = int(v['count'])
        for idx in range(1, count + 1):
            vehicles.append({
                'id': f"{v['spec_id']}_{idx}",
                'type_id': v['type_id'],
                'capacity_kg': v['capacity_kg'],
                'speed_mps': v['speed_mps'],
                'depot_name': v['depot_name'],
            })
    params = deepcopy(presets['defaults']['synthetic_overlay'])
    params.pop('vehicle', None)
    params.update({
        'pickup_id': 'STORE',
        'delivery_id': 'STATION',
        'pickup_name': '物料库-发料接入点',
        'delivery_name': '车体检修区-全列接驳点',
        'end_s': 37800,
        'due_s': 34200,
        'load_s': 180,
        'unload_s': 180,
        'use_hourly_events': True,
        'use_hourly_windows': True,
        'vehicles': vehicles,
        'map_binding': {
            'map_path': MAP_REL,
            'pickup_name': '物料库-发料接入点',
            'delivery_name': '车体检修区-全列接驳点',
            'routing_mode': routing_mode,
            'speed_mps': 1.5,
        },
    })
    return params


def _source_block(plan_rel: str, src_result: dict) -> dict:
    return {
        'source_mode': 'custom',
        'plan_path': plan_rel,
        'bom_path': BOM_REL,
        'plan_sheet': src_result['plan_sheet'],
        'bom_sheet': src_result['bom_sheet'],
        'bom_confirmed': True,
        'sources': deepcopy(src_result['sources']),
    }


SCENARIOS = [
    {
        'key': 'case01',
        'draft_name': '双列工况01_错峰常规_01车架落车_02车车体检修',
        'export_name': '双列工况01_错峰常规_2026-11-13.json',
        'replay_name': '双列工况01_错峰常规_strict',
        'replay_label': '双列工况01 · 错峰常规（01车第29天 + 02车第19天 · 2026-11-13）',
        'title': '工况 01：真实双工作簿错峰常规（01车计划第29日 + 02车全周期计划第19日，自然日 2026-11-13）',
        'plan_date': '2026-11-13',
        'fleet_mode': 'full_9',
        'expected_zones': 3,
        'plan_A_rel': PLAN_REL,
        'sheet_A': '01车 (2)',
        'day_A': 29,
        'overrides_A': {
            '落车': {'cars': [3, 4], 'start_hour': 1, 'end_hour': 4},
            '落车调整': {'cars': [5, 6], 'start_hour': 1, 'end_hour': 4},
            '转向架与车体机械连接': {'cars': [5, 6], 'start_hour': 1, 'end_hour': 4},
            '转向架与车体电气连接': {'cars': [5, 6], 'start_hour': 5, 'end_hour': 8},
            '撒砂控制单元安装': {'start_hour': 1, 'end_hour': 4},
            '制动控制单元安装': {'start_hour': 1, 'end_hour': 4},
            '制动系统阀类安装': {'start_hour': 5, 'end_hour': 8},
        },
        'plan_B_rel': WORKBOOK_07_REL,
        'sheet_B': '02车',
        'day_B': 19,
        'overrides_B': {
            '客室风道检修': {'start_hour': 1, 'end_hour': 4},
            '蓄电池检修': {'start_hour': 1, 'end_hour': 4},
            '车下电气检修': {'start_hour': 1, 'end_hour': 4},
            '司控台面板改造': {'start_hour': 1, 'end_hour': 4},
            '司机室、客室内装检修': {'start_hour': 5, 'end_hour': 8},
            'PIS系统检修': {'start_hour': 5, 'end_hour': 8},
            '撒砂装置检修': {'start_hour': 5, 'end_hour': 8},
            '制动系统检修': {'start_hour': 5, 'end_hour': 8},
            '轮缘润滑装置系统检修': {'start_hour': 5, 'end_hour': 8},
        },
    },
    {
        'key': 'case02',
        'draft_name': '双列工况02_五区全开_01车落车车顶_02车静调连挂',
        'export_name': '双列工况02_五区全开_2026-12-09.json',
        'replay_name': '双列工况02_五区全开_strict',
        'replay_label': '双列工况02 · 五区全开（01车落车/车顶 + 02车静调连挂）',
        'title': '工况 02：五区全开（双工作表 Excel 第2天 · 2026-12-09，5大作业区全部激活）',
        'plan_date': '2026-12-09',
        'fleet_mode': 'full_9',
        'expected_zones': 5,
        'plan_A_rel': WORKBOOK_DUAL_REL,
        'sheet_A': '01车',
        'day_A': 2,
        'overrides_A': {},
        'plan_B_rel': WORKBOOK_DUAL_REL,
        'sheet_B': '02车',
        'day_B': 2,
        'overrides_B': {},
    },
    {
        'key': 'case03',
        'draft_name': '双列工况03_紧车队瓶颈_01车02车双高峰',
        'export_name': '双列工况03_紧车队瓶颈_2026-12-10.json',
        'replay_name': '双列工况03_紧车队瓶颈_strict',
        'replay_label': '双列工况03 · 紧车队瓶颈（2台共用车 + 5区14道紧时间窗）',
        'title': '工况 03：紧车队瓶颈（双工作表 Excel 第3天 · 2026-12-10，2台共享车 + 五区14道并行）',
        'plan_date': '2026-12-10',
        'fleet_mode': 'tight_2',
        'expected_zones': 5,
        'plan_A_rel': WORKBOOK_DUAL_REL,
        'sheet_A': '01车',
        'day_A': 3,
        'overrides_A': {},
        'plan_B_rel': WORKBOOK_DUAL_REL,
        'sheet_B': '02车',
        'day_B': 3,
        'overrides_B': {},
    },
]


def main() -> int:
    plan_file = ROOT / PLAN_REL
    bom_file = ROOT / BOM_REL
    map_file = ROOT / MAP_REL
    sha_before = {
        PLAN_REL: sha256_file(plan_file),
        BOM_REL: sha256_file(bom_file),
        MAP_REL: sha256_file(map_file),
    }

    # 1. Generate Excel test workbooks
    plan_06 = parse_plan(str(plan_file))
    wb_07_path = ROOT / WORKBOOK_07_REL
    wb_dual_path = ROOT / WORKBOOK_DUAL_REL

    sheet_07_full = build_07_full_workbook(plan_06)
    write_xlsx_workbook(wb_07_path, [sheet_07_full])
    print(f"Generated Excel: {WORKBOOK_07_REL}")

    dual_sheets = build_dual_3day_workbook(plan_06)
    write_xlsx_workbook(wb_dual_path, dual_sheets['sheets'])
    print(f"Generated Excel: {WORKBOOK_DUAL_REL}")

    # 2. Verify Excel parsing & preprocessing directly (simulating /delivery-workbench raw ingestion)
    from delivery_input.bom_parser import parse_bom
    bom_parsed = parse_bom(str(bom_file))

    parsed_07 = parse_plan(str(wb_07_path))
    assert len(parsed_07['sheets']) == 1 and parsed_07['sheets'][0].name == '02车'
    assert len(parsed_07['sheets'][0].day_blocks) == 53
    assert not any(b.anomalies for b in parsed_07['sheets'][0].day_blocks), '02车 workbook should have clean day headers'
    pre_07 = preprocess_loaded(parsed_07, bom_parsed, include_empty_schedule=True)
    assert pre_07['bom_sheet'] == 'BOM清单（A批次轮缘）', pre_07['bom_sheet']
    assert pre_07['train_bom_profile']['warning'] is None
    rec_07 = pre_07['classified_by_sheet']['02车']
    mat_07 = [r for r in rec_07 if r['category'] == 'material_delivery']
    assert any(r['process_name'] == '轮缘润滑装置系统检修' for r in mat_07), '轮缘润滑装置系统检修 missing from 02车 material_delivery'
    print(f"Verified 02车 full Excel: days=53, bom={pre_07['bom_sheet']}, material_delivery={len(mat_07)}")

    parsed_dual = parse_plan(str(wb_dual_path))
    assert [s.name for s in parsed_dual['sheets']] == ['01车', '02车']
    for s in parsed_dual['sheets']:
        assert len(s.day_blocks) == 3
        assert not any(b.anomalies for b in s.day_blocks)
    print(f"Verified dual 3-day Excel: sheets={[s.name for s in parsed_dual['sheets']]}")

    # Verify DeliveryWorkspace (/delivery-workbench flow) on 02车计划（双列测试）.xlsx
    wb_ws = DeliveryWorkspace(ROOT)
    wb_loaded = wb_ws.load({
        'source_mode': 'custom',
        'plan_path': WORKBOOK_07_REL,
        'bom_path': BOM_REL,
        'auto_preprocess': True,
    })
    assert wb_loaded['preprocess']['bom_sheet'] == 'BOM清单（A批次轮缘）'
    assert wb_loaded['preprocess']['summary']['material_delivery_mapped'] == 35
    assert wb_loaded['preprocess']['summary']['validation_problem_count'] == 0
    print(f"Verified /delivery-workbench load of 02车 Excel: mapped={wb_loaded['preprocess']['summary']['material_delivery_mapped']}")

    # 3. Generate drafts, exports, saved replays, and run 12-case verification matrix
    owner = DeliveryWorkspace(ROOT)
    presets = owner.presets()
    daily = DailyPlanningWorkspace(owner)

    out_dir = ROOT / 'examples' / 'dual_train_test_data'
    out_dir.mkdir(parents=True, exist_ok=True)
    # Remove stale export file with old date if present
    old_case01 = out_dir / '双列工况01_错峰常规_2026-12-08.json'
    if old_case01.is_file():
        old_case01.unlink()

    manifest_items = []
    verification_rows = []
    readme_summaries = []

    for sc in SCENARIOS:
        srcA = daily.load({
            'slot': 'A', 'train_id': '06', 'source_mode': 'custom',
            'plan_path': sc['plan_A_rel'], 'bom_path': BOM_REL, 'plan_sheet': sc['sheet_A'],
        })
        srcB = daily.load({
            'slot': 'B', 'train_id': '07', 'source_mode': 'custom',
            'plan_path': sc['plan_B_rel'], 'bom_path': BOM_REL, 'plan_sheet': sc['sheet_B'],
        })
        assert srcA['bom_sheet'] == 'BOM清单 (A批次普通)', srcA['bom_sheet']
        assert srcB['bom_sheet'] == 'BOM清单（A批次轮缘）', srcB['bom_sheet']

        selA = _pick_day_selections_from_src(srcA, sc['day_A'], sc['overrides_A'])
        selB = _pick_day_selections_from_src(srcB, sc['day_B'], sc['overrides_B'])
        assert any(
            next((c['name'] for c in srcB['catalog'] if c['process_id'] == s['process_id']), '') == '轮缘润滑装置系统检修'
            for s in selB
        ), f"{sc['key']} should bring 轮缘润滑装置系统检修 from Excel schedule!"

        overlay_strict = _build_overlay_params(presets, sc['fleet_mode'], 'strict_ground_aisle')
        draft_state = {
            'plan_date': sc['plan_date'],
            'trains': [
                {
                    'slot': 'A', 'train_id': '06', 'source_id': srcA['source_id'],
                    'maintenance_day': sc['day_A'], 'selections': selA,
                    'source': _source_block(sc['plan_A_rel'], srcA),
                },
                {
                    'slot': 'B', 'train_id': '07', 'source_id': srcB['source_id'],
                    'maintenance_day': sc['day_B'], 'selections': selB,
                    'source': _source_block(sc['plan_B_rel'], srcB),
                },
            ],
            'overlay_params': overlay_strict,
        }

        save_res = daily.dispatch('save', {'draft_name': sc['draft_name'], 'state': draft_state})
        print(f"Saved draft: {save_res['saved_path']}")

        # Restore round-trip check
        restore_ws = DailyPlanningWorkspace(DeliveryWorkspace(ROOT))
        restored = restore_ws.dispatch('restore', {'draft_name': sc['draft_name']})
        built = restore_ws.build(restored['state'])
        assert built.get('ready') is True, f"{sc['key']} build blocked: {built}"

        snap = built['snapshot']
        loc_names = {loc['id']: loc['name'] for loc in snap['locations']}
        dest_names = sorted({loc_names[t['dest_id']] for t in snap['tasks']})
        assert len(dest_names) == sc['expected_zones'], (
            f"{sc['key']} expected {sc['expected_zones']} zones, got {len(dest_names)}: {dest_names}"
        )
        side_tasks = built['provenance']['sidecar']['tasks']
        assert sorted({t['train_id'] for t in side_tasks}) == ['06', '07']

        export_payload = {
            'daily_plan': built['provenance']['daily_plan'],
            'snapshot': built['snapshot'],
            'provenance': built['provenance'],
        }
        (out_dir / sc['export_name']).write_text(
            json.dumps(export_payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8'
        )

        sc_matrix = []
        strict_replay_saved = False
        for rmode in ('strict_ground_aisle', 'planned_roads'):
            if rmode == 'strict_ground_aisle':
                mode_built = built
                mode_owner = restore_ws.owner
            else:
                state_planned = deepcopy(restored['state'])
                state_planned['overlay_params'] = _build_overlay_params(presets, sc['fleet_mode'], rmode)
                mode_built = restore_ws.build(state_planned)
                assert mode_built.get('ready') is True
                mode_owner = restore_ws.owner

            base_snap = mode_built['snapshot']
            for consol in (True, False):
                raw_snap = deepcopy(base_snap)
                raw_snap['features'] = {'consolidation': consol}
                compiled_snap = compile_plant_problem(raw_snap)
                pws = PlantWorkspace(ROOT, delivery_workspace=mode_owner)
                if not consol:
                    loaded = pws.load_case({
                        'snapshot': compiled_snap,
                        'map_context': mode_built.get('map_context'),
                        'provenance': mode_built.get('provenance'),
                    })
                else:
                    loaded = pws.load_case({'case_id': 'delivery:' + mode_built['snapshot_id']})
                assert loaded['snapshot']['input_hash'] == compiled_snap['input_hash']
                solved = pws.solve({
                    'problem_id': compiled_snap['problem_id'],
                    'input_hash': compiled_snap['input_hash'],
                    'time_limit_s': 10,
                })
                assert solved['status'] in ('FEASIBLE', 'PROVEN_OPTIMAL', 'OPTIMAL'), solved['status']
                assert solved['independent_validation']['valid'] is True, solved['independent_validation']

                obj = solved.get('objective') or {}
                ds = solved.get('delivery_summary') or {}
                row = {
                    'scenario': sc['key'],
                    'routing_mode': rmode,
                    'consolidation': consol,
                    'status': solved['status'],
                    'elapsed_s': round(float(solved.get('elapsed_s', 0.0)), 3),
                    'valid': True,
                    'tasks': len(compiled_snap['tasks']),
                    'vehicles': len(compiled_snap['vehicles']),
                    'makespan_s': obj.get('makespan_unload_end'),
                    'total_distance_m': obj.get('total_distance_m'),
                    'trip_count': ds.get('trip_count'),
                    'consolidated_trip_count': ds.get('consolidated_trip_count'),
                }
                verification_rows.append(row)
                sc_matrix.append(row)
                print(
                    f"  [{sc['key']}] {rmode:19s} consol={str(consol):5s} -> "
                    f"{row['status']:14s} valid={row['valid']} trips={row['trip_count']} "
                    f"dist={row['total_distance_m']}m makespan={row['makespan_s']}s ({row['elapsed_s']}s)"
                )

                if rmode == 'strict_ground_aisle' and consol is True and not strict_replay_saved:
                    saved_replay = pws.save_replay({
                        'name': sc['replay_name'],
                        'label': sc['replay_label'],
                        'run_id': solved['run_id'],
                        'map_context': mode_built.get('map_context'),
                        'provenance': mode_built.get('provenance'),
                    })
                    print(f"  Saved replay: {saved_replay['saved_path']}")
                    strict_replay_saved = True

        manifest_items.append({
            'key': sc['key'],
            'title': sc['title'],
            'plan_date': sc['plan_date'],
            'draft_name': sc['draft_name'],
            'draft_file': f"projects/delivery_drafts/{sc['draft_name']}.json",
            'export_file': f"examples/dual_train_test_data/{sc['export_name']}",
            'replay_file': f"outputs/plant_cases/saved_replays/{sc['replay_name']}.bundle.json",
            'fleet_mode': sc['fleet_mode'],
            'vehicles_count': len(snap['vehicles']),
            'tasks_count': len(snap['tasks']),
            'trains': {
                'A': {'train_id': '06', 'plan_file': sc['plan_A_rel'], 'plan_sheet': sc['sheet_A'], 'bom_sheet': srcA['bom_sheet'], 'maintenance_day': sc['day_A'], 'selection_count': len(selA)},
                'B': {'train_id': '07', 'plan_file': sc['plan_B_rel'], 'plan_sheet': sc['sheet_B'], 'bom_sheet': srcB['bom_sheet'], 'maintenance_day': sc['day_B'], 'selection_count': len(selB)},
            },
            'delivery_zones': dest_names,
            'task_breakdown': [
                {
                    'task_id': t['id'],
                    'train_id': st['train_id'],
                    'process_name': st['process_name'],
                    'cars': st['car_label'],
                    'dest_name': loc_names[t['dest_id']],
                    'tier_key': st.get('tier_key'),
                    'cargo_mass_kg': t['cargo_mass_kg'],
                    'release_s': t['release_s'],
                    'due_s': t['due_s'],
                }
                for t, st in zip(snap['tasks'], side_tasks)
            ],
        })
        readme_summaries.append((sc, snap, dest_names))

    sha_after = {
        PLAN_REL: sha256_file(plan_file),
        BOM_REL: sha256_file(bom_file),
        MAP_REL: sha256_file(map_file),
    }
    assert sha_before == sha_after, f"Source hash modified! {sha_before} != {sha_after}"

    manifest = {
        'dataset_version': '2.0.0',
        'scenario_kind': 'synthetic',
        'excel_workbooks': {
            '07_full_53day': {'path': WORKBOOK_07_REL, 'sha256': sha256_file(wb_07_path)},
            'dual_3day': {'path': WORKBOOK_DUAL_REL, 'sha256': sha256_file(wb_dual_path)},
        },
        'sources': {k: {'path': k, 'sha256': v} for k, v in sha_before.items()},
        'scenarios': manifest_items,
    }
    (out_dir / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    report = {
        'all_passed': all(r['valid'] for r in verification_rows) and len(verification_rows) == 12,
        'total_runs': len(verification_rows),
        'source_sha256_unchanged': True,
        'results': verification_rows,
    }
    (out_dir / 'verification_report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    readme_lines = [
        '# 双列工况 Excel 测试数据集（01车 + 02车 · 示范车辆段）',
        '',
        '本测试集提供可直接从 Excel 原始入口导入的标准 `.xlsx` 工作簿，同时保留一键可恢复草稿与已求解回放包，用于跑通双列基础资料输入与求解全流程。`系统输入/` 原始文件与正式地图均保持只读未改动。',
        '',
        '## 一、Excel 测试工作簿清单',
        '',
        f'1. **`{WORKBOOK_07_REL}`**（53天全周期 07 车独立计划表）：',
        '   - 结构完整复刻自真实 `01车计划.xlsx`（`01车 (2)`），统一规范为标准 8 槽位日块（`2026-10-26` 起算，相对 06 车错峰延后 10 天），排程格前缀重写为 `7-x`，并在车体检修区加入 07 车专属的 **`轮缘润滑装置系统检修`**。',
        '   - 与真实 `系统输入/01车计划.xlsx`（`01车 (2)`）配对时，在自然日 **`2026-11-13`** 形成真实错峰重叠（01车第29天架落车 + 02车第19天车体检修）。',
        f'2. **`{WORKBOOK_DUAL_REL}`**（3天精简双工作表测试表）：',
        '   - 同一文件内含 `01车` 与 `02车` 两张工作表，`第1天`（`2026-12-08`）对应工况01、`第2天`（`2026-12-09`）对应工况02五区全开、`第3天`（`2026-12-10`）对应工况03紧车队双高峰。',
        '   - 所有工序均来自真实 BOM 映射表，在 `/daily-plan` 载入后点「带入该日工序」即可直接带入完整工况，亦可用 Excel/WPS 直接修改试测。',
        '',
        '## 二、基础资料溯源与只读校验',
        '',
        f"- 原始 06 车计划：`{PLAN_REL}`（SHA-256 前12位 `{sha_before[PLAN_REL][:12]}`）",
        f"- 原始 BOM 清单：`{BOM_REL}`（SHA-256 前12位 `{sha_before[BOM_REL][:12]}`；`01车` → `BOM清单 (A批次普通)`，`02车` → `BOM清单（A批次轮缘）`）",
        f"- 正式厂房地图：`{MAP_REL}`（SHA-256 前12位 `{sha_before[MAP_REL][:12]}`，含 1 取货点 + 3 待命点 + 5 作业区接驳点）",
        '- 车队与分级参数：`delivery_input/template_rules.json`（5 类 9 台车，A/B/C 三级模板载荷与装卸耗时，4+4 班次模型，`scenario_kind: "synthetic"`）',
        '',
        '## 三、三套双列工况总览',
        '',
        '| 工况 | 计划日期 | A列来源 (01车) | B列来源 (02车) | 任务数 | 覆盖接驳区 | 共享车队 | 草稿文件 |',
        '|---|---|---|---|---:|---:|---|---|',
    ]
    for sc, snap, dest_names in readme_summaries:
        readme_lines.append(
            f"| {sc['key']} | `{sc['plan_date']}` | `{Path(sc['plan_A_rel']).name}` [{sc['sheet_A']}] 第{sc['day_A']}天 | "
            f"`{Path(sc['plan_B_rel']).name}` [{sc['sheet_B']}] 第{sc['day_B']}天 | "
            f"{len(snap['tasks'])} | {len(dest_names)} 区 | {len(snap['vehicles'])} 台 | `{sc['draft_name']}.json` |"
        )

    readme_lines.extend([
        '',
        '## 四、求解与独立验算结果矩阵（12/12 全绿）',
        '',
        '| 工况 | 道路模式 | 拼载 | 求解状态 | 独立验算 | 趟数(拼载) | 总里程(m) | 完工时间(s) | 耗时(s) |',
        '|---|---|---|---|---|---:|---:|---:|---:|',
    ])
    for r in verification_rows:
        readme_lines.append(
            f"| {r['scenario']} | `{r['routing_mode']}` | {'是' if r['consolidation'] else '否'} | "
            f"`{r['status']}` | 通过 | {r['trip_count']} ({r['consolidated_trip_count']}) | "
            f"{r['total_distance_m']} | {r['makespan_s']} | {r['elapsed_s']} |"
        )

    readme_lines.extend([
        '',
        '## 五、从零跑通基础资料输入流程（推荐实测步骤）',
        '',
        '### 流程 1：在「两列车当日计划」（`/daily-plan`）从 Excel 原始文件从头跑通',
        '1. 启动服务：`.venv\\Scripts\\python.exe -X utf8 app.py --port 1190`。',
        '2. **A 列（01车）**：数据来源选「自定义计划与BOM」，计划文件填 `examples/dual_train_test_data/双列工况测试计划_01车与02车.xlsx`（或 `系统输入/01车计划.xlsx` 选 `01车 (2)`），BOM 填 `系统输入/市域轨交架修项目一期Bom清单20261201.xlsx`，车号 `06`，点「载入A列计划与BOM」。',
        '3. **B 列（02车）**：数据来源选「自定义计划与BOM」，计划文件填 `examples/dual_train_test_data/双列工况测试计划_01车与02车.xlsx` 选 `02车`（或填 `examples/dual_train_test_data/02车计划（双列测试）.xlsx`），BOM 同上，车号 `07`，点「载入B列计划与BOM」（自动匹配 `BOM清单（A批次轮缘）`）。',
        '4. 在两列分别选择对应检修日并点击「带入该日工序」，再点击「填入现有车队配置」→「预览当日计划」→「生成统一求解输入」→「打开算法求解与回放 →」。',
        '   *(注：也可直接在页底「已保存草稿」选择 `双列工况01/02/03` 一键恢复。)*',
        '',
        '### 流程 2：在「计划与BOM核对」（`/delivery-workbench`）测试 07 车全周期 Excel 导入',
        '1. 打开 `/delivery-workbench`，选自定义文件（保留勾选「自动运行固定模板中间处理」）：计划填 `examples/dual_train_test_data/02车计划（双列测试）.xlsx`，BOM 填 `系统输入/市域轨交架修项目一期Bom清单20261201.xlsx`，载入后核对 07 车自动匹配 `BOM清单（A批次轮缘）` 与 `轮缘润滑装置系统检修` 映射结果。',
        '',
        '### 复现命令',
        '```powershell',
        '.venv\\Scripts\\python.exe -X utf8 -u tools/generate_dual_train_test_data.py',
        '```',
        '',
    ])
    (out_dir / 'README.md').write_text('\n'.join(readme_lines), encoding='utf-8')
    print(f"\nAll done: Excel workbooks + {len(verification_rows)}/12 solver+audit runs passed; source SHA-256 unchanged.")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
