"""示范车间实图原始几何探查：按图层渲染真实形态，不做任何地形推断。

用途：在写墙体闭合策略之前，先看清 WALL / 内部通道 / 道路 / 设备层在原图上的
真实分布与尺度，避免凭社区仓库样本的干净结构去猜实图。
"""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path

LAYER_STYLE = {
    'WALL': ('#111827', 2.2),
    'PUB_WALL': ('#6b7280', 1.2),
    '内部通道': ('#0ea5e9', 1.6),
    '道路': ('#f59e0b', 1.6),
    'ZC_道路': ('#f97316', 1.4),
    '轨道控制线': ('#a855f7', 1.0),
    '2___PRT_ALL_AXES'.lower(): ('#d1d5db', 0.6),
    'Axis': ('#e5e7eb', 0.5),
    '0电源箱': ('#dc2626', 2.0),
    'COLUMN': ('#7c3aed', 2.0),
    '转向架新增工艺装备': ('#16a34a', 1.2),
    '供电设备外轮廓': ('#0d9488', 1.4),
    '起重机': ('#ca8a04', 1.4),
    'WINDOW': ('#2563eb', 1.2),
    'confine1': ('#94a3b8', 0.6),
    'confine0': ('#94a3b8', 0.6),
}


def paths(geometry):
    if not geometry:
        return []
    kind = geometry.get('type')
    if kind == 'point':
        at = geometry.get('at') or []
        return [[tuple(at[:2])]] if len(at) >= 2 else []
    points = geometry.get('points') or []
    pts = [tuple(q[:2]) for q in points if len(q) >= 2]
    if not pts:
        return []
    if geometry.get('closed') and pts[0] != pts[-1]:
        pts = pts + [pts[0]]
    return [pts]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--inventory', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--layers', default='WALL,内部通道,道路,ZC_道路,0电源箱,COLUMN')
    parser.add_argument('--margin', type=float, default=0.04)
    parser.add_argument('--width', type=int, default=1600)
    args = parser.parse_args()
    wanted = [name for name in args.layers.split(',') if name]
    data = json.loads(args.inventory.read_text(encoding='utf-8-sig'))
    entities = data['entities']
    buckets = defaultdict(list)
    for entity in entities:
        layer = entity.get('layer')
        if layer in wanted:
            for path in paths(entity.get('geometry')):
                buckets[layer].append(path)
    anchor = buckets.get('WALL') or [p for layer in buckets for p in buckets[layer]]
    xs = [q[0] for path in anchor for q in path]
    ys = [q[1] for path in anchor for q in path]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    padx, pady = (x1 - x0) * args.margin, (y1 - y0) * args.margin
    x0, x1, y0, y1 = x0 - padx, x1 + padx, y0 - pady, y1 + pady
    scale = args.width / (x1 - x0)
    height = (y1 - y0) * scale
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{args.width}" height="{height:.0f}" '
             f'viewBox="0 0 {args.width} {height:.1f}">'
             f'<rect width="100%" height="100%" fill="#ffffff"/>'
             f'<g transform="translate(0,{height:.1f}) scale({scale:.6f},{-scale:.6f}) '
             f'translate({-x0:.3f},{-y0:.3f})">']
    stats = {}
    for layer in wanted:
        paths_ = buckets.get(layer) or []
        if not paths_:
            continue
        color, width = LAYER_STYLE.get(layer, ('#64748b', 1.0))
        stats[layer] = len(paths_)
        # 源图坐标是十万级，scale 约 0.004；固定像素线宽必须用 non-scaling-stroke，
        # 否则 2.2 × 0.004 ≈ 0.01 px，整图渲染为空白。
        stroke = (f'stroke="{color}" stroke-width="{width}" fill="none" stroke-linecap="round" '
                  f'stroke-linejoin="round" vector-effect="non-scaling-stroke"')
        for path in paths_:
            if len(path) == 1:
                x, y = path[0]
                r = 3 / scale
                parts.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{r:.2f}" fill="{color}"/>')
            else:
                coords = ' '.join(f'{x:.2f},{y:.2f}' for x, y in path)
                parts.append(f'<polyline points="{coords}" {stroke}/>')
    parts.append('</g>')
    legend = ' · '.join(f'{name} {count}' for name, count in stats.items())
    parts.append(f'<text x="12" y="22" font-size="18" font-family="Microsoft YaHei" fill="#111827">'
                 f'示范车间实图原始几何（未推断地形）</text>')
    parts.append(f'<text x="12" y="46" font-size="14" font-family="Microsoft YaHei" fill="#374151">'
                 f'{legend}</text>')
    parts.append('</svg>')
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(''.join(parts), encoding='utf-8')
    print(json.dumps(dict(out=str(args.out), stats=stats,
                          bbox=dict(x0=round(x0), x1=round(x1), y0=round(y0), y1=round(y1)),
                          span=dict(w=round(x1 - x0), h=round(y1 - y0))), ensure_ascii=False))


if __name__ == '__main__':
    main()
