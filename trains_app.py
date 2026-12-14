#!/usr/bin/env python3
"""Download and PDF engine used by the Trains.com Archive desktop worker."""

import sys
import os
import io
import json
import re
import shutil
import time
import logging
import random
import datetime
import threading
import tempfile
from calendar import month_name, month_abbr as _month_abbr
from pathlib import Path
from email.utils import parsedate_to_datetime
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from archive_http import TrainsSession, UnsafeURL, is_approved_media_url
from archive_storage import atomic_json, publish_file, redact, state_lock

try:
    import pypdf
    from pypdf.generic import DecodedStreamObject, NameObject
    from pypdf._utils import parse_iso8824_date
    from pypdf.xmp import DC_NAMESPACE, PDF_NAMESPACE, RDF_NAMESPACE, XMP_NAMESPACE, XmpInformation
    _PYPDF_AVAILABLE = True
except ImportError:
    _PYPDF_AVAILABLE = False

from PyQt5.QtCore import pyqtSignal, QObject, QThread

# ------------------------------------------------------------------------------
# Base directory — next to the .exe when frozen, next to the script otherwise
# ------------------------------------------------------------------------------
_DATA_DIR_OVERRIDE = os.environ.get("TRAINS_DATA_DIR")
if _DATA_DIR_OVERRIDE:
    _BASE_DIR = os.path.abspath(os.path.expanduser(_DATA_DIR_OVERRIDE))
    os.makedirs(_BASE_DIR, exist_ok=True)
elif getattr(sys, "frozen", False):
    _BASE_DIR = os.path.dirname(sys.executable)
else:
    _BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ------------------------------------------------------------------------------
# Logging
# ------------------------------------------------------------------------------
LOG_FILE = os.path.join(_BASE_DIR, "trains_downloader.log")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)


class _RedactingFilter(logging.Filter):
    def filter(self, record):
        try:
            record.msg = redact(record.getMessage())
            record.args = ()
        except Exception:
            record.msg = "[log message redacted]"
            record.args = ()
        return True


for _handler in logging.getLogger().handlers:
    _handler.addFilter(_RedactingFilter())

# ------------------------------------------------------------------------------
# Constants
# ------------------------------------------------------------------------------
MAGAZINES = {
    "Model Railroader": {
        "url": "https://www.trains.com/mrr/magazine/",
        "prefix": "MRR",
    },
    "Trains Magazine": {
        "url": "https://www.trains.com/trn/magazine/",
        "prefix": "TRN",
    },
    "Classic Toy Trains": {
        "url": "https://www.trains.com/ctt/magazine/",
        "prefix": "CTT",
    },
    "Classic Trains": {
        "url": "https://www.trains.com/ctr/magazine/",
        "prefix": "CTR",
    },
    "Garden Railways": {
        "url": "https://www.trains.com/grw/magazine/",
        "prefix": "GRW",
    },
}
MAGAZINE_SCHEDULE = {
    "Model Railroader": "Monthly",
    "Trains Magazine": "Monthly",
    "Classic Toy Trains": "Monthly",
    "Classic Trains": "Quarterly",
    "Garden Railways": "Seasonal / archived",
}

# Path segments that are not individual issue pages
_NON_ISSUE_SLUGS = frozenset({
    "current-issue", "special-issues", "staff", "annual-index",
    "contributor-guidelines", "archive-access", "subscription-plans",
    "subscriptions", "page", "index",
})

DEFAULT_COOKIES_FILE = os.path.join(_BASE_DIR, "session_cookies.json")
PROGRESS_FILE       = os.path.join(_BASE_DIR, "download_progress.json")
SPECIAL_ISSUES_FILE = os.path.join(_BASE_DIR, "special_issues.json")
SETTINGS_FILE       = os.path.join(_BASE_DIR, "settings.json")
TRACK_PLAN_DATABASE_URL = (
    "https://www.trains.com/mrr/how-to/track-plan-database/"
)
DOWNLOAD_TIMEOUT = 120   # seconds to wait for a PDF download
LOGIN_TIMEOUT = 300      # seconds to wait for manual login (5 min)
TRACK_PLAN_REQUEST_DELAY = 0.35
ARCHIVE_REQUEST_DELAY = 2.0
ARCHIVE_BLOCK_RETRY_DELAY = 60.0
HTTP_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/140.0.0.0 Safari/537.36"
)

OUTCOME_IDLE = "idle"
OUTCOME_RUNNING = "running"
OUTCOME_SUCCESS = "success"
OUTCOME_FAILED = "failed"
OUTCOME_CANCELLED = "cancelled"
OUTCOME_NO_RESULTS = "no-results"


class ArchiveScanError(RuntimeError):
    """Raised when an archive page cannot be trusted as a usable archive."""

    def __init__(self, message: str, partial_links: list[str] | None = None):
        super().__init__(message)
        self.partial_links = list(partial_links or [])


class ArchiveRedirectError(ArchiveScanError):
    """Raised when an archive request lands on an unrelated URL."""


class ArchiveAccessError(ArchiveScanError):
    """Raised for a browser access block, rather than a failed driver connection."""


class TrackPlanAccessError(ArchiveScanError):
    """Raised when a track plan page redirects to an access or login screen."""


