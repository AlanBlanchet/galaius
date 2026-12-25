//! `agents wait`: the waiting, without a Python process.
//!
//! The front decides only WHEN to hand over; Python says what the result is.  It keeps waiting only while a run named
//! is certainly still at work (`RunRecord::at_work`), a strict subset of what Python calls pending
//! (`handback._pending`, `registry.relaunch_pending`), and no message may be waiting for the run asking.  So it hands
//! over early (Python then goes on waiting itself, as today) or on time, save for the differences `rust/README.md`
//! lists.  Anything it does not understand or cannot read hands over at once.

use std::ffi::OsString;
use std::io::Read;
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use signal_hook::consts::SIGINT;

use crate::aside;
use crate::folder::{agents_path, AgentsFolder};
use crate::records::{Queue, RunRecord, Stored};
use crate::rules::RULES;

#[derive(Debug, PartialEq)]
pub struct Command {
    ids: Vec<String>,
    timeout: f64,
}

impl Command {
    /// `agents wait ID… [--timeout S | --timeout=S]`; None for every other form (help, other options), left to Python.
    pub fn parse(argv: &[OsString]) -> Option<Self> {
        let words: Vec<&str> = argv.iter().map(|word| word.to_str()).collect::<Option<_>>()?;
        let ["agents", "wait", rest @ ..] = words.as_slice() else { return None };
        let (mut ids, mut timeout) = (Vec::new(), None);
        let mut words = rest.iter();
        while let Some(word) = words.next() {
            let value = match word.strip_prefix("--timeout") {
                Some("") => *words.next()?,
                Some(joined) => joined.strip_prefix('=')?,
                None if word.starts_with('-') => return None,
                None => {
                    ids.push((*word).to_owned());
                    continue;
                }
            };
            let seconds: f64 = value.parse().ok().filter(|seconds: &f64| seconds.is_finite() && *seconds >= 0.0)?;
            if timeout.replace(seconds).is_some() {
                return None;
            }
        }
        (!ids.is_empty()).then(|| Self { ids, timeout: timeout.unwrap_or(RULES.wait_default_timeout) })
    }
}

