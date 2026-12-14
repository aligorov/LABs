'use strict';

// ======================== NetForge Design Mode & CAD Tools ========================
function switchUiModeFast(nextMode) {
  if (uiMode === nextMode) return;
  uiMode = nextMode;
  if (lab) lab.uiMode = nextMode;
  uiModeLockUntil = Date.now() + 4000;
  syncUiModeClasses();
  renderCanvas();
  renderDetails();
  version += 1;
  void api('/api/lab/mode', 'PATCH', { uiMode: nextMode }).catch(() => {});
}
$('#mode-lab-btn')?.addEventListener('click', () => switchUiModeFast('lab'));
$('#mode-design-btn')?.addEventListener('click', () => switchUiModeFast('design'));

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
  const rackNode = event.target.closest('[data-open-node-rack]');
  if (rackNode) {
    openRackDialog({ nodeId: Number(rackNode.dataset.openNodeRack) });
    return;
  }
  const rackGroup = event.target.closest('[data-open-rack-group]');
  if (rackGroup) {
    openRackDialog({ rackId: rackGroup.dataset.openRackGroup });
    return;
  }
  const saveCad = event.target.closest('[data-save-cad]');
  if (saveCad) {
    const nid = Number(saveCad.dataset.saveCad);
    const mgmtIp = $('#cad-mgmt-ip')?.value.trim() || '';
    const payload = { mgmtIp };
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
    <span class="drc-pill">По каталогу: ${tot.catalogRackUnits || 0}U</span>
    <span class="drc-pill">С учётом креплений: ${tot.rackUnits || 0}U</span>
    <span class="drc-pill">Занято в стойках: ${tot.occupiedRackUnits || 0}U</span>
    <span class="drc-pill">Мощность: ${tot.powerWatts || 0} Вт</span>
    <span class="drc-pill ok">PoE-бюджет: ${tot.poeBudgetWatts || 0} Вт</span>
  </div>`;
  if (bomActiveTab === 'equipment') {
    body.innerHTML = headerBar + `<table class="design-table">
      <thead><tr><th>Вендор</th><th>Модель</th><th>Кол-во</th><th>Порты (зан./всего)</th><th>С креплениями</th><th>Мощность</th><th>Устройства</th></tr></thead>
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
      ? `<table class="design-table"><thead><tr><th>Устройство</th><th>Шкаф / Подкарта</th><th>Mgmt IP</th><th>Mgmt VLAN</th><th>VLANs (имя · комментарий · подсеть)</th></tr></thead>
         <tbody>${rows.map((r) => `<tr>
           <td><strong>${escapeText(r.name)}</strong></td>
           <td>${escapeText(r.group)}</td>
           <td><code>${escapeText(r.mgmtIp || '—')}</code></td>
           <td>${r.mgmtVlan || '—'}</td>
           <td>${escapeText((r.vlans || []).map((v) => `VLAN ${v.id}${v.name && v.name !== `VLAN${v.id}` ? ` (${v.name})` : ''}${v.comment ? ` — ${v.comment}` : ''}${v.subnet ? ` [${v.subnet}]` : ''}`).join('; ') || '—')}</td>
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

// Port Plan Matrix Dialog
let portPlanNodeId = null;
let portPlanSession = null;
let portPlanScope = null;
async function openPortPlanDialog(nodeId) {
  const node = nodeById(nodeId);
  if (!node) return;
  portPlanNodeId = nodeId;
  portPlanSession = authState;
  portPlanScope = workspaceScope;
  if ((node.modelInfo?.hardware || modelById(node.model)?.hardware)?.role === 'patch-panel') {
    $('#portplan-title').textContent = `${node.name} · Коммутация портов`;
    const paired = new Map((node.patchPairs || []).flatMap(([a, b]) => [[a, b], [b, a]]));
    const rows = node.ports.map((p) => {
      const cable = linkAt([node.id, p]);
      const neighbor = cable ? portLabel(farPort(cable, [node.id, p])) : 'Свободен';
      const options = node.ports.filter((n) => n !== p).map((n) =>
        `<option value="${n}" ${paired.get(p) === n ? 'selected' : ''}>${escapeText(portName(node, n))}</option>`).join('');
      return `<tr><td>${escapeText(portName(node, p))}</td><td>${escapeText(neighbor)}</td>
        <td><select data-panel-port="${p}" aria-label="Пара для порта ${p}"><option value="">Без пары</option>${options}</select></td></tr>`;
    });
    const body = $('#portplan-body');
    body.innerHTML = `<p>Панель передаёт кадры только между двумя портами пары. Новый выбор отсоединяет их прежние пары.</p>
      <table class="design-table"><thead><tr><th>Порт</th><th>Сосед</th><th>Соединить с</th></tr></thead><tbody>${rows.join('')}</tbody></table>`;
    const fields = new Map([...body.querySelectorAll('[data-panel-port]')].map((el) => [el.dataset.panelPort, el]));
    for (const [key, field] of fields) field.onchange = () => {
      const target = field.value;
      for (const [other, el] of fields) {
        if (other !== key && (el.value === key || (target && el.value === target))) el.value = '';
      }
      if (target) fields.get(target).value = key;
    };
    $('#portplan-dialog').showModal();
    return;
  }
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
  if (!portPlanNodeId || portPlanSession !== authState || portPlanScope !== workspaceScope) return;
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
    const ports = [...$('#portplan-body').querySelectorAll('[data-panel-port]')];
    const data = ports.length ? { patchPairs: ports.map((el) =>
      [Number(el.dataset.panelPort), Number(el.value)]).filter(([a, b]) => a < b) } : { portPlan: plan };
    await change(`/api/nodes/${portPlanNodeId}/settings`, 'PATCH', data);
    $('#portplan-dialog').close();
    notify('Матрица портов сохранена');
  } catch {
    // notified by change()
  }
});

