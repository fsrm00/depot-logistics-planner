'use strict';
/* 运输参数版本页：模板、常用表单、完整 JSON、求解参数、另存与应用。
   接口：GET /api/portal/bootstrap（token）；POST /api/parameters/list、/api/parameters/save、/api/maps/list。
   参数语义严格对齐 ui/daily-plan.js 的 params() 与 delivery_api.demo_defaults()。 */
(function () {
  const P = window.Portal;
  const $ = function (id) { return document.getElementById(id); };
  if (!P) {
    document.body.insertAdjacentHTML('afterbegin',
      '<p class="parameters-alert error">门户公共脚本未载入，无法读取会话令牌。</p>');
    return;
  }

  const S = {
    draft: null,
    vehicleRows: [],
    maps: [],
    points: [],
    versions: [],
    currentId: '',
    jsonOk: true,
    saving: false,
    tokenReady: false,
  };

  const SOLVER_ENGINES = ['ortools_cpsat', 'greedy_baseline'];
  const TEMPLATE_LABELS = {
    synthetic: '合成演示参数（synthetic）',
    half_day: '半日班次（4 小时）',
    full_shift: '整班 + 午休禁行',
    empty: '空模板',
  };
  const TEMPLATE_HINTS = {
    synthetic: '合成演示值只用于走通链路，不代表现场实测位置、载荷或时间窗。',
    half_day: '半日班次模板：0–14400 秒，最晚送达 12600 秒，装卸各 300 秒。',
    full_shift: '整班模板：0–37800 秒，最晚送达 34200 秒，午休禁行，含 3 台示例叉车。',
    empty: '空模板只保留场景类型，需补时间窗、取送点、载荷与车辆后才能求解。',
  };
  const NUMBER_FIELDS = [
    ['origin_s', 'originS'], ['end_s', 'endS'], ['due_s', 'dueS'], ['release_s', 'releaseS'],
    ['load_s', 'loadS'], ['unload_s', 'unloadS'], ['cargo_mass_kg', 'cargoMass'],
  ];

  function clone(value) {
    return value === null || value === undefined ? value : JSON.parse(JSON.stringify(value));
  }

  function esc(value) {
    return P.esc(value);
  }

  function secToClock(value) {
    const total = Number(value);
    if (!Number.isFinite(total) || total < 0) return '';
    const hour = Math.floor(total / 3600);
    const minute = Math.floor((total % 3600) / 60);
    const second = Math.round(total % 60);
    const head = String(hour).padStart(2, '0') + ':' + String(minute).padStart(2, '0');
    return second ? head + ':' + String(second).padStart(2, '0') : head;
  }

  function clockToSec(text) {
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
  }

  function setAlert(message, kind) {
    const host = $('pageAlert');
    host.hidden = !message;
    host.className = 'parameters-alert' + (kind ? ' ' + kind : '');
    host.textContent = message || '';
  }

  function setSaveStatus(message, kind) {
    const host = $('saveStatus');
    host.className = 'parameters-save-status' + (kind ? ' ' + kind : '');
    host.textContent = message;
  }

  function setJsonStatus(message, kind) {
    const host = $('jsonStatus');
    host.className = 'parameters-json-status' + (kind ? ' ' + kind : '');
    host.textContent = message;
  }

  function apiError(error, action) {
    if (error && error.status === 404) {
      return action + '接口尚未可用（HTTP 404）。页面可继续编辑，待 /api/parameters 与 /api/maps/list 接入后刷新即可。';
    }
    return action + '失败：' + (error && error.message ? error.message : String(error));
  }

  function symbolicallyShort(path) {
    const raw = String(path || '');
    if (!raw) return '';
    const tail = raw.replace(/^dbmap:/, '');
    return tail.length > 12 ? tail.slice(0, 10) + '…' : tail;
  }

  function mapLabel(path) {
    if (!path) return '未绑定地图';
    const hit = S.maps.find(function (item) { return item.path === path; });
    return hit ? hit.name : '地图 ' + symbolicallyShort(path);
  }

  function updateSolverHint() {
    const host = $('solverEngineHint');
    const select = $('solverEngine');
    if (!host || !select) return;
    const greedy = select.value === 'greedy_baseline';
    host.hidden = false;
    host.classList.toggle('is-warn', greedy);
    host.textContent = greedy
      ? '已选择 greedy_baseline 贪心基线：可用于快速基线对照，在并箱场景会使用单元化基线/事件搜索回退（不作合并寻优或全局最优证明）；日常排产建议改用 ortools_cpsat。'
      : 'ortools_cpsat 支持并箱 / 合并送货与时间窗约束，常规双列排产请使用该引擎。';
  }

  function vehicleCount(overlay) {
    if (Array.isArray(overlay && overlay.vehicles)) return overlay.vehicles.length;
    if (overlay && overlay.vehicle && typeof overlay.vehicle === 'object') return 1;
    return 0;
  }

  /* ------------------------------------------------------------------ */
  /* 模板                                                                */
  /* ------------------------------------------------------------------ */
  function buildTemplate(kind) {
    if (kind === 'half_day') {
      return {
        scenario_kind: 'field',
        origin_s: 0,
        end_s: 14400,
        due_s: 12600,
        release_s: 0,
        cargo_mass_kg: 300,
        load_s: 300,
        unload_s: 300,
        notes: ['半日班次模板：数值可按现场装卸实测调整。'],
      };
    }
    if (kind === 'full_shift') {
      return {
        scenario_kind: 'field',
        origin_s: 0,
        end_s: 37800,
        due_s: 34200,
        release_s: 0,
        cargo_mass_kg: 300,
        load_s: 300,
        unload_s: 300,
        lunch_break_forbidden: true,
        vehicles: [
          { id: 'FORK_2T_1', type_id: 'FORK_2T', capacity_kg: 1000, speed_mps: 1.0 },
          { id: 'FORK_2T_2', type_id: 'FORK_2T', capacity_kg: 1000, speed_mps: 1.0 },
          { id: 'TRACTOR_1', type_id: 'TRACTOR', capacity_kg: 2000, speed_mps: 1.2 },
        ],
        notes: ['整班模板：车型与台数需按现场车队核实。'],
      };
    }
    if (kind === 'empty') {
      return { scenario_kind: 'field', origin_s: 0, notes: ['空模板：请补齐时间窗、取送点、载荷与车辆。'] };
    }
    return {
      scenario_kind: 'synthetic',
      origin_s: 0,
      end_s: 37800,
      due_s: 34200,
      release_s: 0,
      pickup_id: 'DEMO_STORE',
      pickup_name: '演示取货点（合成）',
      delivery_id: 'DEMO_STATION',
      delivery_name: '演示送货点（合成）',
      cargo_mass_kg: 120,
      load_s: 180,
      unload_s: 180,
      distance_m: 40,
      travel_s: 60,
      use_hourly_events: true,
      use_hourly_windows: true,
      notes: ['合成演示参数：不代表现场实测位置、载荷或时间窗。'],
    };
  }

  function suggestName(kind) {
    const now = new Date();
    const stamp = String(now.getMonth() + 1).padStart(2, '0') + String(now.getDate()).padStart(2, '0')
      + '-' + String(now.getHours()).padStart(2, '0') + String(now.getMinutes()).padStart(2, '0');
    return '运输参数-' + (TEMPLATE_LABELS[kind] || '模板').split('（')[0] + '-' + stamp;
  }

  /* ------------------------------------------------------------------ */
  /* 表单 ⇄ 参数对象                                                      */
  /* ------------------------------------------------------------------ */
  function assignNumber(obj, key, text) {
    const raw = String(text || '').trim();
    if (!raw) { delete obj[key]; return; }
    const value = Number(raw);
    if (!Number.isFinite(value)) { delete obj[key]; return; }
    obj[key] = value;
  }

  function normalizeVehicle(row, index) {
    const out = clone(row) || {};
    const typeId = String(out.type_id || '').trim();
    const id = String(out.id || '').trim();
    out.id = id || ((typeId || 'VEHICLE') + '_' + (index + 1));
    if (typeId) out.type_id = typeId; else delete out.type_id;
    const capacity = Number(out.capacity_kg);
    if (Number.isFinite(capacity) && capacity > 0) out.capacity_kg = capacity; else delete out.capacity_kg;
    const speed = Number(out.speed_mps);
    if (Number.isFinite(speed) && speed > 0) out.speed_mps = speed; else delete out.speed_mps;
    if (!String(out.depot_name || '').trim()) delete out.depot_name;
    if (!out.depot_id) delete out.depot_id;
    return out;
  }

  function collectForm(base) {
    const obj = base && typeof base === 'object' ? base : {};
    obj.scenario_kind = $('scenarioKind').value;
    ['origin_s', 'end_s', 'due_s', 'release_s'].forEach(function (key) {
      const raw = String($({ origin_s: 'originS', end_s: 'endS', due_s: 'dueS', release_s: 'releaseS' }[key]).value || '').trim();
      if (!raw) { delete obj[key]; return; }
      const seconds = clockToSec(raw);
      if (seconds === null) delete obj[key];
      else if (Number.isFinite(seconds)) obj[key] = seconds;
      else obj[key] = raw; /* 保留非法输入，由保存前校验拦截并提示。 */
    });
    ['load_s', 'unload_s', 'cargo_mass_kg'].forEach(function (key) {
      assignNumber(obj, key, $({ load_s: 'loadS', unload_s: 'unloadS', cargo_mass_kg: 'cargoMass' }[key]).value);
    });

    const pickup = $('pickupName').value.trim();
    const delivery = $('deliveryName').value.trim();
    if (pickup) obj.pickup_name = pickup; else delete obj.pickup_name;
    if (delivery) obj.delivery_name = delivery; else delete obj.delivery_name;

    const shipping = $('lunchForbidden').checked;
    if (shipping) obj.lunch_break_forbidden = true; else delete obj.lunch_break_forbidden;
    if ($('hourlyEvents').checked) obj.use_hourly_events = true; else delete obj.use_hourly_events;
    if ($('hourlyWindows').checked) obj.use_hourly_windows = true; else delete obj.use_hourly_windows;

    const mapPath = $('mapSelect').value.trim();
    if (mapPath) {
      const binding = obj.map_binding && typeof obj.map_binding === 'object' ? obj.map_binding : {};
      binding.map_path = mapPath;
      if (pickup) binding.pickup_name = pickup; else delete binding.pickup_name;
      if (delivery) binding.delivery_name = delivery; else delete binding.delivery_name;
      binding.routing_mode = $('routingMode').value;
      const speed = Number($('speedMps').value);
      binding.speed_mps = Number.isFinite(speed) && speed > 0 ? speed : 1.5;
      obj.map_binding = binding;
    } else {
      delete obj.map_binding;
    }

    if (S.vehicleRows.length) {
      obj.vehicles = S.vehicleRows.map(normalizeVehicle);
      delete obj.vehicle;
    } else {
      delete obj.vehicles;
    }
    return obj;
  }

  function formChanged() {
    if (!S.jsonOk) {
      setJsonStatus('完整 JSON 当前无法解析，表单改动尚未写回；请先修正 JSON 或点「从 JSON 同步表单」。', 'error');
      return;
    }
    S.draft = collectForm(S.draft && typeof S.draft === 'object' ? S.draft : {});
    $('overlayJson').value = JSON.stringify(S.draft, null, 2);
    S.jsonOk = true;
    updateSummary();
    setJsonStatus('JSON 有效 · 顶层 ' + Object.keys(S.draft).length + ' 个字段 · 保存时创建新版本', 'ok');
  }

  function renderMapOptions(selected) {
    const select = $('mapSelect');
    const current = selected === undefined ? select.value : selected;
    const options = ['<option value="">不用地图（合成距离）</option>'];
    S.maps.forEach(function (item) {
      const version = item.version ? ' · v' + item.version : '';
      options.push('<option value="' + esc(item.path) + '">' + esc(item.name || '未命名地图')
        + ' · ' + esc(symbolicallyShort(item.path)) + version + '</option>');
    });
    if (current && !S.maps.some(function (item) { return item.path === current; })) {
      options.push('<option value="' + esc(current) + '">自定义路径 · ' + esc(symbolicallyShort(current)) + '（不在当前列表）</option>');
    }
    select.innerHTML = options.join('');
    select.value = current || '';
  }

  function renderPointOptions() {
    const list = $('pointOptions');
    if (!list) return;
    list.replaceChildren();
    S.points.forEach(function (item) {
      const option = document.createElement('option');
      option.value = item.name;
      if (item.source) option.label = item.source;
      list.append(option);
    });
  }

  function renderVehicles() {
    const tbody = $('vehicleBody');
    tbody.replaceChildren();
    if (!S.vehicleRows.length) {
      const tr = document.createElement('tr');
      tr.innerHTML = '<td colspan="5" class="parameters-hint">尚未配置车辆；可套用模板或新增一行。求解前需要至少一辆兼容车辆。</td>';
      tbody.append(tr);
      return;
    }
    S.vehicleRows.forEach(function (row, index) {
      const tr = document.createElement('tr');
      tr.dataset.vehicleIndex = String(index);
      tr.innerHTML = '<td data-label="车辆 / 车型"><input data-vk="id" class="parameters-vehicle-id" type="text" aria-label="第 ' + (index + 1) + ' 辆车 id" value="' + esc(row.id || '') + '" placeholder="自动生成">'
        + '<input data-vk="type_id" class="parameters-vehicle-type" type="text" aria-label="第 ' + (index + 1) + ' 辆车车型" value="' + esc(row.type_id || '') + '" placeholder="车型 type_id" style="margin-top:5px"></td>'
        + '<td data-label="额定载重（kg）"><input data-vk="capacity_kg" type="number" min="1" step="50" aria-label="第 ' + (index + 1) + ' 辆车额定载重" value="' + esc(row.capacity_kg === undefined ? '' : row.capacity_kg) + '"></td>'
        + '<td data-label="车速（m/s）"><input data-vk="speed_mps" type="number" min="0.1" max="10" step="0.1" aria-label="第 ' + (index + 1) + ' 辆车车速" value="' + esc(row.speed_mps === undefined ? '' : row.speed_mps) + '"></td>'
        + '<td data-label="待命点"><input data-vk="depot_name" type="text" list="pointOptions" aria-label="第 ' + (index + 1) + ' 辆车待命点" value="' + esc(row.depot_name || '') + '" placeholder="地图待命点"></td>'
        + '<td data-label="操作"><button class="portal-btn" type="button" data-action="remove-vehicle" data-index="' + index + '">移除</button></td>';
      tr.querySelectorAll('input').forEach(function (input) {
        input.addEventListener('change', function () {
          const key = input.dataset.vk;
          const target = S.vehicleRows[index];
          if (!target) return;
          if (key === 'capacity_kg' || key === 'speed_mps') {
            const value = input.value.trim() === '' ? undefined : Number(input.value);
            if (value === undefined || !Number.isFinite(value)) delete target[key]; else target[key] = value;
          } else {
            const value = input.value.trim();
            if (value) target[key] = value; else delete target[key];
          }
          formChanged();
        });
      });
      tbody.append(tr);
    });
  }

  function writeSolver(solver) {
    const select = $('solverEngine');
    const old = select.querySelector('option[data-unsupported="1"]');
    if (old) old.remove();
    const engine = solver && typeof solver.engine === 'string' ? solver.engine : 'ortools_cpsat';
    if (!SOLVER_ENGINES.includes(engine)) {
      const option = document.createElement('option');
      option.value = engine;
      option.dataset.unsupported = '1';
      option.textContent = engine + '（未支持，保存时将改为 ortools_cpsat）';
      select.append(option);
    }
    select.value = SOLVER_ENGINES.includes(engine) ? engine : engine;
    $('solverTimeLimit').value = solver && Number.isFinite(Number(solver.time_limit_s)) ? String(solver.time_limit_s) : '';
    $('solverWorkers').value = solver && Number.isFinite(Number(solver.num_workers)) ? String(solver.num_workers) : '';
    $('solverGreedyHint').checked = Boolean(solver && solver.use_greedy_hint);
    updateSolverHint();
    updateSummary();
  }

  function writeForm(overlay) {
    const obj = overlay && typeof overlay === 'object' ? overlay : {};
    S.vehicleRows = Array.isArray(obj.vehicles)
      ? clone(obj.vehicles)
      : (obj.vehicle && typeof obj.vehicle === 'object' ? [clone(obj.vehicle)] : []);
    $('scenarioKind').value = obj.scenario_kind === 'synthetic' ? 'synthetic' : 'field';
    $('originS').value = secToClock(obj.origin_s);
    $('endS').value = secToClock(obj.end_s);
    $('dueS').value = secToClock(obj.due_s);
    $('releaseS').value = secToClock(obj.release_s);
    $('loadS').value = obj.load_s === undefined || obj.load_s === null ? '' : String(obj.load_s);
    $('unloadS').value = obj.unload_s === undefined || obj.unload_s === null ? '' : String(obj.unload_s);
    $('cargoMass').value = obj.cargo_mass_kg === undefined || obj.cargo_mass_kg === null ? '' : String(obj.cargo_mass_kg);
    $('lunchForbidden').checked = Boolean(obj.lunch_break_forbidden);
    $('hourlyEvents').checked = Boolean(obj.use_hourly_events);
    $('hourlyWindows').checked = Boolean(obj.use_hourly_windows);
    $('pickupName').value = obj.pickup_name || (obj.map_binding && obj.map_binding.pickup_name) || '';
    $('deliveryName').value = obj.delivery_name || (obj.map_binding && obj.map_binding.delivery_name) || '';
    const mapPath = (obj.map_binding && obj.map_binding.map_path) || '';
    renderMapOptions(mapPath);
    const routing = (obj.map_binding && obj.map_binding.routing_mode) || 'planned_roads';
    $('routingMode').value = routing === 'strict_ground_aisle' ? 'strict_ground_aisle' : 'planned_roads';
    const speed = obj.map_binding && Number(obj.map_binding.speed_mps);
    $('speedMps').value = Number.isFinite(speed) && speed > 0 ? String(speed) : '1.5';
    renderVehicles();
    updateSummary();
  }

  function updateSummary() {
    const obj = S.draft || {};
    const end = obj.end_s === undefined || obj.end_s === null ? '未设时间窗' : '班次至 ' + secToClock(obj.end_s);
    const base = S.currentId ? '基于版本 ' + String(S.currentId).slice(0, 8) : '新版本（未保存）';
    const engine = $('solverEngine') ? $('solverEngine').value : '未设';
    const engineLabel = engine === 'greedy_baseline' ? 'greedy_baseline（基线对照）' : engine;
    $('draftSummary').textContent = '草稿：' + (obj.scenario_kind || '未设场景') + ' · ' + mapLabel(obj.map_binding && obj.map_binding.map_path)
      + ' · ' + vehicleCount(obj) + ' 辆车 · ' + end + ' · 求解 ' + engineLabel
      + ' · ' + base;
  }

  /* ------------------------------------------------------------------ */
  /* JSON                                                                */
  /* ------------------------------------------------------------------ */
  function readJson(showError) {
    let parsed;
    try {
      parsed = JSON.parse($('overlayJson').value);
    } catch (error) {
      if (showError) setJsonStatus('JSON 解析失败：' + error.message, 'error');
      return null;
    }
    if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') {
      if (showError) setJsonStatus('overlay_params 须为 JSON 对象，不能是数组或空值。', 'error');
      return null;
    }
    return parsed;
  }

  function syncFormFromJson() {
    const parsed = readJson(true);
    if (!parsed) return;
    S.draft = parsed;
    S.jsonOk = true;
    S.currentId = '';
    setApply(null);
    writeForm(parsed);
    setJsonStatus('已从 JSON 同步到表单；保存将创建新版本。', 'ok');
    setSaveStatus('JSON 已同步。确认字段后「另存为新版本」。', 'warn');
  }

  function formatJson() {
    const parsed = readJson(true);
    if (!parsed) return;
    $('overlayJson').value = JSON.stringify(parsed, null, 2);
    S.draft = parsed;
    S.jsonOk = true;
    setJsonStatus('已格式化 · 顶层 ' + Object.keys(parsed).length + ' 个字段', 'ok');
  }

  async function copyJson() {
    const text = $('overlayJson').value;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        throw new Error('clipboard unavailable');
      }
      setJsonStatus('JSON 已复制到剪贴板。', 'ok');
    } catch (error) {
      const area = $('overlayJson');
      area.focus();
      area.select();
      setJsonStatus('浏览器未授权剪贴板，请按 Ctrl+C 复制已选中的 JSON。', 'warn');
    }
  }

  /* ------------------------------------------------------------------ */
  /* 校验                                                                */
  /* ------------------------------------------------------------------ */
  function solverFromForm() {
    const solver = { engine: $('solverEngine').value, use_greedy_hint: $('solverGreedyHint').checked };
    const limit = $('solverTimeLimit').value.trim();
    if (limit) solver.time_limit_s = Number(limit);
    const workers = $('solverWorkers').value.trim();
    if (workers) solver.num_workers = Number(workers);
    return solver;
  }

  function validate(overlay, solver) {
    const errors = [];
    const warnings = [];
    NUMBER_FIELDS.forEach(function (pair) {
      const key = pair[0];
      if (overlay[key] === undefined || overlay[key] === null) return;
      const value = Number(overlay[key]);
      if (!Number.isFinite(value)) errors.push(key + ' 必须是数字（当前：' + overlay[key] + '）。');
      else if (value < 0) errors.push(key + ' 不能为负数。');
    });
    if (solver.engine && !SOLVER_ENGINES.includes(solver.engine)) {
      errors.push('求解引擎 ' + solver.engine + ' 未支持，仅支持 ortools_cpsat、greedy_baseline。');
    }
    if (solver.time_limit_s !== undefined && (!Number.isFinite(solver.time_limit_s) || solver.time_limit_s < 1 || solver.time_limit_s > 60)) {
      errors.push('求解时限须为 1–60 秒。');
    }
    if (solver.num_workers !== undefined && (!Number.isInteger(solver.num_workers) || solver.num_workers < 1 || solver.num_workers > 16)) {
      errors.push('并行线程须为 1–16 的整数。');
    }
    const origin = overlay.origin_s === undefined ? 0 : Number(overlay.origin_s);
    if (overlay.end_s !== undefined && overlay.end_s !== null && Number.isFinite(Number(overlay.end_s))) {
      if (Number(overlay.end_s) <= origin) errors.push('结束时间窗 end_s 必须晚于开始 origin_s。');
    } else {
      warnings.push('未设置结束时间窗 end_s。');
    }
    if (!overlay.map_binding || !overlay.map_binding.map_path) warnings.push('未绑定参考地图，日计划将沿用合成距离或手工距离。');
    if (!overlay.pickup_name || !overlay.delivery_name) warnings.push('取货点或送货点未填写，日计划载入后仍可补。');
    if (vehicleCount(overlay) === 0) warnings.push('未配置车辆 vehicles，求解前需补齐。');
    (overlay.vehicles || []).forEach(function (vehicle, index) {
      if (!vehicle.type_id) warnings.push('第 ' + (index + 1) + ' 辆车缺少 type_id。');
      if (vehicle.capacity_kg !== undefined && !(Number(vehicle.capacity_kg) > 0)) errors.push('第 ' + (index + 1) + ' 辆车额定载重须为正数。');
      if (vehicle.speed_mps !== undefined && !(Number(vehicle.speed_mps) > 0)) errors.push('第 ' + (index + 1) + ' 辆车车速须为正数。');
    });
    if (overlay.scenario_kind === 'synthetic') warnings.push('当前为 synthetic 合成演示参数，不能被当作现场实测依据。');
    if (solver.engine === 'greedy_baseline') warnings.push('greedy_baseline 为快速基线对照引擎（支持并箱回退但非全局最优），常规双列排产建议选用 ortools_cpsat。');
    if (overlay.scenario_kind === 'field') warnings.push('现场参数可保存，当前求解器仅支持合成演示。');
    if (overlay.scenario_kind !== undefined && !['synthetic', 'field'].includes(overlay.scenario_kind)) {
      warnings.push('scenario_kind 为 ' + overlay.scenario_kind + '，不是 synthetic / field。');
    }
    return { errors: errors, warnings: warnings };
  }

  /* ------------------------------------------------------------------ */
  /* 版本库                                                              */
  /* ------------------------------------------------------------------ */
  function normalizeItem(item) {
    const out = item && typeof item === 'object' ? item : {};
    return {
      id: out.id === undefined || out.id === null ? '' : String(out.id),
      name: out.name || '未命名版本',
      created_at: out.created_at || '',
      overlay_params: out.overlay_params && typeof out.overlay_params === 'object' ? out.overlay_params : {},
      solver: out.solver && typeof out.solver === 'object' ? out.solver : {},
    };
  }

  function ingest(item) {
    const normalized = normalizeItem(item);
    const index = S.versions.findIndex(function (row) { return row.id === normalized.id; });
    if (index >= 0) S.versions.splice(index, 1);
    S.versions.unshift(normalized);
    return normalized;
  }

  function versionRow(item) {
    const overlay = item.overlay_params || {};
    const engine = item.solver && item.solver.engine ? item.solver.engine : '未设求解参数';
    const engineTag = engine === 'greedy_baseline' ? 'json' : (SOLVER_ENGINES.includes(engine) ? 'ok' : 'json');
    const end = overlay.end_s === undefined || overlay.end_s === null ? '未设时间窗' : '班次至 ' + secToClock(overlay.end_s);
    const idText = item.id ? String(item.id) : '无 ID';
    const current = item.id && item.id === S.currentId ? ' is-current' : '';
    const applyHref = item.id && overlay.scenario_kind === 'synthetic' ? '/daily-plan?parameter_version_id=' + encodeURIComponent(item.id) : '';
    const apply = applyHref
      ? '<a class="portal-btn" href="' + esc(applyHref) + '">应用到日计划</a>'
      : '<span class="portal-btn" aria-disabled="true" title="仅合成演示版本可应用">不可应用</span>';
    return '<article class="parameters-version' + current + '" data-version-id="' + esc(item.id) + '">'
      + '<div class="parameters-version-main">'
      + '<div class="parameters-version-title"><strong>' + esc(item.name) + '</strong>'
      + '<span class="parameters-tag ' + engineTag + '">' + esc(engine) + '</span></div>'
      + '<p class="parameters-version-meta">'
      + '<span>' + esc(P.dateText(item.created_at)) + '</span>'
      + '<span>' + esc(mapLabel(overlay.map_binding && overlay.map_binding.map_path)) + '</span>'
      + '<span>' + vehicleCount(overlay) + ' 辆车</span>'
      + '<span>' + esc(end) + '</span>'
      + '<code title="' + esc(idText) + '">ID ' + esc(idText.slice(0, 8)) + '</code>'
      + '</p></div>'
      + '<div class="parameters-version-actions">'
      + '<button class="portal-btn" type="button" data-action="load" data-id="' + esc(item.id) + '"' + (item.id ? '' : ' disabled') + '>载入编辑</button>'
      + apply
      + '</div></article>';
  }

  function renderVersions() {
    const host = $('versionList');
    const query = $('versionSearch').value.trim().toLowerCase();
    const visible = S.versions.filter(function (item) {
      if (!query) return true;
      return String(item.name).toLowerCase().includes(query) || String(item.id).toLowerCase().includes(query);
    });
    $('versionCount').textContent = '共 ' + S.versions.length + ' 个版本'
      + (query ? '，匹配 ' + visible.length + ' 个' : '');
    if (!S.versions.length) {
      host.innerHTML = '<p class="portal-note">尚无已保存版本。编辑下方表单并「另存为新版本」后，会出现在这里。</p>';
      return;
    }
    if (!visible.length) {
      host.innerHTML = '<p class="portal-note">没有匹配「' + esc($('versionSearch').value.trim()) + '」的版本。</p>';
      return;
    }
    host.innerHTML = visible.map(versionRow).join('');
  }

  async function loadVersions(silent) {
    try {
      const response = await P.api('parameters/list', {});
      const items = Array.isArray(response.items) ? response.items : (Array.isArray(response) ? response : []);
      S.versions = items.map(normalizeItem);
      renderVersions();
      if (!silent) setAlert('', '');
    } catch (error) {
      $('versionCount').textContent = '读取失败';
      $('versionList').innerHTML = '<p class="portal-note error">' + esc(apiError(error, '读取参数版本')) + '</p>'
        + '<p class="parameters-row"><button class="portal-btn" type="button" data-action="retry">重试</button></p>';
      if (!silent) setAlert(apiError(error, '读取参数版本'), 'warn');
    }
  }

  function adopt(item) {
    S.currentId = item.id || '';
    $('versionName').value = item.name || '';
    S.draft = clone(item.overlay_params || {});
    S.jsonOk = true;
    $('overlayJson').value = JSON.stringify(S.draft, null, 2);
    writeForm(S.draft);
    writeSolver(item.solver || {});
    setJsonStatus('JSON 有效 · 顶层 ' + Object.keys(S.draft).length + ' 个字段 · 保存将创建新版本', 'ok');
    setApply(item);
    renderVersions();
  }

  function loadVersionById(id) {
    const item = S.versions.find(function (row) { return row.id === String(id); });
    if (!item) {
      setSaveStatus('未找到该版本，请刷新版本库后重试。', 'error');
      return;
    }
    adopt(item);
    setSaveStatus('已载入「' + item.name + '」。修改后保存会创建新版本，旧版本保持不变。', 'ok');
    setAlert('已载入版本「' + item.name + '」，可编辑后另存或直接应用。', 'ok');
    const editor = $('editorTitle');
    if (editor && typeof editor.scrollIntoView === 'function') editor.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function setApply(item) {
    const link = $('applyLink');
    if (item && item.id && item.overlay_params.scenario_kind === 'synthetic') {
      link.href = '/daily-plan?parameter_version_id=' + encodeURIComponent(item.id);
      link.setAttribute('aria-disabled', 'false');
      link.title = '带参数版本 ' + item.id + ' 打开当日多车排期';
    } else {
      link.href = '/daily-plan';
      link.setAttribute('aria-disabled', 'true');
      link.title = item ? '现场参数仅可保存，当前求解器仅支持合成演示' : '请先保存或载入合成演示版本';
    }
  }

  /* ------------------------------------------------------------------ */
  /* 模板套用与保存                                                       */
  /* ------------------------------------------------------------------ */
  function applyTemplate(kind) {
    if (kind === 'saved') {
      if (!S.versions.length) {
        setAlert('尚无已保存版本可载入。请先套用内置模板并另存。', 'warn');
        $('templateSelect').value = 'synthetic';
        return;
      }
      loadVersionById(S.versions[0].id);
      $('templateSelect').value = 'saved';
      return;
    }
    const overlay = buildTemplate(kind);
    S.currentId = '';
    S.draft = clone(overlay);
    S.jsonOk = true;
    writeForm(overlay);
    writeSolver({ engine: 'ortools_cpsat', time_limit_s: 20, use_greedy_hint: false, num_workers: 4 });
    $('overlayJson').value = JSON.stringify(overlay, null, 2);
    $('pickupName').value = overlay.pickup_name || '';
    $('deliveryName').value = overlay.delivery_name || '';
    $('templateHint').textContent = TEMPLATE_HINTS[kind] || TEMPLATE_HINTS.synthetic;
    $('versionName').value = suggestName(kind);
    setApply(null);
    setJsonStatus('JSON 有效 · 顶层 ' + Object.keys(overlay).length + ' 个字段 · 修改后另存为新版本', 'ok');
    setSaveStatus('已套用「' + TEMPLATE_LABELS[kind] + '」。确认字段与地图后「另存为新版本」。', 'warn');
    setAlert('已套用模板「' + TEMPLATE_LABELS[kind] + '」。模板值不是现场实测依据。', 'warn');
  }

  async function save() {
    if (S.saving) return;
    const name = $('versionName').value.trim();
    if (!name) {
      $('versionName').focus();
      setSaveStatus('请先填写新版本名称，再另存。', 'error');
      return;
    }
    if (!S.jsonOk) {
      setSaveStatus('完整 JSON 无法解析，修正后再保存。', 'error');
      $('overlayJson').focus();
      return;
    }
    const overlay = readJson(true);
    if (!overlay) {
      setSaveStatus('完整 JSON 无法解析，修正后再保存。', 'error');
      return;
    }
    S.draft = overlay;
    const solver = solverFromForm();
    const check = validate(overlay, solver);
    if (check.errors.length) {
      setSaveStatus('保存前需修正：' + check.errors.join('；'), 'error');
      setAlert('保存前需修正：' + check.errors.join('；'), 'error');
      return;
    }
    S.saving = true;
    const button = $('saveBtn');
    button.disabled = true;
    button.textContent = '保存中…';
    setSaveStatus('正在保存参数版本…');
    try {
      const response = await P.api('parameters/save', { name: name, overlay_params: overlay, solver: solver });
      const payload = response && response.item ? response.item : response;
      if (!payload || typeof payload !== 'object' || payload.id === undefined || payload.id === null || payload.id === '') {
        throw new Error('保存接口未返回版本 ID，无法确认版本已创建。');
      }
      const item = ingest(payload);
      adopt(item);
      setSaveStatus('已保存「' + item.name + '」。' + (item.overlay_params.scenario_kind === 'synthetic' ? '可应用到日计划。' : '现场参数暂不支持求解。'), 'ok');
      setAlert('已另存为新版本「' + item.name + '」（ID ' + String(item.id).slice(0, 8) + '）。'
        + (check.warnings.length ? '预检提示：' + check.warnings.join('；') : '预检通过。'), check.warnings.length ? 'warn' : 'ok');
      loadVersions(true);
    } catch (error) {
      const message = apiError(error, '保存参数版本');
      setSaveStatus(message, 'error');
      setAlert(message, 'error');
    } finally {
      S.saving = false;
      button.disabled = false;
      button.textContent = '另存为新版本';
    }
  }

  /* ------------------------------------------------------------------ */
  /* 事件绑定与初始化                                                     */
  /* ------------------------------------------------------------------ */
  function bind() {
    $('applyTemplateBtn').addEventListener('click', function () {
      applyTemplate($('templateSelect').value);
    });
    $('templateSelect').addEventListener('change', function () {
      if ($('templateSelect').value === 'saved') return;
      applyTemplate($('templateSelect').value);
    });
    $('addVehicleBtn').addEventListener('click', function () {
      S.vehicleRows.push({ id: '', type_id: 'FORK_2T', capacity_kg: 1000, speed_mps: 1.0 });
      renderVehicles();
      formChanged();
      setSaveStatus('已新增车辆行，请补车型与待命点。', 'warn');
    });
    $('vehicleBody').addEventListener('click', function (event) {
      const button = event.target.closest('button[data-action="remove-vehicle"]');
      if (!button) return;
      S.vehicleRows.splice(Number(button.dataset.index), 1);
      renderVehicles();
      formChanged();
    });
    $('vehicleBody').addEventListener('change', function () { /* 行内 input 已有监听 */ });

    const formIds = ['scenarioKind', 'mapSelect', 'routingMode', 'speedMps', 'pickupName', 'deliveryName',
      'originS', 'endS', 'dueS', 'releaseS', 'loadS', 'unloadS', 'cargoMass', 'lunchForbidden',
      'hourlyEvents', 'hourlyWindows'];
    formIds.forEach(function (id) {
      const input = $(id);
      input.addEventListener('change', formChanged);
      if (input.type === 'text' || input.type === 'number') input.addEventListener('blur', formChanged);
    });
    $('solverEngine').addEventListener('change', function () {
      if (!SOLVER_ENGINES.includes($('solverEngine').value)) {
        setSaveStatus('该求解引擎未支持，仅支持 ortools_cpsat、greedy_baseline。', 'error');
      }
      updateSolverHint();
      updateSummary();
    });

    $('overlayJson').addEventListener('input', function () {
      let timer = null;
      clearTimeout(timer);
      timer = setTimeout(function () {
        const parsed = readJson(false);
        if (!parsed) {
          S.jsonOk = false;
          setJsonStatus('JSON 解析失败：请检查括号、逗号与引号；保存已被拦截。', 'error');
          return;
        }
        S.jsonOk = true;
        S.draft = parsed;
        setJsonStatus('JSON 有效 · 顶层 ' + Object.keys(parsed).length + ' 个字段 · 点「从 JSON 同步表单」更新左侧', 'ok');
        updateSummary();
      }, 220);
    });
    $('overlayJson').addEventListener('blur', function () {
      const parsed = readJson(false);
      if (parsed) S.draft = parsed;
    });

    $('syncFormBtn').addEventListener('click', syncFormFromJson);
    $('formatJsonBtn').addEventListener('click', formatJson);
    $('copyJsonBtn').addEventListener('click', copyJson);
    $('saveBtn').addEventListener('click', save);
    $('reloadBtn').addEventListener('click', function () {
      loadVersions(false);
      loadMaps();
      loadMapPoints();
    });
    $('versionSearch').addEventListener('input', renderVersions);
    $('versionList').addEventListener('click', function (event) {
      const button = event.target.closest('button[data-action]');
      if (!button) return;
      if (button.dataset.action === 'retry') { loadVersions(false); return; }
      if (button.dataset.action === 'load') loadVersionById(button.dataset.id);
    });
    $('applyLink').addEventListener('click', function (event) {
      if ($('applyLink').getAttribute('aria-disabled') === 'true') {
        event.preventDefault();
        setSaveStatus($('applyLink').title, 'warn');
      }
    });
    $('useManualMapBtn').addEventListener('click', function () {
      const path = $('mapManual').value.trim();
      if (!path) {
        setSaveStatus('请先填写 dbmap 路径，或以 dbmap: 开头。', 'error');
        return;
      }
      if (!/^dbmap:/.test(path)) {
        setSaveStatus('地图路径需以 dbmap: 开头（当前接口约定为 dbmap:哈希）。', 'error');
        return;
      }
      renderMapOptions(path);
      formChanged();
      setSaveStatus('已使用手动地图路径；页面不会校验该哈希是否存在，请在日计划中确认。', 'warn');
    });
  }

  async function loadMaps() {
    try {
      const response = await P.api('maps/list', {});
      S.maps = Array.isArray(response.maps) ? response.maps.slice() : [];
      S.maps.sort(function (a, b) { return String(a.name || '').localeCompare(String(b.name || ''), 'zh-CN'); });
      renderMapOptions($('mapSelect').value);
      $('mapState').textContent = S.maps.length ? '地图 ' + S.maps.length + ' 张（dbmap）' : '地图库为空';
      if (!S.maps.length) {
        $('mapHint').textContent = '地图库为空；可不用地图（合成距离），或手动填写 dbmap 路径与取送点名称。';
      }
    } catch (error) {
      $('mapState').textContent = '地图读取失败';
      $('mapHint').textContent = apiError(error, '读取地图列表') + ' 当前可不用地图，或手动填写 dbmap 路径与取送点名称。';
    }
  }

  async function loadMapPoints() {
    const stateNode = $('pointState');
    try {
      const response = await fetch('/api/delivery/presets', { headers: { Accept: 'application/json' } });
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const payload = await response.json();
      const projects = Array.isArray(payload.map_projects) ? payload.map_projects : [];
      const seen = new Map();
      projects.forEach(function (project) {
        const source = String(project && project.name ? project.name : '').trim() || '未命名地图';
        const add = function (name) {
          const value = String(name === null || name === undefined ? '' : name).trim();
          if (!value) return;
          const key = value.toLowerCase();
          if (!seen.has(key)) seen.set(key, { name: value, source: source });
        };
        (Array.isArray(project && project.points) ? project.points : []).forEach(function (point) {
          add(point && point.name);
        });
        ['workstations', 'access_points', 'zones'].forEach(function (key) {
          (Array.isArray(project && project[key]) ? project[key] : []).forEach(add);
        });
      });
      S.points = Array.from(seen.values()).sort(function (a, b) {
        return a.name.localeCompare(b.name, 'zh-CN');
      });
      renderPointOptions();
      if (stateNode) {
        stateNode.textContent = S.points.length
          ? '点位候选 ' + S.points.length + ' 个（' + projects.length + ' 张地图）'
          : '地图库暂无点位候选，仍可手动填写';
      }
    } catch (error) {
      S.points = [];
      renderPointOptions();
      if (stateNode) stateNode.textContent = '点位候选读取失败（仍可手动填写）';
    }
  }

  async function init() {
    bind();
    try {
      const info = await P.bootstrap();
      S.tokenReady = Boolean(info && info.token);
      $('sessionState').textContent = S.tokenReady ? '会话就绪 · 令牌已获取' : '会话未返回令牌';
    } catch (error) {
      $('sessionState').textContent = '会话读取失败';
      setAlert('无法读取门户会话：' + (error && error.message ? error.message : String(error)), 'error');
    }
    await Promise.all([loadMaps(), loadVersions(true), loadMapPoints()]);
    applyTemplate('synthetic');
    updateSolverHint();
    setSaveStatus('先保存版本，再应用。模板值需按现场核实。', 'warn');
  }

  /* 供页面自检与后续集成读取，不作为公共 API。 */
  window.ParametersPage = {
    state: S,
    templates: TEMPLATE_LABELS,
    loadVersions: loadVersions,
    applyTemplate: applyTemplate,
  };

  init();
})();
