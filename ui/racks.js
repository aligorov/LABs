'use strict';

/* Physical rack inventory and elevation panel. Backend source of truth is /api/design/racks. */
let rackInventoryState = { racks: [], availableNodes: [] };
let rackSelectedId = null;
let rackPendingNodeId = null;
let rackPendingUnit = null;
let rackRequest = 0;
let rackContext = '';
let rackBusy = false;

const rackEsc = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
const rackNum = (value, fallback = 0) => value !== '' && value != null && Number.isFinite(Number(value)) ? Number(value) : fallback;
const rackCanEdit = () => {
  if (typeof guestShareToken !== 'undefined' && guestShareToken) return false;
  return Boolean(authState.user && (workspaceScope === 'personal' || ['admin', 'engineer'].includes(authState.user.role)));
};
const rackIsGuest = () => typeof guestShareToken !== 'undefined' && Boolean(guestShareToken);
const rackContextKey = () => rackIsGuest() ? `guest:${guestShareToken}` : `${authState.user?.id || ''}:${authState.csrfToken || ''}:${workspaceScope}`;

function rackNormalise(raw) {
  if (!raw || typeof raw !== 'object') return { racks: [], availableNodes: [] };
  return {
    racks: Array.isArray(raw.racks) ? raw.racks : [],
    availableNodes: Array.isArray(raw.availableNodes) ? raw.availableNodes : [],
    availableGroups: Array.isArray(raw.availableGroups) ? raw.availableGroups : [],
    selectedRackId: raw.selectedRackId || null,
  };
}

function rackSelected() {
  return rackInventoryState.racks.find((rack) => String(rack.id) === String(rackSelectedId)) || null;
}

function rackPowerLabel(watts) {
  const value = Math.round(rackNum(watts));
  return value < 0 ? `ИБП ${-value} Вт` : value ? `${value} Вт` : '—';
}

function rackSummary(rack) {
  const used = rackNum(rack.usedUnits);
  const total = rackNum(rack.rackUnits, 42);
  const power = Math.round(rackNum(rack.powerUsedW));
  const budget = rackNum(rack.powerBudgetW, null);
  return `<div class="rack-summary-row">
    <span class="rack-stat"><strong>${used} / ${total}U</strong><small>занято</small></span>
    <span class="rack-stat"><strong>${rackNum(rack.freeUnits, total - used)}U</strong><small>свободно</small></span>
    <span class="rack-stat${budget != null && rackNum(rack.powerUsedW) > budget ? ' is-warning' : ''}"><strong>${budget != null ? `${power} / ${budget}` : power} Вт</strong><small>${budget != null ? 'оценка / бюджет' : 'оценка нагрузки'}</small></span>
    <span class="rack-stat"><strong>${Math.round(rackNum(rack.upsW))} Вт</strong><small>мощность ИБП</small></span>
  </div>`;
}

function rackPlacementAt(rack) {
  const map = new Map();
  for (const placement of rack?.placements || []) {
    const unit = rackNum(placement.unit);
    const top = rackNum(placement.topUnit);
    const height = rackNum(placement.height);
    if (unit < 1 || top - unit + 1 !== height) continue;
    for (let u = unit; u <= Math.min(top, rack.rackUnits); u += 1) {
      const occupied = map.get(u) || [];
      occupied.push(placement);
      map.set(u, occupied);
    }
  }
  return map;
}

