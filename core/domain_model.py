"""Pure grid data; coordinates are zero-based, x right / y down."""
from copy import deepcopy
from collections import Counter, deque
from uuid import uuid4
import json
import re

VERSION = '0.2.0'
OUTSIDE = 'T_OUTSIDE'
# 可编辑标记的字段白名单：命令层（入参）与校验层（存储）共用同一处定义，
# 避免两侧各写一份字面量后漂移——只改一侧会让「已有的标记再也改不动」。
MAP_MARK_FIELDS = frozenset({'id', 'name', 'points', 'source'})
# 单条标记的 JSON 字节上限（入参与合并后的存储结果都按它校验）。
MAP_MARK_MAX_BYTES = 20000
TERRAINS = [dict(id='T_'+key, name=name, kind=kind, color=color) for key,name,kind,color in [
    ('OUTSIDE','场外','outside','#F3F4F6'), ('GROUND','地面','ground','#D1D5DB'),
    ('WALL','墙体','wall','#374151'), ('OBSTACLE','障碍','obstacle','#92400E'),
    ('AISLE','通道','aisle','#BAE6FD')]]

class LayoutError(Exception):
    def __init__(self, code, message, cells=None):
        self.issue = dict(code=code, message=message, severity='error', cells=cells or [], object_ids=[])
        super().__init__(message)

def require(ok, code, message, cells=None):
    if not ok:
        raise LayoutError(code, message, cells)

def integer(x):
    return type(x) is int

def dimensions(columns, rows):
    require(integer(columns) and integer(rows) and 1 <= columns <= 500 and 1 <= rows <= 500,
            'INVALID_SCHEMA', '行列必须为1至500的整数（首版最多250000格）')

def new_project(name, columns, rows):
    dimensions(columns, rows)
    require(isinstance(name,str) and bool(name.strip()),'INVALID_SCHEMA','场地名称不能为空')
    return dict(schema_version=VERSION, project_id=uuid4().hex, name=name,
        layout=dict(id=uuid4().hex, name=name, revision=0,
            grid=dict(columns=columns, rows=rows, cell_size_m=1.0, origin='top_left',
                      axis='x_right_y_down', default_terrain_id=OUTSIDE),
            terrain_types=deepcopy(TERRAINS), zones=[], cells=[], annotations=[]))

def cell_map(layout):
    return {(c['col'],c['row']):(c['terrain_id'],c['zone_id']) for c in layout['cells']}

def value(mapping, key):
    return mapping.get(key, (OUTSIDE,None))

def records(mapping):
    return [dict(col=c,row=r,terrain_id=t,zone_id=z) for (c,r),(t,z) in
            sorted(mapping.items(), key=lambda item:(item[0][1],item[0][0])) if (t,z)!=(OUTSIDE,None)]

def keys_checked(layout, cells):
    require(isinstance(cells,list),'INVALID_SCHEMA','cells必须是列表')
    result=set()
    g=layout['grid']
    for c in cells:
        require(isinstance(c,dict) and integer(c.get('col')) and integer(c.get('row')),
                'INVALID_SCHEMA','格子坐标必须为整数')
        key=(c['col'],c['row'])
        require(0<=key[0]<g['columns'] and 0<=key[1]<g['rows'], 'OUT_OF_BOUNDS',
                f'格子{key}超出场地', [c])
        result.add(key)
    return result

def mark_source_checked(layout, mark):
    """校验可编辑标记的来源溯源块。

    CAD 参考线转成可编辑标记后，来源信息必须随标记一起保存，便于回查原图；
    但它只是证据，不参与几何判定，因此这里只允许固定字段并逐项限制类型与长度。
    """
    source = mark.get('source')
    if source is None:
        return None
    require(isinstance(source, dict), 'INVALID_MAP_MARK', '标记来源必须是对象')
    require(set(source) <= {'kind', 'cad', 'promoted_at'},
            'INVALID_MAP_MARK', '标记来源含未支持字段')
    kind = source.get('kind')
    require(kind in ('drawing_geometry',), 'INVALID_MAP_MARK', '标记来源类型未支持')
    cad = source.get('cad')
    require(isinstance(cad, dict), 'INVALID_MAP_MARK', '标记来源缺少 CAD 溯源块')
    require(set(cad) <= {'id', 'source_ref', 'layer', 'handle', 'text', 'role'},
            'INVALID_MAP_MARK', 'CAD 溯源块含未支持字段')
    for field in ('id', 'source_ref'):
        value = cad.get(field)
        require(isinstance(value, str) and 0 < len(value) <= 200,
                'INVALID_MAP_MARK', f'CAD 溯源块 {field} 须为 1 至 200 个字符')
    for field in ('layer', 'handle', 'text', 'role'):
        if field in cad:
            value = cad[field]
            require(value is None or (isinstance(value, str) and len(value) <= 200),
                    'INVALID_MAP_MARK', f'CAD 溯源块 {field} 须为文本或 null')
    promoted = source.get('promoted_at')
    require(promoted is None or (isinstance(promoted, str) and len(promoted) <= 40),
            'INVALID_MAP_MARK', '标记来源时间戳格式无效')
    return source


