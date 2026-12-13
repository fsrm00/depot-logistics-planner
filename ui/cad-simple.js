'use strict';
// User workflow on top of the retained middle-layer operations.
let simplePending=null,activeSourceJob=null,sourceCancelling=false,pickerWaiting=false;
let lastChangeIds=new Set(),drawingHits={beforeCanvas:[],afterCanvas:[]},useSelectedObject=false;
const baseControls=controls,baseAccept=accept,baseDraw=draw,baseMessage=message,baseExtract=$('extractDrawing').onclick;

function advanced(section=0){$('advancedPanel').open=true;gotoStep(section);$('advancedPanel').scrollIntoView({block:'start',behavior:'smooth'});}
function sourceIdentity(){return state?.source_import?.source_name||state?.name||'尚未选择图纸';}
function setPending(file){simplePending=file;$('pendingCard').hidden=false;$('pendingName').textContent=file.name;$('pendingFacts').textContent=`${(file.size/1000000).toFixed(2)} MB${file.sha256?' · 来源 '+file.sha256.slice(0,8):''}`;$('pendingWarn').textContent=(file.historical_scope?'可复用：'+file.historical_scope+'。':'新图：读取后核对范围、比例和用途。')+(state?' 当前项目保留到成功读取新图；可先保存进度。':'');controls();}
function switchView(after){$('beforeView').hidden=after;$('afterView').hidden=!after;$('viewBefore').classList.toggle('active',!after);$('viewAfter').classList.toggle('active',after);requestAnimationFrame(draw);}
function task(text,detail,action,kind='warn'){const div=document.createElement('div');div.className='task '+kind;const strong=document.createElement('strong');strong.textContent=text;const p=document.createElement('p');p.textContent=detail;div.append(strong,p);if(action){const b=document.createElement('button');b.textContent='去处理';b.onclick=action;div.append(b);}$('taskList').append(div);}
function renderTasks(){
 $('taskList').replaceChildren();if(!state)return;
 const c=state.config,check=c.independent_check||{};
 if(!c.basis||!check.source_ref||!(check.expected_m>0))task('先核对图纸比例','填写一处比例依据和另一处独立尺寸，避免单位判断错误。',()=>advanced(2));
 const unknown=state.items.filter(i=>i.in_scope&&!i.rule.label);
 if(unknown.length)task('还有未分类内容',`${unknown.length} 个对象待核。先选择图层，再指定用途。`,()=>{$('layer').focus();});
 const formal=state.items.filter(i=>i.in_scope&&['ground','wall','obstacle','column','aisle','zone','station','access_point','opening'].includes(i.rule.label)&&i.review!=='confirmed');
 if(formal.length&&$('outputKind').value==='formal')task('正式用途尚需确认',`${formal.length} 个对象未确认。正式场地须逐项核实。`,()=>{$('layer').focus();});
 const issues=[...(result?.report?.source_issues||[]),...(result?.report?.issues||[])];
 for(const issue of issues.filter(i=>i.blocking&& !['FILTERED_CAPTURE','PARTIAL_ENTITY_SCOPE'].includes(i.code)).slice(0,5)){
  const calibration=/CALIBRATION|FRAME|UNIT/.test(issue.detail||issue.code);
  task(calibration?'比例或范围需要调整':'有内容需要修正',issue.detail||issue.reason||issue.code,()=>calibration?advanced(2):advanced(1));
 }
 if(result?.native_report)task('可编辑对象草稿已生成',
  '地形格与设备标注已进入系统项目，点击主按钮打开继续编辑。待核内容见转换报告；运输条件仍需单独核对。',null,'ok');
 else if(result?.ready&&result.output_kind==='reference')task('可以生成系统图纸','选择拟合图层后，可生成可编辑对象草稿或矢量参考底图。',null,'ok');
}
function normalControls(){
 baseControls();
 const hasState=!!state,waiting=busy||pickerWaiting;
 $('chooseDrawing').disabled=waiting;$('chooseDrawing').textContent=hasState?'换一份图纸':'选择 DWG 图纸';
 $('emptyView').hidden=hasState;$('drawingViews').hidden=!hasState;$('cleanDetails').hidden=!result?.cleaning;
 $('rawOverlayCard').hidden=!hasState;
 $('quickEdit').hidden=!hasState;$('outputCard').hidden=!hasState;
 $('currentDrawingName').textContent=sourceIdentity();
 $('drawingScope').textContent=hasState?(state.source_import?.scope_note||'已恢复处理项目；图纸用途仍按复核状态区分。'):'选择本机文件，确认后开始读取，原件始终保留。';
 $('workspaceHelp').textContent=hasState?'先看图，再按需要处理以下事项。':'选择图纸后会显示预览，并列出需要核对的内容。';
 $('formalReview').hidden=$('outputKind').value!=='formal';
 $('outputHelp').textContent=$('outputKind').value==='formal'?'正式场地先确认图面，再载入对应审查用途的 Agent 判定。':result?.native_report?'可编辑草稿已保存：地形与设备标注可在物流系统继续修改，运输用途仍需复核。':'在整理后选层，选择可编辑对象草稿或矢量参考底图，再进入画板。';
 $('generate').disabled=waiting||!result?.ready||($('outputKind').value==='formal'&&(!$('visualReviewed').checked||!!reviewReason()));
 const editable=useSelectedObject?!!selected:!!$('layer').value;
 $('applyUse').disabled=waiting||!editable||!Object.keys(changes()).length||formDirty;
 $('applyUse').textContent=useSelectedObject?'应用到这个对象':'应用到这个图层';
 $('undoEdit').disabled=waiting||!state?.can_undo;
 $('selectionScope').textContent=useSelectedObject?'选中对象：'+selected:$('layer').value?`图层 ${$('layer').value} · ${state.items.filter(i=>i.in_scope&&i.layer===$('layer').value).length} 个范围内对象`:'选择一个图层，或点击图形中的线段。';
 $('readProgress').hidden=!activeSourceJob;
 $('cancelSource').disabled=!activeSourceJob||sourceCancelling;
 $('cancelSelection').disabled=waiting;
 $('fittingMode').disabled=waiting;
 for(const input of $('fittingOptions').querySelectorAll('input'))input.disabled=waiting;
 $('generateFitting').disabled=waiting||!result?.after||!fittingSelection.size;
 $('exportFitting').disabled=waiting||!result?.after||!fittingSelection.size;
 $('extractDrawing').disabled=waiting||(!simplePending&&!$('drawingPath').value.trim()&&!$('drawingFile').files.length);
 const primary=$('primaryAction');primary.disabled=waiting;
 $('saveQuick').disabled=waiting||!hasState||formDirty;
 if(simplePending){primary.textContent='开始读取图纸';$('stepTitle').textContent='已选择新图纸';$('actionHint').textContent='确认文件后读取，读取成功前保留原项目。';}
 else if(!hasState){primary.textContent='选择 DWG 图纸';$('stepTitle').textContent='从一份图纸开始';$('actionHint').textContent='点击选择，在系统文件窗口中找到 DWG 或 DXF。';}
 else if(formDirty){primary.textContent='应用比例调整';$('stepTitle').textContent=sourceIdentity();$('actionHint').textContent='先应用尚未提交的比例调整。';}
 else if($('outputKind').value==='formal'&&!result){primary.textContent='生成整图审查资料';$('stepTitle').textContent=sourceIdentity();$('actionHint').textContent='先检查当前用途及格式，并生成供 Agent 审查的资料。';}
 else if($('outputKind').value==='formal'&&reviewReason()){primary.textContent='导出整图审查资料';$('stepTitle').textContent=sourceIdentity();$('actionHint').textContent=reviewReason()+'。完成审查后在「准备生成什么」中载入判定。';}
 else {primary.textContent='生成并打开画板';$('stepTitle').textContent=sourceIdentity();$('actionHint').textContent='“保存进度”供下次继续；“生成并打开”进入场地编辑。';if($('outputKind').value==='formal'&&!$('visualReviewed').checked)primary.disabled=true;}
 if(pickerWaiting){$('stepTitle').textContent='请在系统窗口选择图纸';$('actionHint').textContent='取消文件窗口不会改变当前项目。';}
 if(!waiting&&result?.after&&$('outputKind').value!=='formal'&&!fittingSelection.size){
  primary.disabled=true;$('actionHint').textContent='请在「选择拟合图层」中至少勾选一层。';
 }
 const rawInfo=state?.raw_overlay_info;
 const selectedCount=typeof chosenLayers!=='undefined'?chosenLayers.size:0;
 if($('rawOverlayMode'))$('rawOverlayMode').disabled=waiting||!hasState;
 const scopeSel=$('rawOverlayScope');
 if(scopeSel){
  scopeSel.disabled=waiting||!hasState;
  const optSel=scopeSel.querySelector('option[value="selected"]');
  if(optSel)optSel.textContent=`仅图层概览中勾选的图层（${selectedCount} 层）`;
 }
 if($('rawOverlayIncludeHidden'))$('rawOverlayIncludeHidden').disabled=waiting||!hasState;
 const showFromDxf=!!(rawInfo&&rawInfo.has_source_dxf);
 if($('rawOverlayFromDxfRow'))$('rawOverlayFromDxfRow').hidden=!showFromDxf;
 if($('rawOverlayFromDxf'))$('rawOverlayFromDxf').disabled=waiting||!hasState;
 if($('rawOverlayHint')&&rawInfo?.source_dxf_note)$('rawOverlayHint').textContent='跳过规则筛选与几何合并，按当前比例与原点原封不动导出原始 DWG 图层；'+rawInfo.source_dxf_note;
 const rawReason=!hasState?'请先载入图纸':formDirty?'标定有未应用的调整，请先应用标定':(scopeSel?.value==='selected'&&!selectedCount)?'请先在「图层概览与整合」中勾选至少一个图层':'';
 if($('exportRawOverlay')){$('exportRawOverlay').disabled=waiting||!!rawReason;$('exportRawOverlay').title=waiting?'正在处理，请稍候':rawReason||'按当前标定原封不动导出原始 DWG 图层 JSON';}
 if($('applyRawOverlayToBoard')){$('applyRawOverlayToBoard').disabled=waiting||!!rawReason;$('applyRawOverlayToBoard').title=waiting?'正在处理，请稍候':rawReason||'原封不动导出并直接叠加到当前画板（保留已绘地形与分区）';}
 for(const button of document.querySelectorAll('button')){button.setAttribute('aria-disabled',String(button.disabled));if(!button.disabled)button.title='';}
 renderTasks();
}
controls=normalControls;
accept=function(value,fresh=false){baseAccept(value,fresh);simplePending=null;$('pendingCard').hidden=true;useSelectedObject=false;if(fresh){if($('rawOverlayStatus'))$('rawOverlayStatus').textContent='';if($('layerRawOverlayStatus'))$('layerRawOverlayStatus').textContent='';if($('openBoardAfterOverlay'))$('openBoardAfterOverlay').hidden=true;if($('layerOpenBoardAfterOverlay'))$('layerOpenBoardAfterOverlay').hidden=true;}controls();};
message=function(text,error=false){baseMessage(text,error);if(error)$('workspaceHelp').textContent=text;};

