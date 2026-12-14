'use strict';

const removeDeviceDialog = $('#remove-device');
let devicesToRemove = [];

function openRemoveDevices(nodes) {
  const group = nodes.length > 1;
  const names = nodes.map((node) => node.name).join(', ');
  const diskNote = nodes.some((node) => ['router', 'qemu'].includes(kindOf(node))) ? ' Существующие диски сохранятся в каталоге recovery/ на сервере.' : '';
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

function canEditProjects() {
  return workspaceScope === 'shared' && canEditWorkspace();
}

function renderConfigurationControls() {
  const active = startable().some((node) => !['stopped', 'error'].includes(node.status));
  const editingBlocked = configurationBusy || !canEditProjects();
  const blocked = active || editingBlocked;
  const downloadAllowed = canOperateLab();
  $('#configuration-running').hidden = !active;
  $('#download-configuration').setAttribute('aria-disabled', String(active || configurationBusy || !downloadAllowed));
  $('#choose-configuration').disabled = blocked;
  $('#save-configuration').disabled = blocked;
  $('#new-configuration-folder').disabled = editingBlocked;
  $('#new-folder-form button').disabled = editingBlocked;
  $('#load-catalog-entry').disabled = blocked || !configurationDetails;
  $('#delete-catalog-entry').disabled = editingBlocked || !configurationSelection;
  const folderButton = $('#delete-catalog-folder');
  folderButton.hidden = !configurationFolder || !!configurationSelection;
  folderButton.disabled = editingBlocked || !emptyConfigurationFolders.has(configurationFolder);
  $('#delete-catalog-entry').hidden = !folderButton.hidden;
  $('#load-catalog-entry').hidden = !folderButton.hidden;
  configurationDestination.disabled = editingBlocked || !configurationSelection;
  configurationList.querySelectorAll('button').forEach((button) => {
    button.disabled = configurationBusy || (editingBlocked && button.classList.contains('catalog-rename-button'));
  });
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
  if (details) info.textContent += ` · Дисков: ${details.diskCount || 0}`;
  if (details?.version === 1) info.textContent += ' · Архив v1 без дисков QEMU и именованных снимков';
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
  if (configurationBusy || workspaceScope !== 'shared') return;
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
  if (snapshot.scope !== workspaceScope || workspaceScope !== 'shared') return 'Общий стенд загружен.';
  armed = null;
  selected = null;
  nodeSelection.clear();
  shownCredentials = null;
  apply(snapshot);
  render();
  return 'Стенд загружен.';
}

$('#configurations').addEventListener('click', () => {
  if (workspaceScope !== 'shared') return;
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
  if (!canEditProjects() || !file || !window.confirm(`Загрузить «${file.name}» и заменить общий стенд со всеми его дисками? Убедитесь, что у вас есть резервная копия.`)) return;
  void configurationOperation('Проверяем архив и загружаем стенд…', async () => {
    const scope = workspaceScope;
    const session = authState;
    const upload = async (legacy = false) => {
      if (scope !== workspaceScope || session !== authState || !session.authenticated) return '';
      const response = await fetch('/api/lab/archive', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/zip',
          'X-Workspace': scope,
          ...(legacy ? { 'X-Allow-Legacy-Archive': '1' } : {}),
          ...(session.csrfToken ? { 'X-CSRF-Token': session.csrfToken } : {}),
        },
        body: file,
      });
      const snapshot = await response.json();
      if (scope !== workspaceScope || session !== authState || !session.authenticated) return '';
      if (!legacy && response.status === 409 && snapshot.error?.startsWith('Старый архив v1')) {
        if (window.confirm(snapshot.error)) return upload(true);
        return 'Загрузка отменена.';
      }
      if (!response.ok) throw new Error(snapshot.error || `HTTP ${response.status}`);
      return restoreSnapshot(snapshot);
    };
    return upload();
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
  if (configurationBusy || !canEditProjects() || !button) return;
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
  if (!canEditProjects() || !entry || entry.folder === folder) return;
  void configurationOperation('Перемещаем конфигурацию…', async () => {
    const moved = await api(configurationPath(entry), 'PATCH', { folder });
    await refreshConfigurations(moved);
    return 'Конфигурация перемещена.';
  }).then(() => configurationList.querySelector('[data-configuration][aria-current=true]')?.focus());
}

configurationList.addEventListener('pointerdown', (event) => {
  if (event.button !== 0 || event.pointerType === 'touch' || configurationBusy || !canEditProjects()) return;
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
  if (!entry || !window.confirm(`Загрузить «${entry.name}» и заменить общий стенд со всеми его дисками? Убедитесь, что у вас есть резервная копия.`)) return;
  const allowLegacy = configurationDetails?.version === 1;
  if (allowLegacy && !window.confirm('Архив v1 не содержит дисков QEMU и именованных снимков. Продолжить с отдельной резервной копией?')) return;
  void configurationOperation('Проверяем архив и загружаем стенд…', async () =>
    restoreSnapshot(await api(configurationPath(entry, '/load'), 'POST', { allowLegacy }, 0)));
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
  const pool = imageState.images.filter((item) => vendorOnly ? item.vendor !== 'chr' : item.vendor === 'chr');
  const options = pool.map((item) => {
    const label = `${item.version} (${item.id})${item.isDefault ? ' · по умолчанию' : ''}`;
    return new Option(label, item.id, false, item.id === selectedId);
  });
  if (selectedId && !pool.some((item) => item.id === selectedId)) {
    options.unshift(new Option(`${selectedId} · нет в каталоге`, selectedId, true, true));
  }
  if (!options.length) {
    options.push(new Option(
      vendorOnly ? 'Нет образов ОС — скачайте или загрузите в «Прошивках»' : 'Скачать Stable автоматически при запуске',
      '',
      true,
      true
    ));
  }
  select.replaceChildren(...options);
  if (selectedId) {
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
  const isLabPc = kind === 'pc' && workspaceScope === 'shared';
  $('#new-ports').value = defaultPorts;
  $('#new-ports').max = isLabPc ? '4' : '54';
  $('#new-ports').readOnly = fixedModel;
  $('#new-ports-field').hidden = kind === 'nat';
  $('#new-ports').disabled = $('#new-ports-field').hidden;
  $('#new-pc-ports-help').hidden = !isLabPc;
  const isReal = workspaceScope === 'real';
  const hasImage = !isReal && (kind === 'router' || kind === 'qemu');
  $('#new-chr-fields').hidden = isReal;
  $('#new-image-field').hidden = !hasImage;
  $('#new-image').disabled = !hasImage;
  $('#new-config-field').hidden = isReal || kind !== 'router';
  $('#new-config').disabled = isReal || kind !== 'router';
  const realBox = $('#new-real-fields');
  if (realBox) realBox.hidden = !(isReal && (kind === 'router' || kind === 'device'));
  if (kind === 'router') {
    populateImageSelect($('#new-image'), imageState.default);
    populateConfigSelect($('#new-config'));
  } else if (kind === 'qemu') {
    const opts = [new Option(profile?.recommendedFeed ? `Авто (${profile.recommendedFeed})` : 'Выберите образ…', '', true, true)];
    for (const img of (imageState.images || []).filter((item) => item.vendor !== 'chr')) {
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
  if ($('#new-real-host')) {
    $('#new-real-proto').value = 'mikrotik-api';
    $('#new-real-port').value = '8728';
    $('#new-real-host').value = '';
    $('#new-real-user').value = 'admin';
    $('#new-real-pass').value = '';
    $('#new-real-poll').checked = true;
  }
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
$('#new-real-proto')?.addEventListener('change', () => {
  const proto = $('#new-real-proto').value;
  const defPorts = { 'mikrotik-api': 8728, 'mikrotik-rest': 443, 'mikrotik-ssh': 22, 'snmp-v2c': 161, 'tcp-ping': 80 };
  $('#new-real-port').value = String(defPorts[proto] || 8728);
  if (proto === 'snmp-v2c' && $('#new-real-user').value === 'admin') $('#new-real-user').value = 'public';
  if (proto !== 'snmp-v2c' && $('#new-real-user').value === 'public') $('#new-real-user').value = 'admin';
});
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
    if (workspaceScope === 'real' && $('#new-real-host')?.value.trim()) {
      const proto = $('#new-real-proto').value;
      const userVal = $('#new-real-user').value.trim();
      payload.realAccess = {
        protocol: proto,
        port: +($('#new-real-port').value || 8728),
        host: $('#new-real-host').value.trim(),
        username: proto === 'snmp-v2c' ? '' : userVal,
        snmpCommunity: proto === 'snmp-v2c' ? (userVal || 'public') : 'public',
        password: $('#new-real-pass').value,
        pollEnabled: !!$('#new-real-poll').checked,
      };
    }
    if (currentGroupId) payload.groupId = currentGroupId;
    const snapshot = await change('/api/nodes', 'POST', payload, false);
    $('#new-device').close();
    const createdNode = snapshot.nodes.find((node) => node.name === name);
    if (createdNode) {
      select('node', createdNode.id);
      if (workspaceScope === 'real' && payload.realAccess?.host) {
        api('/api/real/poll', 'POST', { slot: createdNode.id }, 15000).then((polled) => apply(polled)).catch(() => {});
      }
    }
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
  if (event.shiftKey) return;
  if (event.ctrlKey || event.metaKey || (event.deltaX === 0 && event.deltaY !== 0)) {
    event.preventDefault();
    const factor = event.deltaMode === 1
      ? (event.deltaY < 0 ? 1.12 : 1 / 1.12)
      : Math.pow(1.0018, -Math.max(-180, Math.min(180, event.deltaY)));
    zoom(factor, event.clientX, event.clientY);
  }
}, { passive: false });
$('#zoom-in').addEventListener('click', () => zoom(1.19));
$('#zoom-out').addEventListener('click', () => zoom(1 / 1.19));
$('#fit').addEventListener('click', () => {
  autoFit = true;
  sizeWorld();
  viewport.scrollTo(0, 0);
});
new ResizeObserver(() => window.requestAnimationFrame(sizeWorld)).observe(viewport);

let settingsRequest = null;

function currentSettings(request) {
  return settingsRequest === request && request.auth === authState && authState.authenticated &&
    request.scope === workspaceScope && $('#node-settings').open;
}

async function loadScript(request) {
  const text = $('#script-content');
  const error = $('#settings-error');
  const submit = $('#settings-form [type=submit]');
  const retry = $('#retry-script');
  submit.disabled = true;
  text.disabled = true;
  text.value = '';
  text.placeholder = 'Загрузка…';
  error.hidden = true;
  retry.hidden = true;
  try {
    const response = await api(`/api/nodes/${request.id}/script`);
    if (!currentSettings(request)) return;
    if (typeof response.script !== 'string' || !response.revision) throw new Error('Неполный ответ сервера');
    request.revision = response.revision;
    request.original = response.script;
    text.value = response.script;
    text.placeholder = '';
    text.disabled = false;
    submit.disabled = false;
    text.focus();
  } catch (err) {
    if (!currentSettings(request)) return;
    text.placeholder = '';
    error.textContent = `Не удалось прочитать скрипт. ${err.message}`;
    error.hidden = false;
    retry.hidden = false;
  }
}

$('#retry-script').addEventListener('click', () => {
  if (settingsRequest?.mode === 'script' && currentSettings(settingsRequest)) void loadScript(settingsRequest);
});

async function openSettings(id, mode) {
  const node = nodeById(id);
  const dialog = $('#node-settings');
  if (!node || (mode === 'script' && workspaceScope !== 'shared')) return;
  const request = { id, mode, scope: workspaceScope, auth: authState };
  settingsRequest = request;
  $('#settings-form [type=submit]').disabled = mode === 'script';
  $('#retry-script').hidden = true;
  dialog.dataset.id = id;
  dialog.dataset.mode = mode;
  const titles = {
    name: 'Редактировать устройство',
    ports: 'Порты',
    script: 'Скрипт запуска',
    image: node.kind === 'qemu' ? 'Смена образа ОС' : 'Смена прошивки CHR',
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
  $('#script-content').value = '';
  if (mode === 'script') {
    dialog.showModal();
    await loadScript(request);
    return;
  }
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
    $('#settings-recreate-disk').checked = false;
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
  if (request !== settingsRequest || request.auth !== authState || request.scope !== workspaceScope) return;
  dialog.showModal();
  if (mode === 'name') name.select();
}

$('#cancel-settings').addEventListener('click', () => $('#node-settings').close());
$('#settings-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const dialog = $('#node-settings');
  const error = $('#settings-error');
  const submit = event.currentTarget.querySelector('[type=submit]');
  const request = settingsRequest;
  if (submit.disabled || !request || !currentSettings(request)) return;
  if (request.mode === 'script') {
    if (!request.revision) return;
    const script = $('#script-content').value;
    if (script === request.original) {
      dialog.close();
      return;
    }
    if (request.original && !script.trim() && !window.confirm('Очистить текущий скрипт запуска CHR?')) return;
  }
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
      settings = { script: $('#script-content').value, scriptRevision: request.revision };
  }
  try {
    if (settings.script !== undefined && new TextEncoder().encode(settings.script).length > 65536) {
      throw new Error('Скрипт должен занимать до 64 КиБ текста');
    }
    await change(`/api/nodes/${request.id}/settings`, 'PATCH', settings, false);
    if (currentSettings(request)) dialog.close();
  } catch (failure) {
    if (!currentSettings(request)) return;
    error.textContent = failure.message;
    error.hidden = false;
  } finally {
    if (settingsRequest === request) submit.disabled = false;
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
  pcOutput.textContent = 'Команды: ip, dhcp [ethN], ping, traceroute, port, curl, help.\n';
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
    const isChr = img.vendor === 'chr';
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
        ...(authState?.csrfToken ? { 'X-CSRF-Token': authState.csrfToken } : {}),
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
  const isAdmin = authState.user?.role === 'admin';
  $('#mcp-enabled').checked = !!cfg.enabled;
  $('#mcp-require-auth').checked = !!cfg.require_auth;
  $('#mcp-enabled').disabled = !isAdmin;
  $('#mcp-require-auth').disabled = !isAdmin;
  $('#mcp-http-url').value = httpUrl;
  $('#mcp-sse-url').value = sseUrl;
  $('#mcp-token').value = cfg.token || '';
  $('#mcp-token-row').hidden = !isAdmin;
  $('#mcp-client-json').parentElement.hidden = !isAdmin;
  $('[data-copy-target="mcp-client-json"]').hidden = !isAdmin;
  const serverEntry = { url: httpUrl, headers: { Authorization: `Bearer ${cfg.token || '<API_TOKEN>'}` } };
  $('#mcp-client-json').value = JSON.stringify({ mcpServers: { 'mikrotik-lab': serverEntry } }, null, 2);
  const gwBtn = $('#mcp-gateway-dashboard');
  if (gwBtn) gwBtn.hidden = !cfg.gatewayReady || !['admin', 'engineer'].includes(authState.user?.role);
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
  const session = authState;
  mcpDialog.showModal();
  try {
    const [mcpCfg, aiCfg] = await Promise.all([api('/api/mcp'), api('/api/ai/config')]);
    if (authState !== session || !session.authenticated) return;
    renderMcpDialog(mcpCfg);
    renderAiConfig(aiCfg);
  } catch (error) {
    notify(error.message);
  }
});

for (const id of ['mcp-enabled', 'mcp-require-auth']) {
  $(`#${id}`).addEventListener('change', async () => {
    const session = authState;
    try {
      const cfg = await api('/api/mcp', 'PATCH', {
        enabled: $('#mcp-enabled').checked,
        require_auth: $('#mcp-require-auth').checked,
      });
      if (authState === session && session.authenticated) renderMcpDialog(cfg);
    } catch (error) {
      notify(error.message);
    }
  });
}

$('#mcp-regen-token').addEventListener('click', async () => {
  if (!window.confirm('Сгенерировать новый Bearer-токен? Старый перестанет работать.')) return;
  const session = authState;
  try {
    const cfg = await api('/api/mcp/token', 'POST', {});
    if (authState !== session || !session.authenticated) return;
    renderMcpDialog(cfg);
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
  const failed = capsmanState.errors || {};
  const warnings = Object.entries(failed).map(([menu, reason]) =>
    `<li><code>/${escapeText(menu)}</code> · ${escapeText(reason)}</li>`).join('');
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
    ${warnings ? `<div class="form-error" role="alert">Не удалось прочитать разделы RouterOS. Данные в них неизвестны.<ul>${warnings}</ul></div>` : ''}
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
        <h4>CAPsMAN Manager <span class="badge ${mgrEnabled ? '' : 'warn'}">${failed['interface/wifi/capsman'] ? 'Нет данных' : mgrEnabled ? 'Включён' : 'Выключен'}</span></h4>
        <small class="form-note">Интерфейсы: ${escapeText(mgr.interfaces || 'all')} · Сертификат CA: ${escapeText(mgr['ca-certificate'] || 'auto')}</small>
        <div class="action-pair" style="margin-top:8px">
          <button type="button" class="button ${mgrEnabled ? 'light' : 'confirm'}" data-capsman-mgr="${!mgrEnabled}" ${failed['interface/wifi/capsman'] ? 'disabled' : ''}>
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
        <h4>CAP Client (Точка доступа) <span class="badge ${capEnabled ? '' : 'warn'}">${failed['interface/wifi/cap'] ? 'Нет данных' : capEnabled ? 'CAP активен' : 'Локально'}</span></h4>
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
        <small class="form-note" style="display:block;margin-top:8px">Локальные радиоинтерфейсы: ${failed['interface/wifi'] ? 'нет данных' : radios.length ? escapeText(radios.map((r) => `${r.name}${r.disabled === 'true' ? ' (off)' : ''}`).join(', ')) : 'нет локального Wi-Fi чипа (CHR — режим CAPsMAN контроллера)'}</small>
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

