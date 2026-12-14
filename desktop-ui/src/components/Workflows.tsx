import { useEffect, useState } from "react";
import { desktopInvoke, errorMessage } from "../desktop";
import { Coverage, ReportActions, RunDetails, useReport } from "./Reports";
import { MetadataPanel } from "./MetadataPanel";
import { PlanLibrary } from "./PlanLibrary";
import { Health } from "./LibraryHealth";
import { Button, CheckField, PathField, Section } from "./controls";
import type {
  Options,
  Start,
  OrganizerSummary,
  Settings,
  Snapshot,
  WorkArea,
} from "../types";
const publications = [
  ["Model Railroader", "MRR", "Monthly"],
  ["Trains Magazine", "TRN", "Monthly"],
  ["Classic Toy Trains", "CTT", "Varies by year"],
  ["Classic Trains", "CTR", "Quarterly"],
  ["Garden Railways", "GRW", "Seasonal / archived"],
];
export const headings: Record<WorkArea, [string, string]> = {
  library: [
    "Magazine library",
    "Check your archive, inspect individual PDFs and choose gaps to fill. Scanning leaves your files unchanged.",
  ],
  magazines: [
    "Magazine archive",
    "Download publications into your local collection.",
  ],
  "track-plans": [
    "Track plans",
    "Download PDFs from the Model Railroader Track Plan Database.",
  ],
  organize: [
    "PDF organizer",
    "Sort PDFs, review coverage, and find missing issues.",
  ],
};
interface Props {
  options: Options;
  setOptions: (changes: Partial<Options>) => void;
  start: Start;
  area: WorkArea;
  settings: Settings;
  state: Snapshot;
  patch: (changes: Partial<Settings>) => Promise<void>;
  draft: (changes: Partial<Settings>) => void;
  onError: (message: string) => void;
}
export function Workflows({
  options: o,
  setOptions,
  start,
  area,
  settings: s,
  state,
  patch,
  draft,
  onError,
}: Props) {
  const path = (
    field:
      "library_dir" | "base_dir" | "track_plans_dir" | "org_src" | "org_dst",
    label: string,
  ) => (
    <PathField
      key={field}
      label={label}
      field={field}
      value={s[field]}
      disabled={state.busy}
      onChange={(value) => draft({ [field]: value })}
      onCommit={(value) => patch({ [field]: value })}
      onError={onError}
    />
  );
  const check = (
    key:
      | "newest_first"
      | "include_specials"
      | "test_mode"
      | "headless"
      | "org_headless",
    label: string,
  ) => (
    <CheckField
      key={key}
      label={label}
      checked={s[key]}
      disabled={state.busy}
      onChange={(checked) => void patch({ [key]: checked }).catch(() => {})}
    />
  );
  const library = area === "library";
  const [catalog, publication] = useState("MRR");
  const folder = library
    ? s.library_dir
    : area === "magazines"
      ? s.base_dir
      : area === "track-plans"
        ? s.track_plans_dir
        : s.org_dst;
  const [ready, setReady] = useState<{
    chrome: boolean;
    writable: boolean;
    available?: boolean;
  } | null>(null);
  useEffect(() => {
    let live = true;
    setReady(null);
    if (!folder.trim()) return;
    const checkFolder = () =>
      void desktopInvoke<{ chrome: boolean; writable: boolean }>("readiness", {
        folder,
        readOnly: library,
      })
        .then((v) => {
          if (live) setReady(v);
        })
        .catch(() => {});
    const timer = setTimeout(checkFolder, 350);
    const monitor = library
      ? window.setInterval(checkFolder, 60000)
      : undefined;
    window.addEventListener("focus", checkFolder);
    return () => {
      live = false;
      clearTimeout(timer);
      clearInterval(monitor);
      window.removeEventListener("focus", checkFolder);
    };
  }, [folder, library, area]);
  const latest = state.history?.find(
    (h) =>
      (h.kind === area && !h.library) ||
      ((area === "organize" || library) &&
        h.kind === "download-missing" &&
        h.library === library &&
        h.id === state.organizer_id),
  );
  const { report: run, error: runError } = useReport(
    latest?.kind === "organize" ? null : latest?.id,
  );
  const { report: scan, error: scanError } = useReport(
    library || area === "organize" ? state.organizer_id : null,
  );
  const summary =
    scan?.summary?.refreshed || scan?.summary || state.organizer_summary;
  const result = run?.options?.library_scan ? null : run ? (
    <details
      className="last-run"
      key={run.header.id}
      open={state.history?.[0]?.id === run.header.id}
    >
      <summary>
        Last {run.header.catalog ? "preview" : "run"} · {run.header.outcome} ·{" "}
        {new Date(run.header.at).toLocaleString()}
      </summary>
      <RunDetails report={run} busy={state.busy} />
    </details>
  ) : runError ? (
    <p role="alert">{runError}</p>
  ) : null;
  const years = (
    <div className="year-range">
      {(["from", "to"] as const).map((k) => (
        <label key={k}>
          {k === "from" ? "From year" : "To year"}
          <input
            type="number"
            min={1800}
            max={2200}
            placeholder="Any"
            value={o[k]}
            disabled={state.busy}
            onChange={(e) => setOptions({ [k]: e.target.value })}
          />
        </label>
      ))}
    </div>
  );
  const toggle = (
    k: keyof Pick<Options, "full" | "recent" | "fresh" | "stamp" | "copy">,
    label: string,
  ) => (
    <CheckField
      label={label}
      checked={o[k]}
      disabled={state.busy}
      onChange={(checked) => setOptions({ [k]: checked })}
    />
  );
  const location = (
    <div className="report-tools">
      {ready?.available === false && (
        <p role="alert" className="inline-warning">
          Folder unavailable. Check the path and reconnect the drive or network
          share before continuing.
        </p>
      )}
      <Button
        variant="quiet"
        disabled={!folder}
        onClick={() =>
          void desktopInvoke("open_local", { path: folder }).catch((e) =>
            onError(errorMessage(e)),
          )
        }
      >
        Open folder
      </Button>
      {ready && folder && !library && (
        <span className="field-note">
          {ready.writable
            ? "Destination writable"
            : "Check destination permissions"}
        </span>
      )}
      {ready && (area === "magazines" || area === "track-plans") && (
        <span className="field-note">
          {ready.chrome
            ? "Chrome detected"
            : "Chrome not found in standard locations"}{" "}
          ·{" "}
          {state.verified
            ? "Session verified"
            : state.verified === false
              ? "Sign in again through Settings"
              : state.cookie_file_exists
                ? "Session saved"
                : "Sign in through Settings or visible Chrome"}
        </span>
      )}
    </div>
  );
  if (area === "magazines")
    return (
      <>
        {result}
        <Section
          title="Publications"
          actions={
            <>
              <Button
                variant="quiet"
                disabled={state.busy}
                onClick={() =>
                  void patch({
                    selected_magazines: publications.map(([name]) => name),
                  }).catch(() => {})
                }
              >
                Select all
              </Button>
              <Button
                variant="quiet"
                disabled={state.busy}
                onClick={() =>
                  void patch({ selected_magazines: [] }).catch(() => {})
                }
              >
                Clear all
              </Button>
            </>
          }
        >
          <div className="publication-list">
            {publications.map(([name, prefix, schedule]) => (
              <label key={name} className="publication-row">
                <input
                  type="checkbox"
                  checked={s.selected_magazines.includes(name)}
                  disabled={state.busy}
                  onChange={(event) =>
                    void patch({
                      selected_magazines: event.target.checked
                        ? [...s.selected_magazines, name]
                        : s.selected_magazines.filter(
                            (value) => value !== name,
                          ),
                    }).catch(() => {})
                  }
                />
                <span className="publication-name">
                  {name}
                  <span className="publication-schedule">{schedule}</span>
                </span>
                <span className="publication-prefix">{prefix}</span>
              </label>
            ))}
          </div>
        </Section>
        <Section title="Destination">
          {path("base_dir", "Magazine save folder")}
          {location}
          <p className="field-note">
            Existing PDFs are checked before downloads resume.
          </p>
        </Section>
        <Section title="Download options">
          {years}
          {toggle("recent", "Latest 12 dated issues per publication")}
          {toggle("fresh", "Only newly discovered issues")}
          <p className="field-note">
            Leave years blank for all dates. Preview the list to choose
            individual issues. The three-page limit also applies to real
            downloads.
          </p>
          <div className="options-grid">
            {check("newest_first", "Newest issues first")}
            {check("include_specials", "Include special issues")}
            {check("test_mode", "First 3 archive pages")}
            <p className="field-note">
              This limits discovery per publication. Download still saves real
              PDFs.
            </p>
            {check("headless", "Keep magazine browser hidden")}
          </div>
        </Section>
      </>
    );
  if (area === "track-plans")
    return (
      <>
        {result}
        <Section title="Destination">
          {path("track_plans_dir", "Track-plan save folder")}
          {location}
          {toggle("full", "Recheck all plan pages")}
          <p className="field-note">
            Original filenames are kept. Plans already in this folder are
            skipped.
          </p>
        </Section>
        <PlanLibrary
          report={run}
          start={start}
          folder={folder}
          busy={state.busy}
        />
        <Section title="Source">
          <p className="source-name">Model Railroader Track Plan Database</p>
          <p className="muted">
            The app scans the database and downloads the available plan PDFs
            using your shared account access.
          </p>
        </Section>
      </>
    );
  const sameScope = library
    ? s.library_dir === state.settings.library_dir
    : s.org_src === state.settings.org_src &&
      s.org_dst === state.settings.org_dst &&
      s.org_prefix === state.settings.org_prefix;
  const findings =
    summary &&
    sameScope &&
    !["audit", "repair", "restore"].includes(summary.mode || "") ? (
      <div className="findings" key={state.organizer_id || "scan"}>
        <OrganizerResults
          summary={summary}
          verified={["success", "no-results"].includes(state.organizer_outcome)}
        />
        {state.organizer_id && (
          <ReportActions
            id={state.organizer_id}
            folder={summary.dest_dir}
            inventory={!!summary.inventory}
          />
        )}
        {library && <Health summary={summary} />}
        {summary.mode === "preview" && scan && (
          <p
            className={
              o.copy !== !!scan.options.preview_copy ||
              o.stamp !== !!scan.options.stamp_metadata
                ? "inline-warning"
                : "field-note"
            }
          >
            Preview settings · {scan.options.preview_copy ? "Copy" : "Move"} ·{" "}
            {scan.options.stamp_metadata ? "Update metadata" : "Keep metadata"}.{" "}
            {o.copy !== !!scan.options.preview_copy ||
            o.stamp !== !!scan.options.stamp_metadata
              ? "Settings have changed. Preview again to review the new actions."
              : "Organize checks files again and uses the current settings."}
          </p>
        )}
        <Coverage
          library={library}
          summary={summary}
          id={state.organizer_id || undefined}
          canRepair={state.can_download_missing}
          busy={state.busy}
          start={start}
        />
      </div>
    ) : null;
  const scanOptions = (
    <>
      {years}
      {toggle("full", "Recheck every PDF and rebuild cached verification")}
      {check("org_headless", "Hide browser for missing-issue downloads")}
    </>
  );
  if (library)
    return (
      <>
        {result}
        <Section title="Collection folder">
          {path("library_dir", "Library folder")}
          {location}
          <details className="report-details">
            <summary>Coverage range and verification</summary>
            {scanOptions}
          </details>
          <details className="report-details">
            <summary>Compare with the online catalog</summary>
            <p className="field-note">
              Use Chrome and your saved session to refresh one publication.
              Future scans of this folder include the catalog years. Set a year
              range above to limit coverage. Comparing does not download PDFs.
            </p>
            <div className="report-tools">
              <select
                aria-label="Catalog publication"
                value={catalog}
                disabled={state.busy}
                onChange={(e) => publication(e.target.value)}
              >
                {publications.map(([name, prefix]) => (
                  <option key={prefix} value={prefix}>
                    {name}
                  </option>
                ))}
              </select>
              <Button
                disabled={
                  state.busy ||
                  !folder.trim() ||
                  !!(o.from && o.to && +o.from > +o.to)
                }
                onClick={() =>
                  start("organize", {
                    mode: "scan",
                    library: true,
                    catalog_prefix: catalog,
                    start_year: o.from ? Number(o.from) : null,
                    end_year: o.to ? Number(o.to) : null,
                    force_recheck: o.full,
                  })
                }
              >
                Compare catalog
              </Button>
            </div>
          </details>
        </Section>
        <MetadataPanel
          summary={sameScope ? summary : null}
          start={start}
          busy={state.busy}
          folder={folder}
          id={state.organizer_id}
        />
        {scanError && <p role="alert">{scanError}</p>}
        {findings || (
          <p className="empty-summary">
            Scan a folder to see coverage by publication and year. The latest
            matching report will appear here when you return.
          </p>
        )}
      </>
    );
  return (
    <>
      {result}
      {scanError && <p role="alert">{scanError}</p>}
      {findings && (
        <details open className="last-run" key={state.organizer_id}>
          <summary>Latest organizer findings</summary>
          {findings}
        </details>
      )}
      <Section title="Folders">
        <div className="folder-fields">
          {path("org_src", "Source folder")}
          {path("org_dst", "Archive destination")}
          {location}
        </div>
        <div className="field prefix-field">
          <label htmlFor="org_prefix">Magazine prefix</label>
          <select
            id="org_prefix"
            value={s.org_prefix}
            disabled={state.busy}
            onChange={(event) =>
              void patch({ org_prefix: event.target.value }).catch(() => {})
            }
          >
            {["Auto-detect", "MRR", "TRN", "CTT", "CTR", "GRW"].map(
              (prefix) => (
                <option key={prefix}>{prefix}</option>
              ),
            )}
          </select>
          <p className="field-note">
            Use Auto-detect unless filenames need a hint.
          </p>
        </div>
      </Section>
      <Section title="File changes">
        {toggle("copy", "Copy files and keep originals")}
        {toggle("stamp", "Update PDF metadata")}
        <p className="field-note">
          Organize PDFs{" "}
          {o.copy
            ? "copies files to the archive"
            : "moves files into year folders"}
          {o.stamp ? " and updates metadata" : ""}. Preview changes first to
          inspect paths and conflicts. A move journal records file locations.
          Keep backups of original metadata.
        </p>
        <details className="report-details">
          <summary>Coverage range and verification</summary>
          {scanOptions}
          <p className="field-note">
            The year range limits coverage reporting. Organization processes the
            entire source folder.
          </p>
        </details>
      </Section>
    </>
  );
}
function OrganizerResults({
  summary: s,
  verified,
}: {
  summary: OrganizerSummary;
  verified: boolean;
}) {
  const complete = s.scan_complete && verified;
  const metrics: [keyof OrganizerSummary, string][] = [
    ["scanned", "Scanned"],
    ["copied", "Copied"],
    ["duplicates", "Identical copies"],
    ["ambiguous", "Ambiguous"],
    ["moved", "Moved"],
    ["already_correct", "Already correct"],
    ["unrecognized", "Unrecognized"],
    ["corrupt", "Corrupt"],
    ["conflicts", "Conflicts"],
    ["metadata_stamped", "Metadata updated"],
  ];
  const report = Array.isArray(s.report)
    ? s.report.filter((line) => typeof line === "string")
    : [];
  const gaps = Object.entries(s.missing_by_prefix_year || {}).flatMap(
    ([prefix, years]) =>
      Object.entries(years).flatMap(([year, months]) =>
        Array.isArray(months) && months.length
          ? [{ prefix, year, months }]
          : [],
      ),
  );
  return (
    <Section
      title="Scan results"
      actions={
        <span className={`scan-state ${complete ? "complete" : "incomplete"}`}>
          {complete ? "Complete scan" : "Incomplete scan"}
        </span>
      }
    >
      <p>
        {s.mode === "preview"
          ? "Preview only. No collection files changed."
          : s.mode === "scan"
            ? "Read-only inventory."
            : ""}
      </p>
      <p className="field-note">
        {s.dest_dir} {s.scanned_at && new Date(s.scanned_at).toLocaleString()}
      </p>
      {!complete && (
        <p className="inline-warning">
          These are partial findings. Run a complete scan before downloading
          missing issues.
        </p>
      )}
      <dl className="summary-counts">
        {metrics
          .filter(
            ([key]) =>
              s.mode !== "scan" ||
              ["scanned", "duplicates", "ambiguous", "corrupt"].includes(key),
          )
          .map(([key, label]) => (
            <div key={key}>
              <dt>{label}</dt>
              <dd>{typeof s[key] === "number" ? String(s[key]) : "0"}</dd>
            </div>
          ))}
      </dl>
      {!s.coverage && gaps.length > 0 && (
        <div className="coverage-index">
          <h3>Missing issues</h3>
          {gaps.map(({ prefix, year, months }) => (
            <div className="coverage-row" key={prefix + year}>
              <strong>
                {prefix} <span>{year}</span>
              </strong>
              <span>{months.join(", ")}</span>
            </div>
          ))}
        </div>
      )}
      {report.length > 0 && (
        <details className="report-details">
          <summary>
            Full coverage report <span>{report.length} lines</span>
          </summary>
          <div>
            {report.map((line, index) => (
              <p key={index}>{line}</p>
            ))}
          </div>
        </details>
      )}
    </Section>
  );
}
export function WorkflowAction({
  area,
  settings: s,
  state,
  start,
  options: o,
}: Pick<Props, "area" | "settings" | "state" | "start" | "options">) {
  const magazine = area === "magazines",
    track = area === "track-plans",
    library = area === "library";
  const years = {
    start_year: o.from ? Number(o.from) : null,
    end_year: o.to ? Number(o.to) : null,
  };
  const invalid =
    !track &&
    ([o.from, o.to].some(
      (v) => v !== "" && (!Number.isInteger(+v) || +v < 1800 || +v > 2200),
    ) ||
      !!(o.from && o.to && +o.from > +o.to));
  const ready = magazine
    ? s.selected_magazines.length && s.base_dir.trim()
    : track
      ? s.track_plans_dir.trim()
      : library
        ? s.library_dir.trim()
        : s.org_src.trim() && s.org_dst.trim();
  const disabled = state.busy || !ready || invalid;
  const run = (preview: boolean) => {
    if (magazine)
      start("magazines", {
        ...years,
        recent_only: o.recent,
        new_only: o.fresh,
        catalog_only: preview,
      });
    else if (track)
      start("track-plans", { full_scan: o.full, catalog_only: preview });
    else
      start("organize", {
        ...years,
        library,
        mode: library ? "scan" : preview ? "preview" : o.copy ? "copy" : "move",
        preview_copy: o.copy,
        stamp_metadata: o.stamp && !library,
        force_recheck: o.full,
      });
  };
  const hint = invalid
    ? "Use years from 1800 to 2200 in order."
    : !ready
      ? magazine
        ? "Select publications and a destination."
        : "Choose the required folders."
      : magazine
        ? [
            s.selected_magazines.length + " selected",
            s.include_specials ? "with specials" : "regular only",
            o.from || o.to
              ? (o.from || "earliest") + "–" + (o.to || "latest")
              : "",
            o.recent ? "latest 12" : "",
            o.fresh ? "new only" : "",
            s.test_mode ? "first 3 pages" : "",
          ]
            .filter(Boolean)
            .join(" · ")
        : track
          ? o.full
            ? "Full recheck"
            : "Reuse verified plans"
          : library
            ? "Read-only"
            : (o.copy ? "Copy" : "Move") +
              (o.stamp ? " and update metadata" : " without metadata changes");
  return (
    <footer className="workflow-actions">
      <div className="primary-actions">
        <Button
          data-layout-critical
          variant="primary"
          disabled={!!disabled}
          onClick={() => run(false)}
        >
          {magazine
            ? "Download selected magazines"
            : track
              ? "Download all track plans"
              : library
                ? "Scan library"
                : "Organize PDFs"}
        </Button>
        {!library && (
          <Button disabled={!!disabled} onClick={() => run(true)}>
            {magazine
              ? "Preview issues"
              : track
                ? "Choose plans"
                : "Preview changes"}
          </Button>
        )}
      </div>
      <span className="action-hint">{hint}</span>
    </footer>
  );
}
