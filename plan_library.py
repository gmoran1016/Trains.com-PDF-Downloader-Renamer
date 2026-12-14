"""Read-only local track-plan inventory. No browser, account or destination writes."""
from __future__ import annotations

import base64
from contextlib import closing
from io import BytesIO
import json
import os
from pathlib import Path
import re

import pypdfium2 as pdfium

from archive_library import pdf_sha256


# Reports are saved in full for each run. Bound the image payload even when a
# folder contains thousands of files, and share previews across exact copies.
PREVIEW_BUDGET = 12 * 1024 * 1024
PREVIEW_EDGE = 208

_SCALES = ("HOn30", "HOn3", "HOn2", "On30", "On3", "Sn3", "Nn3", "O-27",
           "HO", "OO", "TT", "O", "N", "G", "S", "Z")
_NAMES = {s.casefold(): s for s in _SCALES}
_SCALE = r"(?<!\w)(" + "|".join(_SCALES) + r")(?!\w)"
_LABELED = re.compile(r"\b(?:scale|gauge)\s*[:=-]?\s*" + _SCALE, re.I)
_SUFFIX = re.compile(_SCALE + r"[-\s]+(?:scale|gauge)\b", re.I)
_BARE = re.compile(_SCALE, re.I)
_NUMBER = r"\d{1,3}(?:\.\d+)?"
_INCHES = r'(?:"|″|”|inches\b|inch\b|in\b\.?)'
_FEET = r"(?:'|′|’|feet\b|foot\b|ft\.?)"
_UNIT = rf"(?:{_FEET}(?:[ ,\-]*{_NUMBER}\s*{_INCHES})?|{_INCHES}|mm\b|cm\b|m\b)"
_LENGTH = rf"{_NUMBER}(?:\s*{_UNIT})?"
_SIZE = re.compile(rf"(?<![\d.])({_LENGTH})\s*(?:×|x|by)\s*({_LENGTH})(?![\d.])", re.I)
_TITLE = re.compile(r"^\s*(?:layout name|name|title)\s*:\s*(.+)$", re.I | re.M)
_METADATA = ("Title", "Subject", "Keywords", "Scale", "Dimensions", "LayoutDimensions")


def _clean(text) -> str:
    return " ".join(text.split())[:300] if isinstance(text, str) else ""


def _scale(text: str, *, allow_bare: bool) -> str:
    text = text.replace("_", " ")
    match = _LABELED.search(text) or _SUFFIX.search(text)
    if not match and allow_bare:
        # A single letter in a name (e.g. "B & O") is not a scale.
        match = next((m for m in _BARE.finditer(text)
                      if len(m[1]) > 1 or m.start() == 0), None)
    return _NAMES[match[1].casefold()] if match else ""


def _dimensions(text: str, *, page: bool = False) -> str:
    text = text.replace("_", " ")
    for match in _SIZE.finditer(text):
        # A bare pair of numbers in the drawing could be lumber, track or a
        # grid reference. Prefer the layout data block on the printed page.
        if page and not re.search(r"(?:size|dimensions|layout|area)\s*[:=-]?\s*$",
                                  text[max(0, match.start() - 30):match.start()], re.I):
            continue
        return f"{_clean(match[1])} × {_clean(match[2])}"
    return ""


