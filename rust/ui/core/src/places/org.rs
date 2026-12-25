//! The organisation: its groups, one inside another, its people, its agents (`GET …/org`), and the month's money of each
//! (`GET …/org/usage`).

use std::collections::{HashMap, HashSet};

use serde::Deserialize;

use crate::words::Language;

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Chart {
    pub groups: Vec<Group>,
    pub people: Vec<Person>,
    pub agents: Vec<Agent>,
    /// Every right there is, in the order they are shown.
    pub catalog: Vec<Permission>,
    pub viewer: Viewer,
}

/// What the reader may do here.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Viewer {
    pub account_id: String,
    pub may_create_groups: bool,
    pub may_manage_members: bool,
}

/// One thing a person may be let do.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Permission {
    pub key: String,
    label: String,
    description: String,
    label_fr: String,
    description_fr: String,
    /// The family it is shown in.
    pub group: String,
    scopes: Vec<String>,
}

impl Permission {
    pub fn label(&self, language: Language) -> &str {
        if language == Language::French { &self.label_fr } else { &self.label }
    }

    pub fn means(&self, language: Language) -> &str {
        if language == Language::French { &self.description_fr } else { &self.description }
    }

    /// Given in an organisation, not only on the whole platform.
    pub fn here(&self) -> bool {
        self.scopes.iter().any(|scope| scope == "company")
    }
}

/// The families of rights, in the order they are shown.
pub const FAMILIES: [&str; 5] = ["agents", "pcs_data", "build", "billing", "admin"];

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Group {
    pub id: String,
    pub name: String,
    /// `company`: the root, one for all; `department`: one that may hold others; `group`: its owners.
    pub kind: String,
    pub parent_id: Option<String>,
    pub manager_account_id: Option<String>,
    pub description: String,
    /// The ones every organisation starts with: 0 its owners, then its administrators, its members, its viewers.
    pub seed_rank: Option<u8>,
    /// The rights it gives, and those from above it takes back.
    pub permissions: Vec<String>,
    pub withheld: Vec<String>,
    pub people: Vec<String>,
    /// Those managed from it, and those given to it.
    pub agents: Vec<String>,
    pub given: Vec<String>,
    pub drives: Vec<Drive>,
    pub may: May,
}

/// What the reader may change of a group.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct May {
    pub edit: bool,
    pub rights: bool,
    pub members: bool,
    pub delete: bool,
    pub remove_agents: Vec<String>,
    pub budget: bool,
    pub give: bool,
    pub subgroups: bool,
    #[serde(rename = "move")]
    pub moves: bool,
}

/// A place shared with a group.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Drive {
    pub share_id: String,
    pub source_id: String,
    pub name: String,
    pub root_name: String,
    pub kind: String,
    pub shared_by: String,
}

impl Group {
    pub fn root(&self) -> bool {
        self.kind == "company"
    }

    /// Its owners: every right by construction, no group inside.
    pub fn owners(&self) -> bool {
        self.seed_rank == Some(0)
    }

    /// The first ones first, then by name.
    fn order(&self) -> (u8, String, &str) {
        (self.seed_rank.unwrap_or(u8::MAX), self.name.to_lowercase(), &self.id)
    }
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Person {
    pub id: String,
    pub email: String,
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default)]
    pub group_ids: Vec<String>,
    #[serde(default)]
    pub you: bool,
}

impl Person {
    pub fn called(&self) -> &str {
        self.name.as_deref().map(str::trim).filter(|name| !name.is_empty()).unwrap_or(&self.email)
    }
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Agent {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub name_fr: String,
    #[serde(default)]
    pub role_key: Option<String>,
    #[serde(default)]
    pub manager_account_id: Option<String>,
    #[serde(default)]
    pub may: AgentMay,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct AgentMay {
    pub give: bool,
}

impl Agent {
    pub fn called(&self, language: Language) -> &str {
        if language == Language::French && !self.name_fr.is_empty() { &self.name_fr } else { &self.name }
    }
}

/// A group someone new may sit in, with what it gives.
#[derive(Debug, Clone, PartialEq)]
pub struct Seat<'a> {
    pub group: &'a Group,
    pub rights: Vec<&'a Permission>,
    /// What it gives that the reader does not hold: it is not theirs to give.
    pub beyond: Vec<&'a Permission>,
}

impl Chart {
    pub fn root(&self) -> Option<&Group> {
        self.groups.iter().find(|group| group.root())
    }

