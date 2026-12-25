//! The registry's shared states (`registry.shared_state`): one JSON file each, changed whole under its own lock.

use std::collections::BTreeMap;
use std::io;

use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::folder::AgentsFolder;
use crate::rules::RULES;

pub trait Shared: Default + Serialize + DeserializeOwned {
    fn name() -> &'static str;

    fn parse(raw: Option<&[u8]>) -> io::Result<Self> {
        raw.filter(|raw| !raw.is_empty()).map_or_else(|| Ok(Self::default()), |raw| Ok(serde_json::from_slice(raw)?))
    }

    /// The state as last written, read without its lock; Err when it cannot be read or understood.
    fn seen(folder: &AgentsFolder) -> io::Result<Self> {
        Self::parse(folder.read(&format!("#{}.state", Self::name()))?.as_deref())
    }

    /// `change` applied to it under its lock, written back when it changed something.  One this build cannot read is left
    /// as it is.
    fn change<T>(folder: &AgentsFolder, change: impl FnOnce(&mut Self) -> T) -> io::Result<T> {
        folder.shared_state(Self::name(), |raw| {
            let mut state = Self::parse(raw.as_deref())?;
            let before = serde_json::to_value(&state)?;
            let answer = change(&mut state);
            let changed = serde_json::to_value(&state)? != before;
            Ok((answer, if changed { Some(serde_json::to_vec(&state)?) } else { None }))
        })
    }
}

/// `agent_queue.Hub`: a dispatcher as the process that started it recorded it.
#[derive(Debug, Serialize, Deserialize)]
pub struct Hub {
    pub token: String,
    #[serde(flatten)]
    rest: Map<String, Value>,
}

/// `agent_queue.Hubs`: the dispatcher new runs are handed to, and the runs each one drains.
#[derive(Debug, Default, Serialize, Deserialize)]
pub struct Hubs {
    #[serde(default)]
    pub current: Option<Hub>,
    /// The native one beside it, where only some runs go to one (`Config.native_for`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub native: Option<Hub>,
    #[serde(default)]
    pub runs: BTreeMap<String, Vec<String>>,
    #[serde(flatten)]
    rest: Map<String, Value>,
}

impl Shared for Hubs {
    fn name() -> &'static str {
        &RULES.hub.state
    }
}

impl Hubs {
    pub fn handed(&self, token: &str) -> &[String] {
        self.runs.get(token).map_or(&[], Vec::as_slice)
    }

    /// Whether a new run may be handed to dispatcher `token`.
    pub fn takes(&self, token: &str) -> bool {
        [&self.current, &self.native].into_iter().flatten().any(|hub| hub.token == token)
    }

    /// Dispatcher `token`, with no run of its own at work, leaves: at once when another one takes the new runs, else only
    /// once `idle` for its time.  False while a run is handed to it.
    pub fn leave(&mut self, token: &str, idle: bool) -> bool {
        if !self.handed(token).is_empty() || (self.takes(token) && !idle) {
            return false;
        }
        for hub in [&mut self.current, &mut self.native] {
            hub.take_if(|hub| hub.token == token);
        }
        self.runs.remove(token);
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_dispatcher_leaves_only_with_nothing_handed_and_the_other_ones_runs_stay() {
        let mut hubs: Hubs =
            serde_json::from_str(r#"{"current":{"pid":4,"started":9,"token":"a","interpreter":"/py"},"runs":{"a":["r"],"b":["z"]},"newer":1}"#).unwrap();
        assert!(!hubs.leave("a", true), "a run is handed to it");
        hubs.runs.insert("a".to_owned(), Vec::new());
        assert!(!hubs.leave("a", false), "the next message reuses it");
        assert!(hubs.leave("a", true) && hubs.current.is_none());
        assert_eq!(serde_json::to_value(&hubs).unwrap(), serde_json::json!({"current": null, "runs": {"b": ["z"]}, "newer": 1}));
        hubs.runs.insert("b".to_owned(), Vec::new());
        assert!(hubs.leave("b", false), "another one takes the new runs, or none does: it goes at once");
        let mut both: Hubs = serde_json::from_str(r#"{"current":{"pid":4,"started":9,"token":"a","interpreter":"/py"},"native":{"pid":5,"started":9,"token":"n","interpreter":"/py"},"runs":{}}"#).unwrap();
        assert!(!both.leave("n", false) && both.leave("n", true), "the native one beside it stays for the next message too");
        assert!(both.native.is_none() && both.takes("a"));
    }

    #[test]
    fn a_state_nobody_changed_is_not_written_and_an_unreadable_one_is_left() {
        let (_home, folder) = crate::records::tests::folder();
        let file = folder.path.join(format!("#{}.state", Hubs::name()));
        std::fs::write(&file, r#"{"current": null,  "runs": {}}"#).unwrap();
        assert_eq!(Hubs::change(&folder, |hubs| hubs.runs.len()).unwrap(), 0);
        assert_eq!(std::fs::read_to_string(&file).unwrap(), r#"{"current": null,  "runs": {}}"#);
        std::fs::write(&file, "{").unwrap();
        assert!(Hubs::change(&folder, |hubs| hubs.runs.clear()).is_err() && Hubs::seen(&folder).is_err());
        assert_eq!(std::fs::read_to_string(&file).unwrap(), "{");
    }
}
