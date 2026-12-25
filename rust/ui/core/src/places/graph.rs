//! His agents as one graph. An agent is kept as the server wrote it, field for field, so a change to one of its fields never
//! loses one this program does not know; each save is made over the agent as it is now.

use chrono::{SecondsFormat, Utc};
use serde::Deserialize;
use serde_json::{json, Map, Value};

use crate::client::uuid;
use crate::library::PromptKey;

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Graph {
    revision: String,
    #[serde(default)]
    root_agent: Option<Value>,
    #[serde(default)]
    agents: Vec<Value>,
}

/// How an agent has a prompt that it shares with others.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Slot {
    /// In what it is sent each time.
    Always,
    /// Read when a task asks for it.
    OnDemand,
}

impl Slot {
    pub const ALL: [Self; 2] = [Self::Always, Self::OnDemand];

    fn field(self) -> &'static str {
        match self {
            Self::Always => "paradigms",
            Self::OnDemand => "skill_paradigms",
        }
    }

    /// How many the server takes.
    fn most(self) -> usize {
        match self {
            Self::Always => 16,
            Self::OnDemand => 64,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Held {
    /// It is its own instructions.
    Own,
    In(Slot),
}

/// Why a prompt cannot be given to an agent.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Not {
    ItsOwn,
    Full,
}

/// How many runs of an agent work at once.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum AtOnce {
    One,
    PerProject,
    #[default]
    Many,
}

impl AtOnce {
    pub const ALL: [Self; 3] = [Self::One, Self::PerProject, Self::Many];

    fn tag(self) -> &'static str {
        match self {
            Self::One => "one",
            Self::PerProject => "per_project",
            Self::Many => "many",
        }
    }

    pub fn of(agent: &Value) -> Self {
        let said = agent["relations"][0]["callees"].as_str().unwrap_or("many");
        Self::ALL.into_iter().find(|one| one.tag() == said).unwrap_or_default()
    }

    /// What an agent's relations are with this many.
    pub fn relations(self, agent: &Value) -> Value {
        let held = agent["relations"].as_array().filter(|held| !held.is_empty()).cloned().unwrap_or_else(|| vec![json!({ "caller": "*" })]);
        let turned = held.into_iter().map(|one| {
            if self != Self::Many {
                return json!({ "caller": one.get("caller").cloned().unwrap_or_else(|| "*".into()), "callers": "many", "callees": self.tag() });
            }
            let was_many = one["callees"].as_str().unwrap_or("many") == "many";
            let callers = one.get("callers").filter(|_| was_many).cloned().unwrap_or_else(|| "one".into());
            let mut one = one.as_object().cloned().unwrap_or_default();
            // The server works it out itself.
            one.remove("kind");
            one.insert("callees".into(), self.tag().into());
            one.insert("callers".into(), callers);
            one.into()
        });
        turned.collect()
    }
}

/// A prompt as an agent points at it.
pub fn points_at(key: &PromptKey, digest: &str, revision: &str) -> Value {
    json!({ "key": { "namespace": key.namespace, "slug": key.slug }, "channel": "draft", "digest": digest, "revision": revision })
}

fn is(reference: &Value, key: &PromptKey) -> bool {
    reference["key"]["namespace"] == key.namespace.as_str() && reference["key"]["slug"] == key.slug.as_str()
}

fn listed(agent: &Value, slot: Slot) -> Vec<Value> {
    agent[slot.field()].as_array().cloned().unwrap_or_default()
}

pub fn held(agent: &Value, key: &PromptKey) -> Option<Held> {
    if is(&agent["prompt"], key) {
        return Some(Held::Own);
    }
    Slot::ALL.into_iter().find(|slot| listed(agent, *slot).iter().any(|one| is(one, key))).map(Held::In)
}

