use serde_json::json;

#[test]
fn csv_export_quotes_titles_and_keeps_formulas_inert() {
    use trains_com_downloader::reports::inventory_csv;
    let report = json!({"summary":{"refreshed":{"inventory":[{"prefix":"MRR","source":"a,b.pdf","metadata":{"/Title":"=1+1","/Author":"A \"quoted\" name"}}]}}});
    let csv = String::from_utf8(inventory_csv(&report).unwrap()).unwrap();
    assert!(csv.contains("\"a,b.pdf\",\"'=1+1\",\"A \"\"quoted\"\" name\""));
    assert!(inventory_csv(&json!({})).is_err());
}

#[test]
fn metadata_writes_require_an_active_preview_and_gap_changes_are_scoped() {
    use trains_com_downloader::{requests::configured_request, settings::Settings};
    let settings = Settings {
        library_dir: "collection".into(),
        ..Settings::default()
    };
    let start = |summary: &serde_json::Value, options| {
        configured_request(
            JobKind::Organize,
            &settings,
            Some((summary, JobOutcome::Success)),
            "id".into(),
            options,
            true,
        )
    };
    let audit = json!({"mode":"audit","scanned_at":"today","scan_complete":true});
    let apply = json!({"mode":"repair","metadata_preview":"today","metadata_selection":[0]});
    assert!(start(&audit, apply.clone()).is_ok());
    assert!(
        start(
            &json!({"mode":"audit","scanned_at":"yesterday","scan_complete":true}),
            apply
        )
        .is_err()
    );
    let summary =
        json!({"scan_complete":true,"coverage":[{"prefix":"TRN","year":"2024","missing":["May"]}]});
    let change = |month| json!({"mode":"scan","gap_change":{"prefix":"TRN","year":"2024","month":month,"reason":"intentional"}});
    assert!(start(&summary, change("May")).is_ok());
    assert!(start(&summary, change("June")).is_err());
}
use trains_com_downloader::{
    app::{TrainsApp, UnavailableWorker},
    model::JobOutcome,
    worker::{JobKind, WorkerEvent},
};

#[test]
fn library_reports_survive_restart_and_cannot_target_unscanned_gaps() {
    let dir = tempfile::tempdir().unwrap();
    let mut app = TrainsApp::new(dir.path().into(), Box::new(UnavailableWorker));
    app.update_settings(json!({"library_dir":dir.path(),"selected_page":"library"}))
        .unwrap();
    app.start_with_options(JobKind::Organize, json!({"library":true,"mode":"scan"}))
        .unwrap();
    let summary = json!({"mode":"scan","scan_complete":true,"items":[{"source":"sample.pdf"}],"missing_by_prefix_year":{"MRR":{"2020":["January"]},"TRN":{"2020":["June"]}}});
    app.apply_worker_event(WorkerEvent::Completed {
        outcome: JobOutcome::Success,
        summary: Some(summary.clone()),
    });
    let mut restored = TrainsApp::new(dir.path().into(), Box::new(UnavailableWorker));
    let state = restored.snapshot();
    assert!(state.can_download_missing);
    assert_eq!(
        restored.report(&state.history[0].id).unwrap()["summary"],
        summary
    );
    assert!(restored.report("../settings").is_err());
    assert!(
        restored
            .start_with_options(
                JobKind::DownloadMissing,
                json!({"prefix":"MRR","missing_by_year":{"2020":["May"]}})
            )
            .is_err()
    );
    restored
        .update_settings(json!({"library_dir":"elsewhere"}))
        .unwrap();
    assert!(!restored.snapshot().can_download_missing);
}

#[test]
fn source_or_prefix_changes_invalidate_organizer_results() {
    let dir = tempfile::tempdir().unwrap();
    let mut app = TrainsApp::new(dir.path().into(), Box::new(UnavailableWorker));
    app.update_settings(json!({"org_src":"in","org_dst":"out"}))
        .unwrap();
    app.start_job(JobKind::Organize).unwrap();
    app.apply_worker_event(WorkerEvent::Completed {
        outcome: JobOutcome::Success,
        summary: Some(
            json!({"scan_complete":true,"missing_by_prefix_year":{"MRR":{"2020":["May"]}}}),
        ),
    });
    app.update_settings(json!({"org_prefix":"TRN"})).unwrap();
    assert!(app.snapshot().organizer_summary.is_none());
}

#[test]
fn account_forget_refuses_unrelated_json() {
    let dir = tempfile::tempdir().unwrap();
    let mut app = TrainsApp::new(dir.path().into(), Box::new(UnavailableWorker));
    let path = dir.path().join("data.json");
    std::fs::write(&path, "{}").unwrap();
    app.update_settings(json!({"cookies_path":path})).unwrap();
    assert!(app.forget_session().is_err());
    assert!(path.exists());
}

