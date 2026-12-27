//! A file he saves from Galaius, on his computer: the folder it goes to (his Downloads, or the one he chose), the name it
//! takes there, and what he does with it next: open it, see it in its folder, put it elsewhere. Every window of Galaius on
//! this computer saves this way, by the one choice kept here.

use std::fs;
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use serde::{Deserialize, Serialize};

use crate::client::{config_dir, write_private};

/// Why a file was not saved, or not put where he asked.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Why {
    /// The folder is gone, or takes no file of his.
    Folder,
    /// No room left on the disk.
    Full,
    /// The connection stopped before the end.
    Cut,
    /// The server did not give it.
    Refused,
}

impl Why {
    pub fn of(error: &io::Error) -> Self {
        if matches!(error.kind(), io::ErrorKind::StorageFull | io::ErrorKind::QuotaExceeded) { Self::Full } else { Self::Folder }
    }
}

/// Where his files go on this computer, as he set it.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct Choice {
    /// The folder he chose; None: his Downloads.
    folder: Option<PathBuf>,
    /// He is asked where, each time.
    pub ask: bool,
}

impl Choice {
    fn file() -> Option<PathBuf> {
        Some(config_dir()?.join("window").join("saving.json"))
    }

    pub fn recalled() -> Self {
        Self::file().and_then(|path| fs::read(path).ok()).and_then(|held| serde_json::from_slice(&held).ok()).unwrap_or_default()
    }

    pub fn keep(&self) -> io::Result<()> {
        write_private(&Self::file().ok_or(io::ErrorKind::NotFound)?, &serde_json::to_vec(self)?)
    }

    /// Whether `folder` is his Downloads.
    pub fn downloads(folder: &Path) -> bool {
        downloads().is_some_and(|own| own == folder)
    }

    /// Whether his files go to his Downloads.
    pub fn is_downloads(&self) -> bool {
        self.folder.is_none()
    }

    /// His files go to `folder` from now on.
    pub fn goes(&mut self, folder: PathBuf) {
        self.folder = Some(folder).filter(|folder| !Self::downloads(folder));
    }

    /// The folder files go to, there and taking files. His own chosen folder is never made again when it is gone (a drive
    /// taken out would be a folder of the same name on this disk).
    pub fn folder(&self) -> Result<PathBuf, Why> {
        let folder = match &self.folder {
            Some(chosen) => chosen.clone(),
            None => {
                let own = downloads().ok_or(Why::Folder)?;
                fs::create_dir_all(&own).map_err(|error| Why::of(&error))?;
                own
            }
        };
        takes(&folder).map(|()| folder).map_err(|error| Why::of(&error))
    }

    /// Where a choice of place starts.
    pub fn start(&self) -> Option<PathBuf> {
        self.folder().ok().or_else(dirs::home_dir)
    }
}

/// His Downloads folder as his system names it, `Downloads` in his own where it names none.
fn downloads() -> Option<PathBuf> {
    dirs::download_dir().or_else(|| Some(dirs::home_dir()?.join("Downloads")))
}

/// Whether `folder` takes a file, by writing one.
fn takes(folder: &Path) -> io::Result<()> {
    let tried = folder.join(format!(".galaius-{}", std::process::id()));
    let wrote = fs::write(&tried, [0; 4096]);
    let _ = fs::remove_file(&tried);
    wrote
}

