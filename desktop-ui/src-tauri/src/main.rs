#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod startup;
mod sync;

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
use tauri_plugin_notification::NotificationExt;
use tauri_plugin_opener::OpenerExt;
use trains_com_downloader::{
    app::{ActivityPage, Snapshot, TrainsApp},
    reports::now,
    worker::{EmbeddedWorkerLauncher, JobKind, WorkerLauncher},
};

struct DesktopState {
    core: Mutex<TrainsApp>,
    data_dir: PathBuf,
    schedule: Mutex<Option<sync::Schedule>>,
    launch_at_login: Mutex<Option<bool>>,
    quit_after_worker: Mutex<bool>,
    tray_available: Mutex<bool>,
    pending_size: Mutex<Option<(f64, f64, Instant)>>,
}
#[derive(Serialize, Clone)]
struct DesktopSnapshot {
    #[serde(flatten)]
    core: Snapshot,
    tray_available: bool,
    schedule: Option<sync::Schedule>,
    launch_at_login: Option<bool>,
}
type CommandResult<T> = Result<T, String>;

fn snapshot(state: &DesktopState) -> DesktopSnapshot {
    DesktopSnapshot {
        core: state.core.lock().expect("application state").snapshot(),
        tray_available: *state.tray_available.lock().expect("tray state"),
        schedule: state.schedule.lock().expect("schedule").clone(),
        launch_at_login: *state.launch_at_login.lock().expect("login state"),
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
    launch_at_login: Option<bool>,
) -> CommandResult<DesktopSnapshot> {
    {
        let mut core = state.core.lock().map_err(|_| "Settings are unavailable.")?;
        let previous_frequency = core.settings().sync_frequency;
        let previous_login = *state.launch_at_login.lock().expect("login state");
        if let Some(requested) = launch_at_login {
            startup::set(requested)?;
        }
        if let Err(error) = core.update_settings(changes) {
            if launch_at_login.is_some()
                && let Some(previous) = previous_login
                && startup::set(previous).is_err()
            {
                *state.launch_at_login.lock().expect("login state") = startup::enabled();
                return Err(format!("{error}. Check Windows startup settings."));
            }
            return Err(error);
        }
        if launch_at_login.is_some() {
            *state.launch_at_login.lock().expect("login state") = startup::enabled();
        }
        if previous_frequency != core.settings().sync_frequency {
            *state.schedule.lock().expect("schedule") =
                sync::Schedule::load(&state.data_dir, core.settings());
        }
    }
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
    csv: Option<bool>,
) -> CommandResult<Option<String>> {
    let report = state
        .core
        .lock()
        .map_err(|_| "History unavailable.")?
        .report(&id)?;
    let (extension, label) = if csv == Some(true) {
        ("csv", "Inventory CSV")
    } else {
        ("json", "JSON report")
    };
    let Some(file) = rfd::AsyncFileDialog::new()
        .set_file_name(format!("trains-{id}.{extension}"))
        .add_filter(label, &[extension])
        .save_file()
        .await
    else {
        return Ok(None);
    };
    if !file
        .path()
        .extension()
        .is_some_and(|v| v.eq_ignore_ascii_case(extension))
    {
        return Err(format!("Choose a .{extension} filename."));
    }
    let bytes = if csv == Some(true) {
        trains_com_downloader::reports::inventory_csv(&report)?
    } else {
        serde_json::to_vec_pretty(&report).map_err(|_| "Could not format report.")?
    };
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
                            // The UI passes the path verbatim. Avoid a network filesystem
                            // lookup for every other file in a multi-year report.
                            ["source", "destination", "path"]
                                .iter()
                                .any(|k| item[*k].as_str() == Some(path.as_str()))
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
async fn readiness(folder: String, read_only: Option<bool>) -> Value {
    if read_only == Some(true) {
        return json!({"available":Path::new(&folder).read_dir().is_ok()});
    }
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
    json!({"chrome":chrome,"writable":writable,"available":directory.is_dir()})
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
    let mut builder = TrayIconBuilder::with_id("archive")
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

fn notify(app: &tauri::AppHandle, message: String) {
    // The persistent status in Settings also covers desktops where native
    // notifications are disabled or unavailable (including portable Windows).
    if let Some(tray) = app.tray_by_id("archive") {
        let _ = tray.set_tooltip(Some(format!("Trains.com Archive\n{message}")));
    }
    let _ = app.notification().builder().body(message).show();
}

async fn check_schedule(app: &tauri::AppHandle) {
    let state = app.state::<DesktopState>();
    if !state
        .schedule
        .lock()
        .expect("schedule")
        .as_ref()
        .is_some_and(|s| s.due(now()))
    {
        return;
    }
    let settings = {
        let core = state.core.lock().expect("application state");
        if !core.can_start_job() {
            return;
        }
        core.settings().clone()
    };
    let Ok((checked, ready)) = tauri::async_runtime::spawn_blocking(move || {
        let ready = sync::preflight(&settings);
        (settings, ready)
    })
    .await
    else {
        return;
    };
    if *state.quit_after_worker.lock().expect("quit state") {
        return;
    }
    let message = {
        let mut core = state.core.lock().expect("application state");
        let mut schedule = state.schedule.lock().expect("schedule");
        let Some(schedule) = schedule.as_mut() else {
            return;
        };
        schedule.check(&mut core, &state.data_dir, now(), &checked, ready)
    };
    if let Some(message) = message {
        notify(app, message);
    }
    publish(app);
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
    let data_dir = data_directory();
    let core = TrainsApp::new(data_dir.clone(), launcher);
    let schedule = sync::Schedule::load(&data_dir, core.settings());
    tauri::Builder::default()
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_process::init())
        .plugin(tauri_plugin_opener::init())
        .manage(DesktopState {
            core: Mutex::new(core),
            data_dir,
            schedule: Mutex::new(schedule),
            launch_at_login: Mutex::new(startup::enabled()),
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
            let tray = install_tray(app).is_ok();
            *app.state::<DesktopState>()
                .tray_available
                .lock()
                .expect("tray state") = tray;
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
                if std::env::args().any(|arg| arg == "--start-minimized")
                    && (!tray || window.hide().is_err())
                {
                    let _ = window.minimize();
                }
            }
            let handle = app.handle().clone();
            let _ = app.notification().on_action(move |_| show_window(&handle));
            let handle = app.handle().clone();
            tauri::async_runtime::spawn(async move {
                loop {
                    check_schedule(&handle).await;
                    tokio::time::sleep(Duration::from_secs(30)).await;
                }
            });
            let handle = app.handle().clone();
            tauri::async_runtime::spawn(async move {
                loop {
                    let state = handle.state::<DesktopState>();
                    let (changed, message) =
                        {
                            let mut core = state.core.lock().expect("application state");
                            let changed = core.poll_worker();
                            let message =
                                if changed && core.can_start_job() {
                                    state.schedule.lock().expect("schedule").as_mut().and_then(
                                        |s| s.finish(&state.data_dir, now(), core.job_state()),
                                    )
                                } else {
                                    None
                                };
                            (changed, message)
                        };
                    if let Some(message) = message {
                        notify(&handle, message);
                    }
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
                let state = window.state::<DesktopState>();
                if !state
                    .core
                    .lock()
                    .expect("application state")
                    .can_start_job()
                    || (*state.tray_available.lock().expect("tray state")
                        && state.schedule.lock().expect("schedule").is_some())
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
