import io
import json

import pytest

import worker_main as main
from worker_protocol import StartCommand, ProtocolError, decode_command, decode_event


def test_pause_resume_are_scoped():
    for action in ("pause", "resume"):
        control = decode_command(json.dumps(dict(v=1, job_id="a", command=action)))
        assert control.job_id == "a" and control.paused == (action == "pause")


def test_new_options_are_strict():
    base = dict(source_dir="in", destination_dir="out", hint_prefix=None)
    def validate(**changes):
        main._validate_job_options(StartCommand("a", "organize", {**base, **changes}))
    validate(mode="preview", preview_copy=True, stamp_metadata=False, start_year=1995)
    validate(mode="scan", catalog_prefix="MRR", cookies_path="cookies.json")
    validate(mode="scan", gap_change={"prefix":"MRR","year":"2000","month":"May","reason":"intentional"})
    for invalid in [dict(mode="erase"), dict(force_recheck=1), dict(start_year=True),
                    dict(start_year=2025, end_year=2020), dict(other=True),
                    dict(mode="scan", catalog_prefix="Other"),
                    dict(mode="scan", gap_change={"reason":"invalid"}),
                    dict(mode="repair"), dict(mode="restore", metadata_selection=[True], metadata_preview="a")]:
        with pytest.raises(main.ProtocolError):
            validate(**invalid)
    main._validate_job_options(StartCommand("a", "account", dict(action="check", cookies_path="session.json")))


def test_large_reports_are_sent_in_bounded_parts():
    stream = io.StringIO()
    summary = {"items": [{"title": "é" * 400}] * 4000, "counts": {"saved": 4000}}
    main._emit_record(stream, "a", dict(event="completed", outcome="success", summary=summary))
    lines = stream.getvalue().splitlines()
    assert max(len(line.encode()) for line in lines) < 1024 * 1024
    events = [decode_event(line) for line in lines]
    assert events[-1].event == "completed"
    assert json.loads("".join(e.payload["data"] for e in events[:-1])) == summary


def test_repair_refresh_reads_actual_destination(tmp_path, monkeypatch):
    import trains_app as app
    import pypdf
    from PyQt5.QtCore import QThread

    class OfflineRepair(QThread):
        def __init__(self):
            super().__init__()
            self.signals = app.WorkerSignals()
            self.result = {"items": []}
            self.outcome = app.OUTCOME_SUCCESS

        def run(self):
            writer = pypdf.PdfWriter()
            writer.add_blank_page(width=50, height=50)
            writer.write(str(tmp_path / "MRR-January-2024.pdf"))

    factory = main._job_worker
    monkeypatch.setattr(main, "_job_worker", lambda cmd, engine:
                        OfflineRepair() if cmd.job_kind == "download-missing" else factory(cmd, engine))
    folder = str(tmp_path)
    options = dict(prefix="MRR", archive_url="https://www.trains.com/mrr/magazine/",
                   missing_by_year={"2024": ["January"]}, destination_dir=folder,
                   cookies_path=None, headless=True,
                   refresh=dict(mode="scan", source_dir=folder, destination_dir=folder, hint_prefix=None))
    result = main.run_job(StartCommand("test", "download-missing", options), lambda event: None, main.JobControl())
    scan = result.summary["refreshed"]
    assert scan["scan_complete"]
    gaps = scan["missing_by_prefix_year"]["MRR"]["2024"]
    assert len(gaps) == 11 and "January" not in gaps


def test_nested_report_metadata_redacts_signed_urls():
    stream = io.StringIO()
    summary = {"refreshed": {"inventory": [{"metadata": {"/Subject": "https://example.org/pdf?signature=private"}}]}}
    main._emit_record(stream, "a", dict(event="completed", outcome="success", summary=summary))
    assert "private" not in stream.getvalue()
    assert "[redacted]" in stream.getvalue()
