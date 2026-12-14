"""Import legacy RouterOS templates into SQLite without overwriting user content."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from lab_store import LabStore, legacy_json

KEY = 'routeros_templates'
MAX_TEMPLATE = 1024 * 1024
TEMPLATE_NAME = re.compile(r'[A-Za-z0-9_-]+\.rsc')


def merge_template(catalog, name, raw):
    if not isinstance(name, str) or not TEMPLATE_NAME.fullmatch(name):
        raise ValueError(f'Некорректное имя шаблона RouterOS {name!r}')
    if len(raw) > MAX_TEMPLATE or b'\0' in raw:
        raise ValueError(f'Некорректный или слишком большой шаблон {name} (максимум 1 МиБ)')
    text = raw.decode('utf-8')
    if name in catalog and catalog[name] != text:
        raise ValueError(f'Конфликт содержимого шаблона {name}. Сохраните разные версии под разными именами.')
    catalog[name] = text


def read_directory(catalog, directory):
    for path in sorted(directory.glob('*.rsc')):
        if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_TEMPLATE:
            raise ValueError(f'Невозможно импортировать шаблон {path.name}')
        merge_template(catalog, path.name, path.read_bytes())


def required_templates(graph):
    return {node['config'] for node in graph.get('nodes', []) if node.get('config')}


def check_templates(catalog, graph):
    missing = required_templates(graph) - catalog.keys()
    if missing:
        raise ValueError('Отсутствуют шаблоны RouterOS — ' + ', '.join(sorted(missing)))


def import_templates(store, directory):
    with store.transaction() as db:
        db.execute('BEGIN IMMEDIATE')
        catalog = store.read(db, KEY, {})
        previous = catalog.copy()
        read_directory(catalog, directory)
        if catalog != previous:
            store.write(db, KEY, catalog)
    return catalog


def prepare_upgrade(state, previous, release, preset):
    """Read-only preflight on the active installation. Only the staging tree is writable."""
    database = state / 'lab.db'
    catalog, graph, settings = {}, None, {}
    if database.is_file():
        with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            db.execute('BEGIN')
            catalog = LabStore.read(db, KEY, {})
            graph = LabStore.read(db, 'topology')
            settings = LabStore.read(db, 'web', {})
    if graph is None:
        graph = legacy_json(state / 'topology.json', None)
    if graph is None:
        enterprise = (preset or settings.get('preset')) == 'enterprise'
        graph = legacy_json(release / ('examples/enterprise-21-topology.json' if enterprise else 'topology.json'), None)
        if graph is None:
            raise ValueError('В дистрибутиве отсутствует стартовая схема')
    existing = set(catalog)
    read_directory(catalog, previous / 'configs')
    read_directory(catalog, release / 'configs')
    check_templates(catalog, graph)
    for name in catalog.keys() - existing:
        target = release / 'configs' / name
        if not target.exists():
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(catalog[name].encode('utf-8'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--previous', type=Path, required=True)
    parser.add_argument('--preset', choices=('', 'enterprise', 'empty'), default='')
    args = parser.parse_args()
    try:
        prepare_upgrade(args.state, args.previous, Path(__file__).resolve().parent, args.preset)
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f'{exc}\n')
