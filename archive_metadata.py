"""Read-only magazine metadata previews and reversible, in-place PDF updates."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile

from archive_library import identity_for_library_file, pdf_sha256


_REQUIRED = {"/Title": "missing_title", "/Author": "missing_author",
             "/CreationDate": "missing_date"}
_FIELDS = (*_REQUIRED, "/Subject", "/Keywords")


def _utc(value):
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _fields(app, reader):
    """Read the shared fields without changing a publisher's XML packet."""
    metadata = reader.metadata or {}
    info = {key: str(metadata.get(key) or "") for key in _FIELDS}
    packet = reader.xmp_metadata
    return info, _xmp_fields(app, packet), packet


def _xmp_fields(app, packet):
    if packet is None:
        return {}
    date = _utc(app._xmp_creation_date(packet))
    return {
        "/Title": packet.dc_title.get("x-default", ""),
        "/Author": ", ".join(packet.dc_creator),
        "/CreationDate": date.isoformat() if date else "",
        "/Subject": packet.dc_description.get("x-default", ""),
        "/Keywords": packet.pdf_keywords or "",
    }


def _plan(app, path, reader):
    info, xmp, packet = _fields(app, reader)
    prefix, year, month, _, ambiguous = identity_for_library_file(app, path)
    special = any(p.name.casefold() == "special issues" for p in path.parents)
    defaults = {}
    if prefix and special:
        defaults = app._issue_metadata(prefix, None, None, app._title_from_filename(path.stem))
    elif prefix and year and not ambiguous:
        defaults = app._issue_metadata(prefix, month, year)

    findings = set()
    changes = {}
    for key in _FIELDS:
        left, right = info[key].strip(), xmp.get(key, "").strip()
        if key == "/CreationDate":
            try:
                date = _utc(app.parse_iso8824_date(left))
            except ValueError:
                date = None
            if left and not date:
                findings.add("invalid_date")
                left = ""
            xmp_date = datetime.fromisoformat(right) if right else None
            if date and xmp_date and date == xmp_date.replace(microsecond=0):
                continue
            if xmp_date:
                right = xmp_date.strftime("D:%Y%m%d%H%M%S")
        elif left and left == right:
            continue
        elif key == "/Author" and left and packet and packet.dc_creator[:1] == [left]:
            # A PDF Info author can be the first of several XMP creators.
            continue
        if key in _REQUIRED and not (left and right):
            findings.add(_REQUIRED[key])
        if left or right:
            findings.add("inconsistent")
        # Never invent a subject or keywords when both copies are absent.
        value = left or right or (defaults.get(key) if key in _REQUIRED else None)
        if value:
            changes[key] = value

    # Preview with the same XMP setter used for publication, including localized
    # titles and additional creators carried over from the publisher.
    target_info = {**info, **changes}
    target_xmp = xmp
    sync = {k: value for k, value in changes.items()
            if not xmp.get(k, "").strip() or info[k].strip() == value}
    if sync:
        updated = _updated_packet(app, packet, sync)
        if updated is not None:
            target_xmp = _xmp_fields(app, updated)
    row = dict(prefix=prefix, year=year, month=month, info=info, xmp=xmp,
               target_info=target_info, target_xmp=target_xmp, findings=sorted(findings))
    if not findings:
        return dict(row, status="healthy")
    if (not changes or not all(target_info[k].strip() for k in _REQUIRED)
            or "invalid_date" in findings and "/CreationDate" not in changes):
        return dict(row, status="review", detail="No reliable value for every field. Left unchanged.")
    return dict(row, status="ready", repairable=True)


def _updated_packet(app, packet, changes):
    if packet is not None:
        decoded = app.DecodedStreamObject()
        decoded.set_data(packet.stream.get_data())
        packet = app.XmpInformation(decoded)
    return app._sync_xmp(packet, changes)


