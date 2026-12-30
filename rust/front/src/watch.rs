//! This computer's line as whoever holds a place in it sees it (`Watch`), and one run's wait there (`Vigil`).

use std::path::PathBuf;
use std::time::Duration;

use serde::Deserialize;

use crate::folder::AgentsFolder;
use crate::gate::{Gate, Hold};
use crate::line::{self, Place, Ready, Verdict};
use crate::memory::{MemoryGate, SoftMemory};
use crate::places::{Places, Records};
use crate::rules::RULES;

/// `spawn_line.LineGates`: what the gates read, as Python last read it.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Gates {
    limit: usize,
    memory: Option<SoftMemory>,
    agents: PathBuf,
    web_runs: PathBuf,
}

pub fn now() -> f64 {
    std::time::UNIX_EPOCH.elapsed().map_or(0.0, |since| since.as_secs_f64())
}

/// This computer's line as its gates see it: the registry, what the gates read, and the records already looked at.
pub struct Watch {
    pub gates: Gates,
    pub folder: AgentsFolder,
    pub records: Records,
}

impl Watch {
    /// Err names a registry this program will not open: Python then waits itself.
    pub fn open(gates: Gates) -> Result<Self, String> {
        let home = std::env::var_os("HOME").map(PathBuf::from).ok_or("no home folder")?;
        let folder = AgentsFolder::open(&home, &gates.agents).map_err(|error| format!("cannot open {}: {error}", gates.agents.display()))?;
        Ok(Self { gates, folder, records: Records::default() })
    }

    pub fn state(&self, name: &str) -> Option<Option<Vec<u8>>> {
        self.folder.read(&format!("#{name}.state")).ok()
    }

    /// The line as stored; None when it cannot be read.
    pub fn line(&self) -> Option<Vec<Place>> {
        Place::line(self.state(&RULES.line.state)?.as_deref())
    }

    /// The gates a run waiting for a place passes, memory then places, for one look at `line`.
    pub fn gates_on<'a>(&'a mut self, line: &'a [Place], now: f64) -> (Option<MemoryGate<'a>>, Places<'a>) {
        let memory = self.gates.memory.as_ref().map(|limits| MemoryGate { limits, folder: &self.folder, now, small: false });
        let places =
            Places { folder: &self.folder, records: &mut self.records, line, limit: self.gates.limit, web_runs: &self.gates.web_runs, now, at_work: None };
        (memory, places)
    }

    /// Why this run may not start now, asked of the gates; None when they let it, or cannot tell (the full waiter then
    /// judges).  First in line and held, it publishes who may start ahead of the line, as the full waiter does.
    pub fn held_back(&mut self, run_id: &str, line: &[Place], now: f64) -> Option<Hold> {
        let mine = line.iter().find(|place| place.run_id() == Some(run_id))?;
        if mine.unqueued() {
            return None; // neither a place nor the memory holds it: the full waiter starts it at once
        }
        let first = line::head(line).is_some_and(|head| head.run_id() == mine.run_id());
        let who = mine.subject(line, first);
        let limit = self.gates.limit;
        let mut gates = self.gates_on(line, now);
        if let Some(memory) = &mut gates.0 {
            memory.small = mine.directs();
        }
        if !mine.queued() {
            // Held at launch: only a hold of the memory alone is asked here, every other cause by the full waiter.
            return if mine.held_for_memory() { gates.0.check(&who) } else { None };
        }
        if line::orphan_ahead(line, run_id) {
            return None;
        }
        if mine.directs() {
            return gates.0.check(&who);
        }
        let hold = gates.check(&who)?;
        if first {
            let ids: Vec<&str> = match (hold, gates.1.at_work()) {
                (Hold::Places, Ok(at_work)) => line
                    .iter()
                    .filter(|place| place.queued() && at_work.fits(&place.subject(line, false), limit))
                    .filter_map(Place::run_id)
                    .collect(),
                _ => Vec::new(), // past the memory limit no turn starts, a shared place's neither
            };
            drop(gates);
            // A publication that cannot be written leaves the others to find the line stale.
            let _ = self
                .folder
                .shared_state(&RULES.line.ready_state, |raw| Ok(((), Ready::read(raw.as_deref()).outdated(now, &ids).then(|| Ready::write(now, &ids)))));
        }
        Some(hold)
    }
}

