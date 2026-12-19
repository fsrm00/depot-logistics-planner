"""Single-user loopback Web adapter. Run: python -X utf8 app.py"""
import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import secrets
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4
from core.domain_model import new_project, connected, inspect_selection, validate_layout, zone_warnings, LayoutError, require
from core.editor_commands import Editor, PROMOTABLE_GEOMETRY
from core.storage_codec import load_project, save_project, export_layout, fingerprint
from core.business_model import BusinessWorkspace, ScenarioError
from services.benchmark_service import BenchmarkWorkspace
from core.solomon_problem import BenchmarkError
from urllib.parse import parse_qs, urlencode, urlsplit
from core.benchmark_scene import scene_extension, scene_reference
from services.plan_projection_service import ProjectionStore, ProjectionError
from services.grid_service import GridWorkspace
from core.grid_routing import GridError
from services.plant_workspace_service import PlantWorkspace
from services.plant_map_overlay_service import MapOverlayError
from plant_problem import PlantProblemError
from web_api.delivery_routes import DeliveryWorkspace, DeliveryApiError
from delivery_input.mapping import MappingError
from delivery_input.synthetic import OverlayError
from core.solver_diagnostics import SolverFailure
from persistence.local_store import DataError
from services.portal_service import PortalWorkspace


def cleanup_solver_runs(root):
    from core.solver_diagnostics import cleanup
    return cleanup(root)

ROOT = Path(getattr(sys, '_MEIPASS', '')).resolve() if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[1]
TOKEN=secrets.token_urlsafe(24)
MUTEX=threading.Lock()

# Routes that manage their own fine-grained thread/subprocess/SQLite-WAL locks
# without blocking on the in-memory Canvas Editor MUTEX.
LOCK_FREE_POST_ROUTES = frozenset({
    'plant/solve',
    'plant/cancel',
    'plant/solve_status',
    'plant/preflight',
    'plant/trip_sheets',
    'plant/trip_sheets/export',
    'portal/overview',
    'portal/recent',
    'portal/dashboard',
    'delivery/pick-file',
    'data/status',
    'runs/list',
    'runs/get',
    'maps/list',
    'maps/points',
    'parameters/list',
})


def _init_app_logger(root: Path) -> logging.Logger:
    logger = logging.getLogger('logistics_app')
    for h in list(logger.handlers):
        try:
            h.close()
        except OSError:
            pass
        logger.removeHandler(h)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    fmt = logging.Formatter('%(asctime)s [%(levelname)s] %(threadName)s %(message)s')
    added = False
    targets = [root / 'runtime' / 'logs' / 'app.log']
    if getattr(sys, 'frozen', False) or os.environ.get('LOGISTICS_DATA_DIR'):
        from persistence.local_store import data_directory
        targets = [data_directory(root) / 'app.log']
    for log_file in targets:
        try:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding='utf-8')
            handler.setFormatter(fmt)
            logger.addHandler(handler)
            added = True
        except OSError:
            pass
    if not added:
        logger.addHandler(logging.NullHandler())
    return logger


LOGGER = _init_app_logger(ROOT)

def example():
    sample = ROOT / 'examples' / '20米仓库.json'
    if sample.is_file():
        return load_project(sample.read_bytes())
    return new_project('新建场地', 20, 10)


def drawing_conversion(layout):
    """报告 CAD 对照底图里哪些线已转成可编辑标记、哪些还没转。

    只读派生量：不写项目、不进哈希、不影响 input_hash，仅供界面提示与按钮可用性。
    """
    overlay=(layout.get('extensions') or {}).get('drawing_geometry')
    if not (isinstance(overlay,dict) and overlay.get('version')=='1'):
        return dict(available=False,pending=0,promoted=0,roles=[])
    promoted={(mark.get('source') or {}).get('cad',{}).get('id')
              for mark in (layout.get('extensions') or {}).get('map_marks',[])}
    roles,pending=[],0
    for role,label,dashed in PROMOTABLE_GEOMETRY:
        lines=overlay.get(role) or []
        if not lines:
            continue
        left=sum(1 for line in lines if str(line.get('id')) not in promoted)
        pending+=left
        roles.append(dict(role=role,label=label,dashed=dashed,total=len(lines),pending=left))
    return dict(available=bool(roles),pending=pending,promoted=len(promoted),roles=roles)

def capabilities_report():
    """把所有只读能力自述聚合成一份，供界面展示「支持什么 / 不支持什么」。

    只做转述与合并，不自行编造：
    - 每个 surface 原样取自对应模块的 capabilities()；
    - unsupported 由各来源的 limitations[] **合并**而来，聚合层不再手写条目；
    - sources 记录各自的权威端点，便于调用方复核聚合层没有篡改数值。
    """
    from services.benchmark_service import capabilities as benchmark_capabilities
    from core.business_model import capabilities as business_capabilities
    from web_api.drawing_routes import capabilities as drawing_capabilities
    from services.grid_service import capabilities as grid_capabilities
    surfaces = dict(benchmark=benchmark_capabilities(), grid=grid_capabilities(),
                    business=business_capabilities(), drawing=drawing_capabilities())
    unsupported = [dict(item) for surface in surfaces.values()
                   for item in (surface.get('limitations') or [])]
    ids = [entry.get('id') for entry in unsupported]
    require(len(ids) == len(set(ids)), 'INVALID_CAPABILITIES',
            'limitations id 重复：' + ','.join(sorted(ids)))
    return dict(
        version=surfaces['grid'].get('version'),
        read_only=True,
        surfaces=surfaces,
        sources=dict(benchmark='/api/benchmark/solver/capabilities',
                     grid='/api/grid/capabilities',
                     business='/api/business/solver/capabilities',
                     drawing='/api/drawing/capabilities'),
        unsupported=unsupported,
        notes=['只读聚合；每个 surface 原样取自对应模块，未在此处另设默认值',
               'unsupported 由各来源 limitations[] 合并，条目含 id/item/reason/evidence',
               'business.implemented=false 表示业务侧只有结构/引用/单位校验，没有求解',
               'drawing 的 limitations 属文档来源声明（evidence 指向文档或模块字段），不是 CAD 环境实测'],
    )


