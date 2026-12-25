//! The files a run keeps in the agents folder, as far as this front reads them.  Every writer replaces them whole, so
//! one read sees a file before a write or after it.  A field not read here is ignored, never rewritten.

use std::io;

use serde::de::DeserializeOwned;
use serde::Deserialize;

use crate::folder::{AgentsFolder, Stamp};
use crate::rules::RULES;

/// One JSON file per run.
pub trait Stored: DeserializeOwned {
    const SUFFIX: &'static str;

    /// Run `run_id`'s file as stored: Ok(None) when there is none, Err when it cannot be read or understood.
    fn read(folder: &AgentsFolder, run_id: &str) -> io::Result<Option<Self>> {
        if !valid_id(run_id) {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "invalid agent run id"));
        }
        folder.read(&format!("{run_id}{}", Self::SUFFIX))?.map(|bytes| serde_json::from_slice(&bytes).map_err(io::Error::from)).transpose()
    }
}

/// `registry.AgentRun`: what decides whether a run is still at work, and whether it takes a place on this PC.
#[derive(Debug, Deserialize)]
pub struct RunRecord {
    pub run_id: String,
    pub status: String,
    #[serde(default = "process_kind")]
    pub kind: String,
    pub agent: Option<String>,
    pub pid: Option<i64>,
    pub pid_started: Option<i64>,
    #[serde(default)]
    pub foreign: bool,
    pub served_tools: Option<Vec<String>>,
    pub denied_tools: Option<Vec<String>>,
    pub relaunched_at: Option<f64>,
    pub parent_run_id: Option<String>,
    pub exit_code: Option<i64>,
    #[serde(default)]
    pub started_at: f64,
    pub finished_at: Option<f64>,
    #[serde(default)]
    pub provider: String,
}

fn process_kind() -> String {
    "process".to_owned()
}

impl Stored for RunRecord {
    const SUFFIX: &'static str = ".json";
}

impl RunRecord {
    /// At work for certain: said so, and its very process runs.  Python also counts a run with a message queued for it
    /// or a relaunch due; this front leaves those to Python, which can only make it hand over earlier.
    pub fn at_work(&self) -> bool {
        RULES.at_work.contains(&self.status) && self.process_running()
    }

    /// `AgentRun.working`.
    pub fn on_a_turn(&self) -> bool {
        matches!(self.status.as_str(), "running" | "waiting") && self.process_running()
    }

    /// Its recorded process still runs and is still that process (`AgentRun.process_running`).
    pub fn process_running(&self) -> bool {
        crate::process::running(self.pid, self.pid_started)
    }

    /// Whether `registry._status_for` calls this `process` run « running » while its process runs: no exit recorded,
    /// and not ended with no start time to tell its process from a later one given its pid.
    pub fn may_run(&self) -> bool {
        let ended = RULES.terminal_statuses.contains(&self.status) || self.status == RULES.formerly_interrupted;
        self.exit_code.is_none() && !(ended && self.pid_started.is_none())
    }

    /// The run id a file of the agents folder is the record of, by its name.
    pub fn id_of(name: &str) -> Option<&str> {
        let id = name.strip_suffix(Self::SUFFIX)?;
        (!name.ends_with(Queue::SUFFIX) && !name.starts_with(['.', '#']) && valid_id(id)).then_some(id)
    }

    /// Run `id`'s record, when it is readable and its own.
    pub fn own(folder: &AgentsFolder, id: &str) -> Option<Self> {
        Self::read(folder, id).ok().flatten().filter(|record| record.run_id == id)
    }

    /// The ids of the runs `asked` name, each as `registry.resolve_run_id` would: its own record, else the only record
    /// whose id starts with it.  None as soon as one is not plain (none, several, unreadable): Python then answers.  The
    /// folder is listed once, however many of them are prefixes.
    pub fn resolve_all(folder: &AgentsFolder, asked: &[String]) -> Option<Vec<String>> {
        if !asked.iter().all(|asked| valid_id(asked)) {
            return None;
        }
        let mut ids: Vec<Option<String>> = asked.iter().map(|asked| Self::own(folder, asked).map(|record| record.run_id)).collect();
        if ids.iter().any(Option::is_none) {
            // Per prefix still unnamed: its place, and the record file it begins.
            let mut found: Vec<(usize, Option<String>)> = (0..asked.len()).filter(|at| ids[*at].is_none()).map(|at| (at, None)).collect();
            for name in folder.names().ok()? {
                let Some(id) = Self::id_of(&name) else { continue };
                for (_, only) in found.iter_mut().filter(|(at, _)| name.starts_with(asked[*at].as_str())) {
                    // A second record beginning with it: the prefix names no run.
                    if only.replace(id.to_owned()).is_some() {
                        return None;
                    }
                }
            }
            for (at, only) in found {
                ids[at] = Some(Self::own(folder, &only?)?.run_id);
            }
        }
        ids.into_iter().collect()
    }
}

