'use strict';
/* W2-1 实绩回顾与完成月历：登记、确认、未来日期拦截、欠料补送与月度计划/回顾联动 */
(function () {
  const WB = window.WB;
  if (!WB) return;
  const PRODUCTION = { completed: '已完成', in_progress: '进行中', blocked: '受阻', not_started: '未开始' };
  const DELIVERY = { pending: '待配送', in_transit: '配送中', delivered: '已送达', failed: '失败' };
  const state = { tab: 'review', plans: [], allPlans: [], planStatusFilter: 'active', planDateFrom: '', planDateTo: '', planSearch: '',
    openPackages: new Set(), detail: null, draft: null, calendar: null, extraInputs: {},
    month: currentMonth(), calendarTrain: '', selectedDay: '', busy: false, calendarRequest: 0, future: '', dirty: false };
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
  function currentId() {
    return state.detail ? state.detail.plan.plan_id : '';
  }
  function remember() {
    if (WB.state.currentView !== 'review-calendar') return;
    WB.replaceParams({ tab: state.tab, month: state.month, train_id: state.calendarTrain,
      day: state.selectedDay, plan_id: currentId(), status: state.planStatusFilter,
      from: state.planDateFrom, to: state.planDateTo, q: state.planSearch });
  }
  function setBusy(value) {
    state.busy = value;
    $('rvReviewPanel').inert = value;
    $('rvReviewPanel').setAttribute('aria-busy', String(value));
    $('rvDayDetail').inert = value;
  }
  function materialEdited() {
    return Object.keys(state.extraInputs).some(function (id) { return id.startsWith('rvMaterial'); });
  }
  function syncDirty() {
    WB.setDirty('review-calendar', state.dirty || Boolean(state.extraInputs.rvWithdrawReason) || materialEdited(),
      state.dirty ? '实绩回顾尚未暂存或确认' : '有尚未提交的物料登记或计划撤回原因');
  }
  function setDirty(value) {
    state.dirty = value;
    syncDirty();
  }
  async function preserveBeforeSwitch() {
    if (state.busy) return false;
    if (materialEdited() || state.extraInputs.rvWithdrawReason) {
      WB.toast('请先提交或清空物料登记和撤回原因，再切换计划或刷新。', 'warn');
      return false;
    }
    if (!state.dirty) return true;
    const saved = await submitReview(false);
    if (saved) WB.toast('已自动暂存当前回顾草稿。', 'ok');
    return saved;
  }
  function onDiscard() {
    if (state.busy) {
      WB.toast('正在处理当前计划，完成后再切换。', 'warn');
      return false;
    }
    if (!state.detail) return;
    state.extraInputs = {};
    setDirty(false);
    state.draft = buildDraft(state.detail);
    clearFuture();
    setMsg('');
    renderReview();
  }
  function clearSelection() {
    state.detail = state.draft = null;
    state.extraInputs = {};
    setDirty(false);
    clearFuture();
    renderReview();
  }
  function readonlyReason(plan) {
    return plan.readonly_reason || (plan.archived ? '关联车辆已归档，本计划只读。' :
      plan.status === 'withdrawn' ? '该计划已撤回，不能继续登记实绩。' : '');
  }
  function setTab(tab, deferLoad) {
    state.tab = tab === 'calendar' ? 'calendar' : 'review';
    document.querySelectorAll('[data-rv-tab]').forEach(function (btn) {
      const active = btn.getAttribute('data-rv-tab') === state.tab;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    $('rvReviewPanel').hidden = state.tab !== 'review';
    $('rvCalendarPanel').hidden = state.tab !== 'calendar';
    if (state.tab === 'calendar') setMsg('');
    if (deferLoad) return;
    remember();
    if (state.tab === 'calendar' && !state.calendar) loadCalendar();
  }
  function mount(container) {
    container.innerHTML =
      '<section class="wb-card rv-header"><div><h2>实绩回顾与完成月历</h2><p>切换计划时自动暂存回顾草稿。月历按计划日展示安排，按实际日统计已确认实绩。</p></div>' +
      '<div class="wb-tabs" role="tablist" aria-label="实绩回顾子视图">' +
      '<button type="button" class="wb-tab is-active" data-rv-tab="review" role="tab" aria-selected="true">实绩回顾登记</button>' +
      '<button type="button" class="wb-tab" data-rv-tab="calendar" role="tab" aria-selected="false">月度完成日历</button></div></section>' +
      '<div id="rvFutureBanner" class="rv-future" hidden></div><div id="rvMsg" class="wb-alert" hidden></div>' +
      '<section id="rvReviewPanel" class="wb-view" role="tabpanel">' +
      '<button id="rvTogglePlans" class="wb-btn" type="button" aria-expanded="false" aria-controls="rvPlanPanel">筛选 / 切换计划</button>' +
      '<div class="rv-layout"><aside id="rvPlanPanel" class="wb-card rv-plan-panel"><div class="wb-card-header"><div><h3 class="wb-card-title">已确认计划</h3><p class="wb-card-subtitle">待回顾优先置顶，可按状态与日期筛选</p></div>' +
      '<div class="wb-inline-actions"><button id="rvRefreshPlans" type="button" class="wb-btn wb-btn-sm">刷新</button>' +
      '<button id="rvJumpActions" type="button" class="wb-btn wb-btn-sm" data-act="jump-actions" hidden>前往暂存与确认 ↓</button></div></div>' +
      '<search class="rv-plan-filters" aria-label="计划状态与日期筛选">' +
      '<label class="rv-filter-field"><span>回顾状态</span><select id="rvStatusFilter" class="wb-select" aria-label="按回顾状态筛选">' +
      '<option value="active">全部有效（待回顾优先）</option>' +
      '<option value="pending">仅待回顾</option>' +
      '<option value="reviewed">仅已回顾</option>' +
      '<option value="withdrawn">仅已撤回</option>' +
      '<option value="all">全部（含已撤回）</option></select></label>' +
      '<div class="rv-date-range">' +
      '<label class="rv-filter-field"><span>起</span><input id="rvDateFrom" class="wb-input" type="date" aria-label="计划起始日期"></label>' +
      '<label class="rv-filter-field"><span>止</span><input id="rvDateTo" class="wb-input" type="date" aria-label="计划截止日期"></label></div>' +
      '<div id="rvDateError" role="alert" hidden>起始日期不能晚于截止日期，仍显示上次有效筛选结果。</div>' +
      '<div class="rv-search-row"><input id="rvPlanSearch" class="wb-input" type="search" placeholder="搜索车号或计划名称" aria-label="搜索计划" autocorrect="off" autocapitalize="none" spellcheck="false">' +
      '<button id="rvResetFilters" type="button" class="wb-btn wb-btn-sm wb-btn-ghost" disabled title="当前未设置筛选条件">重置</button></div>' +
      '<div id="rvPlanSummary" class="ops-meta" role="status">正在读取计划…</div></search>' +
      '<div id="rvPlanList" class="rv-plan-list"><div class="wb-empty">正在读取计划…</div></div></aside>' +
      '<div id="rvDetail" class="wb-card"><div class="wb-empty">请选择左侧已确认计划，或先到日常排产确认今日安排。</div></div></div></section>' +
      '<section id="rvCalendarPanel" class="wb-view" role="tabpanel" hidden><div class="wb-card">' +
      '<div class="wb-card-header"><div><h2 class="wb-card-title">月度作业与完成日历</h2><p id="rvCalSummary" class="wb-card-subtitle">正在读取月度计划与回顾…</p></div>' +
      '<div class="rv-calendar-nav"><button id="rvPrevMonth" type="button" class="wb-btn wb-btn-sm">上一月</button><input id="rvMonth" type="month" class="wb-input" value="' + esc(state.month) + '"><button id="rvThisMonth" type="button" class="wb-btn wb-btn-sm wb-btn-ghost">本月</button><button id="rvNextMonth" type="button" class="wb-btn wb-btn-sm">下一月</button>' +
      '<select id="rvTrainFilter" class="wb-select" aria-label="按列车筛选"><option value="">全部列车</option></select></div></div>' +
      '<div id="rvCalKpis" class="rv-cal-kpis"></div>' +
      '<div class="rv-cal-legend" aria-label="日历色块图例">' +
      '<span><i class="is-done"></i>已完工</span>' +
      '<span><i class="is-pending"></i>有作业待回顾</span>' +
      '<span><i class="is-partial"></i>已回顾部分完成</span>' +
      '<span><i class="is-blocked"></i>含受阻未完</span>' +
      '<span><i class="is-empty"></i>无作业</span></div>' +
      '<div class="rv-calendar"><div><div class="rv-day-grid" id="rvDayGrid"></div></div><div id="rvDayDetail" class="rv-day-detail"><h4>选择一个日期</h4><p class="wb-card-subtitle">点击有作业日期查看车号、工序与回顾明细。</p></div></div></div></section>';
    document.querySelectorAll('[data-rv-tab]').forEach(function (btn) { btn.onclick = function () { setTab(btn.getAttribute('data-rv-tab')); }; });
    $('rvTogglePlans').onclick = function () {
      this.setAttribute('aria-expanded', String(this.getAttribute('aria-expanded') !== 'true'));
    };
    $('rvRefreshPlans').onclick = onRefresh;
    $('rvJumpActions').onclick = onDetailClick;
    $('rvStatusFilter').onchange = filterChanged;
    $('rvDateFrom').onchange = filterChanged;
    $('rvDateTo').onchange = filterChanged;
    $('rvPlanSearch').oninput = filterChanged;
    $('rvResetFilters').onclick = function () {
      restoreFilters({});
      filterChanged();
    };
    $('rvPrevMonth').onclick = function () { state.month = shiftMonth(state.month, -1); $('rvMonth').value = state.month; loadCalendar(); };
    $('rvThisMonth').onclick = function () { state.month = currentMonth(); $('rvMonth').value = state.month; state.selectedDay = todayIso(); loadCalendar(); };
    $('rvNextMonth').onclick = function () { state.month = shiftMonth(state.month, 1); $('rvMonth').value = state.month; loadCalendar(); };
    $('rvMonth').onchange = function () { if (/^\d{4}-\d{2}$/.test(this.value)) { state.month = this.value; loadCalendar(); } };
    $('rvTrainFilter').onchange = function () { state.calendarTrain = this.value; state.selectedDay = ''; loadCalendar(); };
    $('rvCalKpis').addEventListener('click', function (event) {
      const chip = event.target.closest('[data-cal-train]');
      if (!chip) return;
      const t = chip.getAttribute('data-cal-train') || '';
      state.calendarTrain = state.calendarTrain === t ? '' : t;
      if ($('rvTrainFilter')) $('rvTrainFilter').value = state.calendarTrain;
      state.selectedDay = '';
      loadCalendar();
    });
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
      openPlan(btn.getAttribute('data-open-plan'), { reveal: true });
    });
    $('rvDetail').addEventListener('click', onDetailClick);
    $('rvDetail').addEventListener('change', onDetailChange);
    $('rvDetail').addEventListener('input', onDetailInput);
  }
  function planSortWeight(plan) {
    if (!plan) return 9;
    if (plan.status === 'confirmed') return 0;
    if (plan.status === 'reviewed') return 1;
    if (plan.status === 'withdrawn') return 2;
    return 1;
  }
  function comparePlansPendingFirst(a, b) {
    const wa = planSortWeight(a), wb = planSortWeight(b);
    if (wa !== wb) return wa - wb;
    return String(b.plan_date || '').localeCompare(String(a.plan_date || '')) ||
      String(b.created_at || '').localeCompare(String(a.created_at || ''));
  }
  function filters() {
    return { status: state.planStatusFilter, from: state.planDateFrom, to: state.planDateTo, q: state.planSearch };
  }
  function restoreFilters(p) {
    $('rvStatusFilter').value = p.status || 'active';
    if (!$('rvStatusFilter').value) $('rvStatusFilter').value = 'active';
    $('rvDateFrom').value = p.from || '';
    $('rvDateTo').value = p.to || '';
    $('rvPlanSearch').value = p.q || '';
    validDateRange();
  }
  function validDateRange() {
    const from = $('rvDateFrom'), to = $('rvDateTo');
    const invalid = Boolean(from.value && to.value && from.value > to.value);
    $('rvDateError').hidden = !invalid;
    [from, to].forEach(el => el.setAttribute('aria-invalid', String(invalid)));
    if (invalid) {
      $('rvResetFilters').disabled = false;
      $('rvResetFilters').title = '清空筛选条件';
    }
    return !invalid;
  }
  function filterChanged() {
    if (!validDateRange()) return;
    const previous = filters();
    readFilters();
    applyPlanFilter();
    if (currentId() && !isVisible(currentId())) {
      if (state.dirty || materialEdited() || state.extraInputs.rvWithdrawReason) {
        restoreFilters(previous);
        readFilters();
        applyPlanFilter();
        setMsg('筛选会隐藏当前计划。请先保存或放弃尚未提交的输入，再切换筛选。', 'warn');
        return;
      }
      clearSelection();
      setMsg('');
    }
    if (!currentId()) renderReview();
    renderPlanList();
    remember();
  }
  function readFilters() {
    state.planStatusFilter = $('rvStatusFilter').value;
    state.planDateFrom = $('rvDateFrom').value;
    state.planDateTo = $('rvDateTo').value;
    state.planSearch = $('rvPlanSearch').value;
  }
  function isVisible(id) {
    return state.plans.some(function (plan) { return plan.plan_id === id; });
  }
  function applyPlanFilter() {
    const mode = state.planStatusFilter || 'active';
    const from = String(state.planDateFrom || '').trim();
    const to = String(state.planDateTo || '').trim();
    const q = String(state.planSearch || '').trim().toLowerCase();
    state.plans = (state.allPlans || []).filter(function (p) {
      if (mode === 'active' && p.status === 'withdrawn') return false;
      if (mode === 'pending' && p.status !== 'confirmed') return false;
      if (mode === 'reviewed' && p.status !== 'reviewed') return false;
      if (mode === 'withdrawn' && p.status !== 'withdrawn') return false;
      const pdate = String(p.plan_date || '');
      if (from && pdate < from) return false;
      if (to && pdate > to) return false;
      if (q) {
        const hay = [p.display_name, p.plan_date, (p.train_ids || []).join(' '), p.plan_id].join(' ').toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    }).sort(comparePlansPendingFirst);
    const resetBtn = $('rvResetFilters');
    if (resetBtn) {
      const hasFilter = mode !== 'active' || Boolean(from) || Boolean(to) || Boolean(q);
      resetBtn.disabled = !hasFilter;
      resetBtn.title = hasFilter ? '清空状态、日期与搜索条件' : '当前未设置筛选条件';
    }
  }
  async function loadPlans() {
    try {
      const res = await WB.post('completion/plans', {});
      state.allPlans = (res.plans || []).slice().sort(comparePlansPendingFirst);
      applyPlanFilter();
      if (currentId() && !isVisible(currentId()) && !state.dirty) clearSelection();
      renderPlanList();
      remember();
      return true;
    } catch (err) {
      setMsg('读取已确认计划失败：' + err.message, 'error');
      if (!state.allPlans.length) {
        $('rvPlanSummary').textContent = '清单读取失败';
        $('rvPlanList').innerHTML = '<div class="wb-empty">请点击刷新重试。</div>';
      }
      return false;
    }
  }
  function renderPlanList() {
    const host = $('rvPlanList');
    if (!host) return;
    const summary = $('rvPlanSummary');
    if (summary) {
      const all = state.allPlans || [];
      const pendingAll = all.filter(function (p) { return p.status === 'confirmed'; }).length;
      const reviewedAll = all.filter(function (p) { return p.status === 'reviewed'; }).length;
      summary.textContent = '待回顾 ' + pendingAll + ' · 已回顾 ' + reviewedAll + ' · 当前显示 ' + state.plans.length + ' 条';
    }
    if (!state.plans.length) {
      host.innerHTML = '<div class="wb-empty">' + ((state.allPlans || []).length ? '当前筛选条件下没有匹配计划，可调整状态或日期范围。' : '尚无可回顾计划。请先在日常排产中心确认今日安排。') + '</div>';
      return;
    }
    host.innerHTML = state.plans.map(function (plan) {
      const active = state.detail && state.detail.plan && state.detail.plan.plan_id === plan.plan_id;
      const isPending = plan.status === 'confirmed';
      const badgeCls = plan.has_draft ? 'is-warn' : plan.status === 'reviewed' ? 'is-ok' : isPending ? 'is-warn' : '';
      const statusText = plan.status === 'withdrawn' ? '已撤回' : plan.has_draft ? (isPending ? '回顾草稿' : '更正草稿') : isPending ? '待回顾' : '已回顾';
      return '<button type="button" class="rv-plan-btn' + (active ? ' is-active' : '') + (isPending ? ' is-pending' : '') + '" data-plan-id="' + esc(plan.plan_id) + '">' +
        '<div class="rv-plan-top"><strong>' + esc(plan.display_name || plan.plan_id) + '</strong><span class="wb-badge ' + badgeCls + '">' + esc(statusText) + '</span></div>' +
        '<small>' + esc(plan.plan_date || '') + ' · Rev ' + esc(plan.revision || 1) + (readonlyReason(plan) ? ' · 只读' : '') + '</small></button>';
    }).join('');
  }
  async function openPlan(planId, options) {
    if (!planId || state.busy) return false;
    if (currentId() === planId && !options?.refresh) return true;
    if (!await preserveBeforeSwitch()) return false;
    if (options?.reveal && !isVisible(planId)) {
      const target = state.allPlans.find(function (p) { return p.plan_id === planId; });
      if (target) {
        restoreFilters({ status: target.status === 'withdrawn' ? 'withdrawn' : 'active' });
        filterChanged();
      }
    }
    if (!isVisible(planId)) {
      clearSelection();
      renderPlanList();
      remember();
      setMsg('未找到指定计划，请从清单重新选择。', 'warn');
      return false;
    }
    setBusy(true);
    setMsg('正在读取计划回顾明细…', 'info');
    try {
      const detail = await WB.post('completion/detail', { plan_id: planId });
      if (!detail.plan || detail.plan.plan_id !== planId) throw new Error('返回明细与所选计划不一致，请刷新后重试。');
      state.detail = detail;
      $('rvTogglePlans').setAttribute('aria-expanded', 'false');
      state.draft = buildDraft(detail);
      state.openPackages = new Set();
      setDirty(false);
      clearFuture();
      renderReview();
      renderPlanList();
      remember();
      const list = $('rvPlanList'), active = list.querySelector('.is-active');
      if (active) {
        const parentRect = list.getBoundingClientRect(), rect = active.getBoundingClientRect();
        if (rect.top < parentRect.top || rect.bottom > parentRect.bottom) list.scrollTop += rect.top - parentRect.top;
      }
      setMsg(state.tab === 'review' ? '已载入 ' + ((detail.plan || {}).display_name || planId) + '，版本 Rev ' + ((detail.plan || {}).revision || 1) + '。' : '', 'ok');
      return true;
    } catch (err) {
      clearSelection();
      renderPlanList();
      remember();
      setMsg('读取计划明细失败：' + err.message, 'error');
      return false;
    } finally { setBusy(false); }
  }
  function buildDraft(detail) {
    const review = detail.review || {};
    const savedProd = new Map();
    (review.production || []).forEach(function (row) { savedProd.set(row.assignment_id + '::' + row.car, row.status || ''); });
    const savedDel = new Map();
    (review.deliveries || []).forEach(function (row) {
      savedDel.set(String(row.allocation_id), { delivered_qty: numText(row.delivered_qty), received_qty: numText(row.received_qty), status: row.status || '', quantityEdited: true });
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
    return { actual_date: review.actual_date || detail.plan.plan_date || todayIso(), reason: review.reason || '',
      operations: operations, deliveries: deliveries, editing: detail.plan.status === 'reviewed' && !review.confirmed };
  }
  function reviewCounts() {
    let total = 0, done = 0, blocked = 0, returning = 0, blank = 0;
    (state.draft ? state.draft.operations : []).forEach(function (op) {
      (op.cars || []).forEach(function (car) {
        total += 1;
        const st = op.statuses[String(car)];
        if (st === 'completed') done += 1;
        else if (!st) blank += 1;
        else {
          returning += 1;
          if (st === 'blocked') blocked += 1;
        }
      });
    });
    return { total: total, done: done, blocked: blocked, returning: returning, blank: blank };
  }
  function unrecorded(row) {
    // A manually entered zero is also an explicit decision. Never replace it in a batch.
    return !row.status && !row.quantityEdited && !Number(row.delivered_qty) && !Number(row.received_qty);
  }
  function deliveredInFull(row) {
    return row.status === 'delivered' && Number(row.planned_qty) > 0 && Number(row.delivered_qty) === Number(row.planned_qty);
  }
  function signedInFull(row) {
    return deliveredInFull(row) && Number(row.received_qty) === Number(row.planned_qty);
  }
  function groupDeliveriesIntoPackages(deliveries) {
    const map = new Map();
    (deliveries || []).forEach(function (row) {
      const name = row.package_name || row.l2_name || '独立配送物料包';
      const key = row.package_key || ((row.train_id || '') + '::' + name);
      if (!map.has(key)) {
        map.set(key, { key: key, train_id: row.train_id || '', name: name, l2Names: [], items: [] });
      }
      const pkg = map.get(key);
      if (row.l2_name && !pkg.l2Names.includes(row.l2_name)) pkg.l2Names.push(row.l2_name);
      pkg.items.push(row);
    });
    return [...map.values()].map(function (pkg) {
      const total = pkg.items.length;
      const delivered = pkg.items.filter(deliveredInFull).length;
      const signed = pkg.items.filter(signedInFull).length;
      const unset = pkg.items.filter(unrecorded).length;
      const allDelivered = delivered === total;
      const allSigned = signed === total;
      const statusLabel = allSigned ? '整包已送达并签收' : unset === total ? '待确认' :
        (allDelivered ? '整包已送达' : '已送达 ' + delivered + '/' + total) + ' · 足额签收 ' + signed + '/' + total;
      return Object.assign(pkg, { delivered, signed, unset, allDelivered, allSigned, statusLabel,
        badgeCls: allSigned ? 'is-ok' : unset === total ? '' : 'is-warn' });
    });
  }
  function statusOptions(map, current, disabled) {
    return '<option value="">未回顾</option>' + Object.keys(map).map(function (key) {
      return '<option value="' + key + '"' + (current === key ? ' selected' : '') + '>' + esc(map[key]) + '</option>';
    }).join('');
  }
  function deliverySummary(packages) {
    const done = packages.filter(function (p) { return p.allDelivered; }).length;
    const signed = packages.filter(function (p) { return p.allSigned; }).length;
    const available = packages.reduce(function (n, p) { return n + p.unset; }, 0);
    return '共 ' + packages.length + ' 包 · 整包送达 ' + done + ' · 整包签收 ' + signed +
      ' · 批量仅填 ' + available + ' 条空白明细，单选“已送达”不代签。';
  }
  function deliveryActions(available, locked, key) {
    const single = key !== undefined;
    const scope = single ? '整包' : '全部物料包';
    const attrs = (single ? ' data-pkg="' + esc(key) + '"' : '') +
      (locked || !available ? ' disabled' : '') + ' title="' +
      (locked ? '当前为只读' : available ? '仅填写 ' + available + ' 条空白明细，保留已录状态和数量' : '没有空白明细，已录数量与状态请展开逐项调整') + '"';
    return '<button type="button" class="wb-btn wb-btn-sm wb-btn-primary" data-act="' +
      (single ? 'pkg-delivered' : 'delivery-all-ok') + '"' + attrs + '>' + scope + '送达</button>' +
      '<button type="button" class="wb-btn wb-btn-sm" data-act="' +
      (single ? 'pkg-sign' : 'delivery-all-sign') + '"' + attrs + '>' + scope + '送达并签收</button>' +
      (single ? '<button type="button" class="wb-btn wb-btn-sm wb-btn-ghost" data-act="pkg-pending"' + attrs + '>整包待配</button>' : '');
  }
  function updateDeliverySummary() {
    const packages = groupDeliveriesIntoPackages(state.draft.deliveries);
    $('rvDeliverySummary').textContent = deliverySummary(packages);
    $('rvDeliveryActions').innerHTML = deliveryActions(state.draft.deliveries.filter(unrecorded).length, false);
    $('rvDetail').querySelectorAll('[data-pkg-card]').forEach(function (card, i) {
      const pkg = packages[i];
      card.classList.toggle('is-done', pkg.allSigned);
      const badge = card.querySelector('[data-pkg-status]');
      badge.textContent = pkg.statusLabel;
      badge.className = 'wb-badge ' + pkg.badgeCls;
      card.querySelector('[data-pkg-actions]').innerHTML = deliveryActions(pkg.unset, false, pkg.key);
    });
  }
  function effectiveSummary(detail) {
    const effective = detail.effective_review || (detail.review?.confirmed && detail.review);
    if (!effective) return '<div class="wb-alert is-warn">当前为更正草稿，正式确认后才会更新原实绩。</div>';
    const rows = effective.production || [], deliveries = effective.deliveries || [];
    const completed = rows.filter(function (p) { return p.status === 'completed'; }).length;
    const ops = new Map(detail.operations.map(function (op) { return [op.assignment_id, op.display_name || op.name]; }));
    const materials = new Map(detail.deliveries.map(function (r) { return [r.allocation_id, r.name]; }));
    return '<details class="wb-alert is-info"><summary>更正草稿尚未生效 · 查看当前生效的 v' + esc(effective.version || '—') +
      '（' + esc(effective.actual_date) + '，工序车厢已完成 ' + completed + '/' + rows.length + '）</summary>' +
      '<p>正式确认更正后才会更新月历和待办池。原说明为“' + esc(effective.reason || '无') + '”。</p><ul>' +
      rows.map(function (r) { return '<li>' + esc(ops.get(r.assignment_id) || r.assignment_id) + ' · ' + esc(r.car) + '厢 · ' + esc(PRODUCTION[r.status]) + '</li>'; }).join('') +
      deliveries.map(function (r) { return '<li>' + esc(materials.get(r.allocation_id) || r.allocation_id) + ' · ' + esc(DELIVERY[r.status]) +
        ' · 送达 ' + esc(r.delivered_qty) + ' · 签收 ' + esc(r.received_qty) + '</li>'; }).join('') + '</ul></details>';
  }
  function renderReview() {
    const host = $('rvDetail');
    if (!host) return;
    const jump = $('rvJumpActions');
    jump.hidden = true;
    $('rvReviewPanel').classList.toggle('has-plan', Boolean(state.detail && state.draft));
    if (!state.detail || !state.draft) {
      host.innerHTML = '<div class="wb-empty">' + (state.plans.length ? '请从当前清单中选择计划，再登记或查看实绩。' : '当前没有匹配计划，请调整筛选条件或先确认排产。') + '</div>';
      return;
    }
    const detail = state.detail, draft = state.draft, plan = detail.plan || {}, review = detail.review || {};
    const confirmed = Boolean(review.confirmed);
    const readOnly = readonlyReason(plan);
    const locked = Boolean(readOnly) || (confirmed && !draft.editing);
    jump.hidden = Boolean(readOnly);
    jump.textContent = locked ? '前往更正' : '前往暂存与确认';
    jump.title = plan.display_name || plan.plan_id;
    const counts = reviewCounts();
    const packages = groupDeliveriesIntoPackages(draft.deliveries);
    const status = plan.status === 'withdrawn' ? '已撤回' : draft.editing ? '更正草稿' :
      confirmed ? '已确认回顾' : review.version ? '回顾草稿' : '待回顾';
    const focus = document.activeElement;
    const focusKey = focus && host.contains(focus) ? Array.from(focus.attributes).filter(function (a) {
      return a.name.startsWith('data-');
    }).map(function (a) { return '[' + a.name + '="' + CSS.escape(a.value) + '"]'; }).join('') : '';
    const materialOptions = [...new Map([...(detail.deliveries || []), ...(detail.unresolved_materials || [])].map(function (m) {
      return [m.requirement_id || m.id, m];
    })).values()].map(function (m) {
      return '<option value="' + esc(m.requirement_id || m.id) + '">' + esc(WB.formatMaterialItem({ name: m.name, code: m.code, qty: m.planned_qty || m.required_qty, unit: m.unit }).text) + '</option>';
    }).join('');
    const operationRows = draft.operations.map(function (op) {
      const cars = op.cars || [];
      const blank = cars.filter(function (c) { return !op.statuses[String(c)]; }).length;
      const attrs = (locked || !blank ? ' disabled' : '') + ' title="' +
        (locked ? '当前为只读' : blank ? '仅标记 ' + blank + ' 个未回顾车厢，保留已填状态' : '没有未回顾的车厢，可逐厢更改已填状态') + '"';
      const returnCars = cars.filter(function (c) { const st = op.statuses[String(c)]; return st && st !== 'completed'; });
      return '<tr><td><strong>' + esc(op.display_name || op.name) + '</strong><div class="ops-proc-sub">H' + esc(op.start_hour) + '–H' + esc(op.end_hour) + ' · ' + esc(op.source_label || '') + '</div></td>' +
        '<td><div class="rv-car-status">' + cars.map(function (car) {
          return '<label>' + esc(car) + '厢<select data-op="' + esc(op.assignment_id) + '" data-car="' + esc(car) + '"' + (locked ? ' disabled' : '') + '>' + statusOptions(PRODUCTION, op.statuses[String(car)], locked) + '</select></label>';
        }).join('') + '</div>' +
        (returnCars.length ? '<div class="rv-return-hint">' + (confirmed && !draft.editing ? '已返还待办池：' : '提交确认后将自动返还待办池：') + esc(returnCars.join('/') + '厢') + '</div>' : '') + '</td>' +
        '<td><div class="wb-inline-actions"><button type="button" class="wb-btn wb-btn-sm" data-act="op-complete" data-op="' + esc(op.assignment_id) + '"' + attrs + '>剩余标为完成</button>' +
        '<button type="button" class="wb-btn wb-btn-sm wb-btn-ghost" data-act="op-return" data-op="' + esc(op.assignment_id) + '"' + attrs + '>未回顾标未开始</button></div></td>' +
        '<td><input class="wb-input" data-op-note="' + esc(op.assignment_id) + '" value="' + esc(op.note || '') + '" placeholder="工序备注（汇总到回顾说明）"' + (locked ? ' disabled' : '') + '></td></tr>';
    }).join('');
    const packageHtml = packages.length
      ? '<div class="rv-pkg-list">' + packages.map(function (pkg) {
          const isOpen = state.openPackages.has(pkg.key);
          const itemRows = pkg.items.map(function (row) {
            return '<tr data-allocation="' + esc(row.allocation_id) + '"><td class="rv-material">' + esc(WB.formatMaterialItem({ name: row.name, code: row.code, qty: row.planned_qty, unit: row.unit }).text) + '</td>' +
              '<td data-label="计划数量">' + esc(fmtQty(row.planned_qty)) + ' ' + esc(row.unit || '') + '</td>' +
              '<td data-label="累计送达"><input class="wb-input rv-qty" aria-label="累计送达" data-delivery="' + esc(row.allocation_id) + '" data-field="delivered_qty" inputmode="decimal" value="' + esc(row.delivered_qty) + '"' + (locked ? ' disabled' : '') + '></td>' +
              '<td data-label="累计签收"><input class="wb-input rv-qty" aria-label="累计签收" data-delivery="' + esc(row.allocation_id) + '" data-field="received_qty" inputmode="decimal" value="' + esc(row.received_qty) + '"' + (locked ? ' disabled' : '') + '></td>' +
              '<td data-label="配送状态"><select class="wb-select" aria-label="配送状态" data-delivery="' + esc(row.allocation_id) + '" data-field="status"' + (locked ? ' disabled' : '') + '>' + statusOptions(DELIVERY, row.status, locked) + '</select></td></tr>';
          }).join('');
          return '<article class="rv-pkg-card' + (pkg.allSigned ? ' is-done' : '') + '" data-pkg-card="' + esc(pkg.key) + '">' +
            '<div class="rv-pkg-head"><div class="rv-pkg-info"><strong>' + esc((pkg.train_id ? pkg.train_id + '车 · ' : '') + pkg.name) + '</strong>' +
            '<div class="ops-meta"><span class="wb-badge">' + pkg.items.length + ' 项物料</span><span data-pkg-status class="wb-badge ' + pkg.badgeCls + '">' + esc(pkg.statusLabel) + '</span>' +
            (pkg.l2Names.length ? '<span class="ops-proc-sub">' + esc(pkg.l2Names.join(' / ')) + '</span>' : '') + '</div></div>' +
            '<div class="wb-inline-actions" data-pkg-actions>' + deliveryActions(pkg.unset, locked, pkg.key) + '</div></div>' +
            '<details class="rv-pkg-details" data-pkg-details="' + esc(pkg.key) + '"' + (isOpen ? ' open' : '') + '><summary>展开 ' + pkg.items.length + ' 条物料明细（欠料或部分送达时可逐项调整）</summary>' +
            '<div class="wb-table-wrap ops-table-region" tabindex="0" role="region" aria-label="' + esc(pkg.name) + '物料明细" style="margin-top:8px"><table class="wb-table rv-table"><thead><tr><th>物料</th><th>计划数量</th><th>累计送达</th><th>累计签收</th><th>配送状态</th></tr></thead><tbody>' +
            itemRows + '</tbody></table></div></details></article>';
        }).join('') + '</div>'
      : '<div class="wb-empty">本计划没有配送明细；无配送的生产工序仍可回顾。</div>';
    const unresolved = (detail.unresolved_materials || []).map(function (m) {
      return '<li>' + esc(WB.formatMaterialItem({ name: m.name, code: m.code, qty: m.required_qty, unit: m.unit }).text) + ' · 数量或单位待补齐</li>';
    }).join('');
    const withdrawal = plan.status === 'withdrawn' && (detail.history || []).find(entry => entry.kind === 'plan_withdrawn');
    host.innerHTML = '<div class="rv-head"><div><h3>' + esc(plan.plan_date || '') + ' · 实绩回顾</h3><p>' + esc(plan.display_name || plan.plan_id) + '</p></div>' +
      '<div class="ops-meta"><span class="wb-badge ' + (confirmed && !draft.editing ? 'is-ok' : 'is-warn') + '">' + status + '</span><span class="wb-badge">Rev ' + esc(plan.revision || 1) + '</span><span class="wb-badge">回顾 v' + esc(review.version || 0) + '</span></div></div>' +
      (readOnly ? '<div class="wb-alert is-warn">' + esc(readOnly) + '</div>' :
        locked ? '<div class="wb-alert is-info">该计划已确认回顾，当前为只读。需要修改请点击“更正本次回顾”。</div>' : '') +
      (withdrawal ? '<p class="wb-alert is-info">撤回时间（北京时间） ' + esc(WB.dateText(withdrawal.created_at)) +
        '<br>撤回原因 ' + esc(withdrawal.payload?.reason || '未记录') + '</p>' : '') +
      (readOnly ? '' : '<div class="rv-actions">' + (locked ? '<button type="button" class="wb-btn" data-act="correct">更正本次回顾</button>' :
        '<button type="button" class="wb-btn" data-act="save">暂存回顾草稿</button>' +
        '<button type="button" class="wb-btn wb-btn-primary" data-act="confirm">' + (draft.editing ? '正式确认更正' : '正式确认实绩') + '</button>' +
        '<button type="button" class="wb-btn wb-btn-ghost" data-act="discard">放弃未保存修改</button>') + '</div>') +
      (draft.editing ? effectiveSummary(detail) : '') +
      '<div class="wb-grid-2"><label class="wb-field"><span class="wb-label">实际完成日期</span><input id="rvActualDate" class="wb-input" type="date" value="' + esc(draft.actual_date) + '"' + (locked ? ' disabled' : '') + '></label>' +
      '<label class="wb-field"><span class="wb-label">' + (draft.editing ? '更正原因（确认更正时必填）' : '回顾说明 / 未完成原因（未完成或欠料时必填）') + '</span><textarea rows="2" id="rvReason" class="wb-input" placeholder="如：2厢转向架配件未到，其余完成"' + (locked ? ' disabled' : '') + '>' + esc(draft.reason) + '</textarea></label></div>' +
      '<div class="wb-card-header" style="margin-top:12px"><div><h4 class="wb-card-title">生产工序实绩</h4><p class="wb-card-subtitle">完成 ' + counts.done + '/' + counts.total + ' 个工序车厢 · ' + (confirmed && !draft.editing ? '已返还待办 ' : '确认后返还待办 ') + counts.returning + '（含受阻 ' + counts.blocked + '）· 未回顾 ' + counts.blank + '。批量操作仅填未回顾项。</p></div>' +
      '<div class="wb-inline-actions"><button type="button" class="wb-btn wb-btn-sm" data-act="ops-all-complete"' + (locked || !counts.blank ? ' disabled' : '') + ' title="' + (locked ? '当前为只读' : counts.blank ? '保留已填状态' : '没有未回顾的车厢') + '">未回顾全部完成（' + counts.blank + '）</button></div></div>' +
      '<div class="wb-table-wrap ops-table-region" tabindex="0" role="region" aria-label="生产工序实绩"><table class="wb-table rv-table"><thead><tr><th>工序 / 时段</th><th>逐车厢回顾状态</th><th>快捷操作</th><th>工序备注</th></tr></thead><tbody>' + (operationRows || '<tr><td colspan="4">本计划没有可回顾的生产工序。</td></tr>') + '</tbody></table></div>' +
      '<div class="wb-card-header" style="margin-top:14px"><div><h4 class="wb-card-title">配送实绩</h4><p class="wb-card-subtitle" id="rvDeliverySummary">' + deliverySummary(packages) + '</p></div>' +
      '<div class="wb-inline-actions" id="rvDeliveryActions">' + deliveryActions(draft.deliveries.filter(unrecorded).length, locked) + '</div></div>' +
      packageHtml +
      (readOnly ? '' : '<div class="rv-actions rv-plan-actions">' +
        '<button type="button" class="wb-btn" data-act="jump-actions">返回回顾操作 ↑</button>' +
      '<button type="button" class="wb-btn" data-act="edit-plan">调整日期/名称</button>' +
      (review.version || confirmed || plan.status !== 'confirmed' ? '' : '<input id="rvWithdrawReason" class="wb-input" style="max-width:170px" placeholder="撤回原因">') +
      '<button type="button" class="wb-btn" data-act="withdraw"' +
      (review.version || confirmed || plan.status !== 'confirmed' ? ' disabled title="已有回顾记录或不是待回顾计划，不能撤回原计划"' : '') + '>撤回计划</button>' +
      '<button type="button" class="wb-btn wb-btn-danger" data-act="delete-plan" title="彻底删除该计划记录并释放车厢回待办池">删除计划</button></div>' +
      '<details class="ops-section" style="padding-left:0;padding-right:0"><summary><strong>欠料 / 补送 / 单位补齐登记</strong></summary>' +
      (unresolved ? '<div class="wb-alert is-warn"><strong>缺数量或单位的物料：</strong><ul>' + unresolved + '</ul></div>' : '') +
      '<div class="ops-source-row"><label>物料<select id="rvMaterialReq" class="wb-select">' + materialOptions + '</select></label>' +
      '<label>处理方式<select id="rvMaterialAction" class="wb-select"><option value="supplement">调整需求（补送/退回）</option><option value="dispatch">登记补送配送</option><option value="resolve">补齐数量与单位</option></select></label></div>' +
      '<div class="ops-source-row"><label>调整量 / 数量<input id="rvMaterialQty" class="wb-input" inputmode="decimal" placeholder="调整量可填负数；补送填正数"></label>' +
      '<label>单位<input id="rvMaterialUnit" class="wb-input" placeholder="如 件 / 套"></label>' +
      '<label>补送日期<input id="rvMaterialDate" class="wb-input" type="date" value="' + esc(todayIso()) + '"></label></div>' +
      '<div class="ops-source-row"><label style="flex:1 1 100%">登记原因<input id="rvMaterialReason" class="wb-input" placeholder="欠料、补送或单位核对依据（必填）"></label>' +
      '<button type="button" class="wb-btn wb-btn-primary" data-act="material">提交物料登记</button>' +
      '<button type="button" class="wb-btn" data-act="clear-material">清空物料登记</button></div></details>');
    Object.keys(state.extraInputs).forEach(function (id) { if ($(id)) $(id).value = state.extraInputs[id]; });
    if (materialEdited() && $('rvMaterialReq')) $('rvMaterialReq').closest('details').open = true;
    host.querySelectorAll('details[data-pkg-details]').forEach(function (det) {
      det.addEventListener('toggle', function () {
        const key = det.getAttribute('data-pkg-details');
        if (det.open) state.openPackages.add(key); else state.openPackages.delete(key);
      });
    });
    if (focusKey) host.querySelector(focusKey)?.focus({ preventScroll: true });
  }
  function applyPackageStatus(pkgKey, mode) {
    if (!state.draft) return;
    let touched = 0;
    state.draft.deliveries.forEach(function (row) {
      const name = row.package_name || row.l2_name || '独立配送物料包';
      const key = row.package_key || ((row.train_id || '') + '::' + name);
      if ((pkgKey && key !== pkgKey) || !unrecorded(row)) return;
      if (mode === 'delivered' || mode === 'signed') {
        row.delivered_qty = numText(row.planned_qty);
        row.received_qty = mode === 'signed' ? numText(row.planned_qty) : '0';
        row.status = 'delivered';
      } else {
        row.delivered_qty = '0';
        row.received_qty = '0';
        row.status = 'pending';
      }
      touched += 1;
    });
    if (touched > 0) {
      setDirty(true);
      renderReview();
      const action = mode === 'signed' ? '送达并签收' : mode === 'delivered' ? '已送达，未代签' : '待配送';
      WB.toast('已将 ' + touched + ' 条空白明细标为' + action + '，已填项保持不变。', 'ok');
    }
  }
  async function onDetailClick(event) {
    const target = event.target.closest('[data-act]');
    if (!target || target.disabled || state.busy || !state.detail || readonlyReason(state.detail.plan)) return;
    const act = target.getAttribute('data-act');
    if (act === 'jump-actions') {
      const actions = $('rvDetail').querySelector('.rv-actions');
      actions.scrollIntoView({ block: 'center' });
      actions.querySelector('button').focus({ preventScroll: true });
    } else if (act === 'clear-material') {
      Object.keys(state.extraInputs).forEach(function (id) {
        if (id.startsWith('rvMaterial')) delete state.extraInputs[id];
      });
      syncDirty();
      renderReview();
      $('rvMaterialReq').closest('details').open = true;
      $('rvMaterialReq').focus({ preventScroll: true });
    } else if (act === 'save') submitReview(false);
    else if (act === 'confirm') submitReview(true);
    else if (act === 'correct') {
      state.draft.editing = true;
      state.draft.reason = '';
      renderReview();
      $('rvReason').focus();
    } else if (act === 'discard') {
      if (!(state.dirty || materialEdited() || state.extraInputs.rvWithdrawReason) ||
          await WB.confirmDialog({ title: '放弃未保存修改？', message: '将清空未提交的物料登记和撤回原因，回顾恢复到上次暂存或正式确认的版本。', confirmText: '放弃修改', danger: true })) onDiscard();
    } else if (['withdraw', 'edit-plan', 'delete-plan', 'material'].includes(act)) {
      if ((act !== 'material' && materialEdited()) || (act !== 'withdraw' && state.extraInputs.rvWithdrawReason)) {
        WB.toast('请先提交或清空物料登记和撤回原因。', 'warn');
        return;
      }
      if (state.dirty) {
        WB.toast('回顾有未保存修改，请先暂存或放弃修改。', 'warn');
        return;
      }
      setBusy(true);
      try {
        if (act === 'withdraw') await withdrawPlan();
        else if (act === 'edit-plan') await editPlanMeta();
        else if (act === 'delete-plan') await deletePlan();
        else await submitMaterial();
      } finally { setBusy(false); }
    } else if (act === 'ops-all-complete' || act === 'op-complete' || act === 'op-return') {
      const returning = act === 'op-return';
      let touched = 0;
      state.draft.operations.forEach(function (op) {
        if (act !== 'ops-all-complete' && op.assignment_id !== target.getAttribute('data-op')) return;
        (op.cars || []).forEach(function (car) {
          if (op.statuses[String(car)]) return;
          op.statuses[String(car)] = returning ? 'not_started' : 'completed';
          touched += 1;
        });
      });
      if (!touched) return;
      setDirty(true);
      renderReview();
      WB.toast('已将 ' + touched + ' 个未回顾车厢标为' + (returning ? '未开始，正式确认后返还待办池。' : '完成。'), 'ok');
    } else if (act === 'delivery-all-ok') {
      applyPackageStatus('', 'delivered');
    } else if (act === 'delivery-all-sign' || act === 'pkg-sign') {
      applyPackageStatus(target.getAttribute('data-pkg'), 'signed');
    } else if (act === 'pkg-delivered') {
      applyPackageStatus(target.getAttribute('data-pkg'), 'delivered');
    } else if (act === 'pkg-pending') {
      applyPackageStatus(target.getAttribute('data-pkg'), 'pending');
    }
  }
  function onDetailChange(event) {
    const opId = event.target.getAttribute('data-op');
    const car = event.target.getAttribute('data-car');
    const allocation = event.target.getAttribute('data-delivery');
    const field = event.target.getAttribute('data-field');
    if (opId && car) {
      const op = state.draft.operations.find(function (item) { return item.assignment_id === opId; });
      if (op) { op.statuses[String(car)] = event.target.value; setDirty(true); renderReview(); }
    } else if (allocation && field === 'status') {
      const row = state.draft.deliveries.find(function (item) { return String(item.allocation_id) === String(allocation); });
      if (row) {
        row.status = event.target.value;
        if (row.status === 'delivered') {
          if (!row.quantityEdited && !Number(row.delivered_qty)) row.delivered_qty = numText(row.planned_qty);
          if (!row.quantityEdited && !numText(row.received_qty)) row.received_qty = '0';
        } else if (row.status === 'pending' || row.status === 'failed') {
          if (!String(row.delivered_qty ?? '').trim()) row.delivered_qty = '0';
          if (!String(row.received_qty ?? '').trim()) row.received_qty = '0';
        }
        setDirty(true);
        renderReview();
      }
    } else if (event.target.id === 'rvActualDate') {
      state.draft.actual_date = event.target.value; setDirty(true); clearFuture();
    }
  }
  function onDetailInput(event) {
    const id = event.target.id;
    if (id.startsWith('rvMaterial') || id === 'rvWithdrawReason') {
      const value = event.target.value;
      if (value) state.extraInputs[id] = value;
      else delete state.extraInputs[id];
      syncDirty();
      return;
    }
    const opId = event.target.getAttribute('data-op-note');
    const allocation = event.target.getAttribute('data-delivery');
    const field = event.target.getAttribute('data-field');
    if (opId) {
      const op = state.draft.operations.find(function (item) { return item.assignment_id === opId; });
      if (op) { op.note = event.target.value; setDirty(true); }
    } else if (allocation && field && field !== 'status') {
      const row = state.draft.deliveries.find(function (item) { return String(item.allocation_id) === String(allocation); });
      if (row) {
        row[field] = event.target.value;
        row.quantityEdited = true;
        setDirty(true);
        updateDeliverySummary();
      }
    } else if (event.target.id === 'rvReason') { state.draft.reason = event.target.value; setDirty(true); }
    else if (event.target.id === 'rvActualDate') { state.draft.actual_date = event.target.value; setDirty(true); clearFuture(); }
  }
  function combinedReason() {
    // Saved operation notes already live in the reason. Avoid appending a second copy.
    const reason = String(state.draft.reason || '').trim();
    const existing = new Set(reason.split(/\r?\n/).map(function (line) { return line.trim(); }));
    const notes = [];
    state.draft.operations.forEach(function (op) {
      if (!String(op.note || '').trim()) return;
      const line = (op.display_name || op.name) + '：' + op.note.trim();
      if (!existing.has(line)) notes.push(line);
      existing.add(line);
    });
    return [reason].concat(notes).filter(Boolean).join('\n');
  }
  function collectPayload() {
    const production = [];
    state.draft.operations.forEach(function (op) {
      (op.cars || []).forEach(function (car) {
        const st = op.statuses[String(car)];
        if (st) production.push({ assignment_id: op.assignment_id, car: car, status: st });
      });
    });
    const deliveries = state.draft.deliveries.filter(function (row) { return !unrecorded(row); }).map(function (row) {
      return { allocation_id: row.allocation_id, delivered_qty: String(row.delivered_qty ?? '').trim(), received_qty: String(row.received_qty ?? '').trim(), status: row.status };
    });
    return { plan_id: state.detail.plan.plan_id, base_version: (state.detail.review || {}).version || 0, request_id: WB.uuid(),
      actual_date: state.draft.actual_date || todayIso(), reason: combinedReason(), production: production, deliveries: deliveries };
  }
  function validateReview(confirm) {
    const draft = state.draft;
    if (state.extraInputs.rvWithdrawReason) return '请先清空撤回原因。保存回顾后将不能撤回计划。';
    if (confirm && materialEdited()) return '请先提交或清空物料登记。需要保留当前回顾时可先暂存。';
    if (!draft.actual_date) return '请填写实际完成日期。';
    if (!confirm) return '';
    if (draft.editing && !String(draft.reason || '').trim()) return '更正已确认回顾必须填写更正原因。';
    for (const row of draft.deliveries) {
      const planned = Number(row.planned_qty);
      const delivered = String(row.delivered_qty ?? '').trim();
      const received = String(row.received_qty ?? '').trim();
      const d = delivered === '' ? null : Number(delivered);
      const r = received === '' ? null : Number(received);
      if (row.status && (d === null || r === null || !Number.isFinite(d) || !Number.isFinite(r))) return '配送“' + (row.name || row.allocation_id) + '”已选状态，请填写送达和签收数量（没有可填 0）。';
      if ((d !== null && (!Number.isFinite(d) || d < 0)) || (r !== null && (!Number.isFinite(r) || r < 0))) return '送达、签收数量须为非负数。';
      if (d !== null && r !== null && r > d) return '签收数量不能大于送达数量。';
      if (d !== null && d > planned) return '送达数量不能超过本次计划数量。';
      if (row.status === 'delivered' && d !== planned) return '“已送达”要求累计送达等于本次计划数量 ' + planned + '。';
    }
    const missing = [];
    draft.operations.forEach(function (op) { (op.cars || []).forEach(function (car) { if (!op.statuses[String(car)]) missing.push(op.name + ' ' + car + '厢'); }); });
    if (missing.length) return '还有 ' + missing.length + ' 个工序车厢未回顾（如 ' + missing[0] + '），请逐项选择状态。';
    if (draft.deliveries.some(function (row) { return !row.status; })) return '还有配送明细未选择状态，请逐项回顾。';
    const unfinished = draft.operations.some(function (op) { return Object.values(op.statuses).some(function (s) { return s !== 'completed'; }); }) || draft.deliveries.some(function (row) { return row.status !== 'delivered'; });
    if (unfinished && !combinedReason()) return '存在未完成或欠料项，请在“回顾说明 / 未完成原因”中说明。';
    return '';
  }
  async function submitReview(confirm) {
    if (state.busy || !state.detail || readonlyReason(state.detail.plan)) return false;
    const problem = validateReview(confirm);
    if (problem) { setMsg(problem, 'error'); WB.toast(problem, 'error'); return false; }
    if (confirm) {
      const counts = reviewCounts();
      const packages = groupDeliveriesIntoPackages(state.draft.deliveries);
      const pkgDone = packages.filter(function (p) { return p.allDelivered; }).length;
      const returnNote = counts.returning
        ? ('\n未完成 ' + counts.returning + ' 个工序车厢（进行中/受阻/未开始）将在确认后自动返还待办池，便于后续重新排产。')
        : '';
      const ok = await WB.confirmDialog({
        title: state.draft.editing ? '正式确认更正？' : '正式确认实绩？',
        message: '计划 ' + (state.detail.plan.display_name || '') + '\n实际日期 ' + state.draft.actual_date +
          '\n工序完成 ' + counts.done + '/' + counts.total + ' 个车厢，物料包送达 ' + pkgDone + '/' + packages.length +
          ' 包，足额签收 ' + packages.filter(function (p) { return p.allSigned; }).length + ' 包。' + returnNote +
          '\n确认后写入正式记录，后续更正需填写原因。',
        confirmText: '确认并生效',
      });
      if (!ok) return false;
    }
    setBusy(true);
    setMsg(confirm ? '正在确认实绩…' : '正在暂存回顾草稿…', 'info');
    try {
      const res = await WB.post(confirm ? 'completion/confirm' : 'completion/save', collectPayload());
      state.detail = res;
      state.draft = buildDraft(res);
      setDirty(false);
      clearFuture(); renderReview();
      const returned = Array.isArray(res.returned_to_backlog) ? res.returned_to_backlog : [];
      const returnedCars = returned.reduce(function (n, item) { return n + ((item.cars || []).length); }, 0);
      if (confirm) {
        setMsg(
          '实绩已确认生效，回顾版本 v' + ((res.review || {}).version || '—') +
          (returned.length ? ('；其中 ' + returned.length + ' 道未完成工序（共 ' + returnedCars + ' 个车厢）已自动返还待办池。') : '；本计划工序已全部完成。'),
          'ok'
        );
        WB.emit('review-confirmed', res);
      } else {
        setMsg('回顾草稿已暂存，版本 v' + ((res.review || {}).version || '—') + '。', 'ok');
      }
      await loadPlans();
      invalidateCalendar();
      return true;
    } catch (err) {
      if (err.code === 'FUTURE_ACTUAL_FORBIDDEN') {
        showFuture('当前为' + (WB.state.env_mode_label || '试运行/正式生产环境') + '，禁止提前确认未来日期的完工实绩。' + (err.message || ''));
      }
      const message = (confirm ? '确认实绩失败：' : '暂存失败：') + err.message +
        (err.status === 409 ? ' 请保留当前输入，刷新并核对最新版本后再提交。' : '');
      setMsg(message, 'error');
      WB.toast(message, 'error', 10000);
      return false;
    } finally { setBusy(false); }
  }
  async function withdrawPlan() {
    const detail = state.detail;
    if (!detail) return;
    const reasonEl = $('rvWithdrawReason');
    const reason = reasonEl ? reasonEl.value.trim() : '';
    if (!reason) return WB.toast('请填写计划撤回原因。', 'warn');
    const plan = detail.plan;
    const ok = await WB.confirmDialog({
      title: '撤回该计划？',
      message: (plan.display_name || plan.plan_id) + ' · Rev ' + plan.revision + '（' + plan.plan_id + '）\n撤回原因：' + reason +
        '\n撤回后该计划不再参与排产与回顾，已有历史保留。',
      confirmText: '确认撤回', danger: true,
    });
    if (!ok) return;
    try {
      await WB.post('completion/withdraw', { request_id: WB.uuid(), plan_id: detail.plan.plan_id, revision: detail.plan.revision, reason: reason });
      clearSelection();
      $('rvDetail').innerHTML = '<div class="wb-empty">计划已撤回。请选择其他计划，或回到日常排产重新确认。</div>';
      setMsg('计划已撤回。', 'ok');
      await loadPlans();
      invalidateCalendar();
    } catch (err) { setMsg('撤回失败：' + err.message, 'error'); }
  }
  async function editPlanMeta() {
    const detail = state.detail;
    if (!detail || !detail.plan) return;
    const plan = detail.plan;
    const confirmed = plan.status === 'reviewed';
    const fields = [
      { name: 'label', label: '计划名称（留空则恢复系统默认命名）', value: plan.custom_label || plan.display_name || '', required: false, maxLength: 100 },
    ];
    if (!confirmed) {
      fields.unshift({ name: 'plan_date', label: '计划日期', value: plan.plan_date || todayIso(), type: 'date', required: true });
    }
    const values = await WB.promptDialog({
      title: '调整计划日期与名称',
      message: confirmed
        ? '该计划已正式确认实绩，仅支持调整显示名称；如需调整实际完成日期请点击「更正本次回顾」。'
        : '修改计划日期或显示名称后，版本号自动 +1 并同步到月历与总览。',
      fields: fields,
      confirmText: '保存调整',
    });
    if (!values) return;
    try {
      const payload = { plan_id: plan.plan_id, revision: plan.revision, label: values.label };
      if (!confirmed && values.plan_date) payload.plan_date = values.plan_date;
      const updated = await WB.post('completion/update-plan', payload);
      state.detail = updated;
      state.draft = buildDraft(updated);
      setDirty(false);
      renderReview();
      await loadPlans();
      invalidateCalendar();
      setMsg('计划信息已调整（当前 Rev ' + ((updated.plan || {}).revision || '') + '）。', 'ok');
      WB.toast('计划信息已更新', 'ok');
    } catch (err) { setMsg('调整计划失败：' + err.message, 'error'); WB.toast('调整计划失败：' + err.message, 'error'); }
  }
  async function deletePlan() {
    const detail = state.detail;
    if (!detail || !detail.plan) return;
    const plan = detail.plan;
    const reviewed = plan.status === 'reviewed';
    const ok = await WB.confirmDialog({
      title: reviewed ? '彻底删除已确认实绩的计划？' : '彻底删除该计划？',
      message: reviewed
        ? '警告：计划「' + (plan.display_name || plan.plan_id) + '」已正式确认实绩！\n彻底删除会一并清除其实绩登记，并将涉及的工序车厢重新释放回待办池。此操作不可撤销。'
        : '确认彻底删除计划「' + (plan.display_name || plan.plan_id) + '」？\n删除后将移除该计划记录并将所占车厢释放回待办池（若需保留历史请改用「撤回计划」）。',
      confirmText: '确认彻底删除',
      cancelText: '返回保留',
      danger: true,
    });
    if (!ok) return;
    try {
      await WB.post('completion/delete-plan', { plan_id: plan.plan_id, confirmed: reviewed, reason: '用户删除计划' });
      clearSelection();
      $('rvDetail').innerHTML = '<div class="wb-empty">计划已删除，相关工序车厢已释放回待办池。</div>';
      setMsg('计划已彻底删除。', 'ok');
      WB.toast('计划已删除', 'ok');
      await loadPlans();
      invalidateCalendar();
    } catch (err) { setMsg('删除计划失败：' + err.message, 'error'); WB.toast('删除计划失败：' + err.message, 'error'); }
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

    try {
      let endpoint, payload;
      if (action === 'supplement') { endpoint = 'completion/supplement'; payload = { request_id: WB.uuid(), requirement_id: req, delta: qty, reason: reason }; }
      else if (action === 'dispatch') { endpoint = 'completion/dispatch'; payload = { request_id: WB.uuid(), requirement_id: req, qty: qty, plan_date: date || todayIso(), reason: reason }; }
      else { endpoint = 'completion/resolve-material'; payload = { request_id: WB.uuid(), requirement_id: req, qty: qty, unit: unit, reason: reason }; }
      await WB.post(endpoint, payload);
      WB.toast('物料登记已完成。', 'ok');
      state.extraInputs = {};
      syncDirty();
      setBusy(false);
      await openPlan(currentId(), { refresh: true });
      invalidateCalendar();
    } catch (err) { setMsg('物料登记失败：' + err.message, 'error'); }
  }
  function planMatchesTrain(plan) {
    return !state.calendarTrain || (plan.train_ids || []).map(String).includes(String(state.calendarTrain));
  }
  function invalidateCalendar() {
    state.calendarRequest++;
    state.calendar = null;
    if (state.tab === 'calendar') loadCalendar();
  }
  async function loadCalendar() {
    const request = ++state.calendarRequest;
    state.calendar = null;
    if (!state.selectedDay.startsWith(state.month)) state.selectedDay = '';
    remember();
    $('rvDayDetail').textContent = '';
    $('rvCalKpis').textContent = '';
    $('rvCalSummary').textContent = '正在读取月度计划和已确认实绩…';
    const grid = $('rvDayGrid');
    if (grid) grid.innerHTML = '<div class="wb-empty" style="grid-column:1/-1">正在读取 ' + esc(monthLabel(state.month)) + ' 的计划与确认回顾…</div>';
    try {
      const body = { month: state.month };
      if (state.calendarTrain) body.train_id = state.calendarTrain;
      const res = await WB.post('completion/calendar', body);
      if (state.calendarRequest !== request) return false;
      state.calendar = res || { days: [], batches: [] };
      state.month = /^\d{4}-\d{2}$/.test(String(res.month || '')) ? res.month : state.month;
      $('rvMonth').value = state.month;
      renderCalendar();
      return true;
    } catch (err) {
      if (state.calendarRequest !== request) return false;
      if (grid) grid.innerHTML = '<div class="wb-alert is-error" style="grid-column:1/-1">月度日历读取失败：' + esc(err.message) + '</div>';
      $('rvCalSummary').textContent = '月度日历读取失败，请点击“下一月/上一月”重试。';
      return false;
    }
  }
  function trainToneClass(trainId) {
    const num = parseInt(String(trainId || '').replace(/\D+/g, ''), 10);
    const idx = Number.isFinite(num) ? (num % 6) : 0;
    return 'is-t' + idx;
  }
  function weekdayZh(isoDate) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(String(isoDate || ''))) return '';
    const parts = isoDate.split('-').map(Number);
    const d = new Date(parts[0], parts[1] - 1, parts[2]);
    return '周' + ['日', '一', '二', '三', '四', '五', '六'][d.getDay()];
  }
  function renderCalendar() {
    const data = state.calendar || { days: [] };
    const month = state.month;
    const total = monthDays(month);
    const actualByDate = new Map((data.days || []).map(function (day) { return [day.date, day]; }));
    const activePlans = (state.allPlans || []).filter(function (p) { return p.status !== 'withdrawn'; });
    const plansByDate = new Map();
    activePlans.filter(function (plan) { return String(plan.plan_date || '').startsWith(month) && planMatchesTrain(plan); }).forEach(function (plan) {
      if (!plansByDate.has(plan.plan_date)) plansByDate.set(plan.plan_date, []);
      plansByDate.get(plan.plan_date).push(plan);
    });
    const trainSet = new Set();
    activePlans.forEach(function (plan) { (plan.train_ids || []).forEach(function (t) { trainSet.add(String(t)); }); });
    (data.batches || []).forEach(function (b) { if (b.train_id) trainSet.add(String(b.train_id)); });
    if (state.calendarTrain) trainSet.add(state.calendarTrain);
    const filter = $('rvTrainFilter');
    if (filter) {
      const current = state.calendarTrain;
      filter.innerHTML = '<option value="">全部列车</option>' + [...trainSet].sort(function (a, b) { return a.localeCompare(b, 'zh-CN', { numeric: true }); })
        .map(function (t) { return '<option value="' + esc(t) + '"' + (current === t ? ' selected' : '') + '>' + esc(t) + ' 车</option>'; }).join('');
    }
    const allMonthPlans = [...plansByDate.values()].flat();
    const reviewed = allMonthPlans.filter(function (p) { return p.status === 'reviewed'; }).length;
    const unreviewed = allMonthPlans.length - reviewed;
    let completedOps = 0, totalOps = 0, blockedCarsTotal = 0, workDays = 0;
    const monthTrains = new Set();
    for (let dayNo = 1; dayNo <= total; dayNo += 1) {
      const date = month + '-' + String(dayNo).padStart(2, '0');
      const plans = plansByDate.get(date) || [];
      const actual = actualByDate.get(date) || {};

      plans.forEach(function (p) { (p.train_ids || []).forEach(function (t) {
        if (!state.calendarTrain || state.calendarTrain === String(t)) monthTrains.add(String(t));
      }); });
      (actual.train_ids || []).forEach(function (t) { monthTrains.add(String(t)); });
      const hasWork = plans.length > 0 || Number(actual.operations || 0) > 0 || (actual.plans || []).length > 0;
      if (hasWork) workDays += 1;
      completedOps += Number(actual.completed_operations || 0);
      totalOps += Number(actual.operations || 0);
      blockedCarsTotal += Number((actual.production || {}).blocked || 0);
    }
    const sortedMonthTrains = [...monthTrains].sort(function (a, b) { return a.localeCompare(b, 'zh-CN', { numeric: true }); });
    const opRate = totalOps > 0 ? Math.round((completedOps * 100) / totalOps) : null;
    $('rvCalSummary').textContent = monthLabel(month) + (state.calendarTrain ? ' · ' + state.calendarTrain + '车' : ' · 全部列车') + ' · 作业日 ' + workDays + ' 天 · 计划 ' + allMonthPlans.length + ' 份 · 已回顾 ' + reviewed + ' 份' + (unreviewed ? ' · 待回顾 ' + unreviewed + ' 份' : '');
    const kpiHost = $('rvCalKpis');
    if (kpiHost) {
      const trainButtons = sortedMonthTrains.length
        ? sortedMonthTrains.map(function (t) {
            const active = state.calendarTrain === t;
            return '<button type="button" class="rv-train-chip ' + trainToneClass(t) + (active ? ' is-selected' : '') + '" data-cal-train="' + esc(t) + '" title="' + esc(active ? '点击显示全部列车' : ('点击仅看 ' + t + ' 车')) + '">' + esc(t) + '车</button>';
          }).join('')
        : '<span class="ops-proc-sub">本月暂无作业列车</span>';
      kpiHost.innerHTML =
        '<div class="rv-kpi-card"><span class="rv-kpi-label">本月作业车号</span><div class="rv-kpi-trains">' + trainButtons + '</div></div>' +
        '<div class="rv-kpi-card"><span class="rv-kpi-label">作业天数 / 计划</span><strong>' + workDays + ' <small>天</small></strong><div class="ops-proc-sub">共 ' + allMonthPlans.length + ' 份确认计划</div></div>' +
        '<div class="rv-kpi-card"><span class="rv-kpi-label">当月计划回顾</span><strong>' + reviewed + '/' + allMonthPlans.length + '</strong><div class="ops-proc-sub">' + (unreviewed ? ('<span class="rv-kpi-warn">待回顾 ' + unreviewed + ' 份</span>') : allMonthPlans.length ? '本月计划已全部回顾' : '本月尚无计划') + '</div></div>' +
        '<div class="rv-kpi-card"><span class="rv-kpi-label">按实际日期完工率</span><strong>' + (opRate !== null ? (opRate + '%') : '—') + '</strong><div class="ops-proc-sub">' + (totalOps ? ('完成 ' + completedOps + '/' + totalOps + ' 道' + (blockedCarsTotal ? ' · <span class="rv-kpi-danger">受阻 ' + blockedCarsTotal + ' 厢</span>' : '')) : '暂无确认实绩') + '</div></div>';
    }
    if (!state.selectedDay.startsWith(month + '-') || Number(state.selectedDay.slice(-2)) > total) {
      const today = todayIso();
      const dates = [...plansByDate.keys(), ...[...actualByDate].filter(function (entry) {
        return (entry[1].plans || []).length || entry[1].operations;
      }).map(function (entry) { return entry[0]; })];
      state.selectedDay = dates.includes(today) ? today : dates.sort().pop() || month + '-01';
    }
    const weekdays = ['日', '一', '二', '三', '四', '五', '六'];
    let html = weekdays.map(function (w, idx) { return '<div class="rv-weekday' + (idx === 0 || idx === 6 ? ' is-weekend' : '') + '">周' + w + '</div>'; }).join('');
    const firstWeekday = monthFirstWeekday(month);
    for (let i = 0; i < firstWeekday; i += 1) html += '<div class="rv-day is-blank" aria-hidden="true"></div>';
    for (let dayNo = 1; dayNo <= total; dayNo += 1) {
      const date = month + '-' + String(dayNo).padStart(2, '0');
      const plans = plansByDate.get(date) || [];
      const planCount = plans.length;
      const doneCount = plans.filter(function (p) { return p.status === 'reviewed'; }).length;
      const pending = planCount - doneCount;
      const actual = actualByDate.get(date) || {};
      const actualOps = Number(actual.operations || 0);
      const actualDone = Number(actual.completed_operations || 0);
      const blockedCount = Number((actual.production || {}).blocked || 0);
      const plannedOpCount = plans.reduce(function (n, p) { return n + Number(p.op_count || 0); }, 0);
      const dayTrains = [...new Set(
        plans.reduce(function (arr, p) { return arr.concat(visibleTrainsFor(p)); }, [])
          .concat((actual.train_ids || []).map(String))
      )].filter(Boolean).sort(function (a, b) { return a.localeCompare(b, 'zh-CN', { numeric: true }); });
      const hasWork = planCount > 0 || actualOps > 0 || (actual.plans || []).length > 0;
      const isToday = date === todayIso();
      const cls = ['rv-day'];
      if (isToday) cls.push('is-today');
      if (date === state.selectedDay) cls.push('is-selected');
      if (!hasWork) {
        cls.push('is-empty');
      } else {
        cls.push('has-work');
        if (blockedCount > 0) cls.push('has-blocked');
        else if (pending > 0) cls.push('has-pending');
        else if (actualOps > 0 && actualDone >= actualOps) cls.push('is-done');
        else cls.push('is-partial');
      }
      const statusTag = !hasWork ? ''
        : (blockedCount > 0 ? '<span class="rv-day-tag is-blocked">受阻 ' + blockedCount + '</span>'
          : (pending > 0 ? '<span class="rv-day-tag is-pending">待回顾</span>'
            : (actualOps > 0 && actualDone >= actualOps ? '<span class="rv-day-tag is-done">已完</span>'
              : '<span class="rv-day-tag is-partial">已回顾</span>')));
      const visibleTrains = dayTrains.slice(0, 3);
      const extraTrains = dayTrains.length - visibleTrains.length;
      const trainHtml = hasWork && visibleTrains.length
        ? '<div class="rv-train-chips">' + visibleTrains.map(function (t) {
            return '<span class="rv-train-chip ' + trainToneClass(t) + '">' + esc(t) + '车</span>';
          }).join('') + (extraTrains > 0 ? '<span class="rv-train-more">+' + extraTrains + '</span>' : '') + '</div>'
        : '';
      let metricHtml = '';
      if (hasWork) {
        if (actualOps > 0) {
          const pct = Math.min(100, Math.round((actualDone * 100) / actualOps));
          metricHtml = '<div class="rv-day-metrics"><div class="rv-day-bar"><span style="width:' + pct + '%"></span></div><small>完成 ' + actualDone + '/' + actualOps + ' 道</small></div>';
        } else {
          metricHtml = '<div class="rv-day-metrics"><small>' + (planCount ? (plannedOpCount ? ('排产 ' + plannedOpCount + ' 道') : ('计划 ' + planCount + ' 份')) : ('实绩 ' + (actual.plans || []).length + ' 份')) + '</small></div>';
        }
      } else {
        metricHtml = '<div class="rv-day-empty-mark">—</div>';
      }
      const ariaParts = [date];
      if (dayTrains.length) ariaParts.push('作业车号 ' + dayTrains.map(function (t) { return t + '车'; }).join('、'));
      if (hasWork) ariaParts.push('计划 ' + planCount + ' 份，已回顾 ' + doneCount + ' 份，当日实绩 ' + (actual.plans || []).length + ' 份');
      else ariaParts.push('无作业安排');
      html += '<button type="button" class="' + cls.join(' ') + '" data-day="' + esc(date) + '" aria-label="' + esc(ariaParts.join('，')) + '">' +
        '<div class="rv-day-top"><span class="rv-day-num">' + dayNo + (isToday ? '<em class="rv-today-dot">今</em>' : '') + '</span>' + statusTag + '</div>' +
        trainHtml + metricHtml + '</button>';
    }
    $('rvDayGrid').innerHTML = html;
    renderDayDetail(plansByDate, actualByDate);
    remember();
  }
  function visibleTrainsFor(plan) {
    return (plan.train_ids || []).map(String).filter(function (id) { return !state.calendarTrain || id === state.calendarTrain; });
  }
  function renderDayDetail(plansByDate, actualByDate) {
    const host = $('rvDayDetail');
    if (!host) return;
    const date = state.selectedDay;
    const plans = plansByDate.get(date) || [];
    const actual = actualByDate.get(date) || {};
    const apiPlans = Array.isArray(actual.plans) ? actual.plans : [];
    const dayTrains = [...new Set(
      plans.reduce(function (arr, p) { return arr.concat(visibleTrainsFor(p)); }, [])
        .concat((actual.train_ids || []).map(String))
    )].filter(Boolean).sort(function (a, b) { return a.localeCompare(b, 'zh-CN', { numeric: true }); });
    const actualOps = Number(actual.operations || 0);
    const actualDone = Number(actual.completed_operations || 0);
    const blockedCount = Number((actual.production || {}).blocked || 0);
    const deliveredCount = Number((actual.deliveries || {}).delivered || 0);
    const reviewedCount = plans.filter(function (p) { return p.status === 'reviewed'; }).length;
    const trainStrip = dayTrains.length
      ? '<div class="rv-detail-trains">' + dayTrains.map(function (t) { return '<span class="rv-train-chip ' + trainToneClass(t) + '">' + esc(t) + '车</span>'; }).join('') + '</div>'
      : '';
    const statsStrip = plans.length || apiPlans.length
      ? '<div class="rv-detail-stats">' +
        '<div><span>已回顾/计划</span><strong>' + reviewedCount + '/' + plans.length + '</strong></div>' +
        '<div><span>完成工序</span><strong>' + (actualOps ? (actualDone + '/' + actualOps) : '待登记') + '</strong></div>' +
        '<div><span>' + (blockedCount ? '受阻车厢' : '配送送达') + '</span><strong' + (blockedCount ? ' class="rv-kpi-danger"' : '') + '>' + (blockedCount || deliveredCount) + '</strong></div></div>'
      : '';
    host.innerHTML =
      '<div class="rv-detail-head"><h4>' + esc(date || '未选择日期') + (weekdayZh(date) ? ' · ' + weekdayZh(date) : '') + '</h4>' + trainStrip + '</div>' +
      statsStrip +
      '<h4>当日计划 · ' + plans.length + ' 份</h4>' +
      (plans.length ? plans.map(function (p) {
        const pTrains = visibleTrainsFor(p).map(function (t) { return '<span class="rv-train-chip ' + trainToneClass(t) + '">' + esc(t) + '车</span>'; }).join('');
        const isReviewed = p.status === 'reviewed';
        const preview = Array.isArray(p.op_preview) && p.op_preview.length
          ? '<div class="rv-day-plan-ops">' + esc(p.op_preview.join('、')) + (Number(p.op_count || 0) > p.op_preview.length ? (' 等 ' + p.op_count + ' 道工序') : '') + '</div>'
          : (Number(p.op_count || 0) ? '<div class="rv-day-plan-ops">共 ' + p.op_count + ' 道工序</div>' : '');
        return '<button type="button" class="rv-day-plan' + (isReviewed ? ' is-reviewed' : ' is-pending') + '" data-open-plan="' + esc(p.plan_id) + '">' +
          '<div class="rv-day-plan-top"><div class="rv-train-chips">' + pTrains + '</div><span class="wb-badge ' + (isReviewed ? 'is-ok' : 'is-warn') + '">' + (isReviewed ? '已回顾' : '待回顾') + '</span></div>' +
          '<strong>' + esc(p.display_name || p.plan_id) + '</strong>' + preview +
          '<div class="rv-day-plan-foot"><span>Rev ' + esc(p.revision || 1) + '</span><span>打开实绩回顾 →</span></div></button>';
      }).join('') : '<p class="wb-card-subtitle">当日无作业计划。</p>') +
      '<h4>当日实绩 · ' + apiPlans.length + ' 份</h4>' +
      (apiPlans.length ? apiPlans.map(function (p) {
        return '<button type="button" class="rv-day-plan is-reviewed" data-open-plan="' + esc(p.plan_id) + '">' +
          '<div class="rv-day-plan-top"><span>计划日 ' + esc(p.plan_date) + '</span><span class="wb-badge is-ok">' +
          (date === p.plan_date ? '当日回顾' : '跨日实绩') + '</span></div>' +
          '<strong>' + esc(p.display_name || p.plan_id) + '</strong>' +
          '<div class="rv-day-plan-ops">完成 ' + esc(p.completed_cars) + '/' + esc(p.total_cars) +
          ' 个工序车厢 · 配送 ' + esc(p.delivery_lines) + ' 条</div>' +
          '<div class="rv-day-plan-foot"><span>实际日 ' + esc(date) + '</span><span>打开实绩回顾 →</span></div></button>';
      }).join('') : '<p class="wb-card-subtitle">当日无已确认实绩。</p>');
  }
  async function onRefresh() {
    return onShow({ tab: state.tab });
  }
  async function onShow(params) {
    if (!await preserveBeforeSwitch()) return false;
    const p = params || {};
    if (p.month && /^\d{4}-(0[1-9]|1[0-2])$/.test(p.month)) {
      state.month = p.month;
      state.selectedDay = /^\d{4}-\d{2}-(0[1-9]|[12]\d|3[01])$/.test(p.day) ? p.day : '';
      state.calendarTrain = p.train_id || '';
      $('rvMonth').value = state.month;
    }
    if (p.status || p.from || p.to || p.q) {
      restoreFilters(p);
      if (validDateRange()) readFilters();
    }
    setTab(p.tab || 'review', true);
    setBusy(true);
    let loaded;
    try { loaded = await loadPlans(); }
    finally { setBusy(false); }
    if (!loaded) return false;
    const selected = p.plan_id || currentId() || (state.tab === 'review' && state.plans[0]?.plan_id);
    let success = true;
    if (selected) success = await openPlan(selected, { reveal: Boolean(p.plan_id), refresh: true });
    else renderReview();
    if (state.tab === 'calendar') success = await loadCalendar() && success;
    else invalidateCalendar();
    remember();
    return success;
  }
  WB.registerView('review-calendar', { title: '实绩回顾与完成月历', mount, onShow, onDiscard, onRefresh });
})();
