//! What an agent can do, by category: what it runs on its computer, and the services his organisation connected.

use std::collections::BTreeSet;

use serde::Deserialize;
use serde_json::{json, Value};

use crate::graph::Not;
use crate::words::Language;

/// How many servers one agent holds.
const SERVERS: usize = 32;

fn told<'a>(english: &'a str, french: &'a str, language: Language) -> &'a str {
    if language == Language::French && !french.is_empty() { french } else { english }
}

/// What runs on the agent's computer, under one name he understands.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Group {
    pub id: String,
    #[serde(default)]
    names: Vec<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Builtin {
    #[serde(default)]
    pub groups: Vec<Group>,
}

/// How a provider reaches an agent.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
enum Way {
    Builtin { group: String },
    /// A service, once its key is given.
    #[default]
    #[serde(other)]
    Service,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Provider {
    pub id: String,
    #[serde(default)]
    name: String,
    #[serde(default)]
    name_fr: Option<String>,
    #[serde(default)]
    line: String,
    #[serde(default)]
    line_fr: String,
    /// Where its key is made.
    #[serde(default)]
    pub key_url: Option<String>,
    /// The brand whose mark it has.
    #[serde(default)]
    pub mark: Option<String>,
    #[serde(default)]
    way: Way,
    /// The server it was connected as.
    #[serde(default)]
    pub server_id: Option<String>,
    #[serde(default)]
    pub status: Option<String>,
    /// Its newest use that answered.
    #[serde(default)]
    proof: Option<Value>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Category {
    pub id: String,
    #[serde(default)]
    label: String,
    #[serde(default)]
    label_fr: String,
    #[serde(default)]
    providers: Vec<Provider>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Catalog {
    #[serde(default)]
    pub categories: Vec<Category>,
}

/// One of his organisation's own tool connections.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Connected {
    pub id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    builtin: bool,
    #[serde(default)]
    pub status: String,
    /// Which list of tools this is: what he approves.
    #[serde(default, rename = "tools_digest")]
    pub digest: String,
    /// `remote`, or `pc`: a program of one of his computers.
    #[serde(default)]
    transport: String,
    #[serde(default)]
    tools: Vec<Value>,
}

impl Connected {
    /// Added by his organisation, by its address.
    pub fn own(&self) -> bool {
        !self.builtin && self.transport != "pc"
    }

    /// Each of its tools: its name, what it says it does.
    pub fn offers(&self) -> impl Iterator<Item = (&str, &str)> {
        self.tools.iter().filter_map(|tool| Some((tool["name"].as_str()?, tool["description"].as_str().unwrap_or_default())))
    }

    pub fn tools(&self) -> usize {
        self.tools.len()
    }
}

impl Category {
    pub fn name(&self, language: Language) -> &str {
        told(&self.label, &self.label_fr, language)
    }

    /// What it offers: only what answered once for real, or is connected already.
    pub fn offered(&self) -> impl Iterator<Item = &Provider> {
        self.providers.iter().filter(|one| one.server_id.is_some() || one.proof.is_some())
    }
}

impl Catalog {
    /// Those of `all` that none of its providers stand for.
    pub fn others<'a>(&self, all: &'a [Connected]) -> Vec<&'a Connected> {
        let known: BTreeSet<_> = self.categories.iter().flat_map(|category| &category.providers).filter_map(|one| one.server_id.as_deref()).collect();
        all.iter().filter(|one| !one.builtin && !known.contains(one.id.as_str())).collect()
    }
}

/// Something an agent is given or loses.
#[derive(Debug, Clone, PartialEq)]
pub enum Thing {
    /// Names of what runs on its computer.
    Names(Vec<String>),
    Server(String),
}

impl Provider {
    pub fn name(&self, language: Language) -> &str {
        told(&self.name, self.name_fr.as_deref().unwrap_or_default(), language)
    }

    pub fn says(&self, language: Language) -> &str {
        told(&self.line, &self.line_fr, language)
    }

    pub fn built_in(&self) -> bool {
        matches!(self.way, Way::Builtin { .. })
    }

    /// What giving it gives; None: it is to connect first, or not known here.
    pub fn thing(&self, builtin: &Builtin) -> Option<Thing> {
        match &self.way {
            Way::Builtin { group } => builtin.groups.iter().find(|one| one.id == *group).map(|one| Thing::Names(one.names.clone())),
            Way::Service => self.server_id.clone().map(Thing::Server),
        }
    }
}

fn names(agent: &Value) -> Option<BTreeSet<&str>> {
    // No list at all: everything on its computer.
    agent["harness_tools"].as_array().map(|names| names.iter().filter_map(Value::as_str).collect())
}

fn servers(agent: &Value) -> Vec<Value> {
    agent["mcp"].as_array().cloned().unwrap_or_default()
}

impl Thing {
    /// Whether `agent` has it, all or in part.
    pub fn held(&self, agent: &Value) -> bool {
        match self {
            Self::Names(some) => names(agent).is_none_or(|held| some.iter().any(|name| held.contains(name.as_str()))),
            Self::Server(id) => servers(agent).iter().any(|one| one["server_id"] == id.as_str()),
        }
    }