/// `agent_queue`: the messages and turns waiting for a run.
#[derive(Debug, Deserialize)]
pub struct Queue {
    #[serde(default = "version_one")]
    version: i64,
    #[serde(default)]
    items: Vec<serde_json::Value>,
    #[serde(default)]
    dispatcher_pid: serde_json::Value,
    #[serde(default)]
    dispatcher_started: serde_json::Value,
    #[serde(default)]
    dispatcher_token: serde_json::Value,
}

fn version_one() -> i64 {
    1
}

impl Stored for Queue {
    const SUFFIX: &'static str = ".queue.json";
}

impl Queue {
    fn states(&self) -> impl Iterator<Item = (&serde_json::Value, &str)> {
        self.items.iter().map(|item| (item, item.get("state").map_or("pending", |state| state.as_str().unwrap_or(""))))
    }

    /// Whether an item waits or is being delivered (`agent_queue.ACTIVE`).
    pub fn active(&self) -> bool {
        self.states().any(|(_, state)| matches!(state, "pending" | "running"))
    }

    /// Whether an item waits whose pause before its next try is over (`agent_queue._due`).
    pub fn due(&self, now: f64) -> bool {
        self.states().any(|(item, state)| state == "pending" && item.get("not_before").and_then(serde_json::Value::as_f64).is_none_or(|at| at <= now))
    }

    /// Whether this computer is bringing the run back for an item (`agent_queue.resuming`): one waits or is delivered, and
    /// its dispatcher still runs, or its pause before another try ended less than `gap` ago.
    pub fn bringing_back(&self, now: f64, gap: f64) -> bool {
        let active: Vec<_> = self.items.iter().filter(|item| item.get("state").is_some_and(|state| state == "pending" || state == "running")).collect();
        let pausing = active.iter().any(|item| item.get("not_before").and_then(serde_json::Value::as_f64).is_some_and(|after| now < after + gap));
        let named = self.dispatcher_token.as_str().is_some_and(|token| !token.is_empty()) && self.dispatcher_started.is_i64();
        !active.is_empty() && (pausing || named && crate::process::running(self.dispatcher_pid.as_i64(), self.dispatcher_started.as_i64()))
    }

    /// Whether a turn took up an item past line `answered` of the run's stream, or at a line nobody recorded.
    pub fn taken_up_past(&self, answered: i64) -> bool {
        let said = |item: &serde_json::Value, field: &str| item.get(field).filter(|value| !value.is_null()).cloned();
        self.items.iter().any(|item| said(item, "started_at").is_some() && said(item, "raw_index").and_then(|at| at.as_i64()).is_none_or(|at| at > answered))
    }

    /// Whether an item may be waiting to be read (`state` pending, its default): which ones a turn at work reads is
    /// Python's to say.  A queue of a version this front does not know counts as waiting.
    pub fn may_hold_a_message(&self) -> bool {
        self.version != 1 || self.items.iter().any(|item| item.get("state").is_none_or(|state| state == "pending"))
    }
}

/// A run's file as last read, read again only once it changed.
#[derive(Debug)]
pub struct Kept<T> {
    stamp: Option<Stamp>,
    /// None: there is none, or it cannot be understood.
    file: Option<T>,
}

impl<T> Default for Kept<T> {
    fn default() -> Self {
        Self { stamp: None, file: None }
    }
}

impl<T: Stored> Kept<T> {
    pub fn now(&mut self, folder: &AgentsFolder, run_id: &str) -> Option<&T> {
        let stamp = folder.stamp(&format!("{run_id}{}", T::SUFFIX)).ok().flatten();
        if stamp.is_none() || stamp != self.stamp {
            (self.stamp, self.file) = (stamp, T::read(folder, run_id).ok().flatten());
        }
        self.file.as_ref()
    }
}

