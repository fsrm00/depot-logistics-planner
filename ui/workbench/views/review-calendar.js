'use strict';
/* W2-1 实绩回顾与完成月历：登记、确认、未来日期拦截、欠料补送与月度计划/回顾联动 */
(function () {
  const WB = window.WB;
  if (!WB) return;
  const PRODUCTION = { completed: '已完成', in_progress: '进行中', blocked: '受阻', not_started: '未开始' };
  const DELIVERY = { pending: '待配送', in_transit: '配送中', delivered: '已送达', failed: '失败' };
  const state = { tab: 'review', plans: [], detail: null, draft: null, calendar: null,
    month: currentMonth(), calendarTrain: '', selectedDay: '', busy: false, calendarBusy: false, future: '', dirty: false };
  const $ = function (id) { return document.getElementById(id); };
  const esc = WB.esc;

  function currentMonth() {
    try { return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date()).slice(0, 7); }
    catch (_) { return new Date().toISOString().slice(0, 7); }
  }
  function todayIso() {
    try { return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date()); }
    catch (_) { return new Date().toISOString().slice(0, 10); }
  }
  function shiftMonth(month, delta) {
    const parts = String(month || '').split('-').map(Number);
    const date = new Date(parts[0] || 2000, (parts[1] || 1) - 1 + delta, 1);
    return date.getFullYear() + '-' + String(date.getMonth() + 1).padStart(2, '0');
  }
  function monthDays(month) {
    const parts = String(month || '').split('-').map(Number);
    return new Date(parts[0], parts[1], 0).getDate();
  }
  function monthFirstWeekday(month) {
    const parts = String(month || '').split('-').map(Number);
    return new Date(parts[0], parts[1] - 1, 1).getDay();
  }
  function monthLabel(month) {
    const parts = String(month || '').split('-');
    return parts.length === 2 ? parts[0] + '年' + Number(parts[1]) + '月' : '—';
  }
  function numText(value) {
    if (value === null || value === undefined) return '';
    return String(value);
  }
  function fmtQty(value) {
    const text = numText(value);
    return text === '' ? '—' : text;
  }
  function setMsg(message, kind) {
    const box = $('rvMsg');
    if (!box) return;
    if (!message) { box.hidden = true; box.textContent = ''; return; }
    box.hidden = false;
    box.className = 'wb-alert ' + (kind === 'error' ? 'is-error' : kind === 'warn' ? 'is-warn' : kind === 'ok' ? 'is-ok' : 'is-info');
    box.textContent = message;
  }
  function showFuture(message) {
    state.future = message || '当前环境不允许提前确认未来日期的完工实绩。';
    const box = $('rvFutureBanner');
    if (!box) return;
    box.hidden = false;
    box.innerHTML = '<strong>未来日期实绩不能正式确认</strong>' + esc(state.future) +
      '<div style="margin-top:4px">可先把实际日期改为今天或更早；也可先“暂存回顾草稿”，待当日再正式确认。未来计划不会被自动当作未完成。</div>';
  }
  function clearFuture() {
    state.future = '';
    const box = $('rvFutureBanner');
    if (box) { box.hidden = true; box.innerHTML = ''; }
  }
  function setTab(tab) {
    state.tab = tab === 'calendar' ? 'calendar' : 'review';
    document.querySelectorAll('[data-rv-tab]').forEach(function (btn) {
      const active = btn.getAttribute('data-rv-tab') === state.tab;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    $('rvReviewPanel').hidden = state.tab !== 'review';
    $('rvCalendarPanel').hidden = state.tab !== 'calendar';
    if (state.tab === 'calendar' && !state.calendar) loadCalendar();
  }
  function mount(container) {
    container.innerHTML =
      '<section class="wb-card rv-header"><div><h2>实绩回顾与完成月历</h2><p>登记实际完成车厢与物料送达/签收；月历按已确认实际日期展示计划与回顾进度。</p></div>' +
      '<div class="wb-tabs" role="tablist" aria-label="实绩回顾子视图">' +
      '<button type="button" class="wb-tab is-active" data-rv-tab="review" role="tab" aria-selected="true">实绩回顾登记</button>' +
      '<button type="button" class="wb-tab" data-rv-tab="calendar" role="tab" aria-selected="false">月度完成日历</button></div></section>' +
      '<div id="rvFutureBanner" class="rv-future" hidden></div><div id="rvMsg" class="wb-alert" hidden></div>' +
      '<section id="rvReviewPanel" class="wb-view" role="tabpanel">' +
      '<div class="rv-layout"><aside class="wb-card rv-plan-panel"><div class="wb-card-header"><div><h3 class="wb-card-title">已确认计划</h3><p class="wb-card-subtitle">选择一条计划开始登记</p></div>' +
      '<button id="rvRefreshPlans" type="button" class="wb-btn wb-btn-sm">刷新</button></div><div id="rvPlanList" class="rv-plan-list"><div class="wb-empty">正在读取计划…</div></div></aside>' +
      '<div id="rvDetail" class="wb-card"><div class="wb-empty">请选择左侧已确认计划，或先到日常排产确认今日安排。</div></div></div></section>' +
      '<section id="rvCalendarPanel" class="wb-view" role="tabpanel" hidden><div class="wb-card">' +
      '<div class="wb-card-header"><div><h2 class="wb-card-title">月度完成日历</h2><p id="rvCalSummary" class="wb-card-subtitle">正在读取月度计划与回顾…</p></div>' +
      '<div class="rv-calendar-nav"><button id="rvPrevMonth" type="button" class="wb-btn wb-btn-sm">上一月</button><input id="rvMonth" type="month" class="wb-input" value="' + esc(state.month) + '"><button id="rvNextMonth" type="button" class="wb-btn wb-btn-sm">下一月</button>' +
      '<select id="rvTrainFilter" class="wb-select" aria-label="按列车筛选"><option value="">全部列车</option></select></div></div>' +
      '<div class="rv-calendar"><div><div class="rv-day-grid" id="rvDayGrid"></div></div><div id="rvDayDetail" class="rv-day-detail"><h4>选择一个日期</h4><p class="wb-card-subtitle">点击日期查看当日计划，并一键打开实绩回顾。</p></div></div></div></section>';
    document.querySelectorAll('[data-rv-tab]').forEach(function (btn) { btn.onclick = function () { setTab(btn.getAttribute('data-rv-tab')); }; });
    $('rvRefreshPlans').onclick = function () { loadPlans(true); };
    $('rvPrevMonth').onclick = function () { state.month = shiftMonth(state.month, -1); $('rvMonth').value = state.month; loadCalendar(); };
    $('rvNextMonth').onclick = function () { state.month = shiftMonth(state.month, 1); $('rvMonth').value = state.month; loadCalendar(); };
    $('rvMonth').onchange = function () { if (/^\d{4}-\d{2}$/.test(this.value)) { state.month = this.value; loadCalendar(); } };
    $('rvTrainFilter').onchange = function () { state.calendarTrain = this.value; state.selectedDay = ''; loadCalendar(); };
    $('rvPlanList').addEventListener('click', function (event) {
      const btn = event.target.closest('[data-plan-id]');
      if (btn) openPlan(btn.getAttribute('data-plan-id'));
    });
    $('rvDayGrid').addEventListener('click', function (event) {
      const btn = event.target.closest('[data-day]');
      if (!btn) return;
      state.selectedDay = btn.getAttribute('data-day');
      renderCalendar();
    });
    $('rvDayDetail').addEventListener('click', function (event) {
      const btn = event.target.closest('[data-open-plan]');
      if (!btn) return;
      setTab('review');
      openPlan(btn.getAttribute('data-open-plan'));
    });
    $('rvDetail').addEventListener('click', onDetailClick);
    $('rvDetail').addEventListener('change', onDetailChange);
    $('rvDetail').addEventListener('input', onDetailInput);
  }
  async function loadPlans(showMessage) {
    try {
      const res = await WB.post('completion/plans', {});
      state.plans = (res.plans || []).filter(function (p) { return p.status !== 'withdrawn'; })
        .sort(function (a, b) { return String(b.plan_date || '').localeCompare(String(a.plan_date || '')) || String(b.created_at || '').localeCompare(String(a.created_at || '')); });
      renderPlanList();
      if (showMessage) setMsg('已刷新 ' + state.plans.length + ' 条计划。', 'ok');
    } catch (err) {
      $('rvPlanList').innerHTML = '<div class="wb-alert is-error">计划读取失败：' + esc(err.message) + '</div>';
      setMsg('读取已确认计划失败：' + err.message, 'error');
    }
  }
  function renderPlanList() {
    const host = $('rvPlanList');
    if (!host) return;
    if (!state.plans.length) {
      host.innerHTML = '<div class="wb-empty">尚无可回顾计划。请先在日常排产中心确认今日安排。</div>';
      return;
    }
    host.innerHTML = state.plans.map(function (plan) {
      const active = state.detail && state.detail.plan && state.detail.plan.plan_id === plan.plan_id;
      const reviewed = plan.status === 'reviewed';
      return '<button type="button" class="rv-plan-btn' + (active ? ' is-active' : '') + '" data-plan-id="' + esc(plan.plan_id) + '">' +
        '<strong>' + esc(plan.display_name || plan.plan_id) + '</strong><small>' + esc(plan.plan_date || '') + ' · Rev ' + esc(plan.revision || 1) + ' · ' +
        (reviewed ? '已回顾' : '待回顾') + '</small></button>';
    }).join('');
  }
  async function openPlan(planId) {
    if (!planId || state.busy) return;
    state.busy = true;
    setMsg('正在读取计划回顾明细…', 'info');
    try {
      const detail = await WB.post('completion/detail', { plan_id: planId });
      state.detail = detail;
      state.draft = buildDraft(detail);
      state.dirty = false;
      clearFuture();
      renderReview();
      renderPlanList();
      setMsg('已载入 ' + ((detail.plan || {}).display_name || planId) + '，版本 Rev ' + ((detail.plan || {}).revision || 1) + '。', 'ok');
    } catch (err) {
      setMsg('读取计划明细失败：' + err.message, 'error');
    } finally { state.busy = false; }
  }
  function buildDraft(detail) {
    const review = detail.review || {};
    const savedProd = new Map();
    (review.production || []).forEach(function (row) { savedProd.set(row.assignment_id + '::' + row.car, row.status || ''); });
    const savedDel = new Map();
    (review.deliveries || []).forEach(function (row) {
      savedDel.set(String(row.allocation_id), { delivered_qty: numText(row.delivered_qty), received_qty: numText(row.received_qty), status: row.status || '' });
    });
    const operations = (detail.operations || []).map(function (op) {
      const statuses = {};
      (op.cars || []).forEach(function (car) { statuses[String(car)] = savedProd.get(op.assignment_id + '::' + car) || ''; });
      return Object.assign({}, op, { statuses: statuses, note: '' });
    });
    const deliveries = (detail.deliveries || []).map(function (row) {
      const saved = savedDel.get(String(row.allocation_id));
      return Object.assign({}, row, saved || { delivered_qty: numText(row.delivered_qty), received_qty: numText(row.received_qty), status: '' });
    });
    return { actual_date: review.actual_date || (detail.plan || {}).plan_date || todayIso(), reason: review.reason || '', operations: operations, deliveries: deliveries, editing: false };
  }
  function reviewCounts() {
    let total = 0, done = 0, blocked = 0, blank = 0;
    (state.draft ? state.draft.operations : []).forEach(function (op) {
      (op.cars || []).forEach(function (car) {
        total += 1;
        const st = op.statuses[String(car)];
        if (st === 'completed') done += 1;
        else if (st === 'blocked') blocked += 1;
        else if (!st) blank += 1;
      });
    });
    return { total: total, done: done, blocked: blocked, blank: blank };
  }
  function statusOptions(map, current, disabled) {
    return '<option value="">未回顾</option>' + Object.keys(map).map(function (key) {
      return '<option value="' + key + '"' + (current === key ? ' selected' : '') + '>' + esc(map[key]) + '</option>';
    }).join('');
  }
  function renderReview() {
    const host = $('rvDetail');
    if (!host) return;
    if (!state.detail || !state.draft) {
      host.innerHTML = '<div class="wb-empty">请选择左侧已确认计划；只有确认后的计划才能登记实绩。</div>';
      return;
    }
    const detail = state.detail, draft = state.draft, plan = detail.plan || {}, review = detail.review || {};
    const confirmed = Boolean(review.confirmed);
    const locked = confirmed && !draft.editing;
    const counts = reviewCounts();
    const deliveryTotal = draft.deliveries.length;
    const deliveryDone = draft.deliveries.filter(function (r) { return r.status === 'delivered'; }).length;
    const materialOptions = [...new Map([...(detail.deliveries || []), ...(detail.unresolved_materials || [])].map(function (m) {
      return [m.requirement_id, m];
    })).values()].map(function (m) {
      return '<option value="' + esc(m.requirement_id) + '">' + esc(WB.formatMaterialItem({ name: m.name, code: m.code, qty: m.planned_qty || m.required_qty, unit: m.unit }).text) + '</option>';
    }).join('');
    const operationRows = draft.operations.map(function (op) {
      return '<tr><td><strong>' + esc(op.display_name || op.name) + '</strong><div class="ops-proc-sub">H' + esc(op.start_hour) + '–H' + esc(op.end_hour) + ' · ' + esc(op.source_label || '') + '</div></td>' +
        '<td><div class="rv-car-status">' + (op.cars || []).map(function (car) {
          return '<label>' + esc(car) + '厢<select data-op="' + esc(op.assignment_id) + '" data-car="' + esc(car) + '"' + (locked ? ' disabled' : '') + '>' + statusOptions(PRODUCTION, op.statuses[String(car)], locked) + '</select></label>';
        }).join('') + '</div></td>' +
        '<td><button type="button" class="wb-btn wb-btn-sm" data-act="op-complete" data-op="' + esc(op.assignment_id) + '"' + (locked ? ' disabled' : '') + '>全部完成</button>' +
        '<button type="button" class="wb-btn wb-btn-sm wb-btn-ghost" data-act="continue" data-train="' + esc(op.train_id || '') + '" data-task="' + esc(op.task_id || '') + '">回排产续排</button></td>' +
        '<td><input class="wb-input" data-op-note="' + esc(op.assignment_id) + '" value="' + esc(op.note || '') + '" placeholder="工序备注（汇总到回顾说明）"' + (locked ? ' disabled' : '') + '></td></tr>';
    }).join('');
    const deliveryRows = draft.deliveries.map(function (row) {
      return '<tr data-allocation="' + esc(row.allocation_id) + '"><td class="rv-material">' + esc(WB.formatMaterialItem({ name: row.name, code: row.code, qty: row.planned_qty, unit: row.unit }).text) + '</td>' +
        '<td>' + esc(fmtQty(row.planned_qty)) + ' ' + esc(row.unit || '') + '</td>' +
        '<td><input class="wb-input rv-qty" data-delivery="' + esc(row.allocation_id) + '" data-field="delivered_qty" inputmode="decimal" value="' + esc(row.delivered_qty) + '"' + (locked ? ' disabled' : '') + '></td>' +
        '<td><input class="wb-input rv-qty" data-delivery="' + esc(row.allocation_id) + '" data-field="received_qty" inputmode="decimal" value="' + esc(row.received_qty) + '"' + (locked ? ' disabled' : '') + '></td>' +
        '<td><select class="wb-select" data-delivery="' + esc(row.allocation_id) + '" data-field="status"' + (locked ? ' disabled' : '') + '>' + statusOptions(DELIVERY, row.status, locked) + '</select></td></tr>';
    }).join('');
    const unresolved = (detail.unresolved_materials || []).map(function (m) {
      return '<li>' + esc(WB.formatMaterialItem({ name: m.name, code: m.code, qty: m.required_qty, unit: m.unit }).text) + ' · 数量或单位待补齐</li>';
    }).join('');
    host.innerHTML = '<div class="rv-head"><div><h3>' + esc(plan.plan_date || '') + ' · 实绩回顾</h3><p>' + esc(plan.display_name || plan.plan_id) + '</p></div>' +
      '<div class="ops-meta"><span class="wb-badge ' + (plan.status === 'reviewed' ? 'is-ok' : 'is-warn') + '">' + esc(plan.status === 'reviewed' ? '已确认回顾' : '待回顾') + '</span><span class="wb-badge">Rev ' + esc(plan.revision || 1) + '</span><span class="wb-badge">回顾 v' + esc(review.version || 0) + '</span></div></div>' +
      (locked ? '<div class="wb-alert is-info">该计划已确认回顾，当前为只读。需要修改请点击“更正本次回顾”，更正须填写原因并保留历史。</div>' : '') +
      (plan.status === 'withdrawn' ? '<div class="wb-alert is-warn">该计划已撤回，不能继续登记实绩。</div>' : '') +
      '<div class="wb-grid-2"><label class="wb-field"><span class="wb-label">实际完成日期</span><input id="rvActualDate" class="wb-input" type="date" value="' + esc(draft.actual_date) + '"' + (locked ? ' disabled' : '') + '></label>' +
      '<label class="wb-field"><span class="wb-label">回顾说明 / 未完成原因（*未完成或欠料时必填）</span><input id="rvReason" class="wb-input" value="' + esc(draft.reason) + '" placeholder="如：2厢转向架配件未到，其余完成"' + (locked ? ' disabled' : '') + '></label></div>' +
      '<div class="wb-card-header" style="margin-top:12px"><div><h4 class="wb-card-title">生产工序实绩</h4><p class="wb-card-subtitle">完成 ' + counts.done + '/' + counts.total + ' 个工序车厢 · 受阻 ' + counts.blocked + ' · 未回顾 ' + counts.blank + '</p></div></div>' +
      '<div class="wb-table-wrap"><table class="wb-table rv-table"><thead><tr><th>工序 / 时段</th><th>逐车厢回顾状态</th><th>操作</th><th>工序备注</th></tr></thead><tbody>' + (operationRows || '<tr><td colspan="4">本计划没有可回顾的生产工序。</td></tr>') + '</tbody></table></div>' +
      '<div class="wb-card-header" style="margin-top:12px"><div><h4 class="wb-card-title">配送实绩</h4><p class="wb-card-subtitle">已送达 ' + deliveryDone + '/' + deliveryTotal + ' 条 · 数量须满足“签收 ≤ 送达 ≤ 本次计划”</p></div></div>' +
      '<div class="wb-table-wrap"><table class="wb-table rv-table"><thead><tr><th>物料</th><th>计划数量</th><th>累计送达</th><th>累计签收</th><th>配送状态</th></tr></thead><tbody>' + (deliveryRows || '<tr><td colspan="5">本计划没有配送明细；无配送的生产工序仍可回顾。</td></tr>') + '</tbody></table></div>' +
      '<div class="rv-actions"><button type="button" class="wb-btn" data-act="save"' + (locked || plan.status === 'withdrawn' ? ' disabled' : '') + '>暂存回顾草稿</button>' +
      '<button type="button" class="wb-btn wb-btn-primary" data-act="confirm"' + (locked || plan.status === 'withdrawn' ? ' disabled' : '') + '>正式确认实绩</button>' +
      (confirmed && !draft.editing ? '<button type="button" class="wb-btn" data-act="correct">更正本次回顾</button>' : '') +
      '<button type="button" class="wb-btn" data-act="continue-plan">未完工序回排产</button>' +
      '<span style="flex:1"></span><input id="rvWithdrawReason" class="wb-input" style="max-width:190px" placeholder="撤回原因"><button type="button" class="wb-btn wb-btn-danger" data-act="withdraw"' +
      (review.version || confirmed || plan.status !== 'confirmed' ? ' disabled title="已有回顾记录或不是待回顾计划，不能撤回原计划"' : '') + '>撤回计划</button></div>' +
      '<details class="ops-section" style="padding-left:0;padding-right:0"><summary><strong>欠料 / 补送 / 单位补齐登记</strong></summary>' +
      (unresolved ? '<div class="wb-alert is-warn"><strong>缺数量或单位的物料：</strong><ul>' + unresolved + '</ul></div>' : '') +
      '<div class="ops-source-row"><label>物料<select id="rvMaterialReq" class="wb-select">' + materialOptions + '</select></label>' +
      '<label>处理方式<select id="rvMaterialAction" class="wb-select"><option value="supplement">调整需求（补送/退回）</option><option value="dispatch">登记补送配送</option><option value="resolve">补齐数量与单位</option></select></label></div>' +
      '<div class="ops-source-row"><label>调整量 / 数量<input id="rvMaterialQty" class="wb-input" inputmode="decimal" placeholder="调整量可填负数；补送填正数"></label>' +
      '<label>单位<input id="rvMaterialUnit" class="wb-input" placeholder="如 件 / 套"></label>' +
      '<label>补送日期<input id="rvMaterialDate" class="wb-input" type="date" value="' + esc(todayIso()) + '"></label></div>' +
      '<div class="ops-source-row"><label style="flex:1 1 100%">登记原因<input id="rvMaterialReason" class="wb-input" placeholder="欠料、补送或单位核对依据（必填）"></label>' +
      '<button type="button" class="wb-btn wb-btn-primary" data-act="material">提交物料登记</button></div></details>';
    renderPlanList();
  }
  function onDetailClick(event) {
    const target = event.target.closest('[data-act]');
    if (!target) return;
    const act = target.getAttribute('data-act');
    if (act === 'save') submitReview(false);
    else if (act === 'confirm') submitReview(true);
    else if (act === 'correct') { if (!state.draft) return; state.draft.editing = true; renderReview(); }
    else if (act === 'withdraw') withdrawPlan();
    else if (act === 'op-complete') {
      const op = state.draft.operations.find(function (item) { return item.assignment_id === target.getAttribute('data-op'); });
      if (!op) return;
      (op.cars || []).forEach(function (car) { op.statuses[String(car)] = 'completed'; });
      state.dirty = true; renderReview();
    } else if (act === 'continue') {
      const train = target.getAttribute('data-train');
      const task = target.getAttribute('data-task');
      if (!train) return WB.toast('该工序没有车号，无法回排产。', 'warn');
      WB.navigate('daily-ops', { train_id: train, task_id: task || '' });
    } else if (act === 'continue-plan') {
      const op = state.draft.operations.find(function (item) { return Object.values(item.statuses).some(function (s) { return s !== 'completed'; }); }) || state.draft.operations[0];
      if (!op) return WB.toast('本计划没有可回排的工序。', 'warn');
      WB.navigate('daily-ops', { train_id: op.train_id, task_id: op.task_id });
    } else if (act === 'material') submitMaterial();
  }
  function onDetailChange(event) {
    const opId = event.target.getAttribute('data-op');
    const car = event.target.getAttribute('data-car');
    const allocation = event.target.getAttribute('data-delivery');
    const field = event.target.getAttribute('data-field');
    if (opId && car) {
      const op = state.draft.operations.find(function (item) { return item.assignment_id === opId; });
      if (op) { op.statuses[String(car)] = event.target.value; state.dirty = true; renderReview(); }
    } else if (allocation && field === 'status') {
      const row = state.draft.deliveries.find(function (item) { return String(item.allocation_id) === String(allocation); });
      if (row) { row.status = event.target.value; state.dirty = true; }
    } else if (event.target.id === 'rvActualDate') {
      state.draft.actual_date = event.target.value; state.dirty = true; clearFuture();
    }
  }
  function onDetailInput(event) {
    const opId = event.target.getAttribute('data-op-note');
    const allocation = event.target.getAttribute('data-delivery');
    const field = event.target.getAttribute('data-field');
    if (opId) {
      const op = state.draft.operations.find(function (item) { return item.assignment_id === opId; });
      if (op) { op.note = event.target.value; state.dirty = true; }
    } else if (allocation && field && field !== 'status') {
      const row = state.draft.deliveries.find(function (item) { return String(item.allocation_id) === String(allocation); });
      if (row) { row[field] = event.target.value; state.dirty = true; }
    } else if (event.target.id === 'rvReason') { state.draft.reason = event.target.value; state.dirty = true; }
    else if (event.target.id === 'rvActualDate') { state.draft.actual_date = event.target.value; state.dirty = true; clearFuture(); }
  }
  function combinedReason() {
    const notes = state.draft.operations.filter(function (op) { return String(op.note || '').trim(); })
      .map(function (op) { return (op.display_name || op.name) + '：' + op.note.trim(); });
    return [String(state.draft.reason || '').trim()].concat(notes).filter(Boolean).join('\n');
  }
  function collectPayload() {
    const production = [];
    state.draft.operations.forEach(function (op) {
      (op.cars || []).forEach(function (car) {
        const st = op.statuses[String(car)];
        if (st) production.push({ assignment_id: op.assignment_id, car: car, status: st });
      });
    });
    const deliveries = state.draft.deliveries.filter(function (row) { return row.status; }).map(function (row) {
      return { allocation_id: row.allocation_id, delivered_qty: String(row.delivered_qty ?? '').trim(), received_qty: String(row.received_qty ?? '').trim(), status: row.status };
    });
    return { plan_id: state.detail.plan.plan_id, base_version: (state.detail.review || {}).version || 0, request_id: WB.uuid(),
      actual_date: state.draft.actual_date || todayIso(), reason: combinedReason(), production: production, deliveries: deliveries };
  }
  function validateReview(confirm) {
    const draft = state.draft;
    if (!draft.actual_date) return '请填写实际完成日期。';
    if (!confirm && !state.dirty) return '';
    for (const row of draft.deliveries) {
      const planned = Number(row.planned_qty);
      const delivered = String(row.delivered_qty ?? '').trim();
      const received = String(row.received_qty ?? '').trim();
      const d = delivered === '' ? null : Number(delivered);
      const r = received === '' ? null : Number(received);
      if (row.status && (d === null || r === null || !Number.isFinite(d) || !Number.isFinite(r))) return '配送“' + (row.name || row.allocation_id) + '”已选状态，请填写送达和签收数量（没有可填 0）。';
      if (d !== null && (!Number.isFinite(d) || d < 0)) return '配送数量不能为负数。';
      if (d !== null && r !== null && r > d) return '签收数量不能大于送达数量。';
      if (d !== null && d > planned) return '送达数量不能超过本次计划数量。';
      if (row.status === 'delivered' && d !== planned) return '“已送达”要求累计送达等于本次计划数量 ' + planned + '。';
    }
    if (confirm) {
      const missing = [];
      draft.operations.forEach(function (op) { (op.cars || []).forEach(function (car) { if (!op.statuses[String(car)]) missing.push(op.name + ' ' + car + '厢'); }); });
      if (missing.length) return '还有 ' + missing.length + ' 个工序车厢未回顾（如 ' + missing[0] + '），请逐项选择状态。';
      if (draft.deliveries.some(function (row) { return !row.status; })) return '还有配送明细未选择状态，请逐项回顾。';
      const unfinished = draft.operations.some(function (op) { return Object.values(op.statuses).some(function (s) { return s !== 'completed'; }); }) || draft.deliveries.some(function (row) { return row.status !== 'delivered'; });
      if (unfinished && !combinedReason()) return '存在未完成或欠料项，请在“回顾说明 / 未完成原因”中说明。';
    }
    if ((state.detail.review || {}).confirmed && draft.editing && !combinedReason()) return '更正已确认回顾必须填写更正原因。';
    return '';
  }
  async function submitReview(confirm) {
    if (state.busy) return;
    const problem = validateReview(confirm);
    if (problem) { setMsg(problem, 'error'); WB.toast(problem, 'error'); return; }
    if (confirm) {
      const counts = reviewCounts();
      const ok = await WB.confirmDialog({ title: '正式确认实绩？', message: '计划 ' + (state.detail.plan.display_name || '') + '\n实际日期 ' + state.draft.actual_date + '\n工序完成 ' + counts.done + '/' + counts.total + ' 个车厢，配送 ' + state.draft.deliveries.filter(function (r) { return r.status === 'delivered'; }).length + '/' + state.draft.deliveries.length + ' 条已送达。\n确认后写入正式记录，后续更正需填写原因。', confirmText: '确认并生效' });
      if (!ok) return;
    }
    state.busy = true;
    const wasEditing = Boolean(state.draft.editing);
    setMsg(confirm ? '正在确认实绩…' : '正在暂存回顾草稿…', 'info');
    try {
      const res = await WB.post(confirm ? 'completion/confirm' : 'completion/save', collectPayload());
      state.detail = res; state.draft = buildDraft(res); state.dirty = false;
      if (!confirm && wasEditing && (res.review || {}).confirmed) state.draft.editing = true;
      clearFuture(); renderReview();
      setMsg(confirm ? '实绩已确认生效，回顾版本 v' + ((res.review || {}).version || '—') + '。' : '回顾草稿已暂存，版本 v' + ((res.review || {}).version || '—') + '。', 'ok');
      await loadPlans(false);
      state.calendar = null;
    } catch (err) {
      if (err.code === 'FUTURE_ACTUAL_FORBIDDEN') {
        showFuture('当前为' + (WB.state.env_mode_label || '试运行/正式生产环境') + '，禁止提前确认未来日期的完工实绩。' + (err.message || ''));
      }
      setMsg((confirm ? '确认实绩失败：' : '暂存失败：') + err.message, 'error');
    } finally { state.busy = false; }
  }
  async function withdrawPlan() {
    const detail = state.detail;
    if (!detail) return;
    const reasonEl = $('rvWithdrawReason');
    const reason = reasonEl ? reasonEl.value.trim() : '';
    if (!reason) return WB.toast('请填写计划撤回原因。', 'warn');
    const ok = await WB.confirmDialog({ title: '撤回该计划？', message: '撤回后该计划不再参与排产与回顾；已有历史保留。', confirmText: '确认撤回', danger: true });
    if (!ok) return;
    try {
      await WB.post('completion/withdraw', { request_id: WB.uuid(), plan_id: detail.plan.plan_id, revision: detail.plan.revision, reason: reason });
      state.detail = null; state.draft = null; state.dirty = false;
      $('rvDetail').innerHTML = '<div class="wb-empty">计划已撤回。请选择其他计划，或回到日常排产重新确认。</div>';
      setMsg('计划已撤回。', 'ok');
      await loadPlans(false);
      state.calendar = null;
    } catch (err) { setMsg('撤回失败：' + err.message, 'error'); }
  }
  async function submitMaterial() {
    const req = $('rvMaterialReq').value;
    const action = $('rvMaterialAction').value;
    const qty = ($('rvMaterialQty').value || '').trim();
    const unit = ($('rvMaterialUnit').value || '').trim();
    const date = $('rvMaterialDate').value;
    const reason = ($('rvMaterialReason').value || '').trim();
    if (!req) return WB.toast('请选择物料。', 'warn');
    if (!qty) return WB.toast('请填写数量或调整量。', 'warn');
    if (!reason) return WB.toast('请填写物料登记原因。', 'warn');
    if (state.dirty) {
      const ok = await WB.confirmDialog({ title: '物料登记将刷新回顾明细？', message: '当前回顾有未保存输入，物料登记后明细会重新读取。是否继续？', confirmText: '继续登记', danger: true });
      if (!ok) return;
    }
    try {
      let endpoint, payload;
      if (action === 'supplement') { endpoint = 'completion/supplement'; payload = { request_id: WB.uuid(), requirement_id: req, delta: qty, reason: reason }; }
      else if (action === 'dispatch') { endpoint = 'completion/dispatch'; payload = { request_id: WB.uuid(), requirement_id: req, qty: qty, plan_date: date || todayIso(), reason: reason }; }
      else { endpoint = 'completion/resolve-material'; payload = { request_id: WB.uuid(), requirement_id: req, qty: qty, unit: unit, reason: reason }; }
      await WB.post(endpoint, payload);
      WB.toast('物料登记已完成。', 'ok');
      await openPlan(state.detail.plan.plan_id);
      state.calendar = null;
    } catch (err) { setMsg('物料登记失败：' + err.message, 'error'); }
  }
  function planMatchesTrain(plan) {
    return !state.calendarTrain || (plan.train_ids || []).map(String).includes(String(state.calendarTrain));
  }
  async function loadCalendar() {
    if (state.calendarBusy) return;
    state.calendarBusy = true;
    clearFuture();
    const grid = $('rvDayGrid');
    if (grid) grid.innerHTML = '<div class="wb-empty" style="grid-column:1/-1">正在读取 ' + esc(monthLabel(state.month)) + ' 的计划与确认回顾…</div>';
    try {
      const body = { month: state.month };
      if (state.calendarTrain) body.train_id = state.calendarTrain;
      const res = await WB.post('completion/calendar', body);
      state.calendar = res || { days: [], batches: [] };
      state.month = /^\d{4}-\d{2}$/.test(String(res.month || '')) ? res.month : state.month;
      $('rvMonth').value = state.month;
      renderCalendar();
    } catch (err) {
      if (grid) grid.innerHTML = '<div class="wb-alert is-error" style="grid-column:1/-1">月度日历读取失败：' + esc(err.message) + '</div>';
      $('rvCalSummary').textContent = '月度日历读取失败，请点击“下一月/上一月”重试。';
    } finally { state.calendarBusy = false; }
  }
  function renderCalendar() {
    const data = state.calendar || { days: [] };
    const month = state.month;
    const total = monthDays(month);
    const actualByDate = new Map((data.days || []).map(function (day) { return [day.date, day]; }));
    const plansByDate = new Map();
    state.plans.filter(function (plan) { return String(plan.plan_date || '').startsWith(month) && planMatchesTrain(plan); }).forEach(function (plan) {
      if (!plansByDate.has(plan.plan_date)) plansByDate.set(plan.plan_date, []);
      plansByDate.get(plan.plan_date).push(plan);
    });
    const trainSet = new Set();
    state.plans.forEach(function (plan) { (plan.train_ids || []).forEach(function (t) { trainSet.add(String(t)); }); });
    (data.batches || []).forEach(function (b) { if (b.train_id) trainSet.add(String(b.train_id)); });
    const filter = $('rvTrainFilter');
    if (filter) {
      const current = state.calendarTrain;
      filter.innerHTML = '<option value="">全部列车</option>' + [...trainSet].sort(function (a, b) { return a.localeCompare(b, 'zh-CN', { numeric: true }); })
        .map(function (t) { return '<option value="' + esc(t) + '"' + (current === t ? ' selected' : '') + '>' + esc(t) + ' 车</option>'; }).join('');
    }
    const allMonthPlans = [...plansByDate.values()].flat();
    const reviewed = allMonthPlans.filter(function (p) { return p.status === 'reviewed'; }).length;
    const unreviewed = allMonthPlans.length - reviewed;
    let completedOps = 0, totalOps = 0;
    actualByDate.forEach(function (day) { completedOps += Number(day.completed_operations || 0); totalOps += Number(day.operations || 0); });
    $('rvCalSummary').textContent = monthLabel(month) + ' · 计划 ' + allMonthPlans.length + ' 份 · 已回顾 ' + reviewed + ' 份' + (unreviewed ? ' · 未回顾 ' + unreviewed + ' 份' : '') + ' · 已完成 ' + completedOps + '/' + totalOps + ' 道工序';
    const weekdays = ['日', '一', '二', '三', '四', '五', '六'];
    let html = weekdays.map(function (w) { return '<div class="rv-weekday">周' + w + '</div>'; }).join('');
    const firstWeekday = monthFirstWeekday(month);
    for (let i = 0; i < firstWeekday; i += 1) html += '<div class="rv-day is-blank" aria-hidden="true"></div>';
    for (let dayNo = 1; dayNo <= total; dayNo += 1) {
      const date = month + '-' + String(dayNo).padStart(2, '0');
      const plans = plansByDate.get(date) || [];
      const planCount = plans.length;
      const doneCount = plans.filter(function (p) { return p.status === 'reviewed'; }).length;
      const pending = planCount - doneCount;
      const actual = actualByDate.get(date) || {};
      const opsText = Number(actual.operations || 0) ? '完成 ' + Number(actual.completed_operations || 0) + '/' + Number(actual.operations || 0) + ' 道' : (planCount ? '尚未登记实绩' : '无计划');
      const cls = ['rv-day'];
      if (date === todayIso()) cls.push('is-today');
      if (date === state.selectedDay) cls.push('is-selected');
      if (pending) cls.push('has-pending');
      html += '<button type="button" class="' + cls.join(' ') + '" data-day="' + esc(date) + '" aria-label="' + esc(date + '，计划 ' + planCount + ' 份，已回顾 ' + doneCount + ' 份') + '">' +
        '<span class="rv-day-num">' + dayNo + '</span><small>计划 ' + planCount + ' · 已回顾 ' + doneCount + '</small><small>' + esc(opsText) + '</small>' +
        (pending ? '<span class="wb-badge is-warn">未回顾 ' + pending + '</span>' : '') + '</button>';
    }
    $('rvDayGrid').innerHTML = html;
    if (!state.selectedDay || !state.selectedDay.startsWith(month)) {
      const today = todayIso();
      state.selectedDay = today.startsWith(month) && plansByDate.has(today) ? today
        : [...plansByDate.keys()].sort()[0] || (month + '-01');
    }
    renderDayDetail(plansByDate, actualByDate);
  }
  function renderDayDetail(plansByDate, actualByDate) {
    const host = $('rvDayDetail');
    if (!host) return;
    const date = state.selectedDay;
    const plans = plansByDate.get(date) || [];
    const actual = actualByDate.get(date) || {};
    const apiPlans = Array.isArray(actual.plans) ? actual.plans : [];
    const items = plans.length ? plans : apiPlans.map(function (p) { return { plan_id: p.plan_id, display_name: p.display_name, plan_date: p.plan_date, status: 'reviewed', revision: '—', train_ids: actual.train_ids || [] }; });
    host.innerHTML = '<h4>' + esc(date || '未选择日期') + '</h4><p class="wb-card-subtitle">' + (items.length ? '计划 ' + items.length + ' 份 · 已回顾 ' + items.filter(function (p) { return p.status === 'reviewed'; }).length + ' 份' : '当日没有计划。') + '</p>' +
      (items.length ? items.map(function (p) {
        return '<button type="button" class="rv-day-plan" data-open-plan="' + esc(p.plan_id) + '"><strong>' + esc(p.display_name || p.plan_id) + '</strong><br>' + esc((p.status === 'reviewed' ? '已回顾' : '待回顾') + ' · Rev ' + (p.revision || 1)) + '</button>';
      }).join('') : '<p class="wb-card-subtitle">可切换月份或列车；空白日期不代表未完成。</p>') +
      (Number(actual.operations || 0) ? '<p class="wb-card-subtitle" style="margin-top:8px">当日确认完成 ' + esc(actual.completed_operations || 0) + '/' + esc(actual.operations || 0) + ' 道工序。</p>' : '');
  }
  async function onShow(params) {
    const p = params || {};
    if (p.month && /^\d{4}-\d{2}$/.test(String(p.month))) {
      state.month = String(p.month);
      if ($('rvMonth')) $('rvMonth').value = state.month;
      state.calendar = null;
    }
    if (p.tab) setTab(p.tab);
    await loadPlans(false);
    if (p.plan_id) await openPlan(p.plan_id);
    else if (state.tab === 'review' && !state.detail && state.plans.length) await openPlan(state.plans[0].plan_id);
    if (state.tab === 'calendar') {
      if (!state.calendar || state.calendar.month !== state.month) await loadCalendar();
      else renderCalendar();
    }
    renderPlanList();
  }
  WB.registerView('review-calendar', { title: '实绩回顾与完成月历', mount: mount, onShow: onShow });
})();
