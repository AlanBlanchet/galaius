//! The agents folder, opened as `galaius.agents.registry` opens it: reached from the user's home with no link on the
//! way, every file a regular file of mode 0600, a shared state file replaced whole under its own lock.

use std::fs::File;
use std::io::{self, Read, Seek, Write};
use std::os::fd::OwnedFd;
use std::path::{Component, Path, PathBuf};
use std::time::Duration;

use rustix::fs::{flock, openat, renameat, statat, unlinkat, AtFlags, FileType, FlockOperation, Mode, OFlags, CWD};

const DIRECTORY: OFlags = OFlags::DIRECTORY.union(OFlags::NOFOLLOW).union(OFlags::CLOEXEC);
/// `NONBLOCK`: a planted named pipe is opened without waiting on it, then refused by its type.
const LEAF: OFlags = OFlags::NOFOLLOW.union(OFlags::CLOEXEC).union(OFlags::NONBLOCK);

/// How soon a lock held elsewhere is tried again by a process that may give up meanwhile.
const LOCK_RETRY: Duration = Duration::from_millis(20);

/// Which file a name holds right now: a file replaced or written again differs (`host.file_stamp.FileStamp`: its inode,
/// size and modification time in nanoseconds).
#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Deserialize)]
pub struct Stamp(u64, i64, i64);

impl Stamp {
    /// Of the file at `path`, links followed, as Python's own; None when it is gone.
    pub fn at(path: &Path) -> Option<Self> {
        use std::os::unix::fs::MetadataExt;
        let info = std::fs::metadata(path).ok()?;
        Some(Self(info.ino(), i64::try_from(info.size()).ok()?, info.mtime().checked_mul(1_000_000_000)?.checked_add(info.mtime_nsec())?))
    }

    /// When the file was last written, in seconds since the epoch.
    pub fn modified(&self) -> f64 {
        self.2 as f64 / 1e9
    }

    /// As Python writes one (`repr` of a `FileStamp`).
    pub fn said(&self) -> String {
        format!("FileStamp(inode={}, size={}, mtime_ns={})", self.0, self.1, self.2)
    }

    /// As Python writes that of a file only its own code adds to (`registry._stream_source`).
    pub fn appended(&self) -> String {
        format!("({}, {})", self.2, self.1)
    }
}

pub struct AgentsFolder {
    pub path: PathBuf,
    directory: OwnedFd,
}

/// `UserPaths.agents()`: `GALAIUS_AGENTS_DIR`, else `~/.galaius/out/agents`.
pub fn agents_path(home: &Path) -> PathBuf {
    match std::env::var_os("GALAIUS_AGENTS_DIR").filter(|value| !value.is_empty()) {
        Some(path) => match Path::new(&path).strip_prefix("~") {
            Ok(rest) => home.join(rest),
            Err(_) => PathBuf::from(path),
        },
        None => home.join(".galaius/out/agents"),
    }
}

impl AgentsFolder {
    /// Opens an existing folder only (this front never creates one): `path` must lie beneath `home`, every folder from
    /// `home` on a real one.
    pub fn open(home: &Path, path: &Path) -> io::Result<Self> {
        let refused = |why: &str| io::Error::new(io::ErrorKind::InvalidInput, why.to_owned());
        let relative = path.strip_prefix(home).map_err(|_| refused("the agents folder is not beneath the home folder"))?;
        let mut directory = openat(CWD, home, DIRECTORY, Mode::empty())?;
        for part in relative.components() {
            let Component::Normal(name) = part else { return Err(refused("the agents folder path is not plain")) };
            directory = openat(&directory, name, DIRECTORY, Mode::empty())?;
        }
        Ok(Self { path: path.to_owned(), directory })
    }

    fn leaf(&self, name: &str, flags: OFlags) -> io::Result<File> {
        let file = File::from(openat(&self.directory, name, flags | LEAF, Mode::from_raw_mode(0o600))?);
        if !file.metadata()?.is_file() {
            return Err(io::Error::new(io::ErrorKind::InvalidData, format!("{name} is not a regular file")));
        }
        Ok(file)
    }

    /// The bytes of file `name`; None when there is none.
    pub fn read(&self, name: &str) -> io::Result<Option<Vec<u8>>> {
        let mut file = match self.leaf(name, OFlags::RDONLY) {
            Ok(file) => file,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(error),
        };
        let mut bytes = Vec::new();
        file.read_to_end(&mut bytes)?;
        Ok(Some(bytes))
    }

    /// File `name`, made when absent, every write to it following what it holds.
    pub fn following(&self, name: &str) -> io::Result<File> {
        self.leaf(name, OFlags::WRONLY | OFlags::APPEND | OFlags::CREATE)
    }