def _catalog(folder: Path, log) -> dict[Path, dict]:
    """Consult only the mapping's metadata, never open paths supplied by it."""
    index = folder / "track_plans.json"
    try:
        data = json.loads(index.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (ValueError, OSError) as error:
        log(f"[warning] Could not read {index}: {error}")
        return {}
    records = {}
    if isinstance(data, dict):
        for record in data.values():
            if isinstance(record, dict) and isinstance(record.get("path"), str):
                # The downloader saves a flat folder. Match the basename so
                # the catalog still applies after moving the entire folder.
                name = record["path"].replace("\\", "/").split("/")[-1]
                records[folder / name] = record
    return records


def _preview(page) -> str:
    stream = BytesIO()
    scale = PREVIEW_EDGE / max(page.get_size())
    with closing(page.render(scale=scale, limit_image_cache=True)) as bitmap:
        with bitmap.to_pil() as image:
            image.save(stream, format="JPEG", quality=68, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(stream.getvalue()).decode("ascii")


def _inspect(path: Path, record: dict, budget: int) -> dict:
    with pdfium.PdfDocument(path) as document:
        if not len(document):
            raise ValueError("PDF has no pages")
        meta = {key: _clean(document.get_metadata_value(key)) for key in _METADATA}
        page = document[0]
        text = ""
        try:
            with closing(page.get_textpage()) as content:
                count = min(content.count_chars(), 16_384)
                if count:
                    text = content.get_text_range(count=count)
        except pdfium.PdfiumError:
            pass  # A page without readable text may still have a usable preview.
        printed_title = _TITLE.search(text)
        title = (_clean(record.get("title")) or meta["Title"]
                 or (printed_title and _clean(printed_title[1])) or path.stem)
        fields = (title, meta["Title"], meta["Subject"], meta["Keywords"], path.stem)
        scale = (_clean(record.get("scale")) or meta["Scale"] or _scale(text, allow_bare=False)
                 or next(filter(None, (_scale(s, allow_bare=True) for s in fields)), ""))
        dimensions = (_clean(record.get("dimensions")) or meta["LayoutDimensions"]
                      or meta["Dimensions"] or _dimensions(text, page=True)
                      or next(filter(None, map(_dimensions, fields)), ""))
        item = dict(path=str(path), title=title, scale=scale, dimensions=dimensions, status="indexed")
        if budget > 0:
            try:
                thumbnail = _preview(page)
                if len(thumbnail) <= budget:
                    item["thumbnail"] = thumbnail
            except Exception:
                item["detail"] = "Could not render the first page."
        return item


def scan_plan_library(root: Path, *, checkpoint, status, progress, log) -> dict:
    """Index real PDFs beneath root, preserving partial results on cancellation."""
    paths = []
    records = {}
    complete = True

    def walk_error(error):
        nonlocal complete
        complete = False
        log(f"[error] Cannot scan track plan folder: {error}")

    status("Looking for local track plans…")
    for folder, dirs, files in os.walk(root, onerror=walk_error):
        if not checkpoint():
            complete = False
            break
        base = Path(folder)
        # os.walk skips directory symlinks, but Windows junctions are distinct.
        if hasattr(os.path, "isjunction"):
            dirs[:] = [d for d in dirs if not os.path.isjunction(base / d)]
        if "track_plans.json" in files and not (base / "track_plans.json").is_symlink():
            records.update(_catalog(base, log))
        paths.extend(base / f for f in files if f.lower().endswith(".pdf")
                     and not (base / f).is_symlink())

    items = []
    seen = {}
    duplicates = unreadable = 0
    budget = PREVIEW_BUDGET
    # Prefer the named download over an arbitrarily named copy in another folder.
    paths.sort(key=lambda path: (path not in records, path))
    for path in paths:
        if not checkpoint():
            complete = False
            break
        status(f"Reading plan {len(items) + 1} of {len(paths)} · {path.name}")
        record = records.get(path, {})
        try:
            digest = pdf_sha256(path)
            original = seen.get(digest)
            if original:
                duplicates += 1
                item = dict(path=str(path), title=_clean(record.get("title")) or original["title"],
                            scale=original["scale"], dimensions=original["dimensions"],
                            status="duplicate", duplicate_of=original["path"])
            else:
                item = _inspect(path, record, budget)
                seen[digest] = item
                budget -= len(item.get("thumbnail", ""))
                if "thumbnail" not in item and "detail" not in item:
                    budget = 0
                    item["detail"] = "Preview omitted to keep the report small."
        except Exception as error:
            unreadable += 1
            item = dict(path=str(path), title=_clean(record.get("title")) or path.stem,
                        status="unreadable", detail="Could not read this PDF.")
            log(f"[warning] Cannot read {path}: {error}")
        items.append(item)
        progress(len(items), len(paths))

    complete = complete and checkpoint()
    log(f"[summary] {'Scanned' if complete else 'Partial scan of'} {len(items)} track plan PDFs. "
        f"{duplicates} exact duplicates, {unreadable} unreadable. Files unchanged.")
    return dict(mode="plan-library", dest_dir=str(root), scanned=len(items), duplicates=duplicates,
                corrupt=unreadable, scan_complete=complete, incomplete=not complete, items=items)
