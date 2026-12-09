//! `line wait`: the native waiter holding one queued spawn's place, with no Python process while the run may not start.
//!
//! It looks as the lean waiter does (`line::verdict`).  Where that one would start a full Python waiter, this one first
//! asks the line's own gates; only when they let the run start does it start the full waiter, which decides as it always
//! did and hands the place back when it must still wait.  This program starts no run and rewrites no place.
//!
//! A gate held here and open for Python would delay a start, so it never lasts: past `native_recheck_seconds` of holding,
//! the full waiter looks anyway, and at once when a place ahead names a holder that has ended (`line::orphan_ahead`).  A
//! gate open here and held for Python costs one full look, each next one further apart.

use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::{Command as Program, ExitCode};
use std::time::Duration;

use serde::Deserialize;

use crate::folder::AgentsFolder;
use crate::gate::{Gate, Hold, Subject};
use crate::line::{self, Place, Ready, Verdict};
use crate::memory::{MemoryGate, SoftMemory};
use crate::places::{Places, Records};
use crate::records::valid_id;
use crate::rules::RULES;

/// `spawn_line.LineGates`: what the gates read, as the process starting this waiter reads it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Gates {
    limit: usize,
    memory: Option<SoftMemory>,
    agents: PathBuf,
    web_runs: PathBuf,
}

/// The command lines of `line`, started by galaius itself and never typed:
/// `line wait RUN_ID GATES PYTHON` holds the place; `line gate RUN_ID GATES` says what the gates answer now.
#[derive(Debug)]
pub enum Command {
    Wait { run_id: String, gates: Gates, python: OsString },
    Gate { run_id: String, gates: Gates },
}

impl Command {
    /// None for every other command line; Err for a `line` one this build cannot read.
    pub fn parse(argv: &[OsString]) -> Option<Result<Self, String>> {
        let [first, verb, rest @ ..] = argv else { return None };
        if first != "line" || !(verb == "wait" || verb == "gate") {
            return None;
        }
        Some(Self::read(verb == "wait", rest))
    }

    fn read(wait: bool, rest: &[OsString]) -> Result<Self, String> {
        let usage = || "usage: line wait RUN_ID GATES PYTHON | line gate RUN_ID GATES".to_owned();
        let [run_id, gates, python @ ..] = rest else { return Err(usage()) };
        let run_id = run_id.to_str().filter(|id| valid_id(id)).ok_or_else(usage)?.to_owned();
        let gates = gates.to_str().ok_or_else(usage)?;
        let gates: Gates = serde_json::from_str(gates).map_err(|error| format!("unreadable gates: {error}"))?;
        match python {
            [python] if wait => Ok(Self::Wait { run_id, gates, python: python.clone() }),
            [] if !wait => Ok(Self::Gate { run_id, gates }),
            _ => Err(usage()),
        }
    }

    pub fn run(self) -> ExitCode {
        match self {
            Self::Wait { run_id, gates, python } => match Watch::open(gates) {
                Ok(watch) => Waiter { run_id, watch }.hold(&python),
                // A registry this program will not open: the full waiter holds the place itself.
                Err(why) => {
                    eprintln!("galaius-front: {why}; the full waiter holds this place");
                    full_waiter_instead(&python, &run_id)
                }
            },
            Self::Gate { run_id, gates } => match Watch::open(gates) {
                Ok(watch) => {
                    let answer = Waiter { run_id, watch }.answer(now());
                    println!("{}", answer.map_or_else(|| "starts".to_owned(), |hold| hold.to_string()));
                    ExitCode::SUCCESS
                }
                Err(why) => {
                    eprintln!("ERROR: galaius-front: {why}");
                    ExitCode::FAILURE
                }
            },
        }
    }
}

pub fn now() -> f64 {
    std::time::UNIX_EPOCH.elapsed().map_or(0.0, |since| since.as_secs_f64())
}

