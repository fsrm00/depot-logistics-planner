'use strict';
let layerModeActive=false,chosenLayers=new Set(),layerPage=0,layerViewMode='all',fitChosenLayers=false,workingGroupFocus='';
let layerSession='',layerRenderKey='',layerProposals=[];
const dispositionNames={keep:'保留待核',reference:'参考',exclude:'排除',review:'待确认'};
const priorLayerControls=controls,priorLayerAccept=accept;
function layerColor(name){let value=0;for(const c of name)value=(value*31+c.charCodeAt(0))|0;return `hsl(${Math.abs(value)%360} 48% 39%)`;}
function plannedLayer(item){const plan=state?.layer_plan||{};return plan[JSON.stringify([item.layer,item.type])]||plan[JSON.stringify([item.layer,''])];}
function layerTargets(){const kind=$('layerEntityType').value;return (state?.items||[]).filter(i=>chosenLayers.has(i.layer)&&(!kind||i.type===kind)&&(!workingGroupFocus||plannedLayer(i)?.group_name===workingGroupFocus));}
function layerPresentation(feature){
 if(!layerModeActive)return {show:true,color:null,alpha:1};
 const assignment=plannedLayer(feature),selected=chosenLayers.has(feature.layer)&&(!$('layerEntityType').value||feature.type===$('layerEntityType').value)&&(!workingGroupFocus||assignment?.group_name===workingGroupFocus);
 return {show:layerViewMode!=='selected'||selected,alpha:chosenLayers.size&&!selected&&layerViewMode!=='all'?0.12:1,
  color:layerColor(assignment?.group_name||feature.layer),emphasis:selected};
}
function openLayerExplorer(open){
 layerModeActive=open;document.body.classList.toggle('layers-open',open);$('layerExplorer').hidden=!open;
 if(open){switchView(false);renderLayerExplorer();if(innerWidth<700)$('layerExplorer').scrollIntoView({block:'start'});}
 controls();draw();$('layerExplorer').parentElement.scrollTop=0;
 if(!open&&innerWidth<700)$('drawingViews').scrollIntoView({block:'start'});
}
function showLayerDrawing(){switchView(false);draw();if(innerWidth<700)$('drawingViews').scrollIntoView({block:'start'});}
function chooseLayerNames(names,kind='',mode='ghost',focus=false){chosenLayers=new Set(names);workingGroupFocus='';$('layerVisualCheck').checked=false;$('layerEntityType').value=kind;layerViewMode=mode;fitChosenLayers=focus;layerRenderKey='';controls();showLayerDrawing();}
function layerCanvasPick(item){chooseLayerNames([item.layer],'','ghost',false);message('已从图面选中图层：'+item.layer+'。可在概览中组合或拆分。');}
function visibleLayerRows(){const q=$('layerSearch').value.trim().toLowerCase();return (state?.layer_overview?.layers||[]).filter(r=>[r.name,...r.text_samples,...r.block_samples,...Object.keys(r.groups)].join(' ').toLowerCase().includes(q));}
function textElement(tag,text,className){const el=document.createElement(tag);el.textContent=text;if(className)el.className=className;return el;}
function thumbnail(canvas,row){
 canvas.width=150;canvas.height=75;const ctx=canvas.getContext('2d'),b=row.bounds;
 if(!b||!row.preview.length){ctx.fillStyle='#9a6743';ctx.font='11px sans-serif';ctx.fillText('无可绘几何，需回查',4,38);return;}
 const scale=Math.min(140/(b[2]-b[0]||1),65/(b[3]-b[1]||1));ctx.strokeStyle=layerColor(row.name);ctx.fillStyle=ctx.strokeStyle;
 for(const path of row.preview){ctx.beginPath();path.forEach((p,i)=>{const xy=[5+(p[0]-b[0])*scale,5+(b[3]-p[1])*scale];if(i)ctx.lineTo(...xy);else ctx.moveTo(...xy);if(path.length===1)ctx.fillRect(xy[0]-1,xy[1]-1,2,2);});ctx.stroke();}
}
function renderLayerExplorer(){
 const overview=state?.layer_overview;if(!overview)return;
 const key=state.id+':'+state.revision+':'+$('layerSearch').value+':'+layerPage+':'+[...chosenLayers].sort().join('|');if(key===layerRenderKey)return;layerRenderKey=key;
 const rows=visibleLayerRows(),pages=Math.max(1,Math.ceil(rows.length/30));layerPage=Math.min(layerPage,pages-1);
 $('layerList').replaceChildren();
 for(const row of rows.slice(layerPage*30,layerPage*30+30)){
  const card=document.createElement('div');card.className='layer-row';const label=document.createElement('label');label.className='check';const box=document.createElement('input');box.type='checkbox';box.checked=chosenLayers.has(row.name);box.setAttribute('aria-label','勾选图层 '+row.name);
  box.onchange=()=>{workingGroupFocus='';$('layerVisualCheck').checked=false;if(box.checked)chosenLayers.add(row.name);else chosenLayers.delete(row.name);layerViewMode='ghost';layerRenderKey='';controls();draw();};
  label.append(box,textElement('strong',row.name));card.append(label);
  const detail=document.createElement('div');detail.className='layer-row-detail';const canvas=document.createElement('canvas');canvas.title='抽样预览，完整已提取几何请点只看';thumbnail(canvas,row);detail.append(canvas);
  const facts=document.createElement('div');facts.append(textElement('p',`实体 ${row.count.toLocaleString()} · 可绘 ${row.drawable.toLocaleString()} · 范围内 ${row.in_scope.toLocaleString()}`));facts.append(textElement('p',Object.entries(row.types).map(([k,v])=>k+' '+v).join(' / '),'hint'));
  if(row.text_samples.length)facts.append(textElement('p','文字：'+row.text_samples.slice(0,2).join(' / '),'hint'));
  if(row.block_samples.length)facts.append(textElement('p','块：'+row.block_samples.slice(0,2).join(' / '),'hint'));
  if(row.warnings.length)facts.append(textElement('p',row.warnings[0],'layer-warning'));
  const suggestion=textElement('p','规则候选：'+dispositionNames[row.suggestion.disposition]+' · '+row.suggestion.reason,'hint');facts.append(suggestion);
  if(Object.keys(row.groups).length)facts.append(textElement('p','工作组：'+Object.keys(row.groups).join(' / '),'hint'));
  detail.append(facts);card.append(detail);const only=textElement('button','只看此层');only.onclick=()=>chooseLayerNames([row.name],'','selected',true);card.append(only);$('layerList').append(card);
 }
 $('layerPageInfo').textContent=`${rows.length} 层 · ${layerPage+1}/${pages}`;$('prevLayers').disabled=busy||layerPage===0;$('nextLayers').disabled=busy||layerPage>=pages-1;
 $('workingGroupList').replaceChildren();$('workingGroupCount').textContent=overview.groups.length;
 for(const group of overview.groups){const div=document.createElement('div');div.className='working-group';div.append(textElement('strong',group.name),textElement('p',`${dispositionNames[group.disposition]} · ${group.layers.length} 个源层 · ${group.count} 个源对象`));const b=textElement('button','查看这组');b.onclick=()=>{chosenLayers=new Set(group.layers);$('layerEntityType').value='';workingGroupFocus=group.name;layerViewMode='selected';fitChosenLayers=true;layerRenderKey='';controls();showLayerDrawing();message('正在查看工作组。修改前请重新勾选源图层，确认影响数量。');};div.append(b);$('workingGroupList').append(div);}
}
controls=function(){
 priorLayerControls();const overview=state?.layer_overview,ready=!!overview,waiting=busy||pickerWaiting;
 $('layerSelectionBar').hidden=!layerModeActive;
 $('openLayers').disabled=waiting||!ready;$('openLayers').title=state&&!ready?'当前后台尚未提供图层概览，请使用新版服务':'';
 if(!ready){$('layerStats').textContent='';return;}
 if(layerSession!==state.id){layerSession=state.id;chosenLayers.clear();layerProposals=[];layerRenderKey='';workingGroupFocus='';layerViewMode='all';fitChosenLayers=false;layerPage=0;$('layerProposalList').replaceChildren();$('layerReviewPaths').textContent='';const kinds=[...new Set(state.items.map(i=>i.type))].sort();$('layerEntityType').replaceChildren(new Option('全部实体类型',''));for(const kind of kinds)$('layerEntityType').add(new Option(kind,kind));}
 $('layerStats').textContent=`图层概览：${overview.total_entities.toLocaleString()} 个实体 · ${overview.occupied_layers} 个有实体层 · ${overview.empty_layers.length} 个声明空层 · ${overview.missing_geometry.toLocaleString()} 个无可绘几何`;
 $('layerTotals').textContent=`共 ${overview.declared_layers} 个声明层，${overview.occupied_layers} 个有实体层。空层不参与实物映射。`;
 $('layerGeometryWarning').textContent=overview.missing_geometry?`${overview.missing_geometry.toLocaleString()} 个实体缺几何，不能因隔离预览空白就排除。含块/填充的层请核对提取范围。`:'';
 const targets=layerTargets(),selected=chosenLayers.size>0;
 $('selectedLayersInfo').textContent=`已勾选 ${chosenLayers.size} 层，当前选择 ${targets.length.toLocaleString()} 个实体（可绘 ${targets.filter(i=>paths(i.geometry).length).length.toLocaleString()} 个）。`;
 $('selectedLayerChips').replaceChildren();for(const name of chosenLayers){const chip=textElement('button',name+' ×');chip.title='取消勾选 '+name;chip.style.borderColor=layerColor(name);chip.disabled=waiting;chip.onclick=()=>{chosenLayers.delete(name);workingGroupFocus='';$('layerVisualCheck').checked=false;layerRenderKey='';controls();draw();};$('selectedLayerChips').append(chip);}
 const shown=new Set(visibleLayerRows().map(r=>r.name)),hidden=[...chosenLayers].filter(name=>!shown.has(name));
 $('hiddenLayerSelectionNote').textContent=hidden.length?`注意：${hidden.length} 个已选层不在当前搜索结果中：${hidden.join('、')}。搜索和“显示全图”保留勾选；可用上方名称移除。`:'';
 $('layerApplySummary').textContent=selected?`本次对象：${[...chosenLayers].join('、')}；${$('layerEntityType').value||'全部类型'}；${targets.length.toLocaleString()} 个实体（范围内 ${targets.filter(i=>i.in_scope).length.toLocaleString()}）。`:'先从图面或列表选择源图层。';
 if(hidden.length)$('layerApplySummary').textContent+=' 包含搜索结果外的勾选层，请核对名称。';
 $('viewAfter').disabled=waiting||layerModeActive;$('viewAfter').title=layerModeActive?'退出图层概览后查看几何清洗结果':'';
 for(const id of ['isolateLayers','compareLayers','fitLayerSelection','clearLayerSelection'])$(id).disabled=waiting||!selected;
 const rawLayerReason=formDirty?'标定有未应用的调整，请先应用标定':!selected?'请先在下方列表勾选至少一个源图层':'';
 if($('exportCheckedRawLayers')){$('exportCheckedRawLayers').disabled=waiting||!!rawLayerReason;$('exportCheckedRawLayers').title=waiting?'正在处理，请稍候':rawLayerReason||'原封不动导出已勾选的源图层（JSON）';}
 if($('applyCheckedRawLayers')){$('applyCheckedRawLayers').disabled=waiting||!!rawLayerReason;$('applyCheckedRawLayers').title=waiting?'正在处理，请稍候':rawLayerReason||'将勾选的源图层直接叠加到当前画板（保留已绘地形与分区）';}
 $('showAllLayers').disabled=waiting;$('selectLayerPage').disabled=waiting||!visibleLayerRows().length;
 $('applyLayerGroup').disabled=waiting||!targets.some(i=>i.in_scope)||!!workingGroupFocus||!$('workingGroupName').value.trim()||!$('layerPlanBasis').value.trim()||!$('layerVisualCheck').checked;
 $('clearLayerPlan').disabled=waiting||!selected||!!workingGroupFocus;$('undoLayerGroup').disabled=waiting||!state.can_undo;
 $('exportLayerReview').disabled=waiting;$('downloadLayerReview').disabled=waiting;$('loadLayerProposal').disabled=waiting||(!$('layerProposalFile').files.length&&!$('layerProposalText').value.trim());
 if(layerModeActive)renderLayerExplorer();
 for(const button of document.querySelectorAll('#layerExplorer button,#openLayers,#viewAfter'))button.setAttribute('aria-disabled',String(button.disabled));
};
accept=function(value,fresh=false){priorLayerAccept(value,fresh);layerRenderKey='';controls();};
$('openLayers').onclick=()=>openLayerExplorer(true);$('closeLayers').onclick=()=>openLayerExplorer(false);
$('layerSearch').oninput=()=>{layerPage=0;layerRenderKey='';controls();};
$('prevLayers').onclick=()=>{layerPage--;layerRenderKey='';controls();};$('nextLayers').onclick=()=>{layerPage++;layerRenderKey='';controls();};
$('selectLayerPage').onclick=()=>{workingGroupFocus='';$('layerVisualCheck').checked=false;chosenLayers=new Set(visibleLayerRows().map(r=>r.name));layerRenderKey='';layerViewMode='ghost';controls();draw();};
$('clearLayerSelection').onclick=()=>chooseLayerNames([]);
if($('exportCheckedRawLayers'))$('exportCheckedRawLayers').onclick=()=>run(()=>exportRawOverlay(true));
if($('applyCheckedRawLayers'))$('applyCheckedRawLayers').onclick=()=>run(()=>applyRawOverlayToBoard(true));
$('isolateLayers').onclick=()=>{layerViewMode='selected';fitChosenLayers=true;showLayerDrawing();};
$('compareLayers').onclick=()=>{layerViewMode='ghost';fitChosenLayers=false;showLayerDrawing();};
$('fitLayerSelection').onclick=()=>{fitChosenLayers=true;showLayerDrawing();};
$('showAllLayers').onclick=()=>{workingGroupFocus='';layerViewMode='all';fitChosenLayers=false;showLayerDrawing();};
$('backToLayerDrawing').onclick=showLayerDrawing;
$('layerEntityType').onchange=()=>{workingGroupFocus='';$('layerVisualCheck').checked=false;controls();draw();};
for(const id of ['layerDisposition','layerPurpose'])$(id).addEventListener('input',()=>{$('layerVisualCheck').checked=false;controls();});
for(const id of ['workingGroupName','layerPlanBasis','layerPurpose','layerDisposition','layerVisualCheck'])$(id).addEventListener('input',controls);
$('applyLayerGroup').onclick=()=>run(async()=>{
 const data={...ref(),layers:[...chosenLayers],entity_type:$('layerEntityType').value,group_name:$('workingGroupName').value,disposition:$('layerDisposition').value,label:$('layerPurpose').value,basis:$('layerPlanBasis').value,visual_checked:$('layerVisualCheck').checked};
 accept(await api('layer-plan',data));$('layerVisualCheck').checked=false;layerRenderKey='';controls();draw();message('工作组已应用。原层与源ID保留；正式用途仍按复核状态校验。请保存进度。');
});
$('undoLayerGroup').onclick=()=>run(async()=>{accept(await api('undo-edit',ref()));$('layerVisualCheck').checked=false;layerRenderKey='';controls();draw();message('已撤销上次修改／图层整合。');});
$('clearLayerPlan').onclick=()=>run(async()=>{accept(await api('layer-plan-clear',{...ref(),layers:[...chosenLayers]}));layerRenderKey='';controls();draw();message('已恢复勾选源层的原规则；语义仍按复核状态确认。');});
$('downloadLayerReview').onclick=()=>run(async()=>download(await api('layer-review',ref()),state.name+'-图层审查资料.json'));
$('exportLayerReview').onclick=()=>run(async()=>{const value=await api('layer-export',ref());$('layerReviewPaths').textContent='事实与候选资料：'+value.path+'\n抽样图册：'+value.atlas_path;message('Agent审查资料和图册已另存。建议导入后仍需逐组看图确认。');});
$('layerProposalFile').onchange=()=>{$('layerProposalText').value='';controls();};
$('layerProposalText').oninput=()=>{$('layerProposalFile').value='';controls();};
$('loadLayerProposal').onclick=()=>run(async()=>{
 const file=$('layerProposalFile').files[0],text=$('layerProposalText').value.trim();if((file?.size||text.length)>2000000)throw Error('建议文件或文本须在2 MB以内');
 const proposal=JSON.parse((text||await file.text()).replace(/^\uFEFF/,'')),value=await api('layer-proposal-check',{...ref(),proposal});layerProposals=value.groups;$('layerProposalList').replaceChildren();
 for(const group of layerProposals){const div=textElement('div','Agent建议（待图面确认）：'+group.group_name+' · '+dispositionNames[group.disposition]+' · '+group.count+' 个对象');const b=textElement('button','查看并核对这组');b.onclick=()=>{chooseLayerNames(group.layers,group.entity_type,'selected',true);$('workingGroupName').value=group.group_name;$('layerDisposition').value=group.disposition;$('layerPurpose').value=group.label;$('layerPlanBasis').value=group.basis;$('layerVisualCheck').checked=false;controls();message('已载入这组建议，尚未应用。请查看图面、补充依据后确认。');};div.append(b);$('layerProposalList').append(div);}
 message('Agent建议已校验，尚未改变任何分组或用途。');
});
controls();
