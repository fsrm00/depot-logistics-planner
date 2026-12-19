(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const _bootParams = new URLSearchParams(window.location.search);
  if (_bootParams.get('replay_only') === '1' && document.body) {
    document.body.classList.add('pv-replay-only');
    const panel = $('mapReplayPanel');
    const bar = document.querySelector('.replay-bar');
    bar.append($('clockLabel'));
    panel.prepend(bar);
    panel.append(panel.querySelector('.map-layers-bar'), panel.querySelector('.map-legend'));
    $('mapEmptyOverlay').textContent = '当前方案未绑定地图，可查看下方时间线和动作明细。';
    if (window.frameElement) {
      const layout = document.querySelector('main.layout');
      new ResizeObserver(() => {
        const height = Math.ceil(layout.getBoundingClientRect().height);
        if (height && window.frameElement) window.frameElement.style.height = height + 'px';
      }).observe(layout);
    }
  }

  let editorToken = '';
  let allCases = [];
  let allPlantMaps = [];
  let visiblePlantMaps = [];
  let defaultPlantMapPath = '';
  let plantMapsError = '';
  let pendingMapMatch = null;
  let loadedCase = null; // { case_id?, problem_id, input_hash, scenario_kind, snapshot, map_context?, provenance? }
  let loadedMapContext = null;
  let loadedProvenance = null;
  let autoReplayName = '';
  let solveResult = null;
  let preflightReport = null;
  let preflightSequence = 0;
  let solving = false;

  function solveOptions() {
    return { problem_id: loadedCase?.problem_id, input_hash: loadedCase?.input_hash,
      engine: $('engineSelect').value, time_limit_s: Number($('timeLimitInput').value),
      use_greedy_hint: $('useHintCheck').checked };
  }

  async function refreshPreflight() {
    const sequence = ++preflightSequence;
    preflightReport = null;
    updateButtonStates();
    if (!loadedCase) return false;
    try {
      const report = await apiPost('/api/plant/preflight', solveOptions());
      if (sequence !== preflightSequence) return false;
      preflightReport = report;
      const host = $('preflightReport');
      host.replaceChildren();
      const title = document.createElement('strong');
      title.textContent = (report.mode === 'production' ? '生产配送' : '案例验证') + (report.ready ? '：入参检查通过' : '：有缺项，暂不能求解');
      host.append(title);
      for (const check of report.checks) {
        const row = document.createElement('p');
        row.textContent = (check.status === 'passed' ? '✓ ' : check.status === 'warning' ? '提示：' : '待处理：') + check.group + ' · ' + check.message;
        if (check.status === 'blocked' && check.href) {
          const a = document.createElement('a'); a.href = check.href; a.textContent = ' 去处理'; row.append(a);
        }
        host.append(row);
      }
      updateButtonStates();
      return report.ready;
    } catch (error) {
      if (sequence === preflightSequence) $('preflightReport').textContent = '入参检查失败：' + error.message + '；请重新检查。';
      return false;
    }
  }
  let maxTime = 0;
  let currentTime = 0;
  let playTimer = null;
  const mapView = {
    scale: 4,
    offsetX: 0,
    offsetY: 0,
    dragging: false,
    dragStartX: 0,
    dragStartY: 0,
    dragOrigX: 0,
    dragOrigY: 0,
  };
  const VEHICLE_COLORS = ['#1f5eff', '#9333ea', '#0891b2', '#be123c', '#0f766e'];

  const KIND_CLASS = {
    load: 'sw-load',
    move_loaded: 'sw-loaded',
    unload: 'sw-unload',
    move_empty: 'sw-empty',
    move_with_empty_tool: 'sw-tool',
    return_depot: 'sw-return',
    wait: 'sw-empty',
  };

  async function apiGet(url) {
    const res = await fetch(url, { cache: 'no-store' });
    const data = await res.json();
    if (!res.ok) {
      const err = new Error(data.issue?.message || data.error || `HTTP ${res.status}`);
      err.status = res.status;
      throw err;
    }
    if (data.token) editorToken = data.token;
    return data;
  }

  async function apiPost(url, payload) {
    const res = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Editor-Token': editorToken,
      },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.issue?.message || data.error || `HTTP ${res.status}`);
    return data;
  }

  function setStatus(text, tone = '') {
    const banner = $('statusBanner');
    banner.textContent = text;
    banner.className = 'status-banner' + (tone ? ` ${tone}` : '');
  }

  function setGlobalBadge(text, tone = 'idle') {
    const b = $('globalBadge');
    b.textContent = text;
    b.className = `badge badge-${tone}`;
  }

  function stopReplay() {
    if (playTimer) {
      clearInterval(playTimer);
      playTimer = null;
    }
    $('playBtn').textContent = '▶ 播放';
  }

  function updateButtonStates() {
    const hasCase = Boolean(loadedCase);
    const hasResult = Boolean(solveResult);
    const hasActions = Boolean(solveResult && Array.isArray(solveResult.actions) && solveResult.actions.length > 0);

    $('solveBtn').disabled = solving || !hasCase || !preflightReport?.ready;
    $('exportResultBtn').disabled = !hasResult;
    $('saveReplayBtn').disabled = !hasResult;
    $('solveHint').textContent = !hasCase
      ? '前置条件：先完成第 1 步载入案例后可「运行求解」；出解后可「导出结果 JSON」或「保存可视化回放」到案例列表（不改动图纸 /）。'
      : !preflightReport?.ready
        ? '尚未通过全部入参检查；请处理下方缺项并重新检查。已保存结果仍可查看。'
      : hasResult
        ? `当前结果 run_id=${solveResult.run_id.slice(0, 8)}；可切换引擎重算、导出只读 JSON，或「保存可视化回放」。`
        : `已就绪（${loadedCase.problem_id}），点击「运行求解」生成只读排班方案。`;

    for (const id of ['playBtn', 'stepBackBtn', 'stepFwdBtn', 'resetBtn', 'timeSlider']) {
      $(id).disabled = !hasActions;
    }
    const hasMap = Boolean(loadedMapContext && loadedMapContext.grid);
    for (const id of ['mapFitFocusBtn', 'mapFitAllBtn', 'mapZoomInBtn', 'mapZoomOutBtn', 'mapExportPngBtn']) {
      $(id).disabled = !hasMap;
    }
    const selectedMapPath = $('plantMapSelect')?.value || '';
    if ($('bindMapBtn')) {
      $('bindMapBtn').disabled = !hasCase || !selectedMapPath;
    }
    if ($('mapBindHint')) {
      $('mapBindHint').textContent = plantMapsError || (!hasCase
        ? '先载入案例，再选择地图并绑定；将更新行驶距离和时间，随后重新运行求解，不修改原图纸。'
        : !selectedMapPath
          ? '请在「回放底图」下拉框中选择一个厂房地图后再点「绑定 / 切换底图」。'
          : hasMap
            ? `当前已绑定底图「${loadedMapContext.layout_name}」(${loadedMapContext.routing_mode_label || loadedMapContext.routing_mode})；可随时切换其他底图或路由模式后点「绑定 / 切换底图」。`
            : '已就绪：点击「绑定 / 切换底图」应用地图道路后重新求解；若点位未同名会自动展开点位匹配。');
    }
    $('replayHint').textContent = hasActions
      ? `共 ${solveResult.actions.length} 条原子动作，总跨度 0.0 s ～ ${maxTime.toFixed(1)} s；拖动滑块或点击播放查看任意时刻资源状态。`
      : '前置条件：完成求解并获得合法动作账本后，可拖动时间轴或点击播放查看各时刻车辆与工装状态。';
  }

  function mapCanvasSize() {
    const wrap = $('plantMapWrap');
    const canvas = $('plantMapCanvas');
    if (!wrap || !canvas) return { w: 600, h: 360, dpr: 1 };
    const rect = wrap.getBoundingClientRect();
    const w = Math.max(240, Math.round(rect.width || 600));
    const h = Math.max(200, Math.round(rect.height || 360));
    const dpr = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    return { w, h, dpr };
  }

  function updateMapHeader() {
    const badge = $('mapModeBadge');
    const info = $('mapInfoLabel');
    const overlay = $('mapEmptyOverlay');
    if (!loadedMapContext || !loadedMapContext.grid) {
      badge.textContent = '未绑定地图';
      badge.className = 'badge badge-idle';
      info.textContent = '当前案例仅含抽象节点/时间线，未绑定厂房网格底图。';
      overlay.hidden = false;
      return;
    }
    overlay.hidden = true;
    const isWarn = loadedMapContext.routing_mode === 'avoid_walls_only';
    badge.textContent = loadedMapContext.routing_mode_label || loadedMapContext.routing_mode;
    badge.className = `badge ${isWarn ? 'badge-warn' : 'badge-ok'}`;
    const g = loadedMapContext.grid;
    const warn = (loadedMapContext.warnings || []).join('；');
    info.textContent = `${loadedMapContext.layout_name} (${g.columns}×${g.rows} m，1格=${g.cell_size_m} m)` + (warn ? ` · ${warn}` : '');
  }

  function fitMapView(focusArea = true) {
    if (!loadedMapContext || !loadedMapContext.grid) {
      renderMapCanvas();
      return;
    }
    const { w, h } = mapCanvasSize();
    const g = loadedMapContext.grid;
    let minC = 0;
    let maxC = g.columns - 1;
    let minR = 0;
    let maxR = g.rows - 1;

    if (focusArea) {
      const pts = [];
      Object.values(loadedMapContext.locations || {}).forEach((loc) => pts.push([loc.col, loc.row]));
      (loadedMapContext.all_points || []).forEach((pt) => pts.push([pt.col, pt.row]));
      Object.values(loadedMapContext.paths || {}).forEach((edge) => {
        (edge.cells || []).forEach((c) => pts.push(c));
      });
      if (pts.length) {
        minC = Math.min(...pts.map((p) => p[0]));
        maxC = Math.max(...pts.map((p) => p[0]));
        minR = Math.min(...pts.map((p) => p[1]));
        maxR = Math.max(...pts.map((p) => p[1]));
        const pad = 16;
        minC = Math.max(0, minC - pad);
        maxC = Math.min(g.columns - 1, maxC + pad);
        minR = Math.max(0, minR - pad);
        maxR = Math.min(g.rows - 1, maxR + pad);
      }
    }
    const spanC = Math.max(8, maxC - minC + 1);
    const spanR = Math.max(8, maxR - minR + 1);
    const scale = Math.max(1.2, Math.min(28, Math.min((w - 28) / spanC, (h - 28) / spanR)));
    mapView.scale = scale;
    mapView.offsetX = (w - spanC * scale) / 2 - minC * scale;
    mapView.offsetY = (h - spanR * scale) / 2 - minR * scale;
    renderMapCanvas();
  }

  function cellCenter(col, row) {
    return [
      mapView.offsetX + (col + 0.5) * mapView.scale,
      mapView.offsetY + (row + 0.5) * mapView.scale,
    ];
  }

  function vehicleMapPositions(t) {
    const out = [];
    if (!loadedCase || !loadedMapContext) return out;
    const locs = loadedMapContext.locations || {};
    const paths = loadedMapContext.paths || {};
    const actions = solveResult?.actions || [];
    const vehicles = loadedCase.snapshot?.vehicles || [];

    vehicles.forEach((v, idx) => {
      const vid = v.id;
      const vActs = actions.filter((a) => a.vehicle_id === vid).sort((a, b) => Number(a.t_start) - Number(b.t_start));
      let xy = null;
      let statusLabel = '待命';
      let activeAid = null;
      let toolLabel = '';

      const running = vActs.find((a) => Number(a.t_start) <= t + 1e-6 && t < Number(a.t_end) - 1e-6);
      if (running) {
        activeAid = running.action_id;
        const carriedTools = running.tool_ids || (running.tool_id ? [running.tool_id] : []);
        toolLabel = carriedTools.length ? `+${carriedTools.join('+')}` : '';
        const edge = paths[`${running.from_loc_id}->${running.to_loc_id}`];
        if (edge && Array.isArray(edge.cells) && edge.cells.length > 1 && running.from_loc_id !== running.to_loc_id) {
          const dur = Math.max(1e-6, Number(running.t_end) - Number(running.t_start));
          const ratio = Math.max(0, Math.min(1, (t - Number(running.t_start)) / dur));
          const pos = ratio * (edge.cells.length - 1);
          const i0 = Math.floor(pos);
          const i1 = Math.min(edge.cells.length - 1, i0 + 1);
          const frac = pos - i0;
          xy = [
            edge.cells[i0][0] + (edge.cells[i1][0] - edge.cells[i0][0]) * frac,
            edge.cells[i0][1] + (edge.cells[i1][1] - edge.cells[i0][1]) * frac,
          ];
          statusLabel = `${running.kind} · ${Number(running.distance_m || edge.distance_m || 0).toFixed(0)}m`;
        } else {
          if (locs[running.from_loc_id]) {
            xy = [locs[running.from_loc_id].col, locs[running.from_loc_id].row];
          }
          statusLabel = running.kind;
        }
      } else {
        const past = vActs.filter((a) => Number(a.t_end) <= t + 1e-6);
        const last = past.length ? past[past.length - 1] : null;
        const locId = last ? last.to_loc_id : v.init_loc_id;
        if (locs[locId]) {
          xy = [locs[locId].col, locs[locId].row];
        }
        statusLabel = last ? '完成停靠' : '初始位置';
      }
      if (xy) {
        out.push({
          vehicle_id: vid,
          col: xy[0],
          row: xy[1],
          color: VEHICLE_COLORS[idx % VEHICLE_COLORS.length],
          label: `${vid}${toolLabel} (${statusLabel})`,
          activeAid,
        });
      }
    });
    return out;
  }

  function renderMapCanvas() {
    const canvas = $('plantMapCanvas');
    if (!canvas) return;
    const { w, h, dpr } = mapCanvasSize();
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    if (!loadedMapContext || !loadedMapContext.grid) return;

    const g = loadedMapContext.grid;
    const s = mapView.scale;
    ctx.fillStyle = '#e7ece8';
    ctx.fillRect(0, 0, w, h);

    ctx.fillStyle = '#f8faf8';
    ctx.fillRect(mapView.offsetX, mapView.offsetY, g.columns * s, g.rows * s);
    ctx.strokeStyle = '#cbd5e1';
    ctx.lineWidth = 1;
    ctx.strokeRect(mapView.offsetX, mapView.offsetY, g.columns * s, g.rows * s);

    if (s >= 7) {
      ctx.strokeStyle = 'rgba(148,163,184,0.22)';
      ctx.beginPath();
      for (let c = 0; c <= g.columns; c += 1) {
        const x = mapView.offsetX + c * s;
        ctx.moveTo(x, mapView.offsetY);
        ctx.lineTo(x, mapView.offsetY + g.rows * s);
      }
      for (let r = 0; r <= g.rows; r += 1) {
        const y = mapView.offsetY + r * s;
        ctx.moveTo(mapView.offsetX, y);
        ctx.lineTo(mapView.offsetX + g.columns * s, y);
      }
      ctx.stroke();
    }

    const cbk = loadedMapContext.cells_by_kind || {};
    const drawCells = (list, color) => {
      if (!list || !list.length) return;
      ctx.fillStyle = color;
      const cellPx = Math.max(1.2, s);
      for (let i = 0; i < list.length; i += 1) {
        const [c, r] = list[i];
        ctx.fillRect(mapView.offsetX + c * s, mapView.offsetY + r * s, cellPx, cellPx);
      }
    };

    if ($('mapLayerGround').checked) {
      drawCells(cbk.ground, '#dcfce7');
      drawCells(cbk.aisle, '#dbeafe');
    }
    if ($('mapLayerWalls').checked) {
      drawCells(cbk.wall, '#334155');
      drawCells(cbk.obstacle, '#b45309');
    }

    const paths = loadedMapContext.paths || {};
    const drawChevrons = (cells, color) => {
      if (!cells || cells.length < 3 || s < 1.5) return;
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = Math.max(1.5, Math.min(2.6, s * 0.28));
      ctx.lineCap = 'round';
      ctx.lineJoin = 'round';
      let accumPx = 0;
      const spacing = 36;
      const head = Math.max(4, Math.min(7, s * 0.7));
      for (let i = 1; i < cells.length; i += 1) {
        const [x0, y0] = cellCenter(cells[i - 1][0], cells[i - 1][1]);
        const [x1, y1] = cellCenter(cells[i][0], cells[i][1]);
        const dx = x1 - x0;
        const dy = y1 - y0;
        const segLen = Math.hypot(dx, dy);
        if (segLen < 0.5) continue;
        accumPx += segLen;
        if (accumPx >= spacing && i < cells.length - 1) {
          accumPx = 0;
          const ang = Math.atan2(dy, dx);
          const mx = (x0 + x1) / 2;
          const my = (y0 + y1) / 2;
          ctx.beginPath();
          ctx.moveTo(mx - head * Math.cos(ang - 0.55), my - head * Math.sin(ang - 0.55));
          ctx.lineTo(mx, my);
          ctx.lineTo(mx - head * Math.cos(ang + 0.55), my - head * Math.sin(ang + 0.55));
          ctx.stroke();
        }
      }
      ctx.restore();
    };

    const drawPolyline = (cells, color, width, dash = [], withChevrons = false) => {
      if (!cells || cells.length < 2) return;
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      ctx.setLineDash(dash);
      ctx.beginPath();
      cells.forEach(([c, r], i) => {
        const [px, py] = cellCenter(c, r);
        if (i === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      ctx.stroke();
      ctx.restore();
      if (withChevrons) drawChevrons(cells, color);
    };

    const actions = solveResult?.actions || [];
    const activeSet = new Set(
      actions
        .filter((a) => Number(a.t_start) <= currentTime + 1e-6 && currentTime < Number(a.t_end) - 1e-6)
        .map((a) => a.action_id)
    );

    if (!actions.length) {
      Object.values(paths).forEach((edge) => {
        drawPolyline(edge.cells, 'rgba(22, 117, 104, 0.45)', Math.max(2, s * 0.35), [4, 4], false);
      });
    } else {
      const drawn = new Set();
      actions.forEach((a) => {
        if (a.from_loc_id === a.to_loc_id) return;
        const edge = paths[`${a.from_loc_id}->${a.to_loc_id}`];
        if (!edge || !edge.cells) return;
        const isLoaded = a.kind === 'move_loaded';
        if (isLoaded && !$('mapLayerLoaded').checked) return;
        if (!isLoaded && !$('mapLayerEmpty').checked) return;
        const key = `${a.kind}|${a.from_loc_id}->${a.to_loc_id}`;
        if (!drawn.has(key)) {
          drawn.add(key);
          if (isLoaded) drawPolyline(edge.cells, '#16a34a', Math.max(2.5, s * 0.42), [], true);
          else if (a.kind === 'move_with_empty_tool') drawPolyline(edge.cells, '#d97706', Math.max(2, s * 0.32), [6, 4, 2, 4], true);
          else drawPolyline(edge.cells, '#64748b', Math.max(2, s * 0.3), [5, 5], false);
        }
        if (activeSet.has(a.action_id)) {
          drawPolyline(edge.cells, '#1f5eff', Math.max(3.5, s * 0.55), [], true);
        }
      });
    }

    const activeLocs = loadedMapContext.locations || {};
    const activeNames = new Set(Object.values(activeLocs).map((l) => l.name));
    if ($('mapLayerUnusedPoints')?.checked) {
      (loadedMapContext.all_points || []).forEach((pt) => {
        if (activeNames.has(pt.name)) return;
        const [px, py] = cellCenter(pt.col, pt.row);
        ctx.fillStyle = '#94a3b8';
        ctx.beginPath();
        ctx.arc(px, py, Math.max(3, Math.min(6, s * 0.55)), 0, Math.PI * 2);
        ctx.fill();
        if ($('mapLayerLabels').checked && s >= 2.2) {
          ctx.fillStyle = '#64748b';
          ctx.font = '11px "Microsoft YaHei", sans-serif';
          ctx.fillText(pt.name, px + 7, py + 4);
        }
      });
    }

    const placedLabelRects = [];
    const drawPillLabel = (text, px, py, borderColor) => {
      ctx.save();
      ctx.font = 'bold 12px "Microsoft YaHei", sans-serif';
      const tw = ctx.measureText(text).width;
      const pw = tw + 12;
      const ph = 20;
      let lx = Math.min(w - pw - 6, Math.max(6, px + 10));
      let ly = Math.min(h - ph - 6, Math.max(6, py - ph / 2));
      for (let attempt = 0; attempt < 6; attempt += 1) {
        const hit = placedLabelRects.some((r) => !(lx + pw + 3 < r.x || lx > r.x + r.w + 3 || ly + ph + 3 < r.y || ly > r.y + r.h + 3));
        if (!hit) break;
        ly = Math.min(h - ph - 6, ly + (attempt % 2 === 0 ? (ph + 4) : -(ph + 4) * (attempt + 1)));
      }
      placedLabelRects.push({ x: lx, y: ly, w: pw, h: ph });
      ctx.fillStyle = 'rgba(255, 255, 255, 0.92)';
      ctx.strokeStyle = borderColor;
      ctx.lineWidth = 1;
      ctx.fillRect(lx, ly, pw, ph);
      ctx.strokeRect(lx, ly, pw, ph);
      ctx.fillStyle = '#0f172a';
      ctx.fillText(text, lx + 6, ly + 14);
      ctx.restore();
    };

    Object.values(activeLocs).forEach((loc) => {
      const [px, py] = cellCenter(loc.col, loc.row);
      const isPickup = loc.loc_id === 'STORE' || loc.loc_id === 'DEPOT' || loc.kind === 'access_point';
      ctx.fillStyle = isPickup ? '#0f766e' : '#1d4ed8';
      ctx.strokeStyle = '#ffffff';
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(px, py, Math.max(5, Math.min(9, s * 0.85)), 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      if ($('mapLayerLabels').checked) {
        drawPillLabel(`${loc.name} (${loc.col},${loc.row})`, px, py, isPickup ? '#99f6e4' : '#bfdbfe');
      }
    });

    vehicleMapPositions(currentTime).forEach((veh) => {
      const [px, py] = cellCenter(veh.col, veh.row);
      ctx.save();
      ctx.fillStyle = veh.color;
      ctx.strokeStyle = '#ffffff';
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(px, py, Math.max(6, Math.min(11, s * 0.95)), 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      if (veh.activeAid) {
        ctx.strokeStyle = 'rgba(31, 94, 255, 0.35)';
        ctx.lineWidth = 4;
        ctx.beginPath();
        ctx.arc(px, py, Math.max(10, Math.min(16, s * 1.4)), 0, Math.PI * 2);
        ctx.stroke();
      }
      ctx.font = 'bold 12px Consolas, "Microsoft YaHei", sans-serif';
      const tw = ctx.measureText(veh.label).width;
      const bw = tw + 12;
      const bh = 20;
      const bx = Math.min(w - bw - 6, Math.max(6, px - bw - 12 > 6 ? px - bw - 12 : px + 12));
      const by = Math.min(h - bh - 6, Math.max(6, py - bh - 10));
      ctx.fillStyle = 'rgba(15, 23, 42, 0.90)';
      ctx.fillRect(bx, by, bw, bh);
      ctx.fillStyle = '#ffffff';
      ctx.fillText(veh.label, bx + 6, by + 14);
      ctx.restore();
    });
  }

  function escHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function taskDisplayLabel(taskId) {
    if (!taskId) return '—';
    const sidecarTasks = loadedProvenance?.sidecar?.tasks || loadedProvenance?.sidecar?.task_sources || [];
    if (Array.isArray(sidecarTasks)) {
      const hit = sidecarTasks.find((t) => t && (t.task_id === taskId || t.id === taskId));
      if (hit) {
        const pname = hit.process_name || hit.name || '';
        const parts = [pname, hit.car_label, hit.hour_label].filter(Boolean);
        if (parts.length) return `${parts.join(' · ')} (${taskId})`;
      }
    }
    return taskId;
  }

  function formatOutboundBomItem(item) {
    if (item === null || item === undefined) return '';
    if (typeof item === 'string') return item.trim();
    if (typeof item === 'object') {
      const name = String(item.name || item.code || '未命名物料').trim();
      const code = item.code && item.name ? ` (${String(item.code).trim()})` : '';
      const qty = item.qty !== undefined && item.qty !== null && String(item.qty).trim() !== ''
        ? String(item.qty).trim() : '数量待核';
      const unit = item.unit ? ` ${String(item.unit).trim()}` : ' [缺单位]';
      return `${name}${code} × ${qty}${unit}`;
    }
    return String(item);
  }

  function renderSnapshotTasks() {
    const det = $('snapshotTasksDetails');
    const sum = $('snapshotTasksSummary');
    const body = $('snapshotTasksBody');
    if (!det || !body) return;
    const tasks = loadedProvenance?.sidecar?.tasks;
    if (!Array.isArray(tasks) || !tasks.length) {
      det.hidden = true;
      body.innerHTML = '';
      return;
    }
    det.hidden = false;
    const skipped = loadedProvenance?.sidecar?.skipped_vendor_events || [];
    if (sum) {
      sum.textContent = `配送任务明细与计划配送物料清单（${tasks.length} 单`
        + (skipped.length ? ` · 已按规则跳过厂家自带不出库 ${skipped.length} 项` : '')
        + '）';
    }
    const rowsHtml = tasks.map((t) => {
      const formattedItems = (t.outbound_bom_preview || []).map(formatOutboundBomItem).filter(Boolean);
      const matList = formattedItems.join('；') || '—';
      const flags = [];
      if (t.delete_included_count) flags.push(`含删除照常发料×${t.delete_included_count}`);
      if (t.vendor_excluded_count) flags.push(`已排除厂家自带×${t.vendor_excluded_count}`);
      if (Array.isArray(t.merged_bom_packages) && t.merged_bom_packages.length) {
        flags.push(`并入包:${t.merged_bom_packages.join('、')}`);
      }
      return `<tr>
        <td><code>${escHtml(t.task_id || t.id || '')}</code></td>
        <td><b>${escHtml(t.process_name || '')}</b></td>
        <td>${escHtml(t.car_label || '—')}</td>
        <td>${escHtml(t.hour_label || '—')} [${Number(t.release_s || 0)}~${Number(t.due_s || 0)}s]</td>
        <td>${escHtml(t.delivery_name || t.delivery_id || '—')}</td>
        <td>${escHtml(t.tier_label || t.tier_key || '—')} · ${Number(t.cargo_mass_kg || 0)} kg</td>
        <td>${escHtml(matList)}${flags.length ? `<br><small>${escHtml(flags.join(' · '))}</small>` : ''}</td>
      </tr>`;
    }).join('');
    body.innerHTML = `<table>
      <thead><tr><th>任务ID</th><th>工序名称</th><th>车厢</th><th>小时窗</th><th>目标接驳点</th><th>分级/载荷</th><th>计划配送物料明细与备注</th></tr></thead>
      <tbody>${rowsHtml}</tbody>
    </table>`;
  }

  function renderCaseOptions(preferredCaseId = '') {
    const sel = $('caseSelect');
    const prev = preferredCaseId || sel.value || '';
    const delivery = allCases.filter((c) => c.source === 'delivery_snapshot');
    const saved = allCases.filter((c) => c.source === 'saved_replay');
    const benchmarks = allCases.filter((c) => c.source !== 'delivery_snapshot' && c.source !== 'saved_replay');

    const benchCheck = $('showBenchmarksCheck');
    const benchLabel = $('showBenchmarksLabel');
    if (benchLabel) {
      benchLabel.textContent = benchmarks.length
        ? `显示内置基准测试案例 (L1/L2, ${benchmarks.length})`
        : '显示内置基准测试案例 (L1/L2)';
    }
    if (benchCheck) {
      if (prev && benchmarks.some((c) => c.case_id === prev)) {
        benchCheck.checked = true;
      } else if (!delivery.length && !saved.length && benchmarks.length) {
        benchCheck.checked = true;
      }
    }

    const showBench = Boolean(benchCheck?.checked);
    const groups = [];
    if (delivery.length) {
      groups.push(
        `<optgroup label="来自计划与BOM导入（本次会话 · ${delivery.length}）">`
        + delivery.map((c) => `<option value="${escHtml(c.case_id)}">${escHtml(c.label)}</option>`).join('')
        + '</optgroup>'
      );
    }
    if (saved.length) {
      groups.push(
        `<optgroup label="已保存可视化回放 (${saved.length})">`
        + saved.map((c) => `<option value="${escHtml(c.case_id)}">${escHtml(c.label)}</option>`).join('')
        + '</optgroup>'
      );
    }
    if (showBench && benchmarks.length) {
      groups.push(
        `<optgroup label="内置 L1/L2 基准测试案例 (${benchmarks.length})">`
        + benchmarks.map((c) => `<option value="${escHtml(c.case_id)}">${escHtml(c.label)}</option>`).join('')
        + '</optgroup>'
      );
    }
    if (!groups.length) {
      sel.innerHTML = '<option value="">暂无可用案例（请先从计划与BOM导入生成快照，或勾选内置基准案例）</option>';
      return;
    }
    sel.innerHTML = groups.join('');
    if (prev && Array.from(sel.options).some((opt) => opt.value === prev)) {
      sel.value = prev;
    }
  }

  function renderSnapshotSummary() {
    if (!loadedCase) return;
    const snap = loadedCase.snapshot;
    const prov = loadedProvenance;
    const provTag = prov?.plan_sheet
      ? ` · ${prov.plan_sheet}${Array.isArray(prov.days) && prov.days.length ? ' 块' + prov.days.join(',') : ''}`
      : '';
    $('kpiSource').textContent = `${snap.scenario_kind} (${snap.problem_id}${provTag})`;
    $('kpiScale').textContent = `${snap.tasks.length} 单 / ${snap.vehicles.length} 车 / ${snap.carrier_tools.length} 工装`;
    $('kpiStatus').textContent = '待求解';
    $('kpiAudit').textContent = '待求解';
    $('kpiMakespan').textContent = '—';
    $('kpiDistance').textContent = '—';
    const summaryObj = {
      problem_id: snap.problem_id,
      input_hash: snap.input_hash,
      scenario_kind: snap.scenario_kind,
      active_rules: snap.active_rules,
      units: snap.units,
      objectives: snap.objectives,
    };
    if (prov) {
      summaryObj.delivery_provenance = {
        source_mode: prov.source_mode,
        case_id: prov.case_id,
        plan_sheet: prov.plan_sheet,
        days: prov.days,
        candidate_count: prov.candidate_count,
        map_binding: prov.map_binding || null,
        built_at: prov.built_at,
        sidecar: prov.sidecar || null,
      };
    }
    $('scopeBody').textContent = JSON.stringify(summaryObj, null, 2);
    renderSnapshotTasks();
  }

  function renderSolveResult() {
    if (!solveResult) return;
    const st = solveResult.status;
    const valid = Boolean(solveResult.independent_validation?.valid);
    const obj = solveResult.objective || {};
    const tone = (st === 'PROVEN_OPTIMAL' || st === 'FEASIBLE') && valid ? 'ok' : (st === 'UNKNOWN_DEPENDENT' || st === 'NO_SOLUTION_WITHIN_BUDGET' ? 'warn' : 'err');

    setGlobalBadge(`${st}`, tone);
    setStatus(
      `求解完成（${solveResult.engine?.name || ''}，耗时 ${Number(solveResult.elapsed_s || 0).toFixed(3)}s）：状态=${st}，独立验算=${valid ? '通过' : '未通过'}。` +
      (solveResult.delivery_summary ? ` ${solveResult.delivery_summary.order_count} 单 / ${solveResult.delivery_summary.trip_count} 趟，其中 ${solveResult.delivery_summary.consolidated_trip_count} 趟拼载。` : ''),
      tone
    );

    $('kpiStatus').textContent = st;
    $('kpiAudit').textContent = valid ? '通过 (float64)' : `未通过 (${(solveResult.independent_validation?.violations || []).length} 项)`;
    $('kpiMakespan').textContent = obj.makespan_unload_end !== undefined ? `${Number(obj.makespan_unload_end).toFixed(2)} s` : '—';
    $('kpiDistance').textContent = obj.total_distance_m !== undefined
      ? `${Number(obj.total_distance_m).toFixed(1)} m / 空驶 ${Number(obj.empty_distance_m || 0).toFixed(1)} m`
      : '—';

    const solveScopeObj = {
      status: st,
      scope: solveResult.scope,
      layer_reports: solveResult.layer_reports,
      independent_validation: solveResult.independent_validation,
      unknown_blockers: solveResult.unknown_blockers,
      unsupported_rules: solveResult.unsupported_rules,
      diagnostics: solveResult.diagnostics,
    };
    if (loadedProvenance) {
      solveScopeObj.delivery_provenance = {
        source_mode: loadedProvenance.source_mode,
        case_id: loadedProvenance.case_id,
        plan_sheet: loadedProvenance.plan_sheet,
        days: loadedProvenance.days,
        candidate_count: loadedProvenance.candidate_count,
        map_binding: loadedProvenance.map_binding || null,
        built_at: loadedProvenance.built_at,
      };
    }
    $('scopeBody').textContent = JSON.stringify(solveScopeObj, null, 2);

    const actions = solveResult.actions || [];
    $('actionCountLabel').textContent = `${actions.length} 条动作`;
    maxTime = actions.reduce((acc, a) => Math.max(acc, Number(a.t_end || 0)), 0);
    currentTime = 0;
    $('timeSlider').max = String(Math.max(1, maxTime));
    $('timeSlider').value = '0';

    renderActionTable();
    renderGantt();
    renderAtTime(0);
    fitMapView(true);
    updateButtonStates();
  }

  function renderActionTable() {
    const tbody = $('actionTableBody');
    const actions = solveResult?.actions || [];
    if (!actions.length) {
      tbody.innerHTML = '<tr><td colspan="9" class="empty-cell">暂无动作记录</td></tr>';
      return;
    }
    tbody.innerHTML = actions.map((a) => `
      <tr data-aid="${a.action_id}" data-tstart="${Number(a.t_start)}">
        <td>${a.action_id}</td>
        <td>${a.kind}</td>
        <td>${a.vehicle_id || '—'}</td>
        <td>${escHtml((a.tool_ids || (a.tool_id ? [a.tool_id] : [])).join('、') || '—')}</td>
        <td>${escHtml((a.task_ids || (a.task_id ? [a.task_id] : [])).map(taskDisplayLabel).join('、') || '—')}${a.trip_id ? `<br>${escHtml(a.trip_id)} · 车上 ${Number(a.load_kg).toFixed(1)} kg` : ''}</td>
        <td>${a.from_loc_id} → ${a.to_loc_id}</td>
        <td>${Number(a.t_start).toFixed(2)}</td>
        <td>${Number(a.t_end).toFixed(2)}</td>
        <td>${Number(a.distance_m || 0).toFixed(1)}</td>
      </tr>
    `).join('');
    if (document.body.classList.contains('pv-replay-only')) {
      const headers = tbody.closest('table').tHead.rows[0].cells;
      for (const row of tbody.rows) {
        for (const cell of row.cells) cell.dataset.label = headers[cell.cellIndex].textContent;
      }
    }
  }

  function renderGantt() {
    const wrap = $('ganttContainer');
    const actions = solveResult?.actions || [];
    if (!actions.length || maxTime <= 0) {
      wrap.innerHTML = '<div class="empty-tip">当前结果无可回放的动作时间线。</div>';
      return;
    }
    const lanes = new Map();
    for (const a of actions) {
      const vKey = `车:${a.vehicle_id}`;
      if (!lanes.has(vKey)) lanes.set(vKey, []);
      lanes.get(vKey).push(a);
      for (const toolId of (a.tool_ids || (a.tool_id ? [a.tool_id] : []))) {
        const tKey = `工装:${toolId}`;
        if (!lanes.has(tKey)) lanes.set(tKey, []);
        lanes.get(tKey).push(a);
      }
    }
    const html = [];
    for (const [label, list] of lanes.entries()) {
      const bars = list.map((a) => {
        const left = (Number(a.t_start) / maxTime) * 100;
        const width = Math.max(0.8, ((Number(a.t_end) - Number(a.t_start)) / maxTime) * 100);
        const cls = KIND_CLASS[a.kind] || 'sw-empty';
        const orders = a.task_ids || (a.task_id ? [a.task_id] : []);
        const txt = orders.length ? `${orders.join('、')}:${a.kind}` : `${a.kind}(${a.from_loc_id}→${a.to_loc_id})`;
        return `<div class="gantt-bar ${cls}" style="left:${left.toFixed(3)}%;width:${width.toFixed(3)}%" title="${escHtml(`${a.action_id} ${txt} [${a.t_start}, ${a.t_end})`)}">${escHtml(txt)}</div>`;
      }).join('');
      html.push(`
        <div class="gantt-lane">
          <div class="gantt-label" title="${label}">${label}</div>
          <div class="gantt-track">${bars}<div class="gantt-playhead" style="left:0%"></div></div>
        </div>
      `);
    }
    wrap.innerHTML = html.join('');
  }

  function renderAtTime(t) {
    currentTime = Math.max(0, Math.min(maxTime, t));
    $('clockLabel').textContent = `t = ${currentTime.toFixed(1)} s / ${maxTime.toFixed(1)} s`;
    $('timeSlider').value = String(currentTime);

    const pct = maxTime > 0 ? (currentTime / maxTime) * 100 : 0;
    document.querySelectorAll('.gantt-playhead').forEach((el) => {
      el.style.left = `${pct.toFixed(3)}%`;
    });

    const actions = solveResult?.actions || [];
    const active = actions.filter((a) => Number(a.t_start) <= currentTime + 1e-6 && currentTime < Number(a.t_end) - 1e-6);
    const activeIds = new Set(active.map((a) => a.action_id));
    document.querySelectorAll('#actionTableBody tr[data-aid]').forEach((tr) => {
      tr.classList.toggle('active-row', activeIds.has(tr.dataset.aid));
    });

    if (!active.length) {
      $('activeNowBox').textContent = `t = ${currentTime.toFixed(1)} s：当前无进行中动作。`;
    } else {
      $('activeNowBox').textContent = active.map((a) => {
        const tools = a.tool_ids || (a.tool_id ? [a.tool_id] : []);
        const orders = a.task_ids || (a.task_id ? [a.task_id] : []);
        return `${a.vehicle_id}${tools.length ? '+' + tools.join('+') : ''} 执行 ${a.kind}${orders.length ? '(' + orders.map(taskDisplayLabel).join('、') + ')' : ''} [${a.from_loc_id}→${a.to_loc_id}]${a.load_kg !== undefined ? `，车上 ${Number(a.load_kg).toFixed(1)} kg` : ''}`;
      }).join(' ｜ ');
    }
    renderMapCanvas();
  }

  function mountLoadedCase(loaded, statusText, tone = 'idle') {
    preflightReport = null;
    loadedCase = loaded;
    $('consolidationCheck').checked = loaded.saved_result
      ? Boolean(loaded.snapshot.features?.consolidation) : true;
    loadedMapContext = loaded.map_context || null;
    loadedProvenance = loaded.provenance || null;
    const options=loadedProvenance?.solver;
    if(options){
      $('engineSelect').value=options.engine||'ortools_cpsat';
      $('timeLimitInput').value=options.time_limit_s||6;
      $('useHintCheck').checked=options.use_greedy_hint!==false;
      if(options.engine==='greedy_baseline') $('consolidationCheck').checked=false;
    }
    solveResult = loaded.saved_result || null;
    maxTime = 0;
    currentTime = 0;
    hideMapPointMatch();
    if ($('plantMapSelect')) {
      const targetMapPath = loadedMapContext?.layout_path || defaultPlantMapPath || '';
      if (targetMapPath) {
        renderPlantMapOptions(targetMapPath);
      }
    }
    if ($('plantMapModeSelect')) {
      $('plantMapModeSelect').value = loadedMapContext?.routing_mode || 'planned_roads';
    }
    if (loaded.case_id) {
      renderCaseOptions(loaded.case_id);
    }
    const replayInput = $('replayNameInput');
    if (replayInput && (!replayInput.value.trim() || replayInput.value.trim() === autoReplayName)) {
      if (loadedProvenance?.plan_sheet) {
        const dayPart = Array.isArray(loadedProvenance.days) && loadedProvenance.days.length
          ? `_块${loadedProvenance.days.join('-')}`
          : '';
        autoReplayName = `${loadedProvenance.plan_sheet}${dayPart}_求解回放`;
        replayInput.value = autoReplayName;
      } else {
        autoReplayName = '';
      }
    }
    setGlobalBadge(
      solveResult ? `已载入回放 (${loaded.scenario_kind})` : `已载入 (${loaded.scenario_kind})`,
      solveResult ? 'ok' : tone
    );
    setStatus(statusText, tone === 'ok' || solveResult ? 'ok' : '');
    renderSnapshotSummary();
    updateMapHeader();
    if (solveResult) {
      renderSolveResult();
    } else {
      $('actionCountLabel').textContent = '0 条动作';
      renderActionTable();
      renderGantt();
      fitMapView(true);
      updateButtonStates();
    }
    refreshPreflight();
  }

  function renderPlantMapOptions(preferredPath = '') {
    const sel = $('plantMapSelect');
    if (!sel) return;
    const all = allPlantMaps || [];
    const curPath = preferredPath || sel.value || defaultPlantMapPath || '';
    const workspace = all.filter((m) => m.category !== 'archive');
    const archive = all.filter((m) => m.category === 'archive');

    const toggle = $('plantShowArchiveMaps');
    const lbl = $('plantShowArchiveMapsLabel');
    if (lbl) {
      lbl.textContent = archive.length ? `历史图 (${archive.length})` : '历史图';
    }
    if (toggle) {
      toggle.disabled = archive.length === 0;
      if (curPath && archive.some((m) => m.path === curPath)) {
        toggle.checked = true;
      }
    }

    const showArchive = Boolean(toggle?.checked) || workspace.length === 0;
    visiblePlantMaps = showArchive ? workspace.concat(archive) : workspace;
    if (!visiblePlantMaps.length) {
      sel.innerHTML = '<option value="">projects/ 下未发现可用地图</option>';
      updateButtonStates();
      return;
    }

    const groups = [];
    if (workspace.length) {
      groups.push(
        `<optgroup label="常用工作地图 (${workspace.length})">`
        + workspace.map((m) => `<option value="${escHtml(m.path)}">${escHtml(m.name)} · ${escHtml(m.path)}</option>`).join('')
        + '</optgroup>'
      );
    }
    if (showArchive && archive.length) {
      groups.push(
        `<optgroup label="历史验收 / 测试图 (${archive.length})">`
        + archive.map((m) => `<option value="${escHtml(m.path)}">${escHtml(m.name)} · ${escHtml(m.path)}</option>`).join('')
        + '</optgroup>'
      );
    }
    sel.innerHTML = groups.join('');
    if (curPath && visiblePlantMaps.some((m) => m.path === curPath)) {
      sel.value = curPath;
    } else if (defaultPlantMapPath && visiblePlantMaps.some((m) => m.path === defaultPlantMapPath)) {
      sel.value = defaultPlantMapPath;
    } else {
      sel.value = visiblePlantMaps[0].path;
    }
    updateButtonStates();
  }

  async function refreshPlantMaps(preferredPath = '') {
    let data;
    try {
      data = await apiGet('/api/plant/maps');
    } catch (err) {
      plantMapsError = err.status === 404
        ? '当前服务尚未加载地图选择接口。请先保存导入工作台草稿和场地图纸，再重新启动物流规划系统并刷新页面。'
        : `读取厂房底图列表失败：${err.message}。请点击「刷新底图」重试。`;
      allPlantMaps = [];
      visiblePlantMaps = [];
      $('plantMapSelect').innerHTML = '<option value="">地图列表读取失败，请查看下方提示</option>';
      updateButtonStates();
      throw err;
    }
    plantMapsError = '';
    allPlantMaps = data.map_projects || [];
    defaultPlantMapPath = data.default_map_path || '';
    const targetPath = preferredPath || loadedMapContext?.layout_path || defaultPlantMapPath;
    renderPlantMapOptions(targetPath);
    return allPlantMaps;
  }

  function hideMapPointMatch() {
    pendingMapMatch = null;
    const box = $('mapPointMatchBox');
    const list = $('mapPointMatchList');
    if (box) box.hidden = true;
    if (list) list.innerHTML = '';
    if ($('applyMapMappingBtn')) $('applyMapMappingBtn').disabled = true;
  }

  function syncMapPointMatchButton() {
    const btn = $('applyMapMappingBtn');
    const list = $('mapPointMatchList');
    if (!btn || !list) return;
    const selects = Array.from(list.querySelectorAll('select[data-loc-id]'));
    btn.disabled = selects.length === 0 || selects.some((sel) => !sel.value.trim());
  }

  function renderMapPointMatch(res) {
    const box = $('mapPointMatchBox');
    const list = $('mapPointMatchList');
    const title = $('mapPointMatchTitle');
    if (!box || !list) return;
    pendingMapMatch = {
      map_path: res.layout_path,
      routing_mode: res.routing_mode,
    };
    const pts = res.available_points || [];
    const unmatched = res.unmatched_locations || [];
    if (title) {
      title.textContent = `地图「${res.layout_name}」中有 ${unmatched.length} 个案例点位未找到同名接入点，请手动指定对应点位后点击「确认点位并绑定」：`;
    }
    const optsHtml = ['<option value="">请选择地图点位…</option>']
      .concat(pts.map((pt) => `<option value="${escHtml(pt.name)}">${escHtml(pt.name)} (${pt.col},${pt.row})</option>`))
      .join('');
    list.innerHTML = unmatched.map((u) => `
      <label class="map-point-match-row">
        <span>案例点位 <code>${escHtml(u.loc_id)}</code>（${escHtml(u.name)}）</span>
        <select data-loc-id="${escHtml(u.loc_id)}" aria-label="${escHtml(u.loc_id)} 对应地图点位">${optsHtml}</select>
      </label>
    `).join('');
    list.querySelectorAll('select[data-loc-id]').forEach((sel) => {
      sel.addEventListener('change', syncMapPointMatchButton);
    });
    box.hidden = false;
    syncMapPointMatchButton();
  }

  async function bindSelectedMap(locationMapping = null) {
    if (!loadedCase) return;
    const mapPath = $('plantMapSelect')?.value || '';
    if (!mapPath) {
      setStatus('请先在「回放底图」下拉框中选择一个地图项目。', 'warn');
      return;
    }
    const routingMode = $('plantMapModeSelect')?.value || 'planned_roads';
    $('bindMapBtn').disabled = true;
    if ($('applyMapMappingBtn')) $('applyMapMappingBtn').disabled = true;
    setStatus('正在按所选厂房底图只读计算四邻接绕障轨迹…');
    try {
      const payload = {
        problem_id: loadedCase.problem_id,
        input_hash: loadedCase.input_hash,
        map_path: mapPath,
        routing_mode: routingMode,
        apply_routing: true,
        speed_mps: Number(loadedMapContext?.speed_mps || 1.5),
      };
      if (locationMapping && Object.keys(locationMapping).length) {
        payload.location_mapping = locationMapping;
      }
      const res = await apiPost('/api/plant/bind_map', payload);
      if (res.bound && res.map_context) {
        stopReplay();
        if (res.configured_case) {
          mountLoadedCase(res.configured_case, '已应用地图道路，请重新运行求解。', 'idle');
        }
        loadedMapContext = res.map_context;
        loadedCase.map_context = res.map_context;
        hideMapPointMatch();
        updateMapHeader();
        fitMapView(true);
        const warnText = (res.map_context.warnings || []).join('；');
        setStatus(
          `已绑定回放底图「${res.map_context.layout_name}」（${res.map_context.routing_mode_label}）`
          + (warnText ? `。${warnText}` : '；已更新行驶距离与时间，请重新运行求解。'),
          res.map_context.routing_mode === 'avoid_walls_only' ? 'warn' : 'ok'
        );
      } else if (res.needs_mapping) {
        renderMapPointMatch(res);
        setStatus(`${res.reason} 请在下方选择对应点位并点「确认点位并绑定」。`, 'warn');
      } else {
        hideMapPointMatch();
        setStatus(`底图未连通（${res.routing_mode_label || routingMode}）：${res.reason || '路径不可达'}。可切换为「避墙估算预览」或更换底图重试。`, 'warn');
      }
    } catch (err) {
      setStatus(`绑定底图失败：${err.message}`, 'err');
    } finally {
      updateButtonStates();
      syncMapPointMatchButton();
    }
  }

  async function refreshCaseList(preferredCaseId = '') {
    const data = await apiGet('/api/plant/cases');
    allCases = data.cases || [];
    renderCaseOptions(preferredCaseId);
    return allCases;
  }

  async function loadDeliverySnapshotById(id, { fromFallback = false } = {}) {
    try {
      setStatus('正在只读载入计划与BOM工作台生成的求解快照…');
      let loaded;
      const cid = `delivery:${id}`;
      if (allCases.some((c) => c.case_id === cid)) {
        loaded = await apiPost('/api/plant/load_case', { case_id: cid });
      } else {
        const record = await apiGet(`/api/delivery/snapshot?snapshot_id=${encodeURIComponent(id)}`);
        loaded = await apiPost('/api/plant/load_case', {
          snapshot: record.snapshot,
          map_context: record.map_context || null,
          provenance: record.provenance || null,
        });
        await refreshCaseList(cid);
        loaded.case_id = cid;
      }
      sessionStorage.setItem('delivery_last_snapshot_id', id);
      const prov = loaded.provenance || {};
      const provInfo = prov.plan_sheet
        ? `（来源：${prov.plan_sheet}${Array.isArray(prov.days) && prov.days.length ? ' · 块 ' + prov.days.join(',') : ''}）`
        : '';
      const mapInfo = loaded.map_context ? '，已绑定厂房底图' : '，未绑定厂房底图';
      const prefix = fromFallback ? '已自动接续本次会话最新 BOM 快照 ' : '已从计划导入工作台载入快照 ';
      mountLoadedCase(
        loaded,
        `${prefix}${loaded.problem_id}${provInfo}${mapInfo}（input_hash=${loaded.input_hash.slice(0, 12)}）。下一步请点击「运行求解」生成只读排班方案。`,
        'ok'
      );
      return true;
    } catch (err) {
      if (!fromFallback) {
        setStatus(`载入配送快照失败：${err.message}（可在上方案例列表重新选择，或返回计划与BOM导入重新生成）`, 'err');
        setGlobalBadge('快照载入失败', 'err');
      }
      return false;
    }
  }

  async function init() {
    try {
      await refreshCaseList();
    } catch (err) {
      setStatus(`读取案例清单失败：${err.message}`, 'err');
    }
    try {
      await refreshPlantMaps();
    } catch (err) {
      if ($('mapBindHint')) {
        $('mapBindHint').textContent = `读取厂房底图列表失败：${err.message}`;
      }
    }
    updateMapHeader();
    updateButtonStates();
    const params = new URLSearchParams(window.location.search);
    const replayName = params.get('replay');
    if (replayName) {
      const replayId = 'saved:' + replayName;
      if (allCases.some((c) => c.case_id === replayId)) {
        renderCaseOptions(replayId);
        $('loadCaseBtn').click();
        return;
      }
      setStatus(`未找到链接指定的已保存回放「${replayName}」；可能已删除，请回到“物流规划”的最近工作重新选择。`, 'err');
      return;
    }
    const snapId = params.get('delivery_snapshot');
    if (snapId) {
      await loadDeliverySnapshotById(snapId);
      return;
    }
    const urlCaseId = params.get('case_id');
    if (urlCaseId) {
      if (allCases.some((c) => c.case_id === urlCaseId)) {
        renderCaseOptions(urlCaseId);
        $('loadCaseBtn').click();
        return;
      }
      if (/^(run|delivery|saved):/i.test(urlCaseId)) {
        try {
          setStatus('正在只读载入指定求解方案…');
          const loaded = await apiPost('/api/plant/load_case', { case_id: urlCaseId });
          mountLoadedCase(loaded, `已只读载入方案 ${loaded.problem_id}，可直接播放轨迹回放。`, loaded.saved_result ? 'ok' : 'idle');
        } catch (err) {
          setStatus(`载入方案失败：${err.message}`, 'err');
        }
        return;
      }
    }
    const lastSnapId = sessionStorage.getItem('delivery_last_snapshot_id');
    if (lastSnapId && allCases.some((c) => c.case_id === `delivery:${lastSnapId}`)) {
      await loadDeliverySnapshotById(lastSnapId, { fromFallback: true });
    }
  }

  if ($('refreshCasesBtn')) {
    $('refreshCasesBtn').addEventListener('click', async () => {
      try {
        const cur = $('caseSelect').value;
        await refreshCaseList(cur);
        const delCount = allCases.filter((c) => c.source === 'delivery_snapshot').length;
        const savedCount = allCases.filter((c) => c.source === 'saved_replay').length;
        setStatus(`案例清单已刷新：BOM 快照 ${delCount} 份、已保存回放 ${savedCount} 份。`);
      } catch (err) {
        setStatus(`刷新案例清单失败：${err.message}`, 'err');
      }
    });
  }
  if ($('showBenchmarksCheck')) {
    $('showBenchmarksCheck').addEventListener('change', () => renderCaseOptions());
  }

  $('loadCaseBtn').addEventListener('click', async () => {
    const cid = $('caseSelect').value;
    if (!cid) return;
    stopReplay();
    try {
      setStatus('正在只读载入案例快照…');
      const loaded = await apiPost('/api/plant/load_case', { case_id: cid });
      const msg = loaded.saved_result
        ? `已只读载入已保存可视化 ${loaded.problem_id}，可直接点击「▶ 播放」或「运行求解」重算。`
        : `已只读载入案例 ${loaded.problem_id}（input_hash=${loaded.input_hash.slice(0, 12)}）。下一步请点击「运行求解」。`;
      mountLoadedCase(loaded, msg, loaded.saved_result ? 'ok' : 'idle');
    } catch (err) {
      setStatus(`载入案例失败：${err.message}`, 'err');
    }
  });

  $('importJsonBtn').addEventListener('click', () => $('snapshotFileInput').click());
  $('snapshotFileInput').addEventListener('change', async (ev) => {
    const file = ev.target.files?.[0];
    if (!file) return;
    stopReplay();
    try {
      const raw = JSON.parse(await file.text());
      const loaded = await apiPost('/api/plant/load_case', {
        snapshot: raw.snapshot || raw,
        map_context: raw.map_context || null,
        provenance: raw.provenance || null,
      });
      if (raw.solve_result) loaded.saved_result = raw.solve_result;
      mountLoadedCase(loaded, `已导入本地快照 ${loaded.problem_id}。`, loaded.saved_result ? 'ok' : 'idle');
    } catch (err) {
      setStatus(`导入快照失败：${err.message}`, 'err');
    } finally {
      ev.target.value = '';
    }
  });

  $('engineSelect').addEventListener('change', () => {
    const baseline = $('engineSelect').value === 'greedy_baseline';
    $('consolidationCheck').disabled = baseline;
    $('consolidationHint').textContent = baseline
      ? '贪心基线按单单配送，用于与拼载方案对照；切回 CP-SAT 后可启用多单拼载。'
      : '拼载会联合搜索装卸与送货顺序，逐单核对交期及合计载荷；结果为独立验算的可行方案。';
  });

  $('solveBtn').addEventListener('click', async () => {
    if (!loadedCase || solving) return;
    solving = true;
    stopReplay();
    $('solveBtn').disabled = true;
    setStatus('正在运行求解与原单位 float64 独立验算…');
    try {
      if (!await refreshPreflight()) return;
      const allowConsolidation = $('engineSelect').value !== 'greedy_baseline' && $('consolidationCheck').checked;
      const returnToStore = $('returnToStoreCheck').checked;
      const pickups = [...new Set((loadedCase.snapshot.tasks || []).map((task) => task.orig_id))];
      if (returnToStore && pickups.length !== 1) throw new Error('当前案例包含多个发料点，请先取消统一回发料点，按案例原有归位规则求解。');
      const storeId = pickups[0];
      const changeReturn = returnToStore && loadedCase.snapshot.vehicles.some((v) => v.terminal_policy !== 'return_loc' || v.return_loc_id !== storeId);
      if (changeReturn || Boolean(loadedCase.snapshot.features?.consolidation) !== allowConsolidation) {
        const snapshot = JSON.parse(JSON.stringify(loadedCase.snapshot));
        if (returnToStore) {
          snapshot.vehicles.forEach((v) => { v.terminal_policy = 'return_loc'; v.return_loc_id = storeId; });
        }
        snapshot.features = { ...(snapshot.features || {}), consolidation: allowConsolidation };
        delete snapshot.input_hash;
        delete snapshot.problem_id;
        const configured = await apiPost('/api/plant/load_case', {
          snapshot, map_context: loadedMapContext, provenance: loadedProvenance,
        });
        loadedCase = configured;
        renderSnapshotSummary();
      }
      if (!await refreshPreflight()) return;
      solveResult = await apiPost('/api/plant/solve', {
        problem_id: loadedCase.problem_id,
        input_hash: loadedCase.input_hash,
        engine: $('engineSelect').value,
        time_limit_s: Number($('timeLimitInput').value || 6),
        num_workers: loadedProvenance?.solver?.num_workers||4,
        use_greedy_hint: $('useHintCheck').checked,
      });
      renderSolveResult();
    } catch (err) {
      setStatus(`求解失败：${err.message}`, 'err');
    } finally {
      solving = false;
      updateButtonStates();
    }
  });

  $('preflightBtn').onclick = refreshPreflight;
  for (const id of ['engineSelect', 'timeLimitInput', 'useHintCheck', 'consolidationCheck', 'returnToStoreCheck']) {
    $(id).addEventListener('change', refreshPreflight);
    $(id).addEventListener('input', () => { preflightReport = null; updateButtonStates(); });
  }

  $('exportResultBtn').addEventListener('click', () => {
    if (!solveResult) return;
    const blob = new Blob([JSON.stringify(solveResult, null, 2)], { type: 'application/json;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `plant_result_${solveResult.problem_id}_${solveResult.run_id.slice(0, 8)}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
  });

  $('saveReplayBtn').addEventListener('click', async () => {
    if (!solveResult || !loadedCase) return;
    const rawName = $('replayNameInput').value.trim() || `${loadedCase.problem_id}_回放`;
    $('saveReplayBtn').disabled = true;
    setStatus('正在将可视化回放保存至数据库…');
    try {
      const saved = await apiPost('/api/plant/save_replay', {
        name: rawName,
        run_id: solveResult.run_id,
        map_context: loadedMapContext || null,
        provenance: loadedProvenance || null,
      });
      await refreshCaseList(saved.case_id);
      setStatus(`可视化回放已保存至 ${saved.saved_path}，已同步加入顶部案例下拉框。`, 'ok');
    } catch (err) {
      setStatus(`保存可视化回放失败：${err.message}`, 'err');
    } finally {
      updateButtonStates();
    }
  });

  $('mapExportPngBtn').addEventListener('click', () => {
    if (!loadedMapContext) return;
    const src = $('plantMapCanvas');
    const out = document.createElement('canvas');
    out.width = src.width;
    out.height = src.height;
    const octx = out.getContext('2d');
    octx.fillStyle = '#ffffff';
    octx.fillRect(0, 0, out.width, out.height);
    octx.drawImage(src, 0, 0);
    const a = document.createElement('a');
    a.href = out.toDataURL('image/png');
    a.download = `plant_map_${loadedCase?.problem_id || 'replay'}.png`;
    a.click();
  });

  $('timeSlider').addEventListener('input', (ev) => {
    stopReplay();
    renderAtTime(Number(ev.target.value));
  });

  $('stepBackBtn').addEventListener('click', () => {
    stopReplay();
    const step = Math.max(1, maxTime / 20);
    renderAtTime(currentTime - step);
  });

  $('stepFwdBtn').addEventListener('click', () => {
    stopReplay();
    const step = Math.max(1, maxTime / 20);
    renderAtTime(currentTime + step);
  });

  $('resetBtn').addEventListener('click', () => {
    stopReplay();
    renderAtTime(0);
  });

  $('playBtn').addEventListener('click', () => {
    if (playTimer) {
      stopReplay();
      return;
    }
    if (currentTime >= maxTime) currentTime = 0;
    $('playBtn').textContent = '⏸ 暂停';
    const tickMs = 60;
    playTimer = setInterval(() => {
      const dt = maxTime * tickMs / (1000 * Number($('playDuration').value));
      if (currentTime + dt >= maxTime) {
        renderAtTime(maxTime);
        stopReplay();
      } else {
        renderAtTime(currentTime + dt);
      }
    }, tickMs);
  });

  $('actionTableBody').addEventListener('click', (ev) => {
    const tr = ev.target.closest('tr[data-aid]');
    if (!tr || !solveResult) return;
    stopReplay();
    renderAtTime(Number(tr.dataset.tstart || 0));
  });

  $('mapFitFocusBtn').addEventListener('click', () => fitMapView(true));
  $('mapFitAllBtn').addEventListener('click', () => fitMapView(false));
  if ($('bindMapBtn')) {
    $('bindMapBtn').addEventListener('click', () => bindSelectedMap());
  }
  if ($('refreshPlantMapsBtn')) {
    $('refreshPlantMapsBtn').addEventListener('click', async () => {
      try {
        const cur = $('plantMapSelect')?.value || '';
        await refreshPlantMaps(cur);
        setStatus(`底图列表已刷新，共 ${allPlantMaps.length} 个可用布局。`);
      } catch (err) {
        setStatus(`刷新底图列表失败：${err.message}`, 'err');
      }
    });
  }
  if ($('plantShowArchiveMaps')) {
    $('plantShowArchiveMaps').addEventListener('change', () => renderPlantMapOptions());
  }
  if ($('plantMapSelect')) {
    $('plantMapSelect').addEventListener('change', () => {
      hideMapPointMatch();
      updateButtonStates();
    });
  }
  if ($('plantMapModeSelect')) {
    $('plantMapModeSelect').addEventListener('change', () => {
      if (pendingMapMatch && $('plantMapSelect')?.value === pendingMapMatch.map_path) {
        pendingMapMatch.routing_mode = $('plantMapModeSelect').value;
      }
    });
  }
  if ($('applyMapMappingBtn')) {
    $('applyMapMappingBtn').addEventListener('click', () => {
      const mapping = {};
      document.querySelectorAll('#mapPointMatchList select[data-loc-id]').forEach((sel) => {
        const lid = sel.dataset.locId;
        const val = sel.value.trim();
        if (lid && val) mapping[lid] = val;
      });
      bindSelectedMap(mapping);
    });
  }
  if ($('cancelMapMappingBtn')) {
    $('cancelMapMappingBtn').addEventListener('click', () => {
      hideMapPointMatch();
      updateButtonStates();
    });
  }
  $('mapZoomInBtn').addEventListener('click', () => {
    const { w, h } = mapCanvasSize();
    const factor = 1.25;
    mapView.offsetX = w / 2 - (w / 2 - mapView.offsetX) * factor;
    mapView.offsetY = h / 2 - (h / 2 - mapView.offsetY) * factor;
    mapView.scale = Math.min(40, mapView.scale * factor);
    renderMapCanvas();
  });
  $('mapZoomOutBtn').addEventListener('click', () => {
    const { w, h } = mapCanvasSize();
    const factor = 0.8;
    mapView.offsetX = w / 2 - (w / 2 - mapView.offsetX) * factor;
    mapView.offsetY = h / 2 - (h / 2 - mapView.offsetY) * factor;
    mapView.scale = Math.max(0.8, mapView.scale * factor);
    renderMapCanvas();
  });
  for (const id of ['mapLayerWalls', 'mapLayerGround', 'mapLayerLoaded', 'mapLayerEmpty', 'mapLayerLabels', 'mapLayerUnusedPoints']) {
    $(id).addEventListener('change', renderMapCanvas);
  }
  const canvasEl = $('plantMapCanvas');
  canvasEl.addEventListener('wheel', (ev) => {
    if (!loadedMapContext) return;
    if (document.body.classList.contains('pv-replay-only') && !ev.ctrlKey) return;
    ev.preventDefault();
    const rect = canvasEl.getBoundingClientRect();
    const cx = ev.clientX - rect.left;
    const cy = ev.clientY - rect.top;
    const factor = ev.deltaY < 0 ? 1.15 : 0.87;
    const nextScale = Math.max(0.8, Math.min(40, mapView.scale * factor));
    const ratio = nextScale / mapView.scale;
    mapView.offsetX = cx - (cx - mapView.offsetX) * ratio;
    mapView.offsetY = cy - (cy - mapView.offsetY) * ratio;
    mapView.scale = nextScale;
    renderMapCanvas();
  }, { passive: false });
  canvasEl.addEventListener('mousedown', (ev) => {
    if (!loadedMapContext) return;
    mapView.dragging = true;
    mapView.dragStartX = ev.clientX;
    mapView.dragStartY = ev.clientY;
    mapView.dragOrigX = mapView.offsetX;
    mapView.dragOrigY = mapView.offsetY;
    canvasEl.classList.add('dragging');
  });
  window.addEventListener('mousemove', (ev) => {
    if (!mapView.dragging) return;
    mapView.offsetX = mapView.dragOrigX + (ev.clientX - mapView.dragStartX);
    mapView.offsetY = mapView.dragOrigY + (ev.clientY - mapView.dragStartY);
    renderMapCanvas();
  });
  window.addEventListener('mouseup', () => {
    if (!mapView.dragging) return;
    mapView.dragging = false;
    canvasEl.classList.remove('dragging');
  });
  window.addEventListener('resize', () => { if (loadedMapContext) fitMapView(true); });

  init();
})();
