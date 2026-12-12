#!/usr/bin/env python3
"""MikroTik Lab — Showcase builder (без BORDER, провайдеры VLAN-транками на CORE1/CORE2).

Схема:
  NAT1..NAT3 -> SW-WAN (CHR VLAN 2001/2002/2003)
      == trunk ==> CORE1 (CRS520, MASTER: VRRP/NAT/Firewall/DHCP/CAPsMAN)
      == trunk ==> CORE2 (CRS520, BACKUP: VRRP/NAT/Firewall/DHCP)
      == trunk ==> ACCESS (CRS354 54п, VLAN 10/20/911/99, RSTP)
      -> CAP-1 (cAP-ax), HAP-1 (hAP-ax3), PC-STAFF, PC-SRV, PC-WIFI

Usage:  python3 build_showcase.py http://LAB_HOST:8088 [--no-start]
"""
import json
import sys
import time
import urllib.error
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].startswith('http') else 'http://127.0.0.1:8088').rstrip('/')
START = '--no-start' not in sys.argv


def api(path, method='GET', body=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f'{method} {path} -> HTTP {exc.code}: {exc.read().decode(errors="replace")}') from None


def ros(lines):
    """Wrap every command so re-applying on each boot is idempotent and never aborts."""
    out = []
    for line in lines:
        line = line.strip()
        if line:
            out.append(f':do {{ {line} }} on-error={{}}')
    text = '\n'.join(out) + '\n'
    assert len(text.encode()) <= 65536, f'script too long: {len(text)}'
    return text


VLANS = {10: ('STAFF', '10.10.10'), 20: ('SERVERS', '10.20.20'), 911: ('WIFI', '10.91.1'), 99: ('MGMT', '10.99.0')}


def sw_wan_script():
    return ros([
        '/system/identity/set name=SW-WAN',
        '/interface/bridge/add name=br-wan vlan-filtering=no protocol-mode=rstp',
        '/interface/bridge/port/add bridge=br-wan interface=ether1 pvid=2001 comment=NAT1',
        '/interface/bridge/port/add bridge=br-wan interface=ether2 pvid=2002 comment=NAT2',
        '/interface/bridge/port/add bridge=br-wan interface=ether3 pvid=2003 comment=NAT3',
        '/interface/bridge/port/add bridge=br-wan interface=ether4 comment=to-CORE1',
        '/interface/bridge/port/add bridge=br-wan interface=ether5 comment=to-CORE2',
        '/interface/bridge/vlan/add bridge=br-wan vlan-ids=2001 tagged=ether4,ether5 untagged=ether1',
        '/interface/bridge/vlan/add bridge=br-wan vlan-ids=2002 tagged=ether4,ether5 untagged=ether2',
        '/interface/bridge/vlan/add bridge=br-wan vlan-ids=2003 tagged=ether4,ether5 untagged=ether3',
        '/interface/bridge/set br-wan vlan-filtering=yes',
    ])


