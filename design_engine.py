"""Static engineering DRC auditor, BOM/cable-schedule builder, and multi-vendor CLI generator."""

import csv
import io
import ipaddress
import re
import secrets

from design_catalog import DESIGN_MODELS, infer_port_spec
from models_catalog import MIKROTIK_MODELS, VENDOR_MODELS
from racks import rack_inventory

LINK_MEDIA_TYPES = ('auto', 'copper', 'dac', 'fiber-sm', 'fiber-mm', 'wireless')
LINK_SPEEDS_MBPS = (100, 1000, 2500, 10000, 25000, 40000, 100000, 400000)
PORT_MODES = ('access', 'trunk', 'routed', 'lacp')


def parse_vlan_spec(spec):
    """Parse VLAN string like '10,20,101-108' into sorted unique ints."""
    out = set()
    if isinstance(spec, list):
        items = [str(x).strip() for x in spec]
    else:
        items = [x.strip() for x in str(spec or '').split(',') if x.strip()]
    for part in items:
        if '-' in part:
            m = re.fullmatch(r'(\d+)-(\d+)', part)
            if m:
                lo, hi = int(m.group(1)), int(m.group(2))
                if 1 <= lo <= hi <= 4094:
                    out.update(range(lo, hi + 1))
        elif part.isdigit():
            vid = int(part)
            if 1 <= vid <= 4094:
                out.add(vid)
    return sorted(out)


def resolve_model_profile(node):
    """Return full model catalog entry + hardware specs for any node kind."""
    kind = node.get('kind', 'router')
    model_id = node.get('model')
    if not model_id:
        if kind == 'router':
            model_id = 'CHR'
        elif kind == 'switch':
            model_id = 'generic-switch'
        elif kind == 'pc':
            model_id = 'generic-pc'
        elif kind == 'nat':
            model_id = 'generic-nat'
    profile = MIKROTIK_MODELS.get(model_id) or VENDOR_MODELS.get(model_id) or DESIGN_MODELS.get(model_id)
    if profile:
        return profile
    pnames = node.get('portNames') or {str(p): f'ether{p}' for p in node.get('ports', [1])}
    role = 'switch' if kind == 'switch' else ('server' if kind == 'pc' else ('cloud' if kind == 'nat' else 'router'))
    return {
        'id': model_id or kind,
        'vendor': 'mikrotik' if kind == 'router' else 'infra',
        'label': model_id or kind.upper(),
        'ports': len(node.get('ports', [1])),
        'portNames': pnames,
        'hardware': {
            'vendor': 'mikrotik' if kind == 'router' else 'infra',
            'role': role,
            'layer': 'L2' if kind == 'switch' else ('Host' if kind == 'pc' else 'L3'),
            'rackUnits': 0,
            'psuCount': 1,
            'powerWatts': 0,
            'poeBudgetWatts': 0,
            'poeDrawWatts': 0,
            'switchingGbps': 10,
            'portSpecs': {str(p): infer_port_spec(pnames.get(str(p), f'ether{p}'), model_id or '') for p in node.get('ports', [1])},
        },
    }


def node_port_spec(node, port):
    """Return physical spec dict for a specific port number on a node."""
    profile = resolve_model_profile(node)
    hw = profile.get('hardware') or {}
    specs = hw.get('portSpecs') or {}
    if str(port) in specs:
        return specs[str(port)]
    pnames = node.get('portNames') or profile.get('portNames') or {}
    pname = pnames.get(str(port), f'port{port}')
    return infer_port_spec(pname, node.get('model') or '')


