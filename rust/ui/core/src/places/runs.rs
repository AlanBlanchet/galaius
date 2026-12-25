//! One run whole, as its own page reads it: what it was asked, how it went, where it ran, what it started and touched.

use std::cmp::Ordering;

use chrono::{DateTime, Utc};
use serde::Deserialize;

use crate::api::{Conversation, RunState, StepRead, Worker};

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Run {
    pub run_id: String,
    pub name: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub role: Option<String>,
    #[serde(default)]
    pub task: String,
    pub state: RunState,
    pub started_at: f64,
    #[serde(default)]
    pub finished_at: Option<f64>,
    #[serde(default, rename = "use")]
    pub uses: Option<Uses>,
    #[serde(default)]
    pub provenance: Provenance,
    #[serde(default)]
    pub machine_name: Option<String>,
    #[serde(default)]
    pub machine_id: Option<String>,
    /// The conversation it worked in.
    #[serde(default)]
    pub conversation_id: Option<String>,
    /// Who started it, and what it started.
    #[serde(default)]
    pub parent: Option<Other>,
    #[serde(default)]
    pub children: Vec<Other>,
    #[serde(default)]
    pub report: Option<String>,
    #[serde(default)]
    pub files: Vec<Touched>,
    #[serde(default)]
    pub steps: Vec<StepRead>,
    #[serde(default)]
    pub steps_total: usize,
}

/// Another run, as this one names it.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Other {
    pub run_id: String,
    pub name: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub role: Option<String>,
    pub state: RunState,
    #[serde(default)]
    pub report_line: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Touched {
    pub path: String,
    #[serde(default)]
    pub reads: usize,
    #[serde(default)]
    pub changes: usize,
}

/// What it ran with.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Uses {
    pub provider: String,
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub reasoning: Option<String>,
    #[serde(default)]
    pub charge_words: String,
    #[serde(default)]
    pub charge_words_fr: String,
}

/// Whose model it was and where it worked, as far as the server knows.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Provenance {
    #[serde(default)]
    pub company: Option<String>,
    #[serde(default)]
    pub provider: Option<String>,
    #[serde(default)]
    pub company_country: Option<String>,
    #[serde(default)]
    pub hosting: Option<String>,
    #[serde(default)]
    pub level: Option<String>,
}

/// The steps he asks to see.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Sort {
    #[default]
    All,
    Tools,
    Messages,
    Errors,
}

impl Sort {
    pub const ALL: [Self; 4] = [Self::All, Self::Tools, Self::Messages, Self::Errors];

    pub fn holds(self, step: &StepRead) -> bool {
        match self {
            Self::All => true,
            Self::Tools => step.kind == "tool",
            Self::Messages => matches!(step.kind.as_str(), "said" | "final" | "sent"),
            Self::Errors => step.kind == "error" || step.ok == Some(false),
        }
    }
}

impl Run {
    /// It, among the agents at work of the conversation it is part of.
    pub fn worker(&self) -> Worker {
        let task = [&self.title, &self.task].into_iter().find(|words| !words.trim().is_empty()).cloned();
        Worker { run_id: self.run_id.clone(), name: self.name.clone(), role: self.role.clone(), task, state: Some(self.state), status: None, started_at: Some(self.started_at), last_at: None, label: Some(self.name.clone()), uses: None }
    }

    /// It, as the row of a conversation he opens: an agent's work is named by its agent, what it is asked under it.
    pub fn row(&self) -> Conversation {
        let instant = |at: f64| DateTime::<Utc>::from_timestamp_millis((at * 1000.0) as i64);
        let named = Conversation::named(self.run_id.clone(), self.name.clone());
        Conversation {
            state: self.state,
            started_at: instant(self.started_at).unwrap_or(named.started_at),
            // At work, it moves now, whenever it began.
            updated_at: self.finished_at.or(self.state.ended().then_some(self.started_at)).and_then(instant).unwrap_or(named.updated_at),
            last: self.title.clone(),
            machine_id: self.machine_id.clone(),
            machine_name: self.machine_name.clone(),
            provider: self.uses.as_ref().map(|uses| uses.provider.clone()),
            by_agents: true,
            ..named
        }
    }

    /// It, as `newer` says it now: the steps `newer` has take the place of its own, the others stay.
    pub fn follow(&mut self, mut newer: Self) {
        let mut steps = std::mem::take(&mut self.steps);
        for step in std::mem::take(&mut newer.steps) {
            // Past a stretch not read yet, it comes after that one.
            let at = step.index;
            match at.cmp(&steps.len()) {
                Ordering::Less => steps[at] = step,
                Ordering::Equal => steps.push(step),
                Ordering::Greater => {}
            }
        }
        *self = Self { steps, ..newer };
    }

    /// The files it changed first, then the ones it read most.
    pub fn touched(&self) -> Vec<&Touched> {
        let mut files: Vec<_> = self.files.iter().collect();
        files.sort_by(|one, other| (other.changes, other.reads, &one.path).cmp(&(one.changes, one.reads, &other.path)));
        files
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_run_reads_with_what_its_server_leaves_out() {
        let run: Run = serde_json::from_value(serde_json::json!({
            "run_id": "r", "name": "Builder", "task": "Build", "state": "new-word", "started_at": 1.0, "provenance": {}, "steps_total": 2,
            "files": [{"path": "b", "reads": 9, "changes": 0}, {"path": "a", "reads": 1, "changes": 2}],
            "steps": [{"index": 0, "at": 1.0, "kind": "tool", "title": "Ran it", "ok": false}, {"index": 1, "at": 2.0, "kind": "said", "title": ""}]
        }))
        .unwrap();
        assert_eq!((run.state, run.touched()[0].path.as_str()), (RunState::Other, "a"));
        let mut held = run.clone();
        held.follow(Run { state: RunState::Done, steps: vec![StepRead { index: 1, ..StepRead::default() }, StepRead { index: 2, ..StepRead::default() }, StepRead { index: 9, ..StepRead::default() }], ..run.clone() });
        assert_eq!((held.state, held.steps.iter().map(|step| step.index).collect::<Vec<_>>()), (RunState::Done, vec![0, 1, 2]));
        assert_eq!(Sort::ALL.map(|sort| run.steps.iter().filter(|step| sort.holds(step)).count()), [2, 1, 1, 1]);
    }
}
