"""Cross-device operational state auditor & failover smoke tester for MikroTik Lab."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import re
import time


def _ros_bool(val):
    if isinstance(val, bool):
        return val
    return str(val or '').strip().lower() in ('true', 'yes', '1')


def _parse_csv(val):
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    if not val:
        return []
    return [x.strip() for x in str(val).split(',') if x.strip()]


def _parse_vlan_ids(spec):
    out = set()
    for part in _parse_csv(spec):
        if '-' in part:
            m = re.fullmatch(r'(\d+)-(\d+)', part)
            if m:
                lo, hi = int(m.group(1)), int(m.group(2))
                if 1 <= lo <= hi <= 4094 and (hi - lo) <= 512:
                    out.update(range(lo, hi + 1))
        elif part.isdigit():
            vid = int(part)
            if 1 <= vid <= 4094:
                out.add(vid)
    return out


def _safe_rest(lab, slot, creds, path):
    try:
        res = lab.mcp._rest_call(slot, creds['username'], creds['password'], 'GET', path)
        if isinstance(res, list) and all(isinstance(row, dict) for row in res):
            return res
        if isinstance(res, dict):
            return [res] if res else []
    except (RuntimeError, OSError, json.JSONDecodeError):
        return None
    return None


AUDIT_SECTIONS = {
    'bridgePorts': ('interface/bridge/port', 'порты моста'),
    'bridgeVlans': ('interface/bridge/vlan', 'таблица VLAN'),
    'bondings': ('interface/bonding', 'Bonding'),
    'vrrps': ('interface/vrrp', 'VRRP'),
    'ospf': ('routing/ospf/neighbor', 'OSPF'),
    'bgp': ('routing/bgp/session', 'BGP'),
}


def _collect_router(lab, node):
    slot = node['id']
    info = {
        'id': slot,
        'name': node['name'],
        'model': node.get('model') or 'CHR',
        'status': lab.status(slot),
        'restOk': False,
        'sections': {key: 'skipped' for key in AUDIT_SECTIONS},
        'error': None,
        'bridgePorts': [],
        'bridgeVlans': [],
        'bondings': [],
        'vrrps': [],
        'ospf': [],
        'bgp': [],
    }
    if info['status'] != 'running':
        info['error'] = f'Статус: {info["status"]}'
        return info
    try:
        creds = lab.credentials(slot)
    except Exception as exc:
        info['error'] = str(exc)
        return info

    run = lab.runs.get(slot)
    if run and (run.management_error or run.script_error):
        info['error'] = run.management_error or run.script_error

    for key, (path, _) in AUDIT_SECTIONS.items():
        rows = _safe_rest(lab, slot, creds, path)
        info['sections'][key] = 'ok' if rows is not None else 'error'
        if rows is not None:
            info[key] = rows
    info['restOk'] = all(state == 'ok' for state in info['sections'].values())
    return info


def _resolve_iface_vlan_profile(rdata, iface_name):
    """Return effective bridge VLAN membership for a physical/virtual router interface."""
    eff_iface = iface_name
    via_bond = None
    for b in rdata['bondings']:
        if _ros_bool(b.get('disabled')):
            continue
        if iface_name in _parse_csv(b.get('slaves')):
            via_bond = b.get('name') or iface_name
            eff_iface = via_bond
            break

    bp_row = None
    for row in rdata['bridgePorts']:
        if _ros_bool(row.get('disabled')):
            continue
        if row.get('interface') == eff_iface:
            bp_row = row
            break

    all_bridge_vlans = set()
    tagged = set()
    untagged = set()
    if bp_row:
        bridge = bp_row.get('bridge')
        pvid = int(bp_row['pvid']) if str(bp_row.get('pvid', '')).isdigit() else 1
        frame_types = bp_row.get('frame-types', 'admit-all')
        for vr in rdata['bridgeVlans']:
            if _ros_bool(vr.get('disabled')) or vr.get('bridge') != bridge:
                continue
            vids = _parse_vlan_ids(vr.get('vlan-ids'))
            all_bridge_vlans.update(vids)
            t_ports = set(_parse_csv(vr.get('tagged'))) | set(_parse_csv(vr.get('current-tagged')))
            u_ports = set(_parse_csv(vr.get('untagged'))) | set(_parse_csv(vr.get('current-untagged')))
            if eff_iface in t_ports:
                tagged.update(vids)
            if eff_iface in u_ports:
                untagged.update(vids)
        if frame_types != 'admit-only-vlan-tagged' and 1 <= pvid <= 4094:
            untagged.add(pvid)
        return {
            'bridge': bridge,
            'iface': eff_iface,
            'viaBond': via_bond,
            'pvid': pvid,
            'frameTypes': frame_types,
            'tagged': tagged,
            'untagged': untagged,
            'bridgeAllVlans': all_bridge_vlans,
        }
    return None


def _port_name(node, port):
    if node and isinstance(node.get('portNames'), dict):
        return node['portNames'].get(str(port), f'ether{port}')
    return f'ether{port}'


def run_network_audit(lab):
    """Run live cross-device audit (REST health, VLAN trunk mismatches, Bonding, VRRP, OSPF/BGP)."""
    with lab.lock:
        nodes = [dict(n) for n in lab.graph['nodes']]
        links = [dict(l) for l in lab.graph['links']]

    by_id = {n['id']: n for n in nodes}
    routers = [n for n in nodes if n.get('kind', 'router') == 'router']
    collected = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {pool.submit(_collect_router, lab, r): r['id'] for r in routers}
        for fut in as_completed(futs):
            res = fut.result()
            collected[res['id']] = res

    router_issues = []
    for r in routers:
        rd = collected[r['id']]
        if rd['status'] != 'running' or rd['error'] or not rd['restOk']:
            failed = [label for key, (_, label) in AUDIT_SECTIONS.items() if rd['sections'][key] == 'error']
            details = [rd['error']] if rd['error'] else []
            if failed:
                details.append(f'Не удалось проверить: {", ".join(failed)}')
            router_issues.append({
                'id': r['id'],
                'name': r['name'],
                'status': rd['status'],
                'restOk': rd['restOk'],
                'message': '. '.join(details) or 'REST API недоступен',
                'sections': rd['sections'],
            })

    # 1. Link & L2 VLAN trunk mismatch checks + VLAN X-Ray map
    link_audits = []
    vlan_mismatches = 0
    vlan_xray = {}
    for link in links:
        a_id, a_port = link['a']
        b_id, b_port = link['b']
        n_a, n_b = by_id.get(a_id), by_id.get(b_id)
        if not n_a or not n_b:
            continue
        label_a = f"{n_a['name']} · {_port_name(n_a, a_port)}"
        label_b = f"{n_b['name']} · {_port_name(n_b, b_port)}"
        if link.get('disabled'):
            link_audits.append({
                'linkId': link['id'], 'a': label_a, 'b': label_b,
                'severity': 'warn', 'detail': 'Линк разорван вручную (Link Down)',
            })
            continue
        if n_a.get('kind', 'router') != 'router' or n_b.get('kind', 'router') != 'router':
            continue
        rd_a, rd_b = collected.get(a_id), collected.get(b_id)
        if any(not rd or any(rd['sections'][key] != 'ok' for key in ('bridgePorts', 'bridgeVlans', 'bondings'))
               for rd in (rd_a, rd_b)):
            continue
        prof_a = _resolve_iface_vlan_profile(rd_a, _port_name(n_a, a_port))
        prof_b = _resolve_iface_vlan_profile(rd_b, _port_name(n_b, b_port))
        if not prof_a or not prof_b:
            continue

        all_seen_vlans = (prof_a['tagged'] | prof_a['untagged'] | prof_b['tagged'] | prof_b['untagged'])
        for vid in all_seen_vlans:
            a_mode = 'tagged' if vid in prof_a['tagged'] else ('untagged' if vid in prof_a['untagged'] else 'none')
            b_mode = 'tagged' if vid in prof_b['tagged'] else ('untagged' if vid in prof_b['untagged'] else 'none')
            is_err = (vid in ((prof_a['tagged'] - prof_b['tagged']) & prof_b['bridgeAllVlans'])) or (
                vid in ((prof_b['tagged'] - prof_a['tagged']) & prof_a['bridgeAllVlans'])
            )
            vlan_xray.setdefault(str(vid), []).append({
                'linkId': link['id'], 'aMode': a_mode, 'bMode': b_mode, 'mismatch': is_err,
            })

        only_a = sorted((prof_a['tagged'] - prof_b['tagged']) & prof_b['bridgeAllVlans'])
        only_b = sorted((prof_b['tagged'] - prof_a['tagged']) & prof_a['bridgeAllVlans'])
        pvid_mismatch = (
            prof_a['frameTypes'] != 'admit-only-vlan-tagged'
            and prof_b['frameTypes'] != 'admit-only-vlan-tagged'
            and prof_a['pvid'] != prof_b['pvid']
        )
        problems = []
        fixes = []
        if only_a:
            problems.append(f"VLAN {','.join(map(str, only_a))} передаётся с {n_a['name']}, но отсутствует на порту {n_b['name']}")
            fixes.append({'routerId': b_id, 'routerName': n_b['name'], 'bridge': prof_b['bridge'], 'port': prof_b['iface'], 'vlans': only_a})
        if only_b:
            problems.append(f"VLAN {','.join(map(str, only_b))} настроен на {n_b['name']}, но не отдан с порта {n_a['name']}")
            fixes.append({'routerId': a_id, 'routerName': n_a['name'], 'bridge': prof_a['bridge'], 'port': prof_a['iface'], 'vlans': only_b})
        if pvid_mismatch:
            problems.append(f"Разный PVID: {prof_a['pvid']} ({n_a['name']}) ≠ {prof_b['pvid']} ({n_b['name']})")
        if problems:
            vlan_mismatches += 1
            link_audits.append({
                'linkId': link['id'], 'a': label_a, 'b': label_b,
                'severity': 'error', 'detail': '; '.join(problems),
                'onlyA': only_a, 'onlyB': only_b, 'fixes': fixes,
            })

    # 2. Bonding / LACP health
    bond_issues = []
    for r in routers:
        rd = collected[r['id']]
        if rd['sections']['bondings'] != 'ok':
            continue
        for b in rd['bondings']:
            if _ros_bool(b.get('disabled')):
                continue
            mode = b.get('mode', '')
            slaves = _parse_csv(b.get('slaves'))
            # RouterOS `print` (REST GET) does not expose `active-ports`; it exists only in `monitor`.
            has_active_info = 'active-ports' in b
            active = _parse_csv(b.get('active-ports'))
            running = _ros_bool(b.get('running'))
            bname = b.get('name', 'bonding')
            if not running or (has_active_info and not active):
                bond_issues.append({
                    'routerId': r['id'], 'router': r['name'], 'bond': bname, 'mode': mode,
                    'slaves': len(slaves), 'active': len(active), 'severity': 'error',
                    'detail': f'Bond {bname} ({mode}) не работает (running=false)',
                })
            elif has_active_info and mode != 'active-backup' and len(active) < len(slaves):
                bond_issues.append({
                    'routerId': r['id'], 'router': r['name'], 'bond': bname, 'mode': mode,
                    'slaves': len(slaves), 'active': len(active), 'severity': 'warn',
                    'detail': f'Деградация {bname} ({mode}): активен {len(active)} из {len(slaves)} портов ({",".join(active)})',
                })

    # 3. VRRP health & Split-Brain audit
    vrrp_map = {}
    for r in routers:
        rd = collected[r['id']]
        if rd['sections']['vrrps'] != 'ok':
            continue
        for v in rd['vrrps']:
            if _ros_bool(v.get('disabled')):
                continue
            vrid = str(v.get('vrid', '?'))
            iface = str(v.get('interface', ''))
            key = f'VRID {vrid} ({iface})'
            is_master = _ros_bool(v.get('running'))
            entry = {
                'routerId': r['id'], 'router': r['name'],
                'name': v.get('name', key), 'priority': v.get('priority', ''),
                'role': 'MASTER' if is_master else ('INVALID' if _ros_bool(v.get('invalid')) else 'BACKUP'),
            }
            vrrp_map.setdefault(key, []).append(entry)

    vrrp_groups = []
    vrrp_issues = 0
    for key, members in sorted(vrrp_map.items()):
        masters = [m for m in members if m['role'] == 'MASTER']
        invalids = [m for m in members if m['role'] == 'INVALID']
        if len(masters) == 1 and not invalids:
            status, detail = 'ok', f"MASTER: {masters[0]['router']}"
        elif len(masters) > 1:
            vrrp_issues += 1
            status, detail = 'error', f"Split-Brain! Несколько MASTER: {', '.join(m['router'] for m in masters)}"
        elif len(masters) == 0:
            vrrp_issues += 1
            status, detail = 'error', 'Нет активного MASTER'
        else:
            vrrp_issues += 1
            status, detail = 'warn', f"Некорректный статус VRRP ({len(invalids)} invalid)"
        vrrp_groups.append({'key': key, 'status': status, 'detail': detail, 'members': members})

    # 4. OSPF & BGP adjacencies
    routing_issues = []
    ospf_count = 0
    bgp_count = 0
    for r in routers:
        rd = collected[r['id']]
        for n in rd['ospf']:
            ospf_count += 1
            state = str(n.get('state', '')).lower()
            if state and 'full' not in state and '2way' not in state:
                routing_issues.append({
                    'proto': 'OSPF', 'routerId': r['id'], 'router': r['name'],
                    'peer': n.get('router-id') or n.get('address') or '?',
                    'detail': f"Состояние OSPF {n.get('state')}",
                })
        for s in rd['bgp']:
            if _ros_bool(s.get('disabled')):
                continue
            bgp_count += 1
            est = _ros_bool(s.get('established')) or str(s.get('state', '')).lower() == 'established'
            if not est:
                routing_issues.append({
                    'proto': 'BGP', 'routerId': r['id'], 'router': r['name'],
                    'peer': s.get('remote.address') or s.get('name') or '?',
                    'detail': f"BGP не установлен ({s.get('state', 'down')})",
                })

    disruption_count = sum(1 for link in link_audits if link['severity'] == 'warn')
    total_issues = len(router_issues) + vlan_mismatches + len(bond_issues) + vrrp_issues + len(routing_issues) + disruption_count
    checked = sum(1 for d in collected.values() if d['restOk'])
    if not routers or checked < len(routers):
        overall = 'partial'
    else:
        overall = 'warn' if total_issues else 'ok'
    return {
        'timestamp': int(time.time()),
        'summary': {
            'status': overall,
            'routersTotal': len(routers),
            'routersChecked': checked,
            'issuesCount': total_issues,
            'routerIssues': len(router_issues),
            'vlanMismatches': vlan_mismatches,
            'bondIssues': len(bond_issues),
            'vrrpOk': sum(1 for g in vrrp_groups if g['status'] == 'ok'),
            'vrrpTotal': len(vrrp_groups),
            'vrrpIssues': vrrp_issues,
            'ospfCount': ospf_count,
            'bgpCount': bgp_count,
            'routingIssues': len(routing_issues),
        },
        'routerIssues': router_issues,
        'linkAudits': link_audits,
        'vlanXray': vlan_xray,
        'bondIssues': bond_issues,
        'vrrpGroups': vrrp_groups,
        'routingIssues': routing_issues,
    }


def apply_vlan_fix(lab, link_id):
    """Add missing tagged VLAN port entries on routers for a mismatched trunk cable."""
    audit = run_network_audit(lab)
    item = next((x for x in audit['linkAudits'] if x['linkId'] == link_id and x.get('fixes')), None)
    if not item:
        raise ValueError('Для этого кабеля не найдены автоматически исправимые VLAN-расхождения')

    applied = []
    for fix in item['fixes']:
        slot = fix['routerId']
        creds = lab.credentials(slot)
        bridge = fix['bridge']
        port_name = fix['port']
        vlans_table = _safe_rest(lab, slot, creds, 'interface/bridge/vlan')
        if vlans_table is None:
            raise ValueError(f"Не удалось прочитать VLAN перед изменением на {fix['routerName']}")
        for vid in fix['vlans']:
            target_row = None
            for row in vlans_table:
                if row.get('bridge') == bridge and vid in _parse_vlan_ids(row.get('vlan-ids')):
                    target_row = row
                    break
            if target_row and target_row.get('.id') and str(target_row.get('vlan-ids', '')).isdigit():
                cur_tagged = _parse_csv(target_row.get('tagged'))
                if port_name not in cur_tagged:
                    cur_tagged.append(port_name)
                    lab.mcp._rest_call(slot, creds['username'], creds['password'], 'PATCH',
                                       f"interface/bridge/vlan/{target_row['.id']}",
                                       body={'tagged': ','.join(cur_tagged)})
                    applied.append(f"{fix['routerName']}: +{port_name} → VLAN {vid}")
            else:
                lab.mcp._rest_call(slot, creds['username'], creds['password'], 'PUT',
                                   'interface/bridge/vlan',
                                   body={'bridge': bridge, 'vlan-ids': str(vid), 'tagged': f'{bridge},{port_name}'})
                applied.append(f"{fix['routerName']}: +VLAN {vid} ({port_name})")
    return {'linkId': link_id, 'applied': applied}


def _ping_ok(output):
    m = re.search(r'(\d+)\s+packets?\s+transmitted,\s+(\d+)\s+(?:packets?\s+)?received\b', output or '')
    return bool(m and int(m.group(2)) > 0)


def run_failover_test(lab, pc_slot=None, target='8.8.8.8', link_id=None):
    """Run automated E2E connectivity test from a test PC, optionally pulsing a link down/up."""
    with lab.lock:
        pcs = [dict(n) for n in lab.graph['nodes'] if n.get('kind') == 'pc' and lab.status(n['id']) == 'running']
        links = [dict(l) for l in lab.graph['links']]
        by_id = {n['id']: n for n in lab.graph['nodes']}

    if not pcs:
        raise ValueError('Нет запущенных тестовых ПК / серверов для проверки связности')
    if pc_slot is not None:
        pc = next((p for p in pcs if p['id'] == pc_slot), None)
        if not pc:
            raise ValueError('Указанный тестовый ПК не запущен или не найден')
    else:
        pc = pcs[0]

    base_out = lab.pc_command(pc['id'], f'ping {target}')['output']
    base_ok = _ping_ok(base_out)
    result = {
        'pcId': pc['id'],
        'pcName': pc['name'],
        'target': target,
        'baseline': {'ok': base_ok, 'output': base_out.strip()},
        'duringOutage': None,
        'recovered': None,
        'linkLabel': None,
        'ok': base_ok,
    }
    if not link_id:
        return result

    target_link = next((l for l in links if l['id'] == link_id), None)
    if not target_link:
        raise ValueError('Указанный кабель не найден')
    if target_link.get('disabled'):
        raise ValueError('Указанный кабель уже отключён')
    na, nb = by_id.get(target_link['a'][0], {}), by_id.get(target_link['b'][0], {})
    result['linkLabel'] = f"{na.get('name', '?')}:{_port_name(na, target_link['a'][1])} ↔ {nb.get('name', '?')}:{_port_name(nb, target_link['b'][1])}"

    try:
        lab.update_link_state(link_id, {'disabled': True})
        time.sleep(3.5)
        outage_out = lab.pc_command(pc['id'], f'ping {target}')['output']
        outage_ok = _ping_ok(outage_out)
        result['duringOutage'] = {'ok': outage_ok, 'output': outage_out.strip()}
    finally:
        lab.update_link_state(link_id, {'disabled': False})

    time.sleep(1.5)
    rec_out = lab.pc_command(pc['id'], f'ping {target}')['output']
    rec_ok = _ping_ok(rec_out)
    result['recovered'] = {'ok': rec_ok, 'output': rec_out.strip()}
    result['ok'] = bool(base_ok and result['duringOutage']['ok'] and rec_ok)
    return result
