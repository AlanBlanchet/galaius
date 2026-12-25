//! His teams of agents and who works on each project, as the server says them. The server decides what an agent may use: here
//! is only what it said, and what a press sends back.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::lists::Named;
use crate::words::{spoken, Language};

/// The role every conversation starts with: it stands in every team by itself.
pub const MAIN: &str = "main";
/// The role that runs the company's workflows, stored under the main agent's name.
const WORKFLOWS: &str = "galaius";
const NAME: &str = "Galaius";
/// What the main agent was called before: a stored name with one of these is no name he gave.
const FORMER: [&str; 4] = ["Coordinator", "Coordinateur", "Main thread", "session coordinator"];

/// An agent as every place names it: its role decides, then the name it was stored with.
pub fn called(name: &str, name_fr: Option<&str>, role: Option<&str>, language: Language) -> String {
    let stored = name_fr.map(str::trim).filter(|name| language == Language::French && !name.is_empty()).unwrap_or(name.trim());
    let former = FORMER.iter().any(|former| stored.contains(former));
    match role {
        Some(MAIN) if stored.is_empty() || stored == MAIN || former => NAME.into(),
        Some(WORKFLOWS) if stored == NAME => match language {
            Language::French => "Lanceur de workflows".into(),
            Language::English => "Workflow runner".into(),
        },
        // Named by its role alone.
        Some(role) if stored == role => spoken(role),
        _ if stored.contains("Main thread") || stored.contains("session coordinator") => NAME.into(),
        _ => stored.to_owned(),
    }
}

/// The sentences of a description, without the point of an abbreviation ending one, and whether the first is what sends work
/// to the agent (« Use when: … »).
fn sentences(description: &str) -> (Vec<String>, bool) {
    let (mut all, mut words) = (Vec::new(), String::new());
    for word in description.split_whitespace() {
        if !words.is_empty() {
            words.push(' ');
        }
        words.push_str(word);
        let shorthand = ["e.g.", "i.e.", "etc.", "vs."].iter().any(|short| word.to_lowercase().trim_start_matches('(').starts_with(short));
        if word.ends_with(['.', '!', '?']) && !shorthand {
            all.push(std::mem::take(&mut words));
        }
    }
    all.extend((!words.is_empty()).then_some(words));
    let routed = all.first().is_some_and(|first| first.to_lowercase().starts_with(WHEN));
    (all, routed)
}

const WHEN: &str = "use when";

fn unrouted(sentence: &str) -> &str {
    sentence.get(WHEN.len()..).unwrap_or_default().trim_start().trim_start_matches(':').trim_start()
}

fn capital(words: &str) -> String {
    let mut letters = words.chars();
    letters.next().map(|first| first.to_uppercase().chain(letters).collect()).unwrap_or_default()
}

/// What an agent does, from its description: the sentences after the one that sends work to it.
pub fn purpose(description: &str) -> String {
    let (all, routed) = sentences(description);
    match (all.as_slice(), routed) {
        ([first], true) => capital(unrouted(first)),
        ([_, rest @ ..], true) => capital(&rest.join(" ")),
        _ => all.join(" "),
    }
}

/// Words kept in capitals: they are the letters of a name.
const LETTERS: [&str; 41] = [
    "API", "APIS", "MCP", "FFI", "ASR", "TTS", "VAD", "ETL", "CLI", "SDK", "GPU", "CPU", "SIMD", "CUDA", "LLM", "PII", "RGPD", "GDPR", "SSH", "HTTP", "URL", "JSON", "SQL", "AWS", "OCR", "IMAP", "SMTP", "STRIDE", "OWASP", "README", "SKU", "ISIN", "WER", "UI", "UX", "CV",
    "ML", "AI", "IA", "EU", "CI",
];

/// The one line a list says of an agent: when it is asked.
pub fn plain_line(description: &str) -> String {
    let (all, routed) = sentences(description);
    let Some(first) = all.first() else { return String::new() };
    let first = if routed { unrouted(first) } else { first };
    let first = [" — ", " – ", "; "].iter().fold(first, |line, end| line.split(end).next().unwrap_or(line));
    let mut line = String::new();
    let mut depth = 0;
    for letter in first.chars() {
        match letter {
            '(' => {
                depth += 1;
                line.truncate(line.trim_end().len());
            }
            ')' if depth > 0 => depth -= 1,
            _ if depth == 0 => line.push(letter),
            _ => {}
        }
    }
    let line = line.trim_end_matches(['.', '!', '?', ':', ',', ' ']).trim().split(' ').map(|word| if word.len() > 2 && word.chars().all(|letter| letter.is_ascii_uppercase()) && !LETTERS.contains(&word) { word.to_lowercase() } else { word.to_owned() }).collect::<Vec<_>>().join(" ");
    match line.is_empty() {
        true => String::new(),
        false if routed => format!("When {line}."),
        false => format!("{}.", capital(&line)),
    }
}

