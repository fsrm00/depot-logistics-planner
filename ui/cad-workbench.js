'use strict';
const $=id=>document.getElementById(id), statuses={pending:'待核',candidate:'候选',confirmed:'已确认'};
let sourceInfo=null;
const editDirty=new Set();
const labels={ground:'地面范围',wall:'墙体',obstacle:'障碍',column:'柱轮廓',aisle:'通道面',zone:'分区',opening:'开口面',station:'工位点',access_point:'出入口点',drawing_label:'位置文字',reference:'普通参考',wall_reference:'墙参考线',aisle_reference:'通道参考线',route_reference:'路线参考',label_reference:'参考文字',column_candidate:'柱候选',ignore:'排除'};
let token,state=null,result=null,saved=null,generated=null,selected=null,pageIndex=0,busy=false,formDirty=false,step=0,exampleAvailable=false;
$('label').add(new Option('保持原值',''));for(const [k,v] of Object.entries(labels))$('label').add(new Option(v,k));
function message(text,error=false){$('status').textContent=text;$('status').classList.toggle('error',error);}
function ref(){if(!state)throw Error('请先载入处理项目');return {id:state.id,revision:state.revision};}
async function api(action,data={}){const response=await fetch('/api/cad-workbench/'+action,{method:'POST',headers:{'Content-Type':'application/json','X-Editor-Token':token},body:JSON.stringify(data)}),body=await response.json();if(!response.ok)throw Error((body.issue?.code||'请求失败')+'：'+(body.issue?.message||body.error));return body;}
function disableResults(){result=null;generated=null;$('agentDecisionFile').value='';$('report').textContent='';$('issues').replaceChildren();$('visualReviewed').checked=false;$('generate').disabled=true;$('activate').disabled=true;$('outputPath').textContent='';$('summary').textContent='设置有修改，请重新执行清洗。';$('afterCanvas').getContext('2d').clearRect(0,0,$('afterCanvas').width,$('afterCanvas').height);$('merges').replaceChildren();}
function setButton(id,reason=''){
 const b=$(id);b.disabled=busy||!token||!!reason;b.title=busy?'正在处理，请稍候':reason;b.setAttribute('aria-disabled',String(b.disabled));
}
function processInput(){
 return {...ref(),output_kind:$('outputKind').value,review_purpose:$('reviewPurpose').value,review_requirements:$('reviewRequirements').value};
}
function reviewReason(){
 if($('outputKind').value!=='formal'||generated)return '';
 if(result?.agent_packet?.blockers.length)return '整图审查有阻断项';
 return result?.agent_decision?.status==='approved'?'':'请先载入通过的整图 Agent 判定';
}
function controls(){
 const formal=$('outputKind').value==='formal',packet=formal?result?.agent_packet:null;
 $('agentSettings').hidden=!formal;
 for(const id of ['outputKind','reviewPurpose','reviewRequirements'])$(id).disabled=busy;
 $('agentDecisionFile').disabled=busy||!!generated;
 $('agentReviewPanel').hidden=!packet;
 $('agentStatus').textContent=packet?.blockers.length?'待处理 · '+packet.blockers.map(code=>({AISLE_EVIDENCE_REQUIRED:'缺少已确认并投影的通道面',TRANSPORT_ANCHORS_REQUIRED:'缺少位于不同格的工位或出入口',NO_VALID_MAP_DRAFT:'尚无有效场地草稿'})[code]||code).join('、'):({
   approved:'整图判定已通过，请完成图面确认。',
   revise:'Agent 判定需返工。',
   reference_only:'Agent 判定仅作参考。'
 })[result?.agent_decision?.status]||'导出资料后，请 Agent 使用 warehouse-map-import Skill 审查，再载入判定。';
 setButton('downloadAgentReview',packet?'':'请先执行清洗');
 setButton('applyAgentReview',packet&&!generated&&$('agentDecisionFile').files.length?'':'请选择当前结果的判定文件');
 const noState=state?'':'请先载入处理项目',dirty=formDirty?'请先应用标定调整':'',items=filtered(),last=Math.max(0,Math.ceil(items.length/80)-1);
 const selectedItem=state?.items.find(i=>i.id===selected),noChanges=Object.keys(changes()).length?'':'请先修改要应用的字段';
 const drawing=$('drawingFile').files[0],localPath=$('drawingPath').value.trim(),inputName=localPath.replace(/"/g,'')||drawing?.name;
 const reasons={extractDrawing:!inputName?'请填写本机图纸完整路径，或选择 DWG / DXF 文件':localPath&&!sourceInfo?.local_path_input?'当前地址是旧服务，不支持路径输入，请使用本轮新打开的工作台':inputName.toLowerCase().endsWith('.dwg')&&!sourceInfo?.dwg_available?'未找到 CAD 引擎，可使用 DXF 或配置 CAD 引擎':'',example:!token?'正在连接本机服务':!exampleAvailable?'未找到本机示范车间成果，请选择中间文件':'',
 loadBundle:$('bundleFile').files.length?'':'请先选择处理项目文件',loadPair:$('inventoryFile').files.length&&$('mappingFile').files.length?'':'请先选择清单及对应规则',loadStandard:$('standardFile').files.length?'':'请先选择归并前标准图形',
 save:noState||dirty,downloadBundle:saved?'':'请先保存处理项目',editOne:noState||dirty||(!selectedItem?'请先选中一个实体':!selectedItem.in_scope?'该实体不在原处理范围内':'')||noChanges,editFiltered:noState||dirty||(items.some(i=>i.in_scope)?'':'筛选范围内无可编辑实体')||noChanges,
 configure:noState||(!formDirty?'标定尚未修改，无需应用':''),process:noState||dirty,prev:noState||(pageIndex<=0?'已是第一页':''),next:noState||(pageIndex>=last?'已是最后一页':''),
 downloadReport:result?'':'请先整理并生成报告',generate:noState||dirty||(!result?.ready?'请先执行清洗并通过当前输出校核':!$('visualReviewed').checked?'请先勾选已核对清洗结果':reviewReason()),activate:generated?'':'请先生成系统视图'};
 for(const [id,reason] of Object.entries(reasons))setButton(id,reason);$('inputReason').textContent=busy?'正在提取，请等待页面显示结果。':reasons.extractDrawing||('输入已就绪：'+inputName+'。点击“提取图纸并进入中间处理”。');
 for(const b of document.querySelectorAll('[data-step]')){b.disabled=busy||(!state&&+b.dataset.step>0);b.title=!state&&+b.dataset.step>0?'请先载入成果':'';b.setAttribute('aria-current',+b.dataset.step===step?'step':'false');}
 setButton('previousStep',step===0?'已是第一步':'');setButton('saveQuick',noState||dirty);
 let target,label,hint;
 if(!state){target='extractDrawing';label='提取图纸并进入中间处理';hint='粘贴本机 DWG / DXF 完整路径即可输入新图纸；也可展开浏览器文件选择。';}
 else if(step===0){target=inputName?'extractDrawing':'continueWorkbench';label=inputName?'提取新图纸':'继续已有处理';hint='入口从DWG开始；也已保留已有进度。可选择新图，或继续原来的处理。';}
 else if(formDirty){target='configure';label='应用标定调整';hint='标定已修改。先应用后，才能继续处理或保存。';}
 else if(step<3){target='process';label='执行清洗并对照';hint='可以直接查看现有规则的处理结果；分类、分组或标定需要时再改。';}
 else if(generated){target='activate';label='在画板打开';hint='结果已生成。打开将切换到场地编辑器，未保存画板会先询问。';}
 else if(result?.ready){target='generate';label='生成系统视图与证据';hint=$('visualReviewed').checked?'生成后可打开到画板；处理进度请用“保存进度”保留。':'先对照图形和归并变化，再勾选“已核对”。';}
 else{target='process';label='执行清洗并对照';hint=result?'请按问题清单修正，再执行清洗。':'先执行清洗，随后才能生成系统视图。';}
 $('primaryAction').textContent=label;$('primaryAction').dataset.target=target;setButton('primaryAction',reasons[target]||'');$('actionHint').textContent=hint;$('stepTitle').textContent=['1 · 图纸输入','2 · 分类与分组','3 · 标定（需要时）','4 · 对照与生成'][step];
}
function gotoStep(value){step=value;['loadStep','editStep','calibrationStep','outputStep'].forEach((id,i)=>$(id).hidden=i!==step);controls();requestAnimationFrame(draw);}
async function run(fn){if(busy)return;busy=true;controls();try{await fn();}catch(e){message(e.message,true);}finally{busy=false;controls();}}
async function file64(id){const file=$(id).files[0];if(!file)throw Error('请选择 '+$(id).parentElement.textContent.trim());const limit=id==='drawingFile'?30000000:80000000;if(file.size>limit)throw Error('文件超过 '+(limit/1000000)+' MB，请先拆成可复核区域');const bytes=new Uint8Array(await file.arrayBuffer());let binary='';for(let i=0;i<bytes.length;i+=16384)binary+=String.fromCharCode(...bytes.subarray(i,i+16384));return btoa(binary);}
function download(value,name){const blob=new Blob([JSON.stringify(value,null,2)],{type:'application/json;charset=utf-8'}),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
function filtered(){const search=$('search').value.toLowerCase();return (state?.items||[]).filter(i=>(!$('layer').value||i.layer===$('layer').value)&&(!$('kind').value||i.type===$('kind').value)&&(!$('reviewFilter').value||i.review===$('reviewFilter').value)&&[i.id,i.layer,i.rule.name||'',i.text||'',i.rule.merge_group||''].join(' ').toLowerCase().includes(search));}
function list(){if(!state)return;const items=filtered(),pages=Math.max(1,Math.ceil(items.length/80));pageIndex=Math.max(0,Math.min(pageIndex,pages-1));$('pageInfo').textContent=`${items.length} 个 · ${pageIndex+1}/${pages} 页`;$('items').replaceChildren();for(const item of items.slice(pageIndex*80,pageIndex*80+80)){const row=document.createElement('tr');row.dataset.id=item.id;row.classList.toggle('selected',item.id===selected);for(const text of [item.id+' / '+item.layer+' / '+item.type,(labels[item.rule.label]||'未分类')+' / '+statuses[item.review]+(item.in_scope?'':' / 原范围外'),item.rule.merge_group||'—']){const cell=document.createElement('td');cell.textContent=text;row.append(cell);}row.tabIndex=0;row.setAttribute('role','button');row.setAttribute('aria-label',item.id+' '+item.layer);row.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();row.click();}};row.onclick=()=>{editDirty.clear();selected=item.id;$('selectedInfo').textContent=JSON.stringify({id:item.id,rule:item.rule,source:item.source},null,2);$('label').value=item.rule.label||'';$('review').value=item.review;$('name').value=item.rule.name||'';$('group').value=item.rule.merge_group||'';$('basis').value=item.rule.basis||item.rule.reason||'';$('width').value=item.rule.width_m||'';$('clearGroup').checked=false;list();draw();controls();};$('items').append(row);}}
function accept(value,fresh=false){editDirty.clear();if(fresh){$('outputKind').value='reference';$('reviewPurpose').value='layout';$('reviewRequirements').value='';$('label').value='';$('review').value='';for(const id of ['name','group','basis','width'])$(id).value='';$('selectedInfo').textContent='请在清单中选择实体。';}state=value;saved=null;formDirty=false;disableResults();$('projectInfo').textContent=`${value.name} · r${value.revision} · ${value.items.length} 个实体 · ${value.mode==='inventory'?'清单与规则':'标准图形'}`;if(fresh){selected=null;pageIndex=0;saved=null;$('savePath').textContent='';for(const [id,values] of [['layer',value.items.map(i=>i.layer)],['kind',value.items.map(i=>i.type)]]){const select=$(id);select.replaceChildren(new Option('全部',''));for(const v of [...new Set(values)].sort())select.add(new Option(v,v));}}fillConfig();list();draw();controls();}
function fillConfig(){const c=state.config,check=c.independent_check||{};$('projectName').value=state.name;for(const [id,v] of Object.entries({originX:c.origin_wcs?.[0],originY:c.origin_wcs?.[1],scale:c.meters_per_unit,columns:c.columns,rows:c.rows,calibrationBasis:c.basis,checkRef:check.source_ref,checkUnits:check.drawing_units,checkMeters:check.expected_m,checkTolerance:check.tolerance_m}))$(id).value=v??'';}
function paths(g){if(!g)return [];if(g.type==='point')return [[g.at]];if(g.type==='rect'){const [a,b,c,d]=g.bounds;return [[[a,b],[c,b],[c,d],[a,d],[a,b]]];}if(g.type==='paths')return g.paths;if(g.type==='surface')return g.polygons.flatMap(p=>[p.outer,...p.holes]);if(g.points)return [g.closed?[...g.points,g.points[0]]:g.points];return [];}
function draw(){if(!state)return;const before=result?.before?.features||state.items.map(i=>({...i,source_ref:i.source})),after=result?.after?.features||[],all=[...before,...after];let x0=Infinity,y0=Infinity,x1=-Infinity,y1=-Infinity;for(const item of all)for(const path of paths(item.geometry))for(const [x,y] of path){x0=Math.min(x0,x);y0=Math.min(y0,y);x1=Math.max(x1,x);y1=Math.max(y1,y);}if(!Number.isFinite(x0))return;const flip=!result?.before&&state.mode==='inventory',zoom=+$('zoom').value;
for(const [id,features] of [['beforeCanvas',before],['afterCanvas',after]]){const canvas=$(id);canvas.width=Math.max(320,canvas.parentElement.clientWidth)*zoom;canvas.height=420*zoom;const ctx=canvas.getContext('2d'),s=Math.min((canvas.width-40)/(x1-x0||1),(canvas.height-40)/(y1-y0||1)),xy=p=>[20+(p[0]-x0)*s,20+(flip?y1-p[1]:p[1]-y0)*s];for(const feature of features){const origins=feature.source_refs||[],hit=feature.id===selected||origins.some(o=>[...(o.instance_path||[]),o.handle].join('/')===selected);ctx.strokeStyle=hit?'#e25822':'#688d80';ctx.fillStyle=ctx.strokeStyle;ctx.lineWidth=hit?3:1;for(const path of paths(feature.geometry)){ctx.beginPath();path.forEach((p,i)=>{const [x,y]=xy(p);if(i)ctx.lineTo(x,y);else ctx.moveTo(x,y);});ctx.stroke();if(path.length===1){const [x,y]=xy(path[0]);ctx.fillRect(x-2,y-2,4,4);}}}}
$('beforeCount').textContent=before.length+' 个';$('afterCount').textContent=after.length?after.length+' 个':'';$('viewNote').textContent=result?.before?'前后为同一米制坐标和同一比例；选中源实体可高亮对应的归并对象。':'原始中间几何预览；清单模式按原图 Y 向上显示。';}
async function load(action,data){if(state&&!confirm('载入将替换工作台当前处理进度，原画板不受影响。已保存或确认继续？'))return;message('正在载入已有中间成果…');accept(await api(action,data),true);gotoStep(1);message('已载入并保留旧规则和范围。可修正分类、归并组，或执行清洗查看已有结果。');}
$('example').onclick=()=>run(()=>load('example',{}));$('loadBundle').onclick=()=>run(async()=>load('load',{bundle_b64:await file64('bundleFile')}));$('loadPair').onclick=()=>run(async()=>load('load',{inventory_b64:await file64('inventoryFile'),mapping_b64:await file64('mappingFile')}));$('loadStandard').onclick=()=>run(async()=>load('load',{standard_b64:await file64('standardFile')}));
for(const id of ['layer','kind','reviewFilter','search'])$(id).addEventListener('input',()=>{pageIndex=0;list();controls();});$('prev').onclick=()=>{pageIndex--;list();controls();};$('next').onclick=()=>{pageIndex++;list();controls();};$('zoom').oninput=draw;
function changes(){const c={};for(const [id,key] of [['label','label'],['review','review'],['name','name'],['group','merge_group'],['basis','basis'],['width','width_m']])if(editDirty.has(id)&&$(id).value!=='')c[key]=id==='width'?+$(id).value:$(id).value;if(editDirty.has('basis')&&$('basis').value)c.reason=$('basis').value;if(editDirty.has('clearGroup')&&$('clearGroup').checked)c.merge_group=null;return c;}
for(const id of ['label','review','name','group','basis','width','clearGroup'])$(id).addEventListener('input',()=>{editDirty.add(id);controls();});
async function edit(ids){if(formDirty)throw Error('标定有未应用的调整，请先应用标定');const c=changes();if(!Object.keys(c).length)throw Error('请填写要修改的字段');accept(await api('edit',{...ref(),entity_ids:ids,changes:c}));message('分类与归并设置已更新，请重新执行清洗；处理项目可随时保存。');}
$('editOne').onclick=()=>run(async()=>{if(!selected)throw Error('请先选择实体');await edit([selected]);});$('editFiltered').onclick=()=>run(async()=>{const ids=filtered().filter(i=>i.in_scope).map(i=>i.id);if(!ids.length)throw Error('当前筛选范围没有可修改实体');if(confirm(`将修改筛选范围内 ${ids.length} 个实体，是否继续？`))await edit(ids);});
const configInputs=['projectName','originX','originY','scale','columns','rows','calibrationBasis','checkRef','checkUnits','checkMeters','checkTolerance'];for(const id of configInputs)$(id).oninput=()=>{formDirty=true;disableResults();controls();};
$('configure').onclick=()=>run(async()=>{const config=structuredClone(state.config);Object.assign(config,{origin_wcs:[+$('originX').value,+$('originY').value],meters_per_unit:+$('scale').value,columns:+$('columns').value,rows:+$('rows').value,basis:$('calibrationBasis').value,independent_check:{source_ref:$('checkRef').value,drawing_units:+$('checkUnits').value,expected_m:+$('checkMeters').value,tolerance_m:+$('checkTolerance').value}});accept(await api('configure',{...ref(),name:$('projectName').value,config}));message('标定已更新，执行清洗时会重新校核独立尺寸。');});
for(const id of ['outputKind','reviewPurpose','reviewRequirements']){
 $(id).addEventListener('input',()=>{disableResults();draw();controls();});
}
$('agentDecisionFile').onchange=()=>controls();
function exportAgentReview(){
 download({...result.agent_packet,clean_drawing:result.after,conversion_report:result.report,draft:result.draft},state.name+'-整图审查资料.json');
}
$('downloadAgentReview').onclick=exportAgentReview;
$('applyAgentReview').onclick=()=>run(async()=>{
 const file=$('agentDecisionFile').files[0];
 if(!file||file.size>500000)throw Error('请选择有效的判定 JSON（不超过 500 KB）');
 result.agent_decision=await api('agent-review',{...ref(),result_id:result.result_id,decision:JSON.parse((await file.text()).replace(/^\uFEFF/,''))});
 $('agentDecisionFile').value='';
 message('已载入整图判定。');
});
$('process').onclick=()=>run(async()=>{if(formDirty)throw Error('请先应用标定调整');gotoStep(3);disableResults();message('正在映射、清洗归并与转换…');result=await api('process',processInput());showResult();message(result.ready?'处理完成。请核对前后变化与问题清单，再生成系统视图。':'处理未通过，已保留可取得的中间结果供核对。',!result.ready);});
function showResult(){if(!result)return;const reportText=JSON.stringify({cleaning:result.cleaning,report:result.report},null,2);$('report').textContent=reportText.slice(0,20000)+(reportText.length>20000?'\n… 预览已截断，点击“下载完整转换报告”查看全部内容。':'');$('issues').replaceChildren();for(const issue of [...(result.report.source_issues||[]),...(result.report.issues||[])]){const li=document.createElement('li');li.textContent=[issue.code,issue.entity_id,issue.detail,issue.reason].filter(Boolean).join(' · ');$('issues').append(li);}$('merges').replaceChildren();for(const m of result.cleaning?.merges||[]){const p=document.createElement('p');p.textContent=`${m.merge_group} / ${labels[m.label]||m.label}：${m.members.length} 个源对象归并为 1 个；${m.measures.metric==='length_m'?'长度（米）':'面积（平方米）'} ${m.measures.before.toFixed(3)} → ${m.measures.after.toFixed(3)}`;$('merges').append(p);}$('summary').textContent=(result.cleaning?`清洗前 ${result.cleaning.before}，清洗后 ${result.cleaning.after}，${result.cleaning.merges.length} 个归并组。`:'')+(result.ready?(result.agent_packet?'预览已生成，请完成整图判定。':'当前输出可生成。'):'当前输出未通过，请查看问题并修正。');draw();}
$('save').onclick=()=>run(async()=>{if(formDirty)throw Error('请先应用标定再保存');saved=await api('save',ref());$('savePath').textContent=saved.path;message('处理项目已保存并回读通过，可下载后重新打开继续。');});$('downloadBundle').onclick=()=>download(saved.bundle,state.name+'-中间处理项目.json');
$('downloadReport').onclick=()=>download({cleaning:result.cleaning,report:result.report},state.name+'-转换报告.json');
$('visualReviewed').onchange=()=>controls();$('generate').onclick=()=>run(async()=>{generated=await api('generate',{...ref(),result_id:result.result_id,review_confirmed:$('visualReviewed').checked});$('outputPath').textContent=generated.path;message('系统视图与清洗证据已生成，当前画板保持不变。');});
$('activate').onclick=()=>run(async()=>{const current=await(await fetch('/api/state')).json();if(current.dirty&&!confirm('当前画板有未保存内容。确定放弃并打开生成视图？取消后可先返回画板保存。'))return;await api('activate',{...ref(),result_id:result.result_id,document_id:current.document_id,base_revision:current.project.layout.revision,discard_confirmed:current.dirty});location.href='/map-editor';});
for(const b of document.querySelectorAll('[data-step]'))b.onclick=()=>gotoStep(+b.dataset.step);
$('previousStep').onclick=()=>gotoStep(Math.max(0,step-1));$('saveQuick').onclick=()=>$('save').click();
$('primaryAction').onclick=()=>{const target=$('primaryAction').dataset.target;if(target==='continueWorkbench'){gotoStep(result?3:1);return;}if(target==='configure')gotoStep(2);$(target).click();};
for(const id of ['drawingFile','bundleFile','inventoryFile','mappingFile','standardFile'])$(id).onchange=controls;
$('drawingPath').oninput=controls;
window.addEventListener('resize',draw);
controls();
fetch('/api/state').then(r=>r.json()).then(async s=>{
 token=s.token;const info=await api('info');sourceInfo=info;exampleAvailable=info.example_available;if(!Object.hasOwn(info,'dwg_available'))throw Error('这个服务版本不支持DWG输入，请使用本轮新打开的工作台地址');$('engineInfo').textContent=info.dwg_available?'已连接本机 AutoCAD：DWG 可直接上传提取。':'未找到本机 CAD 引擎；可用 DXF，或配置 WAREHOUSE_CAD_ENGINE。';
 const current=await api('current');
 const bundle=new URLSearchParams(location.search).get('bundle');
 if(bundle){
  if(current.workspace&&!confirm('载入最近工作将替换工作台当前处理进度，原画板不受影响。确定继续？')){/* keep current */}
  else{
   const response=await fetch('/api/portal/resume',{method:'POST',headers:{'Content-Type':'application/json','X-Editor-Token':token},body:JSON.stringify({kind:'cad',id:bundle})});
   const body=await response.json();
   if(!response.ok)throw Error((body.issue?.code||'恢复失败')+'：'+(body.issue?.message||body.error||'无法载入处理项目'));
   accept(body.workspace,true);generated=null;result=null;gotoStep(1);$('savePath').textContent='已恢复：'+bundle;
   message('已从最近工作恢复 CAD 处理进度。请核对后重新清洗与生成，原始文件未改动。');controls();return;
  }
 }
 if(current.workspace){accept(current.workspace,true);result=current.result;
  if(current.saved_path)$('savePath').textContent='上次保存：'+current.saved_path;
  if(result?.output_path){generated={path:result.output_path};$('outputPath').textContent=result.output_path;}
  if(result){$('outputKind').value=result.output_kind;$('reviewPurpose').value=result.agent_packet?.purpose||'layout';$('reviewRequirements').value=result.agent_packet?.requirements||'';showResult();$('visualReviewed').checked=!!generated;$('summary').textContent=result.ready?'已恢复上次处理结果，可继续对照或生成。':'已恢复处理项目，请查看或重新执行清洗。';}
  gotoStep(0);draw();message('已恢复当前图纸与处理进度。可继续检查，或点击“换一份图纸”。');
 }else message('点击“选择 DWG 图纸”，选定文件后再开始读取。');
 controls();
}).catch(e=>message('连接或载入失败：'+e.message+'。可返回“基础信息导入”重新选择处理进度。',true));

