'use strict';
/* Shared helpers for the portal home and the three domain pages. */
(function () {
  const P = window.Portal = window.Portal || {};
  P.state = P.state || { token: '', bootstrap: null };

  P.esc = function (value) {
    return String(value === null || value === undefined ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  };

  P.dateText = function (iso) {
    if (!iso) return '时间未记录';
    const parsed = new Date(iso);
    if (Number.isNaN(parsed.getTime())) return String(iso);
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit',
    }).format(parsed);
  };

  P.domainName = function (domain) {
    return { foundation: '基础信息导入', production: '生产安排', logistics: '物流规划' }[domain] || '总览';
  };

  P.kindName = function (kind) {
    return {
      map: '图纸', cad: 'CAD 进度', delivery_draft: '核对草稿', daily_draft: '日计划草稿',
      plan: '确认计划', delivery_snapshot: '配送快照', saved_replay: '已保存回放',
    }[kind] || '对象';
  };

  P.api = async function (route, body) {
    if (!P.state.token) await P.bootstrap();
    const response = await fetch('/api/' + route, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Editor-Token': P.state.token },
      body: JSON.stringify(body || {}),
    });
    let payload = {};
    try { payload = await response.json(); } catch (error) { payload = {}; }
    if (!response.ok) {
      const issue = payload.issue || {};
      const failure = new Error(issue.message || payload.error || ('请求失败（HTTP ' + response.status + '）'));
      failure.code = issue.code || '';
      failure.status = response.status;
      throw failure;
    }
    return payload;
  };

  P.bootstrap = async function () {
    const response = await fetch('/api/portal/bootstrap');
    if (!response.ok) throw new Error('无法读取门户会话（HTTP ' + response.status + '）');
    const payload = await response.json();
    P.state.token = payload.token || '';
    P.state.bootstrap = payload;
    return payload;
  };

  P.retryButton = function (handler) {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = '重试';
    button.addEventListener('click', handler);
    return button;
  };

  P.showNote = function (host, message, kind) {
    host.replaceChildren();
    const note = document.createElement('p');
    note.className = 'portal-note' + (kind ? ' ' + kind : '');
    note.textContent = message;
    host.append(note);
  };

  P.showError = function (host, error, retry) {
    host.replaceChildren();
    const note = document.createElement('p');
    note.className = 'portal-note error';
    note.textContent = '加载失败：' + (error && error.message ? error.message : String(error));
    host.append(note);
    if (retry) {
      const actions = document.createElement('p');
      actions.className = 'portal-note';
      actions.append(P.retryButton(retry));
      host.append(actions);
    }
  };

  P.statusBadge = function (status, label) {
    return '<span class="portal-badge ' + P.esc(status === 'ok' ? 'ok' : status === 'empty' ? 'empty' : 'error') + '">'
      + P.esc(label) + '</span>';
  };

  P.recentItem = function (item) {
    const domain = item.domain || 'foundation';
    const resume = typeof item.resume === 'string' && item.resume.startsWith('/') ? item.resume : '';
    const title = P.esc(item.title || '未命名对象');
    const meta = [
      P.domainName(domain),
      P.dateText(item.saved_at),
      item.status || '状态未记录',
    ].map(P.esc).join('<span class="dot">·</span>');
    const titleNode = resume
      ? '<a class="portal-recent-title" href="' + P.esc(resume) + '">' + title + '</a>'
      : '<span class="portal-recent-title">' + title + '</span>';
    const action = resume
      ? '<a class="portal-btn" href="' + P.esc(resume) + '">继续</a>'
      : '<span class="portal-btn" aria-disabled="true" title="该对象缺少可用的内部恢复入口">不可恢复</span>';
    return '<article class="portal-recent-item" data-kind="' + P.esc(item.kind || '') + '">'
      + '<span class="portal-kind ' + P.esc(domain) + '">' + P.esc(P.kindName(item.kind)) + '</span>'
      + '<div class="portal-recent-main">' + titleNode
      + '<p class="portal-recent-meta">' + meta + '</p></div>'
      + action + '</article>';
  };

  P.renderRecent = function (host, payload, options) {
    host.replaceChildren();
    const items = (payload && payload.items) || [];
    if (!items.length) {
      P.showNote(host, (options && options.empty) || '暂无可继续的已保存对象。');
    } else {
      const list = document.createElement('div');
      list.className = 'portal-recent';
      list.innerHTML = items.map(P.recentItem).join('');
      host.append(list);
    }
    const warnings = (payload && payload.warnings) || [];
    if (warnings.length) {
      const note = document.createElement('p');
      note.className = 'portal-note warn';
      note.textContent = '部分恢复索引读取失败：' + warnings.map(function (item) {
        return item.source + '：' + item.message;
      }).join('；');
      host.append(note);
    }
  };

  P.bindDateInput = function (input, onChange) {
    if (!input) return;
    input.addEventListener('change', function () { onChange(input.value); });
  };
})();
