//! The places gate (`spawn_line.AtWork`): who takes a place on this computer now, and whether one is free to a run.

use std::collections::{HashMap, HashSet};
use std::io;
use std::path::Path;

use crate::agents::stream;
use crate::aside::{self, Aside};
use crate::folder::{AgentsFolder, Stamp};
use crate::gate::{Gate, Hold, Subject};
use crate::line::Place;
use crate::process::{self, Liveness};
use crate::records::{RunRecord, Stored};
use crate::rules::RULES;

/// The records of the folder that may be at work, each re-read only when its file moved: a folder keeps thousands of
/// ended runs, of which this keeps nothing but their file's stamp (a record whose process ended for good included).
#[derive(Default)]
pub struct Records {
    seen: HashMap<String, Cached>,
    look: u64,
}

/// What one record file held when last read: its stamp, the record while its run may be at work, the last look that
/// listed it.
struct Cached {
    stamp: Stamp,
    record: Option<Box<RunRecord>>,
    listed: u64,
}

impl Records {
    /// The runs whose process is at work here (`registry.running_runs`).
    pub fn running(&mut self, folder: &AgentsFolder) -> io::Result<Vec<&RunRecord>> {
        self.look += 1;
        let listed = self.look;
        for name in folder.names()? {
            let Some(run_id) = RunRecord::id_of(&name) else { continue };
            let Ok(Some(stamp)) = folder.stamp(&name) else { continue };
            match self.seen.get_mut(run_id) {
                Some(cached) if cached.stamp == stamp => cached.listed = listed,
                _ => {
                    // A file no record can be read from is passed over, as Python passes it over.
                    let record = RunRecord::read(folder, run_id).ok().flatten().filter(RunRecord::may_run).map(Box::new);
                    self.seen.insert(run_id.to_owned(), Cached { stamp, record, listed });
                }
            }
        }
        self.seen.retain(|_, cached| cached.listed == listed);
        let running = self.seen.values_mut().filter_map(|cached| {
            let record = cached.record.as_deref()?;
            match process::liveness(record.pid, record.pid_started) {
                Liveness::Running => cached.record.as_deref(),
                Liveness::Ended => {
                    cached.record = None;
                    None
                }
                Liveness::Unknown => None,
            }
        });
        Ok(running.collect())
    }
}

/// Who takes a place (run id -> its parent), and the runs whose place was given back.
#[derive(Debug, Default)]
pub struct AtWork {
    taken: HashMap<String, Option<String>>,
    aside: HashMap<String, Option<String>>,
    /// The entry each run that stepped aside stands under; the others in `aside` only sleep.
    entries: HashMap<String, Aside>,
}

/// A run at work here whose place is not counted.
pub struct Away<'a> {
    /// What it waits on; None: it only sleeps.
    pub entry: Option<&'a Aside>,
    /// The place it gave back is free.
    pub free: bool,
}

/// One place per run, but a run in a place of its own (its parent not at work here) with a child at work shares that
/// place with one of them.
fn taken_places(taken: &HashMap<String, Option<String>>) -> usize {
    let at_work = |run: Option<&String>| run.is_some_and(|run| taken.contains_key(run));
    let sharing: HashSet<&String> = taken.values().flatten().filter(|parent| taken.get(*parent).is_some_and(|above| !at_work(above.as_ref()))).collect();
    taken.len() - sharing.len()
}

impl AtWork {
    /// `SpawnLine._at_work`, of the runs `running` whose process is at work here: those that take a place, those set aside
    /// or resting apart, and the places of the line already starting.
    pub fn look(folder: &AgentsFolder, running: &[&RunRecord], line: &[Place], web_runs: &Path, now: f64) -> Self {
        // The runs the owner started from the web are never counted; an unreadable list names none.
        let owners = aside::owners(web_runs).unwrap_or_default();
        let mut at_work = Self::default();
        // A run's newest entry stands.
        let mut standing: HashMap<String, Vec<Aside>> = HashMap::new();
        for entry in aside::standing(folder) {
            standing.entry(entry.run_id.clone()).or_default().push(entry);
        }
        for run in running {
            if run.kind != "process" || run.foreign || owners.contains(&run.run_id) || !aside::takes_place(run) {
                continue;
            }
            let said = stream::agent_wrote_at(folder, &run.run_id, &run.provider, run.finished_at);
            // Aside: it stepped aside and wrote nothing since, or its agent is silent and only sleeps.
            let mut entries = standing.remove(&run.run_id).unwrap_or_default();
            entries.retain(|entry| said.unwrap_or(0.0) <= entry.since + RULES.aside_grace_seconds);
            let stepped = entries.pop().map(|entry| at_work.entries.insert(run.run_id.clone(), entry)).is_some();
            let resting = !stepped && now - said.unwrap_or(run.started_at) >= RULES.rest_seconds && run.pid.is_some_and(process::sleeps_in_shell);
            let list = if stepped || resting { &mut at_work.aside } else { &mut at_work.taken };
            list.insert(run.run_id.clone(), run.parent_run_id.clone());
        }
        for place in line.iter().filter(|place| place.starting()) {
            if let Some(run_id) = place.run_id() {
                at_work.taken.insert(run_id.to_owned(), place.parent().map(str::to_owned));
            }
        }
        at_work
    }