class _AnchorParser(HTMLParser):
    """Extract visible anchor text and hrefs without adding an HTML dependency."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self._href is not None:
            self.links.append((self._href, " ".join(self._text).strip()))
            self._href = None
            self._text = []


def _extract_anchor_links(html: str, base_url: str) -> list[tuple[str, str]]:
    parser = _AnchorParser()
    parser.feed(html or "")
    parser.close()
    return [
        (urljoin(base_url, href.strip()), text)
        for href, text in parser.links
        if href and href.strip()
    ]


def _is_trains_https_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return (
            parts.scheme.lower() == "https"
            and parts.hostname is not None
            and parts.hostname.lower().rstrip(".") in {"trains.com", "www.trains.com"}
            and parts.port in (None, 443)
            and parts.username is None
            and parts.password is None
        )
    except ValueError:
        return False


def _extract_track_plan_listing(
    html: str,
    base_url: str = TRACK_PLAN_DATABASE_URL,
) -> tuple[list[str], int]:
    """Return unique track plan pages and the largest pagination number."""
    base_path = urlsplit(TRACK_PLAN_DATABASE_URL).path.rstrip("/") + "/"
    plan_urls: list[str] = []
    max_page = 1

    for href, _text in _extract_anchor_links(html, base_url):
        parts = urlsplit(href)
        if parts.netloc.lower() not in ("www.trains.com", "trains.com"):
            continue
        if not parts.path.startswith(base_path):
            continue

        suffix = parts.path[len(base_path):].strip("/")
        if not suffix:
            continue
        segments = suffix.split("/")
        if len(segments) == 2 and segments[0].lower() == "page" \
                and segments[1].isdigit():
            max_page = max(max_page, int(segments[1]))
        elif len(segments) == 1 and segments[0].lower() not in {
            "page", "tag", "category", "author",
        }:
            canonical = _canonical_url(href)
            if canonical not in plan_urls:
                plan_urls.append(canonical)

    return plan_urls, max_page


def _extract_track_plan_pdf_url(
    html: str,
    plan_url: str,
) -> str | None:
    """Find the PDF link belonging to an individual track plan page."""
    pdf_links: list[tuple[str, str]] = []
    for href, text in _extract_anchor_links(html, plan_url):
        parts = urlsplit(href)
        if parts.scheme.lower() != "https" \
                or parts.netloc.lower() not in ("www.trains.com", "trains.com") \
                or not parts.path.lower().endswith(".pdf"):
            continue
        candidate = (href, text.strip().lower())
        if candidate not in pdf_links:
            pdf_links.append(candidate)

    track_plan_links = [
        href for href, text in pdf_links
        if "track plan" in text and "pdf" in text
    ]
    if len(track_plan_links) == 1:
        return track_plan_links[0]
    if not track_plan_links and len(pdf_links) == 1:
        return pdf_links[0][0]
    return None


def _track_plan_pdf_filename(pdf_url: str) -> str:
    from urllib.parse import unquote

    filename = os.path.basename(unquote(urlsplit(pdf_url).path))
    filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", filename).strip(" .")
    if not filename:
        filename = "track-plan.pdf"
    if not filename.lower().endswith(".pdf"):
        filename += ".pdf"
    return filename


def _download_track_plan_pdf(
    session,
    pdf_url: str,
    destination_dir: str,
    stop_requested,
) -> tuple[bool, str]:
    """Save a plan PDF under its original filename without magazine renaming."""
    import tempfile
    response = None
    temporary_path = None
    try:
        response = session.get(
            pdf_url,
            media=True,
            stream=True,
            timeout=DOWNLOAD_TIMEOUT,
        )
        response.raise_for_status()
        filename = _track_plan_pdf_filename(pdf_url)

        fd, temporary_path = tempfile.mkstemp(
            prefix=".track-plan-",
            suffix=".download",
            dir=destination_dir,
        )
        with os.fdopen(fd, "wb") as output:
            for chunk in response.iter_content(chunk_size=65536):
                if stop_requested():
                    return False, "cancelled"
                if chunk:
                    output.write(chunk)

        if not _verify_pdf(temporary_path):
            return False, f"Downloaded file is not a valid PDF: {filename}"

        destination = publish_file(
            temporary_path, os.path.join(destination_dir, filename)
        )
        temporary_path = None
        return True, destination
    except Exception as exc:
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        if status_code in (401, 403):
            return False, f"Access denied (HTTP {status_code}) while downloading PDF"
        return False, redact(f"PDF download failed: {exc}")
    finally:
        if response is not None:
            response.close()
        if temporary_path and os.path.exists(temporary_path):
            try:
                os.unlink(temporary_path)
            except OSError:
                pass


def _canonical_url(url: str) -> str:
    """Normalize a Trains.com URL without retaining filters or fragments."""
    parts = urlsplit((url or "").strip())
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if path != "/":
        path = path.rstrip("/") + "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, "", ""))


def cancel_pending_futures(pending: dict) -> int:
    """Cancel futures that have not started and return the number cancelled."""
    cancelled = 0
    for future in list(pending):
        try:
            if future.cancel():
                cancelled += 1
        except Exception:
            logger.debug("Unable to cancel pending future", exc_info=True)
    return cancelled

# ------------------------------------------------------------------------------
# Cookie utilities
# ------------------------------------------------------------------------------

def _report_state_write_failure(label: str, path: str, error: Exception, log_fn=None) -> None:
    message = (
        f"[error] Could not save {label} to {redact(path)}: {redact(error)}. "
        "Check folder permissions and free disk space; the previous state was preserved."
    )
    logger.error(message)
    if log_fn:
        log_fn(message)


def save_cookies_json(cookies: list, path: str, log_fn=None) -> bool:
    try:
        atomic_json(path, cookies)
    except Exception as error:
        _report_state_write_failure("saved session cookies", path, error, log_fn)
        return False
    logger.info("Saved %s cookies to %s", len(cookies), redact(path))
    return True


def load_cookies_json(path: str) -> list:
    """Load cookies from a JSON file."""
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.warning("Could not load JSON cookies from %s: %s", redact(path), redact(e))
        return []


def load_cookies(path: str) -> list:
    """Load cookies from a JSON file. Pickle format is not supported (insecure deserialization)."""
    if path.endswith(".pkl") or path.endswith(".pickle"):
        logger.warning(
            f"Pickle cookie files are not supported for security reasons. "
            f"Export your cookies as JSON instead: {redact(path)}"
        )
        return []
    return load_cookies_json(path)


# ------------------------------------------------------------------------------
# Progress tracking
# ------------------------------------------------------------------------------

def load_progress() -> dict:
    empty = {"completed": [], "completed_scoped": [], "unavailable_scoped": [], "failed": []}
    if os.path.exists(PROGRESS_FILE):
        try:
            with open(PROGRESS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return empty
            # Ensure required keys and tolerate legacy progress files.
            for key in empty:
                if not isinstance(data.get(key), list):
                    data[key] = []
            return data
        except Exception:
            pass
    return empty


def progress_key(issue_url: str, destination_dir: str, flat: bool) -> str:
    """Return a stable completion key scoped to the output location."""
    destination = os.path.normcase(os.path.abspath(os.path.normpath(destination_dir)))
    return json.dumps(
        {
            "destination": destination,
            "flat": bool(flat),
            "url": _canonical_url(issue_url),
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _is_progress_completed(progress: dict, issue_url: str,
                           destination_dir: str, flat: bool) -> bool:
    key = progress_key(issue_url, destination_dir, flat)
    return key in set(progress.get("completed_scoped", []))


def _record_progress_completion(progress: dict, issue_url: str,
                                scoped_key: str | None = None) -> None:
    progress.setdefault("completed", [])
    progress.setdefault("completed_scoped", [])
    if issue_url not in progress["completed"]:
        progress["completed"].append(issue_url)
    if scoped_key and scoped_key not in progress["completed_scoped"]:
        progress["completed_scoped"].append(scoped_key)


def _clear_progress_completion(progress: dict, issue_url: str,
                                scoped_key: str | None = None,
                                completed_set: set | None = None) -> bool:
    """Forget a completion record, retaining other destination scopes."""
    progress.setdefault("completed", [])
    progress.setdefault("completed_scoped", [])
    canonical_url = _canonical_url(issue_url)
    before = len(progress["completed_scoped"])

    def key_matches_url(value: object) -> bool:
        if not isinstance(value, str):
            return False
        try:
            return _canonical_url(json.loads(value).get("url", "")) == canonical_url
        except (TypeError, ValueError, AttributeError):
            return False

    if scoped_key:
        progress["completed_scoped"] = [
            key for key in progress["completed_scoped"] if key != scoped_key
        ]
    else:
        progress["completed_scoped"] = [
            key for key in progress["completed_scoped"]
            if not key_matches_url(key)
        ]

    changed = len(progress["completed_scoped"]) != before
    if not any(key_matches_url(key) for key in progress["completed_scoped"]):
        previous_count = len(progress["completed"])
        progress["completed"] = [
            value for value in progress["completed"]
            if not isinstance(value, str)
            or _canonical_url(value) != canonical_url
        ]
        changed = changed or len(progress["completed"]) != previous_count
        if completed_set is not None:
            completed_set.difference_update(
                value for value in tuple(completed_set)
                if isinstance(value, str) and _canonical_url(value) == canonical_url
            )
    return changed


def _clear_stale_progress_completion(
    progress: dict,
    issue_url: str,
    destination_dir: str,
    prefix: str,
    flat: bool,
    existing_index: dict[tuple[str, str], list[Path]] | None = None,
    completed_set: set | None = None,
) -> bool:
    """Clear saved completion state only when the corresponding PDF is absent."""
    if not _is_progress_completed(progress, issue_url, destination_dir, flat):
        return False
    if issue_already_on_disk(
        issue_url, destination_dir, prefix, flat,
        existing_index=existing_index,
    ):
        return False
    key = progress_key(issue_url, destination_dir, flat)
    return _clear_progress_completion(
        progress, issue_url, key, completed_set=completed_set
    )


def save_progress(progress: dict, log_fn=None) -> bool:
    try:
        atomic_json(PROGRESS_FILE, progress)
    except Exception as e:
        _report_state_write_failure("download progress", PROGRESS_FILE, e, log_fn)
        return False
    return True


def load_special_issues() -> set:
    """Return the set of special-issue URLs already downloaded (survives cache clears)."""
    if os.path.exists(SPECIAL_ISSUES_FILE):
        try:
            with open(SPECIAL_ISSUES_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            pass
    return set()


def save_special_issues(urls: set, log_fn=None) -> bool:
    try:
        atomic_json(SPECIAL_ISSUES_FILE, sorted(urls))
    except Exception as e:
        _report_state_write_failure("special issue progress", SPECIAL_ISSUES_FILE, e, log_fn)
        return False
    return True


def load_settings(path: str = SETTINGS_FILE) -> dict:
    """Load UI settings from JSON. Returns {} on any error."""
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_settings(data: dict, path: str = SETTINGS_FILE, log_fn=None) -> bool:
    try:
        atomic_json(path, data)
    except Exception as e:
        _report_state_write_failure("settings", path, e, log_fn)
        return False
    return True


def _verify_pdf(path: str) -> bool:
    """Return True if the PDF at path is parseable without buffering the file."""
    if not _PYPDF_AVAILABLE:
        raise RuntimeError("PDF verification requires pypdf. Reinstall the app or its dependencies.")
    try:
        with open(path, "rb") as f:
            reader = pypdf.PdfReader(f, strict=False)
            return len(reader.pages) > 0
    except Exception:
        return False


def rename_and_move(src_path: str, dest_dir: str, hint_prefix: str | None,
                    flat: bool, log_fn,
                    issue_url: str | None = None) -> tuple[bool, str]:
    """
    Rename src_path per naming convention, move into dest_dir (or dest_dir/YYYY/),
    stamp metadata, verify integrity.
    Returns (True, dest_path) on success or (False, reason) on failure.
    """
    if not _verify_pdf(src_path):
        log_fn(f"  [corrupt] {os.path.basename(src_path)} — left in place")
        return False, "corrupt"

    issue_slug = _issue_slug_from_url(issue_url) if issue_url else None
    if issue_slug:
        issue_parsed = parse_pdf_filename(issue_slug + ".pdf", hint_prefix)
    else:
        issue_parsed = None
    parsed = issue_parsed or parse_pdf_filename(src_path, hint_prefix)
    if parsed:
        new_stem, year, mname = parsed
        target_dir = dest_dir if flat else os.path.join(dest_dir, year)
        os.makedirs(target_dir, exist_ok=True)
        dest = os.path.join(target_dir, new_stem + ".pdf")
    elif issue_slug:
        safe_slug = issue_slug or os.path.splitext(os.path.basename(src_path))[0]
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, safe_slug + ".pdf")
        mname = year = None
    else:
        mname = year = None
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, os.path.basename(src_path))

    dest = publish_file(src_path, dest)
    _stamp_issue_metadata(dest, hint_prefix, issue_url, mname, year, log_fn)

    if not _verify_pdf(dest):
        log_fn(f"  [corrupt] {os.path.basename(dest)} — preserved for inspection")
        return False, "corrupt"

    log_fn(f"  → {dest}")
    return True, dest


def fetch_pdf(url: str, dest_dir: str, hint_prefix: str | None,
              cookies: dict, flat: bool,
              download_dir: str, log_fn,
              issue_url: str | None = None,
              stop_requested=None) -> tuple[bool, str]:
    """
    Stream-download a PDF from a direct URL, save to download_dir,
    then rename/move/verify into dest_dir.
    Includes a short rate-limiting delay before the request.
    """
    import requests as _req
    response = None
    fd = None
    if stop_requested and stop_requested():
        return False, "cancelled"
    deadline = time.monotonic() + 0.5 + random.uniform(0, 1.0)
    while time.monotonic() < deadline:
        if stop_requested and stop_requested():
            return False, "cancelled"
        time.sleep(min(0.1, max(0, deadline - time.monotonic())))

    headers = {
        "User-Agent": HTTP_USER_AGENT,
    }
    tmp_path = None
    try:
        response = TrainsSession(cookies).get(
            url, media=True, headers=headers, stream=True, timeout=DOWNLOAD_TIMEOUT
        )
        response.raise_for_status()

        raw_name = os.path.basename(urlsplit(url).path) or "download.pdf"
        if not raw_name.lower().endswith(".pdf"):
            raw_name += ".pdf"

        os.makedirs(download_dir, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".trains-transfer-", suffix=".part", dir=download_dir)
        with os.fdopen(fd, "wb") as f:
            fd = None
            for chunk in response.iter_content(chunk_size=65536):
                if stop_requested and stop_requested():
                    return False, "cancelled"
                if chunk:
                    f.write(chunk)
            f.flush()
            os.fsync(f.fileno())

        if stop_requested and stop_requested():
            return False, "cancelled"
        if not _verify_pdf(tmp_path):
            return False, f"Downloaded file is not a valid PDF: {raw_name}"

        ok, result = rename_and_move(
            tmp_path, dest_dir, hint_prefix, flat, log_fn, issue_url=issue_url
        )
        if ok:
            tmp_path = None  # successfully moved
        return ok, result

    except Exception as e:
        return False, redact(f"HTTP download failed: {e}")
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:
                pass
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def detect_download_mode(driver) -> tuple[str, str | None]:
    """
    Inspect the currently-loaded page and return the download mode.
    Returns ('mode1', pdf_url), ('mode2', None), or ('mode3', detail).
    Mode 1 = direct <a> download link.
    Mode 2 = real3d flipbook reader.
    Mode 3 = read-only, no download.
    For mode 3, detail is ``"gated"`` when the page is an authenticated
    membership surface that the current account cannot access.
    """
    from selenium.webdriver.common.by import By

    for el in driver.find_elements(By.CSS_SELECTOR, "a.ci-btn--secondary[href]"):
        href = (el.get_attribute("href") or "").strip()
        if href and is_approved_media_url(href):
            return "mode1", href
    for el in driver.find_elements(By.XPATH, "//a[normalize-space(.)='Download' and @href]"):
        href = (el.get_attribute("href") or "").strip()
        if href and is_approved_media_url(href):
            return "mode1", href

    if _is_membership_gated(driver):
        return "mode3", "gated"

    if _has_flipbook_trigger(driver):
        return "mode2", None

    return "mode3", None


def _has_flipbook_trigger(driver) -> bool:
    """Return whether the issue page exposes a reader/viewer entry point."""
    from selenium.webdriver.common.by import By

    # trains.com uses the same cover markup for open readers and locked
    # membership cards.  A cover by itself is not a reader trigger: some
    # special-issue pages expose only artwork and print instructions.
    if _is_membership_gated(driver):
        return False
    if driver.find_elements(By.CSS_SELECTOR, ".real3dflipbook"):
        return True
    for label in ("Read Magazine", "PDF Edition"):
        if driver.find_elements(
            By.XPATH, f"//button[contains(normalize-space(.), '{label}')]"
        ):
            return True
    return False


def _is_membership_gated(driver) -> bool:
    """Return whether the current issue surface is locked behind membership."""
    from selenium.webdriver.common.by import By

    for selector in (
        "div.ci-media.ci-media--gated",
        ".ci-media .ci-btn--locked",
        ".ci-media .ci-paywall",
    ):
        if driver.find_elements(By.CSS_SELECTOR, selector):
            return True
    return False


def _gated_issue_message(issue_url: str) -> str:
    return (
        "PDF access requires an eligible trains.com Unlimited Membership: "
        f"{issue_url}"
    )


def _handle_result(ok: bool, result: str, issue_url: str,
                   progress: dict, completed_set: set, log_fn,
                   progress_key_value: str | None = None) -> None:
    """Update progress tracking after a download attempt."""
    progress.setdefault("completed", [])
    progress.setdefault("completed_scoped", [])
    progress.setdefault("unavailable_scoped", [])
    progress.setdefault("failed", [])
    unavailable_key = progress_key_value
    if ok:
        completed_set.add(issue_url)
        _record_progress_completion(progress, issue_url, progress_key_value)
        if unavailable_key:
            progress["unavailable_scoped"] = [
                key for key in progress["unavailable_scoped"] if key != unavailable_key
            ]
        progress["failed"] = [
            entry for entry in progress["failed"]
            if (entry.get("url") if isinstance(entry, dict) else entry) != issue_url
        ]
        save_progress(progress, log_fn=log_fn)
    elif "read-only" in result or "No PDF download available" in result:
        log_fn(f"  [no pdf] {result}")
        _clear_progress_completion(
            progress, issue_url, progress_key_value,
            completed_set=completed_set,
        )
        if unavailable_key and unavailable_key not in progress["unavailable_scoped"]:
            progress["unavailable_scoped"].append(unavailable_key)
        progress["failed"] = [
            entry for entry in progress["failed"]
            if (entry.get("url") if isinstance(entry, dict) else entry) != issue_url
        ]
        save_progress(progress, log_fn=log_fn)
    else:
        log_fn(f"  FAILED: {result}")
        failed_urls = {
            e["url"] if isinstance(e, dict) else e
            for e in progress["failed"]
        }
        if issue_url not in failed_urls:
            progress["failed"].append({"url": issue_url, "reason": result})
        if unavailable_key:
            progress["unavailable_scoped"] = [
                key for key in progress["unavailable_scoped"] if key != unavailable_key
            ]
        save_progress(progress, log_fn=log_fn)


def _issue_slug_from_url(issue_url: str) -> str:
    slug = unquote(urlsplit(issue_url).path.rstrip("/").rsplit("/", 1)[-1])
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", slug).strip(" .")


def _issue_identity(issue_url: str, prefix: str) -> tuple[str, str] | None:
    slug = _issue_slug_from_url(issue_url)
    if not slug:
        return None
    parsed = parse_pdf_filename(slug + ".pdf", hint_prefix=prefix)
    special = "/special-issues/" in urlsplit(issue_url).path.casefold()
    if parsed:
        return ("special-issue" if special else "issue"), parsed[0].casefold()
    return ("special-slug" if special else "slug"), slug.casefold()


def _existing_pdf_identity(path: Path, prefix: str) -> tuple[str, str]:
    # Explicit publication evidence beats the caller's hint.
    normalized = re.sub(r"[^a-z0-9]+", " ", path.stem.casefold())
    matches = []
    for candidate, title in PREFIX_TO_TITLE.items():
        title = "Trains Magazine" if candidate == "TRN" else title
        normalized_title = re.sub(r"[^a-z0-9]+", " ", title.casefold()).strip()
        if (re.search(rf"(?<![A-Za-z0-9]){re.escape(candidate)}(?![A-Za-z0-9])", path.stem, re.I)
                or normalized_title in normalized):
            matches.append(candidate)
    if len(set(matches)) > 1:
        return "ambiguous", path.stem.casefold()
    explicit = matches[0] if matches else _publication_prefix(str(path))
    parsed = parse_pdf_filename(str(path), hint_prefix=explicit or prefix)
    special = any(parent.name.casefold() == "special issues" for parent in path.parents)
    if parsed:
        return ("special-issue" if special else "issue"), parsed[0].casefold()
    return ("special-slug" if special else "slug"), path.stem.casefold()


def _index_existing_downloads(dest_dir: str, prefix: str) -> dict[tuple[str, str], list[Path]]:
    """Index issue identities already present anywhere below a magazine folder."""
    identities = {}
    root = Path(dest_dir)
    if not root.is_dir():
        return identities
    for path in root.rglob("*"):
        if path.is_file() and path.suffix.casefold() == ".pdf":
            try:
                identities.setdefault(_existing_pdf_identity(path, prefix), []).append(path)
            except OSError:
                continue
    return identities


def _download_index_key(dest_dir: str, prefix: str) -> tuple[str, str]:
    return (
        os.path.normcase(os.path.abspath(os.path.normpath(dest_dir))),
        str(prefix).upper(),
    )


def issue_already_on_disk(
    issue_url: str,
    dest_dir: str,
    prefix: str,
    flat: bool,
    existing_index: dict[tuple[str, str], list[Path]] | None = None,
) -> bool:
    """A filename or stale progress entry alone cannot establish ownership."""
    return bool(_existing_issue_paths(issue_url, dest_dir, prefix, flat, existing_index))


def _existing_issue_paths(
    issue_url: str, dest_dir: str, prefix: str, flat: bool,
    existing_index: dict[tuple[str, str], list[Path]] | None = None,
    on_corrupt=None,
) -> list[Path]:
    identity = _issue_identity(issue_url, prefix)
    if identity is None:
        return []

    parsed = parse_pdf_filename(
        _issue_slug_from_url(issue_url) + ".pdf", hint_prefix=prefix
    )
    if parsed:
        stem, year, _ = parsed
        target_dir = Path(dest_dir) if flat else Path(dest_dir) / year
    else:
        stem = _issue_slug_from_url(issue_url)
        target_dir = Path(dest_dir)
    exact = target_dir / (stem + ".pdf")
    if existing_index is None:
        existing_index = _index_existing_downloads(dest_dir, prefix)
    paths = list(existing_index.get(identity, []))
    # A transfer may have finished since the job built its index. Probe only
    # the expected folder, including collision suffixes after a damaged copy.
    if exact not in paths and exact.is_file():
        paths.insert(0, exact)
    def verified(candidates):
        for path in candidates:
            if _verify_pdf(str(path)):
                yield path
            elif on_corrupt and path.is_file():
                on_corrupt(path)

    valid = list(verified(paths))
    if not valid:
        valid = list(verified(p for p in target_dir.glob(f"{stem}-[0-9]*.pdf")
                              if p not in paths and p.is_file()))
    return valid


def _repair_existing_issue(issue_url, dest_dir, prefix, flat, existing_index, log_fn):
    paths = _existing_issue_paths(issue_url, dest_dir, prefix, flat, existing_index,
                                  lambda path: log_fn(f"  Existing match is corrupt; preserved and will retry: {path}"))
    valid_paths = []
    if paths:
        parsed = parse_pdf_filename(_issue_slug_from_url(issue_url) + ".pdf", prefix)
        _, year, month = parsed or (None, None, None)
        for path in paths:
            is_special_path = any(parent.name.casefold() == "special issues" for parent in path.parents)
            is_special_url = "/special-issues/" in urlsplit(issue_url).path.casefold()
            if is_special_path != is_special_url:
                continue
            valid_paths.append(path)
            if _stamp_issue_metadata(
                str(path), prefix, issue_url, month, year, log_fn, fill_missing=True,
            ):
                log_fn(f"  Metadata updated: {path}")
    return valid_paths[0] if valid_paths else None


# ------------------------------------------------------------------------------
# File renamer / organizer
# ------------------------------------------------------------------------------
_abbr_list = [a for a in _month_abbr if a]
MONTH_FROM_ABBR = {a.upper(): month_name[i + 1] for i, a in enumerate(_abbr_list)}
MONTHNUM_FROM_ABBR = {a.upper(): f"{i + 1:02d}" for i, a in enumerate(_abbr_list)}
MONTH_NUM_FROM_NAME = {month_name[i]: i for i in range(1, 13)}
APP_VERSION = "2.2.0"
BROWSER_COMMAND_TIMEOUT = 45
BROWSER_COMMAND_ATTEMPTS = 2
ALL_MONTHS = list(month_name)[1:]
# Full magazine names keyed by the file prefix used throughout this tool
PREFIX_TO_TITLE: dict[str, str] = {
    "MRR": "Model Railroader",
    "TRN": "Trains",
    "CTT": "Classic Toy Trains",
    "CTR": "Classic Trains",
    "GRW": "Garden Railways",
}
# Expected issue months for non-monthly magazines.
# Prefixes not listed here are assumed monthly (ALL_MONTHS).
PREFIX_ISSUE_MONTHS: dict[str, list[str]] = {
    "CTR": ["March", "June", "September", "December"],  # quarterly
}
SEASONAL_PREFIXES = frozenset({"GRW"})

# Non-standard abbreviations not covered by the 3-letter calendar set
EXTRA_MONTH_ABBR: dict[str, tuple[str, int]] = {
    "SEPT": ("September", 9),
}
# Quarter number → (representative month name, month number)
QUARTER_TO_MONTH: dict[int, tuple[str, int]] = {
    1: ("January",  1),
    2: ("April",    4),
    3: ("July",     7),
    4: ("October", 10),
}
# Season name → (representative month name, month number)
# Used to parse URL slugs like "classic-trains-summer-2005"
SEASON_TO_MONTH: dict[str, tuple[str, int]] = {
    "SPRING": ("March",     3),
    "SUMMER": ("June",      6),
    "FALL":   ("September", 9),
    "AUTUMN": ("September", 9),
    "WINTER": ("December", 12),
}


def _guess_prefix(filename: str) -> str | None:
    low = filename.lower()
    if re.search(r"\btrn\b|trains\s+magazine", low):
        return "TRN"
    if re.search(r"\bctt\b|classic\s+toy", low):
        return "CTT"
    if re.search(r"\bctr\b|classic\s+trains", low):
        return "CTR"
    if re.search(r"\bgrw\b|garden\s+rail", low):
        return "GRW"
    if re.search(r"\bmrr\b|model\s+railroader", low):
        return "MRR"
    return None


def parse_pdf_filename(filepath: str, hint_prefix: str | None = None):
    """
    Parse a PDF filename and return (new_stem, year_str, month_name) or None.
    Tries multiple date-in-filename patterns.
    """
    name, ext = os.path.splitext(os.path.basename(filepath))
    if ext.lower() != ".pdf":
        return None

    prefix = hint_prefix or _guess_prefix(name)
    if not prefix:
        return None

    # Archive slugs and library titles can both contain full month names.
    full_month_pattern = "|".join(re.escape(month) for month in ALL_MONTHS)
    m = re.search(
        rf"({full_month_pattern})[ _,\-]+(\d{{4}})(?:\D|$)",
        name,
        re.IGNORECASE,
    )
    if m:
        mname = m.group(1).capitalize()
        year = int(m.group(2))
        if 1800 <= year <= 2200:
            mnum = MONTH_NUM_FROM_NAME[mname]
            return f"{prefix}-{mnum:02d}-{mname}-{year}", str(year), mname

    # Also accept the less common year-first spelling, e.g. "2026-october".
    m = re.search(
        rf"(\d{{4}})[_\-]({full_month_pattern})(?:\D|$)",
        name,
        re.IGNORECASE,
    )
    if m:
        year = int(m.group(1))
        mname = m.group(2).capitalize()
        if 1800 <= year <= 2200:
            mnum = MONTH_NUM_FROM_NAME[mname]
            return f"{prefix}-{mnum:02d}-{mname}-{year}", str(year), mname

    # Pattern 0: MM-FullMonthName-YYYY (already-formatted files, e.g. MRR-01-January-1934)
    m = re.search(r"(\d{1,2})[_\-]([A-Za-z]+)[_\-](\d{4})(?:\D|$)", name)
    if m:
        mnum_raw, mname_raw, year_str = int(m.group(1)), m.group(2).capitalize(), m.group(3)
        if mname_raw in MONTH_NUM_FROM_NAME:
            mnum = MONTH_NUM_FROM_NAME[mname_raw]
            year = int(year_str)
            if 1800 <= year <= 2200:
                mname = month_name[mnum]
                return f"{prefix}-{mnum:02d}-{mname}-{year}", str(year), mname

    # Pattern 1: YYYY_MM or YYYY-MM
    m = re.search(r"(\d{4})[_\-](\d{1,2})(?:\D|$)", name)
    if m:
        year, mnum = int(m.group(1)), int(m.group(2))
        if 1800 <= year <= 2200 and 1 <= mnum <= 12:
            mname = month_name[mnum]
            return f"{prefix}-{mnum:02d}-{mname}-{year}", str(year), mname

    # Pattern 2: YYYYMM (6 consecutive digits)
    m = re.search(r"(\d{4})(\d{2})(?:\D|$)", name)
    if m:
        year, mnum = int(m.group(1)), int(m.group(2))
        if 1800 <= year <= 2200 and 1 <= mnum <= 12:
            mname = month_name[mnum]
            return f"{prefix}-{mnum:02d}-{mname}-{year}", str(year), mname

    # Pattern 3: 3-letter month abbreviation + 2-4 digit year (e.g. Jan2024, Jan-24)
    m = re.search(r"([A-Za-z]{3})[_\-]?(\d{2,4})(?:\D|$)", name)
    if m:
        abbr = m.group(1).upper()
        if abbr in MONTH_FROM_ABBR:
            year = int(m.group(2))
            if year < 100:
                year += 2000
            if 1800 <= year <= 2200:
                mname = MONTH_FROM_ABBR[abbr]
                mnum = MONTHNUM_FROM_ABBR[abbr]
                return f"{prefix}-{mnum}-{mname}-{year}", str(year), mname

    # Pattern 3b: Non-standard 4-letter abbreviations (e.g. SEPT17)
    m = re.search(r"([A-Za-z]{4})[_\-]?(\d{2,4})(?:\D|$)", name)
    if m:
        abbr = m.group(1).upper()
        if abbr in EXTRA_MONTH_ABBR:
            mname, mnum = EXTRA_MONTH_ABBR[abbr]
            year = int(m.group(2))
            if year < 100:
                year += 2000
            if 1800 <= year <= 2200:
                return f"{prefix}-{mnum:02d}-{mname}-{year}", str(year), mname

    # Pattern 3c: Quarter notation (e.g. 1988Q2, 1989Q1)
    m = re.search(r"(\d{4})[_\-]?[Qq]([1-4])(?:\D|$)", name)
    if m:
        year = int(m.group(1))
        quarter = int(m.group(2))
        if 1800 <= year <= 2200:
            mname, mnum = QUARTER_TO_MONTH[quarter]
            return f"{prefix}-{mnum:02d}-{mname}-{year}", str(year), mname

    # Pattern 3d: Season name before year (e.g. summer-2005, spring2003)
    m = re.search(r"(spring|summer|fall|autumn|winter)[_\-]?(\d{4})(?:\D|$)", name, re.IGNORECASE)
    if m:
        season_key = m.group(1).upper()
        year = int(m.group(2))
        if 1800 <= year <= 2200 and season_key in SEASON_TO_MONTH:
            mname, mnum = SEASON_TO_MONTH[season_key]
            return f"{prefix}-{mnum:02d}-{mname}-{year}", str(year), mname

    # Pattern 3d-alt: Year before season (e.g. 2023-fall, 2005summer)
    m = re.search(r"(\d{4})[_\-]?(spring|summer|fall|autumn|winter)(?:\W|$)", name, re.IGNORECASE)
    if m:
        year = int(m.group(1))
        season_key = m.group(2).upper()
        if 1800 <= year <= 2200 and season_key in SEASON_TO_MONTH:
            mname, mnum = SEASON_TO_MONTH[season_key]
            return f"{prefix}-{mnum:02d}-{mname}-{year}", str(year), mname

    # Pattern 3e: Year only — no month information (e.g. CTR-1999.pdf)
    m = re.search(r"(?:^|\D)(\d{4})(?:\D|$)", name)
    if m:
        year = int(m.group(1))
        if 1800 <= year <= 2200:
            return f"{prefix}-{year}", str(year), None

    # Pattern 4: Extract date from PDF first-page text (fallback for unrecognized filenames)
    result = _extract_date_from_pdf(filepath)
    if result:
        mnum, mname, year_str = result
        return f"{prefix}-{mnum:02d}-{mname}-{year_str}", year_str, mname

    return None


def _extract_date_from_pdf(filepath: str):
    """
    Read the first page of a PDF and search for a month+year date.
    Returns (mnum, mname, year_str) or None.
    Falls back silently if pypdf is not installed or the PDF has no text layer.
    """
    if not _PYPDF_AVAILABLE:
        return None
    try:
        with open(filepath, "rb") as f:
            reader = pypdf.PdfReader(f)
            if not reader.pages:
                return None
            text = reader.pages[0].extract_text() or ""
    except Exception:
        return None

    # Search for "FullMonthName YYYY" (month name before year)
    for mnum in range(1, 13):
        mname = month_name[mnum]
        m = re.search(rf"\b{mname}\b[\s,]+(\d{{4}})\b", text, re.IGNORECASE)
        if m:
            year = int(m.group(1))
            if 1800 <= year <= 2200:
                return mnum, mname, str(year)

    # Search for "YYYY FullMonthName" (year before month name)
    for mnum in range(1, 13):
        mname = month_name[mnum]
        m = re.search(rf"\b(\d{{4}})\b[\s,]+{mname}\b", text, re.IGNORECASE)
        if m:
            year = int(m.group(1))
            if 1800 <= year <= 2200:
                return mnum, mname, str(year)

    # Search for 3-letter abbreviation + year as a last resort
    for abbr, mname in MONTH_FROM_ABBR.items():
        mnum = int(MONTHNUM_FROM_ABBR[abbr])
        m = re.search(rf"\b{abbr}\.?\s+(\d{{4}})\b", text, re.IGNORECASE)
        if m:
            year = int(m.group(1))
            if 1800 <= year <= 2200:
                return mnum, mname, str(year)

    return None


def _publication_prefix(path: str) -> str | None:
    return _guess_prefix(Path(path).stem) or next(
        (parent.name.upper() for parent in Path(path).parents
         if parent.name.upper() in PREFIX_TO_TITLE),
        None,
    )


def _title_from_filename(stem: str) -> str:
    return re.sub(r"[-_]+", " ", stem).strip().title()


def _stamp_issue_metadata(path, prefix, issue_url, month, year, log_fn, *, fill_missing=False):
    slug = _issue_slug_from_url(issue_url) if issue_url else None
    is_special = issue_url and "/special-issues/" in urlsplit(issue_url).path.casefold()
    if prefix and slug and (is_special or not year):
        return _stamp_pdf_metadata(
            path, None, None, warn_fn=log_fn, prefix=prefix, title=_title_from_filename(slug),
        )
    if year:
        return _stamp_pdf_metadata(path, month, year, warn_fn=log_fn, fill_missing=fill_missing)
    return False


def _issue_metadata(prefix: str, month: str | None, year: str | None, title: str | None = None):
    publication = PREFIX_TO_TITLE.get(prefix, prefix)
    if title:
        return {
            "/Title": title, "/Author": publication,
            "/Subject": publication, "/Keywords": publication,
        }

    period = f"{month} {year}" if month else year
    month_number = MONTH_NUM_FROM_NAME.get(month, 1)
    return {
        "/Title": f"{publication} - {month}, {year}" if month else f"{publication} - {year}",
        "/Author": publication,
        "/Subject": period,
        "/Keywords": f"{month}, {year}" if month else year,
        "/CreationDate": f"D:{year}{month_number:02d}01000000",
    }


def _xmp_creation_date(xmp):
    try:
        return xmp.xmp_create_date if xmp else None
    except ValueError:
        return None


def _sync_xmp(xmp, metadata):
    """Update the fields shared with PDF Info while retaining other XMP properties."""
    xmp = xmp or XmpInformation.create()
    # Existing packets may declare prefixes only inside a publisher's description.
    # Declare the prefixes used by pypdf's setters in scope for every description.
    for prefix, namespace in (
        ("dc", DC_NAMESPACE), ("pdf", PDF_NAMESPACE),
        ("rdf", RDF_NAMESPACE), ("xmp", XMP_NAMESPACE),
    ):
        if not xmp.rdf_root.hasAttribute(f"xmlns:{prefix}"):
            xmp.rdf_root.setAttribute(f"xmlns:{prefix}", namespace)
    changed = False

    for field, key in (("dc_title", "/Title"), ("dc_description", "/Subject")):
        value = metadata.get(key)
        entries = getattr(xmp, field)
        if value and entries.get("x-default") != value:
            setattr(xmp, field, {**entries, "x-default": value})
            changed = True

    author = metadata.get("/Author")
    creators = xmp.dc_creator
    if author and creators[:1] != [author] and ", ".join(creators) != author:
        xmp.dc_creator = [author, *(entry for entry in creators if entry != author)]
        changed = True

    keywords = metadata.get("/Keywords")
    if keywords:
        if xmp.pdf_keywords != keywords:
            xmp.pdf_keywords = keywords
            changed = True
        subjects = xmp.dc_subject
        missing = [
            keyword for part in keywords.split(",")
            if (keyword := part.strip()) and keyword not in subjects
        ]
        if missing:
            xmp.dc_subject = list(dict.fromkeys([*subjects, *missing]))
            changed = True

    try:
        creation_date = parse_iso8824_date(metadata.get("/CreationDate"))
    except ValueError:
        creation_date = None
    if creation_date:
        creation_date = creation_date.astimezone(datetime.timezone.utc) if creation_date.tzinfo else (
            creation_date.replace(tzinfo=datetime.timezone.utc)
        )
        current = _xmp_creation_date(xmp)
        if current is not None and current.tzinfo is None:
            current = current.replace(tzinfo=datetime.timezone.utc)
        if current != creation_date:
            xmp.xmp_create_date = creation_date
            changed = True

    return xmp if changed else None


def _stamp_pdf_metadata(
    path: str, mname: str | None, year: str | None, warn_fn=None, *,
    prefix: str | None = None, title: str | None = None, fill_missing: bool = False,
) -> bool:
    """Synchronize PDF Info and XMP, replacing the original only after a successful save."""
    if not _PYPDF_AVAILABLE:
        return False

    tmp = None
    try:
        with open(path, "rb") as source:
            original = os.fstat(source.fileno())
            reader = pypdf.PdfReader(source)
            existing = reader.metadata or {}
            prefix = prefix or Path(path).stem.split("-", 1)[0].upper()
            desired = _issue_metadata(prefix, mname, year, title=title)
            try:
                xmp = reader.xmp_metadata
                if xmp is not None:
                    decoded = DecodedStreamObject()
                    decoded.set_data(xmp.stream.get_data())
                    xmp = XmpInformation(decoded)
            except pypdf.errors.PdfReadError:
                xmp = None
            if title or fill_missing:
                # Retain metadata supplied by the publisher or updated by the user.
                default_date = desired.pop("/CreationDate", None)
                xmp_values = {
                    "/Title": xmp.dc_title.get("x-default"),
                    "/Author": ", ".join(xmp.dc_creator),
                    "/Subject": xmp.dc_description.get("x-default"),
                    "/Keywords": xmp.pdf_keywords or ", ".join(xmp.dc_subject),
                } if xmp else {}
                desired = {
                    key: str(existing.get(key) or "").strip() or xmp_values.get(key) or value
                    for key, value in desired.items()
                }
                date = existing.get("/CreationDate")
                xmp_date = _xmp_creation_date(xmp)
                if isinstance(date, str) and date.strip():
                    desired["/CreationDate"] = date
                elif xmp_date:
                    desired["/CreationDate"] = xmp_date.strftime("D:%Y%m%d%H%M%S")
                elif default_date:
                    desired["/CreationDate"] = default_date

            info_changes = {key: value for key, value in desired.items() if existing.get(key) != value}
            xmp_changes = _sync_xmp(xmp, desired)
            if not info_changes and xmp_changes is None:
                return False
            if reader.is_encrypted or any(
                field.get("/FT") == "/Sig" and field.get("/V")
                for field in (reader.get_fields() or {}).values()
            ):
                raise ValueError("Changing metadata would affect PDF encryption or signatures")

            writer = pypdf.PdfWriter(clone_from=reader)
            writer.add_metadata(info_changes)
            if xmp_changes is not None:
                xmp_stream = DecodedStreamObject()
                xmp_stream.set_data(xmp_changes.stream.get_data())
                xmp_stream[NameObject("/Type")] = NameObject("/Metadata")
                xmp_stream[NameObject("/Subtype")] = NameObject("/XML")
                writer.root_object[NameObject("/Metadata")] = writer._add_object(xmp_stream)

            with tempfile.NamedTemporaryFile(
                mode="wb", dir=Path(path).parent, prefix=".pdf-metadata-", suffix=".tmp", delete=False,
            ) as output:
                tmp = output.name
                writer.write(output)

        with open(tmp, "rb") as output:
            updated = pypdf.PdfReader(output)
            if not updated.pages or any(updated.metadata.get(key) != value for key, value in desired.items()):
                raise ValueError("The updated PDF failed validation")
            if _sync_xmp(updated.xmp_metadata, desired) is not None:
                raise ValueError("The updated PDF has incomplete XMP metadata")
        current = os.stat(path)
        if (current.st_size, current.st_mtime_ns) != (original.st_size, original.st_mtime_ns):
            raise ValueError("The PDF changed while its metadata was being updated")
        os.replace(tmp, path)
        return True
    except Exception as error:
        msg = f"  Warning: metadata update failed for {os.path.basename(path)}: {error}"
        logger.warning(msg)
        if warn_fn:
            warn_fn(msg)
        return False
    finally:
        if tmp:
            try:
                Path(tmp).unlink(missing_ok=True)
            except OSError as error:
                logger.warning("Could not remove temporary metadata file %s: %s", tmp, error)


def _unique_path(base_path: str) -> str:
    if not os.path.exists(base_path):
        return base_path
    root, ext = os.path.splitext(base_path)
    i = 1
    while os.path.exists(f"{root}-{i}{ext}"):
        i += 1
    return f"{root}-{i}{ext}"


@dataclass
class OrganizeSummary:
    """Structured outcome from one organizer run."""

    moved: int = 0
    already_correct: int = 0
    unrecognized: int = 0
    corrupt: int = 0
    conflicts: int = 0
    metadata_stamped: int = 0
    report: list[str] = field(default_factory=list)
    missing_by_prefix_year: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    scan_complete: bool = True
    mode: str = "move"
    source_dir: str = ""
    dest_dir: str = ""
    hint_prefix: str | None = None
    scanned_at: str = ""
    scanned: int = 0
    copied: int = 0
    ambiguous: int = 0
    duplicates: int = 0
    cached: int = 0
    journal_path: str = ""
    items: list[dict] = field(default_factory=list)
    inventory: list[dict] = field(default_factory=list)
    coverage: list[dict] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    changes: list[dict] = field(default_factory=list)
    health_history: list[dict] = field(default_factory=list)
    catalog_dates: dict[str, str] = field(default_factory=dict)


def _missing_download_selection(summary: OrganizeSummary) -> tuple[str | None, dict[str, list[str]]]:
    """Return a safe missing-download target only for one observed publication."""
    if not summary.scan_complete:
        return None, {}
    if len(summary.missing_by_prefix_year) != 1:
        return None, {}
    prefix, by_year = next(iter(summary.missing_by_prefix_year.items()))
    missing = {year: months for year, months in by_year.items() if months}
    if not missing:
        return None, {}
    return prefix, missing


def _detect_issue_frequency(issues_by_year: dict) -> list | None:
    """
    Infer the expected issue months from the collected files.

    Strategy: find years that look "complete" (have the most issues of any year),
    then check whether those years all share the same set of months.  If yes, that
    consistent set is returned as the expected schedule.  Falls back to None so the
    caller can try a hardcoded table or ALL_MONTHS.

    A threshold of 9 is used so monthly magazines (12 issues) and near-monthly
    magazines (10-11) are never mis-classified as sub-monthly.
    """
    # Only consider years with at least 2 dated issues (ignore year-only entries)
    year_data = [months for months in issues_by_year.values() if len(months) >= 2]
    if len(year_data) < 2:
        return None

    max_count = max(len(m) for m in year_data)
    if max_count >= 9:          # monthly or near-monthly — don't override
        return None

    full_years = [m for m in year_data if len(m) == max_count]
    if len(full_years) < 2:     # need at least two "complete" years to be confident
        return None

    # All complete years must share exactly the same months
    common = set.intersection(*[set(m) for m in full_years])
    if len(common) != max_count:
        return None

    return sorted(common, key=lambda m: MONTH_NUM_FROM_NAME[m])




# ------------------------------------------------------------------------------
# Destination library scan / plan / apply
# ------------------------------------------------------------------------------
def _pdf_metadata(path: Path) -> dict[str, str]:
    from archive_library import pdf_metadata
    return pdf_metadata(sys.modules[__name__], path)


def _pdf_sha256(path: Path) -> str:
    from archive_library import pdf_sha256
    return pdf_sha256(path)


def _identity_for_library_file(path: Path, hint_prefix: str | None = None):
    from archive_library import identity_for_library_file
    return identity_for_library_file(sys.modules[__name__], path, hint_prefix)


def _library_schedule(prefix: str, years: dict[str, set[str]], year: int):
    from archive_library import library_schedule
    return library_schedule(sys.modules[__name__], prefix, years, year)


def organize_pdfs(
    source_dir: str, dest_dir: str, hint_prefix: str | None = None,
    log_fn=None, progress_fn=None, cancel_event: threading.Event | None = None,
    status_fn=None, *, mode="move", stamp_metadata=True, force_recheck=False,
    start_year=None, end_year=None, preview_copy=False, pause_event=None,
    catalog_prefix=None, cookies_path=None, gap_change=None,
    metadata_preview=None, metadata_selection=None,
):
    """Compatibility entry point for organizer callers."""
    if mode in ("audit", "repair", "restore"):
        import archive_metadata
        if Path(source_dir).resolve() != Path(dest_dir).resolve():
            raise ValueError("Metadata jobs must target one library")
        return archive_metadata.run(
            sys.modules[__name__], Path(dest_dir), mode,
            dict(metadata_preview=metadata_preview, metadata_selection=metadata_selection),
            log_fn, progress_fn, cancel_event, status_fn, pause_event,
        )
    from archive_library import organize_pdfs as _organize
    return _organize(
        sys.modules[__name__], source_dir, dest_dir, hint_prefix, log_fn,
        progress_fn, cancel_event, status_fn, mode=mode,
        stamp_metadata=stamp_metadata, force_recheck=force_recheck,
        start_year=start_year, end_year=end_year, preview_copy=preview_copy,
        pause_event=pause_event, catalog_prefix=catalog_prefix,
        cookies_path=cookies_path, gap_change=gap_change,
    )


# ------------------------------------------------------------------------------
# Selenium downloader
# ------------------------------------------------------------------------------
class MagazineDownloader:
    """
    Selenium-based downloader for trains.com magazines.
    Uses Selenium 4's built-in driver manager (no webdriver_manager needed).
    """

    def __init__(self, download_dir: str, headless: bool = False, log_fn=None,
                 stop_requested=None):
        self.download_root = os.path.abspath(download_dir)
        os.makedirs(self.download_root, exist_ok=True)
        self._owned_staging = tempfile.mkdtemp(prefix="trains-browser-")
        self.download_dir = self._owned_staging
        try:
            os.chmod(self.download_dir, 0o700)
        except OSError:
            pass
        self.log_fn = log_fn
        self.headless = headless
        self._stop_requested = stop_requested
        self._session_cookies: list[dict] = []
        self._driver = None

        try:
            self._driver = self._create_driver()
        except Exception:
            shutil.rmtree(self.download_dir, ignore_errors=True)
            raise
        self._log("Browser started.")

    def _create_driver(self):
        """Create a configured Chrome session for the downloader."""
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options

        opts = Options()
        opts.add_argument("--start-maximized")
        opts.add_argument("--disable-dev-shm-usage")
        opts.add_argument("--disable-blink-features=AutomationControlled")
        opts.add_experimental_option("excludeSwitches", ["enable-automation"])
        opts.add_experimental_option("useAutomationExtension", False)
        opts.add_experimental_option("prefs", {
            "download.default_directory": self.download_dir,
            "download.prompt_for_download": False,
            "plugins.always_open_pdf_externally": True,
            "download.directory_upgrade": True,
            "safebrowsing.enabled": True,
        })
        if self.headless:
            opts.add_argument("--headless=new")
            opts.add_argument("--window-size=1920,1080")
            opts.add_argument("--disable-gpu")

        # Selenium 4.6+ selenium-manager auto-downloads the right chromedriver.
        # A fresh transport per command avoids stale keep-alive sockets being
        # reset while long trains.com pages are still loading.
        driver = webdriver.Chrome(options=opts, keep_alive=False)
        try:
            self._configure_browser_transport(driver)
            # ChromeDriver 154 on Windows can exhaust its stack while attaching
            # to a burst of embedded frames on Trains.com. We automate only the
            # top-level document; frames still render and accept manual input.
            # Configure this before navigation, including on session recovery.
            driver.execute_cdp_cmd("Target.setAutoAttach", {
                "autoAttach": False,
                "waitForDebuggerOnStart": False,
                "flatten": True,
            })
        except Exception:
            try:
                driver.quit()
            except Exception:
                pass
            raise
        return driver

    @staticmethod
    def _configure_browser_transport(driver) -> None:
        """Bound local WebDriver HTTP calls so a dead driver cannot stall a run."""
        command_executor = getattr(driver, "command_executor", None)
        client_config = getattr(command_executor, "_client_config", None)
        if client_config is not None:
            client_config.timeout = BROWSER_COMMAND_TIMEOUT
            return
        # Compatibility with older Selenium 4 releases that predate the
        # public ClientConfig path used by current Selenium.
        set_timeout = getattr(command_executor, "set_timeout", None)
        if set_timeout:
            set_timeout(BROWSER_COMMAND_TIMEOUT)

    def _log(self, msg: str):
        msg = redact(msg)
        logger.info(msg)
        if self.log_fn:
            self.log_fn(msg)

    @staticmethod
    def _is_transient_browser_error(exc: Exception) -> bool:
        """Return whether a local browser transport failure is safe to retry."""
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return True
        message = repr(exc).lower()
        return any(marker in message for marker in (
            "connection aborted",
            "connection reset",
            "connection refused",
            "remote disconnected",
            "chrome not reachable",
            "not connected to devtools",
            "invalid session id",
            "target window already closed",
            "httpconnectionpool(host='localhost'",
            "read timed out",
            "max retries exceeded",
            "newconnectionerror",
            "session deleted",
            "tab crashed",
            "10054",
        ))

    @staticmethod
    def _is_transient_navigation_error(exc: Exception) -> bool:
        """Backward-compatible alias for the browser transport classifier."""
        return MagazineDownloader._is_transient_browser_error(exc)

    def _run_browser_command(self, operation, *, attempts: int = BROWSER_COMMAND_ATTEMPTS,
                             description: str = "Browser command"):
        """Run a browser operation and recover once if ChromeDriver dies."""
        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                return operation()
            except Exception as exc:
                last_error = exc
                if attempt >= attempts or not self._is_transient_browser_error(exc):
                    raise
                self._log(
                    f"{description} lost the browser connection; "
                    f"restarting browser ({attempt}/{attempts - 1})…"
                )
                if not self._restart_browser():
                    raise
                time.sleep(0.5 + random.uniform(0, 0.5))
        if last_error:
            raise last_error
        raise RuntimeError(f"{description} did not run")

    def _restart_browser(self) -> bool:
        """Replace a dead ChromeDriver session and restore saved cookies."""
        old_driver = self._driver
        try:
            if old_driver:
                old_driver.quit()
        except Exception:
            pass

        try:
            self._driver = self._create_driver()
            if self._session_cookies:
                self._restore_cookies(self._session_cookies)
            self._log("Browser session restarted.")
            return True
        except Exception as exc:
            logger.exception("Browser restart failed")
            self._log(f"Browser restart failed: {exc}")
            return False

    def _navigate(self, url: str, attempts: int = 3) -> None:
        """Navigate with bounded retries for transient ChromeDriver resets."""
        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                self._driver.get(url)
                return
            except Exception as exc:
                last_error = exc
                if attempt >= attempts or not self._is_transient_navigation_error(exc):
                    raise
                wait = 1.0 * (2 ** (attempt - 1)) + random.uniform(0, 0.5)
                self._log(
                    "Browser navigation was interrupted; "
                    f"retrying ({attempt}/{attempts - 1}) in {wait:.1f}s…"
                )
                time.sleep(wait)
        if last_error:
            raise last_error

    def close(self):
        try:
            if self._driver:
                self._driver.quit()
                self._log("Browser closed.")
        except Exception:
            pass
        staging = getattr(self, "_owned_staging", None)
        self._owned_staging = None
        if staging:
            shutil.rmtree(staging, ignore_errors=True)

    # -- Cookies ------------------------------------------------------------
    def _restore_cookies(self, cookies: list[dict]) -> int:
        """Restore cookies into the active session; return the number added."""
        # Must be on the target domain first
        self._navigate("https://www.trains.com/")
        time.sleep(1)
        added = 0
        for c in cookies:
            try:
                # Remove keys Selenium doesn't accept
                safe = {k: v for k, v in c.items()
                        if k in ("name", "value", "domain", "path", "secure", "expiry", "httpOnly")}
                self._driver.add_cookie(safe)
                added += 1
            except Exception as e:
                logger.debug(f"Skipping cookie {c.get('name', '?')}: {e}")
        return added

    def add_cookies(self, cookies: list):
        """Add a list of cookies to the current browser session."""
        self._session_cookies = [
            dict(c) for c in cookies if isinstance(c, dict)
        ]
        added = self._restore_cookies(self._session_cookies)
        self._log(f"Added {added}/{len(cookies)} cookies.")

    def save_cookies(self, path: str, log_fn=None):
        cookies = self._driver.get_cookies()
        self._session_cookies = [dict(c) for c in cookies]
        return save_cookies_json(cookies, path, log_fn=log_fn or self._log)

    def _remember_current_cookies(self) -> None:
        """Snapshot cookies so a later browser restart can retain login state."""
        try:
            self._session_cookies = [
                dict(c) for c in self._driver.get_cookies()
            ]
        except Exception:
            pass

    def _cookie_dict(self) -> list[dict]:
        """Return a scoped copy of current cookies for policy-aware HTTP use."""
        try:
            cookies = list(self._driver.get_cookies() or [])
        except Exception:
            cookies = []
        if cookies:
            self._session_cookies = [dict(c) for c in cookies]
        else:
            cookies = list(getattr(self, "_session_cookies", []) or [])
        return [dict(cookie) for cookie in cookies if isinstance(cookie, dict)]

    @staticmethod
    def _is_browser_blocked_page(driver) -> bool:
        """Detect small 403 pages, including CloudFront's error template."""
        try:
            title = str(getattr(driver, "title", "") or "").strip().lower()
        except Exception:
            title = ""
        if title in {"403 forbidden", "access denied", "forbidden"} or any(
            marker in title
            for marker in ("403 error", "request could not be satisfied")
        ):
            return True
        try:
            source = str(getattr(driver, "page_source", "") or "").lower()
        except Exception:
            source = ""
        return len(source) <= 20_000 and any(
            marker in source
            for marker in (
                "<title>403 forbidden",
                "<h1>403 forbidden",
                "error 403",
                "403 error",
                "the request could not be satisfied",
            )
        )

    def _fetch_authenticated_html(
        self,
        url: str,
        *,
        expected_scope: str | None = None,
    ) -> tuple[str, str]:
        """Fetch page HTML using the current authenticated session cookies."""
        import requests as _req

        response = TrainsSession(self._cookie_dict()).get(
            url,
            headers={
                "User-Agent": HTTP_USER_AGENT,
                "Accept": "text/html,application/xhtml+xml",
            },
            timeout=BROWSER_COMMAND_TIMEOUT,
        )
        try:
            response.raise_for_status()
            final_url = str(getattr(response, "url", url) or url)
            html = response.text
        finally:
            close = getattr(response, "close", None)
            if close:
                close()
        if expected_scope and not _canonical_url(final_url).startswith(
            _canonical_url(expected_scope)
        ):
            raise ArchiveRedirectError(
                f"HTTP archive request redirected outside the requested route: "
                f"{url} → {final_url}"
            )
        return html, final_url

    @staticmethod
    def _detect_download_mode_from_html(
        html: str,
        base_url: str,
    ) -> tuple[str, str | None]:
        """Detect direct, viewer, gated, or read-only issues from HTML."""
        links = _extract_anchor_links(html, base_url)
        for href, text in links:
            path = urlsplit(href).path.lower()
            if text.strip().lower() == "download" and path.endswith(".pdf") \
                    and is_approved_media_url(href):
                return "mode1", href

        lowered = (html or "").lower()
        if any(marker in lowered for marker in (
            "ci-media.ci-media--gated",
            "ci-media--gated",
            "ci-btn--locked",
            "ci-paywall",
        )):
            return "mode3", "gated"
        if any(marker in lowered for marker in (
            "real3dflipbook",
            "read magazine",
            "pdf edition",
        )):
            return "mode2", None
        return "mode3", None

    def _get_page_issue_links_via_http(
        self,
        url: str,
        archive_url: str,
        hint_prefix: str | None = None,
    ) -> list[str]:
        """Collect issue links without loading images, scripts, or embedded frames."""
        html, _ = self._fetch_authenticated_html(
            url,
            expected_scope=archive_url,
        )
        links: list[str] = []
        for raw_href, _text in _extract_anchor_links(html, url):
            href = self._canonical_url(raw_href)
            if self._is_issue_link(href, archive_url, hint_prefix=hint_prefix) \
                    and href not in links:
                links.append(href)
        return links

    def detect_issue_mode(
        self,
        issue_url: str,
        hint_prefix: str | None = None,
    ) -> tuple[str, str | None]:
        """Inspect an issue using Selenium, with an authenticated HTTP fallback."""
        self._navigate(issue_url)
        time.sleep(2 + random.uniform(0, 0.5))
        if self._is_browser_blocked_page(self._driver):
            html, final_url = self._fetch_authenticated_html(
                issue_url,
                expected_scope="https://www.trains.com/",
            )
            return self._detect_download_mode_from_html(html, final_url)
        return detect_download_mode(self._driver)

    # -- Login ---------------------------------------------------------------
    def is_logged_in(self, url: str = "https://www.trains.com/") -> bool:
        def check_login():
            self._navigate(url)
            time.sleep(2)
            if self._is_browser_blocked_page(self._driver):
                src, _ = self._fetch_authenticated_html(url)
            else:
                src = self._driver.page_source
            src = src.lower()
            return any(k in src for k in (
                "log out", "logout", "sign out", "my account",
                "hello,", "my benefits",
            ))

        try:
            return self._run_browser_command(
                check_login, description="Login check"
            )
        except Exception as e:
            logger.error(f"Login check error: {e}")
            return False

    def wait_for_manual_login(
        self,
        timeout: int = LOGIN_TIMEOUT,
        progress_fn=None,
        stop_requested=None,
    ) -> bool:
        """
        Open trains.com in the visible browser and poll until the user
        has successfully logged in (or timeout expires).
        """
        # Keep one deadline across recovery; a dead session must not grant
        # another full login timeout or cause an endless restart loop.
        deadline = time.monotonic() + timeout

        def wait_for_login():
            if time.monotonic() >= deadline:
                return False
            # A replacement browser starts on a blank page. Reopen the login
            # entry point once per attempt, never during normal polling.
            self._navigate("https://www.trains.com/")
            self._log("Please log in via the browser window. Waiting…")
            while time.monotonic() < deadline:
                if stop_requested and stop_requested():
                    return False
                src = self._driver.page_source.lower()
                if any(k in src for k in (
                    "log out", "logout", "sign out", "my account",
                    "hello,", "my benefits",
                )):
                    self._remember_current_cookies()
                    self._log("Login detected.")
                    return True
                remaining = max(0.0, deadline - time.monotonic())
                if progress_fn:
                    progress_fn(f"Waiting for login… ({int(remaining)}s remaining)")
                time.sleep(min(3, remaining))
            return False

        try:
            return self._run_browser_command(
                wait_for_login, description="Manual login"
            )
        except Exception as exc:
            if not self._is_transient_browser_error(exc):
                raise
            logger.exception("Browser connection failed during manual login")
            raise RuntimeError(
                "The browser's automation connection was lost during login "
                "and automatic recovery failed. Chrome may still be open. "
                "Start the download again; if it fails again, check "
                "trains_downloader.log for details."
            ) from exc

    # -- Issue link collection ------------------------------------------------
    @staticmethod
    def _canonical_url(url: str) -> str:
        """Normalize an archive URL without retaining filters or fragments."""
        return _canonical_url(url)

    def _is_issue_link(self, href: str, archive_url: str,
                       hint_prefix: str | None = None) -> bool:
        """
        Return True if href looks like an individual issue page under archive_url.
        Rejects year-filter URLs (?archive_year=…), pagination (/page/N/),
        and known non-issue slugs (current-issue, special-issues, etc.).
        """
        if not href:
            return False
        href = MagazineDownloader._canonical_url(href)
        archive_url = MagazineDownloader._canonical_url(archive_url)
        if not href.startswith(archive_url):
            return False
        suffix = href[len(archive_url):].strip("/")
        if not suffix:           # bare archive URL itself
            return False
        first_slug = suffix.split("/")[0]
        if first_slug in _NON_ISSUE_SLUGS:
            return False
        # Normal archives contain dated issue slugs.  Keep special-issue slugs
        # permissive because their titles are not necessarily date-shaped.
        if "/special-issues/" not in archive_url:
            if not parse_pdf_filename(first_slug + ".pdf", hint_prefix=hint_prefix):
                return False
        return True

    def _wait_for_archive_delay(self, seconds: float) -> bool:
        """Wait politely between requests, returning False when Stop is pressed."""
        stop_requested = getattr(self, "_stop_requested", None)
        if stop_requested is None:
            if seconds > 0:
                time.sleep(seconds)
            return True
        if seconds >= 10 and getattr(self, "stage", None):
            self.stage(f"Cooldown · waiting {seconds:.0f} seconds before retrying")
        deadline = time.monotonic() + seconds
        while True:
            if stop_requested():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            time.sleep(min(0.25, remaining))

    def get_page_issue_links(self, url: str, archive_url: str,
                             hint_prefix: str | None = None) -> list[str]:
        """Prefer lightweight HTML requests and back off when access is blocked."""
        import requests

        use_browser = False
        for attempt in range(3):
            if not self._wait_for_archive_delay(0):
                raise ArchiveScanError("Archive scan stopped by user.")
            try:
                if not use_browser:
                    try:
                        links = self._get_page_issue_links_via_http(
                            url, archive_url, hint_prefix=hint_prefix
                        )
                    except requests.RequestException as http_error:
                        response = http_error.response
                        status = getattr(response, "status_code", None)
                        if status == 403:
                            # Try Chrome only after the access-block cooldown,
                            # as the next bounded attempt, not an extra request.
                            use_browser = True
                            raise
                        if status in (404, 429) or getattr(
                            response, "headers", {}
                        ).get("Retry-After"):
                            raise
                        self._log(
                            "HTTP archive request failed; trying the signed-in browser."
                        )
                    else:
                        if links:
                            return links
                        self._log(
                            "HTTP archive page contained no issue links; "
                            "checking in the browser before ending the scan."
                        )
                else:
                    self._log(
                        "Retrying the blocked archive in the signed-in browser."
                    )
                use_browser = False
                return self._run_browser_command(
                    lambda: self._get_browser_page_issue_links(
                        url, archive_url, hint_prefix=hint_prefix,
                    ),
                    description="Archive page inspection",
                )
            except Exception as exc:
                if isinstance(exc, ArchiveScanError) and not isinstance(
                    exc, ArchiveAccessError
                ):
                    raise
                response = getattr(exc, "response", None)
                status = (
                    403 if isinstance(exc, ArchiveAccessError)
                    else getattr(response, "status_code", None)
                )
                if status == 404 or attempt == 2:
                    raise
                delay = ARCHIVE_BLOCK_RETRY_DELAY if status in (403, 429) else 2.0
                wait = delay * (2 ** attempt) + random.uniform(0, 0.5)
                retry_after = getattr(response, "headers", {}).get("Retry-After")
                if retry_after:
                    try:
                        retry_seconds = int(retry_after)
                    except (TypeError, ValueError):
                        try:
                            retry_seconds = (
                                parsedate_to_datetime(retry_after).timestamp()
                                - time.time()
                            )
                        except (TypeError, ValueError, OverflowError):
                            retry_seconds = 0
                    wait = max(wait, retry_seconds)
                self._log(
                    f"Archive request failed ({status or 'connection error'}); "
                    f"retrying ({attempt + 1}/2) in {wait:.0f}s. "
                    "You can stop the scan during this wait."
                )
                if not self._wait_for_archive_delay(wait):
                    raise ArchiveScanError("Archive scan stopped by user.") from exc

    def _get_browser_page_issue_links(self, url: str, archive_url: str,
                                      hint_prefix: str | None = None) -> list[str]:
        from selenium.webdriver.support.ui import WebDriverWait

        self._navigate(url)

        expected_scope = self._canonical_url(archive_url)
        current_url = self._canonical_url(self._driver.current_url)
        if not current_url.startswith(expected_scope):
            raise ArchiveRedirectError(
                f"Archive redirected outside the requested route: {url} → "
                f"{self._driver.current_url}"
            )

        if self._is_browser_blocked_page(self._driver):
            # This signal must not look like a dead ChromeDriver transport:
            # access blocks need a cooldown, not a restart of healthy Chrome.
            raise ArchiveAccessError("Trains.com blocked the browser archive page (403).")

        try:
            WebDriverWait(self._driver, 15).until(
                lambda driver: driver.execute_script(
                    "return document.readyState"
                ) in ("interactive", "complete")
            )
        except Exception as exc:
            if self._is_transient_browser_error(exc):
                raise
            raise ArchiveScanError(f"Archive page did not finish loading: {url}") from exc

        raw_hrefs = self._driver.execute_script(
            "return Array.from(document.querySelectorAll('a[href]')).map(a => a.href);"
        ) or []
        links: list[str] = []
        for raw_href in raw_hrefs:
            href = self._canonical_url(raw_href)
            if self._is_issue_link(href, archive_url, hint_prefix=hint_prefix) \
                    and href not in links:
                links.append(href)
        return links

    def collect_all_issue_links(self, archive_url: str, max_pages: int = 110,
                                hint_prefix: str | None = None,
                                allow_empty: bool = False,
                                start_page: int = 1) -> list[str]:
        """
        New trains.com pagination: page 1 = archive_url, page N = archive_url + 'page/N/'
        """
        all_links: list = []
        self.next_archive_page = None
        is_special_archive = "/special-issues/" in self._canonical_url(archive_url)
        start_page = max(1, int(start_page))
        last_page = start_page + max(0, int(max_pages)) - 1
        reached_end = True
        for page_num in range(start_page, last_page + 1):
            if not self._wait_for_archive_delay(0):
                break
            if getattr(self, "stage", None):
                self.stage(f"Discovering issues · archive page {page_num}")
            url = archive_url if page_num == 1 else f"{archive_url}page/{page_num}/"
            try:
                page_links = self.get_page_issue_links(
                    url, archive_url, hint_prefix=hint_prefix
                )
            except ArchiveRedirectError as exc:
                if allow_empty and is_special_archive and not all_links:
                    self._log(f"  Special-issue route unavailable: {exc}")
                    return []
                exc.partial_links = list(all_links)
                raise
            except ArchiveScanError as exc:
                if not self._wait_for_archive_delay(0):
                    return all_links
                exc.partial_links = list(dict.fromkeys(
                    [*all_links, *exc.partial_links]
                ))
                raise
            except Exception as e:
                status_code = getattr(getattr(e, "response", None), "status_code", None)
                if status_code == 404 and all_links:
                    self._log(f"  No more issues after page {page_num - 1} -- done.")
                    break
                if status_code == 404 and allow_empty and is_special_archive:
                    self._log("  No special issues found -- done.")
                    break
                if status_code == 404 and page_num == 1:
                    raise ArchiveScanError(
                        f"Archive returned no issue links on page 1: {archive_url}",
                        partial_links=all_links,
                    ) from e
                raise ArchiveScanError(
                    f"Error loading archive page {page_num} ({url}): {e}",
                    partial_links=all_links,
                ) from e

            new = [l for l in page_links if l not in all_links]
            if not new:
                if page_num == 1:
                    if allow_empty and is_special_archive:
                        self._log("  No special issues found -- done.")
                    else:
                        raise ArchiveScanError(
                            f"Archive returned no issue links on page 1: {archive_url}"
                        )
                else:
                    self._log(f"  No more issues after page {page_num - 1} -- done.")
                reached_end = False
                break
            all_links.extend(new)
            self._log(f"  Page {page_num}: {len(new)} issues ({len(all_links)} total)")
            if not self._wait_for_archive_delay(
                ARCHIVE_REQUEST_DELAY + random.uniform(0, 0.5)
            ):
                reached_end = False
                break

        if reached_end and all_links and last_page >= start_page:
            self.next_archive_page = last_page + 1
            self._log(
                f"Archive scan reached the {last_page}-page limit; results are partial. "
                f"Continue from page {self.next_archive_page}."
            )

        return all_links

    # -- Single issue download ------------------------------------------------
    def download_issue(self, issue_url: str, dest_dir: str,
                       hint_prefix: str | None = None,
                       flat: bool = False) -> tuple[bool, str]:
        """
        Three download modes for trains.com issues:

        Mode 1 — Direct link: recent issues have
          <a class="ci-btn ci-btn--secondary" href="...pdf">Download</a>
          → fetched via requests with session cookies.

        Mode 2 — Flipbook reader: mid-era issues embed a real3d-flipbook
          whose toolbar contains <span data-name="btnDownloadPdf">.
          JS-clicking it triggers an immediate browser download.

        Mode 3 — Read-only: very old digitised-only issues have no
          download button at all → skipped gracefully.
        """
        try:
            return self._run_browser_command(
                lambda: self._download_issue_once(
                    issue_url, dest_dir, hint_prefix, flat=flat
                ),
                description="Issue download",
            )

        except Exception as e:
            logger.exception(f"Error downloading {issue_url}")
            return False, str(e)

    def _download_issue_once(self, issue_url: str, dest_dir: str,
                             hint_prefix: str | None,
                             flat: bool = False) -> tuple[bool, str]:
        """Perform one issue attempt; the public method supplies recovery."""
        from selenium.webdriver.common.by import By

        self._navigate(issue_url)
        time.sleep(2 + random.uniform(0, 0.5))

        if self._is_browser_blocked_page(self._driver):
            html, final_url = self._fetch_authenticated_html(
                issue_url,
                expected_scope="https://www.trains.com/",
            )
            mode, detail = self._detect_download_mode_from_html(html, final_url)
            if mode == "mode1" and detail:
                return self._fetch_pdf(
                    detail,
                    dest_dir,
                    hint_prefix,
                    self._cookie_dict(),
                    flat=flat,
                    issue_url=issue_url,
                )
            if detail == "gated":
                return False, _gated_issue_message(issue_url)
            if mode == "mode2":
                return False, (
                    "Flipbook download requires browser HTML access, but the "
                    f"site blocked the browser session: {issue_url}"
                )
            return False, f"No PDF download available for {issue_url} (read-only issue)"

        # ---- Mode 1: direct <a> download link -------------------------------
        pdf_url = None
        for el in self._driver.find_elements(By.CSS_SELECTOR, "a.ci-btn--secondary[href]"):
            href = (el.get_attribute("href") or "").strip()
            if href:
                pdf_url = href
                break
        if not pdf_url:
            for el in self._driver.find_elements(
                By.XPATH, "//a[normalize-space(.)='Download' and @href]"
            ):
                href = (el.get_attribute("href") or "").strip()
                if href:
                    pdf_url = href
                    break
        if pdf_url:
            return self._fetch_pdf(
                pdf_url, dest_dir, hint_prefix, self._cookie_dict(), flat=flat,
                issue_url=issue_url,
            )

        # ---- Membership gate ------------------------------------------------
        # The public cover card is not an interactive reader when the issue is
        # locked.  Return immediately instead of spending 60 seconds clicking
        # a paywall while waiting for a toolbar that cannot appear.
        if _is_membership_gated(self._driver):
            return False, _gated_issue_message(issue_url)

        # ---- Mode 2: flipbook reader ----------------------------------------
        # The btnDownloadPdf span only exists AFTER the reader is opened.
        # Detect the flipbook cover div or "Read Magazine" button as the trigger.
        if _has_flipbook_trigger(self._driver):
            return self._flipbook_download(issue_url, dest_dir, hint_prefix, flat=flat)

        # ---- Mode 3: no download available (read-only) ----------------------
        return False, f"No PDF download available for {issue_url} (read-only issue)"

    def _begin_browser_transfer(self):
        # A timed-out download may finish during the next issue. Never adopt its file.
        directory = tempfile.mkdtemp(prefix="issue-", dir=self._owned_staging)
        self._driver.execute_cdp_cmd("Browser.setDownloadBehavior", {
            "behavior": "allow", "downloadPath": directory,
        })
        return directory

    def _flipbook_download(self, issue_url: str, dest_dir: str,
                           hint_prefix: str | None, flat: bool = False) -> tuple[bool, str]:
        """
        Open the real3d-flipbook reader, click its download button, and wait
        for the PDF to land in self.download_dir, then rename/move it.
        """
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC

        if _is_membership_gated(self._driver):
            return False, _gated_issue_message(issue_url)

        transfer_dir = self._begin_browser_transfer()

        def pdf_files():
            return {
                f for f in os.listdir(transfer_dir)
                if f.lower().endswith(".pdf") and not f.endswith(".crdownload")
            }

        before = pdf_files()

        from selenium.webdriver.common.action_chains import ActionChains

        def stopped():
            return bool(self._stop_requested and self._stop_requested())

        def wait_or_stop(seconds: float) -> bool:
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                if stopped():
                    return False
                time.sleep(min(0.2, max(0, deadline - time.monotonic())))
            return not stopped()

        def _try_click(el):
            """Scroll into view and try ActionChains click, fall back to JS click."""
            if stopped():
                return False
            self._driver.execute_script(
                "arguments[0].scrollIntoView({block:'center'});", el
            )
            if not wait_or_stop(0.5):
                return False
            try:
                ActionChains(self._driver).move_to_element(el).click().perform()
            except Exception:
                if stopped():
                    return False
                try:
                    self._driver.execute_script("arguments[0].click();", el)
                except Exception:
                    pass
            return not stopped()

        def _find_reader_trigger():
            """Return the preview image (or its flipbook parent div) to click."""
            # The cover image has 'Magazine-Archives' in its src URL.
            # Its parent is the real3dflipbook div which holds the click handler.
            for img in self._driver.find_elements(By.TAG_NAME, "img"):
                try:
                    src = img.get_attribute("src") or ""
                    if "magazine-archives" in src.lower():
                        # Prefer the real3dflipbook parent div as click target
                        parent = self._driver.execute_script(
                            "return arguments[0].parentElement;", img
                        )
                        flipbook_div = self._driver.execute_script(
                            "return arguments[0].parentElement;", parent
                        )
                        if flipbook_div and "real3dflipbook" in (
                            flipbook_div.get_attribute("class") or ""
                        ):
                            return flipbook_div
                        return img
                except Exception:
                    continue
            # Fallback: an unlocked ci-media cover.  Do not click the cover of
            # a locked membership card; it is visually similar but has no
            # reader behind it.
            covers = self._driver.find_elements(
                By.CSS_SELECTOR,
                "div.ci-media:not(.ci-media--gated) div.ci-media__cover",
            )
            if covers:
                return covers[0]
            for label in ("PDF Edition", "Read Magazine"):
                buttons = self._driver.find_elements(
                    By.XPATH,
                    "//button[not(contains(@class, 'ci-btn--locked')) and "
                    f"contains(normalize-space(.), '{label}')]",
                )
                if buttons:
                    return buttons[0]
            return None

        def _find_download_control(driver):
            selectors = (
                "span[data-name='btnDownloadPdf']",
                "[data-name='btnDownloadPdf']",
                "a[href$='.pdf']",
            )
            for selector in selectors:
                controls = driver.find_elements(By.CSS_SELECTOR, selector)
                if controls:
                    return controls[0]
            return False

        # Step 1 & 2: click to open the reader, then wait for the download button.
        # Retry up to 5 times (some pages load the flipbook slowly or need a second click).
        btn_el = None
        for attempt in range(5):
            if stopped():
                return False, "cancelled"
            trigger = _find_reader_trigger()
            if trigger and not _try_click(trigger):
                return False, "cancelled"
            # Wait up to 12s per attempt for the download button to appear
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline and not stopped():
                btn_el = _find_download_control(self._driver)
                if btn_el:
                    break
                time.sleep(0.2)
            if stopped():
                return False, "cancelled"
            if btn_el:
                break

        if btn_el is None:
            return False, (
                "Flipbook download button never appeared after multiple attempts: "
                f"{issue_url}"
            )

        # Give the reader a brief moment after the button appears
        if not wait_or_stop(1):
            return False, "cancelled"

        # Step 3: JS-click the download button — record handles first so we can
        # identify any newly opened tab by set-difference rather than index.
        handles_before = set(self._driver.window_handles)
        original_handle = self._driver.current_window_handle
        self._driver.execute_script("arguments[0].click();", btn_el)
        self._log(f"  Clicked flipbook download button")

        # Step 4: check if a new tab opened containing the PDF URL
        if not wait_or_stop(2):
            return False, "cancelled"
        handles_after = set(self._driver.window_handles)
        new_handles = handles_after - handles_before
        if new_handles:
            new_handle = next(iter(new_handles))
            try:
                self._driver.switch_to.window(new_handle)
                new_url = self._driver.current_url
                if ".pdf" in new_url.lower():
                    cookies = self._cookie_dict()
                    self._driver.close()
                    self._driver.switch_to.window(original_handle)
                    return self._fetch_pdf(
                        new_url, dest_dir, hint_prefix, cookies, flat=flat,
                        issue_url=issue_url,
                    )
                self._driver.close()
            except Exception as _tab_err:
                self._log(f"  Warning: error handling new tab: {_tab_err}")
            finally:
                try:
                    self._driver.switch_to.window(original_handle)
                except Exception:
                    pass

        # Step 5: wait for a completed .pdf file in the download directory (90s)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if stopped():
                return False, "cancelled"
            after = pdf_files()
            new_files = after - before
            if new_files:
                if len(new_files) != 1:
                    return False, "Multiple browser downloads appeared. Retry this issue."
                new_path = os.path.join(transfer_dir, next(iter(new_files)))
                if not wait_or_stop(1):
                    return False, "cancelled"
                return self._rename_and_move(
                    new_path, dest_dir, hint_prefix, flat=flat,
                    issue_url=issue_url,
                )
            if not wait_or_stop(1.5):
                return False, "cancelled"

        return False, (
            "Flipbook download timed out (no file appeared within 90s): "
            f"{issue_url}"
        )

    def _fetch_pdf(self, url: str, dest_dir: str, hint_prefix: str | None,
                   cookies: list[dict], flat: bool = False,
                   issue_url: str | None = None) -> tuple[bool, str]:
        return fetch_pdf(url, dest_dir, hint_prefix, cookies, flat,
                         self.download_dir, self._log, issue_url=issue_url,
                         stop_requested=self._stop_requested)

    def _rename_and_move(self, src_path: str, dest_dir: str, hint_prefix: str | None,
                         flat: bool = False,
                         issue_url: str | None = None) -> tuple[bool, str]:
        return rename_and_move(
            src_path, dest_dir, hint_prefix, flat, self._log, issue_url=issue_url
        )


