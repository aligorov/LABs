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
  if (kind !== 'router') return kind;
  const model = (node.model || '').toUpperCase();
  const name = (node.name || '').toUpperCase();
  const info = modelById(node.model);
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
  { id: 'wifi', label: 'Wi-Fi / CAP (ax)', symbol: 'wifi', match: (n) => tierOf(n) === 'wifi' },
  { id: 'isp', label: 'Провайдеры (ISP)', symbol: 'router', match: (n) => tierOf(n) === 'isp' },
  { id: 'router', label: 'Другие CHR', symbol: 'router', match: (n) => kindOf(n) === 'router' && tierOf(n) === 'router' },
  { id: 'qemu', label: 'Сторонние ОС (QEMU)', symbol: 'router', match: (n) => kindOf(n) === 'qemu' },
  { id: 'device', label: 'ELTEX / UniFi / TP-Link / СКС', symbol: 'switch', match: (n) => kindOf(n) === 'device' },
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

const nodeById = (id) => lab.nodes.find((node) => node.id === id);
const groupById = (gid) => (lab.groups || []).find((g) => g.id === gid);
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
const linkAt = (endpoint) => lab.links.find((link) => samePort(link.a, endpoint) || samePort(link.b, endpoint));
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

function apply(snapshot) {
  const changed = !hasLoaded || JSON.stringify(snapshot) !== JSON.stringify(lab);
  lab = snapshot;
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
}

