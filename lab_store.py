"""Persistent application state and one-time import of the old file settings."""

from contextlib import closing, contextmanager
import hashlib
import json
import os
import sqlite3


def legacy_json(path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return default


class LabStore:
    def __init__(self, state):
        self.path = state / 'lab.db'
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        with self.transaction() as db:
            db.execute('CREATE TABLE IF NOT EXISTS lab_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)')

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            yield db

    @staticmethod
    def read(db, key, default=None):
        row = db.execute('SELECT value FROM lab_state WHERE key = ?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    @staticmethod
    def write(db, key, value):
        db.execute('INSERT INTO lab_state VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                   (key, json.dumps(value, ensure_ascii=False)))

    def get(self, key, default=None):
        with self.transaction() as db:
            return self.read(db, key, default)

    def set(self, key, value):
        with self.transaction() as db:
            self.write(db, key, value)

    def seed(self, key, load):
        with self.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT value FROM lab_state WHERE key = ?', (key,)).fetchone()
            if row is not None:
                return json.loads(row[0])
            value = load()
            self.write(db, key, value)
            return value

    def delete(self, key):
        with self.transaction() as db:
            db.execute('DELETE FROM lab_state WHERE key = ?', (key,))


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()
