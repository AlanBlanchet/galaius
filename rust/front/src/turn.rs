//! A run's turn on this computer: its agent program started, its output following the run's stream, its end collected.

use std::collections::BTreeMap;
use std::fs::File;
use std::io::{self, Write};
use std::os::fd::{FromRawFd, OwnedFd, RawFd};
use std::os::unix::fs::FileExt;
use std::os::unix::process::CommandExt;
use std::process::{Command, Stdio};

use rustix::process::{waitid, Pid, WaitId, WaitIdOptions};
use serde::{Deserialize, Serialize};

use crate::folder::AgentsFolder;

/// How much of the end of an ended turn's error output is kept (`run.record_turn_stderr`).
const ERRORS_KEPT: u64 = 8192;

/// `deciding.Turn`: what settles it once it ends.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Turn {
    pub run_id: String,
    pub item_id: Option<String>,
    pub pid: i32,
    pub raw_index: u64,
    pub lifecycle_token: String,
}

/// `deciding.Host.start`: a turn's program, as Python made its command line.
#[derive(Debug, Deserialize)]
pub struct Start {
    pub run_id: String,
    argv: Vec<String>,
    cwd: String,
    env: BTreeMap<String, String>,
    stdin: Option<String>,
}

/// A child of this process, and its error output.
#[derive(Debug)]
pub struct Child {
    pub pid: i32,
    errors: Option<File>,
}

/// How a child ended.
#[derive(Debug, PartialEq, Eq)]
pub struct Ended {
    /// Its exit code, negative for the signal that ended it (as Python's `Popen` says it); None: it is no child of this
    /// process any more.
    pub code: Option<i32>,
    pub errors: String,
}

impl Child {
    /// `start` as a child leading its own session, its output appended to its run's stream.
    pub fn begin(folder: &AgentsFolder, start: Start) -> io::Result<Self> {
        let Start { run_id, argv, cwd, env, stdin } = start;
        let [program, arguments @ ..] = argv.as_slice() else { return Err(io::ErrorKind::InvalidInput.into()) };
        let errors = folder.unnamed()?;
        let mut command = Command::new(program);
        command.args(arguments).current_dir(cwd).env_clear().envs(env);
        command.stdin(if stdin.is_some() { Stdio::piped() } else { Stdio::null() });
        command.stdout(folder.following(&format!("{run_id}.raw.jsonl"))?).stderr(errors.try_clone()?);
        // SAFETY: the closure runs in the child between fork and exec, where only async-signal-safe calls are allowed:
        // `setsid` is one, and it allocates nothing.  Safe Rust has no stable way to make a child lead its own session.
        unsafe {
            command.pre_exec(|| rustix::process::setsid().map(drop).map_err(io::Error::from));
        }
        let mut child = command.spawn()?;
        if let (Some(mut pipe), Some(text)) = (child.stdin.take(), stdin) {
            // Past what a pipe holds, writing waits for the program to read: never this process's to wait for.  One that
            // ended before reading its turn says so by its stream and exit status.
            std::thread::spawn(move || pipe.write_all(text.as_bytes()));
        }
        let pid = i32::try_from(child.id()).map_err(io::Error::other)?;
        Ok(Self { pid, errors: Some(errors) }) // collected through its pid, like one started before (`adopted`)
    }

    /// Child `pid`, started by the Python this process was before, its error output on descriptor `errors`.
    pub fn adopted(pid: i32, errors: RawFd) -> Self {
        let errors = (errors > 2).then(|| {
            // SAFETY: the Python that became this process (`exec`) left `errors` open for it alone and named it once in what
            // it handed over; nothing else here opened or closes it.  Safe Rust cannot take a descriptor by its number.
            let errors = unsafe { OwnedFd::from_raw_fd(errors) };
            let _ = rustix::io::fcntl_setfd(&errors, rustix::io::FdFlags::CLOEXEC); // no turn started from now on holds it
            File::from(errors)
        });
        Self { pid, errors }
    }

