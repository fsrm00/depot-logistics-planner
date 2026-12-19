"""原生地图库：正文按内容哈希去重存放，版本索引单独保存。

设计约束（与主控 SQLite 正文实现对接）：
- 正文：`store.put_document("native_maps", 哈希, project)`，键就是项目内容哈希；
  同内容重复保存只占一份，不复制 DWG，也不裁剪可编辑地形、分区与标注。
- 索引：`native_map_index` 命名空间内按 `project_id` 存一个小索引（版本表），
  条目仅含 id/name/version/path/saved_at；列表接口对外只暴露前四项。
- 版本：同一 project_id 下内容变化才 +1；内容完全相同的再次保存返回原版本。
- 正文缺失或校验失败时由 LocalStore 抛 DataError，本模块不吞掉，避免把坏档
  当成"新版本"继续写索引。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from core.domain_model import require

NATIVE_NAMESPACE = 'native_maps'
INDEX_NAMESPACE = 'native_map_index'
PATH_PREFIX = 'dbmap:'


def _now():
    return datetime.now(timezone.utc).isoformat()


def _canonical(project):
    return json.dumps(project, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def _content_id(project):
    return hashlib.sha256(_canonical(project)).hexdigest()


def _project_id(project):
    pid = project.get('project_id') if isinstance(project, dict) else None
    pid = str(pid).strip() if pid is not None else ''
    require(bool(pid), 'INVALID_PROJECT', '原生图纸缺少 project_id，无法按项目保存版本')
    return pid


def _project_name(project):
    name = project.get('name')
    if not isinstance(name, str) or not name.strip():
        layout = project.get('layout') if isinstance(project, dict) else None
        name = (layout or {}).get('name') if isinstance(layout, dict) else None
    return (str(name).strip() if isinstance(name, str) and name.strip() else '未命名图纸')[:120]


def _public(entry):
    return dict(id=entry['id'], name=entry['name'],
                version=int(entry['version']), path=entry['path'], created_at=entry.get('saved_at',''))


def _index_versions(store, project_id, con=None):
    """读取一个项目的版本表；没有索引时返回空表，坏档继续抛错。"""
    try:
        index = (store.get_document(INDEX_NAMESPACE, project_id)
                 if con is None else store.get_document_in_tx(con, INDEX_NAMESPACE, project_id))
    except KeyError:
        return []
    versions = index.get('versions') if isinstance(index, dict) else index
    return [dict(item) for item in (versions or [])
            if isinstance(item, dict) and item.get('id')]


def save_map(store, project):
    """把原生项目存入地图库，返回 {id,name,version,path}。

    - id 为项目内容哈希；同内容重复保存不新增版本、不覆盖他人版本。
    - version 在同一 project_id 内单调递增，失败不写索引。
    """
    require(isinstance(project, dict), 'INVALID_PROJECT', '原生图纸必须是项目字典')
    project_id = _project_id(project)
    digest = _content_id(project)
    name = _project_name(project)

    # 在同一写事务内原子写入正文与索引，内容未变时仅返回既有版本。
    with store.write() as con:
        store.put_document_in_tx(con, NATIVE_NAMESPACE, digest, project)
        versions = _index_versions(store, project_id, con=con)
        existing = next((item for item in versions if item['id'] == digest), None)
        if existing is not None:
            return _public(existing)

        entry = dict(id=digest, name=name, version=max(
            [int(item.get('version') or 0) for item in versions] or [0]) + 1,
            path=PATH_PREFIX + digest, saved_at=_now())
        versions.append(entry)
        store.put_document_in_tx(con, INDEX_NAMESPACE, project_id, dict(
            project_id=project_id, updated_at=entry['saved_at'], versions=versions))
        return _public(entry)


def list_maps(store):
    """列出全部项目的全部版本，最新保存的在前，每项与 save_map 返回同形。"""
    entries = []
    for project_id in store.document_keys(INDEX_NAMESPACE):
        entries.extend(_index_versions(store, str(project_id)))
    entries.sort(key=lambda item: (str(item.get('saved_at') or ''),
                                   int(item.get('version') or 0)), reverse=True)
    return [_public(item) for item in entries]


def open_map(store, map_id):
    """按 id 取回原生 project 字典（完整可编辑地形，未嵌入 DWG）。"""
    require(isinstance(map_id, str) and bool(map_id.strip()),
            'INVALID_MAP_ID', '缺少地图库版本 id')
    project = store.get_document(NATIVE_NAMESPACE, map_id.strip())
    require(isinstance(project, dict), 'INVALID_MAP', '地图库正文不是原生项目字典')
    return project


def rename_map(store, map_id, new_name):
    """调整地图库中指定版本的名称（保持 id 不变，避免破坏既有参数模板绑定）。"""
    mid = str(map_id or '').strip()
    clean = str(new_name or '').strip()
    require(bool(mid), 'INVALID_MAP_ID', '缺少地图库版本 id')
    require(bool(clean) and len(clean) <= 120, 'INVALID_MAP_NAME', '地图名称须为 1～120 个字符')
    updated_entry = None
    with store.write() as con:
        for project_id in store.document_keys(INDEX_NAMESPACE):
            versions = _index_versions(store, str(project_id), con=con)
            changed = False
            for item in versions:
                if item.get('id') == mid:
                    item['name'] = clean
                    updated_entry = dict(item)
                    changed = True
            if changed:
                store.put_document_in_tx(con, INDEX_NAMESPACE, str(project_id), dict(
                    project_id=str(project_id), updated_at=_now(), versions=versions))
        require(updated_entry is not None, 'MAP_NOT_FOUND', '地图库版本不存在')
        if store.has_document_in_tx(con, NATIVE_NAMESPACE, mid):
            project = dict(store.get_document_in_tx(con, NATIVE_NAMESPACE, mid))
            project['name'] = clean
            if isinstance(project.get('layout'), dict):
                project['layout'] = dict(project['layout'], name=clean)
            store.put_document_in_tx(con, NATIVE_NAMESPACE, mid, project)
    store.clear_cache()
    return _public(updated_entry)


def delete_map(store, map_id, *, force=False):
    """删除地图库中指定版本；若被未归档参数模板引用且未强制删除则提示引用关系。"""
    mid = str(map_id or '').strip()
    require(bool(mid), 'INVALID_MAP_ID', '缺少地图库版本 id')
    target_path = PATH_PREFIX + mid
    if not force:
        refs = []
        for k in store.document_keys('parameters'):
            p = store.get_document('parameters', k)
            if p.get('archived'):
                continue
            mpath = ((p.get('overlay_params') or {}).get('map_binding') or {}).get('map_path')
            if mpath == target_path:
                refs.append(str(p.get('name') or k[:8]))
        require(not refs, 'MAP_IN_USE',
                '该地图正被参数模板引用：' + '、'.join(refs[:5]) + '；请先调整对应模板的绑定地图后再删')
    removed = False
    still_indexed = False
    with store.write() as con:
        for project_id in list(store.document_keys(INDEX_NAMESPACE)):
            versions = _index_versions(store, str(project_id), con=con)
            kept = [item for item in versions if item.get('id') != mid]
            if len(kept) != len(versions):
                removed = True
                if kept:
                    store.put_document_in_tx(con, INDEX_NAMESPACE, str(project_id), dict(
                        project_id=str(project_id), updated_at=_now(), versions=kept))
                else:
                    store.delete_document_in_tx(con, INDEX_NAMESPACE, str(project_id))
            if any(item.get('id') == mid for item in kept):
                still_indexed = True
        require(removed, 'MAP_NOT_FOUND', '地图库版本不存在')
        if not still_indexed:
            store.delete_document_in_tx(con, NATIVE_NAMESPACE, mid)
    store.clear_cache()
    return dict(deleted=True, id=mid)