/// `python -P -m galaius.agents.spawn_line RUN_ID …`, this process's environment, folder and error output its own.
fn full_waiter(python: &OsString, run_id: &str) -> Program {
    let mut command = Program::new(python);
    command.args(["-P", "-m", "galaius.agents.spawn_line", run_id]);
    command
}

/// Becomes the full waiter; returns only when it cannot.
fn full_waiter_instead(python: &OsString, run_id: &str) -> ExitCode {
    use std::os::unix::process::CommandExt;
    let error = full_waiter(python, run_id).exec();
    eprintln!("ERROR: galaius-front: cannot start {}: {error}", Path::new(python).display());
    ExitCode::from(127)
}

/// This computer's line as its gates see it: the registry, what the gates read, and the records already looked at.
pub struct Watch {
    pub gates: Gates,
    pub folder: AgentsFolder,
    pub records: Records,
}

impl Watch {
    /// Err names a registry this program will not open: Python then waits itself.
    pub fn open(gates: Gates) -> Result<Self, String> {
        let home = std::env::var_os("HOME").map(PathBuf::from).ok_or("no home folder")?;
        let folder = AgentsFolder::open(&home, &gates.agents).map_err(|error| format!("cannot open {}: {error}", gates.agents.display()))?;
        Ok(Self { gates, folder, records: Records::default() })
    }

    pub fn state(&self, name: &str) -> Option<Option<Vec<u8>>> {
        self.folder.read(&format!("#{name}.state")).ok()
    }

    /// The line as stored; None when it cannot be read.
    pub fn line(&self) -> Option<Vec<Place>> {
        Place::line(self.state(&RULES.line.state)?.as_deref())
    }

    /// The gates a run waiting for a place passes, memory then places, for one look at `line`.
    pub fn gates_on<'a>(&'a mut self, line: &'a [Place], now: f64) -> (Option<MemoryGate<'a>>, Places<'a>) {
        let memory = self.gates.memory.as_ref().map(|limits| MemoryGate { limits, folder: &self.folder, now });
        let places =
            Places { folder: &self.folder, records: &mut self.records, line, limit: self.gates.limit, web_runs: &self.gates.web_runs, now, at_work: None };
        (memory, places)
    }
}

struct Waiter {
    run_id: String,
    watch: Watch,
}

impl Waiter {
    /// Why this run may not start now, asked of the gates; None when they let it, or cannot tell (the full waiter then
    /// judges).  First in line and held, it publishes who may start ahead of the line, as the full waiter does.
    fn held_back(&mut self, line: &[Place], now: f64) -> Option<Hold> {
        let mine = line.iter().find(|place| place.run_id() == Some(self.run_id.as_str()))?;
        if mine.unqueued() {
            return None; // neither a place nor the memory holds it: the full waiter starts it at once
        }
        let first = line::head(line).is_some_and(|head| head.run_id() == mine.run_id());
        let who = Subject { parent: mine.parent(), first };
        let limit = self.watch.gates.limit;
        let mut gates = self.watch.gates_on(line, now);
        if !mine.queued() {
            // Held at launch: only a hold of the memory alone is asked here, every other cause by the full waiter.
            return if mine.held_for_memory() { gates.0.check(&who) } else { None };
        }
        if line::orphan_ahead(line, &self.run_id) {
            return None;
        }
        let hold = gates.check(&who)?;
        if first {
            let ids: Vec<&str> = match (hold, gates.1.at_work()) {
                (Hold::Places, Ok(at_work)) => line
                    .iter()
                    .filter(|place| place.queued() && at_work.fits(&Subject { parent: place.parent(), first: false }, limit))
                    .filter_map(Place::run_id)
                    .collect(),
                _ => Vec::new(), // past the memory limit no turn starts, a shared place's neither
            };
            drop(gates);
            // A publication that cannot be written leaves the others to find the line stale.
            let _ = self
                .watch
                .folder
                .shared_state(&RULES.line.ready_state, |raw| Ok(((), Ready::read(raw.as_deref()).outdated(now, &ids).then(|| Ready::write(now, &ids)))));
        }
        Some(hold)
    }

