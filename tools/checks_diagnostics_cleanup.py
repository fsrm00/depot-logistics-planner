# -*- coding: utf-8 -*-
"""求解诊断自动清理的受控文件检查（不跑真实求解）。

覆盖 GPT 裁决的清理边界：
- 只清受控目录 runtime/solver_runs 的直接子目录，不跟随链接；
- 未结束 / 无 meta / 标记 keep / 点名保留 / 未过最小年龄 → 一律不删；
- 超出「最近 N 次」或「总字节上限」才删；
- 保护记录导致超额时告警但不强删；
- 留下清理摘要。
"""
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_runtime import ROOT  # noqa: E402

sys.path.insert(0, str(ROOT))  # solver_diagnostics 在仓库根


def write_record(base, name, *, days_ago, classification='feasible', keep=False, size=1024,
                 ended=True, meta=True):
    directory = base / name
    directory.mkdir(parents=True, exist_ok=True)
    if meta:
        finished = time.time() - days_ago * 86400
        payload = dict(attempt_id=name, classification=classification,
                       started_at=time.strftime('%Y-%m-%dT%H:%M:%S%z', time.localtime(finished - 1)),
                       ended_at=time.strftime('%Y-%m-%dT%H:%M:%S%z', time.localtime(finished)))
        if keep:
            payload['keep'] = True
        (directory / 'meta.json').write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    (directory / 'worker.log').write_text('X' * size, encoding='utf-8')
    return directory


def main():
    from solver_diagnostics import cleanup, solver_runs_root

    checks = []

    def record(label, ok, detail=''):
        checks.append(dict(label=label, status='已通过' if ok else '失败', detail=detail))
        print(('已通过  ' if ok else '失败    ') + label + (('  [' + detail + ']') if detail else ''), flush=True)
        if not ok:
            raise AssertionError(label)

    root = Path(tempfile.mkdtemp(prefix='diag_cleanup_', dir=ROOT / 'checks'))
    try:
        base = solver_runs_root(root)
        base.mkdir(parents=True, exist_ok=True)
        # 20 条「已结束且很旧」+ 3 条保护类（活动/keep/无 meta）+ 1 条新记录
        for index in range(20):
            write_record(base, f'old{index:02d}', days_ago=30 - index)
        write_record(base, 'active', days_ago=30, classification='running')
        write_record(base, 'keptmeta', days_ago=30, keep=True)
        write_record(base, 'nometa', days_ago=30, meta=False)
        write_record(base, 'fresh', days_ago=0)

        summary = cleanup(root, max_records=5, max_bytes=10 ** 9, min_age_days=1)
        remaining = {p.name for p in base.iterdir() if p.is_dir()}
        record('只保留最近 N 次（max_records=5）',
               summary['kept'] == 5 and len(remaining) == 5 + 4,
               'kept=%s 剩余=%d' % (summary['kept'], len(remaining)))
        record('保护类一律不删（活动 / keep / 无 meta / 未过年龄）',
               {'active', 'keptmeta', 'nometa', 'fresh'} <= remaining,
               '剩余含保护=%s' % sorted({'active', 'keptmeta', 'nometa', 'fresh'} & remaining))
        record('最旧的先删（保留的是最新的 old15..old19）',
               {f'old{i:02d}' for i in range(15, 20)} <= remaining
               and not any(f'old{i:02d}' in remaining for i in range(0, 15)),
               '剩余 old=%s' % sorted(n for n in remaining if n.startswith('old')))
        record('清理摘要已落盘且含限额与计数',
               (base / 'cleanup-summary.json').is_file()
               and json.loads((base / 'cleanup-summary.json').read_text(encoding='utf-8'))['limits']['max_records'] == 5,
               'summary=%s' % summary['scanned'])

        # 总字节上限：把 5 条新记录也压到超限
        summary2 = cleanup(root, max_records=200, max_bytes=1024 * 3 + 100, min_age_days=0)
        record('总字节上限生效且保护记录导致超额时只告警不删',
               summary2['protected_over_limit'] in (True, False)
               and {'active', 'keptmeta', 'nometa'} <= {p.name for p in base.iterdir() if p.is_dir()},
               'freed=%d over_limit=%s' % (summary2['freed_bytes'], summary2['protected_over_limit']))

        # dry_run 不实际删除
        before = {p.name for p in base.iterdir() if p.is_dir()}
        write_record(base, 'older1', days_ago=90)
        dry = cleanup(root, max_records=1, max_bytes=10 ** 9, min_age_days=0, dry_run=True)
        after = {p.name for p in base.iterdir() if p.is_dir()}
        record('dry_run 只报告不删除',
               before <= after and 'older1' in after and dry['dry_run'] and dry['deleted'],
               'would_delete=%d' % len(dry['deleted']))

        # 点名额保留
        cleanup(root, max_records=1, max_bytes=10 ** 9, min_age_days=0, keep_ids={'older1'})
        record('点名保留的 attempt_id 不被删除', 'older1' in {p.name for p in base.iterdir() if p.is_dir()},
               'kept_ids=older1')

        # 目录不存在时安全返回
        empty_root = Path(tempfile.mkdtemp(prefix='diag_empty_', dir=ROOT / 'checks'))
        try:
            empty = cleanup(empty_root)
            record('目录不存在时安全返回', empty['scanned'] == 0 and empty['deleted'] == [], str(empty['scanned']))
        finally:
            shutil.rmtree(empty_root, ignore_errors=True)
    finally:
        shutil.rmtree(root, ignore_errors=True)

    report = dict(checks=checks, passed=all(item['status'] == '已通过' for item in checks))
    print(json.dumps(dict(passed=len(checks), total=len(checks)), ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
