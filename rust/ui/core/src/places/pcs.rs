//! His computers: how each one stands, the name every list gives it, what agents may do on it (`AgentsOf`, `Row`), its agent
//! programs, and what it takes from his other computers.

use std::collections::{BTreeMap, HashMap};

use chrono::{DateTime, TimeDelta, Utc};
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};

use crate::client::{Body, Error, Refusal};
use crate::lists::Machine;
use crate::platform::{Clock, Platform};
use crate::reads::Reads;

/// How long a computer that just joined is still on its way.
const CONNECTING: TimeDelta = TimeDelta::seconds(90);

/// Why a computer does not connect, as it said it.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Trouble {
    pub code: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize)]
pub struct Build {
    #[serde(default)]
    pub version: Option<String>,
    #[serde(default)]
    pub commit: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Runtime {
    pub provider: String,
}

/// One of his computers, with what its own page says of it.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Pc {
    #[serde(flatten)]
    pub machine: Machine,
    #[serde(default)]
    pub problem: Option<Trouble>,
    #[serde(default)]
    pub last_seen_at: Option<DateTime<Utc>>,
    #[serde(default)]
    pub build: Option<Build>,
    #[serde(default)]
    pub runtimes: Vec<Runtime>,
}

/// The one word for how a computer stands, on every screen.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Stands {
    Online,
    RunsNothing,
    Silent,
    /// It said why.
    Stuck,
    Connecting,
    NeverYet,
    Offline,
}

impl Pc {
    pub fn stands(&self, joined: Option<DateTime<Utc>>, now: DateTime<Utc>) -> Stands {
        match self {
            Self { machine, .. } if machine.connected() && (machine.runs_nothing || machine.outdated) => Stands::RunsNothing,
            Self { machine, .. } if machine.connected() && machine.not_answering => Stands::Silent,
            Self { machine, .. } if machine.connected() => Stands::Online,
            Self { problem: Some(_), .. } => Stands::Stuck,
            Self { last_seen_at: Some(_), .. } => Stands::Offline,
            _ if joined.is_none_or(|at| now - at < CONNECTING) => Stands::Connecting,
            _ => Stands::NeverYet,
        }
    }
}

/// Whether this place of his files is the computer `id` itself: every computer he owns has one, and no other computer of his
/// organisation (`workspace.<id without its dashes>.machine`).
pub fn is_place_of(place: &str, id: &str) -> bool {
    place.strip_suffix(".machine").and_then(|place| place.rsplit('.').next()).is_some_and(|own| own == id.replace('-', ""))
}

/// The ones he owns of the computers his organisation has, those he removed left out.
pub fn his(all: Vec<Pc>, places: &[String]) -> Vec<Pc> {
    all.into_iter().filter(|pc| pc.machine.state != "revoked" && places.iter().any(|place| is_place_of(place, &pc.machine.id))).collect()
}

/// A computer as he named it (`GET …/machines/identities`).
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Identity {
    pub machine_id: String,
    pub name: String,
    #[serde(default)]
    pub system: Option<String>,
    pub linked_at: DateTime<Utc>,
}

/// The systems he may say a computer runs, and their own names.
pub const SYSTEMS: [(&str, &str); 4] = [("ubuntu", "Ubuntu"), ("windows", "Windows"), ("macos", "macOS"), ("linux", "Linux")];

pub fn system_name(system: &str) -> &str {
    SYSTEMS.iter().find(|(id, _)| *id == system).map_or(system, |(_, name)| name)
}

/// A name without the mark its own computer put after it.
fn bare(name: &str) -> &str {
    [" (this PC)", " (ce PC)"].iter().find_map(|mark| name.strip_suffix(mark)).unwrap_or(name)
}