def validate_design_node_fields(data, valid_ports):
    """Validate optional CAD/design fields on a node dict (returns sanitized updates dict)."""
    out = {}
    if 'mgmtIp' in data:
        val = (data['mgmtIp'] or '').strip()
        if val:
            try:
                ipaddress.ip_interface(val)
            except ValueError as exc:
                raise ValueError('Некорректный IP/CIDR управления (например 10.99.0.10/24)') from exc
            out['mgmtIp'] = val
        else:
            out['mgmtIp'] = None
    if 'mgmtVlan' in data:
        mv = data['mgmtVlan']
        if mv is None or mv == '':
            out['mgmtVlan'] = None
        else:
            if type(mv) is not int or not 1 <= mv <= 4094:
                raise ValueError('VLAN управления должен быть от 1 до 4094')
            out['mgmtVlan'] = mv
    if any(key in data for key in ('rackId', 'rackUnit', 'rackHeight')):
        raise ValueError('Меняйте монтаж устройства через «Стойки и шкафы»')
    if 'poeDraw' in data:
        pd = data['poeDraw']
        if pd is None or pd == '':
            out['poeDraw'] = None
        else:
            if not isinstance(pd, (int, float)) or not 0 <= float(pd) <= 120:
                raise ValueError('Потребление PoE должно быть от 0 до 120 Вт')
            out['poeDraw'] = round(float(pd), 1)
    if 'patchPairs' in data:
        pairs = data['patchPairs'] or []
        valid = set(valid_ports)
        used = set()
        if not isinstance(pairs, list):
            raise ValueError('Укажите список пар портов')
        for pair in pairs:
            if (not isinstance(pair, list) or len(pair) != 2 or
                    any(type(port) is not int or port not in valid or port in used for port in pair)
                    or pair[0] == pair[1]):
                raise ValueError('Для каждой пары нужны два разных свободных порта панели')
            used.update(pair)
        out['patchPairs'] = [list(pair) for pair in pairs] or None
    if 'portPlan' in data:
        raw_plan = data['portPlan']
        if raw_plan is None:
            out['portPlan'] = None
        elif not isinstance(raw_plan, dict):
            raise ValueError('portPlan должен быть словарём')
        else:
            cleaned = {}
            valid_set = set(valid_ports)
            for k, entry in raw_plan.items():
                if not str(k).isdigit() or int(k) not in valid_set or not isinstance(entry, dict):
                    continue
                mode = entry.get('mode', 'access')
                if mode not in PORT_MODES:
                    raise ValueError(f'Некорректный режим порта: {mode}')
                pvid = entry.get('pvid')
                if pvid is not None and pvid != '':
                    if type(pvid) is not int or not 1 <= pvid <= 4094:
                        raise ValueError('PVID должен быть от 1 до 4094')
                else:
                    pvid = None
                vlans = parse_vlan_spec(entry.get('vlans', ''))
                lag = str(entry.get('lag') or '').strip()[:16]
                desc = str(entry.get('desc') or '').strip()[:64]
                cleaned[str(k)] = {'mode': mode, 'pvid': pvid, 'vlans': vlans, 'lag': lag, 'desc': desc}
            out['portPlan'] = cleaned
    if 'vlans' in data:
        raw_vlans = data['vlans']
        if raw_vlans is None:
            out['vlans'] = None
        elif not isinstance(raw_vlans, list) or len(raw_vlans) > 256:
            raise ValueError('Список VLAN должен содержать до 256 записей')
        else:
            cleaned_v = []
            for item in raw_vlans:
                if not isinstance(item, dict) or type(item.get('id')) is not int or not 1 <= item['id'] <= 4094:
                    raise ValueError('Каждый VLAN должен иметь целочисленный id (1..4094)')
                vname = str(item.get('name') or f"VLAN{item['id']}").strip()[:32]
                vcomment = str(item.get('comment') or '').strip()[:80]
                subnet = str(item.get('subnet') or '').strip()
                if subnet:
                    try:
                        ipaddress.ip_network(subnet, strict=False)
                    except ValueError as exc:
                        raise ValueError(f'Некорректная подсеть VLAN {item["id"]}: {subnet}') from exc
                v_entry = {'id': item['id'], 'name': vname, 'subnet': subnet}
                if vcomment:
                    v_entry['comment'] = vcomment
                cleaned_v.append(v_entry)
            out['vlans'] = cleaned_v
    return out


def new_link(graph, data, error):
    """Check both endpoints against the same graph before reserving either port."""
    ends = (data.get('a'), data.get('b'))
    for end in ends:
        if not isinstance(end, list) or len(end) != 2 or any(type(v) is not int for v in end):
            raise error('Укажите номер устройства и порта')
        node = next((n for n in graph['nodes'] if n['id'] == end[0]), None)
        if node is None:
            raise error('Устройство не найдено', 404)
        if end[1] not in node['ports']:
            raise error('У устройства нет такого порта')
    if ends[0][0] == ends[1][0]:
        raise error('Выберите два разных устройства')
    if any(link[side] in ends for link in graph['links'] for side in ('a', 'b')):
        raise error('Один из портов уже занят', 409)
    try:
        fields = validate_design_link_fields(data, include_state=True)
    except ValueError as exc:
        raise error(str(exc)) from exc
    result = {'id': secrets.token_hex(6), 'a': list(ends[0]), 'b': list(ends[1])}
    result.update({key: value for key, value in fields.items() if value not in ('auto', None)})
    return result


def validate_design_link_fields(data, *, include_state=False):
    """Validate CAD/cable attributes on a link."""
    out = {}
    if include_state and 'disabled' in data:
        if type(data['disabled']) is not bool:
            raise ValueError('Состояние кабеля должно быть логическим значением')
        out['disabled'] = data['disabled'] or None
    if 'media' in data:
        m = data['media'] or 'auto'
        if m not in LINK_MEDIA_TYPES:
            raise ValueError(f'Неизвестный тип кабеля: {m}')
        out['media'] = m
    if 'speedMbps' in data:
        sp = data['speedMbps']
        if sp is None or sp == '':
            out['speedMbps'] = None
        else:
            if type(sp) is not int or sp not in LINK_SPEEDS_MBPS:
                raise ValueError(f'Допустимые скорости (Мбит/с): {LINK_SPEEDS_MBPS}')
            out['speedMbps'] = sp
    if 'lengthM' in data:
        lm = data['lengthM']
        if lm is None or lm == '':
            out['lengthM'] = None
        else:
            if type(lm) not in (int, float) or not 0.1 <= lm <= 50000:
                raise ValueError('Длина кабеля должна быть от 0.1 до 50000 м')
            out['lengthM'] = round(float(lm), 1)
    if 'label' in data:
        lbl = str(data['label'] or '').strip()[:32]
        out['label'] = lbl or None
    if 'vlans' in data:
        vlist = parse_vlan_spec(data['vlans'])
        out['vlans'] = ','.join(str(v) for v in vlist) if vlist else None
    if 'lag' in data:
        lag = str(data['lag'] or '').strip()[:16]
        out['lag'] = lag or None
    return out


