"""Physical rack inventory and atomic rack placement operations.

Racks use the topology's groups for their identity while keeping physical
membership on nodes.  The helpers in this module never mutate their input
graph.  Callers persist the returned graph after a successful operation.
"""

from copy import deepcopy
import math
import re
import secrets
import unicodedata


MAX_COORD = 16384
MAX_GROUPS = 64
MAX_RACK_UNITS = 60
RACK_NAME = re.compile(r'^(?:шкаф|стойка)\b', re.IGNORECASE)
METADATA_FIELDS = ('location', 'depthMm', 'powerBudgetW', 'comment')


def is_rack(group):
    """Return whether a topology group represents a physical rack.

    Groups created by older versions did not persist ``kind``.  Their
    ``rackUnits`` field or a name beginning with ``Шкаф``/``Стойка`` is the
    compatibility signal.  Explicit logical submaps and buildings remain
    logical groups even when they have an old capacity field.
    """
    if not isinstance(group, dict):
        return False
    kind = group.get('kind')
    return kind == 'rack' or (kind is None and (
        'rackUnits' in group or RACK_NAME.match(str(group.get('name', '')).strip()) is not None
    ))


def _capacity(group):
    value = group.get('rackUnits', 42)
    return value if type(value) is int and 1 <= value <= MAX_RACK_UNITS else 42


def _metadata(group):
    return {
        'location': group.get('location') or '',
        'depthMm': group.get('depthMm'),
        'powerBudgetW': group.get('powerBudgetW'),
    }


def _profile(node):
    # Import lazily because design_engine uses rack_inventory for its DRC.
    from design_engine import resolve_model_profile
    profile = resolve_model_profile(node)
    return profile, profile.get('hardware') or {}


def _node_info(node):
    profile, hardware = _profile(node)
    default_height = hardware.get('rackUnits', 0)
    override = node.get('rackHeight')
    height = override if type(override) is int and 1 <= override <= MAX_RACK_UNITS else default_height
    power = node.get('powerWatts', hardware.get('powerWatts', 0))
    try:
        power = round(float(power or 0), 1)
    except (TypeError, ValueError, OverflowError):
        power = 0.0
    if not math.isfinite(power):
        power = 0.0
    model = node.get('model') or profile.get('id') or node.get('kind', 'device')
    return {
        'nodeId': node.get('id'),
        'name': node.get('name', f"Node {node.get('id', '?')}"),
        'model': model,
        'kind': node.get('kind', 'router'),
        'height': height if type(height) is int and height >= 0 else 0,
        'rackHeight': override,
        'role': hardware.get('role'),
        'powerW': power,
    }


def _rack_membership(node, rack_ids):
    if 'rackId' in node:
        explicit = node['rackId']
        if explicit is None:
            return None, 'explicit-none'
        return (explicit, 'rackId') if isinstance(explicit, str) and explicit in rack_ids else (None, 'missing-rack')
    gid = node.get('groupId')
    if isinstance(gid, str) and gid in rack_ids:
        return gid, 'legacy-group'
    return None, 'none'


def _conflict(code, node_ids, units=None):
    item = {'code': code, 'nodeIds': sorted(set(node_ids))}
    if units:
        item['units'] = sorted(set(units))
    return item


