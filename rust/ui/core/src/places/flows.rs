//! His workflows and the ready-made ones he can start from: what a list says of each. The board they are drawn on is the page's.

use std::collections::BTreeSet;
use std::sync::LazyLock;

use chrono::{DateTime, Utc};
use regex::Regex;
use serde::Deserialize;

use crate::client::encode;

/// The names given to trials: kept out of the way with the archived ones.
static TRIAL: LazyLock<Option<Regex>> = LazyLock::new(|| Regex::new(r"(?i)\btests?\b|\bdelete me\b|^zz\b|\bprobe\b|\bscratch\b|\blive proof\b|\bfixture\b").ok());

#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize)]
struct Id {
    id: String,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
struct Step {
    #[serde(default)]
    label: String,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Flow {
    key: Id,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    nodes: Vec<Step>,
}

impl Flow {
    pub fn id(&self) -> &str {
        &self.key.id
    }

    /// The board it is drawn on.
    pub fn address(&self) -> String {
        format!("#workflows/{}", encode(self.id()))
    }

    pub fn trial(&self) -> bool {
        TRIAL.as_ref().is_some_and(|trial| trial.is_match(&self.name))
    }

    /// Its steps by name.
    pub fn steps(&self) -> Vec<&str> {
        self.nodes.iter().map(|step| step.label.as_str()).filter(|name| !name.is_empty()).collect()
    }
}

/// The ones he put away.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Archive {
    #[serde(default)]
    workflow_ids: BTreeSet<String>,
}

impl Archive {
    pub fn holds(&self, flow: &Flow) -> bool {
        self.workflow_ids.contains(flow.id())
    }
}

/// How a run of one stands.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Stands {
    #[serde(alias = "queued", alias = "cancelling")]
    Running,
    Succeeded,
    #[serde(alias = "interrupted")]
    Failed,
    Cancelled,
    #[default]
    #[serde(other)]
    Other,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Ran {
    workflow: Flow,
    #[serde(default)]
    pub status: Stands,
    pub created_at: DateTime<Utc>,
}

/// The newest runs, the newest first.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Runs {
    #[serde(default)]
    runs: Vec<Ran>,
}

impl Runs {
    pub fn newest(&self, flow: &Flow) -> Option<&Ran> {
        self.runs.iter().find(|run| run.workflow.key == flow.key)
    }
}

/// A ready-made one.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Template {
    pub slug: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub summary: String,
    #[serde(default)]
    pub trigger: Option<String>,
    /// What his workspace lacks for it.
    #[serde(default)]
    pub blocked: Vec<String>,
    /// Its newest run that ended done.
    #[serde(default)]
    proof: Option<serde_json::Value>,
}

impl Template {
    /// One that ran for real: the others are not offered.
    pub fn proven(&self) -> bool {
        self.proof.is_some()
    }
}

/// A ready-made one copied into his own.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Used {
    pub workflow: Flow,
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn a_workflow_is_said_by_its_steps_and_its_newest_run() {
        let flow: Flow = serde_json::from_value(json!({ "key": { "id": "w" }, "revision": "r", "name": "Mail digest", "nodes": [{ "label": "Read" }, { "label": "" }, { "label": "Send" }] })).unwrap();
        assert_eq!((flow.steps(), flow.trial(), flow.address().as_str()), (vec!["Read", "Send"], false, "#workflows/w"));
        let runs: Runs = serde_json::from_value(json!({ "runs": [
            { "workflow": { "key": { "id": "x" }, "revision": "r" }, "status": "failed", "created_at": "2026-01-03T00:00:00Z" },
            { "workflow": { "key": { "id": "w" }, "revision": "r" }, "status": "queued", "created_at": "2026-01-02T00:00:00Z" },
            { "workflow": { "key": { "id": "w" }, "revision": "r" }, "status": "succeeded", "created_at": "2026-01-01T00:00:00Z" },
        ], "next_before": null })).unwrap();
        assert_eq!(runs.newest(&flow).map(|run| run.status), Some(Stands::Running));
        let archive: Archive = serde_json::from_value(json!({ "workflow_ids": ["w"] })).unwrap();
        assert!(archive.holds(&flow) && !Archive::default().holds(&flow));
    }

    #[test]
    fn a_trial_is_known_by_its_name() {
        let named = |name: &str| Flow { name: name.into(), ..Flow::default() }.trial();
        assert_eq!(["Test flow", "zz one", "Mail (delete me)", "Contest", "Buzz", "Latest news"].map(named), [true, true, true, false, false, false]);
    }
}