// CLI Config Generator Dialog
let cliRequest = null;
function activeCliRequest(request) {
  return request && cliRequest === request && request.session === authState && authState.authenticated
    && request.scope === workspaceScope && $('#cli-gen-dialog').open;
}

async function openCliGenDialog(nodeId) {
  const node = nodeById(nodeId);
  if (!node) return;
  const request = { nodeId, name: node.name, scope: workspaceScope, session: authState };
  cliRequest = request;
  $('#cli-gen-title').textContent = `${node.name} · Стартовый CLI-конфиг`;
  $('#cli-gen-body').innerHTML = '<p class="form-note">Генерация конфигурации…</p>';
  $('#cli-gen-apply-chr').hidden = true;
  $('#cli-gen-apply-chr').disabled = true;
  $('#cli-gen-copy').disabled = true;
  $('#cli-gen-dialog').showModal();
  try {
    const result = await api(`/api/nodes/${nodeId}/generate-config`);
    if (!activeCliRequest(request)) return;
    request.result = result;
    const writable = request.scope === 'shared' && ['admin', 'engineer'].includes(authState.user?.role)
      && kindOf(node) === 'router' && result.format === 'mikrotik-rsc' && result.scriptRevision;
    $('#cli-gen-apply-chr').hidden = !writable;
    $('#cli-gen-apply-chr').disabled = !writable;
    $('#cli-gen-copy').disabled = !result.config;
    $('#cli-gen-body').innerHTML = `<p class="form-note">Формат: <code>${escapeText(result.format)}</code> · Вендор: <strong>${escapeText(result.vendor)}</strong></p>
      <pre class="diff-view" style="margin-top:8px">${escapeText(result.config)}</pre>`;
  } catch (err) {
    if (activeCliRequest(request)) $('#cli-gen-body').innerHTML = `<p class="failure">${escapeText(err.message)}</p>`;
  }
}

$('#cli-gen-copy')?.addEventListener('click', () => {
  if (activeCliRequest(cliRequest) && cliRequest.result?.config) void copyText(cliRequest.result.config, 'Конфигурация скопирована');
});

$('#cli-gen-apply-chr')?.addEventListener('click', async () => {
  const request = cliRequest;
  if (!activeCliRequest(request) || workspaceScope !== 'shared' || !request.result?.scriptRevision) return;
  if (!window.confirm(`Заменить скрипт запуска «${request.name}» на общем стенде?`)) return;
  $('#cli-gen-apply-chr').disabled = true;
  try {
    await change(`/api/nodes/${request.nodeId}/settings`, 'PATCH', {
      script: request.result.config, scriptRevision: request.result.scriptRevision, generated: true,
    });
    if (activeCliRequest(request)) {
      $('#cli-gen-dialog').close();
      notify('Конфигурация записана в скрипт запуска CHR');
    }
  } catch {
    if (activeCliRequest(request)) $('#cli-gen-apply-chr').disabled = false;
  }
});

// ======================== Auth, RBAC, Personal Graph, Share & AI Chat ========================
function showAuthScreen() {
  stopPolling();
  for (const dialog of document.querySelectorAll('dialog[open]')) dialog.close();
  cliRequest = null;
  portPlanSession = null;
  resetAiChat();
  cliState.clear();
  workspaceCache.clear();
  lastScanCandidates = [];
  window.__lastRealNeighbors = null;
  const mcp = $('#mcp-dialog');
  if (mcp?.open) mcp.close();
  const racks = $('#rack-dialog');
  if (racks?.open) racks.close();
  $('#mcp-token').value = '';
  $('#mcp-client-json').value = '';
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
  document.body.classList.remove('role-admin', 'role-engineer', 'role-operator', 'role-monitor', 'role-viewer');
  if (user) {
    document.body.classList.add(`role-${user.role}`);
    $('#auth-screen').hidden = true;
    $('#account-button').hidden = false;
    $('#account-btn-label').textContent = `${user.username} · ${user.role}`;
    $('#workspace-switch').hidden = false;
    const isMonitor = user.role === 'monitor';
    const wsShared = $('#ws-shared-btn');
    if (wsShared) wsShared.hidden = isMonitor;
    const modeSw = document.querySelector('.mode-switch[aria-label="Режим работы"]');
    if (modeSw) modeSw.hidden = isMonitor;
    const isAdmin = user.role === 'admin';
    for (const tab of document.querySelectorAll('.admin-only-tab')) tab.hidden = !isAdmin;
  } else {
    $('#account-button').hidden = true;
    $('#workspace-switch').hidden = true;
  }
}

function canEditRealGraph() {
  return ['admin', 'engineer'].includes(authState.user?.role);
}

function canRunRealDiagnostics() {
  return canEditRealGraph() || ['operator', 'monitor'].includes(authState.user?.role);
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
    resetAiChat();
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
  const session = authState;
  const monitoring = session.user?.role === 'monitor';
  workspaceScope = monitoring ? 'real' : 'shared';
  document.body.classList.toggle('is-real-scope', monitoring);
  for (const b of $('#workspace-switch').querySelectorAll('.mode-btn')) {
    b.classList.toggle('is-active', b.dataset.wsScope === workspaceScope);
  }
  $('#bom-csv-download').href = `/api/design/bom?format=csv&scope=${workspaceScope}`;
  currentGroupId = null;
  selected = null;
  nodeSelection.clear();
  autoFit = true;
  uiModeLockUntil = 0;
  if (monitoring) {
    uiMode = 'design';
    syncUiModeClasses();
  }
  schedulePoll(1200);
  await Promise.all([
    refreshModels().catch(() => {}),
    refreshImages(false).catch(() => {}),
  ]);
  if (authState !== session || !session.authenticated) return;
  const snap = await api('/api/lab');
  if (authState !== session || !session.authenticated || snap.scope !== workspaceScope) return;
  hasLoaded = false;
  apply(snap);
}

