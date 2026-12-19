'use strict';
/* 车间仪表展示页：已完成工作情况 + 系统日期今天计划工作情况 */
(function () {
  const WB = window.WB;
  if (!WB) return;

  const $ = function (id) { return document.getElementById(id); };
  const esc = WB.esc;

  function trainTone(trainId) {
    const num = parseInt(String(trainId || '').replace(/\D+/g, ''), 10);
    return 'is-t' + (Number.isFinite(num) ? (num % 6) : 0);
  }

  function formatCars(cars) {
    const list = (Array.isArray(cars) ? cars : []).map(Number).sort(function (a, b) { return a - b; });
    if (!list.length) return '—';
    if (list.length === 6) return '1–6厢';
    return list.join('/') + '厢';
  }

  function gaugeSvg(percent, label) {
    const hasVal = percent !== null && percent !== undefined && Number.isFinite(Number(percent));
    const pct = hasVal ? Math.max(0, Math.min(100, Number(percent))) : 0;
    const r = 40;
    const c = 2 * Math.PI * r;
    const offset = c * (1 - pct / 100);
    return '<svg class="db-gauge-svg" viewBox="0 0 100 100" role="img" aria-label="' + esc(label) + ' ' + (hasVal ? pct + '%' : '暂无') + '">' +
      '<circle class="db-gauge-track" cx="50" cy="50" r="' + r + '"></circle>' +
      '<circle class="db-gauge-fill" cx="50" cy="50" r="' + r + '" stroke-dasharray="' + c.toFixed(1) + '" stroke-dashoffset="' + offset.toFixed(1) + '"></circle>' +
      '<text class="db-gauge-text" x="50" y="53" text-anchor="middle">' + (hasVal ? (pct + '%') : '—') + '</text>' +
      '</svg>';
  }

  function opStatusBadge(op) {
    const total = (op.cars || []).length;
    const done = (op.completed_cars || []).length;
    const blocked = (op.blocked_cars || []).length;
    const inProg = (op.in_progress_cars || []).length;
    if (blocked > 0) return '<span class="wb-badge is-danger">受阻 ' + blocked + '厢</span>';
    if (total > 0 && done >= total) return '<span class="wb-badge is-ok">已完成</span>';
    if (done > 0 || inProg > 0) return '<span class="wb-badge is-info">进行中 ' + done + '/' + total + '</span>';
    if (op.plan_status === 'reviewed') return '<span class="wb-badge is-warn">未完退回</span>';
    return '<span class="wb-badge is-warn">待回顾</span>';
  }

  function renderDashboard(data, day) {
    const project = data.project_progress;
    const actual = day.actual || {};
    const logistics = day.logistics || {};
    const comp = data.completed_work || {};
    const today = data.today_work || {};
    const deliveries = today.deliveries || {};
    const alerts = today.backlog_alerts || {};

    const todayTrainChips = (today.train_ids || []).length
      ? (today.train_ids || []).map(function (t) { return '<span class="rv-train-chip ' + trainTone(t) + '">' + esc(t) + '车</span>'; }).join('')
      : '<span class="db-muted">暂无排产车号</span>';

    const kpisHost = $('dbKpis');
    if (kpisHost) {
      kpisHost.innerHTML =
        '<article class="db-kpi db-kpi-gauge db-project" id="dbProject">' + gaugeSvg(project.percent, '项目交付进度') +
        '<div class="db-kpi-body"><span class="db-kpi-label">项目交付进度</span>' +
        '<strong>' + project.archived_trains + ' <small>/ ' + project.capacity + ' 列已归档</small></strong>' +
        '<span class="db-kpi-sub">按车号去重 · ' + (project.archived_trains > project.capacity ? '超出容量，请核对车号' : '剩余 ' + project.remaining_trains + ' 列') + '</span></div></article>' +
        '<article class="db-kpi db-kpi-gauge">' + gaugeSvg(comp.overall_percent, '工序车厢完工率') +
        '<div class="db-kpi-body"><span class="db-kpi-label">整体工序车厢完工率</span>' +
        '<strong>' + esc(comp.total_completed_cars || 0) + ' <small>/ ' + esc(comp.total_scope_cars || 0) + ' 车厢</small></strong>' +
        '<span class="db-kpi-sub">累计已确认回顾 ' + esc(comp.total_reviewed_plans || 0) + ' 份日计划</span></div></article>' +
        '<article class="db-kpi db-kpi-today"><span class="db-kpi-label">生产安排（' + esc(today.date || '') + '）</span>' +
        '<strong class="db-kpi-big">' + esc((today.operations || []).length) + ' <small>道排产工序</small></strong>' +
        '<span class="db-kpi-sub">确认 ' + esc(today.plan_count || 0) + ' 份（已回顾 ' + esc(today.reviewed_count || 0) + ' · 待回顾 ' + esc(today.pending_review_count || 0) + '）' +
        (today.draft_count ? (' · 草稿 ' + today.draft_count) : '') + '</span></article>' +
        '<article class="db-kpi"><span class="db-kpi-label">作业车号与待办预警</span>' +
        '<div class="rv-train-chips" style="margin:6px 0">' + todayTrainChips + '</div>' +
        '<span class="db-kpi-sub">待办可排 ' + esc(alerts.selectable || 0) + ' 项' +
        (alerts.blocked ? (' · <strong class="rv-kpi-danger">受阻 ' + alerts.blocked + '</strong>') : '') +
        (alerts.overdue ? (' · <strong class="rv-kpi-warn">滞后 ' + alerts.overdue + '</strong>') : '') + '</span></article>';
    }

    $('ovKpis').innerHTML = [
      ['在修', comp.active_count + ' 列'],
      ['归档', comp.archived_count + ' 批 · ' + comp.total_records + ' 份记录单'],
      ['当日实绩', actual.status === 'ok' ? '完成 ' + actual.completed_operations + ' / ' + actual.operations + ' 道' : actual.status === 'empty' ? '暂无已确认记录' : '读取失败'],
      ['当日物流（按生成时间）', logistics.status === 'error' ? '读取失败' : (logistics.snapshots || 0) + ' 份快照 · 已求解 ' + (logistics.solved_results || 0) + ' 份']
    ].map(([label, value]) => '<div><span>' + esc(label) + '</span><strong>' + esc(value) + '</strong></div>').join('');

    const todayHost = $('dbTodayPanel');
    if (todayHost) {
      const ops = today.operations || [];
      const delTotal = Number(deliveries.total || 0);
      const delDone = Number(deliveries.delivered || 0);
      const delPct = delTotal > 0 ? Math.round((delDone * 100) / delTotal) : 0;
      const delBar = delTotal > 0
        ? '<div class="db-sub-bar"><div class="db-sub-bar-head"><span>计划配送物料</span><span>已送达 ' + delDone + ' / ' + delTotal + ' 条（' + delPct + '%） · 已全量签收 ' + esc(deliveries.received || 0) + ' 条</span></div>' +
          '<div class="ov-progress-meter" style="margin:5px 0 0"><span style="width:' + delPct + '%"></span></div></div>'
        : '<div class="db-sub-bar"><div class="db-sub-bar-head"><span>计划配送物料</span><span>暂无配送条目</span></div></div>';

      const opsHtml = ops.length
        ? '<div class="wb-table-wrap ops-table-region" tabindex="0" role="region" aria-label="当日计划工序"><table class="wb-table"><thead><tr><th>时段</th><th>车号</th><th>工序名称</th><th>车厢</th><th>状态</th></tr></thead><tbody>' +
          ops.map(function (op) {
            return '<tr><td><strong>H' + esc(op.start_hour) + '–H' + esc(op.end_hour) + '</strong></td>' +
              '<td><span class="rv-train-chip ' + trainTone(op.train_id) + '">' + esc(op.train_id) + '车</span></td>' +
              '<td><strong>' + esc(op.name) + '</strong></td>' +
              '<td>' + esc(formatCars(op.cars)) + '</td>' +
              '<td>' + opStatusBadge(op) + '</td></tr>';
          }).join('') + '</tbody></table></div>'
        : '<div class="wb-empty">所选日期（' + esc(today.date || '') + '）尚无已确认的日计划。<div style="margin-top:8px"><button type="button" class="wb-btn wb-btn-sm wb-btn-primary" data-db-go="daily-ops">立即前往日常排产</button></div></div>';

      const planLinks = (today.plans || []).length
        ? '<div class="db-plan-pills">' + (today.plans || []).map(function (p) {
            return '<button type="button" class="wb-btn wb-btn-sm" data-db-plan="' + esc(p.plan_id) + '">' + esc(p.display_name || p.plan_id) + '（' + (p.status === 'reviewed' ? '已回顾' : '待回顾') + '）</button>';
          }).join('') + '</div>'
        : '';

      todayHost.innerHTML =
        '<div class="wb-card-header"><div><h3 class="wb-card-title">当日作业与配送</h3>' +
        '<p class="wb-card-subtitle">' + esc(today.date || '') + '（星期' + esc(data.weekday || '') + '）已确认排产工序与配送实绩</p></div>' +
        '<div class="wb-inline-actions"><button type="button" class="wb-btn wb-btn-sm" data-db-go="daily-ops" data-date="' + esc(today.date) + '">去排产</button>' +
        '<button type="button" class="wb-btn wb-btn-sm" data-db-go="review-calendar" data-db-tab="review" data-date="' + esc(today.date) + '">去回顾</button></div></div>' +
        delBar + planLinks + opsHtml;
    }

    const compHost = $('dbCompletedPanel');
    if (compHost) {
      const archived = comp.archived_batches || [];
      const active = comp.active_batches || [];
      const recent = comp.recent_completed_plans || [];

      const vehicleCards = active.concat(archived).slice(0, 6);
      const vehicleHtml = vehicleCards.length
        ? '<div class="db-vehicle-list">' + vehicleCards.map(function (b) {
            const pct = b.percent === null || b.percent === undefined ? 0 : Math.max(0, Math.min(100, Number(b.percent)));
            const isArch = b.batch_status === 'archived';
            return '<div class="db-vehicle-row' + (isArch ? ' is-archived' : '') + '">' +
              '<div class="db-vehicle-head"><div><span class="rv-train-chip ' + trainTone(b.train_id) + '">' + esc(b.train_id) + '车</span> ' +
              '<strong>' + esc(b.batch_label || b.batch_id) + '</strong> ' +
              (isArch ? '<span class="wb-badge is-ok">已归档交付</span>' : '<span class="wb-badge is-info">在修中</span>') + '</div>' +
              '<span class="db-pct">' + (b.percent === null || b.percent === undefined ? '待核对' : (b.percent + '%')) + '</span></div>' +
              '<div class="ov-progress-meter" style="margin:6px 0 4px"><span style="width:' + pct + '%"></span></div>' +
              '<div class="db-vehicle-foot"><span>完成 ' + esc(b.completed) + '/' + esc(b.total) + ' 车厢 · ' + esc(isArch ? ('交付 ' + (b.delivered_date || '—')) : (b.start_date ? (b.start_date + ' ~ ' + (b.end_date || b.start_date)) : '待排产')) + '</span>' +
              '<button type="button" class="wb-btn wb-btn-sm wb-btn-ghost" data-db-archive="' + esc(b.batch_id) + '">档案（' + esc(b.record_count || 0) + '单）</button></div></div>';
          }).join('') + '</div>'
        : '<div class="wb-empty">暂无车辆检修进度记录。</div>';

      const recentHtml = recent.length
        ? '<ul class="db-recent-list">' + recent.map(function (r) {
            const tChips = (r.train_ids || []).map(function (t) { return '<span class="rv-train-chip ' + trainTone(t) + '">' + esc(t) + '车</span>'; }).join(' ');
            return '<li><div><div class="ops-meta">' + tChips + '<strong>' + esc(r.display_name || r.plan_id) + '</strong></div>' +
              '<div class="ops-proc-sub">实绩日期 ' + esc(r.actual_date) + ' · 完成 ' + esc(r.completed_cars) + '/' + esc(r.total_cars) + ' 车厢' +
              (r.blocked_cars ? (' · 受阻 ' + r.blocked_cars) : '') + '</div></div>' +
              '<button type="button" class="wb-btn wb-btn-sm wb-btn-ghost" data-db-plan="' + esc(r.plan_id) + '">查看回顾</button></li>';
          }).join('') + '</ul>'
        : '<div class="wb-empty">尚无已确认完工回顾记录。</div>';

      compHost.innerHTML =
        '<div class="wb-card-header"><div><h3 class="wb-card-title">车辆进度与交付</h3>' +
        '<p class="wb-card-subtitle">在修优先 · 最多显示 6 个批次</p></div>' +
        '<button type="button" class="wb-btn wb-btn-sm" data-db-go="vehicle-archive">查看全部完工归档</button></div>' +
        vehicleHtml +
        '<details class="db-recents"><summary>近期已确认实绩回顾</summary>' + recentHtml + '</details>';
    }
  }

  function mount(container) {
    container.addEventListener('click', function (event) {
      const go = event.target.closest('[data-db-go]');
      if (go) {
        const view = go.getAttribute('data-db-go');
        const tab = go.getAttribute('data-db-tab');
        const date = go.dataset.date;
        const params = tab ? { tab } : {};
        if (view === 'review-calendar' && date) Object.assign(params, { from: date, to: date, status: 'active' });
        if (view === 'daily-ops' && date) params.date = date;
        WB.navigate(view, params);
        return;
      }
      const planBtn = event.target.closest('[data-db-plan]');
      if (planBtn) {
        WB.navigate('review-calendar', { tab: 'review', plan_id: planBtn.getAttribute('data-db-plan') });
        return;
      }
      const archBtn = event.target.closest('[data-db-archive]');
      if (archBtn) {
        WB.navigate('vehicle-archive', { batch_id: archBtn.getAttribute('data-db-archive') });
      }
    });
  }

  WB.dashboard = { mount: mount, render: renderDashboard };
})();