function rackElevation(rack) {
  const capacity = Math.max(1, Math.min(60, rackNum(rack?.rackUnits, 42)));
  const at = rackPlacementAt(rack);
  const editable = rackCanEdit();
  const tag = editable ? 'button' : 'div';
  const rows = [];
  for (let u = capacity; u >= 1; u -= 1) {
    const row = capacity - u + 1;
    const occupied = at.get(u) || [];
    rows.push(`<span class="rack-u-label" style="grid-column:1;grid-row:${row}">${u}U</span>`);
    if (!occupied.length) {
      rows.push(`<${tag} ${editable ? `type="button" data-rack-free="${u}" aria-label="Установить на ${u}U"` : ''} class="rack-free-unit${u === rackPendingUnit ? ' is-selected' : ''}" style="grid-column:2;grid-row:${row}">Свободно</${tag}>`);
    } else if (occupied.length > 1) {
      rows.push(`<span class="rack-device-face is-conflict" style="grid-column:2;grid-row:${row}"><span>${rackEsc(occupied.map((item) => item.name).join(' / '))}</span></span>`);
    } else {
      const item = occupied[0];
      const startsSegment = !(at.get(u + 1)?.length === 1 && at.get(u + 1)[0] === item);
      if (!startsSegment) continue;
      let span = 1;
      while (at.get(u - span)?.length === 1 && at.get(u - span)[0] === item) span += 1;
      rows.push(`<${tag} ${editable ? `type="button" data-rack-move="${rackEsc(item.nodeId)}"` : ''} class="rack-device-face${item.conflicts?.length ? ' is-conflict' : ''}${String(item.nodeId) === String(rackPendingNodeId) ? ' is-selected' : ''}" style="grid-column:2;grid-row:${row}/span ${span}"><span class="rack-device-label"><strong>${rackEsc(item.name)}</strong><small>${rackEsc(item.model || item.kind || 'Оборудование')} · ${rackNum(item.height, 1)}U</small></span><span class="rack-row-power">${rackPowerLabel(item.powerW)}</span></${tag}>`);
    }
  }
  return `<div class="rack-elevation-scroll"><div class="rack-elevation" aria-label="Фасад шкафа ${rackEsc(rack.name)}">${rows.join('')}</div></div>`;
}

function rackForm(rack) {
  if (!rackCanEdit()) return '';
  const r = rack || { name: '', rackUnits: 42, location: '', depthMm: '', powerBudgetW: '', comment: '' };
  return `<form id="rack-settings-form" class="rack-settings-form">
    <div class="rack-form-grid">
      ${!rack && rackInventoryState.availableGroups?.length ? `<label class="rack-form-wide">Подкарта<select name="groupId"><option value="">Создать отдельно</option>${rackInventoryState.availableGroups.map((group) => `<option value="${rackEsc(group.id)}">${rackEsc(group.name)}</option>`).join('')}</select></label>` : ''}
      <label>Название<input name="name" required maxlength="48" value="${rackEsc(r.name)}"></label>
      <label>Типовой размер<select name="standardSize"><option value="">Выбрать размер</option>${[6, 9, 12, 15, 18, 24, 27, 32, 36, 42, 45, 48, 52].map((size) => `<option value="${size}">${size}U</option>`).join('')}</select></label>
      <label>Высота, U<input name="rackUnits" type="number" required min="1" max="60" value="${rackNum(r.rackUnits, 42)}"></label>
      <label>Размещение<input name="location" maxlength="120" value="${rackEsc(r.location)}" placeholder="Серверная, ряд A"></label>
      <label>Глубина, мм<input name="depthMm" type="number" min="1" max="5000" value="${rackNum(r.depthMm, '')}" placeholder="800"></label>
      <label>Бюджет питания, Вт<input name="powerBudgetW" type="number" min="0" max="1000000" step="0.1" value="${rackNum(r.powerBudgetW, '')}" placeholder="2400"></label>
      <label class="rack-form-wide">Комментарий<textarea name="comment" maxlength="500" rows="2">${rackEsc(r.comment)}</textarea></label>
    </div>
    <div class="rack-actions"><button class="button confirm" type="submit">${rack ? 'Сохранить' : 'Создать'}</button>${rack ? '<button class="button destructive" type="button" data-rack-delete>Удалить стойку</button>' : '<button class="button light" type="button" data-rack-cancel>Отмена</button>'}</div>
  </form>`;
}

