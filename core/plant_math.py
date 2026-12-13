"""Pure float64 window, closure, and objective math for plant transport auditing."""
from __future__ import annotations

import math
from typing import Any

VALID_ACTION_KINDS = (
    'move_empty',
    'move_with_empty_tool',
    'load',
    'move_loaded',
    'unload',
    'wait',
    'return_depot',
)


def _is_finite(val: Any) -> bool:
    return type(val) in (int, float) and math.isfinite(val)


def interval_in_windows(start: float, end: float, windows: list[list[float]], tol: float = 1e-7) -> bool:
    """Return True iff [start, end) fits inside at least one [w_start, w_end] window."""
    for w_start, w_end in windows:
        if start >= w_start - tol and end <= w_end + tol:
            return True
    return False


def earliest_in_windows(t_earliest: float, duration: float, windows: list[list[float]], tol: float = 1e-9) -> float | None:
    """Return earliest start >= t_earliest such that [start, start + duration] fits in some window."""
    for w_start, w_end in windows:
        cand = max(t_earliest, w_start)
        if cand + duration <= w_end + tol:
            return cand
    return None


def path_respects_closures(t_start: float, path: dict[str, Any], tol: float = 1e-7) -> bool:
    """Check half-open closure avoidance: [t_start + off_in, t_start + off_out) cap [b_s, b_e) == empty."""
    for seg in path.get('timed_segments', []):
        seg_start = t_start + seg['offset_in_s']
        seg_end = t_start + seg['offset_out_s']
        if seg_end <= seg_start + tol:
            # Zero-duration point transit: disallowed strictly inside (b_s, b_e)
            for b_s, b_e in seg.get('closed_windows', []):
                if b_s + tol < seg_start < b_e - tol:
                    return False
        else:
            for b_s, b_e in seg.get('closed_windows', []):
                # Half-open intersection is non-empty iff seg_start < b_e and b_s < seg_end
                if seg_start < b_e - tol and b_s < seg_end - tol:
                    return False
    return True


def earliest_valid_departure(
    t_earliest: float,
    path: dict[str, Any],
    shift_windows: list[list[float]],
    tol: float = 1e-9,
) -> float | None:
    """Find exact earliest departure t >= t_earliest satisfying both shift_windows and timed_segments closures."""
    travel_s = float(path['travel_s'])
    t = float(t_earliest)
    # Collect forbidden departure intervals (lo, hi) from timed_segments:
    # A departure t is forbidden iff there is a segment and closed window [b_s, b_e)
    # such that t + off_in < b_e and t + off_out > b_s, i.e., b_s - off_out < t < b_e - off_in.
    forbidden: list[tuple[float, float]] = []
    for seg in path.get('timed_segments', []):
        off_in = float(seg['offset_in_s'])
        off_out = float(seg['offset_out_s'])
        for b_s, b_e in seg.get('closed_windows', []):
            if b_e > b_s + tol:
                forbidden.append((b_s - off_out, b_e - off_in))
    forbidden.sort()

    for _ in range(len(forbidden) + len(shift_windows) + 10):
        cand = earliest_in_windows(t, travel_s, shift_windows, tol=tol)
        if cand is None:
            return None
        pushed = False
        for lo, hi in forbidden:
            if lo + tol < cand < hi - tol:
                t = hi
                pushed = True
                break
        if not pushed:
            return cand
    return None


def _recompute_objective(
    snapshot: dict[str, Any],
    actions: list[dict[str, Any]],
    task_events: dict[str, dict[str, Any]],
    idx: dict[str, Any],
) -> dict[str, float | int]:
    executed_opt_weight = 0.0
    makespan = 0.0
    for tid, ev in task_events.items():
        task = idx['tasks'][tid]
        if not task['mandatory']:
            executed_opt_weight += float(task['priority_weight'])
        makespan = max(makespan, float(ev['t_unload_end']))
    total_dist = 0.0
    empty_dist = 0.0
    total_travel_s = 0.0
    used_vehicles: set[str] = set()
    for act in actions:
        vid = act.get('vehicle_id')
        kind = act.get('kind')
        if vid and kind != 'wait':
            used_vehicles.add(vid)
        dist = float(act.get('distance_m', 0.0))
        dur = float(act['t_end']) - float(act['t_start'])
        if kind in ('move_empty', 'move_with_empty_tool', 'move_loaded', 'return_depot'):
            total_dist += dist
            total_travel_s += dur
        if kind in ('move_empty', 'move_with_empty_tool', 'return_depot'):
            empty_dist += dist
    return {
        'max_optional_weight': round(executed_opt_weight, 9),
        'makespan_unload_end': round(makespan, 9),
        'total_distance_m': round(total_dist, 9),
        'empty_distance_m': round(empty_dist, 9),
        'total_travel_s': round(total_travel_s, 9),
        'used_vehicles': len(used_vehicles),
    }



def _objective_tuple(snapshot: dict[str, Any], obj: dict[str, float | int]) -> tuple[float, ...]:
    """Convert objective dict into a lexicographic minimization tuple."""
    if not snapshot.get('objectives'):
        return (0.0,)
    key: list[float] = []
    for item in snapshot['objectives']:
        val = float(obj[item['metric']])
        key.append(-val if item['sense'] == 'max' else val)
    return tuple(key)
