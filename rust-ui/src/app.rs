//! Desktop state without a dependency on a rendering toolkit.
pub use crate::worker::{UnavailableWorker, WorkerLauncher};
use crate::{
    model::{AppPage, JobOutcome, JobState, LogEntry, LogLevel},
    reports::{self, Header},
    requests,
    settings::Settings,
    worker::{JobKind, WorkerEvent, WorkerHandle, WorkerNotifier, WorkerRequest},
};
use serde::Serialize;
use serde_json::{Value, json};
use std::{
    fs,
    path::PathBuf,
    sync::{
        Arc,
        mpsc::{self, Receiver, TryRecvError},
    },
    thread,
    time::{SystemTime, UNIX_EPOCH},
};

#[derive(Clone, Serialize)]
pub struct Snapshot {
    pub data_dir: String,
    pub history: Vec<Header>,
    pub organizer_id: Option<String>,
    pub paused: bool,
    pub verified: Option<bool>,
    pub job_kind: Option<JobKind>,
    pub settings: Settings,
    pub settings_error: Option<String>,
    pub job: JobState,
    pub busy: bool,
    pub log_count: usize,
    pub error_count: usize,
    pub warning_count: usize,
    pub cookie_file_exists: bool,
    pub organizer_summary: Option<Value>,
    pub organizer_outcome: JobOutcome,
    pub can_download_missing: bool,
    pub notice: Option<String>,
}

#[derive(Serialize)]
pub struct ActivityPage {
    pub entries: Vec<LogEntry>,
    pub total: usize,
}

pub struct TrainsApp {
    data_dir: PathBuf,
    launcher: Arc<dyn WorkerLauncher>,
    notifier: WorkerNotifier,
    settings: Settings,
    settings_error: Option<String>,
    job: JobState,
    launching: Option<Receiver<Result<WorkerHandle, crate::worker::WorkerError>>>,
    worker: Option<WorkerHandle>,
    job_kind: Option<JobKind>,
    sequence: u64,
    organizer_summary: Option<Value>,
    organizer_outcome: JobOutcome,
    history: Vec<Header>,
    active_request: Option<WorkerRequest>,
    active_scope: Value,
    active_library: bool,
    first_log: usize,
    organizer_id: Option<String>,
    paused: bool,
    verified: Option<bool>,
    notice: Option<String>,
    current_error: Option<String>,
    log_sequence: u64,
    warning_count: usize,
}

