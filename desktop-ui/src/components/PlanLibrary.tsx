import { useState } from "react";
import { desktopInvoke, errorMessage } from "../desktop";
import type { Item, Report, Start } from "../types";
import { Button, CheckField, Section } from "./controls";
import "./PlanLibrary.css";

interface Plan extends Item {
  scale?: string;
  dimensions?: string;
  thumbnail?: string;
}

export function PlanLibrary({
  report,
  start,
  busy,
  folder,
}: {
  report: Report | null;
  start: Start;
  busy: boolean;
  folder: string;
}) {
  const current =
    report?.summary?.mode === "plan-library" && report.header.folder === folder;
  return (
    <Section
      title="Track plan library"
      actions={
        <Button
          disabled={busy || !folder.trim()}
          onClick={() => start("track-plans", { library_scan: true })}
        >
          Scan local plans
        </Button>
      }
    >
      {current ? (
        <PlanResults key={report.header.id} report={report} />
      ) : (
        <p className="muted">
          Search by title, scale or layout dimensions, preview the first page
          and find exact duplicates. The scan reads PDFs in this folder and its
          subfolders offline and leaves every file in place.
        </p>
      )}
    </Section>
  );
}

function sizeKey(value: string) {
  return value
    .toLowerCase()
    .replace(/×|by/g, "x")
    .replace(/feet|foot|ft\.?|[′’]/g, "'")
    .replace(/inches|inch|in\.?|[″”]/g, '"')
    .replace(/[\s,-]/g, "")
    .replace(/^([\d.]+)x([\d.]+)(['"]|mm|cm|m)$/, "$1$3x$2$3");
}

function matchesSize(dimensions: string, query: string) {
  let size = sizeKey(dimensions);
  // A unitless 4x8 also finds 4′ × 8′ and 4 by 8 feet.
  if (!/['"mc]/.test(query)) size = size.replace(/['"mc]/g, "");
  return /x\d/.test(query) ? size === query : size.includes(query);
}

const PAGE_SIZE = 12;

export function PlanResults({ report }: { report: Report }) {
  const [title, setTitle] = useState("");
  const [scale, setScale] = useState("");
  const [dimensions, setDimensions] = useState("");
  const [copies, setCopies] = useState(false);
  const [page, setPage] = useState(0);
  const [error, setError] = useState("");
  const { header, summary } = report;
  const items: Plan[] = summary?.items ?? [];
  const scales = [...new Set(items.map((p) => p.scale || "Unknown"))].sort();
  const originals = new Set(items.flatMap((p) => p.duplicate_of || []));
  const thumbnails = new Map(items.map((p) => [p.path, p.thumbnail]));
  const query = title.trim().toLowerCase();
  const size = sizeKey(dimensions);
  const relative = (path: string) =>
    path.startsWith(header.folder)
      ? path.slice(header.folder.length).replace(/^[\\/]+/, "")
      : path;
  const matches = items.filter(
    (p) =>
      (!copies || p.duplicate_of || originals.has(p.path || "")) &&
      (!scale || (p.scale || "Unknown") === scale) &&
      matchesSize(p.dimensions || "", size) &&
      [p.title, relative(p.path || "")].join(" ").toLowerCase().includes(query),
  );
  const offset = page * PAGE_SIZE;

  const open = async (path: string) => {
    setError("");
    try {
      await desktopInvoke("open_local", { path, id: header.id });
    } catch (e) {
      setError(errorMessage(e));
    }
  };

  return (
    <div className="plan-results">
      {summary?.incomplete && (
        <p className="inline-warning">
          Partial scan. Only files checked before the scan stopped are shown.
        </p>
      )}
      <p className="field-note">
        {new Date(header.at).toLocaleString()} · {items.length}{" "}
        {items.length === 1 ? "PDF" : "PDFs"} · {summary?.duplicates || 0}{" "}
        {summary?.duplicates === 1 ? "exact duplicate" : "exact duplicates"} ·{" "}
        {summary?.corrupt || 0} unreadable
      </p>
      {items.length > 0 && (
        <>
          <div className="plan-filters" onChange={() => setPage(0)}>
            <label>
              Title or filename
              <input
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="Search plans"
              />
            </label>
            <label>
              Scale
              <select value={scale} onChange={(e) => setScale(e.target.value)}>
                <option value="">All scales</option>
                {scales.map((s) => (
                  <option key={s}>{s}</option>
                ))}
              </select>
            </label>
            <label>
              Layout dimensions
              <input
                value={dimensions}
                onChange={(e) => setDimensions(e.target.value)}
                placeholder="4 × 8"
              />
            </label>
          </div>
          <div className="plan-actions">
            <CheckField
              label="Duplicates only"
              checked={copies}
              onChange={(checked) => {
                setCopies(checked);
                setPage(0);
              }}
            />
            <span aria-live="polite">
              {matches.length === 0
                ? "No matching plans"
                : `${offset + 1}–${Math.min(offset + PAGE_SIZE, matches.length)} of ${matches.length}`}
            </span>
            {matches.length > PAGE_SIZE && (
              <>
                <Button
                  className="compact-button"
                  disabled={!page}
                  onClick={() => setPage(page - 1)}
                >
                  Previous
                </Button>
                <Button
                  className="compact-button"
                  disabled={offset + PAGE_SIZE >= matches.length}
                  onClick={() => setPage(page + 1)}
                >
                  Next
                </Button>
              </>
            )}
          </div>
        </>
      )}
      {error && <p role="alert">{error}</p>}
      {matches.slice(offset, offset + PAGE_SIZE).map((plan) => {
        const file = plan.path || "";
        const image = plan.thumbnail || thumbnails.get(plan.duplicate_of);
        return (
          <article className="plan-row" key={file}>
            {image?.startsWith("data:image/jpeg;base64,") ? (
              <img
                src={image}
                loading="lazy"
                alt={`First page of ${plan.title}`}
              />
            ) : (
              <span className="muted">No preview</span>
            )}
            <div>
              <h3>{plan.title}</h3>
              <p>{[plan.scale, plan.dimensions].filter(Boolean).join(" · ")}</p>
              <p className="muted" title={file}>
                {relative(file)}
              </p>
              {plan.duplicate_of ? (
                <p className="plan-copy">
                  Identical to {relative(plan.duplicate_of)}
                </p>
              ) : originals.has(file) ? (
                <p className="plan-copy">Has identical copies</p>
              ) : null}
              {plan.detail && <p className="muted">{plan.detail}</p>}
            </div>
            <Button
              variant="quiet"
              disabled={!file}
              onClick={() => void open(file)}
            >
              Open PDF
            </Button>
          </article>
        );
      })}
    </div>
  );
}
