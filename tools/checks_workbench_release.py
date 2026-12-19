"""W3-2 Unified Workbench release gate: `/` cutover, legacy deep-link snapshot parity, browser UI solve & 3-viewport QA."""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from check_runtime import ROOT

sys.path.insert(0, str(ROOT))

OPENER = build_opener(ProxyHandler({}))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _api_get(origin: str, path: str) -> tuple[int, bytes]:
    with OPENER.open(origin + path, timeout=15) as resp:
        return resp.status, resp.read()


def _api_post(origin: str, token: str, route: str, payload: dict) -> dict:
    req = Request(
        f'{origin}/api/{route}',
        data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers={'Content-Type': 'application/json', 'X-Editor-Token': token},
        method='POST',
    )
    try:
        with OPENER.open(req, timeout=30) as resp:
            return json.loads(resp.read().decode('utf-8-sig'))
    except HTTPError as exc:
        detail = exc.read().decode('utf-8-sig', errors='replace')
        raise RuntimeError(f'POST /api/{route} -> HTTP {exc.code}: {detail}') from exc


def main() -> int:
    parser = argparse.ArgumentParser(description='W3-2 统一工作台全链路与三视口浏览器门禁')
    parser.add_argument('--browser', choices=['chrome', 'msedge', 'chromium'], default='chrome')
    args = parser.parse_args()

    from playwright.sync_api import sync_playwright
    import app
    from delivery_api import (
        _DAY_START_COLUMN,
        _write_demo_workbook,
        demo_bom_sheet,
        demo_defaults,
        demo_plan_sheet,
        index_to_col,
    )

    report: dict = {'checks': [], 'errors': [], 'viewports': []}
    server = None
    prev_root = app.ROOT
    prev_ws = app.WORKSPACE
    prev_data_dir = os.environ.get('LOGISTICS_DATA_DIR')

    try:
        with tempfile.TemporaryDirectory(prefix='w3_2_workbench_release_') as temporary, sync_playwright() as pw:
            isolated = Path(temporary)
            shutil.copytree(ROOT / 'ui', isolated / 'ui')
            (isolated / 'examples').mkdir()
            shutil.copy2(ROOT / 'examples' / '20米仓库.json', isolated / 'examples' / '20米仓库.json')
            c101 = Path('examples/solomon/r3-20261104-183926-964590/A_原始绘图场景.json')
            if (ROOT / c101).is_file():
                (isolated / c101).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / c101, isolated / c101)

            os.environ['LOGISTICS_DATA_DIR'] = str(isolated / 'data')
            app.ROOT = isolated
            app.WORKSPACE = app.Workspace()
            server = app.bind_server(app.Handler, 0)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            origin = f'http://127.0.0.1:{server.server_port}'
            report['url'] = origin

            boot_st, boot_raw = _api_get(origin, '/api/portal/bootstrap')
            assert boot_st == 200
            token = json.loads(boot_raw.decode('utf-8-sig'))['token']
            assert token, 'bootstrap 未返回会话 token'

            # 1. Verify `/` root cutover & legacy 302 redirects
            root_st, root_raw = _api_get(origin, '/')
            assert root_st == 200
            root_html = root_raw.decode('utf-8')
            assert '架修车间生产与物流统一工作台' in root_html, '根路由 `/` 未切换到统一工作台'

            no_redirect = build_opener(ProxyHandler({}), _NoRedirect())
            redirect_checks = {
                '/foundation': '/?view=foundation-config',
                '/production': '/?view=daily-ops',
                '/logistics': '/?view=transport-dispatch',
                '/daily-plan?draft=d1': '/?view=daily-ops&draft=d1',
                '/completion-review?plan_id=p1': '/?view=review-calendar&tab=review&plan_id=p1',
                '/completion-calendar?month=2026-12': '/?view=review-calendar&tab=calendar&month=2026-12',
                '/library': '/?view=foundation-config&tab=library',
                '/parameters': '/?view=foundation-config&tab=params',
                '/delivery-workbench': '/?view=foundation-config&tab=library',
                '/plant-viewer?delivery_snapshot=s1': '/?view=transport-dispatch&delivery_snapshot=s1',
            }
            for legacy_path, expected_loc in redirect_checks.items():
                try:
                    no_redirect.open(origin + legacy_path, timeout=5)
                    raise AssertionError(f'旧页面 {legacy_path} 未返回 302 重定向')
                except HTTPError as err:
                    assert err.code == 302, f'{legacy_path} 状态码错误: {err.code}'
                    assert err.headers.get('Location') == expected_loc, (
                        f'{legacy_path} 重定向目标不符: {err.headers.get("Location")} != {expected_loc}'
                    )
            for embed_path in ('/plant-viewer?embed=1', '/map-editor?embed=1', '/cad-workbench?embed=1'):
                emb_st, _ = _api_get(origin, embed_path)
                assert emb_st == 200, f'内嵌画板 {embed_path} 不可访问'
            report['checks'].append('根路由 `/` 已接管且 10 条旧碎片路由平滑 302 重定向、内嵌画板正常响应')

            # 2. Seed trial env + TWO distinct snapshots (snap_target first, snap_decoy second so decoy is newer!)
            _api_post(origin, token, 'data/set-env-mode', {'env_mode': 'trial', 'dataset_label': '发布门禁试运行库'})

            psheet = demo_plan_sheet()
            psheet['cells'][f'{index_to_col(_DAY_START_COLUMN)}5'] = '6-1'
            psheet['cells'][f'{index_to_col(_DAY_START_COLUMN)}6'] = '6-2'
            plan_wb = isolated / 'release_plan.xlsx'
            bom_wb = isolated / 'release_bom.xlsx'
            _write_demo_workbook(plan_wb, [psheet])
            _write_demo_workbook(bom_wb, [demo_bom_sheet()])

            p_up = _api_post(origin, token, 'library/upload', {
                'kind': 'plan', 'name': 'release_plan.xlsx',
                'content': base64.b64encode(plan_wb.read_bytes()).decode(),
            })
            b_up = _api_post(origin, token, 'library/upload', {
                'kind': 'bom', 'name': 'release_bom.xlsx',
                'content': base64.b64encode(bom_wb.read_bytes()).decode(),
            })
            lib_req = {
                'plan_version_id': p_up['id'],
                'bom_version_id': b_up['id'],
                'train_id': '06',
                'plan_sheet': p_up['sheets'][0],
                'bom_sheet': b_up['sheets'][0],
                'cross_train_confirmed': True,
                'new_batch': True,
                'reconciliation_resolutions': {
                    'plan_unmapped': {
                        str(r): {'action': 'no_delivery_needed'} for r in range(7, 20)
                    }
                },
            }
            pv = _api_post(origin, token, 'library/preview', lib_req)
            act06 = _api_post(origin, token, 'library/activate', dict(lib_req, preview_hash=pv['preview_hash']))
            ld06 = _api_post(origin, token, 'delivery/daily/load', dict(
                lib_req,
                slot='A',
                source_mode='custom',
                new_batch=False,
                batch_id=act06['batch_id'],
                plan_path='dbfile:' + p_up['id'],
                bom_path='dbfile:' + b_up['id'],
            ))
            op5 = next(i for i in ld06['catalog'] if i['source'] == 'plan' and i['row'] == 5)
            op6 = next(i for i in ld06['catalog'] if i['source'] == 'plan' and i['row'] == 6)

            ws = app.WORKSPACE
            walkable = [
                c for c in (ws.editor.layout.get('cells') or [])
                if c.get('terrain_id') in ('T_AISLE', 'T_GROUND')
            ]
            c0, c1, c2 = walkable[0], walkable[len(walkable) // 2], walkable[-1]
            ws.editor.project['layout']['annotations'] = [
                {'id': 'PT_STORE', 'kind': 'access_point', 'text': '物料库发料点', 'anchor': {'col': c0['col'], 'row': c0['row']}},
                {'id': 'PT_STN1', 'kind': 'workstation', 'text': '检修工位接驳点', 'anchor': {'col': c1['col'], 'row': c1['row']}},
                {'id': 'PT_STN2', 'kind': 'workstation', 'text': '蓄电池工位接驳点', 'anchor': {'col': c2['col'], 'row': c2['row']}},
            ]
            map_saved = _api_post(origin, token, 'maps/save', {'document_id': ws.document_id})

            field_trial_ov = dict(
                demo_defaults(),
                scenario_kind='field_trial',
                allow_tier_estimates=True,
                pickup_id='STORE',
                delivery_id='STATION',
                pickup_name='物料库发料点',
                delivery_name='检修工位接驳点',
                origin_s=0,
                end_s=37800,
                vehicles=[{'id': 'AGV_01', 'type_id': 'FORKLIFT_2T', 'capacity_kg': 2000.0, 'speed_mps': 1.5}],
                map_binding={
                    'map_path': map_saved['path'],
                    'pickup_name': '物料库发料点',
                    'delivery_name': '检修工位接驳点',
                    'routing_mode': 'strict_ground_aisle',
                    'speed_mps': 1.5,
                },
            )
            field_trial_ov.pop('vehicle', None)

            # Target snapshot (2026-12-13, op5 蓄电池检修 -> 蓄电池单节)
            plan_state_r1 = {
                'plan_date': '2026-12-13',
                'trains': [{
                    'slot': 'A',
                    'train_id': '06',
                    'batch_id': ld06['batch_id'],
                    'source_id': ld06['source_id'],
                    'maintenance_day': 1,
                    'selections': [{
                        'process_id': op5['process_id'],
                        'cars': [1],
                        'start_hour': 1,
                        'end_hour': 3,
                        'delivery_name': '蓄电池工位接驳点',
                    }],
                }],
                'overlay_params': field_trial_ov,
            }
            conf_r1 = _api_post(origin, token, 'delivery/daily/confirm', {
                'state': plan_state_r1, 'request_id': uuid4().hex,
            })
            assert conf_r1['revision'] == 1
            plan_state_r1['confirmed_plan_id'] = conf_r1['plan_id']
            snap_r1 = _api_post(origin, token, 'delivery/daily/build', plan_state_r1)
            assert snap_r1['ready'] is True

            # Decoy snapshot created AFTER snap_r1 (2026-12-14, op6 贯通道检修) so default newest case != snap_r1!
            decoy_state = {
                'plan_date': '2026-12-14',
                'trains': [{
                    'slot': 'A',
                    'train_id': '06',
                    'batch_id': ld06['batch_id'],
                    'source_id': ld06['source_id'],
                    'maintenance_day': 2,
                    'selections': [{
                        'process_id': op6['process_id'],
                        'cars': [2],
                        'start_hour': 2,
                        'end_hour': 4,
                        'delivery_name': '检修工位接驳点',
                    }],
                }],
                'overlay_params': field_trial_ov,
            }
            conf_decoy = _api_post(origin, token, 'delivery/daily/confirm', {
                'state': decoy_state, 'request_id': uuid4().hex,
            })
            decoy_state['confirmed_plan_id'] = conf_decoy['plan_id']
            snap_decoy = _api_post(origin, token, 'delivery/daily/build', decoy_state)
            assert snap_decoy['ready'] is True
            assert snap_decoy['snapshot_id'] != snap_r1['snapshot_id']

            # 3. Real Headless Browser Verification: Legacy Deep-Link Snapshot Identity + UI Solve + Material/TripSheet DOM + 3 Viewports
            launch_opts: dict = {'headless': True}
            if args.browser in ('chrome', 'msedge'):
                launch_opts['channel'] = args.browser
            browser = pw.chromium.launch(**launch_opts)
            page = browser.new_page()
            page.set_default_timeout(15000)
            page.on('pageerror', lambda err: report['errors'].append(str(err)))
            page.on('dialog', lambda dlg: dlg.accept())

            # 3a. Navigate via LEGACY `/plant-viewer?delivery_snapshot=<snap_r1>` while `snap_decoy` is newer!
            page.set_viewport_size({'width': 1440, 'height': 900})
            resp = page.goto(origin + f"/plant-viewer?delivery_snapshot={snap_r1['snapshot_id']}", wait_until='networkidle')
            assert resp and resp.ok
            page.wait_for_selector('#view-transport-dispatch:not([hidden])', timeout=10000)
            page.wait_for_function(
                'expected => document.getElementById("tdCaseSelect") && document.getElementById("tdCaseSelect").value === expected',
                arg='delivery:' + snap_r1['snapshot_id'],
                timeout=10000,
            )
            selected_case = page.locator('#tdCaseSelect').input_value()
            assert selected_case == 'delivery:' + snap_r1['snapshot_id'], (
                f'旧 delivery_snapshot 深链未载入指定快照: {selected_case} != delivery:{snap_r1["snapshot_id"]}'
            )
            materials_text = page.locator('#tdMaterialsBody').inner_text()
            assert '蓄电池单节' in materials_text and '蓄电池工位接驳点' in materials_text, (
                f'计划配送物料明细表未渲染目标快照真实物料: {materials_text[:200]}'
            )
            assert '[object Object]' not in materials_text

            # Check prerequisite disabled gates BEFORE solve
            assert page.locator('#tdCancelSolve').is_disabled(), '求解前「取消求解」按钮应处于禁用态'
            assert page.locator('#tdPrintSheets').is_disabled(), '求解前「A4 打印当前单据」按钮应处于禁用态'

            # Click `#tdSolve` in real browser UI to run CP-SAT & render TripSheet + Picking sheet
            assert page.locator('#tdSolve').is_enabled(), '载入有效快照后「开始求解」按钮应可用'
            assert '单运输任务' in page.locator('#tdConclusionHost').inner_text()
            desired = not snap_r1['snapshot'].get('features', {}).get('consolidation', False)
            page.locator('#tdConsolidation').set_checked(desired)
            with page.expect_request('**/api/plant/configure_consolidation') as option:
                page.locator('#tdSolve').click()
            change = option.value.post_data_json
            assert change['delivery_snapshot_id'] == snap_r1['snapshot_id'] and change['enable_consolidation'] == desired
            assert 'snapshot' not in change and 'provenance' not in change
            page.wait_for_function(
                '() => {'
                '  const area = document.getElementById("tdPrintArea");'
                '  const btn = document.getElementById("tdPrintSheets");'
                '  return area && btn && !btn.disabled && area.innerText.includes("蓄电池单节");'
                '}',
                timeout=20000,
            )
            sheet_dom = page.locator('#tdPrintArea').inner_text()
            assert '蓄电池单节' in sheet_dom and '蓄电池工位接驳点' in sheet_dom, '配送单 DOM 未渲染预期物料与卸货工位'
            assert '含估算项' in (page.locator('#tdSheetsCard').inner_text()), 'field_trial 配送单缺少估算水印提示'
            assert '[object Object]' not in page.evaluate('document.body.innerText')
            report['checks'].append('双快照防串载、旧 delivery_snapshot 深链定位、浏览器实点求解与物料/配送单 DOM 核对通过')

            # Verify REAL Browser CSV downloads by clicking `#tdExportDispatch` and `#tdExportPicking`
            for export_btn in ('#tdExportDispatch', '#tdExportPicking'):
                with page.expect_download(timeout=10000) as dl_info:
                    page.locator(export_btn).click()
                dl_path = dl_info.value.path()
                assert dl_path is not None
                dl_csv = Path(dl_path).read_text(encoding='utf-8-sig')
                assert '蓄电池单节' in dl_csv, f'{export_btn} 导出 CSV 缺少预期物料「蓄电池单节」'
                assert '含估算项' in dl_csv, f'{export_btn} 导出 CSV 缺少 field_trial 估算水印'
                assert '[object Object]' not in dl_csv
            latest_run_id = list(ws.plant.results.keys())[-1]
            page.locator('#tdJumpSheets').click()
            # Team-card CSS must never hide dispatch paperwork in print media.
            page.emulate_media(media='print')
            try:
                assert page.locator('#tdPrintArea .td-sheet-page').first.is_visible()
            finally:
                page.emulate_media(media='screen')
            page.locator('#tdCaseSelect').select_option('delivery:' + snap_decoy['snapshot_id'])
            for selector in ('#tdSolve', '#tdExportDispatch', '#tdExportPicking', '#tdPrintSheets', '#tdGoReview'):
                assert page.locator(selector).is_disabled(), f'更换快照后仍能对旧对象操作 {selector}'

            # The transport page is already mounted when a third snapshot is published.
            page.locator('.wb-sidebar [data-wb-nav="daily-ops"]').click()
            page.wait_for_selector('#opsAddTrain')
            rebuilt = _api_post(origin, token, 'delivery/daily/build-confirmed', {
                'confirmed_plan_id': conf_r1['plan_id'], 'confirmed_plan_revision': 1,
            })
            assert rebuilt['ready'] and 'snapshot' not in rebuilt
            expected = 'delivery:' + rebuilt['snapshot_id']
            with page.expect_request('**/api/plant/load_case') as loaded:
                page.evaluate("cid => WB.navigate('transport-dispatch', {case_id:cid})", expected)
            assert loaded.value.post_data_json == {'case_id': expected}
            assert page.locator('#tdCaseSelect').input_value() == expected and page.locator('#tdSolve').is_enabled()
            assert '蓄电池单节' in page.locator('#tdMaterialsBody').inner_text()
            page.locator('#tdPlanSource summary').click()
            page.locator('#tdPlan').select_option(conf_decoy['plan_id'])
            with page.expect_response('**/api/delivery/daily/build-confirmed') as response:
                page.locator('#tdBuildPlan').click()
            new_id = response.value.json()['snapshot_id']
            page.wait_for_function("id => document.querySelector('#tdCaseSelect').value === id && !document.querySelector('#tdSolve').disabled",
                                   arg='delivery:' + new_id)
            assert '蓄电池单节' not in page.locator('#tdMaterialsBody').inner_text()
            page.reload(wait_until='networkidle')
            assert page.locator('#tdCaseSelect').input_value() == 'delivery:' + new_id
            report['checks'].append('运输页二次进入、异页新建快照、已确认计划直接生成、按编号载入与刷新后保持一致')

            # 3b. 3-Viewport (`1440×900`, `1024×768`, `390×844`) First-Screen Unoccluded Reachability & Disabled Gate Checks
            views_and_entries = [
                ('overview', '/?view=overview', '[data-ov-go="daily-ops"]', None, None),
                ('daily-ops', '/?view=daily-ops', '#opsAddTrain', '#opsConfirm', None),
                ('review-calendar', f"/?view=review-calendar&tab=review&plan_id={conf_r1['plan_id']}", '[data-rv-tab="review"]', None, None),
                ('transport-dispatch', f"/?view=transport-dispatch&delivery_snapshot={snap_r1['snapshot_id']}", '#tdLoadCase', '#tdSolve', '#tdCancelSolve'),
                ('foundation-config', '/?view=foundation-config&tab=library', '#fcUploadBtn', '#fcPreviewBtn', '#fcActivateBtn'),
                ('system-admin', '/?view=system-admin', '#saRefreshAll', '#saApplyEnv', '#saRestoreBtn'),
                ('overview', '/?view=dashboard', '#ovRefresh', '#ovToday', None),
                ('vehicle-archive', '/?view=vehicle-archive', '#vaRefresh', '#vaSearch', None),
            ]

            for width, height in [(1440, 900), (1024, 768), (390, 844)]:
                page.set_viewport_size({'width': width, 'height': height})
                for view_id, rel_url, first_screen_sel, secondary_sel, disabled_gate_sel in views_and_entries:
                    v_resp = page.goto(origin + rel_url, wait_until='networkidle')
                    assert v_resp and v_resp.ok, f'{rel_url} HTTP {v_resp.status if v_resp else None}'
                    page.wait_for_selector(f'#view-{view_id}:not([hidden])', timeout=10000)

                    if view_id == 'overview':
                        assert not page.locator('[data-wb-nav="dashboard"]').count()
                        assert page.locator('#dbProject').is_visible() and '/ 43 列' in page.locator('#dbProject').inner_text()
                        assert page.locator('#ovGantt').is_visible() and page.locator('#dbTodayPanel').is_visible()
                        assert page.locator('.wb-disclose[aria-expanded="false"]').count() == 5
                    overflow = page.evaluate('document.documentElement.scrollWidth - window.innerWidth')
                    assert overflow <= 1, f'{view_id} @ {width}x{height} 存在横向溢出 (+{overflow}px)'

                    body_text = page.evaluate('document.body ? document.body.innerText : ""')
                    assert '[object Object]' not in body_text, f'{view_id} @ {width}x{height} 出现 [object Object]'

                    # Topbar badge unoccluded hit-test
                    badge_unoccluded = page.locator('#wbEnvBadge').evaluate(
                        'e => {'
                        '  const r = e.getBoundingClientRect();'
                        '  if (r.width <= 0 || r.height <= 0 || r.top < 0 || r.right > window.innerWidth) return false;'
                        '  const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);'
                        '  return Boolean(hit && (e === hit || e.contains(hit)));'
                        '}'
                    )
                    assert badge_unoccluded, f'{view_id} @ {width}x{height} 顶部环境徽章不可见或被遮挡'

                    # First-screen entry MUST reside strictly inside initial viewport AND pass elementFromPoint without scrolling
                    entry_ok = page.locator(first_screen_sel).first.evaluate(
                        'e => {'
                        '  const r = e.getBoundingClientRect();'
                        '  if (r.width <= 0 || r.height <= 0 || r.left < 0 || r.right > window.innerWidth) return false;'
                        '  if (r.top < 0 || r.bottom > window.innerHeight) return false;'
                        '  const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);'
                        '  return Boolean(hit && (e === hit || e.contains(hit)));'
                        '}'
                    )
                    assert entry_ok, f'{view_id} @ {width}x{height} 首屏入口控件 {first_screen_sel} 不在首屏或被遮挡'

                    # Secondary action control must ALSO pass real elementFromPoint hit-testing (zero occlusion after scroll if needed)
                    if secondary_sel:
                        sec_loc = page.locator(secondary_sel).first
                        sec_loc.scroll_into_view_if_needed()
                        sec_ok = sec_loc.evaluate(
                            'e => {'
                            '  const r = e.getBoundingClientRect();'
                            '  if (r.width <= 0 || r.height <= 0 || r.left < 0 || r.right > window.innerWidth) return false;'
                            '  if (r.top < 0 || r.bottom > window.innerHeight) return false;'
                            '  const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);'
                            '  return Boolean(hit && (e === hit || e.contains(hit)));'
                            '}'
                        )
                        assert sec_ok, f'{view_id} @ {width}x{height} 主要操作按钮 {secondary_sel} 被遮挡或越界'

                    if disabled_gate_sel:
                        assert page.locator(disabled_gate_sel).first.is_disabled(), (
                            f'{view_id} @ {width}x{height} 前置未满足时 {disabled_gate_sel} 应处于禁用态'
                        )

                if width == 390:
                    toggle = page.locator('#wbMenuToggle')
                    assert toggle.is_visible(), '390x844 缺少移动端导航菜单按钮'
                    toggle.click()
                    drawer_clear = page.evaluate(
                        '() => {'
                        '  const tb = document.querySelector(".wb-topbar").getBoundingClientRect();'
                        '  const sb = document.querySelector(".wb-sidebar").getBoundingClientRect();'
                        '  return sb.top >= tb.bottom - 1.5;'
                        '}'
                    )
                    assert drawer_clear, '390x844 侧滑抽屉顶部遮挡两行顶栏'
                    page.locator('#wbDrawerBackdrop').click(force=True)

                report['viewports'].append(f'{width}x{height}')

            # 3c. Verify PLAN_SUPERSEDED lock in both API and live Browser DOM after Rev 2 re-confirmation
            plan_state_r2 = json.loads(json.dumps(plan_state_r1))
            plan_state_r2['trains'][0]['selections'][0]['start_hour'] = 3
            plan_state_r2['trains'][0]['selections'][0]['end_hour'] = 5
            conf_r2 = _api_post(origin, token, 'delivery/daily/confirm', {
                'plan_id': conf_r1['plan_id'],
                'base_revision': 1,
                'state': plan_state_r2,
                'change_note': '发布门禁改排时段验证旧方案失效锁',
                'request_id': uuid4().hex,
            })
            assert conf_r2['revision'] == 2
            _api_post(origin, token, 'delivery/daily/build', plan_state_r2)

            stale_sheet = _api_post(origin, token, 'plant/trip_sheets', {'run_id': latest_run_id})
            assert stale_sheet['eligible'] is False
            assert stale_sheet['superseded'] is True
            assert stale_sheet['watermark'] == '[计划已改排失效·禁止派车]'

            page.set_viewport_size({'width': 1440, 'height': 900})
            page.goto(origin + f"/?view=transport-dispatch&delivery_snapshot={snap_r1['snapshot_id']}", wait_until='networkidle')
            page.wait_for_function(
                '() => document.getElementById("tdConclusionHost") && '
                '(document.getElementById("tdConclusionHost").innerText.includes("改排") || '
                'document.getElementById("tdConclusionHost").innerText.includes("失效") || '
                'document.getElementById("tdConclusionHost").innerText.includes("禁止派车"))',
                timeout=10000,
            )
            assert page.locator('#tdPrintSheets').is_disabled(), '计划改排失效后「A4 打印当前单据」按钮必须锁定禁用'
            report['checks'].append('1440×900 / 1024×768 / 390×844 七大视图及旧看板入口首屏无遮挡、前置禁用门禁及 Rev 2 浏览器失效锁验证通过')

            page.goto(origin + '/?view=vehicle-archive', wait_until='networkidle')
            page.locator('#vaScopeSelect').select_option('all')
            archive = page.locator('[data-va-act="archive"]')
            archive.wait_for(state='visible')
            assert archive.is_disabled() and '待回顾' in page.locator('#vaDetail').inner_text()
            page.locator('#vaSearch').fill('查不到的车辆')
            assert archive.count() == 0 and page.locator('#vaUploadForm').count() == 0
            page.locator('#vaSearch').fill('06')
            archive.wait_for(state='visible')
            assert archive.get_attribute('data-batch-id') == act06['batch_id']

            pid = conf_decoy['plan_id']
            page.goto(origin + '/?view=review-calendar&tab=review&plan_id=' + pid, wait_until='networkidle')
            page.locator('#rvPlanSearch').fill('不存在的计划')
            assert not page.locator('#rvPlanList [data-plan-id]').count()
            assert not page.locator('#rvDetail [data-act="confirm"]').count()
            page.locator('#rvResetFilters').click()
            page.locator(f'#rvPlanList [data-plan-id="{pid}"]').click()
            page.locator('details[data-pkg-details] summary').first.click()
            page.locator('[data-field="delivered_qty"]').first.fill('0.5')
            page.locator('[data-act="delivery-all-ok"]').click()
            assert page.locator('[data-field="delivered_qty"]').first.input_value() == '0.5'
            assert page.locator('[data-field="status"]').first.input_value() == ''
            assert page.locator('[data-field="status"]').nth(1).input_value() == 'delivered'
            assert page.locator('[data-field="received_qty"]').nth(1).input_value() == '0'
            with page.expect_response(lambda r: r.url.endswith('/api/completion/save')) as response:
                page.locator('[data-act="save"]').click()
            assert response.value.ok
            saved = _api_post(origin, token, 'completion/detail', {'plan_id': pid})
            assert saved['plan']['has_draft'] and not saved['effective_review']
            assert saved['review']['deliveries'][0]['delivered_qty'] == '0.5'
            report['checks'].append('打印样式、快照切换、筛选与详情一致、例外保留、送达不代签、未填全草稿通过')
            assert not report['errors'], f"浏览器控制台异常: {report['errors']}"
            browser.close()
            server.shutdown()
            server.server_close()
            server = None
            if app.WORKSPACE.delivery._local_store is not None:
                app.WORKSPACE.delivery._local_store.close_all()

        print('WORKBENCH_RELEASE_OK ' + json.dumps(report, ensure_ascii=False))
        return 0
    finally:
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            server.server_close()
        if app.WORKSPACE is not None and getattr(app.WORKSPACE, 'delivery', None) is not None:
            st = getattr(app.WORKSPACE.delivery, '_local_store', None)
            if st is not None:
                st.close_all()
        app.ROOT = prev_root
        app.WORKSPACE = prev_ws
        if prev_data_dir is None:
            os.environ.pop('LOGISTICS_DATA_DIR', None)
        else:
            os.environ['LOGISTICS_DATA_DIR'] = prev_data_dir


if __name__ == '__main__':
    raise SystemExit(main())