# ------------------------------------------------------------------------------
# Reverse-lookup: prefix → archive URL
# ------------------------------------------------------------------------------
def _archive_url_for_prefix(prefix: str) -> str | None:
    for info in MAGAZINES.values():
        if info["prefix"] == prefix:
            return info["url"]
    return None


# ------------------------------------------------------------------------------
# Worker thread
# ------------------------------------------------------------------------------
class WorkerSignals(QObject):
    log               = pyqtSignal(str)
    progress          = pyqtSignal(int, int)        # (current, total)
    magazine_progress = pyqtSignal(str, int, int)   # (mag_name, done, total)
    status_msg        = pyqtSignal(str)
    finished          = pyqtSignal()
    error             = pyqtSignal(str)


def _empty_job_result(catalog_only=False):
    return {"counts": {key: 0 for key in ("saved", "existing", "unavailable", "failed", "unresolved", "available", "cancelled")},
            "items": [], "catalog_only": bool(catalog_only), "incomplete": False,
            "last_complete_scan": None, "next_pages": {}}


def _job_title(url):
    slug = _issue_slug_from_url(url)
    return re.sub(r"[-_]+", " ", slug).strip().title() or url


def _job_status(detail):
    text = str(detail or "").lower()
    if ("read-only" in text or "no pdf download available" in text
            or "unavailable" in text or "membership" in text or "gated" in text):
        return "unavailable"
    return "failed"


