"""True Chrome acceptance from edited drawing to solver, viewer and durable plan bundle."""
import argparse
from copy import deepcopy
import datetime
import hashlib
import json
from pathlib import Path
import sys
import threading
import traceback

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

def main():
    import app
    from playwright.sync_api import sync_playwright
    from plan_projection import canonical
    from solomon_validation import validate_result
    parser=argparse.ArgumentParser();parser.add_argument('--browser',default='chrome');args=parser.parse_args()
    out=ROOT/'checks/workflow_runs'/datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f');out.mkdir(parents=True)
    report={'checks':[],'evidence':'真实 Chrome + 真实 Python HTTP + 实际 OR-Tools 求解；编辑 C101 绘图样例'}
    def checked(label,ok=True):
        assert ok,label
        report['checks'].append({'label':label,'status':'已通过'});print(label+': 已通过',flush=True)
    app.WORKSPACE=app.Workspace();server=app.bind_server(app.Handler,0)
    threading.Thread(target=server.serve_forever,daemon=True).start();origin=f'http://127.0.0.1:{server.server_port}'
    requests=[];errors=[];code=1
    try:
        with sync_playwright() as pw:
            opts={'headless':True,'timeout':15000}
            if args.browser!='chromium':opts['channel']=args.browser
            browser=pw.chromium.launch(**opts)
            context=browser.new_context(viewport={'width':1500,'height':1050},locale='zh-CN',accept_downloads=True)
            context.set_default_timeout(8000);page=context.new_page();page.on('pageerror',lambda e:errors.append(str(e)))
            context.on('request',lambda r:requests.append(r.url.removeprefix(origin)) if '/api/' in r.url else None)
            page.goto(origin + '/logistics');page.locator('a[href="/scene-editor"]').first.click()
            page.wait_for_function('window.getSceneView && window.refreshWorkflow && document.querySelector("#status").textContent.includes("版本")')
            page.locator('#loadC101').click();page.locator('#loadC101').click()
            page.wait_for_function('window.getSceneView().annotations.length===101')
            checked('统一入口打开真实 101 节点绘图')
            page.locator('#nodes').select_option('C101:N001');page.locator('#col').fill('49');page.locator('#moveNode').click()
            page.wait_for_function('window.getSceneView().annotations.find(n=>n.id==="C101:N001").anchor.col===49')
            page.locator('#demand').fill('11');page.locator('#editNode').click()
            page.wait_for_function('document.querySelector("#status").textContent.includes("未保存")')
            checked('真实绘图命令修改坐标及需求后禁止编译',page.locator('#compileScene').is_disabled())
            # 保存按钮在 busy 期间被禁用（产品侧加固），Playwright 点击会自动等到可操作，从而消除竞态。
            page.locator('#savePath').fill('V1验收/中文绘图场景_'+out.name+'.json');page.locator('#save').click()
            # 该文件约 1.1MB，负载下磁盘写入可能超过默认 8s；显式放宽到 20s，避免把慢写当成失败。
            page.wait_for_function('document.querySelector("#status").textContent.includes("已保存")', timeout=20000)
            saved=Path(app.WORKSPACE.path);source_before=hashlib.sha256(saved.read_bytes()).hexdigest()
            # Reopen the actual disk file through the visible file picker before compilation.
            page.locator('#file').set_input_files(str(saved));page.wait_for_function('document.querySelector("#message").textContent.includes("已从场景文件打开")')
            page.locator('#compileScene').click();page.wait_for_function('!document.querySelector("#solveScene").disabled')
            problem=deepcopy(next(iter(app.WORKSPACE.benchmark.problems.values())))
            index=problem['node_ids'].index('C101:N001')
            checked('接口编译读取保存重开的绘图坐标及属性',problem['demands'][index]==11)
            (out/'problem_snapshot.json').write_text(json.dumps(problem,ensure_ascii=False,indent=2),encoding='utf-8')
            page.locator('#solveBudget').fill('20');page.locator('#solveScene').click()
            page.wait_for_function('!document.querySelector("#openPlan").hidden',timeout=30000)
            result=deepcopy(next(iter(app.WORKSPACE.benchmark.results.values())))
            checked('实际求解覆盖 100 客户并经独立验算',result['status']=='FEASIBLE' and not result['unserved'] and validate_result(problem,result)['valid'])
            (out/'solve_result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
            before=canonical(app.WORKSPACE.editor.project)
            with page.expect_popup() as popup:page.locator('#openPlan').click()
            viewer=popup.value;viewer.on('pageerror',lambda e:errors.append(str(e)))
            viewer.wait_for_function('window.VizQuery && VizQuery.meta() && VizQuery.mode().state_source==="server"')
            meta=viewer.evaluate('VizQuery.meta()')
            checked('求解结果经真实后端进入只读地图与时间轴',meta['run_id']==result['run_id'] and meta['input_hash']==problem['input_hash'] and meta['customers']==100 and viewer.locator('#routeLayer [data-route]').count()>0)
            state=viewer.evaluate('VizQuery.at(10)');checked('程序查询使用真实后端计划时间',state['t_requested']==10)
            viewer.locator('#timelineCursor').fill('100');viewer.locator('#timelineCursor').dispatch_event('input')
            viewer.screenshot(path=str(out/'方案可视化.png'),full_page=True)
            checked('方案交互不改变绘图或保存文件',canonical(app.WORKSPACE.editor.project)==before and hashlib.sha256(saved.read_bytes()).hexdigest()==source_before)
            with page.expect_download() as pending:page.locator('#exportPlan').click()
            bundle_path=out/'中文方案快照与结果.json';pending.value.save_as(str(bundle_path))
            bundle=json.loads(bundle_path.read_text(encoding='utf-8-sig'))
            checked('中文 BOM 方案文件完整导出',bundle['snapshot']==problem and bundle['result']==result)
            viewer.close()
            app.WORKSPACE=app.Workspace()  # New session: no compiled problem, result, or projection caches.
            page.reload();page.wait_for_function('window.refreshWorkflow && document.querySelector("#status").textContent.length>0')
            page.locator('#importPlan').set_input_files(str(bundle_path));page.wait_for_function('!document.querySelector("#openPlan").hidden')
            checked('空会话重开方案无需重求解且不误用未注册输入',len(app.WORKSPACE.benchmark.results)==0 and page.locator('#solveScene').is_disabled())
            with page.expect_popup() as popup:page.locator('#openPlan').click()
            reopened=popup.value;reopened.wait_for_function('window.VizQuery && VizQuery.meta() && VizQuery.mode().state_source==="server"')
            checked('重开方案身份与原结果一致',reopened.evaluate('VizQuery.meta().run_id')==result['run_id'])
            checked('真实可视化接口均已调用',all('/api/visualization/'+route in requests for route in ['load','projection','state']))
            checked('浏览器无脚本异常',not errors)
            report.update(passed=True,objective=result['objective'],run_id=result['run_id'],scene_hash=problem['scene_hash'],input_hash=problem['input_hash'],requests=requests,errors=errors)
            browser.close();code=0
    except Exception as error:
        report.update(passed=False,error=str(error),traceback=traceback.format_exc(),requests=requests,errors=errors)
        traceback.print_exc()
    finally:
        server.shutdown();server.server_close();(out/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');print('report '+str(out/'report.json'),flush=True)
    return code

if __name__=='__main__':raise SystemExit(main())
