"""HTTP route dispatcher for /api/library/*."""
import base64

from persistence.local_store import require
from persistence.workbook_repo import bindings, sources
from services.daily_planning_service import DailyPlanningWorkspace
from services.library_service import bind, upload


def dispatch(owner, route, data):
    store = owner.local_store
    if route == 'list':
        return dict(files=sources(store), bindings=bindings(store))
    if route == 'upload':
        return upload(store, data['kind'], data['name'], base64.b64decode(data['content'], validate=True))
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