    pub fn group(&self, id: &str) -> Option<&Group> {
        self.groups.iter().find(|group| group.id == id)
    }

    pub fn person(&self, id: &str) -> Option<&Person> {
        self.people.iter().find(|person| person.id == id)
    }

    pub fn agent(&self, id: &str) -> Option<&Agent> {
        self.agents.iter().find(|agent| agent.id == id)
    }

    /// The groups right inside `id` (None: at the top), the organisation's own node aside.
    pub fn inside(&self, id: Option<&str>) -> Vec<&Group> {
        let parent = |group: &Group| group.parent_id.clone().filter(|parent| self.group(parent).is_some_and(|parent| !parent.root()));
        let mut inside: Vec<_> = self.groups.iter().filter(|group| !group.root() && parent(group).as_deref() == id).collect();
        inside.sort_by_key(|group| group.order());
        inside
    }

    /// Every group, each followed by the ones inside it, and how deep it stands.
    pub fn tree(&self) -> Vec<(usize, &Group)> {
        fn walk<'a>(chart: &'a Chart, group: &'a Group, deep: usize, seen: &mut HashSet<&'a str>, found: &mut Vec<(usize, &'a Group)>) {
            if seen.insert(&group.id) {
                found.push((deep, group));
                for inside in chart.inside(Some(&group.id)) {
                    walk(chart, inside, deep + 1, seen, found);
                }
            }
        }
        let (mut seen, mut found) = (HashSet::new(), Vec::new());
        // Two that hold each other have no top: they are met by name.
        let mut left: Vec<_> = self.groups.iter().filter(|group| !group.root()).collect();
        left.sort_by_key(|group| group.order());
        for group in self.inside(None).into_iter().chain(left) {
            walk(self, group, 0, &mut seen, &mut found);
        }
        found
    }

    /// The groups above `id`, the nearest last, the organisation's own node aside.
    pub fn above(&self, id: &str) -> Vec<&Group> {
        let mut found: Vec<&Group> = Vec::new();
        let mut at = self.group(id).and_then(|group| group.parent_id.as_deref());
        while let Some(group) = at.and_then(|id| self.group(id)).filter(|group| !group.root() && group.id != id && !found.iter().any(|seen| seen.id == group.id)) {
            found.push(group);
            at = group.parent_id.as_deref();
        }
        found.reverse();
        found
    }

    /// Whether `id` is `group` or stands under it.
    pub fn under(&self, group: &str, id: &str) -> bool {
        group == id || self.above(id).iter().any(|above| above.id == group)
    }

    /// The rights that reach `group` from above, each with the nearest that gives it: from the organisation down, one takes
    /// back, then gives.
    pub fn received<'a>(&'a self, group: &'a Group) -> Vec<(&'a str, &'a Group)> {
        let mut from: HashMap<&str, &Group> = HashMap::new();
        for above in self.root().into_iter().chain(self.above(&group.id)) {
            from.retain(|key, _| !above.withheld.iter().any(|held| held == key));
            from.extend(above.permissions.iter().map(|key| (key.as_str(), above)));
        }
        from.retain(|key, _| !group.withheld.iter().any(|held| held == key));
        self.catalog.iter().filter(|right| !group.permissions.contains(&right.key)).filter_map(|right| from.get(right.key.as_str()).map(|from| (right.key.as_str(), *from))).collect()
    }

    /// Everything its members may do through it.
    pub fn gives(&self, group: &Group) -> Vec<&Permission> {
        let received = self.received(group);
        self.catalog.iter().filter(|right| group.owners() || group.permissions.contains(&right.key) || received.iter().any(|(key, _)| *key == right.key)).collect()
    }

