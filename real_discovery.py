"""Smart L2/L3 network discovery, hardware fingerprinting, and exact port-to-port topology builder."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import ipaddress
import re
import secrets
import socket
import ssl
import urllib.request

from design_catalog import DESIGN_MODELS
from models_catalog import MIKROTIK_MODELS

VIRTUAL_IF_PREFIXES = (
    'bridge', 'br-', 'br0', 'br1', 'vlan', 'bond', 'lag', 'po', 'port-channel',
    'lo', 'loopback', 'wg', 'wireguard', 'ovpn', 'l2tp', 'pptp', 'sstp', 'pppoe',
    'vrrp', 'eoip', 'gre', 'ipip', '6to4', 'sit', 'tun', 'tap', 'docker', 'veth',
    'back-to-home', 'lte',
)

OUI_VENDORS = {
    '04:F4:1C': 'mikrotik', '08:55:31': 'mikrotik', '18:FD:74': 'mikrotik',
    '2C:C8:1B': 'mikrotik', '48:8F:5A': 'mikrotik', '48:A9:8A': 'mikrotik',
    '4C:5E:0C': 'mikrotik', '64:D1:54': 'mikrotik', '6C:3B:6B': 'mikrotik',
    '74:4D:28': 'mikrotik', '78:9A:18': 'mikrotik', 'B8:69:F4': 'mikrotik',
    'C4:AD:34': 'mikrotik', 'CC:2D:E0': 'mikrotik', 'D4:01:C3': 'mikrotik',
    'DC:2C:6E': 'mikrotik', 'E4:8D:8C': 'mikrotik',
    '24:5A:4C': 'unifi', '44:D9:E7': 'unifi', '60:22:32': 'unifi',
    '70:A7:41': 'unifi', '74:83:C2': 'unifi', '78:8A:20': 'unifi',
    '80:2A:A8': 'unifi', 'AC:8B:A9': 'unifi', 'B4:FB:E4': 'unifi',
    'D8:B3:70': 'unifi', 'E0:63:DA': 'unifi', 'F0:9F:C2': 'unifi',
    'F4:92:BF': 'unifi', 'FC:EC:DA': 'unifi',
    'A8:F9:4B': 'eltex', 'E0:D9:E3': 'eltex', 'E8:28:C1': 'eltex',
    '50:C7:BF': 'tplink', '54:AF:97': 'tplink', 'B0:95:75': 'tplink',
    'BC:24:11': 'proxmox', '52:54:00': 'kvm',
    'B8:27:EB': 'raspberrypi', 'DC:A6:32': 'raspberrypi', 'E4:5F:01': 'raspberrypi', '2C:CF:67': 'raspberrypi',
    '00:11:32': 'synology', '00:08:9B': 'qnap', '24:5E:BE': 'qnap',
    'C0:56:E3': 'hikvision', '4C:BD:8F': 'hikvision', 'BC:AD:28': 'hikvision', '54:C4:15': 'hikvision', '28:57:BE': 'hikvision', '44:19:B6': 'hikvision',
    '3C:EF:8C': 'dahua', 'E0:50:8B': 'dahua', 'A0:BD:1D': 'dahua',
    '00:40:8C': 'axis', 'AC:CC:8E': 'axis', 'EC:71:DB': 'reolink',
}


def extract_phys_port(raw_if):
    """Extract real physical interface from RouterOS/LLDP strings like 'ether3,bridge' or 'bridge1/ether1'."""
    if not raw_if:
        return ''
    tokens = [t.strip() for t in re.split(r'[,/;\s]+', str(raw_if)) if t.strip()]
    for tok in tokens:
        low = tok.lower()
        if any(low == p or low.startswith(p) for p in VIRTUAL_IF_PREFIXES):
            continue
        return tok
    return ''


def _norm(s):
    return re.sub(r'[^a-z0-9+]+', '', (s or '').lower())


def vendor_from_mac(mac):
    m = (mac or '').strip().upper().replace('-', ':')
    return OUI_VENDORS.get(m[:8], '')


def match_device_model(board='', platform='', sys_descr='', mac='', caps='', remote_if='', open_ports=()):
    """Resolve discovered fingerprint into (kind, model_id, ports_list, port_names_dict, role, vendor)."""
    b_raw = f'{board} {platform} {sys_descr}'.strip()
    b_low = b_raw.lower()
    b_norm = _norm(board) or _norm(platform)
    oui_vendor = vendor_from_mac(mac)

    # 1. Exact / fuzzy match in MIKROTIK_MODELS
    for mid, prof in MIKROTIK_MODELS.items():
        if mid == 'CHR':
            continue
        mn = _norm(mid)
        if (b_norm and (mn == b_norm or mn in b_norm or b_norm in mn)) or mid.lower() in b_low:
            return ('router', mid, list(range(1, prof['ports'] + 1)), dict(prof['portNames']), 'router', 'mikrotik')

    # Common MikroTik board aliases
    mt_aliases = [
        (('rb960pgs', 'hexpoe'), 'RB960PGS'),
        (('rb750gr3', 'hex '), 'hEX-RB750Gr3'),
        (('e50ug', 'hexrefresh'), 'hEX-E50UG'),
        (('rblhg', 'lhg', 'sxt', 'disc'), 'RBLHGGR'),
        (('rb5009',), 'RB5009UG+S+'),
        (('rb4011',), 'RB4011iGS+RM'),
        (('rb3011', 'rb2011'), 'RB3011UiAS'),
        (('l009',), 'L009UiGS-RM'),
        (('hapax2',), 'hAP-ax2'),
        (('hapax3',), 'hAP-ax3'),
        (('capax',), 'cAP-ax'),
        (('capac', 'rbcap'), 'cAP-ac'),
        (('wapax', 'rbwap'), 'wAP-ax'),
        (('crs32624g',), 'CRS326-24G-2S+RM'),
        (('crs32624s',), 'CRS326-24S+2Q+'),
        (('crs328',), 'CRS328-24P-4S+RM'),
        (('crs305',), 'CRS305-1G-4S+IN'),
        (('crs309',), 'CRS309-1G-8S+'),
        (('crs317',), 'CRS317-1G-16S+RM'),
    ]
    all_norm = _norm(b_raw)
    for keys, target_mid in mt_aliases:
        if any(k in all_norm for k in keys) and target_mid in MIKROTIK_MODELS:
            prof = MIKROTIK_MODELS[target_mid]
            return ('router', target_mid, list(range(1, prof['ports'] + 1)), dict(prof['portNames']), 'router', 'mikrotik')

    # 2. Ubiquiti UniFi / Eltex / TP-Link / Proxmox in DESIGN_MODELS
    design_aliases = [
        (('u6pro', 'u6lr', 'u6lite', 'u6mesh', 'u6+'), 'unifi-u6-pro'),
        (('u7pro', 'u7'), 'unifi-u7-pro'),
        (('uapacpro',), 'unifi-uap-ac-pro'),
        (('uapac', 'uapnano', 'uaphd', 'uap'), 'unifi-uap-ac-lr'),
        (('udmse',), 'unifi-udm-se'),
        (('udmpro', 'udm'), 'unifi-udm-pro'),
        (('uswpro48',), 'unifi-usw-pro-48-poe'),
        (('uswpro24', 'usw24'), 'unifi-usw-pro-24-poe'),
        (('uswlite16', 'usw16'), 'unifi-usw-lite-16-poe'),
        (('uswproagg',), 'unifi-usw-pro-aggregation'),
        (('uswagg',), 'unifi-usw-aggregation'),
        (('mes5324',), 'eltex-mes5324'),
        (('mes3324',), 'eltex-mes3324f'),
        (('mes2448',), 'eltex-mes2448p'),
        (('mes2424',), 'eltex-mes2424p'),
        (('mes2324p',), 'eltex-mes2324p'),
        (('mes2324',), 'eltex-mes2324'),
        (('wep3ax', 'wep'), 'eltex-wep-3ax'),
        (('esr1000',), 'eltex-esr1000'),
        (('esr200',), 'eltex-esr200'),
        (('esr100', 'esr'), 'eltex-esr100'),
        (('eap670', 'eap6'), 'tplink-eap670'),
        (('sg3428xmp',), 'tplink-sg3428xmp'),
        (('sg3428',), 'tplink-sg3428x'),
        (('sx3008',), 'tplink-sx3008f'),
        (('er8411',), 'tplink-er8411'),
        (('er605',), 'tplink-er605'),
    ]
    for keys, dmid in design_aliases:
        if any(k in all_norm for k in keys) and dmid in DESIGN_MODELS:
            prof = DESIGN_MODELS[dmid]
            hw = prof.get('hardware') or {}
            return ('device', dmid, list(range(1, prof['ports'] + 1)), dict(prof['portNames']), hw.get('role', 'switch'), prof.get('vendor', 'infra'))

    if 8006 in open_ports or 'proxmox' in b_low or 'pve' in b_low:
        prof = DESIGN_MODELS['infra-server-1u']
        return ('device', 'infra-server-1u', list(range(1, prof['ports'] + 1)), dict(prof['portNames']), 'server', 'proxmox')

    if any(p in open_ports for p in (554, 8000, 37777)) or oui_vendor in ('hikvision', 'dahua', 'axis', 'reolink') or any(k in b_low for k in ('hikvision', 'dahua', 'onvif', 'ipcam', 'camera', 'reolink', 'axis', 'nvr')):
        prof = DESIGN_MODELS['infra-ipcam-poe']
        return ('device', 'infra-ipcam-poe', list(range(1, prof['ports'] + 1)), dict(prof['portNames']), 'camera', oui_vendor or 'onvif')

    if 5000 in open_ports or oui_vendor in ('synology', 'qnap') or any(k in b_low for k in ('synology', 'qnap', 'truenas', 'nas')):
        prof = DESIGN_MODELS['infra-nas-2u']
        return ('device', 'infra-nas-2u', list(range(1, prof['ports'] + 1)), dict(prof['portNames']), 'storage', oui_vendor or 'nas')

    if 3493 in open_ports or any(k in b_low for k in ('apc', 'eaton', 'cyberpower', 'ups', 'nut ')):
        prof = DESIGN_MODELS['infra-ups-3000']
        return ('device', 'infra-ups-3000', list(range(1, prof['ports'] + 1)), dict(prof['portNames']), 'ups', oui_vendor or 'ups')

    # 3. Role-based smart fallback (never 8 fake ports for single-port APs/CPEs!)
    rif = extract_phys_port(remote_if) or 'eth0'
    caps_low = (caps or '').lower()
    if 'wlan-ap' in caps_low or oui_vendor == 'unifi':
        dmid = 'unifi-uap-ac-lr'
        prof = DESIGN_MODELS[dmid]
        pnames = {'1': rif} if rif else dict(prof['portNames'])
        return ('device', dmid, [1], pnames, 'ap', oui_vendor or 'unifi')
    if oui_vendor == 'mikrotik' or 'mikrotik' in b_low or 8728 in open_ports or 8291 in open_ports:
        pnames = {'1': rif or 'ether1'}
        return ('router', 'RBLHGGR' if rif == 'ether1' and 'router' in caps_low and not board else 'hEX-RB750Gr3',
                [1, 2, 3, 4, 5], {str(i): f'ether{i}' for i in range(1, 6)}, 'router', 'mikrotik')
    if oui_vendor in ('proxmox', 'kvm', 'raspberrypi') or 22 in open_ports or 445 in open_ports or 8123 in open_ports or 8080 in open_ports:
        return ('device', 'infra-server-1u', [1, 2], {'1': rif or 'eth0', '2': 'eth1'}, 'server', oui_vendor or 'linux')
    return ('device', None, [1, 2], {'1': rif or 'eth0', '2': 'eth1'}, 'host', oui_vendor or 'infra')


def sync_node_ports_from_live_ifaces(node, live_ports_dict):
    """Ensure node ports & portNames reflect actual physical interfaces reported by live telemetry."""
    if not live_ports_dict:
        return False
    phys = []
    for nm, info in live_ports_dict.items():
        if_type = (info.get('type') or '').lower()
        low = nm.lower()
        if if_type in ('vlan', 'bridge', 'wg', 'wireguard', 'loopback', 'lte', 'ovpn-out', 'ovpn-in', 'vrrp', 'eoip', 'bonding'):
            continue
        if any(low == p or low.startswith(p) for p in VIRTUAL_IF_PREFIXES):
            continue
        if if_type in ('', 'ether', 'sfp', 'qsfp') or low.startswith(('ether', 'sfp', 'qsfp', 'combo', 'eth', 'eno', 'ens', 'enp', 'gi', 'te')):
            phys.append(info.get('defaultName') or nm)
    if not phys:
        return False
    # Deduplicate preserving order
    seen = set()
    ordered = [x for x in phys if not (x in seen or seen.add(x))]
    cur_names = [node.get('portNames', {}).get(str(p), f'ether{p}') for p in node.get('ports', [])]
    if cur_names == ordered:
        return False
    node['ports'] = list(range(1, len(ordered) + 1))
    node['portNames'] = {str(i): name for i, name in enumerate(ordered, start=1)}
    return True


def find_matching_node(graph, live_map, address='', mac='', identity=''):
    """Find an existing node in graph by interface MAC, host IP, or identity (prevents multi-VLAN duplicates)."""
    mac_u = (mac or '').strip().upper()
    addr_s = (address or '').strip()
    ident_low = (identity or '').strip().lower()
    for n in graph.get('nodes', []):
        if n.get('autoHubKey'):
            continue
        acc_host = ((n.get('realAccess') or {}).get('host') or '').strip()
        if addr_s and acc_host and addr_s == acc_host:
            return n
        if mac_u:
            if (n.get('mac') or '').upper() == mac_u:
                return n
            mon = live_map.get(n['id']) or {}
            for pinfo in (mon.get('ports') or {}).values():
                if (pinfo.get('mac') or '').upper() == mac_u:
                    return n
        if ident_low and (n.get('name', '').strip().lower() == ident_low or (n.get('sysIdentity') or '').lower() == ident_low):
            return n
    return None


def _ensure_named_port(node, port_hint):
    """Find exact port number matching port_hint on node; add port if custom device lacks it. NEVER return a wrong port."""
    pnames = node.setdefault('portNames', {})
    ports = node.setdefault('ports', [1])
    clean = extract_phys_port(port_hint)
    if not clean:
        # No hint given (e.g. generic servereth0): pick eth0/eno1 or port 1
        for p in ports:
            pn = pnames.get(str(p), f'ether{p}').lower()
            if pn in ('eth0', 'eno1', 'ether1'):
                return p
        return ports[0]
    clean_low = clean.lower()
    for p in ports:
        pn = pnames.get(str(p), f'ether{p}')
        if pn.lower() == clean_low:
            return p
    # Fuzzy match e.g. eth0 -> eth0-2.5G or eno1
    for p in ports:
        pn = pnames.get(str(p), f'ether{p}').lower()
        if pn.startswith(clean_low) or clean_low.startswith(pn):
            return p
    # Add exact physical port to node rather than plugging into a wrong port!
    new_p = max(ports) + 1 if ports else 1
    ports.append(new_p)
    pnames[str(new_p)] = clean
    return new_p


def _next_slot(graph):
    slot = int(graph.get('next_id', 1))
    used = {n['id'] for n in graph.get('nodes', [])}
    while slot in used:
        slot += 1
    graph['next_id'] = slot + 1
    return slot


def connect_exact_ports(graph, src_node, dst_node, local_if, remote_if):
    """Wire src_node[local_if] <-> dst_node[remote_if] accurately, inserting an L2 segment switch if >1 neighbor shares a port."""
    if src_node['id'] == dst_node['id']:
        return
    pa = _ensure_named_port(src_node, local_if)
    pb = _ensure_named_port(dst_node, remote_if)
    links = graph.setdefault('links', [])

    # Remove any old direct wrong-port link between src_node and dst_node
    existing_between = [
        l for l in links
        if {l['a'][0], l['b'][0]} == {src_node['id'], dst_node['id']}
    ]
    for l in existing_between:
        if (l['a'] == [src_node['id'], pa] and l['b'] == [dst_node['id'], pb]) or (
            l['b'] == [src_node['id'], pa] and l['a'] == [dst_node['id'], pb]
        ):
            return  # Already wired to exact right ports!
        links.remove(l)

    # Check if dst_node is already attached to an L2 auto-hub on src_node:pa
    hub_key = f"{src_node['id']}:{pa}"
    hub = next((n for n in graph['nodes'] if n.get('autoHubKey') == hub_key), None)
    if hub:
        if any({l['a'][0], l['b'][0]} == {hub['id'], dst_node['id']} for l in links):
            return
        # Free dst_node:pb if occupied by stale link
        links[:] = [l for l in links if dst_node['id'] not in (l['a'][0], l['b'][0]) or (l['a'] != [dst_node['id'], pb] and l['b'] != [dst_node['id'], pb])]
        used_hub_ports = {l['a'][1] for l in links if l['a'][0] == hub['id']} | {l['b'][1] for l in links if l['b'][0] == hub['id']}
        hp = next((p for p in hub['ports'] if p not in used_hub_ports), None)
        if hp is None:
            hp = max(hub['ports']) + 1
            hub['ports'].append(hp)
        links.append({'id': secrets.token_hex(6), 'a': [hub['id'], hp], 'b': [dst_node['id'], pb]})
        return

    conflict_src = next((l for l in links if l['a'] == [src_node['id'], pa] or l['b'] == [src_node['id'], pa]), None)
    conflict_dst = next((l for l in links if l['a'] == [dst_node['id'], pb] or l['b'] == [dst_node['id'], pb]), None)

    if not conflict_src and not conflict_dst:
        links.append({'id': secrets.token_hex(6), 'a': [src_node['id'], pa], 'b': [dst_node['id'], pb]})
        return

    if conflict_src:
        other_ep = conflict_src['b'] if conflict_src['a'] == [src_node['id'], pa] else conflict_src['a']
        other_node = next((n for n in graph['nodes'] if n['id'] == other_ep[0]), None)
        if other_node and other_node.get('autoHubKey'):
            # Reuse that hub
            other_node['autoHubKey'] = hub_key
            used_hp = {l['a'][1] for l in links if l['a'][0] == other_node['id']} | {l['b'][1] for l in links if l['b'][0] == other_node['id']}
            hp = next((p for p in other_node['ports'] if p not in used_hp), max(other_node['ports']) + 1)
            if hp not in other_node['ports']:
                other_node['ports'].append(hp)
            if conflict_dst:
                links.remove(conflict_dst)
            links.append({'id': secrets.token_hex(6), 'a': [other_node['id'], hp], 'b': [dst_node['id'], pb]})
            return
        # Create an explicit L2 segment switch for this shared physical port (e.g. L2-ether3)
        links.remove(conflict_src)
        if conflict_dst and conflict_dst in links:
            links.remove(conflict_dst)
        pname = (src_node.get('portNames') or {}).get(str(pa), f'ether{pa}')
        h_slot = _next_slot(graph)
        hub_node = {
            'id': h_slot,
            'name': f'L2-{pname}',
            'kind': 'switch',
            'ports': [1, 2, 3, 4, 5],
            'comment': f'L2-сегмент порта {src_node["name"]}:{pname}',
            'autoHubKey': hub_key,
            'x': min(16000, int(src_node.get('x', 200)) + 230),
            'y': min(16000, int(src_node.get('y', 200)) + (pa - 1) * 55),
        }
        graph['nodes'].append(hub_node)
        links.append({'id': secrets.token_hex(6), 'a': [src_node['id'], pa], 'b': [h_slot, 1]})
        links.append({'id': secrets.token_hex(6), 'a': [h_slot, 2], 'b': other_ep})
        links.append({'id': secrets.token_hex(6), 'a': [h_slot, 3], 'b': [dst_node['id'], pb]})
        return

    # Only conflict_dst (e.g., dst_node single-port was wired elsewhere erroneously): replace with exact link
    if conflict_dst:
        links.remove(conflict_dst)
        links.append({'id': secrets.token_hex(6), 'a': [src_node['id'], pa], 'b': [dst_node['id'], pb]})


def _probe_tcp_ports(ip, ports=(8728, 8729, 8291, 8006, 554, 8000, 37777, 5000, 3493, 8123, 445, 22, 443, 80, 8080), timeout=0.38):
    open_p = []
    for p in ports:
        try:
            with socket.create_connection((ip, p), timeout=timeout):
                open_p.append(p)
        except OSError:
            pass
    return open_p


def _grab_web_hint(ip, open_ports):
    """Fetch HTTP/HTTPS <title> and Server header quickly to classify Proxmox, NAS, Home Assistant, Hikvision, Dahua, etc."""
    for p, scheme in ((8006, 'https'), (8123, 'http'), (5000, 'http'), (8080, 'http'), (443, 'https'), (80, 'http')):
        if p not in open_ports:
            continue
        try:
            ctx = ssl._create_unverified_context() if scheme == 'https' else None
            req = urllib.request.Request(f'{scheme}://{ip}:{p}/', headers={'User-Agent': 'NetForge-Scanner/1.0'})
            with urllib.request.urlopen(req, timeout=0.6, context=ctx) as resp:
                srv = resp.headers.get('Server', '')
                body = resp.read(4096).decode('utf-8', errors='replace')
                m = re.search(r'<title[^>]*>(.*?)</title>', body, re.I | re.S)
                title = re.sub(r'\s+', ' ', m.group(1)).strip()[:80] if m else ''
                hint = ' '.join(x for x in (title, srv) if x).strip()
                if hint:
                    return hint
        except Exception:
            pass
    return ''


def scan_real_network(real_mgr, options=None):
    """Discover real devices and exact L2/L3 port connections via Seed LLDP/ARP/Bridge-FDB + optional CIDR scan."""
    opts = options or {}
    infra_only = bool(opts.get('infraOnly', True))
    cidrs_raw = str(opts.get('cidrs') or '').strip()
    extra_user = str(opts.get('username') or '').strip()
    extra_pass = opts.get('password') or ''
    extra_comm = str(opts.get('snmpCommunity') or 'public').strip()

    with real_mgr.lock:
        graph_copy = real_mgr.get_graph()
        live_copy = dict(real_mgr.live)

    # Collect credential profiles from existing nodes + user dialog
    cred_ring = []
    if extra_user:
        cred_ring.append({'username': extra_user, 'password': extra_pass})
    for n in graph_copy.get('nodes', []):
        acc = n.get('realAccess') or {}
        if acc.get('username') and acc.get('password'):
            pair = {'username': acc['username'], 'password': acc['password']}
            if pair not in cred_ring:
                cred_ring.append(pair)

    by_key = {}  # dedup key (mac or ip or name) -> candidate dict
    detected_cidrs = set()

    def _upsert_cand(ip='', mac='', identity='', board='', platform='', sys_descr='', caps='',
                     src_slot=None, src_name='', local_if='', remote_if='', via='lldp', open_ports=()):
        mac_u = (mac or '').strip().upper()
        ip_s = (ip or '').strip()
        ident_s = (identity or '').strip()
        existing = find_matching_node(graph_copy, live_copy, address=ip_s, mac=mac_u, identity=ident_s)
        cand = None
        if existing:
            cand = by_key.get(f'node:{existing["id"]}')
        if not cand:
            for c in by_key.values():
                if (mac_u and c['mac'] == mac_u) or (ip_s and c['ip'] == ip_s) or (ident_s and c['identity'].lower() == ident_s.lower()):
                    cand = c
                    break
        key = cand['key'] if cand else (
            f'node:{existing["id"]}' if existing else (f'mac:{mac_u}' if mac_u else (f'ip:{ip_s}' if ip_s else f'id:{ident_s}'))
        )
        if not key or key in ('mac:', 'ip:', 'id:'):
            return None
        if not cand:
            cand = {
                'key': key,
                'existingId': existing['id'] if existing else None,
                'name': (existing['name'] if existing else ident_s) or ip_s or mac_u,
                'identity': ident_s,
                'ip': ip_s,
                'mac': mac_u,
                'board': board,
                'platform': platform,
                'sysDescr': sys_descr,
                'caps': caps,
                'via': via,
                'openPorts': list(open_ports),
                'uplinks': [],
            }
            by_key[key] = cand
        else:
            if ip_s and not cand['ip']:
                cand['ip'] = ip_s
            if mac_u and not cand['mac']:
                cand['mac'] = mac_u
            if ident_s and (not cand['identity']):
                cand['identity'] = ident_s
                if not cand['existingId']:
                    cand['name'] = ident_s
            if board and not cand['board']:
                cand['board'] = board
            if platform and not cand['platform']:
                cand['platform'] = platform
            if sys_descr and not cand['sysDescr']:
                cand['sysDescr'] = sys_descr
            if caps and not cand['caps']:
                cand['caps'] = caps
            for p in open_ports:
                if p not in cand['openPorts']:
                    cand['openPorts'].append(p)
        p_loc = extract_phys_port(local_if)
        p_rem = extract_phys_port(remote_if)
        if src_slot and p_loc and cand.get('existingId') != src_slot:
            ul = {'srcSlot': src_slot, 'srcName': src_name, 'localIf': p_loc, 'remoteIf': p_rem}
            if not any(u['srcSlot'] == src_slot and u['localIf'] == p_loc for u in cand['uplinks']):
                cand['uplinks'].append(ul)
        return cand

    # Step 1: Crawl all online MikroTik seed nodes (multi-port core switches/routers first!)
    seed_nodes = sorted(graph_copy.get('nodes', []), key=lambda nd: len(nd.get('ports', [])), reverse=True)
    node_port_counts = {nd['id']: len(nd.get('ports', [])) for nd in seed_nodes}
    for n in seed_nodes:
        acc = n.get('realAccess') or {}
        if not acc.get('host') or acc.get('protocol') not in ('mikrotik-api', 'mikrotik-rest'):
            continue
        try:
            if acc['protocol'] == 'mikrotik-api':
                nbs, arps, addrs, res_ident = real_mgr._ros_api_exec(acc, [
                    ['/ip/neighbor/print'],
                    ['/ip/arp/print'],
                    ['/ip/address/print'],
                    ['/system/identity/print'],
                ])
            else:
                nbs = real_mgr._mikrotik_rest(acc, 'ip/neighbor')
                arps = real_mgr._mikrotik_rest(acc, 'ip/arp')
                addrs = real_mgr._mikrotik_rest(acc, 'ip/address')
                res_ident = [real_mgr._mikrotik_rest(acc, 'system/identity')]
        except Exception:
            continue

        hosts = []
        try:
            if acc['protocol'] == 'mikrotik-api':
                (hosts,) = real_mgr._ros_api_exec(acc, [['/interface/bridge/host/print', '=.proplist=mac-address,on-interface,interface,local']])
            else:
                hosts = real_mgr._mikrotik_rest(acc, 'interface/bridge/host?.proplist=mac-address,on-interface,interface,local')
        except Exception:
            hosts = []

        dhcp_names = {}
        try:
            if acc['protocol'] == 'mikrotik-api':
                (leases,) = real_mgr._ros_api_exec(acc, [['/ip/dhcp-server/lease/print', '=.proplist=address,mac-address,host-name,comment']])
            else:
                leases = real_mgr._mikrotik_rest(acc, 'ip/dhcp-server/lease?.proplist=address,mac-address,host-name,comment')
            for ls in (leases if isinstance(leases, list) else []):
                nm_l = str(ls.get('comment') or ls.get('host-name') or '').strip()
                if not nm_l:
                    continue
                if ls.get('mac-address'):
                    dhcp_names[ls['mac-address'].upper()] = nm_l
                if ls.get('address'):
                    dhcp_names[ls['address'].strip()] = nm_l
        except Exception:
            pass

        if res_ident and isinstance(res_ident, list) and res_ident[0].get('name'):
            n['sysIdentity'] = res_ident[0]['name']

        for a_row in (addrs if isinstance(addrs, list) else []):
            cidr_str = a_row.get('address', '')
            try:
                iface_ip = ipaddress.ip_interface(cidr_str)
                if iface_ip.ip.is_private and iface_ip.network.prefixlen >= 22:
                    detected_cidrs.add(str(iface_ip.network))
            except ValueError:
                pass

        # Map MAC -> physical bridge port (ignoring local=true)
        mac_to_port = {}
        port_mac_counts = {}
        for h_row in (hosts if isinstance(hosts, list) else []):
            if str(h_row.get('local', '')).lower() == 'true':
                continue
            m_addr = (h_row.get('mac-address') or '').upper()
            on_if = extract_phys_port(h_row.get('on-interface') or h_row.get('interface') or '')
            if m_addr and on_if:
                mac_to_port[m_addr] = on_if
                port_mac_counts[on_if] = port_mac_counts.get(on_if, 0) + 1

        # Process LLDP / MNDP / CDP neighbors (100% authoritative L2 neighbors)
        for nb in (nbs if isinstance(nbs, list) else []):
            loc_if = extract_phys_port(nb.get('interface') or '')
            if not loc_if and nb.get('mac-address'):
                loc_if = mac_to_port.get(nb['mac-address'].upper(), '')
            _upsert_cand(
                ip=nb.get('address4') or nb.get('address') or '',
                mac=nb.get('mac-address') or '',
                identity=nb.get('identity') or '',
                board=nb.get('board') or '',
                platform=nb.get('platform') or '',
                sys_descr=nb.get('system-description') or '',
                caps=nb.get('system-caps-enabled') or nb.get('system-caps') or '',
                src_slot=n['id'],
                src_name=n['name'],
                local_if=loc_if,
                remote_if=nb.get('interface-name') or '',
                via=nb.get('discovered-by') or 'lldp',
            )

        # Process ARP + Bridge Host FDB (catches Proxmox / Linux servers / unmanaged infra without LLDP!)
        for arp in (arps if isinstance(arps, list) else []):
            ip_a = arp.get('address') or ''
            mac_a = (arp.get('mac-address') or '').upper()
            if not ip_a or not mac_a:
                continue
            phys_p = mac_to_port.get(mac_a) or extract_phys_port(arp.get('interface') or '')
            _upsert_cand(
                ip=ip_a,
                mac=mac_a,
                identity=arp.get('comment') or dhcp_names.get(mac_a) or dhcp_names.get(ip_a) or '',
                src_slot=n['id'],
                src_name=n['name'],
                local_if=phys_p,
                remote_if='',
                via='arp+fdb',
            )

    # Step 2: Optional active CIDR subnet scan
    ips_to_probe = set()
    for part in re.split(r'[,\s]+', cidrs_raw):
        if not part:
            continue
        try:
            net = ipaddress.ip_network(part, strict=False)
            if net.num_addresses <= 512:
                for host_ip in net.hosts():
                    ips_to_probe.add(str(host_ip))
        except ValueError:
            pass

    # Also probe all candidate IPs gathered from LLDP/ARP to fingerprint open management ports!
    for c in by_key.values():
        if c['ip'] and ':' not in c['ip']:
            ips_to_probe.add(c['ip'])

    existing_hosts = {((n.get('realAccess') or {}).get('host') or '').strip() for n in graph_copy.get('nodes', [])}
    probe_list = [ip for ip in ips_to_probe if ip and ip not in existing_hosts][:320]
    open_map = {}
    if probe_list:
        with ThreadPoolExecutor(max_workers=min(48, len(probe_list))) as pool:
            futs = {pool.submit(_probe_tcp_ports, ip): ip for ip in probe_list}
            for fut in as_completed(futs):
                ip = futs[fut]
                try:
                    op = fut.result()
                except Exception:
                    op = []
                if op:
                    open_map[ip] = op

    for ip, op in open_map.items():
        _upsert_cand(ip=ip, open_ports=op, via='scan')

    # Step 2a: Fast HTTP/HTTPS <title> & Server grab for hosts with web ports (Proxmox, Hikvision, Dahua, Synology, Home Assistant)
    web_hosts = [(ip, op) for ip, op in open_map.items() if any(p in op for p in (8006, 8123, 5000, 8080, 443, 80))][:64]
    if web_hosts:
        with ThreadPoolExecutor(max_workers=min(24, len(web_hosts))) as pool:
            futs = {pool.submit(_grab_web_hint, ip, op): ip for ip, op in web_hosts}
            for fut in as_completed(futs):
                ip = futs[fut]
                try:
                    hint = fut.result()
                except Exception:
                    hint = ''
                if hint:
                    _upsert_cand(ip=ip, sys_descr=hint, via='scan')

    # Step 2b: Fast parallel SNMP v2c probe (UDP 161) on all candidate IPs
    from real_network import snmp_v2_get
    snmp_comms = list(dict.fromkeys([c for c in (extra_comm, 'public') if c]))
    snmp_probe_ips = [ip for ip in ips_to_probe if ip][:256]
    snmp_map = {}

    def _probe_snmp_one(target_ip):
        for cm in snmp_comms:
            try:
                res = snmp_v2_get(target_ip, 161, cm, ['1.3.6.1.2.1.1.1.0', '1.3.6.1.2.1.1.2.0', '1.3.6.1.2.1.1.5.0'], timeout=0.65)
                if res:
                    return (cm, res)
            except Exception:
                pass
        return None

    if snmp_probe_ips:
        with ThreadPoolExecutor(max_workers=min(48, len(snmp_probe_ips))) as pool:
            futs = {pool.submit(_probe_snmp_one, ip): ip for ip in snmp_probe_ips}
            for fut in as_completed(futs):
                ip = futs[fut]
                try:
                    hit = fut.result()
                except Exception:
                    hit = None
                if hit:
                    snmp_map[ip] = hit
                    cm_hit, sdata = hit
                    soid = str(sdata.get('1.3.6.1.2.1.1.2.0') or '')
                    plat = 'Ubiquiti UniFi' if soid.startswith('1.3.6.1.4.1.41112') else (
                        'MikroTik' if soid.startswith('1.3.6.1.4.1.14988') else (
                            'Eltex' if soid.startswith('1.3.6.1.4.1.35265') else (
                                'TP-Link' if soid.startswith('1.3.6.1.4.1.11863') else '')))
                    _upsert_cand(
                        ip=ip,
                        identity=str(sdata.get('1.3.6.1.2.1.1.5.0') or ''),
                        platform=plat,
                        sys_descr=str(sdata.get('1.3.6.1.2.1.1.1.0') or ''),
                        via='snmp',
                    )

    # Step 3: Fingerprint each candidate, test credentials if MikroTik API/SNMP open, and filter client noise
    results = []
    for cand in by_key.values():
        ip = cand['ip']
        op = cand['openPorts']
        if ip in open_map:
            for p in open_map[ip]:
                if p not in op:
                    op.append(p)
        kind, model_id, ports, port_names, role, vendor = match_device_model(
            board=cand['board'], platform=cand['platform'], sys_descr=cand['sysDescr'],
            mac=cand['mac'], caps=cand['caps'],
            remote_if=cand['uplinks'][0]['remoteIf'] if cand['uplinks'] else '',
            open_ports=op,
        )
        matched_proto = 'tcp-ping'
        matched_port = op[0] if op else 80
        matched_user = extra_user or 'admin'
        matched_pass = ''
        matched_comm = extra_comm
        live_verified = False

        if ip in snmp_map:
            matched_comm, sdata = snmp_map[ip]
            matched_proto = 'snmp-v2c'
            matched_port = 161
            live_verified = True
            if sdata.get('1.3.6.1.2.1.1.1.0') and not cand['sysDescr']:
                cand['sysDescr'] = str(sdata['1.3.6.1.2.1.1.1.0'])
                kind, model_id, ports, port_names, role, vendor = match_device_model(
                    board=cand['board'], platform=cand['platform'], sys_descr=cand['sysDescr'],
                    mac=cand['mac'], caps=cand['caps'],
                    remote_if=cand['uplinks'][0]['remoteIf'] if cand['uplinks'] else '',
                    open_ports=op,
                )

        # Try MikroTik Binary API credential ring if 8728/8729 open
        if ip and (8728 in op or 8729 in op) and cred_ring:
            api_port = 8728 if 8728 in op else 8729
            for cred in cred_ring:
                try:
                    test_acc = {'host': ip, 'port': api_port, 'useHttps': api_port == 8729,
                                'username': cred['username'], 'password': cred['password']}
                    sys_r, if_r, id_r = real_mgr._ros_api_exec(test_acc, [
                        ['/system/resource/print'], ['/interface/print'], ['/system/identity/print']
                    ])
                    matched_proto = 'mikrotik-api'
                    matched_port = api_port
                    matched_user = cred['username']
                    matched_pass = cred['password']
                    live_verified = True
                    if sys_r and sys_r[0].get('board-name'):
                        cand['board'] = sys_r[0]['board-name']
                        kind, model_id, ports, port_names, role, vendor = match_device_model(
                            board=cand['board'], platform='MikroTik', mac=cand['mac'], open_ports=op
                        )
                    if id_r and id_r[0].get('name') and not cand['existingId']:
                        cand['name'] = id_r[0]['name']
                    # Extract exact physical ports from live RouterOS!
                    tmp_node = {'ports': ports, 'portNames': port_names}
                    live_p = {
                        (r.get('name') or r.get('default-name')): {
                            'type': r.get('type', ''), 'defaultName': r.get('default-name', '')
                        }
                        for r in if_r if (r.get('name') or r.get('default-name'))
                    }
                    if sync_node_ports_from_live_ifaces(tmp_node, live_p):
                        ports = tmp_node['ports']
                        port_names = tmp_node['portNames']
                    break
                except Exception:
                    pass

        is_infra = (
            cand['via'] != 'arp+fdb' and cand['via'] != 'scan'
        ) or role in ('router', 'switch', 'ap', 'server', 'camera', 'storage', 'ups') and (
            bool(op) or vendor in ('mikrotik', 'unifi', 'eltex', 'tplink', 'proxmox', 'hikvision', 'dahua', 'axis', 'reolink', 'synology', 'qnap', 'raspberrypi', 'onvif')
        )
        # Filter out pure client devices (phones/PCs with no mgmt ports and no LLDP)
        if infra_only:
            has_mgmt = any(p in op for p in (8728, 8729, 8291, 8006, 554, 8000, 37777, 5000, 3493, 8123, 8080, 445, 22, 443)) or (ip in snmp_map)
            has_lldp = cand['via'] not in ('arp+fdb', 'scan')
            if not has_lldp and not has_mgmt and not cand['existingId']:
                continue
            if not is_infra and not has_mgmt and not cand['existingId']:
                continue

        # Drop transitive MNDP/CDP echo from 1-port leaf devices when a multi-port switch/router uplink exists
        if len(cand['uplinks']) > 1 and any(node_port_counts.get(u['srcSlot'], 0) > 1 for u in cand['uplinks']):
            cand['uplinks'] = [u for u in cand['uplinks'] if node_port_counts.get(u['srcSlot'], 0) > 1]

        # Skip seed nodes that have no new uplink to add
        if cand['existingId'] and not cand['uplinks']:
            continue

        results.append({
            'key': cand['key'],
            'existingId': cand['existingId'],
            'name': cand['name'][:32],
            'ip': ip,
            'mac': cand['mac'],
            'vendor': vendor,
            'role': role,
            'kind': kind,
            'model': model_id or '',
            'portsCount': len(ports),
            'portNames': port_names,
            'board': cand['board'] or cand['platform'] or cand['sysDescr'][:55],
            'via': cand['via'],
            'openPorts': op,
            'protocol': matched_proto,
            'port': matched_port,
            'username': matched_user,
            'hasMatchedPassword': bool(matched_pass),
            '_matchedPassword': matched_pass,
            'snmpCommunity': matched_comm,
            'liveVerified': live_verified,
            'uplinks': cand['uplinks'],
        })

    # Sort: LLDP/new infra first, then servers, then existing
    results.sort(key=lambda x: (bool(x['existingId']), 0 if x['uplinks'] else 1, x['name'].lower()))
    # Strip internal _matchedPassword from public response, cache in manager for import
    real_mgr._last_scan_secrets = {r['key']: r.pop('_matchedPassword', '') for r in results}
    return {
        'candidates': results,
        'detectedCidrs': sorted(detected_cidrs),
    }


def apply_discovered_topology(real_mgr, selected_items):
    """Import or update selected discovered devices with exact models, physical ports, and L2/L3 port links."""
    secrets_cache = getattr(real_mgr, '_last_scan_secrets', {}) or {}
    created_or_updated = []
    with real_mgr.lock:
        graph = real_mgr.graph
        # First sync any existing online nodes' physical ports if they had generic 8-port placeholders
        for n in graph.get('nodes', []):
            mon = real_mgr.live.get(n['id'])
            if mon and mon.get('online') and mon.get('ports') and not n.get('model'):
                sync_node_ports_from_live_ifaces(n, mon['ports'])

        key_to_node = {}
        for idx, item in enumerate(selected_items or []):
            ex_id = item.get('existingId')
            node = next((n for n in graph['nodes'] if n['id'] == ex_id), None) if ex_id else None
            if not node:
                node = find_matching_node(graph, real_mgr.live, address=item.get('ip', ''), mac=item.get('mac', ''), identity=item.get('name', ''))

            model_id = item.get('model') or None
            prof = MIKROTIK_MODELS.get(model_id) or DESIGN_MODELS.get(model_id)
            kind = 'router' if model_id in MIKROTIK_MODELS else ('device' if model_id in DESIGN_MODELS else (item.get('kind') or 'device'))
            if prof:
                ports = list(range(1, prof['ports'] + 1))
                pnames = dict(prof['portNames'])
            elif item.get('portNames'):
                pnames = {str(k): str(v) for k, v in item['portNames'].items()}
                ports = sorted(int(k) for k in pnames if str(k).isdigit()) or [1]
            else:
                ports = [1]
                pnames = {'1': 'eth0'}

            if not node:
                slot = _next_slot(graph)
                # Place neatly relative to uplink parent
                ul0 = (item.get('uplinks') or [None])[0]
                parent = next((n for n in graph['nodes'] if n['id'] == ul0['srcSlot']), None) if ul0 else None
                px = int(parent.get('x', 160)) + 340 if parent else 480
                py = int(parent.get('y', 140)) + (idx * 125) if parent else 120 + idx * 125
                node = {
                    'id': slot,
                    'name': str(item.get('name') or item.get('ip') or f'DEV-{slot}')[:32],
                    'kind': kind,
                    'ports': ports,
                    'portNames': pnames,
                    'x': min(16000, max(40, px)),
                    'y': min(16000, max(40, py)),
                }
                if model_id:
                    node['model'] = model_id
                if item.get('mac'):
                    node['mac'] = item['mac']
                ip = str(item.get('ip') or '').strip()
                if ip:
                    pw = item.get('password') or secrets_cache.get(item.get('key'), '')
                    # Inherit password from parent if same username and empty
                    if not pw and parent and (parent.get('realAccess') or {}).get('password'):
                        pw = parent['realAccess']['password']
                        if not item.get('username'):
                            item['username'] = parent['realAccess'].get('username', 'admin')
                    node['realAccess'] = {
                        'protocol': item.get('protocol') or 'tcp-ping',
                        'host': ip,
                        'port': int(item.get('port') or 80),
                        'useHttps': int(item.get('port') or 80) in (443, 8729),
                        'username': item.get('username') or 'admin',
                        'password': pw,
                        'snmpCommunity': item.get('snmpCommunity') or 'public',
                        'pollEnabled': True,
                    }
                graph['nodes'].append(node)
            else:
                # Upgrade placeholder node's model, ports, or tcp-ping -> verified SNMP/API protocol
                if model_id and (not node.get('model') or (node.get('model') == 'unifi-uap-ac-lr' and model_id != 'unifi-uap-ac-lr')):
                    node['model'] = model_id
                    node['kind'] = kind
                    node['ports'] = ports
                    node['portNames'] = pnames
                elif not node.get('model') and item.get('portNames'):
                    node['ports'] = ports
                    node['portNames'] = pnames
                if item.get('liveVerified') and item.get('protocol') in ('snmp-v2c', 'mikrotik-api'):
                    cur_acc = node.setdefault('realAccess', {'host': item.get('ip', ''), 'pollEnabled': True})
                    if cur_acc.get('protocol') in (None, 'tcp-ping') or not (real_mgr.live.get(node['id']) or {}).get('online'):
                        cur_acc['protocol'] = item['protocol']
                        cur_acc['port'] = int(item.get('port') or (161 if item['protocol'] == 'snmp-v2c' else 8728))
                        if item.get('snmpCommunity'):
                            cur_acc['snmpCommunity'] = item['snmpCommunity']
                if item.get('mac') and not node.get('mac'):
                    node['mac'] = item['mac']

            key_to_node[item.get('key')] = node
            created_or_updated.append((node, item.get('uplinks') or []))

        # Wire all exact port-to-port uplinks
        for node, uplinks in created_or_updated:
            for ul in uplinks:
                src_node = next((n for n in graph['nodes'] if n['id'] == ul.get('srcSlot')), None)
                if src_node and src_node['id'] != node['id']:
                    connect_exact_ports(graph, src_node, node, ul.get('localIf', ''), ul.get('remoteIf', ''))

        real_mgr._save_locked()
    return real_mgr.poll_now()