/// One run's wait for its place.  Its own gates are asked first; only when they let it start is it `Wake`, for a full look
/// (Python's) that starts it, or says it must still wait (`refused`).
///
/// A gate held here and open for Python would delay a start, so it never lasts: past `native_recheck_seconds` of holding,
/// the full look is taken anyway, and at once when a place ahead names a holder that has ended (`line::orphan_ahead`).  A
/// gate open here and held for Python costs one full look, each next one further apart.
#[derive(Debug)]
pub struct Vigil {
    run_id: String,
    /// Its place is a spawn's, else a resumed turn's.
    spawn: bool,
    /// Since when it waits with no full look.
    since: f64,
    /// Since when its gates have held it here.
    held_since: Option<f64>,
    /// Full looks in a row that found it still waiting.
    refused: u32,
    /// Asleep until then.
    asleep: f64,
}

impl Vigil {
    pub fn new(run_id: &str, spawn: bool, now: f64) -> Self {
        Self { run_id: run_id.to_owned(), spawn, since: now, held_since: None, refused: 0, asleep: now }
    }

    pub fn asleep(&self, now: f64) -> bool {
        now < self.asleep
    }

    /// `line`: None when it cannot be read.
    pub fn look(&mut self, watch: &mut Watch, line: Option<&[Place]>, now: f64) -> Verdict {
        if self.asleep(now) {
            return Verdict::Sleep;
        }
        self.asleep = now + RULES.line.poll_seconds;
        let ready = Ready::read(watch.state(&RULES.line.ready_state).flatten().as_deref());
        match line::verdict(line, &ready, &self.run_id, self.spawn, now, self.since) {
            Verdict::Wake => {}
            other => return other,
        }
        if line.is_some_and(|line| watch.held_back(&self.run_id, line, now).is_some()) {
            self.refused = 0;
            if now - *self.held_since.get_or_insert(now) < RULES.line.native_recheck_seconds {
                return Verdict::Sleep;
            }
        }
        Verdict::Wake
    }

    /// The full look it woke for found it still waiting.
    pub fn refused(&mut self, now: f64) {
        self.refused = self.refused.saturating_add(1);
        (self.since, self.held_since, self.asleep) = (now, None, now + pause(self.refused).as_secs_f64());
    }
}

/// The pause after the `refused`-th full look in a row that found the run still waiting: the poll, doubled each time.
fn pause(refused: u32) -> Duration {
    let seconds = RULES.line.poll_seconds * 2_f64.powi(refused.saturating_sub(1).min(16) as i32);
    Duration::from_secs_f64(seconds.min(RULES.line.native_backoff_max_seconds))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn refused_looks_grow_apart_up_to_the_cap() {
        let seconds: Vec<f64> = (1..=7).map(|refused| pause(refused).as_secs_f64()).collect();
        assert_eq!(seconds, [3.0, 6.0, 12.0, 24.0, 48.0, 60.0, 60.0]);
        assert_eq!(pause(u32::MAX).as_secs_f64(), 60.0);
    }

    #[test]
    fn a_run_first_in_line_wakes_when_a_place_is_free_then_later_each_time_it_is_refused() {
        let (_home, folder) = crate::records::tests::folder();
        let gates = serde_json::from_str(r#"{"limit":1,"memory":null,"agents":"/h","web_runs":"/h/web.json"}"#).unwrap();
        let mut watch = Watch { gates, folder, records: Records::default() };
        let line = Place::line(Some(br#"[{"run_id":"r","state":"waiting","said":"","spawn":null}]"#)).unwrap();
        let mut vigil = Vigil::new("r", false, 100.0);
        assert_eq!(vigil.look(&mut watch, Some(&line), 100.0), Verdict::Wake);
        vigil.refused(100.0);
        assert_eq!(vigil.look(&mut watch, Some(&line), 102.0), Verdict::Sleep);
        assert_eq!(vigil.look(&mut watch, Some(&line), 103.0), Verdict::Wake);
        vigil.refused(103.0);
        assert_eq!(vigil.look(&mut watch, Some(&line), 108.0), Verdict::Sleep);
        assert_eq!(vigil.look(&mut watch, Some(&line), 109.0), Verdict::Wake);
        watch.gates.limit = 0;
        assert_eq!(vigil.look(&mut watch, Some(&line), 112.0), Verdict::Sleep, "no place");
        assert_eq!(vigil.look(&mut watch, Some(&line), 112.0 + RULES.line.native_recheck_seconds), Verdict::Wake, "Python looks anyway");
        assert_eq!(Vigil::new("other", false, 0.0).look(&mut watch, Some(&line), 1.0), Verdict::Gone);
        assert_eq!(Vigil::new("r", true, 0.0).look(&mut watch, Some(&line), 1.0), Verdict::Gone, "a spawn's place is another");
    }
}
