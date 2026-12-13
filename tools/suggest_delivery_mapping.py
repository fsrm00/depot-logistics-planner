"""Read-only 工序↔BOM mapping candidate suggestions + single-day pilot ranking.

Scope
-----
Read the original plan/BOM workbooks (SHA-256 checked before and after) and the
existing explicit ``mapping.json``, then report, for every *active* process (one
that owns schedule cells), which bucket it falls into:

* ``already_mapped``           — already anchored in the current mapping;
* ``exact_name_candidates``    — unanchored, name equals a BOM node name;
* ``fuzzy_candidates``         — no exact name, top-3 by name similarity,
                                 always ``confirmed=false``;
* ``unmatched_or_non_material``— no BOM candidate, or a move/region/milestone row.

Each BOM candidate carries sheet, level-2 branch (``l2_code``/``l2_name``), row,
code, name, material line count and unit distribution.  Day blocks are ranked so
the reviewer can pick the first real single-day pilot.

This tool never writes ``mapping.json`` and never invents a location, load mass,
duration or vehicle type: it only points at evidence a human must confirm.

Outputs (under ``--out``)
-------------------------
``mapping-candidates.json``  full structured report
``mapping-candidates.md``    human-readable companion
``source-hashes.json``       SHA-256 before/after for plan, BOM and mapping

Exit codes
----------
0  artifacts written; sources unchanged
2  a source is missing/unreadable or the run failed
3  a source workbook changed during the scan
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from delivery_input.bom_parser import parse_bom
from delivery_input.mapping import MappingError, load_mapping
from delivery_input.mapping_assist import DEFAULT_FUZZY_CUTOFF, DEFAULT_PILOT_TOP_N, run
from delivery_input.plan_parser import parse_plan
from delivery_input.process_dict import parse_process_dictionary
from delivery_input.xlsx import sha256_file


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='python -X utf8 -m tools.suggest_delivery_mapping',
        description=(__doc__ or '').split('Scope\n-----\n', 1)[-1].split('Outputs', 1)[0].strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            'examples:\n'
            '  python -X utf8 -m tools.suggest_delivery_mapping --plan "<01车计划.xlsx>" ^\n'
            '      --bom "<BOM清单.xlsx>" --mapping checks/input-review-20261130/DSH-integration/mapping.json ^\n'
            '      --out checks/input-review-20261202\n'
        ),
    )
    parser.add_argument('--plan', type=Path, required=True,
                        help='历史检修计划工作簿（只读）；参与扫描的日计划表由 mapping 指定')
    parser.add_argument('--bom', type=Path, required=True,
                        help='BOM 清单工作簿（只读）；参与扫描的工作表由 mapping 指定')
    parser.add_argument('--mapping', type=Path, required=True,
                        help='现行显式映射 JSON（只读对照，绝不改写）')
    parser.add_argument('--out', type=Path, required=True,
                        help='输出目录；写入 mapping-candidates.json/.md 与 source-hashes.json')
    parser.add_argument('--process-dict', type=Path, default=None,
                        help='可选：工序清单工作簿（只读）；隐藏表按设计显式忽略，仅作名称对照')
    parser.add_argument('--fuzzy-cutoff', type=float, default=DEFAULT_FUZZY_CUTOFF,
                        help=f'模糊候选的名称相似度阈值 (0,1]，默认 {DEFAULT_FUZZY_CUTOFF}')
    parser.add_argument('--pilot-top', type=int, default=DEFAULT_PILOT_TOP_N,
                        help=f'单日试点推荐条数，默认 {DEFAULT_PILOT_TOP_N}')
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if not 0.0 < args.fuzzy_cutoff <= 1.0:
        print('--fuzzy-cutoff must be within (0, 1]', file=sys.stderr)
        return 2
    if args.pilot_top < 1:
        print('--pilot-top must be >= 1', file=sys.stderr)
        return 2
    for path, label in ((args.plan, '--plan'), (args.bom, '--bom'), (args.mapping, '--mapping')):
        if not path.is_file():
            print(f'{label} not found: {path}', file=sys.stderr)
            return 2
    if args.process_dict is not None and not args.process_dict.is_file():
        print(f'--process-dict not found: {args.process_dict}', file=sys.stderr)
        return 2

    try:
        mapping = load_mapping(args.mapping)
    except MappingError as exc:
        print(f'mapping is invalid: {exc}', file=sys.stderr)
        return 2

    try:
        plan = parse_plan(str(args.plan), [entry['sheet'] for entry in mapping.plan_sheets])
        bom = parse_bom(str(args.bom), mapping.bom_sheets)
    except Exception as exc:  # noqa: BLE001 - reported with a short traceback
        print(f'reading sources failed: {type(exc).__name__}: {exc}', file=sys.stderr)
        traceback.print_exc(limit=4)
        return 2
    if not plan['sheets']:
        print('no plan sheet matched mapping.plan.sheets[].sheet', file=sys.stderr)
        return 2

    process_dictionary = None
    if args.process_dict is not None:
        try:
            process_dictionary = parse_process_dictionary(str(args.process_dict))
        except Exception as exc:  # noqa: BLE001 - dictionary is optional
            print(f'reading --process-dict failed: {type(exc).__name__}: {exc}', file=sys.stderr)
            return 2

    try:
        report = run(plan, bom, mapping, args.out,
                     plan_path=args.plan, bom_path=args.bom, mapping_path=args.mapping,
                     fuzzy_cutoff=args.fuzzy_cutoff, pilot_top_n=args.pilot_top,
                     process_dictionary=process_dictionary)
    except Exception as exc:  # noqa: BLE001 - reported, never silently swallowed
        print(f'assist run failed: {type(exc).__name__}: {exc}', file=sys.stderr)
        traceback.print_exc(limit=6)
        return 2

    source_hashes = report['source_hashes']
    plan_after = sha256_file(args.plan)
    bom_after = sha256_file(args.bom)
    changed = not (plan_after == source_hashes['before']['plan'] and bom_after == source_hashes['before']['bom'])
    payload = {
        'status': 'failed_source_changed' if changed else 'ok',
        'sources_unchanged': not changed,
        'generated_at': report['generated_at'],
        'class_counts': report['summary']['class_counts'],
        'active_process_count': report['summary']['active_process_count'],
        'recommended_days': [
            {'rank': item['rank'], 'plan_sheet': item['plan_sheet'], 'day_index': item['day_index'],
             'day_label': item['day_label'], 'date_iso': item['date_iso'],
             'date_anomaly': item['date_anomaly'], 'pilot_score': item['pilot_score']}
            for item in report['day_pilots']['top']
        ],
        'process_dictionary': None if process_dictionary is None else {
            'path': process_dictionary['path'],
            'hidden_sheet_names': process_dictionary['hidden_sheet_names'],
        },
        'outputs': report['outputs'],
        'source_hashes': {
            'before': source_hashes['before'],
            'after': source_hashes['after'],
            'unchanged': source_hashes['unchanged'],
            'matches_expected': source_hashes['matches_expected'],
        },
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return 3 if changed else 0


if __name__ == '__main__':
    sys.exit(main())
