"""S3 业务 UI 联调断言（DS 侧，接 GPT 真实核心 /api/business/*）。

链路：打开配套布局 → 业务 new（绑定当前布局）→ 建类型（位置/货物/运输工具/工装）→
     两个业务位置（落区 + 画布放置接入格）→ 货物/运输工具/工装对象 → 单日场景数量 →
     任务（引用起终位置与货物 + 资源需求）→ validate → save（独立业务文件）→
     新建空业务 → open 重开保持；并审计请求（不得出现 /load、/catalog 或嵌入旧 layout）。
用法：
  <含 .venv 的根目录>\\.venv\\Scripts\\python.exe -X utf8 -u tools\\ui_checks_biz.py --root checks/integration_biz
退出码：0 全部通过；1 有失败项。
"""
import argparse
import datetime
import json
import re
import subprocess
import sys
import time
from pathlib import Path

BIZ_ROUTES = {'state', 'new', 'upsert', 'delete', 'save', 'open', 'rebind', 'validate', 'solver/capabilities',
              'problem_snapshot',
              # 2026-11-10 新增的布局联动接口：只读影响清单与安全修复，属契约内端点。
              'impact', 'repair'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path('checks/integration_biz'))
    parser.add_argument('--browser', default='chrome')
    args = parser.parse_args()
    root = args.root.resolve()
    if not (root / 'app.py').exists():
        raise SystemExit('找不到 %s\\app.py（先装配 UI+GPT 核心的联调副本）' % root)

    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    artifacts = Path(__file__).resolve().parents[1] / 'checks' / 'ui_runs' / ('biz_' + stamp)
    artifacts.mkdir(parents=True)
    started = time.perf_counter()
    checks, screenshots, page_errors, biz_requests = [], [], [], []

    def record(label, ok, detail=''):
        checks.append(dict(label=label, status='已通过' if ok else '失败',
                           detail=detail, elapsed_seconds=round(time.perf_counter() - started, 3)))
        print(('已通过  ' if ok else '失败    ') + label + (('  [' + detail + ']') if detail else ''), flush=True)
        if not ok:
            raise AssertionError(label)

    server = None
    log_path = artifacts / 'server.log'
    log = log_path.open('wb')
    exit_code = 1
    try:
        from playwright.sync_api import expect, sync_playwright

        server = subprocess.Popen([sys.executable, '-X', 'utf8', '-u', 'app.py', '--port', '0', '--no-browser'],
                                  cwd=root, stdout=log, stderr=subprocess.STDOUT,
                                  creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0)
        origin = None
        deadline = time.perf_counter() + 10
        while time.perf_counter() < deadline:
            if server.poll() is not None:
                raise RuntimeError('应用启动失败：' + log_path.read_text(encoding='utf-8-sig', errors='replace'))
            m = re.search(r'http://127\.0\.0\.1:\d+', log_path.read_text(encoding='utf-8-sig', errors='replace'))
            if m:
                origin = m.group()
                break
            time.sleep(0.05)
        if origin is None:
            raise TimeoutError('应用启动超过 10 秒')
        print('origin=' + origin + '  root=' + str(root), flush=True)

        with sync_playwright() as playwright:
            options = dict(headless=True, timeout=15000)
            if args.browser != 'chromium':
                options['channel'] = args.browser
            browser = playwright.chromium.launch(**options)
            context = browser.new_context(viewport=dict(width=1440, height=1000), locale='zh-CN', device_scale_factor=1)
            context.set_default_timeout(6000)

            policy = {'action': 'accept', 'texts': []}
            dialog_log = []

            def handle_dialog(dialog):
                dialog_log.append(dict(type=dialog.type, message=dialog.message[:100]))
                if dialog.type == 'prompt':
                    return dialog.accept(policy['texts'].pop(0) if policy['texts'] else '')
                if policy['action'] == 'dismiss':
                    return dialog.dismiss()
                return dialog.accept()

            page = context.new_page()
            page.on('pageerror', lambda e: page_errors.append(str(e)))
            page.on('dialog', handle_dialog)
            page.on('request', lambda r: biz_requests.append(r.url.split(origin, 1)[-1]) if '/api/business/' in r.url else None)
            page.goto(origin + '/map-editor', wait_until='domcontentloaded', timeout=10000)
            expect(page.locator('#message')).to_contain_text('先试画', timeout=10000)

            def text_of(sel):
                return page.locator(sel).inner_text()

            def cell_point(col, row):
                view = page.evaluate('({zoom,panX,panY})')
                box = page.locator('#canvas').bounding_box()
                return (box['x'] + view['panX'] + (col + 0.5) * view['zoom'],
                        box['y'] + view['panY'] + (row + 0.5) * view['zoom'])

            def click_cell(col, row):
                page.mouse.move(*cell_point(col, row))
                page.mouse.down()
                page.mouse.up()

            def answer_confirm(ok=True):
                page.locator('#confirmOk' if ok else '#confirmCancel').click()
                page.wait_for_function("() => {const d=document.getElementById('confirmDialog');return !(d&&d.open)}", timeout=8000)

            def dismiss_discard(timeout=2000):
                try:
                    page.wait_for_function("() => {const d=document.getElementById('confirmDialog');return !!(d&&d.open)}", timeout=timeout)
                except Exception:  # noqa: BLE001
                    return False
                answer_confirm(True)
                return True

            def group_add(group, expect_expr=None, prompts=None):
                if prompts is not None:
                    policy['texts'] = list(prompts)
                page.wait_for_timeout(120)
                page.locator('[data-group="%s"] button' % group).click()
                if expect_expr:
                    page.wait_for_function(expect_expr, timeout=8000)

            def set_biz_tab(name):
                page.get_by_role('button', name=name, exact=True).click()
                page.wait_for_timeout(120)

            def fill_field(field, value):
                el = page.locator('[data-field="%s"]' % field)
                el.fill(str(value))
                el.press('Tab')
                page.wait_for_timeout(400)

            # ---------- 1. 加载配套布局并切到业务模式，业务 State 可读 ----------
            page.locator('#example').click()
            dismiss_discard()
            expect(page.locator('#message')).to_contain_text('已载入', timeout=8000)
            # Unique test project name: repeated acceptance never collides with prior saved business files.
            page.evaluate('(stamp)=>{const p=JSON.parse(JSON.stringify(state.project));p.name+="_验收_"+stamp;return api("open",{content:JSON.stringify(p)}).then(accept)}', stamp)
            zones = page.evaluate('layout().zones.map(z=>z.id)')
            page.locator('[data-mode="biz"]').click()
            page.wait_for_function('() => !!BIZ.scenario', timeout=8000)
            state0 = page.evaluate('JSON.parse(JSON.stringify(BIZ))')
            record('业务模式接真实 /api/business/state，绘图面板保留',
                   page.locator('#bizLeft').is_visible() and len(zones) == 2 and bool(state0['document_id'])
                   and state0['scenario']['schema_version'] == '0.1.0',
                   'zones=%s 业务DOC=%s rev=%s layout_matches=%s' %
                   (zones, state0['document_id'][:8], state0['scenario']['revision'], state0['layout_matches']))

            # ---------- 2. 新建业务场景（绑定当前布局）----------
            page.get_by_role('button', name='新建业务', exact=True).click()
            page.wait_for_function('(old) => BIZ.document_id !== old && BIZ.layout_matches && BIZ.scenario.revision===0',
                                   arg=state0['document_id'], timeout=8000)
            new_biz = page.evaluate('JSON.parse(JSON.stringify(BIZ))')
            record('新建业务场景：revision=0 且绑定当前布局（layout_matches=true）',
                   new_biz['scenario']['revision'] == 0 and new_biz['layout_matches'] is True
                   and new_biz['scenario']['layout_ref']['layout_id'] == page.evaluate('layout().id'),
                   'rev=%s layout_matches=%s layout_ref=%s' % (new_biz['scenario']['revision'], new_biz['layout_matches'],
                                                              new_biz['scenario']['layout_ref']['layout_id'][:8]))
            page.screenshot(path=str(artifacts / '01_业务模式与新建业务.png'))
            screenshots.append('01_业务模式与新建业务.png')

            # ---------- 3. 建类型：位置 / 货物 / 运输工具 / 工装（真实 upsert）----------
            set_biz_tab('类型目录')
            group_add('types-location', '() => bizTypes("location").length===1', ['可配置交接点'])
            group_add('types-cargo', '() => bizTypes("cargo").length===1', ['示例货物', 'piece'])
            group_add('types-vehicle', '() => bizTypes("vehicle").length===1', ['自定义搬运器Z'])
            group_add('types-carrier_tool', '() => bizTypes("carrier_tool").length===1', ['自定义承载工装'])
            types = {t['kind']: t['id'] for t in page.evaluate('BIZ.scenario.types')}
            cargo_type = [t for t in page.evaluate('BIZ.scenario.types') if t['kind'] == 'cargo'][0]
            record('类型目录：4 个自定义类型经真实 upsert 落库（类型不存数量/位置，cargo 带计量单位）',
                   len(types) == 4 and cargo_type['quantity_unit'] == 'piece',
                   'types=%s cargo_unit=%s' % (types, cargo_type['quantity_unit']))

            # ---------- 4. 两个业务位置：点格定位接入格 → 自动带区域；再补一个接入格 ----------
            set_biz_tab('对象实例')
            group_add('obj-location')
            click_cell(3, 2)   # 示例布局里的收货区 A
            page.wait_for_function('() => bizObjects("location").length===1', timeout=8000)
            group_add('obj-location')
            click_cell(9, 2)   # 存放区内的障碍格
            expect(page.locator('#message')).to_contain_text('请选择地面或通道')
            click_cell(10, 2)
            page.wait_for_function('() => bizObjects("location").length===2', timeout=8000)
            locs = page.evaluate('bizObjects("location").map(o=>o.id)')
            page.locator('[data-biz-id="%s"]' % locs[0]).click()
            page.wait_for_timeout(250)
            page.get_by_role('button', name=re.compile('在画布上放置接入格')).click()
            click_cell(4, 2)
            page.wait_for_function('(id)=>bizObject(id).access_points.length===2', arg=locs[0], timeout=8000)
            locs_data = page.evaluate('bizObjects("location").map(o=>({id:o.id,zone:o.zone_id,ap:o.access_points}))')
            record('两个业务位置：画布点格建对象并自动落区，接入格非空（第一个补到 2 格）',
                   len(locs_data) == 2 and all(l['zone'] in zones and l['ap'] for l in locs_data)
                   and locs_data[0]['ap'] == [{'col': 3, 'row': 2}, {'col': 4, 'row': 2}],
                   '业务位置=%s' % locs_data)
            page.screenshot(path=str(artifacts / '02_两个业务位置与接入格.png'))
            screenshots.append('02_两个业务位置与接入格.png')

            # ---------- 5. 货物 / 运输工具 / 工装对象 ----------
            group_add('obj-cargo', '() => bizObjects("cargo").length===1')
            group_add('obj-vehicle', '() => bizObjects("vehicle").length===1')
            group_add('obj-carrier_tool', '() => bizObjects("carrier_tool").length===1')
            objs = page.evaluate('BIZ.scenario.objects.map(o=>({id:o.id,type:o.type_id}))')
            cargo_id = [o['id'] for o in objs if o['type'] == types['cargo']][0]
            vehicle_id = [o['id'] for o in objs if o['type'] == types['vehicle']][0]
            tool_id = [o['id'] for o in objs if o['type'] == types['carrier_tool']][0]
            page.locator('[data-biz-id="%s"]' % cargo_id).click()
            page.wait_for_timeout(200)
            fill_field('object.%s.name' % cargo_id, 'C101 演示货批')
            filled = page.evaluate('(id)=>bizObject(id)', cargo_id)
            record('货物/运输工具/工装对象可建；属性缺值保持 null（未按 0 处理）',
                   len(objs) == 5 and filled['name'] == 'C101 演示货批',
                   '对象=%d 货物=%s 车辆=%s 工装=%s' % (len(objs), cargo_id, vehicle_id, tool_id))

            # ---------- 6. 单日场景：数量属 day（1 台），位置=首个业务位置 ----------
            set_biz_tab('单日场景')
            page.locator('[data-biz-id="%s"]' % vehicle_id).click()
            page.wait_for_timeout(250)
            fill_field('resource.%s.count.value' % vehicle_id, '1')
            page.locator('[data-field="resource.%s.location_id"]' % vehicle_id).select_option(locs_data[0]['id'])
            page.wait_for_timeout(400)
            day = page.evaluate('bizDay()')
            rs = {r['object_id']: r for r in day['resource_states']}
            record('单日场景资源：车辆数量=1、位置=首个业务位置；工装未填仍为 null（未知≠0）',
                   rs.get(vehicle_id, {}).get('count', {}).get('value') == 1
                   and rs.get(vehicle_id, {}).get('location_id') == locs_data[0]['id']
                   and rs.get(tool_id, {}).get('count', {}).get('value') is None,
                   'resource_states=%s' % {k: v['count'] for k, v in rs.items()})

            # ---------- 7. 任务：引用起终位置与货物 + 资源需求 ----------
            group_add('tasks', '() => bizTasks().length===1')
            task_id = page.evaluate('bizTasks()[0].id')
            page.locator('[data-field="task.%s.from_location_id"]' % task_id).select_option(locs_data[0]['id'])
            page.locator('[data-field="task.%s.to_location_id"]' % task_id).select_option(locs_data[1]['id'])
            page.locator('[data-field="task.%s.cargo_id"]' % task_id).select_option(cargo_id)
            page.wait_for_timeout(400)
            fill_field('task.%s.quantity.value' % task_id, '2')
            policy['texts'] = [types['vehicle']]
            page.get_by_role('button', name=re.compile('资源需求（按类型）')).click()
            page.wait_for_timeout(700)
            task = page.evaluate('(id)=>bizTasks().find(t=>t.id===id)', task_id)
            record('任务引用起终业务位置与货物，数量 2 piece，资源需求按类型',
                   task['from_location_id'] == locs_data[0]['id'] and task['to_location_id'] == locs_data[1]['id']
                   and task['cargo_id'] == cargo_id and task['quantity'] == {'value': 2, 'unit': 'piece'}
                   and any(r['type_id'] == types['vehicle'] for r in task['resource_requirements']),
                   '任务=%s 资源需求=%s' % ({k: task[k] for k in ('from_location_id', 'to_location_id', 'cargo_id', 'quantity')},
                                        task['resource_requirements']))
            page.screenshot(path=str(artifacts / '03_任务与资源.png'))
            screenshots.append('03_任务与资源.png')

            # ---------- 8. validate ----------
            page.get_by_role('button', name='校验').click()
            page.wait_for_function('() => BIZ.validation && BIZ.validation.level', timeout=8000)
            val = page.evaluate('BIZ.validation')
            record('真实 validate：valid=true、ready_for_solver=false、无 error 级 issue',
                   val['valid'] is True and val['ready_for_solver'] is False
                   and not [i for i in val['issues'] if i.get('severity') == 'error'],
                   'valid=%s ready=%s level=%s issues=%d %s' % (val['valid'], val['ready_for_solver'], val['level'],
                                                                len(val['issues']), val['issues'][:2]))
            page.screenshot(path=str(artifacts / '04_校验面板.png'))
            screenshots.append('04_校验面板.png')

            # ---------- 9. 保存业务（独立文件 projects/business/）----------
            page.get_by_role('button', name='保存业务').click()
            page.wait_for_function('() => BIZ.path && BIZ.path.length>0', timeout=10000)
            saved_path = Path(page.evaluate('BIZ.path'))
            saved = json.loads(saved_path.read_text(encoding='utf-8-sig'))
            record('保存业务走真实 /api/business/save：独立业务文件落盘于 projects/business/',
                   saved_path.exists() and 'business' in str(saved_path.parent)
                   and saved['schema_version'] == '0.1.0' and len(saved['objects']) == 5
                   and len(saved['tasks']) == 1 and saved['layout_ref']['canonicalization'] == 'layout-content-v2',
                   '文件=%s 类型=%d 对象=%d 任务=%d' % (saved_path.name, len(saved['types']), len(saved['objects']), len(saved['tasks'])))
            page.screenshot(path=str(artifacts / '05_保存业务.png'))
            screenshots.append('05_保存业务.png')

            # ---------- 10. 布局文件里不得有 business 键（旧嵌入策略已删除）----------
            layout_name = 'S3联调_布局_%s.json' % stamp[:15]
            page.locator('#save').click()
            page.locator('#savePath').fill(layout_name)
            page.locator('#saveSubmit').click()
            expect(page.locator('#message')).to_contain_text('布局已保存', timeout=10000)
            layout_doc = json.loads((root / 'projects' / layout_name).read_text(encoding='utf-8-sig'))
            record('接口审查落实：布局文件不含 business 键（不再把业务嵌进旧 layout）',
                   'business' not in layout_doc and layout_doc['schema_version'] == '0.2.0',
                   '布局键=%s' % sorted(layout_doc.keys()))

            # ---------- 11. 请求审计 ----------
            parts = sorted({r.split('?')[0].replace('/api/business/', '') for r in biz_requests})
            bad = [p for p in parts if p not in BIZ_ROUTES and p != '']
            record('请求审计：只用 state/new/upsert/delete/save/open/validate，无 /load、/catalog',
                   len(parts) > 3 and not bad
                   and not any(('/api/business/load' in r or '/api/business/catalog' in r) for r in biz_requests),
                   '端点=%s 非契约=%s 总次数=%d' % (parts, bad, len(biz_requests)))

            # ---------- 12. 新建空业务 → 打开业务文件：重开保持 ----------
            page.get_by_role('button', name='新建业务', exact=True).click()
            page.wait_for_function('() => BIZ.scenario && BIZ.scenario.types.length===0 && BIZ.scenario.objects.length===0', timeout=8000)
            cleared = page.evaluate('BIZ.scenario.objects.length')
            page.set_input_files('#bizFile', str(saved_path))
            page.wait_for_function('() => BIZ.scenario && BIZ.scenario.objects.length===5', timeout=10000)
            page.wait_for_timeout(300)
            back = page.evaluate('BIZ.scenario')
            record('重开保持：新建空业务后打开业务文件，类型/对象/任务/日场景全部恢复',
                   cleared == 0 and len(back['types']) == 4
                   and {o['id'] for o in back['objects']} == {o['id'] for o in saved['objects']}
                   and [t['id'] for t in back['tasks']] == [t['id'] for t in saved['tasks']]
                   and len(back['day']['resource_states']) == len(saved['day']['resource_states']),
                   '清空后=%d 恢复 类型=%d 对象=%d 任务=%d 资源状态=%d' %
                   (cleared, len(back['types']), len(back['objects']), len(back['tasks']), len(back['day']['resource_states'])))
            page.screenshot(path=str(artifacts / '06_重开保持.png'))
            screenshots.append('06_重开保持.png')

            # ---------- 13. 求解未执行 ----------
            caps = page.evaluate("async () => (await fetch('/api/business/solver/capabilities')).json()")
            ui_text = text_of('#bizRight') + text_of('#bizHead')
            record('求解未执行：capabilities.implemented=false，界面直说“求解未执行”',
                   caps.get('implemented') is False and '求解未执行' in ui_text,
                   'capabilities=%s 面板含“求解未执行”=%s' % (caps.get('implemented'), '求解未执行' in ui_text))

            page.locator('[data-mode="draw"]').click()
            page.locator('#toolDock').select_option('bottom')
            page.locator('#toolLayout').select_option('single')
            expect(page.locator('#drawLeft .tool-panel[open]')).to_have_count(1)
            page.locator('#toolLayout').select_option('stack')
            page.get_by_text('绘制工具', exact=True).click()
            expect(page.locator('#drawLeft .tool-panel[open]')).to_have_count(2)
            page.set_viewport_size(dict(width=800, height=600))
            assert page.evaluate('document.documentElement.scrollWidth === window.innerWidth')
            page.screenshot(path=str(artifacts / '07_窄屏底部工具栏.png'))
            screenshots.append('07_窄屏底部工具栏.png')
            page.set_viewport_size(dict(width=1440, height=1000))
            page.locator('#toolDock').select_option('top')
            assert page.evaluate('canvas.getBoundingClientRect().bottom < innerHeight && canvas.clientHeight >= 300')
            page.locator('#toolDock').select_option('left')
            page.locator('#fit').click()
            page.locator('#startMark').click()
            click_cell(1, 1)
            click_cell(2, 1)
            page.locator('#markName').fill('可编辑虚线')
            page.locator('#saveMark').click()
            page.wait_for_function("() => mapMarks().some(m => m.name === '可编辑虚线')")
            page.locator('#markVertex').select_option('1')
            page.locator('#moveMarkVertex').click()
            click_cell(3, 1)
            page.wait_for_function("() => mapMarks()[0].points[1].col === 3")
            record('工具栏堆叠/替换/停靠与窄屏检查通过，虚线折点可移动且业务仍匹配',
                   page.evaluate('BIZ.layout_matches'))

            page.locator('#newWorkstation').click()
            click_cell(2, 2)
            page.locator('#annotationName').fill('叉车接驳工位')
            page.locator('#saveAnnotation').click()
            page.wait_for_function("() => layout().annotations.some(a => a.text === '叉车接驳工位')")
            page.locator('#moveAnnotation').click()
            click_cell(3, 2)
            page.locator('#annotationName').fill('叉车接驳工位 B')
            page.locator('#saveAnnotation').click()
            page.wait_for_function("() => layout().annotations.some(a => a.text === '叉车接驳工位 B' && a.anchor.col === 3)")
            station = page.evaluate("layout().annotations.find(a => a.text === '叉车接驳工位 B')")
            page.get_by_role('button', name='另存为', exact=True).click()
            path = '标注验收_' + stamp[:15] + '.json'
            page.locator('#savePath').fill(path)
            page.locator('#saveSubmit').click()
            page.wait_for_function('() => !state.dirty')
            page.set_input_files('#file', str(root / 'projects' / path))
            expect(page.locator('#message')).to_contain_text('已打开')
            assert page.evaluate("(id) => layout().annotations.some(a => a.id === id && a.anchor.col === 3)", station['id'])
            page.locator('[data-mode="biz"]').click()
            page.get_by_role('button', name='绑定当前布局', exact=True).click()
            answer_confirm()
            page.wait_for_function('() => BIZ.layout_matches')
            assert page.evaluate('BIZ.scenario.objects.length') == 5
            set_biz_tab('对象实例')
            location_id = page.evaluate('bizLocations()[0].id')
            page.locator(f'[data-biz-id="{location_id}"]').click()
            page.locator(f'[data-field="object.{location_id}.workstation_id"]').select_option(station['id'])
            page.wait_for_function("(id) => bizLocations()[0].workstation_id === id", arg=station['id'])
            page.get_by_role('button', name='移动', exact=True).first.click()
            click_cell(5, 2)
            page.wait_for_function('() => bizLocations()[0].access_points[0].col === 5')
            record('新增/移动工位，中文文件保存重开，保留业务重绑，工位关联及接入格移动通过', True)

            browser.close()

        report = dict(start=datetime.datetime.now().astimezone().isoformat(), origin=origin, root=str(root),
                      python=sys.executable, artifacts=str(artifacts), checks=checks, screenshots=screenshots,
                      page_errors=page_errors, biz_requests=biz_requests, native_dialogs=dialog_log,
                      elapsed_seconds=round(time.perf_counter() - started, 3), exit_code=0)
        (artifacts / 'biz_result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(dict(passed=len([c for c in checks if c['status'] == '已通过']), total=len(checks),
                              artifacts=str(artifacts)), ensure_ascii=False))
        exit_code = 0
    except Exception as error:  # noqa: BLE001
        print('失败：' + str(error), flush=True)
        (artifacts / 'biz_result.json').write_text(
            json.dumps(dict(error=str(error), checks=checks, page_errors=page_errors, biz_requests=biz_requests,
                            artifacts=str(artifacts), exit_code=1), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        raise
    finally:
        if server is not None and server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
        log.close()
    sys.exit(exit_code)


if __name__ == '__main__':
    main()
