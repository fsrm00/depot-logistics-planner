"""Bounded child-process runner and interpreter discovery (Layer 1: core)."""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import signal
import subprocess
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def project_python(root: Path = ROOT) -> Path:
    python = Path(root) / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    if not python.is_file():
        raise RuntimeError('当前工作树缺少 .venv；请用明确的 CPython 执行 tools/prepare_environment.py')
    return python


def run_recorded(
    name: str,
    command: list[str],
    timeout: int,
    directory: Path | None = None,
    extra_env: dict[str, str] | None = None,
    cancel_event=None,
    root: Path = ROOT,
) -> dict:
    if timeout <= 0:
        raise ValueError('timeout 必须大于 0')
    root_path = Path(root).resolve()
    override = os.environ.get('DSH_CHECKS_ROOT')
    logs = Path(directory) if directory else (Path(override) if override else root_path / 'checks')
    logs.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    stem = f'{name}_{stamp}_{uuid4().hex[:6]}'
    log_path = logs / f'{stem}.log'
    result_path = logs / f'{stem}_result.json'
    started = time.perf_counter()
    result = dict(
        command=[str(value) for value in command],
        cwd=str(root_path),
        pid=None,
        start=datetime.datetime.now().astimezone().isoformat(),
        timeout_seconds=timeout,
        timed_out=False,
        exit_code=None,
        log=str(log_path),
    )
    temporary = root_path / '.cache' / 'tmp'
    try:
        temporary.mkdir(parents=True, exist_ok=True)
        probe = temporary / '.write_probe'
        probe.write_text('x', encoding='utf-8')
        probe.unlink()
    except OSError:
        fallback = os.environ.get('TEMP') or os.environ.get('TMP')
        temporary = Path(fallback) / 'dsh-checks' / uuid4().hex[:8] if fallback else root_path / '.cache' / 'tmp'
        try:
            temporary.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    environment = dict(
        os.environ,
        PYTHONUTF8='1',
        PYTHONUNBUFFERED='1',
        TEMP=str(temporary),
        TMP=str(temporary),
        PIP_CACHE_DIR=str(root_path / '.cache' / 'pip'),
    )
    environment.update(extra_env or {})
    process = None
    with log_path.open('wb') as log:
        try:
            options = (
                dict(creationflags=subprocess.CREATE_NO_WINDOW)
                if os.name == 'nt'
                else dict(start_new_session=True)
            )
            process = subprocess.Popen(
                result['command'],
                cwd=root_path,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=environment,
                **options,
            )
            result['pid'] = process.pid
            try:
                if cancel_event is None:
                    process.wait(timeout=timeout)
                else:
                    deadline = time.monotonic() + timeout
                    while process.poll() is None:
                        if cancel_event.is_set():
                            result['cancelled'] = True
                            raise subprocess.TimeoutExpired(command, timeout)
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(command, timeout)
                        try:
                            process.wait(timeout=min(0.25, remaining))
                        except subprocess.TimeoutExpired:
                            pass
            except subprocess.TimeoutExpired:
                result['timed_out'] = not result.get('cancelled', False)
                diagnostic = dict(result, elapsed_seconds=round(time.perf_counter() - started, 3))
                (logs / f'{stem}_timeout.json').write_text(
                    json.dumps(diagnostic, ensure_ascii=False, indent=2), encoding='utf-8'
                )
                try:
                    if os.name == 'nt':
                        cleanup = subprocess.run(
                            ['taskkill', '/PID', str(process.pid), '/T', '/F'],
                            timeout=10,
                            stdout=log,
                            stderr=subprocess.STDOUT,
                        )
                        result['cleanup_exit_code'] = cleanup.returncode
                    else:
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired) as error:
                    result['cleanup_error'] = str(error)
            result['exit_code'] = process.poll()
        except OSError as error:
            result['startup_error'] = f'{type(error).__name__}: {error}'
            log.write((result['startup_error'] + '\n').encode('utf-8'))
        finally:
            result.update(
                end=datetime.datetime.now().astimezone().isoformat(),
                elapsed_seconds=round(time.perf_counter() - started, 3),
            )
            result['status'] = (
                '已取消'
                if result.get('cancelled')
                else '超时'
                if result['timed_out']
                else ('已通过' if result['exit_code'] == 0 else '失败')
            )
            result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return result


def succeeded(result: dict) -> bool:
    return result['exit_code'] == 0 and not result['timed_out'] and not result.get('cancelled', False)
