'use strict';
/* W2-3 系统与数据维护视图：运行环境标识、数据库状态、备份/恢复/清缓存/历史归档，
   以及默认折叠的算法基准验证记录。
   接口：POST /api/data/status、/api/data/set-env-mode、/api/data/backup、/api/data/clear-cache、
        /api/data/migrate、/api/data/restore、/api/runs/list。
   页面只使用中文业务用语，不出现命令行、脚本名或开发术语。 */
(function () {
  const WB = window.WB;
  if (!WB) return;

  const $ = function (id) { return document.getElementById(id); };

  const ENV_HINTS = {
    demo: '演示环境用于流程演练：单据自动加印演示水印，不写入现场正式台账。',
    trial: '试运行环境用于车间对照试运行，使用独立数据集，不确认未来日期的实绩。',
    production: '正式生产环境：现场正式台账与排产数据，变更前请确认已备份。',
  };

  const KIND_LABELS = {
    input_excel: '历史计划与物料工作簿',
    legacy_drafts: '历史配送试点草稿',
    legacy_replays: '历史求解回放记录',
    legacy_maps: '历史场地图纸',
  };

  const RUN_KIND_LABELS = {
    grid: '网格路径求解',
    benchmark: '基准算例求解',
    delivery: '运输配送求解',
    plant: '厂内调度求解',
  };

  const RUN_STATUS_LABELS = {
    running: '运行中',
    optimal: '已求得最优方案',
    feasible: '已求得可用方案',
    infeasible: '无可行方案',
    success: '已完成',
    failed: '失败',
    cancelled: '已取消',
    interrupted: '已中断',
  };

  const S = {
    status: null,
    archive: { active_batches: [], archived_batches: [], total_records: 0 },
    busy: false,
  };

  function esc(value) {
    return WB.esc(value);
  }

  function kindLabel(kind) {
    return KIND_LABELS[kind] || '其他归档资料';
  }

  function runKindLabel(kind) {
    return RUN_KIND_LABELS[kind] || '其他求解运行';
  }

  function runStatusLabel(status) {
    const key = String(status || '').trim().toLowerCase();
    return RUN_STATUS_LABELS[key] || (key ? '已结束（' + status + '）' : '已结束');
  }

  function statusClass(status) {
    const key = String(status || '').trim().toLowerCase();
    if (key === 'failed') return 'is-danger';
    if (key === 'cancelled' || key === 'interrupted' || key === 'infeasible') return 'is-warn';
    if (key === 'running') return 'is-info';
    return 'is-ok';
  }

  function bytesText(value) {
    const size = Number(value);
    if (!Number.isFinite(size) || size < 0) return '—';
    if (size < 1024) return size + ' 字节';
    if (size < 1024 * 1024) return (size / 1024).toFixed(1) + ' KB';
    return (size / (1024 * 1024)).toFixed(2) + ' MB';
  }

  function setHint(message, kind) {
    const host = $('saHint');
    if (!host) return;
    host.hidden = !message;
    host.className = 'wb-alert' + (kind ? ' ' + kind : '');
    host.textContent = message || '';
  }

  function setNote(message, kind) {
    const host = $('saStatusNote');
    if (!host) return;
    host.className = 'fc-hint' + (kind ? ' ' + kind : '');
    host.textContent = message || '';
  }

  function failure(error, action) {
    console.error('[system-admin]', action, error);
    const message = error && error.message ? error.message : String(error);
    WB.toast(action + '失败：' + message, 'error');
    setNote(action + '失败：' + message, 'is-error');
  }

  /* ------------------------------------------------------------------ */
  /* 环境与数据库状态                                                     */
  /* ------------------------------------------------------------------ */
  function renderStatus(info) {
    const status = info && typeof info === 'object' ? info : {};
    S.status = status;
    const mode = status.env_mode || WB.state.env_mode || 'demo';
    const label = status.env_mode_label || WB.envLabelZh(mode);
    const migrations = status.migration && typeof status.migration === 'object' ? status.migration : {};
    const migrationEntries = Object.keys(migrations);
    const totalArchived = migrationEntries.reduce(function (sum, key) {
      const value = Number(migrations[key]);
      return sum + (Number.isFinite(value) ? value : 0);
    }, 0);
    const backups = Array.isArray(status.backups) ? status.backups : [];

    const kpis = [
      { label: '当前运行环境', value: label, note: ENV_HINTS[mode] || '按现场要求确认环境标识。' },
      { label: '数据集名称', value: status.dataset_label || '未命名数据集', note: '顶栏环境徽章会随此处切换即时更新。' },
      { label: '业务记录概况', value: String(status.revision === undefined ? '—' : status.revision) + ' 次变更', note: '已归档资料 ' + totalArchived + ' 份；数据库结构版本 ' + (status.schema_version || '—') + '。' },
      { label: '数据库占用', value: bytesText(status.size_bytes), note: '最近写入：' + WB.dateText(status.updated_at) },
    ];
    $('saKpiGrid').innerHTML = kpis.map(function (item) {
      return '<div class="wb-kpi"><div class="wb-kpi-label">' + esc(item.label) + '</div>'
        + '<div class="wb-kpi-value">' + esc(item.value) + '</div>'
        + '<div class="wb-kpi-note">' + esc(item.note) + '</div></div>';
    }).join('');

    $('saEnvMode').value = mode;
    $('saDatasetLabel').value = status.dataset_label || '';
    $('saEnvHint').textContent = ENV_HINTS[mode] || ENV_HINTS.demo;

    const groups = migrationEntries.length
      ? migrationEntries.map(function (key) { return esc(kindLabel(key)) + ' ' + esc(migrations[key]) + ' 份'; }).join(' · ')
      : '尚未扫描导入历史归档资料。';
    $('saArchiveSummary').textContent = '资料归档分类：' + groups;

    const ab = status.auto_backup && typeof status.auto_backup === 'object' ? status.auto_backup : null;
    const abNote = $('saAutoBackupNote');
    if (abNote) {
      if (ab && ab.enabled) {
        const wk = ab.current_week || '';
        const stateText = ab.current_week_backed_up
          ? ('本周（' + wk + '）已完成自动备份：' + (ab.latest_weekly || '') + '（' + WB.dateText(ab.latest_weekly_at) + '）')
          : ('本周（' + wk + '）将在首次业务写入前自动生成' + (ab.latest_weekly ? '；上次周备：' + ab.latest_weekly : ''));
        abNote.textContent = '自动备份策略：' + (ab.label || '每周自动热备份（保留最近 8 周）') + ' · ' + stateText + '（手动备份与恢复前备份不会自动清理）。';
      } else {
        abNote.textContent = '自动备份策略：每周自动热备份（保留最近 8 周）。';
      }
    }

    renderBackups(backups);
  }

  function updateRestoreButton() {
    const btn = $('saRestoreBtn');
    btn.disabled = !$('saBackupSelect').value || Boolean(WB.state.restartRequired);
    btn.title = btn.disabled ? '请先选择要恢复的备份文件' : '核对所选备份后恢复数据库';
  }

  function renderBackups(backups) {
    const list = $('saBackupList');
    const select = $('saBackupSelect');
    if (!list || !select) return;
    if (!backups.length) {
      list.innerHTML = '<p class="fc-hint">暂无数据库备份。可点击上方「立即创建数据库备份」生成第一份。</p>';
      select.innerHTML = '<option value="">暂无可恢复的备份</option>';
      updateRestoreButton();
      return;
    }
    list.innerHTML = backups.map(function (item) {
      return '<div class="fc-backup-row"><span class="fc-backup-name">' + esc(item.name) + '</span>'
        + '<span class="wb-inline-actions"><span class="fc-backup-meta">' + esc(WB.dateText(item.created_at)) + ' · ' + bytesText(item.size_bytes) + '</span>'
        + '<button class="wb-btn wb-btn-sm" type="button" data-bk-act="rename" data-bk-name="' + esc(item.name) + '">重命名</button>'
        + '<button class="wb-btn wb-btn-sm wb-btn-danger" type="button" data-bk-act="delete" data-bk-name="' + esc(item.name) + '">删除</button></span></div>';
    }).join('');
    const current = select.value;
    select.innerHTML = '<option value="">请选择要恢复的备份文件</option>'
      + backups.map(function (item) {
        return '<option value="' + esc(item.name) + '">' + esc(item.name) + ' · ' + bytesText(item.size_bytes) + '</option>';
      }).join('');
    select.value = backups.some(function (item) { return item.name === current; }) ? current : '';
    updateRestoreButton();
  }

  async function refreshStatus(quiet, force) {
    if (S.busy && !force) return;
    const prevBusy = S.busy;
    S.busy = true;
    if (!quiet) setNote('正在读取当前环境与数据库状态…', '');
    try {
      const info = await WB.post('data/status', {});
      renderStatus(info);
      if (!quiet) {
        setNote('已同步当前环境与数据库状态。', 'is-ok');
        WB.emit('admin-status', info);
      }
    } catch (error) {
      failure(error, '读取数据库状态');
    } finally {
      S.busy = prevBusy;
    }
  }

  async function applyEnvMode() {
    const envMode = $('saEnvMode').value;
    const datasetLabel = $('saDatasetLabel').value.trim();
    if (!envMode) {
      WB.toast('请选择运行环境标识', 'warn');
      return;
    }
    const confirmed = await WB.confirmDialog({
      title: '切换运行环境标识',
      message: '即将把本机运行环境切换为「' + WB.envLabelZh(envMode) + '」，数据集名称：'
        + (datasetLabel || '未填写') + '。\n切换后顶栏环境徽章、单据水印与实绩确认规则会立即按新环境执行。',
      confirmText: '确认切换',
      cancelText: '返回核对',
    });
    if (!confirmed) return;
    try {
      setNote('正在切换运行环境…', '');
      await WB.post('data/set-env-mode', { env_mode: envMode, dataset_label: datasetLabel });
      await WB.refreshEnvStatus();
      await refreshStatus(true, true);
      setNote('运行环境已切换为「' + WB.envLabelZh(envMode) + '」，顶栏环境徽章已同步更新。', 'is-ok');
      WB.toast('运行环境已切换为' + WB.envLabelZh(envMode), 'ok');
    } catch (error) {
      failure(error, '切换运行环境');
    }
  }

  /* ------------------------------------------------------------------ */
  /* 数据安全维护                                                         */
  /* ------------------------------------------------------------------ */
  async function createBackup() {
    if (S.busy) return;
    S.busy = true;
    try {
      setNote('正在创建数据库备份，请稍候…', '');
      const result = await WB.post('data/backup', {});
      await refreshStatus(true, true);
      setNote('已创建数据库备份：' + (result && result.name ? result.name : '备份文件已生成') + '。', 'is-ok');
      WB.toast('数据库备份已创建', 'ok');
    } catch (error) {
      failure(error, '创建数据库备份');
    } finally {
      S.busy = false;
    }
  }

  async function clearCache() {
    const confirmed = await WB.confirmDialog({
      title: '清理临时解析缓存',
      message: '将清理可重建的解析与路线缓存，不影响任何排产、地图与实绩台账。清理后首次载入会稍慢。',
      confirmText: '确认清理缓存',
      cancelText: '返回保留',
    });
    if (!confirmed) return;
    try {
      setNote('正在清理临时解析缓存…', '');
      await WB.post('data/clear-cache', {});
      await refreshStatus(true, true);
      setNote('临时解析缓存已清理，业务台账保持不变。', 'is-ok');
      WB.toast('临时解析缓存已清理', 'ok');
    } catch (error) {
      failure(error, '清理临时解析缓存');
    }
  }

  async function migrateArchives() {
    if (S.busy) return;
    S.busy = true;
    try {
      setNote('正在扫描并导入本机历史归档资料，资料较多时请耐心等待…', '');
      const result = await WB.post('data/migrate', {});
      const issues = Array.isArray(result && result.issues) ? result.issues : [];
      $('saMigrateIssues').hidden = !issues.length;
      $('saMigrateIssues').innerHTML = issues.length
        ? '<strong>以下资料未能导入，请人工核对：</strong><ul>'
          + issues.slice(0, 20).map(function (item) {
            return '<li>' + esc(item.path || '未命名资料') + '：' + esc(item.message || '原因未明') + '</li>';
          }).join('') + '</ul>'
        : '';
      await refreshStatus(true, true);
      setNote('历史归档扫描完成：新导入 ' + Number(result && result.imported || 0) + ' 份，已存在跳过 '
        + Number(result && result.skipped || 0) + ' 份，需核对 ' + issues.length + ' 份。', issues.length ? 'is-warn' : 'is-ok');
      WB.toast('历史归档扫描完成', issues.length ? 'warn' : 'ok');
    } catch (error) {
      failure(error, '扫描导入历史归档');
    } finally {
      S.busy = false;
    }
  }

  async function restoreBackup() {
    const name = $('saBackupSelect').value;
    if (!name) {
      WB.toast('请先选择要恢复的备份文件', 'warn');
      return;
    }
    const confirmed = await WB.confirmDialog({
      title: '从备份恢复数据库',
      message: '即将用备份「' + name + '」覆盖当前本机数据库。\n恢复前系统会自动保留一份当前数据库备份，但恢复完成后必须关闭并重新启动本地服务才会生效。',
      confirmText: '确认恢复并稍后重启',
      cancelText: '返回保留',
      danger: true,
    });
    if (!confirmed) return;
    try {
      setNote('正在校验并恢复备份，请勿关闭页面…', '');
      const result = await WB.post('data/restore', { name: name, confirmed: true });
      if (result.restart_required) return;
      await refreshStatus(true);
      setNote('备份已恢复，请关闭并重新启动本地服务后继续使用。重启前其余业务操作不可用。', 'is-warn');
      WB.toast('备份已恢复：请重启本地服务后生效', result && result.restart_required ? 'warn' : 'ok', 8000);
    } catch (error) {
      failure(error, '从备份恢复');
    }
  }

  async function renameBackup(name) {
    if (!name) return;
    const nextName = await WB.promptDialog({
      title: '重命名数据库备份',
      message: '为备份包设置更易辨识的名称（自动保留 .zip 后缀）。',
      label: '新备份文件名',
      value: name,
      placeholder: '例如：上线前基线备份.zip',
      maxLength: 100,
    });
    if (!nextName || nextName === name) return;
    try {
      const res = await WB.post('data/rename-backup', { name: name, new_name: nextName });
      await refreshStatus(true, true);
      setNote('已将备份重命名为：' + (res && res.name ? res.name : nextName) + '。', 'is-ok');
      WB.toast('备份文件已重命名', 'ok');
    } catch (error) {
      failure(error, '重命名备份');
    }
  }

  async function deleteBackup(name) {
    if (!name) return;
    const confirmed = await WB.confirmDialog({
      title: '删除数据库备份？',
      message: '确认永久删除备份文件「' + name + '」？\n删除后无法通过该备份回滚数据，当前运行中的数据库不受影响。',
      confirmText: '确认删除备份',
      cancelText: '返回保留',
      danger: true,
    });
    if (!confirmed) return;
    try {
      await WB.post('data/delete-backup', { name: name });
      await refreshStatus(true, true);
      setNote('已删除备份文件：' + name + '。', 'is-ok');
      WB.toast('备份文件已删除', 'ok');
    } catch (error) {
      failure(error, '删除备份');
    }
  }

  async function deleteRun(id, runId) {
    if (!id) return;
    const confirmed = await WB.confirmDialog({
      title: '删除该条求解运行记录？',
      message: '确认删除运行「' + (runId || id) + '」及其输入输出缓存？不影响业务排产与实绩台账。',
      confirmText: '确认删除',
      cancelText: '返回保留',
      danger: true,
    });
    if (!confirmed) return;
    try {
      await WB.post('runs/delete', { id: id });
      await loadRuns();
      WB.toast('运行记录已删除', 'ok');
    } catch (error) {
      failure(error, '删除运行记录');
    }
  }

  async function clearRuns() {
    const confirmed = await WB.confirmDialog({
      title: '清理全部已结束的求解运行记录？',
      message: '将清理所有已结束（已完成/失败/已取消/已中断）的历史运行记录以释放数据库空间，正在运行的任务不受影响。',
      confirmText: '确认清理',
      cancelText: '返回保留',
      danger: true,
    });
    if (!confirmed) return;
    try {
      const res = await WB.post('runs/clear', {});
      await loadRuns();
      WB.toast('已清理 ' + Number(res && res.removed || 0) + ' 条已结束运行记录', 'ok');
    } catch (error) {
      failure(error, '清理运行记录');
    }
  }

  /* ------------------------------------------------------------------ */
  /* 完工交付车辆归档与查看                                               */
  /* ------------------------------------------------------------------ */
  function renderVehicleArchive() {
    const activeHost = $('saActiveBatches');
    const archivedHost = $('saArchivedBatches');
    const summary = $('saVehicleArchiveSummary');
    if (!activeHost || !archivedHost) return;
    const active = S.archive.active_batches || [];
    const archived = S.archive.archived_batches || [];
    if (summary) {
      summary.textContent = '在修/活跃 ' + active.length + ' 列 · 已归档交付 ' + archived.length + ' 列 · 已关联记录单 ' + Number(S.archive.total_records || 0) + ' 份';
    }
    if (!active.length) {
      activeHost.innerHTML = '<p class="fc-hint">当前没有活跃在修车辆批次。</p>';
    } else {
      activeHost.innerHTML = '<div class="wb-table-wrap"><table class="wb-table fc-table"><thead><tr><th>车号 / 检修批次</th><th>进度</th><th>周期</th><th>操作</th></tr></thead><tbody>' +
        active.map(function (b) {
          const pct = b.percent === null || b.percent === undefined ? '待核对' : (b.percent + '%');
          const statusCls = b.can_archive ? 'is-ok' : 'is-warn';
          const statusLabel = b.can_archive ? '已完工可归档' : (b.archive_block_reason || '在修中');
          const disabledReason = b.can_archive ? '将该车辆批次归档为已完成交付' : statusLabel;
          return '<tr><td><strong>' + esc(b.train_id) + ' 车</strong><div class="ops-proc-sub">' + esc(b.batch_label || b.batch_id) + '</div></td>' +
            '<td><span class="wb-badge ' + statusCls + '">' + esc(statusLabel) + '</span><div class="ops-proc-sub">' + esc(pct) + '（' + esc(b.completed) + '/' + esc(b.total) + '）</div></td>' +
            '<td>' + esc(b.start_date ? (b.start_date + ' ~ ' + (b.end_date || b.start_date)) : '尚无排产') + '</td>' +
            '<td><div class="wb-inline-actions">' +
            '<button type="button" class="wb-btn wb-btn-sm wb-btn-primary" data-arch-act="archive" data-batch-id="' + esc(b.batch_id) + '"' + (b.can_archive ? '' : ' disabled') + ' title="' + esc(disabledReason) + '">归档交付</button>' +
            '<button type="button" class="wb-btn wb-btn-sm wb-btn-ghost" data-arch-act="view" data-batch-id="' + esc(b.batch_id) + '">查看明细</button>' +
            '</div></td></tr>';
        }).join('') + '</tbody></table></div>';
    }
    if (!archived.length) {
      archivedHost.innerHTML = '<p class="fc-hint">尚无已归档交付的车辆。完成交付后点击上方「归档交付」，即可在独立完工归档页集中查看并上传记录单。</p>';
    } else {
      archivedHost.innerHTML = '<div class="wb-table-wrap"><table class="wb-table fc-table"><thead><tr><th>已归档车辆 / 批次</th><th>交付日期</th><th>完工情况</th><th>记录单</th><th>操作</th></tr></thead><tbody>' +
        archived.map(function (b) {
          const pct = b.percent === null || b.percent === undefined ? '—' : (b.percent + '%');
          return '<tr><td><strong>' + esc(b.train_id) + ' 车</strong> <span class="wb-badge is-ok">已归档</span><div class="ops-proc-sub">' + esc(b.batch_label || b.batch_id) + '</div></td>' +
            '<td>' + esc(b.delivered_date || '—') + '</td>' +
            '<td>' + esc(pct) + '（' + esc(b.completed) + '/' + esc(b.total) + '）</td>' +
            '<td>' + esc(b.record_count || 0) + ' 份</td>' +
            '<td><div class="wb-inline-actions">' +
            '<button type="button" class="wb-btn wb-btn-sm" data-arch-act="view" data-batch-id="' + esc(b.batch_id) + '">查看完工记录</button>' +
            '<button type="button" class="wb-btn wb-btn-sm wb-btn-ghost" data-arch-act="unarchive" data-batch-id="' + esc(b.batch_id) + '">取消归档</button>' +
            '</div></td></tr>';
        }).join('') + '</tbody></table></div>';
    }
  }

  async function refreshVehicleArchive() {
    try {
      const data = await WB.post('archive/list', {});
      S.archive = data || { active_batches: [], archived_batches: [], total_records: 0 };
      renderVehicleArchive();
    } catch (error) {
      if ($('saActiveBatches')) $('saActiveBatches').innerHTML = '<p class="fc-hint is-error">读取车辆归档清单失败：' + esc(error.message) + '</p>';
    }
  }

  async function archiveVehicleBatch(batchId) {
    const batch = (S.archive.active_batches || []).find(function (b) { return b.batch_id === batchId; });
    if (!batch) return;
    const todayStr = (WB.state && WB.state.date) || new Date().toISOString().slice(0, 10);
    const values = await WB.promptDialog({
      title: '归档交付 · ' + batch.train_id + ' 车 · ' + (batch.batch_label || batchId),
      message: '归档后该批次将移出日常待办池，可在「完工交付归档」页面单独查看完整完工记录并上传关联记录单。',
      fields: [
        { name: 'delivered_date', label: '交付归档日期', type: 'date', value: batch.completed_date || todayStr, required: true },
        { name: 'note', label: '交付说明 / 备注', value: '', placeholder: '例如：架修完工验收交付，资料齐全', required: false, maxLength: 300 },
      ],
      confirmText: '确认归档',
    });
    if (!values) return;
    try {
      await WB.post('archive/archive-batch', { batch_id: batchId, delivered_date: values.delivered_date, note: values.note || '' });
      WB.toast(batch.train_id + ' 车已归档交付', 'ok');
      await refreshVehicleArchive();
      WB.emit('archive-changed', { batch_id: batchId });
    } catch (error) {
      failure(error, '车辆归档');
    }
  }

  async function unarchiveVehicleBatch(batchId) {
    const batch = (S.archive.archived_batches || []).find(function (b) { return b.batch_id === batchId; });
    if (!batch) return;
    const ok = await WB.confirmDialog({
      title: '恢复为活跃在修批次？',
      message: '确认将 ' + batch.train_id + ' 车（' + (batch.batch_label || '') + '）取消归档并恢复为活跃状态？已上传的记录单会继续保留。',
      confirmText: '确认恢复',
      cancelText: '返回保留',
    });
    if (!ok) return;
    try {
      await WB.post('archive/unarchive-batch', { batch_id: batchId, reason: '用户取消归档' });
      WB.toast(batch.train_id + ' 车已恢复为活跃状态', 'ok');
      await refreshVehicleArchive();
      WB.emit('archive-changed', { batch_id: batchId });
    } catch (error) {
      failure(error, '取消归档');
    }
  }

  /* ------------------------------------------------------------------ */
  /* 默认折叠的算法基准验证记录                                           */
  /* ------------------------------------------------------------------ */
  function renderRuns(items) {
    const host = $('saRunsHost');
    if (!host) return;
    const list = Array.isArray(items) ? items.slice(0, 30) : [];
    const clearBtn = $('saClearRunsBtn');
    if (clearBtn) clearBtn.disabled = !list.some(function (it) { return String(it.status || '').toLowerCase() !== 'running'; });
    if (!list.length) {
      host.innerHTML = '<p class="fc-hint">暂无历史求解运行记录。完成一次排产或基准验证后，这里会列出运行结果摘要。</p>';
      $('saRunsNote').textContent = '尚无记录';
      return;
    }
    host.innerHTML = '<div class="wb-table-wrap fc-runs-scroll"><table class="wb-table fc-table fc-run-table">'
      + '<thead><tr><th>运行类别</th><th>状态</th><th>开始时间（北京）</th><th>结束时间（北京）</th><th>说明</th><th>操作</th></tr></thead><tbody>'
      + list.map(function (item) {
        const note = item.error ? String(item.error) : (item.run_id ? '运行编号 ' + String(item.run_id) : '—');
        const isRunning = String(item.status || '').toLowerCase() === 'running';
        return '<tr><td data-label="运行类别">' + esc(runKindLabel(item.kind)) + '</td>'
          + '<td data-label="状态"><span class="wb-badge ' + statusClass(item.status) + '">'
          + esc(runStatusLabel(item.status)) + '</span></td>'
          + '<td data-label="开始时间">' + esc(WB.dateText(item.created_at)) + '</td>'
          + '<td data-label="结束时间">' + esc(item.ended_at ? WB.dateText(item.ended_at) : '运行中') + '</td>'
          + '<td data-label="说明">' + esc(note) + '</td>'
          + '<td data-label="操作"><button class="wb-btn wb-btn-sm wb-btn-danger" type="button" data-run-act="delete" data-run-key="' + esc(item.run_id || '') + '" data-run-id="' + esc(item.id || '') + '"'
          + (isRunning ? ' disabled title="运行中的求解记录不可删除"' : '') + '>删除</button></td></tr>';
      }).join('') + '</tbody></table></div>';
    $('saRunsNote').textContent = '共 ' + (Array.isArray(items) ? items.length : 0) + ' 条记录，显示最近 ' + list.length + ' 条。';
  }

  async function loadRuns() {
    $('saRunsHost').innerHTML = '<p class="fc-hint">正在读取历史求解运行记录…</p>';
    try {
      const result = await WB.post('runs/list', {});
      renderRuns(result && result.items);
    } catch (error) {
      $('saRunsHost').innerHTML = '<p class="fc-hint is-error">读取运行记录失败：' + esc(error && error.message ? error.message : String(error)) + '</p>';
    }
  }

  /* ------------------------------------------------------------------ */
  /* 视图注册                                                             */
  /* ------------------------------------------------------------------ */
  function skeleton() {
    return ''
      + '<div class="wb-alert is-info" id="saHint" hidden></div>'
      + '<div class="wb-card"><div class="wb-card-header"><div>'
      + '<h3 class="wb-card-title">一、当前运行环境与数据库状态</h3>'
      + '<p class="wb-card-subtitle">切换环境标识会即时更新顶栏徽章与单据水印规则；数据集名称用于区分现场不同对照库。</p>'
      + '</div><button class="wb-btn" type="button" id="saRefreshAll">重新同步状态</button></div>'
      + '<div class="wb-kpi-grid fc-admin-kpis" id="saKpiGrid"></div>'
      + '<div class="wb-form-grid fc-admin-form">'
      + '<div class="wb-field"><label for="saEnvMode">运行环境标识</label>'
      + '<select id="saEnvMode" class="wb-select">'
      + '<option value="demo">演示环境</option><option value="trial">试运行环境</option><option value="production">正式生产环境</option>'
      + '</select><p class="fc-hint" id="saEnvHint"></p></div>'
      + '<div class="wb-field"><label for="saDatasetLabel">数据集名称</label>'
      + '<input id="saDatasetLabel" class="wb-input" type="text" maxlength="60" placeholder="例如：2026 年 12 月车间对照库">'
      + '<p class="fc-hint">保存后写入本机数据库，不会影响原始计划与物料表。</p></div>'
      + '</div>'
      + '<div class="wb-row fc-actions"><button class="wb-btn wb-btn-primary" type="button" id="saApplyEnv">保存环境标识与数据集名称</button>'
      + '<span id="saArchiveSummary" class="fc-mini"></span></div>'
      + '<p class="fc-hint" id="saStatusNote"></p>'
      + '</div>'
      + '<div class="wb-card"><div class="wb-card-header"><div>'
      + '<h3 class="wb-card-title">二、数据安全维护</h3>'
      + '<p class="wb-card-subtitle">维护操作均在本机离线执行；恢复备份后需重启本地服务。</p>'
      + '</div></div>'
      + '<div class="fc-admin-actions">'
      + '<button class="wb-btn wb-btn-primary" type="button" id="saBackupBtn">立即创建数据库备份</button>'
      + '<button class="wb-btn" type="button" id="saClearCacheBtn">清理临时解析缓存</button>'
      + '<button class="wb-btn" type="button" id="saMigrateBtn">扫描导入本机历史归档</button>'
      + '</div>'
      + '<p class="fc-hint" id="saAutoBackupNote">自动备份策略：每周自动热备份（保留最近 8 周，手动备份永久保留）。</p>'
      + '<p class="fc-hint">清理缓存只删除可重建的解析与路线缓存，不影响排产、地图与实绩台账。</p>'
      + '<div id="saMigrateIssues" class="wb-alert is-warn" hidden></div>'
      + '<div class="fc-admin-backups"><h4 class="wb-card-title">已有数据库备份（北京时间）</h4>'
      + '<div id="saBackupList"></div>'
      + '<div class="wb-row" style="margin-top:8px"><div class="wb-field" style="flex:1 1 260px">'
      + '<label for="saBackupSelect">选择要恢复的备份文件</label>'
      + '<select id="saBackupSelect" class="wb-select"></select></div>'
      + '<button class="wb-btn wb-btn-danger" type="button" id="saRestoreBtn" disabled>从备份恢复</button></div>'
      + '<p class="fc-hint">恢复会覆盖当前数据库；确认前系统会自动保留当前数据库备份。</p></div>'
      + '</div>'
      + '<div class="wb-card"><div class="wb-card-header"><div>'
      + '<h3 class="wb-card-title">三、完成交付车辆归档与查看</h3>'
      + '<p class="wb-card-subtitle">完成交付的车辆可在此归档；归档后移出待办池，并可在「完工交付归档」独立页面查看完工记录与上传关联记录单。</p>'
      + '</div><div class="wb-inline-actions"><button class="wb-btn wb-btn-sm" type="button" id="saRefreshArchive">刷新车辆</button>'
      + '<button class="wb-btn wb-btn-sm wb-btn-primary" type="button" id="saOpenArchivePage">打开完工归档查看页</button></div></div>'
      + '<p class="fc-hint" id="saVehicleArchiveSummary" style="margin-top:0">正在读取车辆批次…</p>'
      + '<h4 class="wb-card-title" style="margin:10px 0 6px">可归档 / 在修车辆</h4>'
      + '<div id="saActiveBatches"></div>'
      + '<h4 class="wb-card-title" style="margin:14px 0 6px">已归档交付车辆</h4>'
      + '<div id="saArchivedBatches"></div>'
      + '</div>'
      + '<div class="wb-card"><details class="fc-json" id="saRunsDetails"><summary>算法基准验证记录（默认折叠，展开查看历史求解运行）</summary>'
      + '<div class="wb-row" style="justify-content:space-between;align-items:center;margin:8px 0"><p class="fc-hint" id="saRunsNote" style="margin:0">展开后自动读取。</p>'
      + '<button class="wb-btn wb-btn-sm wb-btn-danger" type="button" id="saClearRunsBtn" disabled>清理已结束记录</button></div>'
      + '<div id="saRunsHost"></div></details></div>';
  }

  function bind() {
    $('saRefreshAll').addEventListener('click', function () {
      refreshStatus(false);
      if ($('saRunsDetails').open) loadRuns();
    });
    $('saApplyEnv').addEventListener('click', applyEnvMode);
    $('saEnvMode').addEventListener('change', function () {
      const mode = $('saEnvMode').value;
      $('saEnvHint').textContent = ENV_HINTS[mode] || ENV_HINTS.demo;
    });
    $('saBackupBtn').addEventListener('click', createBackup);
    $('saClearCacheBtn').addEventListener('click', clearCache);
    $('saMigrateBtn').addEventListener('click', migrateArchives);
    $('saRestoreBtn').addEventListener('click', restoreBackup);
    $('saBackupSelect').addEventListener('change', function () {
      updateRestoreButton();
    });
    $('saBackupList').addEventListener('click', function (event) {
      const btn = event.target.closest('[data-bk-act]');
      if (!btn) return;
      const act = btn.getAttribute('data-bk-act');
      const name = btn.getAttribute('data-bk-name');
      if (act === 'rename') renameBackup(name);
      else if (act === 'delete') deleteBackup(name);
    });
    $('saClearRunsBtn').addEventListener('click', clearRuns);
    $('saRefreshArchive').addEventListener('click', refreshVehicleArchive);
    $('saOpenArchivePage').addEventListener('click', function () { WB.navigate('vehicle-archive', {}); });
    function onArchiveTableClick(event) {
      const btn = event.target.closest('[data-arch-act]');
      if (!btn) return;
      const act = btn.getAttribute('data-arch-act');
      const batchId = btn.getAttribute('data-batch-id');
      if (act === 'archive') archiveVehicleBatch(batchId);
      else if (act === 'unarchive') unarchiveVehicleBatch(batchId);
      else if (act === 'view') WB.navigate('vehicle-archive', { batch_id: batchId });
    }
    $('saActiveBatches').addEventListener('click', onArchiveTableClick);
    $('saArchivedBatches').addEventListener('click', onArchiveTableClick);
    $('saRunsHost').addEventListener('click', function (event) {
      const btn = event.target.closest('[data-run-act="delete"]');
      if (!btn) return;
      deleteRun(btn.dataset.runId, btn.dataset.runKey);
    });
    $('saRunsDetails').addEventListener('toggle', function () {
      if ($('saRunsDetails').open) loadRuns();
    });
  }

  let mounted = false;

  WB.registerView('system-admin', {
    title: '系统与数据维护',
    mount: function (container) {
      if (mounted) return;
      container.innerHTML = skeleton();
      bind();
      mounted = true;
    },
    onShow: async function () {
      await WB.ready;
      await Promise.all([refreshStatus(true), refreshVehicleArchive(), $('saRunsDetails').open && loadRuns()]);
    },
  });
})();
