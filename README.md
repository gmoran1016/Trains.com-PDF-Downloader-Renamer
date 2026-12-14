<div align="center">
  <img src="desktop-ui/src-tauri/icons/128x128.png" alt="PDF document icon" width="88" height="88">
  <h1>Trains.com Magazine &amp; Track Plan Downloader</h1>
  <p><strong>Download Trains.com magazines and track plans, then organize your PDFs in one desktop app.</strong></p>
  <p>
    <a href="../../releases/latest"><img alt="Latest GitHub release" src="https://img.shields.io/github/v/release/gmoran1016/Trains.com-PDF-Downloader-Renamer?display_name=tag&style=for-the-badge&label=Latest%20release"></a>
  </p>
  <p><a href="#download">Download for your platform</a> · <a href="#whats-new-in-v220">What’s new in v2.2.0</a> · <a href="#running-from-source">Build from source</a></p>
</div>

> **Upgrading from v1.x?** Install v2.0.0 once from the [latest GitHub release](../../releases/latest). Earlier versions do not include the updater; later signed releases can be installed from the app after you approve them.

## Contents

[Download](#download) · [What’s new](#whats-new-in-v220) · [Updating](#updating) · [Supported magazines](#supported-magazines) · [Features](#features) · [Authentication](#authentication) · [PDF naming](#pdf-naming--organization) · [Build and test](#running-from-source)

## Download

Choose the package for your computer. Python is bundled, so you do not need to install it separately.

| Platform | Download | First run |
|----------|----------|-----------|
| Windows portable | [Download `.exe`](../../releases/latest/download/TrainsDownloader-windows.exe) | Extract and run; keep the app beside its data files. |
| Windows installer | [Download setup](../../releases/latest/download/TrainsDownloader-windows-setup.exe) | Per-user install; includes the WebView2 bootstrapper. |
| Linux | [Download AppImage](../../releases/latest/download/TrainsDownloader-linux.AppImage) | Mark the file executable, then run it. |
| macOS · Apple Silicon | [Download `.dmg`](../../releases/latest/download/TrainsDownloader-macos.dmg) | Copy the app to a writable folder. |
| macOS · Intel | [Download `.dmg`](../../releases/latest/download/TrainsDownloader-macos-x86_64.dmg) | Copy the app to a writable folder. |

All files are also listed on the [Releases page](../../releases/latest). Downloads require Google Chrome; the matching ChromeDriver is downloaded automatically. The Windows portable app also needs [Microsoft Edge WebView2](https://developer.microsoft.com/microsoft-edge/webview2/).

> **macOS:** On first launch, right-click the app and choose **Open** to bypass Gatekeeper.

## What’s new in v2.2.0

This build adds an issue calendar, catalog comparison, checksum history, CSV export, reversible metadata repairs, optional automatic downloads and a searchable track-plan library. New-only downloads now retry damaged files, folder indexes are reused across issues, and repeated imports recognize previously stamped copies. The links above point to the latest published release, which may be older. See the [2.2.0 guide](docs/releases/v2.2.0.md).

## Updating

The app checks GitHub for a newer stable release at startup and from **Settings → Check for updates**. It shows the release notes and waits for your approval before downloading or installing. Signed updates install and restart the app. If GitHub cannot be reached, the rest of the app remains available and Settings shows the check error.

Windows portable users receive a link to the portable executable. Close the app, replace the executable in its current folder, and keep the files beside it to retain settings and downloads.

Release signing and rollout instructions are in [docs/UPDATES.md](docs/UPDATES.md).

---

## Supported Magazines

| Magazine | Prefix | Schedule |
|----------|--------|----------|
| Model Railroader | MRR | Monthly |
| Trains Magazine | TRN | Monthly |
| Classic Toy Trains | CTT | Varies by year |
| Classic Trains | CTR | Quarterly (Mar/Jun/Sep/Dec) |
| Garden Railways | GRW | Seasonal / archived (variable) |

---

## Features

### Download

- Handle the three magazine download modes: direct PDF links for recent issues, embedded flipbook downloads for mid-era issues, and graceful skips for digitised-only issues.
- Download up to three recent issues in parallel; progress is saved so later runs can resume and skip completed issues.
- Scan the paginated [Model Railroader Track Plan Database](https://www.trains.com/mrr/how-to/track-plan-database/) and save plans under their original filenames in a separate folder. Existing downloads are skipped.
- Reuse one signed-in browser session for magazines and track plans. Archive discovery uses authenticated HTML requests to avoid loading images, scripts, and embedded frames for every archive page; Chrome remains available as a fallback.
- Pace archive requests and retry temporary access blocks after a longer cooldown, respecting the site's retry instructions. Stop remains available during the wait. Incomplete scans are reported as failures, preserving issues already found.
- Preview a catalog, search it and download a selection. Limit magazine discovery by year, recent issues or the first three archive pages. The download button writes real PDFs even with a page limit.
- Track plans remember each source and saved path in the destination. Use full rescan when the publisher changes a plan.
- **Track Plans → Scan local plans** creates an offline collection of first-page previews. Search titles, scale and layout dimensions or show files with identical contents.
- **Settings → Automatic magazine downloads** checks the latest 12 dated issues of each selected publication weekly or monthly. Scheduling is off by default. Keep the app in the tray or reopen it to catch up on a missed check. Windows users can opt into starting minimized at login.

### Library and Organize

1. **Library** checks an existing folder without changing its PDFs. Review the inventory, unreadable files, duplicate hashes and coverage by publication. Use a full recheck after restoring files with preserved timestamps.
2. **Organize** can preview an import, copy files or move them into year folders. Metadata updates are optional. Applying checks the filesystem again. Keep backups before changing metadata.
3. Review the destination coverage and choose a publication, years and months to repair. Undated specials are optional. The app refreshes coverage after a repair. Repeat the scan after changing files elsewhere.
4. Use **Compare with the online catalog** to save dated editions for the selected folder. The calendar lets you open PDFs, retry damage, mark unavailable issues or exclude a gap. Export the inventory as CSV. Archive health compares complete scans and preserves the previous baseline after interruptions.
5. **Check metadata** compares PDF Info and XMP. Preview and confirm selected repairs. **View backups** can restore the prior PDF revision while its path and repaired contents still match. Regular Organize and download stamping have separate behavior and are outside this restore feature.

A complete scan means traversal finished. Publication schedules are estimates. Unknown schedules produce no automatic gaps. A year range limits coverage reporting and leaves the scope of a file import unchanged.

### Desktop app

- Use separate Magazines, Track Plans, Library and Organize work areas with shared settings, readable text, independent scrolling, and pinned workflow actions.
- View per-magazine issue counts and status in Activity; expand or resize the progress area.
- Filter retained activity, page through events, review error counts, copy failures, and clear history explicitly. Status labels accompany colors.
- Minimize to the system tray. Closing during a download offers to minimize, stop and quit, or cancel.
- Install signed GitHub updates only after reviewing the release notes and approving the update.
- Sign in through visible Chrome when needed; headless mode requires valid saved cookies.

---

## Authentication

Open **Settings → Sign in** and complete your subscription login in Chrome. Use **Verify session** to check saved access, **Refresh session** to sign in again, or **Forget session** to remove the local file. If hidden mode fails, use visible Chrome. Treat session cookies like a password. See the [authentication guide](docs/AUTHENTICATION_GUIDE.md).

The app avoids a ChromeDriver 154 crash on Windows by disabling automatic attachment to embedded frames. Frames still display normally and accept manual input; the downloader automates the main page. A driver crash can leave Chrome open even though the downloader has lost its connection.

If the browser connection drops during login, the app restarts Chrome once, restores any saved cookies, and reopens Trains.com. Continue signing in in the replacement window. Recovery uses the time remaining in the original five-minute login window; repeated disconnections produce a clear error with the log file location.

The application keeps local runtime state beside the portable executable, original AppImage, or macOS `.app` folder. This includes `session_cookies.json`, `settings.json`, `download_progress.json`, `special_issues.json`, and `trains_downloader.log`; these files are intentionally ignored by Git. To retain existing portable data, put the replacement in the same writable folder. Installing into a new location creates a separate data location; move the existing data files there intentionally if desired. On macOS, use a writable folder such as `~/Applications/TrainsArchive`, rather than running from the read-only DMG. The cookie file contains authenticated session data and must remain private. `--data-dir <folder>` explicitly selects another data root.

Recent issues normally expose a direct PDF link and can use the authenticated HTTP fallback. Older issues may use the embedded flipbook reader, which still requires browser HTML access. Read-only or membership-gated issues are reported without being treated as successful downloads.

Some archive pages intentionally expose only a cover or print instructions and do not contain a reader or PDF control. Those pages are read-only and are skipped quickly; they are not retried as if a flipbook were available. A valid subscription and the required issue access are still necessary for downloadable flipbooks. A public, unauthenticated HTTP request returning `403 Forbidden` is not evidence that the archive is empty — sign in through the visible Chrome session first.

---

## PDF Naming & Organization

Downloaded files are renamed and moved into year subfolders automatically:

```
TrainsMagazines/
├── MRR/
│   ├── 2024/
│   │   ├── MRR-01-January-2024.pdf
│   │   ├── MRR-02-February-2024.pdf
│   │   └── ...
│   └── 2025/
├── TRN/
├── CTT/
├── CTR/
└── GRW/
```

Organize can import an existing collection independently. The move journal records file locations. It cannot restore edited metadata.

---

## Running from Source

Building requires Rust stable, Node.js 22.12+ (CI uses 24), Python 3.11+, and the [Tauri desktop prerequisites](https://v2.tauri.app/start/prerequisites/). Windows needs Visual Studio C++ build tools and WebView2. Google Chrome is required for download jobs.

```bash
git clone https://github.com/gmoran1016/Trains.com-PDF-Downloader-Renamer.git
cd Trains.com-PDF-Downloader-Renamer
python -m venv .venv

# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements-dev.txt
```

On Windows, run `build.bat` to check and package the Tauri app and Python worker. Outputs use a fresh folder under `dist/desktop-*`; existing build and distribution artifacts are preserved. For Linux and macOS, use the GitHub Actions matrix. Development: install dependencies with `npm ci` inside `desktop-ui`, then run `npm run tauri -- dev`. A debug build without an embedded worker displays a useful job-start failure; build the Python worker and set `TRAINSDOWNLOADER_WORKER` for real download jobs. Never use live account/library data for UI checks.

### Running the tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests/ -v
cargo test --manifest-path rust-ui/Cargo.toml --all-targets --features "test-worker desktop-smoke"
cargo test --manifest-path desktop-ui/src-tauri/Cargo.toml
cd desktop-ui
npm ci
npm run build
npm test
```

For installed Edge, set `PLAYWRIGHT_CHANNEL=msedge` before running the browser tests. The desktop entry point is Tauri. The former standalone Python window has been removed. QtCore still provides worker threads and signals.

The development requirements include both the application dependencies and pytest. Pytest uses the repository-local `.pytest-tmp` and `.pytest-cache-local` directories, so the command does not depend on shared machine-wide paths.

### Building the exe locally (Windows)

```bat
build.bat
```

Output: portable and installer applications in a run-specific `dist\desktop-*` folder. The script expects the project's Python environment to contain `requirements-dev.txt` and PyInstaller; `-PythonPath <python.exe>` can select another environment. `-SkipChecks` skips regression checks for an already verified rebuild.

### GitHub Actions

Pushes to `main` or `master` run [`.github/workflows/build.yml`](.github/workflows/build.yml). The four-platform matrix checks Python, Rust, rendered UI interactions, formatting, and lint; it embeds the Python worker and builds Windows, Linux, and macOS packages. A manual run stores build artifacts by default. When **publish** is enabled, the workflow waits for every platform to pass, generates the signed updater manifest, and publishes the versioned GitHub release.

| Platform | GitHub Release download |
|----------|-------------------------|
| Windows portable | `TrainsDownloader-windows.exe` |
| Windows installer | `TrainsDownloader-windows-setup.exe` |
| Linux | `TrainsDownloader-linux.AppImage` |
| macOS · Apple Silicon | `TrainsDownloader-macos.dmg` |
| macOS · Intel | `TrainsDownloader-macos-x86_64.dmg` |

The workflow is available through **Actions → Build Desktop Applications → Run workflow**. Linux builds use Ubuntu 22.04 as their baseline. macOS DMGs are unsigned unless Apple signing is configured; updater archives are signed with the Tauri key. Local Windows verification does not establish Linux/macOS runtime behavior; see [verification evidence](docs/tauri-ui-verification.md). Build outputs, dependencies, runtime state, and downloaded files are excluded from Git.

---

## Project Structure

```
desktop-ui/src/                # React/TypeScript desktop interface
desktop-ui/src-tauri/          # Tauri shell, tray, dialogs, narrow native commands
desktop-ui/tests/              # rendered workflow, keyboard, theme and layout checks
rust-ui/                       # toolkit-independent Rust controller and worker protocol
worker_main.py                 # bundled JSON-lines worker entry point
worker_protocol.py             # versioned worker request/response schema
trains_app.py                  # download jobs, browser access and PDF engine
archive_library.py             # inventory, coverage and organization
archive_coverage.py            # issue dates, saved catalog matching and exclusions
archive_history.py             # checksums, library history and copy tracking
archive_metadata.py            # metadata previews, backups and revision restore
plan_library.py                # local plan search fields and thumbnail rendering
archive_http.py                # scoped HTTP requests and redirects
archive_storage.py             # atomic state, publishing, locking and redaction
requirements.txt               # runtime pip dependencies
requirements-dev.txt           # runtime, test, and packaging dependencies
build.bat                      # local Windows build script
pytest.ini                     # pytest config
tests/
  test_trains_app.py           # Python engine tests
  test_worker_protocol.py      # JSON-lines protocol validation
  test_worker_integration.py   # worker adapter and subprocess tests
rust-ui/tests/                 # Rust controller, state, settings and protocol tests
.github/workflows/build.yml    # GitHub Actions — cross-platform checks, builds, and release publishing
docs/superpowers/              # design specs and implementation plans
docs/usability-audit-2026-08-08.md  # QA findings and remediation evidence
```

---

## Disclaimer

This tool is intended for personal use only. You must have an active trains.com subscription to access magazine content. Please comply with trains.com's terms of service.
