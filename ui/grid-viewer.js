/* S5 网格障碍路由只读查看器（grid-viewer 0.1.0）
   唯一数据源：POST /api/grid/view {run_id} -> {snapshot, result, solution_set}（不可变副本）。
   明确禁止：用 /api/state 的当前编辑场景冒充已求解快照；用直线/对角代替 legs[].cells；前端推算 phase/时间回放。
   只读：不改文档、不发命令、不重算路径。 */
'use strict';
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const clone = o => (o === null || o === undefined) ? o : JSON.parse(JSON.stringify(o));
const fmt = v => (v === null || v === undefined || v === '') ? '未知' : (typeof v === 'number' && !Number.isInteger(v) ? String(Math.round(v * 1000) / 1000) : String(v));

const S = {
  view: 'none',                 // 'server' | 'fixture' | 'none'
  data: null, idx: null, fatal: null, apiError: null,
  selection: { kind: 'none', id: null },
  filters: { terrain: true, blocked: true, paths: true, nodes: true },
  badLegs: []
};

/* ---------------- 入口 ---------------- */
function fatal(kind, title, detail) {
  S.fatal = { kind, title, detail };
  const box = $('stateBox'); box.hidden = false; box.dataset.state = kind;
  box.querySelector('.chip').textContent = ({ empty: '空', blocked: '不可用', failed: '失败' })[kind] || kind;
  box.querySelector('h2').textContent = title;
  box.querySelector('p').textContent = detail || '';
  $('modeChip').textContent = kind === 'blocked' ? '后端接口未连接' : '未载入';
  $('modeChip').className = 'badge err';
  $('app').dataset.dataMode = 'none';
  if (window.GridViewer) window.GridViewer.ready = false;
}

async function loadByRun(runId) {
  let token = null;
  try {
    const r = await fetch('/api/state', { cache: 'no-store' });
    if (!r.ok) throw Object.assign(new Error('GET /api/state HTTP ' + r.status + '（后端未连接或未启动）'), { code: 'STATE_HTTP_' + r.status });
    token = (await r.json()).token;
    if (!token) throw new Error('GET /api/state 未返回 token');
  } catch (e) {
    S.apiError = e;
    fatal('blocked', '网格查看接口不可用',
      'GET /api/state 失败：' + e.message + '。本页只读已求解的不可变副本，需要后端提供 ' +
      'POST /api/grid/view {run_id} 返回 {snapshot, result, solution_set}；不用 /api/state 的当前编辑场景替代，也不用直线代替逐格路径。');
    return;
  }
  try {
    const r = await fetch('/api/grid/view', {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Editor-Token': token },
      body: JSON.stringify({ version: '0.1.0', run_id: runId })
    });
    const text = await r.text();
    let out = {}; try { out = text ? JSON.parse(text) : {}; } catch (e) { out = {}; }
    if (!r.ok) {
      const iss = out.issue || {};
      throw Object.assign(new Error(iss.message || ('POST /api/grid/view HTTP ' + r.status)), { code: iss.code || ('HTTP_' + r.status) });
    }
    S.view = 'server';
    mount(out);
  } catch (e) {
    S.apiError = e;
    fatal('blocked', '网格查看接口不可用',
      'POST /api/grid/view 失败：[' + (e.code || 'ERR') + '] ' + e.message +
      '。需要后端提供 POST /api/grid/view {run_id} 返回 {snapshot, result, solution_set} 不可变副本；' +
      '本页不借用 /api/state 的当前编辑场景，也不用直线代替逐格路径。');
  }
}

function loadFromFixture(d) { S.view = 'fixture'; mount(d); }

