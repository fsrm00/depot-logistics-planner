# -*- coding: utf-8 -*-
"""任务可达性只读检查的验收（真实 HTTP）。

判据（GPT 裁决）：按任务真实起终点与接入格、在同一通行图上做**两点可达性**，
不能用最大连通块代替；明确区分 REACHABLE / UNREACHABLE / MISSING_REFERENCE /
UNKNOWN / UNSUPPORTED；不修改任务与资源，不进入求解。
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
    artifacts = ROOT / 'checks' / 'business_runs' / ('reachability_' + stamp)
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
        print('origin=' + origin, flush=True)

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
                with urlopen(request, timeout=60) as response:
                    return response.status, json.loads(response.read().decode('utf-8-sig'))
            except HTTPError as error:
                return error.code, json.loads(error.read().decode('utf-8-sig'))

        state = call('state', {})[1]
        document = state['document_id']
        grid = state['project']['layout']['grid']
        columns, rows = grid['columns'], grid['rows']

        def command(kind, payload):
            revision = call('state', {})[1]['project']['layout']['revision']
            status, body = call('command', dict(document_id=document,
                                                command=dict(command_id=kind + stamp, type=kind,
                                                             base_revision=revision, payload=payload)))
            assert status == 200 and body['result']['applied'], (kind, status, body)
            return body

        # ---------- 造布局：全铺地面，中间一道完整竖墙把左右隔断 ----------
        command('paint_terrain', dict(terrain_id='T_GROUND',
                                      cells=[dict(col=c, row=r) for c in range(columns) for r in range(rows)]))
        mid = columns // 2
        command('paint_terrain', dict(terrain_id='T_WALL',
                                      cells=[dict(col=mid, row=r) for r in range(rows)]))
        record('布局准备：{}×{} 地面 + 中间整列墙隔断'.format(columns, rows), True, 'wall_col=%d' % mid)

        # ---------- 建业务：两个位置分居墙两侧 + 第三位置贴墙 ----------
        biz = call('business/state')[1]
        call('business/new', dict(document_id=biz['document_id'], layout_document_id=document,
                                  base_revision=0, name='可达性检查场景'))
        biz = call('business/state')[1]
        biz_doc = biz['document_id']

        def upsert(collection, item, revision):
            status, body = call('business/upsert', dict(document_id=biz_doc, layout_document_id=document,
                                                        base_revision=revision, collection=collection,
                                                        object=item))
            assert status == 200, (status, body)
            return body

        upsert('types', dict(id='type-loc', kind='location', name='业务位置', attributes=[]), 0)
        upsert('types', dict(id='type-cargo', kind='cargo', name='货物', quantity_unit='piece', attributes=[]), 1)
        left = max(0, mid - 2)
        right = min(columns - 1, mid + 2)
        upsert('objects', dict(id='loc-left', type_id='type-loc', name='左侧位置', zone_id=None,
                               attributes={}, access_points=[dict(col=left, row=0)]), 2)
        upsert('objects', dict(id='loc-right', type_id='type-loc', name='右侧位置', zone_id=None,
                               attributes={}, access_points=[dict(col=right, row=rows - 1)]), 3)
        upsert('objects', dict(id='cargo-1', type_id='type-cargo', name='整箱', attributes={}), 4)

        def add_task(task_id, frm, to, revision):
            upsert('tasks', dict(id=task_id, name='任务 ' + task_id, from_location_id=frm,
                                 to_location_id=to, cargo_id='cargo-1',
                                 quantity=dict(value=1, unit='piece'),
                                 resource_requirements=[]), revision)

        add_task('task-blocked', 'loc-left', 'loc-right', 5)
        add_task('task-same', 'loc-left', 'loc-left', 6)
        biz = call('business/state')[1]
        record('业务准备：3 个位置 + 2 条任务（跨墙 / 同点）',
               len(biz['scenario']['objects']) == 3 and len(biz['scenario']['tasks']) == 2,
               'rev=%d' % biz['scenario']['revision'])

        # ---------- 检查 1：跨墙不连通 ----------
        status, reach = call('business/reachability', dict(document_id=biz_doc, layout_document_id=document))
        by_id = {item['task_id']: item for item in reach['tasks']}
        record('整列墙隔断时跨墙任务判 UNREACHABLE（真实两点不可达，不是最大连通块）',
               status == 200 and by_id['task-blocked']['code'] == 'UNREACHABLE'
               and 'grep' not in json.dumps(reach),
               'code=%s' % by_id['task-blocked']['code'])
        record('同一位置到自身判 REACHABLE（零距离特例）',
               by_id['task-same']['code'] == 'REACHABLE', 'code=%s' % by_id['task-same']['code'])

        # ---------- 检查 2：引用缺失与不覆盖，走函数级（HTTP 写入层已先拒绝） ----------
        # 说明：业务 upsert 在写入时就拒绝「任务起终点引用不存在」，因此 MISSING_REFERENCE
        # 只可能来自更早版本文件或人工改过的 JSON；这里用内存场景直接验证该分支。
        sys.path.insert(0, str(root))
        from business import task_reachability as reach_fn
        project = call('state', {})[1]['project']
        base_scenario = call('business/state')[1]['scenario']
        missing = json.loads(json.dumps(base_scenario))
        missing['tasks'] = [dict(id='t-ghost', name='引用缺失', from_location_id='loc-left',
                                 to_location_id='loc-ghost', cargo_id='cargo-1',
                                 quantity=dict(value=1, unit='piece'), resource_requirements=[])]
        ghost = reach_fn(missing, project)['tasks'][0]
        unsupported = json.loads(json.dumps(base_scenario))
        unsupported['tasks'] = [dict(id='t-cargo', name='非位置角色', from_location_id='cargo-1',
                                     to_location_id='loc-left', cargo_id='cargo-1',
                                     quantity=dict(value=1, unit='piece'), resource_requirements=[])]
        wrong_role = reach_fn(unsupported, project)['tasks'][0]
        record('引用不存在的业务位置判 MISSING_REFERENCE（不是 UNREACHABLE）',
               ghost['code'] == 'MISSING_REFERENCE', 'code=%s' % ghost['code'])
        record('起终点不是业务位置角色判 UNSUPPORTED（不硬判可达/不可达）',
               wrong_role['code'] == 'UNSUPPORTED', 'code=%s' % wrong_role['code'])

        # ---------- 检查 3：只读，不改任务与资源 ----------
        before = json.dumps(call('business/state')[1]['scenario'], ensure_ascii=False, sort_keys=True)
        call('business/reachability', dict(document_id=biz_doc, layout_document_id=document))
        after = json.dumps(call('business/state')[1]['scenario'], ensure_ascii=False, sort_keys=True)
        record('调用可达性检查不改动任何业务数据（任务与资源保持原样）', before == after)

        # ---------- 检查 4：开一个缺口后跨墙变连通 ----------
        gap_row = rows // 2
        command('paint_terrain', dict(terrain_id='T_GROUND', cells=[dict(col=mid, row=gap_row)]))
        status, reach2 = call('business/reachability', dict(document_id=biz_doc, layout_document_id=document))
        by_id2 = {item['task_id']: item for item in reach2['tasks']}
        record('墙上开一格缺口后同一任务转为 REACHABLE',
               by_id2['task-blocked']['code'] == 'REACHABLE',
               'code=%s counts=%s' % (by_id2['task-blocked']['code'],
                                      json.dumps(reach2['counts'], ensure_ascii=False)))

        # ---------- 检查 5：接入格落在障碍上 → UNKNOWN，而不是硬判不可达 ----------
        command('paint_terrain', dict(terrain_id='T_OBSTACLE',
                                      cells=[dict(col=left, row=0)]))
        status, reach3 = call('business/reachability', dict(document_id=biz_doc, layout_document_id=document))
        by_id3 = {item['task_id']: item for item in reach3['tasks']}
        record('接入格落在障碍上判 UNKNOWN（不冒充不可达，也不冒充连通）',
               by_id3['task-blocked']['code'] == 'UNKNOWN',
               'code=%s' % by_id3['task-blocked']['code'])

        # ---------- 检查 6：口径声明 ----------
        record('响应声明只读口径：不推断路径长度/时间、不改任务资源、不进入求解',
               '两点可达性' in reach3['scope'] and '不进入求解' in reach3['scope'],
               reach3['scope'][:60])

        report = dict(start=datetime.datetime.now().astimezone().isoformat(), origin=origin,
                      checks=checks, artifacts=str(artifacts),
                      elapsed_seconds=round(time.perf_counter() - started, 3), exit_code=0)
        (artifacts / 'reachability_result.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(dict(passed=len(checks), total=len(checks), artifacts=str(artifacts)), ensure_ascii=False))
        return 0
    except Exception as error:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print('失败：' + str(error), flush=True)
        try:
            (artifacts / 'reachability_result.json').write_text(
                json.dumps(dict(checks=checks, error=str(error), traceback=traceback.format_exc()),
                           ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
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


if __name__ == '__main__':
    raise SystemExit(main())
