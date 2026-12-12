"""Adapt physical MikroTik RouterOS .rsc configs for QEMU CHR preserving model port names."""

import re


_CYR_MAP = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'е': 'e', 'ё': 'yo', 'ж': 'zh', 'з': 'z',
    'и': 'i', 'й': 'y', 'к': 'k', 'л': 'l', 'м': 'm', 'н': 'n', 'о': 'o', 'п': 'p', 'р': 'r',
    'с': 's', 'т': 't', 'у': 'u', 'ф': 'f', 'х': 'kh', 'ц': 'ts', 'ч': 'ch', 'ш': 'sh',
    'щ': 'shch', 'ъ': '', 'ы': 'y', 'ь': '', 'э': 'e', 'ю': 'yu', 'я': 'ya',
    'А': 'A', 'Б': 'B', 'В': 'V', 'Г': 'G', 'Д': 'D', 'Е': 'E', 'Ё': 'Yo', 'Ж': 'Zh', 'З': 'Z',
    'И': 'I', 'Й': 'Y', 'К': 'K', 'Л': 'L', 'М': 'M', 'Н': 'N', 'О': 'O', 'П': 'P', 'Р': 'R',
    'С': 'S', 'Т': 'T', 'У': 'U', 'Ф': 'F', 'Х': 'Kh', 'Ц': 'Ts', 'Ч': 'Ch', 'Ш': 'Sh',
    'Щ': 'Shch', 'Ъ': '', 'Ы': 'Y', 'Ь': '', 'Э': 'E', 'Ю': 'Yu', 'Я': 'Ya',
    '—': '-', '–': '-', '«': '"', '»': '"', '…': '...', '№': 'No',
}


def to_ascii(text):
    out = []
    for ch in text:
        if ord(ch) < 128:
            out.append(ch)
        elif ch in _CYR_MAP:
            out.append(_CYR_MAP[ch])
        else:
            out.append('_')
    return ''.join(out)