/// Each computer's name by its id: two of one name are told apart by a number, the one that joined first having the first.
pub fn names<'a>(pcs: impl IntoIterator<Item = (&'a str, &'a str)>, identities: &[Identity]) -> HashMap<String, String> {
    let mut all: BTreeMap<&str, (&str, Option<DateTime<Utc>>)> = identities.iter().map(|one| (one.machine_id.as_str(), (bare(&one.name), Some(one.linked_at)))).collect();
    for (id, name) in pcs {
        let joined = all.get(id).and_then(|(_, joined)| *joined);
        all.insert(id, (bare(name), joined));
    }
    let mut twins: HashMap<&str, Vec<(Option<DateTime<Utc>>, &str)>> = HashMap::new();
    for (id, (name, joined)) in &all {
        twins.entry(name).or_default().push((*joined, id));
    }
    twins.values_mut().for_each(|same| same.sort());
    let shown = |id: &str, name: &str| match twins.get(name) {
        Some(same) if same.len() > 1 => format!("{name} ({})", same.iter().position(|(_, other)| *other == id).unwrap_or_default() + 1),
        _ => name.to_owned(),
    };
    all.iter().map(|(id, (name, _))| ((*id).to_owned(), shown(id, name))).collect()
}

// ---- what agents may do there -----------------------------------------------------------------------------------

pub const READ_ONLY: &str = "read_only";
pub const MAY_CHANGE: &str = "workspace_write";
pub const EVERYTHING: &str = "full_access";

/// What agents may do on a computer: written back whole, what this app does not know included.
#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
pub struct AgentsOf {
    pub run_agents: bool,
    #[serde(default)]
    pub agent_roots: Vec<String>,
    pub agent_permission: String,
    #[serde(default)]
    pub continue_conversations: bool,
    #[serde(default)]
    pub answer_approvals: bool,
    #[serde(flatten)]
    pub more: Map<String, Value>,
}

impl Default for AgentsOf {
    fn default() -> Self {
        Self { run_agents: false, agent_roots: Vec::new(), agent_permission: MAY_CHANGE.into(), continue_conversations: false, answer_approvals: false, more: Map::from_iter([("clone_origins".to_owned(), json!([]))]) }
    }
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Reported {
    pub revision: i64,
    /// It takes changes from the web.
    pub remote: bool,
    pub settings: AgentsOf,
    /// The folders it cannot use, each « path: why ».
    #[serde(default)]
    pub refused: Vec<String>,
    /// Why it refused the last change.
    #[serde(default)]
    pub detail: String,
}

/// A computer's agent settings (`GET …/machines/{m}/agent-settings`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct AgentSettings {
    pub state: Option<Reported>,
    pub pending: Option<AgentsOf>,
    pub supported: bool,
    pub online: bool,
}

/// Where the last change stands.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Change {
    Applied,
    /// On its way; a computer that is off takes it when it is back.
    Waiting,
    Refused,
    /// Nothing reported yet: `Fresh` connected, `Unknown` not.
    Fresh,
    Unknown,
    /// Changes from the web are off on it.
    Local,
    Outdated,
}

impl AgentSettings {
    pub fn change(&self) -> Change {
        let Some(state) = &self.state else {
            return if self.pending.is_some() { Change::Waiting } else if !self.online { Change::Unknown } else if self.supported { Change::Fresh } else { Change::Outdated };
        };
        match () {
            () if !state.remote => Change::Local,
            // An old refusal stays written while a newer change waits for a computer that is off.
            () if !state.detail.is_empty() && (self.online || self.pending.is_none()) => Change::Refused,
            () if self.pending.is_some() => Change::Waiting,
            () => Change::Applied,
        }
    }

    pub fn may_change(&self) -> bool {
        !matches!(self.change(), Change::Local | Change::Outdated)
    }

    /// What is shown, and what a change is made on: the one on its way, else what it holds.
    pub fn shown(&self) -> AgentsOf {
        let held = self.state.as_ref().map(|state| state.settings.clone());
        match self.change() {
            Change::Refused | Change::Local => held,
            _ => self.pending.clone().or(held),
        }
        .unwrap_or_default()
    }
}

/// `base` once `edit` is made: None where the computer lets agents do everything and the change is not one that narrows it.
pub fn edited(base: &AgentsOf, edit: impl Fn(&mut AgentsOf)) -> Option<AgentsOf> {
    let mut next = base.clone();
    edit(&mut next);
    if next.agent_permission != EVERYTHING {
        return Some(next);
    }
    (base.run_agents && !next.run_agents).then(|| AgentsOf { agent_permission: READ_ONLY.into(), ..next })
}

