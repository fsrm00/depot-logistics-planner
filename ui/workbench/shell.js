'use strict';
/* W2-0 统一工作台外壳：四大业务域 / 六大主视图导航、全局脏状态拦截总线、弹窗与通知、跨 iframe 画板事件桥接 */
(function () {
  const WB = window.WB;
  if (!WB) return;

  const $ = function (id) {
    return document.getElementById(id);
  };

  const VIEW_DEFS = {
    overview: {
      id: 'overview',
      title: '项目总览',
      subtitle: '项目交付按已归档车号统计，生产计划与实绩按所选日期查看',
    },
    'daily-ops': {
      id: 'daily-ops',
      title: '日常排产中心',
      subtitle: '1～N 列动态编组排产、待办池多选批量排入、工序异常核对与班组计划卡',
    },
    'review-calendar': {
      id: 'review-calendar',
      title: '实绩回顾与完成月历',
      subtitle: '当日完工实绩登记、欠料补送与月度完成日历联动',
    },
    'transport-dispatch': {
      id: 'transport-dispatch',
      title: '运输求解与配送单',
      subtitle: '车队可行性求解、按车×趟×站配送任务单/库房拣货单打印导出与轨迹回放',
    },
    'foundation-config': {
      id: 'foundation-config',
      title: '资料库、参数模板与场地图纸',
      subtitle: '计划/BOM 版本核对启用、2C 现场参数模板中心与 1m 场地画板桥接',
    },
    'vehicle-archive': {
      id: 'vehicle-archive',
      title: '完工交付归档',
      subtitle: '已交付归档车辆完工记录查阅与关联记录单入库管理',
    },
    'system-admin': {
      id: 'system-admin',
      title: '系统与数据维护',
      subtitle: '运行环境标识、数据库备份/恢复/清缓存与基准验证工具箱',
    },
  };

  const VIEW_ALIASES = {
    home: 'overview',
    portal: 'overview',
    dashboard: 'overview',
    board: 'overview',
    monitor: 'overview',
    archive: 'vehicle-archive',
    'completed-archive': 'vehicle-archive',
    production: 'daily-ops',
    'daily-plan': 'daily-ops',
    review: 'review-calendar',
    'completion-review': 'review-calendar',
    'completion-calendar': 'review-calendar',
    calendar: 'review-calendar',
    logistics: 'transport-dispatch',
    'plant-viewer': 'transport-dispatch',
    dispatch: 'transport-dispatch',
    foundation: 'foundation-config',
    library: 'foundation-config',
    parameters: 'foundation-config',
    map: 'foundation-config',
    'map-editor': 'foundation-config',
    admin: 'system-admin',
  };

  // The first child is the default destination. Only the disclosure button changes expansion.
  const GROUPS = {
    'daily-ops': [
      ['当日工序', {}], ['待办池', { focus: 'backlog' }, 'opsBacklog'],
      ['班组计划卡', { focus: 'card' }, 'opsOutputSection', '请先将工序加入当日计划'],
      ['求解快照', { focus: 'snapshot' }, 'opsBuildSection', '请先确认今日安排，或在运输求解页从已确认计划生成'],
    ],
    'review-calendar': [
      ['实绩回顾登记', { tab: 'review' }], ['月度完成日历', { tab: 'calendar' }],
    ],
    'transport-dispatch': [
      ['求解控制台', { tab: 'dispatch' }], ['轨迹回放', { focus: 'replay' }, 'tdReplayCard'],
      ['配送任务单', { tab: 'dispatch', focus: 'sheets' }, 'tdSheetsCard'],
      ['库房拣货单', { tab: 'picking', focus: 'sheets' }, 'tdSheetsCard'],
    ],
    'foundation-config': [
      ['计划与 BOM 资料库', { tab: 'library' }], ['运输参数模板', { tab: 'params' }],
      ['场地网格画板', { tab: 'map' }], ['CAD 图纸导入', { tab: 'cad' }],
    ],
    'system-admin': [
      ['运行环境', { focus: 'env' }], ['备份与恢复', { focus: 'backup' }, 'saBackupBtn'],
      ['车辆交付归档', { focus: 'archive' }, 'saVehicleArchiveSummary'],
      ['求解运行记录', { focus: 'runs' }, 'saRunsDetails'],
    ],
  };

  function navEntry(viewId, params) {
    const entries = GROUPS[viewId] || [];
    return entries.find(entry => entry[1].focus && entry[1].focus === params.focus &&
      (!entry[1].tab || entry[1].tab === params.tab)) ||
      entries.find(entry => entry[1].tab && entry[1].tab === params.tab) || entries[0];
  }

  function markChild(viewId, params) {
    const current = navEntry(viewId, params || {});
    document.querySelectorAll('.wb-child').forEach(function (btn) {
      const active = btn.dataset.parent === viewId && GROUPS[viewId][btn.dataset.index] === current;
      if (active) btn.setAttribute('aria-current', 'page');
      else btn.removeAttribute('aria-current');
    });
  }

  function buildGroups() {
    document.querySelectorAll('.wb-nav-group [data-wb-nav]').forEach(function (parent) {
      const id = parent.dataset.wbNav;
      const entries = GROUPS[id];
      if (!entries) return;
      const line = document.createElement('div');
      line.className = 'wb-parent';
      parent.replaceWith(line);
      const toggle = document.createElement('button');
      toggle.className = 'wb-disclose';
      toggle.type = 'button';
      const children = document.createElement('div');
      children.id = 'wbChildren-' + id;
      children.className = 'wb-children';
      children.hidden = true;
      toggle.setAttribute('aria-controls', children.id);
      toggle.setAttribute('aria-label', parent.lastElementChild.textContent + ' 子菜单');
      toggle.setAttribute('aria-expanded', 'false');
      toggle.onclick = function () {
        if (children.hidden) {
          document.querySelectorAll('.wb-disclose[aria-expanded="true"]').forEach(function (other) {
            $(other.getAttribute('aria-controls')).hidden = true;
            other.setAttribute('aria-expanded', 'false');
          });
        }
        children.hidden = !children.hidden;
        toggle.setAttribute('aria-expanded', String(!children.hidden));
        if (!children.hidden) {
          const sidebar = line.closest('.wb-sidebar');
          const bottom = sidebar.getBoundingClientRect().bottom;
          const overflow = children.getBoundingClientRect().bottom - bottom + 8;
          if (overflow > 0) sidebar.scrollTop += overflow;
        }
      };
      entries.forEach(function ([label, params], index) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'wb-child';
        button.dataset.parent = id;
        button.dataset.index = index;
        button.textContent = label;
        button.onclick = function () { WB.navigate(id, { ...params }); };
        children.append(button);
      });
      line.append(parent, toggle);
      line.after(children);
    });
  }

  const registry = new Map();
  let initialized = false;

  function resolveViewId(raw) {
    const key = String(raw || '').trim();
    if (VIEW_DEFS[key]) return key;
    if (VIEW_ALIASES[key]) return VIEW_ALIASES[key];
    return 'overview';
  }

  /* ------------------------------------------------------------------ */
  /* 全局 Dirty 未保存状态总线                                           */
  /* ------------------------------------------------------------------ */
  function dirtyEntries() {
    const map = WB.state.dirtyMap || {};
    return Object.keys(map)
      .filter(function (k) {
        return Boolean(map[k]);
      })
      .map(function (k) {
        return { scope: k, reason: typeof map[k] === 'string' ? map[k] : '存在未保存修改' };
      });
  }

  function renderDirtyBadge() {
    const badge = $('wbDirtyBadge');
    if (!badge) return;
    const list = dirtyEntries();
    if (!list.length) {
      badge.hidden = true;
      badge.textContent = '';
      return;
    }
    badge.hidden = false;
    badge.textContent = '未保存改动 (' + list.length + ')';
    badge.title = list
      .map(function (item) {
        return item.scope + '：' + item.reason;
      })
      .join('；');
  }

  WB.setDirty = function (scopeId, isDirty, reasonText) {
    const key = String(scopeId || WB.state.currentView || 'global').trim();
    if (!key) return;
    if (isDirty) {
      WB.state.dirtyMap[key] = String(reasonText || '尚未保存当前编辑内容');
    } else {
      delete WB.state.dirtyMap[key];
    }
    renderDirtyBadge();
    WB.emit('dirty-changed', { dirty: WB.isDirty(), entries: dirtyEntries() });
  };

  WB.isDirty = function (scopeId) {
    if (scopeId) return Boolean(WB.state.dirtyMap[scopeId]);
    return dirtyEntries().length > 0;
  };

  WB.clearAllDirty = function () {
    WB.state.dirtyMap = Object.create(null);
    renderDirtyBadge();
    WB.emit('dirty-changed', { dirty: false, entries: [] });
  };

  window.addEventListener('beforeunload', function (event) {
    if (!WB.isDirty()) return;
    event.preventDefault();
    event.returnValue = '';
  });

  /* ------------------------------------------------------------------ */
  /* Toast 与原生 <dialog> 确认框                                        */
  /* ------------------------------------------------------------------ */
  WB.toast = function (message, kind, durationMs) {
    const host = $('wbToastHost');
    if (!host || !message) return;
    const item = document.createElement('div');
    const level = ['ok', 'warn', 'error', 'info'].includes(kind) ? kind : 'info';
    item.className = 'wb-toast is-' + level;
    item.setAttribute('role', level === 'error' ? 'alert' : 'status');
    const text = document.createElement('span');
    text.textContent = String(message);
    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'wb-toast-close';
    closeBtn.setAttribute('aria-label', '关闭提示');
    closeBtn.textContent = '×';
    closeBtn.onclick = function () {
      item.remove();
    };
    item.append(text, closeBtn);
    if (level === 'ok' || level === 'info') {
      host.querySelectorAll('.wb-toast.is-ok, .wb-toast.is-info').forEach(old => old.remove());
    }
    host.appendChild(item);
    const ttl = Number(durationMs) > 0 ? Number(durationMs) : level === 'error' ? 6000 : 3600;
    setTimeout(function () {
      if (item.isConnected) item.remove();
    }, ttl);
  };

  WB.confirmDialog = function (options) {
    const opts = options && typeof options === 'object' ? options : {};
    const dialog = $('wbConfirmDialog');
    if (!dialog || typeof dialog.showModal !== 'function') {
      return Promise.resolve(window.confirm(opts.message || '确认继续此操作？'));
    }
    if (dialog.open) {
      try {
        dialog.close();
      } catch (_) {}
    }
    $('wbConfirmTitle').textContent = opts.title || '操作确认';
    $('wbConfirmMessage').textContent = opts.message || '确认继续此操作？';
    const okBtn = $('wbConfirmOk');
    const cancelBtn = $('wbConfirmCancel');
    okBtn.textContent = opts.confirmText || '确认继续';
    cancelBtn.textContent = opts.cancelText || '返回保留';
    okBtn.className = opts.danger ? 'wb-btn wb-btn-danger' : 'wb-btn wb-btn-primary';

    return new Promise(function (resolve) {
      let settled = false;
      function finish(result) {
        if (settled) return;
        settled = true;
        okBtn.removeEventListener('click', onOk);
        cancelBtn.removeEventListener('click', onCancel);
        dialog.removeEventListener('cancel', onCancel);
        if (dialog.open) dialog.close();
        resolve(result);
      }
      function onOk() {
        finish(true);
      }
      function onCancel(e) {
        if (e && e.type === 'cancel') e.preventDefault();
        finish(false);
      }
      okBtn.addEventListener('click', onOk);
      cancelBtn.addEventListener('click', onCancel);
      dialog.addEventListener('cancel', onCancel);
      dialog.returnValue = '';
      dialog.showModal();
      if (opts.danger) cancelBtn.focus();
      else okBtn.focus();
    });
  };

  /* 通用编辑/重命名原生 <dialog> 表单：单字段返回字符串，多字段 (fields) 返回键值对象；取消返回 null */
  WB.promptDialog = function (options) {
    const opts = options && typeof options === 'object' ? options : {};
    const dialog = $('wbPromptDialog');
    const form = $('wbPromptForm');
    const fieldsHost = $('wbPromptFields');
    const errBox = $('wbPromptError');
    const msgBox = $('wbPromptMessage');
    const isMulti = Array.isArray(opts.fields) && opts.fields.length > 0;
    const fields = isMulti
      ? opts.fields
      : [
          {
            name: 'value',
            label: opts.label || '名称',
            value: opts.value === undefined || opts.value === null ? '' : String(opts.value),
            placeholder: opts.placeholder || '',
            type: opts.type || 'text',
            required: opts.required !== false,
            maxLength: opts.maxLength || 120,
          },
        ];

    if (!dialog || !form || !fieldsHost || typeof dialog.showModal !== 'function') {
      if (!isMulti) {
        const res = window.prompt(opts.title || opts.label || '请输入', fields[0].value || '');
        return Promise.resolve(res === null ? null : res.trim());
      }
      return Promise.resolve(null);
    }

    if (dialog.open) {
      try {
        dialog.close();
      } catch (_) {}
    }

    $('wbPromptTitle').textContent = opts.title || '调整信息';
    if (opts.message) {
      msgBox.textContent = opts.message;
      msgBox.hidden = false;
    } else {
      msgBox.textContent = '';
      msgBox.hidden = true;
    }
    errBox.textContent = '';
    errBox.hidden = true;
    $('wbPromptOk').textContent = opts.confirmText || '保存修改';
    $('wbPromptCancel').textContent = opts.cancelText || '取消';

    fieldsHost.innerHTML = '';
    const inputs = [];
    fields.forEach(function (f, idx) {
      const wrap = document.createElement('div');
      wrap.className = 'wb-field';
      const id = 'wbPromptField_' + idx;
      const label = document.createElement('label');
      label.setAttribute('for', id);
      label.textContent = f.label || f.name || '内容';
      const input = document.createElement('input');
      input.id = id;
      input.name = f.name || ('field_' + idx);
      input.className = 'wb-input';
      input.type = f.type || 'text';
      input.value = f.value === undefined || f.value === null ? '' : String(f.value);
      if (f.placeholder) input.placeholder = f.placeholder;
      if (f.maxLength) input.maxLength = Number(f.maxLength);
      if (f.required) input.required = true;
      if (f.hint) {
        const hint = document.createElement('small');
        hint.className = 'fc-hint';
        hint.textContent = f.hint;
        wrap.append(label, input, hint);
      } else {
        wrap.append(label, input);
      }
      input.addEventListener('input', function () {
        errBox.hidden = true;
        errBox.textContent = '';
      });
      fieldsHost.append(wrap);
      inputs.push({ spec: f, el: input });
    });

    return new Promise(function (resolve) {
      let settled = false;
      const cancelBtn = $('wbPromptCancel');

      function cleanup() {
        form.removeEventListener('submit', onSubmit);
        cancelBtn.removeEventListener('click', onCancel);
        dialog.removeEventListener('cancel', onCancel);
        dialog.removeEventListener('keydown', onKeydown);
        dialog.returnValue = '';
      }
      function finish(result) {
        if (settled) return;
        settled = true;
        cleanup();
        if (dialog.open) dialog.close();
        resolve(result);
      }
      function onKeydown(e) {
        if (e.key === 'Enter' && e.isComposing) {
          e.preventDefault();
        }
      }
      function onSubmit(e) {
        e.preventDefault();
        const values = {};
        for (let i = 0; i < inputs.length; i += 1) {
          const item = inputs[i];
          const val = String(item.el.value || '').trim();
          if (item.spec.required && !val) {
            errBox.textContent = '请填写「' + (item.spec.label || item.spec.name) + '」';
            errBox.hidden = false;
            item.el.focus();
            return;
          }
          values[item.spec.name] = val;
        }
        finish(isMulti ? values : values[fields[0].name]);
      }
      function onCancel(e) {
        if (e && e.type === 'cancel') e.preventDefault();
        finish(null);
      }

      form.addEventListener('submit', onSubmit);
      cancelBtn.addEventListener('click', onCancel);
      dialog.addEventListener('cancel', onCancel);
      dialog.addEventListener('keydown', onKeydown);
      dialog.returnValue = '';
      dialog.showModal();
      if (inputs[0]) {
        inputs[0].el.focus();
        if (typeof inputs[0].el.select === 'function' && inputs[0].el.type === 'text') {
          inputs[0].el.select();
        }
      }
    });
  };

  /* ------------------------------------------------------------------ */
  /* 顶栏环境徽章与库信息渲染                                            */
  /* ------------------------------------------------------------------ */
  WB.on('session-expired', async function () {
    if ($('wbConfirmDialog').open || WB.state.restartRequired) return;
    const reload = await WB.confirmDialog({
      title: '本机会话已失效',
      message: '服务可能已重启，本次请求未执行。刷新会丢失未保存的内容，请先复制需要保留的信息。刷新后核对当前计划，再手动重试。',
      confirmText: '刷新页面恢复会话', cancelText: '留在当前页', danger: true,
    });
    if (reload) window.location.reload();
  });

  WB.on('restart-required', function () {
    if (WB.state.restartRequired) return;
    WB.state.restartRequired = true;
    closeMobileDrawer();
    $('wbDatasetLabel').textContent = '待重启';
    $('wbDatasetLabel').title = '备份已恢复，等待重启服务';
    $('wbEnvBadge').textContent = '待重启';
    document.querySelectorAll('.wb-layout, .wb-topbar, .wb-bottom-nav').forEach(node => { node.inert = true; });
    document.querySelectorAll('#view-system-admin button, #view-system-admin input, #view-system-admin select')
      .forEach(control => { control.disabled = true; });
    const dialog = $('wbRestartDialog');
    dialog.oncancel = event => event.preventDefault();
    $('wbRestartReload').onclick = () => window.location.reload();
    dialog.showModal();
  });

  function renderTopbarEnv() {
    if (WB.state.restartRequired) return;
    const badge = $('wbEnvBadge');
    const dsNode = $('wbDatasetLabel');
    const dateNode = $('wbDateBadge');
    const mode = WB.state.env_mode || 'demo';
    if (badge) {
      badge.className = 'wb-env-badge is-' + mode;
      badge.textContent = WB.state.env_mode_label || WB.envLabelZh(mode);
      badge.title =
        mode === 'demo'
          ? '演示环境：仅供流程演示，单据自动印制演示水印'
          : mode === 'trial'
            ? '试运行环境：车间对照试运行独立库，禁止确认未来日期实绩'
            : '正式生产环境：现场正式台账与排产库';
    }
    if (dsNode) {
      const label = WB.state.dataset_label
        ? WB.state.dataset_label
        : WB.state.database_id
          ? '库 ' + String(WB.state.database_id).slice(0, 8)
          : '本机默认数据库';
      dsNode.textContent = label;
      dsNode.title = '当前活跃数据集：' + label;
    }
    if (dateNode) {
      dateNode.textContent = WB.state.date
        ? WB.state.date + (WB.state.weekday ? ' 周' + WB.state.weekday : '')
        : '';
    }
  }

  WB.on('bootstrap', renderTopbarEnv);
  WB.on('env-changed', renderTopbarEnv);

  /* ------------------------------------------------------------------ */
  /* 视图注册与无刷新切换                                                */
  /* ------------------------------------------------------------------ */
  function parseUrlState() {
    const sp = new URLSearchParams(window.location.search);
    const viewId = resolveViewId(sp.get('view') || window.location.hash.replace(/^#/, ''));
    const params = {};
    sp.forEach(function (val, key) {
      if (key !== 'view') params[key] = val;
    });
    return { viewId: viewId, params: params };
  }

  function syncUrlState(viewId, params, replace) {
    const sp = new URLSearchParams();
    sp.set('view', viewId);
    if (params && typeof params === 'object') {
      Object.keys(params).forEach(function (k) {
        const v = params[k];
        if (v !== undefined && v !== null && v !== '') sp.set(k, String(v));
      });
    }
    const nextUrl = window.location.pathname + '?' + sp.toString();
    if (replace) {
      window.history.replaceState({ viewId: viewId, params: params || {} }, '', nextUrl);
    } else {
      window.history.pushState({ viewId: viewId, params: params || {} }, '', nextUrl);
    }
  }

  function closeMobileDrawer() {
    document.body.classList.remove('wb-drawer-open');
    const toggle = $('wbMenuToggle');
    if (toggle) toggle.setAttribute('aria-expanded', 'false');
  }

  async function mountAndActivate(viewId, params) {
    const def = VIEW_DEFS[viewId] || VIEW_DEFS.overview;
    const titleEl = $('wbViewTitle');
    const subEl = $('wbViewSubtitle');
    if (titleEl) titleEl.textContent = def.title;
    if (subEl) subEl.textContent = def.subtitle;

    document.querySelectorAll('[data-wb-nav]').forEach(function (btn) {
      const active = btn.getAttribute('data-wb-nav') === viewId;
      btn.classList.toggle('is-active', active);
      if (active) btn.setAttribute('aria-current', 'page');
      else btn.removeAttribute('aria-current');
    });

    document.querySelectorAll('.wb-view').forEach(function (sec) {
      sec.hidden = sec.id !== 'view-' + viewId;
    });

    const entry = registry.get(viewId);
    const container = $('view-' + viewId);
    if (entry && container) {
      try {
        await WB.ready;
        if (WB.state.restartRequired) return;
        if (!entry.mounted && typeof entry.mount === 'function') {
          entry.mounted = true;
          await entry.mount(container, params || {});
        }
        if (typeof entry.onShow === 'function') {
          await entry.onShow(params || {}, container);
        }
      } catch (err) {
        console.error('[WB.activate]', viewId, err);
        WB.toast('载入视图失败：' + (err && err.message ? err.message : String(err)), 'error');
      }
    }

    if (WB.state.currentView !== viewId) return;
    markChild(viewId, WB.state.viewParams);
    const child = navEntry(viewId, params || {});
    const target = child && child[2] && $(child[2]);
    if (target && !target.hidden) {
      if (target.tagName === 'DETAILS') target.open = true;
      (target.closest('.wb-card') || target).scrollIntoView({ block: 'start' });
    } else {
      window.scrollTo(0, 0);
      if (child && child[3]) WB.toast(child[3], 'info');
    }
  }

  WB.registerView = function (viewId, controller) {
    const id = resolveViewId(viewId);
    const ctrl = controller && typeof controller === 'object' ? controller : {};
    const record = {
      id: id,
      title: ctrl.title || (VIEW_DEFS[id] && VIEW_DEFS[id].title) || id,
      mount: ctrl.mount || null,
      onShow: ctrl.onShow || null,
      onHide: ctrl.onHide || null,
      onDiscard: ctrl.onDiscard || null,
      onRefresh: ctrl.onRefresh || null,
      mounted: false,
    };
    registry.set(id, record);
    if (initialized && WB.state.currentView === id) {
      mountAndActivate(id, WB.state.viewParams);
    }
  };

  WB.replaceParams = function (params) {
    WB.state.viewParams = Object.assign({}, params || {});
    markChild(WB.state.currentView, WB.state.viewParams);
    syncUrlState(WB.state.currentView, WB.state.viewParams, true);
  };

  WB.navigate = async function (targetView, params, options) {
    const nextId = resolveViewId(targetView);
    if (WB.state.restartRequired) return false;
    const opts = options && typeof options === 'object' ? options : {};
    const prevId = WB.state.currentView;

    if (initialized && prevId !== nextId && !opts.force && WB.isDirty()) {
      const list = dirtyEntries();
      const detail = list
        .map(function (d) {
          return '• ' + d.reason;
        })
        .join('\n');
      const confirmed = await WB.confirmDialog({
        title: '当前存在未保存的改动',
        message: '切换视图将放弃当前尚未保存的编辑内容：\n' + detail + '\n是否放弃未保存改动并继续切换？',
        confirmText: '放弃改动并切换',
        cancelText: '留在当前页',
        danger: true,
      });
      if (!confirmed) return false;
      const current = registry.get(prevId);
      try {
        if (current && current.onDiscard && await current.onDiscard() === false) return false;
      } catch (error) {
        WB.toast('恢复上次保存状态失败，已留在当前页。' + error.message, 'error');
        return false;
      }
      WB.clearAllDirty();
    }

    if (initialized && prevId && prevId !== nextId) {
      const prevEntry = registry.get(prevId);
      if (prevEntry && prevEntry.mounted && typeof prevEntry.onHide === 'function') {
        try {
          prevEntry.onHide();
        } catch (err) {
          console.warn('[WB.onHide]', prevId, err);
        }
      }
    }

    WB.state.currentView = nextId;
    WB.state.viewParams = params && typeof params === 'object' ? params : {};
    closeMobileDrawer();
    if (!opts.skipHistory) {
      syncUrlState(nextId, WB.state.viewParams, Boolean(opts.replaceHistory));
    }
    await mountAndActivate(nextId, WB.state.viewParams);
    WB.emit('view-changed', { viewId: nextId, params: WB.state.viewParams });
    return true;
  };

  /* 接收内嵌画板 iframe (/map-editor?embed=1) 的 Ctrl+S 存库广播 */
  window.addEventListener('message', function (event) {
    if (event.origin !== window.location.origin) return;
    const data = event.data;
    if (!data || typeof data !== 'object') return;
    if (data.type === 'WB_MAP_SAVED') {
      const receipt = data.receipt || {};
      WB.toast(
        '场地图纸已存入地图库：' + (receipt.name || '未命名') + ' · v' + (receipt.version || 1),
        'ok'
      );
      WB.emit('map-saved', receipt);
    } else if (data.type === 'WB_NAVIGATE' && data.view) {
      WB.navigate(data.view, data.params || {});
    }
  });

  window.addEventListener('popstate', async function () {
    const parsed = parseUrlState();
    const ok = await WB.navigate(parsed.viewId, parsed.params, { skipHistory: true });
    if (!ok) {
      syncUrlState(WB.state.currentView, WB.state.viewParams, false);
    }
  });

  function bindShellControls() {
    buildGroups();
    document.querySelectorAll('[data-wb-nav]').forEach(function (btn) {
      btn.addEventListener('click', function (e) {
        e.preventDefault();
        const target = btn.getAttribute('data-wb-nav');
        WB.navigate(target, GROUPS[target] ? { ...GROUPS[target][0][1] } : {});
      });
    });

    const toggle = $('wbMenuToggle');
    const backdrop = $('wbDrawerBackdrop');
    function syncTopbarHeightVar() {
      const bar = document.querySelector('.wb-topbar');
      if (!bar) return;
      const h = Math.max(56, Math.ceil(bar.getBoundingClientRect().height));
      document.documentElement.style.setProperty('--wb-actual-topbar-h', h + 'px');
    }
    syncTopbarHeightVar();
    new ResizeObserver(syncTopbarHeightVar).observe(document.querySelector('.wb-topbar'));
    $('wbDrawerClose').onclick = closeMobileDrawer;
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && document.body.classList.contains('wb-drawer-open')) {
        closeMobileDrawer();
        toggle.focus();
      }
    });
    WB.on('dirty-changed', syncTopbarHeightVar);
    if (toggle) {
      toggle.addEventListener('click', function () {
        syncTopbarHeightVar();
        const open = document.body.classList.toggle('wb-drawer-open');
        toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
      });
    }
    if (backdrop) {
      backdrop.addEventListener('click', closeMobileDrawer);
    }

    const refreshBtn = $('wbRefreshEnvBtn');
    if (refreshBtn) {
      refreshBtn.addEventListener('click', async function () {
        const viewId = WB.state.currentView;
        const view = registry.get(viewId);
        refreshBtn.disabled = true;
        try {
          await WB.refreshEnvStatus();
          if (viewId !== WB.state.currentView) return;
          const update = view && (view.onRefresh || (!WB.isDirty() && view.onShow));
          if (!update || !view.mounted) {
            WB.toast('已更新环境信息，保留当前编辑内容。', 'info');
            return;
          }
          if (await update.call(view, WB.state.viewParams, $('view-' + viewId)) === false) return;
          if (viewId !== WB.state.currentView) return;
          WB.emit('global-refresh', { viewId: viewId });
          WB.toast('已刷新' + view.title, 'ok', 2200);
        } catch (err) {
          WB.toast('刷新状态失败：' + (err && err.message ? err.message : String(err)), 'error');
        } finally {
          refreshBtn.disabled = false;
        }
      });
    }

    const envBadge = $('wbEnvBadge');
    if (envBadge) {
      envBadge.addEventListener('click', function () {
        WB.navigate('system-admin', { focus: 'env' });
      });
    }
  }

  async function init() {
    bindShellControls();
    const initial = parseUrlState();
    WB.state.currentView = initial.viewId;
    WB.state.viewParams = initial.params;
    WB.ready = WB.bootstrap().catch(function (err) {
      console.error('[WB.bootstrap]', err);
      WB.toast('读取本机会话令牌失败：' + (err && err.message ? err.message : String(err)), 'error');
      throw err;
    });
    initialized = true;
    syncUrlState(initial.viewId, initial.params, true);
    await mountAndActivate(initial.viewId, initial.params);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
