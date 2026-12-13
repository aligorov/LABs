'use strict';

const $ = (selector) => document.querySelector(selector);
const icon = (name) => `<svg aria-hidden="true"><use href="#i-${name}"></use></svg>`;
const labels = {
  stopped: 'Остановлен',
  starting: 'Запускается',
  queued: 'В очереди',
  running: 'Работает',
  stopping: 'Останавливается',
  error: 'Ошибка запуска',
};
const kinds = {
  router: { label: 'MikroTik CHR', group: 'MikroTik CHR', prefix: 'CHR', ports: 3, note: 'Порт управления выделяется отдельно.' },
  qemu: { label: 'Сторонняя ОС (QEMU)', group: 'Сторонние ОС (QEMU)', prefix: 'VM', ports: 4, note: 'OpenWrt, Alpine/FRR, Debian, VyOS, Cisco, Arista, Eltex vESR (.qcow2/.img).' },
  device: { label: 'Оборудование / СКС', group: 'Проектное оборудование', prefix: 'DEV', ports: 24, note: 'Инженерная модель с ТТХ портов, PoE и стойки (ELTEX, UniFi, TP-Link, СКС, ИБП).' },
  switch: { label: 'Коммутатор', group: 'Коммутаторы', prefix: 'SW', ports: 8, note: 'Соединяет подключённые порты в один сегмент Ethernet.' },
  nat: { label: 'Облако NAT', group: 'Облака NAT', prefix: 'NAT', ports: 1, note: 'Подключите один интерфейс или коммутатор. Адрес выдаётся по DHCP.' },
  pc: { label: 'Тестовый ПК', group: 'Тестовые ПК', prefix: 'PC', ports: 1, note: 'Один Ethernet-порт. Поддерживаются DHCP и статический IPv4.' },
};
const kindOf = (node) => node.kind || 'router';
const modelOf = (node) => (['router', 'qemu', 'device'].includes(kindOf(node)) ? (node.model || (kindOf(node) === 'qemu' ? 'generic-qcow2' : (kindOf(node) === 'device' ? '' : 'CHR'))) : '');
const commentOf = (node) => node.comment ?? node.role ?? '';
const subtitleOf = (node) => {
  const kind = kindOf(node);
  const typeLabel = (['router', 'qemu', 'device'].includes(kind) && node.model && node.model !== 'CHR') ? node.model : kinds[kind].label;
  return [typeLabel, commentOf(node)].filter(Boolean).join(' · ');
};
const escapeText = (text) => String(text ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
const viewport = $('#viewport');
const world = $('#world');
const devices = $('#devices');
const cables = $('#cable-edges');
const draft = $('#draft-edge');
const selectionBox = $('#selection-box');
const status = $('#server-status');
const inventoryList = $('#inventory-list');
const equipmentPicker = $('#equipment-picker');
const nodeMenu = $('#node-menu');
const collapsedGroups = new Set();
const isMac = /Mac|iPhone|iPad/i.test(navigator.platform || navigator.userAgent || '');

let compactPorts = true;
const expandedCards = new Set();
let inventorySearch = '';
let inventoryFilter = 'all';
let hoveredNodeId = null;
let spacePressed = false;
let displayLayout = new Map();
let submapShift = { gid: undefined, x: 0, y: 0 };
const cliState = new Map();
let auditMismatchLinkIds = new Set();
let auditReport = null;
let vlanXrayId = '';
const undoStack = [];
const nodeSnapsState = new Map();
const linkPacketsState = new Map();
let linkSnifferLoading = new Set();

function tierOf(node) {
  const kind = kindOf(node);
  const info = modelById(node.model);
  const hwRole = node.modelInfo?.hardware?.role || info?.hardware?.role;
  if (hwRole === 'ap' || node.liveMonitor?.wifi || /^(?:UNIFI-U\d|UNIFI-UAP|ELTEX-WEP|TPLINK-EAP)/i.test(node.model || '')) return 'wifi';
  if (kind !== 'router') return kind;
  const model = (node.model || '').toUpperCase();
  const name = (node.name || '').toUpperCase();
  if (info?.wifiRadios?.length || /(?:^|-)(?:HAP|CAP|WAP|AX2|AX3|CHATEAU|AUDIENCE)/.test(model)) return 'wifi';
  if (model.startsWith('CRS520') || name.includes('CRS520')) return 'core';
  if (model.startsWith('CCR') || name.includes('CCR')) return 'transit';
  if (model.startsWith('CRS510') || name.includes('CRS510')) return 'zone';
  if (model.startsWith('CRS326') || model.startsWith('CRS328') || model.startsWith('CRS354') || name.includes('CRS326')) return 'rack';
  if (/^ISP\d/.test(name) || name.includes('ISP')) return 'isp';
  return 'router';
}

const inventoryGroups = [
  { id: 'core', label: 'Ядро (CRS520)', symbol: 'router', match: (n) => tierOf(n) === 'core' },
  { id: 'transit', label: 'Транзит (CCR)', symbol: 'router', match: (n) => tierOf(n) === 'transit' },
  { id: 'zone', label: 'Зоны (CRS510)', symbol: 'router', match: (n) => tierOf(n) === 'zone' },
  { id: 'rack', label: 'Коммутаторы (CRS)', symbol: 'router', match: (n) => tierOf(n) === 'rack' },
  { id: 'wifi', label: 'Wi-Fi точки (UniFi / CAP)', symbol: 'wifi', match: (n) => tierOf(n) === 'wifi' },
  { id: 'isp', label: 'Провайдеры (ISP)', symbol: 'router', match: (n) => tierOf(n) === 'isp' },
  { id: 'router', label: 'Маршрутизаторы', symbol: 'router', match: (n) => kindOf(n) === 'router' && tierOf(n) === 'router' },
  { id: 'qemu', label: 'Сторонние ОС (QEMU)', symbol: 'router', match: (n) => kindOf(n) === 'qemu' },
  { id: 'device', label: 'ELTEX / UniFi / TP-Link / СКС', symbol: 'switch', match: (n) => kindOf(n) === 'device' && tierOf(n) !== 'wifi' },
  { id: 'switch', label: 'Коммутаторы', symbol: 'switch', match: (n) => kindOf(n) === 'switch' },
  { id: 'nat', label: 'Облака NAT', symbol: 'nat', match: (n) => kindOf(n) === 'nat' },
  { id: 'pc', label: 'Тестовые ПК', symbol: 'pc', match: (n) => kindOf(n) === 'pc' },
];

const hasIssue = (node) => node.status === 'error' || Boolean(node.managementError || node.scriptError || node.error);

function visiblePorts(node) {
  if (!compactPorts || expandedCards.has(node.id) || node.ports.length <= 3) return node.ports;
  const wired = node.ports.filter((port) => Boolean(linkAt([node.id, port])) || (armed && armed[0] === node.id && armed[1] === port));
  return wired.length ? wired : node.ports.slice(0, 2);
}

let lab = { nodes: [], links: [], groups: [] };
let selected = null;
let nodeSelection = new Set();
let currentGroupId = null;
let armed = null;
let gesture = null;
let canvasMovePending = false;
let paletteDrag = null;
let scale = 1;
let autoFit = true;
let hasLoaded = false;
let nodePlacement = null;
let writes = 0;
let version = 0;
let notificationTimer;
let shownCredentials = null;
let lastCardClick = null;
let lastGroupClick = null;
let terminalSession = null;
let closingConsole = Promise.resolve();
let menuAnchor = null;
let imageState = { images: [], default: null, downloads: [], feeds: [], feedError: '' };
let configTemplates = [];
let modelCatalog = [];
let vendorModelCatalog = [];
let designModelCatalog = [];
let uiMode = 'lab';
let uiModeLockUntil = 0;
let activeLayer = 'l1';
let paletteVendor = 'all';
let edgeStyle = localStorage.getItem('nf_edge_style') || 'bezier';
let snapToGrid = localStorage.getItem('nf_snap_grid') !== 'false';
let pathTrace = null;
let pathTraceStartId = null;
let imagePollTimer = null;

function syncUiModeClasses() {
  document.body.classList.toggle('is-design-mode', uiMode === 'design');
  $('#mode-lab-btn')?.classList.toggle('is-active', uiMode === 'lab');
  $('#mode-design-btn')?.classList.toggle('is-active', uiMode === 'design');
}

async function copyText(text, successMessage = 'Скопировано') {
  try {
    if (navigator.clipboard) await navigator.clipboard.writeText(text);
    else {
      const area = document.createElement('textarea');
      area.value = text;
      document.body.append(area);
      area.select();
      const ok = document.execCommand('copy');
      area.remove();
      if (!ok) throw new Error();
    }
    notify(successMessage);
  } catch {
    notify('Не удалось скопировать автоматически — выделите текст и нажмите Ctrl+C');
  }
}

function formatBytes(bytes) {
  if (!bytes) return '0 Б';
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} КиБ`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} МиБ`;
}

let nodeIndex = new Map();
let groupIndex = new Map();
let endpointLinkIndex = new Map();
const workspaceCache = new Map();
let portOffsetCache = null;

function rebuildGraphIndexes() {
  nodeIndex = new Map((lab.nodes || []).map((n) => [n.id, n]));
  groupIndex = new Map((lab.groups || []).map((g) => [g.id, g]));
  endpointLinkIndex = new Map();
  for (const link of (lab.links || [])) {
    endpointLinkIndex.set(`${link.a[0]}:${link.a[1]}`, link);
    endpointLinkIndex.set(`${link.b[0]}:${link.b[1]}`, link);
  }
}

const nodeById = (id) => nodeIndex.get(id) || lab.nodes.find((node) => node.id === id);
const groupById = (gid) => groupIndex.get(gid) || (lab.groups || []).find((g) => g.id === gid);
const groupChain = (gid) => {
  const chain = [];
  const seen = new Set();
  let cur = groupById(gid);
  while (cur && !seen.has(cur.id)) {
    chain.unshift(cur);
    seen.add(cur.id);
    cur = cur.parentGroupId ? groupById(cur.parentGroupId) : null;
  }
  return chain;
};
const topCollapsedGroupOnCurrentView = (node) => {
  if (!node?.groupId) return null;
  const curId = currentGroupId || null;
  const chain = groupChain(node.groupId);
  const idx = curId ? chain.findIndex((g) => g.id === curId) : -1;
  if (curId && idx === -1) return null; // узел снаружи текущей подкарты -> будет Ghost
  const subChain = curId ? chain.slice(idx + 1) : chain;
  for (const g of subChain) {
    if (!g.expanded) return g;
  }
  return null;
};
const descendantGroupIds = (gid) => {
  const res = new Set([gid]);
  let added = true;
  while (added) {
    added = false;
    for (const g of (lab.groups || [])) {
      if (g.parentGroupId && res.has(g.parentGroupId) && !res.has(g.id)) {
        res.add(g.id);
        added = true;
      }
    }
  }
  return res;
};
const nodesInGroupTree = (gid) => {
  const tree = descendantGroupIds(gid);
  return lab.nodes.filter((n) => tree.has(n.groupId));
};
const isNodeDirectlyVisible = (node) => {
  const curId = currentGroupId || null;
  if (!node.groupId) return curId === null;
  if (node.groupId === curId) return true;
  const chain = groupChain(node.groupId);
  const idx = curId ? chain.findIndex((g) => g.id === curId) : -1;
  if (curId && idx === -1) return false;
  const subChain = curId ? chain.slice(idx + 1) : chain;
  return subChain.every((g) => Boolean(g.expanded));
};
const groupsVisibleInView = () => {
  const curId = currentGroupId || null;
  return (lab.groups || []).filter((g) => (g.parentGroupId || null) === curId);
};
function enterGroup(gid) {
  currentGroupId = gid || null;
  submapShift = { gid: undefined, x: 0, y: 0 };
  armed = null;
  selected = null;
  nodeSelection.clear();
  autoFit = true;
  render();
}
const samePort = (a, b) => a && b && a[0] === b[0] && a[1] === b[1];
const linkAt = (endpoint) => (endpoint ? endpointLinkIndex.get(`${endpoint[0]}:${endpoint[1]}`) : undefined);
const farPort = (link, endpoint) => samePort(link.a, endpoint) ? link.b : link.a;
const portName = (node, port) => (node?.portNames && node.portNames[String(port)]) || `ether${port}`;
const portLabel = (endpoint) => {
  const node = nodeById(endpoint[0]);
  return `${node.name} · ${portName(node, endpoint[1])}`;
};
const selectionIs = (type, id) => selected?.type === type && selected.id === id;
const linkUp = (link) => !link.disabled && [link.a, link.b].every(([id]) => nodeById(id)?.status === 'running');
const hasPowerControls = (node) => ['router', 'pc', 'qemu'].includes(kindOf(node));
const canStartNode = (node) => ['stopped', 'error'].includes(node.status);
const canStopNode = (node) => ['running', 'starting', 'queued'].includes(node.status);
const canDeleteNode = (node) => !hasPowerControls(node) || canStartNode(node);
const startable = () => lab.nodes.filter(hasPowerControls);

let authState = { setupRequired: false, authenticated: false, user: null, csrfToken: null, roles: {} };
let workspaceScope = 'shared';
let guestShareToken = new URLSearchParams(location.search).get('share') || '';
let guestShareData = null;
let pollStarted = false;

