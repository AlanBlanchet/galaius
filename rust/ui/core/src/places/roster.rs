//! His projects as the lines of his list: the conversation each opens on, the letters of each tile told apart from the
//! others', and how much waits on him in each.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use chrono::{DateTime, Local, Utc};

use crate::api::Conversation;
use crate::library::{Agent, Prompt, PromptKey};
use crate::lists::{Listed as _, Project, Waiting};

/// One project's line.
#[derive(Debug, Clone, PartialEq)]
pub struct Line<'a> {
    pub project: &'a Project,
    /// The conversation it opens on; None: nothing asked yet.
    pub main: Option<&'a Conversation>,
    pub waiting: usize,
}

/// When `line`'s project last moved, whichever of its conversations did.
pub fn moved(line: &Line) -> Option<DateTime<Utc>> {
    line.main.map(Conversation::moved_at).max(line.project.last_activity_at)
}

/// `projects`, those that moved on the latest day first, by name within a day: his agents write in several at once, and an
/// order by the minute would be another one at every read. Each with the conversation of `conversations` it opens on.
pub fn lines<'a>(projects: &'a [Project], conversations: &'a [Conversation], waiting: &[Waiting]) -> Vec<Line<'a>> {
    let mut lines: Vec<Line> = projects
        .iter()
        .map(|project| Line { project, main: main(&project.id, conversations), waiting: waits(Some(&project.id), waiting) })
        .collect();
    lines.sort_by_key(|line| (std::cmp::Reverse(moved(line).map(|at| at.with_timezone(&Local).date_naive())), line.project.name.to_lowercase()));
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

/// The colour of someone's face: its hue (oklch, degrees), and whether it is the darker of the two it is drawn in.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Tint {
    pub hue: u16,
    pub dark: bool,
}

/// The hues a face takes: a step apart, none that reads as a warning or as another product's violet.
const HUES: [u16; 16] = [0, 17, 34, 51, 119, 136, 153, 170, 187, 204, 221, 238, 255, 272, 323, 340];

/// The hues of the colours an agent's own text may give it, by the names it says them in.
const CHOSEN: [(&str, u16); 8] = [("red", 27), ("orange", 52), ("yellow", 88), ("green", 148), ("cyan", 205), ("blue", 255), ("purple", 300), ("pink", 352)];

impl Tint {
    /// Of the colour `name`, where it is one an agent can be given.
    pub fn chosen(name: &str) -> Option<Self> {
        CHOSEN.iter().find(|(known, _)| *known == name).map(|(_, hue)| Self { hue: *hue, dark: false })
    }

    fn at(place: usize) -> Self {
        Self { hue: HUES[place % HUES.len()], dark: place % 2 == 1 }
    }

    /// Of someone known by `key` alone: the same one every time.
    pub fn of(key: &str) -> Self {
        Self { dark: false, ..Self::at(hash(key)) }
    }
}

fn hash(text: &str) -> usize {
    text.encode_utf16().fold(2_166_136_261u32, |hash, unit| (hash ^ u32::from(unit)).wrapping_mul(16_777_619)) as usize
}