def rack_inventory(graph):
    """Return a normalized, serializable physical inventory for ``graph``."""
    racks = {g['id']: g for g in graph.get('groups', []) if is_rack(g) and isinstance(g.get('id'), str)}
    nodes = [n for n in graph.get('nodes', []) if isinstance(n, dict) and type(n.get('id')) is int]
    rack_rows = {}
    for rid, group in racks.items():
        cap = _capacity(group)
        meta = _metadata(group)
        rack_rows[rid] = {
            'id': rid, 'name': str(group.get('name') or rid), 'kind': 'rack',
            'rackUnits': cap, 'comment': group.get('comment') or '', **meta,
            'usedUnits': 0, 'freeUnits': cap, 'heightUsedUnits': 0,
            'powerUsedW': 0.0, 'upsW': 0.0, 'powerOverageW': 0.0,
            'placements': [], 'occupancy': [], 'unmounted': [], 'conflicts': [],
        }
    top_unmounted = []
    top_conflicts = []
    available = []
    for node in nodes:
        if node.get('kind') == 'nat':
            continue
        info = _node_info(node)
        rid, source = _rack_membership(node, racks)
        raw_unit = node.get('rackUnit')
        member = {**info, 'rackId': rid, 'rackUnit': raw_unit, 'source': source}
        available.append(member)
        if rid is None:
            if source == 'missing-rack':
                issue = _conflict('RACK_ID_UNKNOWN', [node['id']])
                top_conflicts.append(issue)
            top_unmounted.append(member)
            continue
        row = rack_rows[rid]
        height = info['height']
        if type(raw_unit) is not int or raw_unit < 1 or height <= 0:
            row['unmounted'].append(member)
            top_unmounted.append(member)
            if type(raw_unit) is int and raw_unit >= 1 and not height:
                issue = _conflict('RACK_HEIGHT_REQUIRED', [node['id']], [raw_unit])
                row['conflicts'].append(issue)
            continue
        end = raw_unit + height - 1
        item = {**member, 'unit': raw_unit, 'topUnit': end, 'conflicts': []}
        if end > row['rackUnits']:
            item['conflicts'].append('RACK_OVERFLOW')
            issue = _conflict('RACK_OVERFLOW', [node['id']], range(max(raw_unit, row['rackUnits'] + 1), end + 1))
            row['conflicts'].append(issue)
        row['placements'].append(item)
    for rid, row in rack_rows.items():
        occupied = {}
        row['placements'].sort(key=lambda item: (item['unit'], item['nodeId']))
        for item in row['placements']:
            for unit in range(item['unit'], min(item['topUnit'], row['rackUnits']) + 1):
                occupied.setdefault(unit, []).append(item)
        for unit, items in occupied.items():
            ids = [item['nodeId'] for item in items]
            if len(items) > 1:
                issue = _conflict('RACK_UNIT_COLLISION', ids, [unit])
                row['conflicts'].append(issue)
                for item in items:
                    if 'RACK_UNIT_COLLISION' not in item['conflicts']:
                        item['conflicts'].append('RACK_UNIT_COLLISION')
            first = items[0]
            row['occupancy'].append({'unit': unit, 'nodeId': first['nodeId'], 'name': first['name'], 'nodeIds': ids})
        row['occupancy'].sort(key=lambda x: x['unit'])
        row['usedUnits'] = len(occupied)
        row['freeUnits'] = max(0, row['rackUnits'] - row['usedUnits'])
        row['heightUsedUnits'] = sum(item['height'] for item in row['placements'])
        row['powerUsedW'] = round(sum(max(0, item['powerW']) for item in row['placements']), 1)
        row['upsW'] = round(sum(abs(item['powerW']) for item in row['placements'] if item['powerW'] < 0), 1)
        budget = row['powerBudgetW']
        if isinstance(budget, (int, float)) and budget >= 0:
            row['powerOverageW'] = round(max(0.0, row['powerUsedW'] - float(budget)), 1)
            if row['powerOverageW']:
                row['conflicts'].append(_conflict('RACK_POWER_OVER_BUDGET',
                                                   [item['nodeId'] for item in row['placements']]))
        top_conflicts.extend({**issue, 'rackId': rid} for issue in row['conflicts'])
    return {'racks': list(rack_rows.values()), 'unmounted': top_unmounted,
            'availableNodes': available, 'conflicts': top_conflicts,
            'availableGroups': [{'id': group['id'], 'name': group['name']}
                                for group in graph.get('groups', [])
                                if group.get('kind') in (None, 'submap') and not is_rack(group)]}