def validate_map_marks(layout, marks):
    require(isinstance(marks,list) and len(marks)<=250,'INVALID_MAP_MARK','虚线标记最多 250 条')
    ids=set()
    for mark in marks:
        require(isinstance(mark,dict),'INVALID_MAP_MARK','虚线标记必须为对象')
        identifier,name,points=mark.get('id'),mark.get('name'),mark.get('points')
        require(isinstance(identifier,str) and bool(identifier.strip()) and len(identifier)<=80 and identifier not in ids,
                'INVALID_MAP_MARK','虚线标记编号为空、过长或重复')
        require(isinstance(name,str) and 1<=len(name.strip())<=60,'INVALID_MAP_MARK','虚线标记名称须为 1 至 60 个字符')
        require(isinstance(points,list) and 2<=len(points)<=500,'INVALID_MAP_MARK','虚线标记须有 2 至 500 个节点')
        require(len(json.dumps(mark, ensure_ascii=False).encode('utf-8'))<=MAP_MARK_MAX_BYTES,'INVALID_MAP_MARK',
                f'虚线标记序列化后超过 {MAP_MARK_MAX_BYTES} 字节，请减少折点或拆成两条')
        keys_checked(layout,points)
        require(all((a['col'],a['row'])!=(b['col'],b['row']) for a,b in zip(points,points[1:])),
                'INVALID_MAP_MARK','虚线标记的相邻节点不能重合')
        mark_source_checked(layout, mark)
        ids.add(identifier)