    /// The groups someone new may sit in, for a reader who holds `held`: never the owners.
    pub fn seats(&self, held: &[String]) -> Vec<Seat<'_>> {
        let mut groups: Vec<_> = self.groups.iter().filter(|group| !group.root() && !group.owners()).collect();
        groups.sort_by_key(|group| group.order());
        let seat = |group| {
            let rights = self.gives(group);
            Seat { group, beyond: rights.iter().copied().filter(|right| !held.contains(&right.key)).collect(), rights }
        };
        groups.into_iter().map(seat).collect()
    }
}

/// What one person may do, right by right (`GET …/members/account/{id}/access`).
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Reach {
    #[serde(default)]
    rights: Vec<Reached>,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
struct Reached {
    permission: String,
    held: bool,
}

impl Reach {
    /// The rights they have, however they came.
    pub fn held(self) -> Vec<String> {
        self.rights.into_iter().filter(|one| one.held).map(|one| one.permission).collect()
    }
}

/// This month's money: the whole organisation's, each group's with those inside it.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Usage {
    /// None: it is not the reader's to see.
    company_usd: Option<f64>,
    nodes: Vec<Spent>,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
struct Spent {
    node: Node,
    spent_usd: f64,
    #[serde(default)]
    monthly_cap_usd: Option<f64>,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
struct Node {
    id: String,
    name: String,
}

/// The most that may be spent in a month, and what was, there.
#[derive(Debug, Clone, PartialEq)]
pub struct Ceiling {
    pub name: String,
    pub cap_usd: f64,
    pub spent_usd: f64,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Budget {
    pub spent_usd: f64,
    pub own: Option<Ceiling>,
    /// Those above, the nearest first: a run stops at any of them.
    pub inherited: Vec<Ceiling>,
}

impl Budget {
    /// The one a run meets first.
    pub fn binding(&self) -> Option<&Ceiling> {
        let room = |one: &Ceiling| one.cap_usd - one.spent_usd;
        self.own.iter().chain(&self.inherited).min_by(|one, other| room(one).total_cmp(&room(other)))
    }

    pub fn left_usd(&self) -> Option<f64> {
        self.binding().map(|one| (one.cap_usd - one.spent_usd).max(0.0))
    }

    /// How much of it is spent, 0 to 1.
    pub fn part(&self) -> Option<f32> {
        self.binding().map(|one| if one.cap_usd > 0.0 { (one.spent_usd / one.cap_usd).min(1.0) as f32 } else { 1.0 })
    }

    /// The lowest one above that its own does not loosen.
    pub fn tighter(&self) -> Option<&Ceiling> {
        let own = self.own.as_ref()?;
        self.inherited.iter().filter(|one| one.cap_usd < own.cap_usd).min_by(|one, other| one.cap_usd.total_cmp(&other.cap_usd))
    }
}

impl Usage {
    /// The whole organisation's, under its own ceiling.
    pub fn company(&self, name: &str, cap_usd: Option<f64>) -> Option<Budget> {
        let spent_usd = self.company_usd?;
        Some(Budget { spent_usd, own: cap_usd.map(|cap_usd| Ceiling { name: name.to_owned(), cap_usd, spent_usd }), inherited: Vec::new() })
    }

    /// A group's; None: it is not the reader's to see.
    pub fn group(&self, chart: &Chart, id: &str, company: &Budget) -> Option<Budget> {
        let row = |id: &str| self.nodes.iter().find(|row| row.node.id == id);
        let ceiling = |row: &Spent| row.monthly_cap_usd.map(|cap_usd| Ceiling { name: row.node.name.clone(), cap_usd, spent_usd: row.spent_usd });
        let own = row(id)?;
        let above = chart.above(id).into_iter().rev().filter_map(|group| row(&group.id).and_then(ceiling));
        Some(Budget { spent_usd: own.spent_usd, own: ceiling(own), inherited: above.chain(company.own.clone()).collect() })
    }
}

/// Dollars as they are typed, in either language: nothing typed is no ceiling (`Some(None)`); None: no amount.
pub fn amount(typed: &str) -> Option<Option<f64>> {
    let typed: String = typed.chars().filter(|one| !one.is_whitespace()).collect::<String>().replace(',', ".");
    if typed.is_empty() {
        return Some(None);
    }
    let value: f64 = typed.parse().ok()?;
    (value.is_finite() && value >= 0.0).then(|| Some((value * 100.0).round() / 100.0))
}
