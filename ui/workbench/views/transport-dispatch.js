'use strict';
/* W2-2 运输求解与配送单：案例载入、地图绑定、可取消求解、结论大卡、物料明细、TripSheet 单据与轨迹回放 */
(function () {
  const WB = window.WB;
  if (!WB) return;

  const esc = function (value) {
    return WB.esc(value);
  };

  /* 任意未知结构转纯文本，杜绝 [object Object] */
  function textOf(value) {
    if (value === null || value === undefined) return '';
    if (typeof value === 'string') return value;
    if (typeof value === 'number' || typeof value === 'boolean') return String(value);
    if (Array.isArray(value)) {
      return value
        .map(function (item) {
          return textOf(item);
        })
        .filter(Boolean)
        .join('；');
    }
    if (typeof value === 'object') {
      return Object.keys(value)
        .map(function (key) {
          return key + '：' + textOf(value[key]);
        })
        .filter(function (line) {
          return line.replace(/：$/, '') !== '';
        })
        .join('；');
    }
    return String(value);
  }

  function $(id) {
    return document.getElementById(id);
  }

  function fmtInt(value) {
    const n = Number(value);
    return Number.isFinite(n) ? Math.round(n).toLocaleString('zh-CN') : '—';
  }

  function fmtPct(value) {
    const n = Number(value);
    return Number.isFinite(n) ? (n * 100).toFixed(1) + '%' : '—';
  }

  function fmtSec(value) {
    const n = Number(value);
    return Number.isFinite(n) ? n.toFixed(2) + ' 秒' : '—';
  }

  function fmtNumber(value) {
    const n = Number(value);
    if (!Number.isFinite(n)) return '—';
    return String(Math.round(n * 1000) / 1000);
  }

  function clockText(ms) {
    const total = Math.max(0, Math.floor((Number(ms) || 0) / 100) / 10);
    const minutes = Math.floor(total / 60);
    const seconds = total - minutes * 60;
    return String(minutes).padStart(2, '0') + ':' + seconds.toFixed(1).padStart(4, '0');
  }

  function describeError(err) {
    const code = err && err.code ? String(err.code) : '';
    const message = err && err.message ? String(err.message) : textOf(err) || '未知错误';
    return code && message.indexOf(code) === -1 ? message + '（' + code + '）' : message;
  }

  const FEASIBLE_STATUSES = ['PROVEN_OPTIMAL', 'OPTIMAL', 'FEASIBLE'];
  const INFEASIBLE_STATUSES = [
    'GLOBAL_MODEL_INFEASIBLE',
    'SUBSPACE_INFEASIBLE',
    'INFEASIBLE',
    'UNKNOWN',
    'NO_SOLUTION',
    'NO_SOLUTION_WITHIN_BUDGET',
    'UNKNOWN_DEPENDENT',
  ];
  const STATUS_ZH = {
    PROVEN_OPTIMAL: '已证明最优',
    OPTIMAL: '最优解',
    FEASIBLE: '可行解',
    GLOBAL_MODEL_INFEASIBLE: '全局模型无解',
    SUBSPACE_INFEASIBLE: '子空间无解',
    INFEASIBLE: '无可行解',
    UNKNOWN: '求解未判定',
    NO_SOLUTION: '未找到可行解',
    NO_SOLUTION_WITHIN_BUDGET: '预算内未找到可行解',
    UNKNOWN_DEPENDENT: '依赖未定，无法判定',
    UNSUPPORTED_CONSTRAINT: '存在不支持的约束',
    SOLVER_EXECUTION_FAILED: '求解进程执行失败',
  };
  const ENGINE_OPTIONS = [
    { value: 'ortools_cpsat', label: 'OR-Tools CP-SAT（精确主求解器）' },
    { value: 'greedy_baseline', label: '贪心基线（快速对照）' },
  ];
  const ROUTING_MODES = [
    { value: 'planned_roads', label: '按已规划通道（推荐·仅通道行驶）' },
    { value: 'strict_ground_aisle', label: '地面与通道自由通行（含非通道地面）' },
  ];
  const DEFAULT_TIME_LIMIT = 20;
  const NUM_WORKERS = 4;
  const CLOCK_INTERVAL_MS = 250;
  const POLL_INTERVAL_MS = 800;
  const SUPERSEDED_CODE = 'PLAN_SUPERSEDED';

  const state = {
    cases: [],
    maps: [],
    mapDefaultPath: '',
    defaultRoutingMode: 'planned_roads',
    mounted: false,
    opening: null,
    plans: [],
    busy: false,
    caseId: '',
    loaded: null,
    provenance: null,
    mapContext: null,
    preflight: null,
    preflightSeq: 0,
    preflightOpen: false,
    estimatesOpen: false,
    solveResult: null,
    sheets: null,
    sheetsLoading: false,
    solving: false,
    solveGuard: false,
    cancelRequested: false,
    startedAt: 0,
    elapsedMs: 0,
    serverJob: null,
    timerId: null,
    pollId: null,
    pollBusy: false,
    tab: 'dispatch',
    shiftOrigin: '08:00',
    mapping: null,
    error: null,
    notice: '',
    replayDirty: true,
  };

  /* ------------------------------------------------------------------ */
  /* 物料解析：字典 / 字符串 / 数组统一走 WB.formatMaterialItem          */
  /* ------------------------------------------------------------------ */
  function toMaterialArray(raw) {
    if (raw === null || raw === undefined || raw === '') return [];
    if (Array.isArray(raw)) return raw;
    if (typeof raw === 'object') {
      if (raw.code !== undefined || raw.name !== undefined || raw.qty !== undefined || raw.material_code !== undefined) {
        return [raw];
      }
      return Object.keys(raw).map(function (key) {
        const value = raw[key];
        if (value && typeof value === 'object' && !Array.isArray(value)) {
          return Object.assign({ code: key }, value);
        }
        if (typeof value === 'number') return { code: key, name: key, qty: value };
        return { code: key, name: textOf(value) || key };
      });
    }
    return [raw];
  }

  function normalizeMaterial(raw) {
    if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
      const out = Object.assign({}, raw);
      const nested = out.material && typeof out.material === 'object' ? out.material : null;
      if (nested) {
        if (!out.code) out.code = nested.code || nested.material_code || '';
        if (!out.name) out.name = nested.name || nested.material_name || '';
        if (!out.unit) out.unit = nested.unit || '';
      }
      return out;
    }
    const text = textOf(raw).trim();
    if (!text) return { name: '—' };
    if (/^(?:…|\.\.\.)/.test(text)) return { name: text, __summary: true };
    const match = text.match(/^(.*?)\s*×\s*([0-9][0-9.,]*)?\s*(.*)$/) ||
      text.match(/^(.*\S)\s+x\s+([0-9][0-9.,]*)\s*(.*)$/i);
    if (!match) return { name: text };
    let tail = (match[3] || '').trim();
    let remark = '';
    const bracket = tail.match(/\[(.*?)\]\s*$/);
    if (bracket) {
      remark = bracket[1];
      tail = tail.slice(0, bracket.index).trim();
    }
    return {
      name: (match[1] || '').trim() || text,
      qty: (match[2] || '').trim(),
      unit: tail,
      remark: remark,
    };
  }

  function materialView(raw) {
    const normalized = normalizeMaterial(raw);
    const view = WB.formatMaterialItem(normalized);
    view.isSummary = Boolean(normalized && normalized.__summary);
    return view;
  }

  function unitCellHtml(view) {
    if (view.unitMissing) {
      return '<span class="td-unit-missing" title="原始 BOM 未提供单位，禁止静默补 0 或默认单位">缺单位</span>';
    }
    return '<span class="td-unit-ok">' + esc(view.unit || '—') + '</span>';
  }

  function sidecarTasks() {
    const prov = state.provenance || {};
    const side = prov.sidecar || {};
    const list = side.tasks || side.task_sources || [];
    return Array.isArray(list) ? list : [];
  }

  function planTasks() {
    const side = sidecarTasks();
    if (side.length) return side;
    const snap = state.loaded && state.loaded.snapshot ? state.loaded.snapshot : {};
    return Array.isArray(snap.tasks) ? snap.tasks : [];
  }

  function locName(locId) {
    const snap = state.loaded && state.loaded.snapshot ? state.loaded.snapshot : {};
    const list = Array.isArray(snap.locations) ? snap.locations : [];
    const hit = list.find(function (loc) {
      return loc && loc.id === locId;
    });
    return hit ? textOf(hit.name || locId) : textOf(locId);
  }

  function trainCarLabel(task) {
    const train = textOf(task && task.train_id).trim();
    const car = textOf(task && task.car_label).trim();
    if (car && train && (car.indexOf(train + '-') === 0 || car.indexOf(train + '车') === 0)) return car;
    return [train, car].filter(Boolean).join('/') || '—';
  }

  function solveConfig() {
    const engineEl = $('tdEngine');
    const engine = engineEl && engineEl.value ? engineEl.value : 'ortools_cpsat';
    const limitEl = $('tdTimeLimit');
    const limit = limitEl ? Number(limitEl.value) : DEFAULT_TIME_LIMIT;
    const speed = Number($('tdSpeedInput').value);
    const speedError = !Number.isFinite(speed) || speed <= 0 ? '行车速度必须大于 0 m/s。' : '';
    const limitError = !Number.isFinite(limit) || limit < 0.5 || limit > 60 ? '时间上限须在 0.5 至 60 秒之间。' : '';
    const checkEl = $('tdConsolidation');
    const consolidation = Boolean(checkEl && checkEl.checked) && engine !== 'greedy_baseline';
    return { engine, timeLimit: limit, consolidation, speedError, limitError };
  }

  function toggleButton(id, disabled) {
    const el = $(id);
    if (el) el.disabled = Boolean(disabled);
  }

  function setBadge(id, text, tone) {
    const el = $(id);
    if (!el) return;
    el.className = 'wb-badge' + (tone ? ' is-' + tone : '');
    el.textContent = text;
  }

  /* ------------------------------------------------------------------ */
  /* 视图外壳（只渲染一次，动态区各自刷新）                              */
  /* ------------------------------------------------------------------ */
  function mount(el) {
    if (state.mounted) return;
    state.mounted = true;
    const engineOptions = ENGINE_OPTIONS.map(function (item) {
      return '<option value="' + esc(item.value) + '">' + esc(item.label) + '</option>';
    }).join('');
    const routingOptions = ROUTING_MODES.map(function (item) {
      return '<option value="' + esc(item.value) + '">' + esc(item.label) + '</option>';
    }).join('');
    el.innerHTML =
      '<div class="td-view">' +
      '<section class="wb-card no-print" id="tdControls">' +
      '<div class="wb-card-header">' +
      '<div><h2 class="wb-card-title">求解控制台</h2>' +
      '<p class="wb-card-subtitle">选择计划快照，核对车号与版本后开始求解。没有快照时可直接从已确认计划生成。</p></div>' +
      '<span class="wb-badge" id="tdEnvBadge">环境加载中</span>' +
      '</div>' +
      '<details class="td-plan-source" id="tdPlanSource"><summary>从已确认计划生成快照</summary>' +
      '<div class="td-inline"><div class="wb-field"><label for="tdPlan">生产安排</label><select id="tdPlan" class="wb-select"></select></div>' +
      '<div class="wb-field"><label for="tdParameter">运输参数模板</label><select id="tdParameter" class="wb-select"></select></div>' +
      '<button id="tdBuildPlan" type="button" class="wb-btn wb-btn-primary" disabled>生成并载入快照</button></div>' +
      '<div id="tdPlanHint" role="status"></div></details>' +
      '<div class="td-toolbar-grid">' +
      '<div class="wb-field td-field-wide"><label for="tdCaseSelect">求解输入案例 · 最新计划快照在前</label>' +
      '<div class="td-inline"><select id="tdCaseSelect" class="wb-select" aria-label="求解输入案例"></select>' +
      '<button id="tdRefreshCases" class="wb-btn wb-btn-sm" type="button">刷新清单</button>' +
      '<button id="tdLoadCase" class="wb-btn wb-btn-primary wb-btn-sm" type="button">载入案例</button>' +
      '<button id="tdRenameCase" class="wb-btn wb-btn-sm" type="button" disabled title="内置基准算例不可重命名">重命名</button>' +
      '<button id="tdDeleteCase" class="wb-btn wb-btn-sm wb-btn-danger" type="button" disabled title="内置基准算例不可删除">删除</button></div></div>' +
      '<div class="wb-field td-field-wide"><label for="tdMapSelect">参考底图（只读叠加，不改写原始地图文件）</label>' +
      '<div class="td-inline"><select id="tdMapSelect" class="wb-select" aria-label="参考底图"></select>' +
      '<button id="tdBindMap" class="wb-btn wb-btn-sm" type="button">绑定并应用路由</button>' +
      '<button id="tdRefreshMaps" class="wb-btn wb-btn-sm" type="button">刷新底图</button></div></div>' +
      '<div class="wb-field"><label for="tdRoutingMode">路由模式</label><select id="tdRoutingMode" class="wb-select">' +
      routingOptions +
      '</select></div>' +
      '<div class="wb-field"><label for="tdSpeedInput">行车速度（m/s）</label>' +
      '<input id="tdSpeedInput" class="wb-input" type="number" min="0" step="any" value="1.5" aria-describedby="tdSpeedError" required>' +
      '<span id="tdSpeedError" class="td-input-error" role="alert"></span></div>' +
      '<div class="wb-field"><label for="tdEngine">求解引擎</label><select id="tdEngine" class="wb-select">' +
      engineOptions +
      '</select></div>' +
      '<div class="wb-field"><label for="tdTimeLimit">时间上限（秒，0.5–60）</label>' +
      '<input id="tdTimeLimit" class="wb-input" type="number" min="0.5" max="60" step="any" value="20" aria-describedby="tdLimitError" required>' +
      '<span id="tdLimitError" class="td-input-error" role="alert"></span></div>' +
      '<label class="td-check" for="tdConsolidation"><input id="tdConsolidation" type="checkbox" checked> 启用多单拼载（一车多站）</label>' +
      '</div>' +
      '<div class="td-solve-line">' +
      '<button id="tdSolve" class="wb-btn wb-btn-primary" type="button">开始求解</button>' +
      '<button id="tdJumpSheets" class="wb-btn" type="button" hidden>查看配送单 / 拣货单 ↓</button>' +
      '<button id="tdCancelSolve" class="wb-btn" type="button" disabled>取消求解</button>' +
      '<span id="tdSolveClock" class="td-clock" role="timer" aria-live="off">00:00.0</span>' +
      '<div class="td-progress" id="tdProgress"><span></span></div>' +
      '<span id="tdSolveState" class="td-solve-state" role="status">等待载入案例</span>' +
      '</div>' +
      '<div id="tdMapMappingHost"></div>' +
      '</section>' +
      '<details class="wb-card td-replay no-print" id="tdReplayCard">' +
      '<summary>可视化轨迹与时间线回放（1m 网格逐格避障动画）</summary>' +
      '<div class="td-replay-body">' +
      '<div class="wb-row no-print"><button id="tdReplayRefresh" class="wb-btn wb-btn-sm" type="button">刷新轨迹画布</button>' +
      '<span class="td-replay-hint" id="tdReplayHint" role="status"></span>' +
      '<button id="tdReplayGo" class="wb-btn wb-btn-sm" type="button">返回求解控制台</button></div>' +
      '<div class="wb-iframe-wrap" hidden><iframe id="tdReplayFrame" class="wb-iframe" title="厂房网格轨迹回放" loading="lazy"></iframe></div>' +
      '</div>' +
      '</details>' +
      '<section id="tdConclusionHost" aria-live="polite"></section>' +
      '<section class="wb-card" id="tdSheetsCard">' +
      '<div class="wb-card-header no-print"><div><h2 class="wb-card-title">按车×趟×站配送任务单 / 库房拣货单</h2>' +
      '<p class="wb-card-subtitle">求解后自动生成；失效或未通过守恒校验的单据灰显并禁止正式打印</p></div>' +
      '<span class="wb-badge" id="tdSheetsBadge">待生成</span></div>' +
      '<div class="td-sheets-toolbar no-print">' +
      '<div class="wb-field"><label for="tdShiftOrigin">班次起点（HH:MM）</label>' +
      '<input id="tdShiftOrigin" class="wb-input" type="text" inputmode="numeric" maxlength="5" value="08:00"></div>' +
      '<button id="tdRefreshSheets" class="wb-btn" type="button">按新班次重新拉取单据</button>' +
      '<button id="tdExportDispatch" class="wb-btn" type="button">导出配送任务单 CSV</button>' +
      '<button id="tdExportPicking" class="wb-btn" type="button">导出库房拣货单 CSV</button>' +
      '<button id="tdPrintSheets" class="wb-btn wb-btn-primary" type="button">A4 打印当前单据</button>' +
      '<button id="tdGoReview" class="wb-btn" type="button">去登记本班次完工与送达实绩 ➔</button>' +
      '<span class="td-solve-state" id="tdPrintHint"></span>' +
      '</div>' +
      '<div id="tdSheetsBanner" class="td-sheet-banner no-print"></div>' +
      '<div class="wb-tabs no-print" id="tdSheetTabs" role="tablist">' +
      '<button class="wb-tab is-active" type="button" role="tab" aria-selected="true" data-action="tab" data-tab="dispatch" id="tdTabDispatch">① 按车按趟配送任务单</button>' +
      '<button class="wb-tab" type="button" role="tab" aria-selected="false" data-action="tab" data-tab="picking" id="tdTabPicking">② 库房拣货汇总单</button>' +
      '</div>' +
      '<div id="tdPrintArea"><div class="wb-empty">求解并生成单据后，在此查看按车×趟×站任务单与库房拣货汇总单。</div></div>' +
      '</section>' +
      '<section class="wb-card" id="tdMaterialsCard">' +
      '<div class="wb-card-header"><div><h2 class="wb-card-title">计划配送物料明细</h2>' +
      '<p class="wb-card-subtitle" id="tdMaterialsSubtitle">按工序分列展示；缺单位物料以红色徽章标出，不做静默补零</p></div>' +
      '<span class="wb-badge" id="tdMaterialsCount">0 项</span></div>' +
      '<div id="tdMaterialsBody"><div class="wb-empty">尚未载入案例，载入后按列车/车厢、工序、工位与物料分列展示。</div></div>' +
      '</section>' +
      '</div>';

    bindShellEvents(el);
    renderEnv();
    renderSolveLine();
    updateControls();
  }

  function bindShellEvents(el) {
    $('tdPlanSource').ontoggle = function () {
      if (this.open) refreshPlans();
    };
    $('tdBuildPlan').onclick = buildPlan;
    $('tdPlan').onchange = describePlan;
    const refreshCases = $('tdRefreshCases');
    if (refreshCases) {
      refreshCases.addEventListener('click', async function () {
        try {
          await refreshCaseList($('tdCaseSelect').value);
          if ($('tdPlanSource').open) await refreshPlans();
          renderAll();
          WB.toast('案例清单已刷新（' + state.cases.length + ' 项）', 'ok', 2200);
        } catch (err) {
          state.error = { title: '刷新案例清单失败', message: describeError(err) };
          renderAll();
          WB.toast('刷新案例清单失败：' + describeError(err), 'error');
        }
      });
    }

    const loadBtn = $('tdLoadCase');
    if (loadBtn) {
      loadBtn.addEventListener('click', function () {
        const sel = $('tdCaseSelect');
        loadCase(sel ? sel.value : state.caseId);
      });
    }

    const renameCaseBtn = $('tdRenameCase');
    if (renameCaseBtn) {
      renameCaseBtn.addEventListener('click', renameSelectedCase);
    }

    const deleteCaseBtn = $('tdDeleteCase');
    if (deleteCaseBtn) {
      deleteCaseBtn.addEventListener('click', deleteSelectedCase);
    }

    const caseSel = $('tdCaseSelect');
    if (caseSel) {
      caseSel.addEventListener('change', function () {
        renderAll();
      });
    }

    const refreshMaps = $('tdRefreshMaps');
    if (refreshMaps) {
      refreshMaps.addEventListener('click', async function () {
        try {
          await refreshMapList();
          WB.toast('底图清单已刷新（' + state.maps.length + ' 个布局）', 'ok', 2200);
        } catch (err) {
          WB.toast('刷新底图清单失败：' + describeError(err), 'error');
        }
      });
    }

    const bindBtn = $('tdBindMap');
    if (bindBtn) bindBtn.addEventListener('click', function () { bindMap(null); });

    const engine = $('tdEngine');
    if (engine) {
      engine.addEventListener('change', function () {
        const baseline = engine.value === 'greedy_baseline';
        const check = $('tdConsolidation');
        if (check) {
          check.disabled = baseline;
          if (baseline) check.checked = false;
          check.title = baseline ? '贪心基线按单单配送，用于与拼载方案对照' : '拼载会联合搜索装卸顺序与合计载荷';
        }
        refreshPreflight();
      });
    }

    $('tdSpeedInput').addEventListener('input', updateControls);
    $('tdTimeLimit').addEventListener('input', updateControls);
    $('tdTimeLimit').addEventListener('change', refreshPreflight);
    $('tdMapSelect').addEventListener('change', function () {
      if (state.mapping) {
        state.mapping = null;
        state.notice = '';
        renderAll();
      }
    });

    const consolidation = $('tdConsolidation');
    if (consolidation) consolidation.addEventListener('change', function () { updateControls(); });

    const solveBtn = $('tdSolve');
    if (solveBtn) solveBtn.addEventListener('click', startSolve);
    $('tdJumpSheets').addEventListener('click', function () {
      const card = $('tdSheetsCard');
      card.tabIndex = -1;
      card.focus({ preventScroll: true });
      card.scrollIntoView({ block: 'start' });
    });

    const cancelBtn = $('tdCancelSolve');
    if (cancelBtn) cancelBtn.addEventListener('click', cancelSolve);

    const shift = $('tdShiftOrigin');
    if (shift) {
      shift.addEventListener('change', function () {
        if (normalizedShiftOrigin() === null) return;
        if (state.solveResult && FEASIBLE_STATUSES.indexOf(state.solveResult.status) >= 0) maybeLoadSheets();
      });
    }

    const refreshSheets = $('tdRefreshSheets');
    if (refreshSheets) {
      refreshSheets.addEventListener('click', function () {
        if (normalizedShiftOrigin() === null) return;
        maybeLoadSheets();
      });
    }

    const exportDispatch = $('tdExportDispatch');
    if (exportDispatch) exportDispatch.addEventListener('click', function () { exportCsv('dispatch'); });

    const exportPicking = $('tdExportPicking');
    if (exportPicking) exportPicking.addEventListener('click', function () { exportCsv('picking'); });

    const printBtn = $('tdPrintSheets');
    if (printBtn) printBtn.addEventListener('click', printSheets);

    const goReview = $('tdGoReview');
    if (goReview) goReview.addEventListener('click', goReviewPage);

    $('tdReplayGo').onclick = function () {
      $('tdControls').scrollIntoView({ block: 'start' });
      $('tdCaseSelect').focus({ preventScroll: true });
    };
    const replayRefresh = $('tdReplayRefresh');
    if (replayRefresh) {
      replayRefresh.addEventListener('click', function () {
        ensureReplay(true);
        WB.toast('轨迹画布已刷新', 'ok', 1800);
      });
    }

    el.addEventListener('click', onContainerClick);
    window.addEventListener('beforeprint', function () {
      if (WB.state.currentView === 'transport-dispatch' && state.sheets) {
        document.body.classList.add('td-print-mode');
      }
    });
    window.addEventListener('afterprint', function () {
      document.body.classList.remove('td-print-mode');
    });
    el.addEventListener(
      'toggle',
      function (event) {
        const target = event.target;
        if (!target || !target.id) return;
        if (target.id === 'tdPreflightRow') state.preflightOpen = Boolean(state.preflight?.ready && target.open);
        else if (target.id === 'tdEstimatesRow') state.estimatesOpen = Boolean(target.open);
        else if (target.id === 'tdReplayCard' && target.open) ensureReplay(false);
      },
      true
    );
  }

  function onContainerClick(event) {
    const trigger = event.target && event.target.closest ? event.target.closest('[data-action]') : null;
    if (!trigger) return;
    const action = trigger.getAttribute('data-action');
    if (action === 'tab') {
      const tab = trigger.getAttribute('data-tab');
      if (tab === 'dispatch' || tab === 'picking') {
        state.tab = tab;
        WB.replaceParams({ ...WB.state.viewParams, focus: 'sheets', tab });
        renderSheets();
        updateControls();
      }
      return;
    }
    if (action === 'nav') {
      const view = trigger.getAttribute('data-view');
      const tab = trigger.getAttribute('data-tab');
      if (view) WB.navigate(view, tab ? { tab: tab } : {});
      return;
    }
    if (action === 'focus-map') {
      if ($('tdControls')) $('tdControls').scrollIntoView({ block: 'start' });
      if ($('tdMapSelect')) $('tdMapSelect').focus({ preventScroll: true });
      return;
    }
    if (action === 'edit-map') {
      WB.navigate('foundation-config', { tab: 'map' });
      return;
    }
    if (action === 'apply-map-mapping') {
      applyMapMapping();
      return;
    }
    if (action === 'cancel-map-mapping') {
      state.mapping = null;
      state.notice = '已取消底图点位映射。';
      renderAll();
      return;
    }
    if (action === 'clear-error') {
      state.error = null;
      renderAll();
    }
  }

  /* ------------------------------------------------------------------ */
  /* 环境 / 案例清单 / 底图清单                                          */
  /* ------------------------------------------------------------------ */
  function renderEnv() {
    const badge = $('tdEnvBadge');
    if (!badge) return;
    const mode = WB.state.env_mode || 'demo';
    const tone = mode === 'production' ? 'is-ok' : mode === 'trial' ? 'is-info' : 'is-warn';
    badge.className = 'wb-badge ' + tone;
    badge.textContent = WB.state.env_mode_label || WB.envLabelZh(mode);
    badge.title =
      mode === 'demo'
        ? '演示环境：单据自动印制演示水印'
        : mode === 'trial'
          ? '试运行环境：单据用于车间对照试运行'
          : '正式生产环境：现场正式台账';
  }

  function selectedPlan() {
    return state.plans.find(p => p.plan_id === $('tdPlan').value);
  }

  function describePlan() {
    const plan = selectedPlan();
    const count = plan && state.cases.filter(c => c.plan_id === plan.plan_id && c.revision === plan.revision).length;
    $('tdPlanHint').textContent = !plan ? '暂无可用的已确认生产安排，请先到日常排产中心确认。'
      : (count ? '当前版本已有 ' + count + ' 份快照，可直接在下方选择。' : '当前版本尚无快照。') +
        '新快照只包含仍需配送的物料。';
    updateControls();
  }

  async function refreshPlans() {
    const previous = $('tdPlan').value;
    const parameter = $('tdParameter').value;
    state.plans = [];
    $('tdPlanHint').textContent = '正在读取已确认安排…';
    $('tdPlan').replaceChildren();
    $('tdParameter').replaceChildren();
    updateControls();
    try {
      const [plans, params] = await Promise.all([WB.post('completion/plans', {}), WB.post('parameters/list', {})]);
      state.plans = (plans.plans || []).filter(p => p.status === 'confirmed' && !p.readonly_reason && p.op_count);
      state.plans.forEach(p => $('tdPlan').add(new Option(p.display_name + ' · Rev ' + p.revision + ' · ' + p.op_count + ' 道', p.plan_id)));
      if (state.plans.some(p => p.plan_id === previous)) $('tdPlan').value = previous;
      $('tdParameter').add(new Option('沿用确认时的参数（未指定则用合成参数）', ''));
      (params.items || []).filter(p => !p.archived).forEach(p => $('tdParameter').add(new Option(p.name, p.id)));
      if (parameter && Array.from($('tdParameter').options).some(o => o.value === parameter)) $('tdParameter').value = parameter;
      describePlan();
    } catch (error) {
      $('tdPlanHint').textContent = '读取失败，请刷新清单。' + describeError(error);
    }
  }

  async function buildPlan() {
    const plan = selectedPlan();
    if (!plan || state.busy || state.solving) return;
    const request = { confirmed_plan_id: plan.plan_id, confirmed_plan_revision: plan.revision };
    if ($('tdParameter').value) request.parameter_version_id = $('tdParameter').value;
    state.busy = true;
    updateControls();
    const hint = $('tdPlanHint');
    hint.textContent = '正在生成快照…';
    try {
      const built = await WB.post('delivery/daily/build-confirmed', request);
      if (!built.ready) {
        hint.textContent = built.message || (built.blocking_gaps || []).map(g => g.message || g.code).join('；') || '未生成快照，请核对计划。';
        return;
      }
      const cid = 'delivery:' + built.snapshot_id;
      await refreshCaseList(cid);
      if (await loadCase(cid)) {
        $('tdPlanSource').open = false;
        hint.textContent = '';
      } else hint.textContent = '快照已生成，载入失败，请刷新清单。';
    } catch (error) {
      hint.textContent = describeError(error);
    } finally {
      state.busy = false;
      updateControls();
    }
  }

  function groupCases() {
    const groups = { delivery: [], saved: [], runs: [], builtin: [] };
    state.cases.forEach(function (item) {
      const id = textOf(item && item.case_id);
      if (id.indexOf('delivery:') === 0) groups.delivery.push(item);
      else if (id.indexOf('builtin:') === 0) groups.builtin.push(item);
      else if (id.indexOf('run:') === 0) groups.runs.push(item);
      else groups.saved.push(item);
    });
    return groups;
  }

  function caseOptionLabel(item) {
    const label = textOf(item && item.label) || textOf(item && item.case_id);
    return label;
  }

  function populateCaseSelect(preferred) {
    const sel = $('tdCaseSelect');
    if (!sel) return;
    const groups = groupCases();
    const chunks = [];
    function option(item) {
      return '<option value="' + esc(item.case_id) + '">' + esc(caseOptionLabel(item)) + '</option>';
    }
    if (groups.delivery.length) {
      chunks.push(
        '<optgroup label="计划与BOM快照（最新在前 · ' + groups.delivery.length + '）">' +
          groups.delivery.map(option).join('') +
          '</optgroup>'
      );
    }
    if (groups.saved.length) {
      chunks.push('<optgroup label="已保存可视化回放（' + groups.saved.length + '）">' + groups.saved.map(option).join('') + '</optgroup>');
    }
    if (groups.runs.length) {
      chunks.push('<optgroup label="历史求解记录（' + groups.runs.length + '）">' + groups.runs.map(option).join('') + '</optgroup>');
    }
    if (groups.builtin.length) {
      chunks.push('<optgroup label="内置基准案例（' + groups.builtin.length + '）">' + groups.builtin.map(option).join('') + '</optgroup>');
    }
    if (!chunks.length) {
      sel.innerHTML = '<option value="">暂无可用案例（请先在日常排产中心生成计划快照）</option>';
      return;
    }
    sel.innerHTML = chunks.join('');
    const want =
      preferred ||
      state.caseId ||
      (groups.delivery[0] && groups.delivery[0].case_id) ||
      (state.cases[0] && state.cases[0].case_id) ||
      '';
    if (want && Array.prototype.some.call(sel.options, function (opt) { return opt.value === want; })) {
      sel.value = want;
    }
  }

  async function refreshCaseList(preferred) {
    const data = await WB.post('plant/cases', {});
    state.cases = Array.isArray(data && data.cases) ? data.cases : [];
    const hasCase = id => state.cases.some(item => item.case_id === id);
    if (state.loaded && !hasCase(state.caseId)) {
      clearCase();
      state.error = { title: '原案例已移除', message: '请选择并载入其他案例。' };
    } else if (state.solveResult && state.solveResult.run_id && !isSavedReplay() &&
               !hasCase('run:' + state.solveResult.run_id)) {
      Object.assign(state, { solveResult: null, sheets: null, replayDirty: true,
        notice: '原求解记录已移除。可使用当前案例重新求解。' });
    }
    populateCaseSelect(preferred || state.caseId);
    updateControls();
  }

  async function renameSelectedCase() {
    const sel = $('tdCaseSelect');
    const caseId = sel ? sel.value : '';
    if (!caseId || caseId.indexOf('builtin:') === 0) {
      WB.toast('内置基准算例为只读，不能重命名', 'warn');
      return;
    }
    const item = state.cases.find(function (c) { return c.case_id === caseId; });
    const currentLabel = item ? textOf(item.label) : caseId;
    const nextLabel = await WB.promptDialog({
      title: '重命名求解案例 / 快照',
      message: '为该排产快照或历史回放设置易识别的名称（不影响任务明细与求解参数）。',
      label: '案例名称',
      value: currentLabel,
      placeholder: '例如：12月14日早班_06车配送快照',
      maxLength: 120,
    });
    if (!nextLabel || nextLabel === currentLabel) return;
    try {
      await WB.post('plant/rename_case', { case_id: caseId, label: nextLabel });
      await refreshCaseList(caseId);
      WB.toast('案例名称已更新', 'ok');
    } catch (err) {
      WB.toast('重命名失败：' + describeError(err), 'error');
    }
  }

  async function deleteSelectedCase() {
    const sel = $('tdCaseSelect');
    const caseId = sel ? sel.value : '';
    if (!caseId || caseId.indexOf('builtin:') === 0) {
      WB.toast('内置基准算例为只读，不能删除', 'warn');
      return;
    }
    const item = state.cases.find(function (c) { return c.case_id === caseId; });
    const label = item ? textOf(item.label) : caseId;
    const confirmed = await WB.confirmDialog({
      title: '删除求解案例 / 快照？',
      message: '确认删除「' + label + '」？\n仅删除此求解快照或回放记录，不影响日常排产中已确认的计划与实绩台账。',
      confirmText: '确认删除',
      cancelText: '返回保留',
      danger: true,
    });
    if (!confirmed) return;
    try {
      await WB.post('plant/delete_case', { case_id: caseId });
      if (state.caseId === caseId) {
        clearCase();
        WB.replaceParams({ tab: state.tab });
      }
      await refreshCaseList('');
      renderAll();
      WB.toast('已删除案例：' + label, 'ok');
    } catch (err) {
      WB.toast('删除失败：' + describeError(err), 'error');
    }
  }

  function populateMapSelect(preferred) {
    const sel = $('tdMapSelect');
    if (!sel) return;
    const workspace = [];
    const archive = [];
    state.maps.forEach(function (item) {
      if (!item || !item.path) return;
      if (item.category === 'archive') archive.push(item);
      else workspace.push(item);
    });
    const chunks = [];
    function option(item, suffix) {
      const missing = item.points && !item.points.length ? '（未配置业务点位）' : '';
      return '<option value="' + esc(item.path) + '">' + esc(textOf(item.name) || item.path) + suffix + missing + '</option>';
    }
    if (workspace.length) {
      chunks.push('<optgroup label="工作区底图（' + workspace.length + '）">' + workspace.map(function (item) { return option(item, ''); }).join('') + '</optgroup>');
    }
    if (archive.length) {
      chunks.push('<optgroup label="归档底图（只读参考 · ' + archive.length + '）">' + archive.map(function (item) { return option(item, '（归档）'); }).join('') + '</optgroup>');
    }
    if (!chunks.length) {
      sel.innerHTML = '<option value="">暂无可用底图（请先在场地画板保存地图）</option>';
      return;
    }
    sel.innerHTML = chunks.join('');
    const want =
      preferred ||
      (state.mapContext && state.mapContext.layout_path) ||
      state.mapDefaultPath ||
      (workspace[0] && workspace[0].path) ||
      '';
    if (want && Array.prototype.some.call(sel.options, function (opt) { return opt.value === want; })) {
      sel.value = want;
    }
  }

  async function refreshMapList(preferred) {
    const data = await WB.get('plant/maps');
    state.maps = Array.isArray(data && data.map_projects) ? data.map_projects : [];
    state.mapDefaultPath = textOf(data && data.default_map_path);
    state.defaultRoutingMode = textOf(data && data.default_routing_mode) || 'planned_roads';
    populateMapSelect(preferred || (state.mapContext && state.mapContext.layout_path) || state.mapDefaultPath);
    const mode = $('tdRoutingMode');
    if (mode && !state.mapContext && state.defaultRoutingMode) mode.value = state.defaultRoutingMode;
  }

  function syncMapInputsFromContext() {
    const ctx = state.mapContext;
    const sel = $('tdMapSelect');
    if (sel && ctx && ctx.layout_path && Array.prototype.some.call(sel.options, function (opt) { return opt.value === ctx.layout_path; })) {
      sel.value = ctx.layout_path;
    }
    const mode = $('tdRoutingMode');
    if (mode && ctx && ctx.routing_mode) mode.value = ctx.routing_mode;
    const speed = $('tdSpeedInput');
    if (speed) {
      const value = ctx ? Number(ctx.speed_mps) : NaN;
      speed.value = String(Number.isFinite(value) && value > 0 ? value : 1.5);
    }
  }

  /* ------------------------------------------------------------------ */
  /* 案例载入与底图绑定                                                  */
  /* ------------------------------------------------------------------ */
  function paramCaseId(params) {
    if (!params || typeof params !== 'object') return '';
    const raw = textOf(params.case_id).trim();
    if (raw) {
      const known = state.cases.some(function (item) { return item && item.case_id === raw; });
      if (known) return raw;
      if (/^(delivery|builtin|run|saved):/.test(raw)) return raw;
      if (/^[0-9a-f]{32}$/i.test(raw)) return 'delivery:' + raw;
    }
    const sid = textOf(params.snapshot_id || params.delivery_snapshot).trim();
    if (sid) return /^delivery:/i.test(sid) ? sid : 'delivery:' + sid;
    const replay = textOf(params.replay).trim();
    if (replay) return /^saved:/i.test(replay) ? replay : 'saved:' + replay;
    return '';
  }

  function caseName(id) {
    const item = state.cases.find(c => c.case_id === id);
    return item ? caseOptionLabel(item) : id;
  }

  function clearCase() {
    ++state.preflightSeq;
    Object.assign(state, { caseId: '', loaded: null, provenance: null, mapContext: null, preflight: null,
      solveResult: null, sheets: null, replayDirty: true, mapping: null, notice: '' });
    $('tdReplayCard').open = false;
  }

  async function loadCase(caseId) {
    const cid = textOf(caseId).trim();
    if (!cid) {
      WB.toast('请先选择求解输入案例', 'warn');
      return;
    }
    if (state.solving) {
      WB.toast('求解进行中，请先取消或等待完成后再切换案例', 'warn');
      return;
    }
    state.busy = true;
    state.error = null;
    state.notice = '';
    state.mapping = null;
    updateControls();
    try {
      if (!state.cases.some(c => c.case_id === cid)) {
        throw new Error('指定快照已删除或清单已变化，未切换到其他案例');
      }
      const loaded = await WB.post('plant/load_case', { case_id: cid });
      if (loaded.case_id !== cid) throw new Error('载入结果与所选案例不一致，请刷新清单');
      if (WB.state.currentView === 'transport-dispatch') {
        WB.replaceParams({ case_id: cid, tab: state.tab, focus: WB.state.viewParams.focus });
      }
      state.caseId = cid;
      state.loaded = loaded;
      state.provenance = loaded.provenance || null;
      state.mapContext = loaded.map_context || null;
      state.solveResult = loaded.saved_result || null;
      state.sheets = null;
      state.preflight = null;
      state.preflightOpen = false;
      state.preflightSeq += 1;
      state.cancelRequested = false;
      state.elapsedMs = 0;
      state.startedAt = 0;
      state.replayDirty = true;
      state.notice = '';
      populateCaseSelect(cid);
      syncMapInputsFromContext();
      renderAll();
      await refreshPreflight();
      if (state.solveResult) {
        state.notice = '已载入该案例的历史求解结果，正在回读配送单据…';
        renderAll();
        await maybeLoadSheets();
      }
      WB.toast('已载入 ' + caseName(cid), 'ok', 2600);
      return true;
    } catch (err) {
      clearCase();
      state.error = {
        title: '载入案例失败',
        message: describeError(err) + '；请刷新清单后重试，或回到日常排产中心重新生成快照。',
      };
      WB.toast('载入案例失败：' + describeError(err), 'error', 6000);
    } finally {
      state.busy = false;
      renderAll();
      updateControls();
    }
  }

  function deliverySnapshotId() {
    return state.caseId.startsWith('delivery:') ? state.caseId.slice('delivery:'.length) : undefined;
  }

  async function ensureConsolidation(wanted) {
    if (!state.loaded || !state.loaded.snapshot) return false;
    const snapshot = state.loaded.snapshot;
    const current = Boolean(snapshot.features && snapshot.features.consolidation);
    if (current === wanted) return false;
    const configured = await WB.post('plant/configure_consolidation', {
      problem_id: state.loaded.problem_id,
      input_hash: state.loaded.input_hash,
      delivery_snapshot_id: deliverySnapshotId(),
      enable_consolidation: wanted,
    });
    configured.case_id = state.caseId;
    state.loaded = configured;
    state.mapContext = configured.map_context || state.mapContext;
    state.provenance = configured.provenance || state.provenance;
    state.solveResult = null;
    state.sheets = null;
    return true;
  }

  async function refreshPreflight() {
    if (!state.loaded) return null;
    const seq = ++state.preflightSeq;
    const config = solveConfig();
    if (config.limitError) return null;
    try {
      const report = await WB.post('plant/preflight', {
        problem_id: state.loaded.problem_id,
        input_hash: state.loaded.input_hash,
        delivery_snapshot_id: deliverySnapshotId(),
        engine: config.engine,
        time_limit_s: config.timeLimit,
        num_workers: NUM_WORKERS,
        use_greedy_hint: true,
        enable_consolidation: config.consolidation,
      });
      if (seq !== state.preflightSeq) return null;
      if (!report?.ready || !state.preflight?.ready) state.preflightOpen = false;
      state.preflight = report || null;
      syncSheetsWithPreflight(state.preflight);
      renderConclusion();
      renderSheets();
      updateControls();
      return report;
    } catch (err) {
      if (seq !== state.preflightSeq) return null;
      state.preflight = null;
      state.notice = '技术预检读取失败：' + describeError(err) + '；仍可重试，但请先确认案例与底图状态。';
      renderConclusion();
      updateControls();
      return null;
    }
  }

  async function bindMap(mapping) {
    if (!state.loaded) {
      WB.toast('请先载入案例再绑定底图', 'warn');
      return;
    }
    const mapSel = $('tdMapSelect');
    const mapPath = mapSel ? mapSel.value : '';
    if (!mapPath) {
      WB.toast('请选择参考底图', 'warn');
      return;
    }
    const modeSel = $('tdRoutingMode');
    const speedEl = $('tdSpeedInput');
    const speed = speedEl ? Number(speedEl.value) : 1.5;
    if (!Number.isFinite(speed) || speed <= 0) {
      WB.toast('行车速度须为有限正数', 'warn');
      return;
    }
    state.busy = true;
    updateControls();
    try {
      const payload = {
        problem_id: state.loaded.problem_id,
        input_hash: state.loaded.input_hash,
        delivery_snapshot_id: deliverySnapshotId(),
        map_path: mapPath,
        routing_mode: modeSel ? modeSel.value : 'planned_roads',
        speed_mps: speed,
        location_bindings: mapping || {},
        location_mapping: mapping || {},
        apply_routing: true,
      };
      const res = await WB.post('plant/bind_map', payload);
      if (res && res.bound && res.configured_case) {
        const configured = res.configured_case;
        configured.case_id = state.caseId;
        state.loaded = Object.assign({}, state.loaded, configured);
        state.provenance = configured.provenance || state.provenance;
        state.mapContext = (res.map_context || configured.map_context || state.mapContext) || null;
        state.solveResult = null;
        state.sheets = null;
        state.mapping = null;
        state.error = null;
        state.notice =
          '已绑定底图「' +
          textOf(res.map_context && res.map_context.layout_name ? res.map_context.layout_name : mapPath) +
          '」并应用路由：求解里程与耗时已按当前底图重算，请重新求解。' +
          (Array.isArray(res.map_context && res.map_context.warnings) && res.map_context.warnings.length
            ? ' 提示：' + textOf(res.map_context.warnings)
            : '');
        syncMapInputsFromContext();
        WB.toast('底图已绑定并应用路由', 'ok');
        renderAll();
        await refreshPreflight();
      } else if (res && res.bound) {
        state.mapContext = (res.map_context || state.mapContext) || null;
        state.mapping = null;
        state.error = null;
        state.notice =
          '已绑定底图「' +
          textOf(res.map_context && res.map_context.layout_name ? res.map_context.layout_name : mapPath) +
          '」（只读叠加，未改写原求解路由）。';
        WB.toast('底图已绑定', 'ok');
        renderAll();
        await refreshPreflight();
      } else if (res && res.needs_mapping) {
        state.mapping = {
          mapPath: mapPath,
          unmatched: Array.isArray(res.unmatched_locations) ? res.unmatched_locations : [],
          points: Array.isArray(res.available_points) ? res.available_points : [],
        };
        state.notice = textOf(res.reason) || '底图缺少同名点位，请逐一指定映射后重新绑定。';
        WB.toast(state.mapping.points.length ? '底图缺少同名点位，请完成点位映射' :
          '该地图没有可映射点位。请到场地网格画板补充取送点并保存新版本。', 'warn', 5600);
        renderAll();
      } else {
        state.notice = textOf(res && res.reason) || '底图不可用：所选底图与案例点位不连通。';
        state.error = { title: '底图未绑定', message: state.notice };
        WB.toast('底图绑定失败：' + state.notice, 'error', 6200);
        renderAll();
      }
    } catch (err) {
      state.error = { title: '底图绑定失败', message: describeError(err) };
      WB.toast('底图绑定失败：' + describeError(err), 'error', 6200);
      renderAll();
    } finally {
      state.busy = false;
      renderAll();
      updateControls();
    }
  }

  function applyMapMapping() {
    const host = $('tdMapMappingHost');
    if (!host || !state.mapping) return;
    const mapping = {};
    const picks = host.querySelectorAll('select[data-td-map-loc]');
    Array.prototype.forEach.call(picks, function (sel) {
      const locId = sel.getAttribute('data-td-map-loc');
      const value = String(sel.value || '').trim();
      if (locId && value) mapping[locId] = value;
    });
    bindMap(mapping);
  }

  function renderMapping() {
    const host = $('tdMapMappingHost');
    if (!host) return;
    const mapping = state.mapping;
    if (!mapping || !mapping.unmatched.length) {
      host.innerHTML = '';
      return;
    }
    const points = mapping.points;
    if (!points.length) {
      host.innerHTML = '<div class="td-map-mapping" role="alert"><h4>底图未绑定 · 未配置业务点位</h4>' +
        '<p>' + esc(state.notice) + '</p><p>请在画板中打开此图，补齐点位并保存新版本，再刷新底图。也可改选其他地图。</p>' +
        '<div class="wb-row"><button class="wb-btn wb-btn-sm" type="button" data-action="edit-map">去场地网格画板</button>' +
        '<button class="wb-btn wb-btn-sm" type="button" data-action="cancel-map-mapping">取消映射</button></div></div>';
      return;
    }
    const rows = mapping.unmatched
      .map(function (item) {
        const locId = textOf(item && item.loc_id);
        const options = ['<option value="">（请选择同名点位）</option>']
          .concat(
            points.map(function (point) {
              const name = textOf(point && point.name);
              return '<option value="' + esc(name) + '">' + esc(name) + (point && point.kind ? ' · ' + esc(textOf(point.kind)) : '') + '</option>';
            })
          )
          .join('');
        return (
          '<div class="td-map-map-row"><code>' +
          esc(locId) +
          '（' +
          esc(textOf(item && item.name)) +
          '）</code><select class="wb-select" data-td-map-loc="' +
          esc(locId) +
          '" aria-label="为点位 ' +
          esc(locId) +
          ' 选择底图点位">' +
          options +
          '</select></div>'
        );
      })
      .join('');
    host.innerHTML =
      '<div class="td-map-mapping"><h4>底图点位映射（未匹配 ' +
      mapping.unmatched.length +
      ' 个案例点位）</h4>' +
      rows +
      '<div class="wb-row"><button class="wb-btn wb-btn-primary wb-btn-sm" type="button" data-action="apply-map-mapping">应用点位映射并重新绑定</button>' +
      '<button class="wb-btn wb-btn-sm" type="button" data-action="cancel-map-mapping">取消映射</button></div></div>';
  }
  /* ------------------------------------------------------------------ */
  /* 求解：实时读秒、状态轮询与取消                                      */
  /* ------------------------------------------------------------------ */
  function renderAll() {
    const sel = $('tdCaseSelect');
    populateCaseSelect(sel && sel.value ? sel.value : state.caseId);
    renderEnv();
    renderConclusion();
    renderMaterials();
    renderSheets();
    renderMapping();
    renderSolveLine();
    updateControls();
    renderReplay();
  }

  function normalizedShiftOrigin() {
    const el = $('tdShiftOrigin');
    const raw = String(el ? el.value : state.shiftOrigin || '').trim();
    if (!/^([01]?\d|2[0-3]):[0-5]\d$/.test(raw)) {
      WB.toast('班次起点须为 HH:MM（例如 08:00）', 'warn');
      if (el) el.value = state.shiftOrigin;
      return null;
    }
    const parts = raw.split(':');
    const normalized = String(Number(parts[0])).padStart(2, '0') + ':' + parts[1];
    state.shiftOrigin = normalized;
    if (el && document.activeElement !== el) el.value = normalized;
    return normalized;
  }

  function statusZh(status) {
    const key = textOf(status);
    return STATUS_ZH[key] || key || '未知状态';
  }

  function localSummary(result) {
    const actions = result && Array.isArray(result.actions) ? result.actions : [];
    const byVehicle = {};
    actions.forEach(function (action, index) {
      if (!action || !action.vehicle_id) return;
      const key = textOf(action.vehicle_id);
      if (!byVehicle[key]) byVehicle[key] = [];
      byVehicle[key].push({ action: action, index: index });
    });
    let trips = 0;
    const taskIds = Object.create(null);
    Object.keys(byVehicle).forEach(function (vehicleId) {
      const list = byVehicle[vehicleId].slice().sort(function (a, b) {
        const ta = Number(a.action.t_start);
        const tb = Number(b.action.t_start);
        if (Number.isFinite(ta) && Number.isFinite(tb) && ta !== tb) return ta - tb;
        const sa = Number.isFinite(Number(a.action.seq)) ? Number(a.action.seq) : a.index;
        const sb = Number.isFinite(Number(b.action.seq)) ? Number(b.action.seq) : b.index;
        return sa - sb;
      });
      const onboard = Object.create(null);
      list.forEach(function (entry) {
        const action = entry.action;
        const kind = textOf(action.kind);
        if (kind === 'load' && Object.keys(onboard).length === 0) trips += 1;
        if (kind === 'load' && action.task_id) {
          onboard[textOf(action.task_id)] = true;
          taskIds[textOf(action.task_id)] = true;
        }
        if (kind === 'unload' && action.task_id) delete onboard[textOf(action.task_id)];
      });
    });
    let distance = 0;
    let empty = 0;
    actions.forEach(function (action) {
      const value = Number(action && action.distance_m);
      if (!Number.isFinite(value)) return;
      distance += value;
      if (['move_empty', 'move_with_empty_tool', 'return_depot'].indexOf(textOf(action.kind)) >= 0) empty += value;
    });
    return {
      vehicle_count: Object.keys(byVehicle).length,
      trip_count: trips,
      task_count: Object.keys(taskIds).length,
      total_distance_m: distance,
      empty_ratio: distance ? empty / distance : 0,
      derived: true,
    };
  }

  function sheetSummary(bundle, result) {
    if (bundle && bundle.summary && typeof bundle.summary === 'object') {
      return {
        vehicle_count: bundle.summary.vehicle_count,
        trip_count: bundle.summary.trip_count,
        task_count: bundle.summary.task_count,
        total_distance_m: bundle.summary.total_distance_m,
        empty_ratio: bundle.summary.empty_ratio,
        derived: false,
      };
    }
    return localSummary(result);
  }

  function judgeVerdict(result, bundle) {
    if (bundle && bundle.superseded === true) {
      return {
        tone: 'error',
        label: '计划已改排失效 · 禁止派车',
        detail: '原生产安排已改排升级到新 Rev，本快照已过期失效；请返回日常排产中心重新生成配送快照。',
      };
    }
    if (bundle && bundle.eligible === false) {
      return {
        tone: 'error',
        label: '单据不可用 · 禁止正式打印',
        detail: textOf(bundle.block_reason) || '单据未通过独立校验或物料守恒校验。',
      };
    }
    if (!result) {
      return { tone: 'idle', label: '尚未求解', detail: '配置引擎与时限后点击「开始求解」；也可直接载入历史求解记录。' };
    }
    const status = textOf(result.status);
    const validation = result.independent_validation || {};
    if (FEASIBLE_STATUSES.indexOf(status) >= 0) {
      if (validation.valid === true) {
        return { tone: 'ok', label: '方案可行 · 独立守恒校验通过', detail: '车辆、载重、时窗、装卸顺序与物料守恒已通过独立复算。' };
      }
      return {
        tone: 'error',
        label: '方案可行但独立校验未通过 · 禁止派车',
        detail: Array.isArray(validation.violations) && validation.violations.length
          ? textOf(validation.violations)
          : '独立校验未返回有效结论，请勿据此派车。',
      };
    }
    if (INFEASIBLE_STATUSES.indexOf(status) >= 0) {
      return { tone: 'error', label: '未获得可行方案', detail: '请查看下方结构化中文诊断原因，逐项核对后调整参数或车队再求解。' };
    }
    if (status === 'UNSUPPORTED_CONSTRAINT') {
      return {
        tone: 'error',
        label: '存在引擎不支持的约束',
        detail: (textOf(result.unsupported_rules) || '未知约束') + '；请调整案例约束或改用受支持的引擎。',
      };
    }
    return { tone: 'error', label: '求解未成功', detail: statusZh(status) };
  }

  function kpiCard(label, value, note, warn) {
    return (
      '<div class="wb-kpi"><div class="wb-kpi-label">' +
      esc(label) +
      '</div><div class="wb-kpi-value">' +
      esc(value) +
      '</div><div class="wb-kpi-note' +
      (warn ? ' is-warn' : '') +
      '">' +
      esc(note || '') +
      '</div></div>'
    );
  }

  function preflightCheckList(checks) {
    return (
      '<ul class="td-check-list">' +
      checks
        .map(function (check) {
          const status = textOf(check && check.status);
          const icon = status === 'passed' ? '✓ 通过' : status === 'warning' ? '提示' : '阻断';
          const nav = navButtonForHref(check && check.href);
          const code = textOf(check && check.code);
          return (
            '<li><span class="td-check-state is-' +
            esc(status || 'warning') +
            '">' +
            esc(icon) +
            '</span><span>' +
            esc(textOf(check && check.group)) +
            ' · ' +
            esc(textOf(check && check.message)) +
            (code ? ' <code>' + esc(code) + '</code>' : '') +
            '</span>' +
            nav +
            '</li>'
          );
        })
        .join('') +
      '</ul>'
    );
  }

  function navButtonForHref(href) {
    const raw = textOf(href).trim();
    if (!raw) return '';
    let view = '';
    let tab = '';
    let label = '';
    if (raw.indexOf('/daily-plan') === 0) {
      view = 'daily-ops';
      label = '去日常排产中心';
    } else if (raw.indexOf('/parameters') === 0) {
      view = 'foundation-config';
      tab = 'params';
      label = '去参数模板核对';
    } else if (raw.indexOf('/completion-review') === 0) {
      view = 'review-calendar';
      label = '去实绩回顾';
    } else if (raw.indexOf('/plant-viewer') === 0 || raw.indexOf('/logistics') === 0) {
      return '<button class="wb-btn wb-btn-ghost wb-btn-sm no-print" type="button" data-action="focus-map">去底图绑定</button>';
    }
    if (!view) return '';
    return (
      '<button class="wb-btn wb-btn-ghost wb-btn-sm no-print" type="button" data-action="nav" data-view="' +
      esc(view) +
      (tab ? '" data-tab="' + esc(tab) : '') +
      '">' +
      esc(label) +
      '</button>'
    );
  }

  function renderConclusion() {
    const host = $('tdConclusionHost');
    if (!host) return;
    if (!state.loaded) {
      host.innerHTML =
        '<section class="wb-card td-verdict">' +
        (state.error
          ? '<div class="wb-alert is-error"><strong>' +
            esc(state.error.title) +
            '</strong><div>' +
            esc(state.error.message) +
            '</div></div>'
          : '') +
        '<div class="wb-empty">尚未载入案例。默认已选中最新计划快照，点击「载入案例」开始；也可通过 case_id / snapshot_id 参数直达。</div>' +
        '</section>';
      return;
    }
    const result = state.solveResult;
    const bundle = state.sheets;
    const verdict = judgeVerdict(result, bundle);
    const prov = state.provenance || {};
    const side = prov.sidecar || {};
    const regimeRaw =
      (bundle && bundle.scenario_kind) ||
      prov.parameter_regime ||
      side.parameter_regime ||
      (state.loaded.snapshot && state.loaded.snapshot.scenario_kind) ||
      'synthetic';
    const regime = WB.regimeLabelZh(regimeRaw);
    const regimeTone = regimeRaw === 'field_verified' ? 'is-ok' : regimeRaw === 'field_trial' || regimeRaw === 'field_sample' ? 'is-info' : 'is-warn';
    const estimates = Array.isArray(prov.estimated_fields) ? prov.estimated_fields : [];
    const checks = state.preflight && Array.isArray(state.preflight.checks) ? state.preflight.checks : [];
    const blockers = checks.filter(function (check) { return check && check.status === 'blocked'; });
    const passed = checks.filter(function (check) { return check && check.status === 'passed'; });
    const superseded = blockers.filter(function (check) { return check && check.code === SUPERSEDED_CODE; });
    const summary = sheetSummary(bundle, result);
    const status = result ? textOf(result.status) : '';
    const runId = textOf(result && result.run_id);
    const planDate = textOf((bundle && bundle.plan_date) || (prov.daily_plan && prov.daily_plan.plan_date) || prov.plan_date);
    const caseSel = $('tdCaseSelect');
    const selectedCase = caseSel ? textOf(caseSel.value) : '';
    const caseMismatch = Boolean(selectedCase && state.caseId && selectedCase !== state.caseId);
    const emptyRatio = Number(summary.empty_ratio);
    const emptyWarn = Number.isFinite(emptyRatio) && emptyRatio > 0.35;
    const badgeTone = verdict.tone === 'ok' ? 'is-ok' : verdict.tone === 'error' ? 'is-danger' : verdict.tone === 'warn' ? 'is-warn' : '';

    const chunks = [];
    chunks.push(
      '<section class="wb-card td-verdict' + (verdict.tone === 'idle' ? '' : ' is-' + verdict.tone) + '">'
    );
    chunks.push(
      '<div class="td-verdict-head"><div><h2 class="wb-card-title">本次求解结论</h2>' +
        '<p class="wb-card-subtitle">问题 ' +
        esc(textOf(state.loaded.problem_id)) +
        ' · 输入哈希 ' +
        esc(textOf(state.loaded.input_hash).slice(0, 12)) +
        (planDate ? ' · 计划日期 ' + esc(planDate) : '') +
        '</p></div><div class="td-badge-row">' +
        '<span class="wb-badge is-info">' +
        esc(WB.state.env_mode_label || WB.envLabelZh(WB.state.env_mode)) +
        '</span>' +
        '<span class="wb-badge ' +
        regimeTone +
        '">' +
        esc(regime) +
        '</span>' +
        (estimates.length
          ? '<span class="wb-badge is-warn">含估算项 ' + estimates.length + ' 项</span>'
          : '') +
        (runId ? '<span class="wb-badge">run ' + esc(runId.slice(0, 8)) + '</span>' : '') +
        '</div></div>'
    );
    chunks.push(
      '<div class="td-status-line"><span class="wb-badge ' +
        badgeTone +
        '">' +
        esc(verdict.label) +
        '</span><span>' +
        esc(verdict.detail) +
        '</span>' +
        (status ? '<span class="wb-badge">' + esc(statusZh(status)) + ' · ' + esc(status) + '</span>' : '') +
        '</div>'
    );

    if (caseMismatch) {
      chunks.push(
        '<div class="wb-alert is-warn">已在下拉中选择案例「' +
          esc(caseName(selectedCase)) +
          '」但尚未载入，当前结论仍属于 ' +
          esc(caseName(state.caseId)) +
          '；请点击「载入案例」后再求解。</div>'
      );
    }

    if (!result) {
      const tasks = (state.loaded.snapshot && state.loaded.snapshot.tasks) || [];
      const ops = (prov.daily_plan && prov.daily_plan.operations) || [];
      chunks.push('<div class="td-input-count">已载入 ' + (ops.length ? ops.length + ' 道生产工序 · ' : '') +
        tasks.length + ' 单运输任务。求解后显示车辆、趟次和里程。</div>');
    } else chunks.push(
      '<div class="td-kpis">' +
        kpiCard('启用车辆数', fmtInt(summary.vehicle_count) + ' 台', '参与本方案的车辆') +
        kpiCard('总配送趟次数', fmtInt(summary.trip_count) + ' 趟', '按装车起点划分趟次') +
        kpiCard('覆盖工序任务数', fmtInt(summary.task_count) + ' 单', '本方案已安排的任务') +
        kpiCard('总行驶里程', fmtInt(summary.total_distance_m) + ' m', '含重载、空驶与返场') +
        kpiCard(
          '空驶率',
          fmtPct(emptyRatio),
          emptyWarn ? '空驶率偏高：可考虑提高拼载或优化返场路线' : '空驶里程 / 总行驶里程',
          emptyWarn
        ) +
        '</div>'
    );

    if (state.error) {
      chunks.push(
        '<div class="wb-alert is-error td-blocker-banner"><span class="td-banner-title">' +
          esc(state.error.title) +
          '</span><div>' +
          esc(state.error.message) +
          '</div><button class="wb-btn wb-btn-sm no-print" type="button" data-action="clear-error">知道了</button></div>'
      );
    } else if (state.notice && !caseMismatch) {
      chunks.push('<div class="wb-alert is-info">' + esc(state.notice) + '</div>');
    }

    if (superseded.length) {
      chunks.push(
        '<div class="wb-alert is-error td-blocker-banner"><span class="td-banner-title">⛔ 原生产安排已改排升级到新 Rev，本快照已过期失效（PLAN_SUPERSEDED）</span>' +
          superseded.map(function (check) { return '<div>' + esc(textOf(check.message)) + '</div>'; }).join('') +
          '<div class="wb-row" style="margin-top:8px"><button class="wb-btn wb-btn-sm no-print" type="button" data-action="nav" data-view="daily-ops">返回日常排产中心重新生成快照</button></div></div>'
      );
    } else if (blockers.length) {
      chunks.push(
        '<div class="wb-alert is-error td-blocker-banner"><span class="td-banner-title">⛔ 存在 ' +
          blockers.length +
          ' 项阻断，暂不能求解或出单</span><ul>' +
          blockers
            .map(function (check) {
              return (
                '<li>' +
                esc(textOf(check.message)) +
                (check.code ? ' <code>' + esc(textOf(check.code)) + '</code>' : '') +
                navButtonForHref(check.href) +
                '</li>'
              );
            })
            .join('') +
          '</ul></div>'
      );
    }

    const diagnosis = result && result.diagnostics && Array.isArray(result.diagnostics.infeasibility_diagnosis)
      ? result.diagnostics.infeasibility_diagnosis
      : [];
    const summaryZh = textOf(result && result.diagnostics && result.diagnostics.summary_zh);
    if (diagnosis.length || (result && INFEASIBLE_STATUSES.indexOf(status) >= 0)) {
      chunks.push(
        '<div class="td-diagnosis"><h4>未获得可行方案的中文原因</h4>' +
          (summaryZh ? '<p>' + esc(summaryZh) + '</p>' : '') +
          (diagnosis.length
            ? '<ul>' +
              diagnosis
                .map(function (item) {
                  const code = textOf(item && item.code);
                  const taskId = textOf(item && item.task_id);
                  return (
                    '<li><strong>' +
                    esc(textOf(item && item.category_zh) || '冲突原因') +
                    '</strong>：' +
                    esc(textOf(item && item.message_zh) || '未提供说明') +
                    (code ? ' <code>' + esc(code) + '</code>' : '') +
                    (taskId ? ' · 任务 ' + esc(taskId) : '') +
                    '</li>'
                  );
                })
                .join('') +
              '</ul>'
            : '<p>求解器未返回结构化诊断；请核对车队班次、任务时间窗、工装兼容与道路连通性，此提示不构成业务无解证明。</p>') +
          '</div>'
      );
    }

    if (checks.length) {
      const open = blockers.length > 0 || !state.preflight || state.preflight.ready === false || state.preflightOpen;
      chunks.push(
        '<details class="td-preflight" id="tdPreflightRow"' +
          (open ? ' open' : '') +
          '><summary>' +
          (blockers.length
            ? '技术预检明细（' + checks.length + ' 项 · 含 ' + blockers.length + ' 项阻断）'
            : '已通过技术预检明细（' + (passed.length || checks.length) + ' 项）') +
          '</summary>' +
          preflightCheckList(checks) +
          '</details>'
      );
    }

    if (estimates.length) {
      chunks.push(
        '<details class="td-estimates" id="tdEstimatesRow"' +
          (state.estimatesOpen ? ' open' : '') +
          '><summary>查看 ' +
          estimates.length +
          ' 项分级估算参数被引用的工序</summary><ul>' +
          estimates
            .map(function (item) {
              return '<li>' + esc(textOf(item)) + '</li>';
            })
            .join('') +
          '</ul></details>'
      );
    }

    chunks.push('</section>');
    host.innerHTML = chunks.join('');
  }

  function renderSolveLine() {
    const clockEl = $('tdSolveClock');
    const stateEl = $('tdSolveState');
    const progress = $('tdProgress');
    const config = solveConfig();
    const liveElapsed = state.solving ? Math.max(state.elapsedMs, Date.now() - state.startedAt) : state.elapsedMs;
    if (clockEl) clockEl.textContent = clockText(liveElapsed);
    const ratio = state.solving ? Math.min(1, liveElapsed / (config.timeLimit * 1000)) : state.solveResult ? 1 : 0;
    if (progress) {
      progress.classList.toggle('is-over', state.solving && ratio >= 1);
      const fill = progress.firstElementChild;
      if (fill) fill.style.width = Math.round(ratio * 100) + '%';
    }
    let text = '等待载入案例';
    if (state.solving) {
      text = '求解进行中… 已用 ' + clockText(liveElapsed) + ' / 上限 ' + config.timeLimit.toFixed(1) + ' 秒';
      if (state.serverJob) {
        text += ' · 服务端任务 ' + textOf(state.serverJob.job_id).slice(0, 8) + ' 运行 ' + fmtSec(state.serverJob.elapsed_s);
      }
      if (state.cancelRequested) text += ' · 正在取消…';
    } else if (state.loaded && $('tdCaseSelect').value !== state.caseId) {
      text = '所选案例尚未载入，请点击「载入案例」';
    } else if (state.loaded && state.preflight && !state.preflight.ready) {
      text = '预检未通过 · 请查看下方阻断项';
    } else if (state.cancelRequested && !state.solveResult) {
      text = '本次求解已取消（后端已终止求解进程），可调整参数后重新开始';
    } else if (state.solveResult) {
      text =
        '求解完成：' +
        statusZh(state.solveResult.status) +
        ' · 用时 ' +
        fmtSec(state.solveResult.elapsed_s) +
        ' · 引擎 ' +
        textOf(state.solveResult.engine && state.solveResult.engine.name);
    } else if (state.loaded) {
      text = '已载入 ' + caseName(state.caseId);
    }
    if (stateEl) stateEl.textContent = text;
  }

  function updateControls() {
    const locked = state.busy || state.solving;
    const loaded = Boolean(state.loaded);
    const caseSel = $('tdCaseSelect');
    const caseVal = caseSel ? String(caseSel.value || '') : '';
    const hasCase = Boolean(caseVal);
    const editableCase = hasCase && caseVal.indexOf('builtin:') !== 0;
    const caseMismatch = Boolean(state.caseId && caseVal !== state.caseId);
    if (caseSel) caseSel.disabled = locked;
    $('tdPlan').disabled = $('tdParameter').disabled = locked;
    toggleButton('tdBuildPlan', locked || !selectedPlan());
    toggleButton('tdRefreshCases', locked);
    toggleButton('tdLoadCase', locked || !hasCase);
    toggleButton('tdRenameCase', locked || !editableCase);
    toggleButton('tdDeleteCase', locked || !editableCase);
    const renBtn = $('tdRenameCase');
    const delBtn = $('tdDeleteCase');
    if (renBtn) renBtn.title = editableCase ? '重命名所选快照或回放案例' : '内置基准算例为只读，不可重命名';
    if (delBtn) delBtn.title = editableCase ? '删除所选快照或回放案例' : '内置基准算例为只读，不可删除';
    const config = solveConfig();
    for (const [id, hint, error] of [['tdSpeedInput', 'tdSpeedError', config.speedError],
                                    ['tdTimeLimit', 'tdLimitError', config.limitError]]) {
      $(id).setCustomValidity(error);
      $(id).setAttribute('aria-invalid', String(Boolean(error)));
      if ($(hint).textContent !== error) $(hint).textContent = error;
    }
    for (const id of ['tdRefreshMaps', 'tdMapSelect', 'tdRoutingMode', 'tdSpeedInput', 'tdTimeLimit', 'tdEngine']) {
      toggleButton(id, locked);
    }
    toggleButton('tdConsolidation', locked || config.engine === 'greedy_baseline');
    const bindReason = !loaded ? '请先载入案例' : caseMismatch ? '请先载入所选案例' :
      !$('tdMapSelect').value ? '请先在画板中保存地图，再刷新底图' : config.speedError;
    toggleButton('tdBindMap', locked || bindReason);
    $('tdBindMap').title = bindReason;
    const solveReason = !loaded ? '请先载入计划快照或案例' : caseMismatch ? '请先点击「载入案例」' :
      config.limitError || config.speedError || (state.mapping ? '请完成或取消点位映射' :
        state.preflight?.ready === false ? '技术预检存在阻断项，求解已锁定' : '');
    toggleButton('tdSolve', locked || state.solveGuard || solveReason);
    toggleButton('tdCancelSolve', !state.solving || state.cancelRequested);
    $('tdJumpSheets').hidden = caseMismatch || !state.sheets || locked;
    toggleButton('tdRefreshSheets', caseMismatch || locked || !state.solveResult);
    toggleButton('tdExportDispatch', caseMismatch || !state.sheets);
    toggleButton('tdExportPicking', caseMismatch || !state.sheets);
    const preflightBlocked = isPreflightPrintBlocked(state.preflight);
    const printBlocked = !state.sheets || state.sheets.superseded === true || state.sheets.eligible === false || preflightBlocked;
    toggleButton('tdPrintSheets', caseMismatch || locked || printBlocked);
    toggleButton('tdGoReview', caseMismatch || !state.sheets || !state.sheets.plan_id);
    const shift = $('tdShiftOrigin');
    if (shift && document.activeElement !== shift) shift.value = state.shiftOrigin;
    const cancelBtn = $('tdCancelSolve');
    if (cancelBtn) cancelBtn.className = 'wb-btn' + (state.solving ? ' td-btn-armed' : '');
    const solveBtn = $('tdSolve');
    if (solveBtn) {
      solveBtn.textContent = state.solving ? '求解进行中…' : state.solveResult ? '重新求解' : '开始求解';
      solveBtn.title = solveReason || (state.solving ? '正在求解，请等待结果或取消' : state.solveGuard ? '已收到求解请求，请勿重复点击' : '');
    }
    renderPrintHint();
  }

  function startTimers() {
    stopTimers();
    state.timerId = setInterval(tickClock, CLOCK_INTERVAL_MS);
    state.pollId = setInterval(pollSolveStatus, POLL_INTERVAL_MS);
    tickClock();
    pollSolveStatus();
  }

  function stopTimers() {
    if (state.timerId) {
      clearInterval(state.timerId);
      state.timerId = null;
    }
    if (state.pollId) {
      clearInterval(state.pollId);
      state.pollId = null;
    }
  }

  function tickClock() {
    if (!state.solving) return;
    state.elapsedMs = Math.max(0, Date.now() - state.startedAt);
    renderSolveLine();
  }

  async function pollSolveStatus() {
    if (!state.solving || state.pollBusy) return;
    state.pollBusy = true;
    try {
      const info = await WB.get('plant/solve_status');
      if (!state.solving) return;
      const jobs = info && Array.isArray(info.jobs) ? info.jobs : [];
      const problemId = state.loaded && state.loaded.problem_id;
      const mine = jobs.find(function (job) {
        return job && job.problem_id === problemId;
      });
      state.serverJob = mine || null;
      renderSolveLine();
    } catch (_) {
      /* 轮询失败不打断求解主流程，也不弹错误 */
    } finally {
      state.pollBusy = false;
    }
  }

  async function startSolve() {
    if (!state.loaded) {
      WB.toast('请先载入求解案例', 'warn');
      return;
    }
    updateControls();
    if ($('tdSolve').disabled) return;
    const config = solveConfig();
    // Small cases can finish before the second click of a double-click.
    state.solveGuard = true;
    setTimeout(function () {
      state.solveGuard = false;
      updateControls();
    }, 500);
    state.error = null;
    state.notice = '';
    state.cancelRequested = false;
    state.elapsedMs = 0;
    state.startedAt = 0;
    state.busy = true;
    updateControls();
    try {
      const report = await refreshPreflight();
      if (!report || report.ready === false) {
        const blockers = report && Array.isArray(report.checks)
          ? report.checks.filter(function (check) { return check && check.status === 'blocked'; })
          : [];
        state.error = {
          title: '求解前技术预检未通过，已阻止求解',
          message: blockers.length
            ? blockers.map(function (check) { return (check.code ? '[' + textOf(check.code) + '] ' : '') + textOf(check.message); }).join('；')
            : '技术预检未就绪，请按结论卡中的阻断项处理后再试。',
        };
        state.busy = false;
        renderAll();
        WB.toast('技术预检存在阻断项，未启动求解', 'error', 6000);
        return;
      }
      const changed = await ensureConsolidation(config.consolidation);
      if (changed) {
        const again = await refreshPreflight();
        if (!again || again.ready === false) {
          state.error = { title: '切换拼载模式后预检未通过', message: '请先处理结论卡中的阻断项，再开始求解。' };
          state.busy = false;
          renderAll();
          return;
        }
      }
      state.solving = true;
      state.cancelRequested = false;
      state.startedAt = Date.now();
      state.elapsedMs = 0;
      state.serverJob = null;
      state.busy = false;
      renderSolveLine();
      updateControls();
      startTimers();
      const payload = {
        problem_id: state.loaded.problem_id,
        input_hash: state.loaded.input_hash,
        delivery_snapshot_id: deliverySnapshotId(),
        engine: config.engine,
        time_limit_s: config.timeLimit,
        num_workers: NUM_WORKERS,
        use_greedy_hint: true,
        enable_consolidation: config.consolidation,
        options: {
          time_limit_s: config.timeLimit,
          num_workers: NUM_WORKERS,
          enable_consolidation: config.consolidation,
          use_greedy_hint: true,
        },
      };
      const result = await WB.post('plant/solve', payload);
      state.solveResult = result || null;
      state.sheets = null;
      state.error = null;
      state.notice = '';
      state.replayDirty = true;
      renderAll();
      if (result && FEASIBLE_STATUSES.indexOf(textOf(result.status)) >= 0) {
        await maybeLoadSheets();
      } else {
        WB.toast(
          '求解结束但未获得可行方案：' + statusZh(result && result.status) + '，请查看中文诊断原因',
          'warn',
          6400
        );
      }
    } catch (err) {
      if (err && err.code === 'SOLVE_CANCELLED') {
        state.cancelRequested = true;
        state.solveResult = null;
        state.sheets = null;
        state.error = null;
        state.notice = '已取消本次求解（后端已终止求解子进程）；不会记为系统故障，可调整参数后重新开始。';
        WB.toast('已取消本次求解', 'info', 4200);
      } else {
        state.error = { title: '求解失败', message: describeError(err) };
        WB.toast('求解失败：' + describeError(err), 'error', 6500);
      }
    } finally {
      stopTimers();
      state.solving = false;
      state.busy = false;
      state.elapsedMs = state.startedAt ? Math.max(0, Date.now() - state.startedAt) : 0;
      state.serverJob = null;
      if (state.solveResult) state.cancelRequested = false;
      renderAll();
      updateControls();
    }
  }

  async function cancelSolve() {
    if (!state.solving || state.cancelRequested) return;
    state.cancelRequested = true;
    renderSolveLine();
    updateControls();
    try {
      const cancelPayload = {};
      if (state.serverJob && state.serverJob.job_id) cancelPayload.job_id = state.serverJob.job_id;
      if (state.loaded && state.loaded.problem_id) cancelPayload.problem_id = state.loaded.problem_id;
      const res = await WB.post('plant/cancel', cancelPayload);
      if (res && res.cancelled) {
        WB.toast('已请求取消求解，正在等待后端终止求解进程…', 'info', 4200);
      } else {
        WB.toast('当前没有正在运行的后端求解任务（可能刚好完成）', 'warn', 4200);
      }
    } catch (err) {
      state.cancelRequested = false;
      WB.toast('取消求解请求失败：' + describeError(err), 'error');
    }
    renderSolveLine();
    updateControls();
  }

  async function maybeLoadSheets() {
    const result = state.solveResult;
    if (!result || !result.run_id) return false;
    if (FEASIBLE_STATUSES.indexOf(textOf(result.status)) < 0) {
      state.sheets = null;
      renderAll();
      return false;
    }
    const origin = normalizedShiftOrigin();
    if (origin === null) return false;
    state.sheetsLoading = true;
    renderSheets();
    updateControls();
    try {
      const bundle = await WB.post('plant/trip_sheets', {
        run_id: result.run_id,
        shift_origin_hhmm: origin,
      });
      state.sheets = bundle || null;
      if (bundle && (bundle.superseded === true || bundle.eligible === false)) {
        state.notice = '单据已生成但不可正式派车：' + (textOf(bundle.block_reason) || '计划已改排失效');
        WB.toast('单据不可正式派车：' + state.notice, 'error', 7000);
      } else if (bundle) {
        state.notice = bundle.watermark
          ? '单据已生成，附水印：' + textOf(bundle.watermark)
          : '配送任务单与库房拣货单已生成，物料守恒校验通过。';
        WB.toast('配送任务单与库房拣货单已生成', 'ok', 3200);
      }
    } catch (err) {
      state.sheets = null;
      state.error = { title: '生成配送单据失败', message: describeError(err) };
      WB.toast('生成配送单据失败：' + describeError(err), 'error', 6500);
    } finally {
      state.sheetsLoading = false;
      renderAll();
      updateControls();
    }
    return Boolean(state.sheets);
  }
  /* ------------------------------------------------------------------ */
  /* 计划配送物料明细（杜绝 [object Object]）                            */
  /* ------------------------------------------------------------------ */
  function renderMaterials() {
    const host = $('tdMaterialsBody');
    const countEl = $('tdMaterialsCount');
    const subtitle = $('tdMaterialsSubtitle');
    if (!host) return;
    if (!state.loaded) {
      host.innerHTML = '<div class="wb-empty">尚未载入案例，载入后按列车/车厢、工序、工位与物料分列展示。</div>';
      setBadge('tdMaterialsCount', '0 项');
      if (subtitle) subtitle.textContent = '按工序分列展示；缺单位物料以红色徽章标出，不做静默补零';
      return;
    }
    const tasks = planTasks();
    const rows = [];
    let materialLines = 0;
    let missingLines = 0;
    tasks.forEach(function (task) {
      const car = trainCarLabel(task || {});
      const processName = textOf(task && (task.process_name || task.name || task.process)) || '—';
      const deliveryName = textOf(task && task.delivery_name) || locName(task && task.delivery_id);
      const region = textOf(task && (task.region_title || task.region));
      const place = deliveryName + (region && region !== deliveryName ? '（' + region + '）' : '') || '—';
      const materials = toMaterialArray(task && (task.outbound_bom_preview || task.materials || task.bom_preview));
      if (!materials.length) {
        rows.push(
          '<tr><td>' +
            esc(car) +
            '</td><td>' +
            esc(processName) +
            '</td><td>' +
            esc(place) +
            '</td><td colspan="5" class="is-note">该工序未提供物料预览明细，请以 BOM 出库单为准</td></tr>'
        );
        return;
      }
      materials.forEach(function (raw) {
        const view = materialView(raw);
        if (view.isSummary) {
          rows.push(
            '<tr class="is-note-row"><td colspan="3">' +
              esc(car) +
              ' · ' +
              esc(processName) +
              '</td><td colspan="5">' +
              esc(view.name) +
              '</td></tr>'
          );
          return;
        }
        materialLines += 1;
        if (view.unitMissing) missingLines += 1;
        rows.push(
          '<tr><td>' +
            esc(car) +
            '</td><td>' +
            esc(processName) +
            '</td><td>' +
            esc(place) +
            '</td><td>' +
            esc(view.code || '—') +
            '</td><td>' +
            esc(view.name) +
            '</td><td class="is-num">' +
            esc(view.qty === '' ? '—' : view.qty) +
            '</td><td>' +
            unitCellHtml(view) +
            '</td><td>' +
            esc(view.remark || '—') +
            '</td></tr>'
        );
      });
    });
    if (!tasks.length) {
      host.innerHTML = '<div class="wb-empty">当前快照未包含配送任务，请核对计划快照或重新生成。</div>';
      setBadge('tdMaterialsCount', '0 单');
      return;
    }
    host.innerHTML =
      '<div class="td-table-scroll"><table class="wb-table td-materials-table">' +
      '<caption>共 ' +
      esc(tasks.length) +
      ' 个工序任务 · ' +
      esc(materialLines) +
      ' 行物料' +
      (missingLines ? ' · ' + esc(missingLines) + ' 行缺单位（已标红）' : '') +
      '</caption>' +
      '<thead><tr><th>列车/车厢</th><th>工序名称</th><th>卸货工位/区域</th><th>物料编码</th><th>物料名称</th>' +
      '<th>计划配送数量</th><th>单位</th><th>备注</th></tr></thead><tbody>' +
      rows.join('') +
      '</tbody></table></div>';
    labelTableCells(host);
    setBadge('tdMaterialsCount', tasks.length + ' 单 / ' + materialLines + ' 行', missingLines ? 'warn' : '');
    if (subtitle) {
      subtitle.textContent = missingLines
        ? '缺单位物料 ' + missingLines + ' 行已红色徽章标注，请补齐 BOM 单位后再派车。'
        : '按工序分列展示；缺单位物料会以红色徽章标出，不做静默补零。';
    }
  }

  /* ------------------------------------------------------------------ */
  /* 配送任务单 / 库房拣货单                                             */
  /* ------------------------------------------------------------------ */
  function watermarkHtml(bundle) {
    const text = textOf(bundle && bundle.watermark).trim();
    if (!text) return '';
    const soft = text.indexOf('估算') >= 0;
    return '<div class="td-watermark' + (soft ? ' is-soft' : '') + '">' + esc(text) + '</div>';
  }

  function signRow(kind) {
    const cells =
      kind === 'picking'
        ? ['备料人：____________', '库管复核：____________', '领用人：____________', '时间：____________']
        : ['备料人：____________', '配送司机：____________', '工位签收：____________', '时间：____________'];
    return (
      '<div class="td-sign-row">' +
      cells
        .map(function (text) {
          return '<span>' + esc(text) + '</span>';
        })
        .join('') +
      '</div>'
    );
  }

  function sheetHead(title, subtitle, bundle) {
    const meta = [
      textOf(subtitle),
      '计划日期 ' + (textOf(bundle && bundle.plan_date) || '—'),
      '班次起点 ' + state.shiftOrigin,
      '计划单号 ' + (textOf(bundle && bundle.plan_id) || '—'),
      bundle && bundle.plan_revision !== null && bundle.plan_revision !== undefined
        ? 'Rev ' + textOf(bundle.plan_revision)
        : '',
    ]
      .filter(Boolean)
      .join(' ｜ ');
    return (
      '<header class="td-sheet-head"><h3 class="td-sheet-title">' +
      esc(title) +
      '</h3><div class="td-sheet-meta">' +
      esc(meta) +
      '</div>' +
      watermarkHtml(bundle) +
      '</header>'
    );
  }

  function taskBlockHtml(task, stop) {
    if (!task || typeof task !== 'object') return '';
    const taskId = textOf(task.task_id || task.id);
    const materials = toMaterialArray(task.materials || task.outbound_bom_preview);
    const mass = task.cargo_mass_kg !== null && task.cargo_mass_kg !== undefined ? fmtNumber(task.cargo_mass_kg) + ' kg' : '—';
    let rows = '';
    if (!materials.length) {
      rows = '<tr class="is-note-row"><td colspan="6">该任务未携带物料明细（可能为纯工装转运，以 BOM 出库单为准）</td></tr>';
    } else {
      materials.forEach(function (raw, index) {
        const view = materialView(raw);
        if (view.isSummary) {
          rows += '<tr class="is-note-row"><td colspan="6">' + esc(view.name) + '</td></tr>';
          return;
        }
        rows +=
          '<tr><td>' +
          esc(view.code || '—') +
          '</td><td>' +
          esc(view.name) +
          '</td><td class="is-num">' +
          esc(view.qty === '' ? '—' : view.qty) +
          '</td><td>' +
          unitCellHtml(view) +
          '</td><td class="is-num">' +
          esc(index === 0 ? mass : '—') +
          '</td><td>' +
          esc(view.remark || '—') +
          '</td></tr>';
      });
    }
    return (
      '<div class="td-stop-task">本站在修：' +
      esc(trainCarLabel(task)) +
      ' ｜ 工序：' +
      esc(textOf(task.process_name || task.name) || '—') +
      ' ｜ 单包重：' +
      esc(mass) +
      (taskId ? ' ｜ 任务 <code>' + esc(taskId) + '</code>' : '') +
      '</div>' +
      '<div class="td-table-scroll"><table class="td-sheet-table">' +
      '<caption>本站' +
      esc(stop && stop.kind === 'load' ? '装车取货' : '到站卸货') +
      '物料明细</caption>' +
      '<thead><tr><th>物料编码</th><th>物料名称</th><th>数量</th><th>单位</th><th>单包重 kg</th><th>备注</th></tr></thead>' +
      '<tbody>' +
      rows +
      '</tbody></table></div>'
    );
  }

  function stopBlockHtml(stop, bundle) {
    const tasks = Array.isArray(stop && stop.tasks) ? stop.tasks : [];
    const action = textOf(stop && stop.action_zh) || WB.actionLabelZh(textOf(stop && stop.kind));
    const badgeTone = stop && stop.kind === 'load' ? 'is-info' : 'is-ok';
    const arrival = textOf(stop && stop.arrival_time) || WB.formatShiftClock(stop && stop.t_start, state.shiftOrigin);
    const departure = textOf(stop && stop.departure_time) || WB.formatShiftClock(stop && stop.t_end, state.shiftOrigin);
    return (
      '<div class="td-stop"><div class="td-stop-head">' +
      '<span>停靠 #' +
      esc(textOf(stop && stop.stop_no) || '—') +
      '</span><span class="wb-badge ' +
      badgeTone +
      '">' +
      esc(action) +
      '</span><span>' +
      esc(textOf(stop && stop.loc_name) || locName(stop && stop.loc_id)) +
      '</span><span class="td-stop-time">到达 ' +
      esc(arrival) +
      ' · 离开 ' +
      esc(departure) +
      '</span></div>' +
      tasks
        .map(function (task) {
          return taskBlockHtml(task, stop);
        })
        .join('') +
      '</div>'
    );
  }

  function tripBlockHtml(trip, index) {
    const stops = Array.isArray(trip && trip.stops) ? trip.stops : [];
    const taskIds = Array.isArray(trip && trip.task_ids) ? trip.task_ids : [];
    const start = stops.length ? textOf(stops[0].arrival_time) : WB.formatShiftClock(trip && trip.t_start, state.shiftOrigin);
    const end = stops.length
      ? textOf(stops[stops.length - 1].departure_time)
      : WB.formatShiftClock(trip && trip.t_end, state.shiftOrigin);
    const multi = taskIds.length > 1;
    return (
      '<article class="td-trip"><div class="td-trip-head">' +
      '<span class="td-trip-no">第 ' +
      esc(textOf(trip && trip.trip_no) || String(index + 1)) +
      ' 趟</span><code class="td-trip-code">' +
      esc(textOf(trip && trip.trip_id)) +
      '</code><span class="td-trip-clock">' +
      esc(start) +
      ' → ' +
      esc(end) +
      '</span>' +
      (multi ? '<span class="wb-badge is-warn">拼载趟次（共 ' + taskIds.length + ' 单）</span>' : '') +
      '<span class="td-trip-note">停靠 ' + stops.length + ' 站</span>' +
      '</div>' +
      stops
        .map(function (stop) {
          return stopBlockHtml(stop, trip);
        })
        .join('') +
      '</article>'
    );
  }

  function dispatchPages(bundle) {
    const vehicles = Array.isArray(bundle.vehicle_sheets) ? bundle.vehicle_sheets : [];
    if (!vehicles.length) {
      return '<div class="wb-empty">本次方案没有可打印的车辆趟次（可能没有已执行任务）。</div>';
    }
    return vehicles
      .map(function (vehicle) {
        const trips = Array.isArray(vehicle.trips) ? vehicle.trips : [];
        return (
          '<section class="td-sheet-page" data-td-sheet="dispatch" data-vehicle="' +
          esc(textOf(vehicle.vehicle_id)) +
          '">' +
          sheetHead(
            '按车按趟配送任务单',
            '车号 ' + textOf(vehicle.vehicle_id) + '（' + (textOf(vehicle.vehicle_name) || '—') + '）',
            bundle
          ) +
          trips
            .map(function (trip, index) {
              return tripBlockHtml(trip, index);
            })
            .join('') +
          signRow('dispatch') +
          '</section>'
        );
      })
      .join('');
  }

  function conservationHtml(bundle) {
    const conservation = (bundle && bundle.conservation) || {};
    const violations = Array.isArray(conservation.violations) ? conservation.violations : [];
    if (conservation.valid === true) {
      return (
        '<div class="td-conservation"><span class="wb-badge is-ok">库房发料 == 分站卸货 == 计划需求 100% 守恒</span>' +
        '<span>已核对 ' +
        esc(textOf(conservation.checked_task_count)) +
        ' 个任务 / ' +
        esc(textOf(conservation.checked_material_lines)) +
        ' 行物料</span></div>'
      );
    }
    return (
      '<div class="td-conservation"><span class="wb-badge is-danger">物料守恒校验未通过</span>' +
      (violations.length
        ? '<ul>' +
          violations
            .map(function (item) {
              return '<li>' + esc(textOf(item)) + '</li>';
            })
            .join('') +
          '</ul>'
        : '<span>未返回具体差异，请勿据此派车。</span>') +
      '</div>'
    );
  }

  function pickingPages(bundle) {
    const sheets = Array.isArray(bundle.picking_sheets) ? bundle.picking_sheets : [];
    if (!sheets.length) {
      return '<div class="wb-empty">本次方案没有库房拣货明细（可能没有出库任务）。</div>';
    }
    return sheets
      .map(function (sheet) {
        const materials = Array.isArray(sheet.materials) ? sheet.materials : [];
        const rows = materials.length
          ? materials
              .map(function (line) {
                const view = WB.formatMaterialItem(line);
                const byTrip = Array.isArray(line.by_trip)
                  ? line.by_trip
                      .map(function (part) {
                        return textOf(part.trip_id || part.vehicle_id) + ' × ' + textOf(part.qty) + (view.unit ? ' ' + view.unit : '');
                      })
                      .join('；')
                  : '';
                return (
                  '<tr><td>' +
                  esc(view.code || '—') +
                  '</td><td>' +
                  esc(view.name) +
                  '</td><td class="is-num">' +
                  esc(view.qty === '' ? '—' : view.qty) +
                  '</td><td>' +
                  unitCellHtml(view) +
                  '</td><td>' +
                  esc(byTrip || '—') +
                  '</td></tr>'
                );
              })
              .join('')
          : '<tr class="is-note-row"><td colspan="5">该库房没有需汇总的备料明细</td></tr>';
        return (
          '<section class="td-sheet-page" data-td-sheet="picking">' +
          sheetHead('库房拣货汇总单', '发料库房 ' + (textOf(sheet.orig_name) || textOf(sheet.orig_id)), bundle) +
          '<div class="td-table-scroll"><table class="td-sheet-table">' +
          '<caption>按物料编码汇总备料，明细列示涉及车次/趟次</caption>' +
          '<thead><tr><th>物料编码</th><th>物料名称</th><th>汇总备料数量</th><th>单位</th><th>涉及车次/趟次</th></tr></thead>' +
          '<tbody>' +
          rows +
          '</tbody></table></div>' +
          conservationHtml(bundle) +
          signRow('picking') +
          '</section>'
        );
      })
      .join('');
  }

  function renderPrintHint() {
    const hint = $('tdPrintHint');
    if (!hint) return;
    const bundle = state.sheets;
    if (!bundle) {
      hint.textContent = '打印在求解并生成单据后可用。';
      return;
    }
    if (bundle.superseded === true || bundle.eligible === false) {
      hint.textContent = '已禁用正式打印：' + (textOf(bundle.block_reason) || '计划已改排失效');
      return;
    }
    const watermark = textOf(bundle.watermark);
    hint.textContent = watermark
      ? '打印页眉将附带水印：' + watermark
      : '打印仅输出当前标签页的 A4 单据，不触发任何写库请求。';
  }

  function labelTableCells(host) {
    for (const table of host.querySelectorAll('table')) {
      const headers = table.tHead.rows[0].cells;
      for (const row of table.tBodies[0].rows) {
        for (const cell of row.cells) {
          if (cell.colSpan === 1) cell.dataset.label = headers[cell.cellIndex].textContent;
        }
      }
    }
  }

  function renderSheets() {
    const host = $('tdPrintArea');
    const banner = $('tdSheetsBanner');
    if (!host) return;
    const tabs = $('tdSheetTabs');
    if (tabs) {
      Array.prototype.forEach.call(tabs.querySelectorAll('[data-action="tab"]'), function (btn) {
        const active = btn.getAttribute('data-tab') === state.tab;
        btn.classList.toggle('is-active', active);
        btn.setAttribute('aria-selected', active ? 'true' : 'false');
      });
    }
    if (banner) banner.innerHTML = '';
    if (state.sheetsLoading) {
      setBadge('tdSheetsBadge', '生成中', 'info');
      host.innerHTML = '<div class="wb-empty">正在按班次起点 ' + esc(state.shiftOrigin) + ' 生成配送任务单与库房拣货单…</div>';
      renderPrintHint();
      return;
    }
    const bundle = state.sheets;
    if (!bundle) {
      setBadge('tdSheetsBadge', '待生成');
      host.innerHTML =
        '<div class="wb-empty">' +
        (state.solveResult
          ? '当前求解未获得可行解，暂不生成正式单据；请先处理中文无解原因或调整参数。'
          : '求解并生成单据后在此查看按车×趟×站任务单与库房拣货汇总单。') +
        '</div>';
      renderPrintHint();
      return;
    }
    const blocked = bundle.superseded === true || bundle.eligible === false;
    setBadge('tdSheetsBadge', blocked ? '已失效 · 禁止正式打印' : '已生成', blocked ? 'danger' : 'ok');
    if (banner) {
      const alerts = [];
      if (blocked) {
        alerts.push(
          '<div class="wb-alert is-error"><strong>单据已灰显锁止：</strong>' +
            esc(textOf(bundle.block_reason) || '计划已改排失效') +
            (bundle.superseded === true
              ? '<div>原生产安排已改排升级到新 Rev，请返回日常排产中心重新生成配送快照。</div>' +
                '<button class="wb-btn wb-btn-sm" type="button" data-action="nav" data-view="daily-ops">返回日常排产中心</button>'
              : '') +
            '</div>'
        );
      } else if (bundle.watermark) {
        alerts.push('<div class="wb-alert is-warn">本单据附水印：' + esc(textOf(bundle.watermark)) + '</div>');
      }
      banner.innerHTML = alerts.join('');
    }
    const pages = state.tab === 'picking' ? pickingPages(bundle) : dispatchPages(bundle);
    const lockNotice = blocked
      ? '<div class="td-print-blocked-only">【正式单据已锁止·禁止用于现场派车】' +
        esc(textOf(bundle.block_reason) || '当前方案已改排失效或未通过独立守恒校验，禁止打印正式单据。') +
        '</div>'
      : '';
    host.innerHTML = '<div class="td-sheets-body' + (blocked ? ' is-superseded' : '') + '">' + lockNotice + pages + '</div>';
    labelTableCells(host);
    renderPrintHint();
  }

  function preflightBlockInfo(report) {
    if (!report || typeof report !== 'object') return null;
    const checks = Array.isArray(report.checks) ? report.checks : [];
    const sup = checks.find(function (c) { return c && c.status === 'blocked' && c.code === 'PLAN_SUPERSEDED'; });
    if (sup) {
      return {
        superseded: true,
        reason: textOf(sup.message) || '计划已改排失效，禁止派车（PLAN_SUPERSEDED）',
        watermark: '[计划已改排失效·禁止派车]',
      };
    }
    if (report.ready === false) {
      const blk = checks.find(function (c) { return c && c.status === 'blocked'; });
      return {
        superseded: false,
        reason: (blk && textOf(blk.message)) || '技术预检未通过，禁止打印正式单据',
        watermark: '[预检未通过·禁止派车]',
      };
    }
    return null;
  }

  function isPreflightPrintBlocked(report) {
    return Boolean(preflightBlockInfo(report));
  }

  function syncSheetsWithPreflight(report) {
    if (!state.sheets) return;
    const info = preflightBlockInfo(report);
    if (!info) return;
    state.sheets = Object.assign({}, state.sheets, {
      eligible: false,
      superseded: Boolean(info.superseded || state.sheets.superseded),
      block_reason: info.reason,
      watermark: info.superseded ? info.watermark : (state.sheets.watermark || info.watermark),
    });
  }

  /* ------------------------------------------------------------------ */
  /* CSV 导出 / A4 打印 / 回跳实绩                                       */
  /* ------------------------------------------------------------------ */
  async function exportCsv(kind) {
    if (!state.solveResult || !state.solveResult.run_id) {
      WB.toast('请先完成求解再导出单据', 'warn');
      return;
    }
    const origin = normalizedShiftOrigin();
    if (origin === null) return;
    state.busy = true;
    updateControls();
    try {
      const res = await WB.post('plant/trip_sheets/export', {
        run_id: state.solveResult.run_id,
        kind: kind,
        shift_origin_hhmm: origin,
      });
      const filename = textOf(res && res.filename) || (kind === 'picking' ? '库房拣货单.csv' : '配送任务单.csv');
      WB.downloadText(filename, textOf(res && res.csv), textOf(res && res.content_type) || 'text/csv; charset=utf-8');
      if (res && res.eligible === false) {
        WB.toast('CSV 已导出：该单据为失效或未通过校验版本，含水印与失效说明，仅供核对', 'warn', 6400);
      } else {
        WB.toast('已导出' + (kind === 'picking' ? '库房拣货单' : '配送任务单') + ' CSV。若名称显示不全，请在表格软件中全选并双击列标分隔线自动调整列宽。', 'ok', 6600);
      }
    } catch (err) {
      WB.toast('导出 CSV 失败：' + describeError(err), 'error', 6200);
    } finally {
      state.busy = false;
      updateControls();
    }
  }

  async function printSheets() {
    if (!state.sheets) {
      WB.toast('当前没有可打印的单据', 'warn');
      return;
    }
    if (state.loaded) {
      const latestPf = await refreshPreflight();
      if (!latestPf && state.loaded) {
        WB.toast('无法确认当前计划最新有效性，已停止打印正式单据', 'error', 6400);
        return;
      }
    }
    const bundle = state.sheets;
    if (!bundle || bundle.superseded === true || bundle.eligible === false || isPreflightPrintBlocked(state.preflight)) {
      WB.toast('禁止打印正式单据：' + (textOf(bundle && bundle.block_reason) || '计划已改排失效'), 'error', 6400);
      return;
    }
    const pages = state.tab === 'picking' ? bundle.picking_sheets : bundle.vehicle_sheets;
    if (!Array.isArray(pages) || !pages.length) {
      WB.toast('当前标签页没有可打印的单据明细', 'warn');
      return;
    }
    const body = document.body;
    body.classList.add('td-print-mode');
    let cleaned = false;
    const cleanup = function () {
      if (cleaned) return;
      cleaned = true;
      body.classList.remove('td-print-mode');
      window.removeEventListener('afterprint', cleanup);
    };
    window.addEventListener('afterprint', cleanup);
    try {
      window.print();
    } catch (err) {
      WB.toast('调用浏览器打印失败：' + describeError(err), 'error');
      cleanup();
      return;
    }
    setTimeout(cleanup, 60000);
  }

  function goReviewPage() {
    const bundle = state.sheets;
    if (!bundle || !bundle.plan_id) {
      WB.toast('当前单据未关联生产计划编号，无法回跳实绩登记', 'warn');
      return;
    }
    WB.navigate('review-calendar', { tab: 'review', plan_id: bundle.plan_id });
  }

  /* ------------------------------------------------------------------ */
  /* 内嵌轨迹回放                                                        */
  /* ------------------------------------------------------------------ */
  function isSavedReplay() {
    return state.caseId.startsWith('saved:') && state.loaded?.saved_result?.run_id === state.solveResult?.run_id;
  }

  function replayUrl(force) {
    const params = new URLSearchParams();
    params.set('embed', '1');
    params.set('replay_only', '1');
    const runId = state.solveResult && state.solveResult.run_id;
    if (runId && !isSavedReplay()) params.set('case_id', 'run:' + runId);
    else if (state.caseId) params.set('case_id', state.caseId);
    if (force) params.set('_t', String(Date.now()));
    return '/plant-viewer?' + params.toString();
  }

  function ensureReplay(force) {
    const frame = $('tdReplayFrame');
    const hint = $('tdReplayHint');
    if (!frame || frame.parentElement.hidden) return;
    if (!force && !state.replayDirty && frame.getAttribute('src')) return;
    frame.src = replayUrl(Boolean(force));
    state.replayDirty = false;
    if (hint) {
      hint.textContent = state.solveResult
        ? '已载入 run ' + textOf(state.solveResult.run_id).slice(0, 8) + ' 的可视化轨迹与时间线回放。'
        : '已载入当前案例底图预览；求解完成后自动更新为新方案轨迹。';
    }
  }

  function renderReplay() {
    const card = $('tdReplayCard');
    const hint = $('tdReplayHint');
    if (!hint) return;
    const frame = $('tdReplayFrame');
    const runId = state.solveResult && state.solveResult.run_id;
    const showFrame = Boolean(runId || state.loaded?.map_context);
    frame.parentElement.hidden = !showFrame;
    $('tdReplayRefresh').hidden = !showFrame;
    $('tdReplayGo').hidden = showFrame;
    if (!showFrame) {
      if (frame.hasAttribute('src')) frame.removeAttribute('src');
      hint.textContent = state.loaded ? '当前案例还没有轨迹，请先完成求解。' :
        '尚未载入案例。请在控制台载入已有历史求解记录，或选择计划快照并完成求解。';
      return;
    }
    if (runId) {
      hint.textContent = '方案 ' + textOf(runId).slice(0, 8) + ' · 轨迹与时间线只读回放';
      if (card && state.replayDirty) card.open = true;
      ensureReplay(false);
    } else {
      hint.textContent = '当前案例尚未求解；点击上方「开始求解」后此处自动展开可视化轨迹回放。';
      if (card && card.open) ensureReplay(false);
    }
  }

  /* ------------------------------------------------------------------ */
  /* 生命周期                                                            */
  /* ------------------------------------------------------------------ */
  async function openInputs(p) {
    const wanted = paramCaseId(p);
    const previous = $('tdCaseSelect').value;
    const latestBefore = groupCases().delivery[0];
    state.busy = true;
    updateControls();
    try {
      await refreshCaseList(wanted || previous);
      try { await refreshMapList(); }
      catch (err) { WB.toast('底图清单读取失败：' + describeError(err), 'warn'); }
      if ($('tdPlanSource').open) await refreshPlans();
      const groups = groupCases();
      const latest = groups.delivery[0];
      const newDelivery = latest && (!latestBefore || latest.case_id !== latestBefore.case_id);
      // Deep links must never fall back to the first option in a stale select.
      const candidate = wanted || (!p.keep && newDelivery && !p.focus ? latest.case_id : '');
      if (candidate && (candidate !== state.caseId || p.reload)) {
        await loadCase(candidate);
        return;
      }
      if (state.loaded) {
        if (candidate) populateCaseSelect(candidate);
        await refreshPreflight();
        if (state.solveResult && state.solveResult.run_id && FEASIBLE_STATUSES.includes(state.solveResult.status)) await maybeLoadSheets();
      } else if (!p.keep && (latest || groups.saved[0])) {
        await loadCase((latest || groups.saved[0]).case_id);
      }
    } catch (error) {
      clearCase();
      state.error = { title: '读取案例清单失败', message: describeError(error) };
    } finally {
      state.busy = false;
      renderAll();
    }
  }

  async function onShow(params) {
    const p = params || {};
    if (p.tab === 'picking' || p.tab === 'dispatch') state.tab = p.tab;
    if (state.opening) await state.opening;
    if (state.solving || state.busy) {
      if (state.solving && !state.timerId) startTimers();
      if (paramCaseId(p) && paramCaseId(p) !== state.caseId) WB.toast('当前任务结束后再载入其他快照。', 'warn');
      renderAll();
      return;
    }
    state.opening = openInputs(p);
    try { await state.opening; }
    finally { state.opening = null; }
  }

  function onHide() {
    stopTimers();
  }

  WB.registerView('transport-dispatch', {
    title: '运输求解与配送单',
    mount: mount,
    onShow: onShow,
    onRefresh: async function () {
      if (state.solving || state.busy) {
        WB.toast('当前操作完成后再刷新，以保留求解进度。', 'info');
        return false;
      }
      await onShow({ keep: true });
    },
    onHide: onHide,
  });
})();
