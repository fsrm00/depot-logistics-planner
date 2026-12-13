/* Production workflow: persisted drawing -> Python compiler/solver/validator -> immutable projection (欧氏) 或 grid 结果 + solution_set。
   路由规则：由**已保存**的 layout.extensions.routing_profile 决定（mode=grid_vrptw → /api/grid/*，否则原 benchmark 流程）。
   grid 流程绝不调用 visualization/load（欧氏投影明确拒绝 grid，避免绕障后投成穿墙直线）。 */
(() => {
  let compiled=null, result=null, projection=null, solutionSet=null, validated=null, runId=null;
  let confirmLoad=false, registered=false, compiledText=null, resultText=null, solutionSetText=null, importedText=null;
  const status=text=>{$('workflowStatus').textContent=text};
  const savedProfile=()=>layout().extensions?.routing_profile||null;
  const isGrid=()=>savedProfile()?.mode==='grid_vrptw';
  function errorText(error){
    const issue=error.issue||{};
    const lines=['未完成：['+(issue.code||'ERR')+'] '+(issue.message||error.message)];
    if(Array.isArray(issue.node_ids)&&issue.node_ids.length)lines.push('node_ids：'+issue.node_ids.join(', '));
    if(Array.isArray(issue.cells)&&issue.cells.length){const shown=issue.cells.slice(0,10).map(c=>Array.isArray(c)?'('+c.join(',')+')':JSON.stringify(c));lines.push('cells：'+shown.join(' ')+(issue.cells.length>10?' …共'+issue.cells.length+'格':''));}
    if(issue.path)lines.push('path：'+issue.path);
    if(issue.details&&Object.keys(issue.details).length)lines.push('details：'+JSON.stringify(issue.details));
    return lines.join('\n');
  }
  async function post(route,data,raw=false){
    const response=await fetch('/api/'+route,{method:'POST',headers:{'Content-Type':'application/json','X-Editor-Token':token},body:raw?data:JSON.stringify(data)});
    const text=await response.text();let value={};try{value=text?JSON.parse(text):{}}catch(e){value={}}
    if(!response.ok){const error=Error((value.issue&&value.issue.message)||value.error||('HTTP '+response.status));error.issue=value.issue||{code:'HTTP_'+response.status};throw error}
    if(route==='benchmark/compile_scene'||route==='grid/compile')compiledText=text;
    if(route==='benchmark/solve'||route==='grid/solve')resultText=text;
    if(route==='grid/solution_set')solutionSetText=text;
    return value;
  }
  function matching(){return registered&&compiled&&state&&!state.dirty&&compiled.scene_hash===state.scene_ref?.scene_hash}
  window.refreshWorkflow=()=>{
    const profile=savedProfile(), wanted=$('routingMode').value, gridSaved=isGrid();
    $('routingProfileStatus').textContent = profile
      ? ('已保存 profile：mode='+profile.mode+' · travel_time_per_step='+profile.travel_time_per_step+
         (wanted!==(gridSaved?'grid':'euclidean')?' ｜ 与上方选择不一致：需「应用」并保存后才生效':''))
      : '当前未配置 routing_profile：编译走原欧氏 benchmark。选择 grid →「应用 routing_profile」→ 保存后可网格编译。';
    $('gridStepTime').value = profile && profile.travel_time_per_step ? profile.travel_time_per_step : ($('gridStepTime').value||1);
    $('compileScene').disabled = !scene() || state.dirty || (wanted==='grid' && !gridSaved);
    $('solveScene').disabled = !matching();
    $('exportPlan').disabled = !result;
    $('openPlan').hidden = !(projection || runId);
    if(runId) $('openPlan').href='/grid-viewer?run_id='+encodeURIComponent(runId);
    else if(projection) $('openPlan').href='/plan-viewer?projection='+encodeURIComponent(projection.identity.projection_id);
    $('openPlan').textContent = runId ? '③ 打开网格查看器（逐格路径）' : '③ 打开只读方案';
  };
  async function work(operation){await run(async()=>{try{await operation()}catch(error){const text=errorText(error);status(text);message(text,true);throw error}finally{refreshWorkflow()}})}
  window.applyRoutingProfile=()=>work(async()=>{
    const wanted=$('routingMode').value;
    if(wanted==='euclidean'){
      const profile=savedProfile();
      if(profile)await command('clear_routing_profile',{});
      status(profile?'已切回欧氏模式（未保存）。请保存场景后重新编译。':'欧氏模式：未写 routing_profile，编译走原 benchmark 流程。');
      return;
    }
    const step=Number($('gridStepTime').value);
    if(!Number.isInteger(step)||step<1)throw Error('travel_time_per_step 须为 ≥1 的整数（抽象时间/步，不是 m/s）');
    status('正在写入 routing_profile（mode=grid_vrptw, travel_time_per_step='+step+'）…');
    await command('configure_routing_profile',{profile:{version:'0.1.0',mode:'grid_vrptw',travel_time_per_step:step}});
    status('routing_profile 已写入（未保存）。请点「保存场景」，保存后才能网格编译。');
  });
  $('loadC101').onclick=()=>work(async()=>{
    if(state.dirty&&!confirmLoad){confirmLoad=true;status('当前场景未保存。如需保留，请先保存。再次点击“载入 C101 绘图案例”将切换场景。');return}
    confirmLoad=false;
    const response=await fetch('/c101-scene.json');if(!response.ok)throw Error('绘图案例读取失败');
    accept(await api('open',{content:await response.text()}));compiled=null;result=null;projection=null;solutionSet=null;runId=null;
    status('C101 绘图文件已重开：101 节点。可到场地画板画墙/障碍 → 保存 → 回本页「重新载入当前文档」→ 选 grid 应用并保存 → 编译。');
  });
  $('applyRoutingProfile').onclick=()=>window.applyRoutingProfile();
  $('compileScene').onclick=()=>work(async()=>{
    const grid=isGrid();
    status(grid?'正在从已保存场景编译（grid_vrptw，四邻接 BFS）…':'正在从已保存场景编译（欧氏 benchmark）…');
    compiled = grid
      ? await post('grid/compile',{version:'0.1.0',document_id:state.document_id,base_revision:layout().revision,scene_hash:state.scene_ref.scene_hash})
      : await post('benchmark/compile_scene',{version:'0.1.0',document_id:state.document_id,base_revision:layout().revision,scene_hash:state.scene_ref.scene_hash});
    importedText=null;registered=true;result=null;projection=null;solutionSet=null;validated=null;runId=null;
    status('编译完成（'+(grid?'grid_vrptw':'solomon_vrptw')+'）：'+compiled.problem_id+'\n输入 '+compiled.input_hash+'\n场景 '+compiled.scene_hash+
      (grid?'\n网格 '+(compiled.routing?.grid_hash||'—')+' · adjacency '+(compiled.routing?.adjacency??'—')+' · '+(compiled.routing?.algorithm||'')+
        '\n通行 kinds：'+((compiled.routing?.passable_kinds||[]).join('/')||'—')+'\n（编译只读已保存画板，不重读原始数据集）'
        :'\n数据来自绘图几何与节点属性。'));
  });
  $('solveScene').onclick=()=>work(async()=>{
    const limit=Number($('solveBudget').value);if(!Number.isInteger(limit)||limit<1||limit>60)throw Error('求解预算须为 1–60 的整数秒');
    if(!matching())throw Error('场景已变化，请保存并重新编译');
    if(isGrid()){
      status('正在 grid 求解并独立校验，预算 '+limit+' 秒…');$('solveScene').disabled=true;
      result=await post('grid/solve',{version:'0.1.0',problem_id:compiled.problem_id,input_hash:compiled.input_hash,options:{engine:'ortools_routing',time_limit_s:limit,seed:0,scale:1000}});
      runId=result.run_id||null;
      validated=await post('grid/validate',{version:'0.1.0',problem_id:compiled.problem_id,input_hash:compiled.input_hash,result});
      solutionSet=await post('grid/solution_set',{run_id:runId});
      projection=null;                                            // grid 不走 visualization/load
      const legs=(result.routes||[]).reduce((a,r)=>a+(r.legs||[]).length,0);
      const noCells=(result.routes||[]).reduce((a,r)=>a+(r.legs||[]).filter(l=>!l.cells||!l.cells.length).length,0);
      status('grid 求解：'+result.status+'\nrun_id '+runId+'\n独立校验（重算，不信任自报）：'+(validated.valid?'通过':'未通过')+' · method '+validated.method+
        '\n路段 '+legs+' 条'+(noCells?('，其中 '+noCells+' 条无逐格 cells（查看器不会用直线代替）'):'')+
        '\n候选集合：'+(solutionSet.candidates||[]).length+' 个 · exhaustive='+solutionSet.exhaustive+'（非最优枚举，status '+solutionSet.status+'）'+
        (result.objective?('\n'+JSON.stringify(result.objective)):'')+
        '\n可打开网格查看器（按 run_id 取不可变副本），或导出 view 原文后重开。');
    } else {
      status('正在求解并独立校验，预算 '+limit+' 秒…');$('solveScene').disabled=true;
      result=await post('benchmark/solve',{version:'0.1.0',problem_id:compiled.problem_id,input_hash:compiled.input_hash,options:{engine:'ortools_routing',time_limit_s:limit,seed:0,scale:1000}});
      projection=await post('visualization/load',rawBundle(),true);
      runId=null;solutionSet=null;validated=null;
      status('求解状态：'+result.status+'\n独立校验：'+(result.independent_validation?.valid?'通过':'未通过')+'\n'+(result.objective?JSON.stringify(result.objective,null,2):'本次未得到可行解')+'\n可打开方案查看器或导出后重开。');
    }
  });
  // 保留服务端原始 JSON 数值表示，冻结的输入 hash 才能经 JS/文件往返不变。
  function rawBundle(){if(importedText)return importedText;return '{\"version\":\"0.1.0\",\"snapshot\":'+compiledText+',\"result\":'+resultText+'}'}
  function rawGridBundle(){return '{\"version\":\"0.1.0\",\"mode\":\"grid_vrptw\",\"snapshot\":'+compiledText+',\"result\":'+resultText+
    (solutionSetText?',\"solution_set\":'+solutionSetText:'')+',\"validation\":'+JSON.stringify(validated||null)+'}'}
  $('exportPlan').onclick=()=>{
    if(!result)return;
    const grid=isGrid(),body=grid?rawGridBundle():rawBundle();
    const link=document.createElement('a'),url=URL.createObjectURL(new Blob(['\ufeff'+body],{type:'application/json;charset=utf-8'}));
    link.href=url;link.download=grid?'grid_方案view快照结果.json':'C101_方案快照与结果.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
  $('importPlan').onchange=()=>work(async()=>{
    const file=$('importPlan').files[0];if(!file)return;
    const text=(await file.text()).replace(/^\uFEFF/,'');const bundle=JSON.parse(text);
    if(bundle.version!=='0.1.0'||!bundle.snapshot||!bundle.result)throw Error('请选择导出的方案快照与结果文件');
    if(bundle.mode==='grid_vrptw'){
      importedText=text;compiled=bundle.snapshot;registered=false;result=bundle.result;projection=null;
      solutionSet=bundle.solution_set||null;validated=bundle.validation||null;runId=bundle.result.run_id||null;
      status('网格 view 已重开（只读，原文保留数值表示）：'+file.name+'\nrun_id '+runId+' · status '+result.status+
        '\n请在网格查看器中按该 run_id 打开（后端 /api/grid/view 提供不可变副本）；本页不会为 grid 调用 visualization/load，也不修改当前绘图。');
      if(!runId)throw Error('该文件没有 run_id：grid 结果需后端已注册 run 才能打开查看器');
      return;
    }
    const loaded=await post('visualization/load',text,true);
    importedText=text;compiled=bundle.snapshot;registered=false;result=bundle.result;projection=loaded;
    solutionSet=null;validated=null;runId=null;
    status('方案已重开：'+file.name+'\n状态 '+result.status+'。方案来源保持原快照，不修改当前绘图。');
  });
  if(state)refreshWorkflow();
})();
