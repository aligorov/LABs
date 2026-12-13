"""Multi-vendor hardware catalog (Eltex, Ubiquiti UniFi, TP-Link Omada/JetStream, L1 infra) and port specs."""

import re


def _port_spec(name, media='rj45', speed_mbps=1000, poe_out=None):
    spec = {'name': name, 'media': media, 'speedMbps': speed_mbps}
    if poe_out:
        spec['poeOut'] = poe_out
    return spec


def infer_port_spec(port_name, model_id=''):
    """Infer physical port media, speed, and PoE capability from a port name."""
    low = (port_name or '').lower()
    mid = (model_id or '').lower()
    if low.startswith('qsfp56dd'):
        return _port_spec(port_name, 'qsfp56dd', 400000)
    if low.startswith('qsfp56'):
        return _port_spec(port_name, 'qsfp56', 200000)
    if low.startswith('qsfp28'):
        return _port_spec(port_name, 'qsfp28', 100000)
    if low.startswith(('qsfpplus', 'qsfp', 'fo')):
        return _port_spec(port_name, 'qsfp+', 40000)
    if low.startswith('sfp56'):
        return _port_spec(port_name, 'sfp56', 50000)
    if low.startswith('sfp28'):
        return _port_spec(port_name, 'sfp28', 25000)
    if low.startswith(('sfp-sfpplus', 'sfpplus', 'te')):
        return _port_spec(port_name, 'sfp+', 10000)
    if low.startswith('sfp'):
        return _port_spec(port_name, 'sfp', 1000)
    if low.startswith('combo'):
        return _port_spec(port_name, 'combo', 1000)
    if low.startswith('wlan'):
        return _port_spec(port_name, 'wifi', 1200)
    if 'crs328-24p' in mid and low.startswith('ether'):
        return _port_spec(port_name, 'rj45', 1000, poe_out='at')
    if 'ccr2216' in mid or 'ccr2116' in mid or 'crs8' in mid:
        if low.startswith('ether') and low in ('ether1', 'ether2'):
            return _port_spec(port_name, 'rj45', 10000 if 'crs8' in mid else 1000)
    if 'rb5009' in mid and low == 'ether1':
        return _port_spec(port_name, 'rj45', 2500)
    if 'rb5009' in mid and 'upr' in mid and low.startswith('ether'):
        return _port_spec(port_name, 'rj45', 1000, poe_out='at')
    return _port_spec(port_name, 'rj45', 1000)


def enrich_mikrotik_hardware(model_id, data):
    """Attach physical CAD/BOM hardware metadata to existing MikroTik models."""
    if 'hardware' in data:
        return data
    mid = model_id.lower()
    ports = data.get('ports', 3)
    pnames = data.get('portNames') or {str(i): f'ether{i}' for i in range(1, ports + 1)}
    port_specs = {k: infer_port_spec(v, model_id) for k, v in pnames.items()}
    poe_budget = 450 if 'crs328-24p' in mid else (130 if 'rb5009upr' in mid else 0)
    poe_draw = 15 if any(x in mid for x in ('cap-', 'wap-')) else 0
    psu_count = 2 if any(x in mid for x in ('crs5', 'crs8', 'ccr2216', 'ccr2116', 'ccr2004-16g-2s+pc' not in mid and 'ccr2004-16g', 'crs326-24s+2q', 'crs354')) else 1
    rack_units = 0 if any(x in mid for x in ('hex', 'hap', 'cap', 'chr', 'rb5009', 'l009', 'wap')) else 1
    role = 'ap' if any(x in mid for x in ('cap-', 'hap-', 'wap-')) else ('switch' if 'crs' in mid or 'css' in mid else 'router')
    layer = 'Wi-Fi AP' if role == 'ap' else ('L3' if any(x in mid for x in ('crs5', 'crs8', 'ccr', 'rb', 'chr')) else 'L2+')
    power_watts = 12 if rack_units == 0 else (75 if 'crs5' in mid or 'crs8' in mid or 'ccr2216' in mid else 35)
    data['hardware'] = {
        'vendor': 'mikrotik',
        'role': role,
        'layer': layer,
        'rackUnits': rack_units,
        'psuCount': psu_count,
        'powerWatts': power_watts,
        'poeBudgetWatts': poe_budget,
        'poeDrawWatts': poe_draw,
        'switchingGbps': 2000 if 'crs8' in mid else (800 if 'crs5' in mid else (320 if 'crs326-24s+2q' in mid else 56)),
        'portSpecs': port_specs,
    }
    return data