function rackMountForm(rack) {
  if (!rack || !rackCanEdit()) return '';
  const available = rackInventoryState.availableNodes;
  const initial = available.find((node) => String(node.nodeId) === String(rackPendingNodeId));
  return `<section class="rack-mount-panel"><div class="rack-section-head"><h3>Монтаж и перемещение</h3></div>
    ${available.length ? `<form id="rack-mount-form" class="rack-mount-form">
      <label>Устройство<select name="nodeId" required><option value="">Выберите устройство</option>${available.map((node) => {
        const source = rackInventoryState.racks.find((entry) => String(entry.id) === String(node.rackId));
        return `<option value="${rackEsc(node.nodeId)}" ${node === initial ? 'selected' : ''}>${rackEsc(node.name)} · ${node.height ? `${rackNum(node.height)}U` : 'высота не задана'}${source ? ` · ${rackEsc(source.name)}` : ''}</option>`;
      }).join('')}</select></label>
      <label>Начальный U<input name="rackUnit" type="number" min="1" max="${rackNum(rack.rackUnits, 42)}" placeholder="Авто" value="${rackPendingUnit || ''}"></label>
      <label>Высота, U<input name="rackHeight" type="number" min="1" max="60" placeholder="${initial?.height ? `Текущая: ${initial.height}U` : 'Задайте высоту'}" ${initial && !initial.height ? 'required' : ''}></label>
      <span class="form-note rack-form-wide">Нажмите свободный U на фасаде или оставьте позицию пустой для авторазмещения.</span>
      <button class="button confirm" type="submit">${initial?.rackId && initial.rackUnit && initial.height ? 'Переместить' : 'Установить'}</button>
    </form>` : '<p class="rack-empty">Добавьте устройство на схему, чтобы установить его в шкаф.</p>'}
  </section>`;
}

function rackPlacements(rack) {
  const rows = (rack?.placements || []).map((placement) => `<tr>
    <td><strong>${rackEsc(placement.name)}</strong><small>${rackEsc(placement.model || placement.kind || 'Оборудование')}</small></td>
    <td>${placement.unit ? `${rackNum(placement.unit)}${placement.topUnit > placement.unit ? `–${rackNum(placement.topUnit)}` : ''}U` : '—'}</td>
    <td>${rackNum(placement.height, 1)}U</td><td>${rackPowerLabel(placement.powerW)}</td>
    <td class="rack-row-actions">${rackCanEdit() ? `<button type="button" class="button light" data-rack-move="${rackEsc(placement.nodeId)}">Переместить</button><button type="button" class="button light" data-rack-unmount="${rackEsc(placement.nodeId)}">Снять</button>` : '—'}</td>
  </tr>`).join('');
  return `<section class="rack-placement-panel"><div class="rack-section-head"><h3>Оборудование в шкафу</h3><span class="form-note">Устройств: ${rackNum(rack.placements?.length)}</span></div>${rows ? `<div class="rack-table-scroll"><table class="rack-table"><thead><tr><th>Устройство</th><th>U</th><th>Высота</th><th>Питание</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p class="rack-empty">В шкафу пока нет оборудования.</p>'}</section>`;
}

function rackConflicts(rack) {
  const conflicts = rack?.conflicts || [];
  if (!conflicts.length) return '';
  const titles = { RACK_OVERFLOW: 'Оборудование выходит за пределы шкафа', RACK_UNIT_COLLISION: 'Пересечение в юнитах', RACK_POWER_OVER_BUDGET: 'Превышен бюджет питания', RACK_ID_UNKNOWN: 'Шкаф не найден', RACK_HEIGHT_REQUIRED: 'Не задана высота оборудования' };
  const names = new Map([...(rack.placements || []), ...(rack.unmounted || []), ...rackInventoryState.availableNodes].map((item) => [String(item.nodeId), item.name]));
  return `<section class="rack-conflicts"><h3>Конфликты и ограничения</h3>${conflicts.map((conflict) => `<div class="rack-conflict"><strong>${rackEsc(titles[conflict.code] || conflict.code || 'Конфликт')}</strong><span>${rackEsc((conflict.nodeIds || []).map((id) => names.get(String(id)) || `Устройство ${id}`).join(', '))}${conflict.units?.length ? ` · U ${rackEsc(conflict.units.join(', '))}` : ''}</span></div>`).join('')}</section>`;
}