def core_script(n):
    me = 2 if n == 1 else 3
    prio = 200 if n == 1 else 100
    pool = (100, 149) if n == 1 else (150, 199)
    ic = '10.0.12.1/30' if n == 1 else '10.0.12.2/30'
    lines = [
        f'/system/identity/set name=CORE{n}',
        '/interface/bridge/add name=lo0',
        f'/ip/address/add address=10.255.0.{1 + n}/32 interface=lo0',
        f'/ip/address/add address={ic} interface=qsfp28-2-1 comment=core-interlink',
        '/interface/list/add name=WAN',
        '/interface/list/add name=LAN',
    ]
    for idx, vid in enumerate((2001, 2002, 2003), start=1):
        wname = f'vlan{vid}-ISP{idx}'
        lines += [
            f'/interface/vlan/add name={wname} vlan-id={vid} interface=ether1',
            f'/interface/list/member/add list=WAN interface={wname}',
            f'/ip/dhcp-client/add interface={wname} default-route-distance={idx} use-peer-dns=yes disabled=no',
        ]
    for vid, (vname, net) in VLANS.items():
        lines += [
            f'/interface/vlan/add name=vlan{vid}-{vname} vlan-id={vid} interface=qsfp28-3-1',
            f'/interface/list/member/add list=LAN interface=vlan{vid}-{vname}',
            f'/ip/address/add address={net}.{me}/24 interface=vlan{vid}-{vname}',
            f'/interface/vrrp/add name=vrrp{vid} interface=vlan{vid}-{vname} vrid={vid % 255} priority={prio}',
            f'/ip/address/add address={net}.1/32 interface=vrrp{vid}',
            f'/ip/pool/add name=p{vid} ranges={net}.{pool[0]}-{net}.{pool[1]}',
            f'/ip/dhcp-server/add name=d{vid} interface=vlan{vid}-{vname} address-pool=p{vid} lease-time=1h',
            f'/ip/dhcp-server/network/add address={net}.0/24 gateway={net}.1 dns-server=1.1.1.1',
        ]
    lines += [
        '/ip/firewall/nat/add chain=srcnat out-interface-list=WAN action=masquerade comment=WAN-NAT',
        '/ip/firewall/filter/add chain=input connection-state=established,related,untracked action=accept',
        '/ip/firewall/filter/add chain=input connection-state=invalid action=drop',
        '/ip/firewall/filter/add chain=input protocol=icmp action=accept',
        '/ip/firewall/filter/add chain=input in-interface-list=WAN action=drop comment=Drop-WAN-Input',
        '/ip/firewall/filter/add chain=forward connection-state=established,related,untracked action=fasttrack-connection hw-offload=yes',
        '/ip/firewall/filter/add chain=forward connection-state=established,related,untracked action=accept',
        '/ip/firewall/filter/add chain=forward connection-state=invalid action=drop',
        '/ip/firewall/filter/add chain=forward connection-state=new connection-nat-state=!dstnat in-interface-list=WAN action=drop',
        f'/routing/ospf/instance/add name=v2 router-id=10.255.0.{1 + n}',
        '/routing/ospf/area/add name=backbone area-id=0.0.0.0 instance=v2',
        '/routing/ospf/interface-template/add area=backbone interfaces=qsfp28-2-1 type=ptp',
        '/routing/ospf/interface-template/add area=backbone networks=10.10.10.0/24,10.20.20.0/24,10.91.1.0/24,10.99.0.0/24,'
        f'10.255.0.{1 + n}/32 passive',
        '/ip/dns/set servers=1.1.1.1,8.8.8.8 allow-remote-requests=yes',
    ]
    return ros(lines)


def access_script():
    up = 'sfp-sfpplus1,sfp-sfpplus2'
    return ros([
        '/system/identity/set name=ACCESS-CRS354',
        '/interface/bridge/add name=br-access vlan-filtering=no protocol-mode=rstp',
        '/interface/bridge/port/add bridge=br-access interface=sfp-sfpplus1',
        '/interface/bridge/port/add bridge=br-access interface=sfp-sfpplus2',
        '/interface/bridge/port/add bridge=br-access interface=ether1 pvid=10 comment=PC-STAFF',
        '/interface/bridge/port/add bridge=br-access interface=ether2 pvid=20 comment=PC-SRV',
        '/interface/bridge/port/add bridge=br-access interface=ether3 pvid=911 comment=PC-WIFI',
        '/interface/bridge/port/add bridge=br-access interface=ether10 pvid=99 comment=CAP-1',
        '/interface/bridge/port/add bridge=br-access interface=ether11 pvid=99 comment=HAP-1',
        f'/interface/bridge/vlan/add bridge=br-access vlan-ids=10 tagged={up} untagged=ether1',
        f'/interface/bridge/vlan/add bridge=br-access vlan-ids=20 tagged={up} untagged=ether2',
        f'/interface/bridge/vlan/add bridge=br-access vlan-ids=911 tagged={up},ether10,ether11 untagged=ether3',
        f'/interface/bridge/vlan/add bridge=br-access vlan-ids=99 tagged={up},br-access untagged=ether10,ether11',
        '/interface/vlan/add name=mgmt99 vlan-id=99 interface=br-access',
        '/ip/address/add address=10.99.0.10/24 interface=mgmt99',
        '/ip/route/add dst-address=0.0.0.0/0 gateway=10.99.0.1',
        '/interface/bridge/set br-access vlan-filtering=yes',
    ])


def cap_script(name):
    return ros([
        f'/system/identity/set name={name}',
        '/interface/bridge/add name=bridge',
        '/interface/bridge/port/add bridge=bridge interface=ether1',
        '/ip/dhcp-client/add interface=bridge disabled=no',
        '/interface/wifi/cap/set enabled=yes discovery-interfaces=bridge caps-man-addresses=10.99.0.2',
    ])


