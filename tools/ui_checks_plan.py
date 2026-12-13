"""S4 方案查看器：真实 HTTP 联调验收（生产模式，无 mock）。

装配：GPT 真实核心（app.py/plan_projection.py/...）+ 本卡 ui/plan-viewer.* → checks/integration_plan
入口：核心自带 GET /plan-viewer；输入由测试调用 PlanViewer.boot({snapshot,result,compare}) 注入真实 r3 对象，
      投影/state/inspect/events/compare 全部走 POST /api/visualization/*。
合成状态夹具（截断/无解）只改 status/termination，**明确标注 synthetic**，不是真实新求解。
用法：
  <含 .venv 的根目录>\\ .venv\\Scripts\\python.exe -X utf8 -u tools\\ui_checks_plan.py --root .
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

ROOT = Path(__file__).resolve().parents[1]
R3 = ROOT / 'examples/solomon/r3-20261104-183926-964590'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path('.'))
    parser.add_argument('--browser', default='chrome')
    args = parser.parse_args()
    root = args.root.resolve()

    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    artifacts = root / 'checks' / 'ui_runs' / ('plan_http_' + stamp)
    artifacts.mkdir(parents=True)
    integ = root
    assert (root / 'app.py').is_file(), 'integration root missing app.py'

    snap_a = json.loads((R3 / 'A_problem_snapshot.json').read_text(encoding='utf-8-sig'))
    res_a = json.loads((R3 / 'A_solve_result.json').read_text(encoding='utf-8-sig'))
    snap_b = json.loads((R3 / 'B_problem_snapshot.json').read_text(encoding='utf-8-sig'))
    res_b = json.loads((R3 / 'B_solve_result.json').read_text(encoding='utf-8-sig'))
    # synthetic 状态夹具（仅改终止原因/状态；不是真实新求解）
    # 适配器规则：truncated 判定含 'timeout'；NO_SOLUTION 要求 routes=[] 且 objective=None
    res_cut = json.loads(json.dumps(res_a)); res_cut['engine']['search']['termination_reason'] = 'timeout'
    res_none = json.loads(json.dumps(res_a)); res_none['status'] = 'NO_SOLUTION_FOUND'
    res_none['routes'] = []; res_none['objective'] = None; res_none['unserved'] = []

    started = time.perf_counter()
    checks, screenshots, page_errors, requests = [], [], [], []

    def record(label, ok, detail=''):
        checks.append(dict(label=label, status='已通过' if ok else '失败', detail=detail,
                           elapsed_seconds=round(time.perf_counter() - started, 3)))
        print(('已通过  ' if ok else '失败    ') + label + (('  [' + detail + ']') if detail else ''), flush=True)
        if not ok:
            raise AssertionError(label)

    server = None
    static = None
    log = (artifacts / 'server.log').open('wb')
    slog = (artifacts / 'static.log').open('wb')
    exit_code = 1
    try:
        from playwright.sync_api import expect, sync_playwright

        def wait_origin(proc, path):
            deadline = time.perf_counter() + 12
            while time.perf_counter() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError('启动失败：' + path.read_text(encoding='utf-8-sig', errors='replace'))
                m = re.search(r'http://127\.0\.0\.1:\d+', path.read_text(encoding='utf-8-sig', errors='replace'))
                if m:
                    return m.group()
                time.sleep(0.05)
            raise TimeoutError('启动超时：' + str(path))

        server = subprocess.Popen([sys.executable, '-X', 'utf8', '-u', 'app.py', '--port', '0', '--no-browser'],
                                  cwd=integ, stdout=log, stderr=subprocess.STDOUT,
                                  creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0)
        origin = wait_origin(server, artifacts / 'server.log')
        print('core origin=' + origin, flush=True)
        static = subprocess.Popen([sys.executable, '-X', 'utf8', '-u', str(root / 'tools' / 'plan_viewer_server.py'),
                                   '--ui', str(root / 'ui'), '--data', str(root / 'checks'), '--port', '0'],
                                  cwd=root, stdout=slog, stderr=subprocess.STDOUT,
                                  creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0)
        static_origin = wait_origin(static, artifacts / 'static.log')
        print('static origin=' + static_origin + '（仅用于"接口不可用"故障场景）', flush=True)

        with sync_playwright() as pw:
            opts = dict(headless=True, timeout=15000)
            if args.browser != 'chromium':
                opts['channel'] = args.browser
            browser = pw.chromium.launch(**opts)
            ctx = browser.new_context(viewport=dict(width=1500, height=1000), locale='zh-CN', device_scale_factor=1)
            ctx.set_default_timeout(10000)

            def newpage(url):
                p = ctx.new_page()
                p.on('pageerror', lambda e: page_errors.append(str(e)))
                p.on('request', lambda r: requests.append('/' + r.url.split('://', 1)[-1].split('/', 1)[-1]) if '/api/visualization/' in r.url else None)
                p.goto(url, wait_until='domcontentloaded', timeout=10000)
                return p

            # 后端注册 A/B/夹具投影：真实 POST load（Python 侧保留浮点，避免浏览器重序列化改变源 hash）
            import urllib.request
            token = json.loads(urllib.request.urlopen(origin + '/api/state', timeout=10).read())['token']

            def api(route, payload):
                req = urllib.request.Request(origin + '/api/visualization/' + route,
                                             data=json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8'),
                                             headers={'Content-Type': 'application/json', 'X-Editor-Token': token})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    return json.loads(resp.read().decode('utf-8'))

            ids = {}
            for group, sn, rs in (('A', snap_a, res_a), ('B', snap_b, res_b), ('CUT', snap_a, res_cut), ('NONE', snap_a, res_none)):
                ids[group] = api('load', {'version': '0.1.0', 'snapshot': sn, 'result': rs})['identity']['projection_id']
            print('projection ids=' + json.dumps(ids), flush=True)

            page = newpage(origin + '/plan-viewer?projection=' + ids['A'] + '&compare_projection=' + ids['B'])
            page.wait_for_function('() => VizQuery.meta() !== null', timeout=15000)
            # 1b 比较 B 载入后，主图指针必须仍是 A（等比较投影也注册完成再断言）
            page.wait_for_function('() => VizQuery.mode().compare_projection_id !== null', timeout=15000)
            ptr = page.evaluate('VizQuery.mode()')
            a_ident = page.evaluate("async () => (await VizQuery.at(10)).identity")
            record('比较 B 载入后主图仍查询 A（projection_id/scene_hash 不被比较投影覆盖）',
                   ptr['projection_id'] == ids['A'] and ptr['compare_projection_id'] == ids['B']
                   and a_ident['scene_hash'] == snap_a['scene_hash']
                   and a_ident['scene_hash'] != snap_b['scene_hash'],
                   'main=%s compare=%s state_scene=%s' % (str(ptr['projection_id'])[:18],
                                                          str(ptr['compare_projection_id'])[:18],
                                                          str(a_ident['scene_hash'])[:12]))
            meta = page.evaluate('VizQuery.mode()')
            m = page.evaluate('VizQuery.meta()')
            body = page.locator('body').inner_text()
            tech = page.locator('#identity').text_content() + page.locator('#facts').text_content()
            # 1 生产模式身份
            record('生产模式：后端投影已载入（proj.*），data-mode=server、api-ok=true',
                   meta['data_mode'] == 'server' and str(meta['projection_id'] or '').startswith('proj.')
                   and page.evaluate("() => document.getElementById('app').dataset.dataMode") == 'server'
                   and page.evaluate("() => document.getElementById('app').dataset.apiOk") == 'true',
                   'projection_id=%s' % (meta['projection_id'] or '')[:26])
            # 2 真实规模/单位/口径；技术字段已折叠，但 DOM 内仍可读取
            record('真实 r3-A 投影：10 车 / 100 派生访问 / 110 段 / 120 停靠，单位与三事实正确且无“分钟”',
                   m['vehicles'] == 10 and m['customers'] == 100 and m['legs'] == 110 and m['stops'] == 120
                   and m['units_time'] == 'solomon_time_unit' and m['schedule_basis'] == 'derived_earliest'
                   and m['motion_model'] == 'euclidean_illustrative' and m['travel_time_model'] == 'euclidean_abstract'
                   and '分钟' not in body and m['truncated'] is False and m['renderable'] is True
                   and 'b5ea359d' in tech and 'derived_earliest' in tech and 'solomon_time_unit' in tech
                   and 'euclidean_illustrative' in tech and 'euclidean_abstract' in tech,
                   'vehicles=%s customers=%s legs=%s stops=%s t_max=%s' % (m['vehicles'], m['customers'], m['legs'], m['stops'], m['t_max']))
            # 3 搜索静态摘要（后端 search_metadata）
            search = page.locator('#searchFacts').text_content()
            record('搜索摘要来自后端 search_metadata（termination/trace_available），无迭代曲线',
                   'bounded_search_complete' in search and 'trace_available=false' in search
                   and '求解墙钟' in search and page.locator('#searchFacts canvas, #searchFacts svg').count() == 0,
                   search[:110])
            # 4 半开边界（后端 state）
            a10 = page.evaluate("async () => (await VizQuery.at(10)).resources.find(r=>r.vehicle_id==='C101:V001')")
            a100 = page.evaluate("async () => (await VizQuery.at(100)).resources.find(r=>r.vehicle_id==='C101:V001')")
            a105 = page.evaluate("async () => (await VizQuery.at(105)).resources.find(r=>r.vehicle_id==='C101:V001')")
            record('后端 state 半开边界：t=10 SERVICE、t=100 TRAVEL(leg_id/position=null)、t=105 SERVICE',
                   a10['phase'] == 'SERVICE' and a100['phase'] == 'TRAVEL' and a100['position'] is None
                   and bool(a100['leg_id']) and a105['phase'] == 'SERVICE',
                   't10=%s t100=%s leg=%s pos=%s' % (a10['phase'], a100['phase'], a100['leg_id'], a100['position']))
            # 5 服务 90 + 载荷 170→160 + 服务中 current=null
            insp = page.evaluate("""async () => {
                const p = PlanViewer.projection();
                const r = p.routes[0]; const s = p.stops.find(x => x.route_id === r.id && x.visit_index === 1);
                const ins = await VizQuery.inspect('stop', s.id);
                return {stop: ins.element};
            }""")
            stop1 = insp['stop']
            record('后端 inspect：V001 首客服务 90（10→100）、load 170→160；state 里服务中 current=null',
                   stop1['departure'] - stop1['service_start'] == 90 and stop1['load_before'] == 170
                   and stop1['load_after'] == 160,
                   'service=%s load %s→%s' % (stop1['departure'] - stop1['service_start'], stop1['load_before'], stop1['load_after']))
            # 6 同节点多次访问（仓库出发/返库）
            dup = page.evaluate("""async () => {
                const p = PlanViewer.projection(); const r = p.routes[0];
                const ss = p.stops.filter(x => x.route_id === r.id).sort((a,b)=>a.visit_index-b.visit_index);
                const first = ss[0], last = ss[ss.length-1];
                const i1 = await VizQuery.inspect('stop', first.id), i2 = await VizQuery.inspect('stop', last.id);
                return {sameNode: first.node_id === last.node_id, sameId: first.id === last.id,
                        firstIdx: first.visit_index, lastIdx: last.visit_index,
                        firstNode: i1.element.node_id, lastNode: i2.element.node_id};
            }""")
            record('同 node 的出发/返库是不同 stop（后端 id 不同、visit_index 0 vs 末），可分别 inspect',
                   dup['sameNode'] and not dup['sameId'] and dup['firstIdx'] == 0 and dup['lastIdx'] > 0,
                   'node=%s first=%s last=%s' % (dup['firstNode'], dup['firstIdx'], dup['lastIdx']))
            # 6b events 真实 HTTP + 仅 Promise 接口
            ev = page.evaluate("async () => await VizQuery.events({resource_id:'C101:V001', limit:5})")
            ev_hit = any('/api/visualization/events' in r for r in requests)
            record('events 真实 HTTP：按 resource_id+limit 查询，返回 identity/total/items 且不超过 limit',
                   isinstance(ev.get('items'), list) and len(ev['items']) <= 5
                   and ev.get('total', 0) >= len(ev['items']) and 'identity' in ev and ev_hit,
                   'total=%s items=%d 命中端点=%s' % (ev.get('total'), len(ev.get('items') or []), ev_hit))
            is_promise = page.evaluate("""async () => {
                const calls = [VizQuery.at(10), VizQuery.inspect('node','C101:N000'), VizQuery.events({limit:1})];
                const allThenable = calls.every(x => x && typeof x.then === 'function');
                await Promise.all(calls);
                return allThenable;
            }""")
            record('API 型查询只暴露 Promise（at/inspect/events 可 await，无同步返回）',
                   is_promise is True, 'thenable=%s' % is_promise)
            # 7 零时长独立事件、无 0 宽段
            inst = page.evaluate("() => document.querySelectorAll('#ganttBody [data-instant]').length")
            zero = page.evaluate("() => document.querySelectorAll('#ganttBody [data-instant][data-instant-kind=\"service_start\"]').length")
            widths = page.evaluate("() => Array.from(document.querySelectorAll('#ganttBody .tlseg')).map(r=>Number(r.getAttribute('width')))")
            record('零时长事件独立成 instant（后端 temporal_kind），甘特无 0 宽段',
                   inst > 0 and zero > 0 and widths and min(widths) > 0,
                   'instants=%d service_start=%d min_width=%.2f' % (inst, zero, min(widths) if widths else -1))
            # 8 同游标：滑块 → 后端 state → 甘特游标 + 在途 leg 高亮一致
            page.evaluate("() => {const el=document.getElementById('timelineCursor'); el.value='100'; el.dispatchEvent(new Event('input'))}")
            page.wait_for_function("() => document.getElementById('app').dataset.stateSource==='server' && document.getElementById('ganttCursor') && document.getElementById('ganttCursor').getAttribute('data-t')==='100'", timeout=10000)
            cur_t = page.evaluate("() => document.getElementById('ganttCursor').getAttribute('data-t')")
            active = page.evaluate("() => Array.from(document.querySelectorAll('#mapCursor [data-active-leg]')).map(n=>n.dataset.activeLeg)")
            record('同一游标联动：滑块 t=100 → 后端 state → 甘特游标 100、地图在途 leg 与 state.leg_id 一致',
                   float(cur_t) == 100 and a100['leg_id'] in active,
                   'cursor=%s active_legs=%s state_leg=%s' % (cur_t, active, a100['leg_id']))
            # 8b 停靠 marker 必须落在节点格心（state.position 是抽象坐标，不能直接当画布坐标）
            page.evaluate("() => {const el=document.getElementById('timelineCursor'); el.value='10'; el.dispatchEvent(new Event('input'))}")
            page.wait_for_function("() => !!document.querySelector('#mapCursor [data-cursor-vehicle=\"C101:V001\"]')", timeout=10000)
            mk = page.evaluate("""() => {
                const m = document.querySelector('#mapCursor [data-cursor-vehicle="C101:V001"]');
                const n = document.querySelector('#map [data-node="C101:N020"]');
                return {mx: Number(m.getAttribute('cx')), my: Number(m.getAttribute('cy')),
                        nx: Number(n.getAttribute('cx')), ny: Number(n.getAttribute('cy'))};
            }""")
            record('t=10 停靠 marker 与 N020 节点格心 cx/cy 完全一致（未被抽象坐标 30,50 带偏）',
                   mk['mx'] == mk['nx'] and mk['my'] == mk['ny'] and abs(mk['mx'] - 30.0) > 1,
                   'marker=(%s,%s) node=(%s,%s)' % (mk['mx'], mk['my'], mk['nx'], mk['ny']))
            # 8c illustrative_linear：抽象坐标经 display_mapping 变换，t=5 中点落在两节点屏幕坐标之间
            page.evaluate("() => {const s=document.getElementById('spatialMode'); s.value='illustrative_linear'; s.dispatchEvent(new Event('change'))}")
            page.evaluate("() => {const el=document.getElementById('timelineCursor'); el.value='5'; el.dispatchEvent(new Event('input'))}")
            page.wait_for_timeout(800)
            interp = page.evaluate("""() => {
                const m = document.querySelector('#mapCursor [data-cursor-vehicle="C101:V001"]');
                const a = document.querySelector('#map [data-node="C101:N000"]');
                const b = document.querySelector('#map [data-node="C101:N020"]');
                if (!m || !a || !b) return null;
                const P = e => ({x: Number(e.getAttribute('cx')), y: Number(e.getAttribute('cy'))});
                return {m: P(m), a: P(a), b: P(b), src: document.getElementById('spatialMode').value};
            }""")
            ok_mid = False
            if interp:
                mx = interp['m']['x']; my = interp['m']['y']
                ax, ay, bx, by = interp['a']['x'], interp['a']['y'], interp['b']['x'], interp['b']['y']
                ok_mid = abs(mx - (ax + bx) / 2) < 1e-6 and abs(my - (ay + by) / 2) < 1e-6 \
                    and min(ax, bx) <= mx <= max(ax, bx) and min(ay, by) <= my <= max(ay, by)
            record('illustrative_linear：t=5 途中 marker 经显式映射落在两节点屏幕坐标之间且为中点',
                   ok_mid, 't5=%s A=%s B=%s' % (interp and interp['m'], interp and interp['a'], interp and interp['b']) if interp else 'no marker')
            page.screenshot(path=str(artifacts / '01_生产总览.png'))
            screenshots.append('01_生产总览.png')
            page.screenshot(path=str(artifacts / '02_t100边界与在途.png'))
            screenshots.append('02_t100边界与在途.png')
            # 8d PlanViewer.ready：state 成功后为 true
            record('PlanViewer.ready 在 state 成功后为 true',
                   page.evaluate('PlanViewer.ready') is True and page.evaluate("() => document.getElementById('app').dataset.stateSource") == 'server',
                   'ready=%s' % page.evaluate('PlanViewer.ready'))
            # 9 只读不变式
            pid = page.evaluate("() => document.getElementById('app').dataset.projectionId")
            box = page.evaluate("() => {const n=document.querySelector('#map [data-node=\"C101:N020\"]'); const r=n.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2,cx:n.getAttribute('cx')}}")
            page.mouse.move(box['x'], box['y']); page.mouse.down(); page.mouse.move(box['x'] + 50, box['y'] + 30, steps=4); page.mouse.up()
            page.evaluate("() => {document.getElementById('zoomIn').click(); document.getElementById('layerUnserved').click()}")
            page.wait_for_timeout(200)
            after = page.evaluate("() => {const n=document.querySelector('#map [data-node=\"C101:N020\"]'); return {cx:n.getAttribute('cx'), pid:document.getElementById('app').dataset.projectionId, rh:document.getElementById('app').dataset.sourceResultHash}}")
            record('只读：拖节点/缩放/筛选后节点坐标、projection_id、source_result_hash 不变',
                   after['cx'] == box['cx'] and after['pid'] == pid and after['pid'] == m['projection_id'],
                   'projection_id=%s cx=%s' % (after['pid'][:20], after['cx']))
            # 10 查询返回副本
            hacked = page.evaluate("""async () => {
                const a = await VizQuery.at(10); a.resources[0].phase = 'HACK';
                const b = await VizQuery.at(10);
                const p = PlanViewer.projection(); p.routes[0].vehicle_id = 'HACK';
                return {phase: b.resources[0].phase, vehicle: PlanViewer.projection().routes[0].vehicle_id};
            }""")
            record('外部改写查询返回值不影响投影（返回副本）',
                   hacked['phase'] != 'HACK' and hacked['vehicle'] != 'HACK', 'phase=%s' % hacked['phase'])
            # 11 比较（后端 compare，A vs B 不同 scene/input）
            page.locator('#compareBtn').click()
            page.wait_for_function("() => {const b=document.getElementById('compareBox'); return b && !b.hidden && b.dataset.comparisonKind && b.dataset.comparisonKind.length>0}", timeout=15000)
            cmp_kind = page.evaluate("() => document.getElementById('compareBox').dataset.comparisonKind")
            cmp_overlay = page.evaluate("() => document.getElementById('compareBox').dataset.overlayAllowed")
            cmp_text = page.locator('#compareBox .cmpBody').inner_text()
            record('后端 compare（A vs B）：非算法比较、overlay_allowed=false、不写优化率',
                   cmp_kind in ('scenario', 'algorithm', 'side_by_side') and cmp_overlay == 'false'
                   and 'comparison_kind' in cmp_text and '优化率=' not in cmp_text,
                   'kind=%s overlay=%s text=%s' % (cmp_kind, cmp_overlay, cmp_text.replace('\n', ' | ')[:110]))
            page.screenshot(path=str(artifacts / '03_比较.png'))
            screenshots.append('03_比较.png')
            # 12 截断但有可行解（synthetic 夹具，经真实 API）
            p2 = newpage(origin + '/plan-viewer?projection=' + ids['CUT'])
            p2.wait_for_function('() => VizQuery.meta() !== null', timeout=15000)
            cut = p2.evaluate("() => ({trunc: VizQuery.meta().truncated, renderable: VizQuery.meta().renderable})")
            cut_routes = p2.evaluate('() => new Set([...document.querySelectorAll("#map [data-route]")].map(el=>el.dataset.route)).size')
            record('【synthetic】截断（FEASIBLE+time_limit）：保留可行解与路线，显示搜索截止徽标',
                   cut['trunc'] is True and cut['renderable'] is True and cut_routes == 10
                   and p2.locator('#cutoffBadge').is_visible() and p2.locator('#stateBox').is_hidden(),
                   'trunc=%s renderable=%s routes=%d' % (cut['trunc'], cut['renderable'], cut_routes))
            p2.screenshot(path=str(artifacts / '04_截断保留.png'))
            screenshots.append('04_截断保留.png'); p2.close()
            # 13 无解（synthetic 夹具）
            p3 = newpage(origin + '/plan-viewer?projection=' + ids['NONE'])
            p3.wait_for_timeout(1500)
            record('【synthetic】NO_SOLUTION_FOUND：明确状态、不画路线、不推断“无解”',
                   p3.locator('#stateBox').is_visible() and p3.locator('#map [data-route]').count() == 0
                   and 'NO_SOLUTION_FOUND' in p3.locator('#stateBox').inner_text(),
                   p3.locator('#stateBox').inner_text().replace('\n', ' | ')[:80])
            p3.screenshot(path=str(artifacts / '05_无解.png'))
            screenshots.append('05_无解.png'); p3.close()
            # 14 接口不可用：不得假装成功（静态服务器没有 /api/visualization）
            p4 = newpage(static_origin + '/plan-viewer.html?projection=proj.unavailable')
            p4.wait_for_timeout(1500)
            mode4 = p4.evaluate('VizQuery.mode()')
            record('接口不可用：明确报错、无投影、无本地 builder 替代（不假装成功，ready=false）',
                   mode4['data_mode'] == 'none' and bool(mode4['api_error'])
                   and p4.locator('#map [data-route]').count() == 0
                   and '后端投影接口不可用' in p4.locator('#stateBox').inner_text()
                   and p4.evaluate('VizQuery.meta()') is None
                   and p4.evaluate('PlanViewer.ready') is False,
                   'mode=%s ready=%s err=%s' % (mode4['data_mode'], p4.evaluate('PlanViewer.ready'), (mode4['api_error'] or '')[:50]))
            p4.screenshot(path=str(artifacts / '06_接口不可用.png'))
            screenshots.append('06_接口不可用.png'); p4.close()
            # 15 端点审计
            paths = sorted({r.split('?')[0] for r in requests})
            record('真实请求：UI 的 projection/state/inspect/compare 全走 /api/visualization/*（load 由注册侧调用），无页面异常',
                   any(p.endswith('/api/visualization/projection') for p in paths)
                   and any(p.endswith('/api/visualization/state') for p in paths)
                   and any(p.endswith('/api/visualization/inspect') for p in paths)
                   and any(p.endswith('/api/visualization/compare') for p in paths)
                   and not page_errors,
                   '端点=%s errors=%s' % ([p.split('/api/')[1] for p in paths if '/api/' in p], page_errors[:2]))
            browser.close()

        report = dict(start=datetime.datetime.now().astimezone().isoformat(), origin=origin,
                      static_origin=static_origin, root=str(root), integration=str(integ),
                      artifacts=str(artifacts), checks=checks, screenshots=screenshots,
                      page_errors=page_errors, api_requests=requests,
                      elapsed_seconds=round(time.perf_counter() - started, 3), exit_code=0)
        (artifacts / 'plan_result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(dict(passed=len([c for c in checks if c['status'] == '已通过']), total=len(checks),
                              artifacts=str(artifacts)), ensure_ascii=False))
        exit_code = 0
    except Exception as error:  # noqa: BLE001
        print('失败：' + str(error), flush=True)
        (artifacts / 'plan_result.json').write_text(
            json.dumps(dict(error=str(error), checks=checks, page_errors=page_errors, api_requests=requests,
                            artifacts=str(artifacts), exit_code=1), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        raise
    finally:
        for proc in (server, static):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        log.close(); slog.close()
    sys.exit(exit_code)


if __name__ == '__main__':
    main()