/// The code of a change this app may not make: the computer lets agents do everything.
pub const HOLDS_EVERYTHING: &str = "holds_everything";
/// The computer said no to the change; its own words come with it.
pub const PC_REFUSED: &str = "pc_refused";

fn no(code: &str, said: Option<String>) -> Error {
    Error::Refused(Refusal { status: 409, code: code.into(), said })
}

impl<P: Platform, C: Clock> Reads<P, C> {
    /// One change of a computer's agent settings, made on what it holds now; once more when it changed meanwhile.
    pub async fn set_agents(&self, machine: &str, edit: impl Fn(&mut AgentsOf)) -> Result<AgentSettings, Error> {
        let at = ["machines", machine, "agent-settings"];
        for last in [false, true] {
            let held: AgentSettings = self.get(&at, "").await?;
            if !held.may_change() {
                return Err(no("machine_outdated", None));
            }
            let base = held.shown();
            let next = edited(&base, &edit).ok_or_else(|| no(HOLDS_EVERYTHING, None))?;
            if next == base {
                return Ok(held);
            }
            let body = json!({ "settings": next, "based_on": held.state.as_ref().map_or(0, |state| state.revision) });
            match self.write::<AgentSettings>(&at, Body::Put(body)).await {
                Err(Error::Refused(refusal)) if refusal.status == 409 && !last => {}
                Ok(after) if after.change() == Change::Refused => return Err(no(PC_REFUSED, after.state.map(|state| state.detail))),
                answer => return answer,
            }
        }
        unreachable!("the last turn answers")
    }

    /// What agents may do in a folder of a computer (None: it leaves the list): its level first, which the computer may refuse,
    /// then whether agents start there.
    pub async fn set_folder(&self, machine: &str, path: &str, level: Option<Level>) -> Result<(), Error> {
        let said = json!({ "path": path, "level": level.map_or("hidden", Level::code) });
        self.write::<crate::client::Done>(&["machines", machine, "places"], Body::Put(said)).await?;
        let after = self
            .set_agents(machine, |agents| {
                let starts = level == Some(Level::Edit);
                if starts != agents.agent_roots.iter().any(|root| root == path) {
                    agents.agent_roots.retain(|root| root != path);
                    agents.agent_roots.extend(starts.then(|| path.to_owned()));
                    if agents.agent_permission == EVERYTHING {
                        agents.agent_permission = MAY_CHANGE.into();
                    }
                }
                // « Edit » means what it says.
                if starts && agents.agent_permission == READ_ONLY {
                    agents.agent_permission = MAY_CHANGE.into();
                }
            })
            .await?;
        let own = format!("{path}: ");
        match after.state.iter().flat_map(|state| &state.refused).find_map(|line| line.strip_prefix(&own)) {
            Some(why) => Err(no(PC_REFUSED, Some(why.to_owned()))),
            None => Ok(()),
        }
    }
}

/// What agents may do in a folder, from the least to the most.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Level {
    See,
    Read,
    WriteOnReview,
    Sandbox,
    #[serde(rename = "write")]
    Edit,
    #[serde(other)]
    Hidden,
}

impl Level {
    pub const ALL: [Self; 5] = [Self::See, Self::Read, Self::WriteOnReview, Self::Sandbox, Self::Edit];
    /// The two a folder is given in one press.
    pub const PLAIN: [Self; 2] = [Self::Read, Self::Edit];

    fn code(self) -> &'static str {
        match self {
            Self::See => "see",
            Self::Read => "read",
            Self::WriteOnReview => "write_on_review",
            Self::Sandbox => "sandbox",
            Self::Edit => "write",
            Self::Hidden => "hidden",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Opened {
    pub path: String,
    pub level: Level,
    /// Why the computer keeps it out of force.
    #[serde(default)]
    pub refused: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize)]
pub struct Fence {
    #[serde(default)]
    pub available: bool,
    #[serde(default)]
    pub on: bool,
}

/// The folders of a computer (`GET …/machines/{m}/places`).
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize)]
pub struct Opens {
    #[serde(default)]
    pub places: Vec<Opened>,
    /// Asked, and held by a computer whose Galaius is too old to take them at once.
    #[serde(default)]
    pub pending: Vec<Opened>,
    #[serde(default)]
    pub fence: Fence,
}

