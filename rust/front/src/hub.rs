//! `hub park`: this computer's dispatcher while every thread of it only waits (`galaius.agents.turns.parking`), in the same
//! process: the same pid and start time, the turns' children still its own.  It collects no child and rewrites nothing.
//! As soon as a turn's child has ended, a run is handed to this dispatcher, or the line's gates let a run waiting for a
//! place start, it execs the Python dispatcher back into the process, which waits on the same children and settles them.

use std::collections::HashMap;
use std::ffi::OsString;
use std::process::ExitCode;
use std::time::{Duration, Instant};

use rustix::process::{waitid, Pid, WaitId, WaitIdOptions};
use serde::Deserialize;

use crate::gate::{Gate, Subject};
use crate::line;
use crate::rules::RULES;
use crate::waiter::{self, Gates, Watch};

/// `parking.Turn`, as far as the keeper reads it.
#[derive(Debug, Deserialize)]
struct Turn {
    run_id: String,
    pid: i32,
}

/// `parking.Kept`, as far as the keeper reads it: the Python that resumes is given it as it came.
#[derive(Debug, Deserialize)]
struct Kept {
    token: String,
    turns: Vec<Turn>,
    /// Runs whose next turn only waits for a place here.
    queued: Vec<String>,
}

/// `agent_queue.Hubs`: the runs each dispatcher drains.
#[derive(Debug, Default, Deserialize)]
struct Hubs {
    #[serde(default)]
    runs: HashMap<String, Vec<String>>,
}

impl Kept {
    fn holds(&self, run_id: &str) -> bool {
        self.turns.iter().any(|turn| turn.run_id == run_id) || self.queued.iter().any(|queued| queued == run_id)
    }

    /// Whether a run was handed to this dispatcher that it keeps nothing of, or the state cannot be read.
    fn handed_more(&self, watch: &Watch) -> bool {
        let Some(raw) = watch.state(&RULES.hub.state) else { return true };
        let Some(raw) = raw.filter(|raw| !raw.is_empty()) else { return false };
        let Ok(hubs) = serde_json::from_slice::<Hubs>(&raw) else { return true };
        hubs.runs.get(&self.token).is_some_and(|handed| handed.iter().any(|run_id| !self.holds(run_id)))
    }

    /// Whether one of the runs waiting for a place may take its turn now, or is not simply waiting any more.
    fn may_start(&self, watch: &mut Watch, now: f64) -> bool {
        if self.queued.is_empty() {
            return false;
        }
        let Some(places) = watch.line() else { return true };
        let head = line::head(&places).and_then(|head| head.run_id());
        self.queued.iter().any(|run_id| {
            let mine = places.iter().find(|place| place.run_id() == Some(run_id.as_str()));
            let Some(mine) = mine.filter(|mine| mine.queued()) else { return true };
            if line::orphan_ahead(&places, run_id) {
                return true;
            }
            let who = Subject { parent: mine.parent(), first: head == Some(run_id.as_str()) };
            watch.gates_on(&places, now).check(&who).is_none()
        })
    }
}

/// Whether child `pid` has ended, left uncollected; true too when it is no child of this process (Python then judges).
fn ended(pid: i32) -> bool {
    let Some(pid) = Pid::from_raw(pid) else { return true };
    !matches!(waitid(WaitId::Pid(pid), WaitIdOptions::EXITED | WaitIdOptions::NOHANG | WaitIdOptions::NOWAIT), Ok(None))
}

/// `hub park KEPT GATES PYTHON`.
#[derive(Debug)]
pub struct Command {
    kept: Kept,
    /// `kept` as it came.
    state: OsString,
    gates: Gates,
    python: OsString,
}

impl Command {
    /// None for every other command line; Err for a `hub park` this build cannot read.
    pub fn parse(argv: &[OsString]) -> Option<Result<Self, String>> {
        let [first, verb, rest @ ..] = argv else { return None };
        (first == "hub" && verb == "park").then(|| Self::read(rest))
    }

    fn read(rest: &[OsString]) -> Result<Self, String> {
        let usage = || "usage: hub park KEPT GATES PYTHON".to_owned();
        let [state, gates, python] = rest else { return Err(usage()) };
        let text = |word: &OsString| word.to_str().map(str::to_owned).ok_or_else(usage);
        let kept = serde_json::from_str(&text(state)?).map_err(|error| format!("unreadable state: {error}"))?;
        let gates = serde_json::from_str(&text(gates)?).map_err(|error| format!("unreadable gates: {error}"))?;
        Ok(Self { kept, state: state.clone(), gates, python: python.clone() })
    }

    pub fn run(self) -> ExitCode {
        let Self { kept, state, gates, python } = self;
        match Watch::open(gates) {
            Ok(watch) => keep(&kept, watch),
            // A registry this program will not open: Python takes the dispatcher back at once.
            Err(why) => eprintln!("galaius-front: {why}; the dispatcher is not parked"),
        }
        resume(&python, &kept.token, &state)
    }
}

