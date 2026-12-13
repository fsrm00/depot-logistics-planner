"""Real DWG upload -> CAD export -> middle processing -> saved/reopened view."""
import argparse
from contextlib import contextmanager
import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import traceback

from check_runtime import ROOT

sys.path.insert(0,str(ROOT))


def main():
    import app
    from cad_source import engine_path
    from playwright.sync_api import sync_playwright,expect
    parser=argparse.ArgumentParser()
    parser.add_argument('--browser',default='chrome')
    args=parser.parse_args()
    output=ROOT/'checks/dwg_workflow_runs'/datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    output.mkdir(parents=True)
    report=dict(checks=[],page_errors=[],inputs=[],status='running')
    app.WORKSPACE=app.Workspace()
    server=app.bind_server(app.Handler,0)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    origin=f'http://127.0.0.1:{server.server_port}'

    def checked(label,condition=True):
        assert condition,label
        report['checks'].append(label)
        print('通过：'+label,flush=True)

    @contextmanager
    def failure_evidence():
        try:
            yield
        except Exception:
            try:
                page.screenshot(path=str(output/'失败现场.png'),timeout=3000)
                report['ui_at_failure']=page.evaluate('({busy,step,status:document.querySelector("#status")?.textContent,advanced:document.querySelector("#advancedPanel")?.open})')
            except Exception as diagnostic_error:
                report['diagnostic_error']=str(diagnostic_error)
            raise

    try:
        assert engine_path(), 'CAD引擎缺失，真实DWG全链未执行'
        base=Path(os.environ.get('WAREHOUSE_CAD_RECIPES_DIR') or (ROOT/'checks'/'cad-middle-20261109'))
        drawings=[('原生DWG小样',base/'dwg-roundtrip/fixture.dwg'),('示范车间DWG',base/'全模型复测/示范车间_分析副本.dwg')]
        with sync_playwright() as pw, failure_evidence():
            browser=pw.chromium.launch(channel=args.browser,headless=True,timeout=15000)
            page=browser.new_page(viewport=dict(width=1440,height=1000))
            page.set_default_timeout(10000)
            page.on('pageerror',lambda e:report['page_errors'].append(str(e)))
            page.goto(origin+'/cad-workbench')
            page.wait_for_function('!!sourceInfo')
            expect(page.locator('#extractDrawing')).to_be_disabled()
            checked('新项目第一步是DWG/DXF选择，未选文件不可误启动')
            checked('普通界面隐藏路径和技术参数',not page.locator('#drawingPath').is_visible() and not page.locator('#originX').is_visible())
            page.locator('#showAdvanced').click()
            page.locator('#fallbackFiles > summary').click()
            page.locator('#drawingPath').fill('D:/不存在的测试目录/没有这份图纸.dwg')
            expect(page.locator('#extractDrawing')).to_be_enabled()
            page.locator('#extractDrawing').click()
            page.wait_for_function('!busy')
            checked('路径错误时直接说明找不到图纸，保留当前项目', 'CAD_SOURCE_NOT_FOUND' in page.locator('#status').inner_text() and app.WORKSPACE.cad_workbench.state is None)
            for index,(label,original) in enumerate(drawings):
                print('完整路径开始：'+label,flush=True)
                before=hashlib.sha256(original.read_bytes()).hexdigest()
                copied=output/(label+' 中文输入.dwg')
                copied.write_bytes(original.read_bytes())
                if index:
                    page.locator('#showAdvanced').click()
                    page.locator('[data-step="0"]').click()
                    page.locator('#fallbackFiles > summary').click()
                page.locator('#drawingPath').fill('"'+str(copied)+'"')
                expect(page.locator('#extractDrawing')).to_be_enabled()
                checked(label+'粘贴带引号中文路径后提取按钮启用','输入已就绪' in page.locator('#inputReason').inner_text())
                if index:
                    page.once('dialog',lambda d:d.accept())
                page.locator('#extractDrawing').click()
                page.wait_for_function('!busy',timeout=150000)
                checked(label+'从DWG直接提取并自动进入中间层',page.evaluate('!!state&&state.mode==="inventory"&&state.source_import?.source_sha256')==before)
                checked(label+'CAD结果可追溯且保留上传原件',Path(app.WORKSPACE.cad_workbench.state['source_import']['evidence_path']).joinpath(copied.name).read_bytes()==copied.read_bytes())
                phase=page.locator('#extractionStatus').text_content()
                checked(label+'页面明确提示历史范围及实体数量','提取' in phase and '历史' in phase)
                checked(label+'重新提取结果实际完成分类与清洗',page.evaluate('result?.ready===true'))
                if index:
                    checked('示范车间复用既有八层范围，重新提取后2910→69',page.evaluate('result.cleaning.before===2910&&result.cleaning.after===69'))
                page.locator('#saveQuick').click()
                page.wait_for_function('!busy')
                saved=Path(page.evaluate('saved.path'))
                checked(label+'保存处理中间项目',saved.is_file())
                page.locator('[data-step="0"]').click()
                if not page.locator('#bundleFile').is_visible():
                    page.locator('#advancedPanel').evaluate('(e)=>e.open=true')
                page.set_input_files('#bundleFile',str(saved))
                page.once('dialog',lambda d:d.accept())
                page.locator('#loadBundle').click()
                page.wait_for_function('!busy')
                checked(label+'重开保留源DWG身份、清单和规则',page.evaluate('state.source_import.source_sha256')==before)
                page.locator('[data-step="3"]').click()
                page.locator('#process').click()
                page.wait_for_function('!busy')
                page.locator('#generate').click()
                page.wait_for_function('!busy')
                checked(label+'生成系统视图及全套转换证据',page.evaluate('!!generated&&!!result.ready'))
                generated=Path(page.evaluate('generated.path'))
                checked(label+'生成项目经实际存储接口回读',app.load_project(generated.read_bytes())==app.WORKSPACE.cad_workbench.result['project'])
                current=app.WORKSPACE.editor.project
                if app.WORKSPACE.saved!=app.fingerprint(current):
                    page.once('dialog',lambda d:d.accept())
                page.locator('#primaryAction').click()
                page.wait_for_url(origin+'/')
                checked(label+'显式切换到真实画板并显示同一生成项目',app.WORKSPACE.path==str(generated))
                page.get_by_role('link',name='CAD 中间处理',exact=True).click()
                page.wait_for_function('!!state&&!!result')
                checked(label+'重新进入显示图纸和换图入口',page.locator('#chooseDrawing').is_visible() and page.locator('#primaryAction').inner_text()=='生成并打开画板')
                checked(label+'返回工作台恢复同一处理与生成结果',page.evaluate('!!generated&&state.source_import.source_sha256')==before)
                checked(label+'原DWG及上传副本字节未改变',hashlib.sha256(original.read_bytes()).hexdigest()==before and copied.read_bytes()==original.read_bytes())
                page.screenshot(path=str(output/(label+' 完整路径.png')))
                report['inputs'].append(dict(name=label,source=str(original),sha256=before,project=str(generated),
                    evidence=app.WORKSPACE.cad_workbench.state['source_import']['evidence_path']))
            for width,height in [(1440,900),(1024,768),(390,844)]:
                page.set_viewport_size(dict(width=width,height=height))
                box=page.locator('#chooseDrawing').bounding_box()
                checked(str(width)+'窗口DWG入口可见',bool(box) and box['x']>=0 and box['x']+box['width']<=width+1)
                page.locator('#chooseDrawing').click(trial=True)
            checked('真实DWG整条浏览器路径无脚本异常',not report['page_errors'])
            browser.close()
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
        print('完整路径产物：'+str(output),flush=True)


if __name__=='__main__':
    raise SystemExit(main())
