# Worker Protocol v1

The Rust desktop app and Python worker communicate through UTF-8 JSON-lines. Each physical line is one complete JSON object. Protocol version 1 is strict: unknown versions, commands, job kinds, events, fields, duplicate object keys, malformed JSON, and invalid field types are errors. A protocol error is surfaced by the Rust app as a failed job; raw input is not echoed into diagnostics.

## Process lifecycle

Each worker process handles one job. Rust starts the process with the data directory in `TRAINS_DATA_DIR`; it does not pass credentials in process arguments. The first input record must be `start`. Rust may later send `cancel` for the same `job_id`. The worker emits zero or more status, log, progress, or error events, then exactly one `completed` event and exits. An error event describes a problem but does not replace the terminal event.

Worker stdout is reserved for protocol records. Diagnostics go to the existing application log or stderr. The cookie-file path may appear in job options; cookie values must never appear in a command, event, Activity entry, log, or diagnostic.

## Commands

### Start

```json
{"v":1,"job_id":"job-123","command":"start","job_kind":"magazines","options":{}}
```

`job_id` is a non-empty string. `options` is a JSON object whose job-specific keys are:

| `job_kind` | Options |
|---|---|
| `magazines` | `magazines` (string array), `base_dir` (string), `headless` (boolean), `test_mode` (boolean), `cookies_path` (string or null), `newest_first` (boolean), `include_specials` (boolean) |
| `track-plans` | `destination_dir` (string), `cookies_path` (string or null) |
| `organize` | `source_dir` (string), `destination_dir` (string), `hint_prefix` (string or null) |
| `download-missing` | `prefix` (string), `archive_url` (string), `missing_by_year` (object from year strings to month-name arrays), `destination_dir` (string), `cookies_path` (string or null), `headless` (boolean) |

### Extended desktop options

Both ends ship together. Account takes `action` (check, sign_in or refresh) and `cookies_path`. Magazine and plan jobs accept catalog_only and selected_urls. Magazine filters include start_year, end_year, recent_only, new_only and max_pages. Plans accept full_scan. Organize accepts mode (scan, preview, copy or move), preview_copy, stamp_metadata, force_recheck and optional year limits. Missing downloads accept include_specials, selected_urls, max_pages and a read-only organize request under refresh. The resulting coverage is returned under refreshed.

Pause and resume use the same envelope as cancel with command set to pause or resume. Operations cooperate at safe boundaries. Stop releases paused work for cancellation.

Version 2.2 adds these options under existing job kinds.

- A `track-plans` job with `library_scan: true` scans only local files. Its summary uses `mode: "plan-library"`. Items may include scale, dimensions, a JPEG thumbnail and the path of an identical plan.
- A Library `organize` request with `mode: "scan"` can include a supported `catalog_prefix`. The controller supplies the saved cookie path for the comparison. A `gap_change` contains a prefix, a four-digit year string, a full month name and a reason of `intentional`, `unavailable`, `retry` or `reset`. The controller validates the issue against the last complete scan. Coverage separates conflicting dates, damaged files, combined issues and excluded gaps. Complete Library scans return `health_history` and `changes`.
- Library metadata jobs use `organize` with `mode` set to `audit`, `repair` or `restore`. Write jobs require the matching `metadata_preview` timestamp and a nonempty `metadata_selection` array of zero-based row indexes. The worker reads paths and proposed values from its saved preview and verifies the file before publishing.
- The desktop scheduler launches a standard hidden `magazines` job with `recent_only` and `new_only` enabled. A failed hidden login sets `auth_required` in the summary.

### Cancel

```json
{"v":1,"job_id":"job-123","command":"cancel"}
```

The worker stops at its next safe boundary. Completed file operations are not rolled back. It reports completed work and any partial organizer summary, and the terminal outcome is `cancelled`.

## Events

Every event has `v: 1`, the matching `job_id`, and an `event` name.

| Event | Payload |
|---|---|
| `started` | No additional fields. |
| `log` | `level` (`debug`, `info`, `warning`, or `error`) and `message` (string). |
| `progress` | Optional overall `done` and `total` (both non-negative integers), `message` (the existing status and ETA text), and `per_magazine` (map from publication name to `{ "done": integer, "total": integer }`). Per-publication ETA is not synthesized. |
| `error` | `message` (sanitized string). A later `completed` event is still required. |
| `summary-part` | Ordered data strings containing fragments of one JSON summary. Concatenate and parse at completion. The controller limits reassembly to 128 MiB. |
| `completed` | `outcome` (`success`, `no-results`, `failed`, or `cancelled`) and optional job-specific `summary` object. |

Example progress event:

```json
{"v":1,"job_id":"job-123","event":"progress","done":3,"total":12,"message":"3 / 12 issues · calculating...","per_magazine":{"Model Railroader":{"done":3,"total":8}}}
```

For Organize, `summary` contains `moved`, `already_correct`, `unrecognized`, `corrupt`, `conflicts`, `metadata_stamped`, `report` (string array), `missing_by_prefix_year` (map from publication prefix to year to month-name arrays), and `scan_complete` (boolean). Partial values remain present when the outcome is `failed` or `cancelled`. An incomplete scan is `failed` even if it found partial results; `no-results` means a completed scan found no matching work. Rust must not offer Download Missing when `scan_complete` is false.

Download summaries include item status, counts and discovery completeness. Use these fields for actions. Legacy log text still supplies display severity. Organizer summaries include file decisions, inventory, coverage, timestamps and cache statistics. Large summaries use summary-part records followed by completed without an inline summary.
