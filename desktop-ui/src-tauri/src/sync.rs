use chrono::{DateTime, Months};
use serde::{Deserialize, Serialize};
use std::{fs, io, path::Path};
use trains_com_downloader::{
    app::TrainsApp,
    model::{JobOutcome, JobState},
    settings::{Settings, SyncFrequency},
};

const HOUR: u64 = 3_600_000;
const SIGN_IN: &str = "Sign in to Trains.com in Settings to resume automatic downloads.";
const SAVE_ERROR: &str = "Could not save the schedule. Check data folder permissions.";

fn next_check(frequency: SyncFrequency, now: u64) -> u64 {
    match frequency {
        SyncFrequency::Weekly => now.saturating_add(7 * 24 * HOUR),
        SyncFrequency::Monthly => i64::try_from(now)
            .ok()
            .and_then(DateTime::from_timestamp_millis)
            .and_then(|date| date.checked_add_months(Months::new(1)))
            .map_or(u64::MAX, |date| date.timestamp_millis() as u64),
        SyncFrequency::Off => u64::MAX,
    }
}

// Network drives can be slow to respond. Probe without holding the app lock.
// Never create a missing destination or fall back to a local folder.
pub fn preflight(settings: &Settings) -> Result<(), &'static str> {
    let folder = Path::new(&settings.base_dir);
    if !folder.is_absolute() || !folder.is_dir() || tempfile::NamedTempFile::new_in(folder).is_err()
    {
        return Err("Reconnect the magazine folder and check write access.");
    }
    if settings.selected_magazines.is_empty() {
        return Err("Select a publication in Magazines to resume automatic downloads.");
    }
    if !Path::new(&settings.cookies_path).is_file() {
        return Err(SIGN_IN);
    }
    Ok(())
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Schedule {
    since: u64,
    frequency: SyncFrequency,
    pub next_at: u64,
    pub message: Option<String>,
    #[serde(default, skip_deserializing)]
    pub running: bool,
}

impl Schedule {
    pub fn load(data: &Path, settings: &Settings) -> Option<Self> {
        if settings.sync_frequency == SyncFrequency::Off {
            return None;
        }
        let existing = fs::read(data.join("runs/magazine-sync.json"))
            .ok()
            .and_then(|bytes| serde_json::from_slice::<Self>(&bytes).ok())
            .filter(|state| {
                state.since == settings.sync_since && state.frequency == settings.sync_frequency
            });
        Some(existing.unwrap_or_else(|| Self {
            since: settings.sync_since,
            frequency: settings.sync_frequency,
            next_at: next_check(settings.sync_frequency, settings.sync_since),
            message: None,
            running: false,
        }))
    }

    fn save(&self, data: &Path) -> io::Result<()> {
        let directory = data.join("runs");
        fs::create_dir_all(&directory)?;
        let file = tempfile::NamedTempFile::new_in(&directory)?;
        serde_json::to_writer(file.as_file(), self)?;
        file.as_file().sync_all()?;
        file.persist(directory.join("magazine-sync.json"))?;
        Ok(())
    }

    pub fn due(&self, now: u64) -> bool {
        !self.running && now >= self.next_at
    }

    // Reserve a single interval before starting a worker, including across app
    // instances. An old window must never restart a schedule disabled elsewhere.
    pub fn check(
        &mut self,
        core: &mut TrainsApp,
        data: &Path,
        now: u64,
        checked: &Settings,
        ready: Result<(), &'static str>,
    ) -> Option<String> {
        if !self.due(now) || !core.can_start_job() {
            return None;
        }
        let _lock = core.lock_data().ok()?;
        let saved = Settings::load(data).settings;
        let same = |settings: &Settings| {
            settings.sync_since == self.since
                && settings.sync_frequency == self.frequency
                && settings.base_dir == checked.base_dir
                && settings.cookies_path == checked.cookies_path
                && settings.selected_magazines == checked.selected_magazines
                && settings.include_specials == checked.include_specials
        };
        if !same(&saved) || !same(core.settings()) || !same(checked) {
            return None;
        }
        let latest = Self::load(data, &saved)?;
        if !latest.due(now) {
            *self = latest;
            return None;
        }
        if let Err(message) = ready {
            return self.defer(data, now, message);
        }
        self.next_at = next_check(self.frequency, now);
        if self.save(data).is_err() {
            return self.defer(data, now, SAVE_ERROR);
        }
        if core.start_scheduled_magazines().is_err() {
            return self.defer(data, now, "Check the publication and folder in Magazines.");
        }
        self.running = true;
        // Failure to create the launcher thread can complete synchronously.
        if core.can_start_job() {
            return self.finish(data, now, core.job_state());
        }
        None
    }

    fn defer(&mut self, data: &Path, now: u64, message: &str) -> Option<String> {
        let previous = self.message.replace(message.to_owned());
        self.next_at = now + HOUR;
        if self.save(data).is_err() {
            self.message = Some(SAVE_ERROR.to_owned());
        }
        // Keep the reminder visible, but don't repeat the same alert every hour.
        if previous == self.message {
            None
        } else {
            self.message.clone()
        }
    }

    pub fn finish(&mut self, data: &Path, now: u64, job: &JobState) -> Option<String> {
        if !self.running {
            return None;
        }
        self.running = false;
        if job
            .summary
            .as_ref()
            .is_some_and(|s| s["auth_required"] == true)
        {
            return self.defer(data, now, SIGN_IN);
        }
        let saved = job
            .summary
            .as_ref()
            .and_then(|summary| summary["counts"]["saved"].as_u64())
            .unwrap_or(0);
        self.message = Some(match job.outcome {
            JobOutcome::Success if saved == 1 => "Downloaded and organized 1 new issue.".into(),
            JobOutcome::Success if saved > 1 => {
                format!("Downloaded and organized {saved} new issues.")
            }
            JobOutcome::Success | JobOutcome::NoResults => "No new issues to download.".into(),
            JobOutcome::Cancelled => {
                "Automatic check stopped. Completed downloads were kept.".into()
            }
            _ => "Automatic check failed. Review Activity for details.".into(),
        });
        if self.save(data).is_err() {
            self.message = Some(SAVE_ERROR.to_owned());
        }
        self.message.clone()
    }
}

#[cfg(test)]
mod tests;
