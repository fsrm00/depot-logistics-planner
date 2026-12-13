"""Board calibration alignment, overlay normalization, and unified raw-overlay facade."""
from __future__ import annotations

import base64
from copy import deepcopy
import json
from pathlib import Path

from cad_core.dxf_extract import (
    _extract_dxf_vector_layers,
    _extract_raw_paths,
    _layer_hue,
    _layer_rgb,
    _read_dxf_cached,
    _workbench_source_sha,
    find_source_dxf,
    layer_color,
    raw_overlay_info,
)
from cad_core.overlay_raster import (
    _build_full_original_overlay,
    _encode_indexed_png,
    build_raw_overlay,
)
from core.domain_model import LayoutError, require
from core.drawing_schema import (
    EXPORT_MODES,
    RAW_OVERLAY_DIR,
    RAW_OVERLAY_FORMAT,
    RAW_OVERLAY_VERSION,
    _finite_number,
    _sha256,
    _valid_point2,
    compact_json,
    summarize_drawing_geometry,
    validate_drawing_geometry,
)

__all__ = [
    'EXPORT_MODES',
    'LayoutError',
    'RAW_OVERLAY_DIR',
    'RAW_OVERLAY_FORMAT',
    'RAW_OVERLAY_VERSION',
    '_build_full_original_overlay',
    '_encode_indexed_png',
    '_extract_dxf_vector_layers',
    '_extract_raw_paths',
    '_finite_number',
    '_layer_hue',
    '_layer_rgb',
    '_read_dxf_cached',
    '_sha256',
    '_valid_point2',
    '_workbench_source_sha',
    'board_cad_calibration',
    'board_cad_calibration_summary',
    'build_board_raw_overlay',
    'build_raw_overlay',
    'compact_json',
    'find_source_dxf',
    'layer_color',
    'list_saved_overlays',
    'normalize_overlay_payload',
    'raw_overlay_info',
    'realign_drawing_geometry_to_board',
    'require',
    'summarize_drawing_geometry',
    'validate_drawing_geometry',
]

def _project_board_calibration_raw(project: dict | None) -> dict | None:
    """Extract CAD calibration and source sha256 from a project dict without requiring local DXF."""
    if not isinstance(project, dict):
        return None
    layout = project.get('layout') or {}
    grid = layout.get('grid') or {}
    cols, rows = grid.get('columns'), grid.get('rows')
    if not (_finite_number(cols) and _finite_number(rows) and 0 < cols <= 500 and 0 < rows <= 500):
        return None
    ext = layout.get('extensions') or {}
    cf = ext.get('cad_fitting') if isinstance(ext.get('cad_fitting'), dict) else None
    dg = ext.get('drawing_geometry') if isinstance(ext.get('drawing_geometry'), dict) else None
    meta = dg.get('overlay_meta') if dg and isinstance(dg.get('overlay_meta'), dict) else None

    for candidate_cal, candidate_sha, candidate_name in [
        (
            cf.get('calibration') if cf else None,
            ((cf.get('source') or {}).get('sha256') if cf else None),
            ((cf.get('source') or {}).get('file_name') if cf else ''),
        ),
        (
            meta.get('calibration') if meta else None,
            meta.get('source_sha256') if meta else None,
            (meta.get('source_name') or (dg.get('source_name') if dg else '') or '') if meta else '',
        ),
    ]:
        if (
            isinstance(candidate_cal, dict)
            and _valid_point2(candidate_cal.get('origin_wcs'))
            and _finite_number(candidate_cal.get('meters_per_unit'))
            and candidate_cal.get('meters_per_unit') > 0
            and isinstance(candidate_sha, str)
            and len(candidate_sha) == 64
        ):
            return dict(
                columns=float(cols),
                rows=float(rows),
                origin_wcs=[float(candidate_cal['origin_wcs'][0]), float(candidate_cal['origin_wcs'][1])],
                meters_per_unit=float(candidate_cal['meters_per_unit']),
                basis=str(candidate_cal.get('basis') or ''),
                independent_check=deepcopy(candidate_cal.get('independent_check') or {}),
                source_sha256=candidate_sha,
                source_name=str(candidate_name or ''),
            )
    return None


