'use strict';
/* S4 首版只读方案查看器（plan-viewer 0.2.0 · 生产模式）
   唯一数据源：GPT ReadOnlyPlanProjection HTTP v0.1.0
     GET  /api/state -> token
     POST /api/visualization/{load,projection,state,inspect,events,compare}
   生产模式**不内置**本地投影/phase 计算：阶段、位置、载荷、比较一律取后端。
   接口不可用 -> 明确错误态（未连接/不可用），不静默改走另一套本地 builder。
   只读：不能拖节点/车辆、不能改路线/约束/参数；所有交互不改变投影身份。 */

const $ = id => document.getElementById(id);
const num = v => (v === null || v === undefined || v === '') ? null : (typeof v === 'number' ? v : Number(v));
const fmt = v => v === null || v === undefined ? '未知'
  : (typeof v === 'string' ? v : (Number.isInteger(v) ? String(v) : String(Math.round(v * 1000) / 1000)));
const clone = o => o === null || o === undefined ? o : JSON.parse(JSON.stringify(o));
const esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const COLORS = ['#1f6f9c', '#c2553b', '#4b8b5a', '#8b5fa8', '#b8873a', '#2f8f8f', '#a04b6e', '#5a6cb0', '#7a7a33', '#b05a2f'];

const S = {
  api: { token: null, projectionId: null, compareId: null, compareContract: null, error: null },
  projection: null, loading: false,
  selection: { kind: 'none', id: null },
  t: 0, playing: false, speed: 1, spatial: 'discrete',
  filters: { vehicles: new Set(), routes: true, nodes: true, unserved: true, labels: true },
  view: { t0: 0, t1: 1 }, map: { k: 1, tx: 0, ty: 0, autoFit: true },
  lastState: null, stateSeq: 0, stateError: null,
  compareResult: null, fatal: null
};

/* ---------------- 后端投影 API ---------------- */
const Api = {
  async token() {
    const r = await fetch('/api/state', { cache: 'no-store' });
    if (!r.ok) throw new Error('GET /api/state HTTP ' + r.status + '（后端未连接或未启动）');
    const s = await r.json();
    if (!s || !s.token) throw new Error('GET /api/state 未返回 token');
    S.api.token = s.token;
  },
  async post(route, body) {
    const controller = new AbortController(), timeoutMs = route === 'state' ? 2000 : 10000;
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    let r, text;
    try {
      r = await fetch('/api/visualization/' + route, {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Editor-Token': S.api.token },
        body: JSON.stringify(Object.assign({ version: '0.1.0' }, body || {})), signal: controller.signal
      });
      text = await r.text();
    } catch (error) {
      if (controller.signal.aborted) {
        const timeout = new Error(route + ' 接口响应超时（' + timeoutMs / 1000 + ' 秒），请稍后重试。');
        timeout.code = 'REQUEST_TIMEOUT'; throw timeout;
      }
      throw error;
    } finally { clearTimeout(timer); }
    let out = {};
    try { out = text ? JSON.parse(text) : {}; } catch (e) { out = { raw: text.slice(0, 400) }; }
    if (!r.ok) {
      const iss = out.issue || {};
      const err = new Error(iss.message || ('HTTP ' + r.status + ' ' + route));
      err.code = iss.code; err.path = iss.path; err.status = r.status;
      throw err;
    }
    return out;
  },
  async load(snapshot, result) {
    if (!S.api.token) await this.token();
    const p = await this.post('load', { snapshot, result });
    if (!p || !p.identity || !p.identity.projection_id) throw new Error('load 响应缺少 identity.projection_id');
    return p;   // 只返回；活动投影指针由调用方设置，避免比较投影覆盖主图
  },
  async state(t, spatial) {
    return this.post('state', { projection_id: S.api.projectionId, t: Number(t), unit: (S.projection.plan_clock || {}).unit, spatial_mode: spatial || S.spatial });
  },
  inspect(kind, id) { return this.post('inspect', { projection_id: S.api.projectionId, kind, id }); },
  events(q) { return this.post('events', Object.assign({ projection_id: S.api.projectionId }, q || {})); },
  compare(left, right, kind) { return this.post('compare', { left_projection_id: left, right_projection_id: right, comparison_kind: kind }); }
};

/* ---------------- 状态/错误 ---------------- */
function fatal(kind, title, detail) {
  S.fatal = { kind, title, detail };
  if (window.PlanViewer) window.PlanViewer.ready = false;
  ['map', 'gantt'].forEach(id => { if ($(id)) $(id).style.opacity = '0.25'; });
  const box = $('stateBox'); box.hidden = false; box.dataset.state = kind;
  box.querySelector('.chip').textContent = ({ empty: '空', failed: '失败', blocked: '不可用', invalid: '校验失败', stale: '过期' })[kind] || kind;
  box.querySelector('h2').textContent = title;
  box.querySelector('p').textContent = detail || '';
  $('modeChip').textContent = kind === 'blocked' ? '后端接口未连接' : '未载入';
  $('modeChip').className = 'badge err';
  const app = $('app'); app.dataset.dataMode = 'none'; app.dataset.apiOk = 'false';
}
function clearFatal() {
  $('stateBox').hidden = true;
  ['map', 'gantt'].forEach(id => { if ($(id)) $(id).style.opacity = ''; });
}

/* ---------------- 派生索引（只做契约字段的整理，不推断 phase/可行性） ---------------- */
function indexProjection(p) {
  const nodes = {}; (p.nodes || []).forEach(n => { nodes[n.id] = n; });
  const stops = {}; (p.stops || []).forEach(s => { stops[s.id] = s; });
  const legs = {}; (p.legs || []).forEach(l => { legs[l.id] = l; });
  const routes = (p.routes || []).map((r, i) => {
    const rs = (p.stops || []).filter(s => s.route_id === r.id).sort((a, b) => a.visit_index - b.visit_index);
    const rl = (p.legs || []).filter(l => l.route_id === r.id);
    const rev = (p.events || []).filter(e => e.route_id === r.id);
    return {
      id: r.id, vehicle_id: r.vehicle_id, color: COLORS[i % COLORS.length], route: r, stops: rs, legs: rl,
      intervals: rev.filter(e => e.temporal_kind === 'interval').sort((a, b) => a.t_start - b.t_start || a.t_end - b.t_end),
      instants: rev.filter(e => e.temporal_kind === 'instant')
    };
  });
  const startNodes = new Set(routes.filter(r => r.stops.length).map(r => r.stops[0].node_id));
  const snap = (p.sources || {}).snapshot || {};
  const ext = (((snap.scene_payload || {}).layout || {}).extensions || {}).solomon_scene || {};
  const dm = snap.display_mapping || ext.mapping || null;
  const mapping = (dm && dm.version === 'grid-to-abstract-v1' && dm.y_axis === 'up'
    && typeof dm.cells_per_unit === 'number' && typeof dm.origin_x === 'number' && typeof dm.origin_y === 'number'
    && typeof dm.offset_col === 'number' && typeof dm.offset_row === 'number') ? dm : null;
  return { nodes, stops, legs, routes, startNodes, mapping };
}
/* 抽象坐标 → 画布格心（只用投影 sources 里的显式 grid-to-abstract-v1；不可用则不给位置，不猜） */
function abstractToMap(pt) {
  const m = S.idx && S.idx.mapping;
  if (!m || !pt || typeof pt.x !== 'number' || typeof pt.y !== 'number') return null;
  const col = m.offset_col + (pt.x - m.origin_x) * m.cells_per_unit;
  const row = m.offset_row + (m.origin_y - pt.y) * m.cells_per_unit;
  if (!isFinite(col) || !isFinite(row)) return null;
  return { x: col + 0.5, y: row + 0.5 };   // 画布绘制格心（契约：逆变换不加 0.5）
}

/* ---------------- 启动 ---------------- */
async function boot(input) {
  if (S.loading) return;
  S.loading = true;
  try {
    if (!input || !input.snapshot || !input.result) {
      fatal('empty', '缺少输入', '生产模式需要调用 PlanViewer.boot({snapshot, result})，或由宿主在 ?snapshot=&result= 提供完整对象；页面不内置本地投影。');
      return;
    }
    let p;
    try {
      p = await Api.load(input.snapshot, input.result);
      S.api.projectionId = p.identity.projection_id;   // 主图指针 = A，比较不得改写
    } catch (e) {
      S.api.error = e;
      fatal('blocked', '后端投影接口不可用',
        'POST /api/visualization/load 失败：[' + (e.code || e.status || 'ERR') + '] ' + e.message +
        '。生产模式不使用本地投影替代；请启动/更新后端或检查 token。');
      return;
    }
    S.api.error = null;
    mount(p, input);
    if (input.compare && input.compare.snapshot && input.compare.result) {
      try {
        const cp = await Api.load(input.compare.snapshot, input.compare.result);
        S.api.compareId = cp.identity.projection_id; S.api.compareContract = cp;
        $('compareBtn').disabled = false; $('compareBtn').textContent = '比较 A/B（后端）';
      } catch (e) { $('compareBtn').disabled = true; $('compareBtn').textContent = '比较不可用：' + (e.code || 'ERR'); }
    } else {
      $('compareBtn').disabled = true; $('compareBtn').textContent = '比较需第二份输入';
    }
  } finally { S.loading = false; }
}

