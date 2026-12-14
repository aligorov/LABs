"""RouterOS configuration export, production hardware adaptation, and .rsc diff helpers."""

import copy
import difflib
import io
import json
import re
import secrets
import subprocess
import time
from zipfile import ZIP_DEFLATED, ZipFile

from graph_schema import (
    MAX_COORD,
    MAX_DEVICES,
    MAX_SLOTS,
    NAME,
    RequestError,
    validate_comment,
    validate_script,
)
from racks import is_rack
from routeros import portable_export
from rsc_adapt import adapt_export_for_hardware


def export_node_config(lab, slot):
    with lab.lock:
        node = dict(lab.lookup(slot))
    if node.get('kind', 'router') != 'router':
        raise RequestError('Экспорт доступен только для MikroTik')
    if lab.status(slot) != 'running':
        raise RequestError('Запустите устройство для экспорта', 409)
    creds = lab.credentials(slot)
    try:
        raw = lab.mcp._ssh_exec(slot, creds['username'], creds['password'],
                                 '/export show-sensitive', timeout=60)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        raise RequestError(f'Не удалось выполнить /export: {exc}', 502) from exc
    model = node.get('model') or 'CHR'
    header = [
        f'# MikroTik Lab export: {node["name"]} ({model})',
        *(f'# {line}' for line in node.get('comment', '').splitlines()),
        f'# Generated {time.strftime("%Y-%m-%d %H:%M:%S")} — interface names match real {model}.',
        '# Lab management interface, service ACL and certificates removed.',
        '# Apply on a reset device: /system reset-configuration no-defaults=yes run-after-reset=file.rsc',
        '',
    ]
    text = '\n'.join(header + portable_export(raw)) + '\n'
    safe = re.sub(r'[^A-Za-z0-9_.-]+', '_', f'{node["name"]}-{model}')
    return f'{safe}.rsc', text

def export_node_production_config(lab, slot):
    fname, portable_text = export_node_config(lab, slot)
    with lab.lock:
        node = dict(lab.lookup(slot))
    model = node.get('model') or 'CHR'
    adapted = adapt_export_for_hardware(portable_text, model=model)
    return {'filename': fname.replace('.rsc', '-prod.rsc'), **adapted}

def list_node_snapshots(lab, slot):
    with lab.lock:
        node = lab.lookup(slot)
        if node.get('kind', 'router') not in ('router', 'qemu'):
            raise RequestError('Снимки доступны только для CHR и QEMU')
        overlay = lab.path(slot, 'qcow2')
        if not overlay.is_file():
            return {'hasDisk': False, 'snapshots': []}
        proc = subprocess.run(['qemu-img', 'info', '--output=json', '-U', str(overlay)],
                              capture_output=True, text=True, timeout=10)
        if proc.returncode:
            raise RequestError(f'Ошибка qemu-img: {(proc.stderr or proc.stdout).strip()[:200]}', 500)
    try:
        snapshots = [
            {
                'id': snap['id'],
                'tag': snap['name'],
                'size': f"{snap['vm-state-size']} B",
                'date': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(snap['date-sec'])),
            }
            for snap in json.loads(proc.stdout).get('snapshots', [])
        ]
    except (ValueError, KeyError, OverflowError) as exc:
        raise RequestError('Не удалось прочитать список снимков диска', 500) from exc
    return {'hasDisk': True, 'snapshots': snapshots}

def manage_node_snapshot(lab, slot, action, name):
    tag = name.strip() if isinstance(name, str) else ''
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,32}', tag):
        raise RequestError('Имя снимка: 1–32 латинских символа, цифры, _ . -')
    flag = {'create': '-c', 'apply': '-a', 'delete': '-d'}.get(action) if isinstance(action, str) else None
    if not flag:
        raise RequestError('Укажите действие: create, apply или delete')
    with lab.lock:
        node = lab.lookup(slot)
        if node.get('kind', 'router') not in ('router', 'qemu'):
            raise RequestError('Снимки доступны только для CHR и QEMU')
        if lab.status(slot) not in ('stopped', 'error'):
            raise RequestError('Остановите устройство перед изменением снимков диска', 409)
        overlay = lab.path(slot, 'qcow2')
        if not overlay.is_file():
            raise RequestError('У устройства ещё не создан диск .qcow2', 409)
        proc = subprocess.run(['qemu-img', 'snapshot', flag, tag, str(overlay)],
                              capture_output=True, text=True, timeout=20)
        if proc.returncode:
            raise RequestError(f'Ошибка qemu-img: {(proc.stderr or proc.stdout).strip()[:200]}', 500)
        return list_node_snapshots(lab, slot)

