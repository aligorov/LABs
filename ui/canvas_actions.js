'use strict';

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
  const card = devices.querySelector(`[data-card="${id}"]`);
  if (card) {
    card.classList.remove('node-pulse');
    void card.offsetWidth;
    card.classList.add('node-pulse');
  }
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
  if (event.target.closest('.card-quick, .card-more-ports, [data-open-group], [data-toggle-expand-group], .canvas-note-actions, .path-tracer-banner, .minimap')) return;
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
    if (event.shiftKey || event.ctrlKey || event.metaKey) {
      const initial = (event.ctrlKey || event.metaKey) ? new Set(nodeSelection) : new Set();
      gesture = { ...pointer, kind: 'marquee', initial, selection: initial,
        start: canvasPoint(event.clientX, event.clientY) };
    } else {
      gesture = {
        ...pointer,
        kind: 'pan',
        scrollLeft: viewport.scrollLeft,
        scrollTop: viewport.scrollTop,
        moved: false,
      };
      viewport.classList.add('is-panning');
      viewport.setPointerCapture(event.pointerId);
    }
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
  let dx = clamp(Math.round(point.x - drag.start.x), -Math.min(minRawX, minDispX), maxCoordinate - maxRawX);
  let dy = clamp(Math.round(point.y - drag.start.y), -Math.min(minRawY, minDispY), maxCoordinate - maxRawY);
  if (snapToGrid && drag.origins.length) {
    const first = drag.origins[0];
    const sx = Math.round((first.dispX + dx) / 24) * 24 - first.dispX;
    const sy = Math.round((first.dispY + dy) / 24) * 24 - first.dispY;
    dx = clamp(sx, -Math.min(minRawX, minDispX), maxCoordinate - maxRawX);
    dy = clamp(sy, -Math.min(minRawY, minDispY), maxCoordinate - maxRawY);
  }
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
  if (complete.kind === 'pan') {
    if (!complete.moved) clearSelection();
    return;
  }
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
  if (workspaceScope === 'real') {
    const hasHost = !!(node.realAccess?.host);
    return [
      ['real-poll', 'Опросить сейчас', 'network', hasHost],
      ['real-access', 'Настройки подключения', 'edit', true],
      ['real-copy-winbox', 'Копировать IP (WinBox)', 'copy', hasHost],
      ['name', 'Редактировать', 'edit', true],
      ['ports', 'Настроить порты', 'network', true],
      ['trace-from', 'Трассировать путь отсюда', 'link', true],
      ...(pathTraceStartId && pathTraceStartId !== node.id ? [['trace-to', 'Построить путь сюда', 'check', true]] : []),
      ['delete', 'Удалить', 'trash', canDeleteNode(node)],
    ];
  }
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
      ['script', 'Скрипт запуска', 'edit', workspaceScope === 'shared'],
    ] : []),
    ...(kind === 'switch' ? [['ports', 'Настроить порты', 'network', true]] : []),
    ...(kind === 'pc' ? [
      ['pc-terminal', 'Терминал', 'terminal', running],
      ['pc-network', 'Настроить IPv4', 'network', canStart],
    ] : []),
    ['trace-from', 'Трассировать путь отсюда', 'link', true],
    ...(pathTraceStartId && pathTraceStartId !== node.id ? [['trace-to', 'Построить путь сюда', 'check', true]] : []),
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
  } else if (act === 'align-x' || act === 'align-y' || act === 'distribute') {
    const picked = lab.nodes.filter((n) => nodeSelection.has(n.id));
    if (picked.length < 2) return;
    let positions = [];
    if (act === 'align-x') {
      const avgY = Math.round(picked.reduce((s, n) => s + n.y, 0) / picked.length / 24) * 24;
      positions = picked.map((n) => ({ id: n.id, x: n.x, y: avgY }));
    } else if (act === 'align-y') {
      const avgX = Math.round(picked.reduce((s, n) => s + n.x, 0) / picked.length / 24) * 24;
      positions = picked.map((n) => ({ id: n.id, x: avgX, y: n.y }));
    } else {
      const sorted = [...picked].sort((a, b) => a.x - b.x);
      const minX = sorted[0].x;
      const maxX = sorted[sorted.length - 1].x;
      const spanX = maxX - minX;
      if (spanX >= 80) {
        const step = Math.round(spanX / (sorted.length - 1));
        positions = sorted.map((n, i) => ({ id: n.id, x: minX + i * step, y: n.y }));
      } else {
        const sy = [...picked].sort((a, b) => a.y - b.y);
        const minY = sy[0].y;
        const step = Math.max(120, Math.round((sy[sy.length - 1].y - minY) / (sy.length - 1)));
        positions = sy.map((n, i) => ({ id: n.id, x: n.x, y: minY + i * step }));
      }
    }
    void change('/api/nodes/positions', 'PATCH', { positions }).then(() => notify('Узлы выровнены')).catch(() => {});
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
    const suffix = workspaceScope === 'personal' ? '' : '/state';
    void change(`/api/links/${encodeURIComponent(linkToggle.dataset.linkToggle)}${suffix}`, 'PATCH', {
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
    }).then(() => refreshLab()).catch((err) => { notify(err.message); renderDetails(); });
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
  if (action === 'real-poll') {
    try {
      const snap = await api('/api/real/poll', 'POST', { slot: id }, 15000);
      apply(snap);
      const updated = nodeById(id);
      notify(updated?.liveMonitor?.online ? `${node.name}: онлайн (${updated.liveMonitor.rttMs ?? 0} мс)` : `${node.name}: ${updated?.liveMonitor?.error || 'недоступен'}`);
    } catch (err) { notify(err.message); }
    return;
  }
  if (action === 'real-copy-winbox') {
    await copyText(node.realAccess?.host || '', 'IP-адрес скопирован для WinBox');
    return;
  }
  if (action === 'real-access') {
    select('node', id);
    const hostEl = $('#real-acc-host');
    if (hostEl) {
      hostEl.focus();
      hostEl.select();
    }
    return;
  }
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
  if (action === 'trace-from') {
    pathTraceStartId = id;
    notify(`Выбран старт трассировки: ${node.name}. Нажмите ПКМ на конечном узле → «Построить путь сюда».`);
    return;
  }
  if (action === 'trace-to' && pathTraceStartId) {
    const res = computeShortestPath(pathTraceStartId, id);
    if (!res) {
      notify('Нет связного пути по активным кабелям между выбранными узлами');
      return;
    }
    pathTrace = res;
    $('#path-tracer-text').textContent = `Путь (${res.linkIds.size} хоп.): ${res.chain.join(' → ')}`;
    $('#path-tracer-banner').hidden = false;
    render();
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

// Graph toolbar controls: edge style, snap grid, minimap, double-click link, SVG export
const edgeSel = $('#edge-style-select');
if (edgeSel) {
  edgeSel.value = edgeStyle;
  edgeSel.addEventListener('change', () => {
    edgeStyle = edgeSel.value;
    localStorage.setItem('nf_edge_style', edgeStyle);
    renderCables();
  });
}

const snapBtn = $('#toggle-snap-grid');
if (snapBtn) {
  snapBtn.classList.toggle('is-toggled', snapToGrid);
  snapBtn.addEventListener('click', () => {
    snapToGrid = !snapToGrid;
    localStorage.setItem('nf_snap_grid', String(snapToGrid));
    snapBtn.classList.toggle('is-toggled', snapToGrid);
    notify(snapToGrid ? 'Магнитная сетка (24px) включена' : 'Свободное перемещение без сетки');
  });
}

$('#path-tracer-clear')?.addEventListener('click', (event) => {
  event.stopPropagation();
  pathTrace = null;
  pathTraceStartId = null;
  $('#path-tracer-banner').hidden = true;
  render();
});

document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && (pathTrace || pathTraceStartId)) {
    pathTrace = null;
    pathTraceStartId = null;
    const b = $('#path-tracer-banner');
    if (b) b.hidden = true;
    render();
  }
});