/// Returns once the Python dispatcher has something to do.
fn keep(kept: &Kept, mut watch: Watch) {
    let started = Instant::now();
    let mut look_at_places = started;
    loop {
        if kept.turns.iter().any(|turn| ended(turn.pid)) || kept.handed_more(&watch) {
            return;
        }
        let at = Instant::now();
        if at >= look_at_places {
            look_at_places = at + Duration::from_secs_f64(RULES.line.poll_seconds);
            // A gate wrongly held here would keep a turn waiting: past the recheck, Python looks anyway.
            let due = !kept.queued.is_empty() && started.elapsed().as_secs_f64() >= RULES.line.native_recheck_seconds;
            if due || kept.may_start(&mut watch, waiter::now()) {
                return;
            }
        }
        std::thread::sleep(Duration::from_secs_f64(RULES.hub.poll_seconds));
    }
}

/// Becomes `python -P -m galaius.agents.agent_queue --serve TOKEN --resume STATE`; returns only when it cannot.
fn resume(python: &OsString, token: &str, state: &OsString) -> ExitCode {
    use std::os::unix::process::CommandExt;
    let error = std::process::Command::new(python).args(["-P", "-m", "galaius.agents.agent_queue", "--serve", token, "--resume"]).arg(state).exec();
    eprintln!("ERROR: galaius-front: cannot start {}: {error}", std::path::Path::new(python).display());
    ExitCode::from(127)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn kept(turns: &[(&str, i32)], queued: &[&str]) -> Kept {
        Kept {
            token: "t".to_owned(),
            turns: turns.iter().map(|(run_id, pid)| Turn { run_id: (*run_id).to_owned(), pid: *pid }).collect(),
            queued: queued.iter().map(|run| (*run).to_owned()).collect(),
        }
    }

    #[test]
    fn a_child_ends_for_the_keeper_only_once_it_exited_and_stays_to_be_collected() {
        let mut child = std::process::Command::new("sleep").arg("20").spawn().unwrap();
        let pid = i32::try_from(child.id()).unwrap();
        assert!(!ended(pid));
        child.kill().unwrap();
        let until = Instant::now() + Duration::from_secs(10);
        while !ended(pid) {
            assert!(Instant::now() < until);
            std::thread::sleep(Duration::from_millis(20));
        }
        assert!(ended(pid), "asked again: not collected by the asking");
        child.wait().expect("its status is still there to collect");
        assert!(ended(pid), "no child of this process any more");
        assert!(ended(0) && ended(1), "never this process's child");
    }

    #[test]
    fn only_its_own_command_line_is_taken() {
        let words = |words: &[&str]| words.iter().map(OsString::from).collect::<Vec<_>>();
        let gates = r#"{"limit":2,"memory":null,"agents":"/h/agents","web_runs":"/h/web.json"}"#;
        let state = r#"{"token":"t","turns":[{"run_id":"r","item_id":"i","pid":5,"raw_index":0,"lifecycle_token":"l","stderr_fd":9}],"queued":["q"]}"#;
        assert!(Command::parse(&words(&["line", "wait"])).is_none());
        let parsed = Command::parse(&words(&["hub", "park", state, gates, "/py"])).unwrap().unwrap();
        assert!(parsed.kept.holds("r") && parsed.kept.holds("q") && !parsed.kept.holds("other"));
        assert!(Command::parse(&words(&["hub", "park", state, gates])).unwrap().is_err());
        assert!(Command::parse(&words(&["hub", "park", "{}", gates, "/py"])).unwrap().is_err());
    }

    #[test]
    fn a_run_handed_meanwhile_wakes_it() {
        let home = tempfile::tempdir().unwrap();
        let agents = home.path().join("agents");
        std::fs::create_dir(&agents).unwrap();
        let folder = crate::folder::AgentsFolder::open(home.path(), &agents).unwrap();
        let gates = serde_json::from_str(r#"{"limit":1,"memory":null,"agents":"/h","web_runs":"/h/web.json"}"#).unwrap();
        let watch = Watch { gates, folder, records: Default::default() };
        let kept = kept(&[("r", 5)], &["q"]);
        let hubs = |body: &str| std::fs::write(agents.join(format!("#{}.state", RULES.hub.state)), body).unwrap();
        assert!(!kept.handed_more(&watch), "no state");
        hubs(r#"{"current":null,"runs":{"t":["r","q"],"other":["z"]}}"#);
        assert!(!kept.handed_more(&watch));
        hubs(r#"{"current":null,"runs":{"t":["r","q","new"]}}"#);
        assert!(kept.handed_more(&watch));
        hubs("{");
        assert!(kept.handed_more(&watch), "unreadable: Python judges");
    }
}
