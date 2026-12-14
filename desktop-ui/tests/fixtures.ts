import type { Page } from "@playwright/test";
export async function desktopFixture(
  page: Page,
  options: {
    offlineFolder?: boolean;
    report?: "library" | "catalog" | "plans" | "metadata";
    dark?: boolean;
    outcome?: string;
    expanded?: boolean;
    activityEntries?: number;
    summary?: boolean;
    incomplete?: boolean;
    failSetting?: string;
    organizerActivity?: boolean;
    update?: { version: string; notes?: string | null } | null;
    updateError?: string;
    installError?: string;
    holdInstall?: boolean;
    portable?: boolean;
    launchAtLogin?: boolean;
    schedule?: boolean;
  } = {},
) {
  await page.addInitScript((options) => {
    const settings = {
      base_dir:
        "D:/Railroad archive/Magazines/a very long folder name with spaces/Collected issues",
      library_dir: "D:/Library",
      track_plans_dir: "D:/Track plans",
      cookies_path: "D:/Private/session_cookies.json",
      headless: false,
      test_mode: false,
      newest_first: true,
      include_specials: true,
      selected_magazines: [
        "Model Railroader",
        "Trains Magazine",
        "Classic Toy Trains",
        "Classic Trains",
        "Garden Railways",
      ],
      org_src: "D:/Unsorted PDFs",
      org_dst: "D:/Organized archive",
      org_prefix: "Auto-detect",
      org_headless: false,
      selected_page: "magazines",
      window_width: 1120,
      window_height: 760,
      activity_height: 340,
      activity_collapsed: !options.expanded,
      dark_mode: !!options.dark,
      sync_frequency: options.schedule ? "weekly" : "off",
    };
    const summary = options.summary
      ? {
          scan_complete: !options.incomplete,
          moved: 8,
          already_correct: 12,
          unrecognized: 2,
          corrupt: 1,
          conflicts: 3,
          metadata_stamped: 5,
          report: ["MRR 2024: missing January, March"],
          missing_by_prefix_year: { MRR: { "2024": ["January", "March"] } },
        }
      : null;
    const outcome = options.outcome || "idle";
    let current = {
      settings,
      settings_error: null,
      paused: false,
      busy: outcome === "running",
      job: {
        outcome,
        message:
          outcome === "running"
            ? "Downloading an issue with a very long name from the magazine archive; waiting for the browser to finish safely."
            : "Ready",
        done: outcome === "running" ? 3 : null,
        total: outcome === "running" ? 12 : null,
        per_magazine: {},
        summary: null,
        logs: [],
        errors: [],
        stop_requested: false,
      },
      log_count: 0,
      error_count: 0,
      warning_count: 0,
      cookie_file_exists: true,
      organizer_summary: summary,
      organizer_outcome: options.incomplete ? "failed" : "success",
      can_download_missing: !!summary && !options.incomplete,
      notice: null,
      tray_available: true,
      launch_at_login: options.launchAtLogin,
      schedule: options.schedule
        ? {
            next_at: Date.now() + 3600000,
            running: false,
            message: "Sign in to Trains.com to resume automatic downloads.",
          }
        : null,
    };
    const activityEntries = options.activityEntries ?? 260;
    let logs = Array.from({ length: activityEntries }, (_, index) => ({
      id: activityEntries - index,
      timestamp_ms: Date.now() - index * 1000,
      level: index % 20 === 0 ? "error" : "info",
      message:
        index % 20 === 0
          ? "A network request failed " + index
          : "Downloaded issue " + index,
    }));
    current.log_count = logs.length;
    current.error_count = Math.ceil(activityEntries / 20);
    if (options.organizerActivity) {
      current.settings.selected_page = "organize";
      current.job.message = "Organizing PDF 14 of 42: MRR-03-March-2024.pdf";
      current.job.done = 14;
      current.job.total = 42;
      logs = [
        {
          id: 4,
          timestamp_ms: Date.now(),
          level: "warning",
          message:
            "[conflict] MRR-01-January-2024-1.pdf\nSource: D:/Unsorted PDFs/a very long folder name/January 2024.pdf\nDestination: D:/Organized archive/2024/MRR-01-January-2024-1.pdf\nExisting issue: D:/Organized archive/2024/MRR-01-January-2024.pdf\nOutcome: Moved with an alternate filename; both files preserved.",
        },
        {
          id: 3,
          timestamp_ms: Date.now() - 1000,
          level: "info",
          message:
            "[moved] MRR-03-March-2024.pdf\nSource: D:/Unsorted PDFs/March 2024.pdf\nDestination: D:/Organized archive/2024/MRR-03-March-2024.pdf\nMetadata: Updated.",
        },
        {
          id: 2,
          timestamp_ms: Date.now() - 2000,
          level: "warning",
          message:
            "[corrupt] MRR-2024-04.pdf\nFile: D:/Unsorted PDFs/MRR-2024-04.pdf\nOutcome: Left in place; the PDF could not be read.",
        },
        {
          id: 1,
          timestamp_ms: Date.now() - 3000,
          level: "info",
          message:
            "[stage] Organizing 42 PDFs.\nSource: D:/Unsorted PDFs\nDestination: D:/Organized archive",
        },
      ];
      current.log_count = logs.length;
      current.error_count = 0;
      current.warning_count = 2;
    }
    const metadata = options.report === "metadata";
    const library = options.report === "library" || metadata;
    const plans = options.report === "plans";
    const header = {
      id: "job-example",
      kind: library ? "organize" : "track-plans",
      at: 1796760000000,
      outcome: "success",
      folder: plans ? settings.track_plans_dir : "D:/Library",
      library,
      catalog: !library && !plans,
    };
    const inventory = [
      {
        source: "D:/Library/MRR/2024/January.pdf",
        prefix: "MRR",
        year: "2024",
        month: "January",
        status: "present",
        metadata: { "/Title": "January issue" },
      },
    ];
    const metadataReport = {
      mode: "audit",
      scan_complete: !options.incomplete,
      scanned: 2,
      scanned_at: "2026-12-14T01:00:00+00:00",
      dest_dir: settings.library_dir,
      counts: { ready: 1, restorable: 1, missing_title: 1, inconsistent: 1 },
      items: [
        {
          source: "D:/Library/MRR/2024/January.pdf",
          status: "ready",
          repairable: true,
          findings: ["missing_title", "inconsistent"],
          info: { "/Title": "" },
          xmp: { "/Title": "January issue" },
          target_info: { "/Title": "January issue" },
          target_xmp: { "/Title": "January issue" },
        },
        {
          source: "D:/Library/MRR/2024/February.pdf",
          status: "healthy",
          restorable: true,
          info: { "/Title": "February issue" },
          xmp: { "/Title": "February issue" },
          target_info: { "/Title": "" },
          target_xmp: { "/Title": "February issue" },
        },
      ],
    };
    const scanReport = library
      ? {
          mode: "scan",
          scan_complete: true,
          scanned: 1,
          dest_dir: "D:/Library",
          health_history: [
            { at: "2026-12-12T12:01:01Z", files: 1, changes: 1 },
            { at: "2026-12-11T12:01:01Z", files: 2, changes: 0 },
          ],
          changes: [
            {
              source: "D:/Library/old.pdf",
              status: "deleted",
              before: "abc123",
            },
          ],
          inventory,
          items: inventory,
          coverage: [
            {
              prefix: "MRR",
              year: "2024",
              schedule: "known monthly",
              present: ["January"],
              missing: ["February", "March"],
              damaged: ["February"],
              unavailable: ["April"],
              intentional: ["May"],
              review: ["June"],
            },
            {
              prefix: "CTR",
              year: "2023",
              schedule: "known quarterly",
              present: [],
              missing: ["June"],
            },
          ],
          missing_by_prefix_year: {
            MRR: { "2024": ["February", "March"] },
            CTR: { "2023": ["June"] },
          },
        }
      : {
          catalog_only: true,
          counts: { available: 2 },
          items: [
            {
              title: "Mountain loop",
              url: "https://www.trains.com/loop/",
              status: "available",
            },
            {
              title: "Valley yard",
              url: "https://www.trains.com/yard/",
              status: "available",
            },
          ],
        };
    const details = metadata ? metadataReport : scanReport;
    if (options.report) {
      current.settings.selected_page = library ? "library" : "track-plans";
      Object.assign(current, {
        history: [header],
        organizer_id: library ? header.id : null,
        organizer_summary: library ? details : null,
        can_download_missing: library && !metadata,
      });
    }
    const listeners = new Map<string, Set<(value: unknown) => void>>();
    const records: { command: string; args: Record<string, unknown> }[] = [];
    const updaterRecords: { action: string; url?: string }[] = [];
    let streamTimer: ReturnType<typeof setInterval> | undefined;
    const emit = () =>
      listeners
        .get("state-changed")
        ?.forEach((listener) => listener(structuredClone(current)));
    const qa = {
      records,
      streaming: false,
      startLogStream: () => {
        let sequence = 0;
        qa.streaming = true;
        const append = () => {
          sequence += 1;
          logs.unshift({
            id: logs.length + 1,
            timestamp_ms: Date.now(),
            level: sequence === 1 ? "error" : "info",
            message: "Streaming event " + sequence,
          });
          current.log_count = logs.length;
          if (sequence === 1) current.error_count += 1;
          emit();
        };
        append();
        streamTimer = setInterval(append, 50);
      },
      stopLogStream: () => {
        clearInterval(streamTimer);
        qa.streaming = false;
      },
      listen: async (event: string, callback: (value: unknown) => void) => {
        if (!listeners.has(event)) listeners.set(event, new Set());
        listeners.get(event)!.add(callback);
        return () => listeners.get(event)?.delete(callback);
      },
      invoke: async (command: string, args: Record<string, unknown> = {}) => {
        records.push({ command, args });
        if (command === "get_report" && plans) {
          const plan = {
            title: "Valley Junction",
            path: header.folder + "/yard.pdf",
            scale: "HO",
            dimensions: "4′ × 8′",
            status: "indexed",
          };
          return {
            header,
            summary: {
              mode: "plan-library",
              duplicates: 1,
              items: [
                {
                  ...plan,
                  thumbnail: document
                    .createElement("canvas")
                    .toDataURL("image/jpeg"),
                },
                {
                  ...plan,
                  path: header.folder + "/copy.pdf",
                  status: "duplicate",
                  duplicate_of: plan.path,
                },
                ...Array.from({ length: 11 }, (_, n) => ({
                  title: "Mill " + n,
                  path: header.folder + "/mill-" + n + ".pdf",
                  scale: "N",
                  dimensions: "5 × 9 feet",
                  status: "indexed",
                })),
              ],
            },
            options: { library_scan: true },
            logs: [],
          };
        }
        if (command === "get_report")
          return { header, summary: details, options: {}, logs: [] };
        if (
          [
            "open_local",
            "repeat_job",
            "export_report",
            "forget_session",
          ].includes(command)
        )
          return null;
        if (command === "is_portable") return !!options.portable;
        if (command === "get_snapshot") return structuredClone(current);
        if (command === "update_settings") {
          if (
            options.failSetting &&
            Object.hasOwn(args.changes as object, options.failSetting)
          )
            throw new Error(
              "Settings could not be saved. Check folder permissions.",
            );
          Object.assign(current.settings, args.changes);
          emit();
          return structuredClone(current);
        }
        if (command === "start_job") {
          current.busy = true;
          current.job.outcome = "running";
          current.job.message = "Starting the worker…";
          current.can_download_missing = false;
          emit();
          return structuredClone(current);
        }
        if (command === "readiness")
          return {
            chrome: true,
            writable: true,
            available: !options.offlineFolder,
          };
        if (command === "pause_job") {
          current.paused = !!args.paused;
          emit();
          return null;
        }
        if (command === "stop_job") {
          current.job.stop_requested = true;
          current.job.message = "Stopping at the next safe point…";
          emit();
          return structuredClone(current);
        }
        if (command === "get_activity") {
          const matches = logs.filter(
            (log) =>
              (!args.needsAttention ||
                log.level === "warning" ||
                log.level === "error") &&
              log.message
                .toLowerCase()
                .includes(String(args.query || "").toLowerCase()),
          );
          return {
            entries: matches.slice(
              Number(args.offset || 0),
              Number(args.offset || 0) + Number(args.limit || 100),
            ),
            total: matches.length,
          };
        }
        if (command === "clear_activity") {
          logs = [];
          current.log_count = 0;
          current.error_count = 0;
          current.warning_count = 0;
          emit();
          return structuredClone(current);
        }
        if (command === "choose_path") return "D:/Selected folder";
        if (command === "clear_cache") return "Download cache cleared.";
        if (
          command === "copy_errors" ||
          command === "copy_activity" ||
          command === "close_action"
        )
          return null;
        throw new Error("Unexpected desktop command: " + command);
      },
      emitClose: () =>
        listeners.get("close-requested")?.forEach((listener) => listener(null)),
    };
    (window as unknown as { __TRAINS_QA__: typeof qa }).__TRAINS_QA__ = qa;
    let finishInstall: (() => void) | undefined;
    (window as any).__TRAINS_UPDATER_QA__ = {
      records: updaterRecords,
      finishInstall: () => finishInstall?.(),
      getVersion: async () => "2.0.0",
      isPortable: async () => !!options.portable,
      check: async () => {
        updaterRecords.push({ action: "check" });
        if (options.updateError) throw new Error(options.updateError);
        return options.update ?? null;
      },
      install: async (
        onProgress: (progress: {
          downloaded: number;
          total: number | null;
        }) => void,
      ) => {
        updaterRecords.push({ action: "install" });
        const completion = options.holdInstall
          ? new Promise<void>((resolve) => {
              finishInstall = resolve;
            })
          : Promise.resolve();
        onProgress({ downloaded: 65, total: 100 });
        await completion;
        if (options.installError) throw new Error(options.installError);
        onProgress({ downloaded: 100, total: 100 });
      },
      relaunch: async () => {
        updaterRecords.push({ action: "relaunch" });
      },
      openUrl: async (url: string) => {
        updaterRecords.push({ action: "openUrl", url });
      },
    };
  }, options);
}
