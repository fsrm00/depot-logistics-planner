'use strict';
(function () {
  const $ = function (id) { return document.getElementById(id); };
  const P = window.Portal;
  let boot = null;
  let loading = false;
  let progressModel = null;
  let progressBusy = false;

  const PRODUCTION_LABELS = {
    not_started: '未开始', in_progress: '进行中', blocked: '受阻', completed: '已完成',
  };
  const DELIVERY_LABELS = {
    pending: '待配送', in_transit: '配送中', delivered: '已送达', failed: '失败',
  };

  function setBadge(id, block) {
    const node = $(id);
    if (!node) return;
    const status = block && block.status;
    node.className = 'portal-badge ' + (status === 'ok' ? 'ok' : status === 'empty' ? 'empty' : status === 'error' ? 'error' : '');
    node.textContent = status === 'ok' ? '已读取' : status === 'empty' ? '无记录' : status === 'error' ? '加载失败' : '读取中';
  }

  function emptyNode(message, extra) {
    const wrap = document.createElement('div');
    const note = document.createElement('p');
    note.className = 'portal-note';
    note.textContent = message;
    wrap.append(note);
    if (extra) wrap.append(extra);
    return wrap;
  }

  async function renderOverall(block) {
    const host = $('overallBlock');
    host.replaceChildren();
    if (!block || block.status === 'error') {
      P.showError(host, block || new Error('整体进度未返回'), refresh);
      return;
    }
    if (!block.rows || !block.rows.length) {
      host.append(emptyNode(block.message || '暂无车辆检修批次，尚不能计算整体进度。'));
      return;
    }
    const previous = progressModel;
    const available = new Set(block.rows.map(row => row.train_id));
    progressModel = {
      allRows: block.rows,
      rows: block.rows,
      batches: block.batches || [],
      selected: previous ? new Set([...previous.selected].filter(train => available.has(train))) : available,
      batchIds: previous ? { ...previous.batchIds } : {},
      message: block.message || '',
      basis: block.basis || '',
    };
    if (previous) await requestProgress();
    else renderProgressModel();
  }

  function progressCounts(rows) {
    const total = rows.reduce((n, row) => n + (Number(row.total) || 0), 0);
    const completed = rows.reduce((n, row) => n + (Number(row.completed) || 0), 0);
    const unreported = rows.reduce((n, row) => n + (Number(row.unreported) || 0), 0);
    const remaining = rows.reduce((n, row) => n + (Number(row.remaining) || 0), 0);
    const unknown = rows.reduce((n, row) => n + (Number(row.unknown_tasks) || 0), 0);
    return { total, completed, unreported, remaining, unknown };
  }

  function dateOffset(day, start) {
    return Math.round((Date.parse(day + 'T00:00:00Z') - Date.parse(start + 'T00:00:00Z')) / 86400000);
  }

  function renderProgressModel() {
    const host = $('overallBlock');
    const model = progressModel;
    if (!model) return;
    const rows = model.rows.filter(row => model.selected.has(row.train_id));
    const counts = progressCounts(rows);
    const percent = counts.total && counts.unreported < counts.total
      ? Math.round(counts.completed * 1000 / counts.total) / 10 : null;
    const spanRows = rows.filter(row => row.start_date && row.end_date);
    const start = spanRows.length ? spanRows.map(row => row.start_date).sort()[0] : null;
    const end = spanRows.length ? spanRows.map(row => row.end_date).sort().slice(-1)[0] : null;
    const spanDays = start && end ? dateOffset(end, start) + 1 : 0;
    const trainIds = [...new Set((model.batches || []).map(batch => batch.train_id))];
    const noActual = rows.length > 0 && counts.total > 0 && counts.unreported >= counts.total;
    const noScope = counts.total === 0;
    const meterWidth = percent === null ? 0 : Math.max(0, Math.min(100, percent));

    const controls = '<div class="home-progress-controls" role="group" aria-label="车辆与检修批次">'
      + '<div class="home-train-picks">' + trainIds.map(train => {
        const checked = model.selected.has(train) ? ' checked' : '';
        return '<label class="home-train-pick"><input type="checkbox" data-progress-train="' + P.esc(train) + '"' + checked + '> ' + P.esc(train) + ' 车</label>';
      }).join('') + '</div>'
      + '<div class="home-batch-picks">' + rows.map(row => {
        const options = (model.batches || []).filter(batch => batch.train_id === row.train_id);
        if (options.length <= 1) return '';
        return '<label>' + P.esc(row.train_id) + ' 车检修批次<select data-progress-batch="' + P.esc(row.train_id) + '">'
          + options.map(batch => '<option value="' + P.esc(batch.batch_id) + '"' + (batch.batch_id === row.batch_id ? ' selected' : '') + '>'
            + P.esc(batch.label) + '</option>').join('')
          + '</select></label>';
      }).join('') + '</div></div>';

    let gantt = '<div class="home-gantt-scroll" aria-label="多车共用自然日轴">';
    if (!rows.length) {
      gantt += '<p class="portal-note">请至少勾选一辆车。</p>';
    } else if (!start) {
      gantt += '<p class="portal-note">所选车辆尚无生产安排日期，无法绘制自然日轴；这不代表全部未完成。</p>';
    } else {
      gantt += '<div class="home-gantt-axis" style="grid-template-columns:repeat(' + spanDays + ',minmax(22px,1fr))">'
        + [...new Set([0, 0.25, 0.5, 0.75, 1].map(part => Math.min(spanDays - 1, Math.round((spanDays - 1) * part))))]
          .map(index => {
            const day = new Date(Date.parse(start + 'T00:00:00Z') + index * 86400000).toISOString().slice(0, 10);
            return '<span style="grid-column:' + (index + 1) + '">' + P.esc(day.slice(5)) + '</span>';
          }).join('') + '</div>';
      gantt += rows.map(row => {
        let track;
        if (!row.start_date || !row.end_date) {
          track = '<div class="home-gantt-empty">无生产安排日期</div>';
        } else {
          const offset = dateOffset(row.start_date, start);
          const days = row.days || [];
          const cells = [];
          for (let i = 0; i < dateOffset(row.end_date, row.start_date) + 1; i += 1) {
            const day = new Date(Date.parse(row.start_date + 'T00:00:00Z') + i * 86400000).toISOString().slice(0, 10);
            const record = days.find(item => item.date === day);
            const production = (record && record.production) || {};
            let cls = 'blank';
            if (record) cls = Number(production.blocked) ? 'blocked' : Number(production.completed) ? 'done' : 'working';
            const plans = (record && record.plans) || [];
            const title = day + ' · ' + (record
              ? '已完成 ' + (production.completed || 0) + ' · 进行中 ' + (production.in_progress || 0)
                + ' · 受阻 ' + (production.blocked || 0) + ' · 未开始 ' + (production.not_started || 0)
              : '无确认生产记录');
            const style = 'grid-column:' + (offset + i + 1);
            const href = plans.length ? (plans[0].review_url || '/completion-review') : '';
            cells.push(plans.length
              ? '<a class="home-gantt-cell ' + cls + '" style="' + style + '" title="' + P.esc(title + '；点击追溯该日回顾') + '" href="' + P.esc(href + (href.indexOf('?') >= 0 ? '&' : '?') + 'domain=production&focus=production') + '"></a>'
              : '<span class="home-gantt-cell ' + cls + '" style="' + style + '" title="' + P.esc(title) + '"></span>');
          }
          track = '<div class="home-gantt-track" style="grid-template-columns:repeat(' + spanDays + ',minmax(22px,1fr))">' + cells.join('') + '</div>';
        }
        return '<div class="home-gantt-row"><div class="home-gantt-label"><strong>' + P.esc(row.train_id || '未标车号') + ' 车</strong>'
          + '<span title="' + P.esc(row.batch_label || row.batch_id || '批次未命名') + '">' + P.esc(row.batch_label || row.batch_id || '批次未命名') + '</span>'
          + ((row.source_modes || []).includes('builtin_demo') ? '<span>来源：内置演示样例</span>' : '')
          + '<span>' + (Number(row.total) > 0 && Number(row.unreported) >= Number(row.total) ? '无确认记录' : (typeof row.percent === 'number' ? P.esc(row.percent) + '%' : '范围待核对')) + '</span></div>' + track + '</div>';
      }).join('');
      gantt += '</div>';
    }

    host.innerHTML = '<div class="portal-progress">'
      + '<div><div class="big-number' + (percent === null ? ' muted' : '') + '">'
      + (percent === null ? '尚无确认' : P.esc(percent) + '<small>%</small>') + '</div>'
      + '<div class="portal-meter" role="img" aria-label="整体完成比例 ' + (percent === null ? '暂无' : P.esc(percent) + '%') + '"><span style="width:' + meterWidth + '%"></span></div>'
      + '<div class="portal-state"><span>' + (noScope
        ? '暂无可统计的任务车厢范围'
        : noActual
          ? '尚无已确认完成记录；任务范围 ' + P.esc(counts.total) + ' 个任务车厢'
          : '已确认完成 ' + P.esc(counts.completed) + ' / ' + P.esc(counts.total) + ' 个任务车厢') + '</span>'
      + '<span class="portal-badge">剩余 ' + P.esc(counts.remaining) + '</span></div>'
      + '<p class="basis">周期 ' + P.esc(start || '—') + ' 至 ' + P.esc(end || '—')
      + (spanDays ? '（' + P.esc(spanDays) + ' 个自然日，周期长度不是完成率）' : '')
      + '。未上报 ' + P.esc(counts.unreported) + '；待核对范围 ' + P.esc(counts.unknown) + ' 项。</p>'
      + '<div class="portal-mini-stats">'
      + '<div class="portal-mini-stat"><span>在列车辆</span><strong>' + P.esc(rows.length) + '</strong></div>'
      + '<div class="portal-mini-stat"><span>任务车厢总数</span><strong>' + P.esc(counts.total) + '</strong></div>'
      + '<div class="portal-mini-stat"><span>已确认完成</span><strong>' + (noActual ? '—' : P.esc(counts.completed)) + '</strong></div>'
      + '<div class="portal-mini-stat"><span>未上报</span><strong>' + P.esc(counts.unreported) + '</strong></div>'
      + '</div></div>'
      + '<div class="home-progress-side">' + controls + gantt + '</div></div>';
    if (noActual && model.message) {
      const note = document.createElement('p');
      note.className = 'portal-note warn';
      note.textContent = model.message;
      host.append(note);
    }
    if (model.basis) {
      const basis = document.createElement('p');
      basis.className = 'portal-note';
      basis.textContent = '口径：' + model.basis;
      host.append(basis);
    }
    host.querySelectorAll('[data-progress-train]').forEach(input => {
      input.onchange = () => reloadProgress();
    });
    host.querySelectorAll('[data-progress-batch]').forEach(select => {
      select.onchange = () => reloadProgress();
    });
  }

  async function reloadProgress() {
    if (!progressModel || progressBusy) return;
    progressBusy = true;
    try {
      const selected = [...document.querySelectorAll('[data-progress-train]')]
        .filter(input => input.checked).map(input => input.dataset.progressTrain);
      progressModel.selected = new Set(selected);
      document.querySelectorAll('[data-progress-batch]').forEach(select => {
        progressModel.batchIds[select.dataset.progressBatch] = select.value;
      });
      await requestProgress();
    } catch (error) {
      $('overallBlock').replaceChildren();
      P.showError($('overallBlock'), error, refresh);
    } finally {
      progressBusy = false;
    }
  }

  async function requestProgress() {
      const selected = [...progressModel.selected];
      if (!selected.length) {
        progressModel.rows = [];
        renderProgressModel();
        return;
      }
      const result = await P.api('completion/vehicle-progress', { train_ids: selected, batch_ids: progressModel.batchIds });
      progressModel.rows = result.rows || [];
      progressModel.batches = result.batches || progressModel.batches;
      progressModel.basis = result.basis || progressModel.basis;
      progressModel.message = '';
      renderProgressModel();
  }

  function renderDayProduction(block) {
    const host = $('dayProductionBody');
    setBadge('dayProductionBadge', block);
    host.replaceChildren();
    if (!block || block.status === 'error') {
      P.showError(host, block || new Error('生产安排未返回'), refresh);
      return;
    }
    const rows = [];
    rows.push('<dt>已确认安排</dt><dd>' + P.esc(block.confirmed_count || 0) + ' 条</dd>');
    rows.push('<dt>未确认草稿</dt><dd>' + P.esc(block.draft_count || 0) + ' 份</dd>');
    const summary = document.createElement('dl');
    summary.className = 'portal-kv';
    summary.innerHTML = rows.join('');
    host.append(summary);
    const list = document.createElement('ul');
    list.className = 'portal-list';
    (block.items || []).forEach(function (item) {
      const li = document.createElement('li');
      li.innerHTML = '<a href="' + P.esc(item.review_url || '/production') + '">' + P.esc(item.display_name || '生产安排') + '</a>'
        + '<br><span class="portal-recent-meta">' + P.esc(item.status_label || '状态未记录') + ' · 第 ' + P.esc(item.revision) + ' 版</span>';
      list.append(li);
    });
    (block.drafts || []).forEach(function (item) {
      const li = document.createElement('li');
      li.innerHTML = '草稿：<a href="' + P.esc(item.resume) + '">' + P.esc(item.draft_name) + '</a>'
        + '<br><span class="portal-recent-meta">保存于 ' + P.esc(P.dateText(item.saved_at)) + ' · 尚未确认，不计入已确认安排</span>';
      list.append(li);
    });
    if (list.children.length) host.append(list);
    if (block.message) {
      const note = document.createElement('p');
      note.className = 'portal-note';
      note.textContent = block.message;
      host.append(note);
    }
  }

  function renderDayActual(block) {
    const host = $('dayActualBody');
    setBadge('dayActualBadge', block);
    host.replaceChildren();
    if (!block || block.status === 'error') {
      P.showError(host, block || new Error('已确认实绩未返回'), refresh);
      return;
    }
    const prod = block.production || {};
    const del = block.deliveries || {};
    const rows = [];
    Object.keys(PRODUCTION_LABELS).forEach(function (key) {
      rows.push('<dt>' + PRODUCTION_LABELS[key] + '车厢</dt><dd>' + P.esc(prod[key] || 0) + ' 个</dd>');
    });
    Object.keys(DELIVERY_LABELS).forEach(function (key) {
      rows.push('<dt>' + DELIVERY_LABELS[key] + '配送</dt><dd>' + P.esc(del[key] || 0) + ' 条</dd>');
    });
    const summary = document.createElement('dl');
    summary.className = 'portal-kv';
    summary.innerHTML = rows.join('');
    host.append(summary);
    if (block.plans && block.plans.length) {
      const list = document.createElement('ul');
      list.className = 'portal-list';
      block.plans.forEach(function (plan) {
        const li = document.createElement('li');
        li.innerHTML = '<a href="' + P.esc(plan.review_url || '/completion-review') + '">' + P.esc(plan.display_name || '回顾记录') + '</a>'
          + '<br><span class="portal-recent-meta">工序完成 ' + P.esc(plan.completed_cars) + '/' + P.esc(plan.total_cars)
          + ' 节车厢 · 配送 ' + P.esc(plan.delivery_lines) + ' 条</span>';
        list.append(li);
      });
      host.append(list);
    }
    if (block.message) {
      const note = document.createElement('p');
      note.className = 'portal-note';
      note.textContent = block.message;
      host.append(note);
    }
  }

  function renderDayLogistics(block) {
    const host = $('dayLogisticsBody');
    setBadge('dayLogisticsBadge', block);
    host.replaceChildren();
    if (!block || block.status === 'error') {
      P.showError(host, block || new Error('物流状态未返回'), refresh);
      return;
    }
    const summary = document.createElement('dl');
    summary.className = 'portal-kv';
    summary.innerHTML = '<dt>配送快照</dt><dd>' + P.esc(block.snapshots || 0) + ' 份</dd>'
      + '<dt>已求解结果</dt><dd>' + P.esc(block.solved_results || 0) + ' 份</dd>'
      + '<dt>已保存回放</dt><dd>' + P.esc(block.saved_replays || 0) + ' 份</dd>';
    host.append(summary);
    if (block.latest_snapshot_id) {
      const link = document.createElement('p');
      link.innerHTML = '<a class="portal-btn" href="/plant-viewer?delivery_snapshot=' + P.esc(encodeURIComponent(block.latest_snapshot_id)) + '">打开最近快照</a>';
      host.append(link);
    }
    const note = document.createElement('p');
    note.className = 'portal-note' + (block.status === 'empty' ? ' warn' : '');
    note.textContent = block.message || '配送快照已生成；是否已求解、是否已保存回放分别计数。';
    host.append(note);
  }

  function statChips(host, chips) {
    host.innerHTML = chips.map(function (item) {
      return '<span>' + P.esc(item) + '</span>';
    }).join('');
  }

  function renderDomains(domains) {
    const foundation = domains && domains.foundation;
    const production = domains && domains.production;
    const logistics = domains && domains.logistics;
    const f = $('foundationStats');
    if (!foundation || foundation.status === 'error') statChips(f, ['状态读取失败']);
    else statChips(f, ['图纸 ' + (foundation.maps || 0), 'CAD 进度 ' + (foundation.cad_progress || 0), '核对草稿 ' + (foundation.drafts || 0)]);
    const p = $('productionStats');
    if (!production || production.status === 'error') statChips(p, ['状态读取失败']);
    else statChips(p, ['检修批次 ' + (production.batches || 0), '已确认计划 ' + (production.confirmed_plans || 0),
      '今日计划 ' + (production.today_plans || 0), '日计划草稿 ' + (production.drafts || 0)]);
    const l = $('logisticsStats');
    if (!logistics || logistics.status === 'error') statChips(l, ['状态读取失败']);
    else statChips(l, ['配送快照 ' + (logistics.snapshots || 0), '今日快照 ' + (logistics.today_snapshots || 0),
      '已保存回放 ' + (logistics.saved_replays || 0), '配送草稿 ' + (logistics.drafts || 0)]);
  }

  function updateDateLabel(date, weekday) {
    const label = $('dayDateLabel');
    if (label) label.textContent = date + (weekday ? '（周' + weekday + '，Asia/Shanghai）' : '（Asia/Shanghai）');
  }

  async function loadRecent() {
    const host = $('recentBlock');
    host.replaceChildren();
    const skeleton = document.createElement('div');
    skeleton.className = 'portal-skeleton';
    host.append(skeleton);
    try {
      const payload = await P.api('portal/recent', { limit: 10 });
      P.renderRecent(host, payload, { empty: '暂无已保存且可恢复的图纸、CAD 进度、草稿、计划、快照或回放。' });
    } catch (error) {
      P.showError(host, error, loadRecent);
    }
  }

  async function loadOverview() {
    const date = $('portalDate').value || boot.date;
    updateDateLabel(date);
    const errorHost = $('portalError');
    errorHost.replaceChildren();
    try {
      const overview = await P.api('portal/overview', { date: date });
      await renderOverall(overview.overall);
      renderDayProduction(overview.day.production);
      renderDayActual(overview.day.actual);
      renderDayLogistics(overview.day.logistics);
      renderDomains(overview.domains);
      updateDateLabel(overview.date, overview.weekday);
      $('portalStamp').textContent = '摘要生成于 ' + P.dateText(overview.generated_at);
    } catch (error) {
      $('portalStamp').textContent = '读取失败';
      P.showError($('overallBlock'), error, refresh);
      renderDayProduction({ status: 'error', message: error.message });
      renderDayActual({ status: 'error', message: error.message });
      renderDayLogistics({ status: 'error', message: error.message });
      statChips($('foundationStats'), ['状态读取失败']);
      statChips($('productionStats'), ['状态读取失败']);
      statChips($('logisticsStats'), ['状态读取失败']);
    }
  }

  async function refresh() {
    if (loading) return;
    loading = true;
    const button = $('reloadPortal');
    if (button) button.disabled = true;
    try {
      await Promise.all([loadOverview(), loadRecent()]);
    } finally {
      loading = false;
      if (button) button.disabled = false;
    }
  }

  async function init() {
    try {
      boot = await P.bootstrap();
      $('portalDate').value = boot.date;
      $('portalDate').max = '';
      updateDateLabel(boot.date, boot.weekday);
      $('portalStamp').textContent = 'Asia/Shanghai 当天';
      P.bindDateInput($('portalDate'), function (value) {
        if (value) loadOverview();
      });
      $('reloadPortal').addEventListener('click', refresh);
      await refresh();
    } catch (error) {
      P.showError($('portalError'), error, function () { window.location.reload(); });
    }
  }

  init();
})();
