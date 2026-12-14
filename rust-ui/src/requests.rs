//! Workflow validation and protocol mapping, shared by every desktop surface.
use crate::{
    model::JobOutcome,
    settings::Settings,
    worker::{JobKind, WorkerRequest},
};
use serde_json::{Value, json};

pub const PUBLICATIONS: [&str; 5] = [
    "Model Railroader",
    "Trains Magazine",
    "Classic Toy Trains",
    "Classic Trains",
    "Garden Railways",
];
const PREFIXES: [(&str, &str); 5] = [
    ("MRR", "https://www.trains.com/mrr/magazine/"),
    ("TRN", "https://www.trains.com/trn/magazine/"),
    ("CTT", "https://www.trains.com/ctt/magazine/"),
    ("CTR", "https://www.trains.com/ctr/magazine/"),
    ("GRW", "https://www.trains.com/grw/magazine/"),
];

pub fn can_download_missing(summary: &Value, outcome: JobOutcome) -> bool {
    outcome == JobOutcome::Success
        && summary.get("scan_complete").and_then(Value::as_bool) == Some(true)
        && missing_target(summary).is_some()
}

fn missing_target(summary: &Value) -> Option<(&'static str, &'static str, Value)> {
    let map = summary.get("missing_by_prefix_year")?.as_object()?;
    if map.len() != 1 {
        return None;
    }
    let (prefix, years) = map.iter().next()?;
    let (prefix, url) = PREFIXES.iter().find(|(known, _)| *known == prefix)?;
    let missing = years
        .as_object()?
        .iter()
        .filter(|(_, months)| months.as_array().is_some_and(|months| !months.is_empty()))
        .map(|(year, months)| (year.clone(), months.clone()))
        .collect::<serde_json::Map<_, _>>();
    if missing.is_empty() {
        return None;
    }
    Some((*prefix, *url, Value::Object(missing)))
}

pub fn build_request(
    kind: JobKind,
    settings: &Settings,
    organizer: Option<(&Value, JobOutcome)>,
    job_id: String,
) -> Result<WorkerRequest, String> {
    let options = match kind {
        JobKind::Account => json!({"action":"check","cookies_path":settings.cookies_path}),
        JobKind::Magazines => {
            if settings.base_dir.trim().is_empty() {
                return Err("Choose a magazine destination folder.".into());
            }
            if settings.selected_magazines.is_empty()
                || settings
                    .selected_magazines
                    .iter()
                    .any(|name| !PUBLICATIONS.contains(&name.as_str()))
            {
                return Err("Select at least one supported publication.".into());
            }
            json!({"base_dir":settings.base_dir,"magazines":settings.selected_magazines,"headless":settings.headless,"test_mode":settings.test_mode,"cookies_path":settings.cookies_path,"newest_first":settings.newest_first,"include_specials":settings.include_specials})
        }
        JobKind::TrackPlans => {
            if settings.track_plans_dir.trim().is_empty() {
                return Err("Choose a track-plan destination folder.".into());
            }
            json!({"destination_dir":settings.track_plans_dir,"cookies_path":settings.cookies_path})
        }
        JobKind::Organize => {
            if settings.org_src.trim().is_empty() {
                return Err("Choose the source folder containing PDFs.".into());
            }
            if settings.org_dst.trim().is_empty() {
                return Err("Choose an archive destination folder.".into());
            }
            let hint = settings.org_prefix.trim();
            if !hint.is_empty()
                && hint != "Auto-detect"
                && !PREFIXES.iter().any(|(prefix, _)| *prefix == hint)
            {
                return Err("Choose Auto-detect or a supported magazine prefix.".into());
            }
            json!({"source_dir":settings.org_src,"destination_dir":settings.org_dst,"hint_prefix":if hint.is_empty() || hint == "Auto-detect" { Value::Null } else { json!(hint) }})
        }
        JobKind::DownloadMissing => {
            let (summary, outcome) =
                organizer.ok_or("Run an organizer scan before downloading missing issues.")?;
            if !can_download_missing(summary, outcome) {
                return Err("Download Missing requires a complete, successful scan of one supported publication.".into());
            }
            if settings.org_dst.trim().is_empty() {
                return Err("Choose an archive destination folder.".into());
            }
            let (prefix, url, years) =
                missing_target(summary).ok_or("The missing-issue target is ambiguous.")?;
            json!({"prefix":prefix,"archive_url":url,"missing_by_year":years,"destination_dir":settings.org_dst,"cookies_path":settings.cookies_path,"headless":settings.org_headless})
        }
    };
    Ok(WorkerRequest {
        job_id,
        job_kind: kind,
        options,
    })
}

pub fn has_gaps(summary: &Value, outcome: JobOutcome) -> bool {
    outcome == JobOutcome::Success
        && summary["scan_complete"] == true
        && summary["missing_by_prefix_year"]
            .as_object()
            .is_some_and(|map| {
                map.iter().any(|(prefix, years)| {
                    PREFIXES.iter().any(|(p, _)| p == prefix)
                        && years.as_object().is_some_and(|years| {
                            years
                                .values()
                                .any(|m| m.as_array().is_some_and(|m| !m.is_empty()))
                        })
                })
            })
}