/// What changes in `agent` when the prompt `reference` points at is had as `to` (None: no more).
pub fn given(agent: &Value, key: &PromptKey, reference: Value, to: Option<Slot>) -> Result<Value, Not> {
    if held(agent, key) == Some(Held::Own) {
        return Err(Not::ItsOwn);
    }
    let mut change = Map::new();
    for slot in Slot::ALL {
        let mut kept = listed(agent, slot);
        let had = kept.len();
        kept.retain(|one| to == Some(slot) || !is(one, key));
        if to == Some(slot) && !kept.iter().any(|one| is(one, key)) {
            if kept.len() >= slot.most() {
                return Err(Not::Full);
            }
            kept.push(reference.clone());
        }
        if kept.len() != had {
            change.insert(slot.field().into(), kept.into());
        }
    }
    Ok(change.into())
}

/// What changes in `agent` when the prompt `key` has new words: it points at them wherever it has them.
pub fn follows(agent: &Value, key: &PromptKey, reference: &Value) -> Value {
    let turned = |one: &Value| {
        let mut next = reference.clone();
        next["channel"] = one["channel"].clone();
        if is(one, key) { next } else { one.clone() }
    };
    let mut change = Map::new();
    if held(agent, key) == Some(Held::Own) {
        change.insert("prompt".into(), turned(&agent["prompt"]));
    }
    for slot in Slot::ALL {
        let was = listed(agent, slot);
        if was.iter().any(|one| is(one, key)) {
            change.insert(slot.field().into(), was.iter().map(turned).collect());
        }
    }
    change.into()
}

/// A new agent, its instructions written already.
pub fn new_agent(name: &str, says: &str, prompt: Value, under: Option<&str>, at_once: AtOnce) -> Value {
    json!({
        "id": uuid(), "name": name, "description": says, "prompt": prompt, "reasoning": "high", "paradigms": [], "skill_paradigms": [],
        "model": null, "criteria": null, "criteria_weights": "", "reports_to": under, "resources": [], "capabilities": [],
        "relations": at_once.relations(&Value::Null),
    })
}

/// `agent` with the fields of `change` laid over its own.
fn with(agent: &Value, change: &Value) -> Value {
    let mut next = agent.clone();
    for (field, value) in change.as_object().into_iter().flatten() {
        next[field] = value.clone();
    }
    next
}

impl Graph {
    pub fn agent(&self, id: &str) -> Option<&Value> {
        self.agents.iter().find(|agent| agent["id"] == id)
    }

