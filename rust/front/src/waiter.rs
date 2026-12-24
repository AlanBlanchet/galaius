//! `line wait`: the native waiter holding one queued spawn's place, with no Python process while the run may not start
//! (`watch::Vigil`).  It starts no run and rewrites no place: the full waiter it wakes does.

use std::ffi::OsString;
use std::path::Path;
use std::process::{Command as Program, ExitCode};
use std::time::Duration;

use crate::line::Verdict;
use crate::records::valid_id;
use crate::resident::{json, Resident};
use crate::rules::RULES;
use crate::watch::{now, Gates, Vigil, Watch};

/// Holds run `run_id`'s place.
#[derive(Debug)]
pub struct Wait {
    run_id: String,
    gates: Gates,
    python: OsString,
}

/// Says what the line's gates answer run `run_id` now.
#[derive(Debug)]
pub struct Ask {
    run_id: String,
    gates: Gates,
}

fn run_id(word: &OsString) -> Result<String, String> {
    word.to_str().filter(|id| valid_id(id)).map(str::to_owned).ok_or_else(|| "unreadable run id".to_owned())
}

impl Resident for Ask {
    const CALL: [&'static str; 2] = ["line", "gate"];
    const TAKES: &'static str = "RUN_ID GATES";

    fn read(words: &[OsString]) -> Result<Self, String> {
        let [run, gates] = words else { return Err(Self::usage()) };
        Ok(Self { run_id: run_id(run)?, gates: json(gates, "gates")? })
    }

    fn run(self) -> ExitCode {
        match Watch::open(self.gates) {
            Ok(mut watch) => {
                let hold = watch.line().and_then(|line| watch.held_back(&self.run_id, &line, now()));
                println!("{}", hold.map_or_else(|| "starts".to_owned(), |hold| hold.to_string()));
                ExitCode::SUCCESS
            }
            Err(why) => {
                eprintln!("ERROR: galaius-front: {why}");
                ExitCode::FAILURE
            }
        }
    }
}

impl Resident for Wait {
    const CALL: [&'static str; 2] = ["line", "wait"];
    const TAKES: &'static str = "RUN_ID GATES PYTHON";

    fn read(words: &[OsString]) -> Result<Self, String> {
        let [run, gates, python] = words else { return Err(Self::usage()) };
        Ok(Self { run_id: run_id(run)?, gates: json(gates, "gates")?, python: python.clone() })
    }

    /// Holds the place until it is gone or the full waiter ends it; the exit code ends the process.
    fn run(self) -> ExitCode {
        let Self { run_id, gates, python } = self;
        let mut watch = match Watch::open(gates) {
            Ok(watch) => watch,
            // A registry this program will not open: the full waiter holds the place itself.
            Err(why) => {
                eprintln!("galaius-front: {why}; the full waiter holds this place");
                return full_waiter_instead(&python, &run_id);
            }
        };
        let mut vigil = Vigil::new(&run_id, true, now());
        loop {
            let line = watch.line();
            match vigil.look(&mut watch, line.as_deref(), now()) {
                Verdict::Gone => return ExitCode::SUCCESS,
                Verdict::Sleep => {
                    std::thread::sleep(Duration::from_secs_f64(RULES.line.poll_seconds));
                    continue;
                }
                Verdict::Wake => {}
            }
            let waiter = std::process::id().to_string();
            let ended = match full_waiter(&python, &run_id).args(["--yields", &waiter, "--once"]).status() {
                Ok(ended) => ended,
                Err(error) => {
                    eprintln!("ERROR: galaius-front: cannot start {}: {error}", Path::new(&python).display());
                    return ExitCode::from(127);
                }
            };
            if ended.code() != Some(RULES.line.yielded_exit) {
                // Started, gone, or failed: its place says which.
                return ExitCode::from(ended.code().and_then(|code| u8::try_from(code).ok()).unwrap_or(1));
            }
            vigil.refused(now());
        }
    }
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

#[cfg(test)]
mod tests {
    use super::*;

    const GATES: &str = r#"{"limit":2,"memory":null,"agents":"/h/agents","web_runs":"/h/web.json"}"#;

    #[test]
    fn only_what_it_can_read_is_taken() {
        let words = |words: &[&str]| words.iter().map(OsString::from).collect::<Vec<_>>();
        assert!(Wait::answer(&words(&["agents", "wait", "a"])).is_none() && Wait::answer(&words(&["line", "gate"])).is_none());
        assert!(Wait::read(&words(&["r", GATES, "/py"])).is_ok() && Ask::read(&words(&["r", GATES])).is_ok());
        for refused in [&["r", GATES][..], &["../r", GATES, "/py"], &["r", "{}", "/py"], &[]] {
            assert!(Wait::read(&words(refused)).is_err(), "{refused:?}");
        }
        assert!(Ask::read(&words(&["r", GATES, "/py"])).is_err());
    }
}