/* ---------------- 结构整理（只读契约字段） ---------------- */
function index(data) {
  const snapshot = data.snapshot || {};
  const layout = ((snapshot.scene_payload || {}).layout) || {};
  const ext = layout.extensions || {};
  const profile = ext.routing_profile || ((snapshot.routing || {}).profile) || null;
  const grid = layout.grid || {};
  const terrain = {};
  (layout.terrain_types || []).forEach(t => { terrain[t.id] = t; });
  const cells = {};
  (layout.cells || []).forEach(c => {
    if (typeof c.col === 'number' && typeof c.row === 'number') cells[c.col + ',' + c.row] = c;
    else if (typeof c.key === 'string') cells[c.key] = c;      // 兼容旧 "col,row" 键（若出现则原样使用）
  });
  const nodes = (layout.annotations || []).map(a => ({ id: a.id, text: a.text, anchor: a.anchor }));
  const byId = {}; nodes.forEach(n => { byId[n.id] = n; });
  const routes = (data.result || {}).routes || [];
  const result = data.result || {};
  const set = data.solution_set || {};
  return { snapshot, layout, grid, terrain, cells, nodes, byId, routes, result, set, profile, routing: snapshot.routing || {} };
}

/* ---------------- 布局 ---------------- */
function mount(data) {
  S.data = data; S.idx = index(data);
  const app = $('app');
  const id = (S.idx.result || {});
  app.dataset.dataMode = S.view;
  app.dataset.readonly = 'true';
  app.dataset.runId = id.run_id || '';
  app.dataset.problemId = id.problem_id || '';
  app.dataset.inputHash = id.input_hash || '';
  app.dataset.sceneHash = id.scene_hash || '';
  app.dataset.gridHash = (S.idx.routing || {}).grid_hash || '';
  app.dataset.exhaustive = String(S.idx.set.exhaustive);
  $('modeChip').className = 'badge ok';
  $('modeChip').textContent = S.view === 'server' ? ('后端 run ' + String(id.run_id || '').slice(0, 14)) : '示意夹具';
  $('fixtureBadge').hidden = S.view !== 'fixture';
  $('stateBox').hidden = true;
  $('exhaustiveBadge').textContent = '候选集合 exhaustive=' + String(S.idx.set.exhaustive) + '（非最优枚举）';
  renderHeader(); renderRoutes(); renderLegend(); renderMap(); renderDetail();
  if (window.GridViewer) window.GridViewer.ready = true;
}

function renderHeader() {
  const x = S.idx, r = x.result || {}, snap = x.snapshot || {}, g = x.grid || {};
  const kv = (host, k, v) => { const d = document.createElement('div'); d.className = 'kv'; d.dataset.meta = k;
    d.innerHTML = '<span class="k">' + esc(k) + '</span><span class="v">' + esc(fmt(v)) + '</span>'; host.append(d); };
  const host = $('identity'); host.replaceChildren();
  kv(host, 'run_id', r.run_id); kv(host, 'problem_id', r.problem_id); kv(host, 'input_hash', r.input_hash);
  kv(host, 'scene_hash', r.scene_hash); kv(host, 'grid_hash', (x.routing || {}).grid_hash);
  kv(host, 'solution_set_id', x.set.solution_set_id); kv(host, 'exhaustive', String(x.set.exhaustive));
  const f = $('facts'); f.replaceChildren();
  kv(f, 'mode', snap.mode || r.mode); kv(f, 'snapshot_version', snap.version);
  kv(f, 'profile.mode', x.profile ? x.profile.mode : null);
  kv(f, 'travel_time_per_step', x.profile ? x.profile.travel_time_per_step : null);
  kv(f, 'adjacency', (x.routing || {}).adjacency); kv(f, 'algorithm', (x.routing || {}).algorithm);
  kv(f, 'passable_kinds', ((x.routing || {}).passable_kinds || []).join('/'));
  kv(f, 'units', JSON.stringify((snap.units || {})));
  kv(f, 'grid', g.columns + '×' + g.rows + ' origin=' + g.origin + ' axis=' + g.axis);
  kv(f, '计划/实绩', '派生障碍测试（非实绩、非原 Solomon 成绩）');
  $('summaryLine').textContent = 'routes=' + x.routes.length + ' · 节点=' + x.nodes.length + ' · 已铺地形格=' + Object.keys(x.cells).length +
    ' · candidates=' + ((x.set.candidates || []).length) + ' · status=' + fmt(x.set.status || r.status);
}

function renderLegend() {
  const host = $('legend'); host.replaceChildren();
  Object.values(S.idx.terrain).forEach(t => {
    const d = document.createElement('div'); d.className = 'lg';
    d.innerHTML = '<i style="background:' + esc(t.color || '#ccc') + '"></i>' + esc(t.name || t.kind || t.id) +
      (['ground', 'aisle'].includes(t.kind) ? '（通行）' : '（禁止）');
    host.append(d);
  });
}

