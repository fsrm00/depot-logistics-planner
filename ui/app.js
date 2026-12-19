'use strict';
const $=id=>document.getElementById(id), canvas=$('canvas'), ctx=canvas.getContext('2d');
let state,token,busy=false,channel='terrain',tool='brush',terrain='T_GROUND',zone='',selection=new Set(),clipboard=null,placing=null,drag=null,hover=null;
// 危险操作的页面内确认：highlight 是当前在画布上高亮的格子键，confirmSettle 是等待中的那次确认。
let highlight=[],confirmSettle=null;
let zoom=28,panX=40,panY=40,lastW=0,lastH=0;
// 显示比例基准：100% 表示 1 格 = 28 屏幕像素（与初始缩放一致）；与平移、适应窗口无关，物理尺寸恒为 1 m × 1 m。
const ZOOM_BASE=28, BRUSH_MAX=30;
const TOOL_NAMES={brush:'笔刷',rectangle:'矩形',fill:'连通填充',erase:'橡皮',select:'框选',pan:'平移',mark:'虚线标记',annotation:'标注'};
let markDraft=null, activeMarkId='';
const mapMarks=()=>layout().extensions?.map_marks||[];
// 笔刷边长为整数格：与画布上的整格轮廓、实际涂抹范围使用同一个取值。
const brushSize=()=>Math.min(BRUSH_MAX,Math.max(1,Math.trunc(Number($('brushSize').value))||1));
const zoomPercent=()=>Math.round(zoom/ZOOM_BASE*100);
// 笔刷输入规范化：整数格是唯一真值；编辑结束后把输入框回写为实际生效值，避免“显示 3.9、轮廓与提交 3”的不一致。
const brushHint=()=>{const n=brushSize();if($('brushHint'))$('brushHint').textContent=`实际生效 ${n} 格`;if($('brushSize'))$('brushSize').title=`内部按整数格处理：显示、轮廓与提交都用 ${n}×${n}`;return n};
const normalizeBrushInput=()=>{const n=brushHint();if($('brushSize'))$('brushSize').value=String(n);return n};
const layers={terrain:{visible:true,locked:false},zones:{visible:true,locked:false},annotations:{visible:true,locked:false}};
const annotationKinds={workstation:'工位',access_point:'接入点',door:'门',note:'备注',drawing_label:'CAD 参考'};
const markPrefix='map-mark:';
const drawingLabels=()=>[
  ...layout().annotations.map(item=>({...item,reference:item.kind==='drawing_label'})),
  ...(layout().extensions?.drawing_geometry?.labels||[]).map(item=>({...item,kind:'drawing_label',reference:true}))
];
let drawingLabelHits=[], annotationDraft=null, annotationPlacing=false, markMoving=-1;
const key=(c,r)=>`${c},${r}`, point=k=>{const [col,row]=k.split(',').map(Number);return {col,row}};
// 服务端只读派生量：哪些 CAD 对照线还没转成可编辑标记、哪些已转。
const drawingConversion=()=>state?.drawing_conversion||{available:false,pending:0,promoted:0,roles:[]};
// 已转为可编辑标记的对照线 ID：转过的线不再按只读对照重复绘制，避免同一位置画两遍。
const promotedDrawingIds=()=>new Set(mapMarks().map(mark=>mark.source?.cad?.id).filter(Boolean));
const selectedCells=()=>[...selection].map(point);
const layout=()=>state.project.layout;
let cells=new Map();
function cell(c,r){return cells.get(key(c,r))||{col:c,row:r,terrain_id:'T_OUTSIDE',zone_id:null}}
function msg(s,error=false,code=''){$('message').textContent=s;$('message').className=error?'error':'';$('message').title=code?`错误码：${code}`:''}
async function api(route,data={}){
  const res=await fetch('/api/'+route,{method:'POST',headers:{'Content-Type':'application/json','X-Editor-Token':token},body:JSON.stringify({document_id:state?.document_id,...data})});
  const result=await res.json();if(!res.ok){const e=Error(result.issue?.message||result.error);e.code=result.issue?.code;throw e}return result;
}
function accept(next){
  if(state&&state.document_id!==next.document_id){
    if(window.parent!==window) window.parent.postMessage({type:'WB_MAP_CHANGED',name:next.project.name},window.location.origin);
    $('drawingLabelList').value='';$('annotationSearch').value='';annotationDraft=null;annotationPlacing=false;
    markDraft=null;activeMarkId='';markMoving=-1;bizPlacing=null;bizPending=null;
  }
  state=next;cells=new Map(layout().cells.map(c=>[key(c.col,c.row),c]));selection=new Set([...selection].filter(k=>{const p=point(k);return valid(p.col,p.row)}));renderPanels();draw();summarize();syncBiz(next)
}
let CAPS=null;
// 业务求解能力的唯一文案来源：未取到能力自述时明确说「未知」，不沿用旧的硬编码断言。
function bizSolverCapability(){
  const biz=CAPS&&CAPS.surfaces&&CAPS.surfaces.business;
  if(!biz)return {known:false,implemented:false,text:'求解能力未知',detail:'未取得 /api/capabilities'};
  const implemented=biz.implemented===true;
  return {known:true,implemented,text:implemented?'求解可用':'求解未执行',detail:String(biz.message||'')};
}
async function loadCapabilities(){
  try{CAPS=await api('capabilities')}
  catch(e){CAPS=null;return null}   // 取不到就明确降级为「能力未知」，不猜
  return CAPS;
}
// 能力面板只读展示：每个 surface 原样来自 /api/capabilities，不在此处补默认值。
function renderCapabilities(){
  const host=$('capabilityBody');if(!host)return;
  if(!CAPS){host.textContent='后端未返回能力自述（/api/capabilities 不可用），界面按「能力未知」处理，不假设支持或不支持。';return}
  const s=CAPS.surfaces||{},grid=s.grid||{},bench=s.benchmark||{},biz=s.business||{};
  const parts=[];
  parts.push('来源：'+Object.entries(CAPS.sources||{}).map(([k,v])=>k+' → '+v).join('；'));
  parts.push('网格：预算上限 '+(grid.max_time_limit_s??'—')+' 秒 · 邻接 '+(grid.adjacency??'—')+' · 最多 '+(grid.max_nodes??'—')+' 节点 / '+(grid.max_cells??'—')+' 格');
  parts.push('欧氏：预算上限 '+(bench.max_time_limit_s??'—')+' 秒 · 实例 '+((bench.instances||[]).join('/')||'—'));
  // message 必须始终展示：implemented=true 时它也可能带重要限定，之前只在 false 分支拼、属信息丢失。
  parts.push('业务：'+(biz.implemented?'已实现求解':'未实现求解')+(biz.message?'（'+String(biz.message)+'）':''));
  const un=CAPS.unsupported||[];
  if(un.length)parts.push('不支持：'+un.map(u=>u.item+(u.evidence?'（依据 '+u.evidence+'）':'')).join('；'));
  host.textContent=parts.join('\n');
}
async function run(fn){if(busy){msg('上一个操作还在进行，请稍候再试。');return}busy=true;$('libraryOpen').disabled=$('librarySave').disabled=true;if($('save'))$('save').disabled=true;renderOverlayButtons();try{await fn()}catch(e){msg(e.message||'操作未完成，请重试。',true,e.code)}finally{busy=false;$('libraryOpen').disabled=$('librarySave').disabled=false;if($('save'))$('save').disabled=false;renderOverlayButtons();renderStatus()}}
function locked(){return Object.keys(layers).filter(k=>layers[k].locked)}
async function command(type,payload){
  let result=await api('command',{command:{command_id:crypto.randomUUID(),type,base_revision:layout().revision,payload},locked:locked()});
  let issue=result.result.issues[0];
  if(issue&&['ZONE_OVERLAP','CELL_CONFLICT','CROP_REQUIRED'].includes(issue.code)){
    if(!await confirmAction(impactPrompt(type,payload,issue))){msg('已取消，未改动任何内容；选区与版本保持原样。');return false}
    if(type==='paint_terrain')payload.outside_zone_policy='clear';
    else if(type==='assign_zone')payload.overlap_policy='replace';
    else if(type==='resize_grid')payload.crop_policy='discard';else payload.overwrite=true;
    return command(type,payload);
  }
  if(issue){msg(issue.message||'操作未完成，请检查选择内容与图层锁定。',true,issue.code);return false}
  accept(result);msg(result.result.applied?'已完成编辑；可一次撤销。':'内容相同，没有产生额外历史。');return true;
}
function valid(c,r){const g=layout().grid;return c>=0&&r>=0&&c<g.columns&&r<g.rows}
function hit(e){const rect=canvas.getBoundingClientRect();const x=(e.clientX-rect.left-panX)/zoom,y=(e.clientY-rect.top-panY)/zoom;const c=Math.floor(x),r=Math.floor(y);return valid(c,r)?{c,r}:null}
function fit(){const g=layout().grid;zoom=Math.min(54,(canvas.clientWidth-90)/g.columns,(canvas.clientHeight-90)/g.rows);zoom=Math.max(1,zoom);panX=(canvas.clientWidth-g.columns*zoom)/2;panY=(canvas.clientHeight-g.rows*zoom)/2;draw()}
function resizeCanvas(){const r=canvas.getBoundingClientRect(),d=devicePixelRatio||1;canvas.width=Math.round(r.width*d);canvas.height=Math.round(r.height*d);ctx.setTransform(d,0,0,d,0,0);lastW=r.width;lastH=r.height;draw()}
function rectKeys(a,b){const out=[];for(let r=Math.min(a.r,b.r);r<=Math.max(a.r,b.r);r++)for(let c=Math.min(a.c,b.c);c<=Math.max(a.c,b.c);c++)out.push(key(c,r));return out}
function stroke(a,b,set){const n=Math.max(Math.abs(b.c-a.c),Math.abs(b.r-a.r),1),size=brushSize();for(let i=0;i<=n;i++){const c=Math.round(a.c+(b.c-a.c)*i/n),r=Math.round(a.r+(b.r-a.r)*i/n);for(let y=0;y<size;y++)for(let x=0;x<size;x++)if(valid(c+x,r+y))set.add(key(c+x,r+y))}}
function targetBlock(at){if(!at||!placing)return [];return placing.records.map(v=>({...v,col:v.col-placing.minC+at.c,row:v.row-placing.minR+at.r}))}
function preview(){if(placing)return targetBlock(hover).map(v=>key(v.col,v.row));if(!drag||drag.pan)return [];return drag.keys?[...drag.keys]:rectKeys(drag.start,drag.last)}
// ---------- 危险操作的页面内确认 ----------
// 目的：确认前用文字列出受影响范围（格数、面积 m²、列/行范围），并在画布上高亮这些格子。
// 语义不变：取消 = 完全不变（选区、布局、版本号都不动）；确认 = 沿用各调用点原有的策略继续。
// 1 格 = 1 m²，所以“格数”与“面积 m²”恒等；范围用闭区间的列/行表示。
const asKey=v=>typeof v==='string'?v:key(v.col,v.row);
const cellsText=n=>`${n} 格 / ${n} m²`;
function keysRange(list){let c0=Infinity,r0=Infinity,c1=-Infinity,r1=-Infinity;for(const k of list){const {col,row}=point(k);if(col<c0)c0=col;if(col>c1)c1=col;if(row<r0)r0=row;if(row>r1)r1=row}return list.length?{c0,r0,c1,r1}:null}
function rangeFacts(list){const r=keysRange(list);return r?[['列范围',`${r.c0} – ${r.c1}（共 ${r.c1-r.c0+1} 列）`],['行范围',`${r.r0} – ${r.r1}（共 ${r.r1-r.r0+1} 行）`]]:[]}
function zoneBreakdown(list){const counts={};for(const k of list){const {col,row}=point(k),name=layout().zones.find(z=>z.id===cell(col,row).zone_id)?.name||'未分区';counts[name]=(counts[name]||0)+1}return Object.entries(counts).map(([name,n])=>`${name}：${cellsText(n)}`)}
// 只平移、不缩放：让受影响范围进入视野，同时不改变“比例 xx%”的读数。
function revealHighlight(list){
  if(!state||!list.length)return;
  const r=keysRange(list);if(!r)return;
  const w=lastW||canvas.clientWidth,h=lastH||canvas.clientHeight;
  if(r.c0>=-panX/zoom+1&&r.c1<=(w-panX)/zoom-2&&r.r0>=-panY/zoom+1&&r.r1<=(h-panY)/zoom-2)return;
  panX=w/2-((r.c0+r.c1+1)/2)*zoom;panY=h/2-((r.r0+r.r1+1)/2)*zoom;
}
function confirmAction(options){
  return new Promise(resolve=>{
    if(confirmSettle)answerConfirm(false); // 同一时刻只保留一个确认框，旧的按取消处理
    $('confirmTitle').textContent=options.title||'请确认';
    $('confirmLead').textContent=options.lead||'';
    $('confirmFacts').replaceChildren(...(options.facts||[]).flatMap(([label,value])=>{const k=document.createElement('span'),v=document.createElement('span');k.className='k';v.className='v';k.textContent=label;v.textContent=value;return[k,v]}));
    $('confirmNotes').replaceChildren(...(options.notes||[]).map(text=>{const p=document.createElement('p');p.textContent='· '+text;return p}));
    $('confirmCode').textContent=options.code||'';
    $('confirmTech').hidden=!options.code;
    $('confirmOk').textContent=options.okText||'确认并继续（Enter）';
    $('confirmCancel').textContent='取消（Esc）';
    highlight=(options.highlight||[]).slice();
    revealHighlight(highlight);draw();
    confirmSettle=ok=>{
      if(!confirmSettle)return;
      confirmSettle=null; // 先清空：Esc 与按钮可能同时到达，只有第一次算数
      highlight=[];if($('confirmDialog').open)$('confirmDialog').close();draw();
      resolve(ok);
    };
    if($('confirmDialog').open)$('confirmDialog').close();
    $('confirmDialog').showModal();$('confirmOk').focus();
  });
}
function answerConfirm(ok){if(confirmSettle)confirmSettle(ok)}
// 本次命令真正会改动的格子；判定与 commands/__init__.py 的同名规则同义（只用于预览说明）。
function changedKeys(type,payload){
  const list=(payload.cells||[]).map(asKey);
  if(type==='paint_terrain'){
    const t=payload.terrain_id;
    return list.filter(k=>{const p=point(k),v=cell(p.col,p.row);return v.terrain_id!==t||(t==='T_OUTSIDE'&&v.zone_id)});
  }
  if(type==='assign_zone'){
    const z=payload.zone_id??null;
    return list.filter(k=>{const p=point(k);return cell(p.col,p.row).zone_id!==z});
  }
  if(type==='resize_grid'){
    const c=payload.columns,r=payload.rows;
    return layout().cells.filter(v=>v.col>=c||v.row>=r).map(v=>key(v.col,v.row));
  }
  if(type==='apply_cell_values'){
    return (payload.cells||[]).filter(v=>{const now=cell(v.col,v.row);return !(now.terrain_id==='T_OUTSIDE'&&!now.zone_id)&&(now.terrain_id!==v.terrain_id||(now.zone_id??null)!==(v.zone_id??null))}).map(v=>key(v.col,v.row));
  }
  if(type==='move_selection'){
    const dc=payload.delta_col||0,dr=payload.delta_row||0;
    return list.filter(k=>{const p=point(k),src=cell(p.col,p.row),t=cell(p.col+dc,p.row+dr);return !(t.terrain_id==='T_OUTSIDE'&&!t.zone_id)&&(t.terrain_id!==src.terrain_id||(t.zone_id??null)!==(src.zone_id??null))}).map(k=>{const p=point(k);return key(p.col+dc,p.row+dr)});
  }
  return list;
}
// 把服务端返回的 issue 翻译成“人话 + 影响范围”，错误码只进“技术详情”折叠区。
function impactPrompt(type,payload,issue){
  let keys=changedKeys(type,payload);
  if(!keys.length&&issue.cells?.length)keys=issue.cells.map(asKey);
  const facts=[],notes=[];
  let title='请确认这次改动',lead='',okText='确认并继续（Enter）';
  if(type==='paint_terrain'){
    const zoned=(payload.cells||[]).map(asKey).filter(k=>{const p=point(k);return cell(p.col,p.row).zone_id});
    title='改为场外会同时清除分区归属';
    okText='清除归属并继续（Enter）';
    lead=`本次会把 ${cellsText(keys.length)} 的地形改为“场外”。其中 ${cellsText(zoned.length)} 已有分区归属，改成场外后会一并清除归属；地形与归属属于同一次改动，可用一次撤销恢复。`;
    facts.push(['改动格数',cellsText(keys.length)],...rangeFacts(keys),['同时清除归属',cellsText(zoned.length)]);
    if(zoned.length)notes.push('会失去归属的分区：'+zoneBreakdown(zoned).join('；'));
  }else if(type==='assign_zone'){
    const name=layout().zones.find(z=>z.id===payload.zone_id)?.name||'所选分区';
    const overlap=keys.filter(k=>{const p=point(k);return cell(p.col,p.row).zone_id});
    const fresh=keys.length-overlap.length;
    title='替换已有的分区归属';
    okText='替换归属并继续（Enter）';
    lead=`有 ${cellsText(overlap.length)} 已经属于其他分区，继续会把这些格子改归「${name}」，原归属被替换${fresh?`；另有 ${cellsText(fresh)} 会从“未分区”划入「${name}」`:''}。地形不变。`;
    facts.push(['替换归属的格数',cellsText(overlap.length)],['本次改动格数',cellsText(keys.length)],...rangeFacts(keys),['目标分区',name]);
    if(overlap.length)notes.push('替换前的归属：'+zoneBreakdown(overlap).join('；'));
  }else if(type==='resize_grid'){
    const lost=(layout().annotations||[]).filter(a=>a.anchor.col>=payload.columns||a.anchor.row>=payload.rows).length;
    title='缩小场地会裁掉已绘内容';
    okText='裁剪并继续（Enter）';
    lead=`新尺寸为 ${payload.columns} 列 × ${payload.rows} 行（${payload.columns*payload.rows} m²）。有 ${cellsText(keys.length)} 超出新范围、会被裁掉${lost?`；另有 ${lost} 个注释越界也会删除`:'；注释不受影响'}。`;
    facts.push(['新尺寸',`${payload.columns} × ${payload.rows} 格`],['裁剪格数',cellsText(keys.length)],...rangeFacts(keys),['裁剪注释',`${lost} 个`]);
  }else{
    title='目标位置已有内容';
    okText='覆盖并继续（Enter）';
    lead=`有 ${cellsText(keys.length)} 的目标位置已有内容。继续会用本次要粘贴/移入的值覆盖它们。`;
    facts.push(['覆盖格数',cellsText(keys.length)],...rangeFacts(keys));
  }
  return {title,lead,facts,notes,highlight:keys,okText,code:[issue.code,issue.message].filter(Boolean).join(' · ')};
}
const FITTING_LAYER_COLORS={architecture:'#3d5362',passage:'#ad571d',track:'#1d6f8a',route:'#406eb1',equipment:'#653695',equipment_points:'#a03a67',annotation:'#566773',other:'#6b8174'};
let overlayLayerVisible=new Map(),overlayPathCache={key:'',paths:new Map()},overlayImageCache={src:'',img:null,ready:false},savedOverlaysList=[];
function hashLayerColor(name){let v=0;for(const c of String(name||''))v=(v*31+c.charCodeAt(0))|0;return `hsl(${Math.abs(v)%360} 52% 38%)`}
function overlayLayerColor(layer){return layer.color||FITTING_LAYER_COLORS[layer.id]||hashLayerColor(layer.name||layer.id)}
function overlayCacheKey(dg){
  const groups=dg?.fitting_layers||[];
  return [dg?.overlay_id||'',dg?.kind||'',dg?.image_overlay?.data_url?.length||0,groups.map(g=>`${g.id}:${(g.paths||[]).length}:${(g.points||[]).length}`).join('|')].join('#');
}
function ensureOverlayImage(imgSpec){
  const src=imgSpec?.data_url||'';
  if(!src){overlayImageCache={src:'',img:null,ready:false};return null;}
  if(overlayImageCache.src===src)return overlayImageCache.ready?overlayImageCache.img:null;
  const img=new Image();
  overlayImageCache={src,img,ready:false};
  img.onload=()=>{if(overlayImageCache.src===src){overlayImageCache.ready=true;draw();}};
  img.src=src;
  return overlayImageCache.ready?img:null;
}
function ensureOverlayPaths(dg){
  const k=overlayCacheKey(dg);
  if(overlayPathCache.key===k)return;
  const map=new Map();
  for(const layer of dg.fitting_layers||[]){
    const p2d=new Path2D();
    let hasSegment=false;
    for(const path of layer.paths||[]){
      const pts=path?.points;
      if(!Array.isArray(pts)||pts.length<2||!pts.every(pt=>Array.isArray(pt)&&pt.length===2&&Number.isFinite(pt[0])&&Number.isFinite(pt[1])))continue;
      p2d.moveTo(pts[0][0],pts[0][1]);
      for(let i=1;i<pts.length;i++)p2d.lineTo(pts[i][0],pts[i][1]);
      hasSegment=true;
    }
    if(hasSegment)map.set(layer.id,p2d);
  }
  overlayPathCache={key:k,paths:map};
}
function drawReferenceGeometry(){
  if($('overlayVisible')&&!$('overlayVisible').checked)return;
  const layers=layout().extensions?.drawing_geometry;
  if(layers?.version!=='1')return;
  ensureOverlayPaths(layers);
  ctx.save();
  ctx.lineJoin='round';
  ctx.lineCap='round';
  ctx.globalAlpha=Math.max(0.1,Math.min(1,Number($('overlayOpacity')?.value||85)/100));
  // 已转成可编辑标记的线由 drawMapMarks 负责绘制，这里跳过，避免重复叠加。
  const promoted=promotedDrawingIds();
  const pending=(lines)=>Array.isArray(lines)?lines.filter(line=>!promoted.has(String(line?.id))):[];
  function drawPaths(paths,color,width,dash=[]){
    ctx.strokeStyle=color;
    ctx.lineWidth=width;
    ctx.setLineDash(dash);
    ctx.beginPath();
    for(const path of Array.isArray(paths)?paths:[]){
      const points=path?.points;
      if(!Array.isArray(points)||points.length<2||!points.every(point=>Array.isArray(point)&&
        point.length===2&&point.every(Number.isFinite)))continue;
      const first=points[0];
      ctx.moveTo(panX+first[0]*zoom,panY+first[1]*zoom);
      for(let i=1;i<points.length;i++){
        const [col,row]=points[i];
        ctx.lineTo(panX+col*zoom,panY+row*zoom);
      }
    }
    ctx.stroke();
  }
  const w=lastW||canvas.clientWidth,h=lastH||canvas.clientHeight;
  const imgSpec=layers.image_overlay;
  if(imgSpec?.data_url&&Array.isArray(imgSpec.bounds_m)&&imgSpec.bounds_m.length===4){
    const img=ensureOverlayImage(imgSpec);
    if(img){
      const [bx,by,bw,bh]=imgSpec.bounds_m;
      const prevSmooth=ctx.imageSmoothingEnabled;
      ctx.imageSmoothingEnabled=zoom<(imgSpec.px_per_m||16);
      ctx.drawImage(img,panX+bx*zoom,panY+by*zoom,bw*zoom,bh*zoom);
      ctx.imageSmoothingEnabled=prevSmooth;
    }
  }
  const showText=$('overlayTextVisible')?.checked&&zoom>=4;
  const textCandidates=[];
  for(const layer of layers.fitting_layers||[]){
    if(overlayLayerVisible.get(layer.id)===false)continue;
    const color=overlayLayerColor(layer);
    const p2d=overlayPathCache.paths.get(layer.id);
    if(p2d){
      ctx.save();
      ctx.translate(panX,panY);
      ctx.scale(zoom,zoom);
      ctx.setLineDash([]);
      ctx.strokeStyle=color;
      ctx.lineWidth=1.25/zoom;
      ctx.stroke(p2d);
      ctx.restore();
    }
    ctx.setLineDash([]);ctx.fillStyle=color;
    for(const pt of layer.points||[]){
      const at=pt?.at;
      if(!Array.isArray(at)||at.length!==2||!Number.isFinite(at[0])||!Number.isFinite(at[1]))continue;
      const sx=panX+at[0]*zoom,sy=panY+at[1]*zoom;
      if(sx<-10||sx>w+10||sy<-10||sy>h+10)continue;
      ctx.beginPath();ctx.arc(sx,sy,2.5,0,Math.PI*2);ctx.fill();
      if(showText&&pt.text&&textCandidates.length<260)textCandidates.push({sx,sy,text:pt.text,color});
    }
  }
  if(textCandidates.length){
    ctx.font='11px Microsoft YaHei';
    const boxes=[];
    for(const cand of textCandidates){
      const tw=ctx.measureText(cand.text).width+6;
      const left=Math.max(0,Math.min(cand.sx+5,w-tw)),top=Math.max(0,cand.sy-16);
      const box={left,top,right:left+tw,bottom:top+15};
      if(boxes.some(b=>box.left<b.right&&b.left<box.right&&box.top<b.bottom&&b.top<box.bottom))continue;
      boxes.push(box);
      ctx.fillStyle='rgba(255,255,255,0.82)';
      ctx.fillRect(left,top,tw,15);
      ctx.fillStyle=cand.color;
      ctx.fillText(cand.text,left+3,top+11);
      if(boxes.length>=160)break;
    }
  }
  if($('referenceWalls').checked)drawPaths(pending(layers.walls),'#374151',1.45);
  if($('referenceRoutes').checked){
    drawPaths(pending(layers.aisle_edges),'#088773',1.15,[4,3]);
    drawPaths(pending(layers.routes),'#b11c72',2.4);
  }
  if($('referenceColumns').checked){
    ctx.setLineDash([]);
    ctx.lineWidth=1;
    ctx.strokeStyle='#bd5a08';
    for(const column of pending(layers.column_candidates)){
      const bounds=column?.bounds;
      if(!Array.isArray(bounds)||bounds.length!==4||!bounds.every(Number.isFinite))continue;
      const [left,top,right,bottom]=bounds;
      const width=Math.max(3,(right-left)*zoom),height=Math.max(3,(bottom-top)*zoom);
      const x=panX+(left+right)*zoom/2-width/2,y=panY+(top+bottom)*zoom/2-height/2;
      ctx.strokeRect(x,y,width,height);
    }
  }
  ctx.restore();
}
function drawDrawingLabels(w,h){
  if(!layers.annotations.visible||!$('drawingLabelsVisible').checked)return;
  const selected=$('drawingLabelList').value;
  const visible=drawingLabels().map(item=>({
    item,x:panX+(item.anchor.col+.5)*zoom,y:panY+(item.anchor.row+.5)*zoom
  })).filter(({x,y})=>x>=0&&x<w&&y>=0&&y<h);
  visible.sort((a,b)=>Number(b.item.id===selected)-Number(a.item.id===selected));
  ctx.save();
  ctx.font='11px Microsoft YaHei';
  const boxes=[];
  for(const {item,x,y} of visible){
    const width=ctx.measureText(item.text).width+8;
    const left=Math.max(0,Math.min(x+7,w-width)),top=Math.max(0,y-20);
    const box={left,top,right:left+width,bottom:top+17,id:item.id};
    if(boxes.some(b=>box.left<b.right&&b.left<box.right&&box.top<b.bottom&&b.top<box.bottom))continue;
    boxes.push(box);
    ctx.fillStyle=item.id===selected?'#dceefb':'#ffffffbc';
    ctx.fillRect(left,top,width,17);
    ctx.fillStyle='#17466a';
    ctx.fillText(item.text,left+4,top+12);
  }
  for(const {item,x,y} of visible){
    const radius=item.id===selected?6:Math.max(2,Math.min(3.5,zoom*.45));
    drawingLabelHits.push({left:x-radius,top:y-radius,right:x+radius,bottom:y+radius,id:item.id});
    ctx.beginPath();
    ctx.arc(x,y,radius,0,2*Math.PI);
    ctx.fillStyle=item.reference?'#17669b':item.kind==='workstation'?'#a14319':'#167568';
    ctx.fill();
    ctx.strokeStyle='#fff';
    ctx.lineWidth=1;
    ctx.stroke();
  }
  drawingLabelHits.push(...boxes);
  ctx.restore();
}
function draw(){if(!state)return;const w=lastW||canvas.clientWidth,h=lastH||canvas.clientHeight,g=layout().grid;ctx.clearRect(0,0,w,h);ctx.fillStyle='#e9eeea';ctx.fillRect(0,0,w,h);
  const types=Object.fromEntries(layout().terrain_types.map(t=>[t.id,t])),zones=Object.fromEntries(layout().zones.map(z=>[z.id,z]));
  const c0=Math.max(0,Math.floor(-panX/zoom)),r0=Math.max(0,Math.floor(-panY/zoom)),c1=Math.min(g.columns,Math.ceil((w-panX)/zoom)),r1=Math.min(g.rows,Math.ceil((h-panY)/zoom));
  ctx.fillStyle='#fff';ctx.fillRect(panX,panY,g.columns*zoom,g.rows*zoom);
  for(let r=r0;r<r1;r++)for(let c=c0;c<c1;c++){const v=cell(c,r),x=panX+c*zoom,y=panY+r*zoom;
    if(layers.terrain.visible){ctx.fillStyle=types[v.terrain_id].color;ctx.fillRect(x,y,zoom,zoom)}
    if(layers.zones.visible&&v.zone_id){ctx.globalAlpha=.38;ctx.fillStyle=zones[v.zone_id].color;ctx.fillRect(x,y,zoom,zoom);ctx.globalAlpha=1;ctx.strokeStyle=zones[v.zone_id].color;ctx.lineWidth=2;ctx.beginPath();if(cell(c-1,r).zone_id!==v.zone_id){ctx.moveTo(x,y);ctx.lineTo(x,y+zoom)}if(cell(c+1,r).zone_id!==v.zone_id){ctx.moveTo(x+zoom,y);ctx.lineTo(x+zoom,y+zoom)}if(cell(c,r-1).zone_id!==v.zone_id){ctx.moveTo(x,y);ctx.lineTo(x+zoom,y)}if(cell(c,r+1).zone_id!==v.zone_id){ctx.moveTo(x,y+zoom);ctx.lineTo(x+zoom,y+zoom)}ctx.stroke()}
  }
  if(zoom>=8){ctx.strokeStyle='#607d6c30';ctx.lineWidth=.6;ctx.beginPath();for(let c=c0;c<=c1;c++){ctx.moveTo(panX+c*zoom,panY+r0*zoom);ctx.lineTo(panX+c*zoom,panY+r1*zoom)}for(let r=r0;r<=r1;r++){ctx.moveTo(panX+c0*zoom,panY+r*zoom);ctx.lineTo(panX+c1*zoom,panY+r*zoom)}ctx.stroke()}
  if(layers.zones.visible&&zoom>=10){for(const z of layout().zones){const first=layout().cells.find(c=>c.zone_id===z.id);if(first){const x=panX+first.col*zoom+3,y=panY+first.row*zoom+3;ctx.font='11px Microsoft YaHei';const tw=ctx.measureText(z.name).width;ctx.fillStyle='#ffffffdd';ctx.fillRect(x,y,tw+8,17);ctx.fillStyle='#334d40';ctx.fillText(z.name,x+4,y+12)}}}
  drawingLabelHits=[];
  if(mode==='draw'){
    drawReferenceGeometry();
    drawMapMarks();
    drawDrawingLabels(w,h);
  }
  const overlay=(list,color)=>{ctx.fillStyle=color;for(const k of list){const {col,row}=point(k);if(col<c0||col>=c1||row<r0||row>=r1)continue;ctx.fillRect(panX+col*zoom+1,panY+row*zoom+1,Math.max(1,zoom-2),Math.max(1,zoom-2))}};
  overlay(selection,'#047a8750');const pv=preview();overlay(pv,'#158a6560');
  // 危险操作确认前的受影响格高亮（与选区/预览同一套 overlay 画法，颜色更醒目并加描边）。
  if(highlight.length){overlay(highlight,'#d1492f70');ctx.strokeStyle='#a5341b';ctx.lineWidth=1.5;for(const k of highlight){const {col,row}=point(k);if(col<c0||col>=c1||row<r0||row>=r1)continue;ctx.strokeRect(panX+col*zoom+.5,panY+row*zoom+.5,Math.max(1,zoom-1),Math.max(1,zoom-1))}}
  // 业务模式下画业务位置/资源的接入格标记（绘图模式不画，保持既有绘制与断言不受影响）。
  if(mode==='biz'&&BIZ.scenario)for(const o of BIZ.scenario.objects||[])for(const a of o.access_points||[]){if(a.col<c0||a.col>=c1||a.row<r0||a.row>=r1)continue;const x=panX+(a.col+.5)*zoom,y=panY+(a.row+.5)*zoom;ctx.beginPath();ctx.arc(x,y,Math.max(3,Math.min(9,zoom*.26)),0,6.2832);ctx.fillStyle='#1f6f9c';ctx.fill();ctx.strokeStyle='#ffffff';ctx.lineWidth=1.5;ctx.stroke()}
  // 拖动中持续读数：矩形/框选给出 列×行、格数与 m²；笔刷/橡皮给出笔刷边长、格数与 m²（1 格 = 1 m²）。
  if(drag&&!drag.pan){const keys=drag.keys?[...drag.keys]:rectKeys(drag.start,drag.last),count=keys.length,bc0=Math.min(drag.start.c,drag.last.c),br0=Math.min(drag.start.r,drag.last.r),bc1=Math.max(drag.start.c,drag.last.c),br1=Math.max(drag.start.r,drag.last.r),label=(tool==='brush'||tool==='erase'?`笔刷 ${brushSize()}×${brushSize()}　`:`${bc1-bc0+1} 列 × ${br1-br0+1} 行　`)+`${count} 格 / ${count} m²`;ctx.font='12px Microsoft YaHei';const tw=ctx.measureText(label).width,bx=Math.max(6,Math.min(panX+bc0*zoom,w-tw-18)),by=Math.max(22,panY+br0*zoom-24);ctx.fillStyle='#0f3d3ae8';ctx.fillRect(bx,by,tw+14,20);ctx.fillStyle='#fff';ctx.fillText(label,bx+7,by+14)}
  if(placing&&hover){for(const v of targetBlock(hover)){ctx.strokeStyle=!valid(v.col,v.row)?'#df4747':cell(v.col,v.row).terrain_id!=='T_OUTSIDE'?'#dc9a25':'#128375';ctx.lineWidth=2;ctx.strokeRect(panX+v.col*zoom,panY+v.row*zoom,zoom,zoom)}}
  if(hover&&(tool==='brush'||tool==='erase')){
    // 预览只画会被提交的有效格：与 stroke() 的 valid() 裁剪一致（贴边时自动缩短），低缩放也不会出现负尺寸。
    const size=brushSize(),g=layout().grid,cA=hover.c,cB=Math.min(g.columns,hover.c+size),rA=hover.r,rB=Math.min(g.rows,hover.r+size);
    if(cB>cA&&rB>rA){ctx.save();ctx.strokeStyle='#128375';ctx.lineWidth=2;ctx.setLineDash([6,3]);ctx.strokeRect(panX+cA*zoom+1,panY+rA*zoom+1,Math.max(1,(cB-cA)*zoom-2),Math.max(1,(rB-rA)*zoom-2));ctx.restore()}
  }
  else if(hover){ctx.strokeStyle='#195f60';ctx.lineWidth=2;ctx.strokeRect(panX+hover.c*zoom,panY+hover.r*zoom,zoom,zoom)}
  ctx.strokeStyle='#869f8e';ctx.lineWidth=1;ctx.strokeRect(panX,panY,g.columns*zoom,g.rows*zoom);
  ctx.fillStyle='#698274';ctx.font='10px Segoe UI';const step=Math.max(1,Math.ceil(30/zoom));for(let c=Math.ceil(c0/step)*step;c<c1;c+=step)ctx.fillText(c,panX+c*zoom+3,Math.max(12,panY-9));for(let r=Math.ceil(r0/step)*step;r<r1;r+=step)ctx.fillText(r,Math.max(3,panX-26),panY+r*zoom+12);
  const scaleCells=Math.max(1,Math.round(70/zoom));ctx.fillStyle='#547262';ctx.fillRect(w-110,h-40,scaleCells*zoom,2);ctx.fillText(`${scaleCells} m`,w-110,h-48);$('zoomLabel').textContent='比例 '+zoomPercent()+'%';$('zoomLabel').title='显示比例基准：100% 时 1 格 = '+ZOOM_BASE+' 屏幕像素（当前约 '+Math.round(zoom)+' px/格）。1 格始终为 1 m × 1 m。';renderStatus();
}
function renderStatus(){if(!state)return;const inDb=state.path&&state.path.startsWith('dbmap:');$('status').textContent=`${busy?'处理中 · ':''}${channel==='terrain'?'地形':'分区'} / ${TOOL_NAMES[tool]||tool}　|　选区 ${selection.size} m²　|　版本 ${layout().revision}　|　${state.dirty?'● 未保存':'✓ 已保存'}${inDb?'　|　地图库已绑定':'　|　未存入地图库（点顶部「存入地图库」供排产/参数选用）'}`;$('undo').disabled=!state.can_undo||busy;$('redo').disabled=!state.can_redo||busy}
function renderPanels(){const l=layout(),g=l.grid;$('projectTitle').textContent=state.project.name;$('gridInfo').textContent=`${g.columns} × ${g.rows} 格　/　画布 ${g.columns*g.rows} m²`;
  const reference=$('drawingReferencePanel');
  reference.hidden=false;
  renderDrawingReference();
  renderFittingLayers();
  $('terrains').replaceChildren(...l.terrain_types.map(t=>{const b=document.createElement('button');b.className='terrain'+(terrain===t.id?' active':'');const s=document.createElement('span');s.className='swatch';s.style.background=t.color;b.append(s,document.createTextNode(t.name));b.onclick=()=>{terrain=t.id;setChannel('terrain');renderPanels()};return b}));
  if(!l.zones.some(z=>z.id===zone))zone=l.zones[0]?.id||'';
  $('zoneList').replaceChildren(...l.zones.map(z=>{const o=document.createElement('option');o.value=z.id;o.textContent=z.name;return o}));$('zoneList').value=zone;zoneFields();renderDrawingLabels();renderMarkPanel();renderStatus();
}
function drawMapMarks(){
  if(!layers.annotations.visible)return;
  const shown=$('marksVisible').checked;
  if(!shown&&!markDraft)return;
  ctx.save();
  ctx.lineJoin='round';ctx.lineCap='round';
  function trace(points,color,width,dash=[8,5]){
    if(!points.length)return;
    ctx.setLineDash(dash);ctx.strokeStyle=color;ctx.lineWidth=width;ctx.beginPath();
    points.forEach(({col,row},i)=>{
      const x=panX+(col+.5)*zoom,y=panY+(row+.5)*zoom;
      if(i)ctx.lineTo(x,y);else ctx.moveTo(x,y);
    });
    ctx.stroke();
  }
  if(shown)for(const mark of mapMarks()){
    if(mark.id===markDraft?.id)continue;
    const active=mark.id===activeMarkId;
    // CAD 来源的标记画实线，与手绘虚线的默认样式区分；两者都可选中编辑。
    trace(mark.points,active?'#1e40af':'#4f46e5',active?3.5:2.4,mark.source?[]:[8,5]);
    const {col,row}=mark.points[0];
    const x=panX+(col+.5)*zoom+6,y=panY+(row+.5)*zoom-5;
    ctx.font='12px Microsoft YaHei';ctx.fillStyle='#ffffffeb';
    ctx.fillRect(x-3,y-13,ctx.measureText(mark.name).width+6,17);
    ctx.fillStyle='#312e81';ctx.fillText(mark.name,x,y);
  }
  if(markDraft){
    const points=markDraft.points;
    trace(points,'#1e40af',2.8);
    if(points.length&&hover)trace([points.at(-1),{col:hover.c,row:hover.r}],'#64748b',1.7);
    ctx.fillStyle='#1e40af';
    for(const {col,row} of points){ctx.beginPath();ctx.arc(panX+(col+.5)*zoom,panY+(row+.5)*zoom,3,0,Math.PI*2);ctx.fill()}
  }
  ctx.restore();
}
function renderDrawingReference(){
  const conversion=drawingConversion(),button=$('promoteDrawing');
  if(!button)return;
  const available=conversion.available===true;
  button.hidden=!available;
  const canEdit=state?.map_marks_supported===true;
  button.disabled=!available||!canEdit||conversion.pending<=0||layers.annotations.locked;
  const clickable=available&&canEdit&&conversion.pending>0&&!layers.annotations.locked;
  button.textContent=conversion.pending>0?`转为可编辑标记（${conversion.pending} 条）`:'CAD 对照线已全部可编辑';
  const hint=$('referenceHint');
  if(hint){
    const roles=(conversion.roles||[]).map(role=>`${role.label} ${role.total}（待转 ${role.pending}）`).join('、');
    hint.textContent=conversion.pending>0
      ?`CAD 对照线本身只读；已转 ${conversion.promoted} 条。可转：${roles}。转换后按 1 米格取整并保留原图层与句柄。`
      :`CAD 对照线共转出 ${conversion.promoted} 条可编辑标记（${roles}）。原对照快照仍可回查。`;
  }
  button.title='把 CAD 路线、通道边线与墙线折算成 1 米格的可编辑标记；原对照线只读保留。';
}
function renderMarkPanel(){
  const marks=mapMarks(),selected=marks.find(mark=>mark.id===activeMarkId);
  if(!selected)activeMarkId='';
  const canEdit=state.map_marks_supported===true;
  $('startMark').hidden=!canEdit;
  $('markPanel').hidden=false;
  $('markList').replaceChildren(new Option('选择已保存的标记',''),...marks.map(mark=>new Option(mark.name,mark.id)));
  $('markList').value=activeMarkId;
  if(!markDraft)$('markName').value=selected?.name||'';
  $('markName').disabled=!canEdit||(!markDraft&&!selected);
  $('saveMark').disabled=!canEdit||(markDraft?markDraft.points.length<2:!selected);
  $('redrawMark').disabled=!canEdit||!selected||!!markDraft;
  $('deleteMark').disabled=!canEdit||!selected||!!markDraft;
  $('markVertex').replaceChildren(...(selected?.points||[]).map(({col,row},i)=>new Option(`点 ${i+1} · ${col},${row}`,i)));
  $('moveMarkVertex').disabled=!selected||!!markDraft||!canEdit;
  $('saveMark').textContent=markDraft?'完成标记':'保存名称';
  $('markHint').textContent=markDraft
    ?`逐点点击画布，已选 ${markDraft.points.length} 个节点。Enter 完成，Esc 取消。`
    :'选中一条标记可定位、改名、重画或删除。手绘虚线随项目保存。';
}
function startMark(mark=null){
  markDraft={id:mark?.id||null,points:[]};
  activeMarkId=mark?.id||'';
  $('markName').value=mark?.name||'';
  $('marksVisible').checked=true;
}
function addMarkPoint(p){
  if(!markDraft){msg('请点击「新画虚线标记」或「重画」开始绘制。');return}
  if(markDraft.points.length>=500){msg('一条标记最多 500 个节点。',true);return}
  const last=markDraft.points.at(-1);
  if(last?.col===p.c&&last.row===p.r)return;
  markDraft.points.push({col:p.c,row:p.r});
  renderMarkPanel();draw();
}
$('marksVisible').onchange=()=>draw();
$('markList').onchange=()=>{
  markDraft=null;
  activeMarkId=$('markList').value;
  $('drawingLabelList').value=activeMarkId?markPrefix+activeMarkId:'';
  annotationDraft=null;annotationPlacing=false;renderAnnotationEditor();
  const mark=mapMarks().find(item=>item.id===activeMarkId);
  $('markName').value=mark?.name||'';
  if(mark){
    const {col,row}=mark.points[0];
    $('marksVisible').checked=true;
    panX=canvas.clientWidth/2-(col+.5)*zoom;
    panY=canvas.clientHeight/2-(row+.5)*zoom;
  }
  renderMarkPanel();draw();
};
$('saveMark').onclick=()=>run(async()=>{
  const original=mapMarks().find(mark=>mark.id===activeMarkId);
  const points=markDraft?.points||original?.points;
  if(!points||points.length<2)return;
  const id=markDraft?.id||original?.id||crypto.randomUUID();
  const name=$('markName').value.trim()||original?.name||'虚线标记';
  if(await command('upsert_map_mark',{mark:{id,name,points}})){
    markDraft=null;activeMarkId=id;$('markName').value=name;
    renderDrawingLabels();$('drawingLabelList').value=markPrefix+id;
    renderMarkPanel();draw();msg('已保存虚线标记，可撤销。');
  }
});
$('redrawMark').onclick=()=>{
  const mark=mapMarks().find(item=>item.id===activeMarkId);
  if(!mark)return;
  setTool('mark');startMark(mark);renderMarkPanel();draw();
};
$('deleteMark').onclick=()=>run(async()=>{
  if(activeMarkId&&await command('delete_map_mark',{mark_id:activeMarkId})){
    activeMarkId='';$('markName').value='';renderMarkPanel();draw();msg('已删除虚线标记，可撤销。');
  }
});
function renderDrawingLabels(){
  const labels=drawingLabels(),list=$('drawingLabelList'),selected=list.value;
  const marks=mapMarks();
  const groups=new Map();
  const query=$('annotationSearch').value.trim().toLowerCase();
  for(const item of labels){
    const title=annotationKinds[item.kind]||'其他标注';
    if(![title,item.text,item.source_ref,item.id].join(' ').toLowerCase().includes(query)&&item.id!==selected)continue;
    if(!groups.has(title))groups.set(title,[]);
    groups.get(title).push(new Option(`${item.text} · ${item.anchor.col},${item.anchor.row}`,item.id));
  }
  const visibleMarks=marks.filter(mark=>('手绘虚线 '+mark.name).toLowerCase().includes(query)||markPrefix+mark.id===selected);
  if(visibleMarks.length)groups.set('手绘虚线',visibleMarks.map(mark=>new Option(mark.name,markPrefix+mark.id)));
  const visibleCount=[...groups.values()].reduce((count,options)=>count+options.length,0);
  $('drawingLabelCount').textContent=query?`标注清单（${visibleCount} / ${labels.length+marks.length}）`
    :`标注清单（${visibleCount}）`;
  list.replaceChildren(new Option('请选择标注',''),...[...groups].map(([title,options])=>{
    const group=document.createElement('optgroup');group.label=title;group.append(...options);return group;
  }));
  list.value=[...list.options].some(option=>option.value===selected)?selected:'';
  renderAnnotationEditor();
}
$('annotationSearch').oninput=()=>{if(state)renderDrawingLabels()};
function selectedAnnotation(){return drawingLabels().find(item=>item.id===$('drawingLabelList').value)}
function centerOn({col,row}){
  zoom=Math.max(zoom,12);
  panX=canvas.clientWidth/2-(col+.5)*zoom;panY=canvas.clientHeight/2-(row+.5)*zoom;
  draw();
}
function renderAnnotationEditor(reset=false){
  const selected=selectedAnnotation(),item=annotationDraft||(selected?.reference?null:selected);
  $('drawingLabelSource').textContent=selected?.source_ref
    ?(selected.reference?'CAD 参考，只读 · ':'图纸来源 · ')+selected.source_ref
    :selected?.reference?'CAD 参考，只读':'';
  $('promoteLabel').hidden=!selected?.reference||!!annotationDraft;
  $('annotationEditor').hidden=!item;
  if(!item)return;
  if(reset){$('annotationName').value=item.text||'';$('annotationKind').value=item.kind||'note'}
  $('annotationAnchor').textContent=item.anchor?`格位 ${item.anchor.col}, ${item.anchor.row}`:'请在画布上点选格位';
  $('saveAnnotation').disabled=!item.anchor||layers.annotations.locked;
  $('deleteAnnotation').hidden=!selected||selected.reference;
}
function beginAnnotation(kind,from=null){
  if(layers.annotations.locked)return msg('请先解锁标注图层',true);
  if(!from)$('drawingLabelList').value='';
  setTool('annotation');$('annotationTools').open=true;
  annotationDraft={id:crypto.randomUUID(),kind,text:from?.text||'',anchor:from?.anchor};
  $('drawingLabelsVisible').checked=true;draw();
  if(from?.source_ref)annotationDraft.source_ref=from.source_ref;
  annotationPlacing=!from;
  renderAnnotationEditor(true);msg(from?'核对名称和格位后保存工位。':'在画布上点选格位，再填写名称并保存。');
}
$('drawingLabelsVisible').onchange=()=>draw();
for(const id of ['referenceRoutes','referenceColumns','referenceWalls'])$(id).onchange=()=>draw();
$('drawingLabelList').onchange=()=>{
  annotationDraft=null;annotationPlacing=false;markMoving=-1;markDraft=null;
  const id=$('drawingLabelList').value;
  if(id.startsWith(markPrefix)){
    $('markList').value=id.slice(markPrefix.length);$('markList').onchange();return;
  }
  activeMarkId='';renderMarkPanel();
  const item=selectedAnnotation();renderAnnotationEditor(true);
  if(item){
    $('drawingLabelsVisible').checked=true;
    centerOn(item.anchor);
  }
  draw();
};
$('newWorkstation').onclick=()=>beginAnnotation('workstation');
$('newAccess').onclick=()=>beginAnnotation('access_point');
$('promoteLabel').onclick=()=>beginAnnotation('workstation',selectedAnnotation());
$('promoteDrawing').onclick=()=>run(async()=>{
  const conversion=drawingConversion();
  if(!conversion.available||conversion.pending<=0)return msg('当前没有可转换的 CAD 对照线。');
  if(layers.annotations.locked)return msg('请先解锁标注图层',true);
  const roles=(conversion.roles||[]).filter(role=>role.pending>0);
  const before=mapMarks().length;
  if(await command('promote_drawing_geometry',{roles:roles.map(role=>role.role)})){
    const marks=mapMarks(),added=marks.length-before;
    const last=marks.at(-1);
    if(last){activeMarkId=last.id;markDraft=null;$('marksVisible').checked=true;
      $('drawingLabelList').value=markPrefix+last.id;
      const {col,row}=last.points[0];panX=canvas.clientWidth/2-(col+.5)*zoom;panY=canvas.clientHeight/2-(row+.5)*zoom;}
    renderDrawingLabels();renderMarkPanel();renderDrawingReference();draw();
    msg(`已把 ${added} 条 CAD 对照线转为可编辑标记；可改名、移动折点或删除，撤销一次即可整体回退。`);
  }
});
$('moveAnnotation').onclick=()=>{
  const item=annotationDraft||selectedAnnotation();
  if(!item||layers.annotations.locked)return;
  const draft={...item,text:$('annotationName').value,kind:$('annotationKind').value};
  setTool('annotation');annotationDraft=draft;annotationPlacing=true;renderAnnotationEditor();
  msg('在画布上点选新格位，再保存。');
};
$('saveAnnotation').onclick=()=>run(async()=>{
  const item=annotationDraft||selectedAnnotation();
  const name=$('annotationName').value.trim();
  if(!item?.anchor||!name)return msg('请填写名称并选择格位',true);
  const {reference,...annotation}=item;
  annotation.text=name;annotation.kind=$('annotationKind').value;
  if(await command('upsert_annotation',{annotation})){
    annotationDraft=null;annotationPlacing=false;$('annotationSearch').value='';renderDrawingLabels();
    $('drawingLabelList').value=annotation.id;$('drawingLabelList').onchange();
  }
});
$('deleteAnnotation').onclick=()=>run(async()=>{
  const item=selectedAnnotation();
  if(item&&!item.reference&&await command('delete_annotation',{annotation_id:item.id})){
    annotationDraft=null;annotationPlacing=false;renderDrawingLabels();draw();
  }
});
$('moveMarkVertex').onclick=()=>{
  const index=Number($('markVertex').value);
  setTool('annotation');markMoving=index;
  msg('在画布上点选折点的新格位。');
};
function hitMark(x,y){
  if(!layers.annotations.visible||!$('marksVisible').checked)return;
  return mapMarks().find(mark=>mark.points.some((a,i)=>{
    if(!i)return false;
    const b=mark.points[i-1],dx=a.col-b.col,dy=a.row-b.row;
    const px=(x-panX)/zoom-b.col-.5,py=(y-panY)/zoom-b.row-.5;
    const t=Math.max(0,Math.min(1,(px*dx+py*dy)/(dx*dx+dy*dy||1)));
    return Math.hypot(px-t*dx,py-t*dy)*zoom<=5;
  }));
}
function zoneFields(){const z=layout().zones.find(z=>z.id===zone);$('zoneName').value=z?.name||'';$('zoneCategory').value=z?.category||'other';$('zoneColor').value=z?.color||'#e8b04b';$('zoneNote').value=z?.note||'';zoneStats()}
function distribution(counts,objects){return Object.entries(counts).map(([id,n])=>`${objects.find(o=>o.id===id)?.name||'未分区'}：${n} m²`).join('\n')}
function zoneStats(){const members=layout().cells.filter(c=>c.zone_id===zone),counts={};for(const v of members)counts[v.terrain_id]=(counts[v.terrain_id]||0)+1;$('zoneStats').textContent=zone?`覆盖总面积：${members.length} m²\n${distribution(counts,layout().terrain_types)}`:'先新建一个分区';}
let summarySeq=0;
async function summarize(){const seq=++summarySeq;if(!selection.size){$('selection').textContent='尚未选择';return}try{const s=await api('inspect',{cells:selectedCells()});if(seq!==summarySeq)return;$('selection').textContent=`${s.cell_count} 格 / ${s.area_m2} m²\n${distribution(s.terrain_counts,layout().terrain_types)}\n${distribution(s.zone_counts,layout().zones)}`}catch(e){msg(e.message,true)}}
function inspect(p){if(!p){$('position').textContent='画布外（无有效格子）';return}const v=cell(p.c,p.r),l=layout();$('position').textContent=`列 col = ${p.c}　行 row = ${p.r}\n米范围 [${p.c},${p.c+1}) × [${p.r},${p.r+1})\n中心 (${p.c+.5}, ${p.r+.5}) m\n地形：${l.terrain_types.find(t=>t.id===v.terrain_id).name}\n分区：${l.zones.find(z=>z.id===v.zone_id)?.name||'未分区'}`}
function setTool(t){if(t==='mark'&&!state?.map_marks_supported)return;tool=t;placing=null;drag=null;markDraft=null;annotationDraft=null;annotationPlacing=false;markMoving=-1;if(t==='mark'){startMark();$('annotationTools').open=true}document.querySelectorAll('[data-tool]').forEach(b=>b.classList.toggle('active',b.dataset.tool===t));canvas.style.cursor=t==='pan'?'grab':'crosshair';if(state){renderMarkPanel();renderAnnotationEditor(true)}draw()}
function setChannel(c){channel=c;document.querySelectorAll('[data-channel]').forEach(b=>b.classList.toggle('active',b.dataset.channel===c));draw()}
async function paint(list,erase=false){if(channel==='terrain')return command('paint_terrain',{cells:list,terrain_id:erase?'T_OUTSIDE':terrain,outside_zone_policy:'reject'});if(!erase&&!zone){msg('请先创建或选择分区',true);return false}return command('assign_zone',{cells:list,zone_id:erase?null:zone,overlap_policy:'reject'})}
canvas.addEventListener('pointerdown',e=>{if(busy||e.button===2)return;canvas.focus({preventScroll:true});const p=hit(e);if(e.button===1||(mode==='draw'&&tool==='pan')){e.preventDefault();canvas.setPointerCapture(e.pointerId);drag={pan:true,x:e.clientX,y:e.clientY,px:panX,py:panY};return}if(mode==='biz'){if(p&&bizPlacing)run(()=>setBizCell(p));return}
  if(tool==='mark'){if(p)addMarkPoint(p);return}
  const rect=canvas.getBoundingClientRect(),x=e.clientX-rect.left,y=e.clientY-rect.top;
  if(tool==='annotation'){
    if(p&&markMoving>=0){
      const mark=mapMarks().find(item=>item.id===activeMarkId),index=markMoving;
      markMoving=-1;
      if(mark)run(()=>command('upsert_map_mark',{mark:{...mark,points:mark.points.map((point,i)=>i===index?{col:p.c,row:p.r}:point)}}));
      return;
    }
    if(p&&annotationPlacing&&annotationDraft){
      annotationDraft.anchor={col:p.c,row:p.r};annotationPlacing=false;renderAnnotationEditor();
      $('annotationName').focus();return;
    }
    const label=drawingLabelHits.find(b=>x>=b.left&&x<=b.right&&y>=b.top&&y<=b.bottom);
    const mark=label?null:hitMark(x,y);
    if(label||mark){
      $('annotationTools').open=true;
      $('drawingLabelList').value=label?label.id:markPrefix+mark.id;
      $('drawingLabelList').onchange();
    }
    return;
  }
  if(!p)return;
  if(placing){run(async()=>{const target=targetBlock(p);if(target.some(v=>!valid(v.col,v.row))){msg('目标越界，请移动预览到场地内；未修改数据。',true);return}const block=placing;const ok=await command(block.mode==='move'?'move_selection':'apply_cell_values',block.mode==='move'?{cells:block.records.map(v=>({col:v.col,row:v.row})),delta_col:p.c-block.minC,delta_row:p.r-block.minR,overwrite:false}:{cells:target,overwrite:false});if(ok){placing=null;selection=new Set(target.map(v=>key(v.col,v.row)));summarize();draw()}});return}
  if(tool==='fill'){run(async()=>{const res=await api('connected',{start:[p.c,p.r],channel});await paint(res.cells)});return}
  canvas.setPointerCapture(e.pointerId);drag={start:p,last:p,append:e.shiftKey};if(['brush','erase'].includes(tool)){drag.keys=new Set();stroke(p,p,drag.keys)}draw();
});
canvas.addEventListener('pointermove',e=>{hover=hit(e);inspect(hover);if(drag?.pan){panX=drag.px+e.clientX-drag.x;panY=drag.py+e.clientY-drag.y}else if(drag&&hover){if(drag.keys)stroke(drag.last,hover,drag.keys);drag.last=hover}draw();if(drag&&!drag.pan)msg(`预览 ${preview().length} 格 / ${preview().length} m²；松开提交，Esc 取消。${channel==='terrain'&&(tool==='erase'||terrain==='T_OUTSIDE')?' 设为场外将同时清除已有分区，提交时确认。':''}`)});
canvas.addEventListener('pointerup',e=>{if(!drag)return;const d=drag;drag=null;if(d.pan){draw();return}const keys=d.keys?[...d.keys]:rectKeys(d.start,d.last);if(tool==='select'){selection=d.append?new Set([...selection,...keys]):new Set(keys);summarize();draw();return}run(async()=>{const ok=await paint(keys.map(point),tool==='erase');if(!ok)return;/* 取消/拒绝/失败：不动选区、不动布局 */if(tool==='rectangle'){selection=new Set(keys);summarize()}msg(`已提交 ${keys.length} 格 / ${keys.length} m²；可一次撤销。`)});draw()});
canvas.addEventListener('pointercancel',()=>{drag=null;draw()});canvas.addEventListener('contextmenu',e=>e.preventDefault());
function changeZoom(f,x=canvas.clientWidth/2,y=canvas.clientHeight/2){const old=zoom;zoom=Math.min(100,Math.max(1,zoom*f));panX=x-(x-panX)*zoom/old;panY=y-(y-panY)*zoom/old;draw()}
canvas.addEventListener('wheel',e=>{e.preventDefault();const r=canvas.getBoundingClientRect();changeZoom(e.deltaY<0?1.15:1/1.15,e.clientX-r.left,e.clientY-r.top)},{passive:false});
document.querySelectorAll('[data-tool]').forEach(b=>b.onclick=()=>setTool(b.dataset.tool));document.querySelectorAll('[data-channel]').forEach(b=>b.onclick=()=>setChannel(b.dataset.channel));
$('brushSize').addEventListener('input',brushHint);$('brushSize').addEventListener('change',normalizeBrushInput);normalizeBrushInput();
for(const [id,name] of [['terrain','地形'],['zones','分区'],['annotations','标注']]){const row=document.createElement('div');row.className='layer';row.append(document.createTextNode(name));for(const [prop,text] of [['visible','显示'],['locked','锁定']]){const label=document.createElement('label'),input=document.createElement('input');input.type='checkbox';input.id=id+'_'+prop;input.checked=layers[id][prop];input.onchange=()=>{layers[id][prop]=input.checked;if(state&&id==='annotations'){renderAnnotationEditor();renderDrawingReference();renderOverlayButtons()}draw()};label.append(input,document.createTextNode(text));row.append(label)}$('layers').append(row)}
function resetUI(){selection.clear();clipboard=null;placing=null;drag=null;hover=null;highlight=[];activeMarkId='';$('markName').value='';$('marksVisible').checked=true;setTool('brush');setChannel('terrain');fit()}
// 放弃未保存内容：页面内确认，列出当前场地规模与被替换的已记录内容。
async function mayDiscard(){
  if(!state||!state.dirty)return true;
  const l=layout(),g=l.grid,recorded=l.cells.map(v=>key(v.col,v.row));
  return confirmAction({title:'当前有未保存内容',
    lead:`继续将替换当前场地「${state.project.name}」；未保存的改动会丢失，且无法恢复。`,
    facts:[['当前场地',`${g.columns} × ${g.rows} 格 / ${g.columns*g.rows} m²`],['已记录内容',cellsText(recorded.length)],['当前版本',`第 ${l.revision} 版`]],
    highlight:recorded,okText:'放弃改动并继续（Enter）'});
}
$('new').onclick=()=>run(async()=>{if(!await mayDiscard())return msg('已取消，当前场地保持不变。');$('newDialog').showModal()});
$('newSubmit').onclick=e=>{e.preventDefault();if(!$('newDialog').querySelector('form').reportValidity())return;run(async()=>{accept(await api('new',{name:$('newName').value,columns:Number($('newCols').value),rows:Number($('newRows').value)}));$('newDialog').close();resetUI();msg('已新建空白场地。选择地面笔刷或一键铺满地面。')})};
$('example').onclick=()=>run(async()=>{if(!await mayDiscard())return msg('已取消，当前场地保持不变。');accept(await api('example'));resetUI();msg('已载入可编辑样例。建议另存一份继续试画。')});
$('groundAll').onclick=()=>run(async()=>{
  const g=layout().grid,total=g.columns*g.rows,all=rectKeys({c:0,r:0},{c:g.columns-1,r:g.rows-1}),changed=all.filter(k=>{const p=point(k);return cell(p.col,p.row).terrain_id!=='T_GROUND'});
  const ok=await confirmAction({title:'一键铺满地面',
    lead:`将把全场地 ${cellsText(total)} 的地形设为“地面”；已经划分的分区归属保留不变。`,
    facts:[['场地格数',cellsText(total)],['本次会改变',cellsText(changed.length)],...rangeFacts(changed),['分区归属','保留，不受影响']],
    highlight:changed,okText:'铺满地面（Enter）'});
  if(!ok)return msg('已取消，未改动任何内容。');
  await command('paint_terrain',{cells:all.map(point),terrain_id:'T_GROUND',outside_zone_policy:'reject'});
});
$('open').onclick=()=>{if(!busy){$('file').value='';$('file').click()}};
$('file').onchange=()=>run(async()=>{const f=$('file').files[0];if(!f)return;if(!await mayDiscard())return msg('已取消，当前场地保持不变。');const content=await f.text();try{accept(await api('open',{content}))}catch(e){if(e.code==='INVALID_SCHEMA')e.message='不是有效的项目文件。若这是“导出 JSON”的布局快照，它不能重新打开；请改用“导出文件”生成的项目文件。';throw e}resetUI();msg(`已打开 ${f.name}。要继续留存请点“存入地图库”，或“导出文件”保存到 projects。`)});
function saveDialog(){if(busy)return;$('savePath').value=(!state.path?.startsWith('dbmap:')&&state.path)||state.project.name.replace(/[<>:"/\\|?*]/g,'_')+'.json';$('saveHint').textContent='显式导出为 UTF-8 JSON 项目文件；地图库保存请用“存入地图库”。已存在的其他文件会先请求覆盖确认。';$('saveDialog').showModal()}
async function save(path){
  // 布局与业务分别保存（契约：非跨文件事务；业务文件由“业务对象”面板的“保存业务”单独写入 projects/business/）。
  let data={path,base_revision:layout().revision};
  try{accept(await api('save',data))}
  catch(e){
    if(e.code!=='FILE_EXISTS')throw e;
    const ok=await confirmAction({title:'目标文件已存在',lead:'继续会覆盖这个文件，旧内容无法恢复。',
      facts:[['目标路径',path]],code:'FILE_EXISTS · '+(e.message||''),highlight:[],okText:'覆盖保存（Enter）'});
    if(!ok)throw e; // 取消：完全不变，文件保持原样
    accept(await api('save',{...data,overwrite:true}));
  }
  msg('项目文件已导出：'+state.path+'（这是显式导出到本机文件；按版本留存请用“存入地图库”。业务数据请在“业务对象”面板用“保存业务”单独写入 projects/business/）');$('saveDialog').close();
}
$('save').onclick=()=>state.path&&!state.path.startsWith('dbmap:')?run(()=>save(state.path)):saveDialog();$('saveAs').onclick=saveDialog;
$('saveSubmit').onclick=e=>{e.preventDefault();if($('saveDialog').querySelector('form').reportValidity())run(()=>save($('savePath').value))};
// 地图库：正文按内容哈希去重、按 project_id 版本化；这里只负责列表、存入与打开。
function renderMapLibrary(maps){
  const host=$('mapLibraryList');if(!host)return;host.replaceChildren();
  if(!maps.length){host.textContent='地图库还没有版本；先点顶部“存入地图库”。';return}
  const list=document.createElement('div');
  for(const item of maps){
    const row=document.createElement('div');row.className='row';
    const label=document.createElement('span');
    label.style.flex='1';label.style.textAlign='left';label.style.alignSelf='center';
    label.textContent=`${item.name} · 第 ${item.version} 版`;label.title=item.path||'';
    const open=document.createElement('button');open.type='button';open.textContent='打开';
    open.title=`打开「${item.name}」第 ${item.version} 版（${item.path}）`;
    open.onclick=()=>run(()=>openLibraryMap(item));
    row.append(label,open);list.append(row);
  }
  host.append(list);
}
async function refreshMapLibrary(){
  const res=await api('maps/list',{});const maps=Array.isArray(res.maps)?res.maps:[];
  renderMapLibrary(maps);return maps;
}
async function openLibraryMap(item){
  if(!await mayDiscard())return msg('已取消，当前画板保持不变。');
  const next=await api('maps/open',{id:item.id,discard_confirmed:true});
  accept(next);resetUI();$('mapLibraryDialog').close();
  msg(`已打开地图库版本：${item.name} 第 ${item.version} 版（${item.path}）。`);
}
$('librarySave').onclick=()=>run(async()=>{
  const saved=await api('maps/save',{});accept(await (await fetch('/api/state')).json());
  msg(`已存入地图库：${saved.name} 第 ${saved.version} 版（${saved.path}）。同一内容不会重复新增版本。`);
  if(window.parent&&window.parent!==window){try{window.parent.postMessage({type:'WB_MAP_SAVED',receipt:saved},window.location.origin)}catch(_){}}
});
$('libraryOpen').onclick=()=>run(async()=>{
  $('mapLibraryList').textContent='正在读取…';$('mapLibraryDialog').showModal();
  try{await refreshMapLibrary()}catch(e){$('mapLibraryList').textContent='读取地图库失败：'+e.message;throw e}
});
$('mapLibraryRefresh').onclick=()=>run(refreshMapLibrary);
$('mapLibraryClose').onclick=()=>$('mapLibraryDialog').close();
for(const action of ['undo','redo'])$(action).onclick=()=>run(async()=>{const res=await api(action,{locked:locked()});accept(res);msg(res.result.issues[0]?.message||'已'+(action==='undo'?'撤销':'重做'),!!res.result.issues.length)});
$('zoneList').onchange=()=>{zone=$('zoneList').value;setChannel('zones');zoneFields()};
$('zoneCreate').onclick=()=>run(async()=>{const name=prompt('新分区名称','收货区 A');if(!name?.trim())return;const id=crypto.randomUUID();if(await command('upsert_zone',{zone:{id,name:name.trim(),category:'other',color:$('zoneColor').value,note:''}})){zone=id;setChannel('zones');renderPanels();msg('分区已创建。用分区笔刷绘制，或框选后点“选区赋予分区”。')}});
$('zoneUpdate').onclick=()=>run(async()=>{if(!zone)return msg('先创建分区',true);await command('upsert_zone',{zone:{id:zone,name:$('zoneName').value,category:$('zoneCategory').value,color:$('zoneColor').value,note:$('zoneNote').value}})});
$('zoneDelete').onclick=()=>run(async()=>{
  if(!zone)return;
  const z=layout().zones.find(v=>v.id===zone);if(!z)return;
  const members=layout().cells.filter(v=>v.zone_id===zone).map(v=>key(v.col,v.row));
  const ok=await confirmAction({title:`删除分区「${z.name}」`,
    lead:`将删除这个分区的资料，并清除 ${cellsText(members.length)} 的归属；这些格子的地形不变。`,
    facts:[['清除归属的格数',cellsText(members.length)],...rangeFacts(members),['地形','不变'],['分区资料','删除，可用一次撤销恢复']],
    highlight:members,okText:'删除并清除归属（Enter）'});
  if(!ok)return msg('已取消，分区与归属保持不变。');
  await command('delete_zone',{zone_id:zone,clear_members:true});
});
$('assign').onclick=()=>run(()=>command('assign_zone',{cells:selectedCells(),zone_id:zone||null,overlap_policy:'reject'}));$('clearZone').onclick=()=>run(()=>command('assign_zone',{cells:selectedCells(),zone_id:null,overlap_policy:'replace'}));
$('selectAll').onclick=()=>{const g=layout().grid;selection=new Set(rectKeys({c:0,r:0},{c:g.columns-1,r:g.rows-1}));summarize();draw()};$('deselect').onclick=()=>{selection.clear();summarize();draw()};
function block(mode){if(!selection.size){msg('请先框选格块',true);return null}const records=selectedCells().map(p=>({...cell(p.col,p.row)}));return {mode,records,minC:Math.min(...records.map(v=>v.col)),minR:Math.min(...records.map(v=>v.row))}}
$('copy').onclick=()=>{clipboard=block('paste');if(clipboard)msg(`已复制 ${clipboard.records.length} 格（地形与分区归属）。`)};
$('paste').onclick=()=>{if(!clipboard)return msg('请先复制格块',true);placing=clipboard;drag=null;msg('粘贴预览：鼠标指向目标左上角，单击提交；Esc 取消。');draw()};$('move').onclick=()=>{placing=block('move');drag=null;msg('移动预览：鼠标指向目标左上角，单击提交；Esc 取消。');draw()};
$('resize').onclick=()=>run(async()=>{const text=prompt('新尺寸：列数,行数（保留左上原点）',`${layout().grid.columns},${layout().grid.rows}`);if(!text)return;const [columns,rows]=text.split(/[,，x×]/).map(Number);await command('resize_grid',{columns,rows,crop_policy:'reject'});fit()});
$('validate').onclick=()=>run(async()=>{const r=await api('validate'),box=$('issues');if(!r.issues.length){box.textContent='检查通过：网格与引用有效，未发现越界、重复单元或无效引用。';box.title='';msg('布局检查通过。');return}box.textContent=r.issues.map(i=>'• '+i.message).join('\n');box.title='错误码：'+r.issues.map(i=>i.code).join('、');msg(`检查完成：${r.issues.length} 条提示，见右侧“布局检查”。`)});
function download(content,name,type){const a=document.createElement('a'),url=URL.createObjectURL(new Blob([content],{type}));a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)}
$('export').onclick=()=>run(async()=>{download(JSON.stringify(await api('export'),null,2),state.project.name+'_布局快照.json','application/json');msg('已导出布局快照 JSON：供后续模块或交流使用，不能在本工具里重新打开；要继续编辑请用“导出文件”生成的项目文件，长期留存请用“存入地图库”。')});
$('image').onclick=()=>{draw();canvas.toBlob(blob=>{const a=document.createElement('a'),u=URL.createObjectURL(blob);a.href=u;a.download=state.project.name+'_当前视图.png';a.click();setTimeout(()=>URL.revokeObjectURL(u),1000)});msg('已导出当前画布视图 PNG；完整编辑数据请保存 JSON。')};
$('fit').onclick=fit;$('zoomIn').onclick=()=>changeZoom(1.2);$('zoomOut').onclick=()=>changeZoom(1/1.2);
// 确认框的按钮与键盘：Esc = 取消（完全不变），Enter = 确认（沿用各调用点原有策略）。
$('confirmOk').onclick=()=>answerConfirm(true);$('confirmCancel').onclick=()=>answerConfirm(false);
$('confirmDialog').addEventListener('cancel',e=>{e.preventDefault();answerConfirm(false)});
document.addEventListener('keydown',e=>{
  if($('confirmDialog').open){
    if(e.key==='Escape'){e.preventDefault();e.stopPropagation();answerConfirm(false);return}
    if(e.key==='Enter'&&!/BUTTON/.test(e.target.tagName)){e.preventDefault();answerConfirm(true);return}
    return; // 确认框打开时不响应画布快捷键
  }
  if(e.key==='Escape'){
    drag=null;placing=null;markMoving=-1;
    if(bizPlacing){bizPlacing=null;bizPending=null;renderBiz()}
    if(annotationDraft){annotationDraft=null;annotationPlacing=false;renderAnnotationEditor(true);msg('已取消标注编辑。')}
    if(markDraft){markDraft=null;if(state)renderMarkPanel();msg('已取消虚线预览。')}
    draw();return;
  }
  if(/INPUT|TEXTAREA|SELECT/.test(e.target.tagName)||document.querySelector('dialog[open]'))return;
  if(mode==='biz'){if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='s'){e.preventDefault();$('save').click()}return}
  if(e.key==='Enter'&&markDraft&&e.target===canvas){e.preventDefault();$('saveMark').click();return}
  const mod=e.ctrlKey||e.metaKey;
  if(mod){const action={s:($('librarySave')&&!$('librarySave').disabled)?'librarySave':'save',z:e.shiftKey?'redo':'undo',y:'redo',c:'copy',v:'paste',a:'selectAll'}[e.key.toLowerCase()];if(action){e.preventDefault();$(action).click()}}
  else{const t={b:'brush',r:'rectangle',f:'fill',e:'erase',s:'select',h:'pan',m:'mark'}[e.key.toLowerCase()];if(t)setTool(t)}
});
window.addEventListener('beforeunload',e=>{if(state?.dirty){e.preventDefault();e.returnValue=''}});
new ResizeObserver(resizeCanvas).observe($('canvasWrap'));
/* ================= S3 业务对象面板（业务 0.1.0，接 GPT 真实 /api/business/*） =================
   接口审查已落实：业务文件独立（projects/business/），真实 state/new/upsert/open/save/delete/validate，
   双 document_id（业务 DOC 与绘图 DOC）+ base_revision；**不再**用 /load、/catalog，也不把业务嵌进旧 layout。
   业务数据全部来自服务端 State，本面板只做视图 + 整对象 upsert；未知值保持 null（可保存待补录），不按 0 处理。
   求解/编译未实现：面板一律显示未执行。 */
const BIZ_KINDS=[['location','业务位置'],['cargo','货物'],['container','容器'],['carrier_tool','工装'],['vehicle','运输工具'],['site','场地'],['zone','区域']];
const BIZ_KIND_NAME=Object.fromEntries(BIZ_KINDS);
const BIZ_VALUE_TYPES=[['string','文本'],['number','数值'],['integer','整数'],['boolean','开关']];
const BIZ_PURPOSES=[['display','显示'],['validation','校验'],['eligibility','筛选'],['constraint','约束'],['objective','目标']];
const BIZ_TABS=[['types','类型目录'],['objects','对象实例'],['scenario','单日场景']];
const BIZ_EPT='/api/business/';
let mode='draw',bizTab='types',bizSel={kind:'site',id:''},bizPlacing=null,bizPending=null,bizSeq=0;
const BIZ={scenario:null,document_id:'',layout_document_id:'',current_layout_ref:null,layout_matches:false,path:'',dirty:false,validation:null,issues:[]};
const E=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!=null)n.textContent=text;return n};
const B=(text,cls,onclick)=>{const b=E('button',cls,text);b.type='button';if(onclick)b.onclick=onclick;return b};
function bizUid(prefix){return prefix+'-'+Math.random().toString(36).slice(2,8)}
function bizJSON(o){return JSON.stringify(o,null,1)}
const BizApi={
  async raw(route,body,method){
    const res=await fetch(BIZ_EPT+route,{method:method||(body?'POST':'GET'),
      headers:Object.assign({'X-Editor-Token':token},body?{'Content-Type':'application/json'}:{}),
      body:body?JSON.stringify(body):undefined});
    const out=await res.json();
    if(!res.ok){const e=Error((out.issue&&out.issue.message)||out.error||'业务请求失败');e.code=out.issue&&out.issue.code;e.path=out.issue&&out.issue.path;throw e}
    return out;
  },
  apply(state){
    BIZ.scenario=state.scenario;BIZ.document_id=state.document_id;BIZ.layout_document_id=state.layout_document_id;
    BIZ.current_layout_ref=state.current_layout_ref;BIZ.layout_matches=state.layout_matches;BIZ.path=state.path||'';
    BIZ.dirty=state.dirty;BIZ.validation=state.validation;BIZ.issues=(state.validation&&state.validation.issues)||[];
    if(bizSel.id&&!findBiz(bizSel.kind,bizSel.id))bizSel={kind:'site',id:''};
    if(mode==='biz')renderBiz();
  },
  async refresh(){
    if(this.unavailable)return;
    const seq=++bizSeq;
    try{const next=await this.raw('state');if(seq===bizSeq&&next.layout_document_id===state?.document_id)this.apply(next)}
    catch(e){this.unavailable=true;if(mode==='biz')msg('业务 API 未就绪（本核心没有 /api/business/state）：业务面板不可用，绘图功能不受影响。',true)} // 旧核心：静默降级，不污染绘图消息条
  },
  async post(route,body,opts){
    const withRev=!(opts&&opts.noRevision);
    const payload=withRev?Object.assign({document_id:BIZ.document_id,layout_document_id:BIZ.layout_document_id,base_revision:BIZ.scenario?BIZ.scenario.revision:0},body||{})
                          :Object.assign({document_id:BIZ.document_id,layout_document_id:BIZ.layout_document_id},body||{});
    const seq=++bizSeq;const out=await this.raw(route,payload);
    if(seq===bizSeq&&out&&out.scenario)this.apply(out);
    return out;
  },
  upsert(collection,object){return this.post('upsert',{collection,object})},
  remove(collection,id){return this.post('delete',{collection,id})},
  validate(){return this.post('validate',{}, {noRevision:true})},
  impact(){return this.post('impact',{}, {noRevision:true})},
  reachability(){return this.post('reachability',{}, {noRevision:true})},
  repair(fixes){return this.post('repair',{fixes})},
  newScenario(name){return this.post('new',{name})},
  rebind(target_layout_ref){return this.post('rebind',{target_layout_ref})},
  save(path,overwrite){return this.post('save',{path,overwrite:!!overwrite})},
  open(content,target){return this.post('open',target?{content,target_layout_ref:target}:{content})}
};
function bizScenario(){return BIZ.scenario}
function bizTypes(kind){return (BIZ.scenario?BIZ.scenario.types:[]).filter(t=>t.kind===kind)}
function bizType(id){return (BIZ.scenario?BIZ.scenario.types:[]).find(t=>t.id===id)}
function bizObjects(kind){return (BIZ.scenario?BIZ.scenario.objects:[]).filter(o=>{const t=bizType(o.type_id);return t&&t.kind===kind})}
function bizObject(id){return (BIZ.scenario?BIZ.scenario.objects:[]).find(o=>o.id===id)}
function bizLocations(){return bizObjects('location')}
function bizTasks(){return (BIZ.scenario?BIZ.scenario.tasks:[])}
function bizDay(){return BIZ.scenario?BIZ.scenario.day:null}
function bizCargoUnit(cargoId){const o=bizObject(cargoId);if(!o)return 'unit';const t=bizType(o.type_id);return (t&&t.quantity_unit)||'unit'}
function findBiz(kind,id){
  if(kind==='type')return bizType(id);
  if(kind==='object')return bizObject(id);
  if(kind==='task')return bizTasks().find(t=>t.id===id);
  if(kind==='constraint')return (BIZ.scenario?BIZ.scenario.constraints:[]).find(c=>c.id===id);
  if(kind==='resource'||kind==='inventory')return (bizDay()&&bizDay()[kind==='resource'?'resource_states':'inventory']||[]).find(x=>(kind==='resource'?x.object_id:x.id)===id);
  return BIZ.scenario;
}
function attrDefs(typeId){const t=bizType(typeId);return (t&&t.attributes)||[]}
// —— 每次改动都整对象 upsert（契约：upsert 是整对象替换），并把服务端返回的 State 作为唯一真值 ——
async function bizUpsert(kind,obj,label){
  try{await BizApi.upsert(kind,obj);msg((label||'已保存')+'（业务 rev '+(BIZ.scenario?BIZ.scenario.revision:'?')+'）');return true}
  catch(e){msg('业务写入被拒绝：'+e.message+(e.path?'（字段 '+e.path+'）':''),true,e.code);BizApi.refresh()}
}
async function bizDelete(kind,id,label){
  try{await BizApi.remove(kind,id);msg((label||'已删除')+'（业务 rev '+(BIZ.scenario?BIZ.scenario.revision:'?')+'）')}
  catch(e){msg('删除被拒绝：'+e.message+(e.path?'（字段 '+e.path+'）':''),true,e.code);BizApi.refresh()}
}
async function bizSaveDay(day,label){return bizUpsert('day',day,label||'已更新单日场景')}
function bizEnsureResourceState(obj){
  const day=bizDay();if(!day)return null;const role=(bizType(obj.type_id)||{}).kind;
  if(!['vehicle','container','carrier_tool'].includes(role))return null;
  if(day.resource_states.some(r=>r.object_id===obj.id))return null;
  const next=JSON.parse(JSON.stringify(day));
  next.resource_states.push({object_id:obj.id,count:{value:null,unit:'unit'},location_id:null,available:null});
  return next;
}
function bizIssues(){
  const out=[];
  if(!BIZ.scenario)return out;
  if(!BIZ.layout_matches)out.push({level:'error',kind:'layout',id:'layout_ref',field:'layout_ref',text:'业务场景引用的布局与当前布局不一致：请打开匹配布局，或新建业务场景'});
  for(const it of BIZ.issues)out.push({level:it.severity==='error'?'error':'todo',kind:'remote',id:it.object_ids&&it.object_ids[0]||'',field:it.path||'',text:it.message+'（'+it.code+'）'});
  for(const o of BIZ.scenario.objects){
    const t=bizType(o.type_id);
    if(!t){out.push({level:'error',kind:'object',id:o.id,field:'type_id',text:'对象 '+o.name+' 的类型不存在'});continue}
    for(const d of t.attributes||[])if(d.required){const a=o.attributes&&o.attributes[d.key];if(!a||a.value===null||a.value===undefined)out.push({level:'todo',kind:'object',id:o.id,field:'attributes.'+d.key,text:'对象 '+o.name+' 必填属性待补录：'+d.label})}
    if(t.kind==='location'&&!(o.access_points||[]).length)out.push({level:'error',kind:'object',id:o.id,field:'access_points',text:'业务位置 '+o.name+' 没有接入格，不能派车'});
  }
  const day=bizDay()||{resource_states:[],inventory:[]};
  for(const o of BIZ.scenario.objects){const t=bizType(o.type_id);if(!t)continue;
    if(['vehicle','container','carrier_tool'].includes(t.kind)&&!day.resource_states.some(r=>r.object_id===o.id))
      out.push({level:'todo',kind:'object',id:o.id,field:'resource_states',text:'资源 '+o.name+' 还没有本日数量（未填=未知，显式 0=本日没有）'});
  }
  for(const r of day.resource_states){if(r.count&&(r.count.value===null||r.count.value===undefined))out.push({level:'todo',kind:'resource',id:r.object_id,field:'count.value',text:'资源数量待补录：'+(bizObject(r.object_id)||{}).name})}
  for(const inv of day.inventory){if(!inv.quantity||inv.quantity.value===null)out.push({level:'todo',kind:'inventory',id:inv.id,field:'quantity.value',text:'期初库存待补录：'+inv.id})}
  for(const task of BIZ.scenario.tasks||[])for(const f of ['from_location_id','to_location_id','cargo_id']){const v=task[f];
    if(!v){out.push({level:'error',kind:'task',id:task.id,field:f,text:'任务 '+task.name+' 缺 '+(f==='cargo_id'?'货物':(f==='from_location_id'?'起点':'终点'))});continue}
    const o=bizObject(v);if(!o){out.push({level:'error',kind:'task',id:task.id,field:f,text:'任务 '+task.name+' 引用了不存在的对象 '+v})}}
  for(const c of BIZ.scenario.constraints||[])if(c.enabled)out.push({level:'todo',kind:'constraint',id:c.id,field:'enabled',text:'约束 '+c.id+' 已启用，但尚无规则求值器（UNSUPPORTED_FEATURE）'});
  return out;
}
function locateIssue(it){
  const field=it.field||'';
  if(it.kind==='object'&&it.id){bizTab='objects';selectBiz('object',it.id)}
  else if(it.kind==='task'){bizTab='scenario';selectBiz('task',it.id)}
  else if(it.kind==='resource'){bizTab='scenario';selectBiz('resource',it.id)}
  else if(it.kind==='inventory'){bizTab='scenario';selectBiz('inventory',it.id)}
  else if(it.kind==='constraint'){bizTab='scenario';selectBiz('constraint',it.id)}
  else {renderBizChecks();return msg('该问题属于布局引用：'+it.text,true)}
  const node=document.querySelector('[data-field="'+it.kind+'.'+it.id+'.'+field+'"]')||document.querySelector('[data-field^="'+it.kind+'.'+it.id+'."]');
  if(node){node.scrollIntoView({block:'center'});node.classList.add('flash');try{node.focus()}catch(e){}setTimeout(()=>node.classList.remove('flash'),1500)}
}
function selectBiz(kind,id){bizSel={kind,id};bizPlacing=null;renderBiz();draw()}
async function setBizCell(p){
  if(!['T_GROUND','T_AISLE'].includes(cell(p.c,p.r).terrain_id))return msg('请选择地面或通道作为接入格。',true);
  if(bizPlacing==='__new__'&&bizPending){
    // 契约要求 location 的 access_points 非空：先点格子定位，再带接入格一次 upsert 建对象。
    const z=state?(cell(p.c,p.r).zone_id||null):null;
    const o={id:bizUid('loc'),type_id:bizPending.typeId,name:'业务位置 '+(bizObjects('location').length+1),attributes:{},zone_id:z,access_points:[{col:p.c,row:p.r}]};
    bizPlacing=null;bizPending=null;
    msg('正在创建业务位置（接入格 '+(p.c)+','+(p.r)+'，区域 '+(z||'未落区')+'）…');
    if(await bizUpsert('objects',o,'已建业务位置 ('+p.c+','+p.r+')'))selectBiz('object',o.id);
    return;
  }
  const o=bizObject(bizPlacing);if(!o||!state)return;
  const points=[...o.access_points],index=bizPending?.moveIndex;
  if(points.some((a,i)=>i!==index&&a.col===p.c&&a.row===p.r))return msg('该位置已有这个接入格。',true);
  if(index==null)points.push({col:p.c,row:p.r});
  else points[index]={col:p.c,row:p.r};
  bizPlacing=null;bizPending=null;
  if(await bizUpsert('objects',{...o,access_points:points},'已保存接入格 ('+p.c+','+p.r+')'))selectBiz('object',o.id);
}
function bizField(host,label,value,onCommit,opts){
  opts=opts||{};
  const wrap=E('label',null,label+(opts.required?' *':'')+(opts.unit?'（'+opts.unit+'）':''));
  let input;
  if(opts.boolean){opts.select=true;opts.options=[...(opts.nullable?[['','未知']]:[]),['true','是'],['false','否']]}
  if(opts.select){input=document.createElement('select');for(const pair of opts.options){const o=document.createElement('option');o.value=pair[0];o.textContent=pair[1];input.append(o)}input.value=value==null?'':String(value)}
  else if(opts.check){input=document.createElement('input');input.type='checkbox';input.checked=value===true}
  else{input=document.createElement('input');input.type=(opts.number||opts.integer)?'number':'text';if(opts.integer)input.step='1';input.value=value==null?'':String(value)}
  if(opts.placeholder)input.placeholder=opts.placeholder;
  if(opts.field)input.dataset.field=opts.field;
  const read=()=>opts.boolean?(input.value===''?null:input.value==='true'):opts.check?input.checked:(opts.integer?(input.value===''?null:Number(input.value)):(opts.number?(input.value===''?null:Number(input.value)):(input.value===''?null:input.value)));
  input.onchange=()=>onCommit(read());   // 只在 change/失焦提交，避免逐键打服务端
  wrap.append(input);host.append(wrap);return input;
}
function bizAttrFields(host,typeId,obj,commit,prefix){
  for(const d of attrDefs(typeId)){
    const cur=(obj.attributes&&obj.attributes[d.key])||{value:null,unit:d.unit};
    const numeric=d.value_type==='number'||d.value_type==='integer';
    bizField(host,d.label+(d.nullable?'（可空）':''),cur.value,v=>{
      const next=Object.assign({},obj,{attributes:Object.assign({},obj.attributes)});
      next.attributes[d.key]={value:v,unit:d.unit};
      commit(next);
    },{number:numeric,integer:d.value_type==='integer',boolean:d.value_type==='boolean',nullable:d.nullable,field:prefix+'.attributes.'+d.key,
       unit:d.unit===null?'':d.unit,required:d.required,placeholder:d.nullable?'留空=未知（不填 0）':''});
    if(Object.hasOwn(obj.attributes,d.key))host.append(B('清除「'+d.label+'」实例值','',()=>{
      const attributes={...obj.attributes};delete attributes[d.key];
      return commit({...obj,attributes});
    }));
  }
}
async function editAttrDefinition(type,existing=null){
  const key=existing?.key??prompt('属性 key（英文）');
  if(!key?.trim())return;
  const label=prompt('显示名',existing?.label||key);
  if(!label?.trim())return;
  const vt=prompt('类型：string / number / integer / boolean',existing?.value_type||'number');
  if(vt===null)return;
  if(!BIZ_VALUE_TYPES.some(([value])=>value===vt))return msg('属性类型无效。',true);
  const numeric=vt==='number'||vt==='integer';
  const unit=numeric?prompt('单位（无量纲写 1）',existing?.unit||'1'):null;
  if(numeric&&!unit?.trim())return;
  const use=prompt('用途，逗号分隔：display,validation,eligibility,constraint,objective',existing?.purposes.join(',')||'validation');
  if(use===null)return;
  const purposes=use.split(/[,，\s]+/).filter(Boolean);
  if(!purposes.length||purposes.some(p=>!BIZ_PURPOSES.some(([id])=>id===p)))return msg('请填写有效的属性用途。',true);
  const nullable=prompt('可空：y/n',existing?.nullable===false?'n':'y');
  if(nullable===null)return;
  const required=prompt('必填：y/n',existing?.required?'y':'n');
  if(required===null)return;
  if(![nullable,required].every(v=>/^[yn]$/i.test(v)))return msg('可空和必填只能填写 y 或 n。',true);
  const def={...existing,key:key.trim(),label:label.trim(),value_type:vt,unit,nullable:nullable.toLowerCase()==='y',
    required:required.toLowerCase()==='y',purposes};
  const attributes=existing?type.attributes.map(d=>d.key===key?def:d):[...type.attributes,def];
  await bizUpsert('types',{...type,attributes},existing?'已更新属性定义':'已新增属性定义');
}
function renderBizHead(){
  const h=E('div','biz-head');if(!$('bizHead'))return;
  h.append(E('h3',null,'业务对象 0.1.0'));
  if(!BIZ.scenario){h.append(E('p','sub','正在读取业务 State…'));$('bizHead').replaceChildren(h);return}
  const v=BIZ.validation||{};const errs=bizIssues().filter(i=>i.level==='error').length;
  const chips=E('div');
  chips.append(E('span','biz-chip'+(BIZ.dirty?' dirty':''),BIZ.dirty?'业务未保存':'业务已保存'),
    E('span','biz-chip'+(v.valid?'':' err'),'校验 '+(v.valid?'通过':'不通过')+'·'+(v.level||'')),
    E('span','biz-chip'+(BIZ.layout_matches?'':' err'),BIZ.layout_matches?'布局匹配':'布局不匹配'),
    (()=>{const cap=bizSolverCapability();
      const chip=E('span','biz-chip',cap.text);
      // 稳定锚点：验收脚本按该属性定位，不依赖 chip 顺序或 .last 选择器。
      chip.dataset.capability='business-solver';
      chip.title='来自 /api/capabilities（业务 surface）：'+cap.detail;
      return chip})());
  const ref=E('div','biz-ref');
  ref.textContent='业务DOC '+BIZ.document_id.slice(0,8)+'@rev'+BIZ.scenario.revision+' · 绘图DOC '+String(BIZ.layout_document_id).slice(0,8)
    +' · layout '+String((BIZ.current_layout_ref||{}).layout_id||'—').slice(0,8)+'@rev'+String((BIZ.current_layout_ref||{}).revision)
    +' · 文件 '+(BIZ.path||'（未保存）')+' · 接口 /api/business（独立业务文件）';
  const row=E('div','row');
  row.append(B('新建业务','',()=>run(async()=>{const n=await BizApi.newScenario(prompt('业务场景名称','我的业务场景')||'未命名业务场景');msg('已新建业务场景（rev '+n.scenario.revision+'），已绑定当前布局。')})),
    B('打开业务','',()=>$('bizFile').click()),
    B('保存业务','',()=>run(async()=>{const p=BIZ.path?BIZ.path.replace(/^.*business[\\/]/,''):(state?state.project.name:'场景')+'_业务_0.1.0.json';
      try{const r=await BizApi.save(p,false);msg('业务已保存：'+r.receipt.path+'（'+r.receipt.bytes+' 字节）')}
      catch(e){if(e.code!=='FILE_EXISTS')throw e;const ok=await confirmAction({title:'业务文件已存在',lead:'继续会覆盖已有业务文件，旧内容不可恢复。',facts:[['目标路径','projects/business/'+p]],code:'FILE_EXISTS · '+e.message,highlight:[],okText:'覆盖保存（Enter）'});
        if(!ok)return msg('已取消，业务文件未改动。');const r=await BizApi.save(p,true);msg('业务已保存：'+r.receipt.path)}})),
    B('校验','',()=>run(async()=>{const r=await BizApi.validate();BIZ.validation=r;BIZ.issues=r.issues||[];renderBiz();msg('业务校验：'+(r.valid?'通过':'不通过')+'，'+BIZ.issues.length+' 条；ready_for_solver='+r.ready_for_solver+'（'+bizSolverCapability().text+'）。',!r.valid)})),
    B('任务可达性','',()=>run(async()=>{const r=await BizApi.reachability();BIZ.reachability=r;
      const c=r.counts||{};const bad=(c.UNREACHABLE||0)+(c.MISSING_REFERENCE||0);
      msg('任务可达性：检查 '+r.checked_tasks+' 条任务；连通 '+(c.REACHABLE||0)+'，不连通 '+(c.UNREACHABLE||0)
        +'，引用缺失 '+(c.MISSING_REFERENCE||0)+'，未知 '+(c.UNKNOWN||0)+'，不覆盖 '+(c.UNSUPPORTED||0)
        +'。只读两点可达性，不改任务，不进入求解。',bad>0)})),
    B('导出业务','',()=>{download(bizJSON(BIZ.scenario),(BIZ.scenario.name||'业务场景')+'_0.1.0.json','application/json');msg('已导出业务 0.1.0 文件（独立文件，含 layout_ref）。')}));
  if(!BIZ.layout_matches){
    const fix=E('div','row');
    fix.append(B('绑定当前布局','',()=>run(async()=>{
      const target=BIZ.current_layout_ref;
      const ok=await confirmAction({title:'绑定业务到当前布局',lead:'保留已有业务对象和任务。系统会复核分区引用和接入格，绑定后请核对旧坐标。',facts:[['当前布局',state.project.name],['业务场景',BIZ.scenario.name]],highlight:[],okText:'确认绑定'});
      if(!ok)return;
      await BizApi.rebind(target);msg('已绑定当前布局，请核对业务面板的校验提示。');
    })));
    h.append(chips,ref,row,fix);
  }
  else h.append(chips,ref,row);
  if(errs)h.append(E('p','sub','有 '+errs+' 项硬错误：见右侧清单，可点击定位。'));
  // 布局联动：布局改动后给出「哪些业务对象受影响」的可解释清单，而不是只报绑定冲突。
  const impact=BIZ.impact;
  if(impact&&(impact.counts||{}).total>0){
    const panel=E('div','biz-impact');
    panel.append(E('p','sub','布局联动检查：'+impact.counts.total+' 项受影响（可自动修复 '
      +impact.counts.repairable+' / 需你决定 '+impact.counts.needs_choice+'）'));
    for(const signal of impact.signals||[])panel.append(E('span','biz-chip'+(signal.code==='ACCESS_BLOCKED'?'':' err'),
      signal.label+' '+signal.count));
    for(const issue of (impact.issues||[]).slice(0,6)){
      panel.append(E('p','sub',(issue.repairable?'可修复：':'需确认：')+issue.message+'（'+issue.code+'）'));
    }
    if(impact.counts.repairable>0){
      panel.append(B('一键修复可自动处理项','wide',()=>run(async()=>{
        const fixes=(BIZ.impact.issues||[]).filter(item=>item.repairable).map(item=>item.fix);
        if(!fixes.length)return msg('当前没有可自动修复的项。');
        const ok=await confirmAction({title:'按影响清单修复布局联动',lead:'只移动被挡的接入格、只解除失效的工位关联；不新增对象、不改数量与单位。',facts:[['可修复项',String(fixes.length)],['仍需求确认',String(BIZ.impact.counts.needs_choice)]],highlight:[],okText:'执行修复（Enter）'});
        if(!ok)return msg('已取消，业务数据未改动。');
        const out=await BizApi.repair(fixes);
        const applied=(out.receipt||{}).applied||[],refused=(out.receipt||{}).refused||[];
        await refreshImpact();
        msg('已修复 '+applied.length+' 项'+(refused.length?'，'+refused.length+' 项被拒（布局又变了，请刷新清单）':'')+'；业务 rev '+BIZ.scenario.revision+'。');
      })));
    }
    if(impact.counts.needs_choice>0)panel.append(E('p','sub','「需确认」项不会自动改：分区消失、接入格越界或附近无通行格时必须你决定。'));
    h.append(panel);
  }
  $('bizHead').replaceChildren(h);
}
function renderBizTabs(){
  if(!$('bizTabs'))return;
  $('bizTabs').replaceChildren(...BIZ_TABS.map(([k,label])=>B(label,k===bizTab?'active':'',()=>{bizTab=k;renderBiz()})));
}
function groupHeader(host,text,action,key){const g=E('div','biz-group',text);if(key)g.dataset.group=key;if(action)g.append(action);host.append(g)}
function bizItem(host,id,text,sub,active,onclick){const b=B(text,'biz-item'+(active?' active':''),onclick);if(sub)b.append(E('small',null,sub));if(id)b.dataset.bizId=id;host.append(b);return b}
function renderBizList(){
  if(!$('bizList')||!BIZ.scenario)return;
  const host=$('bizList');host.replaceChildren();
  if(bizTab==='types'){
    for(const [kind,label] of BIZ_KINDS){
      groupHeader(host,label,B('＋','',()=>run(async()=>{const name=prompt('新增'+label+'类型名称');if(!name||!name.trim())return;
        const t={id:bizUid('type'),kind,name:name.trim(),attributes:[]};if(kind==='cargo')t.quantity_unit=prompt('计量单位（cargo 必填）','piece')||'piece';
        await bizUpsert('types',t,'已新增类型');bizSel={kind:'type',id:t.id};renderBiz()})),'types-'+kind);
      for(const t of bizTypes(kind))bizItem(host,t.id,t.name+(t.kind==='cargo'?' · '+(t.quantity_unit||''):'')+' · '+t.attributes.length+' 属性',null,bizSel.kind==='type'&&bizSel.id===t.id,()=>{bizSel={kind:'type',id:t.id};renderBiz()});
    }
  }else if(bizTab==='objects'){
    for(const [kind,label] of BIZ_KINDS){
      groupHeader(host,label,B('＋','',e=>run(async()=>{const tl=bizTypes(kind);if(!tl.length)return msg('请先在类型目录新增一个'+label+'类型',true);
        if(kind==='location'){bizPending={typeId:tl[0].id};bizPlacing='__new__';renderBiz();return msg('在画布上点击一格：该格将成为新业务位置的接入格，所在区域自动带上（可再补第二格）。')}
        const o={id:bizUid('obj'),type_id:tl[0].id,name:label+' '+(bizObjects(kind).length+1),attributes:{}};
        if(kind==='zone'){
          const zones=layout().zones;
          if(!zones.length)return msg('请先在场地绘制中创建分区。',true);
          const group=e.target.parentElement;
          if(group.querySelector('select'))return;
          bizField(group,'选择要关联的布局分区',null,v=>run(async()=>{
            if(v&&await bizUpsert('objects',{...o,zone_id:v},'已新增业务区域'))selectBiz('object',o.id);
          }),{select:true,options:[['','请选择']].concat(zones.map(z=>[z.id,z.name]))}).focus();
          return;
        }
        if(!await bizUpsert('objects',o,'已新增对象'))return;
        const withRes=bizEnsureResourceState(o);if(withRes)await bizSaveDay(withRes,'已建对象并加入本日资源');
        bizSel={kind:'object',id:o.id};renderBiz()})),'obj-'+kind);
      for(const o of bizObjects(kind)){const t=bizType(o.type_id);const bad=bizIssues().some(x=>x.kind==='object'&&x.id===o.id&&x.level==='error');
        bizItem(host,o.id,o.name+(bad?' ⚠':''),(t?t.name:'?')+(o.zone_id?' · '+o.zone_id:'')+((o.access_points||[]).length?' · '+o.access_points.length+' 接入格':''),bizSel.kind==='object'&&bizSel.id===o.id,()=>{selectBiz('object',o.id);if(o.access_points?.length)centerOn(o.access_points[0])})}
    }
  }else{
    const day=bizDay()||{resource_states:[],inventory:[]};
    groupHeader(host,'单日场景','','day');
    bizItem(host,'day','场景设置',(BIZ.scenario.day&&BIZ.scenario.day.date)||'日期未设',bizSel.kind==='day',()=>selectBiz('day','day'));
    groupHeader(host,'本日资源数量（属日场景，不在类型目录）',null,'resources');
    for(const r of day.resource_states){const o=bizObject(r.object_id);const unk=!r.count||r.count.value===null||r.count.value===undefined;
      bizItem(host,r.object_id,(o?o.name:r.object_id)+(unk?' · 待补录':' × '+r.count.value),r.available===false?'不可用':(r.available===true?'可用':'可用性未知'),bizSel.kind==='resource'&&bizSel.id===r.object_id,()=>selectBiz('resource',r.object_id))}
    groupHeader(host,'期初库存',B('＋','',()=>run(async()=>{const cargo=bizObjects('cargo')[0];if(!cargo)return msg('请先建一个货物对象',true);
      const n=JSON.parse(JSON.stringify(day));const inv={id:bizUid('stock'),cargo_id:cargo.id,location_id:(bizLocations()[0]||{}).id||null,quantity:{value:null,unit:bizCargoUnit(cargo.id)}};
      n.inventory.push(inv);await bizSaveDay(n,'已新增期初库存');selectBiz('inventory',inv.id)})),'inventory');
    for(const inv of day.inventory)bizItem(host,inv.id,inv.id+' · '+(bizObject(inv.cargo_id)||{}).name,(inv.quantity&&inv.quantity.value!==null?inv.quantity.value+' '+inv.quantity.unit:'数量待补录'),bizSel.kind==='inventory'&&bizSel.id===inv.id,()=>selectBiz('inventory',inv.id));
    groupHeader(host,'运输任务',B('＋','',()=>run(async()=>{const ls=bizLocations();const cs=bizObjects('cargo');
      if(ls.length<2||!cs.length)return msg('请先建两个业务位置和一个货物对象',true);
      const task={id:bizUid('job'),name:'任务 '+(bizTasks().length+1),from_location_id:ls[0].id,to_location_id:ls[1].id,cargo_id:cs[0].id,quantity:{value:null,unit:bizCargoUnit(cs[0].id)},resource_requirements:[]};
      await bizUpsert('tasks',task,'已新增任务');selectBiz('task',task.id)})),'tasks');
    for(const t of bizTasks())bizItem(host,t.id,t.name,(bizObject(t.from_location_id)||{}).name+' → '+(bizObject(t.to_location_id)||{}).name,bizSel.kind==='task'&&bizSel.id===t.id,()=>selectBiz('task',t.id));
    groupHeader(host,'约束（未求值）',B('＋','',()=>run(async()=>{const id=prompt('约束 id','rule-'+Math.random().toString(36).slice(2,6));if(!id)return;
      await bizUpsert('constraints',{id,type:'custom',enabled:false,parameters:{}}, '已新增约束（未启用）')})),'constraints');
    for(const c of BIZ.scenario.constraints||[])bizItem(host,c.id,c.id+' · '+c.type,c.enabled?'enabled=true（无求值器，仅警告）':'disabled',bizSel.kind==='constraint'&&bizSel.id===c.id,()=>selectBiz('constraint',c.id));
  }
}
function renderBizDetail(){
  const host=$('bizDetail');if(!host)return;host.replaceChildren();
  if(!BIZ.scenario){host.append(E('p','sub','正在读取业务 State…'));return}
  if(!state){host.append(E('p','sub','正在连接本机服务…'));return}
  const {kind,id}=bizSel;
  if(kind==='type'){
    const t=bizType(id);if(!t)return;
    host.append(E('div','section-title','类型 · '+BIZ_KIND_NAME[t.kind]));
    bizField(host,'类型名称',t.name,v=>bizUpsert('types',Object.assign({},t,{name:v}),'已改类型名'),{field:'type.'+t.id+'.name'});
    if(t.kind==='cargo')bizField(host,'计量单位（quantity_unit）',t.quantity_unit,v=>bizUpsert('types',Object.assign({},t,{quantity_unit:v||'piece'}),'已改计量单位'),{field:'type.'+t.id+'.quantity_unit'});
    host.append(E('p','sub','类型不存数量与位置；数量属单日场景的资源状态。数值属性的 unit 必填（无量纲写 1）。'));
    const box=E('div','biz-props');
    for(const d of t.attributes){
      const row=E('div','prow'),label=E('div',null,d.label+'（'+d.key+'）'),actions=E('div','row');
      label.append(E('div','meta',d.value_type+' · '+(d.unit===null?'无量纲':d.unit)+' · '+d.purposes.join('/')));
      actions.append(B('编辑','',()=>run(()=>editAttrDefinition(t,d))),B('删除','',()=>run(async()=>{
        if(BIZ.scenario.objects.some(o=>o.type_id===t.id&&Object.hasOwn(o.attributes,d.key)))return msg('该属性已有实例值，请先清理实例值。',true);
        const ok=await confirmAction({title:'删除属性定义',lead:'删除后该类型的对象将不再显示此属性。',facts:[['属性',d.label]],highlight:[],okText:'删除属性'});
        if(ok)await bizUpsert('types',{...t,attributes:t.attributes.filter(item=>item.key!==d.key)},'已删除属性定义');
      })));
      const saveDefault=value=>bizUpsert('types',{...t,attributes:t.attributes.map(item=>item.key===d.key?{...item,default:{value,unit:d.unit}}:item)},'已更新属性默认值');
      const defaultInput=bizField(row,'默认值'+(Object.hasOwn(d,'default')?'':'（尚未设置）'),d.default?.value,saveDefault,{
        number:d.value_type==='number',integer:d.value_type==='integer',boolean:d.value_type==='boolean',nullable:d.nullable,
        unit:d.unit,field:'type.'+t.id+'.attributes.'+d.key+'.default'});
      actions.append(B('设置默认值','',()=>defaultInput.onchange()));
      if(Object.hasOwn(d,'default'))actions.append(B('清除默认值','',()=>{
        const attributes=t.attributes.map(item=>{const next={...item};if(item.key===d.key)delete next.default;return next});
        return bizUpsert('types',{...t,attributes},'已清除属性默认值');
      }));
      row.append(label,actions);box.append(row);
    }
    if(!t.attributes.length)box.append(E('p','meta','还没有属性定义。'));
    host.append(box);
    host.append(B('＋ 新增属性定义','wide',()=>run(()=>editAttrDefinition(t))),
      B('删除该类型','wide',()=>run(async()=>{await bizDelete('types',t.id,'已删除类型');bizSel={kind:'site',id:''};renderBiz()})));
  }else if(kind==='object'){
    const o=bizObject(id);if(!o)return;const t=bizType(o.type_id)||{kind:'',name:'?',attributes:[]};
    host.append(E('div','section-title','对象 · '+(BIZ_KIND_NAME[t.kind]||t.kind)));
    bizField(host,'对象名称',o.name,v=>bizUpsert('objects',Object.assign({},o,{name:v}),'已改对象名'),{field:'object.'+o.id+'.name'});
    bizField(host,'类型',o.type_id,v=>bizUpsert('objects',Object.assign({},o,{type_id:v}),'已改类型'),{select:true,options:bizTypes(t.kind).map(x=>[x.id,x.name]),field:'object.'+o.id+'.type_id'});
    bizAttrFields(host,o.type_id,o,next=>bizUpsert('objects',next,'已改属性'),'object.'+o.id);
    if(['vehicle','container','carrier_tool'].includes(t.kind)&&!bizDay().resource_states.some(r=>r.object_id===o.id))host.append(B('加入本日资源','wide',()=>run(()=>bizSaveDay(bizEnsureResourceState(o),'已加入本日资源'))));
    if(t.kind==='location'){
      bizField(host,'所属区域（zone_id，可空）',o.zone_id,v=>bizUpsert('objects',Object.assign({},o,{zone_id:v||null}),'已改区域'),{select:true,options:[['','（空）']].concat(layout().zones.map(z=>[z.id,z.name])),field:'object.'+o.id+'.zone_id'});
      const stations=layout().annotations.filter(a=>a.kind==='workstation').map(a=>[a.id,a.text]);
      if(o.workstation_id&&!stations.some(([id])=>id===o.workstation_id))stations.push([o.workstation_id,'已失效的关联']);
      bizField(host,'关联画板工位',o.workstation_id,v=>{
        const next={...o};if(v)next.workstation_id=v;else delete next.workstation_id;
        return bizUpsert('objects',next,'已更新关联工位');
      },{select:true,options:[['','（未关联）'],...stations],field:'object.'+o.id+'.workstation_id'});
      const ap=E('div','biz-props');ap.append(E('div','meta','接入格 access_points（非空，可落在分区边缘）'));
      (o.access_points||[]).forEach((a,i)=>{
        const row=E('div','prow'),actions=E('div','row');
        const remove=B('删','',()=>run(()=>bizUpsert('objects',{...o,access_points:o.access_points.filter((x,j)=>j!==i)},'已删除接入格')));
        remove.disabled=o.access_points.length<=1;
        actions.append(B('移动','',()=>{bizPlacing=o.id;bizPending={moveIndex:i};centerOn(a);msg('在画布上点选接入格的新位置。')}),remove);
        row.append(B('('+a.col+', '+a.row+')','',()=>centerOn(a)),actions);ap.append(row);
      });
      host.append(ap);
      host.append(B('＋ 在画布上放置接入格','wide',()=>{bizPlacing=o.id;bizPending=null;msg('在画布上点选地面或通道。')}));
    }
    if(t.kind==='zone')bizField(host,'关联布局分区 zone_id（必填）',o.zone_id,v=>bizUpsert('objects',Object.assign({},o,{zone_id:v||null}),'已改分区'),{select:true,options:[['','（必选）']].concat(layout().zones.map(z=>[z.id,z.name])),field:'object.'+o.id+'.zone_id'});
    host.append(B('删除该对象','wide',()=>run(async()=>{await bizDelete('objects',o.id,'已删除对象');bizSel={kind:'site',id:''};renderBiz()})));
  }else if(kind==='day'){
    const day=bizDay();
    host.append(E('div','section-title','单日场景'));
    bizField(host,'日期（YYYY-MM-DD 或留空）',day.date,v=>bizSaveDay(Object.assign({},day,{date:v||null}),'已改日期'),{field:'day.day.date',placeholder:'例如 2026-11-04'});
    bizField(host,'时区',day.time_zone,v=>bizSaveDay(Object.assign({},day,{time_zone:v||'Asia/Shanghai'}),'已改时区'),{field:'day.day.time_zone'});
    host.append(E('p','sub','多天结转、班次/日历本版未执行；日期只做校验与展示。'));
    host.append(E('p','sub','求解：未执行（problem_snapshot 返回 501，capabilities.implemented=false）。'));
  }else if(kind==='resource'){
    const day=bizDay();const r=day.resource_states.find(x=>x.object_id===id);const o=bizObject(id);if(!r)return;
    host.append(E('div','section-title','本日资源数量'));
    host.append(E('p','sub',(o?o.name:id)+' · 未填=未知（待补录）；显式 0=本日没有该资源；两者不同。'));
    bizField(host,'数量',r.count?r.count.value:null,v=>{const n=JSON.parse(JSON.stringify(day));n.resource_states.find(x=>x.object_id===id).count={value:v,unit:'unit'};bizSaveDay(n,'已改本日数量')},{integer:true,field:'resource.'+id+'.count.value',placeholder:'留空=未知'});
    bizField(host,'停放/所在位置',r.location_id,v=>{const n=JSON.parse(JSON.stringify(day));n.resource_states.find(x=>x.object_id===id).location_id=v||null;bizSaveDay(n,'已改资源位置')},{select:true,options:[['','（未指定）']].concat(bizLocations().map(l=>[l.id,l.name])),field:'resource.'+id+'.location_id'});
    bizField(host,'本日可用',r.available,v=>{const n=JSON.parse(JSON.stringify(day));n.resource_states.find(x=>x.object_id===id).available=v;bizSaveDay(n,'已改可用状态')},{boolean:true,nullable:true,field:'resource.'+id+'.available'});
    host.append(B('移出本日资源','wide',()=>run(async()=>{await bizSaveDay({...day,resource_states:day.resource_states.filter(x=>x.object_id!==id)},'已移出本日资源');selectBiz('day','day')})));
  }else if(kind==='inventory'){
    const day=bizDay();const inv=day.inventory.find(x=>x.id===id);if(!inv)return;
    host.append(E('div','section-title','期初库存'));
    host.append(E('p','sub','仅期初库存，不是任务，也不会自动预留。'));
    bizField(host,'货物',inv.cargo_id,v=>{const n=JSON.parse(JSON.stringify(day));const x=n.inventory.find(y=>y.id===id);x.cargo_id=v;x.quantity.unit=bizCargoUnit(v);bizSaveDay(n,'已改库存货物')},{select:true,options:bizObjects('cargo').map(c=>[c.id,c.name]),field:'inventory.'+id+'.cargo_id'});
    bizField(host,'所在位置',inv.location_id,v=>{const n=JSON.parse(JSON.stringify(day));n.inventory.find(y=>y.id===id).location_id=v||null;bizSaveDay(n,'已改库存位置')},{select:true,options:[['','（未指定）']].concat(bizLocations().map(l=>[l.id,l.name])),field:'inventory.'+id+'.location_id'});
    bizField(host,'数量（'+(inv.quantity?inv.quantity.unit:'')+'）',inv.quantity?inv.quantity.value:null,v=>{const n=JSON.parse(JSON.stringify(day));n.inventory.find(y=>y.id===id).quantity.value=v;bizSaveDay(n,'已改库存数量')},{number:true,field:'inventory.'+id+'.quantity.value',placeholder:'留空=未知'});
    host.append(B('删除该库存行','wide',()=>run(async()=>{const n=JSON.parse(JSON.stringify(day));n.inventory=n.inventory.filter(y=>y.id!==id);await bizSaveDay(n,'已删除库存行');selectBiz('day','day')})));
  }else if(kind==='task'){
    const task=bizTasks().find(t=>t.id===id);if(!task)return;
    host.append(E('div','section-title','运输任务（未调度）'));
    bizField(host,'任务名称',task.name,v=>bizUpsert('tasks',Object.assign({},task,{name:v}),'已改任务名'),{field:'task.'+task.id+'.name'});
    const locs=[['','（未指定）']].concat(bizLocations().map(l=>[l.id,l.name+((l.access_points||[]).length?'':'(无接入格)')]));
    bizField(host,'起点位置',task.from_location_id,v=>bizUpsert('tasks',Object.assign({},task,{from_location_id:v||null}),'已改起点'),{select:true,options:locs,field:'task.'+task.id+'.from_location_id'});
    bizField(host,'终点位置',task.to_location_id,v=>bizUpsert('tasks',Object.assign({},task,{to_location_id:v||null}),'已改终点'),{select:true,options:locs,field:'task.'+task.id+'.to_location_id'});
    bizField(host,'货物',task.cargo_id,v=>{const q=Object.assign({},task.quantity||{value:null,unit:'unit'},{unit:bizCargoUnit(v)});bizUpsert('tasks',Object.assign({},task,{cargo_id:v||null,quantity:q}),'已改货物')},{select:true,options:[['','（未指定）']].concat(bizObjects('cargo').map(c=>[c.id,c.name])),field:'task.'+task.id+'.cargo_id'});
    bizField(host,'数量（'+(task.quantity?task.quantity.unit:'')+'）',task.quantity?task.quantity.value:null,v=>bizUpsert('tasks',Object.assign({},task,{quantity:Object.assign({},task.quantity,{value:v})}),'已改数量'),{number:true,field:'task.'+task.id+'.quantity.value',placeholder:'留空=未知'});
    const rr=E('div','biz-props');rr.append(E('div','meta','资源需求（关联类型，不固化设备名）'));
    (task.resource_requirements||[]).forEach((r,i)=>{
      const row=E('div','prow');
      bizField(row,((bizType(r.type_id)||{}).name||r.type_id)+'数量',r.count.value,v=>bizUpsert('tasks',{
        ...task,resource_requirements:task.resource_requirements.map((item,j)=>j===i?{...item,count:{value:v,unit:'unit'}}:item)
      },'已更新资源需求数量'),{integer:true});
      row.append(B('删','',()=>run(()=>bizUpsert('tasks',{...task,resource_requirements:task.resource_requirements.filter((x,j)=>j!==i)},'已删除资源需求'))));rr.append(row);
    });
    host.append(rr);
    host.append(B('＋ 资源需求（按类型）','wide',()=>run(async()=>{const options=bizTypes('vehicle').concat(bizTypes('carrier_tool')).concat(bizTypes('container'));if(!options.length)return msg('请先建运输工具/工装类型',true);
      const tid=prompt('资源类型 id：'+options.map(o=>o.id).join(' / '),options[0].id);if(!tid)return;
      const n=Object.assign({},task,{resource_requirements:(task.resource_requirements||[]).concat([{type_id:tid,count:{value:null,unit:'unit'}}])});
      await bizUpsert('tasks',n,'已加资源需求')})));
    host.append(B('删除该任务','wide',()=>run(async()=>{await bizDelete('tasks',task.id,'已删除任务');selectBiz('day','day')})));
  }else if(kind==='constraint'){
    const c=(BIZ.scenario.constraints||[]).find(x=>x.id===id);if(!c)return;
    host.append(E('div','section-title','约束（无求值器）'));
    bizField(host,'启用',(c.enabled?'true':'false'),v=>bizUpsert('constraints',Object.assign({},c,{enabled:v==='true'}),'已改启用状态'),{select:true,options:[['false','关闭'],['true','启用（会警告 UNSUPPORTED_FEATURE）']],field:'constraint.'+c.id+'.enabled'});
    bizField(host,'约束类型',c.type,v=>bizUpsert('constraints',{...c,type:v},'已更新约束类型'));
    const label=E('label',null,'参数 JSON（仅保存）'),input=E('textarea');
    input.rows=4;input.value=bizJSON(c.parameters);label.append(input);host.append(label);
    host.append(B('保存参数','wide',()=>run(async()=>{
      let parameters;
      try{parameters=JSON.parse(input.value)}catch(e){return msg('参数须为有效的 JSON 对象。',true)}
      await bizUpsert('constraints',{...c,parameters},'已保存约束参数');
    })));
    host.append(B('删除该约束','wide',()=>run(async()=>{await bizDelete('constraints',c.id,'已删除约束');selectBiz('day','day')})));
  }else if(kind==='site'){
    host.append(E('div','section-title','业务面板说明'));
    host.append(E('p','sub','业务 0.1.0 独立文件，与绘图 0.2.0 各自保存、各自 revision；界面上的 location/site/zone 角色对象用属性定义场地与区域属性，不改 layout。'));
    host.append(E('p','sub','求解与 problem_snapshot 未实现；求解一律显示未执行。'));
    if(BIZ.scenario)host.append(E('p','sub','当前业务：'+BIZ.scenario.name+'（rev '+BIZ.scenario.revision+'，'+BIZ.scenario.types.length+' 类型 / '+BIZ.scenario.objects.length+' 对象 / '+(BIZ.scenario.tasks||[]).length+' 任务）'));
  }
}
function renderBizChecks(){
  const host=$('bizChecks');if(!host)return;host.replaceChildren();
  const issues=bizIssues();
  if(!issues.length){host.append(E('div','biz-empty','未发现问题。'+bizSolverCapability().text+'：本阶段只有结构/引用/单位校验。'));return}
  for(const it of issues){const b=B((it.level==='error'?'✕ ':'○ ')+it.text,'biz-check '+it.level,()=>locateIssue(it));b.append(E('small',null,'对象 '+it.kind+'/'+(it.id||'-')+' · 字段 '+(it.field||'-')+' · 点击定位'));host.append(b)}
}
function renderBiz(){if(!$('bizLeft'))return;renderBizHead();renderBizTabs();renderBizList();renderBizDetail();renderBizChecks()}
async function refreshImpact(){
  if(mode!=='biz'||!BIZ.scenario||!token){BIZ.impact=null;return null}
  try{BIZ.impact=await BizApi.impact()}
  catch(e){BIZ.impact=null}   // 影响清单是辅助信息：接口失败不遮挡业务面板本身
  return BIZ.impact;
}
function syncBiz(){if(mode==='biz'){renderBiz();refreshImpact().then(()=>{if(mode==='biz')renderBizHead()})}if(token)BizApi.refresh()}
$('bizFile').onchange=()=>run(async()=>{const f=$('bizFile').files[0];if(!f)return;
  $('bizFile').value='';
  const content=await f.text();
  try{
    try{await BizApi.open(content)}
    catch(e){
      if(e.code!=='LAYOUT_CONFLICT')throw e;
      const target=BIZ.current_layout_ref;
      const ok=await confirmAction({title:'打开并绑定业务文件',lead:'文件原先绑定其他布局版本。确认后尝试保留业务数据，并用当前布局检查其引用与坐标。',facts:[['文件',f.name],['当前布局',state.project.name]],highlight:[],okText:'打开并绑定'});
      if(!ok)return;
      await BizApi.open(content,target);
    }
    msg('已打开业务文件 '+f.name+'，布局已匹配。');
  }catch(e){msg('业务文件打开被拒绝：'+e.message+(e.path?'（'+e.path+'）':''),true,e.code)}});
