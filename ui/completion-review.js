(() => {
  'use strict';

  const $ = id => document.getElementById(id);
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
  const planName = plan => plan.display_name || `${plan.plan_date || ''} · ${(plan.train_ids || []).join(' / ')}车安排`;
  const sourceName = processId => String(processId || '').replace(/^plan:/, '计划第').replace(/^bom:/, 'BOM第') + '行';
  const technicalInfo = pairs => `<details class="technical-info"><summary>技术编号（追溯用）</summary>${pairs.filter(([,v])=>v).map(([k,v])=>`<p>${esc(k)}：<code>${esc(v)}</code></p>`).join('')}</details>`;

  const PRODUCTION_STATUS = {
    not_started: { label: '未开始', cls: 'badge-idle' },
    in_progress: { label: '进行中', cls: 'badge-info' },
    blocked: { label: '受阻', cls: 'badge-err' },
    completed: { label: '已完成', cls: 'badge-ok' },
  };

  // 空状态表示“未登记/待核”，既不算完成也不自动算未完成。
  const UNREGISTERED = { label: '未回顾', cls: 'badge-warn' };

  const DELIVERY_STATUS = {
    pending: { label: '待配送', cls: 'badge-idle' },
    in_transit: { label: '配送中', cls: 'badge-info' },
    delivered: { label: '已送达', cls: 'badge-ok' },
    failed: { label: '配送失败', cls: 'badge-err' },
  };

  const BACKLOG_STATUS = {
    unplanned: { label: '未安排', cls: 'badge-idle', selectable: true },
    scheduled: { label: '已排入计划', cls: 'badge-warn', selectable: true },
    partial: { label: '部分完成', cls: 'badge-info', selectable: true },
    blocked: { label: '受阻', cls: 'badge-warn', selectable: true },
    completed: { label: '已完成', cls: 'badge-ok', selectable: false },
    needs_review: { label: '待核对', cls: 'badge-err', selectable: false },
  };

  const state = {
    token: '',
    plans: [],
    detail: null,
    backlog: [],
    backlogSelected: null,
    tab: 'review',
    loadingDetail: false,
    saving: false,
    planId: '',
    dataStatus: null,
    draft: null,
    confirmResolve: null,
  };

  // ---------------- 基础工具 ----------------

  function api(path, data) {
    const opts = data === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Editor-Token': state.token },
          body: JSON.stringify(data),
        };
    return fetch(`/api/${path}`, opts).then(async response => {
      const text = await response.text();
      let value = {};
      try {
        value = text ? JSON.parse(text) : {};
      } catch {
        value = { issue: { message: text || `HTTP ${response.status}` } };
      }
      if (!response.ok) {
        const message = value.issue?.message || value.error || `HTTP ${response.status}`;
        const error = new Error(message);
        error.issue = value.issue || null;
        error.status = response.status;
        throw error;
      }
      if (value && typeof value.token === 'string' && value.token) state.token = value.token;
      return value;
    });
  }

  function status(message, kind = 'info') {
    const el = $('pageStatus');
    el.textContent = message;
    el.className = `status-banner${kind === 'info' ? '' : ` ${kind}`}`;
  }

  let toastTimer = null;
  function toast(message, kind = 'ok') {
    const el = $('toast');
    el.textContent = message;
    el.className = `toast${kind === 'error' ? ' error' : (kind === 'warn' ? ' warn' : '')}`;
    el.hidden = false;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 4200);
  }

  function uuid() {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
    return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => {
      const r = Math.floor(Math.random() * 16);
      const v = c === 'x' ? r : ((r & 0x3) | 0x8);
      return v.toString(16);
    });
  }

  // 规范里数量为字符串；未知 planned_qty=null 时不可默认 0。
  function numText(value) {
    if (value === null || value === undefined || value === '') return '';
    return String(value);
  }

  function qtyNumber(value) {
    if (value === null || value === undefined || String(value).trim() === '') return null;
    const n = Number(String(value).trim().replace(/,/g, ''));
    return Number.isFinite(n) ? n : null;
  }

  function fmtQty(value, unit) {
    if (value === null || value === undefined || value === '') return '未知';
    return `${value}${unit ? ` ${unit}` : ''}`;
  }

  function badge(statusMap, key) {
    const meta = statusMap[key] || { label: key || '未知', cls: 'badge-idle' };
    return `<span class="badge ${meta.cls}">${esc(meta.label)}</span>`;
  }

  const PLAN_STATUS = {
    planned: { label: '已确认计划', cls: 'badge-ok' },
    confirmed: { label: '已确认计划', cls: 'badge-ok' },
    draft: { label: '草稿', cls: 'badge-idle' },
    withdrawn: { label: '已撤回', cls: 'badge-err' },
    reviewed: { label: '已回顾', cls: 'badge-ok' },
  };

  function planBadge(plan) {
    const key = String(plan?.status || '');
    const meta = PLAN_STATUS[key] || { label: key || '状态未知', cls: 'badge-info' };
    return `<span class="badge ${meta.cls}">${esc(meta.label)}</span>`;
  }

  function fmtBytes(value) {
    if (value === null || value === undefined || value === '') return '未知';
    const n = Number(value);
    if (!Number.isFinite(n)) return String(value);
    if (n < 1024) return `${n} B`;
    const units = ['KB', 'MB', 'GB'];
    let size = n / 1024;
    let i = 0;
    while (size >= 1024 && i < units.length - 1) { size /= 1024; i += 1; }
    return `${size.toFixed(size >= 10 ? 0 : 1)} ${units[i]}`;
  }

  function confirmDialog({ title, lead, facts, okText = '确认', danger = false, withReason = false, reasonLabel = '原因（必填）' }) {
    return new Promise(resolve => {
      state.confirmResolve = resolve;
      $('pageConfirmTitle').textContent = title;
      $('pageConfirmLead').textContent = lead || '';
      $('pageConfirmFacts').innerHTML = (facts || [])
        .map(([k, v]) => `<div class="kv-row"><span>${esc(k)}</span><span>${esc(v)}</span></div>`)
        .join('');
      const reasonBox = $('pageConfirmReasonBox');
      reasonBox.hidden = !withReason;
      $('pageConfirmReasonLabel').textContent = reasonLabel;
      $('pageConfirmReason').value = '';
      const ok = $('pageConfirmOk');
      ok.textContent = okText;
      ok.className = danger ? 'btn-danger' : 'primary';
      $('pageConfirmDialog').showModal();
      if (withReason) $('pageConfirmReason').focus();
    });
  }

  function settleConfirm(value) {
    const resolve = state.confirmResolve;
    state.confirmResolve = null;
    let reason = '';
    if (value && !$('pageConfirmReasonBox').hidden) {
      reason = $('pageConfirmReason').value.trim();
      if (!reason) {
        toast('请先填写原因。', 'warn');
        state.confirmResolve = resolve;
        $('pageConfirmReason').focus();
        return;
      }
    }
    if ($('pageConfirmDialog').open) $('pageConfirmDialog').close();
    if (resolve) resolve(value ? { ok: true, reason } : false);
  }

  // ---------------- 计划列表 ----------------

  async function loadPlans() {
    $('planList').innerHTML = '<p class="hint">正在读取计划…</p>';
    const value = await api('completion/plans', {});
    state.plans = (Array.isArray(value.plans) ? value.plans : [])
      .filter(p => String(p.status || '').toLowerCase() !== 'withdrawn');
    renderPlanList();
    if (state.plans.length) {
      // 默认只加载计划列表；仅当 URL 带 ?plan_id 或用户主动选择时才打开明细。
      const wanted = state.planId || findPlanFromQuery();
      const plan = wanted ? state.plans.find(p => String(p.plan_id) === String(wanted)) : null;
      if (plan) {
        await openPlan(plan.plan_id, false);
      } else if (!state.detail) {
        renderReviewIdle();
        status(`共 ${state.plans.length} 条已确认计划；请从左侧选择一条开始回顾。`);
      }
    } else {
      state.detail = null;
      state.draft = null;
      renderPlanList();
      renderNoPlans();
      status('尚无已确认计划。请先在「今日安排」完成排期并点击“确认今日安排”。', 'warn');
    }
  }

  function renderReviewIdle() {
    $('reviewDetail').innerHTML = `
      <div class="empty-state">
        <h2>请选择一条计划开始回顾</h2>
        <p class="hint">左侧列出已确认的生产组织计划；选中后按车厢登记生产工序、按物料登记配送累计数量。</p>
        <p class="hint">保存草稿不会改变实际记录；确认回顾后才正式生效，更正会保留历史。</p>
        <a class="btn-link primary-link" href="/daily-plan">前往今日安排 →</a>
      </div>
    `;
  }

  function findPlanFromQuery() {
    try {
      return new URLSearchParams(location.search).get('plan_id') || '';
    } catch {
      return '';
    }
  }

  function renderPlanList() {
    const box = $('planList');
    if (!state.plans.length) {
      box.innerHTML = '<p class="hint">暂无已确认计划。</p>';
      return;
    }
    box.innerHTML = state.plans.map(plan => {
      const active = state.detail && String(state.detail.plan.plan_id) === String(plan.plan_id);
      return `
        <button type="button" class="plan-item${active ? ' active' : ''}" data-plan-id="${esc(plan.plan_id)}">
          <strong>${esc(plan.plan_date || '未标日期')}</strong>
          <small>${esc(planName(plan))} · 第${esc(plan.revision ?? '—')}版</small>
          <span class="plan-badges">${planBadge(plan)}</span>
        </button>
      `;
    }).join('');
    box.querySelectorAll('.plan-item').forEach(btn => {
      btn.onclick = () => openPlan(btn.dataset.planId, true).catch(e => status(e.message, 'error'));
    });
  }

  function renderNoPlans() {
    $('reviewDetail').innerHTML = `
      <div class="empty-state">
        <h2>还没有可回顾的计划</h2>
        <p class="hint">只有「确认今日安排」后的计划才会出现在这里。保存草稿不算确认，未回顾也不会被自动当作未完成。</p>
        <a class="btn-link primary-link" href="/daily-plan">前往今日安排并确认 →</a>
        <p class="hint" style="margin-top:12px">也可先查看 <a href="/completion-review?tab=backlog">待办任务池</a>，把未安排任务带回今日排期。</p>
      </div>
    `;
  }

  async function openPlan(planId, pushUrl = true) {
    if (!planId) return;
    state.planId = String(planId);
    state.loadingDetail = true;
    status('正在读取计划回顾明细…');
    try {
      const value = await api('completion/detail', { plan_id: planId });
      state.detail = value;
      state.draft = buildDraft(value);
      renderDetail();
      renderPlanList();
      status(`已载入 ${planName(value.plan)}（第${value.plan.revision ?? '—'}版）。`);
      if (pushUrl) updateUrl({ plan_id: planId, tab: state.tab });
    } catch (e) {
      status(`读取回顾明细失败：${e.message}`, 'error');
    } finally {
      state.loadingDetail = false;
    }
  }

  // ---------------- 回顾明细 ----------------

  function buildDraft(detail) {
    const review = detail.review || {};
    const prodByKey = new Map();
    for (const row of review.production || []) {
      const key = `${row.assignment_id}::${row.car}`;
      prodByKey.set(key, row.status || 'not_started');
    }
    const deliveryByAlloc = new Map();
    for (const row of review.deliveries || []) {
      deliveryByAlloc.set(String(row.allocation_id), {
        delivered_qty: numText(row.delivered_qty),
        received_qty: numText(row.received_qty),
        status: row.status || 'pending',
      });
    }
    const operations = (detail.operations || []).map(op => {
      const cars = normaliseCars(op.cars);
      return {
        ...op,
        cars,
        carStatus: Object.fromEntries(cars.map(car => {
          const key = `${op.assignment_id}::${car}`;
          const saved = prodByKey.get(key);
          // 未回顾且从未登记时保持空值，避免把“尚未回顾”自动当作未开始/未完成。
          return [String(car), saved || ''];
        })),
      };
    });
    const deliveries = (detail.deliveries || []).map(row => {
      const saved = deliveryByAlloc.get(String(row.allocation_id));
      const originalDelivered = numText(row.delivered_qty);
      return {
        ...row,
        original_delivered: originalDelivered,
        delivered_qty: saved ? saved.delivered_qty : originalDelivered,
        received_qty: saved ? saved.received_qty : numText(row.received_qty),
        status: saved ? saved.status : '',
      };
    });
    return {
      actual_date: review.actual_date || detail.plan?.plan_date || todayIso(),
      reason: review.reason || '',
      operations,
      deliveries,
      editing: false,
    };
  }

  function normaliseCars(cars) {
    const list = Array.isArray(cars)
      ? cars
      : (cars && typeof cars === 'object' ? Object.values(cars) : []);
    return list
      .map(c => (typeof c === 'object' && c !== null ? (c.car ?? c.index ?? c.name) : c))
      .filter(c => c !== null && c !== undefined && String(c).trim() !== '');
  }

  function todayIso() {
    try {
      return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
    } catch {
      return new Date().toISOString().slice(0, 10);
    }
  }

  function isConfirmed() {
    return Boolean(state.detail?.review?.confirmed);
  }

  // 未确认的计划默认可编辑；已确认的计划必须显式进入“更正”才能编辑。
  function canEdit() {
    if (!state.draft || state.saving) return false;
    if (state.detail?.plan?.status === 'withdrawn') return false;
    return !isConfirmed() || Boolean(state.draft.editing);
  }

  function productionSummary() {
    const ops = state.draft?.operations || [];
    let total = 0;
    let done = 0;
    let blocked = 0;
    let unregistered = 0;
    for (const op of ops) {
      for (const car of op.cars) {
        total += 1;
        const st = op.carStatus[String(car)];
        if (st === 'completed') done += 1;
        else if (st === 'blocked') blocked += 1;
        else if (!st) unregistered += 1;
      }
    }
    return { total, done, blocked, unregistered };
  }

  function deliverySummary() {
    const rows = state.draft?.deliveries || [];
    let delivered = 0;
    let failed = 0;
    for (const row of rows) {
      if (row.status === 'delivered') delivered += 1;
      else if (row.status === 'failed') failed += 1;
    }
    return { total: rows.length, delivered, failed };
  }

  function renderDetail() {
    const detail = state.detail;
    if (!detail) {
      renderNoPlans();
      return;
    }
    const draft = state.draft;
    const review = detail.review || {};
    const confirmed = Boolean(review.confirmed);
    const editing = Boolean(draft.editing);
    const prod = productionSummary();
    const del = deliverySummary();
    const locked = confirmed && !editing;

    const head = `
      <section class="stage-card">
        <div class="review-head">
          <div>
            <h2>${esc(detail.plan.plan_date || '未标日期')} · 完成回顾</h2>
            <div class="review-meta">
              <span>${esc(planName(detail.plan))}</span>
              <span>计划第${esc(detail.plan.revision ?? '—')}版</span>
              <span>回顾版本 v${esc(review.version ?? '—')}</span>
              <span>${planBadge(detail.plan)}</span>
              ${confirmed ? '<span class="badge badge-ok">已确认回顾</span>' : '<span class="badge badge-warn">未确认回顾</span>'}
              ${review.actual_date ? `<span>实际日期 ${esc(review.actual_date)}</span>` : ''}
            </div>
            ${technicalInfo([['计划ID',detail.plan.plan_id]])}
          </div>
          <div class="review-actions">
            <button id="goDailyBtn" type="button" class="btn-ghost">返回今日安排</button>
            <button id="goBacklogBtn" type="button" class="btn-ghost">打开待办池</button>
            ${confirmed ? `
              <button id="editRevisionBtn" type="button" ${editing ? 'disabled' : ''}>更正本次回顾</button>
            ` : `
              <button id="withdrawBtn" type="button" class="btn-danger" ${editing || Number(review.version) > 0 || detail.plan.status !== 'confirmed' ? 'disabled' : ''}>撤回该计划</button>
              ${Number(review.version) > 0 ? '<span class="hint">已有回顾记录，不能撤回原计划。</span>' : ''}
            `}
          </div>
        </div>
        <div class="review-summary-grid">
          <div class="summary-tile"><span>生产工序（按车厢）</span><strong>${prod.done}/${prod.total}</strong></div>
          <div class="summary-tile"><span>受阻 / 未登记车厢</span><strong>${prod.blocked} / ${prod.unregistered}</strong></div>
          <div class="summary-tile"><span>配送条目</span><strong>${del.total}</strong></div>
          <div class="summary-tile"><span>已送达 / 失败</span><strong>${del.delivered} / ${del.failed}</strong></div>
        </div>
        ${locked ? `<div class="locked-note">该计划已于 ${esc(review.actual_date || '—')} 确认回顾，当前为只读。需要修改请点击“更正本次回顾”，更正须填写原因并保留历史。</div>` : ''}
        ${confirmed && editing ? '<div class="locked-note">更正模式：修改后将生成新的回顾版本，原版本保留在历史中；必须填写更正原因。</div>' : ''}
      </section>
    `;

    const editor = `
      <section class="stage-card">
        <div class="review-focus-bar" role="group" aria-label="定位回顾部分">
          <span>同一回顾记录：</span>
          <button type="button" class="btn-ghost" data-review-focus="production">生产工序</button>
          <button type="button" class="btn-ghost" data-review-focus="delivery">配送实绩</button>
          <span class="hint">生产域进入定位工序，物流域进入定位配送；可在此切换查看。</span>
        </div>
        <div class="review-form">
          <div class="form-grid">
            <label>实际完成日期
              <input id="reviewActualDate" type="date" value="${esc(draft.actual_date || '')}" ${canEdit() ? '' : 'disabled'}>
            </label>
            <label class="span-2">${confirmed && editing ? '更正原因（必填）' : '备注 / 未完成原因'}
              <input id="reviewReason" type="text" maxlength="500" value="${esc(draft.reason || '')}" placeholder="${confirmed && editing ? '请说明本次更正原因' : '未完成或异常时填写原因，便于追溯'}" ${canEdit() ? '' : 'disabled'}>
            </label>
          </div>

          <div id="productionReviewSection" tabindex="-1">
            <div class="section-head">
              <h3>生产工序（逐车厢登记完成情况）</h3>
              <div class="batch-tools">
                <button type="button" data-batch="all_not_started" ${canEdit() ? '' : 'disabled'}>全部设为未开始</button>
                <button type="button" data-batch="all_in_progress" ${canEdit() ? '' : 'disabled'}>全部进行中</button>
                <button type="button" data-batch="all_completed" ${canEdit() ? '' : 'disabled'}>全部已完成（需确认）</button>
              </div>
            </div>
            <div class="card-list">
              ${draft.operations.length ? draft.operations.map(renderOperationCard).join('') : '<p class="hint">该计划没有可回顾的生产工序。</p>'}
            </div>
          </div>

          <div id="deliveryReviewSection" tabindex="-1">
            <div class="section-head">
              <h3>配送（逐物料累计数量）</h3>
              <div class="batch-tools">
                <button type="button" data-batch-delivery="pending" ${canEdit() ? '' : 'disabled'}>全部待配送</button>
                <button type="button" data-batch-delivery="delivered" ${canEdit() ? '' : 'disabled'}>全部已送达（需确认）</button>
              </div>
            </div>
            <div class="card-list">
              ${draft.deliveries.length ? draft.deliveries.map(renderDeliveryCard).join('') : '<p class="hint">该计划没有可回顾的配送条目；无配送的生产工序同样可以完成回顾。</p>'}
            </div>
          </div>

          <p class="review-footnote">说明：配送数量为“本次配送任务的累计数量”，不是追加量；计划数量未知时显示“未知”，不会被默认成 0。保存草稿与确认分离，确认后才写入正式记录。</p>

          <div class="review-save-bar">
            <span id="saveStateNote" class="version-note">当前回顾版本 v${esc(review.version ?? '—')}${review.confirmed ? '（已确认）' : '（草稿）'}</span>
            <div class="row">
              <button id="reloadDetailBtn" type="button" class="btn-ghost">放弃修改并重读</button>
              <button id="saveDraftBtn" type="button" ${canEdit() ? '' : 'disabled'}>保存草稿</button>
              <button id="confirmReviewBtn" type="button" class="primary" ${canEdit() ? '' : 'disabled'}>确认回顾并生效</button>
            </div>
          </div>
        </div>
      </section>
    `;

    const history = `
      <section class="stage-card">
        <div class="section-head">
          <h3>回顾历史（${(detail.history || []).length} 条）</h3>
          <span class="hint">已确认的计划每次更正都会保留一条历史。</span>
        </div>
        <div class="history-list">
          ${(detail.history || []).length ? detail.history.map(renderHistoryItem).join('') : '<p class="hint">暂无历史记录。</p>'}
        </div>
      </section>
    `;

    const missing = (detail.unresolved_materials || []).length
      ? `<div class="stage-card"><strong>有 ${detail.unresolved_materials.length} 项物料的数量或单位待核对</strong><p>${detail.unresolved_materials.map(m => esc(m.name)).join('、')}</p><a href="/completion-review?tab=backlog#materialBacklog">打开物料待办，核对数量与单位 →</a></div>` : '';
    $('reviewDetail').innerHTML = head + missing + editor + history;
    bindDetailEvents();
    document.querySelectorAll('[data-review-focus]').forEach(btn => {
      btn.onclick = () => focusReviewPart(btn.dataset.reviewFocus);
    });
    applyReviewFocus();
  }

  function focusReviewPart(part) {
    const target = $(part === 'delivery' ? 'deliveryReviewSection' : 'productionReviewSection');
    if (!target) return;
    target.classList.add('portal-focus-target');
    target.scrollIntoView({ behavior: 'smooth', block: 'start' });
    target.focus({ preventScroll: true });
  }

  function applyReviewFocus() {
    const params = new URLSearchParams(location.search);
    const requested = params.get('focus') || (params.get('domain') === 'logistics' ? 'delivery' : params.get('domain') === 'production' ? 'production' : '');
    if (!requested) return;
    const target = $(requested === 'delivery' ? 'deliveryReviewSection' : 'productionReviewSection');
    if (target) {
      target.classList.add('portal-focus-target');
      setTimeout(() => {
        target.scrollIntoView({ behavior: 'smooth', block: 'start' });
        target.focus({ preventScroll: true });
      }, 40);
    }
  }

  function renderOperationCard(op) {
    const editable = canEdit();
    const carName = car => (/^\d+$/.test(String(car)) ? `${car} 厢` : String(car));
    return `
      <article class="review-item" data-assignment="${esc(op.assignment_id)}">
        <div class="review-item-top">
          <div class="review-item-title">
            <strong>${esc(op.name || '未命名工序')}</strong>
            <span class="tag tag-a">${esc(op.train_id || '—')} 车</span>
            ${op.batch_label ? `<span class="tag">${esc(op.batch_label)}</span>` : ''}
          </div>
          <span class="review-item-meta">H${esc(op.start_hour ?? '—')}–H${esc(op.end_hour ?? '—')}</span>
        </div>
        <div class="review-item-meta">
          <span>车厢：${op.cars.length ? esc(op.cars.join(' / ')) : '未登记车厢'}</span>
          <span>${esc(op.source_label || '')}</span>
        </div>
        <div class="car-grid">
          ${op.cars.length ? op.cars.map(car => `
            <label class="car-cell">
              <span class="car-name">${esc(carName(car))}</span>
              <select data-car="${esc(car)}" aria-label="${esc(carName(car))} 完成状态" ${editable ? '' : 'disabled'}>
                ${['', ...Object.keys(PRODUCTION_STATUS)].map(key => (
                  `<option value="${key}" ${String(op.carStatus[String(car)] || '') === key ? 'selected' : ''}>${key === '' ? esc(UNREGISTERED.label) : esc(PRODUCTION_STATUS[key].label)}</option>`
                )).join('')}
              </select>
            </label>
          `).join('') : '<p class="hint">后端未返回车厢明细，暂无法逐车厢登记。</p>'}
        </div>
        ${technicalInfo([['任务ID',op.task_id],['本次作业ID',op.assignment_id]])}
      </article>
    `;
  }

  function renderDeliveryCard(row) {
    const editable = canEdit();
    const planned = row.planned_qty;
    const plannedText = planned === null || planned === undefined || planned === ''
      ? '未知（不可默认填 0）'
      : fmtQty(planned, row.unit);
    const remaining = row.remaining_qty;
    return `
      <article class="review-item" data-allocation="${esc(row.allocation_id)}">
        <div class="review-item-top">
          <div class="review-item-title">
            <strong>${esc(row.name || row.code || '未命名物料')}</strong>
            ${row.code ? `<span class="tag">${esc(row.code)}</span>` : ''}
            <span class="tag tag-a">${esc(row.train_id || '—')} 车</span>
          </div>
          ${badge(DELIVERY_STATUS, row.status)}
        </div>
        <div class="review-item-meta">
          <span>计划数量：${esc(plannedText)}</span>
          <span>上次记录已送：${esc(fmtQty(row.original_delivered, row.unit))}</span>
          <span>欠料：${esc(fmtQty(remaining, row.unit))}</span>
        </div>
        <div class="qty-row">
          <label>本次累计已送数量（${esc(row.unit || '单位')}）
            <input data-field="delivered_qty" type="text" inputmode="decimal" value="${esc(numText(row.delivered_qty))}" ${editable ? '' : 'disabled'} placeholder="未知可留空">
          </label>
          <label>已接收数量（${esc(row.unit || '单位')}）
            <input data-field="received_qty" type="text" inputmode="decimal" value="${esc(numText(row.received_qty))}" ${editable ? '' : 'disabled'} placeholder="未知可留空">
          </label>
          <label>配送状态
            <select data-field="status" ${editable ? '' : 'disabled'}>
              <option value="" ${!row.status ? 'selected' : ''}>未回顾</option>
              ${Object.entries(DELIVERY_STATUS).map(([key, meta]) => (
                `<option value="${key}" ${row.status === key ? 'selected' : ''}>${esc(meta.label)}</option>`
              )).join('')}
            </select>
          </label>
        </div>
        ${technicalInfo([['配送ID',row.allocation_id],['需求ID',row.requirement_id]])}
      </article>
    `;
  }

  function renderHistoryItem(item, index) {
    const payload = item.payload || item;
    const prod = Array.isArray(payload.production) ? payload.production : [];
    const del = Array.isArray(payload.deliveries) ? payload.deliveries : [];
    const created = item.created_at || payload.created_at || '';
    const version = item.version ?? payload.version ?? '—';
    const reason = item.reason || payload.reason || '—';
    const prodDone = prod.filter(r => r.status === 'completed').length;
    const delivered = del.filter(r => r.status === 'delivered').length;
    const kindName = {plan_confirmed:'确认今日安排',review_save:'保存回顾草稿',review_confirm:'确认回顾',plan_withdrawn:'撤回安排'}[item.kind] || '历史记录';
    const time = created && !Number.isNaN(Date.parse(created)) ? new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai',dateStyle:'short',timeStyle:'medium'}).format(new Date(created)) : '时间未记录';
    return `
      <details class="history-item">
        <summary>${esc(kindName)}${version !== '—' ? ` · 第${esc(version)}版` : ''} · ${esc(time)} · 工序完成 ${prodDone}/${prod.length} · 配送已送达 ${delivered}/${del.length}</summary>
        <div class="history-body">
          <div><strong>原因：</strong>${esc(reason)}</div>
          <div><strong>类型：</strong>${esc(kindName)}</div>
          ${prod.length ? `<div><strong>工序：</strong><ul>${prod.map(r => { const op = state.detail.operations.find(o=>o.assignment_id===r.assignment_id); return `<li>${esc(op?.display_name || op?.name || '历史工序')} · ${esc(r.car)}厢 · ${esc(PRODUCTION_STATUS[r.status]?.label || UNREGISTERED.label)}</li>`; }).join('')}</ul></div>` : ''}
          ${del.length ? `<div><strong>配送：</strong><ul>${del.map(r => { const line = state.detail.deliveries.find(d=>d.allocation_id===r.allocation_id); return `<li>${esc(line?.name || '历史配送')} · 已送 ${esc(numText(r.delivered_qty) || '未知')} · 接收 ${esc(numText(r.received_qty) || '未知')} · ${esc(DELIVERY_STATUS[r.status]?.label || r.status)}</li>`; }).join('')}</ul></div>` : ''}
        </div>
      </details>
    `;
  }

  function bindDetailEvents() {
    const detail = state.detail;
    if (!detail) return;
    const goDaily = $('goDailyBtn');
    if (goDaily) goDaily.onclick = () => { location.href = '/daily-plan'; };
    const goBacklog = $('goBacklogBtn');
    if (goBacklog) goBacklog.onclick = () => paintTab('backlog');

    const editBtn = $('editRevisionBtn');
    if (editBtn) {
      editBtn.onclick = () => {
        state.draft.editing = true;
        if (!state.draft.reason) state.draft.reason = '';
        renderDetail();
        toast('已进入更正模式：修改后必须填写更正原因，确认时生效。', 'warn');
      };
    }

    const withdrawBtn = $('withdrawBtn');
    if (withdrawBtn) withdrawBtn.onclick = () => withdrawPlan();

    const reloadBtn = $('reloadDetailBtn');
    if (reloadBtn) reloadBtn.onclick = () => openPlan(state.planId, false).catch(e => status(e.message, 'error'));

    const BATCH_PRODUCTION = {
      all_not_started: 'not_started',
      all_in_progress: 'in_progress',
      all_completed: 'completed',
    };
    document.querySelectorAll('[data-batch]').forEach(btn => {
      btn.onclick = async () => {
        if (!canEdit()) return;
        const mode = BATCH_PRODUCTION[btn.dataset.batch];
        if (!mode) return;
        if (mode === 'completed') {
          const answer = await confirmDialog({
            title: '确认把全部车厢设为已完成？',
            lead: '这是批量操作，将覆盖当前所有车厢的完成状态；仅在你已核对无误时使用。',
            facts: [['操作对象', `${productionSummary().total} 个车厢`], ['设置结果', '已完成']],
            okText: '确认全部完成',
          });
          if (!answer) return;
        }
        for (const op of state.draft.operations) {
          for (const car of op.cars) op.carStatus[String(car)] = mode;
        }
        renderDetail();
        toast('已批量设置车厢状态（尚未保存）。');
      };
    });

    const BATCH_DELIVERY = { pending: 'pending', delivered: 'delivered' };
    document.querySelectorAll('[data-batch-delivery]').forEach(btn => {
      btn.onclick = async () => {
        if (!canEdit()) return;
        const target = BATCH_DELIVERY[btn.dataset.batchDelivery];
        if (!target) return;
        if (target === 'delivered') {
          const answer = await confirmDialog({
            title: '确认把全部配送标为已送达？',
            lead: '批量标记不会自动补数量；请确认已按实际累计数量填写后再操作。',
            facts: [['操作对象', `${deliverySummary().total} 条配送`], ['设置结果', '已送达']],
            okText: '确认全部已送达',
          });
          if (!answer) return;
        }
        for (const row of state.draft.deliveries) row.status = target;
        renderDetail();
        toast('已批量设置配送状态（尚未保存）。');
      };
    });

    document.querySelectorAll('[data-assignment]').forEach(card => {
      const assignmentId = card.dataset.assignment;
      const op = state.draft.operations.find(o => String(o.assignment_id) === String(assignmentId));
      if (!op) return;
      card.querySelectorAll('select[data-car]').forEach(sel => {
        sel.onchange = () => {
          op.carStatus[String(sel.dataset.car)] = sel.value;
        };
      });
    });

    document.querySelectorAll('[data-allocation]').forEach(card => {
      const allocationId = card.dataset.allocation;
      const row = state.draft.deliveries.find(d => String(d.allocation_id) === String(allocationId));
      if (!row) return;
      card.querySelectorAll('[data-field]').forEach(input => {
        const field = input.dataset.field;
        const handler = () => {
          row[field] = input.value;
          updateSaveNote();
        };
        input.addEventListener(field === 'status' ? 'change' : 'input', handler);
      });
    });

    const dateEl = $('reviewActualDate');
    if (dateEl) dateEl.onchange = () => { state.draft.actual_date = dateEl.value; };
    const reasonEl = $('reviewReason');
    if (reasonEl) reasonEl.oninput = () => { state.draft.reason = reasonEl.value; };

    const saveBtn = $('saveDraftBtn');
    if (saveBtn) saveBtn.onclick = () => submitReview('save');
    const confirmBtn = $('confirmReviewBtn');
    if (confirmBtn) confirmBtn.onclick = () => submitReview('confirm');
  }

  function updateSaveNote() {
    const note = $('saveStateNote');
    if (!note) return;
    note.textContent = '已修改（尚未保存）；保存草稿后仍可继续确认。';
  }

  function collectPayload() {
    const draft = state.draft;
    const production = [];
    for (const op of draft.operations) {
      for (const car of op.cars) {
        const st = op.carStatus[String(car)];
        if (!st) continue;
        production.push({
          assignment_id: op.assignment_id,
          car,
          status: st,
        });
      }
    }
    const deliveries = draft.deliveries.filter(row => row.status).map(row => {
      const delivered = String(row.delivered_qty ?? '').trim();
      const received = String(row.received_qty ?? '').trim();
      return {
        allocation_id: row.allocation_id,
        delivered_qty: delivered,
        received_qty: received,
        status: row.status,
      };
    });
    return {
      plan_id: state.detail.plan.plan_id,
      base_version: state.detail.review?.version ?? 0,
      request_id: uuid(),
      actual_date: draft.actual_date || todayIso(),
      reason: (draft.reason || '').trim(),
      production,
      deliveries,
    };
  }

  function validateBeforeSubmit(kind) {
    const draft = state.draft;
    const confirmed = isConfirmed();
    if (confirmed && draft.editing && !(draft.reason || '').trim()) {
      return '更正已确认的回顾必须填写更正原因。';
    }
    if (!draft.actual_date) return '请填写实际完成日期。';
    for (const row of draft.deliveries) {
      const delivered = qtyNumber(row.delivered_qty);
      const received = qtyNumber(row.received_qty);
      if (row.status && (delivered === null || received === null)) {
        return `配送「${row.name || row.allocation_id}」已选择状态，请明确填写累计送达和签收数量；尚无数量请填写 0。`;
      }
      if (String(row.delivered_qty ?? '').trim() !== '' && delivered === null) {
        return `配送「${row.name || row.allocation_id}」的已送数量不是有效数字。`;
      }
      if (String(row.received_qty ?? '').trim() !== '' && received === null) {
        return `配送「${row.name || row.allocation_id}」的接收数量不是有效数字。`;
      }
      if (delivered !== null && delivered < 0) return `配送「${row.name || row.allocation_id}」的已送数量不能为负数。`;
      if (received !== null && received < 0) return `配送「${row.name || row.allocation_id}」的接收数量不能为负数。`;
      if (row.status === 'delivered' && delivered === null) {
        return `配送「${row.name || row.allocation_id}」标为已送达时必须填写累计已送数量。`;
      }
    }
    if (kind === 'confirm') {
      if (draft.operations.some(op => op.cars.some(car => !op.carStatus[String(car)])) || draft.deliveries.some(row => !row.status)) {
        return '还有明细未回顾，请逐项选择生产和配送状态后再确认。';
      }
      const unfinished = [];
      for (const op of draft.operations) {
        for (const car of op.cars) {
          const st = op.carStatus[String(car)];
          if (st !== 'completed') {
            unfinished.push(`${op.name || op.assignment_id} ${car}厢 ${st ? (PRODUCTION_STATUS[st]?.label || st) : UNREGISTERED.label}`);
          }
        }
      }
      for (const row of draft.deliveries) {
        if (row.status !== 'delivered') unfinished.push(`配送 ${row.name || row.allocation_id} ${DELIVERY_STATUS[row.status]?.label || row.status}`);
      }
      if (unfinished.length && !(draft.reason || '').trim()) {
        return `仍有 ${unfinished.length} 项未完成，确认前请在原因栏说明（未回顾不会被自动当作未完成）。`;
      }
    }
    return '';
  }

  async function submitReview(kind) {
    if (!state.draft || state.saving) return;
    const problem = validateBeforeSubmit(kind);
    if (problem) {
      status(problem, 'error');
      toast(problem, 'error');
      return;
    }
    if (kind === 'confirm') {
      const prod = productionSummary();
      const del = deliverySummary();
      const ok = await confirmDialog({
        title: '确认回顾并生效？',
        lead: '确认后本次回顾写为正式记录；如需修改须再次进入更正并保留历史。',
        facts: [
          ['计划', planName(state.detail.plan)],
          ['实际日期', state.draft.actual_date || '—'],
          ['工序完成', `${prod.done}/${prod.total}（受阻 ${prod.blocked} · 未登记 ${prod.unregistered}）`],
          ['配送已送达', `${del.delivered}/${del.total}（失败 ${del.failed}）`],
          ['原因', (state.draft.reason || '').trim() || '—'],
        ],
        okText: '确认并生效',
      });
      if (!ok) return;
    }

    state.saving = true;
    const wasEditing = Boolean(state.draft.editing);
    renderDetail();
    status(kind === 'confirm' ? '正在确认回顾…' : '正在保存回顾草稿…');
    try {
      const value = await api(`completion/${kind}`, collectPayload());
      state.detail = value;
      state.draft = buildDraft(value);
      // 已确认计划的“更正”保存草稿后保持更正态，方便直接用返回的新版本继续确认。
      state.draft.editing = kind === 'save' && wasEditing && Boolean(value.review?.confirmed);
      renderDetail();
      renderPlanList();
      const version = value.review?.version ?? '—';
      const msg = kind === 'confirm'
        ? `回顾已确认生效（版本 v${version}）。`
        : `回顾草稿已保存（版本 v${version}），可继续确认。`;
      status(msg, 'success');
      toast(msg);
    } catch (e) {
      status(`${kind === 'confirm' ? '确认' : '保存'}失败：${e.message}`, 'error');
      toast(e.issue?.code ? `${e.issue.code}：${e.message}` : e.message, 'error');
    } finally {
      state.saving = false;
      if (state.detail) renderDetail();
    }
  }

  async function withdrawPlan() {
    const detail = state.detail;
    if (!detail) return;
    const answer = await confirmDialog({
      title: '撤回该计划？',
      lead: '撤回收回尚未回顾的计划，确认回顾前会从回顾列表移除；已产生的历史不会被删除。',
      facts: [['计划', planName(detail.plan)], ['修订', `第${detail.plan.revision ?? '—'}版`]],
      okText: '确认撤回',
      danger: true,
      withReason: true,
      reasonLabel: '撤回原因（必填）',
    });
    if (!answer) return;
    const reason = answer.reason;
    try {
      await api('completion/withdraw', {
        plan_id: detail.plan.plan_id,
        revision: detail.plan.revision,
        reason,
      });
      status('计划已撤回。', 'success');
      toast('计划已撤回。');
      if (String(state.planId) === String(detail.plan.plan_id)) {
        state.detail = null;
        state.planId = '';
        $('reviewDetail').innerHTML = '<div class="empty-state"><h2>计划已撤回</h2><p class="hint">请从左侧选择其他计划，或返回今日安排重新确认。</p></div>';
      }
      await loadPlans();
    } catch (e) {
      status(`撤回失败：${e.message}`, 'error');
    }
  }

  // ---------------- 待办池 ----------------

  async function loadBacklog() {
    const train = $('backlogTrain').value;
    const statusValue = $('backlogStatus').value;
    const data = {};
    if (train) data.train_id = train;
    if (statusValue) data.status = statusValue;
    $('backlogSummary').textContent = '正在读取待办任务池…';
    const value = await api('backlog/list', data);
    state.backlog = Array.isArray(value.tasks) ? value.tasks : [];
    const knownTrains = [...$('backlogTrain').options].map(option => option.value).filter(Boolean);
    const trains = [...new Set([...knownTrains, ...state.backlog.map(t => t.train_id).filter(Boolean)])].sort();
    const current = $('backlogTrain').value;
    $('backlogTrain').innerHTML = '<option value="">全部列车</option>'
      + trains.map(t => `<option value="${esc(t)}" ${t === current ? 'selected' : ''}>${esc(t)} 车</option>`).join('');
    renderBacklog();
  }

  function renderBacklog() {
    const car = Number($('backlogCar').value);
    const search = $('backlogSearch').value.trim().toLowerCase();
    const rows = state.backlog.filter(t => {
      if (Number.isFinite(car) && car >= 1 && car <= 6) {
        const remain = Array.isArray(t.remaining_cars) ? t.remaining_cars.map(String) : [];
        const all = Array.isArray(t.available_cars) ? t.available_cars.map(String) : [];
        const target = String(car);
        if (!remain.includes(target) && !all.includes(target)) return false;
      }
      if (search && !`${t.name || ''} ${t.batch_label || ''} ${t.batch_id || ''} ${t.task_id || ''} ${requestLabel(t.source_request)}`.toLowerCase().includes(search)) {
        return false;
      }
      return true;
    });

    $('backlogCount').hidden = !state.backlog.length;
    $('backlogCount').textContent = String(state.backlog.length);
    $('backlogSummary').textContent = state.backlog.length
      ? `共 ${state.backlog.length} 项任务；当前筛选显示 ${rows.length} 项。选中未完成项后可安排到今日排期。`
      : '待办池为空：所有检修任务均已完成或尚未导入。';

    const list = $('backlogList');
    if (!rows.length) {
      list.innerHTML = '<div class="stage-card"><p class="hint">当前筛选条件下没有任务；可清空搜索或切换状态。</p></div>';
      return;
    }
    list.innerHTML = rows.map(renderBacklogCard).join('');
    list.querySelectorAll('.backlog-card').forEach(card => {
      card.querySelector('.technical-info')?.addEventListener('click', ev => ev.stopPropagation());
      const taskId = card.dataset.taskId;
      const task = state.backlog.find(t => String(t.task_id) === String(taskId));
      if (!task) return;
      const meta = BACKLOG_STATUS[task.status] || { selectable: true };
      if (meta.selectable === false || !(task.available_cars || []).length) {
        card.querySelector('.backlog-pick')?.addEventListener('click', () => {
          toast('已完成或待核对的任务不能选入今日排期。', 'warn');
        });
        return;
      }
      const pick = () => {
        state.backlogSelected = task;
        list.querySelectorAll('.backlog-card').forEach(c => {
          c.classList.toggle('selected', String(c.dataset.taskId) === String(task.task_id));
        });
        $('backlogActionBar').hidden = false;
        $('backlogSelectedNote').textContent = `已选：${task.train_id || ''}车 · ${task.name || task.task_id}（剩余车厢 ${(task.remaining_cars || []).join(' / ') || '—'}）`;
        $('scheduleBacklogBtn').disabled = false;
      };
      card.querySelector('.backlog-pick')?.addEventListener('click', ev => { ev.stopPropagation(); pick(); });
      card.addEventListener('click', pick);
    });
  }

  function requestLabel(src) {
    if (!src) return '';
    if (typeof src === 'string') return src;
    const parts = [];
    if (src.slot) parts.push(`${src.slot} 列`);
    if (src.plan_sheet) parts.push(src.plan_sheet);
    if (src.source_mode) parts.push(({custom:'自选Excel',real:'本机Excel',builtin_demo:'演示资料'})[src.source_mode] || '已记录资料');
    return parts.join(' · ') || '已记录来源';
  }

  function renderBacklogCard(task) {
    const meta = BACKLOG_STATUS[task.status] || { label: task.status || '未知', cls: 'badge-idle', selectable: true };
    const remaining = Array.isArray(task.remaining_cars) ? task.remaining_cars.map(String) : [];
    const scheduled = Array.isArray(task.scheduled_cars) ? task.scheduled_cars.map(String) : [];
    const available = Array.isArray(task.available_cars) ? task.available_cars.map(String) : [];
    const completed = Array.isArray(task.completed_cars) ? task.completed_cars.map(String) : [];
    const chips = [];
    for (const c of completed) chips.push(`<span class="car-chip">${esc(c)} 已完成</span>`);
    for (const c of remaining) chips.push(`<span class="car-chip remaining">${esc(c)} 待完成</span>`);
    for (const c of scheduled) chips.push(`<span class="car-chip scheduled">${esc(c)} 已排</span>`);
    for (const c of available) chips.push(`<span class="car-chip">${esc(c)} 可排</span>`);
    const dis = meta.selectable === false || !available.length;
    return `
      <article class="backlog-card${dis ? ' disabled' : ' selectable'}" data-task-id="${esc(task.task_id)}">
        <div class="backlog-card-top">
          <div class="backlog-title">
            <strong>${esc(task.name || '未命名任务')}</strong>
            <div class="backlog-meta">
              <span>${esc(task.train_id || '—')} 车</span>
              ${task.batch_label ? `<span>${esc(task.batch_label)}</span>` : ''}
              ${task.process_id ? `<span>${esc(sourceName(task.process_id))}</span>` : ''}
              ${task.source_request ? `<span>来源 ${esc(requestLabel(task.source_request))}</span>` : ''}
            </div>
          </div>
          <span class="badge ${meta.cls}">${esc(meta.label)}</span>
        </div>
        <div class="car-chips">${chips.join('') || '<span class="car-chip">无车厢信息</span>'}</div>
        <div class="backlog-meta">
          <span>已完成 ${Array.isArray(task.completed_cars) ? task.completed_cars.length : 0}</span>
          <span>剩余 ${remaining.length}</span>
          <span>可排 ${available.length}</span>
          <span>已排 ${scheduled.length}</span>
        </div>
        <div class="backlog-card-foot">
          ${technicalInfo([['任务ID',task.task_id],['批次ID',task.batch_id],['来源定位',task.process_id]])}
          ${dis
            ? `<button type="button" class="btn-ghost backlog-pick" disabled title="已完成、待核对或车厢已被安排；请先核对、回顾或撤回">暂无可排车厢</button>`
            : '<button type="button" class="backlog-pick">选中并安排 →</button>'}
        </div>
        ${task.status === 'needs_review' ? `<details class="scope-check"><summary>核对适用车厢</summary><p class="hint">无历史安排的任务可确认范围；来源改版沿用旧任务请使用下方“来源版本绑定”。</p><form data-scope-task="${esc(task.task_id)}"><div class="car-chips">${[1,2,3,4,5,6].map(c => `<label><input type="checkbox" name="car" value="${c}" ${(task.cars || []).includes(c) ? 'checked' : ''}>${c}厢</label>`).join('')}</div><label>核对依据<input name="reason" required placeholder="填写依据和确认范围"></label><button type="submit">确认适用范围</button></form></details>` : ''}
      </article>
    `;
  }

  function scheduleBacklog() {
    const task = state.backlogSelected;
    if (!task) return;
    location.href = `/daily-plan?backlog_task=${encodeURIComponent(task.task_id)}`;
  }

  // ---------------- 数据维护 ----------------

  async function loadDataStatus() {
    $('dataStatus').innerHTML = '<p class="hint">正在读取数据状态…</p>';
    try {
      const value = await api('data/status', {});
      state.dataStatus = value;
      renderDataStatus(value);
    } catch (e) {
      $('dataStatus').innerHTML = `<p class="hint">读取数据状态失败：${esc(e.message)}</p>`;
    }
  }

  function renderDataStatus(value) {
    const cache = value.cache || {};
    const migration = value.migration || {};
    const rows = [
      ['数据目录', value.data_dir || '—'],
      ['数据库', value.database_path || '—'],
      ['架构版本', String(value.schema_version ?? '—')],
      ['内存缓存', fmtBytes(cache.memory_bytes)],
      ['磁盘缓存', fmtBytes(cache.disk_bytes)],
      ['已导入资料', Object.entries(migration).filter(([,v]) => typeof v === 'number').map(([k,v]) => `${k} ${v} 项`).join('；') || '尚无导入记录'],
    ];
    $('dataStatus').innerHTML = rows
      .map(([k, v]) => `<div class="kv-row"><span>${esc(k)}</span><span>${esc(v)}</span></div>`)
      .join('');
    const backups = Array.isArray(value.backups) ? value.backups : [];
    $('backupList').innerHTML = backups.length
      ? backups.map(b => `
        <div class="backup-item">
          <div><strong>${esc(b.name)}</strong><br><small>${esc(b.created_at || '时间未记录')}</small></div>
          <button type="button" class="btn-danger" data-restore="${esc(b.name)}">恢复此备份</button>
        </div>
      `).join('')
      : '<p class="hint">暂无备份；可点击“立即备份”创建。</p>';
    $('backupList').querySelectorAll('[data-restore]').forEach(btn => {
      btn.onclick = () => restoreBackup(btn.dataset.restore);
    });
  }

  async function backupNow() {
    try {
      const value = await api('data/backup', {});
      status(`已创建备份：${value.name || value.path || '完成'}`, 'success');
      toast(`备份完成：${value.name || value.path || ''}`);
      await loadDataStatus();
    } catch (e) {
      status(`备份失败：${e.message}`, 'error');
    }
  }

  async function clearCache() {
    const ok = await confirmDialog({
      title: '清理缓存？',
      lead: '只释放可重建的内存/磁盘缓存，不删除业务数据、计划与回顾记录。',
      facts: [['操作', '清理缓存'], ['业务数据', '保留']],
      okText: '清理缓存',
    });
    if (!ok) return;
    try {
      await api('data/clear-cache', {});
      status('缓存已清理；业务数据保留。', 'success');
      toast('缓存已清理，业务数据保留。');
      await loadDataStatus();
    } catch (e) {
      status(`清理缓存失败：${e.message}`, 'error');
    }
  }

  async function restoreBackup(name) {
    const ok = await confirmDialog({
      title: '恢复备份？',
      lead: '恢复会用选定备份覆盖当前数据库内容，请确认备份名称与时间无误。',
      facts: [['备份名称', name], ['影响', '当前数据库内容将被替换'], ['后续', '完成后需要重启服务并刷新页面']],
      okText: '确认恢复',
      danger: true,
    });
    if (!ok) return;
    try {
      const value = await api('data/restore', { name, confirmed: true });
      status(`已从备份「${name}」恢复${value.restart_required ? '，请重启服务后刷新页面。' : '。'}`, 'success');
      toast('恢复完成：请重启服务并刷新页面。', 'warn');
      await loadDataStatus();
    } catch (e) {
      status(`恢复失败：${e.message}`, 'error');
    }
  }

  async function migrateLegacy() {
    const ok = await confirmDialog({
      title: '导入旧草稿/回放/地图索引？',
      lead: '只读导入原件，不修改原始文件；已导入内容会自动跳过。',
      facts: [['操作', '只读迁移'], ['原始文件', '不修改']],
      okText: '开始导入',
    });
    if (!ok) return;
    $('migrationResult').textContent = '正在导入…';
    try {
      const value = await api('data/migrate', {});
      const issues = Array.isArray(value.issues) ? value.issues : [];
      $('migrationResult').innerHTML = `已导入 ${value.imported ?? 0} 项，跳过 ${value.skipped ?? 0} 项`
        + (issues.length ? `；问题 ${issues.length} 条：<ul>${issues.map(i => `<li>${esc(typeof i === 'string' ? i : (i.message || JSON.stringify(i)))}</li>`).join('')}</ul>` : '。');
      status(`旧数据迁移完成：导入 ${value.imported ?? 0}，跳过 ${value.skipped ?? 0}。`, issues.length ? 'warn' : 'success');
    } catch (e) {
      $('migrationResult').textContent = `导入失败：${e.message}`;
      status(`旧数据迁移失败：${e.message}`, 'error');
    }
  }

  // ---------------- 标签页与初始化 ----------------

  function paintTab(tab, pushUrl = true) {
    state.tab = ['backlog', 'progress'].includes(tab) ? tab : 'review';
    document.body.classList.toggle('vp-active', state.tab === 'progress');
    for (const [name, button, panel] of [['review','tabReview','reviewTab'], ['backlog','tabBacklog','backlogTab'], ['progress','tabProgress','progressTab']]) {
      $(button).classList.toggle('active', state.tab === name);
      $(button).setAttribute('aria-selected', String(state.tab === name));
      $(panel).hidden = state.tab !== name;
    }
    if (pushUrl) updateUrl(state.tab === 'review' ? { tab: 'review', plan_id: state.planId || undefined } : { tab: state.tab });
    document.dispatchEvent(new CustomEvent('completion-tab-change', { detail: { tab: state.tab } }));
    if (state.tab === 'progress') status('按车辆查看所选检修批次的整体生产进度；点时间条日期可追溯已确认回顾。');
    if (state.tab === 'backlog' && !state.backlog.length) {
      loadBacklog().catch(e => { $('backlogSummary').textContent = `读取失败：${e.message}`; });
    }
  }

  function updateUrl(params) {
    try {
      const url = new URL(location.href);
      const next = new URLSearchParams();
      if (params.tab) next.set('tab', params.tab);
      if (params.plan_id) next.set('plan_id', params.plan_id);
      if (params.tab === 'review' || !params.tab) {
        const current = new URLSearchParams(location.search);
        if (current.get('focus')) next.set('focus', current.get('focus'));
        if (current.get('domain')) next.set('domain', current.get('domain'));
      }
      url.search = next.toString();
      history.replaceState(null, '', url.toString());
    } catch {
      /* 忽略地址栏更新失败 */
    }
  }

  async function init() {
    // 首次 GET /api/state 取 token（与其它页面一致）
    try {
      const value = await api('state');
      state.token = value.token || '';
      $('tokenState').textContent = state.token ? '本机会话已建立' : '未取得访问令牌';
    } catch (e) {
      status(`无法建立本机会话：${e.message}`, 'error');
      $('tokenState').textContent = '会话建立失败';
      return;
    }

    $('tabReview').onclick = () => paintTab('review');
    $('tabBacklog').onclick = () => paintTab('backlog');
    $('tabProgress').onclick = () => paintTab('progress');
    $('reloadPlans').onclick = () => loadPlans().catch(e => status(e.message, 'error'));
    $('reloadBacklog').onclick = () => loadBacklog().catch(e => { $('backlogSummary').textContent = `读取失败：${e.message}`; });
    $('backlogTrain').onchange = () => loadBacklog().catch(e => { $('backlogSummary').textContent = `读取失败：${e.message}`; });
    $('backlogStatus').onchange = () => loadBacklog().catch(e => { $('backlogSummary').textContent = `读取失败：${e.message}`; });
    $('backlogCar').oninput = renderBacklog;
    $('backlogSearch').oninput = renderBacklog;
    $('clearBacklogSelection').onclick = () => {
      state.backlogSelected = null;
      $('backlogActionBar').hidden = true;
      document.querySelectorAll('.backlog-card.selected').forEach(c => c.classList.remove('selected'));
    };
    $('scheduleBacklogBtn').onclick = scheduleBacklog;

    $('dataMaintenance').addEventListener('toggle', () => {
      if ($('dataMaintenance').open) loadDataStatus();
    });
    $('refreshDataStatus').onclick = () => loadDataStatus();
    $('backupNow').onclick = () => backupNow();
    $('clearCache').onclick = () => clearCache();
    $('migrateLegacy').onclick = () => migrateLegacy();

    $('pageConfirmOk').onclick = () => settleConfirm(true);
    $('pageConfirmCancel').onclick = () => settleConfirm(false);
    $('pageConfirmClose').onclick = () => settleConfirm(false);
    $('pageConfirmDialog').addEventListener('cancel', ev => { ev.preventDefault(); settleConfirm(false); });

    const params = new URLSearchParams(location.search);
    const tab = ['backlog', 'progress'].includes(params.get('tab')) ? params.get('tab') : 'review';
    const planId = params.get('plan_id') || '';
    if (planId) state.planId = planId;
    const back = $('navReviewDomain');
    if (back) {
      const logistics = tab === 'review' && (params.get('domain') === 'logistics' || params.get('focus') === 'delivery');
      back.href = logistics ? '/logistics' : '/production';
      back.textContent = logistics ? '← 物流规划' : '← 生产安排';
    }

    try {
      await loadPlans();
    } catch (e) {
      status(`读取计划列表失败：${e.message}`, 'error');
    }
    paintTab(tab, false);
    if (tab === 'backlog') {
      loadBacklog().catch(e => { $('backlogSummary').textContent = `读取失败：${e.message}`; });
    }
  }

  init();
})();
