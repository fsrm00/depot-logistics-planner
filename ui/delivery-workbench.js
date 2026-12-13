(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);

  const state = {
    token: '',
    loaded: null,          // /api/delivery/load payload
    mapping: null,         // in-memory mapping copy (never written back to the baseline file)
    caseId: '',
    dayIndex: null,        // day *block* index, as used by /filter-day
    filtered: null,        // /filter-day payload
    checked: new Set(),    // "plan_sheet|row" of exact-name candidates the user confirmed
    params: null,          // applied transport parameters
    mapBinding: null,      // verified map pathfinding binding from /api/delivery/map-route
    candidateDeliveries: {}, // process_name or event_id -> { delivery_id, delivery_name }
    zoneDeliveries: {},    // region_title -> { delivery_id, delivery_name }
    fleetSpecs: [],        // editable fleet rows from depot_field_preset
    defaultMapPath: '',
    defaultRoutingMode: 'planned_roads',
    zoneDropoffRules: null,
    depotPreset: null,
    resolutions: { bom_unscheduled: {}, plan_unmapped: {} },
    pendingAlertAutoPopup: false,
    preprocessed: null,    // /api/delivery/preprocess or auto-preprocess payload
    uploadedPreprocessedJson: null,
    uploadedPreprocessedName: '',
    snapshot: null,        // build-snapshot payload
    tab: 'exact',
  };

  const SOURCE_LABEL = {
    real: '真实 06 车计划 + BOM（只读）',
    builtin_demo: '内置演示样例',
    custom: '自定义新计划 + BOM',
    preprocessed_json: '标准中间 JSON',
  };

  // ------------------------------------------------------------------ //
  // HTTP
  // ------------------------------------------------------------------ //
  async function apiGet(url) {
    const res = await fetch(url, { cache: 'no-store' });
    const data = await res.json();
    if (!res.ok) throw new Error(data.issue?.message || data.error || `HTTP ${res.status}`);
    if (data.token) state.token = data.token;
    return data;
  }

  async function apiPost(url, payload) {
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Editor-Token': state.token },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.issue?.message || data.error || `HTTP ${res.status}`);
    return data;
  }

  // ------------------------------------------------------------------ //
  // small render helpers
  // ------------------------------------------------------------------ //
  function setBadge(text, tone = 'idle') {
    const el = $('globalBadge');
    el.textContent = text;
    el.className = `badge badge-${tone}`;
  }

  function setStatus(text, tone = '') {
    const el = $('statusBanner');
    el.textContent = text;
    el.className = 'status-banner' + (tone ? ` ${tone}` : '');
  }

  function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function isNum(value) {
    return typeof value === 'number' && Number.isFinite(value);
  }

  function emptyBox(text) {
    return `<p class="empty">${esc(text)}</p>`;
  }

  function sourceMode() {
    return document.querySelector('input[name="sourceMode"]:checked')?.value || 'builtin_demo';
  }

  function dayLabel(block) {
    const label = block.label_raw || `块 ${block.index}`;
    return `${label} · 块 ${block.index}${block.date_iso ? ' · ' + block.date_iso : ''}`;
  }

  // ------------------------------------------------------------------ //
  // step 1: presets + load + drafts
  // ------------------------------------------------------------------ //
  async function loadPresets() {
    try {
      const data = await apiGet('/api/delivery/presets');
      const defs = data.defaults;
      const real = defs.real_sources;
      $('planPath').placeholder = real.plan.path || '未探测到 01车计划.xlsx';
      $('bomPath').placeholder = real.bom.path || '未探测到 BOM 清单.xlsx';
      $('mappingPath').placeholder = real.mapping.path || '未探测到基准 mapping.json';
      if (defs.draft_name) $('draftName').value = defs.draft_name;

      const realReady = Boolean(real.plan.exists && real.bom.exists);
      $('sourceModeReal').disabled = !realReady;
      // Only pick a default while the user has not touched the radios: a slow
      // presets response must never overwrite a deliberate choice.
      if (!state.sourceTouched) {
        if (realReady) {
          $('sourceModeReal').checked = true;
        } else {
          $('sourceModeDemo').checked = true;
        }
      }
      syncSourceModeUi();
      state.presetsReady = true;
      $('sourceHint').textContent = realReady
        ? '已探测到真实 06 车计划与 BOM（只读）；也可切换自定义新计划、标准中间 JSON 或内置演示样例。'
        : '未探测到默认真实来源，请切到「自定义新计划 + BOM」「标准中间 JSON」或「内置演示样例」。';

      state.syntheticDefaults = defs.synthetic_overlay;
      state.defaultMapPath = defs.default_map_path || '';
      state.defaultRoutingMode = defs.default_routing_mode || 'planned_roads';
      state.zoneDropoffRules = defs.zone_dropoff_rules || null;
      state.depotPreset = defs.depot_field_preset || null;
      if (Array.isArray(defs.depot_field_preset?.fleet_specs)) {
        state.fleetSpecs = JSON.parse(JSON.stringify(defs.depot_field_preset.fleet_specs));
      }
      if ($('mapRoutingMode')) {
        $('mapRoutingMode').value = state.defaultRoutingMode;
      }
      renderFleetGrid();
      fillMapProjects(data.map_projects || []);
      if (state.defaultMapPath) {
        selectMapProjectByPath(state.defaultMapPath);
      }
      fillDrafts(data.drafts || []);
      const urlDraft = new URLSearchParams(window.location.search).get('draft');
      const drafts = data.drafts || [];
      if (urlDraft && drafts.some((d) => d.draft_name === urlDraft)) {
        $('draftSelect').value = urlDraft;
        await restoreDraft();
        return;
      }
      const lastDraft = sessionStorage.getItem('delivery_last_draft_name') || '';
      if (lastDraft && drafts.some((d) => d.draft_name === lastDraft) && !$('draftSelect').value) {
        $('draftSelect').value = lastDraft;
      }
      setStatus('本机预设已就绪。第一步：选择数据源后点「载入数据」，或恢复已保存草稿。');
      if (urlDraft && !drafts.some((d) => d.draft_name === urlDraft)) {
        $('draftSelect').value = '';
        setStatus(`未找到链接指定的草稿「${urlDraft}」；可能已删除。请回到「基础信息导入」的最近工作重新选择。`, 'err');
        $('draftHint').textContent = '链接中的草稿不存在；未自动恢复其他草稿，原始文件未改动。';
      }
      updateGates();
    } catch (err) {
      setStatus(`读取本机预设失败：${err.message}`, 'err');
      setBadge('预设读取失败', 'err');
    }
  }

  function renderMapProjectOptions(preferredPath = '') {
    const select = $('mapProjectSelect');
    const all = state.allMapProjects || [];
    const currentPath = preferredPath || state.mapProjects?.[Number(select.value)]?.path || '';
    const workspace = all.filter((item) => item.category !== 'archive');
    const archive = all.filter((item) => item.category === 'archive');

    const toggle = $('showArchiveMaps');
    const labelEl = $('showArchiveMapsLabel');
    if (labelEl) {
      labelEl.textContent = archive.length
        ? `显示历史验收/测试图 (${archive.length})`
        : '显示历史验收/测试图';
    }
    if (toggle) {
      toggle.disabled = archive.length === 0;
      if (currentPath && archive.some((item) => item.path === currentPath)) {
        toggle.checked = true;
      }
    }

    const showArchive = Boolean(toggle?.checked) || workspace.length === 0;
    const visible = showArchive ? workspace.concat(archive) : workspace;
    state.mapProjects = visible;

    if (!all.length) {
      select.innerHTML = '<option value="">未发现可参考的地图项目（可手工填写）</option>';
      fillMapNames();
      return;
    }

    const parts = ['<option value="">不参考（手工填写）</option>'];
    if (workspace.length) {
      const wsOpts = workspace.map((item, idx) =>
        `<option value="${idx}">${esc(item.name)} · ${esc(item.path)}</option>`).join('');
      parts.push(`<optgroup label="常用工作地图 (${workspace.length})">${wsOpts}</optgroup>`);
    }
    if (showArchive && archive.length) {
      const offset = workspace.length;
      const arOpts = archive.map((item, idx) =>
        `<option value="${offset + idx}">${esc(item.name)} · ${esc(item.path)}</option>`).join('');
      parts.push(`<optgroup label="历史验收 / 测试图 (${archive.length})">${arOpts}</optgroup>`);
    }
    select.innerHTML = parts.join('');

    if (currentPath) {
      const idx = visible.findIndex((item) => item.path === currentPath);
      if (idx >= 0) select.value = String(idx);
    }
    fillMapNames();
  }

  function selectMapProjectByPath(mapPath) {
    if (!mapPath || !(state.allMapProjects || []).length) return false;
    const exists = state.allMapProjects.some((item) => item.path === mapPath);
    if (!exists) return false;
    renderMapProjectOptions(mapPath);
    return true;
  }

  function fillMapProjects(projects) {
    state.allMapProjects = Array.isArray(projects) ? projects : [];
    renderMapProjectOptions();
  }

  async function refreshMapProjects() {
    try {
      const data = await apiGet('/api/delivery/presets');
      if (data.token) state.token = data.token;
      fillMapProjects(data.map_projects || []);
      const total = (data.map_projects || []).length;
      const wsCount = (data.map_projects || []).filter((item) => item.category !== 'archive').length;
      setStatus(`地图参考列表已刷新（常用工作地图 ${wsCount} 个，历史验收/测试图 ${total - wsCount} 个）。`);
    } catch (err) {
      setStatus(`刷新地图列表失败：${err.message}`, 'err');
    }
  }

  function fillDrafts(drafts) {
    const select = $('draftSelect');
    if (!drafts.length) {
      select.innerHTML = '<option value="">（暂无草稿）</option>';
      $('draftHint').textContent = '前置条件：先在下方「保存处理进度」保存一次草稿，才可恢复。';
      updateGates();
      return;
    }
    select.innerHTML = ['<option value="">请选择草稿…</option>']
      .concat(drafts.map((item) => {
        const when = item.saved_at ? String(item.saved_at).replace('T', ' ').slice(0, 19) : '时间未知';
        const mode = item.source_mode ? SOURCE_LABEL[item.source_mode] || item.source_mode : '模式未知';
        return `<option value="${esc(item.draft_name)}">${esc(item.draft_name)} · ${esc(mode)} · ${esc(when)}</option>`;
      }))
      .join('');
    $('draftHint').textContent = `已找到 ${drafts.length} 份草稿；恢复会用草稿里的内存映射与参数重跑，不改动原始文件。`;
    updateGates();
  }

  async function refreshDrafts() {
    try {
      const data = await apiGet('/api/delivery/presets');
      if (data.token) state.token = data.token;
      fillDrafts(data.drafts || []);
      setStatus('草稿列表已刷新。');
    } catch (err) {
      setStatus(`刷新草稿失败：${err.message}`, 'err');
    }
  }

  function syncSourceModeUi() {
    const mode = sourceMode();
    if ($('jsonSourceBox')) {
      $('jsonSourceBox').hidden = mode !== 'preprocessed_json';
    }
    if ($('excelPathsDetails') && mode === 'custom') {
      $('excelPathsDetails').open = true;
    }
    if ($('autoPreprocessOnLoad')) {
      $('autoPreprocessOnLoad').checked = (mode === 'real' || mode === 'custom');
    }
  }

  function renderTrainBomIndex(pre) {
    const bar = $('trainBomProfileBar');
    const grid = $('trainBomIndexGrid');
    const sumEl = $('trainBomIndexSummary');
    if (!bar || !grid) return;
    if (!pre || !pre.train_bom_profile) {
      bar.hidden = true;
      bar.innerHTML = '';
      grid.innerHTML = emptyBox('载入计划或预处理后展示完整 1–50 车对照索引。');
      return;
    }
    const prof = pre.train_bom_profile;
    const warn = prof.warning ? ` <span class="tag tag-warn">⚠ ${esc(prof.warning)}</span>` : '';
    bar.hidden = false;
    bar.className = 'train-bom-bar' + (prof.warning ? ' warn' : '');
    bar.innerHTML = `<span><b>当前识别车号：</b>${esc(prof.train_label || '未知')}</span>`
      + `<span><b>规则索引：</b>${esc(prof.expected_profile || '按普通标回退')}</span>`
      + `<span><b>当前 BOM 表：</b><code>${esc(pre.bom_sheet || '')}</code></span>${warn}`;

    const rows = Array.isArray(pre.train_bom_index) ? pre.train_bom_index : [];
    if (sumEl) {
      sumEl.textContent = `1–50 车 ↔ BOM 标段/轮缘润滑自动索引表（当前：${prof.train_label || '—'} → ${prof.selected_bom_sheet || '—'}）`;
    }
    grid.innerHTML = rows.map((r) => {
      const cls = [
        'train-idx-cell',
        r.train_no === prof.train_no ? 'active' : '',
        r.is_flange ? 'flange' : '',
      ].filter(Boolean).join(' ');
      return `<div class="${cls}"><span>${esc(r.train_label)}</span><span>${esc(r.lot)}·${esc(r.lubrication)}</span></div>`;
    }).join('');
  }

  function syncBomSheetOptions(pre) {
    const select = $('bomSheetSelect');
    if (!select || !pre) return;
    const sheets = Array.isArray(pre.available_bom_sheets) ? pre.available_bom_sheets : [];
    const current = pre.bom_sheet || select.value || '';
    const opts = ['<option value="">自动按车号索引匹配</option>']
      .concat(sheets.map((name) => `<option value="${esc(name)}"${name === current ? ' selected' : ''}>${esc(name)}</option>`));
    select.innerHTML = opts.join('');
    if (current && sheets.includes(current)) {
      select.value = current;
    }
  }

  function applyPreprocessSummary(pre) {
    state.preprocessed = pre || null;
    if (!pre) {
      $('preprocessSummary').hidden = true;
      $('preprocessSummary').textContent = '';
      renderTrainBomIndex(null);
      return;
    }
    syncBomSheetOptions(pre);
    renderTrainBomIndex(pre);
    if (pre.reconciliation_resolutions && typeof pre.reconciliation_resolutions === 'object') {
      state.resolutions = {
        bom_unscheduled: { ...(pre.reconciliation_resolutions.bom_unscheduled || {}) },
        plan_unmapped: { ...(pre.reconciliation_resolutions.plan_unmapped || {}) },
      };
    }
    const sum = pre.summary || {};
    const flags = sum.bom_remark_flags || {};
    const flagText = Object.entries(flags).map(([k, v]) => `${k}×${v}`).join(' · ') || '无';
    $('preprocessSummary').hidden = false;
    $('preprocessSummary').textContent = `模板预处理完成（规则 v${pre.rules_version} · BOM表 ${pre.bom_sheet}）：`
      + `正向发料匹配 ${sum.material_delivery_mapped || 0} 条 · 拆卸 ${sum.disassembly || 0} 条 · `
      + `检查/清洁/调试 ${sum.cleaning_inspection || 0} 条 · 转场 ${sum.transfer_milestone || 0} 条 · `
      + `BOM 备注审计 ${sum.bom_remark_total || 0} 条（${flagText}）。`;
  }

  function readSourceRequest() {
    const mode = sourceMode();
    const request = { source_mode: mode };
    const plan = $('planPath').value.trim();
    const bom = $('bomPath').value.trim();
    const mapping = $('mappingPath').value.trim();
    const bomSheet = $('bomSheetSelect')?.value.trim() || '';
    const autoPre = Boolean($('autoPreprocessOnLoad')?.checked);
    if (plan) request.plan_path = plan;
    if (bom) request.bom_path = bom;
    if (mapping) request.mapping_path = mapping;
    if (bomSheet) request.bom_sheet = bomSheet;
    if (mode === 'preprocessed_json') {
      if (state.uploadedPreprocessedJson) {
        request.preprocessed_payload = state.uploadedPreprocessedJson;
      } else if ($('preprocessedPath')?.value.trim()) {
        request.preprocessed_path = $('preprocessedPath').value.trim();
      }
    } else {
      request.auto_preprocess = autoPre;
    }
    return request;
  }

  function resetLoadedState() {
    state.loaded = null;
    state.mapping = null;
    state.caseId = '';
    state.dayIndex = null;
    state.filtered = null;
    state.checked.clear();
    state.params = null;
    state.preprocessed = null;
    state.snapshot = null;
    state.resolutions = { bom_unscheduled: {}, plan_unmapped: {} };
    renderAll();
  }

  async function loadData() {
    $('loadBtn').disabled = true;
    applyPreprocessSummary(null);
    state.resolutions = { bom_unscheduled: {}, plan_unmapped: {} };
    setStatus('正在只读解析数据源并按需运行固定模板中间处理（不修改任何原始文件）…');
    try {
      const payload = await apiPost('/api/delivery/load', readSourceRequest());
      if (payload.preprocess) {
        applyPreprocessSummary(payload.preprocess);
        state.pendingAlertAutoPopup = true;
      } else {
        state.pendingAlertAutoPopup = false;
      }
      applyLoaded(payload, null);
      setBadge(`已载入 · ${SOURCE_LABEL[payload.source_mode] || payload.source_mode}`, 'ok');
      const preMsg = payload.preprocess
        ? `已同步完成中间处理（正向发料 ${payload.preprocess.summary?.material_delivery_mapped || 0} 条、`
          + `小时事件 ${payload.preprocess.summary?.total_hourly_events || 0} 个），第 2 步日历/核对/小时视图已就绪。`
        : '下一步：在第 2 步选单日与勾选映射。';
      setStatus(`已载入 ${SOURCE_LABEL[payload.source_mode] || payload.source_mode}：`
        + `${payload.parsed_summary.plan.sheets.reduce((n, s) => n + s.day_block_count, 0)} 个日块、`
        + `${payload.parsed_summary.bom.sheets.reduce((n, s) => n + s.node_count, 0)} 个 BOM 节点、`
        + `${payload.parsed_summary.mapping.instance_count} 条映射。${preMsg}`, 'ok');
    } catch (err) {
      setStatus(`载入失败：${err.message}`, 'err');
      setBadge('载入失败', 'err');
    } finally {
      $('loadBtn').disabled = false;
      updateGates();
    }
  }

  function pickPreferredCaseId(cases, payload) {
    if (!cases.length) return '';
    if (payload.draft_filter?.case_id && cases.some((c) => c.case_id === payload.draft_filter.case_id)) {
      return payload.draft_filter.case_id;
    }
    const cleanCase = cases.find((c) => !c.gap_codes?.day_date_formula_broken && (c.summary?.day_block_count || 0) >= 30);
    if (cleanCase) return cleanCase.case_id;
    const second = cases.find((c) => c.case_id === '06car-2');
    if (second) return second.case_id;
    return cases[0].case_id;
  }

  function applyLoaded(payload, draftState) {
    state.loaded = payload;
    state.mapping = JSON.parse(JSON.stringify(payload.mapping));
    state.checked.clear();
    state.snapshot = null;
    state.params = null;

    const cases = payload.cases || [];
    $('caseSelect').innerHTML = cases.length
      ? cases.map((item) => `<option value="${esc(item.case_id)}">${esc(item.plan_sheet)} · ${esc(item.case_id)}</option>`).join('')
      : '<option value="">（无案例）</option>';

    const restored = draftState?.state || {};
    const preferredCase = restored.case_id && cases.some((c) => c.case_id === restored.case_id)
      ? restored.case_id
      : pickPreferredCaseId(cases, payload);
    state.caseId = preferredCase;
    $('caseSelect').value = preferredCase;

    if (payload.preprocess) {
      if ($('useHourlyEventsCheck')) $('useHourlyEventsCheck').checked = true;
      if ($('useHourlyWindows')) $('useHourlyWindows').checked = true;
    }

    // A restored draft may already carry saved parameters; fill the fields so the
    // user can re-apply them, but keep the step-4 gate closed until then.
    if (draftState) {
      $('draftName').value = draftState.draft_name || $('draftName').value;
      restoreTypedParams(restored.overlay_params);
    }

    renderPilotChips();
    const wanted = Array.isArray(restored.days) && restored.days.length ? restored.days[0] : null;
    const dayOptions = currentCase()?.day_blocks || [];
    const matchedPilot = (payload.recommended_days || []).find((r) => !r.case_id || r.case_id === preferredCase);
    const fallback = matchedPilot?.day_index ?? dayOptions[0]?.index ?? null;
    state.dayIndex = (wanted && dayOptions.some((b) => b.index === wanted)) ? wanted : fallback;

    $('loadNotes').textContent = (payload.notes || []).join('\n');
    renderAll();
    if (state.caseId && state.dayIndex) refreshDay();
  }

  async function restoreDraft() {
    const name = $('draftSelect').value;
    if (!name) return;
    $('restoreDraftBtn').disabled = true;
    setStatus(`正在恢复草稿「${name}」…`);
    try {
      const payload = await apiPost('/api/delivery/load', { draft_name: name });
      sessionStorage.setItem('delivery_last_draft_name', name);
      applyPreprocessSummary(payload.preprocess || null);
      applyLoaded(payload, payload.draft_state);
      setBadge(`已恢复草稿 · ${name}`, 'ok');
      setStatus(`已恢复草稿「${name}」（保存于 ${payload.draft_state?.saved_at || '未知时间'}）。`
        + '内存映射与参数来自草稿，原始文件未改动。下一步：确认单日与映射后生成快照。', 'ok');
    } catch (err) {
      setStatus(`恢复草稿失败：${err.message}`, 'err');
      setBadge('恢复失败', 'err');
    } finally {
      updateGates();
    }
  }

  // ------------------------------------------------------------------ //
  // step 2: case / day / mapping tabs
  // ------------------------------------------------------------------ //
  function currentCase() {
    return (state.loaded?.cases || []).find((item) => item.case_id === state.caseId) || null;
  }

  function currentDayBlock() {
    return (currentCase()?.day_blocks || []).find((block) => block.index === state.dayIndex) || null;
  }

  function renderPilotChips() {
    const wrap = $('pilotChips');
    const pilots = state.loaded?.recommended_days || [];
    if (!pilots.length) {
      wrap.innerHTML = '';
      return;
    }
    wrap.innerHTML = pilots.map((item) => {
      const tone = item.date_anomaly ? 'tag-warn' : 'tag-ok';
      return `<button type="button" class="chip" data-day="${item.day_index}" data-case="${esc(item.case_id || '')}" `
        + `title="试点评分 ${item.pilot_score}：已映射 ${item.already_mapped_count}、精确 ${item.exact_candidate_count}、模糊 ${item.fuzzy_candidate_count}">`
        + `推荐 ${item.rank ?? ''} · ${esc(item.day_label)}（块 ${item.day_index}） · `
        + `<span class="tag ${tone}">${item.date_iso || '日期缺失'}</span></button>`;
    }).join('');
    wrap.querySelectorAll('.chip').forEach((button) => {
      button.addEventListener('click', () => {
        const caseId = button.dataset.case;
        if (caseId && (state.loaded?.cases || []).some((c) => c.case_id === caseId)) {
          state.caseId = caseId;
          $('caseSelect').value = caseId;
        }
        state.dayIndex = Number(button.dataset.day);
        renderPilotChips();
        renderAll();
        refreshDay();
      });
    });
    wrap.querySelectorAll('.chip').forEach((button) => {
      const active = Number(button.dataset.day) === state.dayIndex
        && (!button.dataset.case || button.dataset.case === state.caseId);
      button.classList.toggle('active', active);
    });
  }

  function renderDayOptions() {
    const select = $('daySelect');
    const blocks = currentCase()?.day_blocks || [];
    if (!blocks.length) {
      select.innerHTML = '<option value="">（请先载入数据源）</option>';
      select.disabled = true;
      return;
    }
    select.innerHTML = blocks.map((block) =>
      `<option value="${block.index}">${esc(dayLabel(block))}</option>`).join('');
    if (state.dayIndex && blocks.some((b) => b.index === state.dayIndex)) {
      select.value = String(state.dayIndex);
    } else {
      state.dayIndex = blocks[0].index;
      select.value = String(state.dayIndex);
    }
    select.disabled = false;
  }

  function renderFullCalendar() {
    const grid = $('fullCalendarGrid');
    const summaryEl = $('fullCalendarSummary');
    if (!grid || !summaryEl) return;
    const preCal = state.filtered?.day_preprocess?.calendar_days;
    const rawBlocks = currentCase()?.day_blocks || [];
    const daysList = (Array.isArray(preCal) && preCal.length) ? preCal : rawBlocks.map((b) => ({
      day_index: b.index,
      label_raw: b.label_raw,
      date_iso: b.date_iso,
      date_kind: b.date_kind,
      width: b.width,
      active_process_count: null,
      hourly_event_count: null,
      material_event_count: null,
    }));
    if (!daysList.length) {
      summaryEl.textContent = '展开全部日块总计划（载入后显示全部 50 天日块）';
      grid.innerHTML = emptyBox('尚未载入数据源。');
      return;
    }
    const matDays = daysList.filter((d) => (d.material_event_count || 0) > 0).length;
    summaryEl.textContent = preCal
      ? `展开全部日块总计划（共 ${daysList.length} 个日块 · 含物料配送日 ${matDays} 天 · 点击任意日块切换）`
      : `展开全部日块总计划（共 ${daysList.length} 个日块 · 点击任意日块切换）`;
    grid.innerHTML = daysList.map((d) => {
      const idx = d.day_index ?? d.index;
      const active = idx === state.dayIndex ? ' active' : '';
      const dateStr = d.date_iso || (d.date_kind === 'formula_cache_broken' ? '缓存损坏' : '无日期');
      const statStr = d.material_event_count !== null && d.material_event_count !== undefined
        ? `料 ${d.material_event_count} / 事 ${d.hourly_event_count}`
        : `槽宽 ${d.width || 8}h`;
      return `<button type="button" class="cal-day-btn${active}" data-cal-day="${idx}">`
        + `<b>${esc(d.label_raw || ('第' + idx + '天'))} (块${idx})</b>`
        + `<small>${esc(dateStr)}</small>`
        + `<small>${esc(statStr)}</small></button>`;
    }).join('');
    grid.querySelectorAll('button[data-cal-day]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.dayIndex = Number(btn.dataset.calDay);
        state.checked.clear();
        state.snapshot = null;
        renderPilotChips();
        refreshDay();
      });
    });
  }

  function renderTabs() {
    const enabled = Boolean(state.filtered);
    for (const id of ['tabExact', 'tabMapped', 'tabFuzzy', 'tabDay', 'tabReconcile', 'tabHourly', 'tabRemarks']) {
      $(id).disabled = !enabled;
    }
    const map = {
      exact: 'exactPanel',
      mapped: 'mappedPanel',
      fuzzy: 'fuzzyPanel',
      day: 'dayPanel',
      reconcile: 'reconcilePanel',
      hourly: 'hourlyPanel',
      remarks: 'remarksPanel',
    };
    for (const [key, panelId] of Object.entries(map)) {
      $(panelId).hidden = state.tab !== key;
    }
    for (const [key, id] of Object.entries({
      exact: 'tabExact',
      mapped: 'tabMapped',
      fuzzy: 'tabFuzzy',
      day: 'tabDay',
      reconcile: 'tabReconcile',
      hourly: 'tabHourly',
      remarks: 'tabRemarks',
    })) {
      const active = state.tab === key;
      $(id).classList.toggle('active', active);
      $(id).setAttribute('aria-selected', active ? 'true' : 'false');
    }
  }

  function candidateKey(planSheet, row) {
    return `${planSheet}|${row}`;
  }

  function renderExact() {
    const box = $('exactList');
    if (!state.filtered) {
      box.innerHTML = emptyBox('尚未载入数据源。');
      return;
    }
    const entries = state.filtered.day_mapping_assist?.exact_name_candidates || [];
    if (!entries.length) {
      box.innerHTML = emptyBox('当天没有精确同名候选；可查看「模糊候选」获取人工复核线索。');
      return;
    }
    box.innerHTML = entries.map((entry) => {
      const key = candidateKey(entry.plan_sheet, entry.row);
      const checked = state.checked.has(key);
      const candidates = (entry.candidates || []).map((candidate) => {
        const branch = candidate.l2_code ? `分支 ${candidate.l2_code}` : '分支未知';
        return `<div class="item-meta">目标节点：${esc(candidate.bom_sheet)} · ${esc(branch)} · `
          + `编码 ${esc(candidate.code)} · 名称 ${esc(candidate.name)} · ${esc(branch)} `
          + `· 物料行 ${candidate.material_line_count} · 单位 ${esc(Object.keys(candidate.unit_distribution || {}).join('/'))}</div>`;
      }).join('');
      const ambiguous = entry.ambiguous
        ? '<span class="tag tag-warn">同名多分支，需人工定分支</span>' : '<span class="tag tag-ok">唯一同名</span>';
      return `<div class="item">
        <div class="item-head">
          <label><input type="checkbox" data-key="${esc(key)}" data-sheet="${esc(entry.plan_sheet)}" data-row="${entry.row}" data-name="${esc(entry.process_name)}" ${checked ? 'checked' : ''}>
            <span>${esc(entry.process_name)} <span class="tag">行 ${entry.row}</span></span></label>
          ${ambiguous}
        </div>
        <div class="item-meta">工位：${esc(entry.workstation || '—')} · 区域：${esc(entry.region_title || '—')} · `
          + `车位：${esc((entry.cars || []).join(','))} · 覆盖日块：${esc((entry.day_indices || []).join(','))}</div>
        ${candidates}
      </div>`;
    }).join('');
    box.querySelectorAll('input[type=checkbox]').forEach((input) => {
      input.addEventListener('change', () => {
        if (input.checked) state.checked.add(input.dataset.key);
        else state.checked.delete(input.dataset.key);
        updateGates();
      });
    });
  }

  function tierTagHtml(tierKey, transportTemplate) {
    if (!tierKey) return '';
    const cls = tierKey === 'A_heavy_major' ? 'tag-tier-a' : (tierKey === 'B_medium_component' ? 'tag-tier-b' : 'tag-tier-c');
    const label = transportTemplate?.label || tierKey;
    return ` <span class="tag ${cls}">${esc(label)}</span>`;
  }

  function remarkBadgesHtml(highlights) {
    if (!Array.isArray(highlights) || !highlights.length) return '';
    const important = highlights.filter((h) => h.level === 'danger' || h.level === 'warn' || h.level === 'info');
    if (!important.length) return '';
    return important.slice(0, 3).map((h) => {
      const lvl = h.level || 'info';
      const labels = (h.labels || []).join('/');
      return `<div class="remark-hl remark-hl-${esc(lvl)}"><b>[${esc(labels)}]</b> `
        + `${esc(h.name || '')}（行 ${h.row}，数量 ${h.qty ?? '—'}${h.unit ? ' ' + esc(h.unit) : ''}）：${esc(h.remark || '数量为0')}</div>`;
    }).join('') + (important.length > 3 ? `<div class="item-meta">…另有 ${important.length - 3} 条高亮备注，见「BOM 备注高亮」标签页</div>` : '');
  }

  function renderMapped() {
    const box = $('mappedList');
    const entries = state.filtered?.day_mapping_assist?.already_mapped || [];
    if (!entries.length) {
      box.innerHTML = emptyBox('当天没有已映射工序。');
      return;
    }
    const pmap = state.filtered?.day_preprocess?.processes_by_row || {};
    box.innerHTML = entries.map((entry) => {
      const pinfo = pmap[String(entry.row)];
      const tierHtml = pinfo ? tierTagHtml(pinfo.tier_key, pinfo.transport_template) : '';
      const hlHtml = pinfo ? remarkBadgesHtml(pinfo.remark_highlights) : '';
      return `<div class="item">
      <div class="item-head"><label><span>${esc(entry.process_name)} <span class="tag tag-ok">已映射 · 行 ${entry.row}</span>${tierHtml}</span></label></div>
      <div class="item-meta">工位：${esc(entry.workstation || '—')} · 区域：${esc(entry.region_title || '—')} · 车位：${esc((entry.cars || []).join(','))}</div>
      ${(entry.mapping_targets || []).map((target) => `<div class="item-meta">目标：${esc(target.bom_sheet)} · `
        + `${esc(target.l2_code)} · ${esc(target.target_code)}</div>`).join('')}
      ${hlHtml}
    </div>`;
    }).join('');
  }

  function renderFuzzy() {
    const box = $('fuzzyList');
    const entries = state.filtered?.day_mapping_assist?.fuzzy_candidates || [];
    if (!entries.length) {
      box.innerHTML = emptyBox('当天没有模糊候选。');
      return;
    }
    box.innerHTML = entries.map((entry) => `<div class="item">
      <div class="item-head"><label><span>${esc(entry.process_name)} <span class="tag tag-warn">仅参考 · 行 ${entry.row}</span></span></label></div>
      <div class="item-meta">工位：${esc(entry.workstation || '—')} · 区域：${esc(entry.region_title || '—')}</div>
      ${(entry.candidates || []).map((candidate) => `<div class="item-meta">相似度 ${esc(candidate.similarity)} · `
        + `${esc(candidate.name)} · 编码 ${esc(candidate.code)} · 物料行 ${candidate.material_line_count}</div>`).join('')}
    </div>`).join('');
  }

  function renderDayList() {
    const box = $('dayList');
    if (!state.filtered) {
      box.innerHTML = emptyBox('载入并选择单日后显示当天工序。');
      return;
    }
    const records = state.filtered.case?.day_records || [];
    if (!records.length) {
      box.innerHTML = emptyBox('当天没有工序记录（该日块可能无排程）。');
      return;
    }
    const gapCodes = state.filtered.gap_codes || {};
    const pmap = state.filtered?.day_preprocess?.processes_by_row || {};
    box.innerHTML = records.map((record) => {
      const pinfo = pmap[String(record.row)];
      const tierHtml = pinfo ? tierTagHtml(pinfo.tier_key, pinfo.transport_template) : '';
      const catHtml = pinfo && !record.mapped ? ` <span class="tag">${esc(pinfo.category_label || pinfo.category)}</span>` : '';
      const hlHtml = pinfo ? remarkBadgesHtml(pinfo.remark_highlights) : '';
      return `<div class="item">
      <div class="item-head"><label><span>${esc(record.process_name)} <span class="tag">行 ${record.row}</span>${tierHtml}${catHtml}</span></label>
        ${record.mapped ? '<span class="tag tag-ok">已映射</span>' : '<span class="tag tag-warn">未映射</span>'}</div>
      <div class="item-meta">工位：${esc(record.workstation || '—')} · 区域：${esc(record.region_title || '—')} · `
        + `车位：${esc((record.cars || []).join(','))} · 日块：${esc((record.days || []).map((d) => d.day_index).join(','))}</div>
      ${hlHtml}
    </div>`;
    }).join('')
      + `<div class="item-meta">当天缺项统计：${esc(Object.entries(gapCodes).map(([k, v]) => `${k}×${v}`).join(' · ') || '无')}</div>`;
  }

  function renderRemarks() {
    const box = $('remarksList');
    const dp = state.filtered?.day_preprocess;
    const pre = state.preprocessed;
    if (!dp && !pre) {
      box.innerHTML = emptyBox('请先点击「一键模板预处理并应用」，查看当前单日及全表 BOM 备注高亮。');
      return;
    }
    const dayItems = dp?.day_remarks || [];
    const allItems = pre?.bom_remark_audit || [];
    const sourceItems = dayItems.length ? dayItems : allItems;
    const scopeLabel = dayItems.length
      ? `当前单日关联 BOM 备注（共 ${dayItems.length} 条，所有原行均已保留）`
      : `全表 BOM 备注审计（共 ${allItems.length} 条，所有原行均已保留）`;
    if (!sourceItems.length) {
      box.innerHTML = emptyBox('当前 BOM 未检测到非空备注或数量为 0 的行。');
      return;
    }
    const rank = { danger: 3, warn: 2, info: 1, note: 0 };
    const sorted = [...sourceItems].sort((a, b) => (rank[b.level || b.highlight_level] || 0) - (rank[a.level || a.highlight_level] || 0));
    const shown = sorted.slice(0, 80);
    box.innerHTML = `<div class="item-meta"><b>${esc(scopeLabel)}</b>${sorted.length > shown.length ? ` · 仅展示前 ${shown.length} 条高优先级记录` : ''}</div>`
      + shown.map((item) => {
        const lvl = item.level || item.highlight_level || 'note';
        const tagCls = lvl === 'danger' ? 'tag-danger' : (lvl === 'warn' ? 'tag-warn' : (lvl === 'info' ? 'tag-info' : ''));
        const labels = (item.labels || []).join(' / ') || '备注';
        const procPrefix = item.process_name ? `工序：${esc(item.process_name)}（行 ${item.process_row}） · ` : '';
        return `<div class="remark-hl remark-hl-${esc(lvl)}">
          <div><span class="tag ${tagCls}">${esc(labels)}</span> <b>${esc(item.name || '')}</b> `
          + `<code>${esc(item.code || '')}</code> · BOM 行 ${item.row} · 数量 ${item.qty ?? '—'}${item.unit ? ' ' + esc(item.unit) : ''}</div>
          <div>${procPrefix}备注：${esc(item.remark || '（无文字备注，数量为0）')}</div>
        </div>`;
      }).join('');
  }

  function renderReconcile() {
    const box = $('reconcileList');
    const rec = state.filtered?.day_preprocess?.reconciliation_summary;
    if (!rec) {
      box.innerHTML = emptyBox('请先点击「一键模板预处理并应用」查看计划-BOM 双向核对报告。');
      return;
    }
    const c = rec.counts || {};
    const bomGaps = rec.bom_only_or_unscheduled || [];
    const exact = rec.exact_match || [];
    const aligned = rec.rule_aligned || [];
    const planOnly = rec.plan_only || [];
    const unscheduled = rec.unscheduled_plan_rows || [];

    const summaryHtml = `<div class="reconcile-summary-grid">
      <div class="rec-stat"><span>精确一致（已排程）</span><b>${c.exact_match || 0}</b></div>
      <div class="rec-stat"><span>规则对齐（1对1/1对多）</span><b>${c.rule_aligned || 0}</b></div>
      <div class="rec-stat"><span>计划独有（无BOM/拆卸/检查）</span><b>${c.plan_only_total || 0}</b></div>
      <div class="rec-stat rec-stat-warn"><span>BOM有但计划未排程/未单列</span><b>${c.bom_only_or_unscheduled_total || 0}</b></div>
    </div>`;

    const bomGapsHtml = `<div class="item">
      <div class="item-head"><label><span>BOM 反向核对差异（${bomGaps.length} 项）</span></label>
        ${bomGaps.length ? '<span class="tag tag-warn">需核对</span>' : '<span class="tag tag-ok">全覆盖</span>'}</div>
      ${bomGaps.length ? bomGaps.map((g) => `<div class="item-meta">`
        + `<span class="tag ${g.reason_code === 'missing_in_plan' ? 'tag-danger' : 'tag-warn'}">${esc(g.reason_label)}</span> `
        + `<b>${esc(g.name)}</b> (<code>${esc(g.code)}</code>) · 所属分支 ${esc(g.l2_name || g.l2_code)} · BOM行 ${g.bom_row}</div>`).join('')
      : '<div class="item-meta">BOM 所有工作包均已在计划中找到排程对应。</div>'}
    </div>`;

    const makeAlignedBlock = (title, items, tagText, tagCls) => `<div class="item">
      <div class="item-head"><label><span>${esc(title)}（${items.length} 条）</span></label><span class="tag ${tagCls}">${esc(tagText)}</span></div>
      <details class="bom-subtable"${items.length && items.length <= 12 ? ' open' : ''}>
        <summary>展开查看对照明细</summary>
        ${items.map((it) => `<div class="bom-subrow"><span>行${it.row} <b>${esc(it.process_name)}</b></span>`
          + `<span>→ ${(it.targets || []).map((t) => `${esc(t.l2_name || t.l2_code)}/${esc(t.target_name || t.target_code)}`).join('；')}</span></div>`).join('')}
      </details>
    </div>`;

    const planOnlyHtml = `<div class="item">
      <div class="item-head"><label><span>计划独有工序（${planOnly.length} 条）与空排程行（${unscheduled.length} 条）</span></label>
        <span class="tag">非正向发料</span></div>
      <details class="bom-subtable">
        <summary>展开查看分类明细</summary>
        ${planOnly.map((it) => `<div class="bom-subrow"><span class="tag">${esc(it.sub_category_label || it.sub_category)}</span>`
          + `<span>行${it.row} <b>${esc(it.process_name)}</b> · ${esc(it.reason || '')}</span></div>`).join('')}
        ${unscheduled.map((it) => `<div class="bom-subrow"><span class="tag tag-warn">甘特图空排程</span>`
          + `<span>行${it.row} <b>${esc(it.process_name)}</b> · ${it.has_bom_candidate ? 'BOM有对应节点' : '无BOM节点'}</span></div>`).join('')}
      </details>
    </div>`;

    box.innerHTML = summaryHtml + bomGapsHtml
      + makeAlignedBlock('精确同名一致工序', exact, '100%同名', 'tag-ok')
      + makeAlignedBlock('规则对齐工序', aligned, '规则路由', 'tag-info')
      + planOnlyHtml;
  }

  function renderHourly() {
    const box = $('hourlyList');
    const dp = state.filtered?.day_preprocess;
    if (!dp) {
      box.innerHTML = emptyBox('请先在第一步启用自动预处理或点「按所选标段重新预处理」查看当天小时级物料关联。');
      return;
    }
    const events = dp.hourly_material_events || [];
    if (!events.length) {
      box.innerHTML = emptyBox('当天（该日块）没有需要正向发料的工序，或未匹配到 BOM 物料。');
      return;
    }
    const periodLabel = { AM: '上午(4h)', PM: '下午(4h)', cross_lunch: '跨午休全天' };
    box.innerHTML = `<div class="item-meta"><b>当天共 ${events.length} 个小时级物料关联事件</b>（按 4+4+午休 班次排序；厂家自带默认不出库，含删除照常发料）</div>`
      + events.map((ev) => {
        const w = ev.time_window || {};
        const carsLabel = (ev.cars && ev.cars.length) ? `车厢 ${ev.cars.join(',')}` : '全列/未指定';
        const typesLabel = (ev.routed_car_types || []).join('/') || '—';
        const tierHtml = tierTagHtml(ev.tier_key, ev.transport_template);
        const hlHtml = remarkBadgesHtml(ev.remark_highlights);
        const outCnt = ev.outbound_bom_line_count ?? ev.bom_line_count ?? 0;
        const venCnt = ev.vendor_excluded_count || 0;
        const delCnt = ev.delete_included_count || 0;
        const merged = Array.isArray(ev.merged_bom_packages) && ev.merged_bom_packages.length
          ? ` · <span class="tag tag-info">含并入包：${esc(ev.merged_bom_packages.join('、'))}</span>` : '';
        const outBadge = `<span class="tag ${outCnt > 0 ? 'tag-ok' : 'tag-warn'}">实际出库 ${outCnt}/${ev.bom_line_count} 行</span>`
          + (venCnt > 0 ? ` <span class="tag tag-warn">厂家自带不出库 ×${venCnt}</span>` : '')
          + (delCnt > 0 ? ` <span class="tag tag-danger">含删除照常发料 ×${delCnt}</span>` : '');
        const linesHtml = (ev.bom_lines || []).map((ln) => {
          const hlCls = ln.highlight_level && ln.highlight_level !== 'none' && ln.highlight_level !== 'note'
            ? ` remark-hl-${ln.highlight_level}` : '';
          const polTag = ln.outbound_included === false
            ? '<span class="tag tag-warn">不出库</span>'
            : ((ln.remark_flags || []).includes('delete_marked') ? '<span class="tag tag-danger">照常发料</span>' : '');
          return `<div class="bom-subrow${hlCls}">`
            + `<span>L${ln.level}${ln.item_type ? `[${esc(ln.item_type)}]` : ''}</span>`
            + `<code>${esc(ln.code || '')}</code>`
            + `<b>${esc(ln.name || '')}</b>`
            + `<span>×${ln.qty ?? '—'} ${esc(ln.unit || '')}</span>`
            + `${polTag}${ln.remark ? `<span class="tag">${esc(ln.remark)}</span>` : ''}</div>`;
        }).join('');
        return `<div class="item">
          <div class="item-head"><label><span><b>H${ev.start_hour}–H${ev.end_hour} (${ev.hours}h)</b> · `
            + `${esc(ev.process_name)} <span class="tag">行 ${ev.process_row}</span>${tierHtml}</span></label>
            <span class="tag tag-ok">${esc(periodLabel[ev.shift_period] || ev.shift_period)}</span></div>
          <div class="item-meta">区域：${esc(ev.region_title || '—')} · 工位：${esc(ev.workstation || '—')} · ${esc(carsLabel)} → 分支：<b>${esc(typesLabel)}</b> · `
            + `作业秒 [${w.work_start_s}, ${w.work_end_s}] · 建议配送窗 [${w.delivery_release_s}, ${w.delivery_due_s}]${merged}</div>
          <div class="item-meta">${outBadge}</div>
          ${hlHtml}
          <details class="bom-subtable">
            <summary>展开查看关联的 ${ev.bom_line_count} 条 BOM 物料明细（含保留备注与出库标记）</summary>
            ${linesHtml}
          </details>
        </div>`;
      }).join('');
  }

  function renderReconcileAlertButton() {
    const btn = $('openReconcileAlertBtn');
    const badge = $('alertCountBadge');
    if (!btn || !badge) return;
    const alerts = state.filtered?.day_preprocess?.reconciliation_summary?.alert_groups;
    if (!alerts) {
      btn.disabled = true;
      btn.classList.remove('has-unresolved');
      badge.textContent = '0';
      return;
    }
    const bomGroups = alerts.bom_unscheduled_groups || [];
    const planItems = alerts.plan_unmapped_items || [];
    const total = bomGroups.length + planItems.length;
    const unresolved = alerts.unresolved_alert_count ?? total;
    btn.disabled = total === 0;
    badge.textContent = String(unresolved);
    btn.classList.toggle('has-unresolved', unresolved > 0);
  }

  function openReconcileAlertDialog(autoTriggered = false) {
    const dlg = $('reconcileAlertDialog');
    const body = $('reconcileAlertBody');
    const dp = state.filtered?.day_preprocess;
    const alerts = dp?.reconciliation_summary?.alert_groups;
    if (!dlg || !body || !alerts) return;

    const bomGroups = alerts.bom_unscheduled_groups || [];
    const planItems = alerts.plan_unmapped_items || [];
    if (autoTriggered && bomGroups.every((g) => g.resolved) && unresolvedBomCount(bomGroups) === 0) return;

    const schedProcs = alerts.available_scheduled_processes || [];
    const bomTargets = alerts.available_bom_l3_targets || [];
    const calDays = dp?.calendar_days || [];
    const zones = (state.zoneDropoffRules?.zones || []).map((z) => z.region_label);
    const zoneList = zones.length ? zones : ['车体检修区', 'L-16&L-17架车区', 'L-15车顶作业区', 'L-16落车称重区', 'L-20&L-21静调线'];

    const bomHtml = bomGroups.length
      ? bomGroups.map((grp) => {
        const saved = state.resolutions.bom_unscheduled?.[grp.group_key] || grp.resolution || {};
        const act = saved.action || '';
        const targetProc = saved.target_process_name || '';
        const dayIdx = saved.day_index || state.dayIndex || (calDays[0]?.day_index ?? 11);
        const sh = saved.start_hour || 1;
        const eh = saved.end_hour || 4;
        const reg = saved.region_title || grp.suggested_region || '车体检修区';
        const carsVal = Array.isArray(saved.cars) && saved.cars.length ? saved.cars.join(',') : '1,2,3,4,5,6';
        const nodeText = (grp.nodes || []).map((n) => `${n.l2_name || n.l2_code}/${n.name}(行${n.bom_row})`).join('；');
        const procOpts = ['<option value="">选择并入目标工序…</option>']
          .concat(schedProcs.map((p) => `<option value="${esc(p.process_name)}"${p.process_name === targetProc ? ' selected' : ''}>${esc(p.process_name)} (${esc(p.region_title || '—')})</option>`))
          .join('');
        const dayOpts = calDays.map((d) => `<option value="${d.day_index}"${Number(d.day_index) === Number(dayIdx) ? ' selected' : ''}>${esc(d.label_raw)} (块${d.day_index})</option>`).join('');
        const hourOpts = (sel) => [1, 2, 3, 4, 5, 6, 7, 8].map((h) => `<option value="${h}"${h === Number(sel) ? ' selected' : ''}>H${h}</option>`).join('');
        const zoneOpts = zoneList.map((z) => `<option value="${esc(z)}"${z === reg ? ' selected' : ''}>${esc(z)}</option>`).join('');
        return `<div class="alert-card${act ? ' resolved' : ''}" data-bom-group="${esc(grp.group_key)}">
          <div class="alert-card-head">
            <span><b>${esc(grp.group_name)}</b> <span class="tag ${grp.reason_code === 'missing_in_plan' ? 'tag-danger' : 'tag-warn'}">${esc(grp.reason_label)}</span></span>
            <span class="tag ${act ? 'tag-ok' : ''}">${act ? '已选择处置' : '待决定'}</span>
          </div>
          <div class="item-meta">BOM 节点：${esc(nodeText)}</div>
          <div class="alert-controls">
            <label>处置方式
              <select class="bom-act-sel">
                <option value=""${act === '' ? ' selected' : ''}>请选择处置办法…</option>
                <option value="ignore"${act === 'ignore' ? ' selected' : ''}>本车不配送 / 保持空排程</option>
                <option value="merge_into_process"${act === 'merge_into_process' ? ' selected' : ''}>随既有已排程工序合并配送</option>
                <option value="schedule_on_day"${act === 'schedule_on_day' ? ' selected' : ''}>补排到指定日块独立配送</option>
              </select>
            </label>
            <label class="bom-merge-box"${act === 'merge_into_process' ? '' : ' hidden'}>并入工序
              <select class="bom-merge-sel">${procOpts}</select>
            </label>
            <div class="bom-sched-box alert-controls"${act === 'schedule_on_day' ? '' : ' hidden'}>
              <label>日块<select class="bom-sched-day">${dayOpts}</select></label>
              <label>起<select class="bom-sched-sh">${hourOpts(sh)}</select></label>
              <label>止<select class="bom-sched-eh">${hourOpts(eh)}</select></label>
              <label>区域<select class="bom-sched-reg">${zoneOpts}</select></label>
              <label>车厢<input class="bom-sched-cars" type="text" value="${esc(carsVal)}" style="width:92px"></label>
            </div>
          </div>
        </div>`;
      }).join('')
      : '<p class="empty">无「BOM 有但计划缺失」差异项。</p>';

    const bomL3Opts = ['<option value="">选择关联 BOM 物料包…</option>']
      .concat(bomTargets.map((t) => `<option value="${esc(t.l2_code)}|${esc(t.code)}">${esc(t.l2_name || t.l2_code)} / ${esc(t.name)} (行${t.bom_row})</option>`))
      .join('');
    const planHtml = planItems.length
      ? planItems.map((it) => {
        const saved = state.resolutions.plan_unmapped?.[it.item_key] || it.resolution || {};
        const act = saved.action || '';
        const bindVal = (saved.l2_code && saved.target_code) ? `${saved.l2_code}|${saved.target_code}` : '';
        return `<div class="alert-card${act ? ' resolved' : ''}" data-plan-key="${esc(it.item_key)}">
          <div class="alert-card-head">
            <span>行${it.row} <b>${esc(it.process_name)}</b> <span class="tag">${esc(it.region_title || '—')}</span></span>
            <span class="tag ${act ? 'tag-ok' : ''}">${act ? '已选择处置' : '计划未关联BOM'}</span>
          </div>
          <div class="alert-controls">
            <label>处置方式
              <select class="plan-act-sel">
                <option value=""${act === '' ? ' selected' : ''}>暂不处理（保留未映射提示）</option>
                <option value="confirm_non_delivery"${act === 'confirm_non_delivery' ? ' selected' : ''}>确认为非发料/委外/自备工序</option>
                <option value="bind_bom_node"${act === 'bind_bom_node' ? ' selected' : ''}>手动绑定到指定 BOM 物料包</option>
              </select>
            </label>
            <label class="plan-bind-box"${act === 'bind_bom_node' ? '' : ' hidden'}>BOM 物料包
              <select class="plan-bind-sel" data-init="${esc(bindVal)}">${bomL3Opts}</select>
            </label>
          </div>
        </div>`;
      }).join('')
      : '<p class="empty">无「计划已排程但未绑 BOM」差异项。</p>';

    body.innerHTML = `<div class="alert-section-title">A. BOM 存在物料包，但计划表未单列或甘特图空排程（${bomGroups.length} 组）</div>`
      + bomHtml
      + `<div class="alert-section-title">B. 计划已排程但未关联 BOM 的工序（${planItems.length} 条 · 可点下方按钮一键确认为非发料）</div>`
      + planHtml;

    body.querySelectorAll('.plan-bind-sel[data-init]').forEach((sel) => {
      if (sel.dataset.init) sel.value = sel.dataset.init;
    });
    body.querySelectorAll('.bom-act-sel').forEach((sel) => {
      sel.addEventListener('change', () => {
        const card = sel.closest('.alert-card');
        card.querySelector('.bom-merge-box').hidden = sel.value !== 'merge_into_process';
        card.querySelector('.bom-sched-box').hidden = sel.value !== 'schedule_on_day';
        card.classList.toggle('resolved', Boolean(sel.value));
      });
    });
    body.querySelectorAll('.plan-act-sel').forEach((sel) => {
      sel.addEventListener('change', () => {
        const card = sel.closest('.alert-card');
        card.querySelector('.plan-bind-box').hidden = sel.value !== 'bind_bom_node';
        card.classList.toggle('resolved', Boolean(sel.value));
      });
    });
    if (typeof dlg.showModal === 'function') {
      if (!dlg.open) dlg.showModal();
    } else {
      dlg.setAttribute('open', 'open');
    }
  }

  function unresolvedBomCount(groups) {
    return (groups || []).filter((g) => !g.resolved).length;
  }

  async function applyAlertResolutions() {
    const body = $('reconcileAlertBody');
    const nextRes = { bom_unscheduled: {}, plan_unmapped: {} };
    if (body) {
      body.querySelectorAll('[data-bom-group]').forEach((card) => {
        const gkey = card.getAttribute('data-bom-group');
        const act = card.querySelector('.bom-act-sel')?.value || '';
        if (!act) return;
        if (act === 'ignore') {
          nextRes.bom_unscheduled[gkey] = { action: 'ignore' };
        } else if (act === 'merge_into_process') {
          const target = card.querySelector('.bom-merge-sel')?.value || '';
          if (target) nextRes.bom_unscheduled[gkey] = { action: 'merge_into_process', target_process_name: target };
        } else if (act === 'schedule_on_day') {
          const dayIdx = Number(card.querySelector('.bom-sched-day')?.value || 1);
          const sh = Number(card.querySelector('.bom-sched-sh')?.value || 1);
          const eh = Math.max(sh, Number(card.querySelector('.bom-sched-eh')?.value || 4));
          const reg = card.querySelector('.bom-sched-reg')?.value || '车体检修区';
          const cars = (card.querySelector('.bom-sched-cars')?.value || '')
            .split(/[,，\s/]+/).map((s) => Number(s)).filter((n) => Number.isInteger(n) && n >= 1 && n <= 6);
          nextRes.bom_unscheduled[gkey] = {
            action: 'schedule_on_day',
            day_index: dayIdx,
            start_hour: sh,
            end_hour: eh,
            region_title: reg,
            cars: cars.length ? cars : [1, 2, 3, 4, 5, 6],
          };
        }
      });
      body.querySelectorAll('[data-plan-key]').forEach((card) => {
        const pkey = card.getAttribute('data-plan-key');
        const act = card.querySelector('.plan-act-sel')?.value || '';
        if (!act) return;
        if (act === 'confirm_non_delivery') {
          nextRes.plan_unmapped[pkey] = { action: 'confirm_non_delivery' };
        } else if (act === 'bind_bom_node') {
          const rawVal = card.querySelector('.plan-bind-sel')?.value || '';
          const [l2, code] = rawVal.split('|');
          if (l2 && code) nextRes.plan_unmapped[pkey] = { action: 'bind_bom_node', l2_code: l2, target_code: code };
        }
      });
    }
    state.resolutions = nextRes;
    const dlg = $('reconcileAlertDialog');
    if (dlg) {
      if (typeof dlg.close === 'function') dlg.close();
      else dlg.removeAttribute('open');
    }
    state.pendingAlertAutoPopup = false;
    await runPreprocess();
  }

  function renderMappingSummary() {
    const mapping = state.mapping;
    if (!mapping) {
      $('mappingSummary').textContent = '当前映射：尚未载入。';
      return;
    }
    const problems = state.filtered?.mapping_problems || [];
    $('mappingSummary').textContent = `当前内存映射：mapping_version=${mapping.mapping_version} · `
      + `锚点 ${mapping.instances.length} 条 · 分支 ${mapping.branches.length} 条 · `
      + `校验问题 ${problems.length} 条（只影响内存副本，基准 mapping.json 未改）。`;
  }

  function refreshDay() {
    if (!state.loaded || !state.caseId || !state.dayIndex) return;
    return apiPost('/api/delivery/filter-day', {
      case_id: state.caseId,
      days: [state.dayIndex],
      mapping_override: state.mapping,
    }).then((payload) => {
      state.filtered = payload;
      state.snapshot = null;
      renderAll();
      if (state.pendingAlertAutoPopup) {
        state.pendingAlertAutoPopup = false;
        const bomGroups = payload.day_preprocess?.reconciliation_summary?.alert_groups?.bom_unscheduled_groups || [];
        if (bomGroups.some((g) => !g.resolved)) {
          openReconcileAlertDialog(true);
        }
      }
      if (payload.mapping_problems?.length) {
        setStatus(`单日已刷新，但映射校验有 ${payload.mapping_problems.length} 条问题；请先修正映射。`, 'warn');
      } else {
        const hevCnt = payload.day_preprocess?.hourly_material_events?.length;
        const cntLabel = hevCnt !== undefined
          ? `小时发料事件 ${hevCnt} 个（候选 ${payload.case.delivery_candidates.length}）`
          : `候选 ${payload.case.delivery_candidates.length} 个`;
        setStatus(`已刷新：${payload.plan_sheet} · 块 ${state.dayIndex}（${currentDayBlock()?.label_raw || ''}）· `
          + `${cntLabel} · 缺项 ${payload.gaps.length} 条。下一步：配置第 3 步运输参数与严格路径算距。`);
      }
    }).catch((err) => {
      setStatus(`刷新单日失败：${err.message}`, 'err');
    });
  }

  function applyExactMapping() {
    if (!state.loaded || !state.mapping) return;
    const additions = [];
    (state.filtered?.day_mapping_assist?.exact_name_candidates || []).forEach((entry) => {
      const key = candidateKey(entry.plan_sheet, entry.row);
      if (!state.checked.has(key)) return;
      const chosen = (entry.candidates || [])[0];
      if (!chosen) return;
      additions.push({
        plan_sheet: entry.plan_sheet,
        row: entry.row,
        process_name: entry.process_name,
        targets: [{
          bom_sheet: chosen.bom_sheet,
          l2_code: chosen.l2_code,
          target_code: chosen.code,
          quantity_mode: 'per_node_as_written',
          unit_rule: 'as_written',
          include_descendants: true,
          evidence: `工作台人工勾选（精确同名，候选行 ${chosen.row}）`,
        }],
        cargo_mass_source: 'missing',
        note: '工作台勾选的精确同名映射；仅存于内存副本与草稿',
      });
    });
    if (!additions.length) {
      setStatus('没有勾选任何精确同名候选，映射保持不变。', 'warn');
      return;
    }
    const instances = state.mapping.instances
      .filter((rule) => !additions.some((add) => add.plan_sheet === rule.plan_sheet && add.row === rule.row))
      .concat(additions);
    state.mapping = { ...state.mapping, instances };
    setStatus(`已把 ${additions.length} 条精确同名映射应用到内存副本，正在重跑单日视图…`);
    refreshDay().then(() => {
      setBadge(`映射已更新（+${additions.length}）`, 'ok');
      setStatus(`已应用 ${additions.length} 条精确同名映射到当前视图；基准 mapping.json 未被改动。`
        + '如需留痕请点「保存处理进度（草稿）」。', 'ok');
    });
  }

  // ------------------------------------------------------------------ //
  // step 3: fleet + parameters
  // ------------------------------------------------------------------ //
  function renderFleetGrid() {
    const grid = $('fleetGrid');
    if (!grid) return;
    if (!state.fleetSpecs.length) {
      grid.innerHTML = emptyBox('未配置车队预设。');
      return;
    }
    grid.innerHTML = state.fleetSpecs.map((sp, idx) => `<div class="fleet-row" data-fleet-idx="${idx}">
      <div class="fleet-row-head">
        <label><input type="checkbox" class="fl-en" ${sp.enabled ? 'checked' : ''}><span>${esc(sp.label)}</span></label>
        <span class="tag">${esc(sp.depot_name || '默认待命点')}</span>
      </div>
      <div class="fleet-row-fields">
        <label>台数<input type="number" class="fl-cnt" min="1" max="10" step="1" value="${sp.count}"></label>
        <label>载重(kg)<input type="number" class="fl-cap" min="1" step="50" value="${sp.capacity_kg}"></label>
        <label>速度(m/s)<input type="number" class="fl-spd" min="0.1" step="0.1" value="${sp.speed_mps}"></label>
      </div>
    </div>`).join('');
    grid.querySelectorAll('.fleet-row').forEach((row) => {
      const idx = Number(row.dataset.fleetIdx);
      const sync = () => {
        const sp = state.fleetSpecs[idx];
        if (!sp) return;
        sp.enabled = Boolean(row.querySelector('.fl-en')?.checked);
        sp.count = Math.max(1, Number(row.querySelector('.fl-cnt')?.value || 1));
        sp.capacity_kg = Math.max(1, Number(row.querySelector('.fl-cap')?.value || 300));
        sp.speed_mps = Math.max(0.1, Number(row.querySelector('.fl-spd')?.value || 1.0));
        state.useMultiFleet = true;
        state.mapBinding = null;
        state.params = null;
        state.snapshot = null;
        updateGates();
      };
      row.querySelectorAll('input').forEach((inp) => inp.addEventListener('change', sync));
    });
  }

  function expandFleetVehicles() {
    const out = [];
    for (const sp of state.fleetSpecs || []) {
      if (!sp.enabled || sp.count <= 0) continue;
      for (let i = 1; i <= sp.count; i += 1) {
        const id = sp.count === 1 ? sp.type_id : `${sp.type_id}_${i}`;
        out.push({
          id,
          type_id: sp.type_id,
          capacity_kg: Number(sp.capacity_kg),
          speed_mps: Number(sp.speed_mps),
          depot_id: sp.depot_id,
          depot_name: sp.depot_name,
        });
      }
    }
    return out;
  }

  function readParams() {
    const num = (id) => {
      const raw = $(id).value.trim();
      if (raw === '') return null;
      const value = Number(raw);
      return Number.isFinite(value) ? value : null;
    };
    const text = (id) => $(id).value.trim();
    const toolId = text('toolId');
    const useHourlyEvents = Boolean($('useHourlyEventsCheck')?.checked && state.preprocessed);
    const fleet = (useHourlyEvents || state.useMultiFleet) ? expandFleetVehicles() : [];
    const primaryVeh = fleet.length
      ? { id: fleet[0].id, type_id: fleet[0].type_id, capacity_kg: fleet[0].capacity_kg }
      : { id: text('vehicleId'), type_id: text('vehicleType'), capacity_kg: num('vehicleCapacity') };
    return {
      scenario_kind: 'synthetic',
      pickup_id: text('pickupId'),
      pickup_name: text('pickupName'),
      delivery_id: text('deliveryId'),
      delivery_name: text('deliveryName'),
      depot_name: text('depotName') || null,
      cargo_mass_kg: num('cargoMass'),
      load_s: num('loadS'),
      unload_s: num('unloadS'),
      release_s: num('releaseS'),
      due_s: num('dueS'),
      distance_m: num('distanceM'),
      travel_s: num('travelS'),
      vehicle: primaryVeh,
      vehicles: fleet.length ? fleet : null,
      tool: toolId
        ? { id: toolId, type_id: text('toolType'), net_capacity_kg: num('toolNet'), tare_kg: num('toolTare') ?? 0 }
        : null,
      zone_deliveries: Object.keys(state.zoneDeliveries || {}).length
        ? { ...state.zoneDeliveries }
        : null,
      candidate_deliveries: Object.keys(state.candidateDeliveries || {}).length
        ? { ...state.candidateDeliveries }
        : null,
      use_hourly_events: useHourlyEvents,
      use_hourly_windows: Boolean($('useHourlyWindows')?.checked),
      lunch_break_forbidden: Boolean($('lunchForbiddenCheck')?.checked),
      skip_vendor_only_events: true,
      map_binding: state.mapBinding ? { ...state.mapBinding } : null,
      notes: ['工作台填写的合成测试参数；不代表现场实测。'],
    };
  }

  function writeParams(params) {
    if (!params) return;
    const set = (id, value) => { $(id).value = value === null || value === undefined ? '' : String(value); };
    set('pickupId', params.pickup_id);
    set('pickupName', params.pickup_name);
    set('deliveryId', params.delivery_id);
    set('deliveryName', params.delivery_name);
    set('depotName', params.depot_name);
    set('cargoMass', params.cargo_mass_kg);
    set('loadS', params.load_s);
    set('unloadS', params.unload_s);
    set('releaseS', params.release_s);
    set('dueS', params.due_s);
    set('distanceM', params.distance_m);
    set('travelS', params.travel_s);
    set('vehicleId', params.vehicle?.id);
    set('vehicleType', params.vehicle?.type_id);
    set('vehicleCapacity', params.vehicle?.capacity_kg);
    set('toolId', params.tool?.id);
    set('toolType', params.tool?.type_id);
    set('toolNet', params.tool?.net_capacity_kg);
    set('toolTare', params.tool?.tare_kg);
    state.candidateDeliveries = params.candidate_deliveries && typeof params.candidate_deliveries === 'object'
      ? { ...params.candidate_deliveries }
      : {};
    state.zoneDeliveries = params.zone_deliveries && typeof params.zone_deliveries === 'object'
      ? { ...params.zone_deliveries }
      : {};
    state.useMultiFleet = Boolean(Array.isArray(params.vehicles) && params.vehicles.length > 0);
    if ($('useHourlyEventsCheck')) {
      $('useHourlyEventsCheck').checked = Boolean(params.use_hourly_events);
    }
    if ($('useHourlyWindows')) {
      $('useHourlyWindows').checked = Boolean(params.use_hourly_windows);
    }
    if ($('lunchForbiddenCheck')) {
      $('lunchForbiddenCheck').checked = Boolean(params.lunch_break_forbidden);
    }
    state.mapBinding = params.map_binding ? { ...params.map_binding } : null;
    if (params.map_binding) {
      if (params.map_binding.map_path) selectMapProjectByPath(params.map_binding.map_path);
      if (params.map_binding.routing_mode) $('mapRoutingMode').value = params.map_binding.routing_mode;
      if (params.map_binding.speed_mps) $('mapSpeedMps').value = String(params.map_binding.speed_mps);
      if (params.map_binding.depot_name && !$('depotName').value.trim()) {
        $('depotName').value = params.map_binding.depot_name;
      }
      $('mapRouteNote').textContent = `已恢复地图绑定：${params.map_binding.map_path}（${params.map_binding.routing_mode}）。`;
    }
    renderCandidateDest();
  }

  function restoreParams(params) {
    if (!params) return;
    writeParams(params);
    state.params = params;
    $('syntheticNote').hidden = params.scenario_kind !== 'synthetic';
  }

  function restoreTypedParams(params) {
    // Restored values are the user's saved progress, not yet re-applied: fill the
    // fields and keep the step-4 gate closed until 「应用参数」 is pressed again.
    if (!params) return;
    writeParams(params);
    state.params = null;
    state.snapshot = null;
    $('syntheticNote').hidden = params.scenario_kind !== 'synthetic';
  }

  function fillSyntheticParams() {
    const defaults = state.syntheticDefaults;
    if (!defaults) {
      setStatus('尚未读取到合成测试参数预设，请稍后重试。', 'warn');
      return;
    }
    const fillIfEmpty = (id, value) => {
      if (value === null || value === undefined) return false;
      if ($(id).value.trim() !== '') return false;
      $(id).value = String(value);
      return true;
    };
    const preservedMap = Boolean(
      state.mapBinding || $('pickupName').value.trim() || $('deliveryName').value.trim() || $('depotName').value.trim()
    );
    fillIfEmpty('pickupId', defaults.pickup_id);
    fillIfEmpty('pickupName', defaults.pickup_name);
    fillIfEmpty('deliveryId', defaults.delivery_id);
    fillIfEmpty('deliveryName', defaults.delivery_name);
    fillIfEmpty('cargoMass', defaults.cargo_mass_kg);
    fillIfEmpty('loadS', defaults.load_s);
    fillIfEmpty('unloadS', defaults.unload_s);
    fillIfEmpty('releaseS', defaults.release_s);
    fillIfEmpty('dueS', defaults.due_s);
    fillIfEmpty('distanceM', defaults.distance_m);
    fillIfEmpty('travelS', defaults.travel_s);
    fillIfEmpty('vehicleId', defaults.vehicle?.id);
    fillIfEmpty('vehicleType', defaults.vehicle?.type_id);
    fillIfEmpty('vehicleCapacity', defaults.vehicle?.capacity_kg);
    if (!$('toolId').value.trim() && defaults.tool) {
      fillIfEmpty('toolId', defaults.tool.id);
      fillIfEmpty('toolType', defaults.tool.type_id);
      fillIfEmpty('toolNet', defaults.tool.net_capacity_kg);
      fillIfEmpty('toolTare', defaults.tool.tare_kg);
    }
    state.params = null;
    state.snapshot = null;
    $('syntheticNote').hidden = false;
    setStatus(
      preservedMap
        ? '已仅补全空白的合成测试参数（已保留你选定的地图点位与算距结果）。请核对后点「应用参数」。'
        : '已填入合成测试参数（scenario_kind=synthetic）。请核对后点「应用参数」。',
      'warn'
    );
    updateGates();
  }

  function projectPointNameSet(project) {
    const names = new Set();
    if (!project) return names;
    (project.workstations || []).forEach((n) => names.add(String(n)));
    (project.access_points || []).forEach((n) => names.add(String(n)));
    (project.points || []).forEach((pt) => { if (pt?.name) names.add(String(pt.name)); });
    return names;
  }

  function canAutoBindSelectedMap() {
    const project = state.mapProjects?.[Number($('mapProjectSelect').value)];
    if (!project) return { ok: false, reason: 'no_map', project: null };
    const pickupName = $('pickupName').value.trim();
    const deliveryName = $('deliveryName').value.trim();
    const depotName = $('depotName').value.trim();
    if (!pickupName || !deliveryName) return { ok: false, reason: 'missing_names', project };
    const names = projectPointNameSet(project);
    if (!names.has(pickupName) || !names.has(deliveryName) || (depotName && !names.has(depotName))) {
      return { ok: false, reason: 'points_not_in_map', project };
    }
    return { ok: true, reason: 'ready', project };
  }

  function isMapBindingCurrent() {
    const mb = state.mapBinding;
    const project = state.mapProjects?.[Number($('mapProjectSelect').value)];
    if (!mb || !project) return false;
    const routingMode = $('mapRoutingMode').value;
    const speedMps = Number($('mapSpeedMps').value || 1.5);
    const pickupName = $('pickupName').value.trim();
    const deliveryName = $('deliveryName').value.trim();
    const depotName = $('depotName').value.trim() || null;
    return mb.map_path === project.path
      && mb.routing_mode === routingMode
      && Number(mb.speed_mps) === speedMps
      && mb.pickup_name === pickupName
      && mb.delivery_name === deliveryName
      && (mb.depot_name || null) === depotName;
  }

  async function applyParams() {
    if (!state.filtered) return;
    $('applyParamsBtn').disabled = true;
    try {
      if (!isMapBindingCurrent()) {
        const check = canAutoBindSelectedMap();
        if (check.ok) {
          await calcMapRoute({ silentSuccess: true });
        } else if (check.reason === 'points_not_in_map') {
          $('mapRouteNote').textContent = `当前取送点名称不在所选地图「${check.project.name}」中，本次生成快照将不自动绑图（可点「用作取货点/送货点」或「按作业区自动匹配」，也可到回放页手动绑定底图）。`;
        }
      }
      state.params = readParams();
      state.snapshot = null;
      $('syntheticNote').hidden = state.params.scenario_kind !== 'synthetic';
      const gate = localGate();
      renderGaps(gate);
      if (gate.length) {
        setStatus(`参数已应用，但仍有 ${gate.length} 项缺参未清零：${gate.map((g) => g.message).join('；')}`, 'warn');
      } else {
        const mapBadge = state.params.map_binding
          ? `已绑定底图「${state.params.map_binding.map_path}」`
          : '未绑定底图';
        setStatus(`参数已应用且门禁清零（${mapBadge}）；可点「生成求解快照」。`, 'ok');
      }
    } finally {
      updateGates();
    }
  }

  function localGate() {
    const gaps = [];
    if (!state.filtered) return gaps;
    const candidates = state.filtered.case?.delivery_candidates || [];
    const hourlyEvents = state.filtered.day_preprocess?.hourly_material_events || [];
    const useHourlyEvents = Boolean($('useHourlyEventsCheck')?.checked && state.preprocessed);
    if (useHourlyEvents) {
      const outboundHev = hourlyEvents.filter((e) => !((e.outbound_bom_line_count === 0) && (e.vendor_excluded_count || 0) > 0));
      if (!outboundHev.length) {
        gaps.push({ code: 'no_outbound_material_tasks', message: '所选单日没有可出库的小时级物料配送事件（可换选含物料日块或到双向核对弹窗补排）' });
        return gaps;
      }
    } else if (!candidates.length) {
      gaps.push({ code: 'no_delivery_candidate', message: '所选单日没有已映射的配送候选；请先在第 2 步勾选并应用精确同名候选' });
      return gaps;
    }
    const p = state.params;
    if (!p) {
      gaps.push({ code: 'params_not_applied', message: '尚未应用运输参数；请在第 3 步填写后点「应用参数」' });
      return gaps;
    }
    if (p.scenario_kind !== 'synthetic') {
      gaps.push({ code: 'scenario_kind_not_synthetic', message: '测试参数必须显式声明 scenario_kind=synthetic' });
    }
    if (useHourlyEvents) {
      if (!(p.pickup_id && p.delivery_id)) {
        gaps.push({ code: 'pickup_delivery_missing', message: '缺少取货点或默认送货点（请在地图参考区自动匹配或填写）' });
      }
      if (!p.use_hourly_windows) {
        if (!isNum(p.release_s) || !isNum(p.due_s)) gaps.push({ code: 'time_window_missing', message: '缺少时间窗（释放时刻/截止时刻）' });
        else if (p.due_s < p.release_s) gaps.push({ code: 'time_window_invalid', message: `截止时刻 ${p.due_s} 早于释放时刻 ${p.release_s}` });
      }
    } else {
      const needsBinding = candidates.filter((c) => !(p.pickup_id && p.delivery_id) && !(c.pickup_id && c.delivery_id));
      if (needsBinding.length) {
        gaps.push({ code: 'pickup_delivery_missing', message: `缺少取货点/送货点（涉及行 ${needsBinding.map((c) => c.process_row).join(',')}）` });
      }
      const needsMass = candidates.filter((c) => !isNum(p.cargo_mass_kg) && !isNum(c.mass_kg));
      if (needsMass.length) {
        gaps.push({ code: 'load_mass_missing', message: `缺少载荷(kg)（涉及行 ${needsMass.map((c) => c.process_row).join(',')}）` });
      }
      if (!isNum(p.load_s) || p.load_s < 0) gaps.push({ code: 'load_duration_missing', message: '缺少装货时长(s)' });
      if (!isNum(p.unload_s) || p.unload_s < 0) gaps.push({ code: 'unload_duration_missing', message: '缺少卸货时长(s)' });
      if (!isNum(p.release_s) || !isNum(p.due_s)) {
        gaps.push({ code: 'time_window_missing', message: '缺少时间窗（释放时刻/截止时刻）' });
      } else if (p.due_s < p.release_s) {
        gaps.push({ code: 'time_window_invalid', message: `截止时刻 ${p.due_s} 早于释放时刻 ${p.release_s}` });
      }
    }
    if (Array.isArray(p.vehicles) && p.vehicles.length) {
      const badV = p.vehicles.find((v) => !v?.id || !v?.type_id || !isNum(v.capacity_kg) || v.capacity_kg <= 0);
      if (badV) gaps.push({ code: 'vehicle_capacity_missing', message: `车辆 ${badV.id || '未命名'} 配置不完整或载荷非正数` });
    } else if (!p.vehicle?.id || !p.vehicle?.type_id) {
      gaps.push({ code: 'vehicle_missing', message: '缺少车辆配置（编号与车型）' });
    } else if (!isNum(p.vehicle.capacity_kg) || p.vehicle.capacity_kg <= 0) {
      gaps.push({ code: 'vehicle_capacity_missing', message: '车辆额定载荷必须是正数' });
    }
    if (p.tool && (!p.tool.id || !p.tool.type_id)) {
      gaps.push({ code: 'tool_incomplete', message: '工装配置需要编号与类型；不需要工装请留空' });
    } else if (p.tool && (!isNum(p.tool.net_capacity_kg) || p.tool.net_capacity_kg <= 0)) {
      gaps.push({ code: 'tool_capacity_missing', message: '工装净载重必须是正数' });
    }
    return gaps;
  }

  function renderGaps(gaps) {
    const box = $('gapsBox');
    if (!state.filtered) {
      box.className = 'gaps-box';
      box.innerHTML = emptyBox('载入并选择单日后，这里列出具体缺项。');
      return;
    }
    if (!gaps.length) {
      box.className = 'gaps-box ok';
      box.innerHTML = '<p class="gap-line"><b>门禁已清零</b>：取送点、载荷、装卸时长、时间窗与车辆/工装参数齐备，可生成求解快照。</p>';
      return;
    }
    box.className = 'gaps-box blocked';
    box.innerHTML = `<p class="gap-line"><b>仍有 ${gaps.length} 项缺参，生成按钮保持禁用</b>：</p>`
      + gaps.map((gap) => `<p class="gap-line">· ${esc(gap.message)} <span class="tag tag-warn">${esc(gap.code)}</span></p>`).join('');
  }

  // ------------------------------------------------------------------ //
  // step 4: snapshot
  // ------------------------------------------------------------------ //
  async function buildSnapshot() {
    window.location.href = '/daily-plan';
  }

  function exportSnapshot() {
    if (!state.snapshot) return;
    const payload = {
      snapshot_id: state.snapshot.snapshot_id,
      problem_id: state.snapshot.problem_id,
      input_hash: state.snapshot.input_hash,
      scenario_kind: state.snapshot.scenario_kind,
      snapshot: state.snapshot.snapshot,
      map_context: state.snapshot.map_context || null,
      provenance: state.snapshot.provenance,
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json;charset=utf-8' });
    const anchor = document.createElement('a');
    anchor.href = URL.createObjectURL(blob);
    anchor.download = `delivery_snapshot_${state.snapshot.problem_id}.json`;
    anchor.click();
    URL.revokeObjectURL(anchor.href);
  }

  function syncPlantNavLink() {
    const link = $('navPlantLink');
    if (link) { link.href='/daily-plan'; link.textContent='进入当日生产安排 →'; link.onclick=null; }
  }

  function openPlantViewer() { window.location.href='/daily-plan'; }

  // ------------------------------------------------------------------ //
  // gates
  // ------------------------------------------------------------------ //
  function updateGates() {
    const loaded = Boolean(state.loaded);
    $('caseSelect').disabled = !loaded;
    $('pilotChips').querySelectorAll('.chip').forEach((chip) => { chip.disabled = !loaded; });
    $('preprocessBtn').disabled = !loaded;
    $('exportPreprocessBtn').disabled = !state.preprocessed;
    if ($('exportPreprocessTopBtn')) {
      $('exportPreprocessTopBtn').disabled = !state.preprocessed;
    }
    const hasTier = Boolean(state.filtered?.day_preprocess?.recommended_tier_template);
    $('fillTierParamsBtn').disabled = !state.filtered || !hasTier;

    $('restoreDraftBtn').disabled = !$('draftSelect').value;
    $('saveDraftBtn').disabled = !loaded || !$('draftName').value.trim();
    $('applyMappingBtn').disabled = !state.filtered || state.checked.size === 0;
    $('applyHint').textContent = !state.filtered
      ? '前置条件：先载入数据源并选择案例与单日。'
      : state.checked.size === 0
        ? '前置条件：先在「精确同名候选」中勾选至少一条，才可应用到当前视图。'
        : `已勾选 ${state.checked.size} 条，可应用到当前视图（只改内存副本）。`;

    const paramsFilled = Boolean(state.params);
    $('applyParamsBtn').disabled = !state.filtered;
    $('paramHint').textContent = !state.filtered
      ? '前置条件：先载入数据源并选择案例与单日。'
      : paramsFilled
        ? '参数已应用；修改任一字段后需重新点「应用参数」，门禁才会重算。'
        : '前置条件：填写或「填入合成测试参数」后点「应用参数」，第 4 步门禁才会重算。';

    const gate = localGate();
    const ready = Boolean(state.snapshot);
    $('buildBtn').disabled = false;
    $('buildBtn').textContent = '进入当日生产安排';
    $('exportSnapshotBtn').disabled = true;
    $('openPlantBtn').disabled = true;
    syncPlantNavLink();
    $('buildHint').textContent = '配送需求统一从当日生产安排生成。本页核对资料与保存草稿；原有参数保留供参考。';

    $('mapProjectSelect').disabled = false;
    const project = state.mapProjects?.[Number($('mapProjectSelect').value)];
    const hasNames = Boolean(project && state.mapNames && state.mapNames.length);
    $('mapNameSelect').disabled = !project;
    $('useRefBtn').disabled = !hasNames;
    $('useRefDeliveryBtn').disabled = !hasNames;
    $('useRefDepotBtn').disabled = !hasNames;
    const candCount = (state.filtered?.case?.delivery_candidates?.length || 0)
      + (state.filtered?.day_preprocess?.hourly_material_events?.length || 0);
    $('autoMatchDestBtn').disabled = !hasNames || candCount === 0;
    const canRoute = Boolean(project && $('pickupName').value.trim() && $('deliveryName').value.trim());
    $('calcMapRouteBtn').disabled = !canRoute;
    if (!state.mapBinding) {
      const check = canAutoBindSelectedMap();
      $('mapRouteNote').textContent = !project
        ? '前置条件：先在上方选择「参考地图项目」并填入取货点与送货点名称，才可按地图算距。'
        : !canRoute
          ? '前置条件：请先点「用作取货点」和「用作送货点」（或填写对应点位名称）。'
          : check.ok
            ? '已具备地图算距条件：点「按地图算真实距离」或直接点「应用参数」会自动绑定底图并带入回放页。'
            : '当前取送点名称与所选地图点位不完全同名；可点「按地图算真实距离」核验，或在回放页手动绑定与映射点位。';
    }
  }

  function findZoneDropoffMatch(regionTitle) {
    const pointOpts = (state.mapNames || []).filter((item) => item.kind !== '分区');
    if (!pointOpts.length) return null;
    const zones = state.zoneDropoffRules?.zones || [];
    const reg = String(regionTitle || '').trim();
    for (const zdef of zones) {
      const kws = zdef.keywords || [];
      if (reg && kws.some((kw) => reg.includes(kw))) {
        const hit = (zdef.preferred_names || [])
          .map((nm) => pointOpts.find((pt) => pt.name === nm))
          .find(Boolean)
          || pointOpts.find((pt) => kws.some((kw) => pt.name.includes(kw)));
        if (hit) return { loc_id: zdef.loc_id, delivery_name: hit.name, region_label: zdef.region_label };
      }
    }
    const bodyPt = pointOpts.find((pt) => pt.name.includes('全列') || pt.name.includes('车体检修区'))
      || pointOpts.find((pt) => pt.kind === '工位')
      || pointOpts[0];
    return bodyPt ? { loc_id: 'DEST_BODY', delivery_name: bodyPt.name, region_label: reg || '默认工位' } : null;
  }

  function renderCandidateDest() {
    const box = $('candidateDestBox');
    const list = $('candidateDestList');
    const hev = state.filtered?.day_preprocess?.hourly_material_events || [];
    const useHourly = Boolean($('useHourlyEventsCheck')?.checked && hev.length);
    const items = useHourly
      ? hev.map((e) => ({ process_name: e.process_name, cars: e.cars, region_title: e.region_title }))
      : (state.filtered?.case?.delivery_candidates || []);
    const seenProc = new Set();
    const cands = items.filter((it) => {
      if (!it.process_name || seenProc.has(it.process_name)) return false;
      seenProc.add(it.process_name);
      return true;
    });
    if (!cands.length) {
      box.hidden = true;
      list.innerHTML = '';
      return;
    }
    box.hidden = false;
    const pointOpts = (state.mapNames || []).filter((item) => item.kind !== '分区');
    const pmap = state.filtered?.day_preprocess?.processes_by_row || {};
    const rowByProc = {};
    Object.values(pmap).forEach((p) => { if (p?.process_name) rowByProc[p.process_name] = p; });
    list.innerHTML = cands.map((cand) => {
      const pname = cand.process_name;
      const carsLabel = Array.isArray(cand.cars) && cand.cars.length ? `车厢 ${cand.cars.join(',')}` : '全列/通用';
      const cur = state.candidateDeliveries?.[pname]?.delivery_name || '';
      const opts = ['<option value="">按作业区规则自动匹配</option>']
        .concat(pointOpts.map((pt) => `<option value="${esc(pt.name)}"${pt.name === cur ? ' selected' : ''}>${esc(pt.kind)} · ${esc(pt.name)}</option>`));
      if (cur && !pointOpts.some((pt) => pt.name === cur)) {
        opts.push(`<option value="${esc(cur)}" selected>${esc(cur)}</option>`);
      }
      return `<div class="cand-dest-row">
        <label>${esc(pname)} <span class="tag">${esc(carsLabel)}</span></label>
        <select data-process="${esc(pname)}" aria-label="${esc(pname)} 送货点">${opts.join('')}</select>
      </div>`;
    }).join('');
    list.querySelectorAll('select[data-process]').forEach((sel) => {
      sel.addEventListener('change', () => {
        const pname = sel.getAttribute('data-process');
        const val = sel.value.trim();
        if (!val) {
          delete state.candidateDeliveries[pname];
        } else {
          const zhit = findZoneDropoffMatch(val);
          const idTag = zhit ? zhit.loc_id : `DEST_${pname}`;
          state.candidateDeliveries[pname] = { delivery_id: idTag, delivery_name: val };
        }
        state.mapBinding = null;
        state.params = null;
        state.snapshot = null;
        updateGates();
      });
    });
  }

  function autoMatchDestinations(silent = false) {
    const pointOpts = (state.mapNames || []).filter((item) => item.kind !== '分区');
    if (!pointOpts.length) return 0;

    // Auto-fill pickup if empty or fallback to preferred store point
    const pickupPref = state.zoneDropoffRules?.pickup?.preferred_names || ['物料库-发料接入点'];
    const storePt = pickupPref.map((nm) => pointOpts.find((pt) => pt.name === nm)).find(Boolean)
      || pointOpts.find((pt) => pt.name.includes('物料库'));
    if (storePt) {
      $('pickupId').value = state.zoneDropoffRules?.pickup?.loc_id || 'STORE';
      $('pickupName').value = storePt.name;
    }

    // Bind all 5 zones found on the map
    const nextZones = {};
    (state.zoneDropoffRules?.zones || []).forEach((zdef) => {
      const kws = zdef.keywords || [];
      const hit = (zdef.preferred_names || []).map((nm) => pointOpts.find((pt) => pt.name === nm)).find(Boolean)
        || pointOpts.find((pt) => kws.some((kw) => pt.name.includes(kw)));
      if (hit) {
        nextZones[zdef.region_label] = { delivery_id: zdef.loc_id, delivery_name: hit.name };
      }
    });
    state.zoneDeliveries = nextZones;

    const bodyZone = nextZones['车体检修区'] || Object.values(nextZones)[0];
    if (bodyZone) {
      $('deliveryId').value = bodyZone.delivery_id;
      $('deliveryName').value = bodyZone.delivery_name;
    }

    const hev = state.filtered?.day_preprocess?.hourly_material_events || [];
    const recs = state.filtered?.case?.day_records || [];
    const regionByProc = {};
    recs.forEach((r) => { if (r.process_name && r.region_title) regionByProc[r.process_name] = r.region_title; });
    hev.forEach((e) => { if (e.process_name && e.region_title) regionByProc[e.process_name] = e.region_title; });

    let matched = 0;
    const targets = hev.length ? hev : (state.filtered?.case?.delivery_candidates || []);
    targets.forEach((item) => {
      const pname = item.process_name;
      const reg = item.region_title || regionByProc[pname] || '';
      const hit = (reg && nextZones[reg]) ? nextZones[reg] : findZoneDropoffMatch(reg);
      if (hit) {
        state.candidateDeliveries[pname] = {
          delivery_id: hit.delivery_id || hit.loc_id,
          delivery_name: hit.delivery_name,
        };
        matched += 1;
      }
    });
    renderCandidateDest();
    state.mapBinding = null;
    state.params = null;
    state.snapshot = null;
    if (!silent) {
      setStatus(`已按 5 区接驳点规则匹配 ${Object.keys(nextZones).length} 个作业区、${matched} 条任务；请点「按地图算真实距离」或直接一键填充算距。`, 'ok');
    }
    updateGates();
    return matched;
  }

  async function fillDepotPreset() {
    const curProject = state.mapProjects?.[Number($('mapProjectSelect').value)];
    const curNames = projectPointNameSet(curProject);
    if (state.defaultMapPath && (!curProject || !curNames.has('物料库-发料接入点'))) {
      selectMapProjectByPath(state.defaultMapPath);
    }
    if ($('mapRoutingMode')) $('mapRoutingMode').value = state.defaultRoutingMode || 'planned_roads';
    if ($('useHourlyEventsCheck')) $('useHourlyEventsCheck').checked = Boolean(state.preprocessed);
    if ($('useHourlyWindows')) $('useHourlyWindows').checked = true;
    if ($('lunchForbiddenCheck')) $('lunchForbiddenCheck').checked = Boolean(state.depotPreset?.lunch_break_forbidden);
    if (Array.isArray(state.depotPreset?.fleet_specs)) {
      state.fleetSpecs = JSON.parse(JSON.stringify(state.depotPreset.fleet_specs));
      renderFleetGrid();
    }
    state.useMultiFleet = true;
    const fleet = expandFleetVehicles();
    if (fleet.length) {
      $('vehicleId').value = fleet[0].id;
      $('vehicleType').value = fleet[0].type_id;
      $('vehicleCapacity').value = String(fleet[0].capacity_kg);
      if (fleet[0].depot_name) $('depotName').value = fleet[0].depot_name;
    }
    const tier = state.filtered?.day_preprocess?.recommended_tier_template || {};
    $('cargoMass').value = String(tier.cargo_mass_kg ?? 120);
    $('loadS').value = String(tier.load_s ?? 180);
    $('unloadS').value = String(tier.unload_s ?? 180);
    $('releaseS').value = '0';
    $('dueS').value = '34200';
    $('toolId').value = '';
    $('toolType').value = '';
    $('toolNet').value = '';
    $('toolTare').value = '';

    autoMatchDestinations(true);
    await calcMapRoute();
    if (state.mapBinding) {
      setStatus(`已一键填入车间现场 ${fleet.length} 车、${Object.keys(state.zoneDeliveries || {}).length} 个作业区接驳点并完成严格地面通道算距，请点「应用参数」生效。`, 'ok');
    }
  }

  function renderAll() {
    renderDayOptions();
    renderPilotChips();
    renderFullCalendar();
    renderTabs();
    renderExact();
    renderMapped();
    renderFuzzy();
    renderDayList();
    renderReconcile();
    renderHourly();
    renderRemarks();
    renderReconcileAlertButton();
    renderMappingSummary();
    renderCandidateDest();
    renderGaps(state.filtered ? localGate() : []);
    updateGates();
  }

  async function runPreprocess() {
    if (!state.loaded) return;
    $('preprocessBtn').disabled = true;
    setStatus('正在按固定模板字段规则执行标准化预处理（不修改原件）…');
    try {
      const prevCase = state.caseId;
      const prevDay = state.dayIndex;
      const bomSheet = $('bomSheetSelect')?.value.trim() || null;
      const res = await apiPost('/api/delivery/preprocess', {
        apply_mapping: true,
        bom_sheet: bomSheet,
        reconciliation_resolutions: state.resolutions,
      });
      if (res.loaded) {
        state.loaded = res.loaded;
        state.mapping = JSON.parse(JSON.stringify(res.loaded.mapping));
        const cases = res.loaded.cases || [];
        $('caseSelect').innerHTML = cases.length
          ? cases.map((item) => `<option value="${esc(item.case_id)}">${esc(item.plan_sheet)} · ${esc(item.case_id)}</option>`).join('')
          : '<option value="">（无案例）</option>';
      }
      if (prevCase && (state.loaded?.cases || []).some((c) => c.case_id === prevCase)) {
        state.caseId = prevCase;
        $('caseSelect').value = prevCase;
      }
      if (prevDay) {
        state.dayIndex = prevDay;
      }
      state.checked.clear();
      state.snapshot = null;
      applyPreprocessSummary(res.preprocess);
      const sum = res.preprocess?.summary || {};
      if (state.caseId) {
        await refreshDay();
      } else {
        renderAll();
      }
      setStatus(`已完成固定模板预处理（BOM表 ${res.preprocess?.bom_sheet}）：正向发料匹配 ${sum.material_delivery_mapped || 0} 条工序，`
        + `可在「计划-BOM 双向核对」「小时级物料关联」与「BOM 备注高亮」查看。`, 'ok');
    } catch (err) {
      setStatus(`模板预处理失败：${err.message}`, 'err');
    } finally {
      updateGates();
    }
  }

  function exportPreprocess() {
    if (!state.preprocessed) return;
    const blob = new Blob([JSON.stringify(state.preprocessed, null, 2)], { type: 'application/json;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `preprocessed_${state.caseId || 'plan'}_${state.preprocessed.rules_version || 'v1'}.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    setStatus('已导出标准化预处理中间 JSON（含全量工序分类、扩充 mapping 与 BOM 备注审计）。', 'ok');
  }

  function fillTierParams() {
    const tier = state.filtered?.day_preprocess?.recommended_tier_template;
    if (!tier) {
      setStatus('当前单日无已匹配的模板分级，请先点击「一键模板预处理并应用」。', 'warn');
      return;
    }
    const project = state.mapProjects?.[Number($('mapProjectSelect').value)];
    if (project && state.mapNames?.length && !$('pickupName').value.trim() && !$('deliveryName').value.trim()) {
      autoMatchDestinations(true);
    }
    const defs = state.syntheticDefaults || {};
    const fillIfEmpty = (id, val) => {
      if (val === null || val === undefined) return;
      if ($(id).value.trim() !== '') return;
      $(id).value = String(val);
    };
    fillIfEmpty('pickupId', defs.pickup_id || 'STORE');
    fillIfEmpty('pickupName', defs.pickup_name || '物料库');
    fillIfEmpty('deliveryId', defs.delivery_id || 'STATION');
    fillIfEmpty('deliveryName', defs.delivery_name || '检修工位');
    fillIfEmpty('releaseS', defs.release_s ?? 0);
    fillIfEmpty('dueS', 34200);
    if ($('useHourlyWindows')) $('useHourlyWindows').checked = true;
    fillIfEmpty('distanceM', defs.distance_m ?? 120);
    fillIfEmpty('travelS', defs.travel_s ?? 80);
    fillIfEmpty('vehicleId', defs.vehicle?.id || 'V1');
    $('cargoMass').value = String(tier.cargo_mass_kg ?? 120);
    $('loadS').value = String(tier.load_s ?? 180);
    $('unloadS').value = String(tier.unload_s ?? 180);
    $('vehicleType').value = String(tier.vehicle_type || 'FORK_2T');
    $('vehicleCapacity').value = String(tier.vehicle_capacity_kg ?? 2000);
    if (tier.carrier_tool_type) {
      fillIfEmpty('toolId', defs.tool?.id || 'T1');
      $('toolType').value = String(tier.carrier_tool_type);
      $('toolNet').value = String(tier.carrier_tool_net_kg ?? 500);
      $('toolTare').value = String(tier.carrier_tool_tare_kg ?? 60);
    } else {
      $('toolId').value = '';
      $('toolType').value = '';
      $('toolNet').value = '';
      $('toolTare').value = '';
    }
    state.params = null;
    state.snapshot = null;
    updateGates();
    setStatus(`已按「${tier.label}」（${tier.reason}）填入分级运输参数：载荷 ${tier.cargo_mass_kg}kg、`
      + `装卸 ${tier.load_s}/${tier.unload_s}s，请点「应用参数」生效。`, 'ok');
  }

  // ------------------------------------------------------------------ //
  // step 2: save draft
  // ------------------------------------------------------------------ //
  // Fields the user typed but has not applied yet still count as processing
  // progress: save them so restoring a draft never silently drops entered data.
  function typedParamsOrNull() {
    const ids = ['pickupId', 'pickupName', 'deliveryId', 'deliveryName', 'depotName', 'cargoMass', 'loadS', 'unloadS',
      'releaseS', 'dueS', 'distanceM', 'travelS', 'vehicleId', 'vehicleType', 'vehicleCapacity',
      'toolId', 'toolType', 'toolNet', 'toolTare'];
    if (!ids.some((id) => $(id).value.trim() !== '') && !Object.keys(state.candidateDeliveries || {}).length) return null;
    return readParams();
  }

  async function saveDraft() {
    const name = $('draftName').value.trim();
    if (!name) return;
    const mode = state.loaded?.source_mode || sourceMode();
    const draftState = {
      source_mode: mode,
      auto_preprocess: Boolean(state.preprocessed),
      bom_sheet: $('bomSheetSelect')?.value.trim() || undefined,
      case_id: state.caseId,
      days: state.dayIndex ? [state.dayIndex] : null,
      mapping: state.mapping,
      reconciliation_resolutions: state.resolutions,
      overlay_params: state.params || typedParamsOrNull(),
      saved_from: 'delivery-workbench',
    };
    // Demo workbooks live in a temporary directory that is regenerated on load,
    // so pinning its path would break the draft; only custom inputs keep paths.
    if (mode === 'custom' || mode === 'preprocessed_json'
        || (mode === 'real' && ($('planPath').value.trim() || $('bomPath').value.trim()))) {
      draftState.plan_path = $('planPath').value.trim() || undefined;
      draftState.bom_path = $('bomPath').value.trim() || undefined;
      draftState.mapping_path = $('mappingPath').value.trim() || undefined;
      if ($('preprocessedPath')?.value.trim()) {
        draftState.preprocessed_path = $('preprocessedPath').value.trim();
      }
    }
    $('saveDraftBtn').disabled = true;
    try {
      const result = await apiPost('/api/delivery/save-draft', { draft_name: name, state: draftState });
      sessionStorage.setItem('delivery_last_draft_name', result.draft_name);
      await refreshDrafts();
      $('draftSelect').value = result.draft_name;
      setStatus(`处理进度已保存为草稿「${result.draft_name}」→ ${result.saved_path}（${result.saved_at}）。`
        + '注意：草稿保存的是处理进度，不是求解结果。', 'ok');
    } catch (err) {
      setStatus(`保存草稿失败：${err.message}`, 'err');
    } finally {
      updateGates();
    }
  }

  // ------------------------------------------------------------------ //
  // wiring
  // ------------------------------------------------------------------ //
  function fillMapNames() {
    const project = state.mapProjects?.[Number($('mapProjectSelect').value)];
    const select = $('mapNameSelect');
    if (!project) {
      select.innerHTML = '<option value="">先选项目</option>';
      $('mapRefHint').textContent = '读取自 projects/ 下布局 JSON 的 workstations / access_points / zones；本页不写回任何布局。';
      updateGates();
      return;
    }
    const entries = [];
    for (const name of project.workstations) entries.push({ kind: '工位', name });
    for (const name of project.access_points) entries.push({ kind: '接入点', name });
    for (const name of project.zones) entries.push({ kind: '分区', name });
    select.innerHTML = entries.length
      ? entries.map((item, index) => `<option value="${index}">${esc(item.kind)} · ${esc(item.name)}</option>`).join('')
      : '<option value="">该项目没有可参考名称</option>';
    $('mapRefHint').textContent = `参考来源（只读）：${project.path} · 工位 ${project.workstations.length} 个 · `
      + `接入点 ${project.access_points.length} 个 · 分区 ${project.zones.length} 个。名称仅作取送点参考，不改写布局。`;
    state.mapNames = entries;
    renderCandidateDest();
    updateGates();
  }

  function useReferenceName(target) {
    const idx = Number($('mapNameSelect').value);
    const entry = state.mapNames?.[idx];
    if (!entry) return;
    if (target === 'depot') {
      $('depotName').value = entry.name;
      setStatus(`已将「${entry.name}」设为车辆待命点（点「按地图算真实距离」和「应用参数」生效）。`);
    } else if (target === 'delivery') {
      $('deliveryName').value = entry.name;
      if (!$('deliveryId').value.trim() || $('deliveryId').value.startsWith('REF_')) {
        $('deliveryId').value = `REF_DEST_${idx + 1}`;
      }
      setStatus(`已将「${entry.name}」填入默认送货点（仍为工作台参数，需点「应用参数」生效）。`);
    } else {
      $('pickupName').value = entry.name;
      if (!$('pickupId').value.trim() || $('pickupId').value.startsWith('REF_')) {
        $('pickupId').value = `REF_PICK_${idx + 1}`;
      }
      setStatus(`已将「${entry.name}」填入取货点（仍为工作台参数，需点「应用参数」生效）。`);
    }
    state.params = null;
    state.mapBinding = null;
    state.snapshot = null;
    updateGates();
  }

  async function calcMapRoute({ silentSuccess = false } = {}) {
    const project = state.mapProjects?.[Number($('mapProjectSelect').value)];
    const pickupName = $('pickupName').value.trim();
    const deliveryName = $('deliveryName').value.trim();
    const depotName = $('depotName').value.trim();
    if (!project || !pickupName || !deliveryName) return false;
    const routingMode = $('mapRoutingMode').value;
    const speedMps = Number($('mapSpeedMps').value || 1.5);

    const extraDestinations = [];
    const seenExtra = new Set([pickupName, deliveryName]);
    Object.values(state.zoneDeliveries || {}).forEach((item, idx) => {
      const name = String(item?.delivery_name || '').trim();
      if (!name || seenExtra.has(name)) return;
      seenExtra.add(name);
      extraDestinations.push({ loc_id: String(item.delivery_id || `ZONE_DEST_${idx + 2}`), name });
    });
    Object.values(state.candidateDeliveries || {}).forEach((item, idx) => {
      const name = String(item?.delivery_name || '').trim();
      if (!name || seenExtra.has(name)) return;
      seenExtra.add(name);
      extraDestinations.push({ loc_id: String(item.delivery_id || `DEST_${idx + 2}`), name });
    });

    const extraDepots = [];
    const seenDepots = new Set([pickupName, deliveryName, depotName].filter(Boolean));
    if ($('useHourlyEventsCheck')?.checked || state.useMultiFleet) {
      expandFleetVehicles().forEach((v, idx) => {
        const dname = String(v.depot_name || '').trim();
        if (!dname || seenDepots.has(dname)) return;
        seenDepots.add(dname);
        extraDepots.push({ loc_id: String(v.depot_id || `DEPOT_${idx + 2}`), name: dname });
      });
    }

    $('calcMapRouteBtn').disabled = true;
    if (!silentSuccess) {
      setStatus('正在按地图网格计算四邻接绕障路径…');
    }
    try {
      const res = await apiPost('/api/delivery/map-route', {
        map_path: project.path,
        pickup_name: pickupName,
        delivery_name: deliveryName,
        depot_name: depotName || undefined,
        extra_destinations: extraDestinations.length ? extraDestinations : undefined,
        extra_depots: extraDepots.length ? extraDepots : undefined,
        routing_mode: routingMode,
        speed_mps: speedMps,
      });
      if (!res.connected) {
        state.mapBinding = null;
        $('mapRouteNote').textContent = `未连通（${res.routing_mode_label}）：${res.reason}`;
        setStatus(`地图路径不可达：${res.reason}`, 'warn');
        return false;
      }
      $('distanceM').value = String(res.distance_m);
      $('travelS').value = String(res.travel_s);
      state.mapBinding = {
        map_path: res.layout_path,
        routing_mode: res.routing_mode,
        speed_mps: res.speed_mps,
        pickup_name: res.pickup.name,
        delivery_name: res.delivery.name,
        depot_name: res.depot ? res.depot.name : (depotName || null),
        zone_deliveries: Object.keys(state.zoneDeliveries || {}).length
          ? { ...state.zoneDeliveries }
          : null,
        candidate_deliveries: Object.keys(state.candidateDeliveries || {}).length
          ? { ...state.candidateDeliveries }
          : null,
      };
      state.params = null;
      state.snapshot = null;
      const legSummaries = [];
      if (res.depot && res.legs?.['DEPOT->STORE']) {
        legSummaries.push(`待命→取货 ${res.legs['DEPOT->STORE'].distance_m}m`);
      }
      extraDepots.forEach((dp) => {
        const leg = res.legs?.[`${dp.loc_id}->STORE`];
        if (leg) legSummaries.push(`${dp.name}→取货 ${leg.distance_m}m`);
      });
      legSummaries.push(`取货→默认送货 ${res.distance_m}m`);
      extraDestinations.forEach((ed) => {
        const leg = res.legs?.[`STORE->${ed.loc_id}`];
        if (leg) legSummaries.push(`取货→${ed.name} ${leg.distance_m}m`);
      });
      const warnText = (res.warnings || []).join('；');
      $('mapRouteNote').textContent = `已按「${res.layout_name}」(${res.routing_mode_label}) 算出：${legSummaries.join(' · ')}（主行程 ${res.travel_s} s / ${res.path_steps} 格）${warnText ? '。' + warnText : '。'}`;
      if (!silentSuccess) {
        setStatus(`已回填真实绕障距离 ${res.distance_m} m / ${res.travel_s} s（共 ${legSummaries.length} 段行程），请点「应用参数」生效。`, res.routing_mode === 'avoid_walls_only' ? 'warn' : 'ok');
      }
      return true;
    } catch (err) {
      state.mapBinding = null;
      $('mapRouteNote').textContent = `地图算距失败：${err.message}`;
      setStatus(`地图算距失败：${err.message}`, 'err');
      return false;
    } finally {
      updateGates();
    }
  }

  $('loadBtn').addEventListener('click', loadData);
  for (const id of ['sourceModeReal', 'sourceModeCustom', 'sourceModeJson', 'sourceModeDemo']) {
    if ($(id)) {
      $(id).addEventListener('change', () => {
        state.sourceTouched = true;
        syncSourceModeUi();
      });
    }
  }
  if ($('preprocessedFile')) {
    $('preprocessedFile').addEventListener('change', async (ev) => {
      const file = ev.target.files?.[0];
      if (!file) {
        state.uploadedPreprocessedJson = null;
        state.uploadedPreprocessedName = '';
        return;
      }
      try {
        const parsed = JSON.parse(await file.text());
        state.uploadedPreprocessedJson = parsed;
        state.uploadedPreprocessedName = file.name;
        setStatus(`已读取本地标准中间 JSON「${file.name}」（BOM表 ${parsed.bom_sheet || '未知'}），点击「载入数据」即可生效。`, 'ok');
      } catch (err) {
        state.uploadedPreprocessedJson = null;
        state.uploadedPreprocessedName = '';
        setStatus(`读取 JSON 失败：${err.message}`, 'err');
      }
    });
  }
  if ($('exportPreprocessTopBtn')) {
    $('exportPreprocessTopBtn').addEventListener('click', exportPreprocess);
  }
  $('restoreDraftBtn').addEventListener('click', restoreDraft);
  $('refreshDraftsBtn').addEventListener('click', refreshDrafts);
  $('draftSelect').addEventListener('change', updateGates);
  $('draftName').addEventListener('input', updateGates);
  $('saveDraftBtn').addEventListener('click', saveDraft);

  $('caseSelect').addEventListener('change', (ev) => {
    state.caseId = ev.target.value;
    state.dayIndex = null;
    state.checked.clear();
    state.filtered = null;
    state.snapshot = null;
    renderAll();
    if (state.caseId) refreshDay();
  });
  $('daySelect').addEventListener('change', (ev) => {
    state.dayIndex = Number(ev.target.value);
    state.checked.clear();
    state.snapshot = null;
    renderPilotChips();
    refreshDay();
  });

  for (const [key, id] of Object.entries({
    exact: 'tabExact',
    mapped: 'tabMapped',
    fuzzy: 'tabFuzzy',
    day: 'tabDay',
    reconcile: 'tabReconcile',
    hourly: 'tabHourly',
    remarks: 'tabRemarks',
  })) {
    $(id).addEventListener('click', () => { state.tab = key; renderTabs(); });
  }
  if ($('useHourlyWindows')) {
    $('useHourlyWindows').addEventListener('change', () => {
      state.params = null;
      state.snapshot = null;
      updateGates();
    });
  }
  $('preprocessBtn').addEventListener('click', runPreprocess);
  if ($('openReconcileAlertBtn')) {
    $('openReconcileAlertBtn').addEventListener('click', () => openReconcileAlertDialog(false));
  }
  const closeAlertDlg = () => {
    const dlg = $('reconcileAlertDialog');
    if (!dlg) return;
    if (typeof dlg.close === 'function') dlg.close();
    else dlg.removeAttribute('open');
  };
  if ($('closeAlertBtn')) $('closeAlertBtn').addEventListener('click', closeAlertDlg);
  if ($('closeAlertTopBtn')) $('closeAlertTopBtn').addEventListener('click', closeAlertDlg);
  if ($('confirmAllPlanUnmappedBtn')) {
    $('confirmAllPlanUnmappedBtn').addEventListener('click', () => {
      const body = $('reconcileAlertBody');
      if (!body) return;
      body.querySelectorAll('.plan-act-sel').forEach((sel) => {
        if (!sel.value) {
          sel.value = 'confirm_non_delivery';
          sel.dispatchEvent(new Event('change'));
        }
      });
    });
  }
  if ($('applyAlertResolutionsBtn')) {
    $('applyAlertResolutionsBtn').addEventListener('click', applyAlertResolutions);
  }
  if ($('useHourlyEventsCheck')) {
    $('useHourlyEventsCheck').addEventListener('change', () => {
      state.params = null;
      state.snapshot = null;
      renderCandidateDest();
      renderGaps(state.filtered ? localGate() : []);
      updateGates();
    });
  }
  if ($('lunchForbiddenCheck')) {
    $('lunchForbiddenCheck').addEventListener('change', () => {
      state.params = null;
      state.snapshot = null;
      updateGates();
    });
  }
  if ($('fillDepotPresetBtn')) {
    $('fillDepotPresetBtn').addEventListener('click', fillDepotPreset);
  }
  $('exportPreprocessBtn').addEventListener('click', exportPreprocess);
  $('applyMappingBtn').addEventListener('click', applyExactMapping);

  $('refreshMapsBtn').addEventListener('click', refreshMapProjects);
  if ($('showArchiveMaps')) {
    $('showArchiveMaps').addEventListener('change', () => renderMapProjectOptions());
  }
  $('mapProjectSelect').addEventListener('change', () => { state.mapBinding = null; fillMapNames(); });
  $('mapNameSelect').addEventListener('change', updateGates);
  $('mapRoutingMode').addEventListener('change', () => { state.mapBinding = null; state.params = null; state.snapshot = null; updateGates(); });
  $('mapSpeedMps').addEventListener('input', () => { state.mapBinding = null; state.params = null; state.snapshot = null; updateGates(); });
  $('useRefBtn').addEventListener('click', () => useReferenceName('pickup'));
  $('useRefDeliveryBtn').addEventListener('click', () => useReferenceName('delivery'));
  $('useRefDepotBtn').addEventListener('click', () => useReferenceName('depot'));
  $('autoMatchDestBtn').addEventListener('click', () => autoMatchDestinations(false));
  $('calcMapRouteBtn').addEventListener('click', calcMapRoute);
  $('fillTierParamsBtn').addEventListener('click', fillTierParams);
  $('fillSyntheticBtn').addEventListener('click', fillSyntheticParams);
  $('applyParamsBtn').addEventListener('click', applyParams);
  for (const id of ['pickupId', 'pickupName', 'deliveryId', 'deliveryName', 'depotName', 'cargoMass', 'loadS', 'unloadS',
    'releaseS', 'dueS', 'distanceM', 'travelS', 'vehicleId', 'vehicleType', 'vehicleCapacity',
    'toolId', 'toolType', 'toolNet', 'toolTare']) {
    $(id).addEventListener('input', () => {
      if (id === 'distanceM' || id === 'travelS' || id === 'pickupName' || id === 'deliveryName' || id === 'depotName') {
        state.mapBinding = null;
      }
      state.params = null;
      state.snapshot = null;
      updateGates();
    });
  }

  $('buildBtn').addEventListener('click', buildSnapshot);
  $('exportSnapshotBtn').addEventListener('click', exportSnapshot);
  $('openPlantBtn').addEventListener('click', openPlantViewer);

  loadPresets().finally(focusDomainEntry);

  function focusDomainEntry() {
    const domain = new URLSearchParams(window.location.search).get('domain');
    if (domain !== 'logistics' && domain !== 'foundation') return;
    const back = $('navDomainLink');
    if (back && domain === 'logistics') { back.href = '/logistics'; back.textContent = '← 物流规划'; }
    const logistics = domain === 'logistics';
    const step = $(logistics ? 'step3' : 'step1');
    if (!step) return;
    const note = document.createElement('p');
    note.className = 'portal-context';
    note.innerHTML = logistics
      ? '当前从<b>物流规划</b>进入：已定位到第 3 步「单日取送点与运输参数」（配送准备）。'
        + '资料核对仍在第 1–2 步；返回所属域请用上方面包屑。'
      : '当前从<b>基础信息导入</b>进入：本页定位到资料核对（第 1–2 步）。'
        + '若要做配送准备，请从物流规划入口进入，或继续向下到第 3 步。';
    step.prepend(note);
    step.classList.add('portal-focus-target');
    step.setAttribute('tabindex', '-1');
    step.scrollIntoView({ behavior: 'smooth', block: 'start' });
    step.focus({ preventScroll: true });
  }
})();