function setMode(m){
  mode=m;document.querySelectorAll('[data-mode]').forEach(b=>b.classList.toggle('active',b.dataset.mode===m));
  ['drawLeft','bizLeft','drawRight','bizRight'].forEach(id=>{if($(id))$(id).hidden=(id.indexOf('biz')===0)?(m!=='biz'):(m!=='draw')});
  if(m==='biz'){bizPlacing=null;bizPending=null;renderBiz();BizApi.refresh();msg('业务对象模式：画布只用于放置接入格与查看区域，不会改动地形。')}
  else msg('场地绘制模式：已验证的绘制/确认流程不变。');
  draw();
}
function mountBizPanels(){
  const wrap=(host,id)=>{const d=E('div');d.id=id;while(host.firstChild)d.append(host.firstChild);host.append(d);return d};
  const left=document.querySelector('aside.left'),right=document.querySelector('aside.right');
  wrap(left,'drawLeft');wrap(right,'drawRight');
  const bl=E('div'),br=E('div');bl.id='bizLeft';br.id='bizRight';bl.hidden=true;br.hidden=true;
  bl.append(Object.assign(E('div','biz-head'),{id:'bizHead'}),Object.assign(E('div','seg'),{id:'bizTabs'}),Object.assign(E('div'),{id:'bizList'}));
  br.append(Object.assign(E('div'),{id:'bizDetail'}),Object.assign(E('div','biz-sub'),{id:'bizChecksWrap'}));
  br.querySelector('#bizChecksWrap').append(E('div','section-title','校验与缺失（点击定位）'),Object.assign(E('div','biz-checks'),{id:'bizChecks'}));
  left.append(bl);right.append(br);
  let lastPanel=$('annotationTools');
  const panels=[...document.querySelectorAll('#drawLeft .tool-panel')];
  function closeOtherPanels(panel){
    if($('toolLayout').value==='single')for(const other of panels)if(other!==panel)other.open=false;
  }
  for(const panel of panels){
    panel.querySelector('summary').onclick=()=>{if(!panel.open){lastPanel=panel;closeOtherPanels(panel)}};
    panel.addEventListener('toggle',()=>{if(panel.open&&panel.id==='annotationTools'&&(tool==='mark'||tool==='annotation'))closeOtherPanels(panel)});
  }
  $('toolDock').onchange=()=>$('editorWorkspace').dataset.dock=$('toolDock').value;
  $('toolLayout').onchange=()=>{lastPanel.open=true;closeOtherPanels(lastPanel)};
  document.querySelectorAll('[data-mode]').forEach(b=>b.onclick=()=>setMode(b.dataset.mode));
  renderBiz();
}
mountBizPanels();