// Workspace switch: shared vs personal vs real production network
$('#workspace-switch')?.addEventListener('click', async (event) => {
  const btn = event.target.closest('[data-ws-scope]');
  if (!btn) return;
  const nextScope = btn.dataset.wsScope;
  if (nextScope === workspaceScope) return;
  version += 1;
  workspaceScope = nextScope;
  resetAiChat();
  const reqScope = nextScope;
  document.body.classList.toggle('is-real-scope', workspaceScope === 'real');
  if (workspaceScope === 'real' && uiMode !== 'design') {
    uiMode = 'design';
    uiModeLockUntil = Date.now() + 4000;
    syncUiModeClasses();
  }
  for (const b of $('#workspace-switch').querySelectorAll('.mode-btn')) {
    b.classList.toggle('is-active', b === btn);
  }
  const csvLink = $('#bom-csv-download');
  if (csvLink) csvLink.href = `/api/design/bom?format=csv&scope=${encodeURIComponent(workspaceScope)}`;
  currentGroupId = null;
  selected = null;
  nodeSelection.clear();
  hasLoaded = false;
  lastStructuralJson = '';
  autoFit = true;
  const cached = workspaceCache.get(workspaceScope);
  if (cached) {
    apply(cached);
  } else {
    apply({ nodes: [], links: [], groups: [], notes: [], uiMode, scope: workspaceScope, captures: {}, linkStats: {} });
    hasLoaded = false;
  }
  try {
    const snap = await api('/api/lab');
    if (reqScope === workspaceScope) apply(snap);
  } catch (err) {
    if (reqScope === workspaceScope) notify(err.message);
  }
});

$('#real-poll-btn')?.addEventListener('click', async () => {
  const btn = $('#real-poll-btn');
  btn.disabled = true;
  try {
    const snap = await api('/api/real/poll', 'POST', {}, 25000);
    apply(snap);
    const on = (snap.nodes || []).filter((n) => n.liveMonitor?.online).length;
    notify(`Опрос завершён: онлайн ${on} из ${snap.nodes.length}`);
  } catch (err) {
    notify(err.message);
  } finally {
    btn.disabled = false;
  }
});

$('#inspector')?.addEventListener('change', (event) => {
  if (event.target.id === 'real-acc-proto') {
    const proto = event.target.value;
    const defaults = { 'mikrotik-api': 8728, 'mikrotik-rest': 443, 'mikrotik-ssh': 22, 'snmp-v2c': 161, 'tcp-ping': 80 };
    const p = $('#real-acc-port');
    if (p && defaults[proto]) p.value = String(defaults[proto]);
    const u = $('#real-acc-user');
    if (u && proto === 'snmp-v2c' && u.value === 'admin') u.value = 'public';
    if (u && proto !== 'snmp-v2c' && u.value === 'public') u.value = 'admin';
  }
});

