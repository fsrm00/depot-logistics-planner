"""Read-only DXF source discovery, layer color hashing, and vector primitive extraction."""
from __future__ import annotations

import base64
from collections import Counter
import colorsys
import json
from pathlib import Path
import re

import numpy as np

from core.domain_model import require
from core.drawing_schema import (
    _finite_number,
    _sha256,
    _valid_point2,
)

_TRACK_RE = re.compile(r'股道|轨道|走行轨|接触轨|检修坑|检查坑|集水坑|移车台|地沟')
_WALL_RE = re.compile(r'wall|墙|column|柱|door|window|门|窗', re.IGNORECASE)
_PASSAGE_RE = re.compile(r'通道|道路|aisle|road', re.IGNORECASE)
_EQUIP_RE = re.compile(r'设备|装备|工装|电源|静调|起重|天车|洗水池|检修平台|架车|转向架|风机|机床|试验台')

_DXF_BY_SHA_CACHE: dict[tuple[str, str], Path | None] = {}
_LAST_DXF_DOC: tuple[tuple[str, int, int], object] | None = None


def _read_dxf_cached(dxf_path: Path):
    """Read and cache the most recently parsed ezdxf Drawing (read-only traversal)."""
    global _LAST_DXF_DOC
    import ezdxf

    resolved = Path(dxf_path).resolve()
    stat = resolved.stat()
    key = (str(resolved), stat.st_mtime_ns, stat.st_size)
    if _LAST_DXF_DOC is not None and _LAST_DXF_DOC[0] == key:
        return _LAST_DXF_DOC[1]
    doc = ezdxf.readfile(resolved)
    _LAST_DXF_DOC = (key, doc)
    return doc


def _layer_hue(name: str) -> int:
    value = 0
    for ch in str(name or ''):
        value = (value * 31 + ord(ch)) & 0xFFFFFFFF
        if value >= 0x80000000:
            value -= 0x100000000
    return abs(value) % 360


def layer_color(name: str) -> str:
    """Return a deterministic HSL color matching ui/cad-layers.js hue hashing."""
    return f'hsl({_layer_hue(name)} 52% 38%)'


def _layer_rgb(name: str) -> tuple[int, int, int]:
    if _TRACK_RE.search(name):
        return (14, 90, 138)
    if _WALL_RE.search(name):
        return (36, 50, 62)
    if _PASSAGE_RE.search(name):
        return (170, 84, 22)
    if _EQUIP_RE.search(name):
        return (96, 46, 138)
    hue = _layer_hue(name) / 360.0
    r, g, b = colorsys.hls_to_rgb(hue, 0.38, 0.56)
    return (int(round(r * 255)), int(round(g * 255)), int(round(b * 255)))



def _workbench_source_sha(workbench_state: dict, inventory: dict | None = None) -> str | None:
    si = workbench_state.get('source_import') or {}
    if isinstance(si.get('source_sha256'), str) and si['source_sha256']:
        return si['source_sha256']
    if isinstance(inventory, dict):
        sha = (inventory.get('source') or {}).get('sha256')
        if isinstance(sha, str) and sha:
            return sha
    if workbench_state.get('mode') == 'standard':
        sha = ((workbench_state.get('standard') or {}).get('source') or {}).get('sha256')
        if isinstance(sha, str) and sha:
            return sha
    return None


