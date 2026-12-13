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
      title: '总览与进度',
      subtitle: '车辆修程甘特进度、待办提醒与最近 7 类工作一键续做',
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
    'system-admin': {
      id: 'system-admin',
      title: '系统与数据维护',
      subtitle: '运行环境标识、数据库备份/恢复/清缓存与基准验证工具箱',
    },
  };

  const VIEW_ALIASES = {
    home: 'overview',
    portal: 'overview',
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
      dialog.showModal();
      okBtn.focus();
    });
  };

  /* ------------------------------------------------------------------ */
  /* 顶栏环境徽章与库信息渲染                                            */
  /* ------------------------------------------------------------------ */
  function renderTopbarEnv() {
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

    const main = $('wbMain');
    if (main) main.scrollTop = 0;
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
      mounted: false,
    };
    registry.set(id, record);
    if (initialized && WB.state.currentView === id) {
      mountAndActivate(id, WB.state.viewParams);
    }
  };

  WB.navigate = async function (targetView, params, options) {
    const nextId = resolveViewId(targetView);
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
    document.querySelectorAll('[data-wb-nav]').forEach(function (btn) {
      btn.addEventListener('click', function (e) {
        e.preventDefault();
        const target = btn.getAttribute('data-wb-nav');
        WB.navigate(target, {});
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
    window.addEventListener('resize', syncTopbarHeightVar);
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
        try {
          await WB.refreshEnvStatus();
          WB.emit('global-refresh', { viewId: WB.state.currentView });
          WB.toast('已同步最新环境与工作台状态', 'ok', 2200);
        } catch (err) {
          WB.toast('刷新状态失败：' + (err && err.message ? err.message : String(err)), 'error');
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
