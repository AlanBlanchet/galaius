//! The run records as the listings read them: `run_ledger.RunLedger` (which runs, of which conversation) and
//! `registry.current_of` (how one stands now), nothing healed or written.

use std::collections::{HashMap, HashSet};
use std::sync::atomic::{AtomicUsize, Ordering};

use serde::de::IgnoredAny;
use serde::Deserialize;
use serde_json::Value;

use super::stream;
use super::{Doubt, Sure};
use crate::folder::{AgentsFolder, Stamp};
use crate::process;
use crate::records::{valid_id, Queue, RunRecord, Stored};
use crate::rules::RULES;

/// How long a run may be `starting` with no process recorded (`run_ledger.LAUNCH_GRACE`).
const LAUNCH_GRACE: f64 = 600.0;
/// How long after its ending a message in its queue still brings a run back (`registry.SETTLE_GAP_SECONDS`).
const SETTLE_GAP: f64 = 30.0;
/// How far a run's parents are followed for its conversation (`RunLedger.conversation_key`).
const PARENTS_MAX: usize = 16;

fn process_kind() -> String {
    "process".to_owned()
}

/// `registry.StreamDigest`.
#[derive(Debug, Deserialize)]
pub struct Digest {
    source: String,
    #[serde(default)]
    events: bool,
    ending: Option<String>,
    answered: Option<i64>,
    cost_usd: Option<f64>,
    last: Option<String>,
}

/// `registry.AgentRun`: what a listing says of a run.
#[derive(Debug, Deserialize)]
pub struct Run {
    pub run_id: String,
    pub name: String,
    pub provider: String,
    #[serde(default = "running")]
    status: String,
    #[serde(default = "process_kind")]
    pub kind: String,
    parent_run_id: Option<String>,
    root_run_id: Option<String>,
    pub session_id: Option<String>,
    pub pid: Option<i64>,
    pid_started: Option<i64>,
    exit_code: Option<i64>,
    #[serde(default)]
    pub started_at: f64,
    pub finished_at: Option<f64>,
    #[serde(default)]
    pub foreign: bool,
    cost_usd: Option<f64>,
    #[serde(default)]
    last: String,
    interruption: Option<IgnoredAny>,
    /// The run it was taken over by; anything but a run id names none.
    successor: Option<Value>,
    #[serde(default)]
    back_from: Vec<String>,
    turn_from: Option<i64>,
    community: Option<IgnoredAny>,
    #[serde(default)]
    asked_by: Vec<String>,
    stream_digest: Option<Digest>,
}

fn running() -> String {
    "running".to_owned()
}

impl Stored for Run {
    const SUFFIX: &'static str = RunRecord::SUFFIX;
}

/// How a run stands now.
#[derive(Debug, PartialEq)]
pub struct Standing<'a> {
    pub status: &'a str,
    pub cost: Option<f64>,
    pub last: &'a str,
}

impl Run {
    pub fn process_running(&self) -> bool {
        process::running(self.pid, self.pid_started)
    }

    /// Its brief is a community agent's: what it says is quoted.
    pub fn community(&self) -> bool {
        self.community.is_some()
    }

    /// The runs it answers (`AgentRun.askers`).
    pub fn askers(&self) -> impl Iterator<Item = &String> {
        self.parent_run_id.iter().chain(&self.asked_by).filter(|asker| !asker.is_empty())
    }

    /// Whether another run ever took over from it.
    pub fn followed(&self) -> bool {
        self.successor.is_some()
    }

    fn at_work(&self) -> bool {
        RULES.at_work.contains(&self.status)
    }

    fn ended(&self) -> bool {
        RULES.terminal_statuses.contains(&self.status)
    }

    /// Its work is with another run now (`AgentRun.taken_by`).
    fn taken_over(&self) -> bool {
        self.successor.as_ref().and_then(Value::as_str).is_some_and(|taker| valid_id(taker) && !self.back_from.iter().any(|back| back == taker))
    }

    /// When it last moved (`RunRow.activity`).
    fn activity(&self) -> f64 {
        self.started_at.max(self.finished_at.unwrap_or(0.0))
    }

    /// The file of the folder `name` as the run it records: None for a file that is no run's.  A run's own record this
    /// build cannot read is in doubt.
    fn of(folder: &AgentsFolder, id: &str) -> Sure<Option<Self>> {
        let Some(bytes) = folder.read(&format!("{id}{}", Self::SUFFIX))? else { return Ok(None) };
        let mut run: Self = match serde_json::from_slice(&bytes) {
            Ok(run) => run,
            // The registry's other files, and one that is no JSON, are nobody's record.
            Err(_) => return match serde_json::from_str::<Value>(&String::from_utf8_lossy(&bytes)) {
                Ok(other) if other.get("run_id").and_then(Value::as_str) == Some(id) => Err(Doubt("a run record it cannot read")),
                _ => Ok(None),
            },
        };
        if run.run_id != id {
            return Ok(None);
        }
        if run.status == RULES.formerly_interrupted {
            run.status = "interrupted".to_owned();
        }
        if !run.at_work() && !run.ended() || !matches!(run.kind.as_str(), "process" | "conversation" | "provider_child") {
            return Err(Doubt("a run record it cannot read"));
        }
        Ok(Some(run))
    }
}

