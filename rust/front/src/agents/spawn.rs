//! `agents spawn`: a role started on this computer, named by its name or as a delegate.  The tool server starts it as it does
//! for the `agent_spawn` tool, and says its id as soon as it is on record with its process up.

use serde_json::{Map, Value};

use super::ask::{asked, Lost};
use super::{Computer, Options, Printed, Short, Sure};

/// Each option taken with a value, and the field of `turns.commands.Start` it says.
const VALUES: [(&str, &str); 12] = [
    ("--task", "task"), ("--provider", "provider"), ("--agent", "agent"), ("--name", "name"), ("--model", "model"), ("--cwd", "cwd"),
    ("--permission-mode", "permission_mode"), ("--delegate", "delegate"), ("--parent-run-id", "parent_run_id"), ("--session-id", "session_id"), ("--for", "for_run"),
    ("--title", "title"),
];
const CONTINUES: &str = "--continues";
const SWITCHES: [&str; 3] = ["--fresh", "--single", "--helper"];

#[derive(Debug, PartialEq)]
pub struct Spawn(Value);

impl Short for Spawn {
    fn parse(words: &[&str]) -> Option<Self> {
        let ["spawn", words @ ..] = words else { return None };
        let takes: Vec<&str> = VALUES.iter().map(|(name, _)| *name).chain([CONTINUES]).collect();
        let (said, options) = Options::among(words, &takes, &SWITCHES)?;
        let mut asked = Map::from_iter([("command".to_owned(), "agents spawn".into())]);
        for (name, field) in VALUES.iter().copied().chain([(CONTINUES, "continues")]) {
            if let Some(value) = options.value(name) {
                asked.insert(field.to_owned(), value.into());
            }
        }
        for name in SWITCHES {
            asked.insert(name[2..].to_owned(), options.switched(name).into());
        }
        match (said.as_slice(), options.value("--task")) {
            ([], Some(_)) => {}
            ([task], None) => drop(asked.insert("task".to_owned(), (*task).into())),
            _ => return None,
        }
        // The server's folder is not this process's.
        (options.value("--cwd").is_none_or(|folder| folder.starts_with('/'))).then_some(Self(asked.into()))
    }

    fn answer(&self, computer: &Computer) -> Sure<Printed> {
        asked(computer, &self.0, Lost::Said("galaius's tool server ended before it said whether the agent started: `galaius agents list` shows it if it did."))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn the_forms_agents_type_are_taken_and_the_others_left() {
        let said = Spawn::parse(&["spawn", "--delegate", "ask_tester", "--fresh", "--task", "two words", "--for=abc", "--title", "its title"]).unwrap();
        assert_eq!(said.0, json!({"command": "agents spawn", "delegate": "ask_tester", "task": "two words", "for_run": "abc", "title": "its title", "fresh": true, "single": false, "helper": false}));
        assert_eq!(Spawn::parse(&["spawn", "two words", "--delegate=ask_tester", "--fresh", "--for", "abc", "--title=its title"]), Some(said));
        for left in [&["spawn"][..], &["spawn", "a", "b"], &["spawn", "a", "--task", "b"], &["spawn", "a", "--machine", "auto"], &["spawn", "a", "--cwd", "."], &["spawn", "a", "--no-fresh"], &["spawn", "--task", "- a"], &["spawn", "--help"]] {
            assert_eq!(Spawn::parse(left), None, "{left:?}");
        }
    }
}
