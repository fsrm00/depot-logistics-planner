"""Read-only XLSX reader used by the delivery-input compiler.

Why not openpyxl
----------------
The project runtime only guarantees the standard library plus OR-Tools, and the
original workbooks must never be modified.  This module therefore reads the OOXML
package directly (zip + ElementTree): formulas and cached values are kept apart so
the caller can flag broken formula caches instead of inventing replacement dates.

Public surface
--------------
- ``sha256_file(path)``
- ``load_workbook(path)`` -> ``Workbook`` describing every sheet, its merges and
  its cells (``value``, ``kind``: s/n/inlineStr/str, ``formula`` text or None).
"""
from __future__ import annotations

import hashlib
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

NS = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
REL_ID = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'
_REF_RE = re.compile(r'^([A-Z]+)(\d+)$')


def sha256_file(path: str | Path) -> str:
    if hasattr(path,'raw'):
        return hashlib.sha256(path.raw).hexdigest()
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def col_to_index(letters: str) -> int:
    index = 0
    for char in letters:
        if not 'A' <= char <= 'Z':
            raise ValueError(f'bad column letters: {letters!r}')
        index = index * 26 + (ord(char) - 64)
    return index


def index_to_col(index: int) -> str:
    if index < 1:
        raise ValueError(f'bad column index: {index}')
    letters = ''
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def split_ref(ref: str) -> tuple[str, int]:
    match = _REF_RE.match(ref or '')
    if not match:
        raise ValueError(f'bad cell reference: {ref!r}')
    return match.group(1), int(match.group(2))


def range_columns(ref: str) -> tuple[str, str]:
    parts = ref.split(':')
    if len(parts) != 2:
        raise ValueError(f'bad merge range: {ref!r}')
    start, _ = split_ref(parts[0])
    end, _ = split_ref(parts[1])
    return start, end


def _text(node: ET.Element) -> str:
    return ''.join(child.text or '' for child in node.iter('{' + NS['s'] + '}t'))


def _target_path(target: str) -> str:
    target = target.lstrip('/') if target.startswith('/') else posixpath.normpath('xl/' + target)
    return target


def load_workbook(path: str | Path) -> dict:
    """Return a JSON-able, read-only description of every worksheet."""
    from io import BytesIO
    path = path if hasattr(path,"raw") else Path(path)
    sha_before = sha256_file(path)
    workbook = {'path': str(path), 'sha256': sha_before, 'sheets': []}
    with zipfile.ZipFile(BytesIO(path.raw) if hasattr(path,"raw") else path) as archive:
        names = set(archive.namelist())
        book = ET.fromstring(archive.read('xl/workbook.xml'))
        rels = ET.fromstring(archive.read('xl/_rels/workbook.xml.rels'))
        targets = {rel.attrib['Id']: rel.attrib['Target'] for rel in rels}
        shared: list[str] = []
        if 'xl/sharedStrings.xml' in names:
            root = ET.fromstring(archive.read('xl/sharedStrings.xml'))
            shared = [_text(item) for item in root]
        for sheet in book.findall('s:sheets/s:sheet', NS):
            rel = sheet.attrib.get(REL_ID)
            if rel not in targets:
                continue
            root = ET.fromstring(archive.read(_target_path(targets[rel])))
            dimension = root.find('s:dimension', NS)
            cells: dict[str, dict] = {}
            for row in root.findall('s:sheetData/s:row', NS):
                for cell in row:
                    ref = cell.attrib.get('r')
                    if not ref or not _REF_RE.match(ref):
                        continue
                    value_node = cell.find('s:v', NS)
                    formula_node = cell.find('s:f', NS)
                    kind = cell.attrib.get('t', 'n')
                    value = value_node.text if value_node is not None else None
                    if kind == 's' and value is not None:
                        try:
                            value = shared[int(value)]
                        except (ValueError, IndexError):
                            raise ValueError(f'{path.name}!{ref}: shared string index out of range')
                    elif kind == 'inlineStr':
                        value = _text(cell)
                    if value is None and formula_node is None:
                        continue
                    cells[ref] = {
                        'value': value,
                        'kind': kind,
                        'formula': formula_node.text if formula_node is not None else None,
                    }
            merges = [item.attrib['ref'] for item in root.findall('s:mergeCells/s:mergeCell', NS)]
            workbook['sheets'].append({
                'name': sheet.attrib['name'],
                'state': sheet.attrib.get('state', 'visible'),
                'dimension': dimension.attrib.get('ref') if dimension is not None else None,
                'merges': merges,
                'cells': cells,
            })
    sha_after = sha256_file(path)
    if sha_before != sha_after:
        raise RuntimeError(f'source workbook changed while reading: {path}')
    workbook['source_unchanged'] = True
    return workbook


def cell_map(sheet: dict) -> dict[tuple[str, int], dict]:
    out = {}
    for ref, cell in sheet['cells'].items():
        col, row = split_ref(ref)
        out[(col, row)] = cell
    return out


def merge_map(sheet: dict) -> dict[tuple[str, int], tuple[str, int, str]]:
    """Map top-left (col,row) -> (end_col, end_row, ref); also entry for every cell."""
    out: dict[tuple[str, int], tuple[str, int, str]] = {}
    for ref in sheet['merges']:
        try:
            start_col, start_row = split_ref(ref.split(':')[0])
            end_col, end_row = split_ref(ref.split(':')[1])
        except ValueError:
            continue
        for row in range(start_row, end_row + 1):
            for col in range(col_to_index(start_col), col_to_index(end_col) + 1):
                out[(index_to_col(col), row)] = (end_col, end_row, ref)
    return out
