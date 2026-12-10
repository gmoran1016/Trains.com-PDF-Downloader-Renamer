#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde::Serialize;
use serde_json::{Value, json};
use std::{
    path::{Path, PathBuf},
    sync::Mutex,
    time::{Duration, Instant},
};
use tauri::{
    Emitter, Manager, State,
    menu::{Menu, MenuItem},
    tray::TrayIconBuilder,
};
use tauri_plugin_clipboard_manager::ClipboardExt;
use tauri_plugin_opener::OpenerExt;
use trains_com_downloader::{
    app::{ActivityPage, Snapshot, TrainsApp},
    worker::{EmbeddedWorkerLauncher, JobKind, WorkerLauncher},
};

struct DesktopState {
    core: Mutex<TrainsApp>,
    quit_after_worker: Mutex<bool>,
    tray_available: Mutex<bool>,
    pending_size: Mutex<Option<(f64, f64, Instant)>>,
}
#[derive(Serialize, Clone)]
struct DesktopSnapshot {
    #[serde(flatten)]
    core: Snapshot,
    tray_available: bool,
}
type CommandResult<T> = Result<T, String>;

fn snapshot(state: &DesktopState) -> DesktopSnapshot {
    DesktopSnapshot {
        core: state.core.lock().expect("application state").snapshot(),
        tray_available: *state.tray_available.lock().expect("tray state"),
    }
}
fn publish(app: &tauri::AppHandle) {
    let _ = app.emit("state-changed", snapshot(&app.state::<DesktopState>()));
}

#[tauri::command]
async fn get_snapshot(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
) -> CommandResult<DesktopSnapshot> {
    let result = snapshot(&state);
    // A request from the packaged frontend proves the webview reached the native bridge.
    if std::env::args().any(|a| a == "--smoke-startup")
        && std::env::args().any(|a| a == "--data-dir")
    {
        std::fs::File::create_new(data_directory().join("frontend-ready"))
            .map_err(|e| e.to_string())?;
        app.exit(0);
    }
    Ok(result)
}
#[tauri::command]
async fn is_portable() -> bool {
    cfg!(feature = "portable")
}
#[tauri::command]
async fn update_settings(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
    changes: Value,
) -> CommandResult<DesktopSnapshot> {
    state
        .core
        .lock()
        .map_err(|_| "Settings are unavailable.")?
        .update_settings(changes)?;
    publish(&app);
    Ok(snapshot(&state))
}
#[tauri::command]
async fn start_job(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
    kind: JobKind,
    options: Option<Value>,
) -> CommandResult<DesktopSnapshot> {
    state
        .core
        .lock()
        .map_err(|_| "The job could not be started.")?
        .start_with_options(kind, options.unwrap_or_else(|| json!({})))?;
    publish(&app);
    Ok(snapshot(&state))
}
#[tauri::command]
async fn pause_job(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
    paused: bool,
) -> CommandResult<()> {
    state
        .core
        .lock()
        .map_err(|_| "Worker unavailable.")?
        .set_paused(paused)?;
    publish(&app);
    Ok(())
}
#[tauri::command]
async fn forget_session(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
) -> CommandResult<()> {
    state
        .core
        .lock()
        .map_err(|_| "Settings unavailable.")?
        .forget_session()?;
    publish(&app);
    Ok(())
}
#[tauri::command]
async fn get_report(state: State<'_, DesktopState>, id: String) -> CommandResult<Value> {
    state
        .core
        .lock()
        .map_err(|_| "History unavailable.")?
        .report(&id)
}
#[tauri::command]
async fn repeat_job(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
    id: String,
    urls: Vec<String>,
    failed_only: bool,
    extend: bool,
) -> CommandResult<()> {
    state
        .core
        .lock()
        .map_err(|_| "History unavailable.")?
        .repeat(&id, urls, failed_only, extend)?;
    publish(&app);
    Ok(())
}
#[tauri::command]
async fn export_report(
    state: State<'_, DesktopState>,
    id: String,
) -> CommandResult<Option<String>> {
    let report = state
        .core
        .lock()
        .map_err(|_| "History unavailable.")?
        .report(&id)?;
    let Some(file) = rfd::AsyncFileDialog::new()
        .set_file_name(format!("trains-{id}.json"))
        .add_filter("JSON report", &["json"])
        .save_file()
        .await
    else {
        return Ok(None);
    };
    if !file
        .path()
        .extension()
        .is_some_and(|v| v.eq_ignore_ascii_case("json"))
    {
        return Err("Choose a JSON filename.".into());
    }
    let bytes = serde_json::to_vec_pretty(&report).map_err(|_| "Could not format report.")?;
    use std::io::Write;
    let parent = file.path().parent().ok_or("Choose a destination folder.")?;
    let mut output =
        tempfile::NamedTempFile::new_in(parent).map_err(|_| "Cannot create the report.")?;
    output
        .write_all(&bytes)
        .and_then(|_| output.as_file().sync_all())
        .map_err(|_| "Cannot write the report.")?;
    output
        .persist_noclobber(file.path())
        .map_err(|_| "Choose a new writable filename. Existing files are preserved.")?;
    Ok(Some(file.path().to_string_lossy().into_owned()))
}
#[tauri::command]
async fn open_local(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
    path: String,
    id: Option<String>,
) -> CommandResult<()> {
    let target = Path::new(&path)
        .canonicalize()
        .map_err(|_| "This file or folder is no longer available.")?;
    let allowed = {
        let core = state.core.lock().map_err(|_| "Settings unavailable.")?;
        let s = core.settings();
        let same =
            |p: &str| !p.is_empty() && Path::new(p).canonicalize().is_ok_and(|v| v == target);
        if target.is_dir() {
            [
                &s.base_dir,
                &s.track_plans_dir,
                &s.org_src,
                &s.org_dst,
                &s.library_dir,
            ]
            .iter()
            .any(|p| same(p))
                || same(&core.snapshot().data_dir)
                || core.snapshot().history.iter().any(|h| same(&h.folder))
        } else if target.is_file()
            && target
                .extension()
                .is_some_and(|ext| ext.eq_ignore_ascii_case("pdf"))
        {
            let report = core.report(&id.ok_or("Choose a PDF from a report.")?)?;
            let summary = &report["summary"];
            [summary, &summary["refreshed"]].iter().any(|s| {
                ["inventory", "items"].iter().any(|key| {
                    s[*key].as_array().is_some_and(|items| {
                        items.iter().any(|item| {
                            ["source", "destination", "path"]
                                .iter()
                                .any(|k| item[*k].as_str().is_some_and(same))
                        })
                    })
                })
            })
        } else {
            false
        }
    };
    if !allowed {
        return Err("Choose a configured folder or a PDF from this report.".into());
    }
    app.opener()
        .open_path(target.to_string_lossy().into_owned(), None::<&str>)
        .map_err(|_| "Could not open this location.".into())
}