$('#inspector')?.addEventListener('click', async (event) => {
  const saveReal = event.target.closest('[data-save-real-access]');
  if (saveReal) {
    const slot = Number(saveReal.dataset.saveRealAccess);
    const proto = $('#real-acc-proto').value;
    const userOrComm = $('#real-acc-user').value.trim();
    const payload = {
      realAccess: {
        protocol: proto,
        host: $('#real-acc-host').value.trim(),
        port: Number($('#real-acc-port').value || 8728),
        username: proto === 'snmp-v2c' ? 'admin' : userOrComm,
        snmpCommunity: proto === 'snmp-v2c' ? userOrComm : 'public',
        password: $('#real-acc-pass').value,
        pollEnabled: $('#real-acc-poll').checked,
      },
    };
    saveReal.disabled = true;
    try {
      await change(`/api/nodes/${slot}/settings`, 'PATCH', payload, false);
      const snap = await api('/api/real/poll', 'POST', { slot }, 15000);
      apply(snap);
      notify('Доступ сохранён, опрос выполнен');
    } catch (err) {
      notify(err.message);
    } finally {
      saveReal.disabled = false;
    }
    return;
  }
  const saveAlerts = event.target.closest('[data-save-real-alerts]');
  if (saveAlerts) {
    const slot = Number(saveAlerts.dataset.saveRealAlerts);
    const payload = {
      realAlerts: {
        notifyDown: $('#real-al-down').checked,
        notifyRecovery: $('#real-al-rec').checked,
        watchAllUpPorts: $('#real-al-allports').checked,
        watchPorts: $('#real-al-ports').value.split(/[,\s;]+/).map((s) => s.trim()).filter(Boolean),
        cpuThreshold: Number($('#real-al-cpu').value || 0),
        tempThreshold: Number($('#real-al-temp').value || 0),
      },
    };
    saveAlerts.disabled = true;
    try {
      await change(`/api/nodes/${slot}/settings`, 'PATCH', payload, false);
      notify('Уведомления для устройства и портов сохранены');
    } catch (err) {
      notify(err.message);
    } finally {
      saveAlerts.disabled = false;
    }
    return;
  }
  const openNotifyBtn = event.target.closest('[data-open-notify-settings]');
  if (openNotifyBtn) {
    accountActiveTab = 'notify';
    for (const b of $('#account-tabs').querySelectorAll('.subtab')) b.classList.toggle('is-active', b.dataset.accTab === 'notify');
    $('#account-dialog').showModal();
    void renderAccountTab();
    return;
  }
  const copyBtn = event.target.closest('[data-real-copy]');
  if (copyBtn) {
    await copyText(copyBtn.dataset.realCopy, 'Скопировано в буфер обмена');
    return;
  }
  const cliChip = event.target.closest('[data-real-cli-cmd]');
  if (cliChip) {
    const form = cliChip.closest('.detail-section')?.querySelector('[data-real-cli-form]');
    const inp = form?.querySelector('.cli-input');
    if (inp && form) {
      inp.value = cliChip.dataset.realCliCmd;
      form.requestSubmit();
    }
    return;
  }
  const snmpInspBtn = event.target.closest('[data-real-snmp-inspect]');
  if (snmpInspBtn) {
    const slot = Number(snmpInspBtn.dataset.realSnmpInspect);
    const box = $('#real-neighbors-box');
    box.innerHTML = '<p class="form-note">⏳ Глубокий опрос SNMP v2c (System, Enterprise MIB, Wi-Fi, VLAN, порты)…</p>';
    try {
      const res = await api('/api/real/snmp-inspect', 'POST', { slot }, 15000);
      if (!res.online) {
        box.innerHTML = `<p class="failure">SNMP недоступен: ${escapeText(res.error || 'нет ответа UDP 161')}</p>`;
        return;
      }
      const wfTxt = res.wifi ? `<div>📶 <strong>${escapeText(res.wifi.vendor)}</strong>: ${res.wifi.clients} кл.${res.wifi.ssids?.length ? ` · SSID: ${escapeText(res.wifi.ssids.join(', '))}` : ''}${res.wifi.channels?.length ? ` · Ch ${res.wifi.channels.join('/')}` : ''}</div>` : '';
      const vlTxt = res.vlans?.length ? `<div>🏷 VLAN: <code>${res.vlans.join(', ')}</code></div>` : '';
      box.innerHTML = `<div class="specs-box" style="display:block;line-height:1.5;font-size:11.5px">
        <div><strong>Вендор (OID):</strong> ${escapeText(res.vendor)} <code>${escapeText(res.sysObjectId || '')}</code></div>
        <div><strong>Описание:</strong> ${escapeText(res.sysDescr || '—')}</div>
        <div><strong>Роль / Модель:</strong> ${escapeText(res.inferredRole)} → <code>${escapeText(res.recommendedModel || 'generic')}</code></div>
        ${wfTxt}${vlTxt}
      </div>`;
    } catch (err) {
      box.innerHTML = `<p class="failure">${escapeText(err.message)}</p>`;
    }
    return;
  }
  const aiSnmpBtn = event.target.closest('[data-real-ai-snmp]');
  if (aiSnmpBtn) {
    const slot = Number(aiSnmpBtn.dataset.realAiSnmp);
    const nd = nodeById(slot);
    $('#mcp-button')?.click();
    const aiTab = $('#mcp-ai-tabs')?.querySelector('[data-mcp-tab="ai"]');
    aiTab?.click();
    const prompt = `Проанализируй по SNMP реальное устройство "${nd?.name || slot}" (slot=${slot}, IP=${nd?.realAccess?.host || ''}) через инструмент real_snmp_inspect: определи вендора, точную модель и роль (например Wi-Fi точка доступа UniFi), активные радиомодули, SSID, количество клиентов, тегированные VLAN, состояние портов и дай краткое инженерное резюме.`;
    void sendAiPrompt(prompt);
    return;
  }
  const nbBtn = event.target.closest('[data-real-neighbors]');
  if (nbBtn) {
    const slot = Number(nbBtn.dataset.realNeighbors);
    const box = $('#real-neighbors-box');
    box.innerHTML = '<p class="form-note">Опрос LLDP / MNDP…</p>';
    try {
      const res = await api(`/api/real/neighbors/${slot}`, 'GET', null, 10000);
      const list = res.neighbors || [];
      window.__lastRealNeighbors = { slot, list };
      box.innerHTML = list.length
        ? `<ul class="port-list">${list.map((n, idx) => {
          const pLoc = n.localPhysPort || n.interface || '?';
          const pRem = n.remotePhysPort || n.interfaceName || '';
          const hwTxt = (n.board || n.platform || '').replace(/,+$/, '');
          const add = canEditRealGraph() ? `<button type="button" class="button-link" data-real-add-neighbor="${idx}" title="Добавить на карту с точными портами">+ На карту</button>` : '';
          return `<li><code>${escapeText(pLoc)}${pRem ? `→${escapeText(pRem)}` : ''}</code><span class="port-row-peer"><span>${escapeText(n.identity || n.mac)} <small>${escapeText([n.address, hwTxt].filter(Boolean).join(' · '))}</small></span>${add}</span></li>`;
        }).join('')}</ul>`
        : '<p class="form-note">Соседей по LLDP/MNDP не обнаружено.</p>';
    } catch (err) {
      box.innerHTML = `<p class="failure">${escapeText(err.message)}</p>`;
    }
    return;
  }
  const addNbBtn = event.target.closest('[data-real-add-neighbor]');
  if (addNbBtn && window.__lastRealNeighbors) {
    const idx = Number(addNbBtn.dataset.realAddNeighbor);
    const nb = window.__lastRealNeighbors.list[idx];
    if (nb) {
      addNbBtn.disabled = true;
      try {
        const snap = await api('/api/real/neighbors/add', 'POST', { slot: window.__lastRealNeighbors.slot, neighbor: nb });
        apply(snap);
        notify(`Сосед «${nb.identity || nb.address}» добавлен и связан`);
      } catch (err) { notify(err.message); }
      finally { addNbBtn.disabled = false; }
    }
    return;
  }
  const clBtn = event.target.closest('[data-clone-real-personal]');
  if (clBtn && window.confirm('Скопировать реальную топологию (без паролей) в ваш личный граф?')) {
    try {
      await api('/api/real/clone-to-personal', 'POST', {});
      notify('Топология скопирована в «Мой граф»');
    } catch (err) { notify(err.message); }
  }
});

