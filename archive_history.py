"""Persistent collection state. Clearing the verification cache leaves history intact."""
from __future__ import annotations

import json
import os
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3

from archive_storage import _restrict_file_access


def location(path):
    return os.path.normcase(str(Path(path).resolve()))


@contextmanager
def database(app):
    path = Path(app._BASE_DIR) / "archive-history.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with closing(sqlite3.connect(path)) as db, db:
        if new:
            _restrict_file_access(path)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS scans (
              id INTEGER PRIMARY KEY, root TEXT, at TEXT, files INTEGER, changes INTEGER
            );
            CREATE INDEX IF NOT EXISTS scans_by_root ON scans(root,id);
            CREATE TABLE IF NOT EXISTS current_files (
              root TEXT, path TEXT, digest TEXT, PRIMARY KEY(root,path)
            );
            CREATE TABLE IF NOT EXISTS revisions (
              scan INTEGER, path TEXT, status TEXT, before_hash TEXT, after_hash TEXT,
              PRIMARY KEY(scan,path)
            );
            CREATE TABLE IF NOT EXISTS copies (
              requested TEXT, source_hash TEXT, actual TEXT, output_hash TEXT,
              PRIMARY KEY(requested,source_hash)
            );
            CREATE TABLE IF NOT EXISTS catalogs (
              root TEXT, prefix TEXT, checked TEXT, editions TEXT, PRIMARY KEY(root,prefix)
            );
            CREATE TABLE IF NOT EXISTS exceptions (
              root TEXT, prefix TEXT, year TEXT, month TEXT, reason TEXT,
              PRIMARY KEY(root,prefix,year,month)
            );
        """)
        yield db


def previous_copy(db, target, source_hash, digest):
    record = db.execute("SELECT actual, output_hash FROM copies WHERE requested=? AND source_hash=?",
                        (location(target), source_hash)).fetchone()
    if record:
        actual = Path(record[0])
        if (actual.parent == target.parent.resolve() and actual.is_file()
                and not actual.is_symlink() and digest(actual) == record[1]):
            return actual
    return None


def remember_copy(db, target, source_hash, actual, output_hash):
    db.execute("INSERT OR REPLACE INTO copies VALUES(?,?,?,?)",
               (location(target), source_hash, str(Path(actual).resolve()), output_hash))
    db.commit()


def record_scan(db, root, summary):
    """Record changes against the last complete inventory, including deletions."""
    key = location(root)
    current = {item["source"]: item["sha256"] for item in summary.inventory}
    previous = dict(db.execute("SELECT path,digest FROM current_files WHERE root=?", (key,)))
    baseline = db.execute("SELECT 1 FROM scans WHERE root=? LIMIT 1", (key,)).fetchone()
    changes = []
    for path in sorted(current.keys() | previous.keys()):
        before, after = previous.get(path), current.get(path)
        if path not in current:
            status = "deleted"
        elif path not in previous:
            status = "added"
        elif before == after:
            continue
        elif not after:
            status = "newly corrupt"
        elif not before:
            status = "recovered"
        else:
            status = "changed"
        changes.append((path, status, before, after))
    scan = db.execute("INSERT INTO scans(root,at,files,changes) VALUES(?,?,?,?)",
                      (key, summary.scanned_at, len(current), len(changes) if baseline else 0)).lastrowid
    db.executemany("INSERT INTO revisions VALUES(?,?,?,?,?)",
                   ((scan, *record) for record in changes))
    db.execute("DELETE FROM current_files WHERE root=?", (key,))
    db.executemany("INSERT INTO current_files VALUES(?,?,?)",
                   ((key, name, digest) for name, digest in current.items()))
    if baseline:
        summary.changes = [dict(source=path, status=status, before=before, after=after)
                           for path, status, before, after in changes]
    summary.health_history = [dict(at=at, files=files, changes=count)
                              for at, files, count in db.execute(
                                  "SELECT at, files, changes FROM scans WHERE root=? ORDER BY id DESC LIMIT 12",
                                  (key,))]


def catalog(db, root, prefix):
    row = db.execute("SELECT checked, editions FROM catalogs WHERE root=? AND prefix=?",
                     (location(root), prefix)).fetchone()
    return (row[0], json.loads(row[1])) if row else (None, {})


def exclusions(db, root, change=None):
    key = location(root)
    if change:
        values = (key, change["prefix"], change["year"], change["month"])
        if change["reason"] == "reset":
            db.execute("DELETE FROM exceptions WHERE root=? AND prefix=? AND year=? AND month=?", values)
        else:
            db.execute("INSERT OR REPLACE INTO exceptions VALUES(?,?,?,?,?)", (*values, change["reason"]))
    return {(prefix, year, month): reason for prefix, year, month, reason in db.execute(
        "SELECT prefix, year, month, reason FROM exceptions WHERE root=?", (key,))}


def download_exclusions(app, base, destinations):
    """New-only downloads respect choices made for a mixed root or a publication folder."""
    if not (Path(app._BASE_DIR) / "archive-history.sqlite3").is_file():
        return {}
    with database(app) as db:
        choices = exclusions(db, base)
        for directory, prefix in destinations:
            if Path(directory).name.casefold() == "special issues":
                continue
            choices.update({k: v for k, v in exclusions(db, directory).items() if k[0] == prefix})
        return choices
