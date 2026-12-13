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
    progress: null,
    recent: [],
    recentLimit: 20,
    filter: 'all',
    busy: false,
    loaded: false,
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
      return { view: 'foundation-config', params: { tab: 'params', id: id } };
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

  function envBadge() {
    const mode = WB.state.env_mode || 'demo';
    const label = WB.state.env_mode_label || WB.envLabelZh(mode);
    const cls = mode === 'demo' ? 'is-warn' : mode === 'trial' ? 'is-trial' : 'is-ok';
    return '<span class="wb-badge ' + cls + '" title="' + WB.esc(label) + '">' + WB.esc(label) + '</span>';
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

  function renderSummary() {
    const overview = state.overview || {};
    const day = overview.day || {};
    const production = day.production || {};
    const actual = day.actual || {};
    const logistics = day.logistics || {};
    const overall = state.progress || overview.overall || {};
    const rows = Array.isArray(overall.rows) ? overall.rows : [];
    const percent = overall.percent;

    const trainCount = number(overall.trains, rows.length);
    const total = number(overall.total);
    const completed = number(overall.completed);
    const unreported = number(overall.unreported);
    const operations = number(actual.operations);
    const completedOperations = number(actual.completed_operations);
    const confirmedPlans = number(production.confirmed_count);
    const draftCount = number(production.draft_count);
    const snapshots = number(logistics.snapshots);
    const solved = number(logistics.solved_results);

    const kpiHost = $('ovKpis');
    if (kpiHost) {
      kpiHost.innerHTML =
        '<article class="wb-kpi ov-kpi">' +
        '<div class="wb-kpi-label">当日生产安排</div>' +
        '<div class="wb-kpi-value">' + WB.esc(confirmedPlans) + ' <small>份已确认</small></div>' +
        '<div class="wb-kpi-note">另有 ' + WB.esc(draftCount) + ' 份草稿未确认（草稿不计入实绩）</div>' +
        '</article>' +
        '<article class="wb-kpi ov-kpi">' +
        '<div class="wb-kpi-label">当日完成实绩</div>' +
        '<div class="wb-kpi-value">' + WB.esc(completedOperations) + ' <small>/ ' + WB.esc(operations) + ' 道</small></div>' +
        '<div class="wb-kpi-note">按已确认回顾统计；无记录不等于未完成</div>' +
        '</article>' +
        '<article class="wb-kpi ov-kpi">' +
        '<div class="wb-kpi-label">当日物流状态</div>' +
        '<div class="wb-kpi-value">' + WB.esc(snapshots) + ' <small>份快照</small></div>' +
        '<div class="wb-kpi-note">已求解 ' + WB.esc(solved) + ' 份；草稿不计为已生成</div>' +
        '</article>' +
        '<article class="wb-kpi ov-kpi">' +
        '<div class="wb-kpi-label">在修车辆</div>' +
        '<div class="wb-kpi-value">' + WB.esc(trainCount) + ' <small>列</small></div>' +
        '<div class="wb-kpi-note">' + WB.esc(completed) + ' 个工序车厢已完成 · ' + WB.esc(unreported) + ' 项未上报</div>' +
        '</article>';
    }

    const progressHost = $('ovProgressHead');
    if (progressHost) {
      const meter = percent === null || percent === undefined ? 0 : Math.max(0, Math.min(100, Number(percent)));
      progressHost.innerHTML =
        '<div class="ov-progress-copy">' +
        '<div class="ov-progress-number">' + (percent === null || percent === undefined ? '尚无确认' : WB.esc(percent) + '<small>%</small>') + '</div>' +
        '<div><div class="ov-progress-title">整体完成进度</div>' +
        '<div class="wb-card-subtitle">' + WB.esc(overall.basis || '只按已确认回顾去重统计，自然日跨度不是完成率。') + '</div></div>' +
        '</div>' +
        '<div class="ov-progress-meter" role="img" aria-label="整体完成比例 ' + (percent === null || percent === undefined ? '暂无' : WB.esc(percent) + '%') + '">' +
        '<span style="width:' + meter + '%"></span></div>' +
        '<div class="ov-progress-meta">' +
        '<span class="wb-badge is-info">任务车厢 ' + WB.esc(total) + '</span>' +
        '<span class="wb-badge is-ok">已完成 ' + WB.esc(completed) + '</span>' +
        '<span class="wb-badge is-warn">未上报 ' + WB.esc(unreported) + '</span>' +
        (overall.start_date ? '<span class="wb-badge">' + WB.esc(overall.start_date) + ' 至 ' + WB.esc(overall.end_date) + '</span>' : '') +
        '</div>' +
        (overall.message ? '<p class="ov-muted-note">' + WB.esc(overall.message) + '</p>' : '');
    }

    renderGantt(rows);
  }

  function renderGantt(rows) {
    const host = $('ovGantt');
    if (!host) return;
    const list = Array.isArray(rows) ? rows : [];
    const dated = list.filter(function (row) {
      return row && row.start_date && row.end_date;
    });
    if (!dated.length) {
      host.innerHTML =
        '<div class="wb-empty">' +
        (list.length
          ? '所选车辆尚无生产安排日期，暂不能绘制修程时间轴；这不代表全部未完成。'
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
        return (
          '<div class="ov-gantt-row">' +
          '<div class="ov-gantt-label">' +
          '<strong>' + WB.esc(trainLabel(row.train_id)) + '</strong>' +
          '<span title="' + WB.esc(guardText(row.batch_label, '批次未命名')) + '">' + WB.esc(guardText(row.batch_label, '批次未命名')) + '</span>' +
          '<small>' + WB.esc(percentText) + ' · 完成 ' + WB.esc(number(row.completed)) + '/' + WB.esc(number(row.total)) + '</small>' +
          '</div>' +
          '<div class="ov-gantt-cells">' + cells.join('') + '</div>' +
          '</div>'
        );
      })
      .join('');

    host.innerHTML =
      '<div class="ov-gantt-scroll">' +
      '<div class="ov-gantt-inner" style="--ov-days:' + days + ';min-width:' + minWidth + 'px">' +
      '<div class="ov-gantt-axis">' +
      '<span class="ov-gantt-axis-label">车辆 / 检修批次</span>' +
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
    const opts = options || {};
    const date = $('ovDate') && $('ovDate').value ? $('ovDate').value : state.date || WB.state.date || todayIso();
    state.date = date;
    if (state.busy) return;
    state.busy = true;
    showError('');
    showNotice('');
    const refreshBtn = $('ovRefresh');
    if (refreshBtn) refreshBtn.disabled = true;
    const kpiHost = $('ovKpis');
    if (kpiHost && !state.loaded) {
      kpiHost.innerHTML = '<div class="wb-empty">正在读取当日生产、实绩与物流摘要…</div>';
    }
    try {
      const results = await Promise.allSettled([
        WB.post('portal/overview', { date: date }),
        WB.post('completion/vehicle-progress', { train_ids: [], batch_ids: {} }),
        opts.recentOnly ? Promise.resolve(null) : WB.post('portal/recent', { limit: state.recentLimit }),
      ]);
      if (results[0].status === 'fulfilled') {
        state.overview = results[0].value || {};
        state.date = state.overview.date || date;
        if ($('ovDate')) $('ovDate').value = state.date;
        if (WB.state.date && state.overview.env_mode) {
          WB.state.env_mode = state.overview.env_mode || WB.state.env_mode;
          WB.state.env_mode_label = state.overview.env_mode_label || WB.state.env_mode_label;
        }
      } else {
        throw results[0].reason || new Error('当日摘要读取失败');
      }
      if (results[1].status === 'fulfilled') {
        state.progress = results[1].value || {};
      } else {
        state.progress = (state.overview && state.overview.overall) || {};
        showNotice('车辆进度单独读取失败，已展示当日摘要中的整体进度。', 'warn');
      }
      if (!opts.recentOnly && results[2] && results[2].status === 'fulfilled') {
        state.recent = Array.isArray(results[2].value.items) ? results[2].value.items : [];
        if (results[2].value.warnings && results[2].value.warnings.length) {
          showNotice('部分最近工作暂时无法读取，其余记录仍可继续处理。', 'warn');
        }
      }
      state.loaded = true;
      renderSummary();
      renderRecent();
      renderStamp();
      renderEnv();
    } catch (err) {
      state.loaded = true;
      showError('读取总览失败：' + (err && err.message ? err.message : '请稍后点击刷新重试。'));
      const host = $('ovRecent');
      if (host && !state.recent.length) {
        host.innerHTML = '<div class="wb-empty">最近工作暂时无法读取，请点击右上角“刷新总览”重试。</div>';
      }
    } finally {
      state.busy = false;
      if (refreshBtn) refreshBtn.disabled = false;
    }
  }

  function renderEnv() {
    const env = $('ovEnv');
    if (!env) return;
    const mode = (state.overview && state.overview.env_mode) || WB.state.env_mode || 'demo';
    const label = (state.overview && state.overview.env_mode_label) || WB.state.env_mode_label || WB.envLabelZh(mode);
    const cls = mode === 'demo' ? 'is-warn' : mode === 'trial' ? 'is-trial' : 'is-ok';
    env.className = 'wb-badge ' + cls;
    env.textContent = label;
    const data = $('ovDataset');
    if (data) {
      data.textContent = (state.overview && state.overview.dataset_label) || WB.state.dataset_label || '本机默认数据库';
    }
  }

  function mount(container) {
    const date = WB.state.date || todayIso();
    state.date = date;
    container.innerHTML =
      '<section class="wb-card ov-hero">' +
      '<div class="ov-hero-copy">' +
      '<div class="ov-eyebrow"><span id="ovEnv" class="wb-badge is-warn">' + WB.esc(WB.state.env_mode_label || '演示环境') + '</span>' +
      '<span id="ovDataset" class="ov-dataset">' + WB.esc(WB.state.dataset_label || '本机默认数据库') + '</span></div>' +
      '<h2>今日生产与物流一屏总览</h2>' +
      '<p>先看当日生产、实绩与物流摘要，再沿在修车辆修程跟进；最近工作可直接回到原位置继续。</p>' +
      '</div>' +
      '<div class="ov-quick-actions" aria-label="首屏快捷开始">' +
      '<button type="button" class="wb-btn wb-btn-primary" data-ov-go="daily-ops">去今日排产</button>' +
      '<button type="button" class="wb-btn" data-ov-go="review-calendar">去实绩回顾</button>' +
      '<button type="button" class="wb-btn" data-ov-go="transport-dispatch">去运输求解</button>' +
      '<button type="button" class="wb-btn" data-ov-go="foundation-config">导入资料 / 配参数</button>' +
      '</div>' +
      '<div class="ov-toolbar">' +
      '<label class="ov-date-field">查看日期 <input id="ovDate" class="wb-input" type="date" value="' + WB.esc(date) + '"></label>' +
      '<button id="ovRefresh" type="button" class="wb-btn wb-btn-sm">刷新总览</button>' +
      '<span id="ovStamp" class="ov-stamp">正在读取…</span>' +
      '</div>' +
      '</section>' +
      '<div id="ovError" class="wb-alert is-error" hidden></div>' +
      '<div id="ovNotice" class="wb-alert is-warn" hidden></div>' +
      '<section class="wb-card">' +
      '<div class="wb-card-header"><div><h2 class="wb-card-title">当日核心指标</h2>' +
      '<p class="wb-card-subtitle">生产安排、完成实绩与物流状态分开统计；草稿与未确认计划不算实绩。</p></div></div>' +
      '<div id="ovKpis" class="wb-kpi-grid"><div class="wb-empty">正在读取当日摘要…</div></div>' +
      '</section>' +
      '<section class="wb-card">' +
      '<div class="wb-card-header"><div><h2 class="wb-card-title">在修车辆修程与整体进度</h2>' +
      '<p class="wb-card-subtitle">时间轴按自然日展示；空白日期表示没有确认生产记录，不推断为未完成。</p></div></div>' +
      '<div id="ovProgressHead" class="ov-progress-head"><div class="wb-empty">正在读取车辆进度…</div></div>' +
      '<div id="ovGantt" class="ov-gantt"><div class="wb-empty">正在绘制修程时间轴…</div></div>' +
      '</section>' +
      '<section class="wb-card">' +
      '<div class="wb-card-header"><div><h2 class="wb-card-title">最近工作与一键续做</h2>' +
      '<p class="wb-card-subtitle">覆盖生产安排、日计划草稿、配送快照、轨迹回放、图纸/CAD 与资料参数；点击即可回到工作台内继续。</p></div>' +
      '<button id="ovRefreshRecent" type="button" class="wb-btn wb-btn-sm">刷新最近工作</button></div>' +
      '<div id="ovRecentFilters" class="ov-filters" role="group" aria-label="按类型筛选最近工作"></div>' +
      '<div id="ovRecent" class="ov-recent"><div class="wb-empty">正在读取最近工作…</div></div>' +
      '</section>';

    container.querySelectorAll('[data-ov-go]').forEach(function (button) {
      button.onclick = function () {
        WB.navigate(button.getAttribute('data-ov-go'), {});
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
    if (p.date && /^\d{4}-\d{2}-\d{2}$/.test(String(p.date))) {
      state.date = String(p.date);
      if ($('ovDate')) $('ovDate').value = state.date;
    }
    if (!state.loaded) {
      const dateInput = $('ovDate');
      if (dateInput && !dateInput.value) dateInput.value = WB.state.date || todayIso();
      await loadOverview();
    } else {
      await loadOverview();
    }
  }

  function onHide() {
    /* 保留最近一次快照，返回总览时先即时展示再刷新。 */
  }

  WB.registerView('overview', {
    title: '总览与进度',
    mount: mount,
    onShow: onShow,
    onHide: onHide,
  });
})();
