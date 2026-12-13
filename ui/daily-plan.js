(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
  const normTrainId = v => {
    const s = String(v ?? '').trim();
    return /^\d+$/.test(s) ? s.padStart(2, '0') : s;
  };

  const state = {
    token: '',
    presets: null,
    bomInfo: null,
    trains: {
      A: { loaded: null, selections: {}, resolutions: { plan_unmapped: {}, bom_unscheduled: {} }, batchId: '' },
      B: { loaded: null, selections: {}, resolutions: { plan_unmapped: {}, bom_unscheduled: {} }, batchId: '' },
    },
    activeReconcileSlot: null,
    fleetDraft: [],
    snapshot: null,
    preview: null,
    busy: false,
    importCollapsed: false,
    pickView: 'both',
    overviewMode: 'train',
    confirmed: null,
    backlogTask: null,
    brief: {
      title: '架修今日生产计划卡',
      lead: '',
      note: '',
      theme: 'light',
    },
  };

  async function apiRaw(route, data) {
    const opts = data === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Editor-Token': state.token },
          body: JSON.stringify(data),
        };
    const response = await fetch(`/api/${route}`, opts);
    let value = {};
    try {
      value = await response.json();
    } catch {
      value = {};
    }
    if (!response.ok) throw new Error(value.issue?.message || value.error || `HTTP ${response.status}`);
    return value;
  }

  function api(route, data) {
    return apiRaw(`delivery/${route}`, data);
  }

  function status(message, error = false) {
    $('status').textContent = message;
    $('status').className = error ? 'status-banner error' : 'status-banner';
  }

  function expectedBomText(trainRaw, mode) {
    if (mode === 'builtin_demo') return '内置演示 BOM（单表）';
    const num = parseInt(String(trainRaw || '').replace(/[^\d]/g, ''), 10);
    if (!Number.isFinite(num) || num < 1 || num > 99) return '请输入 1–99 车号以匹配 BOM';
    const lot = num <= 27 ? 'A批次' : 'B批次';
    const lub = num % 3 === 1 ? '轮缘' : '普通';
    return `自动匹配：${lot}${lub}`;
  }

  function updateAutoBomBadge(slot) {
    const el = $(`autoBomBadge${slot}`);
    if (!el) return;
    const mode = $(`mode${slot}`)?.value || 'custom';
    const loaded = state.trains[slot].loaded;
    if (loaded) {
      el.textContent = `已配 BOM：${loaded.bom_sheet}`;
      el.className = loaded.train_bom_profile?.warning ? 'badge badge-warn' : 'badge badge-ok';
    } else {
      el.textContent = expectedBomText($(`trainId${slot}`)?.value, mode);
      el.className = 'badge badge-idle';
    }
  }

  function updateBadges() {
    const b1 = $('badgeStep1');
    const bomBadge = $('bomStatusBadge');
    if (state.bomInfo) {
      b1.textContent = `${state.bomInfo.sheets.length} 表已就绪`;
      b1.className = 'step-pill pill-ok';
      bomBadge.textContent = `已核对 · ${state.bomInfo.sheets.length} 个工作表`;
      bomBadge.className = 'badge badge-ok';
    } else {
      b1.textContent = '待核对';
      b1.className = 'step-pill pill-idle';
      bomBadge.textContent = '未核对';
      bomBadge.className = 'badge badge-idle';
    }

    const loadedCount = ['A', 'B'].filter(s => !!state.trains[s].loaded).length;
    const b2 = $('badgeStep2');
    b2.textContent = loadedCount === 2 ? '2/2 已就绪' : `${loadedCount}/2 已载入`;
    b2.className = `step-pill ${loadedCount === 2 ? 'pill-ok' : (loadedCount === 1 ? 'pill-warn' : 'pill-idle')}`;

    const totalSel = Object.values(state.trains).reduce((n, t) => n + Object.keys(t.selections).length, 0);
    const b3 = $('badgeStep3');
    b3.textContent = `${totalSel} 道`;
    b3.className = `step-pill ${totalSel > 0 ? 'pill-ok' : 'pill-idle'}`;

    const b4 = $('badgeStep4');
    if (state.snapshot) {
      b4.textContent = '已生成快照';
      b4.className = 'step-pill pill-ok';
    } else if ($('params').value.trim()) {
      b4.textContent = '参数已填';
      b4.className = 'step-pill pill-warn';
    } else {
      b4.textContent = '待配参';
      b4.className = 'step-pill pill-idle';
    }

    const b5 = $('badgeStep5');
    if (b5) {
      if (totalSel > 0) {
        b5.textContent = state.brief.note.trim() ? '图文已就绪' : `${totalSel} 道可发布`;
        b5.className = 'step-pill pill-ok';
      } else {
        b5.textContent = '待生成';
        b5.className = 'step-pill pill-idle';
      }
    }

    if (loadedCount === 2) {
      const a = state.trains.A.loaded;
      const b = state.trains.B.loaded;
      $('importSummaryText').textContent = `已就绪：A列 ${a.train_id}车（${a.plan_sheet} · ${a.bom_sheet}） ｜ B列 ${b.train_id}车（${b.plan_sheet} · ${b.bom_sheet}）`;
    } else {
      $('importSummaryText').textContent = '按顺序先确认共享 BOM，再分别载入 A / B 两列车的计划表。';
    }
    updateAutoBomBadge('A');
    updateAutoBomBadge('B');
  }

  function invalidate() {
    state.snapshot = null;
    state.preview = null;
    $('open').hidden = true;
    $('open').removeAttribute('href');
    $('export').disabled = true;
    $('result').textContent = '';
    $('preview').innerHTML = '<p class="hint">计划有变化，请点击右下角「预览当日计划」核对。</p>';
    gates();
  }

  function selectionSignature() {
    const dateVal = $('planDate')?.value || '';
    const trains = ['A', 'B'].map(s => {
      const t = state.trains[s];
      const trainId = normTrainId($(`trainId${s}`)?.value || t.loaded?.train_id || '');
      const batchId = t.batchId || t.loaded?.batch_id || '';
      const picks = Object.values(t.selections || {})
        .map(sel => `${sel.process_id}:${[...(sel.cars || [])].sort((a, b) => a - b).join(',')}:${Number(sel.start_hour) || 1}-${Number(sel.end_hour) || 1}`)
        .sort()
        .join(';');
      return `${s}:${trainId}:${batchId}:${picks}`;
    }).join('|');
    return `${dateVal}||${trains}`;
  }

  function isConfirmationValid() {
    const needsPlanConfirm = ['A', 'B'].some(s => state.trains[s].loaded?.source_mode !== 'builtin_demo');
    if (!needsPlanConfirm) return true;
    const c = state.confirmed;
    if (!c || !c.plan_id) return false;
    if (c.plan_date && $('planDate')?.value && c.plan_date !== $('planDate').value) return false;
    if (c.signature && c.signature !== selectionSignature()) return false;
    return true;
  }

  function gates() {
    const ready = ['A', 'B'].every(s => !!state.trains[s].loaded) && !!$('planDate').value;
    const countA = Object.keys(state.trains.A.selections).length;
    const countB = Object.keys(state.trains.B.selections).length;
    const count = countA + countB;
    const confirmedOk = isConfirmationValid();
    for (const id of ['previewBtn', 'save']) {
      $(id).disabled = state.busy || !ready || !count;
    }
    $('build').disabled = state.busy || !ready || !count || !confirmedOk;
    $('build').title = (!confirmedOk && ready && count)
      ? '请先点击上方「确认今日安排」（含待核对工序需先核对范围），再生成统一求解输入'
      : '';
    $('confirmTodayBtn').disabled = state.busy || !ready || !count;
    $('selectionCount').textContent =
      `A列 ${countA} 道 · B列 ${countB} 道`
      + (!ready ? ' · 请先分别载入两列车并填写计划日期' : (!confirmedOk && count ? ' · 请先点击「确认今日安排」' : ''));
    $('restore').disabled = state.busy || !$('drafts').value;
    document.querySelectorAll('.load').forEach(btn => { btn.disabled = state.busy; });
    $('inspectBomBtn').disabled = state.busy;
    $('browseBomBtn').disabled = state.busy;
    const canCalcRoute = !state.busy && !!$('mapPath').value && !!$('pickupName').value.trim() && !!$('deliveryName').value.trim();
    if ($('calcMapRouteBtn')) $('calcMapRouteBtn').disabled = !canCalcRoute;
    if ($('downloadCardPngBtn')) $('downloadCardPngBtn').disabled = state.busy || !count;
    renderConfirmNote();
    updateBadges();
    renderTodayOverview();
    renderOrgCard();
  }

  function renderConfirmNote(message = '', error = false) {
    const note = $('confirmTodayNote');
    if (!note) return;
    if (message) {
      note.textContent = message;
      note.className = error ? 'entry-note error' : 'entry-note ok';
      return;
    }
    if (state.confirmed) {
      const url = state.confirmed.review_url
        || `/completion-review?plan_id=${encodeURIComponent(state.confirmed.plan_id || '')}`;
      note.innerHTML = `已确认：${esc(state.confirmed.plan_date || '')} · 修订 r${esc(state.confirmed.revision ?? '—')}。`
        + ` <a href="${esc(url)}">前往完成回顾登记实际 →</a>`;
      note.className = 'entry-note ok';
    } else if ($('planDate').value) {
      note.textContent = '尚未确认今日安排；保存草稿不会产生完成任务。确认后即可登记实际完成情况。';
      note.className = 'entry-note';
    } else {
      note.textContent = '请先选择计划日期；确认后会生成可回顾的正式计划。';
      note.className = 'entry-note';
    }
  }

  async function run(action) {
    if (state.busy) return;
    state.busy = true;
    gates();
    $('planDate').disabled = true;
    $('importWrapper').inert = true;
    $('stepPick').inert = true;
    $('transport').inert = true;
    try {
      await action();
    } catch (e) {
      status(e.message, true);
    } finally {
      state.busy = false;
      $('planDate').disabled = false;
      $('importWrapper').inert = false;
      $('stepPick').inert = false;
      $('transport').inert = false;
      gates();
    }
  }

  function syncSharedBomToSlots(forceStale = false) {
    if ($('separateBomBox').open) return;
    const path = $('sharedBomPath').value.trim();
    for (const slot of ['A', 'B']) {
      if (!$(`mode${slot}`)) continue;
      if ($(`mode${slot}`).value !== 'builtin_demo') {
        const prev = $(`bom${slot}`).value;
        $(`bom${slot}`).value = path;
        if (forceStale && prev !== path && state.trains[slot].loaded) {
          $(`bomSheet${slot}`).innerHTML = '<option value="">按此列车自动匹配</option>';
          staleSource(slot);
        }
      }
    }
  }

  function renderTrainBomIndex(indexRows) {
    const grid = $('trainBomIndexGrid');
    if (!grid) return;
    if (!indexRows || !indexRows.length) {
      grid.innerHTML = '<p class="hint">核对共享 BOM 后自动展示完整 1–50 车匹配索引。</p>';
      return;
    }
    grid.innerHTML = indexRows.map(item => (
      `<div class="train-idx-item ${item.is_flange ? 'flange' : ''}">`
      + `<strong>${esc(item.train_label)}</strong><span>${esc(item.expected_profile)}</span></div>`
    )).join('');
  }

  function renderBomRemarks() {
    const list = $('bomRemarkList');
    const summary = $('bomRemarkSummary');
    if (!list || !summary) return;
    const bySheet = state.bomInfo?.remark_audit?.by_sheet || {};
    const sheets = Object.keys(bySheet);
    if (!sheets.length) {
      summary.textContent = '查看 BOM 备注高亮审查（厂家自带 / 删除 / 0数量 / 变更）';
      list.innerHTML = '<p class="hint">核对共享 BOM 后展示备注高亮明细（完整保留，不做静默删除）。</p>';
      return;
    }
    const selSheet = $('remarkSheetFilter').value && bySheet[$('remarkSheetFilter').value]
      ? $('remarkSheetFilter').value
      : sheets[0];
    const entry = bySheet[selSheet];
    const fl = entry.flags || {};
    summary.textContent = `查看 BOM 备注高亮审查（厂家自带 ${fl.vendor_supplied || 0} · 删除 ${fl.delete_marked || 0} · 0数量 ${fl.qty_zero || 0} · 变更 ${fl.changed_or_added || 0}）`;

    const flagMode = $('remarkFlagFilter').value;
    const rows = (entry.rows || []).filter(r => {
      const rFlags = r.flags || [];
      if (flagMode === 'key') {
        return rFlags.some(f => ['vendor_supplied', 'delete_marked', 'qty_zero', 'changed_or_added'].includes(f));
      }
      if (flagMode === 'all') return true;
      return rFlags.includes(flagMode);
    });
    if (!rows.length) {
      list.innerHTML = '<p class="hint">当前筛选条件下无匹配的备注行。</p>';
      return;
    }
    list.innerHTML = rows.slice(0, 100).map(r => (
      `<div class="remark-row level-${esc(r.highlight_level || 'note')}">`
      + `<div class="remark-row-top">`
      + `<span><strong>${esc(r.name)}</strong> <small class="hint" style="display:inline">${esc(r.code || '')} · 第${r.row}行 · ${r.qty ?? ''}${esc(r.unit || '')}</small></span>`
      + `<span class="proc-tag ${r.outbound_included ? 'tag-mat' : 'tag-other'}">${esc(r.outbound_policy_label || '')}</span>`
      + `</div>`
      + `<div>${(r.labels || []).map(lb => `<span class="proc-tag tag-bom">${esc(lb)}</span>`).join(' ')} <span class="hint" style="display:inline">${esc(r.remark)}</span></div>`
      + `</div>`
    )).join('');
  }

  function renderBomInfo(info) {
    state.bomInfo = info;
    if (!info) {
      $('sharedBomInfo').textContent = '尚未核对 BOM 文件；选定后点击「核对并应用 BOM」查看包含的标段工作表。';
      renderTrainBomIndex([]);
      if ($('remarkSheetFilter')) $('remarkSheetFilter').innerHTML = '';
      renderBomRemarks();
      updateBadges();
      return;
    }
    const chips = (info.sheets || [])
      .map(s => `<span class="bom-chip">${esc(s.name)} · ${s.l3_count} 道工序包</span>`)
      .join('');
    $('sharedBomInfo').innerHTML = `${chips}<span>规则：${esc(info.index_rule)}</span>`;
    renderTrainBomIndex(info.train_bom_index || []);
    const sheets = Object.keys(info.remark_audit?.by_sheet || {});
    if ($('remarkSheetFilter')) {
      $('remarkSheetFilter').innerHTML = sheets.map(s => `<option value="${esc(s)}">${esc(s)}</option>`).join('');
    }
    renderBomRemarks();
    updateBadges();
  }

  async function inspectBom(silent = false) {
    const sel = $('sharedBomSelect').value;
    const mode = sel === 'builtin_demo' ? 'builtin_demo' : 'custom';
    const path = $('sharedBomPath').value.trim();
    if (mode !== 'builtin_demo' && !path) {
      if (!silent) throw new Error('请先选择或填写共享 BOM 文件路径（.xlsx）');
      return;
    }
    try {
      const info = await api('daily/inspect-bom', { source_mode: mode, bom_path: path });
      renderBomInfo(info);
      syncSharedBomToSlots(!silent);
      if (!silent) {
        status(`已核对共享 BOM（${info.sheets.map(s => s.name).join('、')}），请继续载入 A / B 两列车计划。`);
      }
    } catch (e) {
      renderBomInfo(null);
      if (!silent) throw e;
    }
  }

  function populateLocalPresets() {
    const local = state.presets.local_sources || { bom_files: [], plan_files: [] };
    const real = state.presets.defaults.real_sources || {};

    // Shared BOM dropdown
    const bomOpts = [];
    const seenBom = new Set();
    for (const f of local.bom_files || []) {
      seenBom.add(f.path);
      bomOpts.push(`<option value="${esc(f.path)}">${esc(f.group)} · ${esc(f.name)}</option>`);
    }
    if (real.bom?.exists && real.bom.path && !seenBom.has(real.bom.path)) {
      bomOpts.push(`<option value="${esc(real.bom.path)}">已探测 BOM · ${esc(real.bom.path.split(/[\\/]/).pop())}</option>`);
    }
    bomOpts.push('<option value="builtin_demo">内置演示 BOM（用于无文件演示）</option>');
    bomOpts.push('<option value="custom">自定义路径 / 浏览本机…</option>');
    $('sharedBomSelect').innerHTML = bomOpts.join('');

    const defaultBom = (local.bom_files && local.bom_files[0]?.path) || (real.bom?.exists ? real.bom.path : '') || '';
    if (defaultBom) {
      $('sharedBomSelect').value = defaultBom;
      $('sharedBomPath').value = defaultBom;
    } else {
      $('sharedBomSelect').value = 'builtin_demo';
      $('sharedBomPath').value = '';
    }
  }

  function planPresetOptionsHtml() {
    const local = state.presets.local_sources || { plan_files: [] };
    const real = state.presets.defaults.real_sources || {};
    const opts = ['<option value="">— 选择本机已有计划文件 —</option>'];
    const seen = new Set();
    for (const f of local.plan_files || []) {
      seen.add(f.path);
      opts.push(`<option value="${esc(f.path)}">${esc(f.group)} · ${esc(f.name)}</option>`);
    }
    if (real.plan?.exists && real.plan.path && !seen.has(real.plan.path)) {
      opts.push(`<option value="${esc(real.plan.path)}">已探测计划 · ${esc(real.plan.path.split(/[\\/]/).pop())}</option>`);
    }
    return opts.join('');
  }

  function buildImportCard(slot) {
    const card = document.createElement('section');
    card.className = 'train-import-card';
    card.id = `train${slot}`;
    card.innerHTML = `
      <div class="train-card-head">
        <h3>${slot} 列车 · 计划表导入</h3>
        <span id="autoBomBadge${slot}" class="badge badge-idle"></span>
      </div>
      <div class="fields">
        <label>车号（1–99）
          <input id="trainId${slot}" value="${slot === 'A' ? '06' : '07'}" maxlength="40">
        </label>
        <label>数据来源
          <select id="mode${slot}">
            <option value="custom">自定义计划与BOM</option>
            <option value="real">已探测的01车来源</option>
            <option value="builtin_demo">内置演示样例</option>
          </select>
        </label>
      </div>
      <div id="planSourceFields${slot}">
        <label>本机计划文件快捷选择
          <select id="planPreset${slot}">${planPresetOptionsHtml()}</select>
        </label>
        <div class="path-with-btn">
          <label>计划文件 .xlsx
            <input id="plan${slot}" placeholder="选择上方文件，或填本机路径">
          </label>
          <button id="browsePlan${slot}" type="button">浏览…</button>
        </div>
      </div>
      <label>计划工作表
        <select id="sheet${slot}">
          <option value="">自动选择首个有效表</option>
        </select>
      </label>
      <div class="batch-row">
        <label class="grow">检修批次
          <select id="batch${slot}" aria-label="${slot} 列检修批次">
            <option value="">载入后读取本车批次</option>
          </select>
        </label>
        <button id="newBatch${slot}" type="button" class="btn-ghost" title="本次检修使用新批次，便于与历史批次区分">＋ 新建本次检修</button>
      </div>
      <div class="row">
        <button class="load primary" id="load${slot}" type="button">载入${slot}列计划与BOM</button>
        <button class="btn-alert" id="reconcileBtn${slot}" type="button" disabled>⚠ 双向差异核对 (0)</button>
      </div>
      <p id="sourceNote${slot}" class="source-note">尚未载入；选定计划表后点击「载入${slot}列计划与BOM」。</p>
    `;
    $('trains').append(card);
    for(const selector of ['.path-with-btn','#planSourceFields'+slot,'#sheet'+slot,'#mode'+slot,'#newBatch'+slot]){
      const el=card.querySelector(selector);
      if(el) (el.closest('label')||el).style.display='none';
    }
    $(`load${slot}`).textContent='载入'+slot+'列已启用资料';
    $(`sourceNote${slot}`).textContent='按车号和批次从资料库载入。新批次请在基础信息域启用。';
    $(`reconcileBtn${slot}`).onclick=()=>location.assign('/library');

    $(`load${slot}`).onclick = () => run(() => load(slot));

    $(`browsePlan${slot}`).onclick = () => run(() => browseFile('plan', slot));
    $(`newBatch${slot}`).onclick = () => {
      const sel = $(`batch${slot}`);
      sel.dataset.mode = sel.dataset.mode === 'new' ? '' : 'new';
      if (sel.dataset.mode === 'new') {
        sel.innerHTML = '<option value="">本次检修 · 新批次（载入时创建）</option>';
        $(`sourceNote${slot}`).textContent = '已选择“新建本次检修批次”，载入时会创建独立批次（不会覆盖历史批次）。';
        $(`sourceNote${slot}`).className = 'source-note';
        status(`${slot} 列将使用新建的本次检修批次载入。`);
      } else {
        loadBatches(slot).catch(e => status(`读取批次失败：${e.message}`, true));
      }
    };

    $(`planPreset${slot}`).onchange = () => {
      const val = $(`planPreset${slot}`).value;
      if (!val) return;
      $(`mode${slot}`).value = 'custom';
      $(`plan${slot}`).value = val;
      $(`sheet${slot}`).innerHTML = '<option value="">自动选择首个有效表</option>';
      syncSharedBomToSlots(false);
      staleSource(slot);
    };

    $(`mode${slot}`).onchange = () => {
      const mode = $(`mode${slot}`).value;
      const src = state.presets.defaults.real_sources;
      if (mode === 'real') {
        $(`plan${slot}`).value = src.plan?.path || '';
        if (!$('separateBomBox').open && $('sharedBomPath').value.trim()) {
          $(`bom${slot}`).value = $('sharedBomPath').value.trim();
        } else {
          $(`bom${slot}`).value = src.bom?.path || '';
        }
      } else if (mode === 'custom') {
        syncSharedBomToSlots(false);
      }
      $(`planSourceFields${slot}`).hidden = mode === 'builtin_demo';
      $(`sheet${slot}`).value = '';
      $(`bomSheet${slot}`).value = '';
      staleSource(slot);
      updateAutoBomBadge(slot);
    };

    $(`plan${slot}`).addEventListener('change', () => {
      $(`sheet${slot}`).innerHTML = '<option value="">自动选择首个有效表</option>';
      staleSource(slot);
    });
    $(`sheet${slot}`).addEventListener('change', () => staleSource(slot));
    $(`bom${slot}`).addEventListener('change', () => {
      $(`bomSheet${slot}`).innerHTML = '<option value="">按此列车自动匹配</option>';
      staleSource(slot);
    });
    $(`bomSheet${slot}`).addEventListener('change', () => staleSource(slot));
    $(`trainId${slot}`).oninput = () => {
      $(`bomSheet${slot}`).value = '';
      $(`batch${slot}`).innerHTML = '<option value="">载入后读取本车批次</option>';
      staleSource(slot);
      updateAutoBomBadge(slot);
      const tid = normTrainId($(`trainId${slot}`).value);
      if (/^\d{2}$/.test(tid)) loadBatches(slot).catch(() => {});
    };
    $(`trainId${slot}`).addEventListener('change', () => {
      loadBatches(slot).catch(() => {});
    });
    $(`batch${slot}`).onchange = () => {
      if ($(`batch${slot}`).dataset.mode !== 'new') staleSource(slot);
    };

    const active = state.library.bindings.find(x => x.train_id === normTrainId($(`trainId${slot}`).value));
    if(active){
      $(`mode${slot}`).value='custom';
      $(`plan${slot}`).value=active.plan_path;
      $(`bom${slot}`).value=active.bom_path;
      $(`sheet${slot}`).innerHTML='<option>'+esc(active.plan_sheet)+'</option>';
    }
    updateAutoBomBadge(slot);
  }

  function buildPickPanel(slot) {
    const panel = document.createElement('section');
    panel.className = 'pick-panel';
    panel.id = `pickCol${slot}`;
    panel.innerHTML = `
      <div class="pick-panel-head">
        <h3 id="pickTitle${slot}">${slot} 列车 · 今日工序挑选</h3>
        <span id="pickCountBadge${slot}" class="badge badge-idle">已选 0 道</span>
      </div>
      <div class="day-import-bar">
        <label class="day-select">参考检修日
          <select id="day${slot}" disabled><option value="">载入后选择</option></select>
        </label>
        <button id="pickDay${slot}" type="button" disabled>加入全部建议</button>
        <label class="inline-check">
          <input id="pickOnlyMaterial${slot}" type="checkbox">
          <span>仅建议发料工序</span>
        </label>
        <button id="clearSel${slot}" type="button" class="btn-ghost" disabled>清空本列</button>
      </div>
      <section class="suggestion-box" aria-label="当日建议工序">
        <div class="selected-box-head"><strong>当日建议工序</strong><span id="suggestionCount${slot}" class="hint"></span></div>
        <p class="hint">依据所选参考检修日推荐；加入后从此处移除，移出今日安排后重新显示。已完成或被占用的车厢不重复推荐。</p>
        <div id="suggestions${slot}" class="suggestion-list"><p class="hint">载入计划后显示当日建议。</p></div>
      </section>
      <div class="selected-box">
        <div class="selected-box-head">
          <span>今日已选排程清单（直接设置车厢 / 时段 / 送货点）</span>
          <span id="selectedSub${slot}" class="hint"></span>
        </div>
        <div id="selected${slot}" class="selected-list">
          <p class="hint">尚未选择今日工序；可加入上方建议，或从下方候选库勾选。</p>
        </div>
      </div>
      <div class="catalog-box">
        <div class="catalog-filters">
          <label>工序分类
            <select id="filter${slot}">
              <option value="material">正向发料工序</option>
              <option value="plan">全部计划工序</option>
              <option value="bom">BOM 工序 / 物料包</option>
              <option value="all">全部工序</option>
              <option value="selected">仅看已选</option>
            </select>
          </label>
          <label>作业区筛选
            <select id="regionFilter${slot}">
              <option value="">全部作业区</option>
            </select>
          </label>
          <label>查找工序
            <input type="search" id="search${slot}" placeholder="名称、分支或编码">
          </label>
        </div>
        <div class="catalog" id="catalog${slot}">
          <p class="hint">载入 ${slot} 列计划后显示候选工序。</p>
        </div>
      </div>
    `;
    $('pickGrid').append(panel);

    $(`day${slot}`).onchange = () => { renderSuggestions(slot); invalidate(); };
    $(`pickOnlyMaterial${slot}`).onchange = () => renderSuggestions(slot);
    $(`clearSel${slot}`).onclick = () => {
      const t = state.trains[slot];
      if (!t.loaded) return;
      t.selections = {};
      renderPickSlot(slot);
      invalidate();
      status(`已清空 ${slot} 列已选工序。`);
    };

    $(`pickDay${slot}`).onclick = () => {
      const t = state.trains[slot];
      if (!t.loaded) return;
      const suggestions = daySuggestions(slot).filter(item => !item.reason);
      for (const item of suggestions) t.selections[item.process.process_id] = item.selection;
      renderPickSlot(slot);
      invalidate();
      status(`已向 ${slot} 列今日安排加入 ${suggestions.length} 道建议工序，保留原有手动安排。`);
    };

    for (const id of ['filter', 'regionFilter', 'search']) {
      $(`${id}${slot}`).addEventListener('input', () => renderCatalog(slot));
    }
  }

  function staleSource(slot) {
    state.trains[slot] = {
      loaded: null,
      selections: {},
      resolutions: { plan_unmapped: {}, bom_unscheduled: {} },
      batchId: state.trains[slot]?.batchId || '',
      batchLabel: state.trains[slot]?.batchLabel || '',
    };
    $(`train${slot}`)?.classList.remove('loaded');
    if ($(`reconcileBtn${slot}`)) {
      $(`reconcileBtn${slot}`).disabled = true;
      $(`reconcileBtn${slot}`).textContent = '⚠ 双向差异核对 (0)';
      $(`reconcileBtn${slot}`).className = 'btn-alert';
    }
    $(`sourceNote${slot}`).textContent = '来源已调整，请点击「载入」使其生效。';
    $(`sourceNote${slot}`).className = 'source-note';
    $(`pickTitle${slot}`).textContent = `${slot} 列车 · 今日工序挑选`;
    $(`pickCountBadge${slot}`).textContent = '已选 0 道';
    $(`pickCountBadge${slot}`).className = 'badge badge-idle';
    $(`selected${slot}`).innerHTML = '<p class="hint">重新载入后可挑选今日工序。</p>';
    $(`catalog${slot}`).innerHTML = '<p class="hint">重新载入后显示候选工序。</p>';
    $(`suggestions${slot}`).innerHTML = '<p class="hint">重新载入后显示当日建议。</p>';
    $(`suggestionCount${slot}`).textContent = '';
    $(`day${slot}`).disabled = true;
    $(`pickDay${slot}`).disabled = true;
    $(`clearSel${slot}`).disabled = true;
    invalidate();
  }

  function install(slot, value, selections = {}) {
    const res = structuredClone(value.reconciliation_resolutions || { plan_unmapped: {}, bom_unscheduled: {} });
    res.plan_unmapped = res.plan_unmapped || {};
    res.bom_unscheduled = res.bom_unscheduled || {};
    state.trains[slot] = {
      loaded: value,
      selections,
      resolutions: res,
      batchId: value.batch_id || '',
      batchLabel: value.batch_label || '',
    };
    $(`train${slot}`)?.classList.add('loaded');
    $(`planSourceFields${slot}`).hidden = value.source_mode === 'builtin_demo';

    const recBtn = $(`reconcileBtn${slot}`);
    if (recBtn) {
      const unresolved = Number(value.reconciliation?.unresolved_alert_count || 0);
      recBtn.disabled = false;
      recBtn.textContent = unresolved > 0 ? `⚠ 双向差异核对 (${unresolved})` : '✓ 双向核对已清零 (0)';
      recBtn.className = unresolved > 0 ? 'btn-alert' : 'btn-alert clean';
    }

    $(`sheet${slot}`).innerHTML = '<option value="">自动选择首个有效表</option>'
      + value.plan_sheets.map(s => `<option ${s === value.plan_sheet ? 'selected' : ''}>${esc(s)}</option>`).join('');
    $(`bomSheet${slot}`).innerHTML = '<option value="">按此列车自动匹配</option>'
      + value.bom_sheets.map(s => `<option ${value.bom_confirmed && s === value.bom_sheet ? 'selected' : ''}>${esc(s)}</option>`).join('');
    $(`day${slot}`).innerHTML = value.days.map(d => `<option value="${d.index}">${esc(d.label)}${d.date_iso ? ` (${esc(d.date_iso)})` : ''}</option>`).join('');
    $(`day${slot}`).disabled = false;
    $(`pickDay${slot}`).disabled = false;
    $(`clearSel${slot}`).disabled = false;
    $(`trainId${slot}`).value = value.train_id;

    const warn = value.train_bom_profile?.warning ? ` ⚠ ${value.train_bom_profile.warning}` : '';
    $(`sourceNote${slot}`).textContent = `已载入：${value.plan_sheet} · ${value.bom_sheet} · 共 ${value.catalog.length} 项。${warn}`;
    $(`sourceNote${slot}`).className = 'source-note ok';

    // Populate region filter
    const regions = [...new Set(value.catalog.map(p => p.region).filter(Boolean))];
    $(`regionFilter${slot}`).innerHTML = '<option value="">全部作业区</option>'
      + regions.map(r => `<option value="${esc(r)}">${esc(r)}</option>`).join('');

    // Default filter: 'plan' for builtin_demo (so plan:5 shows immediately), 'material' for real/custom Excel
    const hasMaterial = value.catalog.some(p => p.source === 'plan' && p.category === 'material_delivery');
    $(`filter${slot}`).value = (value.source_mode === 'builtin_demo' || !hasMaterial) ? 'plan' : 'material';

    $(`pickTitle${slot}`).textContent = `${slot} 列车（${value.train_id}车 · ${value.plan_sheet}）· 今日工序挑选`;
    if (value.batch_label || value.batch_id) {
      const label = value.batch_label || value.batch_id;
      $(`sourceNote${slot}`).textContent += ` 批次：${label}。`;
    }
    renderPickSlot(slot);
    updateBadges();
    updateZeroRemainingHint();
  }

  function updateZeroRemainingHint() {
    if (new URLSearchParams(location.search).get('backlog_task')) return;
    const zeroSlots = [];
    for (const slot of ['A', 'B']) {
      const loaded = state.trains[slot]?.loaded;
      if (!loaded || loaded.source_mode === 'builtin_demo') continue;
      const planProcs = (loaded.catalog || []).filter(p => p.source === 'plan');
      if (planProcs.length && !planProcs.some(p => ((p.available_cars || p.remaining_cars || []).length > 0))) {
        zeroSlots.push(`${slot}列（${loaded.train_id}车）`);
      }
    }
    const box = $('backlogBanner');
    if (!box) return;
    if (zeroSlots.length) {
      box.hidden = false;
      box.className = 'backlog-banner info';
      box.innerHTML = `${esc(zeroSlots.join('、'))} 当前启用批次的计划工序均已全部完成或被既有确认安排占用（剩余可排车厢为 0）。请前往 <a href="/library" style="font-weight:600;text-decoration:underline">资料库</a> 启用新检修批次，或在 <a href="/completion-review" style="font-weight:600;text-decoration:underline">完成回顾</a> 撤回既有安排。`;
    } else if (!box.textContent.includes('待办')) {
      box.hidden = true;
      box.textContent = '';
    }
  }

  function syncBatchSelect(slot, batchId, label = '') {
    const sel = $(`batch${slot}`);
    if (!sel) return;
    sel.dataset.mode = '';
    const text = String(batchId || '');
    if (!text) {
      sel.innerHTML = '<option value="">沿用本车活动批次（默认）</option>';
      sel.value = '';
      return;
    }
    if (![...sel.options].some(o => o.value === text)) {
      const opt = document.createElement('option');
      opt.value = text;
      opt.textContent = label || text;
      sel.append(opt);
    }
    sel.value = text;
  }

  async function loadBatches(slot, silent = true) {
    const trainId = normTrainId($(`trainId${slot}`).value);
    const sel = $(`batch${slot}`);
    if (!trainId) {
      sel.innerHTML = '<option value="">先填写车号</option>';
      return;
    }
    if (sel.dataset.mode === 'new') return;
    try {
      const value = await apiRaw('backlog/batches', { train_id: trainId });
      const batches = Array.isArray(value.batches) ? value.batches : [];
      const keep = sel.value;
      sel.innerHTML = '<option value="">沿用本车活动批次（默认）</option>'
        + batches.map(b => `<option value="${esc(b.batch_id)}" ${b.status === 'active' ? 'data-active="1"' : ''}>${esc(b.label || b.batch_id)}${b.status === 'active' ? ' · 进行中' : ''}</option>`).join('');
      const active = batches.find(b => b.status === 'active');
      if (keep && batches.some(b => b.batch_id === keep)) sel.value = keep;
      else if (active) sel.value = '';
      if (!silent) status(`${trainId} 车共 ${batches.length} 个检修批次${active ? `（当前：${active.label || active.batch_id}）` : ''}。`);
    } catch (e) {
      sel.innerHTML = '<option value="">批次读取失败（仍可载入）</option>';
      if (!silent) throw e;
    }
  }

  async function load(slot, keepSelections = false, customResolutions = null, sourceOverrides = null) {
    const mode = $(`mode${slot}`).value;
    if (mode !== 'builtin_demo' && !$('separateBomBox').open && $('sharedBomPath').value.trim()) {
      $(`bom${slot}`).value = $('sharedBomPath').value.trim();
    }
    const prevSelections = keepSelections ? structuredClone(state.trains[slot].selections || {}) : {};
    const resolutions = customResolutions || { plan_unmapped: {}, bom_unscheduled: {} };
    const batchSelect = $(`batch${slot}`);
    const isNewBatch = batchSelect.dataset.mode === 'new';
    const prevBatch = { batchId: state.trains[slot]?.batchId || '', batchLabel: state.trains[slot]?.batchLabel || '' };
    status(`正在载入 ${slot} 列计划与 BOM…`);
    state.trains[slot] = { loaded: null, selections: {}, resolutions, ...prevBatch };
    invalidate();
    const binding = state.library.bindings.find(x => x.train_id === normTrainId($(`trainId${slot}`).value) && (!batchSelect.value || batchSelect.value === x.batch_id));
    if(mode!=='builtin_demo' && !binding) throw new Error('该车尚无启用资料，请在基础信息域上传并启用。');
    const value = await api('daily/load', {
      slot,
      train_id: $(`trainId${slot}`).value,
      source_mode: mode,
      plan_path: $(`plan${slot}`).value,
      bom_path: $(`bom${slot}`).value,
      plan_sheet: $(`sheet${slot}`).value,
      bom_sheet: $(`bomSheet${slot}`).value,
      reconciliation_resolutions: resolutions,
      ...(isNewBatch ? { new_batch: true } : (batchSelect.value ? { batch_id: batchSelect.value } : {})),
      ...(mode==='builtin_demo'?{}:binding),
      ...(sourceOverrides || {}),
    });
    const validIds = new Set(value.catalog.map(p => p.process_id));
    const filteredSelections = Object.fromEntries(
      Object.entries(prevSelections).filter(([pid]) => validIds.has(pid))
    );
    install(slot, value, filteredSelections);
    if(mode!=='builtin_demo') state.trains[slot].resolutions=value.reconciliation_resolutions||{};
    await loadBatches(slot, true);
    syncBatchSelect(slot, value.batch_id || '', value.batch_label || '');
    const batchText = value.batch_label || value.batch_id ? `（批次：${value.batch_label || value.batch_id}）` : '';
    status(`${slot} 列已载入（${value.plan_sheet} → ${value.bom_sheet}）${batchText}。请在步骤 ③ 挑选今日工序；两列均载入后可收起资料导入区。`);
  }

  function openReconcileDialog(slot) {
    const t = state.trains[slot];
    if (!t.loaded) return;
    state.activeReconcileSlot = slot;
    const rec = t.loaded.reconciliation || {};
    const bomGroups = rec.bom_unscheduled_groups || [];
    const planUnmapped = rec.plan_unmapped_items || [];
    const l3Targets = rec.available_bom_l3_targets || [];
    const schedProcs = rec.available_scheduled_processes || [];
    const sheetName = t.loaded.plan_sheet;
    const res = t.resolutions || { plan_unmapped: {}, bom_unscheduled: {} };

    $('reconcileDialogSub').textContent = `${slot}列（${t.loaded.train_id}车 · ${sheetName} ↔ ${t.loaded.bom_sheet}）：未处理 ${rec.unresolved_alert_count || 0} 项。`;
    const body = $('reconcileDialogBody');
    body.replaceChildren();

    const gBox = document.createElement('div');
    gBox.className = 'reconcile-group';
    gBox.innerHTML = `<strong>1. BOM 独立物料包（计划未单列，共 ${bomGroups.length} 项）</strong>`;
    if (!bomGroups.length) {
      gBox.innerHTML += '<p class="hint">无未排程的 BOM 独立物料包。</p>';
    } else {
      for (const g of bomGroups) {
        const cur = (res.bom_unscheduled || {})[g.group_key] || {};
        const item = document.createElement('div');
        item.className = 'reconcile-item';
        item.dataset.bomGroup = g.group_key;
        const procOpts = ['<option value="">选择并入目标工序…</option>']
          .concat(schedProcs.map(p => `<option value="${esc(p.process_name)}" ${cur.target_process_name === p.process_name ? 'selected' : ''}>${esc(p.process_name)} (${esc(p.region_title || '')})</option>`))
          .join('');
        item.innerHTML = `
          <div><strong>${esc(g.group_name)}</strong> <small class="hint" style="display:inline">${esc(g.reason_label || '')} · ${(g.nodes || []).length} 子件</small></div>
          <div class="reconcile-item-row">
            <select class="rec-bom-action">
              <option value="" ${!cur.action ? 'selected' : ''}>暂不处理</option>
              <option value="merge_into_process" ${cur.action === 'merge_into_process' ? 'selected' : ''}>并入已排工序一起发料</option>
            </select>
            <select class="rec-bom-target">${procOpts}</select>
          </div>
        `;
        gBox.append(item);
      }
    }
    body.append(gBox);

    const pBox = document.createElement('div');
    pBox.className = 'reconcile-group';
    pBox.innerHTML = `<strong>2. 计划已排程但未绑 BOM（共 ${planUnmapped.length} 项）</strong>`;
    if (!planUnmapped.length) {
      pBox.innerHTML += '<p class="hint">全部计划工序均已对齐 BOM 或已分类。</p>';
    } else {
      const l3OptsBase = l3Targets.map(n => `<option value="${esc(n.l2_code)}::${esc(n.code)}">${esc(n.l2_name)} → ${esc(n.name)} (${esc(n.code)})</option>`).join('');
      for (const it of planUnmapped) {
        const fullKey = `${sheetName}:${it.row}`;
        const cur = (res.plan_unmapped || {})[fullKey] || (res.plan_unmapped || {})[String(it.row)] || {};
        const item = document.createElement('div');
        item.className = 'reconcile-item';
        item.dataset.planKey = fullKey;
        item.innerHTML = `
          <div><strong>${esc(it.process_name)}</strong> <small class="hint" style="display:inline">第${it.row}行 · ${esc(it.region_title || '')} · ${esc(it.reason || '')}</small></div>
          <div class="reconcile-item-row">
            <select class="rec-plan-action">
              <option value="" ${!cur.action ? 'selected' : ''}>暂不处理</option>
              <option value="confirm_non_material" ${cur.action === 'confirm_non_material' ? 'selected' : ''}>确认为非发料 / 委外</option>
              <option value="bind_bom_node" ${cur.action === 'bind_bom_node' ? 'selected' : ''}>绑定到指定 BOM 节点</option>
            </select>
            <select class="rec-plan-target"><option value="">选择目标 BOM 节点…</option>${l3OptsBase}</select>
          </div>
        `;
        if (cur.action === 'bind_bom_node' && cur.l2_code && cur.target_code) {
          item.querySelector('.rec-plan-target').value = `${cur.l2_code}::${cur.target_code}`;
        }
        pBox.append(item);
      }
    }
    body.append(pBox);
    $('reconcileDialog').showModal();
  }

  async function browseFile(kind, slot = null) {
    const res = await api('pick-file', { kind });
    if (!res.supported) {
      status(res.message || '当前环境不支持文件窗口，请使用快捷下拉或手动填写路径。', true);
      return;
    }
    if (res.cancelled || !res.path) return;
    if (kind === 'bom') {
      $('sharedBomSelect').value = 'custom';
      $('sharedBomPath').value = res.path;
      await inspectBom(false);
    } else if (slot) {
      $(`mode${slot}`).value = 'custom';
      $(`planSourceFields${slot}`).hidden = false;
      $(`planPreset${slot}`).value = '';
      $(`plan${slot}`).value = res.path;
      $(`sheet${slot}`).innerHTML = '<option value="">自动选择首个有效表</option>';
      syncSharedBomToSlots(false);
      staleSource(slot);
      status(`已选择 ${slot} 列计划文件：${res.path}，请点击「载入${slot}列计划与BOM」。`);
    }
  }

  const hours = n => [1, 2, 3, 4, 5, 6, 7, 8].map(
    h => `<option value="${h}" ${h === n ? 'selected' : ''}>H${h} · ${h <= 4 ? '上午' : '下午'}</option>`
  ).join('');

  function bindSelectionControls(form, chosen, slot, sourceTag) {
    form.onchange = () => {
      chosen.cars = [...form.querySelectorAll('[data-car]:checked')].map(c => Number(c.dataset.car));
      chosen.start_hour = Number(form.querySelector('.start').value);
      chosen.end_hour = Number(form.querySelector('.end').value);
      chosen.delivery_name = form.querySelector('.dest').value;
      if (sourceTag === 'selected') renderCatalog(slot);
      else renderSelected(slot);
      invalidate();
    };
    form.querySelector('.dest').oninput = () => {
      chosen.delivery_name = form.querySelector('.dest').value;
      if (sourceTag === 'selected') {
        const other = $(`catalog${slot}`)?.querySelector(`[data-process-id="${CSS.escape(chosen.process_id)}"] .dest`);
        if (other) other.value = chosen.delivery_name;
      } else {
        const other = $(`selected${slot}`)?.querySelector(`[data-process-id="${CSS.escape(chosen.process_id)}"] .dest`);
        if (other) other.value = chosen.delivery_name;
      }
      invalidate();
    };
  }

  function renderSelected(slot) {
    const t = state.trains[slot];
    const box = $(`selected${slot}`);
    const ids = Object.keys(t.selections);
    $(`pickCountBadge${slot}`).textContent = `已选 ${ids.length} 道`;
    $(`pickCountBadge${slot}`).className = `badge ${ids.length ? 'badge-ok' : 'badge-idle'}`;
    $(`selectedSub${slot}`).textContent = ids.length ? `今日已选 ${ids.length} 道工序` : '';
    box.replaceChildren();
    if (!t.loaded) {
      box.innerHTML = '<p class="hint">载入计划后在此集中管理今日已选工序。</p>';
      return;
    }
    if (!ids.length) {
      box.innerHTML = '<p class="hint">尚未选择今日工序；可加入上方建议，或从下方候选库勾选。</p>';
      return;
    }
    const byId = Object.fromEntries(t.loaded.catalog.map(p => [p.process_id, p]));
    for (const pid of ids) {
      const chosen = t.selections[pid];
      const p = byId[pid] || { name: pid, region: '', source: 'plan' };
      const previewLines = Array.isArray(p.outbound_bom_preview) ? p.outbound_bom_preview : [];
      const lineCount = Number(p.outbound_bom_line_count || previewLines.length || 0);
      const vendorCount = Number(p.vendor_excluded_count || 0);
      const mergedList = Array.isArray(p.merged_bom_packages) ? p.merged_bom_packages : [];
      const mergedCount = Array.isArray(p.merged_bom_packages) ? mergedList.length : Number(p.merged_bom_packages || 0);
      const showBomDetail = lineCount > 0 || vendorCount > 0 || mergedCount > 0;
      const card = document.createElement('div');
      card.className = 'sel-card';
      card.dataset.processId = pid;
      card.innerHTML = `
        <div class="sel-card-top">
          <div>
            <strong>${esc(p.name)}</strong>
            ${p.region ? `<span class="proc-tag tag-zone">${esc(p.region)}</span>` : ''}
            ${p.tier_label ? `<span class="proc-tag">${esc(p.tier_label)}</span>` : ''}
          </div>
          <button type="button" class="btn-remove">移出</button>
        </div>
        <div class="sel-card-controls">
          <div class="car-pills">
            ${[1, 2, 3, 4, 5, 6].map(n => `<label class="car-pill"><input type="checkbox" data-car="${n}" ${chosen.cars.includes(n) ? 'checked' : ''}>${n}厢</label>`).join('')}
          </div>
          <div class="sel-time-row">
            <select class="start" aria-label="开始时段">${hours(chosen.start_hour)}</select>
            <select class="end" aria-label="结束时段">${hours(chosen.end_hour)}</select>
            <input class="dest" list="mapNames" value="${esc(chosen.delivery_name)}" placeholder="留空按作业区自动匹配">
          </div>
        </div>
        ${showBomDetail ? `
          <details class="sel-bom-details">
            <summary>发料明细（${lineCount} 项出库${vendorCount ? ` · 含委外排除 ${vendorCount} 项` : ''}${mergedCount ? ` · 已并入 ${mergedCount} 个独立包` : ''}）</summary>
            <ul>
              ${mergedList.length ? `<li>已并入独立 BOM 包：${esc(mergedList.join('、'))}</li>` : ''}
              ${previewLines.length ? previewLines.map(item => `<li>${esc(item)}</li>`).join('') : (!mergedList.length ? '<li>已关联出库规则（无预览条目）</li>' : '')}
            </ul>
          </details>
        ` : ''}
      `;
      card.querySelector('.btn-remove').onclick = () => {
        delete t.selections[pid];
        renderPickSlot(slot);
        invalidate();
      };
      bindSelectionControls(card, chosen, slot, 'selected');
      box.append(card);
    }
  }

  function renderCatalog(slot) {
    const t = state.trains[slot];
    if (!t.loaded) return;
    const filter = $(`filter${slot}`).value;
    const region = $(`regionFilter${slot}`).value;
    const search = $(`search${slot}`).value.trim().toLowerCase();

    const list = t.loaded.catalog.filter(p => {
      if (filter === 'material') {
        if (!(p.source === 'plan' && p.category === 'material_delivery')) return false;
      } else if (filter === 'selected') {
        if (!t.selections[p.process_id]) return false;
      } else if (filter !== 'all' && p.source !== filter) {
        return false;
      }
      if (region && p.region !== region) return false;
      if (search && !`${p.name} ${p.branch || ''} ${p.code || ''} ${p.region || ''}`.toLowerCase().includes(search)) {
        return false;
      }
      return true;
    });

    const box = $(`catalog${slot}`);
    box.replaceChildren();
    if (!list.length) {
      box.innerHTML = '<p class="hint">当前筛选下没有符合条件的工序；可切换「全部计划工序」或清空搜索词。</p>';
      return;
    }

    for (const p of list) {
      const chosen = t.selections[p.process_id];
      const el = document.createElement('div');
      el.className = 'process';
      el.dataset.processId = p.process_id;

      const tagCls = p.source === 'bom'
        ? 'tag-bom'
        : (p.category === 'material_delivery' ? 'tag-mat' : 'tag-other');
      const tagText = p.source === 'bom' ? 'BOM物料包' : (p.category_label || '待匹配');
      const subText = p.source === 'plan'
        ? `计划第${p.row}行`
        : `${p.branch || ''} · ${p.code || ''} · BOM第${p.row}行`;
      const scope = Array.isArray(p.scope_cars) ? p.scope_cars : [];
      const remain = Array.isArray(p.remaining_cars) ? p.remaining_cars : [];
      const available = Array.isArray(p.available_cars) ? p.available_cars : remain;
      const unavailable = scope.length > 0 && available.length === 0 && !chosen;
      const scopeNote = remain.length
        ? `剩余 ${remain.join('/')} 厢${scope.length ? `（任务共 ${scope.length} 厢）` : ''}`
        : (scope.length ? '已全部完成' : '适用范围待核对');

      el.innerHTML = `
        <label>
          <input class="choose" type="checkbox" ${chosen ? 'checked' : ''} ${unavailable ? 'disabled' : ''} title="${unavailable ? '没有可排车厢；已完成或已被有效安排占用，请先回顾或撤回' : '选择本任务可排范围'}">
          <div>
            <span>${esc(p.name)}</span>
            <div class="proc-meta">
              <span class="proc-tag ${tagCls}">${esc(tagText)}</span>
              ${p.region ? `<span class="proc-tag tag-zone">${esc(p.region)}</span>` : ''}
              ${scopeNote ? `<span class="proc-tag tag-scope" title="该任务剩余可排车厢">${esc(scopeNote)}</span>` : ''}
              ${p.needs_review && p.task_id ? `<button type="button" class="btn-scope-fix" data-open-scope="${esc(p.task_id)}">核对范围</button>` : ''}
              <small class="hint" style="margin:0">${esc(subText)}</small>
            </div>
          </div>
        </label>
        ${p.needs_review && p.task_id ? renderInlineScopeForm(p) : ''}
      `;

      el.querySelector('.choose').onchange = e => {
        if (e.target.checked) {
          t.selections[p.process_id] = {
            process_id: p.process_id,
            cars: [...available],
            start_hour: 1,
            end_hour: 4,
            delivery_name: '',
          };
        } else {
          delete t.selections[p.process_id];
        }
        renderPickSlot(slot);
        invalidate();
      };

      if (chosen) {
        const form = document.createElement('div');
        form.className = 'settings';
        form.innerHTML = `
          <div class="cars">${[1, 2, 3, 4, 5, 6].map(n => `<label><input type="checkbox" data-car="${n}" ${chosen.cars.includes(n) ? 'checked' : ''}>${n}厢</label>`).join('')}</div>
          <div class="fields">
            <label>开始时段<select class="start">${hours(chosen.start_hour)}</select></label>
            <label>结束时段<select class="end">${hours(chosen.end_hour)}</select></label>
          </div>
          <label>送货点（留空按作业区自动匹配）<input class="dest" list="mapNames" value="${esc(chosen.delivery_name)}"></label>
        `;
        bindSelectionControls(form, chosen, slot, 'catalog');
        el.append(form);
      }
      box.append(el);
    }
    bindInlineScopeForms(box, slot);
  }

  function renderInlineScopeForm(p) {
    const defaultCars = Array.isArray(p.scope_cars) && p.scope_cars.length ? p.scope_cars : [1, 2, 3, 4, 5, 6];
    return `
      <form class="inline-scope-box" data-scope-task="${esc(p.task_id)}" hidden>
        <div class="inline-scope-cars">${[1, 2, 3, 4, 5, 6].map(c => `<label><input type="checkbox" name="car" value="${c}" ${defaultCars.includes(c) ? 'checked' : ''}>${c}厢</label>`).join('')}</div>
        <div class="inline-scope-row">
          <input type="text" name="reason" required value="计划核对确认适用车厢" placeholder="核对依据（必填）">
          <button type="submit" class="primary">确认适用范围</button>
        </div>
      </form>
    `;
  }

  function bindInlineScopeForms(container, slot) {
    if (!container) return;
    container.querySelectorAll('[data-open-scope]').forEach(btn => {
      btn.onclick = ev => {
        ev.preventDefault();
        ev.stopPropagation();
        const tid = btn.dataset.openScope;
        const form = container.querySelector(`form[data-scope-task="${tid}"]`);
        if (form) form.hidden = !form.hidden;
      };
    });
    container.querySelectorAll('form[data-scope-task]').forEach(form => {
      form.onsubmit = ev => {
        ev.preventDefault();
        const taskId = form.dataset.scopeTask;
        const cars = [...form.querySelectorAll('input[name="car"]:checked')].map(i => Number(i.value));
        const reason = form.querySelector('input[name="reason"]')?.value?.trim() || '';
        if (!cars.length) { status('请至少选择一个适用车厢（1–6 厢）。', true); return; }
        if (!reason) { status('请填写适用范围核对依据。', true); return; }
        run(async () => {
          await apiRaw('backlog/set-scope', { task_id: taskId, cars, reason });
          await load(slot, true);
          status(`${slot} 列工序适用车厢已确认并刷新。`);
        });
      };
    });
  }

  function renderPickSlot(slot) {
    renderSelected(slot);
    renderSuggestions(slot);
    renderCatalog(slot);
    renderTodayOverview();
    renderOrgCard();
  }

  function daySuggestions(slot) {
    const t = state.trains[slot];
    if (!t.loaded) return [];
    const day = Number($(`day${slot}`).value);
    const onlyMaterial = $(`pickOnlyMaterial${slot}`).checked;
    return t.loaded.catalog.flatMap(process => {
      if (process.source !== 'plan' || t.selections[process.process_id]) return [];
      if (onlyMaterial && process.category !== 'material_delivery') return [];
      const scopes = (process.schedule || []).filter(sc => sc.day_index <= day && sc.end_day_index >= day);
      if (!scopes.length) return [];
      const scope = process.scope_cars || [];
      const available = process.available_cars || process.remaining_cars || [];
      const original = [...new Set(scopes.flatMap(sc => sc.cars || []))];
      const cars = (original.length ? original : scope).filter(car => available.includes(car));
      const reason = process.needs_review || !scope.length ? '适用范围待核对，请先在待办池确认'
        : !cars.length ? '所涉车厢已完成或已排入有效计划' : '';
      const slices = scopes.flatMap(sc => sc.daily_slices || []).filter(sl => sl.day_index === day);
      const times = slices.length ? slices : scopes;
      return [{process, reason, selection: {process_id:process.process_id, cars,
        start_hour:Math.min(...times.map(sc => Number(sc.start_hour) || 1)),
        end_hour:Math.max(...times.map(sc => Number(sc.end_hour) || 8)), delivery_name:''}}];
    });
  }

  function renderSuggestions(slot) {
    const box = $(`suggestions${slot}`);
    if (!box) return;
    const rows = daySuggestions(slot);
    const available = rows.filter(row => !row.reason).length;
    $(`suggestionCount${slot}`).textContent = `${available} 道可加入${rows.length > available ? ` · ${rows.length - available} 道待处理` : ''}`;
    $(`pickDay${slot}`).disabled = !available;
    box.innerHTML = rows.length ? rows.map(({process:p, reason, selection}) => `
      <article class="suggestion-item" data-suggestion="${esc(p.process_id)}">
        <div class="suggestion-main">
          <div><strong>${esc(p.name)}</strong><p class="hint">${esc(reason || `${formatCarsCompact(selection.cars)} · H${selection.start_hour}–H${selection.end_hour}`)}${p.region ? ` · ${esc(p.region)}` : ''}</p></div>
          <div class="suggestion-btns">
            ${p.needs_review && p.task_id ? `<button type="button" class="btn-scope-fix" data-open-scope="${esc(p.task_id)}">核对范围</button>` : ''}
            <button type="button" data-pick-suggest="1" ${reason ? 'disabled' : ''}>加入今日安排</button>
          </div>
        </div>
        ${p.needs_review && p.task_id ? renderInlineScopeForm(p) : ''}
      </article>`).join('') : '<p class="hint">本日没有尚未加入的建议工序；可切换检修日，或从候选库、待办池补充。</p>';
    box.querySelectorAll('[data-suggestion] button[data-pick-suggest]').forEach(button => {
      button.onclick = () => {
        const item = rows.find(row => row.process.process_id === button.closest('[data-suggestion]').dataset.suggestion);
        if (!item || item.reason) return;
        state.trains[slot].selections[item.process.process_id] = item.selection;
        renderPickSlot(slot);
        invalidate();
      };
    });
    bindInlineScopeForms(box, slot);
  }

  function formatCarsCompact(cars) {
    const arr = [...new Set((Array.isArray(cars) ? cars : []).map(Number).filter(n => n >= 1 && n <= 6))].sort((a, b) => a - b);
    if (!arr.length) return '未选车厢';
    if (arr.length === 6) return '全列 1–6厢';
    const contiguous = arr.every((v, i) => i === 0 || v === arr[i - 1] + 1);
    return contiguous && arr.length >= 3 ? `${arr[0]}–${arr[arr.length - 1]}厢` : `${arr.join('/')}厢`;
  }

  function formatHourWindow(start, end) {
    const s = Number(start) || 1;
    const e = Number(end) || s;
    const period = e <= 4 ? '上午' : (s >= 5 ? '下午' : '跨午');
    return s === e ? `H${s}（${period}）` : `H${s}–H${e}（${period}）`;
  }

  function collectTodayProcesses() {
    const items = [];
    for (const slot of ['A', 'B']) {
      const t = state.trains[slot];
      const byId = Object.fromEntries((t.loaded?.catalog || []).map(p => [p.process_id, p]));
      const trainId = ($(`trainId${slot}`)?.value || t.loaded?.train_id || slot).trim();
      const dayVal = $(`day${slot}`)?.value || '';
      const bomSheet = t.loaded?.bom_sheet || '';
      for (const pid of Object.keys(t.selections)) {
        const chosen = t.selections[pid];
        const p = byId[pid] || { name: pid, region: '', tier_label: '', outbound_bom_line_count: 0, merged_bom_packages: [] };
        const previewLines = Array.isArray(p.outbound_bom_preview) ? p.outbound_bom_preview : [];
        const lineCount = Number(p.outbound_bom_line_count || previewLines.length || 0);
        const mergedList = Array.isArray(p.merged_bom_packages) ? p.merged_bom_packages : [];
        items.push({
          slot,
          train_id: trainId,
          maintenance_day: dayVal,
          bom_sheet: bomSheet,
          process_id: pid,
          name: p.name || pid,
          region: p.region || '待确认作业区',
          workstation: (p.workstation || '').trim(),
          owner: (p.owner || '').trim(),
          tech: (p.tech || '').trim(),
          owner_raw: (p.owner_raw || '').trim(),
          tier_label: p.tier_label || '',
          cars: Array.isArray(chosen.cars) ? [...chosen.cars] : [],
          cars_label: formatCarsCompact(chosen.cars),
          start_hour: Number(chosen.start_hour) || 1,
          end_hour: Number(chosen.end_hour) || Number(chosen.start_hour) || 1,
          time_label: formatHourWindow(chosen.start_hour, chosen.end_hour),
          delivery_name: (chosen.delivery_name || '').trim() || '按作业区自动匹配',
          outbound_count: lineCount,
          merged_count: mergedList.length,
          merged_names: mergedList,
        });
      }
    }
    return items;
  }

  function summarizeTodayMetrics(items) {
    const countA = items.filter(i => i.slot === 'A').length;
    const countB = items.filter(i => i.slot === 'B').length;
    const totalOutbound = items.reduce((sum, i) => sum + i.outbound_count, 0);
    const totalMerged = items.reduce((sum, i) => sum + i.merged_count, 0);
    const regions = [...new Set(items.map(i => i.region).filter(Boolean))];
    const owners = [...new Set(items.flatMap(i => String(i.owner || '').split('、').map(s => s.trim()).filter(Boolean)))];
    const techs = [...new Set(items.flatMap(i => String(i.tech || '').split('、').map(s => s.trim()).filter(Boolean)))];
    const morningCnt = items.filter(i => i.start_hour <= 4).length;
    const afternoonCnt = items.filter(i => i.end_hour >= 5).length;
    const minH = items.length ? Math.min(...items.map(i => i.start_hour)) : null;
    const maxH = items.length ? Math.max(...items.map(i => i.end_hour)) : null;
    let algoLabel = '待预览校验';
    let algoSub = '请在下方 ④ 配参并生成求解输入';
    if (state.snapshot?.snapshot?.tasks) {
      algoLabel = `已生成 ${state.snapshot.snapshot.tasks.length} 条任务`;
      algoSub = `共享 ${state.snapshot.snapshot.vehicles?.length || 0} 台车 · 可直接打开求解回放`;
    } else if (state.preview) {
      const gaps = state.preview.blocking_gaps?.length || 0;
      algoLabel = gaps ? `预览有 ${gaps} 项拦截` : `已预览 ${state.preview.events?.length || 0} 条物料事件`;
      algoSub = gaps ? '请先处理拦截提示后再生成求解输入' : '核对无误后点击右下角「生成统一求解输入」';
    }
    return {
      total: items.length,
      countA,
      countB,
      totalOutbound,
      totalMerged,
      regions,
      owners,
      techs,
      morningCnt,
      afternoonCnt,
      spanLabel: minH !== null ? `H${minH}–H${maxH}` : '—',
      algoLabel,
      algoSub,
    };
  }

  function renderOverviewItemHtml(item) {
    const slotCls = item.slot === 'A' ? 'slot-a' : 'slot-b';
    const pillCls = item.slot === 'A' ? 'slot-pill-a' : 'slot-pill-b';
    const matNote = item.outbound_count
      ? `出库 ${item.outbound_count} 项${item.merged_count ? ` + 并入 ${item.merged_count} 包` : ''}`
      : (item.merged_count ? `并入 ${item.merged_count} 个独立包` : '纯工艺/待核发料');
    return `
      <div class="overview-item ${slotCls}">
        <div class="overview-item-top">
          <div class="overview-item-title">
            <span class="slot-pill ${pillCls}">${esc(item.slot)}列 ${esc(item.train_id)}车</span>
            <strong>${esc(item.name)}</strong>
            ${item.region ? `<span class="proc-tag tag-zone">${esc(item.region)}</span>` : ''}
            ${item.tier_label ? `<span class="proc-tag">${esc(item.tier_label)}</span>` : ''}
          </div>
          <span class="badge ${item.slot === 'A' ? 'badge-ok' : 'badge-warn'}">${esc(item.time_label)}</span>
        </div>
        <div class="overview-item-meta">
          <span>车厢：${esc(item.cars_label)}</span>
          ${item.workstation ? `<span>班组：${esc(item.workstation)}</span>` : ''}
          <span>负责人：${esc(item.owner || '待定')}</span>
          <span>负责技术：${esc(item.tech || '待定')}</span>
          <span>物料：${esc(matNote)}</span>
          <span>接驳：${esc(item.delivery_name)}</span>
        </div>
      </div>
    `;
  }

  function renderTodayOverview() {
    const kpiBox = $('todayOverviewKpis');
    const bodyBox = $('todayOverviewBody');
    if (!kpiBox || !bodyBox) return;
    const items = collectTodayProcesses();
    const m = summarizeTodayMetrics(items);

    kpiBox.innerHTML = `
      <div class="overview-kpi">
        <span class="overview-kpi-label">今日全部工序</span>
        <span class="overview-kpi-value">${m.total} 道</span>
        <span class="overview-kpi-sub">A列 ${esc($('trainIdA')?.value || '')}车 ${m.countA} 道 · B列 ${esc($('trainIdB')?.value || '')}车 ${m.countB} 道</span>
      </div>
      <div class="overview-kpi">
        <span class="overview-kpi-label">关联发料物料</span>
        <span class="overview-kpi-value">${m.totalOutbound} 项</span>
        <span class="overview-kpi-sub">${m.totalMerged ? `含并入 ${m.totalMerged} 个独立 BOM 包` : '均已关联至选中工序'}</span>
      </div>
      <div class="overview-kpi">
        <span class="overview-kpi-label">作业时段与区域</span>
        <span class="overview-kpi-value">${esc(m.spanLabel)}</span>
        <span class="overview-kpi-sub">${m.regions.length ? `覆盖 ${m.regions.length} 个作业区：${esc(m.regions.slice(0, 3).join('、'))}${m.regions.length > 3 ? '等' : ''}` : '暂未选择工序'}</span>
      </div>
      <div class="overview-kpi">
        <span class="overview-kpi-label">算法入参状态</span>
        <span class="overview-kpi-value" style="font-size:15px">${esc(m.algoLabel)}</span>
        <span class="overview-kpi-sub">${esc(m.algoSub)}</span>
      </div>
    `;

    if (!items.length) {
      bodyBox.innerHTML = '<p class="hint">尚未选择今日工序；加入当日建议或从候选库勾选后，此处集中展示今日全部工序。</p>';
      return;
    }

    if (state.overviewMode === 'time') {
      const sorted = [...items].sort((x, y) => (x.start_hour - y.start_hour) || (x.end_hour - y.end_hour) || x.slot.localeCompare(y.slot));
      bodyBox.innerHTML = `<div class="overview-list">${sorted.map(renderOverviewItemHtml).join('')}</div>`;
      return;
    }

    const colHtml = slot => {
      const trainId = $(`trainId${slot}`)?.value || slot;
      const dayVal = $(`day${slot}`)?.value;
      const sub = items.filter(i => i.slot === slot).sort((x, y) => x.start_hour - y.start_hour);
      const dayText = dayVal ? `第 ${esc(dayVal)} 天参考计划` : '未指定参考日';
      return `
        <div class="overview-col">
          <div class="overview-col-head">
            <strong>${slot} 列 · ${esc(trainId)}车（${sub.length} 道）</strong>
            <span class="hint">${dayText}</span>
          </div>
          ${sub.length ? `<div class="overview-list">${sub.map(renderOverviewItemHtml).join('')}</div>` : '<p class="hint">本列今日暂未安排工序。</p>'}
        </div>
      `;
    };
    bodyBox.innerHTML = `<div class="overview-columns">${colHtml('A')}${colHtml('B')}</div>`;
  }

  function syncBriefFromDom() {
    if ($('cardTitle')) state.brief.title = $('cardTitle').value.trim() || '架修今日生产计划卡';
    if ($('cardLead')) state.brief.lead = $('cardLead').value.trim();
    if ($('cardSummaryNote')) state.brief.note = $('cardSummaryNote').value;
    if ($('cardTheme')) state.brief.theme = $('cardTheme').value === 'dark' ? 'dark' : 'light';
  }

  function buildAutoBriefText(items) {
    const planDate = $('planDate')?.value || '今日';
    const trainA = $('trainIdA')?.value || 'A';
    const trainB = $('trainIdB')?.value || 'B';
    const dayA = $('dayA')?.value ? `第${$('dayA').value}天` : '自定义';
    const dayB = $('dayB')?.value ? `第${$('dayB').value}天` : '自定义';
    const m = summarizeTodayMetrics(items);
    if (!items.length) {
      return `${planDate} 暂未选定今日工序。请先在步骤 ③ 勾选 A/B 两列当日工序后再生成简要说明。`;
    }
    const regionText = m.regions.length ? m.regions.join('、') : '待确认作业区';
    const ownersText = m.owners.length ? m.owners.join('、') : '按现场排班确认';
    const techsText = m.techs.length ? m.techs.join('、') : '按工艺分工确认';
    return [
      `1. 计划安排：${planDate} 安排 ${trainA}车（${dayA}，${m.countA}道）与 ${trainB}车（${dayB}，${m.countB}道）同步检修，共 ${m.total} 道工序（${m.spanLabel}；上午 ${m.morningCnt} 项、下午 ${m.afternoonCnt} 项）。`,
      `2. 区域与责任：覆盖 ${regionText}；作业负责人：${ownersText}；负责技术：${techsText}。`,
      '3. 组织提示：请各班组严格按计划时段与车厢范围施工，重点工序提前完成技术交底与跨班组衔接。',
    ].join('\n');
  }

  function renderOrgCard() {
    const card = $('orgCardPreview');
    if (!card) return;
    syncBriefFromDom();
    const items = collectTodayProcesses();
    const m = summarizeTodayMetrics(items);
    const planDate = $('planDate')?.value || '未设日期';
    const trainA = $('trainIdA')?.value || 'A';
    const trainB = $('trainIdB')?.value || 'B';
    const dayA = $('dayA')?.value ? `第 ${$('dayA').value} 天` : '—';
    const dayB = $('dayB')?.value ? `第 ${$('dayB').value} 天` : '—';

    card.className = `org-card ${state.brief.theme === 'dark' ? 'theme-dark' : 'theme-light'}`;

    const badge = $('cardStatusBadge');
    if (badge) {
      badge.textContent = items.length ? `已排 ${items.length} 道 · 可导出图片` : '待选工序';
      badge.className = `badge ${items.length ? 'badge-ok' : 'badge-idle'}`;
    }

    const noteDisplay = state.brief.note.trim()
      ? esc(state.brief.note.trim())
      : (items.length
        ? '今日生产计划已排定，请点击上方「按今日工序自动生成简要说明」或手动输入施工重点、技术要点与班组交底注意事项。'
        : '请先在步骤 ③ 选择今日工序，随后可在此编写当日生产计划简要说明并导出 PNG 图片卡片。');

    const renderTrainCardCol = (slot, trainId, dayText) => {
      const sub = items.filter(i => i.slot === slot).sort((x, y) => x.start_hour - y.start_hour);
      const pillCls = slot === 'A' ? 'slot-pill-a' : 'slot-pill-b';
      return `
        <div class="org-train-box">
          <div class="org-train-head">
            <div><span class="slot-pill ${pillCls}">${slot}列 · ${esc(trainId)}车</span></div>
            <span class="hint">${esc(dayText)} · 共 ${sub.length} 道</span>
          </div>
          <div class="org-proc-list">
            ${sub.length ? sub.map(it => `
              <div class="org-proc-row">
                <div class="org-proc-main">
                  <strong>${esc(it.name)}</strong>
                  <span>${esc(it.time_label)}</span>
                </div>
                <div class="org-proc-sub">
                  <span>区域：${esc(it.region)}</span>
                  <span>车厢：${esc(it.cars_label)}</span>
                  ${it.workstation ? `<span>班组：${esc(it.workstation)}</span>` : ''}
                </div>
                <div class="org-proc-owners">
                  <span class="org-person-tag">负责人：${esc(it.owner || '待指定')}</span>
                  <span class="org-person-tag tech">负责技术：${esc(it.tech || '待指定')}</span>
                </div>
              </div>
            `).join('') : '<p class="hint">本列今日暂未安排工序</p>'}
          </div>
        </div>
      `;
    };

    card.innerHTML = `
      <div class="org-card-banner">
        <div>
          <div class="org-card-kicker">DAILY PRODUCTION PLAN · 当日生产计划</div>
          <h3>${esc(state.brief.title)}</h3>
          <p class="org-card-subtitle">${esc(state.brief.lead || `${trainA}车 × ${trainB}车 并行检修 · 简要生产计划`)}</p>
        </div>
        <div class="org-card-date-chip">
          <span>计划日期</span>
          <strong>${esc(planDate)}</strong>
        </div>
      </div>

      <div class="org-card-stats">
        <div class="org-stat">
          <span class="org-stat-label">今日总工序</span>
          <span class="org-stat-val">${m.total} 道（${trainA}车 ${m.countA} / ${trainB}车 ${m.countB}）</span>
        </div>
        <div class="org-stat">
          <span class="org-stat-label">作业时段分布</span>
          <span class="org-stat-val">${esc(m.spanLabel)}（上${m.morningCnt} / 下${m.afternoonCnt}）</span>
        </div>
        <div class="org-stat">
          <span class="org-stat-label">覆盖作业区</span>
          <span class="org-stat-val">${m.regions.length} 个作业区</span>
        </div>
        <div class="org-stat">
          <span class="org-stat-label">责任人员</span>
          <span class="org-stat-val">负责 ${m.owners.length} 人 · 技术 ${m.techs.length} 人</span>
        </div>
      </div>

      <div class="org-card-brief">
        <div class="org-card-brief-title">📌 当日简要说明</div>
        <p class="org-card-brief-text">${noteDisplay}</p>
      </div>

      <div class="org-card-columns">
        ${renderTrainCardCol('A', trainA, dayA)}
        ${renderTrainCardCol('B', trainB, dayB)}
      </div>

      <div class="org-card-foot">
        <span>计划列车：${esc(trainA)}车（${esc(dayA)}）｜ ${esc(trainB)}车（${esc(dayB)}）</span>
        <span>今日生产计划卡 · 现场施工组织参考</span>
      </div>
    `;
  }

  function wrapCanvasText(ctx, text, maxWidth) {
    const paragraphs = String(text || '').split(/\r?\n/);
    const noStart = '。，、；：？！）】》.,;:?!)]';
    const lines = [];
    for (const para of paragraphs) {
      if (!para) {
        lines.push('');
        continue;
      }
      let current = '';
      for (const ch of para) {
        const next = current + ch;
        if (ctx.measureText(next).width > maxWidth && current) {
          if (noStart.includes(ch) && current.length > 1) {
            lines.push(current.slice(0, -1));
            current = current.slice(-1) + ch;
          } else {
            lines.push(current);
            current = ch;
          }
        } else {
          current = next;
        }
      }
      if (current) lines.push(current);
    }
    return lines.length ? lines : [''];
  }

  function drawRoundedRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.roundRect(x, y, w, h, r);
  }

  function renderOrgCardToCanvas() {
    syncBriefFromDom();
    const items = collectTodayProcesses();
    if (!items.length) {
      throw new Error('请先在步骤 ③ 至少勾选 1 道今日工序，再导出图片卡片。');
    }
    const m = summarizeTodayMetrics(items);
    const isDark = state.brief.theme === 'dark';
    const planDate = $('planDate')?.value || '今日';
    const trainA = $('trainIdA')?.value || 'A';
    const trainB = $('trainIdB')?.value || 'B';
    const dayA = $('dayA')?.value ? `第 ${$('dayA').value} 天` : '—';
    const dayB = $('dayB')?.value ? `第 ${$('dayB').value} 天` : '—';
    const fontSans = '"Microsoft YaHei UI", "PingFang SC", "Segoe UI", system-ui, sans-serif';

    const W = 1080;
    const pad = 32;
    const measureCanvas = document.createElement('canvas');
    const mctx = measureCanvas.getContext('2d');

    const briefRaw = state.brief.note.trim() || buildAutoBriefText(items);
    mctx.font = `15px ${fontSans}`;
    const briefLines = wrapCanvasText(mctx, briefRaw, W - pad * 2 - 36);
    const briefBoxH = 54 + briefLines.length * 24;

    const colW = (W - pad * 2 - 20) / 2;
    const prepareCol = slot => {
      const sub = items.filter(i => i.slot === slot).sort((x, y) => x.start_hour - y.start_hour);
      mctx.font = `bold 15px ${fontSans}`;
      const rows = sub.map(it => {
        const titleLines = wrapCanvasText(mctx, it.name, colW - 28 - 110);
        const subText = `${it.region} · ${it.cars_label}${it.workstation ? ` · ${it.workstation}` : ''}`;
        const ownerText = `负责人：${it.owner || '待指定'} ｜ 负责技术：${it.tech || '待指定'}`;
        mctx.font = `12px ${fontSans}`;
        const subLines = wrapCanvasText(mctx, subText, colW - 28);
        const ownerLines = wrapCanvasText(mctx, ownerText, colW - 28);
        mctx.font = `bold 15px ${fontSans}`;
        const h = 20 + Math.max(1, titleLines.length) * 21 + Math.max(1, subLines.length) * 17 + Math.max(1, ownerLines.length) * 18;
        return { it, titleLines, subLines, ownerLines, h };
      });
      const contentH = rows.length ? rows.reduce((acc, r) => acc + r.h + 8, 52) : 96;
      return { slot, rows, contentH };
    };

    const colA = prepareCol('A');
    const colB = prepareCol('B');
    const colsH = Math.max(colA.contentH, colB.contentH);

    const bannerH = 112;
    const statsH = 74;
    const footH = 48;
    const H = bannerH + 20 + statsH + 18 + briefBoxH + 18 + colsH + 20 + footH;

    const canvas = document.createElement('canvas');
    const dpr = 2;
    canvas.width = W * dpr;
    canvas.height = H * dpr;
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);

    // Background
    ctx.fillStyle = isDark ? '#0f172a' : '#ffffff';
    ctx.fillRect(0, 0, W, H);

    // Header Banner
    const grad = ctx.createLinearGradient(0, 0, W, bannerH);
    if (isDark) {
      grad.addColorStop(0, '#0f766e');
      grad.addColorStop(1, '#0f172a');
    } else {
      grad.addColorStop(0, '#0f766e');
      grad.addColorStop(1, '#134e4a');
    }
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, W, bannerH);

    ctx.fillStyle = 'rgba(255,255,255,0.82)';
    ctx.font = `12px ${fontSans}`;
    ctx.fillText('DAILY PRODUCTION PLAN · 当日生产计划', pad, 30);

    ctx.fillStyle = '#ffffff';
    ctx.font = `bold 24px ${fontSans}`;
    ctx.fillText(state.brief.title, pad, 64);

    ctx.fillStyle = 'rgba(255,255,255,0.92)';
    ctx.font = `14px ${fontSans}`;
    ctx.fillText(state.brief.lead || `${trainA}车 × ${trainB}车 并行检修 · 简要生产计划`, pad, 92);

    // Date Pill
    drawRoundedRect(ctx, W - pad - 154, 24, 154, 64, 10);
    ctx.fillStyle = 'rgba(255,255,255,0.14)';
    ctx.fill();
    ctx.strokeStyle = 'rgba(255,255,255,0.28)';
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.fillStyle = 'rgba(255,255,255,0.85)';
    ctx.font = `12px ${fontSans}`;
    ctx.fillText('计划日期', W - pad - 138, 46);
    ctx.fillStyle = '#ffffff';
    ctx.font = `bold 18px ${fontSans}`;
    ctx.fillText(planDate, W - pad - 138, 72);

    // KPI Row
    const kpis = [
      ['今日总工序', `${m.total} 道（${trainA}车 ${m.countA} / ${trainB}车 ${m.countB}）`],
      ['作业时段分布', `${m.spanLabel}（上${m.morningCnt} / 下${m.afternoonCnt}）`],
      ['覆盖作业区', `${m.regions.length} 个作业区`],
      ['责任人员', `负责 ${m.owners.length} 人 · 技术 ${m.techs.length} 人`],
    ];
    const kpiW = (W - pad * 2 - 36) / 4;
    let y = bannerH + 20;
    kpis.forEach(([lbl, val], idx) => {
      const kx = pad + idx * (kpiW + 12);
      drawRoundedRect(ctx, kx, y, kpiW, statsH, 8);
      ctx.fillStyle = isDark ? '#1e293b' : '#f7faf9';
      ctx.fill();
      ctx.strokeStyle = isDark ? '#334155' : '#d5e0dc';
      ctx.stroke();
      ctx.fillStyle = isDark ? '#94a3b8' : '#647779';
      ctx.font = `12px ${fontSans}`;
      ctx.fillText(lbl, kx + 12, y + 25);
      ctx.fillStyle = isDark ? '#f8fafc' : '#162426';
      ctx.font = `bold 15px ${fontSans}`;
      ctx.fillText(val, kx + 12, y + 52);
    });

    // Brief Callout Box
    y += statsH + 18;
    drawRoundedRect(ctx, pad, y, W - pad * 2, briefBoxH, 10);
    ctx.fillStyle = isDark ? 'rgba(20, 184, 166, 0.14)' : '#effaf8';
    ctx.fill();
    ctx.strokeStyle = isDark ? '#14b8a6' : '#8ec9c0';
    ctx.stroke();
    ctx.fillStyle = isDark ? '#5eead4' : '#0f766e';
    ctx.font = `bold 14px ${fontSans}`;
    ctx.fillText('当日简要说明', pad + 16, y + 26);
    ctx.fillStyle = isDark ? '#e2e8f0' : '#162426';
    ctx.font = `14.5px ${fontSans}`;
    briefLines.forEach((line, i) => {
      ctx.fillText(line, pad + 16, y + 52 + i * 24);
    });

    // Two Train Columns
    y += briefBoxH + 18;
    const drawCol = (colData, cx, trainId, dayText) => {
      drawRoundedRect(ctx, cx, y, colW, colsH, 10);
      ctx.fillStyle = isDark ? '#162033' : '#fcfefd';
      ctx.fill();
      ctx.strokeStyle = isDark ? '#334155' : '#d5e0dc';
      ctx.stroke();

      const pillColor = colData.slot === 'A' ? '#0f766e' : '#2563eb';
      drawRoundedRect(ctx, cx + 14, y + 12, 92, 24, 12);
      ctx.fillStyle = pillColor;
      ctx.fill();
      ctx.fillStyle = '#ffffff';
      ctx.font = `bold 12px ${fontSans}`;
      ctx.fillText(`${colData.slot}列 · ${trainId}车`, cx + 26, y + 28);

      ctx.fillStyle = isDark ? '#94a3b8' : '#647779';
      ctx.font = `12.5px ${fontSans}`;
      ctx.fillText(`${dayText} · 共 ${colData.rows.length} 道`, cx + 116, y + 28);

      let ry = y + 48;
      if (!colData.rows.length) {
        ctx.fillStyle = isDark ? '#94a3b8' : '#647779';
        ctx.font = `13px ${fontSans}`;
        ctx.fillText('本列今日暂未安排工序', cx + 14, ry + 24);
        return;
      }
      for (const row of colData.rows) {
        drawRoundedRect(ctx, cx + 10, ry, colW - 20, row.h, 8);
        ctx.fillStyle = isDark ? '#0f172a' : '#ffffff';
        ctx.fill();
        ctx.strokeStyle = isDark ? '#334155' : '#e2ebe8';
        ctx.stroke();

        ctx.fillStyle = pillColor;
        ctx.fillRect(cx + 10, ry + 6, 3, row.h - 12);

        ctx.fillStyle = isDark ? '#f8fafc' : '#162426';
        ctx.font = `bold 14.5px ${fontSans}`;
        row.titleLines.forEach((ln, idx) => ctx.fillText(ln, cx + 22, ry + 22 + idx * 21));

        ctx.fillStyle = isDark ? '#5eead4' : '#0f766e';
        ctx.font = `bold 12.5px ${fontSans}`;
        ctx.textAlign = 'right';
        ctx.fillText(row.it.time_label, cx + colW - 20, ry + 22);
        ctx.textAlign = 'left';

        ctx.fillStyle = isDark ? '#cbd5e1' : '#435759';
        ctx.font = `12px ${fontSans}`;
        const subStartY = ry + 22 + Math.max(1, row.titleLines.length) * 21;
        row.subLines.forEach((ln, idx) => ctx.fillText(ln, cx + 22, subStartY + idx * 17));

        ctx.fillStyle = isDark ? '#99f6e4' : '#0f524c';
        ctx.font = `500 12px ${fontSans}`;
        const ownerStartY = subStartY + Math.max(1, row.subLines.length) * 17 + 2;
        row.ownerLines.forEach((ln, idx) => ctx.fillText(ln, cx + 22, ownerStartY + idx * 18));

        ry += row.h + 8;
      }
    };

    drawCol(colA, pad, trainA, dayA);
    drawCol(colB, pad + colW + 20, trainB, dayB);

    // Footer
    const fy = H - footH;
    ctx.strokeStyle = isDark ? '#334155' : '#e2ebe8';
    ctx.beginPath();
    ctx.moveTo(0, fy);
    ctx.lineTo(W, fy);
    ctx.stroke();
    ctx.fillStyle = isDark ? '#94a3b8' : '#647779';
    ctx.font = `12px ${fontSans}`;
    ctx.fillText(`计划列车：${trainA}车（${dayA}）｜ ${trainB}车（${dayB}）`, pad, fy + 29);
    ctx.textAlign = 'right';
    ctx.fillText('今日生产计划卡 · 现场施工组织参考', W - pad, fy + 29);
    ctx.textAlign = 'left';

    canvas.toBlob(blob => {
      if (!blob) return;
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `今日生产计划卡_${planDate}.png`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }, 'image/png');
  }

  function buildPlainTextBrief(items) {
    syncBriefFromDom();
    const planDate = $('planDate')?.value || '今日';
    const trainA = $('trainIdA')?.value || 'A';
    const trainB = $('trainIdB')?.value || 'B';
    const lines = [
      `【${state.brief.title}】(${planDate})`,
      state.brief.lead ? `班次/调度：${state.brief.lead}` : '',
      `简要说明：${state.brief.note.trim() || buildAutoBriefText(items)}`,
      '',
    ].filter(Boolean);
    for (const [slot, trainId] of [['A', trainA], ['B', trainB]]) {
      const sub = items.filter(i => i.slot === slot).sort((x, y) => x.start_hour - y.start_hour);
      lines.push(`${slot}列（${trainId}车 · ${sub.length}道）：`);
      if (!sub.length) {
        lines.push('  - 暂无工序');
      } else {
        for (const it of sub) {
          const ws = it.workstation ? ` | 班组：${it.workstation}` : '';
          lines.push(`  - ${it.time_label} | ${it.name} | ${it.region} | ${it.cars_label}${ws} | 负责人：${it.owner || '待指定'} | 负责技术：${it.tech || '待指定'}`);
        }
      }
    }
    return lines.join('\n');
  }

  function params() {
    let p;
    try {
      p = JSON.parse($('params').value);
    } catch {
      throw new Error('请先在步骤 ④ 填入运输参数方案，或修正运输参数 JSON。');
    }
    if (!p || Array.isArray(p) || typeof p !== 'object') {
      throw new Error('运输参数须为 JSON 对象。');
    }
    p.pickup_name = $('pickupName').value;
    p.delivery_name = $('deliveryName').value;
    if ($('mapPath').value) {
      p.map_binding = {
        ...(typeof p.map_binding === 'object' && p.map_binding ? p.map_binding : {}),
        map_path: $('mapPath').value,
        pickup_name: p.pickup_name,
        delivery_name: p.delivery_name,
        routing_mode: $('routingMode').value,
        speed_mps: Number(p.map_binding?.speed_mps) || 1.5,
      };
      if (p.zone_deliveries && Object.keys(p.zone_deliveries).length) {
        p.map_binding.zone_deliveries = { ...p.zone_deliveries };
      } else {
        delete p.map_binding.zone_deliveries;
      }
    } else {
      delete p.map_binding;
    }
    return p;
  }

  function payload(withParams = false) {
    syncBriefFromDom();
    const data = {
      plan_date: $('planDate').value,
      production_brief: { ...state.brief },
      trains: ['A', 'B'].map(slot => {
        const t = state.trains[slot];
        const src = t.loaded;
        return {
          slot,
          train_id: $(`trainId${slot}`).value.trim(),
          source_id: src?.source_id,
          batch_id: t.batchId || src?.batch_id || '',
          maintenance_day: Number($(`day${slot}`).value),
          selections: Object.values(t.selections),
          reconciliation_resolutions: t.resolutions || { plan_unmapped: {}, bom_unscheduled: {} },
          source: src
            ? {
                source_mode: src.source_mode,
                plan_path: src.plan_path,
                bom_path: src.bom_path,
                plan_sheet: src.plan_sheet,
                bom_sheet: src.bom_sheet,
                batch_id: t.batchId || src.batch_id || '',
                batch_label: t.batchLabel || src.batch_label || '',
                bom_confirmed: src.bom_confirmed,
                sources: src.sources,
              }
            : null,
        };
      }),
    };
    if (state.confirmed?.plan_id) {
      data.confirmed_plan_id = state.confirmed.plan_id;
      data.confirmed_plan = { ...state.confirmed };
    }
    if (withParams) data.overlay_params = params();
    if (state.parameterId) data.parameter_version_id=state.parameterId;
    return data;
  }

  function showPreview(p) {
    const opsA = p.operations.filter(o => o.slot === 'A');
    const opsB = p.operations.filter(o => o.slot === 'B');
    const renderOps = ops => ops.length
      ? `<ul>${ops.map(o => `<li><b>${esc(o.process_name)}</b> · ${esc(o.cars.join('/'))}厢 · H${o.start_hour}–H${o.end_hour}<small class="hint" style="display:inline">（${esc(o.delivery_name || '按作业区自动匹配')} · 计划待执行）</small></li>`).join('')}</ul>`
      : '<p class="hint">本列暂未选择工序。</p>';

    $('preview').innerHTML = `
      <div><strong>${esc(p.plan_date)} · 共 ${p.operations.length} 道计划工序 · ${p.events.length} 条物料事件</strong></div>
      <div class="preview-columns">
        <div class="preview-col"><h4>A 列（${esc($('trainIdA').value)}车 · ${opsA.length} 道）</h4>${renderOps(opsA)}</div>
        <div class="preview-col"><h4>B 列（${esc($('trainIdB').value)}车 · ${opsB.length} 道）</h4>${renderOps(opsB)}</div>
      </div>
    `;
    if (p.blocking_gaps.length) {
      const warn = document.createElement('p');
      warn.className = 'status-banner error';
      warn.style.marginTop = '10px';
      warn.textContent = p.blocking_gaps.map(g => g.message).join('；');
      $('preview').append(warn);
    }
  }

  function readParamsSafe() {
    const raw = ($('params')?.value || '').trim();
    if (!raw) return null;
    try {
      const obj = JSON.parse(raw);
      return obj && !Array.isArray(obj) && typeof obj === 'object' ? obj : null;
    } catch {
      return null;
    }
  }

  function writeParamsObj(p, markDirty = true) {
    $('params').value = JSON.stringify(p, null, 2);
    if (markDirty) invalidate();
  }

  function ensureEditableParamsObj() {
    return readParamsSafe() || structuredClone(state.presets.defaults.synthetic_overlay);
  }

  function buildFleetSpecsFromParams(p) {
    const defaults = state.presets?.defaults?.depot_field_preset?.fleet_specs || [];
    const vehicles = Array.isArray(p?.vehicles)
      ? p.vehicles
      : (p?.vehicle && typeof p.vehicle === 'object' ? [p.vehicle] : []);
    const matchedIds = new Set();
    const rows = defaults.map(sp => {
      const hits = vehicles.filter((v, idx) => {
        const vid = String(v.id || '');
        const match = vid.startsWith(`${sp.spec_id}_`) || vid === sp.spec_id || v.type_id === sp.type_id;
        if (match) matchedIds.add(idx);
        return match;
      });
      return {
        spec_id: sp.spec_id,
        label: sp.label,
        type_id: sp.type_id,
        enabled: hits.length > 0,
        count: hits.length > 0 ? hits.length : Number(sp.count || 1),
        capacity_kg: Number(hits[0]?.capacity_kg ?? sp.capacity_kg ?? 300),
        speed_mps: Number(hits[0]?.speed_mps ?? sp.speed_mps ?? 1.0),
        depot_id: hits[0]?.depot_id ?? sp.depot_id ?? null,
        depot_name: String(hits[0]?.depot_name ?? sp.depot_name ?? ''),
      };
    });
    const extraByType = {};
    vehicles.forEach((v, idx) => {
      if (matchedIds.has(idx)) return;
      const tid = String(v.type_id || v.id || `custom_${idx}`);
      if (!extraByType[tid]) {
        extraByType[tid] = {
          spec_id: tid,
          label: `自定义车型 (${tid})`,
          type_id: tid,
          enabled: true,
          count: 0,
          capacity_kg: Number(v.capacity_kg ?? 300),
          speed_mps: Number(v.speed_mps ?? 1.0),
          depot_id: v.depot_id ?? null,
          depot_name: String(v.depot_name ?? ''),
        };
      }
      extraByType[tid].count += 1;
    });
    return rows.concat(Object.values(extraByType));
  }

  function applyFleetDraftToParams() {
    const p = ensureEditableParamsObj();
    const vehicles = [];
    for (const sp of state.fleetDraft) {
      if (!sp.enabled || sp.count <= 0) continue;
      for (let i = 1; i <= sp.count; i += 1) {
        const row = {
          id: `${sp.spec_id}_${i}`,
          type_id: sp.type_id,
          capacity_kg: Number(sp.capacity_kg) || 100,
          speed_mps: Number(sp.speed_mps) || 1.0,
        };
        if (sp.depot_id) row.depot_id = sp.depot_id;
        if (sp.depot_name) row.depot_name = sp.depot_name;
        vehicles.push(row);
      }
    }
    if (vehicles.length) {
      p.vehicles = vehicles;
      delete p.vehicle;
    } else {
      delete p.vehicles;
    }
    writeParamsObj(p, true);
  }

  function renderFleetTable() {
    const tbody = $('fleetTableBody');
    if (!tbody) return;
    if (!state.fleetDraft.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="hint">先点击上方「填入现有车队配置」或「填入合成演示参数」。</td></tr>';
      return;
    }
    tbody.replaceChildren();
    state.fleetDraft.forEach((sp, idx) => {
      const tr = document.createElement('tr');
      tr.dataset.fleetIdx = String(idx);
      tr.innerHTML = `
        <td><input type="checkbox" class="fl-en" aria-label="启用 ${esc(sp.label)}" ${sp.enabled ? 'checked' : ''}></td>
        <td><strong>${esc(sp.label)}</strong><div class="hint">${esc(sp.type_id)}</div></td>
        <td><input type="number" class="fl-cnt" min="1" max="20" step="1" value="${esc(sp.count)}" aria-label="${esc(sp.label)} 台数"></td>
        <td><input type="number" class="fl-cap" min="10" step="50" value="${esc(sp.capacity_kg)}" aria-label="${esc(sp.label)} 额定载重"></td>
        <td><input type="number" class="fl-spd" min="0.1" max="10" step="0.1" value="${esc(sp.speed_mps)}" aria-label="${esc(sp.label)} 车速"></td>
        <td><input type="text" class="fl-depot" list="mapNames" value="${esc(sp.depot_name)}" placeholder="地图待命点" aria-label="${esc(sp.label)} 待命点"></td>
      `;
      const syncRow = () => {
        const cur = state.fleetDraft[idx];
        if (!cur) return;
        cur.enabled = tr.querySelector('.fl-en').checked;
        cur.count = Math.max(1, Number(tr.querySelector('.fl-cnt').value || 1));
        cur.capacity_kg = Math.max(10, Number(tr.querySelector('.fl-cap').value || 100));
        cur.speed_mps = Math.max(0.1, Number(tr.querySelector('.fl-spd').value || 1.0));
        cur.depot_name = tr.querySelector('.fl-depot').value.trim();
        applyFleetDraftToParams();
      };
      tr.querySelectorAll('input').forEach(inp => inp.addEventListener('change', syncRow));
      tbody.append(tr);
    });
  }

  function renderTierTable(p) {
    const tbody = $('tierTableBody');
    if (!tbody) return;
    const tiers = state.presets?.defaults?.material_tiers || {};
    const overrides = p?.tier_overrides && typeof p.tier_overrides === 'object' ? p.tier_overrides : {};
    tbody.replaceChildren();
    for (const [key, def] of Object.entries(tiers)) {
      const cur = overrides[key] || {};
      const mass = cur.cargo_mass_kg ?? def.cargo_mass_kg;
      const loadS = cur.load_s ?? def.load_s;
      const unloadS = cur.unload_s ?? def.unload_s;
      const tr = document.createElement('tr');
      tr.dataset.tierKey = key;
      tr.innerHTML = `
        <td><strong>${esc(def.label || key)}</strong></td>
        <td><span class="hint">${esc(def.description || '')}</span></td>
        <td><input type="number" class="tier-mass" min="1" step="10" value="${esc(mass)}" aria-label="${esc(def.label)} 单包载荷"></td>
        <td><input type="number" class="tier-load" min="10" step="10" value="${esc(loadS)}" aria-label="${esc(def.label)} 装货秒"></td>
        <td><input type="number" class="tier-unload" min="10" step="10" value="${esc(unloadS)}" aria-label="${esc(def.label)} 卸货秒"></td>
      `;
      const syncTier = () => {
        const obj = ensureEditableParamsObj();
        obj.tier_overrides = obj.tier_overrides && typeof obj.tier_overrides === 'object' ? obj.tier_overrides : {};
        obj.tier_overrides[key] = {
          cargo_mass_kg: Math.max(1, Number(tr.querySelector('.tier-mass').value || def.cargo_mass_kg)),
          load_s: Math.max(10, Number(tr.querySelector('.tier-load').value || def.load_s)),
          unload_s: Math.max(10, Number(tr.querySelector('.tier-unload').value || def.unload_s)),
        };
        writeParamsObj(obj, true);
      };
      tr.querySelectorAll('input').forEach(inp => inp.addEventListener('change', syncTier));
      tbody.append(tr);
    }
  }

  function matchZonePoint(zone, names) {
    const preferred = zone.preferred_names || [];
    for (const want of preferred) {
      const exact = names.find(n => n === want);
      if (exact) return exact;
    }
    for (const want of preferred) {
      const sub = names.find(n => n.includes(want));
      if (sub) return sub;
    }
    for (const kw of zone.keywords || []) {
      const hit = names.find(n => n.includes(kw));
      if (hit) return hit;
    }
    return '';
  }

  function buildZoneDeliveriesForMap(mapPath, existing = null) {
    const zones = state.presets?.defaults?.zone_dropoff_rules?.zones || [];
    const map = state.presets?.map_projects?.find(m => m.path === mapPath);
    const names = (map?.points || []).map(pt => pt.name);
    const out = existing && typeof existing === 'object' ? { ...existing } : {};
    for (const z of zones) {
      if (out[z.zone_key]) continue;
      const matched = names.length ? matchZonePoint(z, names) : '';
      if (matched) out[z.zone_key] = matched;
    }
    return out;
  }

  function renderZoneGrid(p) {
    const grid = $('zoneGrid');
    if (!grid) return;
    const zones = state.presets?.defaults?.zone_dropoff_rules?.zones || [];
    const zmap = p?.zone_deliveries && typeof p.zone_deliveries === 'object' ? p.zone_deliveries : {};
    grid.replaceChildren();
    for (const z of zones) {
      const card = document.createElement('div');
      card.className = 'zone-card';
      card.innerHTML = `
        <label>
          <span>${esc(z.region_label)}</span>
          <input type="text" class="zone-dest-input" data-zone-key="${esc(z.zone_key)}" list="mapNames"
            value="${esc(zmap[z.zone_key] || '')}" placeholder="建议：${esc((z.preferred_names || [])[0] || '接驳点')}">
        </label>
      `;
      const inp = card.querySelector('.zone-dest-input');
      inp.addEventListener('change', () => {
        const obj = ensureEditableParamsObj();
        const next = { ...(obj.zone_deliveries && typeof obj.zone_deliveries === 'object' ? obj.zone_deliveries : {}) };
        const val = inp.value.trim();
        if (val) next[z.zone_key] = val;
        else delete next[z.zone_key];
        if (Object.keys(next).length) obj.zone_deliveries = next;
        else delete obj.zone_deliveries;
        writeParamsObj(obj, true);
      });
      grid.append(card);
    }
  }

  function syncVisualParamsFromJson() {
    const p = readParamsSafe();
    if ($('lunchForbiddenCheck')) {
      $('lunchForbiddenCheck').checked = Boolean(p?.lunch_break_forbidden);
    }
    state.fleetDraft = buildFleetSpecsFromParams(p);
    renderFleetTable();
    renderTierTable(p);
    renderZoneGrid(p);
  }

  function autoMatchZones(silent = false) {
    const mapPath = $('mapPath').value;
    if (!mapPath) {
      if (!silent) status('请先在步骤 ④ 选定参考地图，再自动匹配 5 区接驳点。', true);
      return;
    }
    const obj = ensureEditableParamsObj();
    obj.zone_deliveries = buildZoneDeliveriesForMap(mapPath, {});
    writeParamsObj(obj, true);
    renderZoneGrid(obj);
    if (!silent) {
      const count = Object.keys(obj.zone_deliveries || {}).length;
      status(`已从当前地图自动匹配 ${count} 个作业区接驳点，并同步到参数配置。`);
    }
  }

  async function calcMapRoute() {
    const mapPath = $('mapPath').value;
    const pickupName = $('pickupName').value.trim();
    const deliveryName = $('deliveryName').value.trim();
    if (!mapPath || !pickupName || !deliveryName) {
      throw new Error('请先选定参考地图并填写默认取货点、默认送货点。');
    }
    const obj = readParamsSafe() || {};
    const zones = state.presets?.defaults?.zone_dropoff_rules?.zones || [];
    const zoneDeliveries = obj.zone_deliveries && typeof obj.zone_deliveries === 'object' ? obj.zone_deliveries : {};
    const extraDestinations = [];
    for (const z of zones) {
      const zName = String(zoneDeliveries[z.zone_key] || '').trim();
      if (zName) extraDestinations.push({ loc_id: z.loc_id || z.zone_key, name: zName });
    }
    const seenDepots = new Set();
    const extraDepots = [];
    for (const v of obj.vehicles || []) {
      const dname = String(v.depot_name || '').trim();
      if (!dname || seenDepots.has(dname)) continue;
      seenDepots.add(dname);
      extraDepots.push({ loc_id: String(v.depot_id || `DEPOT_${extraDepots.length + 1}`), name: dname });
    }
    const res = await api('map-route', {
      map_path: mapPath,
      pickup_name: pickupName,
      delivery_name: deliveryName,
      depot_name: extraDepots[0]?.name || undefined,
      extra_destinations: extraDestinations.length ? extraDestinations : undefined,
      extra_depots: extraDepots.length ? extraDepots : undefined,
      routing_mode: $('routingMode').value,
      speed_mps: 1.5,
    });
    const box = $('mapRouteResult');
    if (!res.connected) {
      box.className = 'status-banner error';
      box.textContent = `路径校验未通过（${res.routing_mode_label || res.routing_mode}）：${res.reason || '存在未连通点位'}`;
      status(`地图算距未连通：${res.reason || '请检查点位与通道'}`, true);
      return;
    }
    const legTexts = [`取货→默认送货 ${res.distance_m} m`];
    for (const ed of extraDestinations) {
      const leg = res.legs?.[`STORE->${ed.loc_id}`];
      if (leg) legTexts.push(`${ed.name} ${leg.distance_m} m`);
    }
    const warnText = (res.warnings || []).join('；');
    box.className = 'status-banner';
    box.textContent = `地图实测可达（${res.routing_mode_label || res.routing_mode}）：${legTexts.join(' · ')}（主行程 ${res.travel_s} s）${warnText ? '。' + warnText : ''}`;
    if ($('params').value.trim()) {
      const p = ensureEditableParamsObj();
      p.distance_m = res.distance_m;
      p.travel_s = res.travel_s;
      writeParamsObj(p, true);
    }
    status(`地图实测算距完成：主行程 ${res.distance_m} m / ${res.travel_s} s，已校验 ${extraDestinations.length} 个作业区接驳点。`);
  }

  function fillParams(field) {
    const p = structuredClone(state.presets.defaults.synthetic_overlay);
    p.end_s = 37800;
    p.due_s = 34200;
    p.load_s = 180;
    p.unload_s = 180;
    p.use_hourly_events = true;
    p.use_hourly_windows = true;
    if (field) {
      const depot = state.presets.defaults.depot_field_preset || {};
      p.pickup_id = 'STORE';
      p.delivery_id = 'STATION';
      p.lunch_break_forbidden = Boolean(depot.lunch_break_forbidden);
      p.vehicles = [];
      for (const v of depot.fleet_specs || []) {
        if (!v.enabled) continue;
        for (let i = 1; i <= v.count; i++) {
          const row = {
            id: `${v.spec_id}_${i}`,
            type_id: v.type_id,
            capacity_kg: v.capacity_kg,
            speed_mps: v.speed_mps,
            depot_name: v.depot_name,
          };
          if (v.depot_id) row.depot_id = v.depot_id;
          p.vehicles.push(row);
        }
      }
      delete p.vehicle;
      $('mapPath').value = state.presets.defaults.default_map_path || '';
      updateMapNames();
      const map = state.presets.map_projects.find(m => m.path === $('mapPath').value);
      const names = map?.points?.map(pt => pt.name) || [];
      p.pickup_name = names.find(n => n.includes('物料库')) || '';
      p.delivery_name = names.find(n => n.includes('接驳')) || '';
      const matchedZones = buildZoneDeliveriesForMap($('mapPath').value, {});
      if (Object.keys(matchedZones).length) p.zone_deliveries = matchedZones;
    } else {
      $('mapPath').value = '';
      p.lunch_break_forbidden = false;
    }
    $('pickupName').value = p.pickup_name || '';
    $('deliveryName').value = p.delivery_name || '';
    $('params').value = JSON.stringify(p, null, 2);
    syncVisualParamsFromJson();
    $('paramNote').textContent = field
      ? '已填现有车队配置（5类9车 + 示范车间正式地图）。可在上方可视化面板调整车型、午休禁行、A/B/C 分级或 5 区接驳点；载荷/装卸沿用模板估算（synthetic）。'
      : '当前为合成演示参数（synthetic），可在上方可视化面板调整参数，用于走通计划与算法链路。';
    invalidate();
  }

  function updateMapNames() {
    const m = state.presets.map_projects.find(item => item.path === $('mapPath').value);
    $('mapNames').innerHTML = (m?.points || []).map(pt => `<option value="${esc(pt.name)}"></option>`).join('');
  }

  async function refreshDrafts() {
    const p = await api('presets');
    $('drafts').innerHTML = '<option value="">请选择草稿</option>'
      + p.drafts.map(d => `<option value="${esc(d.draft_name)}">${esc(d.draft_name)}</option>`).join('');
    gates();
  }

  function setPickView(view) {
    state.pickView = view;
    document.querySelectorAll('.view-btn').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.pickView === view);
    });
    const grid = $('pickGrid');
    grid.classList.toggle('single-col', view !== 'both');
    $('pickColA').hidden = view === 'B';
    $('pickColB').hidden = view === 'A';
  }

  $('toggleImportArea').onclick = () => {
    state.importCollapsed = !state.importCollapsed;
    $('importSections').hidden = state.importCollapsed;
    $('toggleImportArea').textContent = state.importCollapsed ? '展开资料导入区' : '收起资料导入区';
  };

  $('sharedBomSelect').onchange = () => {
    const val = $('sharedBomSelect').value;
    if (val === 'builtin_demo') {
      $('sharedBomPath').value = '';
      run(() => inspectBom(false));
    } else if (val && val !== 'custom') {
      $('sharedBomPath').value = val;
      run(() => inspectBom(false));
    }
  };
  $('sharedBomPath').addEventListener('change', () => {
    syncSharedBomToSlots(true);
    renderBomInfo(null);
  });
  $('remarkSheetFilter').onchange = renderBomRemarks;
  $('remarkFlagFilter').onchange = renderBomRemarks;
  $('closeReconcileTopBtn').onclick = () => $('reconcileDialog').close();
  $('closeReconcileBtn').onclick = () => $('reconcileDialog').close();
  $('confirmAllUnmappedBtn').onclick = () => {
    $('reconcileDialogBody').querySelectorAll('.rec-plan-action').forEach(sel => {
      if (!sel.value) sel.value = 'confirm_non_material';
    });
  };
  $('applyReconcileBtn').onclick = () => {
    const slot = state.activeReconcileSlot;
    if (!slot) return;
    const bomUnscheduled = {};
    $('reconcileDialogBody').querySelectorAll('[data-bom-group]').forEach(item => {
      const action = item.querySelector('.rec-bom-action')?.value;
      const target = item.querySelector('.rec-bom-target')?.value;
      if (action === 'merge_into_process' && target) {
        bomUnscheduled[item.dataset.bomGroup] = { action, target_process_name: target };
      }
    });
    const planUnmapped = {};
    $('reconcileDialogBody').querySelectorAll('[data-plan-key]').forEach(item => {
      const action = item.querySelector('.rec-plan-action')?.value;
      if (action === 'confirm_non_material') {
        planUnmapped[item.dataset.planKey] = { action };
      } else if (action === 'bind_bom_node') {
        const pair = (item.querySelector('.rec-plan-target')?.value || '').split('::');
        if (pair.length === 2 && pair[0] && pair[1]) {
          planUnmapped[item.dataset.planKey] = { action, l2_code: pair[0], target_code: pair[1] };
        }
      }
    });
    const nextRes = { bom_unscheduled: bomUnscheduled, plan_unmapped: planUnmapped };
    state.trains[slot].resolutions = nextRes;
    $('reconcileDialog').close();
    run(async () => {
      await load(slot, true, nextRes);
      status(`${slot} 列差异处置已应用并刷新目录。`);
    });
  };

  $('browseBomBtn').onclick = () => run(() => browseFile('bom'));
  $('inspectBomBtn').onclick = () => run(() => inspectBom(false));

  document.querySelectorAll('.view-switch .view-btn[data-pick-view]').forEach(btn => {
    btn.onclick = () => setPickView(btn.dataset.pickView);
  });

  document.querySelectorAll('.overview-mode-switch [data-overview-mode]').forEach(btn => {
    btn.onclick = () => {
      state.overviewMode = btn.dataset.overviewMode === 'time' ? 'time' : 'train';
      document.querySelectorAll('.overview-mode-switch [data-overview-mode]').forEach(b => {
        b.classList.toggle('active', b === btn);
      });
      renderTodayOverview();
    };
  });

  for (const id of ['cardTitle', 'cardLead', 'cardSummaryNote', 'cardTheme']) {
    const el = $(id);
    if (!el) continue;
    el.addEventListener(id === 'cardTheme' ? 'change' : 'input', () => {
      syncBriefFromDom();
      renderOrgCard();
      updateBadges();
    });
  }

  if ($('autoFillBriefBtn')) {
    $('autoFillBriefBtn').onclick = () => {
      const items = collectTodayProcesses();
      const text = buildAutoBriefText(items);
      $('cardSummaryNote').value = text;
      syncBriefFromDom();
      renderOrgCard();
      updateBadges();
      $('cardActionMsg').textContent = items.length ? '已按今日全部工序生成简要说明，可继续修改。' : '暂未选择工序，已填入提示。';
    };
  }

  if ($('copyCardTextBtn')) {
    $('copyCardTextBtn').onclick = async () => {
      const text = buildPlainTextBrief(collectTodayProcesses());
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
        } else {
          const ta = document.createElement('textarea');
          ta.value = text;
          document.body.append(ta);
          ta.select();
          document.execCommand('copy');
          ta.remove();
        }
        $('cardActionMsg').textContent = '已复制今日生产组织文字简报。';
      } catch {
        $('cardActionMsg').textContent = '浏览器拒绝自动剪贴板，请直接导出 PNG 卡片或手动复制。';
      }
    };
  }

  if ($('downloadCardPngBtn')) {
    $('downloadCardPngBtn').onclick = () => {
      try {
        renderOrgCardToCanvas();
        $('cardActionMsg').textContent = `已导出图片卡片：生产组织卡片_${$('planDate').value || '今日'}.png`;
      } catch (e) {
        status(e.message, true);
      }
    };
  }

  $('previewBtn').onclick = () => run(async () => {
    const p = await api('daily/preview', payload());
    state.preview = p;
    showPreview(p);
    status(p.blocking_gaps.length ? '预览已完成，仍有工序需核对映射或标段确认。' : '预览已完成，可核对后生成统一求解输入。');
  });

  $('build').onclick = () => run(async () => {
    if (!isConfirmationValid()) {
      throw new Error('请先点击上方「确认今日安排」（含待核对工序需先确认范围），再生成统一求解输入。');
    }
    invalidate();
    status('正在合并两列车的当日需求并生成求解输入…');
    const data = payload(true);
    const p = await api('daily/preview', data);
    showPreview(p);
    const result = await api('daily/build', data);
    if (!result.ready) {
      status(result.message || (result.blocking_gaps || []).map(g => g.message).join('；') || '没有新增配送任务。', !!result.blocked);
      return;
    }
    state.snapshot = result;
    state.preview = p;
    $('open').href = `/plant-viewer?delivery_snapshot=${encodeURIComponent(result.snapshot_id)}`;
    $('open').hidden = false;
    $('export').disabled = false;
    $('result').textContent = `已生成 ${result.snapshot.tasks.length} 条运输任务，共享 ${result.snapshot.vehicles.length} 台运输车辆。尚未运行算法。`;
    status('统一求解输入已生成。点击右下角「打开算法求解与回放 →」运行算法。');
  });

  $('save').onclick = () => run(async () => {
    const data = payload(!!$('params').value.trim());
    const result = await api('daily/save', { draft_name: $('draftName').value, state: data });
    await refreshDrafts();
    status(`计划草稿已保存：${result.saved_path}`);
  });

  $('planDate').addEventListener('input', () => {
    if (state.confirmed && state.confirmed.plan_date !== $('planDate').value) {
      state.confirmed = null;
      renderConfirmNote('已切换日期，将建立新的当日安排；原安排的未回顾项目仍保留占用。');
    }
  });

  $('confirmTodayBtn').onclick = () => {
    if (state.busy) return;
    const items = collectTodayProcesses();
    const m = summarizeTodayMetrics(items);
    const rows = [
      ['计划日期', $('planDate').value || '未填写'],
      ['A 列', `${$('trainIdA').value || '—'} 车 · ${Object.keys(state.trains.A.selections).length} 道`],
      ['B 列', `${$('trainIdB').value || '—'} 车 · ${Object.keys(state.trains.B.selections).length} 道`],
      ['今日工序', `${m.total} 道（作业窗口 ${m.spanLabel}）`],
      ['出库物料', `${m.totalOutbound} 项${m.totalMerged ? ` + ${m.totalMerged} 个独立包` : ''}`],
      ['确认方式', state.confirmed ? `改排后重新确认（原安排第${state.confirmed.revision}版）` : '首次确认'],
    ];
    $('confirmPlanFacts').innerHTML = rows
      .map(([k, v]) => `<div class="kv-row"><span>${esc(k)}</span><span>${esc(v)}</span></div>`)
      .join('');
    $('confirmPlanDialog').showModal();
  };

  $('confirmPlanCancel').onclick = () => $('confirmPlanDialog').close();
  $('confirmPlanClose').onclick = () => $('confirmPlanDialog').close();
  $('confirmPlanDialog').addEventListener('cancel', ev => { ev.preventDefault(); $('confirmPlanDialog').close(); });

  $('confirmPlanOk').onclick = () => {
    $('confirmPlanDialog').close();
    run(async () => {
      // 生产安排独立确认；运输参数的格式和齐套门禁留在配送生成时处理。
      const data = payload(false);
      const requestId = (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function')
        ? crypto.randomUUID()
        : `confirm-${Date.now()}-${Math.floor(Math.random() * 1e6)}`;
      const body = { state: data, request_id: requestId };
      if (state.confirmed?.plan_id) {
        body.plan_id = state.confirmed.plan_id;
        body.base_revision = state.confirmed.revision;
      }
      const result = await api('daily/confirm', body);
      const reviewUrl = result.review_url || `/completion-review?plan_id=${encodeURIComponent(result.plan_id || '')}`;
      state.confirmed = {
        plan_id: result.plan_id,
        revision: result.revision,
        plan_date: result.plan_date,
        status: result.status,
        review_url: reviewUrl,
        signature: selectionSignature(),
      };
      $('confirmTodayNote').innerHTML = `已确认：${esc(result.plan_date || '')} · 修订 r${esc(result.revision ?? '—')}。`
        + ` <a href="${esc(reviewUrl)}">前往完成回顾登记实际 →</a>`;
      $('confirmTodayNote').className = 'entry-note ok';
      status(`今日安排已确认（${result.plan_date || $('planDate').value} · 修订 r${result.revision ?? '—'}），可前往完成回顾登记实际。`);
    });
  };

  function setSelectValue(id, value) {
    const el = $(id);
    if (!el || value === undefined || value === null || value === '') return;
    const text = String(value);
    if (!el.options) {
      el.value = text;
      return;
    }
    if (![...el.options].some(o => o.value === text)) {
      const opt = document.createElement('option');
      opt.value = text;
      opt.textContent = text;
      el.append(opt);
    }
    el.value = text;
  }

  function backlogSourceOf(task) {
    const src = task?.source_request;
    if (src && typeof src === 'object') return src;
    return {
      slot: 'A',
      source_mode: 'custom',
      plan_path: '',
      bom_path: '',
      plan_sheet: '',
      bom_sheet: '',
      train_id: task?.train_id || '',
      batch_id: task?.batch_id || '',
    };
  }

  function showBacklogBanner(text, kind = 'info') {
    const box = $('backlogBanner');
    if (!box) return;
    box.hidden = !text;
    box.textContent = text || '';
    box.className = `backlog-banner ${kind}`;
  }

  async function consumeBacklogTask(taskId) {
    try {
      const value = await apiRaw('backlog/get', { task_id: taskId });
      const task = value.task || {};
      const src = backlogSourceOf(task);
      const slot = src.slot === 'B' ? 'B' : 'A';
      const other = slot === 'A' ? 'B' : 'A';

      $(`mode${slot}`).value = src.source_mode || 'custom';
      $(`planSourceFields${slot}`).hidden = src.source_mode === 'builtin_demo';
      $(`plan${slot}`).value = src.plan_path || '';
      $(`bom${slot}`).value = src.bom_path || '';
      if (src.bom_path) {
        $('sharedBomPath').value = src.bom_path;
        const matched = [...$('sharedBomSelect').options].find(o => o.value === src.bom_path);
        $('sharedBomSelect').value = matched ? src.bom_path : 'custom';
      }
      setSelectValue(`trainId${slot}`, src.train_id || task.train_id || '');
      setSelectValue(`sheet${slot}`, src.plan_sheet || '');
      setSelectValue(`bomSheet${slot}`, src.bom_sheet || '');
      const batchSel = $(`batch${slot}`);
      const batchId = src.batch_id || task.batch_id || '';
      batchSel.dataset.mode = '';
      batchSel.innerHTML = batchId
        ? `<option value="${esc(batchId)}">${esc(batchId)}（待办任务批次）</option>`
        : '<option value="">沿用本车活动批次（默认）</option>';

      await load(slot, false, src.reconciliation_resolutions || null, {sources:src.sources || {}, bom_confirmed:src.bom_confirmed});

      const t = state.trains[slot];
      const carSource = Array.isArray(task.available_cars) ? task.available_cars : [];
      const cars = carSource
        .map(Number)
        .filter(n => Number.isFinite(n) && n >= 1 && n <= 6);
      const catalog = t.loaded?.catalog || [];
      if (!cars.length) throw new Error('该任务没有可排车厢，请先回顾或撤回已有安排。');
      const hit = catalog.find(p => p.task_id && String(p.task_id) === String(task.task_id));
      if (!hit) throw new Error('当前来源未找到稳定任务对应关系，请先在待办池核对来源版本。');
      const processId = hit.process_id;
      t.selections[processId] = {
        process_id: processId,
        cars,
        start_hour: 1,
        end_hour: 1,
        delivery_name: '',
      };
      renderPickSlot(slot);
      invalidate();
      setPickView('both');
      $('pickCol' + slot)?.scrollIntoView({ behavior: 'smooth', block: 'start' });

      const dateText = $('planDate').value || '未选日期';
      const missingNote = hit ? '' : '（注意：该任务未在已载入工序目录中匹配到对应工序，已按任务编号暂放，请核对后重新载入计划或改用目录中的工序。）';
      showBacklogBanner(
        `已从待办池带入：${task.name || taskId}（${task.train_id || ''}车 · 车厢 ${cars.join('/') || '—'}，默认 H1–H1 可修改）。`
        + ` 请先确认计划日期为 ${dateText}，再正常选择 ${other} 列工序后保存或确认今日安排。${missingNote}`,
        hit ? 'info' : 'error'
      );
      status(`已从待办池载入 ${slot} 列任务「${task.name || taskId}」，默认 H1–H1，可在今日已选排程中调整车厢和时段。`);
    } catch (e) {
      showBacklogBanner(`待办任务载入失败：${e.message}`, 'error');
      status(`待办任务载入失败：${e.message}`, true);
    }
  }

  $('restore').onclick = () => run(async () => {
    const r = await api('daily/restore', { draft_name: $('drafts').value });
    $('planDate').value = r.state.plan_date;
    $('draftName').value = r.draft_name;
    const restoredPlan = r.state.confirmed_plan;
    state.confirmed = null;
    if (restoredPlan && restoredPlan.plan_id) {
      state.confirmed = {
        plan_id: restoredPlan.plan_id,
        revision: restoredPlan.revision,
        plan_date: restoredPlan.plan_date,
        status: restoredPlan.status,
      };
    }
    renderConfirmNote();

    const bomA = r.loaded.find(s => s.slot === 'A')?.bom_path || '';
    const bomB = r.loaded.find(s => s.slot === 'B')?.bom_path || '';
    if (bomA && bomA === bomB) {
      $('separateBomBox').open = false;
      $('sharedBomPath').value = bomA;
      const matchedOpt = [...$('sharedBomSelect').options].find(o => o.value === bomA);
      $('sharedBomSelect').value = matchedOpt ? bomA : (r.loaded[0]?.source_mode === 'builtin_demo' ? 'builtin_demo' : 'custom');
    } else if (bomA || bomB) {
      $('separateBomBox').open = true;
    }

    for (const t of r.state.trains) {
      const src = r.loaded.find(s => s.slot === t.slot);
      $(`mode${t.slot}`).value = src.source_mode;
      $(`plan${t.slot}`).value = src.plan_path;
      $(`bom${t.slot}`).value = src.bom_path;
      $(`trainId${t.slot}`).value = t.train_id;
      state.trains[t.slot].resolutions = src.reconciliation_resolutions || t.reconciliation_resolutions || { plan_unmapped: {}, bom_unscheduled: {} };
      install(t.slot, src, Object.fromEntries(t.selections.map(s => [s.process_id, s])));
      $(`day${t.slot}`).value = t.maintenance_day;
      renderSuggestions(t.slot);
      const batchId = t.batch_id || t.source?.batch_id || src.batch_id || '';
      if (batchId) {
        syncBatchSelect(t.slot, batchId, t.source?.batch_label || src.batch_label || '');
        state.trains[t.slot].batchId = batchId;
        state.trains[t.slot].batchLabel = t.source?.batch_label || src.batch_label || '';
      }
    }
    if (state.confirmed && state.confirmed.plan_id) {
      state.confirmed.signature = selectionSignature();
    }

    state.parameterId=r.state.parameter_version_id||'';
    const p = r.state.overlay_params || {};
    $('params').value = r.state.overlay_params ? JSON.stringify(p, null, 2) : '';
    $('mapPath').value = p.map_binding?.map_path || '';
    $('pickupName').value = p.pickup_name || '';
    $('deliveryName').value = p.delivery_name || '';
    $('routingMode').value = p.map_binding?.routing_mode || 'planned_roads';

    const brief = (r.state.production_brief && typeof r.state.production_brief === 'object') ? r.state.production_brief : {};
    $('cardTitle').value = brief.title || '架修今日生产计划卡';
    $('cardLead').value = brief.lead || '';
    $('cardSummaryNote').value = brief.note || '';
    $('cardTheme').value = brief.theme === 'dark' ? 'dark' : 'light';
    syncBriefFromDom();

    updateMapNames();
    syncVisualParamsFromJson();
    await inspectBom(true);
    for (const slot of ['A', 'B']) loadBatches(slot).catch(() => {});
    invalidate();
    status('已恢复两列车的计划草稿。可直接在步骤 ③ 修改今日工序；生成的快照需重新构建。');
  });

  $('export').onclick = () => {
    if (!state.snapshot) return;
    const blob = new Blob([JSON.stringify({
      daily_plan: state.snapshot.provenance.daily_plan,
      snapshot: state.snapshot.snapshot,
      provenance: state.snapshot.provenance,
    }, null, 2)], { type: 'application/json;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `生产组织排期_${$('planDate').value}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  $('drafts').onchange = gates;
  for (const id of ['planDate', 'pickupName', 'deliveryName', 'routingMode']) {
    $(id).addEventListener('input', invalidate);
  }
  $('params').addEventListener('input', () => {
    syncVisualParamsFromJson();
    invalidate();
  });
  $('lunchForbiddenCheck').addEventListener('change', () => {
    const obj = ensureEditableParamsObj();
    obj.lunch_break_forbidden = $('lunchForbiddenCheck').checked;
    writeParamsObj(obj, true);
  });
  $('autoMatchZonesBtn').onclick = () => autoMatchZones(false);
  $('calcMapRouteBtn').onclick = () => run(() => calcMapRoute());
  $('mapPath').onchange = () => {
    updateMapNames();
    invalidate();
  };
  $('demoParams').onclick = () => fillParams(false);
  $('fieldParams').onclick = () => fillParams(true);

  // 全局 state 若记录了已确认计划（plan_id/revision），页面加载时直接回显，避免重复确认。
  async function restoreConfirmedFromState(presets) {
    const globalState = presets?.state || presets?.workspace_state || null;
    const confirmed = globalState?.confirmed_plan || presets?.confirmed_plan || null;
    if (confirmed && confirmed.plan_id) {
      state.confirmed = {
        plan_id: confirmed.plan_id,
        revision: confirmed.revision,
        plan_date: confirmed.plan_date,
        status: confirmed.status,
      };
      renderConfirmNote();
      return;
    }
    try {
      const s = await apiRaw('state');
      const plan = s?.confirmed_plan || s?.completion?.confirmed_plan || null;
      if (plan && plan.plan_id) {
        state.confirmed = {
          plan_id: plan.plan_id,
          revision: plan.revision,
          plan_date: plan.plan_date,
          status: plan.status,
        };
        renderConfirmNote();
      }
    } catch {
      /* 全局 state 无该字段时保持未确认 */
    }
  }

  async function init() {
    try {
      const p = await api('presets');
      state.presets = p;
      state.token = p.token;
      state.library=await apiRaw('library/list',{});
      populateLocalPresets();
      for (const s of ['A', 'B']) {
        buildImportCard(s);
        buildPickPanel(s);
      }
      $('planDate').value = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
      $('mapPath').innerHTML += '<optgroup label="现有地图">'
        + p.map_projects.map(m => `<option value="${esc(m.path)}">${esc(m.name)}</option>`).join('')
        + '</optgroup>';
      syncVisualParamsFromJson();
      await refreshDrafts();
      await inspectBom(true);
      await restoreConfirmedFromState(p);
      const pid=new URLSearchParams(location.search).get('parameter_version_id');
      if(pid){
        const item=(await apiRaw('parameters/list',{})).items.find(i=>i.id===pid);
        if(!item) throw new Error('参数模板已失效');
        const cfg=item.overlay_params;
        if(cfg.scenario_kind!=='synthetic') throw new Error('现场参数暂不支持求解，请选择合成演示版本');
        state.parameterId=pid;
        $('params').value=JSON.stringify(cfg,null,2);
        $('mapPath').value=cfg.map_binding?.map_path||'';
        $('routingMode').value=cfg.map_binding?.routing_mode||'planned_roads';
        $('pickupName').value=cfg.pickup_name||cfg.map_binding?.pickup_name||'';
        $('deliveryName').value=cfg.delivery_name||cfg.map_binding?.delivery_name||'';
        updateMapNames();
        syncVisualParamsFromJson();
        $('templateInfo').textContent='当前模板 · '+item.name;
      }
      const urlDraft = new URLSearchParams(location.search).get('draft');
      const draftFound = Boolean(urlDraft && [...$('drafts').options].some(option => option.value === urlDraft));
      if (draftFound) {
        $('drafts').value = urlDraft;
        await $('restore').onclick();
      }
      for (const slot of ['A', 'B']) loadBatches(slot).catch(() => {});
      if (!urlDraft) status('按车号与批次分别载入已启用的计划和 BOM，再挑选今日工序。');
      if (urlDraft && !draftFound) {
        status(`未找到链接指定的日计划草稿「${urlDraft}」；可能已删除，请回到“生产安排”的最近工作重新选择。`, true);
      }
      gates();

      const backlogTaskId = new URLSearchParams(location.search).get('backlog_task');
      if (backlogTaskId) {
        state.backlogTask = backlogTaskId;
        status(`正在按待办任务 ${backlogTaskId} 载入对应列车计划…`);
        await consumeBacklogTask(backlogTaskId);
        gates();
      }
    } catch (e) {
      status(e.message, true);
    }
  }

  $('loadActive').onclick=()=>run(async()=>{
    if(Object.values(state.trains).some(t=>Object.keys(t.selections||{}).length)&&!confirm('重新载入将替换当前选择，继续吗？')) return;
    for(const slot of ['A','B']) await load(slot);
    $('stepPick').scrollIntoView();
  });
  init();
})();
