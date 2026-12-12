#!/usr/bin/env python3
"""MikroTik Lab — Showcase builder.

Builds a full demo topology through the Lab REST API:
  NAT -> SW-WAN -> ISP-A / ISP-B (dual-WAN, check-gateway failover)
      -> BORDER CCR2004 (OSPF default-originate)
      -> CORE1 / CORE2 CRS520 (OSPF + VRRP x4 VLAN + split DHCP)
      -> ACCESS CRS354 (54 ports, VLAN-filtering bridge)
      -> CAP-1 cAP-ax, HAP-1 hAP-ax3 (CAPsMAN clients, mgmt VLAN 99)
      -> PC-STAFF (VLAN10 DHCP), PC-SRV (VLAN20 static), PC-WIFI (VLAN911 DHCP)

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
    if len(text.encode('utf-8')) > 65536:
        raise ValueError('Скрипт запуска превышает 64 КиБ')
    return text


VLANS = {10: ('STAFF', '10.10.10'), 20: ('SERVERS', '10.20.20'), 911: ('WIFI', '10.91.1'), 99: ('MGMT', '10.99.0')}


def isp_script(name, idx):
    return ros([
        f'/system/identity/set name={name}',
        '/ip/dhcp-client/add interface=ether1 disabled=no',
        f'/ip/address/add address=100.64.{idx}.1/30 interface=ether2',
        '/ip/firewall/nat/add chain=srcnat out-interface=ether1 action=masquerade comment=ISP-NAT',
        f'/ip/route/add dst-address=10.0.0.0/8 gateway=100.64.{idx}.2',
        '/ip/dns/set servers=1.1.1.1,8.8.8.8 allow-remote-requests=yes',
    ])


def border_script():
    return ros([
        '/system/identity/set name=BORDER',
        '/interface/bridge/add name=lo0',
        '/ip/address/add address=10.255.0.1/32 interface=lo0',
        '/ip/address/add address=100.64.1.2/30 interface=ether1 comment=ISP-A',
        '/ip/address/add address=100.64.2.2/30 interface=ether2 comment=ISP-B',
        '/ip/address/add address=10.0.13.1/30 interface=ether3 comment=to-CORE1',
        '/ip/address/add address=10.0.14.1/30 interface=ether4 comment=to-CORE2',
        '/ip/route/add dst-address=0.0.0.0/0 gateway=100.64.1.1 distance=1 check-gateway=ping comment=WAN-A-primary',
        '/ip/route/add dst-address=0.0.0.0/0 gateway=100.64.2.1 distance=2 check-gateway=ping comment=WAN-B-backup',
        '/ip/dns/set servers=1.1.1.1,8.8.8.8 allow-remote-requests=yes',
        '/routing/ospf/instance/add name=v2 router-id=10.255.0.1 originate-default=always',
        '/routing/ospf/area/add name=backbone area-id=0.0.0.0 instance=v2',
        '/routing/ospf/interface-template/add area=backbone interfaces=ether3,ether4 type=ptp',
        '/routing/ospf/interface-template/add area=backbone networks=10.255.0.1/32 passive',
    ])


def core_script(n):
    me = 2 if n == 1 else 3
    prio = 200 if n == 1 else 100
    pool = (100, 149) if n == 1 else (150, 199)
    up = '10.0.13.2/30' if n == 1 else '10.0.14.2/30'
    ic = '10.0.12.1/30' if n == 1 else '10.0.12.2/30'
    lines = [
        f'/system/identity/set name=CORE{n}',
        '/interface/bridge/add name=lo0',
        f'/ip/address/add address=10.255.0.{1 + n}/32 interface=lo0',
        f'/ip/address/add address={up} interface=qsfp28-1-1 comment=to-BORDER',
        f'/ip/address/add address={ic} interface=qsfp28-2-1 comment=core-interlink',
    ]
    for vid, (vname, net) in VLANS.items():
        lines += [
            f'/interface/vlan/add name=vlan{vid}-{vname} vlan-id={vid} interface=qsfp28-3-1',
            f'/ip/address/add address={net}.{me}/24 interface=vlan{vid}-{vname}',
            f'/interface/vrrp/add name=vrrp{vid} interface=vlan{vid}-{vname} vrid={vid % 255} priority={prio}',
            f'/ip/address/add address={net}.1/32 interface=vrrp{vid}',
        ]
        if vid != 99 or True:
            lines += [
                f'/ip/pool/add name=p{vid} ranges={net}.{pool[0]}-{net}.{pool[1]}',
                f'/ip/dhcp-server/add name=d{vid} interface=vlan{vid}-{vname} address-pool=p{vid} lease-time=1h',
                f'/ip/dhcp-server/network/add address={net}.0/24 gateway={net}.1 dns-server=1.1.1.1',
            ]
    lines += [
        f'/routing/ospf/instance/add name=v2 router-id=10.255.0.{1 + n}',
        '/routing/ospf/area/add name=backbone area-id=0.0.0.0 instance=v2',
        '/routing/ospf/interface-template/add area=backbone interfaces=qsfp28-1-1,qsfp28-2-1 type=ptp',
        '/routing/ospf/interface-template/add area=backbone networks=10.10.10.0/24,10.20.20.0/24,10.91.1.0/24,10.99.0.0/24,'
        f'10.255.0.{1 + n}/32 passive',
        '/ip/dns/set servers=1.1.1.1 allow-remote-requests=yes',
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
    # name, kind, model, ports, x, y, comment, script
    ('NAT1', 'nat', None, 1, 40, 420, 'Интернет (DHCP + NAT)', None),
    ('SW-WAN', 'switch', None, 3, 230, 420, 'Сегмент провайдеров', None),
    ('ISP-A', 'router', 'CHR', 2, 440, 300, 'Провайдер A (основной, distance=1)', isp_script('ISP-A', 1)),
    ('ISP-B', 'router', 'CHR', 2, 440, 540, 'Провайдер B (резерв, distance=2)', isp_script('ISP-B', 2)),
    ('BORDER', 'router', 'CCR2004-16G-2S+', 18, 680, 420, 'Бордер: dual-WAN failover + OSPF default', border_script()),
    ('CORE1', 'router', 'CRS520-4XS-16XQ', 21, 940, 280, 'Ядро MASTER: VRRP prio 200, DHCP .100-.149', core_script(1)),
    ('CORE2', 'router', 'CRS520-4XS-16XQ', 21, 940, 560, 'Ядро BACKUP: VRRP prio 100, DHCP .150-.199', core_script(2)),
    ('ACCESS', 'router', 'CRS354-48G-4S+2Q+RM', 54, 1220, 420, 'Доступ 54 порта: VLAN 10/20/911/99, RSTP', access_script()),
    ('CAP-1', 'router', 'cAP-ax', 2, 1500, 300, 'CAPsMAN CAP (потолок)', cap_script('CAP-1')),
    ('HAP-1', 'router', 'hAP-ax3', 5, 1500, 420, 'CAPsMAN CAP (переговорная)', cap_script('HAP-1')),
    ('PC-STAFF', 'pc', None, 1, 1500, 560, 'VLAN10 Staff (DHCP)', None),
    ('PC-SRV', 'pc', None, 1, 1500, 660, 'VLAN20 Servers (static 10.20.20.10)', None),
    ('PC-WIFI', 'pc', None, 1, 1500, 760, 'VLAN911 Wi-Fi клиент (DHCP)', None),
]

LINKS = [
    ('NAT1', 1, 'SW-WAN', 1),
    ('SW-WAN', 2, 'ISP-A', 1),
    ('SW-WAN', 3, 'ISP-B', 1),
    ('ISP-A', 2, 'BORDER', 1),
    ('ISP-B', 2, 'BORDER', 2),
    ('BORDER', 3, 'CORE1', 2),   # qsfp28-1-1
    ('BORDER', 4, 'CORE2', 2),
    ('CORE1', 3, 'CORE2', 3),    # qsfp28-2-1 interlink
    ('CORE1', 4, 'ACCESS', 49),  # qsfp28-3-1 -> sfp-sfpplus1
    ('CORE2', 4, 'ACCESS', 50),  # qsfp28-3-1 -> sfp-sfpplus2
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
        names = ', '.join(node['name'] for node in lab['nodes'])
        sys.exit(f'Стенд уже содержит устройства ({names}). Для новой сборки откройте пустой стенд.')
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
    print('Запуск… (первая загрузка ~2-4 мин)')
    deadline = time.monotonic() + 600
    expected = {ids[name] for name, kind, *_ in NODES if kind in ('router', 'pc')}
    while True:
        nodes = api('/api/lab')['nodes']
        selected = [n for n in nodes if n['id'] in expected]
        failures = [f"{n['name']}: {n.get('error') or n.get('scriptError') or n.get('managementError') or n['status']}"
                    for n in selected if n['status'] == 'error' or n.get('scriptError') or n.get('managementError')]
        if failures:
            sys.exit('Стенд создан частично. Ошибки запуска ' + ', '.join(failures))
        running = {n['id'] for n in selected if n['status'] == 'running'}
        pend = [name for name, slot in ids.items() if slot in expected - running]
        if not pend:
            break
        if time.monotonic() >= deadline:
            sys.exit('Стенд создан частично. Не запустились ' + ', '.join(pend))
        print(f'  ожидают: {pend or "—"}')
        time.sleep(10)
    print('Разворачиваю CAPsMAN (Сквозной Wi-Fi) на CORE1…')
    api(f'/api/nodes/{ids["CORE1"]}/capsman', 'POST', {'action': 'preset_enterprise_wifi'}, timeout=120)
    api(f'/api/nodes/{ids["CORE1"]}/capsman', 'POST', {'action': 'set_capsman', 'interfaces': 'all'}, timeout=60)
    print('Готово. Откройте', BASE)


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError) as exc:
        sys.exit(f'Сборка прервана. Уже созданные устройства и кабели сохранены. {exc}')