async function poll() {
  if (guestShareToken || !authState.authenticated) return;
  const pendingVersion = version;
  if (!writes) {
    try {
      const snapshot = await api('/api/lab');
      status.textContent = workspaceScope === 'personal' ? 'Личный граф · подключено' : 'Сервер подключён';
      if (pendingVersion === version && !gesture) apply(snapshot);
    } catch (error) {
      status.textContent = 'Связь с сервером потеряна';
    }
  }
  window.setTimeout(poll, 1200);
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
  const devicesList = startable();
  const running = devicesList.filter((node) => node.status === 'running').length;
  const issues = lab.nodes.filter(hasIssue);
  const activeCount = lab.nodes.filter((node) => node.status === 'running').length;
  $('#node-count').textContent = lab.nodes.length;
  $('#running-count').textContent = `${running} из ${devicesList.length}`;
  $('#link-count').textContent = `Соединений: ${lab.links.length}`;
  $('#start-all').disabled = !devicesList.some(canStartNode);
  $('#stop-all').disabled = !devicesList.some(canStopNode);
  $('#configurations').disabled = false;

  const pill = $('#lab-health-pill');
  if (pill) {
    if (!devicesList.length) {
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
              <span class="node-icon ${kind} tier-${tier} ${node.role === 'Клиент' ? 'client' : ''}">${icon(kind)}</span>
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
  const btn = devices.querySelector(`.port[data-id="${node.id}"][data-port="${endpoint[1]}"]`);
  const yOffset = btn ? (btn.offsetTop + 11.5) : (64 + Math.max(0, visiblePortsForView(node, location.ghostPorts).indexOf(endpoint[1])) * 23);
  return { x: location.x + (side === 'right' ? 172 : 0), y: location.y + yOffset, direction: side === 'right' ? 1 : -1 };
}

function curve(a, b) {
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
    if (!hit) return 'vlan-dim';
    if (hit.mismatch) return 'audit-error';
    return (hit.aMode === 'tagged' || hit.bMode === 'tagged') ? 'vlan-tagged' : 'vlan-untagged';
  };

  const singleSvg = singleLinks.map((link) => {
    const aPt = anchor(link.a, link.b);
    const bPt = anchor(link.b, link.a);
    const path = curve(aPt, bPt);
    const cap = lab.captures?.[link.id]?.active ? 'capturing' : '';
    const imp = (link.delayMs || link.jitterMs || link.lossPct) ? 'impaired' : '';
    const aud = auditMismatchLinkIds.has(link.id) ? 'audit-error' : '';
    const xcls = xrayClass(link.id);
    const mediaCls = (uiMode === 'design' && link.media && link.media !== 'auto') ? `media-${link.media}` : '';
    const stateCls = link.disabled ? 'disabled' : (linkUp(link) ? 'running' : '');
    let cadLabel = '';
    if (uiMode === 'design') {
      const mx = Math.round((aPt.x + bPt.x) / 2);
      const my = Math.round((aPt.y + bPt.y) / 2) - 6;
      if (activeLayer === 'l1') {
        const sp = link.speedMbps ? (link.speedMbps >= 1000 ? `${link.speedMbps / 1000}G` : `${link.speedMbps}M`) : '';
        const txt = [link.label, sp, link.lengthM ? `${link.lengthM}м` : ''].filter(Boolean).join(' · ');
        if (txt) cadLabel = `<text class="cable-badge-text" x="${mx}" y="${my}" text-anchor="middle">${escapeText(txt)}</text>`;
      } else if (activeLayer === 'l2') {
        const txt = [link.lag, link.vlans ? `V:${link.vlans}` : ''].filter(Boolean).join(' · ');
        if (txt) cadLabel = `<text class="cable-badge-text" x="${mx}" y="${my}" text-anchor="middle">${escapeText(txt)}</text>`;
      }
    }
    return `<path class="cable" data-link="${link.id}" d="${path}" tabindex="0" role="button"
             aria-label="${portLabel(link.a)} — ${portLabel(link.b)}"></path>
      <path class="cable-visible ${selectionIs('link', link.id) ? 'selected' : ''} ${stateCls} ${mediaCls} ${imp} ${aud} ${xcls} ${cap}"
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
    const xcls = vlanXrayId ? (list.some((l) => xrayMap.has(l.id)) ? 'vlan-tagged' : 'vlan-dim') : '';
    const stateCls = allDisabled ? 'disabled' : (anyUp ? 'running' : '');
    const idsStr = list.map((l) => l.id).join(',');
    const midX = Math.round((aPt.x + bPt.x) / 2);
    const midY = Math.round((aPt.y + bPt.y) / 2);
    const badge = list.length > 1
      ? `<g class="cable-bundle-badge" transform="translate(${midX},${midY})"><rect x="-15" y="-9" width="30" height="18"></rect><text>×${list.length}</text></g>`
      : '';
    return `<path class="cable" data-link="${rep.id}" d="${path}" tabindex="0" role="button"
             aria-label="Связка (${list.length})"></path>
      <path class="cable-visible bundle ${list.some((l) => selectionIs('link', l.id)) ? 'selected' : ''} ${stateCls} ${anyImpaired ? 'impaired' : ''} ${anyAuditErr ? 'audit-error' : ''} ${xcls}"
            data-link-visible="${rep.id}" data-bundle-links="${idsStr}" d="${path}" aria-hidden="true"></path>${badge}`;
  }).join('');

  cables.innerHTML = singleSvg + bundleSvg;
  applyTopologyHighlight(hoveredNodeId);
}

function renderCardHtml(node, opts = {}) {
  const { isGhost = false, ghostPorts = null } = opts;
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
    return `<button class="port ${link ? 'wired' : ''} ${link && linkUp(link) ? 'live' : ''} ${samePort(armed, endpoint) ? 'armed' : ''}"
                   data-id="${node.id}" data-port="${port}" data-side="${portSide(endpoint, peer)}"
                   aria-label="${portLabel(endpoint)}" title="${peer ? portLabel(peer) : 'Свободный порт'}">
              <span class="port-name">${escapeText(label)}</span>
              ${peerText ? `<span class="port-peer">${escapeText(peerText)}</span>` : ''}
            </button>`;
  }).join('');
  const modelLabel = isGhost ? '↗ Внешний (портал)' : (kind === 'router' ? (modelOf(node) || 'CHR') : (kind === 'device' ? (node.model || 'Оборудование') : kinds[kind].label));
  const devRole = node.modelInfo?.hardware?.role;
  const cardIconName = kind === 'device' ? (devRole === 'ap' ? 'wifi' : (devRole === 'router' ? 'router' : (devRole === 'server' ? 'pc' : 'switch'))) : kind;
  const httpUrl = node.status === 'running' && node.ready?.includes('http') ? `${location.protocol}//${location.hostname}:${node.http}/` : null;
  const quickBar = `<div class="card-quick">
    ${node.console ? `<button type="button" data-quick="console" data-id="${node.id}" title="Консоль QEMU">${icon('terminal')}</button>` : ''}
    ${httpUrl ? `<a href="${httpUrl}" target="_blank" rel="noopener noreferrer" title="Открыть WebFig">${icon('external')}</a>` : ''}
    ${hasPowerControls(node) ? `<button type="button" data-quick="${canStartNode(node) ? 'start' : 'stop'}" data-id="${node.id}" title="${canStartNode(node) ? 'Запустить' : 'Остановить'}" ${node.status === 'stopping' ? 'disabled' : ''}>${icon(canStartNode(node) ? 'play' : 'stop')}</button>` : ''}
    <button type="button" data-quick="menu" data-id="${node.id}" title="Действия">${icon('more')}</button>
  </div>`;
  const expandBtn = (hiddenCount > 0 || (compactPorts && isExpanded && node.ports.length > 3))
    ? `<button type="button" class="card-more-ports" data-toggle-ports="${node.id}">${isExpanded
      ? (isGhost ? 'Свернуть порты' : 'Свернуть свободные')
      : (isGhost ? `Все порты (${node.ports.length}п)` : `+${hiddenCount} свободных (${node.ports.length}п)`)}</button>`
    : '';
  const pos = displayPosition(node);
  return `<article class="card ${isGhost ? 'ghost' : ''} ${client} tier-${tier} kind-${kind} ${issue ? 'has-issue' : ''} ${nodeSelection.has(node.id) ? 'selected' : ''}" data-card="${node.id}"
                  style="top:${pos.y}px;left:${pos.x}px">
    ${quickBar}
    <button class="card-head" data-id="${node.id}" aria-label="${escapeText(node.name)}, ${labels[node.status]}" aria-haspopup="menu" aria-pressed="${nodeSelection.has(node.id)}">
      <span class="node-icon ${kind} tier-${tier} ${client}">${icon(cardIconName)}</span>
      <span class="card-title-wrap">
        <span class="title">${escapeText(node.name)}</span>
        <span class="model-badge">${escapeText(modelLabel)}</span>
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
  hint();
}

function hint() {
  $('#canvas-hint').textContent = armed
    ? `${portLabel(armed)} → выберите второй порт (можно нажать «+ свободных» на нужной карточке). Esc — отмена.`
    : nodeSelection.size > 1
      ? `Выделено устройств: ${nodeSelection.size}. Перетащите или используйте панель действий ниже.`
      : 'Нажмите два порта чтобы соединить, кликните по устройству для инспектора или ПКМ для меню.';
}

function renderLabOverview(root) {
  const devicesList = startable();
  const running = devicesList.filter((n) => n.status === 'running').length;
  const stopped = devicesList.filter((n) => n.status === 'stopped').length;
  const starting = devicesList.filter((n) => ['starting', 'queued'].includes(n.status)).length;
  const issues = lab.nodes.filter(hasIssue);
  const modelCounts = new Map();
  for (const n of lab.nodes) {
    const key = kindOf(n) === 'router' ? (modelOf(n) || 'CHR') : kinds[kindOf(n)].label;
    modelCounts.set(key, (modelCounts.get(key) || 0) + 1);
  }
  root.innerHTML = `
    <div class="details-banner">
      <span class="detail-icon">${icon('network')}</span>
      <div><h3>Обзор стенда</h3><p>${lab.nodes.length} устройств · ${lab.links.length} связей</p></div>
    </div>
    <div class="overview-grid">
      <div class="stat-card ok"><strong>${running}/${devicesList.length}</strong><span>CHR работают</span></div>
      <div class="stat-card ${issues.length ? 'err' : ''}"><strong>${issues.length}</strong><span>С проблемами</span></div>
      <div class="stat-card"><strong>${starting}</strong><span>Запускаются</span></div>
      <div class="stat-card"><strong>${stopped}</strong><span>Остановлены</span></div>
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

function canvasPoint(clientX, clientY) {
  const rect = world.getBoundingClientRect();
  return { x: (clientX - rect.left) / scale, y: (clientY - rect.top) / scale };
}

const maxCoordinate = 8192;
const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
const coordinate = (value) => Math.round(clamp(value, 0, maxCoordinate));

function endpointOf(element) {
  const port = element?.closest('.port');
  return port ? [+port.dataset.id, +port.dataset.port] : null;
}

function connect(port) {
  if (!port) return;
  const existing = linkAt(port);
  if (existing && !armed) {
    select('link', existing.id);
    return;
  }
  if (existing) {
    notify('Этот порт уже подключён.');
    return;
  }
  if (!armed || samePort(armed, port)) {
    armed = armed ? null : port;
    renderCanvas();
    const target = devices.querySelector(`.port[data-id="${port[0]}"][data-port="${port[1]}"]`);
    target?.focus({ preventScroll: true });
    return;
  }
  if (armed[0] === port[0]) {
    notify('Выберите порт другого устройства.');
    return;
  }
  const a = armed;
  armed = null;
  renderCanvas();
  void change('/api/links', 'POST', { a, b: port }).then((snapshot) => {
    const link = snapshot.links.find((entry) => samePort(entry.a, a) && samePort(entry.b, port));
    if (link) select('link', link.id);
  }).catch(() => {});
}

$('#canvas-breadcrumbs')?.addEventListener('click', (event) => {
  const crumb = event.target.closest('[data-crumb-group]');
  if (crumb) enterGroup(crumb.dataset.crumbGroup || null);
});

function focusNodeOnCanvas(id) {
  const node = nodeById(id);
  if (!node) return;
  if (!isNodeDirectlyVisible(node)) {
    currentGroupId = node.groupId || null;
    autoFit = false;
  }
  select('node', id);
  const pos = displayPosition(node);
  viewport.scrollTo({
    left: Math.max(0, pos.x * scale - viewport.clientWidth * .38),
    top: Math.max(0, pos.y * scale - viewport.clientHeight * .32),
    behavior: 'smooth',
  });
}

viewport.addEventListener('pointerdown', (event) => {
  if (gesture || canvasMovePending) return;
  if (event.button === 1 || (event.button === 0 && spacePressed)) {
    event.preventDefault();
    gesture = {
      pointerId: event.pointerId,
      kind: 'pan',
      startX: event.clientX,
      startY: event.clientY,
      scrollLeft: viewport.scrollLeft,
      scrollTop: viewport.scrollTop,
      moved: true,
    };
    viewport.classList.add('is-panning');
    viewport.setPointerCapture(event.pointerId);
    return;
  }
  if (event.button !== 0) return;
  if (event.target.closest('.card-quick, .card-more-ports, [data-open-group], [data-toggle-expand-group], .canvas-note-actions')) return;
  const port = endpointOf(event.target);
  const noteEl = !port && event.target.closest('.canvas-note');
  const card = !port && !noteEl && event.target.closest('.card');
  const gCard = !card && !noteEl && event.target.closest('.group-card');
  const frameHead = !card && !gCard && !noteEl && event.target.closest('.group-frame-head');
  const pointer = { pointerId: event.pointerId, startX: event.clientX, startY: event.clientY, moved: false };
  if (port) {
    gesture = { ...pointer, kind: 'cable', port, hasCable: Boolean(linkAt(port)) };
  } else if (noteEl) {
    const nid = noteEl.dataset.noteId;
    const note = (lab.notes || []).find((n) => n.id === nid);
    if (!note) return;
    gesture = { ...pointer, kind: 'move-note', nid, originX: note.x, originY: note.y, x: note.x, y: note.y,
      start: canvasPoint(event.clientX, event.clientY) };
  } else if (gCard) {
    const gid = gCard.dataset.groupCard;
    const grp = groupById(gid);
    if (!grp) return;
    if (!selectionIs('group', gid)) select('group', gid);
    const gp = groupPosition(grp);
    gesture = { ...pointer, kind: 'move-group', gid, originX: grp.x, originY: grp.y, dispX: gp.x, dispY: gp.y,
      x: gp.x, y: gp.y, dx: 0, dy: 0, start: canvasPoint(event.clientX, event.clientY) };
  } else if (frameHead) {
    const gid = frameHead.dataset.frameDrag;
    const grp = groupById(gid);
    if (!grp) return;
    if (!selectionIs('group', gid)) select('group', gid);
    const frameEl = devices.querySelector(`[data-group-frame="${CSS.escape(gid)}"]`);
    const origins = nodesInGroupTree(gid)
      .filter((n) => displayLayout.has(n.id))
      .map((n) => {
        const disp = displayPosition(n);
        return { id: n.id, rawX: n.x, rawY: n.y, dispX: disp.x, dispY: disp.y };
      });
    gesture = {
      ...pointer,
      kind: 'move-frame',
      gid,
      grpOriginX: grp.x,
      grpOriginY: grp.y,
      frameLeft: parseFloat(frameEl?.style.left || '0'),
      frameTop: parseFloat(frameEl?.style.top || '0'),
      origins,
      positions: new Map(),
      dx: 0,
      dy: 0,
      start: canvasPoint(event.clientX, event.clientY),
    };
  } else if (card) {
    const id = Number(card.dataset.card);
    if (card.classList.contains('ghost')) {
      if (!selectionIs('node', id)) select('node', id);
      gesture = { ...pointer, kind: 'ghost-click', id };
    } else {
      if ((isMac ? event.metaKey : event.ctrlKey) || (!isMac && event.metaKey)) {
        lastCardClick = null;
        toggleSelectedNode(id);
        return;
      }
      if (isMac && event.ctrlKey) return;
      if (!nodeSelection.has(id)) select('node', id);
      else if (!selectionIs('node', id)) selectNodes(nodeSelection, id);
      const origins = [...nodeSelection].map((nodeId) => {
        const n = nodeById(nodeId);
        const disp = displayPosition(n);
        return { id: n.id, rawX: n.x, rawY: n.y, dispX: disp.x, dispY: disp.y };
      });
      gesture = { ...pointer, kind: 'move', id, origins, positions: new Map(), dx: 0, dy: 0,
        start: canvasPoint(event.clientX, event.clientY) };
    }
  } else if (!event.target.closest('[data-link]') && event.pointerType !== 'touch') {
    const initial = (event.ctrlKey || event.metaKey) ? new Set(nodeSelection) : new Set();
    gesture = { ...pointer, kind: 'marquee', initial, selection: initial,
      start: canvasPoint(event.clientX, event.clientY) };
  } else {
    return;
  }
  viewport.setPointerCapture(event.pointerId);
});

function previewNodeMove(drag, point) {
  const minRawX = Math.min(...drag.origins.map((o) => o.rawX));
  const maxRawX = Math.max(...drag.origins.map((o) => o.rawX));
  const minRawY = Math.min(...drag.origins.map((o) => o.rawY));
  const maxRawY = Math.max(...drag.origins.map((o) => o.rawY));
  const minDispX = Math.min(...drag.origins.map((o) => o.dispX));
  const minDispY = Math.min(...drag.origins.map((o) => o.dispY));
  const dx = clamp(Math.round(point.x - drag.start.x), -Math.min(minRawX, minDispX), maxCoordinate - maxRawX);
  const dy = clamp(Math.round(point.y - drag.start.y), -Math.min(minRawY, minDispY), maxCoordinate - maxRawY);
  drag.dx = dx;
  drag.dy = dy;
  for (const o of drag.origins) {
    const position = { id: o.id, x: o.dispX + dx, y: o.dispY + dy };
    drag.positions.set(o.id, position);
    const card = devices.querySelector(`[data-card="${o.id}"]`);
    if (card) {
      card.style.left = `${position.x}px`;
      card.style.top = `${position.y}px`;
      card.classList.add('moving');
    }
  }
  for (const button of devices.querySelectorAll('.port.wired')) {
    const end = endpointOf(button);
    const link = end && linkAt(end);
    if (link) button.dataset.side = portSide(end, farPort(link, end));
  }
  renderCables();
}

function previewGroupMove(drag, point) {
  const dx = Math.round(point.x - drag.start.x);
  const dy = Math.round(point.y - drag.start.y);
  drag.dx = clamp(dx, -Math.min(drag.originX, drag.dispX), maxCoordinate - drag.originX);
  drag.dy = clamp(dy, -Math.min(drag.originY, drag.dispY), maxCoordinate - drag.originY);
  drag.x = drag.dispX + drag.dx;
  drag.y = drag.dispY + drag.dy;
  const gCard = devices.querySelector(`[data-group-card="${CSS.escape(drag.gid)}"]`);
  if (gCard) {
    gCard.style.left = `${drag.x}px`;
    gCard.style.top = `${drag.y}px`;
  }
  renderCables();
}

function previewFrameMove(drag, point) {
  if (!drag.origins.length) return;
  const minRawX = Math.min(drag.grpOriginX, ...drag.origins.map((o) => o.rawX));
  const maxRawX = Math.max(drag.grpOriginX, ...drag.origins.map((o) => o.rawX));
  const minRawY = Math.min(drag.grpOriginY, ...drag.origins.map((o) => o.rawY));
  const maxRawY = Math.max(drag.grpOriginY, ...drag.origins.map((o) => o.rawY));
  const dx = clamp(Math.round(point.x - drag.start.x), -minRawX, maxCoordinate - maxRawX);
  const dy = clamp(Math.round(point.y - drag.start.y), -minRawY, maxCoordinate - maxRawY);
  drag.dx = dx;
  drag.dy = dy;
  const frameEl = devices.querySelector(`[data-group-frame="${CSS.escape(drag.gid)}"]`);
  if (frameEl) {
    frameEl.style.left = `${drag.frameLeft + dx}px`;
    frameEl.style.top = `${drag.frameTop + dy}px`;
  }
  for (const o of drag.origins) {
    const pos = { id: o.id, x: o.dispX + dx, y: o.dispY + dy };
    drag.positions.set(o.id, pos);
    const card = devices.querySelector(`[data-card="${o.id}"]`);
    if (card) {
      card.style.left = `${pos.x}px`;
      card.style.top = `${pos.y}px`;
      card.classList.add('moving');
    }
  }
  for (const button of devices.querySelectorAll('.port.wired')) {
    const end = endpointOf(button);
    const link = end && linkAt(end);
    if (link) button.dataset.side = portSide(end, farPort(link, end));
  }
  renderCables();
}

function previewMarquee(drag, point) {
  const width = world.offsetWidth, height = world.offsetHeight;
  const left = clamp(Math.min(drag.start.x, point.x), 0, width);
  const right = clamp(Math.max(drag.start.x, point.x), 0, width);
  const top = clamp(Math.min(drag.start.y, point.y), 0, height);
  const bottom = clamp(Math.max(drag.start.y, point.y), 0, height);
  selectionBox.style.left = `${left}px`;
  selectionBox.style.top = `${top}px`;
  selectionBox.style.width = `${right - left}px`;
  selectionBox.style.height = `${bottom - top}px`;
  selectionBox.hidden = false;
  const selection = new Set(drag.initial);
  for (const card of devices.children) {
    if (!card.dataset.card || card.classList.contains('ghost')) continue;
    const node = nodeById(Number(card.dataset.card));
    const disp = displayPosition(node);
    if (disp.x < right && disp.x + card.offsetWidth > left &&
        disp.y < bottom && disp.y + card.offsetHeight > top) {
      selection.add(node.id);
    }
    card.classList.toggle('selected', selection.has(node.id));
  }
  drag.selection = selection;
}

viewport.addEventListener('pointermove', (event) => {
  if (!gesture || event.pointerId !== gesture.pointerId) return;
  if (gesture.kind === 'pan') {
    viewport.scrollLeft = gesture.scrollLeft - (event.clientX - gesture.startX);
    viewport.scrollTop = gesture.scrollTop - (event.clientY - gesture.startY);
    return;
  }
  const dx = event.clientX - gesture.startX;
  const dy = event.clientY - gesture.startY;
  if (!gesture.moved && Math.abs(dx) + Math.abs(dy) < 5) return;
  gesture.moved = true;
  const point = canvasPoint(event.clientX, event.clientY);
  if (gesture.kind === 'move') {
    previewNodeMove(gesture, point);
  } else if (gesture.kind === 'move-group') {
    previewGroupMove(gesture, point);
  } else if (gesture.kind === 'move-note') {
    gesture.x = coordinate(gesture.originX + Math.round(point.x - gesture.start.x));
    gesture.y = coordinate(gesture.originY + Math.round(point.y - gesture.start.y));
    const el = devices.querySelector(`[data-note-id="${CSS.escape(gesture.nid)}"]`);
    if (el) { el.style.left = `${gesture.x}px`; el.style.top = `${gesture.y}px`; }
  } else if (gesture.kind === 'move-frame') {
    previewFrameMove(gesture, point);
  } else if (gesture.kind === 'marquee') {
    previewMarquee(gesture, point);
  } else if (gesture.kind === 'cable' && !gesture.hasCable) {
    const from = anchor(gesture.port);
    point.direction = point.x > from.x ? -1 : 1;
    draft.setAttribute('d', curve(from, point));
    draft.removeAttribute('hidden');
  }
});

viewport.addEventListener('pointerup', (event) => {
  if (!gesture || event.pointerId !== gesture.pointerId) return;
  const complete = gesture;
  gesture = null;
  viewport.classList.remove('is-panning');
  selectionBox.hidden = true;
  draft.setAttribute('hidden', '');
  if (complete.kind === 'pan') return;
  if (complete.kind === 'marquee') {
    lastCardClick = null;
    armed = null;
    selectNodes(complete.selection, selected?.id);
    return;
  }
  if (complete.kind === 'move-note') {
    if (complete.moved) {
      canvasMovePending = true;
      void change(`/api/notes/${encodeURIComponent(complete.nid)}`, 'PATCH', { x: complete.x, y: complete.y })
        .catch(() => {}).finally(() => { canvasMovePending = false; renderCanvas(); });
    }
    return;
  }
  if (complete.kind === 'move-group') {
    if (complete.moved) {
      lastGroupClick = null;
      canvasMovePending = true;
      void change(`/api/groups/${encodeURIComponent(complete.gid)}`, 'PATCH', {
        x: coordinate(complete.originX + (complete.dx || 0)),
        y: coordinate(complete.originY + (complete.dy || 0)),
      }).catch(() => {}).finally(() => { canvasMovePending = false; renderCanvas(); });
    } else {
      const now = performance.now();
      if (lastGroupClick?.id === complete.gid && now - lastGroupClick.time < 450) {
        lastGroupClick = null;
        enterGroup(complete.gid);
      } else {
        lastGroupClick = { id: complete.gid, time: now };
      }
    }
    return;
  }
  if (complete.kind === 'move-frame') {
    if (complete.moved && (complete.dx || complete.dy)) {
      lastGroupClick = null;
      canvasMovePending = true;
      void change(`/api/groups/${encodeURIComponent(complete.gid)}`, 'PATCH', {
        x: coordinate(complete.grpOriginX + complete.dx),
        y: coordinate(complete.grpOriginY + complete.dy),
      }).catch(() => {}).finally(() => { canvasMovePending = false; renderCanvas(); });
    } else {
      const now = performance.now();
      if (lastGroupClick?.id === complete.gid && now - lastGroupClick.time < 450) {
        lastGroupClick = null;
        enterGroup(complete.gid);
      } else {
        lastGroupClick = { id: complete.gid, time: now };
      }
    }
    return;
  }
  if (complete.kind === 'ghost-click') {
    if (!complete.moved) {
      const now = performance.now();
      if (lastCardClick?.id === complete.id && now - lastCardClick.time < 450) {
        lastCardClick = null;
        const gNode = nodeById(complete.id);
        if (gNode) enterGroup(gNode.groupId || null);
      } else {
        lastCardClick = { id: complete.id, time: now };
      }
    }
    return;
  }
  if (complete.kind === 'move') {
    if (complete.moved) {
      lastCardClick = null;
      undoStack.push({ type: 'positions', positions: complete.origins.map((o) => ({ id: o.id, x: o.rawX, y: o.rawY })) });
      if (undoStack.length > 25) undoStack.shift();
      const positions = complete.origins.map((o) => ({
        id: o.id,
        x: coordinate(o.rawX + (complete.dx || 0)),
        y: coordinate(o.rawY + (complete.dy || 0)),
      }));
      canvasMovePending = true;
      void change('/api/nodes/positions', 'PATCH', { positions }).catch(() => {}).finally(() => {
        canvasMovePending = false;
        renderCanvas();
      });
    } else {
      if (nodeSelection.size > 1) select('node', complete.id);
      const now = performance.now();
      if (lastCardClick?.id === complete.id && now - lastCardClick.time < 450) {
        lastCardClick = null;
        void openConsole(complete.id);
      } else {
        lastCardClick = { id: complete.id, time: now };
      }
    }
    return;
  }
  if (!complete.moved) {
    connect(complete.port);
  } else if (!complete.hasCable) {
    const target = endpointOf(document.elementFromPoint(event.clientX, event.clientY));
    if (target && !samePort(complete.port, target)) {
      armed = complete.port;
      connect(target);
      renderCanvas();
    }
  }
});

function cancelCanvasGesture() {
  const { pointerId } = gesture;
  gesture = null;
  viewport.classList.remove('is-panning');
  if (viewport.hasPointerCapture(pointerId)) viewport.releasePointerCapture(pointerId);
  selectionBox.hidden = true;
  draft.setAttribute('hidden', '');
  renderCanvas();
}

viewport.addEventListener('pointercancel', (event) => {
  if (gesture?.pointerId === event.pointerId) cancelCanvasGesture();
});

viewport.addEventListener('click', (event) => {
  const openGrp = event.target.closest('[data-open-group]');
  if (openGrp) {
    enterGroup(openGrp.dataset.openGroup || null);
    return;
  }
  const toggleGrp = event.target.closest('[data-toggle-expand-group]');
  if (toggleGrp) {
    const gid = toggleGrp.dataset.toggleExpandGroup;
    const grp = groupById(gid);
    if (grp) {
      void change(`/api/groups/${encodeURIComponent(gid)}`, 'PATCH', { expanded: !grp.expanded }).catch(() => {});
    }
    return;
  }
  const toggleBtn = event.target.closest('[data-toggle-ports]');
  if (toggleBtn) {
    const id = Number(toggleBtn.dataset.togglePorts);
    if (!expandedCards.delete(id)) expandedCards.add(id);
    renderCanvas();
    return;
  }
  const quickBtn = event.target.closest('[data-quick]');
  if (quickBtn) {
    const id = Number(quickBtn.dataset.id);
    const act = quickBtn.dataset.quick;
    if (act === 'menu') {
      const rect = quickBtn.getBoundingClientRect();
      openNodeMenu(id, rect.right, rect.bottom + 4, viewport);
    } else {
      void performDeviceAction(id, act, quickBtn);
    }
    return;
  }
  const cable = event.target.closest('[data-link]');
  if (cable) select('link', cable.dataset.link);
  if (event.detail === 0) {
    const port = endpointOf(event.target);
    const head = event.target.closest('.card-head');
    if (port) connect(port);
    else if (head) {
      const id = Number(head.dataset.id);
      if (event.ctrlKey || event.metaKey) toggleSelectedNode(id);
      else select('node', id);
    }
  }
});

devices.addEventListener('pointerover', (event) => {
  const card = event.target.closest('.card');
  const id = card ? Number(card.dataset.card) : null;
  if (id !== hoveredNodeId) applyTopologyHighlight(id);
});
devices.addEventListener('pointerleave', () => applyTopologyHighlight(null));
viewport.addEventListener('mouseleave', () => applyTopologyHighlight(null));
window.addEventListener('blur', () => {
  spacePressed = false;
  viewport.classList.remove('can-pan', 'is-panning');
  applyTopologyHighlight(null);
});

cables.addEventListener('pointerover', (event) => {
  const cableEl = event.target.closest('[data-link]');
  if (!cableEl) return;
  const link = lab.links.find((l) => l.id === cableEl.dataset.link);
  if (!link) return;
  for (const card of devices.children) {
    if (!card.dataset.card) continue;
    const cid = Number(card.dataset.card);
    const hit = cid === link.a[0] || cid === link.b[0];
    card.classList.toggle('topology-focus', hit);
    card.classList.toggle('topology-dimmed', !hit);
  }
  for (const path of cables.querySelectorAll('.cable-visible')) {
    const bundleIds = path.dataset.bundleLinks ? path.dataset.bundleLinks.split(',') : [path.dataset.linkVisible];
    const hit = bundleIds.includes(link.id);
    path.classList.toggle('topology-focus', hit);
    path.classList.toggle('topology-dimmed', !hit);
  }
  const st = lab.linkStats?.[link.id];
  const impNote = [link.delayMs ? `${link.delayMs}ms` : '', link.lossPct ? `${link.lossPct}% loss` : ''].filter(Boolean).join(', ');
  const rateNote = st?.bps ? ` · ${st.bps >= 1000 ? `${(st.bps / 1000).toFixed(1)} кбит/с` : `${st.bps} бит/с`} (${st.pps} pps)` : '';
  $('#canvas-hint').textContent = `${portLabel(link.a)} ↔ ${portLabel(link.b)}${rateNote}${impNote ? ` · [${impNote}]` : ''}`;
});
cables.addEventListener('pointerleave', () => {
  applyTopologyHighlight(hoveredNodeId);
  hint();
});

viewport.addEventListener('keydown', (event) => {
  const cable = event.target.closest('[data-link]');
  if (cable && ['Enter', ' '].includes(event.key)) {
    event.preventDefault();
    select('link', cable.dataset.link);
  }
});

function bindNodeMenu(root, key) {
  function open(event, fromKeyboard) {
    const target = event.target.closest(`[data-${key}]`);
    if (!target || gesture) return;
    event.preventDefault();
    const anchor = fromKeyboard ? target.getBoundingClientRect() : null;
    const x = anchor ? anchor.left + 12 : event.clientX;
    const y = anchor ? Math.min(anchor.top + 26, anchor.bottom) : event.clientY;
    openNodeMenu(Number(target.dataset[key]), x, y, root);
  }
  root.addEventListener('contextmenu', (event) => open(event, false));
  root.addEventListener('keydown', (event) => {
    if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) open(event, true);
  });
}

bindNodeMenu(viewport, 'card');
bindNodeMenu(inventoryList, 'node');

function openNodeMenu(id, x, y, root) {
  if (!nodeById(id)) return;
  armed = null;
  lastCardClick = null;
  menuAnchor = { id, x, y, root };
  if (nodeSelection.has(id)) selectNodes(nodeSelection, id);
  else select('node', id);
}

function closeNodeMenu(restoreFocus = false) {
  if (!menuAnchor) return;
  const { id, root } = menuAnchor;
  menuAnchor = null;
  nodeMenu.hidePopover();
  if (restoreFocus) {
    const selector = root === inventoryList ? `[data-node="${id}"]` : `.card-head[data-id="${id}"]`;
    root.querySelector(selector)?.focus({ preventScroll: true });
  }
}

function groupNodeActions(nodes) {
  const devices = nodes.filter(hasPowerControls);
  const stoppedCount = devices.filter((node) => node.status === 'stopped').length;
  const runningCount = devices.filter((node) => node.status === 'running').length;
  return [
    ['start-selected', `Запустить выделенные (${stoppedCount})`, 'play', stoppedCount > 0],
    ['stop-selected', `Остановить выделенные (${runningCount})`, 'stop', runningCount > 0],
    ['delete-selected', `Удалить выделенные (${nodes.length})`, 'trash', nodes.every(canDeleteNode)],
  ];
}

function singleNodeActions(node) {
  const kind = kindOf(node);
  const canStart = canStartNode(node);
  const running = node.status === 'running';
  return [
    ...(hasPowerControls(node) ? [
      ['start', 'Запустить', 'play', canStart],
      ['stop', 'Остановить', 'stop', canStopNode(node)],
    ] : []),
    ['name', 'Редактировать', 'edit', true],
    ...(kind === 'router' ? [
      ['console', 'Консоль QEMU', 'terminal', node.console],
      ['copy-winbox', 'Копировать адрес WinBox', 'link', running],
      ['model', 'Модель MikroTik', 'router', canStart],
      ['ports', 'Настроить порты', 'network', canStart],
      ['image', 'Сменить прошивку', 'archive', canStart],
      ['script', 'Скрипт запуска', 'edit', true],
    ] : []),
    ...(kind === 'switch' ? [['ports', 'Настроить порты', 'network', true]] : []),
    ...(kind === 'pc' ? [
      ['pc-terminal', 'Терминал', 'terminal', running],
      ['pc-network', 'Настроить IPv4', 'network', canStart],
    ] : []),
    ['delete', 'Удалить', 'trash', canDeleteNode(node)],
  ];
}

function renderNodeMenu() {
  if (!menuAnchor) return;
  const node = nodeById(menuAnchor.id);
  if (!node) {
    closeNodeMenu();
    return;
  }
  const currentAction = nodeMenu.contains(document.activeElement) ? document.activeElement.dataset.action : null;
  const group = nodeSelection.size > 1;
  const nodes = lab.nodes.filter((device) => nodeSelection.has(device.id));
  const actions = group ? groupNodeActions(nodes) : singleNodeActions(node);
  const title = group ? `Выделенные устройства (${nodes.length})` : node.name;
  nodeMenu.setAttribute('aria-label', group ? title : `Действия устройства ${title}`);
  nodeMenu.innerHTML = `<div class="node-menu-title" aria-hidden="true">${title}</div>
    ${actions.map(([action, label, symbol, enabled]) => `<button type="button" role="menuitem" tabindex="-1"
      data-action="${action}" ${enabled ? '' : 'disabled'}>${icon(symbol)}${label}</button>`).join('')}`;
  if (!nodeMenu.matches(':popover-open')) nodeMenu.showPopover();
  const left = Math.max(8, Math.min(menuAnchor.x, document.documentElement.clientWidth - nodeMenu.offsetWidth - 8));
  const top = Math.max(8, Math.min(menuAnchor.y, document.documentElement.clientHeight - nodeMenu.offsetHeight - 8));
  nodeMenu.style.left = `${left}px`;
  nodeMenu.style.top = `${top}px`;
  const button = currentAction && nodeMenu.querySelector(`[data-action="${currentAction}"]:enabled`);
  (button || nodeMenu.querySelector('button:enabled'))?.focus({ preventScroll: true });
}

nodeMenu.addEventListener('click', (event) => {
  const button = event.target.closest('button:enabled');
  if (!button || !menuAnchor) return;
  const { id } = menuAnchor;
  const { action } = button.dataset;
  closeNodeMenu(true);
  if (action === 'start-selected' || action === 'stop-selected') {
    void change('/api/nodes/power', 'POST', { ids: [...nodeSelection], action: action.split('-')[0] }).catch(() => {});
    return;
  }
  if (action === 'delete-selected') {
    openRemoveDevices(lab.nodes.filter((node) => nodeSelection.has(node.id)));
    return;
  }
  void performDeviceAction(id, action);
});

nodeMenu.addEventListener('keydown', (event) => {
  const { key } = event;
  if (key === 'Escape' || key === 'Tab') {
    if (key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
    }
    closeNodeMenu(true);
    return;
  }
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(key)) return;
  event.preventDefault();
  const buttons = [...nodeMenu.querySelectorAll('button:enabled')];
  const index = buttons.indexOf(document.activeElement);
  const delta = key === 'ArrowDown' ? 1 : -1;
  const next = key === 'Home' ? 0 : key === 'End' ? buttons.length - 1
    : (index + delta + buttons.length) % buttons.length;
  buttons[next]?.focus();
});

document.addEventListener('pointerdown', (event) => {
  if (!nodeMenu.contains(event.target)) closeNodeMenu();
  if (equipmentPicker.open && !equipmentPicker.contains(event.target)) equipmentPicker.open = false;
});
document.addEventListener('scroll', (event) => {
  if (event.target !== nodeMenu) closeNodeMenu();
}, true);
window.addEventListener('resize', () => closeNodeMenu());

document.addEventListener('keydown', (event) => {
  if (event.code === 'Space' && !event.target.closest('input, textarea, select, button, [contenteditable]')) {
    event.preventDefault();
    if (!spacePressed) {
      spacePressed = true;
      viewport.classList.add('can-pan');
    }
    return;
  }
  if (event.defaultPrevented || event.key !== 'Escape') return;
  if (equipmentPicker.open && equipmentPicker.contains(document.activeElement)) {
    equipmentPicker.open = false;
    equipmentPicker.querySelector('summary').focus();
  }
  if (gesture) cancelCanvasGesture();
  if (armed) {
    armed = null;
    renderCanvas();
  }
});

document.addEventListener('keyup', (event) => {
  if (event.code === 'Space') {
    spacePressed = false;
    viewport.classList.remove('can-pan');
  }
});

inventoryList.addEventListener('click', (event) => {
  const groupPower = event.target.closest('[data-group-power]');
  if (groupPower) {
    const group = inventoryGroups.find((g) => g.id === groupPower.dataset.groupId);
    const act = groupPower.dataset.groupPower;
    if (group) {
      const ids = lab.nodes
        .filter((n) => group.match(n) && hasPowerControls(n) && (act === 'start' ? canStartNode(n) : canStopNode(n)))
        .map((n) => n.id);
      if (ids.length) void change('/api/nodes/power', 'POST', { ids, action: act }).catch(() => {});
    }
    return;
  }
  const rowAction = event.target.closest('[data-row-action]');
  if (rowAction) {
    void performDeviceAction(Number(rowAction.dataset.nodeId), rowAction.dataset.rowAction, rowAction);
    return;
  }
  const group = event.target.closest('[data-group]');
  if (group) {
    const { group: kind } = group.dataset;
    if (!collapsedGroups.delete(kind)) collapsedGroups.add(kind);
    renderInventory();
    return;
  }
  const button = event.target.closest('[data-node]');
  if (button) {
    const id = Number(button.dataset.node);
    if (event.ctrlKey || event.metaKey) toggleSelectedNode(id);
    else focusNodeOnCanvas(id);
  }
});

$('#inventory-search')?.addEventListener('input', (event) => {
  inventorySearch = event.target.value;
  renderInventory();
});

for (const pillBtn of document.querySelectorAll('.filter-pill[data-filter]')) {
  pillBtn.addEventListener('click', () => {
    inventoryFilter = pillBtn.dataset.filter;
    render();
  });
}

$('#clear-selection')?.addEventListener('click', () => {
  nodeSelection.clear();
  selected = null;
  render();
});

$('#batch-bar')?.addEventListener('click', (event) => {
  const btn = event.target.closest('[data-batch]');
  if (!btn) return;
  const act = btn.dataset.batch;
  if (act === 'clear') {
    nodeSelection.clear();
    selected = null;
    render();
  } else if (act === 'start' || act === 'stop') {
    void change('/api/nodes/power', 'POST', { ids: [...nodeSelection], action: act }).catch(() => {});
  } else if (act === 'group') {
    openGroupDialog({ mode: 'create', nodeIds: [...nodeSelection] });
  } else if (act === 'delete') {
    openRemoveDevices(lab.nodes.filter((n) => nodeSelection.has(n.id)));
  }
});

$('#toggle-compact-ports')?.addEventListener('click', () => {
  compactPorts = !compactPorts;
  if (compactPorts) expandedCards.clear();
  $('#toggle-compact-ports').classList.toggle('is-toggled', compactPorts);
  render();
});

for (const [btnId, cls] of [['#toggle-left-pane', 'collapse-left'], ['#toggle-right-pane', 'collapse-right']]) {
  $(btnId)?.addEventListener('click', () => {
    const ws = $('.workspace');
    if (!ws) return;
    const collapsed = ws.classList.toggle(cls);
    $(btnId).classList.toggle('is-toggled', !collapsed);
    window.setTimeout(sizeWorld, 180);
  });
}

$('#auto-layout')?.addEventListener('click', () => { void autoLayout(); });

async function autoLayout() {
  const targetNodes = viewItems().directNodes;
  if (!targetNodes.length) return;
  const rank = (n) => {
    const k = kindOf(n);
    if (k === 'nat') return 0;
    const t = tierOf(n);
    if (t === 'isp') return 1;
    if (k === 'switch') return 2;
    if (t === 'core') return 3;
    if (t === 'transit' || t === 'zone') return 4;
    if (t === 'rack' || t === 'router') return 5;
    return 7;
  };
  const cols = new Map();
  const addCol = (col, n) => {
    if (!cols.has(col)) cols.set(col, []);
    cols.get(col).push(n);
  };
  const racks = [];
  for (const n of targetNodes) {
    const r = rank(n);
    if (r === 5) racks.push(n);
    else addCol(r, n);
  }
  const byName = (a, b) => a.name.localeCompare(b.name, undefined, { numeric: true });
  racks.sort(byName);
  if (racks.length > 4) {
    const half = Math.ceil(racks.length / 2);
    racks.slice(0, half).forEach((n) => addCol(5, n));
    racks.slice(half).forEach((n) => addCol(6, n));
  } else if (racks.length) {
    racks.forEach((n) => addCol(5, n));
  }

  const positions = [];
  const colXs = { 0: 40, 1: 270, 2: 500, 3: 750, 4: 1030, 5: 1300, 6: 1545, 7: 1790 };
  const colList = [...cols.keys()].sort((a, b) => a - b);
  const gap = 26;
  const colHeights = new Map();
  let maxColH = 620;
  for (const c of colList) {
    const items = cols.get(c).sort((a, b) => {
      if (c === 4) {
        const ta = tierOf(a) === 'transit' ? 0 : 1;
        const tb = tierOf(b) === 'transit' ? 0 : 1;
        if (ta !== tb) return ta - tb;
      }
      return byName(a, b);
    });
    const heights = items.map(cardRenderedHeight);
    const totalH = heights.reduce((sum, h) => sum + h, 0) + Math.max(0, items.length - 1) * gap;
    colHeights.set(c, { items, heights, totalH });
    if (totalH > maxColH) maxColH = totalH;
  }
  const centerY = 40 + maxColH / 2;
  for (const c of colList) {
    const { items, heights, totalH } = colHeights.get(c);
    let y = Math.max(40, Math.round(centerY - totalH / 2));
    items.forEach((n, i) => {
      positions.push({ id: n.id, x: colXs[c] ?? (40 + c * 255), y });
      y += heights[i] + gap;
    });
  }
  try {
    await change('/api/nodes/positions', 'PATCH', { positions });
    autoFit = true;
    sizeWorld();
    notify('Схема аккуратно выровнена по уровням');
  } catch {
    // change reports error
  }
}

$('#details').addEventListener('click', (event) => {
  const openGrp = event.target.closest('[data-open-group]');
  if (openGrp) {
    event.preventDefault();
    enterGroup(openGrp.dataset.openGroup || null);
    return;
  }
  const selGrp = event.target.closest('[data-select-group]');
  if (selGrp) {
    select('group', selGrp.dataset.selectGroup);
    return;
  }
  const toggleGrp = event.target.closest('[data-toggle-expand-group]');
  if (toggleGrp) {
    const gid = toggleGrp.dataset.toggleExpandGroup;
    const grp = groupById(gid);
    if (grp) void change(`/api/groups/${encodeURIComponent(gid)}`, 'PATCH', { expanded: !grp.expanded }).catch(() => {});
    return;
  }
  const editGrp = event.target.closest('[data-edit-group]');
  if (editGrp) {
    openGroupDialog({ mode: 'edit', gid: editGrp.dataset.editGroup });
    return;
  }
  const grpAct = event.target.closest('[data-group-action]');
  if (grpAct) {
    grpAct.disabled = true;
    const gid = grpAct.dataset.groupId;
    const act = grpAct.dataset.groupAction;
    void change(`/api/groups/${encodeURIComponent(gid)}/${act}`, 'POST', {}).catch(() => renderDetails());
    return;
  }
  const remMember = event.target.closest('[data-remove-from-group]');
  if (remMember) {
    const nodeId = Number(remMember.dataset.removeFromGroup);
    const gid = remMember.dataset.groupId;
    const grp = groupById(gid);
    remMember.disabled = true;
    void change(`/api/nodes/${nodeId}/settings`, 'PATCH', { groupId: grp?.parentGroupId || null })
      .catch(() => renderDetails());
    return;
  }
  const disbandBtn = event.target.closest('[data-disband-group]');
  if (disbandBtn) {
    const gid = disbandBtn.dataset.disbandGroup;
    const grp = groupById(gid);
    disbandBtn.disabled = true;
    void change(`/api/groups/${encodeURIComponent(gid)}`, 'DELETE')
      .then(() => {
        if (currentGroupId === gid) currentGroupId = grp?.parentGroupId || null;
        if (selected?.type === 'group' && selected.id === gid) selected = null;
        render();
      })
      .catch(() => renderDetails());
    return;
  }
  const focusBtn = event.target.closest('[data-focus-node]');
  if (focusBtn) {
    event.preventDefault();
    focusNodeOnCanvas(Number(focusBtn.dataset.focusNode));
    return;
  }
  const unlinkBtn = event.target.closest('[data-unlink-id]');
  if (unlinkBtn) {
    unlinkBtn.disabled = true;
    void change(`/api/links/${unlinkBtn.dataset.unlinkId}`, 'DELETE').catch(() => renderDetails());
    return;
  }
  const cliChip = event.target.closest('[data-cli-cmd]');
  if (cliChip && selected?.type === 'node') {
    void runRouterCli(selected.id, cliChip.dataset.cliCmd);
    return;
  }
  const cliCopy = event.target.closest('[data-cli-copy]');
  if (cliCopy) {
    const out = cliState.get(Number(cliCopy.dataset.cliCopy))?.output;
    if (out) void copyText(out, 'Вывод CLI скопирован');
    return;
  }
  const cliClear = event.target.closest('[data-cli-clear]');
  if (cliClear) {
    const id = Number(cliClear.dataset.cliClear);
    const prev = cliState.get(id) || { cmd: '/ip/address/print' };
    cliState.set(id, { ...prev, output: '', busy: false, error: false });
    renderDetails();
    return;
  }
  const portLink = event.target.closest('[data-inspect-link]');
  if (portLink) {
    event.preventDefault();
    select('link', portLink.dataset.inspectLink);
    return;
  }
  const linkToggle = event.target.closest('[data-link-toggle]');
  if (linkToggle) {
    linkToggle.disabled = true;
    void change(`/api/links/${encodeURIComponent(linkToggle.dataset.linkToggle)}/state`, 'PATCH', {
      disabled: linkToggle.dataset.disabled === 'true',
    }).catch(() => renderDetails());
    return;
  }
  const pktBtn = event.target.closest('[data-link-packets]');
  if (pktBtn) {
    const lid = pktBtn.dataset.linkPackets;
    linkSnifferLoading.add(lid);
    renderDetails();
    void api(`/api/links/${encodeURIComponent(lid)}/packets`)
      .then((res) => linkPacketsState.set(lid, res))
      .catch((err) => notify(err.message))
      .finally(() => { linkSnifferLoading.delete(lid); renderDetails(); });
    return;
  }
  const impReset = event.target.closest('[data-link-impairment-reset]');
  if (impReset) {
    impReset.disabled = true;
    void change(`/api/links/${encodeURIComponent(impReset.dataset.linkImpairmentReset)}/state`, 'PATCH',
      { delayMs: 0, jitterMs: 0, lossPct: 0 }).catch(() => renderDetails());
    return;
  }
  const cloneBtn = event.target.closest('[data-clone-group]');
  if (cloneBtn) {
    openGroupDialog({ mode: 'clone', gid: cloneBtn.dataset.cloneGroup });
    return;
  }
  const pcapBtn = event.target.closest('[data-link-pcap]');
  if (pcapBtn) {
    pcapBtn.disabled = true;
    void api(`/api/links/${encodeURIComponent(pcapBtn.dataset.linkId)}/pcap`, 'POST', {
      action: pcapBtn.dataset.linkPcap,
    }).then(() => poll()).catch((err) => { notify(err.message); renderDetails(); });
    return;
  }
  const pkgBtn = event.target.closest('[data-install-pkg]');
  if (pkgBtn) {
    const nodeId = Number(pkgBtn.dataset.installPkg);
    const pkg = pkgBtn.parentElement?.querySelector('.node-pkg-select')?.value;
    if (!pkg) return;
    pkgBtn.disabled = true;
    void api(`/api/nodes/${nodeId}/packages`, 'POST', { package: pkg }, 30000)
      .then((res) => notify(res.message || `Пакет ${pkg}.npk установлен, роутер перезагружается`))
      .catch((err) => notify(err.message))
      .finally(() => { pkgBtn.disabled = false; });
    return;
  }
  const button = event.target.closest('[data-action]');
  if (!button || !selected) return;
  if (button.dataset.action === 'unlink') {
    const lnk = lab.links.find((l) => l.id === selected.id);
    if (lnk) {
      undoStack.push({ type: 'relink', a: lnk.a, b: lnk.b });
      if (undoStack.length > 25) undoStack.shift();
    }
    button.disabled = true;
    void change(`/api/links/${selected.id}`, 'DELETE').catch(() => renderDetails());
    return;
  }
  void performDeviceAction(selected.id, button.dataset.action, button);
});

$('#details').addEventListener('change', (event) => {
  const sel = event.target.closest('[data-move-node-group]');
  if (!sel) return;
  const id = Number(sel.dataset.moveNodeGroup);
  const targetGid = sel.value || null;
  sel.disabled = true;
  void change(`/api/nodes/${id}/settings`, 'PATCH', { groupId: targetGid })
    .then(() => {
      if (currentGroupId && !isNodeDirectlyVisible(nodeById(id))) {
        notify('Устройство перенесено; при клике откроется его подкарта');
      }
    })
    .catch(() => renderDetails());
});

$('#details').addEventListener('submit', (event) => {
  const impForm = event.target.closest('[data-link-impairment-form]');
  if (impForm) {
    event.preventDefault();
    const fd = new FormData(impForm);
    void change(`/api/links/${encodeURIComponent(impForm.dataset.linkImpairmentForm)}/state`, 'PATCH', {
      delayMs: Math.round(Number(fd.get('delayMs')) || 0),
      jitterMs: Math.round(Number(fd.get('jitterMs')) || 0),
      lossPct: Number(fd.get('lossPct')) || 0,
    }).then(() => notify('Параметры канала применены')).catch(() => {});
    return;
  }
  const form = event.target.closest('[data-cli-form]');
  if (!form) return;
  event.preventDefault();
  const id = Number(form.dataset.cliForm);
  const cmd = form.querySelector('.cli-input')?.value?.trim();
  if (cmd) void runRouterCli(id, cmd);
});

async function runRouterCli(id, command) {
  cliState.set(id, { cmd: command, output: cliState.get(id)?.output || 'Выполнение…', busy: true, error: false });
  renderDetails();
  try {
    const res = await api(`/api/nodes/${id}/cli`, 'POST', { command }, 22000);
    cliState.set(id, { cmd: command, output: res.output?.trim() || '(пустой вывод)', busy: false, error: false });
  } catch (err) {
    cliState.set(id, { cmd: command, output: `Ошибка: ${err.message}`, busy: false, error: true });
  }
  if (selected?.type === 'node' && selected.id === id) renderDetails();
}

async function performDeviceAction(id, action, trigger) {
  const node = nodeById(id);
  if (!node) return;
  if (action === 'console') {
    void openConsole(id);
    return;
  }
  if (action === 'pc-terminal') {
    openPcTerminal(id);
    return;
  }
  if (action === 'pc-network') {
    openPcNetwork(id);
    return;
  }
  if (['name', 'ports', 'script', 'image', 'model', 'resources'].includes(action)) {
    void openSettings(id, action);
    return;
  }
  if (action === 'capsman') {
    void openCapsmanDialog(id);
    return;
  }
  if (action === 'prod-export') {
    void openProdExport(id, trigger);
    return;
  }
  if (action === 'copy-winbox') {
    await copyText(`${location.hostname}:${node.winbox}`, 'Адрес WinBox скопирован');
    return;
  }
  if (action === 'copy-ssh') {
    await copyText(`ssh admin@${location.hostname} -p ${node.ssh}`, 'Команда SSH скопирована');
    return;
  }
  if (action === 'copy-api') {
    await copyText(`${location.hostname}:${node.api}`, 'Адрес RouterOS API скопирован');
    return;
  }
  if (action === 'delete') {
    openRemoveDevices([node]);
    return;
  }
  if (action === 'credentials') {
    try {
      if (shownCredentials) shownCredentials = null;
      else shownCredentials = { id, ...await api(`/api/nodes/${id}/credentials`, 'POST') };
      renderDetails();
    } catch (error) {
      notify(error.message);
    }
    return;
  }
  if (trigger) trigger.disabled = true;
  try {
    await change(`/api/nodes/${id}/${action}`);
  } catch (error) {
    renderDetails();
  }
}

const removeDeviceDialog = $('#remove-device');
let devicesToRemove = [];

function openRemoveDevices(nodes) {
  const group = nodes.length > 1;
  const names = nodes.map((node) => node.name).join(', ');
  const diskNote = nodes.some((node) => kindOf(node) === 'router') ? ' Файлы дисков CHR останутся в каталоге стенда.' : '';
  devicesToRemove = nodes.map((node) => node.id);
  removeDeviceDialog.querySelector('h2').textContent = group ? 'Удалить выделенные устройства?' : 'Удалить устройство?';
  $('#remove-message').textContent = group
    ? `Со схемы будут удалены устройства ${names} и их кабели.${diskNote}`
    : `${names} и его кабели исчезнут со схемы.${diskNote}`;
  removeDeviceDialog.returnValue = 'cancel';
  removeDeviceDialog.showModal();
}

removeDeviceDialog.addEventListener('close', () => {
  const ids = devicesToRemove;
  devicesToRemove = [];
  if (removeDeviceDialog.returnValue === 'remove') {
    void change('/api/nodes', 'DELETE', { ids }).catch(() => {});
  }
});

for (const action of ['start', 'stop']) {
  $(`#${action}-all`).addEventListener('click', () => { void change(`/api/lab/${action}`).catch(() => {}); });
}

const configurationDialog = $('#configuration-dialog');
const configurationList = $('#configuration-list');
const configurationDestination = $('#move-catalog-entry');
const configurationDate = new Intl.DateTimeFormat('ru', { dateStyle: 'medium', timeStyle: 'short' });
let configurationBusy = false;
let configurationItems = [];
let configurationFolders = [];
let emptyConfigurationFolders = new Set();
let configurationFolder = '';
let configurationSelection = null;
let configurationDetails = null;
let previewScale = 1;
let configurationDrag = null;
let configurationDropTarget = null;
let ignoreCatalogClick = false;
const expandedFolders = new Set(['']);

function renderConfigurationControls() {
  const active = startable().some((node) => !['stopped', 'error'].includes(node.status));
  const blocked = active || configurationBusy;
  $('#configuration-running').hidden = !active;
  $('#download-configuration').setAttribute('aria-disabled', String(blocked));
  $('#choose-configuration').disabled = blocked;
  $('#save-configuration').disabled = blocked;
  $('#new-configuration-folder').disabled = configurationBusy;
  $('#new-folder-form button').disabled = configurationBusy;
  $('#load-catalog-entry').disabled = blocked || !configurationDetails;
  $('#delete-catalog-entry').disabled = configurationBusy || !configurationSelection;
  const folderButton = $('#delete-catalog-folder');
  folderButton.hidden = !configurationFolder || !!configurationSelection;
  folderButton.disabled = configurationBusy || !emptyConfigurationFolders.has(configurationFolder);
  $('#delete-catalog-entry').hidden = !folderButton.hidden;
  $('#load-catalog-entry').hidden = !folderButton.hidden;
  configurationDestination.disabled = configurationBusy || !configurationSelection;
  configurationList.querySelectorAll('button').forEach((button) => { button.disabled = configurationBusy; });
}

function configurationStatus(message, failed = false) {
  const element = $('#configuration-message');
  element.textContent = message;
  element.classList.toggle('form-error', failed);
  element.hidden = !message;
}

const folderParent = (path) => path.split('/').slice(0, -1).join('/');
const folderLabel = (path) => path.split('/').at(-1) || 'Конфигурации';
const folderBreadcrumb = (path) => ['Конфигурации', ...path.split('/').filter(Boolean)].join(' / ');
const catalogEntry = (button) => configurationItems.find((item) =>
  item.id === button.dataset.configuration && item.folder === button.dataset.parent);

function expandConfigurationPath(path) {
  for (let folder = path; folder; folder = folderParent(folder)) expandedFolders.add(folder);
}

function configurationPath(entry, action = '') {
  const folder = entry.folder ? `?folder=${encodeURIComponent(entry.folder)}` : '';
  return `/api/configurations/${entry.id}${action}${folder}`;
}

function renderConfigurationTree() {
  const folderChildren = new Map();
  for (const path of configurationFolders) {
    const parent = folderParent(path);
    if (!folderChildren.has(parent)) folderChildren.set(parent, []);
    folderChildren.get(parent).push(path);
  }
  const archiveChildren = new Map();
  for (const entry of configurationItems) {
    const folder = entry.folder || '';
    if (!archiveChildren.has(folder)) archiveChildren.set(folder, []);
    archiveChildren.get(folder).push(entry);
  }
  function treeRow(label, symbol, selected) {
    const row = document.createElement('li');
    const controls = document.createElement('div');
    controls.className = 'catalog-row';
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'catalog-entry';
    button.setAttribute('aria-current', selected ? 'true' : 'false');
    button.innerHTML = icon(symbol);
    const text = document.createElement('span');
    text.textContent = label;
    button.append(text);
    controls.append(button);
    row.append(controls);
    return { row, button, controls };
  }
  function addRenameButton(controls, label) {
    const rename = document.createElement('button');
    rename.type = 'button';
    rename.className = 'catalog-rename-button';
    rename.setAttribute('aria-label', `Переименовать ${label}`);
    rename.title = 'Переименовать (F2)';
    rename.innerHTML = icon('edit');
    controls.append(rename);
  }
  function folderRow(path) {
    const open = expandedFolders.has(path);
    const label = folderLabel(path);
    const { row, button, controls } = treeRow(label, 'folder', configurationFolder === path && !configurationSelection);
    button.dataset.folder = path;
    if (path) addRenameButton(controls, label);
    const folders = folderChildren.get(path) || [];
    const archives = archiveChildren.get(path) || [];
    if (folders.length || archives.length) button.setAttribute('aria-expanded', String(open));
    if (open && (folders.length || archives.length)) {
      const branches = document.createElement('ul');
      branches.append(...folders.map(folderRow));
      for (const entry of archives) {
        const selected = configurationSelection?.id === entry.id && configurationFolder === path;
        const archive = treeRow(entry.name, 'archive', selected);
        archive.button.dataset.configuration = entry.id;
        archive.button.dataset.parent = path;
        addRenameButton(archive.controls, entry.name);
        branches.append(archive.row);
      }
      row.append(branches);
    }
    return row;
  }
  configurationList.replaceChildren(folderRow(''));
}

function renderConfigurationPreview() {
  const entry = configurationSelection;
  const details = configurationDetails;
  $('#configuration-location').textContent = folderBreadcrumb(configurationFolder);
  $('#selected-configuration-name').textContent = entry?.name ||
    (configurationFolder ? folderLabel(configurationFolder) : 'Выберите конфигурацию');
  const info = $('#selected-configuration-info');
  info.hidden = !entry && !configurationFolder;
  info.textContent = entry ? configurationDate.format(new Date(entry.created)) :
    (emptyConfigurationFolders.has(configurationFolder) ? 'Папка пуста.' : 'Удалить можно только пустую папку.');
  if (details) info.textContent += ` · Устройств: ${details.nodes.length} · Соединений: ${details.links.length}`;
  const devices = $('#configuration-devices');
  devices.hidden = !details?.nodes.length;
  const description = $('#configuration-device-list');
  description.replaceChildren();
  const preview = $('#configuration-preview');
  preview.replaceChildren();
  previewScale = 1;
  $('#configuration-zoom').hidden = !details?.nodes.length;
  if (!details?.nodes.length) {
    const empty = document.createElement('p');
    empty.textContent = details ? 'В этой конфигурации нет устройств.' :
      entry ? 'Предпросмотр схемы недоступен.' : 'Здесь появится схема сохранённого стенда.';
    preview.append(empty);
    return;
  }
  const byId = new Map(details.nodes.map((node) => [node.id, node]));
  const ns = 'http://www.w3.org/2000/svg';
  function element(tag, attributes) {
    const item = document.createElementNS(ns, tag);
    for (const [key, value] of Object.entries(attributes)) item.setAttribute(key, value);
    return item;
  }
  const minX = Math.min(...details.nodes.map((node) => node.x)) - 28;
  const minY = Math.min(...details.nodes.map((node) => node.y)) - 28;
  const maxX = Math.max(...details.nodes.map((node) => node.x + 132)) + 28;
  const maxY = Math.max(...details.nodes.map((node) => node.y + 52)) + 28;
  const diagram = element('svg', { viewBox: `${minX} ${minY} ${maxX - minX} ${maxY - minY}`, role: 'img', 'aria-label': 'Схема топологии сохранённого стенда' });
  function endpoint(from, to) {
    const node = byId.get(from[0]);
    const peer = byId.get(to[0]);
    const direction = peer.x >= node.x ? 1 : -1;
    const y = node.y + 15 + node.ports.indexOf(from[1]) * 25 / node.ports.length;
    return { x: node.x + (direction > 0 ? 132 : 0), y, direction };
  }
  for (const link of details.links) {
    diagram.append(element('path', { d: curve(endpoint(link.a, link.b), endpoint(link.b, link.a)), class: 'preview-link' }));
  }
  for (const node of details.nodes) {
    const kind = kindOf(node);
    const category = subtitleOf(node);
    const item = document.createElement('li');
    const name = document.createElement('strong');
    const parts = document.createElement('span');
    parts.className = 'device-comment';
    name.textContent = node.name;
    parts.textContent = `${category} · Ethernet-портов: ${node.ports.length}`;
    item.append(name, parts);
    description.append(item);

    const group = element('g', { transform: `translate(${node.x} ${node.y})`, class: `preview-node ${kind}` });
    const symbol = element('use', { href: `#i-${kind}`, x: 9, y: 13, width: 23, height: 23 });
    const title = element('text', { x: 40, y: 22 });
    const subtitle = element('text', { x: 40, y: 40, class: 'preview-node-type' });
    title.textContent = node.name.length > 12 ? node.name.slice(0, 11) + '…' : node.name;
    const firstLine = commentOf(node).split('\n', 1)[0];
    const type = firstLine || (kind === 'router' ? 'CHR' : kinds[kind].label);
    subtitle.textContent = type.length > 16 ? type.slice(0, 15) + '…' : type;
    const tooltip = element('title', {});
    tooltip.textContent = `${node.name} · ${category}`;
    group.append(tooltip, element('rect', { width: 132, height: 52, rx: 8 }), symbol, title, subtitle);
    diagram.append(group);
  }
  preview.append(diagram);
  setPreviewScale(1);
}

function setPreviewScale(scale) {
  const preview = $('#configuration-preview');
  const diagram = preview.querySelector('svg');
  if (!diagram) return;
  const ratio = scale / previewScale;
  const left = (preview.scrollLeft + preview.clientWidth / 2) * ratio - preview.clientWidth / 2;
  const top = (preview.scrollTop + preview.clientHeight / 2) * ratio - preview.clientHeight / 2;
  previewScale = scale;
  diagram.style.width = `${scale * 100}%`;
  diagram.style.height = `${scale * 100}%`;
  preview.scrollTo(scale === 1 ? 0 : left, scale === 1 ? 0 : top);
  $('#preview-zoom-out').disabled = scale === 1;
  $('#preview-zoom-fit').disabled = scale === 1;
  $('#preview-zoom-in').disabled = scale === 3;
}

$('#preview-zoom-out').addEventListener('click', () => setPreviewScale(Math.max(1, previewScale - .5)));
$('#preview-zoom-fit').addEventListener('click', () => setPreviewScale(1));
$('#preview-zoom-in').addEventListener('click', () => setPreviewScale(Math.min(3, previewScale + .5)));

function renderConfiguration() {
  renderConfigurationTree();
  renderConfigurationPreview();
  const destinations = configurationSelection ? ['', ...configurationFolders].filter((path) => path !== configurationFolder) : [];
  configurationDestination.replaceChildren(new Option('Переместить в…', ''),
    ...destinations.map((path) => new Option(folderBreadcrumb(path), '/' + path)));
  configurationDestination.hidden = !destinations.length;
  renderConfigurationControls();
}

async function selectConfiguration(entry) {
  configurationSelection = entry;
  configurationDetails = null;
  if (entry) {
    configurationFolder = entry.folder || '';
    expandConfigurationPath(configurationFolder);
    try {
      configurationDetails = await api(configurationPath(entry));
    } finally {
      renderConfiguration();
    }
  } else {
    renderConfiguration();
  }
}

async function refreshConfigurations(selection = configurationSelection) {
  const { configurations, folders, emptyFolders } = await api('/api/configurations');
  configurationItems = configurations;
  configurationFolders = folders;
  emptyConfigurationFolders = new Set(emptyFolders);
  while (configurationFolder && !folders.includes(configurationFolder)) configurationFolder = folderParent(configurationFolder);
  const entry = selection && configurations.find((item) => item.id === selection.id && item.folder === selection.folder);
  await selectConfiguration(entry || null);
}

async function configurationOperation(message, operation) {
  if (configurationBusy) return;
  configurationBusy = true;
  writes += 1;
  version += 1;
  configurationStatus(message);
  renderConfigurationControls();
  try {
    configurationStatus(await operation());
  } catch (error) {
    configurationStatus(error.message, true);
  } finally {
    configurationBusy = false;
    writes -= 1;
    renderConfigurationControls();
  }
}

function restoreSnapshot(snapshot) {
  armed = null;
  selected = null;
  nodeSelection.clear();
  shownCredentials = null;
  apply(snapshot);
  render();
  return 'Стенд загружен.';
}

$('#configurations').addEventListener('click', () => {
  configurationDialog.showModal();
  void configurationOperation('Загружаем список…', async () => {
    await refreshConfigurations();
    return '';
  });
});

$('#new-configuration-folder').addEventListener('click', () => {
  const form = $('#new-folder-form');
  form.hidden = !form.hidden;
  if (!form.hidden) $('#new-folder-name').focus();
});

$('#new-folder-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const input = $('#new-folder-name');
  void configurationOperation('Создаём папку…', async () => {
    const { folder } = await api('/api/configurations/folders', 'POST', { name: input.value, parent: configurationFolder });
    expandedFolders.add(configurationFolder);
    configurationFolder = folder;
    expandedFolders.add(folder);
    input.value = '';
    event.target.hidden = true;
    await refreshConfigurations(null);
    $('#new-configuration-folder').focus();
    return 'Папка создана.';
  });
});

$('#download-configuration').addEventListener('click', (event) => {
  if (event.currentTarget.getAttribute('aria-disabled') === 'true') event.preventDefault();
});
$('#choose-configuration').addEventListener('click', () => $('#configuration-file').click());
$('#configuration-file').addEventListener('change', (event) => {
  const file = event.target.files[0];
  event.target.value = '';
  if (!file || !window.confirm(`Загрузить «${file.name}» и заменить текущий стенд?`)) return;
  void configurationOperation('Проверяем архив и загружаем стенд…', async () => {
    const response = await fetch('/api/lab/archive', {
      method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: file,
    });
    const snapshot = await response.json();
    if (!response.ok) throw new Error(snapshot.error || `HTTP ${response.status}`);
    return restoreSnapshot(snapshot);
  });
});

$('#save-configuration-form').addEventListener('submit', (event) => {
  event.preventDefault();
  if ($('#save-configuration').disabled) return;
  const name = $('#configuration-name');
  void configurationOperation('Сохраняем конфигурацию…', async () => {
    const entry = await api('/api/configurations', 'POST', { name: name.value, folder: configurationFolder }, 0);
    name.value = '';
    await refreshConfigurations(entry);
    return 'Конфигурация сохранена в каталоге.';
  });
});

configurationList.addEventListener('click', (event) => {
  if (ignoreCatalogClick) return;
  const rename = event.target.closest('.catalog-rename-button');
  if (rename) {
    beginCatalogRename(rename.parentElement.querySelector('.catalog-entry'));
    return;
  }
  const button = event.target.closest('.catalog-entry');
  if (!button) return;
  if ('folder' in button.dataset) {
    const path = button.dataset.folder;
    if (path && path === configurationFolder && !configurationSelection && expandedFolders.has(path)) {
      expandedFolders.delete(path);
    } else {
      expandedFolders.add(path);
    }
    configurationFolder = path;
    configurationStatus('');
    void selectConfiguration(null);
    configurationList.querySelector(`[data-folder="${CSS.escape(path)}"]`)?.focus();
  } else {
    const entry = catalogEntry(button);
    if (!entry) return;
    void configurationOperation('Читаем схему конфигурации…', async () => {
      await selectConfiguration(entry);
      return '';
    }).then(() => configurationList.querySelector('[data-configuration][aria-current=true]')?.focus());
  }
});

configurationList.addEventListener('keydown', (event) => {
  const row = event.target.closest('.catalog-row');
  if (event.key !== 'F2' || !row) return;
  event.preventDefault();
  beginCatalogRename(row.querySelector('.catalog-entry'));
});

function beginCatalogRename(button) {
  if (configurationBusy || !button) return;
  const folder = button.dataset.folder;
  const entry = catalogEntry(button);
  if (!folder && !entry) return;
  const existing = configurationList.querySelector('.catalog-rename input');
  if (existing) {
    existing.focus();
    return;
  }
  const form = document.createElement('form');
  form.className = 'catalog-rename';
  form.innerHTML = `<input type="text" required autocomplete="off">
    <button type="submit" class="catalog-rename-button" aria-label="Сохранить имя" title="Сохранить имя">${icon('check')}</button>
    <button type="button" class="catalog-rename-button" aria-label="Отменить переименование" title="Отмена">${icon('close')}</button>`;
  const input = form.querySelector('input');
  input.maxLength = folder ? 60 : 80;
  input.setAttribute('aria-label', folder ? 'Новое название папки' : 'Новое название конфигурации');
  input.value = folder ? folderLabel(folder) : entry.name;
  const row = button.parentElement;
  const targetAttribute = folder ? 'data-folder' : 'data-configuration';
  function focusRow(value) {
    const target = configurationList.querySelector(`[${targetAttribute}="${CSS.escape(value)}"]`);
    target?.focus({ preventScroll: true });
  }
  function cancel() {
    renderConfigurationTree();
    focusRow(folder || entry.id);
  }
  form.querySelector('[type=button]').addEventListener('click', cancel);
  form.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && !configurationBusy) {
      event.preventDefault();
      event.stopPropagation();
      cancel();
    }
  });
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    if (configurationBusy) return;
    const name = input.value;
    let updated = null;
    void configurationOperation('Переименовываем…', async () => {
      if (folder) {
        const renamed = await api('/api/configurations/folders', 'PATCH', { folder, name });
        for (const expanded of [...expandedFolders]) {
          if (expanded === folder || expanded.startsWith(folder + '/')) {
            expandedFolders.delete(expanded);
            expandedFolders.add(renamed.folder + expanded.slice(folder.length));
          }
        }
        configurationFolder = renamed.folder;
        await refreshConfigurations(null);
        updated = renamed.folder;
      } else {
        const renamed = await api(configurationPath(entry), 'PATCH', { name });
        await refreshConfigurations(renamed);
        updated = renamed.id;
      }
      return 'Название изменено.';
    }).then(() => updated ? focusRow(updated) : input.focus());
  });
  row.replaceChildren(form);
  input.select();
}