NODES = [
    ('NAT1', 'nat', None, 1, 40, 260, 'Провайдер 1 (VLAN 2001)', None),
    ('NAT2', 'nat', None, 1, 40, 420, 'Провайдер 2 (VLAN 2002)', None),
    ('NAT3', 'nat', None, 1, 40, 580, 'Провайдер 3 (VLAN 2003)', None),
    ('SW-WAN', 'router', 'CHR', 5, 280, 420, 'Входной VLAN-коммутатор: 2001/2002/2003 -> trunk на CORE1/2', sw_wan_script()),
    ('CORE1', 'router', 'CRS520-4XS-16XQ', 21, 560, 280, 'Ядро MASTER: WAN VLAN, VRRP 200, NAT, Firewall, DHCP, CAPsMAN', core_script(1)),
    ('CORE2', 'router', 'CRS520-4XS-16XQ', 21, 560, 560, 'Ядро BACKUP: WAN VLAN, VRRP 100, NAT, Firewall, DHCP', core_script(2)),
    ('ACCESS', 'router', 'CRS354-48G-4S+2Q+RM', 54, 860, 420, 'Доступ 54 порта: VLAN 10/20/911/99, RSTP', access_script()),
    ('CAP-1', 'router', 'cAP-ax', 2, 1140, 260, 'CAPsMAN CAP (потолок)', cap_script('CAP-1')),
    ('HAP-1', 'router', 'hAP-ax3', 5, 1140, 380, 'CAPsMAN CAP (переговорная)', cap_script('HAP-1')),
    ('PC-STAFF', 'pc', None, 1, 1140, 510, 'VLAN10 Staff (DHCP)', None),
    ('PC-SRV', 'pc', None, 1, 1140, 610, 'VLAN20 Servers (static 10.20.20.10)', None),
    ('PC-WIFI', 'pc', None, 1, 1140, 710, 'VLAN911 Wi-Fi клиент (DHCP)', None),
]

LINKS = [
    ('NAT1', 1, 'SW-WAN', 1),
    ('NAT2', 1, 'SW-WAN', 2),
    ('NAT3', 1, 'SW-WAN', 3),
    ('SW-WAN', 4, 'CORE1', 1),
    ('SW-WAN', 5, 'CORE2', 1),
    ('CORE1', 3, 'CORE2', 3),
    ('CORE1', 4, 'ACCESS', 49),
    ('CORE2', 4, 'ACCESS', 50),
    ('ACCESS', 10, 'CAP-1', 1),
    ('ACCESS', 11, 'HAP-1', 1),
    ('ACCESS', 1, 'PC-STAFF', 1),
    ('ACCESS', 2, 'PC-SRV', 1),
    ('ACCESS', 3, 'PC-WIFI', 1),
]

PC_NET = {
    'PC-STAFF': {'mode': 'dhcp'},
    'PC-SRV': {'mode': 'static', 'address': '10.20.20.10/24', 'gateway': '10.20.20.1', 'dns': '1.1.1.1'},
    'PC-WIFI': {'mode': 'dhcp'},
}


def main():
    lab = api('/api/lab')
    if lab['nodes']:
        sys.exit(f'Стенд не пуст ({len(lab["nodes"])} устройств). Очистите холст и запустите снова.')
    ids = {}
    for name, kind, model, ports, x, y, comment, script in NODES:
        body = {'name': name, 'kind': kind, 'ports': ports, 'x': x, 'y': y, 'comment': comment}
        if model:
            body['model'] = model
        snap = api('/api/nodes', 'POST', body)
        ids[name] = next(n['id'] for n in snap['nodes'] if n['name'] == name)
        if script:
            api(f'/api/nodes/{ids[name]}/settings', 'PATCH', {'script': script})
        if name in PC_NET:
            api(f'/api/nodes/{ids[name]}/settings', 'PATCH', {'network': PC_NET[name]})
        print(f'+ {name:9} slot {ids[name]:>3}  {model or kind}')
    for a, pa, b, pb in LINKS:
        api('/api/links', 'POST', {'a': [ids[a], pa], 'b': [ids[b], pb]})
    print(f'+ {len(LINKS)} кабелей')
    if not START:
        return
    for name, kind, *_ in NODES:
        if kind in ('router', 'pc'):
            api(f'/api/nodes/{ids[name]}/start', 'POST', {})
    print('Запуск…')
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        time.sleep(10)
        nodes = api('/api/lab')['nodes']
        pend = [n['name'] for n in nodes if n.get('kind', 'router') in ('router', 'pc') and n['status'] != 'running']
        print(f'  ожидают: {pend or "—"}')
        if not pend:
            break
    print('Разворачиваю CAPsMAN (Сквозной Wi-Fi) на CORE1…')
    api(f'/api/nodes/{ids["CORE1"]}/capsman', 'POST', {'action': 'preset_enterprise_wifi'}, timeout=120)
    api(f'/api/nodes/{ids["CORE1"]}/capsman', 'POST', {'action': 'set_capsman', 'interfaces': 'all'}, timeout=60)
    print('Готово. Откройте', BASE)


if __name__ == '__main__':
    main()
