'use strict';
/* W2-3 资料库、2C 运输参数模板中心与 1m 场地画板 / CAD 导入桥接视图。
   接口：POST /api/library/list|upload|preview|activate、/api/delivery/presets（GET）、
        /api/maps/list|points|open、/api/parameters/list|save|archive、/api/runs/list。
   画板 Ctrl+S 存入地图库后由外壳广播 WB_MAP_SAVED ➜ WB.on('map-saved')，本视图即时刷新地图与点位。 */
(function () {
  const WB = window.WB;
  if (!WB) return;
  const $ = function (id) { return document.getElementById(id); };

  const REGIME_LABELS = {
    synthetic: '合成演示',
    field_trial: '现场试算 · 含分级估算',
    field_verified: '现场全项核实 · 零估算',
  };
  const VEHICLE_TYPES = ['FORK_2T', 'FORK_5T', 'AGV_1T', 'FLATBED_3T', 'TRACTOR_5T', 'PALLET_ELEC_2T', 'PALLET_MANUAL_2T', 'FLATCAR_500KG'];
  const POINT_KIND_LABELS = { workstation: '工位', access_point: '接驳点', door: '门洞' };

  const S = {
    host: null,
    tab: 'library',
    lib: {
      files: [], bindings: [], closedBindings: [], loaded: false, busy: false,
      preview: null, stale: false, batchId: '',
      resolutions: { plan_unmapped: {}, bom_unscheduled: {} },
    },
    params: {
      defaults: null, zoneDefs: [], tierDefs: [], maps: [], versions: [],
      dataLoaded: false, loading: false, busy: false, currentId: '',
      vehicles: [], carrierTools: [], zones: [], tiers: [], candidates: [],
      pickupId: 'STORE', deliveryId: 'STATION',
      points: [], pointsPath: '', pointsLoading: false,
    },
    map: { mode: 'map', loaded: false },
  };

  const NUMERIC_KEYS = {
    capacity_kg: 1, speed_mps: 1, tare_kg: 1, net_capacity_kg: 1,
    cargo_mass_kg: 1, load_s: 1, unload_s: 1, origin_s: 1, end_s: 1,
  };

  /* ------------------------------------------------------------------ */
  /* 通用工具                                                             */
  /* ------------------------------------------------------------------ */
  function esc(value) {
    return WB.esc(value);
  }

  function clone(value) {
    return value === null || value === undefined ? value : JSON.parse(JSON.stringify(value));
  }

  function str(value) {
    return value === null || value === undefined ? '' : String(value);
  }

  function num(value) {
    const parsed = Number(value);
    return value === null || value === undefined || value === '' ? null : (Number.isFinite(parsed) ? parsed : null);
  }

  function pad2(value) {
    const parsed = Math.trunc(Number(value));
    if (!Number.isFinite(parsed) || parsed < 1) return '';
    return String(Math.min(99, parsed)).padStart(2, '0');
  }

  function shortId(value) {
    const raw = str(value);
    return raw.length > 10 ? raw.slice(0, 8) + '…' : raw;
  }

  function fail(error, action) {
    console.error('[foundation-config]', action, error);
    const message = error && error.message ? error.message : String(error);
    WB.toast(action + '失败：' + message, 'error');
    return message;
  }

  function fillSelect(select, items, placeholder) {
    if (!select) return;
    const previous = select.value;
    select.innerHTML = (placeholder ? '<option value="">' + esc(placeholder) + '</option>' : '')
      + items.map(function (item) {
        return '<option value="' + esc(item.value) + '">' + esc(item.label) + '</option>';
      }).join('');
    if (items.some(function (item) { return item.value === previous; })) select.value = previous;
    else select.value = placeholder ? '' : (items[0] ? items[0].value : '');
  }

  function td(label, inner) {
    return '<td data-label="' + esc(label) + '">' + inner + '</td>';
  }

  function setHint(id, message, kind) {
    const host = $(id);
    if (!host) return;
    host.className = 'fc-hint' + (kind ? ' ' + kind : '');
    host.textContent = message || '';
  }

  /* ------------------------------------------------------------------ */
  /* 外壳骨架                                                             */
  /* ------------------------------------------------------------------ */
  function skeleton() {
    const panel = function (id, hidden) {
      return '<section id="fcPanel-' + id + '" class="fc-panel" role="tabpanel" data-fc-panel="' + id + '"'
        + (hidden ? ' hidden' : '') + ' aria-labelledby="fcTab-' + id + '">';
    };
    return [
      '<div class="fc-root">',
      '<div class="wb-tabs fc-tabs" role="tablist" aria-label="资料库、参数模板与场地图纸切换">',
      '<button class="wb-tab is-active" type="button" role="tab" id="fcTab-library" data-fc-tab="library" aria-selected="true" aria-controls="fcPanel-library">计划与 BOM 资料库</button>',
      '<button class="wb-tab" type="button" role="tab" id="fcTab-params" data-fc-tab="params" aria-selected="false" aria-controls="fcPanel-params">2C 运输参数模板中心</button>',
      '<button class="wb-tab" type="button" role="tab" id="fcTab-map" data-fc-tab="map" aria-selected="false" aria-controls="fcPanel-map">1m 场地画板 / CAD 导入</button>',
      '</div>',

      panel('library', false),
      '<div class="wb-card"><div class="wb-card-header"><div>',
      '<h3 class="wb-card-title">一、上传计划与 BOM 工作簿</h3>',
      '<p class="wb-card-subtitle">上传的原表只读保存在资料库；同一份工作簿重复上传不会产生重复版本。</p>',
      '</div></div>',
      '<div class="fc-inline-form">',
      '<div class="wb-field fc-field-sm"><label for="fcUploadKind">资料类别</label>',
      '<select id="fcUploadKind" class="wb-select"><option value="plan">生产计划（计划表）</option><option value="bom">物料清单（BOM）</option></select></div>',
      '<div class="wb-field"><label for="fcUploadFile">选择 .xlsx 文件</label>',
      '<input id="fcUploadFile" class="wb-input" type="file" accept=".xlsx"></div>',
      '<button class="wb-btn wb-btn-primary" type="button" id="fcUploadBtn">上传并解析工作表</button>',
      '</div><p class="fc-hint" id="fcUploadHint"></p>',
      '<div class="wb-table-wrap fc-table-wrap"><table class="wb-table fc-table">',
      '<thead><tr><th>类别</th><th>文件</th><th>工作表</th><th>导入时间（北京时间）</th><th>操作</th></tr></thead>',
      '<tbody id="fcWorkbookBody"></tbody></table></div></div>',

      '<div class="wb-card"><div class="wb-card-header"><div>',
      '<h3 class="wb-card-title">二、已启用车辆资料版本</h3>',
      '<p class="wb-card-subtitle">可回填核对表单、调整批次名称、停用/恢复或删除未排产的车辆绑定。</p>',
      '</div><div class="wb-inline-actions"><label class="fc-check"><input id="fcShowClosedBindings" type="checkbox"> 显示已停用批次</label><button class="wb-btn" type="button" id="fcBindingRefresh">刷新列表</button></div></div>',
      '<div class="wb-table-wrap fc-table-wrap"><table class="wb-table fc-table">',
      '<thead><tr><th>车号</th><th>计划工作表</th><th>BOM 工作表</th><th>检修批次</th><th>资料版本指纹</th><th>操作</th></tr></thead>',
      '<tbody id="fcBindingBody"></tbody></table></div><p class="fc-hint" id="fcBindingHint"></p></div>',

      '<div class="wb-card"><div class="wb-card-header"><div>',
      '<h3 class="wb-card-title">三、双向差异核对与批次启用</h3>',
      '<p class="wb-card-subtitle">先预览版本增删改摘要与未关联行处置，核对无误后再确认启用。</p>',
      '</div></div>',
      '<div class="wb-form-grid fc-form-grid">',
      '<div class="wb-field"><label for="fcTrainId">目标列车车号</label><select id="fcTrainId" class="wb-select"></select></div>',
      '<div class="wb-field"><label for="fcPlanVersion">计划版本</label><select id="fcPlanVersion" class="wb-select"></select></div>',
      '<div class="wb-field"><label for="fcPlanSheet">计划工作表</label><select id="fcPlanSheet" class="wb-select"></select></div>',
      '<div class="wb-field"><label for="fcBomVersion">BOM 版本</label><select id="fcBomVersion" class="wb-select"></select></div>',
      '<div class="wb-field"><label for="fcBomSheet">BOM 工作表</label><select id="fcBomSheet" class="wb-select"></select></div>',
      '<div class="wb-field"><label for="fcPlanStartDate">通用计划第 1 天（可选）</label>',
      '<input id="fcPlanStartDate" type="date" class="wb-input" aria-describedby="fcPlanDateHint">',
      '<p class="fc-hint" id="fcPlanDateHint">按自然日补齐缺失日期。只有天数且未设起点时，暂不判定滞后。</p></div>',
      '<div class="wb-field"><label class="fc-check"><input id="fcRebasePlan" type="checkbox"> 仅按天数重排</label>',
      '<p class="fc-hint">复用其他车的旧计划时勾选，按上方起点重新计算所有日期，保留原表。</p></div>',
      '<div class="wb-field"><label class="fc-check"><input id="fcNewBatch" type="checkbox"> 新建检修批次</label>',
      '<p class="fc-hint">不勾选时沿用该车当前在修批次；该车暂无批次时自动新建。</p></div>',
      '</div>',
      '<div class="wb-row fc-actions">',
      '<button class="wb-btn wb-btn-primary" type="button" id="fcPreviewBtn">预览双向核对差异</button>',
      '<button class="wb-btn" type="button" id="fcActivateBtn" disabled>确认启用该车资料版本</button>',
      '</div><p class="fc-hint" id="fcLibraryHint"></p>',
      '<div class="fc-preview-host" id="fcPreviewHost" hidden></div></div>',
      '</section>',

      panel('params', true),
      '<div class="wb-card"><div class="wb-card-header"><div>',
      '<h3 class="wb-card-title">参数模板版本与一键预设</h3>',
      '<p class="wb-card-subtitle">三档模板全部可视化配置，无需手写底层参数即可另存并应用到今日排产。</p>',
      '</div></div>',
      '<div class="fc-inline-form">',
      '<div class="wb-field"><label for="fcParamsName">模板版本名称</label>',
      '<input id="fcParamsName" class="wb-input" type="text" maxlength="80" placeholder="例如：车间现场试算 2026-12-13"></div>',
      '<button class="wb-btn" type="button" id="fcPresetField">套用车间现场试算预设</button>',
      '<button class="wb-btn" type="button" id="fcPresetVerified">套用现场全项核实模板</button>',
      '<button class="wb-btn" type="button" id="fcPresetSynthetic">套用合成演示模板</button>',
      '<button class="wb-btn" type="button" id="fcUpdateParamsBtn" disabled title="先在下方点击某个版本的「载入编辑」后，才可直接保存修改到原版本">保存修改（更新当前版本）</button>',
      '<button class="wb-btn wb-btn-primary" type="button" id="fcSaveParamsBtn">另存为新版本</button>',
      '</div><p class="fc-hint" id="fcParamsStatus"></p></div>',

      '<div class="wb-card"><div class="wb-card-header"><div>',
      '<h3 class="wb-card-title">一、参数准入分级与估算授权</h3>',
      '<p class="wb-card-subtitle">准入分级决定求解器是否允许引用分级估算值，现场模式必须显式声明。</p>',
      '</div></div><div class="wb-form-grid fc-form-grid">',
      '<div class="wb-field"><label for="fcRegime">参数准入分级</label><select id="fcRegime" class="wb-select">',
      '<option value="synthetic">合成演示（synthetic）</option>',
      '<option value="field_trial">现场试算 · 含分级估算（field_trial）</option>',
      '<option value="field_verified">现场全项核实 · 零估算（field_verified）</option>',
      '</select><p class="fc-hint" id="fcRegimeNote"></p></div>',
      '<div class="wb-field"><label class="fc-check" id="fcAllowLabel">',
      '<input id="fcAllowEstimates" type="checkbox"> 允许引用分级估算</label>',
      '<p class="fc-hint" id="fcEstimateNote"></p></div></div></div>',

      '<div class="wb-card"><div class="wb-card-header"><div>',
      '<h3 class="wb-card-title">二、场地图纸与通行规则</h3>',
      '<p class="wb-card-subtitle">从地图库选择 1m 场地图纸；点位输入框会联想该地图最新标注点。</p>',
      '</div></div><div class="wb-form-grid fc-form-grid">',
      '<div class="wb-field"><label for="fcMapPath">绑定场地图纸</label><select id="fcMapPath" class="wb-select"></select></div>',
      '<div class="wb-field"><label for="fcRoutingMode">通行模式</label><select id="fcRoutingMode" class="wb-select">',
      '<option value="planned_roads">按规划通道（推荐·仅通道行驶）</option>',
      '<option value="strict_ground_aisle">地面与通道自由通行（含非通道地面）</option>',
      '<option value="avoid_walls_only">仅避墙估算</option></select></div>',
      '<div class="wb-field"><label for="fcSpeedMps">地图基准车速（m/s）</label>',
      '<input id="fcSpeedMps" class="wb-input" type="number" min="0.1" max="10" step="0.05" placeholder="1.5"></div>',
      '<div class="wb-field"><label for="fcPickupName">默认发料库房点位</label>',
      '<input id="fcPickupName" class="wb-input" type="text" list="fcPointOptions" placeholder="选择或输入库房接驳点"></div>',
      '<div class="wb-field"><label for="fcDeliveryName">默认卸货点位</label>',
      '<input id="fcDeliveryName" class="wb-input" type="text" list="fcPointOptions" placeholder="选择或输入卸货点"></div>',
      '<div class="wb-field"><label for="fcDepotName">默认待命点</label>',
      '<input id="fcDepotName" class="wb-input" type="text" list="fcPointOptions" placeholder="选择或输入车辆待命点"></div>',
      '</div><p class="fc-hint" id="fcPointsStatus"></p></div>',

      '<div class="wb-card"><div class="wb-card-header"><div>',
      '<h3 class="wb-card-title">三、班次时间窗与排程开关</h3>',
      '<p class="wb-card-subtitle">用时钟直接录入班次起止；秒数会实时换算提示。</p>',
      '</div></div><div class="wb-form-grid fc-form-grid">',
      '<div class="wb-field"><label for="fcOrigin">班次开始（时:分）</label>',
      '<input id="fcOrigin" class="wb-input" type="text" inputmode="numeric" placeholder="00:00">',
      '<p class="fc-hint" id="fcOriginSec"></p></div>',
      '<div class="wb-field"><label for="fcEnd">班次结束（时:分）</label>',
      '<input id="fcEnd" class="wb-input" type="text" inputmode="numeric" placeholder="10:30">',
      '<p class="fc-hint" id="fcEndSec"></p></div>',
      '<div class="wb-field"><label class="fc-check"><input id="fcLunch" type="checkbox"> 午休时段禁止通行</label>',
      '<p class="fc-hint">勾选后求解器会避开午休禁行时段。</p></div>',
      '<div class="wb-field"><label class="fc-check"><input id="fcHourlyEvents" type="checkbox" checked> 启用小时级工序发料事件</label>',
      '<label class="fc-check" style="margin-top:6px"><input id="fcHourlyWindows" type="checkbox" checked> 采用工序自带时间窗</label>',
      '<p class="fc-hint">默认按 BOM 工序时间窗排程，关闭后统一使用班次时间窗。</p></div></div></div>',

      '<div class="wb-card"><div class="wb-card-header"><div>',
      '<h3 class="wb-card-title">四、多车型车队配置</h3>',
      '<p class="wb-card-subtitle">车号为现场唯一编号；额定载重与车速为求解硬约束；限定分级/区域留空表示不限（如 AGV 仅派 B,C 或 18道,19道）。</p>',
      '</div><button class="wb-btn" type="button" id="fcVehicleAdd">新增车辆</button></div>',
      '<div class="wb-table-wrap"><table class="wb-table fc-table"><thead><tr>',
      '<th>车号</th><th>车型</th><th>额定载重（kg）</th><th>车速（m/s）</th><th>待命点</th><th>限定分级（可选）</th><th>限定区域（可选）</th><th>操作</th>',
      '</tr></thead><tbody id="fcVehicleBody"></tbody></table></div><p class="fc-hint" id="fcVehicleHint"></p></div>',

      '<div class="wb-card"><div class="wb-card-header"><div>',
      '<h3 class="wb-card-title">五、工装 / 载具配置</h3>',
      '<p class="wb-card-subtitle">不需要工装可整表留空；需要时按台账填写自重与净载重。</p>',
      '</div><button class="wb-btn" type="button" id="fcCarrierAdd">新增工装</button></div>',
      '<div class="wb-table-wrap"><table class="wb-table fc-table"><thead><tr>',
      '<th>工装编号</th><th>类型</th><th>自重（kg）</th><th>净载重（kg）</th><th>初始位置</th><th>操作</th>',
      '</tr></thead><tbody id="fcCarrierBody"></tbody></table></div><p class="fc-hint" id="fcCarrierHint"></p></div>',

      '<div class="wb-card"><div class="wb-card-header"><div>',
      '<h3 class="wb-card-title">六、5 大作业区域接驳卸货点</h3>',
      '<p class="wb-card-subtitle">按作业区域指定默认卸货点；点位可联想当前地图标注。</p>',
      '</div></div><div class="wb-table-wrap"><table class="wb-table fc-table"><thead><tr>',
      '<th>作业区域</th><th>默认卸货点位</th><th>操作</th>',
      '</tr></thead><tbody id="fcZoneBody"></tbody></table></div>',
      '<div class="wb-row fc-actions"><div class="wb-field" style="flex:1 1 220px">',
      '<label for="fcNewZoneName">自定义区域名称</label>',
      '<input id="fcNewZoneName" class="wb-input" type="text" maxlength="40" placeholder="例如：L-22 试验线"></div>',
      '<button class="wb-btn" type="button" id="fcZoneAdd">+ 自定义区域</button></div><p class="fc-hint" id="fcZoneHint"></p></div>',

      '<div class="wb-card"><div class="wb-card-header"><div>',
      '<h3 class="wb-card-title">七、A / B / C 物料分级估算参数</h3>',
      '<p class="wb-card-subtitle">仅现场试算模式可引用这些估算值；全项核实模式须改用逐工序实测表。</p>',
      '</div></div><div class="wb-table-wrap"><table class="wb-table fc-table"><thead><tr>',
      '<th>物料分级</th><th>单包重量（kg）</th><th>装车时长（秒）</th><th>卸货时长（秒）</th>',
      '</tr></thead><tbody id="fcTierBody"></tbody></table></div><p class="fc-hint" id="fcTierHint"></p></div>',

      '<div class="wb-card"><div class="wb-card-header"><div>',
      '<h3 class="wb-card-title">八、逐工序实测覆盖表</h3>',
      '<p class="wb-card-subtitle">跟车实测后在此填入真实包重与装卸秒数，切换为「现场全项核实」即可输出无水印正式单据。</p>',
      '</div><div class="fc-head-actions">',
      '<button class="wb-btn" type="button" id="fcImportCandidatesBtn">从最近排产带出工序</button>',
      '<button class="wb-btn" type="button" id="fcExportCalibrationCsv">导出跟车实测表 CSV</button>',
      '<button class="wb-btn" type="button" id="fcCandidateAdd">新增工序实测行</button>',
      '</div></div>',
      '<div class="wb-table-wrap"><table class="wb-table fc-table"><thead><tr>',
      '<th>工序名称</th><th>单包重（kg）</th><th>装车（秒）</th><th>卸货（秒）</th><th>卸货点位</th><th>操作</th>',
      '</tr></thead><tbody id="fcCandidateBody"></tbody></table></div><p class="fc-hint" id="fcCandidateHint"></p></div>',

      '<div class="wb-card"><div class="wb-card-header"><div>',
      '<h3 class="wb-card-title">九、求解器配置</h3>',
      '<p class="wb-card-subtitle">常规排产建议使用精确求解引擎；贪心基线仅用于快速对照。</p>',
      '</div></div><div class="wb-form-grid fc-form-grid">',
      '<div class="wb-field"><label for="fcSolverEngine">求解引擎</label><select id="fcSolverEngine" class="wb-select">',
      '<option value="ortools_cpsat">CP-SAT 精确求解</option>',
      '<option value="greedy_baseline">贪心基线快速对照</option></select></div>',
      '<div class="wb-field"><label for="fcSolverTimeLimit">求解时限（秒，0.5～60）</label>',
      '<input id="fcSolverTimeLimit" class="wb-input" type="number" min="0.5" max="60" step="0.5" value="20"></div>',
      '<div class="wb-field"><label for="fcSolverWorkers">并行线程（1～16）</label>',
      '<input id="fcSolverWorkers" class="wb-input" type="number" min="1" max="16" step="1" value="4"></div>',
      '<div class="wb-field"><label class="fc-check"><input id="fcSolverGreedy" type="checkbox" checked> 启用贪心热启动</label>',
      '<p class="fc-hint">热启动只影响求解起点，不改变最终判定标准。</p></div></div></div>',

      '<div class="wb-card"><details class="fc-json"><summary>高级：查看底层参数 JSON（只读核对 / 高级微调）</summary>',
      '<textarea id="fcOverlayJson" class="wb-textarea" spellcheck="false" aria-label="底层参数 JSON"></textarea>',
      '<div class="wb-row"><button class="wb-btn" type="button" id="fcJsonApply">按 JSON 回填表单</button>',
      '<button class="wb-btn" type="button" id="fcJsonCopy">复制 JSON</button></div>',
      '<p class="fc-hint" id="fcJsonHint">主流程无需展开本区域；表单与版本保存始终以可视化配置为准。</p></details></div>',

      '<div class="wb-card"><div class="wb-card-header"><div>',
      '<h3 class="wb-card-title">十、参数模板历史版本</h3>',
      '<p class="wb-card-subtitle">三档模板均可一键应用到今日排产；废弃版本可归档并在需要时恢复。</p>',
      '</div><label class="fc-check"><input id="fcShowArchived" type="checkbox"> 显示已归档版本</label></div>',
      '<p class="fc-hint" id="fcVersionCount"></p><div class="fc-version-list" id="fcVersionList"></div></div>',
      '</section>',

      panel('map', true),
      '<div class="wb-alert is-info fc-map-guide"><strong>操作指引：</strong>',
      '<span>在画板中按 Ctrl+S 或点击「存入地图库」，参数模板中心立即可选最新地图版本与标注点位。</span></div>',
      '<div class="fc-map-switch" id="fcMapModes">',
      '<button class="wb-tab is-active" type="button" data-fc-mapmode="map">1m 场地网格画板</button>',
      '<button class="wb-tab" type="button" data-fc-mapmode="cad">CAD 图纸清洗导入向导</button>',
      '<div class="fc-map-loader"><label class="fc-mini" for="fcMapSelect">库内地图</label>',
      '<select id="fcMapSelect" class="wb-select"></select>',
      '<button class="wb-btn" type="button" id="fcLoadMapBtn">载入所选地图</button>',
      '<button class="wb-btn" type="button" id="fcRenameMapBtn" disabled title="请先选择库内地图版本">重命名地图</button>',
      '<button class="wb-btn wb-btn-danger" type="button" id="fcDeleteMapBtn" disabled title="请先选择库内地图版本">删除地图</button>',
      '<button class="wb-btn" type="button" id="fcRefreshMapsBtn">刷新地图库</button></div></div>',
      '<p class="fc-hint" id="fcMapStatus"></p>',
      '<div class="fc-frame-slot" data-frame="map"><div class="wb-empty">正在按需准备 1m 场地网格画板…</div></div>',
      '<div class="fc-frame-slot" data-frame="cad" hidden><div class="wb-empty">正在按需准备 CAD 图纸清洗导入向导…</div></div>',
      '</section>',

      '<datalist id="fcPointOptions"></datalist>',
      '<datalist id="fcVehicleTypeOptions">',
      VEHICLE_TYPES.map(function (typeId) { return '<option value="' + esc(typeId) + '"></option>'; }).join(''),
      '</datalist>',
      '</div>',
    ].join('\n');
  }

  /* ------------------------------------------------------------------ */
  /* 视图挂载、子标签切换与事件绑定                                       */
  /* ------------------------------------------------------------------ */
  function setTab(tab) {
    const valid = ['library', 'params', 'map'].indexOf(tab) >= 0 ? tab : 'library';
    S.tab = valid;
    const host = S.host || document;
    host.querySelectorAll('[data-fc-tab]').forEach(function (button) {
      const active = button.getAttribute('data-fc-tab') === valid;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    host.querySelectorAll('[data-fc-panel]').forEach(function (section) {
      section.hidden = section.getAttribute('data-fc-panel') !== valid;
    });
  }

  function bindTabs() {
    (S.host || document).querySelectorAll('[data-fc-tab]').forEach(function (button) {
      button.addEventListener('click', function () {
        selectTab(button.getAttribute('data-fc-tab'), {});
      });
    });
    (S.host || document).querySelectorAll('[data-fc-mapmode]').forEach(function (button) {
      button.addEventListener('click', function () {
        const mode = button.getAttribute('data-fc-mapmode');
        setMapMode(mode);
        WB.replaceParams({ tab: mode });
      });
    });
  }

  async function selectTab(tab, params) {
    const requested = tab === 'cad' ? 'cad' : tab;
    const target = requested === 'cad' ? 'map' : requested;
    setTab(target);
    if (target === 'map') setMapMode(requested);
    if (WB.state.currentView === 'foundation-config') WB.replaceParams({ ...(params || {}), tab: requested });
    try {
      if (target === 'library') await refreshLibrary(S.lib.loaded);
      if (target === 'params') {
        await ensureParamsData();
        const pid = params && str(params.parameter_version_id || params.id);
        if (pid && S.params.versions.some(function (row) { return str(row.id) === pid; })) {
          await loadParameterVersion(pid);
        } else {
          await refreshPoints(true);
        }
      }
      if (target === 'map') {
        await ensureMaps(true);
        const mid = params && str(params.id);
        if (mid) {
          const hit = S.params.maps.find(function (item) {
            return str(item.id) === mid || str(item.path) === mid;
          });
          if (hit && $('fcMapSelect')) {
            $('fcMapSelect').value = str(hit.id);
            syncMapActionButtons();
            setHint('fcMapStatus', '已定位库内地图「' + str(hit.name) + ' · v' + str(hit.version) + '」；点击「载入所选地图」即可打开到画板（会替换当前画板内容）。');
          }
        }
      }
    } catch (error) {
      fail(error, '载入资料库与参数视图');
    }
  }

  let mounted = false;

  WB.registerView('foundation-config', {
    title: '资料库、参数模板与场地图纸',
    mount: function (container) {
      if (mounted) return;
      S.host = container;
      container.innerHTML = skeleton();
      bindTabs();
      bindLibrary();
      bindParams();
      bindMap();
      renderAllTables();
      mounted = true;
    },
    onShow: async function (params) {
      await WB.ready;
      const options = params || {};
      if (options.parameter_version_id) {
        await selectTab('params', options);
        return;
      }
      const tab = ['library', 'params', 'map', 'cad'].indexOf(str(options.tab)) >= 0 ? str(options.tab) : S.tab;
      await selectTab(tab, options);
    },
    onDiscard: function () {
      if (!WB.isDirty('foundation-params')) return;
      if (S.params.busy) {
        WB.toast('参数正在保存，完成后再切换。', 'info');
        return false;
      }
      const saved = S.params.baseline;
      if (saved && S.params.versions.some(row => row.id === saved.id)) {
        return loadParameterVersion(saved.id, true);
      }
      $('fcParamsName').value = '';
      S.params.candidates = [];
      $('fcSolverTimeLimit').value = $('fcSolverTimeLimit').defaultValue;
      $('fcSolverWorkers').value = $('fcSolverWorkers').defaultValue;
      $('fcSolverGreedy').checked = $('fcSolverGreedy').defaultChecked;
      return applyPreset('field_trial', { silent: true });
    },
    onRefresh: async function () {
      if (S.tab === 'map') return ensureMaps(false);
      if (S.tab !== 'params') return refreshLibrary(false);
      if (WB.isDirty('foundation-params')) {
        WB.toast('已保留未保存的参数，请保存后再刷新版本。', 'info');
        return false;
      }
      return ensureParamsData(true);
    },
    onHide: function () {
      setParamHint('');
    },
  });

  /* ------------------------------------------------------------------ */
  /* 计划与 BOM 资料库                                                     */
  /* ------------------------------------------------------------------ */
  function libraryFiles(kind) {
    return S.lib.files.filter(function (item) { return item && item.kind === kind; });
  }

  function findWorkbook(kind, id) {
    return S.lib.files.find(function (item) { return item.kind === kind && item.id === id; });
  }

  function renderWorkbookTable() {
    const tbody = $('fcWorkbookBody');
    if (!tbody) return;
    if (!S.lib.files.length) {
      tbody.innerHTML = '<tr><td class="fc-table-note" colspan="5">资料库尚无工作簿；请先上传计划和 BOM 的 .xlsx 文件。</td></tr>';
      return;
    }
    tbody.innerHTML = S.lib.files.map(function (item) {
      const sheets = Array.isArray(item.sheets) ? item.sheets.join('、') : '';
      const usedBy = S.lib.bindings.filter(function (b) {
        return b && b[item.kind + '_version_id'] === item.id;
      });
      const delTitle = usedBy.length
        ? '正被 ' + usedBy.map(function (b) { return (pad2(b.train_id) || b.train_id) + '车'; }).join('、') + ' 使用，请先切换或停用/删除该车绑定后再删'
        : '从资料库删除该工作簿';
      return '<tr>' + td('类别', item.kind === 'plan' ? '生产计划' : '物料清单（BOM）')
        + td('文件', '<strong>' + esc(item.name) + '</strong>')
        + td('工作表', esc(sheets || '—'))
        + td('导入时间', esc(WB.dateText(item.created_at)))
        + td('操作', '<div class="wb-inline-actions">'
          + '<button class="wb-btn wb-btn-sm" type="button" data-waction="rename" data-wkind="' + esc(item.kind) + '" data-wid="' + esc(item.id) + '">重命名</button>'
          + '<button class="wb-btn wb-btn-sm wb-btn-danger" type="button" data-waction="delete" data-wkind="' + esc(item.kind) + '" data-wid="' + esc(item.id) + '"'
          + (usedBy.length ? ' disabled' : '') + ' title="' + esc(delTitle) + '">删除</button></div>')
        + '</tr>';
    }).join('');
  }

  function renderBindingTable() {
    const tbody = $('fcBindingBody');
    if (!tbody) return;
    const showClosed = Boolean($('fcShowClosedBindings') && $('fcShowClosedBindings').checked);
    const activeRows = S.lib.bindings.map(function (item, idx) { return { item: item, closed: false, index: idx }; });
    const closedRows = showClosed ? (S.lib.closedBindings || []).map(function (item, idx) { return { item: item, closed: true, index: idx }; }) : [];
    const allRows = activeRows.concat(closedRows);
    if (!allRows.length) {
      tbody.innerHTML = '<tr><td class="fc-table-note" colspan="6">尚无已启用车辆；完成下方双向核对后可在此查看绑定。</td></tr>';
      setHint('fcBindingHint', (S.lib.closedBindings && S.lib.closedBindings.length)
        ? '当前无启用中车辆（另有 ' + S.lib.closedBindings.length + ' 个已停用批次，勾选「显示已停用批次」可查看或恢复）。'
        : S.lib.files.length ? '已导入工作簿，尚未启用任何车辆。' : '暂无工作簿，请先导入计划与 BOM。');
      return;
    }
    tbody.innerHTML = allRows.map(function (entry) {
      const item = entry.item;
      const bid = str(item.batch_id);
      const label = str(item.batch_label) || (bid ? bid.slice(0, 8) : '未记录');
      const planCount = Number(item.plan_count || 0);
      const delDisabled = planCount > 0 || !bid;
      const delTitle = !bid
        ? '缺少批次标识'
        : (planCount > 0 ? '该批次已有 ' + planCount + ' 份排产/配送记录，不可直接删除；请使用「停用」隐藏，或先在实绩回顾中删除相关计划' : '彻底删除该绑定与空检修批次');
      const actions = entry.closed
        ? '<button class="wb-btn wb-btn-sm wb-btn-primary" type="button" data-baction="restore" data-bid="' + esc(bid) + '">恢复启用</button>'
          + '<button class="wb-btn wb-btn-sm" type="button" data-baction="rename" data-bid="' + esc(bid) + '" data-label="' + esc(label) + '">改批次名</button>'
          + '<button class="wb-btn wb-btn-sm wb-btn-danger" type="button" data-baction="delete" data-bid="' + esc(bid) + '"' + (delDisabled ? ' disabled' : '') + ' title="' + esc(delTitle) + '">删除</button>'
        : '<button class="wb-btn wb-btn-sm" type="button" data-baction="load" data-index="' + entry.index + '">回填核对表单</button>'
          + '<button class="wb-btn wb-btn-sm" type="button" data-baction="rename" data-bid="' + esc(bid) + '" data-label="' + esc(label) + '">改批次名</button>'
          + '<button class="wb-btn wb-btn-sm" type="button" data-baction="close" data-bid="' + esc(bid) + '" title="停用后从排产来源中隐藏，保留历史台账，可随时恢复">停用</button>'
          + '<button class="wb-btn wb-btn-sm wb-btn-danger" type="button" data-baction="delete" data-bid="' + esc(bid) + '"' + (delDisabled ? ' disabled' : '') + ' title="' + esc(delTitle) + '">删除</button>';
      return '<tr>' + td('车号', esc(pad2(item.train_id) || str(item.train_id)) + ' 车' + (entry.closed ? ' <span class="wb-badge is-warn">已停用</span>' : ''))
        + td('计划工作表', esc(item.plan_sheet || '—') + (item.plan_start_date
          ? '<br><small class="fc-mini">第 1 天 ' + esc(item.plan_start_date) + (item.rebase_plan ? ' · 按天重排' : ' · 补缺') + '</small>' : ''))
        + td('BOM 工作表', esc(item.bom_sheet || '—'))
        + td('检修批次', '<div>' + esc(label) + '</div>' + (planCount > 0 ? '<small class="fc-mini">已关联 ' + planCount + ' 份计划</small>' : '<small class="fc-mini">尚无排产计划</small>'))
        + td('资料版本指纹', '<span class="fc-key">' + esc(shortId(item.source_id)) + '</span>')
        + td('操作', '<div class="wb-inline-actions">' + actions + '</div>')
        + '</tr>';
    }).join('');
    const closedTotal = (S.lib.closedBindings || []).length;
    setHint('fcBindingHint', '已启用车辆 ' + S.lib.bindings.length + ' 辆' + (closedTotal ? '，已停用批次 ' + closedTotal + ' 个' : '') + '；可回填核对、调整批次名、停用或删除空绑定。');
  }

  function renderLibrarySelects() {
    fillSelect($('fcPlanVersion'), libraryFiles('plan').map(function (item) {
      return { value: item.id, label: item.name + ' · ' + ((item.sheets || []).length) + ' 个工作表' };
    }));
    fillSelect($('fcBomVersion'), libraryFiles('bom').map(function (item) {
      return { value: item.id, label: item.name + ' · ' + ((item.sheets || []).length) + ' 个工作表' };
    }));
    renderSheetSelects();
    updateActivateButton();
  }

  function renderSheetSelects() {
    const plan = findWorkbook('plan', $('fcPlanVersion').value);
    const bom = findWorkbook('bom', $('fcBomVersion').value);
    const planSheets = (plan && plan.sheets) || [];
    const bomSheets = (bom && bom.sheets) || [];
    fillSelect($('fcPlanSheet'), planSheets.map(function (name) { return { value: name, label: name }; }), '请选择计划工作表');
    if (!$('fcPlanSheet').value && planSheets.length) $('fcPlanSheet').value = planSheets[0];
    fillSelect($('fcBomSheet'), bomSheets.map(function (name) { return { value: name, label: name }; }), '请选择 BOM 工作表');
    if (!$('fcBomSheet').value && bomSheets.length) $('fcBomSheet').value = bomSheets[0];
  }

  async function refreshLibrary(quiet) {
    try {
      const result = await WB.post('library/list', {});
      S.lib.files = Array.isArray(result.files) ? result.files : [];
      S.lib.bindings = Array.isArray(result.bindings) ? result.bindings : [];
      S.lib.closedBindings = Array.isArray(result.closed_bindings) ? result.closed_bindings : [];
      S.lib.loaded = true;
      renderWorkbookTable();
      renderBindingTable();
      renderLibrarySelects();
      syncBatchCalendar(null, true);
      if (!quiet) {
        setHint('fcUploadHint', '资料库已同步：工作簿 ' + S.lib.files.length + ' 份，已启用车辆 ' + S.lib.bindings.length + ' 辆。', 'is-ok');
      }
      if (S.lib.preview) markPreviewStale('资料库列表已刷新，请重新预览后再确认启用。');
    } catch (error) {
      S.lib.loaded = false;
      setHint('fcUploadHint', '读取资料库失败：' + (error && error.message ? error.message : String(error)), 'is-error');
    }
  }

  function fileToBase64(file) {
    return new Promise(function (resolve, reject) {
      const reader = new FileReader();
      reader.onload = function () {
        const raw = String(reader.result || '');
        const comma = raw.indexOf(',');
        resolve(comma >= 0 ? raw.slice(comma + 1) : raw);
      };
      reader.onerror = function () {
        reject(reader.error || new Error('文件读取失败'));
      };
      reader.readAsDataURL(file);
    });
  }

  async function uploadWorkbook() {
    const input = $('fcUploadFile');
    const file = input && input.files ? input.files[0] : null;
    if (!file) {
      WB.toast('请先选择要上传的 .xlsx 工作簿', 'warn');
      return;
    }
    if (!/\.xlsx$/i.test(file.name)) {
      WB.toast('资料库只接受 .xlsx 工作簿', 'warn');
      return;
    }
    const kind = $('fcUploadKind').value === 'bom' ? 'bom' : 'plan';
    $('fcUploadBtn').disabled = true;
    setHint('fcUploadHint', '正在上传并解析「' + file.name + '」的工作表，请稍候…');
    try {
      const content = await fileToBase64(file);
      const item = await WB.post('library/upload', { kind: kind, name: file.name, content: content });
      input.value = '';
      await refreshLibrary(true);
      const target = kind === 'plan' ? $('fcPlanVersion') : $('fcBomVersion');
      if (target && item && item.id) {
        fillSelect(target, libraryFiles(kind).map(function (row) {
          return { value: row.id, label: row.name + ' · ' + ((row.sheets || []).length) + ' 个工作表' };
        }));
        target.value = item.id;
        renderSheetSelects();
        syncBindingResolutions();
        updateActivateButton();
      }
      setHint('fcUploadHint', '已上传「' + item.name + '」，工作表：' + ((item.sheets || []).join('、') || '—') + '。', 'is-ok');
      WB.toast('工作簿已存入资料库', 'ok');
    } catch (error) {
      setHint('fcUploadHint', '上传失败：' + fail(error, '上传工作簿'), 'is-error');
    } finally {
      $('fcUploadBtn').disabled = false;
    }
  }

  function syncBindingResolutions() {
    const bound = S.lib.bindings.find(function (b) {
      return b.batch_id === S.lib.batchId && b.plan_version_id === $('fcPlanVersion').value
        && b.bom_version_id === $('fcBomVersion').value && b.plan_sheet === $('fcPlanSheet').value
        && b.bom_sheet === $('fcBomSheet').value;
    });
    S.lib.resolutions = Object.assign({ plan_unmapped: {}, bom_unscheduled: {} },
      clone(bound && bound.reconciliation_resolutions || {}));
  }

  function syncBatchCalendar(binding, refresh) {
    const train = pad2($('fcTrainId').value);
    if (!binding && !$('fcNewBatch').checked) {
      const matches = S.lib.bindings.filter(function (b) { return b.train_id === train; });
      binding = matches.find(function (b) { return b.batch_id === S.lib.batchId; })
        || (matches.length === 1 ? matches[0] : null);
    }
    const key = [train, $('fcNewBatch').checked, binding && binding.batch_id, binding && binding.source_id].join('.');
    if (refresh && S.lib.calendarOwner === key) return;
    S.lib.calendarOwner = key;
    S.lib.batchId = binding ? binding.batch_id : '';
    syncBindingResolutions();
    $('fcPlanStartDate').value = binding && binding.plan_start_date || '';
    $('fcRebasePlan').checked = Boolean(binding && binding.rebase_plan);
  }

  function libraryRequest() {
    return {
      train_id: pad2($('fcTrainId').value) || str($('fcTrainId').value),
      plan_version_id: $('fcPlanVersion').value,
      plan_sheet: $('fcPlanSheet').value,
      bom_version_id: $('fcBomVersion').value,
      bom_sheet: $('fcBomSheet').value,
      new_batch: Boolean($('fcNewBatch').checked),
      batch_id: S.lib.batchId,
      plan_start_date: $('fcPlanStartDate').value,
      rebase_plan: $('fcRebasePlan').checked,
      reconciliation_resolutions: clone(S.lib.resolutions),
    };
  }

  function libraryRequestIssue(request) {
    if (!request.plan_version_id) return '请先上传并选择计划版本';
    if (!request.plan_sheet) return '请选择计划工作表';
    if (!request.bom_version_id) return '请先上传并选择 BOM 版本';
    if (!request.bom_sheet) return '请选择 BOM 工作表';
    if (!request.train_id) return '请选择目标列车车号';
    if (!request.new_batch && !request.batch_id && S.lib.bindings.filter(function (b) { return b.train_id === request.train_id; }).length > 1) {
      return '该车有多个在修批次，请先从已启用车辆列表回填目标批次。';
    }
    if ($('fcPlanStartDate').validity.badInput) return '请填写完整的通用计划起点日期。';
    if (request.rebase_plan && !request.plan_start_date) return '按天数重排前请填写通用计划第 1 天日期。';
    return '';
  }

  function planTrainMismatch() {
    const match = str($('fcPlanSheet').value).match(/(\d{1,2})\s*车/);
    if (!match) return '';
    const sheetTrain = pad2(match[1]);
    return sheetTrain && sheetTrain !== pad2($('fcTrainId').value) ? sheetTrain : '';
  }

  function updateActivateButton() {
    const button = $('fcActivateBtn');
    if (!button) return;
    button.disabled = !(S.lib.preview && S.lib.preview.preview_hash && !S.lib.stale && !S.lib.busy);
  }

  function markPreviewStale(message) {
    if (!S.lib.preview) return;
    S.lib.stale = true;
    updateActivateButton();
    setHint('fcLibraryHint', message || '核对表单或行内处置已改变，请重新预览后再确认启用。', 'is-warn');
    const banner = $('fcPreviewStale');
    if (banner) banner.hidden = false;
  }

  function diffCard(label, names, level) {
    const list = Array.isArray(names) ? names : [];
    const body = list.length
      ? '<ul class="fc-diff-names">' + list.slice(0, 80).map(function (name) { return '<li>' + esc(name) + '</li>'; }).join('') + '</ul>'
      : '<p class="fc-diff-empty">无</p>';
    return '<div class="fc-diff-card' + (level ? ' ' + level : '') + '"><div class="fc-diff-label">' + esc(label) + '</div>'
      + '<div class="fc-diff-count">' + list.length + '</div>' + body + '</div>';
  }

  function planReconItem(item) {
    const key = str(item.source_sheet ? item.source_sheet + ':' + item.row : item.item_key);
    const current = S.lib.resolutions.plan_unmapped[key] || S.lib.resolutions.plan_unmapped[str(item.row)] || {};
    const l3 = (S.lib.preview && S.lib.preview.reconciliation && S.lib.preview.reconciliation.available_bom_l3_targets) || [];
    const actions = [
      ['', '暂不处理'], ['no_delivery_needed', '确认无需库房配送'],
      ['vendor_supplied', '厂家自带 / 直供'], ['outsourced_no_delivery', '委外处理不发料'],
      ['bind_bom_node', '绑定到指定 BOM 物料包'],
    ];
    return '<div class="fc-recon-item' + (item.resolved ? ' is-resolved' : '') + '" data-plan-key="' + esc(key) + '">'
      + '<div class="fc-recon-text"><strong>' + esc(item.process_name || '未命名工序') + '</strong>'
      + esc('第 ' + item.row + ' 行 · ' + (item.region_title || '未标注区域') + ' · ' + (item.anomaly_label || '待核对')) + '</div>'
      + '<div class="fc-recon-controls"><select class="wb-select" data-rec="plan-action" aria-label="工序处置方式">'
      + actions.map(function (pair) {
        return '<option value="' + esc(pair[0]) + '"' + (current.action === pair[0] ? ' selected' : '') + '>' + esc(pair[1]) + '</option>';
      }).join('') + '</select>'
      + '<select class="wb-select" data-rec="plan-target" aria-label="目标 BOM 物料包"><option value="">选择目标物料包…</option>'
      + l3.map(function (node) {
        const value = str(node.l2_code) + '::' + str(node.code);
        const selected = current.action === 'bind_bom_node' && current.l2_code === node.l2_code && current.target_code === node.code;
        return '<option value="' + esc(value) + '"' + (selected ? ' selected' : '') + '>'
          + esc((node.l2_name || '') + ' → ' + node.name + '（' + node.code + '）') + '</option>';
      }).join('') + '</select></div></div>';
  }

  function groupReconItem(group) {
    const key = str(group.group_key);
    const current = S.lib.resolutions.bom_unscheduled[key] || {};
    const procs = (S.lib.preview && S.lib.preview.reconciliation && S.lib.preview.reconciliation.available_scheduled_processes) || [];
    return '<div class="fc-recon-item' + (group.resolved ? ' is-resolved' : '') + '" data-bom-group="' + esc(key) + '">'
      + '<div class="fc-recon-text"><strong>' + esc(group.group_name || key) + '</strong>'
      + esc((group.reason_label || 'BOM 独立物料包') + ' · ' + ((group.nodes || []).length) + ' 个子件') + '</div>'
      + '<div class="fc-recon-controls"><select class="wb-select" data-rec="bom-action" aria-label="物料包处置方式">'
      + '<option value="">暂不处理</option>'
      + '<option value="merge_into_process"' + (current.action === 'merge_into_process' ? ' selected' : '') + '>并入已排工序一起发料</option></select>'
      + '<select class="wb-select" data-rec="bom-target" aria-label="并入目标工序"><option value="">选择并入的工序…</option>'
      + procs.map(function (proc) {
        const name = str(proc.process_name);
        return '<option value="' + esc(name) + '"' + (current.target_process_name === name ? ' selected' : '') + '>'
          + esc(name + (proc.region_title ? '（' + proc.region_title + '）' : '')) + '</option>';
      }).join('') + '</select></div></div>';
  }

  function renderPreview() {
    const host = $('fcPreviewHost');
    if (!host) return;
    const preview = S.lib.preview;
    if (!preview) {
      host.hidden = true;
      host.innerHTML = '';
      updateActivateButton();
      return;
    }
    host.hidden = false;
    const diff = preview.diff || {};
    const rec = preview.reconciliation || {};
    const planItems = rec.plan_unmapped_items || [];
    const groups = rec.bom_unscheduled_groups || [];
    const unresolved = Number(rec.unresolved_alert_count || 0);
    const sources = preview.sources || {};
    const days = preview.days || [];
    const projected = days.filter(function (d) { return d.relative_day; });
    const missing = days.filter(function (d) { return !d.date_iso; }).length;
    const dates = days.filter(function (d) { return d.date_iso; }).map(function (d) { return d.date_iso; }).sort();
    const conflicting = projected.length && days.some(function (d, i) {
      return i && d.date_iso && days[i - 1].date_iso && d.date_iso <= days[i - 1].date_iso;
    });
    const calendar = [
      dates.length ? '计划范围 ' + dates[0] + ' 至 ' + dates[dates.length - 1] : '',
      projected.length ? '按自然日' + (preview.rebase_plan ? '重排 ' : '补齐 ') + projected.length + ' 天' : '',
      preview.plan_start_date && !projected.length ? '已沿用原表日期，需重排请勾选“仅按天数重排”' : '',
      preview.day_number_fallback ? '天数编号重复或倒序，已按从左至右的日块顺序连续计算，请核对' : '',
      conflicting ? '补齐后日期重复或倒序，请核对起点，复用旧计划可改为仅按天数重排' : '',
      missing ? missing + ' 个日块缺少日期，填写通用计划第 1 天后才能核算对应滞后' : '',
    ].filter(Boolean).join(' · ');
    host.innerHTML = '<div class="wb-alert is-warn" id="fcPreviewStale" hidden>'
      + '表单或行内处置已改变，预览结果已过期；请重新点击「预览双向核对差异」。</div>'
      + '<div class="fc-preview-head"><h4 class="fc-preview-title">双向核对差异摘要</h4>'
      + '<span class="wb-badge is-info">' + esc(preview.train_id || '—') + ' 车</span>'
      + '<span class="wb-badge">' + esc(preview.plan_sheet || '—') + ' ↔ ' + esc(preview.bom_sheet || '—') + '</span>'
      + '<span class="wb-badge ' + (unresolved ? 'is-warn' : 'is-ok') + '">计划与 BOM 待核对 ' + unresolved + ' 项</span></div>'
      + '<div class="fc-preview-meta"><span>计划版本指纹 ' + esc(shortId(sources.plan && sources.plan.sha256)) + '</span>'
      + '<span>BOM 版本指纹 ' + esc(shortId(sources.bom && sources.bom.sha256)) + '</span>'
      + '<span>' + (preview.new_batch ? '将新建检修批次' : '并入当前在修批次') + '</span></div>'
      + (calendar ? '<p class="fc-hint ' + (missing || conflicting || preview.day_number_fallback || (preview.plan_start_date && !projected.length) ? 'is-warn' : 'is-ok') + '">' + esc(calendar) + '</p>' : '')
      + '<div class="fc-diff-grid">' + diffCard('新增工序 / 物料包', diff.added, 'is-ok')
      + diffCard('移除工序 / 物料包', diff.removed, 'is-danger')
      + diffCard('内容变更', diff.changed, 'is-warn')
      + diffCard('待设定适用车厢', diff.unresolved, 'is-warn') + '</div>'
      + '<div class="fc-recon-block"><p class="fc-recon-title">1. 计划已排程但未绑定 BOM（' + planItems.length + ' 项）</p>'
      + (planItems.length ? planItems.map(planReconItem).join('') : '<p class="fc-hint">全部计划工序均已对齐物料包或已分类。</p>') + '</div>'
      + '<div class="fc-recon-block"><p class="fc-recon-title">2. BOM 独立物料包未排程（' + groups.length + ' 项）</p>'
      + (groups.length ? groups.map(groupReconItem).join('') : '<p class="fc-hint">无未排程的 BOM 独立物料包。</p>') + '</div>';
    updateActivateButton();
  }

  function bindLibrary() {
    fillSelect($('fcTrainId'), Array.from({ length: 99 }, function (_, index) {
      const value = pad2(index + 1);
      return { value: value, label: value + ' 车' };
    }));
    $('fcTrainId').value = '06';
    $('fcUploadBtn').addEventListener('click', uploadWorkbook);
    $('fcBindingRefresh').addEventListener('click', function () { refreshLibrary(false); });
    if ($('fcShowClosedBindings')) {
      $('fcShowClosedBindings').addEventListener('change', renderBindingTable);
    }
    $('fcWorkbookBody').addEventListener('click', async function (event) {
      const button = event.target.closest('[data-waction]');
      if (!button) return;
      const action = button.getAttribute('data-waction');
      const kind = button.getAttribute('data-wkind');
      const id = button.getAttribute('data-wid');
      const item = findWorkbook(kind, id);
      if (!item) return;
      if (action === 'rename') {
        const nextName = await WB.promptDialog({
          title: '重命名工作簿',
          message: '只调整显示名称，保留原文件内容。名称不能包含 / \\ : * ? " < > |。',
          label: '新文件名称（自动保留 .xlsx 后缀）',
          value: item.name,
          placeholder: '例如：06车架修生产计划_V2.xlsx',
          maxLength: 120,
        });
        if (!nextName || nextName === item.name) return;
        try {
          const updated = await WB.post('library/rename', { kind: kind, id: id, name: nextName });
          await refreshLibrary(true);
          setHint('fcUploadHint', '已将工作簿重命名为「' + (updated.name || nextName) + '」。', 'is-ok');
          WB.toast('工作簿已重命名', 'ok');
          WB.emit('library-activated', updated);
        } catch (error) {
          setHint('fcUploadHint', '重命名失败：' + fail(error, '重命名工作簿'), 'is-error');
        }
      } else if (action === 'delete') {
        const confirmed = await WB.confirmDialog({
          title: '删除工作簿',
          message: '确认从资料库中删除「' + item.name + '」？\n仅未在已启用车辆中使用的工作簿可删除；原始本机硬盘文件不受影响。',
          confirmText: '确认删除',
          cancelText: '返回保留',
          danger: true,
        });
        if (!confirmed) return;
        try {
          await WB.post('library/delete', { kind: kind, id: id });
          await refreshLibrary(true);
          setHint('fcUploadHint', '已删除工作簿「' + item.name + '」。', 'is-ok');
          WB.toast('工作簿已删除', 'ok');
          WB.emit('library-activated', { deleted: id });
        } catch (error) {
          setHint('fcUploadHint', '删除失败：' + fail(error, '删除工作簿'), 'is-error');
        }
      }
    });
    ['fcTrainId', 'fcPlanVersion', 'fcBomVersion', 'fcNewBatch', 'fcRebasePlan'].forEach(function (id) {
      $(id).addEventListener('change', function () {
        if (id === 'fcPlanVersion' || id === 'fcBomVersion') {
          renderSheetSelects();
          syncBindingResolutions();
        }
        if (id === 'fcTrainId' || id === 'fcNewBatch') syncBatchCalendar();
        markPreviewStale();
      });
    });
    $('fcPlanStartDate').addEventListener('input', function () { markPreviewStale(); });
    ['fcPlanSheet', 'fcBomSheet'].forEach(function (id) {
      $(id).addEventListener('change', function () { syncBindingResolutions(); markPreviewStale(); });
    });
    $('fcPreviewBtn').addEventListener('click', previewLibrary);
    $('fcActivateBtn').addEventListener('click', activateLibrary);
    $('fcBindingBody').addEventListener('click', async function (event) {
      const button = event.target.closest('[data-baction]');
      if (!button) return;
      const action = button.getAttribute('data-baction');
      if (action === 'load') {
        const binding = S.lib.bindings[Number(button.dataset.index)];
        if (!binding) return;
        const planTarget = $('fcPlanVersion');
        const bomTarget = $('fcBomVersion');
        if (findWorkbook('plan', binding.plan_version_id)) {
          renderLibrarySelects();
          planTarget.value = binding.plan_version_id;
        }
        renderSheetSelects();
        if (binding.plan_sheet) $('fcPlanSheet').value = binding.plan_sheet;
        if (findWorkbook('bom', binding.bom_version_id)) bomTarget.value = binding.bom_version_id;
        renderSheetSelects();
        if (binding.bom_sheet) $('fcBomSheet').value = binding.bom_sheet;
        if (binding.train_id) $('fcTrainId').value = pad2(binding.train_id);
        $('fcNewBatch').checked = false;
        syncBatchCalendar(binding);
        S.lib.preview = null;
        S.lib.stale = false;
        renderPreview();
        setHint('fcLibraryHint', '已回填该车资料版本；请点击「预览双向核对差异」重新核对后启用。', 'is-ok');
        return;
      }
      const bid = button.getAttribute('data-bid');
      if (!bid) return;
      if (action === 'rename') {
        const curLabel = button.getAttribute('data-label') || '';
        const nextLabel = await WB.promptDialog({
          title: '调整检修批次名称',
          message: '为该车辆的检修批次设置易识别的名称（排产中心与待办池将同步展示）。',
          label: '检修批次名称',
          value: curLabel,
          placeholder: '例如：06车 2026年12月架修批次',
          maxLength: 80,
        });
        if (!nextLabel || nextLabel === curLabel) return;
        try {
          await WB.post('library/rename-batch', { batch_id: bid, label: nextLabel });
          await refreshLibrary(true);
          WB.toast('检修批次名称已更新', 'ok');
          WB.emit('library-activated', { batch_id: bid });
        } catch (error) {
          fail(error, '调整批次名称');
        }
      } else if (action === 'close') {
        const target = S.lib.bindings.find(item => str(item.batch_id) === bid);
        if (!target) return WB.toast('批次已变化，请刷新列表后重试。', 'warn');
        const confirmed = await WB.confirmDialog({
          title: '停用该车辆资料版本？',
          message: '将停用 ' + target.train_id + ' 车「' + (target.batch_label || bid) + '」（批次 ' + bid + '）。\n停用后该批次不再出现在日常排产来源下拉中，但历史排产与实绩台账完整保留，随时可勾选「显示已停用批次」恢复启用。',
          confirmText: '确认停用',
          cancelText: '返回保留',
          danger: true,
        });
        if (!confirmed) return;
        try {
          await WB.post('library/delete-binding', { batch_id: bid, mode: 'close' });
          await refreshLibrary(true);
          WB.toast('已停用该车辆批次', 'ok');
          WB.emit('library-activated', { batch_id: bid });
        } catch (error) {
          fail(error, '停用车辆批次');
        }
      } else if (action === 'restore') {
        try {
          await WB.post('library/restore-batch', { batch_id: bid });
          await refreshLibrary(true);
          WB.toast('已恢复启用该车辆批次', 'ok');
          WB.emit('library-activated', { batch_id: bid });
        } catch (error) {
          fail(error, '恢复车辆批次');
        }
      } else if (action === 'delete') {
        const confirmed = await WB.confirmDialog({
          title: '彻底删除车辆资料绑定与批次？',
          message: '将移除该车辆的绑定关系及其待办工序目录（原上传工作簿保留在上方列表中）。仅无排产/配送记录的批次可删除。',
          confirmText: '确认删除',
          cancelText: '返回保留',
          danger: true,
        });
        if (!confirmed) return;
        try {
          await WB.post('library/delete-binding', { batch_id: bid, mode: 'delete' });
          await refreshLibrary(true);
          WB.toast('车辆绑定与空批次已删除', 'ok');
          WB.emit('library-activated', { batch_id: bid });
        } catch (error) {
          fail(error, '删除车辆绑定');
        }
      }
    });
    $('fcPreviewHost').addEventListener('change', function (event) {
      const control = event.target.closest('[data-rec]');
      const item = event.target.closest('[data-plan-key], [data-bom-group]');
      if (!control || !item) return;
      const planKey = item.getAttribute('data-plan-key');
      const groupKey = item.getAttribute('data-bom-group');
      if (planKey) {
        const entry = S.lib.resolutions.plan_unmapped[planKey] || {};
        if (control.dataset.rec === 'plan-action') {
          entry.action = control.value;
          if (control.value !== 'bind_bom_node') { delete entry.l2_code; delete entry.target_code; }
        } else {
          const pair = str(control.value).split('::');
          if (pair.length === 2 && pair[0] && pair[1]) {
            entry.action = 'bind_bom_node';
            entry.l2_code = pair[0];
            entry.target_code = pair[1];
            const actionSelect = item.querySelector('[data-rec="plan-action"]');
            if (actionSelect) actionSelect.value = 'bind_bom_node';
          } else if (entry.action === 'bind_bom_node') {
            entry.action = '';
          }
        }
        S.lib.resolutions.plan_unmapped[planKey] = entry;
      } else if (groupKey) {
        const entry = S.lib.resolutions.bom_unscheduled[groupKey] || {};
        if (control.dataset.rec === 'bom-action') {
          entry.action = control.value;
          if (control.value !== 'merge_into_process') delete entry.target_process_name;
        } else if (control.value) {
          entry.action = 'merge_into_process';
          entry.target_process_name = control.value;
          const actionSelect = item.querySelector('[data-rec="bom-action"]');
          if (actionSelect) actionSelect.value = 'merge_into_process';
        }
        S.lib.resolutions.bom_unscheduled[groupKey] = entry;
      }
      markPreviewStale();
    });
  }

  async function previewLibrary() {
    const request = libraryRequest();
    const issue = libraryRequestIssue(request);
    if (issue) {
      setHint('fcLibraryHint', issue, 'is-warn');
      WB.toast(issue, 'warn');
      return;
    }
    S.lib.busy = true;
    $('fcPreviewBtn').disabled = true;
    updateActivateButton();
    setHint('fcLibraryHint', '正在解析工作簿并核对双向差异，请稍候…');
    try {
      const result = await WB.post('library/preview', request);
      if (JSON.stringify(request) !== JSON.stringify(libraryRequest())) {
        markPreviewStale();
        setHint('fcLibraryHint', '核对期间表单已修改，请重新预览。', 'is-warn');
        return;
      }
      S.lib.preview = result || null;
      S.lib.stale = false;
      renderPreview();
      const unresolved = result && result.diff && Array.isArray(result.diff.unresolved) ? result.diff.unresolved.length : 0;
      const alerts = Number(result?.reconciliation?.unresolved_alert_count || 0);
      setHint('fcLibraryHint', '核对完成，可确认启用。' +
        (unresolved ? unresolved + ' 道工序待设定适用车厢，启用后请到待办池核对，保存范围后才能排入。' : '') +
        (alerts ? '另有 ' + alerts + ' 项计划与 BOM 差异，请在生成求解快照前核对。' : ''),
        unresolved || alerts ? 'is-warn' : 'is-ok');
    } catch (error) {
      setHint('fcLibraryHint', '双向核对失败：' + fail(error, '双向核对'), 'is-error');
    } finally {
      S.lib.busy = false;
      $('fcPreviewBtn').disabled = false;
      updateActivateButton();
    }
  }

  async function activateLibrary() {
    if (!S.lib.preview || S.lib.stale) {
      WB.toast('请先预览双向核对差异，并按需完成行内处置', 'warn');
      return;
    }
    const request = libraryRequest();
    const issue = libraryRequestIssue(request);
    if (issue) {
      setHint('fcLibraryHint', issue, 'is-warn');
      return;
    }
    let crossTrain = false;
    const mismatch = planTrainMismatch();
    if (mismatch) {
      crossTrain = await WB.confirmDialog({
        title: '跨车复用资料版本确认',
        message: '目标车号为 ' + request.train_id + ' 车，但计划工作表「' + request.plan_sheet + '」属于 ' + mismatch
          + ' 车。\n跨车复用会把该表的工序与物料包结构套用到目标车，仅在确认两车修程一致时继续。',
        confirmText: '确认跨车复用并启用',
        cancelText: '返回核对',
        danger: true,
      });
      if (!crossTrain) return;
    }
    S.lib.busy = true;
    $('fcActivateBtn').disabled = true;
    setHint('fcLibraryHint', '正在启用该车资料版本并登记检修批次…');
    try {
      const result = await WB.post('library/activate', Object.assign({}, request, {
        preview_hash: S.lib.preview.preview_hash,
        cross_train_confirmed: crossTrain,
      }));
      S.lib.preview = null;
      S.lib.stale = false;
      S.lib.resolutions = { plan_unmapped: {}, bom_unscheduled: {} };
      renderPreview();
      $('fcNewBatch').checked = false;
      S.lib.batchId = result.batch_id;
      S.lib.calendarOwner = '';
      await refreshLibrary(false);
      const label = result && result.batch_label ? result.batch_label : (request.new_batch ? '已新建检修批次' : '当前在修批次');
      setHint('fcLibraryHint', '已启用 ' + request.train_id + ' 车资料版本，检修批次：' + label + '。', 'is-ok');
      WB.toast('已启用 ' + request.train_id + ' 车资料版本', 'ok');
      WB.emit('library-activated', result || { train_id: request.train_id });
    } catch (error) {
      setHint('fcLibraryHint', '启用失败：' + fail(error, '启用资料版本'), 'is-error');
    } finally {
      S.lib.busy = false;
      updateActivateButton();
    }
  }

  /* ------------------------------------------------------------------ */
  /* 2C 参数模板中心：可视化表格与静态字段                                */
  /* ------------------------------------------------------------------ */
  const TABLE_BODIES = {
    vehicles: 'fcVehicleBody',
    carrierTools: 'fcCarrierBody',
    zones: 'fcZoneBody',
    tiers: 'fcTierBody',
    candidates: 'fcCandidateBody',
  };

  const TABLE_SPECS = {
    vehicles: [
      { label: '车号', key: 'id', placeholder: '如 FORK_01', cls: 'fc-col-id' },
      { label: '车型', key: 'type_id', list: 'fcVehicleTypeOptions', placeholder: '如 FORK_2T' },
      { label: '额定载重（kg）', key: 'capacity_kg', type: 'number', min: '1', step: '50' },
      { label: '车速（m/s）', key: 'speed_mps', type: 'number', min: '0.05', step: '0.05' },
      { label: '待命点', key: 'depot_name', list: 'fcPointOptions', placeholder: '选择或输入待命点' },
      { label: '限定分级（可选）', key: 'allowed_tiers', placeholder: '留空不限，如 B,C' },
      { label: '限定区域（可选）', key: 'allowed_zones', placeholder: '留空不限，如 18道,19道' },
    ],
    carrierTools: [
      { label: '工装编号', key: 'id', placeholder: '如 T_PALLET_01', cls: 'fc-col-id' },
      { label: '类型', key: 'type_id', placeholder: '如 T_PALLET_1T' },
      { label: '自重（kg）', key: 'tare_kg', type: 'number', min: '0', step: '0.5' },
      { label: '净载重（kg）', key: 'net_capacity_kg', type: 'number', min: '1', step: '50' },
      { label: '初始位置', key: 'init_loc_id', placeholder: '默认 STORE' },
    ],
    zones: [
      { label: '作业区域', read: 'zone' },
      { label: '默认卸货点位', key: 'delivery_name', list: 'fcPointOptions', placeholder: '选择或输入卸货点' },
    ],
    tiers: [
      { label: '物料分级', read: 'tier' },
      { label: '单包重量（kg）', key: 'cargo_mass_kg', type: 'number', min: '0.1', step: '1' },
      { label: '装车时长（秒）', key: 'load_s', type: 'number', min: '0', step: '10' },
      { label: '卸货时长（秒）', key: 'unload_s', type: 'number', min: '0', step: '10' },
    ],
    candidates: [
      { label: '工序名称', key: 'name', placeholder: '填写工序名称' },
      { label: '单包重（kg）', key: 'cargo_mass_kg', type: 'number', min: '0.1', step: '1' },
      { label: '装车（秒）', key: 'load_s', type: 'number', min: '0', step: '10' },
      { label: '卸货（秒）', key: 'unload_s', type: 'number', min: '0', step: '10' },
      { label: '卸货点位', key: 'delivery_name', list: 'fcPointOptions', placeholder: '选择或输入卸货点' },
    ],
  };

  const TABLE_EMPTY = {
    vehicles: '尚未配置车辆；可点「套用车间现场试算预设」自动带出车队，或新增车辆行。',
    carrierTools: '不需要工装可留空；需要工装时按台账新增行。',
    zones: '等待读取 5 大作业区域规则…',
    tiers: '等待读取 A / B / C 分级估算规则…',
    candidates: '暂无逐工序实测行；现场全项核实模式请逐工序新增。',
  };

  function tableCell(field, row) {
    if (field.read === 'zone' || field.read === 'tier') {
      return td(field.label, '<strong>' + esc(row.label || row.key || '') + '</strong>'
        + (row.key ? ' <span class="fc-key">' + esc(row.key) + '</span>' : '')
        + (row.description ? '<div class="fc-mini">' + esc(row.description) + '</div>' : ''));
    }
    const attrs = ['class="wb-input"', 'data-k="' + field.key + '"', 'value="' + esc(row[field.key]) + '"'];
    if (field.type) attrs.push('type="' + field.type + '"');
    if (field.min !== undefined) attrs.push('min="' + field.min + '"');
    if (field.step !== undefined) attrs.push('step="' + field.step + '"');
    if (field.list) attrs.push('list="' + field.list + '"');
    if (field.placeholder) attrs.push('placeholder="' + esc(field.placeholder) + '"');
    return td(field.label, '<input ' + attrs.join(' ') + '>');
  }

  function renderTable(name) {
    const tbody = $(TABLE_BODIES[name]);
    if (!tbody) return;
    const spec = TABLE_SPECS[name];
    const rows = S.params[name] || [];
    if (!rows.length) {
      tbody.innerHTML = '<tr><td class="fc-table-note" colspan="' + (spec.length + 1) + '">' + esc(TABLE_EMPTY[name]) + '</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map(function (row, index) {
      const cells = spec.map(function (field) { return tableCell(field, row); });
      const removable = name !== 'zones' || !row.builtin;
      cells.push(td('操作', removable
        ? '<button class="wb-btn wb-btn-sm" type="button" data-act="remove">移除</button>'
        : '<span class="fc-mini">预设区域</span>'));
      return '<tr data-row="' + index + '">' + cells.join('') + '</tr>';
    }).join('');
  }

  function renderAllTables() {
    Object.keys(TABLE_BODIES).forEach(renderTable);
  }

  function bindTable(name) {
    const tbody = $(TABLE_BODIES[name]);
    if (!tbody) return;
    const handler = function (event) {
      const rowNode = event.target.closest('tr[data-row]');
      if (!rowNode) return;
      const index = Number(rowNode.dataset.row);
      const row = S.params[name][index];
      if (!row) return;
      if (event.type === 'click') {
        if (event.target.getAttribute('data-act') === 'remove') {
          S.params[name].splice(index, 1);
          renderTable(name);
          markParamsEdited();
        }
        return;
      }
      const key = event.target.getAttribute('data-k');
      if (!key) return;
      const raw = str(event.target.value).trim();
      if (NUMERIC_KEYS[key]) {
        if (!raw) delete row[key];
        else if (Number.isFinite(Number(raw))) row[key] = Number(raw);
      } else if (raw) row[key] = raw;
      else delete row[key];
      markParamsEdited();
    };
    tbody.addEventListener('input', handler);
    tbody.addEventListener('change', handler);
    tbody.addEventListener('click', handler);
  }

  function readRegime() {
    const value = str($('fcRegime') ? $('fcRegime').value : '');
    return ['synthetic', 'field_trial', 'field_verified'].indexOf(value) >= 0 ? value : 'synthetic';
  }

  function applyRegimeUi(force) {
    if (!$('fcRegime') || !$('fcAllowEstimates')) return;
    const regime = readRegime();
    const allow = $('fcAllowEstimates');
    const label = $('fcAllowLabel');
    if (regime === 'field_trial') {
      allow.disabled = false;
      if (force) allow.checked = true;
      if (label) label.classList.remove('is-disabled');
    } else {
      allow.checked = false;
      allow.disabled = true;
      if (label) label.classList.add('is-disabled');
    }
    if (regime !== 'synthetic' && ['planned_roads', 'strict_ground_aisle'].indexOf($('fcRoutingMode').value) < 0) {
      $('fcRoutingMode').value = 'planned_roads';
    }
    const regimeNotes = {
      synthetic: '合成演示：仅走通流程，不代表现场位置、载荷或时间窗。',
      field_trial: '现场试算：允许对未录入实测值的工序引用分级估算，单据会加印试运行核对水印。',
      field_verified: '现场全项核实：禁用一切估算，所有工序必须录入实测包重与装卸时长。',
    };
    const estimateNotes = {
      synthetic: '合成演示不引用分级估算。',
      field_trial: '允许对未录入实测值的工序引用下方 A/B/C 分级估算包重与装卸时长，并在单据印制试运行核对水印。',
      field_verified: '全项核实模式已自动锁定为不允许估算。',
    };
    $('fcRegimeNote').textContent = regimeNotes[regime];
    $('fcEstimateNote').textContent = estimateNotes[regime];
    if (regime === 'field_verified') setHint('fcCandidateHint', '全项核实模式：请在下方逐工序实测表补齐每一项实测包重与装卸时长。', 'is-warn');
    else if (!$('fcCandidateHint').textContent) setHint('fcCandidateHint', '现场试算模式下未填写的工序将按分级估算处理；重点工序建议录入实测值。');
  }

  function readClock(id) {
    const raw = str($(id).value).trim();
    if (!raw) return null;
    const seconds = WB.hhmmToSec(raw);
    return Number.isFinite(seconds) ? seconds : NaN;
  }

  function updateClockHints() {
    [['fcOrigin', 'fcOriginSec'], ['fcEnd', 'fcEndSec']].forEach(function (pair) {
      const input = $(pair[0]);
      const hint = $(pair[1]);
      if (!input || !hint) return;
      const raw = str(input.value).trim();
      if (!raw) {
        hint.className = 'fc-hint';
        hint.textContent = '尚未填写';
        return;
      }
      const seconds = WB.hhmmToSec(raw);
      const valid = Number.isFinite(seconds);
      hint.className = 'fc-hint ' + (valid ? 'is-ok' : 'is-error');
      hint.textContent = valid ? '等于 ' + seconds + ' 秒' : '请按 HH:MM 填写（例如 10:30）';
    });
  }

  function collectSolver() {
    const timeRaw = str($('fcSolverTimeLimit').value).trim();
    const workersRaw = str($('fcSolverWorkers').value).trim();
    const timeLimit = timeRaw === '' ? 20 : Number(timeRaw);
    const workers = workersRaw === '' ? 4 : Number(workersRaw);
    return {
      engine: $('fcSolverEngine').value === 'greedy_baseline' ? 'greedy_baseline' : 'ortools_cpsat',
      time_limit_s: Number.isFinite(timeLimit) ? timeLimit : 20,
      num_workers: Number.isInteger(workers) ? workers : 4,
      use_greedy_hint: Boolean($('fcSolverGreedy').checked),
    };
  }

  function mapLabel(path) {
    if (!path) return '未绑定场地图纸';
    const hit = S.params.maps.find(function (item) { return item.path === path; });
    return hit ? hit.name + ' · v' + hit.version : '库外路径 ' + shortId(path);
  }

  function refreshJson() {
    const host = $('fcOverlayJson');
    if (!host) return;
    try {
      host.value = JSON.stringify({ overlay_params: collectOverlay(), solver: collectSolver() }, null, 2);
      setHint('fcJsonHint', '已与可视化表单同步；如需微调可修改后点「按 JSON 回填表单」。', 'is-ok');
    } catch (error) {
      setHint('fcJsonHint', '同步底层参数失败：' + (error && error.message ? error.message : String(error)), 'is-error');
    }
  }

  function markParamsEdited() {
    if (!S.params.dataLoaded) return;
    WB.setDirty('foundation-params', true, '运输参数模板尚未另存为新版本');
    updateClockHints();
    refreshJson();
    setParamHint('表单已修改：当前为「' + REGIME_LABELS[readRegime()] + '」草稿，须另存为新版本后才能应用。', 'is-warn');
  }

  function setParamHint(message, kind) {
    const host = $('fcParamsStatus');
    if (!host) return;
    host.className = 'fc-hint' + (kind ? ' ' + kind : '');
    host.textContent = message || '';
  }

  function renderPointOptions() {
    const list = $('fcPointOptions');
    if (!list) return;
    list.replaceChildren();
    S.params.points.forEach(function (point) {
      if (!point || !point.name) return;
      const option = document.createElement('option');
      option.value = str(point.name);
      option.label = (POINT_KIND_LABELS[point.kind] || '标注点') + ' · 第 ' + point.col + ' 列第 ' + point.row + ' 行';
      list.append(option);
    });
  }

  async function refreshPoints(quiet) {
    const path = $('fcMapPath') ? $('fcMapPath').value : '';
    S.params.pointsPath = path;
    if (!path) {
      S.params.points = [];
      renderPointOptions();
      if (!quiet) setHint('fcPointsStatus', '未绑定场地图纸时，点位输入框可手工填写名称。');
      return;
    }
    if (S.params.pointsLoading) return;
    S.params.pointsLoading = true;
    try {
      const result = await WB.post('maps/points', { path: path });
      S.params.points = Array.isArray(result.points) ? result.points : [];
      renderPointOptions();
      const grid = result.grid ? '网格 ' + result.grid.columns + '×' + result.grid.rows : '';
      setHint('fcPointsStatus', '已从「' + (result.name || mapLabel(path)) + '」提取 ' + S.params.points.length
        + ' 个标注点位' + (grid ? ' · ' + grid : '') + '。', S.params.points.length ? 'is-ok' : 'is-warn');
    } catch (error) {
      S.params.points = [];
      renderPointOptions();
      setHint('fcPointsStatus', '读取该地图点位失败：' + (error && error.message ? error.message : String(error)), 'is-warn');
    } finally {
      S.params.pointsLoading = false;
    }
  }

  /* ------------------------------------------------------------------ */
  /* 2C 参数模板中心：数据装配、版本列表与参数对象                        */
  /* ------------------------------------------------------------------ */
  function normalizeVersion(item) {
    const source = item && typeof item === 'object' ? item : {};
    return {
      id: str(source.id),
      name: str(source.name) || '未命名版本',
      created_at: str(source.created_at),
      archived: source.archived === true,
      overlay_params: source.overlay_params && typeof source.overlay_params === 'object' ? source.overlay_params : {},
      solver: source.solver && typeof source.solver === 'object' ? source.solver : {},
    };
  }

  async function ensureParamsData(force) {
    if (S.params.dataLoaded && !force) return;
    if (S.params.loading) return;
    S.params.loading = true;
    setParamHint('正在并发读取参数默认值、地图库与历史版本…');
    try {
      const results = await Promise.all([
        WB.get('delivery/presets'),
        WB.post('maps/list', {}),
        WB.post('parameters/list', {}),
      ]);
      const presets = results[0] && typeof results[0] === 'object' ? results[0] : {};
      const defaults = presets.defaults && typeof presets.defaults === 'object' ? presets.defaults : {};
      S.params.defaults = defaults;
      S.params.maps = Array.isArray(results[1] && results[1].maps) ? results[1].maps : [];
      S.params.versions = (Array.isArray(results[2] && results[2].items) ? results[2].items : []).map(normalizeVersion);
      const tiers = defaults.material_tiers && typeof defaults.material_tiers === 'object' ? defaults.material_tiers : {};
      S.params.tierDefs = Object.keys(tiers).sort().map(function (key) {
        const cfg = tiers[key] || {};
        return {
          key: key,
          label: str(cfg.label) || key,
          description: str(cfg.description),
          cargo_mass_kg: num(cfg.cargo_mass_kg),
          load_s: num(cfg.load_s),
          unload_s: num(cfg.unload_s),
        };
      });
      const zoneRules = defaults.zone_dropoff_rules && typeof defaults.zone_dropoff_rules === 'object' ? defaults.zone_dropoff_rules : {};
      S.params.zoneDefs = (Array.isArray(zoneRules.zones) ? zoneRules.zones : []).map(function (zone) {
        return {
          key: str(zone.zone_key) || str(zone.region_label),
          label: str(zone.region_label) || str(zone.zone_key),
          preferred: Array.isArray(zone.preferred_names) ? zone.preferred_names : [],
        };
      });
      S.params.dataLoaded = true;
      renderMapSelect();
      renderVersionList();
      if (!S.params.currentId && !WB.isDirty('foundation-params')) applyPreset('field_trial', { silent: true });
      else refreshJson();
      setParamHint('参数默认值与历史版本已读取；表单改动后请另存为新版本。', 'is-ok');
    } catch (error) {
      setParamHint('读取参数默认值失败：' + fail(error, '读取参数默认值'), 'is-error');
    } finally {
      S.params.loading = false;
    }
  }

  function renderMapSelect() {
    const select = $('fcMapPath');
    if (!select) return;
    const items = [{ value: '', label: '不使用场地图纸（合成距离）' }].concat(S.params.maps.map(function (item) {
      return { value: str(item.path), label: str(item.name) + ' · v' + str(item.version) };
    }));
    fillSelect(select, items);
    if (!select.value) {
      const preferred = str(S.params.defaults && S.params.defaults.default_map_path);
      if (preferred && S.params.maps.some(function (item) { return item.path === preferred; })) select.value = preferred;
    }
  }

  function versionCard(item) {
    const overlay = item.overlay_params || {};
    const regime = str(overlay.parameter_regime || overlay.scenario_kind || 'synthetic');
    const end = overlay.end_s === undefined || overlay.end_s === null ? '未设时间窗' : '班次至 ' + WB.secToHhmm(overlay.end_s);
    const vehicles = Array.isArray(overlay.vehicles) ? overlay.vehicles.length : (overlay.vehicle ? 1 : 0);
    const current = item.id && item.id === S.params.currentId;
    return '<article class="fc-version' + (current ? ' is-current' : '') + (item.archived ? ' is-archived' : '')
      + '" data-vid="' + esc(item.id) + '"><div class="fc-version-main"><div class="fc-version-title">'
      + '<strong>' + esc(item.name) + '</strong>'
      + '<span class="fc-tag is-' + esc(regime) + '">' + esc(REGIME_LABELS[regime] || regime) + '</span>'
      + (item.archived ? '<span class="wb-badge is-warn">已归档</span>' : '')
      + (current ? '<span class="wb-badge is-info">编辑中</span>' : '') + '</div>'
      + '<p class="fc-version-meta"><span>' + esc(WB.dateText(item.created_at)) + '</span>'
      + '<span>' + esc(mapLabel(overlay.map_binding && overlay.map_binding.map_path)) + '</span>'
      + '<span>' + vehicles + ' 辆车</span><span>' + esc(end) + '</span>'
      + '<span class="fc-mini">版本指纹 ' + esc(shortId(item.id)) + '</span></p></div>'
      + '<div class="fc-version-actions">'
      + '<button class="wb-btn wb-btn-sm" type="button" data-vaction="load" data-vid="' + esc(item.id) + '">载入编辑</button>'
      + '<button class="wb-btn wb-btn-sm wb-btn-primary" type="button" data-vaction="apply" data-vid="' + esc(item.id) + '">应用到排产 ➔</button>'
      + '<button class="wb-btn wb-btn-sm" type="button" data-vaction="archive" data-vid="' + esc(item.id) + '">'
      + (item.archived ? '取消归档' : '归档') + '</button>'
      + '<button class="wb-btn wb-btn-sm wb-btn-danger" type="button" data-vaction="delete" data-vid="' + esc(item.id) + '">删除</button></div></article>';
  }

  function syncUpdateParamsBtn() {
    const btn = $('fcUpdateParamsBtn');
    if (!btn) return;
    const hit = S.params.currentId && S.params.versions.find(function (row) { return row.id === S.params.currentId; });
    btn.disabled = !hit || S.params.busy;
    btn.title = hit
      ? '直接保存修改覆盖当前编辑中的版本「' + hit.name + '」'
      : '先在下方点击某个版本的「载入编辑」后，才可直接保存修改到原版本';
  }

  function renderVersionList() {
    const host = $('fcVersionList');
    if (!host) return;
    const showArchived = Boolean($('fcShowArchived') && $('fcShowArchived').checked);
    const archivedCount = S.params.versions.filter(function (item) { return item.archived; }).length;
    const visible = S.params.versions.filter(function (item) { return showArchived || !item.archived; });
    $('fcVersionCount').textContent = '共 ' + S.params.versions.length + ' 个版本'
      + (showArchived ? '（含归档版本）' : '（已归档 ' + archivedCount + ' 个，勾选「显示已归档版本」可查看或恢复）') + '。';
    if (!visible.length) {
      host.innerHTML = '<p class="fc-hint">尚无已保存版本。完成上方可视化配置后点「另存为新版本」。</p>';
      return;
    }
    host.innerHTML = visible.map(versionCard).join('');
  }

  function collectOverlay() {
    const regime = readRegime();
    const origin = readClock('fcOrigin');
    const end = readClock('fcEnd');
    const mapPath = str($('fcMapPath').value);
    const speed = Number($('fcSpeedMps').value);
    const pickupName = str($('fcPickupName').value).trim();
    const deliveryName = str($('fcDeliveryName').value).trim();
    const depotName = str($('fcDepotName').value).trim();
    const binding = {
      routing_mode: str($('fcRoutingMode').value) || 'planned_roads',
      speed_mps: Number.isFinite(speed) && speed > 0 ? speed : 1.5,
      pickup_name: pickupName,
      delivery_name: deliveryName,
      depot_name: depotName,
    };
    if (mapPath) binding.map_path = mapPath;
    const overlay = {
      parameter_regime: regime,
      scenario_kind: regime,
      allow_tier_estimates: regime === 'field_trial' && Boolean($('fcAllowEstimates').checked),
      pickup_id: S.params.pickupId,
      delivery_id: S.params.deliveryId,
      pickup_name: pickupName,
      delivery_name: deliveryName,
      depot_name: depotName,
      origin_s: origin === null ? 0 : origin,
      end_s: end === null ? 37800 : end,
      lunch_break_forbidden: Boolean($('fcLunch').checked),
      use_hourly_events: Boolean($('fcHourlyEvents').checked),
      use_hourly_windows: Boolean($('fcHourlyWindows').checked),
      map_binding: regime === 'synthetic' && !mapPath ? {} : binding,
      vehicles: S.params.vehicles.map(function (row) {
        const entry = {
          id: str(row.id), type_id: str(row.type_id), capacity_kg: num(row.capacity_kg),
          speed_mps: num(row.speed_mps), depot_name: str(row.depot_name),
        };
        const tiers = Array.isArray(row.allowed_tiers) ? row.allowed_tiers.join(',') : str(row.allowed_tiers).trim();
        const zones = Array.isArray(row.allowed_zones) ? row.allowed_zones.join(',') : str(row.allowed_zones).trim();
        if (tiers) entry.allowed_tiers = tiers;
        if (zones) entry.allowed_zones = zones;
        return entry;
      }),
      carrier_tools: S.params.carrierTools.map(function (row) {
        return {
          id: str(row.id), type_id: str(row.type_id), tare_kg: num(row.tare_kg),
          net_capacity_kg: num(row.net_capacity_kg), init_loc_id: str(row.init_loc_id) || 'STORE',
        };
      }),
      zone_deliveries: {},
      tier_overrides: {},
      candidate_deliveries: {},
      notes: ['由 2C 参数模板中心可视化表单生成；估算引用关系以参数准入分级为准。'],
    };
    S.params.zones.forEach(function (row) {
      const name = str(row.delivery_name).trim();
      if (name) overlay.zone_deliveries[str(row.key)] = { delivery_name: name };
    });
    S.params.tiers.forEach(function (row) {
      const entry = {};
      ['cargo_mass_kg', 'load_s', 'unload_s'].forEach(function (key) {
        const value = num(row[key]);
        if (value !== null && value >= 0) entry[key] = value;
      });
      if (Object.keys(entry).length) overlay.tier_overrides[str(row.key)] = entry;
    });
    S.params.candidates.forEach(function (row) {
      const name = str(row.name).trim();
      if (!name) return;
      const entry = { delivery_name: str(row.delivery_name).trim() };
      ['cargo_mass_kg', 'load_s', 'unload_s'].forEach(function (key) {
        const value = num(row[key]);
        if (value !== null && value >= 0) entry[key] = value;
      });
      overlay.candidate_deliveries[name] = entry;
    });
    return overlay;
  }

  function validateParams(overlay, solver) {
    const errors = [];
    const warnings = [];
    const name = str($('fcParamsName').value).trim();
    if (!name) errors.push('请填写参数模板版本名称，便于历史版本核对。');
    if (!Number.isFinite(overlay.origin_s) || !Number.isFinite(overlay.end_s)) errors.push('班次时间窗请按 HH:MM 填写。');
    else if (overlay.end_s <= overlay.origin_s) errors.push('班次结束必须晚于班次开始。');
    if (overlay.parameter_regime === 'field_verified' && overlay.allow_tier_estimates) {
      errors.push('全项核实模式不允许引用分级估算。');
    }
    if (overlay.parameter_regime !== 'synthetic') {
      if (!overlay.map_binding.map_path) errors.push('现场参数模式必须绑定库内场地图纸。');
      if (['planned_roads', 'strict_ground_aisle'].indexOf(overlay.map_binding.routing_mode) < 0) {
        errors.push('现场参数模式必须启用「按规划通道」或「地面与通道自由通行」。');
      }
      if (!overlay.vehicles.length) errors.push('现场参数模式至少需要配置一辆车。');
      if (!overlay.pickup_name || !overlay.delivery_name) errors.push('请填写默认发料库房点位与默认卸货点位。');
      overlay.vehicles.forEach(function (vehicle, index) {
        if (!vehicle.id || !vehicle.type_id) errors.push('第 ' + (index + 1) + ' 台车缺少车号或车型。');
        if (!(vehicle.capacity_kg > 0)) errors.push('第 ' + (index + 1) + ' 台车额定载重须为正数。');
        if (!((vehicle.speed_mps || overlay.map_binding.speed_mps) > 0)) errors.push('第 ' + (index + 1) + ' 台车缺少有效车速。');
      });
    } else if (!overlay.pickup_name || !overlay.delivery_name) {
      warnings.push('合成演示建议补齐取货点与送货点名称，便于单据显示。');
    }
    if (!Number.isFinite(solver.time_limit_s) || solver.time_limit_s < 0.5 || solver.time_limit_s > 60) {
      errors.push('求解时限须在 0.5～60 秒之间。');
    }
    if (!Number.isInteger(solver.num_workers) || solver.num_workers < 1 || solver.num_workers > 16) {
      errors.push('并行线程须为 1～16 的整数。');
    }
    return { errors: errors, warnings: warnings };
  }

  /* ------------------------------------------------------------------ */
  /* 2C 参数模板中心：表单回填、一键预设、另存与版本应用                  */
  /* ------------------------------------------------------------------ */
  function tierDefaultsRows() {
    return S.params.tierDefs.map(function (def) {
      return {
        key: def.key, label: def.label, description: def.description,
        cargo_mass_kg: def.cargo_mass_kg, load_s: def.load_s, unload_s: def.unload_s,
      };
    });
  }

  function writeParamsForm(source, solver) {
    const overlay = source && typeof source === 'object' ? source : {};
    const regime = str(overlay.parameter_regime || overlay.scenario_kind);
    $('fcRegime').value = ['synthetic', 'field_trial', 'field_verified'].indexOf(regime) >= 0 ? regime : 'synthetic';
    const binding = overlay.map_binding && typeof overlay.map_binding === 'object' ? overlay.map_binding : {};
    renderMapSelect();
    $('fcMapPath').value = str(binding.map_path);
    $('fcRoutingMode').value = str(binding.routing_mode) || 'planned_roads';
    $('fcSpeedMps').value = num(binding.speed_mps) !== null ? str(binding.speed_mps) : '1.5';
    $('fcPickupName').value = str(overlay.pickup_name || binding.pickup_name);
    $('fcDeliveryName').value = str(overlay.delivery_name || binding.delivery_name);
    $('fcDepotName').value = str(overlay.depot_name || binding.depot_name);
    $('fcOrigin').value = overlay.origin_s === undefined || overlay.origin_s === null ? '' : WB.secToHhmm(overlay.origin_s);
    $('fcEnd').value = overlay.end_s === undefined || overlay.end_s === null ? '' : WB.secToHhmm(overlay.end_s);
    $('fcLunch').checked = Boolean(overlay.lunch_break_forbidden);
    $('fcHourlyEvents').checked = overlay.use_hourly_events !== false;
    $('fcHourlyWindows').checked = overlay.use_hourly_windows !== false;
    S.params.pickupId = str(overlay.pickup_id) || 'STORE';
    S.params.deliveryId = str(overlay.delivery_id) || 'STATION';
    const rawVehicles = Array.isArray(overlay.vehicles) ? overlay.vehicles : (overlay.vehicle ? [overlay.vehicle] : []);
    S.params.vehicles = rawVehicles.map(function (row) {
      const item = clone(row) || {};
      if (Array.isArray(item.allowed_tiers)) item.allowed_tiers = item.allowed_tiers.join(',');
      if (Array.isArray(item.allowed_zones)) item.allowed_zones = item.allowed_zones.join(',');
      return item;
    });
    S.params.carrierTools = clone(Array.isArray(overlay.carrier_tools) ? overlay.carrier_tools : []);
    const zoneMap = overlay.zone_deliveries && typeof overlay.zone_deliveries === 'object' ? overlay.zone_deliveries : {};
    const zones = S.params.zoneDefs.map(function (def) {
      const saved = zoneMap[def.label] && typeof zoneMap[def.label] === 'object' ? zoneMap[def.label] : {};
      return {
        key: def.label, label: def.label,
        delivery_name: str(saved.delivery_name || def.preferred[0]),
        builtin: true,
      };
    });
    Object.keys(zoneMap).forEach(function (key) {
      if (S.params.zoneDefs.some(function (def) { return def.label === key; })) return;
      const saved = zoneMap[key] && typeof zoneMap[key] === 'object' ? zoneMap[key] : {};
      zones.push({ key: key, label: key, delivery_name: str(saved.delivery_name), builtin: false });
    });
    S.params.zones = zones;
    const tierMap = overlay.tier_overrides && typeof overlay.tier_overrides === 'object' ? overlay.tier_overrides : {};
    const tiers = tierDefaultsRows();
    Object.keys(tierMap).forEach(function (key) {
      const saved = tierMap[key] && typeof tierMap[key] === 'object' ? tierMap[key] : {};
      const hit = tiers.find(function (row) { return row.key === key; });
      const values = {
        cargo_mass_kg: num(saved.cargo_mass_kg),
        load_s: num(saved.load_s),
        unload_s: num(saved.unload_s),
      };
      if (hit) Object.keys(values).forEach(function (field) { if (values[field] !== null) hit[field] = values[field]; });
      else tiers.push({ key: key, label: key, description: '', cargo_mass_kg: values.cargo_mass_kg, load_s: values.load_s, unload_s: values.unload_s });
    });
    S.params.tiers = tiers;
    const candMap = overlay.candidate_deliveries && typeof overlay.candidate_deliveries === 'object' ? overlay.candidate_deliveries : {};
    S.params.candidates = Object.keys(candMap).map(function (key) {
      const entry = candMap[key] && typeof candMap[key] === 'object' ? candMap[key] : {};
      return {
        name: key, cargo_mass_kg: num(entry.cargo_mass_kg), load_s: num(entry.load_s),
        unload_s: num(entry.unload_s), delivery_name: str(entry.delivery_name),
      };
    });
    const solverCfg = solver && typeof solver === 'object' ? solver : {};
    $('fcSolverEngine').value = solverCfg.engine === 'greedy_baseline' ? 'greedy_baseline' : 'ortools_cpsat';
    $('fcSolverTimeLimit').value = Number.isFinite(Number(solverCfg.time_limit_s)) ? String(solverCfg.time_limit_s) : '20';
    $('fcSolverWorkers').value = Number.isInteger(Number(solverCfg.num_workers)) ? String(solverCfg.num_workers) : '4';
    $('fcSolverGreedy').checked = solverCfg.use_greedy_hint !== false;
    $('fcAllowEstimates').checked = Boolean(overlay.allow_tier_estimates);
    applyRegimeUi(false);
    updateClockHints();
    renderAllTables();
    refreshJson();
    WB.setDirty('foundation-params', false);
    refreshPoints(true);
  }

  function vehiclesFromPreset(preset) {
    const specs = Array.isArray(preset.fleet_specs) ? preset.fleet_specs : [];
    const rows = [];
    const used = {};
    specs.forEach(function (spec) {
      if (!spec || spec.enabled === false) return;
      const typeId = str(spec.type_id) || 'VEHICLE';
      const count = Math.max(1, Math.min(20, Math.trunc(Number(spec.count) || 1)));
      for (let index = 1; index <= count; index += 1) {
        let id = typeId + '_' + String(index).padStart(2, '0');
        let suffix = 2;
        while (used[id]) {
          id = typeId + '_' + String(count + suffix).padStart(2, '0');
          suffix += 1;
        }
        used[id] = true;
        rows.push({
          id: id, type_id: typeId, capacity_kg: num(spec.capacity_kg),
          speed_mps: num(spec.speed_mps), depot_name: str(spec.depot_name),
          allowed_tiers: Array.isArray(spec.allowed_tiers) ? spec.allowed_tiers.join(',') : str(spec.allowed_tiers).trim(),
          allowed_zones: Array.isArray(spec.allowed_zones) ? spec.allowed_zones.join(',') : str(spec.allowed_zones).trim(),
        });
      }
    });
    return rows;
  }

  async function allowReplace() {
    return !WB.isDirty('foundation-params') || await WB.confirmDialog({
      title: '替换当前参数？', message: '当前参数还未保存，继续将替换表单内容。',
      confirmText: '放弃并替换', cancelText: '留在当前表单', danger: true,
    });
  }

  async function applyPreset(kind, options) {
    const defaults = S.params.defaults;
    if (!defaults) return;
    const opts = options || {};
    if (!opts.silent && !await allowReplace()) return;
    const preset = defaults.depot_field_preset && typeof defaults.depot_field_preset === 'object' ? defaults.depot_field_preset : {};
    const zoneRules = defaults.zone_dropoff_rules && typeof defaults.zone_dropoff_rules === 'object' ? defaults.zone_dropoff_rules : {};
    const zoneDefs = Array.isArray(zoneRules.zones) ? zoneRules.zones : [];
    S.params.tiers = tierDefaultsRows();
    if (kind === 'synthetic') {
      const demo = defaults.synthetic_overlay && typeof defaults.synthetic_overlay === 'object' ? defaults.synthetic_overlay : {};
      $('fcRegime').value = 'synthetic';
      $('fcAllowEstimates').checked = false;
      $('fcOrigin').value = WB.secToHhmm(num(demo.origin_s) || 0);
      $('fcEnd').value = WB.secToHhmm(num(demo.end_s) || 7200);
      $('fcPickupName').value = str(demo.pickup_name);
      $('fcDeliveryName').value = str(demo.delivery_name);
      $('fcDepotName').value = '';
      S.params.pickupId = str(demo.pickup_id) || 'DEMO_STORE';
      S.params.deliveryId = str(demo.delivery_id) || 'DEMO_STATION';
      renderMapSelect();
      $('fcMapPath').value = '';
      $('fcRoutingMode').value = 'planned_roads';
      $('fcSpeedMps').value = '1.5';
      $('fcLunch').checked = false;
      $('fcHourlyEvents').checked = true;
      $('fcHourlyWindows').checked = true;
      S.params.vehicles = demo.vehicle ? [{
        id: str(demo.vehicle.id), type_id: str(demo.vehicle.type_id),
        capacity_kg: num(demo.vehicle.capacity_kg), speed_mps: 1, depot_name: '',
      }] : [];
      S.params.carrierTools = [];
      S.params.candidates = [];
      S.params.zones = S.params.zoneDefs.map(function (def) {
        return { key: def.label, label: def.label, delivery_name: '', builtin: true };
      });
      $('fcSolverTimeLimit').value = '20';
      $('fcSolverWorkers').value = '4';
      $('fcSolverGreedy').checked = true;
    } else {
      const verified = kind === 'field_verified';
      const pickupNames = Array.isArray(zoneRules.pickup && zoneRules.pickup.preferred_names) ? zoneRules.pickup.preferred_names : [];
      $('fcRegime').value = verified ? 'field_verified' : 'field_trial';
      $('fcAllowEstimates').checked = !verified;
      $('fcOrigin').value = WB.secToHhmm(0);
      $('fcEnd').value = WB.secToHhmm(37800);
      $('fcPickupName').value = str(pickupNames[0]);
      S.params.pickupId = 'STORE';
      S.params.deliveryId = 'STATION';
      renderMapSelect();
      $('fcMapPath').value = str(defaults.default_map_path);
      $('fcRoutingMode').value = 'planned_roads';
      $('fcSpeedMps').value = num(preset.default_speed_mps) !== null ? str(preset.default_speed_mps) : '1.5';
      $('fcLunch').checked = Boolean(preset.lunch_break_forbidden);
      $('fcHourlyEvents').checked = true;
      $('fcHourlyWindows').checked = true;
      S.params.vehicles = vehiclesFromPreset(preset);
      $('fcDepotName').value = S.params.vehicles.length ? str(S.params.vehicles[0].depot_name) : '';
      S.params.carrierTools = [];
      S.params.zones = S.params.zoneDefs.map(function (def) {
        const match = zoneDefs.find(function (zone) {
          return str(zone.region_label) === def.label || str(zone.zone_key) === def.key;
        });
        const preferred = match && Array.isArray(match.preferred_names) ? match.preferred_names : def.preferred;
        return { key: def.label, label: def.label, delivery_name: str(preferred[0]), builtin: true };
      });
      $('fcDeliveryName').value = S.params.zones.length ? str(S.params.zones[0].delivery_name) : '';
      if (verified && !S.params.candidates.length) {
        S.params.candidates = [1, 2, 3].map(function () {
          return { name: '', cargo_mass_kg: null, load_s: null, unload_s: null, delivery_name: '' };
        });
      }
    }
    $('fcSolverEngine').value = 'ortools_cpsat';
    S.params.currentId = '';
    syncUpdateParamsBtn();
    applyRegimeUi(false);
    updateClockHints();
    renderAllTables();
    renderVersionList();
    refreshJson();
    refreshPoints(true);
    if (!opts.silent) {
      markParamsEdited();
      WB.toast('已套用「' + REGIME_LABELS[readRegime()] + '」预设，请核对后另存为新版本', 'ok');
    }
    if (kind === 'field_verified') {
      const candidateHost = $('fcCandidateBody');
      const card = candidateHost && candidateHost.closest ? candidateHost.closest('.wb-card') : null;
      if (card && typeof card.scrollIntoView === 'function') {
        try {
          card.scrollIntoView({ block: 'center', behavior: 'smooth' });
        } catch (error) {
          /* 旧版浏览器忽略滚动参数即可，不影响表单可用性 */
        }
      }
    }
  }

  async function saveParams() {
    if (S.params.busy) return;
    const overlay = collectOverlay();
    const solver = collectSolver();
    const verdict = validateParams(overlay, solver);
    if (verdict.errors.length) {
      setParamHint('无法另存：' + verdict.errors[0]
        + (verdict.errors.length > 1 ? '（共 ' + verdict.errors.length + ' 项待修正）' : ''), 'is-error');
      WB.toast(verdict.errors[0], 'error');
      return;
    }
    const stamp = WB.dateText(new Date().toISOString()).slice(5, 16).replace(/[-: T]/g, '');
    const name = str($('fcParamsName').value).trim() || ('运输参数-' + REGIME_LABELS[readRegime()] + '-' + stamp);
    $('fcParamsName').value = name;
    S.params.busy = true;
    $('fcSaveParamsBtn').disabled = true;
    setParamHint('正在另存参数版本…');
    try {
      const saved = await WB.post('parameters/save', { name: name, overlay_params: overlay, solver: solver });
      const item = normalizeVersion(saved);
      S.params.versions = S.params.versions.filter(function (row) { return row.id !== item.id; });
      S.params.versions.unshift(item);
      S.params.currentId = item.id;
      renderVersionList();
      S.params.baseline = item;
      syncUpdateParamsBtn();
      WB.setDirty('foundation-params', false);
      setParamHint('已另存为版本「' + item.name + '」；可一键应用到今日排产。', 'is-ok');
      WB.toast('参数模板已另存为新版本', 'ok');
      if (verdict.warnings.length) WB.toast(verdict.warnings[0], 'warn');
      WB.emit('params-saved', item);
    } catch (error) {
      setParamHint('另存失败：' + fail(error, '另存参数版本'), 'is-error');
    } finally {
      S.params.busy = false;
      $('fcSaveParamsBtn').disabled = false;
      syncUpdateParamsBtn();
    }
  }

  async function updateParams() {
    if (S.params.busy || !S.params.currentId) return;
    const overlay = collectOverlay();
    const solver = collectSolver();
    const verdict = validateParams(overlay, solver);
    if (verdict.errors.length) {
      setParamHint('无法保存修改：' + verdict.errors[0]
        + (verdict.errors.length > 1 ? '（共 ' + verdict.errors.length + ' 项待修正）' : ''), 'is-error');
      WB.toast(verdict.errors[0], 'error');
      return;
    }
    const name = str($('fcParamsName').value).trim();
    S.params.busy = true;
    syncUpdateParamsBtn();
    $('fcSaveParamsBtn').disabled = true;
    setParamHint('正在保存对当前参数版本的修改…');
    try {
      const saved = await WB.post('parameters/update', {
        id: S.params.currentId, name: name, overlay_params: overlay, solver: solver,
      });
      const item = normalizeVersion(saved);
      S.params.versions = S.params.versions.map(function (row) { return row.id === item.id ? item : row; });
      renderVersionList();
      S.params.baseline = item;
      syncUpdateParamsBtn();
      WB.setDirty('foundation-params', false);
      setParamHint('已原地更新参数版本「' + item.name + '」。', 'is-ok');
      WB.toast('参数模板修改已保存', 'ok');
      if (verdict.warnings.length) WB.toast(verdict.warnings[0], 'warn');
      WB.emit('params-saved', item);
    } catch (error) {
      setParamHint('保存修改失败：' + fail(error, '更新参数版本'), 'is-error');
    } finally {
      S.params.busy = false;
      $('fcSaveParamsBtn').disabled = false;
      syncUpdateParamsBtn();
    }
  }

  async function deleteParamVersion(id) {
    const item = S.params.versions.find(function (row) { return row.id === id; });
    if (!item) return;
    const confirmed = await WB.confirmDialog({
      title: '彻底删除参数模板版本？',
      message: '确认彻底删除参数模板「' + item.name + '」？\n删除后不可恢复（已生成的排产快照不受影响）。',
      confirmText: '确认删除',
      cancelText: '返回保留',
      danger: true,
    });
    if (!confirmed) return;
    try {
      await WB.post('parameters/delete', { id: id });
      S.params.versions = S.params.versions.filter(function (row) { return row.id !== id; });
      if (S.params.currentId === id) S.params.currentId = '';
      renderVersionList();
      syncUpdateParamsBtn();
      setParamHint('已删除参数模板「' + item.name + '」。', 'is-ok');
      WB.toast('参数模板已删除', 'ok');
      WB.emit('params-saved', { deleted: id });
    } catch (error) {
      fail(error, '删除参数模板');
    }
  }

  async function loadParameterVersion(id, discard) {
    if (!discard && !await allowReplace()) return false;
    const item = S.params.versions.find(function (row) { return row.id === id; });
    if (!item) {
      WB.toast('未找到该参数版本，已保留当前表单', 'warn');
      return;
    }
    S.params.currentId = item.id;
    S.params.baseline = item;
    $('fcParamsName').value = item.name;
    writeParamsForm(item.overlay_params, item.solver);
    renderVersionList();
    syncUpdateParamsBtn();
    setParamHint('已载入版本「' + item.name + '」；修改后可点「保存修改（更新当前版本）」或「另存为新版本」。', 'is-ok');
  }

  async function toggleArchive(id) {
    const item = S.params.versions.find(function (row) { return row.id === id; });
    if (!item) return;
    try {
      const saved = await WB.post('parameters/archive', { id: id, archived: !item.archived });
      const updated = normalizeVersion(saved);
      S.params.versions = S.params.versions.map(function (row) { return row.id === updated.id ? updated : row; });
      renderVersionList();
      WB.toast(updated.archived ? '版本已归档：勾选「显示已归档版本」可恢复' : '版本已取消归档', 'ok');
    } catch (error) {
      fail(error, item.archived ? '取消归档' : '归档版本');
    }
  }

  async function applyToPlanning(id) {
    try {
      const done = await WB.navigate('daily-ops', { parameter_version_id: id });
      if (done) WB.toast('已跳转到日常排产中心：将按该参数版本生成求解快照', 'ok');
    } catch (error) {
      fail(error, '应用到今日排产');
    }
  }

  async function importCandidatesFromLatestSnapshot() {
    const btn = $('fcImportCandidatesBtn');
    if (btn) btn.disabled = true;
    setHint('fcCandidateHint', '正在读取最近一次排产快照中的工序清单…');
    try {
      const listRes = await WB.get('delivery/snapshots');
      const snapshots = Array.isArray(listRes && listRes.snapshots) ? listRes.snapshots : [];
      if (!snapshots.length) {
        setHint('fcCandidateHint', '当前数据库尚无排产快照；请先在「日常排产中心」确认计划并生成快照，或点击「新增工序实测行」手工录入。', 'is-warn');
        WB.toast('尚无可用排产快照', 'warn');
        return;
      }
      const latest = snapshots[0];
      const detail = await WB.get('delivery/snapshot', { snapshot_id: latest.snapshot_id });
      const prov = detail && detail.provenance ? detail.provenance : {};
      const sideTasks = Array.isArray(prov.sidecar && prov.sidecar.tasks) ? prov.sidecar.tasks : [];
      if (!sideTasks.length) {
        setHint('fcCandidateHint', '最近快照中未包含小时级工序明细，请手工新增工序实测行。', 'is-warn');
        return;
      }
      S.params.candidates = S.params.candidates.filter(function (row) { return str(row.name).trim(); });
      const existing = {};
      S.params.candidates.forEach(function (row) { existing[str(row.name).trim()] = true; });
      let added = 0;
      sideTasks.forEach(function (task) {
        const pname = str(task.process_name).trim();
        if (!pname || existing[pname]) return;
        existing[pname] = true;
        S.params.candidates.push({
          name: pname,
          cargo_mass_kg: num(task.cargo_mass_kg),
          load_s: num(task.load_s),
          unload_s: num(task.unload_s),
          delivery_name: str(task.delivery_name),
          _tier_label: str(task.tier_label || task.tier_key),
        });
        added += 1;
      });
      renderTable('candidates');
      if (added > 0) {
        markParamsEdited();
        setHint('fcCandidateHint', '已从最近快照带出 ' + added + ' 项工序（当前共 ' + S.params.candidates.length
          + ' 项）。可先点「导出跟车实测表 CSV」现场测量，回填真实数值后将准入分级切到「现场全项核实」并另存即可去除试运行水印。', 'is-ok');
        WB.toast('已带出 ' + added + ' 项工序到实测覆盖表', 'ok');
      } else {
        setHint('fcCandidateHint', '最近快照中的所有工序均已在实测覆盖表中，未重复添加。', 'is-ok');
      }
    } catch (error) {
      setHint('fcCandidateHint', '读取最近排产快照失败：' + fail(error, '带出工序清单'), 'is-error');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function csvCell(value) {
    const raw = str(value);
    if (/[",\r\n]/.test(raw)) return '"' + raw.replace(/"/g, '""') + '"';
    return raw;
  }

  function exportCalibrationCsv() {
    const rows = (S.params.candidates || []).filter(function (row) { return str(row.name).trim(); });
    if (!rows.length) {
      setHint('fcCandidateHint', '实测覆盖表暂无工序；请先点击「从最近排产带出工序」或手工新增工序行后再导出。', 'is-warn');
      WB.toast('请先带出或新增工序再导出 CSV', 'warn');
      return;
    }
    const header = ['工序名称', '参考分级', '当前包重(kg)', '现场实测包重(kg)', '当前装车(秒)', '现场实测装车(秒)', '当前卸货(秒)', '现场实测卸货(秒)', '卸货点位', '跟车核实人/备注'];
    const lines = [header.map(csvCell).join(',')];
    rows.forEach(function (row) {
      lines.push([
        row.name,
        row._tier_label || '',
        row.cargo_mass_kg !== null && row.cargo_mass_kg !== undefined ? row.cargo_mass_kg : '',
        '',
        row.load_s !== null && row.load_s !== undefined ? row.load_s : '',
        '',
        row.unload_s !== null && row.unload_s !== undefined ? row.unload_s : '',
        '',
        row.delivery_name || '',
        '',
      ].map(csvCell).join(','));
    });
    const stamp = new Date().toISOString().slice(0, 10).replace(/-/g, '');
    const filename = '跟车实测核对表_' + stamp + '.csv';
    const blob = new Blob(['\ufeff' + lines.join('\r\n') + '\r\n'], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
    setHint('fcCandidateHint', '已导出 ' + filename + '（共 ' + rows.length + ' 项工序，Excel 可直接打开打印跟车记录）。', 'is-ok');
    WB.toast('已导出跟车实测核对表 CSV', 'ok');
  }

  function bindParams() {
    Object.keys(TABLE_BODIES).forEach(bindTable);
    $('fcRegime').addEventListener('change', function () {
      applyRegimeUi(true);
      markParamsEdited();
    });
    $('fcMapPath').addEventListener('change', function () {
      refreshPoints(false);
      markParamsEdited();
    });
    ['fcSpeedMps', 'fcPickupName', 'fcDeliveryName', 'fcDepotName', 'fcOrigin', 'fcEnd',
      'fcSolverTimeLimit', 'fcSolverWorkers', 'fcParamsName'].forEach(function (id) {
      $(id).addEventListener('input', markParamsEdited);
      $(id).addEventListener('change', markParamsEdited);
    });
    ['fcRoutingMode', 'fcSolverEngine'].forEach(function (id) {
      $(id).addEventListener('change', markParamsEdited);
    });
    ['fcAllowEstimates', 'fcLunch', 'fcHourlyEvents', 'fcHourlyWindows', 'fcSolverGreedy'].forEach(function (id) {
      $(id).addEventListener('change', markParamsEdited);
    });
    $('fcPresetField').addEventListener('click', function () { applyPreset('field_trial'); });
    $('fcPresetVerified').addEventListener('click', function () { applyPreset('field_verified'); });
    $('fcPresetSynthetic').addEventListener('click', function () { applyPreset('synthetic'); });
    $('fcSaveParamsBtn').addEventListener('click', saveParams);
    if ($('fcUpdateParamsBtn')) $('fcUpdateParamsBtn').addEventListener('click', updateParams);
    $('fcShowArchived').addEventListener('change', renderVersionList);
    $('fcVehicleAdd').addEventListener('click', function () {
      S.params.vehicles.push({ id: '', type_id: '', capacity_kg: null, speed_mps: null, depot_name: '', allowed_tiers: '', allowed_zones: '' });
      renderTable('vehicles');
      markParamsEdited();
    });
    $('fcCarrierAdd').addEventListener('click', function () {
      S.params.carrierTools.push({ id: '', type_id: 'T_PALLET_1T', tare_kg: 15, net_capacity_kg: 1000, init_loc_id: 'STORE' });
      renderTable('carrierTools');
      markParamsEdited();
    });
    $('fcImportCandidatesBtn').addEventListener('click', importCandidatesFromLatestSnapshot);
    $('fcExportCalibrationCsv').addEventListener('click', exportCalibrationCsv);
    $('fcCandidateAdd').addEventListener('click', function () {
      S.params.candidates.push({ name: '', cargo_mass_kg: null, load_s: null, unload_s: null, delivery_name: '' });
      renderTable('candidates');
      markParamsEdited();
    });
    $('fcZoneAdd').addEventListener('click', function () {
      const name = str($('fcNewZoneName').value).trim();
      if (!name) {
        WB.toast('请先填写自定义区域名称', 'warn');
        return;
      }
      if (S.params.zones.some(function (row) { return row.key === name; })) {
        WB.toast('该作业区域已存在', 'warn');
        return;
      }
      S.params.zones.push({ key: name, label: name, delivery_name: '', builtin: false });
      $('fcNewZoneName').value = '';
      renderTable('zones');
      markParamsEdited();
    });
    $('fcVersionList').addEventListener('click', function (event) {
      const button = event.target.closest('[data-vaction]');
      if (!button) return;
      const id = button.getAttribute('data-vid');
      const action = button.getAttribute('data-vaction');
      if (action === 'load') loadParameterVersion(id);
      else if (action === 'apply') applyToPlanning(id);
      else if (action === 'archive') toggleArchive(id);
      else if (action === 'delete') deleteParamVersion(id);
    });
    $('fcOverlayJson').addEventListener('input', function () {
      WB.setDirty('foundation-params', true, '底层参数 JSON 尚未回填并保存');
    });
    $('fcJsonApply').addEventListener('click', function () {
      let parsed;
      try {
        parsed = JSON.parse($('fcOverlayJson').value);
      } catch (error) {
        setHint('fcJsonHint', 'JSON 解析失败：' + (error && error.message ? error.message : String(error)), 'is-error');
        return;
      }
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        setHint('fcJsonHint', '底层参数须为对象，不能是数组或空值。', 'is-error');
        return;
      }
      const overlay = parsed.overlay_params && typeof parsed.overlay_params === 'object' ? parsed.overlay_params : parsed;
      const solver = parsed.solver && typeof parsed.solver === 'object' ? parsed.solver : {};
      S.params.currentId = '';
      syncUpdateParamsBtn();
      writeParamsForm(overlay, solver);
      renderVersionList();
      markParamsEdited();
      setHint('fcJsonHint', '已按 JSON 回填可视化表单，请核对后另存为新版本。', 'is-ok');
    });
    $('fcJsonCopy').addEventListener('click', async function () {
      const area = $('fcOverlayJson');
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) await navigator.clipboard.writeText(area.value);
        else throw new Error('clipboard unavailable');
        setHint('fcJsonHint', '底层参数 JSON 已复制到剪贴板。', 'is-ok');
      } catch (error) {
        area.focus();
        area.select();
        setHint('fcJsonHint', '浏览器未授权剪贴板，请按 Ctrl+C 复制已选中的 JSON。', 'is-warn');
      }
    });
  }

  /* ------------------------------------------------------------------ */
  /* 1m 场地画板与 CAD 导入向导：按需挂载 iframe 与库内地图快捷切换        */
  /* ------------------------------------------------------------------ */
  function syncMapActionButtons() {
    const select = $('fcMapSelect');
    const hasMap = Boolean(select && select.value);
    ['fcLoadMapBtn', 'fcRenameMapBtn', 'fcDeleteMapBtn'].forEach(function (id) {
      const btn = $(id);
      if (!btn) return;
      btn.disabled = !hasMap;
      if (id !== 'fcLoadMapBtn') {
        btn.title = hasMap ? '' : '请先在下拉框中选择库内地图版本';
      }
    });
  }

  function renderMapPanelSelect() {
    const select = $('fcMapSelect');
    if (!select) return;
    const previous = select.value;
    fillSelect(select, S.params.maps.map(function (item) {
      return { value: str(item.id), label: str(item.name) + ' · v' + str(item.version) };
    }));
    if (S.params.maps.some(function (item) { return str(item.id) === previous; })) select.value = previous;
    syncMapActionButtons();
  }

  function ensureFrame(kind) {
    const slot = (S.host || document).querySelector('[data-frame="' + kind + '"]');
    if (!slot) return null;
    let frame = slot.querySelector('iframe');
    if (!frame) {
      frame = document.createElement('iframe');
      frame.className = 'wb-iframe fc-iframe';
      frame.setAttribute('loading', 'lazy');
      frame.title = kind === 'cad' ? 'CAD 图纸清洗导入向导' : '1m 场地网格画板';
      frame.src = kind === 'cad' ? '/cad-workbench?embed=1' : '/map-editor?embed=1';
      slot.innerHTML = '';
      slot.append(frame);
    }
    return frame;
  }

  function reloadFrame(kind) {
    const slot = (S.host || document).querySelector('[data-frame="' + kind + '"]');
    if (!slot) return;
    const frame = slot.querySelector('iframe');
    if (frame) {
      frame.src = frame.src.split('&_r=')[0] + '&_r=' + Date.now();
    } else {
      ensureFrame(kind);
    }
  }

  function setMapMode(kind) {
    const mode = kind === 'cad' ? 'cad' : 'map';
    S.map.mode = mode;
    const host = S.host || document;
    host.querySelectorAll('[data-fc-mapmode]').forEach(function (button) {
      button.classList.toggle('is-active', button.getAttribute('data-fc-mapmode') === mode);
    });
    host.querySelectorAll('[data-frame]').forEach(function (slot) {
      slot.hidden = slot.getAttribute('data-frame') !== mode;
    });
    ensureFrame(mode);
  }

  async function ensureMaps(quiet) {
    try {
      const result = await WB.post('maps/list', {});
      S.params.maps = Array.isArray(result.maps) ? result.maps : S.params.maps;
      S.map.loaded = true;
      renderMapPanelSelect();
      if (S.params.dataLoaded) renderMapSelect();
      if (!quiet) setHint('fcMapStatus', '地图库已同步：共 ' + S.params.maps.length + ' 个地图版本可选。', 'is-ok');
    } catch (error) {
      setHint('fcMapStatus', '读取地图库失败：' + fail(error, '读取地图库'), 'is-error');
    }
    ensureFrame(S.map.mode);
  }

  async function loadSelectedMap() {
    const id = $('fcMapSelect').value;
    if (!id) {
      WB.toast('请先选择库内地图版本', 'warn');
      return;
    }
    const hit = S.params.maps.find(function (item) { return str(item.id) === id; });
    const name = hit ? str(hit.name) + ' · v' + str(hit.version) : '所选地图';
    const confirmed = await WB.confirmDialog({
      title: '载入库内地图到画板',
      message: '即将把「' + name + '」载入画板并替换画板当前内容。\n画板中尚未存入地图库的绘制会丢失，请先确认。',
      confirmText: '载入并刷新画板',
      cancelText: '返回保留',
      danger: true,
    });
    if (!confirmed) return;
    try {
      setHint('fcMapStatus', '正在载入「' + name + '」…');
      await WB.post('maps/open', { id: id, discard_confirmed: true });
      reloadFrame('map');
      setHint('fcMapStatus', '已载入「' + name + '」；画板刷新后可继续绘制，按 Ctrl+S 存入地图库。', 'is-ok');
      WB.toast('已载入库内地图到画板', 'ok');
    } catch (error) {
      setHint('fcMapStatus', '载入失败：' + fail(error, '载入库内地图'), 'is-error');
    }
  }

  async function onMapSaved(receipt) {
    const saved = receipt && typeof receipt === 'object' ? receipt : {};
    try {
      const result = await WB.post('maps/list', {});
      S.params.maps = Array.isArray(result.maps) ? result.maps : [];
      S.map.loaded = true;
      renderMapPanelSelect();
      if (S.params.dataLoaded) {
        renderMapSelect();
        await refreshPoints(true);
      }
      setHint('fcMapStatus', '地图库已刷新：「' + (saved.name || '未命名图纸') + '」第 '
        + (saved.version || 1) + ' 版可在画板与参数中心选用。', 'is-ok');
    } catch (error) {
      setHint('fcMapStatus', '画板存库后刷新地图库失败：' + fail(error, '刷新地图库'), 'is-warn');
    }
  }

  async function renameSelectedMap() {
    const id = $('fcMapSelect').value;
    if (!id) return WB.toast('请先选择要重命名的地图版本', 'warn');
    const hit = S.params.maps.find(function (item) { return str(item.id) === id; });
    const currentName = hit ? str(hit.name) : '';
    const nextName = await WB.promptDialog({
      title: '重命名库内地图',
      message: '修改地图版本的显示名称（不改变地图编号与已有参数模板绑定）。',
      label: '地图名称',
      value: currentName,
      placeholder: '例如：示范车间联合厂房_1m正式图',
      maxLength: 120,
    });
    if (!nextName || nextName === currentName) return;
    try {
      const updated = await WB.post('maps/rename', { id: id, name: nextName });
      await ensureMaps(true);
      if ($('fcMapSelect')) $('fcMapSelect').value = id;
      syncMapActionButtons();
      setHint('fcMapStatus', '已将地图重命名为「' + (updated.name || nextName) + '」。', 'is-ok');
      WB.toast('地图已重命名', 'ok');
    } catch (error) {
      setHint('fcMapStatus', '重命名失败：' + fail(error, '重命名地图'), 'is-error');
    }
  }

  async function deleteSelectedMap() {
    const id = $('fcMapSelect').value;
    if (!id) return WB.toast('请先选择要删除的地图版本', 'warn');
    const hit = S.params.maps.find(function (item) { return str(item.id) === id; });
    const label = hit ? str(hit.name) + ' · v' + str(hit.version) : id;
    const confirmed = await WB.confirmDialog({
      title: '删除库内地图版本？',
      message: '确认从地图库中删除「' + label + '」？\n若该地图正被未归档的参数模板引用，系统会提示先调整模板绑定。',
      confirmText: '确认删除',
      cancelText: '返回保留',
      danger: true,
    });
    if (!confirmed) return;
    try {
      await WB.post('maps/delete', { id: id });
      await ensureMaps(true);
      setHint('fcMapStatus', '已删除地图版本「' + label + '」。', 'is-ok');
      WB.toast('地图版本已删除', 'ok');
    } catch (error) {
      setHint('fcMapStatus', '删除失败：' + fail(error, '删除地图版本'), 'is-error');
    }
  }

  function bindMap() {
    $('fcRefreshMapsBtn').addEventListener('click', function () { ensureMaps(false); });
    $('fcLoadMapBtn').addEventListener('click', loadSelectedMap);
    if ($('fcRenameMapBtn')) $('fcRenameMapBtn').addEventListener('click', renameSelectedMap);
    if ($('fcDeleteMapBtn')) $('fcDeleteMapBtn').addEventListener('click', deleteSelectedMap);
    $('fcMapSelect').addEventListener('change', function () {
      syncMapActionButtons();
      setHint('fcMapStatus', '已选择库内地图；可载入画板、重命名或删除该版本。');
    });
    window.addEventListener('message', function (event) {
      if (event.origin !== location.origin || event.data?.type !== 'WB_MAP_CHANGED') return;
      if (event.source !== S.host.querySelector('[data-frame="map"] iframe')?.contentWindow) return;
      setHint('fcMapStatus', '当前画板「' + (event.data.name || '未命名场地') + '」。按 Ctrl+S 将当前图纸存入地图库。');
    });
    WB.on('map-saved', onMapSaved);
  }
})();