def _selection_url(url):
    """Match rediscovered links without keeping signed query strings in run reports."""
    if not url or not (urlsplit(url).query or urlsplit(url).fragment):
        return url
    import hashlib
    return url.split("?")[0].split("#")[0] + "/~" + hashlib.sha256(url.encode()).hexdigest()


def _append_job_item(result, url, status, title=None, path=None, detail="", publication=None, special=False):
    result["items"].append({"url": _selection_url(url), "title": redact(title or _job_title(url)), "status": status,
        "path": path, "detail": str(detail or ""), "publication": publication, "special": bool(special)})
    result["counts"][status] += 1


class DownloadWorker(QThread):
    def __init__(self, magazines: list, base_dir: str, headless: bool,
                 test_mode: bool, cookies_path: str | None, newest_first: bool,
                 include_specials: bool = True, *, catalog_only: bool = False,
                 selected_urls: list[str] | None = None, start_year: int | None = None,
                 end_year: int | None = None, recent_only: bool = False,
                 new_only: bool = False, max_pages: int = 110):
        super().__init__()
        self.magazines       = magazines
        self.base_dir        = base_dir
        self.headless        = headless
        self.test_mode       = test_mode
        self.cookies_path    = cookies_path
        self.newest_first    = newest_first
        self.include_specials = include_specials
        self.catalog_only = bool(catalog_only)
        self.selected_urls = None if selected_urls is None else set(selected_urls)
        self.start_year, self.end_year = start_year, end_year
        self.recent_only, self.new_only = bool(recent_only), bool(new_only)
        self.max_pages = max(1, int(max_pages))
        self.signals         = WorkerSignals()
        self._stop_event = threading.Event()
        self._pause_condition = threading.Condition()
        self._paused = False
        self._start_time: float = 0.0
        self.outcome         = OUTCOME_IDLE
        self._pending_futures: dict = {}
        self._had_failures   = False
        self.result = _empty_job_result(self.catalog_only)

    def stop(self):
        self._stop_event.set()
        with self._pause_condition: self._pause_condition.notify_all()
        cancel_pending_futures(self._pending_futures)

    def pause(self):
        with self._pause_condition: self._paused = True

    def resume(self):
        with self._pause_condition:
            self._paused = False
            self._pause_condition.notify_all()

    def _checkpoint(self):
        with self._pause_condition:
            while self._paused and not self._stop_event.is_set(): self._pause_condition.wait(.1)
        return not self._stop_event.is_set()

    def _cooldown(self, seconds: float) -> bool:
        deadline = time.monotonic() + max(0, seconds)
        while not self._stop and time.monotonic() < deadline:
            if not self._checkpoint():
                return False
            self._stop_event.wait(min(.1, max(0, deadline - time.monotonic())))
        return not self._stop

    @property
    def _stop(self): return self._stop_event.is_set()

    @_stop.setter
    def _stop(self, value):
        if value: self._stop_event.set()

    def _log(self, msg: str):
        logger.info(msg)
        self.signals.log.emit(msg)

    def _emit_progress(self, done: int, total: int,
                       mag_name: str | None,
                       mag_done: dict, mag_total: dict) -> None:
        self.signals.progress.emit(done, total)
        if mag_name and mag_name in mag_total:
            mag_done[mag_name] = mag_done.get(mag_name, 0) + 1
            self.signals.magazine_progress.emit(
                mag_name, mag_done[mag_name], mag_total[mag_name]
            )
        elapsed = time.time() - self._start_time
        if elapsed > 0 and done > 0:
            rate = done / elapsed
            eta_sec = int((total - done) / rate) if rate > 0 else 0
            mins, secs = divmod(eta_sec, 60)
            eta_str = f"~{mins}m {secs:02d}s remaining" if eta_sec > 0 else "almost done"
        else:
            eta_str = "calculating..."
        self.signals.status_msg.emit(f"{done} / {total} issues · {eta_str}")

    def run(self):
        downloader = None
        self.outcome = OUTCOME_RUNNING
        self._had_failures = False
        try:
            if self.selected_urls == set():
                self.outcome = OUTCOME_NO_RESULTS
                return
            self._log("Starting browser…")
            downloader = MagazineDownloader(
                download_dir=self.base_dir,
                headless=self.headless,
                log_fn=self.signals.log.emit,
                stop_requested=lambda: not self._checkpoint(),
            )
            downloader.stage = self.signals.status_msg.emit

            # -- Authentication ---------------------------------------------
            logged_in = False
            if self.cookies_path and os.path.exists(self.cookies_path):
                cookies = load_cookies(self.cookies_path)
                if cookies:
                    downloader.add_cookies(cookies)
                    logged_in = downloader.is_logged_in()
                    if logged_in:
                        self._log("Authenticated via saved cookies.")
                    else:
                        self._log("Saved cookies did not authenticate — need to log in manually.")

            if not self.catalog_only and not logged_in:
                if self.headless:
                    self.result["auth_required"] = True
                    self.outcome = OUTCOME_FAILED
                    self.signals.error.emit(
                        "Not logged in and headless mode is ON.\n"
                        "Disable headless mode so you can log in via the browser window."
                    )
                    return
                self._log("Please log in via the browser window (you have 5 minutes)…")
                if not downloader.wait_for_manual_login(
                    timeout=LOGIN_TIMEOUT,
                    progress_fn=self.signals.status_msg.emit,
                    stop_requested=lambda: self._stop,
                ):
                    if self._stop:
                        self.outcome = OUTCOME_CANCELLED
                        self._log("Magazine login stopped by user.")
                        return
                    self.outcome = OUTCOME_FAILED
                    self.signals.error.emit("Login timed out. Please try again.")
                    return
                # Save fresh cookies
                if self.cookies_path:
                    downloader.save_cookies(self.cookies_path)
                    self._log(f"Cookies saved to {self.cookies_path}")

            # -- Collect all issue links ------------------------------------
            progress = load_progress()
            completed_set = set(progress["completed"])  # legacy compatibility for result handling
            # each task: (url, dest_dir, prefix, flat, mag_name)
            all_tasks: list[tuple[str, str, str, bool, str]] = []

            for mag_name in self.magazines:
                if self._stop:
                    break
                info        = MAGAZINES[mag_name]
                archive_url = info["url"]
                prefix      = info["prefix"]
                # Final organized location for this magazine
                dest_dir = os.path.join(self.base_dir, prefix)
                if not self.catalog_only:
                    os.makedirs(dest_dir, exist_ok=True)

                self._log(f"\n-- {mag_name} --")
                max_pages = min(self.max_pages, 3 if self.test_mode else self.max_pages)
                try:
                    links = downloader.collect_all_issue_links(
                        archive_url, max_pages=max_pages, hint_prefix=prefix
                    )
                except ArchiveScanError as exc:
                    self._had_failures = True
                    links = exc.partial_links
                    self._log(
                        f"  Archive scan incomplete for {mag_name}: {exc}"
                    )
                next_page = getattr(downloader, "next_archive_page", None)
                if next_page:
                    self.result["next_pages"][archive_url] = int(next_page)
                if not self.newest_first:   # list is already newest-first from the archive
                    links = list(reversed(links))
                all_tasks.extend([(link, dest_dir, prefix, False, mag_name) for link in links])

                if self.include_specials and not self._stop:
                    specials_url = archive_url + "special-issues/"
                    special_dir  = os.path.join(dest_dir, "Special Issues")
                    self._log(f"  Checking special issues at {specials_url}…")
                    try:
                        special_links = downloader.collect_all_issue_links(
                            specials_url,
                            max_pages=max_pages,
                            hint_prefix=prefix,
                            allow_empty=True,
                        )
                    except ArchiveScanError as exc:
                        self._had_failures = True
                        special_links = exc.partial_links
                        self._log(
                            f"  Special-issue scan incomplete for {mag_name}: {exc}"
                        )
                    next_page = getattr(downloader, "next_archive_page", None)
                    if next_page:
                        self.result["next_pages"][specials_url] = int(next_page)
                    if not self.newest_first:
                        special_links = list(reversed(special_links))
                    if special_links:
                        self._log(f"  Found {len(special_links)} special issue(s).")
                    all_tasks.extend([(link, special_dir, prefix, True, mag_name) for link in special_links])

            scoped_tasks = []
            for task in all_tasks:
                url, dest_dir, prefix, flat, mag_name = task
                if self.selected_urls is not None and _selection_url(url) not in self.selected_urls:
                    continue
                parsed = parse_pdf_filename(_issue_slug_from_url(url) + ".pdf", hint_prefix=prefix)
                if parsed and parsed[1]:
                    year = int(parsed[1])
                    if self.start_year is not None and year < self.start_year: continue
                    if self.end_year is not None and year > self.end_year: continue
                scoped_tasks.append(task)
            if self.recent_only and self.selected_urls is None:
                by_mag = {}
                for task in scoped_tasks:
                    parsed = parse_pdf_filename(_issue_slug_from_url(task[0]) + ".pdf", hint_prefix=task[2])
                    if parsed and parsed[1] and parsed[2]:
                        date = (int(parsed[1]), MONTH_NUM_FROM_NAME.get(parsed[2], 0))
                        by_mag.setdefault(task[4], []).append((date, task[0]))
                recent = {url for items in by_mag.values() for _, url in sorted(items, reverse=True)[:12]}
                scoped_tasks = [task for task in scoped_tasks if task[0] in recent]
            all_tasks = scoped_tasks
            existing_issue_indexes = {}
            for _, task_dest_dir, task_prefix, _, _ in all_tasks:
                index_key = _download_index_key(task_dest_dir, task_prefix)
                if index_key not in existing_issue_indexes:
                    existing_issue_indexes[index_key] = _index_existing_downloads(
                        task_dest_dir, task_prefix
                    )

            new_only = self.new_only and self.selected_urls is None
            if new_only or self.catalog_only:
                from archive_history import download_exclusions
                choices = download_exclusions(sys.modules[__name__], self.base_dir, existing_issue_indexes) if new_only else {}
                unavailable = set(progress.get("unavailable_scoped", []))
                keep = []
                for url, dest_dir, prefix, flat, mag_name in all_tasks:
                    if not self._checkpoint():
                        self.outcome = OUTCOME_CANCELLED
                        return
                    idx = existing_issue_indexes[_download_index_key(dest_dir, prefix)]
                    scoped = progress_key(url, dest_dir, flat)
                    parsed = parse_pdf_filename(_issue_slug_from_url(url) + ".pdf", prefix) if choices and not flat else None
                    reason = choices.get((prefix, parsed[1], parsed[2])) if parsed else None
                    damaged = []
                    paths = _existing_issue_paths(url, dest_dir, prefix, flat, idx, damaged.append)
                    if paths:
                        _append_job_item(self.result, url, "existing",
                                         path=str(paths[0]),
                                         publication=mag_name, special=flat)
                    elif reason in ("intentional", "unavailable"):
                        _append_job_item(self.result, url, "unavailable",
                                         detail="Excluded in Library" if reason == "intentional" else "Marked unavailable in Library",
                                         publication=mag_name, special=flat)
                    elif new_only and not damaged and scoped in unavailable and reason != "retry":
                        _append_job_item(self.result, url, "unavailable",
                                         detail="Previously reported unavailable",
                                         publication=mag_name, special=flat)
                    elif self.catalog_only:
                        _append_job_item(self.result, url, "available",
                                         detail="Damaged copy will be preserved." if damaged else "",
                                         publication=mag_name, special=flat)
                    else:
                        keep.append((url, dest_dir, prefix, flat, mag_name))
                all_tasks = keep

            if self.catalog_only:
                self.result["incomplete"] = bool(self._had_failures or self.result["next_pages"])
                self.outcome = OUTCOME_FAILED if self._had_failures else (OUTCOME_SUCCESS if self.result["items"] else OUTCOME_NO_RESULTS)
                return

            total = len(all_tasks)
            self._log(f"\nTotal issues found: {total}")

            if total == 0:
                if self._stop:
                    self.outcome = OUTCOME_CANCELLED
                elif self._had_failures:
                    self.outcome = OUTCOME_FAILED
                    self._log(
                        "Archive discovery was incomplete; no issues were available to download."
                    )
                else:
                    self.outcome = OUTCOME_NO_RESULTS
                if self.outcome == OUTCOME_NO_RESULTS:
                    self._log("No issues found to download.")
                return

            mag_done: dict[str, int] = {}
            mag_total: dict[str, int] = {}
            for _, _, _, _, mn in all_tasks:
                if mn:
                    mag_total[mn] = mag_total.get(mn, 0) + 1

            # -- Download each issue (Mode 1 parallel, Mode 2/3 sequential) ----
            self._start_time = time.time()
            done = 0
            with ThreadPoolExecutor(max_workers=3) as pool:
                pending: dict = {}   # future → (issue_url, mag_name)
                self._pending_futures = pending

                def drain_completed(block=False):
                    nonlocal done
                    if not pending:
                        return
                    completed, _ = wait(
                        tuple(pending),
                        timeout=None if block else 0,
                        return_when=FIRST_COMPLETED,
                    )
                    for fut in completed:
                        issue_url, mag_name, scoped_key_value = pending.pop(fut)
                        if fut.cancelled():
                            continue
                        try:
                            ok, result = fut.result()
                        except Exception as exc:
                            ok, result = False, str(exc)
                        if not ok:
                            self._had_failures = True
                        _handle_result(ok, result, issue_url,
                                       progress, completed_set, self._log,
                                       progress_key_value=scoped_key_value)
                        _append_job_item(
                            self.result, issue_url,
                            "saved" if ok else _job_status(result),
                            path=result if ok else None,
                            detail="" if ok else result,
                            publication=mag_name,
                        )
                        done += 1
                        self._emit_progress(done, total, mag_name, mag_done, mag_total)

                try:
                    for issue_url, dest_dir, prefix, flat, mag_name in all_tasks:
                        if not self._checkpoint():
                            self._log("Stopped by user.")
                            cancel_pending_futures(pending)
                            break
                        drain_completed()
                        if self._stop:
                            self._log("Stopped by user.")
                            cancel_pending_futures(pending)
                            break

                        scoped_key_value = progress_key(issue_url, dest_dir, flat)
                        existing_index = existing_issue_indexes[
                            _download_index_key(dest_dir, prefix)
                        ]
                        if existing_path := _repair_existing_issue(
                            issue_url, dest_dir, prefix, flat, existing_index, self._log,
                        ):
                            self._log(f"[exists] {issue_url}")
                            _append_job_item(self.result, issue_url, "existing", path=str(existing_path),
                                             publication=mag_name, special=flat)
                            completed_set.add(issue_url)
                            _record_progress_completion(progress, issue_url, scoped_key_value)
                            save_progress(progress, log_fn=self._log)
                            done += 1
                            self._emit_progress(done, total, mag_name, mag_done, mag_total)
                            continue

                        if _clear_stale_progress_completion(
                            progress,
                            issue_url,
                            dest_dir,
                            prefix,
                            flat,
                            existing_index=existing_index,
                            completed_set=completed_set,
                        ):
                            self._log(
                                f"[retry] Previously completed issue has no PDF in the destination: {issue_url}"
                            )
                            save_progress(progress, log_fn=self._log)

                        self._log(f"[{done + 1}/{total}] {issue_url}")
                        try:
                            def inspect_issue():
                                return downloader.detect_issue_mode(
                                    issue_url,
                                    hint_prefix=prefix,
                                )

                            mode, mode_detail = downloader._run_browser_command(
                                inspect_issue,
                                description="Issue inspection",
                            )
                            pdf_url = mode_detail
                        except Exception as e:
                            self._had_failures = True
                            self._log(f"  Error loading page: {e}")
                            _append_job_item(self.result, issue_url, "failed", detail=str(e),
                                             publication=mag_name, special=flat)
                            _handle_result(False, str(e), issue_url,
                                           progress, completed_set, self._log,
                                           progress_key_value=scoped_key_value)
                            done += 1
                            self._emit_progress(done, total, mag_name, mag_done, mag_total)
                            continue

                        if mode == "mode1":
                            try:
                                cookies = downloader._run_browser_command(
                                    lambda: [dict(c) for c in downloader._driver.get_cookies()],
                                    description="Read browser cookies",
                                )
                            except Exception as e:
                                self._had_failures = True
                                self._log(f"  Error reading browser cookies: {e}")
                                _append_job_item(self.result, issue_url, "failed", detail=str(e),
                                                 publication=mag_name, special=flat)
                                _handle_result(
                                    False, str(e), issue_url,
                                    progress, completed_set, self._log,
                                    progress_key_value=scoped_key_value,
                                )
                                done += 1
                                self._emit_progress(done, total, mag_name, mag_done, mag_total)
                                continue
                            self.signals.status_msg.emit(f"Downloading · {_job_title(issue_url)}")
                            fut = pool.submit(fetch_pdf, pdf_url, dest_dir, prefix,
                                cookies, flat, downloader.download_dir, self._log,
                                issue_url=issue_url, stop_requested=lambda: self._stop)
                            pending[fut] = (issue_url, mag_name, scoped_key_value)
                            if len(pending) >= 6:
                                drain_completed(block=True)
                            # Don't increment done yet — wait for future to complete
                        elif mode == "mode2":
                            try:
                                def download_flipbook():
                                    # A retry after a dead session needs the
                                    # issue page loaded again before looking
                                    # for the reader trigger.
                                    downloader._navigate(issue_url)
                                    time.sleep(2 + random.uniform(0, 0.5))
                                    return downloader._flipbook_download(
                                        issue_url, dest_dir, prefix, flat=flat
                                    )

                                ok, result = downloader._run_browser_command(
                                    download_flipbook,
                                    description="Flipbook download",
                                )
                            except Exception as e:
                                ok, result = False, str(e)
                            if not ok and "read-only" not in result and "No PDF download available" not in result:
                                self._had_failures = True
                            _handle_result(ok, result, issue_url,
                                           progress, completed_set, self._log,
                                           progress_key_value=scoped_key_value)
                            _append_job_item(self.result, issue_url,
                                             "saved" if ok else _job_status(result),
                                             path=result if ok else None,
                                             detail="" if ok else result,
                                             publication=mag_name, special=flat)
                            done += 1
                            self._emit_progress(done, total, mag_name, mag_done, mag_total)
                            self._cooldown(1 + random.uniform(0, 0.5))
                        else:  # mode3
                            if mode_detail == "gated":
                                self._had_failures = True
                                result = _gated_issue_message(issue_url)
                            else:
                                result = "No PDF download available (read-only issue)"
                            _handle_result(
                                False, result,
                                issue_url, progress, completed_set, self._log,
                                progress_key_value=scoped_key_value,
                            )
                            _append_job_item(self.result, issue_url, _job_status(result),
                                             detail=result, publication=mag_name, special=flat)
                            done += 1
                            self._emit_progress(done, total, mag_name, mag_done, mag_total)

                    # Stop requests cancel queued work; active requests are
                    # drained so the executor can shut down cleanly.
                    if self._stop:
                        cancel_pending_futures(pending)
                    while pending:
                        drain_completed(block=True)
                finally:
                    self._pending_futures = {}

            if self._stop:
                self.result["counts"]["cancelled"] += max(0, total - len(self.result["items"]))
                self.result["incomplete"] = True
                self.outcome = OUTCOME_CANCELLED
                self._log("\nSession cancelled.")
            elif self._had_failures:
                self.result["incomplete"] = True
                self.outcome = OUTCOME_FAILED
                self._log("\nSession finished with failures.")
            else:
                self.result["incomplete"] = bool(self.result["next_pages"])
                self.outcome = OUTCOME_SUCCESS
                counts = self.result["counts"]
                self._log(f"\nThis run saved {counts['saved']} PDFs, found {counts['existing']} existing "
                          f"and marked {counts['unavailable']} unavailable.")

            # Save cookies at the end of a successful run
            if self.cookies_path:
                downloader.save_cookies(self.cookies_path)

        except Exception as e:
            self.outcome = OUTCOME_FAILED
            logger.exception("Worker error")
            self.signals.error.emit(str(e))
        finally:
            if downloader:
                downloader.close()
            self.signals.finished.emit()


