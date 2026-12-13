"""Source-layer evidence and reversible logical working groups."""
from collections import Counter
from copy import deepcopy
import html
import json
import math
import re


DISPOSITIONS={'keep':'保留待核','reference':'作为参考','exclude':'排除本次处理','review':'待确认'}


def plan_key(layer,kind=''):
    return json.dumps([layer,kind],ensure_ascii=False,separators=(',',':'))


def item_plan(item,plan):
    return plan.get(plan_key(item['layer'],item['type'])) or plan.get(plan_key(item['layer']))


def paths(geometry):
    if not geometry:
        return []
    kind=geometry.get('type')
    if kind=='point':
        return [[geometry['at']]]
    if kind=='rect':
        a,b,c,d=geometry['bounds']
        return [[[a,b],[c,b],[c,d],[a,d],[a,b]]]
    if kind=='paths':
        return geometry.get('paths',[])
    if kind=='surface':
        return [ring for p in geometry['polygons'] for ring in [p['outer'],*p.get('holes',[])]]
    points=geometry.get('points',[])
    return [[*points,points[0]]] if points and geometry.get('closed') else [points] if points else []


def suggestion(layer):
    name=layer['name'].lower()
    types=layer['types']
    text_only=sum(types.get(k,0) for k in ['TEXT','MTEXT','ATTRIB','DIMENSION'])==layer['count']
    if layer['count']>=1000 and len(types)>=3:
        return dict(disposition='review',group='混用层待拆分',reason='对象多且类型混合，先按类型和图面位置拆分，不能整层认定用途。')
    if text_only:
        return dict(disposition='reference',group='文字与尺寸参考',reason='本次对象均为文字或尺寸；须核对文字内容，层名不证明通行面。')
    if re.search('wall|墙|柱|column|道路|通道|底板|轮廓|坑|设备|工装|栏杆|坡',name):
        return dict(disposition='keep',group='场地要素待核',reason='层名提示与场地相关；需结合图形、块和位置核实，尚未确认语义。')
    if re.search('axis|dim|标注|文字|中心线|控制线|参观|路线|看线',name):
        return dict(disposition='reference',group='辅助参考待核',reason='层名提示为辅助信息；保留对照，不能仅按名称批准排除。')
    return dict(disposition='review',group='未确定用途',reason='仅凭名称和类型不足判断，需查看图面及来源。')


def overview(items,plan,declared=None,capture=None):
    layers={}
    groups={}
    for item in items:
        name=item['layer']
        row=layers.setdefault(name,dict(name=name,count=0,drawable=0,in_scope=0,hidden=0,
            types=Counter(),labels=Counter(),text_samples=[],block_samples=[],sample_ids=[],
            preview=[],preview_entities=0,bounds=None,confirmed=0,groups=Counter()))
        row['count']+=1
        row['in_scope']+=int(item['in_scope'])
        row['hidden']+=int(item.get('visible') is False)
        row['types'][item['type']]+=1
        row['labels'][item['rule'].get('label','unclassified')]+=1
        row['confirmed']+=int(item['review']=='confirmed')
        for field,target in [('text','text_samples'),('block_name','block_samples')]:
            value=item.get(field)
            if value and value not in row[target] and len(row[target])<8:
                row[target].append(str(value)[:160])
        if len(row['sample_ids'])<12:
            row['sample_ids'].append(dict(id=item['id'],source=item['source'],type=item['type']))
        geometry_paths=paths(item.get('geometry'))
        good=[]
        for part in geometry_paths:
            points=[p[:2] for p in part if len(p)>=2 and all(isinstance(v,(int,float)) and math.isfinite(v) for v in p[:2])]
            if points:
                good.append(points)
                for x,y in points:
                    if row['bounds'] is None:
                        row['bounds']=[x,y,x,y]
                    else:
                        b=row['bounds'];b[:]=[min(b[0],x),min(b[1],y),max(b[2],x),max(b[3],y)]
        row['drawable']+=int(bool(good))
        if good and row['preview_entities']<20:
            budget=1200-sum(len(p) for p in row['preview'])
            sampled=[]
            for part in good:
                if budget<=0:
                    break
                stride=max(1,math.ceil(len(part)/min(80,budget)))
                sample=part[::stride]
                if sample[-1]!=part[-1] and len(sample)<budget:
                    sample.append(part[-1])
                sampled.append(sample);budget-=len(sample)
            if sampled:
                row['preview'].extend(sampled);row['preview_entities']+=1
        assignment=item_plan(item,plan)
        if assignment:
            key=(assignment['group_name'],assignment['disposition'])
            group=groups.setdefault(key,dict(name=key[0],disposition=key[1],count=0,in_scope=0,layers=set(),types=Counter()))
            group['count']+=1;group['in_scope']+=int(item['in_scope']);group['layers'].add(name);group['types'][item['type']]+=1
            row['groups'][key[0]]+=1
    declared=declared or []
    layer_metadata={d['name']:d for d in declared}
    for row in layers.values():
        row['layer_state']={k:layer_metadata.get(row['name'],{}).get(k) for k in ('on','frozen','plot')}
        row['missing_geometry']=row['count']-row['drawable']
        row['warnings']=[]
        if row['hidden']:
            row['warnings'].append(f"{row['hidden']} 个对象原始不可见；审查预览仍保留其已提取几何。")
        if row['missing_geometry']:
            row['warnings'].append(f"{row['missing_geometry']} 个对象没有可绘几何；图面看不到不等于可以排除。")
        if row['types'].get('INSERT'):
            row['warnings'].append('含块实例；未展开时不能用插入点或空白认定实际轮廓。')
        if len(row['types'])>=3:
            row['warnings'].append('同层混有多种对象，可按实体类型拆成工作组。')
        if row['in_scope']!=row['count']:
            row['warnings'].append('含原处理范围外对象；可查看，分组处置仅作用于原范围内对象。')
        row['suggestion']=suggestion(row)
    empty=[d['name'] for d in declared if d['name'] not in layers]
    return dict(total_entities=len(items),occupied_layers=len(layers),declared_layers=len(declared) or len(layers),empty_layers=empty,
        drawable=sum(r['drawable'] for r in layers.values()),missing_geometry=sum(r['missing_geometry'] for r in layers.values()),
        layers=sorted(layers.values(),key=lambda r:(-r['count'],r['name'])),
        groups=[dict(g,layers=sorted(g['layers'])) for g in groups.values()],
        capture=deepcopy(capture or {}),coordinate_unit='原图坐标；未按层名推断米制尺寸',
        suggestion_method='规则候选，未经视觉批准；本工具未调用外部模型。',
        preview_note='缩略图为最多20个可绘对象、1200个点的抽样。主画布隔离使用完整已提取几何。')


