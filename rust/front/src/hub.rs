//! `hub serve`: this computer's dispatcher, for as long as runs are handed to it (`agent_queue.ensure_dispatcher_locked`).
//! It starts their turns, collects them and waits (`rest::Waits`); what a run needs is decided elsewhere (`decider::Decide`).

use std::collections::{HashMap, HashSet};
use std::ffi::OsString;
use std::os::fd::RawFd;
use std::process::ExitCode;
use std::time::{Duration, Instant};

use serde::Deserialize;

use crate::decider::{Answer, Ask, Decide, Deciders, Heard, Matter, Said};
use crate::folder::Stamp;
use crate::resident::{json, Resident};
use crate::rest::{Lined, Moment, Now, Told, Turning, Waits, Working};
use crate::rules::RULES;
use crate::shared::{Hubs, Shared};
use crate::turn::{Child, Turn};
use crate::watch::{now, Gates, Watch};

/// `hub serve TOKEN GATES PYTHON [OOM_SCORE]`.
#[derive(Debug)]
pub struct Serve {
    token: String,
    gates: Gates,
    python: OsString,
    /// The `oom_score_adj` it takes (`Ceiling.keep_shared`): every run's messages go through this process.
    oom_score: Option<i32>,
}

impl Resident for Serve {
    const CALL: [&'static str; 2] = ["hub", "serve"];
    const TAKES: &'static str = "TOKEN GATES PYTHON [OOM_SCORE]";

    fn read(words: &[OsString]) -> Result<Self, String> {
        let [token, gates, python, score @ ..] = words else { return Err(Self::usage()) };
        let oom_score = match score {
            [] => None,
            [score] => Some(json(score, "score")?),
            _ => return Err(Self::usage()),
        };
        Ok(Self { token: token.to_str().ok_or_else(Self::usage)?.to_owned(), gates: json(gates, "gates")?, python: python.clone(), oom_score })
    }

    fn run(self) -> ExitCode {
        if let Some(score) = self.oom_score {
            keep_shared(score);
        }
        serve(self.gates, self.python, &self.token, |_| {})
    }
}

/// A turn as the Python dispatcher this process was keeps it (galaius up to 0.75: `parking.Turn`).
#[derive(Debug, Deserialize)]
struct KeptTurn {
    #[serde(flatten)]
    turn: Turn,
    stderr_fd: RawFd,
}

/// What that dispatcher handed over (`parking.Kept`).
#[derive(Debug, Deserialize)]
struct Kept {
    token: String,
    turns: Vec<KeptTurn>,
    /// Runs whose next turn waits for a place here.
    queued: Vec<String>,
}

/// `hub park KEPT GATES PYTHON`: a Python dispatcher begun before its computer had this one, with nothing to do but wait,
/// becomes it in its own process: same pid, same children.
#[derive(Debug)]
pub struct Park {
    kept: Kept,
    gates: Gates,
    python: OsString,
}

impl Resident for Park {
    const CALL: [&'static str; 2] = ["hub", "park"];
    const TAKES: &'static str = "KEPT GATES PYTHON";

    fn read(words: &[OsString]) -> Result<Self, String> {
        let [kept, gates, python] = words else { return Err(Self::usage()) };
        Ok(Self { kept: json(kept, "state")?, gates: json(gates, "gates")?, python: python.clone() })
    }

    fn run(self) -> ExitCode {
        let Kept { token, turns, queued } = self.kept;
        serve(self.gates, self.python, &token, |runs| {
            for KeptTurn { turn, stderr_fd } in turns {
                let child = Child::adopted(turn.pid, stderr_fd);
                runs.insert(turn.run_id.clone(), Run::waiting(Turning::new(turn, child)));
            }
            for run_id in queued {
                let lined = Lined::new(&run_id, now());
                runs.insert(run_id, Run { line: Some(lined), ..Run::default() });
            }
        })
    }
}

/// Serves dispatcher `token`'s runs, those `kept` puts there first, until none is left.
fn serve(gates: Gates, python: OsString, token: &str, kept: impl FnOnce(&mut HashMap<String, Run>)) -> ExitCode {
    let watch = match Watch::open(gates) {
        Ok(watch) => watch,
        Err(why) => {
            eprintln!("ERROR: galaius-front: {why}");
            return ExitCode::FAILURE;
        }
    };
    let mut hub = Hub::new(token, watch, Deciders::of(python));
    kept(&mut hub.runs);
    while !hub.turn(Duration::from_secs_f64(RULES.hub.poll_seconds)) {}
    ExitCode::SUCCESS
}

/// Lowers this process's `oom_score_adj` to `score`, never raises it; one it may not set stays.
fn keep_shared(score: i32) {
    const FILE: &str = "/proc/self/oom_score_adj";
    if std::fs::read_to_string(FILE).ok().and_then(|own| own.trim().parse().ok()).is_some_and(|own: i32| own > score) {
        let _ = std::fs::write(FILE, score.to_string());
    }
}

/// One run handed to this dispatcher.
#[derive(Default)]
struct Run {
    /// A look at it was asked and not answered yet.
    asked: bool,
    /// What it waits for; its place in line is `line`'s.
    rest: Option<Box<dyn Waits>>,
    /// Its wait in line, kept from one look to the next: refused looks grow apart.
    line: Option<Lined>,
    /// A turn's child just started, which the answer to come names.
    child: Option<Child>,
    carry: Vec<String>,
}

impl Run {
    fn waiting(rest: impl Waits + 'static) -> Self {
        Self { rest: Some(Box::new(rest)), ..Self::default() }
    }

