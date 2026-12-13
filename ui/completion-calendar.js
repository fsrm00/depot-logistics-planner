(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const els = {
    month: $('calendarMonth'),
    prev: $('calendarPrev'),
    next: $('calendarNext'),
    today: $('calendarToday'),
    latest: $('calendarLatest'),
    train: $('calendarTrain'),
    batch: $('calendarBatch'),
    refresh: $('calendarRefresh'),
    grid: $('calendarGrid'),
    details: $('calendarDayDetails'),
    status: $('calendarStatus'),
    monthLabel: $('calendarMonthLabel'),
    summaryMonth: $('summaryMonth'),
    summary: $('calendarSummary'),
    basis: $('calendarBasis'),
    filterHint: $('calendarFilterHint'),
  };

  if (!els.month || !els.grid || !els.details || !els.status) return;

  const WEEKDAY_LONG = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
  const PRODUCTION_ROWS = [
    ['completed', '完成'],
    ['inProgress', '进行中'],
    ['blocked', '受阻'],
    ['notStarted', '未开始'],
  ];
  const DELIVERY_ROWS = [
    ['delivered', '已送达'],
    ['failed', '失败'],
    ['pending', '待配送'],
    ['inTransit', '在途'],
  ];
  const SUMMARY_ITEMS = [
    ['确认回顾', '份'],
    ['完成工序·车厢', '项'],
    ['进行中记录', '条'],
    ['异常', '条'],
    ['配送记录', '条'],
    ['有记录天数', '天'],
  ];
  const OPAQUE_ID = /^(?:[0-9a-f]{16,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/i;
  const NUMBER_FORMAT = new Intl.NumberFormat('zh-CN');

  const state = {
    month: currentMonthKey(),
    train: '',
    batch: '',
    batches: [],
    latest: null,
    data: null,
    selectedDate: null,
    token: null,
    controller: null,
    seq: 0,
    loading: false,
  };

  function pad2(value) {
    return String(value).padStart(2, '0');
  }

  function currentMonthKey() {
    const now = new Date();
    return `${now.getFullYear()}-${pad2(now.getMonth() + 1)}`;
  }

  function todayKey() {
    const now = new Date();
    return `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`;
  }

  function parseMonthKey(value) {
    if (typeof value !== 'string' || !/^\d{4}-\d{2}$/.test(value)) return null;
    const year = Number(value.slice(0, 4));
    const month = Number(value.slice(5, 7));
    if (year < 1900 || year > 2200 || month < 1 || month > 12) return null;
    return { year, month };
  }

  function parseDateKey(value) {
    if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
    const year = Number(value.slice(0, 4));
    const month = Number(value.slice(5, 7));
    const day = Number(value.slice(8, 10));
    if (year < 1900 || year > 2200 || month < 1 || month > 12 || day < 1 || day > 31) return null;
    return { year, month, day };
  }

  function shiftMonth(monthKey, delta) {
    const parsed = parseMonthKey(monthKey);
    if (!parsed) return currentMonthKey();
    const moved = new Date(parsed.year, parsed.month - 1 + delta, 1);
    return `${moved.getFullYear()}-${pad2(moved.getMonth() + 1)}`;
  }

  function daysInMonth(monthKey) {
    const parsed = parseMonthKey(monthKey);
    if (!parsed) return 0;
    return new Date(parsed.year, parsed.month, 0).getDate();
  }

  function monthLabel(monthKey) {
    const parsed = parseMonthKey(monthKey);
    return parsed ? `${parsed.year}年${parsed.month}月` : '—';
  }

  function weekdayOf(dateKey) {
    const parsed = parseDateKey(dateKey);
    if (!parsed) return 0;
    return new Date(parsed.year, parsed.month - 1, parsed.day).getDay();
  }

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, (char) => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;',
    })[char]);
  }

  function num(value) {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? Math.max(0, parsed) : 0;
  }

  function fmt(value) {
    return NUMBER_FORMAT.format(Math.round(num(value)));
  }

  function cellNum(value) {
    return String(Math.round(num(value)));
  }

  function sumMap(map) {
    if (!map || typeof map !== 'object') return 0;
    return Object.keys(map).reduce((total, key) => total + num(map[key]), 0);
  }

  function dayStats(day) {
    const value = day && typeof day === 'object' ? day : {};
    const production = value.production && typeof value.production === 'object' ? value.production : {};
    const deliveries = value.deliveries && typeof value.deliveries === 'object' ? value.deliveries : {};
    const plans = Array.isArray(value.plans) ? value.plans.filter((plan) => plan && typeof plan === 'object') : [];
    const blocked = num(production.blocked);
    const failed = num(deliveries.failed);
    return {
      completed: num(production.completed),
      inProgress: num(production.in_progress),
      blocked,
      notStarted: num(production.not_started),
      delivered: num(deliveries.delivered),
      failed,
      pending: num(deliveries.pending),
      inTransit: num(deliveries.in_transit),
      deliveryLines: sumMap(deliveries),
      abnormal: blocked + failed,
      plans,
      operations: num(value.operations),
      completedOperations: num(value.completed_operations),
      trains: Array.isArray(value.train_ids) ? value.train_ids.filter((train) => typeof train === 'string' && train) : [],
    };
  }

  function statsHasRecord(stats) {
    return stats.plans.length > 0
      || stats.operations > 0
      || stats.completed + stats.inProgress + stats.blocked + stats.notStarted > 0
      || stats.deliveryLines > 0;
  }

  function dayHasRecord(day) {
    return statsHasRecord(dayStats(day));
  }

  function monthStats() {
    const result = {
      reviews: 0,
      completed: 0,
      inProgress: 0,
      blocked: 0,
      notStarted: 0,
      abnormal: 0,
      deliveryLines: 0,
      recordedDays: 0,
      operations: 0,
      completedOperations: 0,
      failed: 0,
    };
    if (!state.data) return result;
    const seenPlans = new Set();
    state.data.days.forEach((day) => {
      const stats = dayStats(day);
      result.completed += stats.completed;
      result.inProgress += stats.inProgress;
      result.blocked += stats.blocked;
      result.notStarted += stats.notStarted;
      result.deliveryLines += stats.deliveryLines;
      result.failed += stats.failed;
      result.abnormal += stats.abnormal;
      result.operations += stats.operations;
      result.completedOperations += stats.completedOperations;
      if (statsHasRecord(stats)) result.recordedDays += 1;
      stats.plans.forEach((plan) => {
        const planId = typeof plan.plan_id === 'string' ? plan.plan_id : '';
        if (planId && seenPlans.has(planId)) return;
        if (planId) seenPlans.add(planId);
        result.reviews += 1;
      });
    });
    return result;
  }

  function filterActive() {
    return Boolean(state.train || state.batch);
  }

  function batchLabel(batch) {
    if (!batch || typeof batch !== 'object') return '检修批次';
    const raw = String(batch.label || '').replace(/\s+/g, ' ').trim();
    if (raw && !OPAQUE_ID.test(raw)) return raw;
    const train = typeof batch.train_id === 'string' && batch.train_id ? `${batch.train_id}车` : '列车';
    return `${train} · 检修批次`;
  }

  function filterLabel() {
    const train = state.train ? `${state.train}车` : '全部列车';
    let batch = '全部检修批次';
    if (state.batch) {
      const found = state.batches.find((item) => item.batch_id === state.batch);
      batch = found ? batchLabel(found) : '所选批次';
      if (found && state.train && found.train_id !== state.train) batch += '（当前列车不适用）';
    }
    return `${train} / ${batch}`;
  }

  function planName(plan) {
    const raw = String(plan && plan.display_name || '').replace(/\s+/g, ' ').trim();
    if (raw && !OPAQUE_ID.test(raw)) return raw;
    const date = plan && parseDateKey(plan.plan_date) ? plan.plan_date : '';
    return date ? `${date} · 已确认回顾` : '已确认回顾';
  }

  function dateOrDash(value) {
    return parseDateKey(value) ? value : '—';
  }

  function safeReviewUrl(value) {
    try {
      const url = new URL(String(value || ''), window.location.origin);
      if (url.origin !== window.location.origin) return '/completion-review';
      if (url.pathname !== '/completion-review') return '/completion-review';
      return `${url.pathname}${url.search}`;
    } catch (error) {
      return '/completion-review';
    }
  }

  function shortError(error) {
    let text = error && error.message ? String(error.message) : '未知错误';
    if (/fetch failed|failed to fetch|networkerror|network error/i.test(text)) {
      text = '无法连接本机服务，请确认物流规划系统已启动后刷新重试。';
    }
    return text.length > 280 ? `${text.slice(0, 280)}…` : text;
  }

  function setStatus(message, kind) {
    els.status.className = `status-banner is-${kind || 'info'}`;
    els.status.textContent = message;
  }

  function emptySummaryHtml() {
    return SUMMARY_ITEMS.map(([label, unit]) => (
      `<div class="summary-item"><dt>${label}</dt><dd><strong>—</strong><span class="unit">${unit}</span></dd></div>`
    )).join('');
  }

  function summaryItem(label, value, unit, alert) {
    return `<div class="summary-item${alert ? ' is-alert' : ''}">
      <dt>${label}</dt>
      <dd><strong>${fmt(value)}</strong><span class="unit">${unit}</span></dd>
    </div>`;
  }

  function updateMonthHeadings() {
    els.month.value = state.month;
    els.monthLabel.textContent = monthLabel(state.month);
    document.title = `${monthLabel(state.month)} · 完成情况日历 · 物流规划`;
  }

  function renderSummary() {
    if (!state.data) {
      els.summary.innerHTML = emptySummaryHtml();
      els.basis.textContent = '正在读取数据依据…';
      return;
    }
    const stats = monthStats();
    els.summary.innerHTML = [
      summaryItem('确认回顾', stats.reviews, '份', false),
      summaryItem('完成工序·车厢', stats.completed, '项', false),
      summaryItem('进行中记录', stats.inProgress, '条', false),
      summaryItem('异常', stats.abnormal, '条', stats.abnormal > 0),
      summaryItem('配送记录', stats.deliveryLines, '条', false),
      summaryItem('有记录天数', stats.recordedDays, '天', false),
    ].join('');
    els.summaryMonth.textContent = `${monthLabel(state.month)}${filterActive() ? ' · 当前筛选' : ''}`;
    const basis = state.data.basis || '已确认实际日期；更正草稿不计入。';
    const latest = state.latest ? `最近确认实际日期：${state.latest}。` : '尚无已确认实际日期。';
    els.basis.textContent = `${basis} ${latest}完成数为工序-车厢明细；进行中记录跨日可重复，不表示当前待办；配送仅计条数。`;
  }

  function renderGrid() {
    if (!state.data) return;
    const totalDays = daysInMonth(state.month);
    const byDate = new Map(state.data.days.map((day) => [day.date, day]));
    const parsed = parseMonthKey(state.month);
    if (!parsed || !totalDays) return;
    const firstWeekday = new Date(parsed.year, parsed.month - 1, 1).getDay();
    const lead = (firstWeekday + 6) % 7;
    const today = todayKey();
    const parts = [];

    for (let index = 0; index < lead; index += 1) {
      parts.push('<span class="calendar-blank" aria-hidden="true"></span>');
    }

    for (let dayNumber = 1; dayNumber <= totalDays; dayNumber += 1) {
      const dateKey = `${state.month}-${pad2(dayNumber)}`;
      const day = byDate.get(dateKey);
      const stats = dayStats(day);
      const hasRecord = statsHasRecord(stats);
      const weekday = weekdayOf(dateKey);
      const isToday = dateKey === today;
      const isSelected = dateKey === state.selectedDate;
      const classes = ['day-cell'];
      classes.push(hasRecord ? 'has-record' : 'no-record');
      if (isToday) classes.push('today');
      if (isSelected) classes.push('selected');
      if (weekday === 0 || weekday === 6) classes.push('weekend');

      const labelParts = [
        `${parsed.year}年${parsed.month}月${dayNumber}日`,
        WEEKDAY_LONG[weekday],
      ];
      if (isToday) labelParts.push('今天');
      if (hasRecord) {
        labelParts.push(`确认回顾${stats.plans.length}份`);
        labelParts.push(`完成${stats.completed}工序车厢`);
        labelParts.push(`进行中${stats.inProgress}`);
        if (stats.abnormal > 0) labelParts.push(`异常${stats.abnormal}`);
        labelParts.push(`配送${stats.deliveryLines}条`);
      } else {
        labelParts.push('无确认记录');
      }
      labelParts.push('点击查看当日明细');

      const runChip = `<span class="chip chip-run${stats.inProgress === 0 ? ' is-zero' : ''}" title="进行中 ${fmt(stats.inProgress)} 项（工序·车厢）">
        <span class="chip-dot" aria-hidden="true"></span><span class="chip-label">进行</span><span class="chip-num">${fmt(stats.inProgress)}</span>
      </span>`;
      const badChip = `<span class="chip ${stats.abnormal > 0 ? 'chip-bad' : 'is-zero'}" title="异常 ${fmt(stats.abnormal)} 条（生产受阻与配送失败）">
        <span class="chip-dot" aria-hidden="true"></span><span class="chip-label">异常</span><span class="chip-num">${fmt(stats.abnormal)}</span>
      </span>`;

      parts.push(`<button type="button" class="${classes.join(' ')}" data-date="${dateKey}" aria-pressed="${isSelected ? 'true' : 'false'}"${isToday ? ' aria-current="date"' : ''} aria-label="${esc(labelParts.join('，'))}">
        <span class="day-top">
          <span class="day-num">${dayNumber}</span>
          ${isToday ? '<span class="day-today">今天</span>' : ''}
          <span class="day-week">${WEEKDAY_LONG[weekday].replace('周', '')}</span>
        </span>
        ${hasRecord ? `
          <span class="day-main"><strong>${cellNum(stats.completed)}</strong><span class="label-long">完成工序·车厢</span><span class="label-short">完成</span></span>
          <span class="day-sub">${runChip}${badChip}</span>
          <span class="day-foot">回顾 ${cellNum(stats.plans.length)} · 配送 ${cellNum(stats.deliveryLines)}</span>
        ` : '<span class="day-empty">无确认记录</span>'}
      </button>`);
    }

    els.grid.innerHTML = parts.join('');
  }

  function renderDetails(dateKey) {
    if (!state.data) {
      els.details.innerHTML = '<div class="details-empty"><p>正在读取当日明细…</p></div>';
      return;
    }
    if (!dateKey) {
      els.details.innerHTML = '<div class="details-empty"><p>点击日历中的日期查看当日明细。</p></div>';
      return;
    }
    const day = state.data.days.find((item) => item.date === dateKey);
    const parsed = parseDateKey(dateKey);
    if (!day || !parsed) {
      els.details.innerHTML = '<div class="details-empty"><p>未找到该日期的数据，请刷新后重试。</p></div>';
      return;
    }

    const stats = dayStats(day);
    const hasRecord = statsHasRecord(stats);
    const dateHeading = `${parsed.year}年${parsed.month}月${parsed.day}日`;
    const weekday = WEEKDAY_LONG[weekdayOf(dateKey)];
    const isToday = dateKey === todayKey();
    const subline = `${weekday}${isToday ? ' · 今天' : ''} · 已确认实际`;

    if (!hasRecord) {
      els.details.innerHTML = `<div class="details-head">
          <div>
            <h3>${dateHeading}</h3>
            <p class="details-sub">${subline}</p>
          </div>
          <span class="details-badge is-empty">无确认记录</span>
        </div>
        <div class="details-empty">
          <p class="empty-title">当日无确认回顾记录</p>
          <p>未记录不等于未完成。只有确认后的回顾才会计入实际；计划排程、回顾草稿与未确认的更正不会出现在这里。</p>
          <p class="hint">如当天确有生产或配送，请到「完成回顾」登记并确认。</p>
          <a class="plan-link" href="/completion-review">前往完成回顾 →</a>
        </div>`;
      return;
    }

    const productionRows = PRODUCTION_ROWS.map(([key, label]) => (
      `<li><span>${label}</span><strong>${fmt(stats[key])}</strong></li>`
    )).join('');
    const deliveryRows = DELIVERY_ROWS.map(([key, label]) => (
      `<li><span>${label}</span><strong>${fmt(stats[key])}</strong></li>`
    )).join('');
    const trainText = stats.trains.length
      ? stats.trains.map((train) => `${esc(train)}车`).join('、')
      : '';
    const plansHtml = stats.plans.length
      ? `<ul class="plan-list">${stats.plans.map((plan) => {
        const name = planName(plan);
        const url = safeReviewUrl(plan.review_url);
        return `<li class="plan-card">
            <h5>${esc(name)}</h5>
            <p class="plan-meta"><span>实际 ${esc(dateOrDash(plan.actual_date))}</span><span>计划 ${esc(dateOrDash(plan.plan_date))}</span></p>
            <p class="plan-stats"><span>完成 <strong>${fmt(plan.completed_cars)}</strong> / ${fmt(plan.total_cars)} 工序·车厢</span><span>配送 <strong>${fmt(plan.delivery_lines)}</strong> 条</span></p>
            <a class="plan-link" href="${esc(url)}" aria-label="${esc(`打开回顾：${name}`)}">打开回顾 →</a>
          </li>`;
      }).join('')}</ul>`
      : '<p class="details-note">该日计数来自已确认回顾，但没有可列出的计划清单。</p>';

    els.details.innerHTML = `<div class="details-head">
        <div>
          <h3>${dateHeading}</h3>
          <p class="details-sub">${subline}</p>
        </div>
        <span class="details-badge">${stats.plans.length ? `${fmt(stats.plans.length)} 份回顾` : '已确认'}</span>
      </div>
      <div class="detail-kpis">
        <div class="detail-kpi"><span>完成</span><strong>${fmt(stats.completed)}</strong><small>工序·车厢</small></div>
        <div class="detail-kpi"><span>进行中</span><strong>${fmt(stats.inProgress)}</strong><small>工序·车厢</small></div>
        <div class="detail-kpi${stats.abnormal > 0 ? ' is-alert' : ''}"><span>异常</span><strong>${fmt(stats.abnormal)}</strong><small>条</small></div>
        <div class="detail-kpi"><span>配送记录</span><strong>${fmt(stats.deliveryLines)}</strong><small>条</small></div>
      </div>
      <div class="breakdown">
        <h4>生产状态（工序·车厢）</h4>
        <ul class="status-list">${productionRows}</ul>
      </div>
      <div class="breakdown">
        <h4>配送状态（记录条数，不累加数量）</h4>
        <ul class="status-list">${deliveryRows}</ul>
      </div>
      <p class="details-note">涉及工序 <strong>${fmt(stats.operations)}</strong> 项，整道工序完成 <strong>${fmt(stats.completedOperations)}</strong> 项。${trainText ? `列车：${trainText}。` : ''}</p>
      <div class="plans-head">
        <h4>当日确认回顾</h4>
        <span class="plan-count">${fmt(stats.plans.length)} 份</span>
      </div>
      ${plansHtml}
      <p class="details-foot">完成与进行中均为工序-车厢明细，不是列车数量，也不是当日唯一车厢数；配送为记录条数，不累加物料数量。涉及工序按当日安排计，不跨日去重。更正保存但未确认时，仍以最近一次确认结果为实际。</p>`;
  }

  function chooseDate() {
    if (!state.data || !state.data.days.length) return null;
    const dates = new Set(state.data.days.map((day) => day.date));
    if (state.selectedDate && state.selectedDate.slice(0, 7) === state.month && dates.has(state.selectedDate)) {
      return state.selectedDate;
    }
    const today = todayKey();
    if (today.slice(0, 7) === state.month && dates.has(today)) return today;
    const firstRecord = state.data.days.find((day) => dayHasRecord(day));
    if (firstRecord) return firstRecord.date;
    return state.data.days[0].date;
  }

  function selectDate(dateKey, options) {
    if (!state.data || !state.data.days.some((day) => day.date === dateKey)) return;
    state.selectedDate = dateKey;
    const buttons = els.grid.querySelectorAll('button[data-date]');
    buttons.forEach((button) => {
      const selected = button.getAttribute('data-date') === dateKey;
      button.classList.toggle('selected', selected);
      button.setAttribute('aria-pressed', selected ? 'true' : 'false');
    });
    renderDetails(dateKey);
    if (options && options.scroll && window.matchMedia('(max-width: 1199px)').matches) {
      const card = els.details.closest('.details-card');
      if (card) {
        const behavior = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
        card.scrollIntoView({ behavior, block: 'start' });
      }
    }
  }

  function rebuildTrainOptions() {
    const trains = new Set();
    state.batches.forEach((batch) => {
      if (batch && typeof batch.train_id === 'string' && batch.train_id) trains.add(batch.train_id);
    });
    if (state.data) {
      state.data.days.forEach((day) => {
        const stats = dayStats(day);
        stats.trains.forEach((train) => trains.add(train));
      });
    }
    if (state.train) trains.add(state.train);
    const list = [...trains].sort((left, right) => String(left).localeCompare(String(right), 'zh-CN', { numeric: true }));
    els.train.innerHTML = '<option value="">全部列车</option>' + list.map((train) => (
      `<option value="${esc(train)}">${esc(`${train}车`)}</option>`
    )).join('');
    els.train.value = list.includes(state.train) ? state.train : '';
    if (els.train.value !== state.train) state.train = els.train.value;
  }

  function rebuildBatchOptions() {
    const applicable = state.batches.filter((batch) => !state.train || batch.train_id === state.train);
    const sorted = applicable.slice().sort((left, right) => {
      const trainCompare = String(left.train_id || '').localeCompare(String(right.train_id || ''), 'zh-CN', { numeric: true });
      return trainCompare || batchLabel(left).localeCompare(batchLabel(right), 'zh-CN', { numeric: true });
    });
    const labels = sorted.map((batch) => batchLabel(batch));
    const counts = labels.reduce((map, label) => map.set(label, (map.get(label) || 0) + 1), new Map());
    const used = new Map();
    const options = sorted.map((batch, index) => {
      const base = labels[index];
      let text = base;
      if (counts.get(base) > 1) {
        const next = (used.get(base) || 0) + 1;
        used.set(base, next);
        text = `${base}（${next}）`;
      }
      return `<option value="${esc(batch.batch_id)}">${esc(text)}</option>`;
    });
    let extra = '';
    if (state.batch && !applicable.some((batch) => batch.batch_id === state.batch)) {
      const known = state.batches.find((batch) => batch.batch_id === state.batch);
      if (known) {
        extra = `<option value="${esc(state.batch)}">${esc(batchLabel(known))}（当前列车不适用）</option>`;
      } else {
        extra = `<option value="${esc(state.batch)}">所选批次（无匹配）</option>`;
      }
    }
    els.batch.innerHTML = '<option value="">全部检修批次</option>' + options.join('') + extra;
    els.batch.value = state.batch || '';
  }

  function updateFilterHint() {
    els.filterHint.textContent = `当前筛选：${filterLabel()}。切换列车时会清除不适用批次。`;
  }

  function updateLatestButton() {
    if (state.latest) {
      const latestMonth = state.latest.slice(0, 7);
      els.latest.disabled = false;
      els.latest.title = `最近有确认记录的月份：${monthLabel(latestMonth)}（最近实际日期 ${state.latest}）`;
      els.latest.setAttribute('aria-label', `跳转到最近有确认记录的月份：${monthLabel(latestMonth)}`);
    } else {
      els.latest.disabled = true;
      els.latest.title = '尚无已确认实际日期';
      els.latest.setAttribute('aria-label', '尚无已确认实际日期，最近记录月不可用');
    }
  }

  function updateStatusFromData() {
    const stats = monthStats();
    const scope = filterActive() ? `（${filterLabel()}）` : '';
    if (stats.reviews === 0 && stats.recordedDays === 0) {
      setStatus(`${monthLabel(state.month)}${scope}暂无已确认回顾记录。未记录不等于未完成；计划排程与回顾草稿不计入实际。`, 'info');
      return;
    }
    setStatus(`${monthLabel(state.month)} 已读取 ${stats.reviews} 份确认回顾，完成 ${fmt(stats.completed)} 工序·车厢。点击日期查看明细。`, 'success');
  }

  function syncUrl() {
    const params = new URLSearchParams();
    params.set('month', state.month);
    if (state.train) params.set('train_id', state.train);
    if (state.batch) params.set('batch_id', state.batch);
    const search = params.toString();
    const next = `${window.location.pathname}${search ? `?${search}` : ''}`;
    if (next !== `${window.location.pathname}${window.location.search}`) {
      try {
        window.history.replaceState(null, '', next);
      } catch (error) {
        // URL 回查是增强能力；写入失败不影响页面读取。
      }
    }
  }

  function loadingMarkup() {
    return `<div class="calendar-placeholder">
      <span class="spinner" aria-hidden="true"></span>
      <p>正在读取 ${esc(monthLabel(state.month))} 的确认记录…</p>
    </div>`;
  }

  function renderFailure(error) {
    const message = shortError(error);
    state.data = null;
    state.selectedDate = null;
    renderSummary();
    els.summaryMonth.textContent = `${monthLabel(state.month)} · 未加载`;
    els.basis.textContent = '加载失败后不保留旧数据，避免把旧结果误读为当前筛选。';
    els.grid.innerHTML = `<div class="calendar-placeholder is-error">
      <strong>日历加载失败</strong>
      <p>${esc(message)}</p>
      <p>请点击上方「刷新」重试；旧数据已清除。</p>
    </div>`;
    els.details.innerHTML = `<div class="details-empty">
      <p class="empty-title">暂时无法显示当日明细</p>
      <p>${esc(message)}</p>
      <p>请点击刷新重试。</p>
    </div>`;
    updateLatestButton();
    setStatus(`读取失败：${message}`, 'error');
  }

  function applyData(payload) {
    if (!payload || typeof payload !== 'object' || !Array.isArray(payload.days)) {
      throw new Error('日历数据格式异常，请刷新重试。');
    }
    const requestedMonth = state.month;
    const payloadMonth = parseMonthKey(payload.month) ? payload.month : requestedMonth;
    const byDate = new Map();
    payload.days.forEach((day) => {
      if (day && typeof day === 'object' && parseDateKey(day.date)) byDate.set(day.date, day);
    });
    const days = [...byDate.values()].sort((left, right) => left.date.localeCompare(right.date));
    const batches = [];
    const seenBatches = new Set();
    if (Array.isArray(payload.batches)) {
      payload.batches.forEach((batch) => {
        if (!batch || typeof batch !== 'object') return;
        if (typeof batch.batch_id !== 'string' || !batch.batch_id) return;
        if (seenBatches.has(batch.batch_id)) return;
        seenBatches.add(batch.batch_id);
        batches.push({
          batch_id: batch.batch_id,
          train_id: typeof batch.train_id === 'string' ? batch.train_id : '',
          label: typeof batch.label === 'string' ? batch.label : '',
        });
      });
    }
    state.data = {
      month: payloadMonth,
      days,
      basis: typeof payload.basis === 'string' ? payload.basis : '',
    };
    state.month = payloadMonth;
    state.batches = batches;
    state.latest = parseDateKey(payload.latest_actual_date) ? payload.latest_actual_date : null;
    state.selectedDate = chooseDate();
    updateMonthHeadings();
    rebuildTrainOptions();
    rebuildBatchOptions();
    updateFilterHint();
    updateLatestButton();
    renderSummary();
    renderGrid();
    renderDetails(state.selectedDate);
    updateStatusFromData();
    syncUrl();
  }

  async function getToken(signal, force) {
    if (!force && state.token) return state.token;
    const response = await fetch('/api/state', {
      method: 'GET',
      cache: 'no-store',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
      signal,
    });
    if (!response.ok) throw new Error(`无法建立本机会话（HTTP ${response.status}）`);
    let payload = null;
    try {
      payload = await response.json();
    } catch (error) {
      throw new Error('本机会话返回格式异常。');
    }
    if (!payload || typeof payload.token !== 'string' || !payload.token) {
      throw new Error('本机会话缺少访问凭据。');
    }
    state.token = payload.token;
    return payload.token;
  }

  function postCalendar(token, signal) {
    const body = { month: state.month };
    if (state.train) body.train_id = state.train;
    if (state.batch) body.batch_id = state.batch;
    return fetch('/api/completion/calendar', {
      method: 'POST',
      cache: 'no-store',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
        'X-Editor-Token': token,
      },
      body: JSON.stringify(body),
      signal,
    });
  }

  async function readJson(response) {
    const text = await response.text();
    if (!text) return null;
    try {
      return JSON.parse(text);
    } catch (error) {
      return null;
    }
  }

  function apiMessage(body, status) {
    if (body && body.issue && typeof body.issue.message === 'string' && body.issue.message.trim()) {
      return body.issue.message.trim();
    }
    if (body && typeof body.error === 'string' && body.error.trim()) {
      return body.error.trim();
    }
    return `读取失败（HTTP ${status}）`;
  }

  async function requestCalendar(seq, signal) {
    let token = await getToken(signal, false);
    let response = await postCalendar(token, signal);
    if (response.status === 403) {
      state.token = null;
      token = await getToken(signal, true);
      response = await postCalendar(token, signal);
    }
    if (seq !== state.seq) return;
    const body = await readJson(response);
    if (seq !== state.seq) return;
    if (!response.ok) throw new Error(apiMessage(body, response.status));
    applyData(body);
  }

  function load() {
    if (!parseMonthKey(state.month)) state.month = currentMonthKey();
    const seq = ++state.seq;
    if (state.controller) state.controller.abort();
    const controller = new AbortController();
    state.controller = controller;
    state.loading = true;
    state.data = null;

    updateMonthHeadings();
    updateFilterHint();
    syncUrl();
    renderSummary();
    els.summaryMonth.textContent = `${monthLabel(state.month)} · 读取中`;
    els.basis.textContent = '正在读取数据依据…';
    els.grid.setAttribute('aria-busy', 'true');
    els.details.setAttribute('aria-busy', 'true');
    els.grid.innerHTML = loadingMarkup();
    els.details.innerHTML = '<div class="details-empty"><p>正在读取当日明细…</p></div>';
    const scope = filterActive() ? `（${filterLabel()}）` : '';
    setStatus(`正在读取 ${monthLabel(state.month)}${scope} 的确认记录…`, 'loading');

    requestCalendar(seq, controller.signal)
      .catch((error) => {
        if (error && error.name === 'AbortError') return;
        if (seq !== state.seq) return;
        renderFailure(error);
      })
      .finally(() => {
        if (seq !== state.seq) return;
        state.loading = false;
        els.grid.removeAttribute('aria-busy');
        els.details.removeAttribute('aria-busy');
      });
  }

  function goToMonth(nextMonth) {
    if (!parseMonthKey(nextMonth)) return;
    state.month = nextMonth;
    state.selectedDate = null;
    load();
  }

  function readUrl() {
    const params = new URLSearchParams(window.location.search);
    const month = params.get('month');
    const train = params.get('train_id');
    const batch = params.get('batch_id');
    state.month = parseMonthKey(month) ? month : currentMonthKey();
    state.train = typeof train === 'string' && /^[A-Za-z0-9_-]{1,32}$/.test(train) ? train : '';
    state.batch = typeof batch === 'string' && /^[A-Za-z0-9_-]{1,96}$/.test(batch) ? batch : '';
    state.selectedDate = null;
  }

  function bindEvents() {
    els.prev.addEventListener('click', () => goToMonth(shiftMonth(state.month, -1)));
    els.next.addEventListener('click', () => goToMonth(shiftMonth(state.month, 1)));
    els.today.addEventListener('click', () => goToMonth(currentMonthKey()));
    els.latest.addEventListener('click', () => {
      if (!state.latest) return;
      goToMonth(state.latest.slice(0, 7));
    });
    els.refresh.addEventListener('click', load);

    els.month.addEventListener('change', () => {
      const value = els.month.value;
      if (!parseMonthKey(value)) {
        els.month.value = state.month;
        setStatus('请选择有效月份。', 'error');
        return;
      }
      if (value === state.month) return;
      state.month = value;
      state.selectedDate = null;
      load();
    });

    els.train.addEventListener('change', () => {
      state.train = els.train.value;
      if (state.batch) {
        const selected = state.batches.find((batch) => batch.batch_id === state.batch);
        if (selected && state.train && selected.train_id !== state.train) state.batch = '';
      }
      rebuildBatchOptions();
      updateFilterHint();
      load();
    });

    els.batch.addEventListener('change', () => {
      state.batch = els.batch.value;
      updateFilterHint();
      load();
    });

    els.grid.addEventListener('click', (event) => {
      const target = event.target instanceof Element ? event.target.closest('button[data-date]') : null;
      if (!target || !els.grid.contains(target)) return;
      const dateKey = target.getAttribute('data-date');
      if (!dateKey) return;
      selectDate(dateKey, { scroll: true });
    });

    window.addEventListener('popstate', () => {
      readUrl();
      updateMonthHeadings();
      load();
    });
  }

  function init() {
    readUrl();
    bindEvents();
    updateMonthHeadings();
    renderSummary();
    els.summaryMonth.textContent = '—';
    updateFilterHint();
    setStatus('正在建立本机会话并读取日历…', 'loading');
    load();
  }

  init();
})();
