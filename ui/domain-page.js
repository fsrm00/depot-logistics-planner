'use strict';
(function () {
  const $ = function (id) { return document.getElementById(id); };
  const P = window.Portal;
  const domain = document.body.dataset.domain;
  let boot = null;

  function tile(label, value, hint) {
    return '<article class="portal-card">'
      + '<p class="portal-stamp" style="margin:0 0 5px">' + P.esc(label) + '</p>'
      + '<div style="font-size:26px;font-weight:700;font-variant-numeric:tabular-nums">' + P.esc(value) + '</div>'
      + (hint ? '<p class="portal-stamp" style="margin:6px 0 0">' + P.esc(hint) + '</p>' : '')
      + '</article>';
  }

  function renderStatus(overview) {
    const host = $('domainStatus');
    const block = overview && overview.domains && overview.domains[domain];
    host.replaceChildren();
    if (!block || block.status === 'error') {
      P.showError(host, block || new Error('状态摘要未返回'), reload);
      return;
    }
    let html = '';
    if (domain === 'foundation') {
      html += tile('场地图纸', block.maps || 0, block.latest_map ? '最近：' + block.latest_map : '暂无可继续图纸');
      html += tile('CAD 处理进度', block.cad_progress || 0, block.latest_cad ? '最近：' + block.latest_cad : '暂无已保存处理项目');
      html += tile('计划 / BOM 核对草稿', block.drafts || 0, block.latest_draft ? '最近：' + block.latest_draft : '暂无草稿');
      html += tile('可恢复对象合计', (block.maps || 0) + (block.cad_progress || 0) + (block.drafts || 0),
        block.latest_map_at ? '最近保存 ' + P.dateText(block.latest_map_at) : '按保存时间倒序');
    } else if (domain === 'production') {
      const overall = overview.overall || {};
      html += tile('检修批次', block.batches || 0, '来自生产业务库');
      html += tile('已确认计划', block.confirmed_plans || 0, '含已回顾计划');
      html += tile('今日计划', block.today_plans || 0, overview.date);
      html += tile('整体完成', overall.status === 'ok' && typeof overall.percent === 'number' ? overall.percent + '%' : '—',
        overall.status === 'ok' ? (overall.completed + ' / ' + overall.total + ' 个任务车厢')
          : overall.status === 'empty' && overall.total ? ('尚无确认记录（范围 ' + overall.total + ' 个任务车厢）') : '暂无可统计范围');
      html += '<article class="portal-card"><p class="portal-stamp" style="margin:0 0 5px">日计划草稿</p>'
        + '<div style="font-size:26px;font-weight:700;font-variant-numeric:tabular-nums">' + P.esc(block.drafts || 0) + '</div>'
        + '<p class="portal-stamp" style="margin:6px 0 0">草稿未确认，不计入已确认计划</p></article>';
    } else {
      html += tile('配送快照', block.snapshots || 0, '已生成的需求快照，不等于已求解');
      html += tile('已求解结果', block.solved_results || 0, '求解运行记录，不同于快照');
      html += tile('今日快照', block.today_snapshots || 0, overview.date);
      html += tile('已保存回放', block.saved_replays || 0, block.latest_replay ? '最近：' + block.latest_replay : '暂无回放包');
      html += tile('配送草稿', block.drafts || 0, '计划/BOM 核对草稿，未生成配送');
    }
    host.innerHTML = html;
    if (block.message) {
      const note = document.createElement('p');
      note.className = 'portal-note';
      note.textContent = block.message;
      host.append(note);
    }
  }

  function renderWork(payload) {
    const host = $('domainWork');
    const empty = {
      foundation: '本域暂无可继续的图纸、CAD 处理进度或资料核对草稿。',
      production: '本域暂无可继续的确认计划或日计划草稿。',
      logistics: '本域暂无可继续的配送快照或已保存回放。',
    }[domain] || '暂无可继续的对象。';
    P.renderRecent(host, payload, { empty: empty });
  }

  async function loadWork() {
    const host = $('domainWork');
    host.replaceChildren();
    const skeleton = document.createElement('div');
    skeleton.className = 'portal-skeleton';
    host.append(skeleton);
    try {
      const payload = await P.api('portal/recent', { domain: domain, limit: 5 });
      renderWork(payload);
    } catch (error) {
      P.showError(host, error, loadWork);
    }
  }

  async function reload() {
    try {
      const overview = await P.api('portal/overview', { date: $('domainDate').dataset.date || boot.date });
      renderStatus(overview);
      $('domainDate').textContent = overview.date + '（周' + overview.weekday + '，Asia/Shanghai）· 状态快照';
      $('domainDate').dataset.date = overview.date;
      await loadWork();
    } catch (error) {
      P.showError($('domainStatus'), error, reload);
      P.showError($('domainWork'), error, reload);
    }
  }

  async function init() {
    try {
      boot = await P.bootstrap();
      $('domainDate').textContent = boot.date + '（周' + boot.weekday + '，Asia/Shanghai）· 状态快照';
      $('domainDate').dataset.date = boot.date;
      await reload();
    } catch (error) {
      P.showError($('domainStatus'), error, function () { window.location.reload(); });
      P.showError($('domainWork'), error, function () { window.location.reload(); });
    }
  }

  init();
})();
