import { useEffect, useState } from "react";
import { CheckField, Button, Modal } from "./controls";
import { desktopInvoke, errorMessage } from "../desktop";
import type { Settings, Snapshot } from "../types";
import type { UpdateCheckStatus } from "../updater";
export function SettingsDialog({
  schedule,
  launchAtLogin,
  verified,
  dataDir,
  onAccount,
  onClearCache,
  open,
  setOpen,
  settings,
  cookieExists,
  busy,
  save,
  currentVersion,
  updateStatus,
  updateVersion,
  updateError,
  checkForUpdates,
}: {
  schedule?: Snapshot["schedule"];
  launchAtLogin?: boolean | null;
  verified?: boolean | null;
  dataDir?: string;
  onAccount: (action: string) => void;
  onClearCache: () => void;
  open: boolean;
  setOpen: (open: boolean) => void;
  settings: Settings;
  cookieExists: boolean;
  busy: boolean;
  save: (changes: Partial<Settings>, launchAtLogin?: boolean) => Promise<void>;
  currentVersion: string;
  updateStatus: UpdateCheckStatus;
  updateVersion: string | null;
  updateError: string;
  checkForUpdates: () => void;
}) {
  const [draft, setDraft] = useState(settings);
  const [login, setLogin] = useState(launchAtLogin);
  const [error, setError] = useState("");
  const [forget, setForget] = useState(false);
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    if (open) {
      setForget(false);
      setDraft(settings);
      setLogin(launchAtLogin);
      setError("");
    }
  }, [open]); // Snapshot updates never overwrite an in-progress edit.
  const submit = async () => {
    setSaving(true);
    try {
      await save(
        {
          cookies_path: draft.cookies_path,
          headless: draft.headless,
          org_headless: draft.org_headless,
          dark_mode: draft.dark_mode,
          sync_frequency: draft.sync_frequency ?? "off",
        },
        login !== launchAtLogin && login != null ? login : undefined,
      );
      setOpen(false);
    } catch (error) {
      setError(errorMessage(error));
    } finally {
      setSaving(false);
    }
  };
  const choose = async () => {
    try {
      const value = await desktopInvoke<string | null>("choose_path", {
        field: "cookies_path",
        initial: draft.cookies_path,
      });
      if (value !== null) setDraft({ ...draft, cookies_path: value });
    } catch (error) {
      setError(errorMessage(error));
    }
  };
  return (
    <Modal
      open={open}
      onOpenChange={setOpen}
      title="Account & appearance"
      description="Manage your session, automatic magazine downloads and app preferences."
      footer={
        <>
          <Button onClick={() => setOpen(false)}>Cancel</Button>
          <Button
            variant="primary"
            disabled={saving || busy}
            onClick={() => void submit()}
          >
            {saving ? "Saving…" : "Save settings"}
          </Button>
        </>
      }
    >
      <div className="settings-group">
        <h3>Trains.com session</h3>
        <p role="status">
          {!cookieExists
            ? "Sign in through Chrome to save a session."
            : verified === true
              ? "Session verified during this app session."
              : verified === false
                ? "Sign-in required."
                : "Saved session found. Verify it before downloading with Chrome hidden."}
        </p>
        <div className="report-tools">
          <Button
            disabled={busy || draft.cookies_path !== settings.cookies_path}
            onClick={() => onAccount(cookieExists ? "refresh" : "sign_in")}
          >
            {cookieExists ? "Refresh session" : "Sign in"}
          </Button>
          <Button
            disabled={
              busy ||
              !cookieExists ||
              draft.cookies_path !== settings.cookies_path
            }
            onClick={() => onAccount("check")}
          >
            Verify session
          </Button>
          <Button
            disabled={
              busy ||
              !cookieExists ||
              draft.cookies_path !== settings.cookies_path
            }
            onClick={() => setForget(true)}
          >
            Forget session
          </Button>
        </div>
        {draft.cookies_path !== settings.cookies_path && (
          <p className="field-note">
            Save the new path before using account actions.
          </p>
        )}
        {forget && (
          <div className="notice">
            <p>
              Remove the local session file at {settings.cookies_path}? Other
              browser sessions stay signed in.
            </p>
            <Button onClick={() => setForget(false)}>Keep session</Button>
            <Button
              variant="danger"
              disabled={busy}
              onClick={() =>
                void desktopInvoke("forget_session")
                  .then(() => setForget(false))
                  .catch((e) => setError(errorMessage(e)))
              }
            >
              Remove local session
            </Button>
          </div>
        )}
      </div>
      <details className="report-details">
        <summary>Advanced session settings</summary>
        <div className="field">
          <label htmlFor="cookie-path">Cookie file path</label>
          <div className="path-control">
            <input
              id="cookie-path"
              value={draft.cookies_path}
              disabled={busy}
              spellCheck={false}
              onChange={(event) =>
                setDraft({ ...draft, cookies_path: event.target.value })
              }
            />
            <Button disabled={busy} onClick={() => void choose()}>
              Choose file
            </Button>
          </div>
          <p className="field-note">
            {draft.cookies_path === settings.cookies_path
              ? cookieExists
                ? "Cookie file found."
                : "Cookie file not found."
              : "Save this path to check the file."}{" "}
            Sign-in is checked when a job starts.
          </p>
        </div>
      </details>
      <div className="settings-group">
        <h3>Automatic magazine downloads</h3>
        <div className="field">
          <label htmlFor="sync-frequency">Check for new issues</label>
          <select
            id="sync-frequency"
            aria-describedby="sync-description"
            value={draft.sync_frequency ?? "off"}
            disabled={busy || saving}
            onChange={(event) =>
              setDraft({
                ...draft,
                sync_frequency: event.target
                  .value as Settings["sync_frequency"],
              })
            }
          >
            <option value="off">Off</option>
            <option value="weekly">Weekly</option>
            <option value="monthly">Monthly</option>
          </select>
        </div>
        <p className="field-note" id="sync-description">
          Check the 12 latest dated issues per selected publication
          {settings.include_specials
            ? ", including dated specials."
            : ", excluding specials."}{" "}
          With Chrome hidden, download and organize missing issues in your
          Magazines folder. You’ll get a notification when the check finishes or
          you need to sign in.
        </p>
        {draft.sync_frequency && draft.sync_frequency !== "off" && (
          <>
            <p className="field-note">
              {settings.selected_magazines.length
                ? settings.selected_magazines.join(", ")
                : "Choose at least one publication in Magazines."}
              <br />
              {settings.base_dir || "Choose a folder in Magazines."}
            </p>
            <p className="field-note" role="status">
              {schedule && draft.sync_frequency === settings.sync_frequency
                ? schedule.running
                  ? "Checking for new issues…"
                  : [
                      schedule.message,
                      `Next check on ${new Date(schedule.next_at).toLocaleString()}.`,
                    ]
                      .filter(Boolean)
                      .join(" ")
                : `The first check runs in one ${draft.sync_frequency === "weekly" ? "week" : "month"}.`}{" "}
              Keep the app running or reopen it to catch up.
            </p>
          </>
        )}
        {login != null && (
          <CheckField
            label="Start minimized when I sign in to Windows"
            checked={login}
            disabled={busy || saving}
            onChange={setLogin}
          />
        )}
      </div>
      <div className="settings-group">
        <h3>Browser visibility</h3>
        <CheckField
          label="Keep magazine browser hidden"
          checked={draft.headless}
          disabled={busy}
          onChange={(checked) => setDraft({ ...draft, headless: checked })}
        />
        <CheckField
          label="Hide browser for missing-issue downloads"
          checked={draft.org_headless}
          disabled={busy}
          onChange={(checked) => setDraft({ ...draft, org_headless: checked })}
        />
        <p className="field-note">
          On first use, Chrome opens for you to sign in.
        </p>
      </div>
      <div className="settings-group">
        <h3>Appearance</h3>
        <CheckField
          label="Dark mode"
          checked={draft.dark_mode}
          onChange={(checked) => setDraft({ ...draft, dark_mode: checked })}
        />
      </div>
      <div className="settings-group">
        <h3>Updates</h3>
        <p className="field-note">Version {currentVersion || "Checking…"}</p>
        <p
          className={updateStatus === "error" ? "inline-error" : "field-note"}
          role={updateStatus === "error" ? "alert" : "status"}
        >
          {updateStatus === "checking" && "Checking GitHub for updates…"}
          {updateStatus === "current" && "You're up to date."}
          {updateStatus === "available" &&
            `Update available: ${updateVersion ?? "new version"}`}
          {updateStatus === "error" && updateError}
          {updateStatus === "idle" && "Check GitHub for a newer release."}
        </p>
        <Button
          disabled={updateStatus === "checking"}
          onClick={checkForUpdates}
        >
          {updateStatus === "checking" ? "Checking…" : "Check for updates"}
        </Button>
      </div>
      <div className="settings-group">
        <h3>Local data</h3>
        <p className="field-note">{dataDir}</p>
        <div className="report-tools">
          {dataDir && (
            <Button
              onClick={() =>
                void desktopInvoke("open_local", { path: dataDir }).catch((e) =>
                  setError(errorMessage(e)),
                )
              }
            >
              Open data folder
            </Button>
          )}
          <Button disabled={busy} onClick={onClearCache}>
            Clear cache
          </Button>
        </div>
        <p className="field-note">
          To move installations, close the app and copy this folder’s settings,
          indexes, journal and runs. Keep the session file private and check
          saved paths after moving.
        </p>
      </div>
      {busy && (
        <p className="field-note">
          Account changes can be saved after the current job finishes.
        </p>
      )}
      {error && (
        <p role="alert" className="inline-error">
          {error}
        </p>
      )}
    </Modal>
  );
}