def find_source_dxf(
    workbench_state: dict | None,
    root: Path | None = None,
    inventory: dict | None = None,
) -> Path | None:
    """Locate retained DXF file under source_import.evidence_path or runtime/cad_sources by SHA-256."""
    if not isinstance(workbench_state, dict):
        return None
    source_import = workbench_state.get('source_import')
    if isinstance(source_import, dict):
        ev = source_import.get('evidence_path')
        if isinstance(ev, str) and ev.strip():
            evidence_dir = Path(ev)
            if evidence_dir.is_dir():
                exported = evidence_dir / 'cad' / 'cad-export.dxf'
                if exported.is_file():
                    return exported
                source_name = source_import.get('source_name')
                if isinstance(source_name, str) and source_name.lower().endswith('.dxf'):
                    direct = evidence_dir / source_name
                    if direct.is_file():
                        return direct

    if root is None:
        return None
    source_sha = _workbench_source_sha(workbench_state, inventory)
    if not isinstance(source_sha, str) or len(source_sha) != 64 or len(set(source_sha)) <= 4:
        return None

    cache_key = (str(Path(root).resolve()), source_sha)
    if cache_key in _DXF_BY_SHA_CACHE:
        cached = _DXF_BY_SHA_CACHE[cache_key]
        if cached is None or cached.is_file():
            return cached

    cad_sources = Path(root).resolve() / 'runtime' / 'cad_sources'
    found: Path | None = None
    if cad_sources.is_dir():
        for entry in sorted(cad_sources.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if not entry.is_dir():
                continue
            dxf_cand = entry / 'cad' / 'cad-export.dxf'
            if not dxf_cand.is_file():
                dxf_cand = next((p for p in entry.iterdir() if p.is_file() and p.suffix.lower() == '.dxf'), None)
            if dxf_cand is None or not dxf_cand.is_file():
                continue
            inv_file = entry / '实体清单.json'
            if inv_file.is_file():
                try:
                    inv_doc = json.loads(inv_file.read_text(encoding='utf-8-sig'))
                    if (inv_doc.get('source') or {}).get('sha256') == source_sha:
                        found = dxf_cand
                        break
                except (OSError, ValueError):
                    pass
            for raw_file in entry.iterdir():
                if raw_file.is_file() and raw_file.suffix.lower() in ('.dwg', '.dxf'):
                    try:
                        if _sha256(raw_file.read_bytes()) == source_sha:
                            found = dxf_cand
                            break
                    except OSError:
                        pass
            if found is not None:
                break

    _DXF_BY_SHA_CACHE[cache_key] = found
    return found


def raw_overlay_info(
    workbench_state: dict | None,
    inventory: dict | None = None,
    root: Path | None = None,
) -> dict:
    """Return lightweight status metadata for CadWorkbench.view()."""
    if not isinstance(workbench_state, dict):
        return dict(
            coverage='none',
            has_source_dxf=False,
            source_dxf_note='',
            total_entities=0,
            hidden_entities=0,
            occupied_layers=0,
        )
    if workbench_state.get('mode') == 'standard':
        dxf_path = find_source_dxf(workbench_state, root=root)
        features = (workbench_state.get('standard') or {}).get('features') or []
        layers = {
            (f.get('source_ref') or {}).get('layer') or ''
            for f in features
            if isinstance(f, dict)
        } - {''}
        return dict(
            coverage='standard',
            has_source_dxf=dxf_path is not None,
            source_dxf_note=(
                '已关联原始 DXF；可选择「完全原图」生成全块展开高清底图，或展开全部图块按原始图层导出。'
                if dxf_path is not None
                else '当前为标准图形模式；将直接从归并前原始要素导出叠加图层。'
            ),
            total_entities=len(features),
            hidden_entities=0,
            occupied_layers=len(layers),
        )
    if inventory is None:
        raw = base64.b64decode(workbench_state['inventory_b64'], validate=True)
        inventory = json.loads(raw.decode('utf-8-sig'))
    dxf_path = find_source_dxf(workbench_state, root=root, inventory=inventory)
    capture = inventory.get('capture') or {}
    coverage = str(capture.get('coverage') or 'top_level')
    entities = inventory.get('entities') or []
    layer_info = {
        str(l.get('name')): l
        for l in (inventory.get('layers') or [])
        if isinstance(l, dict) and l.get('name') is not None
    }
    hidden = 0
    occupied = set()
    for ent in entities:
        lay = str(ent.get('layer') or '')
        if lay:
            occupied.add(lay)
        lrec = layer_info.get(lay, {})
        if ent.get('visible') is False or lrec.get('on') is False or lrec.get('frozen') is True:
            hidden += 1
    if coverage == 'filtered':
        note = (
            '当前清单仅包含历史筛选图层；导出时建议保持勾选「从原 DXF 展开全部图块与图层」以保留股道、设备与全图所有原图层。'
            if dxf_path is not None
            else '当前清单仅包含历史筛选图层，且未找到原始 DXF 缓存，将按当前清单所含图层原封不动导出。'
        )
    else:
        note = (
            '已关联原始 DXF；可展开股道、工艺装备等图块内全部图形，或选择「完全原图」生成零丢失高清底图。'
            if dxf_path is not None
            else '当前清单已包含全模型空间图层，将跳过规则过滤和几何合并直接原封不动导出。'
        )
    return dict(
        coverage=coverage,
        has_source_dxf=dxf_path is not None,
        source_dxf_note=note,
        total_entities=len(entities),
        hidden_entities=hidden,
        occupied_layers=len(occupied),
    )


def _extract_raw_paths(geometry: dict) -> list[list[list[float]]]:
    kind = geometry.get('type')
    if kind in ('line', 'polyline'):
        pts = geometry.get('points') or []
        if len(pts) < 2:
            return []
        if kind == 'polyline' and geometry.get('closed') and pts[0] != pts[-1]:
            return [[*pts, pts[0]]]
        return [pts]
    if kind == 'paths':
        return [p for p in (geometry.get('paths') or []) if len(p) >= 2]
    if kind == 'rect':
        bounds = geometry.get('bounds') or []
        if len(bounds) != 4:
            return []
        xmin, ymin, xmax, ymax = bounds
        return [[[xmin, ymin], [xmax, ymin], [xmax, ymax], [xmin, ymax], [xmin, ymin]]]
    if kind == 'surface':
        out = []
        for poly in geometry.get('polygons') or []:
            if isinstance(poly, dict):
                if poly.get('outer'):
                    out.append(poly['outer'])
                for hole in poly.get('holes') or []:
                    if hole:
                        out.append(hole)
        return out
    return []


def _clip_path_fast(pts: list[list[float]], width: float, height: float, viewport) -> list[list[list[float]]]:
    """Fast-path viewport clipping: avoid Shapely unless a path actually crosses the frame."""
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    if maxx < 0 or minx > width or maxy < 0 or miny > height:
        return []
    if minx >= 0 and maxx <= width and miny >= 0 and maxy <= height:
        return [pts]
    from shapely.geometry import LineString

    clipped = LineString(pts).intersection(viewport)
    if clipped.is_empty:
        return []
    results = []
    for part in getattr(clipped, 'geoms', [clipped]):
        if part.geom_type == 'LineString' and not part.is_empty:
            coords = [[round(float(x), 4), round(float(y), 4)] for x, y in part.coords]
            if len(coords) >= 2:
                results.append(coords)
    return results


def _validate_calibration_grid(grid: dict) -> tuple[float, float, float, float, float]:
    require(isinstance(grid, dict), 'CAD_CALIBRATION_INVALID', '缺少有效标定网格设置')
    origin_wcs = grid.get('origin_wcs')
    require(_valid_point2(origin_wcs), 'CAD_CALIBRATION_INVALID', '标定原点 origin_wcs 必须是有限坐标')
    scale = grid.get('meters_per_unit')
    require(_finite_number(scale) and scale > 0, 'CAD_CALIBRATION_INVALID', '标定比例 meters_per_unit 必须大于 0')
    cols, rows = grid.get('columns'), grid.get('rows')
    require(
        _finite_number(cols) and _finite_number(rows) and 0 < cols <= 500 and 0 < rows <= 500,
        'CAD_CALIBRATION_INVALID',
        '输出图幅宽高须在 500 米以内',
    )
    return float(origin_wcs[0]), float(origin_wcs[1]), float(scale), float(cols), float(rows)


def _affine_2d(mat) -> tuple[np.ndarray, np.ndarray]:
    from ezdxf.math import Vec3

    p0 = mat.transform(Vec3(0, 0, 0))
    px = mat.transform(Vec3(1, 0, 0))
    py = mat.transform(Vec3(0, 1, 0))
    b = np.array([p0.x, p0.y], dtype=np.float64)
    A = np.array([[px.x - p0.x, px.y - p0.y], [py.x - p0.x, py.y - p0.y]], dtype=np.float64)
    return A, b


def _local_dxf_prims(entity, tol: float, include_hatch: bool = True):
    from ezdxf.math import Vec3
    from ezdxf.path import make_path

    kind = entity.dxftype()
    own_layer = str(entity.dxf.layer or '0')
    vis = not bool(entity.dxf.get('invisible', 0))
    if kind == 'LINE':
        s = entity.dxf.start
        e = entity.dxf.end
        return [('path', own_layer, [(float(s.x), float(s.y)), (float(e.x), float(e.y))], vis)]
    if kind in ('POINT', 'TEXT', 'MTEXT', 'ATTRIB'):
        pos = entity.dxf.location if kind == 'POINT' else entity.dxf.insert
        pt = Vec3(pos) if kind in ('POINT', 'MTEXT') else entity.ocs().to_wcs(pos)
        txt = entity.plain_text() if kind in ('TEXT', 'MTEXT', 'ATTRIB') else None
        return [('point', own_layer, (float(pt.x), float(pt.y)), txt, vis)]
    if kind == 'LWPOLYLINE':
        if not entity.has_arc:
            elev = entity.dxf.elevation
            ocs = entity.ocs()
            pts = [ocs.to_wcs(Vec3(p[0], p[1], elev)) for p in entity.get_points('xy')]
            if entity.closed and len(pts) >= 2 and pts[0] != pts[-1]:
                pts.append(pts[0])
            if len(pts) >= 2:
                return [('path', own_layer, [(float(p.x), float(p.y)) for p in pts], vis)]
            return []
        try:
            verts = list(make_path(entity).flattening(tol))
            if len(verts) >= 2:
                return [('path', own_layer, [(float(v.x), float(v.y)) for v in verts], vis)]
        except Exception:
            pass
        return []
    if kind in ('POLYLINE', 'ARC', 'CIRCLE', 'ELLIPSE', 'SPLINE'):
        if kind == 'POLYLINE' and not entity.is_2d_polyline:
            return []
        try:
            verts = list(make_path(entity).flattening(tol))
            if len(verts) >= 2:
                return [('path', own_layer, [(float(v.x), float(v.y)) for v in verts], vis)]
        except Exception:
            pass
        return []
    if kind == 'HATCH' and include_hatch:
        try:
            out = []
            for sub in make_path(entity).sub_paths():
                verts = list(sub.flattening(tol))
                if len(verts) >= 2:
                    out.append(('path', own_layer, [(float(v.x), float(v.y)) for v in verts], vis))
            return out
        except Exception:
            return []
    return []


def _dxf_layer_states(doc) -> tuple[set[str], set[str]]:
    visible_layers: set[str] = set()
    frozen_layers: set[str] = set()
    for layer in doc.layers:
        name = str(layer.dxf.name)
        if layer.is_frozen():
            frozen_layers.add(name)
        if not layer.is_off() and not layer.is_frozen():
            visible_layers.add(name)
    return visible_layers, frozen_layers


def _extract_dxf_vector_layers(
    dxf_path: Path,
    *,
    ox: float,
    oy: float,
    scale: float,
    width: float,
    height: float,
    selected_layer_set: set[str] | None,
    include_hidden: bool,
    clip_to_frame: bool,
) -> tuple[dict[str, dict], dict[str, int], dict]:
    """Read DXF with smart block expansion (<=300 paths verbatim, >300 -> bbox + 40 longest paths)."""
    from shapely.geometry import box

    doc = _read_dxf_cached(dxf_path)
    visible_layers, frozen_layers = _dxf_layer_states(doc)
    tol = max(1.0, 0.05 / scale)
    viewport = box(0, 0, width, height)

    vec_block_cache: dict[str, tuple[list, list]] = {}

    def get_vec_block(name: str, stack: tuple[str, ...] = ()) -> tuple[list, list]:
        key = name.casefold()
        if key in stack or len(stack) >= 12:
            return [], []
        if key in vec_block_cache:
            return vec_block_cache[key]
        blk = doc.blocks.get(name)
        if blk is None or blk.block.is_xref or blk.block.is_xref_overlay:
            vec_block_cache[key] = ([], [])
            return [], []
        paths_out: list = []
        pts_out: list = []
        nstack = (*stack, key)
        for child in blk:
            if child.dxftype() == 'INSERT':
                clayer = str(child.dxf.layer or '0')
                cvis = not bool(child.dxf.get('invisible', 0))
                if not include_hidden and (not cvis or clayer in frozen_layers):
                    continue
                sp, spt = get_vec_block(child.dxf.name, nstack)
                if not sp and not spt:
                    continue
                inserts = list(child.multi_insert()) if child.mcount > 1 else [child]
                for ins in inserts:
                    A, b = _affine_2d(ins.matrix44())
                    for slay, pts, vis in sp:
                        lay = clayer if slay == '0' else slay
                        arr = np.asarray(pts, dtype=np.float64) @ A + b
                        paths_out.append((lay, arr.tolist(), vis and cvis))
                    for slay, px, py, txt, vis in spt:
                        lay = clayer if slay == '0' else slay
                        tp = np.asarray([px, py], dtype=np.float64) @ A + b
                        pts_out.append((lay, float(tp[0]), float(tp[1]), txt, vis and cvis))
                    for attr in ins.attribs:
                        for item in _local_dxf_prims(attr, tol, include_hatch=False):
                            lay = clayer if item[1] == '0' else item[1]
                            pts_out.append((lay, item[2][0], item[2][1], item[3], item[4] and cvis))
            else:
                for item in _local_dxf_prims(child, tol, include_hatch=True):
                    if item[0] == 'path':
                        paths_out.append((item[1], item[2], item[3]))
                    else:
                        pts_out.append((item[1], item[2][0], item[2][1], item[3], item[4]))

        if len(paths_out) > 300:
            all_xy = np.vstack([np.asarray(p[1], dtype=np.float64) for p in paths_out])
            x0, y0 = float(all_xy[:, 0].min()), float(all_xy[:, 1].min())
            x1, y1 = float(all_xy[:, 0].max()), float(all_xy[:, 1].max())
            dom_layer = Counter(p[0] for p in paths_out).most_common(1)[0][0]
            dom_vis = any(p[2] for p in paths_out if p[0] == dom_layer)
            scored = []
            for lay, pts, vis in paths_out:
                arr = np.asarray(pts, dtype=np.float64)
                length = float(np.sum(np.hypot(np.diff(arr[:, 0]), np.diff(arr[:, 1]))))
                scored.append((length, lay, pts, vis))
            scored.sort(key=lambda item: -item[0])
            bbox_path = (dom_layer, [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]], dom_vis)
            paths_out = [bbox_path] + [(lay, pts, vis) for _, lay, pts, vis in scored[:40]]

        vec_block_cache[key] = (paths_out, pts_out)
        return paths_out, pts_out

    buckets: dict[str, dict] = {}
    counts = dict(total_input_entities=0, skipped_outside=0, skipped_hidden=0, skipped_no_geom=0)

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

    def to_m_list(pts_xy) -> list[list[float]]:
        arr = np.asarray(pts_xy, dtype=np.float64)
        mx = np.round((arr[:, 0] - ox) * scale, 4)
        my = np.round((oy - arr[:, 1]) * scale, 4)
        return [[float(x), float(y)] for x, y in zip(mx, my)]

    def emit_path(layer_name: str, eid: str, origin: str, pts_m: list[list[float]]):
        if len(pts_m) < 2:
            return
        if clip_to_frame:
            parts = _clip_path_fast(pts_m, width, height, viewport)
            if not parts:
                counts['skipped_outside'] += 1
                return
        else:
            parts = [pts_m]
        bucket = get_bucket(layer_name)
        for idx, coords in enumerate(parts):
            entry = dict(id=eid, source_ref=origin, points=coords)
            if len(parts) > 1:
                entry['part'] = idx
            bucket['paths'].append(entry)

    def emit_point(layer_name: str, eid: str, origin: str, wx: float, wy: float, txt: str | None):
        mx = round((wx - ox) * scale, 4)
        my = round((oy - wy) * scale, 4)
        if clip_to_frame and not (0 <= mx <= width and 0 <= my <= height):
            counts['skipped_outside'] += 1
            return
        entry = dict(id=eid, source_ref=origin, at=[mx, my])
        if isinstance(txt, str) and txt.strip():
            entry['text'] = txt.strip()[:200]
        get_bucket(layer_name)['points'].append(entry)

    def is_visible(layer_name: str, vis_flag: bool) -> bool:
        if include_hidden:
            return True
        return vis_flag and layer_name in visible_layers

    seq = 0
    for e in doc.modelspace():
        counts['total_input_entities'] += 1
        kind = e.dxftype()
        elayer = str(e.dxf.layer or '0')
        handle = str(e.dxf.get('handle', '') or '')
        evis = not bool(e.dxf.get('invisible', 0))
        if kind == 'INSERT':
            if not include_hidden and (not evis or elayer in frozen_layers):
                counts['skipped_hidden'] += 1
                continue
            sp, spt = get_vec_block(e.dxf.name)
            inserts = list(e.multi_insert()) if e.mcount > 1 else [e]
            for ins_idx, ins in enumerate(inserts):
                A, b = _affine_2d(ins.matrix44())
                inst_tag = f'{handle}[{ins_idx}]' if len(inserts) > 1 else handle
                for slay, pts, vis in sp:
                    lay = elayer if slay == '0' else slay
                    if selected_layer_set is not None and lay not in selected_layer_set:
                        continue
                    if not is_visible(lay, vis and evis):
                        counts['skipped_hidden'] += 1
                        continue
                    seq += 1
                    arr = np.asarray(pts, dtype=np.float64) @ A + b
                    emit_path(lay, f'dxf-{handle}-{seq}', f'DWG {lay} #{inst_tag}', to_m_list(arr))
                for slay, px, py, txt, vis in spt:
                    lay = elayer if slay == '0' else slay
                    if selected_layer_set is not None and lay not in selected_layer_set:
                        continue
                    if not is_visible(lay, vis and evis):
                        counts['skipped_hidden'] += 1
                        continue
                    seq += 1
                    tp = np.asarray([px, py], dtype=np.float64) @ A + b
                    emit_point(lay, f'dxf-{handle}-{seq}', f'DWG {lay} #{inst_tag}', float(tp[0]), float(tp[1]), txt)
                for attr in ins.attribs:
                    for item in _local_dxf_prims(attr, tol, include_hatch=False):
                        lay = elayer if item[1] == '0' else item[1]
                        if selected_layer_set is not None and lay not in selected_layer_set:
                            continue
                        if not is_visible(lay, item[4] and evis):
                            counts['skipped_hidden'] += 1
                            continue
                        seq += 1
                        ahandle = str(attr.dxf.get('handle', handle) or handle)
                        emit_point(lay, f'dxf-{ahandle}-{seq}', f'DWG {lay} #{inst_tag}/{ahandle}', item[2][0], item[2][1], item[3])
        else:
            if selected_layer_set is not None and elayer not in selected_layer_set:
                continue
            if not is_visible(elayer, evis):
                counts['skipped_hidden'] += 1
                continue
            prims = _local_dxf_prims(e, tol, include_hatch=True)
            if not prims:
                counts['skipped_no_geom'] += 1
                continue
            for item in prims:
                seq += 1
                if item[0] == 'path':
                    emit_path(elayer, f'dxf-{handle}-{seq}', f'DWG {elayer} #{handle}', to_m_list(item[2]))
                else:
                    emit_point(elayer, f'dxf-{handle}-{seq}', f'DWG {elayer} #{handle}', item[2][0], item[2][1], item[3])

    capture_info = dict(
        space='Model',
        coverage='dxf_block_expanded',
        cad_version=doc.dxfversion,
        insunits_raw=doc.units,
        curve_flattening_source_units=tol,
    )
    return buckets, counts, capture_info
