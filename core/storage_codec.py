"""UTF-8/BOM input and atomic local writes."""
import json
import os
import tempfile
from pathlib import Path
from copy import deepcopy
from core.domain_model import VERSION, LayoutError, require, validate_layout

def load_project(content):
    try:
        if isinstance(content,bytes): content=content.decode('utf-8-sig')
        p=json.loads(content.lstrip('\ufeff'),parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
        require(isinstance(p,dict),'INVALID_SCHEMA','项目必须是JSON对象')
        require(p.get('schema_version')==VERSION,'UNSUPPORTED_VERSION','不支持的协议版本；当前仅支持0.2.0')
        require(all(isinstance(p.get(k),str) and bool(p[k].strip()) for k in ('project_id','name')),'INVALID_SCHEMA','项目id或名称缺失')
        issues=validate_layout(p.get('layout'))
        if issues: raise LayoutError(issues[0]['code'],issues[0]['message'],issues[0]['cells'])
        return p
    except LayoutError: raise
    except (ValueError,TypeError,UnicodeError) as e:
        raise LayoutError('INVALID_SCHEMA','不是有效的UTF-8 JSON文件') from e

def encode(project):
    return json.dumps(project,ensure_ascii=False,indent=2,allow_nan=False)+'\n'

def fingerprint(project):
    p=deepcopy(project); p['layout'].pop('revision',None); p.pop('editor_state',None)
    # Object order and monotone revision are not unsaved content.
    for k in ('zones','annotations','terrain_types'): p['layout'][k].sort(key=lambda x:x['id'])
    return json.dumps(p,ensure_ascii=False,sort_keys=True,allow_nan=False)

def save_project(project,path):
    load_project(encode(project))
    path=Path(path); temp=None
    try:
        path.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=path.parent,delete=False,suffix='.tmp') as f:
            temp=f.name; f.write(encode(project)); f.flush(); os.fsync(f.fileno())
        os.replace(temp,path)
        return dict(path=str(path.resolve()),bytes=path.stat().st_size)
    except OSError as e:
        raise LayoutError('SAVE_FAILED',f'保存失败，上次文件保留：{e}') from e
    finally:
        if temp and Path(temp).exists(): Path(temp).unlink()

def export_layout(project):
    return dict(schema_version=VERSION,layout=deepcopy(project['layout']))
