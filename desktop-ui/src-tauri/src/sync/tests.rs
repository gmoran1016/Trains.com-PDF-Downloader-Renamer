use super::*;
use serde_json::json;
use std::{path::PathBuf, sync::mpsc, time::Duration};
use trains_com_downloader::worker::{
    JobKind, UnavailableWorker, WorkerError, WorkerHandle, WorkerLauncher, WorkerRequest,
};

const WEEK: u64 = 7 * 24 * HOUR;

fn configure(data: &Path, launcher: Box<dyn WorkerLauncher>) -> TrainsApp {
    let mut core = TrainsApp::new(data.to_owned(), launcher);
    assert!(Schedule::load(data, core.settings()).is_none());
    core.update_settings(json!({
        "sync_frequency":"weekly",
        "base_dir":data,
        "selected_page":"library",
        "selected_magazines":["Classic Trains"],
        "test_mode":true,
        "headless":false,
        "newest_first":false,
        "include_specials":false
    }))
    .unwrap();
    core
}

#[test]
fn opt_in_and_calendar_math_survive_restarts_and_other_edits() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path();
    let mut core = configure(data, Box::new(UnavailableWorker));
    let first = core.settings().sync_since + WEEK;
    core.update_settings(json!({"dark_mode": true, "sync_frequency":"weekly"}))
        .unwrap();
    let weekly = Schedule::load(data, &Settings::load(data).settings).unwrap();
    assert_eq!(weekly.next_at, first);
    assert!(!weekly.due(first - 1));
    assert!(weekly.due(first));
    assert!(
        core.update_settings(json!({"sync_frequency":"daily"}))
            .is_err()
    );
    assert!(core.update_settings(json!({"sync_since":0})).is_err());
    core.update_settings(json!({"sync_frequency":"monthly"}))
        .unwrap();
    let monthly = Schedule::load(data, &Settings::load(data).settings).unwrap();
    assert!(monthly.next_at > first);
    let stamp = |date: &str| {
        date.parse::<DateTime<chrono::Utc>>()
            .unwrap()
            .timestamp_millis() as u64
    };
    assert_eq!(
        next_check(SyncFrequency::Monthly, stamp("2028-01-31T13:30:00Z")),
        stamp("2028-02-29T13:30:00Z")
    );
    core.update_settings(json!({"sync_frequency":"off"}))
        .unwrap();
    assert!(Schedule::load(data, &Settings::load(data).settings).is_none());
}

#[test]
fn preflight_preserves_missing_destinations_and_retries_without_alert_flooding() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path();
    let mut core = configure(data, Box::new(UnavailableWorker));
    let missing = data.join("disconnected");
    let mut settings = core.settings().clone();
    settings.base_dir = missing.to_string_lossy().into_owned();
    assert!(preflight(&settings).is_err());
    assert!(!missing.exists());
    let settings = core.settings().clone();
    assert_eq!(preflight(&settings), Err(SIGN_IN));
    let mut schedule = Schedule::load(data, &settings).unwrap();
    let first = schedule.next_at;
    assert_eq!(
        schedule
            .check(&mut core, data, first, &settings, preflight(&settings))
            .as_deref(),
        Some(SIGN_IN)
    );
    assert!(core.can_start_job());
    let mut restored = Schedule::load(data, &settings).unwrap();
    assert_eq!(restored.next_at, first + HOUR);
    assert!(
        restored
            .check(
                &mut core,
                data,
                first + HOUR,
                &settings,
                preflight(&settings)
            )
            .is_none()
    );
    assert_eq!(restored.next_at, first + 2 * HOUR);
}

struct Capture(mpsc::Sender<WorkerRequest>);

impl WorkerLauncher for Capture {
    fn start(&self, request: WorkerRequest, _: PathBuf) -> Result<WorkerHandle, WorkerError> {
        self.0.send(request).unwrap();
        Err(WorkerError::Unavailable)
    }
}

