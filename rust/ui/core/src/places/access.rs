//! Who has a thing, and who may be given it (`GET …/projects/{id}/access`): the server's answer, never worked out here.

use chrono::{DateTime, Utc};
use serde::Deserialize;

use crate::org::{Agent, Chart, Group, Person};
use crate::words::plain;

/// What someone may do with it: one of four plain words over the server's verbs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Right {
    See,
    Use,
    Edit,
    Manage,
}

impl Right {
    pub const ALL: [Self; 4] = [Self::See, Self::Use, Self::Edit, Self::Manage];

    /// The word that covers a verb.
    pub fn of(verb: &str) -> Self {
        match verb {
            "read" | "use" => Self::Use,
            "write" | "write_on_review" => Self::Edit,
            "manage" => Self::Manage,
            _ => Self::See,
        }
    }

    pub fn verb(self) -> &'static str {
        match self {
            Self::See => "see",
            Self::Use => "use",
            Self::Edit => "write",
            Self::Manage => "manage",
        }
    }
}

/// Edits wait for a yes.
pub fn reviewed(verb: &str) -> bool {
    verb == "write_on_review"
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Grantee {
    /// `account`, `group`, `department`, `agent`, `company`.
    pub kind: String,
    pub id: String,
    pub name: String,
}

/// Where an access comes from.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Source {
    Owner,
    Manager,
    Department,
    Team,
    Grant,
    Admin,
    Company,
    Group,
}

/// One way someone reaches it.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Row {
    #[serde(default)]
    pub grant_id: Option<String>,
    pub grantee: Grantee,
    pub verb: String,
    source: String,
    /// Who gave it, or the group it comes through.
    #[serde(default)]
    pub source_name: Option<String>,
    /// It gives nothing now.
    #[serde(default)]
    pub paused: bool,
    #[serde(default)]
    pub paused_reason: Option<String>,
}

impl Row {
    pub fn source(&self) -> Source {
        match self.source.as_str() {
            "owner" => Source::Owner,
            "manager" => Source::Manager,
            "department" => Source::Department,
            "team" => Source::Team,
            "grant" => Source::Grant,
            "admin" => Source::Admin,
            "company" => Source::Company,
            _ => Source::Group,
        }
    }

    pub fn right(&self) -> Right {
        Right::of(&self.verb)
    }
}

/// What the reader may change.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Deserialize)]
pub struct May {
    #[serde(default)]
    pub share: bool,
    #[serde(default)]
    pub change_audience: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Access {
    pub audience: String,
    #[serde(default)]
    pub rows: Vec<Row>,
    #[serde(default)]
    pub my_verbs: Vec<String>,
    #[serde(default)]
    pub may: May,
    /// He sees it because he administers the organisation.
    #[serde(default)]
    pub admin_view: bool,
}

/// What became of the mail that says an invitation.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Mail {
    Sent,
    #[serde(rename = "retrying")]
    Later,
    Failed,
    #[default]
    #[serde(other)]
    None,
}

impl Mail {
    /// The link is his to send: the mail did not reach them.
    pub fn owed(self) -> bool {
        matches!(self, Self::Failed | Self::None)
    }
}

/// Someone asked in, who has not come yet.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Invitation {
    pub invitation_id: String,
    pub email: String,
    pub verb: String,
    #[serde(default)]
    pub invited_by: String,
    pub expires_at: DateTime<Utc>,
    #[serde(default)]
    pub mail: Mail,
}

/// Someone who reaches a project, by any way.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Reached {
    pub account_id: String,
    #[serde(default)]
    pub name: String,
}

/// Who has a project.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct ProjectAccess {
    pub access: Access,
    #[serde(default)]
    pub people: Vec<Reached>,
    #[serde(default)]
    pub waiting: Vec<Invitation>,
    #[serde(default)]
    pub waiting_count: usize,
    /// The grants he may take back.
    #[serde(default)]
    pub revocable: Vec<String>,
    #[serde(default)]
    pub may_withdraw: bool,
    /// Where someone asked in signs in.
    #[serde(default)]
    pub sign_in_link: String,
}

/// Who sees it, as a choice.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Audience {
    Me,
    Some,
    Everyone,
}

/// One access that can be taken back.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Take {
    Grant(String),
    Invitation(String),
}

/// Someone it can be given to.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum To<'a> {
    Person(&'a Person),
    Group(&'a Group),
    Agent(&'a Agent),
    /// Nobody of the organisation yet.
    Email(&'a str),
}

/// `typed` when it is an address; the server looks at it again.
pub fn email(typed: &str) -> Option<&str> {
    let typed = typed.trim();
    let (name, domain) = typed.split_once('@')?;
    let whole = !name.is_empty() && !typed.contains(char::is_whitespace) && !domain.contains('@') && domain.rsplit_once('.').is_some_and(|(one, end)| !one.is_empty() && !end.is_empty());
    whole.then_some(typed)
}

impl ProjectAccess {
    pub fn may_change(&self) -> bool {
        self.access.my_verbs.iter().any(|verb| verb == "write")
    }

    /// Anyone beyond its owner and its manager.
    pub fn shared(&self) -> bool {
        !self.waiting.is_empty() || self.access.rows.iter().any(|row| matches!(row.source(), Source::Grant | Source::Team | Source::Department))
    }

    pub fn seen_by(&self) -> Audience {
        if self.access.audience == "company" { Audience::Everyone } else if self.shared() { Audience::Some } else { Audience::Me }
    }

    /// What taking `row` away is; None: he may not, or nothing gave it by itself.
    pub fn takes(&self, row: &Row) -> Option<Take> {
        row.grant_id.as_ref().filter(|grant| self.revocable.contains(grant)).cloned().map(Take::Grant)
    }

    /// What goes when only he sees it.
    pub fn undone(&self) -> Vec<Take> {
        let grants = self.access.rows.iter().filter(|row| row.source() == Source::Grant).filter_map(|row| row.grant_id.clone().map(Take::Grant));
        grants.chain(self.waiting.iter().map(|one| Take::Invitation(one.invitation_id.clone()))).collect()
    }

    /// Who keeps it then: the ones the organisation's own chart gives it to.
    pub fn kept(&self) -> Vec<&str> {
        self.access.rows.iter().filter(|row| matches!(row.source(), Source::Department | Source::Team)).map(|row| row.grantee.name.as_str()).collect()
    }

    /// Who can be given it, by the words he types: the people, the groups and the agents without it, else the address typed.
    pub fn addable<'a>(&self, chart: &'a Chart, typed: &'a str) -> Vec<To<'a>> {
        let sought = plain(typed.trim());
        let finds = |words: &[&str]| sought.is_empty() || words.iter().any(|words| plain(words).contains(&sought));
        let has = |kinds: &[&str], id: &str| self.access.rows.iter().any(|row| kinds.contains(&row.grantee.kind.as_str()) && row.grantee.id == id);
        let people = chart.people.iter().filter(|one| !has(&["account"], &one.id) && finds(&[one.called(), &one.email])).map(To::Person);
        let groups = chart.groups.iter().filter(|one| !one.root() && !has(&["group", "department"], &one.id) && finds(&[&one.name])).map(To::Group);
        let agents = chart.agents.iter().filter(|one| !has(&["agent"], &one.id) && finds(&[&one.name, &one.name_fr])).map(To::Agent);
        let stranger = email(typed).filter(|email| !chart.people.iter().any(|one| one.email.eq_ignore_ascii_case(email))).map(To::Email);
        people.chain(groups).chain(agents).chain(stranger).collect()
    }
}
