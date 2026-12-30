//! The line runs wait in (`spawn_line`): its places and its head's publication, read as the lean waiter reads them
//! (`spawn_wait`), and what that waiter does at each look (`verdict`).

use std::collections::HashSet;

use serde_json::{json, Map, Value};

use crate::gate::Subject;
use crate::process;
use crate::rules::RULES;

/// One place of the line, read leniently: only what a waiter looks at, nothing rewritten.
#[derive(Debug)]
pub struct Place(Map<String, Value>);

/// Python's truth of a stored value.
fn truthy(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null) => false,
        Some(Value::Bool(set)) => *set,
        Some(Value::Number(number)) => number.as_f64() != Some(0.0),
        Some(Value::String(text)) => !text.is_empty(),
        Some(Value::Array(list)) => !list.is_empty(),
        Some(Value::Object(fields)) => !fields.is_empty(),
    }
}

impl Place {
    /// The line's places; None when the state is not JSON (the full waiter judges).  An absent state is an empty line.
    pub fn line(raw: Option<&[u8]>) -> Option<Vec<Self>> {
        let Some(raw) = raw.filter(|raw| !raw.is_empty()) else { return Some(Vec::new()) };
        let Value::Array(listed) = serde_json::from_slice(raw).ok()? else { return None };
        Some(listed.into_iter().filter_map(|entry| if let Value::Object(fields) = entry { Some(Self(fields)) } else { None }).collect())
    }

    fn text(&self, field: &str) -> Option<&str> {
        self.0.get(field).and_then(Value::as_str)
    }

    pub fn run_id(&self) -> Option<&str> {
        self.text("run_id")
    }

    pub fn parent(&self) -> Option<&str> {
        self.text("parent_run_id")
    }

    /// The run whose place it may share, or take back (`Place.shared_with`): none for a word asked beside its caller's work.
    pub fn shared_with(&self) -> Option<&str> {
        if truthy(self.0.get("yields")) { None } else { self.parent() }
    }

    /// Of a project that goes last here, as the line's last look said (`Place.gives_way`).
    fn gives_way(&self) -> bool {
        truthy(self.0.get("gives_way"))
    }

    /// It, as the gates ask it: `first` in `line`, or giving way to a run waiting there (`Place.behind`).
    pub fn subject(&self, line: &[Self], first: bool) -> Subject<'_> {
        Subject { parent: self.shared_with(), first, behind: self.gives_way() && line.iter().any(|other| other.queued() && !other.gives_way()) }
    }

    fn waiting(&self) -> bool {
        self.text("state") == Some("waiting")
    }

    /// Held at launch, its cause said: never ahead of the line.
    fn held(&self) -> bool {
        truthy(self.0.get("said"))
    }

    /// Of a role neither a place nor the memory holds (`SpawnLine.unqueued_roles`' default: the deployer).
    pub fn unqueued(&self) -> bool {
        self.text("role").is_some_and(|role| RULES.unqueued_roles.iter().any(|unqueued| unqueued == role))
    }

    /// Of a role that gives work out (`PlaceRules.direction_roles`): the memory alone holds it.
    pub fn directs(&self) -> bool {
        self.text("role").is_some_and(|role| RULES.direction_roles.iter().any(|directs| directs == role))
    }

    /// Waiting for a place only (`Place.queued`).
    pub fn queued(&self) -> bool {
        self.waiting() && !self.held()
    }

    /// Admitted, its process not on record yet, and the process starting it still there: it counts as at work.
    pub fn starting(&self) -> bool {
        self.text("state") == Some("starting")
            && self
                .0
                .get("holder_started")
                .and_then(Value::as_i64)
                .is_some_and(|started| process::running(self.0.get("holder").and_then(Value::as_i64), Some(started)))
    }

    fn holds(&self) -> &[Value] {
        self.0.get("holds").and_then(Value::as_array).map_or(&[], Vec::as_slice)
    }

    /// Held, by the computer's memory alone: a hold this program can ask about itself.
    pub fn held_for_memory(&self) -> bool {
        self.held() && !self.holds().is_empty() && self.holds().iter().all(|hold| hold.pointer("/cause/reason").and_then(Value::as_str) == Some("memory"))
    }

    /// How often a held run is looked at (`spawn_wait.verdict`): any one hold lifting starts it, so soon once the earliest
    /// reopening it names has passed, or when a cause names none and is no hold of the switch rule; one of the switch rule,
    /// less often; None: not before a reopening.
    fn recheck(&self, now: f64) -> Option<f64> {
        let until = |hold: &Value| hold.pointer("/cause/until").filter(|until| !until.is_null()).cloned();
        let switched = |hold: &Value| truthy(hold.get("switch"));
        let holds = self.holds();
        let earliest = holds.iter().filter_map(|hold| until(hold).and_then(|until| until.as_f64())).min_by(f64::total_cmp);
        let soon = earliest.is_some_and(|reopens| now >= reopens) || holds.is_empty() || holds.iter().any(|hold| until(hold).is_none() && !switched(hold));
        if soon {
            return Some(RULES.line.hold_recheck_seconds);
        }
        holds.iter().any(switched).then_some(RULES.line.switch_recheck_seconds)
    }
}