impl TrainsApp {
    pub fn new(data_dir: PathBuf, launcher: Box<dyn WorkerLauncher>) -> Self {
        let loaded = Settings::load(&data_dir);
        let mut app = Self {
            history: reports::list(&data_dir),
            data_dir,
            launcher: Arc::from(launcher),
            notifier: WorkerNotifier::new(|| {}),
            settings: loaded.settings,
            settings_error: loaded.parse_error,
            job: JobState::default(),
            launching: None,
            worker: None,
            job_kind: None,
            sequence: 0,
            organizer_summary: None,
            organizer_outcome: JobOutcome::Idle,
            active_request: None,
            active_scope: Value::Null,
            active_library: false,
            first_log: 0,
            organizer_id: None,
            paused: false,
            verified: None,
            notice: None,
            current_error: None,
            log_sequence: 0,
            warning_count: 0,
        };
        app.restore_scan();
        app
    }
    pub fn set_notifier(&mut self, notifier: WorkerNotifier) {
        self.notifier = notifier;
    }
    pub fn settings(&self) -> &Settings {
        &self.settings
    }
    pub fn active_page(&self) -> AppPage {
        self.settings.selected_page
    }
    pub fn job_state(&self) -> &JobState {
        &self.job
    }
    pub fn can_start_job(&self) -> bool {
        self.job.outcome != JobOutcome::Running && self.launching.is_none() && self.worker.is_none()
    }
    pub fn snapshot(&self) -> Snapshot {
        let mut settings = self.settings.clone();
        settings.extra.clear();
        let job = JobState {
            outcome: self.job.outcome,
            message: self.job.message.clone(),
            done: self.job.done,
            total: self.job.total,
            per_magazine: self.job.per_magazine.clone(),
            summary: self.job.summary.as_ref().map(reports::compact),
            stop_requested: self.job.stop_requested,
            logs: Vec::new(),
            errors: Vec::new(),
        };
        Snapshot {
            data_dir: self.data_dir.to_string_lossy().into_owned(),
            history: self.history.clone(),
            organizer_id: self.organizer_id.clone(),
            paused: self.paused,
            verified: self.verified,
            job_kind: self.job_kind,
            settings,
            settings_error: self.settings_error.clone(),
            job,
            busy: !self.can_start_job(),
            log_count: self.job.logs.len(),
            error_count: self.job.errors.len(),
            warning_count: self.warning_count,
            cookie_file_exists: std::path::Path::new(&self.settings.cookies_path).is_file(),
            organizer_summary: self.organizer_summary.as_ref().map(reports::compact),
            organizer_outcome: self.organizer_outcome,
            can_download_missing: self.can_start_job()
                && self
                    .organizer_summary
                    .as_ref()
                    .is_some_and(|s| requests::has_gaps(s, self.organizer_outcome)),
            notice: self.notice.clone(),
        }
    }
    pub fn update_settings(&mut self, changes: Value) -> Result<(), String> {
        let changes = changes
            .as_object()
            .ok_or("Settings changes must be an object.")?;
        let allowed = [
            "base_dir",
            "library_dir",
            "track_plans_dir",
            "cookies_path",
            "headless",
            "test_mode",
            "newest_first",
            "include_specials",
            "selected_magazines",
            "sync_frequency",
            "org_src",
            "org_dst",
            "org_prefix",
            "org_headless",
            "selected_page",
            "window_width",
            "window_height",
            "activity_height",
            "activity_collapsed",
            "dark_mode",
        ];
        if changes.keys().any(|key| !allowed.contains(&key.as_str())) {
            return Err("Unknown settings field.".into());
        }
        let mut value =
            serde_json::to_value(&self.settings).map_err(|_| "Settings could not be prepared.")?;
        for (key, value_change) in changes {
            value[key] = value_change.clone();
        }
        let mut updated: Settings =
            serde_json::from_value(value).map_err(|_| "Settings contain an invalid value.")?;
        if updated.sync_frequency != self.settings.sync_frequency {
            updated.sync_since = reports::now().max(self.settings.sync_since.saturating_add(1));
        }
        if !updated.activity_height.is_finite()
            || !(48.0..=1_000.0).contains(&updated.activity_height)
            || !updated.window_width.is_finite()
            || !updated.window_height.is_finite()
        {
            return Err("Window and Activity sizes must be valid numbers.".into());
        }
        // Preserve the original file and current values if a save fails.
        updated.save(&self.data_dir).map_err(|error| {
            let error = error.to_string();
            self.settings_error = Some(error.clone());
            error
        })?;
        let old_library = self.settings.selected_page == AppPage::Library;
        let new_library = updated.selected_page == AppPage::Library;
        let changed = old_library != new_library
            || reports::scope(&self.settings, old_library) != reports::scope(&updated, new_library);
        if self.settings.cookies_path != updated.cookies_path {
            self.verified = None;
        }
        self.settings = updated;
        if changed {
            self.restore_scan();
        }
        self.settings_error = None;
        self.notice = None;
        Ok(())
    }
    pub fn report(&self, id: &str) -> Result<Value, String> {
        if !self.history.iter().any(|h| h.id == id) {
            return Err("Unknown report.".into());
        }
        reports::read(&self.data_dir, id)
    }
    fn restore_scan(&mut self) {
        self.organizer_id = None;
        self.organizer_summary = None;
        self.organizer_outcome = JobOutcome::Idle;
        let library = self.settings.selected_page == AppPage::Library;
        let scope = reports::scope(&self.settings, library);
        let matches_scope = |h: &Header| {
            matches!(h.kind, JobKind::Organize | JobKind::DownloadMissing)
                && h.library == library
                && h.scope == scope
        };
        let Some(header) = self.history.iter().find(|h| {
            matches_scope(h)
                || h.changed_roots.iter().any(|path| {
                    if library {
                        reports::overlaps(path, &self.settings.library_dir)
                    } else {
                        reports::overlaps(path, &self.settings.org_src)
                            || reports::overlaps(path, &self.settings.org_dst)
                    }
                })
        }) else {
            return;
        };
        if !matches_scope(header) {
            return;
        }
        let Ok(mut record) = self.report(&header.id) else {
            return;
        };
        let (summary, outcome) = if header.kind == JobKind::DownloadMissing {
            let refreshed = record["summary"]["refreshed"].take();
            let outcome = if refreshed["scan_complete"] == true {
                JobOutcome::Success
            } else {
                JobOutcome::Failed
            };
            (refreshed, outcome)
        } else {
            (record["summary"].take(), header.outcome)
        };
        if summary.is_object() {
            self.organizer_id = Some(header.id.clone());
            self.organizer_summary = Some(summary);
            self.organizer_outcome = outcome;
        }
    }
    pub fn lock_data(&self) -> Result<fs::File, String> {
        fs::create_dir_all(&self.data_dir).map_err(|_| "Cannot access the data folder.")?;
        let file = fs::OpenOptions::new()
            .create(true)
            .truncate(false)
            .read(true)
            .write(true)
            .open(self.data_dir.join(".state.lock"))
            .map_err(|_| "Cannot access the data lock.")?;
        file.try_lock()
            .map_err(|_| "Another job is using this data folder. Wait for it to finish.")?;
        Ok(file)
    }
    pub fn forget_session(&mut self) -> Result<(), String> {
        if !self.can_start_job() {
            return Err("Wait for the current job to finish.".into());
        }
        let _guard = self.lock_data()?;
        let path = std::path::Path::new(&self.settings.cookies_path);
        let value: Value = fs::read(path)
            .ok()
            .and_then(|b| serde_json::from_slice(&b).ok())
            .ok_or("Cannot read the saved session.")?;
        if path.is_symlink()
            || !path
                .extension()
                .is_some_and(|s| s.eq_ignore_ascii_case("json"))
            || !value.as_array().is_some_and(|v| {
                !v.is_empty()
                    && v.iter()
                        .all(|c| c["name"].is_string() && c["value"].is_string())
            })
        {
            return Err("This file does not look like a saved session. It was kept.".into());
        }
        fs::remove_file(path).map_err(|_| "Could not remove the saved session.")?;
        self.verified = None;
        self.notice = Some("Local session forgotten. Other browser sessions are unchanged.".into());
        Ok(())
    }
    pub fn set_paused(&mut self, paused: bool) -> Result<(), String> {
        if self.job.stop_requested || self.job.outcome != JobOutcome::Running {
            return Err("No running job to pause.".into());
        }
        self.worker
            .as_ref()
            .ok_or("The worker is still starting.")?
            .set_paused(paused)
            .map_err(|_| "Could not change the job state.")?;
        self.paused = paused;
        self.job.message = if paused {
            "Pausing at the next safe point…"
        } else {
            "Resuming…"
        }
        .into();
        Ok(())
    }
    pub fn start_job(&mut self, kind: JobKind) -> Result<(), String> {
        self.start_with_options(kind, json!({}))
    }
    pub fn start_scheduled_magazines(&mut self) -> Result<(), String> {
        if !self.can_start_job() {
            return Err("Wait for the current job to finish.".into());
        }
        // Keep the manual download controls and active work area unchanged.
        let settings = Settings {
            headless: true,
            test_mode: false,
            newest_first: true,
            ..self.settings.clone()
        };
        self.sequence += 1;
        let request = requests::configured_request(
            JobKind::Magazines,
            &settings,
            None,
            format!(
                "sync-{}-{}-{}",
                reports::now(),
                std::process::id(),
                self.sequence
            ),
            json!({"new_only": true, "recent_only": true}),
            false,
        )?;
        self.launch(request, false)
    }
    pub fn start_with_options(&mut self, kind: JobKind, mut options: Value) -> Result<(), String> {
        if !self.can_start_job() {
            return Err("A job is already running. Stop it or wait for it to finish.".into());
        }
        self.sequence += 1;
        let id = format!(
            "job-{}-{}-{}",
            reports::now(),
            std::process::id(),
            self.sequence
        );
        let library = self.settings.selected_page == AppPage::Library;
        let explicit_library = options.as_object_mut().and_then(|o| o.remove("library"));
        if explicit_library.is_some_and(|v| v != library) {
            return Err("Reopen the intended work area.".into());
        }
        let organizer = self
            .organizer_summary
            .as_ref()
            .map(|s| (s, self.organizer_outcome));
        let request =
            requests::configured_request(kind, &self.settings, organizer, id, options, library)?;
        self.launch(request, library)
    }
    pub fn repeat(
        &mut self,
        id: &str,
        mut urls: Vec<String>,
        failed_only: bool,
        extend: bool,
    ) -> Result<(), String> {
        if !self.can_start_job() {
            return Err("Wait for the current job to finish.".into());
        }
        let report = self.report(id)?;
        let kind: JobKind =
            serde_json::from_value(report["header"]["kind"].clone()).map_err(|_| "Invalid run.")?;
        if !matches!(
            kind,
            JobKind::Magazines | JobKind::TrackPlans | JobKind::DownloadMissing
        ) {
            return Err("Select a download run.".into());
        }
        let items = report["summary"]["items"]
            .as_array()
            .ok_or("This run has no saved items.")?;
        if failed_only {
            urls = items
                .iter()
                .filter(|i| i["status"] == "failed")
                .filter_map(|i| {
                    i["url"]
                        .as_str()
                        .filter(|u| !u.is_empty())
                        .map(String::from)
                })
                .collect();
        }
        if !extend
            && (urls.is_empty()
                || urls
                    .iter()
                    .any(|url| !items.iter().any(|i| i["url"] == *url)))
        {
            return Err("Select items from this report.".into());
        }
        let mut options = report["options"].clone();
        options["cookies_path"] = json!(self.settings.cookies_path);
        if kind == JobKind::Magazines {
            options["headless"] = json!(self.settings.headless);
        }
        if kind != JobKind::DownloadMissing {
            options["catalog_only"] = json!(false);
        }
        if extend {
            if kind == JobKind::TrackPlans {
                return Err("Track plans do not use the magazine page limit.".into());
            }
            let previous = options["max_pages"].as_u64().unwrap_or(110);
            options["max_pages"] = json!((previous + 110).min(5000));
            if kind == JobKind::Magazines {
                options["test_mode"] = json!(false);
                options["catalog_only"] = report["header"]["catalog"].clone();
            }
        } else {
            options["selected_urls"] = json!(urls);
        }
        if kind == JobKind::DownloadMissing {
            let mut choices = json!({});
            for key in [
                "prefix",
                "missing_by_year",
                "include_specials",
                "selected_urls",
                "max_pages",
            ] {
                if let Some(v) = options.get(key) {
                    choices[key] = v.clone();
                }
            }
            let library = self.settings.selected_page == AppPage::Library;
            if report["header"]["library"] != library
                || report["header"]["scope"] != reports::scope(&self.settings, library)
            {
                return Err("Return to the original Library or Organize folder and scan it before retrying.".into());
            }
            // A successful subset may already have filled some of the original gaps.
            let current = self
                .organizer_summary
                .as_ref()
                .ok_or("Scan this collection again before retrying.")?;
            let prefix = choices["prefix"].as_str().ok_or("Missing publication.")?;
            let gaps = &current["missing_by_prefix_year"][prefix];
            if let Some(years) = choices["missing_by_year"].as_object_mut() {
                years.retain(|year, months| {
                    let Some(values) = months.as_array_mut() else {
                        return false;
                    };
                    values.retain(|m| {
                        gaps[year]
                            .as_array()
                            .is_some_and(|available| available.contains(m))
                    });
                    !values.is_empty()
                });
            }
            return self.start_with_options(kind, choices);
        }
        self.sequence += 1;
        self.launch(
            WorkerRequest {
                job_id: format!(
                    "job-{}-{}-{}",
                    reports::now(),
                    std::process::id(),
                    self.sequence
                ),
                job_kind: kind,
                options,
            },
            false,
        )
    }
    fn launch(&mut self, request: WorkerRequest, library: bool) -> Result<(), String> {
        let kind = request.job_kind;
        self.active_scope = reports::scope(&self.settings, library);
        self.active_library = library;
        if self
            .active_request
            .as_ref()
            .is_some_and(|previous| self.history.iter().any(|h| h.id == previous.job_id))
        {
            self.clear_activity();
        }
        self.active_request = Some(request.clone());
        self.first_log = self.job.logs.len();
        self.paused = false;
        let logs = std::mem::take(&mut self.job.logs);
        let errors = std::mem::take(&mut self.job.errors);
        self.job = JobState {
            outcome: JobOutcome::Running,
            message: "Starting the worker…".into(),
            logs,
            errors,
            ..JobState::default()
        };
        self.job_kind = Some(kind);
        self.notice = None;
        self.current_error = None;
        if kind == JobKind::Organize {
            self.organizer_id = None;
            self.organizer_summary = None;
            self.organizer_outcome = JobOutcome::Running;
        }
        let (sender, receiver) = mpsc::channel();
        let launcher = Arc::clone(&self.launcher);
        let data_dir = self.data_dir.clone();
        let notifier = self.notifier.clone();
        match thread::Builder::new()
            .name("trains-worker-launch".into())
            .spawn(move || {
                let result = launcher.start_with_notify(request, data_dir, notifier.clone());
                let _ = sender.send(result);
                notifier.notify();
            }) {
            Ok(_) => self.launching = Some(receiver),
            Err(_) => self.fail("The worker could not be scheduled to start."),
        }
        Ok(())
    }
    fn fail(&mut self, message: &str) {
        self.apply_worker_event(WorkerEvent::Error {
            message: message.into(),
        });
        self.apply_worker_event(WorkerEvent::Completed {
            outcome: JobOutcome::Failed,
            summary: None,
        });
    }
    pub fn poll_worker(&mut self) -> bool {
        let mut changed = false;
        if let Some(receiver) = self.launching.take() {
            match receiver.try_recv() {
                Ok(Ok(worker)) => {
                    self.worker = Some(worker);
                    changed = true;
                }
                Ok(Err(error)) => {
                    self.fail(&error.to_string());
                    changed = true;
                }
                Err(TryRecvError::Disconnected) => {
                    self.fail("The worker stopped during startup.");
                    changed = true;
                }
                Err(TryRecvError::Empty) => self.launching = Some(receiver),
            }
        }
        let (events, finished) = if let Some(worker) = &mut self.worker {
            if self.job.stop_requested {
                let _ = worker.request_cancel();
            }
            let mut events = worker.try_recv();
            let _ = worker.poll_exit();
            events.extend(worker.try_recv());
            (events, worker.is_finished())
        } else {
            (Vec::new(), false)
        };
        for event in events {
            self.apply_worker_event(event);
            changed = true;
        }
        if finished {
            self.worker = None;
            changed = true;
        }
        changed
    }
    pub fn apply_worker_event(&mut self, event: WorkerEvent) {
        match event {
            WorkerEvent::Started => {
                self.job.outcome = JobOutcome::Running;
                if !self.job.stop_requested {
                    self.job.message = "Working…".into();
                }
            }
            WorkerEvent::Log { level, message } => self.add_log(LogEntry {
                level,
                message,
                ..LogEntry::default()
            }),
            WorkerEvent::Error { message } => {
                self.job.message.clone_from(&message);
                self.add_log(LogEntry {
                    level: LogLevel::Error,
                    message,
                    ..LogEntry::default()
                });
            }
            WorkerEvent::Progress {
                done,
                total,
                message,
                per_magazine,
            } => {
                self.job.outcome = JobOutcome::Running;
                if let Some(done) = done {
                    self.job.done = Some(done);
                }
                if let Some(total) = total {
                    self.job.total = Some(total);
                }
                if let Some(progress) = per_magazine {
                    self.job.per_magazine = progress;
                }
                if let Some(message) = message
                    && !self.job.stop_requested
                {
                    self.job.message = message;
                }
            }
            WorkerEvent::Completed {
                mut outcome,
                summary,
            } => {
                // Exit/protocol failures can follow a terminal message. Retain the findings.
                let summary = summary.or_else(|| self.job.summary.clone());
                if summary
                    .as_ref()
                    .and_then(|s| s.get("scan_complete"))
                    .and_then(Value::as_bool)
                    == Some(false)
                    && outcome == JobOutcome::Success
                {
                    outcome = JobOutcome::Failed;
                }
                if self.job_kind == Some(JobKind::Organize) {
                    self.organizer_summary = summary.clone();
                    self.organizer_outcome = outcome;
                }
                self.paused = false;
                if self.job_kind == Some(JobKind::Account) {
                    self.verified = summary.as_ref().and_then(|s| s["verified"].as_bool());
                } else if matches!(
                    self.job_kind,
                    Some(JobKind::Magazines | JobKind::TrackPlans | JobKind::DownloadMissing)
                ) && !self
                    .active_request
                    .as_ref()
                    .is_some_and(|r| r.options["library_scan"] == true)
                {
                    // A download can refresh or invalidate the cookie file.
                    self.verified = summary
                        .as_ref()
                        .filter(|s| s["auth_required"] == true)
                        .map(|_| false);
                }
                if let Some(request) = &self.active_request {
                    let options = &request.options;
                    let folder = options["destination_dir"]
                        .as_str()
                        .or(options["base_dir"].as_str())
                        .unwrap_or_default()
                        .to_owned();
                    let header = Header {
                        id: request.job_id.clone(),
                        at: reports::now(),
                        kind: request.job_kind,
                        outcome,
                        changed_roots: reports::changed_roots(request.job_kind, options, &folder),
                        folder,
                        library: self.active_library,
                        scope: self.active_scope.clone(),
                        catalog: options["catalog_only"] == true,
                    };
                    if let Err(error) = reports::save(
                        &self.data_dir,
                        &header,
                        request,
                        &summary,
                        &self.job.logs[self.first_log..],
                    ) {
                        self.notice = Some(format!(
                            "Run history could not be saved: {error}. Scan again before repairing gaps."
                        ));
                        self.history.insert(0, header);
                        self.restore_scan();
                    } else {
                        self.history.retain(|h| h.id != header.id);
                        self.history.insert(0, header);
                        if matches!(
                            request.job_kind,
                            JobKind::Organize
                                | JobKind::DownloadMissing
                                | JobKind::Magazines
                                | JobKind::TrackPlans
                        ) {
                            self.restore_scan();
                        }
                    }
                }
                self.job.outcome = outcome;
                self.job.summary = summary;
                self.job.stop_requested = false;
                self.job.message = match outcome {
                    JobOutcome::Success if self.job_kind == Some(JobKind::Account) => {
                        "Session verified.".into()
                    }
                    JobOutcome::Success
                        if self
                            .job
                            .summary
                            .as_ref()
                            .is_some_and(|s| s["catalog_only"] == true) =>
                    {
                        "Preview ready. Choose items to download.".into()
                    }
                    JobOutcome::Success
                        if self
                            .job
                            .summary
                            .as_ref()
                            .is_some_and(|s| s["counts"]["saved"].is_number()) =>
                    {
                        let counts = &self.job.summary.as_ref().unwrap()["counts"];
                        format!(
                            "{} saved · {} existing · {} unavailable · {} unresolved",
                            counts["saved"].as_u64().unwrap_or(0),
                            counts["existing"].as_u64().unwrap_or(0),
                            counts["unavailable"].as_u64().unwrap_or(0),
                            counts["unresolved"].as_u64().unwrap_or(0)
                        )
                    }
                    JobOutcome::Success => "Job complete.".into(),
                    JobOutcome::NoResults => "No matching results were found.".into(),
                    JobOutcome::Failed => self.current_error.clone().unwrap_or_else(|| {
                        "The scan did not finish. Review Activity before trying again.".into()
                    }),
                    JobOutcome::Cancelled => {
                        "Stopped safely. Completed files have been kept.".into()
                    }
                    _ => outcome.label().into(),
                };
            }
        }
    }
    fn add_log(&mut self, mut entry: LogEntry) {
        self.log_sequence += 1;
        entry.id = self.log_sequence;
        entry.timestamp_ms = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_millis() as u64;
        if entry.level == LogLevel::Warning {
            self.warning_count += 1;
        }
        if entry.level == LogLevel::Error {
            self.current_error = Some(entry.message.clone());
            self.job.errors.push(entry.clone());
        }
        self.job.logs.push(entry);
    }
    pub fn request_stop(&mut self) {
        if self.can_start_job() || self.job.stop_requested {
            return;
        }
        self.job.stop_requested = true;
        self.job.message = "Stopping at the next safe point…".into();
        if let Some(worker) = &mut self.worker {
            let _ = worker.request_cancel();
        }
    }
    pub fn activity(&self, query: &str, offset: usize, limit: usize) -> ActivityPage {
        self.filtered_activity(query, offset, limit, false)
    }
    pub fn filtered_activity(
        &self,
        query: &str,
        offset: usize,
        limit: usize,
        needs_attention: bool,
    ) -> ActivityPage {
        let query = query.trim().to_lowercase();
        let limit = limit.clamp(1, 200);
        let matching = self
            .job
            .logs
            .iter()
            .rev()
            .filter(|entry| activity_matches(entry, &query, needs_attention));
        ActivityPage {
            total: matching.clone().count(),
            entries: matching.skip(offset).take(limit).cloned().collect(),
        }
    }
    pub fn activity_text(&self, query: &str, needs_attention: bool) -> String {
        let query = query.trim().to_lowercase();
        self.job
            .logs
            .iter()
            .filter(|entry| activity_matches(entry, &query, needs_attention))
            .map(|entry| {
                let seconds = entry.timestamp_ms / 1000;
                let level = match entry.level {
                    LogLevel::Debug => "Detail",
                    LogLevel::Info => "Info",
                    LogLevel::Warning => "Warning",
                    LogLevel::Error => "Error",
                };
                format!(
                    "[{:02}:{:02}:{:02} UTC] {level}: {}",
                    seconds / 3600 % 24,
                    seconds / 60 % 60,
                    seconds % 60,
                    entry.message
                )
            })
            .collect::<Vec<_>>()
            .join("\n\n")
    }
    pub fn clear_activity(&mut self) {
        self.first_log = 0;
        self.job.logs.clear();
        self.job.errors.clear();
        self.warning_count = 0;
    }
    pub fn error_text(&self) -> String {
        self.job
            .errors
            .iter()
            .map(|e| e.message.as_str())
            .collect::<Vec<_>>()
            .join("\n")
    }
    pub fn clear_cache(&mut self) -> Result<String, String> {
        if !self.can_start_job() {
            return Err("Wait for the current job to finish before clearing the cache.".into());
        }
        let _guard = self.lock_data()?;
        let mut count = 0;
        for name in [
            "download_progress.json",
            "special_issues.json",
            "library-index.json",
        ] {
            match fs::remove_file(self.data_dir.join(name)) {
                Ok(()) => count += 1,
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
                Err(_) => return Err(
                    "A cache file could not be removed. Check folder permissions and try again."
                        .into(),
                ),
            }
        }
        let message = if count == 0 {
            "There were no cache files to clear."
        } else {
            "Download cache cleared."
        }
        .to_owned();
        self.notice = Some(message.clone());
        Ok(message)
    }
}

fn activity_matches(entry: &LogEntry, query: &str, needs_attention: bool) -> bool {
    (!needs_attention || matches!(entry.level, LogLevel::Warning | LogLevel::Error))
        && (query.is_empty() || entry.message.to_lowercase().contains(query))
}