async function api(path, method = 'GET', body = null, timeout = 8000) {
  const options = { method, cache: 'no-store', headers: {} };
  if (timeout) options.signal = AbortSignal.timeout(timeout);
  if (workspaceScope === 'personal') options.headers['X-Workspace'] = 'personal';
  else if (workspaceScope === 'real') options.headers['X-Workspace'] = 'real';
  if (method !== 'GET') {
    options.headers['Content-Type'] = 'application/json';
    if (authState.csrfToken) options.headers['X-CSRF-Token'] = authState.csrfToken;
    options.body = JSON.stringify(body ?? {});
  }
  const response = await fetch(path, options);
  const data = await response.json();
  if (response.status === 401 && !guestShareToken && !path.startsWith('/api/auth/')) {
    authState.authenticated = false;
    if (data.setupRequired) authState.setupRequired = true;
    showAuthScreen();
  }
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

let lastStructuralJson = '';

function apply(snapshot) {
  const snapScope = snapshot.scope || workspaceScope;
  if (snapScope !== workspaceScope) return;
  const { linkStats: _ls, ...structural } = snapshot;
  const structJson = JSON.stringify(structural);
  const changed = !hasLoaded || structJson !== lastStructuralJson;
  const statsChanged = !changed && JSON.stringify(snapshot.linkStats) !== JSON.stringify(lab.linkStats);
  lab = snapshot;
  rebuildGraphIndexes();
  workspaceCache.set(workspaceScope, snapshot);
  lastStructuralJson = structJson;
  if (snapshot.uiMode && snapshot.uiMode !== uiMode && Date.now() > uiModeLockUntil) {
    uiMode = snapshot.uiMode;
  }
  syncUiModeClasses();
  if (!hasLoaded) {
    hasLoaded = true;
    if (lab.nodes.length) {
      const { id } = lab.nodes[0];
      selected = { type: 'node', id };
      nodeSelection.add(id);
    }
  }
  if (changed) render();
  else if (statsChanged && selected?.type === 'link') renderDetails();
}

async function poll() {
  if (guestShareToken || !authState.authenticated) return;
  if (document.hidden) {
    window.setTimeout(poll, 2500);
    return;
  }
  const pendingVersion = version;
  const reqScope = workspaceScope;
  if (!writes) {
    try {
      const snapshot = await api('/api/lab');
      if (reqScope === workspaceScope) {
        status.textContent = workspaceScope === 'personal' ? 'Личный граф · подключено' : 'Сервер подключён';
        if (pendingVersion === version && !gesture) apply(snapshot);
      }
    } catch (error) {
      if (reqScope === workspaceScope) status.textContent = 'Связь с сервером потеряна';
    }
  }
  window.setTimeout(poll, 1800);
}

async function change(path, method = 'POST', data = {}, report = true) {
  version += 1;
  writes += 1;
  try {
    const snapshot = await api(path, method, data);
    if (writes === 1) apply(snapshot);
    return snapshot;
  } catch (error) {
    if (report) notify(error.message);
    throw error;
  } finally {
    writes -= 1;
  }
}

function notify(message) {
  const notification = $('#notification');
  notification.textContent = message;
  notification.hidden = false;
  window.clearTimeout(notificationTimer);
  notificationTimer = window.setTimeout(() => { notification.hidden = true; }, 5000);
}

function select(type, id) {
  nodeSelection = new Set(type === 'node' ? [id] : []);
  selected = { type, id };
  shownCredentials = null;
  render();
}

function selectNodes(ids, preferred) {
  nodeSelection = new Set(ids);
  const primary = nodeSelection.has(preferred) ? preferred : [...nodeSelection].at(-1);
  selected = primary === undefined ? null : { type: 'node', id: primary };
  shownCredentials = null;
  render();
}

function toggleSelectedNode(id) {
  const ids = new Set(nodeSelection);
  if (!ids.delete(id)) ids.add(id);
  selectNodes(ids, id);
}

function render() {
  for (const id of nodeSelection) {
    if (!nodeById(id)) nodeSelection.delete(id);
  }
  if (currentGroupId && !groupById(currentGroupId)) currentGroupId = null;
  if (selected?.type === 'group' && !groupById(selected.id)) selected = null;
  if (selected?.type === 'node' && !nodeSelection.has(selected.id)) {
    const id = [...nodeSelection].at(-1);
    selected = id === undefined ? null : { type: 'node', id };
  }
  if (selected?.type === 'link' && !lab.links.some((link) => link.id === selected.id)) selected = null;
  if (armed && (!nodeById(armed[0]) || linkAt(armed))) armed = null;
  const isReal = workspaceScope === 'real';
  const devicesList = isReal ? lab.nodes : startable();
  const running = isReal
    ? lab.nodes.filter((node) => node.liveMonitor?.online).length
    : devicesList.filter((node) => node.status === 'running').length;
  const issues = lab.nodes.filter(hasIssue);
  const activeCount = lab.nodes.filter((node) => node.status === 'running').length;
  $('#node-count').textContent = lab.nodes.length;
  $('#running-count').textContent = isReal ? `${running} из ${devicesList.length} онлайн` : `${running} из ${devicesList.length}`;
  $('#link-count').textContent = `Соединений: ${lab.links.length}`;
  $('#start-all').disabled = isReal || !devicesList.some(canStartNode);
  $('#stop-all').disabled = isReal || !devicesList.some(canStopNode);
  $('#configurations').disabled = false;

  const pill = $('#lab-health-pill');
  if (pill) {
    if (isReal) {
      const configured = lab.nodes.filter((n) => n.realAccess?.host).length;
      if (!lab.nodes.length) {
        pill.className = 'health-pill';
        pill.textContent = 'Реальная сеть: 0 устройств';
      } else if (issues.length) {
        pill.className = 'health-pill warn';
        pill.textContent = `Офлайн: ${issues.length} · ${running}/${configured} онлайн`;
      } else {
        pill.className = running && running === configured ? 'health-pill ok' : 'health-pill';
        pill.textContent = `${running}/${configured} онлайн · ${lab.links.length} связей`;
      }
    } else if (!devicesList.length) {
      pill.className = 'health-pill';
      pill.textContent = `Узлов: ${lab.nodes.length}`;
    } else if (issues.length) {
      pill.className = 'health-pill warn';
      pill.textContent = `Проблем: ${issues.length} · ${running}/${devicesList.length} CHR`;
    } else if (running === devicesList.length) {
      pill.className = 'health-pill ok';
      pill.textContent = `${running}/${devicesList.length} CHR готовы · ${lab.links.length} связей`;
    } else {
      pill.className = 'health-pill';
      pill.textContent = `${running}/${devicesList.length} CHR · ${lab.links.length} связей`;
    }
  }
  const sub = $('#canvas-subtitle');
  if (sub) {
    const curG = currentGroupId ? groupById(currentGroupId) : null;
    sub.textContent = curG
      ? `Подкарта «${curG.name}»${curG.comment ? ` · ${curG.comment}` : ''} · Двойной клик по карточке — консоль/переход`
      : (compactPorts
        ? `Компактный режим: показаны занятые порты · Узлов: ${lab.nodes.length}, связей: ${lab.links.length}`
        : `Полный режим: показаны все интерфейсы · Узлов: ${lab.nodes.length}, связей: ${lab.links.length}`);
  }
  renderBreadcrumbs();
  $('#filter-count-all').textContent = lab.nodes.length;
  $('#filter-count-running').textContent = activeCount;
  const issuesCountEl = $('#filter-count-issues');
  issuesCountEl.textContent = issues.length;
  issuesCountEl.closest('.filter-pill')?.classList.toggle('has-issues', issues.length > 0);
  for (const pillBtn of document.querySelectorAll('.filter-pill[data-filter]')) {
    pillBtn.classList.toggle('is-active', pillBtn.dataset.filter === inventoryFilter);
  }
  $('#clear-selection').hidden = !selected;
  const batchBar = $('#batch-bar');
  if (batchBar) {
    batchBar.hidden = nodeSelection.size < 2;
    $('#batch-count').textContent = `Выбрано: ${nodeSelection.size}`;
  }

  renderConfigurationControls();
  if (typeof refreshVlanXraySelect === 'function') refreshVlanXraySelect();
  renderInventory();
  renderCanvas();
  renderDetails();
  renderNodeMenu();
  if (atlasOpen) renderPrintAtlas();
}

function renderBreadcrumbs() {
  const nav = $('#canvas-breadcrumbs');
  const titleEl = $('#canvas-title');
  if (!nav) return;
  const groups = lab.groups || [];
  if (!currentGroupId && !groups.length) {
    nav.hidden = true;
    nav.innerHTML = '';
    if (titleEl) titleEl.textContent = 'Топология';
    return;
  }
  const chain = currentGroupId ? groupChain(currentGroupId) : [];
  if (titleEl) titleEl.textContent = chain.length ? chain.at(-1).name : 'Топология';
  nav.hidden = false;
  const parts = [`<button type="button" class="crumb ${!currentGroupId ? 'is-current' : ''}" data-crumb-group="">Главная схема</button>`];
  chain.forEach((g, idx) => {
    const last = idx === chain.length - 1;
    parts.push(`<span class="crumb-sep">›</span><button type="button" class="crumb ${last ? 'is-current' : ''}" data-crumb-group="${escapeText(g.id)}">${escapeText(g.name)}</button>`);
  });
  nav.innerHTML = parts.join('');
}

function renderInventory() {
  const active = document.activeElement;
  const focus = inventoryList.contains(active) ? active.dataset : {};
  const query = inventorySearch.trim().toLowerCase();
  const matchesFilter = (node) => {
    if (inventoryFilter === 'running' && node.status !== 'running') return false;
    if (inventoryFilter === 'issues' && !hasIssue(node)) return false;
    if (!query) return true;
    return [node.name, modelOf(node), commentOf(node)].some((text) => text.toLowerCase().includes(query));
  };
  const html = inventoryGroups.map((group) => {
    const nodes = lab.nodes.filter((node) => group.match(node) && matchesFilter(node));
    if (!nodes.length) return '';
    const expanded = query || inventoryFilter !== 'all' || !collapsedGroups.has(group.id);
    const startIds = nodes.filter((n) => hasPowerControls(n) && canStartNode(n)).map((n) => n.id);
    const stopIds = nodes.filter((n) => hasPowerControls(n) && canStopNode(n)).map((n) => n.id);
    const groupActions = (startIds.length || stopIds.length) ? `<div class="device-group-actions">
      ${startIds.length ? `<button type="button" class="mini-icon-btn" data-group-power="start" data-group-id="${group.id}" title="Запустить группу (${startIds.length})">${icon('play')}</button>` : ''}
      ${stopIds.length ? `<button type="button" class="mini-icon-btn" data-group-power="stop" data-group-id="${group.id}" title="Остановить группу (${stopIds.length})">${icon('stop')}</button>` : ''}
    </div>` : '';
    return `<li class="device-group">
      <div class="device-group-head">
        <button type="button" class="device-group-toggle" data-group="${group.id}" aria-expanded="${expanded}" aria-controls="group-${group.id}">
          ${icon('chevron')}${icon(group.symbol)}<span>${group.label}</span><small class="count">${nodes.length}</small>
        </button>
        ${groupActions}
      </div>
      <ul class="device-group-items" id="group-${group.id}" ${expanded ? '' : 'hidden'}>
        ${nodes.map((node) => {
          const kind = kindOf(node);
          const tier = tierOf(node);
          const grp = node.groupId && groupById(node.groupId);
          const subtitle = [grp ? `📁 ${grp.name}` : '', modelOf(node) !== 'CHR' ? modelOf(node) : '', commentOf(node)].filter(Boolean).join(' · ');
          const issue = hasIssue(node);
          return `<li class="device-row ${nodeSelection.has(node.id) ? 'is-selected' : ''}">
            <button type="button" class="device-select" data-node="${node.id}" aria-haspopup="menu" aria-pressed="${nodeSelection.has(node.id)}">
              <span class="node-icon ${kind} tier-${tier} ${node.role === 'Клиент' ? 'client' : ''}">${icon(tier === 'wifi' ? 'wifi' : kind)}</span>
              <span class="label"><strong>${escapeText(node.name)}</strong>${subtitle
                ? `<small class="device-comment">${escapeText(subtitle)}</small>` : ''}</span>
              <i class="status-dot ${issue && node.status === 'running' ? 'warn' : node.status}" title="${escapeText(node.managementError || node.error || labels[node.status])}"></i>
            </button>
            <div class="device-row-actions">
              ${node.console ? `<button type="button" class="mini-icon-btn" data-row-action="console" data-node-id="${node.id}" title="Консоль QEMU">${icon('terminal')}</button>` : ''}
              ${hasPowerControls(node) ? `<button type="button" class="mini-icon-btn" data-row-action="${canStartNode(node) ? 'start' : 'stop'}" data-node-id="${node.id}" title="${canStartNode(node) ? 'Запустить' : 'Остановить'}" ${node.status === 'stopping' ? 'disabled' : ''}>${icon(canStartNode(node) ? 'play' : 'stop')}</button>` : ''}
            </div>
          </li>`;
        }).join('')}
      </ul>
    </li>`;
  }).join('');
  inventoryList.innerHTML = html || '<li class="inspect-empty" style="padding:14px">Ничего не найдено</li>';
  if (focus.group) inventoryList.querySelector(`[data-group="${focus.group}"]`)?.focus({ preventScroll: true });
  if (focus.node) inventoryList.querySelector(`[data-node="${focus.node}"]`)?.focus({ preventScroll: true });
}

function cardRenderedHeight(node) {
  const shown = visiblePorts(node).length;
  const extra = shown < node.ports.length || (compactPorts && expandedCards.has(node.id) && node.ports.length > 3) ? 28 : 0;
  return 68 + 23 * shown + extra;
}

function viewItems() {
  const directNodes = lab.nodes.filter(isNodeDirectlyVisible);
  const directIds = new Set(directNodes.map((n) => n.id));
  const groups = groupsVisibleInView();
  const collapsedGroupsInView = groups.filter((g) => !g.expanded);
  const expandedGroupsInView = groups.filter((g) => Boolean(g.expanded));
  const ghostMap = new Map();
  if (currentGroupId) {
    for (const link of lab.links) {
      const aIn = directIds.has(link.a[0]);
      const bIn = directIds.has(link.b[0]);
      if (aIn && !bIn) {
        const gNode = nodeById(link.b[0]);
        if (gNode) {
          if (!ghostMap.has(gNode.id)) ghostMap.set(gNode.id, { node: gNode, ports: new Set() });
          ghostMap.get(gNode.id).ports.add(link.b[1]);
        }
      } else if (bIn && !aIn) {
        const gNode = nodeById(link.a[0]);
        if (gNode) {
          if (!ghostMap.has(gNode.id)) ghostMap.set(gNode.id, { node: gNode, ports: new Set() });
          ghostMap.get(gNode.id).ports.add(link.a[1]);
        }
      }
    }
  }
  const ghosts = [...ghostMap.values()];
  return { directNodes, directIds, groups, collapsedGroupsInView, expandedGroupsInView, ghosts };
}

function visiblePortsForView(node, ghostPortsSet = null) {
  if (ghostPortsSet) {
    if (expandedCards.has(node.id)) return node.ports;
    return node.ports.filter((p) => ghostPortsSet.has(p) || (armed && armed[0] === node.id && armed[1] === p));
  }
  return visiblePorts(node);
}

function computeDisplayLayout() {
  displayLayout = new Map();
  const { directNodes, ghosts } = viewItems();
  if (!currentGroupId) {
    submapShift = { gid: null, x: 0, y: 0 };
  } else if (submapShift.gid !== currentGroupId) {
    const minInnerX = directNodes.length ? Math.min(...directNodes.map((n) => n.x)) : 40;
    const targetY = ghosts.length ? 215 : 40;
    const minInnerY = directNodes.length ? Math.min(...directNodes.map((n) => n.y)) : targetY;
    submapShift = {
      gid: currentGroupId,
      x: directNodes.length ? (40 - minInnerX) : 0,
      y: directNodes.length ? (targetY - minInnerY) : 0,
    };
  }
  const shiftX = submapShift.x;
  const shiftY = submapShift.y;

  // Размещаем Ghost-порталы аккуратным верхним рядом
  ghosts.forEach((g, idx) => {
    displayLayout.set(g.node.id, { x: 40 + idx * 215, y: 26, isGhost: true, ghostPorts: g.ports });
  });

  if (!directNodes.length) return;
  const shifted = directNodes.map((n) => ({ ...n, x: n.x + shiftX, y: n.y + shiftY }));
  const sorted = shifted.sort((a, b) => a.x - b.x || a.y - b.y || a.id - b.id);
  const lanes = [];
  for (const node of sorted) {
    let lane = lanes.find((entry) => Math.abs(entry.x - node.x) < 165);
    if (!lane) {
      lane = { x: node.x, nodes: [] };
      lanes.push(lane);
    }
    lane.nodes.push(node);
  }
  const expandCollision = !compactPorts || expandedCards.size > 0;
  for (const lane of lanes) {
    lane.nodes.sort((a, b) => a.y - b.y || a.id - b.id);
    let cursorY = -Infinity;
    for (const node of lane.nodes) {
      const y = expandCollision ? Math.max(node.y, cursorY) : node.y;
      displayLayout.set(node.id, { x: node.x, y });
      cursorY = y + cardRenderedHeight(node) + 22;
    }
  }
}

function groupPosition(grp) {
  if (gesture?.kind === 'move-group' && gesture.gid === grp.id) return { x: gesture.x, y: gesture.y };
  return { x: grp.x + submapShift.x, y: grp.y + submapShift.y };
}

function dimensions() {
  computeDisplayLayout();
  const { directNodes, collapsedGroupsInView, ghosts } = viewItems();
  const xs = [
    ...directNodes.map((n) => (displayLayout.get(n.id)?.x ?? n.x) + 216),
    ...ghosts.map((g) => (displayLayout.get(g.node.id)?.x ?? 0) + 216),
    ...collapsedGroupsInView.map((g) => groupPosition(g).x + 240),
  ];
  const ys = [
    ...directNodes.map((n) => (displayLayout.get(n.id)?.y ?? n.y) + cardRenderedHeight(n) + 40),
    ...ghosts.map((g) => (displayLayout.get(g.node.id)?.y ?? 0) + 190),
    ...collapsedGroupsInView.map((g) => groupPosition(g).y + 150),
  ];
  return {
    width: Math.max(1180, ...xs),
    height: Math.max(720, ...ys),
  };
}

function sizeWorld() {
  const { width, height } = dimensions();
  if (autoFit) scale = Math.max(.31, Math.min(1, (viewport.clientWidth - 16) / width, (viewport.clientHeight - 16) / height));
  world.style.width = `${width}px`;
  world.style.height = `${height}px`;
  world.style.zoom = scale;
  world.style.marginInline = width * scale < viewport.clientWidth ? 'auto' : '0';
  $('#zoom-level').textContent = `${Math.round(scale * 100)}%`;
}

function displayPosition(node) {
  if (gesture?.kind === 'move') return gesture.positions.get(node.id) || displayLayout.get(node.id) || node;
  if (gesture?.kind === 'move-frame' && gesture.positions.has(node.id)) return gesture.positions.get(node.id);
  return displayLayout.get(node.id) || node;
}

function portSide(endpoint, peer) {
  if (!peer) return 'right';
  const a = displayPosition(nodeById(endpoint[0]));
  const peerNode = nodeById(peer[0]);
  const collapsed = topCollapsedGroupOnCurrentView(peerNode);
  const b = collapsed ? groupPosition(collapsed) : displayPosition(peerNode);
  return b.x < a.x - 26 ? 'left' : 'right';
}

function anchor(endpoint, peer) {
  const node = nodeById(endpoint[0]);
  const collapsed = topCollapsedGroupOnCurrentView(node);
  if (collapsed) {
    const gp = groupPosition(collapsed);
    const peerObj = peer ? (topCollapsedGroupOnCurrentView(nodeById(peer[0])) ? groupPosition(topCollapsedGroupOnCurrentView(nodeById(peer[0]))) : displayPosition(nodeById(peer[0]))) : null;
    const right = !peerObj || peerObj.x >= gp.x;
    return { x: gp.x + (right ? 204 : 0), y: gp.y + 56, direction: right ? 1 : -1 };
  }
  const location = displayPosition(node);
  const side = portSide(endpoint, peer);
  const key = `${node.id}:${endpoint[1]}`;
  let yOffset;
  if (portOffsetCache && portOffsetCache.has(key)) {
    yOffset = portOffsetCache.get(key);
  } else {
    const btn = devices.querySelector(`.port[data-id="${node.id}"][data-port="${endpoint[1]}"]`);
    yOffset = btn ? (btn.offsetTop + 11.5) : (64 + Math.max(0, visiblePortsForView(node, location.ghostPorts).indexOf(endpoint[1])) * 23);
  }
  return { x: location.x + (side === 'right' ? 172 : 0), y: location.y + yOffset, direction: side === 'right' ? 1 : -1 };
}

function curve(a, b) {
  if (edgeStyle === 'straight') return `M ${a.x} ${a.y} L ${b.x} ${b.y}`;
  if (edgeStyle === 'ortho') {
    const mx = Math.round((a.x + b.x) / 2);
    const r = Math.min(12, Math.abs(b.x - a.x) / 2, Math.abs(b.y - a.y) / 2);
    if (r < 2) return `M ${a.x} ${a.y} L ${mx} ${a.y} L ${mx} ${b.y} L ${b.x} ${b.y}`;
    const sx = b.x >= a.x ? 1 : -1;
    const sy = b.y >= a.y ? 1 : -1;
    return `M ${a.x} ${a.y} L ${mx - sx * r} ${a.y} Q ${mx} ${a.y} ${mx} ${a.y + sy * r} L ${mx} ${b.y - sy * r} Q ${mx} ${b.y} ${mx + sx * r} ${b.y} L ${b.x} ${b.y}`;
  }
  const offset = Math.min(120, Math.max(14, Math.abs(b.x - a.x) * .45, Math.abs(b.y - a.y) * .18));
  return `M ${a.x} ${a.y} C ${a.x + a.direction * offset} ${a.y}, ${b.x + b.direction * offset} ${b.y}, ${b.x} ${b.y}`;
}

function applyTopologyHighlight(nodeId = hoveredNodeId) {
  hoveredNodeId = nodeId;
  const activeNodes = new Set();
  const activePorts = new Set();
  const activeLinks = new Set();
  if (nodeId !== null && nodeById(nodeId)) {
    activeNodes.add(nodeId);
    for (const link of lab.links) {
      if (link.a[0] === nodeId || link.b[0] === nodeId) {
        activeLinks.add(link.id);
        activeNodes.add(link.a[0]);
        activeNodes.add(link.b[0]);
        activePorts.add(`${link.a[0]}:${link.a[1]}`);
        activePorts.add(`${link.b[0]}:${link.b[1]}`);
      }
    }
  }
  const hasHover = activeNodes.size > 0;
  for (const card of devices.children) {
    if (!card.dataset.card) continue;
    const id = Number(card.dataset.card);
    card.classList.toggle('topology-focus', hasHover && activeNodes.has(id));
    card.classList.toggle('topology-dimmed', hasHover && !activeNodes.has(id));
  }
  for (const btn of devices.querySelectorAll('.port')) {
    btn.classList.toggle('topology-focus', hasHover && activePorts.has(`${btn.dataset.id}:${btn.dataset.port}`));
  }
  for (const path of cables.querySelectorAll('.cable-visible')) {
    const linkId = path.dataset.linkVisible;
    const bundleIds = path.dataset.bundleLinks ? path.dataset.bundleLinks.split(',') : [linkId];
    const hit = bundleIds.some((id) => activeLinks.has(id));
    path.classList.toggle('topology-focus', hasHover && hit);
    path.classList.toggle('topology-dimmed', hasHover && !hit);
  }
}

function renderCables() {
  portOffsetCache = new Map();
  for (const btn of devices.querySelectorAll('.port')) {
    portOffsetCache.set(`${btn.dataset.id}:${btn.dataset.port}`, btn.offsetTop + 11.5);
  }
  const { directIds, ghosts } = viewItems();
  const ghostIds = new Set(ghosts.map((g) => g.node.id));
  const visSet = new Set([...directIds, ...ghostIds]);
  const singleLinks = [];
  const bundles = new Map();

  for (const link of lab.links) {
    const aNode = nodeById(link.a[0]);
    const bNode = nodeById(link.b[0]);
    const aCol = topCollapsedGroupOnCurrentView(aNode);
    const bCol = topCollapsedGroupOnCurrentView(bNode);
    const aKey = aCol ? `g:${aCol.id}` : (visSet.has(link.a[0]) ? `n:${link.a[0]}:${link.a[1]}` : null);
    const bKey = bCol ? `g:${bCol.id}` : (visSet.has(link.b[0]) ? `n:${link.b[0]}:${link.b[1]}` : null);
    if (!aKey || !bKey) continue;
    if (aCol && bCol && aCol.id === bCol.id) continue; // внутренний кабель свёрнутой подкарты скрыт
    if (!currentGroupId && !aCol && !bCol) {
      singleLinks.push(link);
      continue;
    }
    if (currentGroupId && !aCol && !bCol && (directIds.has(link.a[0]) || directIds.has(link.b[0]))) {
      singleLinks.push(link);
      continue;
    }
    const pairKey = [aKey, bKey].sort().join('--');
    if (!bundles.has(pairKey)) bundles.set(pairKey, []);
    bundles.get(pairKey).push(link);
  }

  const xrayMap = new Map();
  if (vlanXrayId && auditReport?.vlanXray?.[vlanXrayId]) {
    for (const entry of auditReport.vlanXray[vlanXrayId]) xrayMap.set(entry.linkId, entry);
  }
  const xrayClass = (lid) => {
    if (!vlanXrayId) return '';
    const hit = xrayMap.get(lid);
    if (hit) {
      if (hit.mismatch) return 'audit-error';
      return (hit.aMode === 'tagged' || hit.bMode === 'tagged') ? 'vlan-tagged' : 'vlan-untagged';
    }
    const lnk = lab.links.find((l) => l.id === lid);
    if (lnk) {
      const vid = Number(vlanXrayId);
      const na = nodeById(lnk.a[0]), nb = nodeById(lnk.b[0]);
      const matchSpec = (s) => String(s || '').split(',').some((p) => Number(p.trim()) === vid);
      const pa = na?.portPlan?.[String(lnk.a[1])], pb = nb?.portPlan?.[String(lnk.b[1])];
      const inPort = (pe) => pe && (Number(pe.pvid) === vid || (pe.vlans || []).map(Number).includes(vid));
      const inCmt = (n) => new RegExp(`VLAN\\s+${vid}\\b`, 'i').test(n?.comment || '');
      if (matchSpec(lnk.vlans) || inPort(pa) || inPort(pb) || inCmt(na) || inCmt(nb)) return 'vlan-tagged';
    }
    return 'vlan-dim';
  };

  const inferSpeedTag = (link) => {
    if (link.speedMbps) return link.speedMbps >= 1000 ? `${link.speedMbps / 1000}G` : `${link.speedMbps}M`;
    const pa = portName(nodeById(link.a[0]), link.a[1]).toLowerCase();
    const pb = portName(nodeById(link.b[0]), link.b[1]).toLowerCase();
    const pair = `${pa} ${pb}`;
    if (pair.includes('qsfp28')) return '100G';
    if (pair.includes('qsfp') || pair.includes('fo1/')) return '40G';
    if (pair.includes('sfp28')) return '25G';
    if (pair.includes('sfp-sfpplus') || pair.includes('sfp+') || pair.includes('te1/')) return '10G';
    return '';
  };

  const inferMediaCls = (link, spTag) => {
    if (uiMode !== 'design') return '';
    if (activeLayer === 'l2') return link.lag ? 'media-dac' : (link.vlans ? 'media-fiber-sm' : '');
    if (activeLayer === 'l3') return '';
    if (link.media && link.media !== 'auto') return `media-${link.media}`;
    if (spTag === '100G' || spTag === '40G') return 'media-dac';
    if (spTag === '25G' || spTag === '10G') return 'media-fiber-sm';
    return 'media-copper';
  };

  const singleSvg = singleLinks.map((link) => {
    const aPt = anchor(link.a, link.b);
    const bPt = anchor(link.b, link.a);
    const path = curve(aPt, bPt);
    const cap = lab.captures?.[link.id]?.active ? 'capturing' : '';
    const imp = (link.delayMs || link.jitterMs || link.lossPct) ? 'impaired' : '';
    const aud = auditMismatchLinkIds.has(link.id) ? 'audit-error' : '';
    const xcls = xrayClass(link.id);
    const spTag = inferSpeedTag(link);
    const mediaCls = inferMediaCls(link, spTag);
    const pathCls = pathTrace?.linkIds?.has(link.id) ? 'path-hit' : '';
    const stateCls = link.disabled ? 'disabled' : (linkUp(link) ? 'running' : '');
    let cadLabel = '';
    const mx = Math.round((aPt.x + bPt.x) / 2);
    const my = Math.round((aPt.y + bPt.y) / 2);
    if (uiMode === 'design') {
      let txt = '';
      if (activeLayer === 'l1') {
        txt = [link.label, spTag, link.lengthM ? `${link.lengthM}м` : ''].filter(Boolean).join('·');
      } else if (activeLayer === 'l2') {
        const vTxt = link.vlans && typeof vlanDisplayLabel === 'function' && /^\d+$/.test(String(link.vlans).trim())
          ? vlanDisplayLabel(link.vlans.trim())
          : (link.vlans ? `V:${link.vlans}` : '');
        txt = [link.lag, vTxt].filter(Boolean).join('·');
      }
      if (txt) {
        const w = Math.max(28, txt.length * 6.5 + 10);
        cadLabel = `<g class="cable-badge-pill" transform="translate(${mx},${my - 8})"><rect x="${-w / 2}" y="-8" width="${w}" height="16"></rect><text>${escapeText(txt)}</text></g>`;
      }
    } else if (linkUp(link)) {
      const bps = lab.linkStats?.[link.id]?.bps || 0;
      if (bps >= 1000) {
        const txt = bps >= 1e6 ? `${(bps / 1e6).toFixed(1)}M` : `${Math.round(bps / 1000)}K`;
        const w = txt.length * 6.5 + 10;
        cadLabel = `<g class="cable-badge-pill is-live" transform="translate(${mx},${my - 8})"><rect x="${-w / 2}" y="-8" width="${w}" height="16"></rect><text>${txt}</text></g>`;
      }
    }
    return `<path class="cable" data-link="${link.id}" d="${path}" tabindex="0" role="button"
             aria-label="${portLabel(link.a)} — ${portLabel(link.b)}"></path>
      <path class="cable-visible ${selectionIs('link', link.id) ? 'selected' : ''} ${stateCls} ${mediaCls} ${pathCls} ${imp} ${aud} ${xcls} ${cap}"
            data-link-visible="${link.id}" d="${path}" aria-hidden="true"></path>${cadLabel}`;
  }).join('');

  const bundleSvg = [...bundles.values()].map((list) => {
    const rep = list[0];
    const aPt = anchor(rep.a, rep.b);
    const bPt = anchor(rep.b, rep.a);
    const path = curve(aPt, bPt);
    const anyUp = list.some((l) => linkUp(l));
    const allDisabled = list.every((l) => l.disabled);
    const anyImpaired = list.some((l) => l.delayMs || l.jitterMs || l.lossPct);
    const anyAuditErr = list.some((l) => auditMismatchLinkIds.has(l.id));
    const xcls = vlanXrayId ? (list.some((l) => xrayClass(l.id) !== 'vlan-dim') ? 'vlan-tagged' : 'vlan-dim') : '';
    const spTag = inferSpeedTag(rep);
    const mediaCls = inferMediaCls(rep, spTag);
    const stateCls = allDisabled ? 'disabled' : (anyUp ? 'running' : '');
    const idsStr = list.map((l) => l.id).join(',');
    const midX = Math.round((aPt.x + bPt.x) / 2);
    const midY = Math.round((aPt.y + bPt.y) / 2);
    const badgeTxt = uiMode === 'design' && activeLayer === 'l2' && list.length > 1
      ? `LAG×${list.length}`
      : (uiMode === 'design' && activeLayer === 'l1' && spTag && list.length > 1 ? `${spTag}×${list.length}` : (list.length > 1 ? `×${list.length}` : ''));
    const badge = badgeTxt
      ? `<g class="cable-bundle-badge" transform="translate(${midX},${midY})"><rect x="${-Math.max(15, badgeTxt.length * 4 + 6)}" y="-9" width="${Math.max(30, badgeTxt.length * 8 + 12)}" height="18"></rect><text>${escapeText(badgeTxt)}</text></g>`
      : '';
    return `<path class="cable" data-link="${rep.id}" d="${path}" tabindex="0" role="button"
             aria-label="Связка (${list.length})"></path>
      <path class="cable-visible bundle ${list.some((l) => selectionIs('link', l.id)) ? 'selected' : ''} ${stateCls} ${mediaCls} ${anyImpaired ? 'impaired' : ''} ${anyAuditErr ? 'audit-error' : ''} ${xcls}"
            data-link-visible="${rep.id}" data-bundle-links="${idsStr}" d="${path}" aria-hidden="true"></path>${badge}`;
  }).join('');

  cables.innerHTML = singleSvg + bundleSvg;
  portOffsetCache = null;
  if (hoveredNodeId !== null) applyTopologyHighlight(hoveredNodeId);
}

function formatBps(bps) {
  if (bps == null) return '';
  if (bps >= 1e9) return `${(bps / 1e9).toFixed(2)} Гбит/с`;
  if (bps >= 1e6) return `${(bps / 1e6).toFixed(1)} Мбит/с`;
  if (bps >= 1e3) return `${(bps / 1e3).toFixed(0)} кбит/с`;
  return `${bps} бит/с`;
}

function matchLivePort(node, label) {
  const ports = node.liveMonitor?.ports;
  if (!ports) return null;
  if (ports[label]) return { name: label, data: ports[label] };
  for (const [k, v] of Object.entries(ports)) {
    if (v?.defaultName && v.defaultName === label) return { name: k, data: v };
  }
  return null;
}

function renderCardHtml(node, opts = {}) {
  const { isGhost = false, ghostPorts = null } = opts;
  const isReal = workspaceScope === 'real';
  const kind = kindOf(node);
  const tier = tierOf(node);
  const client = node.role === 'Клиент' ? 'client' : '';
  const issue = hasIssue(node);
  const shown = visiblePortsForView(node, ghostPorts);
  const hiddenCount = node.ports.length - shown.length;
  const isExpanded = expandedCards.has(node.id);
  const ports = shown.map((port) => {
    const endpoint = [node.id, port];
    const link = linkAt(endpoint);
    const peer = link && farPort(link, endpoint);
    const peerNode = peer && nodeById(peer[0]);
    const peerGroup = peerNode && topCollapsedGroupOnCurrentView(peerNode);
    const peerText = peerGroup ? peerGroup.name : peerNode?.name;
    const label = portName(node, port);
    const liveMatch = isReal ? matchLivePort(node, label) : null;
    const livePort = liveMatch?.data || null;
    const realPortCls = livePort ? (livePort.up ? 'real-up' : 'real-down') : '';
    const rateTip = livePort && (livePort.rxBps != null || livePort.txBps != null)
      ? ` · ↓${formatBps(livePort.rxBps || 0)} ↑${formatBps(livePort.txBps || 0)}` : '';
    const portTip = livePort
      ? `${liveMatch.name}: ${livePort.up ? 'UP' : 'DOWN'}${livePort.disabled ? ' (disabled)' : ''}${rateTip}${livePort.comment ? ` · ${livePort.comment}` : ''}`
      : (peer ? portLabel(peer) : 'Свободный порт');
    return `<button class="port ${link ? 'wired' : ''} ${link && linkUp(link) ? 'live' : ''} ${realPortCls} ${samePort(armed, endpoint) ? 'armed' : ''}"
                   data-id="${node.id}" data-port="${port}" data-side="${portSide(endpoint, peer)}"
                   aria-label="${portLabel(endpoint)}" title="${escapeText(portTip)}">
              <span class="port-name">${escapeText(label)}</span>
              ${peerText ? `<span class="port-peer">${escapeText(peerText)}</span>` : ''}
            </button>`;
  }).join('');
  const modelLabel = isGhost ? '↗ Внешний (портал)' : (kind === 'router' ? (modelOf(node) || 'CHR') : (kind === 'device' ? (node.model || 'Оборудование') : kinds[kind].label));
  const devRole = node.modelInfo?.hardware?.role;
  const cardIconName = kind === 'device' ? (devRole === 'ap' ? 'wifi' : (devRole === 'router' ? 'router' : (devRole === 'server' ? 'pc' : 'switch'))) : kind;
  const realHost = isReal ? node.realAccess?.host : '';
  const realWebUrl = (isReal && realHost) ? `${node.realAccess?.useHttps || node.realAccess?.port === 443 ? 'https' : 'http'}://${realHost}/` : null;
  const httpUrl = !isReal && node.status === 'running' && node.ready?.includes('http') ? `${location.protocol}//${location.hostname}:${node.http}/` : realWebUrl;
  const quickBar = `<div class="card-quick">
    ${isReal && realHost ? `<button type="button" data-quick="real-poll" data-id="${node.id}" title="Опросить устройство">${icon('network')}</button>` : ''}
    ${!isReal && node.console ? `<button type="button" data-quick="console" data-id="${node.id}" title="Консоль QEMU">${icon('terminal')}</button>` : ''}
    ${httpUrl ? `<a href="${httpUrl}" target="_blank" rel="noopener noreferrer" title="Открыть WebFig">${icon('external')}</a>` : ''}
    ${!isReal && hasPowerControls(node) ? `<button type="button" data-quick="${canStartNode(node) ? 'start' : 'stop'}" data-id="${node.id}" title="${canStartNode(node) ? 'Запустить' : 'Остановить'}" ${node.status === 'stopping' ? 'disabled' : ''}>${icon(canStartNode(node) ? 'play' : 'stop')}</button>` : ''}
    <button type="button" data-quick="menu" data-id="${node.id}" title="Действия">${icon('more')}</button>
  </div>`;
  const expandBtn = (hiddenCount > 0 || (compactPorts && isExpanded && node.ports.length > 3))
    ? `<button type="button" class="card-more-ports" data-toggle-ports="${node.id}">${isExpanded
      ? (isGhost ? 'Свернуть порты' : 'Свернуть свободные')
      : (isGhost ? `Все порты (${node.ports.length}п)` : `+${hiddenCount} свободных (${node.ports.length}п)`)}</button>`
    : '';
  const pos = displayPosition(node);
  const wf = node.liveMonitor?.wifi;
  const realBadge = (workspaceScope === 'real' && node.liveMonitor)
    ? (node.liveMonitor.online
      ? (wf
        ? `🟢 ${node.liveMonitor.rttMs ?? 0}ms · 📶 ${wf.clients ?? 0} кл.${wf.ssids?.[0] ? ` · ${wf.ssids[0]}` : ''}`
        : `🟢 ${node.liveMonitor.rttMs ?? 0}ms${node.liveMonitor.cpuLoad !== undefined ? ` · CPU ${node.liveMonitor.cpuLoad}%` : ''}${node.liveMonitor.temperature ? ` · ${node.liveMonitor.temperature}°C` : ''}`)
      : '🔴 Offline')
    : (workspaceScope === 'real' ? (node.realAccess?.host ? `🔌 ${node.realAccess.host}` : '⚪ Без IP') : '');
  const l3Badge = realBadge || ((uiMode === 'design' && activeLayer === 'l3')
    ? (node.mgmtIp || node.gateway || node.network?.address || (tier === 'core' ? 'L3 Core / VRRP' : ''))
    : '');
  const l3Dim = (uiMode === 'design' && activeLayer === 'l3' && kind === 'switch') ? 'is-dimmed' : '';
  return `<article class="card ${isGhost ? 'ghost' : ''} ${client} tier-${tier} kind-${kind} ${issue ? 'has-issue' : ''} ${l3Dim} ${nodeSelection.has(node.id) ? 'selected' : ''} ${pathTrace?.nodeIds?.has(node.id) ? 'path-hit' : ''}" data-card="${node.id}"
                  style="top:${pos.y}px;left:${pos.x}px">
    ${quickBar}
    <button class="card-head" data-id="${node.id}" aria-label="${escapeText(node.name)}, ${labels[node.status]}" aria-haspopup="menu" aria-pressed="${nodeSelection.has(node.id)}">
      <span class="node-icon ${kind} tier-${tier} ${client}">${icon(cardIconName)}</span>
      <span class="card-title-wrap">
        <span class="title">${escapeText(node.name)}</span>
        <span class="model-badge">${escapeText(l3Badge || modelLabel)}</span>
      </span>
      <i class="status-dot ${issue && node.status === 'running' ? 'warn' : node.status}" title="${escapeText(node.managementError || node.error || labels[node.status])}"></i>
    </button>
    <div class="card-ports">${ports}${expandBtn}</div>
  </article>`;
}

function renderGroupCardHtml(grp) {
  const members = nodesInGroupTree(grp.id);
  const pwr = members.filter(hasPowerControls);
  const up = pwr.filter((n) => n.status === 'running').length;
  const issues = members.filter(hasIssue).length;
  const pos = groupPosition(grp);
  const badgeCls = issues ? 'warn' : (up === pwr.length && pwr.length ? '' : 'live');
  const badgeTxt = issues ? `⚠ ${issues} пробл.` : (pwr.length ? `${up}/${pwr.length} раб.` : `${members.length} устр.`);
  return `<article class="group-card ${issues ? 'has-issue' : ''} ${selectionIs('group', grp.id) ? 'selected' : ''}" data-group-card="${escapeText(grp.id)}" style="top:${pos.y}px;left:${pos.x}px">
    <div class="group-card-head" data-group-drag="${escapeText(grp.id)}">
      <span class="group-card-icon">${icon('folder')}</span>
      <div style="min-width:0">
        <div class="group-card-title">${escapeText(grp.name)}</div>
        <div class="group-card-sub">${escapeText(grp.comment || `${members.length} устройств`)}</div>
      </div>
    </div>
    <div class="group-card-body">
      <div class="group-card-stats">
        <span>Устройств: <strong>${members.length}</strong></span>
        <span class="badge ${badgeCls}">${badgeTxt}</span>
      </div>
      <div class="group-card-actions">
        <button type="button" class="button confirm" data-open-group="${escapeText(grp.id)}">Открыть</button>
        <button type="button" class="button light" data-toggle-expand-group="${escapeText(grp.id)}" title="Развернуть прямо на схеме">⊞</button>
      </div>
    </div>
  </article>`;
}

function renderGroupFrameHtml(grp) {
  const members = nodesInGroupTree(grp.id).filter((n) => displayLayout.has(n.id));
  if (!members.length) return '';
  const xs = members.map((n) => displayPosition(n).x);
  const ys = members.map((n) => displayPosition(n).y);
  const x1 = Math.min(...xs) - 22;
  const y1 = Math.min(...ys) - 34;
  const x2 = Math.max(...xs) + 194;
  const y2 = Math.max(...members.map((n) => displayPosition(n).y + cardRenderedHeight(n))) + 20;
  return `<div class="group-frame" data-group-frame="${escapeText(grp.id)}" style="left:${x1}px;top:${y1}px;width:${x2 - x1}px;height:${y2 - y1}px">
    <div class="group-frame-head" data-frame-drag="${escapeText(grp.id)}">
      <span>${escapeText(grp.name)}</span>
      <button type="button" data-open-group="${escapeText(grp.id)}" title="Открыть отдельно">↗</button>
      <button type="button" data-toggle-expand-group="${escapeText(grp.id)}" title="Свернуть в блок">⊟</button>
    </div>
  </div>`;
}

function renderNoteHtml(note) {
  const cls = note.color && note.color !== 'yellow' ? `note-${note.color}` : '';
  return `<div class="canvas-note ${cls}" data-note-id="${escapeText(note.id)}" style="left:${note.x}px;top:${note.y}px">
    <div class="canvas-note-actions">
      <button type="button" data-edit-note="${escapeText(note.id)}" title="Изменить">✎</button>
      <button type="button" data-del-note="${escapeText(note.id)}" title="Удалить">×</button>
    </div>${escapeText(note.text)}</div>`;
}

function renderCanvas() {
  sizeWorld();
  const { directNodes, collapsedGroupsInView, expandedGroupsInView, ghosts } = viewItems();
  const notesHtml = !currentGroupId ? (lab.notes || []).map(renderNoteHtml).join('') : '';
  devices.innerHTML = [
    ...expandedGroupsInView.map(renderGroupFrameHtml),
    notesHtml,
    ...collapsedGroupsInView.map(renderGroupCardHtml),
    ...ghosts.map((g) => renderCardHtml(g.node, { isGhost: true, ghostPorts: g.ports })),
    ...directNodes.map((n) => renderCardHtml(n)),
  ].join('');
  renderCables();
  renderMinimap();
  hint();
}

function updateMinimapViewport() {
  const mm = $('#minimap');
  const cv = $('#minimap-canvas');
  const vpBox = $('#minimap-vp');
  if (!mm || mm.hidden || !cv || !vpBox) return;
  const wW = Math.max(1, world.offsetWidth || 1200);
  const wH = Math.max(1, world.offsetHeight || 800);
  const sx = cv.width / wW;
  const sy = cv.height / wH;
  vpBox.style.left = `${Math.max(0, (viewport.scrollLeft / scale) * sx)}px`;
  vpBox.style.top = `${Math.max(0, (viewport.scrollTop / scale) * sy)}px`;
  vpBox.style.width = `${Math.min(cv.width, (viewport.clientWidth / scale) * sx)}px`;
  vpBox.style.height = `${Math.min(cv.height, (viewport.clientHeight / scale) * sy)}px`;
}

function renderMinimap() {
  const mm = $('#minimap');
  const cv = $('#minimap-canvas');
  if (!mm || !cv) return;
  const { directNodes } = viewItems();
  if (!directNodes.length) { mm.hidden = true; return; }
  mm.hidden = false;
  const ctx = cv.getContext('2d');
  const W = cv.width;
  const H = cv.height;
  ctx.clearRect(0, 0, W, H);
  const wW = Math.max(1, world.offsetWidth || 1200);
  const wH = Math.max(1, world.offsetHeight || 800);
  const sx = W / wW;
  const sy = H / wH;
  const visSet = new Set(directNodes.map((n) => n.id));
  ctx.strokeStyle = 'rgba(100,116,139,.45)';
  ctx.lineWidth = 1;
  for (const l of lab.links) {
    if (!visSet.has(l.a[0]) || !visSet.has(l.b[0])) continue;
    const pa = displayPosition(nodeById(l.a[0]));
    const pb = displayPosition(nodeById(l.b[0]));
    ctx.beginPath();
    ctx.moveTo((pa.x + 86) * sx, (pa.y + 40) * sy);
    ctx.lineTo((pb.x + 86) * sx, (pb.y + 40) * sy);
    ctx.stroke();
  }
  for (const n of directNodes) {
    const p = displayPosition(n);
    ctx.fillStyle = nodeSelection.has(n.id) ? '#0284c7' : (n.status === 'running' ? '#0d9488' : '#64748b');
    ctx.fillRect(p.x * sx, p.y * sy, Math.max(4, 172 * sx), Math.max(3, 80 * sy));
  }
  updateMinimapViewport();
}

function computeShortestPath(fromId, toId) {
  if (fromId === toId) return null;
  const adj = new Map();
  for (const l of lab.links) {
    if (l.disabled) continue;
    if (!adj.has(l.a[0])) adj.set(l.a[0], []);
    if (!adj.has(l.b[0])) adj.set(l.b[0], []);
    adj.get(l.a[0]).push({ next: l.b[0], linkId: l.id });
    adj.get(l.b[0]).push({ next: l.a[0], linkId: l.id });
  }
  const q = [fromId];
  const prev = new Map([[fromId, null]]);
  while (q.length) {
    const cur = q.shift();
    if (cur === toId) break;
    for (const edge of (adj.get(cur) || [])) {
      if (!prev.has(edge.next)) {
        prev.set(edge.next, { parent: cur, linkId: edge.linkId });
        q.push(edge.next);
      }
    }
  }
  if (!prev.has(toId)) return null;
  const nodeIds = new Set([toId]);
  const linkIds = new Set();
  const chain = [nodeById(toId)?.name || String(toId)];
  let cur = toId;
  while (prev.get(cur)) {
    const step = prev.get(cur);
    linkIds.add(step.linkId);
    nodeIds.add(step.parent);
    chain.unshift(nodeById(step.parent)?.name || String(step.parent));
    cur = step.parent;
  }
  return { fromId, toId, nodeIds, linkIds, chain };
}

function hint() {
  $('#canvas-hint').textContent = armed
    ? `${portLabel(armed)} → выберите второй порт (можно нажать «+ свободных» на нужной карточке). Esc — отмена.`
    : nodeSelection.size > 1
      ? `Выделено устройств: ${nodeSelection.size}. Перетащите или используйте панель действий ниже.`
      : 'Нажмите два порта чтобы соединить, кликните по устройству для инспектора или ПКМ для меню.';
}

function renderLabOverview(root) {
  const isReal = workspaceScope === 'real';
  const devicesList = isReal ? lab.nodes : startable();
  const running = isReal
    ? lab.nodes.filter((n) => n.liveMonitor?.online).length
    : devicesList.filter((n) => n.status === 'running').length;
  const stopped = isReal
    ? lab.nodes.filter((n) => !n.realAccess?.host).length
    : devicesList.filter((n) => n.status === 'stopped').length;
  const starting = isReal
    ? lab.nodes.filter((n) => n.realAccess?.host && !n.liveMonitor).length
    : devicesList.filter((n) => ['starting', 'queued'].includes(n.status)).length;
  const issues = lab.nodes.filter(hasIssue);
  const modelCounts = new Map();
  for (const n of lab.nodes) {
    const key = kindOf(n) === 'router' ? (modelOf(n) || (isReal ? 'MikroTik' : 'CHR')) : kinds[kindOf(n)].label;
    modelCounts.set(key, (modelCounts.get(key) || 0) + 1);
  }
  root.innerHTML = `
    <div class="details-banner">
      <span class="detail-icon">${icon('network')}</span>
      <div><h3>${isReal ? 'Реальная сеть' : 'Обзор стенда'}</h3><p>${lab.nodes.length} устройств · ${lab.links.length} связей</p></div>
    </div>
    <div class="overview-grid">
      <div class="stat-card ok"><strong>${running}/${devicesList.length}</strong><span>${isReal ? 'Онлайн' : 'CHR работают'}</span></div>
      <div class="stat-card ${issues.length ? 'err' : ''}"><strong>${issues.length}</strong><span>${isReal ? 'Офлайн / Ошибка' : 'С проблемами'}</span></div>
      <div class="stat-card"><strong>${starting}</strong><span>${isReal ? 'Ждут опроса' : 'Запускаются'}</span></div>
      <div class="stat-card"><strong>${stopped}</strong><span>${isReal ? 'Без IP-доступа' : 'Остановлены'}</span></div>
    </div>
    <div class="detail-section">
      <h4>Состав по моделям</h4>
      <div class="model-chips">
        ${[...modelCounts.entries()].map(([name, cnt]) => `<span class="model-chip">${cnt}× ${escapeText(name)}</span>`).join('')}
      </div>
    </div>
    ${issues.length ? `<div class="detail-section"><h4>Требуют внимания</h4><ul class="issue-list">
      ${issues.map((n) => `<li><button type="button" data-focus-node="${n.id}"><strong>${escapeText(n.name)}</strong>: ${escapeText(n.managementError || n.error || n.scriptError || 'Ошибка')}</button></li>`).join('')}
    </ul></div>` : ''}
    ${(lab.groups || []).length ? `<div class="detail-section"><h4>Подкарты (${lab.groups.length})</h4><ul class="port-list">
      ${lab.groups.map((g) => {
        const mems = nodesInGroupTree(g.id);
        const pwr = mems.filter(hasPowerControls);
        const up = pwr.filter((n) => n.status === 'running').length;
        const gIss = mems.filter(hasIssue).length;
        return `<li>
          <button type="button" class="button-link" data-select-group="${escapeText(g.id)}" style="text-align:left;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
            📁 ${escapeText(g.name)} <small style="color:#668092">(${mems.length}${pwr.length ? `, ${up}/${pwr.length}` : ''}${gIss ? `, ⚠${gIss}` : ''})</small>
          </button>
          <span class="port-row-peer">
            <button type="button" class="button light submap-btn" data-toggle-expand-group="${escapeText(g.id)}" title="${g.expanded ? 'Свернуть' : 'Развернуть на схеме'}">${g.expanded ? '⊟' : '⊞'}</button>
            <button type="button" class="button light submap-btn" data-open-group="${escapeText(g.id)}" title="Открыть подкарту">↗</button>
          </span>
        </li>`;
      }).join('')}
    </ul></div>` : ''}
    <div class="detail-section">
      <h4>Быстрое управление</h4>
      <p>• Кнопка <strong>Подкарта</strong> объединяет выбранные устройства в сворачиваемый блок.<br>
      • Двойной клик по подкарте или кнопка <strong>Открыть</strong> — вход внутрь (выход через «хлебные крошки»).<br>
      • Кнопка <strong>Авто-раскладка</strong> красиво выстроит видимые устройства.<br>
      • Кнопка <strong>Только занятые порты</strong> скрывает десятки пустых портов.<br>
      • <strong>${isMac ? 'Cmd' : 'Ctrl'}+клик</strong> или рамка — массовый выбор · <strong>Space+drag</strong> — сдвиг схемы.</p>
    </div>`;
}

function renderGhostJumpBanner(node) {
  if (!currentGroupId || isNodeDirectlyVisible(node)) return '';
  const targetName = node.groupId ? (groupById(node.groupId)?.name || 'Подкарта') : 'Главная схема';
  return `<div class="detail-section" style="margin-top:8px">
    <button type="button" class="button light details-action" data-open-group="${escapeText(node.groupId || '')}">↗ Открыть на уровне «${escapeText(targetName)}»</button>
  </div>`;
}

function renderNodeGroupSection(node) {
  const groups = lab.groups || [];
  if (!groups.length && !node.groupId) return '';
  const options = [
    `<option value="" ${!node.groupId ? 'selected' : ''}>Главная схема (без подкарты)</option>`,
    ...groups.map((g) => {
      const pathLabel = groupChain(g.id).map((x) => x.name).join(' / ');
      return `<option value="${escapeText(g.id)}" ${node.groupId === g.id ? 'selected' : ''}>${escapeText(pathLabel)}</option>`;
    }),
  ].join('');
  return `<div class="detail-section"><h4>Подкарта (иерархия)</h4>
    <div class="winbox-field">
      <select data-move-node-group="${node.id}" aria-label="Подкарта устройства"
        style="flex:1;min-width:0;height:30px;border:1px solid #ccd9e0;border-radius:6px;padding:0 6px;font-size:12px">${options}</select>
      ${node.groupId ? `<button type="button" class="button light" data-open-group="${escapeText(node.groupId)}" title="Открыть подкарту">↗</button>` : ''}
    </div>
  </div>`;
}

function renderRealAccessSection(node) {
  if (workspaceScope !== 'real') return '';
  const acc = node.realAccess || {};
  const mon = node.liveMonitor;
  const proto = acc.protocol || 'mikrotik-api';
  const liveParts = mon?.online
    ? [
        `🟢 Онлайн · RTT ${mon.rttMs ?? '—'} мс`,
        mon.cpuLoad !== undefined ? `CPU ${mon.cpuLoad}%` : '',
        mon.memPct !== undefined ? `RAM ${mon.memPct}%` : '',
        mon.temperature ? `${mon.temperature}°C` : '',
        mon.voltage ? `${mon.voltage}V` : '',
        mon.uptime ? `Up ${escapeText(mon.uptime)}` : '',
        mon.version ? `v${escapeText(mon.version)}` : '',
        mon.boardName ? escapeText(mon.boardName) : '',
      ].filter(Boolean).join(' · ')
    : '';
  const liveInfo = mon
    ? (mon.online
      ? `<p class="form-note" style="color:#065f46;font-weight:600">${liveParts}</p>`
      : `<p class="failure">🔴 Недоступен: ${escapeText(mon.error || 'таймаут')}</p>`)
    : '<p class="form-note">Задайте IP и протокол, затем нажмите «Сохранить и опросить».</p>';
  const livePortsCount = mon?.ports ? Object.keys(mon.ports).length : 0;
  const userVal = proto === 'snmp-v2c'
    ? (acc.snmpCommunity && acc.snmpCommunity !== '********' ? acc.snmpCommunity : (acc.hasCommunity ? '' : 'public'))
    : (acc.username || 'admin');
  return `<div class="detail-section" data-real-access-form="${node.id}"><h4>🔌 Доступ и мониторинг</h4>
    ${liveInfo}
    ${livePortsCount ? `<p class="form-note">Опрошено портов: ${livePortsCount} (UP: ${Object.values(mon.ports).filter((p) => p.up).length})</p>` : ''}
    <div class="form-row-2" style="gap:6px;margin-top:6px">
      <label style="font-size:11px">Протокол<select id="real-acc-proto">
        <option value="mikrotik-api" ${proto === 'mikrotik-api' ? 'selected' : ''}>MikroTik API (8728/8729)</option>
        <option value="mikrotik-rest" ${proto === 'mikrotik-rest' ? 'selected' : ''}>MikroTik REST (443/80)</option>
        <option value="mikrotik-ssh" ${proto === 'mikrotik-ssh' ? 'selected' : ''}>MikroTik SSH (22)</option>
        <option value="snmp-v2c" ${proto === 'snmp-v2c' ? 'selected' : ''}>SNMP v2c (161)</option>
        <option value="tcp-ping" ${proto === 'tcp-ping' ? 'selected' : ''}>TCP / ICMP Ping</option>
      </select></label>
      <label style="font-size:11px">Порт<input id="real-acc-port" type="number" min="1" max="65535" value="${acc.port || 8728}"></label>
      <label style="font-size:11px">Host / IP<input id="real-acc-host" value="${escapeText(acc.host || '')}" placeholder="192.168.88.1"></label>
      <label style="font-size:11px">${proto === 'snmp-v2c' ? 'SNMP Community' : 'Логин'}<input id="real-acc-user" value="${escapeText(userVal)}" placeholder="${proto === 'snmp-v2c' && acc.hasCommunity ? 'сохранено' : ''}"></label>
      <label style="font-size:11px">Пароль<input id="real-acc-pass" type="password" value="" placeholder="${acc.hasPassword ? 'сохранено (оставьте пустым)' : '••••••'}"></label>
      <label class="port-choice" style="align-self:end"><input id="real-acc-poll" type="checkbox" ${acc.pollEnabled !== false ? 'checked' : ''}><span>Автоопрос</span></label>
    </div>
    <div class="action-pair" style="margin-top:8px">
      <button type="button" class="button confirm" data-save-real-access="${node.id}">Сохранить и опросить</button>
      ${['mikrotik-api', 'mikrotik-rest'].includes(proto) ? `<button type="button" class="button light" data-real-neighbors="${node.id}">📡 Соседи</button>` : ''}
    </div>
    ${acc.host ? `<div class="action-pair" style="margin-top:6px">
      <button type="button" class="button light" data-real-snmp-inspect="${node.id}" title="Глубокий опрос SNMP MIB (UniFi Wi-Fi, MikroTik, VLAN, порты)">🔍 SNMP-паспорт</button>
      <button type="button" class="button light" data-real-ai-snmp="${node.id}" title="Запустить ИИ-разбор устройства по SNMP и телеметрии">🤖 ИИ-анализ SNMP</button>
    </div>` : ''}
    <div id="real-neighbors-box" style="margin-top:6px"></div>
    <button type="button" class="button light details-action" data-clone-real-personal="${node.id}" style="margin-top:6px">Клонировать всю сеть в Мой граф</button>
  </div>`;
}

function renderRealDeviceDetails(root, node) {
  const acc = node.realAccess || {};
  const mon = node.liveMonitor;
  const proto = acc.protocol || 'mikrotik-api';
  const host = acc.host || '';
  const statusCls = mon ? (mon.online ? 'running' : 'error') : 'stopped';
  const statusTxt = mon ? (mon.online ? 'Онлайн' : 'Офлайн / Ошибка') : 'Не опрашивался';
  const webUrl = host ? `${acc.useHttps || acc.port === 443 ? 'https' : 'http'}://${host}/` : '';
  const livePorts = node.ports.map((port) => {
    const endpoint = [node.id, port];
    const cable = linkAt(endpoint);
    const peer = cable && farPort(cable, endpoint);
    const peerNode = peer && nodeById(peer[0]);
    const label = portName(node, port);
    const lm = matchLivePort(node, label);
    const lp = lm?.data;
    const dot = lp ? (lp.up ? '🟢' : (lp.disabled ? '⚪' : '🔴')) : '';
    const rate = lp && (lp.rxBps != null || lp.txBps != null) ? ` ↓${formatBps(lp.rxBps || 0)} ↑${formatBps(lp.txBps || 0)}` : '';
    const alias = lm && lm.name !== label ? ` (${lm.name})` : '';
    const cmt = lp?.comment ? ` · ${lp.comment}` : '';
    return `<li><code>${dot ? `${dot} ` : ''}${escapeText(label + alias)}</code>${cable
      ? `<span class="port-row-peer">
           <a href="#node-${peerNode.id}" data-focus-node="${peerNode.id}">${escapeText(portLabel(peer))}</a>
           <button type="button" class="unlink-mini" data-unlink-id="${cable.id}" title="Отключить кабель">${icon('close')}</button>
         </span>`
      : `<span style="font-size:11px;color:#556f82">${escapeText((rate + cmt).trim() || (lp ? (lp.up ? 'UP' : 'DOWN') : 'Свободен'))}</span>`}</li>`;
  });
  const cli = cliState.get(node.id) || { cmd: '/ip/address/print', output: '', busy: false };
  const canCli = !!host && ['mikrotik-api', 'mikrotik-rest', 'mikrotik-ssh'].includes(proto);
  const wf = mon?.wifi;
  const wifiSection = wf ? `<div class="detail-section">
    <h4>📡 Wi-Fi радио и SSID (${escapeText(wf.vendor || 'SNMP')})</h4>
    <p class="form-note" style="color:#065f46;font-weight:600">📶 Клиентов: ${wf.clients ?? 0}${wf.ssids?.length ? ` · SSID: ${escapeText(wf.ssids.join(', '))}` : ''}${wf.channels?.length ? ` · Каналы: ${wf.channels.join(', ')}` : ''}</p>
    ${mon.vlans?.length ? `<p class="form-note">Тегированные VLAN на точке: <code>${mon.vlans.join(', ')}</code></p>` : ''}
    ${wf.radios?.length ? `<ul class="port-list" style="margin-top:4px">${wf.radios.map((r) => `<li><code>${escapeText(r.name)} (${escapeText(r.band)})</code><span>${r.clients} кл. · эфир ${r.cuPct}%</span></li>`).join('')}</ul>` : ''}
  </div>` : (mon?.vlans?.length ? `<div class="detail-section"><h4>Активные VLAN (SNMP)</h4><p class="form-note"><code>${mon.vlans.join(', ')}</code></p></div>` : '');
  root.innerHTML = `<div class="details-banner">
      <span class="detail-icon ${kindOf(node)}">${icon(tierOf(node) === 'wifi' ? 'wifi' : (kindOf(node) === 'device' ? 'switch' : 'router'))}</span>
      <div><h3>${escapeText(node.name)}</h3><p class="device-comment">${escapeText(subtitleOf(node))}</p></div>
    </div>
    <div class="details-status">
      <span class="details-status-left"><i class="status-dot ${statusCls}"></i>${statusTxt}</span>
      <button type="button" class="button-link" data-action="name">Изменить</button>
    </div>
    ${renderGhostJumpBanner(node)}
    ${host ? `<div class="action-pair" style="margin-bottom:8px">
      <a class="button light" href="${escapeText(webUrl)}" target="_blank" rel="noopener noreferrer">WebFig ${icon('external')}</a>
      <button type="button" class="button light" data-real-copy="${escapeText(host)}">WinBox IP</button>
      <button type="button" class="button light" data-real-copy="ssh ${escapeText(acc.username || 'admin')}@${escapeText(host)}">SSH</button>
    </div>` : ''}
    ${wifiSection}
    ${renderRealAccessSection(node)}
    ${canCli ? `<div class="detail-section">
      <h4>🖥 CLI-диагностика на железе</h4>
      <div class="cli-presets">
        <button type="button" class="cli-chip" data-real-cli-cmd="/ip/address/print">IP адреса</button>
        <button type="button" class="cli-chip" data-real-cli-cmd="/interface/print">Интерфейсы</button>
        <button type="button" class="cli-chip" data-real-cli-cmd="/ip/neighbor/print">Соседи</button>
        <button type="button" class="cli-chip" data-real-cli-cmd="/ip/route/print">Маршруты</button>
        <button type="button" class="cli-chip" data-real-cli-cmd="/system/resource/print">Ресурсы</button>
        <button type="button" class="cli-chip" data-real-cli-cmd="/log/print">Логи</button>
      </div>
      <form class="cli-form" data-real-cli-form="${node.id}">
        <input class="cli-input" value="${escapeText(cli.cmd)}" placeholder="/ip/address/print" spellcheck="false" autocomplete="off">
        <button type="submit" class="button confirm" ${cli.busy ? 'disabled' : ''}>${cli.busy ? '…' : 'Выполнить'}</button>
      </form>
      ${cli.output ? `<pre class="cli-output">${escapeText(cli.output)}</pre>` : ''}
    </div>` : ''}
    <div class="detail-section"><h4>Интерфейсы (${node.ports.length})</h4><ul class="port-list">${livePorts.join('')}</ul>
      <button class="button light details-action" data-action="ports" style="margin-top:6px">Настроить порты</button>
    </div>
    ${renderNodeGroupSection(node)}
    <div class="detail-section"><button class="button delete-action" data-action="delete">${icon('trash')}Удалить устройство</button></div>`;
}

function renderGroupDetails(root, grp) {
  const members = nodesInGroupTree(grp.id);
  const pwr = members.filter(hasPowerControls);
  const up = pwr.filter((n) => n.status === 'running').length;
  const startCnt = pwr.filter(canStartNode).length;
  const stopCnt = pwr.filter(canStopNode).length;
  const issues = members.filter(hasIssue).length;
  const memberSet = new Set(members.map((n) => n.id));
  const extLinks = lab.links.filter((l) => memberSet.has(l.a[0]) !== memberSet.has(l.b[0])).length;
  const inCurrent = currentGroupId === grp.id;
  root.innerHTML = `<div class="details-banner">
      <span class="detail-icon">${icon('folder')}</span>
      <div><h3>${escapeText(grp.name)}</h3><p class="device-comment">${escapeText(grp.comment || 'Подкарта (контейнер)')}</p></div>
    </div>
    <div class="details-status">
      <span class="details-status-left">${members.length} устр. · ${pwr.length ? `${up}/${pwr.length} CHR работает` : 'без CHR'}${issues ? ` · ⚠ ${issues}` : ''}</span>
      <button type="button" class="button-link" data-edit-group="${escapeText(grp.id)}">Изменить</button>
    </div>
    <div class="action-pair" style="margin-top:8px">
      ${inCurrent
        ? `<button type="button" class="button light" data-open-group="${escapeText(grp.parentGroupId || '')}">← На уровень выше</button>`
        : `<button type="button" class="button confirm" data-open-group="${escapeText(grp.id)}">Открыть подкарту</button>`}
      <button type="button" class="button light" data-toggle-expand-group="${escapeText(grp.id)}" title="${grp.expanded ? 'Свернуть обратно в блок' : 'Развернуть устройства прямо на схеме'}">${grp.expanded ? '⊟ Свернуть' : '⊞ Развернуть'}</button>
    </div>
    <button type="button" class="button light details-action" style="margin-top:6px" data-clone-group="${escapeText(grp.id)}">Клонировать подкарту</button>
    ${pwr.length ? `<div class="action-pair" style="margin-top:6px">
      <button type="button" class="button confirm" data-group-action="start" data-group-id="${escapeText(grp.id)}" ${startCnt ? '' : 'disabled'}>${icon('play')}Запустить (${startCnt})</button>
      <button type="button" class="button light" data-group-action="stop" data-group-id="${escapeText(grp.id)}" ${stopCnt ? '' : 'disabled'}>${icon('stop')}Остановить (${stopCnt})</button>
    </div>` : ''}
    <div class="detail-section">
      <h4>Устройства в подкарте (${members.length}) · внешних связей: ${extLinks}</h4>
      ${members.length ? `<ul class="port-list">${members.map((m) => {
        const issue = hasIssue(m);
        return `<li>
          <a href="#node-${m.id}" data-focus-node="${m.id}" style="display:flex;align-items:center;gap:6px;min-width:0">
            <i class="status-dot ${issue && m.status === 'running' ? 'warn' : m.status}"></i>
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${escapeText(m.name)}</span>
          </a>
          <span class="port-row-peer">
            <span style="color:#657d90;font-size:11px">${escapeText(kindOf(m) === 'router' ? (modelOf(m) || 'CHR') : kinds[kindOf(m)].label)}</span>
            <button type="button" class="unlink-mini" data-remove-from-group="${m.id}" data-group-id="${escapeText(grp.id)}" title="Вынести из подкарты">${icon('close')}</button>
          </span>
        </li>`;
      }).join('')}</ul>` : '<p class="form-note">Подкарта пуста. Перенесите сюда устройства через мультивыделение («В подкарту») или инспектор устройства.</p>'}
    </div>
    <div class="detail-section">
      <button type="button" class="button delete-action" data-disband-group="${escapeText(grp.id)}">${icon('trash')}Расформировать подкарту</button>
      <p class="form-note">Устройства и кабели сохранятся и перенесутся уровнем выше.</p>
    </div>`;
}

function renderDetails() {
  const root = $('#details');
  const prevInput = root.querySelector('.cli-input');
  const prevForm = prevInput?.closest('[data-cli-form]');
  const cliFocused = prevInput && document.activeElement === prevInput;
  const cliPos = cliFocused ? [prevInput.selectionStart, prevInput.selectionEnd] : null;
  if (prevForm && prevInput) {
    const prevId = Number(prevForm.dataset.cliForm);
    const prevState = cliState.get(prevId) || { cmd: '/ip/address/print', output: '', busy: false, error: false };
    cliState.set(prevId, { ...prevState, cmd: prevInput.value });
  }
  const grp = selected?.type === 'group' && groupById(selected.id);
  if (grp) {
    renderGroupDetails(root, grp);
    return;
  }
  const node = selected?.type === 'node' && nodeById(selected.id);
  const link = selected?.type === 'link' && lab.links.find((entry) => entry.id === selected.id);
  if (link && document.activeElement?.closest(`[data-link-impairment-form="${link.id}"]`)) {
    return;
  }
  if (node && document.activeElement?.closest(`[data-real-access-form="${node.id}"]`)) {
    return;
  }
  if (!node && !link) {
    renderLabOverview(root);
    return;
  }
  if (link) {
    const aNode = nodeById(link.a[0]);
    const bNode = nodeById(link.b[0]);
    const cap = lab.captures?.[link.id] || { active: false, count: 0 };
    const st = lab.linkStats?.[link.id] || { pkts: 0, bytes: 0, bps: 0, pps: 0, dropped: 0 };
    const pktData = linkPacketsState.get(link.id);
    const formatRate = (bps) => (bps >= 1e6 ? `${(bps / 1e6).toFixed(2)} Мбит/с` : (bps >= 1000 ? `${(bps / 1000).toFixed(1)} кбит/с` : `${bps} бит/с`));
    const statusText = link.disabled
      ? 'Разорван вручную (Link Down)'
      : (linkUp(link) ? `Активно · ${formatRate(st.bps)} (${st.pps} пак/с)` : 'Неактивно (узел выключен)');
    const framesHtml = pktData?.frames?.length
      ? `<div class="packet-sniffer-list">${[...pktData.frames].reverse().map((f) => {
          const vlanTag = f.vlans?.length ? `<span class="pkt-vlan">VLAN ${f.vlans.join(',')}</span>` : '';
          return `<div class="pkt-row">
            <span class="pkt-proto">${escapeText(f.proto)}</span>
            <span>${vlanTag}</span>
            <span>${escapeText(f.src)} → ${escapeText(f.dst)} <small style="color:#89a7be">${escapeText(f.info || '')} (${f.size}B)</small></span>
          </div>`;
        }).join('')}</div>`
      : `<p class="form-note">${pktData ? 'За время наблюдения кадров на линии пока не было.' : 'Нажмите «Сниффер (L2/L3)», чтобы увидеть последние кадры прямо в браузере.'}</p>`;
    root.innerHTML = `<div class="details-banner"><span class="detail-icon">${icon('link')}</span>
      <div><h3>Соединение</h3><p>${statusText}</p></div></div>
      <ul class="port-list">
        <li><code>${escapeText(portLabel(link.a))}</code><a href="#node-${aNode.id}" data-focus-node="${aNode.id}">К устройству</a></li>
        <li><code>${escapeText(portLabel(link.b))}</code><a href="#node-${bNode.id}" data-focus-node="${bNode.id}">К устройству</a></li>
      </ul>
      <p class="form-note" style="margin-top:6px">Всего: ${st.pkts} пак. (${formatBytes(st.bytes)})${st.dropped ? ` · сброшено (loss): ${st.dropped}` : ''}</p>
      <div class="link-actions-box">
        <div class="action-pair">
          <button type="button" class="button ${link.disabled ? 'confirm' : 'light'}" data-link-toggle="${escapeText(link.id)}" data-disabled="${!link.disabled}">
            ${link.disabled ? 'Восстановить (Up)' : 'Разорвать (Down)'}
          </button>
          <button type="button" class="button confirm" data-edit-link-meta="${escapeText(link.id)}">Параметры кабеля</button>
        </div>
        ${(link.media || link.speedMbps || link.label || link.vlans || link.lag) ? `<p class="form-note">
          ${[link.label, link.media && link.media !== 'auto' ? link.media : '', link.speedMbps ? `${link.speedMbps >= 1000 ? `${link.speedMbps / 1000}G` : `${link.speedMbps}M`}` : '', link.lengthM ? `${link.lengthM} м` : '', link.lag ? `LAG: ${link.lag}` : '', link.vlans ? `VLAN: ${link.vlans}` : ''].filter(Boolean).map(escapeText).join(' · ')}
        </p>` : ''}
        <form data-link-impairment-form="${escapeText(link.id)}">
          <strong style="font-size:12px;color:#274256">Эмуляция WAN / потерь на канале</strong>
          <div class="impairment-grid">
            <label>Задержка, мс<input name="delayMs" type="number" min="0" max="5000" value="${link.delayMs || 0}"></label>
            <label>Джиттер, мс<input name="jitterMs" type="number" min="0" max="2000" value="${link.jitterMs || 0}"></label>
            <label>Потери, %<input name="lossPct" type="number" min="0" max="100" step="0.5" value="${link.lossPct || 0}"></label>
          </div>
          <div class="action-pair">
            <button type="submit" class="button light">Применить</button>
            <button type="button" class="button light" data-link-impairment-reset="${escapeText(link.id)}" ${(link.delayMs || link.jitterMs || link.lossPct) ? '' : 'disabled'}>Сбросить</button>
          </div>
        </form>
        <p class="form-note">${cap.active ? `Идёт запись .pcap… пакетов: ${cap.count}` : `Буфер .pcap: ${cap.count} пакетов`}</p>
        <div class="action-pair">
          <button type="button" class="button ${cap.active ? 'light' : 'confirm'}" data-link-pcap="${cap.active ? 'stop' : 'start'}" data-link-id="${escapeText(link.id)}">
            ${cap.active ? 'Стоп .pcap' : 'Запись .pcap'}
          </button>
          <button type="button" class="button light" data-link-packets="${escapeText(link.id)}">${linkSnifferLoading.has(link.id) ? 'Опрос…' : 'Сниффер (L2/L3)'}</button>
        </div>
        ${cap.count ? `<div class="action-pair">
          <a class="button light" href="/api/links/${encodeURIComponent(link.id)}/pcap" download="capture-${escapeText(link.id)}.pcap">Скачать .pcap (${cap.count})</a>
          <button type="button" class="button light" data-link-pcap="clear" data-link-id="${escapeText(link.id)}">Очистить</button>
        </div>` : ''}
        ${framesHtml}
      </div>
      <div class="detail-section"><button class="button delete-action" data-action="unlink">${icon('trash')}Удалить кабель</button></div>`;
    return;
  }
  const canStart = canStartNode(node);
  const running = node.status === 'running';
  const ports = node.ports.map((port) => {
    const endpoint = [node.id, port];
    const cable = linkAt(endpoint);
    const peer = cable && farPort(cable, endpoint);
    const peerNode = peer && nodeById(peer[0]);
    return `<li><code>${escapeText(portName(node, port))}</code>${cable
      ? `<span class="port-row-peer">
           <a href="#node-${peerNode.id}" data-focus-node="${peerNode.id}" title="Перейти к ${escapeText(peerNode.name)}">${escapeText(portLabel(peer))}</a>
           <button type="button" class="unlink-mini" data-unlink-id="${cable.id}" title="Отключить кабель">${icon('close')}</button>
         </span>`
      : '<span>Свободен</span>'}</li>`;
  });
  const kind = kindOf(node);
  if (workspaceScope === 'real') {
    renderRealDeviceDetails(root, node);
    return;
  }
  if (kind === 'pc') {
    root.innerHTML = `<div class="details-banner"><span class="detail-icon pc">${icon('pc')}</span>
      <div><h3>${escapeText(node.name)}</h3><p class="device-comment">${escapeText(subtitleOf(node))}</p></div></div>
      <div class="details-status"><span class="details-status-left"><i class="status-dot ${node.status}"></i>${labels[node.status]}</span></div>
      ${renderGhostJumpBanner(node)}
      <p class="startup-phase" hidden></p>
      <div class="action-pair">
        <button class="button ${canStart ? 'confirm' : 'light'}" data-action="${canStart ? 'start' : 'stop'}"
          ${node.status === 'stopping' ? 'disabled' : ''}>${icon(canStart ? 'play' : 'stop')}${canStart ? 'Запустить' : 'Остановить'}</button>
        <button class="button light" data-action="pc-terminal" ${running ? '' : 'disabled'}>${icon('terminal')}Терминал</button>
      </div>
      <div class="detail-section"><h4>Сеть</h4><ul class="port-list">${ports.join('')}</ul>
        <p class="pc-address"></p>
        <button class="button light details-action" data-action="pc-network" ${canStart ? '' : 'disabled'}>Настроить IPv4</button></div>
      ${renderNodeGroupSection(node)}
      <div class="detail-section"><button class="button delete-action" data-action="delete" ${canStart ? '' : 'disabled'}>${icon('trash')}Удалить устройство</button></div>`;
    const phase = root.querySelector('.startup-phase');
    phase.hidden = !node.phase && !node.error;
    phase.textContent = node.phase || node.error || '';
    phase.classList.toggle('failure', !!node.error);
    root.querySelector('.pc-address').textContent = node.network?.mode === 'static' ? node.network.address : 'IPv4 по DHCP';
    return;
  }
  if (kind === 'qemu') {
    const sshCmd = running && node.ssh ? `ssh root@${location.hostname} -p ${node.ssh}` : '';
    const httpUrl = running && node.http ? `${location.protocol}//${location.hostname}:${node.http}/` : '';
    root.innerHTML = `<div class="details-banner"><span class="detail-icon qemu">${icon('router')}</span>
      <div><h3>${escapeText(node.name)}</h3><p class="device-comment">${escapeText(subtitleOf(node))}</p></div></div>
      <div class="details-status"><span class="details-status-left"><i class="status-dot ${node.status}"></i>${labels[node.status]}</span>
        <button type="button" class="button-link" data-action="name">Изменить</button></div>
      ${renderGhostJumpBanner(node)}
      ${node.phase ? `<p class="startup-phase">${escapeText(node.phase)}</p>` : ''}
      <div class="action-pair">
        <button class="button ${canStart ? 'confirm' : 'light'}" data-action="${canStart ? 'start' : 'stop'}"
          ${node.status === 'stopping' ? 'disabled' : ''}>${icon(canStart ? 'play' : 'stop')}${canStart ? 'Запустить' : 'Остановить'}</button>
        <button class="button light console-button" data-action="console" ${node.console ? '' : 'disabled'}>${icon('terminal')}Консоль</button>
      </div>
      ${running ? `<div class="detail-section"><h4>Доступ (QEMU)</h4>
        ${httpUrl ? `<div class="web-actions"><a class="button light" href="${httpUrl}" target="_blank" rel="noopener noreferrer">HTTP${icon('external')}</a></div>` : ''}
        <label class="winbox-label">SSH<span class="winbox-field"><input class="ssh-input" readonly value="${escapeText(sshCmd)}"></span></label>
      </div>` : ''}
      <div class="detail-section"><h4>Образ ОС и ресурсы</h4>
        <p class="form-note">${escapeText(node.modelInfo?.label || modelOf(node))} · RAM: ${node.ram || 512} МиБ · ${node.cpus || 1} vCPU</p>
        <p class="form-note">Образ: ${escapeText(node.image || node.modelInfo?.recommendedFeed || 'не выбран')}</p>
        <div class="action-pair" style="margin-top:6px">
          <button class="button light details-action" data-action="image" ${canStart ? '' : 'disabled'}>Сменить образ</button>
          <button class="button light details-action" data-action="resources" ${canStart ? '' : 'disabled'}>RAM / vCPU</button>
        </div>
      </div>
      <div class="detail-section"><h4>Интерфейсы (${node.ports.length})</h4><ul class="port-list">${ports.join('')}</ul>
        <button class="button light details-action" data-action="ports" ${canStart ? '' : 'disabled'}>Настроить порты</button>
      </div>
      <div class="detail-section"><h4>Снимки диска (.qcow2)</h4>
        ${(() => {
          const snapInfo = nodeSnapsState.get(node.id);
          const rows = snapInfo?.snapshots || [];
          return `<div class="winbox-field">
            <input class="snap-name-in" placeholder="checkpoint" maxlength="32" ${canStart ? '' : 'disabled'}>
            <button type="button" class="button light" data-snap-create="${node.id}" ${canStart ? '' : 'disabled'}>Создать</button>
            <button type="button" class="button light" data-snap-refresh="${node.id}">↻</button>
          </div>
          ${rows.length ? `<ul class="port-list" style="margin-top:6px">${rows.map((s) => `<li><code>${escapeText(s.tag)}</code><span class="port-row-peer">
            <button type="button" class="button-link" data-snap-apply="${node.id}" data-snap-tag="${escapeText(s.tag)}" ${canStart ? '' : 'disabled'}>Откатить</button>
            <button type="button" class="unlink-mini" data-snap-del="${node.id}" data-snap-tag="${escapeText(s.tag)}" ${canStart ? '' : 'disabled'}>${icon('close')}</button>
          </span></li>`).join('')}</ul>` : ''}`;
        })()}
      </div>
      ${renderNodeGroupSection(node)}
      <div class="detail-section"><button class="button delete-action" data-action="delete" ${canStart ? '' : 'disabled'}>${icon('trash')}Удалить устройство</button></div>`;
    if (node.status === 'error') {
      const error = document.createElement('pre');
      error.className = 'failure';
      error.textContent = node.error;
      root.querySelector('.action-pair').after(error);
    }
    return;
  }
  if (kind === 'device') {
    const prof = modelById(node.model) || node.modelInfo || {};
    const hw = prof.hardware || node.modelInfo?.hardware || {};
    const vendor = hw.vendor || 'infra';
    const poeTotal = hw.poeBudgetWatts || 0;
    const poeBadge = poeTotal > 0 ? `PoE-бюджет: ${poeTotal} Вт` : (hw.poeDrawWatts ? `PoE-потребление: ${hw.poeDrawWatts} Вт` : 'Без PoE');
    root.innerHTML = `<div class="details-banner"><span class="detail-icon device">${icon(hw.role === 'ap' ? 'wifi' : (hw.role === 'router' ? 'router' : 'switch'))}</span>
      <div><h3>${escapeText(node.name)}</h3><p class="device-comment">${escapeText(prof.label || subtitleOf(node))}</p></div></div>
      <div class="details-status"><span class="details-status-left"><span class="vendor-badge v-${escapeText(vendor)}">${escapeText(vendor)}</span> ${escapeText(hw.layer || 'L2')} · ${hw.rackUnits ? `${hw.rackUnits}U` : 'Настольный/Настенный'}</span>
        <button type="button" class="button-link" data-action="name">Изменить</button></div>
      ${renderGhostJumpBanner(node)}
      <div class="detail-section"><h4>Паспорт и характеристики</h4>
        <p class="form-note">${escapeText(prof.note || '')}</p>
        <p class="form-note" style="margin-top:4px">БП: ${hw.psuCount ?? 1} · Мощность: ${hw.powerWatts ?? 0} Вт · ${poeBadge}${hw.switchingGbps ? ` · Матрица: ${hw.switchingGbps} Гбит/с` : ''}</p>
        ${hw.emulateHint ? `<p class="form-note" style="color:#0369a1;margin-top:4px">💡 ${escapeText(hw.emulateHint)}</p>` : ''}
      </div>
      <div class="detail-section"><h4>Стойка и управление</h4>
        <div class="form-row-2" style="gap:6px">
          <label style="font-size:11px">IP/CIDR<input id="cad-mgmt-ip" value="${escapeText(node.mgmtIp || '')}" placeholder="10.99.0.10/24"></label>
          <label style="font-size:11px">Юнит в шкафу (U)<input id="cad-rack-unit" type="number" min="1" max="52" value="${node.rackUnit || ''}" placeholder="авто"></label>
        </div>
        <button type="button" class="button light details-action" data-save-cad="${node.id}" style="margin-top:6px">Сохранить паспорт</button>
      </div>
      <div class="detail-section"><h4>Интерфейсы (${node.ports.length})</h4><ul class="port-list">${ports.join('')}</ul>
        <div class="action-pair" style="margin-top:6px">
          <button type="button" class="button confirm" data-open-portplan="${node.id}">Матрица портов</button>
          <button type="button" class="button light" data-open-cligen="${node.id}">CLI-конфиг</button>
        </div>
      </div>
      ${renderRealAccessSection(node)}
      ${renderNodeGroupSection(node)}
      <div class="detail-section"><button class="button delete-action" data-action="delete">${icon('trash')}Удалить устройство</button></div>`;
    return;
  }
  if (kind !== 'router') {
    root.innerHTML = `<div class="details-banner"><span class="detail-icon ${kind}">${icon(kind)}</span>
      <div><h3>${escapeText(node.name)}</h3><p class="device-comment">${escapeText(subtitleOf(node))}</p></div></div>
      <div class="details-status"><span class="details-status-left"><i class="status-dot ${node.status}"></i>${running ? 'Доступен' : labels[node.status]}</span>
        <button class="button-link" data-action="name">Переименовать</button>
      </div>
      ${renderGhostJumpBanner(node)}
      ${kind === 'nat' ? `<div class="detail-section"><h4>Доступ через NAT</h4>
        <ul class="port-list"><li>Подсеть DHCP <code>${escapeText(node.subnet)}</code></li><li>Шлюз <code>${escapeText(node.gateway)}</code></li></ul></div>` : ''}
      <div class="detail-section"><h4>Интерфейсы (${node.ports.length})</h4><ul class="port-list">${ports.join('')}</ul>
      ${kind === 'switch' ? '<button class="button light details-action" data-action="ports">Настроить порты</button>' : ''}</div>
      ${renderRealAccessSection(node)}
      ${renderNodeGroupSection(node)}
      <div class="detail-section"><button class="button delete-action" data-action="delete">${icon('trash')}Удалить устройство</button></div>`;
    if (node.error) {
      const error = document.createElement('p');
      error.className = 'failure';
      error.textContent = node.error;
      root.querySelector('.details-status').after(error);
    }
    return;
  }
  const webfig = running ? ['http', 'https'].map((protocol) => {
    if (!node.ready.includes(protocol)) return `<button class="button light" disabled>${protocol.toUpperCase()}</button>`;
    const url = new URL(location.href);
    url.protocol = protocol + ':';
    url.port = node[protocol];
    url.pathname = '/';
    url.search = '';
    url.hash = '';
    return `<a class="button light" href="${url.origin}/" target="_blank" rel="noopener noreferrer">${protocol.toUpperCase()}${icon('external')}</a>`;
  }).join('') : '';
  const cli = cliState.get(node.id) || { cmd: '/ip/address/print', output: '', busy: false, error: false };
  const tier = tierOf(node);
  root.innerHTML = `<div class="details-banner">
    <span class="detail-icon tier-${tier} ${node.role === 'Клиент' ? 'client' : ''}">${icon('router')}</span>
    <div><h3>${escapeText(node.name)}</h3><p class="device-comment">${escapeText(subtitleOf(node))}</p></div>
    </div>
    <div class="details-status">
      <span class="details-status-left"><i class="status-dot ${hasIssue(node) && running ? 'warn' : node.status}"></i>${labels[node.status]}</span>
      <button type="button" class="button-link" data-action="name">Изменить</button>
    </div>
    ${renderGhostJumpBanner(node)}
    ${node.phase ? '<p class="startup-phase"></p>' : ''}
    <div class="action-pair">
      <button class="button ${canStart ? 'confirm' : 'light'}" data-action="${canStart ? 'start' : 'stop'}"
              ${node.status === 'stopping' ? 'disabled' : ''}>${icon(canStart ? 'play' : 'stop')}${canStart ? 'Запустить' : 'Остановить'}</button>
      <button class="button light console-button" data-action="console" ${node.console ? '' : 'disabled'}>
        ${icon('terminal')}Консоль
      </button>
    </div>
    ${running ? `<button class="button light details-action" style="margin-top:8px" data-action="capsman">${icon('wifi')}Wi-Fi / CAPsMAN</button>` : ''}
    <div class="detail-section">
      <h4>Доступ к устройству</h4>
      ${running ? `<div class="web-actions">${webfig}</div>
        <button class="password-button" data-action="credentials">${shownCredentials?.id === node.id ? 'Скрыть пароль' : 'Показать логин и пароль'}</button>
        ${shownCredentials?.id === node.id ? '<div class="credentials"></div>' : ''}
        <label class="winbox-label">WinBox
          <span class="winbox-field"><input class="winbox-input" readonly aria-label="Адрес WinBox"><button type="button" class="button light" data-action="copy-winbox" title="Копировать WinBox">${icon('copy')}</button></span>
        </label>
        <label class="winbox-label">SSH
          <span class="winbox-field"><input class="ssh-input" readonly aria-label="Команда SSH"><button type="button" class="button light" data-action="copy-ssh" title="Копировать SSH">${icon('copy')}</button></span>
        </label>
        <label class="winbox-label">RouterOS API (8728 / TLS 8729)
          <span class="winbox-field"><input class="api-input" readonly aria-label="Адрес RouterOS API"><button type="button" class="button light" data-action="copy-api" title="Копировать API">${icon('copy')}</button></span>
        </label>` : '<p>WebFig, WinBox, SSH и API доступны после запуска.</p>'}
      ${node.managementError ? '<p class="management-message"></p>' : ''}
    </div>
    ${running ? `<div class="detail-section">
      <h4>Быстрая CLI-диагностика</h4>
      <div class="cli-presets">
        <button type="button" class="cli-chip" data-cli-cmd="/ip/address/print">IP адреса</button>
        <button type="button" class="cli-chip" data-cli-cmd="/interface/vrrp/print">VRRP</button>
        <button type="button" class="cli-chip" data-cli-cmd="/ip/dhcp-server/print">DHCP</button>
        <button type="button" class="cli-chip" data-cli-cmd="/ip/route/print where active">Маршруты</button>
        <button type="button" class="cli-chip" data-cli-cmd="/system/resource/print">Ресурсы</button>
        <button type="button" class="cli-chip" data-cli-cmd="/ping 1.1.1.1 count=3">Ping 1.1.1.1</button>
        <button type="button" class="cli-chip" data-cli-cmd="/log/print where topics~&quot;error|vrrp&quot;">Логи</button>
      </div>
      <form class="cli-form" data-cli-form="${node.id}">
        <input class="cli-input" value="${escapeText(cli.cmd)}" placeholder="/system/resource/print" spellcheck="false" autocomplete="off">
        <button type="submit" class="button confirm" ${cli.busy ? 'disabled' : ''}>${cli.busy ? '…' : 'Выполнить'}</button>
      </form>
      ${cli.output ? `<pre class="cli-output">${escapeText(cli.output)}</pre>
        <div class="cli-out-bar">
          <button type="button" class="button-link" data-cli-copy="${node.id}">Копировать</button>
          <button type="button" class="button-link" data-cli-clear="${node.id}">Очистить</button>
        </div>` : ''}
    </div>` : ''}
    <div class="detail-section"><h4>Модель MikroTik и ресурсы</h4>
      <p class="device-model-label"></p>
      <p class="form-note device-model-note"></p>
      <p class="form-note device-resources-note"></p>
      <div class="action-pair" style="margin-top:6px">
        <button class="button light details-action" data-action="model" ${canStart ? '' : 'disabled'}>Сменить модель</button>
        <button class="button light details-action" data-action="resources" ${canStart ? '' : 'disabled'}>RAM / vCPU</button>
      </div>
    </div>
    <div class="detail-section"><h4>Прошивка CHR и пакеты (.npk)</h4>
      <p class="device-image-label"></p>
      <button class="button light details-action" data-action="image" ${canStart ? '' : 'disabled'}>Сменить прошивку</button>
      <div class="node-packages-box" style="margin-top:8px"></div>
    </div>
    <div class="detail-section"><h4>Интерфейсы (${node.ports.length})</h4><ul class="port-list">${ports.join('')}</ul>
      <div class="action-pair" style="margin-top:6px">
        <button class="button light details-action" data-action="ports" ${canStart ? '' : 'disabled'}>Порты</button>
        <button type="button" class="button light" data-open-portplan="${node.id}">Матрица VLAN</button>
        <button type="button" class="button light" data-open-cligen="${node.id}">CLI-шаблон</button>
      </div>
    </div>
    <div class="detail-section">
      <div class="action-pair">
        <button class="button light details-action" data-action="script">Скрипт запуска</button>
        <button class="button light details-action" data-action="prod-export" ${running ? '' : 'disabled'} title="Экспорт .rsc для физического железа с проверкой Hardware Offload">На железо (.rsc)</button>
      </div>
      ${node.scriptError ? '<p class="script-message"></p>' : ''}
    </div>
    <div class="detail-section">
      <h4>Снимки диска (.qcow2)</h4>
      ${(() => {
        const snapInfo = nodeSnapsState.get(node.id);
        const rows = snapInfo?.snapshots || [];
        return `<div class="winbox-field">
          <input class="snap-name-in" placeholder="before-fw" maxlength="32" ${canStart ? '' : 'disabled'}>
          <button type="button" class="button light" data-snap-create="${node.id}" ${canStart ? '' : 'disabled'}>Создать</button>
          <button type="button" class="button light" data-snap-refresh="${node.id}" title="Обновить список">↻</button>
        </div>
        ${rows.length ? `<ul class="port-list" style="margin-top:6px">${rows.map((s) => `<li><code>${escapeText(s.tag)}</code><span class="port-row-peer">
          <button type="button" class="button-link" data-snap-apply="${node.id}" data-snap-tag="${escapeText(s.tag)}" ${canStart ? '' : 'disabled'}>Откатить</button>
          <button type="button" class="unlink-mini" data-snap-del="${node.id}" data-snap-tag="${escapeText(s.tag)}" ${canStart ? '' : 'disabled'} title="Удалить">${icon('close')}</button>
        </span></li>`).join('')}</ul>` : `<p class="form-note">${canStart ? (snapInfo ? 'Снимков нет.' : 'Нажмите ↻ или введите имя снимка.') : 'Остановите роутер для создания или отката снимка.'}</p>`}`;
      })()}
    </div>
    ${renderRealAccessSection(node)}
    ${renderNodeGroupSection(node)}
    <div class="detail-section">
      <button class="button delete-action" data-action="delete" ${canStart ? '' : 'disabled'}>${icon('trash')}Удалить устройство</button>
    </div>`;
  const modelLabel = node.modelInfo?.label || (modelOf(node) !== 'CHR' ? modelOf(node) : 'MikroTik CHR (произвольный)');
  root.querySelector('.device-model-label').textContent = modelLabel;
  root.querySelector('.device-model-note').textContent = node.modelInfo?.note || '';
  const ramVal = node.ram || node.modelInfo?.defaultRam || 256;
  const cpuVal = node.cpus || node.modelInfo?.defaultCpus || 1;
  const radioList = node.modelInfo?.wifiRadios?.length ? ` · Wi-Fi: ${node.modelInfo.wifiRadios.join(', ')}` : '';
  root.querySelector('.device-resources-note').textContent = `RAM: ${ramVal} МиБ · ${cpuVal} vCPU${radioList}`;
  const pkgBox = root.querySelector('.node-packages-box');
  if (pkgBox) {
    const extraVersions = Object.entries(imageState.extraPackages || {});
    const pkgNames = extraVersions.flatMap(([, items]) => items.map((p) => p.name));
    const uniqPkgs = [...new Set(pkgNames)];
    if (running && uniqPkgs.length) {
      pkgBox.innerHTML = `<div class="winbox-field">
        <select class="node-pkg-select" style="flex:1;min-width:0;height:30px;border:1px solid #ccd9e0;border-radius:6px;padding:0 6px;font-size:12px">
          ${uniqPkgs.map((p) => `<option value="${escapeText(p)}">${escapeText(p)}.npk</option>`).join('')}
        </select>
        <button type="button" class="button light" data-install-pkg="${node.id}">Установить</button>
      </div>`;
    } else if (running) {
      pkgBox.innerHTML = '<p class="form-note">Доп. пакеты (.npk) можно скачать в «Прошивки».</p>';
    }
  }
  const assignedImage = node.image || node.effectiveImage;
  const imgLabel = assignedImage
    ? `Образ: ${assignedImage}.img`
    : 'Автоматически (Stable при первом запуске)';
  root.querySelector('.device-image-label').textContent = node.config
    ? `${imgLabel} · Шаблон: ${node.config}`
    : imgLabel;
  if (running) {
    const winboxVal = `${location.hostname}:${node.winbox}`;
    const sshVal = `ssh admin@${location.hostname} -p ${node.ssh}`;
    const apiVal = `${location.hostname}:${node.api} (TLS ${node.apiSsl})`;
    const wEl = root.querySelector('.winbox-input');
    const sEl = root.querySelector('.ssh-input');
    const aEl = root.querySelector('.api-input');
    wEl.value = winboxVal; wEl.title = winboxVal;
    sEl.value = sshVal; sEl.title = sshVal;
    aEl.value = apiVal; aEl.title = apiVal;
  }
  if (node.phase) root.querySelector('.startup-phase').textContent = node.phase;
  if (node.managementError) root.querySelector('.management-message').textContent = node.managementError;
  if (node.scriptError) root.querySelector('.script-message').textContent = node.scriptError;
  if (node.status === 'error') {
    const error = document.createElement('pre');
    error.className = 'failure';
    error.textContent = node.error;
    root.querySelector('.action-pair').after(error);
  }
  if (running && shownCredentials?.id === node.id) {
    const element = root.querySelector('.credentials');
    const code = document.createElement('code');
    element.textContent = `Логин: ${shownCredentials.username} · пароль`;
    code.textContent = shownCredentials.password;
    element.append(code);
  }
  if (cliFocused) {
    const restored = root.querySelector('.cli-input');
    if (restored) {
      restored.focus({ preventScroll: true });
      if (cliPos) restored.setSelectionRange(cliPos[0], cliPos[1]);
    }
  }
}

