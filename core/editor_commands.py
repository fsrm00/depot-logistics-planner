"""Atomic edits, patches and history. No UI or file dependencies."""
from copy import deepcopy
import datetime
import json
from math import floor
from uuid import uuid4
from core.domain_model import (LayoutError, MAP_MARK_FIELDS, MAP_MARK_MAX_BYTES, OUTSIDE, cell_map, dimensions, integer,
                    keys_checked, records, require, validate_layout, value)
from core.benchmark_scene import SCENE_COMMANDS, apply_scene_command


# CAD 对照底图里可转成可编辑标记的线段容器（几何为米、相对左上原点，1 格 = 1 m）。
PROMOTABLE_GEOMETRY = (
    ('routes', 'CAD 路线参考', True),
    ('aisle_edges', 'CAD 通道边线', True),
    ('walls', 'CAD 墙线', False),
)
PROMOTABLE_ROLES = tuple(role for role, _, _ in PROMOTABLE_GEOMETRY)


def geometry_cells(line):
    """把一条米制折线折算为格坐标序列。

    画板几何真值是整数格，因此这里向下取整到格；同一格内重复的点被合并，
    相邻重合节点会触发 INVALID_MAP_MARK，所以合并是必需的而不是美化。
    返回 None 表示折算后不足以构成一条线（少于 2 个不同格），调用方按跳过处理。
    """
    points, seen = [], set()
    for point in line.get('points') or []:
        if not (isinstance(point, (list, tuple)) and len(point) >= 2):
            return None
        try:
            col, row = floor(float(point[0])), floor(float(point[1]))
        except (TypeError, ValueError, OverflowError):
            return None
        if not (isinstance(col, int) and isinstance(row, int)):
            return None
        if (col, row) in seen:
            continue
        seen.add((col, row))
        points.append(dict(col=col, row=row))
    return points if len(points) >= 2 else None


def promoted_mark(line, role, name, now):
    """把一条对照线包装成带来源溯源的可编辑标记。"""
    source_ref = line.get('source_ref')
    handle = None
    if isinstance(source_ref, str) and '#' in source_ref:
        handle = source_ref.rsplit('#', 1)[1].split('/')[-1] or None
    layer = None
    if isinstance(source_ref, str) and source_ref.startswith('DWG '):
        layer = source_ref[4:].split(' #', 1)[0] or None
    cad = dict(id=str(line.get('id')), source_ref=source_ref, role=role)
    if layer:
        cad['layer'] = layer
    if handle:
        cad['handle'] = handle
    if isinstance(line.get('text'), str) and line['text'].strip():
        cad['text'] = line['text'].strip()[:200]
    return dict(id=uuid4().hex, name=name[:60],
                points=geometry_cells(line),
                source=dict(kind='drawing_geometry', cad=cad, promoted_at=now))


