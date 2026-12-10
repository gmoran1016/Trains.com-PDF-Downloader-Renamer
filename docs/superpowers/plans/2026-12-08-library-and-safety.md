# Archive safety and library implementation plan

Preserve the three existing workflows and add a library view. Keep the versioned Python worker, Rust controller, Tauri shell, and React desktop. Changes run locally against user-selected folders. A scan may maintain a private index but must never modify collection files. A preview describes proposed operations. Only an explicit apply job changes files.

- [x] Exercise interrupted and concurrent transfers, cross-origin redirects, scope and expiry, and cancellation. Implement private staging, exclusive publication, browser isolation, scoped HTTP and durable state.
- [x] Test broken, deleted, mixed-publication, duplicate and special cases. Verify on-disk matches before resuming and map track sources to actual files.
- [x] Test coverage with separate inboxes, sparse years, unknown schedules and explicit ranges. Add indexed inventory, preview, copy, optional metadata, hashes and journal.
- [x] Add catalog selection, recent and failed-only runs, checkpoints, bounded parallelism, pause, account actions, and structured summaries. Exercise the worker protocol with synthetic inputs.
- [x] Extend Rust settings, history, scan validity, selection and native file actions. Verify controller and shell behavior.
- [x] Add library, selection, preview, reports, account and activity controls with rendered keyboard, compact and wide tests. Keep settings migration compatible.
- [x] Separate legacy UI from the packaged engine, update packaging and documentation, and verify regression suites, builds and offline smoke tests. Record any unavailable platform checks.

Review interruption, stale reports, path collisions, cookie leakage, and partial discovery at every boundary. No release publication or live subscriber access is required to edit the app.

## Local verification

Windows checks used synthetic files, fake HTTP and browser sessions, and isolated data folders. The Python suite covers interrupted transfers, collisions, redirects, expiry, archive identity, schedules, stale progress, cancellation, previews and refresh. The Rust suites cover controller state, persistence, selection, worker framing and lifecycle. Edge ran the rendered tests with the mock desktop bridge, including keyboard, sizing, history and update failure handling.

Run `python scripts/benchmark_library.py` to reproduce the small-library measurement. It creates 240 twelve-page PDFs with distinct metadata. On the development machine, initial verification took 3.29 seconds and peaked at 2.45 MiB of traced Python allocations. The repeat scan reused all 240 entries, took 0.39 seconds and peaked at 1.24 MiB. Coverage matched exactly. This measures Python allocations on simple documents. Image-heavy magazines, native allocations and network filesystems need separate measurements.

The release workflow checks the packaged worker, cancellation and frontend startup across its platform matrix. Live subscriber access, a signed update installation and execution on macOS and Linux remain release checks outside this Windows run. The legacy Qt window was removed from the engine. Python integrations can still import the worker functions. Desktop users should launch Tauri.

The local 2.1.0 Windows GNU portable build passed normal window startup and shutdown, the frontend bridge check, packaged worker completion and cancellation, and the Rust library restart test with the embedded worker. Ship WebView2Loader.dll beside this local executable. The GNU linker warned about duplicate non-default Windows manifests. Both startup checks passed without the build toolchain on PATH. The standard release workflow uses the platform toolchains.

The final local suites passed 193 Python tests, 43 Rust controller tests, one native shell test, the additional source and embedded worker integration runs, and 42 Edge tests. Both Rust projects passed formatting and Clippy. The frontend production build and version check passed. The local ZIP is unsigned and unpublished.
