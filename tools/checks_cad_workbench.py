"""Real HTTP/Chrome middle-layer editing plus retained Depot evidence replay."""
import argparse
import datetime
import hashlib
import json
from pathlib import Path
import sys
import threading
import traceback

from check_runtime import ROOT

sys.path.insert(0, str(ROOT))


def fixture():
    def feature(identifier, label, geometry, layer, group=None, name=None):
        return dict(id=identifier, label=label, geometry=geometry, plane_m=0,
                    source_ref=dict(handle=identifier, layer=layer, type='LINE' if geometry['type']=='line' else 'LWPOLYLINE',
                                    rule_id='fixture-'+identifier, instance_path=[]),
                    basis='合成测试，非现场数据', **({'merge_group':group} if group else {}),
                    **({'name':name} if name else {}))
    return dict(format='StandardDrawing',version='0.1',name='中文车间中间处理',
                source=dict(file_name='合成车间.dwg',sha256='a'*64),inventory_sha256='b'*64,mapping_sha256='c'*64,
                frame=dict(unit='m',x_axis='right',y_axis='down',extent_m=[20,12]),
                calibration=dict(origin_wcs=[0,12],meters_per_unit=1,basis='合成已知尺寸',
                    independent_check=dict(source_ref='合成纵向尺寸',drawing_units=12,expected_m=12,tolerance_m=.01)),
                features=[feature('floor','ground',dict(type='rect',bounds=[0,0,20,12]),'底板'),
                    feature('line1','aisle_reference',dict(type='line',points=[[1,8],[8,8]]),'内部通道','roads'),
                    feature('line2','aisle_reference',dict(type='line',points=[[5,8],[12,8]]),'道路','roads'),
                    feature('zone1','zone',dict(type='rect',bounds=[1,1,5,5]),'收货区A','receiving','收货区'),
                    feature('zone2','zone',dict(type='rect',bounds=[3,1,7,5]),'收货区B','receiving','收货区')],issues=[])


