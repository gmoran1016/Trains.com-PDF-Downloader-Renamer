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


def test_copy_reuses_stamped_destination_only_while_unchanged(tmp_path):
    source, library = tmp_path / "incoming", tmp_path / "library"
    pdf(source / "MRR-January-2024.pdf")
    first = app.organize_pdfs(source, library, mode="copy")
    dest = Path(first.items[0]["destination"])
    assert first.metadata_stamped == 1
    for mode in ("preview", "copy"):
        again = app.organize_pdfs(source, library, mode=mode, preview_copy=True)
        assert again.items[0]["status"] == "already_present"
    pdf(dest, Title="My replacement")
    changed = app.organize_pdfs(source, library, mode="copy")
    assert changed.copied == changed.conflicts == 1
    assert app.organize_pdfs(source, library, mode="copy").copied == 0
    assert len(list(library.rglob("*.pdf"))) == 2
    assert pypdf.PdfReader(dest).metadata.title == "My replacement"


def test_health_persists_across_roots_and_skips_partial_scans(tmp_path):
    a, b = tmp_path / "one", tmp_path / "two"
    def scan(root, **kw):
        return app.organize_pdfs(root, root, mode="scan", **kw)
    jan = pdf(a / "MRR-January-2024.pdf", Title="Jan")
    feb = pdf(a / "MRR-February-2024.pdf", Title="Feb")
    mar = pdf(a / "MRR-March-2024.pdf", Title="Mar")
    pdf(b / "TRN-May-2020.pdf")
    scan(a)
    scan(b)
    assert scan(a).cached == 3
    jan.unlink()
    feb.write_bytes(b"broken")
    pdf(mar, Title="New version")
    pdf(a / "MRR-April-2024.pdf", Title="Apr")
    stop = threading.Event()
    stop.set()
    assert not scan(a, cancel_event=stop).scan_complete
    result = scan(a)
    assert sorted(row["status"] for row in result.changes) == ["added", "changed", "deleted", "newly corrupt"]
    assert len(result.health_history) == 3
    assert scan(a).changes == []


def test_identical_content_across_dates_requires_review(tmp_path):
    jan = pdf(tmp_path / "MRR-January-2024.pdf")
    (tmp_path / "MRR-February-2024.pdf").write_bytes(jan.read_bytes())
    result = app.organize_pdfs(tmp_path, tmp_path, mode="scan")
    assert result.coverage[0]["review"] == ["January", "February"]
    assert result.coverage[0]["present"] == []
    assert result.coverage[0]["missing"] == app.ALL_MONTHS[2:]
    assert all(row["status"] == "date conflict" for row in result.inventory)


def test_catalog_combined_editions_survive_a_partial_refresh(tmp_path, monkeypatch):
    class Catalog:
        partial = False

        def __init__(self, *args, **kwargs):
            assert kwargs["headless"]

        def collect_all_issue_links(self, url, **kw):
            if self.partial:
                raise app.ArchiveScanError("unreachable")
            return [url + name + "-2024/" for name in ["january-february", "march-april", "june"]]

        def close(self):
            pass

    monkeypatch.setattr(app, "MagazineDownloader", Catalog)
    root = tmp_path / "CTT"
    pdf(root / "CTT-January-2024.pdf")
    def scan(**kw):
        return app.organize_pdfs(root, root, mode="scan", **kw)
    result = scan(catalog_prefix="CTT")
    assert result.scan_complete
    row = result.coverage[0]
    assert row["schedule"] == "catalog" and row["present"] == ["February"]
    assert row["combined"]["February"] == ["January","February"]
    assert row["missing"] == ["April", "June"]
    Catalog.partial = True
    assert not scan(catalog_prefix="CTT").scan_complete
    restored = scan()
    assert restored.coverage == result.coverage
    assert restored.catalog_dates == result.catalog_dates
    assert len(restored.health_history) == 2
    # Explicitly cataloged publications remain visible for an empty library.
    (root / "CTT-January-2024.pdf").unlink()
    assert scan().coverage[0]["missing"] == ["February", "April", "June"]
    other = tmp_path / "second"
    pdf(other/"CTT-January-2024.pdf")
    assert app.organize_pdfs(other, other, mode="scan").coverage[0]["schedule"] == "unknown"


def test_local_paired_issues_count_once(tmp_path):
    pdf(tmp_path / "CTT-February-2022.pdf")
    coverage = app.organize_pdfs(tmp_path, tmp_path, mode="scan").coverage[0]
    assert coverage["combined"]["January"] == ["January", "February"]
    assert len(coverage["present"]) == 1 and len(coverage["missing"]) == 5


def test_manual_exclusions_are_per_library_and_unavailable_is_reversible(tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    for folder in (a, b):
        pdf(folder / "MRR-March-2024.pdf")
    monkeypatch.setattr(app, "load_progress", lambda: dict(
        unavailable_scoped=[app.progress_key(JAN, str(a/"MRR"), False)]))
    def scan(path=a, reason=None, month="February"):
        change = dict(prefix="MRR", year="2024", month=month, reason=reason) if reason else None
        return app.organize_pdfs(path, path, mode="scan", gap_change=change).coverage[0]
    assert scan(reason="intentional")["missing"] == app.ALL_MONTHS[3:]
    assert scan()["intentional"] == ["February"]
    assert scan()["unavailable"] == ["January"]
    assert scan(b)["missing"][:2] == ["January", "February"]
    assert scan(reason="retry", month="January")["missing"][0] == "January"
    assert scan(reason="unavailable")["unavailable"] == ["February"]
    assert scan(reason="retry")["missing"][:2] == ["January", "February"]


def test_damaged_and_regular_copies_are_counted_once(tmp_path):
    (tmp_path/"TRN-January-2024.pdf").write_bytes(b"broken")
    first = app.organize_pdfs(tmp_path, tmp_path, mode="scan")
    assert first.coverage[0]["damaged"] == ["January"]
    assert "January" in first.coverage[0]["missing"]
    pdf(tmp_path/"TRN-January-2024-1.pdf")
    fixed = app.organize_pdfs(tmp_path, tmp_path, mode="scan")
    assert fixed.coverage[0]["damaged"] == []
    assert fixed.coverage[0]["present"] == ["January"]