/// How the front's part of a wait ends.
pub enum End {
    /// The Python CLI is handed this command line, with this beside it in its environment.
    Python { argv: Vec<OsString>, env: Vec<(&'static str, String)> },
    /// Interrupted (SIGINT): ends here, as the Python wait does.
    Interrupted,
}

/// Whether this PC sets one of `settings` (those this front knows at their defaults only), in the environment or in a settings
/// file the CLI reads: the user's `config.env`, or a `.env` of the working folder or one of its three parents.  An
/// unreadable file counts as setting.
pub fn configured(home: &Path, settings: &[String]) -> bool {
    let named = |text: &str| {
        let text = text.to_ascii_uppercase();
        settings.iter().any(|setting| text.contains(&setting.to_ascii_uppercase()))
    };
    let environment = std::env::vars_os().any(|(name, _)| named(&name.to_string_lossy()));
    let folders = std::env::current_dir().map(|here| here.ancestors().take(4).map(|folder| folder.join(".env")).collect::<Vec<_>>());
    let Ok(mut files) = folders else { return true };
    files.push(home.join(".galaius/config.env"));
    environment
        || files.iter().any(|file| match std::fs::read(file) {
            Ok(bytes) => named(&String::from_utf8_lossy(&bytes)),
            Err(error) => !matches!(error.kind(), std::io::ErrorKind::NotFound | std::io::ErrorKind::NotADirectory),
        })
}

/// `UserPaths.config()`.
pub fn config_folder(home: &Path) -> PathBuf {
    std::env::var_os("XDG_CONFIG_HOME").filter(|value| !value.is_empty()).map_or_else(|| home.join(".config"), PathBuf::from).join("galaius")
}

/// A runtime counts as in use while a process's program path (`argv[0]`) lies inside it, and is pruned otherwise
/// (`RuntimeStore.in_use`): a front started through a link outside the store restarts itself under its real path, so
/// the Python it hands over to is still there ten minutes later.  False when that cannot be done: no waiting here then.
fn keeps_its_runtime(argv: &[OsString]) -> bool {
    use std::os::unix::process::CommandExt;
    let Ok(program) = std::env::current_exe() else { return false };
    if std::env::args_os().next().as_deref() == Some(program.as_os_str()) {
        return true;
    }
    // Returns only on failure.
    let _ = std::process::Command::new(&program).arg0(&program).args(argv).exec();
    false
}

/// SIGINT as this process hears it: asked at any time, and waking a sleep at once.  Never heard where the process was
/// started ignoring it (`nohup`, a background job), which the Python it hands over to then keeps ignoring.
struct Interrupt {
    raised: Arc<AtomicBool>,
    woken: UnixStream,
    /// The signal's end of `woken`, held open while nothing is registered so that a sleep never ends on a closed pipe.
    _waker: UnixStream,
}

impl Interrupt {
    fn listen() -> std::io::Result<Self> {
        let (woken, waker) = UnixStream::pair()?;
        let raised = Arc::new(AtomicBool::new(false));
        let ignored = std::fs::read_to_string("/proc/self/status")
            .ok()
            .and_then(|status| status.lines().find_map(|line| u64::from_str_radix(line.strip_prefix("SigIgn:")?.trim(), 16).ok()))
            .is_none_or(|mask| mask & (1 << (SIGINT - 1)) != 0);
        if !ignored {
            // The flag first: it is raised by the time the pipe wakes a sleeper.
            signal_hook::flag::register(SIGINT, Arc::clone(&raised))?;
            signal_hook::low_level::pipe::register(SIGINT, waker.try_clone()?)?;
        }
        Ok(Self { raised, woken, _waker: waker })
    }

    fn raised(&self) -> bool {
        self.raised.load(Ordering::Relaxed)
    }

    /// Sleeps `span`; whether no interrupt has come.
    fn pause(&mut self, span: Duration) -> bool {
        self.sleep(span);
        !self.raised()
    }

    /// Forgets the interrupt heard, so that only a further one counts.
    fn heard(&mut self) -> std::io::Result<()> {
        self.raised.store(false, Ordering::Relaxed);
        self.woken.set_nonblocking(true)?;
        while matches!(self.woken.read(&mut [0; 8]), Ok(read) if read > 0) {}
        self.woken.set_nonblocking(false)
    }

    /// Sleeps `span`, less if interrupted.
    fn sleep(&mut self, span: Duration) {
        let until = Instant::now() + span;
        while !self.raised() {
            let Some(left) = until.checked_duration_since(Instant::now()).filter(|left| !left.is_zero()) else { return };
            if self.woken.set_read_timeout(Some(left)).is_err() {
                return std::thread::sleep(left);
            }
            // Woken by the signal, the timeout, or an interrupted read: the loop tells which.
            let _ = self.woken.read(&mut [0]);
        }
    }
}

pub fn run(asked: &Command, argv: &[OsString]) -> End {
    // Nothing waited: Python gets the command line exactly as given.
    let as_given = || End::Python { argv: argv.to_vec(), env: Vec::new() };
    if !keeps_its_runtime(argv) {
        return as_given();
    }
    let Some(home) = std::env::var_os("HOME").map(PathBuf::from).filter(|home| !configured(home, &RULES.settings_read_at_default)) else { return as_given() };
    let Ok(folder) = AgentsFolder::open(&home, &agents_path(&home)) else { return as_given() };
    // No way to hear an interrupt: Python waits.
    let Ok(mut interrupt) = Interrupt::listen() else { return as_given() };
    let started = Instant::now();
    let waiting = wait(&folder, &home, asked, started, &mut interrupt);
    if interrupt.raised() {
        // As Python's way out, which waits for the list's lock until a further interrupt; an entry left open dies with
        // this process.
        if let (Some(asker), Ok(())) = (&waiting.set_aside, interrupt.heard()) {
            let _ = aside::leave(&folder, asker, &mut |span| interrupt.pause(span));
        }
        return End::Interrupted;
    }
    if !waiting.waited && waiting.set_aside.is_none() {
        return as_given();
    }
    let remaining = (asked.timeout - started.elapsed().as_secs_f64()).max(0.0);
    let argv = ["agents", "wait"]
        .into_iter()
        .map(str::to_owned)
        .chain(asked.ids.iter().cloned())
        .chain(["--timeout".to_owned(), format!("{remaining:.3}")])
        .map(OsString::from)
        .collect();
    // `handback.FrontWait`.
    let said = serde_json::json!({"timeout": asked.timeout, "stepped_aside": waiting.set_aside.is_some()});
    End::Python { argv, env: vec![(RULES.front_wait_variable.as_str(), said.to_string())] }
}

#[derive(Default)]
struct Waiting {
    /// Some time was spent waiting here.
    waited: bool,
    /// The run asking, once its place was given back.
    set_aside: Option<String>,
}

/// Waits while it is certain the wait goes on.
fn wait(folder: &AgentsFolder, home: &Path, asked: &Command, started: Instant, interrupt: &mut Interrupt) -> Waiting {
    let mut waiting = Waiting::default();
    let asker = std::env::var("GALAIUS_RUN_ID").ok().filter(|id| !id.is_empty());
    // The record of the run asking, as it was when the wait began; a missing one is no run to set aside or tell.
    let asker = match asker.map(|id| RunRecord::read(folder, &id)) {
        None => None,
        Some(Ok(record)) => record,
        Some(Err(_)) => return waiting,
    };
    // The runs the ids name, found once: listing the folder at each look cost as much as Python's own wait.  A second run
    // sharing a prefix, made while waiting, is Python's to refuse as ambiguous once this wait hands over.
    let Some(ids) = RunRecord::resolve_all(folder, &asked.ids) else { return waiting };
    let mut looked = false;
    while let Some(runs) = ids.iter().map(|id| RunRecord::own(folder, id)).collect::<Option<Vec<_>>>() {
        if runs.iter().any(|run| run.relaunched_at.is_some()) {
            break;
        }
        let pending: Vec<String> = runs.iter().filter(|run| run.at_work()).map(|run| run.run_id.clone()).collect();
        if pending.is_empty() || started.elapsed().as_secs_f64() >= asked.timeout {
            break;
        }
        if let Some(asker) = &asker {
            match Queue::read(folder, &asker.run_id) {
                Ok(queue) if !queue.as_ref().is_some_and(Queue::may_hold_a_message) => {}
                _ => break,
            }
            if !looked {
                looked = true;
                let Ok(owners) = aside::owners(&config_folder(home).join("machine-agent-runs.json")) else { break };
                let Ok(Some(now)) = RunRecord::read(folder, &asker.run_id) else { break };
                if !aside::exempt(&now, &owners) && crate::process::running(now.pid, now.pid_started) {
                    if aside::enter(folder, &now.run_id, &pending, &mut |span| interrupt.pause(span)).is_err() {
                        break;
                    }
                    waiting.set_aside = Some(now.run_id);
                }
            }
        }
        if !interrupt.pause(Duration::from_secs_f64(RULES.wait_interval_seconds)) {
            break;
        }
        waiting.waited = true;
    }
    waiting
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parse(words: &[&str]) -> Option<Command> {
        Command::parse(&words.iter().map(OsString::from).collect::<Vec<_>>())
    }

    #[test]
    fn the_forms_taken_here() {
        let wait = |ids: &[&str], timeout| Some(Command { ids: ids.iter().map(|id| (*id).to_owned()).collect(), timeout });
        assert_eq!(parse(&["agents", "wait", "a"]), wait(&["a"], 600.0));
        assert_eq!(parse(&["agents", "wait", "a", "b", "--timeout", "4"]), wait(&["a", "b"], 4.0));
        assert_eq!(parse(&["agents", "wait", "--timeout=0.5", "a"]), wait(&["a"], 0.5));
    }

    #[test]
    fn every_other_form_is_pythons() {
        for words in [
            &["agents", "wait"][..],
            &["agents", "wait", "--help"],
            &["agents", "wait", "a", "--timeout"],
            &["agents", "wait", "a", "--timeout", "x"],
            &["agents", "wait", "a", "--timeout", "nan"],
            &["agents", "wait", "a", "--timeout", "inf"],
            &["agents", "wait", "a", "--timeout=-1"],
            &["agents", "wait", "a", "--timeout", "1", "--timeout", "2"],
            &["agents", "wait", "a", "--timeouts", "1"],
            &["agents", "wait", "--run-ids", "a"],
            &["agents", "list"],
            &["wait", "a"],
            &[],
        ] {
            assert_eq!(parse(words), None, "{words:?}");
        }
    }
}
