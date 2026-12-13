"""Build a 4-sheet Phase 1 + Phase 2 test BOM workbook by cloning the A批次 sheets.

Reads the original Phase 1 BOM strictly read-only and creates a separate test workbook
containing:
  - BOM清单（A批次轮缘）
  - BOM清单 (A批次普通)
  - BOM清单（B批次轮缘）  (test clone of A批次轮缘)
  - BOM清单 (B批次普通)   (test clone of A批次普通)

Never modifies any file under ``系统输入/``.
"""
from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_SOURCE_BOM = ROOT / '系统输入' / '市域轨交架修项目一期Bom清单20261201.xlsx'
DEFAULT_OUTPUT_BOM = ROOT / 'outputs' / 'trial_test_inputs' / '市域轨交架修一二期合并测试BOM_含B批次复制副本.xlsx'

_DRAWING_TAG_RE = re.compile(rb'<drawing\b[^>]*/>')
_LEGACY_DRAWING_TAG_RE = re.compile(rb'<legacyDrawing\b[^>]*/>')

_CT_NS = 'http://schemas.openxmlformats.org/package/2006/content-types'
_WB_NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
_REL_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
_PKG_REL_NS = 'http://schemas.openxmlformats.org/package/2006/relationships'
_WS_CT = 'application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml'
_WS_REL_TYPE = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet'


def _strip_sheet_drawings(sheet_xml: bytes) -> bytes:
    cleaned = _DRAWING_TAG_RE.sub(b'', sheet_xml)
    cleaned = _LEGACY_DRAWING_TAG_RE.sub(b'', cleaned)
    return cleaned


def build_phase2_test_bom(source_path: Path = DEFAULT_SOURCE_BOM, output_path: Path = DEFAULT_OUTPUT_BOM) -> dict:
    src = Path(source_path).resolve()
    dst = Path(output_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f'Source BOM not found: {src}')
    if src == dst:
        raise ValueError('Output path must be distinct from the original source BOM')
    dst.parent.mkdir(parents=True, exist_ok=True)

    ET.register_namespace('', _WB_NS)
    ET.register_namespace('r', _REL_NS)

    with zipfile.ZipFile(src, 'r') as zin:
        entries = {info.filename: zin.read(info.filename) for info in zin.infolist() if not info.is_dir()}

    wb_root = ET.fromstring(entries['xl/workbook.xml'])
    rels_root = ET.fromstring(entries['xl/_rels/workbook.xml.rels'])
    ct_root = ET.fromstring(entries['[Content_Types].xml'])

    rel_target_by_id: dict[str, str] = {}
    used_rids: set[int] = set()
    for rel in rels_root.findall(f'{{{_PKG_REL_NS}}}Relationship'):
        rid = rel.attrib.get('Id', '')
        rel_target_by_id[rid] = rel.attrib.get('Target', '')
        m = re.fullmatch(r'rId(\d+)', rid)
        if m:
            used_rids.add(int(m.group(1)))

    sheets_el = wb_root.find(f'{{{_WB_NS}}}sheets')
    if sheets_el is None:
        raise ValueError('Workbook XML missing <sheets>')

    existing_sheets = list(sheets_el.findall(f'{{{_WB_NS}}}sheet'))
    existing_names = {s.attrib.get('name', '') for s in existing_sheets}
    max_sheet_id = max((int(s.attrib.get('sheetId', '0')) for s in existing_sheets), default=0)
    next_rid = max(used_rids, default=0) + 1
    existing_sheet_nums = [
        int(m.group(1))
        for name in entries
        for m in [re.fullmatch(r'xl/worksheets/sheet(\d+)\.xml', name)]
        if m
    ]
    next_sheet_num = max(existing_sheet_nums, default=0) + 1

    cloned_names: list[str] = []
    for sh in existing_sheets:
        orig_name = sh.attrib.get('name', '')
        if 'A批次' not in orig_name:
            continue
        clone_name = orig_name.replace('A批次', 'B批次', 1)
        if clone_name in existing_names:
            continue
        orig_rid = sh.attrib.get(f'{{{_REL_NS}}}id', '')
        orig_target = rel_target_by_id.get(orig_rid, '').lstrip('/')
        orig_zip_path = orig_target if orig_target.startswith('xl/') else f'xl/{orig_target}'
        if orig_zip_path not in entries:
            raise ValueError(f'Missing worksheet entry {orig_zip_path} for sheet {orig_name}')

        new_sheet_file = f'worksheets/sheet{next_sheet_num}.xml'
        new_zip_path = f'xl/{new_sheet_file}'
        new_rid = f'rId{next_rid}'
        max_sheet_id += 1
        next_sheet_num += 1
        next_rid += 1

        entries[new_zip_path] = _strip_sheet_drawings(entries[orig_zip_path])

        new_sheet_el = ET.SubElement(sheets_el, f'{{{_WB_NS}}}sheet')
        new_sheet_el.set('name', clone_name)
        new_sheet_el.set('sheetId', str(max_sheet_id))
        new_sheet_el.set(f'{{{_REL_NS}}}id', new_rid)

        new_rel_el = ET.SubElement(rels_root, f'{{{_PKG_REL_NS}}}Relationship')
        new_rel_el.set('Id', new_rid)
        new_rel_el.set('Type', _WS_REL_TYPE)
        new_rel_el.set('Target', new_sheet_file)

        new_ct_el = ET.SubElement(ct_root, f'{{{_CT_NS}}}Override')
        new_ct_el.set('PartName', f'/{new_zip_path}')
        new_ct_el.set('ContentType', _WS_CT)

        cloned_names.append(clone_name)
        existing_names.add(clone_name)

    entries['xl/workbook.xml'] = ET.tostring(wb_root, encoding='utf-8', xml_declaration=True)
    ET.register_namespace('', _PKG_REL_NS)
    entries['xl/_rels/workbook.xml.rels'] = ET.tostring(rels_root, encoding='utf-8', xml_declaration=True)
    ET.register_namespace('', _CT_NS)
    entries['[Content_Types].xml'] = ET.tostring(ct_root, encoding='utf-8', xml_declaration=True)

    with zipfile.ZipFile(dst, 'w', compression=zipfile.ZIP_DEFLATED) as zout:
        for fname, content in entries.items():
            zout.writestr(fname, content)

    from delivery_input.bom_parser import parse_bom
    parsed = parse_bom(dst)
    summary = [
        {'name': s['name'], 'node_count': len(s.get('nodes') or [])}
        for s in parsed.get('sheets') or []
    ]
    return {
        'source_path': str(src),
        'output_path': str(dst),
        'cloned_sheets': cloned_names,
        'sheets': summary,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Clone A批次 BOM sheets to B批次 test sheets.')
    parser.add_argument('--source', type=Path, default=DEFAULT_SOURCE_BOM)
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT_BOM)
    args = parser.parse_args(argv)
    res = build_phase2_test_bom(args.source, args.output)
    print(f"Generated: {res['output_path']}")
    for s in res['sheets']:
        print(f"  - {s['name']}: {s['node_count']} nodes")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