/// The name a file is kept under: the suggested one without its folders, without leading dots (his shell and his desktop
/// read files so named as their own settings), without what a system reads as something else than a name, and without the
/// marks that make a name read backwards (`exe.pdf` for `fdp.exe`); `galaius` when nothing is left.
pub fn plain_name(suggested: &str) -> String {
    let last = suggested.rsplit(['/', '\\']).next().unwrap_or("");
    // Unseen marks are written over, not taken out: `x.l<mark>nk` would come out with an ending nobody checked.
    let unseen = |c| matches!(c, '\u{ad}' | '\u{61c}' | '\u{180e}' | '\u{200b}'..='\u{200f}' | '\u{2028}'..='\u{202e}' | '\u{2060}'..='\u{206f}' | '\u{feff}');
    let plain: String = last.chars().map(|c| if c.is_control() || unseen(c) || "<>:\"|?*".contains(c) { '_' } else { c }).collect();
    let plain = plain.trim().trim_start_matches('.').trim().trim_end_matches(['.', ' ']);
    if plain.is_empty() {
        return "galaius".to_owned();
    }
    // A device of Windows, whatever ending follows.
    let first = plain.split('.').next().unwrap_or("").trim_end().to_ascii_uppercase();
    let numbered = first.strip_prefix("COM").or_else(|| first.strip_prefix("LPT")).is_some_and(|at| at.chars().count() == 1 && at.chars().all(|c| c.is_ascii_digit() || "¹²³".contains(c)));
    let device = numbered || ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"].contains(&first.as_str());
    let plain = if device { format!("_{plain}") } else { plain.to_owned() };
    let plain = plain.as_str();
    // A name longer than a disk takes loses its middle, never its ending.
    let (stem, end) = split(plain);
    let mut stem = stem.to_owned();
    while stem.len() + end.len() > 200 && stem.pop().is_some() {}
    stem + end
}

/// A name's own part and its ending, the dot with the ending.
fn split(name: &str) -> (&str, &str) {
    name.rfind('.').filter(|at| *at > 0 && name.len() - at <= 16).map_or((name, ""), |at| name.split_at(at))
}

/// The name a file was given before the web view numbered it: it gives « plan (1).pdf » where « plan.pdf » is taken, and the
/// file is then no longer known for the one he has. `path`: as the web view would save it.
pub fn unnumbered(path: &Path) -> String {
    let name = path.file_name().unwrap_or_default().to_string_lossy().into_owned();
    numberless(&name).filter(|before| path.with_file_name(before).exists()).unwrap_or(name)
}

/// `name` without the number of a second copy; None: it has none.
fn numberless(name: &str) -> Option<String> {
    let from = name.rfind(" (")?;
    let to = from + name[from..].find(')')?;
    let number = &name[from + 2..to];
    let numbered = !number.is_empty() && number.bytes().all(|byte| byte.is_ascii_digit()) && (to + 1 == name.len() || name[to + 1..].starts_with('.'));
    numbered.then(|| format!("{}{}", &name[..from], &name[to + 1..]))
}

/// `name` without any number a copy was given, wherever it stands in it: what a page may be told of a name before a file has it.
pub fn unmarked(name: &str) -> String {
    let (mut plain, mut rest) = (String::new(), name);
    while let Some(from) = rest.find(" (") {
        let after = &rest[from + 2..];
        let digits = after.bytes().take_while(u8::is_ascii_digit).count();
        let number = digits > 0 && after[digits..].starts_with(')');
        plain.push_str(&rest[..if number { from } else { from + 2 }]);
        rest = if number { &after[digits + 1..] } else { after };
    }
    plain + rest
}

/// A place he chose, and what stood there as he chose it: that alone may be replaced.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Place {
    to: PathBuf,
    stood: Option<(u64, Option<std::time::SystemTime>, u64)>,
}

impl Place {
    pub fn chosen(to: PathBuf) -> Self {
        Self { stood: stands(&to), to }
    }

    /// Where the file goes: there, or under a numbered name beside it when something else stands there since.
    pub fn now(&self) -> PathBuf {
        if stands(&self.to) == self.stood {
            return self.to.clone();
        }
        let name = self.to.file_name().unwrap_or_default().to_string_lossy();
        free(self.to.parent().unwrap_or(Path::new("")), &name, |_| false)
    }
}

/// What stands at `path`: its length, when it was written, and which file it is where the system says so.
fn stands(path: &Path) -> Option<(u64, Option<std::time::SystemTime>, u64)> {
    let there = fs::symlink_metadata(path).ok()?;
    #[cfg(unix)]
    let which = std::os::unix::fs::MetadataExt::ino(&there);
    #[cfg(not(unix))]
    let which = 0;
    Some((there.len(), there.modified().ok(), which))
}

/// Whether both are one file's place on some system: most of them read `Plan.pdf` and `plan.pdf` as one name.
pub fn alike(one: &Path, other: &Path) -> bool {
    one == other || one.to_string_lossy().to_lowercase() == other.to_string_lossy().to_lowercase()
}

