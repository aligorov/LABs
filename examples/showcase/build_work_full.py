#!/usr/bin/env python3
"""MikroTik Lab — FULL Work Topology Builder:
  NAT1..NAT3 -> SW-WAN (VLAN 2001/2002/2003)
  -> 2x CORE (CRS520-4XS-16XQ): VRRP x12 VLAN, Split DHCP, OSPF, NAT, Firewall, CAPsMAN
  -> 8x ZONES (CRS510-8XS-2XQ): Z1..Z8, dual-uplink RSTP + VLAN trunking
  -> 10x RACKS (CRS326-24S+2Q+): R1..R10, RSTP + access/trunk VLANs

Usage: python3 build_work_full.py http://LAB_HOST:8088 [--no-start]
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
    out = [f':do {{ {line.strip()} }} on-error={{}}' for line in lines if line.strip()]
    text = '\n'.join(out) + '\n'
    assert len(text.encode()) <= 65536, f'script too long: {len(text)}'
    return text


# Все клиентские/служебные VLAN-ы: MGMT(99), SERVERS(20), Z1..Z8(101..108), WIFI(911,912)
VLANS = {
    99: ('MGMT', '10.99.0'),
    20: ('SRV', '10.20.20'),
    **{100 + i: (f'Z{i}', f'10.10{i}.0') for i in range(1, 9)},
    911: ('WIFI-CORP', '10.91.1'),
    912: ('WIFI-GUEST', '10.91.2'),
}


def sw_wan_script():
    return ros([
        '/system/identity/set name=SW-WAN',
        '/interface/bridge/add name=br-wan vlan-filtering=no protocol-mode=rstp priority=0x3000',
        '/interface/bridge/port/add bridge=br-wan interface=ether1 pvid=2001',
        '/interface/bridge/port/add bridge=br-wan interface=ether2 pvid=2002',
        '/interface/bridge/port/add bridge=br-wan interface=ether3 pvid=2003',
        '/interface/bridge/port/add bridge=br-wan interface=ether4',
        '/interface/bridge/port/add bridge=br-wan interface=ether5',
        '/interface/bridge/vlan/add bridge=br-wan vlan-ids=2001 tagged=ether4,ether5 untagged=ether1',
        '/interface/bridge/vlan/add bridge=br-wan vlan-ids=2002 tagged=ether4,ether5 untagged=ether2',
        '/interface/bridge/vlan/add bridge=br-wan vlan-ids=2003 tagged=ether4,ether5 untagged=ether3',
        '/interface/bridge/set br-wan vlan-filtering=yes',
    ])


def core_script(n):
    me = 2 if n == 1 else 3
    prio = 200 if n == 1 else 100
    stp_prio = '0x1000' if n == 1 else '0x2000'
    pool = (100, 149) if n == 1 else (150, 199)
    ic = '10.0.12.1/30' if n == 1 else '10.0.12.2/30'
    down_ports = [f'qsfp28-{i}-1' for i in range(1, 17)] + ['sfp28-4', 'ether1']  # Z1..Z8 (100G) + R1..R10
    lines = [
        f'/system/identity/set name=CORE{n}',
        '/interface/bridge/add name=lo0',
        f'/ip/address/add address=10.255.0.{1 + n}/32 interface=lo0',
        '/interface/bonding/add name=bond-core slaves=sfp28-1,sfp28-2 mode=802.3ad lacp-rate=1sec transmit-hash-policy=layer-2-and-3 comment=core-interlink',
        f'/ip/address/add address={ic} interface=bond-core comment=core-interlink',
        f'/interface/bridge/add name=br-core vlan-filtering=no protocol-mode=rstp priority={stp_prio}',
        *[f'/interface/bridge/port/add bridge=br-core interface={p}' for p in down_ports],
        '/interface/list/add name=WAN',
        '/interface/list/add name=LAN',
    ]
    for idx, vid in enumerate((2001, 2002, 2003), start=1):
        wname = f'vlan{vid}-ISP{idx}'
        lines += [
            f'/interface/vlan/add name={wname} vlan-id={vid} interface=sfp28-3',
            f'/interface/list/member/add list=WAN interface={wname}',
            f'/ip/dhcp-client/add interface={wname} default-route-distance={idx} use-peer-dns=yes disabled=no',
        ]
    tagged_str = 'br-core,' + ','.join(down_ports)
    for vid, (vname, net) in VLANS.items():
        lines += [
            f'/interface/bridge/vlan/add bridge=br-core vlan-ids={vid} tagged={tagged_str}',
            f'/interface/vlan/add name=vlan{vid}-{vname} vlan-id={vid} interface=br-core',
            f'/interface/list/member/add list=LAN interface=vlan{vid}-{vname}',
            f'/ip/address/add address={net}.{me}/24 interface=vlan{vid}-{vname}',
            f'/interface/vrrp/add name=vrrp{vid} interface=vlan{vid}-{vname} vrid={vid % 255} priority={prio}',
            f'/ip/address/add address={net}.1/32 interface=vrrp{vid}',
            f'/ip/pool/add name=p{vid} ranges={net}.{pool[0]}-{net}.{pool[1]}',
            f'/ip/dhcp-server/add name=d{vid} interface=vlan{vid}-{vname} address-pool=p{vid} lease-time=1h',
            f'/ip/dhcp-server/network/add address={net}.0/24 gateway={net}.1 dns-server=1.1.1.1',
        ]
    lines += [
        '/interface/bridge/set br-core vlan-filtering=yes',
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
        '/routing/ospf/interface-template/add area=backbone interfaces=bond-core type=ptp',
        '/routing/ospf/interface-template/add area=backbone networks=10.99.0.0/24,10.20.20.0/24,10.91.1.0/24,10.91.2.0/24,'
        + ','.join(f'10.10{i}.0.0/24' for i in range(1, 9)) + f',10.255.0.{1 + n}/32 passive',
        '/ip/dns/set servers=1.1.1.1,8.8.8.8 allow-remote-requests=yes',
    ]
    return ros(lines)


def zone_script(z):
    # CRS510: qsfp28-1-1(2)->CORE1, qsfp28-2-1(3)->CORE2, sfp28-1..2(4,5)->racks
    vid = 100 + z
    ports = ['qsfp28-1-1', 'qsfp28-2-1', 'sfp28-1', 'sfp28-2']
    t = ','.join(ports)
    return ros([
        f'/system/identity/set name=Z{z}-CRS510',
        '/interface/bridge/add name=br-zone vlan-filtering=no protocol-mode=rstp priority=0x4000',
        *[f'/interface/bridge/port/add bridge=br-zone interface={p}' for p in ports],
        f'/interface/bridge/vlan/add bridge=br-zone vlan-ids=99 tagged={t},br-zone',
        f'/interface/bridge/vlan/add bridge=br-zone vlan-ids={vid},20,911,912 tagged={t}',
        '/interface/vlan/add name=mgmt99 vlan-id=99 interface=br-zone',
        f'/ip/address/add address=10.99.0.{10 + z}/24 interface=mgmt99',
        '/ip/route/add dst-address=0.0.0.0/0 gateway=10.99.0.1',
        '/interface/bridge/set br-zone vlan-filtering=yes',
    ])


def rack_script(r, side, z):
    # CRS326-24S+2Q+: qsfpplus1-1(26)->CORE, qsfpplus2-1(27)+sfp-sfpplus24(25) -> bond-ic между A и B в шкафу
    vid = 100 + z
    core_n = 1 if side == 'A' else 2
    peer = 'B' if side == 'A' else 'A'
    ip_off = 20 + r * 2 + (0 if side == 'A' else 1)
    return ros([
        f'/system/identity/set name=R{r}{side}-CRS326',
        '/interface/bonding/add name=bond-ic slaves=qsfpplus2-1,sfp-sfpplus24 mode=802.3ad lacp-rate=1sec transmit-hash-policy=layer-2-and-3',
        '/interface/bridge/add name=br-rack vlan-filtering=no protocol-mode=rstp priority=0x8000',
        f'/interface/bridge/port/add bridge=br-rack interface=qsfpplus1-1 comment=to-CORE{core_n}',
        f'/interface/bridge/port/add bridge=br-rack interface=bond-ic comment=IC-to-R{r}{peer}',
        f'/interface/bridge/port/add bridge=br-rack interface=sfp-sfpplus1 pvid={vid} comment=Users',
        '/interface/bridge/port/add bridge=br-rack interface=sfp-sfpplus2 pvid=20 comment=Servers',
        '/interface/bridge/vlan/add bridge=br-rack vlan-ids=99 tagged=qsfpplus1-1,bond-ic,br-rack',
        f'/interface/bridge/vlan/add bridge=br-rack vlan-ids={vid} tagged=qsfpplus1-1,bond-ic untagged=sfp-sfpplus1',
        '/interface/bridge/vlan/add bridge=br-rack vlan-ids=20 tagged=qsfpplus1-1,bond-ic untagged=sfp-sfpplus2',
        '/interface/vlan/add name=mgmt99 vlan-id=99 interface=br-rack',
        f'/ip/address/add address=10.99.0.{ip_off}/24 interface=mgmt99',
        '/ip/route/add dst-address=0.0.0.0/0 gateway=10.99.0.1',
        '/interface/bridge/set br-rack vlan-filtering=yes',
    ])


# 5 шкафов ЦОД, в каждом по 2 CRS326 (A -> CORE1, B -> CORE2, A<->B bond-ic)
RACK_CFG = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5}

NODES = [
    ('NAT1', 'nat', None, 1, 40, 200, 'ISP1 (VLAN 2001)', None, 128),
    ('NAT2', 'nat', None, 1, 40, 420, 'ISP2 (VLAN 2002)', None, 128),
    ('NAT3', 'nat', None, 1, 40, 640, 'ISP3 (VLAN 2003)', None, 128),
    ('SW-WAN', 'router', 'CHR', 5, 250, 420, 'VLAN-коммутатор WAN 2001..2003', sw_wan_script(), 128),
    ('CORE1', 'router', 'CRS520-4XS-16XQ', 21, 500, 260, 'CORE1 MASTER: VRRP 200, NAT, FW, OSPF, DHCP, CAPsMAN', core_script(1), 256),
    ('CORE2', 'router', 'CRS520-4XS-16XQ', 21, 500, 580, 'CORE2 BACKUP: VRRP 100, NAT, FW, OSPF, DHCP', core_script(2), 256),
]

for z in range(1, 9):
    NODES.append((f'Z{z}', 'router', 'CRS510-8XS-2XQ', 11, 800, 60 + (z - 1) * 115,
                  f'Здание/склад {z} (VLAN {100 + z}, MGMT 10.99.0.{10 + z})', zone_script(z), 128))

for r, z in RACK_CFG.items():
    NODES.append((f'R{r}A', 'router', 'CRS326-24S+2Q+', 27, 800, 980 + (r - 1) * 140,
                  f'Шкаф {r} (A) -> CORE1, bond-ic <-> R{r}B', rack_script(r, 'A', z), 256))
    NODES.append((f'R{r}B', 'router', 'CRS326-24S+2Q+', 27, 1080, 980 + (r - 1) * 140,
                  f'Шкаф {r} (B) -> CORE2, bond-ic <-> R{r}A', rack_script(r, 'B', z), 256))

LINKS = [
    ('NAT1', 1, 'SW-WAN', 1),
    ('NAT2', 1, 'SW-WAN', 2),
    ('NAT3', 1, 'SW-WAN', 3),
    ('SW-WAN', 4, 'CORE1', 20),   # sfp28-3 (25G) WAN trunk
    ('SW-WAN', 5, 'CORE2', 20),   # sfp28-3 (25G) WAN trunk
    ('CORE1', 18, 'CORE2', 18),   # sfp28-1 bond-core
    ('CORE1', 19, 'CORE2', 19),   # sfp28-2 bond-core
]
for z in range(1, 9):
    LINKS.append(('CORE1', 1 + z, f'Z{z}', 2))  # qsfp28-1..8 -> qsfp28-1-1
    LINKS.append(('CORE2', 1 + z, f'Z{z}', 3))  # qsfp28-1..8 -> qsfp28-2-1

# 5 шкафов x 2 CRS326: R*A->CORE1 qsfp28-9..13, R*B->CORE2 qsfp28-9..13, R*A<->R*B bond-ic (27, 25)
for r in range(1, 6):
    LINKS.append(('CORE1', 9 + r, f'R{r}A', 26))
    LINKS.append(('CORE2', 9 + r, f'R{r}B', 26))
    LINKS.append((f'R{r}A', 27, f'R{r}B', 27))
    LINKS.append((f'R{r}A', 25, f'R{r}B', 25))


def main():
    lab = api('/api/lab')
    if lab['nodes']:
        sys.exit(f'Стенд не пуст ({len(lab["nodes"])} устройств). Очистите холст и запустите снова.')
    ids = {}
    for name, kind, model, ports, x, y, comment, script, ram in NODES:
        body = {'name': name, 'kind': kind, 'ports': ports, 'x': x, 'y': y, 'comment': comment}
        if model:
            body['model'] = model
        if kind == 'router':
            body['ram'] = ram
        snap = api('/api/nodes', 'POST', body)
        ids[name] = next(n['id'] for n in snap['nodes'] if n['name'] == name)
        if script:
            api(f'/api/nodes/{ids[name]}/settings', 'PATCH', {'script': script})
        print(f'+ {name:7} slot {ids[name]:>3}  {model or kind}')
    for a, pa, b, pb in LINKS:
        api('/api/links', 'POST', {'a': [ids[a], pa], 'b': [ids[b], pb]})
    print(f'+ {len(LINKS)} кабелей')
    if not START:
        return
    for name, kind, *_ in NODES:
        if kind in ('router', 'pc'):
            api(f'/api/nodes/{ids[name]}/start', 'POST', {})
    print('Запуск 21 CHR…')
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        time.sleep(12)
        nodes = api('/api/lab')['nodes']
        pend = [n['name'] for n in nodes if n.get('kind', 'router') in ('router', 'pc') and n['status'] != 'running']
        print(f'  ожидают ({len(pend)}): {pend[:8]}')
        if not pend:
            break
    print('Готово. Откройте', BASE)


if __name__ == '__main__':
    main()
