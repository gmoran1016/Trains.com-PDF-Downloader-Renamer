import { useEffect, useMemo, useState } from "react";
import { desktopInvoke, errorMessage } from "../desktop";
import type { Item, OrganizerSummary, Report, Run, Start } from "../types";
import { Button, CheckField, Modal, Section } from "./controls";
import { IssueCalendar } from "./LibraryHealth";
import { PlanResults } from "./PlanLibrary";

export function useReport(id?: string | null) {
  const [value, set] = useState<Report | null>(null);
  const [error, fail] = useState("");
  useEffect(() => {
    let live = true;
    fail("");
    set(null);
    if (id)
      void desktopInvoke<Report>("get_report", { id })
        .then((v) => {
          if (live) set(v);
        })
        .catch((e) => {
          if (live) fail(errorMessage(e));
        });
    return () => {
      live = false;
    };
  }, [id]);
  return { report: value?.header.id === id ? value : null, error };
}

function Expand({
  label,
  children,
}: {
  label: React.ReactNode;
  children: () => React.ReactNode;
}) {
  const [open, set] = useState(false);
  return (
    <details className="year-row" onToggle={(e) => set(e.currentTarget.open)}>
      <summary>{label}</summary>
      {open && children()}
    </details>
  );
}
function FileList({
  items,
  id,
  select,
  selected,
}: {
  items: Item[];
  id?: string;
  select?: (urls: string[]) => void;
  selected?: string[];
}) {
  const [query, search] = useState("");
  const [page, go] = useState(0);
  const [error, fail] = useState("");
  const [status, filter] = useState("");
  const matches = useMemo(
    () =>
      items.filter(
        (i) =>
          (!status || i.status === status) &&
          [
            i.title,
            i.source,
            i.destination,
            i.path,
            i.publication,
            i.prefix,
            i.year,
            i.month,
            i.detail,
          ]
            .join(" ")
            .toLowerCase()
            .includes(query.trim().toLowerCase()),
      ),
    [items, query, status],
  );
  const start = Math.min(
    page * 50,
    Math.max(0, Math.ceil(matches.length / 50) - 1) * 50,
  );
  const choices = new Set(selected);
  if (!items.length)
    return <p className="field-note">No files in this report.</p>;
  return (
    <div className="file-list">
      <div className="report-tools">
        <input
          aria-label="Search report"
          placeholder="Search titles, years or paths"
          value={query}
          onChange={(e) => {
            search(e.target.value);
            go(0);
          }}
        />
        <select
          aria-label="Filter by result"
          value={status}
          onChange={(e) => {
            filter(e.target.value);
            go(0);
          }}
        >
          <option value="">All results</option>
          {Array.from(new Set(items.map((i) => i.status))).map((s) => (
            <option key={s}>{s}</option>
          ))}
        </select>
        {select && (
          <>
            <Button
              onClick={() =>
                select(
                  Array.from(
                    new Set([
                      ...choices,
                      ...matches.flatMap((i) => (i.url ? [i.url] : [])),
                    ]),
                  ),
                )
              }
            >
              Select matches
            </Button>
            <Button onClick={() => select([])}>Clear selection</Button>
          </>
        )}
      </div>
      {error && <p role="alert">{error}</p>}
      <p className="field-note">
        {matches.length} matching ·{" "}
        {select ? choices.size + " selected" : items.length + " total"}
      </p>
      {matches.slice(start, start + 50).map((i, k) => {
        const file = i.path || i.destination || i.source;
        const label = i.title || i.source || i.url || "Issue";
        return (
          <article className="file-row" key={k}>
            <div>
              {select && i.url ? (
                <CheckField
                  label={label}
                  checked={choices.has(i.url)}
                  onChange={(checked) => {
                    if (checked) choices.add(i.url!);
                    else choices.delete(i.url!);
                    select([...choices]);
                  }}
                />
              ) : (
                <strong>{label}</strong>
              )}
              <span className="result-status">
                {[
                  i.publication || i.prefix,
                  i.status,
                  i.conflict ? "conflict" : "",
                  i.special ? "special" : "",
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
              {file && file !== label && <p>{file}</p>}
              {typeof i.metadata === "string" ? (
                <p>{i.metadata}</p>
              ) : (
                i.metadata &&
                Object.keys(i.metadata).length > 0 && (
                  <details>
                    <summary>PDF metadata</summary>
                    {Object.entries(i.metadata).map(([key, value]) => (
                      <p key={key}>
                        {key.replace(/^\//, "")} · {String(value)}
                      </p>
                    ))}
                  </details>
                )
              )}
              {i.detail && <p>{i.detail}</p>}
              {i.duplicate_of && <p>Identical to {i.duplicate_of}</p>}
            </div>
            {id && file && (
              <Button
                variant="quiet"
                onClick={() =>
                  void desktopInvoke("open_local", {
                    path:
                      i.status.startsWith("planned") ||
                      i.status.includes("preview")
                        ? i.source
                        : file,
                    id,
                  }).catch((e) => fail(errorMessage(e)))
                }
              >
                Open PDF
              </Button>
            )}
          </article>
        );
      })}
      {matches.length > 50 && (
        <div className="report-tools">
          <Button disabled={!start} onClick={() => go(start / 50 - 1)}>
            Previous
          </Button>
          {start + 1}–{Math.min(start + 50, matches.length)}
          <Button
            disabled={start + 50 >= matches.length}
            onClick={() => go(start / 50 + 1)}
          >
            Next
          </Button>
        </div>
      )}
    </div>
  );
}

export function Coverage({
  library,
  summary: s,
  id,
  canRepair,
  busy,
  start,
}: {
  summary: OrganizerSummary;
  library?: boolean;
  id?: string;
  canRepair: boolean;
  busy: boolean;
  start: Start;
}) {
  const groups = s.missing_by_prefix_year || {};
  const prefixes = Object.keys(groups).filter((p) =>
    Object.values(groups[p]).some((m) => m.length),
  );
  const [choice, choose] = useState("");
  const prefix = prefixes.includes(choice) ? choice : prefixes[0];
  const [omit, exclude] = useState<string[]>([]);
  const [special, specials] = useState(false);
  const targets = Object.fromEntries(
    Object.entries(groups[prefix] || {})
      .map(([y, months]) => [y, months.filter((m) => !omit.includes(y + m))])
      .filter(([, m]) => m.length),
  );
  const rows = s.coverage || [];
  const inventory = s.inventory || s.items || [];
  const titles = Array.from(
    new Set([
      ...rows.map((r) => r.prefix),
      ...inventory.map((i) => i.prefix).filter((p): p is string => !!p),
    ]),
  );
  return (
    <>
      {s.items && s.mode !== "scan" && (
        <Section
          title={s.mode === "preview" ? "Proposed changes" : "File results"}
        >
          <FileList items={s.items} id={id} />
        </Section>
      )}
      {titles.length > 0 && (
        <Section title="Collection by publication">
          <div className="coverage-table">
            <table>
              <thead>
                <tr>
                  <th>Publication</th>
                  <th>Owned</th>
                  <th>Missing</th>
                  <th>Corrupt</th>
                  <th>Coverage</th>
                </tr>
              </thead>
              <tbody>
                {titles.map((p) => {
                  const years = rows.filter((r) => r.prefix === p);
                  const present = years.reduce(
                    (n, r) => n + r.present.length,
                    0,
                  );
                  const missing = years.reduce(
                    (n, r) => n + r.missing.length,
                    0,
                  );
                  const held = years.reduce(
                    (n, r) =>
                      n +
                      (r.review?.length || 0) +
                      (r.unavailable?.length || 0) +
                      (r.intentional?.length || 0),
                    0,
                  );
                  const known =
                    years.length > 0 &&
                    years.every((r) => !r.schedule.startsWith("unknown"));
                  return (
                    <tr key={p}>
                      <th>{p}</th>
                      <td>{present}</td>
                      <td>{known ? missing : "Unknown"}</td>
                      <td>
                        {
                          inventory.filter(
                            (i) =>
                              i.prefix === p &&
                              i.status.toLowerCase().includes("corrupt"),
                          ).length
                        }
                      </td>
                      <td>
                        {known && present + missing + held
                          ? Math.round(
                              (1000 * present) / (present + missing + held),
                            ) /
                              10 +
                            "%"
                          : "—"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="field-note">
            Owned counts distinct dated issues. Missing counts gaps available
            for follow-up. Coverage includes excluded and conflicting dates in
            the total.
          </p>
          {rows.length > 0 && (
            <IssueCalendar
              summary={s}
              id={id}
              library={library}
              canRepair={canRepair}
              busy={busy}
              start={start}
            />
          )}
          {titles.map((p) => (
            <details key={p} className="report-details">
              <summary>{p} by year</summary>
              {rows
                .filter((r) => r.prefix === p)
                .map((r) => (
                  <Expand
                    key={r.year}
                    label={
                      <>
                        {r.year} · {r.present.length} owned ·{" "}
                        {r.schedule.startsWith("unknown")
                          ? "schedule unknown"
                          : r.missing.length + " missing"}{" "}
                        · {r.schedule}
                      </>
                    }
                  >
                    {() => (
                      <>
                        <p>Present — {r.present.join(", ") || "None"}</p>
                        <p>
                          Missing — {r.missing.join(", ") || "None identified"}
                        </p>
                        <FileList
                          items={inventory.filter(
                            (i) =>
                              i.prefix === p &&
                              String(i.year) === String(r.year),
                          )}
                          id={id}
                        />
                      </>
                    )}
                  </Expand>
                ))}
            </details>
          ))}
        </Section>
      )}
      {canRepair && prefix && (
        <Section title="Choose missing issues">
          <div className="report-tools">
            <label>
              Publication{" "}
              <select
                value={prefix}
                onChange={(e) => {
                  choose(e.target.value);
                  exclude([]);
                }}
              >
                {prefixes.map((p) => (
                  <option key={p}>{p}</option>
                ))}
              </select>
            </label>
            <Button onClick={() => exclude([])}>Select all gaps</Button>
            <Button
              onClick={() =>
                exclude(
                  Object.entries(groups[prefix]).flatMap(([y, m]) =>
                    m.map((v) => y + v),
                  ),
                )
              }
            >
              Clear gaps
            </Button>
          </div>
          {Object.entries(groups[prefix])
            .filter(([, m]) => m.length)
            .map(([y, months]) => (
              <Expand
                key={y}
                label={
                  <>
                    {y} · {targets[y]?.length || 0} of {months.length} selected
                  </>
                }
              >
                {() => (
                  <div className="options-grid">
                    <Button
                      onClick={() =>
                        exclude((old) =>
                          targets[y]?.length === months.length
                            ? [
                                ...new Set([
                                  ...old,
                                  ...months.map((m) => y + m),
                                ]),
                              ]
                            : old.filter(
                                (v) => !months.some((m) => v === y + m),
                              ),
                        )
                      }
                    >
                      {targets[y]?.length === months.length
                        ? "Clear"
                        : "Select"}{" "}
                      {y}
                    </Button>
                    {months.map((m) => (
                      <CheckField
                        key={m}
                        label={m + " " + y}
                        checked={!omit.includes(y + m)}
                        onChange={(yes) =>
                          exclude((old) =>
                            yes
                              ? old.filter((v) => v !== y + m)
                              : [...old, y + m],
                          )
                        }
                      />
                    ))}
                  </div>
                )}
              </Expand>
            ))}
          <CheckField
            label="Also include undated special issues"
            checked={special}
            onChange={specials}
          />
          <Button
            disabled={busy || (!special && !Object.keys(targets).length)}
            onClick={() =>
              start("download-missing", {
                prefix,
                missing_by_year: targets,
                include_specials: special,
              })
            }
          >
            Download Missing
          </Button>
        </Section>
      )}
      {s.inventory && (
        <Section title="Archive inventory">
          <FileList items={s.inventory} id={id} />
        </Section>
      )}
    </>
  );
}

export function ReportActions({
  id,
  folder,
  inventory,
}: {
  id: string;
  folder?: string;
  inventory?: boolean;
}) {
  const [message, set] = useState("");
  return (
    <div className="report-tools">
      {folder && (
        <Button
          onClick={() =>
            void desktopInvoke("open_local", { path: folder }).catch((e) =>
              set(errorMessage(e)),
            )
          }
        >
          Open folder
        </Button>
      )}
      <Button
        onClick={() =>
          void desktopInvoke<string | null>("export_report", { id })
            .then((path) => set(path ? "Saved " + path : ""))
            .catch((e) => set(errorMessage(e)))
        }
      >
        Export report
      </Button>
      {inventory && (
        <Button
          onClick={() =>
            void desktopInvoke<string | null>("export_report", {
              id,
              csv: true,
            })
              .then((path) => set(path ? "Saved " + path : ""))
              .catch((e) => set(errorMessage(e)))
          }
        >
          Export inventory CSV
        </Button>
      )}
      {message && <span role="status">{message}</span>}
    </div>
  );
}

export function RunDetails({
  report: r,
  busy,
  close,
}: {
  report: Report;
  busy: boolean;
  close?: () => void;
}) {
  const [urls, select] = useState<string[]>([]);
  const [error, fail] = useState("");
  const s = r.summary;
  const h = r.header;
  const download = ["magazines", "track-plans", "download-missing"].includes(
    h.kind,
  );
  const repeat = async (failedOnly = false, extend = false) => {
    try {
      await desktopInvoke("repeat_job", { id: h.id, urls, failedOnly, extend });
      close?.();
    } catch (e) {
      fail(errorMessage(e));
    }
  };
  return (
    <Section title={h.catalog ? "Available downloads" : "Run results"}>
      <p>
        {new Date(h.at).toLocaleString()} · {h.kind} · {h.outcome}
      </p>
      {h.folder && <p className="field-note">{h.folder}</p>}
      {s?.counts && Object.keys(s.counts).length > 0 && (
        <dl className="summary-counts">
          {Object.entries(s.counts).map(([name, n]) => (
            <div key={name}>
              <dt>{name}</dt>
              <dd>{n}</dd>
            </div>
          ))}
        </dl>
      )}
      {s?.verified !== undefined && (
        <p>{s.verified ? "Session verified." : "Sign-in is required."}</p>
      )}
      {s?.incomplete && s.mode !== "plan-library" && (
        <p className="inline-warning">
          Discovery was incomplete. These results cover only the items found.
        </p>
      )}
      {s?.last_complete_scan && (
        <p>Last complete scan · {s.last_complete_scan}</p>
      )}
      <ReportActions
        id={h.id}
        folder={h.folder}
        inventory={
          !!(s?.refreshed?.inventory || (s?.mode === "scan" && s?.inventory))
        }
      />
      {error && <p role="alert">{error}</p>}
      {download && (
        <div className="report-tools">
          {h.catalog && (
            <Button
              variant="primary"
              disabled={busy || !urls.length}
              onClick={() => void repeat()}
            >
              Download selection ({urls.length})
            </Button>
          )}
          {!!s?.items?.some((i) => i.status === "failed" && i.url) && (
            <Button disabled={busy} onClick={() => void repeat(true)}>
              Retry failed
            </Button>
          )}
          {!!Object.keys(s?.next_pages || {}).length && (
            <Button disabled={busy} onClick={() => void repeat(false, true)}>
              Extend scan by 110 pages
            </Button>
          )}
        </div>
      )}
      {s?.report && (
        <Expand label="Coverage report">
          {() => s.report?.map((line, i) => <p key={i}>{line}</p>)}
        </Expand>
      )}
      {s?.mode === "plan-library" ? (
        <PlanResults key={h.id} report={r} />
      ) : (
        s?.items && (
          <FileList
            items={s.items}
            id={h.id}
            select={h.catalog ? select : undefined}
            selected={urls}
          />
        )
      )}
      {r.logs?.length > 0 && (
        <Expand label={"Activity for this run (" + r.logs.length + ")"}>
          {() =>
            r.logs.map((l, i) => (
              <p key={i}>
                {l.level} · {l.message}
              </p>
            ))
          }
        </Expand>
      )}
    </Section>
  );
}

export function History({
  runs,
  busy,
  open,
  setOpen,
}: {
  runs: Run[];
  busy: boolean;
  open: boolean;
  setOpen: (v: boolean) => void;
}) {
  const [id, choose] = useState("");
  const selected = runs.find((r) => r.id === id) || runs[0];
  const { report, error } = useReport(open ? selected?.id : null);
  return (
    <Modal
      open={open}
      onOpenChange={setOpen}
      title="Run history"
      description="Review a previous job, export its report or retry failed downloads in its original folder."
      footer={<Button onClick={() => setOpen(false)}>Done</Button>}
    >
      {selected ? (
        <label>
          Saved run{" "}
          <select
            aria-label="Saved run"
            value={selected.id}
            onChange={(e) => choose(e.target.value)}
          >
            {runs.map((r) => (
              <option key={r.id} value={r.id}>
                {new Date(r.at).toLocaleString()} · {r.kind} · {r.outcome}
              </option>
            ))}
          </select>
        </label>
      ) : (
        <p>No saved runs yet.</p>
      )}
      {error && <p role="alert">{error}</p>}
      {report && (
        <RunDetails
          key={report.header.id}
          report={report}
          busy={busy}
          close={() => setOpen(false)}
        />
      )}
    </Modal>
  );
}
