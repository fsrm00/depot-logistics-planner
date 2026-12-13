"""Compile historical maintenance plans + BOM into delivery-input artifacts.

Scope
-----
Read-only over the original workbooks (SHA-256 checked before and after).  Produces
day records, material demands (one explicit package per mapped instance), delivery
candidates with per-field provenance, and a concrete gap list.  A
``plant_transport`` snapshot is only produced from an explicit
``--synthetic-overlay``; without it the request is blocked with a non-zero exit.

Exit codes
----------
0  artifacts written, nothing blocking
2  mapping/source mismatch (mapping does not match the workbooks)
3  snapshot/solve requested without a usable synthetic overlay
4  snapshot compile, solve or independent audit failed
5  a single step exceeded its wall-clock budget

Every run prints a JSON summary with per-item status so a reviewer can re-check it.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from delivery_input.bom_parser import parent_child_quantity_flags, parse_bom
from delivery_input.compiler import compile_inputs
from delivery_input.mapping import load_mapping, validate_against_sources
from delivery_input.plan_parser import parse_plan
from delivery_input.synthetic import build_raw_snapshot, load_overlay
from delivery_input.xlsx import sha256_file

MAX_TIME_LIMIT_S = 60.0
STATUS = ('已通过', '失败', '超时', '未执行')


class Steps:
    """Collect one four-state record per verifiable step."""

    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, name: str, status: str, detail: str = '', evidence: dict | None = None) -> None:
        if status not in STATUS:
            raise ValueError(f'bad status {status!r}')
        self.items.append({'step': name, 'status': status, 'detail': detail, 'evidence': evidence or {}})

    def run(self, name: str, func, *, budget_s: float | None = None):
        started = time.perf_counter()
        try:
            value = func()
        except TimeoutError as exc:
            self.add(name, '超时', str(exc), {'elapsed_s': round(time.perf_counter() - started, 3)})
            return (None, exc)
        except Exception as exc:  # noqa: BLE001 - reported, never swallowed
            self.add(name, '失败', f'{type(exc).__name__}: {exc}',
                     {'elapsed_s': round(time.perf_counter() - started, 3),
                      'traceback': traceback.format_exc(limit=6)})
            return (None, exc)
        elapsed = round(time.perf_counter() - started, 3)
        if budget_s is not None and elapsed > budget_s:
            self.add(name, '超时', f'{elapsed}s exceeds the {budget_s}s budget', {'elapsed_s': elapsed})
            return (value, None)
        self.add(name, '已通过', f'{elapsed}s', {'elapsed_s': elapsed})
        return (value, None)


def _json_write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def _limit(items: list, limit: int) -> list:
    return items if limit <= 0 else items[:limit]


def _summary(compiled: dict, *, limit: int) -> dict:
    cases = []
    for case in compiled['cases']:
        candidates = case['delivery_candidates']
        cases.append({
            'case_id': case['case_id'],
            'plan_sheet': case['plan_sheet'],
            'day_blocks': len(case['day_blocks']),
            'processes': case['summary']['process_count'],
            'mapped_processes': case['summary']['mapped_process_count'],
            'material_demands': len(case['material_demands']),
            'package_lines': case['summary']['package_line_count'],
            'complete_candidates': sum(1 for item in candidates if item['status'] == 'complete'),
            'blocked_candidates': sum(1 for item in candidates if item['status'] != 'complete'),
            'filtered_days': case['summary'].get('filtered_days'),
            'gaps': _limit(case['gaps'], limit),
            'day_anomalies': _limit(
                [{'day': block['index'], 'label': block['label_raw'],
                  'anomalies': [item['code'] for item in block['anomalies']]}
                 for block in case['day_blocks'] if block['anomalies']], limit),
        })
    return {'compiler': compiled['compiler'], 'cases': cases, 'summary': compiled['summary'],
            'gaps': _limit(compiled['gaps'], limit)}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='python -X utf8 -m tools.compile_delivery_input',
        description=(__doc__ or '').split('Scope\n-----\n', 1)[-1].split('Exit codes', 1)[0].strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            'examples:\n'
            '  python -X utf8 -m tools.compile_delivery_input --plan "<01车计划.xlsx>" ^\n'
            '      --bom "<BOM清单.xlsx>" --mapping checks/input-review-20261130/DSH/mapping.json ^\n'
            '      --out checks/input-review-20261130/DSH/out\n'
            '  ... --case 06car --synthetic-overlay <overlay.json> --emit-snapshot --solve\n'
            '  ... --case 06car-2 --day 11 --out checks/input-review-20261202/day11-check\n'
        ),
    )
    parser.add_argument('--plan', type=Path, required=True,
                        help='历史检修计划工作簿（只读）；两张日计划表由 mapping 指定')
    parser.add_argument('--bom', type=Path, required=True,
                        help='BOM 清单工作簿（只读）；参与映射的工作表由 mapping 指定')
    parser.add_argument('--mapping', type=Path, required=True,
                        help='显式映射配置 JSON：BOM 工作表/上层分支/目标节点/数量口径/车位-车型')
    parser.add_argument('--out', type=Path, required=True,
                        help='输出目录；写入 compiled-input.json 及可选 snapshot/求解证据')
    parser.add_argument('--case', action='append', default=None, metavar='CASE_ID',
                        help='只处理指定 case（mapping.plan.sheets[].case_id）；默认全部')
    parser.add_argument('--day', action='append', type=int, default=None, metavar='DAY_INDEX',
                        help='只保留涉及指定 day_index 的工序记录/物料需求/配送候选/缺项；'
                             '可多次传入（如 --day 11 --day 12）；缺省保留全部日块')
    parser.add_argument('--synthetic-overlay', type=Path, default=None,
                        help='独立合成补充（测试地点/距离时间/资源）；缺省则明确拦截求解输入')
    parser.add_argument('--emit-snapshot', action='store_true',
                        help='生成 plant_transport ProblemSnapshot（必须同时提供 --synthetic-overlay）')
    parser.add_argument('--solve', action='store_true',
                        help='调用 solvers 当前注册的适配器求解，并用 plant_validation.audit 做独立复核')
    parser.add_argument('--time-limit-s', type=float, default=60.0,
                        help=f'单步墙钟预算（秒，0.1..{MAX_TIME_LIMIT_S:.0f}，默认 60）')
    parser.add_argument('--solver-time-limit-s', type=float, default=20.0,
                        help='求解器内部预算（秒，0.1..60，默认 20）')
    parser.add_argument('--engine', default='ortools_cpsat',
                        help='求解引擎（默认 ortools_cpsat）')
    parser.add_argument('--dump-parsed', action='store_true',
                        help='额外写入 parsed-plan.json 与 parsed-bom.json（结构回查用）')
    parser.add_argument('--hash-sources', action='store_true', default=True,
                        help='运行前后计算源文件 SHA-256 并写入 source-hashes.json（默认开启）')
    parser.add_argument('--allow-source-mismatch', action='store_true',
                        help='mapping 与源表不一致时继续（默认拦截，退出码 2）')
    parser.add_argument('--max-report-items', type=int, default=40,
                        help='控制台摘要中每类条目上限（0=全部，默认 40）')
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if not 0.1 <= args.time_limit_s <= MAX_TIME_LIMIT_S:
        print(f'--time-limit-s must be within 0.1..{MAX_TIME_LIMIT_S:.0f}', file=sys.stderr)
        return 2
    if not 0.1 <= args.solver_time_limit_s <= 60.0:
        print('--solver-time-limit-s must be within 0.1..60', file=sys.stderr)
        return 2
    for path, label in ((args.plan, '--plan'), (args.bom, '--bom'), (args.mapping, '--mapping')):
        if not path.is_file():
            print(f'{label} not found: {path}', file=sys.stderr)
            return 2
    if args.day is not None:
        bad_days = sorted({value for value in args.day if value < 1})
        if bad_days:
            print(f'--day accepts day_index >= 1; got {bad_days}', file=sys.stderr)
            return 2
    selected_days = None if args.day is None else sorted(set(args.day))
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    steps = Steps()
    budget = float(args.time_limit_s)

    hashes_before = {
        'plan': sha256_file(args.plan),
        'bom': sha256_file(args.bom),
        'process_note': 'process workbook is not read by this compiler',
    }

    mapping, error = steps.run('load-mapping', lambda: load_mapping(args.mapping))
    if error is not None:
        print(json.dumps({'steps': steps.items}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2

    case_sheets = [entry['sheet'] for entry in mapping.plan_sheets]
    if args.case:
        wanted = {entry['case_id'] for entry in mapping.plan_sheets if entry['case_id'] in set(args.case)}
        if not wanted:
            print(f'--case {args.case} matches no case_id in the mapping', file=sys.stderr)
            return 2
        selected = {entry['case_id']: entry for entry in mapping.plan_sheets if entry['case_id'] in wanted}
        mapping.plan_sheets = list(selected.values())
        case_sheets = [entry['sheet'] for entry in mapping.plan_sheets]

    plan, error = steps.run('parse-plan', lambda: parse_plan(str(args.plan), case_sheets), budget_s=budget)
    if error is not None:
        print(json.dumps({'steps': steps.items}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    bom, error = steps.run('parse-bom', lambda: parse_bom(str(args.bom), mapping.bom_sheets), budget_s=budget)
    if error is not None:
        print(json.dumps({'steps': steps.items}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    if not plan['sheets']:
        print(f"no plan sheet matched {case_sheets}; check mapping.plan.sheets[].sheet", file=sys.stderr)
        return 2

    problems = validate_against_sources(mapping, plan, bom)
    steps.add('validate-mapping', '失败' if problems else '已通过',
              f'{len(problems)} problem(s)' if problems else 'anchors and BOM codes match the sources',
              {'problems': _limit(problems, args.max_report_items)})
    if problems and not args.allow_source_mismatch:
        _json_write(out / 'mapping-problems.json', {'problems': problems})
        print(json.dumps({'steps': steps.items, 'problems': _limit(problems, args.max_report_items)},
                         ensure_ascii=False, indent=2, default=str), file=sys.stderr)
        return 2

    compiled, error = steps.run('compile-inputs',
                                lambda: compile_inputs(plan, bom, mapping, days=selected_days),
                                budget_s=budget)
    if error is not None:
        print(json.dumps({'steps': steps.items}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    if selected_days is not None:
        steps.add('day-filter', '已通过',
                  f'filtered_days={selected_days}',
                  {'filtered_days': selected_days,
                   'unmatched_requested_days': compiled['summary'].get('unmatched_requested_days', [])})
    _json_write(out / 'compiled-input.json', compiled)
    if args.dump_parsed:
        _json_write(out / 'parsed-plan.json', {
            'path': plan['path'], 'sha256': plan['sha256'],
            'sheets': [sheet.as_dict() for sheet in plan['sheets']],
        })
        _json_write(out / 'parsed-bom.json', {
            'path': bom['path'], 'sha256': bom['sha256'],
            'sheets': [
                {'name': entry['name'], 'state': entry['state'], 'skipped': entry['skipped'],
                 'node_count': len(entry['nodes']),
                 'nodes': [node.as_dict() for node in entry['nodes']],
                 'anomalies': [item.as_dict() for item in entry['anomalies']]}
                for entry in bom['sheets']
            ],
            'quantity_flags': parent_child_quantity_flags(bom),
        })

    blocking = [gap for gap in compiled['gaps'] if gap['code'] in (
        'plan_row_missing', 'bom_target_missing', 'bom_l2_missing', 'bom_target_branch_mismatch',
        'car_scope_conflict')]
    # Quantity/unit gaps are expected outputs of a historical source, not a run failure:
    # they must block the *snapshot*, which they do by keeping the candidate incomplete.
    steps.add('gap-gate', '失败' if blocking else '已通过',
              f'{len(blocking)} blocking gap(s), {len(compiled["gaps"])} total '
              f'(quantity/unit gaps are reported, never zero-filled)',
              {'blocking': _limit(blocking, args.max_report_items),
               'gap_codes': compiled['summary']['gap_codes']})

    snapshot_payload = None
    solve_payload = None
    if args.emit_snapshot or args.solve:
        if args.synthetic_overlay is None:
            reason = ('no --synthetic-overlay: real candidates lack a bound business location, clock time, '
                      'load mass and resource pool, so a plant_transport snapshot cannot be compiled. '
                      f'Blocking gaps: {[gap["code"] for gap in compiled["gaps"]][:8]}')
            steps.add('snapshot-gate', '失败', reason)
            print(json.dumps({'blocked': True, 'reason': reason, 'gap_codes': compiled['summary']['gap_codes'],
                              'steps': steps.items}, ensure_ascii=False, indent=2), file=sys.stderr)
            _json_write(out / 'snapshot-blocked.json', {
                'blocked': True, 'reason': reason,
                'gap_codes': compiled['summary']['gap_codes'],
                'gaps': compiled['gaps'],
            })
            return 3
        overlay, error = steps.run('load-overlay', lambda: load_overlay(args.synthetic_overlay))
        if error is not None:
            print(json.dumps({'steps': steps.items}, ensure_ascii=False, indent=2), file=sys.stderr)
            return 3
        case_ids = [entry['case_id'] for entry in mapping.plan_sheets]
        raw, error = steps.run('build-snapshot-spec', lambda: build_raw_snapshot(overlay, mapping, compiled, case_ids))
        if error is not None:
            print(json.dumps({'steps': steps.items}, ensure_ascii=False, indent=2), file=sys.stderr)
            return 3
        raw_spec, sidecar = raw
        _json_write(out / 'snapshot-raw.json', raw_spec)
        from plant_problem import compile_plant_problem

        snapshot, error = steps.run('compile-plant-problem', lambda: compile_plant_problem(raw_spec), budget_s=budget)
        if error is not None:
            print(json.dumps({'steps': steps.items}, ensure_ascii=False, indent=2), file=sys.stderr)
            return 4
        _json_write(out / 'snapshot.json', snapshot)
        _json_write(out / 'snapshot-provenance.json', sidecar)
        steps.add('snapshot-scenario', '已通过' if snapshot.get('scenario_kind') == 'synthetic' else '失败',
                  f"scenario_kind={snapshot.get('scenario_kind')}", {'problem_id': snapshot.get('problem_id')})
        _json_write(out / 'snapshot-digest.json', {
            'problem_id': snapshot.get('problem_id'),
            'input_hash': snapshot.get('input_hash'),
            'scenario_kind': snapshot.get('scenario_kind'),
            'task_count': len(snapshot.get('tasks', [])),
            'location_count': len(snapshot.get('locations', [])),
            'vehicle_count': len(snapshot.get('vehicles', [])),
            'tool_count': len(snapshot.get('carrier_tools', [])),
            'routing_count': len(snapshot.get('routing', [])),
        })
        snapshot_payload = {'problem_id': snapshot.get('problem_id'), 'input_hash': snapshot.get('input_hash')}
        if args.solve:
            solve_payload = _solve(snapshot, mapping, steps, args, out, budget)
            if solve_payload is None:
                print(json.dumps({'steps': steps.items}, ensure_ascii=False, indent=2), file=sys.stderr)
                return 4

    hashes_after = {
        'plan': sha256_file(args.plan),
        'bom': sha256_file(args.bom),
    }
    unchanged = hashes_before['plan'] == hashes_after['plan'] and hashes_before['bom'] == hashes_after['bom']
    steps.add('source-immutable', '已通过' if unchanged else '失败',
              'SHA-256 before == after' if unchanged else 'source workbook changed during the run',
              {'before': hashes_before, 'after': hashes_after})
    if args.hash_sources:
        _json_write(out / 'source-hashes.json', {
            'before': hashes_before,
            'after': hashes_after,
            'unchanged': unchanged,
            'baseline_reference': 'checks/input-review-20261130/inputs-extracted.json',
        })

    summary = _summary(compiled, limit=args.max_report_items)
    report = {
        'steps': steps.items,
        'summary': summary,
        'snapshot': snapshot_payload,
        'solve': solve_payload,
        'outputs': {
            'compiled': str(out / 'compiled-input.json'),
            'parsed_plan': str(out / 'parsed-plan.json') if args.dump_parsed else None,
            'parsed_bom': str(out / 'parsed-bom.json') if args.dump_parsed else None,
            'snapshot': str(out / 'snapshot.json') if snapshot_payload else None,
            'snapshot_raw': str(out / 'snapshot-raw.json') if snapshot_payload else None,
            'snapshot_provenance': str(out / 'snapshot-provenance.json') if snapshot_payload else None,
            'solve_result': str(out / 'solve-result.json') if solve_payload else None,
            'audit': str(out / 'audit.json') if solve_payload else None,
            'source_hashes': str(out / 'source-hashes.json') if args.hash_sources else None,
        },
    }
    _json_write(out / 'run-summary.json', report)
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    failed = [item for item in steps.items if item['status'] in ('失败', '超时')]
    return 0 if not failed else 4


def _solve(snapshot: dict, mapping, steps: Steps, args, out: Path, budget: float) -> dict | None:
    import solvers
    from plant_validation import audit

    options = {'engine': args.engine, 'time_limit_s': float(args.solver_time_limit_s),
               'seed': 0, 'num_workers': 1}
    result, error = steps.run('solve', lambda: solvers.solve(snapshot, options), budget_s=budget)
    if error is not None:
        return None
    _json_write(out / 'solve-result.json', result)
    status = result.get('status')
    ok_status = status in ('FEASIBLE', 'PROVEN_OPTIMAL')
    steps.add('solve-status', '已通过' if ok_status else '失败', f'status={status}',
              {'run_id': result.get('run_id'), 'elapsed_s': result.get('elapsed_s')})
    report, events, objective = audit(snapshot, result.get('actions', []))
    _json_write(out / 'audit.json', {
        'valid': report.get('valid'),
        'violations': report.get('violations'),
        'recomputed_objective': objective,
        'reported_objective': result.get('objective'),
        'task_event_count': len(events),
    })
    steps.add('independent-audit', '已通过' if report.get('valid') else '失败',
              f"valid={report.get('valid')} violations={len(report.get('violations') or [])}",
              {'violations': _limit(report.get('violations') or [], args.max_report_items),
               'recomputed_objective': objective})
    if not ok_status or not report.get('valid'):
        return {'status': status, 'valid': report.get('valid')}
    return {'status': status, 'run_id': result.get('run_id'),
            'objective': result.get('objective'), 'valid': report.get('valid'),
            'scenario_kind': result.get('scenario_kind')}


if __name__ == '__main__':
    sys.exit(main())
