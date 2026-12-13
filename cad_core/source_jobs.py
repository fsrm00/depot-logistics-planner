"""DWG/DXF upload jobs feeding the retained CAD middle layer."""
import base64
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import threading
from uuid import uuid4

from core.domain_model import LayoutError, require


def engine_path():
    candidates = [Path(os.environ['WAREHOUSE_CAD_ENGINE'])] if os.environ.get('WAREHOUSE_CAD_ENGINE') else []
    which_hit = shutil.which('accoreconsole.exe')
    if which_hit:
        candidates.append(Path(which_hit))
    for drive in ('C:/Program Files/Autodesk', 'D:/Program Files/Autodesk'):
        base_dir = Path(drive)
        if base_dir.is_dir():
            candidates.extend(sorted(base_dir.glob('AutoCAD */accoreconsole.exe'), reverse=True))
    return next((p for p in candidates if p.is_file()), None)


def recipes(source_hash, root=None):
    root_dir = Path(root).resolve() if root else Path(__file__).resolve().parents[1]
    search_bases = []
    if os.environ.get('WAREHOUSE_CAD_RECIPES_DIR'):
        search_bases.append(Path(os.environ['WAREHOUSE_CAD_RECIPES_DIR']))
    search_bases.append(root_dir / 'runtime' / 'cad-recipes')
    search_bases.append(root_dir / 'checks' / 'cad-middle-20261109')
    for base in search_bases:
        if not base.is_dir():
            continue
        for folder, inventory, mapping in [
            ('示范车间语义归并-094257', '带平面实体清单.json', '带平面映射规则.json'),
            ('dwg-roundtrip', '真实DWG清单.json', '真实DWG映射规则.json'),
        ]:
            a, b = base / folder / inventory, base / folder / mapping
            if not a.is_file() or not b.is_file():
                continue
            document = json.loads(a.read_text(encoding='utf-8-sig'))
            if document['source']['sha256'] == source_hash:
                return dict(inventory=document, mapping=json.loads(b.read_text(encoding='utf-8-sig')),
                            inventory_path=str(a), mapping_path=str(b), mapping_sha256=hashlib.sha256(b.read_bytes()).hexdigest())
    return None


