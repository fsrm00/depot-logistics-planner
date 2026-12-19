'use strict';
/* 班组计划卡。网页、离线 HTML 和 PNG 共用一份卡片与样式。 */
(function (WB) {
  const esc = WB.esc;

  // 草稿只有 BOM 分配意向。按同车同 BOM 行归并关联工序，不使用已截断的物料预览。
  function draftRows(events) {
    const rows = new Map();
    events.forEach(function (event) {
      (event.bom_lines || []).forEach(function (line) {
        if (!line.outbound_included || line.item_type === 'X') return;
        const key = JSON.stringify([event.train_id, event.daily_meta.bom_sheet, line.l2_code, line.bom_row]);
        if (!rows.has(key)) rows.set(key, { train_id: event.train_id, names: new Set(), l2_name: line.l2_name });
        if (event.process_name) rows.get(key).names.add(event.process_name);
      });
    });
    return Array.from(rows.values(), function (row) {
      return { train_id: row.train_id, package_name: Array.from(row.names).join(' / '), l2_name: row.l2_name };
    });
  }

  function packagesFor(train, rows) {
    const groups = new Map();
    rows.forEach(function (row) {
      if (row.train_id !== train) return;
      const name = row.package_name || row.l2_name || '独立配送物料包';
      const key = row.package_key || train + '::' + name;
      if (!groups.has(key)) groups.set(key, { name: name, count: 0 });
      groups.get(key).count++;
    });
    return Array.from(groups.values());
  }

  function trainSection(train) {
    const label = train.label.replace(/^\d{1,2}\s*车\s*·\s*/, '');
    const badges = train.packages.map(function (pkg) {
      return '<li>' + esc(pkg.name) + '<span>' + pkg.count + ' 项</span></li>';
    }).join('');
    return '<section class="team-card-train"><h4><strong>' + esc(train.id) + ' 车</strong>' +
      '<span>' + esc(label) + '</span><b>' + train.picks.length + ' 道工序</b></h4>' +
      '<table><thead><tr><th>时段</th><th>工序</th><th>车厢</th><th>负责人</th><th>技术</th></tr></thead><tbody>' +
      train.picks.map(function (pick) {
        return '<tr>' + pick.map(function (value) { return '<td>' + esc(value) + '</td>'; }).join('') + '</tr>';
      }).join('') + '</tbody></table>' +
      '<div class="team-card-packs"><strong>物料包 · ' + train.packages.length + '</strong>' +
      (badges ? '<ul>' + badges + '</ul>' : '<span>本次暂无列入计划的物料包</span>') + '</div></section>';
  }

  function render(trains, date, confirmed, data) {
    const env = WB.state.env_mode || 'demo';
    const envLabel = WB.state.env_mode_label || WB.envLabelZh(env);
    const rev = confirmed ? '已确认 Rev ' + confirmed.revision : '草稿 · 待确认';
    const generated = new Intl.DateTimeFormat('sv-SE', {
      timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'medium',
    }).format(new Date());
    const rows = confirmed ? data.deliveries : draftRows(data.events);
    const warnings = confirmed ? data.unresolved_materials.length : data.blocking_gaps.length;
    let operations = 0;
    let packages = 0;
    trains.forEach(function (train) {
      train.packages = packagesFor(train.id, rows);
      operations += train.picks.length;
      packages += train.packages.length;
    });
    const names = trains.map(function (t) { return t.id + ' 车'; }).join('、');
    const [year, month, day] = date.split('-');
    const summary = year + '年' + Number(month) + '月' + Number(day) + '日，架修车间计划检修 ' + names +
      '，共安排 ' + operations + ' 道工序，' + (confirmed ? '配套' : '预计涉及') +
      ' ' + packages + ' 个物料包。请各班组按下表时段和车厢范围组织作业' +
      (packages ? '，交接时逐包核对。' : '。');
    return '<article class="team-card"><div class="team-card-head"><div><h3>架修车间班组计划卡</h3>' +
      '<p>计划日期 ' + esc(date) + '　·　' + esc(rev) + '</p></div>' +
      '<span class="team-card-env is-' + esc(env) + '">' + esc(envLabel) + (env === 'demo' ? ' · 演示数据' : ' · 请按现场核对') + '</span></div>' +
      '<p class="team-card-summary">' + esc(summary) + '</p>' +
      (warnings ? '<p class="team-card-warn">另有 ' + warnings + (confirmed ? ' 项物料数量或单位待核实，未列入配送包。' : ' 项待核对，请查看今日安排预览。') + '</p>' : '') +
      trains.map(trainSection).join('') +
      '<div class="team-card-foot">生成于 ' + esc(generated) + '（北京时间） · ' +
      (confirmed ? '' : '草稿物料包以确认后的分配为准。') + '本卡为计划安排，不代表实绩或已送达。</div></article>';
  }

  function styles() {
    const sheet = document.querySelector('link[href$="/team-card.css"]').sheet;
    return Array.from(sheet.cssRules, function (rule) { return rule.cssText; }).join('\n');
  }

  function exportHtml(card, filename) {
    const html = '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' +
      '<title>班组计划卡</title><style>' + styles() + '</style></head><body>' + card.outerHTML + '</body></html>';
    WB.downloadText(filename + '.html', html, 'text/html;charset=utf-8');
  }

  async function toPng(card) {
    // 在固定宽度下实测完整内容高度，手机和长表也不按可视区裁切。
    const width = 1040;
    const clone = card.cloneNode(true);
    clone.style.cssText = 'position:fixed;left:-2000px;top:0;width:' + width + 'px;visibility:hidden';
    document.body.appendChild(clone);
    const height = Math.ceil(clone.getBoundingClientRect().height) + 2;
    clone.remove();
    const scale = Math.min(1.5, 16000 / height, Math.sqrt(24000000 / (width * height)));
    const canvas = document.createElement('canvas');
    canvas.width = Math.ceil(width * scale);
    canvas.height = Math.ceil(height * scale);
    const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="' + canvas.width + '" height="' + canvas.height +
      '" viewBox="0 0 ' + width + ' ' + height + '"><foreignObject width="100%" height="100%">' +
      '<div xmlns="http://www.w3.org/1999/xhtml" lang="zh-CN"><style><![CDATA[' + styles() + ']]></style>' +
      new XMLSerializer().serializeToString(card) + '</div></foreignObject></svg>';
    const img = new Image();
    img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
    await img.decode();
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#fff';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0);
    return new Promise(function (resolve, reject) {
      canvas.toBlob(function (blob) { if (blob) resolve(blob); else reject(new Error('图片编码失败')); }, 'image/png');
    });
  }

  async function copyImage(card, filename, isCurrent) {
    const image = toPng(card).then(function (blob) {
      if (!isCurrent()) throw new Error('计划卡已变化');
      return blob;
    });
    try {
      // 在点击事件内交给浏览器，保留需要用户手势的剪贴板权限。
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': image })]);
      WB.toast('计划卡图片已复制，可直接粘贴。', 'ok', 6500);
    } catch (_) {
      try {
        const blob = await image;
        if (!isCurrent()) return;
        const link = document.createElement('a');
        link.href = URL.createObjectURL(blob);
        link.download = filename + '.png';
        link.click();
        setTimeout(function () { URL.revokeObjectURL(link.href); }, 3000);
        WB.toast('浏览器未允许复制，已改为下载 PNG 图片。', 'warn');
      } catch (_) {
        WB.toast(isCurrent() ? '图片生成失败，请导出 HTML 或打印计划卡。' : '安排已变化，请重新生成计划卡。', 'warn');
      }
    }
  }

  WB.teamCard = { render: render, exportHtml: exportHtml, copyImage: copyImage };
})(window.WB);
