from pathlib import Path
from library_api import upload


def activated(daily, data):
    req=dict(data, cross_train_confirmed=True)
    for kind in ('plan','bom'):
        key=kind+'_path'
        path=req.get(key)
        if path:
            p=Path(path)
            req[key]='dbfile:'+upload(daily.owner.local_store,kind,p.name,p.read_bytes())['id']
    r=daily.load(req,action='preview')
    r=daily.load(dict(req,preview_hash=r['preview_hash']),action='activate')
    return daily.load(dict(req,batch_id=r['batch_id'],new_batch=False))