    /// The run's place as a listing says it, when it gave it back or only sleeps.
    pub fn aside(&self, run: &str) -> Option<Away<'_>> {
        self.aside.contains_key(run).then(|| Away { entry: self.entries.get(run), free: self.giving(run) })
    }

    /// Whether a child of `parent` takes no place of its own: `parent` works here in a place of its own, no child yet.
    fn shares(&self, parent: &str) -> bool {
        self.taken.get(parent).is_some_and(|above| {
            !above.as_ref().is_some_and(|above| self.taken.contains_key(above)) && !self.taken.values().flatten().any(|other| other == parent)
        })
    }

    /// Whether the place `run` gave back is free: back at work alone it would take one.
    fn giving(&self, run: &str) -> bool {
        let Some(parent) = self.aside.get(run) else { return false };
        let mut back = self.taken.clone();
        back.insert(run.to_owned(), parent.clone());
        taken_places(&back) > taken_places(&self.taken)
    }

    /// `SpawnLine._fits`: it shares its parent's place, or a place is free and it is first in line or its parent gave
    /// its own back and it gives way to none.
    pub fn fits(&self, who: &Subject<'_>, limit: usize) -> bool {
        who.parent.is_some_and(|parent| self.shares(parent))
            || ((who.first || !who.behind && who.parent.is_some_and(|parent| self.giving(parent))) && taken_places(&self.taken) < limit)
    }
}

/// The places gate for one look at the line.
pub struct Places<'a> {
    pub folder: &'a AgentsFolder,
    pub records: &'a mut Records,
    pub line: &'a [Place],
    pub limit: usize,
    pub web_runs: &'a Path,
    pub now: f64,
    /// The look, taken when first needed and kept for the rest of it.
    pub at_work: Option<AtWork>,
}

impl Places<'_> {
    pub fn at_work(&mut self) -> io::Result<&AtWork> {
        let look = match self.at_work.take() {
            Some(look) => look,
            None => AtWork::look(self.folder, &self.records.running(self.folder)?, self.line, self.web_runs, self.now),
        };
        Ok(self.at_work.insert(look))
    }
}

impl Gate for Places<'_> {
    /// A folder that cannot be listed holds nothing here: the full waiter then judges.
    fn check(&mut self, who: &Subject<'_>) -> Option<Hold> {
        let limit = self.limit;
        self.at_work().is_ok_and(|at_work| !at_work.fits(who, limit)).then_some(Hold::Places)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn runs(listed: &[(&str, Option<&str>)]) -> HashMap<String, Option<String>> {
        listed.iter().map(|(run, parent)| ((*run).to_owned(), parent.map(str::to_owned))).collect()
    }

    fn fits(taken: &[(&str, Option<&str>)], aside: &[(&str, Option<&str>)], limit: usize, parent: Option<&str>, first: bool) -> bool {
        AtWork { taken: runs(taken), aside: runs(aside), entries: HashMap::new() }.fits(&Subject { parent, first, behind: false }, limit)
    }

    #[test]
    fn a_run_and_its_first_child_share_one_place_one_level_deep() {
        assert_eq!(taken_places(&runs(&[("a", None)])), 1);
        assert_eq!(taken_places(&runs(&[("a", None), ("b", Some("a"))])), 1);
        assert_eq!(taken_places(&runs(&[("a", None), ("b", Some("a")), ("c", Some("a"))])), 2);
        assert_eq!(taken_places(&runs(&[("a", None), ("b", Some("a")), ("c", Some("b"))])), 2);
        assert_eq!(taken_places(&runs(&[("b", Some("gone")), ("c", Some("b"))])), 1, "its parent not at work: a place of its own");
    }

    #[test]
    fn the_head_takes_a_free_place_and_others_only_a_shared_or_given_back_one() {
        assert!(fits(&[], &[], 1, None, true) && !fits(&[], &[], 1, None, false));
        assert!(!fits(&[("a", None)], &[], 1, None, true) && fits(&[("a", None)], &[], 2, None, true));
        assert!(fits(&[("lead", None)], &[], 1, Some("lead"), false), "the child shares its parent's place");
        assert!(!fits(&[("lead", None), ("one", Some("lead"))], &[], 1, Some("lead"), true), "shared already");
        assert!(!fits(&[("top", None), ("lead", Some("top"))], &[], 1, Some("lead"), true), "one level only");
        assert!(fits(&[], &[("lead", None)], 1, Some("lead"), false), "its parent gave its place back");
        assert!(!fits(&[("x", None)], &[("lead", None)], 1, Some("lead"), false), "given back, and taken since");
        assert!(!fits(&[], &[("other", None)], 1, Some("lead"), false));
    }
}