async function resumePortalProject(identifier){
  if(!identifier)return null;
  const send=async discard=>{
    const res=await fetch('/api/portal/resume',{method:'POST',headers:{'Content-Type':'application/json','X-Editor-Token':token},body:JSON.stringify({kind:'map',id:identifier,discard_confirmed:discard})});
    const body=await res.json();return {res,body};
  };
  let {res,body}=await send(false);
  if(res.status===409&&body.issue?.code==='UNSAVED_PROJECT'){
    const ok=await confirmAction({title:'当前画板有未保存内容',lead:`继续将打开最近工作中的图纸「${identifier}」，当前画板未保存的改动会丢失。`,facts:[['目标对象',identifier],['当前画板',state?.project?.name||'未命名']],notes:['取消：保留当前画板，不改变任何内容。','确认：放弃当前未保存改动并打开目标图纸。']});
    if(!ok){msg('已取消恢复，当前画板未改变。');return null}
    ({res,body}=await send(true));
  }
  if(!res.ok)throw Error(body.issue?.message||'恢复图纸失败');
  return body.state;
}

(async()=>{try{const res=await fetch('/api/state');const s=await res.json();token=s.token;accept(s);
  const project=new URLSearchParams(location.search).get('project');
  let restored=null;
  if(project){
    try{restored=await resumePortalProject(project);if(restored)accept(restored);}
    catch(error){msg('无法恢复图纸：'+error.message+'。可返回“基础信息导入”重新选择最近工作。',true,error.code);}
  }
  resizeCanvas();fit();
  await loadCapabilities();renderCapabilities();renderBizHead();
  await refreshSavedOverlays();
  if(restored)msg('已从最近工作恢复图纸；修改后请点击顶部「存入地图库」写入统一数据库版本。');
  else if(!project)msg('先试画：选择地形 → 拖动涂画 → 创建分区；要供排产/参数模板直接选用，请点顶部「存入地图库」。');}
  catch(e){msg('连接本机服务失败：请先运行“启动场地绘制.cmd”启动本机服务，再刷新本页。',true);$('message').title='详细信息：'+e.message}})();