function mount(p, input) {
  S.projection = p;
  const idx = indexProjection(p);
  S.idx = idx;
  if (!S.filters.vehicles.size) idx.routes.forEach(r => S.filters.vehicles.add(r.vehicle_id));
  const id = p.identity || {};
  const root = $('app');
  root.dataset.runId = id.run_id || '';
  root.dataset.scheduleId = id.schedule_id || '';
  root.dataset.projectionId = id.projection_id || '';
  root.dataset.sceneHash = id.scene_hash || '';
  root.dataset.inputHash = id.input_hash || '';
  root.dataset.unitsTime = (p.plan_clock || {}).unit || '';
  root.dataset.scheduleBasis = p.schedule_basis || '';
  root.dataset.spatialMode = S.spatial;
  root.dataset.sourceResultHash = id.source_result_hash || '';
  root.dataset.sourceSnapshotHash = id.source_snapshot_hash || '';
  root.dataset.readonly = 'true';
  root.dataset.dataMode = 'server';
  root.dataset.apiOk = 'true';
  $('modeChip').className = 'badge ok';
  $('modeChip').textContent = '后端投影 ' + String(id.projection_id || '').slice(0, 22);
  $('modeChip').title = '唯一数据源：POST /api/visualization/*（proj.' + (id.projection_id || '') + '）';
  clearFatal();
  renderHeader(); renderControls();
  S.view = { t0: 0, t1: tMax() };
  S.t = 0;
  $('timelineCursor').max = String(tMax() || 1);
  $('timelineCursor').value = '0';
  renderMap(); renderGantt(); renderDetail();
  fitView();
  obsSync();                       // 在途观察面板：默认首车、首个正时长路段
  if (p.status !== 'FEASIBLE' || p.renderable === false) {
    fatal('failed', '该结果没有可展示的方案',
      'status=' + fmt(p.status) + '；renderable=' + String(p.renderable) + '。不画路线，不推断无解。');
  }
  if (p.search_truncated) {
    $('cutoffBadge').hidden = false;
    $('cutoffBadge').textContent = '搜索已截止（' + fmt((((p.search_metadata || {}).engine || {}).search || {}).termination_reason) + '）· 截断返回的可行解不是全局最优证明';
  }
  if (((p.validation || {}).recorded || {}).valid === false) {
    $('invalidBar').hidden = false;
    $('invalidBar').textContent = '源结果独立校验未通过（见右侧）；路线仅供参考，不称可行。';
  }
  if (((p.validation || {}).adapter_consistency || {}).valid === false) {
    $('invalidBar').hidden = false;
    $('invalidBar').textContent = '适配一致性检查未通过：' + (((p.validation || {}).adapter_consistency || {}).violations || []).length + ' 条。';
  }
  if (!((p.plan_clock || {}).unit)) {
    $('unitWarn').hidden = false;
    $('unitWarn').textContent = '单位未识别：投影未给出 plan_clock.unit，时间轴按原 token 显示，不做任何单位换算。';
  }
  $('inTransit').textContent = '接口 state 驱动';
  refreshState();
}

function tMax() {
  const s = (S.projection || {}).summary || {};
  let m = s.completion_t === undefined || s.completion_t === null ? null : s.completion_t;
  for (const r of (S.projection || {}).routes || []) if (r.end_t !== null && r.end_t !== undefined && (m === null || r.end_t > m)) m = r.end_t;
  return m === null ? 1 : m;
}
function nodePos(n) { return n && n.anchor ? { x: n.anchor.col + 0.5, y: n.anchor.row + 0.5 } : null; }

/* v0.1.1：按节点包围盒设 viewBox（+5% 边距），保证任何视口初次打开/复位都完整显示全部节点与路线。 */
function fitView() {
  const p = S.projection, idx = S.idx; if (!p || !idx) return;
  const svg = $('map');
  const grid = (((((p.sources || {}).snapshot || {}).scene_payload || {}).layout || {}).grid) || { columns: 100, rows: 100 };
  let c0 = Infinity, r0 = Infinity, c1 = -Infinity, r1 = -Infinity, n = 0;
  for (const nd of (p.nodes || [])) {
    const xy = nodePos(nd); if (!xy) continue;
    c0 = Math.min(c0, xy.x); c1 = Math.max(c1, xy.x);
    r0 = Math.min(r0, xy.y); r1 = Math.max(r1, xy.y); n++;
  }
  if (!n) { c0 = 0; r0 = 0; c1 = grid.columns; r1 = grid.rows; }
  const padX = Math.max(1.5, (c1 - c0) * 0.05), padY = Math.max(1.5, (r1 - r0) * 0.05);
  const x0 = c0 - padX, y0 = r0 - padY;
  const w = Math.max(1, (c1 - c0) + padX * 2), h = Math.max(1, (r1 - r0) + padY * 2);
  svg.setAttribute('viewBox', x0 + ' ' + y0 + ' ' + w + ' ' + h);
  svg.setAttribute('preserveAspectRatio', 'xMidYMid meet');
  const bg = $('mapBg');
  if (bg) { bg.setAttribute('x', x0); bg.setAttribute('y', y0); bg.setAttribute('width', w); bg.setAttribute('height', h); }
  S.map = { k: 1, tx: 0, ty: 0, autoFit: true };
  $('mapRoot').setAttribute('transform', 'translate(0,0) scale(1)');
  svg.dataset.fitted = '1';
  svg.dataset.nodeBBox = [c0, r0, c1, r1].join(',');
}

/* ---------------- 页头 ---------------- */
function renderHeader() {
  const p = S.projection, id = p.identity || {}, pc = p.plan_clock || {}, u = p.units || {}, s = p.summary || {};
  const search = (p.search_metadata || {}).engine || {};
  const ids = [
    ['run_id', id.run_id], ['schedule_id', id.schedule_id], ['projection_id', id.projection_id],
    ['problem_id', id.problem_id], ['input_hash', id.input_hash], ['scene_hash', id.scene_hash],
    ['source_result_hash', id.source_result_hash], ['source_snapshot_hash', id.source_snapshot_hash]
  ];
  $('identity').replaceChildren(...ids.map(([k, v]) => {
    const d = document.createElement('div'); d.className = 'kv';
    d.innerHTML = '<span class="k">' + esc(k) + '</span><span class="v" data-meta="' + esc(k) + '">' + esc(v === null || v === undefined ? '未知' : v) + '</span>';
    return d;
  }));
  const facts = [
    ['units.time', pc.unit || '未识别'], ['plan_clock.origin', pc.origin || '未知'],
    ['schedule_basis', p.schedule_basis], ['motion_model', p.motion_model],
    ['travel_time_model', p.travel_time_model], ['physical_interpretation', u.physical_interpretation === null || u.physical_interpretation === undefined ? 'null（无物理时间原点）' : String(u.physical_interpretation)],
    ['status', p.status], ['renderable', String(p.renderable)], ['search_truncated', String(p.search_truncated)],
    ['计划/实绩', '计划（plan）· 非实绩']
  ];
  $('facts').replaceChildren(...facts.map(([k, v]) => {
    const d = document.createElement('div'); d.className = 'kv';
    d.innerHTML = '<span class="k">' + esc(k) + '</span><span class="v">' + esc(v === null || v === undefined ? '未知' : v) + '</span>';
    return d;
  }));
  const sm = (p.search_metadata || {});
  const engSearch = (search.search || {});
  $('searchFacts').textContent = 'first_solution=' + (engSearch.first_solution || '未知') +
    ' · local_search=' + (engSearch.local_search || '未知') +
    ' · termination=' + (engSearch.termination_reason || '未知') +
    ' · attempts=' + ((engSearch.attempts || []).length) +
    ' · 车辆数下界已证=' + (engSearch.minimum_vehicle_count_proven ? '是' : '否') +
    ' · 距离最优已证=' + (engSearch.distance_optimality_proven ? '是' : '否') +
    ' · 求解墙钟=' + (sm.api_elapsed_s === null || sm.api_elapsed_s === undefined ? '未知' : sm.api_elapsed_s + ' s') +
    ' · trace_available=' + String(sm.trace_available) + '（不补迭代轨迹）';
  $('summaryLine').textContent = 'used_vehicles=' + fmt(s.used_vehicles) + ' · distance=' + fmt(s.distance) + ' ' + ((p.units || {}).distance || '') +
    ' · total_travel=' + fmt(s.total_travel) + ' · total_wait=' + fmt(s.total_wait) + ' · total_service=' + fmt(s.total_service) +
    ' · completion_t=' + fmt(s.completion_t) + ' · unserved=' + fmt(s.unserved_count);
}

