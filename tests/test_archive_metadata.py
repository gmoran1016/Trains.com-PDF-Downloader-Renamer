"""Reversible magazine metadata operations on disposable PDFs only."""
from contextlib import closing
import os
import sqlite3
import threading

import pytest

import archive_metadata as metadata
import trains_app as app


@pytest.fixture
def library(monkeypatch, tmp_path):
    monkeypatch.setattr(app, "_BASE_DIR", str(tmp_path / "profile"))
    root = tmp_path / "library"
    root.mkdir()
    return root


def _pdf(path, info=None, xmp=None, encrypted=False):
    writer = app.pypdf.PdfWriter()
    writer.add_blank_page(width=300, height=450)
    if info is not None:
        writer.add_metadata(info)
    if xmp is not None:
        writer.xmp_metadata = xmp
    if encrypted:
        writer.encrypt("private")
    writer.write(path)
    return path.read_bytes()


def _run(root, mode="audit", preview=None, selection=None, **kwargs):
    options = {"metadata_selection": selection,
               "metadata_preview": preview.scanned_at if preview else None}
    return metadata.run(app, root, mode, options, **kwargs)


def test_audit_preview_selected_repair_reaudit_and_exact_restore(library):
    first = library / "MRR-01-January-2024.pdf"
    second = library / "TRN-02-February-2024.pdf"
    before = _pdf(first)
    untouched = _pdf(second)
    progress = []
    audit = _run(library, progress_fn=lambda i, n: progress.append((i, n)))
    assert progress == [(0, 2), (1, 2), (2, 2)]
    assert audit.scan_complete and audit.scanned == 2 and audit.moved == 0
    assert audit.counts["missing_title"] == audit.counts["missing_date"] == 2
    assert audit.counts["missing_author"] == audit.counts["ready"] == 2
    assert first.read_bytes() == before and second.read_bytes() == untouched
    row = audit.items[0]
    assert not row["info"]["/Title"] and not row["xmp"]
    assert row["target_info"]["/Title"] == "Model Railroader - January, 2024"
    assert row["target_xmp"]["/Author"] == "Model Railroader"
    assert row["target_info"]["/CreationDate"] == "D:20240101000000"
    repaired = _run(library, "repair", audit, [0])
    assert repaired.metadata_stamped == 1, repaired.items
    assert first.read_bytes().startswith(before)
    assert sorted(library.iterdir()) == [first, second]
    assert second.read_bytes() == untouched
    assert repaired.items[0]["restorable"]
    check = _run(library)
    assert check.counts["restorable"] == check.counts["healthy"] == 1
    assert check.items[0]["target_info"] == row["info"]
    restored = _run(library, "restore", check, [0])
    assert restored.counts.get("restored") == 1, restored.items
    assert first.read_bytes() == before
    assert not _run(library).counts["restorable"]


def test_sync_preserves_custom_tags_languages_multiple_authors_and_timezone(library):
    packet = app.XmpInformation.create()
    packet.dc_title = {"x-default": "Old", "de": "Eisenbahn"}
    packet.dc_creator = ["A", "B"]
    packet.dc_publisher = ["Publisher"]
    path = library / "MRR-01-January-2024.pdf"
    info = {"/Title": "Updated", "/Custom": "private notes",
            "/CreationDate": "D:20020101120000-05'00'", "/Keywords": "Trains, Rails"}
    before = _pdf(path, info, packet)
    audit = _run(library)
    assert audit.counts["inconsistent"] == 1
    row = audit.items[0]
    assert row["target_info"]["/Author"] == "A, B"
    assert row["target_xmp"]["/CreationDate"] == "2002-01-01T17:00:00+00:00"
    repaired = _run(library, "repair", audit, [0])
    assert repaired.scan_complete, repaired.items
    reader = app.pypdf.PdfReader(path)
    assert reader.metadata["/Custom"] == "private notes"
    assert reader.xmp_metadata.dc_title == {"x-default": "Updated", "de": "Eisenbahn"}
    assert reader.xmp_metadata.dc_creator == ["A", "B"]
    assert reader.xmp_metadata.dc_publisher == ["Publisher"]
    with closing(sqlite3.connect(repaired.journal_path)) as db:
        info_bytes, xml_bytes = db.execute("SELECT info, xmp FROM backups").fetchone()
        assert b"Updated" in info_bytes
        assert xml_bytes == packet.stream.get_data()
    restored = _run(library, "restore", repaired, [0])
    assert restored.scan_complete and path.read_bytes() == before


def test_no_guessing_for_unidentified_and_unreadable_files(library):
    _pdf(library / "unidentified.pdf")
    _pdf(library / "encrypted.pdf", encrypted=True)
    (library / "broken.pdf").write_bytes(b"not a pdf")
    _pdf(library / "MRR-03-March-2020.pdf", xmp=b"<broken")
    audit = _run(library)
    assert audit.counts["blocked"] == audit.counts["review"] == 1
    assert audit.corrupt == 2 and not any(row.get("repairable") for row in audit.items)
    with pytest.raises(ValueError, match="Invalid metadata selection"):
        _run(library, "repair", audit, [0])


