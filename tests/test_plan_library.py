"""Offline track-plan scans using only disposable files and data."""

import base64
from io import BytesIO
import json
from pathlib import Path
import threading

from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
import pytest

import plan_library
import trains_app as app
from worker_main import run_job
from worker_protocol import StartCommand


def write_plan(path, *, title="", text="", metadata=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = PdfWriter()
    page = writer.add_blank_page(width=400, height=200)
    writer.add_metadata({"/Title": title, **(metadata or {})})
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})
    })
    stream = DecodedStreamObject()
    stream.set_data(f"10 10 80 60 re f BT /F1 11 Tf 20 160 Td ({text}) Tj ET".encode())
    page.replace_contents(stream)
    writer.write(path)


def scan(root, *, stop_after=None):
    job = app.TrackPlanWorker(str(root), None, library_scan=True)
    if stop_after is not None:
        job.signals.progress.connect(lambda done, total: job.stop() if done == stop_after else None)
    job.run()
    return job


def test_local_scan_is_read_only_with_real_previews_and_exact_duplicates(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "MagazineDownloader", lambda *a, **kw: pytest.fail("went online"))
    original = tmp_path / "plan.PDF"
    write_plan(original, title="Embedded", text="Scale: HO  Layout size: 4 x 8 feet")
    (tmp_path / "track_plans.json").write_text(json.dumps({
        "_last_complete_scan": "2026-12-01",
        "https://example.com/plan": {"path": str(original), "title": "Valley Junction"},
        "https://example.com/missing": {"path": str(tmp_path.parent / "missing.pdf")},
    }))
    copy = tmp_path / "another" / "copy.pdf"
    copy.parent.mkdir()
    copy.write_bytes(original.read_bytes())
    write_plan(tmp_path / "different.pdf", title="Valley Junction", text="N scale")
    (tmp_path / "unreadable.pdf").write_bytes(b"corrupt")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    job = scan(tmp_path)
    result = job.result
    assert job.outcome == app.OUTCOME_SUCCESS and result["scan_complete"]
    assert result["mode"] == "plan-library"
    assert result["scanned"] == 4 and result["duplicates"] == result["corrupt"] == 1
    items = {Path(i["path"]).name: i for i in result["items"]}
    source = items["plan.PDF"]
    assert source["title"] == "Valley Junction"
    assert source["scale"] == "HO" and source["dimensions"] == "4 × 8 feet"
    assert items["copy.pdf"]["duplicate_of"] == str(original)
    assert items["copy.pdf"]["dimensions"] == source["dimensions"]
    assert items["different.pdf"]["status"] == "indexed"
    assert items["different.pdf"]["scale"] == "N"
    assert items["unreadable.pdf"]["status"] == "unreadable"
    prefix, encoded = source["thumbnail"].split(",")
    assert prefix == "data:image/jpeg;base64"
    with Image.open(BytesIO(base64.b64decode(encoded))) as image:
        assert image.size == (208, 104)
        assert image.convert("L").getextrema()[0] < 20  # includes the drawn rectangle
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("title,scale,dimensions", [
    ("Pine mill in N-scale 4x8", "N", "4 × 8"),
    ("HOn3 Mountain 9'-6\" by 16'", "HOn3", "9'-6\" × 16'"),
    ("Harbor yard 1.5 m × 3 m, scale: On30", "On30", "1.5 m × 3 m"),
    ("B & O depot", "", ""),
])
def test_embedded_metadata_survives_bad_catalog_and_preview_budget(
    tmp_path, monkeypatch, title, scale, dimensions
):
    (tmp_path / "track_plans.json").write_text("invalid json")
    write_plan(tmp_path / "file.pdf", title=title, text="2 x 4 lumber")
    monkeypatch.setattr(plan_library, "PREVIEW_BUDGET", 8)
    item, = scan(tmp_path).result["items"]
    assert item["title"] == title
    assert item["scale"] == scale and item["dimensions"] == dimensions
    assert item["status"] == "indexed" and "thumbnail" not in item


def test_filename_fallback_and_cancellation_keep_partial_results(tmp_path):
    write_plan(tmp_path / "HO_Loop_6x9.pdf")
    write_plan(tmp_path / "second.pdf")
    job = scan(tmp_path, stop_after=1)
    assert job.outcome == app.OUTCOME_CANCELLED
    assert job.result["incomplete"] and not job.result["scan_complete"]
    item, = job.result["items"]
    assert item["title"] == "HO_Loop_6x9"
    assert item["scale"] == "HO" and item["dimensions"] == "6 × 9"


def test_missing_folder_is_not_created_or_reported_as_empty(tmp_path):
    missing = tmp_path / "absent"
    assert scan(tmp_path).outcome == app.OUTCOME_NO_RESULTS
    job = scan(missing)
    assert job.outcome == app.OUTCOME_FAILED
    assert job.result["incomplete"] and not missing.exists()


def test_worker_dispatches_offline_scan_and_reads_custom_pdf_fields(tmp_path):
    write_plan(tmp_path / "mill.pdf", title="Creek mill",
               metadata={"/Scale": "N", "/LayoutDimensions": "9 by 12 feet"})
    command = StartCommand("plans-1", "track-plans", {
        "destination_dir": str(tmp_path), "cookies_path": None, "library_scan": True,
    })
    events = []
    result = run_job(command, events.append, threading.Event())
    assert result.outcome == "success"
    item, = result.summary["items"]
    assert item["scale"] == "N" and item["dimensions"] == "9 by 12 feet"
    assert {"event": "progress", "done": 1, "total": 1} in events
