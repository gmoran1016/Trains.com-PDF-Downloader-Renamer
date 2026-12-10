import json
import threading
from pathlib import Path

import pytest
import pypdf

import trains_app as app


@pytest.fixture(autouse=True)
def private_state(tmp_path, monkeypatch):
    data = tmp_path / "state"
    data.mkdir()
    monkeypatch.setattr(app, "_BASE_DIR", str(data))


def pdf(path, **metadata):
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=600, height=800)
    writer.add_metadata({"/" + k: v for k, v in metadata.items()})
    writer.write(path)
    return path


JAN = "https://www.trains.com/mrr/magazine/january-2024/"


def test_resume_checks_publication_special_corrupt_and_stale(tmp_path):
    pdf(tmp_path / "2024/TRN-01-January-2024.pdf")
    pdf(tmp_path / "Special Issues/MRR-01-January-2024.pdf")
    wrong = pdf(tmp_path / "MRR-TRN-January-2024.pdf")
    broken = tmp_path / "MRR-01-January-2024.pdf"
    broken.write_bytes(b"broken")
    index = app._index_existing_downloads(str(tmp_path), "MRR")
    logs = []
    def repair():
        return app._repair_existing_issue(JAN, str(tmp_path), "MRR", False, index, logs.append)
    assert not repair()
    valid = pdf(tmp_path / "2024/MRR-01-January-2024-1.pdf")
    assert repair()
    assert broken.read_bytes() == b"broken"
    assert not pypdf.PdfReader(wrong).metadata.title
    index = app._index_existing_downloads(str(tmp_path), "MRR")
    valid.unlink()
    assert not repair()
    assert any("corrupt" in line.lower() for line in logs)


def test_destination_coverage_sparse_years_and_mixed_titles(tmp_path):
    src, dst = tmp_path / "incoming", tmp_path / "library"
    pdf(src / "MRR-January-2022.pdf")
    pdf(dst / "MRR-February-2022.pdf")
    pdf(dst / "MRR-January-2024.pdf")
    pdf(dst / "MRR-February-2024.pdf")
    pdf(dst / "Classic-Trains-spring-2023.pdf")
    result = app.organize_pdfs(str(src), str(dst), "MRR", stamp_metadata=False)
    assert result.missing_by_prefix_year["MRR"]["2022"] == app.ALL_MONTHS[2:]
    assert result.missing_by_prefix_year["MRR"]["2023"] == app.ALL_MONTHS
    assert result.missing_by_prefix_year["CTR"]["2023"] == ["June", "September", "December"]
    assert len(result.inventory) == 5


def test_preview_and_copy_protect_source_and_journal_actual_paths(tmp_path):
    src, dst = tmp_path / "in", tmp_path / "out"
    original = pdf(src / "MRR-January-2024.pdf", Title="Old title")
    before = original.read_bytes()
    preview = app.organize_pdfs(str(src), str(dst), mode="preview", preview_copy=True)
    assert not dst.exists() and original.read_bytes() == before
    assert preview.items[0]["metadata"]["/Title"] == "Old title"
    assert preview.items[0]["metadata"]["/Author"] == "Model Railroader"
    result = app.organize_pdfs(str(src), str(dst), mode="copy", stamp_metadata=False)
    assert result.copied == 1 and result.metadata_stamped == 0
    assert Path(preview.items[0]["destination"]).read_bytes() == before == original.read_bytes()
    records = [json.loads(line) for line in Path(result.journal_path).read_text().splitlines()]
    assert any(row["destination"] == preview.items[0]["destination"] for row in records)


def test_copy_of_special_edition_never_changes_source(tmp_path):
    src, dst = tmp_path / "incoming", tmp_path / "library"
    original = pdf(src / "Special Issues" / "MRR-Special-2024.pdf", Title="Publisher title")
    before = original.read_bytes()
    result = app.organize_pdfs(str(src), str(dst), "MRR", mode="copy")
    copied = dst / "Special Issues" / original.name
    assert copied.is_file()
    assert original.read_bytes() == before
    assert result.copied == 1
    assert pypdf.PdfReader(copied).metadata.title == "Publisher title"


