//! The app updates itself from the server it opens: `GET /install/desktop/index.json` names the installer of each system
//! with its sha256 and the release signer's signature over this system, that version and that sha256 (`signed.rs`). A
//! later version than this program's, signed, is fetched, checked against that sha256, and kept for the next start; an
//! offer without that signature is left alone (the server cannot vouch for what it serves). Nothing asks for a
//! password: on Linux the program is read out of the .deb into the person's own folder and the installed one hands
//! over to it at start; on Windows the setup (installed for the person alone) runs silently at the next start. A kept
//! program that did not get as far as its window once is refused for good, and the installed one opens.

use std::ffi::OsString;
use std::path::{Path, PathBuf};

use galaius_ui_core::client::Server;
use serde::Deserialize;
use sha2::{Digest, Sha256};

use crate::rules::{installer_version, newer};
use crate::signed;

/// This program's version, as its installer names it (the build's `GALAIUS_DESKTOP_VERSION`: the crate's version and
/// the commit's time); a build by hand has the crate's alone.
pub const VERSION: &str = match option_env!("GALAIUS_DESKTOP_VERSION") {
    Some(version) => version,
    None => env!("CARGO_PKG_VERSION"),
};
const SYSTEM: &str = if cfg!(windows) { "windows" } else { "linux" };
const PROGRAM: &str = if cfg!(windows) { "galaius-desktop.exe" } else { "galaius-desktop" };
/// An installer larger than this is not one of ours.
const LARGEST: u64 = 256 << 20;

#[derive(Deserialize)]
struct Installer {
    file: String,
    sha256: String,
    /// The release signer's, base64 (`signed::statement`); a server that carries none offers nothing this app takes.
    #[serde(default)]
    signature: Option<String>,
}

/// Where the fetched versions are kept: one folder per version.
fn kept_folder() -> Option<PathBuf> {
    Some(dirs::data_dir()?.join("galaius").join("desktop").join("versions"))
}

/// The newest kept version later than this program's, and its file.
fn kept() -> Option<(String, PathBuf)> {
    let mut found: Option<(String, PathBuf)> = None;
    for entry in std::fs::read_dir(kept_folder()?).ok()?.flatten() {
        let Ok(version) = entry.file_name().into_string() else { continue };
        let file = entry.path().join(if cfg!(windows) { "setup.exe" } else { PROGRAM });
        if file.is_file() && newer(&version, found.as_ref().map_or(VERSION, |(held, _)| held)) {
            found = Some((version, file));
        }
    }
    found
}

/// Whether a later version is kept, for the next time he opens the app.
pub fn waits() -> bool {
    kept().is_some()
}

/// A later kept version takes this program's place, started with `words` (never returns then). A kept version that was
/// tried once and never said it started well is refused instead.
pub fn hand_over(words: &[OsString]) {
    let Some((_, file)) = kept() else { return };
    let Some(folder) = file.parent() else { return };
    if std::env::current_exe().ok().is_some_and(|own| own == file) {
        return;
    }
    let (tried, well) = (folder.join("tried"), folder.join("well"));
    if tried.exists() && !well.exists() {
        refuse(folder);
        return;
    }
    if std::fs::write(&tried, b"").is_err() {
        return;
    }
    #[cfg(unix)]
    {
        // The same process becomes the kept program; back here only when it could not start.
        let failed = std::os::unix::process::CommandExt::exec(std::process::Command::new(&file).args(words));
        eprintln!("galaius-desktop: the kept version did not start ({failed}); this one opens");
        refuse(folder);
    }
    #[cfg(windows)]
    {
        // The setup replaces the program once this one has ended, then opens it (`/S`: no question).
        // Never marked « well »: a setup that changed nothing is dropped at the start after, and this program opens.
        let _ = well;
        if std::process::Command::new(&file).arg("/S").spawn().is_ok() {
            std::process::exit(0);
        }
        refuse(folder);
    }
}

/// A kept version that did not start: its file goes and its folder says so, so it is neither tried nor fetched again
/// (the version after it is).
fn refuse(folder: &Path) {
    for name in [PROGRAM, "setup.exe"] {
        let _ = std::fs::remove_file(folder.join(name));
    }
    let _ = std::fs::write(folder.join("refused"), b"");
}

/// Said once this start has its window and its web view: a kept version that got there is kept, and the older ones go.
pub fn started_well() {
    let Some(folder) = kept_folder() else { return };
    let own = std::env::current_exe().ok().filter(|own| own.starts_with(&folder)).and_then(|own| own.parent().map(Path::to_owned));
    if let Some(own) = &own {
        let _ = std::fs::write(own.join("well"), b"");
    }
    for entry in std::fs::read_dir(&folder).into_iter().flatten().flatten() {
        if Some(entry.path()) != own && entry.file_name().to_str().is_some_and(|version| !newer(version, VERSION)) {
            let _ = std::fs::remove_dir_all(entry.path());
        }
    }
}

/// The computer's own Galaius program, run with `words` until it ends; None where there is no such program.
pub fn pc_program(words: &[&str]) -> Option<std::process::Output> {
    let program = if cfg!(windows) { "galaius.exe" } else { "galaius" };
    // A program opened from the desktop's menu may not have the person's own folder on its path.
    let own = dirs::home_dir().map(|home| home.join(".local").join("bin").join(program));
    [Some(PathBuf::from(program)), own].into_iter().flatten().find_map(|program| {
        let mut command = std::process::Command::new(program);
        command.args(words).stdin(std::process::Stdio::null());
        // No console beside the app (CREATE_NO_WINDOW).
        #[cfg(windows)]
        std::os::windows::process::CommandExt::creation_flags(&mut command, 0x0800_0000);
        command.output().ok()
    })
}

