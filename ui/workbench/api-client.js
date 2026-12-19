'use strict';
/* W2-0 统一工作台公共 API 客户端、格式化工具与状态契约 (window.WB) */
(function () {
  const WB = (window.WB = window.WB || {});

  const ENV_LABELS = {
    demo: '演示环境',
    trial: '试运行环境',
    production: '正式生产环境',
  };

  const REGIME_LABELS = {
    synthetic: '合成演示参数',
    field_trial: '现场试算（含分级估算）',
    field_verified: '现场全项核实',
    field_sample: '现场试算（含分级估算）',
    real: '现场全项核实',
  };

  const ACTION_LABELS_ZH = {
    load: '库房装车',
    unload: '工位卸货',
    move_loaded: '重载行驶',
    move_empty: '空驶调拨',
    move_with_empty_tool: '携空工装调拨',
    pickup_tool: '取工装',
    drop_tool: '放工装',
    wait: '等待',
    return_depot: '回库停靠',
  };

  const GET_ONLY_ROUTES = new Set([
    'portal/bootstrap',
    'state',
    'grid/capabilities',
    'grid/result',
    'grid/solution_set',
    'benchmark/solver/capabilities',
    'benchmark/result',
    'delivery/presets',
    'delivery/snapshot',
    'delivery/snapshots',
    'plant/capabilities',
    'plant/cases',
    'plant/result',
    'plant/maps',
    'plant/solve_status',
    'business/state',
    'business/solver/capabilities',
  ]);

  WB.state = {
    token: '',
    version: '0.1.0',
    date: '',
    weekday: '',
    timezone: 'Asia/Shanghai',
    env_mode: 'demo',
    env_mode_label: '演示环境',
    dataset_label: '',
    database_id: '',
    currentView: 'overview',
    viewParams: {},
    dirtyMap: Object.create(null),
  };

  const listeners = new Map();

  WB.on = function (eventName, handler) {
    if (!eventName || typeof handler !== 'function') return function () {};
    if (!listeners.has(eventName)) listeners.set(eventName, new Set());
    listeners.get(eventName).add(handler);
    return function () {
      WB.off(eventName, handler);
    };
  };

  WB.off = function (eventName, handler) {
    const bucket = listeners.get(eventName);
    if (bucket) bucket.delete(handler);
  };

  WB.emit = function (eventName, detail) {
    const bucket = listeners.get(eventName);
    if (!bucket) return;
    Array.from(bucket).forEach(function (fn) {
      try {
        fn(detail);
      } catch (err) {
        console.error('[WB.emit]', eventName, err);
      }
    });
  };

  WB.esc = function (value) {
    return String(value === null || value === undefined ? '' : value).replace(
      /[&<>"']/g,
      function (ch) {
        return {
          '&': '&amp;',
          '<': '&lt;',
          '>': '&gt;',
          '"': '&quot;',
          "'": '&#39;',
        }[ch];
      }
    );
  };

  WB.uuid = function () {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') {
      return window.crypto.randomUUID();
    }
    return (
      Date.now().toString(16) +
      '-' +
      Math.random().toString(16).slice(2, 10) +
      '-' +
      Math.random().toString(16).slice(2, 10)
    );
  };

  WB.envLabelZh = function (mode) {
    const key = String(mode || 'demo').trim();
    return ENV_LABELS[key] || key;
  };

  WB.regimeLabelZh = function (regime) {
    const key = String(regime || 'synthetic').trim();
    return REGIME_LABELS[key] || key;
  };

  WB.actionLabelZh = function (kind) {
    const key = String(kind || '').trim();
    return ACTION_LABELS_ZH[key] || key || '未知动作';
  };

  WB.formatShiftClock = function (offsetSeconds, shiftOriginHhmm) {
    const sec = Number(offsetSeconds);
    if (!Number.isFinite(sec)) return '—';
    const originText = String(shiftOriginHhmm || '08:00').trim();
    const m = originText.match(/^(\d{1,2}):(\d{2})$/);
    const originMin = m ? Number(m[1]) * 60 + Number(m[2]) : 8 * 60;
    const totalMin = originMin + Math.floor(sec / 60);
    const dayShift = Math.floor(totalMin / 1440);
    const modMin = ((totalMin % 1440) + 1440) % 1440;
    const hh = String(Math.floor(modMin / 60)).padStart(2, '0');
    const mm = String(modMin % 60).padStart(2, '0');
    if (dayShift !== 0) {
      return hh + ':' + mm + '(' + (dayShift > 0 ? '+' : '') + dayShift + 'd)';
    }
    return hh + ':' + mm;
  };

  WB.formatClock = WB.formatShiftClock;

  WB.secToHhmm = function (value) {
    const total = Number(value);
    if (!Number.isFinite(total) || total < 0) return '';
    const hour = Math.floor(total / 3600);
    const minute = Math.floor((total % 3600) / 60);
    const second = Math.round(total % 60);
    const head = String(hour).padStart(2, '0') + ':' + String(minute).padStart(2, '0');
    return second ? head + ':' + String(second).padStart(2, '0') : head;
  };

  WB.hhmmToSec = function (text) {
    const raw = String(text === null || text === undefined ? '' : text).trim();
    if (!raw) return null;
    if (/^\d+(\.\d+)?$/.test(raw)) return Number(raw);
    const match = raw.match(/^(\d{1,3}):(\d{1,2})(?::(\d{1,2}))?$/);
    if (!match) return NaN;
    const hour = Number(match[1]);
    const minute = Number(match[2]);
    const second = Number(match[3] || 0);
    if (minute > 59 || second > 59) return NaN;
    return hour * 3600 + minute * 60 + second;
  };

  WB.clockToSec = WB.hhmmToSec;

  const beijingTime = new Intl.DateTimeFormat('sv-SE', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  });

  WB.dateText = function (isoText) {
    const raw = String(isoText || '').trim();
    if (!raw) return '—';
    // Only instants carry an offset. Calendar dates and local wall times stay unchanged.
    if (/[T ]\d\d:\d\d.*(?:Z|[+-]\d\d:?\d\d)$/i.test(raw)) {
      const instant = new Date(raw);
      if (Number.isFinite(instant.getTime())) return beijingTime.format(instant);
    }
    return raw.replace('T', ' ').slice(0, 19);
  };

  /* 结构化格式化任意 BOM 物料条目，彻底杜绝 [object Object] */
  WB.formatMaterialItem = function (item) {
    if (item === null || item === undefined) {
      return { code: '', name: '—', qty: '', unit: '', unitMissing: false, remark: '', text: '—' };
    }
    if (typeof item !== 'object') {
      const s = String(item).trim() || '—';
      return { code: '', name: s, qty: '', unit: '', unitMissing: false, remark: '', text: s };
    }
    const code = String(item.code || item.material_code || item.part_no || '').trim();
    const name = String(item.name || item.material_name || item.title || item.label || '').trim() || (code || '未命名物料');
    const rawQty = item.qty !== undefined && item.qty !== null
      ? item.qty
      : (item.planned_qty !== undefined && item.planned_qty !== null
          ? item.planned_qty
          : (item.quantity !== undefined && item.quantity !== null ? item.quantity : item.required_qty));
    const qty = rawQty === undefined || rawQty === null ? '' : String(rawQty).trim();
    const unit = String(item.unit || '').trim();
    const unitMissing = Boolean(item.unit_missing) || (qty !== '' && !unit);
    const remark = String(item.remark || item.note || '').trim();
    const head = code ? '[' + code + '] ' + name : name;
    const tail = qty !== '' ? ' × ' + qty + (unit ? ' ' + unit : ' (缺单位)') : (unit ? ' (' + unit + ')' : '');
    return {
      code: code,
      name: name,
      qty: qty,
      unit: unit,
      unitMissing: unitMissing,
      remark: remark,
      text: head + tail + (remark ? ' · ' + remark : ''),
    };
  };

  WB.downloadText = function (filename, content, mime) {
    const kind = mime || 'text/csv;charset=utf-8';
    const text = String(content === null || content === undefined ? '' : content);
    const prefix = kind.indexOf('csv') >= 0 && text.charCodeAt(0) !== 0xfeff ? '\uFEFF' : '';
    const blob = new Blob([prefix + text], { type: kind });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename || 'export.csv';
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(function () {
      URL.revokeObjectURL(url);
    }, 1500);
  };

  function normalizeRoute(route) {
    return String(route || '')
      .trim()
      .replace(/^\/+/, '')
      .replace(/^api\/+/, '');
  }

  function buildError(status, payload, route) {
    const issue = payload && typeof payload.issue === 'object' ? payload.issue : null;
    const code = (issue && issue.code) || (payload && payload.code) || 'HTTP_' + status;
    const msg =
      (issue && issue.message) ||
      (payload && payload.error) ||
      (payload && payload.message) ||
      '请求 /api/' + route + ' 失败（HTTP ' + status + '）';
    const err = new Error(msg);
    err.status = status;
    err.code = code;
    err.details = (issue && issue.details) || (payload && payload.details) || null;
    err.payload = payload;
    if (code === 'RESTART_REQUIRED') WB.emit('restart-required');
    if (status === 403 && (code === 'SESSION_EXPIRED' || msg === '无效的本机会话')) {
      err.message = '本机会话已失效，请刷新页面后重试。';
      WB.emit('session-expired');
    }
    return err;
  }

  WB.get = async function (route, query) {
    const clean = normalizeRoute(route);
    const qs = new URLSearchParams();
    if (query && typeof query === 'object') {
      Object.keys(query).forEach(function (k) {
        const v = query[k];
        if (v !== undefined && v !== null && v !== '') qs.set(k, String(v));
      });
    }
    const url = '/api/' + clean + (qs.toString() ? '?' + qs.toString() : '');
    const res = await fetch(url, {
      method: 'GET',
      headers: { Accept: 'application/json' },
    });
    let payload = {};
    try {
      payload = await res.json();
    } catch (_) {
      payload = {};
    }
    if (!res.ok) throw buildError(res.status, payload, clean);
    if (payload && payload.restart_required) WB.emit('restart-required');
    if (payload && typeof payload.token === 'string' && payload.token) {
      WB.state.token = payload.token;
    }
    return payload;
  };

  let bootstrapPromise = null;

  WB.bootstrap = function () {
    if (!bootstrapPromise) {
      bootstrapPromise = WB.get('portal/bootstrap').then(function (info) {
        WB.state.token = info.token || WB.state.token;
        WB.state.version = info.version || '0.1.0';
        WB.state.date = info.date || '';
        WB.state.weekday = info.weekday || '';
        WB.state.timezone = info.timezone || 'Asia/Shanghai';
        WB.state.env_mode = info.env_mode || 'demo';
        WB.state.env_mode_label = info.env_mode_label || WB.envLabelZh(WB.state.env_mode);
        WB.state.dataset_label = info.dataset_label || '';
        WB.state.database_id = info.database_id || '';
        WB.emit('bootstrap', info);
        return info;
      }).catch(function (err) {
        bootstrapPromise = null;
        throw err;
      });
    }
    return bootstrapPromise;
  };

  WB.ready = null; // shell.js 初始化时绑定到 bootstrap()

  WB.post = async function (route, data) {
    const clean = normalizeRoute(route);
    if (!WB.state.token) {
      await WB.bootstrap();
    }
    const res = await fetch('/api/' + clean, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
        'X-Editor-Token': WB.state.token,
      },
      body: JSON.stringify(data === undefined ? {} : data),
    });
    let payload = {};
    try {
      payload = await res.json();
    } catch (_) {
      payload = {};
    }
    if (!res.ok) throw buildError(res.status, payload, clean);
    if (payload && payload.restart_required) WB.emit('restart-required');
    return payload;
  };

  WB.api = function (route, data) {
    const clean = normalizeRoute(route);
    if (data === undefined && GET_ONLY_ROUTES.has(clean)) {
      return WB.get(clean);
    }
    return WB.post(clean, data === undefined ? {} : data);
  };

  WB.refreshEnvStatus = async function () {
    const info = await WB.get('portal/bootstrap');
    WB.state.token = info.token || WB.state.token;
    WB.state.date = info.date || WB.state.date;
    WB.state.weekday = info.weekday || WB.state.weekday;
    WB.state.env_mode = info.env_mode || 'demo';
    WB.state.env_mode_label = info.env_mode_label || WB.envLabelZh(WB.state.env_mode);
    WB.state.dataset_label = info.dataset_label || '';
    WB.state.database_id = info.database_id || WB.state.database_id;
    WB.emit('env-changed', {
      env_mode: WB.state.env_mode,
      env_mode_label: WB.state.env_mode_label,
      dataset_label: WB.state.dataset_label,
      database_id: WB.state.database_id,
    });
    return info;
  };
})();
