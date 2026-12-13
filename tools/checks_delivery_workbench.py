"""Real-browser acceptance for /delivery-workbench (isolated loopback server).

Runs the whole loop the user asked for: load builtin demo -> pick day -> tick an
exact-name candidate -> apply -> fill synthetic params -> apply -> build snapshot
-> open /plant-viewer?delivery_snapshot=... -> solve -> verify replay, then the
three required viewports (1440x900, 1024x768, 390x844) for entry reachability.
"""
from __future__ import annotations

import datetime
import json
import sys
import threading
import traceback

from check_runtime import ROOT

sys.path.insert(0, str(ROOT))

DRAFT_NAME = '浏览器自测_第11天试点'


def main():
    print('启动计划导入工作台真实浏览器验收', flush=True)
    import app
    from playwright.sync_api import expect, sync_playwright

    output = ROOT / 'checks' / 'delivery_workbench_runs' / datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    output.mkdir(parents=True)
    report = {'checks': [], 'page_errors': [], 'failed': [], 'evidence': '内置演示样例 + 合成测试参数的真实浏览器操作'}
    draft_path = ROOT / 'projects' / 'delivery_drafts' / f'{DRAFT_NAME}.json'

    app.WORKSPACE = app.Workspace()
    server = app.bind_server(app.Handler, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f'http://127.0.0.1:{server.server_port}'

    def check(label, ok=True):
        report['checks'].append(label) if ok else report['failed'].append(label)
        print(('通过：' if ok else '失败：') + label, flush=True)
        return ok

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome', headless=True, timeout=20000)
            page = browser.new_page(viewport=dict(width=1440, height=900))
            page.set_default_timeout(12000)
            page.on('pageerror', lambda error: report['page_errors'].append(str(error)))

            # --- the foundation landing page distributes to import/reconciliation
            page.goto(origin + '/foundation')
            page.locator('a[href^="/delivery-workbench"]').first.click()
            page.wait_for_url(origin + '/delivery-workbench**')
            page.wait_for_function('!!document.getElementById("loadBtn") && !document.getElementById("loadBtn").disabled')
            # Presets arrive asynchronously; wait for them so the radio default is settled.
            page.wait_for_function(
                '(() => { const t = document.getElementById("sourceHint").textContent;'
                ' return t.includes("已探测到") || t.includes("未探测到"); })()')
            check('基础信息域入口进入计划与BOM核对工作台', '/delivery-workbench' in page.url)
            check('全局导航提供返回总览、基础信息域和物流域',
                  all(page.locator(f'a[href="{p}"]').count() >= 1 for p in ['/', '/foundation', '/logistics']))
            expect(page.locator('#restoreDraftBtn')).to_be_disabled()
            expect(page.locator('#applyMappingBtn')).to_be_disabled()
            expect(page.locator('#buildBtn')).to_be_disabled()
            check('未载入时第2/4步按钮禁用且给出前置条件',
                  '前置条件' in page.locator('#applyHint').inner_text()
                  and '前置条件' in page.locator('#buildHint').inner_text())

            # --- step 1: load builtin demo
            page.locator('#sourceModeDemo').check()
            page.locator('#loadBtn').click()
            page.wait_for_function('document.getElementById("caseSelect").value === "demo-06car"')
            check('内置演示样例载入成功并列出案例', page.locator('#caseSelect').input_value() == 'demo-06car')

            # --- step 2: recommended pilot day + exact candidate
            page.wait_for_function('document.querySelectorAll("#pilotChips .chip").length >= 1')
            chips = page.locator('#pilotChips .chip')
            check('推荐试点日以可点击按钮呈现', chips.count() >= 1)
            chips.filter(has_text='第11天').first.click()
            page.wait_for_function('document.getElementById("exactList").querySelectorAll("input[type=checkbox]").length > 0')
            check('选择第11天后出现精确同名候选', page.locator('#exactList input[type=checkbox]').count() >= 1)
            expect(page.locator('#applyMappingBtn')).to_be_disabled()
            first = page.locator('#exactList input[type=checkbox]').first
            first.check()
            page.wait_for_function('!document.getElementById("applyMappingBtn").disabled')
            check('勾选候选后「应用到当前视图」启用', not page.locator('#applyMappingBtn').is_disabled())
            page.locator('#applyMappingBtn').click()
            page.wait_for_function('document.getElementById("mappingSummary").textContent.includes("锚点 3")')
            check('应用精确同名候选后内存映射增加 1 条锚点',
                  '锚点 3' in page.locator('#mappingSummary').inner_text())
            check('基准 mapping.json 未被改写',
                  '1.0.0-20261202' in (ROOT / 'checks/input-review-20261130/DSH-integration/mapping.json')
                  .read_text(encoding='utf-8'))

            # --- step 2 tabs
            for tab_id, panel_id in (('tabMapped', 'mappedList'), ('tabFuzzy', 'fuzzyList'), ('tabDay', 'dayList')):
                page.locator('#' + tab_id).click()
                page.wait_for_function(f'document.getElementById("{panel_id}").offsetParent !== null')
            check('四类映射分标签可分别查看', True)
            page.locator('#tabExact').click()

            # --- save draft
            page.locator('#draftName').fill(DRAFT_NAME)
            page.locator('#saveDraftBtn').click()
            page.wait_for_function('document.getElementById("statusBanner").textContent.includes("已保存为草稿")')
            check('保存处理进度草稿写入 projects/delivery_drafts/', draft_path.is_file())
            saved = json.loads(draft_path.read_text(encoding='utf-8'))
            check('草稿记录单日与内存映射（不是求解结果）',
                  saved['state']['days'] == [11] and len(saved['state']['mapping']['instances']) == 3
                  and 'snapshot' not in saved['state'])

            # --- step 3: synthetic parameters
            page.locator('#fillSyntheticBtn').click()
            page.wait_for_function('document.querySelector("#pickupId").value.length > 0')
            check('一键填入合成测试参数并在界面醒目标注',
                  'synthetic' in page.locator('#syntheticNote').inner_text()
                  and not page.locator('#syntheticNote').is_hidden())
            expect(page.locator('#buildBtn')).to_be_disabled()
            page.locator('#applyParamsBtn').click()
            page.wait_for_function('document.getElementById("gapsBox").className.includes("ok")')
            check('参数齐备后第4步门禁清零、生成按钮启用', not page.locator('#buildBtn').is_disabled())

            # --- step 4: build snapshot
            page.locator('#buildBtn').click()
            page.wait_for_function('document.getElementById("snapshotSummary").textContent.includes("snapshot_id=")')
            check('生成求解快照成功并显示 problem_id/input_hash',
                  'problem_id=' in page.locator('#snapshotSummary').inner_text())
            check('生成结果只启导出与打开回放，不冒充已求解',
                  not page.locator('#exportSnapshotBtn').is_disabled()
                  and not page.locator('#openPlantBtn').is_disabled()
                  and '不是求解结果' in page.locator('#snapshotSummary').inner_text())

            # 第 4 步之后再把同一份草稿保存一次：这次才包含已应用的运输参数。
            page.locator('#saveDraftBtn').click()
            page.wait_for_function('document.getElementById("statusBanner").textContent.includes("已保存为草稿")')
            saved_full = json.loads(draft_path.read_text(encoding='utf-8'))
            check('再次保存草稿会包含已应用的合成参数',
                  (saved_full['state'].get('overlay_params') or {}).get('pickup_id') == 'DEMO_STORE')

            # --- open plant viewer through the real link and solve
            with page.context.expect_page() as new_page_info:
                page.locator('#openPlantBtn').click()
            viewer = new_page_info.value
            viewer.set_default_timeout(20000)
            viewer.on('pageerror', lambda error: report['page_errors'].append(str(error)))
            viewer.wait_for_load_state()
            check('打开厂内求解与回放带 delivery_snapshot 参数',
                  'delivery_snapshot=' in viewer.url)
            viewer.wait_for_function('document.getElementById("statusBanner").textContent.includes("已从计划导入工作台载入快照")')
            check('回放页自动载入配送快照并更新 KPI',
                  'synthetic' in viewer.locator('#kpiSource').inner_text()
                  and not viewer.locator('#solveBtn').is_disabled())
            viewer.locator('#solveBtn').click()
            viewer.wait_for_function('document.getElementById("kpiStatus").textContent !== "待求解"')
            status = viewer.locator('#kpiStatus').inner_text()
            audit = viewer.locator('#kpiAudit').inner_text()
            check(f'回放页直接求解通过（status={status}, audit={audit}）',
                  status in ('PROVEN_OPTIMAL', 'FEASIBLE') and audit.startswith('通过'))
            check('求解后动作账本非空且可回放',
                  '0 条动作' not in viewer.locator('#actionCountLabel').inner_text())
            viewer.close()

            # --- restore draft from a fresh page
            page.reload()
            page.wait_for_function('!!document.getElementById("draftSelect") && document.getElementById("draftSelect").options.length > 1')
            page.locator('#draftSelect').select_option(DRAFT_NAME)
            page.wait_for_function('!document.getElementById("restoreDraftBtn").disabled')
            page.locator('#restoreDraftBtn').click()
            page.wait_for_function('document.getElementById("statusBanner").textContent.includes("已恢复草稿")')
            page.wait_for_function('document.getElementById("mappingSummary").textContent.includes("锚点 3")')
            check('恢复草稿带回内存映射与单日',
                  '锚点 3' in page.locator('#mappingSummary').inner_text()
                  and page.locator('#daySelect').input_value() == '11')
            check('恢复草稿带回合成参数且仍标注 synthetic',
                  page.locator('#pickupId').input_value() == 'DEMO_STORE'
                  and not page.locator('#syntheticNote').is_hidden())
            expect(page.locator('#buildBtn')).to_be_disabled()
            check('恢复后参数未被自动当作已应用（门禁仍关闭，需重新「应用参数」）',
                  page.locator('#buildBtn').is_disabled())
            page.locator('#applyParamsBtn').click()
            page.wait_for_function('document.getElementById("gapsBox").className.includes("ok")')
            check('恢复参数后重新应用即可再次生成快照', not page.locator('#buildBtn').is_disabled())
            page.locator('#buildBtn').click()
            page.wait_for_function('document.getElementById("snapshotSummary").textContent.includes("snapshot_id=")')
            check('恢复草稿后可再次生成求解快照',
                  'snapshot_id=' in page.locator('#snapshotSummary').inner_text())

            # --- responsive: first-screen entry, no overflow, every step reachable
            page.evaluate('window.scrollTo(0,0)')
            for width, height in ((1440, 900), (1024, 768), (390, 844)):
                page.set_viewport_size(dict(width=width, height=height))
                page.wait_for_timeout(180)
                page.evaluate('window.scrollTo(0,0)')
                no_overflow = page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
                check(f'{width}×{height} 无横向溢出', no_overflow)

                def on_first_screen(selector, label):
                    box = page.locator(selector).first.bounding_box()
                    ok = bool(box) and box['x'] >= -1 and box['y'] >= -1 \
                        and box['x'] + box['width'] <= width + 1 and box['y'] + box['height'] <= height + 1
                    check(f'{width}×{height} 首屏可见：{label}', ok)

                on_first_screen('a[href="/"]', '返回总览')
                on_first_screen('a[href="/logistics"]', '物流规划域')
                on_first_screen('#loadBtn', '第 1 步「载入数据」')
                on_first_screen('a[href="#step2"]', '流程条第 2 步入口')

                clipped = page.evaluate('''() => [...document.querySelectorAll('.step-card button, .top-actions a')]
                    .filter((el) => el.offsetParent !== null)
                    .filter((el) => { const r = el.getBoundingClientRect();
                        return r.left < -1 || r.right > innerWidth + 1; })
                    .map((el) => el.id || el.textContent.trim().slice(0, 12))''')
                check(f'{width}×{height} 所有按钮未被横向裁切', clipped == [])

                # The flow bar is the explicit "go to this step" navigation; after
                # using it the step's primary button must be fully on screen.
                for anchor, target, label in (('#step3', 'applyParamsBtn', '应用参数'),
                                              ('#step4', 'buildBtn', '生成求解快照')):
                    page.locator(f'a[href="{anchor}"]').first.click()
                    page.wait_for_timeout(320)
                    box = page.locator('#' + target).bounding_box()
                    reachable = bool(box) and box['x'] >= -1 and box['y'] >= -1 \
                        and box['x'] + box['width'] <= width + 1 and box['y'] + box['height'] <= height + 1
                    check(f'{width}×{height} 经流程条第 {anchor[-1]} 步进入后「{label}」完整可见', reachable)
                    page.evaluate('window.scrollTo(0,0)')
                page.screenshot(path=str(output / f'工作台-{width}.png'), full_page=False)
            page.set_viewport_size(dict(width=1440, height=900))
            page.evaluate('window.scrollTo(0,0)')
            page.screenshot(path=str(output / '工作台-全页.png'), full_page=True)
            browser.close()

        check('浏览器无脚本异常', not report['page_errors'])
        report['status'] = 'passed' if not report['failed'] else 'failed'
        return 0 if not report['failed'] else 1
    except Exception:
        report['status'] = 'failed'
        report['error'] = traceback.format_exc()
        print(report['error'], flush=True)
        return 1
    finally:
        server.shutdown()
        server.server_close()
        draft_path.unlink(missing_ok=True)
        (output / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print('产物：' + str(output), flush=True)


if __name__ == '__main__':
    raise SystemExit(main())
