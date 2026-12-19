"""HTTP route dispatcher for /api/library/*."""
import base64

from persistence.local_store import require
from persistence.workbook_repo import bindings, sources
from services.daily_planning_service import DailyPlanningWorkspace
from services.library_service import (
    bind,
    delete_binding,
    delete_workbook,
    list_library,
    rename_batch,
    rename_workbook,
    restore_batch,
    upload,
)


def dispatch(owner, route, data):
    store = owner.local_store
    if route == 'list':
        return list_library(store)
    if route == 'upload':
        return upload(store, data['kind'], data['name'], base64.b64decode(data['content'], validate=True))
    if route == 'rename':
        return rename_workbook(store, data.get('kind'), data.get('id'), data.get('name'))
    if route == 'delete':
        return delete_workbook(store, data.get('kind'), data.get('id'))
    if route == 'rename-batch':
        return rename_batch(store, data.get('batch_id'), data.get('label'))
    if route == 'delete-binding':
        return delete_binding(store, data.get('batch_id'), mode=data.get('mode', 'delete'))
    if route == 'restore-batch':
        return restore_batch(store, data.get('batch_id'))
    if route == 'download':
        return dict(content=base64.b64encode(store.content(data['id'])).decode())
    require(route in ('preview', 'activate'), '未知资料操作')
    request = dict(data, slot=data.get('slot', 'A'), source_mode='custom')
    for kind in ('plan', 'bom'):
        sha = request[kind + '_version_id']
        require(kind + ':' + sha in store.document_keys('workbooks'), '未登记的工作簿')
        request[kind + '_path'] = 'dbfile:' + sha
    return DailyPlanningWorkspace(owner).load(request, action=route)


__all__ = ['bind', 'bindings', 'dispatch', 'sources', 'upload']
