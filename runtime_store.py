"""Coordinate per-slot disk changes with the SQLite topology commit."""
from pathlib import Path
import secrets
import logging

from archive_store import sync_directory

DISK_FILES = ('pending.qcow2', 'qcow2', 'base.qcow2', 'ready', 'ready.tmp', 'hardware.json', 'log')


def recover_disks(state, committed):
    """Finish a committed move or undo a partial move before the slot is used."""
    recovery = state / 'recovery'
    if not recovery.exists():
        return
    runtime = state / 'run'
    for pending in recovery.glob('.pending-*'):
        token = pending.name.removeprefix('.pending-')
        if token == committed:
            pending.rename(recovery / token)
        else:
            for path in pending.iterdir():
                target = runtime / path.name
                if target.exists():
                    raise RuntimeError(f'Конфликт восстановления диска {path.name} в {pending}')
                path.rename(target)
            sync_directory(runtime)
            sync_directory(pending)
            pending.rmdir()
        sync_directory(recovery)


def commit_disks(state: Path, store, graph, slots):
    """Retain old disks for recovery and free the slots only after full validation."""
    # Never replace the SQLite marker while the preceding move is pending.
    recover_disks(state, store.get('disk_commit'))
    runtime = state / 'run'
    files = [runtime / f'{slot}.{ext}' for slot in slots for ext in DISK_FILES]
    files = [path for path in files if path.is_file()]
    if not files:
        store.set('topology', graph)
        return
    recovery = state / 'recovery'
    recovery.mkdir(mode=0o700, exist_ok=True)
    sync_directory(state)
    token = secrets.token_hex(16)
    pending = recovery / ('.pending-' + token)
    pending.mkdir(mode=0o700)
    sync_directory(recovery)
    try:
        for path in files:
            path.rename(pending / path.name)
        sync_directory(pending)
        sync_directory(runtime)
        with store.transaction() as db:
            store.write(db, 'topology', graph)
            store.write(db, 'disk_commit', token)
    except Exception:
        recover_disks(state, store.get('disk_commit'))
        raise
    # The SQLite commit is durable. If the final rename fails, startup completes it.
    try:
        pending.rename(recovery / token)
        sync_directory(recovery)
    except OSError:
        logging.warning('Сохранённые диски ожидают завершения переноса в %s', recovery, exc_info=True)