def _media_family(media):
    if media in ('sfp', 'sfp+', 'sfp28', 'sfp56', 'qsfp+', 'qsfp28', 'qsfp56', 'qsfp56dd'):
        return 'pluggable'
    return media


def _effective_link_speed(link, spec_a, spec_b):
    capacity = min(int(spec_a.get('speedMbps', 1000)), int(spec_b.get('speedMbps', 1000)))
    return min(int(link.get('speedMbps') or capacity), capacity)


def port_vlan_membership(plan, fallback_vlans=()):
    mode = plan.get('mode')
    if mode == 'routed':
        return set(), set()
    pvid = plan.get('pvid') or (1 if mode == 'access' else None)
    untagged = {pvid} if pvid else set()
    tagged = set() if mode == 'access' else set(plan.get('vlans') or fallback_vlans) - untagged
    return tagged, untagged


def is_switch(node):
    return node.get('kind') == 'switch' or (
        node.get('kind') == 'device' and resolve_model_profile(node)['hardware'].get('role') == 'switch'
    )


def patch_routes(nodes):
    routes = {}
    for node in nodes:
        if node.get('kind') != 'device' or resolve_model_profile(node)['hardware'].get('role') != 'patch-panel':
            continue
        for first, second in node.get('patchPairs') or []:
            a, b = (node['id'], first), (node['id'], second)
            routes[a], routes[b] = b, a
    return routes


def wired_endpoints(nodes, links, attached):
    """Find complete physical paths, including each cable inside a passive chain."""
    routes = patch_routes(nodes)
    peers = {}
    for link in links:
        if not link.get('disabled'):
            a, b = tuple(link['a']), tuple(link['b'])
            peers[a], peers[b] = b, a
    wired = set()
    for start in peers:
        if start[0] not in attached or start in wired:
            continue
        end = start
        path = set()
        while end in peers and end not in path:
            peer = peers[end]
            path.update((end, peer))
            if peer[0] in attached:
                wired.update(path)
                break
            if peer not in routes:
                break
            end = routes[peer]
    return wired


def _effective_link_media(link, spec_a, spec_b):
    if link.get('media') and link['media'] != 'auto':
        return link['media']
    ma, mb = spec_a.get('media', 'rj45'), spec_b.get('media', 'rj45')
    if 'qsfp' in ma or 'qsfp' in mb or 'sfp28' in ma or 'sfp28' in mb:
        return 'dac' if (link.get('lengthM') or 1) <= 5 else 'fiber-sm'
    if 'sfp' in ma or 'sfp' in mb:
        return 'fiber-sm' if (link.get('lengthM') or 1) > 10 else 'dac'
    return 'copper'


def _poe_watts_budget_for_std(std):
    return {'af': 15.4, 'at': 30.0, 'bt': 90.0}.get(std, 0.0)