def realign_drawing_geometry_to_board(dg: dict, target_project: dict | None) -> tuple[dict, dict | None]:
    """Shift an overlay generated with another origin_wcs/scale of the same DWG to match the open board."""
    board = _project_board_calibration_raw(target_project)
    if board is None or not isinstance(dg, dict):
        return dg, None
    meta = dg.get('overlay_meta')
    if not isinstance(meta, dict):
        return dg, None
    ov_sha = meta.get('source_sha256')
    ov_cal = meta.get('calibration')
    if (
        not isinstance(ov_sha, str)
        or ov_sha != board['source_sha256']
        or not isinstance(ov_cal, dict)
        or not _valid_point2(ov_cal.get('origin_wcs'))
        or not _finite_number(ov_cal.get('meters_per_unit'))
        or ov_cal.get('meters_per_unit') <= 0
    ):
        return dg, None

    ov_ox, ov_oy = float(ov_cal['origin_wcs'][0]), float(ov_cal['origin_wcs'][1])
    ov_scale = float(ov_cal['meters_per_unit'])
    bd_ox, bd_oy = board['origin_wcs']
    bd_scale = board['meters_per_unit']

    ratio = bd_scale / ov_scale
    dx = (ov_ox - bd_ox) * bd_scale
    dy = (bd_oy - ov_oy) * bd_scale
    if abs(dx) <= 1e-6 and abs(dy) <= 1e-6 and abs(ratio - 1.0) <= 1e-9:
        return dg, None

    def tx(x: float, y: float) -> list[float]:
        return [round(float(x) * ratio + dx, 4), round(float(y) * ratio + dy, 4)]

    realigned = deepcopy(dg)
    img = realigned.get('image_overlay')
    if isinstance(img, dict) and isinstance(img.get('bounds_m'), list) and len(img['bounds_m']) == 4:
        bx, by, bw, bh = img['bounds_m']
        sx, sy = tx(bx, by)
        img['bounds_m'] = [sx, sy, round(float(bw) * ratio, 4), round(float(bh) * ratio, 4)]

    for group in realigned.get('fitting_layers') or []:
        for path in group.get('paths') or []:
            path['points'] = [tx(pt[0], pt[1]) for pt in (path.get('points') or [])]
        for pt in group.get('points') or []:
            pt['at'] = tx(pt['at'][0], pt['at'][1])

    for key in ('walls', 'aisle_edges', 'routes'):
        for item in realigned.get(key) or []:
            item['points'] = [tx(pt[0], pt[1]) for pt in (item.get('points') or [])]

    for col in realigned.get('column_candidates') or []:
        b = col.get('bounds') or []
        if len(b) == 4:
            p0 = tx(b[0], b[1])
            p1 = tx(b[2], b[3])
            col['bounds'] = [min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1])]

    for lbl in realigned.get('labels') or []:
        anc = lbl.get('anchor')
        if isinstance(anc, dict) and _finite_number(anc.get('col')) and _finite_number(anc.get('row')):
            nx, ny = tx(anc['col'], anc['row'])
            anc['col'], anc['row'] = nx, ny

    rmeta = realigned.setdefault('overlay_meta', {})
    rmeta['realigned_from'] = dict(
        origin_wcs=[ov_ox, ov_oy],
        meters_per_unit=ov_scale,
        shift_m=[round(dx, 4), round(dy, 4)],
        scale_ratio=round(ratio, 6),
    )
    rmeta['calibration'] = dict(
        origin_wcs=board['origin_wcs'],
        meters_per_unit=board['meters_per_unit'],
        basis=board['basis'],
        independent_check=board['independent_check'],
    )
    rmeta['frame'] = dict(unit='m', x_axis='right', y_axis='down', extent_m=[board['columns'], board['rows']])
    realigned = validate_drawing_geometry(realigned)
    return realigned, dict(shift_m=[round(dx, 4), round(dy, 4)], scale_ratio=round(ratio, 6))