class Editor:
    def __init__(self, project):
        self.project=deepcopy(project); self.past=[]; self.future=[]

    @property
    def layout(self): return self.project['layout']

    def apply_command(self, command, locked=()):
        try:
            require(integer(command.get('base_revision')) and command.get('base_revision')==self.layout['revision'],'REVISION_CONFLICT','布局版本已变化，请刷新后重试')
            old=self.layout; new=deepcopy(old); before=cell_map(old); m=dict(before)
            p=command['payload']; kind=command['type']
            keys=keys_checked(new,p.get('cells',[]))
            if kind=='configure_routing_profile':
                from core.routing_profile import profile_checked, fields
                require('annotations' not in locked,'LAYER_LOCKED','路由配置通道已锁定')
                fields(p,('profile',))
                new.setdefault('extensions',{})['routing_profile']=profile_checked(p['profile'])
            elif kind=='clear_routing_profile':
                require('annotations' not in locked,'LAYER_LOCKED','路由配置通道已锁定')
                extensions=new.get('extensions',{})
                extensions.pop('routing_profile',None)
                if not extensions:
                    new.pop('extensions',None)
            elif kind in SCENE_COMMANDS:
                require('annotations' not in locked,'LAYER_LOCKED','节点/属性通道已锁定')
                try: apply_scene_command(new,kind,p)
                except (ValueError,TypeError,KeyError,OverflowError) as error:
                    raise LayoutError('INVALID_BENCHMARK_SCENE',str(error)) from error
            elif kind in ('upsert_map_mark','delete_map_mark'):
                ext=new.get('extensions') or {}
                marks=ext.get('map_marks',[])
                if kind=='upsert_map_mark':
                    mark=deepcopy(p['mark'])
                    require(isinstance(mark,dict),'INVALID_MAP_MARK','标记必须为对象')
                    note=next((item for item in marks if item['id']==mark['id']),None)
                    # 字段白名单与 domain 共用同一常量，避免两侧各写一份后漂移。
                    unknown=set(mark)-MAP_MARK_FIELDS
                    if unknown:
                        # 兼容已含未知字段的旧标记：若这些字段本来就存在（历史脏数据），
                        # 放行而不是把它锁成「永远改不动」；新引入的未知字段仍然拒绝。
                        legacy=note is not None and unknown <= set(note)
                        require(legacy,'INVALID_MAP_MARK',
                                '标记含未支持字段：'+','.join(sorted(unknown))+'（请删除这些字段后再保存）')
                    require(len(json.dumps(mark,ensure_ascii=False).encode('utf-8'))<=MAP_MARK_MAX_BYTES,
                            'INVALID_MAP_MARK',f'标记数据超过 {MAP_MARK_MAX_BYTES} 字节上限')
                    if note is not None:
                        # 合并而不是整条替换：改名/移动折点时不得丢掉 CAD 来源等既有字段，
                        # 否则「改名一次就再也回查不到原图」。
                        # 语义：省略字段=保留原值；显式 null=清空。
                        mark={**note,**mark}
                        marks=[mark if item['id']==mark['id'] else item for item in marks]
                    else:
                        marks=[*marks,mark]
                else:
                    filtered=[item for item in marks if item['id']!=p['mark_id']]
                    if len(filtered)==len(marks):
                        return dict(applied=False,revision=old['revision'],issues=[])
                    marks=filtered
                if marks:
                    ext['map_marks']=marks
                    new['extensions']=ext
                else:
                    ext.pop('map_marks',None)
                    if not ext:
                        new.pop('extensions',None)
            elif kind=='promote_drawing_geometry':
                require('annotations' not in locked,'LAYER_LOCKED','标注图层已锁定')
                roles=p.get('roles') or list(PROMOTABLE_ROLES)
                require(isinstance(roles,list) and roles and all(role in PROMOTABLE_ROLES for role in roles),
                        'INVALID_SCHEMA','可转换的对照线类别无效')
                overlay=(new.get('extensions') or {}).get('drawing_geometry')
                require(isinstance(overlay,dict) and overlay.get('version')=='1',
                        'NO_DRAWING_GEOMETRY','当前项目没有 CAD 对照底图，无法转换')
                marks=list((new.get('extensions') or {}).get('map_marks',[]))
                existing={(mark.get('source') or {}).get('cad',{}).get('id') for mark in marks}
                now=datetime.datetime.now().astimezone().isoformat(timespec='seconds')
                added,skipped=[],[]
                for role,label,dashed in PROMOTABLE_GEOMETRY:
                    if role not in roles:
                        continue
                    for line in overlay.get(role) or []:
                        identity=str(line.get('id'))
                        if identity in existing:
                            skipped.append(identity)
                            continue
                        mark=promoted_mark(line,role,f'{label} {identity}',now)
                        if mark['points'] is None:
                            skipped.append(identity)
                            continue
                        added.append(mark)
                require(added,'NOTHING_TO_PROMOTE',
                        '所选对照线已全部转换过，或折算到 1 米格后不足两个不同格')
                require(len(marks)+len(added)<=250,'INVALID_MAP_MARK','虚线标记最多 250 条')
                new.setdefault('extensions',{})['map_marks']=[*marks,*added]
            elif kind=='replace_drawing_geometry':
                require('annotations' not in locked,'LAYER_LOCKED','标注/对照通道已锁定，请先解锁后再更换叠加图层')
                overlay=p.get('drawing_geometry')
                ext=new.get('extensions') or {}
                if overlay is None:
                    if 'drawing_geometry' not in ext:
                        return dict(applied=False,revision=old['revision'],issues=[])
                    ext.pop('drawing_geometry',None)
                    if not ext:
                        new.pop('extensions',None)
                else:
                    from core.drawing_schema import validate_drawing_geometry
                    new.setdefault('extensions',{})['drawing_geometry']=validate_drawing_geometry(overlay)
            elif kind in ('upsert_annotation','delete_annotation'):
                require('annotations' not in locked,'LAYER_LOCKED','标注图层已锁定')
                note=p['annotation'] if kind=='upsert_annotation' else None
                oid=note['id'] if note is not None else p['annotation_id']
                notes=new['annotations']
                previous=next((item for item in notes if item['id']==oid),None)
                require(previous is None or previous.get('kind')!='drawing_label',
                        'REFERENCE_READ_ONLY','CAD 参考文字只读，可据此新建工位')
                if note is None:
                    new['annotations']=[item for item in notes if item['id']!=oid]
                else:
                    require(note.get('kind') in ('workstation','access_point','door','note') and
                            isinstance(note.get('text'),str) and 0<len(note['text'].strip())<=120,
                            'INVALID_SCHEMA','标注需要有效类型和 1–120 字名称')
                    if previous is None:
                        notes.append(deepcopy(note))
                    else:
                        notes[notes.index(previous)]={**previous,**deepcopy(note)}
            elif kind=='paint_terrain':
                for k in keys:
                    t,z=value(m,k)
                    if p['terrain_id']==OUTSIDE and z:
                        require(p.get('outside_zone_policy')=='clear','ZONE_OVERLAP','改为场外将清除分区，请确认')
                        z=None
                    m[k]=(p['terrain_id'],z)
            elif kind=='assign_zone':
                for k in keys:
                    t,z=value(m,k); target=p['zone_id']
                    require(not(target and t==OUTSIDE),'ZONE_ON_OUTSIDE',f'场外格{k}不能划区，请先涂地面')
                    require(not(z and target and z!=target) or p.get('overlap_policy')=='replace',
                            'ZONE_OVERLAP','目标包含其他分区，是否替换？')
                    m[k]=(t,target)
            elif kind=='upsert_zone':
                z=deepcopy(p['zone']); new['zones']=[v for v in new['zones'] if v['id']!=z['id']]+[z]
            elif kind=='delete_zone':
                zid=p['zone_id']; members=[k for k,v in m.items() if v[1]==zid]
                require(not members or p.get('clear_members') is True,'ZONE_OVERLAP','删除分区将清除归属，请确认')
                for k in members: m[k]=(m[k][0],None)
                new['zones']=[z for z in new['zones'] if z['id']!=zid]
            elif kind in ('apply_cell_values','move_selection'):
                if kind=='move_selection':
                    dc,dr=p['delta_col'],p['delta_row']
                    require(integer(dc) and integer(dr),'INVALID_SCHEMA','位移必须为整格')
                    incoming={(c+dc,r+dr):value(before,(c,r)) for c,r in keys}
                    keys_checked(new,[dict(col=c,row=r) for c,r in incoming])
                    for k in keys: m[k]=(OUTSIDE,None)
                else:
                    require(len(keys)==len(p['cells']),'DUPLICATE_CELL','粘贴坐标重复')
                    incoming={(v['col'],v['row']):(v['terrain_id'],v['zone_id']) for v in p['cells']}
                for k,v in incoming.items():
                    require(value(m,k)==(OUTSIDE,None) or value(m,k)==v or p.get('overwrite') is True,
                            'CELL_CONFLICT',f'目标格{k}已有内容，是否覆盖？',[dict(col=k[0],row=k[1])])
                    m[k]=v
            elif kind=='resize_grid':
                dimensions(p['columns'],p['rows']); cols,rows=p['columns'],p['rows']
                extensions=new.get('extensions')
                marks=extensions.get('map_marks',[]) if isinstance(extensions,dict) else []
                require(not any(pt['col']>=cols or pt['row']>=rows for mark in marks for pt in mark['points']),
                        'MARK_OUTSIDE_NEW_GRID','有虚线标记超出新尺寸，请先重画或删除对应标记')
                cropped=[k for k in m if k[0]>=cols or k[1]>=rows]
                notes=[a for a in new['annotations'] if a['anchor']['col']>=cols or a['anchor']['row']>=rows]
                require(not cropped and not notes or p.get('crop_policy')=='discard','CROP_REQUIRED',
                        f'缩小将裁掉{len(cropped)}个已记录格和{len(notes)}个注释，请确认')
                for k in cropped: del m[k]
                new['annotations']=[a for a in new['annotations'] if a not in notes]
                new['grid'].update(columns=cols,rows=rows)
            else: raise LayoutError('INVALID_COMMAND','未知编辑命令')
            new['cells']=records(m)
            issues=validate_layout(new)
            if issues: raise LayoutError(issues[0]['code'],issues[0]['message'],issues[0]['cells'])
            after=cell_map(new); patches=[]
            for k in sorted(before.keys()|after.keys()):
                b,a=value(before,k),value(after,k)
                if b!=a:
                    for idx,layer in ((0,'terrain'),(1,'zones')):
                        require(not(b[idx]!=a[idx] and layer in locked),'LAYER_LOCKED',f'{layer}通道已锁定，连带修改也被阻止')
                    patches.append(dict(key=dict(col=k[0],row=k[1]),before=dict(terrain_id=b[0],zone_id=b[1]),after=dict(terrain_id=a[0],zone_id=a[1])))
            objects=[]
            for collection in ('zones','annotations'):
                b={v['id']:v for v in old[collection]}; a={v['id']:v for v in new[collection]}
                for oid in b.keys()|a.keys():
                    if b.get(oid)!=a.get(oid):
                        require(collection not in locked,'LAYER_LOCKED',f'{collection}通道已锁定')
                        objects.append(dict(collection=collection,id=oid,before=b.get(oid),after=a.get(oid)))
            grid_changed=old['grid']!=new['grid']
            extension_changed=old.get('extensions')!=new.get('extensions')
            if extension_changed: require('annotations' not in locked,'LAYER_LOCKED','节点/属性通道已锁定')
            if grid_changed: require(not locked,'LAYER_LOCKED','调整尺寸前请解锁全部通道')
            if not patches and not objects and not grid_changed and not extension_changed:
                return dict(applied=False,revision=old['revision'],issues=[])
            change=dict(command_id=command.get('command_id',uuid4().hex),from_revision=old['revision'],
                        to_revision=old['revision']+1,cell_patches=patches,object_patches=objects)
            if grid_changed: change.update(grid_before=old['grid'],grid_after=new['grid'])
            if extension_changed: change.update(extensions_before=deepcopy(old.get('extensions')),extensions_after=deepcopy(new.get('extensions')))
            self._restore(change,True); self.past.append(change); self.future.clear()
            return dict(applied=True,revision=self.layout['revision'],changes=change,issues=[])
        except LayoutError as e:
            return dict(applied=False,revision=self.layout['revision'],issues=[e.issue])
        except (KeyError,TypeError,ValueError):
            return dict(applied=False,revision=self.layout['revision'],issues=[dict(code='INVALID_COMMAND',message='命令字段缺失或类型错误',severity='error',cells=[],object_ids=[])])

    def _restore(self, change, forward):
        side='after' if forward else 'before'; l=self.layout; m=cell_map(l)
        for patch in change['cell_patches']:
            k=patch['key']; v=patch[side]; m[k['col'],k['row']]=(v['terrain_id'],v['zone_id'])
        l['cells']=records(m)
        for patch in change['object_patches']:
            col=patch['collection']; l[col]=[v for v in l[col] if v['id']!=patch['id']]
            if patch[side] is not None: l[col].append(deepcopy(patch[side]))
        if 'grid_before' in change: l['grid']=deepcopy(change['grid_after' if forward else 'grid_before'])
        if 'extensions_before' in change:
            extension=change['extensions_after' if forward else 'extensions_before']
            if extension is None: l.pop('extensions',None)
            else: l['extensions']=deepcopy(extension)
        l['revision']+=1

    def history(self, redo=False, locked=()):
        source,target=(self.future,self.past) if redo else (self.past,self.future)
        if not source: return dict(applied=False,issues=[])
        if locked: return dict(applied=False,issues=[dict(code='LAYER_LOCKED',message='撤销/重做前请解锁全部通道')])
        change=source.pop(); self._restore(change,redo); target.append(change)
        return dict(applied=True,revision=self.layout['revision'],issues=[])