def run_design_audit(graph):
    """Static engineering DRC (Design Rule Check) over physical ports, PoE, VLANs, racks, and SPOF."""
    nodes = {n['id']: n for n in graph.get('nodes', [])}
    links = [l for l in graph.get('links', []) if not l.get('disabled')]
    findings = []

    def add(severity, code, title, detail, **refs):
        findings.append({'severity': severity, 'code': code, 'title': title, 'detail': detail, **refs})

    poe_usage = {nid: 0.0 for nid in nodes}
    node_link_counts = {nid: 0 for nid in nodes}

    for link in links:
        sa, pa = link['a']
        sb, pb = link['b']
        na, nb = nodes.get(sa), nodes.get(sb)
        if not na or not nb:
            continue
        node_link_counts[sa] += 1
        node_link_counts[sb] += 1
        spec_a = node_port_spec(na, pa)
        spec_b = node_port_spec(nb, pb)
        ma, mb = spec_a.get('media', 'rj45'), spec_b.get('media', 'rj45')
        fam_a, fam_b = _media_family(ma), _media_family(mb)
        sp_a, sp_b = int(spec_a.get('speedMbps', 1000)), int(spec_b.get('speedMbps', 1000))

        # 1. Port media compatibility
        if fam_a != fam_b and 'combo' not in (ma, mb):
            if {fam_a, fam_b} == {'rj45', 'pluggable'}:
                add('warning', 'PORT_TRANSCEIVER_NEEDED',
                    f'Требуется медный трансивер: {na["name"]}:{spec_a["name"]} ↔ {nb["name"]}:{spec_b["name"]}',
                    f'Порт {ma.upper()} соединён с медным RJ45 — заложите в BOM модуль SFP/SFP+-10GBASE-T или подключите через оптику/DAC.',
                    linkId=link['id'], nodeIds=[sa, sb])
            else:
                add('error', 'PORT_MEDIA_MISMATCH',
                    f'Несовместимые разъёмы: {na["name"]}:{spec_a["name"]} ({ma}) ↔ {nb["name"]}:{spec_b["name"]} ({mb})',
                    'Несовпадающий тип физического интерфейса на концах кабеля.',
                    linkId=link['id'], nodeIds=[sa, sb])

        # 2. Speed bottleneck
        requested = link.get('speedMbps')
        if requested and requested > min(sp_a, sp_b):
            add('error', 'LINK_SPEED_UNSUPPORTED',
                f'Скорость кабеля {requested} Мбит/с выше возможностей портов',
                f'{na["name"]}:{spec_a["name"]} ({sp_a} Мбит/с) ↔ {nb["name"]}:{spec_b["name"]} ({sp_b} Мбит/с).',
                linkId=link['id'], nodeIds=[sa, sb])
        if max(sp_a, sp_b) >= 10000 and min(sp_a, sp_b) <= 2500:
            add('warning', 'SPEED_BOTTLENECK',
                f'Понижение скорости {max(sp_a, sp_b)//1000}G → {min(sp_a, sp_b)//1000}G',
                f'{na["name"]}:{spec_a["name"]} ({sp_a}M) подключён к {nb["name"]}:{spec_b["name"]} ({sp_b}M).',
                linkId=link['id'], nodeIds=[sa, sb])

        # 3. PoE checks
        prof_a, prof_b = resolve_model_profile(na), resolve_model_profile(nb)
        draw_a = float(na.get('poeDraw') if na.get('poeDraw') is not None else (prof_a.get('hardware') or {}).get('poeDrawWatts', 0))
        draw_b = float(nb.get('poeDraw') if nb.get('poeDraw') is not None else (prof_b.get('hardware') or {}).get('poeDrawWatts', 0))
        if draw_b > 0 and spec_a.get('poeOut') is None and (prof_a.get('hardware') or {}).get('role') != 'patch-panel':
            add('error', 'NO_POE_ON_PORT',
                f'Нет PoE-питания на порту для {nb["name"]}',
                f'{nb["name"]} требует {draw_b:g} Вт PoE, но порт {na["name"]}:{spec_a["name"]} не поддерживает PoE-Out.',
                linkId=link['id'], nodeIds=[sa, sb])
        elif draw_b > 0 and spec_a.get('poeOut'):
            cap = _poe_watts_budget_for_std(spec_a['poeOut'])
            if draw_b > cap:
                add('error', 'POE_PORT_OVERLOAD',
                    f'Недостаточная мощность PoE ({spec_a["poeOut"]}) для {nb["name"]}',
                    f'{nb["name"]} требует {draw_b:g} Вт, а порт 802.3{spec_a["poeOut"]} выдаёт до {cap:g} Вт.',
                    linkId=link['id'], nodeIds=[sa, sb])
            poe_usage[sa] += draw_b

        if draw_a > 0 and spec_b.get('poeOut') is None and (prof_b.get('hardware') or {}).get('role') != 'patch-panel':
            add('error', 'NO_POE_ON_PORT',
                f'Нет PoE-питания на порту для {na["name"]}',
                f'{na["name"]} требует {draw_a:g} Вт PoE, но порт {nb["name"]}:{spec_b["name"]} не поддерживает PoE-Out.',
                linkId=link['id'], nodeIds=[sa, sb])
        elif draw_a > 0 and spec_b.get('poeOut'):
            cap = _poe_watts_budget_for_std(spec_b['poeOut'])
            if draw_a > cap:
                add('error', 'POE_PORT_OVERLOAD',
                    f'Недостаточная мощность PoE ({spec_b["poeOut"]}) для {na["name"]}',
                    f'{na["name"]} требует {draw_a:g} Вт, а порт 802.3{spec_b["poeOut"]} выдаёт до {cap:g} Вт.',
                    linkId=link['id'], nodeIds=[sa, sb])
            poe_usage[sb] += draw_a

        # 4. PortPlan VLAN symmetry check
        plan_a = (na.get('portPlan') or {}).get(str(pa))
        plan_b = (nb.get('portPlan') or {}).get(str(pb))
        if plan_a and plan_b:
            fallback_vlans = parse_vlan_spec(link.get('vlans'))
            a_tagged, a_native = port_vlan_membership(plan_a, fallback_vlans)
            b_tagged, b_native = port_vlan_membership(plan_b, fallback_vlans)
            if (a_tagged, a_native) != (b_tagged, b_native):
                diff = sorted((a_tagged ^ b_tagged) | (a_native ^ b_native))
                add('error', 'VLAN_LINK_MISMATCH',
                    f'Несовпадение VLAN на кабеле {na["name"]}:{spec_a["name"]} ↔ {nb["name"]}:{spec_b["name"]}',
                    f'Различается членство или тегирование VLAN {", ".join(map(str, diff))}. Проверьте режим и PVID обоих портов.',
                    linkId=link['id'], nodeIds=[sa, sb])

    # 5. PoE switch budgets & SPOF
    poe_summary = []
    for nid, node in nodes.items():
        hw = (resolve_model_profile(node).get('hardware') or {})
        budget = float(hw.get('poeBudgetWatts') or 0)
        used = round(poe_usage.get(nid, 0.0), 1)
        if budget > 0:
            pct = round(used * 100.0 / budget, 1)
            poe_summary.append({'id': nid, 'name': node['name'], 'usedWatts': used, 'budgetWatts': budget, 'percent': pct})
            if used > budget:
                add('error', 'POE_BUDGET_EXCEEDED',
                    f'Превышен PoE-бюджет на {node["name"]}: {used:g} / {budget:g} Вт',
                    'Уменьшите число PoE-клиентов или выберите коммутатор с большим бюджетом.',
                    nodeIds=[nid])
            elif pct >= 85.0:
                add('warning', 'POE_BUDGET_HIGH',
                    f'PoE-бюджет {node["name"]} загружен на {pct:g}% ({used:g}/{budget:g} Вт)',
                    'Рекомендуется оставлять минимум 15–20% запаса PoE-бюджета.',
                    nodeIds=[nid])

        if hw.get('role') in ('switch', 'server') and node.get('kind') != 'nat':
            if node_link_counts.get(nid, 0) == 1 and len(node.get('ports', [])) >= 4:
                add('info', 'SPOF_SINGLE_LINK',
                    f'Единая точка отказа (1 кабель): {node["name"]}',
                    'У устройства подключён только 1 физический порт — при обрыве линка оно потеряет связь.',
                    nodeIds=[nid])

    # 6. Physical rack layout and power
    rack_summary = []
    inventory = rack_inventory(graph)
    racks = {row['id']: row for row in inventory['racks']}
    for conflict in inventory['conflicts']:
        code = conflict['code']
        ids = conflict['nodeIds']
        names = ', '.join(nodes[nid]['name'] for nid in ids if nid in nodes)
        rack = racks.get(conflict.get('rackId'))
        if code == 'RACK_ID_UNKNOWN':
            add('warning', code, f'Стойка устройства {names} отсутствует',
                'Назначьте существующую стойку или снимите привязку устройства.', nodeIds=ids)
            continue
        name = rack['name']
        units = ', '.join(str(unit) for unit in conflict.get('units', []))
        refs = {'nodeIds': ids, 'groupId': rack['id']}
        if code == 'RACK_OVERFLOW':
            add('error', code, f'{names} выходит за пределы {rack["rackUnits"]}U в «{name}»',
                f'За пределами стойки находятся юниты {units}.', **refs)
        elif code == 'RACK_UNIT_COLLISION':
            add('error', code, f'Конфликт юнитов {units}U в «{name}»',
                f'Устройства {names} занимают одну позицию.', **refs)
        elif code == 'RACK_HEIGHT_REQUIRED':
            add('warning', code, f'Не указана высота {names} в «{name}»',
                'Укажите высоту оборудования перед размещением.', **refs)
        elif code == 'RACK_POWER_OVER_BUDGET':
            add('warning', code, f'Превышен бюджет питания «{name}»',
                f'Нагрузка {rack["powerUsedW"]:g} Вт при бюджете {rack["powerBudgetW"]:g} Вт.', **refs)
    for gid, rack in racks.items():
        total_watts = rack['powerUsedW']
        ups_watts = rack['upsW']
        if ups_watts > 0 and total_watts > ups_watts:
            add('warning', 'UPS_OVERLOAD',
                f'Нагрузка шкафа «{rack["name"]}» ({total_watts:.0f} Вт) выше мощности ИБП ({ups_watts:.0f} Вт)',
                'Установите более мощный ИБП или разделите питание.',
                groupId=gid)
        rack_summary.append({
            'id': gid, 'name': rack['name'], 'rackUnits': rack['rackUnits'],
            'usedUnits': rack['usedUnits'], 'powerWatts': total_watts, 'upsWatts': ups_watts,
            'powerBudgetW': rack['powerBudgetW'], 'unmountedCount': len(rack['unmounted']),
        })

    errors = sum(1 for f in findings if f['severity'] == 'error')
    warnings = sum(1 for f in findings if f['severity'] == 'warning')
    infos = sum(1 for f in findings if f['severity'] == 'info')
    return {
        'summary': {'total': len(findings), 'errors': errors, 'warnings': warnings, 'infos': infos},
        'findings': findings,
        'poeSummary': poe_summary,
        'rackSummary': rack_summary,
    }


