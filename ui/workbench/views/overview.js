'use strict';
/* W2-1 总览与进度工作台：当日 KPI、在修车辆修程甘特、最近工作一键续做 */
(function () {
  const WB = window.WB;
  if (!WB) return;

  const RECENT_FILTERS = [
    { key: 'all', label: '全部工作' },
    { key: 'plan', label: '生产安排' },
    { key: 'daily_draft', label: '日计划草稿' },
    { key: 'snapshot', label: '配送快照' },
    { key: 'replay', label: '轨迹回放' },
    { key: 'foundation_graph', label: '图纸/CAD' },
    { key: 'foundation_data', label: '资料/参数' },
  ];

  const state = {
    date: '',
    overview: null,
    recent: [],
    recentLimit: 20,
    filter: 'all',
    request: 0,
  };

  function $(id) {
    return document.getElementById(id);
  }

  function todayIso() {
    try {
      return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
    } catch (_) {
      return new Date().toISOString().slice(0, 10);
    }
  }

  function number(value, fallback) {
    const num = Number(value);
    return Number.isFinite(num) ? num : fallback === undefined ? 0 : fallback;
  }

  function dateOffset(day, start) {
    return Math.round(
      (Date.parse(day + 'T00:00:00Z') - Date.parse(start + 'T00:00:00Z')) / 86400000
    );
  }

  function dateAt(start, offset) {
    return new Date(Date.parse(start + 'T00:00:00Z') + offset * 86400000)
      .toISOString()
      .slice(0, 10);
  }

  function displayDate(day) {
    const text = String(day || '');
    return /^\d{4}-\d{2}-\d{2}$/.test(text) ? text.slice(5) : text || '—';
  }

  function trainLabel(trainId) {
    const text = String(trainId || '').trim();
    return text ? text + ' 车' : '未标车号';
  }

  function kindGroup(kind) {
    const value = String(kind || '').trim();
    if (value === 'plan') return 'plan';
    if (value === 'daily_draft') return 'daily_draft';
    if (value === 'snapshot' || value === 'delivery_snapshot') return 'snapshot';
    if (value === 'replay' || value === 'saved_replay') return 'replay';
    if (value === 'solve' || value === 'solved') return 'solve';
    if (value === 'map' || value === 'cad') return 'foundation_graph';
    if (
      value === 'parameters' ||
      value === 'library' ||
      value === 'delivery_draft' ||
      value === 'file'
    ) {
      return 'foundation_data';
    }
    return 'other';
  }

  function recentTarget(item) {
    const kind = String(item.kind || '');
    const id = String(item.id || '');
    if (kind === 'plan') {
      return { view: 'review-calendar', params: { tab: 'review', plan_id: id } };
    }
    if (kind === 'daily_draft') {
      return { view: 'daily-ops', params: { draft: id } };
    }
    if (kind === 'snapshot' || kind === 'delivery_snapshot') {
      return {
        view: 'transport-dispatch',
        params: { case_id: 'delivery:' + id, snapshot_id: id },
      };
    }
    if (kind === 'replay' || kind === 'saved_replay' || kind === 'solve') {
      return { view: 'transport-dispatch', params: { case_id: id } };
    }
    if (kind === 'map') {
      return { view: 'foundation-config', params: { tab: 'map', id: id } };
    }
    if (kind === 'cad') {
      return { view: 'foundation-config', params: { tab: 'cad', id: id } };
    }
    if (kind === 'parameters' || kind === 'delivery_draft' || kind === 'file') {
      return { view: 'foundation-config', params: { tab: 'params', id: id } };
    }
    if (kind === 'library') {
      return { view: 'foundation-config', params: { tab: 'library', id: id } };
    }
    return { view: 'foundation-config', params: { tab: 'params', id: id } };
  }

  function statusBadgeClass(status) {
    const text = String(status || '');
    if (/已确认|已回顾|已送达|完成|已生成|可用|已保存/.test(text)) return 'is-ok';
    if (/草稿|待|未|警|核对/.test(text)) return 'is-warn';
    if (/失败|错误|受阻/.test(text)) return 'is-danger';
    return 'is-info';
  }

  function guardText(value, fallback) {
    const text = String(value === null || value === undefined ? '' : value).trim();
    return text || fallback || '—';
  }

  function showError(message) {
    const host = $('ovError');
    if (!host) return;
    if (!message) {
      host.hidden = true;
      host.textContent = '';
      return;
    }
    host.hidden = false;
    host.className = 'wb-alert is-error';
    host.textContent = message;
  }

  function showNotice(message, kind) {
    const host = $('ovNotice');
    if (!host) return;
    if (!message) {
      host.hidden = true;
      host.textContent = '';
      return;
    }
    host.hidden = false;
    host.className = 'wb-alert ' + (kind === 'warn' ? 'is-warn' : 'is-ok');
    host.textContent = message;
  }

  function latestRowDate(row) {
    return String(
      (row && (row.delivered_date || row.completed_date || row.end_date || row.last_actual_date || row.start_date || (row.created_at && WB.dateText(row.created_at).slice(0, 10)))) || ''
    );
  }

  function renderGantt(rows) {
    const host = $('ovGantt');
    if (!host) return;
    const allRows = (Array.isArray(rows) ? rows : []).filter(row => row.batch_status !== 'closed').sort(function (a, b) {
      return Number(Boolean(b.start_date && b.end_date)) - Number(Boolean(a.start_date && a.end_date)) ||
        latestRowDate(b).localeCompare(latestRowDate(a)) ||
        String(b.train_id || '').localeCompare(String(a.train_id || ''), 'zh-CN', { numeric: true });
    });
    const list = allRows.slice(0, 2);
    const dated = list.filter(function (row) {
      return row && row.start_date && row.end_date;
    });
    if (!dated.length) {
      host.innerHTML =
        '<div class="wb-empty">' +
        (list.length
          ? '近期车辆（已排除停用批次）' + list.map(row => WB.esc(trainLabel(row.train_id))).join('、') + '，暂无生产安排日期。'
          : '暂无检修批次或车辆记录。请先在“日常排产中心”载入资料并确认今日安排。') +
        '</div>';
      return;
    }
    const start = dated.map(function (row) { return row.start_date; }).sort()[0];
    const end = dated.map(function (row) { return row.end_date; }).sort().slice(-1)[0];
    const days = Math.max(1, dateOffset(end, start) + 1);
    const labelWidth = 170;
    const cellWidth = 14;
    const minWidth = labelWidth + days * cellWidth;
    const mid = dateAt(start, Math.floor((days - 1) / 2));

    const rowsHtml = list
      .map(function (row) {
        const recordMap = new Map();
        (row.days || []).forEach(function (entry) {
          if (entry && entry.date) recordMap.set(entry.date, entry);
        });
        const cells = [];
        if (row.start_date && row.end_date) {
          const offset = dateOffset(row.start_date, start);
          const span = dateOffset(row.end_date, row.start_date) + 1;
          for (let i = 0; i < span; i += 1) {
            const day = dateAt(row.start_date, i);
            const record = recordMap.get(day);
            const production = (record && record.production) || {};
            let cls = 'is-empty';
            if (!record) cls = 'is-empty';
            else if (number(production.blocked) > 0) cls = 'is-blocked';
            else if (number(production.completed) > 0) cls = 'is-done';
            else if (number(production.in_progress) > 0) cls = 'is-working';
            else if ((record.plans || []).length) cls = 'is-planned';
            const plans = (record && record.plans) || [];
            const title = day + ' · ' + (record
              ? '完成 ' + number(production.completed) + ' · 进行中 ' + number(production.in_progress) +
                ' · 受阻 ' + number(production.blocked) + ' · 未开始 ' + number(production.not_started)
              : '无确认生产记录');
            if (plans.length) {
              cells.push(
                '<button type="button" class="ov-gantt-cell ' + cls + '" style="grid-column:' + (offset + i + 1) + '" ' +
                'title="' + WB.esc(title + '；点击打开实绩回顾') + '" data-ov-plan="' + WB.esc(plans[0].plan_id || '') + '"></button>'
              );
            } else {
              cells.push(
                '<span class="ov-gantt-cell ' + cls + '" style="grid-column:' + (offset + i + 1) + '" title="' + WB.esc(title) + '"></span>'
              );
            }
          }
        }
        const percentText = row.percent === null || row.percent === undefined ? '范围待核对' : row.percent + '%';
        const archTag = row.batch_status === 'archived' ? ' <span class="wb-badge is-ok">已归档</span>' : '';
        return (
          '<div class="ov-gantt-row">' +
          '<div class="ov-gantt-label">' +
          '<strong>' + WB.esc(trainLabel(row.train_id)) + archTag + '</strong>' +
          '<span title="' + WB.esc(guardText(row.batch_label, '批次未命名')) + '">' + WB.esc(guardText(row.batch_label, '批次未命名')) + '</span>' +
          '<small>' + WB.esc(percentText) + ' · 完成 ' + WB.esc(number(row.completed)) + '/' + WB.esc(number(row.total)) + '</small>' +
          '</div>' +
          '<div class="ov-gantt-cells">' + cells.join('') + '</div>' +
          '</div>'
        );
      })
      .join('');

    const limitBanner =
      '<div class="ov-gantt-limit">' +
      '<span>显示最近 ' + list.length + ' 列 / 共 ' + allRows.length + ' 列。排除停用批次，优先展示有排产日期的车辆。</span>' +
      '<div class="wb-inline-actions">' +
      '<button type="button" class="wb-btn wb-btn-sm wb-btn-ghost" data-ov-link="vehicle-archive">查看完工归档</button>' +
      '</div></div>';

    host.innerHTML =
      limitBanner +
      '<div class="ov-gantt-scroll">' +
      '<div class="ov-gantt-inner" style="--ov-days:' + days + ';min-width:' + minWidth + 'px">' +
      '<div class="ov-gantt-axis">' +
      '<span class="ov-gantt-axis-label">近期车辆 / 批次</span>' +
      '<span>' + WB.esc(start) + '</span><span>' + WB.esc(mid) + '</span><span>' + WB.esc(end) + '</span>' +
      '</div>' +
      '<div class="ov-gantt-body">' + rowsHtml + '</div>' +
      '</div></div>' +
      '<div class="ov-gantt-legend">' +
      '<span><i class="is-done"></i>有完成记录</span>' +
      '<span><i class="is-working"></i>进行中</span>' +
      '<span><i class="is-blocked"></i>受阻</span>' +
      '<span><i class="is-planned"></i>仅有安排</span>' +
      '<span><i class="is-empty"></i>无确认记录</span>' +
      '</div>';

    host.querySelectorAll('[data-ov-plan]').forEach(function (button) {
      button.onclick = function () {
        const planId = button.getAttribute('data-ov-plan');
        if (!planId) return;
        WB.navigate('review-calendar', { tab: 'review', plan_id: planId });
      };
    });
    host.querySelectorAll('[data-ov-link]').forEach(function (button) {
      button.onclick = function () {
        WB.navigate(button.getAttribute('data-ov-link'), {});
      };
    });
  }

  function renderRecent() {
    const host = $('ovRecent');
    if (!host) return;
    const filtered = state.recent.filter(function (item) {
      if (state.filter === 'all') return true;
      const group = kindGroup(item.kind);
      if (state.filter === 'foundation_graph' || state.filter === 'foundation_data') {
        return group === state.filter;
      }
      if (state.filter === 'snapshot') return group === 'snapshot';
      if (state.filter === 'replay') return group === 'replay' || group === 'solve';
      return group === state.filter;
    });

    const counts = {};
    state.recent.forEach(function (item) {
      const group = kindGroup(item.kind);
      counts[group] = (counts[group] || 0) + 1;
    });

    const filterHost = $('ovRecentFilters');
    if (filterHost) {
      filterHost.innerHTML = RECENT_FILTERS.map(function (entry) {
        const count = entry.key === 'all' ? state.recent.length : counts[entry.key] || 0;
        return (
          '<button type="button" class="ov-filter' + (state.filter === entry.key ? ' is-active' : '') + '" ' +
          'data-ov-filter="' + WB.esc(entry.key) + '" aria-pressed="' + (state.filter === entry.key ? 'true' : 'false') + '">' +
          WB.esc(entry.label) + ' <span>' + WB.esc(count) + '</span></button>'
        );
      }).join('');
      filterHost.querySelectorAll('[data-ov-filter]').forEach(function (button) {
        button.onclick = function () {
          state.filter = button.getAttribute('data-ov-filter') || 'all';
          renderRecent();
        };
      });
    }

    if (!filtered.length) {
      host.innerHTML =
        '<div class="wb-empty">' +
        (state.recent.length
          ? '当前筛选下没有最近工作；可切换到“全部工作”查看。'
          : '暂无已保存且可恢复的图纸、CAD 进度、草稿、生产安排、配送快照或回放。') +
        '</div>';
      return;
    }

    host.innerHTML =
      '<ul class="ov-recent-list">' +
      filtered.map(function (item) {
        const group = kindGroup(item.kind);
        const target = recentTarget(item);
        const meta = [];
        if (item.saved_at) meta.push(WB.dateText(item.saved_at));
        if (group === 'plan' && item.summary && item.summary.revision) meta.push('第 ' + item.summary.revision + ' 版');
        const typeLabel = (RECENT_FILTERS.find(function (entry) {
          return entry.key === group;
        }) || {}).label || '工作记录';
        return (
          '<li class="ov-recent-item">' +
          '<div class="ov-recent-type">' + WB.esc(typeLabel) + '</div>' +
          '<div class="ov-recent-main">' +
          '<div class="ov-recent-title">' + WB.esc(guardText(item.title, '未命名记录')) + '</div>' +
          '<div class="ov-recent-meta">' +
          (item.status ? '<span class="wb-badge ' + statusBadgeClass(item.status) + '">' + WB.esc(item.status) + '</span>' : '') +
          (meta.length ? '<span>' + WB.esc(meta.join(' · ')) + '</span>' : '') +
          '</div>' +
          '</div>' +
          '<button type="button" class="wb-btn wb-btn-sm" data-ov-resume="' + WB.esc(String(item.kind || '')) + '" data-ov-id="' + WB.esc(String(item.id || '')) + '">继续处理</button>' +
          '</li>'
        );
      }).join('') +
      '</ul>';

    host.querySelectorAll('[data-ov-resume]').forEach(function (button) {
      button.onclick = function () {
        const item = {
          kind: button.getAttribute('data-ov-resume'),
          id: button.getAttribute('data-ov-id'),
        };
        const target = recentTarget(item);
        WB.navigate(target.view, target.params);
      };
    });
  }

  function renderStamp() {
    const stamp = $('ovStamp');
    if (!stamp) return;
    const generated = state.overview && state.overview.generated_at;
    stamp.textContent = generated ? '摘要生成于 ' + WB.dateText(generated) : '摘要生成时间未记录';
  }

  async function loadOverview(options) {
    const recentOnly = options && options.recentOnly;
    const date = $('ovDate').value || state.date || todayIso();
    const request = ++state.request;
    showError('');
    showNotice('');
    $('ovRefresh').disabled = $('ovRefreshRecent').disabled = true;
    try {
      const [overview, dashboard, recent] = await Promise.allSettled([
        recentOnly ? null : WB.post('portal/overview', { date }),
        recentOnly ? null : WB.post('portal/dashboard', { date }),
        WB.post('portal/recent', { limit: state.recentLimit }),
      ]);
      if (request !== state.request) return;
      if (recent.status === 'fulfilled') {
        state.recent = recent.value.items || [];
        renderRecent();
        if ((recent.value.warnings || []).length) showNotice('部分最近工作暂时无法读取。', 'warn');
      } else {
        showNotice('最近工作读取失败，请点击刷新最近工作。', 'warn');
      }
      if (!recentOnly) {
        if (overview.status !== 'fulfilled') throw overview.reason;
        if (dashboard.status !== 'fulfilled') throw dashboard.reason;
        state.overview = overview.value;
        state.date = date;
        $('ovDate').value = date;
        WB.dashboard.render(dashboard.value, state.overview.day || {});
        renderGantt((state.overview.overall || {}).rows);
        renderStamp();
        if (WB.state.currentView === 'overview') WB.replaceParams({ date });
      }
      return recent.status === 'fulfilled';
    } catch (err) {
      $('ovDate').value = state.date;
      showError('总览刷新失败，保留上次显示内容。' + (err.message || '请重试。'));
      return false;
    } finally {
      if (request === state.request) $('ovRefresh').disabled = $('ovRefreshRecent').disabled = false;
    }
  }

  function mount(container) {
    const date = WB.state.date || todayIso();
    state.date = date;
    container.innerHTML =
      '<div class="ov-controls">' +
      '<label class="ov-date-field">查看日期 <input id="ovDate" class="wb-input" type="date" value="' + WB.esc(date) + '"></label>' +
      '<button id="ovToday" type="button" class="wb-btn wb-btn-sm">今天</button>' +
      '<button id="ovRefresh" type="button" class="wb-btn wb-btn-sm">刷新总览</button>' +
      '<span id="ovStamp" class="ov-stamp"></span>' +
      '<div class="ov-actions">' +
      '<button type="button" class="wb-btn wb-btn-sm wb-btn-primary" data-ov-go="daily-ops">日常排产</button>' +
      '<button type="button" class="wb-btn wb-btn-sm" data-ov-go="review-calendar" data-tab="review">实绩回顾</button>' +
      '<button type="button" class="wb-btn wb-btn-sm" data-ov-go="review-calendar" data-tab="calendar">月度日历</button>' +
      '<button type="button" class="wb-btn wb-btn-sm" data-ov-go="transport-dispatch">运输求解</button>' +
      '</div></div>' +
      '<div id="ovError" class="wb-alert is-error" hidden></div>' +
      '<div id="ovNotice" class="wb-alert is-warn" hidden></div>' +
      '<div id="dbKpis" class="db-kpi-grid"><div class="wb-empty">正在读取项目进度…</div></div>' +
      '<div id="ovKpis" class="ov-stats"></div>' +
      '<div class="db-main-grid">' +
      '<section id="dbTodayPanel" class="wb-card"></section>' +
      '<section id="dbCompletedPanel" class="wb-card"></section></div>' +
      '<section class="wb-card">' +
      '<h2 class="wb-card-title">近期车辆修程</h2>' +
      '<div id="ovGantt" class="ov-gantt"><div class="wb-empty">正在绘制修程时间轴…</div></div>' +
      '</section>' +
      '<section class="wb-card">' +
      '<div class="wb-card-header"><div><h2 class="wb-card-title">最近工作与一键续做</h2>' +
      '<p class="wb-card-subtitle">覆盖生产安排、日计划草稿、配送快照、轨迹回放、图纸/CAD 与资料参数；点击即可回到工作台内继续。</p></div>' +
      '<button id="ovRefreshRecent" type="button" class="wb-btn wb-btn-sm">刷新最近工作</button></div>' +
      '<div id="ovRecentFilters" class="ov-filters" role="group" aria-label="按类型筛选最近工作"></div>' +
      '<div id="ovRecent" class="ov-recent"><div class="wb-empty">正在读取最近工作…</div></div>' +
      '</section>';

    WB.dashboard.mount(container);
    $('ovToday').onclick = function () { $('ovDate').value = todayIso(); loadOverview(); };
    container.querySelectorAll('[data-ov-go]').forEach(function (button) {
      button.onclick = function () {
        const view = button.dataset.ovGo;
        const params = view === 'daily-ops' ? { date: state.date } : {};
        if (button.dataset.tab) params.tab = button.dataset.tab;
        if (params.tab === 'calendar') params.month = state.date.slice(0, 7);
        WB.navigate(view, params);
      };
    });
    const refresh = $('ovRefresh');
    if (refresh) {
      refresh.onclick = function () {
        loadOverview();
      };
    }
    const refreshRecent = $('ovRefreshRecent');
    if (refreshRecent) {
      refreshRecent.onclick = function () {
        loadOverview({ recentOnly: true });
      };
    }
    const dateInput = $('ovDate');
    if (dateInput) {
      dateInput.onchange = function () {
        if (!dateInput.value) return;
        loadOverview();
      };
    }
  }

  async function onShow(params) {
    const p = params && typeof params === 'object' ? params : {};
    $('ovDate').value = /^\d{4}-\d{2}-\d{2}$/.test(p.date || '') ? p.date : todayIso();
    return loadOverview();
  }

  function onHide() {
    state.request++;
  }

  WB.registerView('overview', {
    title: '项目总览',
    mount: mount,
    onShow: onShow,
    onRefresh: function () { return loadOverview(); },
    onHide: onHide,
  });
})();
