"""Optional 工序清单 (process reference) reader.

The technical planning workbook is a *dictionary candidate* source only: it never
drives the day schedule or the material packages.  This module therefore reads it
read-only, keeps the visible sheets' 工序名称 lists for cross-checking the mapping,
and explicitly reports hidden sheets as ignored (the review asked for that to be
provable rather than implied).

Absorbed from the isolated workspace
------------------------------------
``checks``-era prototype read the same workbook but only listed the hidden sheet
names implicitly.  This version keeps that behaviour and makes the ignore
decision explicit on every sheet entry, so a reviewer can prove from the JSON
which worksheets were skipped and why.

Public surface
--------------
- ``NAME_HEADERS`` / ``MAX_TITLE_ROWS``
- ``parse_process_dictionary(path, visible_only=True)`` -> JSON-able dict with
  ``sheets``, ``hidden_sheet_names``, ``visible_sheet_names``,
  ``ignored_hidden_sheets`` and a note that the workbook never feeds the schedule.
"""
from __future__ import annotations

from .xlsx import cell_map, load_workbook

NAME_HEADERS = ('工序名称', '标准\n工序名称', '标准工序名称')
MAX_TITLE_ROWS = 4
_IGNORE_REASON = 'hidden worksheet ignored by design'


def _header_cell(cells: dict, max_row: int) -> tuple[int, str] | tuple[None, None]:
    """Return (row, column) of the first 工序名称 header in the title rows."""
    wanted = {header.replace('\n', '').strip() for header in NAME_HEADERS}
    for row in range(1, min(MAX_TITLE_ROWS, max_row) + 1):
        for column in 'ABCDEF':
            value = (cells.get((column, row)) or {}).get('value')
            if isinstance(value, str) and value.replace('\n', '').strip() in wanted:
                return (row, column)
    return (None, None)


def _names(cells: dict, header_row: int, name_column: str, max_row: int) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for row in range(header_row + 1, max_row + 1):
        value = (cells.get((name_column, row)) or {}).get('value')
        if value in (None, ''):
            continue
        text = str(value).strip()
        if text and text not in seen:
            seen.add(text)
            names.append(text)
    return names


def parse_process_dictionary(path: str, visible_only: bool = True) -> dict:
    """Read the 工序清单 workbook; hidden sheets are ignored and named explicitly."""
    workbook = load_workbook(path)
    sheets: list[dict] = []
    for sheet in workbook['sheets']:
        state = sheet.get('state', 'visible')
        hidden = state != 'visible'
        entry: dict = {
            'name': sheet['name'],
            'state': state,
            'hidden': hidden,
            'ignored': False,
            'reason': None,
            'header': None,
            'names': [],
        }
        if hidden and visible_only:
            entry.update({'ignored': True, 'reason': _IGNORE_REASON})
            sheets.append(entry)
            continue
        cells = cell_map(sheet)
        max_row = max((row for _, row in cells), default=0)
        header_row, name_column = _header_cell(cells, max_row)
        if header_row is not None:
            entry['header'] = f'{name_column}{header_row}'
            entry['names'] = _names(cells, header_row, name_column, max_row)
        entry['name_count'] = len(entry['names'])
        sheets.append(entry)

    hidden_names = [entry['name'] for entry in sheets if entry['hidden']]
    return {
        'path': workbook['path'],
        'sha256': workbook['sha256'],
        'source_unchanged': workbook['source_unchanged'],
        'visible_only': visible_only,
        'sheets': sheets,
        'hidden_sheet_names': hidden_names,
        'visible_sheet_names': [entry['name'] for entry in sheets if not entry['hidden']],
        'ignored_hidden_sheets': [
            {'name': entry['name'], 'state': entry['state'], 'reason': entry['reason']}
            for entry in sheets if entry['ignored']
        ],
        'note': '工序清单只用于工序名称候选对照，不参与日计划与物料包生成；隐藏表按设计显式忽略。',
    }