def build_design_bom(graph):
    """Build Bill of Materials (equipment + transceivers/cables), patch schedule, and IP/VLAN plan."""
    nodes = {n['id']: n for n in graph.get('nodes', [])}
    links = graph.get('links', [])
    groups = {g['id']: g['name'] for g in graph.get('groups', [])}
    inventory = rack_inventory(graph)
    heights = {item['nodeId']: item['height'] for item in inventory['availableNodes']}
    physical_locations = {
        device['nodeId']: {
            'rackId': rack['id'], 'rackName': rack['name'], 'rackUnit': device['unit'], 'rackLocation': rack['location'],
        }
        for rack in inventory['racks']
        for device in rack['placements']
    }

    used_ports = {nid: 0 for nid in nodes}
    for link in links:
        if link.get('disabled'):
            continue
        if link['a'][0] in used_ports:
            used_ports[link['a'][0]] += 1
        if link['b'][0] in used_ports:
            used_ports[link['b'][0]] += 1

    equip_map = {}
    for nid, node in nodes.items():
        if node.get('kind') == 'nat':
            continue
        prof = resolve_model_profile(node)
        hw = prof.get('hardware') or {}
        mid = prof.get('id') or node.get('model') or node.get('kind', 'device')
        entry = equip_map.setdefault(mid, {
            'modelId': mid,
            'label': prof.get('label', mid),
            'vendor': hw.get('vendor', 'mikrotik'),
            'role': hw.get('role', 'router'),
            'qty': 0,
            'totalPorts': 0,
            'usedPorts': 0,
            'rackUnitsEach': int(hw.get('rackUnits') or 0),
            'totalRackUnits': 0,
            'powerWattsTotal': 0.0,
            'poeBudgetTotal': 0.0,
            'nodes': [],
        })
        entry['qty'] += 1
        entry['totalPorts'] += len(node.get('ports', []))
        entry['usedPorts'] += used_ports.get(nid, 0)
        entry['totalRackUnits'] += heights.get(nid, 0)
        pw = float(hw.get('powerWatts') or 0)
        if pw > 0:
            entry['powerWattsTotal'] += pw
        entry['poeBudgetTotal'] += float(hw.get('poeBudgetWatts') or 0)
        entry['nodes'].append(node['name'])

    trans_counts = {}
    cable_schedule = []
    for link in links:
        sa, pa = link['a']
        sb, pb = link['b']
        na, nb = nodes.get(sa), nodes.get(sb)
        if not na or not nb:
            continue
        spec_a = node_port_spec(na, pa)
        spec_b = node_port_spec(nb, pb)
        media = _effective_link_media(link, spec_a, spec_b)
        speed = _effective_link_speed(link, spec_a, spec_b)
        length = link.get('lengthM') or (1.5 if media == 'dac' else 3.0)
        rack_a, rack_b = physical_locations.get(sa), physical_locations.get(sb)
        cable_schedule.append({
            'id': link['id'],
            'label': link.get('label') or link['id'],
            'disabled': bool(link.get('disabled')),
            'groupA': rack_a['rackName'] if rack_a else groups.get(na.get('groupId'), 'Корень'),
            'rackA': rack_a,
            'nodeA': na['name'],
            'portA': spec_a['name'],
            'mediaA': spec_a.get('media', 'rj45'),
            'groupB': rack_b['rackName'] if rack_b else groups.get(nb.get('groupId'), 'Корень'),
            'rackB': rack_b,
            'nodeB': nb['name'],
            'portB': spec_b['name'],
            'mediaB': spec_b.get('media', 'rj45'),
            'media': media,
            'speedMbps': speed,
            'requestedSpeedMbps': link.get('speedMbps'),
            'lengthM': length,
            'lag': link.get('lag') or '',
            'vlans': link.get('vlans') or '',
        })
        if link.get('disabled'):
            continue
        ma, mb = spec_a.get('media', 'rj45'), spec_b.get('media', 'rj45')
        if media == 'dac':
            form = 'QSFP28 100G' if speed >= 100000 else ('QSFP+ 40G' if speed >= 40000 else ('SFP28 25G' if speed >= 25000 else 'SFP+ 10G'))
            key = f'DAC кабель {form} ({length:g} м)'
            trans_counts[key] = trans_counts.get(key, 0) + 1
        elif media in ('fiber-sm', 'fiber-mm'):
            kind_f = 'OS2 Одномод' if media == 'fiber-sm' else 'OM4 Многомод'
            p_key = f'Оптический патч-корд LC-LC {kind_f} (~{length:g} м)'
            trans_counts[p_key] = trans_counts.get(p_key, 0) + 1
            for m in (ma, mb):
                if m in ('sfp', 'sfp+', 'sfp28', 'qsfp+', 'qsfp28', 'combo'):
                    t_key = f'Оптический трансивер {m.upper()} ({kind_f})'
                    trans_counts[t_key] = trans_counts.get(t_key, 0) + 1
        elif media == 'copper':
            p_key = 'Патч-корд витая пара Cat6A RJ45'
            trans_counts[p_key] = trans_counts.get(p_key, 0) + 1
            for m in (ma, mb):
                if m in ('sfp', 'sfp+'):
                    t_key = f'Медный трансивер {m.upper()}-RJ45 (1G/10GBASE-T)'
                    trans_counts[t_key] = trans_counts.get(t_key, 0) + 1

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(['Маркировка', 'ID', 'Шкаф А', 'Устройство А', 'Порт А', 'Шкаф Б', 'Устройство Б', 'Порт Б', 'Среда', 'Скорость (Мбит/с)', 'Длина (м)', 'LAG', 'VLANs'])
    for row in cable_schedule:
        writer.writerow([
            row['label'], row['id'], row['groupA'], row['nodeA'], row['portA'],
            row['groupB'], row['nodeB'], row['portB'], row['media'],
            row['speedMbps'], row['lengthM'], row['lag'], row['vlans'],
        ])

    ip_plan = []
    for n in nodes.values():
        if n.get('mgmtIp') or n.get('vlans'):
            rack = physical_locations.get(n['id'])
            ip_plan.append({
                'id': n['id'],
                'name': n['name'],
                'group': rack['rackName'] if rack else groups.get(n.get('groupId'), 'Корень'),
                **(rack or {}),
                'mgmtIp': n.get('mgmtIp') or '',
                'mgmtVlan': n.get('mgmtVlan'),
                'vlans': n.get('vlans') or [],
            })

    return {
        'equipment': sorted(equip_map.values(), key=lambda x: (x['vendor'], x['label'])),
        'transceiversAndCables': [{'item': k, 'qty': v} for k, v in sorted(trans_counts.items())],
        'cableSchedule': cable_schedule,
        'cablesCsv': buf.getvalue(),
        'ipVlanPlan': ip_plan,
        'totals': {
            'devices': sum(e['qty'] for e in equip_map.values()),
            'links': len([c for c in cable_schedule if not c['disabled']]),
            'rackUnits': sum(e['totalRackUnits'] for e in equip_map.values()),
            'catalogRackUnits': sum(e['rackUnitsEach'] * e['qty'] for e in equip_map.values()),
            'occupiedRackUnits': sum(rack['usedUnits'] for rack in inventory['racks']),
            'powerWatts': round(sum(e['powerWattsTotal'] for e in equip_map.values()), 1),
            'poeBudgetWatts': round(sum(e['poeBudgetTotal'] for e in equip_map.values()), 1),
        },
    }