function rackUnplaced(rack) {
  const nodes = rack?.unmounted || [];
  if (!nodes.length) return '';
  return `<section class="rack-placement-panel"><div class="rack-section-head"><h3>Без позиции в шкафу</h3></div><div class="rack-unplaced">${nodes.map((node) => `<div><span><strong>${rackEsc(node.name)}</strong><small>${node.height ? `${rackNum(node.height)}U` : 'Высота не задана'}</small></span>${rackCanEdit() ? `<span class="rack-actions"><button class="button light" type="button" data-rack-move="${rackEsc(node.nodeId)}">Разместить</button><button class="button light" type="button" data-rack-unmount="${rackEsc(node.nodeId)}">Снять</button></span>` : ''}</div>`).join('')}</div></section>`;
}

function rackAvailable(rack) {
  const nodes = rackInventoryState.availableNodes.filter((node) => !node.rackId);
  if (!nodes.length || !rackCanEdit()) return '';
  return `<details class="rack-placement-panel"><summary>Вне шкафов · ${nodes.length}</summary><div class="rack-unplaced">${nodes.map((node) => `<div><span><strong>${rackEsc(node.name)}</strong><small>${node.height ? `${rackNum(node.height)}U` : 'Высота не задана'}</small></span><button class="button light" type="button" data-rack-move="${rackEsc(node.nodeId)}" aria-label="Установить ${rackEsc(node.name)} в ${rackEsc(rack.name)}">Разместить</button></div>`).join('')}</div></details>`;
}

function rackList() {
  return `<nav class="rack-list" aria-label="Шкафы">${rackInventoryState.racks.map((rack) => `<button type="button" class="rack-list-item${String(rack.id) === String(rackSelectedId) ? ' is-active' : ''}" data-rack-select="${rackEsc(rack.id)}" aria-current="${String(rack.id) === String(rackSelectedId)}"><span><strong>${rackEsc(rack.name)}</strong><small>${rackEsc(rack.location || 'Размещение не задано')}</small></span><b>${rackNum(rack.usedUnits)} / ${rackNum(rack.rackUnits, 42)}U</b></button>`).join('')}</nav>`;
}

function renderRacks() {
  const body = $('#rack-body');
  if (!body) return;
  const rack = rackSelected();
  const canEdit = rackCanEdit();
  $('#rack-create')?.toggleAttribute('hidden', !canEdit);
  if (!rack) {
    body.innerHTML = `<section class="rack-empty rack-empty-large"><strong>Физических стоек пока нет</strong>${canEdit ? '<span>Создайте стойку нужной высоты и добавьте оборудование со схемы.</span>' : ''}</section>`;
    return;
  }
  const rackMeta = [rack.location, rack.depthMm != null ? `${rack.depthMm} мм` : '', rack.comment].filter(Boolean);
  body.innerHTML = `<div class="rack-overview">${rackList()}<div class="rack-overview-main">
    <div class="rack-panel-head"><div><h3>${rackEsc(rack.name)} · ${rackNum(rack.rackUnits)}U</h3>${rackMeta.length ? `<p class="form-note">${rackEsc(rackMeta.join(' · '))}</p>` : ''}</div>${canEdit ? '<button type="button" class="button light" data-rack-settings>Настройки шкафа</button>' : '<span class="form-note">Только просмотр</span>'}</div>
    ${rackSummary(rack)}<div class="rack-detail-grid"><section aria-label="Фасад шкафа">${rackElevation(rack)}</section><div class="rack-side-panel">${rackMountForm(rack)}${rackConflicts(rack)}${rackPlacements(rack)}${rackUnplaced(rack)}${rackAvailable(rack)}</div></div>
  </div></div>`;
}

function applyRackResult(result) {
  const inventory = rackNormalise(result);
  rackInventoryState = inventory;
  const requested = inventory.selectedRackId || rackSelectedId;
  rackSelectedId = inventory.racks.find((rack) => String(rack.id) === String(requested))?.id || inventory.racks[0]?.id || null;
  renderRacks();
}

