"""Offline job-level regressions using disposable archives and valid tiny PDFs."""
from pathlib import Path
from types import SimpleNamespace
import threading

import pytest

import trains_app as app


ARCHIVE = "https://www.trains.com/mrr/magazine/"
PLANS = app.TRACK_PLAN_DATABASE_URL


def pdf(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = app.pypdf.PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(path)


@pytest.fixture
def browser(monkeypatch, tmp_path):
    state = SimpleNamespace(links={}, inspected=[], saved=[], logged_in=True, manual=[])

    class Browser:
        def __init__(self, download_dir, **kwargs):
            self.download_dir = download_dir
            self._driver = SimpleNamespace(get_cookies=lambda: [])

        def collect_all_issue_links(self, archive, **kwargs):
            return state.links.get(archive, [])

        def detect_issue_mode(self, url, **kwargs):
            state.inspected.append(url)
            return "mode1", url + "file.pdf"

        def download_issue(self, url, **kwargs):
            state.inspected.append(url)
            return False, "No PDF download available"

        def _run_browser_command(self, fn, **kwargs):
            return fn()

        def _cookie_dict(self):
            return []

        def add_cookies(self, cookies):
            pass

        def is_logged_in(self):
            return state.logged_in

        def wait_for_manual_login(self, **kwargs):
            state.manual.append(True)
            state.logged_in = True
            return True

        def save_cookies(self, path):
            state.saved.append(path)

        def close(self):
            pass

    monkeypatch.setattr(app, "MagazineDownloader", Browser)
    monkeypatch.setattr(app, "PROGRESS_FILE", str(tmp_path / "progress.json"))
    monkeypatch.setattr(app, "SPECIAL_ISSUES_FILE", str(tmp_path / "special.json"))
    monkeypatch.setattr(app, "TRACK_PLAN_REQUEST_DELAY", 0)
    monkeypatch.setattr(app.time, "sleep", lambda seconds: None)
    return state


def magazines(root, **kwargs):
    return app.DownloadWorker(["Model Railroader"], str(root), False, False, None, True,
                              include_specials=False, **kwargs)


def test_preview_limits_year_and_does_not_stamp_or_download(browser, tmp_path):
    browser.links[ARCHIVE] = [ARCHIVE + slug + "/" for slug in
                              ("january-2024", "february-2024", "march-2023")]
    existing = tmp_path / "MRR" / "MRR-01-January-2024.pdf"
    pdf(existing)
    before = existing.read_bytes()
    worker = magazines(tmp_path, catalog_only=True, start_year=2024, end_year=2024)
    worker.run()
    assert [item["status"] for item in worker.result["items"]] == ["existing", "available"]
    assert existing.read_bytes() == before
    assert not Path(app.PROGRESS_FILE).exists()
    assert browser.inspected == []


def test_new_only_retries_corrupt_and_indexes_once(browser, tmp_path, monkeypatch):
    links = [ARCHIVE + month + "-2024/" for month in ("january", "february", "march")]
    browser.links[ARCHIVE] = links
    root = tmp_path / "MRR" / "2024"
    pdf(root / "MRR-02-February-2024.pdf")
    pdf(root / "MRR-03-March-2024.pdf")
    damaged = root / "MRR-01-January-2024.pdf"
    damaged.write_bytes(b"broken")
    from unittest.mock import patch
    monkeypatch.setattr(app, "fetch_pdf", lambda *args, **kw: (False, "read-only"))
    for preview in [True, False]:
        with patch.object(app, "_index_existing_downloads", wraps=app._index_existing_downloads) as index:
            worker = magazines(tmp_path, new_only=True, catalog_only=preview)
            worker.run()
            assert worker.result["counts"]["existing"] == 2
            assert worker.result["counts"]["available" if preview else "unavailable"] == 1
            assert index.call_count == 1
    assert browser.inspected == links[:1]
    assert damaged.read_bytes() == b"broken"


def test_regular_download_indexes_once_per_destination(browser, tmp_path, monkeypatch):
    from unittest.mock import patch
    browser.links[ARCHIVE] = [ARCHIVE + month + "-2024/" for month in ("january", "february")]
    for name in ("MRR-01-January-2024.pdf", "MRR-02-February-2024.pdf"):
        pdf(tmp_path / "MRR" / name)
    with patch.object(app, "_index_existing_downloads", wraps=app._index_existing_downloads) as index:
        worker = magazines(tmp_path)
        worker.run()
        assert worker.result["counts"]["existing"] == 2
        assert index.call_count == 1


def test_new_only_respects_excluded_gaps_and_can_retry_unavailable(browser, tmp_path, monkeypatch):
    monkeypatch.setattr(app, "_BASE_DIR", str(tmp_path/"settings"))
    root = tmp_path / "library"
    pdf(root/"MRR"/"MRR-March-2024.pdf")
    for month, reason in (("January","intentional"), ("February","retry")):
        app.organize_pdfs(root, root, mode="scan",
                          gap_change=dict(prefix="MRR",year="2024",month=month,reason=reason))
    jan, feb = (ARCHIVE + m + "-2024/" for m in ("january","february"))
    browser.links[ARCHIVE] = [jan, feb]
    monkeypatch.setattr(app,"load_progress",lambda:dict(completed=[], unavailable_scoped=[
        app.progress_key(feb,str(root/"MRR"),False)]))
    worker = magazines(root, new_only=True, recent_only=True, catalog_only=True)
    worker.run()
    assert [r["status"] for r in worker.result["items"]] == ["unavailable","available"]
    assert "Excluded" in worker.result["items"][0]["detail"]


def test_background_login_failure_is_actionable_and_never_prompts(browser, tmp_path):
    browser.logged_in=False
    worker = magazines(tmp_path, new_only=True, recent_only=True)
    worker.headless=True
    worker.run()
    assert worker.outcome == app.OUTCOME_FAILED
    assert worker.result["auth_required"] is True and not browser.manual


def test_selected_retry_and_new_only_skip_saved_and_unavailable(browser, tmp_path, monkeypatch):
    a, b = ARCHIVE + "january-2024/", ARCHIVE + "february-2024/"
    browser.links[ARCHIVE] = [a, b]
    monkeypatch.setattr(app, "fetch_pdf", lambda *args, **kw: (False, "interrupted"))
    worker = magazines(tmp_path, selected_urls=[a])
    worker.run()
    assert worker.result["counts"]["failed"] == 1
    assert browser.inspected == [a]
    monkeypatch.setattr(app, "fetch_pdf", lambda *args, **kw: (False, "read-only"))
    retry = magazines(tmp_path, selected_urls=[i["url"] for i in worker.result["items"]])
    retry.run()
    assert retry.result["counts"]["unavailable"] == 1
    newest = magazines(tmp_path, new_only=True)
    newest.run()
    assert browser.inspected == [a, a, b]
    assert newest.result["counts"]["unavailable"] == 2  # one remembered, one newly checked
    assert newest.result["counts"]["failed"] == 0


def test_recent_and_explicit_empty_selection(browser, tmp_path):
    browser.links[ARCHIVE] = [ARCHIVE + f"january-{year}/" for year in range(2026, 2000, -1)]
    worker = magazines(tmp_path, catalog_only=True, recent_only=True)
    worker.run()
    assert [i["url"] for i in worker.result["items"]] == browser.links[ARCHIVE][:12]
    oldest_first = magazines(tmp_path, catalog_only=True, recent_only=True)
    oldest_first.newest_first = False
    oldest_first.run()
    assert [i["url"] for i in oldest_first.result["items"]] == list(reversed(browser.links[ARCHIVE][:12]))
    empty = magazines(tmp_path, selected_urls=[])
    empty.run()
    assert not browser.inspected


def test_explicit_selection_overrides_recent_and_new_filters(browser, tmp_path, monkeypatch):
    urls = [ARCHIVE + f"january-{year}/" for year in range(2026, 2000, -1)]
    browser.links[ARCHIVE] = urls
    preview = magazines(tmp_path, catalog_only=True, recent_only=True,
                        selected_urls=[urls[-1]])
    preview.run()
    assert [item["url"] for item in preview.result["items"]] == [urls[-1]]

    monkeypatch.setattr(app, "load_progress", lambda: {
        "completed": [], "completed_scoped": [], "failed": [{"url": urls[-1]}]
    })
    monkeypatch.setattr(app, "fetch_pdf", lambda *args, **kw: (False, "read-only"))
    retry = magazines(tmp_path, new_only=True, selected_urls=[urls[-1]])
    retry.run()
    assert browser.inspected == [urls[-1]]


def test_new_only_history_is_scoped_to_the_selected_destination(browser, tmp_path, monkeypatch):
    url = ARCHIVE + "january-2024/"
    browser.links[ARCHIVE] = [url]
    other_key = app.progress_key(url, str(tmp_path / "other" / "MRR"), False)
    monkeypatch.setattr(app, "load_progress", lambda: {
        "completed": [], "completed_scoped": [other_key],
        "unavailable_scoped": [], "failed": [],
    })
    other = magazines(tmp_path, catalog_only=True, new_only=True)
    other.run()
    assert [item["status"] for item in other.result["items"]] == ["available"]

    same_key = app.progress_key(url, str(tmp_path / "MRR"), False)
    monkeypatch.setattr(app, "load_progress", lambda: {
        "completed": [], "completed_scoped": [],
        "unavailable_scoped": [same_key], "failed": [],
    })
    skipped = magazines(tmp_path, catalog_only=True, new_only=True)
    skipped.run()
    assert [item["status"] for item in skipped.result["items"]] == ["unavailable"]


@pytest.mark.parametrize("specials", [False, True])
def test_missing_reports_unmatched_and_only_fetches_opted_in_specials(browser, tmp_path, specials):
    extra = ARCHIVE + "special-issues/scenery/"
    browser.links[ARCHIVE] = [ARCHIVE + "unrecognized/"]
    browser.links[ARCHIVE + "special-issues/"] = [extra]
    worker = app.MissingIssuesWorker("MRR", ARCHIVE, {"2025": ["May"]},
                                     str(tmp_path), None, False, include_specials=specials)
    worker.run()
    assert worker.result["counts"]["unresolved"] == 1
    assert browser.inspected == ([extra] if specials else [])


def test_track_plan_sources_survive_collisions_deletion_corruption_and_rescan(
    browser, tmp_path, monkeypatch
):
    seen, downloaded = [], []
    destination = tmp_path / "plans"
    a, b = PLANS + "first/", PLANS + "second/"

    def page(self, downloader, session, url):
        seen.append(url)
        if url == PLANS:
            return f'<a href="{a}">Forest route</a><a href="{b}">Mill route</a>', url
        return f'<a href="{url}shared.pdf">Track plan PDF</a>', url

    def download(session, url, folder, stop):
        path = Path(folder) / f"shared ({len(downloaded) + 1}).pdf"
        pdf(path)
        downloaded.append(path)
        return True, str(path)

    monkeypatch.setattr(app.TrackPlanWorker, "_fetch_page", page)
    monkeypatch.setattr(app, "_download_track_plan_pdf", download)
    pdf(destination / "shared.pdf")

    def run(**kwargs):
        seen.clear()
        job = app.TrackPlanWorker(str(destination), str(tmp_path / "cookies"), **kwargs)
        job.run()
        assert job.outcome == app.OUTCOME_SUCCESS
        return job.result

    preview = run(catalog_only=True)
    assert [i["title"] for i in preview["items"]] == ["Forest route", "Mill route"]
    assert seen == [PLANS] and not downloaded
    assert run(selected_urls=[a])["counts"]["saved"] == 1
    assert run()["counts"]["saved"] == 1
    assert run()["counts"]["existing"] == 2 and seen == [PLANS]
    full = run(full_scan=True)
    assert full["last_complete_scan"] and seen == [PLANS, a, b]
    assert full["counts"]["existing"] == 2
    paths = [Path(item["path"]) for item in full["items"]]
    paths[0].unlink()
    paths[1].write_bytes(b"corrupt")
    recovered = run()
    assert recovered["counts"]["saved"] == 2, recovered
    assert downloaded[1].read_bytes() == b"corrupt"


def test_pause_blocks_and_stop_unblocks(browser, tmp_path):
    job = magazines(tmp_path)
    job.pause()
    entered = threading.Event()
    exited = threading.Event()

    def check():
        entered.set()
        assert not job._checkpoint()
        exited.set()

    thread = threading.Thread(target=check, daemon=True)
    thread.start()
    assert entered.wait(1)
    assert not exited.wait(.05)
    job.stop()
    assert exited.wait(1)


def test_account_check_never_prompts_or_rewrites_session(browser, tmp_path):
    cookies = tmp_path / "cookies.json"
    cookies.write_text('[{"name":"auth","value":"test"}]', encoding="utf-8")
    check = app.AccountWorker("check", str(cookies))
    check.run()
    assert check.result["verified"]
    assert browser.saved == browser.manual == []
    refresh = app.AccountWorker("refresh", str(cookies))
    refresh.run()
    assert refresh.result["verified"]
    assert browser.saved == [str(cookies)]


def test_account_refresh_prompts_and_saves_when_saved_session_is_invalid(browser, tmp_path):
    cookies = tmp_path / "cookies.json"
    cookies.write_text('[{"name":"auth","value":"expired"}]', encoding="utf-8")
    browser.logged_in = False
    refresh = app.AccountWorker("refresh", str(cookies))
    refresh.run()
    assert refresh.outcome == app.OUTCOME_SUCCESS
    assert refresh.result["verified"]
    assert browser.manual == [True]
    assert browser.saved == [str(cookies)]
