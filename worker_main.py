"""Headless, one-job entry point for the bundled Python engine."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, is_dataclass
import importlib
import json
import os
from pathlib import Path
import queue
import sys
import threading
from typing import Any, Callable, TextIO

from worker_protocol import (
    PauseCommand,
    ProtocolError,
    StartCommand,
    decode_command,
    encode_event,
)


@dataclass(frozen=True)
class WorkerResult:
    outcome: str
    summary: dict[str, Any] | None = None


_QT_APP = None
_OUTPUT_LOCK = threading.Lock()


def _ensure_qcore_application():
    global _QT_APP
    from PyQt5.QtCore import QCoreApplication

    instance = QCoreApplication.instance()
    if instance is None:
        _QT_APP = QCoreApplication([])
    else:
        _QT_APP = instance
    return _QT_APP


class JobControl(threading.Event):
    def __init__(self):
        super().__init__()
        self.paused = threading.Event()


EXTRAS = {
    "magazines": {"catalog_only", "selected_urls", "start_year", "end_year", "recent_only", "new_only", "max_pages"},
    "track-plans": {"catalog_only", "selected_urls", "full_scan", "library_scan"},
    "organize": {"mode", "stamp_metadata", "force_recheck", "start_year", "end_year", "preview_copy",
                 "metadata_preview", "metadata_selection", "catalog_prefix", "cookies_path", "gap_change"},
    "download-missing": {"include_specials", "selected_urls", "max_pages"},
    "account": set(),
}


def _job_worker(command: StartCommand, app):
    options = command.options
    extra = {key: options[key] for key in EXTRAS[command.job_kind] if key in options}
    if command.job_kind == "account":
        return app.AccountWorker(options["action"], options["cookies_path"])

    if command.job_kind == "magazines":
        magazines = options["magazines"]
        if not magazines or any(name not in app.MAGAZINES for name in magazines):
            raise ValueError("Select at least one supported magazine")
        return app.DownloadWorker(
            magazines,
            options["base_dir"],
            options["headless"],
            options["test_mode"],
            options["cookies_path"],
            options["newest_first"],
            include_specials=options["include_specials"],
            **extra,
        )

    if command.job_kind == "track-plans":
        return app.TrackPlanWorker(
            options["destination_dir"], options["cookies_path"], **extra
        )

    if command.job_kind == "organize":
        return app.OrganizeWorker(
            options["source_dir"],
            options["destination_dir"],
            options["hint_prefix"],
            **extra,
        )

    if command.job_kind == "download-missing":
        return app.MissingIssuesWorker(
            prefix=options["prefix"],
            archive_url=options["archive_url"],
            missing_by_year=options["missing_by_year"],
            dest_dir=options["destination_dir"],
            cookies_path=options["cookies_path"],
            headless=options["headless"],
            **extra,
        )

    raise ProtocolError("unsupported job kind")


def _require_options(
    options: dict[str, Any], *, required: set[str], optional: set[str] | None = None
) -> None:
    optional = optional or set()
    if set(options) - required - optional or required - set(options):
        raise ProtocolError("job options do not match the job schema")


def _validate_job_options(command: StartCommand) -> None:
    options = command.options
    schemas = {
        "account": {
            "required": {"action", "cookies_path"},
            "strings": {"action", "cookies_path"},
            "booleans": set(),
        },
        "magazines": {
            "required": {
                "magazines",
                "base_dir",
                "headless",
                "test_mode",
                "cookies_path",
                "newest_first",
                "include_specials",
            },
            "strings": {"base_dir"},
            "booleans": {"headless", "test_mode", "newest_first", "include_specials"},
        },
        "track-plans": {
            "required": {"destination_dir", "cookies_path"},
            "strings": {"destination_dir"},
            "booleans": set(),
        },
        "organize": {
            "required": {"source_dir", "destination_dir", "hint_prefix"},
            "strings": {"source_dir", "destination_dir"},
            "booleans": set(),
        },
        "download-missing": {
            "required": {
                "prefix",
                "archive_url",
                "missing_by_year",
                "destination_dir",
                "cookies_path",
                "headless",
            },
            "strings": {"prefix", "archive_url", "destination_dir"},
            "booleans": {"headless"},
        },
    }
    schema = schemas.get(command.job_kind)
    if schema is None:
        raise ProtocolError("unsupported job kind")
    optional = EXTRAS[command.job_kind]
    if command.job_kind == "download-missing":
        optional = optional | {"refresh"}
        if "refresh" in options:
            refresh = options["refresh"]
            if not isinstance(refresh, dict) or refresh.get("mode") != "scan":
                raise ProtocolError("Coverage refresh must be read-only")
            _validate_job_options(StartCommand(command.job_id, "organize", refresh))
    _require_options(options, required=schema["required"], optional=optional)
    for key in EXTRAS[command.job_kind] & options.keys():
        value = options[key]
        if key in ("start_year", "end_year"):
            valid = value is None or (type(value) is int and 1800 <= value <= 2200)
        elif key == "max_pages":
            valid = type(value) is int and 1 <= value <= 5000
        elif key == "mode":
            valid = value in ("move", "copy", "scan", "preview", "audit", "repair", "restore")
        elif key == "metadata_preview":
            valid = isinstance(value, str) and bool(value)
        elif key == "metadata_selection":
            valid = isinstance(value, list) and bool(value) and all(type(i) is int and i >= 0 for i in value)
        elif key == "cookies_path":
            valid = value is None or isinstance(value, str)
        elif key == "catalog_prefix":
            valid = value in ("MRR", "TRN", "CTR", "GRW", "CTT")
        elif key == "gap_change":
            import calendar
            valid = (isinstance(value, dict) and set(value) == {"prefix", "year", "month", "reason"}
                     and value["prefix"] in ("MRR", "TRN", "CTR", "GRW", "CTT")
                     and isinstance(value["year"], str) and len(value["year"]) == 4
                     and value["year"].isdecimal() and 1800 <= int(value["year"]) <= 2200
                     and value["month"] in list(calendar.month_name)[1:]
                     and value["reason"] in ("intentional", "unavailable", "retry", "reset"))
        elif key == "selected_urls":
            valid = value is None or (isinstance(value, list) and all(
                isinstance(url, str) and url.startswith("https://") for url in value
            ))
        else:
            valid = type(value) is bool
        if not valid:
            raise ProtocolError(f"Invalid {key}")
    if (options.get("start_year") or 1800) > (options.get("end_year") or 2200):
        raise ProtocolError("Start year must precede or equal end year")
    if command.job_kind == "account" and options["action"] not in ("check", "sign_in", "refresh"):
        raise ProtocolError("Unsupported account action")
    for key in schema["strings"]:
        if not isinstance(options[key], str) or not options[key]:
            raise ProtocolError(f"{key} must be a non-empty string")
    for key in schema["booleans"]:
        if type(options[key]) is not bool:
            raise ProtocolError(f"{key} must be a boolean")
    if "cookies_path" in options and options["cookies_path"] is not None:
        if not isinstance(options["cookies_path"], str):
            raise ProtocolError("cookies_path must be a string or null")
    if command.job_kind == "magazines":
        magazines = options["magazines"]
        if not isinstance(magazines, list) or any(
            not isinstance(name, str) or not name for name in magazines
        ):
            raise ProtocolError("magazines must be a list of publication names")
    if command.job_kind == "organize":
        mode = options.get("mode")
        if mode in ("audit", "repair", "restore") and options["source_dir"] != options["destination_dir"]:
            raise ProtocolError("Metadata jobs must target one library")
        for field in ("metadata_preview", "metadata_selection"):
            if (field in options) != (mode in ("repair", "restore")):
                raise ProtocolError("Select files from a metadata preview before applying")
        if mode != "scan" and {"catalog_prefix", "gap_change", "cookies_path"} & options.keys():
            raise ProtocolError("Catalog comparisons and gap choices require a library scan")
        hint_prefix = options["hint_prefix"]
        if hint_prefix is not None and not isinstance(hint_prefix, str):
            raise ProtocolError("hint_prefix must be a string or null")
    if command.job_kind == "download-missing":
        prefix, missing = options["prefix"], options["missing_by_year"]
        if not isinstance(prefix, str) or not prefix:
            raise ProtocolError("prefix must be a non-empty string")
        if not isinstance(missing, dict) or any(
            not isinstance(year, str)
            or not isinstance(months, list)
            or any(not isinstance(month, str) for month in months)
            for year, months in missing.items()
        ):
            raise ProtocolError("missing_by_year must map year strings to month arrays")


def _signal_connect(signal, callback, connection_type) -> None:
    try:
        signal.connect(callback, connection_type)
    except TypeError:
        # Small fake signals in integration tests have no Qt connection mode.
        signal.connect(callback)


def _worker_summary(worker) -> dict[str, Any] | None:
    summary = getattr(worker, "result", None)
    if summary is None:
        return None
    if is_dataclass(summary):
        summary = asdict(summary)
    if isinstance(summary, dict):
        return summary
    return None


def _engine_log_level(message: str) -> str:
    """Map legacy worker log text to the severity shown by the Rust UI."""

    normalized = message.strip().casefold()
    # Organizer headlines carry the outcome; path and exception details do not
    # change its severity because of words in a filename.
    headline = normalized.partition("\n")[0]
    if headline.startswith("[error]"):
        return "error"
    if headline.startswith(("[conflict]", "[corrupt]", "[unrecognized]", "[warning]")):
        return "warning"
    if headline.startswith(("[moved]", "[unchanged]", "[stage]", "[coverage]", "[summary]")):
        needs_attention = any(
            line.startswith(("metadata warning:", "scan: partial"))
            for line in normalized.splitlines()[1:]
        )
        return "warning" if needs_attention else "info"
    error_markers = (
        "failed:",
        "failure:",
        "failures:",
        "error:",
        "[error]",
        "archive discovery was incomplete",
        "archive scan incomplete",
        "finished with failures",
    )
    if any(marker in normalized for marker in error_markers):
        return "error"
    return "warning" if normalized.startswith("warning:") else "info"


def run_job(
    command: StartCommand,
    emit: Callable[[dict[str, object]], None],
    cancel_event: threading.Event,
) -> WorkerResult:
    """Dispatch one validated request to the existing Python worker classes."""

    _validate_job_options(command)
    _ensure_qcore_application()
    app = importlib.import_module("trains_app")
    if cancel_event.is_set():
        return WorkerResult(outcome=app.OUTCOME_CANCELLED)
    worker = _job_worker(command, app)
    from PyQt5.QtCore import Qt

    per_magazine: dict[str, dict[str, int]] = {}

    def emit_progress(**payload) -> None:
        emit({"event": "progress", **payload})

    _signal_connect(
        worker.signals.log,
        lambda message: emit({
            "event": "log",
            "level": _engine_log_level(str(message)),
            "message": str(message),
        }),
        Qt.DirectConnection,
    )
    _signal_connect(
        worker.signals.progress,
        lambda done, total: emit_progress(done=done, total=total),
        Qt.DirectConnection,
    )
    magazine_signal = getattr(worker.signals, "magazine_progress", None)
    if magazine_signal is not None:
        def magazine_progress(name, done, total):
            per_magazine[str(name)] = {"done": int(done), "total": int(total)}
            emit_progress(per_magazine=dict(per_magazine))

        _signal_connect(magazine_signal, magazine_progress, Qt.DirectConnection)
    status_signal = getattr(worker.signals, "status_msg", None)
    if status_signal is not None:
        _signal_connect(
            status_signal,
            lambda message: emit_progress(message=str(message)),
            Qt.DirectConnection,
        )
    error_signal = getattr(worker.signals, "error", None)
    if error_signal is not None:
        _signal_connect(
            error_signal,
            lambda message: emit(
                {"event": "error", "message": str(message)[:2000]}
            ),
            Qt.DirectConnection,
        )

    worker.start()
    stop_sent = False
    paused = False
    while True:
        if isinstance(cancel_event, JobControl) and not cancel_event.is_set():
            requested = cancel_event.paused.is_set()
            if requested != paused:
                if command.job_kind == "account":
                    cancel_event.paused.clear()
                    continue
                (worker.pause if requested else worker.resume)()
                paused = requested
                emit_progress(message="Pause requested. Active operations may finish before pausing." if paused else "Resuming…")
        if cancel_event.is_set() and not stop_sent:
            stop = getattr(worker, "stop", None)
            if callable(stop):
                stop()
            stop_sent = True
        finished = worker.wait(50)
        if cancel_event.is_set() and not stop_sent:
            stop = getattr(worker, "stop", None)
            if callable(stop):
                stop()
            stop_sent = True
        if finished:
            break

    outcome = getattr(worker, "outcome", None)
    if outcome is None:
        outcome = app.OUTCOME_SUCCESS if getattr(worker, "result", None) is not None else app.OUTCOME_FAILED
    summary = _worker_summary(worker)
    if command.job_kind == "organize" and summary is not None:
        for key in ("start_year", "end_year"):
            if key in command.options:
                summary[key] = command.options[key]
    if command.job_kind == "download-missing" and "refresh" in command.options and not cancel_event.is_set():
        emit_progress(message="Rechecking the archive after downloads…")
        summary = summary or {}
        try:
            refreshed = run_job(StartCommand(command.job_id, "organize", command.options["refresh"]), emit, cancel_event)
            summary["refreshed"] = refreshed.summary
            if refreshed.outcome in (app.OUTCOME_FAILED, app.OUTCOME_CANCELLED):
                outcome = refreshed.outcome
                if refreshed.summary:
                    refreshed.summary["scan_complete"] = False
        except Exception as error:
            emit({"event": "error", "message": f"Coverage refresh failed: {error}"})
            outcome = app.OUTCOME_FAILED
    return WorkerResult(outcome=outcome, summary=summary)


def _emit_record(stdout: TextIO, job_id: str, record: dict[str, object]) -> None:
    if not isinstance(record, dict) or not isinstance(record.get("event"), str):
        raise ProtocolError("worker event is not a protocol record")
    event = record["event"]
    payload = {key: value for key, value in record.items() if key != "event"}
    if "message" in payload:
        from archive_storage import redact
        payload["message"] = redact(payload["message"])
    if event == "completed" and "summary" in payload:
        # Keep each wire record bounded even for a multi-decade collection.
        from archive_storage import redact
        def sanitize(value):
            if isinstance(value, dict):
                return {key: sanitize(item) for key, item in value.items()}
            if isinstance(value, list):
                return [sanitize(item) for item in value]
            if isinstance(value, str) and ("://" in value or "Bearer " in value):
                return redact(value)
            return value

        payload["summary"] = sanitize(payload["summary"])
        data = json.dumps(payload["summary"], ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        if len(data) > 400_000:
            del payload["summary"]
            for offset in range(0, len(data), 300_000):
                _emit_record(stdout, job_id, {"event": "summary-part", "data": data[offset:offset + 300_000]})
    line = encode_event(job_id, event, payload)
    with _OUTPUT_LOCK:
        stdout.write(line + "\n")
        stdout.flush()


def run_worker_stdio(stdin: TextIO, stdout: TextIO, data_dir: Path) -> int:
    """Run one JSON-lines job and process matching control messages."""

    data_path = Path(data_dir).expanduser().resolve()
    data_path.mkdir(parents=True, exist_ok=True)
    previous_data_dir = os.environ.get("TRAINS_DATA_DIR")
    os.environ["TRAINS_DATA_DIR"] = str(data_path)
    try:
        first_line = stdin.readline()
        if not first_line:
            sys.stderr.write("worker input ended before a start command\n")
            return 2
        try:
            command = decode_command(first_line)
            if not isinstance(command, StartCommand):
                raise ProtocolError("worker must begin with a start command")
        except ProtocolError as error:
            sys.stderr.write(f"worker start command rejected: {error}\n")
            return 2

        cancel_event = JobControl()
        control_errors: queue.Queue[str] = queue.Queue()

        def read_control_commands() -> None:
            while True:
                line = stdin.readline()
                if not line:
                    return
                try:
                    control = decode_command(line)
                except ProtocolError as error:
                    control_errors.put(str(error))
                    cancel_event.set()
                    return
                if isinstance(control, StartCommand):
                    control_errors.put("only one start command is allowed")
                    cancel_event.set()
                    return
                if control.job_id != command.job_id:
                    control_errors.put("control job_id does not match the active job")
                    cancel_event.set()
                    return
                if isinstance(control, PauseCommand):
                    (cancel_event.paused.set if control.paused else cancel_event.paused.clear)()
                    continue
                cancel_event.set()

        reader = threading.Thread(
            target=read_control_commands,
            name="worker-command-reader",
            daemon=True,
        )
        reader.start()
        _emit_record(stdout, command.job_id, {"event": "started"})

        try:
            from archive_storage import state_lock
            with state_lock(data_path):
                result = run_job(
                    command,
                    lambda record: _emit_record(stdout, command.job_id, record),
                    cancel_event,
                )
            if not isinstance(result, WorkerResult):
                raise TypeError("worker returned an invalid result")
        except Exception as error:
            _emit_record(
                stdout,
                command.job_id,
                {"event": "error", "message": str(error)[:2000]},
            )
            result = WorkerResult(outcome="failed")

        try:
            control_error = control_errors.get_nowait()
        except queue.Empty:
            control_error = None
        if control_error is not None:
            _emit_record(
                stdout,
                command.job_id,
                {"event": "error", "message": control_error},
            )
            result = WorkerResult(outcome="failed", summary=result.summary)

        completed: dict[str, object] = {
            "event": "completed",
            "outcome": result.outcome,
        }
        if result.summary is not None:
            completed["summary"] = result.summary
        _emit_record(stdout, command.job_id, completed)
        return 1 if control_error is not None else 0
    finally:
        if previous_data_dir is None:
            os.environ.pop("TRAINS_DATA_DIR", None)
        else:
            os.environ["TRAINS_DATA_DIR"] = previous_data_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Trains.com Python worker")
    parser.add_argument("--stdio", action="store_true")
    args = parser.parse_args(argv)
    if not args.stdio:
        parser.error("--stdio is required")
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="strict")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="strict")
    data_dir = os.environ.get("TRAINS_DATA_DIR")
    if not data_dir:
        if getattr(sys, "frozen", False):
            data_dir = os.path.dirname(os.path.abspath(sys.executable))
        else:
            data_dir = str(Path(__file__).resolve().parent)
    return run_worker_stdio(sys.stdin, sys.stdout, Path(data_dir))


if __name__ == "__main__":
    raise SystemExit(main())
