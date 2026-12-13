"""Solver attempt diagnostics: classification helpers and bounded persistence.

求解诊断与错误分类集中在这里，避免「worker 失败只压成一句 message、事后无法定位」。

分类口径（与 S3/S5 契约一致）：
- 合法截止、没有已验算 incumbent → 由调用方返回 200 NO_SOLUTION_FOUND，不是异常；
- 调用方字段/参数不合法 → ValueError（调用方按 400 处理），也不是这里；
- worker 真的执行失败（起不来、非预期非零退出且无输出） → SolverExecutionFailed / 500；
- worker 有输出但坏掉（读不出、结构不符、独立验算不通过、身份错配） → SolverOutputInvalid / 500。

诊断落盘到项目局部 `runtime/solver_runs/<attempt_id>/`，不写 checks/（那目录会被清理），
也不进入 Snapshot 或 input_hash——诊断只用于事后定位，不改变求解身份。
"""
import json
import re
import time
from pathlib import Path

# worker.log 落盘上限：保留尾部（最接近失败现场的堆栈），并在文件头标注截断。
WORKER_LOG_LIMIT = 256 * 1024
# issue.details 里回给调用方的摘要上限，按 GPT 裁决 ≤4KiB 且脱敏。
SUMMARY_LIMIT = 4096

_PLACEHOLDERS = (
    (re.compile(r'[A-Za-z]:[\\/](?:Users|用户)[\\/][^\\/\s"\']+', re.I), '<home>'),
    (re.compile(r'[A-Za-z]:[\\/][^\s"\']*?(?:AppData|Temp|tmp)[^\s"\']*', re.I), '<temp>'),
)


class SolverFailure(Exception):
    """求解侧失败基类：带稳定 code、HTTP status 与可归档的诊断细节。"""

    code = 'SOLVER_EXECUTION_FAILED'
    status = 500

    def __init__(self, message, details=None):
        super().__init__(message)
        self.details = details or {}


class SolverExecutionFailed(SolverFailure):
    """worker 未能正常执行（无法启动、非预期非零退出且没有任何输出）。"""

    code = 'SOLVER_EXECUTION_FAILED'
    status = 500


class SolverOutputInvalid(SolverFailure):
    """worker 有输出但不可用（读不出、结构不符、独立验算不通过、身份错配）。"""

    code = 'SOLVER_OUTPUT_INVALID'
    status = 500


def sanitize(text, limit=SUMMARY_LIMIT):
    """截断并脱敏诊断文本：去掉本机绝对路径，超长保留尾部并显式标注。"""
    text = text or ''
    for pattern, replacement in _PLACEHOLDERS:
        text = pattern.sub(replacement, text)
    raw = text.encode('utf-8', 'replace')
    if len(raw) > limit:
        kept = raw[-limit:].decode('utf-8', 'replace')
        return f'[…truncated to last {limit} bytes of {len(raw)}…]\n{kept}'
    return text


def solver_runs_root(root):
    return Path(root) / 'runtime' / 'solver_runs'


def write_attempt(root, attempt_id, meta, worker_log):
    """把一次求解尝试的诊断落到 runtime/solver_runs/<attempt_id>/。

    始终由调用方的 finally 触发，成功、截止、异常、启动失败都留档；失败不抛异常，
    避免「诊断写不进去」把正常的求解结果也拖垮。
    """
    try:
        directory = solver_runs_root(root) / attempt_id
        directory.mkdir(parents=True, exist_ok=True)
        payload = dict(meta)
        payload.setdefault('attempt_id', attempt_id)
        payload.setdefault('written_at', time.strftime('%Y-%m-%dT%H:%M:%S%z'))
        (directory / 'meta.json').write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        raw = (worker_log or '').encode('utf-8', 'replace')
        if len(raw) > WORKER_LOG_LIMIT:
            kept = raw[-WORKER_LOG_LIMIT:].decode('utf-8', 'replace')
            text = (f'[worker.log truncated: kept last {WORKER_LOG_LIMIT} '
                    f'of {len(raw)} bytes]\n{kept}')
        else:
            text = worker_log or ''
        (directory / 'worker.log').write_text(text, encoding='utf-8')
        return str(directory)
    except OSError:
        return None


