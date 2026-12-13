"""Pure MapDraft v0.1 validation and Layout project builder (Layer 3: cad_core)."""
from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
import re

DRAFT_VERSION = '0.1.0'
TERRAIN_IDS = ('T_GROUND', 'T_WALL', 'T_OBSTACLE', 'T_AISLE')
BLOCKED_KINDS = ('wall', 'obstacle')
COLOR_RE = r'^#[0-9a-fA-F]{6}$'

TERRAIN_KIND = {
    t[0]: t[1]
    for t in (
        ('T_OUTSIDE', 'outside'),
        ('T_GROUND', 'ground'),
        ('T_WALL', 'wall'),
        ('T_OBSTACLE', 'obstacle'),
        ('T_AISLE', 'aisle'),
    )
}
TERRAIN_NAME = {'T_OUTSIDE': '场外', 'T_GROUND': '地面', 'T_WALL': '墙', 'T_OBSTACLE': '障碍', 'T_AISLE': '通道'}


class DraftError(Exception):
    def __init__(self, code, message, details=None):
        self.code = code
        self.message = message
        self.details = details or {}
        super().__init__(message)

    def report(self):
        text = '[%s] %s' % (self.code, self.message)
        if self.details:
            text += '\n' + json.dumps(self.details, ensure_ascii=False, indent=2)
        return text


def fail(code, message, **details):
    raise DraftError(code, message, details)


def load_draft(path):
    try:
        raw = Path(path).read_bytes()
    except OSError as error:
        fail('DRAFT_UNREADABLE', '读取草稿失败', path=str(path), error=str(error))
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError as error:
        fail('DRAFT_ENCODING', '草稿不是 UTF-8（含 BOM）文本', error=str(error))
    try:
        draft = json.loads(text, parse_constant=lambda v: (_ for _ in ()).throw(ValueError(v)))
    except ValueError as error:
        fail('DRAFT_JSON', '草稿不是有效 JSON（拒绝 NaN/Infinity）', error=str(error))
    if not isinstance(draft, dict):
        fail('DRAFT_SCHEMA', '草稿必须是 JSON 对象')
    return draft, raw


def require_text(value, code, field):
    if not isinstance(value, str) or not value.strip():
        fail(code, '%s 必须为非空文本' % field, field=field)
    return value.strip()


def require_int(value, code, field):
    if type(value) is not int:
        fail(code, '%s 必须为整数' % field, field=field, value=value)
    return value


def require_rects(rects, dims, code_prefix, owner):
    """零基闭区间 + 越界校验；返回 [(col_start,row_start,col_end,row_end)]。"""
    columns, rows = dims
    if not isinstance(rects, list) or not rects:
        fail(code_prefix + '_RECTS', '%s 的 rects 必须是非空数组' % owner, owner=owner)
    out = []
    for index, rect in enumerate(rects):
        if not isinstance(rect, dict):
            fail(code_prefix + '_RECT', '%s 的 rects[%d] 必须是对象' % (owner, index), owner=owner, index=index)
        values = [
            require_int(rect.get(k), code_prefix + '_RECT_TYPE', '%s.rects[%d].%s' % (owner, index, k))
            for k in ('col_start', 'row_start', 'col_end', 'row_end')
        ]
        c0, r0, c1, r1 = values
        if c0 > c1 or r0 > r1:
            fail(
                code_prefix + '_RECT_ORDER',
                '%s 的 rects[%d] 必须是 col_start<=col_end 且 row_start<=row_end 的闭区间' % (owner, index),
                owner=owner,
                index=index,
                rect=rect,
            )
        if c0 < 0 or r0 < 0 or c1 >= columns or r1 >= rows:
            fail(
                code_prefix + '_OUT_OF_BOUNDS',
                '%s 的 rects[%d] 越界（grid %dx%d，零基闭区间）' % (owner, index, columns, rows),
                owner=owner,
                index=index,
                rect=rect,
            )
        out.append((c0, r0, c1, r1))
    return out


def cells_of(rects):
    for c0, r0, c1, r1 in rects:
        for col in range(c0, c1 + 1):
            for row in range(r0, r1 + 1):
                yield (col, row)