def adapt_rsc_for_chr(source, ports=8):
    """Transform hardware CRS510/CRS326/CCR1036 scripts for QEMU CHR keeping real model port names."""
    if '# CHR-NATIVE' in source:
        return source
    lines = source.replace('\r\n', '\n').replace('\r', '\n').splitlines()
    out = []
    skip_block = False
    is_ccr1036 = 'CCR1036' in source and 'vlan1099' in source
    is_crs510 = 'CRS510-' in source
    is_crs326 = 'CRS326-' in source
    has_lan_mgmt = False

    if is_ccr1036:
        out.append('/interface list')
        for lst in ('Lan', 'Lan_input', 'Access', 'Wan'):
            out.append(f':if ([:len [find where name="{lst}"]] = 0) do={{ add name={lst} }}')

    i = 0
    while i < len(lines):
        s = lines[i].strip()
        i += 1

        if not s or s.startswith('#'):
            continue

        # Skip hardware switch ASIC ACL block (switch1 does not exist on CHR)
        if s.startswith('/interface ethernet switch'):
            if 'switch rule' in s:
                skip_block = True
            continue

        if skip_block:
            if s.startswith('/'):
                skip_block = False
            else:
                continue

        if ':delay ' in s or 'routerboard settings' in s:
            continue
        # Skip QSFP breakout sub-channels (x-2, x-3, x-4) that do not exist as separate NICs
        if re.search(r'default-name=(?:qsfp28-|qsfpplus)[12]-[234]', s):
            continue
        if 'mlag-peer-port' in s:
            continue

        # On CHR, configure_ports assigns real model names to `name=`, while `default-name` remains `etherN`
        s = s.replace('default-name=', 'name=')

        # CRS326 in CHR supports max 26 data ports (ether1 + 2x QSFP+ + 23x SFP+) alongside lab-mgmt
        if is_crs326 and ports < 27 and ':for i from=1 to=24 do={' in s:
            s = s.replace('from=1 to=24', f'from=1 to={max(1, ports - 3)}')

        # On CCR1036, wire direct dual-homing to CRS520-R1:sfp28-4 and CRS520-R2:sfp28-4
        if is_ccr1036 and ('name="bond-crs520"' in s or 'name=bond-crs520' in s):
            s = re.sub(
                r'mode=802\.3ad(?:\s+lacp-mode=active)?(?:\s+lacp-rate=\S+)?(?:\s+transmit-hash-policy=\S+)?',
                'mode=active-backup link-monitoring=mii mii-interval=100ms',
                s,
            )
            if ports >= 10:
                s = s.replace('slaves=ether4', 'slaves=sfp-sfpplus1,sfp-sfpplus2 primary=sfp-sfpplus1')

        # On CRS510/CRS326 without MLAG on CHR CRS520 pair, bond-core uses active-backup across R1/R2
        if any(tok in s for tok in ('name="bond-core"', 'name=bond-core')):
            s = re.sub(
                r'mode=802\.3ad(?:\s+lacp-mode=active)?(?:\s+lacp-rate=\S+)?(?:\s+transmit-hash-policy=\S+)?',
                'mode=active-backup link-monitoring=mii mii-interval=100ms',
                s,
            )
            if 'slaves=qsfp28-1-1,qsfp28-2-1' in s:
                s = s.replace('slaves=qsfp28-1-1,qsfp28-2-1', 'slaves=qsfp28-1-1,qsfp28-2-1 primary=qsfp28-1-1')
            elif 'slaves=qsfpplus1-1,qsfpplus2-1' in s:
                s = s.replace('slaves=qsfpplus1-1,qsfpplus2-1', 'slaves=qsfpplus1-1,qsfpplus2-1 primary=qsfpplus1-1')

        # Avoid bridge auto-mac picking bond-core slave MAC when access ports have no link
        if is_crs510 and ('/interface bridge add name=bridge' in s or '/interface bridge set [find where name="bridge"]' in s) and 'auto-mac=yes' in s:
            s = s.replace('auto-mac=yes', 'admin-mac=[/interface ethernet get [find where name="sfp28-1"] orig-mac-address] auto-mac=no')

        # Strip unsupported hardware transceiver / ASIC / jumbo flags on virtio CHR
        s = re.sub(r'\s+auto-negotiation=(?:yes|no)', '', s)
        s = re.sub(r'\s+speed=100G-baseSR4-LR4', '', s)
        s = re.sub(r'\s+fec-mode=fec91', '', s)
        s = re.sub(r'\s+l2mtu=\d+', '', s)
        s = s.replace('mtu=9000', 'mtu=1500')
        s = re.sub(r'\s+mlag-id=\d+', '', s)
        s = s.replace('fast-forward=no ', '')

        # Keep lab-mgmt allowed in /ip service
        if s.startswith('set ') and 'available-from="' in s:
            s = s.replace('available-from="', 'available-from="10.77.0.2/32,')

        # Ensure lab-mgmt stays in LAN & MGMT before firewall rules
        if s == '/ip firewall filter' and has_lan_mgmt:
            out.append('/interface list member')
            out.append(':if ([:len [find where interface="lab-mgmt" and list="LAN"]] = 0) do={ add interface=lab-mgmt list=LAN comment="MikroTik Lab Management" }')
            out.append(':if ([:len [find where interface="lab-mgmt" and list="MGMT"]] = 0) do={ add interface=lab-mgmt list=MGMT comment="MikroTik Lab Management" }')
            has_lan_mgmt = False
        if 'list="LAN"' in s or 'list=LAN' in s:
            has_lan_mgmt = True

        # Drop empty ethernet set lines if all hardware flags were stripped
        if re.fullmatch(r'set \[\s*find\s+name=[^\]]+\s*\]', s):
            continue
        if re.fullmatch(r':for i from=\d+ to=\d+ do=\{\s*(?:/interface ethernet )?set \[\s*find\s+name=\([^\)]+\)\s*\]\s*\}', s):
            continue

        out.append(to_ascii(s))

    if has_lan_mgmt:
        out.append('/interface list member')
        out.append(':if ([:len [find where interface="lab-mgmt" and list="LAN"]] = 0) do={ add interface=lab-mgmt list=LAN comment="MikroTik Lab Management" }')
        out.append(':if ([:len [find where interface="lab-mgmt" and list="MGMT"]] = 0) do={ add interface=lab-mgmt list=MGMT comment="MikroTik Lab Management" }')
    if is_crs510 or is_crs326:
        out.append(':if ([:len [/interface bonding find where name="bond-core"]] > 0) do={ /interface bonding disable [find where name="bond-core"]; :delay 1s; /interface bonding enable [find where name="bond-core"] }')
    elif is_ccr1036:
        out.append('/interface list member')
        out.append(':if ([:len [find where interface="lab-mgmt" and list="Access"]] = 0) do={ add interface=lab-mgmt list=Access comment="MikroTik Lab Management" }')
        out.append(':if ([:len [find where interface="lab-mgmt" and list="Lan"]] = 0) do={ add interface=lab-mgmt list=Lan comment="MikroTik Lab Management" }')

    return '\n'.join(out) + '\n'