/// The colours of his agents, told apart: those whose names start alike lie as far from each other as the hues allow, in
/// the first language they are named in, then in the others where trading places there helps. One whose own text (`prompts`)
/// gives it a colour takes that one.
pub fn tints(agents: &[Agent], prompts: &[Prompt]) -> HashMap<String, Tint> {
    let given: HashMap<&PromptKey, Tint> = prompts.iter().filter_map(|prompt| Some((&prompt.key, Tint::chosen(prompt.colour()?)?))).collect();
    let mut agents: Vec<(&Agent, Vec<&str>)> = agents.iter().map(|agent| (agent, [agent.name_fr.as_deref().unwrap_or_default(), &agent.name].into_iter().filter(|name| !name.is_empty()).collect())).collect();
    agents.sort_by_key(|(agent, _)| &agent.id);
    let initial = |one: usize, language: usize| {
        let names: &[&str] = &agents[one].1;
        names.get(language).or(names.first()).and_then(|name| name.trim().chars().next()).map(|letter| letter.to_uppercase().to_string()).unwrap_or_default()
    };
    let mut groups: Vec<(String, Vec<usize>)> = Vec::new();
    for one in 0..agents.len() {
        let letter = initial(one, 0);
        match groups.iter_mut().find(|(known, _)| *known == letter) {
            Some((_, group)) => group.push(one),
            None => groups.push((letter, vec![one])),
        }
    }
    let mut places = vec![0; agents.len()];
    for (letter, group) in &groups {
        let start = hash(letter) % HUES.len();
        for (at, one) in group.iter().enumerate() {
            places[*one] = (start + at * HUES.len() / group.len()) % HUES.len();
        }
    }
    let languages = agents.iter().map(|(_, names)| names.len()).max().unwrap_or(1);
    let close = |one: usize, places: &[usize]| {
        let near = |other: &usize| {
            let apart = places[one].abs_diff(places[*other]);
            apart.min(HUES.len() - apart) < 2 && places[one] % 2 == places[*other] % 2
        };
        (1..languages).map(|language| (0..places.len()).filter(|other| *other != one && initial(*other, language) == initial(one, language)).filter(near).count()).sum::<usize>()
    };
    for (_, group) in &groups {
        for (at, one) in group.iter().enumerate() {
            for other in &group[at + 1..] {
                let before = close(*one, &places) + close(*other, &places);
                places.swap(*one, *other);
                if close(*one, &places) + close(*other, &places) >= before {
                    places.swap(*one, *other);
                }
            }
        }
    }
    let names = |agent: &Agent| [Some(agent.id.clone()), agent.role_key.clone()].into_iter().flatten();
    agents.iter().zip(places).flat_map(|((agent, _), place)| {
        let tint = agent.prompt.as_ref().and_then(|prompt| given.get(&prompt.key)).copied().unwrap_or_else(|| Tint::at(place));
        names(agent).map(move |name| (name, tint))
    }).collect()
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
        // Several move on one day: by name. One moved later without its conversation: by its own word.
        let later: Project = serde_json::from_value(serde_json::json!({ "id": "empty", "name": "New", "last_activity_at": "2027-01-02T12:00:00Z" })).unwrap();
        let projects = [project("a", "Art"), project("b", "Shop"), later];
        assert_eq!(super::lines(&projects, &rows, &[]).iter().map(|line| line.project.id.as_str()).collect::<Vec<_>>(), ["empty", "a", "b"]);
        assert!(rows[1].is("before") && !rows[0].is("before"));
    }

    #[test]
    fn faces_are_told_apart_as_the_web_page_tells_them() {
        let named = [
            ("main", "Galaius", "Galaius"), ("a1", "App engineer", "Ingénieur d’app"), ("a2", "Research scientist", "Chercheur"), ("a3", "Backend engineer", "Ingénieur backend"),
            ("a4", "Tester", "Testeur"), ("a5", "Teacher", "Professeur"), ("a6", "Analyst", "Analyste"), ("a7", "Accountant", "Comptable"), ("a8", "Tax checker", "Contrôleur fiscal"),
            ("a9", "Researcher", "Chercheur web"), ("b1", "Rust engineer", "Conseiller Rust"),
        ];
        let agents: Vec<Agent> = named.iter().map(|(id, name, french)| serde_json::from_value(serde_json::json!({ "id": id, "name": name, "name_fr": french, "role_key": format!("role-{id}") })).unwrap()).collect();
        let tints = super::tints(&agents, &[]);
        for (id, hue, dark) in [("a1", 119, false), ("a3", 255, false), ("a2", 34, false), ("a7", 136, true), ("a8", 187, false), ("a9", 238, true), ("b1", 323, false), ("a4", 51, true), ("a5", 340, true), ("a6", 255, false), ("main", 153, false)] {
            assert_eq!((tints[id], tints[&format!("role-{id}")]), (Tint { hue, dark }, Tint { hue, dark }), "{id}");
        }
    }

    #[test]
    fn a_colour_its_own_text_gives_an_agent_is_its_colour() {
        let agent = |id: &str, slug: &str| serde_json::from_value(serde_json::json!({ "id": id, "name": id, "role_key": format!("role-{id}"), "prompt": { "key": { "namespace": "mine", "slug": slug }, "channel": "draft" } })).unwrap();
        let prompt = |slug: &str, content: &str| -> Prompt { serde_json::from_value(serde_json::json!({ "key": { "namespace": "mine", "slug": slug }, "content": content })).unwrap() };
        let agents: Vec<Agent> = vec![agent("one", "one"), agent("two", "two"), agent("three", "three")];
        let prompts = [prompt("one", "---\nname: one\ncolor: purple\n---\nWords."), prompt("two", "---\nname: two\n---\ncolor: red"), prompt("three", "---\ncolor: mauve\n---\n")];
        let (chosen, plain) = (tints(&agents, &prompts), tints(&agents, &[]));
        assert_eq!((chosen["one"], chosen["role-one"]), (Tint { hue: 300, dark: false }, Tint { hue: 300, dark: false }));
        assert_eq!((chosen["two"], chosen["three"]), (plain["two"], plain["three"]));
    }

    #[test]
    fn letters_are_told_apart() {
        let letters = letters([("1", "Atlas"), ("2", "North Shop"), ("3", "Atlantic"), ("4", "x"), ("5", "")]);
        assert_eq!(letters.values().map(String::as_str).collect::<Vec<_>>(), ["AT", "NS", "AL", "X", "·"]);
    }
}