def normalize_overlay_payload(payload, target_grid: dict | None = None, target_project: dict | None = None) -> tuple[dict, dict]:
    """Normalize CadRawOverlay, CadFittingLayers, Project JSON, or raw drawing_geometry into validated drawing_geometry."""
    require(isinstance(payload, dict), 'INVALID_OVERLAY', '叠加图层文件必须是 JSON 对象')
    fmt = payload.get('format')
    if fmt == RAW_OVERLAY_FORMAT:
        require(payload.get('version') == RAW_OVERLAY_VERSION, 'INVALID_OVERLAY', '不支持的原始叠加图层版本')
        dg = validate_drawing_geometry(payload.get('drawing_geometry'))
        meta = deepcopy(dg.get('overlay_meta') or {})
        default_kind = 'full_original' if dg.get('image_overlay') or payload.get('mode') == 'full_original' else 'raw_dwg'
        meta.setdefault('kind', default_kind)
        meta.setdefault('overlay_id', payload.get('overlay_id'))
        meta.setdefault('source_name', payload.get('source_name') or (payload.get('source') or {}).get('file_name') or '')
        if (payload.get('source') or {}).get('sha256'):
            meta.setdefault('source_sha256', payload['source']['sha256'])
        meta.setdefault('frame', deepcopy(payload.get('frame')))
        meta.setdefault('calibration', deepcopy(payload.get('calibration')))
        dg['overlay_meta'] = meta
        dg.setdefault('kind', meta['kind'])
        dg.setdefault('overlay_id', meta.get('overlay_id'))
        dg.setdefault('source_name', meta.get('source_name'))
    elif fmt == 'CadFittingLayers':
        from cad_core.fitting import build_fitting_project

        project = build_fitting_project(payload)
        dg = validate_drawing_geometry(project['layout']['extensions']['drawing_geometry'])
        overlay_id = _sha256(compact_json(payload))[:16]
        source_name = str((payload.get('source') or {}).get('file_name') or '拟合图层')
        source_sha = (payload.get('source') or {}).get('sha256')
        dg['kind'] = 'fitting_layers'
        dg['overlay_id'] = overlay_id
        dg['source_name'] = source_name
        dg['overlay_meta'] = dict(
            kind='fitting_layers',
            overlay_id=overlay_id,
            source_name=source_name,
            source_sha256=source_sha,
            frame=deepcopy(payload.get('frame')),
            calibration=deepcopy(payload.get('calibration')),
            selected_layers=[g.get('id') for g in payload.get('layers') or []],
        )
    elif 'schema_version' in payload and isinstance(payload.get('layout'), dict):
        layout = payload['layout']
        ext = layout.get('extensions') or {}
        raw_dg = ext.get('drawing_geometry')
        require(
            isinstance(raw_dg, dict) and raw_dg.get('version') == '1',
            'INVALID_OVERLAY',
            '该系统项目文件不包含可叠加的 CAD 图层（drawing_geometry）',
        )
        dg = validate_drawing_geometry(raw_dg)
        meta = deepcopy(dg.get('overlay_meta') or {})
        cf = ext.get('cad_fitting') if isinstance(ext.get('cad_fitting'), dict) else {}
        grid = layout.get('grid') if isinstance(layout.get('grid'), dict) else {}
        if not meta.get('frame') and grid.get('columns') and grid.get('rows'):
            meta['frame'] = dict(unit='m', x_axis='right', y_axis='down', extent_m=[grid['columns'], grid['rows']])
        if not meta.get('calibration') and isinstance(cf.get('calibration'), dict):
            meta['calibration'] = deepcopy(cf['calibration'])
        if not meta.get('source_sha256') and (cf.get('source') or {}).get('sha256'):
            meta['source_sha256'] = cf['source']['sha256']
        source_name = str(
            dg.get('source_name')
            or meta.get('source_name')
            or (cf.get('source') or {}).get('file_name')
            or payload.get('name')
            or layout.get('name')
            or ''
        )
        overlay_id = str(dg.get('overlay_id') or meta.get('overlay_id') or _sha256(compact_json(dg))[:16])
        kind = str(
            dg.get('kind')
            or meta.get('kind')
            or ('full_original' if dg.get('image_overlay') else 'fitting_layers' if dg.get('fitting_layers') else 'reference_legacy')
        )
        meta.setdefault('kind', kind)
        meta.setdefault('overlay_id', overlay_id)
        meta.setdefault('source_name', source_name)
        dg['kind'] = kind
        dg['overlay_id'] = overlay_id
        dg['source_name'] = source_name
        dg['overlay_meta'] = meta
    elif payload.get('version') == '1':
        dg = validate_drawing_geometry(payload)
        has_any = bool(
            dg.get('image_overlay')
            or dg.get('fitting_layers')
            or any(dg.get(k) for k in ('walls', 'aisle_edges', 'routes', 'column_candidates', 'labels'))
        )
        require(has_any, 'INVALID_OVERLAY', '叠加图层不包含任何几何内容')
        overlay_id = str(dg.get('overlay_id') or _sha256(compact_json(dg))[:16])
        dg.setdefault('kind', 'full_original' if dg.get('image_overlay') else 'fitting_layers' if dg.get('fitting_layers') else 'reference_legacy')
        dg.setdefault('overlay_id', overlay_id)
        dg.setdefault('source_name', '')
    else:
        raise LayoutError(
            'INVALID_OVERLAY',
            '不支持的图层文件格式；请选择「完全原图/原始 DWG 叠加图层」「所选拟合图层」或含对照底图的系统项目 JSON',
        )

    dg, realigned = realign_drawing_geometry_to_board(dg, target_project)
    summary = summarize_drawing_geometry(dg, target_grid)
    if realigned is not None:
        summary['realigned'] = realigned
    return dg, summary


