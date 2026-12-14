export type WorkArea = "magazines" | "track-plans" | "organize" | "library";
export type JobKind =
  Exclude<WorkArea, "library"> | "download-missing" | "account";
export type Outcome =
  "idle" | "running" | "success" | "no-results" | "failed" | "cancelled";
export interface Settings {
  base_dir: string;
  library_dir: string;
  track_plans_dir: string;
  cookies_path: string;
  headless: boolean;
  test_mode: boolean;
  newest_first: boolean;
  include_specials: boolean;
  selected_magazines: string[];
  sync_frequency?: "off" | "weekly" | "monthly";
  org_src: string;
  org_dst: string;
  org_prefix: string;
  org_headless: boolean;
  selected_page: WorkArea;
  window_width: number;
  window_height: number;
  activity_height: number;
  activity_collapsed: boolean;
  dark_mode: boolean;
}
export interface LogEntry {
  level: "debug" | "info" | "warning" | "error";
  message: string;
  id?: number;
  timestamp_ms?: number;
}
export interface OrganizerSummary {
  mode?: string;
  source_dir?: string;
  dest_dir?: string;
  scanned_at?: string;
  scanned?: number;
  copied?: number;
  ambiguous?: number;
  duplicates?: number;
  cached?: number;
  journal_path?: string;
  items?: Item[];
  inventory?: Item[];
  start_year?: number | null;
  end_year?: number | null;
  catalog_dates?: Record<string, string>;
  health_history?: { at: string; files: number; changes: number }[];
  changes?: {
    source: string;
    status: string;
    before?: string;
    after?: string;
  }[];
  coverage?: {
    prefix: string;
    year: string;
    schedule: string;
    present: string[];
    missing: string[];
    review?: string[];
    damaged?: string[];
    unavailable?: string[];
    intentional?: string[];
    combined?: Record<string, string[]>;
  }[];
  counts?: Record<string, number>;
  catalog_only?: boolean;
  incomplete?: boolean;
  last_complete_scan?: string | null;
  next_pages?: Record<string, number>;
  refreshed?: OrganizerSummary;
  verified?: boolean;
  scan_complete?: boolean;
  moved?: number;
  already_correct?: number;
  unrecognized?: number;
  corrupt?: number;
  conflicts?: number;
  metadata_stamped?: number;
  report?: string[];
  missing_by_prefix_year?: Record<string, Record<string, string[]>>;
}
export interface Run {
  id: string;
  at: number;
  kind: JobKind;
  outcome: Outcome;
  folder: string;
  library: boolean;
  catalog: boolean;
}
export interface Item {
  source?: string;
  destination?: string;
  prefix?: string;
  year?: string;
  month?: string;
  status: string;
  metadata?: string | Record<string, string>;
  detail?: string;
  duplicate_of?: string;
  conflict?: boolean;
  url?: string;
  title?: string;
  path?: string;
  publication?: string;
  special?: boolean;
}
export interface Report {
  header: Run;
  summary: OrganizerSummary | null;
  logs: LogEntry[];
  options: Record<string, unknown>;
}
export interface Options {
  from: string;
  to: string;
  recent: boolean;
  fresh: boolean;
  full: boolean;
  copy: boolean;
  stamp: boolean;
}
export const defaults: Options = {
  from: "",
  to: "",
  recent: false,
  fresh: false,
  full: false,
  copy: false,
  stamp: true,
};
export type Start = (kind: JobKind, options?: Record<string, unknown>) => void;
export interface Snapshot {
  schedule?: {
    next_at: number;
    running: boolean;
    message: string | null;
  } | null;
  launch_at_login?: boolean | null;
  history?: Run[];
  organizer_id?: string | null;
  paused?: boolean;
  verified?: boolean | null;
  data_dir?: string;
  job_kind?: JobKind;
  settings: Settings;
  settings_error: string | null;
  busy: boolean;
  job: {
    outcome: Outcome;
    message: string;
    done: number | null;
    total: number | null;
    per_magazine: Record<string, { done: number; total: number }>;
    stop_requested: boolean;
    summary: OrganizerSummary | null;
  };
  log_count: number;
  error_count: number;
  warning_count?: number;
  cookie_file_exists: boolean;
  organizer_summary: OrganizerSummary | null;
  organizer_outcome: Outcome;
  can_download_missing: boolean;
  notice: string | null;
  tray_available: boolean;
}
export interface ActivityPage {
  entries: LogEntry[];
  total: number;
}
