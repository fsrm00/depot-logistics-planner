"""Real-browser drawing, zoning, UTF-8/BOM save/open, and export checks."""
import argparse
from contextlib import nullcontext
import datetime
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import traceback
from uuid import uuid4

from check_runtime import ROOT, project_python, source_fingerprints


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--browser', choices=['chrome', 'msedge', 'chromium'], default='chrome')
    parser.add_argument('--panel-improvements', action='store_true')
    parser.add_argument('--launcher', action='store_true')
    args = parser.parse_args()
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    artifacts = ROOT / 'checks' / 'ui_runs' / stamp
    artifacts.mkdir(parents=True)
    started = time.perf_counter()
    report = dict(start=datetime.datetime.now().astimezone().isoformat(), cwd=str(ROOT),
                  python=sys.executable, browser_channel=args.browser, source_sha256=source_fingerprints(),
                  artifacts=str(artifacts), checks=[], screenshots=[], evidence_kind='真实浏览器；本工作树自造样例')
    server = None
    page = None
    context = None
    browser = None
    driver = None
    exchanges = []
    exit_code = 1
    server_log = (artifacts / 'server.log').open('wb')
    try:
        from playwright.sync_api import expect, sync_playwright
        assert Path(sys.executable).resolve() == project_python().resolve()
        server_command = [str(project_python()), '-X', 'utf8', '-u', 'app.py', '--port', '0', '--no-browser']
        if args.launcher:
            import os
            server_command = [os.environ.get('COMSPEC', 'cmd.exe'), '/d', '/c',
                              str(ROOT / '启动场地绘制.cmd'), '--no-browser']
        server = subprocess.Popen(server_command, cwd=ROOT, stdout=server_log, stderr=subprocess.STDOUT,
                                  creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0)
        report.update(server_pid=server.pid, server_command=server_command)
        deadline = time.perf_counter() + 10
        origin = None
        while time.perf_counter() < deadline:
            if server.poll() is not None:
                raise RuntimeError('应用启动失败：' + (artifacts / 'server.log').read_text(encoding='utf-8-sig', errors='replace'))
            match = re.search(r'http://127\.0\.0\.1:\d+', (artifacts / 'server.log').read_text(encoding='utf-8-sig'))
            if match:
                origin = match.group()
                break
            time.sleep(0.05)
        if origin is None:
            raise TimeoutError('应用启动超过 10 秒')
        report['origin'] = origin

        def checked(label, condition):
            report['checks'].append(dict(label=label, status='已通过' if condition else '失败',
                                         elapsed_seconds=round(time.perf_counter() - started, 3)))
            write_json(artifacts / 'ui_result.json', report)
            if not condition:
                raise AssertionError(label)
            print(label + '：已通过', flush=True)

        driver = sync_playwright().start()
        with nullcontext(driver) as playwright:
            options = dict(headless=True, timeout=15000)
            if args.browser != 'chromium':
                options['channel'] = args.browser
            browser = playwright.chromium.launch(**options)
            report['browser_version'] = browser.version
            context = browser.new_context(viewport=dict(width=1440, height=1000), locale='zh-CN', device_scale_factor=1)
            context.set_default_timeout(5000)
            context.tracing.start(screenshots=True, snapshots=True, sources=True)
            page_errors = []

            def new_page():
                current = context.new_page()
                current.on('pageerror', lambda error: page_errors.append(str(error)))
                current.goto(origin + '/map-editor', wait_until='networkidle', timeout=10000)
                expect(current.locator('#message')).to_contain_text('先试画')
                return current

            page = new_page()

            def state():
                response = page.request.get(origin + '/api/state', timeout=3000)
                assert response.status == 200
                body = response.json()
                safe = dict(body)
                safe['token'] = '<redacted>'
                exchanges.append(dict(method='GET', path='/api/state', status=200, response=safe))
                return body

            def action(route, operation):
                with page.expect_response(lambda response: response.url == origin + '/api/' + route, timeout=5000) as pending:
                    operation()
                response = pending.value
                body = response.json()
                exchanges.append(dict(method='POST', path='/api/' + route,
                                      request=response.request.post_data_json, status=response.status, response=body))
                write_json(artifacts / 'http.json', exchanges)
                assert response.status == 200, body
                assert not body.get('result', {}).get('issues'), body
                return body

            page.locator('#new').click()
            page.locator('#newName').fill('界面验收中文仓库')
            page.locator('#newCols').fill('20')
            page.locator('#newRows').fill('10')
            page.once('dialog', lambda dialog: dialog.accept())
            created = action('new', lambda: page.locator('#newSubmit').click())
            expect(page.locator('#projectTitle')).to_have_text('界面验收中文仓库')
            checked('真实面板新建20×10、200m²空白场地', created['project']['layout']['grid']['columns'] == 20 and
                    created['project']['layout']['grid']['rows'] == 10 and created['project']['layout']['cells'] == [])

            def grid_point(column, row):
                viewport = page.evaluate('({zoom,panX,panY})')
                rectangle = page.locator('#canvas').bounding_box()
                return (rectangle['x'] + viewport['panX'] + (column + 0.5) * viewport['zoom'],
                        rectangle['y'] + viewport['panY'] + (row + 0.5) * viewport['zoom'])

            def drag_rectangle():
                first = grid_point(2, 3)
                last = grid_point(6, 6)
                page.mouse.move(*first)
                page.mouse.down()
                page.mouse.move(*last, steps=8)
                page.mouse.up()

            page.get_by_role('button', name='地面', exact=True).click()
            page.locator('[data-tool="rectangle"]').click()
            painted = action('command', drag_rectangle)
            checked('实际Canvas矩形涂地形恰好20格', len(painted['project']['layout']['cells']) == 20 and
                    all(cell['terrain_id'] == 'T_GROUND' for cell in painted['project']['layout']['cells']))
            page.once('dialog', lambda dialog: dialog.accept('收货区 A'))
            action('command', lambda: page.locator('#zoneCreate').click())
            page.locator('[data-tool="select"]').click()
            drag_rectangle()
            expect(page.locator('#selection')).to_contain_text('20 格 / 20 m²')
            assigned = action('command', lambda: page.locator('#assign').click())
            zone_id = assigned['project']['layout']['zones'][0]['id']
            checked('真实面板划区及选区面积20m²', sum(cell['zone_id'] == zone_id for cell in assigned['project']['layout']['cells']) == 20)
            expect(page.locator('#zoneStats')).to_contain_text('覆盖总面积：20 m²')
            page.get_by_role('button', name='墙体', exact=True).click()
            page.locator('[data-tool="brush"]').click()
            wall = action('command', lambda: page.mouse.click(*grid_point(3, 4)))
            checked('实际笔刷改一格墙体并保留分区总面积', len(wall['project']['layout']['cells']) == 20 and
                    sum(cell['terrain_id'] == 'T_WALL' for cell in wall['project']['layout']['cells']) == 1 and
                    all(cell['zone_id'] == zone_id for cell in wall['project']['layout']['cells']))
            expect(page.locator('#zoneStats')).to_contain_text('覆盖总面积：20 m²')
            expect(page.locator('#zoneStats')).to_contain_text('墙体：1 m²')
            screenshot = artifacts / '01_绘制分区.png'
            page.screenshot(path=str(screenshot), full_page=True)
            report['screenshots'].append(str(screenshot.relative_to(ROOT)))
            relative_save = f'UI验收_{uuid4().hex}/中文仓库方案.json'
            page.locator('#save').click()
            page.locator('#savePath').fill(relative_save)
            saved = action('save', lambda: page.locator('#saveSubmit').click())
            saved_path = Path(saved['receipt']['path'])
            saved_project = json.loads(saved_path.read_text(encoding='utf-8-sig'))
            checked('真实保存中文路径和文件，dirty变为false', saved_path.is_file() and not saved['dirty'] and saved_project == saved['project'])
            report['saved_fixture'] = str(saved_path)
            with page.expect_download(timeout=5000) as download_pending:
                page.locator('#export').click()
            exported_path = artifacts / '布局导出.json'
            download_pending.value.save_as(str(exported_path))
            exported = json.loads(exported_path.read_text(encoding='utf-8-sig'))
            checked('浏览器下载纯布局JSON与保存内容一致', exported == dict(schema_version='0.2.0', layout=saved_project['layout']))
            bom_path = artifacts / '带BOM中文方案.json'
            bom_path.write_bytes(b'\xef\xbb\xbf' + saved_path.read_bytes())
            page.close()
            page = new_page()
            previous_id = state()['document_id']
            with page.expect_file_chooser(timeout=5000) as file_pending:
                page.locator('#open').click()
            reopened = action('open', lambda: file_pending.value.set_files(str(bom_path)))
            checked('关闭页面再打开BOM文件，布局/分区/名称保持', reopened['project'] == saved_project and
                    reopened['document_id'] != previous_id and not reopened['dirty'] and not reopened['can_undo'])
            expect(page.locator('#projectTitle')).to_have_text('界面验收中文仓库')
            expect(page.locator('#zoneStats')).to_contain_text('覆盖总面积：20 m²')
            validated = action('validate', lambda: page.locator('#validate').click())
            checked('面板检查实际Python布局无问题', validated['issues'] == [])
            screenshot = artifacts / '02_中文BOM重开.png'
            page.screenshot(path=str(screenshot), full_page=True)
            report['screenshots'].append(str(screenshot.relative_to(ROOT)))
            if args.panel_improvements:
                before_zoom = state()['project']
                expect(page.locator('#zoomLabel')).to_contain_text('比例')
                tooltip = page.locator('#zoomLabel').get_attribute('title')
                checked('DS缩放提示说明28px基准与1m物理格', '28' in tooltip and '1 m × 1 m' in tooltip)
                old_zoom = page.locator('#zoomLabel').inner_text()
                page.locator('#zoomIn').click()
                expect(page.locator('#zoomLabel')).not_to_have_text(old_zoom)
                checked('缩放更新显示比例但布局与版本不变', state()['project'] == before_zoom)
                page.locator('#brushSize').fill('3.9')
                page.locator('[data-tool="brush"]').click()
                page.mouse.move(*grid_point(10, 2))
                screenshot = artifacts / '03_笔刷轮廓与比例.png'
                page.screenshot(path=str(screenshot), full_page=True)
                report['screenshots'].append(str(screenshot.relative_to(ROOT)))
                brushed = action('command', lambda: page.mouse.click(*grid_point(10, 2)))
                previous_keys = {(cell['col'], cell['row']) for cell in before_zoom['layout']['cells']}
                new_keys = {(cell['col'], cell['row']) for cell in brushed['project']['layout']['cells']} - previous_keys
                checked('DS小数笔刷按整格3×3实际提交9格', new_keys == {(column, row) for column in range(10, 13) for row in range(2, 5)})
                action('undo', lambda: page.locator('#undo').click())
                preview_project = state()['project']
                page.locator('[data-tool="rectangle"]').click()
                page.mouse.move(*grid_point(10, 2))
                page.mouse.down()
                page.mouse.move(*grid_point(14, 5), steps=6)
                expect(page.locator('#message')).to_contain_text('预览 20 格 / 20 m²')
                screenshot = artifacts / '04_矩形常驻格数面积.png'
                page.screenshot(path=str(screenshot), full_page=True)
                report['screenshots'].append(str(screenshot.relative_to(ROOT)))
                page.keyboard.press('Escape')
                page.mouse.up()
                checked('DS矩形拖动显示20格20m²且取消不改布局版本', state()['project'] == preview_project)
            checked('浏览器没有未处理JavaScript异常', page_errors == [])
            report['page_errors'] = page_errors
            context.tracing.stop(path=str(artifacts / 'trace.zip'))
            context.close()
            browser.close()
            context = None
            browser = None
            exit_code = 0
    except Exception:
        report['error'] = traceback.format_exc()
        print(report['error'], flush=True)
    finally:
        if context is not None:
            try:
                if page is not None and not page.is_closed():
                    page.screenshot(path=str(artifacts / '失败现场.png'), full_page=True, timeout=3000)
                context.tracing.stop(path=str(artifacts / 'trace.zip'))
                context.close()
            except Exception as error:
                report['browser_cleanup_error'] = str(error)
        if browser is not None:
            try:
                browser.close()
            except Exception as error:
                report['browser_cleanup_error'] = str(error)
        if driver is not None:
            driver.stop()
        if server is not None:
            if args.launcher and sys.platform == 'win32':
                subprocess.run(['taskkill', '/PID', str(server.pid), '/T', '/F'], timeout=10, check=False)
            else:
                server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                subprocess.run(['taskkill', '/PID', str(server.pid), '/T', '/F'], timeout=10, check=False)
                server.wait(timeout=5)
            report['server_exit_code'] = server.returncode
        server_log.close()
        report.update(end=datetime.datetime.now().astimezone().isoformat(),
                      elapsed_seconds=round(time.perf_counter() - started, 3), exit_code=exit_code,
                      status='已通过' if exit_code == 0 else '失败')
        write_json(artifacts / 'http.json', exchanges)
        write_json(artifacts / 'ui_result.json', report)
        print(json.dumps(report, ensure_ascii=False), flush=True)
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