    /// What changes in `agent` once it has it, or no more has it.
    pub fn turned(&self, agent: &Value, on: bool, builtin: &Builtin) -> Result<Value, Not> {
        if self.held(agent) == on && !matches!(self, Self::Names(_)) {
            return Ok(json!({}));
        }
        match self {
            Self::Names(some) => {
                let Some(held) = names(agent) else {
                    // It had everything: what is left is written down.
                    let rest: BTreeSet<_> = builtin.groups.iter().flat_map(|group| &group.names).filter(|name| on || !some.contains(name)).collect();
                    return Ok(if on { json!({}) } else { json!({ "harness_tools": rest }) });
                };
                let mut held: BTreeSet<_> = held.into_iter().map(str::to_owned).collect();
                for name in some {
                    if on { held.insert(name.clone()) } else { held.remove(name) };
                }
                Ok(json!({ "harness_tools": held }))
            }
            Self::Server(id) => {
                let mut held = servers(agent);
                held.retain(|one| one["server_id"] != id.as_str());
                if on {
                    if held.len() >= SERVERS {
                        return Err(Not::Full);
                    }
                    held.push(json!({ "server_id": id, "enabled_tools": "all", "tool_models": {} }));
                }
                Ok(json!({ "mcp": held }))
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn builtin() -> Builtin {
        serde_json::from_value(json!({ "groups": [{ "id": "pc", "names": ["Bash", "Read"] }, { "id": "web", "names": ["Fetch"] }] })).unwrap()
    }

    #[test]
    fn only_what_answered_once_is_offered_and_each_connection_is_said_once() {
        let catalog: Catalog = serde_json::from_value(json!({ "categories": [{ "id": "search", "label": "Search", "label_fr": "Recherche", "providers": [
            { "id": "a", "name": "A", "way": { "kind": "mcp", "url": "x", "auth": "bearer" }, "server_id": "s", "status": "ready" },
            { "id": "b", "name": "B", "way": { "kind": "adapter" } },
            { "id": "c", "name": "C", "way": { "kind": "builtin", "group": "web" }, "proof": { "at": "x" } },
            { "id": "d", "name": "D", "way": { "kind": "later" }, "proof": {} },
        ] }] })).unwrap();
        let offered: Vec<_> = catalog.categories[0].offered().collect();
        assert_eq!(offered.iter().map(|one| one.id.as_str()).collect::<Vec<_>>(), ["a", "c", "d"]);
        assert_eq!(offered.iter().map(|one| one.thing(&builtin())).collect::<Vec<_>>(), [Some(Thing::Server("s".into())), Some(Thing::Names(vec!["Fetch".into()])), None]);
        let all: Vec<Connected> = serde_json::from_value(json!([{ "id": "s", "name": "A" }, { "id": "t", "name": "T", "tools": [{}, {}] }, { "id": "galaius", "builtin": true }])).unwrap();
        assert_eq!(catalog.others(&all).iter().map(|one| (one.name.as_str(), one.tools())).collect::<Vec<_>>(), [("T", 2)]);
    }

    #[test]
    fn giving_and_taking_keep_everything_else() {
        let (pc, server) = (Thing::Names(vec!["Bash".into(), "Read".into()]), Thing::Server("s".into()));
        let agent = json!({ "harness_tools": ["Mine", "Read"], "mcp": [{ "server_id": "t", "enabled_tools": ["x"] }] });
        assert!(pc.held(&agent) && !server.held(&agent));
        assert_eq!(pc.turned(&agent, true, &builtin()), Ok(json!({ "harness_tools": ["Bash", "Mine", "Read"] })));
        assert_eq!(pc.turned(&agent, false, &builtin()), Ok(json!({ "harness_tools": ["Mine"] })));
        assert_eq!(server.turned(&agent, true, &builtin()), Ok(json!({ "mcp": [{ "server_id": "t", "enabled_tools": ["x"] }, { "server_id": "s", "enabled_tools": "all", "tool_models": {} }] })));
        assert_eq!(server.turned(&agent, false, &builtin()), Ok(json!({})));
        let full = json!({ "mcp": (0..32).map(|n| json!({ "server_id": n.to_string() })).collect::<Vec<_>>() });
        assert_eq!(server.turned(&full, true, &builtin()), Err(Not::Full));
    }

    #[test]
    fn an_agent_with_no_list_has_everything_until_something_is_taken() {
        let (web, agent) = (Thing::Names(vec!["Fetch".into()]), json!({ "harness_tools": null }));
        assert!(web.held(&agent) && !web.held(&json!({ "harness_tools": [] })));
        assert_eq!(web.turned(&agent, true, &builtin()), Ok(json!({})));
        assert_eq!(web.turned(&agent, false, &builtin()), Ok(json!({ "harness_tools": ["Bash", "Read"] })));
    }
}