function markConfigurationDrop(target) {
  if (configurationDropTarget === target) return;
  configurationDropTarget?.classList.remove('drop-folder');
  configurationDropTarget = target;
  target?.classList.add('drop-folder');
}

function clearConfigurationDrag() {
  configurationDrag?.button.classList.remove('dragging-archive');
  configurationList.classList.remove('moving-archive');
  configurationDrag = null;
  markConfigurationDrop(null);
}

function moveCatalogEntry(entry, folder) {
  if (!entry || entry.folder === folder) return;
  void configurationOperation('Перемещаем конфигурацию…', async () => {
    const moved = await api(configurationPath(entry), 'PATCH', { folder });
    await refreshConfigurations(moved);
    return 'Конфигурация перемещена.';
  }).then(() => configurationList.querySelector('[data-configuration][aria-current=true]')?.focus());
}

configurationList.addEventListener('pointerdown', (event) => {
  if (event.button !== 0 || event.pointerType === 'touch' || configurationBusy) return;
  const button = event.target.closest('[data-configuration]');
  const entry = button && catalogEntry(button);
  if (!entry) return;
  configurationDrag = { entry, button, pointerId: event.pointerId, x: event.clientX, y: event.clientY, moved: false };
});

function configurationFolderAt(x, y, entry) {
  const target = document.elementFromPoint(x, y)?.closest('.catalog-row')?.querySelector('[data-folder]');
  return target && configurationList.contains(target) && target.dataset.folder !== entry.folder ? target : null;
}

document.addEventListener('pointermove', (event) => {
  const drag = configurationDrag;
  if (!drag || drag.pointerId !== event.pointerId) return;
  if (!drag.moved) {
    if (Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 6) return;
    drag.moved = true;
    drag.button.setPointerCapture(event.pointerId);
    drag.button.classList.add('dragging-archive');
    configurationList.classList.add('moving-archive');
  }
  event.preventDefault();
  const bounds = configurationList.getBoundingClientRect();
  if (event.clientX >= bounds.left && event.clientX <= bounds.right) {
    if (event.clientY >= bounds.top && event.clientY < bounds.top + 24) configurationList.scrollTop -= 12;
    if (event.clientY <= bounds.bottom && event.clientY > bounds.bottom - 24) configurationList.scrollTop += 12;
  }
  markConfigurationDrop(configurationFolderAt(event.clientX, event.clientY, drag.entry));
});

document.addEventListener('pointerup', (event) => {
  const drag = configurationDrag;
  if (!drag || drag.pointerId !== event.pointerId) return;
  const target = drag.moved && configurationFolderAt(event.clientX, event.clientY, drag.entry);
  clearConfigurationDrag();
  if (!drag.moved) return;
  event.preventDefault();
  ignoreCatalogClick = true;
  requestAnimationFrame(() => { ignoreCatalogClick = false; });
  if (target) moveCatalogEntry(drag.entry, target.dataset.folder);
});

document.addEventListener('pointercancel', (event) => {
  if (configurationDrag?.pointerId === event.pointerId) clearConfigurationDrag();
});
configurationDialog.addEventListener('close', clearConfigurationDrag);

configurationDestination.addEventListener('change', () => {
  const destination = configurationDestination.value;
  configurationDestination.value = '';
  if (destination) moveCatalogEntry(configurationSelection, destination.slice(1));
});

$('#delete-catalog-folder').addEventListener('click', () => {
  const folder = configurationFolder;
  if (!folder || configurationSelection || !emptyConfigurationFolders.has(folder)) return;
  void configurationOperation('Удаляем папку…', async () => {
    await api('/api/configurations/folders', 'DELETE', { folder });
    expandedFolders.delete(folder);
    configurationFolder = folderParent(folder);
    await refreshConfigurations(null);
    return 'Папка удалена.';
  }).then(() => configurationList.querySelector('[data-folder][aria-current=true]')?.focus());
});

$('#load-catalog-entry').addEventListener('click', () => {
  const entry = configurationSelection;
  if (!entry || !window.confirm(`Загрузить «${entry.name}» и заменить текущий стенд?`)) return;
  void configurationOperation('Проверяем архив и загружаем стенд…', async () =>
    restoreSnapshot(await api(configurationPath(entry, '/load'), 'POST', {}, 0)));
});

$('#delete-catalog-entry').addEventListener('click', () => {
  const entry = configurationSelection;
  if (!entry || !window.confirm(`Удалить «${entry.name}» из каталога?`)) return;
  void configurationOperation('Удаляем конфигурацию…', async () => {
    await api(configurationPath(entry), 'DELETE');
    await refreshConfigurations(null);
    return 'Конфигурация удалена.';
  });
});

function populateImageSelect(select, selectedId, vendorOnly = false) {
  const pool = imageState.images.filter((item) => vendorOnly ? item.vendor === 'qemu' : item.vendor !== 'qemu');
  const options = pool.map((item) => {
    const label = `${item.version} (${item.id})${item.isDefault ? ' · по умолчанию' : ''}`;
    return new Option(label, item.id, false, item.id === selectedId);
  });
  if (!options.length) {
    options.push(new Option(
      vendorOnly ? 'Нет образов ОС — скачайте или загрузите в «Прошивках»' : 'Скачать Stable автоматически при запуске',
      '',
      true,
      true
    ));
  }
  select.replaceChildren(...options);
  if (selectedId && pool.some((item) => item.id === selectedId)) {
    select.value = selectedId;
  } else if (!vendorOnly && imageState.default) {
    select.value = imageState.default;
  }
}

function modelById(modelId) {
  return modelCatalog.find((item) => item.id === modelId)
    || vendorModelCatalog.find((item) => item.id === modelId)
    || designModelCatalog.find((item) => item.id === modelId);
}

function parseNewChoice(value) {
  if (value?.startsWith('device:')) return { kind: 'device', model: value.slice(7) };
  if (value?.startsWith('qemu:')) return { kind: 'qemu', model: value.slice(5) };
  if (value?.startsWith('model:')) return { kind: 'router', model: value.slice(6) };
  return { kind: value || 'router', model: value === 'router' ? 'CHR' : null };
}

function populateKindSelect(selectedValue = 'model:CHR') {
  const select = $('#new-kind');
  const models = modelCatalog.length ? modelCatalog : [{ id: 'CHR', label: 'MikroTik CHR', category: 'CHR / x86', ports: 3, prefix: 'CHR', note: kinds.router.note }];
  const byCategory = new Map();
  for (const m of models) {
    const cat = m.category || 'Модели MikroTik (CHR)';
    if (!byCategory.has(cat)) byCategory.set(cat, []);
    byCategory.get(cat).push({ label: m.label, value: `model:${m.id}` });
  }
  if (vendorModelCatalog.length) {
    byCategory.set('Сторонние ОС (QEMU / KVM)', vendorModelCatalog.map((vm) => ({ label: vm.label, value: `qemu:${vm.id}` })));
  }
  for (const dm of designModelCatalog) {
    const cat = dm.category || 'Проектное оборудование';
    if (!byCategory.has(cat)) byCategory.set(cat, []);
    byCategory.get(cat).push({ label: dm.label, value: `device:${dm.id}` });
  }
  const groups = [];
  for (const [cat, items] of byCategory.entries()) {
    const grp = document.createElement('optgroup');
    grp.label = cat;
    for (const item of items) grp.append(new Option(item.label, item.value));
    groups.push(grp);
  }
  const infraGroup = document.createElement('optgroup');
  infraGroup.label = 'Сеть и тесты';
  for (const kind of ['switch', 'nat', 'pc']) {
    infraGroup.append(new Option(kinds[kind].label, kind));
  }
  groups.push(infraGroup);
  select.replaceChildren(...groups);
  select.value = selectedValue;
  if (!select.value) select.value = `model:${models[0].id}`;
}

function bindPaletteItem(palette) {
  const kind = palette.dataset.kind;
  const model = palette.dataset.model || (kind === 'router' ? 'CHR' : null);
  palette.addEventListener('click', () => {
    equipmentPicker.open = false;
    addInView(kind, model);
  });
  palette.addEventListener('dragstart', (event) => {
    paletteDrag = { kind, model };
    event.dataTransfer.setData('text/plain', model || kinds[kind].label);
    event.dataTransfer.effectAllowed = 'copy';
  });
  palette.addEventListener('dragend', () => {
    paletteDrag = null;
    viewport.classList.remove('drop-target');
  });
}

function renderModelPalette() {
  const host = $('#model-palette-items');
  if (!host || !modelCatalog.length) return;
  const v = paletteVendor || 'all';
  const showMt = v === 'all' || v === 'mikrotik';
  const showQemu = v === 'all' || v === 'qemu';
  const mtList = showMt ? (v === 'all' ? modelCatalog.slice(0, 6) : modelCatalog) : [];
  const mtHtml = mtList.map((m) => {
    const sym = m.wifiRadios?.length ? 'wifi' : ((m.category || '').includes('CRS') ? 'switch' : 'router');
    const cls = m.wifiRadios?.length ? 'wifi' : '';
    return `
    <button type="button" class="palette" data-kind="router" data-model="${escapeText(m.id)}" draggable="true" aria-label="Добавить ${escapeText(m.id)}">
      <span class="palette-icon ${cls}"><svg><use href="#i-${sym}"></use></svg></span>
      <span>${escapeText(m.id === 'CHR' ? 'MikroTik CHR' : `${m.id} (${m.ports}п)`)}</span>
      <svg class="grip"><use href="#i-grip"></use></svg>
    </button>`;
  }).join('');
  const vHtml = showQemu ? vendorModelCatalog.map((vm) => `
    <button type="button" class="palette" data-kind="qemu" data-model="${escapeText(vm.id)}" draggable="true" aria-label="Добавить ${escapeText(vm.label)}">
      <span class="palette-icon qemu"><svg><use href="#i-router"></use></svg></span>
      <span>${escapeText(vm.label)}</span>
      <svg class="grip"><use href="#i-grip"></use></svg>
    </button>`).join('') : '';
  const dmFiltered = designModelCatalog.filter((dm) => v === 'all' ? ['eltex-mes2324p', 'unifi-usw-pro-24-poe', 'tplink-sg3428xmp', 'infra-patch-24', 'infra-server-1u'].includes(dm.id) : dm.vendor === v);
  const dmHtml = dmFiltered.map((dm) => {
    const role = dm.hardware?.role || 'switch';
    const sym = role === 'ap' ? 'wifi' : (role === 'router' ? 'router' : (role === 'server' ? 'pc' : 'switch'));
    return `
    <button type="button" class="palette" data-kind="device" data-model="${escapeText(dm.id)}" draggable="true" aria-label="Добавить ${escapeText(dm.label)}">
      <span class="palette-icon device"><svg><use href="#i-${sym}"></use></svg></span>
      <span>${escapeText(dm.label)}</span>
      <svg class="grip"><use href="#i-grip"></use></svg>
    </button>`;
  }).join('');
  host.innerHTML = mtHtml + vHtml + dmHtml;
  for (const palette of host.querySelectorAll('.palette[data-kind]')) bindPaletteItem(palette);
}

async function refreshModels() {
  try {
    const res = await api('/api/models');
    modelCatalog = res.models || [];
    vendorModelCatalog = res.vendorModels || [];
    designModelCatalog = res.designModels || [];
    renderModelPalette();
  } catch {
    // keep cached
  }
}

function setNewKind(choiceValue) {
  const { kind, model } = parseNewChoice(choiceValue);
  const type = kinds[kind];
  const profile = ['router', 'qemu', 'device'].includes(kind)
    ? modelById(model || (kind === 'qemu' ? 'generic-qcow2' : 'CHR'))
    : null;
  const prefix = profile?.prefix || type.prefix;
  let next = 1;
  while (lab.nodes.some((node) => node.name.toLowerCase() === `${prefix}${next}`.toLowerCase())) next += 1;
  $('#new-name').value = `${prefix}${next}`;
  const defaultPorts = profile ? profile.ports : type.ports;
  const fixedModel = !!(profile && (kind === 'device' || (kind === 'router' && profile.id !== 'CHR')));
  $('#new-ports').value = defaultPorts;
  $('#new-ports').readOnly = fixedModel;
  $('#new-ports-field').hidden = kind === 'nat';
  $('#new-ports').disabled = $('#new-ports-field').hidden;
  const hasImage = kind === 'router' || kind === 'qemu';
  $('#new-image-field').hidden = !hasImage;
  $('#new-image').disabled = !hasImage;
  $('#new-config-field').hidden = kind !== 'router';
  $('#new-config').disabled = kind !== 'router';
  if (kind === 'router') {
    populateImageSelect($('#new-image'), imageState.default);
    populateConfigSelect($('#new-config'));
  } else if (kind === 'qemu') {
    const opts = [new Option(profile?.recommendedFeed ? `Авто (${profile.recommendedFeed})` : 'Выберите образ…', '', true, true)];
    for (const img of (imageState.images || [])) {
      opts.push(new Option(`${img.id} (${img.format || 'img'})`, img.id));
    }
    $('#new-image').replaceChildren(...opts);
  }
  const specsBox = $('#new-device-specs');
  if (specsBox) {
    const specs = profile?.specs;
    const hw = profile?.hardware;
    if (specs) {
      specsBox.hidden = false;
      const poeTxt = hw?.poeBudgetWatts ? `PoE ${hw.poeBudgetWatts} Вт` : (hw?.poeDrawWatts ? `PoE-in ${hw.poeDrawWatts} Вт` : '');
      const uTxt = hw?.rackUnits ? `${hw.rackUnits}U` : '';
      const extra = kind === 'device'
        ? [uTxt, poeTxt, hw?.powerWatts ? `${hw.powerWatts} Вт` : ''].filter(Boolean).join(' · ')
        : `${profile.defaultRam || 256} МиБ / ${profile.defaultCpus || 1} vCPU`;
      specsBox.innerHTML = `<span><strong>Порты:</strong> ${escapeText(specs.realPorts)}</span><span><strong>Платформа:</strong> ${escapeText(specs.switchChip)}</span>${extra ? `<span><strong>ТТХ:</strong> ${escapeText(extra)}</span>` : ''}${profile.wifiRadios?.length ? `<span><strong>Wi-Fi:</strong> ${escapeText(profile.wifiRadios.join(', '))}</span>` : ''}`;
    } else {
      specsBox.hidden = true;
      specsBox.innerHTML = '';
    }
  }
  $('#new-device-note').textContent = profile?.note || type.note;
}

function populateConfigSelect(select) {
  const options = [new Option('Чистый RouterOS (без шаблона)', '', true, true)];
  for (const cfg of configTemplates) {
    options.push(new Option(`${cfg.name} (${Math.round(cfg.size / 1024)} КиБ)`, cfg.name));
  }
  select.replaceChildren(...options);
}

async function openAdd(position, kind, model = null) {
  if (!hasLoaded || $('#new-device').open) return;
  nodePlacement = position;
  if (!modelCatalog.length) await refreshModels();
  const choice = kind === 'router'
    ? `model:${model || 'CHR'}`
    : (kind === 'qemu' ? `qemu:${model || 'generic-qcow2'}` : (kind === 'device' ? `device:${model}` : kind));
  populateKindSelect(choice);
  setNewKind($('#new-kind').value);
  $('#new-comment').value = '';
  $('#form-error').hidden = true;
  $('#new-device').showModal();
  $('#new-name').select();
  try {
    const [imgs, cfgs] = await Promise.all([api('/api/images'), api('/api/configs')]);
    imageState = imgs;
    configTemplates = cfgs.configs || [];
    if ($('#new-device').open && parseNewChoice($('#new-kind').value).kind === 'router') {
      populateImageSelect($('#new-image'), imageState.default);
      populateConfigSelect($('#new-config'));
    }
  } catch {
    // Keep last known lists
  }
}

function addInView(kind, model = null) {
  const rect = viewport.getBoundingClientRect();
  const point = canvasPoint(rect.left + rect.width * .53, rect.top + rect.height * .44);
  const visibleNodes = viewItems().directNodes;
  while (visibleNodes.some((node) => {
    const pos = displayPosition(node);
    return Math.abs(pos.x - point.x) < 138 && Math.abs(pos.y - point.y) < 100;
  })) {
    point.y += 52;
  }
  openAdd({ x: Math.max(0, point.x - submapShift.x), y: Math.max(0, point.y - submapShift.y) }, kind, model);
}

let groupDialogState = null;

function openGroupDialog(opts = { mode: 'create', nodeIds: [] }) {
  const dialog = $('#group-dialog');
  if (!dialog) return;
  groupDialogState = opts;
  $('#group-dialog-error').hidden = true;
  const isCreate = opts.mode === 'create';
  const hasIds = isCreate && (opts.nodeIds || []).length > 0;
  $('#group-target-wrap').hidden = !(hasIds && (lab.groups || []).length);
  $('#group-target-mode').value = 'new';
  $('#group-existing-wrap').hidden = true;
  $('#group-create-fields').hidden = false;
  $('#group-clone-replace-wrap').hidden = opts.mode !== 'clone';
  $('#group-existing-select').innerHTML = (lab.groups || []).map((g) =>
    `<option value="${escapeText(g.id)}">${escapeText(groupChain(g.id).map((x) => x.name).join(' / '))}</option>`).join('');
  if (opts.mode === 'clone') {
    const src = groupById(opts.gid);
    if (!src) return;
    $('#group-dialog-title').textContent = `Клонировать «${src.name}»`;
    $('#group-name-input').value = '';
    $('#group-name-input').placeholder = 'Авто (следующий номер)';
    $('#group-comment-input').value = '';
    $('#group-clone-from').value = '';
    $('#group-clone-to').value = '';
    $('#group-dialog-note').textContent = 'Будут скопированы устройства и внутренние кабели (без внешних аплинков — подключите их вручную). Пустые поля — автонумерация (Шкаф 1 → Шкаф 2, R1A → R2A).';
    dialog.showModal();
    $('#group-name-input').focus();
    return;
  }
  $('#group-name-input').placeholder = '';
  if (opts.mode === 'edit') {
    const grp = groupById(opts.gid);
    if (!grp) return;
    $('#group-dialog-title').textContent = 'Изменить подкарту';
    $('#group-name-input').value = grp.name;
    $('#group-comment-input').value = grp.comment || '';
    $('#group-dialog-note').textContent = `Устройств в ветке: ${nodesInGroupTree(grp.id).length}`;
  } else {
    const ids = opts.nodeIds || [];
    const cur = currentGroupId ? groupById(currentGroupId) : null;
    $('#group-dialog-title').textContent = 'Создать подкарту';
    $('#group-name-input').value = '';
    $('#group-comment-input').value = '';
    $('#group-dialog-note').textContent = ids.length
      ? `В подкарту будут объединены выбранные устройства (${ids.length}).`
      : (cur
        ? `Создаст вложенную подкарту внутри «${cur.name}».`
        : 'Создаст пустую подкарту на схеме. Перенесите в неё устройства через выделение или инспектор.');
  }
  dialog.showModal();
  $('#group-name-input').focus();
}