#[test]
fn overdue_run_reserves_one_slot_and_keeps_manual_options() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path();
    let (send, receive) = mpsc::channel();
    let mut core = configure(data, Box::new(Capture(send)));
    let settings = core.settings().clone();
    fs::write(&settings.cookies_path, "[]").unwrap();
    let mut schedule = Schedule::load(data, &settings).unwrap();
    let mut stale = schedule.clone();
    let late = schedule.next_at + 3 * WEEK;
    let guard = core.lock_data().unwrap();
    schedule.check(&mut core, data, late, &settings, preflight(&settings));
    assert!(!schedule.running);
    drop(guard);
    schedule.check(&mut core, data, late, &settings, preflight(&settings));
    assert!(schedule.running);
    assert!(!core.can_start_job());
    assert_eq!(schedule.next_at, late + WEEK);
    let request = receive.recv_timeout(Duration::from_secs(5)).unwrap();
    assert_eq!(request.job_kind, JobKind::Magazines);
    assert_eq!(request.options["magazines"], json!(["Classic Trains"]));
    assert_eq!(request.options["base_dir"], json!(data));
    assert_eq!(request.options["cookies_path"], settings.cookies_path);
    for key in ["headless", "new_only", "recent_only", "newest_first"] {
        assert_eq!(request.options[key], true);
    }
    assert_eq!(request.options["test_mode"], false);
    assert_eq!(request.options["include_specials"], false);
    assert!(core.settings().test_mode);
    assert!(!core.settings().headless);
    assert!(!core.settings().newest_first);
    stale.check(&mut core, data, late, &settings, Ok(()));
    assert_eq!(stale.next_at, settings.sync_since + WEEK);
    let mut other = TrainsApp::new(data.to_owned(), Box::new(UnavailableWorker));
    stale.check(&mut other, data, late, &settings, Ok(()));
    assert!(other.can_start_job());
    assert_eq!(stale.next_at, late + WEEK);
}

#[test]
fn a_disabled_schedule_and_changed_paths_supersede_slow_preflight() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path();
    let mut core = configure(data, Box::new(UnavailableWorker));
    let settings = core.settings().clone();
    let mut schedule = Schedule::load(data, &settings).unwrap();
    core.update_settings(json!({"base_dir":data.join("other")}))
        .unwrap();
    schedule.check(&mut core, data, schedule.next_at, &settings, Ok(()));
    assert!(core.can_start_job());
    core.update_settings(json!({"base_dir":data})).unwrap();
    let mut other = TrainsApp::new(data.to_owned(), Box::new(UnavailableWorker));
    other
        .update_settings(json!({"sync_frequency":"off"}))
        .unwrap();
    core.update_settings(json!({"window_width":1000})).unwrap();
    assert!(Schedule::load(data, &Settings::load(data).settings).is_none());
    schedule.check(&mut core, data, schedule.next_at, &settings, Ok(()));
    assert!(core.can_start_job());
}

#[test]
fn one_notification_per_scheduled_completion_and_distinct_session_reminder() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path();
    let core = configure(data, Box::new(UnavailableWorker));
    let mut schedule = Schedule::load(data, core.settings()).unwrap();
    let mut job = JobState {
        outcome: JobOutcome::Success,
        summary: Some(json!({"counts":{"saved":2}})),
        ..JobState::default()
    };
    let now = schedule.next_at;
    assert!(schedule.finish(data, now, &job).is_none());
    schedule.running = true;
    assert!(
        schedule
            .finish(data, now, &job)
            .unwrap()
            .contains("2 new issues")
    );
    assert!(schedule.finish(data, now, &job).is_none());
    job.outcome = JobOutcome::Failed;
    job.summary = Some(json!({"auth_required":true}));
    schedule.running = true;
    assert_eq!(schedule.finish(data, now, &job).as_deref(), Some(SIGN_IN));
    assert_eq!(schedule.next_at, now + HOUR);
    let restored = Schedule::load(data, core.settings()).unwrap();
    assert_eq!(restored.message.as_deref(), Some(SIGN_IN));
    assert!(!restored.running);
}