    fn now(&mut self, run_id: &str, moment: &mut Moment<'_>) -> Now {
        match (&mut self.rest, &mut self.line) {
            _ if self.asked => Now::Wait,
            (Some(rest), _) => rest.now(run_id, moment),
            (None, Some(line)) => line.now(run_id, moment),
            (None, None) => Now::Look, // handed just now
        }
    }

    /// It waits for what `told` says; the child of no turn it says is returned, to be collected all the same.
    fn told(&mut self, run_id: &str, told: Told, at: f64) -> Option<Child> {
        let child = self.child.take();
        let (rest, child): (Option<Box<dyn Waits>>, _) = match (told, child) {
            (Told::Turn { turn }, Some(child)) if turn.pid == child.pid => (Some(Box::new(Turning::new(turn, child))), None),
            // A turn it did not start: watched by its record.
            (Told::Turn { .. } | Told::Working, child) => (Some(Box::<Working>::default()), child),
            (Told::Later { at }, child) => (Some(Box::new(at)), child),
            (Told::Line { read }, child) => {
                self.line.get_or_insert_with(|| Lined::new(run_id, at)).still(read, at);
                (None, child)
            }
            (Told::Drained, child) => (None, child),
        };
        if rest.is_some() {
            self.line = None;
        }
        self.rest = rest;
        child
    }
}

struct Hub<D> {
    token: String,
    watch: Watch,
    decider: D,
    runs: HashMap<String, Run>,
    /// The dispatchers' state as last read, and what it handed to this one.
    seen: Option<Stamp>,
    handed: HashSet<String>,
    /// Runs let go: handed again, they are looked at again no sooner than this.
    let_go: HashMap<String, Instant>,
    /// Children whose turn no run waits for: collected as they end.
    strays: Vec<Child>,
    idle_since: Instant,
}

impl<D: Decide> Hub<D> {
    fn new(token: &str, watch: Watch, decider: D) -> Self {
        Self {
            token: token.to_owned(),
            watch,
            decider,
            runs: HashMap::new(),
            seen: None,
            handed: HashSet::new(),
            let_go: HashMap::new(),
            strays: Vec::new(),
            idle_since: Instant::now(),
        }
    }

