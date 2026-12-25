//! His projects as the lines of his list: the conversation each opens on, the letters of each tile told apart from the
//! others', and how much waits on him in each.

use std::collections::{BTreeMap, BTreeSet};

use crate::api::Conversation;
use crate::lists::{Listed as _, Project, Waiting};

/// One project's line.
#[derive(Debug, Clone, PartialEq)]
pub struct Line<'a> {
    pub project: &'a Project,
    /// The conversation it opens on; None: nothing asked yet.
    pub main: Option<&'a Conversation>,
    pub waiting: usize,
}

/// `projects` in the order they last moved, each with the conversation of `conversations` it opens on.
pub fn lines<'a>(projects: &'a [Project], conversations: &'a [Conversation], waiting: &[Waiting]) -> Vec<Line<'a>> {
    let mut lines: Vec<Line> = projects
        .iter()
        .map(|project| Line { project, main: main(&project.id, conversations), waiting: waits(Some(&project.id), waiting) })
        .collect();
    lines.sort_by_key(|line| (std::cmp::Reverse(line.main.map(Conversation::moved_at)), line.project.name.to_lowercase()));
    lines
}

/// The conversation `project` opens on: one that went on through several runs and takes his words before any other, then the
/// one that moved last. What agents started is no conversation of his.
pub fn main<'a>(project: &str, conversations: &'a [Conversation]) -> Option<&'a Conversation> {
    let his = conversations.iter().filter(|row| !row.by_agents && row.projects.iter().any(|id| id == project));
    his.max_by_key(|row| (!row.parts.is_empty(), !row.read_only, row.updated_at))
}

/// What waits on him in `project` (None: in none).
pub fn waits(project: Option<&str>, waiting: &[Waiting]) -> usize {
    waiting.iter().filter(|item| item.waits() && item.project.as_ref().map(|project| project.id.as_str()) == project).count()
}

/// Two letters for each project, told apart: in the order of their ids, each takes its first choice no earlier one holds.
pub fn letters<'a>(named: impl IntoIterator<Item = (&'a str, &'a str)>) -> BTreeMap<&'a str, String> {
    let mut taken = BTreeSet::new();
    let ids: BTreeMap<&str, &str> = named.into_iter().collect();
    ids.into_iter()
        .map(|(id, name)| {
            let choices = choices(name);
            let letters = choices.iter().find(|choice| !taken.contains(*choice)).or(choices.first()).cloned().unwrap_or_default();
            taken.insert(letters.clone());
            (id, letters)
        })
        .collect()
}

/// The letters `name` may take: those of its first two words, else its first one with each later consonant, then vowel.
fn choices(name: &str) -> Vec<String> {
    let words: Vec<&str> = name.split(|letter: char| !letter.is_alphanumeric()).filter(|word| !word.is_empty()).collect();
    let Some(first) = words.first().and_then(|word| word.chars().next()) else { return vec!["·".into()] };
    let pair = |second: char| [first, second].into_iter().flat_map(char::to_uppercase).collect::<String>();
    let rest: Vec<char> = words.iter().flat_map(|word| word.chars()).skip(1).filter(|letter| letter.is_alphabetic()).collect();
    let vowel = |letter: &char| "aeiouyàâäéèêëîïôöùûü".contains(letter.to_ascii_lowercase());
    let same = |letter: &char| letter.to_lowercase().eq(first.to_lowercase());
    let mut choices: Vec<String> = words.get(1).and_then(|word| word.chars().next()).map(pair).into_iter().collect();
    choices.extend(rest.iter().filter(|letter| !vowel(letter) && !same(letter)).map(|letter| pair(*letter)));
    choices.extend(rest.iter().filter(|letter| vowel(letter)).map(|letter| pair(*letter)));
    choices.push(pair(' ').trim().to_owned());
    choices
}

#[cfg(test)]
mod tests {
    use super::*;

    fn project(id: &str, name: &str) -> Project {
        serde_json::from_value(serde_json::json!({ "id": id, "name": name })).unwrap()
    }

    #[test]
    fn a_project_opens_on_its_ongoing_conversation_and_never_on_one_an_agent_started() {
        let at = |hour: u32| format!("2026-12-24T{hour:02}:00:00Z").parse().unwrap();
        let row = |run: &str, hour, project: &str| Conversation { updated_at: at(hour), projects: vec![project.into()], ..Conversation::named(run.into(), run.into()) };
        let ongoing = Conversation { parts: vec![crate::api::Part { run_id: "before".into() }], ..row("ongoing", 8, "a") };
        let rows = [row("newest", 12, "a"), ongoing, Conversation { by_agents: true, ..row("agents", 13, "b") }, row("b", 9, "b")];
        let projects = [project("a", "Site"), project("empty", "New"), project("b", "Shop")];
        let lines = lines(&projects, &rows, &[]);
        assert_eq!(lines.iter().map(|line| (line.project.id.as_str(), line.main.map(|row| row.run_id.as_str()))).collect::<Vec<_>>(), [("b", Some("b")), ("a", Some("ongoing")), ("empty", None)]);
        assert!(rows[1].is("before") && !rows[0].is("before"));
    }

    #[test]
    fn letters_are_told_apart() {
        let letters = letters([("1", "Atlas"), ("2", "North Shop"), ("3", "Atlantic"), ("4", "x"), ("5", "")]);
        assert_eq!(letters.values().map(String::as_str).collect::<Vec<_>>(), ["AT", "NS", "AL", "X", "·"]);
    }
}
