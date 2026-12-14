"""Official MikroTik RouterOS v7 Wi-Fi & CAPsMAN (/interface/wifi) helper & presets."""

import re
import urllib.error


def _rest_req(rest_call, slot, user, pw, method, path, body=None):
    try:
        return rest_call(slot, user, pw, method, path, None, body)
    except RuntimeError as exc:
        # RouterOS HTTP 400/404 for unsupported legacy package or unconfigured section
        return {'_error': str(exc)}


def get_wifi_state(rest_call, slot, user, pw):
    """Read full official /interface/wifi/* tree + legacy /caps-man status if present."""
    errors = {}

    def safe_get(menu, fallback):
        try:
            res = _rest_req(rest_call, slot, user, pw, 'GET', menu)
        except (OSError, ValueError):
            res = {'_error': 'connection'}
        if isinstance(res, dict) and '_error' in res:
            code = re.search(r'HTTP (\d{3})', str(res['_error']))
            if menu == 'caps-man/manager' and code and code[1] in ('400', '404'):
                return None  # Legacy package absent on modern RouterOS.
            errors[menu] = f'HTTP {code[1]}' if code else 'Ошибка чтения RouterOS'
            return fallback
        if isinstance(fallback, dict) and isinstance(res, list):
            res = res[0] if res else {}
        if fallback is not None and not isinstance(res, type(fallback)):
            errors[menu] = 'Неожиданный формат ответа'
            return fallback
        return res

    capsman = safe_get('interface/wifi/capsman', {})
    cap = safe_get('interface/wifi/cap', {})
    security = safe_get('interface/wifi/security', [])
    channel = safe_get('interface/wifi/channel', [])
    datapath = safe_get('interface/wifi/datapath', [])
    configuration = safe_get('interface/wifi/configuration', [])
    provisioning = safe_get('interface/wifi/provisioning', [])
    remote_cap = safe_get('interface/wifi/capsman/remote-cap', [])
    radios = safe_get('interface/wifi', [])
    registrations = safe_get('interface/wifi/registration-table', [])
    bridges = safe_get('interface/bridge', [])
    vlans = safe_get('interface/vlan', [])
    legacy_capsman = safe_get('caps-man/manager', None)
    has_legacy = legacy_capsman is not None

    return {
        'errors': errors,
        'capsman': capsman if isinstance(capsman, dict) else {},
        'cap': cap if isinstance(cap, dict) else {},
        'security': security if isinstance(security, list) else [],
        'channel': channel if isinstance(channel, list) else [],
        'datapath': datapath if isinstance(datapath, list) else [],
        'configuration': configuration if isinstance(configuration, list) else [],
        'provisioning': provisioning if isinstance(provisioning, list) else [],
        'remoteCap': remote_cap if isinstance(remote_cap, list) else [],
        'radios': radios if isinstance(radios, list) else [],
        'registrations': registrations if isinstance(registrations, list) else [],
        'bridges': [b.get('name') for b in bridges if isinstance(b, dict) and b.get('name')] if isinstance(bridges, list) else [],
        'vlans': [
            {'name': v.get('name'), 'vlanId': v.get('vlan-id'), 'interface': v.get('interface')}
            for v in vlans if isinstance(v, dict)
        ] if isinstance(vlans, list) else [],
        'hasLegacyWireless': has_legacy,
        'legacyCapsman': legacy_capsman if has_legacy and isinstance(legacy_capsman, dict) else None,
    }


def _ensure_bridge(rest_call, slot, user, pw, bridge_name):
    existing = _rest_req(rest_call, slot, user, pw, 'GET', 'interface/bridge')
    if isinstance(existing, list) and any(isinstance(b, dict) and b.get('name') == bridge_name for b in existing):
        return
    rest_call(slot, user, pw, 'PUT', 'interface/bridge', None, {
        'name': bridge_name,
        'vlan-filtering': 'yes',
    })