def list_saved_overlays(root: Path, limit: int = 50) -> list[dict]:
    """List saved raw DWG overlays, full-original overlays, and fitting layer exports under projects/."""
    root_path = Path(root).resolve()
    projects_root = root_path / 'projects'
    entries: list[tuple[float, dict]] = []

    candidates: list[tuple[Path, str]] = []
    raw_dir = projects_root / 'cad-raw-overlays'
    if raw_dir.is_dir():
        for p in raw_dir.rglob('原始DWG叠加图层.json'):
            candidates.append((p, 'raw_dwg'))
    fit_dir = projects_root / 'cad-fitting'
    if fit_dir.is_dir():
        for p in fit_dir.rglob('所选拟合图层.json'):
            candidates.append((p, 'fitting_layers'))

    for path, expected_kind in candidates:
        try:
            stat = path.stat()
            data = json.loads(path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        rel = str(path.resolve().relative_to(root_path)).replace('\\', '/')
        if expected_kind == 'raw_dwg' and data.get('format') == RAW_OVERLAY_FORMAT:
            stats = data.get('stats') or {}
            source_name = str(data.get('source_name') or (data.get('source') or {}).get('file_name') or path.stem)
            frame = (data.get('frame') or {}).get('extent_m')
            dg = data.get('drawing_geometry') or {}
            is_full = data.get('mode') == 'full_original' or dg.get('kind') == 'full_original'
            layer_count = int(stats.get('rendered_layers') or stats.get('layer_count') or 0)
            path_count = int(stats.get('rendered_segments') or stats.get('path_count') or 0)
            point_count = int(stats.get('point_count') or 0)
            frame_txt = f'{int(round(frame[0]))}×{int(round(frame[1]))}m · ' if isinstance(frame, list) and len(frame) == 2 else ''
            if is_full:
                px_sz = stats.get('pixel_size') or (dg.get('image_overlay') or {}).get('pixel_size') or []
                px_txt = f'{px_sz[0]}×{px_sz[1]}px' if len(px_sz) == 2 else '高清原图'
                label = f'[完全原图] {source_name} · {frame_txt}{px_txt} / {layer_count}层'
                kind = 'full_original'
            else:
                label = f'[原始DWG矢量] {source_name} · {frame_txt}{layer_count}层 / {path_count}线'
                kind = 'raw_dwg'
            entries.append((
                stat.st_mtime,
                dict(
                    path=rel,
                    label=label,
                    kind=kind,
                    source_name=source_name,
                    layer_count=layer_count,
                    path_count=path_count,
                    point_count=point_count,
                    frame=frame,
                    mtime=stat.st_mtime,
                ),
            ))
        elif expected_kind == 'fitting_layers' and data.get('format') == 'CadFittingLayers':
            layers = data.get('layers') or []
            source_name = str((data.get('source') or {}).get('file_name') or path.stem)
            frame = (data.get('frame') or {}).get('extent_m')
            feat_count = sum(len(g.get('features') or []) for g in layers if isinstance(g, dict))
            label = f'[拟合图层] {source_name} · {len(layers)}组 / {feat_count}要素'
            entries.append((
                stat.st_mtime,
                dict(
                    path=rel,
                    label=label,
                    kind='fitting_layers',
                    source_name=source_name,
                    layer_count=len(layers),
                    path_count=feat_count,
                    point_count=0,
                    frame=frame,
                    mtime=stat.st_mtime,
                ),
            ))

    entries.sort(key=lambda item: item[0], reverse=True)
    return [item for _, item in entries[:limit]]


def board_cad_calibration(project: dict | None, root: Path | None = None) -> dict | None:
    """Resolve matching DXF source + calibration tied to a saved/open board project."""
    if not isinstance(project, dict):
        return None
    layout = project.get('layout') or {}
    grid = layout.get('grid') or {}
    cols, rows = grid.get('columns'), grid.get('rows')
    if not (_finite_number(cols) and _finite_number(rows) and 0 < cols <= 500 and 0 < rows <= 500):
        return None
    ext = layout.get('extensions') or {}
    cf = ext.get('cad_fitting') if isinstance(ext.get('cad_fitting'), dict) else None
    dg = ext.get('drawing_geometry') if isinstance(ext.get('drawing_geometry'), dict) else None
    meta = dg.get('overlay_meta') if dg and isinstance(dg.get('overlay_meta'), dict) else None

    cal = None
    source_sha = None
    source_name = ''
    for candidate_cal, candidate_sha, candidate_name in [
        (
            cf.get('calibration') if cf else None,
            ((cf.get('source') or {}).get('sha256') if cf else None),
            ((cf.get('source') or {}).get('file_name') if cf else ''),
        ),
        (
            meta.get('calibration') if meta else None,
            meta.get('source_sha256') if meta else None,
            (meta.get('source_name') or (dg.get('source_name') if dg else '') or '') if meta else '',
        ),
    ]:
        if (
            isinstance(candidate_cal, dict)
            and _valid_point2(candidate_cal.get('origin_wcs'))
            and _finite_number(candidate_cal.get('meters_per_unit'))
            and candidate_cal.get('meters_per_unit') > 0
            and isinstance(candidate_sha, str)
            and len(candidate_sha) == 64
        ):
            cal = candidate_cal
            source_sha = candidate_sha
            source_name = str(candidate_name or '')
            break

    if cal is None or not source_sha:
        return None
    dxf_path = find_source_dxf(
        dict(source_import=dict(source_sha256=source_sha, source_name=source_name)),
        root=root,
    )
    if dxf_path is None:
        return None
    return dict(
        columns=float(cols),
        rows=float(rows),
        origin_wcs=[float(cal['origin_wcs'][0]), float(cal['origin_wcs'][1])],
        meters_per_unit=float(cal['meters_per_unit']),
        basis=str(cal.get('basis') or ''),
        independent_check=deepcopy(cal.get('independent_check') or {}),
        source_sha256=source_sha,
        source_name=source_name,
        dxf_path=dxf_path,
    )


def board_cad_calibration_summary(project: dict | None, root: Path | None = None) -> dict:
    """Return client-safe metadata indicating if the open board can auto-generate a calibrated DXF overlay."""
    cal = board_cad_calibration(project, root=root)
    if cal is None:
        return dict(available=False)
    return dict(
        available=True,
        source_name=cal['source_name'],
        source_sha256=cal['source_sha256'],
        columns=cal['columns'],
        rows=cal['rows'],
        origin_wcs=cal['origin_wcs'],
        meters_per_unit=cal['meters_per_unit'],
    )


def build_board_raw_overlay(
    project: dict,
    *,
    root: Path,
    export_mode: str = 'full_original',
    include_hidden: bool = True,
) -> dict:
    """Generate a full_original or vector_layers overlay directly calibrated to the open board project."""
    cal = board_cad_calibration(project, root=root)
    require(
        cal is not None,
        'CAD_SOURCE_DXF_MISSING',
        '当前画板项目未绑定本机可用的 DWG/DXF 源文件，请先在「CAD 中间处理」载入图纸后再导出',
    )
    dxf_path: Path = cal['dxf_path']
    evidence_path = dxf_path.parent.parent if (dxf_path.name == 'cad-export.dxf' and dxf_path.parent.name == 'cad') else dxf_path.parent
    inv_stub = dict(
        version='0.1',
        source=dict(file_name=cal['source_name'] or dxf_path.name, sha256=cal['source_sha256']),
        capture=dict(coverage='board_calibration'),
        layers=[],
        entities=[],
    )
    inv_bytes = compact_json(inv_stub)
    grid_cfg = dict(
        origin_wcs=cal['origin_wcs'],
        meters_per_unit=cal['meters_per_unit'],
        columns=cal['columns'],
        rows=cal['rows'],
        basis=cal['basis'],
        independent_check=cal['independent_check'],
    )
    wb_state = dict(
        format='CadWorkbench',
        version='0.1',
        id='board-' + str((project or {}).get('project_id') or 'project'),
        revision=0,
        mode='inventory',
        reviews={},
        inventory_b64=base64.b64encode(inv_bytes).decode('ascii'),
        mapping=dict(
            version='0.1',
            name=cal['source_name'] or 'board-dxf',
            inventory_sha256=_sha256(inv_bytes),
            grid=grid_cfg,
            rules=[],
        ),
        source_import=dict(
            source_name=cal['source_name'] or dxf_path.name,
            source_sha256=cal['source_sha256'],
            evidence_path=str(evidence_path),
        ),
    )
    return build_raw_overlay(
        wb_state,
        root=root,
        layers=None,
        include_hidden=include_hidden,
        from_source_dxf=True,
        clip_to_frame=True,
        export_mode=export_mode,
        calibration_override=grid_cfg,
    )