class AccountWorker(QThread):
    """Check or refresh the shared browser session without exposing cookie values."""
    def __init__(self, action: str, cookies_path: str | None):
        super().__init__()
        if action not in {"check", "sign_in", "refresh"}:
            raise ValueError("action must be check, sign_in, or refresh")
        self.action, self.cookies_path = action, cookies_path or DEFAULT_COOKIES_FILE
        self.signals = WorkerSignals()
        self.result = {"verified": False}
        self.outcome = OUTCOME_IDLE
        self._stop_event = threading.Event()

    def stop(self): self._stop_event.set()

    def run(self):
        browser = None
        self.outcome = OUTCOME_RUNNING
        try:
            self.signals.status_msg.emit(
                "Checking the saved Trains.com session…" if self.action == "check"
                else "Opening Trains.com sign-in…"
            )
            browser = MagazineDownloader(download_dir=_BASE_DIR, headless=False,
                                         log_fn=self.signals.log.emit,
                                         stop_requested=lambda: self._stop_event.is_set())
            cookies = load_cookies(self.cookies_path) if os.path.exists(self.cookies_path) else []
            if cookies: browser.add_cookies(cookies)
            verified = bool(cookies and browser.is_logged_in())
            if self.action == "check":
                self.result["verified"] = verified
                self.outcome = OUTCOME_SUCCESS if verified else OUTCOME_FAILED
                self.signals.status_msg.emit(
                    "Saved session verified." if verified
                    else "No valid saved session. Choose Sign in to authenticate."
                )
                return
            if not verified:
                self.signals.status_msg.emit(
                    "Saved session expired; sign in to refresh it…" if cookies
                    else "Sign in to Trains.com in the browser window…"
                )
                if not browser.wait_for_manual_login(timeout=LOGIN_TIMEOUT,
                        progress_fn=self.signals.status_msg.emit,
                        stop_requested=lambda: self._stop_event.is_set()):
                    self.outcome = OUTCOME_CANCELLED if self._stop_event.is_set() else OUTCOME_FAILED
                    if self.outcome == OUTCOME_FAILED:
                        self.signals.error.emit("Sign-in was not completed. Try again when Trains.com is available.")
                    return
                verified = browser.is_logged_in()
            if self._stop_event.is_set():
                self.outcome = OUTCOME_CANCELLED
                return
            if verified and self.action in {"sign_in", "refresh"}:
                browser.save_cookies(self.cookies_path)
            self.result["verified"] = bool(verified)
            self.outcome = OUTCOME_SUCCESS if verified else OUTCOME_FAILED
            self.signals.status_msg.emit(
                "Saved session verified and refreshed." if self.outcome == OUTCOME_SUCCESS
                else "Trains.com sign-in could not be verified."
            )
        except Exception as exc:
            self.result["detail"] = str(exc)
            self.outcome = OUTCOME_FAILED
            self.signals.error.emit(str(exc))
        finally:
            if browser: browser.close()
            self.signals.finished.emit()