def generate_node_cli(graph, node_id):
    """Generate starter CLI configuration or port profile matrix from topology & portPlan."""
    nodes = {n['id']: n for n in graph.get('nodes', [])}
    node = nodes.get(node_id)
    if not node:
        raise ValueError('Узел не найден')
    prof = resolve_model_profile(node)
    hw = prof.get('hardware') or {}
    vendor = hw.get('vendor')
    role = hw.get('role', 'switch')
    if (vendor not in ('mikrotik', 'tplink', 'eltex', 'unifi')
            or node.get('kind', 'router') not in ('router', 'device')
            or (vendor == 'tplink' and role != 'switch') or (vendor == 'eltex' and role == 'ap')):
        raise ValueError('Для этой модели нет CLI-шаблона. Используйте паспорт или кабельный журнал.')
    model_id = (prof.get('id') or '').lower()

    # Collect neighbors per port
    neighbors = {}
    link_vlans = {}
    link_lags = {}
    for l in graph.get('links', []):
        if l.get('disabled'):
            continue
        if l['a'][0] == node_id:
            nb = nodes.get(l['b'][0])
            if nb:
                nb_spec = node_port_spec(nb, l['b'][1])
                neighbors[l['a'][1]] = f"{nb['name']} {nb_spec['name']}"
                if l.get('vlans'):
                    link_vlans[l['a'][1]] = parse_vlan_spec(l['vlans'])
                if l.get('lag'):
                    link_lags[l['a'][1]] = l['lag']
        elif l['b'][0] == node_id:
            nb = nodes.get(l['a'][0])
            if nb:
                nb_spec = node_port_spec(nb, l['a'][1])
                neighbors[l['b'][1]] = f"{nb['name']} {nb_spec['name']}"
                if l.get('vlans'):
                    link_vlans[l['b'][1]] = parse_vlan_spec(l['vlans'])
                if l.get('lag'):
                    link_lags[l['b'][1]] = l['lag']

    plan = node.get('portPlan') or {}
    all_vids = set(v['id'] for v in (node.get('vlans') or []))
    if node.get('mgmtVlan'):
        all_vids.add(int(node['mgmtVlan']))
    for p in node.get('ports', []):
        pe = plan.get(str(p)) or {}
        if pe.get('pvid'):
            all_vids.add(int(pe['pvid']))
        all_vids.update(pe.get('vlans') or [])
        all_vids.update(link_vlans.get(p) or [])
    all_vids = sorted(all_vids) or [1]

    lines = [f'! Generated by NetForge Studio for {node["name"]} ({prof.get("label", model_id)})']

    if vendor == 'eltex' and ('esr' in model_id or role == 'router'):
        fmt = 'eltex-esr'
        lines.append(f'hostname {node["name"]}')
        lines.append('syslog console')
        lines.append('  virtual-serial')
        lines.append('exit')
        for p in node.get('ports', []):
            pname = node_port_spec(node, p)['name']
            pe = plan.get(str(p)) or {}
            nb = neighbors.get(p, '')
            lines.append(f'interface {pname}')
            if nb or pe.get('desc'):
                lines.append(f'  description "{pe.get("desc") or f"to {nb}"}"')
            lines.append('exit')
            for vid in (pe.get('vlans') or link_vlans.get(p) or []):
                lines.append(f'interface {pname}.{vid}')
                lines.append(f'  encapsulation dot1q {vid}')
                lines.append('exit')
        lines.append('commit')
        lines.append('confirm')
    elif vendor == 'eltex':
        fmt = 'eltex-mes'
        lines.append(f'hostname {node["name"]}')
        lines.append('vlan database')
        lines.append(f'  vlan {",".join(map(str, all_vids))}')
        lines.append('exit')
        lines.append('configure')
        for p in node.get('ports', []):
            pname = node_port_spec(node, p)['name']
            if pname.startswith('gi'):
                iface = f'gigabitethernet {pname[2:]}'
            elif pname.startswith('te'):
                iface = f'tengigabitethernet {pname[2:]}'
            elif pname.startswith('fo'):
                iface = f'fortygigabitethernet {pname[2:]}'
            else:
                iface = pname
            pe = plan.get(str(p)) or {}
            nb = neighbors.get(p, '')
            vids = pe.get('vlans') or link_vlans.get(p) or []
            pvid = pe.get('pvid')
            lag = pe.get('lag') or link_lags.get(p) or ''
            if not (nb or pe or vids or lag):
                continue
            lines.append(f'interface {iface}')
            if pe.get('desc') or nb:
                lines.append(f'  description "{pe.get("desc") or f"to {nb}"}"')
            if lag:
                ch = re.sub(r'\D+', '', lag) or '1'
                lines.append(f'  channel-group {ch} mode auto')
            elif pe.get('mode') == 'trunk' or len(vids) > 1:
                lines.append('  switchport mode trunk')
                if vids:
                    lines.append(f'  switchport trunk allowed vlan add {",".join(map(str, vids))}')
                if pvid:
                    lines.append(f'  switchport trunk native vlan {pvid}')
            elif pvid:
                lines.append('  switchport mode access')
                lines.append(f'  switchport access vlan {pvid}')
            lines.append('exit')
        if node.get('mgmtIp'):
            mv = node.get('mgmtVlan') or all_vids[0]
            lines.append(f'interface vlan {mv}')
            lines.append(f'  ip address {node["mgmtIp"]}')
            lines.append('exit')
        lines.append('end')
        lines.append('write')
    elif vendor == 'tplink':
        fmt = 'tplink-jetstream'
        lines.append(f'hostname "{node["name"]}"')
        for vid in all_vids:
            lines.append(f'vlan {vid}')
        lines.append('exit')
        for p in node.get('ports', []):
            pname = node_port_spec(node, p)['name']
            pe = plan.get(str(p)) or {}
            nb = neighbors.get(p, '')
            vids = pe.get('vlans') or link_vlans.get(p) or []
            pvid = pe.get('pvid')
            if not (nb or pe or vids):
                continue
            lines.append(f'interface {pname}')
            if pe.get('desc') or nb:
                lines.append(f'  description "{pe.get("desc") or f"to {nb}"}"')
            if vids:
                lines.append(f'  switchport general allowed vlan {",".join(map(str, vids))} tagged')
            if pvid:
                lines.append(f'  switchport pvid {pvid}')
                lines.append(f'  switchport general allowed vlan {pvid} untagged')
            lines.append('exit')
    elif vendor == 'unifi':
        fmt = 'unifi-port-matrix'
        lines = [f'# UniFi Network Application · Port Matrix for {node["name"]} ({prof.get("label", "")})']
        if node.get('mgmtIp'):
            lines.append(f'# Management IP: {node["mgmtIp"]} (VLAN {node.get("mgmtVlan") or 1})')
        lines.append('# Port | Neighbor | Native VLAN | Tagged VLANs | LAG / Profile')
        for p in node.get('ports', []):
            pname = node_port_spec(node, p)['name']
            pe = plan.get(str(p)) or {}
            nb = neighbors.get(p, '—')
            vids = ','.join(map(str, pe.get('vlans') or link_vlans.get(p) or [])) or 'None'
            pvid = pe.get('pvid') or 'Default (1)'
            lag = pe.get('lag') or link_lags.get(p) or '—'
            if nb != '—' or pe:
                lines.append(f'{pname:<12} | {nb:<24} | {str(pvid):<11} | {vids:<16} | {lag}')
    else:
        fmt = 'mikrotik-rsc'
        lines = [f'# RouterOS v7 starter config for {node["name"]} ({prof.get("label", "")})']
        lines.append(f'/system identity set name="{node["name"]}"')
        lines.append('/interface bridge add name=br-main vlan-filtering=yes')
        for p in node.get('ports', []):
            pname = node_port_spec(node, p)['name']
            pe = plan.get(str(p)) or {}
            nb = neighbors.get(p, '')
            pvid = pe.get('pvid') or 1
            cmt = pe.get('desc') or (f'to {nb}' if nb else '')
            if cmt:
                lines.append(f'/interface ethernet set [ find default-name={pname} ] comment="{cmt}"')
            if (nb or pe) and pe.get('mode') != 'routed':
                lines.append(f'/interface bridge port add bridge=br-main interface={pname} pvid={pvid}')
        memberships = {p: port_vlan_membership(plan.get(str(p)) or {}, link_vlans.get(p) or [])
                       for p in node.get('ports', [])}
        management_vlan = node.get('mgmtVlan') if node.get('mgmtIp') else None
        for vid in all_vids:
            if vid == 1 and management_vlan != 1 and not any(vid in tagged for tagged, _ in memberships.values()):
                continue
            tagged = ['br-main'] if vid == management_vlan else []
            tagged += [node_port_spec(node, p)['name'] for p, membership in memberships.items() if vid in membership[0]]
            untagged = [node_port_spec(node, p)['name'] for p, membership in memberships.items() if vid in membership[1]]
            if tagged or untagged:
                parts = [f'bridge=br-main vlan-ids={vid}']
                if tagged:
                    parts.append(f'tagged={",".join(tagged)}')
                if untagged:
                    parts.append(f'untagged={",".join(untagged)}')
                lines.append('/interface bridge vlan add ' + ' '.join(parts))
        if node.get('mgmtIp'):
            mv = node.get('mgmtVlan')
            if mv:
                lines.append(f'/interface vlan add name=vlan-mgmt vlan-id={mv} interface=br-main')
                lines.append(f'/ip address add address={node["mgmtIp"]} interface=vlan-mgmt')
            else:
                lines.append(f'/ip address add address={node["mgmtIp"]} interface=br-main')

    return {'nodeId': node_id, 'name': node['name'], 'vendor': vendor, 'format': fmt, 'config': '\n'.join(lines)}
