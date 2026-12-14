import { useMemo, useState } from "react";
import { desktopInvoke, errorMessage } from "../desktop";
import type { Item, OrganizerSummary, Start } from "../types";
import { Button, Modal, Section } from "./controls";
import "./metadata.css";

interface Props {
  summary?: OrganizerSummary | null;
  start: Start;
  busy: boolean;
  folder: string;
  id?: string | null;
}

type Tags = Record<string, string>;
interface MetadataItem extends Item {
  findings?: string[];
  info?: Tags;
  xmp?: Tags;
  target_info?: Tags;
  target_xmp?: Tags;
  repairable?: boolean;
  restorable?: boolean;
  backed_up_at?: string;
}

const labels: Record<string, string> = {
  ready: "Ready to repair",
  healthy: "Consistent",
  review: "Needs review",
  missing_title: "Missing title",
  missing_author: "Missing author",
  missing_date: "Missing date",
  invalid_date: "Invalid date",
  inconsistent: "Info and XMP differ",
  blocked: "Protected",
  corrupt: "Unreadable",
  repaired: "Repaired",
  restored: "Restored",
  failed: "Failed",
};

const fields = [
  ["/Title", "Title"],
  ["/Author", "Author"],
  ["/CreationDate", "Creation date"],
  ["/Subject", "Subject"],
  ["/Keywords", "Keywords"],
];
const pageSize = 20;

export function MetadataPanel({ summary, start, busy, folder, id }: Props) {
  const current =
    summary &&
    ["audit", "repair", "restore"].includes(summary.mode ?? "") &&
    summary.dest_dir?.replaceAll("\\", "/").replace(/\/+$/, "") ===
      folder.trim().replaceAll("\\", "/").replace(/\/+$/, "");
  return (
    <Section
      title="Metadata health"
      actions={
        <Button
          disabled={busy || !folder.trim()}
          onClick={() => start("organize", { mode: "audit", library: true })}
        >
          Check metadata
        </Button>
      }
    >
      {current ? (
        <Review
          key={summary.scanned_at}
          summary={summary}
          start={start}
          busy={busy}
          id={id}
        />
      ) : (
        <p className="field-note">
          Check titles, authors and creation dates across PDF Info and XMP.
          Preview repairs or find backups to restore. Checking leaves PDFs
          unchanged.
        </p>
      )}
    </Section>
  );
}