def effective_rules(items,rules,plan):
    """Working groups overlay source rules; changing a plan restores the underlying rules."""
    overrides=[]
    for item in items:
        assignment=item_plan(item,plan)
        if not assignment or not item['in_scope']:
            continue
        disposition=assignment['disposition']
        label='ignore' if disposition=='exclude' else 'reference' if disposition=='reference' else assignment.get('label') if disposition=='keep' else None
        if not label:
            continue
        rule={**item['rule'], 'id':'layer-plan-'+item['id'],'match':dict(id=item['id']),
              'label':label,'basis':assignment['basis'],'reason':assignment['basis']}
        # A logical layer group does not introduce a geometric merge group.
        overrides.append(rule)
    affected={r['match']['id'] for r in overrides}
    return [r for r in rules if r['match'].get('id') not in affected]+overrides


def svg(row):
    b=row['bounds']
    if not b or not row['preview']:
        return '<svg viewBox="0 0 240 140"><text x="12" y="70" font-size="12">无可绘几何，需回查 CAD</text></svg>'
    scale=min(220/(b[2]-b[0] or 1),120/(b[3]-b[1] or 1))
    drawings=[]
    for part in row['preview']:
        coords=' '.join(f'{10+(p[0]-b[0])*scale:.2f},{10+(b[3]-p[1])*scale:.2f}' for p in part)
        if len(part)==1:
            x,y=coords.split(',');drawings.append(f'<circle cx="{x}" cy="{y}" r="2"/>')
        else:
            drawings.append(f'<polyline points="{coords}" fill="none" stroke="#167568" stroke-width="1"/>')
    return '<svg viewBox="0 0 240 140" xmlns="http://www.w3.org/2000/svg">'+''.join(drawings)+'</svg>'


def contact_sheet(packet):
    cards=[]
    for row in packet['overview']['layers']:
        cards.append('<article><h2>'+html.escape(row['name'])+'</h2>'+svg(row)+
            '<p>'+html.escape(f"实体 {row['count']} · 可绘 {row['drawable']} · 类型 {dict(row['types'])}")+'</p><p>'+html.escape('；'.join(row['warnings']))+
            '</p><p>文字样本：'+html.escape(' / '.join(row['text_samples']))+'</p><p>候选：'+html.escape(DISPOSITIONS[row['suggestion']['disposition']]+'；'+row['suggestion']['reason'])+'</p></article>')
    return '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>图层审查图册</title><style>body{font:14px Microsoft YaHei,sans-serif;margin:24px}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px}article{border:1px solid #ccd9ce;padding:14px;overflow-wrap:anywhere}svg{width:100%;height:170px;background:#f4f7f3}h2{font-size:16px}p{line-height:1.6}</style><h1>图层审查图册 · 抽样预览</h1><p>'+html.escape(packet['source_name'])+'</p><p>'+html.escape(packet['overview']['preview_note'])+'</p><p>缺几何、未展开块或混用层仍需回查原 CAD。候选建议不构成语义或排除批准。原始位置和样本句柄见同目录 JSON。</p><main>'+''.join(cards)+'</main></html>'