function renderRoutes() {
  const host = $('routeList'); host.replaceChildren();
  S.idx.routes.forEach((rt, i) => {
    const b = document.createElement('button');
    b.className = 'vchip'; b.dataset.vehicle = rt.vehicle_id || ('route' + i);
    b.textContent = (rt.vehicle_id || ('route' + i)) + ' · ' + ((rt.legs || []).length) + ' 段';
    b.onclick = () => select('route', rt.vehicle_id || ('route' + i));
    host.append(b);
  });
}

/* ---------------- 绘制 ---------------- */
function center(c) { return { x: c.col + 0.5, y: c.row + 0.5 }; }

function renderMap() {
  const x = S.idx; if (!x) return;
  const g = x.grid || { columns: 100, rows: 100 };
  const svg = $('map');
  svg.setAttribute('viewBox', '0 0 ' + g.columns + ' ' + g.rows);
  svg.setAttribute('preserveAspectRatio', 'xMidYMid meet');
  const cells = $('cellLayer'); cells.replaceChildren();
  const blocked = ['wall', 'obstacle', 'outside'];
  if (S.filters.terrain || S.filters.blocked) {
    cells.insertAdjacentHTML('beforeend', '<rect class="bg" x="0" y="0" width="' + g.columns + '" height="' + g.rows + '" fill="' + esc((x.terrain[g.default_terrain_id] || {}).color || '#f3f4f6') + '"/>');
    let out = '';
    Object.keys(x.cells).forEach(k => {
      const c = x.cells[k]; const t = x.terrain[c.terrain_id]; if (!t) return;
      const isBlocked = blocked.includes(t.kind);
      if (isBlocked && !S.filters.blocked) return;
      if (!isBlocked && !S.filters.terrain) return;
      if (t.id === (g.default_terrain_id || 'T_OUTSIDE') && !S.filters.blocked) return;
      out += '<rect class="cell" data-cell="' + esc(c.col + ',' + c.row) + '" data-kind="' + esc(t.kind) + '" x="' + c.col + '" y="' + c.row +
        '" width="1" height="1" fill="' + esc(t.color || '#e5e7eb') + '"/>';
    });
    cells.insertAdjacentHTML('beforeend', out);
  }
  const paths = $('pathLayer'); paths.replaceChildren();
  const nodes = $('nodeLayer'); nodes.replaceChildren();
  const labels = $('labelLayer'); labels.replaceChildren();
  S.badLegs = [];
  if (S.filters.paths) {
    let out = '';
    x.routes.forEach((rt, ri) => {
      const color = ['#1f6f9c', '#c2553b', '#4b8b5a', '#8b5fa8', '#b8873a', '#2f8f8f', '#a04b6e', '#5a6cb0'][ri % 8];
      (rt.legs || []).forEach((lg, li) => {
        const cs = lg.cells || [];
        const legId = lg.leg_id || (rt.vehicle_id + '#' + li);
        if (!cs.length) { S.badLegs.push({ leg: legId, why: 'no_cells' }); return; }
        let diag = false;
        for (let i = 1; i < cs.length; i++) {
          const d = Math.abs(cs[i].col - cs[i - 1].col) + Math.abs(cs[i].row - cs[i - 1].row);
          if (d !== 1) diag = true;                      // 四邻接校验：只报告，不改数据
        }
        if (diag) S.badLegs.push({ leg: legId, why: 'non_4_adjacent' });
        const pts = cs.map(c => center(c)).map(p => p.x + ',' + p.y).join(' ');
        out += '<polyline class="gpath" data-leg="' + esc(legId) + '" data-route="' + esc(rt.vehicle_id || ri) + '" points="' + pts +
          '" fill="none" stroke="' + color + '"/>';
        out += '<polyline class="hitpath" data-leg="' + esc(legId) + '" data-route="' + esc(rt.vehicle_id || ri) + '" points="' + pts + '" fill="none"/>';
      });
    });
    paths.insertAdjacentHTML('beforeend', out);
  }
  if (S.filters.nodes) {
    let out = '';
    x.nodes.forEach(n => {
      if (!n.anchor) return;
      const p = center(n.anchor);
      out += '<circle class="gnode" data-node="' + esc(n.id) + '" cx="' + p.x + '" cy="' + p.y + '" r="0.55"><title>' + esc(n.text || n.id) + '</title></circle>';
      out += '<text class="glabel" data-label="' + esc(n.id) + '" x="' + (p.x + 0.75) + '" y="' + (p.y - 0.5) + '">' + esc(n.id) + '</text>';
    });
    nodes.insertAdjacentHTML('beforeend', out);
  }
  const warn = $('gridWarn');
  const msgs = [];
  if (S.badLegs.length) msgs.push('有 ' + S.badLegs.length + ' 条 leg 未按逐格路径绘制（' +
    Array.from(new Set(S.badLegs.map(b => b.why))).join('/') + '）：不用直线代替。');
  if (S.view === 'fixture') msgs.push('当前为示意夹具（非真实求解结果），仅用于组件检查。');
  warn.hidden = !msgs.length; warn.textContent = msgs.join(' ');
  svg.dataset.paths = String(document.querySelectorAll('#pathLayer .gpath').length);
  svg.dataset.badLegs = String(S.badLegs.length);
  svg.dataset.nodes = String(x.nodes.length);
}