    /// A file of no name, gone with its last descriptor.
    pub fn unnamed(&self) -> io::Result<File> {
        let made = openat(&self.directory, ".", OFlags::RDWR | OFlags::TMPFILE | OFlags::CLOEXEC, Mode::from_raw_mode(0o600));
        // A file system that makes none (some network ones) leaves it in memory.
        let file = made.or_else(|_| rustix::fs::memfd_create("turn", rustix::fs::MemfdFlags::CLOEXEC))?;
        Ok(File::from(file))
    }

    /// The last `most` bytes of file `name`, and whether more stand before them; None when there is none.
    pub fn tail(&self, name: &str, most: u64) -> io::Result<Option<(Vec<u8>, bool)>> {
        let mut file = match self.leaf(name, OFlags::RDONLY) {
            Ok(file) => file,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(error),
        };
        let size = file.metadata()?.len();
        file.seek(io::SeekFrom::Start(size.saturating_sub(most)))?;
        let mut bytes = Vec::new();
        file.read_to_end(&mut bytes)?;
        Ok(Some((bytes, size > most)))
    }

    /// The stamp of file `name`, no link followed; None when there is none or it is no regular file.
    #[allow(clippy::unnecessary_cast)] // `stat`'s field types differ between targets
    pub fn stamp(&self, name: &str) -> io::Result<Option<Stamp>> {
        let info = match statat(&self.directory, name, AtFlags::SYMLINK_NOFOLLOW) {
            Ok(info) => info,
            Err(rustix::io::Errno::NOENT) => return Ok(None),
            Err(error) => return Err(error.into()),
        };
        Ok((FileType::from_raw_mode(info.st_mode) == FileType::RegularFile).then_some(Stamp(
            info.st_ino as u64,
            info.st_size as i64,
            info.st_mtime as i64 * 1_000_000_000 + info.st_mtime_nsec as i64,
        )))
    }

    /// When file `name` was last written, in seconds since the epoch.
    pub fn modified(&self, name: &str) -> io::Result<Option<f64>> {
        Ok(self.stamp(name)?.map(|stamp| stamp.modified()))
    }

    /// The names of the folder's entries, one at a time (a real folder holds tens of thousands).
    pub fn names(&self) -> io::Result<impl Iterator<Item = String>> {
        Ok(std::fs::read_dir(&self.path)?.filter_map(|entry| entry.ok()?.file_name().into_string().ok()))
    }

    /// `registry.shared_state(name)`: `#<name>.state` read, changed and replaced under the exclusive lock of
    /// `#<name>.lock`.  `change` answers None to leave the file as it is.
    pub fn shared_state<T>(&self, name: &str, change: impl FnOnce(Option<Vec<u8>>) -> io::Result<(T, Option<Vec<u8>>)>) -> io::Result<T> {
        self.shared_state_when(name, |lock| Ok(flock(lock, FlockOperation::LockExclusive)?), change)
    }

    /// `shared_state` for a process that must stay able to give up: the lock is tried, and `pause` runs between two
    /// tries until it answers false (`ErrorKind::Interrupted`: nothing read or written).
    pub fn shared_state_unless<T>(
        &self,
        name: &str,
        pause: &mut dyn FnMut(Duration) -> bool,
        change: impl FnOnce(Option<Vec<u8>>) -> io::Result<(T, Option<Vec<u8>>)>,
    ) -> io::Result<T> {
        let tried = |lock: &File| loop {
            match flock(lock, FlockOperation::NonBlockingLockExclusive) {
                Ok(()) => return Ok(()),
                Err(rustix::io::Errno::WOULDBLOCK) if pause(LOCK_RETRY) => {}
                Err(rustix::io::Errno::WOULDBLOCK) => return Err(io::Error::from(io::ErrorKind::Interrupted)),
                Err(error) => return Err(error.into()),
            }
        };
        self.shared_state_when(name, tried, change)
    }

    fn shared_state_when<T>(
        &self,
        name: &str,
        acquire: impl FnOnce(&File) -> io::Result<()>,
        change: impl FnOnce(Option<Vec<u8>>) -> io::Result<(T, Option<Vec<u8>>)>,
    ) -> io::Result<T> {
        let lock = self.leaf(&format!("#{name}.lock"), OFlags::RDWR | OFlags::CREATE)?;
        acquire(&lock)?;
        let state = format!("#{name}.state");
        let (answer, replacement) = change(self.read(&state)?)?;
        if let Some(bytes) = replacement {
            self.replace(&state, &bytes)?;
        }
        Ok(answer) // the lock goes with its descriptor
    }