function Review({
  summary,
  start,
  busy,
  id,
}: Omit<Props, "folder" | "summary"> & { summary: OrganizerSummary }) {
  const audit = summary.mode === "audit";
  const counts = summary.counts ?? {};
  const [filter, setFilter] = useState(
    summary.mode === "repair" && summary.scan_complete ? "restorable" : "",
  );
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [confirm, setConfirm] = useState(false);
  const [error, setError] = useState("");
  const restoring = filter === "restorable";
  const action = restoring ? "Restore" : "Repair";
  const disabled = busy || !summary.scan_complete || !summary.scanned_at;
  const rows: MetadataItem[] = summary.items ?? [];
  const matches = useMemo(() => {
    const query = search.trim().toLowerCase();
    return rows.flatMap((row, index) => {
      if (
        restoring
          ? !row.restorable
          : filter && row.status !== filter && !row.findings?.includes(filter)
      )
        return [];
      if (
        query &&
        ![row.source, row.info?.["/Title"], row.xmp?.["/Title"]]
          .join(" ")
          .toLowerCase()
          .includes(query)
      )
        return [];
      return [
        { row, index, selectable: restoring ? row.restorable : row.repairable },
      ];
    });
  }, [rows, search, filter, restoring]);
  const eligible = matches.filter((m) => m.selectable);
  const metrics = audit
    ? [
        "missing_title",
        "missing_author",
        "missing_date",
        "inconsistent",
        "ready",
      ]
    : [summary.mode === "repair" ? "repaired" : "restored", "failed"];
  const reset = () => {
    setOffset(0);
    setSelected(new Set());
  };
  const apply = () => {
    setConfirm(false);
    start("organize", {
      library: true,
      mode: restoring ? "restore" : "repair",
      metadata_preview: summary.scanned_at,
      metadata_selection: [...selected],
    });
  };
  return (
    <div className="file-list metadata-review">
      <p className="field-note">
        {summary.scanned_at && new Date(summary.scanned_at).toLocaleString()}
        {audit
          ? " · Read-only check. A field is missing if either record lacks a value."
          : " · Check metadata again to review the full library."}
      </p>
      {!summary.scan_complete && (
        <p className="inline-warning">
          Partial results. Check metadata again before repairing or restoring
          files.
        </p>
      )}
      <dl className="summary-counts">
        <div>
          <dt>PDFs checked</dt>
          <dd>{summary.scanned ?? 0}</dd>
        </div>
        {metrics.map((key) => (
          <div key={key}>
            <dt>{labels[key]}</dt>
            <dd>{counts[key] ?? 0}</dd>
          </div>
        ))}
      </dl>
      {rows.length > 0 && (
        <>
          {audit && (
            <p className="field-note">
              Repairs keep valid PDF Info values, then use XMP. Recognized
              issues can supply missing values, including the first day of the
              issue month. A creation date can differ from the publication date.
            </p>
          )}
          <div className="report-tools">
            <input
              aria-label="Search metadata"
              placeholder="Search titles or paths"
              value={search}
              onChange={(e) => {
                setSearch(e.target.value);
                reset();
              }}
            />
            <select
              aria-label="Filter metadata"
              value={filter}
              onChange={(e) => {
                setFilter(e.target.value);
                reset();
              }}
            >
              <option value="">All PDFs</option>
              {Object.entries(labels)
                .filter(([k]) => counts[k] > 0)
                .map(([k, label]) => (
                  <option key={k} value={k}>
                    {label} ({counts[k]})
                  </option>
                ))}
              {!!counts.restorable && (
                <option value="restorable">
                  Backups ({counts.restorable})
                </option>
              )}
            </select>
            {!!counts.restorable && (
              <Button
                onClick={() => {
                  setFilter(restoring ? "" : "restorable");
                  setSearch("");
                  reset();
                }}
              >
                {restoring
                  ? "Show all PDFs"
                  : "View backups (" + counts.restorable + ")"}
              </Button>
            )}
          </div>
          {(audit || restoring) && (
            <div className="report-tools">
              <Button
                disabled={disabled || !eligible.length}
                onClick={() =>
                  setSelected(new Set(eligible.map((m) => m.index)))
                }
              >
                Select eligible ({eligible.length})
              </Button>
              <Button
                variant="quiet"
                disabled={busy || !selected.size}
                onClick={() => setSelected(new Set())}
              >
                Clear selection
              </Button>
              <Button
                variant="primary"
                disabled={disabled || !selected.size}
                onClick={() => setConfirm(true)}
              >
                {action} selected ({selected.size})
              </Button>
            </div>
          )}
          <p className="field-note" aria-live="polite">
            {matches.length} matching PDFs
            {matches.length > pageSize &&
              " · Showing " +
                (offset + 1) +
                "–" +
                Math.min(offset + pageSize, matches.length)}
          </p>
          {error && <p role="alert">{error}</p>}
          {matches
            .slice(offset, offset + pageSize)
            .map(({ row, index, selectable }) => (
              <article key={index} className="metadata-file">
                <div className="metadata-heading">
                  <label>
                    {selectable && (
                      <input
                        type="checkbox"
                        disabled={disabled}
                        checked={selected.has(index)}
                        onChange={(e) => {
                          const next = new Set(selected);
                          if (e.target.checked) next.add(index);
                          else next.delete(index);
                          setSelected(next);
                        }}
                      />
                    )}
                    <strong>{row.source}</strong>
                  </label>
                  {id && row.source && (
                    <Button
                      variant="quiet"
                      onClick={() =>
                        void desktopInvoke("open_local", {
                          path: row.source,
                          id,
                        }).catch((e) => setError(errorMessage(e)))
                      }
                    >
                      Open PDF
                    </Button>
                  )}
                </div>
                <p className="field-note">
                  {[row.status, ...(row.findings ?? [])]
                    .map((k) => labels[k] ?? k)
                    .join(" · ")}
                  {row.backed_up_at &&
                    " · Backed up " +
                      new Date(row.backed_up_at).toLocaleString()}
                </p>
                {row.detail && <p className="field-note">{row.detail}</p>}
                {row.info && <Comparison row={row} />}
              </article>
            ))}
          {matches.length > pageSize && (
            <div className="report-tools">
              <Button
                disabled={offset === 0}
                onClick={() => setOffset(offset - pageSize)}
              >
                Previous
              </Button>
              <Button
                disabled={offset + pageSize >= matches.length}
                onClick={() => setOffset(offset + pageSize)}
              >
                Next
              </Button>
            </div>
          )}
        </>
      )}
      <Modal
        open={confirm}
        onOpenChange={setConfirm}
        title={action + " metadata in place?"}
        description={
          restoring
            ? "Restore the original PDF revision for each selected backup. Files edited since repair will be skipped."
            : "Save original metadata and update the selected PDFs in place. Files stay in their current folders. Changed files will be skipped."
        }
        footer={
          <>
            <Button onClick={() => setConfirm(false)}>Cancel</Button>
            <Button
              variant="primary"
              disabled={disabled || !selected.size}
              onClick={apply}
            >
              {action} {selected.size} {selected.size === 1 ? "PDF" : "PDFs"}
            </Button>
          </>
        }
      >
        {summary.journal_path && (
          <p className="field-note">Backup database · {summary.journal_path}</p>
        )}
        <ul>
          {[...selected].slice(0, pageSize).map((i) => (
            <li key={i}>{rows[i].source}</li>
          ))}
        </ul>
        {selected.size > pageSize && (
          <p>Plus {selected.size - pageSize} more PDFs</p>
        )}
      </Modal>
    </div>
  );
}

function Comparison({ row }: { row: MetadataItem }) {
  const proposed = row.repairable || row.restorable;
  return (
    <table className="metadata-compare">
      <thead>
        <tr>
          <th>Field</th>
          <th>Current</th>
          {proposed && (
            <th>{row.restorable ? "After restore" : "After repair"}</th>
          )}
        </tr>
      </thead>
      <tbody>
        {fields.flatMap(([key, field]) =>
          (["info", "xmp"] as const).map((source) => {
            const current = row[source]?.[key];
            const next = (
              source === "info" ? row.target_info : row.target_xmp
            )?.[key];
            if (
              !current &&
              !next &&
              (key === "/Subject" || key === "/Keywords")
            )
              return null;
            const changed = proposed && (current || "") !== (next || "");
            return (
              <tr key={key + source}>
                <th scope="row">
                  {field} <span>{source === "info" ? "PDF Info" : "XMP"}</span>
                </th>
                <td>{current?.trim() || <em>Missing</em>}</td>
                {proposed && (
                  <td className={changed ? "metadata-change" : ""}>
                    {changed ? next || <em>Missing</em> : <em>Unchanged</em>}
                  </td>
                )}
              </tr>
            );
          }),
        )}
      </tbody>
    </table>
  );
}
