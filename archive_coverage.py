"""Build edition-level coverage from filenames, cached catalogs and user choices."""
from __future__ import annotations

from collections import defaultdict
import datetime
import json
import os
import re
from pathlib import Path

import archive_history


def edition_months(app, name, month):
    """Return the single date key or both months of a combined issue."""
    names = {key.casefold(): key for key in app.ALL_MONTHS}
    names.update({key[:3].casefold(): key for key in app.ALL_MONTHS})
    names["sept"] = "September"
    tokens = re.findall(r"[a-z]+", name.casefold())
    for first, second in zip(tokens, tokens[1:]):
        if first in names and second in names:
            a, b = names[first], names[second]
            if month in (a, b) and app.MONTH_NUM_FROM_NAME[b] == app.MONTH_NUM_FROM_NAME[a] + 1:
                return [a, b]
    return [month]


def refresh(app, db, prefix, cookies_path, summary, log, status, cancel, pause):
    """Never replace the last good catalog on partial discovery or cancellation."""
    def stopped():
        while pause is not None and not pause.wait(0.1):
            if cancel is not None and cancel.is_set():
                return True
        return cancel is not None and cancel.is_set()

    source = next(m["url"] for m in app.MAGAZINES.values() if m["prefix"] == prefix)
    browser = app.MagazineDownloader(app._BASE_DIR, headless=True, log_fn=log, stop_requested=stopped)
    try:
        browser.stage = status
        if cookies_path and (cookies := app.load_cookies(cookies_path)):
            browser.add_cookies(cookies)
        links = browser.collect_all_issue_links(source, max_pages=5000, hint_prefix=prefix)
        if stopped() or getattr(browser, "next_archive_page", None):
            raise ValueError("Catalog discovery stopped before the last page")
        editions = defaultdict(dict)
        skipped = 0
        for url in links:
            slug = app._issue_slug_from_url(url)
            parsed = app.parse_pdf_filename(slug + ".pdf", prefix)
            if parsed and parsed[2]:
                _, year, month = parsed
                editions[year][month] = edition_months(app, slug, month)
            else:
                skipped += 1
        if not editions:
            raise ValueError("No dated magazine issues were identified")
        if skipped:
            log(f"[warning] {skipped} undated catalog entries could not be compared.")
        db.execute("INSERT OR REPLACE INTO catalogs VALUES(?,?,?,?)",
                   (archive_history.location(summary.dest_dir), prefix, summary.scanned_at, json.dumps(editions)))
        log(f"[coverage] Compared {sum(map(len, editions.values()))} dated issues for {prefix}.")
    finally:
        browser.close()


def remembered(app, root):
    """Only read permanent no-PDF outcomes for this library, never login failures."""
    targets = {os.path.normcase(os.path.abspath(root))}
    targets.update(os.path.normcase(os.path.abspath(root / p)) for p in app.PREFIX_TO_TITLE)
    for key in app.load_progress().get("unavailable_scoped", []):
        try:
            entry = json.loads(key)
            if entry["flat"] or entry["destination"] not in targets:
                continue
            for spec in app.MAGAZINES.values():
                if entry["url"].startswith(spec["url"]):
                    prefix = spec["prefix"]
                    parsed = app.parse_pdf_filename(app._issue_slug_from_url(entry["url"]) + ".pdf", prefix)
                    if parsed and parsed[2]:
                        yield prefix, parsed[1], parsed[2]
        except (ValueError, TypeError, KeyError, AttributeError):
            continue


