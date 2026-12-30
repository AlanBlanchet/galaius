//! A run that only waits on its agents gives its place on this PC back (`spawn_line.SpawnLine.aside`).  This front
//! writes the same entry, in the same shared state, under the same lock, while it waits; the Python wait it turns into
//! ends it (`SpawnLine.leaving`).  An entry lasts while the process holding it does, so a front that dies gives nothing
//! away for good.

use std::collections::HashSet;
use std::io;
use std::path::Path;
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::folder::AgentsFolder;
use crate::process::{self, Stat};
use crate::records::RunRecord;
use crate::rules::RULES;

/// `spawn_line.Aside`.
#[derive(Debug, Serialize, Deserialize)]
pub struct Aside {
    holder: i64,
    holder_started: Option<i64>,
    pub run_id: String,
    pub since: f64,
    #[serde(default)]
    pub waits_on: Vec<String>,
    #[serde(default)]
    waiting_since: Option<f64>,
    #[serde(default)]
    left_at: Option<f64>,
    /// Fields a newer galaius writes, kept as they are.
    #[serde(flatten)]
    rest: Map<String, Value>,
}

impl Aside {
    /// Its wait still lasts.
    fn open(&self) -> bool {
        self.left_at.is_none()
    }

    /// The very process holding it still runs (`Held.held`).
    fn held(&self) -> bool {
        self.holder_started.is_some() && process::running(Some(self.holder), self.holder_started)
    }

    /// `SpawnLine._live`: ended within the gap a next wait may carry it on, or held by a process that still runs.
    fn live(&self, now: f64) -> bool {
        match self.left_at {
            Some(left) => now - left <= RULES.waiting_gap_seconds,
            None => self.held(),
        }
    }

    /// When its run began waiting.
    pub fn carried_start(&self) -> f64 {
        self.waiting_since.filter(|at| *at != 0.0).unwrap_or(self.since)
    }
}

/// One element of the shared list: an entry read here, or one written otherwise, kept for Python to judge.
#[derive(Debug, Serialize, Deserialize)]
#[serde(untagged)]
enum Entry {
    Aside(Aside),
    Unknown(Value),
}

impl Entry {
    /// The entry of run `run_id` this is, if it is one read here.
    fn of(&mut self, run_id: &str) -> Option<&mut Aside> {
        match self {
            Self::Aside(aside) if aside.run_id == run_id => Some(aside),
            _ => None,
        }
    }

    fn live(&self, now: f64) -> bool {
        match self {
            Self::Aside(aside) => aside.live(now),
            Self::Unknown(_) => true,
        }
    }
}

/// The runs the owner started himself from the web (`machine.web_runs.WebRuns`, its file `web_runs`): never counted.
pub fn owners(web_runs: &Path) -> io::Result<HashSet<String>> {
    let bytes = match std::fs::read(web_runs) {
        Ok(bytes) => bytes,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(HashSet::new()),
        Err(error) => return Err(error),
    };
    let runs: Vec<Value> = serde_json::from_slice(&bytes)?;
    runs.iter()
        .map(|run| run.get("run_id").and_then(Value::as_str).map(str::to_owned))
        .collect::<Option<_>>()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "a web run without an id"))
}

/// The runs standing aside as a reader sees them, no lock taken and nothing rewritten: each entry still open and held.
/// A list that cannot be read names none.
pub fn standing(folder: &AgentsFolder) -> Vec<Aside> {
    let raw = folder.read(&format!("#{}.state", RULES.aside_state)).ok().flatten().unwrap_or_default();
    let entries: Vec<Entry> = serde_json::from_slice(&raw).unwrap_or_default();
    entries
        .into_iter()
        .filter_map(|entry| match entry {
            Entry::Aside(aside) if aside.open() && aside.held() => Some(aside),
            _ => None,
        })
        .collect()
}

/// `spawn_line.takes_place`.
pub fn takes_place(run: &RunRecord) -> bool {
    let denied = |tool: &String| run.denied_tools.as_ref().is_some_and(|denied| denied.contains(tool));
    let own = |name: &str| RULES.light_own_tools.iter().any(|light| light == name) || RULES.light_own_prefixes.iter().any(|start| name.starts_with(start));
    let light = |tool: &String| RULES.light_tools.contains(tool) || tool.strip_prefix(&RULES.tool_prefix).is_some_and(own) || denied(tool);
    !run.agent.as_ref().is_some_and(|agent| RULES.direction_roles.contains(agent)) && !run.served_tools.as_ref().is_some_and(|served| served.iter().all(light))
}

/// `SpawnLine._exempt`: never held, so never set aside.
pub fn exempt(run: &RunRecord, owners: &HashSet<String>) -> bool {
    run.kind != "process"
        || run.foreign
        || owners.contains(&run.run_id)
        || !takes_place(run)
        || run.agent.as_ref().is_some_and(|agent| RULES.unqueued_roles.contains(agent))
}

