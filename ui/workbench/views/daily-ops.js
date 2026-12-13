'use strict';
/* W2-1 日常排产中心：1..N 列车槽位、待办多选批量排入、工序异常处置、Rev 确认、班组卡与求解快照 */
(function () {
  const WB = window.WB;
  if (!WB) return;
  const HOURS = [1, 2, 3, 4, 5, 6, 7, 8];
  const FALLBACK_SYNTHETIC = { scenario_kind: 'synthetic', parameter_regime: 'synthetic', origin_s: 0, end_s: 7200,
    pickup_id: 'DEMO_STORE', pickup_name: '演示取货点（合成）', delivery_id: 'DEMO_STATION', delivery_name: '演示送货点（合成）',
    cargo_mass_kg: 120, load_s: 300, unload_s: 300, release_s: 0, due_s: 3600, distance_m: 40, travel_s: 60,
    vehicle: { id: 'DEMO_V1', type_id: 'DEMO_FORK_2T', capacity_kg: 1000 } };
  const ANOMALY_OPTIONS = [
    ['', '未关联待人工核对（暂不处置）'],
    ['no_delivery_needed', '纯作业无需配送'],
    ['vendor_supplied', '厂家直供 / 甲供到工位'],
    ['outsourced_no_delivery', '委外修（无厂内配送）'],
    ['outsourced_needs_delivery', '委外件需厂内转运（绑定BOM包）'],
  ];
  const state = {
    slots: [], library: { files: [], bindings: [] }, presets: null, parameters: [],
    drafts: [], planDate: '', confirmed: null, lastBuild: null, lastPreview: null,
    backlog: [], backlogPage: 0, backlogTrain: '', backlogPicked: new Set(),
    parameterId: '', busy: false, booted: false, lastParamKey: '',
  };
  const $ = function (id) { return document.getElementById(id); };
  const esc = WB.esc;
  const DRAFT_KINDS = new Set(['daily_two_train_v1', 'daily_multi_train_v1']);

  function todayIso() {
    try { return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date()); }
    catch (_) { return new Date().toISOString().slice(0, 10); }
  }
  function trainNo(value) {
    const text = String(value || '').trim().replace(/车$/, '');
    return /^\d{1,2}$/.test(text) ? text.padStart(2, '0') : text;
  }
  function validTrain(value) {
    const text = trainNo(value);
    return /^\d{2}$/.test(text) && Number(text) >= 1 && Number(text) <= 99;
  }
  function newSlot(id) {
    return { id: id, trainId: '', sourceKey: 'demo', loaded: null, selections: {}, resolutions: { plan_unmapped: {}, bom_unscheduled: {} },
      dayIndex: 1, search: '', note: '', noteKind: '', batchId: '', batchLabel: '', busy: false };
  }
  function nextSlotId() {
    for (let i = 1; i <= 12; i += 1) if (!state.slots.some(function (s) { return s.id === 'T' + i; })) return 'T' + i;
    return '';
  }
  function slotById(id) { return state.slots.find(function (s) { return s.id === id; }) || null; }
  function slotForTrain(train) { return state.slots.find(function (s) { return s.loaded && s.trainId === train; }) || state.slots.find(function (s) { return s.trainId === train; }) || null; }
  function bindingBySource(source) { return state.library.bindings.find(function (b) { return b.source_id === source; }) || null; }
  function bindingForTrain(train, batchId) {
    const list = state.library.bindings.filter(function (b) { return b.train_id === train && (!batchId || b.batch_id === batchId); });
    return list[0] || null;
  }
  function sourceOptions(slot) {
    const items = ['<option value="demo">内置演示数据（无需资料）</option>'];
    state.library.bindings.slice().sort(function (a, b) { return String(a.train_id).localeCompare(String(b.train_id), 'zh-CN', { numeric: true }); })
      .forEach(function (b) {
        const label = String(b.train_id || '') + '车 · ' + String(b.plan_sheet || '已启用计划') + ' · 已启用资料';
        items.push('<option value="' + esc(b.source_id) + '"' + (slot.sourceKey === b.source_id ? ' selected' : '') + '>' + esc(label) + '</option>');
      });
    return items.join('');
  }
  function formatCars(cars) {
    const list = [...new Set((Array.isArray(cars) ? cars : []).map(Number).filter(function (n) { return n >= 1 && n <= 6; }))].sort(function (a, b) { return a - b; });
    if (!list.length) return '未选车厢';
    if (list.length === 6) return '1–6厢';
    const contiguous = list.every(function (n, i) { return i === 0 || n === list[i - 1] + 1; });
    return contiguous && list.length >= 3 ? list[0] + '–' + list[list.length - 1] + '厢' : list.join('/') + '厢';
  }
  function note(slot, text, kind) { slot.note = text || ''; slot.noteKind = kind || ''; }
  function setMsg(text, kind) {
    const box = $('opsMsg');
    if (!box) return;
    if (!text) { box.hidden = true; box.textContent = ''; return; }
    box.hidden = false;
    box.className = 'wb-alert ' + (kind === 'error' ? 'is-error' : kind === 'warn' ? 'is-warn' : kind === 'ok' ? 'is-ok' : 'is-info');
    box.textContent = text;
  }
  function markDirty(text) {
    WB.setDirty('daily-ops', true, text || '今日排产草稿尚未保存或确认');
    renderVersion();
  }
  function clearDirty() { WB.setDirty('daily-ops', false); renderVersion(); }
  function renderVersion() {
    const box = $('opsVersion');
    if (!box) return;
    if (state.confirmed) {
      const current = confirmationCurrent();
      box.className = 'wb-badge ' + (current ? 'is-ok' : 'is-warn');
      box.textContent = '已确认 Rev ' + (state.confirmed.revision || 1) + (current ? '' : ' · 有未确认修改');
    } else {
      box.className = 'wb-badge is-warn';
      box.textContent = '尚未确认';
    }
  }
  function signature() {
    return JSON.stringify({
      date: $('opsPlanDate') ? $('opsPlanDate').value : state.planDate,
      trains: state.slots.filter(function (s) { return s.loaded; }).map(function (s) {
        return { slot: s.id, train: s.trainId, source: s.loaded.source_id, picks: Object.values(s.selections).map(function (p) {
          return [p.process_id, p.cars.slice().sort(), p.start_hour, p.end_hour];
        }).sort(), resolutions: s.resolutions };
      }),
    });
  }
  function confirmationCurrent() {
    return Boolean(state.confirmed && state.confirmed.signature === signature() &&
      state.confirmed.plan_date === ($('opsPlanDate') ? $('opsPlanDate').value : state.planDate));
  }
  function mount(container) {
    state.planDate = WB.state.date || todayIso();
    state.slots = [newSlot('T1')];
    container.innerHTML =
      '<section class="wb-card ops-head">' +
      '<div class="ops-title-row"><div><h2>今日排产中心</h2><div class="ops-meta"><span>默认 1 列车即可排产，可扩展到 12 列；每列车独立来源与工序。</span></div></div>' +
      '<div class="ops-meta"><span id="opsVersion" class="wb-badge is-warn">尚未确认</span></div></div>' +
      '<div class="ops-toolbar">' +
      '<label class="ops-meta">计划日期 <input id="opsPlanDate" class="wb-input" type="date" value="' + esc(state.planDate) + '"></label>' +
      '<button id="opsAddTrain" type="button" class="wb-btn">+ 添加在修列车</button>' +
      '<button id="opsSave" type="button" class="wb-btn">保存排产草稿</button>' +
      '<button id="opsPreview" type="button" class="wb-btn">预览今日安排</button>' +
      '<button id="opsConfirm" type="button" class="wb-btn wb-btn-primary">确认今日安排</button>' +
      '<button id="opsCard" type="button" class="wb-btn">预览班组计划卡</button>' +
      '</div>' +
      '<div class="ops-draft-row">' +
      '<label>草稿名称 <input id="opsDraftName" class="wb-input" value="今日排产_' + esc(state.planDate) + '"></label>' +
      '<label>恢复草稿 <select id="opsDraftSelect" class="wb-select"><option value="">选择已保存草稿</option></select></label>' +
      '<button id="opsRestore" type="button" class="wb-btn wb-btn-sm">恢复</button>' +
      '<button id="opsRefreshMeta" type="button" class="wb-btn wb-btn-sm wb-btn-ghost">刷新资料与模板</button>' +
      '</div>' +
      '<div id="opsMsg" class="wb-alert" hidden></div>' +
      '</section>' +
      '<section class="wb-card"><div class="wb-card-header"><div><h2 class="wb-card-title">在修列车与工序选择</h2><p class="wb-card-subtitle">先选资料来源并载入工序目录；勾选工序后设置适用车厢与作业时段。</p></div><span id="opsTrainCount" class="wb-badge">1 列</span></div>' +
      '<div id="opsTrainGrid" class="ops-train-grid"></div></section>' +
      '<section class="wb-card"><div class="wb-card-header"><div><h2 class="wb-card-title">待办池 · 多选批量排入今日</h2><p class="wb-card-subtitle">勾选多条未完成工序，一次批量排入对应列车槽位；可全选本页可用项或行内核对适用车厢。</p></div>' +
      '<div class="ops-toolbar"><select id="opsBacklogTrain" class="wb-select" aria-label="待办列车筛选"><option value="">全部列车</option></select><span id="opsBacklogCount" class="wb-badge">0 项</span></div></div>' +
      '<div id="opsBacklog" class="ops-backlog"></div></section>' +
      '<section class="wb-card"><div class="wb-card-header"><div><h2 class="wb-card-title">生成运输求解快照</h2><p class="wb-card-subtitle">确认今日安排后，选择参数模板并生成快照；合成、现场试算、现场全项核实三档模板均可用。</p></div></div>' +
      '<div class="ops-source-row"><label>参数模板版本<select id="opsParams" class="wb-select"><option value="">默认合成演示参数</option></select></label>' +
      '<button id="opsBuild" type="button" class="wb-btn wb-btn-primary">生成求解快照</button></div>' +
      '<div id="opsBuildResult" class="wb-alert" hidden></div></section>' +
      '<section class="wb-card"><div class="wb-card-header"><div><h2 class="wb-card-title">班组计划卡</h2><p class="wb-card-subtitle">卡片醒目显示当前环境、计划日期、Rev 版本、各车工序时段/车厢/负责人与计划配送物料。</p></div>' +
      '<div class="ops-toolbar"><button id="opsCardPrint" type="button" class="wb-btn wb-btn-sm">打印计划卡</button><button id="opsCardExport" type="button" class="wb-btn wb-btn-sm">导出 HTML</button></div></div>' +
      '<div id="opsCardPreview" class="ops-card-preview"><div class="wb-empty">选择工序后点击“预览班组计划卡”。</div></div></section>';
    $('opsPlanDate').onchange = function () { state.planDate = this.value; state.confirmed = null; markDirty('计划日期已变化，尚未保存或确认'); renderVersion(); };
    $('opsAddTrain').onclick = addSlot;
    $('opsSave').onclick = saveDraft;
    $('opsPreview').onclick = previewPlan;
    $('opsConfirm').onclick = confirmPlan;
    $('opsCard').onclick = renderTeamCard;
    $('opsCardPrint').onclick = function () { if ($('opsCardPreview').querySelector('.team-card')) window.print(); else WB.toast('请先预览班组计划卡。', 'warn'); };
    $('opsCardExport').onclick = exportCard;
    $('opsRestore').onclick = function () { const name = $('opsDraftSelect').value; if (!name) return WB.toast('请先选择要恢复的草稿。', 'warn'); restoreDraft(name); };
    $('opsRefreshMeta').onclick = function () { loadMeta(true); };
    $('opsBuild').onclick = buildSnapshot;
    $('opsTrainGrid').addEventListener('click', onGridClick);
    $('opsTrainGrid').addEventListener('change', onGridChange);
    $('opsTrainGrid').addEventListener('input', onGridInput);
    $('opsBacklog').addEventListener('click', onBacklogClick);
    $('opsBacklog').addEventListener('change', onBacklogChange);
    $('opsBacklog').addEventListener('submit', onBacklogSubmit);
    $('opsBacklogTrain').onchange = function () { state.backlogTrain = this.value; state.backlogPage = 0; state.backlogPicked.clear(); renderBacklog(); };
    renderTrainGrid();
    renderBacklog();
  }
  function renderTrainGrid() {
    const grid = $('opsTrainGrid');
    if (!grid) return;
    grid.innerHTML = state.slots.map(renderSlot).join('');
    const count = $('opsTrainCount');
    if (count) count.textContent = state.slots.length + ' 列';
  }
  function renderSlot(slot) {
    const loaded = slot.loaded;
    const selectedCount = Object.keys(slot.selections).length;
    return '<article class="ops-train-card" data-slot="' + esc(slot.id) + '">' +
      '<div class="ops-train-head"><span class="ops-slot-badge">' + esc(slot.id) + '</span>' +
      '<label class="ops-meta">车号 <input class="wb-input" data-role="train" value="' + esc(slot.trainId) + '" inputmode="numeric" maxlength="3" placeholder="如 06"></label>' +
      '<button type="button" class="wb-btn wb-btn-sm ops-remove" data-act="remove">移除</button></div>' +
      '<div class="ops-source-row"><label>资料来源<select class="wb-select" data-role="source">' + sourceOptions(slot) + '</select></label>' +
      '<button type="button" class="wb-btn wb-btn-sm" data-act="load">' + (loaded ? '重新载入目录' : '载入工序目录') + '</button></div>' +
      '<div class="ops-note' + (slot.noteKind === 'ok' ? ' is-ok' : slot.noteKind === 'warn' ? ' is-warn' : '') + '">' + esc(slot.note || '尚未载入：填写车号并选择资料来源后载入；也可直接使用内置演示数据。') + '</div>' +
      (loaded ? renderLoadedSlot(slot, selectedCount) : '') + '</article>';
  }
  function renderLoadedSlot(slot, selectedCount) {
    const days = Array.isArray(slot.loaded.days) ? slot.loaded.days : [];
    const dayOptions = days.map(function (d) { return '<option value="' + esc(d.index) + '"' + (Number(slot.dayIndex) === Number(d.index) ? ' selected' : '') + '>' + esc(d.label || ('计划日块 ' + d.index)) + '</option>'; }).join('');
    return '<div class="ops-section"><div class="ops-section-title"><div><strong>' + esc(trainNo(slot.trainId)) + ' 车 · 今日工序目录</strong><small>已选 ' + selectedCount + ' 道</small></div>' +
      '<div class="ops-toolbar"><select class="wb-select" data-role="day" aria-label="按计划日块筛选">' + dayOptions + '</select>' +
      '<input class="wb-input" data-role="search" value="' + esc(slot.search) + '" placeholder="查找工序" aria-label="查找工序" style="width:130px">' +
      '<button type="button" class="wb-btn wb-btn-sm wb-btn-ghost" data-act="clear">清空已选</button></div></div>' +
      '<div class="ops-meta"><span class="wb-badge">' + esc(slot.loaded.plan_sheet || '计划表') + '</span><span class="wb-badge is-info">' + esc(slot.loaded.bom_sheet || 'BOM表') + '</span>' +
      (slot.batchLabel ? '<span class="wb-badge is-ok">' + esc(slot.batchLabel) + '</span>' : '') + '</div>' +
      '<div id="opsCatBox-' + esc(slot.id) + '" class="wb-table-wrap" style="margin-top:8px">' + renderCatalogHtml(slot) + '</div></div>' +
      renderAnomalyHtml(slot) + renderSelectedHtml(slot);
  }
  function catalogRows(slot) {
    const search = String(slot.search || '').trim().toLowerCase();
    return (slot.loaded.catalog || []).filter(function (p) {
      if (search && !(String(p.name || '') + ' ' + String(p.region || '') + ' ' + String(p.code || '')).toLowerCase().includes(search)) return false;
      if (!slot.dayIndex) return true;
      if (p.source === 'bom') return true;
      const schedule = Array.isArray(p.schedule) ? p.schedule : [];
      return !schedule.length || schedule.some(function (sc) {
        const start = Number(sc.day_index || 1), end = Number(sc.end_day_index || start);
        return Number(slot.dayIndex) >= start && Number(slot.dayIndex) <= end;
      });
    });
  }
  function renderCatalogHtml(slot) {
    const rows = catalogRows(slot);
    if (!slot.loaded) return '<div class="wb-empty">请先载入工序目录。</div>';
    if (!rows.length) return '<div class="wb-empty">当前筛选下没有工序，可切换计划日块或清空查找词。</div>';
    return '<table class="wb-table ops-catalog-table"><thead><tr><th>选择</th><th>工序 / 来源</th><th>剩余车厢</th><th>适用车厢</th><th>作业时段</th><th>负责人 / 技术</th></tr></thead><tbody>' +
      rows.map(function (p) {
        const chosen = slot.selections[p.process_id];
        const available = Array.isArray(p.available_cars) ? p.available_cars.map(Number) : (Array.isArray(p.remaining_cars) ? p.remaining_cars.map(Number) : []);
        const scope = Array.isArray(p.scope_cars) ? p.scope_cars.map(Number) : [];
        const disabled = !available.length && !chosen;
        const cars = chosen ? chosen.cars : (available.length ? available : scope);
        return '<tr data-process="' + esc(p.process_id) + '"><td><input type="checkbox" data-role="pick" ' + (chosen ? 'checked' : '') + (disabled ? ' disabled title="没有可排车厢，请先回顾或撤回既有安排"' : '') + '></td>' +
          '<td><div class="ops-proc-name">' + esc(p.name || '未命名工序') + '</div><div class="ops-proc-sub">' + esc(p.source === 'bom' ? 'BOM物料包' : (p.category_label || '计划工序')) + (p.needs_review ? ' · 范围待核对' : '') + (p.region ? ' · ' + esc(p.region) : '') + '</div></td>' +
          '<td>' + esc(available.length ? available.join('/') + '厢' : (scope.length ? '已全排/已完成' : '范围待核对')) + '</td>' +
          '<td><div class="ops-car-checks">' + [1, 2, 3, 4, 5, 6].map(function (car) {
            return '<label><input type="checkbox" data-role="car" data-car="' + car + '" ' + (cars.includes(car) ? 'checked' : '') + (chosen ? '' : ' disabled') + '>' + car + '厢</label>';
          }).join('') + '</div></td>' +
          '<td><div class="ops-time"><select data-role="start" ' + (chosen ? '' : 'disabled') + '>' + HOURS.map(function (h) { return '<option value="' + h + '"' + (chosen && Number(chosen.start_hour) === h ? ' selected' : '') + '>H' + h + '</option>'; }).join('') + '</select><span>–</span>' +
          '<select data-role="end" ' + (chosen ? '' : 'disabled') + '>' + HOURS.map(function (h) { return '<option value="' + h + '"' + (chosen && Number(chosen.end_hour) === h ? ' selected' : '') + '>H' + h + '</option>'; }).join('') + '</select></div></td>' +
          '<td><div class="ops-proc-sub">' + esc(p.owner || '未填负责人') + '</div><div class="ops-proc-sub">' + esc(p.tech || '未填负责技术') + '</div></td></tr>';
      }).join('') + '</tbody></table>';
  }
  function renderAnomalyHtml(slot) {
    const rec = slot.loaded.reconciliation || {};
    const items = Array.isArray(rec.plan_unmapped_items) ? rec.plan_unmapped_items : [];
    const groups = Array.isArray(rec.bom_unscheduled_groups) ? rec.bom_unscheduled_groups : [];
    const unresolved = Number(rec.unresolved_alert_count || items.filter(function (x) { return !x.resolved; }).length + groups.filter(function (x) { return !x.resolved; }).length);
    if (!items.length && !groups.length) return '';
    const targets = Array.isArray(rec.available_bom_l3_targets) ? rec.available_bom_l3_targets : [];
    const targetOptions = targets.map(function (n) { return '<option value="' + esc(n.l2_code + '::' + n.code) + '">' + esc((n.l2_name || '') + ' → ' + (n.name || '') + ' (' + n.code + ')') + '</option>'; }).join('');
    return '<details class="ops-section ops-anomaly"' + (unresolved ? ' open' : '') + '><summary>工序异常核对 · ' + (unresolved ? unresolved + ' 项待处理' : '已全部处置') + '</summary>' +
      (items.length ? '<div class="wb-table-wrap"><table class="wb-table ops-anomaly-table"><thead><tr><th>未关联BOM工序</th><th>当前状态</th><th>五分类处置</th><th>目标BOM包</th><th>操作</th></tr></thead><tbody>' +
        items.map(function (it) {
          const key = String(it.source_sheet || slot.loaded.plan_sheet) + ':' + it.row;
          const cur = slot.resolutions.plan_unmapped[key] || slot.resolutions.plan_unmapped[String(it.row)] || it.resolution || {};
          const targetValue = cur.l2_code && cur.target_code ? cur.l2_code + '::' + cur.target_code : '';
          return '<tr data-anomaly="plan" data-key="' + esc(key) + '" data-row="' + esc(it.row) + '"><td><strong>' + esc(it.process_name) + '</strong><div class="ops-proc-sub">第' + esc(it.row) + '行 · ' + esc(it.region_title || it.workstation || '') + '</div></td>' +
            '<td><span class="wb-badge ' + (it.resolved ? 'is-ok' : 'is-warn') + '">' + esc(it.resolved ? (it.anomaly_label || '已处置') : '未关联待人工核对') + '</span></td>' +
            '<td><select data-role="anomaly-action">' + ANOMALY_OPTIONS.map(function (o) { return '<option value="' + o[0] + '"' + ((cur.action || '') === o[0] ? ' selected' : '') + '>' + esc(o[1]) + '</option>'; }).join('') + '</select></td>' +
            '<td><select data-role="anomaly-target"><option value="">选择BOM包…</option>' + targetOptions + '</select></td>' +
            '<td><button type="button" class="wb-btn wb-btn-sm" data-act="apply-plan">应用并保留勾选</button></td></tr>';
        }).join('') + '</tbody></table></div>' : '') +
      (groups.length ? '<div class="wb-table-wrap" style="margin-top:8px"><table class="wb-table ops-anomaly-table"><thead><tr><th>BOM独立物料包</th><th>说明</th><th>处置</th><th>操作</th></tr></thead><tbody>' +
        groups.map(function (g) {
          const cur = slot.resolutions.bom_unscheduled[g.group_key] || (g.resolution || {});
          return '<tr data-anomaly="bom" data-key="' + esc(g.group_key) + '"><td><strong>' + esc(g.group_name) + '</strong></td><td>' + esc(g.reason_label || '计划未单列') + ' · ' + (g.nodes || []).length + ' 个子件</td>' +
            '<td><select data-role="anomaly-action"><option value="">暂不处理</option><option value="confirm_unscheduled"' + (cur.action === 'confirm_unscheduled' ? ' selected' : '') + '>确认无需排程</option></select></td>' +
            '<td><button type="button" class="wb-btn wb-btn-sm" data-act="apply-bom">应用并保留勾选</button></td></tr>';
        }).join('') + '</tbody></table></div>' : '') + '</details>';
  }
  function renderSelectedHtml(slot) {
    const ids = Object.keys(slot.selections);
    if (!ids.length) return '<div class="ops-section"><div class="ops-section-title"><strong>今日已选工序</strong><small>尚未选择</small></div><div class="ops-note">从上方目录勾选工序，或在待办池多选批量排入。</div></div>';
    const byId = Object.fromEntries((slot.loaded.catalog || []).map(function (p) { return [p.process_id, p]; }));
    return '<div class="ops-section"><div class="ops-section-title"><strong>今日已选工序</strong><small>' + ids.length + ' 道</small></div><ul class="ops-selected-list">' +
      ids.map(function (pid) {
        const pick = slot.selections[pid], p = byId[pid] || { name: pid };
        return '<li><span><strong>' + esc(p.name) + '</strong> · ' + esc(formatCars(pick.cars)) + ' · H' + esc(pick.start_hour) + '–H' + esc(pick.end_hour) + '</span><button type="button" class="wb-btn wb-btn-sm wb-btn-ghost" data-act="unpick" data-process="' + esc(pid) + '">移出</button></li>';
      }).join('') + '</ul></div>';
  }
  function onGridClick(event) {
    const card = event.target.closest('[data-slot]');
    const act = event.target.closest('[data-act]');
    if (!card || !act) return;
    const slot = slotById(card.getAttribute('data-slot'));
    if (!slot) return;
    const action = act.getAttribute('data-act');
    if (action === 'load') loadSlot(slot, { keepSelections: false });
    else if (action === 'remove') removeSlot(slot);
    else if (action === 'clear') { slot.selections = {}; markDirty(); renderSlotRefresh(slot); }
    else if (action === 'unpick') { delete slot.selections[act.getAttribute('data-process')]; markDirty(); renderSlotRefresh(slot); }
    else if (action === 'apply-plan') applyPlanAnomaly(slot, act.closest('tr'));
    else if (action === 'apply-bom') applyBomAnomaly(slot, act.closest('tr'));
  }
  function onGridChange(event) {
    const card = event.target.closest('[data-slot]');
    if (!card) return;
    const slot = slotById(card.getAttribute('data-slot'));
    if (!slot) return;
    const role = event.target.getAttribute('data-role');
    if (role === 'source') {
      slot.sourceKey = event.target.value;
      const binding = bindingBySource(slot.sourceKey);
      if (binding) {
        slot.trainId = trainNo(binding.train_id);
        slot.batchId = binding.batch_id || '';
        slot.resolutions = Object.assign({ plan_unmapped: {}, bom_unscheduled: {} }, clone(binding.reconciliation_resolutions || {}));
        slot.resolutions.plan_unmapped = slot.resolutions.plan_unmapped || {};
        slot.resolutions.bom_unscheduled = slot.resolutions.bom_unscheduled || {};
      } else {
        slot.resolutions = { plan_unmapped: {}, bom_unscheduled: {} };
      }
      renderTrainGrid();
    } else if (role === 'train') {
      slot.trainId = trainNo(event.target.value);
      if (slot.sourceKey === 'demo') {
        const binding = bindingForTrain(slot.trainId);
        if (binding) { slot.sourceKey = binding.source_id; slot.batchId = binding.batch_id || ''; }
      }
      renderTrainGrid();
    } else if (role === 'day') {
      slot.dayIndex = Number(event.target.value) || 1;
      renderTrainGrid();
    } else if (role === 'pick') {
      const pid = event.target.closest('tr').getAttribute('data-process');
      markProcess(slot, pid, event.target.checked);
    } else if (role === 'car' || role === 'start' || role === 'end') {
      const pid = event.target.closest('tr').getAttribute('data-process');
      updatePick(slot, pid, role, event.target);
    }
  }
  function onGridInput(event) {
    const card = event.target.closest('[data-slot]');
    if (!card) return;
    const slot = slotById(card.getAttribute('data-slot'));
    if (!slot) return;
    const role = event.target.getAttribute('data-role');
    if (role === 'train') { slot.trainId = trainNo(event.target.value); markDirty(); }
    else if (role === 'search') {
      slot.search = event.target.value;
      const box = $('opsCatBox-' + slot.id);
      if (box) box.innerHTML = renderCatalogHtml(slot);
    }
  }
  function markProcess(slot, pid, checked) {
    const p = (slot.loaded.catalog || []).find(function (x) { return x.process_id === pid; });
    if (!p) return;
    if (!checked) delete slot.selections[pid];
    else {
      const available = Array.isArray(p.available_cars) ? p.available_cars.map(Number) : [];
      const scope = Array.isArray(p.scope_cars) ? p.scope_cars.map(Number) : [];
      const schedule = (Array.isArray(p.schedule) ? p.schedule : []).find(function (sc) {
        const start = Number(sc.day_index || 1), end = Number(sc.end_day_index || start);
        return Number(slot.dayIndex) >= start && Number(slot.dayIndex) <= end;
      }) || {};
      slot.selections[pid] = { process_id: pid, cars: available.length ? available : scope, start_hour: Number(schedule.start_hour || 1), end_hour: Number(schedule.end_hour || 4), delivery_name: '' };
    }
    markDirty(); renderSlotRefresh(slot);
  }
  function updatePick(slot, pid, role, input) {
    const pick = slot.selections[pid];
    if (!pick) return;
    if (role === 'car') {
      const car = Number(input.getAttribute('data-car'));
      const set = new Set(pick.cars.map(Number));
      if (input.checked) set.add(car); else set.delete(car);
      if (!set.size) { input.checked = true; return WB.toast('每道工序至少保留一个适用车厢。', 'warn'); }
      pick.cars = [...set].sort(function (a, b) { return a - b; });
    } else if (role === 'start') pick.start_hour = Number(input.value);
    else pick.end_hour = Number(input.value);
    if (Number(pick.end_hour) < Number(pick.start_hour)) pick.end_hour = pick.start_hour;
    markDirty(); renderSlotRefresh(slot);
  }
  function renderSlotRefresh(slot) {
    const card = document.querySelector('.ops-train-card[data-slot="' + slot.id + '"]');
    if (card) card.outerHTML = renderSlot(slot);
    renderVersion();
  }
  function addSlot() {
    if (state.slots.length >= 12) return WB.toast('最多可同时排 12 列在修列车。', 'warn');
    const id = nextSlotId();
    if (!id) return;
    state.slots.push(newSlot(id));
    renderTrainGrid(); markDirty();
  }
  async function removeSlot(slot) {
    if (state.slots.length <= 1) return WB.toast('至少保留 1 个列车槽位。', 'warn');
    if (Object.keys(slot.selections).length) {
      const ok = await WB.confirmDialog({ title: '移除列车槽位？', message: '该槽位已有 ' + Object.keys(slot.selections).length + ' 道已勾选工序，移除后当前未保存选择将丢失。', confirmText: '移除槽位', danger: true });
      if (!ok) return;
    }
    state.slots = state.slots.filter(function (s) { return s.id !== slot.id; });
    renderTrainGrid(); markDirty();
  }
  async function loadSlot(slot, options) {
    const opts = options || {};
    if (slot.busy || state.busy) return false;
    slot.busy = true;
    let previousRes = null;
    try {
      let train = trainNo(slot.trainId || (opts.keepSelections && slot.loaded ? slot.loaded.train_id : ''));
      if (!train && slot.sourceKey === 'demo') { train = '06'; slot.trainId = train; }
      if (!validTrain(train)) throw new Error('请填写 1–99 的车号，例如 06。');
      let binding = bindingBySource(slot.sourceKey);
      if (!binding && slot.sourceKey !== 'demo') {
        binding = bindingForTrain(train, slot.batchId);
        if (binding) slot.sourceKey = binding.source_id;
      }
      const hasLocalRes = Boolean(
        Object.keys((slot.resolutions && slot.resolutions.plan_unmapped) || {}).length ||
        Object.keys((slot.resolutions && slot.resolutions.bom_unscheduled) || {}).length
      );
      const effRes = binding && !opts.inlineAnomaly && !hasLocalRes
        ? Object.assign({ plan_unmapped: {}, bom_unscheduled: {} }, clone(binding.reconciliation_resolutions || {}))
        : clone(slot.resolutions);
      const request = binding
        ? Object.assign({}, binding, {
            slot: slot.id,
            train_id: train,
            source_mode: 'custom',
            reconciliation_resolutions: effRes,
            inline_reconcile: Boolean(opts.inlineAnomaly),
          })
        : { slot: slot.id, train_id: train, source_mode: 'builtin_demo', reconciliation_resolutions: effRes };
      try {
        const batchInfo = await WB.post('backlog/batches', { train_id: train });
        const wantedBatch = slot.batchId || (binding && binding.batch_id) || '';
        const currentBatch = (batchInfo.batches || []).find(function (b) { return wantedBatch && b.batch_id === wantedBatch; });
        if (currentBatch) slot.batchLabel = currentBatch.label || slot.batchLabel;
      } catch (_) { /* 批次标签只作说明，不阻塞载入 */ }
      note(slot, '正在载入 ' + train + ' 车工序目录…', '');
      renderSlotRefresh(slot);
      const value = await WB.post('delivery/daily/load', request);
      const validIds = new Set((value.catalog || []).map(function (p) { return p.process_id; }));
      const oldSelections = opts.keepSelections ? clone(slot.selections) : {};
      slot.loaded = value;
      slot.trainId = trainNo(value.train_id || train);
      if (binding && value.source_id && value.source_id !== slot.sourceKey) {
        slot.sourceKey = value.source_id;
        if (state.library && Array.isArray(state.library.bindings)) {
          state.library.bindings = state.library.bindings.map(function (b) {
            if (b.batch_id === (value.batch_id || binding.batch_id)) {
              return Object.assign({}, b, {
                source_id: value.source_id,
                mapping_version_id: value.mapping_version_id || b.mapping_version_id,
                reconciliation_resolutions: clone(value.reconciliation_resolutions || effRes),
              });
            }
            return b;
          });
        }
      }
      slot.selections = {};
      Object.keys(oldSelections).forEach(function (pid) { if (validIds.has(pid)) slot.selections[pid] = oldSelections[pid]; });
      previousRes = slot.resolutions;
      slot.resolutions = Object.assign({ plan_unmapped: {}, bom_unscheduled: {} }, clone(value.reconciliation_resolutions || previousRes || {}));
      slot.resolutions.plan_unmapped = slot.resolutions.plan_unmapped || {};
      slot.resolutions.bom_unscheduled = slot.resolutions.bom_unscheduled || {};
      slot.batchId = value.batch_id || (binding && binding.batch_id) || '';
      slot.batchLabel = value.batch_label || (binding && binding.batch_label) || '';
      slot.dayIndex = (value.days && value.days[0] && Number(value.days[0].index)) || 1;
      const unresolved = Number((value.reconciliation || {}).unresolved_alert_count || 0);
      note(slot, '已载入 ' + (value.plan_sheet || '计划') + ' → ' + (value.bom_sheet || 'BOM') + '，共 ' + (value.catalog || []).length + ' 项' + (unresolved ? '；' + unresolved + ' 项异常待核对。' : '。'), unresolved ? 'warn' : 'ok');
      markDirty();
      renderTrainGrid();
      return true;
    } catch (err) {
      if (previousRes) slot.resolutions = previousRes;
      note(slot, '载入失败：' + (err && err.message ? err.message : '请检查资料来源或启用批次。'), 'warn');
      setMsg('载入 ' + slot.id + ' 失败：' + (err && err.message ? err.message : '请检查资料来源。'), 'error');
      renderSlotRefresh(slot);
      return false;
    } finally {
      slot.busy = false;
    }
  }
  function clone(value) { return value === undefined ? undefined : JSON.parse(JSON.stringify(value)); }
  async function applyPlanAnomaly(slot, row) {
    if (!row) return;
    const key = row.getAttribute('data-key');
    const carRow = Number(row.getAttribute('data-row'));
    const action = row.querySelector('[data-role="anomaly-action"]').value;
    const target = row.querySelector('[data-role="anomaly-target"]').value;
    if (action === 'outsourced_needs_delivery' && !target) return WB.toast('请选择委外件对应的 BOM 物料包。', 'warn');
    const old = clone(slot.resolutions);
    const res = action ? { action: action, anomaly_category: action } : null;
    if (action === 'outsourced_needs_delivery') { const parts = target.split('::'); res.l2_code = parts[0]; res.target_code = parts[1]; }
    if (res) { slot.resolutions.plan_unmapped[key] = res; slot.resolutions.plan_unmapped[String(carRow)] = res; }
    else { delete slot.resolutions.plan_unmapped[key]; delete slot.resolutions.plan_unmapped[String(carRow)]; }
    const ok = await loadSlot(slot, { keepSelections: true, inlineAnomaly: true });
    if (!ok) { slot.resolutions = old; renderSlotRefresh(slot); }
  }
  async function applyBomAnomaly(slot, row) {
    if (!row) return;
    const key = row.getAttribute('data-key');
    const action = row.querySelector('[data-role="anomaly-action"]').value;
    const old = clone(slot.resolutions);
    if (action) slot.resolutions.bom_unscheduled[key] = { action: action }; else delete slot.resolutions.bom_unscheduled[key];
    const ok = await loadSlot(slot, { keepSelections: true, inlineAnomaly: true });
    if (!ok) { slot.resolutions = old; renderSlotRefresh(slot); }
  }
  function collectState() {
    const active = state.slots.filter(function (s) { return s.loaded; });
    if (!active.length) throw new Error('请至少载入 1 列车的工序目录。');
    const planDate = $('opsPlanDate').value;
    if (!planDate) throw new Error('请选择计划日期。');
    const data = {
      plan_date: planDate,
      trains: active.map(function (s) {
        const src = s.loaded;
        return {
          slot: s.id, train_id: trainNo(s.trainId), source_id: src.source_id || '',
          batch_id: s.batchId || src.batch_id || '', maintenance_day: Number(s.dayIndex) || 1,
          selections: Object.values(s.selections).map(function (p) {
            return { process_id: p.process_id, cars: p.cars.slice().sort(function (a, b) { return a - b; }), start_hour: Number(p.start_hour), end_hour: Number(p.end_hour), delivery_name: String(p.delivery_name || '') };
          }),
          reconciliation_resolutions: clone(s.resolutions),
          source: { source_mode: src.source_mode, plan_path: src.plan_path, bom_path: src.bom_path, plan_sheet: src.plan_sheet, bom_sheet: src.bom_sheet,
            batch_id: s.batchId || src.batch_id || '', batch_label: s.batchLabel || src.batch_label || '', bom_confirmed: src.bom_confirmed, sources: src.sources },
        };
      }),
    };
    if (state.confirmed && state.confirmed.plan_id) data.confirmed_plan_id = state.confirmed.plan_id;
    if (state.parameterId) data.parameter_version_id = state.parameterId;
    return data;
  }
  function validateSelections() {
    const active = state.slots.filter(function (s) { return s.loaded; });
    if (!active.length) return '请至少载入 1 列车的工序目录。';
    let total = 0;
    for (const slot of active) {
      total += Object.keys(slot.selections).length;
      for (const pick of Object.values(slot.selections)) {
        if (!pick.cars.length) return '每道已选工序至少需要 1 个适用车厢。';
        if (Number(pick.start_hour) > Number(pick.end_hour)) return '作业结束时段不能早于开始时段。';
      }
    }
    if (!total) return '请至少勾选 1 道今日工序。';
    return '';
  }
  async function previewPlan() {
    const problem = validateSelections();
    if (problem) return WB.toast(problem, 'warn');
    try {
      setMsg('正在核对今日工序与物料事件…', 'info');
      const res = await WB.post('delivery/daily/preview', collectState());
      state.lastPreview = res;
      const groups = {};
      (res.operations || []).forEach(function (op) { (groups[op.slot] = groups[op.slot] || []).push(op); });
      const body = Object.keys(groups).map(function (slotId) {
        return '<div class="ops-section"><div class="ops-section-title"><strong>' + esc(slotId) + ' 列 · ' + esc(groups[slotId][0].train_id) + ' 车</strong><small>' + groups[slotId].length + ' 道</small></div><ul class="ops-selected-list">' +
          groups[slotId].map(function (op) { return '<li><span><strong>' + esc(op.process_name) + '</strong> · ' + esc(formatCars(op.cars)) + ' · H' + esc(op.start_hour) + '–H' + esc(op.end_hour) + '</span><small>' + esc(op.delivery_name || '按作业区匹配') + '</small></li>'; }).join('') + '</ul></div>';
      }).join('');
      const gaps = (res.blocking_gaps || []).map(function (g) { return '<li>' + esc(g.message || g.code || '待核对项') + '</li>'; }).join('');
      setMsg('预览完成：' + (res.operations || []).length + ' 道工序、' + (res.events || []).length + ' 条物料事件。' + (gaps ? '仍有待核对项。' : ''), gaps ? 'warn' : 'ok');
      const card = document.createElement('div');
      card.className = 'wb-card';
      card.style.marginTop = '12px';
      card.innerHTML = '<div class="wb-card-header"><h3 class="wb-card-title">预览结果</h3><span class="wb-badge is-info">' + esc(res.plan_date) + '</span></div>' + body +
        (gaps ? '<div class="wb-alert is-warn"><strong>待核对：</strong><ul>' + gaps + '</ul></div>' : '');
      const old = document.querySelector('.ops-preview-result');
      if (old) old.remove();
      card.classList.add('ops-preview-result');
      $('opsTrainGrid').after(card);
    } catch (err) { setMsg('预览失败：' + (err && err.message ? err.message : '请检查工序与资料。'), 'error'); }
  }
  async function saveDraft() {
    try {
      const planData = collectState();
      const name = ($('opsDraftName').value || '').trim() || ('今日排产_' + planData.plan_date);
      setMsg('正在保存排产草稿…', 'info');
      const res = await WB.post('delivery/daily/save', { draft_name: name, state: Object.assign({}, planData, { draft_kind: 'daily_multi_train_v1', confirmed_plan: state.confirmed || null }) });
      $('opsDraftName').value = res.draft_name || name;
      clearDirty();
      setMsg('排产草稿已保存：' + (res.draft_name || name) + '。保存草稿不等于确认安排。', 'ok');
      await refreshDrafts();
    } catch (err) { setMsg('保存草稿失败：' + (err && err.message ? err.message : '请补全必填信息。'), 'error'); }
  }
  async function restoreDraft(name) {
    if (!name) return;
    try {
      setMsg('正在恢复排产草稿…', 'info');
      const res = await WB.post('delivery/daily/restore', { draft_name: name });
      const draft = res.state || {};
      const loadedBySlot = {};
      (res.loaded || []).forEach(function (item) { loadedBySlot[item.slot] = item; });
      state.slots = (draft.trains || []).slice(0, 12).map(function (t, index) {
        const slot = newSlot(t.slot || ('T' + (index + 1)));
        const loaded = loadedBySlot[t.slot];
        if (!loaded) return null;
        slot.loaded = loaded; slot.trainId = trainNo(t.train_id || loaded.train_id); slot.sourceKey = loaded.source_id || 'demo';
        slot.batchId = t.batch_id || loaded.batch_id || ''; slot.batchLabel = (t.source || {}).batch_label || loaded.batch_label || '';
        slot.resolutions = Object.assign({ plan_unmapped: {}, bom_unscheduled: {} }, clone(loaded.reconciliation_resolutions || t.reconciliation_resolutions || {}));
        slot.dayIndex = Number(t.maintenance_day) || 1;
        (t.selections || []).forEach(function (pick) { slot.selections[pick.process_id] = Object.assign({}, pick); });
        note(slot, '已从草稿恢复：' + (loaded.plan_sheet || '计划') + ' → ' + (loaded.bom_sheet || 'BOM') + '。', 'ok');
        return slot;
      }).filter(Boolean);
      if (!state.slots.length) throw new Error('草稿中没有可恢复的列车。');
      $('opsPlanDate').value = draft.plan_date || state.planDate;
      state.planDate = draft.plan_date || state.planDate;
      $('opsDraftName').value = res.draft_name || name;
      state.confirmed = draft.confirmed_plan && draft.confirmed_plan.plan_id ? Object.assign({}, draft.confirmed_plan, { signature: '' }) : null;
      if (state.confirmed) state.confirmed.signature = signature();
      state.parameterId = draft.parameter_version_id || '';
      renderTrainGrid(); renderParameterOptions(); renderVersion(); clearDirty();
      setMsg('已恢复草稿「' + (res.draft_name || name) + '」。可直接修改工序；生成快照前需重新确认。', 'ok');
    } catch (err) { setMsg('恢复草稿失败：' + (err && err.message ? err.message : '草稿可能已失效。'), 'error'); }
  }
  async function confirmPlan() {
    const problem = validateSelections();
    if (problem) return WB.toast(problem, 'warn');
    if (confirmationCurrent()) return WB.toast('当前工序与已确认版本一致，无需重复确认。', 'info');
    let planData;
    try { planData = collectState(); } catch (err) { return WB.toast(err.message, 'warn'); }
    const total = planData.trains.reduce(function (n, t) { return n + t.selections.length; }, 0);
    const redo = Boolean(state.confirmed && state.confirmed.plan_id);
    const ok = await WB.confirmDialog({ title: redo ? '重新确认今日安排？' : '确认今日安排？', message: '计划日期 ' + planData.plan_date + '，' + planData.trains.length + ' 列在修列车，共 ' + total + ' 道工序。\n确认后生成新的 Rev 版本，并允许登记实绩与生成配送快照。', confirmText: redo ? '重新确认新版本' : '确认安排' });
    if (!ok) return;
    try {
      setMsg('正在确认今日安排…', 'info');
      const body = { request_id: WB.uuid(), state: planData };
      if (redo) { body.plan_id = state.confirmed.plan_id; body.base_revision = state.confirmed.revision; }
      const res = await WB.post('delivery/daily/confirm', body);
      state.confirmed = Object.assign({}, res, { signature: signature() });
      clearDirty(); renderVersion();
      setMsg('今日安排已确认：Rev ' + (res.revision || 1) + '。可登记实绩或生成运输求解快照。', 'ok');
      WB.emit('plan-confirmed', res);
    } catch (err) { setMsg('确认失败：' + (err && err.message ? err.message : '请核对工序与资料版本。'), 'error'); }
  }
  function materialLines(process) {
    const lines = [];
    [].concat(process.outbound_bom_preview || [], process.merged_bom_packages || []).forEach(function (item) {
      const text = WB.formatMaterialItem(item).text;
      if (text && text !== '—' && !lines.includes(text)) lines.push(text);
    });
    return lines;
  }
  function renderTeamCard() {
    const planDate = $('opsPlanDate').value;
    const active = state.slots.filter(function (s) { return s.loaded && Object.keys(s.selections).length; });
    if (!active.length) return WB.toast('请先勾选至少 1 道今日工序。', 'warn');
    const env = WB.state.env_mode || 'demo';
    const envText = WB.state.env_mode_label || WB.envLabelZh(env);
    const rev = state.confirmed ? state.confirmed.revision || 1 : '待确认';
    const html = '<article class="team-card">' +
      '<div class="team-card-head"><div><h3>架修车间班组计划卡</h3><p>计划日期 ' + esc(planDate) + ' · 版本 Rev ' + esc(rev) + ' · 生产与物流统一工作台</p></div>' +
      '<span class="team-card-env ' + esc(env === 'production' ? 'is-production' : env === 'trial' ? 'is-trial' : '') + '">' + esc(envText) + (env === 'demo' ? ' · 演示数据' : ' · 请按现场核对') + '</span></div>' +
      active.map(function (slot) {
        const byId = Object.fromEntries((slot.loaded.catalog || []).map(function (p) { return [p.process_id, p]; }));
        return '<section class="team-card-train"><h4>' + esc(trainNo(slot.trainId)) + ' 车 · ' + esc(slot.batchLabel || slot.loaded.plan_sheet || '当前检修批次') + '</h4>' +
          '<table><thead><tr><th>时段</th><th>工序</th><th>车厢</th><th>负责人 / 技术</th></tr></thead><tbody>' +
          Object.values(slot.selections).sort(function (a, b) { return a.start_hour - b.start_hour; }).map(function (pick) {
            const p = byId[pick.process_id] || {};
            return '<tr><td>H' + esc(pick.start_hour) + '–H' + esc(pick.end_hour) + '</td><td>' + esc(p.name || pick.process_id) + '</td><td>' + esc(formatCars(pick.cars)) + '</td><td>' + esc(p.owner || '未填') + '<br>' + esc(p.tech || '未填') + '</td></tr>';
          }).join('') + '</tbody></table>' +
          '<ul class="materials">' + (function () {
            const lines = []; Object.values(slot.selections).forEach(function (pick) { materialLines(byId[pick.process_id] || {}).forEach(function (t) { if (!lines.includes(t)) lines.push(t); }); });
            return lines.length ? lines.map(function (t) { return '<li>' + esc(t) + '</li>'; }).join('') : '<li>暂无计划配送物料明细；以确认后的配送快照为准。</li>';
          })() + '</ul></section>';
      }).join('') +
      '<div class="team-card-foot">导出于 ' + esc(WB.dateText(new Date().toISOString())) + ' · 本卡为计划安排，不代表实绩或已送达。</div></article>';
    $('opsCardPreview').innerHTML = html;
    $('opsCardPreview').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
  function exportCard() {
    const card = $('opsCardPreview').querySelector('.team-card');
    if (!card) return WB.toast('请先预览班组计划卡。', 'warn');
    const style = '.team-card{font-family:"Microsoft YaHei",sans-serif;color:#172033;background:#fff;padding:24px;max-width:1000px;margin:auto;border:1px solid #cbd5e1;border-radius:8px}.team-card-head{display:flex;justify-content:space-between;gap:8px;border-bottom:2px solid #172033;padding-bottom:10px;margin-bottom:12px}.team-card-head h3{margin:0;font-size:22px}.team-card-head p{margin:4px 0 0;font-size:12px;color:#475569}.team-card-env{border:2px solid #b45309;background:#fff3cd;color:#7c2d12;border-radius:6px;padding:5px 10px;font-size:12px;font-weight:800}.team-card-env.is-trial{border-color:#1d4ed8;background:#dbeafe}.team-card-env.is-production{border-color:#047857;background:#d1fae5}.team-card-train h4{margin:12px 0 5px}.team-card table{width:100%;border-collapse:collapse;font-size:12px}.team-card th,.team-card td{border:1px solid #cbd5e1;padding:5px;text-align:left}.team-card .materials{font-size:12px;color:#334155}.team-card-foot{margin-top:12px;border-top:1px solid #cbd5e1;padding-top:6px;font-size:11px;color:#64748b}';
    const doc = '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>班组计划卡</title><style>' + style + '</style></head><body>' + card.outerHTML + '</body></html>';
    WB.downloadText('班组计划卡_' + ($('opsPlanDate').value || '今日') + '.html', doc, 'text/html;charset=utf-8');
  }
  async function buildSnapshot() {
    if (!confirmationCurrent()) return WB.toast('请先确认当前今日安排，再生成运输求解快照。', 'warn');
    try {
      setMsg('正在生成运输求解快照…', 'info');
      const planData = collectState();
      const body = Object.assign({}, planData, { confirmed_plan_id: state.confirmed.plan_id });
      const template = state.parameters.find(function (p) { return p.id === state.parameterId; });
      if (template) body.parameter_version_id = template.id;
      else body.overlay_params = (state.presets && state.presets.defaults && state.presets.defaults.synthetic_overlay) || FALLBACK_SYNTHETIC;
      const res = await WB.post('delivery/daily/build', body);
      state.lastBuild = res;
      const box = $('opsBuildResult');
      box.hidden = false;
      if (res.ready) {
        box.className = 'wb-alert is-ok';
        box.innerHTML = '<strong>求解快照已生成。</strong> 快照编号 ' + esc(res.snapshot_id || '') + '，共 ' + esc(((res.snapshot || {}).tasks || []).length) + ' 条运输任务。' +
          '<div style="margin-top:8px"><button type="button" class="wb-btn wb-btn-sm wb-btn-primary" id="opsOpenSnapshot">一键前往运输求解</button></div>';
        $('opsOpenSnapshot').onclick = function () { WB.navigate('transport-dispatch', { case_id: 'delivery:' + res.snapshot_id, snapshot_id: res.snapshot_id }); };
      } else {
        box.className = 'wb-alert is-warn';
        const gaps = (res.blocking_gaps || []).map(function (g) { return '<li>' + esc(g.message || g.code || '待补齐项') + '</li>'; }).join('');
        box.innerHTML = '<strong>' + esc(res.blocked ? '生成被拦截，请先补齐以下信息：' : (res.message || '没有需要新生成的配送任务。')) + '</strong>' + (gaps ? '<ul>' + gaps + '</ul>' : '');
      }
    } catch (err) {
      const box = $('opsBuildResult'); box.hidden = false; box.className = 'wb-alert is-error';
      box.textContent = '生成求解快照失败：' + (err && err.message ? err.message : '请核对参数模板与确认版本。');
    }
  }
  function backlogTasks() {
    return state.backlog.filter(function (t) { return !state.backlogTrain || t.train_id === state.backlogTrain; });
  }
  function renderBacklog() {
    const host = $('opsBacklog');
    if (!host) return;
    const all = state.backlog;
    const trains = [...new Set(all.map(function (t) { return t.train_id; }).filter(Boolean))].sort();
    const sel = $('opsBacklogTrain');
    if (sel) {
      const cur = sel.value;
      sel.innerHTML = '<option value="">全部列车</option>' + trains.map(function (t) { return '<option value="' + esc(t) + '"' + (cur === t ? ' selected' : '') + '>' + esc(t) + ' 车</option>'; }).join('');
    }
    const rows = backlogTasks();
    const pages = Math.max(1, Math.ceil(rows.length / 8));
    state.backlogPage = Math.min(state.backlogPage, pages - 1);
    const pageRows = rows.slice(state.backlogPage * 8, state.backlogPage * 8 + 8);
    const available = pageRows.filter(function (t) { return (t.available_cars || []).length; });
    const allChecked = available.length && available.every(function (t) { return state.backlogPicked.has(t.task_id); });
    const count = $('opsBacklogCount'); if (count) count.textContent = all.length + ' 项';
    host.innerHTML = '<div class="ops-toolbar" style="margin-bottom:8px"><label class="ops-meta"><input type="checkbox" data-role="backlog-all"' + (allChecked ? ' checked' : '') + '> 全选本页可用项</label>' +
      '<button type="button" class="wb-btn wb-btn-sm wb-btn-primary" data-act="batch">批量排入今日安排（' + state.backlogPicked.size + '）</button>' +
      '<span class="ops-meta">可用项需已载入对应列车目录；无目录时自动按已启用资料载入。</span></div>' +
      (pageRows.length ? '<div class="wb-table-wrap"><table class="wb-table ops-backlog-table"><thead><tr><th>选择</th><th>列车 / 工序</th><th>状态</th><th>车厢</th><th>适用车厢核对</th></tr></thead><tbody>' +
        pageRows.map(function (task) {
          const cars = (task.available_cars || []).map(String).join('/') || '—';
          return '<tr data-task="' + esc(task.task_id) + '"><td><input type="checkbox" data-role="backlog-pick" ' + (state.backlogPicked.has(task.task_id) ? 'checked' : '') + ((task.available_cars || []).length ? '' : ' disabled') + '></td>' +
            '<td><strong>' + esc(task.name) + '</strong><div class="ops-proc-sub">' + esc(task.train_id) + ' 车 · ' + esc(task.batch_label || task.process_id || '') + '</div></td>' +
            '<td><span class="wb-badge">' + esc(task.status || '待排') + '</span><div class="ops-proc-sub">可排 ' + (task.available_cars || []).length + '</div></td>' +
            '<td>' + esc(cars) + '</td><td><details><summary>修改适用车厢</summary><form data-scope-task="' + esc(task.task_id) + '"><div class="ops-car-checks">' + [1, 2, 3, 4, 5, 6].map(function (c) { return '<label><input type="checkbox" name="car" value="' + c + '"' + ((task.cars || []).includes(c) ? ' checked' : '') + '>' + c + '厢</label>'; }).join('') + '</div>' +
            '<input class="wb-input" name="reason" placeholder="核对依据（必填）" value="计划核对确认适用车厢"><button type="submit" class="wb-btn wb-btn-sm">保存范围</button></form></details></td></tr>';
        }).join('') + '</tbody></table></div>' : '<div class="wb-empty">待办池没有符合条件的未完成工序。</div>') +
      '<div class="ops-pager"><span>第 ' + (state.backlogPage + 1) + ' / ' + pages + ' 页 · 每页 8 项</span><span><button type="button" class="wb-btn wb-btn-sm" data-act="prev"' + (state.backlogPage <= 0 ? ' disabled' : '') + '>上一页</button> <button type="button" class="wb-btn wb-btn-sm" data-act="next"' + (state.backlogPage >= pages - 1 ? ' disabled' : '') + '>下一页</button></span></div>';
  }
  async function resolveSlotForTask(task) {
    let slot = slotForTrain(trainNo(task.train_id));
    if (!slot) {
      if (state.slots.length >= 12) return null;
      slot = newSlot(nextSlotId()); slot.trainId = trainNo(task.train_id); state.slots.push(slot);
    }
    if (!slot.loaded) {
      const binding = bindingForTrain(trainNo(task.train_id), task.batch_id);
      if (!binding) return null;
      slot.sourceKey = binding.source_id; slot.trainId = trainNo(binding.train_id);
      if (!(await loadSlot(slot, { keepSelections: true }))) return null;
    }
    return slot;
  }
  async function batchSchedule() {
    const tasks = state.backlog.filter(function (t) { return state.backlogPicked.has(t.task_id); });
    if (!tasks.length) return WB.toast('请先勾选待办工序。', 'warn');
    let added = 0, skipped = 0;
    for (const task of tasks) {
      const slot = await resolveSlotForTask(task);
      if (!slot) { skipped += 1; continue; }
      const hit = (slot.loaded.catalog || []).find(function (p) { return p.task_id && String(p.task_id) === String(task.task_id); });
      if (!hit) { skipped += 1; continue; }
      const cars = (task.available_cars || []).filter(function (n) { return Number(n) >= 1 && Number(n) <= 6; });
      if (!cars.length) { skipped += 1; continue; }
      const existing = slot.selections[hit.process_id];
      if (existing) existing.cars = [...new Set(existing.cars.concat(cars))].sort(function (a, b) { return a - b; });
      else slot.selections[hit.process_id] = { process_id: hit.process_id, cars: cars, start_hour: 1, end_hour: 4, delivery_name: '' };
      added += 1;
    }
    state.backlogPicked.clear(); markDirty(); renderTrainGrid(); renderBacklog();
    setMsg(added + ' 道待办工序已排入今日安排' + (skipped ? '；' + skipped + ' 项因无目录/无可用车厢未排入。' : '。'), skipped ? 'warn' : 'ok');
  }
  async function saveScope(form) {
    const taskId = form.getAttribute('data-scope-task');
    const cars = [...form.querySelectorAll('input[name="car"]:checked')].map(function (i) { return Number(i.value); });
    const reason = (form.querySelector('input[name="reason"]').value || '').trim();
    if (!cars.length || !reason) return WB.toast('请选择至少一个车厢并填写核对依据。', 'warn');
    try {
      await WB.post('backlog/set-scope', { task_id: taskId, cars: cars, reason: reason, request_id: WB.uuid() });
      await loadBacklog();
      const task = state.backlog.find(function (t) { return String(t.task_id) === String(taskId); });
      const slot = task ? slotForTrain(trainNo(task.train_id)) : null;
      if (slot && slot.loaded) await loadSlot(slot, { keepSelections: true });
      WB.toast('适用车厢已保存。', 'ok');
    } catch (err) { WB.toast('保存范围失败：' + err.message, 'error'); }
  }
  function onBacklogChange(event) {
    if (event.target.getAttribute('data-role') === 'backlog-all') {
      const rows = backlogTasks().slice(state.backlogPage * 8, state.backlogPage * 8 + 8);
      rows.forEach(function (t) { if (!(t.available_cars || []).length) return; if (event.target.checked) state.backlogPicked.add(t.task_id); else state.backlogPicked.delete(t.task_id); });
      renderBacklog();
    } else if (event.target.getAttribute('data-role') === 'backlog-pick') {
      const taskId = event.target.closest('tr').getAttribute('data-task');
      if (event.target.checked) state.backlogPicked.add(taskId); else state.backlogPicked.delete(taskId);
      renderBacklog();
    }
  }
  function onBacklogClick(event) {
    const act = event.target.closest('[data-act]');
    if (!act) return;
    const kind = act.getAttribute('data-act');
    if (kind === 'batch') batchSchedule();
    else if (kind === 'prev') { state.backlogPage -= 1; renderBacklog(); }
    else if (kind === 'next') { state.backlogPage += 1; renderBacklog(); }
  }
  function onBacklogSubmit(event) {
    if (!event.target.matches('form[data-scope-task]')) return;
    event.preventDefault(); saveScope(event.target);
  }
  async function loadBacklog() {
    try {
      const res = await WB.post('backlog/list', {});
      state.backlog = Array.isArray(res.tasks) ? res.tasks : [];
      const known = new Set(state.backlog.map(function (t) { return t.task_id; }));
      state.backlogPicked.forEach(function (id) { if (!known.has(id)) state.backlogPicked.delete(id); });
      renderBacklog();
    } catch (err) { $('opsBacklog').innerHTML = '<div class="wb-alert is-error">待办池读取失败：' + esc(err.message) + '</div>'; }
  }
  function renderParameterOptions() {
    const sel = $('opsParams');
    if (!sel) return;
    sel.innerHTML = '<option value="">默认合成演示参数</option>' + state.parameters.map(function (p) {
      const cfg = p.overlay_params || {};
      const regime = cfg.parameter_regime || cfg.scenario_kind || 'synthetic';
      return '<option value="' + esc(p.id) + '"' + (state.parameterId === p.id ? ' selected' : '') + '>' + esc(p.name || '未命名模板') + ' · ' + esc(WB.regimeLabelZh(regime)) + '</option>';
    }).join('');
    sel.onchange = function () { state.parameterId = this.value; markDirty(); };
  }
  async function refreshDrafts() {
    try {
      const presets = await WB.get('delivery/presets');
      state.drafts = (presets.drafts || []).filter(function (d) { return DRAFT_KINDS.has(d.draft_kind) && d.readable !== false; });
      const sel = $('opsDraftSelect');
      sel.innerHTML = '<option value="">选择已保存草稿</option>' + state.drafts.map(function (d) { return '<option value="' + esc(d.draft_name) + '">' + esc(d.draft_name) + ' · ' + esc((d.plan_date || '')) + '</option>'; }).join('');
    } catch (_) { /* 草稿列表失败不阻塞排产 */ }
  }
  async function loadMeta(force) {
    if (state.booted && !force) return;
    const results = await Promise.allSettled([WB.post('library/list', {}), WB.post('parameters/list', {}), WB.get('delivery/presets')]);
    if (results[0].status === 'fulfilled') state.library = results[0].value || { files: [], bindings: [] };
    if (results[1].status === 'fulfilled') state.parameters = results[1].value.items || [];
    if (results[2].status === 'fulfilled') {
      state.presets = results[2].value || null;
      state.drafts = ((results[2].value || {}).drafts || []).filter(function (d) { return DRAFT_KINDS.has(d.draft_kind) && d.readable !== false; });
    }
    state.booted = true;
    state.slots.forEach(function (s) {
      if (s.sourceKey && s.sourceKey !== 'demo' && !bindingBySource(s.sourceKey)) {
        const latest = bindingForTrain(trainNo(s.trainId), s.batchId);
        if (latest) {
          s.sourceKey = latest.source_id;
          s.batchId = latest.batch_id || s.batchId;
          if (!s.loaded) {
            s.resolutions = Object.assign({ plan_unmapped: {}, bom_unscheduled: {} }, clone(latest.reconciliation_resolutions || {}));
          }
        }
      }
    });
    renderParameterOptions(); renderTrainGrid();
    await refreshDrafts();
    if (!state.backlog.length) await loadBacklog();
  }
  async function continueFromReview(params) {
    if (!params.train_id) return;
    let slot = slotForTrain(trainNo(params.train_id)) || state.slots.find(function (s) { return !s.loaded && !s.trainId; });
    if (!slot) { slot = newSlot(nextSlotId()); state.slots.push(slot); }
    slot.trainId = trainNo(params.train_id);
    const binding = bindingForTrain(trainNo(params.train_id), params.batch_id);
    if (binding) slot.sourceKey = binding.source_id;
    if (!slot.loaded && binding) await loadSlot(slot, { keepSelections: true });
    if (!slot.loaded) { setMsg(trainNo(params.train_id) + ' 车尚未启用资料；请先在资料库启用计划与 BOM，或改用内置演示数据。', 'warn'); renderTrainGrid(); return; }
    if (slot.loaded && (params.task_id || params.process_id)) {
      const hit = (slot.loaded.catalog || []).find(function (p) { return (params.task_id && String(p.task_id) === String(params.task_id)) || (params.process_id && String(p.process_id) === String(params.process_id)); });
      if (hit) {
        slot.selections[hit.process_id] = { process_id: hit.process_id, cars: (hit.available_cars || hit.scope_cars || []).slice(), start_hour: 1, end_hour: 4, delivery_name: '' };
        markDirty(); renderTrainGrid();
        setMsg('已从实绩回顾带回 ' + trainNo(params.train_id) + ' 车「' + (hit.name || '') + '」续排，请核对车厢与时段。', 'ok');
      }
    }
  }
  async function onShow(params) {
    const p = params || {};
    await loadMeta(true);
    if (p.parameter_version_id) {
      state.parameterId = String(p.parameter_version_id);
      renderParameterOptions();
    }
    const key = JSON.stringify({ draft: p.draft || '', train: p.train_id || '', task: p.task_id || '', process: p.process_id || '' });
    if (p.draft) {
      if (key !== state.lastParamKey) { state.lastParamKey = key; await restoreDraft(p.draft); }
    } else if (p.train_id) {
      if (key !== state.lastParamKey) { state.lastParamKey = key; await continueFromReview(p); }
    }
    renderVersion();
  }
  WB.on('library-activated', function () { if (state.booted) loadMeta(true); });
  WB.on('params-saved', function () { if (state.booted) loadMeta(true); });
  WB.registerView('daily-ops', { title: '日常排产中心', mount: mount, onShow: onShow });
})();
