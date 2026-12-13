"""Construct corridor bands between paired CAD edges, not inside edge loops."""
import math

from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union
from shapely.strtree import STRtree


def paired_edge_bands(paths, minimum, maximum, angle_degrees=15):
    """Pair locally parallel segments with overlapping longitudinal projections.

    The bounds are an explicit width classification, not a stroke width. Every
    patch uses coordinates on two source edges; no viewport complement is filled.
    A third edge inside a patch disqualifies a non-adjacent pair.
    """
    segments, owners, vectors = [], [], []
    for path_index, path in enumerate(paths):
        for a, b in zip(path['points'], path['points'][1:]):
            length = math.dist(a, b)
            if length <= 1e-8:
                continue
            segments.append(LineString([a, b]))
            owners.append(path_index)
            vectors.append(((b[0]-a[0])/length, (b[1]-a[1])/length))
    if not segments:
        return Polygon(), []
    tree = STRtree(segments)
    cosine = math.cos(math.radians(angle_degrees))
    patches, provenance = [], []
    for i, first in enumerate(segments):
        u = vectors[i]
        normal = (-u[1], u[0])

        def dot(p, direction):
            return p[0]*direction[0] + p[1]*direction[1]

        a, b = list(first.coords)
        ta, tb = dot(a, u), dot(b, u)
        for j_value in tree.query(first.buffer(maximum, cap_style='square')):
            j = int(j_value)
            if j <= i or abs(dot(u, vectors[j])) < cosine:
                continue
            c, d = list(segments[j].coords)
            tc, td = dot(c, u), dot(d, u)
            lo, hi = max(min(ta, tb), min(tc, td)), min(max(ta, tb), max(tc, td))
            if hi-lo <= 1e-7:
                continue

            def at(p, q, start, end, value):
                ratio = (value-start)/(end-start)
                return (p[0]+ratio*(q[0]-p[0]), p[1]+ratio*(q[1]-p[1]))

            al, ah = at(a, b, ta, tb, lo), at(a, b, ta, tb, hi)
            bl, bh = at(c, d, tc, td, lo), at(c, d, tc, td, hi)
            widths = [dot((p[0]-q[0], p[1]-q[1]), normal) for p, q in [(bl, al), (bh, ah)]]
            if widths[0]*widths[1] <= 0 or not all(minimum-1e-7 <= abs(w) <= maximum+1e-7 for w in widths):
                continue
            patch = Polygon([al, ah, bh, bl])
            if not patch.is_valid or patch.area <= 1e-8:
                continue
            # Only adjacent edges form a corridor. Do not jump a closer edge to
            # reach a second candidate having a more convenient separation.
            interior = patch.buffer(-1e-6)
            if any(int(k) not in (i, j) and segments[int(k)].intersection(interior).length > 1e-6
                   for k in tree.query(interior)):
                continue
            patches.append(patch)
            provenance.append(dict(edge_path_indices=[owners[i], owners[j]],
                                   widths_m=[abs(w) for w in widths], polygon_m=list(patch.exterior.coords)))
    return unary_union(patches), provenance