if($('reloadCapabilities'))$('reloadCapabilities').onclick=()=>run(async()=>{
  await loadCapabilities();renderCapabilities();renderBizHead();
  msg(CAPS?'能力自述已重新读取。':'重新读取失败：后端未返回 /api/capabilities，界面保持「能力未知」。',!CAPS);
});

function renderOverlayButtons(){
  if(!$('replaceOverlay'))return;
  const hasOverlay=state&&layout().extensions?.drawing_geometry?.version==='1';
  const lockedAnn=layers.annotations.locked;
  const hasBoardDxf=Boolean(state?.board_dxf_overlay?.available);
  if($('boardDxfQuickBox'))$('boardDxfQuickBox').hidden=!hasBoardDxf;
  const dxfSource=state?.board_dxf_overlay?.source_name||'关联 DWG/DXF';
  if($('genBoardFullOriginal')){
    $('genBoardFullOriginal').disabled=busy||lockedAnn||!state||!hasBoardDxf;
    $('genBoardFullOriginal').title=busy?'正在处理，请稍候':lockedAnn?'标注/对照通道已锁定，请先解锁':`按当前画板标定直接从「${dxfSource}」展开全部图块与图层生成高清完全原图底图`;
  }
  if($('genBoardVectorLayers')){
    $('genBoardVectorLayers').disabled=busy||lockedAnn||!state||!hasBoardDxf;
    $('genBoardVectorLayers').title=busy?'正在处理，请稍候':lockedAnn?'标注/对照通道已锁定，请先解锁':`按当前画板标定直接从「${dxfSource}」生成可逐层开关的原始矢量分层`;
  }
  $('replaceOverlay').disabled=busy||lockedAnn||!state;
  $('replaceOverlay').title=busy?'正在处理，请稍候':lockedAnn?'标注/对照通道已锁定，请先解锁':'选择本机导出的原始 DWG 叠加图层、拟合图层或系统项目 JSON（保留已绘地形与分区）';
  $('clearOverlay').disabled=busy||lockedAnn||!hasOverlay;
  $('clearOverlay').title=busy?'正在处理，请稍候':lockedAnn?'标注/对照通道已锁定，请先解锁':!hasOverlay?'当前画板没有可清空的叠加图层':'清空当前叠加图层（不影响已绘地形与分区，可撤销）';
  $('savedOverlaySelect').disabled=busy||lockedAnn||!state;
  $('refreshOverlays').disabled=busy||!state;
  $('applySavedOverlay').disabled=busy||lockedAnn||!state||!$('savedOverlaySelect').value;
  $('applySavedOverlay').title=busy?'正在处理，请稍候':lockedAnn?'标注/对照通道已锁定，请先解锁':!$('savedOverlaySelect').value?'请先从下拉框选择本机已导出的图层':'切换为所选图层（保留已绘地形与分区，可撤销）';
  for(const b of ['replaceOverlay','clearOverlay','applySavedOverlay','refreshOverlays','genBoardFullOriginal','genBoardVectorLayers','fitOverlayBtn']){
    if($(b))$(b).setAttribute('aria-disabled',String($(b).disabled));
  }
}

