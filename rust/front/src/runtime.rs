//! The installed runtime this front belongs to: where its Python CLI is, whether it is the active one
//! (`galaius.upgrade.store`: `<store>/current.json`), and its version (the installed distribution's metadata).

use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};

/// The Python console script to hand a command line to, when it is not the `galaius` file beside this program.
pub const CLI_OVERRIDE: &str = "GALAIUS_FRONT_CLI";

#[derive(Clone)]
pub struct Runtime {
    /// The Python CLI (`<root>/bin/galaius`).
    cli: PathBuf,
    /// The environment folder holding it (`<store>/<release>` for an installed runtime).
    root: PathBuf,
}

impl Runtime {
    pub fn here() -> Result<Self, String> {
        let program = std::env::current_exe().map_err(|error| format!("cannot find itself: {error}"))?;
        let cli = match std::env::var_os(CLI_OVERRIDE) {
            Some(path) if !path.is_empty() => PathBuf::from(path),
            _ => program.with_file_name("galaius"),
        };
        let resolved = cli.canonicalize().map_err(|error| format!("no Python CLI at {}: {error}", cli.display()))?;
        if resolved == program {
            return Err(format!("the Python CLI at {} is this program itself", cli.display()));
        }
        // `bin/galaius` -> the folder above `bin`.  The link is not followed past the file: `bin/python` may link out.
        let root = cli
            .parent()
            .and_then(Path::parent)
            .and_then(|root| root.canonicalize().ok())
            .ok_or_else(|| format!("{} is in no environment folder", cli.display()))?;
        Ok(Self { cli, root })
    }

    /// The environment folder it is installed in.
    #[cfg(target_os = "linux")]
    pub fn root(&self) -> &Path {
        &self.root
    }

    /// Whether the Python CLI would run in this very runtime: nothing names another active one, and no handover to a
    /// newer one is unfinished.  Anything unreadable reads as "no": Python then decides.
    pub fn is_active(&self) -> bool {
        let Some(store) = store_folder() else { return false };
        if store.join("handover.json").exists() {
            return false;
        }
        let pointer = match std::fs::read(store.join("current.json")) {
            Ok(bytes) => bytes,
            Err(error) => return error.kind() == std::io::ErrorKind::NotFound,
        };
        let Ok(serde_json::Value::Object(pointer)) = serde_json::from_slice(&pointer) else { return false };
        match pointer.get("active") {
            None | Some(serde_json::Value::Null) => true,
            Some(serde_json::Value::String(active)) => Path::new(active).canonicalize().is_ok_and(|active| active == self.root),
            Some(_) => false,
        }
    }

    /// The installed `galaius` distribution's version; None unless exactly one is installed here.
    pub fn version(&self) -> Option<String> {
        let mut found = Vec::new();
        for python in std::fs::read_dir(self.root.join("lib")).ok()?.flatten() {
            let Ok(packages) = std::fs::read_dir(python.path().join("site-packages")) else { continue };
            found.extend(packages.flatten().filter_map(|entry| {
                let name = entry.file_name().into_string().ok()?;
                let version = name.strip_prefix("galaius-")?.strip_suffix(".dist-info")?;
                // `galaius_core-…` has an underscore, never matched; a version starts with a digit.
                version.starts_with(|c: char| c.is_ascii_digit()).then(|| entry.path())
            }));
        }
        let [only] = found.as_slice() else { return None };
        let metadata = std::fs::read_to_string(only.join("METADATA")).ok()?;
        metadata.lines().take_while(|line| !line.is_empty()).find_map(|line| line.strip_prefix("Version: ")).map(str::to_owned)
    }

    /// Replace this process by the Python CLI running `argv`.  Returns only when that cannot be done.
    pub fn exec_python(&self, argv: &[OsString], env: &[(&str, String)]) -> ExitCode {
        let mut command = Command::new(&self.cli);
        command.args(argv).envs(env.iter().map(|(name, value)| (*name, value)));
        #[cfg(unix)]
        {
            use std::os::unix::process::CommandExt;
            let error = command.exec();
            eprintln!("ERROR: galaius-front: cannot start {}: {error}", self.cli.display());
            ExitCode::from(127)
        }
        #[cfg(not(unix))]
        {
            match command.status() {
                Ok(status) => ExitCode::from(status.code().and_then(|code| u8::try_from(code).ok()).unwrap_or(1)),
                Err(error) => {
                    eprintln!("ERROR: galaius-front: cannot start {}: {error}", self.cli.display());
                    ExitCode::from(127)
                }
            }
        }
    }
}

/// Whether the store names another active runtime than the one at `root`.
#[cfg(target_os = "linux")]
pub fn left_behind(root: &Path) -> bool {
    let pointer = store_folder().and_then(|store| std::fs::read(store.join("current.json")).ok());
    let pointer: Option<serde_json::Value> = pointer.and_then(|raw| serde_json::from_slice(&raw).ok());
    let active = pointer.as_ref().and_then(|pointer| pointer.get("active")).and_then(serde_json::Value::as_str);
    active.and_then(|active| Path::new(active).canonicalize().ok()).is_some_and(|active| root.canonicalize().map_or(true, |root| root != active))
}

/// `RuntimeStore.default().root`: `GALAIUS_RUNTIMES`, else `<data folder>/runtimes`.
fn store_folder() -> Option<PathBuf> {
    if let Some(store) = std::env::var_os("GALAIUS_RUNTIMES").filter(|value| !value.is_empty()) {
        return Some(PathBuf::from(store));
    }
    let data = match std::env::var_os("XDG_DATA_HOME").filter(|value| !value.is_empty()) {
        Some(data) => PathBuf::from(data),
        None => PathBuf::from(std::env::var_os("HOME")?).join(".local/share"),
    };
    Some(data.join("galaius/runtimes"))
}