/// `name` in `folder`, numbered when a file of that name is there, or is on its way there (`taken`): his is never written
/// over.
pub fn free(folder: &Path, name: &str, taken: impl Fn(&Path) -> bool) -> PathBuf {
    let name = plain_name(name);
    let (stem, end) = split(&name);
    (0..).map(|at| folder.join(if at == 0 { name.clone() } else { format!("{stem} ({at}){end}") })).find(|path| fs::symlink_metadata(path).is_err() && !taken(path)).expect("a free number")
}

/// `bytes` as a file of his named `name`, in `folder`.
pub fn write(folder: &Path, name: &str, bytes: &[u8]) -> Result<PathBuf, Why> {
    let path = free(folder, name, |_| false);
    fs::write(&path, bytes).map(|()| path.clone()).map_err(|error| {
        let _ = fs::remove_file(&path);
        Why::of(&error)
    })
}

/// The file at `from`, at `to` instead: what stood there goes, since he was asked. The file is never lost: it leaves its
/// place once it is whole at the other.
pub fn moved(from: &Path, to: &Path) -> Result<(), Why> {
    if from == to || fs::rename(from, to).is_ok() {
        return Ok(());
    }
    // Another disk: written beside its place first, so a copy cut short stands for no file of his.
    let beside = to.with_file_name(format!(".galaius-{}", std::process::id()));
    let copied = fs::copy(from, &beside).and_then(|_| fs::rename(&beside, to));
    if let Err(error) = copied {
        let _ = fs::remove_file(&beside);
        return Err(Why::of(&error));
    }
    let _ = fs::remove_file(from);
    Ok(())
}

/// Whether both files hold the same bytes.
pub fn same(one: &Path, other: &Path) -> bool {
    fn read(path: &Path) -> io::Result<(u64, io::BufReader<fs::File>)> {
        let file = fs::File::open(path)?;
        Ok((file.metadata()?.len(), io::BufReader::with_capacity(1 << 16, file)))
    }
    let (Ok((long, mut one)), Ok((other_long, mut other))) = (read(one), read(other)) else { return false };
    if long != other_long {
        return false;
    }
    let (mut left, mut right) = (vec![0; 1 << 16], vec![0; 1 << 16]);
    loop {
        let Ok(read) = one.read(&mut left) else { return false };
        if read == 0 {
            return true;
        }
        if other.read_exact(&mut right[..read]).is_err() || left[..read] != right[..read] {
            return false;
        }
    }
}

/// What a press on « Open » opens: documents, pictures, sound, film, text, archives. Anything else may be a program or a
/// script, or be read by one: it is shown in its folder, and starting it is his own act there.
const OPENED: &[&str] = &[
    "pdf", "txt", "md", "csv", "tsv", "json", "yaml", "yml", "log", "rtf", "epub", "docx", "xlsx", "pptx", "odt", "ods", "odp", "eml", "ics", "vcf",
    "png", "jpg", "jpeg", "gif", "webp", "avif", "heic", "bmp", "tif", "tiff", "mp3", "wav", "ogg", "oga", "opus", "m4a", "aac", "flac", "mp4", "m4v", "mov",
    "webm", "mkv", "avi", "zip", "tar", "gz", "tgz", "7z",
];

/// Whether « Open » opens the file at `path` itself.
pub fn opens(path: &Path) -> bool {
    path.extension().and_then(|end| end.to_str()).is_some_and(|end| OPENED.contains(&end.to_ascii_lowercase().as_str()))
}

fn start(command: &mut Command) -> io::Result<std::process::Child> {
    command.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn()
}

/// The file at `path` in the program his system opens it with; one that is not `opens` in its folder.
pub fn open(path: &Path) -> io::Result<()> {
    if !fs::metadata(path)?.is_file() {
        return Err(io::ErrorKind::NotFound.into());
    }
    if !opens(path) {
        return show(path);
    }
    #[cfg(windows)]
    {
        // The very path: `explorer` reads its line its own way, and a comma in a name parts it in two.
        use std::os::windows::ffi::OsStrExt;
        use std::ptr::{null, null_mut};
        use windows_sys::Win32::UI::{Shell::ShellExecuteW, WindowsAndMessaging::SW_SHOWNORMAL};
        let path: Vec<u16> = path.as_os_str().encode_wide().chain([0]).collect();
        // SAFETY: `path` ends with a zero and outlives the call; every other word may be null.
        let done = unsafe { ShellExecuteW(null_mut(), null(), path.as_ptr(), null(), null(), SW_SHOWNORMAL) };
        // Over 32 is its « done ».
        if done as isize <= 32 {
            return Err(io::Error::last_os_error());
        }
    }
    #[cfg(not(windows))]
    reap(start(Command::new(if cfg!(target_os = "macos") { "open" } else { "xdg-open" }).arg(path))?);
    Ok(())
}