def main():
    print('启动中间处理真实浏览器验收', flush=True)
    import app
    from playwright.sync_api import expect, sync_playwright
    parser=argparse.ArgumentParser()
    parser.add_argument('--browser',default='chrome')
    args=parser.parse_args()
    output=ROOT/'checks/cad_workbench_runs'/datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    output.mkdir(parents=True)
    report=dict(checks=[],page_errors=[],evidence='合成标准图形的真实浏览器操作；示范车间既有数据真实管线复算')
    source=output/'中文 归并前BOM.json'
    source.write_text(json.dumps(fixture(),ensure_ascii=False),encoding='utf-8-sig')
    original=source.read_bytes()
    app.WORKSPACE=app.Workspace()
    initial=json.loads(json.dumps(app.WORKSPACE.editor.project))
    server=app.bind_server(app.Handler,0)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    origin=f'http://127.0.0.1:{server.server_port}'

    def check(label,ok=True):
        assert ok,label
        report['checks'].append(label)
        print('通过：'+label,flush=True)

    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(channel=args.browser,headless=True,timeout=15000)
            page=browser.new_page(viewport=dict(width=1500,height=1100))
            page.set_default_timeout(8000)
            page.on('pageerror',lambda e:report['page_errors'].append(str(e)))
            page.goto(origin + '/foundation')
            page.locator('a[href="/cad-workbench"]').first.click()
            page.wait_for_function('!!token')
            expect(page.locator('#saveQuick')).to_be_disabled()
            expect(page.locator('#process')).to_be_disabled()
            expect(page.locator('#configure')).to_be_disabled()
            expect(page.locator('#loadBundle')).to_be_disabled()
            check('未载入时操作前提明确，保存/清洗/标定及无文件载入不可误点')
            page.locator('#showAdvanced').click()
            page.get_by_text('从现有中间文件开始',exact=True).click()
            page.set_input_files('#standardFile',str(source))
            page.locator('#loadStandard').click()
            page.wait_for_function('state?.items.length===5')
            check('首页入口与中文 BOM 中间文件载入，原归并组保留',page.evaluate('state.items.filter(i=>i.rule.merge_group).length')==4)
            page.locator('[data-step="3"]').click()
            page.locator('#outputKind').select_option('formal')
            page.locator('#process').click()
            page.wait_for_function('result!==null')
            check('待核语义禁止生成正式场地',page.evaluate('!result.ready&&result.report.issues.some(i=>i.code==="SEMANTICS_UNCONFIRMED")'))
            page.locator('#outputKind').select_option('reference')
            page.locator('#process').click()
            page.wait_for_function('result?.ready===true')
            check('跨层线去重与同名面归并使用既有清洗器',page.evaluate('result.cleaning.merges.length===2&&result.cleaning.before===5&&result.cleaning.after===3'))
            check('清洗前后共享比例并实际绘制',page.evaluate('document.querySelector("#beforeCanvas").getContext("2d").getImageData(0,0,1000,500).data.some(x=>x>0)'))
            page.locator('[data-step="1"]').click()
            page.locator('#kind').select_option('LINE')
            page.locator('tr[data-id="line1"]').click()
            page.locator('#group').fill('复核通道组')
            check('只改归并组时提交字段不夹带自动回填用途或复核状态',page.evaluate('JSON.stringify(Object.keys(changes()))===JSON.stringify(["merge_group"])'))
            page.locator('#review').select_option('candidate')
            page.locator('#basis').fill('已对照，两层属于同一参考通道')
            page.once('dialog',lambda d:d.accept())
            page.locator('#editFiltered').click()
            page.wait_for_function('state.revision===1')
            check('筛选跨层实体批改归并组，未选区域保持',page.evaluate('state.items.filter(i=>i.type==="LINE").every(i=>i.rule.merge_group==="复核通道组"&&i.review==="candidate")&&state.items.find(i=>i.id==="zone1").rule.merge_group==="receiving"'))
            page.locator('[data-step="3"]').click()
            page.locator('#process').click()
            page.wait_for_function('result?.ready===true')
            old_id=page.evaluate('result.result_id')
            page.locator('#generate').click()
            page.wait_for_function('generated!==null')
            reference=Path(page.evaluate('generated.path'))
            check('参考视图生成、溯源与回读；不混成正式地形',reference.exists() and not json.loads(reference.read_text(encoding='utf-8-sig'))['layout']['cells'])
            check('整个中间处理和生成未改当前画板',app.WORKSPACE.editor.project==initial)
            page.locator('#saveQuick').click()
            page.wait_for_function('saved!==null')
            bundle=Path(page.evaluate('saved.path'))
            page.locator('[data-step="0"]').click()
            page.set_input_files('#bundleFile',str(bundle))
            page.once('dialog',lambda d:d.accept())
            page.locator('#loadBundle').click()
            page.wait_for_function('state.revision===0&&saved===null')
            check('保存并重开处理项目保留候选状态、分组和原来源',page.evaluate('state.items.find(i=>i.id==="line1").review==="candidate"&&state.items.find(i=>i.id==="line1").rule.merge_group==="复核通道组"'))
            page.locator('#kind').select_option('')
            for identifier in ['floor','zone1','zone2']:
                page.locator(f'tr[data-id="{identifier}"]').click()
                page.locator('#review').select_option('confirmed')
                page.locator('#basis').fill('合成几何已知边界，用于测试正式转换')
                revision=page.evaluate('state.revision')
                page.locator('#editOne').click()
                page.wait_for_function('(r)=>state.revision===r',arg=revision+1)
            page.locator('[data-step="3"]').click()
            page.locator('#outputKind').select_option('formal')
            page.locator('#reviewPurpose').select_option('transport')
            page.locator('#reviewRequirements').fill('复核运输通路和出入口')
            page.locator('#process').click()
            page.wait_for_function('result?.agent_packet?.purpose==="transport"')
            check('地面存在也不能代替运输通道和端点',page.evaluate('''result.ready&&
                result.agent_packet.blockers.includes('AISLE_EVIDENCE_REQUIRED')&&
                result.agent_packet.blockers.includes('TRANSPORT_ANCHORS_REQUIRED')'''))
            blocked=page.evaluate('''async()=>{const p=result.agent_packet;const decision={format:'CadConversionDecision',version:'0.1',
                binding:p.binding,status:'approved',checks:Object.fromEntries(p.checks.map(k=>[k,{status:'pass',evidence:'合成反例'}]))};
                try{await api('agent-review',{...ref(),result_id:result.result_id,decision});return ''}catch(e){return e.message}}''')
            check('运输阻断无法通过全选通过绕过',blocked.startswith('CAD_AGENT_REVIEW_BLOCKED'))
            page.locator('#reviewPurpose').select_option('layout')
            page.locator('#reviewRequirements').fill('核对底板与分区')
            page.locator('#process').click()
            page.wait_for_function('result?.ready===true')
            check('确认语义后正式转换：重合分区仅一个、面积去重',page.evaluate('result.project.layout.zones.length===1&&result.project.layout.cells.filter(c=>c.zone_id).length===24'))
            page.locator('#visualReviewed').check()
            expect(page.locator('#generate')).to_be_disabled()
            denied=page.evaluate('''async()=>{try{await api('generate',{...ref(),result_id:result.result_id,review_confirmed:true});return ''}catch(e){return e.message}}''')
            check('直接调用也不能跳过整图判定',denied.startswith('CAD_AGENT_REVIEW_REQUIRED'))
            with page.expect_download() as exported:
                page.locator('#primaryAction').click()
            packet_file=output/'整图审查资料.json'
            exported.value.save_as(packet_file)
            packet=json.loads(packet_file.read_text(encoding='utf-8-sig'))
            check('整图包包含同批清洗和投影证据',packet['purpose']=='layout' and packet['clean_drawing'] and packet['draft'] and not packet['blockers'])
            decision=dict(format='CadConversionDecision',version='0.1',binding=packet['binding'],status='revise',
                          checks={key:dict(status='pass',evidence='测试：复算合成几何及格网；此用途只校验底稿') for key in packet['checks']})
            rejected=page.evaluate('''async decision=>{try{await api('agent-review',{...ref(),result_id:result.result_id,decision});return ''}catch(e){return e.message}}''',
                                   dict(decision,binding=dict(packet['binding'],purpose='transport')))
            check('其他用途的判定不能用于当前结果',rejected.startswith('CAD_AGENT_REVIEW_STALE'))
            decision_file=output/'整图Agent判定.json'
            decision_file.write_text(json.dumps(decision,ensure_ascii=False),encoding='utf-8-sig')
            page.set_input_files('#agentDecisionFile',str(decision_file))
            page.locator('#applyAgentReview').click()
            page.wait_for_function('result.agent_decision?.status==="revise"')
            expect(page.locator('#generate')).to_be_disabled()
            decision['status']='approved'
            decision_file.write_text(json.dumps(decision,ensure_ascii=False),encoding='utf-8-sig')
            page.set_input_files('#agentDecisionFile',str(decision_file))
            page.locator('#applyAgentReview').click()
            page.wait_for_function('result.agent_decision?.status==="approved"')
            page.locator('#generate').click()
            page.wait_for_function('generated!==null')
            final=Path(page.evaluate('generated.path'))
            check('正式生成的证据包含同批次通过判定',(final.parent/'整图Agent判定.json').is_file())
            check('重新处理生成独立目录，保留上一参考成果',final!=reference and reference.exists())
            stale=page.evaluate('''async old=>{const r=await fetch('/api/cad-workbench/generate',{method:'POST',headers:{'Content-Type':'application/json','X-Editor-Token':token},body:JSON.stringify({...ref(),result_id:old,review_confirmed:true})});return {status:r.status,body:await r.json()}}''',old_id)
            check('旧处理结果不能冒充当前输出',stale['status']==400 and stale['body']['issue']['code']=='CAD_RESULT_STALE')
            page.evaluate('window.scrollTo(0,0)')
            page.screenshot(path=str(output/'中间处理工作台.png'),full_page=True)
            page.once('dialog',lambda d:d.dismiss())
            page.locator('#activate').click()
            expect(page.locator('#activate')).to_be_enabled()
            check('取消切换保留未保存画板',app.WORKSPACE.editor.project==initial)
            page.once('dialog',lambda d:d.accept())
            page.locator('#activate').click()
            page.wait_for_url(origin+'/map-editor')
            check('显式打开生成场地并绑定保存路径',app.WORKSPACE.path==str(final))
            page.locator('a[href="/foundation"]').first.click()
            page.locator('a[href="/cad-workbench"]').first.click()
            page.wait_for_function('!!generated&&!!state')
            check('从画板返回恢复处理会话与生成结果',page.evaluate('result.ready&&state.revision===3'))
            check('返回恢复输出用途与清洗报告，显示与实际结果一致',page.evaluate('document.querySelector("#outputKind").value===result.output_kind&&document.querySelector("#report").textContent.includes("cleaning")'))
            for width,height in [(1440,900),(1024,768),(390,844)]:
                page.set_viewport_size(dict(width=width,height=height))
                for target in ['primaryAction','saveQuick']:
                    box=page.locator('#'+target).bounding_box()
                    check(f'{width}×{height} 常驻按钮 {target} 在可视区域且无遮挡',
                          box and box['x']>=0 and box['y']>=0 and box['x']+box['width']<=width+1
                          and box['y']+box['height']<=height+1)
                    page.locator('#'+target).click(trial=True)
            page.set_viewport_size(dict(width=1440,height=900))
            page.screenshot(path=str(output/'按钮可达性-桌面.png'))
            page.set_viewport_size(dict(width=390,height=844))
            page.screenshot(path=str(output/'按钮可达性-手机.png'))
            browser.close()
        # Replay the existing real drawing artifacts; no manual classifications are newly claimed.
        workbench=app.WORKSPACE.cad_workbench
        if workbench.info({})['example_available']:
            source_paths=[workbench.example_dir/n for n in ['带平面实体清单.json','带平面映射规则.json','几何清洗报告.json']]
            hashes={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in source_paths}
            value=workbench.dispatch('example',{})
            replay=workbench.dispatch('process',dict(id=value['id'],revision=value['revision'],output_kind='reference'))
            old=json.loads(source_paths[2].read_text(encoding='utf-8-sig'))
            check('示范车间真实清单与旧规则接续：清洗前后数量及逐组变化与原报告一致',
                  replay['ready'] and replay['cleaning']['before']==old['before'] and replay['cleaning']['after']==old['after']
                  and replay['cleaning']['merges']==old['merges'])
            check('示范车间原始清单、规则和报告字节未变',all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in hashes.items()))
            key=dict(id=value['id'],revision=value['revision'])
            real=workbench.dispatch('process',dict(**key,output_kind='formal',review_purpose='transport',
                review_requirements='示范车间主厂房，以已核实的运输通路连通工位和出入口，保留关键墙柱、设备占地与开口。'))
            real_packet=real['agent_packet']
            check('示范车间真实参考线未被当作正式运输通道',not real['ready'] and
                  real_packet['feature_counts'].get('aisle_reference',0)>0 and
                  'AISLE_EVIDENCE_REQUIRED' in real_packet['blockers'])
            real_checks=dict(
                scope=dict(status='unknown',evidence='历史图纸实体清单通过原 DWG 哈希绑定，但映射只覆盖历史范围；尚未验证整图的作业边界。'),
                scale=dict(status='unknown',evidence='资料包含当前标定与复核来源；运输范围与尺寸仍需结合原 CAD 和独立尺寸复核。'),
                obstacles=dict(status='unknown',evidence='仅有墙参考、普通参考等标签。2026-11-23 整图草稿报告记录 625 个角色实体缺几何。'),
                passages=dict(status='fail',evidence='同批清洗包含通道参考线，但没有可投影的已确认通道面及运输端点。'))
            real_decision=dict(format='CadConversionDecision',version='0.1',binding=real_packet['binding'],
                               status='reference_only',checks=real_checks)
            checked=workbench.dispatch('agent-review',dict(**key,result_id=real['result_id'],decision=real_decision))
            check('示范车间实图仅作参考的判定可以归档',checked['status']=='reference_only')
            for filename, record in [('示范车间整图审查资料.json',real_packet),('示范车间整图Agent判定.json',checked)]:
                (output/filename).write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
            report['depot']=dict(before=old['before'],after=old['after'],original_sha256=hashes)
            scope=list(workbench.state['mapping']['entity_ids'])
            original_rules=json.loads(json.dumps(workbench.state['mapping']['rules']))
            chosen=next(i for i in value['items'] if i['in_scope'] and i['rule'].get('label')=='aisle_reference')
            edited=workbench.dispatch('edit',dict(id=value['id'],revision=value['revision'],entity_ids=[chosen['id']],
                changes=dict(merge_group='测试候选归并组',review='candidate')))
            check('清单模式单实体覆盖保留原范围与其他规则',
                  workbench.state['mapping']['entity_ids']==scope and
                  all(r in workbench.state['mapping']['rules'] for r in original_rules if r['match'].get('id')!=chosen['id']))
            saved=workbench.dispatch('save',dict(id=edited['id'],revision=edited['revision']))
            import base64
            reloaded=workbench.dispatch('load',dict(bundle_b64=base64.b64encode(Path(saved['path']).read_bytes()).decode()))
            check('示范车间清单模式保存重开保留候选修正和源清单绑定',
                  next(i for i in reloaded['items'] if i['id']==chosen['id'])['review']=='candidate'
                  and workbench.state['mapping']==saved['bundle']['mapping'])
        else:
            report['depot']='未执行：本机缺少既有示范车间产物'
        check('中文原始输入保持不变',source.read_bytes()==original)
        check('浏览器无脚本异常',not report['page_errors'])
        report['status']='passed'
        return 0
    except Exception:
        report['status']='failed'
        report['error']=traceback.format_exc()
        print(report['error'],flush=True)
        return 1
    finally:
        server.shutdown()
        server.server_close()
        (output/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        print('产物：'+str(output),flush=True)


if __name__=='__main__':
    raise SystemExit(main())
