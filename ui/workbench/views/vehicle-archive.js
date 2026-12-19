'use strict';
/* 完工交付归档查看页：归档车辆台账、完工记录详情、记录单上传入库与车辆关联 */
(function () {
  const WB = window.WB;
  if (!WB) return;

  const $ = function (id) { return document.getElementById(id); };
  const esc = WB.esc;

  const RECORD_TYPES = {
    delivery_sheet: '完工交付单',
    preacceptance: '预验收报告',
    quality_check: '质量检验单',
    material_settle: '物料结算单',
    other: '其他归档附件',
  };

  const state = {
    active: [],
    archived: [],
    totalRecords: 0,
    scope: 'archived', // 'archived' | 'all'
    search: '',
    selectedBatchId: '',
    detail: null,
    uploading: false,
  };

  function bytesText(size) {
    const n = Number(size);
    if (!Number.isFinite(n) || n < 0) return '—';
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
    return (n / (1024 * 1024)).toFixed(2) + ' MB';
  }

  function recordTypeLabel(type) {
    return RECORD_TYPES[type] || type || '归档记录单';
  }

  function setMsg(text, kind) {
    const box = $('vaMsg');
    if (!box) return;
    if (!text) { box.hidden = true; box.textContent = ''; return; }
    box.hidden = false;
    box.className = 'wb-alert ' + (kind === 'error' ? 'is-error' : kind === 'warn' ? 'is-warn' : kind === 'ok' ? 'is-ok' : 'is-info');
    box.textContent = text;
  }

  let listVersion = 0;
  let detailVersion = 0;

  function targetName(s) {
    return s.train_id + ' 车 · ' + (s.batch_label || s.batch_id);
  }

  function isCurrent(id) {
    return state.selectedBatchId === id && state.detail && state.detail.summary.batch_id === id &&
      filteredBatches().some(b => b.batch_id === id);
  }

  function filteredBatches() {
    const pool = state.scope === 'all' ? state.archived.concat(state.active) : state.archived.slice();
    const q = String(state.search || '').trim().toLowerCase();
    if (!q) return pool;
    return pool.filter(function (b) {
      return [b.train_id, b.batch_label, b.delivered_date, b.archive_note, b.batch_id].join(' ').toLowerCase().includes(q);
    });
  }

  function renderSidebar() {
    const listHost = $('vaBatchList');
    const summaryHost = $('vaListSummary');
    if (!listHost) return;
    const list = filteredBatches();
    if (summaryHost) {
      summaryHost.textContent = '已归档交付 ' + state.archived.length + ' 列 · 在修 ' + state.active.length + ' 列 · 记录单 ' + state.totalRecords + ' 份';
    }
    if (!list.length) {
      listHost.innerHTML = '<div class="wb-empty">' +
        (state.scope === 'archived' && !state.archived.length
          ? '尚无已归档交付的车辆。可切到“全部车辆”或在「系统与数据维护」中归档已完成交付的车辆。'
          : '当前筛选条件下没有匹配的车辆批次。') + '</div>';
      return;
    }
    listHost.innerHTML = list.map(function (b) {
      const active = b.batch_id === state.selectedBatchId;
      const isArchived = b.batch_status === 'archived';
      const pct = b.percent === null || b.percent === undefined ? '待核对' : (b.percent + '%');
      return '<button type="button" class="va-batch-btn' + (active ? ' is-active' : '') + (isArchived ? ' is-archived' : '') + '" data-va-batch="' + esc(b.batch_id) + '">' +
        '<div class="va-batch-top"><strong>' + esc(b.train_id) + ' 车</strong>' +
        '<span class="wb-badge ' + (isArchived ? 'is-ok' : 'is-info') + '">' + (isArchived ? '已归档交付' : '在修中') + '</span></div>' +
        '<div class="va-batch-label">' + esc(b.batch_label || b.batch_id) + '</div>' +
        '<small>' + esc(isArchived ? ('交付 ' + (b.delivered_date || '—')) : ('进度 ' + pct)) + ' · 完工 ' + esc(pct) + ' · 记录单 ' + esc(b.record_count || 0) + ' 份</small>' +
        '</button>';
    }).join('');
  }

  function renderDetail() {
    const host = $('vaDetail');
    if (!host) return;
    if (!state.detail || !state.detail.summary) {
      host.innerHTML = '<div class="wb-empty">请从左侧选择一列已归档（或在修）车辆查看完工记录、历史实绩与关联记录单。</div>';
      return;
    }
    const s = state.detail.summary;
    const plans = state.detail.plans || [];
    const tasks = state.detail.tasks || [];
    const records = state.detail.records || [];
    const isArchived = s.batch_status === 'archived';
    const pct = s.percent === null || s.percent === undefined ? '待核对' : (s.percent + '%');
    const meter = s.percent === null || s.percent === undefined ? 0 : Math.max(0, Math.min(100, Number(s.percent)));
    const completedTasks = tasks.filter(function (t) { return t.status === 'completed'; }).length;

    const plansHtml = plans.length
      ? '<div class="wb-table-wrap ops-table-region" tabindex="0" role="region" aria-label="历史计划与实绩台账"><table class="wb-table"><thead><tr><th>计划日期</th><th>计划名称</th><th>状态</th><th>实绩日期</th><th>完工车厢</th></tr></thead><tbody>' +
        plans.map(function (p) {
          const reviewed = p.status === 'reviewed';
          return '<tr><td>' + esc(p.plan_date || '—') + '</td>' +
            '<td><strong>' + esc(p.display_name || p.plan_id) + '</strong><div class="ops-proc-sub">Rev ' + esc(p.revision || 1) + ' · ' + esc(p.op_count || 0) + ' 道工序</div></td>' +
            '<td><span class="wb-badge ' + (reviewed ? 'is-ok' : 'is-warn') + '">' + (reviewed ? '已确认回顾' : '待回顾') + '</span></td>' +
            '<td>' + esc(p.actual_date || '—') + '</td>' +
            '<td>' + esc(p.total_cars ? (p.completed_cars + '/' + p.total_cars + ' 厢') : '—') + '</td></tr>';
        }).join('') + '</tbody></table></div>'
      : '<div class="wb-empty">该车辆批次暂无历史生产计划记录。</div>';

    const tasksHtml = tasks.length
      ? '<details class="va-tasks-details"><summary>展开工序完工明细（已完成 ' + completedTasks + ' / ' + tasks.length + ' 道工序）</summary>' +
        '<div class="wb-table-wrap ops-table-region" tabindex="0" role="region" aria-label="工序完工明细" style="margin-top:8px"><table class="wb-table"><thead><tr><th>工序名称</th><th>适用车厢</th><th>已完成车厢</th><th>状态</th></tr></thead><tbody>' +
        tasks.map(function (t) {
          const done = t.status === 'completed';
          return '<tr><td><strong>' + esc(t.name) + '</strong></td>' +
            '<td>' + esc((t.cars || []).join('/') || '—') + '</td>' +
            '<td>' + esc((t.completed_cars || []).join('/') || '—') + '</td>' +
            '<td><span class="wb-badge ' + (done ? 'is-ok' : 'is-warn') + '">' + (done ? '已完成' : esc(t.status || '未完成')) + '</span></td></tr>';
        }).join('') + '</tbody></table></div></details>'
      : '';

    const recordsHtml = records.length
      ? '<div class="wb-table-wrap ops-table-region" tabindex="0" role="region" aria-label="已关联完工记录单"><table class="wb-table"><thead><tr><th>记录单标题 / 文件名</th><th>类型</th><th>大小</th><th>上传时间（北京时间）</th><th>备注</th><th>操作</th></tr></thead><tbody>' +
        records.map(function (r) {
          return '<tr><td><strong>' + esc(r.title) + '</strong><div class="ops-proc-sub">' + esc(r.file_name) + '</div></td>' +
            '<td><span class="wb-badge is-info">' + esc(recordTypeLabel(r.record_type)) + '</span></td>' +
            '<td>' + esc(bytesText(r.size_bytes)) + '</td>' +
            '<td>' + esc(WB.dateText(r.uploaded_at)) + '</td>' +
            '<td>' + esc(r.notes || '—') + '</td>' +
            '<td><div class="wb-inline-actions">' +
            '<button type="button" class="wb-btn wb-btn-sm" data-rec-act="download" data-rec-id="' + esc(r.id) + '">下载</button>' +
            '<button type="button" class="wb-btn wb-btn-sm wb-btn-danger" data-rec-act="delete" data-rec-id="' + esc(r.id) + '">删除</button>' +
            '</div></td></tr>';
        }).join('') + '</tbody></table></div>'
      : '<div class="wb-empty">该车辆尚未上传关联记录单。可使用上方表单上传 PDF / 图片 / Word / Excel 等交付记录单入库。</div>';

    host.innerHTML =
      '<div class="va-detail-head"><div>' +
      '<div class="ops-meta"><span class="wb-badge ' + (isArchived ? 'is-ok' : 'is-info') + '">' + (isArchived ? '已归档交付' : '在修活跃批次') + '</span>' +
      (s.delivered_date ? '<span class="wb-badge">交付日期 ' + esc(s.delivered_date) + '</span>' : '') +
      (s.archived_at ? '<span class="ops-proc-sub">归档于（北京时间）' + esc(WB.dateText(s.archived_at)) + '</span>' : '') + '</div>' +
      '<h3>' + esc(s.train_id) + ' 车 · ' + esc(s.batch_label || s.batch_id) + '</h3>' +
      (!isArchived && !s.can_archive ? '<p class="ops-proc-sub">' + esc(s.archive_block_reason) + '</p>' : '') +
      (s.archive_note ? '<p class="va-archive-note">交付备注：' + esc(s.archive_note) + '</p>' : '') +
      '</div><div class="wb-inline-actions">' +
      (isArchived
        ? '<button type="button" class="wb-btn wb-btn-sm" data-va-act="unarchive" data-batch-id="' + esc(s.batch_id) + '">取消归档</button>'
        : '<button type="button" class="wb-btn wb-btn-sm wb-btn-primary" data-va-act="archive" data-batch-id="' + esc(s.batch_id) + '"' + (s.can_archive ? '' : ' disabled') + '>归档交付</button>') +
      '</div></div>' +
      '<div class="va-kpi-strip">' +
      '<div class="va-kpi"><span>整体完工率</span><strong>' + esc(pct) + '</strong><div class="ov-progress-meter" style="margin:6px 0 0"><span style="width:' + meter + '%"></span></div></div>' +
      '<div class="va-kpi"><span>工序车厢完成</span><strong>' + esc(s.completed) + ' / ' + esc(s.total) + '</strong><small>已完成 ' + completedTasks + '/' + tasks.length + ' 道工序</small></div>' +
      '<div class="va-kpi"><span>修程起止周期</span><strong>' + esc(s.duration_days || 0) + ' 天</strong><small>' + esc(s.start_date ? (s.start_date + ' ~ ' + (s.end_date || s.start_date)) : '尚无排产日期') + '</small></div>' +
      '<div class="va-kpi"><span>计划 / 关联记录单</span><strong>' + plans.length + ' / ' + records.length + '</strong><small>份计划 · 份入库记录单</small></div>' +
      '</div>' +
      '<section class="va-block"><div class="wb-card-header"><div><h4 class="wb-card-title">完工记录单（入库关联车辆）</h4><p class="wb-card-subtitle">上传的完工交付单、预验收报告或质量检验单存入本地 SQLite 数据库并自动关联当前车辆（' + esc(s.train_id) + ' 车）。</p></div></div>' +
      '<form id="vaUploadForm" class="va-upload-form">' +
      '<div class="wb-form-grid">' +
      '<label class="wb-field"><span>记录单标题</span><input id="vaRecTitle" class="wb-input" type="text" maxlength="120" placeholder="如：' + esc(s.train_id) + '车完工交付验收单" required></label>' +
      '<label class="wb-field"><span>记录单类型</span><select id="vaRecType" class="wb-select">' +
      Object.keys(RECORD_TYPES).map(function (k) { return '<option value="' + esc(k) + '">' + esc(RECORD_TYPES[k]) + '</option>'; }).join('') +
      '</select></label>' +
      '<label class="wb-field"><span>选择记录单文件（≤ 20 MB）</span><input id="vaRecFile" class="wb-input" type="file" required></label>' +
      '<label class="wb-field"><span>备注说明（可选）</span><input id="vaRecNotes" class="wb-input" type="text" maxlength="400" placeholder="签署人、单号或验收说明"></label>' +
      '</div>' +
      '<div class="wb-inline-actions" style="margin-top:8px"><button id="vaUploadBtn" type="submit" class="wb-btn wb-btn-primary">上传记录单并关联 ' + esc(s.train_id) + ' 车</button>' +
      '<span class="ops-meta">文件二进制内容直接写入数据库 objects 表并随数据库备份一并保护。</span></div></form>' +
      '<div style="margin-top:10px">' + recordsHtml + '</div>' +
      '<details class="va-api-note"><summary>外部接口说明（记录单入库关联车辆 API）</summary>' +
      '<ul><li><code>POST /api/archive/upload-record</code>：参数 <code>{ batch_id | train_id, title, record_type, file_name, mime_type, content_base64, notes }</code>，存入数据库并关联车辆。</li>' +
      '<li><code>POST /api/archive/records</code>：按 <code>batch_id</code> 或 <code>train_id</code> 查询已关联记录单清单。</li>' +
      '<li><code>POST /api/archive/download-record</code>：按 <code>record_id</code> 读取记录单原文（Base64）。</li></ul></details>' +
      '</section>' +
      '<section class="va-block"><div class="wb-card-header"><div><h4 class="wb-card-title">历史计划与实绩台账</h4><p class="wb-card-subtitle">只读保留该车辆全部已确认与已回顾日计划。</p></div></div>' +
      plansHtml + tasksHtml + '</section>';

    const form = $('vaUploadForm');
    if (form) form.onsubmit = onUploadSubmit;
  }

  function fileToBase64(file) {
    return new Promise(function (resolve, reject) {
      const reader = new FileReader();
      reader.onload = function () {
        const res = String(reader.result || '');
        const idx = res.indexOf(',');
        resolve(idx >= 0 ? res.slice(idx + 1) : res);
      };
      reader.onerror = function () { reject(new Error('文件读取失败')); };
      reader.readAsDataURL(file);
    });
  }

  async function onUploadSubmit(event) {
    event.preventDefault();
    if (state.uploading || !state.detail || !state.detail.summary) return;
    const s = state.detail.summary;
    const titleEl = $('vaRecTitle');
    const typeEl = $('vaRecType');
    const fileEl = $('vaRecFile');
    const notesEl = $('vaRecNotes');
    const file = fileEl && fileEl.files && fileEl.files[0];
    if (!file) return WB.toast('请先选择要上传的记录单文件。', 'warn');
    if (file.size > 20 * 1024 * 1024) return WB.toast('文件不能超过 20 MB。', 'error');
    const title = (titleEl && titleEl.value || '').trim() || file.name;
    state.uploading = true;
    const btn = $('vaUploadBtn');
    if (btn) btn.disabled = true;
    setMsg('正在上传记录单并关联至 ' + s.train_id + ' 车…', 'info');
    try {
      const b64 = await fileToBase64(file);
      if (!isCurrent(s.batch_id)) return WB.toast('当前车辆已切换，已取消上传。', 'warn');
      await WB.post('archive/upload-record', {
        batch_id: s.batch_id,
        train_id: s.train_id,
        title: title,
        record_type: typeEl ? typeEl.value : 'delivery_sheet',
        file_name: file.name,
        mime_type: file.type || 'application/octet-stream',
        content_base64: b64,
        notes: (notesEl && notesEl.value || '').trim(),
      });
      setMsg('记录单「' + title + '」已存入数据库并关联 ' + s.train_id + ' 车。', 'ok');
      WB.toast('记录单已上传入库', 'ok');
      await loadList();
      WB.emit('archive-changed', { batch_id: s.batch_id });
    } catch (err) {
      setMsg('上传记录单失败：' + (err && err.message ? err.message : String(err)), 'error');
      WB.toast('上传失败：' + (err && err.message ? err.message : ''), 'error');
    } finally {
      state.uploading = false;
      if (btn) btn.disabled = false;
    }
  }

  async function downloadRecord(recordId) {
    try {
      const res = await WB.post('archive/download-record', { record_id: recordId });
      const bin = atob(res.content_base64 || '');
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
      const blob = new Blob([bytes], { type: res.mime_type || 'application/octet-stream' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = res.file_name || 'record';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
    } catch (err) {
      WB.toast('下载记录单失败：' + err.message, 'error');
    }
  }

  async function deleteRecord(recordId) {
    const s = state.detail.summary;
    const record = state.detail.records.find(r => r.id === recordId);
    if (!record || !isCurrent(s.batch_id)) return;
    const ok = await WB.confirmDialog({
      title: '删除该关联记录单？',
      message: '确认从 ' + targetName(s) + ' 移除「' + record.title + '」？删除后需重新上传。',
      confirmText: '确认删除',
      cancelText: '返回保留',
      danger: true,
    });
    if (!ok || !isCurrent(s.batch_id)) return;
    try {
      await WB.post('archive/delete-record', { record_id: recordId });
      WB.toast('记录单已删除', 'ok');
      await loadList();
      WB.emit('archive-changed', { batch_id: s.batch_id });
    } catch (err) {
      WB.toast('删除记录单失败：' + err.message, 'error');
    }
  }

  async function archiveCurrent(batchId) {
    if (!isCurrent(batchId) || !state.detail.summary.can_archive) return;
    const s = state.detail.summary;
    const todayStr = (WB.state && WB.state.date) || new Date().toLocaleDateString('sv-SE');
    const values = await WB.promptDialog({
      title: '归档交付 · ' + targetName(s),
      message: '归档后该车辆将移出日常待办池，进入完工交付归档台账。',
      fields: [
        { name: 'delivered_date', label: '交付归档日期', type: 'date', value: s.completed_date || todayStr, required: true },
        { name: 'note', label: '交付备注', value: '', placeholder: '例如：整车完工交付验收通过', required: false, maxLength: 300 },
      ],
      confirmText: '确认归档',
    });
    if (!values || !isCurrent(batchId)) return;
    try {
      await WB.post('archive/archive-batch', { batch_id: batchId, delivered_date: values.delivered_date, note: values.note || '' });
      WB.toast('车辆已归档交付', 'ok');
      await loadList(batchId);
      WB.emit('archive-changed', { batch_id: batchId });
    } catch (err) {
      setMsg('归档失败：' + err.message, 'error');
      WB.toast('归档失败：' + err.message, 'error');
    }
  }

  async function unarchiveCurrent(batchId) {
    if (!isCurrent(batchId)) return;
    const ok = await WB.confirmDialog({
      title: '恢复在修 · ' + targetName(state.detail.summary),
      message: '恢复后该车辆将重新回到活跃列表；已上传的记录单继续保留。',
      confirmText: '确认恢复',
      cancelText: '返回保留',
    });
    if (!ok || !isCurrent(batchId)) return;
    try {
      await WB.post('archive/unarchive-batch', { batch_id: batchId, reason: '用户从归档页恢复' });
      WB.toast('已取消归档', 'ok');
      await loadList(batchId);
      WB.emit('archive-changed', { batch_id: batchId });
    } catch (err) {
      setMsg('取消归档失败：' + err.message, 'error');
    }
  }

  async function openBatch(batchId) {
    const request = ++detailVersion;
    state.selectedBatchId = batchId;
    state.detail = null;
    renderSidebar();
    const host = $('vaDetail');
    if (!batchId) {
      host.innerHTML = '<div class="wb-empty">当前筛选下没有可查看的车辆，请调整筛选条件。</div>';
      return;
    }
    host.innerHTML = '<div class="wb-empty">正在读取车辆记录…</div>';
    try {
      const detail = await WB.post('archive/detail', { batch_id: batchId });
      if (request !== detailVersion) return;
      if (detail.summary.batch_id !== batchId) throw new Error('批次不匹配，请重新选择');
      state.detail = detail;
      renderDetail();
    } catch (err) {
      if (request !== detailVersion) return;
      host.innerHTML = '<div class="wb-alert is-error">读取车辆归档详情失败：' + esc(err.message) + '</div>';
      return false;
    }
  }

  function syncSelection(preferred, reload) {
    const rows = filteredBatches();
    const hit = rows.find(b => b.batch_id === (preferred || state.selectedBatchId));
    if (!reload && hit && isCurrent(hit.batch_id)) return renderSidebar();
    return openBatch((hit || rows[0] || {}).batch_id || '');
  }

  async function loadList(preferredBatchId) {
    const request = ++listVersion;
    const before = detailVersion;
    try {
      const res = await WB.post('archive/list', {});
      if (request !== listVersion) return false;
      state.active = res.active_batches || [];
      state.archived = res.archived_batches || [];
      state.totalRecords = Number(res.total_records || 0);
      const preferred = before === detailVersion ? preferredBatchId : '';
      if (preferred && state.active.some(b => b.batch_id === preferred) && state.scope === 'archived') {
        state.scope = 'all';
        $('vaScopeSelect').value = 'all';
      }
      return await syncSelection(preferred, true);
    } catch (err) {
      if (request === listVersion) setMsg('读取车辆归档列表失败：' + err.message, 'error');
      return false;
    }
  }

  function mount(container) {
    container.innerHTML =
      '<section class="wb-card rv-header"><div><h2>完工交付归档与记录单管理</h2><p>集中查阅已归档交付车辆的修程实绩与历史计划，并将完工交付单、验收报告上传至数据库关联车辆。</p></div>' +
      '<div class="wb-inline-actions">' +
      '<button id="vaRefresh" type="button" class="wb-btn wb-btn-sm">刷新归档</button>' +
      '<button id="vaGoAdmin" type="button" class="wb-btn wb-btn-sm">去数据维护归档</button>' +
      '<button id="vaGoDashboard" type="button" class="wb-btn wb-btn-sm wb-btn-primary">打开项目总览</button>' +
      '</div></section>' +
      '<div id="vaMsg" class="wb-alert" hidden></div>' +
      '<div class="va-layout">' +
      '<aside class="wb-card va-sidebar">' +
      '<div class="wb-card-header"><div><h3 class="wb-card-title">归档车辆列表</h3><p id="vaListSummary" class="wb-card-subtitle">正在读取…</p></div></div>' +
      '<search class="va-filters" aria-label="归档车辆筛选">' +
      '<select id="vaScopeSelect" class="wb-select" aria-label="按归档范围筛选"><option value="archived">仅已归档交付车辆</option><option value="all">全部车辆（含在修）</option></select>' +
      '<input id="vaSearch" class="wb-input" type="search" placeholder="搜索车号 / 批次 / 备注" aria-label="搜索归档车辆" autocorrect="off" autocapitalize="none" spellcheck="false">' +
      '</search>' +
      '<div id="vaBatchList" class="va-batch-list"><div class="wb-empty">正在读取车辆…</div></div>' +
      '</aside>' +
      '<div id="vaDetail" class="wb-card"><div class="wb-empty">正在加载完工记录…</div></div>' +
      '</div>';

    $('vaRefresh').onclick = function () { loadList(state.selectedBatchId); };
    $('vaGoAdmin').onclick = function () { WB.navigate('system-admin', {}); };
    $('vaGoDashboard').onclick = function () { WB.navigate('overview', {}); };
    $('vaScopeSelect').onchange = function () {
      state.scope = this.value || 'archived';
      syncSelection();
    };
    $('vaSearch').oninput = function () {
      state.search = this.value || '';
      syncSelection();
    };
    $('vaBatchList').addEventListener('click', function (event) {
      const btn = event.target.closest('[data-va-batch]');
      if (btn) openBatch(btn.getAttribute('data-va-batch'));
    });
    $('vaDetail').addEventListener('click', function (event) {
      const recBtn = event.target.closest('[data-rec-act]');
      if (recBtn) {
        const act = recBtn.getAttribute('data-rec-act');
        const recId = recBtn.getAttribute('data-rec-id');
        if (act === 'download') downloadRecord(recId);
        else if (act === 'delete') deleteRecord(recId);
        return;
      }
      const vaBtn = event.target.closest('[data-va-act]');
      if (vaBtn) {
        const act = vaBtn.getAttribute('data-va-act');
        const bid = vaBtn.getAttribute('data-batch-id');
        if (act === 'archive') archiveCurrent(bid);
        else if (act === 'unarchive') unarchiveCurrent(bid);
      }
    });
  }

  WB.registerView('vehicle-archive', {
    title: '完工交付归档',
    mount: mount,
    onRefresh: function () { return loadList(); },
    onShow: async function (params) {
      const p = params || {};
      if (p.batch_id) state.search = $('vaSearch').value = '';
      await loadList(p.batch_id || '');
    },
  });
})();