/// Every run of the folder, read once.
pub struct Ledger<'a> {
    pub folder: &'a AgentsFolder,
    pub now: f64,
    runs: HashMap<String, Run>,
}

impl<'a> Ledger<'a> {
    pub fn read(folder: &'a AgentsFolder, now: f64) -> Sure<Self> {
        let ids: Vec<String> = folder.names()?.filter_map(|name| RunRecord::id_of(&name).map(str::to_owned)).collect();
        let hands = std::thread::available_parallelism().map_or(1, usize::from).min(4);
        let next = AtomicUsize::new(0);
        let read = || {
            let mut mine = Vec::new();
            while let Some(id) = ids.get(next.fetch_add(1, Ordering::Relaxed)) {
                mine.extend(Run::of(folder, id)?.map(|run| (run.run_id.clone(), run)));
            }
            Ok(mine)
        };
        let shares: Vec<Sure<Vec<(String, Run)>>> = std::thread::scope(|scope| {
            let hands: Vec<_> = (0..hands).map(|_| scope.spawn(read)).collect();
            hands.into_iter().map(|hand| hand.join().unwrap_or(Err(Doubt("a thread that died")))).collect()
        });
        let mut runs = HashMap::with_capacity(ids.len());
        for share in shares {
            runs.extend(share?);
        }
        Ok(Self { folder, now, runs })
    }

    /// Run `run_id` alone: what asks for the runs above it or its conversation reads them all.
    pub fn one(folder: &'a AgentsFolder, now: f64, run_id: &str) -> Sure<Self> {
        let run = if valid_id(run_id) { Run::of(folder, run_id)? } else { None };
        Ok(Self { folder, now, runs: run.into_iter().map(|run| (run_id.to_owned(), run)).collect() })
    }

    /// The run `run_id` names in full.
    pub fn get(&self, run_id: &str) -> Sure<Option<&Run>> {
        if valid_id(run_id) { Ok(self.runs.get(run_id)) } else { Err(Doubt("an id no registry holds")) }
    }

    pub fn runs(&self) -> impl Iterator<Item = &Run> {
        self.runs.values()
    }

    /// The conversation of `run`: its session, else its parent's, else itself (`RunLedger.conversation_key`).
    pub fn conversation_of(&self, run: &Run) -> Sure<String> {
        let mut run = run;
        for _ in 0..PARENTS_MAX {
            if let Some(session) = run.session_id.as_ref().filter(|session| !session.is_empty()) {
                return Ok(session.clone());
            }
            let Some(parent) = run.parent_run_id.as_ref().filter(|parent| !parent.is_empty()) else { return Ok(run.run_id.clone()) };
            let Some(above) = self.runs.get(parent) else { return Ok(parent.clone()) };
            run = above;
        }
        Err(Doubt("too many parents"))
    }

    /// The conversation `named` names (`RunLedger.resolve_conversation`); none or several is Python's to refuse.
    pub fn conversation_named(&self, named: &str) -> Sure<String> {
        if !valid_id(named) {
            return Err(Doubt("a conversation no registry holds"));
        }
        if self.folder.stamp(&format!("{named}{}", Run::SUFFIX))?.is_some() {
            return self.runs.get(named).map_or_else(|| Ok(named.to_owned()), |run| self.conversation_of(run));
        }
        let mut found = HashSet::new();
        for run in self.runs.values() {
            let begins = |id: &str| id.starts_with(named);
            if begins(&run.run_id) || run.session_id.as_deref().is_some_and(begins) {
                found.insert(self.conversation_of(run)?);
            }
        }
        let mut found = found.into_iter();
        match (found.next(), found.next()) {
            (Some(only), None) => Ok(only),
            _ => Err(Doubt("a conversation it cannot name")),
        }
    }

    /// Whether this computer is bringing `run` back for a message (`registry._resuming`).
    fn resuming(&self, run: &Run) -> Sure<bool> {
        let just_ended = run.ended() && run.finished_at.is_some_and(|at| self.now - at < SETTLE_GAP);
        if run.kind != "process" || !(matches!(run.status.as_str(), "starting" | "running") || just_ended) || run.process_running() {
            return Ok(false);
        }
        Ok(Queue::read(self.folder, &run.run_id)?.is_some_and(|queue| queue.bringing_back(self.now, SETTLE_GAP)))
    }

    fn host(&self, run: &Run) -> Option<&Run> {
        let named = [&run.parent_run_id, &run.root_run_id].into_iter().flatten().find(|id| !id.is_empty())?;
        self.runs.get(named)
    }

    /// Whether the listing takes `run` for one at work (`RunLedger.status_of`).
    pub fn at_work(&self, run: &Run) -> Sure<bool> {
        self.at_work_below(run, 0)
    }