#[tauri::command]
async fn readiness(folder: String) -> Value {
    let mut candidates = vec![PathBuf::from(
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    )];
    for key in ["LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"] {
        if let Some(root) = std::env::var_os(key) {
            candidates.push(PathBuf::from(root).join("Google/Chrome/Application/chrome.exe"));
        }
    }
    if let Some(path) = std::env::var_os("PATH") {
        for dir in std::env::split_paths(&path) {
            for exe in [
                "chrome.exe",
                "google-chrome",
                "google-chrome-stable",
                "chromium",
            ] {
                candidates.push(dir.join(exe));
            }
        }
    }
    let chrome = candidates.iter().any(|p| p.is_file());
    let mut directory = Path::new(&folder);
    while !directory.exists() {
        let Some(parent) = directory.parent() else {
            break;
        };
        directory = parent;
    }
    let writable = directory.is_dir() && tempfile::NamedTempFile::new_in(directory).is_ok();
    json!({"chrome":chrome,"writable":writable})
}

#[tauri::command]
async fn stop_job(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
) -> CommandResult<DesktopSnapshot> {
    state
        .core
        .lock()
        .map_err(|_| "The job could not be stopped.")?
        .request_stop();
    publish(&app);
    Ok(snapshot(&state))
}
#[tauri::command]
async fn get_activity(
    state: State<'_, DesktopState>,
    query: String,
    offset: usize,
    limit: usize,
    needs_attention: Option<bool>,
) -> CommandResult<ActivityPage> {
    Ok(state
        .core
        .lock()
        .map_err(|_| "Activity is unavailable.")?
        .filtered_activity(&query, offset, limit, needs_attention.unwrap_or(false)))
}
#[tauri::command]
async fn clear_activity(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
) -> CommandResult<DesktopSnapshot> {
    state
        .core
        .lock()
        .map_err(|_| "Activity could not be cleared.")?
        .clear_activity();
    publish(&app);
    Ok(snapshot(&state))
}
#[tauri::command]
async fn copy_errors(app: tauri::AppHandle, state: State<'_, DesktopState>) -> CommandResult<()> {
    let text = state
        .core
        .lock()
        .map_err(|_| "Errors are unavailable.")?
        .error_text();
    app.clipboard()
        .write_text(text)
        .map_err(|_| "The errors could not be copied to the clipboard.".into())
}
#[tauri::command]
async fn copy_activity(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
    query: String,
    needs_attention: Option<bool>,
) -> CommandResult<()> {
    let text = state
        .core
        .lock()
        .map_err(|_| "Activity is unavailable.")?
        .activity_text(&query, needs_attention.unwrap_or(false));
    app.clipboard()
        .write_text(text)
        .map_err(|_| "Activity could not be copied to the clipboard.".into())
}
#[tauri::command]
async fn clear_cache(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
) -> CommandResult<String> {
    let message = state
        .core
        .lock()
        .map_err(|_| "The cache could not be cleared.")?
        .clear_cache()?;
    publish(&app);
    Ok(message)
}
#[tauri::command]
async fn choose_path(field: String, initial: String) -> CommandResult<Option<String>> {
    if ![
        "base_dir",
        "library_dir",
        "track_plans_dir",
        "org_src",
        "org_dst",
        "cookies_path",
    ]
    .contains(&field.as_str())
    {
        return Err("Unsupported file selection.".into());
    }
    let mut dialog = rfd::AsyncFileDialog::new();
    let initial_path = Path::new(&initial);
    if !initial.trim().is_empty() {
        dialog = dialog.set_directory(if field == "cookies_path" {
            initial_path.parent().unwrap_or(initial_path)
        } else {
            initial_path
        });
    }
    let selected = if field == "cookies_path" {
        dialog
            .add_filter("JSON cookie file", &["json"])
            .pick_file()
            .await
    } else {
        dialog.pick_folder().await
    };
    Ok(selected.map(|file| file.path().to_string_lossy().into_owned()))
}
#[tauri::command]
async fn close_action(
    app: tauri::AppHandle,
    state: State<'_, DesktopState>,
    choice: String,
) -> CommandResult<()> {
    match choice.as_str() {
        "cancel" => Ok(()),
        "tray" => {
            if !*state
                .tray_available
                .lock()
                .map_err(|_| "Tray controls are unavailable.")?
            {
                return Err("The system tray is unavailable on this desktop.".into());
            }
            app.get_webview_window("main")
                .ok_or("The main window is unavailable.")?
                .hide()
                .map_err(|_| "The window could not be hidden.".into())
        }
        "stop-quit" => {
            *state
                .quit_after_worker
                .lock()
                .map_err(|_| "The app could not close.")? = true;
            state
                .core
                .lock()
                .map_err(|_| "The job could not be stopped.")?
                .request_stop();
            publish(&app);
            Ok(())
        }
        _ => Err("Unsupported close choice.".into()),
    }
}