/// The first run waiting only for a place.
pub fn head(line: &[Place]) -> Option<&Place> {
    line.iter().find(|place| place.queued())
}

/// Whether a place ahead of `run_id`'s, not failed, names a holder that has ended: `SpawnLine._prune` rewrites it at the
/// full waiter's next look (dropped, failed, or kept with no holder for `revive`), so what is ahead of the run here is not
/// what Python sees.  One kept for `revive` names no holder any more, and is judged here again.
pub fn orphan_ahead(line: &[Place], run_id: &str) -> bool {
    line.iter().take_while(|place| place.run_id() != Some(run_id)).any(|place| {
        let started = place.0.get("holder_started").and_then(Value::as_i64);
        place.text("state") != Some("failed")
            && started.is_some()
            && process::liveness(place.0.get("holder").and_then(Value::as_i64), started) == process::Liveness::Ended
    })
}

/// The head's publication: when, and the runs it found startable ahead of the line.
#[derive(Debug, Default, PartialEq)]
pub struct Ready {
    pub at: f64,
    pub ids: HashSet<String>,
}

impl Ready {
    /// None named at time 0 when absent or unreadable.
    pub fn read(raw: Option<&[u8]>) -> Self {
        let parsed = || -> Option<Self> {
            let said: Value = serde_json::from_slice(raw?).ok()?;
            let ids = said.get("ids")?.as_array()?.iter().filter_map(Value::as_str).map(str::to_owned).collect();
            Some(Self { at: said.get("at")?.as_f64()?, ids })
        };
        parsed().unwrap_or_default()
    }

    pub fn write(now: f64, ids: &[&str]) -> Vec<u8> {
        json!({"at": now, "ids": ids}).to_string().into_bytes()
    }

    /// Whether a head finding `ids` writes them: they changed, or the publication grows old (`SpawnLine._publish`).
    pub fn outdated(&self, now: f64, ids: &[&str]) -> bool {
        self.ids.len() != ids.len() || !ids.iter().all(|id| self.ids.contains(*id)) || now - self.at > RULES.line.ready_refresh_seconds
    }
}

/// What a waiter does at one look (`spawn_wait.Verdict`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Verdict {
    /// Its place is not waiting any more: nothing to hold.
    Gone,
    /// Its turn is judged now.
    Wake,
    Sleep,
}

