import { useState } from "react";
import {
  Check,
  AlertTriangle,
  Minus,
  CircleSlash,
  HelpCircle,
  X,
  CircleDot,
} from "lucide-react";
import { desktopInvoke, errorMessage } from "../desktop";
import type { OrganizerSummary, Start } from "../types";
import { Button, Section } from "./controls";
import "./LibraryHealth.css";

const months = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];
const states = {
  present: ["Owned", Check],
  missing: ["Missing", X],
  damaged: ["Damaged", AlertTriangle],
  review: ["Review", HelpCircle],
  unavailable: ["Unavailable", CircleSlash],
  intentional: ["Excluded", Minus],
  combined: ["Combined", CircleDot],
} as const;
type Year = NonNullable<OrganizerSummary["coverage"]>[number];
type Status = keyof typeof states;
function status(row: Year, month: string): Status | undefined {
  for (const state of [
    "present",
    "review",
    "intentional",
    "unavailable",
    "damaged",
    "missing",
  ] as const) {
    if (row[state]?.includes(month)) return state;
  }
  if (Object.values(row.combined || {}).some((group) => group.includes(month)))
    return "combined";
}
export function IssueCalendar({
  summary: s,
  id,
  busy,
  canRepair,
  library,
  start,
}: {
  summary: OrganizerSummary;
  id?: string;
  busy: boolean;
  canRepair: boolean;
  library?: boolean;
  start: Start;
}) {
  const rows = s.coverage || [];
  const publications = [...new Set(rows.map((r) => r.prefix))];
  const [pub, setPub] = useState(publications[0]);
  const [page, go] = useState(0);
  const [choice, choose] = useState<{ row: Year; month: string }>();
  const [error, fail] = useState("");
  const years = rows
    .filter((r) => r.prefix === pub)
    .sort((a, b) => Number(b.year) - Number(a.year));
  const visible = years.slice(page * 10, page * 10 + 10);
  const checked = s.catalog_dates?.[pub];
  const { row, month } = choice || {};
  const selected = row && month && status(row, month);
  const group = (row && month && row.combined?.[month]) || [month];
  const files = choice
    ? (s.inventory || []).filter(
        (i) =>
          !i.special &&
          i.prefix === pub &&
          i.year === row?.year &&
          group.includes(i.month),
      )
    : [];
  const gap = row && month && row.missing.includes(month);
  const held = selected === "intentional" || selected === "unavailable";
  const change = (reason: string) =>
    start("organize", {
      library: true,
      mode: "scan",
      start_year: s.start_year ?? null,
      end_year: s.end_year ?? null,
      gap_change: { prefix: pub, year: row?.year, month, reason },
    });
  const reset = (index: number) => {
    go(index);
    choose(undefined);
    fail("");
  };
  return (
    <div className="issue-calendar">
      <div className="report-tools">
        <h3>Issue calendar</h3>
        <select
          aria-label="Calendar publication"
          value={pub}
          onChange={(e) => {
            setPub(e.target.value);
            reset(0);
          }}
        >
          {publications.map((p) => (
            <option key={p}>{p}</option>
          ))}
        </select>
        {years.length > 10 && (
          <>
            <Button disabled={!page} onClick={() => reset(page - 1)}>
              Newer
            </Button>
            <Button
              disabled={(page + 1) * 10 >= years.length}
              onClick={() => reset(page + 1)}
            >
              Older
            </Button>
          </>
        )}
      </div>
      {checked && (
        <p className="field-note">
          Catalog checked {new Date(checked).toLocaleDateString()}. Years
          without catalog dates use the publication schedule.
        </p>
      )}
      <div className="issue-legend">
        {Object.entries(states).map(([key, [name, Icon]]) => (
          <span className={"issue-" + key} key={key}>
            <Icon size={14} aria-hidden />
            {name}
          </span>
        ))}
      </div>
      <div className="month-scroll">
        <table>
          <thead>
            <tr>
              <th>Year</th>
              {months.map((m) => (
                <th key={m} scope="col">
                  {m.slice(0, 3)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {visible.map((r) => (
              <tr key={r.year}>
                <th scope="row">{r.year}</th>
                {months.map((m) => {
                  const state = status(r, m);
                  if (!state)
                    return (
                      <td key={m} title="No expected issue">
                        ·
                      </td>
                    );
                  const [name, Icon] = states[state];
                  const target =
                    state === "combined"
                      ? Object.entries(r.combined || {}).find(([, g]) =>
                          g.includes(m),
                        )?.[0] || m
                      : m;
                  const label = pub + " " + m + " " + r.year + " · " + name;
                  return (
                    <td key={m}>
                      <button
                        type="button"
                        title={label}
                        aria-label={label}
                        aria-pressed={row === r && month === target}
                        className={"issue-" + state}
                        onClick={() => {
                          choose({ row: r, month: target });
                          fail("");
                        }}
                      >
                        <Icon aria-hidden size={16} strokeWidth={2.4} />
                      </button>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {row && month && selected ? (
        <div className="issue-actions" aria-live="polite">
          <strong>
            {pub} · {group.join(" / ")} {row.year} · {states[selected][0]}
          </strong>
          {selected === "review" && (
            <p>
              Identical contents appear under multiple dates. Check the covers
              and correct the filenames before rescanning.
            </p>
          )}
          {selected === "damaged" && (
            <p>A replacement downloads alongside the damaged file.</p>
          )}
          {files.map((file) => (
            <div key={file.source} className="report-tools">
              <span>{file.source}</span>
              {id && file.source && file.status !== "corrupt" && (
                <Button
                  onClick={() =>
                    void desktopInvoke("open_local", {
                      id,
                      path: file.source,
                    }).catch((e) => fail(errorMessage(e)))
                  }
                >
                  Open PDF
                </Button>
              )}
            </div>
          ))}
          {error && <p role="alert">{error}</p>}
          <div className="report-tools">
            {canRepair && gap && (
              <Button
                variant="primary"
                disabled={busy}
                onClick={() =>
                  start("download-missing", {
                    prefix: pub,
                    missing_by_year: { [row.year]: [month] },
                    include_specials: false,
                  })
                }
              >
                {selected === "damaged" ? "Repair issue" : "Download issue"}
              </Button>
            )}
            {library && s.scan_complete && gap && (
              <>
                <Button disabled={busy} onClick={() => change("intentional")}>
                  Exclude this gap
                </Button>
                <Button disabled={busy} onClick={() => change("unavailable")}>
                  Mark unavailable
                </Button>
              </>
            )}
            {library && s.scan_complete && held && (
              <Button disabled={busy} onClick={() => change("retry")}>
                Return to missing list
              </Button>
            )}
          </div>
        </div>
      ) : (
        <p className="field-note">
          Select an issue to see its files or manage a gap. A dot means no issue
          was predicted.
        </p>
      )}
    </div>
  );
}

export function Health({ summary: s }: { summary: OrganizerSummary }) {
  const [filter, setFilter] = useState("");
  const [limit, show] = useState(25);
  const history = s.health_history || [],
    changes = s.changes || [];
  if (!history.length) return null;
  const previous = history[1];
  const visible = changes.filter((c) => !filter || c.status === filter);
  return (
    <Section title="Archive health">
      <p>
        {previous
          ? changes.length +
            " file changes since " +
            new Date(previous.at).toLocaleString()
          : "First complete scan saved for comparison."}
      </p>
      <p className="field-note">
        {s.cached || 0} files reused cached checks. Recheck every PDF to detect
        changes that preserve size and date.
      </p>
      {changes.length > 0 && (
        <details
          className="report-details"
          open={changes.some(
            (c) => c.status === "newly corrupt" || c.status === "deleted",
          )}
        >
          <summary>Review changes</summary>
          <div className="report-tools">
            <select
              value={filter}
              aria-label="Change type"
              onChange={(e) => {
                setFilter(e.target.value);
                show(25);
              }}
            >
              <option value="">All changes</option>
              {[...new Set(changes.map((c) => c.status))].map((key) => (
                <option key={key}>{key}</option>
              ))}
            </select>
          </div>
          {visible.slice(0, limit).map((c) => (
            <details key={c.source} className="change-line">
              <summary>
                <strong>{c.status}</strong> · {c.source}
              </summary>
              {c.before && <p>Previous SHA-256 · {c.before}</p>}
              {c.after && <p>Current SHA-256 · {c.after}</p>}
            </details>
          ))}
          {limit < visible.length && (
            <Button onClick={() => show(limit + 25)}>Show more changes</Button>
          )}
        </details>
      )}
      {previous && (
        <details className="report-details">
          <summary>Recent complete scans</summary>
          {history.map((h) => (
            <p key={h.at}>
              {new Date(h.at).toLocaleString()} · {h.files} files · {h.changes}{" "}
              changes
            </p>
          ))}
        </details>
      )}
    </Section>
  );
}
