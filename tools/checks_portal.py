"""Portal navigation and read-only entry checks against an entirely isolated root."""
import datetime
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading

from check_runtime import ROOT

sys.path.insert(0, str(ROOT))


def main():
    from playwright.sync_api import sync_playwright
    import app

    out = ROOT / 'checks' / '三域入口_20261211' / ('portal-smoke-' + datetime.datetime.now().strftime('%H%M%S'))
    out.mkdir(parents=True, exist_ok=True)
    report = {'checks': [], 'errors': [], 'evidence': '完全隔离根目录及空业务库，真实 Chrome；完整样例业务另由独立复查覆盖'}
    server = None
    try:
        with tempfile.TemporaryDirectory(prefix='三域门户隔离_') as temporary, sync_playwright() as pw:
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
            initial_document = app.WORKSPACE.document_id
            initial_project = json.dumps(app.WORKSPACE.editor.project, ensure_ascii=False, sort_keys=True)
            server = app.bind_server(app.Handler, 0)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            origin = f'http://127.0.0.1:{server.server_port}'
            report['url'] = origin
            browser = pw.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page()
            page.set_default_timeout(10000)
            page.on('pageerror', lambda error: report['errors'].append(str(error)))
            page.on('dialog', lambda dialog: dialog.accept())
            bootstrap = page.request.get(origin + '/api/portal/bootstrap')
            assert bootstrap.ok, f'bootstrap: {bootstrap.status}'
            token_payload = bootstrap.json()
            assert token_payload.get('token') and 'project' not in token_payload
            assert len(bootstrap.body()) < 16384, 'bootstrap unexpectedly loads map data'
            report['checks'].append('轻量会话端点不载入当前地图')
            for width, height in [(1440, 900), (1024, 768), (390, 844)]:
                page.set_viewport_size({'width': width, 'height': height})
                for path in ['/', '/foundation', '/production', '/logistics']:
                    response = page.goto(origin + path, wait_until='networkidle')
                    assert response and response.ok, path
                    assert not page.evaluate('document.documentElement.scrollWidth > innerWidth'), f'{path} 横向溢出'
                    for target in ['/', '/foundation', '/production', '/logistics']:
                        link = page.locator(f'a[href="{target}"]').first
                        assert link.count() and link.is_visible(), f'{path} 缺少全局入口 {target}'
                        assert link.evaluate('e=>{const r=e.getBoundingClientRect();const x=r.x+r.width/2,y=r.y+r.height/2;return r.top>=0&&r.bottom<=innerHeight&&r.left>=0&&r.right<=innerWidth&&e.contains(document.elementFromPoint(x,y));}'), f'{path} 首屏入口被遮挡 {target}'
                    if path == '/':
                        assert not page.locator('a[href="/scene-editor"]').count(), '首页混入案例入口'
                    else:
                        start = page.locator('.domain-entry').first
                        assert start.count() and start.evaluate('e=>{const r=e.getBoundingClientRect();const x=r.x+r.width/2,y=r.y+r.height/2;return r.top>=0&&r.bottom<=innerHeight&&r.left>=0&&r.right<=innerWidth&&e.contains(document.elementFromPoint(x,y));}'), f'{path} 本域开始操作未在首屏可达'
                    page.screenshot(path=str(out / f'{path.strip("/") or "home"}-{width}.png'))
                    report['checks'].append(f'{path} {width}×{height} 四个固定入口首屏可达、无横向溢出')
            for path in ['/map-editor', '/cad-workbench', '/delivery-workbench', '/daily-plan', '/completion-review', '/completion-calendar', '/plant-viewer', '/grid-viewer', '/plan-viewer', '/scene-editor']:
                response = page.goto(origin + path, wait_until='networkidle')
                assert response and response.ok, path
                for target in ['/', '/foundation', '/production', '/logistics']:
                    assert page.locator(f'a[href="{target}"]').count(), f'{path} 缺少全局导航 {target}'
                report['checks'].append(path + ' 功能页保留访问且具备四个全局入口')
            assert app.WORKSPACE.document_id == initial_document
            assert json.dumps(app.WORKSPACE.editor.project, ensure_ascii=False, sort_keys=True) == initial_project
            report['checks'].append('访问所有门户及功能入口不替换编辑中的业务对象')
            assert not report['errors'], report['errors']
            browser.close()
            server.shutdown()
            server.server_close()
            server = None
        report['passed'] = True
    except Exception as error:
        report.update(passed=False, failure=repr(error))
        raise
    finally:
        if server:
            server.shutdown()
            server.server_close()
        (out / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
