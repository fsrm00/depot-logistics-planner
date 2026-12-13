(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const time = value => Date.parse(`${value}T00:00:00Z`);
  const daysBetween = (a, b) => Math.round((time(b) - time(a)) / 86400000);
  const dateAt = (a, n) => new Date(time(a) + n * 86400000).toISOString().slice(0, 10);
  const labels = {completed:'生产已完成',needs_review:'范围待核对',in_progress:'已有实际记录',planned:'已安排待回顾',unplanned:'尚未安排'};
  let token = '', data = null, vehicles = null, batchIds = {}, seq = 0, controller = null, chosenDay = null;
  function message(text, error = false) { $('progressStatus').textContent = text; $('progressStatus').classList.toggle('vp-error', error); }
  async function load(retried = false) {
    const request = ++seq;
    controller?.abort(); controller = new AbortController();
    data = null; $('progressChart').innerHTML = '<p class="hint" style="padding:12px">正在读取车辆进度…</p>';
    $('progressDayDetail').textContent = ''; message('正在读取数据库中的确认回顾…');
    try {
      if (!token) {
        const response = await fetch('/api/state', {signal:controller.signal});
        if (!response.ok) throw Error('无法建立本机会话');
        token = (await response.json()).token;
      }
      const response = await fetch('/api/completion/vehicle-progress', {method:'POST',signal:controller.signal,
        headers:{'Content-Type':'application/json','X-Editor-Token':token}, body:JSON.stringify({batch_ids:batchIds})});
      if (response.status === 403 && !retried) { token = ''; if (request === seq) return load(true); }
      const value = await response.json();
      if (!response.ok) throw Error(value.issue?.message || value.error || `HTTP ${response.status}`);
      if (request !== seq) return;
      data = value;
      if (vehicles === null) vehicles = new Set(value.rows.map(r => r.train_id));
      renderVehicles(); render();
    } catch (error) {
      if (request !== seq || error.name === 'AbortError') return;
      $('progressChart').innerHTML = '<p class="hint" style="padding:12px">读取未完成，请点击“刷新进度”重试。</p>';
      message(`读取失败：${/fetch|network/i.test(error.message) ? '无法连接本机服务。' : error.message}`, true);
    }
  }
  function renderVehicles() {
    $('progressVehicles').innerHTML = '<legend>同时展示车辆</legend>' + (data.rows.length ?
      data.rows.map(r => `<label><input type="checkbox" data-vp-train="${esc(r.train_id)}" ${vehicles.has(r.train_id)?'checked':''}>${esc(r.train_id)}车</label>`).join('') : '<span class="hint">尚无检修车辆</span>');
  }
  function render() {
    if (!data) return;
    const rows = data.rows.filter(r => vehicles.has(r.train_id));
    const dated = rows.filter(r => r.start_date);
    $('progressBasis').textContent = data.basis;
    $('progressDayDetail').innerHTML = '<p class="hint">选择时间条上的日期，查看该批次当日确认回顾；空白日期不代表未完成。</p>';
    if (!rows.length) {
      $('progressChart').innerHTML = `<p class="hint" style="padding:12px">${data.rows.length ? '请至少选择一辆车。' : '尚无检修车辆；请先在今日安排载入计划。'}</p>`;
      message('当前没有展示车辆。'); return;
    }
    const start = dated.length ? dated.map(r=>r.start_date).sort()[0] : null;
    const end = dated.length ? dated.map(r=>r.end_date).sort().at(-1) : null;
    const count = start ? daysBetween(start, end) + 1 : 1;
    const labelWidth = innerWidth <= 600 ? 136 : 214;
    const cell = $('progressScale').value === 'day' ? 30 : Math.max(2, ($('progressChart').clientWidth - labelWidth - 2) / count);
    const stride = Math.max(1,Math.ceil(42/cell));
    const ticks = Array.from({length:Math.ceil(count/stride)}, (_,index) => {
      const n = index * stride;
      const d = start ? dateAt(start,n) : null;
      const width = Math.min(stride,count-n);
      return `<div class="vp-tick" style="grid-column:${n+1}/span ${width}" title="${d || ''}">${d && (width*cell>=30 || n===0) ? `${d.slice(5)}<span>${n+1}日</span>` : ''}</div>`;
    }).join('');
    const html = rows.map(r => {
      const options = data.batches.filter(b=>b.train_id===r.train_id).map(b => `<option value="${esc(b.batch_id)}" ${b.batch_id===r.batch_id?'selected':''}>${esc(b.label)}</option>`).join('');
      const detail = `${r.completed}/${r.total} 工序车厢${r.unknown_tasks ? ` · ${r.unknown_tasks}道待核对` : ''}`;
      const meta = `<div class="vp-label"><strong>${esc(r.train_id)}车</strong><span class="vp-pct">${r.percent===null?'—':`${r.unknown_tasks?'已核对范围 ':''}${r.percent}%`}</span><small>${esc(detail)}</small><small>${labels[r.status]} · ${r.duration_days}天${r.completed_date?` · 完成${r.completed_date}`:''}</small><select data-vp-batch="${esc(r.train_id)}" aria-label="${esc(r.train_id)}车检修批次">${options}</select></div>`;
      let lane = '<span class="vp-empty-row">尚无生产安排日期</span>';
      if (r.start_date) {
        const offset = daysBetween(start,r.start_date), events = new Map(r.days.map(d=>[d.date,d]));
        lane = `<div class="vp-span" style="grid-column:${offset+1}/span ${r.duration_days}" aria-hidden="true"></div>`;
        for(let n=0;n<r.duration_days;n++) {
          const d=dateAt(r.start_date,n), event=events.get(d), status=event?.production || {};
          const kind=!event?'blank':status.blocked?'blocked':status.completed?'done':'working';
          const title=`${r.train_id}车 ${d}：${event?`当日完成${status.completed}，进行中${status.in_progress}，受阻${status.blocked}；累计完成${event.completed}/${r.total}`:'无确认生产记录'}`;
          lane += `<button type="button" class="vp-day ${kind}" data-vp-date="${d}" data-vp-row="${esc(r.train_id)}" style="grid-column:${offset+n+1}" aria-label="${esc(title)}" title="${esc(title)}" aria-pressed="false">${event && cell>=24 ? status.completed || '·' : ''}</button>`;
        }
      }
      return `<div class="vp-row" data-vehicle="${esc(r.train_id)}">${meta}<div class="vp-lane">${lane}</div></div>`;
    }).join('');
    $('progressChart').innerHTML=`<div class="vp-table" style="--vp-label:${labelWidth}px;--vp-width:${count*cell}px;--vp-days:${count};--vp-cell:${cell}px"><div class="vp-axis"><div class="vp-label">车辆 / 检修批次</div><div class="vp-axis-days">${ticks}</div></div>${html}</div>`;
    message(`${rows.length}辆车${start?` · ${start} 至 ${end} · 共${count}个自然日`:''}。适配模式看全周期，逐日展开便于点选日期。`);
    if (chosenDay) showDay(chosenDay.train,chosenDay.date);
  }
  function showDay(train, date) {
    const row=data?.rows.find(r=>r.train_id===train && vehicles.has(train));
    if (!row) return;
    chosenDay={train,date};
    const event=row.days.find(d=>d.date===date);
    $('progressChart').querySelectorAll('[data-vp-date]').forEach(e=>e.setAttribute('aria-pressed',String(e.dataset.vpRow===train&&e.dataset.vpDate===date)));
    const links=event?.plans.map(p=>`<a href="${esc(p.review_url)}">${esc(p.display_name)} →</a>`).join('') || '';
    $('progressDayDetail').innerHTML=`<h3>${esc(train)}车 · ${date}</h3><p class="hint">${esc(row.batch_label)}</p>${event?`<p>当日完成 ${event.production.completed}，进行中 ${event.production.in_progress}，受阻 ${event.production.blocked}；截至该日累计完成 ${event.completed}/${row.total} 个工序车厢。</p><div class="vp-detail-links">${links}</div>`:'<p>当日无确认生产记录；此处不推断为未完成。</p>'}<p class="hint">首次安排 ${row.start_date || '尚无'} · 最后生产记录/安排 ${row.end_date || '尚无'} · 记录跨度 ${row.duration_days} 天。</p>`;
  }
  $('progressRefresh').onclick=()=>load();
  $('progressScale').onchange=()=>render();
  $('progressVehicles').onchange=event=>{
    if(!event.target.matches('[data-vp-train]')) return;
    const id=event.target.dataset.vpTrain;
    event.target.checked?vehicles.add(id):vehicles.delete(id); render();
  };
  $('progressChart').onchange=event=>{
    if(!event.target.matches('[data-vp-batch]')) return;
    batchIds[event.target.dataset.vpBatch]=event.target.value; chosenDay=null; load();
  };
  $('progressChart').onclick=event=>{
    const button=event.target.closest('[data-vp-date]');
    if(button) showDay(button.dataset.vpRow,button.dataset.vpDate);
  };
  document.addEventListener('completion-tab-change',event=>{if(event.detail.tab==='progress') load();});
  let resizeTimer;
  window.addEventListener('resize',()=>{clearTimeout(resizeTimer);resizeTimer=setTimeout(()=>{if(!$('progressTab').hidden) render();},150);});
})();
