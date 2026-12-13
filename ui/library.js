'use strict';
/* 计划 / BOM 资料库：上传、版本配对、差异预览、二次确认激活、数据库状态。
   后端契约为主控实现的 /api/library/* 与 /api/data/*。 */
(function () {
  const P = window.Portal || {};
  const esc = P.esc || function (value) {
    return String(value === null || value === undefined ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  };
  const $ = function (id) { return document.getElementById(id); };
  const MAX_UPLOAD = 20 * 1024 * 1024;
  const DIFF_GROUPS = [
    { key: 'added', label: '新增', className: 'added' },
    { key: 'removed', label: '移除', className: 'removed' },
    { key: 'changed', label: '变更', className: 'changed' },
    { key: 'unresolved', label: '未解决', className: 'unresolved' },
  ];

  const state = {
    token: '',
    tokenPromise: null,
    files: [],
    bindings: [],
    filter: 'all',
    query: '',
    preview: null,
    request: null,
    previewHash: '',
    planLabel: '',
    bomLabel: '',
    bomLines: [],
    alerts: null,
    activating: false,
    loadingFiles: false,
  };

  function text(value) {
    return value === null || value === undefined ? '' : String(value);
  }

  function errorMessage(error) {
    if (error && error.name === 'TypeError') {
      return '无法连接本地服务，请确认页面服务仍在运行后重试。';
    }
    return error && error.message ? error.message : String(error);
  }

  function setStatus(element, message, kind) {
    if (!element) return;
    element.textContent = message || '';
    element.classList.remove('is-error', 'is-ok', 'is-warn');
    if (kind) element.classList.add('is-' + kind);
  }

  function setBusy(button, busy, busyLabel) {
    if (!button) return;
    if (busy) {
      if (!button.dataset.idleLabel) button.dataset.idleLabel = button.textContent;
      button.disabled = true;
      button.setAttribute('aria-busy', 'true');
      if (busyLabel) button.textContent = busyLabel;
    } else {
      button.disabled = false;
      button.removeAttribute('aria-busy');
      if (button.dataset.idleLabel) button.textContent = button.dataset.idleLabel;
    }
  }

  function formatBytes(value) {
    const bytes = Number(value);
    if (!Number.isFinite(bytes) || bytes < 0) return '—';
    if (bytes < 1024) return bytes + ' B';
    const units = ['KB', 'MB', 'GB', 'TB'];
    let size = bytes;
    let unit = -1;
    while (size >= 1024 && unit < units.length - 1) { size /= 1024; unit += 1; }
    return (size >= 10 ? size.toFixed(1) : size.toFixed(2)) + ' ' + units[unit];
  }

  function formatQty(value) {
    if (value === null || value === undefined || value === '') return '—';
    const number = Number(value);
    if (!Number.isFinite(number)) return text(value);
    return new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 4 }).format(number);
  }

  function formatTime(value) {
    return P.dateText ? P.dateText(value) : text(value) || '时间未记录';
  }

  function kindLabel(kind) {
    return kind === 'plan' ? '计划' : kind === 'bom' ? 'BOM' : text(kind) || '资料';
  }

  function fileName(id) {
    const file = state.files.find(function (item) { return String(item.id) === String(id); });
    return file ? text(file.name) : text(id) || '—';
  }

  function selectedOptionText(select) {
    if (!select || select.selectedIndex < 0) return '—';
    return text(select.options[select.selectedIndex].textContent);
  }

  function shortHash(hash) {
    const value = text(hash);
    if (value.length <= 22) return value || '—';
    return value.slice(0, 12) + '…' + value.slice(-6);
  }

  async function bootstrap() {
    if (state.token) return state.token;
    if (!state.tokenPromise) {
      state.tokenPromise = fetch('/api/portal/bootstrap').then(function (response) {
        if (!response.ok) throw new Error('无法读取门户会话（HTTP ' + response.status + '）');
        return response.json();
      }).then(function (payload) {
        state.token = payload.token || '';
        if (!state.token) throw new Error('门户会话未返回 token');
        const stamp = $('libStamp');
        if (stamp) stamp.textContent = '本地会话已建立 · ' + formatTime(new Date().toISOString());
        return state.token;
      }).catch(function (error) {
        state.tokenPromise = null;
        const stamp = $('libStamp');
        if (stamp) stamp.textContent = '本地会话不可用：' + errorMessage(error);
        throw error;
      });
    }
    return state.tokenPromise;
  }

  async function api(route, body) {
    await bootstrap();
    let response;
    try {
      response = await fetch('/api/' + route, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Editor-Token': state.token },
        body: JSON.stringify(body || {}),
      });
    } catch (error) {
      throw new Error('无法连接本地接口：' + errorMessage(error));
    }
    let payload = null;
    const raw = await response.text();
    if (raw) {
      try { payload = JSON.parse(raw); } catch (error) { payload = null; }
    }
    if (!response.ok) {
      const issue = (payload && payload.issue) || {};
      let message = issue.message || (payload && payload.error) || ('请求失败（HTTP ' + response.status + '）');
      if (response.status === 404) {
        message = '接口 /api/' + route + ' 尚未就绪（HTTP 404），请确认主控已合并资料库 API。';
      }
      const failure = new Error(message);
      failure.status = response.status;
      failure.code = issue.code || '';
      throw failure;
    }
    if (!payload || typeof payload !== 'object') throw new Error('接口 /api/' + route + ' 返回了非 JSON 内容');
    return payload;
  }

  /* ---------------- 导航与流程 ---------------- */
  function fixNav() {
    const nav = document.querySelector('.portal-nav');
    if (!nav) return;
    const links = nav.querySelector('.portal-links');
    if (links && !links.querySelector('a[href="/library"]')) {
      links.querySelectorAll('a[aria-current="page"]').forEach(function (item) {
        item.removeAttribute('aria-current');
      });
      const link = document.createElement('a');
      link.href = '/library';
      link.textContent = '资料库';
      link.setAttribute('aria-current', 'page');
      const foundation = links.querySelector('a[href="/foundation"]');
      if (foundation && foundation.nextSibling) foundation.after(link);
      else if (foundation) foundation.insertAdjacentElement('afterend', link);
      else links.append(link);
    }
    const crumbs = nav.querySelector('.portal-crumbs');
    if (crumbs && crumbs.textContent.indexOf('资料库') < 0) {
      const home = document.createElement('a');
      home.href = '/';
      home.textContent = '总览';
      const sep = document.createElement('span');
      sep.textContent = '/';
      sep.setAttribute('aria-hidden', 'true');
      const foundation = document.createElement('a');
      foundation.href = '/foundation';
      foundation.textContent = '基础信息导入';
      const sep2 = document.createElement('span');
      sep2.textContent = '/';
      sep2.setAttribute('aria-hidden', 'true');
      const current = document.createElement('span');
      current.className = 'crumb-current';
      current.textContent = '资料库与版本';
      current.setAttribute('aria-current', 'page');
      crumbs.replaceChildren(home, sep, foundation, sep2, current);
    }
  }

  /* ---------------- 文件库 ---------------- */
  function filteredFiles() {
    const query = state.query.trim().toLowerCase();
    return state.files.filter(function (file) {
      if (state.filter !== 'all' && file.kind !== state.filter) return false;
      if (!query) return true;
      const haystack = [file.name, file.kind, (file.sheets || []).join(' ')].join(' ').toLowerCase();
      return haystack.indexOf(query) >= 0;
    });
  }

  function fileRow(file) {
    const sheets = Array.isArray(file.sheets) ? file.sheets : [];
    const sheetNodes = sheets.length
      ? '<ul class="lib-sheet-list">' + sheets.map(function (sheet) {
        return '<li class="lib-sheet" title="' + esc(sheet) + '">' + esc(sheet) + '</li>';
      }).join('') + '</ul>'
      : '<span class="lib-muted">未解析出工作表</span>';
    const action = file.kind === 'plan'
      ? '<button class="portal-btn" type="button" data-pick-plan="' + esc(file.id) + '">选为计划</button>'
      : '<button class="portal-btn" type="button" data-pick-bom="' + esc(file.id) + '">选为 BOM</button>';
    return '<tr>'
      + '<td data-label="文件"><strong>' + esc(file.name || '未命名文件') + '</strong><div class="lib-muted">ID ' + esc(file.id) + '</div></td>'
      + '<td data-label="类型"><span class="lib-kind lib-kind-' + esc(file.kind === 'bom' ? 'bom' : 'plan') + '">' + esc(kindLabel(file.kind)) + '</span></td>'
      + '<td data-label="工作表">' + sheetNodes + '</td>'
      + '<td data-label="上传" class="lib-hide-sm">' + esc(formatTime(file.created_at)) + '</td>'
      + '<td data-label="配对"><div class="lib-row-actions">' + action + '</div></td>'
      + '</tr>';
  }

  function renderFiles() {
    const body = $('filesBody');
    if (!body) return;
    const files = filteredFiles();
    if (!files.length) {
      const message = state.files.length
        ? '没有匹配当前筛选的文件。'
        : '尚无文件。上传第一份计划或 BOM 后即可配对。';
      body.innerHTML = '<tr><td colspan="5"><p class="lib-muted">' + esc(message) + '</p></td></tr>';
      return;
    }
    body.innerHTML = files.map(fileRow).join('');
    const note = $('filesNote');
    if (note && !state.files.length) setStatus(note, '', '');
  }

  function fillVersionSelect(select, files, placeholder) {
    if (!select) return;
    const current = select.value;
    select.replaceChildren();
    select.add(new Option(placeholder, ''));
    files.forEach(function (file) {
      const sheets = Array.isArray(file.sheets) ? file.sheets.length : 0;
      select.add(new Option(file.name + ' · ' + sheets + ' 个工作表', String(file.id)));
    });
    if (current && files.some(function (file) { return String(file.id) === current; })) {
      select.value = current;
    } else if (files.length) {
      select.value = String(files[0].id);
    }
    select.disabled = !files.length;
  }

  function fillSheetSelect(select, fileId, placeholder) {
    if (!select) return;
    const file = state.files.find(function (item) { return String(item.id) === String(fileId); });
    const sheets = file && Array.isArray(file.sheets) ? file.sheets : [];
    select.replaceChildren();
    if (!sheets.length) {
      select.add(new Option(file ? '该文件无可用工作表' : '请先选择版本', ''));
      select.disabled = true;
      return;
    }
    if (sheets.length > 1) select.add(new Option(placeholder, ''));
    sheets.forEach(function (sheet) { select.add(new Option(sheet, sheet)); });
    if (sheets.length === 1) select.value = sheets[0];
    select.disabled = false;
  }

  function refreshPairingSelects(options) {
    const planFiles = state.files.filter(function (file) { return file.kind === 'plan'; });
    const bomFiles = state.files.filter(function (file) { return file.kind === 'bom'; });
    fillVersionSelect($('planVersion'), planFiles, planFiles.length ? '请选择计划版本' : '暂无计划文件');
    fillVersionSelect($('bomVersion'), bomFiles, bomFiles.length ? '请选择 BOM 版本' : '暂无 BOM 文件');
    fillSheetSelect($('planSheet'), $('planVersion').value, '请选择计划工作表');
    fillSheetSelect($('bomSheet'), $('bomVersion').value, '请选择 BOM 工作表');
    if (options && options.upload) {
      const target = options.upload;
      if (target.kind === 'plan') {
        $('planVersion').value = String(target.id);
        fillSheetSelect($('planSheet'), target.id, '请选择计划工作表');
      } else {
        $('bomVersion').value = String(target.id);
        fillSheetSelect($('bomSheet'), target.id, '请选择 BOM 工作表');
      }
    }
    updatePreviewAvailability();
  }

  function updatePreviewAvailability() {
    const button = $('previewBtn');
    if (!button) return;
    const hasPlan = state.files.some(function (file) { return file.kind === 'plan'; });
    const hasBom = state.files.some(function (file) { return file.kind === 'bom'; });
    if (button.getAttribute('aria-busy') === 'true') return;
    button.disabled = !(hasPlan && hasBom);
    if (!hasPlan || !hasBom) {
      button.title = '需要同时拥有计划与 BOM 文件才能预览';
    } else {
      button.removeAttribute('title');
    }
  }

  async function loadFiles(options) {
    if (state.loadingFiles) return;
    state.loadingFiles = true;
    const note = $('filesNote');
    setStatus(note, '正在读取已上传文件…', '');
    try {
      const payload = await api('library/list', {});
      state.files = Array.isArray(payload.files) ? payload.files : [];
      state.bindings = Array.isArray(payload.bindings) ? payload.bindings : [];
      renderFiles();
      renderBindings();
      refreshPairingSelects(options);
      setStatus(note, state.files.length
        ? '共 ' + state.files.length + ' 个文件（计划 ' + state.files.filter(function (f) { return f.kind === 'plan'; }).length
          + ' · BOM ' + state.files.filter(function (f) { return f.kind === 'bom'; }).length + '）。'
        : '', '');
    } catch (error) {
      state.files = [];
      state.bindings = [];
      $('filesBody').innerHTML = '<tr><td colspan="5"><p class="lib-muted">资料库列表暂不可用。</p></td></tr>';
      $('bindingsBody').innerHTML = '<tr><td colspan="6"><p class="lib-muted">绑定列表暂不可用。</p></td></tr>';
      refreshPairingSelects();
      setStatus(note, '读取失败：' + errorMessage(error), 'error');
      updatePreviewAvailability();
    } finally {
      state.loadingFiles = false;
    }
  }

  /* ---------------- 绑定 ---------------- */
  function renderBindings() {
    const body = $('bindingsBody');
    if (!body) return;
    const note = $('bindingsNote');
    if (!state.bindings.length) {
      body.innerHTML = '<tr><td colspan="6"><p class="lib-muted">尚无已激活绑定。完成一次预览并二次确认后，这里会显示车号、批次与 source_id。</p></td></tr>';
      setStatus(note, '', '');
      return;
    }
    body.innerHTML = state.bindings.map(function (binding) {
      const train = text(binding.train_id);
      return '<tr>'
        + '<td data-label="车号"><strong>' + esc(train) + '</strong> 车</td>'
        + '<td data-label="批次"><code>' + esc(binding.batch_id || '—') + '</code></td>'
        + '<td data-label="计划表">' + esc(binding.plan_sheet || '—') + '</td>'
        + '<td data-label="BOM 表">' + esc(binding.bom_sheet || '—') + '</td>'
        + '<td data-label="source"><code title="' + esc(binding.source_id) + '">' + esc(binding.source_id || '—') + '</code></td>'
        + '<td data-label="排期"><a class="portal-btn" href="/daily-plan">去排期</a></td>'
        + '</tr>';
    }).join('');
    setStatus(note, '共 ' + state.bindings.length + ' 条激活绑定。', '');
  }

  /* ---------------- 上传 ---------------- */
  function readBase64(file) {
    return new Promise(function (resolve, reject) {
      const reader = new FileReader();
      reader.onload = function () {
        const result = text(reader.result);
        const comma = result.indexOf(',');
        if (comma < 0) reject(new Error('文件读取结果不是 base64'));
        else resolve(result.slice(comma + 1));
      };
      reader.onerror = function () { reject(new Error('浏览器读取文件失败')); };
      reader.readAsDataURL(file);
    });
  }

  async function handleUpload(event) {
    event.preventDefault();
    const input = $('uploadFile');
    const file = input && input.files && input.files[0];
    const status = $('uploadStatus');
    if (!file) {
      setStatus(status, '请先选择一个 .xlsx 文件。', 'error');
      input.focus();
      return;
    }
    if (!/\.xlsx$/i.test(file.name)) {
      setStatus(status, '仅支持 .xlsx 文件，请重新选择。', 'error');
      return;
    }
    if (file.size > MAX_UPLOAD) {
      setStatus(status, '文件为 ' + formatBytes(file.size) + '，超过 ' + formatBytes(MAX_UPLOAD) + ' 的上传上限。', 'error');
      return;
    }
    const kind = $('uploadKind').value === 'bom' ? 'bom' : 'plan';
    const name = ($('uploadName').value || '').trim() || file.name;
    const button = $('uploadBtn');
    setBusy(button, true, '读取并上传…');
    setStatus(status, '正在读取「' + file.name + '」并提交 base64…', '');
    try {
      const content = await readBase64(file);
      const payload = await api('library/upload', { kind: kind, name: name, content: content });
      const uploaded = payload.file && payload.file.id ? payload.file : payload;
      setStatus(status, '已上传「' + (uploaded.name || name) + '」' + (uploaded.id ? '（ID ' + uploaded.id + '）' : '')
        + '，工作表：' + ((uploaded.sheets || []).join('、') || '未解析'), 'ok');
      input.value = '';
      $('uploadName').value = '';
      await loadFiles({ upload: uploaded.id ? uploaded : null });
    } catch (error) {
      setStatus(status, '上传失败：' + errorMessage(error), 'error');
    } finally {
      setBusy(button, false);
    }
  }

  /* ---------------- 映射 JSON ---------------- */
  function parseResolutions() {
    const raw = ($('resolutions').value || '').trim();
    if (!raw) return {};
    let parsed;
    try {
      parsed = JSON.parse(raw);
    } catch (error) {
      throw new Error('映射 JSON 不合法：' + error.message);
    }
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error('映射 JSON 必须是一个对象，例如 {}。');
    }
    return parsed;
  }

  function readResolutionsSafe() {
    try { return parseResolutions(); } catch (error) { return null; }
  }

  function resolutionEntry(map, keys) {
    if (!map || typeof map !== 'object') return null;
    for (let index = 0; index < keys.length; index += 1) {
      const key = keys[index];
      if (key === null || key === undefined || key === '') continue;
      const hit = map[String(key)];
      if (hit) return hit;
    }
    return null;
  }

  function ensureResolutionBucket(obj, key) {
    if (!obj[key] || typeof obj[key] !== 'object' || Array.isArray(obj[key])) obj[key] = {};
    return obj[key];
  }

  function writeResolutions(obj, message) {
    const out = obj && typeof obj === 'object' && !Array.isArray(obj) ? obj : {};
    ['plan_unmapped', 'bom_unscheduled'].forEach(function (key) {
      if (!out[key] || typeof out[key] !== 'object' || Array.isArray(out[key])) delete out[key];
      else if (!Object.keys(out[key]).length) delete out[key];
    });
    $('resolutions').value = Object.keys(out).length ? JSON.stringify(out, null, 2) : '{}';
    if (message) setStatus($('jsonStatus'), message, 'ok');
  }

  function optionHtml(value, label, current) {
    return '<option value="' + esc(value) + '"' + (String(current) === String(value) ? ' selected' : '') + '>'
      + esc(label) + '</option>';
  }

  function planStateLabel(entry, targetSelect) {
    if (!entry || !entry.action) return '待处理：保留未映射提示。';
    if (entry.action === 'confirm_non_delivery') return '已标记为非发料 / 委外 / 自备工序；重新预览后生效。';
    if (entry.action === 'bind_bom_node') {
      if (!entry.l2_code || !entry.target_code) return '请继续选择要绑定的 BOM 物料包。';
      const option = targetSelect && targetSelect.selectedOptions && targetSelect.selectedOptions[0];
      const label = option ? text(option.textContent).trim() : (entry.l2_code + ' / ' + entry.target_code);
      return '已绑定到 ' + label + '；重新预览后生效。';
    }
    return '已保留处置 ' + entry.action + '；重新预览后生效。';
  }

  function bomStateLabel(entry, targetSelect) {
    if (!entry || !entry.action) return '待处理：保留未排程提示。';
    if (entry.action === 'ignore') return '已标记为本车不配送 / 保持空排程；重新预览后生效。';
    if (entry.action === 'merge_into_process') {
      if (!entry.target_process_name) return '请继续选择要并入的已排程工序。';
      const option = targetSelect && targetSelect.selectedOptions && targetSelect.selectedOptions[0];
      const label = option ? text(option.textContent).trim() : entry.target_process_name;
      return '已选择并入 ' + label + '；重新预览后生效。';
    }
    return '已保留处置 ' + entry.action + '；请在单列工作台维护补排日块等附加字段。';
  }

  /* 逐条核对辅助：只改 #resolutions 的值，后端契约不变。 */
  function renderResolutionHelper(alerts) {
    state.alerts = alerts && typeof alerts === 'object' ? alerts : null;
    const host = $('resolutionList');
    const count = $('resolutionCount');
    const refresh = $('refreshResolutions');
    if (refresh) refresh.disabled = !state.alerts;
    if (!host) return;
    if (!state.alerts) {
      host.innerHTML = '<p class="lib-muted">预览成功后，这里会按“计划行未关联 BOM”“BOM 物料包未排程”分组列出待核对项。</p>';
      if (count) count.textContent = '先预览，待核对项会在这里列出';
      return;
    }
    const parsed = readResolutionsSafe();
    if (!parsed) {
      host.innerHTML = '<p class="lib-reconcile-error">当前高级 JSON 不合法，无法显示逐条核对控件；请点“恢复为空”或修正 JSON 后重试。</p>';
      if (count) count.textContent = 'JSON 不合法';
      return;
    }
    const planMap = parsed.plan_unmapped && typeof parsed.plan_unmapped === 'object' ? parsed.plan_unmapped : {};
    const bomMap = parsed.bom_unscheduled && typeof parsed.bom_unscheduled === 'object' ? parsed.bom_unscheduled : {};
    const planItems = Array.isArray(state.alerts.plan_unmapped_items) ? state.alerts.plan_unmapped_items : [];
    const bomGroups = Array.isArray(state.alerts.bom_unscheduled_groups) ? state.alerts.bom_unscheduled_groups : [];
    const bomTargets = Array.isArray(state.alerts.available_bom_l3_targets) ? state.alerts.available_bom_l3_targets : [];
    const scheduled = Array.isArray(state.alerts.available_scheduled_processes) ? state.alerts.available_scheduled_processes : [];
    if (count) {
      count.textContent = '计划行 ' + planItems.length + ' 项 · BOM 物料包 ' + bomGroups.length + ' 组';
    }
    if (!planItems.length && !bomGroups.length) {
      host.innerHTML = '<p class="lib-reconcile-ok">本次预览没有待人工核对的计划行或 BOM 物料包。</p>';
      return;
    }

    const targetOptions = function (current) {
      const rows = ['<option value="">选择关联的 BOM 物料包…</option>'];
      bomTargets.forEach(function (target) {
        const value = text(target.l2_code) + '|' + text(target.code);
        const label = (text(target.l2_name) || text(target.l2_code) || '未命名分支') + ' / '
          + (text(target.name) || text(target.code) || '未命名物料') + '（BOM 行 ' + text(target.bom_row || '—') + '）';
        rows.push(optionHtml(value, label, current));
      });
      if (current && !bomTargets.some(function (target) {
        return text(target.l2_code) + '|' + text(target.code) === current;
      })) {
        rows.push('<option value="' + esc(current) + '" selected>已保存目标 · ' + esc(current) + '</option>');
      }
      return rows.join('');
    };
    const processOptions = function (current) {
      const rows = ['<option value="">选择并入的已排程工序…</option>'];
      scheduled.forEach(function (item) {
        const name = text(item.process_name);
        rows.push(optionHtml(name, name + '（' + (text(item.region_title) || '区域未记录') + '）', current));
      });
      if (current && !scheduled.some(function (item) { return text(item.process_name) === current; })) {
        rows.push('<option value="' + esc(current) + '" selected>已保存工序 · ' + esc(current) + '</option>');
      }
      return rows.join('');
    };
    const planActionOptions = function (current) {
      const rows = [
        optionHtml('', '暂不处理（保留未映射提示）', current),
        optionHtml('confirm_non_delivery', '确认为非发料 / 委外 / 自备工序', current),
        optionHtml('bind_bom_node', '手动绑定到指定 BOM 物料包', current),
      ];
      if (current && !['', 'confirm_non_delivery', 'bind_bom_node'].includes(current)) {
        rows.push(optionHtml(current, '保留已有处置：' + current, current));
      }
      return rows.join('');
    };
    const bomActionOptions = function (current) {
      const rows = [
        optionHtml('', '暂不处理（保留未排程提示）', current),
        optionHtml('ignore', '本车不配送 / 保持空排程', current),
        optionHtml('merge_into_process', '随既有已排程工序合并配送', current),
      ];
      if (current && !['', 'ignore', 'merge_into_process'].includes(current)) {
        rows.push(optionHtml(current, '保留已有处置：' + current, current));
      }
      return rows.join('');
    };

    const planHtml = planItems.length
      ? '<section class="lib-reconcile-group" aria-label="计划行未关联 BOM"><h4>计划行未关联 BOM（' + planItems.length + ' 项）</h4>'
        + planItems.map(function (item) {
          const key = text(item.item_key || item.row);
          const saved = resolutionEntry(planMap, [key, item.row, item.process_name]) || {};
          const action = text(saved.action);
          const bindValue = action === 'bind_bom_node' && saved.l2_code && saved.target_code
            ? text(saved.l2_code) + '|' + text(saved.target_code) : '';
          const cars = Array.isArray(item.cars) && item.cars.length ? item.cars.join('/') + ' 厢' : '车厢未定';
          const reason = text(item.reason) || '计划工序未自动匹配到 BOM 物料包。';
          return '<article class="lib-reconcile-item" data-plan-key="' + esc(key) + '">'
            + '<div class="lib-reconcile-item-head"><span class="lib-reconcile-tag">计划行 ' + esc(item.row || '—') + '</span>'
            + '<strong>' + esc(item.process_name || '未命名工序') + '</strong>'
            + '<span class="lib-muted">' + esc((text(item.region_title) || '区域未记录') + ' · ' + cars) + '</span></div>'
            + '<p class="lib-hint">' + esc(reason) + '</p>'
            + '<div class="lib-reconcile-controls">'
            + '<label>处置方式<select data-plan-action>' + planActionOptions(action) + '</select></label>'
            + '<label data-plan-bind-box' + (action === 'bind_bom_node' ? '' : ' hidden') + '>绑定到 BOM 物料包<select data-plan-target>'
            + targetOptions(bindValue) + '</select></label>'
            + '</div>'
            + '<p class="lib-reconcile-state lib-muted" data-state>' + esc(planStateLabel(saved, null)) + '</p>'
            + '</article>';
        }).join('') + '</section>'
      : '';

    const bomHtml = bomGroups.length
      ? '<section class="lib-reconcile-group" aria-label="BOM 物料包未排程"><h4>BOM 物料包未在计划中排程（' + bomGroups.length + ' 组）</h4>'
        + bomGroups.map(function (group) {
          const key = text(group.group_key);
          const saved = resolutionEntry(bomMap, [key]) || {};
          const action = text(saved.action);
          const targetValue = action === 'merge_into_process' ? text(saved.target_process_name) : '';
          const nodes = Array.isArray(group.nodes) ? group.nodes : [];
          const nodeText = nodes.slice(0, 6).map(function (node) {
            return (text(node.l2_name) || text(node.l2_code) || '未命名分支') + ' / '
              + (text(node.name) || text(node.code) || '未命名物料') + '（BOM 行 ' + text(node.bom_row || '—') + '）';
          }).join('；') + (nodes.length > 6 ? '；另有 ' + (nodes.length - 6) + ' 个节点' : '');
          return '<article class="lib-reconcile-item" data-bom-group="' + esc(key) + '">'
            + '<div class="lib-reconcile-item-head"><span class="lib-reconcile-tag">BOM 物料包</span>'
            + '<strong>' + esc(group.group_name || key || '未命名物料包') + '</strong>'
            + '<span class="lib-muted">' + esc(text(group.reason_label) || '计划未排程') + '</span></div>'
            + '<p class="lib-hint">' + esc(nodeText || '未返回节点明细') + '</p>'
            + '<div class="lib-reconcile-controls">'
            + '<label>处置方式<select data-bom-action>' + bomActionOptions(action) + '</select></label>'
            + '<label data-bom-merge-box' + (action === 'merge_into_process' ? '' : ' hidden') + '>并入已排程工序<select data-bom-target>'
            + processOptions(targetValue) + '</select></label>'
            + '</div>'
            + '<p class="lib-reconcile-state lib-muted" data-state>' + esc(bomStateLabel(saved, null)) + '</p>'
            + '</article>';
        }).join('') + '</section>'
      : '';

    host.innerHTML = planHtml + bomHtml;
  }

  function refreshResolutionCardState(card) {
    if (!card) return;
    const parsed = readResolutionsSafe();
    if (!parsed) return;
    const stateNode = card.querySelector('[data-state]');
    if (!stateNode) return;
    if (card.hasAttribute('data-plan-key')) {
      const key = card.getAttribute('data-plan-key');
      const saved = resolutionEntry(parsed.plan_unmapped || {}, [key]) || {};
      stateNode.textContent = planStateLabel(saved, card.querySelector('[data-plan-target]'));
    } else {
      const key = card.getAttribute('data-bom-group');
      const saved = resolutionEntry(parsed.bom_unscheduled || {}, [key]) || {};
      stateNode.textContent = bomStateLabel(saved, card.querySelector('[data-bom-target]'));
    }
  }

  function applyPlanResolution(card) {
    const key = card.getAttribute('data-plan-key');
    const actionSelect = card.querySelector('[data-plan-action]');
    const targetSelect = card.querySelector('[data-plan-target]');
    const bindBox = card.querySelector('[data-plan-bind-box]');
    const action = actionSelect ? actionSelect.value : '';
    if (bindBox) bindBox.hidden = action !== 'bind_bom_node';
    const parsed = readResolutionsSafe();
    if (!parsed) {
      setStatus($('jsonStatus'), '映射 JSON 不合法，无法把逐条核对写回；请先修正 JSON 或点“恢复为空”。', 'error');
      return;
    }
    const bucket = ensureResolutionBucket(parsed, 'plan_unmapped');
    if (!action) {
      delete bucket[key];
    } else if (action === 'bind_bom_node') {
      const raw = targetSelect ? targetSelect.value : '';
      const cut = raw.indexOf('|');
      if (cut < 0) {
        delete bucket[key];
        setStatus($('jsonStatus'), '已选择“绑定 BOM 物料包”，请继续选择具体物料包后再预览。', 'warn');
      } else {
        bucket[key] = { action: action, l2_code: raw.slice(0, cut), target_code: raw.slice(cut + 1) };
      }
    } else {
      bucket[key] = { action: action };
    }
    writeResolutions(parsed, '逐条核对已同步到高级 JSON。');
    refreshResolutionCardState(card);
    if (state.previewHash) invalidatePreview();
  }

  function applyBomResolution(card) {
    const key = card.getAttribute('data-bom-group');
    const actionSelect = card.querySelector('[data-bom-action]');
    const targetSelect = card.querySelector('[data-bom-target]');
    const mergeBox = card.querySelector('[data-bom-merge-box]');
    const action = actionSelect ? actionSelect.value : '';
    if (mergeBox) mergeBox.hidden = action !== 'merge_into_process';
    const parsed = readResolutionsSafe();
    if (!parsed) {
      setStatus($('jsonStatus'), '映射 JSON 不合法，无法把逐条核对写回；请先修正 JSON 或点“恢复为空”。', 'error');
      return;
    }
    const bucket = ensureResolutionBucket(parsed, 'bom_unscheduled');
    if (!action) {
      delete bucket[key];
    } else if (action === 'ignore') {
      bucket[key] = { action: 'ignore' };
    } else if (action === 'merge_into_process') {
      const target = targetSelect ? targetSelect.value : '';
      if (!target) {
        delete bucket[key];
        setStatus($('jsonStatus'), '已选择“合并配送”，请继续选择要并入的已排程工序后再预览。', 'warn');
      } else {
        bucket[key] = { action: 'merge_into_process', target_process_name: target };
      }
    } else {
      /* 例如 schedule_on_day：保留已有附加字段，不在本页改写日块。 */
      if (!bucket[key]) bucket[key] = { action: action };
    }
    writeResolutions(parsed, '逐条核对已同步到高级 JSON。');
    refreshResolutionCardState(card);
    if (state.previewHash) invalidatePreview();
  }

  /* ---------------- 预览 ---------------- */
  function collectRequest() {
    const rawTrain = ($('trainId').value || '').trim().replace(/车$/, '');
    if (!/^\d+$/.test(rawTrain)) throw new Error('请输入 1–99 的列车车号。');
    const train = Number(rawTrain);
    if (train < 1 || train > 99) throw new Error('列车车号必须在 1–99 之间。');
    const planVersion = $('planVersion').value;
    const bomVersion = $('bomVersion').value;
    if (!planVersion) throw new Error('请选择计划版本。');
    if (!bomVersion) throw new Error('请选择 BOM 版本。');
    if (String(planVersion) === String(bomVersion)) throw new Error('计划版本与 BOM 版本不能是同一个文件。');
    const planSheet = $('planSheet').value;
    const bomSheet = $('bomSheet').value;
    if (!planSheet) throw new Error('请选择计划工作表。');
    if (!bomSheet) throw new Error('请选择 BOM 工作表。');
    return {
      train_id: String(train).padStart(2, '0'),
      plan_version_id: planVersion,
      bom_version_id: bomVersion,
      plan_sheet: planSheet,
      bom_sheet: bomSheet,
      slot: 'A',
      cross_train_confirmed: !!$('crossTrain').checked,
      new_batch: !!$('newBatch').checked,
      reconciliation_resolutions: parseResolutions(),
    };
  }

  function diffItems(diff, key) {
    const items = diff && Array.isArray(diff[key]) ? diff[key] : [];
    return items.map(function (item) {
      if (typeof item === 'string') return item;
      if (item && typeof item === 'object') {
        return text(item.label || item.name || item.code || item.id || JSON.stringify(item));
      }
      return text(item);
    });
  }

  function renderDiffLists(diff) {
    const host = $('diffLists');
    if (!host) return;
    let total = 0;
    host.innerHTML = DIFF_GROUPS.map(function (group) {
      const items = diffItems(diff, group.key);
      total += items.length;
      const shown = items.slice(0, 80);
      const list = shown.length
        ? '<ul>' + shown.map(function (item) { return '<li>' + esc(item) + '</li>'; }).join('') + '</ul>'
        : '<ul><li class="lib-muted">无</li></ul>';
      const more = items.length > shown.length
        ? '<p class="lib-more">另有 ' + (items.length - shown.length) + ' 项未展开，请调整映射或缩小范围。</p>'
        : '';
      return '<details class="lib-diff-group ' + group.className + '"' + (items.length && items.length <= 8 ? ' open' : '') + '>'
        + '<summary><span>' + group.label + '</span><span class="lib-muted">' + items.length + ' 项</span></summary>'
        + list + more + '</details>';
    }).join('');
    const label = $('diffTotalLabel');
    if (label) label.textContent = '共 ' + total + ' 项';
  }

  function renderOps(catalog) {
    const body = $('opsBody');
    const count = $('opsCount');
    if (!body) return;
    const items = Array.isArray(catalog) ? catalog : [];
    if (count) count.textContent = items.length + ' 项';
    if (!items.length) {
      body.innerHTML = '<tr><td colspan="4" class="lib-muted">预览未返回工序目录。</td></tr>';
      return;
    }
    const shown = items.slice(0, 300);
    body.innerHTML = shown.map(function (item) {
      const place = [item.region, item.workstation].filter(Boolean).join(' / ') || '—';
      const source = item.source === 'bom' ? 'BOM' : item.source === 'plan' ? '计划' : text(item.source) || '—';
      return '<tr>'
        + '<td><strong>' + esc(item.name || item.process_id || '未命名工序') + '</strong>'
        + (item.row ? '<div class="lib-muted">行 ' + esc(item.row) + '</div>' : '') + '</td>'
        + '<td>' + esc(source) + '</td>'
        + '<td>' + esc(place) + '</td>'
        + '<td>' + esc(item.category_label || item.tier_label || '—') + '</td>'
        + '</tr>';
    }).join('') + (items.length > shown.length
      ? '<tr><td colspan="4" class="lib-muted">仅显示前 ' + shown.length + ' 项，共 ' + items.length + ' 项。</td></tr>'
      : '');
    if (count) count.textContent = (items.length > shown.length ? shown.length + ' / ' : '') + items.length + ' 项';
  }

  function renderBom(query) {
    const body = $('bomBody');
    const count = $('bomCount');
    const status = $('bomStatus');
    if (!body) return;
    const needle = text(query || '').trim().toLowerCase();
    const all = state.bomLines;
    const matched = needle
      ? all.filter(function (line) {
        return [line.name, line.code, line.unit, line.qty_raw, line.level].join(' ').toLowerCase().indexOf(needle) >= 0;
      })
      : all;
    if (count) count.textContent = (needle ? matched.length + ' / ' : '') + all.length + ' 行';
    if (!matched.length) {
      body.innerHTML = '<tr><td colspan="5" class="lib-muted">' + (all.length ? '没有匹配的 BOM 行。' : '预览未返回 BOM 行。') + '</td></tr>';
      setStatus(status, '', '');
      return;
    }
    const shown = matched.slice(0, 300);
    body.innerHTML = shown.map(function (line) {
      return '<tr>'
        + '<td><strong>' + esc(line.name || '—') + '</strong></td>'
        + '<td><code>' + esc(line.code || '—') + '</code></td>'
        + '<td>' + esc(line.unit || '—') + '</td>'
        + '<td>' + esc(formatQty(line.qty_raw)) + '</td>'
        + '<td>' + esc(line.level === null || line.level === undefined ? '—' : line.level) + '</td>'
        + '</tr>';
    }).join('') + (matched.length > shown.length
      ? '<tr><td colspan="5" class="lib-muted">仅显示前 ' + shown.length + ' 行，请输入关键字缩小范围（共 ' + matched.length + ' 行）。</td></tr>'
      : '');
    if (status) setStatus(status, needle
      ? '匹配 ' + matched.length + ' 行' + (matched.length > shown.length ? '，显示前 ' + shown.length + ' 行。' : '。')
      : '', '');
  }

  function setHash(element, hash, emptyLabel) {
    if (!element) return;
    element.replaceChildren();
    const code = document.createElement('code');
    code.textContent = hash || emptyLabel || '—';
    code.title = hash || '';
    element.append(code);
  }

  function updateActivationSummary() {
    const request = state.request;
    const preview = state.preview;
    if (!request || !preview) return;
    $('sumTrain').textContent = request.train_id + ' 车 · ' + (request.new_batch ? '将新建批次' : '并入当前批次');
    $('sumPlan').textContent = (state.planLabel || selectedOptionText($('planVersion'))) + ' / ' + request.plan_sheet;
    $('sumBom').textContent = (state.bomLabel || selectedOptionText($('bomVersion'))) + ' / ' + request.bom_sheet;
    setHash($('sumHash'), state.previewHash, '尚未预览');
    const diff = preview.diff || {};
    const counts = DIFF_GROUPS.map(function (group) { return group.label + ' ' + diffItems(diff, group.key).length; });
    $('sumDiff').textContent = counts.join(' · ');
  }

  function lockActivation(message) {
    state.previewHash = '';
    const confirm = $('confirmReview');
    confirm.checked = false;
    confirm.disabled = true;
    $('activateBtn').disabled = true;
    setHash($('sumHash'), '', '尚未预览');
    if (message) setStatus($('activateStatus'), message, 'warn');
  }

  function invalidatePreview() {
    if (!state.preview) return;
    lockActivation('配对条件或映射已修改，原 preview_hash 已作废；请重新预览后再激活。');
    setStatus($('pairingStatus'), '配对条件已修改，请重新预览后再激活。', 'warn');
    $('confirmReview').checked = false;
    $('activateBtn').disabled = true;
  }

  function showPreviewEmpty(message) {
    const empty = $('previewEmpty');
    const panel = $('previewPanel');
    if (empty) {
      empty.hidden = false;
      const title = empty.querySelector('strong');
      const body = empty.querySelector('p');
      if (title) title.textContent = message ? '预览未生成' : '尚未预览';
      if (body) {
        body.textContent = message || '在上方选择计划版本、BOM 版本与工作表，点击“预览差异”。这里会显示新增、移除、变更、未解决项，以及可查询的工序和 BOM 行。';
      }
    }
    if (panel) panel.hidden = true;
  }

  async function runPreview(event) {
    if (event) event.preventDefault();
    const pairingStatus = $('pairingStatus');
    let request;
    try {
      request = collectRequest();
    } catch (error) {
      setStatus(pairingStatus, error.message, 'error');
      setStatus($('jsonStatus'), '', '');
      if (state.preview) lockActivation('当前输入未通过校验，原预览已作废；请修正后重新预览。');
      if (/JSON/.test(error.message) && $('jsonDetails')) $('jsonDetails').open = true;
      const field = /JSON/.test(error.message) ? $('resolutions') : /车号/.test(error.message) ? $('trainId') : null;
      if (field) field.focus();
      return;
    }
    const button = $('previewBtn');
    setBusy(button, true, '预览中…');
    setStatus(pairingStatus, '正在比对计划与 BOM，并生成差异与核对清单…', '');
    try {
      const payload = await api('library/preview', request);
      state.preview = payload;
      state.request = request;
      state.planLabel = selectedOptionText($('planVersion'));
      state.bomLabel = selectedOptionText($('bomVersion'));
      state.previewHash = text(payload.preview_hash || payload.hash || '');
      state.bomLines = Array.isArray(payload.bom_lines) ? payload.bom_lines : [];
      state.alerts = payload.reconciliation && typeof payload.reconciliation === 'object' ? payload.reconciliation : {};

      const diff = payload.diff || {};
      DIFF_GROUPS.forEach(function (group) {
        const target = $('diff' + group.key.charAt(0).toUpperCase() + group.key.slice(1));
        if (target) target.textContent = diffItems(diff, group.key).length;
      });
      $('previewTrain').textContent = request.train_id + ' 车 · ' + (request.new_batch ? '新批次' : '当前批次');
      $('previewPlan').textContent = '计划：' + request.plan_sheet;
      $('previewBom').textContent = 'BOM：' + request.bom_sheet;
      setHash($('previewHash'), state.previewHash);
      const totalDiff = DIFF_GROUPS.reduce(function (sum, group) { return sum + diffItems(diff, group.key).length; }, 0);
      $('previewSub').textContent = '预览于 ' + formatTime(new Date().toISOString())
        + ' · 差异 ' + totalDiff + ' 项 · 工序 ' + (payload.catalog || []).length
        + ' 项 · BOM ' + state.bomLines.length + ' 行';
      renderDiffLists(diff);
      renderOps(payload.catalog);
      renderBom($('bomSearch').value || '');
      renderResolutionHelper(state.alerts);
      $('previewEmpty').hidden = true;
      $('previewPanel').hidden = false;
      updateActivationSummary();

      const confirm = $('confirmReview');
      confirm.checked = false;
      confirm.disabled = !state.previewHash;
      $('activateBtn').disabled = true;
      if (state.previewHash) {
        setStatus($('activateStatus'), '预览已生成。请核对差异、工序与 BOM 行，然后勾选左侧确认。', '');
      } else {
        setStatus($('activateStatus'), '预览未返回 preview_hash。为避免误激活，本页已锁定激活按钮，请重新预览。', 'warn');
      }
      setStatus(pairingStatus, '预览完成：新增 ' + diffItems(diff, 'added').length
        + ' · 移除 ' + diffItems(diff, 'removed').length
        + ' · 变更 ' + diffItems(diff, 'changed').length
        + ' · 未解决 ' + diffItems(diff, 'unresolved').length, 'ok');
      if (window.matchMedia && window.matchMedia('(max-width: 1024px)').matches) {
        $('library-preview').scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    } catch (error) {
      state.preview = null;
      state.request = null;
      state.bomLines = [];
      state.alerts = null;
      renderResolutionHelper(null);
      showPreviewEmpty('预览失败：' + errorMessage(error));
      lockActivation('预览失败，已锁定激活。请修正后重新预览。');
      setStatus(pairingStatus, '预览失败：' + errorMessage(error), 'error');
    } finally {
      setBusy(button, false);
      updatePreviewAvailability();
    }
  }

  function resetPreview(userAction) {
    state.preview = null;
    state.request = null;
    state.previewHash = '';
    state.planLabel = '';
    state.bomLabel = '';
    state.bomLines = [];
    state.alerts = null;
    renderResolutionHelper(null);
    showPreviewEmpty('');
    lockActivation('');
    const confirm = $('confirmReview');
    confirm.checked = false;
    confirm.disabled = true;
    $('activateBtn').disabled = true;
    ['sumTrain', 'sumPlan', 'sumBom', 'sumDiff'].forEach(function (id) {
      const node = $(id); if (node) node.textContent = '—';
    });
    setHash($('sumHash'), '', '尚未预览');
    setStatus($('activateStatus'), '', '');
    if (userAction) setStatus($('pairingStatus'), '已重置预览。修改版本或映射后请重新预览。', '');
  }

  /* ---------------- 激活 ---------------- */
  function openActivateDialog() {
    if (!state.preview || !state.request) {
      setStatus($('activateStatus'), '请先完成预览。', 'warn');
      return;
    }
    if (!state.previewHash) {
      setStatus($('activateStatus'), '缺少 preview_hash，无法激活；请重新预览。', 'error');
      return;
    }
    if (!$('confirmReview').checked) {
      setStatus($('activateStatus'), '请先勾选“我已核对差异、工序与 BOM 行”。', 'warn');
      $('confirmReview').focus();
      return;
    }
    const request = state.request;
    const diff = state.preview.diff || {};
    $('dialogTrain').textContent = request.train_id + ' 车 · ' + (request.new_batch ? '新建批次' : '并入当前批次');
    $('dialogPlan').textContent = (state.planLabel || selectedOptionText($('planVersion'))) + ' / ' + request.plan_sheet;
    $('dialogBom').textContent = (state.bomLabel || selectedOptionText($('bomVersion'))) + ' / ' + request.bom_sheet;
    $('dialogBatch').textContent = request.new_batch ? '新建批次' : '并入当前批次';
    $('dialogDiff').textContent = DIFF_GROUPS.map(function (group) {
      return group.label + ' ' + diffItems(diff, group.key).length;
    }).join(' · ');
    $('dialogHash').textContent = state.previewHash;
    $('dialogHash').title = state.previewHash;
    const dialog = $('activateDialog');
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
    $('confirmActivate').focus();
  }

  async function confirmActivate() {
    if (state.activating || !state.preview || !state.request || !state.previewHash) return;
    state.activating = true;
    const button = $('confirmActivate');
    const dialog = $('activateDialog');
    const idle = button.textContent;
    button.disabled = true;
    button.textContent = '激活中…';
    try {
      const payload = await api('library/activate', Object.assign({}, state.request, {
        preview_hash: state.previewHash,
      }));
      const parts = [];
      if (payload.batch_id) parts.push('绑定批次 ' + payload.batch_id);
      if (payload.source_id) parts.push('source_id ' + payload.source_id);
      setStatus($('activateStatus'), '已核对并激活 ' + state.request.train_id + ' 车的工作簿'
        + (parts.length ? '（' + parts.join(' · ') + '）' : '') + '。可前往当日排期继续选用。', 'ok');
      const confirm = $('confirmReview');
      confirm.checked = false;
      confirm.disabled = true;
      $('activateBtn').disabled = true;
      state.previewHash = '';
      if (typeof dialog.close === 'function') dialog.close();
      else dialog.removeAttribute('open');
      await loadFiles();
      await loadStatus();
      if (window.matchMedia && window.matchMedia('(max-width: 1024px)').matches) {
        $('library-activate').scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    } catch (error) {
      setStatus($('activateStatus'), '激活失败：' + errorMessage(error), 'error');
      if (typeof dialog.close === 'function') dialog.close();
      else dialog.removeAttribute('open');
    } finally {
      state.activating = false;
      button.disabled = false;
      button.textContent = idle;
    }
  }

  /* ---------------- 数据库状态 ---------------- */
  function renderStatus(payload) {
    const data = payload && payload.data ? payload.data : payload || {};
    $('dbPath').textContent = data.database_path || '—';
    $('dbPath').title = data.database_path || '';
    $('dbSchema').textContent = data.schema_version === null || data.schema_version === undefined ? '—' : data.schema_version + (data.dataset_label ? ' · ' + data.dataset_label : '');
    $('dbSize').textContent = formatBytes(data.size_bytes);
    $('dbUpdated').textContent = data.updated_at ? formatTime(data.updated_at) : '—';
    const backups = Array.isArray(data.backups) ? data.backups : [];
    const list = $('backupList');
    list.replaceChildren();
    if (!backups.length) {
      const item = document.createElement('li');
      item.className = 'lib-muted';
      item.textContent = '暂无备份';
      list.append(item);
      return;
    }
    backups.forEach(function (backup) {
      const item = document.createElement('li');
      item.textContent = typeof backup === 'string' ? backup : text(backup.name || backup.id || JSON.stringify(backup));
      item.title = item.textContent;
      list.append(item);
    });
  }

  async function loadStatus(options) {
    const preserve = !!(options && options.preserve);
    if (!preserve) setStatus($('dataStatus'), '正在读取数据库状态…', '');
    try {
      const payload = await api('data/status', {});
      renderStatus(payload);
      if (!preserve) setStatus($('dataStatus'), '', '');
      return true;
    } catch (error) {
      ['dbPath', 'dbSchema', 'dbSize', 'dbUpdated'].forEach(function (id) { $(id).textContent = '—'; });
      $('backupList').innerHTML = '<li class="lib-muted">状态不可用</li>';
      setStatus($('dataStatus'), '读取失败：' + errorMessage(error), 'error');
      return false;
    }
  }

  async function createBackup() {
    const button = $('backupBtn');
    setBusy(button, true, '备份中…');
    setStatus($('dataStatus'), '正在创建本地数据库备份…', '');
    try {
      const payload = await api('data/backup', {});
      const name = payload.name || (payload.backup && payload.backup.name) || payload.path || '';
      const refreshed = await loadStatus({ preserve: true });
      setStatus($('dataStatus'), '备份已创建' + (name ? '：' + name : '') + '。'
        + (refreshed ? '' : '（数据库状态刷新失败，请稍后手动刷新。）'), refreshed ? 'ok' : 'warn');
    } catch (error) {
      setStatus($('dataStatus'), '备份失败：' + errorMessage(error), 'error');
    } finally {
      setBusy(button, false);
    }
  }

  /* ---------------- 事件绑定 ---------------- */
  function bindEvents() {
    $('uploadForm').addEventListener('submit', handleUpload);
    $('refreshFiles').addEventListener('click', function () { loadFiles(); });
    $('backupBtn').addEventListener('click', createBackup);

    document.querySelectorAll('[data-file-filter]').forEach(function (button) {
      button.addEventListener('click', function () {
        state.filter = button.getAttribute('data-file-filter') || 'all';
        document.querySelectorAll('[data-file-filter]').forEach(function (item) {
          item.setAttribute('aria-pressed', item === button ? 'true' : 'false');
        });
        renderFiles();
      });
    });
    $('fileSearch').addEventListener('input', function () {
      state.query = $('fileSearch').value || '';
      renderFiles();
    });

    $('filesBody').addEventListener('click', function (event) {
      const plan = event.target.closest('[data-pick-plan]');
      const bom = event.target.closest('[data-pick-bom]');
      if (!plan && !bom) return;
      if (plan) {
        $('planVersion').value = plan.getAttribute('data-pick-plan');
        fillSheetSelect($('planSheet'), $('planVersion').value, '请选择计划工作表');
      } else {
        $('bomVersion').value = bom.getAttribute('data-pick-bom');
        fillSheetSelect($('bomSheet'), $('bomVersion').value, '请选择 BOM 工作表');
      }
      $('library-pairing').scrollIntoView({ behavior: 'smooth', block: 'start' });
      setStatus($('pairingStatus'), '已从文件库填入版本，请确认工作表与车号后预览。', '');
    });

    $('planVersion').addEventListener('change', function () {
      fillSheetSelect($('planSheet'), $('planVersion').value, '请选择计划工作表');
    });
    $('bomVersion').addEventListener('change', function () {
      fillSheetSelect($('bomSheet'), $('bomVersion').value, '请选择 BOM 工作表');
    });
    ['trainId', 'planVersion', 'bomVersion', 'planSheet', 'bomSheet', 'crossTrain', 'newBatch', 'resolutions'].forEach(function (id) {
      $(id).addEventListener('change', invalidatePreview);
    });

    $('pairingForm').addEventListener('submit', runPreview);
    $('resetBtn').addEventListener('click', function () { resetPreview(true); });
    $('resetJson').addEventListener('click', function () {
      $('resolutions').value = '{}';
      setStatus($('jsonStatus'), '已恢复为空对象；逐条核对已清空。', '');
      renderResolutionHelper(state.alerts);
      if (state.previewHash) invalidatePreview();
    });
    $('validateJson').addEventListener('click', function () {
      try {
        const parsed = parseResolutions();
        setStatus($('jsonStatus'), 'JSON 合法，包含 ' + Object.keys(parsed).length + ' 个顶层键。', 'ok');
        if (state.alerts) renderResolutionHelper(state.alerts);
      } catch (error) {
        setStatus($('jsonStatus'), error.message, 'error');
        if ($('jsonDetails')) $('jsonDetails').open = true;
        $('resolutions').focus();
      }
    });
    $('refreshResolutions').addEventListener('click', function () {
      if (!state.alerts) return;
      renderResolutionHelper(state.alerts);
      setStatus($('jsonStatus'), '已按当前高级 JSON 刷新待核对项。', 'ok');
    });
    $('resolutionList').addEventListener('change', function (event) {
      const target = event.target;
      if (!target || !target.closest) return;
      const planCard = target.closest('[data-plan-key]');
      const bomCard = target.closest('[data-bom-group]');
      if (planCard) applyPlanResolution(planCard);
      else if (bomCard) applyBomResolution(bomCard);
    });
    let resolutionTimer = null;
    $('resolutions').addEventListener('input', function () {
      clearTimeout(resolutionTimer);
      resolutionTimer = setTimeout(function () {
        const parsed = readResolutionsSafe();
        if (!parsed) {
          setStatus($('jsonStatus'), 'JSON 解析失败：请检查括号、逗号与引号；保存与预览会被拦截。', 'error');
          return;
        }
        setStatus($('jsonStatus'), 'JSON 有效 · 顶层 ' + Object.keys(parsed).length + ' 个字段。', 'ok');
        if (state.alerts) renderResolutionHelper(state.alerts);
        if (state.previewHash) invalidatePreview();
      }, 240);
    });

    $('confirmReview').addEventListener('change', function () {
      $('activateBtn').disabled = !($('confirmReview').checked && state.preview && state.previewHash);
    });
    $('activateBtn').addEventListener('click', openActivateDialog);
    $('confirmActivate').addEventListener('click', confirmActivate);
    $('activateDialog').addEventListener('close', function () {
      $('confirmActivate').disabled = false;
      if (state.activating) return;
      $('activateBtn').disabled = !($('confirmReview').checked && state.preview && state.previewHash);
    });
    $('bomSearch').addEventListener('input', function () { renderBom($('bomSearch').value || ''); });
  }

  function init() {
    fixNav();
    bindEvents();
    resetPreview(false);
    loadFiles();
    loadStatus();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