/// The UI selects a subset. Archive URLs and destination roots always come from trusted settings.
pub fn configured_request(
    kind: JobKind,
    s: &Settings,
    organizer: Option<(&Value, JobOutcome)>,
    id: String,
    mut choices: Value,
    library: bool,
) -> Result<WorkerRequest, String> {
    let map = choices.as_object_mut().ok_or("Expected job options.")?;
    let allowed: &[&str] = match kind {
        JobKind::Magazines => &[
            "catalog_only",
            "selected_urls",
            "start_year",
            "end_year",
            "recent_only",
            "new_only",
            "max_pages",
        ],
        JobKind::TrackPlans => &["catalog_only", "selected_urls", "full_scan", "library_scan"],
        JobKind::Account => &["action"],
        JobKind::Organize => &[
            "mode",
            "stamp_metadata",
            "force_recheck",
            "start_year",
            "end_year",
            "preview_copy",
            "catalog_prefix",
            "gap_change",
            "metadata_preview",
            "metadata_selection",
        ],
        JobKind::DownloadMissing => &[
            "prefix",
            "missing_by_year",
            "include_specials",
            "selected_urls",
            "max_pages",
        ],
    };
    if map.keys().any(|key| !allowed.contains(&key.as_str())) {
        return Err("Unsupported job option.".into());
    }
    let mut settings = s.clone();
    if kind == JobKind::Organize {
        let mode = map.get("mode").and_then(Value::as_str);
        if !library
            && (matches!(mode, Some("audit" | "repair" | "restore"))
                || map.contains_key("catalog_prefix")
                || map.contains_key("gap_change"))
        {
            return Err("Choose the library folder first.".into());
        }
        if matches!(mode, Some("repair" | "restore")) {
            let (summary, outcome) = organizer.ok_or("Check metadata first.")?;
            if outcome != JobOutcome::Success
                || summary["scan_complete"] != true
                || !matches!(
                    summary["mode"].as_str(),
                    Some("audit" | "repair" | "restore")
                )
                || map.get("metadata_preview") != Some(&summary["scanned_at"])
                || (mode == Some("repair") && summary["mode"] != "audit")
            {
                return Err("Check metadata again before applying changes.".into());
            }
        }
        if let Some(change) = map.get("gap_change") {
            let (summary, outcome) = organizer.ok_or("Scan the library first.")?;
            if outcome != JobOutcome::Success
                || summary["scan_complete"] != true
                || !summary["coverage"].as_array().is_some_and(|rows| {
                    rows.iter().any(|row| {
                        row["prefix"] == change["prefix"]
                            && row["year"] == change["year"]
                            && ["missing", "unavailable", "intentional"].iter().any(|key| {
                                row[*key]
                                    .as_array()
                                    .is_some_and(|months| months.contains(&change["month"]))
                            })
                    })
                })
            {
                return Err("Choose a gap from the current scan.".into());
            }
        }
        if map.contains_key("catalog_prefix") {
            map.insert("cookies_path".into(), json!(s.cookies_path));
        }
    }
    if library {
        settings.org_src = s.library_dir.clone();
        settings.org_dst = s.library_dir.clone();
        settings.org_prefix = "Auto-detect".into();
        if kind == JobKind::Organize
            && !matches!(
                map.get("mode").and_then(Value::as_str),
                Some("scan" | "audit" | "repair" | "restore")
            )
        {
            return Err("Library scans must be read-only.".into());
        }
    }
    let mut request = if kind == JobKind::DownloadMissing {
        let (summary, outcome) = organizer.ok_or("Scan this collection first.")?;
        if outcome != JobOutcome::Success || summary["scan_complete"] != true {
            return Err("Run a complete scan first.".into());
        }
        let gaps = &summary["missing_by_prefix_year"];
        let prefix = map
            .remove("prefix")
            .and_then(|v| v.as_str().map(String::from))
            .or_else(|| missing_target(summary).map(|(p, _, _)| p.to_owned()))
            .ok_or("Choose one publication.")?;
        let years = map
            .remove("missing_by_year")
            .unwrap_or_else(|| gaps[&prefix].clone());
        for (year, months) in years.as_object().ok_or("Choose missing issues.")? {
            let known = gaps[&prefix][year]
                .as_array()
                .ok_or("This year was not scanned.")?;
            if months
                .as_array()
                .is_none_or(|values| values.iter().any(|v| !known.contains(v)))
            {
                return Err("Select only gaps from the current scan.".into());
            }
        }
        let subset =
            json!({"scan_complete":true,"missing_by_prefix_year":{(prefix.clone()):years}});
        let root = std::path::PathBuf::from(&settings.org_dst);
        // Respect existing publication subfolders. An organizer may also use a flat year tree.
        if root.join(&prefix).is_dir()
            || (library && settings.org_dst == settings.base_dir && !root.ends_with(&prefix))
        {
            settings.org_dst = root.join(&prefix).to_string_lossy().into_owned();
        }
        let mut r = if years.as_object().is_some_and(|m| m.is_empty())
            && map.get("include_specials") == Some(&Value::Bool(true))
        {
            let (_, url) = PREFIXES
                .iter()
                .find(|(p, _)| *p == prefix)
                .ok_or("Choose a supported publication.")?;
            if !gaps[&prefix].is_object() || settings.org_dst.trim().is_empty() {
                return Err("Choose a scanned publication and an archive folder.".into());
            }
            WorkerRequest {
                job_id: id,
                job_kind: kind,
                options: json!({"prefix":prefix,"archive_url":url,
                "missing_by_year":{},"destination_dir":settings.org_dst,"cookies_path":settings.cookies_path,
                "headless":settings.org_headless}),
            }
        } else {
            build_request(kind, &settings, Some((&subset, outcome)), id)?
        };
        r.options["refresh"] = json!({"source_dir":root,"destination_dir":root,"hint_prefix":summary.get("hint_prefix").cloned().unwrap_or(Value::Null),"mode":"scan","start_year":summary.get("start_year"),"end_year":summary.get("end_year")});
        r
    } else {
        build_request(kind, &settings, organizer, id)?
    };
    for (key, value) in map.iter() {
        request.options[key] = value.clone();
    }
    Ok(request)
}