    /// How it ended, collected; None while it runs.
    pub fn ended(&self) -> Option<Ended> {
        let code = match Pid::from_raw(self.pid).map(|pid| waitid(WaitId::Pid(pid), WaitIdOptions::EXITED | WaitIdOptions::NOHANG)) {
            Some(Ok(None)) => return None,
            Some(Ok(Some(status))) => status.exit_status().or_else(|| status.terminating_signal().map(|signal| -signal)),
            Some(Err(_)) | None => None,
        };
        let errors = self.errors.as_ref().and_then(|file| tail(file).ok()).unwrap_or_default();
        Some(Ended { code, errors })
    }
}

fn tail(file: &File) -> io::Result<String> {
    let size = file.metadata()?.len();
    let mut kept = vec![0; usize::try_from(size.min(ERRORS_KEPT)).unwrap_or(0)];
    let from = size - kept.len() as u64;
    file.read_exact_at(&mut kept, from)?;
    Ok(String::from_utf8_lossy(&kept).into_owned())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{Duration, Instant};

    fn run(script: &str, stdin: Option<String>) -> (String, Ended) {
        let (home, folder) = crate::records::tests::folder();
        std::fs::write(folder.path.join("r.raw.jsonl"), "before\n").unwrap();
        let argv = ["/bin/sh", "-c", script].map(str::to_owned).to_vec();
        let env = [("SAID".to_owned(), "é".to_owned())].into();
        let child = Child::begin(&folder, Start { run_id: "r".to_owned(), argv, cwd: home.path().display().to_string(), env, stdin }).unwrap();
        let until = Instant::now() + Duration::from_secs(20);
        let ended = loop {
            if let Some(ended) = child.ended() {
                break ended;
            }
            assert!(Instant::now() < until);
            std::thread::sleep(Duration::from_millis(10));
        };
        assert_eq!(child.ended().unwrap().code, None, "collected once");
        (std::fs::read_to_string(folder.path.join("r.raw.jsonl")).unwrap(), ended)
    }

    #[test]
    fn its_output_follows_the_stream_and_its_end_is_told_as_popen_tells_it() {
        let (stream, ended) = run("echo \"$SAID ${HOME-none}\"; echo boom >&2; exit 3", None);
        assert_eq!(stream, "before\né none\n");
        assert_eq!(ended, Ended { code: Some(3), errors: "boom\n".to_owned() });
        assert_eq!(run("kill -TERM $$", None).1.code, Some(-15));
    }

    #[test]
    fn a_turn_longer_than_a_pipe_reaches_it_whole_and_one_never_read_holds_nothing() {
        let long = "x".repeat(1 << 20);
        assert_eq!(run("wc -c", Some(long.clone())).0.trim(), format!("before\n{}", 1 << 20));
        assert_eq!(run("exit 0", Some(long)).1.code, Some(0));
    }

    #[test]
    fn it_leads_its_own_session_and_a_program_that_cannot_start_says_why() {
        assert_eq!(run("test \"$(ps -o sid= -p $$ | tr -d ' ')\" = $$ && echo leads", None).0, "before\nleads\n");
        let (home, folder) = crate::records::tests::folder();
        let start =
            |argv: &str, cwd: &str| Start { run_id: "r".to_owned(), argv: vec![argv.to_owned()], cwd: cwd.to_owned(), env: BTreeMap::new(), stdin: None };
        let here = home.path().display().to_string();
        assert_eq!(Child::begin(&folder, start("/nowhere/program", &here)).unwrap_err().raw_os_error(), Some(2));
        assert!(Child::begin(&folder, start("/bin/true", "/nowhere")).is_err());
    }

    #[test]
    fn only_the_end_of_a_long_error_output_is_kept() {
        let (_, ended) = run("head -c 20000 /dev/zero | tr '\\0' a >&2; echo end >&2", None);
        assert_eq!(ended.errors.len() as u64, ERRORS_KEPT);
        assert!(ended.errors.ends_with("aend\n"));
    }
}