/// Run against both the source worker and the bundled executable in packaging checks.
#[test]
#[ignore = "requires TRAINS_TEST_PYTHON or TRAINSDOWNLOADER_WORKER"]
fn real_worker_scans_and_restores_a_library() {
    use std::{
        ffi::OsString,
        path::PathBuf,
        time::{Duration, Instant},
    };
    use trains_com_downloader::worker::{
        CommandWorkerLauncher, EmbeddedWorkerLauncher, WorkerLauncher,
    };
    let dir = tempfile::tempdir().unwrap();
    let folder = dir.path().join("Archive – 東京");
    std::fs::create_dir(&folder).unwrap();
    let broken = folder.join("MRR-January-2020.pdf");
    std::fs::write(&broken, b"damaged").unwrap();
    let launcher: Box<dyn WorkerLauncher> =
        if let Some(python) = std::env::var_os("TRAINS_TEST_PYTHON") {
            let script = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../worker_main.py");
            Box::new(CommandWorkerLauncher::new(
                python,
                [script.into_os_string(), OsString::from("--stdio")],
            ))
        } else {
            Box::new(EmbeddedWorkerLauncher::default())
        };
    let mut app = TrainsApp::new(dir.path().into(), launcher);
    app.update_settings(json!({"selected_page":"library","library_dir":folder}))
        .unwrap();
    app.start_with_options(
        JobKind::Organize,
        json!({"library":true,"mode":"scan","stamp_metadata":false}),
    )
    .unwrap();
    let deadline = Instant::now() + Duration::from_secs(120);
    while !app.can_start_job() && Instant::now() < deadline {
        app.poll_worker();
        std::thread::sleep(Duration::from_millis(20));
    }
    assert!(app.can_start_job(), "worker did not exit");
    assert_eq!(
        app.job_state().outcome,
        JobOutcome::Success,
        "{:?}",
        app.job_state()
    );
    assert_eq!(std::fs::read(broken).unwrap(), b"damaged");
    let restored = TrainsApp::new(dir.path().into(), Box::new(UnavailableWorker));
    let snapshot = restored.snapshot();
    let report = restored
        .report(snapshot.organizer_id.as_ref().unwrap())
        .unwrap();
    assert_eq!(report["summary"]["mode"], "scan");
    assert_eq!(report["summary"]["corrupt"], 1);
    assert!(report["options"].get("cookies_path").is_none());
}

#[test]
fn clearing_cache_and_forgetting_session_respect_a_busy_data_root() {
    let dir = tempfile::tempdir().unwrap();
    let lock = std::fs::File::create(dir.path().join(".state.lock")).unwrap();
    lock.lock().unwrap();
    let mut app = TrainsApp::new(dir.path().into(), Box::new(UnavailableWorker));
    let progress = dir.path().join("download_progress.json");
    let session = dir.path().join("session_cookies.json");
    std::fs::write(&progress, "{}").unwrap();
    std::fs::write(&session, r#"[{"name":"session","value":"synthetic"}]"#).unwrap();
    assert!(app.clear_cache().is_err());
    assert!(app.forget_session().is_err());
    assert!(progress.exists() && session.exists());
    drop(lock);
    app.clear_cache().unwrap();
    app.forget_session().unwrap();
    assert!(!progress.exists() && !session.exists());
}

#[test]
fn a_new_run_keeps_earlier_errors_only_in_history() {
    let dir = tempfile::tempdir().unwrap();
    let mut app = TrainsApp::new(dir.path().into(), Box::new(UnavailableWorker));
    app.start_job(JobKind::Magazines).unwrap();
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
    while !app.can_start_job() && std::time::Instant::now() < deadline {
        app.poll_worker();
        std::thread::yield_now();
    }
    let id = app.snapshot().history[0].id.clone();
    app.start_job(JobKind::TrackPlans).unwrap();
    assert_eq!(app.snapshot().error_count, 0);
    assert!(
        !app.report(&id).unwrap()["logs"]
            .as_array()
            .unwrap()
            .is_empty()
    );
}

#[test]
fn writes_in_another_workflow_invalidate_overlapping_library_scans() {
    let dir = tempfile::tempdir().unwrap();
    let mut app = TrainsApp::new(dir.path().into(), Box::new(UnavailableWorker));
    app.update_settings(json!({"library_dir":dir.path(),"selected_page":"library"}))
        .unwrap();
    app.start_with_options(JobKind::Organize, json!({"library":true,"mode":"scan"}))
        .unwrap();
    app.apply_worker_event(WorkerEvent::Completed {
        outcome: JobOutcome::Success,
        summary: Some(
            json!({"scan_complete":true,"missing_by_prefix_year":{"MRR":{"2020":["May"]}}}),
        ),
    });
    let mut second = TrainsApp::new(dir.path().into(), Box::new(UnavailableWorker));
    second.update_settings(json!({"selected_page":"organize","org_src":dir.path().join("inbox"),"org_dst":dir.path().join("archive")})).unwrap();
    second.start_job(JobKind::Organize).unwrap();
    second.apply_worker_event(WorkerEvent::Completed {
        outcome: JobOutcome::Cancelled,
        summary: None,
    });
    second
        .update_settings(json!({"selected_page":"library"}))
        .unwrap();
    assert!(second.snapshot().organizer_id.is_none());
    let restored = TrainsApp::new(dir.path().into(), Box::new(UnavailableWorker));
    assert!(!restored.snapshot().can_download_missing);
}

#[test]
fn failed_specials_can_be_retried_after_regular_gaps_are_filled() {
    use trains_com_downloader::{requests::configured_request, settings::Settings};
    let dir = tempfile::tempdir().unwrap();
    let settings = Settings {
        library_dir: dir.path().to_string_lossy().into_owned(),
        ..Settings::default()
    };
    let scan = json!({"scan_complete":true,"missing_by_prefix_year":{"MRR":{"2024":[]}}});
    let choose = |prefix: &str| {
        configured_request(
            JobKind::DownloadMissing,
            &settings,
            Some((&scan, JobOutcome::Success)),
            "retry".into(),
            json!({"prefix":prefix,"include_specials":true,"missing_by_year":{},"selected_urls":["https://www.trains.com/issue/"]}),
            true,
        )
    };
    assert!(choose("TRN").is_err());
    let request = choose("MRR").unwrap();
    assert_eq!(request.options["refresh"]["mode"], "scan");
    assert_eq!(request.options["missing_by_year"], json!({}));
}