function select(kind, id) {
  S.selection = { kind, id };
  renderDetail();
  document.querySelectorAll('#pathLayer .gpath.sel, #nodeLayer .gnode.sel').forEach(e => e.classList.remove('sel'));
  if (kind === 'leg') document.querySelectorAll('#pathLayer [data-leg="' + (window.CSS && CSS.escape ? CSS.escape(id) : id) + '"]').forEach(e => e.classList.add('sel'));
  if (kind === 'route') document.querySelectorAll('#pathLayer [data-route="' + (window.CSS && CSS.escape ? CSS.escape(id) : id) + '"]').forEach(e => e.classList.add('sel'));
  if (kind === 'node') document.querySelectorAll('#nodeLayer [data-node="' + (window.CSS && CSS.escape ? CSS.escape(id) : id) + '"]').forEach(e => e.classList.add('sel'));
  dispatchEvent(new CustomEvent('grid:select', { detail: clone(S.selection) }));
}

function renderDetail() {
  const host = $('detail'); host.replaceChildren();
  const x = S.idx; if (!x) return;
  const add = (k, v) => { const d = document.createElement('div'); d.className = 'kv';
    d.innerHTML = '<span class="k">' + esc(k) + '</span><span class="v">' + esc(fmt(v)) + '</span>'; host.append(d); };
  if (S.selection.kind === 'none') {
    host.append(Object.assign(document.createElement('p'), { className: 'hint',
      textContent: '点击逐格路径（单条 leg）或节点查看详情；路径逐格来自 Result.routes[].legs[].cells，不画直线。' }));
  } else if (S.selection.kind === 'leg') {
    let rt = null, lg = null;
    x.routes.forEach(r => (r.legs || []).forEach((l, i) => { const id = l.leg_id || (r.vehicle_id + '#' + i); if (id === S.selection.id) { rt = r; lg = l; } }));
    if (lg) {
      add('路段', S.selection.id); add('车辆/路线', rt.vehicle_id); add('起 → 终', lg.from_node_id + ' → ' + lg.to_node_id);
      add('步数 steps', lg.steps); add('抽象时间 travel_time', lg.travel_time);
      add('grid_hash', lg.grid_hash); add('cells 数', (lg.cells || []).length);
      const cs = lg.cells || [];
      add('首格 → 末格', cs.length ? (cs[0].col + ',' + cs[0].row + ' → ' + cs[cs.length - 1].col + ',' + cs[cs.length - 1].row) : '无');
      const blocked = cs.filter(c => ['wall', 'obstacle', 'outside'].includes((x.terrain[(x.cells[c.col + ',' + c.row] || {}).terrain_id] || {}).kind));
      add('路径内禁止格', blocked.length ? blocked.length + '（异常）' : '0（逐格均通行）');
      const bad = S.badLegs.find(b => b.leg === S.selection.id);
      add('四邻接校验', bad ? ('异常：' + bad.why) : '通过（每步 |Δcol|+|Δrow| = 1）');
      if (!(lg.cells || []).length) add('绘制', '无逐格路径，未绘制（不用直线代替）');
    } else { add('路段', S.selection.id); add('状态', '在结果中未找到该 leg'); }
  } else if (S.selection.kind === 'node') {
    const n = x.byId[S.selection.id];
    if (n) { add('节点', n.id); add('文本', n.text); add('锚点格', n.anchor ? (n.anchor.col + ',' + n.anchor.row) : '未知');
      const c = x.cells[(n.anchor ? n.anchor.col + ',' + n.anchor.row : '')] || {};
      const t = x.terrain[c.terrain_id];
      add('该格地形', t ? (t.name + '（' + t.kind + '）') : '未铺（默认 ' + (x.grid.default_terrain_id || 'T_OUTSIDE') + '）');
      add('通行', t && ['ground', 'aisle'].includes(t.kind) ? '是' : '否'); }
  } else if (S.selection.kind === 'route') {
    const rt = x.routes.find((r, i) => (r.vehicle_id || ('route' + i)) === S.selection.id);
    if (rt) {
      add('车辆', rt.vehicle_id); add('路段数', (rt.legs || []).length);
      add('总步数', (rt.legs || []).reduce((a, l) => a + (l.steps || 0), 0));
      add('总抽象时间', (rt.legs || []).reduce((a, l) => a + (l.travel_time || 0), 0));
      add('objective.distance', (x.result.objective || {}).distance);
    } else add('路线', S.selection.id);
  }
  const cand = $('candidates'); cand.replaceChildren();
  add2(cand, 'solution_set_id', x.set.solution_set_id); add2(cand, 'exhaustive', String(x.set.exhaustive));
  add2(cand, 'status', x.set.status); add2(cand, 'candidates', (x.set.candidates || []).length);
  add2(cand, '说明', '候选集合为本次有界搜索已独立验算的候选，非最优解枚举');
  const val = $('validation'); val.replaceChildren();
  const iv = x.result.independent_validation || {};
  add2(val, 'valid', String(iv.valid)); add2(val, 'method', iv.method); add2(val, 'tolerance', iv.tolerance);
  (iv.violations || []).forEach((v, i) => add2(val, '违规 ' + (i + 1), JSON.stringify(v)));
}
function add2(host, k, v) { const d = document.createElement('div'); d.className = 'kv';
  d.innerHTML = '<span class="k">' + esc(k) + '</span><span class="v">' + esc(fmt(v)) + '</span>'; host.append(d); }