async function rackLoad() {
  if (rackIsGuest()) {
    applyRackResult(guestShareData?.racks);
    return;
  }
  const request = ++rackRequest;
  const context = rackContextKey();
  try {
    const response = await api('/api/design/racks', 'GET', null, 10000);
    if (request !== rackRequest || context !== rackContextKey() || !$('#rack-dialog').open) return;
    if (!rackSelectedId && rackPendingNodeId) {
      const node = (response.availableNodes || []).find((item) => String(item.nodeId) === String(rackPendingNodeId));
      rackSelectedId = node?.rackId || response.racks?.find((entry) => entry.placements?.some((item) => String(item.nodeId) === String(rackPendingNodeId)))?.id || null;
    }
    applyRackResult(response);
  } catch (error) {
    if (request === rackRequest && context === rackContextKey() && $('#rack-dialog').open) {
      $('#rack-body').innerHTML = `<p class="rack-status" role="alert">${rackEsc(error.message)} <button type="button" class="button light" data-rack-retry>Повторить</button></p>`;
    }
  }
}

async function rackAction(payload) {
  if (!rackCanEdit() || rackBusy) return;
  const body = $('#rack-body');
  const context = rackContextKey();
  const request = ++rackRequest;
  rackBusy = true;
  version += 1;
  writes += 1;
  for (const control of body.querySelectorAll('button, input, select, textarea')) control.disabled = true;
  $('#rack-create').disabled = true;
  body.querySelector('.rack-status')?.remove();
  try {
    const result = await api('/api/design/racks', 'POST', payload, 12000);
    if (context === rackContextKey() && result.snapshot) apply(result.snapshot);
    if (request === rackRequest && context === rackContextKey() && $('#rack-dialog').open) {
      rackPendingUnit = null;
      if (payload.action === 'unmount') rackPendingNodeId = null;
      else if (payload.action === 'mount') rackPendingNodeId = payload.nodeId;
      applyRackResult(result);
      notify('Изменения сохранены');
    }
  } catch (error) {
    if (context === rackContextKey() && $('#rack-dialog').open) {
      body.insertAdjacentHTML('afterbegin', `<p class="rack-status" role="alert">${rackEsc(error.message)}</p>`);
    }
  } finally {
    rackBusy = false;
    writes -= 1;
    for (const control of body.querySelectorAll('button, input, select, textarea')) control.disabled = false;
    $('#rack-create').disabled = false;
  }
}

function showRackSettings(rack) {
  if (!rackCanEdit() || rackBusy) return;
  const body = $('#rack-body');
  body.innerHTML = `<section class="rack-create-panel"><div class="rack-section-head"><h3>${rack ? 'Настройки шкафа' : 'Новый шкаф'}</h3>${rack ? '<button class="button light" type="button" data-rack-cancel>Назад к фасаду</button>' : ''}</div>${rackForm(rack)}</section>`;
  body.querySelector('#rack-settings-form').dataset.action = rack ? 'update' : 'create';
  body.querySelector('input[name="name"]').focus();
}

function updateRackMountForm(form) {
  const node = rackInventoryState.availableNodes.find((item) => String(item.nodeId) === form.elements.nodeId.value);
  const height = form.elements.rackHeight;
  height.required = Boolean(node && !node.height);
  height.placeholder = node?.height ? `Текущая: ${node.height}U` : 'Задайте высоту';
  form.querySelector('button[type="submit"]').textContent = node?.rackId && node.rackUnit && node.height ? 'Переместить' : 'Установить';
}

function openRackDialog(options = {}) {
  const dialog = $('#rack-dialog');
  if (!dialog) return;
  const context = rackContextKey();
  if (context !== rackContext) {
    rackInventoryState = { racks: [], availableNodes: [] };
    rackSelectedId = null;
  }
  rackContext = context;
  rackPendingNodeId = options.nodeId ?? null;
  rackPendingUnit = null;
  rackSelectedId = options.rackId ?? (options.nodeId ? null : rackSelectedId);
  $('#rack-create').hidden = true;
  $('#rack-body').innerHTML = '<p class="rack-status rack-loading" role="status">Загрузка шкафов…</p>';
  if (!dialog.open) dialog.showModal();
  void rackLoad();
}