    /// `bytes` at `name`, whole or not at all; a live file that is a link is refused, never replaced.
    fn replace(&self, name: &str, bytes: &[u8]) -> io::Result<()> {
        if let Ok(info) = statat(&self.directory, name, AtFlags::SYMLINK_NOFOLLOW) {
            if FileType::from_raw_mode(info.st_mode) == FileType::Symlink {
                return Err(io::Error::new(io::ErrorKind::InvalidData, format!("{name} is a link")));
            }
        }
        let nanos = std::time::UNIX_EPOCH.elapsed().map_or(0, |since| since.as_nanos());
        let temporary = format!(".{name}.{}-{nanos:x}.new", std::process::id());
        let written = self.leaf(&temporary, OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL).and_then(|mut file| {
            rustix::fs::fchmod(&file, Mode::from_raw_mode(0o600))?; // whatever the umask
            file.write_all(bytes)?;
            file.sync_all()?;
            renameat(&self.directory, &temporary, &self.directory, name)?;
            Ok(())
        });
        if written.is_err() {
            let _ = unlinkat(&self.directory, &temporary, AtFlags::empty());
        }
        written
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{symlink, PermissionsExt};

    fn folder() -> (tempfile::TempDir, AgentsFolder) {
        let home = tempfile::tempdir().unwrap();
        let path = home.path().join("a/agents");
        std::fs::create_dir_all(&path).unwrap();
        let folder = AgentsFolder::open(home.path(), &path).unwrap();
        (home, folder)
    }

    #[test]
    fn a_folder_outside_home_or_reached_through_a_link_is_refused() {
        let (home, _) = folder();
        let elsewhere = tempfile::tempdir().unwrap();
        assert!(AgentsFolder::open(home.path(), elsewhere.path()).is_err());
        symlink(elsewhere.path(), home.path().join("linked")).unwrap();
        assert!(AgentsFolder::open(home.path(), &home.path().join("linked")).is_err());
        assert!(AgentsFolder::open(home.path(), &home.path().join("a/../a/agents")).is_err());
    }

    #[test]
    fn a_state_is_replaced_whole_with_mode_0600_and_left_alone_when_unchanged() {
        let (_home, folder) = folder();
        assert_eq!(folder.shared_state("s", |raw| Ok((raw, Some(b"[1]".to_vec())))).unwrap(), None);
        let path = folder.path.join("#s.state");
        assert_eq!(std::fs::metadata(&path).unwrap().permissions().mode() & 0o777, 0o600);
        let before = std::fs::metadata(&path).unwrap().modified().unwrap();
        assert_eq!(folder.shared_state("s", |raw| Ok((raw, None))).unwrap(), Some(b"[1]".to_vec()));
        assert_eq!(std::fs::metadata(&path).unwrap().modified().unwrap(), before);
        assert_eq!(folder.names().unwrap().filter(|name| name.ends_with(".new")).count(), 0);
    }

    #[test]
    fn a_lock_held_elsewhere_is_given_up_when_asked_and_taken_once_free() {
        let (_home, folder) = folder();
        let held = folder.leaf("#s.lock", OFlags::RDWR | OFlags::CREATE).unwrap();
        flock(&held, FlockOperation::LockExclusive).unwrap();
        let mut tries = 0;
        let refused = folder.shared_state_unless(
            "s",
            &mut |_| {
                tries += 1;
                tries < 3
            },
            |_| Ok(((), Some(b"[]".to_vec()))),
        );
        assert_eq!((refused.unwrap_err().kind(), tries), (io::ErrorKind::Interrupted, 3));
        assert!(folder.read("#s.state").unwrap().is_none());
        let mut held = Some(held);
        folder
            .shared_state_unless(
                "s",
                &mut |_| {
                    held.take();
                    true
                },
                |_| Ok(((), Some(b"[]".to_vec()))),
            )
            .unwrap();
        assert_eq!(folder.read("#s.state").unwrap().as_deref(), Some(b"[]".as_slice()));
    }

    #[test]
    fn a_linked_state_file_is_never_written_through_nor_read() {
        let (home, folder) = folder();
        let outside = home.path().join("outside");
        std::fs::write(&outside, "keep").unwrap();
        symlink(&outside, folder.path.join("#s.state")).unwrap();
        assert!(folder.shared_state("s", |_| Ok(((), Some(b"[]".to_vec())))).is_err());
        assert_eq!(std::fs::read_to_string(&outside).unwrap(), "keep");
        assert!(folder.read("#s.state").is_err());
    }
}