/* ---------------- 交互（只读） ---------------- */
function bind() {
  const map = $('map');
  ['layerTerrain', 'layerBlocked', 'layerPaths', 'layerNodes'].forEach(id => {
    $(id).onchange = e => { S.filters[id.replace('layer', '').toLowerCase()] = e.target.checked; renderMap(); };
  });
  let tipTimer = null, tipTarget = null;
  const showTip = el => {
    const tip = $('mapTip'); const d = (el && el.dataset) || {};
    let html = '';
    if (d.leg) {
      let rt = null, lg = null;
      S.idx.routes.forEach(r => (r.legs || []).forEach((l, i) => { if ((l.leg_id || (r.vehicle_id + '#' + i)) === d.leg) { rt = r; lg = l; } }));
      if (lg) html = '<b>行驶段</b><div class="kv"><span class="k">起 → 终</span><span class="v">' + esc(lg.from_node_id + ' → ' + lg.to_node_id) +
        '</span></div><div class="kv"><span class="k">steps / time</span><span class="v">' + esc(lg.steps + ' / ' + lg.travel_time) +
        '</span></div><div class="kv"><span class="k">cells</span><span class="v">' + esc((lg.cells || []).length) + '</span></div>';
    } else if (d.cell) {
      const c = S.idx.cells[d.cell] || {}; const t = S.idx.terrain[c.terrain_id] || {};
      html = '<b>格 ' + esc(d.cell) + '</b><div class="kv"><span class="k">地形</span><span class="v">' + esc((t.name || '未铺') + '（' + (t.kind || 'outside') + '）') + '</span></div>';
    } else if (d.node) {
      html = '<b>节点 ' + esc(d.node) + '</b><div class="kv"><span class="k">锚点格</span><span class="v">' + esc(JSON.stringify((S.idx.byId[d.node] || {}).anchor)) + '</span></div>';
    }
    if (!html) { tip.hidden = true; return; }
    tip.innerHTML = html; tip.hidden = false;
    const host = document.querySelector('.mapwrap').getBoundingClientRect();
    tip.style.left = Math.min(host.width - tip.offsetWidth - 6, tipLast.x - host.left + 14) + 'px';
    tip.style.top = Math.min(host.height - tip.offsetHeight - 6, tipLast.y - host.top + 14) + 'px';
  };
  let tipLast = { x: 0, y: 0 };
  map.addEventListener('pointermove', e => {
    tipLast = { x: e.clientX, y: e.clientY };
    const t = e.target;
    if (tipTarget === t) { if (!$('mapTip').hidden) showTip(t); return; }
    tipTarget = t;
    if (tipTimer) return;
    tipTimer = setTimeout(() => { tipTimer = null; showTip(tipTarget); }, 50);
  });
  map.addEventListener('pointerleave', () => { tipTarget = null; $('mapTip').hidden = true; });
  map.addEventListener('click', e => {
    if (e.button !== 0) return;
    const d = e.target.dataset || {};
    if (d.leg) select('leg', d.leg);
    else if (d.node) select('node', d.node);
    else if (d.cell) { const c = S.idx.cells[d.cell] || {};
      $('cursorInfo').textContent = '格 ' + d.cell + ' · ' + ((S.idx.terrain[c.terrain_id] || {}).kind || 'outside'); }
  });
}