/// The program just started ends on a thread of its own: none is left behind it.
fn reap(mut child: std::process::Child) {
    std::thread::spawn(move || drop(child.wait()));
}

/// The folder of the file at `path`, the file chosen in it.
pub fn show(path: &Path) -> io::Result<()> {
    fs::metadata(path)?;
    #[cfg(windows)]
    {
        // Its own way of reading a line: the path in quotes inside the word (a quote is in no name there).
        let mut command = Command::new("explorer");
        std::os::windows::process::CommandExt::raw_arg(&mut command, format!("/select,\"{}\"", path.display()));
        reap(start(&mut command)?);
    }
    #[cfg(target_os = "macos")]
    reap(start(Command::new("open").arg("-R").arg(path))?);
    #[cfg(not(any(windows, target_os = "macos")))]
    {
        let (path, folder) = (path.to_owned(), path.parent().map(Path::to_owned));
        // The desktop's file manager is asked beside the window: one slow to start holds nothing. None: the folder alone.
        std::thread::spawn(move || {
            let asked = start(Command::new("dbus-send").args(["--session", "--print-reply", "--reply-timeout=5000", "--dest=org.freedesktop.FileManager1"]).args([
                "/org/freedesktop/FileManager1".to_owned(),
                "org.freedesktop.FileManager1.ShowItems".to_owned(),
                format!("array:string:{}", address(&path)),
                "string:".to_owned(),
            ]))
            .and_then(|mut child| child.wait());
            if !asked.is_ok_and(|ended| ended.success()) {
                if let Some(folder) = folder {
                    let _ = start(Command::new("xdg-open").arg(folder)).and_then(|mut child| child.wait());
                }
            }
        });
    }
    Ok(())
}