/// One folder of the list: what agents may do in it, and whether they start there.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Row {
    pub path: String,
    pub name: String,
    pub level: Level,
    pub starts: bool,
    pub refused: String,
    pub waits: bool,
}

impl Row {
    /// Whether `level` is the one in force (`read_only`: agents change nothing anywhere).
    pub fn holds(&self, level: Level, read_only: bool) -> bool {
        if read_only && self.starts { level == Level::Read } else { self.level == level && (level != Level::Edit || self.starts) }
    }
}

pub fn parts(path: &str) -> Vec<&str> {
    path.split(['/', '\\']).filter(|name| !name.is_empty()).collect()
}

/// The folders agents may do something in, by name: a name two of them share says the folders above it, the nearest first.
pub fn rows(roots: &[String], opens: Option<&Opens>) -> Vec<Row> {
    let mut found: BTreeMap<String, Row> = BTreeMap::new();
    let mut put = |path: &str, level: Level, starts: bool, refused: String, waits: bool| drop(found.insert(path.to_owned(), Row { path: path.to_owned(), name: String::new(), level, starts, refused, waits }));
    let (places, pending) = opens.map_or((&[][..], &[][..]), |opens| (&opens.places[..], &opens.pending[..]));
    places.iter().filter(|one| one.level != Level::Hidden).for_each(|one| put(&one.path, one.level, false, one.refused.clone(), false));
    pending.iter().filter(|one| one.level != Level::Hidden).for_each(|one| put(&one.path, one.level, false, String::new(), true));
    for root in roots {
        let refused = places.iter().find(|one| one.path == *root).map(|one| one.refused.clone()).unwrap_or_default();
        put(root, Level::Edit, true, refused, pending.iter().any(|one| one.path == *root));
    }
    let tail = |path: &str, depth: usize| parts(path).into_iter().rev().take(depth).map(str::to_owned).collect::<Vec<_>>();
    let paths: Vec<String> = found.keys().cloned().collect();
    let named = |path: &str| {
        let deepest = parts(path).len().max(1);
        let depth = (1..deepest).find(|depth| !paths.iter().any(|other| other != path && tail(other, *depth) == tail(path, *depth))).unwrap_or(deepest);
        tail(path, depth).join(" · ")
    };
    let mut rows: Vec<Row> = found.into_values().map(|row| Row { name: named(&row.path), ..row }).collect();
    rows.sort_by_cached_key(|row| (crate::words::plain(&row.name), row.path.clone()));
    rows
}

/// A folder of a computer looked into (`GET …/places/browse`).
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Inside {
    #[serde(default)]
    entries: Vec<Entry>,
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
struct Entry {
    name: String,
    kind: String,
}

impl Inside {
    pub fn folders(self) -> Vec<String> {
        self.entries.into_iter().filter(|entry| entry.kind == "folder").map(|entry| entry.name).collect()
    }
}

// ---- its programs, and his other computers ------------------------------------------------------------------------

/// An agent program on a computer, and what its server says of it (`GET …/machines/{m}/agent-programs`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Program {
    pub provider: String,
    pub name: String,
    pub step: String,
    #[serde(default)]
    pub failure: Option<String>,
    #[serde(default)]
    pub said: String,
    #[serde(default)]
    pub sign_in: Option<SignIn>,
    /// How its account stands where it is connected once for every computer; None: it is not.
    #[serde(default)]
    pub held: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct SignIn {
    /// The page he opens, and the code it asks.
    #[serde(default)]
    pub page: Option<String>,
    #[serde(default)]
    pub code: Option<String>,
}

impl Program {
    /// It goes on by itself.
    pub fn moves(&self) -> bool {
        matches!(self.step.as_str(), "installing" | "signing_in")
    }

    /// He has not said yet that this computer is his.
    pub fn untrusted(&self) -> bool {
        self.failure.as_deref() == Some("untrusted")
    }
}

/// The programs that run agents by themselves, and their own names.
pub const RUNS_AGENTS: [(&str, &str); 2] = [("claude", "Claude Code"), ("codex", "Codex")];

/// The programs agents run with, and the ones switched off on every computer (`GET …/agent-programs`).
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Programs {
    #[serde(default)]
    pub programs: Vec<String>,
    #[serde(default)]
    pub programs_off: Vec<String>,
}

/// How many conversations started from the web work there at once (`GET …/machines/{m}/web-limit`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct AtOnce {
    pub limit: i64,
    #[serde(default)]
    pub most: Option<i64>,
    #[serde(default)]
    pub working: Option<i64>,
    #[serde(default)]
    pub honoured: Option<bool>,
}