    /// What is sent to save `changed` over this graph: each agent whole, a new revision of the one it was; the
    /// first one ever heads the graph.
    pub fn saves(&self, changed: &[Value]) -> Value {
        let now = Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true);
        let agents: Vec<_> = changed
            .iter()
            .map(|agent| {
                let was = agent["id"].as_str().and_then(|id| self.agent(id));
                with(agent, &json!({ "revision": uuid(), "parent_revision": was.map(|was| was["revision"].clone()), "created_at": now }))
            })
            .collect();
        let root = self.root_agent.as_ref().map(|root| root["id"].clone()).or_else(|| changed.first().filter(|_| self.agents.is_empty()).map(|agent| agent["id"].clone()));
        json!({ "expected_revision": self.revision, "root_agent": root, "agents": agents })
    }

    /// The agents `change` changes something in, each with that laid over it.
    pub fn amended<E>(&self, change: impl Fn(&Value) -> Result<Value, E>) -> Result<Vec<Value>, E> {
        let turned = self.agents.iter().map(|agent| change(agent).map(|change| change.as_object().is_some_and(|fields| !fields.is_empty()).then(|| with(agent, &change))));
        turned.filter_map(Result::transpose).collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key(slug: &str) -> PromptKey {
        PromptKey { namespace: "p".into(), slug: slug.into() }
    }

    fn at(slug: &str, digest: &str) -> Value {
        points_at(&key(slug), digest, "r")
    }

    fn graph() -> Graph {
        let one = json!({ "id": "a", "revision": "1", "name": "One", "later": [1], "prompt": at("own", "0"), "paradigms": [at("x", "0")], "skill_paradigms": [at("y", "0")] });
        serde_json::from_value(json!({ "revision": "g", "root_agent": { "id": "a", "revision": "1" }, "agents": [one] })).unwrap()
    }

    #[test]
    fn a_prompt_is_had_once_and_moves_whole() {
        let graph = graph();
        let one = graph.agent("a").unwrap();
        assert_eq!(["own", "x", "y", "z"].map(|slug| held(one, &key(slug))), [Some(Held::Own), Some(Held::In(Slot::Always)), Some(Held::In(Slot::OnDemand)), None]);
        assert_eq!(given(one, &key("own"), at("own", "0"), None), Err(Not::ItsOwn));
        assert_eq!(given(one, &key("x"), at("x", "0"), Some(Slot::Always)), Ok(json!({})));
        assert_eq!(given(one, &key("x"), at("x", "0"), Some(Slot::OnDemand)), Ok(json!({ "paradigms": [], "skill_paradigms": [at("y", "0"), at("x", "0")] })));
        assert_eq!(given(one, &key("y"), at("y", "0"), None), Ok(json!({ "skill_paradigms": [] })));
        let full = json!({ "prompt": at("own", "0"), "paradigms": (0..16).map(|n| at(&n.to_string(), "0")).collect::<Vec<_>>() });
        assert_eq!(given(&full, &key("z"), at("z", "0"), Some(Slot::Always)), Err(Not::Full));
        assert!(given(&full, &key("3"), at("3", "0"), Some(Slot::OnDemand)).is_ok());
    }

    #[test]
    fn new_words_are_followed_wherever_they_are_had() {
        let graph = graph();
        let one = graph.agent("a").unwrap();
        assert_eq!(follows(one, &key("own"), &at("own", "9")), json!({ "prompt": at("own", "9") }));
        assert_eq!(follows(one, &key("y"), &at("y", "9")), json!({ "skill_paradigms": [at("y", "9")] }));
        assert_eq!(follows(one, &key("z"), &at("z", "9")), json!({}));
    }

    #[test]
    fn a_save_keeps_what_is_not_known_here_and_names_what_it_was_made_from() {
        let graph = graph();
        let changed = graph.amended(|_| Ok::<_, ()>(json!({ "name": "Two" }))).unwrap();
        let sent = graph.saves(&changed);
        assert_eq!((&sent["expected_revision"], &sent["root_agent"]), (&json!("g"), &json!("a")));
        assert_eq!((&sent["agents"][0]["name"], &sent["agents"][0]["later"], &sent["agents"][0]["parent_revision"]), (&json!("Two"), &json!([1]), &json!("1")));
        assert_ne!(sent["agents"][0]["revision"], json!("1"));
        assert_eq!((graph.amended(|_| Ok::<_, ()>(json!({}))), graph.amended(|_| Err::<Value, _>("no"))), (Ok(Vec::new()), Err("no")));
        let first = new_agent("New", "", at("n", "0"), None, AtOnce::Many);
        let sent = Graph::default().saves(std::slice::from_ref(&first));
        assert_eq!((&sent["root_agent"], &sent["agents"][0]["parent_revision"]), (&first["id"], &Value::Null));
    }

    #[test]
    fn how_many_work_at_once_is_read_and_set() {
        assert_eq!([AtOnce::of(&Value::Null), AtOnce::of(&json!({ "relations": [{ "callees": "one" }] })), AtOnce::of(&json!({ "relations": [{ "callees": "later" }] }))], [AtOnce::Many, AtOnce::One, AtOnce::Many]);
        assert_eq!(AtOnce::One.relations(&Value::Null), json!([{ "caller": "*", "callers": "many", "callees": "one" }]));
        assert_eq!(AtOnce::Many.relations(&json!({ "relations": [{ "caller": "x", "callers": "many", "callees": "many", "kind": "k" }] })), json!([{ "caller": "x", "callers": "many", "callees": "many" }]));
        assert_eq!(AtOnce::Many.relations(&json!({ "relations": [{ "caller": "x", "callers": "many", "callees": "one" }] })), json!([{ "caller": "x", "callers": "one", "callees": "many" }]));
    }
}
