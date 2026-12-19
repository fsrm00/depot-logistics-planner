"""Full-original indexed PNG rasterization and CadRawOverlay packet builder."""
from __future__ import annotations

import base64
from copy import deepcopy
import json
from pathlib import Path
import struct
from uuid import uuid4
import zlib

import numpy as np

from cad_core.dxf_extract import (
    _TRACK_RE,
    _affine_2d,
    _clip_path_fast,
    _dxf_layer_states,
    _extract_dxf_vector_layers,
    _extract_raw_paths,
    _layer_hue,
    _layer_rgb,
    _local_dxf_prims,
    _read_dxf_cached,
    _validate_calibration_grid,
    find_source_dxf,
    layer_color,
)
from core.domain_model import require
from core.drawing_schema import (
    EXPORT_MODES,
    RAW_OVERLAY_FORMAT,
    RAW_OVERLAY_VERSION,
    _finite_number,
    _valid_point2,
)

def _encode_indexed_png(canvas: np.ndarray, palette_rgb: list[tuple[int, int, int]]) -> bytes:
    """Encode a uint8 indexed array as a transparent PNG using stdlib struct + zlib."""
    img_h, img_w = canvas.shape

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack('>IIBBBBB', img_w, img_h, 8, 3, 0, 0, 0)
    plte = bytearray(256 * 3)
    trns = bytearray(256)
    trns[0] = 0
    for idx, (r, g, b) in enumerate(palette_rgb[:255], start=1):
        plte[idx * 3:idx * 3 + 3] = bytes((r & 0xFF, g & 0xFF, b & 0xFF))
        trns[idx] = 255
    raw_rows = np.hstack([np.zeros((img_h, 1), dtype=np.uint8), canvas]).tobytes()
    idat = zlib.compress(raw_rows, level=6)
    return (
        b'\x89PNG\r\n\x1a\n'
        + chunk(b'IHDR', ihdr)
        + chunk(b'PLTE', bytes(plte))
        + chunk(b'tRNS', bytes(trns))
        + chunk(b'IDAT', idat)
        + chunk(b'IEND', b'')
    )


