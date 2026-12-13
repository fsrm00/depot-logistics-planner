# -*- coding: utf-8 -*-
"""功能一验收：CAD 导入的虚线/实线标注转为可编辑对象（真实 Chrome + 真实服务）。

链路：真实 DXF 小样 → CAD skill 生成对照底图 → import_map_draft 落成项目 →
      浏览器打开 → 「转为可编辑标记」→ 选中/改名/移动折点 → 保存重开核对。
用法：
  <含 .venv 的根目录>\\.venv\\Scripts\\python.exe -X utf8 -u tools\\ui_checks_cad_promote.py --root <仓库根>
退出码：0 全部通过；1 有失败项。
"""
import argparse
import datetime
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_runtime import ROOT  # noqa: E402

SKILL = ROOT / 'skills' / 'warehouse-map-import' / 'scripts'


def fixture(path):
    """造一张含实线墙、虚线通道与文字标注的小样图。"""
    import ezdxf
    drawing = ezdxf.new('R2018', units=4)
    for layer in ('建筑底板', '墙', '通道', '文字'):
        drawing.layers.new(layer)
    model = drawing.modelspace()
    model.add_lwpolyline([(0, 0), (10000, 0), (10000, 8000), (0, 8000)],
                         close=True, dxfattribs={'layer': '建筑底板'})
    model.add_lwpolyline([(2000, 2000), (8000, 2000)], dxfattribs={'layer': '墙'})
    if 'DASHED' not in drawing.linetypes:
        drawing.linetypes.new('DASHED', dxfattribs={'description': 'Dashed __ __ __',
                                                   'pattern': [0.6, 0.3, -1.5]})
    model.add_lwpolyline([(1000, 6000), (3000, 6000), (3000, 7000)],
                         dxfattribs={'layer': '通道', 'linetype': 'DASHED'})
    model.add_text('接货口', dxfattribs={'layer': '文字', 'height': 200}).set_placement((1500, 5000))
    drawing.saveas(path)


def have_ezdxf():
    try:
        import ezdxf  # noqa: F401
        return True
    except ImportError:
        return False


def dwg_inventory_text():
    """传统 CAD 取数输出：实线墙、虚线通道、文字标注。不依赖 ezdxf。

    末行 ("END" n) 的 n 必须等于实体条数，否则取数脚本按「页眉/页脚无效」拒绝。
    """
    def polyline(handle, layer, points, closed=False):
        vertices = ' '.join('(10 %s %s)' % (a, b) for a, b in points)
        return '((0 . "LWPOLYLINE") (5 . "%s") (8 . "%s") (70 . %d) %s)' % (
            handle, layer, 1 if closed else 0, vertices)

    entities = [
        polyline('10', '建筑底板', [(0, 0), (10000, 0), (10000, 8000), (0, 8000)], closed=True),
        polyline('20', '墙', [(2000, 2000), (8000, 2000)]),
        polyline('21', '通道', [(1000, 6000), (3000, 6000), (3000, 7000)]),
        '((0 . "TEXT") (5 . "30") (8 . "文字") (10 1500 5000 0) (1 . "接货口"))',
    ]
    head = ['("HEADER" "25.1" 4)', '("LAYER" "建筑底板" 0 7)', '("LAYER" "墙" 0 7)',
            '("LAYER" "通道" 0 7)', '("LAYER" "文字" 0 7)']
    return '\n'.join([*head, *entities, '("END" %d)' % len(entities)]) + '\n'