    fn answer(&mut self, now: f64) -> Option<Hold> {
        let line = self.watch.line()?;
        self.held_back(&line, now)
    }

    /// Holds the place until it is gone or the full waiter ends it; the exit code ends the process.
    fn hold(mut self, python: &OsString) -> ExitCode {
        let rules = &RULES.line;
        let poll = Duration::from_secs_f64(rules.poll_seconds);
        let mut since = now();
        // Since when its gates have held it here with no full look.
        let mut held_since: Option<f64> = None;
        // Full looks in a row that found it still waiting.
        let mut refused = 0_u32;
        loop {
            let at = now();
            let line = self.watch.line();
            let ready = Ready::read(self.watch.state(&rules.ready_state).flatten().as_deref());
            match line::verdict(line.as_deref(), &ready, &self.run_id, at, since) {
                Verdict::Gone => return ExitCode::SUCCESS,
                Verdict::Sleep => {
                    std::thread::sleep(poll);
                    continue;
                }
                Verdict::Wake => {}
            }
            if line.is_some_and(|line| self.held_back(&line, at).is_some()) {
                refused = 0;
                if at - *held_since.get_or_insert(at) < rules.native_recheck_seconds {
                    std::thread::sleep(poll);
                    continue;
                }
            }
            held_since = None;
            let waiter = std::process::id().to_string();
            let ended = match full_waiter(python, &self.run_id).args(["--yields", &waiter, "--once"]).status() {
                Ok(ended) => ended,
                Err(error) => {
                    eprintln!("ERROR: galaius-front: cannot start {}: {error}", Path::new(python).display());
                    return ExitCode::from(127);
                }
            };
            if ended.code() != Some(rules.yielded_exit) {
                // Started, gone, or failed: its place says which.
                return ExitCode::from(ended.code().and_then(|code| u8::try_from(code).ok()).unwrap_or(1));
            }
            since = now();
            refused = refused.saturating_add(1);
            std::thread::sleep(pause(refused));
        }
    }
}

/// The pause after the `refused`-th full look in a row that found the run still waiting: the poll, doubled each time.
fn pause(refused: u32) -> Duration {
    let seconds = RULES.line.poll_seconds * 2_f64.powi(refused.saturating_sub(1).min(16) as i32);
    Duration::from_secs_f64(seconds.min(RULES.line.native_backoff_max_seconds))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn words(words: &[&str]) -> Vec<OsString> {
        words.iter().map(OsString::from).collect()
    }

    const GATES: &str = r#"{"limit":2,"memory":null,"agents":"/h/agents","web_runs":"/h/web.json"}"#;

    #[test]
    fn only_its_own_command_lines_are_taken() {
        assert!(Command::parse(&words(&["agents", "wait", "a"])).is_none());
        assert!(Command::parse(&words(&["line", "list"])).is_none());
        assert!(matches!(Command::parse(&words(&["line", "wait", "r", GATES, "/py"])), Some(Ok(Command::Wait { .. }))));
        assert!(matches!(Command::parse(&words(&["line", "gate", "r", GATES])), Some(Ok(Command::Gate { .. }))));
        for refused in [
            &["line", "wait", "r", GATES][..],
            &["line", "gate", "r", GATES, "/py"],
            &["line", "wait", "../r", GATES, "/py"],
            &["line", "wait", "r", "{}", "/py"],
            &["line", "wait"],
        ] {
            assert!(matches!(Command::parse(&words(refused)), Some(Err(_))), "{refused:?}");
        }
    }

    #[test]
    fn refused_looks_grow_apart_up_to_the_cap() {
        let seconds: Vec<f64> = (1..=7).map(|refused| pause(refused).as_secs_f64()).collect();
        assert_eq!(seconds, [3.0, 6.0, 12.0, 24.0, 48.0, 60.0, 60.0]);
        assert_eq!(pause(u32::MAX).as_secs_f64(), 60.0);
    }
}