$('#inspector')?.addEventListener('submit', async (event) => {
  const realCliForm = event.target.closest('[data-real-cli-form]');
  if (!realCliForm) return;
  event.preventDefault();
  const slot = Number(realCliForm.dataset.realCliForm);
  const cmd = realCliForm.querySelector('.cli-input')?.value?.trim();
  if (!cmd) return;
  cliState.set(slot, { cmd, output: 'Выполнение…', busy: true });
  renderDetails();
  try {
    const res = await api('/api/real/cli', 'POST', { slot, command: cmd }, 15000);
    cliState.set(slot, { cmd, output: res.output || '(пусто)', busy: false });
  } catch (err) {
    cliState.set(slot, { cmd, output: `Ошибка: ${err.message}`, busy: false });
  }
  renderDetails();
});

// ======================== Smart Real Network Discovery Dialog ========================
let lastScanCandidates = [];

$('#real-scan-btn')?.addEventListener('click', () => {
  for (const id of ['scan-user', 'scan-pass', 'scan-comm']) {
    const field = $(`#${id}`);
    field.disabled = !canEditRealGraph();
    if (field.disabled) field.value = id === 'scan-comm' ? 'public' : '';
  }
  $('#real-scan-dialog').showModal();
});

function buildScanModelOptions(selectedModel) {
  const opts = ['<option value="">Авто (по реальным портам)</option>'];
  for (const m of (modelCatalog || [])) {
    if (m.id === 'CHR') continue;
    opts.push(`<option value="${escapeText(m.id)}" ${m.id === selectedModel ? 'selected' : ''}>MikroTik ${escapeText(m.id)} (${m.ports}п)</option>`);
  }
  for (const m of (designModelCatalog || [])) {
    opts.push(`<option value="${escapeText(m.id)}" ${m.id === selectedModel ? 'selected' : ''}>${escapeText(m.label)} (${m.ports}п)</option>`);
  }
  return opts.join('');
}

$('#real-scan-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  const btn = $('#run-real-scan-btn');
  const applyBtn = $('#apply-real-scan-btn');
  const box = $('#real-scan-results');
  btn.disabled = true;
  applyBtn.hidden = true;
  box.innerHTML = '<p class="form-note">⏳ Идёт обход LLDP/MNDP, Bridge MAC (FDB), ARP и проверка портов управления…</p>';
  try {
    if (!modelCatalog.length) await refreshModels();
    const res = await api('/api/real/scan', 'POST', {
      cidrs: $('#scan-cidrs').value.trim(),
      username: $('#scan-user').value.trim(),
      password: $('#scan-pass').value,
      snmpCommunity: $('#scan-comm').value.trim() || 'public',
      infraOnly: $('#scan-infra-only').checked,
    }, 45000);
    if (res.detectedCidrs?.length) {
      if (!$('#scan-cidrs').value.trim()) {
        $('#scan-cidrs').placeholder = `Подсети роутеров: ${res.detectedCidrs.join(', ')}`;
      }
      const chips = $('#scan-cidr-chips');
      if (chips) {
        const curList = new Set($('#scan-cidrs').value.split(/[,\s]+/).filter(Boolean));
        chips.innerHTML = `<span style="font-size:11px;color:#556f82;align-self:center">Подсети VLAN:</span>` +
          res.detectedCidrs.map((c) => `<button type="button" class="cli-chip ${curList.has(c) ? 'is-active' : ''}" data-toggle-cidr="${escapeText(c)}">${curList.has(c) ? '✓ ' : '+ '}${escapeText(c)}</button>`).join('');
      }
    }
    lastScanCandidates = res.candidates || [];
    if (!lastScanCandidates.length) {
      box.innerHTML = '<p class="form-note">Новых сетевых устройств не найдено. Выберите подсети VLAN выше и нажмите «Сканировать».</p>';
      return;
    }
    const roleMap = {
      camera: '📷 Камера', server: '🖥 Сервер', storage: '💾 NAS', ups: '🔋 ИБП',
      ap: '📶 Wi-Fi', router: '🌐 Роутер', switch: '🔀 Свитч', host: '🖥 Хост',
    };
    applyBtn.hidden = !canEditRealGraph();
    box.innerHTML = `<table class="bom-table" style="width:100%;font-size:12px">
      <thead><tr>
        <th style="width:28px"><input type="checkbox" id="scan-check-all" checked></th>
        <th>Имя / Роль</th>
        <th>IP / MAC</th>
        <th>Модель и порты</th>
        <th>Мониторинг</th>
        <th>Точные физические связи</th>
      </tr></thead>
      <tbody>
        ${lastScanCandidates.map((c, idx) => {
          const ulTxt = (c.uplinks || []).map((u) => `${u.srcName}:${u.localIf} ↔ ${u.remoteIf || 'eth0'}`).join(', ') || '—';
          const stBadge = c.existingId ? '<span class="badge">Уже на карте</span>' : '<span class="badge live">Новое</span>';
          const rLabel = roleMap[c.role] || c.role || '';
          const protoTxt = c.liveVerified ? `🟢 ${c.protocol}:${c.port} ✓` : `${c.protocol}:${c.port}${c.openPorts?.length ? ` [${c.openPorts.join(',')}]` : ''}`;
          return `<tr data-scan-idx="${idx}">
            <td><input type="checkbox" class="scan-row-chk" value="${idx}" checked></td>
            <td><input class="scan-row-name" value="${escapeText(c.name)}" style="width:130px;padding:3px 6px;font-size:12px"><div style="margin-top:2px">${stBadge} <small>${escapeText(rLabel)} · ${escapeText(c.via)}</small></div></td>
            <td><code>${escapeText(c.ip || '—')}</code><br><small style="color:#668092">${escapeText(c.mac || '')}</small></td>
            <td><select class="scan-row-model" style="max-width:220px;font-size:12px">${buildScanModelOptions(c.model)}</select><br><small style="color:#668092">${escapeText(c.board || c.vendor || '')} · ${c.portsCount} физ.п.</small></td>
            <td><code>${escapeText(protoTxt)}</code></td>
            <td><code>${escapeText(ulTxt)}</code></td>
          </tr>`;
        }).join('')}
      </tbody>
    </table>`;
    $('#scan-check-all')?.addEventListener('change', (ev) => {
      for (const ch of box.querySelectorAll('.scan-row-chk')) ch.checked = ev.target.checked;
    });
  } catch (err) {
    box.innerHTML = `<p class="failure">${escapeText(err.message)}</p>`;
  } finally {
    btn.disabled = false;
  }
});