class Workspace:
    def __init__(self):
        self.editor=Editor(example()); self.saved=None; self.path=''; self.document_id=uuid4().hex
        self.business=BusinessWorkspace(self.editor.project, ROOT)
        self.visualization=ProjectionStore()
        self.benchmark=BenchmarkWorkspace()
        self.grid=GridWorkspace()
        self.delivery=DeliveryWorkspace(ROOT)
        from persistence.production_repo import ProductionData
        self.production_data=ProductionData(self.delivery.local_store)
        import persistence.run_repo as run_store
        run_store.connect(self.grid,self.delivery.local_store,'grid')
        run_store.connect(self.benchmark,self.delivery.local_store,'benchmark')
        self.plant=PlantWorkspace(ROOT, delivery_workspace=self.delivery)
        from services.cad_workbench_service import CadWorkbench
        self.cad_workbench=CadWorkbench(ROOT)
        self.portal=PortalWorkspace(self)

    def state(self):
        from cad_core.overlay_board import board_cad_calibration_summary
        result=dict(project=self.editor.project,dirty=fingerprint(self.editor.project)!=self.saved,
                    path=self.path,document_id=self.document_id,can_undo=bool(self.editor.past),can_redo=bool(self.editor.future),
                    map_marks_supported=True)
        if scene_extension(self.editor.layout) is not None: result['scene_ref']=scene_reference(self.editor.project)
        result['drawing_conversion']=drawing_conversion(self.editor.layout)
        result['board_dxf_overlay']=board_cad_calibration_summary(self.editor.project,root=ROOT)
        return result

    def dispatch(self, route, data):
        require(isinstance(data,dict),'INVALID_SCHEMA','请求须为JSON对象')
        if self.delivery.local_store.restored and route != 'data/status':
            raise DataError('RESTART_REQUIRED', '数据已恢复，请关闭并重启本地服务后继续操作', 409)
        if route.startswith('parameters/'):
            from persistence.run_repo import parameters
            return parameters(self.delivery.local_store,route.split('/')[1],data)
        if route=='runs/list':
            store=self.delivery.local_store
            return {'items':[store.get_document('runs',k) for k in reversed(store.document_keys('runs'))]}
        if route=='runs/get':
            store=self.delivery.local_store
            key=data['id']
            return dict(run=store.get_document('runs',key),request=store.get_document('run_inputs',key),
                        result=store.get_document('run_outputs',key) if key in store.document_keys('run_outputs') else None)
        if route=='runs/delete':
            from persistence.run_repo import delete_run_in_tx
            store=self.delivery.local_store
            key=str(data.get('id','')).strip()
            require(key and key in store.document_keys('runs'),'RUN_NOT_FOUND','求解运行记录不存在')
            item=store.get_document('runs',key)
            require(item.get('status')!='running','RUN_ACTIVE','正在运行的求解任务不能删除')
            with store.write() as con:
                delete_run_in_tx(store, con, key, item)
            store.clear_cache()
            return {'deleted':True,'id':key}
        if route=='runs/clear':
            from persistence.run_repo import delete_run_in_tx
            store=self.delivery.local_store
            removed=0
            with store.write() as con:
                for key in list(store.document_keys('runs')):
                    item=store.get_document_in_tx(con,'runs',key)
                    if item.get('status')=='running':
                        continue
                    delete_run_in_tx(store, con, key, item)
                    removed+=1
            store.clear_cache()
            return {'cleared':True,'removed':removed}
        if route.startswith('library/'):
            from web_api.library_routes import dispatch
            return dispatch(self.delivery,route.split('/')[1],data)
        if route.startswith('maps/'):
            from persistence.map_repo import delete_map, list_maps, rename_map, save_map
            store=self.delivery.local_store
            if route=='maps/list':
                return {'maps':list_maps(store)}
            if route=='maps/points':
                from services.plant_map_overlay_service import load_map_layout
                info=load_map_layout(data.get('path',''),ROOT,store=store)
                return {'path':info['layout_path'],'name':info['layout_name'],'grid':info['grid'],'points':info['points']}
            if route=='maps/save':
                receipt=save_map(store,self.editor.project)
                self.saved=fingerprint(self.editor.project)
                self.path=receipt['path']
                return receipt
            if route=='maps/open':
                return self.portal._resume_map('dbmap:'+data['id'],data)['state']
            if route=='maps/rename':
                return rename_map(store,data.get('id'),data.get('name'))
            if route=='maps/delete':
                return delete_map(store,data.get('id'),force=bool(data.get('force')))
        if route.startswith('portal/'):
            return self.portal.dispatch(route.removeprefix('portal/'), data)
        if route.startswith(('completion/', 'backlog/', 'data/', 'archive/')):
            return self.production_data.dispatch(route, data)
        if route.startswith('plant/'):
            return self.plant.dispatch(route.removeprefix('plant/'), data)
        if route.startswith('delivery/'):
            return self.delivery.dispatch(route.removeprefix('delivery/'), data)
        if route.startswith('cad-workbench/'):
            action=route.removeprefix('cad-workbench/')
            if action=='activate':
                self.cad_workbench.check(data)
                result=self.cad_workbench.result
                require(result is not None and result.get('output_path') and data.get('result_id')==result['result_id'],
                        'CAD_GENERATE_FIRST','请先生成系统视图')
                require(data.get('document_id')==self.document_id and data.get('base_revision')==self.editor.layout['revision'],
                        'REVISION_CONFLICT','当前画板已改变，请重新确认')
                require(fingerprint(self.editor.project)==self.saved or data.get('discard_confirmed') is True,
                        'UNSAVED_PROJECT','请先保存当前画板或确认切换')
                raw=Path(result['output_path']).read_bytes()
                project=load_project(raw)
                require(project==result['project'],'CAD_OUTPUT_CHANGED','生成文件已改变，请使用画板打开功能读取')
                self.editor=Editor(project); self.saved=fingerprint(project); self.path=result['output_path']; self.document_id=uuid4().hex
                return self.state()
            if action=='apply-raw-overlay':
                import base64
                self.cad_workbench.check(data)
                require(data.get('document_id')==self.document_id and data.get('base_revision')==self.editor.layout['revision'],
                        'REVISION_CONFLICT','当前画板版本已改变，请刷新后再叠加')
                from cad_core.overlay_board import board_cad_calibration, normalize_overlay_payload, _workbench_source_sha
                export_req=dict(data)
                aligned_to_board=False
                board_cal=board_cad_calibration(self.editor.project,root=ROOT)
                if board_cal and not isinstance(export_req.get('calibration_override'),dict):
                    wb_state=self.cad_workbench.state or {}
                    wb_inv=None
                    if wb_state.get('mode')=='inventory' and wb_state.get('inventory_b64'):
                        try:
                            wb_inv=json.loads(base64.b64decode(wb_state['inventory_b64']).decode('utf-8-sig'))
                        except (ValueError,UnicodeDecodeError):
                            wb_inv=None
                    wb_sha=_workbench_source_sha(wb_state,wb_inv)
                    if wb_sha and wb_sha==board_cal['source_sha256']:
                        export_req['calibration_override']=dict(
                            origin_wcs=board_cal['origin_wcs'],
                            meters_per_unit=board_cal['meters_per_unit'],
                            columns=board_cal['columns'],
                            rows=board_cal['rows'],
                            basis=board_cal.get('basis',''),
                            independent_check=board_cal.get('independent_check',{}),
                        )
                        aligned_to_board=True
                exported=self.cad_workbench.raw_overlay_export(export_req)
                drawing_geometry,summary=normalize_overlay_payload(exported['packet'],self.editor.layout['grid'])
                result=self.editor.apply_command(
                    dict(command_id=uuid4().hex,type='replace_drawing_geometry',
                         base_revision=self.editor.layout['revision'],
                         payload=dict(drawing_geometry=drawing_geometry)),
                    data.get('locked',[]),
                )
                if result['issues']:
                    issue=result['issues'][0]
                    raise LayoutError(issue['code'],issue['message'],issue.get('cells'))
                preview_url=(exported['packet'].get('drawing_geometry',{}).get('image_overlay') or {}).get('data_url')
                return dict(**self.state(),overlay_path=exported['path'],overlay_rel_path=exported['rel_path'],
                            export_mode=exported.get('export_mode'),overlay_stats=exported['stats'],
                            overlay_summary=summary,aligned_to_board=aligned_to_board,
                            preview_data_url=preview_url,result=result)
            return self.cad_workbench.dispatch(action,data)
        if route.startswith('grid/'):
            return self.grid.dispatch(route.removeprefix('grid/'),data,self.editor.project,self.document_id,
                                      saved=self.saved==fingerprint(self.editor.project))
        if route.startswith('visualization/'):
            return self.visualization.dispatch(route.removeprefix('visualization/'),data)
        if route.startswith('benchmark/'):
            return self.benchmark.dispatch(route.removeprefix('benchmark/'),data,self.editor.project,self.document_id,
                                           saved=self.saved==fingerprint(self.editor.project))
        if route.startswith('business/'):
            return self.business.dispatch(route.removeprefix('business/'),data,self.editor.project,self.document_id)
        e=self.editor; l=e.layout
        if route == 'capabilities':
            return capabilities_report()
        if route == 'drawing/capabilities':
            from web_api.drawing_routes import capabilities as drawing_capabilities
            return drawing_capabilities()
        if route == 'list-drawing-overlays':
            from cad_core.overlay_board import list_saved_overlays
            return dict(overlays=list_saved_overlays(ROOT))
        if route not in ('state','inspect','connected','validate','export','capabilities','drawing/capabilities','list-drawing-overlays'):
            require(data.get('document_id')==self.document_id,'REVISION_CONFLICT','当前项目已切换，请刷新界面')
        if route=='new':
            self.editor=Editor(new_project(data['name'],data['columns'],data['rows'])); self.saved=None; self.path=''; self.document_id=uuid4().hex
        elif route=='open':
            p=load_project(data['content']); self.editor=Editor(p); self.saved=fingerprint(p); self.path=''; self.document_id=uuid4().hex
        elif route=='example':
            self.editor=Editor(example()); self.saved=None; self.path=''; self.document_id=uuid4().hex
        elif route=='command':
            require(isinstance(data.get('command'),dict),'INVALID_SCHEMA','command须为对象')
            result=e.apply_command(data['command'],data.get('locked',[]))
            return dict(**self.state(),result=result)
        elif route=='generate-board-raw-overlay':
            require(data.get('base_revision')==l['revision'],'REVISION_CONFLICT','叠加前画板版本已变化，请刷新后重试')
            from cad_core.overlay_board import RAW_OVERLAY_DIR, build_board_raw_overlay, compact_json, normalize_overlay_payload
            export_mode=data.get('export_mode','full_original')
            packet=build_board_raw_overlay(
                self.editor.project,
                root=ROOT,
                export_mode=export_mode,
                include_hidden=bool(data.get('include_hidden',True)),
            )
            folder=ROOT/RAW_OVERLAY_DIR/('board-'+str(self.editor.project.get('project_id') or 'project'))/uuid4().hex
            folder.mkdir(parents=True)
            path=folder/'原始DWG叠加图层.json'
            path.write_bytes(compact_json(packet))
            require(json.loads(path.read_text(encoding='utf-8-sig'))==packet,'CAD_SAVE_FAILED','叠加图层文件回读失败')
            drawing_geometry,summary=normalize_overlay_payload(packet,l['grid'])
            result=e.apply_command(
                dict(command_id=uuid4().hex,type='replace_drawing_geometry',
                     base_revision=l['revision'],payload=dict(drawing_geometry=drawing_geometry)),
                data.get('locked',[]),
            )
            if result['issues']:
                issue=result['issues'][0]
                raise LayoutError(issue['code'],issue['message'],issue.get('cells'))
            return dict(**self.state(),overlay_path=str(path),
                        overlay_rel_path=str(path.resolve().relative_to(ROOT.resolve())).replace('\\','/'),
                        export_mode=packet.get('mode',export_mode),overlay_stats=packet['stats'],
                        overlay_summary=summary,result=result)
        elif route=='replace-drawing-overlay':
            require(data.get('base_revision')==l['revision'],'REVISION_CONFLICT','叠加前画板版本已变化，请刷新后重试')
            from cad_core.overlay_board import normalize_overlay_payload
            if data.get('clear') is True:
                drawing_geometry,summary=None,None
            elif data.get('saved_path'):
                raw_rel=str(data['saved_path']).strip()
                p=Path(raw_rel)
                target=(p.resolve() if p.is_absolute() else (ROOT/p).resolve())
                projects_root=(ROOT/'projects').resolve()
                require(target.is_relative_to(projects_root),'INVALID_OVERLAY_PATH','叠加图层路径必须位于 projects/ 目录内')
                require(target.suffix.lower()=='.json' and target.is_file(),'OVERLAY_NOT_FOUND',f'找不到叠加图层文件：{raw_rel}')
                payload=json.loads(target.read_text(encoding='utf-8-sig'),
                                   parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
                drawing_geometry,summary=normalize_overlay_payload(payload,l['grid'],target_project=self.editor.project)
            else:
                payload=data.get('payload')
                if payload is None and isinstance(data.get('content'),str):
                    payload=json.loads(data['content'].lstrip('\ufeff'),
                                       parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
                require(payload is not None,'INVALID_OVERLAY','缺少叠加图层内容')
                drawing_geometry,summary=normalize_overlay_payload(payload,l['grid'],target_project=self.editor.project)
            result=e.apply_command(
                dict(command_id=uuid4().hex,type='replace_drawing_geometry',
                     base_revision=l['revision'],payload=dict(drawing_geometry=drawing_geometry)),
                data.get('locked',[]),
            )
            return dict(**self.state(),result=result,overlay_summary=summary)
        elif route in ('undo','redo'):
            result=e.history(route=='redo',data.get('locked',[]))
            return dict(**self.state(),result=result)
        elif route=='save':
            require(data.get('base_revision')==l['revision'],'REVISION_CONFLICT','保存前版本已改变，请重试')
            path=Path(data['path'])
            if not path.is_absolute(): path=ROOT/'projects'/path
            path=path.resolve()
            require(path.is_relative_to(ROOT/'projects'),'SAVE_FAILED','请保存到本工具 projects 文件夹内（可使用中文子目录）')
            require(path.suffix.lower()=='.json','SAVE_FAILED','文件名必须以.json结尾')
            if path.exists() and str(path)!=self.path and not data.get('overwrite'):
                raise LayoutError('FILE_EXISTS','同名文件已存在，是否覆盖？')
            receipt=save_project(e.project,path); self.saved=fingerprint(e.project); self.path=str(path)
            self.delivery.local_store.archive(path, 'map')
            return dict(**self.state(),receipt=receipt)
        elif route=='inspect': return inspect_selection(l,data['cells'])
        elif route=='connected': return dict(cells=connected(l,tuple(data['start']),data['channel']))
        elif route=='validate': return dict(issues=validate_layout(l)+zone_warnings(l))
        elif route=='export': return export_layout(e.project)
        elif route!='state': raise LayoutError('INVALID_COMMAND','未知接口')
        return self.state()

class Handler(BaseHTTPRequestHandler):
    def log_message(self,format,*args): pass

    def _valid_host(self) -> bool:
        return self.headers.get('Host') in (
            f'127.0.0.1:{self.server.server_port}',
            f'localhost:{self.server.server_port}',
        )

    def reply(self,status,body,kind='application/json; charset=utf-8'):
        started = getattr(self, '_req_started', None)
        if started is not None and (self.path.startswith('/api/') or status >= 400):
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            LOGGER.info('%s %s -> %d (%.1f ms)', self.command, self.path, status, elapsed_ms)
        if not isinstance(body,bytes): body=json.dumps(body,ensure_ascii=False,allow_nan=False).encode('utf-8')
        self.send_response(status); self.send_header('Content-Type',kind)
        self.send_header('Content-Length',str(len(body))); self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        try:
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            # Navigating away cancels outstanding reads. A second response cannot be sent.
            self.close_connection = True

    def redirect(self, location: str, status: int = 302):
        self.send_response(status)
        self.send_header('Location', location)
        self.send_header('Content-Length', '0')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        try:
            self.end_headers()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            self.close_connection = True

    @staticmethod
    def _legacy_workbench_redirect(raw_path: str) -> str | None:
        split = urlsplit(raw_path)
        path = split.path
        qs = parse_qs(split.query, keep_blank_values=True)
        if path == '/plant-viewer' and qs.get('embed', [''])[0] == '1':
            return None
        target_view: str | None = None
        defaults: dict[str, str] = {}
        if path == '/foundation':
            target_view = 'foundation-config'
        elif path == '/library':
            target_view = 'foundation-config'
            defaults['tab'] = 'library'
        elif path == '/parameters':
            target_view = 'foundation-config'
            defaults['tab'] = 'params'
        elif path == '/delivery-workbench':
            target_view = 'foundation-config'
            defaults['tab'] = 'params' if qs.get('domain', [''])[0] == 'logistics' else 'library'
        elif path in ('/production', '/daily-plan'):
            target_view = 'daily-ops'
        elif path == '/completion-review':
            incoming_tab = qs.get('tab', [''])[0]
            if incoming_tab == 'backlog':
                target_view = 'daily-ops'
            elif incoming_tab == 'progress':
                target_view = 'overview'
            else:
                target_view = 'review-calendar'
                defaults['tab'] = 'review'
        elif path == '/completion-calendar':
            target_view = 'review-calendar'
            defaults['tab'] = 'calendar'
        elif path in ('/logistics', '/plant-viewer'):
            target_view = 'transport-dispatch'
        if target_view is None:
            return None
        params: list[tuple[str, str]] = [('view', target_view)]
        for k, v in defaults.items():
            if k not in qs:
                params.append((k, v))
        for k, values in qs.items():
            if k == 'view':
                continue
            if path == '/completion-review' and k == 'tab' and target_view in ('daily-ops', 'overview'):
                continue
            for val in values:
                params.append((k, val))
        return '/?' + urlencode(params)

    def do_GET(self):
        self._req_started = time.perf_counter()
        if not self._valid_host():
            return self.reply(403,dict(error='仅允许本机访问'))
        redirect_to = self._legacy_workbench_redirect(self.path)
        if redirect_to is not None:
            return self.redirect(redirect_to, 302)
        path=self.path.split('?')[0]
        files={'/':('workbench/index.html','text/html; charset=utf-8'),
               '/map-editor':('index.html','text/html; charset=utf-8'),
               '/portal.css':('portal.css','text/css; charset=utf-8'),
               '/portal-common.js':('portal-common.js','text/javascript; charset=utf-8'),
               '/portal-nav.js':('portal-nav.js','text/javascript; charset=utf-8'),
               '/portal-home.js':('portal-home.js','text/javascript; charset=utf-8'),
               '/domain-page.js':('domain-page.js','text/javascript; charset=utf-8'),
               '/app.js':('app.js','text/javascript; charset=utf-8'),'/style.css':('style.css','text/css; charset=utf-8'),'/theme.css':('theme.css','text/css; charset=utf-8')}
        for name in ('library','parameters'):
            for suffix,kind in (('.js','text/javascript'),('.css','text/css')):
                files['/'+name+suffix]=(name+suffix,kind+'; charset=utf-8')
        files['/workflow.js']=('workflow.js','text/javascript; charset=utf-8')
        files.update({'/cad-workbench':('cad-workbench.html','text/html; charset=utf-8'),
                      '/cad-workbench.js':('cad-workbench.js','text/javascript; charset=utf-8'),
                      '/cad-simple.js':('cad-simple.js','text/javascript; charset=utf-8'),
            '/cad-layers.js':('cad-layers.js','text/javascript; charset=utf-8'),
            '/cad-output-repair.js':('cad-output-repair.js','text/javascript; charset=utf-8'),
                      '/cad-workbench.css':('cad-workbench.css','text/css; charset=utf-8')})
        files.update({'/grid-viewer':('grid-viewer.html','text/html; charset=utf-8'),'/grid-viewer.js':('grid-viewer.js','text/javascript; charset=utf-8'),'/grid-viewer.css':('grid-viewer.css','text/css; charset=utf-8')})
        files['/scene-editor']=('scene-editor.html','text/html; charset=utf-8')
        files.update({'/plan-viewer':('plan-viewer.html','text/html; charset=utf-8'),
                      '/plan-viewer.js':('plan-viewer.js','text/javascript; charset=utf-8'),
                      '/plan-viewer.css':('plan-viewer.css','text/css; charset=utf-8')})
        files.update({'/plant-viewer':('plant-viewer.html','text/html; charset=utf-8'),
                      '/plant-viewer.js':('plant-viewer.js','text/javascript; charset=utf-8'),
                      '/plant-viewer.css':('plant-viewer.css','text/css; charset=utf-8')})
        files.update({'/delivery-workbench':('delivery-workbench.html','text/html; charset=utf-8'),
                      '/delivery-workbench.js':('delivery-workbench.js','text/javascript; charset=utf-8'),
                      '/delivery-workbench.css':('delivery-workbench.css','text/css; charset=utf-8')})
        files.update({'/daily-plan':('daily-plan.html','text/html; charset=utf-8'),
                      '/daily-plan.js':('daily-plan.js','text/javascript; charset=utf-8'),
                      '/daily-plan.css':('daily-plan.css','text/css; charset=utf-8')})
        files.update({'/completion-review':('completion-review.html','text/html; charset=utf-8'),
                      '/completion-review.js':('completion-review.js','text/javascript; charset=utf-8'),
                      '/completion-review.css':('completion-review.css','text/css; charset=utf-8')})
        files['/production-extras.js']=('production-extras.js','text/javascript; charset=utf-8')
        files.update({'/vehicle-progress.js':('vehicle-progress.js','text/javascript; charset=utf-8'),
                      '/vehicle-progress.css':('vehicle-progress.css','text/css; charset=utf-8'),
                      '/completion-calendar':('completion-calendar.html','text/html; charset=utf-8'),
                      '/completion-calendar.js':('completion-calendar.js','text/javascript; charset=utf-8'),
                      '/completion-calendar.css':('completion-calendar.css','text/css; charset=utf-8')})
        workbench_views=('overview.js','daily-ops.js','review-calendar.js','daily-ops.css','team-card.css','team-card.js','daily-controls.css','review-calendar.css',
                         'dashboard.js','vehicle-archive.js','dashboard.css',
                         'transport-dispatch.js','dispatch-print.css',
                         'foundation-config.js','system-admin.js','foundation-config.css')
        files.update({'/workbench':('workbench/index.html','text/html; charset=utf-8'),
                      '/workbench/shell.css':('workbench/shell.css','text/css; charset=utf-8'),
                      '/workbench/api-client.js':('workbench/api-client.js','text/javascript; charset=utf-8'),
                      '/workbench/shell.js':('workbench/shell.js','text/javascript; charset=utf-8')})
        for wb_file in workbench_views:
            wb_kind='text/css; charset=utf-8' if wb_file.endswith('.css') else 'text/javascript; charset=utf-8'
            files['/workbench/views/'+wb_file]=('workbench/views/'+wb_file,wb_kind)
        if path=='/favicon.ico':
            return self.reply(204,b'')
        if path=='/c101-scene.json':
            return self.reply(200,(ROOT/'examples/solomon/r3-20261104-183926-964590/A_原始绘图场景.json').read_bytes())
        if path=='/api/drawing/capabilities':
            return self.reply(405,dict(issue=dict(code='METHOD_NOT_ALLOWED',
                message='POST /api/drawing/capabilities（需 X-Editor-Token）；本端点不支持 GET',
                severity='error', path='', object_ids=[], cells=[], details=dict(allowed=['POST']))))
        if path=='/api/capabilities':
            # 按 GPT 鉴权裁决：聚合端点只做 POST（需 token）；GET 明确 405，不悄悄开放。
            return self.reply(405,dict(issue=dict(code='METHOD_NOT_ALLOWED',
                message='POST /api/capabilities（需 X-Editor-Token）；本端点不支持 GET',
                severity='error', path='', object_ids=[], cells=[], details=dict(allowed=['POST']))))
        if path=='/api/portal/bootstrap':
            # 门户首屏只需要 token 与当天日期，绝不为了取 token 请求完整 /api/state，且不阻塞于求解锁。
            return self.reply(200,dict(WORKSPACE.portal.bootstrap(),token=TOKEN))
        if path=='/api/state':
            with MUTEX: return self.reply(200,dict(**WORKSPACE.state(),token=TOKEN))
        if path in ('/api/grid/capabilities','/api/grid/result','/api/grid/solution_set'):
            query=parse_qs(urlsplit(self.path).query)
            data={} if path.endswith('/capabilities') else {'run_id':query.get('run_id',[''])[0]}
            try:
                with MUTEX: return self.reply(200,WORKSPACE.dispatch(path.removeprefix('/api/'),data))
            except GridError as error:
                return self.reply(error.status,dict(issue=error.issue))
        if path in ('/api/benchmark/solver/capabilities','/api/benchmark/result'):
            query=parse_qs(urlsplit(self.path).query)
            data={'run_id':query.get('run_id',[''])[0]} if path.endswith('/result') else {}
            try:
                with MUTEX: return self.reply(200,WORKSPACE.dispatch(path.removeprefix('/api/'),data))
            except BenchmarkError as error:
                return self.reply(400,dict(issue=dict(code='INVALID_BENCHMARK',message=str(error))))
        if path in ('/api/delivery/presets','/api/delivery/snapshot','/api/delivery/snapshots'):
            query=parse_qs(urlsplit(self.path).query)
            data={'snapshot_id':query.get('snapshot_id',[''])[0]} if path.endswith('/snapshot') else {}
            try:
                with MUTEX:
                    res=WORKSPACE.dispatch(path.removeprefix('/api/'),data)
                    return self.reply(200,dict(**res,token=TOKEN))
            except DeliveryApiError as error:
                return self.reply(error.status,dict(issue=error.issue))
            except DataError as error:
                return self.reply(error.status,dict(issue=error.issue))
            except (MappingError,OverlayError,PlantProblemError) as error:
                return self.reply(400,dict(issue=dict(code=getattr(error,'code','INVALID_DELIVERY'),
                                                  message=str(error))))
        if path in ('/api/plant/capabilities','/api/plant/cases','/api/plant/result','/api/plant/maps','/api/plant/solve_status'):
            query=parse_qs(urlsplit(self.path).query)
            data={'run_id':query.get('run_id',[''])[0]} if path.endswith('/result') else {}
            try:
                res=WORKSPACE.dispatch(path.removeprefix('/api/'),data)
                return self.reply(200,dict(**res,token=TOKEN))
            except PlantProblemError as error:
                return self.reply(400,dict(issue=dict(code=error.code,message=str(error))))
        if path in ('/api/business/state','/api/business/solver/capabilities'):
            with MUTEX:
                result=WORKSPACE.dispatch(path.removeprefix('/api/'),{})
                return self.reply(200,dict(**result,token=TOKEN))
        if path not in files: return self.reply(404,dict(error='不存在'))
        file,kind=files[path]
        if not (ROOT/'ui'/file).is_file():
            if file.startswith('workbench/views/'):
                return self.reply(200,b'/* workbench view module pending */\n',kind)
            return self.reply(404,dict(error='页面尚未集成'))
        self.reply(200,(ROOT/'ui'/file).read_bytes(),kind)

    def do_POST(self):
        self._req_started = time.perf_counter()
        if not self._valid_host():
            return self.reply(403,dict(error='仅允许本机访问'))
        if self.headers.get('X-Editor-Token')!=TOKEN: return self.reply(403,dict(code='SESSION_EXPIRED', error='无效的本机会话'))
        try:
            size=int(self.headers.get('Content-Length','0'))
            limit=160_000_000 if self.path in ('/api/cad-workbench/load','/api/open','/api/replace-drawing-overlay','/api/command') else 50_000_000
            require(0<size<=limit,'INVALID_SCHEMA','请求过大或为空')
            data=json.loads(self.rfile.read(size).decode('utf-8-sig'),parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
            route=self.path.split('?')[0].removeprefix('/api/')
            if route in LOCK_FREE_POST_ROUTES:
                result=WORKSPACE.dispatch(route,data)
            else:
                with MUTEX:
                    result=WORKSPACE.dispatch(route,data)
            self.reply(200,result)
        except GridError as e: self.reply(e.status,dict(issue=e.issue))
        except SolverFailure as e:
            # 求解侧失败明确的码与状态：执行失败/坏输出都是 500，不冒充坏输入 400。
            LOGGER.error('SolverFailure on %s: %s (%s)', self.path, e, e.details)
            self.reply(e.status, dict(issue=dict(code=e.code, message=str(e), severity='error',
                                                path='', object_ids=[], cells=[], details=e.details)))
        except ProjectionError as e: self.reply(e.status,dict(issue=e.issue))
        except DeliveryApiError as e: self.reply(e.status,dict(issue=e.issue))
        except DataError as e: self.reply(e.status,dict(issue=e.issue))
        except MapOverlayError as e: self.reply(e.status,dict(issue=dict(code=e.code,message=e.message,details=e.details)))
        except MappingError as e: self.reply(400,dict(issue=dict(code=e.code,message=str(e))))
        except OverlayError as e: self.reply(400,dict(issue=dict(code=e.code,message=str(e))))
        except ScenarioError as e: self.reply(e.status,dict(issue=e.issue))
        except PlantProblemError as e:
            status_code = 409 if e.code == 'SOLVE_CANCELLED' else 400
            self.reply(status_code,dict(issue=dict(code=e.code,message=str(e),details=e.details)))
        except BenchmarkError as e: self.reply(400,dict(issue=dict(code='INVALID_BENCHMARK',message=str(e))))
        except LayoutError as e: self.reply(400,dict(issue=e.issue))
        except (KeyError,TypeError,ValueError,UnicodeError,RecursionError) as e:
            LOGGER.warning('Schema/value error on %s %s: %s: %s', self.command, self.path, type(e).__name__, e)
            self.reply(400,dict(issue=dict(code='INVALID_SCHEMA',message='请求格式不正确')))
        except Exception as e:
            LOGGER.exception('Unhandled internal error on %s %s', self.command, self.path)
            self.reply(500,dict(issue=dict(code='INTERNAL_ERROR',message=f'操作未完成：{type(e).__name__}')))

# Chrome/Edge 会把一批端口列为「不安全端口」直接拒绝导航（如 5060 SIP、6000 X11、
# 6665-6669 IRC）。用 --port 0 自动取端口时可能撞上，导致浏览器验收假失败。
CHROME_UNSAFE_PORTS = frozenset(
    [1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69, 77, 79, 87, 95, 101,
     102, 103, 104, 109, 110, 111, 113, 115, 117, 119, 123, 135, 137, 138, 139, 143, 161, 179,
     389, 427, 465, 512, 513, 514, 515, 526, 530, 531, 532, 540, 548, 554, 556, 563, 587, 601,
     636, 989, 990, 993, 995, 1719, 1720, 1723, 2049, 3659, 4045, 5060, 5061, 6000, 6566, 6665,
     6666, 6667, 6668, 6669, 6697, 10080]
)


def bind_server(handler, port):
    """绑定监听端口；指定 0 时跳过浏览器会拒绝的不安全端口，避免验收假失败。"""
    if port:
        return ThreadingHTTPServer(('127.0.0.1', port), handler)
    last = None
    for _ in range(20):
        candidate = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        if candidate.server_port not in CHROME_UNSAFE_PORTS:
            return candidate
        last = candidate
        candidate.server_close()
    if last is not None:
        return last
    raise OSError('无法取得可用监听端口')


def _service_meta_path(base: Path) -> Path:
    return base / '.service.json'


def _write_service_meta(base: Path, port: int, url: str) -> None:
    payload = {
        'pid': os.getpid(),
        'port': int(port),
        'url': url,
        'data_dir': str(base.resolve()),
        'started_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
    }
    try:
        _service_meta_path(base).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    except OSError:
        pass


def _remove_service_meta(base: Path) -> None:
    meta_path = _service_meta_path(base)
    try:
        if not meta_path.exists():
            return
        data = json.loads(meta_path.read_text(encoding='utf-8'))
        if data.get('pid') == os.getpid():
            meta_path.unlink(missing_ok=True)
    except Exception:
        pass


def _probe_service_url(url: str, timeout: float = 1.5) -> bool:
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f'{url.rstrip("/")}/api/portal/bootstrap', timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode('utf-8', errors='replace'))
            return isinstance(data, dict) and bool(data.get('token'))
    except Exception:
        return False


def _discover_legacy_ports(isolated: bool = False) -> list[int]:
    if isolated:
        return []
    ports: list[int] = []
    if os.name == 'nt':
        import re
        import subprocess
        try:
            ps_cmd = (
                "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
                "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" "
                "| ForEach-Object { $_.CommandLine }"
            )
            proc = subprocess.run(
                ['powershell', '-NoProfile', '-Command', ps_cmd],
                capture_output=True,
                timeout=3,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
            stdout_text = (proc.stdout or b'').decode('utf-8', errors='replace')
            for line in stdout_text.splitlines():
                if 'app.py' not in line or '--isolated-test' in line:
                    continue
                m = re.search(r'--port(?:=|\s+)(\d+)', line)
                p = int(m.group(1)) if m else 8765
                if 1 <= p <= 65535 and p not in ports:
                    ports.append(p)
        except Exception:
            pass
    if 8765 not in ports:
        ports.append(8765)
    return ports


def _discover_running_service(base: Path, isolated: bool = False) -> str | None:
    meta_path = _service_meta_path(base)
    if meta_path.exists():
        try:
            data = json.loads(meta_path.read_text(encoding='utf-8'))
            url = str(data.get('url') or '').strip()
            if url and _probe_service_url(url):
                return url
        except Exception:
            pass
    for port in _discover_legacy_ports(isolated=isolated):
        candidate = f'http://127.0.0.1:{port}'
        if _probe_service_url(candidate):
            return candidate
    return None


def _open_browser_url(url: str) -> bool:
    if os.name == 'nt' and hasattr(os, 'startfile'):
        try:
            os.startfile(url)
            return True
        except OSError:
            pass
    try:
        return bool(webbrowser.open(url))
    except Exception:
        return False


def _bind_preferred_server(handler, requested_port):
    if requested_port is not None:
        return bind_server(handler, requested_port)
    last_err = None
    for port in range(8765, 8786):
        if port in CHROME_UNSAFE_PORTS:
            continue
        try:
            return bind_server(handler, port)
        except OSError as err:
            last_err = err
    raise last_err or OSError('无法取得可用监听端口')


WORKSPACE = None


def main():
    global WORKSPACE
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=None,help='监听端口（默认优先 8765，若被占用则顺延）')
    parser.add_argument('--no-browser',action='store_true')
    parser.add_argument('--data-dir', help='本机可写数据目录（默认工具目录/data）')
    parser.add_argument('--isolated-test', action='store_true')
    args=parser.parse_args()
    if args.data_dir and not (os.environ.get('LOGISTICS_TEST_DATA_ROOT') or args.isolated_test):
        parser.error('正常启动统一使用 data；测试请明确指定 --isolated-test')
    if args.isolated_test:
        if not args.data_dir or Path(args.data_dir).resolve()==(ROOT/'data').resolve():
            parser.error('测试必须指定独立目录')
        os.environ.pop('LOGISTICS_TEST_DATA_ROOT', None)
        os.environ['LOGISTICS_DATA_DIR']=str(Path(args.data_dir).resolve())
    else:
        os.environ.pop('LOGISTICS_DATA_DIR',None)
    _init_app_logger(ROOT)
    from persistence.local_store import data_directory
    base=data_directory(ROOT)
    base.mkdir(parents=True,exist_ok=True)
    instance_lock=None
    if os.name=='nt':
        import msvcrt
        instance_lock=(base/'.service.lock').open('a+b')
        try:
            msvcrt.locking(instance_lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            instance_lock.close()
            existing_url=_discover_running_service(base, isolated=bool(args.isolated_test))
            if existing_url:
                print(f'检测到当前数据目录已有服务运行：{existing_url}\n业务目录：{base}',flush=True)
                if not args.no_browser:
                    print('正在使用已有服务打开页面...',flush=True)
                    _open_browser_url(existing_url)
                return
            parser.error('该数据库已经有服务运行，但未能探测到可用页面地址；请先关闭旧服务进程后重试')
    WORKSPACE=Workspace()
    import persistence.run_repo as run_store
    run_store.recover(WORKSPACE.delivery.local_store)
    # 启动时清理一次过期的求解诊断（带保护边界、失败不影响服务启动）。
    try: cleanup_solver_runs(base if getattr(sys, 'frozen', False) else ROOT)
    except Exception as error: print(f'求解诊断清理失败（不影响启动）：{error}',flush=True)
    try: server=_bind_preferred_server(Handler,args.port)
    except OSError:
        if instance_lock is not None:
            instance_lock.close()
        target_port=args.port if args.port is not None else 8765
        print(f'端口{target_port}已被占用。若工具已启动请打开 http://127.0.0.1:{target_port} ，否则使用 --port 8766。',flush=True); raise SystemExit(1)
    url=f'http://127.0.0.1:{server.server_port}'
    _write_service_meta(base, server.server_port, url)
    print(f'场地绘制工具：{url}\n业务数据库：{WORKSPACE.delivery.local_store.path}\n关闭此窗口将停止服务；请先保存。',flush=True)
    if not args.no_browser: _open_browser_url(url)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally:
        server.server_close()
        _remove_service_meta(base)
        if instance_lock is not None:
            instance_lock.close()


if __name__=='__main__':
    main()