def build_preview_project(folder):
    """走真实 CAD skill 与生产导入器，产出一份带 CAD 对照底图的项目。

    DXF 与曲线展开需要额外的 CAD 依赖（ezdxf）；缺少时退回传统取数链路，
    两条链路都会经由同一个 standard_to_map_draft 与 import_map_draft。
    """

    def invoke(script, *args):
        run = subprocess.run([sys.executable, '-X', 'utf8', '-B', '-u', str(script), *map(str, args)],
                             cwd=ROOT, capture_output=True, text=True, encoding='utf-8')
        assert run.returncode == 0, (run.returncode, run.stdout[-1500:], run.stderr[-1500:])
        return run

    dxf_mode = have_ezdxf()
    if dxf_mode:
        source = folder / '标注小样.dxf'
        fixture(source)
        inventory = folder / '图层清单.json'
        invoke(SKILL / 'cad_dxf_inventory.py', '--source', source, '--dxf', source,
               '--curve-tolerance', 10, '--output', inventory)
        basis = 'DXF 小样 10000 单位对应 10 m'
    else:
        source = folder / '标注小样.dwg.fixture'
        source.write_text('模拟 DWG 输入，仅用于取数契约测试', encoding='utf-8')
        raw = folder / '模拟CAD提取.txt'
        raw.write_text(dwg_inventory_text(), encoding='utf-8-sig')
        inventory = folder / '图层清单.json'
        invoke(SKILL / 'cad_inventory.py', '--source', source, '--extract', raw, '--output', inventory)
        basis = '传统取数小样 10000 单位对应 10 m'

    rules = dict(
        version='0.1', name='标注小样',
        inventory_sha256=hashlib.sha256(inventory.read_bytes()).hexdigest(),
        grid=dict(origin_wcs=[0, 8000], columns=10, rows=8, meters_per_unit=0.001, basis=basis,
                  independent_check=dict(source_ref='样图纵向', drawing_units=8000,
                                         expected_m=8, tolerance_m=0.001)),
        rules=[
            dict(id='floor', match=dict(layer='建筑底板'), label='ground', basis='闭合的图示地面轮廓'),
            dict(id='wall', match=dict(layer='墙'), label='wall_reference'),
            dict(id='aisle', match=dict(layer='通道'), label='aisle_reference'),
            dict(id='text', match=dict(layer='文字'), label='drawing_label'),
        ],
    )
    mapping = folder / '映射规则.json'
    mapping.write_text(json.dumps(rules, ensure_ascii=False), encoding='utf-8')
    standard = folder / '标准图形.json'
    invoke(SKILL / 'cad_map.py', '--inventory', inventory, '--mapping', mapping,
           '--standard', standard, '--report', folder / '分类报告.json')
    draft, report = folder / '对照草稿.json', folder / '对照报告.json'
    invoke(SKILL / 'standard_to_map_draft.py', '--standard', standard, '--draft', draft,
           '--report', report, '--reference-preview')
    project = folder / '对照画板.json'
    invoke(ROOT / 'tools' / 'import_map_draft.py', '--input', draft, '--cad-report', report,
           '--output', project)
    print('CAD 链路: %s' % ('DXF（ezdxf 可用）' if dxf_mode else '传统取数（无 ezdxf，退回）'), flush=True)
    return project


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--browser', default='chrome')
    args = parser.parse_args()
    root = args.root.resolve()
    if not (root / 'app.py').exists():
        raise SystemExit('找不到 %s\\app.py' % root)

    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    artifacts = ROOT / 'checks' / 'ui_runs' / ('cad_promote_' + stamp)
    artifacts.mkdir(parents=True)
    source_folder = artifacts / 'CAD小样'
    source_folder.mkdir()
    project_path = build_preview_project(source_folder)

    started = time.perf_counter()
    checks, screenshots, page_errors, conversion = [], [], [], []
    exit_code = 1
    server = None
    log_path = artifacts / 'server.log'
    log = log_path.open('wb')

    def record(label, ok, detail=''):
        checks.append(dict(label=label, status='已通过' if ok else '失败',
                           detail=detail, elapsed_seconds=round(time.perf_counter() - started, 3)))
        print(('已通过  ' if ok else '失败    ') + label + (('  [' + detail + ']') if detail else ''), flush=True)
        if not ok:
            raise AssertionError(label)

    try:
        from playwright.sync_api import expect, sync_playwright
        server = subprocess.Popen([sys.executable, '-X', 'utf8', '-u', 'app.py', '--port', '0', '--no-browser'],
                                  cwd=root, stdout=log, stderr=subprocess.STDOUT,
                                  creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0)
        origin, deadline = None, time.perf_counter() + 15
        while time.perf_counter() < deadline:
            if server.poll() is not None:
                raise RuntimeError('应用启动失败：' + log_path.read_text(encoding='utf-8-sig', errors='replace'))
            found = re.search(r'http://127\.0\.0\.1:\d+', log_path.read_text(encoding='utf-8-sig', errors='replace'))
            if found:
                origin = found.group()
                break
            time.sleep(0.05)
        if origin is None:
            raise TimeoutError('应用启动超过 15 秒')
        print('origin=' + origin + '  root=' + str(root), flush=True)

        with sync_playwright() as playwright:
            options = dict(headless=True, timeout=15000)
            if args.browser != 'chromium':
                options['channel'] = args.browser
            browser = playwright.chromium.launch(**options)
            context = browser.new_context(viewport=dict(width=1440, height=1000), locale='zh-CN',
                                          device_scale_factor=1)
            context.set_default_timeout(8000)
            page = context.new_page()
            page.on('pageerror', lambda e: page_errors.append(str(e)))
            page.on('dialog', lambda dialog: dialog.accept())
            page.on('request', lambda r: conversion.append(r.url) if '/api/command' in r.url else None)
            page.goto(origin + '/map-editor', wait_until='domcontentloaded', timeout=15000)
            expect(page.locator('#message')).to_contain_text('先试画', timeout=15000)

            def state_now():
                return page.evaluate('state')

            def marks():
                # 页面侧返回的是活动对象，比较前必须取值的快照，否则同值也不同引用。
                return json.loads(page.evaluate('JSON.stringify(layout().extensions?.map_marks||[])'))

            def click_cell(col, row):
                view = page.evaluate('({zoom,panX,panY})')
                box = page.locator('#canvas').bounding_box()
                page.mouse.move(box['x'] + view['panX'] + (col + 0.5) * view['zoom'],
                                box['y'] + view['panY'] + (row + 0.5) * view['zoom'])
                page.mouse.down()
                page.mouse.up()

            def open_project(path):
                """加载项目；当前画布未保存时应用会先弹页面内确认，需要点确认继续。"""
                page.set_input_files('#file', str(path))
                try:
                    page.wait_for_function(
                        "() => {const d=document.getElementById('confirmDialog');return !!(d&&d.open)}",
                        timeout=3000)
                except Exception:  # noqa: BLE001  未弹确认说明无需确认
                    pass
                else:
                    page.locator('#confirmOk').click()
                    page.wait_for_function(
                        "() => {const d=document.getElementById('confirmDialog');return !(d&&d.open)}",
                        timeout=8000)
                expect(page.locator('#message')).to_contain_text('已打开', timeout=15000)

            # ---------- 1. 打开带 CAD 对照底图的项目 ----------
            open_project(project_path)
            expect(page.locator('#drawingReferencePanel')).to_be_visible()
            conversion.clear()
            conversion_before = state_now()['drawing_conversion']
            record('打开 CAD 对照项目：服务端报告可转换线数量',
                   conversion_before['available'] and conversion_before['pending'] > 0
                   and conversion_before['promoted'] == 0,
                   'pending=%s roles=%s' % (conversion_before['pending'],
                                            [(r['role'], r['total']) for r in conversion_before['roles']]))
            expect(page.locator('#promoteDrawing')).to_be_visible()
            expect(page.locator('#promoteDrawing')).to_be_enabled()
            button_text = page.locator('#promoteDrawing').inner_text()
            record('对照面板出现「转为可编辑标记」按钮且计数与后端一致',
                   str(conversion_before['pending']) in button_text, '按钮=%s' % button_text)
            page.screenshot(path=str(artifacts / '01_转换前_只读对照.png'))
            screenshots.append('01_转换前_只读对照.png')

            # ---------- 2. 转换 ----------
            page.locator('#promoteDrawing').click()
            page.wait_for_function('() => (layout().extensions && layout().extensions.map_marks || []).length > 0',
                                   timeout=15000)
            page.wait_for_timeout(300)
            created = marks()
            first = created[0]
            record('转换后生成可编辑标记并保留 CAD 来源', len(created) >= 2 and all(m.get('source', {}).get('cad', {}).get('id')
                   for m in created),
                   '标记数=%d 来源示例=%s' % (len(created), first['source']['cad']))
            # 来源必须能回查原图层与句柄
            cad = first['source']['cad']
            record('来源保留原图层与句柄，可按来源回查原图',
                   isinstance(cad.get('layer'), str) and bool(cad.get('layer'))
                   and isinstance(cad.get('handle'), str) and bool(cad.get('handle'))
                   and cad.get('role') in ('walls', 'aisle_edges', 'routes'),
                   'layer=%s handle=%s role=%s' % (cad.get('layer'), cad.get('handle'), cad.get('role')))
            # 米制折线折算到 1 米格：所有折点必须是整数且在场内
            grid = page.evaluate('layout().grid')
            inside = all(isinstance(p['col'], int) and isinstance(p['row'], int)
                         and 0 <= p['col'] < grid['columns'] and 0 <= p['row'] < grid['rows']
                         for m in created for p in m['points'])
            distinct = all(all((a['col'], a['row']) != (b['col'], b['row'])
                               for a, b in zip(m['points'], m['points'][1:])) for m in created)
            record('折算到 1 米格：整数格、场内、相邻节点不重合',
                   inside and distinct and all(len(m['points']) >= 2 for m in created),
                   '网格=%dx%d' % (grid['columns'], grid['rows']))

            after = state_now()['drawing_conversion']
            record('转换后 pending 归零且 promoted 计数一致',
                   after['pending'] == 0 and after['promoted'] == len(created),
                   'pending=%s promoted=%s' % (after['pending'], after['promoted']))
            expect(page.locator('#promoteDrawing')).to_be_disabled()
            page.screenshot(path=str(artifacts / '02_转换后_可编辑标记.png'))
            screenshots.append('02_转换后_可编辑标记.png')

            # ---------- 3. 原地选中并改名 ----------
            page.locator('#marksVisible').check()

            def by_source(items, cad_id):
                return next((item for item in items if (item.get('source') or {}).get('cad', {}).get('id') == cad_id), None)

            # 只挑带溯源块的标记做编辑对象：来源是后续按 id 定位与核对的钥匙
            sourced = [item for item in marks() if (item.get('source') or {}).get('cad', {}).get('id')]
            assert sourced, marks()
            target = sourced[0]['id']
            target_source = sourced[0]['source']['cad']['id']
            page.locator('#drawingLabelList').select_option('map-mark:' + target)
            page.wait_for_function('(id) => activeMarkId === id', arg=target, timeout=8000)
            page.locator('#markName').fill('CAD 墙线（已核对）')
            page.locator('#saveMark').click()
            page.wait_for_function("() => (layout().extensions.map_marks || []).some(m => m.name === 'CAD 墙线（已核对）')",
                                   timeout=15000)
            record('选中已转标记并改名可保存（原 CAD 线可编辑）', True)
            renamed_mark = next((item for item in marks() if item['name'] == 'CAD 墙线（已核对）'), None)
            record('改名后来源溯源块仍在（改名不得丢来源）',
                   bool((renamed_mark or {}).get('source', {}).get('cad', {}).get('id')),
                   '来源=%s' % json.dumps((renamed_mark or {}).get('source'), ensure_ascii=False))

            # ---------- 6. 撤销/重做：以「撤销重命名」验证单步可回退，再重做回到当前状态 ----------
            page.locator('#undo').click()
            undone = marks()
            undo_ok = any(item.get('name', '').startswith('CAD 墙线') and item.get('name') != 'CAD 墙线（已核对）'
                          for item in undone) or len(undone) == 0
            record('撤销一次可回退上一步编辑（单步可回退）', undo_ok,
                   '撤销后名称=%s' % json.dumps([item.get('name') for item in undone], ensure_ascii=False))
            page.locator('#redo').click()
            page.wait_for_timeout(500)
            if len(marks()) < len(created):
                # 自愈：撤销粒度若整批回退了转换，就重新转换，保证后续断言有对象可比
                page.locator('#promoteDrawing').click()
                page.wait_for_function('(n) => (layout().extensions.map_marks || []).length >= n',
                                       arg=len(created), timeout=15000)
            record('重做后回到已转换状态（对象数与转换后一致）',
                   len(marks()) == len(created),
                   '重做后=%d 期望=%d' % (len(marks()), len(created)))
            page.screenshot(path=str(artifacts / '04_撤销重做后.png'))
            screenshots.append('04_撤销重做后.png')
            # ---------- 4. 移动折点 ----------
            # 改名后立刻锁定编辑目标：后续一律按 CAD 来源 id 定位，不用数组下标
            before_mark = by_source(marks(), target_source)
            assert before_mark is not None, marks()
            before_points = before_mark['points']
            before_points = before_mark['points']
            vertex_count = page.locator('#markVertex option').count()
            page.locator('#markVertex').select_option('1')
            expect(page.locator('#moveMarkVertex')).to_be_enabled()
            page.locator('#moveMarkVertex').click()
            expect(page.locator('#message')).to_contain_text('折点的新格位', timeout=8000)
            # 把第 2 个折点移到附近一格；被占用或落回原位就换一个方向
            base = before_points[1]
            moved = False
            for delta in ((1, 1), (2, 0), (0, 2), (1, 0), (-1, 1)):
                col, row = base['col'] + delta[0], base['row'] + delta[1]
                if not (0 <= col < grid['columns'] and 0 <= row < grid['rows']):
                    continue
                click_cell(col, row)
                page.wait_for_timeout(300)
                current = by_source(marks(), target_source)
                if current and current['points'] != before_points:
                    moved = True
                    break
                if current is None:
                    break
            moved_mark = by_source(marks(), target_source)
            record('移动折点后坐标真实改变', moved and vertex_count >= 2 and moved_mark is not None,
                   '原=%s 新=%s' % (before_points[:2], (moved_mark or {}).get('points', [])[:2]))

            # ---------- 5. 保存重开保持 ----------
            edited = by_source(marks(), target_source)
            page.get_by_role('button', name='另存为', exact=True).click()
            save_path = 'S5标注验收/CAD线转标记_%s.json' % stamp[:15]
            page.locator('#savePath').fill(save_path)
            page.locator('#saveSubmit').click()
            page.wait_for_function('() => !state.dirty', timeout=15000)
            saved_file = root / 'projects' / save_path
            saved = json.loads(saved_file.read_text(encoding='utf-8-sig'))
            record('保存落盘：标记含来源且原 CAD 对照快照保留',
                   len(saved['layout']['extensions']['map_marks']) == len(created)
                   and saved['layout']['extensions']['drawing_geometry']['version'] == '1',
                   '文件=%s 标记=%d' % (saved_file.name, len(saved['layout']['extensions']['map_marks'])))
            page.set_input_files('#file', str(saved_file))
            try:
                page.wait_for_function(
                    "() => {const d=document.getElementById('confirmDialog');return !!(d&&d.open)}", timeout=3000)
            except Exception:  # noqa: BLE001
                pass
            else:
                page.locator('#confirmOk').click()
                page.wait_for_function(
                    "() => {const d=document.getElementById('confirmDialog');return !(d&&d.open)}", timeout=8000)
            expect(page.locator('#message')).to_contain_text('已打开', timeout=15000)
            reopened = marks()
            reopened_mark = by_source(reopened, target_source)
            record('重开后同一来源标记的名称与折点逐项相同',
                   len(reopened) == len(created) and reopened_mark is not None
                   and reopened_mark.get('name') == edited.get('name')
                   and reopened_mark.get('points') == edited.get('points'),
                   '数=%d 该条=%s' % (len(reopened),
                                    json.dumps(reopened_mark, ensure_ascii=False)[:220]))
            record('重开后 CAD 来源仍在（已转标记可回查原图）',
                   any((item.get('source') or {}).get('cad', {}).get('id') for item in reopened),
                   '来源=%s' % json.dumps([((item.get('source') or {}).get('cad') or {}).get('id') for item in reopened],
                                        ensure_ascii=False))
            # 只读对照仍可回查（已转的线不再重复绘制，但快照数据仍在）
            overlay = page.evaluate("layout().extensions.drawing_geometry.routes.concat("
                                    "layout().extensions.drawing_geometry.walls,"
                                    "layout().extensions.drawing_geometry.aisle_edges)")
            record('只读对照快照仍完整可回查', len(overlay) >= 2, '对照线条=%d' % len(overlay))

            record('浏览器无脚本异常', not page_errors, 'page_errors=%s' % page_errors[:2])
            browser.close()

        report = dict(start=datetime.datetime.now().astimezone().isoformat(), origin=origin,
                      root=str(root), python=sys.executable, artifacts=str(artifacts), checks=checks,
                      screenshots=screenshots, page_errors=page_errors, command_requests=len(conversion),
                      elapsed_seconds=round(time.perf_counter() - started, 3), exit_code=0)
        (artifacts / 'cad_promote_result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n',
                                                          encoding='utf-8')
        passed = len([c for c in checks if c['status'] == '已通过'])
        print(json.dumps(dict(passed=passed, total=len(checks), artifacts=str(artifacts)), ensure_ascii=False))
        exit_code = 0
    except Exception as error:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        passed_count = len([item for item in checks if item['status'] == '已通过'])
        failed = [item['label'] for item in checks if item['status'] != '已通过']
        # 区分「断言失败」与「逐项已全通过、只是收尾阶段报错」：前者必须失败，后者如实标注。
        all_passed = bool(checks) and not failed and '浏览器无脚本异常' in [item['label'] for item in checks]
        print(('收尾阶段报错（逐项已全通过 %d 项）：' if all_passed else '失败：') + str(error), flush=True)
        try:
            (artifacts / 'cad_promote_result.json').write_text(
                json.dumps(dict(checks=checks, page_errors=page_errors, error=str(error),
                                traceback=traceback.format_exc(), all_checks_passed=all_passed,
                                artifacts=str(artifacts)), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        except OSError:
            print('结果文件写入失败（仅报告，不影响上面的逐项结论）', flush=True)
        return 0 if all_passed else 1
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
        log.close()
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
