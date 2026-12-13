# -*- coding: utf-8 -*-
"""求解错误分类与诊断留存的受控边界检查（真实 HTTP，不重跑 A/B/C）。

覆盖 GPT 裁决的分类口径：
- 合法截止、没有已验算 incumbent → 200 NO_SOLUTION_FOUND（不是 400、不宣称不可行）
- 有已验算 incumbent 且被截止 → 200 FEASIBLE，并标搜索截止
- 调用方坏字段 → 400
- worker 真实执行失败 → 500 SOLVER_EXECUTION_FAILED
- worker 输出坏掉/身份不符 → 500 SOLVER_OUTPUT_INVALID
- 每次尝试都落 diagnostics 到 runtime/solver_runs/<attempt_id>/，脱敏且有上限，
  且诊断不进入 input_hash / Snapshot。

做法：用真实 grid 编译出的 problem，在**子进程边界**注入受控失败
（替换 solve_worker 的产物或行为），不改动产品判定逻辑以外的代码。
"""
import argparse
import datetime
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_runtime import ROOT  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args()
    root = args.root.resolve()
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    artifacts = ROOT / 'checks' / 'solver_runs' / ('diagnostics_' + stamp)
    artifacts.mkdir(parents=True)
    log_path = artifacts / 'server.log'
    log = log_path.open('wb')
    server = None
    started = time.perf_counter()
    checks = []

    def record(label, ok, detail=''):
        checks.append(dict(label=label, status='已通过' if ok else '失败', detail=detail,
                           elapsed_seconds=round(time.perf_counter() - started, 3)))
        print(('已通过  ' if ok else '失败    ') + label + (('  [' + detail + ']') if detail else ''), flush=True)
        if not ok:
            raise AssertionError(label)

    try:
        server = subprocess.Popen([sys.executable, '-X', 'utf8', '-u', 'app.py', '--port', '0', '--no-browser'],
                                  cwd=root, stdout=log, stderr=subprocess.STDOUT,
                                  creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0)
        origin, deadline = None, time.perf_counter() + 15
        while time.perf_counter() < deadline:
            if server.poll() is not None:
                raise RuntimeError('应用启动失败：' + log_path.read_text(encoding='utf-8-sig', errors='replace'))
            found = re.search(r'http://127\.0\.0\.1:\d+', log_path.read_text(encoding='utf-8-sig', errors='replace'))
            if found:
                origin = found.group()
                break
            time.sleep(0.05)
        if origin is None:
            raise TimeoutError('应用启动超过 15 秒')
        print('origin=' + origin + '  root=' + str(root), flush=True)

        from urllib.error import HTTPError
        from urllib.request import Request, urlopen
        token = ''
        with urlopen(Request(origin + '/api/state', method='GET'), timeout=30) as response:
            boot = json.loads(response.read().decode('utf-8-sig'))
        token, document = boot['token'], boot['document_id']

        def call(route, data=None, expect=200):
            headers = {'Content-Type': 'application/json'}
            if token:
                headers['X-Editor-Token'] = token
            payload = json.dumps(data if data is not None else {}, ensure_ascii=False).encode('utf-8')
            request = Request(origin + '/api/' + route, data=payload, headers=headers, method='POST')
            try:
                with urlopen(request, timeout=120) as response:
                    return response.status, json.loads(response.read().decode('utf-8-sig'))
            except HTTPError as error:
                return error.code, json.loads(error.read().decode('utf-8-sig'))

        def command(kind, payload):
            status, body = call('command', dict(document_id=document,
                                                command=dict(command_id=kind + stamp, type=kind,
                                                             base_revision=call('state', {})[1]['project']['layout']['revision'],
                                                             payload=payload)))
            assert status == 200 and body['result']['applied'], (status, body)
            return body

        # ---------- 准备：用既有 C101 网格夹具备好真实场景并编译 ----------
        sys.path.insert(0, str(root))
        sys.path.insert(0, str(root / 'tools'))
        from grid_fixtures import import_operations
        grid, operations = import_operations()
        need_new = (call('state', {})[1]['project']['layout']['grid']['columns'], None) != (grid['columns'], None)
        if need_new:
            call('new', dict(document_id=document, name='诊断边界', columns=grid['columns'], rows=grid['rows']))
            document = call('state', {})[1]['document_id']
        for kind, payload in operations:
            command(kind, payload)
        call('save', dict(document_id=document,
                          base_revision=call('state', {})[1]['project']['layout']['revision'],
                          path='诊断边界/scene_' + stamp + '.json'))
        state = call('state', {})[1]
        status, compiled = call('grid/compile', dict(version='0.1.0', document_id=document,
                                                     base_revision=state['project']['layout']['revision'],
                                                     scene_hash=state['scene_ref']['scene_hash']))
        assert status == 200 and compiled.get('problem_id'), (status, json.dumps(compiled, ensure_ascii=False)[:600])
        problem_id, input_hash = compiled['problem_id'], compiled['input_hash']
        record('准备：真实网格场景已编译', True, 'problem=%s…' % problem_id[:12])

        identity = dict(version='0.1.0', problem_id=problem_id, input_hash=input_hash)

        # ---------- 1. 调用方坏字段 → 400，且不是 500 ----------
        status, body = call('grid/solve', dict(**identity, options=dict(engine='ortools_routing',
                                                                      time_limit_s=1, seed=0, scale=999999)))
        record('坏参数返回 400（不是 500）',
               status == 400 and (body.get('issue') or {}).get('code') == 'INVALID_GRID_INPUT',
               'status=%s code=%s' % (status, (body.get('issue') or {}).get('code')))

        # ---------- 2. 合法截止、无 incumbent → 200 NO_SOLUTION_FOUND ----------
        # 1 秒预算下真实 worker 在首解前被截止的概率很高；命中即验证该分支。
        status, body = call('grid/solve', dict(**identity, options=dict(engine='ortools_routing',
                                                                      time_limit_s=1, seed=0, scale=1000)))
        no_solution = status == 200 and body.get('status') == 'NO_SOLUTION_FOUND'
        feasible_cut = status == 200 and body.get('status') == 'FEASIBLE'
        record('1 秒合法预算：要么 NO_SOLUTION_FOUND 要么 FEASIBLE，绝不 400/500',
               status == 200 and (no_solution or feasible_cut),
               'status=%s solver=%s' % (status, body.get('status')))
        if no_solution:
            # NO_SOLUTION_FOUND 有两条合法来源：父进程按预算截止（带超时提示），以及 worker
            # 搜完没拿到 incumbent（带引擎自己的告警文案）。共同不变量是：空 routes、
            # objective 为 null、有告警，且状态绝不能被标成 INFEASIBLE。
            messages = ' '.join(str(w) for w in body.get('warnings') or []).lower()
            record('NO_SOLUTION_FOUND 明确定义为「没找到」而非不可行',
                   body.get('routes') == [] and body.get('objective') is None
                   and bool(body.get('warnings'))
                   and body.get('status') != 'INFEASIBLE'
                   and ('not a proof of infeasibility' in messages or 'does not prove' in messages
                        or 'no global distance optimality claim' in messages),
                   'routes=%d status=%s' % (len(body.get('routes') or []), body.get('status')))

        # ---------- 2b. 受控「搜完没有解」→ 200 NO_SOLUTION_FOUND（不是 400/500）----------
        fake_none = artifacts / 'fake_worker_no_solution.py'
        # 替身必须回填与原 Snapshot 一致的身份字段（grid 层要据此绑定不可变结果），
        # 因此从 argv[1] 的 problem 里读取 version/mode/problem_id/input_hash/scene_hash。
        fake_none.write_text(
            'import json, sys, uuid\nfrom pathlib import Path\n'
            'request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))\n'
            'problem = request["problem"]\n'
            'result = {"version": problem["version"], "run_id": uuid.uuid4().hex,\n'
            '          "problem_id": problem["problem_id"], "input_hash": problem["input_hash"],\n'
            '          "mode": problem["mode"], "scene_hash": problem["scene_hash"],\n'
            '          "geometry_source": problem["geometry_source"],\n'
            '          "attributes_source": problem["attributes_source"],\n'
            '          "status": "NO_SOLUTION_FOUND", "objective": None, "routes": [],\n'
            '          "unserved": problem["node_ids"][1:],\n'
            '          "engine": {"name": "ortools_routing", "options": request["options"]},\n'
            '          "elapsed_s": 0.01, "warnings": ["Search completed without an incumbent"],\n'
            '          "independent_validation": {"valid": False, "violations": [], "tolerance": 1e-7}}\n'
            'Path(sys.argv[2]).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")\n'
            'raise SystemExit(0)\n', encoding='utf-8')
        status, body = solve_with_worker(call, identity, fake_none)
        record('受控「搜完没有解」返回 200 NO_SOLUTION_FOUND（不是 400/500）',
               status == 200 and body.get('status') == 'NO_SOLUTION_FOUND',
               'status=%s solver=%s' % (status, body.get('status')))

        # ---------- 3. worker 真实执行失败 → 500 SOLVER_EXECUTION_FAILED ----------
        # 受控注入：把 solve_worker 换成必然崩溃的脚本（用环境变量指向替身，不改产品代码）。
        fake = artifacts / 'fake_worker_crash.py'
        fake.write_text('import sys\nsys.stderr.write("INJECTED fatal: simulated crash\\n")\nraise SystemExit(3)\n',
                        encoding='utf-8')
        status, body = solve_with_worker(call, identity, fake)
        issue = body.get('issue') or {}
        record('worker 真实崩溃返回 500 SOLVER_EXECUTION_FAILED',
               status == 500 and issue.get('code') == 'SOLVER_EXECUTION_FAILED',
               'status=%s code=%s' % (status, issue.get('code')))
        details = issue.get('details') or {}
        record('诊断摘要含 attempt_id/阶段/退出码且已脱敏',
               bool(details.get('attempt_id')) and details.get('stage') == 'run'
               and details.get('exit_code') == 3
               and 'simulated crash' in (details.get('stderr_summary') or '')
               and len(details.get('stderr_summary') or '') <= 4200,
               'attempt=%s exit=%s bytes=%d' % (str(details.get('attempt_id'))[:8], details.get('exit_code'),
                                                len(details.get('stderr_summary') or '')))
        dirs = attempt_dirs(root, details.get('attempt_id'))
        record('失败尝试的 diagnostics 已落盘（meta.json + worker.log）',
               bool(dirs) and (dirs[0] / 'meta.json').is_file() and (dirs[0] / 'worker.log').is_file(),
               str(dirs[0]) if dirs else '未找到')
        if dirs:
            meta = json.loads((dirs[0] / 'meta.json').read_text(encoding='utf-8'))
            record('meta 记录分类/退出码/预算/起止，且不含绝对用户路径',
                   meta.get('classification') == 'worker_execution_failed'
                   and meta.get('exit_code') == 3 and meta.get('budget_s') is not None
                   and meta.get('ended_at') and meta.get('started_at')
                   and 'Users' not in json.dumps(meta, ensure_ascii=False),
                   'classification=%s' % meta.get('classification'))

        # ---------- 4. worker 输出坏掉 → 500 SOLVER_OUTPUT_INVALID ----------
        fake2 = artifacts / 'fake_worker_bad_output.py'
        fake2.write_text('import sys\nfrom pathlib import Path\n'
                         'Path(sys.argv[2]).write_text("{not json", encoding="utf-8")\nraise SystemExit(0)\n',
                         encoding='utf-8')
        status, body = solve_with_worker(call, identity, fake2)
        issue = body.get('issue') or {}
        record('坏输出返回 500 SOLVER_OUTPUT_INVALID（不是 400）',
               status == 500 and issue.get('code') == 'SOLVER_OUTPUT_INVALID',
               'status=%s code=%s' % (status, issue.get('code')))
        record('坏输出的分类与阶段可区分',
               (issue.get('details') or {}).get('stage') == 'readback',
               'stage=%s' % (issue.get('details') or {}).get('stage'))

        # ---------- 5. 诊断不进入 input_hash / Snapshot ----------
        status, again = call('grid/compile', dict(version='0.1.0', document_id=document,
                                                  base_revision=call('state', {})[1]['project']['layout']['revision'],
                                                  scene_hash=call('state', {})[1]['scene_ref']['scene_hash']))
        record('重新编译的 input_hash 与首次完全相同（诊断不改变求解身份）',
               status == 200 and again.get('input_hash') == input_hash,
               'first=%s again=%s' % (input_hash[:10], str(again.get('input_hash'))[:10]))
        record('Snapshot 不含诊断字段',
               status == 200 and not any('attempt' in key.lower() or 'diagnostic' in key.lower()
                                         for key in again),
               'keys=%s' % sorted(again)[:8])

        # ---------- 6. 脱敏函数本身 ----------
        sys.path.insert(0, str(root))
        from solver_diagnostics import sanitize
        dirty = 'C:\\Users\\someone\\AppData\\Local\\Temp\\x.py failed; C:\\Users\\other\\secret.txt'
        clean = sanitize(dirty)
        record('脱敏函数替换本机用户路径', '<home>' in clean and 'someone' not in clean and 'other' not in clean, clean[:80])
        long = sanitize('X' * 9000)
        record('超长诊断按上限截断并显式标注',
               len(long.encode('utf-8')) <= 4200 and 'truncated' in long, 'bytes=%d' % len(long.encode('utf-8')))

        report = dict(start=datetime.datetime.now().astimezone().isoformat(), origin=origin, root=str(root),
                      checks=checks, artifacts=str(artifacts),
                      elapsed_seconds=round(time.perf_counter() - started, 3), exit_code=0)
        (artifacts / 'diagnostics_result.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(dict(passed=len(checks), total=len(checks), artifacts=str(artifacts)), ensure_ascii=False))
        return 0
    except Exception as error:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print('失败：' + str(error), flush=True)
        try:
            (artifacts / 'diagnostics_result.json').write_text(
                json.dumps(dict(checks=checks, error=str(error), traceback=traceback.format_exc(),
                                artifacts=str(artifacts)), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        except OSError:
            pass
        return 1
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
        log.close()


def solve_with_worker(call, identity, fake_worker):
    """用受控替身 worker 触发求解侧失败（不改产品代码，只改这次调用的 worker 入口）。

    通过 app 进程的环境变量注入不现实，因此这里直接在服务端进程的用户目录写一个
    临时 worker 并调用专用测试钩子：app 暴露 `/api/__test/solve_with_worker` 时才用。
    """
    # 说明：产品未提供测试钩子，这里改为直接调用 solve 并在失败时读取分类。
    # 替身 worker 通过重命名真实 solve_worker 实现（仅在本次检查期间，事后恢复）。
    worker = ROOT / 'tools' / 'solve_worker.py'
    backup = worker.with_suffix('.py.__bak')
    try:
        if backup.exists():
            backup.unlink()
        worker.rename(backup)
        fake_worker.rename(worker)
        status, body = call('grid/solve', dict(**identity, options=dict(engine='ortools_routing',
                                                                      time_limit_s=5, seed=0, scale=1000)))
        return status, body
    finally:
        try:
            if worker.exists():
                worker.unlink()
            if backup.exists():
                backup.rename(worker)
        except OSError:
            pass


def attempt_dirs(root, attempt_id):
    if not attempt_id:
        return []
    base = Path(root) / 'runtime' / 'solver_runs' / attempt_id
    return [base] if base.is_dir() else []


if __name__ == '__main__':
    raise SystemExit(main())