$('#add-group')?.addEventListener('click', () => {
  openGroupDialog({ mode: 'create', nodeIds: nodeSelection.size >= 2 ? [...nodeSelection] : [] });
});

$('#cancel-group')?.addEventListener('click', () => $('#group-dialog')?.close());

$('#group-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!groupDialogState) return;
  const name = $('#group-name-input').value.trim();
  const comment = $('#group-comment-input').value.trim();
  const errEl = $('#group-dialog-error');
  const saveBtn = $('#save-group');
  errEl.hidden = true;
  saveBtn.disabled = true;
  try {
    if (groupDialogState.mode === 'clone') {
      const res = await change(`/api/groups/${encodeURIComponent(groupDialogState.gid)}/clone`, 'POST', {
        name, replaceFrom: $('#group-clone-from').value, replaceTo: $('#group-clone-to').value,
      }, false);
      $('#group-dialog').close();
      if (res?.group?.id) select('group', res.group.id);
      notify('Подкарта клонирована');
      return;
    }
    if (groupDialogState.mode === 'create' && $('#group-target-mode').value === 'existing') {
      const gid = $('#group-existing-select').value;
      await change(`/api/groups/${encodeURIComponent(gid)}`, 'PATCH', { addNodes: groupDialogState.nodeIds || [] }, false);
      $('#group-dialog').close();
      nodeSelection.clear();
      select('group', gid);
      return;
    }
    if (!name) throw new Error('Укажите название подкарты');
    if (groupDialogState.mode === 'edit') {
      await change(`/api/groups/${encodeURIComponent(groupDialogState.gid)}`, 'PATCH', { name, comment }, false);
      $('#group-dialog').close();
    } else {
      const ids = groupDialogState.nodeIds || [];
      let x = 220, y = 180;
      if (ids.length) {
        const nodes = ids.map(nodeById).filter(Boolean);
        if (nodes.length) {
          x = coordinate(nodes.reduce((s, n) => s + n.x, 0) / nodes.length);
          y = coordinate(nodes.reduce((s, n) => s + n.y, 0) / nodes.length);
        }
      } else {
        const rect = viewport.getBoundingClientRect();
        const pt = canvasPoint(rect.left + rect.width * .48, rect.top + rect.height * .42);
        x = coordinate(pt.x - submapShift.x);
        y = coordinate(pt.y - submapShift.y);
      }
      const payload = { name, comment, x, y, nodeIds: ids };
      if (currentGroupId) payload.parentGroupId = currentGroupId;
      const res = await change('/api/groups', 'POST', payload, false);
      $('#group-dialog').close();
      nodeSelection.clear();
      if (res?.group?.id) select('group', res.group.id);
    }
  } catch (error) {
    errEl.textContent = error.message;
    errEl.hidden = false;
  } finally {
    saveBtn.disabled = false;
  }
});

$('#add-node').addEventListener('click', () => addInView('router', 'CHR'));
$('#new-kind').addEventListener('change', (event) => setNewKind(event.target.value));
for (const palette of document.querySelectorAll('.palette[data-kind]')) {
  bindPaletteItem(palette);
}
viewport.addEventListener('dragover', (event) => {
  if (!paletteDrag) return;
  event.preventDefault();
  event.dataTransfer.dropEffect = 'copy';
  viewport.classList.add('drop-target');
});
viewport.addEventListener('dragleave', (event) => {
  if (!viewport.contains(event.relatedTarget)) viewport.classList.remove('drop-target');
});
viewport.addEventListener('drop', (event) => {
  if (!paletteDrag) return;
  event.preventDefault();
  viewport.classList.remove('drop-target');
  equipmentPicker.open = false;
  const dropPt = canvasPoint(event.clientX, event.clientY);
  openAdd({ x: Math.max(0, dropPt.x - submapShift.x), y: Math.max(0, dropPt.y - submapShift.y) }, paletteDrag.kind, paletteDrag.model);
});

$('#cancel-add').addEventListener('click', () => $('#new-device').close());
$('#new-device-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const name = $('#new-name').value;
  $('#create-device').disabled = true;
  $('#form-error').hidden = true;
  try {
    const choice = parseNewChoice($('#new-kind').value);
    const payload = {
      name, kind: choice.kind, ports: +$('#new-ports').value,
      comment: $('#new-comment').value,
      x: coordinate(nodePlacement.x), y: coordinate(nodePlacement.y),
    };
    if (['router', 'qemu', 'device'].includes(choice.kind) && choice.model) payload.model = choice.model;
    if ((payload.kind === 'router' || payload.kind === 'qemu') && $('#new-image').value) payload.image = $('#new-image').value;
    if (payload.kind === 'router' && $('#new-config').value) payload.config = $('#new-config').value;
    if (currentGroupId) payload.groupId = currentGroupId;
    const snapshot = await change('/api/nodes', 'POST', payload, false);
    $('#new-device').close();
    select('node', snapshot.nodes.find((node) => node.name === name).id);
  } catch (error) {
    $('#form-error').textContent = error.message;
    $('#form-error').hidden = false;
  } finally {
    $('#create-device').disabled = false;
  }
});

function zoom(factor, clientX = null, clientY = null) {
  const rect = viewport.getBoundingClientRect();
  const focusX = clientX !== null ? (clientX - rect.left) : viewport.clientWidth / 2;
  const focusY = clientY !== null ? (clientY - rect.top) : viewport.clientHeight / 2;
  const worldX = (viewport.scrollLeft + focusX - world.offsetLeft) / scale;
  const worldY = (viewport.scrollTop + focusY) / scale;
  autoFit = false;
  scale = Math.max(.3, Math.min(1.7, scale * factor));
  sizeWorld();
  viewport.scrollLeft = worldX * scale + world.offsetLeft - focusX;
  viewport.scrollTop = worldY * scale - focusY;
}
viewport.addEventListener('wheel', (event) => {
  if (!event.ctrlKey && !event.metaKey) return;
  event.preventDefault();
  zoom(event.deltaY < 0 ? 1.12 : 1 / 1.12, event.clientX, event.clientY);
}, { passive: false });
$('#zoom-in').addEventListener('click', () => zoom(1.19));
$('#zoom-out').addEventListener('click', () => zoom(1 / 1.19));
$('#fit').addEventListener('click', () => {
  autoFit = true;
  sizeWorld();
  viewport.scrollTo(0, 0);
});
new ResizeObserver(() => window.requestAnimationFrame(sizeWorld)).observe(viewport);

async function openSettings(id, mode) {
  const node = nodeById(id);
  const dialog = $('#node-settings');
  dialog.dataset.id = id;
  dialog.dataset.mode = mode;
  const titles = {
    name: 'Редактировать устройство',
    ports: 'Порты',
    script: 'Скрипт запуска',
    image: 'Смена прошивки CHR',
    model: 'Модель MikroTik',
    resources: 'Ресурсы (RAM и vCPU)',
  };
  $('#settings-title').textContent = `${node.name} · ${titles[mode]}`;
  $('#settings-identity').hidden = mode !== 'name';
  const name = $('#settings-name-input');
  name.required = mode === 'name';
  name.value = node.name;
  $('#settings-comment-input').value = commentOf(node);
  $('#settings-ports').hidden = mode !== 'ports';
  $('#settings-script').hidden = mode !== 'script';
  $('#settings-image').hidden = mode !== 'image';
  $('#settings-model').hidden = mode !== 'model';
  if ($('#settings-resources')) $('#settings-resources').hidden = mode !== 'resources';
  $('#settings-error').hidden = true;
  $('#script-content').value = node.script || '';
  if (mode === 'ports') {
    const portMax = Math.max(27, ...(node.ports || [1]), 54);
    $('#port-choices').innerHTML = Array.from({ length: portMax }, (_, index) => {
      const port = index + 1;
      const link = linkAt([id, port]);
      return `<label class="port-choice"><input type="checkbox" value="${port}"
              ${node.ports.includes(port) ? 'checked' : ''} ${link ? 'disabled' : ''}>
              <code>${escapeText(portName(node, port))}</code>${link ? '<small>Подключён</small>' : ''}</label>`;
    }).join('');
  }
  if (mode === 'image') {
    try {
      imageState = await api('/api/images');
    } catch {
      // ignore
    }
    const select = $('#settings-image-select');
    populateImageSelect(select, node.image || node.effectiveImage, node.kind === 'qemu');
    const updateRecreate = () => {
      const changed = select.value && select.value !== (node.image || '');
      $('#settings-recreate-wrap').hidden = !(node.hasDisk && changed);
      if ($('#settings-recreate-wrap').hidden) $('#settings-recreate-disk').checked = false;
    };
    select.onchange = updateRecreate;
    updateRecreate();
  }
  if (mode === 'model') {
    if (!modelCatalog.length) await refreshModels();
    const select = $('#settings-model-select');
    const cur = modelOf(node) || 'CHR';
    const byCat = new Map();
    for (const m of modelCatalog) {
      const c = m.category || 'Модели MikroTik';
      if (!byCat.has(c)) byCat.set(c, []);
      byCat.get(c).push(m);
    }
    const grps = [];
    for (const [c, items] of byCat.entries()) {
      const og = document.createElement('optgroup');
      og.label = c;
      for (const m of items) og.append(new Option(m.label, m.id, false, m.id === cur));
      grps.push(og);
    }
    select.replaceChildren(...grps);
    select.value = cur;
    const syncNote = () => {
      const m = modelById(select.value);
      $('#settings-model-note').textContent = m?.note || '';
    };
    select.onchange = syncNote;
    syncNote();
  }
  if (mode === 'resources') {
    const m = modelById(modelOf(node) || 'CHR');
    const ram = $('#settings-ram-select');
    const cpus = $('#settings-cpus-select');
    const large = node.ports.length > 27;
    for (const option of ram.options) option.disabled = large && Number(option.value) < 512;
    for (const option of cpus.options) option.disabled = large && Number(option.value) < 2;
    ram.value = String(node.ram || m?.defaultRam || 256);
    cpus.value = String(node.cpus || m?.defaultCpus || 1);
  }
  dialog.showModal();
  if (mode === 'name') name.select();
}

$('#cancel-settings').addEventListener('click', () => $('#node-settings').close());
$('#settings-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const dialog = $('#node-settings');
  const error = $('#settings-error');
  const submit = event.currentTarget.querySelector('[type=submit]');
  submit.disabled = true;
  error.hidden = true;
  let settings;
  switch (dialog.dataset.mode) {
    case 'name':
      settings = { name: $('#settings-name-input').value, comment: $('#settings-comment-input').value };
      break;
    case 'ports':
      settings = { ports: [...$('#port-choices').querySelectorAll('input:checked')].map((input) => Number(input.value)) };
      break;
    case 'image':
      settings = { image: $('#settings-image-select').value, recreateDisk: $('#settings-recreate-disk').checked };
      break;
    case 'model':
      settings = { model: $('#settings-model-select').value };
      break;
    case 'resources':
      settings = { ram: Number($('#settings-ram-select').value), cpus: Number($('#settings-cpus-select').value) };
      break;
    default:
      settings = { script: $('#script-content').value };
  }
  try {
    if (settings.script !== undefined && new TextEncoder().encode(settings.script).length > 65536) {
      throw new Error('Скрипт должен занимать до 64 КиБ текста');
    }
    await change(`/api/nodes/${dialog.dataset.id}/settings`, 'PATCH', settings, false);
    dialog.close();
  } catch (failure) {
    error.textContent = failure.message;
    error.hidden = false;
  } finally {
    submit.disabled = false;
  }
});

const pcNetworkDialog = $('#pc-network-dialog');
const pcNetworkMode = $('#pc-network-mode');
const pcNetworkError = $('#pc-network-error');
const pcTerminal = $('#pc-terminal-dialog');
const pcOutput = $('#pc-output');
const pcCommand = $('#pc-command');
let pcTerminalNode = null;
let pcTerminalVersion = 0;

function renderPcNetworkMode() {
  const staticMode = pcNetworkMode.value === 'static';
  $('#pc-static-network').hidden = !staticMode;
  $('#pc-network-address').required = staticMode;
}

function openPcNetwork(id) {
  const node = nodeById(id);
  const network = node.network || { mode: 'dhcp' };
  pcNetworkDialog.dataset.node = id;
  $('#pc-network-title').textContent = `${node.name} · Настройки IPv4`;
  pcNetworkMode.value = network.mode;
  for (const field of ['address', 'gateway', 'dns']) {
    $(`#pc-network-${field}`).value = network[field] || '';
  }
  pcNetworkError.hidden = true;
  renderPcNetworkMode();
  pcNetworkDialog.showModal();
}

pcNetworkMode.addEventListener('change', renderPcNetworkMode);
$('#cancel-pc-network').addEventListener('click', () => pcNetworkDialog.close());
$('#pc-network-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const button = event.submitter;
  if (button.disabled) return;
  button.disabled = true;
  pcNetworkError.hidden = true;
  const network = { mode: pcNetworkMode.value };
  if (network.mode === 'static') {
    for (const field of ['address', 'gateway', 'dns']) network[field] = $(`#pc-network-${field}`).value.trim();
  }
  try {
    await change(`/api/nodes/${pcNetworkDialog.dataset.node}/settings`, 'PATCH', { network }, false);
    pcNetworkDialog.close();
  } catch (error) {
    pcNetworkError.textContent = error.message;
    pcNetworkError.hidden = false;
  } finally {
    button.disabled = false;
  }
});

function openPcTerminal(id) {
  pcTerminalNode = id;
  pcTerminalVersion += 1;
  $('#pc-terminal-title').textContent = `${nodeById(id).name} · Терминал`;
  pcOutput.textContent = 'Команды: ip, dhcp, ping, traceroute, port, curl, help.\n';
  pcCommand.value = '';
  pcTerminal.querySelector('button[type=submit]').disabled = false;
  pcTerminal.showModal();
  pcCommand.focus();
}

$('#pc-command-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const command = pcCommand.value.trim();
  const button = event.submitter;
  if (!command || button.disabled) return;
  const terminalVersion = pcTerminalVersion;
  const path = `/api/nodes/${pcTerminalNode}/terminal`;
  pcCommand.value = '';
  button.disabled = true;
  pcOutput.textContent = pcOutput.textContent.slice(-65536) + `\n> ${command}\n`;
  pcOutput.scrollTop = pcOutput.scrollHeight;
  let output;
  try {
    ({ output } = await api(path, 'POST', { command }, 22000));
  } catch (error) {
    output = error.message;
  }
  if (pcTerminal.open && terminalVersion === pcTerminalVersion) {
    pcOutput.textContent += output.trimEnd() + '\n';
    pcOutput.scrollTop = pcOutput.scrollHeight;
    button.disabled = false;
    pcCommand.focus();
  }
});

const consoleDialog = $('#console-dialog');

function exchangeConsole(session) {
  const chunk = session.input.slice(0, 1000);
  session.input = session.input.slice(chunk.length);
  const encoded = String.fromCharCode(...new TextEncoder().encode(chunk));
  session.exchange = api(session.path, 'POST', { token: session.token, input: btoa(encoded) });
  return session.exchange;
}

async function openConsole(id) {
  const node = nodeById(id);
  if (!node?.console) {
    notify('Консоль доступна после начальной настройки роутера.');
    return;
  }
  if (consoleDialog.open) return;
  const path = `/api/nodes/${id}/console`;
  const message = $('#console-message');
  $('#console-title').textContent = `${node.name} · Консоль QEMU`;
  message.textContent = 'Подключение…';
  consoleDialog.showModal();

  const terminal = new Terminal({
    cols: 80, rows: 24, scrollback: 1000, fontSize: 13,
    theme: { background: '#0f1d2c', foreground: '#e8f3fb', cursor: '#84e1cc' },
  });
  const session = { path, terminal, input: '\r', token: null };
  terminalSession = session;
  terminal.open($('#terminal'));
  terminal.focus();
  terminal.onData((data) => { session.input += data; });
  try {
    await closingConsole;
    if (terminalSession !== session) return;
    const { token } = await api(path, 'POST');
    if (terminalSession !== session) {
      await api(path, 'DELETE', { token });
      return;
    }
    session.token = token;
    message.textContent = 'Подключено к последовательному порту';
    while (terminalSession === session) {
      const data = await exchangeConsole(session);
      if (terminalSession !== session) break;
      if (data.output) terminal.write(Uint8Array.from(atob(data.output), (byte) => byte.charCodeAt(0)));
      if (data.closed) {
        message.textContent = 'Последовательный порт отключён';
        break;
      }
    }
  } catch (error) {
    if (terminalSession === session) message.textContent = error.message;
  }
}

consoleDialog.addEventListener('close', () => {
  const session = terminalSession;
  terminalSession = null;
  if (!session) return;
  session.terminal.dispose();
  if (!session.token) return;
  closingConsole = (async () => {
    try {
      await session.exchange;
      while (session.input) {
        const reply = await exchangeConsole(session);
        if (reply.closed) break;
      }
    } finally {
      await api(session.path, 'DELETE', { token: session.token });
    }
  })().catch(() => {});
});

const imagesDialog = $('#images-dialog');
const mcpDialog = $('#mcp-dialog');

function imagesStatus(message = '', failed = false) {
  const el = $('#images-message');
  el.textContent = message;
  el.classList.toggle('form-error', failed);
  el.hidden = !message;
}

function renderImagesDialog() {
  const activeDownloads = imageState.downloads || [];
  $('#image-downloads-section').hidden = !activeDownloads.length;
  $('#image-downloads').innerHTML = activeDownloads.map((item) => {
    const progressText = item.total
      ? `${item.percent}% · ${formatBytes(item.downloaded)} / ${formatBytes(item.total)}`
      : formatBytes(item.downloaded);
    const speedText = item.speed ? ` · ${formatBytes(item.speed)}/с` : '';
    const errText = item.error ? `<small class="form-error">${escapeText(item.error)}</small>` : '';
    return `<div class="image-card">
      <div style="flex:1;min-width:220px">
        <strong>CHR ${escapeText(item.version)}</strong>
        <small>${escapeText(item.phase)} (${progressText}${speedText})</small>
        ${errText}
        <div class="progress-track" style="margin-top:6px"><div class="progress-fill" style="width:${item.percent}%"></div></div>
      </div>
      <div class="image-card-actions">
        <button type="button" class="button light" data-cancel-download="${escapeText(item.id)}">${item.status === 'error' ? 'Убрать' : 'Отмена'}</button>
      </div>
    </div>`;
  }).join('');

  const installedIds = new Set(imageState.images.map((item) => item.id));
  const downloadingIds = new Set(activeDownloads.filter((item) => item.status !== 'error').map((item) => item.id));
  const chrFeedsHtml = (imageState.feeds || []).map((feed) => {
    const exists = installedIds.has(feed.imageId);
    const busy = downloadingIds.has(feed.imageId);
    return `<div class="feed-card">
      <div>
        <strong>${escapeText(feed.version)}</strong>
        <small>${escapeText(feed.label)}</small>
      </div>
      <button type="button" class="button ${exists ? 'light' : 'confirm'}"
        data-download-version="${escapeText(feed.version)}" data-download-channel="${escapeText(feed.channel)}"
        ${exists || busy ? 'disabled' : ''}>${exists ? 'Установлена' : busy ? 'Качается…' : 'Скачать'}</button>
    </div>`;
  }).join('');
  const vendorFeedsHtml = (imageState.vendorFeeds || []).map((vf) => {
    const exists = installedIds.has(vf.id);
    const busy = downloadingIds.has(vf.id);
    return `<div class="feed-card">
      <div>
        <strong>${escapeText(vf.label)}</strong>
        <small>${escapeText(vf.note)}</small>
      </div>
      <button type="button" class="button ${exists ? 'light' : 'confirm'}"
        data-download-vendor="${escapeText(vf.id)}"
        ${exists || busy ? 'disabled' : ''}>${exists ? 'Установлена' : busy ? 'Качается…' : 'Скачать'}</button>
    </div>`;
  }).join('');
  $('#image-feeds').innerHTML = (chrFeedsHtml + vendorFeedsHtml) || '<p class="form-note">Список официальных версий пока недоступен.</p>';

  $('#image-list').innerHTML = (imageState.images || []).map((img) => {
    const hashShort = img.sha256 ? img.sha256.slice(0, 12) + '…' : '—';
    const isChr = (img.vendor || 'chr') === 'chr';
    return `<div class="image-card">
      <div>
        <strong>${escapeText(img.version)} ${img.isDefault ? '<span class="badge">По умолчанию</span>' : `<span class="badge live">${escapeText(img.vendor || img.format || 'img')}</span>`}</strong>
        <small>${escapeText(img.filename)} · ${formatBytes(img.size)} · SHA-256: ${hashShort}</small>
      </div>
      <div class="image-card-actions">
        ${(!isChr || img.isDefault) ? '' : `<button type="button" class="button light" data-default-image="${escapeText(img.id)}">Сделать основной</button>`}
        <button type="button" class="button light" data-delete-image="${escapeText(img.id)}" ${img.inUse ? 'disabled title="Используется роутером"' : ''}>Удалить</button>
      </div>
    </div>`;
  }).join('') || '<p class="form-note">Нет загруженных образов. Скачайте прошивку выше или загрузите файл .img / .qcow2 / .zip.</p>';

  const pkgHost = $('#extra-packages-list');
  if (pkgHost) {
    const entries = Object.entries(imageState.extraPackages || {});
    pkgHost.innerHTML = entries.length ? entries.map(([ver, pkgs]) => `
      <div class="image-card">
        <div style="width:100%">
          <strong>Пакеты для RouterOS ${escapeText(ver)}</strong>
          <div class="port-badge-row">${pkgs.map((p) => `<code>${escapeText(p.name)} (${formatBytes(p.size)})</code>`).join('')}</div>
        </div>
      </div>`).join('') : '<p class="form-note">Дополнительные пакеты пока не скачаны. Укажите версию (например 7.26rc2) выше.</p>';
  }
}

async function refreshImages(force = false) {
  imageState = await api(`/api/images${force ? '?refresh=1' : ''}`, 'GET', null, 15000);
  if (imagesDialog.open) {
    renderImagesDialog();
    scheduleImagePoll();
  }
}

function scheduleImagePoll() {
  window.clearTimeout(imagePollTimer);
  if (!imagesDialog.open) return;
  const active = (imageState.downloads || []).some((item) => ['downloading', 'extracting'].includes(item.status));
  if (active) {
    imagePollTimer = window.setTimeout(() => {
      void refreshImages(false).catch(() => {});
      void refreshModels().catch(() => {});
    }, 900);
  }
}

$('#images-button').addEventListener('click', () => {
  imagesStatus('');
  imagesDialog.showModal();
  renderImagesDialog();
  void refreshImages(false).catch((error) => imagesStatus(error.message, true));
});
imagesDialog.addEventListener('close', () => window.clearTimeout(imagePollTimer));

$('#refresh-feeds').addEventListener('click', () => {
  imagesStatus('Проверяем версии на upgrade.mikrotik.com…');
  void refreshImages(true)
    .then(() => imagesStatus(imageState.feedError ? `Часть каналов недоступна: ${imageState.feedError}` : 'Список версий обновлён.'))
    .catch((error) => imagesStatus(error.message, true));
});

$('#custom-image-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const input = $('#custom-image-version');
  const versionText = input.value.trim();
  if (!versionText) return;
  try {
    await api('/api/images/download', 'POST', { version: versionText, channel: 'custom' });
    input.value = '';
    imagesStatus(`Запущена загрузка CHR ${versionText}…`);
    await refreshImages(false);
  } catch (error) {
    imagesStatus(error.message, true);
  }
});

$('#extra-packages-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  const input = $('#extra-packages-version');
  const ver = input.value.trim();
  if (!ver) return;
  imagesStatus(`Скачиваем all_packages-x86-${ver}.zip (wireless, container, dude, iot)…`);
  try {
    await api('/api/images/packages/download', 'POST', { version: ver }, 120000);
    input.value = '';
    imagesStatus(`Доп. пакеты для ${ver} скачаны и готовы к установке в Инспекторе CHR.`);
    await refreshImages(false);
  } catch (error) {
    imagesStatus(error.message, true);
  }
});

$('#choose-image-file').addEventListener('click', () => $('#image-file').click());
$('#image-file').addEventListener('change', async (event) => {
  const file = event.target.files[0];
  event.target.value = '';
  if (!file) return;
  imagesStatus(`Загружаем файл «${file.name}»…`);
  try {
    const response = await fetch('/api/images/upload', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/octet-stream',
        'X-Filename': encodeURIComponent(file.name),
      },
      body: file,
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    imagesStatus(`Образ ${data.id} загружен.`);
    await refreshImages(false);
  } catch (error) {
    imagesStatus(error.message, true);
  }
});

imagesDialog.addEventListener('click', async (event) => {
  const vBtn = event.target.closest('[data-download-vendor]');
  if (vBtn) {
    vBtn.disabled = true;
    try {
      await api('/api/images/vendor-download', 'POST', { id: vBtn.dataset.downloadVendor });
      await refreshImages(false);
    } catch (error) {
      imagesStatus(error.message, true);
      vBtn.disabled = false;
    }
    return;
  }
  const dlBtn = event.target.closest('[data-download-version]');
  if (dlBtn) {
    dlBtn.disabled = true;
    try {
      await api('/api/images/download', 'POST', {
        version: dlBtn.dataset.downloadVersion,
        channel: dlBtn.dataset.downloadChannel,
      });
      imagesStatus(`Загрузка CHR ${dlBtn.dataset.downloadVersion} запущена…`);
      await refreshImages(false);
    } catch (error) {
      imagesStatus(error.message, true);
      dlBtn.disabled = false;
    }
    return;
  }
  const cancelBtn = event.target.closest('[data-cancel-download]');
  if (cancelBtn) {
    await api('/api/images/download/cancel', 'POST', { id: cancelBtn.dataset.cancelDownload }).then((state) => {
      imageState = state;
      renderImagesDialog();
    }).catch((error) => imagesStatus(error.message, true));
    return;
  }
  const defBtn = event.target.closest('[data-default-image]');
  if (defBtn) {
    await api('/api/images/default', 'POST', { id: defBtn.dataset.defaultImage }).then((state) => {
      imageState = state;
      renderImagesDialog();
      imagesStatus('Основная прошивка обновлена.');
    }).catch((error) => imagesStatus(error.message, true));
    return;
  }
  const delBtn = event.target.closest('[data-delete-image]');
  if (delBtn) {
    const id = delBtn.dataset.deleteImage;
    if (!window.confirm(`Удалить образ ${id}?`)) return;
    await api(`/api/images/${encodeURIComponent(id)}`, 'DELETE', {}).then((state) => {
      imageState = state;
      renderImagesDialog();
      imagesStatus(`Образ ${id} удалён.`);
    }).catch((error) => imagesStatus(error.message, true));
  }
});

function renderMcpDialog(cfg) {
  const origin = `${location.protocol}//${location.host}`;
  const httpUrl = `${origin}/mcp`;
  const sseUrl = `${origin}/mcp/sse`;
  $('#mcp-enabled').checked = !!cfg.enabled;
  $('#mcp-require-auth').checked = !!cfg.require_auth;
  $('#mcp-http-url').value = httpUrl;
  $('#mcp-sse-url').value = sseUrl;
  $('#mcp-token').value = cfg.token || '';
  const serverEntry = cfg.require_auth
    ? { url: httpUrl, headers: { Authorization: `Bearer ${cfg.token}` } }
    : { url: httpUrl };
  $('#mcp-client-json').value = JSON.stringify({ mcpServers: { 'mikrotik-lab': serverEntry } }, null, 2);
  const gwBtn = $('#mcp-gateway-dashboard');
  if (gwBtn) gwBtn.hidden = !cfg.gatewayReady;
  const gwStatus = $('#mcp-gateway-status');
  if (gwStatus) {
    gwStatus.textContent = cfg.gatewayReady
      ? `Rust mikrotik-mcp-gateway активен: ${cfg.gatewayToolsCount} инструментов MikroTik + инструменты стенда объединены на /mcp.`
      : 'Встроенный MCP-сервер активен (бинарник mikrotik-mcp-gateway не запущен — используются встроенные инструменты).';
  }

  const routers = lab.nodes.filter((node) => kindOf(node) === 'router' && node.status === 'running');
  $('#mcp-routers-list').innerHTML = routers.length ? routers.map((node) => `
    <div class="image-card">
      <div style="width:100%">
        <strong>${escapeText(node.name)} (slot ${node.id}${node.image ? ` · ${escapeText(node.image)}` : ''})</strong>
        <div class="port-badge-row">
          <code>HTTP/REST: ${location.hostname}:${node.http}</code>
          <code>HTTPS/REST: ${location.hostname}:${node.https}</code>
          <code>WinBox: ${location.hostname}:${node.winbox}</code>
          <code>SSH: ssh admin@${location.hostname} -p ${node.ssh}</code>
          <code>API: ${location.hostname}:${node.api}</code>
          <code>API-SSL: ${location.hostname}:${node.apiSsl}</code>
        </div>
      </div>
    </div>`).join('') : '<p class="form-note">Нет запущенных CHR. Запустите роутер, чтобы увидеть внешние порты.</p>';
}

$('#mcp-button').addEventListener('click', async () => {
  mcpDialog.showModal();
  try {
    const [mcpCfg, aiCfg] = await Promise.all([api('/api/mcp'), api('/api/ai/config')]);
    renderMcpDialog(mcpCfg);
    renderAiConfig(aiCfg);
  } catch (error) {
    notify(error.message);
  }
});

for (const id of ['mcp-enabled', 'mcp-require-auth']) {
  $(`#${id}`).addEventListener('change', async () => {
    try {
      const cfg = await api('/api/mcp', 'PATCH', {
        enabled: $('#mcp-enabled').checked,
        require_auth: $('#mcp-require-auth').checked,
      });
      renderMcpDialog(cfg);
    } catch (error) {
      notify(error.message);
    }
  });
}

$('#mcp-regen-token').addEventListener('click', async () => {
  if (!window.confirm('Сгенерировать новый Bearer-токен? Старый перестанет работать.')) return;
  try {
    renderMcpDialog(await api('/api/mcp/token', 'POST', {}));
    notify('Токен MCP обновлён');
  } catch (error) {
    notify(error.message);
  }
});

mcpDialog.addEventListener('click', (event) => {
  const copyBtn = event.target.closest('[data-copy-target]');
  if (!copyBtn) return;
  const target = $(`#${copyBtn.dataset.copyTarget}`);
  if (target) void copyText(target.value);
});

const capsmanDialog = $('#capsman-dialog');
let capsmanSlot = null;
let capsmanState = null;

function capsmanRouters() {
  return lab.nodes.filter((n) => kindOf(n) === 'router' && n.status === 'running');
}

function populateCapsmanSelect(preferredSlot = null) {
  const sel = $('#capsman-router-select');
  if (!sel) return null;
  const routers = capsmanRouters();
  sel.replaceChildren(...routers.map((n) => new Option(`${n.name} (slot ${n.id}${n.model && n.model !== 'CHR' ? ` · ${n.model}` : ''})`, String(n.id))));
  if (!routers.length) {
    capsmanSlot = null;
    return null;
  }
  const target = routers.some((n) => n.id === preferredSlot) ? preferredSlot : routers[0].id;
  sel.value = String(target);
  capsmanSlot = target;
  return target;
}

