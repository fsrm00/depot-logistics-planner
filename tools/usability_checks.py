"""Real HTTP/Chrome viewport and read-only interaction acceptance; never invokes solve."""
import argparse
import datetime
import json
from pathlib import Path
import sys
import threading
import time
import traceback
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

MEASURE = """() => {
  const rect = el => {const r=el.getBoundingClientRect();return {left:r.left,top:r.top,right:r.right,bottom:r.bottom,width:r.width,height:r.height}};
  const map=document.querySelector('#map'),wrap=document.querySelector('.mapwrap'),main=document.querySelector('.main');
  const bounds=[rect(map),rect(wrap),rect(main),{left:0,top:0,right:innerWidth,bottom:innerHeight}];
  const clip={left:Math.max(...bounds.map(r=>r.left)),top:Math.max(...bounds.map(r=>r.top)),right:Math.min(...bounds.map(r=>r.right)),bottom:Math.min(...bounds.map(r=>r.bottom))};
  const nodes=[...document.querySelectorAll('#nodeLayer [data-node]')];
  const outside=nodes.filter(el=>{const r=rect(el);return r.left<clip.left-1 || r.right>clip.right+1 || r.top<clip.top-1 || r.bottom>clip.bottom+1}).map(el=>el.dataset.node);
  const details=document.querySelector('details:has(#identity)');
  return {window:[innerWidth,innerHeight],map:rect(map),clip,nodes:nodes.length,outside,
    horizontalOverflow:document.documentElement.scrollWidth>innerWidth+1,
    metadataCollapsed:!!details&&!details.open,detailsPresent:!!details,
    homeLink:!!document.querySelector('a[href="/"]'),sceneLink:!!document.querySelector('a[href="/scene-editor"]'),
    ready:PlanViewer.ready,identity:VizQuery.meta()};
}"""