def _open_database(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.touch(mode=0o600, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS previews (
            root TEXT PRIMARY KEY, scanned_at TEXT, items TEXT
        );
        CREATE TABLE IF NOT EXISTS backups (
            path TEXT, repaired_hash TEXT, original_hash TEXT, original_size INTEGER,
            saved_at TEXT, info BLOB, xmp BLOB, fields TEXT,
            PRIMARY KEY (path, repaired_hash)
        );
    """)
    return db


def _backup(db, path, digest):
    return db.execute("SELECT * FROM backups WHERE path=? AND repaired_hash=?",
                      (str(path), digest)).fetchone()


def _save_backup(db, path, reader, original_size, row, repaired_hash):
    # Keep a separate backup of Info and the entire original XMP packet. The
    # original PDF revision is also preserved verbatim by incremental writing.
    info = io.BytesIO()
    if "/Info" in reader.trailer:
        reader.trailer["/Info"].write_to_stream(info)
    packet = reader.xmp_metadata
    with db:
        db.execute("INSERT OR REPLACE INTO backups VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (
            str(path), repaired_hash, row["sha256"], original_size,
            datetime.now(timezone.utc).isoformat(), info.getvalue(),
            packet.stream.get_data() if packet else None,
            json.dumps([row["info"], row["xmp"]]),
        ))


def _check_path(root, path):
    if (path.suffix.casefold() != ".pdf" or not path.is_relative_to(root)
            or path.resolve(strict=True) != path or not path.is_file()):
        raise ValueError("PDF must be a regular file inside the selected library.")


def _stamp(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _check_unchanged(root, path, original, digest):
    _check_path(root, path)
    if pdf_sha256(path) != digest or _stamp(path.stat()) != _stamp(original):
        raise ValueError("PDF changed since the preview. Check metadata again.")


def _inspect(app, db, root, path):
    _check_path(root, path)
    with path.open("rb") as stream:
        original = os.fstat(stream.fileno())
        reader = app.pypdf.PdfReader(stream)
        if reader.is_encrypted:
            return dict(status="blocked", detail="Encrypted PDF. Left unchanged.")
        if not reader.pages:
            raise ValueError("The PDF has no pages.")
        if "/Perms" in reader.root_object or any(
            field.get("/FT") == "/Sig" and field.get("/V")
            for field in (reader.get_fields() or {}).values()
        ):
            return dict(status="blocked", detail="Signed or protected PDF. Left unchanged.")
        row = _plan(app, path, reader)
        # A healthy file with no backup needs no full-file read on network drives.
        backup = None
        if row.get("repairable") or db.execute(
            "SELECT 1 FROM backups WHERE path=? LIMIT 1", (str(path),)
        ).fetchone():
            row["sha256"] = pdf_sha256(path)
            backup = _backup(db, path, row["sha256"])
        if _stamp(original) != _stamp(path.stat()):
            raise ValueError("PDF changed during the check.")
        if backup is not None:
            info, xmp = json.loads(backup["fields"])
            row.update(restorable=True, repairable=False, target_info=info, target_xmp=xmp,
                       backed_up_at=backup["saved_at"])
        return row


def _copy_revision(source, output, size):
    """Copy exactly one preserved PDF revision and return its SHA-256."""
    digest = hashlib.sha256()
    source.seek(0)
    while size > 0:
        block = source.read(min(size, 1024 * 1024))
        if not block:
            raise ValueError("The original PDF revision is incomplete.")
        digest.update(block)
        if output is not None:
            output.write(block)
        size -= len(block)
    return digest.hexdigest()


def _write_repair(app, reader, row, output):
    changes = {k: v for k, v in row["target_info"].items() if v != row["info"].get(k)}
    writer = app.pypdf.PdfWriter(reader, incremental=True)
    if changes:
        writer.add_metadata(changes)
    if row["target_xmp"] != row["xmp"]:
        updates = {k: row["target_info"][k] for k, v in row["target_xmp"].items()
                   if v and v != row["xmp"].get(k)}
        packet = _updated_packet(app, reader.xmp_metadata, updates)
        stream = app.DecodedStreamObject()
        stream.set_data(packet.stream.get_data())
        stream[app.NameObject("/Type")] = app.NameObject("/Metadata")
        stream[app.NameObject("/Subtype")] = app.NameObject("/XML")
        writer.root_object[app.NameObject("/Metadata")] = writer._add_object(stream)
    writer.write(output)


def _apply(app, db, root, path, row, mode):
    _check_path(root, path)
    original = path.stat()
    _check_unchanged(root, path, original, row["sha256"])
    temp = None
    try:
        with path.open("rb") as source, tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=".metadata-", suffix=".tmp", delete=False
        ) as output:
            temp = Path(output.name)
            reader = app.pypdf.PdfReader(source)
            pages = len(reader.pages)
            if mode == "repair":
                _write_repair(app, reader, row, output)
            else:
                backup = _backup(db, path, row["sha256"])
                if not backup or not 0 < backup["original_size"] < original.st_size:
                    raise ValueError("No matching original metadata backup.")
                digest = _copy_revision(source, output, backup["original_size"])
                if digest != backup["original_hash"]:
                    raise ValueError("Original revision failed its backup check.")
            output.flush()
            os.fsync(output.fileno())

        with temp.open("rb") as check:
            if mode == "repair":
                if temp.stat().st_size <= original.st_size:
                    raise ValueError("The update did not create a new PDF revision.")
                if _copy_revision(check, None, original.st_size) != row["sha256"]:
                    raise ValueError("The repair did not preserve the original revision.")
            updated = app.pypdf.PdfReader(check)
            info, xmp, _ = _fields(app, updated)
            if (len(updated.pages) != pages or info != row["target_info"]
                    or xmp != row["target_xmp"]):
                raise ValueError("The updated PDF did not match the preview.")
        new_hash = pdf_sha256(temp)
        if mode == "repair":
            with path.open("rb") as source:
                _save_backup(db, path, app.pypdf.PdfReader(source), original.st_size, row, new_hash)
        shutil.copymode(path, temp)
        _check_unchanged(root, path, original, row["sha256"])
        os.replace(temp, path)
        return dict(status="repaired" if mode == "repair" else "restored",
                    sha256=new_hash, info=info, xmp=xmp, target_info=row["info"],
                    target_xmp=row["xmp"], restorable=mode == "repair",
                    detail="Original metadata backed up." if mode == "repair"
                    else "Original PDF revision restored.")
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _selection(db, root, mode, options):
    """Never trust a client-provided filename or set of proposed tags."""
    indexes = options.get("metadata_selection")
    preview = options.get("metadata_preview")
    if (not isinstance(indexes, list) or not indexes or not isinstance(preview, str)
            or any(type(i) is not int or i < 0 for i in indexes)
            or len(set(indexes)) != len(indexes)):
        raise ValueError("Choose PDFs from a metadata preview first.")
    saved = db.execute("SELECT items FROM previews WHERE root=? AND scanned_at=?",
                       (str(root), preview)).fetchone()
    if not saved:
        raise ValueError("Metadata preview expired. Check this library again.")
    items = json.loads(saved["items"])
    action = "repairable" if mode == "repair" else "restorable"
    if any(i >= len(items) or not items[i].get(action) for i in indexes):
        raise ValueError("Invalid metadata selection. Check this library again.")
    return [(Path(items[i]["source"]), items[i]) for i in indexes]


def run(app, root: Path, mode: str, options: dict, log_fn=None, progress_fn=None,
        cancel_event=None, status_fn=None, pause_event=None):
    if mode not in {"audit", "repair", "restore"}:
        raise ValueError("Unknown metadata action.")
    if not app._PYPDF_AVAILABLE:
        raise RuntimeError("Metadata checks require pypdf.")
    if not root.is_dir():
        raise ValueError("Choose an existing library folder.")
    ledger = Path(app._BASE_DIR) / "metadata-backups.sqlite3"
    summary = app.OrganizeSummary(
        mode=mode, source_dir=str(root), dest_dir=str(root),
        scanned_at=datetime.now(timezone.utc).isoformat(), journal_path=str(ledger),
    )
    root = root.resolve(strict=True)
    counts = Counter()

    def log(message):
        if log_fn:
            log_fn(message)

    def interrupted():
        while pause_event is not None and not pause_event.wait(0.1):
            if cancel_event is not None and cancel_event.is_set():
                break
        if cancel_event is not None and cancel_event.is_set():
            summary.scan_complete = False
            return True
        return False

    def onerror(error):
        summary.scan_complete = False
        log(f"[error] Cannot inspect folder: {error}")

    with closing(_open_database(ledger)) as db:
        if mode == "audit":
            candidates = []
            for folder, dirs, files in os.walk(root, onerror=onerror):
                if interrupted():
                    break
                # Windows junctions can otherwise take os.walk outside the library.
                normal_dirs = []
                for name in dirs:
                    path = Path(folder) / name
                    try:
                        if path.resolve(strict=True) == path:
                            normal_dirs.append(name)
                    except (OSError, RuntimeError) as error:
                        onerror(error)
                dirs[:] = normal_dirs
                candidates.extend((Path(folder) / name, None) for name in files
                                  if name.casefold().endswith(".pdf"))
            candidates.sort()
        else:
            candidates = _selection(db, root, mode, options)
        total = len(candidates)
        if progress_fn:
            progress_fn(0, total)
        for index, (path, saved) in enumerate(candidates, 1):
            if interrupted():
                break
            if status_fn:
                status_fn(f"Metadata {mode} {index} of {total} · {path.name}")
            try:
                row = (_inspect(app, db, root, path) if mode == "audit"
                       else _apply(app, db, root, path, saved, mode))
            except Exception as error:
                row = dict(status="corrupt" if mode == "audit" else "failed",
                           detail=f"Left unchanged. {error}")
                log(f"[warning] Metadata {mode} skipped {path}: {error}")
                if mode != "audit":
                    summary.scan_complete = False
            row["source"] = str(path)
            summary.items.append(row)
            counts[row["status"]] += 1
            counts.update(row.get("findings", []))
            counts["restorable"] += int(bool(row.get("restorable")))
            if progress_fn:
                progress_fn(index, total)

        if summary.scan_complete:
            with db:
                db.execute("INSERT OR REPLACE INTO previews VALUES (?, ?, ?)",
                           (str(root), summary.scanned_at, json.dumps(summary.items)))
    summary.scanned = len(summary.items)
    summary.counts = dict(counts)
    summary.metadata_stamped = counts["repaired"]
    summary.corrupt = counts["corrupt"]
    summary.already_correct = counts["healthy"]
    results = ", ".join(f"{key.replace('_', ' ')} {value}" for key, value in sorted(counts.items()) if value)
    unit = "PDF" if summary.scanned == 1 else "PDFs"
    log(f"[summary] Metadata {mode} · {summary.scanned} {unit}" + (f" · {results}" if results else ""))
    return summary