function capsmanListHtml(section, items, formatFn) {
  if (!items || !items.length) return '<p class="form-note">Профили не настроены</p>';
  return `<div class="capsman-items">${items.map((item) => {
    const id = item['.id'] || item.id || '';
    const title = item.name || item.ssid || item['supported-bands'] || id || 'запись';
    const meta = formatFn(item);
    return `<div class="capsman-row">
      <div><strong>${escapeText(title)}</strong>${meta ? `<small>${escapeText(meta)}</small>` : ''}</div>
      ${id ? `<button type="button" class="mini-icon-btn" data-capsman-remove="${escapeText(section)}" data-id="${escapeText(id)}" title="Удалить">${icon('trash')}</button>` : ''}
    </div>`;
  }).join('')}</div>`;
}

function renderCapsmanDialog() {
  const body = $('#capsman-body');
  if (!body) return;
  if (!capsmanSlot) {
    body.innerHTML = '<p class="form-note">Нет запущенных роутеров CHR. Запустите минимум один роутер (например контроллер CAPsMAN или точку доступа), затем нажмите «Обновить».</p>';
    return;
  }
  if (!capsmanState) {
    body.innerHTML = '<p class="form-note">Загружаем состояние /interface/wifi с роутера…</p>';
    return;
  }
  if (capsmanState.error) {
    body.innerHTML = `<p class="form-error">${escapeText(capsmanState.error)}</p>`;
    return;
  }
  const mgr = capsmanState.capsman || {};
  const cap = capsmanState.cap || {};
  const mgrEnabled = mgr.enabled === true || mgr.enabled === 'true' || mgr.enabled === 'yes';
  const capEnabled = cap.enabled === true || cap.enabled === 'true' || cap.enabled === 'yes';
  const remoteCaps = capsmanState.remoteCap || [];
  const regs = capsmanState.registrations || [];
  const radios = capsmanState.radios || [];
  const secList = capsmanState.security || [];
  const chList = capsmanState.channel || [];
  const dpList = capsmanState.datapath || [];
  const cfgList = capsmanState.configuration || [];
  const provList = capsmanState.provisioning || [];
  const bridgeNames = (capsmanState.bridges || []).map((b) => (typeof b === 'string' ? b : b?.name)).filter(Boolean);
  const node = nodeById(capsmanSlot);

  body.innerHTML = `
    <div class="capsman-hero">
      <div>
        <strong>Контроллер CAPsMAN · ${escapeText(node?.name || `slot ${capsmanSlot}`)}</strong>
        <p class="form-note" style="margin:3px 0 0">Официальная схема RouterOS v7 <code>/interface/wifi</code> (Wave2 / Wi-Fi 6 ax, VLAN datapath, 802.11r FT, CapsMAN auto-provisioning).</p>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button type="button" class="button confirm" data-capsman-preset="enterprise">Развернуть Сквозной Wi-Fi (VLAN 911–912)</button>
      </div>
    </div>
    <p id="capsman-feedback" class="form-note" hidden style="margin:8px 0"></p>
    <div class="capsman-grid">
      <div class="capsman-card">
        <h4>CAPsMAN Manager <span class="badge ${mgrEnabled ? '' : 'warn'}">${mgrEnabled ? 'Включён' : 'Выключен'}</span></h4>
        <small class="form-note">Интерфейсы: ${escapeText(mgr.interfaces || 'all')} · Сертификат CA: ${escapeText(mgr['ca-certificate'] || 'auto')}</small>
        <div class="action-pair" style="margin-top:8px">
          <button type="button" class="button ${mgrEnabled ? 'light' : 'confirm'}" data-capsman-mgr="${!mgrEnabled}">
            ${mgrEnabled ? 'Выключить CAPsMAN' : 'Включить CAPsMAN (ca=auto)'}
          </button>
        </div>
        <div style="margin-top:10px">
          <strong>Remote CAPs (${remoteCaps.length}) · Клиенты (${regs.length})</strong>
          ${capsmanListHtml('remote', remoteCaps, (r) => `${r.identity || ''} · ${r.address || ''} · ${r.state || ''}`)}
          ${regs.length ? `<small class="form-note">Подключённые клиенты: ${escapeText(regs.map((x) => `${x['mac-address'] || ''} (${x.ssid || ''})`).join(', '))}</small>` : ''}
        </div>
      </div>

      <div class="capsman-card">
        <h4>CAP Client (Точка доступа) <span class="badge ${capEnabled ? '' : 'warn'}">${capEnabled ? 'CAP активен' : 'Локально'}</span></h4>
        <small class="form-note">Discovery: ${escapeText(cap['discovery-interfaces'] || '—')} · CAPsMAN IP: ${escapeText(cap['caps-man-addresses'] || 'auto')}</small>
        <form class="capsman-form" data-capsman-form="set_cap">
          <div class="capsman-form-row">
            <label>Discovery iface <input name="discovery-interfaces" value="${escapeText(cap['discovery-interfaces'] || 'bridge')}" placeholder="bridge,ether1"></label>
            <label>CAPsMAN IP <input name="caps-man-addresses" value="${escapeText(cap['caps-man-addresses'] || '')}" placeholder="10.99.0.1"></label>
          </div>
          <div class="action-pair">
            <button type="submit" class="button light" data-cap-enable="true">Включить CAP</button>
            <button type="submit" class="button light" data-cap-enable="false">Отключить CAP</button>
          </div>
        </form>
        <small class="form-note" style="display:block;margin-top:8px">Локальные радиоинтерфейсы: ${radios.length ? escapeText(radios.map((r) => `${r.name}${r.disabled === 'true' ? ' (off)' : ''}`).join(', ')) : 'нет локального Wi-Fi чипа (CHR — режим CAPsMAN контроллера)'}</small>
      </div>

      <div class="capsman-card">
        <h4>Security (/interface/wifi/security)</h4>
        ${capsmanListHtml('security', secList, (s) => `auth: ${s['authentication-types'] || '—'}${s.ft === 'true' ? ' · 802.11r FT' : ''}`)}
        <form class="capsman-form" data-capsman-form="add_security">
          <div class="capsman-form-row">
            <input name="name" placeholder="имя (sec-corp)" required>
            <input name="passphrase" placeholder="WPA2/WPA3 пароль" required>
          </div>
          <div class="capsman-form-row">
            <select name="authentication-types"><option value="wpa2-psk,wpa3-psk">WPA2 + WPA3 PSK</option><option value="wpa3-psk">WPA3-PSK only</option><option value="wpa2-psk">WPA2-PSK</option></select>
            <label style="margin:0;display:flex;align-items:center;gap:6px"><input type="checkbox" name="ft" checked style="width:auto;margin:0"> 802.11r FT</label>
          </div>
          <button type="submit" class="button light">Добавить Security</button>
        </form>
      </div>

      <div class="capsman-card">
        <h4>Channel (/interface/wifi/channel)</h4>
        ${capsmanListHtml('channel', chList, (c) => `${c.band || 'auto'} · width: ${c.width || 'auto'}`)}
        <form class="capsman-form" data-capsman-form="add_channel">
          <div class="capsman-form-row">
            <input name="name" placeholder="имя (ch-5g-ax)" required>
            <select name="band"><option value="5ghz-ax">5 GHz AX</option><option value="2ghz-ax">2.4 GHz AX</option><option value="5ghz-ac">5 GHz AC</option></select>
            <select name="width"><option value="20/40/80mhz">20/40/80 MHz</option><option value="20/40mhz">20/40 MHz</option><option value="20mhz">20 MHz</option></select>
          </div>
          <button type="submit" class="button light">Добавить Channel</button>
        </form>
      </div>

      <div class="capsman-card">
        <h4>Datapath (/interface/wifi/datapath)</h4>
        ${capsmanListHtml('datapath', dpList, (d) => `bridge: ${d.bridge || '—'} · VLAN: ${d['vlan-id'] || 'untagged'}${d['client-isolation'] === 'true' ? ' · изоляция' : ''}`)}
        <form class="capsman-form" data-capsman-form="add_datapath">
          <div class="capsman-form-row">
            <input name="name" placeholder="имя (dp-staff)" required>
            <input name="bridge" value="${escapeText(bridgeNames[0] || 'bridge')}" placeholder="bridge">
            <input name="vlan-id" type="number" min="1" max="4094" placeholder="VLAN ID">
          </div>
          <label style="margin:0;display:flex;align-items:center;gap:6px"><input type="checkbox" name="client-isolation" style="width:auto;margin:0"> Изоляция клиентов (Guest)</label>
          <button type="submit" class="button light">Добавить Datapath</button>
        </form>
      </div>

      <div class="capsman-card">
        <h4>Configuration (/interface/wifi/configuration)</h4>
        ${capsmanListHtml('configuration', cfgList, (c) => `SSID: ${c.ssid || '—'} · sec: ${c.security || '—'} · dp: ${c.datapath || '—'}`)}
        <form class="capsman-form" data-capsman-form="add_configuration">
          <div class="capsman-form-row">
            <input name="name" placeholder="имя (cfg-corp)" required>
            <input name="ssid" placeholder="SSID сети" required>
          </div>
          <div class="capsman-form-row">
            <select name="security">${secList.length ? secList.map((s) => `<option value="${escapeText(s.name)}">${escapeText(s.name)}</option>`).join('') : '<option value="">— security —</option>'}</select>
            <select name="datapath">${dpList.length ? dpList.map((d) => `<option value="${escapeText(d.name)}">${escapeText(d.name)}</option>`).join('') : '<option value="">— datapath —</option>'}</select>
            <select name="channel">${chList.length ? chList.map((c) => `<option value="${escapeText(c.name)}">${escapeText(c.name)}</option>`).join('') : '<option value="">— channel —</option>'}</select>
          </div>
          <button type="submit" class="button light">Добавить Configuration</button>
        </form>
      </div>

      <div class="capsman-card">
        <h4>Provisioning (/interface/wifi/provisioning)</h4>
        ${capsmanListHtml('provisioning', provList, (p) => `${p['supported-bands'] || 'all'} -> ${p['master-configuration'] || '—'}${p['slave-configurations'] ? ` + [${p['slave-configurations']}]` : ''}`)}
        <form class="capsman-form" data-capsman-form="add_provisioning">
          <div class="capsman-form-row">
            <select name="supported-bands"><option value="5ghz-ax">5 GHz AX</option><option value="2ghz-ax">2.4 GHz AX</option><option value="5ghz-ac">5 GHz AC</option></select>
            <select name="master-configuration">${cfgList.length ? cfgList.map((c) => `<option value="${escapeText(c.name)}">${escapeText(c.name)}</option>`).join('') : '<option value="">— master cfg —</option>'}</select>
          </div>
          <div class="capsman-form-row">
            <input name="slave-configurations" placeholder="slave cfg (опционально, через запятую)">
            <input name="name-format" value="%I-wifi" placeholder="%I-wifi">
          </div>
          <button type="submit" class="button light">Добавить Provisioning</button>
        </form>
      </div>
    </div>`;
}

async function loadCapsmanState() {
  if (!capsmanSlot) {
    renderCapsmanDialog();
    return;
  }
  capsmanState = null;
  renderCapsmanDialog();
  try {
    capsmanState = await api(`/api/nodes/${capsmanSlot}/capsman`, 'GET', null, 18000);
  } catch (err) {
    capsmanState = { error: err.message };
  }
  if (capsmanDialog?.open) renderCapsmanDialog();
}

async function openCapsmanDialog(preferredSlot = null) {
  populateCapsmanSelect(preferredSlot);
  capsmanDialog?.showModal();
  await loadCapsmanState();
}

$('#capsman-button')?.addEventListener('click', () => {
  const preferred = selected?.type === 'node' ? selected.id : null;
  void openCapsmanDialog(preferred);
});
$('#capsman-router-select')?.addEventListener('change', (e) => {
  capsmanSlot = Number(e.target.value);
  void loadCapsmanState();
});
$('#capsman-refresh')?.addEventListener('click', () => { void loadCapsmanState(); });

capsmanDialog?.addEventListener('click', async (event) => {
  const presetBtn = event.target.closest('[data-capsman-preset]');
  if (presetBtn && capsmanSlot) {
    presetBtn.disabled = true;
    try {
      const res = await api(`/api/nodes/${capsmanSlot}/capsman`, 'POST', { action: 'preset_enterprise_wifi' }, 25000);
      capsmanState = res.state || await api(`/api/nodes/${capsmanSlot}/capsman`);
      renderCapsmanDialog();
      notify('Сквозной Wi-Fi CAPsMAN (VLAN 911/912, 802.11r) развёрнут');
    } catch (err) {
      notify(err.message);
      presetBtn.disabled = false;
    }
    return;
  }
  const mgrBtn = event.target.closest('[data-capsman-mgr]');
  if (mgrBtn && capsmanSlot) {
    mgrBtn.disabled = true;
    try {
      const res = await api(`/api/nodes/${capsmanSlot}/capsman`, 'POST', {
        action: 'set_capsman',
        enabled: mgrBtn.dataset.capsmanMgr === 'true',
      }, 18000);
      capsmanState = res.state || await api(`/api/nodes/${capsmanSlot}/capsman`);
      renderCapsmanDialog();
    } catch (err) {
      notify(err.message);
      mgrBtn.disabled = false;
    }
    return;
  }
  const remBtn = event.target.closest('[data-capsman-remove]');
  if (remBtn && capsmanSlot) {
    remBtn.disabled = true;
    try {
      const res = await api(`/api/nodes/${capsmanSlot}/capsman`, 'POST', {
        action: 'remove_item',
        section: remBtn.dataset.capsmanRemove,
        id: remBtn.dataset.id,
      }, 15000);
      capsmanState = res.state || await api(`/api/nodes/${capsmanSlot}/capsman`);
      renderCapsmanDialog();
    } catch (err) {
      notify(err.message);
      remBtn.disabled = false;
    }
  }
});

capsmanDialog?.addEventListener('submit', async (event) => {
  const form = event.target.closest('[data-capsman-form]');
  if (!form || !capsmanSlot) return;
  event.preventDefault();
  const action = form.dataset.capsmanForm;
  const payload = { action };
  for (const el of form.elements) {
    if (!el.name) continue;
    if (el.type === 'checkbox') payload[el.name] = el.checked;
    else if (el.value !== '') payload[el.name] = el.value;
  }
  if (action === 'set_cap') {
    const submitter = event.submitter;
    payload.enabled = submitter?.dataset.capEnable === 'true';
  }
  if (action === 'add_security') payload['ft-over-ds'] = !!payload.ft;
  try {
    const res = await api(`/api/nodes/${capsmanSlot}/capsman`, 'POST', payload, 18000);
    capsmanState = res.state || await api(`/api/nodes/${capsmanSlot}/capsman`);
    renderCapsmanDialog();
    notify('Настройка Wi-Fi / CAPsMAN применена');
  } catch (err) {
    notify(err.message);
  }
});

// ==================== All-Schemas Atlas & Print View ====================

let atlasOpen = false;
const atlasView = $('#print-atlas-view');
const atlasContent = $('#atlas-content');

const atlasClip = (text, maxLen = 24) => {
  const s = String(text ?? '');
  return s.length > maxLen ? `${s.slice(0, maxLen - 1)}…` : s;
};

function atlasTierColor(node) {
  const kind = kindOf(node);
  if (kind !== 'router') return { switch: '#3c73ba', nat: '#c78622', pc: '#24849e' }[kind] || '#5b7386';
  return {
    core: '#0e8a7a', transit: '#2d66be', zone: '#6c4bb6',
    rack: '#486a85', isp: '#cc7b1b', wifi: '#0d8d7c',
  }[tierOf(node)] || '#4c677b';
}

function atlasStatusColor(node) {
  if (node.status === 'error') return '#c23947';
  if (hasIssue(node) && node.status === 'running') return '#d48215';
  if (node.status === 'running') return '#169c6f';
  if (['starting', 'queued', 'stopping'].includes(node.status)) return '#d48215';
  return '#9cabb8';
}

function atlasScopeSpec(scopeGid, expandMain) {
  const curId = scopeGid || null;
  if (curId === null && expandMain) {
    const directNodes = [...lab.nodes];
    return {
      scopeGid: null,
      directNodes,
      directIds: new Set(directNodes.map((n) => n.id)),
      collapsedGroups: [],
      expandedGroups: [...(lab.groups || [])],
      ghosts: [],
      topCollapseOf: () => null,
    };
  }
  const directNodes = lab.nodes.filter((n) => (n.groupId || null) === curId);
  const directIds = new Set(directNodes.map((n) => n.id));
  const collapsedGroups = (lab.groups || []).filter((g) => (g.parentGroupId || null) === curId);
  const topCollapseOf = (node) => {
    if (!node?.groupId) return null;
    const chain = groupChain(node.groupId);
    if (curId === null) return chain[0] || null;
    const idx = chain.findIndex((g) => g.id === curId);
    if (idx === -1 || idx + 1 >= chain.length) return null;
    return chain[idx + 1];
  };
  const ghosts = [];
  if (curId !== null) {
    const insideIds = new Set(nodesInGroupTree(curId).map((n) => n.id));
    const ghostMap = new Map();
    for (const link of lab.links) {
      const aIn = insideIds.has(link.a[0]);
      const bIn = insideIds.has(link.b[0]);
      if (aIn === bIn) continue;
      const extEnd = aIn ? link.b : link.a;
      const extNode = nodeById(extEnd[0]);
      if (!extNode) continue;
      if (!ghostMap.has(extNode.id)) ghostMap.set(extNode.id, { node: extNode, ports: new Set() });
      ghostMap.get(extNode.id).ports.add(extEnd[1]);
    }
    ghosts.push(...ghostMap.values());
  }
  return { scopeGid: curId, directNodes, directIds, collapsedGroups, expandedGroups: [], ghosts, topCollapseOf };
}

function renderAtlasDiagramSvg(spec) {
  const { scopeGid, directNodes, directIds, collapsedGroups, expandedGroups, ghosts, topCollapseOf } = spec;
  const CARD_W = 188;
  const GRP_W = 224;
  const GRP_H = 112;

  const ghostCols = 6;
  const ghostRows = ghosts.length ? Math.ceil(ghosts.length / ghostCols) : 0;
  const targetMinY = ghostRows ? 24 + ghostRows * 138 + 28 : 36;

  const innerPts = [
    ...directNodes.map((n) => ({ x: n.x, y: n.y })),
    ...collapsedGroups.map((g) => ({ x: g.x, y: g.y })),
  ];
  let shiftX = 0;
  let shiftY = 0;
  if (scopeGid !== null && innerPts.length) {
    shiftX = 36 - Math.min(...innerPts.map((p) => p.x));
    shiftY = targetMinY - Math.min(...innerPts.map((p) => p.y));
  }

  const posMap = new Map();
  const groupPosMap = new Map();

  // Предвычисление портов и высоты карточек
  const prepareNode = (node, x, y, opts = {}) => {
    const { isGhost = false, ghostPorts = null } = opts;
    const wired = isGhost
      ? node.ports.filter((p) => ghostPorts?.has(p))
      : node.ports.filter((p) => Boolean(linkAt([node.id, p])));
    const shownPorts = wired.length ? wired : node.ports.slice(0, Math.min(2, node.ports.length));
    const subTxt = isGhost
      ? 'Внешний портал'
      : (kindOf(node) === 'router' ? (modelOf(node) || 'CHR') : kinds[kindOf(node)].label);
    const cmt = isGhost ? (node.groupId ? (groupById(node.groupId)?.name || 'Главная') : 'Главная схема') : commentOf(node);
    const headerH = cmt ? 52 : 40;
    const h = Math.max(60, headerH + shownPorts.length * 18 + 10);
    return { kind: 'node', node, isGhost, subTxt, cmt, x, y, w: CARD_W, h, headerH, ports: shownPorts };
  };

  ghosts.forEach((g, idx) => {
    const col = idx % ghostCols;
    const row = Math.floor(idx / ghostCols);
    const entry = prepareNode(g.node, 36 + col * 208, 24 + row * 138, { isGhost: true, ghostPorts: g.ports });
    posMap.set(g.node.id, entry);
  });

  // Расстановка видимых узлов с защитой от вертикального перекрытия
  const lanes = [];
  const sortedNodes = directNodes
    .map((n) => ({ n, x: Math.round(n.x + shiftX), y: Math.round(n.y + shiftY) }))
    .sort((a, b) => a.x - b.x || a.y - b.y || a.n.id - b.n.id);
  for (const item of sortedNodes) {
    let lane = lanes.find((l) => Math.abs(l.x - item.x) < 165);
    if (!lane) {
      lane = { x: item.x, items: [] };
      lanes.push(lane);
    }
    lane.items.push(item);
  }
  for (const lane of lanes) {
    lane.items.sort((a, b) => a.y - b.y || a.n.id - b.n.id);
    let cursorY = -Infinity;
    for (const item of lane.items) {
      const y = Math.max(item.y, cursorY);
      const entry = prepareNode(item.n, item.x, y);
      posMap.set(item.n.id, entry);
      cursorY = y + entry.h + 18;
    }
  }

  // Расстановка свёрнутых подкарт на текущей схеме
  const grpLanes = [];
  const sortedGroups = collapsedGroups
    .map((g) => ({ g, x: Math.round(g.x + shiftX), y: Math.round(g.y + shiftY) }))
    .sort((a, b) => a.x - b.x || a.y - b.y);
  for (const item of sortedGroups) {
    let lane = grpLanes.find((l) => Math.abs(l.x - item.x) < 190);
    if (!lane) {
      lane = { x: item.x, items: [] };
      grpLanes.push(lane);
    }
    lane.items.push(item);
  }
  for (const lane of grpLanes) {
    lane.items.sort((a, b) => a.y - b.y);
    let cursorY = -Infinity;
    for (const item of lane.items) {
      const y = Math.max(item.y, cursorY);
      groupPosMap.set(item.g.id, { kind: 'group', grp: item.g, x: item.x, y, w: GRP_W, h: GRP_H });
      cursorY = y + GRP_H + 22;
    }
  }

  const endpointGeom = (endpoint, peer) => {
    const node = nodeById(endpoint[0]);
    const colGrp = topCollapseOf(node);
    if (colGrp && groupPosMap.has(colGrp.id)) {
      const box = groupPosMap.get(colGrp.id);
      const pNode = peer ? nodeById(peer[0]) : null;
      const pCol = pNode ? topCollapseOf(pNode) : null;
      const peerBox = (pCol && groupPosMap.get(pCol.id)) || (pNode && posMap.get(pNode.id));
      const right = !peerBox || (peerBox.x + peerBox.w / 2) >= (box.x + box.w / 2);
      return { x: box.x + (right ? box.w : 0), y: box.y + box.h / 2, direction: right ? 1 : -1 };
    }
    const card = posMap.get(endpoint[0]);
    if (!card) return null;
    const pNode = peer ? nodeById(peer[0]) : null;
    const pCol = pNode ? topCollapseOf(pNode) : null;
    const peerBox = (pCol && groupPosMap.get(pCol.id)) || (pNode && posMap.get(pNode.id));
    const right = !peerBox || peerBox.x >= card.x - 26;
    const pIdx = Math.max(0, card.ports.indexOf(endpoint[1]));
    return { x: card.x + (right ? card.w : 0), y: card.y + card.headerH + pIdx * 18 + 9, direction: right ? 1 : -1 };
  };

  // Отрисовка рамок при включённой опции «Раскрыть на главной»
  const framesSvg = [];
  const boxCoords = [
    ...[...posMap.values()].map((c) => ({ x1: c.x, y1: c.y, x2: c.x + c.w, y2: c.y + c.h })),
    ...[...groupPosMap.values()].map((g) => ({ x1: g.x, y1: g.y, x2: g.x + g.w, y2: g.y + g.h })),
  ];
  for (const grp of expandedGroups) {
    const members = nodesInGroupTree(grp.id).map((n) => posMap.get(n.id)).filter(Boolean);
    if (!members.length) continue;
    const x1 = Math.min(...members.map((m) => m.x)) - 16;
    const y1 = Math.min(...members.map((m) => m.y)) - 26;
    const x2 = Math.max(...members.map((m) => m.x + m.w)) + 16;
    const y2 = Math.max(...members.map((m) => m.y + m.h)) + 16;
    boxCoords.push({ x1, y1, x2, y2 });
    framesSvg.push(`<g>
      <rect x="${x1}" y="${y1}" width="${x2 - x1}" height="${y2 - y1}" rx="12" fill="rgba(14,138,122,0.045)" stroke="#148c7d" stroke-width="1.5" stroke-dasharray="6 4"/>
      <rect x="${x1 + 12}" y="${y1 - 11}" width="${Math.min(x2 - x1 - 24, Math.max(88, grp.name.length * 7.6 + 24))}" height="20" rx="10" fill="#0f7b72"/>
      <text x="${x1 + 22}" y="${y1 + 2.5}" fill="#ffffff" font-size="11" font-weight="700">${escapeText(atlasClip(grp.name, 26))}</text>
    </g>`);
  }

  // Сбор и группировка связей
  const visibleLinks = [];
  const singles = [];
  const bundles = new Map();
  for (const link of lab.links) {
    const aNode = nodeById(link.a[0]);
    const bNode = nodeById(link.b[0]);
    const aCol = topCollapseOf(aNode);
    const bCol = topCollapseOf(bNode);
    if (aCol && bCol && aCol.id === bCol.id) continue;
    const aKey = (aCol && groupPosMap.has(aCol.id)) ? `g:${aCol.id}` : (posMap.has(link.a[0]) ? `n:${link.a[0]}:${link.a[1]}` : null);
    const bKey = (bCol && groupPosMap.has(bCol.id)) ? `g:${bCol.id}` : (posMap.has(link.b[0]) ? `n:${link.b[0]}:${link.b[1]}` : null);
    if (!aKey || !bKey) continue;
    if (scopeGid !== null && !directIds.has(link.a[0]) && !directIds.has(link.b[0]) && !aCol && !bCol) continue;
    visibleLinks.push({ link, aCol, bCol });
    if (!aCol && !bCol) singles.push(link);
    else {
      const k = [aKey, bKey].sort().join('--');
      if (!bundles.has(k)) bundles.set(k, []);
      bundles.get(k).push(link);
    }
  }

  const cablesSvg = [];
  const linkStroke = (link, isBundle = false) => {
    if (link.disabled) return `stroke="#c73e4d" stroke-width="${isBundle ? 2.4 : 1.7}" stroke-dasharray="5 4"`;
    if (linkUp(link)) return `stroke="#127e71" stroke-width="${isBundle ? 2.8 : 1.9}"`;
    return `stroke="#8aa0b0" stroke-width="${isBundle ? 2.4 : 1.4}" opacity=".88"`;
  };
  for (const link of singles) {
    const a = endpointGeom(link.a, link.b);
    const b = endpointGeom(link.b, link.a);
    if (!a || !b) continue;
    cablesSvg.push(`<path d="${curve(a, b)}" fill="none" ${linkStroke(link, false)}/>`);
  }
  for (const list of bundles.values()) {
    const rep = list[0];
    const a = endpointGeom(rep.a, rep.b);
    const b = endpointGeom(rep.b, rep.a);
    if (!a || !b) continue;
    const up = list.some((l) => linkUp(l));
    const allDis = list.every((l) => l.disabled);
    const style = allDis
      ? 'stroke="#c73e4d" stroke-width="2.6" stroke-dasharray="5 4"'
      : (up ? 'stroke="#127e71" stroke-width="2.9"' : 'stroke="#7e96a7" stroke-width="2.5"');
    cablesSvg.push(`<path d="${curve(a, b)}" fill="none" ${style}/>`);
    if (list.length > 1) {
      const mx = Math.round((a.x + b.x) / 2);
      const my = Math.round((a.y + b.y) / 2);
      cablesSvg.push(`<g transform="translate(${mx},${my})">
        <rect x="-15" y="-9" width="30" height="18" rx="7" fill="#0f2438" stroke="#294c68" stroke-width="1"/>
        <text x="0" y="3.5" text-anchor="middle" fill="#eef6fb" font-size="10" font-weight="700">×${list.length}</text>
      </g>`);
    }
  }

  // Карточки подкарт (блоками)
  const groupsSvg = [];
  for (const box of groupPosMap.values()) {
    const members = nodesInGroupTree(box.grp.id);
    const pwr = members.filter(hasPowerControls);
    const up = pwr.filter((n) => n.status === 'running').length;
    const issues = members.filter(hasIssue).length;
    const badgeFill = issues ? '#faebd7' : (up === pwr.length && pwr.length ? '#dff3eb' : '#dcebfa');
    const badgeColor = issues ? '#9a5712' : (up === pwr.length && pwr.length ? '#075d56' : '#1855a5');
    const badgeTxt = issues ? `⚠ ${issues} пробл.` : (pwr.length ? `${up}/${pwr.length} раб.` : `${members.length} устр.`);
    const previewMembers = members.slice(0, 4).map((m) => m.name).join(', ') + (members.length > 4 ? ` +${members.length - 4}` : '');
    groupsSvg.push(`<g transform="translate(${box.x},${box.y})">
      <rect width="${box.w}" height="${box.h}" rx="10" fill="#f5fbfa" stroke="${issues ? '#cf5c68' : '#7ea2b5'}" stroke-width="1.5"/>
      <rect width="${box.w}" height="4" rx="2" fill="${issues ? '#b52a38' : '#0e7c8a'}"/>
      <text x="12" y="24" fill="#102536" font-size="13" font-weight="750">📁 ${escapeText(atlasClip(box.grp.name, 22))}</text>
      <text x="12" y="40" fill="#516a7c" font-size="10.5">${escapeText(atlasClip(box.grp.comment || `${members.length} устройств`, 32))}</text>
      <line x1="10" y1="50" x2="${box.w - 10}" y2="50" stroke="#dce8ec" stroke-width="1"/>
      <text x="12" y="67" fill="#3a5468" font-size="10.5">${escapeText(atlasClip(previewMembers || 'Пустая подкарта', 33))}</text>
      <text x="12" y="94" fill="#516a7c" font-size="10.5" font-weight="600">Узлов: ${members.length}</text>
      <rect x="${box.w - 86}" y="79" width="74" height="20" rx="10" fill="${badgeFill}"/>
      <text x="${box.w - 49}" y="92.5" text-anchor="middle" fill="${badgeColor}" font-size="10" font-weight="700">${escapeText(badgeTxt)}</text>
    </g>`);
  }

  // Карточки устройств и Ghost-порталов
  const cardsSvg = [];
  for (const card of posMap.values()) {
    const accent = atlasTierColor(card.node);
    const stFill = atlasStatusColor(card.node);
    const fill = card.isGhost ? '#f1f7fb' : '#ffffff';
    const strokeAttr = card.isGhost ? 'stroke="#678ea3" stroke-width="1.3" stroke-dasharray="5 3"' : 'stroke="#a3b7c4" stroke-width="1.2"';
    const portRows = card.ports.map((port, idx) => {
      const ep = [card.node.id, port];
      const link = linkAt(ep);
      const peer = link && farPort(link, ep);
      const pNode = peer && nodeById(peer[0]);
      const pCol = pNode ? topCollapseOf(pNode) : null;
      const pText = (pCol && groupPosMap.has(pCol.id)) ? pCol.name : pNode?.name;
      const pBox = (pCol && groupPosMap.get(pCol.id)) || (pNode && posMap.get(pNode.id));
      const right = !pBox || pBox.x >= card.x - 26;
      const py = card.headerH + idx * 18;
      const pLabel = atlasClip(portName(card.node, port), 14);
      const peerShort = pText ? atlasClip(pText, 10) : '';
      return `<g transform="translate(0,${py})">
        <circle cx="${right ? card.w : 0}" cy="9" r="3" fill="${link ? (linkUp(link) ? '#148c7d' : '#7c95a6') : '#cfdce3'}" stroke="#fff" stroke-width="0.8"/>
        <text x="${right ? 10 : card.w - 10}" y="12.5" text-anchor="${right ? 'start' : 'end'}" fill="#2d475c" font-family="ui-monospace, Consolas, monospace" font-size="10">${escapeText(pLabel)}</text>
        ${peerShort ? `<text x="${right ? card.w - 9 : 9}" y="12.5" text-anchor="${right ? 'end' : 'start'}" fill="#5b768a" font-size="9.5" font-weight="600">${escapeText(peerShort)}</text>` : ''}
      </g>`;
    }).join('');

    cardsSvg.push(`<g transform="translate(${card.x},${card.y})">
      <rect width="${card.w}" height="${card.h}" rx="8" fill="${fill}" ${strokeAttr}/>
      <rect width="${card.w}" height="3.5" rx="1.5" fill="${card.isGhost ? '#638aa0' : accent}"/>
      <circle cx="${card.w - 13}" cy="16" r="4" fill="${stFill}"/>
      <text x="10" y="18" fill="#13293b" font-size="12" font-weight="750">${escapeText(atlasClip(card.node.name, 20))}</text>
      <text x="10" y="31" fill="#516a7c" font-size="9.8" font-weight="600">${escapeText(atlasClip(card.subTxt, 26))}</text>
      ${card.cmt ? `<text x="10" y="44" fill="#6a8193" font-size="9.2">${escapeText(atlasClip(card.cmt, 28))}</text>` : ''}
      <line x1="1" y1="${card.headerH - 2}" x2="${card.w - 1}" y2="${card.headerH - 2}" stroke="#e2ecf1" stroke-width="1"/>
      ${portRows}
    </g>`);
  }

  const notesSvg = [];
  if (scopeGid === null && (lab.notes || []).length) {
    const nColors = { yellow: ['#fffbe6', '#dfd39f', '#473d14'], blue: ['#ebf5ff', '#aac9eb', '#153c66'],
      green: ['#eafaf3', '#a6dbc4', '#114b37'], pink: ['#fdf0f4', '#e6b5c4', '#641c34'] };
    for (const nt of lab.notes) {
      const [bg, brd, fg] = nColors[nt.color] || nColors.yellow;
      const lines = nt.text.split('\n').slice(0, 6);
      const nh = Math.max(42, 16 + lines.length * 14);
      const nw = 190;
      boxCoords.push({ x1: nt.x, y1: nt.y, x2: nt.x + nw, y2: nt.y + nh });
      notesSvg.push(`<g transform="translate(${nt.x},${nt.y})">
        <rect width="${nw}" height="${nh}" rx="7" fill="${bg}" stroke="${brd}" stroke-width="1.2"/>
        ${lines.map((ln, idx) => `<text x="9" y="${17 + idx * 14}" fill="${fg}" font-size="10.5">${escapeText(atlasClip(ln, 30))}</text>`).join('')}
      </g>`);
    }
  }

  if (!boxCoords.length) {
    return { svg: '<p class="atlas-empty">На этой схеме пока нет устройств.</p>', visibleLinks };
  }
  const minX = Math.min(...boxCoords.map((b) => b.x1)) - 42;
  const minY = Math.min(...boxCoords.map((b) => b.y1)) - 32;
  const maxX = Math.max(...boxCoords.map((b) => b.x2)) + 42;
  const maxY = Math.max(...boxCoords.map((b) => b.y2)) + 32;
  const svg = `<svg viewBox="${minX} ${minY} ${Math.max(320, maxX - minX)} ${Math.max(180, maxY - minY)}" xmlns="http://www.w3.org/2000/svg" stroke="none" role="img">
    ${framesSvg.join('')}${notesSvg.join('')}${cablesSvg.join('')}${groupsSvg.join('')}${cardsSvg.join('')}
  </svg>`;
  return { svg, visibleLinks };
}

