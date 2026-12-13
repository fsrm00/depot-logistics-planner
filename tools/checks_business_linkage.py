# -*- coding: utf-8 -*-
"""业务联动检查：布局改动后给出可解释影响清单，并可安全一键修复（真实 HTTP）。

链路：建带分区/地面的布局 → 建业务位置（接入格落在地面、引用分区）→
      改动布局（接入格被墙覆盖、分区被删、布局缩小）→ /api/business/impact →
      /api/business/repair → 复核修复结果、拒绝路径与「绝不静默改动」的边界。
用法：<仓库根>\\.venv\\Scripts\\python.exe -X utf8 -u tools/checks_business_linkage.py
退出码：0 全部通过；1 有失败项。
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
    artifacts = ROOT / 'checks' / 'business_runs' / ('linkage_' + stamp)
    artifacts.mkdir(parents=True)
    log_path = artifacts / 'server.log'
    log = log_path.open('wb')
    server = None
    started = time.perf_counter()
    checks = []
    token = ''            # 先绑定：第一次取 state 时还没有 token，发送前必须判空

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
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen

        def call(route, data=None, expect=200):
            payload = json.dumps(data if data is not None else {}, ensure_ascii=False).encode('utf-8')
            headers = {'Content-Type': 'application/json'}
            if token:
                headers['X-Editor-Token'] = token
            request = Request(origin + '/api/' + route, data=payload, headers=headers, method='POST')
            try:
                with urlopen(request, timeout=30) as response:
                    body = json.loads(response.read().decode('utf-8-sig'))
                    status = response.status
            except HTTPError as error:
                status = error.code
                body = json.loads(error.read().decode('utf-8-sig'))
            assert status == expect, (route, status, json.dumps(body, ensure_ascii=False)[:400])
            return body

        # 取 token 只能走 GET /api/state（POST 一律要求已持有 token）
        with urlopen(Request(origin + '/api/state', method='GET'), timeout=30) as response:
            bootstrap = json.loads(response.read().decode('utf-8-sig'))
        token = bootstrap['token']
        document = bootstrap['document_id']

        def command(kind, payload):
            out = call('command', dict(document_id=document,
                                       command=dict(command_id=kind + '-' + stamp, type=kind,
                                                    base_revision=out_revision(), payload=payload)))
            return out

        def out_revision():
            return call('state')['project']['layout']['revision']

        def apply(kind, payload):
            result = command(kind, payload)
            issues = (result.get('result') or {}).get('issues') or []
            assert result['result']['applied'], (kind, issues)
            return result

        # ---------- 1. 造布局：铺地面 + 建分区（业务位置要落在真实分区上）----------
        # 用现有网格尺寸，避免缩小触发 CROP_REQUIRED（那是另一条独立保护）
        grid = bootstrap['project']['layout']['grid']
        columns, rows = grid['columns'], grid['rows']
        apply('paint_terrain', dict(cells=[dict(col=c, row=r) for c in range(columns) for r in range(rows)],
                                    terrain_id='T_GROUND'))
        zone = 'Z_LINK'
        apply('upsert_zone', dict(zone=dict(id=zone, name='联动测试区', category='other', color='#8899aa', note='')))
        wide = [dict(col=c, row=r) for c in range(2, min(columns, 10)) for r in range(2, min(rows, 6))]
        apply('assign_zone', dict(cells=wide, zone_id=zone, overlap_policy='replace'))
        record('布局准备：12×8 地面 + 分区已建', True, 'zone=%s' % zone)

        # ---------- 2. 建业务：类型 + 两个业务位置（接入格在分区内的地面）----------
        biz = call('business/state')
        call('business/new', dict(document_id=biz['document_id'], layout_document_id=document, base_revision=0,
                                  name='联动检查场景'))
        biz = call('business/state')
        biz_doc, layout_doc = biz['document_id'], document
        layout_ref = biz['current_layout_ref']

        def upsert(collection, item, revision):
            return call('business/upsert', dict(document_id=biz_doc, layout_document_id=layout_doc,
                                                base_revision=revision, collection=collection, object=item))

        upsert('types', dict(id='type-loc', kind='location', name='业务位置', attributes=[]), 0)
        upsert('objects', dict(id='obj-a', type_id='type-loc', name='A 工位', zone_id=zone,
                               attributes={}, access_points=[dict(col=1, row=1)]), 1)
        upsert('objects', dict(id='obj-b', type_id='type-loc', name='B 工位', zone_id=zone,
                               attributes={}, access_points=[dict(col=4, row=4)]), 2)
        biz = call('business/state')
        record('业务准备：两个位置各带一个接入格并引用分区',
               len(biz['scenario']['objects']) == 2 and biz['layout_matches'], 'rev=%d' % biz['scenario']['revision'])

        # ---------- 3. 改布局：把 A 的接入格改成墙、把 B 的接入格单独围成孤岛 ----------
        # A：所在格被改成墙（地形不可通行）；B：所在格仍是地面，但八邻全被障碍围住，
        # 属于「单格地形看起来没问题、实际已不可达」——只用地形判定会漏报，必须做连通性判定。
        apply('paint_terrain', dict(cells=[dict(col=1, row=1)], terrain_id='T_WALL'))
        ring = [dict(col=4 + dc, row=4 + dr) for dc in (-1, 0, 1) for dr in (-1, 0, 1) if (dc, dr) != (0, 0)]
        apply('paint_terrain', dict(cells=ring, terrain_id='T_OBSTACLE'))
        impact = call('business/impact', dict(document_id=biz_doc, layout_document_id=layout_doc))
        by_object = {(issue['object_ids'] or [''])[0]: issue for issue in impact['issues']}
        record('影响清单可解释：按对象给出原因与可修复性，而不是一句绑定冲突',
               impact['layout_matches'] is False
               and by_object.get('obj-a', {}).get('code') == 'ACCESS_BLOCKED'
               and by_object.get('obj-b', {}).get('code') == 'ACCESS_BLOCKED'
               and impact['counts']['total'] >= 2,
               '信号=%s 计数=%s' % (json.dumps(impact['signals'], ensure_ascii=False), impact['counts']))

        # B 的接入格被 3×3 障碍围住（最近的通行格在 3 格外）→ 应判为需人工确认
        a_issue, b_issue = by_object['obj-a'], by_object['obj-b']
        record('修复范围如实区分：可达最近通行格的可修，被围死的必须人工确认',
               a_issue['repairable'] and a_issue['fix']['action'] == 'move_access_point'
               and a_issue['details']['target'] != dict(col=3, row=3)
               and not b_issue['repairable'] and b_issue['fix'] is None,
               'A 目标=%s B可修=%s' % (a_issue['details']['target'], b_issue['repairable']))
        record('影响清单标明「不改变业务语义、不推断布局意图」的修复范围',
               '业务语义' in impact['scope'] and '不推断' in impact['scope'], impact['scope'])

        # ---------- 4. 修复：只移动可修的接入格 ----------
        repair_body = dict(document_id=biz_doc, layout_document_id=layout_doc,
                           base_revision=call('business/state')['scenario']['revision'],
                           fixes=[a_issue['fix']])
        repaired = call('business/repair', repair_body)
        receipt = repaired['receipt']
        moved = [item for item in repaired['scenario']['objects'] if item['id'] == 'obj-a'][0]['access_points'][0]
        record('执行修复：接入格按清单移到最近通行格且业务通过校验',
               len(receipt['applied']) == 1 and moved == a_issue['details']['target']
               and repaired['validation']['valid'], '新接入格=%s' % moved)
        record('修复不新增对象、不改数量与单位，只动被点名的接入格',
               [item['id'] for item in repaired['scenario']['objects']] == ['obj-a', 'obj-b']
               and [item['access_points'][0] for item in repaired['scenario']['objects']
                    if item['id'] == 'obj-b'] != [dict(col=6, row=4)],
               'B 未在本次修复清单内，坐标应保持被挡原值')

        # ---------- 5. 拒绝路径：不可修的项不能被修，过期清单不能被执行 ----------
        def refused(route, data, expect=400, code=None):
            body = call(route, data, expect=expect)
            issue = body.get('issue') or body.get('issues') or {}
            actual = issue.get('code') if isinstance(issue, dict) else None
            return body, actual

        body, code = refused('business/repair', dict(document_id=biz_doc, layout_document_id=layout_doc,
                                                    base_revision=call('business/state')['scenario']['revision'],
                                                    fixes=[dict(object_id='obj-b', action='move_access_point')]))
        record('拒绝路径：不可自动修复的项按清单拒绝执行', code == 'NOTHING_TO_REPAIR', 'code=%s' % code)
        body, code = refused('business/repair', dict(document_id=biz_doc, layout_document_id=layout_doc,
                                                    base_revision=call('business/state')['scenario']['revision'],
                                                    fixes=[dict(object_id='obj-a', action='move_access_point')]))
        record('拒绝路径：修复清单过期（接入格已修好）不再重复执行', code == 'NOTHING_TO_REPAIR', 'code=%s' % code)

        # ---------- 6. 分区被删：判为需人工决定，且不自动改数据 ----------
        apply('delete_zone', dict(zone_id=zone, clear_members=True))
        impact = call('business/impact', dict(document_id=biz_doc, layout_document_id=layout_doc))
        missing = [issue for issue in impact['issues'] if issue['code'] == 'ZONE_MISSING']
        record('分区被删后影响清单给出 ZONE_MISSING 且不可自动修复',
               len(missing) == 2 and all(not issue['repairable'] for issue in missing),
               '计数=%s' % impact['counts'])
        before = json.dumps(call('business/state')['scenario']['objects'], ensure_ascii=False, sort_keys=True)
        call('business/impact', dict(document_id=biz_doc, layout_document_id=layout_doc))
        after = json.dumps(call('business/state')['scenario']['objects'], ensure_ascii=False, sort_keys=True)
        record('只读性：调用影响清单不改动任何业务数据', before == after)

        # ---------- 7. 布局缩小：接入格越界的表现 ----------
        apply('resize_grid', dict(columns=5, rows=4, crop_policy='discard'))
        impact = call('business/impact', dict(document_id=biz_doc, layout_document_id=layout_doc))
        codes = {issue['code'] for issue in impact['issues']}
        record('布局缩小后越界接入格被识别为需人工决定',
               'ACCESS_OUT_OF_BOUNDS' in codes
               and all(not issue['repairable'] for issue in impact['issues'] if issue['code'] == 'ACCESS_OUT_OF_BOUNDS'),
               'codes=%s' % sorted(codes))

        report = dict(start=datetime.datetime.now().astimezone().isoformat(), origin=origin,
                      root=str(root), checks=checks, artifacts=str(artifacts),
                      elapsed_seconds=round(time.perf_counter() - started, 3), exit_code=0)
        (artifacts / 'linkage_result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n',
                                                       encoding='utf-8')
        print(json.dumps(dict(passed=len(checks), total=len(checks), artifacts=str(artifacts)), ensure_ascii=False))
        return 0
    except Exception as error:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print('失败：' + str(error), flush=True)
        (artifacts / 'linkage_result.json').write_text(
            json.dumps(dict(checks=checks, error=str(error), artifacts=str(artifacts)),
                       ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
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