def check_overlap(entries, code, layer):
    """entries: [(key, rects)]；同层所有矩形互斥（含跨对象）。"""
    owner_by_cell = {}
    for owner, rects in entries:
        for cell in cells_of(rects):
            if cell in owner_by_cell:
                fail(
                    code,
                    '%s 层矩形重叠：格子 (col=%d,row=%d) 同时属于 %s 与 %s'
                    % (layer, cell[0], cell[1], owner_by_cell[cell], owner),
                    layer=layer,
                    cell=[cell[0], cell[1]],
                    owners=[owner_by_cell[cell], owner],
                )
            owner_by_cell[cell] = owner


def validate_draft(draft):
    if draft.get('version') != DRAFT_VERSION:
        fail('UNSUPPORTED_DRAFT_VERSION', '仅支持 MapDraft version=%s' % DRAFT_VERSION, version=draft.get('version'))
    name = require_text(draft.get('name'), 'DRAFT_NAME', 'name')

    source = draft.get('source')
    if not isinstance(source, dict):
        fail('DRAFT_SOURCE', 'source 必须为对象 {file_name, sha256}')
    file_name = require_text(source.get('file_name'), 'DRAFT_SOURCE_NAME', 'source.file_name')
    sha = require_text(source.get('sha256'), 'DRAFT_SOURCE_SHA', 'source.sha256').lower()
    if len(sha) != 64 or any(ch not in '0123456789abcdef' for ch in sha):
        fail('DRAFT_SOURCE_SHA', 'source.sha256 必须是 64 位十六进制', sha256=source.get('sha256'))

    calibration = draft.get('calibration')
    if not isinstance(calibration, dict):
        fail('DRAFT_CALIBRATION', 'calibration 必须为对象 {basis, meters_per_source_unit, origin{x,y}, y_axis}')
    require_text(calibration.get('basis'), 'DRAFT_CALIBRATION_BASIS', 'calibration.basis')
    scale = calibration.get('meters_per_source_unit')
    if type(scale) not in (int, float) or not math.isfinite(scale) or scale <= 0:
        fail('DRAFT_CALIBRATION_SCALE', 'calibration.meters_per_source_unit 必须是有限正数', value=scale)
    origin = calibration.get('origin')
    if not isinstance(origin, dict) or any(
        type(origin.get(axis)) not in (int, float) or not math.isfinite(origin[axis]) for axis in ('x', 'y')
    ):
        fail('DRAFT_CALIBRATION_ORIGIN', 'calibration.origin 必须为 {x,y} 数值')
    if calibration.get('y_axis') != 'down':
        fail(
            'UNSUPPORTED_Y_AXIS',
            "本项目网格固定 y 向下（top_left / x_right_y_down）；草稿 y_axis 必须为 'down'，"
            '向上坐标系请由标定侧先翻转，脚本不做隐式镜像',
            y_axis=calibration.get('y_axis'),
        )

    grid = draft.get('grid')
    if not isinstance(grid, dict):
        fail('DRAFT_GRID', 'grid 必须为对象 {columns, rows}')
    columns = require_int(grid.get('columns'), 'DRAFT_GRID', 'grid.columns')
    rows = require_int(grid.get('rows'), 'DRAFT_GRID', 'grid.rows')
    if not (1 <= columns <= 500 and 1 <= rows <= 500):
        fail('DRAFT_GRID_RANGE', 'grid 行列必须为 1..500 的整数（首版最多 250000 格）', columns=columns, rows=rows)
    dims = (columns, rows)

    terrain = draft.get('terrain')
    if not isinstance(terrain, list):
        fail('DRAFT_TERRAIN', 'terrain 必须为数组 [{terrain_id, rects}]')
    terrain_entries, terrain_cells = [], {}
    for index, item in enumerate(terrain):
        if not isinstance(item, dict):
            fail('DRAFT_TERRAIN_ITEM', 'terrain[%d] 必须为对象' % index, index=index)
        terrain_id = item.get('terrain_id')
        if terrain_id not in TERRAIN_IDS:
            fail(
                'UNKNOWN_TERRAIN',
                'terrain_id 仅允许 %s（未列出的格子=场外）' % '/'.join(TERRAIN_IDS),
                index=index,
                terrain_id=terrain_id,
            )
        rects = require_rects(item.get('rects'), dims, 'TERRAIN', 'terrain[%d](%s)' % (index, terrain_id))
        terrain_entries.append(('terrain[%d](%s)' % (index, terrain_id), rects))
        for cell in cells_of(rects):
            terrain_cells[cell] = terrain_id
    check_overlap(terrain_entries, 'TERRAIN_OVERLAP', 'terrain')

    zones = draft.get('zones', [])
    if not isinstance(zones, list):
        fail('DRAFT_ZONES', 'zones 必须为数组')
    zone_ids, zone_entries, zone_meta, zone_cells = set(), [], {}, {}
    for index, zone in enumerate(zones):
        if not isinstance(zone, dict):
            fail('DRAFT_ZONE_ITEM', 'zones[%d] 必须为对象' % index, index=index)
        zone_id = require_text(zone.get('id'), 'DRAFT_ZONE_ID', 'zones[%d].id' % index)
        if zone_id in zone_ids:
            fail('DUPLICATE_ID', '分区 id 重复', zone_id=zone_id)
        zone_ids.add(zone_id)
        zone_name = require_text(zone.get('name'), 'DRAFT_ZONE_NAME', 'zones[%d].name' % index)
        category = require_text(zone.get('category'), 'DRAFT_ZONE_CATEGORY', 'zones[%d].category' % index)
        color = require_text(zone.get('color'), 'DRAFT_ZONE_COLOR', 'zones[%d].color' % index)
        if not re.fullmatch(COLOR_RE, color):
            fail('DRAFT_ZONE_COLOR', '分区颜色必须为 #RRGGBB', zone_id=zone_id, color=color)
        rects = require_rects(zone.get('rects'), dims, 'ZONE', 'zones[%d](%s)' % (index, zone_id))
        zone_entries.append((zone_id, rects))
        zone_meta[zone_id] = dict(id=zone_id, name=zone_name, category=category, color=color)
        for cell in cells_of(rects):
            zone_cells[cell] = zone_id
    check_overlap(zone_entries, 'ZONE_OVERLAP', 'zones')
    outside_zone_cells = sorted(cell for cell in zone_cells if terrain_cells.get(cell, 'T_OUTSIDE') == 'T_OUTSIDE')
    if outside_zone_cells:
        sample = [dict(col=c, row=r) for c, r in outside_zone_cells[:20]]
        fail(
            'ZONE_ON_OUTSIDE',
            '分区覆盖了场外格（未铺地形）：%d 格，例如 %s' % (len(outside_zone_cells), sample[:5]),
            count=len(outside_zone_cells),
            cells=sample,
        )

    locations = draft.get('locations', [])
    if not isinstance(locations, list):
        fail('DRAFT_LOCATIONS', 'locations 必须为数组')
    location_ids, annotations = set(), []
    for index, location in enumerate(locations):
        if not isinstance(location, dict):
            fail('DRAFT_LOCATION_ITEM', 'locations[%d] 必须为对象' % index, index=index)
        location_id = require_text(location.get('id'), 'DRAFT_LOCATION_ID', 'locations[%d].id' % index)
        if location_id in location_ids or location_id in zone_ids:
            fail('DUPLICATE_ID', '位置/分区 id 重复', id=location_id)
        location_ids.add(location_id)
        anchor = location.get('anchor')
        if not isinstance(anchor, dict):
            fail('DRAFT_LOCATION_ANCHOR', 'locations[%d].anchor 必须为 {col,row}' % index, id=location_id)
        col = require_int(anchor.get('col'), 'DRAFT_LOCATION_ANCHOR', 'locations[%d].anchor.col' % index)
        row = require_int(anchor.get('row'), 'DRAFT_LOCATION_ANCHOR', 'locations[%d].anchor.row' % index)
        if not (0 <= col < columns and 0 <= row < rows):
            fail(
                'LOCATION_OUT_OF_BOUNDS',
                '位置 %s 的锚点 (col=%d,row=%d) 越界' % (location_id, col, row),
                id=location_id,
                anchor=[col, row],
            )
        terrain_id = terrain_cells.get((col, row), 'T_OUTSIDE')
        kind = TERRAIN_KIND[terrain_id]
        if kind in BLOCKED_KINDS:
            fail(
                'LOCATION_BLOCKED',
                '位置 %s 落在%s格 (col=%d,row=%d)' % (location_id, TERRAIN_NAME[terrain_id], col, row),
                id=location_id,
                anchor=[col, row],
                terrain_id=terrain_id,
            )
        if kind == 'outside':
            fail(
                'LOCATION_ON_OUTSIDE',
                '位置 %s 落在场外格 (col=%d,row=%d)：请先铺地形' % (location_id, col, row),
                id=location_id,
                anchor=[col, row],
            )
        text = location.get('text')
        if not isinstance(text, str) or not text.strip():
            text = location_id
        annotation = dict(id=location_id, text=text, anchor=dict(col=col, row=row))
        if isinstance(location.get('kind'), str) and location['kind']:
            annotation['kind'] = location['kind']
        if isinstance(location.get('source_ref'), str) and location['source_ref']:
            annotation['source_ref'] = location['source_ref']
        annotations.append(annotation)

    unknowns = draft.get('unknowns', [])
    if not isinstance(unknowns, list):
        fail('DRAFT_UNKNOWNS', 'unknowns 必须为数组')
    recorded_unknowns = []
    blocking = []
    for index, item in enumerate(unknowns):
        if not isinstance(item, dict):
            fail('DRAFT_UNKNOWN_ITEM', 'unknowns[%d] 必须为对象' % index, index=index)
        source_ref = item.get('source_ref')
        if not isinstance(source_ref, str) or not source_ref.strip():
            fail('DRAFT_UNKNOWN_SOURCE_REF', 'unknowns[%d].source_ref 必须为非空文本' % index, index=index)
        reason = item.get('reason')
        if not isinstance(reason, str) or not reason.strip():
            fail('DRAFT_UNKNOWN_REASON', 'unknowns[%d].reason 必须为非空文本' % index, index=index)
        flag = item.get('blocking')
        if not isinstance(flag, bool):
            fail('DRAFT_UNKNOWN_BLOCKING', 'unknowns[%d].blocking 必须为布尔值' % index, index=index)
        entry = dict(source_ref=source_ref.strip(), reason=reason.strip(), blocking=flag)
        recorded_unknowns.append(entry)
        if flag:
            blocking.append(entry)
    if blocking:
        fail(
            'BLOCKING_UNKNOWNS',
            '存在 %d 条 blocking=true 的疑点，拒绝生成项目（请先人工确认或改标非阻断）' % len(blocking),
            unknowns=blocking,
        )

    return dict(
        project_name=name,
        source=dict(file_name=file_name, sha256=sha),
        calibration=calibration,
        grid=dict(columns=columns, rows=rows),
        terrain_cells=terrain_cells,
        zones=zone_meta,
        zone_cells=zone_cells,
        annotations=annotations,
        unknowns=recorded_unknowns,
        counts=dict(
            terrain_rects=sum(len(r) for _, r in terrain_entries),
            zone_rects=sum(len(r) for _, r in zone_entries),
            locations=len(annotations),
            unknowns=len(recorded_unknowns),
        ),
    )