function renderAtlasNodeRow(node) {
  const kind = kindOf(node);
  const typeModel = kind === 'router' ? (modelOf(node) || 'CHR') : kinds[kind].label;
  const desc = commentOf(node) || '—';
  let net = '—';
  if (kind === 'router') {
    const img = node.image || node.effectiveImage || 'auto';
    net = `HTTP :${node.http} · WinBox :${node.winbox} · SSH :${node.ssh} (${img})`;
  } else if (kind === 'nat') {
    net = `DHCP ${node.subnet}, шлюз ${node.gateway}`;
  } else if (kind === 'pc') {
    net = node.network?.mode === 'static' ? `IPv4 ${node.network.address}` : 'IPv4 по DHCP';
  } else if (kind === 'switch') {
    net = `L2 коммутатор (${node.ports.length} портов)`;
  }
  const stCls = hasIssue(node) && node.status === 'running' ? 'warn' : node.status;
  return `<tr>
    <td><span class="status-dot ${stCls}" style="margin-right:5px"></span><strong>${escapeText(node.name)}</strong></td>
    <td>${escapeText(typeModel)}</td>
    <td>${escapeText(desc)}</td>
    <td><code>${escapeText(net)}</code></td>
  </tr>`;
}

function renderAtlasSheet(opts) {
  const { index, total, title, subtitle, scopeGid, expandMain, showDevices, showLinks, pageBreak } = opts;
  const spec = atlasScopeSpec(scopeGid, expandMain);
  const { svg, visibleLinks } = renderAtlasDiagramSvg(spec);
  const membersForTable = scopeGid === null && expandMain
    ? [...lab.nodes]
    : spec.directNodes;
  const anchorId = scopeGid ? `atlas-sheet-${scopeGid}` : 'atlas-sheet-root';
  const extNames = spec.ghosts.map((g) => `${g.node.name} (${[...g.ports].map((p) => portName(g.node, p)).join(', ')})`);

  const submapRows = (scopeGid === null && !expandMain && spec.collapsedGroups.length)
    ? `<div class="atlas-table-box" style="grid-column:1 / -1">
        <h3>Свёрнутые подкарты на схеме (${spec.collapsedGroups.length})</h3>
        <table class="atlas-table">
          <thead><tr><th>Подкарта</th><th>Описание</th><th>Устройства внутри</th><th>Состояние</th></tr></thead>
          <tbody>${spec.collapsedGroups.map((g) => {
            const mems = nodesInGroupTree(g.id);
            const pwr = mems.filter(hasPowerControls);
            const up = pwr.filter((n) => n.status === 'running').length;
            return `<tr>
              <td><strong>📁 ${escapeText(g.name)}</strong></td>
              <td>${escapeText(g.comment || '—')}</td>
              <td>${escapeText(mems.map((m) => m.name).join(', ') || 'Пусто')}</td>
              <td>${pwr.length ? `${up}/${pwr.length} CHR` : `${mems.length} устр.`}</td>
            </tr>`;
          }).join('')}</tbody>
        </table>
      </div>`
    : '';

  const devicesHtml = showDevices ? `<div class="atlas-table-box">
    <h3>Устройства на схеме (${membersForTable.length})</h3>
    ${membersForTable.length ? `<table class="atlas-table">
      <thead><tr><th>Устройство</th><th>Модель / Тип</th><th>Назначение / Описание</th><th>Сеть и доступы</th></tr></thead>
      <tbody>${membersForTable.map(renderAtlasNodeRow).join('')}</tbody>
    </table>` : '<p class="form-note">Нет устройств на этом уровне.</p>'}
  </div>` : '';

  const linksHtml = showLinks ? `<div class="atlas-table-box">
    <h3>Соединения (${visibleLinks.length})</h3>
    ${visibleLinks.length ? `<table class="atlas-table">
      <thead><tr><th>Порт A</th><th>Порт B</th><th>Статус</th></tr></thead>
      <tbody>${visibleLinks.map(({ link, aCol, bCol }) => {
        const isExt = Boolean(aCol || bCol || (scopeGid && (!spec.directIds.has(link.a[0]) || !spec.directIds.has(link.b[0]))));
        const st = link.disabled ? 'Разрыв' : (linkUp(link) ? 'Активен' : 'Остановлен');
        return `<tr>
          <td><code>${escapeText(portLabel(link.a))}</code></td>
          <td><code>${escapeText(portLabel(link.b))}</code></td>
          <td>${st}${isExt ? ' · <small>межуровневый</small>' : ''}</td>
        </tr>`;
      }).join('')}</tbody>
    </table>` : '<p class="form-note">Связи на этом уровне отсутствуют.</p>'}
  </div>` : '';

  return `<article class="atlas-sheet ${pageBreak ? 'atlas-page-break' : ''}" id="${escapeText(anchorId)}">
    <div class="atlas-sheet-head">
      <div>
        <h2>${escapeText(title)}</h2>
        <p>${escapeText(subtitle)}</p>
      </div>
      <div class="atlas-sheet-badges">
        <span class="atlas-sheet-num">Лист ${index} из ${total}</span>
        <button type="button" class="button light no-print" style="min-height:28px;padding:3px 9px;font-size:12px" data-atlas-open-group="${escapeText(scopeGid || '')}">Открыть на холсте ↗</button>
      </div>
    </div>
    <div class="atlas-diagram-wrap">
      ${svg}
      <div class="atlas-legend">
        <span><i style="background:#127e71"></i>Активный линк</span>
        <span><i style="background:#8aa0b0"></i>Линк выключен</span>
        <span><i style="border-top:2px dashed #c73e4d;height:0"></i>Link Down</span>
        <span><i style="border-top:2px dashed #678ea3;height:0"></i>Внешний портал (Ghost)</span>
      </div>
    </div>
    ${extNames.length ? `<p class="atlas-portals-note"><strong>Внешние связи (порталы):</strong> ${escapeText(extNames.join(' · '))}</p>` : ''}
    ${(submapRows || devicesHtml || linksHtml) ? `<div class="atlas-tables">${submapRows}${devicesHtml}${linksHtml}</div>` : ''}
  </article>`;
}

function applyAtlasPageStyle() {
  const orient = $('#atlas-orientation')?.value === 'portrait' ? 'portrait' : 'landscape';
  document.body.classList.toggle('atlas-portrait', orient === 'portrait');
  let styleEl = $('#atlas-page-style');
  if (!styleEl) {
    styleEl = document.createElement('style');
    styleEl.id = 'atlas-page-style';
    document.head.append(styleEl);
  }
  styleEl.textContent = `@page { size: A4 ${orient}; margin: 10mm; }`;
}

function renderPrintAtlas() {
  if (!atlasContent) return;
  applyAtlasPageStyle();
  const docTitle = $('#atlas-doc-title')?.value?.trim() || 'MikroTik Lab — Топология и схемы стенда';
  const docDesc = $('#atlas-doc-desc')?.value?.trim() || 'Автоматически сформированный атлас топологии, подкарт, интерфейсов и адресов доступа.';
  const showMain = $('#atlas-opt-main')?.checked ?? true;
  const showSubmaps = $('#atlas-opt-submaps')?.checked ?? true;
  const expandMain = $('#atlas-opt-expand-main')?.checked ?? false;
  const showDevices = $('#atlas-opt-devices')?.checked ?? true;
  const showLinks = $('#atlas-opt-links')?.checked ?? true;
  const usePageBreak = $('#atlas-opt-pagebreak')?.checked ?? true;

  const sheets = [];
  if (showMain) {
    sheets.push({
      id: 'atlas-sheet-root',
      title: 'Главная схема топологии',
      subtitle: expandMain ? 'Полное отображение всех устройств и рамок подкарт' : 'Обзорный уровень с блоками подкарт и агрегированными связями',
      scopeGid: null,
    });
  }
  if (showSubmaps) {
    for (const grp of (lab.groups || [])) {
      const chainLabel = groupChain(grp.id).map((g) => g.name).join(' › ');
      const memCount = nodesInGroupTree(grp.id).length;
      sheets.push({
        id: `atlas-sheet-${grp.id}`,
        title: `Подкарта: ${chainLabel}`,
        subtitle: grp.comment ? `${grp.comment} · устройств в ветке: ${memCount}` : `Устройств в ветке: ${memCount}`,
        scopeGid: grp.id,
      });
    }
  }

  const startables = startable();
  const runningChr = startables.filter((n) => n.status === 'running').length;
  const routersCount = lab.nodes.filter((n) => kindOf(n) === 'router').length;
  const pcsCount = lab.nodes.filter((n) => kindOf(n) === 'pc').length;
  const swNatCount = lab.nodes.length - routersCount - pcsCount;
  const modelCounts = new Map();
  for (const n of lab.nodes) {
    const k = kindOf(n) === 'router' ? (modelOf(n) || 'CHR') : kinds[kindOf(n)].label;
    modelCounts.set(k, (modelCounts.get(k) || 0) + 1);
  }
  const nowStr = new Intl.DateTimeFormat('ru', { dateStyle: 'medium', timeStyle: 'short' }).format(new Date());

  const summaryHtml = `<section class="atlas-summary">
    <div class="atlas-summary-head">
      <div>
        <h1>${escapeText(docTitle)}</h1>
        <p>${escapeText(docDesc)}</p>
      </div>
      <div class="atlas-meta">
        <div>Сформировано: ${escapeText(nowStr)}</div>
        <div>Сервер: <code>${escapeText(location.host)}</code></div>
      </div>
    </div>
    <div class="atlas-kpis">
      <div class="atlas-kpi"><strong>${lab.nodes.length}</strong><span>Всего устройств</span></div>
      <div class="atlas-kpi"><strong>${runningChr}/${startables.length}</strong><span>CHR / ПК работают</span></div>
      <div class="atlas-kpi"><strong>${routersCount}</strong><span>Маршрутизаторов / CRS</span></div>
      <div class="atlas-kpi"><strong>${pcsCount}</strong><span>Серверов / ПК</span></div>
      <div class="atlas-kpi"><strong>${swNatCount}</strong><span>SW / Облаков NAT</span></div>
      <div class="atlas-kpi"><strong>${(lab.groups || []).length}</strong><span>Подкарт</span></div>
      <div class="atlas-kpi"><strong>${lab.links.length}</strong><span>Кабельных связей</span></div>
    </div>
    <div class="model-chips">
      ${[...modelCounts.entries()].map(([m, c]) => `<span class="model-chip">${c}× ${escapeText(m)}</span>`).join('')}
    </div>
    ${sheets.length ? `<nav class="atlas-toc no-print"><span>Схемы (${sheets.length}):</span>${sheets.map((s, idx) => `<a href="#${escapeText(s.id)}">${idx + 1}. ${escapeText(s.title)}</a>`).join('')}</nav>` : ''}
  </section>`;

  const sheetsHtml = sheets.length
    ? sheets.map((s, idx) => renderAtlasSheet({
        index: idx + 1,
        total: sheets.length,
        title: `${idx + 1}. ${s.title}`,
        subtitle: s.subtitle,
        scopeGid: s.scopeGid,
        expandMain,
        showDevices,
        showLinks,
        pageBreak: usePageBreak && idx > 0,
      })).join('')
    : '<div class="atlas-sheet"><p class="atlas-empty">Включите «Главная» или «Подкарты» в верхней панели, чтобы отобразить схемы.</p></div>';

  atlasContent.innerHTML = summaryHtml + sheetsHtml;
}

function openPrintAtlas() {
  if (!atlasView) return;
  atlasOpen = true;
  document.body.classList.add('is-printing-atlas');
  atlasView.hidden = false;
  renderPrintAtlas();
}

function closePrintAtlas() {
  if (!atlasView) return;
  atlasOpen = false;
  atlasView.hidden = true;
  document.body.classList.remove('is-printing-atlas', 'atlas-portrait');
  window.setTimeout(sizeWorld, 40);
}

function downloadAtlasHtml() {
  if (!atlasContent) return;
  const docTitle = $('#atlas-doc-title')?.value?.trim() || 'MikroTik Lab — Топология';
  const orient = $('#atlas-orientation')?.value === 'portrait' ? 'portrait' : 'landscape';
  const clone = atlasContent.cloneNode(true);
  clone.querySelectorAll('.no-print').forEach((el) => el.remove());
  const html = `<!doctype html><html lang="ru"><head><meta charset="utf-8"><title>${escapeText(docTitle)}</title>
  <style>
    @page { size: A4 ${orient}; margin: 10mm; }
    * { box-sizing: border-box; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
    body { margin: 0; font-family: Inter, "Segoe UI", system-ui, sans-serif; background: #e8eff3; color: #16293b; padding: 18px; }
    .atlas-content { max-width: 1200px; margin: 0 auto; display: grid; gap: 18px; }
    .atlas-summary, .atlas-sheet { background: #fff; border: 1px solid #cbd8e0; border-radius: 10px; padding: 18px 22px; }
    .atlas-summary-head { display: flex; justify-content: space-between; border-bottom: 2px solid #087f72; padding-bottom: 10px; margin-bottom: 12px; gap: 12px; }
    .atlas-summary-head h1 { margin: 0 0 4px; font-size: 20px; } .atlas-summary-head p, .atlas-meta { margin: 0; font-size: 12px; color: #51687a; }
    .atlas-kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); gap: 8px; margin-bottom: 10px; }
    .atlas-kpi { background: #f6fafb; border: 1px solid #d9e5eb; border-radius: 7px; padding: 7px 10px; }
    .atlas-kpi strong { display: block; font-size: 17px; color: #0b6d62; } .atlas-kpi span { font-size: 11px; color: #51687a; }
    .model-chips { display: flex; flex-wrap: wrap; gap: 6px; }
    .model-chip { font-size: 11px; padding: 3px 8px; background: #eef4f7; border-radius: 99px; font-weight: 600; }
    .atlas-sheet-head { display: flex; justify-content: space-between; border-bottom: 1.5px solid #d5e2e8; padding-bottom: 8px; margin-bottom: 10px; }
    .atlas-sheet-head h2 { margin: 0 0 2px; font-size: 16px; } .atlas-sheet-head p { margin: 0; font-size: 12px; color: #506678; }
    .atlas-sheet-num { padding: 3px 9px; border-radius: 99px; background: #eef4f7; font-size: 11px; font-weight: 700; height: fit-content; }
    .atlas-diagram-wrap { border: 1px solid #d9e4ea; border-radius: 8px; padding: 8px; margin-bottom: 12px; background: #fcfefe; break-inside: avoid; }
    .atlas-diagram-wrap svg { width: 100%; height: auto; display: block; stroke: none; stroke-linecap: round; stroke-linejoin: round; }
    .atlas-table td:first-child { white-space: nowrap; }
    .atlas-legend { display: flex; flex-wrap: wrap; gap: 12px; margin-top: 7px; padding-top: 6px; border-top: 1px solid #e7eff3; font-size: 11px; color: #516678; }
    .atlas-legend span { display: inline-flex; align-items: center; gap: 5px; } .atlas-legend i { display: inline-block; width: 16px; height: 2px; }
    .atlas-portals-note { margin: 0 0 10px; padding: 7px 10px; border-radius: 6px; background: #f1f7fb; border: 1px dashed #93b3c7; font-size: 12px; }
    .atlas-tables { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 14px; }
    .atlas-table-box h3 { margin: 0 0 6px; font-size: 11.5px; text-transform: uppercase; color: #264156; }
    .atlas-table { width: 100%; border-collapse: collapse; font-size: 11px; }
    .atlas-table th, .atlas-table td { padding: 4px 6px; border-bottom: 1px solid #e3ecef; text-align: left; vertical-align: top; }
    .atlas-table th { background: #f2f7f9; }
    .atlas-table code { font-family: ui-monospace, Consolas, monospace; font-size: 10px; background: #f0f5f8; padding: 1px 4px; border-radius: 3px; }
    .status-dot { width: 7px; height: 7px; display: inline-block; border-radius: 100%; background: #9cabb8; }
    .status-dot.running { background: #169c6f; } .status-dot.warn { background: #d48215; } .status-dot.error { background: #c23947; }
    @media print { body { background: #fff; padding: 0; } .atlas-sheet.atlas-page-break { break-before: page; page-break-before: always; } }
  </style></head><body><div class="atlas-content">${clone.innerHTML}</div></body></html>`;
  const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `mikrotik-lab-schemas-${new Date().toISOString().slice(0, 10)}.html`;
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(a.href), 1500);
}

$('#print-atlas')?.addEventListener('click', openPrintAtlas);
$('#atlas-close')?.addEventListener('click', closePrintAtlas);
$('#atlas-print-btn')?.addEventListener('click', () => {
  applyAtlasPageStyle();
  window.print();
});
$('#atlas-download-html')?.addEventListener('click', downloadAtlasHtml);
for (const sel of ['#atlas-doc-title', '#atlas-doc-desc', '#atlas-opt-main', '#atlas-opt-submaps', '#atlas-opt-expand-main', '#atlas-opt-devices', '#atlas-opt-links', '#atlas-opt-pagebreak', '#atlas-orientation']) {
  $(sel)?.addEventListener(sel.includes('doc-') ? 'input' : 'change', () => {
    if (atlasOpen) renderPrintAtlas();
  });
}
atlasContent?.addEventListener('click', (event) => {
  const openBtn = event.target.closest('[data-atlas-open-group]');
  if (!openBtn) return;
  const gid = openBtn.dataset.atlasOpenGroup || null;
  closePrintAtlas();
  enterGroup(gid);
});
let autoOpenedForPrint = false;
window.addEventListener('beforeprint', () => {
  if (!atlasOpen) {
    autoOpenedForPrint = true;
    openPrintAtlas();
  }
});
window.addEventListener('afterprint', () => {
  if (autoOpenedForPrint) {
    autoOpenedForPrint = false;
    closePrintAtlas();
  }
});
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && atlasOpen && !document.querySelector('dialog[open]')) {
    closePrintAtlas();
  }
});

// ==================== Network audit, failover test & production export ====================

$('#group-target-mode')?.addEventListener('change', (event) => {
  const existing = event.target.value === 'existing';
  $('#group-existing-wrap').hidden = !existing;
  $('#group-create-fields').hidden = existing;
});

let prodExportText = '';

async function openProdExport(id, trigger) {
  if (trigger) trigger.disabled = true;
  try {
    const res = await api(`/api/nodes/${id}/export?mode=production`, 'GET', null, 70000);
    prodExportText = res.script;
    const sevLabel = { error: 'Критично', warn: 'Внимание', info: 'Инфо' };
    $('#prod-export-title').textContent = `Экспорт для железа: ${res.model}`;
    $('#prod-export-body').innerHTML = `
      ${res.changes.length ? `<div class="audit-issue-list">${res.changes.map((c) => `<div class="audit-item severity-ok">✓ ${escapeText(c)}</div>`).join('')}</div>` : ''}
      ${res.warnings.length ? `<h4>Предупреждения (${res.warnings.length})</h4><div class="audit-issue-list">${res.warnings.map((w) =>
        `<div class="audit-item severity-${w.severity === 'info' ? 'ok' : w.severity}"><span><strong>${sevLabel[w.severity] || w.severity}:</strong> ${escapeText(w.message)}<br><code>${escapeText(w.line.slice(0, 160))}</code></span></div>`).join('')}</div>` : '<p class="form-note">Предупреждений нет.</p>'}
      <textarea class="mcp-snippet" readonly rows="16" spellcheck="false">${escapeText(res.script)}</textarea>`;
    const dl = $('#prod-export-download');
    dl.href = URL.createObjectURL(new Blob([res.script], { type: 'text/plain;charset=utf-8' }));
    dl.download = res.filename;
    $('#prod-export-dialog').showModal();
  } catch (error) {
    notify(error.message);
  } finally {
    if (trigger) trigger.disabled = false;
  }
}
$('#prod-export-copy')?.addEventListener('click', () => { void copyText(prodExportText, '.rsc скопирован'); });

function renderAuditReport(rep) {
  const s = rep.summary;
  const sevCls = (x) => (x === 'ok' ? 'ok' : x === 'warn' ? 'warn' : 'error');
  const items = [];
  for (const r of rep.routerIssues) items.push(`<div class="audit-item severity-warn"><span><strong>${escapeText(r.name)}</strong>: ${escapeText(r.message)}</span></div>`);
  for (const l of rep.linkAudits) items.push(`<div class="audit-item severity-${l.severity}"><span><strong>${escapeText(l.a)} ↔ ${escapeText(l.b)}</strong><br>${escapeText(l.detail)}</span><button type="button" class="button light submap-btn" data-audit-link="${escapeText(l.linkId)}">Показать</button></div>`);
  for (const b of rep.bondIssues) items.push(`<div class="audit-item severity-${b.severity}"><span><strong>${escapeText(b.router)}</strong>: ${escapeText(b.detail)}</span></div>`);
  for (const g of rep.vrrpGroups) items.push(`<div class="audit-item severity-${sevCls(g.status)}"><span><strong>${escapeText(g.key)}</strong>: ${escapeText(g.detail)}<br><small>${g.members.map((m) => `${escapeText(m.router)}=${m.role}`).join(' · ')}</small></span></div>`);
  for (const r of rep.routingIssues) items.push(`<div class="audit-item severity-error"><span><strong>${r.proto} ${escapeText(r.router)}</strong> → ${escapeText(String(r.peer))}: ${escapeText(r.detail)}</span></div>`);
  const pcs = lab.nodes.filter((n) => kindOf(n) === 'pc' && n.status === 'running');
  const linkOpts = lab.links.filter((l) => !l.disabled).map((l) => `<option value="${escapeText(l.id)}">${escapeText(portLabel(l.a))} ↔ ${escapeText(portLabel(l.b))}</option>`).join('');
  $('#audit-body').innerHTML = `
    <div class="overview-grid">
      <div class="stat-card ${s.issuesCount ? 'err' : 'ok'}"><strong>${s.issuesCount}</strong><span>проблем</span></div>
      <div class="stat-card"><strong>${s.routersChecked}/${s.routersTotal}</strong><span>роутеров проверено</span></div>
      <div class="stat-card"><strong>${s.vrrpOk}/${s.vrrpTotal}</strong><span>VRRP OK</span></div>
      <div class="stat-card ${s.vlanMismatches ? 'err' : ''}"><strong>${s.vlanMismatches}</strong><span>VLAN-расхождений</span></div>
    </div>
    <div class="audit-issue-list" style="margin-top:12px">${items.join('') || '<div class="audit-item severity-ok">Нет данных (запустите роутеры)</div>'}</div>
    <div class="failover-box" style="margin-top:14px">
      <strong>Failover-тест связности</strong>
      <div class="failover-controls">
        <label>Тестовый ПК<select id="fo-pc">${pcs.map((p) => `<option value="${p.id}">${escapeText(p.name)}</option>`).join('')}</select></label>
        <label>Цель (ping)<input id="fo-target" value="8.8.8.8"></label>
        <label>Кабель для обрыва<select id="fo-link"><option value="">— без обрыва (только baseline) —</option>${linkOpts}</select></label>
        <button type="button" id="fo-run" class="button confirm" ${pcs.length ? '' : 'disabled'}>Запустить</button>
      </div>
      <pre id="fo-result" class="cli-output" hidden></pre>
    </div>`;
}

async function runAudit() {
  const btn = $('#audit-refresh');
  btn.disabled = true;
  $('#audit-body').innerHTML = '<p class="form-note">Опрос роутеров по REST API…</p>';
  try {
    auditReport = await api('/api/lab/audit', 'POST', {}, 60000);
    auditMismatchLinkIds = new Set(auditReport.linkAudits.filter((l) => l.severity === 'error').map((l) => l.linkId));
    renderAuditReport(auditReport);
    renderCanvas();
  } catch (error) {
    $('#audit-body').innerHTML = `<p class="failure">${escapeText(error.message)}</p>`;
  } finally {
    btn.disabled = false;
  }
}

$('#audit-button')?.addEventListener('click', () => { $('#audit-dialog').showModal(); void runAudit(); });
$('#audit-refresh')?.addEventListener('click', () => { void runAudit(); });
$('#audit-dialog')?.addEventListener('close', () => { auditMismatchLinkIds = new Set(); renderCanvas(); });
$('#audit-body')?.addEventListener('click', async (event) => {
  const showBtn = event.target.closest('[data-audit-link]');
  if (showBtn) {
    $('#audit-dialog').close();
    select('link', showBtn.dataset.auditLink);
    return;
  }
  const run = event.target.closest('#fo-run');
  if (!run) return;
  run.disabled = true;
  const out = $('#fo-result');
  out.hidden = false;
  out.textContent = 'Выполняется (ping → обрыв кабеля → ping → восстановление → ping)…';
  try {
    const res = await api('/api/lab/failover-test', 'POST', {
      pcId: Number($('#fo-pc').value), target: $('#fo-target').value, linkId: $('#fo-link').value || null,
    }, 90000);
    const mark = (p) => (p ? (p.ok ? '✓ OK' : '✗ FAIL') : '—');
    out.textContent = `${res.ok ? 'ТЕСТ ПРОЙДЕН' : 'ТЕСТ НЕ ПРОЙДЕН'}\nПК: ${res.pcName} → ${res.target}\nBaseline: ${mark(res.baseline)}\n` +
      (res.linkLabel ? `Обрыв ${res.linkLabel}: ${mark(res.duringOutage)}\nПосле восстановления: ${mark(res.recovered)}\n` : '');
  } catch (error) {
    out.textContent = `Ошибка: ${error.message}`;
  } finally {
    run.disabled = false;
  }
});

// ==================== VLAN X-Ray, Audit Auto-Fix, Snapshots, Config Diff, Notes & Undo ====================

function refreshVlanXraySelect() {
  const sel = $('#vlan-xray-select');
  if (!sel) return;
  const cur = sel.value;
  const vlans = Object.keys(auditReport?.vlanXray || {}).sort((a, b) => Number(a) - Number(b));
  sel.innerHTML = `<option value="">VLAN: все</option>` +
    vlans.map((v) => `<option value="${escapeText(v)}" ${cur === v ? 'selected' : ''}>VLAN ${escapeText(v)}</option>`).join('');
  sel.classList.toggle('is-active', Boolean(sel.value));
}

$('#vlan-xray-select')?.addEventListener('change', (event) => {
  vlanXrayId = event.target.value;
  event.target.classList.toggle('is-active', Boolean(vlanXrayId));
  renderCables();
});

// Extend audit rendering to include VLAN Auto-Fix buttons + refresh X-Ray selector
const _origRenderAudit = renderAuditReport;
renderAuditReport = function (rep) {
  _origRenderAudit(rep);
  refreshVlanXraySelect();
  for (const row of $('#audit-body').querySelectorAll('[data-audit-link]')) {
    const lid = row.dataset.auditLink;
    const item = rep.linkAudits.find((l) => l.linkId === lid);
    if (item?.fixes?.length) {
      const fixBtn = document.createElement('button');
      fixBtn.type = 'button';
      fixBtn.className = 'button confirm submap-btn';
      fixBtn.dataset.auditFix = lid;
      fixBtn.textContent = 'Исправить VLAN';
      row.before(fixBtn);
    }
  }
};

