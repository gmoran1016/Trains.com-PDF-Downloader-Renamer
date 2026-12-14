//! One atomic file per run. Only the first line is needed to list history.
use crate::{
    model::{JobOutcome, LogEntry},
    settings::Settings,
    worker::{JobKind, WorkerRequest},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    fs,
    io::{BufRead, BufReader, Write},
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Header {
    pub id: String,
    pub at: u64,
    pub kind: JobKind,
    pub outcome: JobOutcome,
    pub folder: String,
    pub library: bool,
    pub scope: Value,
    pub catalog: bool,
    #[serde(default)]
    pub changed_roots: Vec<String>,
}

pub fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

pub fn scope(s: &Settings, library: bool) -> Value {
    if library {
        json!([s.library_dir])
    } else {
        json!([s.org_src, s.org_dst, s.org_prefix])
    }
}

pub fn compact(summary: &Value) -> Value {
    let mut result = json!({});
    if let Some(map) = summary.as_object() {
        for (key, value) in map {
            if !matches!(
                key.as_str(),
                "items" | "inventory" | "coverage" | "report" | "refreshed" | "changes"
            ) {
                result[key] = value.clone();
            }
        }
    }
    result
}

pub fn list(dir: &Path) -> Vec<Header> {
    let mut entries = vec![];
    if let Ok(files) = fs::read_dir(dir.join("runs")) {
        for file in files.flatten() {
            if file.path().extension().and_then(|v| v.to_str()) != Some("jsonl") {
                continue;
            }
            let Ok(input) = fs::File::open(file.path()) else {
                continue;
            };
            let Some(Ok(line)) = BufReader::new(input).lines().next() else {
                continue;
            };
            if let Ok(header) = serde_json::from_str::<Header>(&line)
                && file.file_name().to_str() == Some(&format!("{}.jsonl", header.id))
            {
                entries.push(header);
            }
        }
    }
    entries.sort_by_key(|e| std::cmp::Reverse(e.at));
    entries
}

pub fn read(dir: &Path, id: &str) -> Result<Value, String> {
    if id.is_empty() || !id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-') {
        return Err("Invalid report identifier.".into());
    }
    let file = fs::File::open(dir.join("runs").join(format!("{id}.jsonl")))
        .map_err(|_| "This report is unavailable.")?;
    let mut reader = BufReader::new(file);
    let mut line = String::new();
    reader
        .read_line(&mut line)
        .map_err(|_| "Cannot read the report header.")?;
    serde_json::from_reader(reader).map_err(|_| "Cannot read this report.".into())
}

/// UTF-8 BOM and CRLF keep titles legible when opening the inventory in Excel.
pub fn inventory_csv(report: &Value) -> Result<Vec<u8>, String> {
    let summary = &report["summary"];
    let rows = summary["refreshed"]["inventory"]
        .as_array()
        .or_else(|| summary["inventory"].as_array())
        .ok_or("Choose a completed library report.")?;
    let mut output = String::from(
        "\u{feff}Publication,Year,Month,Status,File,Title,Author,Creation date,SHA-256,Identical to,Details\r\n",
    );
    for item in rows {
        let metadata = &item["metadata"];
        let fields = [
            &item["prefix"],
            &item["year"],
            &item["month"],
            &item["status"],
            &item["source"],
            &metadata["/Title"],
            &metadata["/Author"],
            &metadata["/CreationDate"],
            &item["sha256"],
            &item["duplicate_of"],
            &item["detail"],
        ];
        for (i, field) in fields.iter().enumerate() {
            if i > 0 {
                output.push(',');
            }
            let value = field.as_str().unwrap_or_default();
            output.push('"');
            // PDF metadata is untrusted spreadsheet input.
            if value.trim_start().starts_with(['=', '+', '-', '@'])
                || value.starts_with(['\t', '\r', '\n'])
            {
                output.push('\'');
            }
            output.push_str(&value.replace('"', "\"\""));
            output.push('"');
        }
        output.push_str("\r\n");
    }
    Ok(output.into_bytes())
}

pub fn save(
    dir: &Path,
    header: &Header,
    request: &WorkerRequest,
    summary: &Option<Value>,
    logs: &[LogEntry],
) -> std::io::Result<()> {
    let folder = dir.join("runs");
    fs::create_dir_all(&folder)?;
    let mut output = tempfile::NamedTempFile::new_in(&folder)?;
    serde_json::to_writer(&mut output, header)?;
    writeln!(output)?;
    let mut options = request.options.clone();
    if let Some(map) = options.as_object_mut() {
        map.remove("cookies_path");
    }
    #[derive(Serialize)]
    struct Record<'a> {
        header: &'a Header,
        options: Value,
        summary: &'a Option<Value>,
        logs: &'a [LogEntry],
    }
    serde_json::to_writer(
        &mut output,
        &Record {
            header,
            options,
            summary,
            logs,
        },
    )?;
    writeln!(output)?;
    output.as_file().sync_all()?;
    output.persist(folder.join(format!("{}.jsonl", header.id)))?;
    Ok(())
}

pub fn changed_roots(kind: JobKind, options: &Value, folder: &str) -> Vec<String> {
    if options["catalog_only"] == true
        || options["library_scan"] == true
        || kind == JobKind::Account
        || (kind == JobKind::Organize
            && matches!(options["mode"].as_str(), Some("scan" | "preview" | "audit")))
    {
        return vec![];
    }
    let mut roots = vec![folder.to_owned()];
    if kind == JobKind::Organize
        && options["mode"] != "copy"
        && let Some(source) = options["source_dir"].as_str()
    {
        roots.push(source.to_owned());
    }
    roots
}

pub fn overlaps(a: &str, b: &str) -> bool {
    if a.is_empty() || b.is_empty() {
        return false;
    }
    fn normalized(s: &str) -> std::path::PathBuf {
        let absolute = std::path::absolute(s).unwrap_or_else(|_| Path::new(s).to_owned());
        // Canonicalize the existing ancestor even when a job never created its destination.
        let path = absolute
            .ancestors()
            .find_map(|parent| {
                Some(
                    fs::canonicalize(parent)
                        .ok()?
                        .join(absolute.strip_prefix(parent).ok()?),
                )
            })
            .unwrap_or(absolute);
        #[cfg(windows)]
        let path = std::path::PathBuf::from(path.to_string_lossy().to_lowercase());
        path
    }
    let (a, b) = (normalized(a), normalized(b));
    a.starts_with(&b) || b.starts_with(a)
}