def test_move_can_stamp_metadata_on_valid_file_already_at_target(tmp_path):
    root = tmp_path / "library"
    original = pdf(root / "2024" / "MRR-01-January-2024.pdf")
    result = app.organize_pdfs(str(root), str(root), "MRR", mode="move")
    metadata = pypdf.PdfReader(original).metadata
    assert result.already_correct == 1
    assert result.metadata_stamped == 1
    assert metadata.author == "Model Railroader"


def test_special_issue_does_not_fill_regular_issue_coverage(tmp_path):
    root = tmp_path / "library"
    pdf(root / "Special Issues" / "MRR-January-2024.pdf")
    result = app.organize_pdfs(str(root), str(root), "MRR", mode="scan",
                              start_year=2024, end_year=2024)
    assert result.missing_by_prefix_year["MRR"]["2024"] == app.ALL_MONTHS


def test_scan_cache_hash_ambiguity_range_and_force(tmp_path, monkeypatch):
    root = tmp_path / "library"
    first = pdf(root / "MRR-January-2024.pdf")
    second = root / "MRR-TRN-February-2024.pdf"
    second.write_bytes(first.read_bytes())
    def scan(**opts):
        return app.organize_pdfs(str(root), str(root), mode="scan", start_year=2022, end_year=2024, **opts)
    result = scan()
    assert result.ambiguous == 1 and result.duplicates == 1
    assert len(result.missing_by_prefix_year["MRR"]["2022"]) == 12
    assert first.exists() and second.exists()
    assert scan().cached == 2
    assert scan(force_recheck=True).cached == 0
    first.write_bytes(b"broken")
    result = scan()
    assert result.corrupt == 1 and result.cached == 1
    assert result.duplicates == 0


def test_pause_then_stop_never_changes_files(tmp_path):
    original = pdf(tmp_path / "MRR-January-2024.pdf")
    worker = app.OrganizeWorker(str(tmp_path), str(tmp_path), None)
    worker.pause()
    thread = threading.Thread(target=worker.run)
    thread.start()
    worker.stop()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert worker.outcome == app.OUTCOME_CANCELLED
    assert original.exists()



def test_preview_reserves_collisions_and_excludes_nested_archive(tmp_path):
    dst = tmp_path / "archive"
    for folder in ("a", "b"):
        pdf(tmp_path / folder / "MRR-January-2024.pdf", Title=folder)
    pdf(dst / "MRR-January-2023.pdf")
    preview = app.organize_pdfs(tmp_path, dst, mode="preview", stamp_metadata=False)
    assert len(preview.items) == 2 and preview.conflicts == 1
    paths = {row["destination"] for row in preview.items}
    assert len(paths) == 2
    assert all("/Author" not in row["metadata"] for row in preview.items)
    result = app.organize_pdfs(tmp_path, dst, stamp_metadata=False)
    assert paths == {row["destination"] for row in result.items}


def test_stop_during_inspection_does_not_start_a_move(tmp_path):
    original = pdf(tmp_path / "MRR-January-2024.pdf")
    stop = threading.Event()
    result = app.organize_pdfs(tmp_path, tmp_path, cancel_event=stop,
                               status_fn=lambda message: stop.set())
    assert not result.scan_complete and original.exists() and result.moved == 0


def test_nonexistent_library_cannot_report_complete(tmp_path):
    missing = tmp_path / "missing"
    result = app.organize_pdfs(missing, missing, mode="scan")
    assert not result.scan_complete and not missing.exists()


def test_preview_preserves_title_when_applying_metadata(tmp_path):
    original = pdf(tmp_path / "MRR-January-2024.pdf", Title="Publisher title")
    preview = app.organize_pdfs(tmp_path, tmp_path, mode="preview")
    result = app.organize_pdfs(tmp_path, tmp_path)
    assert result.items[0]["metadata"]["/Title"] == preview.items[0]["metadata"]["/Title"]