/// `spawn_wait.verdict`: `line` None when unreadable; `since`: when this waiter began, the earliest a missing head
/// counts from; `spawn`: its place is a spawn's, else a resumed turn's.
pub fn verdict(line: Option<&[Place]>, ready: &Ready, run_id: &str, spawn: bool, now: f64, since: f64) -> Verdict {
    let Some(line) = line else { return Verdict::Wake };
    let its_own = |place: &&Place| place.waiting() && place.0.get("spawn").is_some_and(Value::is_object) == spawn;
    let Some(mine) = line.iter().find(|place| place.run_id() == Some(run_id)).filter(its_own) else { return Verdict::Gone };
    let wake = |wakes: bool| if wakes { Verdict::Wake } else { Verdict::Sleep };
    if (mine.unqueued() || mine.directs()) && mine.0.get("holds").and_then(Value::as_array).is_none_or(Vec::is_empty) {
        return Verdict::Wake;
    }
    if mine.held() {
        return wake(mine.recheck(now).is_some_and(|every| now - since > every));
    }
    if head(line).is_some_and(|head| head.run_id() == Some(run_id)) {
        return Verdict::Wake;
    }
    if ready.ids.contains(run_id) && now - ready.at <= RULES.line.ready_ttl_seconds {
        return Verdict::Wake;
    }
    wake(now - ready.at.max(since) > RULES.line.stale_seconds)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn place(run_id: &str, extra: Value) -> Value {
        let mut place = json!({"run_id": run_id, "state": "waiting", "said": "", "holds": [], "spawn": {"task": "t"}});
        place.as_object_mut().unwrap().extend(extra.as_object().unwrap().clone());
        place
    }

    #[test]
    fn a_word_asked_beside_the_work_shares_no_place() {
        let line = |extra: Value| Place::line(Some(json!([place("a", extra)]).to_string().as_bytes())).unwrap();
        assert_eq!(line(json!({"parent_run_id": "lead"}))[0].shared_with(), Some("lead"));
        assert_eq!(line(json!({"parent_run_id": "lead", "yields": true}))[0].shared_with(), None);
    }

    #[test]
    fn a_run_that_gives_way_is_behind_while_another_that_does_not_waits_for_a_place() {
        let behind = |others: Vec<Value>| {
            let mut listed = vec![place("a", json!({"gives_way": true}))];
            listed.extend(others);
            let line = Place::line(Some(&serde_json::to_vec(&listed).unwrap())).unwrap();
            line[0].subject(&line, false).behind
        };
        assert!(behind(vec![place("b", json!({}))]));
        assert!(!behind(vec![]) && !behind(vec![place("b", json!({"gives_way": true}))]) && !behind(vec![place("b", json!({"said": "en pause"}))]));
    }

    /// The cases of `test_a_lean_waiter_wakes_only_for_the_head_a_published_run_or_a_stale_line`, one for one.
    #[test]
    fn the_verdict_is_the_lean_waiter_s() {
        use Verdict::{Gone, Sleep, Wake};
        let a = || place("a", json!({}));
        let b = || place("b", json!({}));
        let held = || place("h", json!({"said": "en pause", "holds": [{"cause": {"reason": "usage_limit", "until": 5000.0}}]}));
        let no_until = || place("h", json!({"said": "en pause", "holds": [{"cause": {"reason": "login_lost"}}]}));
        let usage = |until: f64| json!({"cause": {"reason": "usage_limit", "until": until}});
        let two_held = || place("h", json!({"said": "en pause", "holds": [usage(5000.0), usage(900.0)]}));
        let share_held = || place("h", json!({"said": "en pause", "holds": [{"cause": {"reason": "usage_limit", "until": 5000.0}, "switch": "share"}]}));
        let ready = |at: f64, ids: &[&str]| Ready::read(Some(&Ready::write(at, ids)));
        let none = Ready::default;
        let cases: Vec<(&str, Vec<Value>, Ready, Verdict, f64)> = vec![
            ("a", vec![a(), b()], none(), Wake, 999.0),
            ("b", vec![a(), b()], none(), Sleep, 999.0),
            ("b", vec![a(), b()], ready(999.0, &["b"]), Wake, 999.0),
            ("b", vec![a(), b()], ready(980.0, &["b"]), Sleep, 999.0),
            ("b", vec![a(), b()], ready(940.0, &[]), Wake, 900.0),
            ("b", vec![a(), b()], ready(100.0, &[]), Sleep, 990.0),
            ("b", vec![place("a", json!({"state": "starting"})), b()], none(), Wake, 999.0),
            ("b", vec![held(), b()], none(), Wake, 999.0),
            ("h", vec![held(), b()], none(), Sleep, 999.0),
            ("h", vec![two_held(), b()], none(), Wake, 960.0),
            ("h", vec![two_held(), b()], none(), Sleep, 999.0),
            ("h", vec![share_held(), b()], none(), Sleep, 960.0),
            ("h", vec![share_held(), b()], none(), Wake, 600.0),
            ("h", vec![no_until(), b()], none(), Sleep, 999.0),
            ("h", vec![no_until(), b()], none(), Wake, 960.0),
            ("zzz", vec![a()], none(), Gone, 999.0),
            ("a", vec![place("a", json!({"state": "failed"}))], none(), Gone, 999.0),
            ("a", vec![place("a", json!({"spawn": null}))], none(), Gone, 999.0),
            ("d", vec![a(), place("d", json!({"role": "deployer", "said": "en pause : mémoire"}))], none(), Wake, 999.0),
        ];
        for (index, (run_id, places, ready, expected, since)) in cases.into_iter().enumerate() {
            let raw = serde_json::to_vec(&places).unwrap();
            let line = Place::line(Some(&raw)).unwrap();
            assert_eq!(verdict(Some(&line), &ready, run_id, true, 1000.0, since), expected, "case {index}");
        }
        assert_eq!(verdict(Place::line(Some(b"{not json")).as_deref(), &none(), "a", true, 1000.0, 999.0), Wake);
    }

    #[test]
    fn a_holder_ended_ahead_is_python_s_to_judge() {
        let mut ended = std::process::Command::new("sleep").arg("60").spawn().unwrap();
        let pid = i64::from(ended.id());
        let started = process::Stat::of(pid).unwrap().started;
        ended.kill().unwrap();
        ended.wait().unwrap();
        let me = i64::from(std::process::id());
        let alive = process::Stat::of(me).unwrap().started;
        let line = |places: Vec<Value>| Place::line(Some(&serde_json::to_vec(&places).unwrap())).unwrap();
        let gone = |state: &str| place("a", json!({"state": state, "holder": pid, "holder_started": started}));
        for state in ["waiting", "starting"] {
            assert!(orphan_ahead(&line(vec![gone(state), place("b", json!({}))]), "b"), "{state}");
        }
        assert!(!orphan_ahead(&line(vec![place("b", json!({})), gone("waiting")]), "b"), "behind it");
        assert!(!orphan_ahead(&line(vec![gone("failed"), place("b", json!({}))]), "b"), "failed");
        assert!(!orphan_ahead(&line(vec![place("a", json!({"holder": 0, "holder_started": null})), place("b", json!({}))]), "b"), "kept for revive");
        assert!(!orphan_ahead(&line(vec![place("a", json!({"holder": me, "holder_started": alive})), place("b", json!({}))]), "b"), "alive");
    }

    #[test]
    fn only_a_hold_of_memory_alone_is_asked_here() {
        let held = |holds: Value| {
            let raw = serde_json::to_vec(&[place("h", json!({"said": "en pause", "holds": holds}))]).unwrap();
            Place::line(Some(&raw)).unwrap()[0].held_for_memory()
        };
        assert!(held(json!([{"cause": {"reason": "memory"}}])));
        assert!(!held(json!([{"cause": {"reason": "memory"}}, {"cause": {"reason": "login_lost"}}])));
        assert!(!held(json!([])));
    }

    #[test]
    fn a_publication_is_written_when_it_changes_or_grows_old() {
        let ready = Ready::read(Some(&Ready::write(100.0, &["a", "b"])));
        assert!(!ready.outdated(101.0, &["b", "a"]));
        assert!(ready.outdated(101.0, &["a"]) && ready.outdated(101.0, &["a", "c"]) && ready.outdated(106.0, &["a", "b"]));
        assert_eq!(Ready::read(Some(b"junk")), Ready::default());
    }
}