function updateOverlayLayerCount(){
  const groups=state?(layout().extensions?.drawing_geometry?.fitting_layers||[]):[];
  if(!$('overlayLayerCount'))return;
  const checked=groups.filter(g=>overlayLayerVisible.get(g.id)!==false).length;
  $('overlayLayerCount').textContent=`已显示 ${checked} / ${groups.length} 层`;
}

function filterOverlayLayerRows(){
  const q=($('overlayLayerSearch')?.value||'').trim().toLowerCase();
  for(const row of $('systemFittingLayers')?.children||[]){
    const name=(row.dataset.layerName||'').toLowerCase();
    row.hidden=!!q&&!name.includes(q);
  }
}

async function refreshSavedOverlays(){
  if(!$('savedOverlaySelect'))return;
  try{
    const res=await api('list-drawing-overlays',{});
    savedOverlaysList=res.overlays||[];
    const prev=$('savedOverlaySelect').value;
    $('savedOverlaySelect').replaceChildren(new Option(savedOverlaysList.length?`选择本机已导出图层（${savedOverlaysList.length} 份）…`:'暂无本机已导出图层', ''));
    for(const item of savedOverlaysList){
      $('savedOverlaySelect').add(new Option(item.label, item.path));
    }
    if(savedOverlaysList.some(it=>it.path===prev))$('savedOverlaySelect').value=prev;
  }catch(_e){
    // Auxiliary list failure never blocks local file upload.
  }
  renderOverlayButtons();
}