def _design(
    model_id,
    vendor,
    label,
    prefix,
    category,
    role,
    layer,
    port_specs,
    note,
    rack_units=1,
    psu_count=1,
    power_watts=25,
    poe_budget=0,
    poe_draw=0,
    switching_gbps=0,
    features=None,
    emulate_hint=None,
):
    return {
        'id': model_id,
        'vendor': vendor,
        'label': label,
        'prefix': prefix,
        'category': category,
        'ports': len(port_specs),
        'portNames': {str(idx): spec['name'] for idx, spec in enumerate(port_specs, start=1)},
        'note': note,
        'specs': {
            'realPorts': f'{len(port_specs)} портов',
            'switchChip': f'{vendor.upper()} {layer}',
            'l3hw': layer in ('L3', 'Router/FW'),
            'mlag': 'MLAG' in (features or []) or 'Stack' in (features or []),
        },
        'hardware': {
            'vendor': vendor,
            'role': role,
            'layer': layer,
            'rackUnits': rack_units,
            'psuCount': psu_count,
            'powerWatts': power_watts,
            'poeBudgetWatts': poe_budget,
            'poeDrawWatts': poe_draw,
            'switchingGbps': switching_gbps,
            'features': features or [],
            'emulateHint': emulate_hint,
            'portSpecs': {str(idx): spec for idx, spec in enumerate(port_specs, start=1)},
        },
    }


def _eltex_mes_ports(rj45_count, sfpp_count=0, qsfp_count=0, poe_out=None, uplinks_start=None, sfp_count=0, combo_count=0):
    ports = []
    for i in range(1, rj45_count + 1):
        ports.append(_port_spec(f'gi1/0/{i}', 'rj45', 1000, poe_out=poe_out))
    for i in range(1, sfp_count + 1):
        ports.append(_port_spec(f'gi1/0/{rj45_count + i}', 'sfp', 1000))
    for i in range(1, combo_count + 1):
        ports.append(_port_spec(f'gi1/0/{rj45_count + sfp_count + i}', 'combo', 1000))
    te_start = uplinks_start if uplinks_start is not None else 1
    for i in range(te_start, te_start + sfpp_count):
        ports.append(_port_spec(f'te1/0/{i}', 'sfp+', 10000))
    for i in range(1, qsfp_count + 1):
        ports.append(_port_spec(f'fo1/0/{i}', 'qsfp+', 40000))
    return ports


