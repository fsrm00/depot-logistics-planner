"""DS 侧补充断言：S1 的 6 项边界 + S2 的页面内确认对话框（卡 K21）。

不修改 ui_checks.py（GPT 所有，本工作树里不存在）；本文件属 DS 卡片范围，可独立运行。
用法：
  <含 .venv 的根目录>\\.venv\\Scripts\\python.exe -X utf8 -u tools\\ui_checks_ds.py --root .
退出码：0 全部通过；1 有失败项。
"""
import argparse
import base64
import datetime
import json
import re
import subprocess
import sys
import time
from pathlib import Path

# 画布像素统计：red = 偏红像素数（确认前的高亮用暖红 fill/stroke），hash = 全画布像素指纹。
CANVAS_STATS = """() => {
  const c = document.getElementById('canvas');
  const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
  let red = 0, h = 0;
  for (let i = 0; i < d.length; i += 4) {
    const r = d[i], g = d[i + 1], b = d[i + 2];
    if (r > 150 && r - g > 50 && r - b > 50) red++;
    h = (h * 31 + r + g * 7 + b * 13) >>> 0;
  }
  return {red: red, hash: h, w: c.width, dh: c.height};
}"""

CONFIRM_OPEN = "() => {const d = document.getElementById('confirmDialog'); return !!(d && d.open)}"
CONFIRM_CLOSED = "() => {const d = document.getElementById('confirmDialog'); return !(d && d.open)}"
# 笔刷悬停轮廓画在画布上是青色虚线（#128375）；地形与网格色都取不到这个组合。
TEAL_STATS = """() => {
  const c = document.getElementById('canvas');
  const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
  let teal = 0;
  for (let i = 0; i < d.length; i += 4) {
    const r = d[i], g = d[i + 1], b = d[i + 2];
    if (r < 80 && g > 90 && b > 80 && g > r + 40) teal++;
  }
  return teal;
}"""
# 保存一张画布快照（像素留在页面内，只把比较结果带回 Python）。
CANVAS_STORE = """(tag) => {
  const c = document.getElementById('canvas');
  window.__snaps = window.__snaps || {};
  window.__snaps[tag] = {w: c.width, h: c.height,
    data: c.getContext('2d').getImageData(0, 0, c.width, c.height).data};
  return {w: c.width, h: c.height};
}"""
CANVAS_DIFF = """(tag) => {
  const c = document.getElementById('canvas');
  const s = window.__snaps && window.__snaps[tag];
  if (!s) return {error: 'no-snapshot'};
  if (s.w !== c.width || s.h !== c.height) return {error: 'size', before: [s.w, s.h], after: [c.width, c.height]};
  const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
  const cols = 16, rows = 8, bins = new Array(cols * rows).fill(0);
  let diff = 0, minX = 1e9, minY = 1e9, maxX = -1, maxY = -1;
  for (let y = 0; y < c.height; y++) {
    for (let x = 0; x < c.width; x++) {
      const i = (y * c.width + x) * 4;
      if (d[i] !== s.data[i] || d[i + 1] !== s.data[i + 1] || d[i + 2] !== s.data[i + 2]) {
        diff++;
        if (x < minX) minX = x;
        if (x > maxX) maxX = x;
        if (y < minY) minY = y;
        if (y > maxY) maxY = y;
        bins[Math.min(rows - 1, y * rows / c.height | 0) * cols + Math.min(cols - 1, x * cols / c.width | 0)]++;
      }
    }
  }
  return {diff: diff, total: c.width * c.height, bbox: [minX, minY, maxX, maxY], bins: bins};
}"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--browser', default='chrome')
    args = parser.parse_args()
    root = args.root.resolve()

    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    artifacts = root / 'checks' / 'ui_runs' / ('ds_' + stamp)
    artifacts.mkdir(parents=True)
    started = time.perf_counter()
    checks, screenshots = [], []
    page_errors = []
    cancel_pixel_check = None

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

        server = subprocess.Popen(
            [sys.executable, '-X', 'utf8', '-u', 'app.py', '--port', '0', '--no-browser'],
            cwd=root, stdout=log, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0)
        origin = None
        deadline = time.perf_counter() + 10
        while time.perf_counter() < deadline:
            if server.poll() is not None:
                raise RuntimeError('应用启动失败：' + log_path.read_text(encoding='utf-8-sig', errors='replace'))
            match = re.search(r'http://127\.0\.0\.1:\d+', log_path.read_text(encoding='utf-8-sig', errors='replace'))
            if match:
                origin = match.group()
                break
            time.sleep(0.05)
        if origin is None:
            raise TimeoutError('应用启动超过 10 秒')
        print('origin=' + origin, flush=True)

        with sync_playwright() as playwright:
            options = dict(headless=True, timeout=15000)
            if args.browser != 'chromium':
                options['channel'] = args.browser
            browser = playwright.chromium.launch(**options)
            context = browser.new_context(viewport=dict(width=1440, height=1000),
                                          locale='zh-CN', device_scale_factor=1)
            context.set_default_timeout(5000)

            # 只应截获“新分区名称 / 新尺寸”这类原生输入框；危险操作的确认必须走页面内对话框。
            dialog_log = []
            policy = {'action': 'accept', 'text': None}

            def handle_dialog(dialog):
                dialog_log.append(dict(type=dialog.type, message=dialog.message[:160], action=policy['action']))
                if policy['action'] == 'dismiss':
                    dialog.dismiss()
                elif dialog.type == 'prompt':
                    dialog.accept(policy['text'] or '')
                else:
                    dialog.accept()

            page = context.new_page()
            page.on('pageerror', lambda error: page_errors.append(str(error)))
            page.on('dialog', handle_dialog)
            page.goto(origin + '/map-editor', wait_until='networkidle', timeout=10000)
            expect(page.locator('#message')).to_contain_text('先试画')

            def text_of(selector):
                return page.locator(selector).inner_text()

            def layout_of():
                body = page.request.get(origin + '/api/state', timeout=3000).json()
                return body['project']['layout']

            def cell_point(column, row):
                view = page.evaluate('({zoom,panX,panY})')
                box = page.locator('#canvas').bounding_box()
                return (box['x'] + view['panX'] + (column + 0.5) * view['zoom'],
                        box['y'] + view['panY'] + (row + 0.5) * view['zoom'])

            def click_cell(column, row):
                point = cell_point(column, row)
                page.mouse.move(*point)
                page.mouse.down()
                page.mouse.up()

            def drag_cells(first, last):
                page.mouse.move(*cell_point(*first))
                page.mouse.down()
                page.mouse.move(*cell_point(*last), steps=8)
                page.mouse.up()

            def command(op, wait=True):
                if not wait:
                    op()
                    page.wait_for_timeout(400)
                    return None
                with page.expect_response(lambda r: r.url == origin + '/api/command', timeout=8000) as pending:
                    op()
                return pending.value.json()

            def command_response(op):
                with page.expect_response(lambda r: r.url == origin + '/api/command', timeout=8000) as pending:
                    op()
                return pending.value.json()

            # ---------- 页面内确认对话框的驱动 ----------
            def confirm_open():
                return page.evaluate(CONFIRM_OPEN)

            def wait_confirm_open(timeout=8000):
                page.wait_for_function(CONFIRM_OPEN, timeout=timeout)

            def wait_confirm_closed(timeout=8000):
                page.wait_for_function(CONFIRM_CLOSED, timeout=timeout)

            def confirm_facts():
                return page.locator('#confirmFacts').inner_text()

            def confirm_text():
                return page.locator('#confirmDialog').inner_text()

            def answer_confirm(ok):
                page.locator('#confirmOk' if ok else '#confirmCancel').click()
                wait_confirm_closed()

            def canvas_stats():
                return page.evaluate(CANVAS_STATS)

            def dump_canvas(name):
                """把当前画布存成 PNG（截图里有面板与对话框，这里单独留画布本身作证据）。"""
                data = page.evaluate("() => document.getElementById('canvas').toDataURL('image/png')")
                (artifacts / name).write_bytes(base64.b64decode(data.split(',', 1)[1]))
                screenshots.append(name)

            def dismiss_discard_if_open(timeout=2000):
                """“当前有未保存内容”的提醒改为页面内对话框后，新建/载入前需先应答。"""
                try:
                    page.wait_for_function(CONFIRM_OPEN, timeout=timeout)
                except Exception:  # noqa: BLE001  没有提醒（未保存内容为空）时正常继续
                    return False
                answer_confirm(True)
                return True

            def new_site(columns, rows, name):
                policy['action'] = 'accept'
                page.locator('#new').click()
                dismiss_discard_if_open()
                expect(page.locator('#newDialog')).to_be_visible()
                page.locator('#newName').fill(name)
                page.locator('#newCols').fill(str(columns))
                page.locator('#newRows').fill(str(rows))
                page.locator('#newSubmit').click()
                expect(page.locator('#projectTitle')).to_have_text(name)

            def load_example():
                policy['action'] = 'accept'
                page.locator('#example').click()
                dismiss_discard_if_open()
                expect(page.locator('#message')).to_contain_text('已载入', timeout=8000)

            def set_brush(value):
                # 真实失焦（Tab）触发 change，而不是直接 dispatch_event('change')。
                page.locator('#brushSize').fill(value)
                page.locator('#brushSize').press('Tab')
                page.wait_for_timeout(80)

            def choose_terrain(name):
                page.locator('[data-channel="terrain"]').click()
                page.get_by_role('button', name=name, exact=True).click()

            def choose_tool(tool):
                page.locator('[data-tool="%s"]' % tool).click()

            def create_zone(name):
                policy['action'] = 'accept'
                policy['text'] = name
                expected = len(layout_of()['zones']) + 1
                page.locator('#zoneCreate').click()
                page.wait_for_function(
                    "n => document.querySelectorAll('#zoneList option').length === n",
                    arg=expected, timeout=8000)

            # ---------- 1. 矩形提交成功后 #selection 保留（S1） ----------
            new_site(20, 10, 'DS边界-矩形选区')
            choose_terrain('地面')
            choose_tool('rectangle')
            body = command(lambda: drag_cells((2, 3), (6, 6)))
            painted = len(body['project']['layout']['cells'])
            expect(page.locator('#selection')).to_contain_text('20 格 / 20 m²')
            record('矩形提交成功后 #selection 保留 20 格 / 20 m²',
                   painted == 20 and '20 格 / 20 m²' in text_of('#selection'),
                   'cells=%d selection=%s' % (painted, text_of('#selection').replace('\n', ' | ')))
            page.screenshot(path=str(artifacts / '01_矩形成功后选区.png'))
            screenshots.append('01_矩形成功后选区.png')

            # ---------- 2. 小数笔刷回写为整数 + 提示（S1） ----------
            set_brush('3.9')
            value = page.locator('#brushSize').input_value()
            hint = text_of('#brushHint')
            title = page.locator('#brushSize').get_attribute('title') or ''
            record('笔刷输入 3.9 失焦后回写 3 且提示“实际生效 3 格”',
                   value == '3' and '实际生效 3 格' in hint and '3×3' in title,
                   'value=%s hint=%s title=%s' % (value, hint, title))

            # ---------- 3. 空 / 0 / -2 / 99 归一化，且 3 格提交 9 格（S1） ----------
            cases = []
            for given, expected in (('', '1'), ('0', '1'), ('-2', '1'), ('99', '30')):
                set_brush(given)
                cases.append((given, page.locator('#brushSize').input_value(), expected))
            normalized = all(actual == expected for _, actual, expected in cases)
            new_site(20, 10, 'DS边界-笔刷归一')
            choose_terrain('地面')
            choose_tool('brush')
            set_brush('3')
            body = command(lambda: click_cell(5, 5))
            committed = len(body['project']['layout']['cells'])
            record('空/0/-2/99 归一化为 1/1/1/30，笔刷 3 实际提交 9 格',
                   normalized and committed == 9,
                   'cases=%s committed=%d' % (cases, committed))

            # ---------- 4. 贴边裁剪：轮廓像素 + 提交格数（S1 提交格数 + K21 预览证据） ----------
            new_site(20, 10, 'DS边界-贴边(19,9)')
            choose_terrain('地面')
            choose_tool('brush')
            set_brush('3')
            hover_teal = {}
            for spot in ((19, 9), (18, 9), (5, 5)):
                page.mouse.move(*cell_point(*spot))
                page.wait_for_timeout(150)
                hover_teal[spot] = page.evaluate(TEAL_STATS)
            page.mouse.move(*cell_point(19, 9))
            page.wait_for_timeout(150)
            dump_canvas('01b_贴边预览(19,9).png')
            page.screenshot(path=str(artifacts / '01b_贴边预览整页.png'))
            screenshots.append('01b_贴边预览整页.png')
            body = command(lambda: click_cell(19, 9))
            corner = len(body['project']['layout']['cells'])
            new_site(20, 10, 'DS边界-贴边(18,9)')
            choose_terrain('地面')
            choose_tool('brush')
            set_brush('3')
            body = command(lambda: click_cell(18, 9))
            edge = len(body['project']['layout']['cells'])
            record('贴边裁剪：笔刷3 悬停(19,9) 轮廓像素少于(18,9)少于(5,5)，提交 1 / 2 格',
                   corner == 1 and edge == 2
                   and hover_teal[(19, 9)] < hover_teal[(18, 9)] < hover_teal[(5, 5)],
                   'corner=%d edge=%d 青色轮廓像素=%s' % (corner, edge, hover_teal))

            # ---------- 5. 危险操作 → 页面内确认框：影响范围 + 画布高亮 + Esc 取消不变（K21） ----------
            load_example()
            layout = layout_of()
            revision_before = layout['revision']
            before_map = {(c['col'], c['row']): c for c in layout['cells']}
            zone_cell = next(c for c in layout['cells'] if c.get('zone_id'))
            target = {(zone_cell['col'] + dc, zone_cell['row'] + dr) for dc in (0, 1) for dr in (0, 1)}
            zoned_targets = {p for p in target if before_map.get(p, {}).get('zone_id')}
            choose_terrain('场外')
            choose_tool('rectangle')
            selection_before = text_of('#selection')

            page.mouse.move(*cell_point(3, 3))
            page.wait_for_timeout(200)

            def settle():
                """稳定帧：清掉悬停/拖动这类纯视图态并重绘，避免把它们当成危险高亮残留。"""
                page.evaluate('drag=null;placing=null;hover=null;draw()')
                page.wait_for_timeout(250)

            settle()
            control_a = canvas_stats()
            settle()
            control_b = canvas_stats()
            record('渲染稳定帧：同一状态连续两次重绘像素完全一致',
                   control_a == control_b,
                   '第一次=%s 第二次=%s' % (control_a, control_b))

            view_before = page.evaluate('({zoom,panX,panY,lastW,lastH,cw:canvas.clientWidth,ch:canvas.clientHeight})')
            before_stats = control_b
            page.evaluate(CANVAS_STORE, 'before')
            dump_canvas('02a_确认前画布.png')
            dialogs_before = len(dialog_log)
            command(lambda: drag_cells((zone_cell['col'], zone_cell['row']),
                                       (zone_cell['col'] + 1, zone_cell['row'] + 1)), wait=False)
            wait_confirm_open()
            page.wait_for_timeout(250)
            facts = confirm_facts()
            during_stats = canvas_stats()
            dump_canvas('02b_确认中高亮画布.png')
            page.screenshot(path=str(artifacts / '02_页面内确认框与画布高亮.png'))
            screenshots.append('02_页面内确认框与画布高亮.png')

            native_during = len(dialog_log) - dialogs_before
            record('危险操作弹出页面内确认框，并列出受影响格数与面积 m²',
                   bool(zoned_targets)
                   and re.search(r'\d+ 格 / \d+ m²', facts) is not None
                   and ('列范围' in facts) and ('行范围' in facts) and native_during == 0,
                   'facts=%s native_dialogs=%d' % (facts.replace('\n', ' | '), native_during))
            record('确认前画布高亮受影响格（像素出现暖红高亮）',
                   during_stats['hash'] != before_stats['hash']
                   and during_stats['red'] > before_stats['red'] + 20,
                   'red %d→%d hash %d→%d' % (before_stats['red'], during_stats['red'],
                                              before_stats['hash'], during_stats['hash']))

            page.keyboard.press('Escape')
            wait_confirm_closed()
            settle()
            after_stats = canvas_stats()
            view_after = page.evaluate('({zoom,panX,panY,lastW,lastH,cw:canvas.clientWidth,ch:canvas.clientHeight})')
            pixel_diff = page.evaluate(CANVAS_DIFF, 'before')
            dump_canvas('02c_取消后画布.png')
            revision_after = layout_of()['revision']
            selection_after = text_of('#selection')
            record('Esc 取消：布局版本与选区均不变，画布高亮被清除',
                   revision_after == revision_before and selection_after == selection_before
                   and after_stats['red'] <= before_stats['red'] + 40,
                   'revision %s→%s 选区不变=%s red %d→%d' %
                   (revision_before, revision_after, selection_after == selection_before,
                    before_stats['red'], after_stats['red']))
            page.screenshot(path=str(artifacts / '03_取消后恢复原样.png'))
            screenshots.append('03_取消后恢复原样.png')
            # 逐像素一致性放在全部用例之后再判定，先保留诊断数据。
            cancel_pixel_check = dict(pixel_diff=pixel_diff, view_equal=view_after == view_before,
                                      before=before_stats, after=after_stats,
                                      view_before=view_before, view_after=view_after)
            print('诊断 取消前后像素差=' + json.dumps(pixel_diff, ensure_ascii=False), flush=True)

            # ---------- 6. 确认（Enter）后沿用原 policy：paint_terrain → outside_zone_policy=clear ----------
            drag_cells((zone_cell['col'], zone_cell['row']),
                       (zone_cell['col'] + 1, zone_cell['row'] + 1))
            wait_confirm_open()
            confirmed = command_response(lambda: page.keyboard.press('Enter'))
            wait_confirm_closed()
            # 改成场外且无归属的格子会从 layout.cells 里消失（records() 只留非默认格），缺省即等于场外。
            after_map = {(c['col'], c['row']): c for c in layout_of()['cells']}
            cleared = all(after_map.get(p, {}).get('terrain_id', 'T_OUTSIDE') == 'T_OUTSIDE'
                          and not after_map.get(p, {}).get('zone_id') for p in target)
            record('Enter 确认后按原 policy 生效：地形改场外且分区归属一并清除',
                   confirmed['result']['applied'] is True and cleared
                   and confirmed['result']['revision'] == revision_before + 1,
                   'applied=%s revision=%s 目标格=%s' %
                   (confirmed['result']['applied'], confirmed['result']['revision'], sorted(target)))
            page.screenshot(path=str(artifacts / '04_确认后按原policy生效.png'))
            screenshots.append('04_确认后按原policy生效.png')

            # ---------- 7. CROP_REQUIRED：列出裁剪格数与范围，确认后裁剪（V15） ----------
            new_site(20, 10, 'DS对话框-裁剪')
            choose_terrain('地面')
            choose_tool('rectangle')
            command(lambda: drag_cells((2, 2), (9, 9)))
            painted_cells = len(layout_of()['cells'])
            policy['action'] = 'accept'
            policy['text'] = '8,10'
            page.locator('#resize').click()
            wait_confirm_open()
            crop_facts = confirm_facts()
            page.screenshot(path=str(artifacts / '05_裁剪确认与范围高亮.png'))
            screenshots.append('05_裁剪确认与范围高亮.png')
            with page.expect_response(lambda r: r.url == origin + '/api/command', timeout=8000) as pending:
                page.locator('#confirmOk').click()
            cropped = pending.value.json()
            wait_confirm_closed()
            cropped_layout = layout_of()
            kept = len(cropped_layout['cells'])
            record('缩容裁剪：确认框列出裁掉 16 格 / 16 m² 与列范围，确认后裁剪生效',
                   painted_cells == 64 and cropped['result']['applied'] is True
                   and '16 格 / 16 m²' in crop_facts and '列范围' in crop_facts
                   and cropped_layout['grid']['columns'] == 8 and kept == 48,
                   'painted=%d kept=%d grid=%s facts=%s' %
                   (painted_cells, kept, cropped_layout['grid'], crop_facts.replace('\n', ' | ')))

            # ---------- 8. CELL_CONFLICT：列出覆盖格数，确认后按 overwrite 覆盖 ----------
            new_site(20, 10, 'DS对话框-覆盖')
            choose_terrain('地面')
            choose_tool('rectangle')
            command(lambda: drag_cells((2, 2), (4, 4)))
            choose_terrain('墙体')
            set_brush('1')
            choose_tool('brush')
            command(lambda: click_cell(6, 6))
            choose_tool('select')
            drag_cells((2, 2), (4, 4))
            page.locator('#copy').click()
            page.locator('#paste').click()
            conflict = command(lambda: click_cell(6, 6))
            wait_confirm_open()
            conflict_facts = confirm_facts()
            page.screenshot(path=str(artifacts / '06_覆盖确认.png'))
            screenshots.append('06_覆盖确认.png')
            with page.expect_response(lambda r: r.url == origin + '/api/command', timeout=8000) as pending:
                page.locator('#confirmOk').click()
            overwritten = pending.value.json()
            wait_confirm_closed()
            after_map = {(c['col'], c['row']): c for c in layout_of()['cells']}
            record('粘贴覆盖：确认框列出覆盖 1 格 / 1 m²，确认后按 overwrite 覆盖',
                   conflict['result']['issues'][0]['code'] == 'CELL_CONFLICT'
                   and '1 格 / 1 m²' in conflict_facts
                   and overwritten['result']['applied'] is True
                   and after_map[(6, 6)]['terrain_id'] == 'T_GROUND',
                   'issue=%s facts=%s applied=%s cell(6,6)=%s' %
                   (conflict['result']['issues'][0]['code'], conflict_facts.replace('\n', ' | '),
                    overwritten['result']['applied'], after_map[(6, 6)]['terrain_id']))

            # ---------- 9. ZONE_OVERLAP（assign_zone）：列出替换格数，确认后 replace ----------
            new_site(20, 10, 'DS对话框-分区替换')
            choose_terrain('地面')
            choose_tool('rectangle')
            command(lambda: drag_cells((2, 2), (5, 5)))
            create_zone('A区')
            choose_tool('select')
            drag_cells((2, 2), (5, 5))
            command(lambda: page.locator('#assign').click())
            create_zone('B区')
            choose_tool('select')
            drag_cells((4, 4), (5, 5))  # 只框选已涂地面的格，避免撞上服务端 ZONE_ON_OUTSIDE 规则
            overlap = command(lambda: page.locator('#assign').click())
            wait_confirm_open()
            overlap_facts = confirm_facts()
            page.screenshot(path=str(artifacts / '07_分区替换确认.png'))
            screenshots.append('07_分区替换确认.png')
            with page.expect_response(lambda r: r.url == origin + '/api/command', timeout=8000) as pending:
                page.locator('#confirmOk').click()
            replaced = pending.value.json()
            wait_confirm_closed()
            zone_b = next(z['id'] for z in layout_of()['zones'] if z['name'] == 'B区')
            after_map = {(c['col'], c['row']): c for c in layout_of()['cells']}
            moved = {(4, 4), (4, 5), (5, 4), (5, 5)}
            record('分区重叠：确认框列出替换 4 格 / 4 m²，确认后按 overlap_policy=replace 改归',
                   overlap['result']['issues'][0]['code'] == 'ZONE_OVERLAP'
                   and '4 格 / 4 m²' in overlap_facts
                   and replaced['result']['applied'] is True
                   and all(after_map[p]['zone_id'] == zone_b for p in moved),
                   'issue=%s facts=%s applied=%s' %
                   (overlap['result']['issues'][0]['code'], overlap_facts.replace('\n', ' | '),
                    replaced['result']['applied']))

            # ---------- 10. delete_zone：页面内确认，取消后分区与归属不变 ----------
            before_delete = layout_of()
            page.locator('#zoneDelete').click()
            wait_confirm_open()
            delete_facts = confirm_facts()
            delete_title = text_of('#confirmTitle')
            delete_text = confirm_text()
            page.screenshot(path=str(artifacts / '08_删除分区确认.png'))
            screenshots.append('08_删除分区确认.png')
            answer_confirm(False)
            page.wait_for_timeout(300)
            after_delete = layout_of()
            same_zones = [z['id'] for z in after_delete['zones']] == [z['id'] for z in before_delete['zones']]
            record('删除分区：页面内确认列出清除归属格数，取消后分区与归属均不变',
                   '删除分区' in delete_title and 'B区' in delete_text and '格 / ' in delete_facts
                   and after_delete['revision'] == before_delete['revision'] and same_zones,
                   'title=%s facts=%s revision %s→%s 分区不变=%s' %
                   (delete_title, delete_facts.replace('\n', ' | '),
                    before_delete['revision'], after_delete['revision'], same_zones))

            # ---------- 11. groundAll：页面内确认列出全场地格数/面积，确认后铺满 ----------
            new_site(20, 10, 'DS对话框-铺满')
            page.locator('#groundAll').click()
            wait_confirm_open()
            ground_facts = confirm_facts()
            page.screenshot(path=str(artifacts / '09_一键铺满确认.png'))
            screenshots.append('09_一键铺满确认.png')
            with page.expect_response(lambda r: r.url == origin + '/api/command', timeout=8000) as pending:
                page.locator('#confirmOk').click()
            grounded = pending.value.json()
            wait_confirm_closed()
            ground_layout = layout_of()
            record('一键铺满地面：确认框列出 200 格 / 200 m²，确认后全场地均为地面',
                   '200 格 / 200 m²' in ground_facts and grounded['result']['applied'] is True
                   and len(ground_layout['cells']) == 200
                   and all(c['terrain_id'] == 'T_GROUND' for c in ground_layout['cells']),
                   'facts=%s applied=%s cells=%d' %
                   (ground_facts.replace('\n', ' | '), grounded['result']['applied'],
                    len(ground_layout['cells'])))

            # ---------- 12. 最小缩放无负尺寸/无异常（S1） ----------
            new_site(20, 10, 'DS边界-最小缩放')
            choose_terrain('地面')
            choose_tool('brush')
            set_brush('1')
            for _ in range(40):
                page.locator('#zoomOut').click()
            zoom_now = page.evaluate('zoom')
            page.mouse.move(*cell_point(3, 3))
            page.wait_for_timeout(200)
            page.screenshot(path=str(artifacts / '10_最小缩放笔刷轮廓.png'))
            screenshots.append('10_最小缩放笔刷轮廓.png')
            record('缩放到最小(zoom=1)后笔刷悬停无异常',
                   zoom_now == 1 and not page_errors,
                   'zoom=%s page_errors=%s' % (zoom_now, page_errors[:2]))

            # ---------- 13. 危险操作全程未再使用浏览器原生 confirm ----------
            native_confirms = [d for d in dialog_log if d['type'] == 'confirm']
            record('危险操作全程未出现浏览器原生 confirm()（仅保留新分区名称/新尺寸的原生输入框）',
                   not native_confirms,
                   'native_confirms=%s 原生对话框类型=%s' %
                   (native_confirms[:2], sorted({d['type'] for d in dialog_log})))

            # ---------- 14. 取消后逐像素一致性（稳定帧、同一视角；排除悬停/拖动等纯视图态） ----------
            record('Esc 取消后画布与确认前逐像素一致（同一视角、稳定帧，无高亮残留）',
                   cancel_pixel_check['view_equal'] and cancel_pixel_check['pixel_diff'].get('diff') == 0,
                   '视角一致=%s 像素差=%s 视角=%s' %
                   (cancel_pixel_check['view_equal'], cancel_pixel_check['pixel_diff'],
                    cancel_pixel_check['view_before']))

            browser.close()

        report = dict(start=datetime.datetime.now().astimezone().isoformat(), origin=origin,
                      python=sys.executable, browser_channel=args.browser,
                      root=str(root), artifacts=str(artifacts), checks=checks,
                      screenshots=screenshots, page_errors=page_errors, dialog_log=dialog_log,
                      cancel_pixel_check=cancel_pixel_check,
                      elapsed_seconds=round(time.perf_counter() - started, 3), exit_code=0)
        (artifacts / 'ds_result.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(dict(passed=len([c for c in checks if c['status'] == '已通过']),
                              total=len(checks), artifacts=str(artifacts)), ensure_ascii=False))
        exit_code = 0
    except Exception as error:  # noqa: BLE001
        print('失败：' + str(error), flush=True)
        (artifacts / 'ds_result.json').write_text(
            json.dumps(dict(error=str(error), checks=checks, page_errors=page_errors,
                            cancel_pixel_check=cancel_pixel_check,
                            artifacts=str(artifacts), exit_code=1),
                       ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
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