$('#rack-button')?.addEventListener('click', () => openRackDialog());
$('#guest-rack-btn')?.addEventListener('click', () => openRackDialog());
$('#rack-create')?.addEventListener('click', () => showRackSettings(null));
$('#rack-dialog')?.addEventListener('close', () => { rackRequest += 1; });
$('#rack-body')?.addEventListener('click', (event) => {
  if (rackBusy) return;
  const button = event.target.closest('button');
  if (!button) return;
  if (button.hasAttribute('data-rack-retry')) { void rackLoad(); return; }
  if (button.hasAttribute('data-rack-create')) { showRackSettings(null); return; }
  if (button.hasAttribute('data-rack-settings')) { showRackSettings(rackSelected()); return; }
  if (button.hasAttribute('data-rack-cancel')) { renderRacks(); return; }
  if (button.hasAttribute('data-rack-delete') && window.confirm(`Удалить шкаф «${rackSelected()?.name}»? Оборудование останется на схеме.`)) {
    void rackAction({ action: 'delete', rackId: rackSelectedId });
    return;
  }
  const { rackSelect, rackFree, rackMove, rackUnmount } = button.dataset;
  if (rackSelect) {
    rackSelectedId = rackSelect;
    rackPendingUnit = null;
    renderRacks();
    return;
  }
  if (rackUnmount) {
    void rackAction({ action: 'unmount', rackId: rackSelectedId, nodeId: Number(rackUnmount) });
    return;
  }
  const form = $('#rack-mount-form');
  if (!form) return;
  if (rackFree) {
    rackPendingUnit = Number(rackFree);
    form.elements.rackUnit.value = rackFree;
    $('#rack-body').querySelectorAll('[data-rack-free]').forEach((slot) => slot.classList.toggle('is-selected', slot === button));
    (form.elements.nodeId.value ? form.elements.rackUnit : form.elements.nodeId).focus();
  } else if (rackMove) {
    rackPendingNodeId = Number(rackMove);
    rackPendingUnit = null;
    form.elements.nodeId.value = rackMove;
    form.elements.rackUnit.value = '';
    form.elements.rackHeight.value = '';
    updateRackMountForm(form);
    form.elements.rackUnit.focus();
  }
});

$('#rack-body')?.addEventListener('change', (event) => {
  if (event.target.matches('#rack-mount-form [name="nodeId"]')) {
    rackPendingNodeId = Number(event.target.value) || null;
    updateRackMountForm(event.target.form);
  } else if (event.target.matches('#rack-settings-form [name="groupId"]')) {
    const group = rackInventoryState.availableGroups.find((item) => item.id === event.target.value);
    const name = event.target.form.elements.name;
    if (group && (!name.value.trim() || name.value === name.dataset.suggested)) {
      name.value = group.name;
      name.dataset.suggested = group.name;
    }
  } else if (event.target.matches('#rack-settings-form [name="standardSize"]') && event.target.value) {
    event.target.form.elements.rackUnits.value = event.target.value;
  }
});

$('#rack-body')?.addEventListener('submit', (event) => {
  const form = event.target;
  if (form.id !== 'rack-settings-form' && form.id !== 'rack-mount-form') return;
  event.preventDefault();
  const data = new FormData(form);
  const optionalNumber = (field) => data.get(field) === '' ? null : Number(data.get(field));
  if (form.id === 'rack-settings-form') {
    const action = form.dataset.action;
    const target = action === 'update' ? { rackId: rackSelectedId } : data.get('groupId') ? { groupId: data.get('groupId') } : {};
    void rackAction({ action, ...target, name: data.get('name'), rackUnits: Number(data.get('rackUnits')), location: data.get('location'), depthMm: optionalNumber('depthMm'), powerBudgetW: optionalNumber('powerBudgetW'), comment: data.get('comment') });
  } else {
    const height = optionalNumber('rackHeight');
    void rackAction({ action: 'mount', rackId: rackSelectedId, nodeId: Number(data.get('nodeId')), rackUnit: optionalNumber('rackUnit'), ...(height == null ? {} : { rackHeight: height }) });
  }
});
