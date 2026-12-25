//! Who is in the organisation, what each may do there and who is asked in (`GET …/people`, `…/people/invitations`). A change
//! of someone's rights holds only what moves, and is sent whole once its effect is known.

use std::collections::BTreeMap;

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

use crate::access::Mail;
use crate::org::Permission;

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Members {
    pub may_invite: bool,
    pub may_manage: bool,
    pub catalog: Vec<Permission>,
    /// The ready-made sets of rights, by name.
    pub presets: BTreeMap<String, Vec<String>>,
    pub people: Vec<Member>,
}

/// The ready-made sets, the largest first.
pub const PRESETS: [&str; 3] = ["admin", "member", "viewer"];

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Member {
    pub account_id: String,
    name: String,
    pub email: String,
    pub sign_in: String,
    pub you: bool,
    pub last_seen_at: Option<DateTime<Utc>>,
    /// What a change of theirs is made on.
    pub revision: String,
    pub rights: Vec<Held>,
    pub pcs: Vec<Lent>,
    pub projects: Vec<InProject>,
    pub agents: Vec<WithAgent>,
    pub may_edit: bool,
    pub may_remove: bool,
    pub owner: bool,
    /// Why no right of theirs can change.
    pub rights_fixed: Option<String>,
    /// This organisation was their only way in.
    pub removal_ends_access: bool,
}

impl Member {
    pub fn called(&self) -> &str {
        if self.name.trim().is_empty() { &self.email } else { self.name.trim() }
    }

