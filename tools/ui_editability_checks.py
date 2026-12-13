"""Real Chrome edits, persistence and compilation for previously inaccessible inputs."""
import argparse
import datetime
import json
from pathlib import Path
import sys
import threading
import traceback

from check_runtime import ROOT

sys.path.insert(0, str(ROOT))


def main():
    import app
    from playwright.sync_api import expect, sync_playwright

    parser = argparse.ArgumentParser()
    parser.add_argument('--browser', default='chrome')
    args = parser.parse_args()
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    output = ROOT / 'checks' / 'editability_runs' / stamp
    output.mkdir(parents=True)
    report = dict(checks=[], page_errors=[], output=str(output))
    app.WORKSPACE = app.Workspace()
    # 走 app.bind_server：--port 0 时跳过 Chrome 判定为不安全的端口，避免浏览器验收假失败。
    server = app.bind_server(app.Handler, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f'http://127.0.0.1:{server.server_port}'

    def checked(label, condition=True):
        assert condition, label
        report['checks'].append(label)
        print('通过：' + label, flush=True)

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel=args.browser, headless=True)
            context = browser.new_context(viewport=dict(width=1500, height=1050))
            context.set_default_timeout(6000)
            page = context.new_page()
            page.on('pageerror', lambda error: report['page_errors'].append(str(error)))
            page.goto(origin + '/map-editor')
            expect(page.locator('#message')).to_contain_text('先试画')
            page.locator('[data-mode="biz"]').click()
            page.wait_for_function('!!BIZ.scenario')
            # Fixture construction only. All assertions below edit through visible controls.
            page.evaluate('''async () => {
              accept(await api('open',{content:JSON.stringify({...state.project,name:'中文界面验收_'+crypto.randomUUID()})}));
              await BizApi.refresh();
              await BizApi.newScenario('中文界面编辑验收');
              await BizApi.upsert('types',{id:'t',kind:'vehicle',name:'验收车辆',attributes:[
                {key:'flag',label:'可空布尔',value_type:'boolean',unit:null,nullable:true,required:false,purposes:['validation']}
              ]});
              await BizApi.upsert('objects',{id:'o',type_id:'t',name:'中文资源',attributes:{flag:{value:null,unit:null}}});
              await bizSaveDay(bizEnsureResourceState(bizObject('o')));
            }''')
            page.get_by_role('button', name='单日场景', exact=True).click()
            page.locator('[data-biz-id="o"]').click()
            for value, expected in [('true', True), ('false', False), ('', None)]:
                page.locator('[data-field="resource.o.available"]').select_option(value)
                page.wait_for_function('(v)=>bizDay().resource_states[0].available===v', arg=expected)
            checked('本日可用状态 true/false/null 以正确类型保存')
            page.get_by_role('button', name='移出本日资源', exact=True).click()
            page.wait_for_function('bizDay().resource_states.length===0')
            page.get_by_role('button', name='对象实例', exact=True).click()
            page.locator('[data-biz-id="o"]').click()
            page.get_by_role('button', name='加入本日资源', exact=True).click()
            page.wait_for_function('bizDay().resource_states.length===1')
            checked('已有资源实例可以移出并重新加入本日资源')
            for value, expected in [('true', True), ('false', False), ('', None)]:
                page.locator('[data-field="object.o.attributes.flag"]').select_option(value)
                page.wait_for_function('(v)=>bizObject("o").attributes.flag.value===v', arg=expected)
            checked('可空布尔实例属性能编辑为真、假和未知')
            page.get_by_role('button', name='类型目录', exact=True).click()
            page.locator('[data-biz-id="t"]').click()
            page.locator('[data-field="type.t.attributes.flag.default"]').select_option('true')
            page.wait_for_function('bizType("t").attributes[0].default?.value===true')
            page.get_by_role('button', name='清除默认值', exact=True).click()
            page.wait_for_function('!Object.hasOwn(bizType("t").attributes[0],"default")')
            page.locator('[data-field="type.t.attributes.flag.default"]').select_option('false')
            page.wait_for_function('bizType("t").attributes[0].default?.value===false')
            checked('属性默认值可设置、清除及修改，保留 false')
            page.get_by_role('button', name='保存业务', exact=True).click()
            page.wait_for_function('!!BIZ.path && !BIZ.dirty')
            saved = Path(page.evaluate('BIZ.path'))
            scenario = json.loads(saved.read_text(encoding='utf-8-sig'))
            bom = output / '中文业务BOM.json'
            bom.write_text(json.dumps(scenario, ensure_ascii=False), encoding='utf-8-sig')
            page.set_input_files('#bizFile', str(bom))
            page.wait_for_function('!BIZ.path && !BIZ.dirty')
            checked('中文文件及 UTF-8 BOM 重开保留全部业务编辑', page.evaluate('BIZ.scenario') == scenario)
            page.locator('[data-mode="draw"]').click()
            for kind, label in [('door', '中文门'), ('note', '中文备注')]:
                page.locator('#newWorkstation').click()
                box = page.locator('#canvas').bounding_box()
                view = page.evaluate('({zoom,panX,panY})')
                page.mouse.click(box['x']+view['panX']+2.5*view['zoom'], box['y']+view['panY']+2.5*view['zoom'])
                page.locator('#annotationName').fill(label)
                page.locator('#annotationKind').select_option(kind)
                page.locator('#saveAnnotation').click()
                page.wait_for_function('(k)=>layout().annotations.some(a=>a.kind===k)', arg=kind)
            page.locator('#undo').click()
            page.wait_for_function('!layout().annotations.some(a=>a.kind==="note")')
            page.locator('#redo').click()
            page.wait_for_function('layout().annotations.some(a=>a.kind==="note")')
            checked('门和备注标注可创建，且撤销重做有效')
            page.locator('#save').click()
            path = '界面编辑验收/' + stamp + '_中文标注.json'
            page.locator('#savePath').fill(path)
            page.locator('#saveSubmit').click()
            page.wait_for_function('!state.dirty')
            page.set_input_files('#file', str(ROOT / 'projects' / path))
            page.wait_for_function('!state.path')
            checked('门和备注保存重开保持', page.evaluate('layout().annotations.filter(a=>["door","note"].includes(a.kind)).length') == 2)
            page.screenshot(path=str(output / '中文标注编辑.png'))

            page.goto(origin + '/scene-editor')
            page.locator('#loadC101').click()
            page.wait_for_function('scene()?.nodes.length===101')
            original = page.evaluate('structuredClone(scene())')
            page.locator('#vehicleCount').fill('26')
            page.locator('#vehicleCapacity').fill('250')
            page.locator('#originX').fill(str(original['mapping']['origin_x'] + 2))
            page.locator('#applySceneSettings').click()
            page.wait_for_function('scene().fleet.capacity===250')
            checked('车队与坐标映射界面可编辑且节点和来源不丢失', page.evaluate('scene().nodes') == original['nodes'] and page.evaluate('scene().provenance') == original['provenance'])
            before = page.evaluate('structuredClone(state.project)')
            page.locator('#vehicleCapacity').fill('1')
            page.locator('#applySceneSettings').click()
            expect(page.locator('#message')).to_contain_text('不超过容量')
            checked('容量小于既有节点需求被拒绝，原状态保持', page.evaluate('state.project') == before)
            page.locator('#undo').click()
            page.wait_for_function('(n)=>scene().fleet.capacity===n', arg=original['fleet']['capacity'])
            page.locator('#redo').click()
            page.wait_for_function('scene().fleet.capacity===250')
            checked('车队与映射修改可整体撤销和重做')
            page.locator('#routingMode').select_option('grid')
            page.locator('#applyRoutingProfile').click()
            page.wait_for_function('layout().extensions.routing_profile?.mode==="grid_vrptw"')
            page.locator('#routingMode').select_option('euclidean')
            page.locator('#applyRoutingProfile').click()
            page.wait_for_function('!layout().extensions.routing_profile')
            page.locator('#undo').click()
            page.wait_for_function('!!layout().extensions.routing_profile')
            page.locator('#redo').click()
            page.wait_for_function('!layout().extensions.routing_profile')
            checked('网格路由可实际切回欧氏，撤销重做有效')
            path = '界面编辑验收/' + stamp + '_中文车队.json'
            page.locator('#savePath').fill(path)
            page.locator('#save').click()
            page.wait_for_function('!state.dirty')
            project = json.loads((ROOT / 'projects' / path).read_text(encoding='utf-8-sig'))
            page.set_input_files('#file', str(ROOT / 'projects' / path))
            page.wait_for_function('!state.path')
            checked('车队、映射和路由保存重开保持', page.evaluate('state.project') == project)
            saved_bytes = (ROOT / 'projects' / path).read_bytes()
            page.once('dialog', lambda dialog: dialog.dismiss())
            page.locator('#save').click()
            expect(page.locator('#message')).to_contain_text('已取消保存')
            checked('覆盖保存可取消且原文件不变', (ROOT / 'projects' / path).read_bytes() == saved_bytes)
            page.once('dialog', lambda dialog: dialog.accept())
            page.locator('#save').click()
            page.wait_for_function('!state.dirty && !!state.path')
            checked('重开场景可确认覆盖保存回原文件')
            with page.expect_response('**/api/benchmark/compile_scene') as response:
                page.locator('#compileScene').click()
            snapshot = response.value.json()
            depot = next(a for a in project['layout']['annotations'] if a['id'] == 'C101:N000')
            expected_x = original['mapping']['origin_x'] + 2 + (depot['anchor']['col']-original['mapping']['offset_col'])/original['mapping']['cells_per_unit']
            (output / 'compiled_snapshot.json').write_text(json.dumps(snapshot, ensure_ascii=False), encoding='utf-8-sig')
            checked('新车队及坐标映射进入真实欧氏编译输入', response.value.ok and len(snapshot['fleet']['vehicle_ids']) == 26 and snapshot['fleet']['capacity'] == 250 and snapshot['coordinates'][0]['x'] == expected_x)
            # Commands retain existing lock and revision guarantees.
            for kind, payload in [('clear_routing_profile', {}), ('edit_solomon_settings', dict(fleet=original['fleet'], mapping=original['mapping']))]:
                result = page.evaluate('''async ([type,payload]) => api('command',{command:{command_id:crypto.randomUUID(),type,base_revision:layout().revision,payload},locked:['annotations']})''', [kind, payload])
                checked(kind + ' 遵守图层锁且未修改文档', result['result']['issues'][0]['code'] == 'LAYER_LOCKED' and result['project'] == page.evaluate('state.project'))
            page.screenshot(path=str(output / '车队映射与编译.png'), full_page=True)
            checked('真实 Chrome 全程无页面脚本异常', not report['page_errors'])
            browser.close()
        report['status'] = 'passed'
        return 0
    except Exception:
        report.update(status='failed', error=traceback.format_exc())
        print(report['error'], flush=True)
        return 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        (output / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8-sig')
        print('验收记录：' + str(output / 'result.json'), flush=True)


if __name__ == '__main__':
    raise SystemExit(main())