/* ---------------- 地图 ---------------- */
function renderMap() {
  const p = S.projection, idx = S.idx; if (!p) return;
  const layout = ((((p.sources || {}).snapshot || {}).scene_payload || {}).layout) || {};
  const grid = layout.grid || { columns: 100, rows: 100 };
  const svg = $('map');
  if (svg.dataset.fitted !== '1') svg.setAttribute('viewBox', '0 0 ' + grid.columns + ' ' + grid.rows);
  $('mapRoot').setAttribute('transform', 'translate(' + S.map.tx + ',' + S.map.ty + ') scale(' + S.map.k + ')');
  const gl = $('gridLayer'); gl.replaceChildren();
  const step = Math.max(5, Math.round(Math.max(grid.columns, grid.rows) / 22));
  for (let c = 0; c <= grid.columns; c += step) gl.insertAdjacentHTML('beforeend', '<line class="gline" x1="' + c + '" y1="0" x2="' + c + '" y2="' + grid.rows + '"/>');
  for (let r = 0; r <= grid.rows; r += step) gl.insertAdjacentHTML('beforeend', '<line class="gline" x1="0" y1="' + r + '" x2="' + grid.columns + '" y2="' + r + '"/>');
  const routesL = $('routeLayer'); routesL.replaceChildren();
  const nodesL = $('nodeLayer'); nodesL.replaceChildren();
  if (S.filters.routes) {
    for (const r of idx.routes) {
      if (!S.filters.vehicles.has(r.vehicle_id)) continue;
      let vis = '', hit = '';
      for (const lg of r.legs) {
        const a = nodePos(idx.nodes[lg.from_node_id]), b = nodePos(idx.nodes[lg.to_node_id]);
        if (!a || !b) continue;
        const meta = 'data-route="' + esc(r.id) + '" data-vehicle="' + esc(r.vehicle_id) + '" data-leg="' + esc(lg.id) + '" data-leg-index="' + lg.leg_index + '"';
        const geo = 'x1="' + a.x + '" y1="' + a.y + '" x2="' + b.x + '" y2="' + b.y + '"';
        vis += '<line class="route" ' + meta + ' ' + geo + ' stroke="' + r.color + '" fill="none"/>';
        hit += '<line class="hitline" ' + meta + ' ' + geo + '/>';
      }
      routesL.insertAdjacentHTML('beforeend', vis + hit);   // 命中线后画：单条 leg 可点/可悬停且互不遮挡
    }
  }
  if (S.filters.nodes) {
    for (const n of p.nodes || []) {
      const xy = nodePos(n); if (!xy) continue;
      nodesL.insertAdjacentHTML('beforeend', '<circle class="node" data-node="' + esc(n.id) + '" data-visits="' + ((n.visit_ids || []).length) +
        '" cx="' + xy.x + '" cy="' + xy.y + '" r="' + (S.filters.labels ? 0.5 : 0.42) + '"><title>' + esc(n.text || n.id) + '</title></circle>');
    }
  }
  if (S.filters.unserved) {
    for (const u of p.unserved || []) {
      const nid = typeof u === 'string' ? u : (u && (u.node_id || u.id));
      const n = idx.nodes[nid]; const xy = nodePos(n); if (!xy) continue;
      nodesL.insertAdjacentHTML('beforeend', '<circle class="node unserved" data-unserved="' + esc(nid) + '" cx="' + xy.x + '" cy="' + xy.y + '" r="0.95"/>');
    }
  }
  const lbl = $('labelLayer'); lbl.replaceChildren();
  if (S.filters.labels) {
    for (const u of p.unserved || []) {
      const nid = typeof u === 'string' ? u : (u && (u.node_id || u.id));
      const n = idx.nodes[nid]; const xy = nodePos(n); if (!xy) continue;
      lbl.insertAdjacentHTML('beforeend', '<text class="nlabel" data-label-for="' + esc(nid) + '" x="' + (xy.x + 0.7) + '" y="' + (xy.y - 0.5) + '">' + esc(nid) + '</text>');
    }
  }
  svg.dataset.vehicles = String(idx.routes.filter(r => S.filters.vehicles.has(r.vehicle_id)).length);
  svg.dataset.nodes = String((p.nodes || []).length);
}

/* ---------------- 甘特（区间/瞬时都来自后端 events） ---------------- */
function padL() { return 110; }
function tlX(t) {
  const w = $('gantt').clientWidth || 900;
  const span = (S.view.t1 - S.view.t0) || 1;
  return padL() + (t - S.view.t0) / span * (w - padL() - 16);
}
function tlT(x) {
  const w = $('gantt').clientWidth || 900;
  const span = (S.view.t1 - S.view.t0) || 1;
  return S.view.t0 + (x - padL()) / Math.max(1, (w - padL() - 16)) * span;
}
function renderGantt() {
  const p = S.projection, idx = S.idx; if (!p) return;
  const svg = $('gantt'), w = svg.clientWidth || 900, rowH = 22, top = 30;
  const rows = idx.routes.filter(r => S.filters.vehicles.has(r.vehicle_id));
  const h = top + rows.length * rowH + 26;
  svg.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
  svg.style.height = h + 'px';
  let s = '';
  for (let i = 0; i <= 10; i++) {
    const t = S.view.t0 + (S.view.t1 - S.view.t0) * i / 10, x = tlX(t);
    s += '<line class="tgrid" x1="' + x + '" y1="' + (top - 12) + '" x2="' + x + '" y2="' + (top + rows.length * rowH) + '"/>';
    s += '<text class="tlabel" x="' + x + '" y="' + (top - 16) + '">' + fmt(t) + '</text>';
  }
  rows.forEach((r, i) => {
    const y = top + i * rowH;
    s += '<text class="vlabel" data-tl-vehicle="' + esc(r.vehicle_id) + '" x="6" y="' + (y + 15) + '" fill="' + r.color + '">' + esc(r.vehicle_id) + '</text>';
    for (const e of r.intervals) {
      if (e.t_end <= S.view.t0 || e.t_start >= S.view.t1) continue;
      const x1 = tlX(Math.max(e.t_start, S.view.t0)), x2 = tlX(Math.min(e.t_end, S.view.t1));
      if (x2 - x1 < 0.5) continue;
      s += '<rect class="tlseg" data-tl-item="' + esc(e.stop_id || e.id) + '" data-tl-kind="' + esc(e.kind) + '" data-event="' + esc(e.id) +
        '" data-leg="' + esc(e.leg_id || '') + '" data-t0="' + e.t_start + '" data-t1="' + e.t_end + '" data-vehicle="' + esc(r.vehicle_id) + '" x="' + x1 + '" y="' + (y + 5) +
        '" width="' + (x2 - x1) + '" height="' + (rowH - 10) + '"/>';
    }
    for (const e of r.instants) {
      if (e.t_start < S.view.t0 || e.t_start > S.view.t1) continue;
      s += '<rect class="tlinstant' + (e.kind === 'service_start' || e.kind === 'arrival' ? '' : ' zero') + '" data-instant="' + esc(e.id) +
        '" data-instant-kind="' + esc(e.kind) + '" data-t="' + e.t_start + '" data-causal-seq="' + (e.causal_seq === undefined ? 0 : e.causal_seq) +
        '" data-vehicle="' + esc(r.vehicle_id) + '" x="' + (tlX(e.t_start) - 1) + '" y="' + (y + 2) + '" width="2" height="' + (rowH - 4) + '"/>';
    }
  });
  s += '<line class="cursor" id="ganttCursor" data-tl-cursor="1" data-t="' + S.t + '" x1="' + tlX(S.t) + '" y1="' + (top - 10) + '" x2="' + tlX(S.t) + '" y2="' + (top + rows.length * rowH) + '"/>';
  $('ganttBody').innerHTML = s;
  svg.dataset.rows = String(rows.length);
  $('ganttZoom').textContent = '时间窗 [' + fmt(S.view.t0) + ', ' + fmt(S.view.t1) + ') · ' + ((p.plan_clock || {}).unit || '单位未知');
}