/// How far an agent may go with one kind of action, the loosest first.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Level {
    Allowed,
    /// It asks him.
    Tap,
    Off,
}

pub type Levels = BTreeMap<String, Level>;

/// One kind of action, and the levels nothing above refuses.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct ActionRow {
    pub kind: String,
    pub label: String,
    #[serde(default)]
    pub label_fr: String,
    pub level: Level,
    #[serde(default)]
    pub choices: Vec<Level>,
}

impl ActionRow {
    pub fn name(&self, language: Language) -> &str {
        if language == Language::French && !self.label_fr.is_empty() { &self.label_fr } else { &self.label }
    }
}

/// The levels to save once `change` is made: those stricter than the loosest choice left, which is what stands above.
pub fn levels_once(rows: &[ActionRow], change: Option<(&str, Level)>) -> Levels {
    let now = |row: &ActionRow| change.filter(|(kind, _)| *kind == row.kind).map_or(row.level, |(_, level)| level);
    rows.iter().filter(|row| row.choices.len() > 1 && Some(now(row)) != row.choices.iter().min().copied()).map(|row| (row.kind.clone(), now(row))).collect()
}

/// Off, with no choice left: something above turned it off.
pub fn off_above(row: &ActionRow) -> bool {
    row.level == Level::Off && row.choices.len() < 2
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Member {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub main: bool,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Tool {
    pub id: String,
    pub service: String,
    pub name: String,
    #[serde(default)]
    pub account: Option<String>,
    #[serde(default)]
    pub connected: bool,
    /// It opens folder by folder.
    #[serde(default)]
    pub folders: bool,
}

/// What an agent of a team may do with a connector.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Answer {
    #[serde(default)]
    pub agent: String,
    #[serde(default)]
    pub connector: String,
    pub used: bool,
    #[serde(default)]
    pub levels: Levels,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Team {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub agents: Vec<Member>,
    #[serde(default)]
    pub connectors: Vec<Tool>,
    #[serde(default)]
    pub answers: Vec<Answer>,
    #[serde(default)]
    pub projects: Vec<Named>,
}

impl Team {
    /// What was said of an agent and a connector; nothing said, every agent but the main one uses it.
    pub fn answer(&self, agent: &str, connector: &str) -> Answer {
        let said = self.answers.iter().find(|one| one.agent == agent && one.connector == connector).cloned();
        said.unwrap_or_else(|| Answer { used: self.agents.iter().any(|one| one.id == agent && !one.main), ..Answer::default() })
    }

    pub fn has(&self, connector: &str) -> bool {
        self.connectors.iter().any(|one| one.id == connector)
    }

    pub fn works_on(&self, project: &str) -> bool {
        self.projects.iter().any(|one| one.id == project)
    }
}

/// What an agent may use somewhere.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Uses {
    pub id: String,
    #[serde(default)]
    pub connectors: Vec<Tool>,
}

/// A project whose agents can be saved as a team.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Start {
    pub project: Named,
    #[serde(default)]
    pub agents: Vec<Named>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Listed {
    #[serde(default)]
    pub teams: Vec<Team>,
    #[serde(default)]
    pub agents: Vec<Uses>,
    #[serde(default)]
    pub starts: Vec<Start>,
}

/// A connector on a project: where it reaches, and what may be done there.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Reach {
    #[serde(flatten)]
    pub tool: Tool,
    #[serde(default)]
    pub in_team: bool,
    #[serde(default)]
    pub folder: Option<Named>,
    /// All of it is open there.
    #[serde(default)]
    pub whole: bool,
    /// Where it reaches is said.
    #[serde(default)]
    pub chosen: bool,
    #[serde(default)]
    pub kinds: Vec<ActionRow>,
}

impl std::ops::Deref for Reach {
    type Target = Tool;

    fn deref(&self) -> &Tool {
        &self.tool
    }
}

/// What an agent holds of a connector on a project.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Held {
    pub connector: String,
    #[serde(default)]
    pub used: bool,
    #[serde(default)]
    pub reaches: bool,
    #[serde(default)]
    pub why: Option<String>,
    #[serde(default)]
    pub folder: Option<Named>,
    #[serde(default)]
    pub kinds: Option<Vec<ActionRow>>,
}