/// The list after run `run_id` is set aside by process `holder` at `now` (`SpawnLine.aside`, entering): its ended
/// entries give way to the new one, which carries the earliest of their starts; one still open (another wait of the
/// run) stays.
fn entered(mut entries: Vec<Entry>, run_id: &str, waits_on: &[String], holder: (i64, i64), now: f64) -> Vec<Entry> {
    entries.retain(|entry| entry.live(now));
    let ended = entries.iter_mut().filter_map(|entry| entry.of(run_id).filter(|aside| !aside.open()).map(|aside| aside.carried_start()));
    let since = ended.min_by(f64::total_cmp).unwrap_or(now);
    entries.retain_mut(|entry| entry.of(run_id).is_none_or(|aside| aside.open()));
    entries.push(Entry::Aside(Aside {
        holder: holder.0,
        holder_started: Some(holder.1),
        run_id: run_id.to_owned(),
        since: now,
        waits_on: waits_on.to_vec(),
        waiting_since: Some(since),
        left_at: None,
        rest: Map::new(),
    }));
    entries
}

/// The list as run `run_id` stops being set aside at `now` (`SpawnLine.leaving`): every entry of its own still open ends.
fn left(mut entries: Vec<Entry>, run_id: &str, now: f64) -> Vec<Entry> {
    entries.retain(|entry| entry.live(now));
    for aside in entries.iter_mut().filter_map(|entry| entry.of(run_id)).filter(|aside| aside.open()) {
        aside.left_at = Some(now);
    }
    entries
}

/// What runs between two tries of the list's lock while another process holds it; false gives the change up.
pub type Pause<'a> = &'a mut dyn FnMut(Duration) -> bool;

fn change(folder: &AgentsFolder, pause: Pause, apply: impl FnOnce(Vec<Entry>, f64) -> Vec<Entry>) -> io::Result<()> {
    folder.shared_state_unless(&RULES.aside_state, pause, |raw| {
        // Anything but a list is Python's to keep aside and start over: this front then writes nothing.
        let entries: Vec<Entry> = match raw.as_deref() {
            None | Some([]) => Vec::new(),
            Some(bytes) => serde_json::from_slice(bytes)?,
        };
        let now = std::time::UNIX_EPOCH.elapsed().map_err(io::Error::other)?.as_secs_f64();
        Ok(((), Some(serde_json::to_vec(&apply(entries, now))?)))
    })
}

/// Set run `run_id` aside, held by this process.
pub fn enter(folder: &AgentsFolder, run_id: &str, waits_on: &[String], pause: Pause) -> io::Result<()> {
    let me = i64::from(std::process::id());
    let started = Stat::of(me).ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "own /proc entry"))?.started;
    change(folder, pause, |entries, now| entered(entries, run_id, waits_on, (me, started), now))
}