    /// One turn of its loop: what was decided within `patience`, then each run's wait.  True once it is to end.
    fn turn(&mut self, patience: Duration) -> bool {
        let mut heard = self.decider.hear(patience);
        while let Some(Heard { from, said }) = heard {
            match said {
                Said::Start(start) => {
                    let run_id = start.run_id.clone();
                    let started = Child::begin(&self.watch.folder, start).map(|child| {
                        let pid = child.pid;
                        self.strays.extend(self.runs.entry(run_id).or_default().child.replace(child));
                        pid
                    });
                    self.decider.started(from, started);
                }
                Said::Answer(answer) => self.answered(answer),
            }
            heard = self.decider.hear(Duration::ZERO);
        }
        self.strays.retain(|child| child.ended().is_none());
        self.take_handed();
        let mut moment = Moment::new(now(), &mut self.watch);
        let mut asks = Vec::new();
        for (run_id, run) in &mut self.runs {
            let (kind, turn, ended) = match run.now(run_id, &mut moment) {
                Now::Wait => continue,
                Now::Look => (Matter::Look, None, None),
                Now::Free => (Matter::Free, None, None),
                Now::Ended(turn, ended) => (Matter::Ended, Some(turn), Some(ended)),
            };
            run.asked = true;
            let (code, stderr) = ended.map_or((None, String::new()), |ended| (ended.code, ended.errors));
            asks.push(Ask { run_id: run_id.clone(), token: self.token.clone(), kind, turn, code, stderr, carry: run.carry.clone() });
        }
        asks.into_iter().for_each(|ask| self.decider.ask(ask));
        if !self.runs.is_empty() {
            self.idle_since = Instant::now();
        }
        self.runs.is_empty() && self.leave()
    }

    fn answered(&mut self, answer: Answer) {
        let Answer { run_id, rest, carry, gates } = answer;
        if let Some(gates) = gates.and_then(|gates| serde_json::from_value(gates).ok()) {
            self.watch.gates = gates;
        }
        let Some(run) = self.runs.get_mut(&run_id) else { return };
        (run.asked, run.carry) = (false, carry);
        let Some(told) = rest else { return };
        let drained = matches!(told, Told::Drained);
        self.strays.extend(run.told(&run_id, told, now()));
        if drained {
            self.runs.remove(&run_id);
            // What was handed to it since its last look is handed again.
            self.seen = None;
            self.let_go.insert(run_id, Instant::now() + Duration::from_secs_f64(RULES.hub.working_seconds));
        }
    }

    /// The runs handed to it since, each a new one to look at.  A state it cannot read now ends none of the runs it has.
    fn take_handed(&mut self) {
        let state = self.watch.folder.stamp(&format!("#{}.state", Hubs::name())).ok().flatten();
        if state.is_none() || state != self.seen {
            if let Ok(hubs) = Hubs::seen(&self.watch.folder) {
                self.seen = state;
                self.handed = hubs.handed(&self.token).iter().cloned().collect();
            }
        }
        let at = Instant::now();
        self.let_go.retain(|_, until| *until > at);
        for run_id in &self.handed {
            if !self.runs.contains_key(run_id) && !self.let_go.contains_key(run_id) {
                self.runs.insert(run_id.clone(), Run::default());
            }
        }
    }

    /// Leaves the dispatchers' state, decided under its lock: a run handed to it meanwhile is never lost.
    fn leave(&mut self) -> bool {
        let idle = self.idle_since.elapsed().as_secs_f64() >= RULES.hub.idle_seconds;
        let known = self.seen.is_some();
        // Another dispatcher may have taken the new runs: the state says so, read again only when it changed.
        if !idle && known && Hubs::seen(&self.watch.folder).is_ok_and(|hubs| hubs.current.is_some_and(|hub| hub.token == self.token)) {
            return false;
        }
        let left = Hubs::change(&self.watch.folder, |hubs| hubs.leave(&self.token, idle)).unwrap_or(false);
        if !left {
            self.seen = None;
        }
        left
    }
}