async function chooseLocal(){
 await run(async()=>{
  pickerWaiting=true;controls();message('请在系统文件窗口中选择 DWG / DXF。取消将保留当前项目。');
  try{
   const started=await api('picker-start');let value=started;
   while(value.status==='waiting'){await new Promise(resolve=>setTimeout(resolve,400));value=await api('picker-status',{picker_id:started.id});}
   if(value.status==='cancelled'){message('已取消选图，当前项目保持不变。');return;}
   if(value.status!=='selected'){message(value.message||'本机选择窗口不可用，请用备用选图。',true);advanced(0);$('fallbackFiles').open=true;return;}
   $('drawingPath').value=value.file.path;setPending(value.file);message('已选好图纸。确认文件后点击“开始读取图纸”。');
  }finally{pickerWaiting=false;}
 });
}
async function refreshPreview(){
 result=await api('process',processInput());showResult();renderTasks();controls();
}
$('chooseDrawing').onclick=chooseLocal;
$('cancelSelection').onclick=()=>{simplePending=null;$('drawingPath').value='';$('drawingFile').value='';$('pendingCard').hidden=true;message('已取消本次选择，当前项目保持不变。');controls();};
$('extractDrawing').onclick=async()=>{
 const oldId=state?.id;
 const apiBefore=api;
 // Track only the job started by this explicit read action, for a reachable cancel button.
 api=async function(action,data){const value=await apiBefore(action,data);if(action==='source-start'){activeSourceJob=value.id;controls();}return value;};
 try{
  await baseExtract();
  if(state&&state.id!==oldId){simplePending=null;$('pendingCard').hidden=true;await run(refreshPreview);switchView(false);message(result?.ready?'图纸已读取，可以检查用途，或生成参考画板。':'图纸已读取。请按右侧提示核对比例和用途。',false);}
 }finally{api=apiBefore;activeSourceJob=null;sourceCancelling=false;controls();}
};
$('cancelSource').onclick=async()=>{if(!activeSourceJob)return;sourceCancelling=true;controls();try{await api('source-cancel',{job_id:activeSourceJob});message('正在取消读取，原项目保持不变。');}catch(e){message(e.message,true);}};
$('showAdvanced').onclick=()=>{$('advancedPanel').open=!$('advancedPanel').open;if($('advancedPanel').open)$('advancedPanel').scrollIntoView({block:'start',behavior:'smooth'});};
$('viewBefore').onclick=()=>switchView(false);$('viewAfter').onclick=()=>switchView(true);
$('showChecks').onclick=()=>{$('quickEdit').scrollIntoView({block:'start',behavior:'smooth'});$('layer').focus({preventScroll:true});};
$('layer').addEventListener('change',()=>{selected=null;useSelectedObject=false;editDirty.clear();for(const id of ['label','review','name','group','basis','width'])$(id).value='';$('confirmUse').checked=false;controls();draw();});
$('confirmUse').onchange=()=>{$('review').value=$('confirmUse').checked?'confirmed':'candidate';editDirty.add('review');controls();};
$('applyUse').onclick=()=>run(async()=>{
 const ids=useSelectedObject?[selected]:state.items.filter(i=>i.in_scope&&i.layer===$('layer').value).map(i=>i.id);
 if(!ids.length)throw Error('先选择图层或对象。');
 lastChangeIds=new Set(ids);await edit(ids);$('changeHint').textContent='已修改 '+ids.length+' 个对象，可撤销。';
 await refreshPreview();draw();message('用途修改已应用，图中橙色为本次影响对象。');
});
$('undoEdit').onclick=()=>run(async()=>{accept(await api('undo-edit',ref()));lastChangeIds=new Set();$('changeHint').textContent='已撤销上次修改。';await refreshPreview();message('已撤销，可以继续检查。');});
$('primaryAction').onclick=async()=>{
 if(simplePending){$('extractDrawing').click();return;}
 if(!state){await chooseLocal();return;}
 if(formDirty){$('configure').click();return;}
 await run(async()=>{
  if($('outputKind').value==='formal'){
   if(!result){
    await refreshPreview();
    $('agentReviewPanel').scrollIntoView({block:'nearest'});
    message('整图审查资料已准备。');
    return;
   }
   if(reviewReason()){exportAgentReview();return;}
  }else if(!generated){
   if(!result?.after)await refreshPreview();
   updateFittingLayers();
   if(result?.after){
    if(!fittingSelection.size)throw Error('请至少选择一个拟合图层。');
    await generateSelectedFitting();
   }
  }
  if(!result.ready){message('还有内容需要处理，请查看右侧提示。',true);return;}
  if($('outputKind').value==='formal'&&!$('visualReviewed').checked)throw Error('请确认已核对正式场地的比例、用途和关键位置。');
  if(!generated)generated=await api('generate',{...ref(),result_id:result.result_id,review_confirmed:$('visualReviewed').checked});
  $('outputPath').textContent=generated.path;
  const current=await(await fetch('/api/state')).json();
  if(current.dirty&&!confirm('系统视图已生成。当前画板有未保存内容，确定切换？取消可先保存原画板。')){message('已生成视图，保留当前画板。');return;}
  await api('activate',{...ref(),result_id:result.result_id,document_id:current.document_id,base_revision:current.project.layout.revision,discard_confirmed:current.dirty});
  location.href='/map-editor';
 });
};
$('drawingPath').addEventListener('input',()=>{
 const path=$('drawingPath').value.trim();if(path){setPending({name:path.replace(/"/g,'').split(/[\\/]/).pop(),size:0,note:'点击读取后检查文件。'});$('pendingFacts').textContent='本机路径已填写，读取时会校验文件。';}else{simplePending=null;$('pendingCard').hidden=true;}controls();
});
$('drawingFile').addEventListener('change',()=>{const file=$('drawingFile').files[0];if(file){$('drawingPath').value='';setPending({name:file.name,size:file.size});}controls();});

// Canvas picking shares the exact screen transform used to draw each path.

const fittingLayers=[
 ['architecture','建筑','#3d5362'],
 ['passage','通路','#ad571d'],
 ['track','股道与轨道','#1d6f8a'],
 ['route','路线参考','#406eb1'],
 ['equipment_points','设备点位候选','#a03a67'],
 ['equipment','设备参考轮廓','#653695'],
 ['annotation','文字与标注','#566773'],
 ['other','其他参考','#6b8174']
];
let fittingResult=null,fittingGroups=new Map(),fittingSelection=new Set(),fittingMissingEquipment=[],fittingMissingTrack=[];
const trackLayer=/股道|轨道|走行轨|接触轨|检修坑|检查坑|集水坑|移车台|地沟/;
const equipmentLayer=/设备|装备|工装|电源箱|电源柜|静调|起重机|天车|洗水池|检修平台|架车|转向架|风机|机床|试验台|吹扫|除尘/;
function fitLayer(feature){
 const label=feature.label,src=feature.source_ref||{};
 const layerName=src.effective_layer||src.layer||'';
 if(['wall','wall_reference','column','column_candidate','ground','opening'].includes(label))return 'architecture';
 if(['aisle','aisle_reference'].includes(label))return 'passage';
 if(trackLayer.test(layerName))return 'track';
 if(label==='route_reference')return 'route';
 if(label==='station')return 'equipment_points';
 if(['drawing_label','label_reference','access_point'].includes(label))return 'annotation';
 if(equipmentLayer.test(layerName))return feature.geometry?.type==='point'?'equipment_points':'equipment';
 return 'other';
}
function updateFittingLayers(){
 const drawing=result?.after;
 if(fittingResult!==drawing){
  fittingResult=drawing;
  fittingGroups=new Map(fittingLayers.map(([key])=>[key,[]]));
  const instances=new Map();
  fittingMissingEquipment=[];
  fittingMissingTrack=[];
  const top=new Map((drawing?.features||[]).map(f=>[f.id,f]));
  for(const feature of drawing?.features||[]){
   const key=fitLayer(feature);
   if(!feature.geometry){
    if(key==='equipment')fittingMissingEquipment.push(feature.source_ref);
    else if(key==='track')fittingMissingTrack.push(feature.source_ref);
    continue;
   }
   fittingGroups.get(key).push(feature);
   const parent=feature.source_ref?.instance_path?.[0];
   if(!parent||key!=='equipment')continue;
   let parts=instances.get(parent);
   if(!parts)instances.set(parent,parts=[]);
   parts.push(feature);
  }
  for(const [id,parts] of instances){
   let x0=Infinity,y0=Infinity,x1=-Infinity,y1=-Infinity;
   for(const feature of parts)for(const path of paths(feature.geometry))for(const [x,y] of path){
    x0=Math.min(x0,x);y0=Math.min(y0,y);x1=Math.max(x1,x);y1=Math.max(y1,y);
   }
   if(!Number.isFinite(x0))continue;
   fittingGroups.get('equipment_points').push({
    id:'equipment-point-'+id,label:'equipment_point_candidate',geometry:{type:'point',at:[(x0+x1)/2,(y0+y1)/2]},
    source_ref:top.get(id)?.source_ref||parts[0].source_ref,
    source_feature_ids:parts.map(f=>f.id),basis:'同一设备块实例的已提取轮廓外包中心，仅用于点位对照'
   });
  }
  fittingMissingEquipment=fittingMissingEquipment.filter(source=>!instances.has(
   [...(source.instance_path||[]),source.handle].join('/')
  ));
  const restored=result?.output_path&&result.project?.layout.extensions?.cad_fitting;
  fittingSelection=new Set(restored?restored.selected_layers:fittingLayers.filter(([key])=>key!=='other'&&fittingGroups.get(key).length).map(([key])=>key));
  if(restored){
   $('fittingMode').value=result.native_report?'native':'reference';
   showNativeSummary(result.project,$('fittingMode').value);
  }else $('nativeImportSummary').textContent='';
  if(!fittingSelection.size&&fittingGroups.get('other').length)fittingSelection.add('other');
  $('fittingOptions').replaceChildren();
  for(const [key,label,color] of fittingLayers){
   const count=fittingGroups.get(key).length;
   if(!count)continue;
   const box=document.createElement('input');
   box.type='checkbox';box.value=key;box.checked=fittingSelection.has(key);box.disabled=busy;
   const row=document.createElement('label');
   row.className='check fitting-option';
   const marker=document.createElement('span');
   marker.style.color=color;marker.textContent='●';
   row.append(box,marker,document.createTextNode(label+' '+count));
   box.onchange=()=>{
    if(box.checked)fittingSelection.add(key);else fittingSelection.delete(key);
    $('exportFitting').disabled=!fittingSelection.size;
    $('generateFitting').disabled=!fittingSelection.size;
    generated=null;
    $('nativeImportSummary').textContent='图层选择已改变，请重新生成。';
    controls();
    draw();
   };
   $('fittingOptions').append(row);
  }
 }
  const missingNotes=[];
  if(fittingMissingEquipment.length)missingNotes.push(fittingMissingEquipment.length+' 条设备记录缺几何，未生成点位');
  if(fittingMissingTrack.length)missingNotes.push(fittingMissingTrack.length+' 条股道记录未展开块，可用「从原 DXF 展开/完全原图」叠加');
  $('fittingMissing').textContent=missingNotes.length?missingNotes.join('；')+'。':'';
 $('fittingPanel').hidden=!drawing||$('afterView').hidden||typeof layerModeActive!=='undefined'&&layerModeActive;
 $('exportFitting').disabled=busy||!drawing||!fittingSelection.size;
 $('generateFitting').disabled=busy||!drawing||!fittingSelection.size;
}
function selectedFittingFeatures(){
 return fittingLayers.flatMap(([key,,color])=>fittingSelection.has(key)
  ?(fittingGroups.get(key)||[]).map(feature=>({feature,color})):[]);
}
function fittingPacket(){
 const drawing=fittingResult;
 if(!drawing||result?.after!==drawing||!fittingSelection.size)throw Error('请先清洗并选择图层');
 const layers=fittingLayers.filter(([key])=>fittingSelection.has(key)).map(([key,name])=>({
  id:key,name,features:fittingGroups.get(key)
 }));
 return {format:'CadFittingLayers',version:'0.1',source:drawing.source,workspace_id:state.id,
  revision:state.revision,result_id:result.result_id,frame:drawing.frame,calibration:drawing.calibration,
  cleaning:drawing.cleaning,missing_equipment_sources:fittingMissingEquipment,layers};
}
$('exportFitting').onclick=()=>download(fittingPacket(),state.name+'-拟合图层.json');
$('fittingMode').onchange=()=>{generated=null;$('nativeImportSummary').textContent='导入方式已改变，请重新生成。';};
function showNativeSummary(project,mode){
 const layout=project.layout;
 $('nativeImportSummary').textContent=mode==='native'
  ?`已生成 ${layout.cells.length} 个地形格、${layout.annotations.length} 个位置标注、${(layout.extensions?.map_marks||[]).length} 个候选标记。转换报告保存在结果目录；未确认范围须继续核对。`
  :'已生成所选图层的矢量参考底图。';
}
async function generateSelectedFitting(){
 const packet=fittingPacket();
 const selection=new Set(fittingSelection);
 generated=await api('fitting-generate',{...ref(),result_id:result.result_id,packet,mode:$('fittingMode').value});
 result=(await api('current')).result;
 $('outputKind').value=result.output_kind;
 fittingResult=result.after;
 fittingSelection=selection;
 $('outputPath').textContent=generated.path;
 showNativeSummary(generated.project,generated.mode);
 message('系统图纸已保存。点击「生成并打开画板」进入物流系统编辑。');
}
$('generateFitting').onclick=()=>run(generateSelectedFitting);

function rawOverlayOptions(forceSelected=false){
 const scope=forceSelected?'selected':($('rawOverlayScope')?.value||'all');
 const selected=typeof chosenLayers!=='undefined'?[...chosenLayers]:[];
 return {
  export_mode:$('rawOverlayMode')?.value||'vector_layers',
  layers:scope==='selected'?selected:null,
  include_hidden:!!$('rawOverlayIncludeHidden')?.checked,
  from_source_dxf:Boolean(!$('rawOverlayFromDxfRow')?.hidden&&$('rawOverlayFromDxf')?.checked),
 };
}
function rawOverlaySummaryText(st,mode,prefix){
 if(mode==='full_original'){
  const px=Array.isArray(st.pixel_size)?`${st.pixel_size[0]}×${st.pixel_size[1]}px`:'高清原图';
  return `${prefix}「完全原图」（${px}，${st.rendered_layers||st.layer_count||0} 个图层，${st.rendered_segments||0} 条线段，${st.point_count||0} 个点位/${st.text_count||0} 条文字）`;
 }
 return `${prefix} ${st.layer_count||0} 个原始 DWG 图层（${st.path_count||0} 线、${st.point_count||0} 点、${st.text_count||0} 文字）`;
}
async function exportRawOverlay(forceSelected=false){
 const opts=rawOverlayOptions(forceSelected);
 if(opts.export_mode==='full_original'||opts.from_source_dxf){
  message('正在展开 DWG 图块并生成叠加图层（大图约需 15–25 秒），请稍候…');
 }
 const res=await api('raw-overlay-export',{...ref(),...opts});
 const suffix=opts.export_mode==='full_original'?'-完全原图叠加图层.json':'-原始DWG叠加图层.json';
 download(res.packet,(state.name||'DWG')+suffix);
 const previewUrl=res.packet?.drawing_geometry?.image_overlay?.data_url||'';
 if($('rawOverlayPreviewWrap')&&$('rawOverlayPreview')){
  $('rawOverlayPreview').src=previewUrl;
  $('rawOverlayPreviewWrap').hidden=!previewUrl;
 }
 const text=rawOverlaySummaryText(res.stats||{},opts.export_mode,'已导出')+'，已保存至 '+res.rel_path+'。';
 if($('rawOverlayStatus'))$('rawOverlayStatus').textContent=text;
 if(forceSelected&&$('layerRawOverlayStatus'))$('layerRawOverlayStatus').textContent=text;
 message('叠加图层导出完成。可在画板右侧「更换 / 载入图层」随时切换。');
}
async function applyRawOverlayToBoard(forceSelected=false){
 const opts=rawOverlayOptions(forceSelected);
 if(opts.export_mode==='full_original'||opts.from_source_dxf){
  message('正在展开 DWG 图块并叠加到当前画板（大图约需 15–25 秒），请稍候…');
 }
 const current=await(await fetch('/api/state')).json();
 const res=await api('apply-raw-overlay',{
  ...ref(),
  document_id:current.document_id,
  base_revision:current.project.layout.revision,
  ...opts,
 });
 const previewUrl=res.preview_data_url||'';
 if($('rawOverlayPreviewWrap')&&$('rawOverlayPreview')){
  $('rawOverlayPreview').src=previewUrl;
  $('rawOverlayPreviewWrap').hidden=!previewUrl;
 }
 const st=res.overlay_stats||{};
 const aligned=res.aligned_to_board?'（已自动按当前画板标定对齐）':'';
 const warn=res.overlay_summary?.size_mismatch?` 注意：图层图幅与画板 ${res.overlay_summary.board_grid.join('×')} 格不一致，请先在画板打开正式项目后再切换，或点画板右侧「适配底图视野」。`:'';
 const text=rawOverlaySummaryText(st,opts.export_mode,'已直接叠加')+aligned+'；原有格子、分区与标注保留不变（可撤销）。文件已存：'+res.overlay_rel_path+'。'+warn;
 if($('rawOverlayStatus'))$('rawOverlayStatus').textContent=text;
 if($('openBoardAfterOverlay'))$('openBoardAfterOverlay').hidden=false;
 if(forceSelected&&$('layerRawOverlayStatus'))$('layerRawOverlayStatus').textContent=text;
 if(forceSelected&&$('layerOpenBoardAfterOverlay'))$('layerOpenBoardAfterOverlay').hidden=false;
 message('叠加图层已应用到当前画板，原有绘图进度保留。');
}
if($('rawOverlayScope'))$('rawOverlayScope').onchange=()=>controls();
if($('exportRawOverlay'))$('exportRawOverlay').onclick=()=>run(()=>exportRawOverlay(false));
if($('applyRawOverlayToBoard'))$('applyRawOverlayToBoard').onclick=()=>run(()=>applyRawOverlayToBoard(false));

draw=function(){
 updateFittingLayers();
 if(!state){baseDraw();return;}
 const inspecting=typeof layerModeActive!=='undefined'&&layerModeActive;
 const fitting=!inspecting&&!$('afterView').hidden&&!!result?.after;
 const before=inspecting?state.items:(result?.before?.features||state.items.map(i=>({...i,source_ref:i.source}))),after=inspecting?[]:(result?.after?.features||[]);
 const fitEntries=fitting?selectedFittingFeatures():[];
 const fitColors=new Map(fitEntries.map(({feature,color})=>[feature,color]));
 let x0=Infinity,y0=Infinity,x1=-Infinity,y1=-Infinity;
 let boundsFeatures=[...before,...after];if(inspecting&&fitChosenLayers&&chosenLayers.size){const focused=before.filter(f=>layerPresentation(f).emphasis&&paths(f.geometry).length);if(focused.length)boundsFeatures=focused;}
 if(!fitting)for(const f of boundsFeatures)for(const path of paths(f.geometry))for(const [x,y] of path){x0=Math.min(x0,x);y0=Math.min(y0,y);x1=Math.max(x1,x);y1=Math.max(y1,y);}
 if(fitting&&result.after.frame?.extent_m){[x1,y1]=result.after.frame.extent_m;x0=y0=0;}
 if(!Number.isFinite(x0))return;
 const flip=(inspecting||!result?.before)&&state.mode==='inventory',zoom=+$('zoom').value;
 for(const [id,features] of [['beforeCanvas',before],['afterCanvas',fitting?fitEntries.map(entry=>entry.feature):after]]){
  const canvas=$(id),width=$('drawingViews').clientWidth-34;canvas.width=Math.max(320,width)*zoom;canvas.height=Math.max(350,Math.min(650,innerHeight-350))*zoom;
  const ctx=canvas.getContext('2d'),s=Math.min((canvas.width-40)/(x1-x0||1),(canvas.height-40)/(y1-y0||1)),xy=p=>[20+(p[0]-x0)*s,20+(flip?y1-p[1]:p[1]-y0)*s];drawingHits[id]=[];
  if(fitting&&id==='afterCanvas'){ctx.beginPath();ctx.rect(20,20,x1*s,y1*s);ctx.clip();}
  for(const feature of features){const presentation=inspecting?layerPresentation(feature):{show:true,alpha:1,color:null};if(!presentation.show)continue;const origins=feature.source_refs||[],ids=[feature.id,...origins.map(o=>[...(o.instance_path||[]),o.handle].join('/'))];const hit=ids.includes(selected)||ids.some(i=>lastChangeIds.has(i));ctx.globalAlpha=presentation.alpha;ctx.strokeStyle=hit?'#d56528':presentation.color||fitColors.get(feature)||'#5d8978';ctx.fillStyle=ctx.strokeStyle;ctx.lineWidth=hit?3:presentation.emphasis?2:1;
   for(const path of paths(feature.geometry)){const points=path.map(xy);ctx.beginPath();points.forEach((p,i)=>i?ctx.lineTo(...p):ctx.moveTo(...p));ctx.stroke();if(points.length===1)ctx.fillRect(points[0][0]-2,points[0][1]-2,4,4);drawingHits[id].push({ids,points});}
  }
 }
 $('beforeCount').textContent='原始要素 '+before.length;$('afterCount').textContent=after.length?(fitting?'显示 '+fitEntries.length+' / 清洗后 '+after.length:'整理后 '+after.length):'';
 $('viewNote').textContent=inspecting?'图层概览使用原图坐标。颜色对应源层或工作组；勾选后可隔离、同窗对照或定位。缺几何对象请回查CAD。':fitting?'改变勾选即可叠加对照。块中心点用于设备定位，通路和设备占地仍需核对。':'点击线条选对象，或在右侧按图层指定用途。橙色显示选中或刚修改的内容。';
};
function segmentDistance(p,a,b){const dx=b[0]-a[0],dy=b[1]-a[1],len=dx*dx+dy*dy,t=len?Math.max(0,Math.min(1,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/len)):0;return Math.hypot(p[0]-a[0]-t*dx,p[1]-a[1]-t*dy);}
for(const id of ['beforeCanvas','afterCanvas'])$(id).onclick=event=>{
 if(!state)return;const lookup=new Map(state.items.map(i=>[i.id,i])),r=$(id).getBoundingClientRect(),p=[(event.clientX-r.left)*$(id).width/r.width,(event.clientY-r.top)*$(id).height/r.height];let best=null,distance=10;
 for(const candidate of drawingHits[id]){let d=Infinity;for(let i=0;i<candidate.points.length;i++)d=Math.min(d,i?segmentDistance(p,candidate.points[i-1],candidate.points[i]):Math.hypot(p[0]-candidate.points[0][0],p[1]-candidate.points[0][1]));if(d<distance){const item=candidate.ids.map(key=>lookup.get(key)).find(Boolean);if(item){best=item;distance=d;}}}
 if(best){if(typeof layerModeActive!=='undefined'&&layerModeActive){layerCanvasPick(best);return;}$('layer').value=best.layer;$('search').value=best.id;pageIndex=0;list();const row=[...$('items').children].find(e=>e.dataset.id===best.id);if(row)row.click();useSelectedObject=true;$('confirmUse').checked=best.review==='confirmed';controls();}
};
controls();
