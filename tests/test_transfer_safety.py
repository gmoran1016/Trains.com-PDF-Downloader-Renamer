"""Offline regressions for transfer ownership, scope, cancellation and durability."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import os

import pytest
import requests

import trains_app as app
from tests.test_trains_app import _make_valid_pdf_bytes

ROOT = "https://www.trains.com/"
URL = ROOT + "files/download.pdf"


class Response:
    def __init__(self, chunks=(), location=None):
        self.status_code = 302 if location else 200
        self.headers = {"Location": location} if location else {}
        self.chunks = chunks
        self.closed = False

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size):
        yield from self.chunks

    def close(self):
        self.closed = True


def fetch(tmp_path, **kwargs):
    return app.fetch_pdf(URL, str(tmp_path), "MRR", {}, True, str(tmp_path),
                         lambda _: None, **kwargs)


def test_interrupted_stream_preserves_original_and_closes_response(tmp_path, monkeypatch):
    original = tmp_path / "download.pdf"
    original.write_bytes(_make_valid_pdf_bytes())
    digest = sha256(original.read_bytes()).digest()

    def stream():
        yield b"partial"
        raise OSError("interrupted https://user:secret@www.trains.com/x?token=secret#secret")

    response = Response(stream())
    monkeypatch.setattr(requests, "get", lambda *a, **kw: response)
    monkeypatch.setattr(app.time, "sleep", lambda _: None)
    ok, error = fetch(tmp_path)
    assert not ok and "secret" not in error
    assert sha256(original.read_bytes()).digest() == digest
    assert list(tmp_path.iterdir()) == [original]
    assert response.closed


def test_parallel_identical_basenames_publish_distinct_valid_files(tmp_path, monkeypatch):
    data = _make_valid_pdf_bytes()
    monkeypatch.setattr(requests, "get", lambda *a, **kw: Response([data]))
    monkeypatch.setattr(app.time, "sleep", lambda _: None)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(fetch, [tmp_path, tmp_path]))
    assert all(ok and app._verify_pdf(path) for ok, path in results)
    assert len({path for _, path in results}) == 2
    assert len(list(tmp_path.iterdir())) == 2


def test_cancel_between_chunks_discards_only_owned_files(tmp_path, monkeypatch):
    stopped = False

    def stream():
        nonlocal stopped
        yield b"partial"
        stopped = True
        yield b"more"
        pytest.fail("read past cancellation")

    response = Response(stream())
    monkeypatch.setattr(requests, "get", lambda *a, **kw: response)
    monkeypatch.setattr(app.random, "uniform", lambda *a: -0.5)
    assert fetch(tmp_path, stop_requested=lambda: stopped) == (False, "cancelled")
    assert response.closed and not list(tmp_path.iterdir())


@pytest.mark.parametrize("target", ["http://www.trains.com/x", "https://evil.invalid/x",
                                    "https://www.trains.com@evil.invalid/x",
                                    "https://www.trains.com:8080/x"])
def test_redirect_and_direct_rejected_before_sending(target, monkeypatch):
    from archive_http import TrainsSession, UnsafeURL
    seen = []
    monkeypatch.setattr(requests, "get", lambda url, **kw: seen.append(url) or Response(location=target))
    session = TrainsSession({"session": "private"})
    with pytest.raises(UnsafeURL):
        session.get(URL, media=True)
    with pytest.raises(UnsafeURL):
        session.get(target, media=True)
    assert seen == [URL]
    assert app.MagazineDownloader._detect_download_mode_from_html(
        f'<a href="{target}.pdf">Download</a>', ROOT)[0] != "mode1"


def test_redirect_preserves_scope_and_anonymizes_approved_media(monkeypatch):
    from archive_http import TrainsSession
    monkeypatch.setenv("TRAINS_MEDIA_HOSTS", "media.example")
    cookies = [
        {"name": "a", "value": "host", "domain": "www.trains.com", "path": "/files"},
        {"name": "b", "value": "domain", "domain": ".trains.com", "secure": True},
        {"name": "c", "value": "wrong", "domain": ".trains.com", "path": "/private"},
        {"name": "d", "value": "expired", "domain": ".trains.com", "expiry": 1},
    ]
    seen = []
    locations = iter(["https://trains.com/files/a.pdf", "https://media.example/x.pdf", None])

    def get(url, **kw):
        assert kw["allow_redirects"] is False
        assert "Cookie" not in kw["headers"]
        assert "Authorization" not in kw["headers"]
        headers = requests.Request("GET", url, cookies=kw["cookies"]).prepare().headers
        seen.append(headers.get("Cookie"))
        return Response(location=next(locations))

    monkeypatch.setattr(requests, "get", get)
    TrainsSession(cookies).get(
        URL, media=True, headers={"Cookie": "bad=header", "Authorization": "Bearer secret"}
    )
    assert seen == ["a=host; b=domain", "b=domain", None]


def test_log_redaction_covers_bearer_and_cookie_headers():
    from archive_storage import redact
    value = redact("Authorization: Bearer abc123\nCookie: session=private\ntoken=topsecret")
    assert "abc123" not in value and "private" not in value and "topsecret" not in value


def test_private_state_atomic_and_locked(tmp_path):
    from archive_storage import atomic_json, state_lock
    path = tmp_path / "state.json"
    atomic_json(path, {"saved": True})
    before = path.read_bytes()
    with pytest.raises(TypeError):
        atomic_json(path, {"broken": object()})
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]
    if os.name != "nt":
        assert path.stat().st_mode & 0o077 == 0
    with state_lock(tmp_path):
        with pytest.raises(RuntimeError):
            with state_lock(tmp_path):
                pytest.fail("admitted another writer")
    with state_lock(tmp_path):
        pass


def test_publication_uses_common_suffix_and_copies_across_directories(tmp_path):
    from archive_storage import publish_file
    source_dir = tmp_path / "browser-staging"
    destination_dir = tmp_path / "archive"
    source_dir.mkdir()
    destination_dir.mkdir()
    source = source_dir / "download.pdf"
    source.write_bytes(_make_valid_pdf_bytes())
    (destination_dir / "download.pdf").write_bytes(_make_valid_pdf_bytes())
    saved = Path(publish_file(source, destination_dir / "download.pdf"))
    assert saved.name == "download-1.pdf"
    assert app._verify_pdf(str(saved))
    assert not source.exists()
    assert sorted(item.name for item in destination_dir.iterdir()) == ["download-1.pdf", "download.pdf"]


def test_state_write_failure_is_actionable_in_activity(tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(app, "PROGRESS_FILE", str(tmp_path / "progress.json"))
    monkeypatch.setattr(app, "atomic_json", lambda *a, **kw: (_ for _ in ()).throw(OSError("access denied")))
    assert app.save_progress({"completed": []}, log_fn=messages.append) is False
    assert len(messages) == 1
    assert "progress.json" in messages[0]
    assert "permissions" in messages[0] and "preserved" in messages[0]


def test_archive_continuation_marks_cap_and_clears_at_end(monkeypatch):
    d = object.__new__(app.MagazineDownloader)
    logs = []
    d.log_fn = logs.append
    d._wait_for_archive_delay = lambda _: True
    d.get_page_issue_links = lambda url, *a, **kw: [url] if "page/4/" in url else []
    assert d.collect_all_issue_links(ROOT, max_pages=1, start_page=4) == [ROOT + "page/4/"]
    assert d.next_archive_page == 5 and "partial" in " ".join(logs).lower()
    assert d.collect_all_issue_links(ROOT, start_page=5) == []
    assert d.next_archive_page is None


def test_consecutive_browser_transfers_cannot_adopt_late_downloads(tmp_path):
    from pathlib import Path
    from types import SimpleNamespace
    from trains_app import MagazineDownloader
    calls = []
    browser = MagazineDownloader.__new__(MagazineDownloader)
    browser._owned_staging = str(tmp_path)
    browser._driver = SimpleNamespace(execute_cdp_cmd=lambda cmd, args: calls.append((cmd, args)))
    first, second = (Path(browser._begin_browser_transfer()) for _ in range(2))
    (first / "late.pdf").write_bytes(b"late")
    assert first != second and not list(second.glob("*.pdf"))
    assert [args["downloadPath"] for _, args in calls] == [str(first), str(second)]


def test_query_bearing_selection_is_distinct_and_private():
    from trains_app import _selection_url
    a = _selection_url("https://www.trains.com/item?id=private-one")
    b = _selection_url("https://www.trains.com/item?id=private-two")
    assert a != b and "private" not in a + b
