'use strict';
/* W2-1 日常排产中心：1..N 列车槽位、待办多选批量排入、工序异常处置、Rev 确认、班组卡与求解快照 */
(function () {
  const WB = window.WB;
  if (!WB) return;
  const HOURS = [1, 2, 3, 4, 5, 6, 7, 8];
  const ANOMALY_OPTIONS = [
    ['', '未关联待人工核对（暂不处置）'],
    ['no_delivery_needed', '纯作业无需配送'],
    ['vendor_supplied', '厂家直供 / 甲供到工位'],
    ['outsourced_no_delivery', '委外修（无厂内配送）'],
    ['outsourced_needs_delivery', '委外件需厂内转运（绑定BOM包）'],
  ];
  const BACKLOG_STATUS_LABELS = {
    unplanned: '未排产',
    partial: '部分完成',
    blocked: '受阻待续',
    scheduled: '部分已排',
    needs_review: '范围待核对',
    completed: '已完成',
  };
  const BACKLOG_PAGE_SIZES = [
    [10, '10 行/页'],
    [20, '20 行/页'],
    [50, '50 行/页'],
    [100, '100 行/页'],
    [0, '全部显示'],
  ];
  const state = {
    slots: [], library: { files: [], bindings: [] }, parameters: [],
    drafts: [], planDate: '', confirmed: null, lastBuild: null, lastPreview: null,
    backlog: [], backlogPage: 0, backlogPageSize: 10, backlogTrain: '', backlogAlertFilter: 'all', backlogSearch: '',
    backlogPicked: new Set(), backlogReviewOpen: false, backlogReviewPage: 0,
    parameterId: '', busy: false, booted: false, lastParamKey: '',
    baseline: null, outputKey: '', env: '', generation: 0, backlogRequest: 0, picksOpen: false,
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
  function production() { return WB.state.env_mode === 'production'; }
  function newSlot(id) {
    return { id: id, trainId: '', sourceKey: production() ? '' : 'demo', loaded: null, selections: {}, resolutions: { plan_unmapped: {}, bom_unscheduled: {} },
      dayIndex: 1, search: '', pickFilter: 'all', showHidden: false, note: '', noteKind: '', batchId: '', batchLabel: '', busy: false };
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
    const items = [];
    if (!production()) items.push('<option value="demo"' + (slot.sourceKey === 'demo' ? ' selected' : '') + '>内置演示数据（无需资料）</option>');
    if (!slot.sourceKey || (slot.sourceKey !== 'demo' && !bindingBySource(slot.sourceKey))) {
      items.push('<option value="" selected disabled>' + (slot.loaded ? '原资料已失效，请重新载入' : '请选择已启用资料') + '</option>');
    }
    state.library.bindings.slice().sort(function (a, b) { return String(a.train_id).localeCompare(String(b.train_id), 'zh-CN', { numeric: true }); })
      .forEach(function (b) {
        const label = String(b.train_id || '') + '车 · ' + String(b.plan_sheet || '已启用计划') + ' · ' + String(b.batch_label || '已启用资料');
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
    setMsg('');
    WB.setDirty('daily-ops', true, text || '今日排产草稿尚未保存或确认');
    renderVersion();
  }
  function clearDirty() {
    state.baseline = clone({
      slots: state.slots, confirmed: state.confirmed, planDate: state.planDate,
      draftName: $('opsDraftName').value, parameterId: state.parameterId,
    });
    WB.setDirty('daily-ops', false);
    renderVersion();
  }
  function discardChanges() {
    if (state.busy) {
      WB.toast('正在提交排产操作，请完成后再切换。', 'warn');
      return false;
    }
    const saved = clone(state.baseline);
    if (!saved) return;
    state.generation++;
    state.slots = saved.slots;
    state.slots.forEach(function (s) { s.busy = false; });
    state.confirmed = saved.confirmed;
    state.planDate = saved.planDate;
    state.parameterId = saved.parameterId;
    state.lastParamKey = '';
    $('opsPlanDate').value = saved.planDate;
    $('opsDraftName').value = saved.draftName;
    state.backlogPicked.clear();
    setMsg('');
    resetOutputs();
    renderParameterOptions();
    renderTrainGrid();
    renderBacklog();
    renderVersion();
    WB.setDirty('daily-ops', false);
  }
  function resetOutputs() {
    state.lastBuild = null;
    state.lastPreview = null;
    $('opsBuildResult').hidden = true;
    $('opsBuildResult').replaceChildren();
    $('opsCardPreview').replaceChildren();
    const preview = document.querySelector('.ops-preview-result');
    if (preview) preview.remove();
  }
  function outputKey() {
    return JSON.stringify([WB.state.env_mode, signature(), confirmationCurrent() ? [state.confirmed.plan_id, state.confirmed.revision] : null]);
  }
  function currentCard() {
    return state.outputKey === outputKey() && $('opsCardPreview').querySelector('.team-card');
  }
  function syncOutputSummary() {
    const active = state.slots.filter(function (s) { return s.loaded && Object.keys(s.selections).length; });
    const totalProcs = active.reduce(function (n, s) { return n + Object.keys(s.selections).length; }, 0);
    const badge = $('opsOutputSummary');
    if (badge) {
      badge.className = 'wb-badge ' + (totalProcs ? 'is-ok' : '');
      badge.textContent = totalProcs ? ('已选 ' + active.length + ' 车 · 共 ' + totalProcs + ' 道工序') : '尚未勾选工序';
    }
    const ready = Boolean(totalProcs);
    const reason = validateSelections();
    const current = ready && !reason && confirmationCurrent();
    const loaded = state.slots.some(function (s) { return s.loaded; });
    $('opsSave').hidden = !loaded;
    $('opsDraftName').parentElement.hidden = !loaded;
    ['opsPreview', 'opsCard', 'opsOutputSection'].forEach(function (id) { $(id).hidden = !ready; });
    $('opsBuildSection').hidden = !current;
    ['opsConfirm', 'opsConfirmBottom'].forEach(function (id) {
      $(id).disabled = Boolean(reason || current);
      $(id).title = reason || (current ? '已确认当前版本，无需重复确认' : '确认后可以生成求解快照');
      $(id).textContent = current ? '已确认 Rev ' + state.confirmed.revision : (state.confirmed ? '重新确认今日安排' : '确认今日安排');
    });
    $('opsTrainGrid').querySelectorAll('[data-act="confirm-near"]').forEach(function (button) {
      button.disabled = $('opsConfirm').disabled;
      button.title = $('opsConfirm').title;
      button.textContent = $('opsConfirm').textContent + ' · 共 ' + active.length + ' 车 ' + totalProcs + ' 道';
    });
    $('opsNextStep').textContent = reason || (current ? '可生成班组计划卡或求解快照。' : '请核对车厢与时段后确认。');
    const cardReady = !reason && Boolean(currentCard());
    $('opsCardCopy').hidden = $('opsCardPrint').hidden = $('opsCardExport').hidden = $('opsCardPreview').hidden = !cardReady;
  }
  function renderVersion() {
    const key = outputKey();
    if (key !== state.outputKey) {
      resetOutputs();
      state.outputKey = key;
    }
    const box = $('opsVersion');
    if (box) {
      if (state.confirmed) {
        const current = confirmationCurrent();
        box.className = 'wb-badge ' + (current ? 'is-ok' : 'is-warn');
        box.textContent = '已确认 Rev ' + (state.confirmed.revision || 1) + (current ? '' : ' · 有未确认修改');
      } else {
        box.className = 'wb-badge is-warn';
        box.textContent = '尚未确认';
      }
    }
    syncOutputSummary();
  }
  function signature() {
    return JSON.stringify({
      date: $('opsPlanDate') ? $('opsPlanDate').value : state.planDate,
      trains: state.slots.filter(function (s) { return s.loaded; }).map(function (s) {
        return { slot: s.id, train: s.trainId, source: s.loaded.source_id, batch: s.batchId, picks: Object.values(s.selections).map(function (p) {
          return [p.process_id, p.cars.slice().sort(), p.start_hour, p.end_hour, p.delivery_name];
        }).sort(), resolutions: s.resolutions };
      }),
    });
  }
  function confirmationCurrent() {
    return Boolean(state.confirmed && state.confirmed.signature === signature() &&
      state.confirmed.plan_date === ($('opsPlanDate') ? $('opsPlanDate').value : state.planDate));
  }
  // 提交期间锁定本页，避免把请求发出后发生的修改误标为已保存或已确认。
  function guardAction(action) {
    return async function () {
      if (state.busy) return;
      const view = $('view-daily-ops');
      state.busy = true;
      view.inert = true;
      try { await action(); }
      finally { view.inert = false; state.busy = false; }
    };
  }
  function mount(container) {
    state.env = WB.state.env_mode;
    state.planDate = WB.state.date || todayIso();
    state.slots = [newSlot('T1')];
    container.innerHTML =
      '<section class="wb-card ops-head">' +
      '<div class="ops-title-row"><div><h2>今日排产中心</h2><div class="ops-meta"><span>选择车号与资料载入工序，或直接从下方待办池排入。</span></div></div>' +
      '<div class="ops-meta"><span id="opsVersion" class="wb-badge is-warn">尚未确认</span></div></div>' +
      '<div class="ops-toolbar">' +
      '<label class="ops-meta">计划日期 <input id="opsPlanDate" class="wb-input" type="date" value="' + esc(state.planDate) + '"></label>' +
      '<button id="opsAddTrain" type="button" class="wb-btn">+ 添加在修列车</button>' +
      '<button id="opsSave" type="button" class="wb-btn">保存排产草稿</button>' +
      '<button id="opsPreview" type="button" class="wb-btn">预览今日安排</button>' +
      '<button id="opsConfirm" type="button" class="wb-btn wb-btn-primary">确认今日安排</button>' +
      '<button id="opsCard" type="button" class="wb-btn">预览班组计划卡</button>' +
      '<span id="opsNextStep" class="ops-meta" role="status"></span>' +
      '</div>' +
      '<div class="ops-draft-row">' +
      '<label>草稿名称 <input id="opsDraftName" class="wb-input" value="今日排产_' + esc(state.planDate) + '"></label>' +
      '<label>恢复草稿 <select id="opsDraftSelect" class="wb-select"><option value="">选择已保存草稿</option></select></label>' +
      '<button id="opsRestore" type="button" class="wb-btn wb-btn-sm">恢复</button>' +
      '<button id="opsRenameDraft" type="button" class="wb-btn wb-btn-sm" disabled title="请先在左侧下拉框选择已保存草稿">草稿改名</button>' +
      '<button id="opsDeleteDraft" type="button" class="wb-btn wb-btn-sm wb-btn-danger" disabled title="请先在左侧下拉框选择已保存草稿">删除草稿</button>' +
      '<button id="opsRefreshMeta" type="button" class="wb-btn wb-btn-sm wb-btn-ghost">刷新资料与模板</button>' +
      '</div>' +
      '<div id="opsMsg" class="wb-alert" hidden></div>' +
      '</section>' +
      '<section class="wb-card"><div class="wb-card-header"><div><h2 class="wb-card-title">在修列车与当日工序选择</h2></div><span id="opsTrainCount" class="wb-badge">已载入 0 列</span></div>' +
      '<div id="opsTrainGrid" class="ops-train-grid"></div></section>' +
      '<section class="wb-card"><div class="wb-card-header"><div><h2 class="wb-card-title">待办池 · 多选批量排入今日</h2><p class="wb-card-subtitle">仅显示当前有可排车厢的未完成待办工序（已完成或不可选工序自动隐藏）；支持搜索、行数切换、全选/反选并批量合并至上方列车。</p></div>' +
      '<search class="ops-toolbar ops-backlog-filters" aria-label="待办池筛选">' +
      '<select id="opsBacklogTrain" class="wb-select" aria-label="待办列车筛选"><option value="">全部列车</option></select>' +
      '<select id="opsBacklogAlertFilter" class="wb-select" aria-label="按滞后或受阻筛选">' +
      '<option value="all">全部状态</option>' +
      '<option value="urgent">滞后 / 受阻 / 未完退回</option>' +
      '<option value="blocked">仅受阻未完成</option>' +
      '<option value="overdue">仅滞后未完成</option></select>' +
      '<input id="opsBacklogSearch" class="wb-input ops-search-input" type="search" value="' + esc(state.backlogSearch) + '" placeholder="搜索待办工序 / 批次 / 区域" aria-label="搜索待办工序" autocorrect="off" autocapitalize="none" spellcheck="false">' +
      '<label class="ops-meta">显示 <select id="opsBacklogPageSize" class="wb-select" aria-label="待办每页显示行数">' +
      BACKLOG_PAGE_SIZES.map(function (opt) { return '<option value="' + opt[0] + '"' + (Number(state.backlogPageSize) === opt[0] ? ' selected' : '') + '>' + esc(opt[1]) + '</option>'; }).join('') +
      '</select></label>' +
      '<span id="opsBacklogCount" class="wb-badge">0 项可排</span></search></div>' +
      '<div id="opsBacklog" class="ops-backlog"></div></section>' +
      '<section id="opsBuildSection" hidden class="wb-card"><div class="wb-card-header"><div><h2 class="wb-card-title">生成运输求解快照</h2><p class="wb-card-subtitle">按已确认版本生成快照。离开后也可在运输求解页从已确认计划生成。</p></div></div>' +
      '<div class="ops-source-row"><label>参数模板版本<select id="opsParams" class="wb-select"><option value="">默认合成演示参数</option></select></label>' +
      '<button id="opsBuild" type="button" class="wb-btn wb-btn-primary">生成求解快照</button></div>' +
      '<div id="opsBuildResult" class="wb-alert" hidden></div></section>' +
      '<section id="opsOutputSection" hidden class="wb-card"><div class="wb-card-header"><div><h2 class="wb-card-title">输出今日计划与班组计划卡</h2><p class="wb-card-subtitle">只输出已加入当日计划的工序。勾选待办后请先点击「批量排入今日安排」。</p></div>' +
      '<div class="ops-toolbar"><span id="opsOutputSummary" class="wb-badge">尚未勾选工序</span>' +
      '<button id="opsPreviewBottom" type="button" class="wb-btn wb-btn-sm">预览今日安排</button>' +
      '<button id="opsConfirmBottom" type="button" class="wb-btn wb-btn-sm wb-btn-primary">确认今日安排</button>' +
      '<button id="opsCardBottom" type="button" class="wb-btn wb-btn-sm">生成班组计划卡</button>' +
      '<button id="opsCardCopy" type="button" class="wb-btn wb-btn-sm wb-btn-primary">复制计划卡图片</button>' +
      '<button id="opsCardPrint" type="button" class="wb-btn wb-btn-sm">打印计划卡</button>' +
      '<button id="opsCardExport" type="button" class="wb-btn wb-btn-sm">导出 HTML</button></div></div>' +
      '<div id="opsCardPreview" class="ops-card-preview"><div class="wb-empty">在上方当日工序与待办池选择好工序后，点击“生成班组计划卡”或“确认今日安排”。</div></div></section>';
    $('opsPlanDate').onchange = function () {
      const name = $('opsDraftName');
      if (this.value && (!name.value.trim() || /^今日排产_\d{4}-\d{2}-\d{2}$/.test(name.value.trim()))) name.value = '今日排产_' + this.value;
      state.planDate = this.value;
      state.confirmed = null;
      state.slots.forEach(function (s) {
        if (!s.loaded || !Array.isArray(s.loaded.days)) return;
        const hit = s.loaded.days.find(function (d) { return d.date_iso && d.date_iso === state.planDate; });
        if (hit) s.dayIndex = Number(hit.index);
        else if (s.loaded.plan_start_date) s.dayIndex = 0;
      });
      markDirty('计划日期已变化，尚未保存或确认');
      renderTrainGrid();
      renderBacklog();
      renderVersion();
    };
    $('opsAddTrain').onclick = addSlot;
    $('opsSave').onclick = guardAction(saveDraft);
    $('opsPreview').onclick = previewPlan;
    $('opsConfirm').onclick = guardAction(confirmPlan);
    $('opsCard').onclick = renderTeamCard;
    $('opsPreviewBottom').onclick = previewPlan;
    $('opsConfirmBottom').onclick = guardAction(confirmPlan);
    $('opsCardBottom').onclick = renderTeamCard;
    $('opsCardPrint').onclick = function () { if (currentCard()) window.print(); else WB.toast('请先生成或预览班组计划卡。', 'warn'); };
    $('opsCardCopy').onclick = $('opsCardExport').onclick = exportCard;
    $('opsRestore').onclick = guardAction(function () { const name = $('opsDraftSelect').value; if (!name) return WB.toast('请先选择要恢复的草稿。', 'warn'); return restoreDraft(name); });
    $('opsRenameDraft').onclick = renameDraft;
    $('opsDeleteDraft').onclick = deleteDraft;
    $('opsDraftSelect').onchange = syncDraftButtons;
    $('opsRefreshMeta').onclick = function () { loadMeta(true); };
    $('opsBuild').onclick = guardAction(buildSnapshot);
    $('opsTrainGrid').addEventListener('click', onGridClick);
    $('opsTrainGrid').addEventListener('change', onGridChange);
    $('opsTrainGrid').addEventListener('input', onGridInput);
    $('opsBacklog').addEventListener('click', onBacklogClick);
    $('opsBacklog').addEventListener('change', onBacklogChange);
    $('opsBacklog').addEventListener('submit', onBacklogSubmit);
    $('opsBacklogTrain').onchange = function () { state.backlogTrain = this.value; state.backlogPage = 0; state.backlogReviewPage = 0; renderBacklog(); };
    $('opsBacklogAlertFilter').onchange = function () { state.backlogAlertFilter = this.value || 'all'; state.backlogPage = 0; renderBacklog(); };
    $('opsBacklogSearch').oninput = function () { state.backlogSearch = this.value; state.backlogPage = 0; state.backlogReviewPage = 0; renderBacklog(); };
    $('opsBacklogPageSize').onchange = function () { state.backlogPageSize = Number(this.value) || 0; state.backlogPage = 0; renderBacklog(); };
    $('opsDraftName').oninput = function () { markDirty('草稿名称尚未保存'); };
    syncDraftButtons();
    clearDirty();
    renderTrainGrid();
    renderBacklog();
  }
  function renderTrainGrid() {
    const grid = $('opsTrainGrid');
    if (!grid) return;
    grid.innerHTML = state.slots.map(renderSlot).join('');
    const count = $('opsTrainCount');
    if (count) count.textContent = '已载入 ' + state.slots.filter(function (s) { return s.loaded; }).length + ' 列';
  }
  function renderSlot(slot) {
    const loaded = slot.loaded;
    const selectedCount = Object.keys(slot.selections).length;
    return '<article class="ops-train-card" data-slot="' + esc(slot.id) + '">' +
      '<div class="ops-train-head"><span class="ops-slot-badge">' + esc(slot.id) + '</span>' +
      '<label class="ops-meta">车号 <input class="wb-input" data-role="train" value="' + esc(slot.trainId) + '" inputmode="numeric" maxlength="3" placeholder="如 06"></label>' +
      (state.slots.length > 1 ? '<button type="button" class="wb-btn wb-btn-sm ops-remove" data-act="remove">移除</button>' : '') + '</div>' +
      '<div class="ops-source-row"><label>资料来源<select class="wb-select" data-role="source">' + sourceOptions(slot) + '</select></label>' +
      '<button type="button" class="wb-btn wb-btn-sm' + (loaded ? '' : ' wb-btn-primary') + '" data-act="load">' + (loaded ? '重新载入目录' : '载入工序目录') + '</button></div>' +
      '<div class="ops-note' + (slot.noteKind === 'ok' ? ' is-ok' : slot.noteKind === 'warn' ? ' is-warn' : '') + '">' + esc(slot.note || (production() ? '选择已启用资料后载入工序目录。' : '选择资料来源，或直接载入内置演示。')) + '</div>' +
      (loaded ? renderLoadedSlot(slot, selectedCount) : '') + '</article>';
  }
  function availableCarsFor(p) {
    const raw = Array.isArray(p && p.available_cars) ? p.available_cars : (Array.isArray(p && p.remaining_cars) ? p.remaining_cars : []);
    return [...new Set(raw.map(Number).filter(function (n) { return n >= 1 && n <= 6; }))].sort(function (a, b) { return a - b; });
  }
  function daySliceForProcess(p, dayIndex) {
    if (!p || p.source === 'bom') return null;
    const targetDay = Number(dayIndex);
    if (!targetDay) return null;
    const schedule = Array.isArray(p.schedule) ? p.schedule : [];
    if (!schedule.length) return null;
    for (let i = 0; i < schedule.length; i += 1) {
      const sc = schedule[i] || {};
      const slices = Array.isArray(sc.daily_slices) && sc.daily_slices.length ? sc.daily_slices : null;
      if (slices) {
        const hit = slices.find(function (sl) { return Number(sl.day_index) === targetDay; });
        if (hit) {
          return {
            cars: Array.isArray(sc.cars) ? sc.cars.map(Number).filter(function (n) { return n >= 1 && n <= 6; }) : [],
            start_hour: Number(hit.start_hour || sc.start_hour || 1),
            end_hour: Number(hit.end_hour || sc.end_hour || 4),
          };
        }
      } else {
        const start = Number(sc.day_index || 0);
        const end = Number(sc.end_day_index || start);
        if (start > 0 && targetDay >= start && targetDay <= end) {
          return {
            cars: Array.isArray(sc.cars) ? sc.cars.map(Number).filter(function (n) { return n >= 1 && n <= 6; }) : [],
            start_hour: Number(sc.start_hour || 1),
            end_hour: Number(sc.end_hour || 4),
          };
        }
      }
    }
    return null;
  }
  function isCatalogSelectable(slot, p) {
    return Boolean(slot.selections[p.process_id] || defaultPickForProcess(slot, p).cars.length);
  }
  function defaultPickForProcess(slot, p) {
    const slice = daySliceForProcess(p, slot.dayIndex);
    const available = availableCarsFor(p);
    const cars = slice && slice.cars.length ? slice.cars.filter(function (car) { return available.includes(car); }) : available;
    const startHour = Math.min(8, Math.max(1, Number((slice && slice.start_hour) || 1)));
    const endHour = Math.min(8, Math.max(startHour, Number((slice && slice.end_hour) || 4)));
    return { process_id: p.process_id, cars: cars.slice().sort(function (a, b) { return a - b; }), start_hour: startHour, end_hour: endHour, delivery_name: '', origin: 'daily' };
  }
  function resolveInitialDayIndex(loaded, planDate) {
    const days = Array.isArray(loaded && loaded.days) ? loaded.days : [];
    if (!days.length) return 1;
    if (planDate) {
      const exact = days.find(function (d) { return d.date_iso && d.date_iso === planDate; });
      if (exact) return Number(exact.index) || 1;
      if (loaded.plan_start_date) return 0;
    }
    const catalog = Array.isArray(loaded && loaded.catalog) ? loaded.catalog : [];
    const firstWithSelectable = days.find(function (d) {
      return catalog.some(function (p) { return Boolean(daySliceForProcess(p, d.index)) && defaultPickForProcess({ dayIndex: d.index }, p).cars.length > 0; });
    });
    if (firstWithSelectable) return Number(firstWithSelectable.index) || 1;
    return Number(days[0].index) || 1;
  }
  function selectedCarsForTask(task) {
    const picked = new Set();
    const train = trainNo(task && task.train_id);
    if (!train) return picked;
    state.slots.forEach(function (slot) {
      if (!slot.loaded || trainNo(slot.trainId) !== train) return;
      const byId = Object.fromEntries((slot.loaded.catalog || []).map(function (p) { return [p.process_id, p]; }));
      Object.keys(slot.selections || {}).forEach(function (pid) {
        const pick = slot.selections[pid];
        const cat = byId[pid];
        const sameTask = cat && cat.task_id && task.task_id && String(cat.task_id) === String(task.task_id);
        const samePid = task.process_id && String(pid) === String(task.process_id) && (!slot.batchId || !task.batch_id || String(slot.batchId) === String(task.batch_id));
        if (sameTask || samePid) {
          (pick.cars || []).forEach(function (c) { picked.add(Number(c)); });
        }
      });
    });
    return picked;
  }
  function backlogAvailableCars(task) {
    const base = availableCarsFor(task);
    if (!base.length) return [];
    const chosen = selectedCarsForTask(task);
    return base.filter(function (c) { return !chosen.has(c); });
  }
  function catalogAnalysis(slot) {
    const catalog = (slot.loaded && slot.loaded.catalog) || [];
    const search = String(slot.search || '').trim().toLowerCase();
    const pickFilter = slot.pickFilter || 'all';
    const dayAll = catalog.filter(function (p) { return Boolean(daySliceForProcess(p, slot.dayIndex)); });
    const dayIdSet = new Set(dayAll.map(function (p) { return p.process_id; }));
    const dayOnlySelectable = dayAll.filter(function (p) { return isCatalogSelectable(slot, p); });
    const dayHidden = dayAll.filter(function (p) { return !isCatalogSelectable(slot, p); });
    const backlogAdded = catalog.filter(function (p) { return !dayIdSet.has(p.process_id) && Boolean(slot.selections[p.process_id]); });
    const daySelectable = dayOnlySelectable.concat(backlogAdded);
    const hiddenCount = dayHidden.length;
    const matchesSearch = function (p) {
      if (!search) return true;
      const hay = [p.name, p.region, p.workstation, p.owner, p.tech, p.code, p.category_label].join(' ').toLowerCase();
      return hay.includes(search);
    };
    const selectableRows = daySelectable.filter(function (p) {
      if (pickFilter === 'unpicked' && slot.selections[p.process_id]) return false;
      if (pickFilter === 'picked' && !slot.selections[p.process_id]) return false;
      return matchesSearch(p);
    });
    const hiddenRows = (slot.showHidden && pickFilter !== 'picked') ? dayHidden.filter(matchesSearch) : [];
    const rows = selectableRows.concat(hiddenRows);
    return {
      dayAll: dayAll, daySelectable: daySelectable, backlogAdded: backlogAdded,
      hiddenCount: hiddenCount, selectableRows: selectableRows, hiddenRows: hiddenRows, rows: rows,
    };
  }
  function renderCatalogActionsHtml(slot, info) {
    const selectedCount = Object.keys(slot.selections).length;
    const selectableCount = info.selectableRows.length;
    const allVisibleChecked = selectableCount > 0 && info.selectableRows.every(function (p) { return Boolean(slot.selections[p.process_id]); });
    const pickAllTitle = !selectableCount ? '当前筛选下没有可选当日工序' : (allVisibleChecked ? '当前显示的当日工序已全部勾选' : '全选当前显示的当日工序');
    const invertTitle = !selectableCount ? '当前筛选下没有可选当日工序' : '反选当前显示的当日工序';
    const clearTitle = !selectedCount ? '当前列车尚未勾选工序' : '清空该列车全部已选工序（待办排入项将自动退回待办池）';
    const summaryParts = ['当日可选 ' + info.daySelectable.length + ' 道'];
    if (info.backlogAdded.length > 0) summaryParts.push('含待办排入 ' + info.backlogAdded.length + ' 道');
    if (info.selectableRows.length !== info.daySelectable.length) summaryParts.push('当前筛选 ' + info.selectableRows.length + ' 道');
    const hiddenToggle = info.hiddenCount > 0
      ? '<label class="ops-meta ops-hidden-toggle" title="默认隐藏已完成或已排满工序，勾选后可展开核对（只读不可选）">' +
        '<input type="checkbox" data-role="show-hidden"' + (slot.showHidden ? ' checked' : '') + '> ' +
        (slot.showHidden ? ('已显示 ' + info.hiddenCount + ' 道已完成/不可选') : ('显示已完成/不可选（已隐藏 ' + info.hiddenCount + ' 道）')) + '</label>'
      : '';
    return '<div class="ops-catalog-actions">' +
      '<button type="button" class="wb-btn wb-btn-sm" data-act="pick-all"' + (!selectableCount || allVisibleChecked ? ' disabled' : '') + ' title="' + esc(pickAllTitle) + '">全选当前</button>' +
      '<button type="button" class="wb-btn wb-btn-sm" data-act="pick-invert"' + (!selectableCount ? ' disabled' : '') + ' title="' + esc(invertTitle) + '">反选</button>' +
      '<button type="button" class="wb-btn wb-btn-sm wb-btn-ghost" data-act="clear"' + (!selectedCount ? ' disabled' : '') + ' title="' + esc(clearTitle) + '">清空已选（' + selectedCount + '）</button>' +
      '<span class="ops-meta" role="status">' + esc(summaryParts.join(' · ')) + '</span>' +
      hiddenToggle + '</div>';
  }
  function renderLoadedSlot(slot, selectedCount) {
    const days = Array.isArray(slot.loaded.days) ? slot.loaded.days : [];
    const activeDay = days.find(function (d) { return Number(d.index) === Number(slot.dayIndex); }) || null;
    const dayOptions = (slot.dayIndex === 0 ? '<option selected disabled value="0">当日无计划日块</option>' : '') + days.map(function (d) {
      const label = d.relative_day ? '第' + d.relative_day + '天' : d.label;
      const text = (label || ('计划日块 ' + d.index)) + (d.date_iso ? '（' + d.date_iso + '）' : '');
      return '<option value="' + esc(d.index) + '"' + (Number(slot.dayIndex) === Number(d.index) ? ' selected' : '') + '>' + esc(text) + '</option>';
    }).join('');
    const info = catalogAnalysis(slot);
    const calendarTag = activeDay && activeDay.relative_day
      ? '<span class="wb-badge is-info">通用计划 · 第 1 天 ' + esc(slot.loaded.plan_start_date) + ' · 自然日</span>'
      : (activeDay && !activeDay.date_iso ? '<span class="wb-badge is-warn">缺少日期，请在资料库设置通用计划第 1 天</span>' : '');
    const dateTag = activeDay && activeDay.date_iso
      ? (activeDay.date_iso === state.planDate
          ? '<span class="wb-badge is-ok">匹配计划日期</span>'
          : '<span class="wb-badge">日块日期 ' + esc(activeDay.date_iso) + '</span>')
      : '';
    return '<div class="ops-section"><div class="ops-section-title"><div><strong>' + esc(trainNo(slot.trainId)) + ' 车 · 当日计划工序</strong><small>本车已选 ' + selectedCount + ' 道</small></div>' +
      '<search class="ops-toolbar ops-catalog-filters" aria-label="当日工序筛选">' +
      '<select class="wb-select" data-role="day" aria-label="按计划日块筛选">' + dayOptions + '</select>' +
      '<input class="wb-input ops-search-input" type="search" data-role="search" value="' + esc(slot.search) + '" placeholder="搜索当日工序/区域/负责人" aria-label="搜索当日工序" autocorrect="off" autocapitalize="none" spellcheck="false">' +
      '<select class="wb-select" data-role="pick-filter" aria-label="按勾选状态筛选">' +
      '<option value="all"' + ((slot.pickFilter || 'all') === 'all' ? ' selected' : '') + '>全部可选</option>' +
      '<option value="unpicked"' + (slot.pickFilter === 'unpicked' ? ' selected' : '') + '>仅看未选</option>' +
      '<option value="picked"' + (slot.pickFilter === 'picked' ? ' selected' : '') + '>仅看已选</option>' +
      '</select></search></div>' +
      '<div class="ops-meta"><span class="wb-badge">' + esc(slot.loaded.plan_sheet || '计划表') + '</span><span class="wb-badge is-info">' + esc(slot.loaded.bom_sheet || 'BOM表') + '</span>' +
      (slot.batchLabel ? '<span class="wb-badge is-ok">' + esc(slot.batchLabel) + '</span>' : '') + calendarTag + dateTag + '</div>' +
      '<div id="opsCatAct-' + esc(slot.id) + '" style="margin-top:8px">' + renderCatalogActionsHtml(slot, info) + '</div>' +
      (selectedCount ? '<button type="button" class="wb-btn wb-btn-primary ops-local-confirm" data-act="confirm-near">确认今日安排</button>' : '') +
      '<div id="opsCatBox-' + esc(slot.id) + '" class="wb-table-wrap ops-table-region" tabindex="0" role="region" aria-label="' + esc(trainNo(slot.trainId)) + '车当日计划工序" style="margin-top:8px">' + renderCatalogHtml(slot, info) + '</div></div>' +
      renderAnomalyHtml(slot) + renderSelectedHtml(slot);
  }
  function renderCatalogHtml(slot, precomputed) {
    if (!slot.loaded) return '<div class="wb-empty">请先载入工序目录。</div>';
    const info = precomputed || catalogAnalysis(slot);
    const rows = info.rows;
    if (!rows.length) {
      if (!info.dayAll.length) return '<div class="wb-empty">所选计划日块没有安排计划工序；可切换其他计划日块，或在下方待办池补充排入。</div>';
      if (!info.daySelectable.length) return '<div class="wb-empty">当日计划共 ' + info.dayAll.length + ' 道工序，均已完成或已排满（默认已隐藏，可勾选上方“显示已完成/不可选”查看）；也可切换其他计划日块或在下方待办池选择未完成工序。</div>';
      return '<div class="wb-empty">当前筛选条件下没有匹配的当日工序，可清空搜索词或切回“全部可选”。</div>';
    }
    return '<table class="wb-table ops-catalog-table"><thead><tr><th>选择</th><th>工序 / 来源</th><th>可排车厢</th><th>适用车厢</th><th>作业时段</th><th>负责人 / 技术</th></tr></thead><tbody>' +
      rows.map(function (p) {
        const chosen = slot.selections[p.process_id];
        const available = availableCarsFor(p);
        const scope = Array.isArray(p.scope_cars) ? p.scope_cars.map(Number) : [];
        const readonlyHidden = !isCatalogSelectable(slot, p);
        const slice = daySliceForProcess(p, slot.dayIndex);
        const fromBacklog = Boolean(chosen && (chosen.origin === 'backlog' || !slice));
        const defaultPick = defaultPickForProcess(slot, p);
        const cars = chosen ? chosen.cars : (readonlyHidden ? scope : defaultPick.cars);
        const startH = chosen ? Number(chosen.start_hour) : defaultPick.start_hour;
        const endH = chosen ? Number(chosen.end_hour) : defaultPick.end_hour;
        const rowCls = readonlyHidden ? 'ops-row-muted' : (fromBacklog ? 'ops-row-backlog' : '');
        const statusBadge = readonlyHidden
          ? (' <span class="wb-badge">' + esc(scope.length ? '本日无可排车厢' : '范围待核对') + '</span>')
          : (fromBacklog ? ' <span class="wb-badge is-info">待办排入</span>' : '');
        return '<tr data-process="' + esc(p.process_id) + '"' + (rowCls ? ' class="' + rowCls + '"' : '') + '><td><input type="checkbox" data-role="pick" aria-label="选择工序 ' + esc(p.name || p.process_id) + '" ' + (chosen ? 'checked' : '') + (readonlyHidden ? ' disabled title="当前日块无可排车厢，仅展示核对"' : (fromBacklog ? ' title="取消勾选后将自动退回待办池"' : '')) + '></td>' +
          '<td><div class="ops-proc-name">' + esc(p.name || '未命名工序') + statusBadge + '</div><div class="ops-proc-sub">' + esc(readonlyHidden ? (scope.length ? '当前日块无可排车厢（只读展示）' : '范围待核对（只读展示）') : (fromBacklog ? taskSource(p) + '（取消勾选退回待办）' : (p.category_label || '当日计划'))) + (slice ? ' · 计划 H' + slice.start_hour + '–H' + slice.end_hour : '') + (p.region ? ' · ' + esc(p.region) : '') + '</div></td>' +
          '<td>' + esc(readonlyHidden ? (scope.length ? '当日无可排' : '范围待核对') : (formatCars(fromBacklog ? available : defaultPick.cars))) + '</td>' +
          '<td><div class="ops-car-checks">' + [1, 2, 3, 4, 5, 6].map(function (car) {
            return '<label><input type="checkbox" data-role="car" data-car="' + car + '" ' + (cars.includes(car) ? 'checked' : '') + (chosen && (cars.includes(car) || available.includes(car)) ? '' : ' disabled') + '>' + car + '厢</label>';
          }).join('') + '</div></td>' +
          '<td><div class="ops-time"><select data-role="start" ' + (chosen ? '' : 'disabled') + '>' + HOURS.map(function (h) { return '<option value="' + h + '"' + (startH === h ? ' selected' : '') + '>H' + h + '</option>'; }).join('') + '</select><span>–</span>' +
          '<select data-role="end" ' + (chosen ? '' : 'disabled') + '>' + HOURS.map(function (h) { return '<option value="' + h + '"' + (endH === h ? ' selected' : '') + '>H' + h + '</option>'; }).join('') + '</select></div></td>' +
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
    return '<details class="ops-section ops-anomaly"><summary>工序异常核对（计划与 BOM 差异，另行核对车厢范围） · ' + (unresolved ? unresolved + ' 项待处理' : '已全部处置') + '</summary>' +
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
    if (!ids.length) return '<div class="ops-section"><div class="ops-section-title"><strong>今日已选工序</strong><small>尚未选择</small></div><div class="ops-note">从上方当日计划勾选工序，或在下方待办池多选批量排入。</div></div>';
    const byId = Object.fromEntries((slot.loaded.catalog || []).map(function (p) { return [p.process_id, p]; }));
    return '<div class="ops-section"><div class="ops-section-title"><strong>今日已选工序（当日计划 + 待办池汇总）</strong><small>' + ids.length + ' 道</small></div><ul class="ops-selected-list">' +
      ids.map(function (pid) {
        const pick = slot.selections[pid], p = byId[pid] || { name: pid };
        const originTag = pick.origin === 'backlog' ? '<span class="wb-badge is-info">待办排入</span> ' : '<span class="wb-badge">当日计划</span> ';
        return '<li><span>' + originTag + '<strong>' + esc(p.name) + '</strong> · ' + esc(taskSource(p)) + ' · ' + esc(formatCars(pick.cars)) + ' · H' + esc(pick.start_hour) + '–H' + esc(pick.end_hour) + '</span><button type="button" class="wb-btn wb-btn-sm wb-btn-ghost" data-act="unpick" data-process="' + esc(pid) + '">移出</button></li>';
      }).join('') + '</ul></div>';
  }
  async function onGridClick(event) {
    const card = event.target.closest('[data-slot]');
    const act = event.target.closest('[data-act]');
    if (!card || !act) return;
    const slot = slotById(card.getAttribute('data-slot'));
    if (!slot) return;
    const action = act.getAttribute('data-act');
    if (action === 'load') {
      const ok = await loadSlot(slot, { keepSelections: true });
      if (ok && window.matchMedia('(max-width: 760px)').matches) {
        const target = $('opsCatAct-' + slot.id);
        if (target) target.scrollIntoView({ block: 'start' });
      }
    } else if (action === 'confirm-near') {
      await guardAction(confirmPlan)();
      if (confirmationCurrent()) $('opsBuildSection').scrollIntoView({ block: 'start' });
      else if ($('opsMsg').classList.contains('is-error')) $('opsMsg').scrollIntoView({ block: 'center' });
    } else if (action === 'remove') removeSlot(slot);
    else if (action === 'pick-all') bulkSelectCatalog(slot, 'all');
    else if (action === 'pick-invert') bulkSelectCatalog(slot, 'invert');
    else if (action === 'clear') {
      const hadBacklog = Object.values(slot.selections).some(function (p) { return p && p.origin === 'backlog'; });
      slot.selections = {};
      markDirty();
      renderSlotRefresh(slot);
      renderBacklog();
      if (hadBacklog) WB.toast('已清空已选工序，待办排入项已退回待办池。', 'info');
    }
    else if (action === 'unpick') {
      const pid = act.getAttribute('data-process');
      const prev = slot.selections[pid];
      const cat = ((slot.loaded && slot.loaded.catalog) || []).find(function (x) { return x.process_id === pid; });
      delete slot.selections[pid];
      markDirty();
      renderSlotRefresh(slot);
      renderBacklog();
      if (prev && prev.origin === 'backlog') WB.toast('「' + ((cat && cat.name) || pid) + '」已移出今日安排并退回待办池。', 'info');
    }
    else if (action === 'apply-plan') applyPlanAnomaly(slot, act.closest('tr'));
    else if (action === 'apply-bom') applyBomAnomaly(slot, act.closest('tr'));
  }
  function bulkSelectCatalog(slot, mode) {
    if (!slot || !slot.loaded) return;
    const info = catalogAnalysis(slot);
    if (!info.selectableRows.length) return WB.toast('当前筛选下没有可选当日工序。', 'warn');
    let returnedBacklog = 0;
    info.selectableRows.forEach(function (p) {
      const prev = slot.selections[p.process_id];
      const exists = Boolean(prev);
      if (mode === 'all') {
        if (!exists) slot.selections[p.process_id] = defaultPickForProcess(slot, p);
      } else if (mode === 'invert') {
        if (exists) {
          if (prev.origin === 'backlog') returnedBacklog += 1;
          delete slot.selections[p.process_id];
        } else {
          slot.selections[p.process_id] = defaultPickForProcess(slot, p);
        }
      }
    });
    markDirty();
    renderSlotRefresh(slot);
    renderBacklog();
    if (returnedBacklog > 0) WB.toast(returnedBacklog + ' 道待办排入工序已取消勾选并退回待办池。', 'info');
  }
  async function onGridChange(event) {
    const card = event.target.closest('[data-slot]');
    if (!card) return;
    const slot = slotById(card.getAttribute('data-slot'));
    if (!slot) return;
    const role = event.target.getAttribute('data-role');
    if (role === 'source' || role === 'train') {
      const typed = role === 'train';
      const train = typed ? trainNo(event.target.value) : slot.trainId;
      const binding = typed ? bindingForTrain(train) : bindingBySource(event.target.value);
      const source = binding ? binding.source_id : typed ? (production() ? '' : 'demo') : event.target.value;
      const nextTrain = binding ? trainNo(binding.train_id) : train;
      if (trainNo(slot.trainId) === nextTrain && slot.sourceKey === source) return;
      const count = Object.keys(slot.selections).length;
      if (slot.busy || count) {
        event.target.value = typed ? slot.trainId : slot.sourceKey;
        if (slot.busy) return WB.toast('正在载入目录，请稍后切换。', 'warn');
        const ok = await WB.confirmDialog({
          title: '切换列车或资料来源？',
          message: '将清空 ' + slot.trainId + ' 车当前目录和已选的 ' + count + ' 道工序。切换后请重新载入目录。',
          confirmText: '清空并切换', cancelText: '保留当前选择', danger: true,
        });
        if (!ok || slotById(slot.id) !== slot) return;
      }
      const loaded = Boolean(slot.loaded);
      Object.assign(slot, newSlot(slot.id), {
        sourceKey: source, trainId: nextTrain, batchId: (binding && binding.batch_id) || '',
      });
      if (loaded) {
        note(slot, '车号或资料已切换，请载入新目录。', 'warn');
        renderTrainGrid();
        renderBacklog();
      } else {
        // 手输车号后直接点击载入时，失焦事件不能替换正在点击的按钮。
        card.querySelector('[data-role="train"]').value = nextTrain;
        card.querySelector('[data-role="source"]').innerHTML = sourceOptions(slot);
      }
      setMsg('');
      markDirty();
    } else if (role === 'day') {
      slot.dayIndex = Number(event.target.value) || 1;
      renderSlotRefresh(slot);
    } else if (role === 'pick-filter') {
      slot.pickFilter = event.target.value || 'all';
      renderSlotRefresh(slot);
    } else if (role === 'show-hidden') {
      slot.showHidden = Boolean(event.target.checked);
      renderSlotRefresh(slot);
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
    if (role === 'search') {
      slot.search = event.target.value;
      const info = catalogAnalysis(slot);
      const actBox = $('opsCatAct-' + slot.id);
      if (actBox) actBox.innerHTML = renderCatalogActionsHtml(slot, info);
      const box = $('opsCatBox-' + slot.id);
      if (box) box.innerHTML = renderCatalogHtml(slot, info);
    }
  }
  function markProcess(slot, pid, checked) {
    const p = (slot.loaded.catalog || []).find(function (x) { return x.process_id === pid; });
    if (!p) return;
    const prev = slot.selections[pid];
    if (!checked) delete slot.selections[pid];
    else slot.selections[pid] = defaultPickForProcess(slot, p);
    markDirty(); renderSlotRefresh(slot); renderBacklog();
    if (!checked && prev && prev.origin === 'backlog') {
      WB.toast('「' + (p.name || pid) + '」已取消勾选并退回待办池。', 'info');
    }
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
    if (role === 'car') renderBacklog();
  }
  function renderSlotRefresh(slot) {
    const card = document.querySelector('.ops-train-card[data-slot="' + slot.id + '"]');
    if (card) {
      const box = $('opsCatBox-' + slot.id);
      const left = box && box.scrollLeft;
      const top = box && box.scrollTop;
      card.outerHTML = renderSlot(slot);
      const fresh = $('opsCatBox-' + slot.id);
      if (fresh && box) fresh.scrollTo(left, top);
    }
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
    renderTrainGrid(); renderBacklog(); markDirty();
  }
  async function loadSlot(slot, options) {
    const opts = options || {};
    if (slot.busy || state.busy) return false;
    slot.busy = true;
    let previousRes = null;
    try {
      let train = trainNo(slot.trainId || (opts.keepSelections && slot.loaded ? slot.loaded.train_id : ''));
      if (!production() && !train && slot.sourceKey === 'demo') { train = '06'; slot.trainId = train; }
      if (!validTrain(train)) throw new Error('请填写 1–99 的车号，例如 06。');
      if (state.slots.some(function (s) { return s !== slot && s.loaded && trainNo(s.trainId) === train; })) {
        throw new Error(train + ' 车已载入，请在原列车中操作。');
      }
      let binding = bindingBySource(slot.sourceKey);
      if (!binding && slot.sourceKey !== 'demo') binding = bindingForTrain(train, slot.batchId);
      if (!binding && (production() || slot.sourceKey !== 'demo')) {
        throw new Error('请先在资料库启用该车资料，再选择对应资料载入。');
      }
      if (binding && (trainNo(binding.train_id) !== train || (slot.batchId && slot.batchId !== binding.batch_id))) {
        throw new Error('车号、批次与资料来源不一致，请重新选择资料。');
      }
      const effRes = binding && !opts.inlineAnomaly
        ? clone(binding.reconciliation_resolutions || {}) : clone(slot.resolutions);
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
      if (slotById(slot.id) !== slot) return false;
      note(slot, '正在载入 ' + train + ' 车工序目录…', '');
      renderSlotRefresh(slot);
      const value = await WB.post('delivery/daily/load', request);
      if (slotById(slot.id) !== slot) return false;
      const freshCatalog = new Map((value.catalog || []).map(function (p) { return [p.process_id, p]; }));
      const invalid = [];
      const reloading = opts.keepSelections && slot.loaded;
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
      Object.entries(oldSelections).forEach(function ([pid, pick]) {
        const process = freshCatalog.get(pid);
        const available = availableCarsFor(process);
        // 本计划确认的车厢会从待办可排数中扣除，修订时可保留本版尚未完工的车厢。
        const reserved = (state.confirmed && state.confirmed.reservedCars || {})[value.batch_id + '/' + train + '/' + pid] || [];
        const cars = pick.cars.filter(function (car) {
          return available.includes(car) || (reserved.includes(car) && process && (process.remaining_cars || []).includes(car));
        });
        if (cars.length !== pick.cars.length) {
          invalid.push((process && process.name || pid) + ' ' + formatCars(pick.cars.filter(function (c) { return !cars.includes(c); })));
        }
        if (cars.length) slot.selections[pid] = Object.assign({}, pick, { cars: cars });
      });
      previousRes = slot.resolutions;
      slot.resolutions = Object.assign({ plan_unmapped: {}, bom_unscheduled: {} }, clone(value.reconciliation_resolutions || previousRes || {}));
      slot.resolutions.plan_unmapped = slot.resolutions.plan_unmapped || {};
      slot.resolutions.bom_unscheduled = slot.resolutions.bom_unscheduled || {};
      slot.batchId = value.batch_id || (binding && binding.batch_id) || '';
      slot.batchLabel = value.batch_label || (binding && binding.batch_label) || '';
      if (!reloading || !(value.days || []).some(function (day) { return Number(day.index) === Number(slot.dayIndex); })) {
        slot.dayIndex = resolveInitialDayIndex(value, state.planDate);
      }
      const loadedInfo = catalogAnalysis(slot);
      const unresolved = Number((value.reconciliation || {}).unresolved_alert_count || 0);
      const kept = reloading ? '，已保留 ' + Object.keys(slot.selections).length + ' 道已选工序及其时段' : '';
      const changed = invalid.length ? '。已移除失效项，请复核：' + invalid.join('、') : '';
      note(slot, '已载入 ' + (value.plan_sheet || '计划') + ' → ' + (value.bom_sheet || 'BOM') + '，当前日块可选 ' + loadedInfo.daySelectable.length + ' 道' + kept + (unresolved ? '，' + unresolved + ' 项计划与 BOM 差异待核对' : '') + changed + '。', unresolved || invalid.length ? 'warn' : 'ok');
      resetOutputs();
      markDirty();
      renderTrainGrid();
      loadBacklog();
      return true;
    } catch (err) {
      if (slotById(slot.id) !== slot) return false;
      if (previousRes) slot.resolutions = previousRes;
      note(slot, '载入失败：' + (err && err.message ? err.message : '请检查资料来源或启用批次。'), 'warn');
      setMsg('载入 ' + slot.id + ' 失败：' + (err && err.message ? err.message : '请检查资料来源。'), 'error');
      renderSlotRefresh(slot);
      return false;
    } finally {
      slot.busy = false;
      if (slotById(slot.id) === slot) renderVersion();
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
  function reservedCars() {
    const reserved = {};
    state.slots.forEach(function (s) {
      if (!s.loaded) return;
      Object.values(s.selections).forEach(function (p) {
        reserved[s.loaded.batch_id + '/' + s.trainId + '/' + p.process_id] = p.cars.slice();
      });
    });
    return reserved;
  }
  function sourceProblem() {
    for (const s of state.slots) {
      if (s.busy) return '目录正在载入，请稍候。';
      if (!s.loaded) continue;
      const src = s.loaded;
      const demo = src.source_mode === 'builtin_demo';
      if (demo && production()) return '正式生产环境请重新选择已启用的列车资料。';
      if (trainNo(s.trainId) !== trainNo(src.train_id) || s.batchId !== (src.batch_id || '') ||
          (demo ? s.sourceKey !== 'demo' : s.sourceKey !== src.source_id || !bindingBySource(src.source_id))) {
        return s.trainId + ' 车资料已变化，请重新载入目录。';
      }
    }
    return '';
  }
  function collectState() {
    const problem = sourceProblem();
    if (problem) throw new Error(problem);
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
          batch_id: s.batchId || src.batch_id || '', maintenance_day: Number(s.dayIndex) || null,
          selections: Object.values(s.selections).map(function (p) {
            return { process_id: p.process_id, cars: p.cars.slice().sort(function (a, b) { return a - b; }), start_hour: Number(p.start_hour), end_hour: Number(p.end_hour), delivery_name: String(p.delivery_name || ''), origin: p.origin === 'backlog' ? 'backlog' : 'daily' };
          }),
          reconciliation_resolutions: clone(s.resolutions),
          source: { source_mode: src.source_mode, plan_start_date: src.plan_start_date, rebase_plan: src.rebase_plan, plan_path: src.plan_path, bom_path: src.bom_path, plan_sheet: src.plan_sheet, bom_sheet: src.bom_sheet,
            batch_id: s.batchId || src.batch_id || '', batch_label: s.batchLabel || src.batch_label || '', bom_confirmed: src.bom_confirmed, sources: src.sources },
        };
      }),
    };
    if (state.confirmed && state.confirmed.plan_id) data.confirmed_plan_id = state.confirmed.plan_id;
    if (state.parameterId) data.parameter_version_id = state.parameterId;
    return data;
  }
  function validateSelections() {
    if (!$('opsPlanDate').value) return '请选择计划日期。';
    const source = sourceProblem();
    if (source) return source;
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
      const key = outputKey();
      const res = await WB.post('delivery/daily/preview', collectState());
      if (key !== outputKey()) return setMsg('安排已变化，请重新预览。', 'warn');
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
      const generation = state.generation;
      const planData = collectState();
      const name = ($('opsDraftName').value || '').trim() || ('今日排产_' + planData.plan_date);
      await refreshDrafts();
      const existing = state.drafts.find(function (d) { return d.draft_name === name; });
      if (existing && existing.plan_date !== planData.plan_date) {
        const ok = await WB.confirmDialog({
          title: '覆盖不同日期的排产草稿？',
          message: '「' + name + '」原计划日期为 ' + (existing.plan_date || '未知') + '，本次为 ' + planData.plan_date + '。若需保留原草稿，请返回修改草稿名称。',
          confirmText: '覆盖原草稿', cancelText: '返回改名', danger: true,
        });
        if (!ok) return;
      }
      if (generation !== state.generation) return;
      setMsg('正在保存排产草稿…', 'info');
      const res = await WB.post('delivery/daily/save', { draft_name: name, state: Object.assign({}, planData, { draft_kind: 'daily_multi_train_v1', confirmed_plan: state.confirmed || null }) });
      if (generation !== state.generation) return;
      $('opsDraftName').value = res.draft_name || name;
      clearDirty();
      setMsg('排产草稿已保存：' + (res.draft_name || name) + '。保存草稿不等于确认安排。', 'ok');
      await refreshDrafts();
    } catch (err) { setMsg('保存草稿失败：' + (err && err.message ? err.message : '请补全必填信息。'), 'error'); }
  }
  async function restoreDraft(name) {
    if (!name) return;
    try {
      const generation = state.generation;
      if (WB.isDirty('daily-ops') && !await WB.confirmDialog({
        title: '恢复已保存的排产草稿？', message: '恢复「' + name + '」将替换本页尚未保存的排产修改。',
        confirmText: '放弃修改并恢复', cancelText: '保留当前修改', danger: true,
      })) return;
      setMsg('正在恢复排产草稿…', 'info');
      const res = await WB.post('delivery/daily/restore', { draft_name: name });
      if (generation !== state.generation) return;
      if (production() && (res.loaded || []).some(function (s) { return s.source_mode === 'builtin_demo'; })) {
        throw new Error('正式生产环境不可恢复演示资料。');
      }
      const draft = res.state || {};
      const loadedBySlot = {};
      (res.loaded || []).forEach(function (item) { loadedBySlot[item.slot] = item; });
      const restored = (draft.trains || []).slice(0, 12).map(function (t, index) {
        const slot = newSlot(t.slot || ('T' + (index + 1)));
        const loaded = loadedBySlot[t.slot];
        if (!loaded) return null;
        slot.loaded = loaded; slot.trainId = trainNo(t.train_id || loaded.train_id); slot.sourceKey = loaded.source_mode === 'builtin_demo' ? 'demo' : loaded.source_id;
        slot.batchId = t.batch_id || loaded.batch_id || ''; slot.batchLabel = (t.source || {}).batch_label || loaded.batch_label || '';
        slot.resolutions = Object.assign({ plan_unmapped: {}, bom_unscheduled: {} }, clone(loaded.reconciliation_resolutions || t.reconciliation_resolutions || {}));
        slot.dayIndex = Number(t.maintenance_day) || resolveInitialDayIndex(loaded, draft.plan_date);
        (t.selections || []).forEach(function (pick) { slot.selections[pick.process_id] = Object.assign({}, pick); });
        note(slot, '已从草稿恢复：' + (loaded.plan_sheet || '计划') + ' → ' + (loaded.bom_sheet || 'BOM') + '。', 'ok');
        return slot;
      }).filter(Boolean);
      if (!restored.length || restored.length !== draft.trains.length) throw new Error('草稿中缺少部分列车资料，请重新核对。');
      state.slots = restored;
      state.backlogPicked.clear();
      resetOutputs();
      $('opsPlanDate').value = draft.plan_date || state.planDate;
      state.planDate = draft.plan_date || state.planDate;
      $('opsDraftName').value = res.draft_name || name;
      state.confirmed = draft.confirmed_plan && draft.confirmed_plan.plan_id ? Object.assign({}, draft.confirmed_plan, { signature: '' }) : null;
      if (state.confirmed && res.confirmation_current === true) {
        state.confirmed.signature = signature();
        state.confirmed.reservedCars = reservedCars();
      }
      state.parameterId = draft.parameter_version_id || '';
      renderTrainGrid(); renderBacklog(); renderParameterOptions(); renderVersion(); clearDirty();
      setMsg('已恢复草稿「' + (res.draft_name || name) + '」。' +
        (confirmationCurrent() ? '已与确认版本核对一致，可生成快照。' : '请核对安排，生成快照前需确认当前版本。'), 'ok');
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
    const generation = state.generation;
    const ok = await WB.confirmDialog({ title: redo ? '重新确认今日安排？' : '确认今日安排？', message: '计划日期 ' + planData.plan_date + '，' + planData.trains.length + ' 列在修列车，共 ' + total + ' 道工序。\n确认后生成新的 Rev 版本，并允许登记实绩与生成配送快照。', confirmText: redo ? '重新确认新版本' : '确认安排' });
    if (!ok) return;
    try {
      setMsg('正在确认今日安排…', 'info');
      const body = { request_id: WB.uuid(), state: planData };
      if (redo) { body.plan_id = state.confirmed.plan_id; body.base_revision = state.confirmed.revision; }
      const res = await WB.post('delivery/daily/confirm', body);
      if (generation !== state.generation) return;
      state.confirmed = Object.assign({}, res, { signature: signature(), reservedCars: reservedCars() });
      clearDirty(); renderVersion();
      setMsg('今日安排已确认：Rev ' + (res.revision || 1) + '。可登记实绩、生成班组计划卡或生成运输求解快照。', 'ok');
      await loadBacklog();
      WB.emit('plan-confirmed', res);
    } catch (err) {
      if (err.code === 'REVISION_CONFLICT' && state.confirmed) {
        retirePlan(state.confirmed.plan_id, '其他窗口已更新计划版本，请核对最新计划。');
        await loadBacklog();
        return;
      }
      setMsg('确认失败：' + (err && err.message ? err.message : '请核对工序与资料版本。'), 'error');
    }
  }
  async function renderTeamCard() {
    const problem = validateSelections();
    if (problem) return WB.toast(problem, 'warn');
    const key = outputKey();
    const generation = state.generation;
    const confirmed = confirmationCurrent() ? state.confirmed : null;
    const date = $('opsPlanDate').value;
    const buttons = [$('opsCard'), $('opsCardBottom')];
    buttons.forEach(function (btn) { btn.disabled = true; });
    try {
      const data = confirmed
        ? await WB.post('completion/detail', { plan_id: confirmed.plan_id })
        : await WB.post('delivery/daily/preview', collectState());
      if (generation !== state.generation || key !== outputKey()) return WB.toast('安排已变化，请重新生成计划卡。', 'warn');
      if (confirmed && (data.plan.plan_id !== confirmed.plan_id || data.plan.revision !== confirmed.revision ||
          data.plan.plan_date !== date || data.plan.status !== 'confirmed' || data.plan.archived)) {
        retirePlan(confirmed.plan_id, '计划版本已变化，请核对最新安排后重新生成计划卡。');
        return;
      }
      const trains = state.slots.filter(function (s) { return s.loaded && Object.keys(s.selections).length; }).map(function (slot) {
        const byId = Object.fromEntries(slot.loaded.catalog.map(function (p) { return [p.process_id, p]; }));
        const picks = Object.values(slot.selections).sort(function (a, b) { return a.start_hour - b.start_hour; }).map(function (pick) {
          const p = byId[pick.process_id] || {};
          return ['H' + pick.start_hour + '–H' + pick.end_hour, p.name || pick.process_id, formatCars(pick.cars), p.owner || '未填', p.tech || '未填'];
        });
        return { id: trainNo(slot.trainId), label: slot.batchLabel || slot.loaded.plan_sheet || '当前检修批次', picks: picks };
      });
      renderVersion();
      $('opsCardPreview').innerHTML = WB.teamCard.render(trains, date, confirmed, data);
      syncOutputSummary();
      $('opsOutputSection').scrollIntoView({ behavior: 'smooth', block: 'start' });
    } catch (err) {
      if (generation !== state.generation || key !== outputKey()) return;
      if (confirmed && err.code === 'PLAN_NOT_FOUND') return retirePlan(confirmed.plan_id, '原计划已删除。');
      WB.toast('计划卡生成失败，请核对当前安排。' + err.message, 'warn');
    } finally {
      buttons.forEach(function (btn) { btn.disabled = false; });
    }
  }
  async function exportCard(event) {
    const card = currentCard();
    if (!card) return WB.toast('请先预览班组计划卡。', 'warn');
    const filename = '班组计划卡_' + $('opsPlanDate').value;
    const button = event.currentTarget;
    if (button.id === 'opsCardExport') return WB.teamCard.exportHtml(card, filename);
    button.disabled = true;
    try {
      await WB.teamCard.copyImage(card, filename, function () { return currentCard() === card; });
    } finally {
      button.disabled = false;
    }
  }
  async function buildSnapshot() {
    if (!confirmationCurrent()) return WB.toast('请先确认当前今日安排，再生成运输求解快照。', 'warn');
    try {
      setMsg('正在生成运输求解快照…', 'info');
      const generation = state.generation;
      const key = outputKey();
      const body = { confirmed_plan_id: state.confirmed.plan_id,
        confirmed_plan_revision: state.confirmed.revision, parameter_version_id: state.parameterId };
      const template = state.parameters.find(function (p) { return p.id === state.parameterId; });
      if (state.parameterId && !template) throw new Error('原参数模板已失效，请重新选择。');
      const res = await WB.post('delivery/daily/build-confirmed', body);
      if (generation !== state.generation || outputKey() !== key || state.parameterId !== body.parameter_version_id) return;
      state.lastBuild = res;
      const box = $('opsBuildResult');
      box.hidden = false;
      if (res.ready) {
        if (state.baseline) state.baseline.parameterId = state.parameterId;
        setMsg('求解快照已生成，共 ' + res.task_count + ' 条运输任务。可前往运输求解。', 'ok');
        box.className = 'wb-alert is-ok';
        box.innerHTML = '<strong>求解快照已生成。</strong> 快照编号 ' + esc(res.snapshot_id || '') + '，共 ' + esc(res.task_count) + ' 条运输任务。' +
          '<div style="margin-top:8px"><button type="button" class="wb-btn wb-btn-sm wb-btn-primary" id="opsOpenSnapshot">一键前往运输求解</button></div>';
        $('opsOpenSnapshot').onclick = function () { WB.navigate('transport-dispatch', { case_id: 'delivery:' + res.snapshot_id, snapshot_id: res.snapshot_id }); };
      } else {
        setMsg(res.blocked ? '未生成快照，请核对生成结果中的待补齐项。' : (res.message || '没有需要新生成的配送任务。'), 'warn');
        box.className = 'wb-alert is-warn';
        const gaps = (res.blocking_gaps || []).map(function (g) { return '<li>' + esc(g.message || g.code || '待补齐项') + '</li>'; }).join('');
        box.innerHTML = '<strong>' + esc(res.blocked ? '生成被拦截，请先补齐以下信息：' : (res.message || '没有需要新生成的配送任务。')) + '</strong>' + (gaps ? '<ul>' + gaps + '</ul>' : '');
      }
    } catch (err) {
      const box = $('opsBuildResult'); box.hidden = false; box.className = 'wb-alert is-error';
      box.textContent = '生成求解快照失败：' + (err && err.message ? err.message : '请核对参数模板与确认版本。');
      setMsg(box.textContent, 'error');
    }
  }
  function daysBetweenIso(earlierIso, laterIso) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(String(earlierIso || '')) || !/^\d{4}-\d{2}-\d{2}$/.test(String(laterIso || ''))) return 0;
    const diff = Math.round((Date.parse(laterIso + 'T00:00:00Z') - Date.parse(earlierIso + 'T00:00:00Z')) / 86400000);
    return diff > 0 ? diff : 0;
  }
  function backlogAlertInfo(task) {
    const refDate = ($('opsPlanDate') && $('opsPlanDate').value) || state.planDate || todayIso();
    const blockedCars = Array.isArray(task.blocked_cars) ? task.blocked_cars.map(Number) : [];
    const inProgCars = Array.isArray(task.in_progress_cars) ? task.in_progress_cars.map(Number) : [];
    const notStartedCars = Array.isArray(task.not_started_cars) ? task.not_started_cars.map(Number) : [];
    const returnedCars = Array.isArray(task.returned_cars) ? task.returned_cars.map(Number) : [];
    const plannedEnd = task.planned_end_date || '';
    const refPlanDate = plannedEnd || (!task.missing_plan_end && returnedCars.length ? (task.latest_plan_date || '') : '');
    const planLabel = task.planned_end_day ? '通用计划第 ' + task.planned_end_day + ' 天' : (plannedEnd ? '原计划' : '上次排产');
    const overdueDays = refPlanDate ? daysBetweenIso(refPlanDate, refDate) : 0;
    const isBlocked = blockedCars.length > 0 || task.status === 'blocked';
    const hasReturned = returnedCars.length > 0;
    const isOverdue = overdueDays > 0;
    const isUrgent = isBlocked || isOverdue || hasReturned;
    const priority = isBlocked ? 0 : (isOverdue && hasReturned ? 1 : (hasReturned ? 2 : (isOverdue ? 3 : 4)));
    const badges = [];
    if (isBlocked) badges.push({ cls: 'is-danger', text: '受阻未完成', title: '受阻车厢：' + (blockedCars.length ? blockedCars.join('/') + '厢' : '待核对') });
    if (inProgCars.length) badges.push({ cls: 'is-warn', text: '进行中未完', title: '进行中未完车厢：' + inProgCars.join('/') + '厢' });
    if (notStartedCars.length) badges.push({ cls: 'is-warn', text: '未开始退回', title: '退回待办车厢：' + notStartedCars.join('/') + '厢' });
    if (isOverdue) badges.push({ cls: overdueDays >= 3 ? 'is-danger' : 'is-warn', text: '滞后 ' + overdueDays + ' 天', title: planLabel + ' ' + refPlanDate + '（早于当前排产日期 ' + refDate + '）' });
    const notes = [];
    if (blockedCars.length) notes.push('受阻 ' + blockedCars.join('/') + '厢');
    if (inProgCars.length) notes.push('进行中 ' + inProgCars.join('/') + '厢');
    if (notStartedCars.length) notes.push('未开始退回 ' + notStartedCars.join('/') + '厢');
    if (isOverdue && refPlanDate) notes.push(planLabel + ' ' + refPlanDate);
    const rawReason = String(task.latest_review_reason || '').replace(/\s+/g, ' ').trim();
    if (rawReason) notes.push('原因：' + (rawReason.length > 36 ? rawReason.slice(0, 36) + '…' : rawReason));
    return {
      isBlocked: isBlocked, isOverdue: isOverdue, hasReturned: hasReturned, isUrgent: isUrgent,
      overdueDays: overdueDays, priority: priority, badges: badges,
      noteText: notes.join(' · '), fullReason: rawReason,
      rowClass: isBlocked ? 'ops-row-blocked' : (isOverdue || hasReturned ? 'ops-row-overdue' : ''),
    };
  }
  function matchesBacklogFilter(t) {
    if (state.backlogTrain && t.train_id !== state.backlogTrain) return false;
    const q = String(state.backlogSearch || '').trim().toLowerCase();
    if (!q) return true;
    const cat = t.catalog || {};
    const hay = [t.name, t.train_id, t.batch_label, t.process_id, t.latest_review_reason, cat.region, cat.owner, cat.tech].join(' ').toLowerCase();
    return hay.includes(q);
  }
  function backlogTasks() {
    const mode = state.backlogAlertFilter || 'all';
    return state.backlog.filter(function (t) {
      if (backlogAvailableCars(t).length <= 0 || !matchesBacklogFilter(t)) return false;
      if (mode === 'all') return true;
      const alert = backlogAlertInfo(t);
      if (mode === 'urgent') return alert.isUrgent;
      if (mode === 'blocked') return alert.isBlocked;
      if (mode === 'overdue') return alert.isOverdue;
      return true;
    }).sort(function (a, b) {
      const ia = backlogAlertInfo(a), ib = backlogAlertInfo(b);
      if (ia.priority !== ib.priority) return ia.priority - ib.priority;
      if (ia.overdueDays !== ib.overdueDays) return ib.overdueDays - ia.overdueDays;
      return String(a.train_id || '').localeCompare(String(b.train_id || ''), 'zh-CN', { numeric: true });
    });
  }
  function reviewBacklogTasks() {
    return state.backlog.filter(function (t) {
      return t.status === 'needs_review' && availableCarsFor(t).length === 0 && matchesBacklogFilter(t);
    });
  }
  function backlogSlice(rows) {
    const size = Number(state.backlogPageSize) || 0;
    if (!size || size <= 0) {
      state.backlogPage = 0;
      return { pages: 1, pageRows: rows };
    }
    const pages = Math.max(1, Math.ceil(rows.length / size));
    state.backlogPage = Math.max(0, Math.min(state.backlogPage, pages - 1));
    return { pages: pages, pageRows: rows.slice(state.backlogPage * size, state.backlogPage * size + size) };
  }
  function backlogStatusText(status) {
    return BACKLOG_STATUS_LABELS[status] || status || '待排';
  }
  function taskSource(task) {
    const pid = String(task.process_id || '');
    const type = pid.startsWith('bom:') ? 'BOM' : '计划';
    const row = pid.split(':').pop();
    return [type, task.source_sheet, /^\d+$/.test(row) ? '第' + row + '行' : pid].filter(Boolean).join(' · ');
  }
  function renderBacklog() {
    const host = $('opsBacklog');
    if (!host) return;
    const allRawSelectable = state.backlog.filter(function (t) { return availableCarsFor(t).length > 0; });
    const allSelectable = state.backlog.filter(function (t) { return backlogAvailableCars(t).length > 0; });
    const selectableIdSet = new Set(allSelectable.map(function (t) { return t.task_id; }));
    state.backlogPicked.forEach(function (id) { if (!selectableIdSet.has(id)) state.backlogPicked.delete(id); });
    const allReview = state.backlog.filter(function (t) { return t.status === 'needs_review' && availableCarsFor(t).length === 0; });
    const trainPool = allSelectable.length ? allSelectable.concat(allReview) : state.backlog;
    const trains = [...new Set(trainPool.map(function (t) { return t.train_id; }).concat(state.backlogTrain).filter(Boolean))].sort();
    const sel = $('opsBacklogTrain');
    if (sel) {
      const cur = state.backlogTrain;
      sel.innerHTML = '<option value="">全部列车</option>' + trains.map(function (t) { return '<option value="' + esc(t) + '"' + (cur === t ? ' selected' : '') + '>' + esc(t) + ' 车</option>'; }).join('');
    }
    const rows = backlogTasks();
    const reviewRows = reviewBacklogTasks();
    const paged = backlogSlice(rows);
    const pages = paged.pages;
    const pageRows = paged.pageRows;
    const allPageChecked = pageRows.length > 0 && pageRows.every(function (t) { return state.backlogPicked.has(t.task_id); });
    const allFilteredChecked = rows.length > 0 && rows.every(function (t) { return state.backlogPicked.has(t.task_id); });
    const pickedCount = state.backlogPicked.size;
    const count = $('opsBacklogCount');
    const blockedAll = rows.filter(function (t) { return backlogAlertInfo(t).isBlocked; }).length;
    const overdueAll = rows.filter(function (t) { return backlogAlertInfo(t).isOverdue; }).length;
    const returnedAll = rows.filter(function (t) { const a = backlogAlertInfo(t); return a.hasReturned && !a.isBlocked; }).length;
    const alertSummaryParts = [];
    if (blockedAll) alertSummaryParts.push('受阻 ' + blockedAll);
    if (overdueAll) alertSummaryParts.push('滞后 ' + overdueAll);
    if (returnedAll) alertSummaryParts.push('未完退回 ' + returnedAll);
    const undated = rows.filter(function (t) { return t.missing_plan_end; }).length;
    if (undated) alertSummaryParts.push(undated + ' 项缺日期，暂不判滞后');
    if (count) {
      const baseText = rows.length === allSelectable.length
        ? (allSelectable.length + ' 项可排')
        : ('当前筛选 ' + rows.length + ' 项可排（全部 ' + allSelectable.length + ' 项）');
      count.className = 'wb-badge' + (blockedAll ? ' is-danger' : (overdueAll || returnedAll ? ' is-warn' : ''));
      count.textContent = alertSummaryParts.length ? (baseText + ' · ' + alertSummaryParts.join(' · ')) : baseText;
    }
    const sizeLabel = Number(state.backlogPageSize) > 0 ? ('每页 ' + state.backlogPageSize + ' 行') : '全部显示';
    const reviewPages = Math.max(1, Math.ceil(reviewRows.length / 10));
    state.backlogReviewPage = Math.max(0, Math.min(state.backlogReviewPage, reviewPages - 1));
    const reviewSlice = reviewRows.slice(state.backlogReviewPage * 10, state.backlogReviewPage * 10 + 10);
    const reviewHtml = reviewRows.length
      ? '<details class="ops-backlog-review"' + (state.backlogReviewOpen ? ' open' : '') + '>' +
        '<summary>另有 ' + reviewRows.length + ' 项工序尚未设定适用车厢（点击展开核对车厢，保存后自动进入上方可排待办池）</summary>' +
        '<div class="wb-table-wrap ops-table-region" tabindex="0" role="region" aria-label="待核对适用车厢列表" style="margin-top:8px">' +
        '<table class="wb-table ops-backlog-table"><thead><tr><th>列车 / 工序</th><th>状态</th><th>核对适用车厢</th></tr></thead><tbody>' +
        reviewSlice.map(function (task) {
          return '<tr data-task="' + esc(task.task_id) + '">' +
            '<td><strong>' + esc(task.name) + '</strong><div class="ops-proc-sub">' + esc(task.train_id) + ' 车 · ' + esc([task.batch_label, taskSource(task)].filter(Boolean).join(' · ')) + '</div></td>' +
            '<td><span class="wb-badge is-warn">范围待核对</span></td>' +
            '<td><div class="wb-inline-actions">' +
            '<details><summary>设定适用车厢</summary><form data-scope-task="' + esc(task.task_id) + '"><div class="ops-car-checks">' + [1, 2, 3, 4, 5, 6].map(function (c) { return '<label><input type="checkbox" name="car" value="' + c + '" checked>' + c + '厢</label>'; }).join('') + '</div>' +
            '<input class="wb-input" name="reason" placeholder="核对依据（必填）" value="计划核对确认适用车厢"><button type="submit" class="wb-btn wb-btn-sm">保存范围</button></form></details>' +
            '<details class="ops-maintain"><summary>更多</summary><button type="button" class="wb-btn wb-btn-sm" data-act="edit-task" data-task="' + esc(task.task_id) + '">调整信息</button>' +
            '<button type="button" class="wb-btn wb-btn-sm wb-btn-danger" data-act="retire-task" data-task="' + esc(task.task_id) + '">移出待办</button></details></div></td></tr>';
        }).join('') + '</tbody></table></div>' +
        (reviewPages > 1
          ? '<div class="ops-pager"><span>待核对第 ' + (state.backlogReviewPage + 1) + ' / ' + reviewPages + ' 页 · 共 ' + reviewRows.length + ' 项</span><span>' +
            '<button type="button" class="wb-btn wb-btn-sm" data-act="review-prev"' + (state.backlogReviewPage <= 0 ? ' disabled' : '') + '>上一页</button> ' +
            '<button type="button" class="wb-btn wb-btn-sm" data-act="review-next"' + (state.backlogReviewPage >= reviewPages - 1 ? ' disabled' : '') + '>下一页</button></span></div>'
          : '') +
        '</details>'
      : '';
    const emptyText = allSelectable.length
      ? '当前筛选条件下没有可排待办工序，可清空搜索词或切换列车。'
      : (allRawSelectable.length
          ? '所有可排待办工序均已加入上方当日计划；在当日计划中取消勾选后会自动退回此处。'
          : '当前没有可直接排入的未完成待办工序（已完成或不可选工序已自动隐藏）。');
    const picked = allSelectable.filter(function (t) { return state.backlogPicked.has(t.task_id); });
    const onPage = pageRows.filter(function (t) { return state.backlogPicked.has(t.task_id); }).length;
    const inFilter = rows.filter(function (t) { return state.backlogPicked.has(t.task_id); }).length;
    const ledger = pickedCount ? '<details class="ops-picked-tasks"' + (state.picksOpen ? ' open' : '') + '>' +
      '<summary>核对已选 ' + pickedCount + ' 项 · 本页 ' + onPage + ' · 其他页 ' + (inFilter - onPage) +
      ' · 筛选外 ' + (pickedCount - inFilter) + '</summary><ul class="ops-selected-list">' +
      picked.map(function (t) {
        return '<li><span>' + esc(t.train_id + ' 车 · ' + t.name + ' · ' + taskSource(t) + ' · ' + formatCars(backlogAvailableCars(t))) + '</span>' +
          '<button class="wb-btn wb-btn-sm" type="button" data-act="backlog-unpick" data-task="' + esc(t.task_id) + '">取消勾选</button></li>';
      }).join('') + '</ul></details>' : '';
    host.innerHTML =
      '<div class="ops-backlog-date">排入日期 ' + esc(state.planDate || '未选择') + ' · 已选 ' + pickedCount + ' 道 · 待定车厢 ' + allReview.length + ' 道</div>' +
      '<div class="ops-toolbar ops-backlog-actions" style="margin-bottom:8px">' +
      '<button type="button" class="wb-btn wb-btn-sm" data-act="backlog-all-page"' + (!pageRows.length || allPageChecked ? ' disabled' : '') + ' title="' + esc(!pageRows.length ? '当前页没有可排待办工序' : (allPageChecked ? '本页已全部勾选' : '全选本页可排待办工序')) + '">全选本页</button>' +
      '<button type="button" class="wb-btn wb-btn-sm" data-act="backlog-invert-page"' + (!pageRows.length ? ' disabled' : '') + ' title="' + esc(!pageRows.length ? '当前页没有可排待办工序' : '反选本页可排待办工序') + '">反选本页</button>' +
      '<button type="button" class="wb-btn wb-btn-sm" data-act="backlog-all-filtered"' + (!rows.length || allFilteredChecked ? ' disabled' : '') + ' title="' + esc(!rows.length ? '当前筛选没有可排待办工序' : (allFilteredChecked ? '当前筛选结果已全部勾选' : '全选当前筛选的全部可排待办工序')) + '">全选筛选（' + rows.length + '）</button>' +
      '<button type="button" class="wb-btn wb-btn-sm wb-btn-ghost" data-act="backlog-clear"' + (!pickedCount ? ' disabled' : '') + ' title="' + esc(!pickedCount ? '尚未勾选待办工序' : '清空已勾选的待办工序') + '">清空勾选</button>' +
      '<button type="button" class="wb-btn wb-btn-sm wb-btn-primary" data-act="batch"' + (!pickedCount ? ' disabled' : '') + ' title="' + esc(!pickedCount ? '请先勾选至少 1 道可排待办工序' : '将已勾选工序排入上方当日计划；在当日计划取消勾选可退回待办池') + '">批量排入今日安排（' + pickedCount + '）</button>' +
      '<span class="ops-meta" role="status">' + (pickedCount > onPage ? '包含本页外 ' + (pickedCount - onPage) + ' 项，排入前请核对。' : '加入后在当日计划取消勾选即退回待办池。') + '</span></div>' + ledger +
      (pageRows.length
        ? '<div class="wb-table-wrap ops-table-region" tabindex="0" role="region" aria-label="可排待办工序列表"><table class="wb-table ops-backlog-table"><thead><tr><th>选择</th><th>列车 / 工序</th><th>状态</th><th>可排车厢</th><th>范围与维护</th></tr></thead><tbody>' +
          pageRows.map(function (task) {
            const avail = backlogAvailableCars(task);
            const cars = avail.map(String).join('/') + '厢';
            const partialInDraft = avail.length < availableCarsFor(task).length;
            const alert = backlogAlertInfo(task);
            const alertBadges = alert.badges.map(function (b) {
              return '<span class="wb-badge ' + b.cls + '" title="' + esc(b.title || '') + '">' + esc(b.text) + '</span>';
            }).join(' ');
            return '<tr data-task="' + esc(task.task_id) + '"' + (alert.rowClass ? ' class="' + alert.rowClass + '"' : '') + '><td><input type="checkbox" data-role="backlog-pick" aria-label="选择待办工序 ' + esc(task.name || task.task_id) + '" ' + (state.backlogPicked.has(task.task_id) ? 'checked' : '') + '></td>' +
              '<td><strong>' + esc(task.name) + '</strong>' + (partialInDraft ? ' <span class="wb-badge is-info">部分车厢已在今日安排</span>' : '') + '<div class="ops-proc-sub">' + esc(task.train_id) + ' 车 · ' + esc([task.batch_label, taskSource(task)].filter(Boolean).join(' · ')) + '</div>' +
              (alert.noteText ? '<div class="ops-alert-note' + (alert.isBlocked ? ' is-danger' : '') + '" title="' + esc(alert.fullReason || alert.noteText) + '">' + esc(alert.noteText) + '</div>' : '') + '</td>' +
              '<td><div class="ops-status-stack">' + (alertBadges || '<span class="wb-badge">' + esc(backlogStatusText(task.status)) + '</span>') + '</div><div class="ops-proc-sub">剩余可排 ' + avail.length + ' 厢</div></td>' +
              '<td>' + esc(cars) + '</td><td><details class="ops-maintain"><summary>更多</summary><div class="wb-inline-actions">' +
              '<details><summary>修改适用车厢</summary><form data-scope-task="' + esc(task.task_id) + '"><div class="ops-car-checks">' + [1, 2, 3, 4, 5, 6].map(function (c) { return '<label><input type="checkbox" name="car" value="' + c + '"' + ((task.cars || []).includes(c) ? ' checked' : '') + '>' + c + '厢</label>'; }).join('') + '</div>' +
              '<input class="wb-input" name="reason" placeholder="核对依据（必填）" value="计划核对确认适用车厢"><button type="submit" class="wb-btn wb-btn-sm">保存范围</button></form></details>' +
              '<button type="button" class="wb-btn wb-btn-sm" data-act="edit-task" data-task="' + esc(task.task_id) + '">调整信息</button>' +
              '<button type="button" class="wb-btn wb-btn-sm wb-btn-danger" data-act="retire-task" data-task="' + esc(task.task_id) + '">移出待办</button></div></details></td></tr>';
          }).join('') + '</tbody></table></div>'
        : '<div class="wb-empty">' + emptyText + '</div>') +
      '<div class="ops-pager"><span>第 ' + (state.backlogPage + 1) + ' / ' + pages + ' 页 · 共 ' + rows.length + ' 项可排 · ' + sizeLabel + '</span>' +
      (pages > 1
        ? '<span><button type="button" class="wb-btn wb-btn-sm" data-act="prev"' + (state.backlogPage <= 0 ? ' disabled' : '') + '>上一页</button> <button type="button" class="wb-btn wb-btn-sm" data-act="next"' + (state.backlogPage >= pages - 1 ? ' disabled' : '') + '>下一页</button></span>'
        : '<span></span>') + '</div>' +
      reviewHtml;
    const details = host.querySelector('.ops-picked-tasks');
    if (details) details.ontoggle = function () { if (details.isConnected) state.picksOpen = details.open; };
    else state.picksOpen = false;
    const reviewDet = host.querySelector('.ops-backlog-review');
    if (reviewDet) {
      reviewDet.addEventListener('toggle', function () { state.backlogReviewOpen = reviewDet.open; });
    }
  }
  async function resolveSlotForTask(task) {
    const train = trainNo(task.train_id);
    const binding = bindingForTrain(train, task.batch_id);
    let slot = slotForTrain(train);
    if (slot && slot.busy) return null;
    if (slot && slot.loaded) {
      return (!task.batch_id || task.batch_id === slot.batchId) && (!binding || binding.source_id === slot.sourceKey) ? slot : null;
    }
    if (!binding) return null;
    if (!slot) slot = state.slots.find(function (s) { return !s.loaded && !s.trainId && !s.busy; });
    if (!slot) {
      if (state.slots.length >= 12) return null;
      slot = newSlot(nextSlotId());
      state.slots.push(slot);
    }
    slot.sourceKey = binding.source_id;
    slot.trainId = train;
    slot.batchId = binding.batch_id || '';
    if (!(await loadSlot(slot, { keepSelections: true }))) return null;
    return slot;
  }
  async function batchSchedule() {
    const tasks = state.backlog.filter(function (t) { return state.backlogPicked.has(t.task_id) && backlogAvailableCars(t).length > 0; });
    if (!tasks.length) return WB.toast('请先勾选可排待办工序。', 'warn');
    const generation = state.generation;
    const visible = backlogSlice(backlogTasks()).pageRows.filter(function (t) { return state.backlogPicked.has(t.task_id); }).length;
    if (tasks.length > visible && !await WB.confirmDialog({
      title: '将全部已勾选项排入当日计划？',
      message: '共 ' + tasks.length + ' 道工序，其中本页 ' + visible + ' 道，其他页或筛选外 ' + (tasks.length - visible) + ' 道。',
      confirmText: '全部排入', cancelText: '返回核对',
    })) return;
    let added = 0, skipped = 0;
    for (const task of tasks) {
      const slot = await resolveSlotForTask(task);
      if (generation !== state.generation) return;
      if (!slot) { skipped += 1; continue; }
      const hit = (slot.loaded.catalog || []).find(function (p) {
        return (p.task_id && String(p.task_id) === String(task.task_id)) ||
          (task.process_id && String(p.process_id) === String(task.process_id));
      });
      if (!hit) { skipped += 1; continue; }
      const cars = backlogAvailableCars(task);
      if (!cars.length) { skipped += 1; continue; }
      const existing = slot.selections[hit.process_id];
      if (existing) existing.cars = [...new Set(existing.cars.concat(cars))].sort(function (a, b) { return a - b; });
      else slot.selections[hit.process_id] = { process_id: hit.process_id, cars: cars, start_hour: 1, end_hour: 4, delivery_name: '', origin: 'backlog' };
      state.backlogPicked.delete(task.task_id);
      added += 1;
    }
    if (added) markDirty();
    renderTrainGrid(); renderBacklog(); renderVersion();
    WB.toast('已排入 ' + added + ' 道工序' + (skipped ? '，另有 ' + skipped + ' 项请核对目录和车厢。' : '。'), skipped ? 'warn' : 'ok');
    setMsg(added + ' 道待办工序已加入上方当日计划' + (skipped ? '；' + skipped + ' 项因无目录/无可用车厢未排入。' : '（可在当日计划中调整车厢时段，取消勾选即退回待办池）。'), skipped ? 'warn' : 'ok');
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
      WB.toast('适用车厢已保存，工序已进入可排待办池。', 'ok');
    } catch (err) { WB.toast('保存范围失败：' + err.message, 'error'); }
  }
  function onBacklogChange(event) {
    if (event.target.getAttribute('data-role') === 'backlog-pick') {
      const taskId = event.target.closest('tr').getAttribute('data-task');
      if (event.target.checked) state.backlogPicked.add(taskId); else state.backlogPicked.delete(taskId);
      renderBacklog();
    }
  }
  function syncDraftButtons() {
    const hasDraft = Boolean($('opsDraftSelect') && $('opsDraftSelect').value);
    $('opsRestore').disabled = !hasDraft;
    $('opsRestore').title = hasDraft ? '恢复所选排产草稿' : '请先选择已保存草稿';
    $('opsDraftSelect').parentElement.hidden = $('opsRestore').hidden = !state.drafts.length;
    $('opsRenameDraft').hidden = $('opsDeleteDraft').hidden = !hasDraft;
    const renameBtn = $('opsRenameDraft');
    const delBtn = $('opsDeleteDraft');
    if (renameBtn) {
      renameBtn.disabled = !hasDraft;
      renameBtn.title = hasDraft ? '修改所选草稿名称' : '请先在下拉框中选择已保存草稿';
    }
    if (delBtn) {
      delBtn.disabled = !hasDraft;
      delBtn.title = hasDraft ? '删除所选排产草稿' : '请先在下拉框中选择已保存草稿';
    }
  }
  async function renameDraft() {
    const oldName = $('opsDraftSelect') ? $('opsDraftSelect').value : '';
    if (!oldName) return WB.toast('请先选择要改名的草稿。', 'warn');
    const nextName = await WB.promptDialog({
      title: '排产草稿改名',
      message: '修改已保存排产草稿的名称（草稿内容不变）。',
      label: '新草稿名称',
      value: oldName,
      placeholder: '例如：今日排产_06车调整版',
      maxLength: 80,
    });
    if (!nextName || nextName === oldName) return;
    try {
      const res = await WB.post('delivery/daily/rename-draft', { draft_name: oldName, new_name: nextName });
      await refreshDrafts();
      if ($('opsDraftSelect')) $('opsDraftSelect').value = res.draft_name || nextName;
      if ($('opsDraftName') && $('opsDraftName').value === oldName) $('opsDraftName').value = res.draft_name || nextName;
      if (state.baseline && state.baseline.draftName === oldName) state.baseline.draftName = res.draft_name || nextName;
      syncDraftButtons();
      setMsg('草稿已重命名为「' + (res.draft_name || nextName) + '」。', 'ok');
      WB.toast('草稿已重命名', 'ok');
    } catch (err) { setMsg('草稿改名失败：' + err.message, 'error'); WB.toast('草稿改名失败：' + err.message, 'error'); }
  }
  async function deleteDraft() {
    const name = $('opsDraftSelect') ? $('opsDraftSelect').value : '';
    if (!name) return WB.toast('请先选择要删除的草稿。', 'warn');
    const ok = await WB.confirmDialog({
      title: '删除排产草稿？',
      message: '确认删除排产草稿「' + name + '」？\n仅删除草稿文件，不影响已确认的日计划与实绩。',
      confirmText: '确认删除',
      cancelText: '返回保留',
      danger: true,
    });
    if (!ok) return;
    try {
      await WB.post('delivery/daily/delete-draft', { draft_name: name });
      await refreshDrafts();
      setMsg('已删除排产草稿「' + name + '」。', 'ok');
      WB.toast('排产草稿已删除', 'ok');
    } catch (err) { setMsg('删除草稿失败：' + err.message, 'error'); WB.toast('删除草稿失败：' + err.message, 'error'); }
  }
  async function editBacklogTask(taskId) {
    const task = state.backlog.find(function (t) { return String(t.task_id) === String(taskId); });
    if (!task) return;
    const cat = task.catalog || {};
    const values = await WB.promptDialog({
      title: '调整待办工序信息',
      message: '修改工序名称、作业区域或负责人/技术员（原始工作簿文件保持只读不变）。',
      fields: [
        { name: 'name', label: '工序名称', value: task.name || '', required: true, maxLength: 120 },
        { name: 'region', label: '作业区域', value: cat.region || task.region || '', required: false, maxLength: 60 },
        { name: 'owner', label: '负责人', value: cat.owner || task.owner || '', required: false, maxLength: 60 },
        { name: 'tech', label: '负责技术', value: cat.tech || task.tech || '', required: false, maxLength: 60 },
      ],
      confirmText: '保存调整',
    });
    if (!values) return;
    try {
      await WB.post('backlog/update-task', Object.assign({ task_id: taskId }, values));
      await loadBacklog();
      const slot = slotForTrain(trainNo(task.train_id));
      if (slot && slot.loaded) await loadSlot(slot, { keepSelections: true });
      WB.toast('工序信息已更新', 'ok');
    } catch (err) { WB.toast('调整工序信息失败：' + err.message, 'error'); }
  }
  async function retireBacklogTask(taskId) {
    const task = state.backlog.find(function (t) { return String(t.task_id) === String(taskId); });
    if (!task) return;
    const ok = await WB.confirmDialog({
      title: '将该工序移出待办池？',
      message: '即将把「' + task.name + '」（' + task.train_id + '车）移出待办池。\n若该工序已排入当前计划则无法移出；原始工作簿不受影响，重新启用资料版本时可恢复。',
      confirmText: '确认移出',
      cancelText: '返回保留',
      danger: true,
    });
    if (!ok) return;
    try {
      await WB.post('backlog/delete-task', { task_id: taskId, reason: '用户从待办池移出' });
      state.backlogPicked.delete(taskId);
      await loadBacklog();
      WB.toast('已从待办池移出该工序', 'ok');
    } catch (err) { WB.toast('移出待办失败：' + err.message, 'error'); }
  }
  function onBacklogClick(event) {
    const act = event.target.closest('[data-act]');
    if (!act) return;
    const kind = act.getAttribute('data-act');
    if (kind === 'batch') batchSchedule();
    else if (kind === 'backlog-unpick') {
      state.backlogPicked.delete(act.getAttribute('data-task'));
      renderBacklog();
    }
    else if (kind === 'backlog-all-page') {
      const rows = backlogSlice(backlogTasks()).pageRows;
      rows.forEach(function (t) { state.backlogPicked.add(t.task_id); });
      renderBacklog();
    } else if (kind === 'backlog-invert-page') {
      const rows = backlogSlice(backlogTasks()).pageRows;
      rows.forEach(function (t) {
        if (state.backlogPicked.has(t.task_id)) state.backlogPicked.delete(t.task_id);
        else state.backlogPicked.add(t.task_id);
      });
      renderBacklog();
    } else if (kind === 'backlog-all-filtered') {
      backlogTasks().forEach(function (t) { state.backlogPicked.add(t.task_id); });
      renderBacklog();
    } else if (kind === 'backlog-clear') {
      state.backlogPicked.clear();
      renderBacklog();
    } else if (kind === 'prev') { state.backlogPage -= 1; renderBacklog(); }
    else if (kind === 'next') { state.backlogPage += 1; renderBacklog(); }
    else if (kind === 'review-prev') { state.backlogReviewPage -= 1; state.backlogReviewOpen = true; renderBacklog(); }
    else if (kind === 'review-next') { state.backlogReviewPage += 1; state.backlogReviewOpen = true; renderBacklog(); }
    else if (kind === 'edit-task') editBacklogTask(act.getAttribute('data-task'));
    else if (kind === 'retire-task') retireBacklogTask(act.getAttribute('data-task'));
  }
  function onBacklogSubmit(event) {
    if (!event.target.matches('form[data-scope-task]')) return;
    event.preventDefault(); saveScope(event.target);
  }
  async function loadBacklog() {
    const request = ++state.backlogRequest;
    try {
      const res = await WB.post('backlog/list', {});
      if (request !== state.backlogRequest) return;
      state.backlog = Array.isArray(res.tasks) ? res.tasks : [];
      const selectableIds = new Set(state.backlog.filter(function (t) { return backlogAvailableCars(t).length > 0; }).map(function (t) { return t.task_id; }));
      state.backlogPicked.forEach(function (id) { if (!selectableIds.has(id)) state.backlogPicked.delete(id); });
      renderBacklog();
    } catch (err) { if (request !== state.backlogRequest) return; $('opsBacklog').innerHTML = '<div class="wb-alert is-error">待办池读取失败：' + esc(err.message) + '</div>'; }
  }
  function chooseParameter(id) {
    if (id === state.parameterId) return;
    // 求解模板在生成快照时生效，不改变排产确认版本或其他编辑的未保存标记。
    state.parameterId = id;
    state.lastBuild = null;
    $('opsBuildResult').hidden = true;
    $('opsBuildResult').replaceChildren();
    setMsg('');
  }
  function renderParameterOptions() {
    const sel = $('opsParams');
    if (!sel) return;
    sel.innerHTML = '<option value="">默认合成演示参数</option>' + state.parameters.map(function (p) {
      const cfg = p.overlay_params || {};
      const regime = cfg.parameter_regime || cfg.scenario_kind || 'synthetic';
      return '<option value="' + esc(p.id) + '"' + (state.parameterId === p.id ? ' selected' : '') + '>' + esc(p.name || '未命名模板') + ' · ' + esc(WB.regimeLabelZh(regime)) + '</option>';
    }).join('');
    if (state.parameterId && !sel.value) sel.add(new Option('原模板已失效，请重选', state.parameterId, false, true));
    sel.onchange = function () { chooseParameter(this.value); };
  }
  async function refreshDrafts() {
    try {
      const presets = await WB.get('delivery/presets');
      state.drafts = (presets.drafts || []).filter(function (d) { return DRAFT_KINDS.has(d.draft_kind) && d.readable !== false; });
      const sel = $('opsDraftSelect');
      const prev = sel.value;
      sel.innerHTML = '<option value="">选择已保存草稿</option>' + state.drafts.map(function (d) { return '<option value="' + esc(d.draft_name) + '">' + esc(d.draft_name) + ' · ' + esc((d.plan_date || '')) + '</option>'; }).join('');
      if (prev && state.drafts.some(function (d) { return d.draft_name === prev; })) sel.value = prev;
      syncDraftButtons();
    } catch (_) { /* 草稿列表失败不阻塞排产 */ }
  }
  // 已回顾、撤回或被其他窗口改版的计划不可继续修订，也不能把旧选择转成新计划。
  function retirePlan(planId, message) {
    if (!planId) return;
    [state, state.baseline].forEach(function (model) {
      if (!model || !model.confirmed || model.confirmed.plan_id !== planId) return;
      model.confirmed = null;
      model.slots = [newSlot('T1')];
      model.draftName = '今日排产_' + model.planDate;
      if (model !== state) return;
      $('opsDraftName').value = model.draftName;
      state.backlogPicked.clear();
      resetOutputs();
      renderTrainGrid();
      renderVersion();
      WB.setDirty('daily-ops', false);
      setMsg(message + ' 已撤下原安排，未完成工序请从待办池续排。', 'warn');
    });
  }
  async function checkLifecycle() {
    const generation = state.generation;
    const confirmed = state.confirmed;
    const batches = state.slots.concat(state.baseline ? state.baseline.slots : []).some(function (s) { return s.batchId; });
    if (!confirmed && !batches) return;
    const [detail, batchList] = await Promise.allSettled([
      confirmed ? WB.post('completion/detail', { plan_id: confirmed.plan_id }) : null,
      batches ? WB.post('backlog/batches', {}) : null,
    ]);
    if (generation !== state.generation || confirmed !== state.confirmed) return;
    if (confirmed) {
      const plan = detail.value && detail.value.plan;
      if (plan && (plan.status !== 'confirmed' || plan.archived || plan.revision !== confirmed.revision)) {
        retirePlan(confirmed.plan_id, plan.status === 'reviewed' ? '本计划已回顾。' : '原计划已撤回、归档或更新。');
      } else if (detail.reason && detail.reason.code === 'PLAN_NOT_FOUND') {
        retirePlan(confirmed.plan_id, '原计划已删除。');
      }
    }
    const archived = new Set(((batchList.value && batchList.value.batches) || [])
      .filter(function (b) { return b.status === 'archived'; }).map(function (b) { return b.batch_id; }));
    if (!archived.size) return;
    [state, state.baseline].forEach(function (model) {
      if (!model || !model.slots.some(function (s) { return archived.has(s.batchId); })) return;
      const kept = model.slots.filter(function (s) { return !archived.has(s.batchId); });
      model.slots = kept.length ? kept : [newSlot('T1')];
      model.confirmed = null;
      if (model === state) {
        resetOutputs();
        setMsg('已撤下归档车辆的目录和选择，历史记录可在完工归档查看。', 'info');
      }
    });
  }
  async function loadMeta(force) {
    if (state.booted && !force) return;
    const generation = state.generation;
    const results = await Promise.allSettled([WB.post('library/list', {}), WB.post('parameters/list', {}), WB.get('delivery/presets'), checkLifecycle()]);
    if (generation !== state.generation) return;
    if (results[0].status === 'fulfilled') state.library = results[0].value || { files: [], bindings: [] };
    if (results[1].status === 'fulfilled') state.parameters = results[1].value.items || [];
    if (results[2].status === 'fulfilled') {
      state.drafts = ((results[2].value || {}).drafts || []).filter(function (d) { return DRAFT_KINDS.has(d.draft_kind) && d.readable !== false; });
    }
    state.booted = true;
    state.slots.forEach(function (s) {
      if (s.sourceKey && s.sourceKey !== 'demo' && !bindingBySource(s.sourceKey)) {
        const latest = bindingForTrain(trainNo(s.trainId), s.batchId);
        if (s.loaded) {
          note(s, '原资料已变更，请重新载入目录并复核工序。', 'warn');
          if (state.confirmed) state.confirmed.signature = '';
          resetOutputs();
        } else if (latest) {
          s.sourceKey = latest.source_id;
          s.batchId = latest.batch_id || s.batchId;
        }
      }
    });
    renderParameterOptions(); renderTrainGrid(); renderVersion();
    await refreshDrafts();
    if (force || !state.backlog.length) await loadBacklog();
  }
  async function continueFromReview(params) {
    if (!params.train_id) return;
    const slot = await resolveSlotForTask(params);
    if (!slot || !slot.loaded) {
      setMsg(trainNo(params.train_id) + ' 车未匹配到当前批次，请在资料库核对计划与 BOM，并检查列车槽位。', 'warn');
      renderTrainGrid();
      return;
    }
    if (slot.loaded && (params.task_id || params.process_id)) {
      const hit = (slot.loaded.catalog || []).find(function (p) { return (params.task_id && String(p.task_id) === String(params.task_id)) || (params.process_id && String(p.process_id) === String(params.process_id)); });
      if (hit && availableCarsFor(hit).length) {
        if (!slot.selections[hit.process_id]) slot.selections[hit.process_id] = { process_id: hit.process_id, cars: availableCarsFor(hit), start_hour: 1, end_hour: 4, delivery_name: '', origin: 'backlog' };
        markDirty(); renderTrainGrid(); renderBacklog();
        setMsg('已从实绩回顾带回 ' + trainNo(params.train_id) + ' 车「' + (hit.name || '') + '」续排，请核对车厢与时段。', 'ok');
      }
    }
  }
  async function onShow(params) {
    const p = params || {};
    await loadMeta(true);
    if (p.date && /^\d{4}-\d{2}-\d{2}$/.test(p.date) && p.date !== state.planDate) {
      if (!state.confirmed && !WB.isDirty('daily-ops') && !state.slots.some(slot => slot.loaded)) {
        $('opsPlanDate').value = p.date;
        if ($('opsPlanDate').value) {
          state.planDate = p.date;
          $('opsDraftName').value = '今日排产_' + p.date;
          clearDirty();
          renderBacklog();
        } else $('opsPlanDate').value = state.planDate;
      } else {
        setMsg('总览查看日期为 ' + p.date + '。当前排产已载入内容，保留计划日期 ' + state.planDate + '。', 'warn');
      }
    }
    if (p.parameter_version_id) {
      chooseParameter(String(p.parameter_version_id));
      renderParameterOptions();
    }
    const key = JSON.stringify({ draft: p.draft || '', train: p.train_id || '', task: p.task_id || '', process: p.process_id || '' });
    if (p.draft) {
      if (key !== state.lastParamKey) { state.lastParamKey = key; await restoreDraft(p.draft); }
    } else if (p.train_id) {
      if (key !== state.lastParamKey) { state.lastParamKey = key; await continueFromReview(p); }
    } else state.lastParamKey = '';
    renderVersion();
  }
  WB.on('library-activated', function () { if (state.booted) loadMeta(true); });
  WB.on('params-saved', function () { if (state.booted) loadMeta(true); });
  WB.on('review-confirmed', function (res) {
    if (!state.booted) return;
    retirePlan(res && res.plan && res.plan.plan_id, '本计划已回顾。');
    loadBacklog();
  });
  WB.on('env-changed', function () {
    if (!$('opsPlanDate') || state.env === WB.state.env_mode) return;
    state.env = WB.state.env_mode;
    state.generation++;
    state.backlogRequest++;
    setMsg('');
    const saved = state.baseline;
    const hasDemo = function (s) { return s.loaded && s.loaded.source_mode === 'builtin_demo'; };
    if (production() && (state.slots.some(hasDemo) || (saved && saved.slots.some(hasDemo)))) {
      state.slots = [newSlot('T1')];
      state.confirmed = null;
      state.backlogPicked.clear();
      state.parameterId = '';
      state.lastParamKey = '';
      $('opsDraftName').value = '今日排产_' + state.planDate;
      setMsg('已切换到正式生产，演示排产已退出。请选择已启用的列车资料。', 'warn');
      clearDirty();
    }
    if (production()) {
      state.slots.concat(state.baseline ? state.baseline.slots : []).forEach(function (s) {
        if (s.sourceKey === 'demo') s.sourceKey = '';
      });
    }
    renderTrainGrid();
    renderVersion();
    loadMeta(true);
  });
  WB.registerView('daily-ops', {
    title: '日常排产中心', mount: mount, onShow: onShow, onDiscard: discardChanges,
    onRefresh: function () { return loadMeta(true); },
  });
})();