def compare_node_configs(lab, slot_a, slot_b):
    _, txt_a = export_node_config(lab, slot_a)
    _, txt_b = export_node_config(lab, slot_b)
    with lab.lock:
        name_a = lab.lookup(slot_a)['name']
        name_b = lab.lookup(slot_b)['name']
    clean = lambda t: [l for l in t.splitlines() if not l.startswith('# Generated ')]
    lines_a, lines_b = clean(txt_a), clean(txt_b)
    diff = list(difflib.unified_diff(lines_a, lines_b, fromfile=name_a, tofile=name_b, lineterm='', n=3))
    return {'aName': name_a, 'bName': name_b, 'identical': len(diff) == 0, 'lines': diff[:800]}

def add_note(lab, data):
    with lab.lock:
        notes = list(lab.graph.get('notes', []))
        if len(notes) >= MAX_DEVICES:
            raise RequestError('Достигнут предел числа заметок')
        x, y = lab.coordinates(data)
        text = (data.get('text') or '').strip() if isinstance(data.get('text'), str) else ''
        if not text or len(text) > 400:
            raise RequestError('Введите текст заметки (до 400 символов)')
        color = data.get('color', 'yellow')
        if color not in ('yellow', 'blue', 'green', 'pink'):
            color = 'yellow'
        note = {'id': f'n-{secrets.token_hex(4)}', 'text': text, 'x': x, 'y': y, 'color': color}
        lab.commit({**lab.graph, 'notes': [*notes, note]})
        return note

def edit_note(lab, nid, data):
    with lab.lock:
        notes = list(lab.graph.get('notes', []))
        note = next((n for n in notes if n['id'] == nid), None)
        if not note:
            raise RequestError('Заметка не найдена', 404)
        updated = dict(note)
        if 'text' in data:
            txt = (data.get('text') or '').strip() if isinstance(data.get('text'), str) else ''
            if not txt or len(txt) > 400:
                raise RequestError('Введите текст заметки (до 400 символов)')
            updated['text'] = txt
        if 'x' in data and 'y' in data:
            updated['x'], updated['y'] = lab.coordinates(data)
        if data.get('color') in ('yellow', 'blue', 'green', 'pink'):
            updated['color'] = data['color']
        lab.commit({**lab.graph, 'notes': [updated if n['id'] == nid else n for n in notes]})

def delete_note(lab, nid):
    with lab.lock:
        notes = [n for n in lab.graph.get('notes', []) if n['id'] != nid]
        if len(notes) == len(lab.graph.get('notes', [])):
            raise RequestError('Заметка не найдена', 404)
        lab.commit({**lab.graph, 'notes': notes})

def export_all_configs(lab):
    buf = io.BytesIO()
    with lab.lock:
        slots = [n['id'] for n in lab.graph['nodes'] if n.get('kind', 'router') == 'router']
    count, failures = 0, []
    with ZipFile(buf, 'w', ZIP_DEFLATED) as archive:
        creds = []
        for slot in slots:
            if lab.status(slot) != 'running':
                continue
            try:
                name, text = export_node_config(lab, slot)
            except RequestError as exc:
                archive.writestr(f'ERROR-{slot}.txt', str(exc))
                failures.append(f'{slot}: {exc}')
                continue
            archive.writestr(name, text)
            count += 1
        for item in lab.all_credentials()['routers']:
            creds.append(f"{item['name']}\t{item['model']}\tadmin\t{item['password'] or '-'}\t"
                         f"winbox:{item['winbox']}\tssh:{item['ssh']}\thttp:{item['http']}")
        archive.writestr('CREDENTIALS.tsv', 'NAME\tMODEL\tUSER\tPASSWORD\tWINBOX\tSSH\tHTTP\n' + '\n'.join(creds) + '\n')
    if not count and failures:
        raise RequestError('Экспорт запущенных MikroTik завершился ошибкой. ' + ' | '.join(failures), 502)
    if not count:
        raise RequestError('Нет запущенных MikroTik для экспорта', 409)
    return buf.getvalue()