/* ---------------- 游标：生产模式只信后端 state ---------------- */
async function refreshState() {
  if (!S.projection) return;
  const t = S.t, seq = ++S.stateSeq;
  try {
    const st = await Api.state(t, S.spatial);
    if (seq !== S.stateSeq) return;
    S.lastState = st; S.stateError = null;
    const idx = S.idx;
    let marks = '', legs = '';
    const markerTag = (pt, r, route) =>   // 移动车辆 marker 必须带 vehicle/leg/phase/stop 映射
      '<circle class="mcur" data-cursor-vehicle="' + esc(r.vehicle_id) + '" data-cursor-leg="' + esc(r.leg_id || '') +
      '" data-cursor-phase="' + esc(r.phase || '') + '" data-cursor-stop="' + esc(r.stop_id || '') +
      '" data-cursor-node="' + esc(r.node_id || '') + '" data-cursor-source="' + esc(r.position_source || '') +
      '" cx="' + pt.x + '" cy="' + pt.y + '" r="0.7" fill="' + route.color + '"/>';
    for (const r of st.resources || []) {
      const route = idx.routes.find(x => x.vehicle_id === r.vehicle_id);
      if (!route || !S.filters.vehicles.has(r.vehicle_id)) continue;
      if (r.phase === 'TRAVEL' && r.leg_id) {
        const lg = idx.legs[r.leg_id];
        const a = lg && nodePos(idx.nodes[lg.from_node_id]), b = lg && nodePos(idx.nodes[lg.to_node_id]);
        if (a && b) legs += '<line class="activeleg" data-active-leg="' + esc(r.leg_id) + '" x1="' + a.x + '" y1="' + a.y + '" x2="' + b.x + '" y2="' + b.y + '" stroke="' + route.color + '"/>';
        // 途中位置只在 illustrative_linear 显示，且必须经 sources.display_mapping 显式变换
        if (S.spatial === 'illustrative_linear' && r.position) {
          const pt = abstractToMap(r.position);
          if (pt) marks += markerTag(pt, r, route);
        }
      } else if (r.stop_id && idx.stops[r.stop_id]) {
        // 停靠态：stop_id → node_id → 该节点格心（state.position 是原 Solomon 抽象坐标，不可直接当画布坐标）
        const st0 = idx.stops[r.stop_id], nd = idx.nodes[st0.node_id], pt = nodePos(nd);
        if (pt) marks += markerTag(pt, r, route);
      } else if (r.position) {
        const pt = abstractToMap(r.position);
        if (pt) marks += markerTag(pt, r, route);
      }
      if (S.selection.kind === 'route' && S.selection.id === r.vehicle_id) {
        $('inTransit').textContent = '在途/停靠：' + r.phase + (r.stop_id && idx.stops[r.stop_id] ? ' · ' + idx.stops[r.stop_id].node_id : '') +
          '（' + (r.position_source || 'source 未知') + '）';
      }
    }
    $('mapCursor').innerHTML = marks + legs;
    $('transitLabel').textContent = 't=' + fmt(st.t_draw === undefined ? t : st.t_draw) + ' · ' +
      (st.resources || []).filter(r => r.phase === 'TRAVEL').length + ' 车在途';
    $('cursorTime').textContent = fmt(st.t_requested === undefined ? t : st.t_requested) + ' ' + ((S.projection.plan_clock || {}).unit || '');
    $('app').dataset.stateSource = 'server';
    if (window.PlanViewer) window.PlanViewer.ready = true;   // state 成功后才算就绪
    const c = $('ganttCursor'); if (c) { c.setAttribute('x1', tlX(S.t)); c.setAttribute('x2', tlX(S.t)); c.setAttribute('data-t', S.t); }
    $('timelineCursor').value = String(S.t);
    if (Obs.legs.length) {                                   // 观察面板：进度反映同一真实计划时刻
      if (!Obs.playing) { Obs.progress = obsProgressAt(S.t); $('transitSeek').value = String(Obs.progress); }
      obsSyncInfo();
    }
  } catch (e) {
    if (seq !== S.stateSeq) return;
    S.stateError = e;
    if (window.PlanViewer) window.PlanViewer.ready = false;
    S.playing = false; playGeneration++;
    if (Obs.playing) stopObs('接口 state 失败，已停止逐段观察');   // 失败停播（含观察）
    $('playBtn').textContent = '▶';
    $('transitLabel').textContent = 't=' + fmt(t) + ' · 接口 state 失败：' + (e.code || e.status || 'ERR') + ' ' + e.message + '（不本地推算）';
    $('app').dataset.stateSource = 'server_error';
    $('mapCursor').innerHTML = '';
  }
}
function setT(t) { S.t = Math.max(0, Math.min(tMax(), Number(t) || 0)); $('timelineCursor').value = String(S.t); refreshState(); }
function updateCursor() { /* 兼容旧调用：一律由后端 state 驱动 */ refreshState(); }

/* ---------------- 详情 ---------------- */
function renderDetail() {
  const p = S.projection, idx = S.idx; if (!p) return;
  const host = $('detail'); host.replaceChildren();
  const sel = S.selection;
  const add = (k, v) => { const d = document.createElement('div'); d.className = 'kv'; d.innerHTML = '<span class="k">' + esc(k) + '</span><span class="v">' + esc(v === null || v === undefined ? '未知' : v) + '</span>'; host.append(d); };
  if (sel.kind === 'none') { host.append(html('<p class="hint">点击地图节点/路线或甘特段查看详情；程序查询见 VizQuery。阶段/位置以 POST /api/visualization/state 为准。</p>')); }
  else if (sel.kind === 'node') {
    const n = idx.nodes[sel.id]; if (!n) return;
    add('节点', n.id); add('文本', n.text); add('坐标', n.coordinates ? '(' + n.coordinates.x + ', ' + n.coordinates.y + ')' : '未知');
    add('格锚点', n.anchor ? '(' + n.anchor.col + ',' + n.anchor.row + ')' : '未知');
    add('需求', fmt(n.demand)); add('时间窗', Array.isArray(n.window) ? '[' + fmt(n.window[0]) + ', ' + fmt(n.window[1]) + ']' : fmt(n.window));
    add('服务时长', fmt(n.service)); add('访问次数', (n.visit_ids || []).length);
    for (const sid of n.visit_ids || []) { const st = idx.stops[sid]; if (st) add('访问 ' + sid.slice(0, 22), '第 ' + st.visit_index + ' 站 · ' + st.vehicle_id); }
  } else if (sel.kind === 'route') {
    const r = idx.routes.find(x => x.vehicle_id === sel.id); if (!r) return;
    add('车辆', r.vehicle_id); add('路线', r.id); add('停靠数', r.stops.length); add('行驶段', r.legs.length);
    add('初始载荷', fmt(r.route.initial_load)); add('距离', fmt(r.route.distance)); add('起', fmt(r.route.start_t)); add('止', fmt(r.route.end_t));
    host.append(html('<p class="hint">按车着色：<b style="color:' + r.color + '">' + esc(r.vehicle_id) + '</b>；拖动节点/车辆不会修改投影。</p>'));
  } else if (sel.kind === 'stop') {
    const s = idx.stops[sel.id]; if (!s) return;
    add('停靠', s.id); add('车辆', s.vehicle_id); add('访问序', s.visit_index); add('节点', s.node_id);
    add('到达', fmt(s.arrival)); add('服务开始', fmt(s.service_start)); add('离开', fmt(s.departure)); add('等待', fmt(s.wait));
    add('服务前载荷', fmt(s.load_before)); add('服务后载荷', fmt(s.load_after));
    add('服务中载荷', s.load_inside_service === undefined || s.load_inside_service === null ? '未知（未建模）' : fmt(s.load_inside_service));
    add('travel_from_prev', fmt(s.travel_from_prev) + (s.travel_from_prev_reason ? '（' + s.travel_from_prev_reason + '）' : ''));
    add('时间窗', Array.isArray(s.window) ? '[' + fmt(s.window[0]) + ', ' + fmt(s.window[1]) + ']' : fmt(s.window));
    const first = s.visit_index === 0;
    add('同节点多次访问', first ? '路线首站' : (idx.startNodes.has(s.node_id) ? '与某路线首站同节点（多次访问）' : '否'));
  } else if (sel.kind === 'leg') {
    const l = idx.legs[sel.id]; if (!l) return;
    add('路段', l.id); add('起点 stop', l.from_stop_id); add('终点 stop', l.to_stop_id);
    add('区间', '[' + fmt(l.t_start) + ', ' + fmt(l.t_end) + ')'); add('时长', fmt(l.duration)); add('距离', fmt(l.distance)); add('载荷', fmt(l.load));
  } else if (sel.kind === 'instant') {
    const e = (p.events || []).find(x => x.id === sel.id) || (p.events || []).find(x => x.event_id === sel.id);
    if (e) {
      add('事件', e.id); add('类型', e.kind); add('temporal_kind', e.temporal_kind); add('时刻', fmt(e.t_start)); add('因果序', e.causal_seq); add('节点', e.node_id);
    } else add('事件', sel.id);
  }
  $('validation').replaceChildren();
  const v = p.validation || {};
  const rec = v.recorded || {};
  add2($('validation'), '源独立校验', rec.valid === true ? '通过' : (rec.valid === false ? '未通过' : '未提供'));
  add2($('validation'), '方法', rec.method || '未知');
  add2($('validation'), '适配一致性', (v.adapter_consistency || {}).valid === true ? '通过' : ((v.adapter_consistency || {}).valid === false ? '未通过' : '未知'));
  (rec.violations || []).forEach((x, i) => add2($('validation'), '源违规 ' + (i + 1), x.message || JSON.stringify(x)));
  $('warnings').replaceChildren();
  add2($('warnings'), 'data_kind', p.data_kind || '未知');
  add2($('warnings'), '来源 scope', v.scope || '未知');
  add2($('warnings'), '投影版本', p.version || '未知');
}
function add2(host, k, v) { const d = document.createElement('div'); d.className = 'kv'; d.innerHTML = '<span class="k">' + esc(k) + '</span><span class="v">' + esc(v) + '</span>'; host.append(d); }
function html(s) { const t = document.createElement('template'); t.innerHTML = s.trim(); return t.content.firstChild; }