class SourceJobs:
    def __init__(self, root):
        self.root = Path(root)
        self.job = None
        self.lock = threading.Lock()
        self.cancel_event=threading.Event()
        self.picker=None

    def info(self):
        engine = engine_path()
        return dict(dwg_available=engine is not None, dxf_available=True,
                    local_path_input=True, input_contract='dwg-path-v1',
                    native_picker=True,
                    engine=str(engine) if engine else None,
                    note='DWG 在独立副本上转为 DXF，随后进入原有中间处理层；每个提取阶段限时 60 秒。')

    def start(self, data, state):
        with self.lock:
            require(self.job is None or self.job['status'] not in ('queued','running'),
                    'CAD_SOURCE_BUSY', '上一份图纸仍在提取，请等待结果')
        source_path=data.get('source_path')
        if source_path:
            require(isinstance(source_path,str),'CAD_SOURCE_PATH','请填写本机图纸完整路径')
            source_path=source_path.strip().strip('\ufeff').strip('"')
            path=Path(source_path)
            require(path.is_absolute() and not source_path.startswith(('\\\\','//')),
                    'CAD_SOURCE_PATH','请使用本机磁盘的完整路径，例如 D:\\图纸\\车间.dwg')
            require(path.suffix.lower() in ('.dwg','.dxf'),'CAD_SOURCE_FILE','路径须指向 DWG 或 DXF 文件')
            try:
                require(path.is_file(),'CAD_SOURCE_NOT_FOUND','找不到该图纸，请检查完整路径及文件名')
                require(0<path.stat().st_size<=30_000_000,'CAD_SOURCE_SIZE','图纸须为 30 MB 以内的非空文件')
                with path.open('rb') as original:
                    raw=original.read(30_000_001)
            except OSError as error:
                raise LayoutError('CAD_SOURCE_READ_FAILED','无法读取该图纸，请检查路径、磁盘及权限') from error
            name=path.name
        else:
            name=data.get('name')
            raw=base64.b64decode(data['content_b64'],validate=True)
        require(isinstance(name,str) and name and '/' not in name and '\\' not in name and
                Path(name).suffix.lower() in ('.dwg','.dxf'), 'CAD_SOURCE_FILE', '请选择 DWG 或 DXF 文件')
        require(0 < len(raw) <= 30_000_000, 'CAD_SOURCE_SIZE', '图纸须为 30 MB 以内的非空文件')
        engine = engine_path()
        if name.lower().endswith('.dwg'):
            require(raw.startswith(b'AC10'), 'CAD_SOURCE_FILE', '文件不是受支持的 DWG 数据')
            require(engine is not None, 'CAD_ENGINE_MISSING', '未找到 AutoCAD Core Console，请配置 WAREHOUSE_CAD_ENGINE 或使用 DXF')
        identifier = uuid4().hex
        self.cancel_event=threading.Event()
        work = self.root/'runtime/cad_sources'/identifier
        work.mkdir(parents=True)
        source = work/name
        source.write_bytes(raw)
        source_hash = hashlib.sha256(raw).hexdigest()
        recipe = recipes(source_hash, self.root) if data.get('reuse_recipe') is True else None
        with self.lock:
            self.job = dict(id=identifier, status='queued', phase='文件已接收，准备提取',
                            source_name=name, source_sha256=source_hash, evidence_path=str(work),
                            initial_id=state.get('id') if state else None, initial_revision=state.get('revision') if state else None,
                            recipe_name=recipe['mapping']['name'] if recipe else None)
        threading.Thread(target=self._work,args=(identifier,source,work,engine,recipe),daemon=True).start()
        return self.status(dict(job_id=identifier))

    def update(self, identifier, **values):
        with self.lock:
            if self.job['id']==identifier:
                self.job.update(values)

    def _work(self, identifier, source, work, engine, recipe):
        from core.process_runner import run_recorded, project_python
        try:
            self.update(identifier,status='running',phase='正在 CAD 副本中导出 DXF' if source.suffix.lower()=='.dwg' else '正在读取 DXF')
            dxf=source
            if source.suffix.lower()=='.dwg':
                run=work/'cad'
                run.mkdir()
                drawing=run/'input.dwg'
                shutil.copyfile(source,drawing)
                script=run/'export.scr'
                shutil.copyfile(self.root/'skills/warehouse-map-import/scripts/export_dxf.scr',script)
                receipt=run_recorded('dwg_export',[str(engine),'/i',str(drawing),'/s',str(script)],60,directory=work,cancel_event=self.cancel_event)
                log_raw=Path(receipt['log']).read_bytes()
                encoding='utf-16' if log_raw.startswith((b'\xff\xfe',b'\xfe\xff')) else 'utf-16-le' if b'\x00' in log_raw[:500] else 'utf-8-sig'
                (work/'CAD导出日志-UTF8.txt').write_text(log_raw.decode(encoding,errors='replace'),encoding='utf-8')
                if receipt.get('cancelled') or self.cancel_event.is_set():
                    self.update(identifier,status='cancelled',phase='已取消读取，原项目保持不变')
                    return
                if receipt['timed_out']:
                    self.update(identifier,status='timed_out',phase='DWG 导出超时，已保留日志',error='CAD_SOURCE_TIMEOUT')
                    return
                dxf=run/'cad-export.dxf'
                if receipt['exit_code']!=0 or not dxf.is_file():
                    self.update(identifier,status='failed',phase='CAD 未能完成 DXF 导出，请检查授权及日志',error='CAD_EXPORT_FAILED')
                    return
            self.update(identifier,phase='正在提取实体与图层；匹配历史处理范围' if recipe else '正在提取全部模型空间图层与实体')
            config=work/'extract-config.json'
            config.write_text(json.dumps(recipe['inventory']['capture'] if recipe else {},ensure_ascii=False),encoding='utf-8')
            output=work/'实体清单.json'
            receipt=run_recorded('dwg_inventory',[str(project_python()),'-X','utf8','-u',
                str(self.root/'tools/cad_source_extract.py'),'--source',str(source),'--dxf',str(dxf),
                '--config',str(config),'--output',str(output)],60,directory=work,cancel_event=self.cancel_event)
            if receipt.get('cancelled') or self.cancel_event.is_set():
                self.update(identifier,status='cancelled',phase='已取消读取，原项目保持不变')
                return
            if receipt['timed_out']:
                self.update(identifier,status='timed_out',phase='实体提取超时，已保留日志',error='CAD_SOURCE_TIMEOUT')
                return
            require(receipt['exit_code']==0 and output.is_file(),'CAD_EXTRACT_FAILED','实体提取未完成，请查看本次日志')
            require(hashlib.sha256(source.read_bytes()).hexdigest()==self.job['source_sha256'],
                    'CAD_SOURCE_CHANGED','上传原件发生变化，停止导入')
            inventory=json.loads(output.read_text(encoding='utf-8-sig'))
            if recipe:
                mapping=deepcopy(recipe['mapping'])
                mapping['inventory_sha256']=hashlib.sha256(output.read_bytes()).hexdigest()
                mapping['source_recipe']=dict(mapping_sha256=recipe['mapping_sha256'],source_sha256=inventory['source']['sha256'])
            else:
                mapping=self.initial_mapping(inventory,hashlib.sha256(output.read_bytes()).hexdigest())
            mapping_path=work/'映射规则.json'
            mapping_path.write_text(json.dumps(mapping,ensure_ascii=False,indent=2),encoding='utf-8')
            self.update(identifier,status='ready',phase='图纸提取完成，可以进入中间处理',
                entity_count=len(inventory['entities']),layer_count=len(inventory['layers']),
                scope_note='已按同一DWG哈希复用历史范围和规则；范围外内容仍待核' if recipe else '新图全部实体进入待核，比例与用途需确认',
                inventory_path=str(output),mapping_path=str(mapping_path))
        except Exception as error:
            issue=getattr(error,'issue',{})
            self.update(identifier,status='failed',phase=issue.get('message',str(error)),error=issue.get('code','CAD_SOURCE_FAILED'))

    @staticmethod
    def initial_mapping(inventory, inventory_hash):
        units=inventory['capture'].get('insunits_raw')
        scale={1:.0254,2:.3048,4:.001,5:.01,6:1,7:1000}.get(units,1)
        points=[]
        for entity in inventory['entities']:
            geometry=entity.get('geometry') or {}
            if geometry.get('type')=='point':
                points.append(geometry['at'])
            elif geometry.get('type')=='paths':
                points.extend(p for path in geometry['paths'] for p in path)
            else:
                points.extend(geometry.get('points',[]))
        left=min((p[0] for p in points),default=0)
        top=max((p[1] for p in points),default=1)
        width=max((p[0] for p in points),default=left+1)-left
        height=top-min((p[1] for p in points),default=top-1)
        return dict(version='0.1',name=Path(inventory['source']['file_name']).stem,inventory_sha256=inventory_hash,
                    grid=dict(origin_wcs=[left,top],columns=min(500,max(1,math.ceil(width*scale))),
                              rows=min(500,max(1,math.ceil(height*scale))),meters_per_unit=scale,basis='',
                              independent_check=dict(source_ref='',drawing_units=0,expected_m=0,tolerance_m=.01)),rules=[])

    def status(self,data):
        with self.lock:
            require(self.job is not None and self.job['id']==data.get('job_id'),'CAD_SOURCE_JOB_MISSING','图纸提取任务不存在')
            return deepcopy(self.job)

    def cancel(self,data):
        value=self.status(data)
        if value['status'] in ('queued','running','ready'):
            self.cancel_event.set()
            self.update(value['id'],phase='正在取消读取，保留原项目')
            if value['status']=='ready':
                self.update(value['id'],status='cancelled',phase='已取消读取，原项目保持不变')
        return self.status(data)

    def file_info(self,data):
        raw_path=data.get('source_path','')
        require(isinstance(raw_path,str),'CAD_SOURCE_PATH','请选择本机图纸')
        path=Path(raw_path.strip().strip('"'))
        require(path.is_absolute() and path.is_file() and path.suffix.lower() in ('.dwg','.dxf'),
                'CAD_SOURCE_NOT_FOUND','未找到可读取的 DWG / DXF 图纸')
        require(0<path.stat().st_size<=30_000_000,'CAD_SOURCE_SIZE','图纸须为 30 MB 以内的非空文件')
        digest=hashlib.sha256(path.read_bytes()).hexdigest()
        recipe=recipes(digest, self.root)
        return dict(path=str(path),name=path.name,size=path.stat().st_size,sha256=digest,
                    historical_scope=recipe['mapping']['name'] if recipe else None,
                    note='识别到同一图纸的历史处理范围；读取后重新核对。' if recipe else '新图纸：读取后确认范围、比例与用途。')

    def picker_start(self,data):
        with self.lock:
            require(self.picker is None or self.picker['status']!='waiting','CAD_DIALOG_BUSY','文件选择窗口已经打开')
            identifier=uuid4().hex
            self.picker=dict(id=identifier,status='waiting',message='请在系统窗口中选择图纸；取消将保留当前项目。')
        threading.Thread(target=self._pick,args=(identifier,),daemon=True).start()
        return deepcopy(self.picker)

    def _pick(self,identifier):
        from core.process_runner import run_recorded,project_python
        work=self.root/'runtime/cad_dialogs'/identifier
        work.mkdir(parents=True)
        output=work/'选择结果.json'
        try:
            receipt=run_recorded('choose_drawing',[str(project_python()),'-X','utf8','-u',
                str(self.root/'tools/cad_choose_file.py'),'--output',str(output)],180,directory=work)
            if receipt['timed_out']:
                result=dict(status='unavailable',message='文件选择窗口超时，请重试或展开备用选图方式。')
            elif receipt['exit_code']!=0 or not output.is_file():
                result=dict(status='unavailable',message='无法打开本机文件窗口，请使用备用选图方式。')
            else:
                result=json.loads(output.read_text(encoding='utf-8-sig'))
                if result['status']=='selected':
                    result['file']=self.file_info(dict(source_path=result['path']))
            with self.lock:
                self.picker.update(result)
        except Exception as error:
            with self.lock:
                self.picker.update(status='unavailable',message=str(error))

    def picker_status(self,data):
        with self.lock:
            require(self.picker is not None and self.picker['id']==data.get('picker_id'),'CAD_DIALOG_MISSING','文件窗口状态已改变，请重新选择')
            return deepcopy(self.picker)