def _rasterize_segments_to_png(
    segs_by_layer: dict[str, np.ndarray | list[np.ndarray]],
    *,
    ox: float,
    oy: float,
    scale: float,
    width: float,
    height: float,
    px_per_m: int,
    coords_already_meters: bool = False,
) -> tuple[bytes, int, set[str], int, int]:
    """Rasterize per-layer (N, 4) segments onto an indexed transparent PNG."""
    img_w = max(1, int(round(width * px_per_m)))
    img_h = max(1, int(round(height * px_per_m)))
    canvas = np.zeros((img_h, img_w), dtype=np.uint8)

    layer_names = sorted(segs_by_layer.keys())
    palette_rgb: list[tuple[int, int, int]] = []
    color_idx_by_layer: dict[str, int] = {}
    rgb_to_idx: dict[tuple[int, int, int], int] = {}

    for lay in layer_names:
        rgb = _layer_rgb(lay)
        if rgb in rgb_to_idx:
            color_idx_by_layer[lay] = rgb_to_idx[rgb]
        elif len(palette_rgb) < 255:
            palette_rgb.append(rgb)
            idx = len(palette_rgb)
            rgb_to_idx[rgb] = idx
            color_idx_by_layer[lay] = idx
        else:
            # Deterministic fallback slot if >255 distinct colors.
            color_idx_by_layer[lay] = (_layer_hue(lay) % 255) + 1

    drawn_layers: set[str] = set()
    total_drawn_segs = 0

    _SEG_CHUNK = 250_000
    for lay in layer_names:
        raw_entry = segs_by_layer[lay]
        chunk_list = raw_entry if isinstance(raw_entry, list) else [raw_entry]
        if not chunk_list:
            continue
        cidx = color_idx_by_layer[lay]
        bold = bool(_TRACK_RE.search(lay))
        for block in chunk_list:
            if block.size == 0:
                continue
            for seg_off in range(0, len(block), _SEG_CHUNK):
                segs = block[seg_off:seg_off + _SEG_CHUNK]
                if coords_already_meters:
                    x0 = segs[:, 0] * px_per_m
                    y0 = segs[:, 1] * px_per_m
                    x1 = segs[:, 2] * px_per_m
                    y1 = segs[:, 3] * px_per_m
                else:
                    x0 = (segs[:, 0] - ox) * scale * px_per_m
                    y0 = (oy - segs[:, 1]) * scale * px_per_m
                    x1 = (segs[:, 2] - ox) * scale * px_per_m
                    y1 = (oy - segs[:, 3]) * scale * px_per_m

                mask = (
                    (np.maximum(x0, x1) >= 0)
                    & (np.minimum(x0, x1) < img_w)
                    & (np.maximum(y0, y1) >= 0)
                    & (np.minimum(y0, y1) < img_h)
                )
                if not np.any(mask):
                    continue

                x0, y0, x1, y1 = x0[mask], y0[mask], x1[mask], y1[mask]
                drawn_layers.add(lay)
                total_drawn_segs += int(len(x0))

                dx = np.abs(x1 - x0)
                dy = np.abs(y1 - y0)
                steps = np.ceil(np.maximum(dx, dy)).astype(np.int32)
                short = steps <= 2
                if np.any(short):
                    sx0 = np.rint(x0[short]).astype(np.int32)
                    sy0 = np.rint(y0[short]).astype(np.int32)
                    sx1 = np.rint(x1[short]).astype(np.int32)
                    sy1 = np.rint(y1[short]).astype(np.int32)
                    ok0 = (sx0 >= 0) & (sx0 < img_w) & (sy0 >= 0) & (sy0 < img_h)
                    ok1 = (sx1 >= 0) & (sx1 < img_w) & (sy1 >= 0) & (sy1 < img_h)
                    canvas[sy0[ok0], sx0[ok0]] = cidx
                    canvas[sy1[ok1], sx1[ok1]] = cidx
                    if bold:
                        canvas[np.minimum(sy0[ok0] + 1, img_h - 1), sx0[ok0]] = cidx
                        canvas[np.minimum(sy1[ok1] + 1, img_h - 1), sx1[ok1]] = cidx

                long_m = ~short
                if np.any(long_m):
                    lx0, ly0, lx1, ly1, lsteps = x0[long_m], y0[long_m], x1[long_m], y1[long_m], steps[long_m]
                    counts = lsteps + 1
                    n = len(counts)
                    start = 0
                    while start < n:
                        end = start
                        acc = 0
                        while end < n and acc < 500_000:
                            acc += int(counts[end])
                            end += 1
                        c_sub = counts[start:end]
                        idx_rep = np.repeat(np.arange(start, end), c_sub)
                        offsets = np.cumsum(c_sub) - c_sub
                        local_i = np.arange(acc) - np.repeat(offsets, c_sub)
                        denom = np.repeat(lsteps[start:end], c_sub)
                        t = local_i / denom
                        px = np.rint(lx0[idx_rep] + (lx1[idx_rep] - lx0[idx_rep]) * t).astype(np.int32)
                        py = np.rint(ly0[idx_rep] + (ly1[idx_rep] - ly0[idx_rep]) * t).astype(np.int32)
                        ok = (px >= 0) & (px < img_w) & (py >= 0) & (py < img_h)
                        px_ok = px[ok]
                        py_ok = py[ok]
                        canvas[py_ok, px_ok] = cidx
                        if bold:
                            canvas[np.minimum(py_ok + 1, img_h - 1), px_ok] = cidx
                            canvas[py_ok, np.minimum(px_ok + 1, img_w - 1)] = cidx
                        start = end

    png_bytes = _encode_indexed_png(canvas, palette_rgb)
    return png_bytes, total_drawn_segs, drawn_layers, img_w, img_h


