'use strict';
/* Inject the unified system navigation and breadcrumb on every page.
   The page keeps its own local actions; only cross-page entry is owned here. */
(function () {
  const path = (window.location.pathname.replace(/\/+$/, '') || '/');
  const query = new URLSearchParams(window.location.search);
  if (query.get('embed') === '1') {
    document.documentElement.classList.add('is-embedded-frame');
    return;
  }
  const domains = [
    { id: '', name: '总览与进度', href: '/?view=overview' },
    { id: 'production', name: '日常排产中心', href: '/?view=daily-ops' },
    { id: 'review', name: '实绩回顾与月历', href: '/?view=review-calendar' },
    { id: 'logistics', name: '运输求解与配送单', href: '/?view=transport-dispatch' },
    { id: 'foundation', name: '资料库与场地配置', href: '/?view=foundation-config' },
    { id: 'admin', name: '系统与数据维护', href: '/?view=system-admin' },
  ];

  function objectLabel(value) {
    if (!value) return '';
    try {
      const decoded = decodeURIComponent(value);
      return decoded.split(/[\\/]/).filter(Boolean).pop() || decoded;
    } catch (error) {
      return String(value);
    }
  }

  function pageMeta() {
    const draft = query.get('draft');
    const project = query.get('project');
    const bundle = query.get('bundle');
    const replay = query.get('replay');
    const snapshot = query.get('delivery_snapshot');
    const planId = query.get('plan_id');
    const tab = query.get('tab');
    const reviewDomain = query.get('domain') === 'logistics' || query.get('focus') === 'delivery'
      ? 'logistics' : 'production';
    if (path === '/' || path === '') {
      return { domain: '', title: '总览', object: '' };
    }
    if (path === '/foundation') return { domain: 'foundation', title: '基础信息导入', object: '' };
    if (path === '/library') return { domain: 'library', title: '基础资料库与版本核对', object: '' };
    if (path === '/parameters') return { domain: 'parameters', title: '运输参数模板中心', object: '' };
    if (path === '/workbench') return { domain: 'workbench', title: '统一物流规划工作台', object: '' };
    if (path === '/production') return { domain: 'production', title: '生产安排', object: '' };
    if (path === '/logistics') return { domain: 'logistics', title: '物流规划', object: '' };
    if (path === '/map-editor') {
      return { domain: 'foundation', title: '场地图纸 / 点位', object: objectLabel(project) };
    }
    if (path === '/cad-workbench') {
      return { domain: 'foundation', title: 'CAD 导入整理', object: objectLabel(bundle) };
    }
    if (path === '/delivery-workbench') {
      const logistics = query.get('domain') === 'logistics';
      return {
        domain: logistics ? 'logistics' : 'foundation',
        title: logistics ? '配送需求和参数' : '计划与 BOM 导入核对',
        object: objectLabel(draft),
      };
    }
    if (path === '/daily-plan') {
      return { domain: 'production', title: '当日多车排期', object: objectLabel(draft) };
    }
    if (path === '/completion-review') {
      if (tab === 'backlog') return { domain: 'production', title: '待办任务池', object: '' };
      if (tab === 'progress') return { domain: 'production', title: '车辆整体进度', object: '' };
      return {
        domain: reviewDomain,
        title: reviewDomain === 'logistics' ? '配送实绩定位' : '生产完成回顾',
        object: planId ? '计划 ' + objectLabel(planId) : '',
      };
    }
    if (path === '/completion-calendar') {
      return { domain: 'production', title: '完成日历', object: '' };
    }
    if (path === '/plant-viewer') {
      const object = replay ? objectLabel(replay) : snapshot ? '快照 ' + objectLabel(snapshot) : '';
      return { domain: 'logistics', title: '厂内求解与回放', object: object };
    }
    if (path === '/scene-editor') return { domain: 'logistics', title: 'C101 案例求解', object: '' };
    if (path === '/grid-viewer') return { domain: 'logistics', title: 'Grid 案例查看', object: '' };
    if (path === '/plan-viewer') return { domain: 'logistics', title: '欧氏方案查看器', object: '' };
    return { domain: '', title: document.title || '物流规划系统', object: '' };
  }

  const meta = pageMeta();
  const nav = document.createElement('nav');
  nav.className = 'portal-nav';
  nav.setAttribute('aria-label', '全系统导航');

  const brand = document.createElement('a');
  brand.className = 'portal-brand';
  brand.href = '/';
  brand.innerHTML = '<i aria-hidden="true">域</i><span>物流规划系统</span>';
  nav.append(brand);

  const links = document.createElement('div');
  links.className = 'portal-links';
  domains.forEach(function (item) {
    const link = document.createElement('a');
    link.href = item.href;
    link.textContent = item.name;
    if (item.id === meta.domain) link.setAttribute('aria-current', 'page');
    links.append(link);
  });
  nav.append(links);

  const crumbs = document.createElement('div');
  crumbs.className = 'portal-crumbs';
  crumbs.setAttribute('aria-label', '当前位置');
  if (!meta.domain) {
    const currentHome = document.createElement('span');
    currentHome.className = 'crumb-current';
    currentHome.textContent = '总览';
    currentHome.setAttribute('aria-current', 'page');
    crumbs.append(currentHome);
  } else {
    const home = document.createElement('a');
    home.href = '/';
    home.textContent = '总览';
    crumbs.append(home);
    const sep = document.createElement('span');
    sep.textContent = '/';
    sep.setAttribute('aria-hidden', 'true');
    crumbs.append(sep);
    const domain = domains.find(function (item) { return item.id === meta.domain; });
    const domainName = domain ? domain.name : meta.domain;
    if (meta.title === domainName) {
      const currentDomain = document.createElement('span');
      currentDomain.className = 'crumb-current';
      currentDomain.textContent = domainName;
      currentDomain.setAttribute('aria-current', 'page');
      crumbs.append(currentDomain);
    } else {
      const domainLink = document.createElement('a');
      domainLink.href = domain ? domain.href : '/';
      domainLink.textContent = domainName;
      crumbs.append(domainLink);
      const sep2 = document.createElement('span');
      sep2.textContent = '/';
      sep2.setAttribute('aria-hidden', 'true');
      crumbs.append(sep2);
      const current = document.createElement('span');
      current.className = 'crumb-current';
      current.textContent = meta.title;
      current.setAttribute('aria-current', 'page');
      crumbs.append(current);
      if (meta.object) {
        const object = document.createElement('span');
        object.className = 'crumb-object';
        object.title = meta.object;
        object.textContent = meta.object;
        crumbs.append(object);
      }
    }
  }
  nav.append(crumbs);

  document.body.prepend(nav);
  document.body.classList.add('has-portal-nav');
  if (path === '/grid-viewer' || path === '/plan-viewer') {
    document.body.classList.add('portal-compact-app');
  }
})();