def build_project(checked, project, draft_sha):
    zones = []
    for zone_id in sorted(checked['zones']):
        meta = checked['zones'][zone_id]
        zones.append(dict(id=meta['id'], name=meta['name'], category=meta['category'], color=meta['color'], note=''))
    cell_map = {}
    for cell, terrain_id in checked['terrain_cells'].items():
        cell_map[cell] = dict(col=cell[0], row=cell[1], terrain_id=terrain_id, zone_id=None)
    for cell, zone_id in checked['zone_cells'].items():
        entry = cell_map.get(cell) or dict(col=cell[0], row=cell[1], terrain_id='T_OUTSIDE', zone_id=None)
        entry['zone_id'] = zone_id
        cell_map[cell] = entry
    cells = [
        cell_map[k]
        for k in sorted(cell_map, key=lambda p: (p[1], p[0]))
        if not (cell_map[k]['terrain_id'] == 'T_OUTSIDE' and cell_map[k]['zone_id'] is None)
    ]
    layout = project['layout']
    layout.update(zones=zones, cells=cells, annotations=deepcopy(checked['annotations']))
    layout['extensions'] = dict(
        map_import=dict(
            version=DRAFT_VERSION,
            source=checked['source'],
            calibration=checked['calibration'],
            unknowns=checked['unknowns'],
            draft=dict(sha256=draft_sha, version=DRAFT_VERSION),
            generator=dict(tool='tools/import_map_draft.py', storage_schema=project['schema_version']),
            stats=checked['counts'],
        )
    )
    return project