$('#scan-cidr-chips')?.addEventListener('click', (event) => {
  const btn = event.target.closest('[data-toggle-cidr]');
  if (!btn) return;
  const cidr = btn.dataset.toggleCidr;
  const inp = $('#scan-cidrs');
  const list = inp.value.split(/[,\s]+/).filter(Boolean);
  const idx = list.indexOf(cidr);
  if (idx >= 0) list.splice(idx, 1);
  else list.push(cidr);
  inp.value = list.join(', ');
  btn.classList.toggle('is-active', idx < 0);
  btn.textContent = `${idx < 0 ? '✓ ' : '+ '}${cidr}`;
});

$('#apply-real-scan-btn')?.addEventListener('click', async () => {
  const btn = $('#apply-real-scan-btn');
  const box = $('#real-scan-results');
  const items = [];
  for (const row of box.querySelectorAll('tr[data-scan-idx]')) {
    const chk = row.querySelector('.scan-row-chk');
    if (!chk?.checked) continue;
    const idx = Number(row.dataset.scanIdx);
    const base = lastScanCandidates[idx];
    if (!base) continue;
    items.push({
      ...base,
      detectedModel: base.model,
      name: row.querySelector('.scan-row-name')?.value.trim() || base.name,
      model: row.querySelector('.scan-row-model')?.value || '',
    });
  }
  if (!items.length) {
    notify('Выберите хотя бы одно устройство');
    return;
  }
  btn.disabled = true;
  try {
    const snap = await api('/api/real/scan/apply', 'POST', { items }, 35000);
    apply(snap);
    $('#real-scan-dialog').close();
    notify(`Импортировано/обновлено устройств: ${items.length}`);
  } catch (err) {
    notify(err.message);
  } finally {
    btn.disabled = false;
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
    resetAiChat();
    document.body.classList.remove('is-real-scope');
    $('#bom-csv-download').href = '/api/design/bom?format=csv&scope=personal';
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
            <option value="shared" ${workspaceScope === 'shared' ? 'selected' : ''}>🌐 Общий стенд</option>
            <option value="personal" ${workspaceScope === 'personal' ? 'selected' : ''}>👤 Мой личный граф</option>
            <option value="real" ${workspaceScope === 'real' ? 'selected' : ''}>📡 Мониторинг</option>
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
          <td>${s.scope === 'personal' ? '👤 Личный' : s.scope === 'real' ? '📡 Мониторинг' : '🌐 Общий'}</td>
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
    workspaceScope = view.lab.scope;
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
// Built-in AI Assistant Chat + Provider Config inside #mcp-dialog
let aiConfigState = null;
let aiChatHistory = [];
let aiChatRequest = null;

function resetAiChat() {
  aiChatRequest = null;
  aiChatHistory = [];
  $('#ai-chat-send').disabled = false;
  $('#ai-chat-input').disabled = false;
  $('#ai-chat-input').value = '';
  renderAiChatMessages();
}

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
    const target = { shared: 'Общий стенд', personal: 'Мой граф · только чтение', real: 'Мониторинг · только чтение' }[workspaceScope];
    box.innerHTML = `<p class="form-note">Выбран граф «${target}». ИИ использует доступные для вашей роли инструменты этого графа.</p>`;
    return;
  }
  box.innerHTML = aiChatHistory.map((m) => {
    const toolsHtml = m.toolCalls?.length
      ? `<div class="ai-tools-log">🔧 MCP: ${escapeText(m.toolCalls.map((t) => `${t.name}(${t.ok ? 'ok' : 'err'})`).join(', '))}</div>`
      : '';
    const p = m.proposal;
    const review = p && p.scope === workspaceScope ? `<section class="ai-review">
      <strong>Общий стенд · ${escapeText(p.target || p.tool)}</strong>
      <p>Сейчас</p><pre>${escapeText(JSON.stringify(p.before, null, 2))}</pre>
      <p>Предложено · ${escapeText(p.tool)}</p><pre>${escapeText(JSON.stringify(p.requested, null, 2))}</pre>
      <div class="dialog-actions"><button type="button" class="button confirm" data-ai-apply="${escapeText(p.id)}">Применить</button>
      <button type="button" class="button light" data-ai-cancel="${escapeText(p.id)}">Отклонить</button></div>
    </section>` : '';
    return `<div class="ai-msg ${m.role}">${escapeText(m.content)}${toolsHtml}${review}</div>`;
  }).join('');
  box.scrollTop = box.scrollHeight;
}

async function sendAiPrompt(text) {
  const clean = (text || '').trim();
  if (!clean || !authState.authenticated || aiChatRequest) return;
  const request = {};
  aiChatRequest = request;
  aiChatHistory.push({ role: 'user', content: clean });
  renderAiChatMessages();
  $('#ai-chat-send').disabled = true;
  $('#ai-chat-input').disabled = true;
  try {
    const res = await api('/api/ai/chat', 'POST', {
      requestId: Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-'),
      messages: aiChatHistory.map((m) => ({ role: m.role, content: m.content })),
    }, 65000);
    if (aiChatRequest === request) {
      aiChatHistory.push({ role: 'assistant', content: res.reply || '(пустой ответ)', toolCalls: res.toolCalls || [], proposal: res.proposal });
    }
  } catch (err) {
    if (aiChatRequest === request) {
      aiChatHistory.push({ role: 'assistant', content: `❌ Ошибка ИИ: ${err.message}` });
    }
  } finally {
    if (aiChatRequest === request) {
      aiChatRequest = null;
      $('#ai-chat-send').disabled = false;
      $('#ai-chat-input').disabled = false;
      renderAiChatMessages();
      $('#ai-chat-input').focus();
    }
  }
}

$('#ai-chat-messages')?.addEventListener('click', async (event) => {
  const button = event.target.closest('[data-ai-apply], [data-ai-cancel]');
  if (!button || workspaceScope !== 'shared' || !authState.authenticated) return;
  const id = button.dataset.aiApply || button.dataset.aiCancel;
  const entry = aiChatHistory.find((m) => m.proposal?.id === id);
  if (!entry) return;
  if (button.dataset.aiCancel) {
    delete entry.proposal;
    entry.content = 'Предложение отклонено.';
    renderAiChatMessages();
    return;
  }
  const session = authState;
  for (const btn of button.closest('.ai-review').querySelectorAll('button')) btn.disabled = true;
  try {
    await api('/api/ai/confirm', 'POST', { id }, 20000);
    delete entry.proposal;
    entry.content = 'Изменение общего стенда применено.';
    if (session === authState && workspaceScope === 'shared') await refreshLab();
  } catch (err) {
    if (session === authState) notify(err.message);
  } finally {
    if (session === authState) renderAiChatMessages();
  }
});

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
  if (event.target.closest('#ai-clear-chat')) resetAiChat();
});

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
    : `<p class="form-note">${canEditRealGraph() ? 'Задайте IP и протокол, затем нажмите «Сохранить и опросить».' : 'Устройство ещё не опрашивалось.'}</p>`;
  const livePortsCount = mon?.ports ? Object.keys(mon.ports).length : 0;
  const userVal = proto === 'snmp-v2c'
    ? (acc.snmpCommunity && acc.snmpCommunity !== '********' ? acc.snmpCommunity : (acc.hasCommunity ? '' : 'public'))
    : (acc.username || 'admin');
  return `<div class="detail-section" data-real-access-form="${node.id}"><h4>🔌 Доступ и мониторинг</h4>
    ${liveInfo}
    ${livePortsCount ? `<p class="form-note">Опрошено портов: ${livePortsCount} (UP: ${Object.values(mon.ports).filter((p) => p.up).length})</p>` : ''}
    ${canEditRealGraph() ? `<div class="form-row-2" style="gap:6px;margin-top:6px">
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
    </div>` : ''}
    ${acc.host && canRunRealDiagnostics() ? `<div class="action-pair" style="margin-top:6px">
      ${['mikrotik-api', 'mikrotik-rest'].includes(proto) ? `<button type="button" class="button light" data-real-neighbors="${node.id}">📡 Соседи</button>` : ''}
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
  const canEdit = canEditRealGraph();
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
    const dot = lp ? (lp.up ? '🟢' : (lp.disabled || lp.up == null ? '⚪' : '🔴')) : '';
    const rate = lp && (lp.rxBps != null || lp.txBps != null) ? ` ↓${formatBps(lp.rxBps || 0)} ↑${formatBps(lp.txBps || 0)}` : '';
    const alias = lm && lm.name !== label ? ` (${lm.name})` : '';
    const cmt = lp?.comment ? ` · ${lp.comment}` : '';
    return `<li><code>${dot ? `${dot} ` : ''}${escapeText(label + alias)}</code>${cable
      ? `<span class="port-row-peer">
           ${peerNode ? `<a href="#node-${peerNode.id}" data-focus-node="${peerNode.id}">${escapeText(portLabel(peer))}</a>` : 'Неизвестный порт'}
           ${canEdit ? `<button type="button" class="unlink-mini" data-unlink-id="${cable.id}" title="Отключить кабель">${icon('close')}</button>` : ''}
         </span>`
      : `<span style="font-size:11px;color:#556f82">${escapeText((rate + cmt).trim() || (lp ? (lp.up == null ? 'Нет статуса' : lp.up ? 'UP' : 'DOWN') : 'Свободен'))}</span>`}</li>`;
  });
  const cli = cliState.get(node.id) || { cmd: '/ip/address/print', output: '', busy: false };
  const canCli = canRunRealDiagnostics() && !!host && ['mikrotik-api', 'mikrotik-rest', 'mikrotik-ssh'].includes(proto);
  const wf = mon?.wifi;
  const wifiSection = wf ? `<div class="detail-section">
    <h4>📡 Wi-Fi радио и SSID (${escapeText(wf.vendor || 'SNMP')})</h4>
    <p class="form-note" style="color:#065f46;font-weight:600">📶 Клиентов: ${wf.clients ?? 0}${wf.ssids?.length ? ` · SSID: ${escapeText(wf.ssids.join(', '))}` : ''}${wf.channels?.length ? ` · Каналы: ${wf.channels.join(', ')}` : ''}</p>
    ${mon.vlans?.length ? `<p class="form-note">Тегированные VLAN на точке: <code>${mon.vlans.join(', ')}</code></p>` : ''}
    ${wf.radios?.length ? `<ul class="port-list" style="margin-top:4px">${wf.radios.map((r) => `<li><code>${escapeText(r.name)} (${escapeText(r.band)})</code><span>${r.clients} кл. · эфир ${r.cuPct}%</span></li>`).join('')}</ul>` : ''}
  </div>` : (mon?.vlans?.length ? `<div class="detail-section"><h4>Активные VLAN (SNMP)</h4><p class="form-note"><code>${mon.vlans.join(', ')}</code></p></div>` : '');
  const al = node.realAlerts || {};
  const alertsSection = canEdit ? `<div class="detail-section" data-real-alerts-form="${node.id}">
    <h4>🔔 Уведомления (устройство и порты)</h4>
    <div style="display:flex;flex-wrap:wrap;gap:8px;font-size:12px;margin-bottom:6px">
      <label class="port-choice"><input id="real-al-down" type="checkbox" ${al.notifyDown !== false ? 'checked' : ''}><span>Падение</span></label>
      <label class="port-choice"><input id="real-al-rec" type="checkbox" ${al.notifyRecovery !== false ? 'checked' : ''}><span>Восстановление</span></label>
      <label class="port-choice"><input id="real-al-allports" type="checkbox" ${al.watchAllUpPorts ? 'checked' : ''}><span>Все UP-порты</span></label>
    </div>
    <label style="font-size:11px;display:block;margin-bottom:6px">Важные порты (через запятую)
      <input id="real-al-ports" value="${escapeText((al.watchPorts || []).join(', '))}" placeholder="ether2, ether3, sfp-sfpplus1">
    </label>
    <div class="form-row-2" style="gap:6px;margin-bottom:8px">
      <label style="font-size:11px">Порог CPU % (0=выкл)<input id="real-al-cpu" type="number" min="0" max="100" value="${al.cpuThreshold || 0}"></label>
      <label style="font-size:11px">Порог °C (0=выкл)<input id="real-al-temp" type="number" min="0" max="150" value="${al.tempThreshold || 0}"></label>
    </div>
    <div class="action-pair">
      <button type="button" class="button light" data-save-real-alerts="${node.id}">Сохранить уведомления</button>
      ${authState.user?.role === 'admin' ? '<button type="button" class="button light" data-open-notify-settings title="Общие настройки каналов доставки Telegram и SMTP">⚙ Telegram / SMTP</button>' : ''}
    </div>
  </div>` : '';
  root.innerHTML = `<div class="details-banner">
      <span class="detail-icon ${kindOf(node)}">${icon(tierOf(node) === 'wifi' ? 'wifi' : (kindOf(node) === 'device' ? 'switch' : 'router'))}</span>
      <div><h3>${escapeText(node.name)}</h3><p class="device-comment">${escapeText(subtitleOf(node))}</p></div>
    </div>
    <div class="details-status">
      <span class="details-status-left"><i class="status-dot ${statusCls}"></i>${statusTxt}</span>
      ${canEdit ? '<button type="button" class="button-link" data-action="name">Изменить</button>' : ''}
    </div>
    ${renderGhostJumpBanner(node)}
    ${host ? `<div class="action-pair" style="margin-bottom:8px">
      <a class="button light" href="${escapeText(webUrl)}" target="_blank" rel="noopener noreferrer">WebFig ${icon('external')}</a>
      <button type="button" class="button light" data-real-copy="${escapeText(host)}">WinBox IP</button>
      <button type="button" class="button light" data-real-copy="ssh ${escapeText(acc.username || 'admin')}@${escapeText(host)}">SSH</button>
    </div>` : ''}
    ${wifiSection}
    ${renderRealAccessSection(node)}
    ${alertsSection}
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
        <input class="cli-input" value="${escapeText(cli.cmd)}" placeholder="/ip/address/print" spellcheck="false" autocomplete="off" ${canEdit ? '' : 'readonly'}>
        <button type="submit" class="button confirm" ${cli.busy ? 'disabled' : ''}>${cli.busy ? '…' : 'Выполнить'}</button>
      </form>
      ${cli.output ? `<pre class="cli-output">${escapeText(cli.output)}</pre>` : ''}
    </div>` : ''}
    <div class="detail-section"><h4>Интерфейсы (${node.ports.length})</h4><ul class="port-list">${livePorts.join('')}</ul>
      ${canEdit ? '<button class="button light details-action" data-action="ports" style="margin-top:6px">Настроить порты</button>' : ''}
    </div>
    ${canEdit ? `${renderNodeGroupSection(node)}
    <div class="detail-section"><button class="button delete-action" data-action="delete">${icon('trash')}Удалить устройство</button></div>` : ''}`;
  if (!canEdit) root.insertAdjacentHTML('beforeend', renderRackNodeSection(node));
}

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