def validate_layout(layout):
    try:
        require(isinstance(layout,dict),'INVALID_SCHEMA','layout必须是对象')
        for f in ('id','name','revision','grid','terrain_types','zones','cells','annotations'):
            require(f in layout,'INVALID_SCHEMA',f'缺少layout.{f}')
        require(all(isinstance(layout[f],str) and layout[f] for f in ('id','name')),
                'INVALID_SCHEMA','布局id和名称必须为非空文本')
        require(integer(layout['revision']) and layout['revision']>=0,'INVALID_SCHEMA','revision必须为非负整数')
        g=layout['grid']; dimensions(g['columns'],g['rows'])
        require(type(g['cell_size_m']) in (int,float) and g['cell_size_m']==1 and
                g['origin']=='top_left' and g['axis']=='x_right_y_down' and g['default_terrain_id']==OUTSIDE,
                'INVALID_SCHEMA','网格必须为1m、左上原点、向右向下、默认场外')
        collections={}
        for name in ('terrain_types','zones','annotations'):
            require(isinstance(layout[name],list),'INVALID_SCHEMA',name+'必须为列表')
            ids=set()
            for obj in layout[name]:
                require(isinstance(obj,dict) and isinstance(obj.get('id'),str) and bool(obj['id']) and obj['id'] not in ids,
                        'INVALID_SCHEMA',name+'的id为空或重复')
                ids.add(obj['id'])
                if name!='annotations':
                    require(isinstance(obj.get('name'),str) and bool(obj['name'].strip()) and
                            isinstance(obj.get('color'),str) and bool(re.fullmatch(r'#[0-9a-fA-F]{6}',obj['color'])),
                            'INVALID_SCHEMA',name+'名称或颜色无效')
                    require(isinstance(obj.get('description' if name=='terrain_types' else 'note',''),str),
                            'INVALID_SCHEMA','备注必须为文本')
                    if name=='zones':
                        require(isinstance(obj.get('category'),str),'INVALID_SCHEMA','分区category必须是文本')
                    else:
                        require(obj.get('kind') in ('outside','ground','wall','obstacle','aisle'),'INVALID_SCHEMA','未知地形kind')
                else:
                    require(isinstance(obj.get('text'),str),'INVALID_SCHEMA','注释text必须是文本')
                    keys_checked(layout,[obj['anchor']])
            collections[name]=ids
        require(OUTSIDE in collections['terrain_types'],'UNKNOWN_TERRAIN','缺少场外地形')
        require({t['id']:t['kind'] for t in layout['terrain_types']}=={t['id']:t['kind'] for t in TERRAINS},
                'INVALID_SCHEMA','首版使用固定的五种地形id和kind')
        seen=set()
        require(isinstance(layout['cells'],list),'INVALID_SCHEMA','cells必须是列表')
        for c in layout['cells']:
            key=next(iter(keys_checked(layout,[c])))
            require(key not in seen,'DUPLICATE_CELL',f'重复格子{key}',[dict(col=key[0],row=key[1])]); seen.add(key)
            require(c['terrain_id'] in collections['terrain_types'],'UNKNOWN_TERRAIN',f'格子{key}引用未知地形',[c])
            require(c['zone_id'] is None or c['zone_id'] in collections['zones'],'UNKNOWN_ZONE',f'格子{key}引用未知分区',[c])
            require(not(c['terrain_id']==OUTSIDE and c['zone_id'] is not None),'ZONE_ON_OUTSIDE',f'场外格{key}不能分区',[c])
        if isinstance(layout.get('extensions'),dict) and 'map_marks' in layout['extensions']:
            validate_map_marks(layout,layout['extensions']['map_marks'])
        if isinstance(layout.get('extensions'),dict) and 'routing_profile' in layout['extensions']:
            from core.routing_profile import profile_checked
            try: profile_checked(layout['extensions']['routing_profile'])
            except (ValueError,TypeError,KeyError,OverflowError) as error:
                raise LayoutError('INVALID_GRID_INPUT',str(error)) from error
        if isinstance(layout.get('extensions'),dict) and 'solomon_scene' in layout['extensions']:
            from core.benchmark_scene import validate_scene_layout
            try: validate_scene_layout(layout)
            except (ValueError,TypeError,KeyError,OverflowError) as error:
                raise LayoutError('INVALID_BENCHMARK_SCENE',str(error)) from error
        return []
    except LayoutError as e:
        return [e.issue]
    except (KeyError,TypeError,ValueError):
        return [dict(code='INVALID_SCHEMA',message='文件字段缺失或类型错误',severity='error',cells=[],object_ids=[])]

def inspect_selection(layout, cells):
    keys=keys_checked(layout,cells); mapping=cell_map(layout)
    return dict(cell_count=len(keys),area_m2=len(keys),
                terrain_counts=dict(Counter(value(mapping,k)[0] for k in keys)),
                zone_counts=dict(Counter(value(mapping,k)[1] or '__none__' for k in keys)))

def connected(layout, start, channel):
    keys_checked(layout,[dict(col=start[0],row=start[1])]); mapping=cell_map(layout)
    idx=0 if channel=='terrain' else 1; target=value(mapping,start)[idx]
    g=layout['grid']; found={start}; todo=deque([start])
    while todo:
        c,r=todo.popleft()
        for k in ((c-1,r),(c+1,r),(c,r-1),(c,r+1)):
            if 0<=k[0]<g['columns'] and 0<=k[1]<g['rows'] and k not in found and value(mapping,k)[idx]==target:
                found.add(k); todo.append(k)
    return [dict(col=c,row=r) for c,r in sorted(found)]

def zone_warnings(layout):
    warnings=[]; m=cell_map(layout)
    for z in layout['zones']:
        remaining={k for k,v in m.items() if v[1]==z['id']}; components=0
        while remaining:
            components+=1; todo=[remaining.pop()]
            while todo:
                c,r=todo.pop()
                for k in ((c-1,r),(c+1,r),(c,r-1),(c,r+1)):
                    if k in remaining: remaining.remove(k); todo.append(k)
        if components>1:
            warnings.append(dict(code='DISCONNECTED_ZONE',message=f'分区“{z["name"]}”包含{components}块不相连区域',
                                 severity='warning',cells=[],object_ids=[z['id']]))
    return warnings