def clone_lab_group(lab, gid, data):
    with lab.lock:
        groups = list(lab.graph.get('groups', []))
        src_grp = next((g for g in groups if g['id'] == gid), None)
        if not src_grp:
            raise RequestError('Подкарта не найдена', 404)
        tree = lab._group_descendants(gid)
        nodes = list(lab.graph['nodes'])
        src_members = [n for n in nodes if n.get('groupId') in tree]
        next_id = lab.graph['next_id']
        if len(nodes) + len(src_members) > MAX_DEVICES or next_id + len(src_members) - 1 > MAX_SLOTS:
            raise RequestError('Недостаточно свободных слотов для клонирования подкарты', 409)
        if len(groups) + len(tree) > MAX_DEVICES:
            raise RequestError('Достигнут предел числа подкарт')

        existing_gnames = {g['name'] for g in groups}
        raw_new_name = (data.get('name') or '').strip() if isinstance(data.get('name'), str) else ''
        replace_from = (data.get('replaceFrom') or '') if isinstance(data.get('replaceFrom'), str) else ''
        replace_to = (data.get('replaceTo') or '') if isinstance(data.get('replaceTo'), str) else ''

        if not raw_new_name:
            m = re.match(r'^(.*?)(\d+)$', src_grp['name'])
            if m:
                prefix, num = m.group(1), int(m.group(2))
                cand_num = num + 1
                while f'{prefix}{cand_num}' in existing_gnames:
                    cand_num += 1
                raw_new_name = f'{prefix}{cand_num}'[:48]
                if not replace_from and not replace_to:
                    replace_from, replace_to = str(num), str(cand_num)
            else:
                idx = 2
                cand = f'{src_grp["name"][:40]} ({idx})'
                while cand in existing_gnames:
                    idx += 1
                    cand = f'{src_grp["name"][:40]} ({idx})'
                raw_new_name = cand

        def sub_text(txt):
            if replace_from and replace_to and txt:
                return txt.replace(replace_from, replace_to)
            return txt

        used_names = {n['name'].lower() for n in nodes}

        def unique_node_name(old_name):
            cand = sub_text(old_name) if (replace_from and replace_to) else f'{old_name}_2'
            cand = re.sub(r'[^A-Za-z0-9_-]+', '-', cand).strip('_-') or 'Node'
            if not re.match(r'^[A-Za-z0-9]', cand):
                cand = 'N' + cand
            cand = cand[:21]
            if cand.lower() not in used_names and NAME.fullmatch(cand):
                used_names.add(cand.lower())
                return cand
            idx = 2
            while True:
                suffix = f'_{idx}'
                name = f'{cand[:21 - len(suffix)]}{suffix}'
                if name.lower() not in used_names:
                    used_names.add(name.lower())
                    return name
                idx += 1

        gid_map = {}
        new_groups = list(groups)
        src_grps = [g for g in groups if g['id'] in tree]
        cloned_rack_ids = {g['id'] for g in src_grps if is_rack(g)}
        for g in src_grps:
            new_gid = f'g-{secrets.token_hex(4)}'
            gid_map[g['id']] = new_gid

        dx, dy = 40, 320
        for g in src_grps:
            new_gid = gid_map[g['id']]
            cloned_g = {
                **copy.deepcopy(g),
                'id': new_gid,
                'name': (raw_new_name if g['id'] == gid else sub_text(g['name']))[:48],
                'comment': validate_comment(sub_text(g.get('comment', ''))),
                'x': max(0, min(MAX_COORD, g['x'] + dx)),
                'y': max(0, min(MAX_COORD, g['y'] + dy)),
            }
            if g['id'] != gid and g.get('parentGroupId') in gid_map:
                cloned_g['parentGroupId'] = gid_map[g['parentGroupId']]
            if g['id'] in cloned_rack_ids:
                cloned_g['kind'] = 'rack'
            new_groups.append(cloned_g)

        slot_map = {}
        cloned_nodes = []
        cur_slot = next_id
        for n in src_members:
            old_slot = n['id']
            slot_map[old_slot] = cur_slot
            cn = {
                **copy.deepcopy(n),
                'id': cur_slot,
                'name': unique_node_name(n['name']),
                'kind': n.get('kind', 'router'),
                'x': max(0, min(MAX_COORD, n['x'] + dx)),
                'y': max(0, min(MAX_COORD, n['y'] + dy)),
                'groupId': gid_map[n['groupId']],
            }
            if 'comment' in n:
                cn['comment'] = validate_comment(sub_text(n['comment']))
            if cn['kind'] == 'router' and n.get('script'):
                cn['script'] = validate_script(sub_text(n['script']))
            if 'rackId' in n:
                rack_id = n['rackId']
                if isinstance(rack_id, str) and rack_id in cloned_rack_ids:
                    cn['rackId'] = gid_map[rack_id]
                else:
                    cn['rackId'] = None
                    cn.pop('rackUnit', None)
            cloned_nodes.append(cn)
            cur_slot += 1

        cloned_links = []
        for l in lab.graph['links']:
            a_id, a_p = l['a']
            b_id, b_p = l['b']
            if a_id in slot_map and b_id in slot_map:
                cloned_links.append({
                    **copy.deepcopy(l),
                    'id': secrets.token_hex(6),
                    'a': [slot_map[a_id], a_p],
                    'b': [slot_map[b_id], b_p],
                })

        lab.commit({
            **lab.graph,
            'nodes': [*nodes, *cloned_nodes],
            'links': [*lab.graph['links'], *cloned_links],
            'groups': new_groups,
            'next_id': cur_slot,
        })
        if cloned_links or any(n['kind'] in ('switch', 'nat', 'device') for n in cloned_nodes):
            lab.patch_fabric()
            lab.wake_carrier.set()
        return next(g for g in new_groups if g['id'] == gid_map[gid])