fn data_dir_for_executable(path: &Path) -> PathBuf {
    let parent = path.parent().unwrap_or(Path::new("."));
    if parent.file_name().is_some_and(|name| name == "MacOS")
        && parent
            .parent()
            .and_then(Path::file_name)
            .is_some_and(|name| name == "Contents")
    {
        return parent
            .parent()
            .and_then(Path::parent)
            .and_then(Path::parent)
            .unwrap_or(parent)
            .to_path_buf();
    }
    parent.to_path_buf()
}
fn data_directory() -> PathBuf {
    // Explicit override keeps automated checks away from account and library files.
    let args = std::env::args().collect::<Vec<_>>();
    if let Some(index) = args.iter().position(|arg| arg == "--data-dir")
        && let Some(path) = args.get(index + 1)
    {
        return PathBuf::from(path);
    }
    // AppImage's current_exe lives in a temporary mount. Keep portable data beside
    // the original image, just as it lived beside the previous Linux executable.
    #[cfg(target_os = "linux")]
    if let Some(path) = std::env::var_os("APPIMAGE") {
        let image = PathBuf::from(path);
        if image.is_absolute() && image.is_file() {
            return data_dir_for_executable(&image);
        }
    }
    std::env::current_exe()
        .map(|path| data_dir_for_executable(&path))
        .unwrap_or_else(|_| PathBuf::from("."))
}
fn show_window(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}
fn request_quit(app: &tauri::AppHandle) {
    if app
        .state::<DesktopState>()
        .core
        .lock()
        .expect("application state")
        .can_start_job()
    {
        app.exit(0);
    } else {
        show_window(app);
        let _ = app.emit("close-requested", ());
    }
}
fn install_tray(app: &tauri::App) -> tauri::Result<()> {
    let show = MenuItem::with_id(app, "show", "Show Window", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&show, &quit])?;
    let mut builder = TrayIconBuilder::new()
        .tooltip("Trains.com Archive")
        .menu(&menu)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "show" => show_window(app),
            "quit" => request_quit(app),
            _ => {}
        });
    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }
    builder.build(app)?;
    Ok(())
}
fn main() {
    let launcher: Box<dyn WorkerLauncher> = Box::new(EmbeddedWorkerLauncher::default());
    #[cfg(feature = "ui-qa")]
    let launcher: Box<dyn WorkerLauncher> = if std::env::args().any(|arg| arg == "--qa")
        && std::env::args().any(|arg| arg == "--data-dir")
    {
        Box::new(trains_com_downloader::worker::FakeWorkerLauncher)
    } else {
        launcher
    };
    let core = TrainsApp::new(data_directory(), launcher);
    tauri::Builder::default()
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_process::init())
        .plugin(tauri_plugin_opener::init())
        .manage(DesktopState {
            core: Mutex::new(core),
            quit_after_worker: Mutex::new(false),
            tray_available: Mutex::new(false),
            pending_size: Mutex::new(None),
        })
        .invoke_handler(tauri::generate_handler![
            get_snapshot,
            is_portable,
            update_settings,
            start_job,
            stop_job,
            pause_job,
            forget_session,
            get_report,
            repeat_job,
            export_report,
            open_local,
            readiness,
            get_activity,
            clear_activity,
            copy_errors,
            copy_activity,
            clear_cache,
            choose_path,
            close_action
        ])
        .setup(|app| {
            *app.state::<DesktopState>()
                .tray_available
                .lock()
                .expect("tray state") = install_tray(app).is_ok();
            if let Some(window) = app.get_webview_window("main") {
                let settings = app
                    .state::<DesktopState>()
                    .core
                    .lock()
                    .expect("application state")
                    .settings()
                    .clone();
                let _ = window.set_size(tauri::LogicalSize::new(
                    settings.window_width.max(640.0),
                    settings.window_height.max(480.0),
                ));
            }
            let handle = app.handle().clone();
            tauri::async_runtime::spawn(async move {
                loop {
                    let state = handle.state::<DesktopState>();
                    let changed = state.core.lock().expect("application state").poll_worker();
                    if changed {
                        publish(&handle);
                    }
                    if *state.quit_after_worker.lock().expect("quit state")
                        && state
                            .core
                            .lock()
                            .expect("application state")
                            .can_start_job()
                    {
                        handle.exit(0);
                        break;
                    }
                    let size = {
                        let mut pending = state.pending_size.lock().expect("window size");
                        if pending
                            .as_ref()
                            .is_some_and(|(_, _, at)| at.elapsed() > Duration::from_millis(400))
                        {
                            pending.take()
                        } else {
                            None
                        }
                    };
                    if let Some((width, height, _)) = size {
                        let _ = state
                            .core
                            .lock()
                            .expect("application state")
                            .update_settings(json!({"window_width":width,"window_height":height}));
                    }
                    tokio::time::sleep(Duration::from_millis(
                        if state
                            .core
                            .lock()
                            .expect("application state")
                            .can_start_job()
                        {
                            200
                        } else {
                            50
                        },
                    ))
                    .await;
                }
            });
            Ok(())
        })
        .on_window_event(|window, event| match event {
            tauri::WindowEvent::CloseRequested { api, .. } => {
                if !window
                    .state::<DesktopState>()
                    .core
                    .lock()
                    .expect("application state")
                    .can_start_job()
                {
                    api.prevent_close();
                    let _ = window.emit("close-requested", ());
                }
            }
            tauri::WindowEvent::Resized(size) if size.width > 0 && size.height > 0 => {
                let logical = size.to_logical::<f64>(window.scale_factor().unwrap_or(1.0));
                *window
                    .state::<DesktopState>()
                    .pending_size
                    .lock()
                    .expect("window size") = Some((
                    logical.width.max(640.0),
                    logical.height.max(480.0),
                    Instant::now(),
                ));
            }
            _ => {}
        })
        .build(tauri::generate_context!())
        .expect("The desktop application could not start.")
        .run(|app, event| {
            if let tauri::RunEvent::ExitRequested { api, .. } = event
                && !app
                    .state::<DesktopState>()
                    .core
                    .lock()
                    .expect("application state")
                    .can_start_job()
            {
                api.prevent_exit();
                show_window(app);
                let _ = app.emit("close-requested", ());
            }
        });
}

#[cfg(test)]
mod tests {
    use super::data_dir_for_executable;
    use std::path::Path;
    #[test]
    fn macos_bundle_keeps_data_beside_the_application() {
        assert_eq!(
            data_dir_for_executable(Path::new("/Downloads/Archive.app/Contents/MacOS/archive")),
            Path::new("/Downloads")
        );
        assert_eq!(
            data_dir_for_executable(Path::new("/Downloads/archive")),
            Path::new("/Downloads")
        );
    }
}