viewport.addEventListener('scroll', () => {
  window.requestAnimationFrame(updateMinimapViewport);
});

$('#minimap')?.addEventListener('pointerdown', (event) => {
  const mm = $('#minimap');
  const rect = mm.getBoundingClientRect();
  const jumpTo = (clientX, clientY) => {
    const rx = clamp((clientX - rect.left) / rect.width, 0, 1);
    const ry = clamp((clientY - rect.top) / rect.height, 0, 1);
    const wW = world.offsetWidth || 1200;
    const wH = world.offsetHeight || 800;
    viewport.scrollLeft = Math.max(0, rx * wW * scale - viewport.clientWidth / 2);
    viewport.scrollTop = Math.max(0, ry * wH * scale - viewport.clientHeight / 2);
  };
  jumpTo(event.clientX, event.clientY);
  const onMove = (ev) => jumpTo(ev.clientX, ev.clientY);
  const onUp = () => {
    window.removeEventListener('pointermove', onMove);
    window.removeEventListener('pointerup', onUp);
  };
  window.addEventListener('pointermove', onMove);
  window.addEventListener('pointerup', onUp);
});

cables.addEventListener('dblclick', (event) => {
  const hit = event.target.closest('[data-link]');
  if (!hit || typeof openLinkEditDialog !== 'function') return;
  openLinkEditDialog(hit.dataset.link);
});

$('#export-svg-btn')?.addEventListener('click', () => {
  const { directNodes, collapsedGroupsInView } = viewItems();
  if (!directNodes.length && !collapsedGroupsInView.length) {
    notify('На текущем виде нет узлов для экспорта');
    return;
  }
  const { svg } = renderAtlasDiagramSvg(atlasScopeSpec(currentGroupId, false));
  if (!svg || !svg.startsWith('<svg')) {
    notify('На текущем виде нет элементов для экспорта в SVG');
    return;
  }
  const svgDoc = `<?xml version="1.0" encoding="UTF-8"?>\n${svg}`;
  const blob = new Blob([svgDoc], { type: 'image/svg+xml;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `netforge-topology-${new Date().toISOString().slice(0, 10)}.svg`;
  a.click();
  URL.revokeObjectURL(a.href);
  notify('Схема экспортирована в SVG');
});

