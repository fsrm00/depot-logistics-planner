"""Reproducible L2 benchmark runner for plant_transport (Greedy vs CP-SAT with/without hint).

Writes bounded solver diagnostics to `runtime/solver_runs/` via `solver_diagnostics`
and saves a structured summary JSON to `outputs/plant_cases/benchmark_report.json`.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import solvers
from plant_validation import greedy_baseline


def run_case(case_path: Path, time_limit_s: float, num_workers: int, diag_root: Path | None) -> dict[str, Any]:
    snap = json.loads(case_path.read_text(encoding='utf-8'))
    g = greedy_baseline(snap)
    entry: dict[str, Any] = {
        'file': case_path.name,
        'problem_id': snap['problem_id'],
        'scenario_kind': snap['scenario_kind'],
        'tasks': len(snap['tasks']),
        'vehicles': len(snap['vehicles']),
        'tools': len(snap['carrier_tools']),
        'greedy': {
            'status': g['status'],
            'elapsed_s': round(g['elapsed_s'], 4),
            'objective': g['objective'],
        },
        'cpsat': {},
    }
    for hint in (False, True):
        key = 'with_hint' if hint else 'no_hint'
        opts: dict[str, Any] = {
            'engine': 'ortools_cpsat',
            'time_limit_s': time_limit_s,
            'num_workers': num_workers,
            'use_greedy_hint': hint,
        }
        if diag_root is not None:
            opts['diagnostics_root'] = str(diag_root)
        res = solvers.solve(snap, opts)
        entry['cpsat'][key] = {
            'status': res['status'],
            'elapsed_s': round(res['elapsed_s'], 4),
            'build_s': res['diagnostics'].get('build_s'),
            'solve_s': res['diagnostics'].get('solve_s'),
            'valid': res['independent_validation']['valid'],
            'objective': res['objective'],
            'layer_reports': res['layer_reports'],
            'attempt_dir': res['diagnostics'].get('attempt_dir'),
        }
    return entry


def main() -> None:
    parser = argparse.ArgumentParser(description='Benchmark L2 synthetic plant_transport cases.')
    parser.add_argument('--cases-dir', type=Path, default=REPO_ROOT / 'outputs' / 'plant_cases')
    parser.add_argument('--cases', nargs='+', default=[
        'community_warehouse_small_a150.json',
        'community_warehouse_medium_a150.json',
        'depot_demo_medium_a150.json',
    ])
    parser.add_argument('--time-limit', type=float, default=8.0)
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--archive-diagnostics', action='store_true')
    args = parser.parse_args()

    diag_root = REPO_ROOT if args.archive_diagnostics else None
    results = []
    for fname in args.cases:
        p = args.cases_dir / fname
        if not p.exists():
            print(f'[SKIP] missing {p}')
            continue
        rec = run_case(p, args.time_limit, args.workers, diag_root)
        results.append(rec)
        g = rec['greedy']
        c0 = rec['cpsat']['no_hint']
        c1 = rec['cpsat']['with_hint']
        print(
            f"{fname} (T={rec['tasks']},V={rec['vehicles']},H={rec['tools']}): "
            f"Greedy={g['status']}({g['elapsed_s']}s,ms={g['objective'].get('makespan_unload_end')}) | "
            f"NoHint={c0['status']}(build={c0['build_s']}s,solve={c0['solve_s']}s,ms={c0['objective'].get('makespan_unload_end')}) | "
            f"Hint={c1['status']}(build={c1['build_s']}s,solve={c1['solve_s']}s,ms={c1['objective'].get('makespan_unload_end')})"
        )

    out_path = args.cases_dir / 'benchmark_report.json'
    out_path.write_text(json.dumps({
        'generated_at': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
        'time_limit_s': args.time_limit,
        'workers': args.workers,
        'results': results,
    }, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'Saved benchmark report to {out_path}')


if __name__ == '__main__':
    main()