impl Held {
    pub fn of<'a>(uses: &'a [Held], connector: &str) -> Option<&'a Held> {
        uses.iter().find(|one| one.connector == connector)
    }
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Worker {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub main: bool,
    /// What brings it there: `main`, `team` or `project`.
    #[serde(default)]
    pub from: String,
    #[serde(default)]
    pub uses: Vec<Held>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Everyone {
    #[serde(default)]
    pub uses: Vec<Held>,
}

/// Who works on a project, and what each may use there.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Here {
    pub project: Named,
    #[serde(default)]
    pub team: Option<Named>,
    #[serde(default)]
    pub connectors: Vec<Reach>,
    #[serde(default)]
    pub agents: Vec<Worker>,
    #[serde(default)]
    pub all_agents: Option<Everyone>,
}

impl Here {
    fn everyone(&self) -> impl Iterator<Item = &[Held]> {
        self.agents.iter().map(|agent| agent.uses.as_slice()).chain(self.all_agents.iter().map(|all| all.uses.as_slice()))
    }

    /// The team's connectors, and those an agent uses by itself.
    pub fn in_play(&self) -> Vec<&Reach> {
        self.connectors.iter().filter(|one| one.in_team || self.everyone().any(|uses| Held::of(uses, &one.id).is_some_and(|held| held.used))).collect()
    }

    /// All of `one` is open there: he said so, or gave it to an agent before a folder could be chosen.
    pub fn whole(&self, one: &Reach) -> bool {
        one.whole || (one.folder.is_none() && self.everyone().any(|uses| Held::of(uses, &one.id).is_some_and(|held| held.reaches && held.folder.is_none())))
    }

    /// Somebody works there besides the main agent every project has.
    pub fn staffed(&self) -> bool {
        self.team.is_some() || self.all_agents.is_some() || self.agents.iter().any(|agent| !agent.main || agent.uses.iter().any(|held| held.used))
    }
}

/// What a press did, and how things stand after it.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Changed {
    #[serde(default)]
    pub undo: Option<String>,
    #[serde(default)]
    pub reached: Vec<Named>,
    #[serde(default)]
    pub replaced: Option<Named>,
    #[serde(default)]
    pub teams: Vec<Team>,
    #[serde(default)]
    pub project: Option<Here>,
}

/// `name`, or « name 2 » where another team has it.
pub fn free_name(name: &str, taken: &[&str]) -> String {
    let held = |tried: &str| taken.iter().any(|one| one.trim().to_lowercase() == tried.to_lowercase());
    (1..).map(|at| if at == 1 { name.to_owned() } else { format!("{name} {at}") }).find(|tried| !held(tried)).unwrap_or_default()
}

/// The projects a change reached: their names, beyond three how many.
pub fn places_said(names: &[&str], language: Language) -> String {
    let (and, projects) = match language {
        Language::French => ("et", "projets"),
        Language::English => ("and", "projects"),
    };
    match names {
        [] => String::new(),
        [one] => (*one).to_owned(),
        [first @ .., last] if names.len() <= 3 => format!("{} {and} {last}", first.join(", ")),
        _ => format!("{} {projects}", names.len()),
    }
}

/// A connector he may give agent by agent, and what may be done with it.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Givable {
    #[serde(flatten)]
    pub tool: Tool,
    #[serde(default)]
    pub needs_grant: bool,
    #[serde(default)]
    pub kinds: Vec<ActionRow>,
}

impl Givable {
    /// Its kinds of action as `levels` leaves them: never looser than the connector itself.
    pub fn within(&self, levels: &Levels) -> Vec<ActionRow> {
        let row = |row: &ActionRow| ActionRow {
            level: levels.get(&row.kind).copied().unwrap_or(row.level).max(row.level),
            choices: row.choices.iter().copied().filter(|level| *level >= row.level).collect(),
            ..row.clone()
        };
        self.kinds.iter().map(row).collect()
    }
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Givables {
    #[serde(default)]
    connectors: Vec<Givable>,
}

impl Givables {
    /// The ones a team can open: connected, and given agent by agent.
    pub fn ready(self) -> Vec<Givable> {
        self.connectors.into_iter().filter(|one| one.tool.connected && one.needs_grant).collect()
    }
}

/// A folder of a connector, as its provider names it.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Node {
    pub id: String,
    pub name: String,
    /// It holds others.
    #[serde(default)]
    pub container: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Nodes {
    #[serde(default)]
    pub items: Vec<Node>,
}

/// The one folder named like a project, when there is exactly one.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Like {
    #[serde(default)]
    pub folder: Option<Named>,
}