@pytest.mark.parametrize("selection", [[], None, [True], [0, 0], [-1], [2], ["elsewhere.pdf"]])
def test_selection_requires_matching_audit(library, selection):
    path = library / "MRR-01-January-2024.pdf"
    before = _pdf(path)
    audit = _run(library)
    with pytest.raises(ValueError):
        _run(library, "repair", audit, selection)
    assert path.read_bytes() == before


def test_reject_stale_preview_wrong_library_and_external_edits(library, tmp_path):
    path = library / "MRR-01-January-2024.pdf"
    before = _pdf(path)
    old = _run(library)
    current = _run(library)
    with pytest.raises(ValueError, match="expired"):
        _run(library, "repair", old, [0])
    with pytest.raises(ValueError, match="expired"):
        _run(tmp_path, "repair", current, [0])
    stat = path.stat()
    edited = before.replace(b"300", b"301", 1)
    assert edited != before
    path.write_bytes(edited)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert _run(library, "repair", current, [0]).counts["failed"] == 1
    assert path.read_bytes() == edited
    repair = _run(library, "repair", _run(library), [0])
    after = path.read_bytes() + b"\n% external edit"
    path.write_bytes(after)
    result = _run(library, "restore", repair, [0])
    assert not result.scan_complete and result.counts["failed"] == 1
    assert path.read_bytes() == after and not _run(library).counts["restorable"]


def test_failed_backup_cannot_publish_an_update(library, monkeypatch):
    path = library / "MRR-01-January-2024.pdf"
    before = _pdf(path)

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(metadata, "_save_backup", fail)
    result = _run(library, "repair", _run(library), [0])
    assert result.counts["failed"] == 1 and "disk full" in result.items[0]["detail"]
    assert path.read_bytes() == before and list(library.iterdir()) == [path]


def test_cancelled_check_does_not_enable_repairs(library):
    path = library / "MRR-01-January-2024.pdf"
    before = _pdf(path)
    _pdf(library / "TRN-02-February-2020.pdf")
    cancelled = threading.Event()
    audit = _run(library, cancel_event=cancelled,
                 progress_fn=lambda i, n: cancelled.set() if i == 1 else None)
    assert not audit.scan_complete and audit.scanned == 1
    with pytest.raises(ValueError, match="expired"):
        _run(library, "repair", audit, [0])
    assert path.read_bytes() == before


def test_skip_links_out_of_library(library, tmp_path):
    external = tmp_path / "external"
    external.mkdir()
    outside = external / "outside.pdf"
    before = _pdf(outside)
    with pytest.raises(ValueError, match="inside the selected library"):
        metadata._check_path(library, outside)
    try:
        (library / "MRR-01-January-2024.pdf").symlink_to(outside)
    except OSError:
        if os.name != "nt":
            raise
        # A directory junction does not require Windows symbolic link privileges.
        import _winapi
        _winapi.CreateJunction(str(external), str(library / "linked"))
        assert not _run(library).items
        assert outside.read_bytes() == before
        return
    audit = _run(library)
    assert audit.corrupt == 1 and not audit.items[0].get("repairable")
    assert outside.read_bytes() == before


def test_reject_changed_original_revision_and_changed_source_during_repair(library, monkeypatch):
    path = library / "MRR-01-January-2024.pdf"
    edited = _pdf(path) + b"\n% external edit"
    backup = metadata._save_backup

    def edit_while_repairing(*args):
        backup(*args)
        path.write_bytes(edited)

    with monkeypatch.context() as patch:
        patch.setattr(metadata, "_save_backup", edit_while_repairing)
        failed = _run(library, "repair", _run(library), [0])
    assert failed.counts["failed"] == 1 and path.read_bytes() == edited
    repaired = _run(library, "repair", _run(library), [0])
    after = path.read_bytes()
    with closing(sqlite3.connect(repaired.journal_path)) as db:
        with db:
            db.execute("UPDATE backups SET original_hash='bad checksum'")
    restore = _run(library, "restore", repaired, [0])
    assert restore.counts["failed"] == 1 and path.read_bytes() == after


def test_consistent_pdf_without_backup_does_not_need_full_hash(library, monkeypatch):
    path = library / "MRR-01-January-2024.pdf"
    tags = app._issue_metadata("MRR", "January", "2024")
    _pdf(path, tags, app._sync_xmp(None, tags))
    monkeypatch.setattr(metadata, "pdf_sha256", lambda path: pytest.fail("Unneeded network read"))
    audit = _run(library)
    assert audit.counts == {"healthy": 1, "restorable": 0}
