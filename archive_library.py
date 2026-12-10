"""Destination inventory, coverage, and safe organizer planning."""
from __future__ import annotations

import datetime
from inspect import signature as get_signature
import json
import os
import re
from archive_storage import atomic_json, publish_file
import threading
from pathlib import Path


def pdf_metadata(app, path: Path) -> dict[str, str]:
    if not app._PYPDF_AVAILABLE:
        return {}
    try:
        with path.open("rb") as stream:
            info = app.pypdf.PdfReader(stream, strict=False).metadata or {}
        return {str(k): str(v) for k, v in info.items() if v is not None}
    except Exception:
        return {}


def pdf_sha256(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def identity_for_library_file(app, path: Path, hint_prefix: str | None = None):
    # Normalize punctuation in publication titles (for example
    # Classic-Trains) before deciding whether a user hint may be used.
    normalized = re.sub(r"[^a-z0-9]+", " ", path.stem.casefold())
    matches = []
    for prefix, title in app.PREFIX_TO_TITLE.items():
        title = "Trains Magazine" if prefix == "TRN" else title
        normalized_title = re.sub(r"[^a-z0-9]+", " ", title.casefold()).strip()
        if (re.search(rf"(?<![A-Za-z0-9]){re.escape(prefix)}(?![A-Za-z0-9])", path.stem, re.I)
                or normalized_title in normalized):
            matches.append(prefix)
    explicit = matches[0] if matches else app._publication_prefix(str(path))
    conflicting_publications = len(set(matches)) > 1
    prefix = explicit or hint_prefix
    parsed = app.parse_pdf_filename(str(path), prefix) if prefix else None
    if conflicting_publications:
        return None, None, None, path.stem, True
    if parsed:
        return prefix, parsed[1], parsed[2], parsed[0], conflicting_publications
    stem_prefix = app._guess_prefix(path.stem)
    if stem_prefix:
        return stem_prefix, None, None, path.stem, True
    return prefix, None, None, path.stem, True


def library_schedule(app, prefix: str, years: dict[str, set[str]], year: int):
    today = datetime.date.today()
    if year > today.year or year < {"MRR": 1934, "TRN": 1941, "CTR": 2000}.get(prefix, 0):
        return "unknown", []
    if prefix in app.PREFIX_ISSUE_MONTHS:
        return "known", list(app.PREFIX_ISSUE_MONTHS[prefix])
    if prefix in app.SEASONAL_PREFIXES:
        return "unknown", []
    # The November 2022 publisher masthead lists six paired issues.
    # Avoid guessing a monthly schedule for other Classic Toy Trains years.
    if prefix == "CTT":
        return ("known", list(app.ALL_MONTHS)[::2]) if year == 2022 else ("unknown", [])
    if prefix in {"MRR", "TRN"}:
        return "known", list(app.ALL_MONTHS)
    inferred = app._detect_issue_frequency(years)
    if inferred:
        return "inferred", inferred
    return "unknown", []


def organize_pdfs(
    app, source_dir: str, dest_dir: str, hint_prefix: str | None = None,
    log_fn=None, progress_fn=None, cancel_event: threading.Event | None = None,
    status_fn=None, *, mode="move", stamp_metadata=True, force_recheck=False,
    start_year=None, end_year=None, preview_copy=False, pause_event=None,
):
    """Scan or organize a PDF inbox against the full destination library."""
    # Resolve shared parsing, metadata, and validation functions at call time so
    # compatibility wrappers and test overrides in trains_app remain effective.
    OrganizeSummary = app.OrganizeSummary
    _BASE_DIR = app._BASE_DIR
    logger = app.logger
    _verify_pdf = app._verify_pdf
    _identity_for_library_file = lambda path, hint=None: identity_for_library_file(app, path, hint)
    _library_schedule = lambda prefix, years, year: library_schedule(app, prefix, years, year)
    _stamp_pdf_metadata = app._stamp_pdf_metadata
    _issue_metadata = app._issue_metadata
    _title_from_filename = app._title_from_filename
    _pdf_metadata = lambda path: pdf_metadata(app, path)
    _pdf_sha256 = pdf_sha256
    PREFIX_TO_TITLE = app.PREFIX_TO_TITLE
    PREFIX_ISSUE_MONTHS = app.PREFIX_ISSUE_MONTHS
    SEASONAL_PREFIXES = app.SEASONAL_PREFIXES
    ALL_MONTHS = app.ALL_MONTHS
    MONTH_NUM_FROM_NAME = app.MONTH_NUM_FROM_NAME
    _detect_issue_frequency = app._detect_issue_frequency
    try:
        signature = get_signature(_stamp_pdf_metadata)
        stamp_accepts_extended = (
            "prefix" in signature.parameters
            or any(p.kind == p.VAR_KEYWORD for p in signature.parameters.values())
        )
    except (TypeError, ValueError):
        stamp_accepts_extended = True

    def apply_metadata(path, month, year, warn_fn, *, prefix=None, title=None):
        if stamp_accepts_extended:
            return _stamp_pdf_metadata(path, month, year, warn_fn=warn_fn,
                                       prefix=prefix, title=title, fill_missing=True)
        return _stamp_pdf_metadata(path, month, year, warn_fn=warn_fn)
    if mode not in {"move", "copy", "scan", "preview"}:
        raise ValueError("mode must be move, copy, scan, or preview")
    source, destination = Path(source_dir), Path(dest_dir)
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    summary = OrganizeSummary(mode=mode, source_dir=str(source), dest_dir=str(destination),
                              hint_prefix=hint_prefix, scanned_at=now,
                              journal_path=str(Path(_BASE_DIR) / "organize-journal.jsonl"))
    index_path = Path(_BASE_DIR) / "library-index.json"
    try:
        index_data = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    except Exception:
        index_data = {}
    cached_index = index_data.get("files", {}) if isinstance(index_data, dict) else {}

    def log(message):
        logger.info(message)
        if log_fn:
            log_fn(message)

    def walk(root):
        result = []
        if not root.is_dir():
            if root == source or mode == "scan" or root.exists():
                summary.scan_complete = False
                log(f"[error] Cannot scan folder: {root}")
            return result
        def onerror(error):
            summary.scan_complete = False
            log(f"[error] Could not scan {error.filename}: {error}")
        for folder, dirs, files in os.walk(root, onerror=onerror):
            if cancel_event is not None and cancel_event.is_set():
                summary.scan_complete = False
                break
            if root == source and source.resolve() != destination.resolve():
                dirs[:] = [d for d in dirs if (Path(folder) / d).resolve() != destination.resolve()]
            for name in files:
                if name.casefold().endswith(".pdf"):
                    result.append(Path(folder) / name)
        return result

    log(f"[stage] Scanning folders for PDFs.\nSource: {source}\nDestination: {destination}")
    candidates = walk(destination) if mode == "scan" else walk(source)
    candidates.sort()
    summary.scanned = len(candidates)
    if progress_fn:
        progress_fn(0, summary.scanned)
    log(f"[stage] Organizing {summary.scanned} PDFs.")
    hash_owner: dict[str, str] = {}
    cached_seen: set[str] = set()
    identity_months: dict[str, dict[str, set[str]]] = {}
    index_updates = {}

    def inspect(path: Path):
        try:
            stat = path.stat()
            key = str(path.resolve())
            current = index_updates.get(key)
            if current and (current["size"], current["mtime_ns"]) == (stat.st_size, stat.st_mtime_ns):
                return current["valid"], current["sha256"], current["metadata"]
            cached = cached_index.get(key, {})
            same = (not force_recheck and cached.get("size") == stat.st_size
                    and cached.get("mtime_ns") == stat.st_mtime_ns)
            if same:
                if key not in cached_seen:
                    summary.cached += 1
                    cached_seen.add(key)
                sha = cached.get("sha256")
                valid = bool(cached.get("valid"))
                meta = cached.get("metadata", {})
            else:
                valid = _verify_pdf(str(path))
                sha = _pdf_sha256(path) if valid else None
                meta = _pdf_metadata(path) if valid else {}
            row = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
                   "sha256": sha, "valid": valid, "metadata": meta}
            index_updates[key] = row
            return valid, sha, meta
        except OSError as error:
            summary.scan_complete = False
            log(f"[error] Could not inspect {path}: {error}")
            return False, None, {}

    planned = []
    for i, path in enumerate(candidates):
        if pause_event is not None:
            while not pause_event.wait(0.1):
                if cancel_event is not None and cancel_event.is_set():
                    break
        if cancel_event is not None and cancel_event.is_set():
            summary.scan_complete = False
            break
        if status_fn:
            status_fn(f"Inspecting PDF {i + 1} of {len(candidates)}: {path.name}")
        valid, sha, metadata = inspect(path)
        prefix, year, month, stem, ambiguous = _identity_for_library_file(path, hint_prefix)
        is_special = any(p.name.casefold() == "special issues" for p in path.parents)
        row = {"source": str(path), "destination": str(path), "prefix": prefix,
               "year": year, "month": month, "status": "present", "metadata": metadata,
               "detail": "", "duplicate_of": None, "sha256": sha, "conflict": False}
        if not valid:
            row.update(status="corrupt", detail="PDF is unreadable; preserved in place.")
            summary.corrupt += 1
        elif sha and sha in hash_owner:
            row.update(status="duplicate", duplicate_of=hash_owner[sha])
            summary.duplicates += 1
        elif sha:
            hash_owner[sha] = str(path)
        if ambiguous and not is_special:
            row.update(status="ambiguous", detail="Publication or issue date could not be identified safely.")
            summary.ambiguous += 1
            if not year or not month:
                summary.unrecognized += 1
                log(f"[unrecognized] {path.name}\nFile: {path}\nOutcome: Left in place.")
        elif not valid:
            log(f"[corrupt] {path.name}\nFile: {path}\nOutcome: Left in place; the PDF could not be read.")
        if prefix and year and not is_special and not ambiguous:
            identity_months.setdefault(prefix, {}).setdefault(year, set())
            if month and valid:
                identity_months[prefix][year].add(month)
        if is_special and valid:
            row.update(status="special", detail="Special edition kept separate from regular coverage.")
            if mode == "preview" and stamp_metadata and prefix:
                proposed = _issue_metadata(prefix, None, None, title=_title_from_filename(path.stem))
                row["metadata"] = {**metadata, **proposed}
                for key, value in metadata.items():
                    if key in proposed and str(value).strip():
                        row["metadata"][key] = value
            summary.items.append(row)
            if mode != "scan":
                planned.append((path, row, valid, ambiguous, is_special, stem))
            if progress_fn and mode == "scan":
                progress_fn(i + 1, len(candidates))
            continue
        if mode != "scan":
            planned.append((path, row, valid, ambiguous, is_special, stem))
        if mode == "preview" and stamp_metadata and valid and not ambiguous and prefix and year:
            proposed = _issue_metadata(prefix, month, year)
            row["metadata"] = {**metadata, **proposed}
            for key, value in metadata.items():
                if key in proposed and str(value).strip():
                    row["metadata"][key] = value
        summary.items.append(row)
        if progress_fn and mode == "scan":
            progress_fn(i + 1, len(candidates))

    # Apply inbox operations only after read-only inspection and only for safe identities.
    if mode in {"move", "copy", "preview"}:
        reserved = set()

        def with_progress():
            for index, operation in enumerate(planned, 1):
                yield operation
                if progress_fn:
                    progress_fn(index, len(planned))

        for path, row, valid, ambiguous, is_special, stem in with_progress():
            if pause_event is not None:
                while not pause_event.wait(0.1):
                    if cancel_event is not None and cancel_event.is_set():
                        break
            if cancel_event is not None and cancel_event.is_set():
                summary.scan_complete = False
                break
            if not valid or (ambiguous and not is_special) or not row["prefix"]:
                continue
            if is_special:
                try:
                    path.resolve().relative_to(destination.resolve())
                    target = path
                except ValueError:
                    target = destination / "Special Issues" / path.name
            else:
                target = destination / (row["year"] or "") / (stem + ".pdf") if row["year"] else destination / (stem + ".pdf")
            if path.resolve() == target.resolve():
                row["status"] = "present"
                summary.already_correct += 1
                if mode == "move" and stamp_metadata and row["prefix"] and (row["year"] or is_special):
                    warnings = []
                    updated = apply_metadata(
                        str(path), row["month"], row["year"], warn_fn=warnings.append,
                        prefix=row["prefix"],
                        title=_title_from_filename(path.stem) if is_special else None,
                    )
                    if updated:
                        summary.metadata_stamped += 1
                    row["metadata"] = _pdf_metadata(path)
                    if warnings:
                        row["detail"] = " ".join(warnings)
                log(f"[unchanged] {path.name}\nFile: {path}")
                continue
            exists = target.exists() or target in reserved
            if exists:
                target_valid = target.is_file() and _verify_pdf(str(target))
                same = target_valid and _pdf_sha256(target) == row["sha256"]
                if same and (mode == "copy" or (mode == "preview" and preview_copy)):
                    row.update(status="already_present", destination=str(target), duplicate_of=str(target))
                    summary.already_correct += 1
                    log(f"[already present] {path.name}\nFile: {path}\nExisting issue: {target}")
                    continue
                row.update(conflict=True, detail="Destination exists with different or unreadable content.")
            if mode == "preview":
                suggested = target
                number = 0
                while suggested.exists() or suggested in reserved:
                    number += 1
                    suggested = target.with_name(f"{target.stem}-{number}{target.suffix}")
                reserved.add(suggested)
                row["destination"] = str(suggested)
                row["status"] = "planned_copy" if preview_copy else "planned_move"
                row["conflict"] = bool(exists)
                row["detail"] = "Destination exists; apply will choose a safe suffixed path." if exists else ""
            elif mode in {"move", "copy"}:
                try:
                    actual = publish_file(str(path), str(target), copy=(mode == "copy"))
                except OSError as error:
                    summary.scan_complete = False
                    row.update(status="failed", detail=str(error))
                    log(f"[error] Could not publish {path}: {error}")
                    continue
                row["destination"] = str(actual)
                row["status"] = "copied" if mode == "copy" else "moved"
                summary.copied += int(mode == "copy")
                summary.moved += int(mode == "move")
                label = "conflict" if exists else ("moved" if mode == "move" else "copied")
                if stamp_metadata and (row["year"] or is_special):
                    warnings = []
                    updated = apply_metadata(
                        actual, row["month"], row["year"], warn_fn=warnings.append,
                        prefix=row["prefix"],
                        title=_title_from_filename(path.stem) if is_special else None,
                    )
                    if updated:
                        summary.metadata_stamped += 1
                    row["metadata"] = _pdf_metadata(Path(actual))
                    if warnings:
                        row["detail"] = " ".join(warnings)
                log(f"[{label}] {Path(actual).name}\nSource: {path}\nDestination: {actual}"
                    + (f"\nExisting issue: {target}\nOutcome: Both files preserved." if exists else "")
                    + (f"\nMetadata warning: {row['detail']}" if row["detail"] else ""))
                if mode == "move":
                    row["source"] = str(path)
                try:
                    with open(summary.journal_path, "a", encoding="utf-8") as journal:
                        journal.write(json.dumps({"timestamp": now, **row}, ensure_ascii=False) + "\n")
                except OSError as error:
                    log(f"[warning] Could not write organizer journal: {error}")

    # Refresh inventory from the resulting destination, so pre-existing files count.
    inventory_paths = sorted(walk(destination))
    hash_owner = {}
    inventory = []
    identity_months = {}
    for path in inventory_paths:
        while pause_event is not None and not pause_event.wait(0.1):
            if cancel_event is not None and cancel_event.is_set():
                break
        if cancel_event is not None and cancel_event.is_set():
            summary.scan_complete = False
            break
        valid, sha, metadata = inspect(path)
        prefix, year, month, _, ambiguous = _identity_for_library_file(path, hint_prefix)
        key = sha
        duplicate_of = hash_owner.get(key) if key else None
        if key and not duplicate_of:
            hash_owner[key] = str(path)
        row = {"source": str(path), "destination": str(path), "prefix": prefix,
               "year": year, "month": month,
               "status": "corrupt" if not valid else ("ambiguous" if ambiguous else "present"),
               "metadata": metadata, "detail": "" if valid else "PDF is unreadable.",
               "duplicate_of": duplicate_of if duplicate_of != str(path) else None,
               "sha256": sha, "conflict": False}
        inventory.append(row)
        is_special = any(parent.name.casefold() == "special issues" for parent in path.parents)
        if prefix and year and not is_special and not ambiguous:
            identity_months.setdefault(prefix, {}).setdefault(year, set())
            if month and valid:
                identity_months[prefix][year].add(month)
    summary.inventory = inventory
    summary.duplicates = max(summary.duplicates, sum(bool(r["duplicate_of"]) for r in inventory))
    # Coverage includes observed years, optional explicit range, and absent middle years.
    prefixes = {p for p in identity_months if p}
    if hint_prefix:
        prefixes.add(hint_prefix.upper())
    for prefix in sorted(prefixes):
        years_found = identity_months.get(prefix, {})
        parsed_years = [int(y) for y in years_found if y.isdigit()]
        first = int(start_year) if start_year is not None else (min(parsed_years) if parsed_years else None)
        last = int(end_year) if end_year is not None else (max(parsed_years) if parsed_years else None)
        if first is None or last is None or last < first:
            continue
        for yr in range(first, last + 1):
            year = str(yr)
            schedule, expected = _library_schedule(prefix, years_found, yr)
            today = datetime.date.today()
            if yr == today.year:
                expected = [m for m in expected if int(MONTH_NUM_FROM_NAME[m]) <= today.month]
            present = sorted(years_found.get(year, set()), key=lambda m: MONTH_NUM_FROM_NAME.get(m, 99))
            missing = [] if schedule == "unknown" else [m for m in expected if m not in present]
            summary.coverage.append({"prefix": prefix, "year": year, "schedule": schedule,
                                     "present": present, "missing": missing})
            summary.missing_by_prefix_year.setdefault(prefix, {})[year] = missing
            label = f"{prefix} {year}: " + ("schedule unknown/seasonal; completeness not inferred" if schedule == "unknown" else ("complete" if not missing else f"missing {missing}"))
            if not summary.scan_complete:
                label += " (partial scan; coverage reflects processed files)"
            summary.report.append(label)
            log(f"[coverage] {label}")
    if not summary.scan_complete and not summary.coverage:
        log("[coverage] Partial scan. No reliable coverage is available.")
    # Save an indexed verification cache. The library itself remains read-only in scan/preview.
    try:
        atomic_json(index_path, {"version": 1, "files": index_updates})
    except OSError as error:
        log(f"[warning] Could not save the library index: {error}")
    summary.conflicts = sum(bool(row["conflict"]) for row in summary.items)
    if status_fn:
        status_fn("Checking issue coverage")
    log("[stage] Checking issue coverage.")
    return summary