/// One thing done to a computer's agents (`GET …/agent-settings/history`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Past {
    pub action: String,
    pub at: DateTime<Utc>,
    #[serde(default)]
    pub account_id: Option<String>,
    #[serde(default)]
    pub changes: BTreeMap<String, (Value, Value)>,
}

/// What a computer takes from his others (`GET …/pcs`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Peer {
    pub id: String,
    pub state: String,
    #[serde(default)]
    pub problem: Option<String>,
    #[serde(default)]
    pub dispatchable: bool,
    #[serde(default)]
    pub why_not: Option<String>,
    #[serde(default)]
    pub runs_agents: Option<bool>,
    #[serde(default)]
    pub peer_runs: Option<bool>,
    #[serde(default)]
    pub can_fence: Option<bool>,
    #[serde(default)]
    pub places_free: Option<u32>,
    #[serde(default)]
    pub places_total: Option<u32>,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Fleet {
    pub pcs: Vec<Peer>,
}

/// Why a computer takes nothing from the others.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Closed {
    Taken,
    Old,
    Untrusted,
    Lent,
    AgentsOff,
    /// Its isolation is broken: only a launch naming it goes there.
    Skipped,
}

/// The server's sentences, by how each begins.
const CLOSED: [(&str, Closed); 8] = [
    ("a second process", Closed::Taken),
    ("connected without a valid peer seal", Closed::Old),
    ("its galaius is older", Closed::Old),
    ("never used from your web page", Closed::Untrusted),
    ("lent or cloud", Closed::Lent),
    ("its agents are off", Closed::AgentsOff),
    ("its isolation is broken", Closed::Skipped),
    ("agents are off", Closed::AgentsOff),
];

impl Peer {
    pub fn closed(&self) -> Option<Closed> {
        if self.problem.as_deref() == Some("channel_taken") {
            return Some(Closed::Taken);
        }
        if self.runs_agents == Some(false) {
            return Some(Closed::AgentsOff);
        }
        let why = self.why_not.as_deref()?;
        CLOSED.iter().find(|(begins, _)| why.starts_with(begins)).map(|(_, closed)| *closed)
    }

    /// Whether his switch changes anything there.
    pub fn switches(&self) -> bool {
        self.can_fence.is_some() && !matches!(self.closed(), Some(Closed::Taken | Closed::Old | Closed::Untrusted | Closed::Lent | Closed::AgentsOff))
    }

    /// What his switch writes: a computer that cannot isolate a run needs his word for that too.
    pub fn takes(&self, on: bool) -> Value {
        if self.can_fence == Some(false) { json!({ "peer_runs": on, "peer_unfenced": on }) } else { json!({ "peer_runs": on }) }
    }
}

/// A project whose folder Galaius made on a computer (`GET …/machines/{m}/projects/made`).
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Made {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub colour: Option<String>,
}

/// Changes agents made in a folder they may only change once he has read them (`GET …/places/reviews`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Review {
    pub id: String,
    pub place: String,
    pub origin: String,
    pub created_at: DateTime<Utc>,
    pub state: String,
    #[serde(default)]
    pub reason: String,
    #[serde(default)]
    pub files: Vec<serde::de::IgnoredAny>,
}