$('#audit-body')?.addEventListener('click', async (event) => {
  const fixBtn = event.target.closest('[data-audit-fix]');
  if (!fixBtn) return;
  fixBtn.disabled = true;
  try {
    const res = await api('/api/lab/audit/fix', 'POST', { linkId: fixBtn.dataset.auditFix }, 30000);
    notify(`Применено: ${res.applied.join(', ')}`);
    await runAudit();
  } catch (err) {
    notify(err.message);
    fixBtn.disabled = false;
  }
});

// Disk snapshots (.qcow2) inside Router Inspector
$('#details').addEventListener('click', async (event) => {
  const refBtn = event.target.closest('[data-snap-refresh]');
  const creBtn = event.target.closest('[data-snap-create]');
  const appBtn = event.target.closest('[data-snap-apply]');
  const delBtn = event.target.closest('[data-snap-del]');
  if (!refBtn && !creBtn && !appBtn && !delBtn) return;
  const slot = Number((refBtn || creBtn || appBtn || delBtn).dataset[
    refBtn ? 'snapRefresh' : creBtn ? 'snapCreate' : appBtn ? 'snapApply' : 'snapDel'
  ]);
  try {
    if (refBtn) {
      nodeSnapsState.set(slot, await api(`/api/nodes/${slot}/snapshots`));
    } else if (creBtn) {
      const tag = $('#details').querySelector('.snap-name-in')?.value?.trim() || `snap-${Date.now().toString().slice(-4)}`;
      creBtn.disabled = true;
      nodeSnapsState.set(slot, await api(`/api/nodes/${slot}/snapshots`, 'POST', { action: 'create', name: tag }, 25000));
      notify(`Снимок «${tag}» создан`);
    } else if (appBtn) {
      appBtn.disabled = true;
      nodeSnapsState.set(slot, await api(`/api/nodes/${slot}/snapshots`, 'POST', { action: 'apply', name: appBtn.dataset.snapTag }, 25000));
      notify(`Откат к снимку «${appBtn.dataset.snapTag}» выполнен`);
    } else if (delBtn) {
      delBtn.disabled = true;
      nodeSnapsState.set(slot, await api(`/api/nodes/${slot}/snapshots`, 'POST', { action: 'delete', name: delBtn.dataset.snapTag }, 25000));
    }
    renderDetails();
  } catch (err) {
    notify(err.message);
    renderDetails();
  }
});

// Config Diff Modal
$('#diff-button')?.addEventListener('click', () => {
  const running = lab.nodes.filter((n) => kindOf(n) === 'router' && n.status === 'running');
  if (running.length < 2) {
    notify('Запустите минимум два роутера CHR для сравнения конфигураций');
    return;
  }
  const opts = running.map((r) => `<option value="${r.id}">${escapeText(r.name)} (${escapeText(modelOf(r) || 'CHR')})</option>`).join('');
  $('#diff-a').innerHTML = opts;
  $('#diff-b').innerHTML = opts;
  if (running.length >= 2) $('#diff-b').value = String(running[1].id);
  $('#diff-body').innerHTML = '<p class="form-note">Выберите два роутера и нажмите «Сравнить».</p>';
  $('#diff-dialog').showModal();
});

$('#diff-run')?.addEventListener('click', async () => {
  const a = $('#diff-a').value;
  const b = $('#diff-b').value;
  const btn = $('#diff-run');
  btn.disabled = true;
  $('#diff-body').innerHTML = '<p class="form-note">Экспорт и сравнение конфигураций…</p>';
  try {
    const res = await api(`/api/lab/diff?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`, 'GET', null, 70000);
    if (res.identical) {
      $('#diff-body').innerHTML = `<div class="audit-item severity-ok">Конфигурации <strong>${escapeText(res.aName)}</strong> и <strong>${escapeText(res.bName)}</strong> идентичны.</div>`;
    } else {
      const html = res.lines.map((line) => {
        const cls = line.startsWith('+') && !line.startsWith('+++') ? 'diff-add'
          : (line.startsWith('-') && !line.startsWith('---') ? 'diff-del'
          : (line.startsWith('@@') ? 'diff-hunk' : ''));
        return `<div class="diff-line ${cls}">${escapeText(line)}</div>`;
      }).join('');
      $('#diff-body').innerHTML = `<div class="diff-view">${html}</div>`;
    }
  } catch (err) {
    $('#diff-body').innerHTML = `<p class="failure">${escapeText(err.message)}</p>`;
  } finally {
    btn.disabled = false;
  }
});

// Canvas Sticky Notes
let noteDialogState = null;
$('#add-note')?.addEventListener('click', () => {
  if (currentGroupId) enterGroup(null);
  const rect = viewport.getBoundingClientRect();
  const pt = canvasPoint(rect.left + rect.width * .45, rect.top + rect.height * .38);
  noteDialogState = { mode: 'create', x: coordinate(pt.x), y: coordinate(pt.y) };
  $('#note-dialog-title').textContent = 'Новая заметка на схеме';
  $('#note-text-input').value = '';
  $('#note-color-input').value = 'yellow';
  $('#note-dialog-error').hidden = true;
  $('#note-dialog').showModal();
  $('#note-text-input').focus();
});

$('#cancel-note')?.addEventListener('click', () => $('#note-dialog').close());

$('#note-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!noteDialogState) return;
  const text = $('#note-text-input').value.trim();
  const color = $('#note-color-input').value;
  $('#note-dialog-error').hidden = true;
  $('#save-note').disabled = true;
  try {
    if (noteDialogState.mode === 'edit') {
      await change(`/api/notes/${encodeURIComponent(noteDialogState.nid)}`, 'PATCH', { text, color }, false);
    } else {
      await change('/api/notes', 'POST', { text, color, x: noteDialogState.x, y: noteDialogState.y }, false);
    }
    $('#note-dialog').close();
  } catch (err) {
    $('#note-dialog-error').textContent = err.message;
    $('#note-dialog-error').hidden = false;
  } finally {
    $('#save-note').disabled = false;
  }
});

viewport.addEventListener('click', (event) => {
  const editNote = event.target.closest('[data-edit-note]');
  if (editNote) {
    const nt = (lab.notes || []).find((n) => n.id === editNote.dataset.editNote);
    if (!nt) return;
    noteDialogState = { mode: 'edit', nid: nt.id };
    $('#note-dialog-title').textContent = 'Изменить заметку';
    $('#note-text-input').value = nt.text;
    $('#note-color-input').value = nt.color || 'yellow';
    $('#note-dialog-error').hidden = true;
    $('#note-dialog').showModal();
    return;
  }
  const delNote = event.target.closest('[data-del-note]');
  if (delNote) {
    void change(`/api/notes/${encodeURIComponent(delNote.dataset.delNote)}`, 'DELETE').catch(() => {});
  }
});

// Cmd/Ctrl+Z Undo for recent moves and unlinks
document.addEventListener('keydown', (event) => {
  if ((event.ctrlKey || event.metaKey) && !event.shiftKey && event.key.toLowerCase() === 'z'
      && !event.target.closest('input, textarea, select, [contenteditable]')) {
    const act = undoStack.pop();
    if (!act) return;
    event.preventDefault();
    if (act.type === 'positions') {
      void change('/api/nodes/positions', 'PATCH', { positions: act.positions })
        .then(() => notify('Отменено перемещение')).catch(() => {});
    } else if (act.type === 'relink') {
      void change('/api/links', 'POST', { a: act.a, b: act.b })
        .then(() => notify('Кабель восстановлен')).catch(() => {});
    }
  }
});

// ======================== NetForge Design Mode & CAD Tools ========================
$('#mode-lab-btn')?.addEventListener('click', () => {
  uiMode = 'lab';
  uiModeLockUntil = Date.now() + 4000;
  syncUiModeClasses();
  render();
  void change('/api/lab/mode', 'PATCH', { uiMode: 'lab' }, false).catch(() => {});
});
$('#mode-design-btn')?.addEventListener('click', () => {
  uiMode = 'design';
  uiModeLockUntil = Date.now() + 4000;
  syncUiModeClasses();
  render();
  void change('/api/lab/mode', 'PATCH', { uiMode: 'design' }, false).catch(() => {});
});

$('#layer-switch')?.addEventListener('click', (event) => {
  const btn = event.target.closest('[data-layer]');
  if (!btn) return;
  activeLayer = btn.dataset.layer;
  for (const b of $('#layer-switch').querySelectorAll('.layer-btn')) {
    b.classList.toggle('is-active', b === btn);
  }
  render();
});

$('#palette-vendor-tabs')?.addEventListener('click', (event) => {
  const btn = event.target.closest('[data-vendor]');
  if (!btn) return;
  paletteVendor = btn.dataset.vendor || 'all';
  for (const b of $('#palette-vendor-tabs').querySelectorAll('.vendor-tab')) {
    b.classList.toggle('is-active', b === btn);
  }
  renderModelPalette();
});

// Inspector design handlers (Save CAD passport, PortPlan, CLI Generator, Link Meta)
$('#inspector')?.addEventListener('click', (event) => {
  const saveCad = event.target.closest('[data-save-cad]');
  if (saveCad) {
    const nid = Number(saveCad.dataset.saveCad);
    const mgmtIp = $('#cad-mgmt-ip')?.value.trim() || '';
    const ruRaw = $('#cad-rack-unit')?.value.trim() || '';
    const payload = { mgmtIp };
    payload.rackUnit = ruRaw ? Number(ruRaw) : null;
    void change(`/api/nodes/${nid}/settings`, 'PATCH', payload).then(() => notify('Паспорт сохранён')).catch(() => {});
    return;
  }
  const ppBtn = event.target.closest('[data-open-portplan]');
  if (ppBtn) {
    void openPortPlanDialog(Number(ppBtn.dataset.openPortplan));
    return;
  }
  const cliBtn = event.target.closest('[data-open-cligen]');
  if (cliBtn) {
    void openCliGenDialog(Number(cliBtn.dataset.openCligen));
    return;
  }
  const linkMetaBtn = event.target.closest('[data-edit-link-meta]');
  if (linkMetaBtn) {
    openLinkEditDialog(linkMetaBtn.dataset.editLinkMeta);
  }
});

let editingLinkMetaId = null;
function openLinkEditDialog(linkId) {
  const link = lab.links.find((l) => l.id === linkId);
  if (!link) return;
  editingLinkMetaId = linkId;
  $('#link-edit-endpoints').textContent = `${portLabel(link.a)} ↔ ${portLabel(link.b)}`;
  $('#link-media-input').value = link.media || 'auto';
  $('#link-speed-input').value = link.speedMbps ? String(link.speedMbps) : '';
  $('#link-label-input').value = link.label || '';
  $('#link-length-input').value = link.lengthM ?? '';
  $('#link-lag-input').value = link.lag || '';
  $('#link-vlans-input').value = link.vlans || '';
  $('#link-edit-error').hidden = true;
  $('#link-edit-dialog').showModal();
}

$('#cancel-link-edit')?.addEventListener('click', () => $('#link-edit-dialog').close());
$('#link-edit-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!editingLinkMetaId) return;
  const errEl = $('#link-edit-error');
  errEl.hidden = true;
  const payload = {
    media: $('#link-media-input').value,
    speedMbps: $('#link-speed-input').value ? Number($('#link-speed-input').value) : null,
    label: $('#link-label-input').value.trim() || null,
    lengthM: $('#link-length-input').value ? Number($('#link-length-input').value) : null,
    lag: $('#link-lag-input').value.trim() || null,
    vlans: $('#link-vlans-input').value.trim() || null,
  };
  try {
    await change(`/api/links/${encodeURIComponent(editingLinkMetaId)}`, 'PATCH', payload, false);
    $('#link-edit-dialog').close();
    notify('Параметры кабеля обновлены');
  } catch (err) {
    errEl.textContent = err.message;
    errEl.hidden = false;
  }
});

// BOM Dialog
let bomData = null;
let bomActiveTab = 'equipment';
async function openBomDialog() {
  const dialog = $('#bom-dialog');
  $('#bom-body').innerHTML = '<p class="form-note">Расчёт спецификации…</p>';
  dialog.showModal();
  try {
    bomData = await api('/api/design/bom');
    renderBomTab();
  } catch (err) {
    $('#bom-body').innerHTML = `<p class="failure">${escapeText(err.message)}</p>`;
  }
}

function renderBomTab() {
  if (!bomData) return;
  const body = $('#bom-body');
  const tot = bomData.totals || {};
  const headerBar = `<div class="drc-summary">
    <span class="drc-pill">Устройств: ${tot.devices || 0}</span>
    <span class="drc-pill">Кабелей: ${tot.links || 0}</span>
    <span class="drc-pill">Высота: ${tot.rackUnits || 0}U</span>
    <span class="drc-pill">Мощность: ${tot.powerWatts || 0} Вт</span>
    <span class="drc-pill ok">PoE-бюджет: ${tot.poeBudgetWatts || 0} Вт</span>
  </div>`;
  if (bomActiveTab === 'equipment') {
    body.innerHTML = headerBar + `<table class="design-table">
      <thead><tr><th>Вендор</th><th>Модель</th><th>Кол-во</th><th>Порты (зан./всего)</th><th>Высота</th><th>Мощность</th><th>Устройства</th></tr></thead>
      <tbody>${(bomData.equipment || []).map((e) => `<tr>
        <td><span class="vendor-badge v-${escapeText(e.vendor)}">${escapeText(e.vendor)}</span></td>
        <td><strong>${escapeText(e.label)}</strong></td>
        <td>${e.qty}</td>
        <td>${e.usedPorts} / ${e.totalPorts}</td>
        <td>${e.totalRackUnits ? `${e.totalRackUnits}U` : '—'}</td>
        <td>${e.powerWattsTotal} Вт</td>
        <td><small>${escapeText(e.nodes.join(', '))}</small></td>
      </tr>`).join('')}</tbody></table>`;
  } else if (bomActiveTab === 'transceivers') {
    const rows = bomData.transceiversAndCables || [];
    body.innerHTML = headerBar + (rows.length
      ? `<table class="design-table"><thead><tr><th>Позиция (трансивер / патч-корд / DAC)</th><th>Кол-во</th></tr></thead>
         <tbody>${rows.map((r) => `<tr><td>${escapeText(r.item)}</td><td><strong>${r.qty}</strong></td></tr>`).join('')}</tbody></table>`
      : '<p class="form-note">Нет активных кабельных соединений для подбора трансиверов.</p>');
  } else if (bomActiveTab === 'cables') {
    const rows = bomData.cableSchedule || [];
    body.innerHTML = headerBar + `<table class="design-table">
      <thead><tr><th>Маркировка</th><th>Шкаф А</th><th>Порт А</th><th>Шкаф Б</th><th>Порт Б</th><th>Среда</th><th>Скорость</th><th>Длина</th><th>LAG / VLAN</th></tr></thead>
      <tbody>${rows.map((r) => `<tr>
        <td><code>${escapeText(r.label)}</code></td>
        <td>${escapeText(r.groupA)}</td>
        <td><strong>${escapeText(r.nodeA)}</strong>:${escapeText(r.portA)}</td>
        <td>${escapeText(r.groupB)}</td>
        <td><strong>${escapeText(r.nodeB)}</strong>:${escapeText(r.portB)}</td>
        <td>${escapeText(r.media)}</td>
        <td>${r.speedMbps >= 1000 ? `${r.speedMbps / 1000}G` : `${r.speedMbps}M`}</td>
        <td>${r.lengthM} м</td>
        <td>${escapeText([r.lag, r.vlans].filter(Boolean).join(' · ') || '—')}</td>
      </tr>`).join('')}</tbody></table>`;
  } else {
    const rows = bomData.ipVlanPlan || [];
    body.innerHTML = headerBar + (rows.length
      ? `<table class="design-table"><thead><tr><th>Устройство</th><th>Шкаф / Подкарта</th><th>Mgmt IP</th><th>Mgmt VLAN</th><th>VLANs</th></tr></thead>
         <tbody>${rows.map((r) => `<tr>
           <td><strong>${escapeText(r.name)}</strong></td>
           <td>${escapeText(r.group)}</td>
           <td><code>${escapeText(r.mgmtIp || '—')}</code></td>
           <td>${r.mgmtVlan || '—'}</td>
           <td>${escapeText((r.vlans || []).map((v) => `${v.id}${v.name ? ` (${v.name})` : ''}`).join(', ') || '—')}</td>
         </tr>`).join('')}</tbody></table>`
      : '<p class="form-note">Заполните Mgmt IP или VLAN в паспорте устройств, чтобы сформировать IP/VLAN план.</p>');
  }
}

$('#bom-button')?.addEventListener('click', () => { void openBomDialog(); });
$('#bom-tabs')?.addEventListener('click', (event) => {
  const btn = event.target.closest('[data-bom-tab]');
  if (!btn) return;
  bomActiveTab = btn.dataset.bomTab;
  for (const b of $('#bom-tabs').querySelectorAll('.subtab')) b.classList.toggle('is-active', b === btn);
  renderBomTab();
});

// DRC Dialog
async function openDrcDialog() {
  const dialog = $('#drc-dialog');
  $('#drc-body').innerHTML = '<p class="form-note">Проверка проекта…</p>';
  if (!dialog.open) dialog.showModal();
  try {
    const rep = await api('/api/design/audit');
    const s = rep.summary || {};
    const pills = `<div class="drc-summary">
      <span class="drc-pill err">Ошибок: ${s.errors || 0}</span>
      <span class="drc-pill warn">Предупреждений: ${s.warnings || 0}</span>
      <span class="drc-pill">Замечаний: ${s.infos || 0}</span>
      ${!s.total ? '<span class="drc-pill ok">Проект чист: замечаний не найдено</span>' : ''}
    </div>`;
    const list = (rep.findings || []).map((f) => `<div class="drc-card sev-${escapeText(f.severity)}">
      <strong>${escapeText(f.title)}</strong>
      <p class="form-note" style="margin:3px 0 0">${escapeText(f.detail)}</p>
    </div>`).join('');
    $('#drc-body').innerHTML = pills + (list || '<p class="form-note">Все физические интерфейсы, PoE-бюджеты и стойки согласованы.</p>');
  } catch (err) {
    $('#drc-body').innerHTML = `<p class="failure">${escapeText(err.message)}</p>`;
  }
}
$('#drc-button')?.addEventListener('click', () => { void openDrcDialog(); });
$('#drc-refresh')?.addEventListener('click', () => { void openDrcDialog(); });

// Rack 42U Elevation Dialog
function openRackDialog() {
  const dialog = $('#rack-dialog');
  const select = $('#rack-group-select');
  const groups = lab.groups || [];
  if (!groups.length) {
    select.replaceChildren(new Option('Корень (все стоечные устройства)', '__root__'));
  } else {
    const opts = groups.map((g) => new Option(`${g.name} (${g.rackUnits || 42}U)`, g.id));
    opts.push(new Option('Вне шкафов (Корень)', '__root__'));
    select.replaceChildren(...opts);
  }
  renderRackCabinet();
  if (!dialog.open) dialog.showModal();
}

function renderRackCabinet() {
  const gid = $('#rack-group-select').value;
  const grp = (lab.groups || []).find((g) => g.id === gid);
  const capU = grp?.rackUnits || 42;
  const members = lab.nodes.filter((n) => (gid === '__root__' ? !n.groupId : n.groupId === gid));
  const slotMap = new Map();
  const unplaced = [];
  let nextAutoTop = capU;
  for (const m of members) {
    const prof = modelById(m.model) || m.modelInfo || {};
    const hw = prof.hardware || {};
    const u = hw.rackUnits ?? (['router', 'switch', 'device'].includes(kindOf(m)) ? 1 : 0);
    if (u <= 0) continue;
    let startU = m.rackUnit;
    if (!startU) {
      while (nextAutoTop - u + 1 >= 1 && [...Array(u)].some((_, i) => slotMap.has(nextAutoTop - i))) nextAutoTop -= 1;
      startU = Math.max(1, nextAutoTop - u + 1);
    }
    if (startU < 1 || startU + u - 1 > capU) {
      unplaced.push(m);
      continue;
    }
    for (let i = 0; i < u; i += 1) {
      slotMap.set(startU + i, { node: m, hw, isHead: i === u - 1 });
    }
  }
  let usedU = 0;
  let totalW = 0;
  let upsW = 0;
  for (const m of members) {
    const hw = (modelById(m.model) || m.modelInfo || {}).hardware || {};
    usedU += hw.rackUnits || 0;
    const pw = hw.powerWatts || 0;
    if (pw < 0) upsW += Math.abs(pw);
    else totalW += pw;
  }
  let rowsHtml = '';
  for (let u = capU; u >= 1; u -= 1) {
    const item = slotMap.get(u);
    if (item) {
      const roleCls = item.hw.role === 'ups' ? 'is-ups' : (item.hw.role === 'patch-panel' ? 'is-patch' : 'is-filled');
      const label = item.isHead ? `${escapeText(item.node.name)} <small style="opacity:.8">(${escapeText(item.node.model || kindOf(item.node))})</small>` : `↳ ${escapeText(item.node.name)}`;
      const right = item.isHead ? `<small>${escapeText(item.node.mgmtIp || `${item.node.ports.length}п`)}</small>` : '';
      rowsHtml += `<div class="rack-u-num">${u}U</div><div class="rack-u-slot ${roleCls}"><span>${label}</span>${right}</div>`;
    } else {
      rowsHtml += `<div class="rack-u-num">${u}U</div><div class="rack-u-slot is-empty">Свободно</div>`;
    }
  }
  $('#rack-body').innerHTML = `<div class="drc-summary">
    <span class="drc-pill">Занято: ${usedU} / ${capU}U</span>
    <span class="drc-pill">Потребление: ${totalW} Вт</span>
    ${upsW ? `<span class="drc-pill ok">ИБП: ${upsW} Вт</span>` : ''}
  </div>
  ${unplaced.length ? `<p class="form-error">Не поместились: ${escapeText(unplaced.map((n) => n.name).join(', '))}</p>` : ''}
  <div class="rack-cabinet">${rowsHtml}</div>`;
}
$('#rack-button')?.addEventListener('click', () => openRackDialog());
$('#rack-group-select')?.addEventListener('change', () => renderRackCabinet());

