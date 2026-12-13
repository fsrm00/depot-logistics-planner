"""Acceptance through the production editor, solver and grid viewer."""
import argparse
import datetime
import json
from pathlib import Path
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    import app
    from playwright.sync_api import sync_playwright
    from tools.grid_fixtures import wall_cells

    parser = argparse.ArgumentParser()
    parser.add_argument('--browser', default='chrome')
    args = parser.parse_args()
    out = ROOT / 'checks' / 'grid_browser_runs' / datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    out.mkdir(parents=True)
    report = dict(checks=[], passed=False)
    errors = []

    def checked(label, condition, detail=''):
        entry = dict(label=label, passed=bool(condition))
        if detail:
            entry['detail'] = detail
        report['checks'].append(entry)
        print(label, bool(condition), detail, flush=True)
        assert condition, label

    app.WORKSPACE = app.Workspace()
    # 走 app.bind_server：避开 Chrome 判定为不安全的端口，防止浏览器验收假失败。
    server = app.bind_server(app.Handler, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as pw:
            options = dict(headless=True, timeout=15000)
            if args.browser != 'chromium':
                options['channel'] = args.browser
            browser = pw.chromium.launch(**options)
            ctx = browser.new_context(viewport=dict(width=1500, height=1050), locale='zh-CN')
            ctx.set_default_timeout(8000)
            ctx.on('page', lambda page: page.on('pageerror', lambda error: errors.append(str(error))))
            scene = ctx.new_page()
            scene.goto(origin + '/scene-editor')
            scene.wait_for_function('window.getSceneView && window.refreshWorkflow && document.querySelector("#status").textContent.length>0')
            scene.locator('#loadC101').click()
            if '再次点击' in scene.locator('#workflowStatus').inner_text():
                scene.locator('#loadC101').click()
            # 首帧 state 尚未就绪时 getSceneView() 会抛错，必须先等状态可用再取，
            # 否则 wait_for_function 会把一个正常启动中的页面当成失败（既有竞态）。
            scene.wait_for_function('window.getSceneView && window.getSceneView().annotations.length===101')

            home = ctx.new_page()
            home.goto(origin + '/map-editor')
            home.locator('#terrains button', has_text='墙体').click()
            home.locator('[data-tool="rectangle"]').click()
            home.locator('#fit').click()
            wall = wall_cells()

            def screen(cell):
                return home.evaluate("""({col,row}) => {
                    const rect=canvas.getBoundingClientRect();
                    return [rect.left+panX+(col+0.5)*zoom, rect.top+panY+(row+0.5)*zoom];
                }""", cell)

            with home.expect_response(lambda response: response.url.endswith('/api/command')) as painted:
                home.mouse.move(*screen(wall[0]))
                home.mouse.down()
                home.mouse.move(*screen(wall[-1]))
                home.mouse.up()
            walls = {(c['col'], c['row']) for c in wall}
            actual_walls = {(c['col'], c['row']) for c in app.WORKSPACE.editor.layout['cells'] if c['terrain_id']=='T_WALL'}
            checked('画板矩形笔刷提交指定20格墙体', painted.value.ok and actual_walls == walls)

            scene.reload()
            scene.wait_for_function('window.getSceneView && window.getSceneView().annotations.length===101')
            scene.locator('#routingMode').select_option('grid')
            scene.locator('#applyRoutingProfile').click()
            scene.wait_for_function('document.querySelector("#workflowStatus").textContent.includes("已写入")')
            checked('未保存场景禁止编译', scene.locator('#compileScene').is_disabled())
            scene.locator('#savePath').fill('S5验收/中文墙体场景_' + out.name + '.json')
            scene.locator('#save').click()
            scene.wait_for_function('document.querySelector("#status").textContent.includes("已保存")')
            saved = Path(app.WORKSPACE.path)
            scene.locator('#file').set_input_files(str(saved))
            scene.wait_for_function('document.querySelector("#message").textContent.includes("已从场景文件打开")')

            scene.locator('#compileScene').click()
            scene.wait_for_function('!document.querySelector("#solveScene").disabled')
            scene.locator('#solveBudget').fill('20')
            with scene.expect_response(lambda response: response.url.endswith('/api/grid/solution_set'), timeout=30000) as collection:
                scene.locator('#solveScene').click()
            candidate_set = collection.value.json()
            checked('真实求解和独立验算给出覆盖全部客户的候选', collection.value.ok and
                    candidate_set['exhaustive'] is False and len(candidate_set['candidates']) == 1 and
                    candidate_set['candidates'][0]['unserved'] == [] and
                    candidate_set['candidates'][0]['independent_validation']['valid'])
            result = candidate_set['candidates'][0]
            report.update(run_id=result['run_id'], objective=result['objective'], scene_file=str(saved))
            with scene.expect_popup() as popup:
                scene.locator('#openPlan').click()
            viewer = popup.value
            viewer.wait_for_function('window.GridViewer && GridViewer.ready')
            data = viewer.evaluate('GridViewer.projection()')
            legs = [leg for route in result['routes'] for leg in route['legs']]
            polylines = viewer.locator('#pathLayer .gpath').evaluate_all("paths => paths.map(path => path.getAttribute('points'))")
            expected = [' '.join(f"{c['col']+0.5},{c['row']+0.5}" for c in leg['cells']) for leg in legs]
            checked('浏览器画出同一运行的逐格路线和墙体', data['result'] == result and polylines == expected and
                    viewer.locator('#cellLayer > :first-child').get_attribute('class') == 'bg' and
                    viewer.locator('#cellLayer .cell[data-kind="wall"]').count() == len(walls) and
                    not any((c['col'], c['row']) in walls for leg in legs for c in leg['cells']))
            viewer.screenshot(path=str(out / '绕墙方案.png'))

            def fetch_view(run_id):
                token = home.request.get(origin + '/api/state').json()['token']
                response = home.request.post(origin + '/api/grid/view', headers={'X-Editor-Token': token},
                                             data={'version': '0.1.0', 'run_id': run_id})
                return response.status, response.text()

            view_status, view_text = fetch_view(result['run_id'])
            view_doc = json.loads(view_text)
            snapshot = view_doc.get('snapshot') or {}
            routing = snapshot.get('routing') or {}
            leg_grids = {leg.get('grid_hash') for route in view_doc['result']['routes'] for leg in route['legs']}
            checked('run_id → POST /api/grid/view 返回带版本的不可变副本，身份对应原 Snapshot',
                    view_status == 200 and view_doc.get('version') == '0.1.0'
                    and view_doc['result'].get('run_id') == result['run_id']
                    and snapshot.get('problem_id') == result['problem_id']
                    and snapshot.get('input_hash') == result['input_hash']
                    and snapshot.get('scene_hash') == result['scene_hash']
                    and bool(routing.get('grid_hash')) and leg_grids <= {routing['grid_hash']},
                    'status=%s version=%s grid_hash=%s' % (view_status, view_doc.get('version'),
                                                           str(routing.get('grid_hash'))[:12]))

            home.reload()
            home.locator('#terrains button', has_text='墙体').click()
            home.locator('#fit').click()
            with home.expect_response(lambda response: response.url.endswith('/api/command')) as changed:
                home.mouse.click(*screen(dict(col=1, row=1)))
            checked('当前画板确实新增一格墙体', changed.value.ok and
                    any(c['col']==1 and c['row']==1 and c['terrain_id']=='T_WALL'
                        for c in app.WORKSPACE.editor.layout['cells']))
            home.locator('#save').click()
            home.locator('#savePath').fill('S5验收/改画板_' + out.name + '.json')
            home.locator('#saveSubmit').click()
            home.wait_for_function('() => !state.dirty', timeout=15000)
            view_status_after, view_text_after = fetch_view(result['run_id'])
            checked('修改并保存当前画板后，同一 run 的 view 内容与逐格路径字节完全不变',
                    view_status_after == 200 and view_text_after == view_text,
                    'bytes %d → %d' % (len(view_text.encode('utf-8')), len(view_text_after.encode('utf-8'))))
            viewer.reload()
            viewer.wait_for_function('window.GridViewer && GridViewer.ready')
            checked('重载查看器后历史图层及求解结果逐项相同', viewer.evaluate('GridViewer.projection()') == data)
            checked('浏览器无脚本异常', not errors)
            report['passed'] = True
    finally:
        report['page_errors'] = errors
        (out / '验收结果.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