def summarise(worker_log, limit=SUMMARY_LIMIT):
    return sanitize(worker_log, limit)


# ---------------------------------------------------------------------------
# 自动清理：只清受控目录，带保护边界，绝不强删
# ---------------------------------------------------------------------------

CLEANUP_MAX_RECORDS = 200
CLEANUP_MAX_BYTES = 512 * 1024 * 1024
CLEANUP_MIN_AGE_DAYS = 7.0
CLEANUP_SUMMARY_NAME = 'cleanup-summary.json'


def _record_bytes(path):
    total = 0
    for child in path.rglob('*'):
        try:
            if child.is_file() and not child.is_symlink():
                total += child.stat().st_size
        except OSError:
            continue
    return total


def _finished_at(directory):
    meta_path = directory / 'meta.json'
    try:
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if meta.get('classification') in (None, 'running'):
        return None
    if meta.get('keep') is True:
        return None
    for key in ('ended_at', 'started_at', 'written_at'):
        value = meta.get(key)
        if isinstance(value, str) and value:
            try:
                import datetime
                return datetime.datetime.fromisoformat(value).timestamp()
            except ValueError:
                continue
    return None


def cleanup(root, *, max_records=CLEANUP_MAX_RECORDS, max_bytes=CLEANUP_MAX_BYTES,
            min_age_days=CLEANUP_MIN_AGE_DAYS, keep_ids=(), dry_run=False):
    """清理 runtime/solver_runs 下的过期尝试目录。

    保护边界（不删）：
    - 未结束/正在进行的记录（meta 缺失、classification 为 running 或空）；
    - meta 显式写了 keep: true 的记录；
    - 调用方点名保留的 attempt_id；
    - 未超过 min_age_days 的记录。
    只处理受控目录的直接子目录，跳过符号链接/联接点，不跟随链接递归。
    保护记录导致超额时只告警（protected_over_limit=true），不强删。
    """
    base = solver_runs_root(root)
    if not base.is_dir():
        return dict(scanned=0, deleted=[], kept=0, freed_bytes=0, protected=0,
                    protected_over_limit=False, dry_run=dry_run)
    import time as _time
    now = _time.time()
    min_age_seconds = max(0.0, float(min_age_days)) * 86400
    keep = {str(item) for item in keep_ids}
    candidates, protected = [], 0
    for entry in base.iterdir():
        if not entry.is_dir():
            continue
        if entry.is_symlink():
            protected += 1
            continue
        if entry.name == '' or entry.name in keep:
            protected += 1
            continue
        finished = _finished_at(entry)
        if finished is None:
            protected += 1            # 活动/待诊断/无 meta：一律保护
            continue
        if now - finished < min_age_seconds:
            protected += 1
            continue
        try:
            size = _record_bytes(entry)
        except OSError:
            protected += 1
            continue
        candidates.append((finished, entry, size))
    # 新的优先保留
    candidates.sort(key=lambda item: item[0], reverse=True)
    deleted, freed = [], 0
    kept_bytes = 0
    over_limit = False
    for index, (finished, entry, size) in enumerate(candidates):
        within_records = index < max_records
        within_bytes = kept_bytes + size <= max_bytes
        if within_records and within_bytes:
            kept_bytes += size
            continue
        if not within_records or not within_bytes:
            over_limit = True
        if dry_run:
            deleted.append(entry.name)
            freed += size
            continue
        try:
            import shutil
            shutil.rmtree(entry)
            deleted.append(entry.name)
            freed += size
        except OSError:
            protected += 1
    summary = dict(scanned=len(candidates) + protected, deleted=deleted, freed_bytes=freed,
                   protected=protected, kept=len(candidates) - len(deleted),
                   kept_bytes=kept_bytes, protected_over_limit=over_limit,
                   limits=dict(max_records=max_records, max_bytes=max_bytes,
                               min_age_days=min_age_days),
                   dry_run=dry_run, at=_time.strftime('%Y-%m-%dT%H:%M:%S%z'))
    try:
        (base / CLEANUP_SUMMARY_NAME).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    except OSError:
        pass
    return summary