function renderFittingLayers(){
 const panel=$('systemFittingLayers');
 const geometry=layout().extensions?.drawing_geometry||{};
 const hasOverlay=geometry.version==='1';
 const groups=hasOverlay?(geometry.fitting_layers||[]):[];
 const info=$('overlaySourceInfo');
 if(info){
  if(!hasOverlay){
   info.textContent='当前未叠加底图（仅显示网格与已绘内容）。';
   info.className='property';
  }else{
   const pathCount=groups.reduce((s,g)=>s+(g.paths?.length||0),0);
   const ptCount=groups.reduce((s,g)=>s+(g.points?.length||0),0);
   const txtCount=groups.reduce((s,g)=>s+(g.points||[]).filter(p=>p.text).length,0);
   const legacyCount=['walls','aisle_edges','routes','column_candidates','labels'].reduce((s,k)=>s+(geometry[k]?.length||0),0);
   const imgSpec=geometry.image_overlay;
   const kindText=geometry.kind==='full_original'?'完全原图（全块展开高清底图）':geometry.kind==='raw_dwg'?'原始 DWG 矢量分层':geometry.kind==='fitting_layers'?'清洗后拟合图层':'CAD 对照底图';
   const srcName=geometry.source_name||geometry.overlay_meta?.source_name||'';
   const ext=geometry.overlay_meta?.frame?.extent_m;
   const g=layout().grid;
   const mismatch=Array.isArray(ext)&&ext.length===2&&(Math.ceil(ext[0])!==g.columns||Math.ceil(ext[1])!==g.rows);
   const parts=[kindText+(srcName?' · '+srcName:'')];
   if(imgSpec){
    const pxTxt=Array.isArray(imgSpec.pixel_size)?`${imgSpec.pixel_size[0]}×${imgSpec.pixel_size[1]} px`:'高清原图';
    const rLayers=imgSpec.rendered_layers||groups.length;
    parts.push(`${pxTxt} · ${rLayers} 层 · ${ptCount} 点`+(txtCount?`（${txtCount} 文字）`:''));
   }
   else if(groups.length)parts.push(`${groups.length} 层 · ${pathCount} 线 · ${ptCount} 点`+(txtCount?`（${txtCount} 文字）`:''));
   else if(legacyCount)parts.push(`${legacyCount} 条对照要素`);
   if(mismatch)parts.push(`⚠ 图层图幅 ${ext[0]}×${ext[1]}m 与当前画板 ${g.columns}×${g.rows}格 不同`);
   info.textContent=parts.join('\n');
   info.className='property'+(mismatch?' overlay-warn':'');
  }
 }
 if($('overlayDisplayControls'))$('overlayDisplayControls').hidden=!hasOverlay;
 if($('fitOverlayBtn')){
  const ext=geometry.overlay_meta?.frame?.extent_m||(geometry.image_overlay?.bounds_m?[geometry.image_overlay.bounds_m[2],geometry.image_overlay.bounds_m[3]]:null);
  const g=layout().grid;
  const mismatch=hasOverlay&&Array.isArray(ext)&&ext.length===2&&(Math.ceil(ext[0])!==g.columns||Math.ceil(ext[1])!==g.rows);
  $('fitOverlayBtn').hidden=!mismatch;
 }
 const hasText=groups.some(g=>(g.points||[]).some(p=>p.text));
 if($('overlayTextRow'))$('overlayTextRow').hidden=!hasOverlay||!hasText;
 if($('overlayLayerTools'))$('overlayLayerTools').hidden=!hasOverlay||groups.length<2;
 panel.hidden=!hasOverlay||groups.length===0;
 for(const [id,keys] of [['referenceWalls',['walls']],['referenceRoutes',['routes','aisle_edges']],['referenceColumns',['column_candidates']]]){
  $(id).closest('label').hidden=!hasOverlay||(groups.length>0&&!keys.some(key=>geometry[key]?.length));
 }
 const genericHint=$('overlayLegacyHint')||$('drawingReferencePanel').querySelector('p.hint:not(#referenceHint)');
 if(genericHint){if(!genericHint.dataset.original)genericHint.dataset.original=genericHint.textContent;
  genericHint.textContent=!hasOverlay?'可点击上方「更换 / 载入图层」或在「CAD 中间处理」导出原始 DWG 图层直接叠加。':groups.length?'勾选下方图层可实时显隐；更换或清空图层不改动已绘地形与分区。':genericHint.dataset.original;}
 if(!hasOverlay){
  $('promoteDrawing').hidden=true;
  if($('referenceHint'))$('referenceHint').textContent='';
 }else if(groups.length&&!['walls','routes','aisle_edges'].some(key=>geometry[key]?.length)){
  $('promoteDrawing').hidden=true;$('referenceHint').textContent='保留矢量来源对照；可在画板上直接参照描摹或补绘，不自动覆盖格子。';
 }
 const key=JSON.stringify([state.project.project_id,geometry.overlay_id||'',geometry.kind||'',geometry.image_overlay?.data_url?.length||0,groups.map(g=>[g.id,g.paths?.length||0,g.points?.length||0])]);
 if(panel.dataset.key!==key){
  panel.dataset.key=key;
  panel.replaceChildren();
  overlayLayerVisible=new Map(groups.map(g=>[g.id,true]));
  if($('overlayLayerSearch'))$('overlayLayerSearch').value='';
  for(const group of groups){
   const row=document.createElement('label');
   row.className='fitting-layer-row';
   row.dataset.layerName=group.name;
   const box=document.createElement('input');
   box.type='checkbox';box.checked=true;box.dataset.fittingLayer=group.id;
   box.onchange=()=>{overlayLayerVisible.set(group.id,box.checked);updateOverlayLayerCount();draw();};
   const swatch=document.createElement('span');
   swatch.className='overlay-swatch';
   swatch.style.background=overlayLayerColor(group);
   row.append(box,swatch,document.createTextNode(group.name+' · '+((group.paths?.length||0)+(group.points?.length||0))));
   panel.append(row);
  }
 }
 updateOverlayLayerCount();
 filterOverlayLayerRows();
 renderOverlayButtons();
}