/// `path` as a `file:` address, every byte but the plainest written `%XX`.
#[cfg(not(any(windows, target_os = "macos")))]
fn address(path: &Path) -> String {
    use std::os::unix::ffi::OsStrExt;
    path.as_os_str().as_bytes().iter().fold("file://".to_owned(), |mut said, byte| {
        if byte.is_ascii_alphanumeric() || b"/-_.~".contains(byte) {
            said.push(char::from(*byte));
        } else {
            said.push_str(&format!("%{byte:02X}"));
        }
        said
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn place(name: &str) -> PathBuf {
        let folder = std::env::temp_dir().join(format!("galaius-saved-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&folder);
        fs::create_dir_all(&folder).unwrap();
        folder
    }

    #[test]
    fn a_name_is_one_files_and_reads_as_it_is() {
        for (suggested, kept) in [
            ("rapport.pdf", "rapport.pdf"),
            (".bashrc", "bashrc"),
            ("...profile", "profile"),
            ("../../.config/autostart/x.desktop", "x.desktop"),
            ("C:\\Users\\x\\.ssh\\config", "config"),
            (" . ", "galaius"),
            ("", "galaius"),
            ("..", "galaius"),
            ("notes.txt:hidden.exe", "notes.txt_hidden.exe"),
            ("invoice\u{202e}fdp.exe", "invoice_fdp.exe"),
            ("x.l\u{2060}nk", "x.l_nk"),
            ("con.txt", "_con.txt"),
            ("COM1", "_COM1"),
            ("comb.txt", "comb.txt"),
            ("a\nb.txt", "a_b.txt"),
            ("setup.exe. ", "setup.exe"),
        ] {
            assert_eq!(plain_name(suggested), kept, "{suggested:?}");
        }
        let long = plain_name(&format!("{}.pdf", "é".repeat(400)));
        assert!(long.len() <= 200 && long.ends_with("é.pdf"), "{long}");
    }

    #[test]
    fn a_file_never_leaves_the_folder_nor_is_written_over_his() {
        let folder = place("free");
        assert_eq!(free(&folder, "../../etc/passwd", |_| false), folder.join("passwd"));
        fs::write(folder.join("Plan.pdf"), b"his").unwrap();
        assert_eq!(write(&folder, "Plan.pdf", b"new"), Ok(folder.join("Plan (1).pdf")));
        assert_eq!(fs::read(folder.join("Plan.pdf")).unwrap(), b"his");
        // A link to nowhere is his too: writing « through » it would make a file elsewhere.
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink(folder.join("away/x"), folder.join("link.txt")).unwrap();
            assert_eq!(free(&folder, "link.txt", |_| false), folder.join("link (1).txt"));
        }
        fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn a_number_the_web_view_gave_is_taken_back_and_his_own_is_kept() {
        let folder = place("numbered");
        fs::write(folder.join("plan.v2.pdf"), b"his").unwrap();
        assert_eq!(unnumbered(&folder.join("plan (1).v2.pdf")), "plan.v2.pdf");
        assert_eq!(unnumbered(&folder.join("plan.v2 (12).pdf")), "plan.v2.pdf");
        for own in ["Report (2024).pdf", "plan.v2.pdf", "é (a).pdf", "x (1", "("] {
            assert_eq!(unnumbered(&folder.join(own)), own);
        }
        fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn a_file_put_elsewhere_is_whole_there_or_still_where_it_was() {
        let folder = place("moved");
        let (from, to) = (folder.join("a.txt"), folder.join("b.txt"));
        fs::write(&from, b"words").unwrap();
        assert_eq!(moved(&from, &folder.join("nowhere/b.txt")), Err(Why::Folder));
        assert_eq!(fs::read(&from).unwrap(), b"words");
        assert_eq!(moved(&from, &to), Ok(()));
        assert!(!from.exists() && fs::read(&to).unwrap() == b"words");
        fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn the_same_file_twice_is_known_by_its_bytes() {
        let folder = place("same");
        let write = |name: &str, bytes: &[u8]| {
            let path = folder.join(name);
            fs::write(&path, bytes).unwrap();
            path
        };
        let big = vec![7; 200_000];
        let mut other = big.clone();
        other[199_999] = 8;
        let (one, two, three) = (write("1", &big), write("2", &big), write("3", &other));
        assert!(same(&one, &two) && !same(&one, &three) && !same(&one, &folder.join("gone")));
        fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn a_name_told_early_holds_no_number() {
        for (name, told) in [
            ("facture (1) (1).pdf", "facture.pdf"),
            ("facture (1).pdf", "facture.pdf"),
            ("a (1).b (2).pdf", "a.b.pdf"),
            ("plan (final).pdf", "plan (final).pdf"),
            ("plan ((3).pdf", "plan ((3).pdf"),
            ("été (2", "été (2"),
        ] {
            assert_eq!(unmarked(name), told, "{name:?}");
        }
    }

    #[test]
    fn a_program_is_never_opened() {
        for name in ["a.exe", "a.sh", "a.desktop", "a.AppImage", "a.deb", "a.msi", "a.bat", "a.jar", "a.aab", "a.apk", "a.docm", "a.py", "a.lnk", "a.html", "a.svg", "a.xml", "a", "a.pdf.exe"] {
            assert!(!opens(Path::new(name)), "{name}");
        }
        assert!(opens(Path::new("Plan.PDF")) && opens(Path::new("photo.jpeg")));
    }

    #[test]
    fn a_chosen_folder_that_is_gone_is_said_never_made_again() {
        let folder = place("gone").join("drive");
        let choice = Choice { folder: Some(folder.clone()), ask: false };
        assert_eq!(choice.folder(), Err(Why::Folder));
        assert!(!folder.exists());
        fs::create_dir_all(&folder).unwrap();
        assert_eq!(choice.folder(), Ok(folder.clone()));
        assert_eq!(fs::read_dir(&folder).unwrap().count(), 0, "nothing is left of the try");
        fs::remove_dir_all(folder.parent().unwrap()).unwrap();
    }

    #[cfg(not(any(windows, target_os = "macos")))]
    #[test]
    fn a_files_address_holds_no_word_of_its_own() {
        assert_eq!(address(Path::new("/srv/x/a, b\"é.pdf")), "file:///srv/x/a%2C%20b%22%C3%A9.pdf");
    }
}