/* ---------------- 控件 ---------------- */
function renderControls() {
  const p = S.projection, idx = S.idx;
  const list = $('vehicleList'); list.replaceChildren();
  const all = document.createElement('button'); all.textContent = '全选/全不选';
  all.onclick = () => {
    const on = S.filters.vehicles.size === idx.routes.length;
    S.filters.vehicles = new Set(on ? [] : idx.routes.map(r => r.vehicle_id));
    renderMap(); renderGantt(); renderControls(); refreshState();
  };
  list.append(all);
  for (const r of idx.routes) {
    const b = document.createElement('button');
    b.className = 'vchip' + (S.filters.vehicles.has(r.vehicle_id) ? ' on' : '');
    b.style.borderColor = r.color; b.style.color = r.color;
    b.textContent = r.vehicle_id + ' · ' + r.stops.length + '站';
    b.dataset.filterVehicle = r.vehicle_id;
    b.onclick = () => {
      if (S.filters.vehicles.has(r.vehicle_id)) S.filters.vehicles.delete(r.vehicle_id); else S.filters.vehicles.add(r.vehicle_id);
      S.selection = { kind: 'route', id: r.vehicle_id };
      renderMap(); renderGantt(); renderControls(); renderDetail(); refreshState();
    };
    list.append(b);
  }
  $('layerRoutes').checked = S.filters.routes; $('layerNodes').checked = S.filters.nodes;
  $('layerUnserved').checked = S.filters.unserved; $('layerLabels').checked = S.filters.labels;
  $('spatialMode').value = S.spatial;
  $('spatialHint').textContent = S.spatial === 'discrete'
    ? '离散状态（默认）：TRAVEL 时后端 position=null，只按 leg_id 高亮在途路段，不假定车辆仍在上一站。'
    : '示意移动（非真实轨迹）：位置为后端按两端点线性插值，非实测路径/非道路/未验证无碰撞，也不代表实测速度。';
}

/* ---------------- 播放 ---------------- */
// stateSeq guards response freshness; playGeneration guards the play/pause lifecycle.
let rafId = null, lastTs = 0, playGeneration = 0;
async function tick(ts, generation) {
  if (!S.playing || generation !== playGeneration || !S.projection) return;
  if (!lastTs) lastTs = ts;
  const dt = Math.min(0.5, Math.max(0, (ts - lastTs) / 1000)); lastTs = ts;
  const span = tMax();
  S.t = Math.min(span, S.t + dt * S.speed * (span / 120));
  if (S.t >= span) { S.t = span; S.playing = false; $('playBtn').textContent = '▶'; }
  $('timelineCursor').value = String(S.t);
  // Backpressure: one playback state request at a time. Otherwise every RAF
  // invalidates the previous response and the server-driven view never advances.
  await refreshState();
  if (S.playing && generation === playGeneration) rafId = requestAnimationFrame(next => tick(next, generation));
}
function stopPlayback() {
  if (!S.playing) { if (rafId) { cancelAnimationFrame(rafId); rafId = null; } return; }
  S.playing = false; playGeneration++;
  if (rafId) { cancelAnimationFrame(rafId); rafId = null; }
  $('playBtn').textContent = '▶';
}
function togglePlay() {
  const generation = ++playGeneration;
  S.playing = !S.playing; $('playBtn').textContent = S.playing ? '⏸' : '▶';
  if (S.playing) { stopObs(''); lastTs = 0; rafId = requestAnimationFrame(ts => tick(ts, generation)); }   // 与逐段观察互斥
  else if (rafId) cancelAnimationFrame(rafId);
}

/* ---------------- 在途观察（逐段，统一游标=真实计划时刻） ----------------
   与普通回放互斥：只有一个循环在跑，全部经 refreshState 背压（一次一个 state）。 */
const Obs = { vehicle: null, legs: [], index: -1, playing: false, progress: 0, skipDwell: true, note: '', gen: 0, timer: null };
const OBS_SECONDS_AT_1X = 5;      // 一段至少观察约 5 秒（1 倍；倍速只改观看速度）

function obsLegs(vehicle) {       // 只取正时长路段，按时序；0 时长段排除（不分母为 0）
  const r = S.idx && S.idx.routes.find(x => x.vehicle_id === vehicle);
  if (!r) return [];
  return r.legs.filter(lg => Number(lg.duration) > 0).slice().sort((a, b) => a.t0 - b.t0);
}
function obsLeg() { return Obs.legs[Obs.index] || null; }
function obsSync() {
  const sel = $('transitVehicle'), legSel = $('transitLeg');
  if (!sel || !S.projection || !S.idx) return;
  if (!sel.options.length) {
    S.idx.routes.forEach(r => sel.add(new Option(r.vehicle_id, r.vehicle_id)));
    sel.value = Obs.vehicle || ((S.idx.routes[0] || {}).vehicle_id || '');
  }
  Obs.vehicle = sel.value || Obs.vehicle;
  Obs.legs = obsLegs(Obs.vehicle);
  const keep = obsLeg() ? obsLeg().id : ((Obs.legs[0] || {}).id || '');
  legSel.replaceChildren(...Obs.legs.map(lg => new Option('#' + lg.leg_index + ' ' + lg.from_node_id + '→' + lg.to_node_id +
    ' [' + fmt(lg.t_start) + ',' + fmt(lg.t_end) + ') 时长' + fmt(lg.duration), lg.id)));
  legSel.value = keep;
  Obs.index = Math.max(0, Obs.legs.findIndex(lg => lg.id === legSel.value));
  legSel.disabled = !Obs.legs.length;
  $('transitPlay').disabled = !Obs.legs.length;
  obsSyncInfo();
}
function obsSyncInfo() {
  const info = $('transitInfo'), lg = obsLeg(); if (!info) return;
  if (!lg) { info.textContent = '该车没有正时长路段（0 时长段已排除，不参与逐段观察）。'; return; }
  const res = ((S.lastState || {}).resources || []).find(x => x.vehicle_id === Obs.vehicle) || {};
  info.textContent = '路段 ' + String(lg.id).slice(0, 20) + ' · 原始 [' + fmt(lg.t_start) + ', ' + fmt(lg.t_end) + ') · 时长 ' + fmt(lg.duration) +
    ' · 当前计划时刻 ' + fmt(S.t) + ' · 阶段 ' + (res.phase || '未知（以后端 state 为准）') +
    ' · 进度 ' + Obs.progress + '/1000' + (Obs.playing ? ' · 观察中' : '') + (Obs.note ? ' · ' + Obs.note : '');
}
function obsTime(progress) {
  const lg = obsLeg(); if (!lg) return S.t;
  return lg.t_start + (lg.t_end - lg.t_start) * Math.max(0, Math.min(1000, progress)) / 1000;
}
function obsProgressAt(t) {
  const lg = obsLeg(); if (!lg || lg.t_end <= lg.t_start) return 0;
  return Math.max(0, Math.min(1000, Math.round((t - lg.t_start) / (lg.t_end - lg.t_start) * 1000)));
}
function obsZoom(leg) {
  if (!leg) return;
  const pad = Math.max(2, (leg.t_end - leg.t_start) * 0.25);
  S.view = { t0: Math.max(0, leg.t_start - pad), t1: Math.min(tMax(), leg.t_end + pad) };
  renderGantt();
}
function stopObs(note) {
  Obs.playing = false; Obs.gen++;
  if (Obs.timer) { clearTimeout(Obs.timer); Obs.timer = null; }
  const b = $('transitPlay'); if (b) b.textContent = '逐段观察';
  if (note) Obs.note = note;
  obsSyncInfo();
}
function obsSelect(legId) {
  const i = Obs.legs.findIndex(lg => lg.id === legId);
  if (i >= 0) Obs.index = i;
  const lg = obsLeg(); if (!lg) return;
  stopPlayback(); stopObs('');          // 选段暂停，且不与普通回放并发
  $('transitLeg').value = lg.id;
  obsZoom(lg);                          // 缩放甘特时间窗到该段
  Obs.progress = 0; $('transitSeek').value = '0';
  setT(lg.t_start);                          // 统一游标跳到该段起点（真实计划时刻）
}
function obsPlayLoop(leg, fromProgress) {
  const generation = ++Obs.gen;
  const p0 = Math.max(0, Math.min(1000, Number(fromProgress) || 0));
  Obs.playing = true; Obs.timer = null; Obs.progress = p0;
  $('transitPlay').textContent = '暂停观察';
  obsSyncInfo();
  obsTick(generation, leg, performance.now(), p0);
}
async function obsTick(generation, leg, t0ms, p0) {
  if (!Obs.playing || generation !== Obs.gen) return;
  const dur = Math.max(1e-9, leg.t_end - leg.t_start);
  const wallMs = Math.max(200, OBS_SECONDS_AT_1X * 1000 / (S.speed || 1));
  const start = Math.max(0, Math.min(1000, Number(p0) || 0)) / 1000;
  const p = Math.min(1, start + (1 - start) * Math.min(1, (performance.now() - t0ms) / wallMs));
  Obs.progress = Math.round(p * 1000);
  $('transitSeek').value = String(Obs.progress);
  S.t = leg.t_start + dur * p;
  $('timelineCursor').value = String(S.t);
  await refreshState();                 // 沿用背压/超时：一次只发一个 state
  if (!Obs.playing || generation !== Obs.gen) return;
  if (p >= 1) {
    const next = Obs.legs[Obs.index + 1];
    if (!next) { stopObs('已到末段，停止'); return; }
    Obs.note = '跳过停靠，仅改变观看速度；原计划时间不变';
    Obs.index += 1;
    $('transitLeg').value = next.id;
    obsZoom(next);
    obsPlayLoop(next, 0);
    return;
  }
  obsSyncInfo();
  Obs.timer = setTimeout(() => obsTick(generation, leg, t0ms, p0), 16);
}
function toggleObs() {
  if (Obs.playing) { stopObs(''); return; }
  if (!Obs.legs.length) return;
  stopPlayback();                       // 互斥：先停普通回放
  const lg = obsLeg();
  let p0 = Math.max(0, Math.min(1000, Obs.progress || 0));
  if (p0 >= 1000) {                     // 本段已看完：从该段起点重播（文案明确）
    p0 = 0;
    Obs.note = '本段已到 100%，从该段起点重播（跳过停靠，仅改变观看速度；原计划时间不变）';
  } else if (p0 > 0) {
    Obs.note = '从当前进度 ' + p0 + '/1000 继续（跳过停靠，仅改变观看速度；原计划时间不变）';
  } else {
    Obs.note = '';
  }
  obsPlayLoop(lg, p0);
}