DESIGN_MODELS = {
    # ======================== ELTEX ========================
    'eltex-mes2324': _design(
        'eltex-mes2324', 'eltex', 'ELTEX MES2324 (24×1G + 4×10G · 1U)', 'MES2324-',
        'ELTEX · Коммутаторы MES', 'switch', 'L2+',
        _eltex_mes_ports(24, sfpp_count=4, uplinks_start=1),
        '24×1G RJ45 (gi1/0/1..24) + 4×10G SFP+ (te1/0/1..4). Управляемый L2+ коммутатор доступа/агрегации, 128 Гбит/с.',
        rack_units=1, psu_count=1, power_watts=26, switching_gbps=128,
        features=['VLAN', 'LACP', 'STP/RSTP/MSTP', 'Stack', 'ACL'],
        emulate_hint='L2 802.1Q коммутация в фабрике (0 МБ RAM) или CHR-двойник',
    ),
    'eltex-mes2324p': _design(
        'eltex-mes2324p', 'eltex', 'ELTEX MES2324P (24×1G PoE+ 370W + 4×10G)', 'MES2324P-',
        'ELTEX · Коммутаторы MES', 'switch', 'L2+',
        _eltex_mes_ports(24, sfpp_count=4, poe_out='at', uplinks_start=1),
        '24×1G PoE/PoE+ (бюджет 370 Вт) + 4×10G SFP+ (te1/0/1..4). Идеален для Wi-Fi 6 и IP-камер.',
        rack_units=1, psu_count=1, power_watts=35, poe_budget=370, switching_gbps=128,
        features=['VLAN', 'PoE+', 'LACP', 'Stack'],
        emulate_hint='L2 802.1Q коммутация в фабрике (0 МБ RAM)',
    ),
    'eltex-mes2424p': _design(
        'eltex-mes2424p', 'eltex', 'ELTEX MES2424P (24×1G PoE+ 370W + 4×10G)', 'MES2424P-',
        'ELTEX · Коммутаторы MES', 'switch', 'L2+',
        _eltex_mes_ports(24, sfpp_count=4, poe_out='at', uplinks_start=25),
        '24×1G PoE+ (gi1/0/1..24, бюджет 370 Вт) + 4×10G SFP+ (te1/0/25..28).',
        rack_units=1, psu_count=1, power_watts=38, poe_budget=370, switching_gbps=128,
        features=['VLAN', 'PoE+', 'LACP', 'RSTP'],
    ),
    'eltex-mes2448p': _design(
        'eltex-mes2448p', 'eltex', 'ELTEX MES2448P (48×1G PoE+ 740W + 4×10G)', 'MES2448P-',
        'ELTEX · Коммутаторы MES', 'switch', 'L2+',
        _eltex_mes_ports(48, sfpp_count=4, poe_out='at', uplinks_start=49),
        '48×1G PoE+ (gi1/0/1..48, 740 Вт) + 4×10G SFP+ (te1/0/49..52).',
        rack_units=1, psu_count=2, power_watts=65, poe_budget=740, switching_gbps=176,
        features=['VLAN', 'PoE+', 'LACP', '2×PSU'],
    ),
    'eltex-mes3324f': _design(
        'eltex-mes3324f', 'eltex', 'ELTEX MES3324F (20×SFP + 4×Combo + 4×10G)', 'MES3324F-',
        'ELTEX · Коммутаторы MES', 'switch', 'L3',
        _eltex_mes_ports(0, sfp_count=20, combo_count=4, sfpp_count=4, uplinks_start=1),
        'Оптический агрегатор L3: 20×1G SFP + 4×Combo + 4×10G SFP+, 2×PSU, OSPF/BGP/VRRP/Stack.',
        rack_units=1, psu_count=2, power_watts=48, switching_gbps=128,
        features=['L3', 'OSPF', 'VRRP', 'Stack', '2×PSU'],
    ),
    'eltex-mes5324': _design(
        'eltex-mes5324', 'eltex', 'ELTEX MES5324 (24×10G SFP+ + 2×40G QSFP+)', 'MES5324-',
        'ELTEX · Коммутаторы MES', 'switch', 'L3',
        _eltex_mes_ports(0, sfpp_count=24, qsfp_count=2, uplinks_start=1),
        'Ядро/ToR L3: 24×10G SFP+ (te1/0/1..24) + 2×40G QSFP+ (fo1/0/1..2), 640 Гбит/с, 2×PSU.',
        rack_units=1, psu_count=2, power_watts=95, switching_gbps=640,
        features=['L3', 'OSPF', 'BGP', 'VRRP', 'MLAG', '2×PSU'],
    ),
    'eltex-esr100': _design(
        'eltex-esr100', 'eltex', 'ELTEX ESR-100 (4×Combo 1G · 1U)', 'ESR100-',
        'ELTEX · Маршрутизаторы ESR', 'router', 'Router/FW',
        [_port_spec(f'gi1/0/{i}', 'combo', 1000) for i in range(1, 5)],
        'Сервисный маршрутизатор/VPN-шлюз: 4×Combo 1G (RJ45/SFP), BGP/OSPF/IPsec/Firewall.',
        rack_units=1, psu_count=1, power_watts=25, switching_gbps=4,
        features=['BGP', 'OSPF', 'VRRP', 'IPsec', 'Firewall'],
        emulate_hint='Загрузите vESR (.qcow2) в разделе «Прошивки» для эмуляции QEMU',
    ),
    'eltex-esr200': _design(
        'eltex-esr200', 'eltex', 'ELTEX ESR-200 (8×Combo 1G + 4×10G · 1U)', 'ESR200-',
        'ELTEX · Маршрутизаторы ESR', 'router', 'Router/FW',
        [*(_port_spec(f'gi1/0/{i}', 'combo', 1000) for i in range(1, 9)),
         *(_port_spec(f'te1/0/{i}', 'sfp+', 10000) for i in range(1, 5))],
        'Корпоративный маршрутизатор/МЭ: 8×Combo 1G + 4×10G SFP+, 2×PSU, до 10 Гбит/с NAT/FW.',
        rack_units=1, psu_count=2, power_watts=55, switching_gbps=48,
        features=['BGP', 'OSPF', 'VRRP', 'IPsec', 'Firewall', '2×PSU'],
    ),
    'eltex-esr1000': _design(
        'eltex-esr1000', 'eltex', 'ELTEX ESR-1000 (24×1G + 8×10G · 1U)', 'ESR1000-',
        'ELTEX · Маршрутизаторы ESR', 'router', 'Router/FW',
        [*(_port_spec(f'gi1/0/{i}', 'rj45', 1000) for i in range(1, 25)),
         *(_port_spec(f'te1/0/{i}', 'sfp+', 10000) for i in range(1, 9))],
        'Высокопроизводительный шлюз границы/ЦОД: 24×1G + 8×10G SFP+, 2×PSU.',
        rack_units=1, psu_count=2, power_watts=120, switching_gbps=104,
        features=['BGP', 'OSPF', 'VRRP', 'IPsec', 'Firewall', '2×PSU'],
    ),
    'eltex-wep-3ax': _design(
        'eltex-wep-3ax', 'eltex', 'ELTEX WEP-3ax (Wi-Fi 6 · PoE+ 18W)', 'WEP-',
        'ELTEX · Wi-Fi', 'ap', 'Wi-Fi 6',
        [_port_spec('eth0', 'rj45', 2500)],
        'Корпоративная точка доступа Wi-Fi 6 (802.11ax), 2.5G uplink, питание PoE+ (18 Вт).',
        rack_units=0, psu_count=1, power_watts=18, poe_draw=18, switching_gbps=3,
        features=['Wi-Fi 6', '802.11ax', 'PoE+'],
    ),

    # ======================== UBIQUITI UNIFI ========================
    'unifi-udm-pro': _design(
        'unifi-udm-pro', 'unifi', 'UniFi UDM-Pro (2×10G SFP+ + 9×1G · 1U)', 'UDM-Pro-',
        'Ubiquiti UniFi · Шлюзы и Свитчи', 'router', 'Router/FW',
        [_port_spec('WAN1', 'rj45', 1000), _port_spec('WAN2-SFP+', 'sfp+', 10000),
         *(_port_spec(f'Port {i}', 'rj45', 1000) for i in range(1, 9)),
         _port_spec('LAN-SFP+', 'sfp+', 10000)],
        'UniFi Dream Machine Pro: контроллер + шлюз IPS/IDS (3.5 Гбит/с) + 8×1G LAN + 2×10G SFP+.',
        rack_units=1, psu_count=1, power_watts=33, switching_gbps=20,
        features=['UniFi Controller', 'IPS/IDS', 'WireGuard', 'VLAN'],
    ),
    'unifi-udm-se': _design(
        'unifi-udm-se', 'unifi', 'UniFi UDM-SE (2.5G WAN + PoE 180W · 1U)', 'UDM-SE-',
        'Ubiquiti UniFi · Шлюзы и Свитчи', 'router', 'Router/FW',
        [_port_spec('WAN1-2.5G', 'rj45', 2500), _port_spec('WAN2-SFP+', 'sfp+', 10000),
         _port_spec('Port 1', 'rj45', 1000, 'at'), _port_spec('Port 2', 'rj45', 1000, 'at'),
         *(_port_spec(f'Port {i}', 'rj45', 1000, 'af') for i in range(3, 9)),
         _port_spec('LAN-SFP+', 'sfp+', 10000)],
        'UniFi Dream Machine SE: 2.5G WAN + 10G SFP+ WAN/LAN + 8×PoE портов (180 Вт) + 128 ГБ SSD.',
        rack_units=1, psu_count=1, power_watts=50, poe_budget=180, switching_gbps=22,
        features=['UniFi Controller', 'PoE/PoE+', '2.5G WAN'],
    ),
    'unifi-usw-lite-16-poe': _design(
        'unifi-usw-lite-16-poe', 'unifi', 'UniFi USW-Lite-16-PoE (16×1G · 45W)', 'USW-L16-',
        'Ubiquiti UniFi · Шлюзы и Свитчи', 'switch', 'L2',
        [*(_port_spec(f'Port {i}', 'rj45', 1000, 'at') for i in range(1, 9)),
         *(_port_spec(f'Port {i}', 'rj45', 1000) for i in range(9, 17))],
        'Компактный коммутатор 16×1G (порты 1–8 с PoE+, общий бюджет 45 Вт).',
        rack_units=0, psu_count=1, power_watts=15, poe_budget=45, switching_gbps=32,
        features=['VLAN', 'PoE+'],
    ),
    'unifi-usw-pro-24-poe': _design(
        'unifi-usw-pro-24-poe', 'unifi', 'UniFi USW-Pro-24-PoE (400W + 2×10G · 1U)', 'USW-24P-',
        'Ubiquiti UniFi · Шлюзы и Свитчи', 'switch', 'L3',
        [*(_port_spec(f'Port {i}', 'rj45', 1000, 'at') for i in range(1, 17)),
         *(_port_spec(f'Port {i}', 'rj45', 1000, 'bt') for i in range(17, 25)),
         _port_spec('SFP+ 1', 'sfp+', 10000), _port_spec('SFP+ 2', 'sfp+', 10000)],
        '24×1G (16×PoE+ + 8×PoE++ bt, бюджет 400 Вт) + 2×10G SFP+, L3 маршрутизация.',
        rack_units=1, psu_count=1, power_watts=50, poe_budget=400, switching_gbps=88,
        features=['L3', 'VLAN', 'PoE++', 'LACP'],
    ),
    'unifi-usw-pro-48-poe': _design(
        'unifi-usw-pro-48-poe', 'unifi', 'UniFi USW-Pro-48-PoE (600W + 4×10G · 1U)', 'USW-48P-',
        'Ubiquiti UniFi · Шлюзы и Свитчи', 'switch', 'L3',
        [*(_port_spec(f'Port {i}', 'rj45', 1000, 'at') for i in range(1, 41)),
         *(_port_spec(f'Port {i}', 'rj45', 1000, 'bt') for i in range(41, 49)),
         *(_port_spec(f'SFP+ {i}', 'sfp+', 10000) for i in range(1, 5))],
        '48×1G (40×PoE+ + 8×PoE++ bt, бюджет 600 Вт) + 4×10G SFP+.',
        rack_units=1, psu_count=1, power_watts=65, poe_budget=600, switching_gbps=176,
        features=['L3', 'VLAN', 'PoE++', 'LACP'],
    ),
    'unifi-usw-aggregation': _design(
        'unifi-usw-aggregation', 'unifi', 'UniFi USW-Aggregation (8×10G SFP+ · 1U)', 'USW-AGG-',
        'Ubiquiti UniFi · Шлюзы и Свитчи', 'switch', 'L2',
        [_port_spec(f'SFP+ {i}', 'sfp+', 10000) for i in range(1, 9)],
        'Коммутатор агрегации L2: 8×10G SFP+, бесшумный, 160 Гбит/с.',
        rack_units=1, psu_count=1, power_watts=30, switching_gbps=160,
        features=['VLAN', 'LACP', 'RSTP'],
    ),
    'unifi-usw-pro-aggregation': _design(
        'unifi-usw-pro-aggregation', 'unifi', 'UniFi USW-Pro-Agg (28×10G + 4×25G)', 'USW-PAGG-',
        'Ubiquiti UniFi · Шлюзы и Свитчи', 'switch', 'L3',
        [*(_port_spec(f'SFP+ {i}', 'sfp+', 10000) for i in range(1, 29)),
         *(_port_spec(f'SFP28 {i}', 'sfp28', 25000) for i in range(1, 5))],
        'Ядро L3 UniFi: 28×10G SFP+ + 4×25G SFP28, 760 Гбит/с.',
        rack_units=1, psu_count=2, power_watts=100, switching_gbps=760,
        features=['L3', 'VLAN', 'LACP', '25G'],
    ),
    'unifi-u6-pro': _design(
        'unifi-u6-pro', 'unifi', 'UniFi U6-Pro (Wi-Fi 6 · PoE 13W)', 'U6-Pro-',
        'Ubiquiti UniFi · Wi-Fi', 'ap', 'Wi-Fi 6',
        [_port_spec('eth0', 'rj45', 1000)],
        'Точка доступа Wi-Fi 6 (5.3 Гбит/с суммарно), порт 1G PoE/PoE+ (13 Вт).',
        rack_units=0, psu_count=1, power_watts=13, poe_draw=13, switching_gbps=5,
        features=['Wi-Fi 6', 'PoE'],
    ),
    'unifi-u7-pro': _design(
        'unifi-u7-pro', 'unifi', 'UniFi U7-Pro (Wi-Fi 7 · 2.5G · PoE+ 21W)', 'U7-Pro-',
        'Ubiquiti UniFi · Wi-Fi', 'ap', 'Wi-Fi 7',
        [_port_spec('eth0-2.5G', 'rj45', 2500)],
        'Трёхдиапазонная точка доступа Wi-Fi 7 (6 ГГц), порт 2.5G RJ45, требует PoE+ (21 Вт).',
        rack_units=0, psu_count=1, power_watts=21, poe_draw=21, switching_gbps=9,
        features=['Wi-Fi 7', '2.5G', 'PoE+'],
    ),
    'unifi-uap-ac-lr': _design(
        'unifi-uap-ac-lr', 'unifi', 'UniFi UAP-AC-LR (Wi-Fi 5 · 1G PoE)', 'UAP-AC-',
        'Ubiquiti UniFi · Wi-Fi', 'ap', 'Wi-Fi 5',
        [_port_spec('eth0', 'rj45', 1000)],
        'Двухдиапазонная потолочная точка доступа Ubiquiti UniFi AC Long-Range (1×1G PoE 24V/802.3af).',
        rack_units=0, psu_count=1, power_watts=9, poe_draw=9, switching_gbps=2,
        features=['Wi-Fi 5', 'PoE'],
    ),
    'unifi-uap-ac-pro': _design(
        'unifi-uap-ac-pro', 'unifi', 'UniFi UAP-AC-Pro (Wi-Fi 5 · 2×1G PoE)', 'UAP-PRO-',
        'Ubiquiti UniFi · Wi-Fi', 'ap', 'Wi-Fi 5',
        [_port_spec('eth0', 'rj45', 1000), _port_spec('eth1', 'rj45', 1000)],
        'Двухдиапазонная точка доступа Ubiquiti UniFi AC Pro Gen2 (3×3 MIMO, Main + Secondary 1G RJ45, 802.3af/at).',
        rack_units=0, psu_count=1, power_watts=9, poe_draw=9, switching_gbps=3,
        features=['Wi-Fi 5', '3×3 MIMO', '2×1G', 'PoE'],
    ),

    # ======================== TP-LINK OMADA / JETSTREAM ========================
    'tplink-er605': _design(
        'tplink-er605', 'tplink', 'TP-Link Omada ER605 (5×1G Multi-WAN)', 'ER605-',
        'TP-Link Omada · Шлюзы и Свитчи', 'router', 'Router/FW',
        [_port_spec('WAN1', 'rj45', 1000), *(_port_spec(f'WAN/LAN{i}', 'rj45', 1000) for i in range(2, 5)),
         _port_spec('LAN5', 'rj45', 1000)],
        'Компактный Multi-WAN VPN-маршрутизатор Omada: 5×1G, IPSec/OpenVPN/WireGuard.',
        rack_units=0, psu_count=1, power_watts=8, switching_gbps=5,
        features=['Omada', 'Multi-WAN', 'VPN', 'VLAN'],
    ),
    'tplink-er8411': _design(
        'tplink-er8411', 'tplink', 'TP-Link Omada ER8411 (2×10G + 9×1G · 1U)', 'ER8411-',
        'TP-Link Omada · Шлюзы и Свитчи', 'router', 'Router/FW',
        [_port_spec('SFP+ WAN1', 'sfp+', 10000), _port_spec('SFP+ WAN/LAN2', 'sfp+', 10000),
         _port_spec('SFP WAN/LAN3', 'sfp', 1000),
         *(_port_spec(f'GE{i}', 'rj45', 1000) for i in range(4, 12))],
        'Флагманский VPN-шлюз Omada: 2×10G SFP+ + 1×1G SFP + 8×1G RJ45, 2×PSU.',
        rack_units=1, psu_count=2, power_watts=22, switching_gbps=36,
        features=['Omada', '10G', 'BGP/OSPF', '2×PSU'],
    ),
    'tplink-sg3428x': _design(
        'tplink-sg3428x', 'tplink', 'TP-Link SG3428X (24×1G + 4×10G SFP+ · 1U)', 'SG3428X-',
        'TP-Link Omada · Шлюзы и Свитчи', 'switch', 'L2+',
        [*(_port_spec(f'Gi1/0/{i}', 'rj45', 1000) for i in range(1, 25)),
         *(_port_spec(f'Te1/0/{i}', 'sfp+', 10000) for i in range(25, 29))],
        'JetStream L2+ управляемый коммутатор: 24×1G RJ45 + 4×10G SFP+, 128 Гбит/с.',
        rack_units=1, psu_count=1, power_watts=24, switching_gbps=128,
        features=['Omada', 'VLAN', 'LACP', 'Static Routing'],
    ),
    'tplink-sg3428xmp': _design(
        'tplink-sg3428xmp', 'tplink', 'TP-Link SG3428XMP (24×PoE+ 384W + 4×10G)', 'SG3428XMP-',
        'TP-Link Omada · Шлюзы и Свитчи', 'switch', 'L2+',
        [*(_port_spec(f'Gi1/0/{i}', 'rj45', 1000, 'at') for i in range(1, 25)),
         *(_port_spec(f'Te1/0/{i}', 'sfp+', 10000) for i in range(25, 29))],
        'JetStream PoE+ коммутатор: 24×1G PoE+ (бюджет 384 Вт) + 4×10G SFP+.',
        rack_units=1, psu_count=1, power_watts=35, poe_budget=384, switching_gbps=128,
        features=['Omada', 'PoE+', 'VLAN', 'LACP'],
    ),
    'tplink-sx3008f': _design(
        'tplink-sx3008f', 'tplink', 'TP-Link SX3008F (8×10G SFP+ · 1U)', 'SX3008F-',
        'TP-Link Omada · Шлюзы и Свитчи', 'switch', 'L2+',
        [_port_spec(f'Te1/0/{i}', 'sfp+', 10000) for i in range(1, 9)],
        'Оптический коммутатор агрегации L2+: 8×10G SFP+, 160 Гбит/с.',
        rack_units=1, psu_count=1, power_watts=16, switching_gbps=160,
        features=['Omada', '10G', 'VLAN', 'LACP'],
    ),
    'tplink-eap670': _design(
        'tplink-eap670', 'tplink', 'TP-Link EAP670 (Wi-Fi 6 · 2.5G · PoE+ 20W)', 'EAP670-',
        'TP-Link Omada · Wi-Fi', 'ap', 'Wi-Fi 6',
        [_port_spec('ETH-2.5G', 'rj45', 2500)],
        'Точка доступа Omada AX5400 с портом 2.5G RJ45, питание PoE+ 802.3at (20 Вт).',
        rack_units=0, psu_count=1, power_watts=20, poe_draw=20, switching_gbps=5,
        features=['Omada', 'Wi-Fi 6', '2.5G', 'PoE+'],
    ),

    # ======================== INFRA / L1 / SERVERS / UPS ========================
    'infra-patch-24': _design(
        'infra-patch-24', 'infra', 'Патч-панель Cat6A 24p (1U)', 'PP-',
        'СКС · Серверы · ИБП', 'patch-panel', 'L1',
        [_port_spec(f'P{i}', 'rj45', 10000) for i in range(1, 25)],
        'Пассивная патч-панель 24×RJ45 Cat6A (1U). Транзит L1 для кабельного журнала.',
        rack_units=1, psu_count=0, power_watts=0, switching_gbps=0,
        features=['L1-Транзит', 'Cat6A'],
    ),
    'infra-odf-24': _design(
        'infra-odf-24', 'infra', 'Оптический кросс ODF 24×LC (1U)', 'ODF-',
        'СКС · Серверы · ИБП', 'patch-panel', 'L1',
        [_port_spec(f'LC-{i}', 'sfp+', 25000) for i in range(1, 25)],
        'Оптический распределительный кросс 24×LC OS2/OM4 (1U) для магистральной оптики.',
        rack_units=1, psu_count=0, power_watts=0, switching_gbps=0,
        features=['L1-Транзит', 'OS2/OM4'],
    ),
    'infra-server-1u': _design(
        'infra-server-1u', 'infra', 'Сервер 1U (IPMI + 2×1G + 2×25G)', 'SRV-',
        'СКС · Серверы · ИБП', 'server', 'Server',
        [_port_spec('IPMI', 'rj45', 1000), _port_spec('eno1', 'rj45', 1000),
         _port_spec('eno2', 'rj45', 1000), _port_spec('ens1f0', 'sfp28', 25000),
         _port_spec('ens1f1', 'sfp28', 25000)],
        'Стоечный сервер 1U (2×PSU, 350 Вт): выделенный IPMI + 2×1G + 2×25G SFP28 для LACP/резерва.',
        rack_units=1, psu_count=2, power_watts=350, switching_gbps=52,
        features=['IPMI', 'LACP', '2×PSU'],
    ),
    'infra-nas-2u': _design(
        'infra-nas-2u', 'infra', 'СХД / NAS 2U (2×1G + 2×10G)', 'NAS-',
        'СКС · Серверы · ИБП', 'server', 'Storage',
        [_port_spec('eth0', 'rj45', 1000), _port_spec('eth1', 'rj45', 1000),
         _port_spec('sfp+0', 'sfp+', 10000), _port_spec('sfp+1', 'sfp+', 10000)],
        'Система хранения данных 2U (2×PSU, 250 Вт): 2×1G + 2×10G SFP+.',
        rack_units=2, psu_count=2, power_watts=250, switching_gbps=22,
        features=['Storage', 'LACP', '2×PSU'],
    ),
    'infra-ups-3000': _design(
        'infra-ups-3000', 'infra', 'ИБП Online 3000VA / 2700W (2U)', 'UPS-',
        'СКС · Серверы · ИБП', 'ups', 'Power',
        [_port_spec('NMC-1G', 'rj45', 1000)],
        'Источник бесперебойного питания 3000ВА (2700 Вт) с сетевой картой SNMP (2U).',
        rack_units=2, psu_count=1, power_watts=-2700, switching_gbps=1,
        features=['SNMP', '2700W Запас'],
    ),
    'infra-ipcam-poe': _design(
        'infra-ipcam-poe', 'infra', 'IP-Камера 4K (PoE 12W)', 'CAM-',
        'СКС · Серверы · ИБП', 'camera', 'PoE Client',
        [_port_spec('eth0', 'rj45', 1000)],
        'Уличная/купольная IP-камера видеонаблюдения с питанием PoE 802.3af (12 Вт).',
        rack_units=0, psu_count=1, power_watts=12, poe_draw=12, switching_gbps=1,
        features=['RTSP/ONVIF', 'PoE 12W'],
    ),
}