def _build_full_original_overlay(
    workbench_state: dict,
    *,
    root: Path | None,
    selected_layer_set: set[str] | None,
    include_hidden: bool,
    from_source_dxf: bool,
    calibration_override: dict | None = None,
) -> dict:
    """Render 100% of all unsimplified entities/blocks/hatches into a transparent calibrated PNG + crisp text points."""
    mode = workbench_state.get('mode')
    segs_list_by_layer: dict[str, list[np.ndarray]] = {}
    pt_buckets: dict[str, dict] = {}
    skipped_hidden = 0
    skipped_outside = 0
    total_input_entities = 0
    coords_already_meters = False

    def get_pt_bucket(layer_name: str) -> dict:
        bucket = pt_buckets.get(layer_name)
        if bucket is None:
            bucket = dict(
                id='raw:' + layer_name,
                name=layer_name,
                source_layer=layer_name,
                color=layer_color(layer_name),
                paths=[],
                points=[],
            )
            pt_buckets[layer_name] = bucket
        return bucket

    if mode == 'inventory':
        raw = base64.b64decode(workbench_state['inventory_b64'], validate=True)
        inventory = json.loads(raw.decode('utf-8-sig'))
        mapping = workbench_state['mapping']
        active_grid = calibration_override if isinstance(calibration_override, dict) else mapping.get('grid')
        ox, oy, scale, width, height = _validate_calibration_grid(active_grid)
        px_per_m = min(20, max(12, int(6400 // max(width, height, 1))))
        tol = max(1.0, 0.8 / (scale * px_per_m))
        source_info = deepcopy(inventory.get('source') or {})
        capture_info = deepcopy(inventory.get('capture') or {})
        calibration = dict(
            origin_wcs=[ox, oy],
            meters_per_unit=scale,
            basis=str((active_grid or {}).get('basis') or (mapping.get('grid') or {}).get('basis') or ''),
            independent_check=deepcopy(
                (active_grid or {}).get('independent_check') or (mapping.get('grid') or {}).get('independent_check') or {}
            ),
        )
        frame = dict(unit='m', x_axis='right', y_axis='down', extent_m=[width, height])

        dxf_path = find_source_dxf(workbench_state, root=root, inventory=inventory) if from_source_dxf else None
        if from_source_dxf:
            require(
                dxf_path is not None,
                'CAD_SOURCE_DXF_MISSING',
                '未找到原始 DXF 文件，无法从原图展开全部图块与图层',
            )

        if dxf_path is not None:
            doc = _read_dxf_cached(dxf_path)
            visible_layers, frozen_layers = _dxf_layer_states(doc)
            block_seg_cache: dict[str, tuple[dict[str, tuple[np.ndarray, np.ndarray]], list]] = {}

            def get_block_segs(name: str, stack: tuple[str, ...] = ()) -> tuple[dict[str, tuple[np.ndarray, np.ndarray]], list]:
                key = name.casefold()
                if key in stack or len(stack) >= 12:
                    return {}, []
                if key in block_seg_cache:
                    return block_seg_cache[key]
                blk = doc.blocks.get(name)
                if blk is None or blk.block.is_xref or blk.block.is_xref_overlay:
                    block_seg_cache[key] = ({}, [])
                    return {}, []
                by_lay_vis: dict[str, list[np.ndarray]] = {}
                by_lay_hid: dict[str, list[np.ndarray]] = {}
                pts_list: list = []
                nstack = (*stack, key)
                for child in blk:
                    if child.dxftype() == 'INSERT':
                        clayer = str(child.dxf.layer or '0')
                        cvis = not bool(child.dxf.get('invisible', 0))
                        if not include_hidden and (not cvis or clayer in frozen_layers):
                            continue
                        sub_segs, sub_pts = get_block_segs(child.dxf.name, nstack)
                        inserts = list(child.multi_insert()) if child.mcount > 1 else [child]
                        for ins in inserts:
                            A, b = _affine_2d(ins.matrix44())
                            for slay, (vis_arr, hid_arr) in sub_segs.items():
                                lay = clayer if slay == '0' else slay
                                if vis_arr.size:
                                    p0 = vis_arr[:, 0:2] @ A + b
                                    p1 = vis_arr[:, 2:4] @ A + b
                                    target = by_lay_vis if cvis else by_lay_hid
                                    target.setdefault(lay, []).append(np.hstack([p0, p1]))
                                if hid_arr.size and include_hidden:
                                    p0 = hid_arr[:, 0:2] @ A + b
                                    p1 = hid_arr[:, 2:4] @ A + b
                                    by_lay_hid.setdefault(lay, []).append(np.hstack([p0, p1]))
                            for slay, px, py, txt, vis in sub_pts:
                                lay = clayer if slay == '0' else slay
                                tp = np.asarray([px, py], dtype=np.float64) @ A + b
                                pts_list.append((lay, float(tp[0]), float(tp[1]), txt, vis and cvis))
                            for attr in ins.attribs:
                                for item in _local_dxf_prims(attr, tol, include_hatch=False):
                                    lay = clayer if item[1] == '0' else item[1]
                                    pts_list.append((lay, item[2][0], item[2][1], item[3], item[4] and cvis))
                    else:
                        for item in _local_dxf_prims(child, tol, include_hatch=True):
                            if item[0] == 'path':
                                arr = np.asarray(item[2], dtype=np.float64)
                                segs = np.hstack([arr[:-1], arr[1:]])
                                (by_lay_vis if item[3] else by_lay_hid).setdefault(item[1], []).append(segs)
                            else:
                                pts_list.append((item[1], item[2][0], item[2][1], item[3], item[4]))

                merged: dict[str, tuple[np.ndarray, np.ndarray]] = {}
                empty = np.empty((0, 4), dtype=np.float64)
                for lay in set(by_lay_vis) | set(by_lay_hid):
                    va = np.vstack(by_lay_vis[lay]) if lay in by_lay_vis else empty
                    ha = np.vstack(by_lay_hid[lay]) if lay in by_lay_hid else empty
                    merged[lay] = (va, ha)
                block_seg_cache[key] = (merged, pts_list)
                return merged, pts_list

            def emit_pt(lay: str, eid: str, origin: str, wx: float, wy: float, txt: str | None):
                mx = round((wx - ox) * scale, 4)
                my = round((oy - wy) * scale, 4)
                if not (0 <= mx <= width and 0 <= my <= height):
                    nonlocal skipped_outside
                    skipped_outside += 1
                    return
                entry = dict(id=eid, source_ref=origin, at=[mx, my])
                if isinstance(txt, str) and txt.strip():
                    entry['text'] = txt.strip()[:200]
                get_pt_bucket(lay)['points'].append(entry)

            coords_already_meters = True
            pad_m = 1.0 / max(px_per_m, 1)

            def emit_wcs_segs(lay: str, p0: np.ndarray, p1: np.ndarray) -> None:
                x0 = (p0[:, 0] - ox) * scale
                y0 = (oy - p0[:, 1]) * scale
                x1 = (p1[:, 0] - ox) * scale
                y1 = (oy - p1[:, 1]) * scale
                mask = (
                    (np.maximum(x0, x1) >= -pad_m)
                    & (np.minimum(x0, x1) <= width + pad_m)
                    & (np.maximum(y0, y1) >= -pad_m)
                    & (np.minimum(y0, y1) <= height + pad_m)
                )
                if np.any(mask):
                    segs_list_by_layer.setdefault(lay, []).append(
                        np.column_stack((x0[mask], y0[mask], x1[mask], y1[mask])).astype(np.float32)
                    )

            seq = 0
            for e in doc.modelspace():
                total_input_entities += 1
                kind = e.dxftype()
                elayer = str(e.dxf.layer or '0')
                handle = str(e.dxf.get('handle', '') or '')
                evis = not bool(e.dxf.get('invisible', 0))
                if kind == 'INSERT':
                    if not include_hidden and (not evis or elayer in frozen_layers):
                        skipped_hidden += 1
                        continue
                    sub_segs, sub_pts = get_block_segs(e.dxf.name)
                    inserts = list(e.multi_insert()) if e.mcount > 1 else [e]
                    for ins_idx, ins in enumerate(inserts):
                        A, b = _affine_2d(ins.matrix44())
                        inst_tag = f'{handle}[{ins_idx}]' if len(inserts) > 1 else handle
                        for slay, (vis_arr, hid_arr) in sub_segs.items():
                            lay = elayer if slay == '0' else slay
                            if selected_layer_set is not None and lay not in selected_layer_set:
                                continue
                            if not include_hidden and lay not in visible_layers:
                                skipped_hidden += 1
                                continue
                            if evis and vis_arr.size:
                                p0 = vis_arr[:, 0:2] @ A + b
                                p1 = vis_arr[:, 2:4] @ A + b
                                emit_wcs_segs(lay, p0, p1)
                            if include_hidden and hid_arr.size:
                                p0 = hid_arr[:, 0:2] @ A + b
                                p1 = hid_arr[:, 2:4] @ A + b
                                emit_wcs_segs(lay, p0, p1)
                        for slay, px, py, txt, vis in sub_pts:
                            lay = elayer if slay == '0' else slay
                            if selected_layer_set is not None and lay not in selected_layer_set:
                                continue
                            if not include_hidden and (not vis or not evis or lay not in visible_layers):
                                skipped_hidden += 1
                                continue
                            seq += 1
                            tp = np.asarray([px, py], dtype=np.float64) @ A + b
                            emit_pt(lay, f'dxf-{handle}-{seq}', f'DWG {lay} #{inst_tag}', float(tp[0]), float(tp[1]), txt)
                        for attr in ins.attribs:
                            for item in _local_dxf_prims(attr, tol, include_hatch=False):
                                lay = elayer if item[1] == '0' else item[1]
                                if selected_layer_set is not None and lay not in selected_layer_set:
                                    continue
                                if not include_hidden and (not item[4] or not evis or lay not in visible_layers):
                                    skipped_hidden += 1
                                    continue
                                seq += 1
                                ahandle = str(attr.dxf.get('handle', handle) or handle)
                                emit_pt(lay, f'dxf-{ahandle}-{seq}', f'DWG {lay} #{inst_tag}/{ahandle}', item[2][0], item[2][1], item[3])
                else:
                    if selected_layer_set is not None and elayer not in selected_layer_set:
                        continue
                    if not include_hidden and (not evis or elayer not in visible_layers):
                        skipped_hidden += 1
                        continue
                    for item in _local_dxf_prims(e, tol, include_hatch=True):
                        if item[0] == 'path':
                            arr = np.asarray(item[2], dtype=np.float64)
                            emit_wcs_segs(elayer, arr[:-1], arr[1:])
                        else:
                            seq += 1
                            emit_pt(elayer, f'dxf-{handle}-{seq}', f'DWG {elayer} #{handle}', item[2][0], item[2][1], item[3])
            block_seg_cache.clear()
            capture_info = dict(
                space='Model',
                coverage='full_original_dxf',
                cad_version=doc.dxfversion,
                insunits_raw=doc.units,
                curve_flattening_source_units=tol,
            )
        else:
            layer_info = {
                str(item.get('name')): item
                for item in (inventory.get('layers') or [])
                if isinstance(item, dict) and item.get('name') is not None
            }
            for entity in inventory.get('entities') or []:
                total_input_entities += 1
                layer_name = str(entity.get('layer') or '0')
                if selected_layer_set is not None and layer_name not in selected_layer_set:
                    continue
                if not include_hidden:
                    lrec = layer_info.get(layer_name, {})
                    if entity.get('visible') is False or lrec.get('on') is False or lrec.get('frozen') is True:
                        skipped_hidden += 1
                        continue
                geom = entity.get('geometry')
                if not isinstance(geom, dict):
                    continue
                eid = str(entity.get('id') or '')
                handle = str(entity.get('handle') or eid)
                inst_path = list(entity.get('instance_path') or [])
                orig_layer = str(entity.get('original_layer') or layer_name)
                origin = 'DWG ' + orig_layer + ' #' + '/'.join([*inst_path, handle])
                if geom.get('type') == 'point':
                    at = geom.get('at')
                    if not _valid_point2(at):
                        continue
                    mx = round((float(at[0]) - ox) * scale, 4)
                    my = round((oy - float(at[1])) * scale, 4)
                    if not (0 <= mx <= width and 0 <= my <= height):
                        skipped_outside += 1
                        continue
                    pt_entry = dict(id=eid, source_ref=origin, at=[mx, my])
                    text = entity.get('text')
                    if isinstance(text, str) and text.strip():
                        pt_entry['text'] = text.strip()[:200]
                    get_pt_bucket(layer_name)['points'].append(pt_entry)
                else:
                    for raw_path in _extract_raw_paths(geom):
                        pts = [p for p in raw_path if _valid_point2(p)]
                        if len(pts) < 2:
                            continue
                        arr = np.asarray(pts, dtype=np.float64)
                        segs_list_by_layer.setdefault(layer_name, []).append(np.hstack([arr[:-1], arr[1:]]))
    else:
        coords_already_meters = True
        standard = workbench_state['standard']
        frame_obj = standard.get('frame') or {}
        extent = frame_obj.get('extent_m') or []
        require(
            len(extent) == 2 and _finite_number(extent[0]) and _finite_number(extent[1])
            and 0 < extent[0] <= 500 and 0 < extent[1] <= 500,
            'CAD_CALIBRATION_INVALID',
            '标准图形图幅尺寸无效',
        )
        width, height = float(extent[0]), float(extent[1])
        ox, oy, scale = 0.0, height, 1.0
        px_per_m = min(20, max(12, int(6400 // max(width, height, 1))))
        source_info = deepcopy(standard.get('source') or {})
        capture_info = dict(coverage='standard')
        calibration = deepcopy(standard.get('calibration') or {})
        frame = dict(unit='m', x_axis='right', y_axis='down', extent_m=[width, height])

        for feature in standard.get('features') or []:
            total_input_entities += 1
            src = feature.get('source_ref') or {}
            layer_name = str(src.get('effective_layer') or src.get('layer') or '0')
            if selected_layer_set is not None and layer_name not in selected_layer_set:
                continue
            geom = feature.get('geometry')
            if not isinstance(geom, dict):
                continue
            fid = str(feature.get('id') or '')
            handle = str(src.get('handle') or fid)
            inst_path = list(src.get('instance_path') or [])
            orig_layer = str(src.get('layer') or layer_name)
            origin = 'DWG ' + orig_layer + ' #' + '/'.join([*inst_path, handle])
            if geom.get('type') == 'point':
                at = geom.get('at')
                if not _valid_point2(at):
                    continue
                mx, my = round(float(at[0]), 4), round(float(at[1]), 4)
                if not (0 <= mx <= width and 0 <= my <= height):
                    skipped_outside += 1
                    continue
                pt_entry = dict(id=fid, source_ref=origin, at=[mx, my])
                text = feature.get('name')
                if isinstance(text, str) and text.strip():
                    pt_entry['text'] = text.strip()[:200]
                get_pt_bucket(layer_name)['points'].append(pt_entry)
            else:
                for raw_path in _extract_raw_paths(geom):
                    pts = [p for p in raw_path if _valid_point2(p)]
                    if len(pts) < 2:
                        continue
                    arr = np.asarray(pts, dtype=np.float64)
                    segs_list_by_layer.setdefault(layer_name, []).append(np.hstack([arr[:-1], arr[1:]]))

    segs_by_layer = {lay: chunks for lay, chunks in segs_list_by_layer.items() if chunks}
    png_bytes, total_drawn_segs, drawn_layers, img_w, img_h = _rasterize_segments_to_png(
        segs_by_layer,
        ox=ox,
        oy=oy,
        scale=scale,
        width=width,
        height=height,
        px_per_m=px_per_m,
        coords_already_meters=coords_already_meters,
    )
    segs_list_by_layer.clear()
    segs_by_layer.clear()

    fitting_layers = [layer for layer in pt_buckets.values() if layer['points']]
    fitting_layers.sort(key=lambda item: (-len(item['points']), item['name']))
    total_points = sum(len(item['points']) for item in fitting_layers)
    total_texts = sum(1 for item in fitting_layers for pt in item['points'] if pt.get('text'))

    require(
        total_drawn_segs > 0 or total_points > 0,
        'CAD_RAW_OVERLAY_EMPTY',
        '当前标定范围与所选图层内没有可导出的几何图元；请检查比例、原点或是否包含隐藏图层',
    )

    overlay_id = uuid4().hex
    source_name = str(
        (workbench_state.get('source_import') or {}).get('source_name')
        or source_info.get('file_name')
        or workbench_state.get('name')
        or 'DWG'
    )
    all_layers = drawn_layers | set(pt_buckets.keys())
    stats = dict(
        layer_count=len(all_layers),
        rendered_layers=len(drawn_layers),
        rendered_segments=total_drawn_segs,
        path_count=total_drawn_segs,
        point_count=total_points,
        text_count=total_texts,
        pixel_size=[img_w, img_h],
        px_per_m=px_per_m,
        png_bytes=len(png_bytes),
        total_input_entities=total_input_entities,
        skipped_outside=skipped_outside,
        skipped_hidden=skipped_hidden,
        skipped_no_geom=0,
    )
    image_overlay = dict(
        mime='image/png',
        data_url='data:image/png;base64,' + base64.b64encode(png_bytes).decode('ascii'),
        bounds_m=[0.0, 0.0, width, height],
        pixel_size=[img_w, img_h],
        px_per_m=px_per_m,
        rendered_segments=total_drawn_segs,
        rendered_layers=len(drawn_layers),
    )
    overlay_meta = dict(
        kind='full_original',
        overlay_id=overlay_id,
        source_name=source_name,
        source_sha256=source_info.get('sha256'),
        workspace_id=workbench_state.get('id'),
        revision=workbench_state.get('revision'),
        coverage=capture_info.get('coverage'),
        from_source_dxf=bool(from_source_dxf),
        include_hidden=bool(include_hidden),
        selected_source_layers=sorted(selected_layer_set) if selected_layer_set is not None else None,
        frame=deepcopy(frame),
        calibration=deepcopy(calibration),
        stats=deepcopy(stats),
    )
    drawing_geometry = dict(
        version='1',
        kind='full_original',
        overlay_id=overlay_id,
        source_name=source_name,
        walls=[],
        aisle_edges=[],
        routes=[],
        column_candidates=[],
        labels=[],
        fitting_layers=fitting_layers,
        image_overlay=image_overlay,
        overlay_meta=overlay_meta,
    )
    return dict(
        format=RAW_OVERLAY_FORMAT,
        version=RAW_OVERLAY_VERSION,
        mode='full_original',
        overlay_id=overlay_id,
        source=source_info,
        source_name=source_name,
        workspace_id=workbench_state.get('id'),
        revision=workbench_state.get('revision'),
        frame=frame,
        calibration=calibration,
        capture=capture_info,
        stats=stats,
        drawing_geometry=drawing_geometry,
    )


def build_raw_overlay(
    workbench_state: dict,
    *,
    root: Path | None = None,
    layers: list[str] | None = None,
    include_hidden: bool = False,
    from_source_dxf: bool = False,
    clip_to_frame: bool = True,
    export_mode: str = 'vector_layers',
    calibration_override: dict | None = None,
) -> dict:
    """Export intact raw DWG/DXF layers using current calibration without rule filtering or merging."""
    require(isinstance(workbench_state, dict), 'CAD_RAW_OVERLAY_INVALID', '请先载入图纸或中间处理项目')
    mode = workbench_state.get('mode')
    require(mode in ('inventory', 'standard'), 'CAD_RAW_OVERLAY_INVALID', '不支持的工作台模式')
    require(export_mode in EXPORT_MODES, 'CAD_RAW_OVERLAY_INVALID', f'不支持的导出模式：{export_mode}')

    selected_layer_set: set[str] | None = None
    if layers is not None:
        require(
            isinstance(layers, list) and all(isinstance(n, str) and n for n in layers),
            'CAD_LAYER_SELECTION',
            '指定的导出图层名称无效',
        )
        selected_layer_set = set(layers) if layers else None

    if export_mode == 'full_original':
        return _build_full_original_overlay(
            workbench_state,
            root=root,
            selected_layer_set=selected_layer_set,
            include_hidden=include_hidden,
            from_source_dxf=from_source_dxf,
            calibration_override=calibration_override,
        )

    from shapely.geometry import box

    buckets: dict[str, dict] = {}
    skipped_outside = 0
    skipped_hidden = 0
    skipped_no_geom = 0
    total_input_entities = 0

    def get_bucket(layer_name: str) -> dict:
        bucket = buckets.get(layer_name)
        if bucket is None:
            bucket = dict(
                id='raw:' + layer_name,
                name=layer_name,
                source_layer=layer_name,
                color=layer_color(layer_name),
                paths=[],
                points=[],
            )
            buckets[layer_name] = bucket
        return bucket

    if mode == 'inventory':
        raw = base64.b64decode(workbench_state['inventory_b64'], validate=True)
        inventory = json.loads(raw.decode('utf-8-sig'))
        mapping = workbench_state['mapping']
        active_grid = calibration_override if isinstance(calibration_override, dict) else mapping.get('grid')
        ox, oy, scale, width, height = _validate_calibration_grid(active_grid)
        viewport = box(0, 0, width, height)
        source_info = deepcopy(inventory.get('source') or {})
        capture_info = deepcopy(inventory.get('capture') or {})
        calibration = dict(
            origin_wcs=[ox, oy],
            meters_per_unit=scale,
            basis=str((active_grid or {}).get('basis') or (mapping.get('grid') or {}).get('basis') or ''),
            independent_check=deepcopy(
                (active_grid or {}).get('independent_check') or (mapping.get('grid') or {}).get('independent_check') or {}
            ),
        )
        frame = dict(unit='m', x_axis='right', y_axis='down', extent_m=[width, height])

        if from_source_dxf:
            dxf_path = find_source_dxf(workbench_state, root=root, inventory=inventory)
            require(
                dxf_path is not None,
                'CAD_SOURCE_DXF_MISSING',
                '未找到原始 DXF 文件，无法从原图读取历史筛选范围外的图层',
            )
            buckets, dxf_counts, capture_info = _extract_dxf_vector_layers(
                dxf_path,
                ox=ox,
                oy=oy,
                scale=scale,
                width=width,
                height=height,
                selected_layer_set=selected_layer_set,
                include_hidden=include_hidden,
                clip_to_frame=clip_to_frame,
            )
            total_input_entities = dxf_counts['total_input_entities']
            skipped_outside = dxf_counts['skipped_outside']
            skipped_hidden = dxf_counts['skipped_hidden']
            skipped_no_geom = dxf_counts['skipped_no_geom']
        else:
            layer_info = {
                str(item.get('name')): item
                for item in (inventory.get('layers') or [])
                if isinstance(item, dict) and item.get('name') is not None
            }

            def to_m(pt):
                return [round((float(pt[0]) - ox) * scale, 4), round((oy - float(pt[1])) * scale, 4)]

            for entity in inventory.get('entities') or []:
                total_input_entities += 1
                layer_name = str(entity.get('layer') or '0')
                if selected_layer_set is not None and layer_name not in selected_layer_set:
                    continue
                if not include_hidden:
                    lrec = layer_info.get(layer_name, {})
                    if entity.get('visible') is False or lrec.get('on') is False or lrec.get('frozen') is True:
                        skipped_hidden += 1
                        continue
                geom = entity.get('geometry')
                if not isinstance(geom, dict):
                    skipped_no_geom += 1
                    continue
                eid = str(entity.get('id') or '')
                handle = str(entity.get('handle') or eid)
                inst_path = list(entity.get('instance_path') or [])
                orig_layer = str(entity.get('original_layer') or layer_name)
                origin = 'DWG ' + orig_layer + ' #' + '/'.join([*inst_path, handle])
                bucket = get_bucket(layer_name)

                if geom.get('type') == 'point':
                    at = geom.get('at')
                    if not _valid_point2(at):
                        skipped_no_geom += 1
                        continue
                    mx, my = to_m(at)
                    if clip_to_frame and not (0 <= mx <= width and 0 <= my <= height):
                        skipped_outside += 1
                        continue
                    pt_entry = dict(id=eid, source_ref=origin, at=[mx, my])
                    text = entity.get('text')
                    if isinstance(text, str) and text.strip():
                        pt_entry['text'] = text.strip()[:200]
                    bucket['points'].append(pt_entry)
                    continue

                raw_paths = _extract_raw_paths(geom)
                if not raw_paths:
                    skipped_no_geom += 1
                    continue
                part_idx = 0
                for raw_path in raw_paths:
                    valid_pts = [to_m(p) for p in raw_path if _valid_point2(p)]
                    if len(valid_pts) < 2:
                        continue
                    if clip_to_frame:
                        parts = _clip_path_fast(valid_pts, width, height, viewport)
                        if not parts:
                            skipped_outside += 1
                            continue
                    else:
                        parts = [valid_pts]
                    for coords in parts:
                        entry = dict(id=eid, source_ref=origin, points=coords)
                        if part_idx > 0 or len(parts) > 1:
                            entry['part'] = part_idx
                        bucket['paths'].append(entry)
                        part_idx += 1
    else:
        standard = workbench_state['standard']
        frame_obj = standard.get('frame') or {}
        extent = frame_obj.get('extent_m') or []
        require(
            len(extent) == 2 and _finite_number(extent[0]) and _finite_number(extent[1])
            and 0 < extent[0] <= 500 and 0 < extent[1] <= 500,
            'CAD_CALIBRATION_INVALID',
            '标准图形图幅尺寸无效',
        )
        width, height = float(extent[0]), float(extent[1])
        viewport = box(0, 0, width, height)
        source_info = deepcopy(standard.get('source') or {})
        capture_info = dict(coverage='standard')
        calibration = deepcopy(standard.get('calibration') or {})
        frame = dict(unit='m', x_axis='right', y_axis='down', extent_m=[width, height])

        for feature in standard.get('features') or []:
            total_input_entities += 1
            src = feature.get('source_ref') or {}
            layer_name = str(src.get('effective_layer') or src.get('layer') or '0')
            if selected_layer_set is not None and layer_name not in selected_layer_set:
                continue
            geom = feature.get('geometry')
            if not isinstance(geom, dict):
                skipped_no_geom += 1
                continue
            fid = str(feature.get('id') or '')
            handle = str(src.get('handle') or fid)
            inst_path = list(src.get('instance_path') or [])
            orig_layer = str(src.get('layer') or layer_name)
            origin = 'DWG ' + orig_layer + ' #' + '/'.join([*inst_path, handle])
            bucket = get_bucket(layer_name)

            if geom.get('type') == 'point':
                at = geom.get('at')
                if not _valid_point2(at):
                    skipped_no_geom += 1
                    continue
                mx, my = round(float(at[0]), 4), round(float(at[1]), 4)
                if clip_to_frame and not (0 <= mx <= width and 0 <= my <= height):
                    skipped_outside += 1
                    continue
                pt_entry = dict(id=fid, source_ref=origin, at=[mx, my])
                text = feature.get('name')
                if isinstance(text, str) and text.strip():
                    pt_entry['text'] = text.strip()[:200]
                bucket['points'].append(pt_entry)
                continue

            raw_paths = _extract_raw_paths(geom)
            if not raw_paths:
                skipped_no_geom += 1
                continue
            part_idx = 0
            for raw_path in raw_paths:
                valid_pts = [[round(float(p[0]), 4), round(float(p[1]), 4)] for p in raw_path if _valid_point2(p)]
                if len(valid_pts) < 2:
                    continue
                if clip_to_frame:
                    parts = _clip_path_fast(valid_pts, width, height, viewport)
                    if not parts:
                        skipped_outside += 1
                        continue
                else:
                    parts = [valid_pts]
                for coords in parts:
                    entry = dict(id=fid, source_ref=origin, points=coords)
                    if part_idx > 0 or len(parts) > 1:
                        entry['part'] = part_idx
                    bucket['paths'].append(entry)
                    part_idx += 1

    fitting_layers = [
        layer
        for layer in buckets.values()
        if layer['paths'] or layer['points']
    ]
    fitting_layers.sort(key=lambda item: (-(len(item['paths']) + len(item['points'])), item['name']))

    total_paths = sum(len(item['paths']) for item in fitting_layers)
    total_points = sum(len(item['points']) for item in fitting_layers)
    total_texts = sum(1 for item in fitting_layers for pt in item['points'] if pt.get('text'))

    require(
        total_paths > 0 or total_points > 0,
        'CAD_RAW_OVERLAY_EMPTY',
        '当前标定范围与所选图层内没有可导出的几何图元；请检查比例、原点或是否包含隐藏图层',
    )

    overlay_id = uuid4().hex
    source_name = str(
        (workbench_state.get('source_import') or {}).get('source_name')
        or source_info.get('file_name')
        or workbench_state.get('name')
        or 'DWG'
    )
    stats = dict(
        layer_count=len(fitting_layers),
        path_count=total_paths,
        point_count=total_points,
        text_count=total_texts,
        total_input_entities=total_input_entities,
        skipped_outside=skipped_outside,
        skipped_hidden=skipped_hidden,
        skipped_no_geom=skipped_no_geom,
    )
    overlay_meta = dict(
        kind='raw_dwg',
        overlay_id=overlay_id,
        source_name=source_name,
        source_sha256=source_info.get('sha256'),
        workspace_id=workbench_state.get('id'),
        revision=workbench_state.get('revision'),
        coverage=capture_info.get('coverage'),
        from_source_dxf=bool(from_source_dxf),
        include_hidden=bool(include_hidden),
        selected_source_layers=sorted(selected_layer_set) if selected_layer_set is not None else None,
        frame=deepcopy(frame),
        calibration=deepcopy(calibration),
        stats=deepcopy(stats),
    )
    drawing_geometry = dict(
        version='1',
        kind='raw_dwg',
        overlay_id=overlay_id,
        source_name=source_name,
        walls=[],
        aisle_edges=[],
        routes=[],
        column_candidates=[],
        labels=[],
        fitting_layers=fitting_layers,
        overlay_meta=overlay_meta,
    )
    return dict(
        format=RAW_OVERLAY_FORMAT,
        version=RAW_OVERLAY_VERSION,
        mode='vector_layers',
        overlay_id=overlay_id,
        source=source_info,
        source_name=source_name,
        workspace_id=workbench_state.get('id'),
        revision=workbench_state.get('revision'),
        frame=frame,
        calibration=calibration,
        capture=capture_info,
        stats=stats,
        drawing_geometry=drawing_geometry,
    )