/* ---------------- 比较（后端 compare） ---------------- */
async function doCompare() {
  if (!S.projection || !S.api.projectionId) return;
  if (!S.api.compareId) { alert('未载入第二份投影（PlanViewer.boot 的 compare 输入）。'); return; }
  const box = $('compareBox'); box.hidden = false;
  box.querySelector('.cmpHead').textContent = '方案比较（后端 compare）';
  box.querySelector('.cmpBody').innerHTML = '<p class="hint">正在请求 POST /api/visualization/compare …</p>';
  try {
    const left = S.api.projectionId, right = S.api.compareId;
    const alg = await Api.compare(left, right, 'algorithm');
    let r = alg;
    if (alg.comparable === false) r = await Api.compare(left, right, 'scenario');
    S.compareResult = r;
    box.dataset.comparisonKind = r.comparison_kind || '';
    box.dataset.overlayAllowed = String(r.overlay_allowed);
    const kv = (k, v) => '<div class="kv"><span class="k">' + esc(k) + '</span><span class="v">' + esc(v === null || v === undefined ? '未知' : (typeof v === 'object' ? JSON.stringify(v) : v)) + '</span></div>';
    let htmlStr = '';
    htmlStr += kv('comparison_kind', r.comparison_kind);
    htmlStr += kv('comparable', String(r.comparable));
    htmlStr += kv('reasons', (r.reasons || []).join('；') || '—');
    htmlStr += kv('overlay_allowed', String(r.overlay_allowed));
    htmlStr += kv('overlay_reasons', (r.overlay_reasons || []).join('；') || '—');
    htmlStr += kv('input_differences', (r.input_differences || []).length ? JSON.stringify(r.input_differences) : '—');
    htmlStr += kv('conditions', (r.conditions || []).length ? JSON.stringify(r.conditions) : '—');
    htmlStr += kv('deltas', r.deltas ? JSON.stringify(r.deltas) : '—');
    htmlStr += '<p class="hint">' + (r.comparison_kind === 'algorithm'
      ? '同 input：算法改进比较（仍须单位/约束/时序模型/预算/seed/scale 一致）；不把差值写成优化率。'
      : 'scenario 比较：只列输入差异与描述性指标；' + (r.overlay_allowed ? '' : '默认不叠图。')) + '</p>';
    box.querySelector('.cmpBody').innerHTML = htmlStr;
  } catch (e) {
    box.querySelector('.cmpBody').innerHTML = '<p class="hint">compare 失败：[' + esc(e.code || e.status || 'ERR') + '] ' + esc(e.message) + '</p>';
  }
}

/* ---------------- 只读查询（全部 Promise；生产模式全部走后端） ---------------- */
window.PlanViewer = {
  boot: input => boot(input),
  projection: () => clone(S.projection),
  compareWith: () => doCompare(),
  ready: false
};
window.VizQuery = {
  mode() { return clone({ data_mode: ($('app').dataset.dataMode || (S.projection ? 'server' : 'none')), projection_id: S.api.projectionId, compare_projection_id: S.api.compareId, api_error: S.api.error ? (S.api.error.code || '') + ' ' + S.api.error.message : null, state_source: $('app').dataset.stateSource || (S.projection ? 'server_pending' : 'none'), fatal: S.fatal }); },
  meta() {
    const p = S.projection; if (!p) return null;
    const s = p.summary || {};
    return clone({
      projection_version: p.version, projection_id: (p.identity || {}).projection_id, schedule_id: (p.identity || {}).schedule_id,
      run_id: (p.identity || {}).run_id, problem_id: (p.identity || {}).problem_id,
      input_hash: (p.identity || {}).input_hash, scene_hash: (p.identity || {}).scene_hash,
      source_result_hash: (p.identity || {}).source_result_hash, units_time: (p.plan_clock || {}).unit,
      units_distance: (p.units || {}).distance, physical_interpretation: (p.units || {}).physical_interpretation,
      schedule_basis: p.schedule_basis, motion_model: p.motion_model, travel_time_model: p.travel_time_model,
      spatial_mode: S.spatial, time_origin: (p.plan_clock || {}).origin, status: p.status,
      renderable: p.renderable, truncated: p.search_truncated, t_max: tMax(),
      vehicles: (p.routes || []).length, customers: (p.tasks || []).length, legs: (p.legs || []).length,
      stops: (p.stops || []).length, unserved: s.unserved_count, summary: s, validation: p.validation
    });
  },
  async at(t) { return clone(await Api.state(Number(t), S.spatial)); },
  async inspect(kind, id) { return clone(await Api.inspect(kind, id)); },
  async events(q) { return clone(await Api.events(q || {})); },
  async compare(leftId, rightId, kind) { return clone(await Api.compare(leftId, rightId, kind)); },
  selection() { return clone(S.selection); },
  /* 在途观察只读快照（返回副本）；固定字段便于根侧可编程检查 */
  observation() {
    const lg = obsLeg();
    const res = ((S.lastState || {}).resources || []).find(x => x.vehicle_id === Obs.vehicle) || {};
    return clone({
      vehicle_id: Obs.vehicle || null, leg_id: lg ? lg.id : null,
      leg_index: Obs.index, leg_count: Obs.legs.length,
      start: lg ? lg.t_start : null, end: lg ? lg.t_end : null, duration: lg ? lg.duration : null,
      current_t: S.t, progress: Obs.progress, playing: !!Obs.playing,
      skip_dwell: Obs.skipDwell, phase: res.phase || null,
      position_source: res.position_source || null,
      seconds_per_leg_at_1x: OBS_SECONDS_AT_1X, note: Obs.note || '',
      skip_dwell_note: '跳过停靠，仅改变观看速度；原计划时间不变'
    });
  },
  on(evt, fn) { addEventListener('viz:' + evt, e => fn(clone(e.detail))); }
};