/// One of them, read (`GET …/places/reviews/{id}`).
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize)]
pub struct Changes {
    #[serde(default)]
    pub lines: Vec<String>,
}

/// What a computer says it did (`GET …/machines/{m}/agents/logs`).
pub type Log = Changes;

/// How Galaius is put on a new computer (`GET /v1/install`): by system, a line to run or a file to open.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Offer {
    #[serde(default)]
    pub offered: bool,
    #[serde(default)]
    pub needs_tunnel: bool,
    #[serde(default)]
    pub commands: HashMap<String, String>,
    #[serde(default)]
    pub downloads: HashMap<String, Download>,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Download {
    pub url: String,
    pub size: u64,
    #[serde(default)]
    pub signed: bool,
}

/// What stopping every agent did (`POST …/machines/agent-settings/stop-all`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Stopped {
    pub machines: Vec<StoppedOn>,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct StoppedOn {
    pub applied: bool,
    #[serde(default)]
    pub detail: String,
}

impl StoppedOn {
    /// It is off: it stops them when it is back.
    pub fn waits(&self) -> bool {
        !self.applied && self.detail == "waiting for it"
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn at(second: i64) -> DateTime<Utc> {
        DateTime::from_timestamp(second, 0).unwrap()
    }

    #[test]
    fn his_computers_are_the_ones_he_has_a_place_of_and_has_not_removed() {
        let all = ["a-1", "b-2", "c-3"].map(|id| serde_json::from_value(json!({ "id": id, "name": id, "state": if id == "c-3" { "revoked" } else { "offline" } })).unwrap());
        let places = ["workspace.a1.machine", "workspace.b2.storage_folder", "workspace.c3.machine", "google.b2.gmail"].map(String::from);
        assert_eq!(his(all.into(), &places).iter().map(|pc| pc.machine.id.as_str()).collect::<Vec<_>>(), ["a-1"]);
    }

    #[test]
    fn two_computers_of_one_name_are_numbered_by_when_they_joined() {
        let identity = |id: &str, name: &str, joined| Identity { machine_id: id.into(), name: name.into(), system: None, linked_at: at(joined) };
        let shown = names([("b", "desk"), ("a", "desk (this PC)"), ("c", "shelf"), ("d", "lent")], &[identity("a", "desk", 20), identity("b", "desk", 10), identity("c", "shelf", 5)]);
        let mut shown: Vec<_> = shown.into_iter().collect();
        shown.sort();
        assert_eq!(shown, [("a", "desk (2)"), ("b", "desk (1)"), ("c", "shelf"), ("d", "lent")].map(|(id, name)| (id.to_owned(), name.to_owned())));
    }

    #[test]
    fn a_computer_stands_in_one_word() {
        let pc = |of: Value| serde_json::from_value::<Pc>(of).unwrap();
        let stands = |of: Value| pc(of).stands(Some(at(0)), at(100));
        assert_eq!(stands(json!({ "id": "a", "name": "a", "state": "online" })), Stands::Online);
        assert_eq!(stands(json!({ "id": "a", "name": "a", "state": "online", "outdated": true, "not_answering": true })), Stands::RunsNothing);
        assert_eq!(stands(json!({ "id": "a", "name": "a", "state": "online", "not_answering": true })), Stands::Silent);
        assert_eq!(stands(json!({ "id": "a", "name": "a", "state": "offline", "problem": { "code": "crashed", "at": null } })), Stands::Stuck);
        assert_eq!(stands(json!({ "id": "a", "name": "a", "state": "offline", "last_seen_at": "2026-01-01T00:00:00Z" })), Stands::Offline);
        assert_eq!(stands(json!({ "id": "a", "name": "a", "state": "offline" })), Stands::NeverYet);
        assert_eq!(pc(json!({ "id": "a", "name": "a", "state": "offline" })).stands(Some(at(50)), at(100)), Stands::Connecting);
    }

    fn settings(of: Value) -> AgentSettings {
        serde_json::from_value(of).unwrap()
    }

    #[test]
    fn a_change_is_made_on_what_the_computer_holds() {
        let holds = |permission: &str, on: bool| json!({ "run_agents": on, "agent_roots": ["dev"], "agent_permission": permission, "clone_origins": ["x"], "later": 1 });
        let state = |permission: &str, detail: &str, remote: bool| json!({ "revision": 3, "version": 1, "remote": remote, "settings": holds(permission, true), "refused": [], "detail": detail });
        let applied = settings(json!({ "state": state(MAY_CHANGE, "", true), "pending": null, "supported": true, "online": true }));
        assert_eq!((applied.change(), applied.may_change()), (Change::Applied, true));
        // What this app does not know goes back as it came.
        assert_eq!(serde_json::to_value(applied.shown()).unwrap()["later"], 1);
        let waiting = settings(json!({ "state": state(MAY_CHANGE, "no", true), "pending": holds(MAY_CHANGE, false), "supported": true, "online": false }));
        assert_eq!((waiting.change(), waiting.shown().run_agents), (Change::Waiting, false));
        let refused = settings(json!({ "state": state(MAY_CHANGE, "no", true), "pending": holds(MAY_CHANGE, false), "supported": true, "online": true }));
        assert_eq!((refused.change(), refused.shown().run_agents), (Change::Refused, true));
        assert_eq!(settings(json!({ "state": state(MAY_CHANGE, "", false), "pending": null, "supported": true, "online": true })).change(), Change::Local);
        assert_eq!(settings(json!({ "state": null, "pending": null, "supported": false, "online": true })).change(), Change::Outdated);
        // Everything allowed there: only what narrows it goes through.
        let all = settings(json!({ "state": state(EVERYTHING, "", true), "pending": null, "supported": true, "online": true })).shown();
        assert_eq!(edited(&all, |agents| agents.continue_conversations = true), None);
        assert_eq!(edited(&all, |agents| agents.run_agents = false).map(|agents| agents.agent_permission).as_deref(), Some(READ_ONLY));
        assert_eq!(edited(&all, |agents| agents.agent_permission = READ_ONLY.into()).map(|agents| agents.run_agents), Some(true));
    }

    #[test]
    fn a_folder_says_what_agents_may_do_in_it() {
        let opens: Opens = serde_json::from_value(json!({ "places": [{ "path": "a/site", "level": "read" }, { "path": "b/site", "level": "write" }, { "path": "gone", "level": "hidden" }], "pending": [{ "path": "late", "level": "see" }] })).unwrap();
        let rows = rows(&["dev".to_owned()], Some(&opens));
        assert_eq!(rows.iter().map(|row| row.name.as_str()).collect::<Vec<_>>(), ["dev", "late", "site · a", "site · b"]);
        assert!(rows[0].holds(Level::Edit, false) && rows[0].holds(Level::Read, true) && !rows[0].holds(Level::Edit, true));
        // A folder agents may change and do not start in is half given: neither is in force.
        assert!(rows[1].waits && rows[2].holds(Level::Read, false) && !rows[3].holds(Level::Edit, false));
    }

    #[test]
    fn a_computer_takes_from_the_others_only_where_a_switch_says_so() {
        let peer = |of: Value| {
            let mut whole = json!({ "id": "a", "name": "a", "state": "online" });
            whole.as_object_mut().unwrap().extend(of.as_object().unwrap().clone());
            serde_json::from_value::<Peer>(whole).unwrap()
        };
        let open = peer(json!({ "can_fence": true, "peer_runs": true }));
        assert_eq!((open.switches(), open.takes(true)), (true, json!({ "peer_runs": true })));
        let unfenced = peer(json!({ "can_fence": false, "why_not": "it cannot isolate a run: …" }));
        assert_eq!((unfenced.switches(), unfenced.closed(), unfenced.takes(false)), (true, None, json!({ "peer_runs": false, "peer_unfenced": false })));
        let lent = peer(json!({ "can_fence": true, "why_not": "lent or cloud PC" }));
        assert_eq!((lent.switches(), lent.closed()), (false, Some(Closed::Lent)));
        assert_eq!(peer(json!({ "runs_agents": false, "can_fence": true })).closed(), Some(Closed::AgentsOff));
    }
}
