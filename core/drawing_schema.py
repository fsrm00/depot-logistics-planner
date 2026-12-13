"""Drawing geometry overlay schema validation and compact serialization."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math

from core.domain_model import LayoutError, require

RAW_OVERLAY_FORMAT = 'CadRawOverlay'
RAW_OVERLAY_VERSION = '0.1'
RAW_OVERLAY_DIR = 'projects/cad-raw-overlays'
EXPORT_MODES = ('vector_layers', 'full_original')



def compact_json(value) -> bytes:
    """Serialize JSON compactly without NaN/Infinity for large raw overlays."""
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n'
    ).encode('utf-8')


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _finite_number(val) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _valid_point2(pt) -> bool:
    return isinstance(pt, (list, tuple)) and len(pt) == 2 and _finite_number(pt[0]) and _finite_number(pt[1])


def validate_drawing_geometry(overlay: dict) -> dict:
    """Validate and sanitize a drawing_geometry overlay dict before storing in layout.extensions."""
    require(
        isinstance(overlay, dict) and overlay.get('version') == '1',
        'INVALID_OVERLAY',
        '叠加图层必须是 version="1" 的 drawing_geometry 对象',
    )
    cleaned = deepcopy(overlay)

    for key in ('walls', 'aisle_edges', 'routes'):
        items = cleaned.get(key)
        if items is None:
            cleaned[key] = []
            continue
        require(isinstance(items, list), 'INVALID_OVERLAY', f'{key} 必须是列表')
        for item in items:
            require(isinstance(item, dict), 'INVALID_OVERLAY', f'{key} 元素必须是对象')
            pts = item.get('points')
            require(
                isinstance(pts, list) and len(pts) >= 2 and all(_valid_point2(p) for p in pts),
                'INVALID_OVERLAY',
                f'{key} 含无效线段坐标',
            )

    cols = cleaned.get('column_candidates')
    if cols is None:
        cleaned['column_candidates'] = []
    else:
        require(isinstance(cols, list), 'INVALID_OVERLAY', 'column_candidates 必须是列表')
        for col_item in cols:
            require(isinstance(col_item, dict), 'INVALID_OVERLAY', 'column_candidates 元素必须是对象')
            bounds = col_item.get('bounds')
            require(
                isinstance(bounds, list) and len(bounds) == 4 and all(_finite_number(v) for v in bounds),
                'INVALID_OVERLAY',
                'column_candidates 含无效边界框',
            )

    labels = cleaned.get('labels')
    if labels is None:
        cleaned['labels'] = []
    else:
        require(isinstance(labels, list), 'INVALID_OVERLAY', 'labels 必须是列表')
        for lbl in labels:
            require(isinstance(lbl, dict), 'INVALID_OVERLAY', 'labels 元素必须是对象')
            anchor = lbl.get('anchor')
            require(
                isinstance(anchor, dict) and _finite_number(anchor.get('col')) and _finite_number(anchor.get('row')),
                'INVALID_OVERLAY',
                'labels 含无效锚点',
            )

    fl = cleaned.get('fitting_layers')
    if fl is None:
        cleaned['fitting_layers'] = []
    else:
        require(isinstance(fl, list), 'INVALID_OVERLAY', 'fitting_layers 必须是列表')
        for group in fl:
            require(
                isinstance(group, dict) and isinstance(group.get('id'), str) and group['id']
                and isinstance(group.get('name'), str) and group['name'],
                'INVALID_OVERLAY',
                'fitting_layers 图层缺少有效 id 或 name',
            )
            paths = group.get('paths')
            if paths is None:
                group['paths'] = []
            else:
                require(isinstance(paths, list), 'INVALID_OVERLAY', '图层 paths 必须是列表')
                for path in paths:
                    require(isinstance(path, dict), 'INVALID_OVERLAY', '图层 path 必须是对象')
                    pts = path.get('points')
                    require(
                        isinstance(pts, list) and len(pts) >= 2 and all(_valid_point2(p) for p in pts),
                        'INVALID_OVERLAY',
                        f'图层 {group["name"]} 含无效线段坐标',
                    )
            points = group.get('points')
            if points is None:
                group['points'] = []
            else:
                require(isinstance(points, list), 'INVALID_OVERLAY', '图层 points 必须是列表')
                for pt in points:
                    require(isinstance(pt, dict) and _valid_point2(pt.get('at')), 'INVALID_OVERLAY', f'图层 {group["name"]} 含无效点坐标')

    img = cleaned.get('image_overlay')
    if img is not None:
        require(isinstance(img, dict), 'INVALID_OVERLAY', 'image_overlay 必须是对象')
        require(img.get('mime') == 'image/png', 'INVALID_OVERLAY', 'image_overlay.mime 必须是 image/png')
        data_url = img.get('data_url')
        require(
            isinstance(data_url, str) and data_url.startswith('data:image/png;base64,') and len(data_url) > 30,
            'INVALID_OVERLAY',
            'image_overlay.data_url 格式无效',
        )
        bounds = img.get('bounds_m')
        require(
            isinstance(bounds, list) and len(bounds) == 4 and all(_finite_number(v) for v in bounds)
            and bounds[2] > 0 and bounds[3] > 0,
            'INVALID_OVERLAY',
            'image_overlay.bounds_m 无效',
        )
        px_size = img.get('pixel_size')
        require(
            isinstance(px_size, list) and len(px_size) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in px_size),
            'INVALID_OVERLAY',
            'image_overlay.pixel_size 无效',
        )
        px_per_m = img.get('px_per_m')
        require(_finite_number(px_per_m) and px_per_m > 0, 'INVALID_OVERLAY', 'image_overlay.px_per_m 无效')

    try:
        json.dumps(cleaned, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise LayoutError('INVALID_OVERLAY', f'叠加图层包含非法的 JSON 数值：{exc}') from exc
    return cleaned


def summarize_drawing_geometry(overlay: dict | None, target_grid: dict | None = None) -> dict:
    """Compute a concise summary of an active or candidate drawing_geometry overlay."""
    if not isinstance(overlay, dict) or overlay.get('version') != '1':
        return dict(
            present=False,
            kind='none',
            source_name='',
            layer_count=0,
            path_count=0,
            point_count=0,
            text_count=0,
            legacy_count=0,
            has_image_overlay=False,
            pixel_size=None,
            rendered_segments=0,
            rendered_layers=0,
            overlay_frame=None,
            board_grid=None,
            size_mismatch=False,
        )
    fl = overlay.get('fitting_layers') or []
    path_count = sum(len(g.get('paths') or []) for g in fl)
    point_count = sum(len(g.get('points') or []) for g in fl)
    text_count = sum(1 for g in fl for pt in (g.get('points') or []) if pt.get('text'))
    legacy_count = sum(
        len(overlay.get(k) or [])
        for k in ('walls', 'aisle_edges', 'routes', 'column_candidates', 'labels')
    )
    img = overlay.get('image_overlay') if isinstance(overlay.get('image_overlay'), dict) else None
    meta = overlay.get('overlay_meta') if isinstance(overlay.get('overlay_meta'), dict) else {}
    frame = meta.get('frame') if isinstance(meta.get('frame'), dict) else None
    extent = frame.get('extent_m') if frame else None
    board_grid = (
        [target_grid.get('columns'), target_grid.get('rows')]
        if isinstance(target_grid, dict) and target_grid.get('columns') and target_grid.get('rows')
        else None
    )
    size_mismatch = False
    if extent and board_grid and len(extent) == 2:
        size_mismatch = (
            math.ceil(float(extent[0])) != int(board_grid[0])
            or math.ceil(float(extent[1])) != int(board_grid[1])
        )
    kind = str(
        overlay.get('kind')
        or meta.get('kind')
        or ('full_original' if img else 'fitting_layers' if fl else 'reference_legacy')
    )
    source_name = str(overlay.get('source_name') or meta.get('source_name') or '')
    return dict(
        present=True,
        kind=kind,
        overlay_id=str(overlay.get('overlay_id') or meta.get('overlay_id') or ''),
        source_name=source_name,
        layer_count=len(fl),
        path_count=path_count,
        point_count=point_count,
        text_count=text_count,
        legacy_count=legacy_count,
        has_image_overlay=img is not None,
        pixel_size=list(img['pixel_size']) if img and img.get('pixel_size') else None,
        rendered_segments=int(img.get('rendered_segments') or 0) if img else 0,
        rendered_layers=int(img.get('rendered_layers') or 0) if img else 0,
        overlay_frame=extent,
        board_grid=board_grid,
        size_mismatch=size_mismatch,
    )