window.GridViewer = {
  ready: false,
  projection: () => clone(S.data),
  selection: () => clone(S.selection),
  view: () => ({ data_mode: S.view, run_id: (S.idx && S.idx.result ? S.idx.result.run_id : null), exhaustive: S.idx ? S.idx.set.exhaustive : null, bad_legs: clone(S.badLegs), fatal: S.fatal, api_error: S.apiError ? (S.apiError.code || '') + ' ' + S.apiError.message : null })
};
window.GridQuery = {
  meta() {
    if (!S.idx) return null;
    const x = S.idx;
    return clone({ run_id: (x.result || {}).run_id, problem_id: x.result.problem_id, input_hash: x.result.input_hash,
      scene_hash: x.result.scene_hash, grid_hash: (x.routing || {}).grid_hash, mode: (x.snapshot || {}).mode,
      profile: x.profile, adjacency: (x.routing || {}).adjacency, algorithm: (x.routing || {}).algorithm,
      passable_kinds: (x.routing || {}).passable_kinds, grid: x.grid, terrains: Object.keys(x.terrain).length,
      cells: Object.keys(x.cells).length, nodes: x.nodes.length, routes: x.routes.length,
      solution_set: { id: x.set.solution_set_id, exhaustive: x.set.exhaustive, status: x.set.status, candidates: (x.set.candidates || []).length },
      independent_validation: x.result.independent_validation, data_mode: S.view });
  },
  leg(id) {
    if (!S.idx) return null;
    let found = null;
    S.idx.routes.forEach(r => (r.legs || []).forEach((l, i) => { if ((l.leg_id || (r.vehicle_id + '#' + i)) === id) found = clone(l); }));
    return found;
  },
  cell(col, row) { return S.idx ? clone(S.idx.cells[col + ',' + row] || null) : null; },
  selection() { return clone(S.selection); }
};

bind();
(function start() {
  const q = new URLSearchParams(location.search);
  if (window.GRID_VIEW_DATA) { loadFromFixture(window.GRID_VIEW_DATA); return; }
  const runId = q.get('run_id');
  if (!runId) {
    fatal('empty', '缺少 run_id', '生产入口：/grid-viewer?run_id=<run_id>。本页只读已求解的不可变副本，' +
      '不使用当前编辑场景，也不内置示例数据。');
    return;
  }
  loadByRun(runId);
})();