if($('overlayVisible'))$('overlayVisible').onchange=()=>draw();
if($('overlayTextVisible'))$('overlayTextVisible').onchange=()=>draw();
if($('overlayOpacity'))$('overlayOpacity').oninput=()=>{if($('overlayOpacityVal'))$('overlayOpacityVal').textContent=$('overlayOpacity').value+'%';draw();};
if($('overlayLayerSearch'))$('overlayLayerSearch').oninput=filterOverlayLayerRows;
if($('overlaySelectAll'))$('overlaySelectAll').onclick=()=>{
  for(const row of $('systemFittingLayers').children){
    if(row.hidden)continue;
    const box=row.querySelector('input[type=checkbox]');
    if(box){box.checked=true;overlayLayerVisible.set(box.dataset.fittingLayer,true);}
  }
  updateOverlayLayerCount();draw();
};
if($('overlaySelectNone'))$('overlaySelectNone').onclick=()=>{
  for(const row of $('systemFittingLayers').children){
    if(row.hidden)continue;
    const box=row.querySelector('input[type=checkbox]');
    if(box){box.checked=false;overlayLayerVisible.set(box.dataset.fittingLayer,false);}
  }
  updateOverlayLayerCount();draw();
};
if($('savedOverlaySelect'))$('savedOverlaySelect').onchange=renderOverlayButtons;
if($('refreshOverlays'))$('refreshOverlays').onclick=()=>run(async()=>{await refreshSavedOverlays();msg(`已刷新本机已导出图层列表（${savedOverlaysList.length} 份）。`);});
if($('replaceOverlay'))$('replaceOverlay').onclick=()=>{
  if(busy||layers.annotations.locked)return;
  $('overlayFile').value='';$('overlayFile').click();
};
async function applyOverlayChange(reqPayload,successMsg){
  const res=await api('replace-drawing-overlay',{base_revision:layout().revision,locked:locked(),...reqPayload});
  if(res.result?.issues?.length){msg(res.result.issues[0].message||'更换叠加图层未完成',true,res.result.issues[0].code);return;}
  accept(res);
  const s=res.overlay_summary;
  const realign=s?.realigned?.shift_m;
  const alignNote=realign?`（已按原图坐标自动对齐偏移 ${realign[0]>=0?'+':''}${realign[0]}m, ${realign[1]>=0?'+':''}${realign[1]}m）`:'';
  const warn=s?.size_mismatch?` 注意：图层图幅 ${s.overlay_frame[0]}×${s.overlay_frame[1]}m 与当前画板 ${s.board_grid[0]}×${s.board_grid[1]}格 不一致。`:'';
  msg(successMsg+alignNote+warn);
  await refreshSavedOverlays();
}
if($('overlayFile'))$('overlayFile').onchange=()=>run(async()=>{
  const file=$('overlayFile').files[0];if(!file)return;
  const content=await file.text();
  await applyOverlayChange({content},`已载入并更换叠加图层「${file.name}」，已绘地形/分区/标注保留不变；可用撤销恢复。`);
});
if($('applySavedOverlay'))$('applySavedOverlay').onclick=()=>run(async()=>{
  const saved_path=$('savedOverlaySelect').value;
  if(!saved_path)return;
  await applyOverlayChange({saved_path},'已切换本机叠加图层，已绘地形/分区/标注保留不变；可用撤销恢复。');
});
if($('clearOverlay'))$('clearOverlay').onclick=()=>run(async()=>{
  await applyOverlayChange({clear:true},'已清空叠加图层，已绘地形/分区/标注保留不变；可用撤销恢复。');
});
async function generateBoardOverlay(exportMode){
  msg('正在展开原 DWG 图块并按当前画板标定生成底图（大图约需 15–25 秒），请稍候…');
  const res=await api('generate-board-raw-overlay',{base_revision:layout().revision,export_mode:exportMode,include_hidden:true,locked:locked()});
  if(res.result?.issues?.length){msg(res.result.issues[0].message||'生成底图未完成',true,res.result.issues[0].code);return;}
  accept(res);
  const st=res.overlay_stats||{};
  const summary=exportMode==='full_original'
    ?`已按当前画板标定叠加「完全原图」（${st.rendered_layers||st.layer_count||0} 层，${st.rendered_segments||0} 条线段）；原有格子、分区与标注保留不变（可撤销）。`
    :`已按当前画板标定叠加原始 DWG 矢量分层（${st.layer_count||0} 层，${st.path_count||0} 线）；原有格子、分区与标注保留不变（可撤销）。`;
  msg(summary);
  await refreshSavedOverlays();
}
if($('genBoardFullOriginal'))$('genBoardFullOriginal').onclick=()=>run(()=>generateBoardOverlay('full_original'));
if($('genBoardVectorLayers'))$('genBoardVectorLayers').onclick=()=>run(()=>generateBoardOverlay('vector_layers'));
if($('fitOverlayBtn'))$('fitOverlayBtn').onclick=()=>{
  if(!state)return;
  const geometry=layout().extensions?.drawing_geometry||{};
  const ext=geometry.overlay_meta?.frame?.extent_m||(geometry.image_overlay?.bounds_m?[geometry.image_overlay.bounds_m[2],geometry.image_overlay.bounds_m[3]]:null);
  const g=layout().grid;
  const w=Array.isArray(ext)&&ext.length===2?Math.max(g.columns,ext[0]):g.columns;
  const h=Array.isArray(ext)&&ext.length===2?Math.max(g.rows,ext[1]):g.rows;
  zoom=Math.max(1,Math.min(54,(canvas.clientWidth-60)/w,(canvas.clientHeight-60)/h));
  panX=(canvas.clientWidth-w*zoom)/2;
  panY=(canvas.clientHeight-h*zoom)/2;
  draw();
  msg(`已缩放适配底图范围（${Math.round(w)}×${Math.round(h)} m）。`);
};