/// `registry._RUN_ID`.
pub fn valid_id(id: &str) -> bool {
    (1..=160).contains(&id.len()) && id != "." && id != ".." && id.bytes().all(|byte| byte.is_ascii_alphanumeric() || b"._:@+-".contains(&byte))
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    pub(crate) fn folder() -> (tempfile::TempDir, AgentsFolder) {
        let home = tempfile::tempdir().unwrap();
        let path = home.path().join("agents");
        std::fs::create_dir(&path).unwrap();
        let folder = AgentsFolder::open(home.path(), &path).unwrap();
        (home, folder)
    }

    fn put(folder: &AgentsFolder, name: &str, body: &str) {
        std::fs::write(folder.path.join(name), body).unwrap();
    }

    #[test]
    fn ids_are_the_registry_s() {
        assert!(valid_id("aaa") && valid_id("a.b:c@d+e-f_g") && valid_id(&"a".repeat(160)));
        for refused in ["", ".", "..", "a/b", "a b", "a*", "#x", "é", &"a".repeat(161)] {
            assert!(!valid_id(refused), "{refused:?}");
        }
    }

    #[test]
    fn a_prefix_names_one_record_or_nothing() {
        let (_home, folder) = folder();
        put(&folder, "abcd-1.json", r#"{"run_id":"abcd-1","status":"done"}"#);
        put(&folder, "abcd-1.queue.json", r#"{"version":1,"items":[]}"#);
        put(&folder, "abef-2.json", r#"{"run_id":"abef-2","status":"done"}"#);
        put(&folder, "broken.json", "{");
        put(&folder, "quota.json", r#"{"claude":"x"}"#);
        let named = |asked: &str| RunRecord::resolve_all(&folder, &[asked.to_owned()]).map(|mut ids| ids.remove(0));
        assert_eq!(named("abcd-1").as_deref(), Some("abcd-1"));
        assert_eq!(named("abc").as_deref(), Some("abcd-1"), "its queue is no second match");
        assert_eq!(named("ab"), None, "ambiguous");
        assert_eq!(named("zz"), None);
        assert_eq!(named("broken"), None);
        assert_eq!(named("quota"), None, "a .json of the folder that is no record");
        assert_eq!(named("../abcd-1"), None);
        let both = |asked: [&str; 2]| RunRecord::resolve_all(&folder, &asked.map(str::to_owned));
        assert_eq!(both(["abe", "abcd-1"]), Some(vec!["abef-2".to_owned(), "abcd-1".to_owned()]), "each in its place");
        assert_eq!(both(["abc", "ab"]), None, "one unclear id leaves the whole command to Python");
    }

    #[test]
    fn at_work_needs_both_the_status_and_the_very_process() {
        let me = i64::from(std::process::id());
        let record = |status: &str, pid: i64| -> RunRecord { serde_json::from_str(&format!(r#"{{"run_id":"r","status":"{status}","pid":{pid}}}"#)).unwrap() };
        assert!(record("running", me).at_work() && record("waiting", me).at_work() && record("starting", me).at_work());
        assert!(!record("done", me).at_work() && !record("interrupted", me).at_work());
        assert!(!record("running", 0).at_work());
    }

    #[test]
    fn a_run_ended_for_good_never_counts_whatever_its_pid_answers() {
        let may = |fields: &str| serde_json::from_str::<RunRecord>(&format!(r#"{{"run_id":"r",{fields}}}"#)).unwrap().may_run();
        assert!(may(r#""status":"running""#) && may(r#""status":"starting""#));
        assert!(may(r#""status":"done","pid_started":4"#), "its very process still runs: Python says running");
        assert!(!may(r#""status":"done""#) && !may(r#""status":"crashed""#));
        assert!(!may(r#""status":"running","exit_code":0"#));
    }

    #[test]
    fn a_queue_holds_a_message_when_an_item_is_pending_or_it_cannot_tell() {
        let holds = |body: &str| serde_json::from_str::<Queue>(body).unwrap().may_hold_a_message();
        assert!(!holds(r#"{"version":1,"items":[]}"#) && !holds("{}"));
        assert!(!holds(r#"{"version":1,"items":[{"state":"replied"},{"state":"running"}]}"#));
        assert!(holds(r#"{"version":1,"items":[{"state":"replied"},{"state":"pending"}]}"#));
        assert!(holds(r#"{"version":1,"items":[{}]}"#) && holds(r#"{"version":2,"items":[]}"#));
    }

    #[test]
    fn an_unreadable_queue_is_an_error_and_a_missing_one_is_none() {
        let (_home, folder) = folder();
        assert!(Queue::read(&folder, "r").unwrap().is_none());
        put(&folder, "r.queue.json", "[");
        assert!(Queue::read(&folder, "r").is_err());
    }
}