/// Run `run_id` counts again.
pub fn leave(folder: &AgentsFolder, run_id: &str, pause: Pause) -> io::Result<()> {
    change(folder, pause, |entries, now| left(entries, run_id, now))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn run(fields: Value) -> RunRecord {
        let mut record = json!({"run_id": "r", "status": "running"});
        record.as_object_mut().unwrap().extend(fields.as_object().unwrap().clone());
        serde_json::from_value(record).unwrap()
    }

    #[test]
    fn who_takes_a_place_follows_the_tools_served() {
        assert!(takes_place(&run(json!({}))), "not limited");
        assert!(takes_place(&run(json!({"served_tools": ["Read", "Bash"]}))));
        assert!(!takes_place(&run(json!({"served_tools": ["Read", "mcp__galaius__ext__a__b"]}))));
        assert!(!takes_place(&run(json!({"served_tools": ["Read", "Bash"], "denied_tools": ["Bash"]}))));
        assert!(!takes_place(&run(json!({"served_tools": []}))), "nothing served");
        assert!(!takes_place(&run(json!({"agent": "production-manager", "served_tools": null}))), "gives work out, starts none here itself");
        assert!(takes_place(&run(json!({"served_tools": null, "denied_tools": null}))));
    }

    #[test]
    fn every_exempt_run_is_left_alone() {
        let none = HashSet::new();
        assert!(!exempt(&run(json!({"agent": "tester"})), &none));
        for fields in [json!({"kind": "conversation"}), json!({"foreign": true}), json!({"agent": "deployer"}), json!({"served_tools": ["Read"]})] {
            assert!(exempt(&run(fields.clone()), &none), "{fields}");
        }
        assert!(exempt(&run(json!({})), &HashSet::from(["r".to_owned()])), "the owner's own web run");
    }

    #[test]
    fn web_runs_file_absent_is_nobody_and_unreadable_is_an_error() {
        let folder = tempfile::tempdir().unwrap();
        let file = folder.path().join("machine-agent-runs.json");
        assert!(owners(&file).unwrap().is_empty());
        std::fs::write(&file, r#"[{"run_id":"a","root":"p"}]"#).unwrap();
        assert!(owners(&file).unwrap().contains("a"));
        std::fs::write(&file, "nope").unwrap();
        assert!(owners(&file).is_err());
    }

    const NOW: f64 = 10_000.0;

    fn me() -> (i64, i64) {
        let me = i64::from(std::process::id());
        (me, Stat::of(me).unwrap().started)
    }

    /// Run `run`, held by this process unless `started` says otherwise, waiting since `since`.
    fn entry(run: &str, started: i64, since: f64, left: Option<f64>) -> Value {
        json!({"holder": me().0, "holder_started": started, "run_id": run, "since": since, "waits_on": [], "waiting_since": since, "left_at": left})
    }

    fn read(values: Vec<Value>) -> Vec<Entry> {
        serde_json::from_value(Value::Array(values)).unwrap()
    }

    /// Each element's run, start and whether it is open.
    fn shape(entries: &[Entry]) -> Vec<(String, f64, bool)> {
        let written = serde_json::to_value(entries).unwrap();
        written
            .as_array()
            .unwrap()
            .iter()
            .map(|e| (e["run_id"].as_str().unwrap_or("?").to_owned(), e["since"].as_f64().unwrap_or(-1.0), e["left_at"].is_null()))
            .collect()
    }

    #[test]
    fn entering_gives_way_to_the_run_s_ended_waits_and_keeps_its_open_ones() {
        let started = me().1;
        let before = read(vec![
            entry("r", started, 9000.0, Some(NOW - 30.0)), // ended 30 s ago: gives way, its start carried on
            entry("r", started, 100.0, Some(NOW - 61.0)),  // ended past the gap: forgotten, its start too
            entry("r", started, 8000.0, None),             // another wait of the run, still on: stays
            entry("other", started, 1.0, None),            // held by a live process: kept
            entry("gone", started + 1, 1.0, None),         // its holder's pid was reused: dropped
            json!({"something": "newer"}),                 // not judged here: kept
        ]);
        let after = entered(before, "r", &["x".to_owned()], me(), NOW);
        assert_eq!(shape(&after), [("r".into(), 8000.0, true), ("other".into(), 1.0, true), ("?".into(), -1.0, true), ("r".into(), NOW, true)]);
        let written = serde_json::to_value(&after).unwrap();
        assert_eq!((&written[3]["waiting_since"], &written[3]["waits_on"], &written[2]), (&json!(9000.0), &json!(["x"]), &json!({"something": "newer"})));
    }

    #[test]
    fn leaving_ends_every_open_wait_of_the_run_and_no_other_and_keeps_unknown_fields() {
        let started = me().1;
        let mut newer = entry("r", started, 2.0, None);
        newer["a_newer_field"] = json!(7);
        let after =
            left(read(vec![entry("r", started, 1.0, None), newer, entry("other", started, 3.0, None), entry("r", started, 4.0, Some(NOW - 1.0))]), "r", NOW);
        assert_eq!(shape(&after), [("r".into(), 1.0, false), ("r".into(), 2.0, false), ("other".into(), 3.0, true), ("r".into(), 4.0, false)]);
        let written = serde_json::to_value(&after).unwrap();
        assert_eq!((&written[1]["a_newer_field"], &written[3]["left_at"]), (&json!(7), &json!(NOW - 1.0)));
    }

    #[test]
    fn a_corrupt_state_is_never_overwritten() {
        let home = tempfile::tempdir().unwrap();
        let path = home.path().join("agents");
        std::fs::create_dir(&path).unwrap();
        let folder = AgentsFolder::open(home.path(), &path).unwrap();
        std::fs::write(path.join("#spawn-aside.state"), "{not a list").unwrap();
        let wait = &mut |_| true;
        assert!(enter(&folder, "r", &[], wait).is_err() && leave(&folder, "r", wait).is_err());
        assert_eq!(std::fs::read_to_string(path.join("#spawn-aside.state")).unwrap(), "{not a list");
        std::fs::write(path.join("#spawn-aside.state"), "").unwrap();
        enter(&folder, "r", &[], wait).unwrap();
        leave(&folder, "r", wait).unwrap();
        let written: Vec<Value> = serde_json::from_slice(&std::fs::read(path.join("#spawn-aside.state")).unwrap()).unwrap();
        assert!(written.len() == 1 && written[0]["left_at"].is_f64());
    }
}
