'use strict';
// Script output is saved first. Agent review and patch application operate on it.
const repairPanel=document.createElement('fieldset');
repairPanel.id='postOutputRepairPanel';
repairPanel.hidden=true;
repairPanel.innerHTML='<legend>输出后 Agent 整改</legend><p id="postOutputRepairStatus" class="hint" role="status"></p><button id="exportOutputRepairTask" type="button">导出 Agent 整改任务</button><label>载入 Agent 整改补丁<input id="outputRepairFile" type="file" accept=".json,application/json"></label><button id="applyOutputRepair" type="button" disabled>应用到输出图纸</button>';
$('nativeImportSummary').after(repairPanel);
repairPanel.tabIndex=-1;
repairPanel.style.scrollMarginTop='16px';
const repairJump=document.createElement('button');
repairJump.id='jumpOutputRepair';repairJump.type='button';repairJump.textContent='输出后整改';
repairJump.hidden=true;
$('primaryAction').before(repairJump);
repairJump.onclick=()=>{repairPanel.scrollIntoView({block:'start',behavior:'instant'});repairPanel.focus({preventScroll:true});};
let outputRepairPlan=null,outputRepairInput='';
const controlsBeforeOutputRepair=controls;
controls=function(){
 controlsBeforeOutputRepair();
 const task=result?.repair_task,report=result?.repair_report;
 repairPanel.hidden=!task;
 repairJump.hidden=!task;
 repairJump.disabled=busy;
 repairJump.setAttribute('aria-disabled',String(busy));
 if(!task)return;
 if(outputRepairInput!==task.input_sha256){outputRepairPlan=null;$('outputRepairFile').value='';outputRepairInput=task.input_sha256;}
 $('postOutputRepairStatus').textContent=report
  ?`Agent 已补充 ${report.changed_cell_count} 格，${report.unresolved.length} 项待核。整改另存为新图，原脚本输出保留。`
  :'脚本已自动生成并保存原生图纸。下一步由 Agent 对这份输出图纸检查并补充；完成后载入整改补丁。';
 $('exportOutputRepairTask').disabled=busy;
 $('exportOutputRepairTask').setAttribute('aria-disabled',String(busy));
 const reason=report?'当前输出已应用整改；继续整改需对新图重新审查':!outputRepairPlan?'先载入与输出图纸对应的 Agent 整改补丁':'';
 $('applyOutputRepair').disabled=busy||!!reason;
 $('applyOutputRepair').setAttribute('aria-disabled',String(busy||!!reason));
 $('applyOutputRepair').title=reason;
};
$('exportOutputRepairTask').onclick=()=>download(result.repair_task,state.name+'-输出后Agent整改任务.json');
$('outputRepairFile').onchange=()=>run(async()=>{
 const file=$('outputRepairFile').files[0];if(!file)return;
 outputRepairPlan=null;
 const plan=JSON.parse((await file.text()).replace(/^\uFEFF/,''));
 if(plan.format!=='CadAgentRepairPlan'||plan.input_sha256!==result?.repair_task?.input_sha256)
  throw Error('整改补丁与当前输出图纸不对应，请由 Agent 检查当前输出版本。');
 outputRepairPlan=plan;message('Agent 整改补丁已载入，点击「应用到输出图纸」另存整改结果。');
});
$('applyOutputRepair').onclick=()=>run(async()=>{
 if(!outputRepairPlan)throw Error('请先载入 Agent 整改补丁');
 generated=await api('apply-output-repair',{...ref(),result_id:result.result_id,plan:outputRepairPlan});
 result=(await api('current')).result;
 $('outputPath').textContent=generated.path;
 showNativeSummary(generated.project,'native');
 message('Agent 整改已应用并另存。点击主按钮打开整改图纸，原脚本输出保持不变。');
});
controls();