// Port Plan Matrix Dialog
let portPlanNodeId = null;
async function openPortPlanDialog(nodeId) {
  const node = nodeById(nodeId);
  if (!node) return;
  portPlanNodeId = nodeId;
  $('#portplan-title').textContent = `${node.name} · Матрица портов и VLAN`;
  const plan = node.portPlan || {};
  const rows = node.ports.map((p) => {
    const pe = plan[String(p)] || {};
    const link = linkAt([node.id, p]);
    const peer = link && farPort(link, [node.id, p]);
    const peerTxt = peer ? portLabel(peer) : 'Свободен';
    const mode = pe.mode || 'access';
    return `<tr data-pp-port="${p}">
      <td><code>${escapeText(portName(node, p))}</code></td>
      <td><small>${escapeText(peerTxt)}</small></td>
      <td><select class="pp-mode">
        <option value="access" ${mode === 'access' ? 'selected' : ''}>Access</option>
        <option value="trunk" ${mode === 'trunk' ? 'selected' : ''}>Trunk</option>
        <option value="lacp" ${mode === 'lacp' ? 'selected' : ''}>LACP</option>
        <option value="routed" ${mode === 'routed' ? 'selected' : ''}>Routed</option>
      </select></td>
      <td><input class="pp-pvid" type="number" min="1" max="4094" value="${pe.pvid || ''}" placeholder="1"></td>
      <td><input class="pp-vlans" value="${escapeText((pe.vlans || []).join(','))}" placeholder="10,20,99"></td>
      <td><input class="pp-lag" value="${escapeText(pe.lag || '')}" placeholder="Po1"></td>
      <td><input class="pp-desc" value="${escapeText(pe.desc || '')}" placeholder="Комментарий"></td>
    </tr>`;
  }).join('');
  $('#portplan-body').innerHTML = `<table class="design-table">
    <thead><tr><th>Порт</th><th>Сосед</th><th>Режим</th><th>PVID</th><th>Tagged VLANs</th><th>LAG</th><th>Описание</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
  $('#portplan-dialog').showModal();
}

$('#portplan-save')?.addEventListener('click', async () => {
  if (!portPlanNodeId) return;
  const plan = {};
  for (const row of $('#portplan-body').querySelectorAll('tr[data-pp-port]')) {
    const p = row.dataset.ppPort;
    const mode = row.querySelector('.pp-mode').value;
    const pvidVal = row.querySelector('.pp-pvid').value.trim();
    const vlansVal = row.querySelector('.pp-vlans').value.trim();
    const lagVal = row.querySelector('.pp-lag').value.trim();
    const descVal = row.querySelector('.pp-desc').value.trim();
    if (pvidVal || vlansVal || lagVal || descVal || mode !== 'access') {
      plan[p] = {
        mode,
        pvid: pvidVal ? Number(pvidVal) : null,
        vlans: vlansVal,
        lag: lagVal,
        desc: descVal,
      };
    }
  }
  try {
    await change(`/api/nodes/${portPlanNodeId}/settings`, 'PATCH', { portPlan: plan });
    $('#portplan-dialog').close();
    notify('Матрица портов сохранена');
  } catch {
    // notified by change()
  }
});

// CLI Config Generator Dialog
let lastGeneratedCli = null;
async function openCliGenDialog(nodeId) {
  const node = nodeById(nodeId);
  if (!node) return;
  $('#cli-gen-title').textContent = `${node.name} · Стартовый CLI-конфиг`;
  $('#cli-gen-body').innerHTML = '<p class="form-note">Генерация конфигурации…</p>';
  $('#cli-gen-apply-chr').hidden = true;
  $('#cli-gen-dialog').showModal();
  try {
    lastGeneratedCli = await api(`/api/nodes/${nodeId}/generate-config`);
    $('#cli-gen-apply-chr').hidden = !(kindOf(node) === 'router' && lastGeneratedCli.format === 'mikrotik-rsc');
    $('#cli-gen-apply-chr').dataset.nodeId = String(nodeId);
    $('#cli-gen-body').innerHTML = `<p class="form-note">Формат: <code>${escapeText(lastGeneratedCli.format)}</code> · Вендор: <strong>${escapeText(lastGeneratedCli.vendor)}</strong></p>
      <pre class="diff-view" style="margin-top:8px">${escapeText(lastGeneratedCli.config)}</pre>`;
  } catch (err) {
    $('#cli-gen-body').innerHTML = `<p class="failure">${escapeText(err.message)}</p>`;
  }
}

$('#cli-gen-copy')?.addEventListener('click', () => {
  if (lastGeneratedCli?.config) void copyText(lastGeneratedCli.config, 'Конфигурация скопирована');
});

$('#cli-gen-apply-chr')?.addEventListener('click', async () => {
  const nid = Number($('#cli-gen-apply-chr').dataset.nodeId);
  if (!nid || !lastGeneratedCli?.config) return;
  await change(`/api/nodes/${nid}/settings`, 'PATCH', { script: lastGeneratedCli.config });
  notify('Конфигурация записана в скрипт запуска CHR');
});

// ======================== Auth, RBAC, Personal Graph, Share & AI Chat ========================
function showAuthScreen() {
  const scr = $('#auth-screen');
  if (!scr) return;
  scr.hidden = false;
  const isSetup = !!authState.setupRequired;
  $('#auth-title').textContent = isSetup ? 'Первичная настройка NetForge Studio' : 'Вход в NetForge Studio';
  $('#auth-subtitle').textContent = isSetup
    ? 'Создайте учётную запись администратора для защиты стенда и проектов'
    : 'Авторизация · Роли · Личные графы';
  $('#auth-setup-fields').hidden = !isSetup;
  $('#auth-submit').textContent = isSetup ? 'Создать администратора и войти' : 'Войти';
  $('#auth-error').hidden = true;
  if (isSetup && !$('#auth-username').value) $('#auth-username').value = 'admin';
  $('#auth-password').value = '';
}

function applyAuthUi() {
  const user = authState.user;
  document.body.classList.remove('role-admin', 'role-engineer', 'role-operator', 'role-viewer');
  if (user) {
    document.body.classList.add(`role-${user.role}`);
    $('#auth-screen').hidden = true;
    $('#account-button').hidden = false;
    $('#account-btn-label').textContent = `${user.username} · ${user.role}`;
    $('#workspace-switch').hidden = false;
    const isAdmin = user.role === 'admin';
    for (const tab of document.querySelectorAll('.admin-only-tab')) tab.hidden = !isAdmin;
  } else {
    $('#account-button').hidden = true;
    $('#workspace-switch').hidden = true;
  }
}

$('#auth-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  const errEl = $('#auth-error');
  errEl.hidden = true;
  $('#auth-submit').disabled = true;
  try {
    const endpoint = authState.setupRequired ? '/api/auth/setup' : '/api/auth/login';
    const payload = {
      username: $('#auth-username').value.trim(),
      password: $('#auth-password').value,
    };
    if (authState.setupRequired) {
      payload.displayName = $('#auth-displayname').value.trim();
      payload.email = $('#auth-email').value.trim();
    }
    const res = await api(endpoint, 'POST', payload);
    authState = { ...authState, setupRequired: false, authenticated: true, user: res.user, csrfToken: res.csrfToken };
    applyAuthUi();
    await startAuthenticatedSession();
  } catch (err) {
    errEl.textContent = err.message;
    errEl.hidden = false;
  } finally {
    $('#auth-submit').disabled = false;
  }
});

async function startAuthenticatedSession() {
  await Promise.all([
    refreshModels().catch(() => {}),
    refreshImages(false).catch(() => {}),
  ]);
  const snap = await api('/api/lab');
  hasLoaded = false;
  apply(snap);
  if (!pollStarted) {
    pollStarted = true;
    window.setTimeout(poll, 1200);
  }
}

// Workspace switch: shared vs personal graph
$('#workspace-switch')?.addEventListener('click', async (event) => {
  const btn = event.target.closest('[data-ws-scope]');
  if (!btn) return;
  const nextScope = btn.dataset.wsScope;
  if (nextScope === workspaceScope) return;
  workspaceScope = nextScope;
  for (const b of $('#workspace-switch').querySelectorAll('.mode-btn')) {
    b.classList.toggle('is-active', b === btn);
  }
  const csvLink = $('#bom-csv-download');
  if (csvLink) csvLink.href = workspaceScope === 'personal' ? '/api/design/bom?format=csv&scope=personal' : '/api/design/bom?format=csv';
  currentGroupId = null;
  selected = null;
  nodeSelection.clear();
  hasLoaded = false;
  autoFit = true;
  try {
    const snap = await api('/api/lab');
    apply(snap);
    notify(workspaceScope === 'personal' ? 'Открыт ваш личный граф' : 'Открыт общий командный стенд');
  } catch (err) {
    notify(err.message);
  }
});

// Account / Users / Notifications / Audit Dialog
let accountActiveTab = 'profile';
$('#account-button')?.addEventListener('click', () => {
  accountActiveTab = 'profile';
  for (const b of $('#account-tabs').querySelectorAll('.subtab')) b.classList.toggle('is-active', b.dataset.accTab === 'profile');
  $('#account-dialog').showModal();
  void renderAccountTab();
});

$('#logout-btn')?.addEventListener('click', async () => {
  try {
    await api('/api/auth/logout', 'POST', {});
  } catch {
    // ignore
  }
  $('#account-dialog').close();
  authState = { ...authState, authenticated: false, user: null, csrfToken: null };
  applyAuthUi();
  showAuthScreen();
});

$('#account-tabs')?.addEventListener('click', (event) => {
  const btn = event.target.closest('[data-acc-tab]');
  if (!btn) return;
  accountActiveTab = btn.dataset.accTab;
  for (const b of $('#account-tabs').querySelectorAll('.subtab')) b.classList.toggle('is-active', b === btn);
  void renderAccountTab();
});

async function renderAccountTab() {
  const body = $('#account-body');
  const u = authState.user;
  if (!u) return;
  if (accountActiveTab === 'profile') {
    body.innerHTML = `<div class="drc-summary">
      <span class="drc-pill">Логин: ${escapeText(u.username)}</span>
      <span class="drc-pill ok">Роль: ${escapeText(u.roleLabel || u.role)}</span>
      ${u.email ? `<span class="drc-pill">Email: ${escapeText(u.email)}</span>` : ''}
    </div>
    <section class="modal-section">
      <h3>Смена пароля</h3>
      <form id="own-pw-form" class="form-row-2" style="align-items:end">
        <label>Текущий пароль<input id="own-pw-cur" type="password" required></label>
        <label>Новый пароль (мин. 6 символов)<input id="own-pw-new" type="password" required minlength="6"></label>
        <button type="submit" class="button confirm">Обновить пароль</button>
      </form>
    </section>
    <section class="modal-section" style="margin-top:14px">
      <h3>Персональный API-токен (Bearer)</h3>
      <p class="form-note">Используйте токен для скриптов или подключения к /mcp под вашей ролью.</p>
      <div class="winbox-field" style="margin-top:6px">
        <input id="own-api-token" readonly placeholder="${u.hasApiToken ? 'Токен создан (нажмите для выпуска нового)' : 'Не выпущен'}">
        <button type="button" id="rotate-own-token" class="button light">Выпустить новый токен</button>
      </div>
    </section>`;
    $('#own-pw-form')?.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      try {
        await api('/api/auth/password', 'POST', {
          currentPassword: $('#own-pw-cur').value,
          newPassword: $('#own-pw-new').value,
        });
        notify('Пароль обновлён');
        ev.currentTarget.reset();
      } catch (err) {
        notify(err.message);
      }
    });
    $('#rotate-own-token')?.addEventListener('click', async () => {
      try {
        const res = await api('/api/auth/token', 'POST', {});
        $('#own-api-token').value = res.token;
        void copyText(res.token, 'Новый API-токен создан и скопирован');
      } catch (err) {
        notify(err.message);
      }
    });
    return;
  }
  if (accountActiveTab === 'users') {
    body.innerHTML = '<p class="form-note">Загрузка пользователей…</p>';
    try {
      const res = await api('/api/users');
      const roleOpts = Object.entries(res.roles || {}).map(([k, v]) => `<option value="${k}">${escapeText(v)}</option>`).join('');
      body.innerHTML = `<section class="modal-section">
        <h3>Создать пользователя</h3>
        <form id="create-user-form" class="form-row-2" style="gap:8px">
          <label>Логин<input id="cu-username" required minlength="2" maxlength="32" placeholder="ivanov"></label>
          <label>Пароль<input id="cu-password" type="password" required minlength="6" placeholder="Минимум 6 символов"></label>
          <label>Имя<input id="cu-display" maxlength="64" placeholder="Иван Иванов"></label>
          <label>Email<input id="cu-email" type="email" maxlength="128" placeholder="user@corp.local"></label>
          <label>Роль<select id="cu-role">${roleOpts}</select></label>
          <div style="display:flex;align-items:end"><button type="submit" class="button confirm">Создать пользователя</button></div>
        </form>
      </section>
      <table class="design-table" style="margin-top:12px">
        <thead><tr><th>Логин</th><th>Имя / Email</th><th>Роль</th><th>Статус</th><th>Последний вход</th><th>Действия</th></tr></thead>
        <tbody>${(res.users || []).map((item) => `<tr>
          <td><strong>${escapeText(item.username)}</strong></td>
          <td>${escapeText(item.displayName)}<br><small>${escapeText(item.email || '—')}</small></td>
          <td><select data-user-role="${item.id}">${Object.entries(res.roles || {}).map(([k, v]) => `<option value="${k}" ${k === item.role ? 'selected' : ''}>${escapeText(v)}</option>`).join('')}</select></td>
          <td>${item.disabled ? '<span class="drc-pill err">Заблокирован</span>' : '<span class="drc-pill ok">Активен</span>'}</td>
          <td><small>${item.lastLogin ? escapeText(item.lastLogin.slice(0, 19).replace('T', ' ')) : '—'}</small></td>
          <td>
            <button type="button" class="button light" data-user-toggle="${item.id}" data-disabled="${!item.disabled}">${item.disabled ? 'Разблок.' : 'Блок.'}</button>
            ${item.id !== u.id ? `<button type="button" class="button destructive" data-user-del="${item.id}">Удалить</button>` : ''}
          </td>
        </tr>`).join('')}</tbody>
      </table>`;
      $('#create-user-form')?.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        try {
          await api('/api/users', 'POST', {
            username: $('#cu-username').value.trim(),
            password: $('#cu-password').value,
            displayName: $('#cu-display').value.trim(),
            email: $('#cu-email').value.trim(),
            role: $('#cu-role').value,
          });
          notify('Пользователь создан');
          void renderAccountTab();
        } catch (err) {
          notify(err.message);
        }
      });
      body.onchange = async (ev) => {
        const sel = ev.target.closest('[data-user-role]');
        if (!sel) return;
        try {
          await api(`/api/users/${sel.dataset.userRole}`, 'PATCH', { role: sel.value });
          notify('Роль обновлена');
          void renderAccountTab();
        } catch (err) {
          notify(err.message);
          void renderAccountTab();
        }
      };
      body.onclick = async (ev) => {
        const tog = ev.target.closest('[data-user-toggle]');
        if (tog) {
          try {
            await api(`/api/users/${tog.dataset.userToggle}`, 'PATCH', { disabled: tog.dataset.disabled === 'true' });
            void renderAccountTab();
          } catch (err) { notify(err.message); }
          return;
        }
        const del = ev.target.closest('[data-user-del]');
        if (del && window.confirm('Удалить пользователя?')) {
          try {
            await api(`/api/users/${del.dataset.userDel}`, 'DELETE');
            notify('Пользователь удалён');
            void renderAccountTab();
          } catch (err) { notify(err.message); }
        }
      };
    } catch (err) {
      body.innerHTML = `<p class="failure">${escapeText(err.message)}</p>`;
    }
    return;
  }
  if (accountActiveTab === 'notify') {
    body.innerHTML = '<p class="form-note">Загрузка настроек уведомлений…</p>';
    try {
      const cfg = await api('/api/notifications');
      const s = cfg.smtp || {};
      const t = cfg.telegram || {};
      const evs = cfg.events || {};
      body.innerHTML = `<form id="notify-form">
        <section class="modal-section">
          <h3>📧 Почта (SMTP)</h3>
          <label class="port-choice"><input type="checkbox" id="nf-smtp-en" ${s.enabled ? 'checked' : ''}><span>Включить отправку на почту</span></label>
          <div class="form-row-2" style="margin-top:8px">
            <label>SMTP Host<input id="nf-smtp-host" value="${escapeText(s.host || '')}" placeholder="smtp.yandex.ru / smtp.gmail.com"></label>
            <label>Порт<input id="nf-smtp-port" type="number" value="${s.port || 587}"></label>
            <label>Шифрование<select id="nf-smtp-sec">
              <option value="starttls" ${s.security === 'starttls' ? 'selected' : ''}>STARTTLS (587)</option>
              <option value="ssl" ${s.security === 'ssl' ? 'selected' : ''}>SSL/TLS (465)</option>
              <option value="none" ${s.security === 'none' ? 'selected' : ''}>Без шифрования (25)</option>
            </select></label>
            <label>Логин SMTP<input id="nf-smtp-user" value="${escapeText(s.username || '')}"></label>
            <label>Пароль SMTP<input id="nf-smtp-pass" type="password" value="${escapeText(s.password || '')}" placeholder="Пароль приложения"></label>
            <label>От кого (From)<input id="nf-smtp-from" value="${escapeText(s.fromAddr || '')}" placeholder="netforge@corp.ru"></label>
          </div>
          <label style="margin-top:6px">Получатели (через запятую)<input id="nf-smtp-to" value="${escapeText(s.toAddrs || '')}" placeholder="admin@corp.ru, noc@corp.ru"></label>
        </section>
        <section class="modal-section" style="margin-top:12px">
          <h3>✈️ Telegram Bot</h3>
          <label class="port-choice"><input type="checkbox" id="nf-tg-en" ${t.enabled ? 'checked' : ''}><span>Включить отправку в Telegram</span></label>
          <div class="form-row-2" style="margin-top:8px">
            <label>Bot Token (@BotFather)<input id="nf-tg-tok" type="password" value="${escapeText(t.botToken || '')}" placeholder="123456:ABC-DEF..."></label>
            <label>Chat ID (пользователь или группа)<input id="nf-tg-chat" value="${escapeText(t.chatId || '')}" placeholder="-1001234567890"></label>
            <label>Topic / Thread ID (необязательно)<input id="nf-tg-thread" value="${escapeText(t.threadId || '')}" placeholder="Для тем в супергруппе"></label>
          </div>
        </section>
        <section class="modal-section" style="margin-top:12px">
          <h3>События для уведомлений</h3>
          <div class="mcp-toggles">
            <label class="port-choice"><input type="checkbox" id="nf-ev-login" ${evs.login_failed ? 'checked' : ''}><span>Неудачные входы / Брутфорс</span></label>
            <label class="port-choice"><input type="checkbox" id="nf-ev-user" ${evs.user_changed ? 'checked' : ''}><span>Изменение пользователей и ролей</span></label>
            <label class="port-choice"><input type="checkbox" id="nf-ev-audit" ${evs.audit_alert ? 'checked' : ''}><span>Замечания по ссылкам и алерты аудита</span></label>
            <label class="port-choice"><input type="checkbox" id="nf-ev-node" ${evs.node_error ? 'checked' : ''}><span>Ошибки узлов ВМ</span></label>
          </div>
        </section>
        <div class="action-pair" style="margin-top:12px">
          <button type="submit" class="button confirm">Сохранить настройки</button>
          <button type="button" id="nf-test-smtp" class="button light">Тест Email</button>
          <button type="button" id="nf-test-tg" class="button light">Тест Telegram</button>
        </div>
        <p id="nf-test-result" class="form-note" style="margin-top:8px"></p>
      </form>
      ${(cfg.history || []).length ? `<h4 style="margin-top:14px">Последние отправки</h4><table class="design-table">
        <thead><tr><th>Время</th><th>Канал</th><th>Событие</th><th>Статус</th><th>Детали</th></tr></thead>
        <tbody>${[...cfg.history].reverse().slice(0, 10).map((h) => `<tr>
          <td><small>${escapeText(h.ts.slice(0, 19).replace('T', ' '))}</small></td>
          <td>${escapeText(h.channel)}</td><td>${escapeText(h.event)}</td>
          <td>${h.ok ? '✅' : '❌'}</td><td><small>${escapeText(h.detail)}</small></td>
        </tr>`).join('')}</tbody></table>` : ''}`;
      const saveNotify = async () => api('/api/notifications', 'PATCH', {
        smtp: {
          enabled: $('#nf-smtp-en').checked,
          host: $('#nf-smtp-host').value.trim(),
          port: Number($('#nf-smtp-port').value || 587),
          security: $('#nf-smtp-sec').value,
          username: $('#nf-smtp-user').value.trim(),
          password: $('#nf-smtp-pass').value,
          fromAddr: $('#nf-smtp-from').value.trim(),
          toAddrs: $('#nf-smtp-to').value.trim(),
        },
        telegram: {
          enabled: $('#nf-tg-en').checked,
          botToken: $('#nf-tg-tok').value.trim(),
          chatId: $('#nf-tg-chat').value.trim(),
          threadId: $('#nf-tg-thread').value.trim(),
        },
        events: {
          login_failed: $('#nf-ev-login').checked,
          user_changed: $('#nf-ev-user').checked,
          audit_alert: $('#nf-ev-audit').checked,
          node_error: $('#nf-ev-node').checked,
        },
      });
      $('#notify-form')?.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        try {
          await saveNotify();
          notify('Настройки уведомлений сохранены');
        } catch (err) { notify(err.message); }
      });
      const runTest = async (ch) => {
        const resEl = $('#nf-test-result');
        resEl.textContent = 'Отправка тестового уведомления…';
        try {
          await saveNotify();
          const res = await api('/api/notifications/test', 'POST', { channel: ch });
          resEl.textContent = res.ok ? `✅ ${res.detail}` : `❌ Ошибка: ${res.error}`;
        } catch (err) {
          resEl.textContent = `❌ ${err.message}`;
        }
      };
      $('#nf-test-smtp')?.addEventListener('click', () => { void runTest('smtp'); });
      $('#nf-test-tg')?.addEventListener('click', () => { void runTest('telegram'); });
    } catch (err) {
      body.innerHTML = `<p class="failure">${escapeText(err.message)}</p>`;
    }
    return;
  }
  if (accountActiveTab === 'audit') {
    body.innerHTML = '<p class="form-note">Загрузка журнала…</p>';
    try {
      const res = await api('/api/audit-log');
      body.innerHTML = `<table class="design-table">
        <thead><tr><th>Время (UTC)</th><th>Пользователь</th><th>Действие</th><th>Объект</th><th>IP</th><th>Итог</th></tr></thead>
        <tbody>${(res.events || []).map((e) => `<tr>
          <td><small>${escapeText(e.ts.slice(0, 19).replace('T', ' '))}</small></td>
          <td><strong>${escapeText(e.user)}</strong></td>
          <td><code>${escapeText(e.action)}</code></td>
          <td>${escapeText(e.target || '—')}</td>
          <td><small>${escapeText(e.ip || '—')}</small></td>
          <td>${e.ok ? '✅' : '❌'}</td>
        </tr>`).join('')}</tbody></table>`;
    } catch (err) {
      body.innerHTML = `<p class="failure">${escapeText(err.message)}</p>`;
    }
  }
}

// Share Links & Comments Management Dialog
$('#share-button')?.addEventListener('click', () => {
  $('#share-dialog').showModal();
  void renderShareDialog();
});

$('#clone-shared-btn')?.addEventListener('click', async () => {
  if (!window.confirm('Скопировать текущую схему общего стенда в ваш личный граф? (Прежний личный граф будет заменён)')) return;
  try {
    await api('/api/workspace/clone-from-shared', 'POST', {});
    workspaceScope = 'personal';
    for (const b of $('#workspace-switch').querySelectorAll('.mode-btn')) {
      b.classList.toggle('is-active', b.dataset.wsScope === 'personal');
    }
    const snap = await api('/api/lab');
    hasLoaded = false;
    apply(snap);
    $('#share-dialog').close();
    notify('Общий стенд скопирован в ваш личный граф');
  } catch (err) { notify(err.message); }
});

async function renderShareDialog() {
  const body = $('#share-body');
  body.innerHTML = '<p class="form-note">Загрузка ссылок…</p>';
  try {
    const res = await api('/api/shares');
    const list = res.shares || [];
    body.innerHTML = `<section class="modal-section">
      <h3>Создать ссылку доступа (без логина)</h3>
      <form id="create-share-form" class="form-row-2" style="gap:8px">
        <label>Название ссылки<input id="sh-title" required maxlength="80" placeholder="Схема сети на согласование"></label>
        <label>Какой граф открыть
          <select id="sh-scope">
            <option value="${workspaceScope}" selected>${workspaceScope === 'personal' ? 'Мой личный граф' : 'Общий стенд'}</option>
            <option value="${workspaceScope === 'personal' ? 'shared' : 'personal'}">${workspaceScope === 'personal' ? 'Общий стенд' : 'Мой личный граф'}</option>
          </select>
        </label>
        <label>Права по ссылке
          <select id="sh-perm">
            <option value="comment">Просмотр + заметки и замечания</option>
            <option value="view">Только просмотр (без замечаний)</option>
          </select>
        </label>
        <label>Срок действия
          <select id="sh-ttl">
            <option value="0">Бессрочно</option>
            <option value="24">24 часа</option>
            <option value="168">7 дней</option>
            <option value="720">30 дней</option>
          </select>
        </label>
        <div style="display:flex;align-items:end"><button type="submit" class="button confirm">Создать ссылку</button></div>
      </form>
    </section>
    <h3 style="margin-top:14px">Активные ссылки (${list.length})</h3>
    ${list.length ? `<table class="design-table">
      <thead><tr><th>Название</th><th>Граф</th><th>Права</th><th>Замечания</th><th>Действия</th></tr></thead>
      <tbody>${list.map((s) => {
        const url = `${location.origin}/?share=${encodeURIComponent(s.token)}`;
        return `<tr>
          <td><strong>${escapeText(s.title)}</strong><br><small><code>${escapeText(url)}</code></small></td>
          <td>${s.scope === 'personal' ? '👤 Личный' : '🌐 Общий'}</td>
          <td>${s.permission === 'comment' ? '💬 Просмотр + замечания' : '👁 Только просмотр'}</td>
          <td><button type="button" class="button light" data-share-comments="${escapeText(s.token)}">💬 ${s.openComments} / ${s.commentsCount}</button></td>
          <td>
            <button type="button" class="button light" data-copy-url="${escapeText(url)}">Копировать</button>
            <button type="button" class="button destructive" data-share-del="${escapeText(s.token)}">Отозвать</button>
          </td>
        </tr>`;
      }).join('')}</tbody></table>` : '<p class="form-note">Пока нет созданных ссылок.</p>'}
    <div id="share-comments-panel" style="margin-top:14px"></div>`;
    $('#create-share-form')?.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      try {
        const created = await api('/api/shares', 'POST', {
          title: $('#sh-title').value.trim(),
          scope: $('#sh-scope').value,
          permission: $('#sh-perm').value,
          expiresHours: Number($('#sh-ttl').value || 0),
        });
        const url = `${location.origin}/?share=${encodeURIComponent(created.share.token)}`;
        void copyText(url, 'Ссылка создана и скопирована в буфер');
        void renderShareDialog();
      } catch (err) { notify(err.message); }
    });
    body.onclick = async (ev) => {
      const cp = ev.target.closest('[data-copy-url]');
      if (cp) { void copyText(cp.dataset.copyUrl, 'Ссылка скопирована'); return; }
      const del = ev.target.closest('[data-share-del]');
      if (del && window.confirm('Отозвать ссылку доступа?')) {
        await api(`/api/shares/${encodeURIComponent(del.dataset.shareDel)}`, 'DELETE');
        void renderShareDialog();
        return;
      }
      const cm = ev.target.closest('[data-share-comments]');
      if (cm) {
        void loadOwnerShareComments(cm.dataset.shareComments);
      }
    };
  } catch (err) {
    body.innerHTML = `<p class="failure">${escapeText(err.message)}</p>`;
  }
}

async function loadOwnerShareComments(token) {
  const panel = $('#share-comments-panel');
  if (!panel) return;
  panel.innerHTML = '<p class="form-note">Загрузка замечаний…</p>';
  try {
    const res = await api(`/api/shares/${encodeURIComponent(token)}/comments`);
    const list = res.comments || [];
    panel.innerHTML = `<h4>Замечания по ссылке «${escapeText(res.share.title)}» (${list.length})</h4>` + (list.length
      ? list.map((c) => `<div class="comment-card ${c.resolved ? 'is-resolved' : ''}">
          <div style="display:flex;justify-content:space-between;gap:8px;align-items:center">
            <strong>${escapeText(c.author)}</strong>
            <small>${escapeText(c.targetLabel || 'Схема')} · ${escapeText(c.created.slice(0, 19).replace('T', ' '))}</small>
          </div>
          <p style="margin:6px 0">${escapeText(c.text)}</p>
          <div class="action-pair">
            <button type="button" class="button light" data-cm-resolve="${escapeText(c.id)}" data-cm-val="${!c.resolved}">${c.resolved ? 'Открыть снова' : '✅ Отметить решённым'}</button>
            <button type="button" class="button destructive" data-cm-del="${escapeText(c.id)}">Удалить</button>
          </div>
        </div>`).join('')
      : '<p class="form-note">По этой ссылке замечаний пока нет.</p>');
    panel.onclick = async (ev) => {
      const rbtn = ev.target.closest('[data-cm-resolve]');
      if (rbtn) {
        await api(`/api/shares/${encodeURIComponent(token)}/comments/${encodeURIComponent(rbtn.dataset.cmResolve)}`, 'PATCH', { resolved: rbtn.dataset.cmVal === 'true' });
        void loadOwnerShareComments(token);
        return;
      }
      const dbtn = ev.target.closest('[data-cm-del]');
      if (dbtn) {
        await api(`/api/shares/${encodeURIComponent(token)}/comments/${encodeURIComponent(dbtn.dataset.cmDel)}`, 'DELETE');
        void loadOwnerShareComments(token);
      }
    };
  } catch (err) {
    panel.innerHTML = `<p class="failure">${escapeText(err.message)}</p>`;
  }
}

// Guest Share Mode (/?share=<token>)
async function startGuestShareMode() {
  document.body.classList.add('is-guest-share');
  uiMode = 'design';
  syncUiModeClasses();
  try {
    const [view, models] = await Promise.all([
      api(`/api/share/${encodeURIComponent(guestShareToken)}`),
      api(`/api/models?share=${encodeURIComponent(guestShareToken)}`),
    ]);
    guestShareData = view;
    modelCatalog = models.models || [];
    vendorModelCatalog = models.vendorModels || [];
    designModelCatalog = models.designModels || [];
    $('#share-guest-bar').hidden = false;
    const permTxt = view.share.permission === 'comment' ? 'Просмотр и замечания' : 'Только просмотр';
    $('#share-guest-info').textContent = `🔗 «${view.share.title}» · Автор: ${view.share.ownerName} · ${permTxt}`;
    $('#guest-comments-count').textContent = String((view.comments || []).length);
    apply(view.lab);
    status.textContent = 'Гостевой просмотр по ссылке';
  } catch (err) {
    $('#share-guest-bar').hidden = false;
    $('#share-guest-info').textContent = `❌ ${err.message}`;
  }
}

function openGuestCommentsDialog() {
  if (!guestShareData) return;
  const body = $('#guest-comments-body');
  const canComment = guestShareData.share.permission === 'comment';
  const curNode = selected?.type === 'node' ? nodeById(selected.id) : null;
  const listHtml = (guestShareData.comments || []).map((c) => `<div class="comment-card ${c.resolved ? 'is-resolved' : ''}">
    <div style="display:flex;justify-content:space-between;gap:8px">
      <strong>${escapeText(c.author)}</strong>
      <small>${c.resolved ? '✅ Решено · ' : ''}${escapeText(c.targetLabel || 'Схема')} · ${escapeText(c.created.slice(0, 19).replace('T', ' '))}</small>
    </div>
    <p style="margin:6px 0 0">${escapeText(c.text)}</p>
  </div>`).join('') || '<p class="form-note">Замечаний пока нет.</p>';
  body.innerHTML = (canComment ? `<form id="guest-comment-form" class="modal-section" style="margin-bottom:14px">
    <h3>Оставить заметку / замечание</h3>
    <div class="form-row-2">
      <label>Ваше имя<input id="gc-author" required maxlength="48" placeholder="Иван (Заказчик / Инженер)"></label>
      <label>Привязка<input id="gc-target" readonly value="${escapeText(curNode ? `Узел: ${curNode.name}` : 'Общая схема')}"></label>
    </div>
    <label style="margin-top:6px">Текст замечания<textarea id="gc-text" rows="3" required maxlength="600" placeholder="Опишите замечание или предложение по топологии…"></textarea></label>
    <button type="submit" class="button confirm" style="margin-top:8px">Отправить замечание</button>
  </form>` : '<p class="form-note">Ссылка открыта только для просмотра.</p>') + listHtml;
  $('#guest-comment-form')?.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    try {
      const res = await api(`/api/share/${encodeURIComponent(guestShareToken)}/comments`, 'POST', {
        author: $('#gc-author').value.trim(),
        text: $('#gc-text').value.trim(),
        targetType: curNode ? 'node' : 'canvas',
        targetId: curNode ? String(curNode.id) : '',
        targetLabel: curNode ? curNode.name : 'Общая схема',
      });
      guestShareData.comments.push(res.comment);
      $('#guest-comments-count').textContent = String(guestShareData.comments.length);
      notify('Замечание отправлено');
      openGuestCommentsDialog();
    } catch (err) { notify(err.message); }
  });
  if (!$('#guest-comments-dialog').open) $('#guest-comments-dialog').showModal();
}

$('#guest-comments-btn')?.addEventListener('click', () => openGuestCommentsDialog());
$('#guest-bom-btn')?.addEventListener('click', () => {
  if (!guestShareData?.bom) return;
  bomData = guestShareData.bom;
  bomActiveTab = 'equipment';
  $('#bom-dialog').showModal();
  renderBomTab();
});
$('#guest-drc-btn')?.addEventListener('click', () => {
  if (!guestShareData?.drc) return;
  const rep = guestShareData.drc;
  const s = rep.summary || {};
  $('#drc-body').innerHTML = `<div class="drc-summary">
    <span class="drc-pill err">Ошибок: ${s.errors || 0}</span>
    <span class="drc-pill warn">Предупреждений: ${s.warnings || 0}</span>
    <span class="drc-pill">Замечаний: ${s.infos || 0}</span>
  </div>` + (rep.findings || []).map((f) => `<div class="drc-card sev-${escapeText(f.severity)}"><strong>${escapeText(f.title)}</strong><p class="form-note">${escapeText(f.detail)}</p></div>`).join('');
  $('#drc-dialog').showModal();
});
$('#guest-rack-btn')?.addEventListener('click', () => openRackDialog());

// Built-in AI Assistant Chat + Provider Config inside #mcp-dialog
let aiConfigState = null;
let aiChatHistory = [];

$('#mcp-ai-tabs')?.addEventListener('click', (event) => {
  const btn = event.target.closest('[data-mcp-tab]');
  if (!btn) return;
  const tab = btn.dataset.mcpTab;
  for (const b of $('#mcp-ai-tabs').querySelectorAll('.subtab')) b.classList.toggle('is-active', b === btn);
  $('#mcp-pane-ai').hidden = tab !== 'ai';
  $('#mcp-pane-server').hidden = tab !== 'mcp';
});

function renderAiConfig(cfg) {
  aiConfigState = cfg;
  const sel = $('#ai-provider-select');
  if (sel && cfg.presets) {
    sel.replaceChildren(...cfg.presets.map((p) => new Option(p.label, p.id, false, p.id === cfg.provider)));
  }
  $('#ai-baseurl-input').value = cfg.baseUrl || '';
  $('#ai-model-input').value = cfg.model || '';
  $('#ai-apikey-input').value = cfg.apiKey || '';
  $('#ai-use-mcp').checked = cfg.useMcpTools !== false;
  const isAdmin = authState.user?.role === 'admin';
  $('#ai-save-btn').disabled = !isAdmin;
  $('#ai-config-status').textContent = isAdmin
    ? `Активный провайдер: ${cfg.provider} · модель: ${cfg.model || 'не задана'}`
    : `Провайдер настраивается администратором (${cfg.provider} · ${cfg.model || '—'})`;
}

$('#ai-provider-select')?.addEventListener('change', () => {
  const pid = $('#ai-provider-select').value;
  const preset = (aiConfigState?.presets || []).find((p) => p.id === pid);
  if (preset && preset.id !== 'custom') {
    $('#ai-baseurl-input').value = preset.baseUrl;
    if (preset.defaultModel) $('#ai-model-input').value = preset.defaultModel;
  }
});

$('#ai-config-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  try {
    const updated = await api('/api/ai/config', 'PATCH', {
      provider: $('#ai-provider-select').value,
      baseUrl: $('#ai-baseurl-input').value.trim(),
      model: $('#ai-model-input').value.trim(),
      apiKey: $('#ai-apikey-input').value,
      useMcpTools: $('#ai-use-mcp').checked,
    });
    renderAiConfig(updated);
    notify('Настройки ИИ-провайдера сохранены');
  } catch (err) {
    $('#ai-config-status').textContent = `❌ ${err.message}`;
  }
});

$('#ai-test-btn')?.addEventListener('click', async () => {
  const st = $('#ai-config-status');
  st.textContent = 'Проверка подключения к API провайдера…';
  try {
    const res = await api('/api/ai/test', 'POST', {}, 15000);
    if (res.ok) {
      const sample = (res.models || []).slice(0, 8).join(', ');
      st.textContent = `✅ Подключено! Найдено моделей: ${res.count}${sample ? ` (${sample}…)` : ''}`;
    } else {
      st.textContent = `❌ ${res.error}`;
    }
  } catch (err) {
    st.textContent = `❌ ${err.message}`;
  }
});

function renderAiChatMessages() {
  const box = $('#ai-chat-messages');
  if (!aiChatHistory.length) {
    box.innerHTML = '<p class="form-note">Задайте вопрос ИИ-инженеру. Он автоматически вызовет локальные MCP-инструменты (с учётом вашей роли).</p>';
    return;
  }
  box.innerHTML = aiChatHistory.map((m) => {
    const toolsHtml = m.toolCalls?.length
      ? `<div class="ai-tools-log">🔧 MCP: ${escapeText(m.toolCalls.map((t) => `${t.name}(${t.ok ? 'ok' : 'err'})`).join(', '))}</div>`
      : '';
    return `<div class="ai-msg ${m.role}">${escapeText(m.content)}${toolsHtml}</div>`;
  }).join('');
  box.scrollTop = box.scrollHeight;
}

async function sendAiPrompt(text) {
  const clean = (text || '').trim();
  if (!clean) return;
  aiChatHistory.push({ role: 'user', content: clean });
  renderAiChatMessages();
  $('#ai-chat-send').disabled = true;
  $('#ai-chat-input').disabled = true;
  try {
    const res = await api('/api/ai/chat', 'POST', {
      messages: aiChatHistory.map((m) => ({ role: m.role, content: m.content })),
    }, 65000);
    aiChatHistory.push({ role: 'assistant', content: res.reply || '(пустой ответ)', toolCalls: res.toolCalls || [] });
  } catch (err) {
    aiChatHistory.push({ role: 'assistant', content: `❌ Ошибка ИИ: ${err.message}` });
  } finally {
    $('#ai-chat-send').disabled = false;
    $('#ai-chat-input').disabled = false;
    renderAiChatMessages();
    $('#ai-chat-input').focus();
  }
}

$('#ai-chat-form')?.addEventListener('submit', (event) => {
  event.preventDefault();
  const inp = $('#ai-chat-input');
  const txt = inp.value;
  inp.value = '';
  void sendAiPrompt(txt);
});

$('#mcp-pane-ai')?.addEventListener('click', (event) => {
  const qp = event.target.closest('[data-ai-prompt]');
  if (qp) { void sendAiPrompt(qp.dataset.aiPrompt); return; }
  if (event.target.closest('#ai-clear-chat')) {
    aiChatHistory = [];
    renderAiChatMessages();
  }
});

// App Bootstrap
async function bootstrapApp() {
  if (guestShareToken) {
    await startGuestShareMode();
    return;
  }
  try {
    const st = await api('/api/auth/status');
    authState = st;
    if (st.setupRequired || !st.authenticated) {
      applyAuthUi();
      showAuthScreen();
      return;
    }
    applyAuthUi();
    await startAuthenticatedSession();
  } catch (err) {
    status.textContent = `Ошибка инициализации: ${err.message}`;
  }
}

void bootstrapApp();