$('extractDrawing').onclick=()=>run(async()=>{
 if(state&&!confirm('提取新图纸将替换工作台当前项目。请先保存进度，确认继续？'))return;
 const drawing=$('drawingFile').files[0],path=$('drawingPath').value.trim();if(!drawing&&!path)throw Error('请填写图纸路径或选择 DWG / DXF');
 message(path?'正在读取指定图纸，原件保持不变…':'正在上传图纸，原件保持不变…');
 const input=path?{source_path:path}:{name:drawing.name,content_b64:await file64('drawingFile')};
 const job=await api('source-start',{...input,reuse_recipe:$('reuseRecipe').checked});
 let status=job;
 while(['queued','running'].includes(status.status)){
  $('extractionStatus').textContent=status.phase+'；日志目录：'+status.evidence_path;message(status.phase);
  await new Promise(resolve=>setTimeout(resolve,700));status=await api('source-status',{job_id:job.id});
 }
 $('extractionStatus').textContent=status.phase+'；日志目录：'+status.evidence_path;
 if(status.status==='cancelled'){message('已取消读取，当前图纸和处理进度保持不变。');return;}
 if(status.status!=='ready')throw Error((status.error||'CAD_SOURCE_FAILED')+'：'+status.phase);
 accept(await api('source-adopt',{job_id:job.id}),true);gotoStep(1);
 $('extractionStatus').textContent=`${status.source_name}：提取 ${status.entity_count} 个实体、${status.layer_count} 个图层。${status.scope_note}`;
 message('DWG / DXF 已进入中间处理。'+status.scope_note+'；请检查分类、标定，再执行清洗。');
});