def validate_rack_metadata(data):
    out = {}
    for field in METADATA_FIELDS:
        if field not in data:
            continue
        value = data[field]
        if field in ('location', 'comment'):
            if not isinstance(value, str) or len(value) > (120 if field == 'location' else 500):
                raise ValueError(f'Некорректное поле {field}')
            if any(unicodedata.category(ch) in ('Cc', 'Cs') and (field != 'comment' or ch not in '\n\t\r') for ch in value):
                raise ValueError(f'Некорректное поле {field}')
            out[field] = value.strip()
        elif field == 'depthMm':
            if value in (None, ''):
                out[field] = None
            elif type(value) is not int or not 1 <= value <= 5000:
                raise ValueError('Глубина шкафа должна быть от 1 до 5000 мм')
            else:
                out[field] = value
        elif field == 'powerBudgetW':
            if value in (None, ''):
                out[field] = None
            elif not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 1000000:
                raise ValueError('Мощность шкафа должна быть от 0 до 1000000 Вт')
            else:
                out[field] = round(float(value), 1)
    return out


def _node_height(node, override_marker=...):
    if override_marker is not ...:
        if override_marker is None:
            return _node_info({k: v for k, v in node.items() if k != 'rackHeight'})['height']
        if type(override_marker) is not int or not 1 <= override_marker <= MAX_RACK_UNITS:
            raise ValueError('Высота устройства должна быть от 1 до 60U')
        return override_marker
    return _node_info(node)['height']


def _find_rack(graph, rack_id):
    for group in graph.get('groups', []):
        if group.get('id') == rack_id and is_rack(group):
            return group
    raise ValueError('Стойка не найдена')


def _unmount(node):
    result = {**node, 'rackId': None}
    result.pop('rackUnit', None)
    result.pop('rackHeight', None)
    return result


def detach_rack_nodes(graph, rack_id):
    """Return nodes with placements in the rack detached, including legacy members."""
    is_legacy_rack = any(group.get('id') == rack_id and is_rack(group) for group in graph.get('groups', []))
    return [
        _unmount(node) if node.get('rackId') == rack_id or (
            'rackId' not in node and is_legacy_rack and node.get('groupId') == rack_id
        ) else node
        for node in graph.get('nodes', [])
    ]


def preserve_rack_position(node, groups):
    """Make a saved legacy mount independent of a subsequent logical move."""
    if 'rackId' not in node and type(node.get('rackUnit')) is int:
        old_group = next((group for group in groups if group['id'] == node.get('groupId')), None)
        if is_rack(old_group):
            return {**node, 'rackId': old_group['id']}
    return node


