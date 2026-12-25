//! What a run waits for between two looks at it (`galaius.agents.turns.deciding.Rest`), each its own way of waiting.

use std::collections::HashMap;
use std::path::PathBuf;

use serde::Deserialize;

use super::turn::{Child, Ended, Turn};
use crate::folder::{AgentsFolder, Stamp};
use crate::line::{Place, Verdict};
use crate::records::{Kept, Queue, RunRecord};
use crate::rules::RULES;
use crate::watch::{Vigil, Watch};

/// `deciding.Rest`, as a decider says it.
#[derive(Debug, Deserialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Told {
    /// Its turn runs.
    Turn { turn: Turn },
    /// It waits for its place in line; `read`: the files the look saying so read, as they were.
    Line {
        #[serde(default)]
        read: HashMap<PathBuf, Option<Stamp>>,
    },
    /// A process this dispatcher did not start works on it.
    Working,
    /// It is looked at again at that instant.
    Later { at: f64 },
    /// Nothing is left to deliver to it.
    Drained,
}

/// What a dispatcher does of a run now.
#[derive(Debug)]
pub enum Now {
    Wait,
    /// It needs a look.
    Look,
    /// The process it rests in may keep a message waiting: Python judges it.
    Free,
    /// Its turn ended.
    Ended(Turn, Ended),
}

/// One look of the dispatcher at everything it waits for: the line is read once, when a run first asks for it.
pub struct Moment<'a> {
    pub at: f64,
    pub watch: &'a mut Watch,
    line: Option<Option<Vec<Place>>>,
}

impl<'a> Moment<'a> {
    pub fn new(at: f64, watch: &'a mut Watch) -> Self {
        Self { at, watch, line: None }
    }
}

/// One thing a run waits for.
pub trait Waits {
    fn now(&mut self, run_id: &str, moment: &mut Moment<'_>) -> Now;
}

/// An instant.
impl Waits for f64 {
    fn now(&mut self, _: &str, moment: &mut Moment<'_>) -> Now {
        if moment.at >= *self {
            Now::Look
        } else {
            Now::Wait
        }
    }
}

/// A process up for what its answered turn left running, a message waiting behind it: Python judges it
/// (`agent_queue._free_resting`), once per state of its stream.
#[derive(Debug, Default)]
struct Resting {
    queue: Kept<Queue>,
    judged: Option<Stamp>,
}

impl Resting {
    fn keeps_waiting(&mut self, folder: &AgentsFolder, run_id: &str, at: f64) -> bool {
        if !self.queue.now(folder, run_id).is_some_and(|queue| queue.due(at)) {
            return false;
        }
        let stream = folder.stamp(&format!("{run_id}.raw.jsonl")).ok().flatten();
        let Some(still) = stream.filter(|stream| at - stream.modified() >= RULES.rest_seconds && self.judged != Some(*stream)) else { return false };
        self.judged = Some(still);
        true
    }
}

/// The end of a turn this dispatcher started.
#[derive(Debug)]
pub struct Turning {
    turn: Turn,
    child: Child,
    resting: Resting,
    looks_at: f64,
}

impl Turning {
    pub fn new(turn: Turn, child: Child) -> Self {
        Self { turn, child, resting: Resting::default(), looks_at: 0.0 }
    }
}

impl Waits for Turning {
    fn now(&mut self, run_id: &str, moment: &mut Moment<'_>) -> Now {
        if let Some(ended) = self.child.ended() {
            return Now::Ended(self.turn.clone(), ended);
        }
        if moment.at < self.looks_at {
            return Now::Wait;
        }
        self.looks_at = moment.at + RULES.hub.working_seconds;
        if self.resting.keeps_waiting(&moment.watch.folder, run_id, moment.at) {
            Now::Free
        } else {
            Now::Wait
        }
    }
}

/// The end of a turn another process started, or its messages read by it.
#[derive(Debug, Default)]
pub struct Working {
    record: Kept<RunRecord>,
    resting: Resting,
    looks_at: f64,
}

impl Waits for Working {
    fn now(&mut self, run_id: &str, moment: &mut Moment<'_>) -> Now {
        if moment.at < self.looks_at {
            return Now::Wait;
        }
        self.looks_at = moment.at + RULES.hub.working_seconds;
        let folder = &moment.watch.folder;
        if !self.record.now(folder, run_id).is_some_and(RunRecord::on_a_turn) {
            return Now::Look;
        }
        let free = self.resting.keeps_waiting(folder, run_id, moment.at);
        // Kept since the line above read it.
        if !self.resting.queue.now(folder, run_id).is_some_and(Queue::active) {
            Now::Look
        } else if free {
            Now::Free
        } else {
            Now::Wait
        }
    }
}

/// Its place in line.
#[derive(Debug)]
pub struct Lined {
    vigil: Vigil,
    read: HashMap<PathBuf, Option<Stamp>>,
    files_at: f64,
    /// Its gates let it start: a look finding it still waiting is a refusal.
    woke: bool,
    /// Looked at whole again by then, whatever its place says.
    until: f64,
}

impl Lined {
    pub fn new(run_id: &str, at: f64) -> Self {
        let until = at + RULES.line.native_recheck_seconds;
        Self { vigil: Vigil::new(run_id, false, at), read: HashMap::new(), files_at: at, woke: false, until }
    }

    /// A whole look at `at`, which read `read`, found it still waiting.
    pub fn still(&mut self, read: HashMap<PathBuf, Option<Stamp>>, at: f64) {
        self.read = read;
        if std::mem::take(&mut self.woke) {
            self.vigil.refused(at);
        }
        self.until = at + RULES.line.native_recheck_seconds;
    }
}

impl Waits for Lined {
    fn now(&mut self, _: &str, moment: &mut Moment<'_>) -> Now {
        if moment.at >= self.files_at {
            self.files_at = moment.at + RULES.hub.working_seconds;
            if moment.at >= self.until || self.read.iter().any(|(file, stamp)| Stamp::at(file) != *stamp) {
                return Now::Look;
            }
        }
        if self.vigil.asleep(moment.at) {
            return Now::Wait;
        }
        let line = moment.line.get_or_insert_with(|| moment.watch.line());
        match self.vigil.look(moment.watch, line.as_deref(), moment.at) {
            Verdict::Sleep => Now::Wait,
            Verdict::Wake => {
                self.woke = true;
                Now::Look
            }
            Verdict::Gone => Now::Look,
        }
    }
}