/* ---------------- 交互（只读） ---------------- */
function bind() {
  $('playBtn').onclick = togglePlay;
  $('speed').onchange = e => { S.speed = Number(e.target.value) || 1; };
  $('timelineCursor').oninput = e => setT(e.target.value);
  $('spatialMode').onchange = e => { S.spatial = e.target.value; renderControls(); refreshState(); };
  /* 在途观察面板（固定 DOM 接口：transitVehicle/transitLeg/transitPrev/transitNext/transitSeek/transitPlay/transitInfo） */
  $('transitVehicle').onchange = () => {
    Obs.vehicle = $('transitVehicle').value; Obs.index = -1;
    stopPlayback(); stopObs(''); obsSync();
    obsSelect(((Obs.legs[0] || {}).id) || '');
  };
  $('transitLeg').onchange = () => obsSelect($('transitLeg').value);
  $('transitPrev').onclick = () => { if (!Obs.legs.length) return; obsSelect(Obs.legs[(Obs.index - 1 + Obs.legs.length) % Obs.legs.length].id); };
  $('transitNext').onclick = () => { if (!Obs.legs.length) return; obsSelect(Obs.legs[(Obs.index + 1) % Obs.legs.length].id); };
  $('transitSeek').oninput = e => {
    const v = Math.max(0, Math.min(1000, Number(e.target.value) || 0));
    Obs.progress = v; stopObs(''); stopPlayback();
    setT(obsTime(v));                    // 进度 → 同一真实计划时刻
    obsSyncInfo();
  };
  $('transitPlay').onclick = toggleObs;
  $('layerRoutes').onchange = e => { S.filters.routes = e.target.checked; renderMap(); };
  $('layerNodes').onchange = e => { S.filters.nodes = e.target.checked; renderMap(); };
  $('layerUnserved').onchange = e => { S.filters.unserved = e.target.checked; renderMap(); };
  $('layerLabels').onchange = e => { S.filters.labels = e.target.checked; renderMap(); };
  $('compareBtn').onclick = doCompare;
  $('zoomIn').onclick = () => { S.map.autoFit = false; S.map.k = Math.min(12, S.map.k * 1.25); drawMapTransform(); };
  $('zoomOut').onclick = () => { S.map.autoFit = false; S.map.k = Math.max(0.4, S.map.k / 1.25); drawMapTransform(); };
  $('fitBtn').onclick = () => fitView();
  function drawMapTransform() { $('mapRoot').setAttribute('transform', 'translate(' + S.map.tx + ',' + S.map.ty + ') scale(' + S.map.k + ')'); }
  const map = $('map');
  /* 客户端像素 → SVG 用户坐标（viewBox 空间）。viewBox 与元素尺寸不同，必须经 CTM 逆变换，
     否则缩放/平移的鼠标锚点会漂移。 */
  function clientToWorld(e) {
    if (!map.getScreenCTM || !map.createSVGPoint) return null;
    const pt = map.createSVGPoint();
    pt.x = e.clientX; pt.y = e.clientY;
    const m = map.getScreenCTM();
    if (!m) return null;
    const w = pt.matrixTransform(m.inverse());
    return { x: w.x, y: w.y };
  }
  function zoomAtWorld(w, f) {
    const k2 = Math.min(12, Math.max(0.4, S.map.k * f)), s = k2 / S.map.k;
    S.map.tx = w.x - (w.x - S.map.tx) * s;
    S.map.ty = w.y - (w.y - S.map.ty) * s;
    S.map.k = k2;
    drawMapTransform();
  }
  function zoomCenter(f) {   // 按钮缩放：以当前 viewBox 中心为锚点
    const vb = map.viewBox.baseVal;
    zoomAtWorld({ x: vb.x + vb.width / 2, y: vb.y + vb.height / 2 }, f);
  }
  $('zoomIn').onclick = () => { S.map.autoFit = false; zoomCenter(1.25); };
  $('zoomOut').onclick = () => { S.map.autoFit = false; zoomCenter(1 / 1.25); };
  $('fitBtn').onclick = () => fitView();
  function drawMapTransform() { $('mapRoot').setAttribute('transform', 'translate(' + S.map.tx + ',' + S.map.ty + ') scale(' + S.map.k + ')'); }
  map.addEventListener('wheel', e => {
    e.preventDefault();
    const w = clientToWorld(e); if (!w) return;
    S.map.autoFit = false;
    zoomAtWorld(w, e.deltaY < 0 ? 1.15 : 1 / 1.15);
  }, { passive: false });
  /* 平移：仅中键（button=1），且可从节点/路线/命中线上开始；左键拖空白不平移。
     阻止中键自动滚屏（mousedown + auxclick），并在 up/cancel/lostpointercapture 释放。 */
  let pan = null;
  const endPan = () => { pan = null; delete map.dataset.panning; };
  map.addEventListener('mousedown', e => { if (e.button === 1) e.preventDefault(); });
  map.addEventListener('auxclick', e => { if (e.button === 1) e.preventDefault(); });
  map.addEventListener('pointerdown', e => {
    if (e.button !== 1) return;
    e.preventDefault();
    const w = clientToWorld(e); if (!w) return;
    S.map.autoFit = false;
    pan = { world: w, tx: S.map.tx, ty: S.map.ty, pointerId: e.pointerId };
    map.dataset.panning = '1';
    try { map.setPointerCapture(e.pointerId); } catch (_) { /* 不支持捕获也不影响平移 */ }
  });
  map.addEventListener('pointermove', e => {
    if (pan && e.pointerId === pan.pointerId) {
      const w = clientToWorld(e); if (!w) return;
      S.map.tx = pan.tx + (w.x - pan.world.x);
      S.map.ty = pan.ty + (w.y - pan.world.y);
      drawMapTransform();
    }
    scheduleHover(e);
  });
  map.addEventListener('pointerup', e => { if (pan && e.pointerId === pan.pointerId) endPan(); });
  map.addEventListener('pointercancel', endPan);
  map.addEventListener('lostpointercapture', endPan);
  map.addEventListener('pointerleave', () => hideTip());
  map.addEventListener('click', e => {
    if (e.button !== 0) return;                 // 中键不选择
    const t = e.target; if (!t.dataset) return;
    if (t.dataset.node || t.dataset.unserved) select('node', t.dataset.node || t.dataset.unserved);
    else if (t.dataset.cursorVehicle) select('route', t.dataset.cursorVehicle);   // 点击运行中的车辆 marker = 选该车
    else if (t.dataset.leg) select('leg', t.dataset.leg);      // 单条 leg 可选，不是只能选整 route
    else if (t.dataset.route) select('route', (S.idx.routes.find(r => r.id === t.dataset.route) || {}).vehicle_id || t.dataset.route);
  });

  /* 悬停提示：只读投影原值的数据映射；不造第二套 phase，不发任何请求。 */
  let tipTarget = null, tipTimer = null, tipAt = { x: 0, y: 0 };
  function kvRow(k, v) { return '<div class="kv"><span class="k">' + esc(k) + '</span><span class="v">' + esc(v === null || v === undefined || v === '' ? '—' : v) + '</span></div>'; }
  function refsOf(o) {
    const rs = (o && o.source_refs) || [];
    return rs.length ? rs.map(r => (r.document || '') + (r.pointer || '')).join(' · ') : '—';
  }
  function tipLines(el) {
    const p = S.projection, idx = S.idx, d = el.dataset || {};
    if (d.node || d.unserved) {
      const n = idx.nodes[d.node || d.unserved]; if (!n) return null;
      return { title: '节点 ' + n.id, body: kvRow('text', n.text) +
        kvRow('坐标', n.coordinates ? n.coordinates.x + ', ' + n.coordinates.y : null) +
        kvRow('锚点', n.anchor ? n.anchor.col + ',' + n.anchor.row : null) + kvRow('需求', n.demand) +
        kvRow('时间窗', Array.isArray(n.window) ? n.window[0] + ' – ' + n.window[1] : n.window) +
        kvRow('服务时长', n.service) + kvRow('访问次数', (n.visit_ids || []).length) + kvRow('source_refs', refsOf(n)) };
    }
    if (d.cursorVehicle) {   // 移动车辆 marker：带 vehicle/leg/phase/stop 映射
      const res = ((S.lastState || {}).resources || []).find(x => x.vehicle_id === d.cursorVehicle) || {};
      const lg = d.cursorLeg ? idx.legs[d.cursorLeg] : null;
      return { title: '车辆 ' + d.cursorVehicle + '（t=' + fmt(S.t) + '）', body: kvRow('phase', res.phase || d.cursorPhase) +
        kvRow('position_source', res.position_source || d.cursorSource) +
        kvRow('stop/node', d.cursorStop ? ((idx.stops[d.cursorStop] || {}).node_id || d.cursorStop) : (d.cursorNode || null)) +
        kvRow('当前 leg', d.cursorLeg || '无（停靠或未在途）') +
        (lg ? kvRow('leg 区间', '[' + fmt(lg.t_start) + ', ' + fmt(lg.t_end) + ')') + kvRow('leg 时长', fmt(lg.duration)) +
              kvRow('leg source_refs', refsOf(lg)) : '') + kvRow('资源', d.cursorVehicle) };
    }
    if (d.leg) {
      const lg = idx.legs[d.leg]; if (!lg) return null;
      return { title: '行驶段 ' + lg.id, body: kvRow('车辆', d.vehicle) +
        kvRow('起 → 终', lg.from_node_id + ' → ' + lg.to_node_id) +
        kvRow('区间', '[' + fmt(lg.t_start) + ', ' + fmt(lg.t_end) + ')') + kvRow('时长', fmt(lg.duration)) +
        kvRow('距离', fmt(lg.distance)) + kvRow('到达后载荷', fmt(lg.load)) +
        kvRow('路线', d.route) + kvRow('source_refs', refsOf(lg)) };
    }
    if (d.route) {
      const r = idx.routes.find(x => x.id === d.route); if (!r) return null;
      return { title: '路线 ' + r.id, body: kvRow('车辆', r.vehicle_id) + kvRow('停靠/路段', r.stops.length + ' / ' + r.legs.length) +
        kvRow('初始载荷', fmt(r.route.initial_load)) + kvRow('距离', fmt(r.route.distance)) +
        kvRow('起止', fmt(r.route.start_t) + ' – ' + fmt(r.route.end_t)) + kvRow('source_refs', refsOf(r.route)) };
    }
    return null;
  }
  function showTip() {
    const tip = $('mapTip');
    const info = tipTarget && tipTarget.dataset ? tipLines(tipTarget) : null;
    if (!info) { tip.hidden = true; return; }
    tip.innerHTML = '<b>' + esc(info.title) + '</b>' + info.body;
    tip.hidden = false;
    positionTip();
  }
  function positionTip() {
    const tip = $('mapTip'); if (tip.hidden) return;
    const host = document.querySelector('.mapwrap').getBoundingClientRect();
    let x = tipAt.x - host.left + 14, y = tipAt.y - host.top + 14;
    if (x + tip.offsetWidth > host.width - 6) x = Math.max(4, host.width - tip.offsetWidth - 6);
    if (y + tip.offsetHeight > host.height - 6) y = Math.max(4, host.height - tip.offsetHeight - 6);
    tip.style.left = x + 'px'; tip.style.top = y + 'px';
  }
  function scheduleHover(e) {
    tipAt = { x: e.clientX, y: e.clientY };
    if (tipTarget === e.target) { positionTip(); return; }
    tipTarget = e.target;
    if (tipTimer) return;
    tipTimer = setTimeout(() => { tipTimer = null; showTip(); }, 50);
  }
  function hideTip() { tipTarget = null; $('mapTip').hidden = true; }
  const g = $('gantt');
  let gd = null;
  g.addEventListener('pointerdown', e => {
    const r = g.getBoundingClientRect(), x = e.clientX - r.left;
    const t = e.target;
    if (t.dataset && (t.dataset.tlItem || t.dataset.instant)) return;
    if (Math.abs(x - tlX(S.t)) < 6) gd = { mode: 'cursor' };
    else gd = { mode: 'pan', x: x, t0: S.view.t0, t1: S.view.t1 };
    g.setPointerCapture(e.pointerId);
  });
  g.addEventListener('pointermove', e => {
    if (!gd) return;
    const r = g.getBoundingClientRect(), x = e.clientX - r.left;
    if (gd.mode === 'cursor') { setT(tlT(x)); return; }
    const span = gd.t1 - gd.t0, dx = (x - gd.x) / Math.max(1, (g.clientWidth - 126)) * span;
    const maxT = tMax(); let t0 = gd.t0 - dx, t1 = gd.t1 - dx;
    if (t0 < 0) { t1 -= t0; t0 = 0; }
    if (t1 > maxT) { t0 -= (t1 - maxT); t1 = maxT; if (t0 < 0) t0 = 0; }
    S.view = { t0, t1 }; renderGantt();
  });
  g.addEventListener('pointerup', () => { gd = null; });
  g.addEventListener('click', e => {
    const t = e.target; if (!t.dataset) return;
    if (t.dataset.instant) select('instant', t.dataset.instant);
    else if (t.dataset.tlItem) {
      // 行驶段按 leg_id 选中路段；服务/等待按 stop_id 选中停靠（event id 只作来源审计）
      if (t.dataset.tlKind === 'travel' && t.dataset.leg) select('leg', t.dataset.leg);
      else select('stop', t.dataset.tlItem);
    }
    else if (t.dataset.tlVehicle) select('route', t.dataset.tlVehicle);
  });
  g.addEventListener('wheel', e => {
    e.preventDefault();
    const r = g.getBoundingClientRect(), x = e.clientX - r.left, at = tlT(x);
    const maxT = tMax(), spanNow = S.view.t1 - S.view.t0;
    const span = Math.max(Math.max(1, maxT / 200), Math.min(maxT, spanNow * (e.deltaY < 0 ? 1 / 1.25 : 1.25)));
    let t0 = at - (at - S.view.t0) * (span / spanNow), t1 = t0 + span;
    if (t0 < 0) { t0 = 0; t1 = span; }
    if (t1 > maxT) { t1 = maxT; t0 = Math.max(0, maxT - span); }
    S.view = { t0, t1 }; renderGantt();
  }, { passive: false });
  window.addEventListener('resize', () => { renderGantt(); if (S.map.autoFit) fitView(); });
  document.querySelectorAll('[data-close]').forEach(b => b.onclick = () => { $(b.dataset.close).hidden = true; });
}
function select(kind, id) {
  S.selection = { kind, id };
  renderDetail(); drawSelection();
  dispatchEvent(new CustomEvent('viz:select', { detail: clone(S.selection) }));
}
function drawSelection() {
  document.querySelectorAll('#map .node.sel, #map .route.sel').forEach(e => e.classList.remove('sel'));
  document.querySelectorAll('#ganttBody .tlseg.sel').forEach(e => e.classList.remove('sel'));
  if (S.selection.kind === 'node') {
    const prefix = S.selection.id;
    document.querySelectorAll('#map [data-node]').forEach(n => { if (n.dataset.node === prefix) n.classList.add('sel'); });
  } else if (S.selection.kind === 'route') {
    const r = S.idx.routes.find(x => x.vehicle_id === S.selection.id);
    if (r) document.querySelectorAll('#map [data-route]').forEach(n => { if (n.dataset.route === r.id) n.classList.add('sel'); });
  } else if (S.selection.kind === 'leg') {
    document.querySelectorAll('#map [data-leg]').forEach(n => { if (n.dataset.leg === S.selection.id) n.classList.add('sel'); });
    document.querySelectorAll('#ganttBody .tlseg').forEach(n => { if (n.dataset.leg === S.selection.id) n.classList.add('sel'); });
  } else if (S.selection.kind === 'stop') {
    document.querySelectorAll('#ganttBody .tlseg').forEach(n => { if (n.dataset.tlItem === S.selection.id) n.classList.add('sel'); });
    const st = S.idx.stops[S.selection.id];
    if (st) document.querySelectorAll('#map [data-node]').forEach(n => { if (n.dataset.node === st.node_id) n.classList.add('sel'); });
  }
}