def _rack_name(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 48 or any(
        unicodedata.category(ch) in ('Cc', 'Cs') for ch in value
    ):
        raise ValueError('Укажите название стойки длиной до 48 символов')
    return value.strip()


def _rack_capacity(value):
    if type(value) is not int or not 1 <= value <= MAX_RACK_UNITS:
        raise ValueError('Ёмкость стойки должна быть от 1 до 60U')
    return value


def _rack_coords(x, y):
    if type(x) is not int or type(y) is not int or not 0 <= x <= MAX_COORD or not 0 <= y <= MAX_COORD:
        raise ValueError('Некорректные координаты стойки')
    return x, y


def _rack_row(graph, rack_id):
    return next(row for row in rack_inventory(graph)['racks'] if row['id'] == rack_id)


def mutate_racks(graph, data):
    """Apply one rack action to a deep copy and return ``(graph, selected_id)``."""
    if not isinstance(graph, dict) or not isinstance(data, dict):
        raise ValueError('Некорректная схема или операция со стойкой')
    action = data.get('action')
    if action not in ('create', 'update', 'delete', 'mount', 'unmount'):
        raise ValueError('Укажите действие create, update, delete, mount или unmount')
    updated = deepcopy(graph)
    updated.setdefault('groups', [])
    updated.setdefault('nodes', [])
    rack_id = data.get('rackId')
    if action == 'create':
        name = _rack_name(data.get('name'))
        units = _rack_capacity(data.get('rackUnits', 42))
        metadata = validate_rack_metadata(data)
        group_id = data.get('groupId')
        if group_id is not None:
            group = next((item for item in updated['groups'] if item.get('id') == group_id), None)
            if not group or group.get('kind') not in (None, 'submap') or is_rack(group):
                raise ValueError('Выберите обычную подкарту, которую можно использовать как стойку')
            group.update(name=name, kind='rack', rackUnits=units, **metadata)
            # Old rackUnit values on ordinary submaps were not validated mounts.
            for node in updated['nodes']:
                if node.get('groupId') == group_id and 'rackId' not in node:
                    node.pop('rackUnit', None)
            return updated, group_id
        if len(updated['groups']) >= MAX_GROUPS:
            raise ValueError('Достигнут предел числа подкарт')
        rack_id = f'g-{secrets.token_hex(4)}' if rack_id is None else rack_id
        if not isinstance(rack_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', rack_id) or any(g.get('id') == rack_id for g in updated['groups']):
            raise ValueError('Идентификатор стойки уже занят или некорректен')
        x, y = _rack_coords(data.get('x', 200), data.get('y', 200))
        group = {'id': rack_id, 'name': name, 'kind': 'rack', 'rackUnits': units, 'x': x, 'y': y}
        group.update(metadata)
        updated['groups'].append(group)
        return updated, rack_id
    if not isinstance(rack_id, str):
        raise ValueError('Укажите стойку')
    rack = _find_rack(updated, rack_id)
    if action == 'update':
        old_cap = _capacity(rack)
        if 'name' in data:
            rack['name'] = _rack_name(data['name'])
        rack['kind'] = 'rack'
        rack['rackUnits'] = _rack_capacity(data.get('rackUnits', old_cap))
        if 'x' in data or 'y' in data:
            rack['x'], rack['y'] = _rack_coords(data.get('x', rack.get('x', 0)), data.get('y', rack.get('y', 0)))
        rack.update(validate_rack_metadata(data))
        if rack['rackUnits'] < old_cap:
            row = _rack_row(updated, rack_id)
            overflow = next((item for item in row['placements'] if item['topUnit'] > rack['rackUnits']), None)
            if overflow:
                raise ValueError(f"{overflow['name']} занимает юниты {overflow['unit']}–{overflow['topUnit']}U")
        return updated, rack_id
    if action == 'delete':
        updated['nodes'] = detach_rack_nodes(updated, rack_id)
        has_logical_contents = any(node.get('groupId') == rack_id for node in updated['nodes']) or any(
            group.get('parentGroupId') == rack_id for group in updated['groups']
        )
        if has_logical_contents:
            rack['kind'] = 'submap'
            for field in ('rackUnits', 'location', 'depthMm', 'powerBudgetW'):
                rack.pop(field, None)
        else:
            updated['groups'].remove(rack)
        return updated, None
    node_id = data.get('nodeId')
    if type(node_id) is not int:
        raise ValueError('Укажите устройство')
    node = next((n for n in updated['nodes'] if n.get('id') == node_id), None)
    if node is None:
        raise ValueError('Устройство не найдено')
    if action == 'unmount':
        if _rack_membership(node, {rack_id})[0] != rack_id:
            raise ValueError('Устройство не находится в этой стойке')
        updated['nodes'] = [_unmount(item) if item is node else item for item in updated['nodes']]
        return updated, rack_id
    if node.get('kind') == 'nat':
        raise ValueError('Виртуальный NAT нельзя установить в стойку')
    height_marker = data['rackHeight'] if 'rackHeight' in data else ...
    height = _node_height(node, height_marker)
    if height <= 0:
        raise ValueError('Для настольного устройства укажите высоту при монтаже')
    row = _rack_row(updated, rack_id)
    occupied = {entry['unit'] for entry in row['occupancy'] if any(nid != node_id for nid in entry['nodeIds'])}
    requested = data.get('rackUnit')
    capacity = row['rackUnits']
    if requested is None:
        requested = next((start for start in range(1, capacity - height + 2)
                          if occupied.isdisjoint(range(start, start + height))), None)
        if requested is None:
            raise ValueError('В стойке нет свободного места')
    if type(requested) is not int or requested < 1 or requested + height - 1 > capacity:
        raise ValueError('Устройство не помещается в стойку')
    if not occupied.isdisjoint(range(requested, requested + height)):
        raise ValueError('Один или несколько юнитов уже заняты')
    node['rackId'], node['rackUnit'] = rack_id, requested
    if 'rackHeight' in data:
        if data['rackHeight'] is None:
            node.pop('rackHeight', None)
        else:
            node['rackHeight'] = height
    return updated, rack_id