    /// Whether anything of theirs is the reader's to change.
    pub fn editable(&self) -> bool {
        self.may_edit && (self.rights.iter().any(|one| one.may_change) || self.pcs.iter().any(|one| one.may_change) || self.projects.iter().any(|one| one.may_change) || self.agents.iter().any(|one| one.may_change))
    }
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Held {
    pub key: String,
    pub held: bool,
    /// `self`, `inherited`, `denied`, `none`.
    pub source: String,
    pub via: Option<String>,
    pub may_change: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Lent {
    pub machine_id: String,
    pub name: String,
    pub owner_name: String,
    pub granted: bool,
    pub owner: bool,
    pub may_change: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct InProject {
    pub project_id: String,
    pub name: String,
    pub verb: Option<String>,
    pub may_change: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct WithAgent {
    pub agent_id: String,
    pub name: String,
    /// By any way; `granted`: given to them.
    pub verb: Option<String>,
    pub granted: Option<String>,
    pub may_change: bool,
}

/// What someone may do, in a word.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Standing {
    Owner,
    Preset(&'static str),
    Custom(usize),
    Nothing,
    /// Not the reader's to see.
    Unsaid,
}

impl Members {
    pub fn person(&self, id: &str) -> Option<&Member> {
        self.people.iter().find(|person| person.account_id == id)
    }

    /// The ready-made set these rights are exactly.
    pub fn preset_of(&self, held: &[&str]) -> Option<&'static str> {
        PRESETS.into_iter().find(|name| self.presets.get(*name).is_some_and(|keys| keys.len() == held.len() && keys.iter().all(|key| held.contains(&key.as_str()))))
    }

    pub fn stands(&self, person: &Member) -> Standing {
        if person.owner {
            return Standing::Owner;
        }
        if person.rights.is_empty() {
            return Standing::Unsaid;
        }
        let held: Vec<_> = person.rights.iter().filter(|right| right.held).map(|right| right.key.as_str()).collect();
        self.preset_of(&held).map_or(if held.is_empty() { Standing::Nothing } else { Standing::Custom(held.len()) }, Standing::Preset)
    }
}

/// What he changes of one person, until he applies it.
#[derive(Debug, Clone, Default, PartialEq, Serialize)]
pub struct Change {
    rights: BTreeMap<String, bool>,
    pcs: BTreeMap<String, bool>,
    projects: BTreeMap<String, Option<String>>,
    agents: BTreeMap<String, Option<String>>,
}

/// `value` kept, unless it is what is there `now`.
fn moved<V: PartialEq>(change: &mut BTreeMap<String, V>, key: &str, value: V, now: Option<V>) {
    match now {
        Some(now) if now == value => drop(change.remove(key)),
        Some(_) => drop(change.insert(key.to_owned(), value)),
        // Not the reader's to change.
        None => {}
    }
}

impl Change {
    pub fn len(&self) -> usize {
        self.rights.len() + self.pcs.len() + self.projects.len() + self.agents.len()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub fn right(&mut self, person: &Member, key: &str, on: bool) {
        moved(&mut self.rights, key, on, person.rights.iter().find(|one| one.key == key && one.may_change).map(|one| one.held));
    }

    pub fn pc(&mut self, person: &Member, id: &str, on: bool) {
        moved(&mut self.pcs, id, on, person.pcs.iter().find(|one| one.machine_id == id && one.may_change).map(|one| one.granted));
    }

    pub fn project(&mut self, person: &Member, id: &str, verb: Option<&str>) {
        moved(&mut self.projects, id, verb.map(str::to_owned), person.projects.iter().find(|one| one.project_id == id && one.may_change).map(|one| one.verb.clone()));
    }

    pub fn agent(&mut self, person: &Member, id: &str, verb: Option<&str>) {
        moved(&mut self.agents, id, verb.map(str::to_owned), person.agents.iter().find(|one| one.agent_id == id && one.may_change).map(|one| one.granted.clone()));
    }

    /// A ready-made set of rights: exactly those, among the ones the reader may change.
    pub fn preset(&mut self, person: &Member, keys: &[String]) {
        for right in &person.rights {
            self.right(person, &right.key, keys.contains(&right.key));
        }
    }

    pub fn holds(&self, person: &Member, key: &str) -> bool {
        self.rights.get(key).copied().unwrap_or_else(|| person.rights.iter().any(|one| one.key == key && one.held))
    }

    pub fn lends(&self, pc: &Lent) -> bool {
        self.pcs.get(&pc.machine_id).copied().unwrap_or(pc.granted)
    }

    pub fn in_project<'a>(&'a self, project: &'a InProject) -> Option<&'a str> {
        self.projects.get(&project.project_id).unwrap_or(&project.verb).as_deref()
    }

    pub fn with_agent<'a>(&'a self, agent: &'a WithAgent) -> Option<&'a str> {
        self.agents.get(&agent.agent_id).unwrap_or(&agent.granted).as_deref()
    }

    /// Whether `key` (a right, a PC, a project, an agent) moves.
    pub fn moves(&self, key: &str) -> bool {
        self.rights.contains_key(key) || self.pcs.contains_key(key) || self.projects.contains_key(key) || self.agents.contains_key(key)
    }
}

/// What a change would do, worked out by the server.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Effect {
    pub gains: Vec<String>,
    pub loses: Vec<String>,
    pub counts: Counts,
    pub refused: Vec<Refused>,
    pub warnings: Vec<String>,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Counts {
    pub agents: Count,
    pub pcs: Count,
    pub projects: Count,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Deserialize)]
pub struct Count {
    pub before: u32,
    pub after: u32,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Refused {
    pub reason: String,
}

/// The people whose rights were given one by one, and the groups that already give them (`GET …/people/direct-grants`).
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Direct {
    /// Those who can move.
    pub movable: usize,
    pub revision: String,
    pub moves: Vec<Move>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Move {
    pub name: String,
    pub moved: Vec<String>,
    pub kept: Vec<String>,
    pub groups: Vec<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Invitations {
    pub invitations: Vec<Invited>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum State {
    Sent,
    Opened,
    Accepted,
    Expired,
    Cancelled,
}

/// Someone asked in, followed to the end.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Invited {
    pub invitation_id: String,
    pub email: String,
    #[serde(default)]
    pub invited_by: String,
    pub state: State,
    sent_at: DateTime<Utc>,
    #[serde(default)]
    pub sends: u32,
    #[serde(default)]
    opened_at: Option<DateTime<Utc>>,
    #[serde(default)]
    accepted_at: Option<DateTime<Utc>>,
    expires_at: DateTime<Utc>,
    #[serde(default)]
    pub mail: Mail,
    /// Its mail is held by the limit on sending.
    #[serde(default)]
    pub mail_held: bool,
    #[serde(default)]
    pub link: String,
    #[serde(default)]
    pub may_resend: bool,
    #[serde(default)]
    pub resend_after: Option<DateTime<Utc>>,
    #[serde(default)]
    pub may_cancel: bool,
}

impl Invited {
    /// When it came to its state.
    pub fn since(&self) -> DateTime<Utc> {
        match self.state {
            State::Sent | State::Cancelled => self.sent_at,
            State::Opened => self.opened_at.unwrap_or(self.sent_at),
            State::Accepted => self.accepted_at.unwrap_or(self.sent_at),
            State::Expired => self.expires_at,
        }
    }

    pub fn waits(&self) -> bool {
        matches!(self.state, State::Sent | State::Opened)
    }

    pub fn past(&self) -> bool {
        matches!(self.state, State::Accepted | State::Cancelled)
    }

    /// No mail reached them: its link is the reader's to send. An expired one lets nobody in.
    pub fn owes_link(&self) -> bool {
        self.waits() && self.mail != Mail::Sent && (self.mail_held || self.mail.owed())
    }

    /// Sent as often as it may be.
    pub fn spent(&self) -> bool {
        !self.past() && !self.may_resend && self.resend_after.is_none()
    }
}
