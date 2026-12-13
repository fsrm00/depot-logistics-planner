/* Independent material backlog and explicit source reconciliation. No inferred completion. */
(() => {
  'use strict';
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let token = '';
  const pending = new Map();
  const today = () => new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai'}).format(new Date());
  const message = (text, error = false) => {
    const node = document.getElementById('extraStatus');
    if (node) { node.textContent = text; node.className = error ? 'status-banner error' : 'status-banner'; }
    const main = document.getElementById('pageStatus');
    if (main) { main.textContent = text; main.className = error ? 'status-banner error' : 'status-banner'; }
  };
  async function api(route, data) {
    if (!token) token = (await (await fetch('/api/state')).json()).token;
    const response = await fetch('/api/' + route, {method:'POST', headers:{'Content-Type':'application/json','X-Editor-Token':token}, body:JSON.stringify(data)});
    const value = await response.json();
    if (!response.ok) throw new Error(value.issue?.message || value.error || `HTTP ${response.status}`);
    return value;
  }
  async function write(route, payload) {
    const key = JSON.stringify([route, payload]);
    if (!pending.has(key)) pending.set(key, crypto.randomUUID());
    const value = await api(route, {...payload, request_id:pending.get(key)});
    pending.delete(key);
    return value;
  }
  function material(row) {
    const missing = row.required_qty === null || !row.unit;
    const canDispatch = !missing && Number(row.available_qty) > 0;
    return `<article class="review-item material-item" data-material="${esc(row.requirement_id)}">
      <h3>${esc(row.train_id)}车 · ${esc(row.name)}</h3><p class="hint">${esc(row.code)} · ${esc(row.batch_label)}</p>
      <p>需求 ${esc(row.required_qty ?? '未知')} ${esc(row.unit)} · 累计送达 ${esc(row.delivered_qty)} · 有效占用 ${esc(row.reserved_qty)} · <strong>可安排 ${esc(row.available_qty ?? '待核对')}</strong></p>
      ${missing ? `<form class="material-form" data-material-action="resolve-material"><label>确认需求量<input name="qty" inputmode="decimal" required></label><label>单位<input name="unit" value="${esc(row.unit)}" required></label><label>核对依据<input name="reason" required></label><button type="submit">确认数量与单位</button></form>` : ''}
      ${canDispatch ? `<form class="material-form" data-material-action="dispatch"><label>配送日期<input name="plan_date" type="date" value="${today()}" required></label><label>本次配送数量<input name="qty" inputmode="decimal" value="${esc(row.available_qty)}" required></label><label>说明<input name="reason" placeholder="欠料或补送说明"></label><button class="primary" type="submit">安排欠料 / 补送</button></form>` : ''}
      ${!missing ? `<details><summary>调整需求 / 增加补送</summary><p class="hint">增加需求后仍需安排配送，不代表已送达。减少量请填写负数及依据。</p><form class="material-form" data-material-action="supplement"><label>调整量<input name="delta" inputmode="decimal" placeholder="例如 1.25" required></label><label>调整原因<input name="reason" required></label><button type="submit">登记需求调整</button></form></details>` : ''}
    </article>`;
  }
  async function loadMaterials() {
    const mount = document.getElementById('materialRows');
    if (!mount) return;
    try {
      const value = await api('backlog/materials', {});
      mount.innerHTML = value.materials.length ? value.materials.map(material).join('') : '<p class="hint">确认今日安排后，关联物料会出现在这里。已送达、欠料、在途与额外补送分别核算。</p>';
    } catch (error) { message(error.message, true); }
  }
  async function loadBindings() {
    const value = await api('backlog/list', {});
    const tasks = value.tasks.filter(t => t.status === 'needs_review');
    const versions = [...new Set(tasks.map(t => t.source_request?.sources?.plan?.sha256 || ''))];
    const options = '<option value="">请选择任务</option>' + tasks.map(t => {
      const source = t.source_request || {};
      const row = String(t.process_id || '').replace('plan:', '计划第').replace('bom:', 'BOM第') + '行';
      return `<option value="${esc(t.task_id)}">${esc(t.train_id)}车 · ${esc(t.name)} · ${esc(t.batch_label)} · ${esc(source.plan_sheet)} ${esc(row)} · 来源版本${versions.indexOf(source.sources?.plan?.sha256 || '') + 1}</option>`;
    }).join('');
    document.querySelectorAll('#sourceBinding select').forEach(select => { select.innerHTML = options; });
  }
  async function refresh() {
    await loadMaterials();
    try { await loadBindings(); } catch (error) { message(error.message, true); }
  }
  async function init() {
    const tab = document.getElementById('backlogTab');
    if (!tab) return;
    const box = document.createElement('section');
    box.className = 'stage-card';
    box.id = 'materialBacklog';
    box.innerHTML = `<div class="section-head"><h2>物料配送待办</h2><button id="refreshMaterials" type="button">刷新物料</button></div><p class="hint">生产完工后仍可单独安排欠料和补送。以下数量均为各物料自身单位，不跨单位汇总。</p><div id="extraStatus" role="status" aria-live="polite"></div><div id="materialRows" class="card-list"></div>
      <details id="sourceBinding"><summary>来源版本绑定（保留原任务历史）</summary><p class="hint">请明确核对新旧版本的任务、车厢与原文件，系统不会按名称猜测对应关系。</p><form class="material-form" data-bind-source><label>原稳定任务<select name="task_id" required></select></label><label>新导入版本任务<select name="new_task_id" required></select></label><label>对应依据<input name="reason" required></label><button type="submit">确认版本对应</button></form></details>`;
    tab.append(box);
    document.getElementById('refreshMaterials').onclick = refresh;
    document.getElementById('tabBacklog').addEventListener('click', refresh);
    document.addEventListener('submit', async event => {
      const form = event.target;
      if (!(form instanceof HTMLFormElement) || !(form.matches('[data-material-action], [data-scope-task], [data-bind-source]'))) return;
      event.preventDefault();
      event.stopPropagation();
      const button = form.querySelector('button[type=submit]');
      if (button.disabled) return;
      const fields = new FormData(form);
      const values = Object.fromEntries(fields.entries());
      button.disabled = true;
      try {
        let result;
        if (form.dataset.scopeTask) {
          result = await api('backlog/set-scope', {task_id:form.dataset.scopeTask, cars:fields.getAll('car').map(Number), reason:values.reason});
          document.getElementById('reloadBacklog').click();
        } else if (form.hasAttribute('data-bind-source')) {
          result = await api('backlog/bind-source', values);
          document.getElementById('reloadBacklog').click();
        } else {
          result = await write('completion/' + form.dataset.materialAction, {...values, requirement_id:form.closest('[data-material]').dataset.material});
        }
        if (result.review_url) { location.href = result.review_url; return; }
        message('已保存。需求调整与范围核对不会自动标记实际完成。');
        await refresh();
      } catch (error) { message(error.message, true); }
      finally { button.disabled = false; }
    });
    if (new URLSearchParams(location.search).get('tab') === 'backlog') await refresh();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
