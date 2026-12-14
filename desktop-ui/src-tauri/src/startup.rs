// The Run value belongs to this Windows user and executable. Keep it out of
// portable settings so copying an archive never registers another application.
#[cfg(windows)]
use windows_registry::CURRENT_USER;

#[cfg(windows)]
const RUN_KEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";
#[cfg(windows)]
const NAME: &str = "Trains.com Archive";

#[cfg(windows)]
fn command(path: &std::path::Path) -> Option<String> {
    Some(format!(r#""{}" --start-minimized"#, path.to_str()?))
}

pub fn enabled() -> Option<bool> {
    #[cfg(windows)]
    if !std::env::args().any(|arg| arg == "--data-dir") {
        let expected = command(&std::env::current_exe().ok()?)?;
        let current = CURRENT_USER
            .open(RUN_KEY)
            .and_then(|key| key.get_string(NAME));
        return Some(current.is_ok_and(|value| value == expected));
    }
    None
}

pub fn set(enabled_at_login: bool) -> Result<(), String> {
    #[cfg(windows)]
    {
        let current = enabled().ok_or("Windows startup settings are unavailable.")?;
        if current == enabled_at_login {
            return Ok(());
        }
        let path = std::env::current_exe().map_err(|_| "Cannot locate the application.")?;
        let expected = command(&path).ok_or("Cannot register this application path.")?;
        let key = CURRENT_USER
            .create(RUN_KEY)
            .map_err(|_| "Windows denied startup access.")?;
        if key.get_string(NAME).is_ok_and(|value| value != expected) {
            return Err("A different copy of Trains.com Archive already starts at login.".into());
        }
        if enabled_at_login {
            key.set_string(NAME, expected)
        } else {
            key.remove_value(NAME)
        }
        .map_err(|_| "Could not update the Windows startup entry.".into())
    }
    #[cfg(not(windows))]
    {
        let _ = enabled_at_login;
        Err("Start at login is available on Windows only.".into())
    }
}

#[cfg(all(test, windows))]
mod tests {
    use super::command;
    #[test]
    fn quotes_the_current_executable_and_requests_a_minimized_window() {
        assert_eq!(
            command(std::path::Path::new(r"C:\My Archive\Trains.exe")).unwrap(),
            r#""C:\My Archive\Trains.exe" --start-minimized"#
        );
    }
}
