"""Real 27k drawing: source-layer evidence, split/merge, review exchange and browser controls."""
import argparse
import base64
from copy import deepcopy
import datetime
import json
from pathlib import Path
import sys
import threading
import time
import traceback

from check_runtime import ROOT
sys.path.insert(0,str(ROOT))


def main():
    import app
    from cad_workbench import CadWorkbench,raw_json
    from cad_layers import plan_key
    from domain import LayoutError
    from playwright.sync_api import sync_playwright
    parser=argparse.ArgumentParser();parser.add_argument('--browser',default='chrome');args=parser.parse_args()
    out=ROOT/'checks/cad_layer_runs'/datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f');out.mkdir(parents=True)
    report=dict(checks=[],page_errors=[],status='running',evidence='真实示范车间全模型27095实体；处置仅在隔离会话中测试，不作现场判断')
    def check(label,condition=True):
        assert condition,label
        report['checks'].append(label);print('通过：'+label,flush=True)
    saved=json.loads((ROOT/'.cache/项目收口-20261116/新版界面更新前进度.json').read_text(encoding='utf-8-sig'))
    raw=raw_json(saved['saved']['bundle'])
    wb=CadWorkbench(ROOT)
    def ref():return dict(id=wb.state['id'],revision=wb.state['revision'])
    def load():return wb.dispatch('load',dict(bundle_b64=base64.b64encode(raw).decode()))
    server=None
    try:
        start=time.monotonic();view=load();overview=view['layer_overview'];report['initial_seconds']=time.monotonic()-start
        check('真实全模型统计27095实体、105有实体层、243声明空层',overview['total_entities']==27095 and overview['occupied_layers']==105 and len(overview['empty_layers'])==243)
        wall=next(r for r in overview['layers'] if r['name']=='PUB_WALL')
        check('墙填充1331缺几何明确标示，空白不作排除依据',wall['count']==1331 and wall['drawable']==0 and wall['warnings'])
        zero=next(r for r in overview['layers'] if r['name']=='0')
        check('0层混用及类型、文字、块名可供复核',zero['count']==11435 and len(zero['types'])>=9 and zero['block_samples'])
        safety=next(r for r in overview['layers'] if r['name']=='安全行走区域线')
        check('名称与文字内容可交叉判断',safety['types']=={'TEXT':1} and '单柱压力机' in safety['text_samples'])
        packet=wb.dispatch('layer-review',ref());proposal=deepcopy(packet['proposal_template']);proposal['groups']=[dict(layers=['0'],entity_type='DIMENSION',group_name='零层尺寸待核',disposition='reference',basis='隔离回归测试：按类型拆分，不批准现场用途',label='')]
        before=deepcopy(wb.state);checked=wb.dispatch('layer-proposal-check',dict(**ref(),proposal=proposal));check('Agent建议校验不改项目',wb.state==before and checked['groups'][0]['visual_checked'] is False)
        try:wb.dispatch('layer-plan',dict(**ref(),**proposal['groups'][0],visual_checked=False));raise AssertionError('没有阻断未确认图面')
        except LayoutError as error:check('未做图面确认禁止应用',error.issue['code']=='CAD_LAYER_VISUAL_REQUIRED')
        applied=wb.dispatch('layer-plan',dict(**ref(),**proposal['groups'][0],visual_checked=True))
        original_rules={i['id']:i['rule'] for i in view['items']}
        check('同层按DIMENSION拆分，源实体数保持',len(applied['items'])==27095 and plan_key('0','DIMENSION') in applied['layer_plan'])
        check('类型外原规则保持，工作组未变成几何归并组',all(i['rule'].get('label')=='reference' if i['layer']=='0' and i['type']=='DIMENSION' else i['rule']==original_rules[i['id']] for i in applied['items']) and all('merge_group' not in i['rule'] for i in applied['items'] if i['layer']=='0' and i['type']=='DIMENSION'))
        wb.dispatch('save',ref());restored=wb.dispatch('load',dict(bundle_b64=base64.b64encode(raw_json(wb.state)).decode()));check('保存重开保留工作组和来源',restored['layer_plan']==applied['layer_plan'])
        load();before=deepcopy(wb.state);start=time.monotonic();wb.dispatch('layer-plan',dict(**ref(),layers=['0'],group_name='零层排除测试',disposition='exclude',basis='仅隔离性能测试，不代表可排除',visual_checked=True))
        processed=wb.dispatch('process',dict(**ref(),output_kind='reference'));report['large_exclusion_seconds']=time.monotonic()-start
        check('万级排除按索引处理且保留原因',processed['report']['counts'].get('ignored')==11435 and processed['report']['layer_plan'][plan_key('0')]['basis'])
        wb.dispatch('undo-edit',ref());check('整合撤销还原全部计划及源数据',{k:v for k,v in wb.state.items() if k!='revision'}=={k:v for k,v in before.items() if k!='revision'})
        exported=wb.dispatch('layer-export',ref());check('Agent资料和安全图册实际落盘',Path(exported['path']).is_file() and Path(exported['atlas_path']).is_file() and json.loads(Path(exported['path']).read_text(encoding='utf-8-sig'))==json.loads(json.dumps(exported['packet'])))
        stale=deepcopy(proposal);stale['revision']=-1
        try:wb.dispatch('layer-proposal-check',dict(**ref(),proposal=stale));raise AssertionError('接受了过期建议')
        except LayoutError as error:check('拒绝过期或异图建议',error.issue['code']=='CAD_LAYER_PROPOSAL_STALE')
        app.WORKSPACE=app.Workspace();app.WORKSPACE.cad_workbench=wb
        server=app.bind_server(app.Handler,0);threading.Thread(target=server.serve_forever,daemon=True).start();url=f'http://127.0.0.1:{server.server_port}/cad-workbench'
        with sync_playwright() as pw:
            browser=pw.chromium.launch(channel=args.browser,headless=True,timeout=15000)
            page=browser.new_page(viewport=dict(width=1440,height=900));page.set_default_timeout(12000)
            page.on('pageerror',lambda e:report['page_errors'].append(str(e)))
            try:
                page.goto(url);page.wait_for_function('state?.layer_overview?.total_entities===27095')
                check('大图首屏概览统计实际可见','27,095' in page.locator('#layerStats').inner_text())
                page.locator('#openLayers').click();page.locator('#layerSearch').fill('PUB_WALL');check('无几何层卡片明确原因','可绘 0' in page.locator('#layerList').inner_text())
                page.get_by_role('button',name='只看此层',exact=True).click();check('隔离缺几何层没有伪造墙轮廓',page.evaluate('drawingHits.beforeCanvas.length===0'))
                page.locator('#showAllLayers').click();page.locator('#layerSearch').fill('安全行走区域线');page.get_by_role('checkbox',name='勾选图层 安全行走区域线',exact=True).check()
                page.locator('#workingGroupName').fill('文字参考回归');page.locator('#layerDisposition').select_option('reference');page.locator('#layerPlanBasis').fill('隔离UI测试，已对照文字内容');page.locator('#layerVisualCheck').check();page.locator('#applyLayerGroup').click();page.wait_for_function('!busy&&state.revision>0')
                check('真实浏览器应用工作组并保留源层',page.evaluate('Object.values(state.layer_plan).some(p=>p.group_name==="文字参考回归")'))
                page.locator('#undoLayerGroup').click();page.wait_for_function('!busy');check('浏览器撤销恢复原安排',page.evaluate('Object.keys(state.layer_plan).length===0'))
                for width,height in [(1440,900),(1024,768),(390,844)]:
                    page.set_viewport_size(dict(width=width,height=height));page.evaluate('window.scrollTo(0,0)');page.locator('#closeLayers').click()
                    b=page.locator('#openLayers').bounding_box();check(f'{width}图层入口无需滚动可见',b and b['x']>=0 and b['y']>=0 and b['x']+b['width']<=width+1 and b['y']+b['height']<height-80)
                    page.locator('#openLayers').click();page.screenshot(path=str(out/f'图层概览-{width}.png'));check(f'{width}图层列表无横向溢出',page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'))
                check('浏览器无脚本异常',not report['page_errors'])
            finally:browser.close()
        report['status']='passed';return 0
    except Exception:
        report['status']='failed';report['error']=traceback.format_exc();print(report['error'],flush=True);return 1
    finally:
        if server:server.shutdown();server.server_close()
        (out/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');print('证据：'+str(out),flush=True)


if __name__=='__main__':
    raise SystemExit(main())
