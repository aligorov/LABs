'use strict';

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
    ${s.status === 'partial' ? '<p class="form-note">Аудит неполный. Некоторые проверки не выполнены.</p>' : ''}
    <div class="overview-grid">
      <div class="stat-card ${s.issuesCount ? 'err' : s.status === 'ok' ? 'ok' : ''}"><strong>${s.issuesCount}</strong><span>проблем</span></div>
      <div class="stat-card"><strong>${s.routersChecked}/${s.routersTotal}</strong><span>роутеров проверено</span></div>
      <div class="stat-card"><strong>${s.vrrpOk}/${s.vrrpTotal}</strong><span>VRRP OK</span></div>
      <div class="stat-card ${s.vlanMismatches ? 'err' : ''}"><strong>${s.vlanMismatches}</strong><span>VLAN-расхождений</span></div>
    </div>
    <div class="audit-issue-list" style="margin-top:12px">${items.join('') || (s.status === 'ok' ? '<div class="audit-item severity-ok">Проблем не найдено</div>' : '<div class="audit-item severity-warn">Нет данных. Запустите роутеры.</div>')}</div>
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

function collectKnownVlans() {
  const labels = new Map();
  const put = (vid, label = '') => {
    const n = Number(vid);
    if (!Number.isInteger(n) || n < 1 || n > 4094) return;
    const prev = labels.get(n) || '';
    const clean = String(label || '').trim();
    if (!labels.has(n) || (clean && !prev)) labels.set(n, clean);
  };
  for (const k of Object.keys(auditReport?.vlanXray || {})) put(k);
  const addSpec = (spec, hint = '') => {
    for (const part of String(spec || '').split(',')) {
      const s = part.trim();
      if (/^\d+$/.test(s)) put(s, hint);
      else {
        const m = s.match(/^(\d+)-(\d+)$/);
        if (m) {
          const lo = Number(m[1]), hi = Number(m[2]);
          if (lo >= 1 && hi <= 4094 && hi - lo <= 32) {
            for (let k = lo; k <= hi; k += 1) put(k, hint);
          }
        }
      }
    }
  };
  for (const l of (lab.links || [])) if (l.vlans) addSpec(l.vlans, l.label || '');
  for (const n of (lab.nodes || [])) {
    if (n.mgmtVlan) put(n.mgmtVlan, 'MGMT');
    for (const v of (n.vlans || [])) {
      const lbl = [v.name && v.name !== `VLAN${v.id}` ? v.name : '', v.comment || '', v.subnet || ''].filter(Boolean).join(' · ');
      put(v.id, lbl);
    }
    for (const pe of Object.values(n.portPlan || {})) {
      if (pe?.pvid) put(pe.pvid, pe.desc || '');
      if (pe?.vlans) addSpec(pe.vlans, pe.desc || '');
    }
    const cmt = String(n.comment || '').trim();
    for (const match of cmt.matchAll(/VLAN\s*(\d{1,4})/gi)) {
      const vid = Number(match[1]);
      const cleaned = cmt.replace(/VLAN\s*\d{1,4}/gi, '').replace(/[(),]/g, ' ').replace(/\s+/g, ' ').trim();
      put(vid, cleaned || n.name);
    }
  }
  return [...labels.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([id, label]) => ({ id: String(id), label }));
}

function vlanDisplayLabel(vid) {
  const item = collectKnownVlans().find((v) => v.id === String(vid));
  return item?.label ? `VLAN ${vid} · ${item.label}` : `VLAN ${vid}`;
}

function refreshVlanXraySelect() {
  const sel = $('#vlan-xray-select');
  if (!sel) return;
  const cur = sel.value;
  const vlans = collectKnownVlans();
  sel.innerHTML = `<option value="">VLAN: все (${vlans.length})</option>` +
    vlans.map((v) => `<option value="${escapeText(v.id)}" ${cur === v.id ? 'selected' : ''}>${escapeText(v.label ? `VLAN ${v.id} — ${v.label}` : `VLAN ${v.id}`)}</option>`).join('');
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
      const warning = res.truncated ? `<p class="failure">Показаны только первые ${res.lines.length} строк сравнения.</p>` : '';
      $('#diff-body').innerHTML = `${warning}<div class="diff-view">${html}</div>`;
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