    fn at_work_below(&self, run: &Run, depth: usize) -> Sure<bool> {
        if self.resuming(run)? {
            return Ok(true);
        }
        if !run.at_work() {
            return Ok(false);
        }
        if run.kind == "provider_child" {
            return self.host(run).filter(|_| depth < 5).map_or(Ok(true), |host| self.at_work_below(host, depth + 1));
        }
        let unnamed = !run.pid.is_some_and(|pid| pid > 0);
        if run.status == "starting" && run.pid.is_none_or(|pid| pid == 0) && run.exit_code.is_none() {
            return Ok(self.now - run.started_at < LAUNCH_GRACE);
        }
        Ok(if run.kind == "conversation" { run.process_running() } else { run.exit_code.is_none() && (unnamed || run.process_running()) })
    }

    /// `registry._status_for`.
    pub fn status<'r>(&self, run: &'r Run) -> Sure<&'r str> {
        self.status_below(run, 0)
    }

    fn status_below<'r>(&self, run: &'r Run, depth: usize) -> Sure<&'r str> {
        if self.resuming(run)? {
            return Ok("starting");
        }
        match run.kind.as_str() {
            "provider_child" => {
                if run.ended() || depth > 4 {
                    return Ok(&run.status);
                }
                let Some(host) = self.host(run) else { return Ok(&run.status) };
                let host = self.status_below(host, depth + 1)?;
                Ok(if RULES.at_work.iter().any(|status| status == host) { &run.status } else { "interrupted" })
            }
            "conversation" => Ok(if run.ended() || run.process_running() { &run.status } else { "interrupted" }),
            _ => Ok(match run.exit_code {
                Some(-15) => "stopped",
                Some(0) => "done",
                Some(_) => "failed",
                None if run.ended() && run.pid_started.is_none() => &run.status,
                None if run.process_running() => "running",
                None => "interrupted",
            }),
        }
    }

    /// `registry.current_of`: a run whose process is gone with no exit recorded stands as its own stream ended, once its
    /// record holds that very stream's ending; one still to settle is Python's, which writes what it finds.
    pub fn standing<'r>(&self, run: &'r Run) -> Sure<Standing<'r>> {
        let status = self.status(run)?;
        if run.interruption.is_some() {
            return Err(Doubt("a run cut short"));
        }
        if status != "interrupted" {
            return Ok(Standing { status, cost: run.cost_usd, last: &run.last });
        }
        let digest = run.stream_digest.as_ref().filter(|digest| self.read_from(run, &digest.source)).ok_or(Doubt("a run to settle"))?;
        let status = match digest.ending.as_deref() {
            Some("done") => "done",
            Some(_) => "failed",
            None if self.answered(run, digest)? => "done",
            None => return Err(Doubt("a run cut short")),
        };
        if run.status != status || run.finished_at.is_none() {
            return Err(Doubt("a run to settle"));
        }
        let (cost, last) = if digest.events { (digest.cost_usd, digest.last.as_deref().unwrap_or(&run.last)) } else { (run.cost_usd, run.last.as_str()) };
        Ok(Standing { status, cost, last })
    }

    /// Whether `source` names the run's stream as it is now (`registry._stream_source`, the code that read it apart).
    fn read_from(&self, run: &Run, source: &str) -> bool {
        let stamp = |suffix: &str| Stamp::at(&self.folder.path.join(format!("{}{suffix}", run.run_id)));
        let said = |stamp: Option<Stamp>| stamp.map_or_else(|| "None".to_owned(), |stamp| stamp.said());
        let raw = stamp(".raw.jsonl");
        let appended = if raw.is_some() { None } else { stamp(".jsonl").map(|stamp| stamp.appended()) };
        let now = format!("{}|{}|{}", said(raw), said(stamp(".messages.jsonl")), appended.unwrap_or_else(|| "None".to_owned()));
        source.split_once('|').is_some_and(|(_, read)| read == now)
    }

    /// It had answered, and its work was taken over or no message taken up past that answer (`registry._cuts_nothing`).
    fn answered(&self, run: &Run, digest: &Digest) -> Sure<bool> {
        let Some(answered) = digest.answered else { return Ok(false) };
        if run.taken_over() {
            return Ok(true);
        }
        Ok(answered >= run.turn_from.unwrap_or(0) && !Queue::read(self.folder, &run.run_id)?.is_some_and(|queue| queue.taken_up_past(answered)))
    }

    /// Whether the run `run_id` is still to end, as a wait on it is told (`Aside.said`): `get_run` gives it no end time.
    pub fn pending(&self, run_id: &str) -> Sure<bool> {
        let Some(run) = self.get(run_id)? else { return Ok(true) };
        let status = self.status(run)?;
        if status == "starting" {
            return Ok(true);
        }
        if run.finished_at.is_some() {
            return Ok(false);
        }
        if status == "running" && run.kind == "process" && stream::mid_turn(self.folder, run_id, &run.provider) {
            return Ok(true);
        }
        Err(Doubt("a run whose end only its stream tells"))
    }

    /// `RunQuery.keeps`, for a listing since `since`.
    pub fn moved_since(&self, run: &Run, since: Option<f64>) -> Sure<bool> {
        match since {
            Some(since) if since != 0.0 && run.activity() < since => Ok(run.at_work() && self.at_work(run)?),
            _ => Ok(true),
        }
    }
}