def main():
    import app
    from playwright.sync_api import sync_playwright
    parser=argparse.ArgumentParser();parser.add_argument('--browser',default='chrome');args=parser.parse_args()
    out=ROOT/'checks/usability_runs'/datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f');out.mkdir(parents=True)
    report={'evidence':'真实 Chrome + 当前工作树 Python HTTP；已保存 C101 A 方案，无新求解','checks':[],'windows':[]}
    def check(label,ok):
        report['checks'].append({'label':label,'status':'已通过' if ok else '失败'})
        print(label+': '+('已通过' if ok else '失败'),flush=True)
    slow_state=threading.Event()
    class AcceptanceHandler(app.Handler):
        def do_POST(self):
            # Explicit synthetic slow-response fault on a real HTTP server, never a solver fixture.
            if self.path=='/api/visualization/state' and slow_state.is_set():time.sleep(2.3)
            super().do_POST()
        def reply(self,*args,**kwargs):
            try:return super().reply(*args,**kwargs)
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):return None
    app.WORKSPACE=app.Workspace();server=app.ThreadingHTTPServer(('127.0.0.1',0),AcceptanceHandler)
    threading.Thread(target=server.serve_forever,daemon=True).start();origin=f'http://127.0.0.1:{server.server_port}'
    code=1
    try:
        source=ROOT/'examples/solomon/r3-20261104-183926-964590'
        payload={'version':'0.1.0','snapshot':json.loads((source/'A_problem_snapshot.json').read_text(encoding='utf-8-sig')),'result':json.loads((source/'A_solve_result.json').read_text(encoding='utf-8-sig'))}
        req=Request(origin+'/api/visualization/load',data=json.dumps(payload,ensure_ascii=False).encode('utf-8'),headers={'Content-Type':'application/json','X-Editor-Token':app.TOKEN})
        with urlopen(req,timeout=10) as response:projection=json.loads(response.read())
        pid=projection['identity']['projection_id'];errors=[]
        with sync_playwright() as pw:
            options={'headless':True,'timeout':15000}
            if args.browser!='chromium':options['channel']=args.browser
            browser=pw.chromium.launch(**options)
            context=browser.new_context(locale='zh-CN');context.set_default_timeout(6000)
            page=context.new_page();page.on('pageerror',lambda e:errors.append(str(e)))
            for width,height in [(1366,768),(1500,1050),(900,700)]:
                page.set_viewport_size({'width':width,'height':height});page.goto(origin+'/plan-viewer?projection='+pid)
                page.wait_for_function('window.PlanViewer && PlanViewer.ready');page.wait_for_timeout(120)
                initial=page.evaluate(MEASURE);report['windows'].append({'initial':initial})
                label=f'{width}×{height}'
                check(label+' 初始完整显示101节点',initial['nodes']==101 and not initial['outside'])
                check(label+' 页面无横向溢出',not initial['horizontalOverflow'])
                check(label+' 技术详情默认折叠且可程序查询',initial['metadataCollapsed'] and initial['identity']['projection_id']==pid)
                check(label+' 首页和绘图入口可达',initial['homeLink'] and initial['sceneLink'])
                check(label+' 抽象时间单位常显','solomon_time_unit' in page.locator('body').inner_text())
                page.locator('#zoomIn').click();page.locator('#fitBtn').click();page.wait_for_timeout(80)
                fitted=page.evaluate(MEASURE);report['windows'][-1]['fitted']=fitted
                check(label+' 缩放后复位完整显示节点',not fitted['outside'] and fitted['nodes']==101)
                page.screenshot(path=str(out/(str(width)+'x'+str(height)+'.png')),full_page=True)
            # The world point beneath the mouse must stay anchored when wheel zooming.
            zoom=page.evaluate("() => {const map=document.getElementById('map'),root=document.getElementById('mapRoot');const r=map.getBoundingClientRect();const screen=new DOMPoint(r.left+r.width*.5,r.top+r.height*.5);const world=screen.matrixTransform(root.getScreenCTM().inverse());return {screen:{x:screen.x,y:screen.y},world:{x:world.x,y:world.y}}}")
            page.mouse.move(zoom['screen']['x'],zoom['screen']['y']);page.mouse.wheel(0,-100)
            anchored=page.evaluate("world=>{const p=new DOMPoint(world.x,world.y).matrixTransform(document.getElementById('mapRoot').getScreenCTM());return {x:p.x,y:p.y}}",zoom['world'])
            check('滚轮缩放保持鼠标锚点',abs(anchored['x']-zoom['screen']['x'])<2 and abs(anchored['y']-zoom['screen']['y'])<2)
            page.locator('#fitBtn').click()
            before=page.evaluate('PlanViewer.projection().identity')
            page.locator('#timelineCursor').fill('100');page.locator('#timelineCursor').dispatch_event('input')
            page.wait_for_function('document.getElementById("cursorTime").textContent.startsWith("100 ")')
            details=page.locator('details:has(#identity)')
            if details.count():
                details.locator('summary').click();check('技术详情可展开',details.evaluate('(el)=>el.open'))
            page.locator('#playBtn').click()
            page.wait_for_function('Number(document.getElementById("cursorTime").textContent.split(" ")[0])>100',timeout=5000)
            page.locator('#playBtn').click()
            check('小窗口播放可推进真实计划游标',float(page.locator('#timelineCursor').input_value())>100)
            page.locator('#layerRoutes').uncheck()
            check('路线图层可隐藏',page.locator('#routeLayer [data-route]').count()==0)
            page.locator('#layerRoutes').check()
            check('路线图层可恢复',page.evaluate('() => new Set([...document.querySelectorAll("#routeLayer [data-route]")].map(el=>el.dataset.route)).size')==10)
            after=page.evaluate('PlanViewer.projection().identity')
            check('视图操作保持投影身份及源hash不变',before==after)
            check('时间查询仍由真实后端返回',page.evaluate('VizQuery.at(100)').get('t_requested')==100)
            slow_state.set();started=time.perf_counter();page.locator('#playBtn').click()
            page.wait_for_function('document.getElementById("app").dataset.stateSource==="server_error" && document.getElementById("playBtn").textContent==="▶"',timeout=5000)
            elapsed=time.perf_counter()-started
            check('【合成慢响应故障】2秒超时明确停播且不伪造位置',elapsed<4 and not page.evaluate('PlanViewer.ready') and 'REQUEST_TIMEOUT' in page.locator('#transitLabel').inner_text() and page.locator('#mapCursor').inner_html()=='')
            slow_state.clear();page.locator('#playBtn').click()
            page.wait_for_function('PlanViewer.ready && document.getElementById("app").dataset.stateSource==="server"',timeout=5000)
            page.locator('#playBtn').click();check('超时后可重新播放恢复真实状态',page.evaluate('PlanViewer.ready'))
            check('浏览器无脚本异常',not errors)
            report['errors']=errors;browser.close()
        code=0 if all(x['status']=='已通过' for x in report['checks']) else 1
    except Exception as error:
        report.update(error=str(error),traceback=traceback.format_exc());traceback.print_exc()
    finally:
        report['exit_code']=code;server.shutdown();server.server_close()
        (out/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print('report '+str(out/'report.json'),flush=True)
    return code

if __name__=='__main__':raise SystemExit(main())