def _upsert_by_name(rest_call, slot, user, pw, menu, name, fields):
    existing = _rest_req(rest_call, slot, user, pw, 'GET', menu)
    payload = {'name': name, **fields}
    if isinstance(existing, list):
        for item in existing:
            if isinstance(item, dict) and item.get('name') == name and item.get('.id'):
                return rest_call(slot, user, pw, 'PATCH', f"{menu}/{item['.id']}", None, fields)
    return rest_call(slot, user, pw, 'PUT', menu, None, payload)


def apply_wifi_action(rest_call, slot, user, pw, data):
    """Apply an official /interface/wifi/* mutation or preset."""
    action = (data.get('action') or '').strip()

    if action == 'set_capsman':
        fields = {}
        for key in ('enabled', 'interfaces', 'ca-certificate', 'certificate',
                    'require-peer-certificate', 'upgrade-policy', 'package-path'):
            if key in data and data[key] != '':
                fields[key] = data[key]
        if not fields:
            raise ValueError('Укажите параметры CAPsMAN')
        rest_call(slot, user, pw, 'POST', 'interface/wifi/capsman/set', None, fields)
        return {'ok': True}

    if action == 'set_cap':
        fields = {}
        for key in ('enabled', 'caps-man-addresses', 'discovery-interfaces',
                    'slaves-static', 'certificate', 'lock-to-caps-man'):
            if key in data and data[key] != '':
                fields[key] = data[key]
        if not fields:
            raise ValueError('Укажите параметры CAP-клиента')
        rest_call(slot, user, pw, 'POST', 'interface/wifi/cap/set', None, fields)
        return {'ok': True}

    if action in ('add_security', 'add_channel', 'add_datapath', 'add_configuration'):
        menu_map = {
            'add_security': 'interface/wifi/security',
            'add_channel': 'interface/wifi/channel',
            'add_datapath': 'interface/wifi/datapath',
            'add_configuration': 'interface/wifi/configuration',
        }
        fields = {k: str(v) for k, v in (data.get('params') or {}).items() if v not in ('', None)}
        name = fields.pop('name', '').strip()
        if not name:
            raise ValueError('Укажите name профиля')
        if action == 'add_datapath' and fields.get('bridge'):
            _ensure_bridge(rest_call, slot, user, pw, fields['bridge'])
        _upsert_by_name(rest_call, slot, user, pw, menu_map[action], name, fields)
        return {'ok': True}

    if action == 'add_provisioning':
        fields = {k: str(v) for k, v in (data.get('params') or {}).items() if v not in ('', None)}
        if 'action' not in fields:
            fields['action'] = 'create-dynamic-enabled'
        rest_call(slot, user, pw, 'PUT', 'interface/wifi/provisioning', None, fields)
        return {'ok': True}

    if action == 'remove_item':
        menu = data.get('menu', '')
        item_id = data.get('id', '')
        allowed = (
            'interface/wifi/security', 'interface/wifi/channel', 'interface/wifi/datapath',
            'interface/wifi/configuration', 'interface/wifi/provisioning',
        )
        if menu not in allowed or not item_id:
            raise ValueError('Укажите допустимое меню и .id элемента')
        rest_call(slot, user, pw, 'DELETE', f'{menu}/{item_id}', None, None)
        return {'ok': True}

    if action == 'preset_enterprise_wifi':
        # Official RouterOS v7 CAPsMAN setup for Enterprise Staff/Guest + Skvoznoy Wi-Fi (VLAN 911/912)
        bridge = str(data.get('bridge') or 'bridge')
        country = str(data.get('country') or 'Russia')
        passphrase = str(data.get('passphrase') or 'CorpWiFi2026!')
        vlan_staff = str(data.get('vlanStaff') or '911')
        vlan_guest = str(data.get('vlanGuest') or '912')
        _ensure_bridge(rest_call, slot, user, pw, bridge)

        _upsert_by_name(rest_call, slot, user, pw, 'interface/wifi/security', 'sec-corp-ft', {
            'authentication-types': 'wpa2-psk,wpa3-psk',
            'passphrase': passphrase,
            'ft': 'yes',
            'ft-over-ds': 'yes',
        })
        _upsert_by_name(rest_call, slot, user, pw, 'interface/wifi/security', 'sec-guest', {
            'authentication-types': 'wpa2-psk',
            'passphrase': 'GuestWiFi2026!',
        })
        _upsert_by_name(rest_call, slot, user, pw, 'interface/wifi/channel', 'ch-5g-ax', {
            'band': '5ghz-ax',
            'width': '20/40/80mhz',
            'skip-dfs-channels': '10min-cac',
        })
        _upsert_by_name(rest_call, slot, user, pw, 'interface/wifi/channel', 'ch-2g-ax', {
            'band': '2ghz-ax',
            'width': '20mhz',
        })
        _upsert_by_name(rest_call, slot, user, pw, 'interface/wifi/datapath', 'dp-wifi-staff', {
            'bridge': bridge,
            'vlan-id': vlan_staff,
            'client-isolation': 'no',
        })
        _upsert_by_name(rest_call, slot, user, pw, 'interface/wifi/datapath', 'dp-wifi-guest', {
            'bridge': bridge,
            'vlan-id': vlan_guest,
            'client-isolation': 'yes',
        })
        _upsert_by_name(rest_call, slot, user, pw, 'interface/wifi/configuration', 'cfg-corp-5g', {
            'mode': 'ap',
            'ssid': 'CORP-WiFi',
            'country': country,
            'security': 'sec-corp-ft',
            'channel': 'ch-5g-ax',
            'datapath': 'dp-wifi-staff',
        })
        _upsert_by_name(rest_call, slot, user, pw, 'interface/wifi/configuration', 'cfg-corp-2g', {
            'mode': 'ap',
            'ssid': 'CORP-WiFi',
            'country': country,
            'security': 'sec-corp-ft',
            'channel': 'ch-2g-ax',
            'datapath': 'dp-wifi-staff',
        })
        _upsert_by_name(rest_call, slot, user, pw, 'interface/wifi/configuration', 'cfg-guest', {
            'mode': 'ap',
            'ssid': 'CORP-Guest',
            'country': country,
            'security': 'sec-guest',
            'datapath': 'dp-wifi-guest',
        })

        existing_prov = _rest_req(rest_call, slot, user, pw, 'GET', 'interface/wifi/provisioning')
        has_5g = any(isinstance(p, dict) and p.get('master-configuration') == 'cfg-corp-5g' for p in (existing_prov if isinstance(existing_prov, list) else []))
        has_2g = any(isinstance(p, dict) and p.get('master-configuration') == 'cfg-corp-2g' for p in (existing_prov if isinstance(existing_prov, list) else []))
        if not has_5g:
            rest_call(slot, user, pw, 'PUT', 'interface/wifi/provisioning', None, {
                'action': 'create-dynamic-enabled',
                'supported-bands': '5ghz-ax',
                'master-configuration': 'cfg-corp-5g',
                'slave-configurations': 'cfg-guest',
                'name-format': '%I-5G',
            })
        if not has_2g:
            rest_call(slot, user, pw, 'PUT', 'interface/wifi/provisioning', None, {
                'action': 'create-dynamic-enabled',
                'supported-bands': '2ghz-ax',
                'master-configuration': 'cfg-corp-2g',
                'slave-configurations': 'cfg-guest',
                'name-format': '%I-2G',
            })
        rest_call(slot, user, pw, 'POST', 'interface/wifi/capsman/set', None, {
            'enabled': 'yes',
            'ca-certificate': 'auto',
            'certificate': 'auto',
            'require-peer-certificate': 'no',
            'interfaces': bridge,
        })
        return {'ok': True, 'preset': 'enterprise-wifi'}

    raise ValueError(f'Неизвестное действие Wi-Fi/CAPsMAN: {action}')