class TrackPlanWorker(QThread):
    """Inspect local plans offline or download from the authenticated database."""

    def __init__(self, destination_dir: str, cookies_path: str | None, *,
                 catalog_only: bool = False, selected_urls: list[str] | None = None,
                 full_scan: bool = False, library_scan: bool = False):
        super().__init__()
        self.destination_dir = os.path.abspath(destination_dir)
        self.cookies_path = cookies_path or DEFAULT_COOKIES_FILE
        self.catalog_only = bool(catalog_only)
        self.selected_urls = None if selected_urls is None else set(selected_urls)
        self.full_scan = bool(full_scan)
        self.library_scan = bool(library_scan)
        self.signals = WorkerSignals()
        self._stop_event = threading.Event()
        self._pause_condition = threading.Condition()
        self._paused = False
        self._had_failures = False
        self.outcome = OUTCOME_IDLE
        self.result = _empty_job_result(self.catalog_only)

    def stop(self):
        self._stop_event.set()
        with self._pause_condition: self._pause_condition.notify_all()

    def pause(self):
        with self._pause_condition: self._paused = True

    def resume(self):
        with self._pause_condition:
            self._paused = False
            self._pause_condition.notify_all()

    def _checkpoint(self):
        with self._pause_condition:
            while self._paused and not self._stop_event.is_set(): self._pause_condition.wait(.1)
        return not self._stop_event.is_set()

    @property
    def _stop(self): return self._stop_event.is_set()

    @_stop.setter
    def _stop(self, value):
        if value: self._stop_event.set()

    def _log(self, message: str):
        message = redact(message)
        logger.info(message)
        self.signals.log.emit(message)

    def _fetch_page(self, downloader, session, url: str) -> tuple[str, str]:
        """Fetch an authenticated page, falling back to the signed-in browser."""
        try:
            with session.get(url, timeout=BROWSER_COMMAND_TIMEOUT) as response:
                response.raise_for_status()
                html = response.text
                final_url = str(getattr(response, "url", url) or url)
        except Exception as http_error:
            self._log("Authenticated page request failed; retrying in the browser…")

            def read_browser_page():
                downloader._navigate(url)
                time.sleep(1)
                if downloader._is_browser_blocked_page(downloader._driver):
                    raise TrackPlanAccessError(
                        "Trains.com denied access to the track plan page. "
                        "Refresh the shared cookies or check this account's access."
                    )
                return downloader._driver.page_source, downloader._driver.current_url

            try:
                html, final_url = downloader._run_browser_command(
                    read_browser_page,
                    description="Track plan page request",
                )
            except TrackPlanAccessError:
                raise
            except Exception as browser_error:
                raise ArchiveScanError(
                    f"Could not load {url}. HTTP request: {http_error}; "
                    f"browser request: {browser_error}"
                ) from browser_error

        final_canonical = _canonical_url(final_url)
        route = _canonical_url(TRACK_PLAN_DATABASE_URL)
        if not final_canonical.startswith(route):
            raise TrackPlanAccessError(
                f"Trains.com redirected away from the track plan database: "
                f"{final_url}"
            )
        expected = _canonical_url(url)
        if final_canonical != expected:
            raise ArchiveRedirectError(
                f"Track plan request redirected to an unexpected page: "
                f"{url} → {final_url}"
            )
        return html, final_url

    def run(self):
        downloader = None
        session = None
        authenticated = False
        self.outcome = OUTCOME_RUNNING
        self._had_failures = False
        try:
            if self.library_scan:
                from plan_library import scan_plan_library

                self.result = scan_plan_library(
                    Path(self.destination_dir), checkpoint=self._checkpoint,
                    progress=self.signals.progress.emit, status=self.signals.status_msg.emit,
                    log=self._log,
                )
                if self._stop:
                    self.outcome = OUTCOME_CANCELLED
                elif self.result["incomplete"]:
                    self.outcome = OUTCOME_FAILED
                else:
                    self.outcome = OUTCOME_SUCCESS if self.result["items"] else OUTCOME_NO_RESULTS
                return
            if self.selected_urls == set():
                self.outcome = OUTCOME_NO_RESULTS
                return
            os.makedirs(self.destination_dir, exist_ok=True)
            mapping_path = os.path.join(self.destination_dir, "track_plans.json")
            try:
                with open(mapping_path, "r", encoding="utf-8") as stream:
                    mapping_data = json.load(stream)
                if not isinstance(mapping_data, dict): mapping_data = {}
            except (OSError, ValueError):
                mapping_data = {}
            self.result["last_complete_scan"] = mapping_data.get("_last_complete_scan")

            def valid_plan(path):
                return bool(isinstance(path, str) and Path(path).resolve().parent == Path(self.destination_dir).resolve()
                            and Path(path).suffix.lower() == ".pdf" and os.path.isfile(path) and _verify_pdf(path))

            self._log("Starting browser for the track plan database…")
            downloader = MagazineDownloader(
                download_dir=self.destination_dir,
                headless=False,
                log_fn=self.signals.log.emit,
            )

            logged_in = False
            if self.cookies_path and os.path.exists(self.cookies_path):
                cookies = load_cookies(self.cookies_path)
                if cookies:
                    downloader.add_cookies(cookies)
                    logged_in = downloader.is_logged_in()
                    if logged_in:
                        self._log("Authenticated via the shared saved cookies.")
                    else:
                        self._log(
                            "Saved cookies did not authenticate — need to log in manually."
                        )

            if not logged_in:
                self._log(
                    "Please log in via the browser window (you have 5 minutes)…"
                )
                if not downloader.wait_for_manual_login(
                    timeout=LOGIN_TIMEOUT,
                    progress_fn=self.signals.status_msg.emit,
                    stop_requested=lambda: self._stop,
                ):
                    if self._stop:
                        self.outcome = OUTCOME_CANCELLED
                        self._log("Track plan login stopped by user.")
                        return
                    self.outcome = OUTCOME_FAILED
                    self.signals.error.emit("Login timed out. Please try again.")
                    return
                if self.cookies_path:
                    downloader.save_cookies(self.cookies_path)
                    self._log(f"Cookies saved to {self.cookies_path}")
            authenticated = True

            session = TrainsSession(downloader._cookie_dict())
            session.headers.update({
                "User-Agent": HTTP_USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/pdf,*/*",
            })

            plan_urls: list[str] = []
            plan_titles: dict[str, str] = {}
            page_number = 1
            max_page = 1
            scan_complete = False
            access_lost = False

            while page_number <= max_page:
                if self._stop:
                    self.outcome = OUTCOME_CANCELLED
                    self._log("Track plan scan stopped by user.")
                    return

                if not self._checkpoint():
                    break
                page_url = (
                    TRACK_PLAN_DATABASE_URL
                    if page_number == 1
                    else f"{TRACK_PLAN_DATABASE_URL}page/{page_number}/"
                )
                self.signals.status_msg.emit(
                    f"Scanning track plan page {page_number} of {max_page}…"
                )
                try:
                    time.sleep(TRACK_PLAN_REQUEST_DELAY)
                    html, _final_url = self._fetch_page(downloader, session, page_url)
                    page_plans, discovered_max = _extract_track_plan_listing(
                        html, page_url
                    )
                    for href, text in _extract_anchor_links(html, page_url):
                        canonical = _canonical_url(href)
                        if canonical in page_plans and text:
                            plan_titles[canonical] = text.strip()
                    if not page_plans:
                        raise ArchiveScanError(
                            f"Track plan database page {page_number} contained no plan links.",
                            partial_links=plan_urls,
                        )
                    new_plans = [url for url in page_plans if url not in plan_urls]
                    if not new_plans:
                        raise ArchiveScanError(
                            f"Track plan database page {page_number} repeated earlier links.",
                            partial_links=plan_urls,
                        )
                    plan_urls.extend(new_plans)
                    max_page = max(max_page, discovered_max)
                    if max_page > 500:
                        raise ArchiveScanError(
                            f"Track plan pagination reported an unexpected limit of {max_page} pages.",
                            partial_links=plan_urls,
                        )
                    self.signals.progress.emit(page_number, max_page)
                    self._log(
                        f"  Listing page {page_number}: {len(new_plans)} plans "
                        f"({len(plan_urls)} total)."
                    )
                except TrackPlanAccessError as exc:
                    self._had_failures = True
                    access_lost = True
                    self._log(f"Track plan access failed: {exc}")
                    break
                except Exception as exc:
                    self._had_failures = True
                    self._log(f"Track plan scan failed on page {page_number}: {exc}")
                    break

                page_number += 1
                scan_complete = page_number > max_page

            if self._stop:
                self.outcome = OUTCOME_CANCELLED
                self._log("Track plan scan stopped by user.")
                return
            if scan_complete and not access_lost and not self._had_failures:
                timestamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
                mapping_data["_last_complete_scan"] = self.result["last_complete_scan"] = timestamp
                atomic_json(mapping_path, mapping_data)
            else:
                self.result["incomplete"] = True
            if not plan_urls:
                self.outcome = OUTCOME_FAILED if self._had_failures else OUTCOME_NO_RESULTS
                if self.outcome == OUTCOME_NO_RESULTS:
                    self._log("No track plans were found.")
                return
            if access_lost:
                self._log(
                    "The authenticated session stopped working during discovery. "
                    "Refresh the shared cookies and start again."
                )
                self.outcome = OUTCOME_FAILED
                return

            if self.selected_urls is not None:
                plan_urls = [url for url in plan_urls if _selection_url(url) in self.selected_urls]

            if self.catalog_only:
                for plan_url in plan_urls:
                    record = mapping_data.get(plan_url, {})
                    path = record.get("path") if isinstance(record, dict) else None
                    valid = valid_plan(path)
                    title = plan_titles.get(plan_url) or (record.get("title") if isinstance(record, dict) else None) or _job_title(plan_url)
                    _append_job_item(self.result, plan_url, "existing" if valid else "available",
                                     title=title, path=path if valid else None)
                self.result["incomplete"] = not scan_complete or self._had_failures
                self.outcome = OUTCOME_FAILED if self._had_failures else (OUTCOME_SUCCESS if self.result["items"] else OUTCOME_NO_RESULTS)
                return

            self._log(
                f"Found {len(plan_urls)} track plans across "
                f"{page_number - 1} listing page(s)."
            )
            if not scan_complete:
                self._log(
                    "The database scan was incomplete; downloading plans already found."
                )

            progress = load_progress()
            total = len(plan_urls)
            done = 0
            downloaded = 0
            existing = 0

            for index, plan_url in enumerate(plan_urls, 1):
                if not self._checkpoint():
                    break
                slug = urlsplit(plan_url).path.rstrip("/").rsplit("/", 1)[-1]
                label = slug.replace("-", " ")
                self.signals.status_msg.emit(
                    f"Checking plan {index} of {total}: {label}"
                )
                stop_for_access = False

                old_record = mapping_data.get(plan_url, {})
                old_path = old_record.get("path") if isinstance(old_record, dict) else None
                old_pdf = old_record.get("pdf_url") if isinstance(old_record, dict) else None
                old_title = old_record.get("title") if isinstance(old_record, dict) else None
                if not self.full_scan and old_pdf and valid_plan(old_path):
                    title = plan_titles.get(plan_url) or old_title or label.title()
                    _append_job_item(self.result, plan_url, "existing", title=title, path=old_path)
                    existing += 1
                    done += 1
                    self.signals.progress.emit(done, total)
                    continue

                try:
                    time.sleep(TRACK_PLAN_REQUEST_DELAY)
                    html, _final_url = self._fetch_page(
                        downloader, session, plan_url
                    )
                    pdf_url = _extract_track_plan_pdf_url(html, plan_url)
                    title = plan_titles.get(plan_url) or _job_title(plan_url)
                    if not pdf_url:
                        self._had_failures = True
                        self._log(f"[error] No plan PDF link found: {plan_url}")
                        _append_job_item(self.result, plan_url, "unavailable", title=title, detail="No plan PDF link found")
                    else:
                        scoped_key = progress_key(
                            pdf_url, self.destination_dir, flat=True
                        )
                        filename = _track_plan_pdf_filename(pdf_url)
                        expected_path = os.path.join(
                            self.destination_dir, filename
                        )
                        mapped_path = old_record.get("path") if isinstance(old_record, dict) else None
                        maps_this_pdf = (
                            isinstance(old_record, dict)
                            and old_pdf == pdf_url
                            and mapped_path
                        )
                        if maps_this_pdf and valid_plan(mapped_path):
                            self._log(f"[exists] {filename}")
                            _record_progress_completion(
                                progress, pdf_url, scoped_key
                            )
                            save_progress(progress, log_fn=self._log)
                            mapping_data[plan_url] = {"pdf_url": pdf_url, "path": mapped_path, "title": title}
                            atomic_json(mapping_path, mapping_data)
                            _append_job_item(self.result, plan_url, "existing", title=title, path=mapped_path)
                            existing += 1
                        else:
                            time.sleep(TRACK_PLAN_REQUEST_DELAY)
                            ok, result = _download_track_plan_pdf(
                                session,
                                pdf_url,
                                self.destination_dir,
                                lambda: self._stop,
                            )
                            if ok:
                                self._log(f"  → {result}")
                                _record_progress_completion(
                                    progress, pdf_url, scoped_key
                                )
                                save_progress(progress, log_fn=self._log)
                                mapping_data[plan_url] = {"pdf_url": pdf_url, "path": result, "title": title}
                                atomic_json(mapping_path, mapping_data)
                                _append_job_item(self.result, plan_url, "saved", title=title, path=result)
                                downloaded += 1
                            elif result == "cancelled":
                                self._stop = True
                            else:
                                self._had_failures = True
                                self._log(f"[error] {filename}: {result}")
                                _append_job_item(self.result, plan_url, _job_status(result), title=title, detail=result)
                                if result.startswith("Access denied"):
                                    stop_for_access = True
                except TrackPlanAccessError as exc:
                    self._had_failures = True
                    self._log(f"[error] Track plan access stopped: {exc}")
                    _append_job_item(self.result, plan_url, "failed", title=label.title(), detail=str(exc))
                    stop_for_access = True
                except Exception as exc:
                    self._had_failures = True
                    self._log(f"[error] Could not process {plan_url}: {exc}")
                    _append_job_item(self.result, plan_url, "failed", title=label.title(), detail=str(exc))

                if self._stop:
                    break
                done += 1
                self.signals.progress.emit(done, total)
                self.signals.status_msg.emit(f"Processed {done} of {total} plans")
                if stop_for_access:
                    self._log(
                        "Trains.com denied access. Refresh the shared cookies or "
                        "check this account's access before starting again."
                    )
                    break

            if authenticated and self.cookies_path:
                downloader.save_cookies(self.cookies_path)

            if self._stop:
                self.result["incomplete"] = True
                self.result["counts"]["cancelled"] += max(0, total - len(self.result["items"]))
                self.outcome = OUTCOME_CANCELLED
                self._log("Track plan download stopped by user.")
            elif self._had_failures or not scan_complete:
                self.result["incomplete"] = True
                self.outcome = OUTCOME_FAILED
                self._log(
                    f"Track plan run finished with failures: {downloaded} downloaded, "
                    f"{existing} already present or skipped."
                )
            else:
                self.result["incomplete"] = False
                self.outcome = OUTCOME_SUCCESS
                self._log(
                    f"Track plan run complete: {downloaded} downloaded, "
                    f"{existing} already present or skipped."
                )
        except Exception as exc:
            self.outcome = OUTCOME_FAILED
            logger.exception("Track plan worker error")
            self.signals.error.emit(str(exc))
        finally:
            if session is not None:
                session.close()
            if downloader is not None:
                downloader.close()
            self.signals.finished.emit()


class OrganizeWorker(QThread):
    """Runs organize_pdfs in a background thread."""
    def __init__(self, source_dir: str, dest_dir: str, hint_prefix: str | None, *,
                 mode="move", stamp_metadata=True, force_recheck=False,
                 start_year=None, end_year=None, preview_copy=False,
                 catalog_prefix=None, cookies_path=None, gap_change=None,
                 metadata_preview=None, metadata_selection=None):
        super().__init__()
        self.source_dir  = source_dir
        self.dest_dir    = dest_dir
        self.hint_prefix = hint_prefix
        self.signals     = WorkerSignals()
        self.result      = None   # filled in by run()
        self._cancel_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()
        self.mode = mode
        self.stamp_metadata = stamp_metadata
        self.force_recheck = force_recheck
        self.start_year = start_year
        self.end_year = end_year
        self.preview_copy = preview_copy
        self.library_options = dict(catalog_prefix=catalog_prefix, cookies_path=cookies_path,
                                    gap_change=gap_change, metadata_preview=metadata_preview,
                                    metadata_selection=metadata_selection)
        self.outcome = OUTCOME_IDLE

    def stop(self):
        self._cancel_event.set()
        self._pause_event.set()

    def pause(self):
        self._pause_event.clear()

    def resume(self):
        self._pause_event.set()

    def run(self):
        self.outcome = OUTCOME_RUNNING
        try:
            self.result = organize_pdfs(
                self.source_dir,
                self.dest_dir,
                hint_prefix=self.hint_prefix,
                log_fn=self.signals.log.emit,
                progress_fn=self.signals.progress.emit,
                cancel_event=self._cancel_event,
                status_fn=self.signals.status_msg.emit,
                mode=self.mode,
                stamp_metadata=self.stamp_metadata,
                force_recheck=self.force_recheck,
                start_year=self.start_year,
                end_year=self.end_year,
                preview_copy=self.preview_copy,
                pause_event=self._pause_event,
                **self.library_options,
            )
        except Exception as e:
            self.outcome = OUTCOME_FAILED
            logger.exception("Organizer worker error")
            self.signals.error.emit(str(e))
        finally:
            if self.result is not None and self.outcome == OUTCOME_RUNNING:
                if self._cancel_event.is_set():
                    self.result.scan_complete = False
                    self.outcome = OUTCOME_CANCELLED
                elif not self.result.scan_complete:
                    self.outcome = OUTCOME_FAILED
                    self.signals.error.emit(
                        "Organizer scan was incomplete; partial results were retained."
                    )
                elif not any((
                    self.result.moved,
                    self.result.already_correct,
                    self.result.unrecognized,
                    self.result.corrupt,
                    self.result.scanned, self.result.coverage,
                )):
                    self.outcome = OUTCOME_NO_RESULTS
                else:
                    self.outcome = OUTCOME_SUCCESS
            if self.result is not None and self.mode not in ("audit", "repair", "restore"):
                result = self.result
                state = {
                    OUTCOME_SUCCESS: "Organization complete",
                    OUTCOME_NO_RESULTS: "Organization complete — no PDFs found",
                    OUTCOME_CANCELLED: "Organization cancelled — partial results",
                    OUTCOME_FAILED: "Organization incomplete — partial results",
                }.get(self.outcome, "Organization finished")
                skipped = result.unrecognized + result.corrupt
                self.signals.log.emit(
                    f"[summary] {state}: {result.moved} moved, {result.already_correct} already organized, {skipped} skipped."
                    f"\nMoved: {result.moved}\nAlready organized: {result.already_correct}"
                    f"\nUnrecognized: {result.unrecognized}\nUnreadable PDFs: {result.corrupt}"
                    f"\nConflicts: {result.conflicts}\nMetadata updated: {result.metadata_stamped}"
                    f"\nMode: {result.mode}\nScanned: {result.scanned}\nCopied: {result.copied}"
                    f"\nAmbiguous: {result.ambiguous}\nDuplicates: {result.duplicates}\nCached: {result.cached}"
                    f"\nJournal: {result.journal_path}"
                    "\nConflicts and metadata updates can overlap moved or already organized files."
                    + ("\nScan: Complete." if result.scan_complete else "\nScan: Partial; completed files and findings have been kept.")
                )
            self.signals.finished.emit()


class MissingIssuesWorker(QThread):
    """
    Downloads only the issues identified as missing by the organizer.
    Crawls the archive for the given magazine, matches URLs against the
    missing (year, month) pairs by parsing each URL slug, and downloads
    only those that are needed.
    """

    def __init__(self, prefix: str, archive_url: str,
                 missing_by_year: dict[str, list[str]],
                 dest_dir: str, cookies_path: str | None, headless: bool,
                 *, include_specials: bool = False, selected_urls: list[str] | None = None,
                 max_pages: int = 110):
        super().__init__()
        self.prefix          = prefix
        self.archive_url     = archive_url
        self.missing_by_year = missing_by_year   # {year: [month_names]}
        self.dest_dir        = dest_dir
        self.cookies_path    = cookies_path
        self.headless        = headless
        self.include_specials = bool(include_specials)
        self.selected_urls = None if selected_urls is None else set(selected_urls)
        self.max_pages = max(1, int(max_pages))
        self.signals         = WorkerSignals()
        self._stop_event = threading.Event()
        self._pause_condition = threading.Condition()
        self._paused = False
        self.outcome         = OUTCOME_IDLE
        self._had_failures   = False
        self.result = _empty_job_result(False)

    def stop(self):
        self._stop_event.set()
        with self._pause_condition: self._pause_condition.notify_all()

    def pause(self):
        with self._pause_condition: self._paused = True

    def resume(self):
        with self._pause_condition:
            self._paused = False
            self._pause_condition.notify_all()

    def _checkpoint(self):
        with self._pause_condition:
            while self._paused and not self._stop_event.is_set(): self._pause_condition.wait(.1)
        return not self._stop_event.is_set()

    @property
    def _stop(self): return self._stop_event.is_set()

    @_stop.setter
    def _stop(self, value):
        if value: self._stop_event.set()

    def _log(self, msg: str):
        msg = redact(msg)
        logger.info(msg)
        self.signals.log.emit(msg)

    def _cooldown(self, seconds: float) -> bool:
        deadline = time.monotonic() + max(0, seconds)
        while not self._stop and time.monotonic() < deadline:
            if not self._checkpoint():
                return False
            self._stop_event.wait(min(.1, max(0, deadline - time.monotonic())))
        return not self._stop

    def run(self):
        downloader = None
        self.outcome = OUTCOME_RUNNING
        self._had_failures = False
        try:
            if self.selected_urls == set():
                self.outcome = OUTCOME_NO_RESULTS
                return
            # Build set of (year, month) targets
            targets: set[tuple[str, str]] = {
                (year, month)
                for year, months in self.missing_by_year.items()
                for month in months
            }
            if not targets and not self.include_specials:
                self.outcome = OUTCOME_NO_RESULTS
                self._log("No missing issues to download.")
                return

            self._log(f"Searching for {len(targets)} missing issue(s) in the archive…")

            downloader = MagazineDownloader(
                download_dir=self.dest_dir,
                headless=self.headless,
                log_fn=self.signals.log.emit,
                stop_requested=lambda: not self._checkpoint(),
            )
            downloader.stage = self.signals.status_msg.emit

            # Authentication
            logged_in = False
            if self.cookies_path and os.path.exists(self.cookies_path):
                cookies = load_cookies(self.cookies_path)
                if cookies:
                    downloader.add_cookies(cookies)
                    logged_in = downloader.is_logged_in()
                    if logged_in:
                        self._log("Authenticated via saved cookies.")
                    else:
                        self._log("Saved cookies did not authenticate — need to log in manually.")

            if not logged_in:
                if self.headless:
                    self.result["auth_required"] = True
                    self.outcome = OUTCOME_FAILED
                    self.signals.error.emit(
                        "Not logged in and headless mode is ON.\n"
                        "Disable headless mode so you can log in via the browser window."
                    )
                    return
                self._log("Please log in via the browser window (you have 5 minutes)…")
                if not downloader.wait_for_manual_login(
                    timeout=LOGIN_TIMEOUT,
                    progress_fn=self.signals.status_msg.emit,
                    stop_requested=lambda: self._stop,
                ):
                    if self._stop:
                        self.outcome = OUTCOME_CANCELLED
                        self._log("Missing-issue login stopped by user.")
                        return
                    self.outcome = OUTCOME_FAILED
                    self.signals.error.emit("Login timed out. Please try again.")
                    return
                if self.cookies_path:
                    downloader.save_cookies(self.cookies_path)
                    self._log(f"Cookies saved to {self.cookies_path}")

            # Collect all issue URLs from the archive
            self._log(f"Scanning archive: {self.archive_url}")
            try:
                links = downloader.collect_all_issue_links(
                    self.archive_url, max_pages=self.max_pages, hint_prefix=self.prefix
                )
            except ArchiveScanError as exc:
                self._had_failures = True
                links = exc.partial_links
                self._log(
                    f"Archive scan incomplete for {self.prefix}: {exc}; "
                    f"continuing with {len(links)} issue(s) found so far."
                )
            next_page = getattr(downloader, "next_archive_page", None)
            if next_page: self.result["next_pages"][self.archive_url] = int(next_page)
            special_links = []
            if self.include_specials and not self._stop:
                specials_url = self.archive_url.rstrip("/") + "/special-issues/"
                self._log(f"Scanning special issues: {specials_url}")
                try:
                    special_links = downloader.collect_all_issue_links(
                        specials_url, max_pages=self.max_pages,
                        hint_prefix=self.prefix, allow_empty=True,
                    )
                except ArchiveScanError as exc:
                    self._had_failures = True
                    special_links = exc.partial_links
                    self._log(
                        f"Special-issue scan incomplete for {self.prefix}: {exc}; "
                        f"continuing with {len(special_links)} issue(s) found so far."
                    )
                next_page = getattr(downloader, "next_archive_page", None)
                if next_page:
                    self.result["next_pages"][specials_url] = int(next_page)
            if self._stop:
                self.outcome = OUTCOME_CANCELLED
                self._log("Missing-issue archive scan stopped by user.")
                return
            self._log(f"Found {len(links)} issues in archive. Matching against missing list…")

            # Match each URL to a (year, month) by parsing its slug
            matched: list[tuple[str, str, str]] = []  # (url, year, month)
            special: list[str] = []                   # urls with no parseable date
            progress = load_progress()
            completed_set = set(progress["completed"])  # legacy compatibility for result handling
            # Special issues use a separate file so they survive a progress-cache clear
            downloaded_specials = load_special_issues()
            special_dir = os.path.join(self.dest_dir, "Special Issues")
            existing_issue_indexes = {
                _download_index_key(self.dest_dir, self.prefix):
                    _index_existing_downloads(self.dest_dir, self.prefix),
                _download_index_key(special_dir, self.prefix):
                    _index_existing_downloads(special_dir, self.prefix),
            }
            for url in links:
                if self.selected_urls is not None and _selection_url(url) not in self.selected_urls:
                    continue
                slug = _issue_slug_from_url(url)
                parsed = parse_pdf_filename(slug + ".pdf", hint_prefix=self.prefix)
                if parsed:
                    _, year, month = parsed
                    if month:
                        from archive_coverage import edition_months
                        dates = edition_months(sys.modules[__name__], slug, month)
                        requested = next((m for m in dates if (year, m) in targets), None)
                        if requested:
                            matched.append((url, year, requested))
            if self.include_specials:
                for url in special_links:
                    if self.selected_urls is not None and _selection_url(url) not in self.selected_urls:
                        continue
                    # Special issue — skip if already downloaded in a prior run
                    special_key_value = progress_key(url, special_dir, True)
                    if _repair_existing_issue(
                        url, special_dir, self.prefix, True,
                        existing_issue_indexes[_download_index_key(special_dir, self.prefix)],
                        self._log,
                    ):
                        _record_progress_completion(progress, url, special_key_value)
                        _append_job_item(self.result, url, "existing", publication=self.prefix, special=True)
                        downloaded_specials.add(special_key_value)
                        save_special_issues(downloaded_specials, log_fn=self._log)
                        save_progress(progress, log_fn=self._log)
                        continue
                    if special_key_value in downloaded_specials:
                        # The cache is only a hint; retry if its PDF disappeared.
                        downloaded_specials.discard(special_key_value)
                        _clear_progress_completion(
                            progress, url, special_key_value,
                            completed_set=completed_set,
                        )
                        save_special_issues(downloaded_specials, log_fn=self._log)
                        save_progress(progress, log_fn=self._log)
                    special.append(url)

            matched_urls = {url for url, _, _ in matched}
            for year, month in sorted(targets):
                if not any(y == year and m.casefold() == month.casefold() for _, y, m in matched):
                    _append_job_item(self.result, "", "unresolved", title=f"{month} {year}", detail="No matching archive issue URL was found", publication=self.prefix)
            if not matched and not special:
                self.outcome = (
                    OUTCOME_FAILED if self._had_failures else OUTCOME_NO_RESULTS
                )
                if self._had_failures:
                    self._log(
                        "Archive discovery was incomplete; could not confirm whether "
                        "the requested missing issues are available."
                    )
                else:
                    self._log("Could not match any missing issues to archive URLs.")
                self._log("Targets: " + ", ".join(f"{y}/{m}" for y, m in sorted(targets)))
                sample_slugs = [url.rstrip("/").split("/")[-1] for url in links[:5]]
                self._log("Sample URL slugs: " + ", ".join(sample_slugs))
                return

            total = len(matched) + len(special)
            self._log(f"Matched {len(matched)} regular issue(s) and {len(special)} special issue(s) to download.")
            self.signals.progress.emit(0, total)

            if special:
                os.makedirs(special_dir, exist_ok=True)

            dl_count = 0
            for i, (url, year, month) in enumerate(matched, 1):
                if not self._checkpoint():
                    self._log("Stopped by user.")
                    break

                scoped_key_value = progress_key(url, self.dest_dir, False)
                if existing_path := _repair_existing_issue(
                    url, self.dest_dir, self.prefix, False,
                    existing_issue_indexes[_download_index_key(self.dest_dir, self.prefix)],
                    self._log,
                ):
                    _append_job_item(self.result, url, "existing", title=f"{month} {year}",
                                     path=str(existing_path),
                                     publication=self.prefix)
                    self._log(f"[exists] {month} {year}")
                    completed_set.add(url)
                    _record_progress_completion(progress, url, scoped_key_value)
                    save_progress(progress, log_fn=self._log)
                    dl_count += 1
                    self.signals.progress.emit(dl_count, total)
                    continue

                if _clear_stale_progress_completion(
                    progress,
                    url,
                    self.dest_dir,
                    self.prefix,
                    False,
                    existing_index=existing_issue_indexes[
                        _download_index_key(self.dest_dir, self.prefix)
                    ],
                    completed_set=completed_set,
                ):
                    self._log(
                        f"[retry] Previously completed issue has no PDF in the destination: {url}"
                    )
                    save_progress(progress, log_fn=self._log)

                self._log(f"[{i}/{total}] {month} {year}  —  {url}")
                os.makedirs(os.path.join(self.dest_dir, year), exist_ok=True)

                try:
                    ok, result = downloader.download_issue(
                        url, dest_dir=self.dest_dir, hint_prefix=self.prefix
                    )
                except Exception as exc:
                    ok, result = False, str(exc)
                if not ok and "read-only" not in result and "No PDF download available" not in result:
                    self._had_failures = True
                _handle_result(
                    ok, result, url, progress, completed_set, self._log,
                    progress_key_value=scoped_key_value,
                )
                _append_job_item(self.result, url, "saved" if ok else _job_status(result),
                                 title=f"{month} {year}", path=result if ok else None,
                                 detail="" if ok else result, publication=self.prefix)
                if ok:
                    self._log(f"  Downloaded: {result}")

                dl_count += 1
                self.signals.progress.emit(dl_count, total)
                if not self._stop:
                    self._cooldown(1 + random.uniform(0, 0.5))

            for url in special:
                if not self._checkpoint():
                    self._log("Stopped by user.")
                    break

                slug = url.rstrip("/").split("/")[-1]
                self._log(f"[special] {slug}  —  {url}")
                scoped_key_value = progress_key(url, special_dir, True)

                try:
                    ok, result = downloader.download_issue(
                        url, dest_dir=special_dir, hint_prefix=self.prefix, flat=True
                    )
                except Exception as exc:
                    ok, result = False, str(exc)
                if not ok and "read-only" not in result and "No PDF download available" not in result:
                    self._had_failures = True
                _handle_result(
                    ok, result, url, progress, completed_set, self._log,
                    progress_key_value=scoped_key_value,
                )
                _append_job_item(self.result, url, "saved" if ok else _job_status(result),
                                 path=result if ok else None, detail="" if ok else result,
                                 publication=self.prefix, special=True)
                if ok:
                    downloaded_specials.add(scoped_key_value)
                    save_special_issues(downloaded_specials, log_fn=self._log)
                    self._log(f"  Downloaded: {result}")
                elif "read-only" in result or "No PDF download available" in result:
                    downloaded_specials.discard(scoped_key_value)
                    save_special_issues(downloaded_specials, log_fn=self._log)

                dl_count += 1
                self.signals.progress.emit(dl_count, total)
                if url != special[-1] and not self._stop:
                    self._cooldown(1 + random.uniform(0, 0.5))

            if self._stop:
                self.outcome = OUTCOME_CANCELLED
                self._log("\nMissing-issue download cancelled.")
            elif self._had_failures:
                self.outcome = OUTCOME_FAILED
                self._log("\nMissing-issue download finished with failures.")
            else:
                self.outcome = OUTCOME_SUCCESS
                self._log("\nMissing-issue download complete.")

            if self.cookies_path:
                downloader.save_cookies(self.cookies_path)

        except Exception as e:
            self.outcome = OUTCOME_FAILED
            logger.exception("MissingIssuesWorker error")
            self.signals.error.emit(str(e))
        finally:
            if downloader:
                downloader.close()
            self.signals.finished.emit()


# ------------------------------------------------------------------------------
# The supported desktop entry point is Tauri. Keep this module importable for
# worker_main, archive repair tools and existing Python integrations.
if __name__ == "__main__":
    raise SystemExit("Open Trains.com Archive, or run npm run tauri -- dev from desktop-ui. See README.md for worker setup.")