/// The computer's own Galaius program is asked to set the later version up: it proves the installer on this computer
/// (who built it, from which source), which this app cannot. Whether it did; false too where there is no such program.
pub fn by_pc_program() -> bool {
    pc_program(&["upgrade", "desktop"]).is_some_and(|done| done.status.success() && String::from_utf8_lossy(&done.stdout).contains(" set up in "))
}

/// Looks for a later version once, off the window's thread, and keeps it for the next start. Says what it did on stderr.
pub fn look(server: Server) {
    std::thread::spawn(move || match fetch(&server) {
        Ok(Some(version)) => eprintln!("galaius-desktop: version {version} is kept; the next start opens it"),
        Ok(None) => {}
        Err(why) => eprintln!("galaius-desktop: no update this time ({why})"),
    });
}

/// An installer exists for Linux (.deb) and Windows (setup): elsewhere there is nothing to fetch.
#[cfg(not(any(windows, target_os = "linux")))]
fn fetch(_: &Server) -> Result<Option<String>, String> {
    Ok(None)
}

#[cfg(any(windows, target_os = "linux"))]
fn fetch(server: &Server) -> Result<Option<String>, String> {
    let said = |error: &dyn std::fmt::Display| error.to_string();
    let index: std::collections::HashMap<String, Installer> =
        ureq::get(&format!("{}/install/desktop/index.json", server.as_str())).call().map_err(|e| said(&e))?.body_mut().read_json().map_err(|e| said(&e))?;
    let Some(installer) = index.get(SYSTEM) else { return Ok(None) };
    let Some(version) = installer_version(&installer.file) else { return Ok(None) };
    if !newer(version, kept().as_ref().map_or(VERSION, |(held, _)| held)) {
        return Ok(None);
    }
    let folder = kept_folder().ok_or("no folder to keep it in")?.join(version);
    if folder.join("refused").exists() {
        return Ok(None);
    }
    // Before one byte of it is fetched: the release signer signed this version of this system with this sha256.
    if !installer.signature.as_deref().is_some_and(|signature| signed::by_release_signer(SYSTEM, version, &installer.sha256, signature)) {
        return Err(format!("version {version} is offered without the release signer's signature"));
    }
    let bytes = ureq::get(&format!("{}/install/desktop/{SYSTEM}", server.as_str()))
        .call()
        .map_err(|e| said(&e))?
        .body_mut()
        .with_config()
        .limit(LARGEST)
        .read_to_vec()
        .map_err(|e| said(&e))?;
    let found: String = Sha256::digest(&bytes).iter().map(|byte| format!("{byte:02x}")).collect();
    if !found.eq_ignore_ascii_case(&installer.sha256) {
        return Err("the installer is not the one the server named".into());
    }
    #[cfg(target_os = "linux")]
    let (name, body) = (PROGRAM, program_of(&bytes)?);
    #[cfg(windows)]
    let (name, body) = ("setup.exe", bytes);
    std::fs::create_dir_all(&folder).map_err(|e| said(&e))?;
    // Written beside its name, then renamed: a start never finds half a program.
    let partial = folder.join(format!("{name}.partial"));
    std::fs::write(&partial, body).map_err(|e| said(&e))?;
    #[cfg(unix)]
    std::fs::set_permissions(&partial, std::os::unix::fs::PermissionsExt::from_mode(0o755)).map_err(|e| said(&e))?;
    std::fs::rename(&partial, folder.join(name)).map_err(|e| said(&e))?;
    Ok(Some(version.to_owned()))
}

/// The program inside a .deb: an `ar` archive whose `data.tar.xz` holds `./usr/bin/galaius-desktop`.
#[cfg(target_os = "linux")]
pub fn program_of(deb: &[u8]) -> Result<Vec<u8>, String> {
    let mut rest = deb.strip_prefix(b"!<arch>\n").ok_or("not a .deb")?;
    let data = loop {
        let header = rest.get(..60).ok_or("no data in the .deb")?;
        let field = |from: usize, to: usize| std::str::from_utf8(&header[from..to]).map(str::trim).unwrap_or("");
        let size: usize = field(48, 58).parse().map_err(|_| "a .deb member with no size")?;
        let body = rest.get(60..60 + size).ok_or("a .deb cut short")?;
        if field(0, 16).trim_end_matches('/') == "data.tar.xz" {
            break body;
        }
        rest = rest.get(60 + size + size % 2..).ok_or("no data in the .deb")?;
    };
    let mut tar = Vec::new();
    lzma_rs::xz_decompress(&mut std::io::BufReader::new(data), &mut tar).map_err(|error| format!("the .deb does not unpack ({error:?})"))?;
    let mut archive = tar::Archive::new(tar.as_slice());
    for entry in archive.entries().map_err(|e| e.to_string())? {
        let mut entry = entry.map_err(|e| e.to_string())?;
        if entry.path().is_ok_and(|path| path.as_ref() == Path::new("./usr/bin").join(PROGRAM)) {
            let mut program = Vec::new();
            std::io::Read::read_to_end(&mut entry, &mut program).map_err(|e| e.to_string())?;
            return Ok(program);
        }
    }
    Err("no program in the .deb".into())
}

#[cfg(all(test, target_os = "linux"))]
mod tests {
    use super::*;

    #[test]
    fn a_file_that_is_no_deb_gives_no_program() {
        assert!(program_of(b"").is_err());
        assert!(program_of(b"!<arch>\n").is_err());
        assert!(program_of(b"!<arch>\ndebian-binary/  0           0     0     100644  9999999   `\n2.0\n").is_err());
    }
}
