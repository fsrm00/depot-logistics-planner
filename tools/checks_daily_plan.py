"""Isolated real-browser daily planning acceptance; invoked by run_checks."""
import datetime
import json
from pathlib import Path
import sys
import threading

from check_runtime import ROOT
sys.path.insert(0, str(ROOT))


def main():
    import app
    from playwright.sync_api import sync_playwright, expect
    out = ROOT / 'checks' / 'daily_plan_browser' / datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    out.mkdir(parents=True, exist_ok=True)
    report = {'checks': [], 'errors': [], 'evidence': '库内双列测试样例、真实浏览器、隔离副本'}
    server = app.bind_server(app.Handler, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f'http://127.0.0.1:{server.server_port}'
    report['url'] = origin + '/daily-plan'
    try:
        with sync_playwright() as pw:
            from contextlib import closing
            from local_data import data_directory
            from unified_flow import prepare_trains
            import sqlite3
            isolated = data_directory(ROOT)
            isolated.mkdir(parents=True, exist_ok=False)
            source = ROOT / 'data/logistics.sqlite3'
            with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as src, \
                    closing(sqlite3.connect(isolated / 'logistics.sqlite3')) as dest:
                src.backup(dest)
            app.WORKSPACE = app.Workspace()
            trains = prepare_trains(app.WORKSPACE)
            from unified_flow import prepare_template
            template = prepare_template(app.WORKSPACE)
            browser = pw.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': 1440, 'height': 900})
            page.set_default_timeout(12000)
            page.on('pageerror', lambda e: report['errors'].append(str(e)))
            page.goto(origin + '/daily-plan?parameter_version_id=' + template['id'])
            expect(page.locator('#status')).to_contain_text('按车号与批次')
            expect(page.locator('#build')).to_be_disabled()
            page.locator('#planDate').fill('2027-03-01')
            page.locator('#loadActive').click()
            expect(page.locator('#status')).to_contain_text('B 列已载入', timeout=20000)
            for t in trains:
                slot = t['slot']
                page.locator('#filter' + slot).select_option('all')
                page.locator('#search' + slot).fill('客室空调机组安装')
                row = page.locator(f'#catalog{slot} [data-process-id="{t["selections"][0]["process_id"]}"]')
                row.locator('.choose').check()
                row.locator('.start').select_option('2' if slot == 'A' else '3')
                for n in (2, 3, 4, 5, 6): row.locator(f'[data-car="{n}"]').uncheck()
            page.locator('#previewBtn').click()
            expect(page.locator('#preview')).to_contain_text('2 道计划工序')
            report['checks'].append('两列手选、分别修改车厢与时段、预览2道工序')
            page.locator('#draftName').fill('两列车计划浏览器验收')
            page.locator('#save').click()
            expect(page.locator('#status')).to_contain_text('计划草稿已保存')
            report['checks'].append('参数版本随计划草稿保存')
            page.locator('#confirmTodayBtn').click()
            page.locator('#confirmPlanOk').click()
            expect(page.locator('#confirmTodayNote')).to_contain_text('已确认')
            page.locator('#build').click()
            expect(page.locator('#result')).to_contain_text('条运输任务')
            expect(page.locator('#open')).to_be_visible()
            report['checks'].append('统一快照包含两列的运输任务，共用车队')
            page.locator('#save').click()
            expect(page.locator('#status')).to_contain_text('计划草稿已保存')
            with page.expect_download() as info: page.locator('#export').click()
            info.value.save_as(out / '两列车当日计划.json')
            exported = json.loads((out / '两列车当日计划.json').read_text(encoding='utf-8'))
            assert {t['train_id'] for t in exported['provenance']['sidecar']['tasks']} == {'06', '07'}
            page.locator('#open').click()
            expect(page.locator('#statusBanner')).to_contain_text('已从计划导入工作台载入快照')
            page.locator('#solveBtn').click()
            expect(page.locator('#kpiAudit')).to_contain_text('通过', timeout=20000)
            report['checks'].append('打开实际算法回放页、求解并通过独立审计')
            page.locator('a[href="/production"]').first.click()
            page.locator('a[href="/daily-plan"]').first.click()
            expect(page.locator('#status')).to_contain_text('按车号与批次')
            page.locator('#drafts').select_option('两列车计划浏览器验收')
            page.locator('#restore').click()
            expect(page.locator('#status')).to_contain_text('已恢复两列车')
            expect(page.locator('#trainIdB')).to_have_value('07')
            expect(page.locator('#selectedB .start').first).to_have_value('3')
            page.locator('#build').click()
            expect(page.locator('#result')).to_contain_text('条运输任务')
            report['checks'].append('返回当日计划、恢复双列草稿、再次生成成功')
            # Any edit must invalidate the previous solver link and export.
            page.locator('#planDate').fill('2026-12-09')
            expect(page.locator('#open')).to_be_hidden()
            expect(page.locator('#export')).to_be_disabled()
            report['checks'].append('修改计划后旧快照入口立即失效')
            for width, height in ((1440,900), (1024,768), (390,844)):
                page.set_viewport_size({'width':width,'height':height})
                page.evaluate('window.scrollTo(0,0)')
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), '页面横向溢出'
                for id in ('previewBtn','build'):
                    assert page.locator('#'+id).evaluate('e=>{const r=e.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth&&r.top>=0&&r.bottom<=innerHeight&&e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))}'), id+'被遮挡'
                page.screenshot(path=str(out/f'view-{width}.png'), full_page=False)
                report['checks'].append(f'{width}×{height}无横向溢出、主要操作固定可达')
            assert not report['errors'], report['errors']
            browser.close()
        report['passed'] = True
    except Exception as error:
        report['passed'] = False
        report['failure'] = repr(error)
        if 'page' in locals(): report['url'] = page.url
        raise
    finally:
        server.shutdown()
        server.server_close()
        (out / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