def build(app, db, summary, root, start_year, end_year, hint, catalog_prefix, change, log):
    known = set()
    conflicts = defaultdict(set)
    files = defaultdict(list)
    dates = defaultdict(set)
    for row in summary.inventory:
        prefix, year, month = row["prefix"], row["year"], row["month"]
        if not prefix or not year or row.get("special") or row["status"] == "ambiguous":
            continue
        known.add((prefix, year))
        if month:
            key = (prefix, year, month)
            files[key].append(row)
            if row["sha256"]:
                dates[row["sha256"]].add(key)

    for key, rows in files.items():
        for row in rows:
            if len(dates[row["sha256"]]) > 1:
                row.update(status="date conflict", detail="Identical contents have different issue dates. Check the covers.")
                conflicts[key].add(row["sha256"])
    if conflicts:
        log(f"[warning] {len(conflicts)} issue dates share PDF contents. Review these files before counting them.")

    prefixes = {p for p, _ in known}
    prefixes.update(p for p, in db.execute("SELECT prefix FROM catalogs WHERE root=?",
                                         (archive_history.location(root),)))
    if hint:
        prefixes.add(hint.upper())
    if catalog_prefix:
        prefixes.add(catalog_prefix)
    exceptions = archive_history.exclusions(db, root, change if summary.scan_complete else None)
    unavailable = set(remembered(app, root))
    today = datetime.date.today()
    for prefix in sorted(prefixes):
        checked, catalog = archive_history.catalog(db, root, prefix)
        if checked:
            summary.catalog_dates[prefix] = checked
        years = {y: set() for p, y in known if p == prefix}
        for (p, y, m), rows in files.items():
            if p == prefix and any(r["status"] == "present" for r in rows):
                years[y].add(m)
        observed = [int(y) for y in years.keys() | catalog.keys()]
        first = start_year if start_year is not None else min(observed, default=None)
        last = end_year if end_year is not None else max(observed, default=None)
        if first is None or last is None:
            continue
        for yr in range(int(first), int(last) + 1):
            year = str(yr)
            schedule, expected = app._library_schedule(prefix, years, yr)
            if yr == today.year:
                expected = [m for m in expected if app.MONTH_NUM_FROM_NAME[m] <= today.month]
            editions = catalog.get(year, {})
            if editions:
                schedule = "catalog"
                expected = list(editions)
            else:
                editions = {}
                if prefix == "CTT" and year == "2022":
                    editions = {m: app.ALL_MONTHS[i:i+2] for i,m in enumerate(app.ALL_MONTHS) if i % 2 == 0}
                for month in app.ALL_MONTHS:
                    for row in files.get((prefix, year, month), []):
                        pair = edition_months(app, Path(row["source"]).stem, month)
                        if len(pair) > 1 and not any(pair == group for group in editions.values()):
                            editions[month] = pair
            aliases = {alias: m for m, group in editions.items() for alias in group}
            expected = {aliases.get(m, m) for m in expected}
            found = {aliases.get(m, m) for m in years.get(year, set())}
            row = dict(prefix=prefix, year=year, schedule=schedule,
                       combined={k: v for k, v in editions.items() if len(v) > 1},
                       present=[], missing=[], damaged=[], review=[], unavailable=[], intentional=[])
            for m in app.ALL_MONTHS:
                if aliases.get(m, m) != m:
                    continue
                keys = [(prefix, year, mo) for mo in editions.get(m, [m])]
                entries = [i for key in keys for i in files.get(key, [])]
                if m in found:
                    row["present"].append(m)
                    continue
                if any(key in conflicts for key in keys):
                    row["review"].append(m)
                    continue
                if entries:
                    row["damaged"].append(m)
                reason = next((exceptions[k] for k in keys if k in exceptions),None)
                if not reason and any(key in unavailable for key in keys):
                    reason = "unavailable"
                if reason in ("intentional", "unavailable"):
                    row[reason].append(m)
                elif m in expected or entries or reason == "retry":
                    row["missing"].append(m)
            summary.coverage.append(row)
            missing = row["missing"]
            summary.missing_by_prefix_year.setdefault(prefix, {})[year] = missing
            label = f"{prefix} {year}: "
            if schedule == "unknown":
                label += "schedule unknown/seasonal; completeness not inferred"
            elif missing:
                label += f"missing {missing}"
            elif row["review"] or row["unavailable"] or row["intentional"]:
                label += "no pending downloads"
            else:
                label += "complete"
            if row["review"]:
                label += f" · {len(row['review'])} dates need review"
            for kind in ("intentional", "unavailable"):
                if row[kind]:
                    label += f" · {kind} {row[kind]}"
            if not summary.scan_complete:
                label += " (partial scan; coverage reflects processed files)"
            summary.report.append(label)
            log(f"[coverage] {label}")
    if not summary.scan_complete and not summary.coverage:
        log("[coverage] Partial scan. No reliable coverage is available.")