/* 生产入口：?projection=<projection_id>[&compare_projection=<id>] —— 由宿主/后端注册投影后交接 id。
   契约里 load 需要 snapshot/result 对象；浏览器重序列化会把 40.0 变成 40 从而改变源 hash，
   因此生产流程不在浏览器里 load 原始对象，只按 projection_id 读取不可变投影。 */
async function openProjection(pid, cmpId) {
  if (S.loading) return;
  S.loading = true;
  try {
    await Api.token();
    const p = await Api.post('projection', { projection_id: pid });
    S.api.projectionId = pid;
    mount(p, {});
    if (cmpId) {
      try {
        const cp = await Api.post('projection', { projection_id: cmpId });
        S.api.compareId = cmpId; S.api.compareContract = cp;
        $('compareBtn').disabled = false; $('compareBtn').textContent = '比较 A/B（后端）';
      } catch (e) { $('compareBtn').disabled = true; $('compareBtn').textContent = '比较投影不可用：' + (e.code || 'ERR'); }
    } else { $('compareBtn').disabled = true; $('compareBtn').textContent = '比较需第二份投影'; }
  } catch (e) {
    S.api.error = e;
    fatal('blocked', '后端投影接口不可用',
      'POST /api/visualization/projection 失败：[' + (e.code || e.status || 'ERR') + '] ' + e.message +
      '。生产模式不使用本地投影替代；请确认后端已注册该 projection_id。');
  } finally { S.loading = false; }
}

/* 启动：生产模式需要 projection_id（或由宿主调用 boot 注入对象）。 */
bind();
(function start() {
  const q = new URLSearchParams(location.search);
  const pid = q.get('projection');
  if (pid) { openProjection(pid, q.get('compare_projection')); return; }
  if (q.get('manual') === '1') { $('modeChip').textContent = '等待宿主注入 projection'; return; }
  const inj = window.__PLAN_INPUT__;
  if (inj && inj.snapshot && inj.result) { boot(inj); return; }
  fatal('empty', '缺少 projection_id',
    '本页不内置本地投影。生产入口：/plan-viewer?projection=<projection_id>（后端/CLI 先注册不可变投影）；' +
    '或由宿主调用 PlanViewer.boot({snapshot, result})。');
})();
