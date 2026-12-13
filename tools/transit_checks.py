"""Independent real-browser acceptance of middle pan, mapping and transit-only observation."""
import argparse
import datetime
import hashlib
import json
from pathlib import Path
import sys
import threading
import traceback
from urllib.request import Request, urlopen

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

def main():
    import app
    from playwright.sync_api import sync_playwright
    from tools.visualization_fixtures import synthetic_fixture
    parser=argparse.ArgumentParser();parser.add_argument('--browser',default='chrome');args=parser.parse_args()
    out=ROOT/'checks/transit_runs'/datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f');out.mkdir(parents=True)
    report={'evidence':'真实Chrome + Python HTTP；原r3 A保存方案，零时长另用明确合成夹具','checks':[]}
    def check(label,condition):
        assert condition,label
        report['checks'].append({'label':label,'status':'已通过'});print(label+': 已通过',flush=True)
    app.WORKSPACE=app.Workspace();server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start();origin=f'http://127.0.0.1:{server.server_port}'
    source=ROOT/'examples/solomon/r3-20261104-183926-964590'
    paths=[source/'A_problem_snapshot.json',source/'A_solve_result.json']
    hashes=[hashlib.sha256(f.read_bytes()).hexdigest() for f in paths]
    code=1;errors=[]
    try:
        def load(snapshot,result):
            req=Request(origin+'/api/visualization/load',data=json.dumps({'version':'0.1.0','snapshot':snapshot,'result':result},ensure_ascii=False).encode('utf-8'),headers={'Content-Type':'application/json','X-Editor-Token':app.TOKEN})
            with urlopen(req,timeout=10) as r:return json.loads(r.read())
        projection=load(*[json.loads(f.read_text(encoding='utf-8-sig')) for f in paths]);pid=projection['identity']['projection_id']
        vehicle=projection['routes'][0]['vehicle_id'];legs=sorted([leg for leg in projection['legs'] if leg['vehicle_id']==vehicle and leg['duration']>0],key=lambda leg:leg['leg_index'])
        with sync_playwright() as pw:
            options={'headless':True,'timeout':15000}
            if args.browser!='chromium':options['channel']=args.browser
            browser=pw.chromium.launch(**options);context=browser.new_context(viewport={'width':1500,'height':1050},locale='zh-CN');context.set_default_timeout(6000)
            page=context.new_page();page.on('pageerror',lambda error:errors.append(str(error)));page.goto(origin+'/plan-viewer?projection='+pid)
            page.wait_for_function('PlanViewer.ready && window.VizQuery.observation')
            before=page.evaluate('PlanViewer.projection().identity')
            node=page.locator('#nodeLayer [data-node="C101:N020"]');bounds=node.bounding_box();x=bounds['x']+bounds['width']/2;y=bounds['y']+bounds['height']/2
            transform=page.locator('#mapRoot').get_attribute('transform')
            page.mouse.move(x,y);page.mouse.down(button='middle');page.mouse.move(x+48,y+25,steps=5);page.mouse.up(button='middle')
            check('从节点处中键拖动可平移地图',page.locator('#mapRoot').get_attribute('transform')!=transform)
            page.locator('#fitBtn').click();bounds=page.locator('#map').bounding_box();x=bounds['x']+4;y=bounds['y']+4
            transform=page.locator('#mapRoot').get_attribute('transform');page.mouse.move(x,y);page.mouse.down(button='left');page.mouse.move(x+30,y+25,steps=5);page.mouse.up(button='left')
            check('左键拖动空白不平移地图',page.locator('#mapRoot').get_attribute('transform')==transform)
            node.hover();page.wait_for_timeout(150)
            tooltip=page.locator('[role="tooltip"],#mapTooltip,#mapTip').first
            check('悬停节点显示数据映射',tooltip.is_visible() and 'C101:N020' in tooltip.inner_text())
            node.click();check('左键点选固定节点详情',page.evaluate('VizQuery.selection()')=={'kind':'node','id':'C101:N020'} and 'C101:N020' in page.locator('#detail').inner_text())
            page.locator('#transitVehicle').select_option(vehicle);page.locator('#transitLeg').select_option(legs[0]['id'])
            page.wait_for_function('(id)=>VizQuery.observation().leg_id===id',arg=legs[0]['id'])
            check('路段选择来源于单车正时长leg',page.locator('#transitLeg option').count()==len(legs))
            page.locator('#transitSeek').fill('500');page.locator('#transitSeek').dispatch_event('input')
            mid=(legs[0]['t_start']+legs[0]['t_end'])/2
            page.wait_for_function('(t)=>Math.abs(VizQuery.observation().current_t-t)<0.01',arg=mid)
            state=page.evaluate('(t)=>VizQuery.at(t)',mid);resource=next(r for r in state['resources'] if r['vehicle_id']==vehicle)
            check('段内进度映射真实计划时间和TRAVEL状态',resource['phase']=='TRAVEL' and resource['leg_id']==legs[0]['id'])
            check('离散模式在途位置保留未知',resource['position'] is None)
            check('观察面板列明原时间及跳过停靠',str(int(legs[0]['t_end'])) in page.locator('#transitInfo').inner_text() and '停靠' in page.locator('body').inner_text())
            page.locator('#transitNext').click();page.wait_for_function('(id)=>VizQuery.observation().leg_id===id',arg=legs[1]['id'])
            check('下一段跳过服务时间但不改变计划',abs(page.evaluate('VizQuery.observation().current_t')-legs[1]['t_start'])<0.01 and legs[1]['t_start']>=100)
            page.locator('#transitPrev').click();page.wait_for_function('(id)=>VizQuery.observation().leg_id===id',arg=legs[0]['id'])
            page.locator('#transitSeek').fill('0');page.locator('#transitSeek').dispatch_event('input');page.locator('#transitPlay').click()
            page.wait_for_function('VizQuery.observation().playing && VizQuery.observation().current_t>0')
            page.wait_for_timeout(600)
            obs=page.evaluate('VizQuery.observation()');check('在途片段放慢且真实状态持续更新',obs['leg_id']==legs[0]['id'] and 0<obs['current_t']<legs[0]['t_end'])
            page.locator('#transitPlay').click()
            page.locator('#transitSeek').fill('990');page.locator('#transitSeek').dispatch_event('input');page.locator('#transitPlay').click()
            page.wait_for_function('(id)=>VizQuery.observation().leg_id===id',arg=legs[1]['id'],timeout=7000)
            check('观察播放自动跳停靠并进入下一真实路段',page.evaluate('VizQuery.observation().current_t')>=legs[1]['t_start'])
            page.locator('#playBtn').click();page.wait_for_function('!VizQuery.observation().playing')
            check('普通回放和在途观察互斥',page.locator('#playBtn').inner_text()=='⏸')
            page.locator('#playBtn').click()
            page.locator('#transitLeg').select_option(legs[-1]['id']);page.locator('#transitSeek').fill('999');page.locator('#transitSeek').dispatch_event('input');page.locator('#transitPlay').click()
            page.wait_for_function('!VizQuery.observation().playing',timeout=7000)
            check('最后路段结束自动停止',abs(page.evaluate('VizQuery.observation().current_t')-legs[-1]['t_end'])<0.01)
            after=page.evaluate('PlanViewer.projection().identity');check('观察与鼠标交互不改变源计划身份',before==after)
            obs=page.evaluate('VizQuery.observation()');page.evaluate('() => {const x=VizQuery.observation();x.leg_id="tampered";x.current_t=-100;}')
            check('观察查询返回副本',page.evaluate('VizQuery.observation().leg_id')==obs['leg_id'])
            page.locator('#transitLeg').select_option(legs[0]['id']);page.locator('#transitSeek').fill('500');page.locator('#transitSeek').dispatch_event('input')
            page.screenshot(path=str(out/'中键与在途观察.png'),full_page=True)
            synthetic=load(*synthetic_fixture(zero_service=True,zero_distance=True))
            zero=context.new_page();zero.on('pageerror',lambda error:errors.append(str(error)));zero.goto(origin+'/plan-viewer?projection='+synthetic['identity']['projection_id']);zero.wait_for_function('PlanViewer.ready && VizQuery.observation')
            zero.locator('#transitVehicle').select_option('C101:V001')
            check('【合成】零时长路段不进入观察进度分母',zero.locator('#transitLeg option').count()==len([leg for leg in synthetic['legs'] if leg['vehicle_id']=='C101:V001' and leg['duration']>0]))
            check('原r3输入文件字节未改动',hashes==[hashlib.sha256(f.read_bytes()).hexdigest() for f in paths])
            check('浏览器无脚本异常',not errors);browser.close();code=0
    except Exception as error:
        report.update(error=str(error),traceback=traceback.format_exc());traceback.print_exc()
    finally:
        report.update(exit_code=code,errors=errors);server.shutdown();server.server_close();(out/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');print('report '+str(out/'report.json'),flush=True)
    return code

if __name__=='__main__':raise SystemExit(main())
