//! His library, as the server holds it: the prompts he may read, a page at a time, and his agents with what each carries.

use std::collections::HashMap;

use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};

use crate::client::encode;
use crate::graph::points_at;
use crate::teams;
use crate::words::Language;

/// The prompts asked for at once.
const PAGE: usize = 50;

/// Whose a prompt is.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Source {
    Official,
    Mine,
    Company,
    Community,
}

impl Source {
    fn tag(self) -> &'static str {
        match self {
            Self::Official => "official",
            Self::Mine => "mine",
            Self::Company => "company",
            Self::Community => "community",
        }
    }
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Sort {
    #[default]
    Popular,
    Recent,
    Name,
    Size,
}

impl Sort {
    pub const ALL: [Self; 4] = [Self::Popular, Self::Recent, Self::Name, Self::Size];

    fn tag(self) -> &'static str {
        match self {
            Self::Popular => "popular",
            Self::Recent => "recent",
            Self::Name => "name",
            Self::Size => "size",
        }
    }
}

/// What he asked the list for.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Asked {
    pub sought: String,
    pub sources: Vec<Source>,
    pub sort: Sort,
}

impl Asked {
    /// Its address's question: what narrows the list, then where the page starts.
    pub fn query(&self, after: Option<&str>) -> String {
        let sought = Some(self.sought.trim()).filter(|sought| !sought.is_empty()).map(|sought| format!("q={}", encode(sought)));
        let sources = self.sources.iter().map(|source| format!("source={}", source.tag()));
        let rest = [format!("sort={}", self.sort.tag()), format!("limit={PAGE}")];
        sought.into_iter().chain(sources).chain(rest).chain(after.map(|after| format!("cursor={}", encode(after)))).collect::<Vec<_>>().join("&")
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Hash, Deserialize)]
pub struct PromptKey {
    pub namespace: String,
    pub slug: String,
}

impl PromptKey {
    /// As an address says it.
    pub fn said(&self) -> String {
        format!("{}/{}", self.namespace, self.slug)
    }

    pub fn of(said: &str) -> Option<Self> {
        said.split_once('/').map(|(namespace, slug)| Self { namespace: namespace.into(), slug: slug.into() })
    }

    /// `name` as a person says it; one that only a program would write gives its short name's words instead.
    pub fn called(&self, name: &str) -> String {
        let name = name.trim();
        let word = |letter: char| letter.is_ascii_lowercase() || letter.is_ascii_digit();
        if !name.is_empty() && !name.split(['-', '_', '.']).all(|part| !part.is_empty() && part.chars().all(word)) {
            return name.to_owned();
        }
        let words = self.slug.split(['-', '_']).filter(|part| !part.is_empty()).collect::<Vec<_>>().join(" ");
        let mut letters = words.chars();
        letters.next().map_or_else(|| self.namespace.clone(), |first| first.to_uppercase().chain(letters).collect())
    }

    pub fn address(&self) -> String {
        format!("#prompts?prompt={}", encode(&self.said()))
    }
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Item {
    pub id: String,
    pub source: Source,
    pub name: String,
    #[serde(default)]
    pub line: String,
    #[serde(default)]
    pub tokens: u64,
    #[serde(default)]
    pub used_by: Vec<String>,
    #[serde(default)]
    pub key: Option<PromptKey>,
    #[serde(default)]
    pub community_id: Option<String>,
}

impl Item {
    /// The page it is read on.
    pub fn address(&self) -> Option<String> {
        match (&self.key, &self.community_id) {
            (Some(key), None) => Some(key.address()),
            (_, Some(id)) => Some(format!("#prompts?open=community:{}", encode(id))),
            (None, None) => None,
        }
    }
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
struct Facets {
    #[serde(default)]
    source: HashMap<Source, usize>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Page {
    #[serde(default)]
    pub items: Vec<Item>,
    #[serde(default)]
    pub next: Option<String>,
    #[serde(default)]
    pub total: usize,
    #[serde(default)]
    facets: Facets,
}

impl Page {
    /// How many the question finds of `source`.
    pub fn of(&self, source: Source) -> usize {
        self.facets.source.get(&source).copied().unwrap_or_default()
    }
}

/// A prompt with its words.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Prompt {
    pub key: PromptKey,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    content: String,
    /// Which words these are.
    #[serde(default)]
    pub digest: String,
    #[serde(default)]
    revision: String,
    /// What else the server says of it, kept for the next time it is written.
    #[serde(flatten)]
    rest: Map<String, Value>,
}

impl Prompt {
    /// What is written at its head for the programs that read it, then its words.
    fn parts(&self) -> (&str, &str) {
        let end = self.content.strip_prefix("---\n").and_then(|rest| rest.find("\n---\n")).map_or(0, |end| end + 9);
        let start = end + self.content[end..].len() - self.content[end..].trim_start().len();
        self.content.split_at(start)
    }

    pub fn body(&self) -> &str {
        self.parts().1
    }

    /// What it is for, as its head says it to the agents that choose by it.
    pub fn says(&self) -> String {
        let line = self.parts().0.lines().find_map(|line| line.strip_prefix("description:")).unwrap_or_default().trim().trim_matches(['"', '\'']);
        let when = line.get(..8).filter(|start| start.eq_ignore_ascii_case("use when")).map_or(line, |_| line[8..].trim_start().trim_start_matches(':').trim_start());
        when.to_owned()
    }

    /// What is sent to give it `body` for its words: its head stays, and it says which words it was made from.
    pub fn rewritten(&self, body: &str) -> Value {
        let (head, was) = self.parts();
        let content = format!("{head}{}{}", body.trim(), if was.ends_with('\n') { "\n" } else { "" });
        let digest: String = Sha256::digest(&content).iter().map(|byte| format!("{byte:02x}")).collect();
        let mut sent = self.rest.clone();
        for (field, value) in [("key", json!({ "namespace": self.key.namespace, "slug": self.key.slug })), ("name", json!(self.name)), ("revision", json!(self.revision)), ("parent_digest", json!(self.digest)), ("content", json!(content)), ("digest", json!(digest))] {
            sent.insert(field.into(), value);
        }
        sent.into()
    }

    /// How an agent points at it.
    pub fn reference(&self) -> Value {
        points_at(&self.key, &self.digest, &self.revision)
    }
}

impl Prompt {
    /// The colour its head gives the agent that carries it (`color: red`).
    pub fn colour(&self) -> Option<&str> {
        let head = self.content.trim_start().strip_prefix("---")?.split("\n---").next()?;
        let said = head.lines().find_map(|line| line.strip_prefix("color:"))?;
        Some(said.trim().trim_matches(['"', '\''])).filter(|colour| !colour.is_empty())
    }
}

/// An agent of his.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Agent {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub name_fr: Option<String>,
    #[serde(default)]
    pub role_key: Option<String>,
    #[serde(default)]
    pub description: Option<String>,
    #[serde(default)]
    pub summary: Option<String>,
    #[serde(default)]
    pub summary_fr: Option<String>,
    #[serde(default)]
    pub reports_to: Option<String>,
    /// The text that says what it is.
    #[serde(default)]
    pub prompt: Option<OwnText>,
}

/// Where an agent's own text is.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct OwnText {
    pub key: PromptKey,
}

impl Agent {
    pub fn called(&self, language: Language) -> String {
        teams::called(&self.name, self.name_fr.as_deref(), self.role_key.as_deref(), language)
    }

    pub fn main(&self) -> bool {
        self.role_key.as_deref() == Some(teams::MAIN)
    }

    /// Made only to prove something works: a search and its address still find it.
    pub fn trial(&self) -> bool {
        let name = self.name.trim().to_lowercase();
        ["live proof", "delete me", "zz"].iter().any(|start| name.strip_prefix(start).is_some_and(|rest| !rest.starts_with(|next: char| next.is_alphanumeric())))
    }

    /// What it does: the line written for it, else what its description says.
    pub fn says(&self, language: Language) -> String {
        let french = self.summary_fr.as_deref().filter(|line| language == Language::French && !line.trim().is_empty());
        let written = french.or(self.summary.as_deref()).unwrap_or_default().split_whitespace().collect::<Vec<_>>().join(" ");
        if written.is_empty() { teams::purpose(self.description.as_deref().unwrap_or_default()) } else { written }
    }
}

/// One text an agent carries.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Carried {
    pub slot: String,
    #[serde(default)]
    pub key: Option<PromptKey>,
    pub name: String,
    pub tokens: u64,
    /// Why no run can use it.
    #[serde(default)]
    pub reason: Option<String>,
}

/// What an agent is sent before anything he says, in one program.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Sent {
    pub runtime: String,
    pub always_tokens: u64,
    /// The pieces nobody can count: the total is higher by them.
    #[serde(default, rename = "unsized")]
    pub left_out: usize,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Size {
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub parts: Vec<Carried>,
    #[serde(default)]
    pub on_demand: Vec<Carried>,
    #[serde(default)]
    pub runtimes: Vec<Sent>,
}

/// An agent written for a job, ready to be added.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Ready {
    pub role_key: String,
    /// The one he already has.
    #[serde(default)]
    pub agent_id: Option<String>,
    #[serde(default)]
    name: String,
    #[serde(default)]
    name_fr: String,
    #[serde(default)]
    summary: String,
    #[serde(default)]
    summary_fr: String,
}

fn told<'a>(english: &'a str, french: &'a str, language: Language) -> &'a str {
    if language == Language::French && !french.is_empty() { french } else { english }
}

impl Ready {
    pub fn name(&self, language: Language) -> &str {
        Some(told(&self.name, &self.name_fr, language)).filter(|name| !name.is_empty()).unwrap_or(&self.role_key)
    }

    pub fn says(&self, language: Language) -> &str {
        told(&self.summary, &self.summary_fr, language)
    }
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Job {
    #[serde(default)]
    name: String,
    #[serde(default)]
    name_fr: String,
    #[serde(default)]
    agents: Vec<Ready>,
}

impl Job {
    pub fn name(&self, language: Language) -> &str {
        told(&self.name, &self.name_fr, language)
    }
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Jobs {
    #[serde(default)]
    jobs: Vec<Job>,
    #[serde(default)]
    installable: Option<bool>,
}

impl Jobs {
    /// Each ready-made agent once, with the first job it is written for; where none can be added, those he has.
    pub fn offered(&self) -> Vec<(&Job, &Ready)> {
        let mut roles = std::collections::HashSet::new();
        let all = self.jobs.iter().flat_map(|job| job.agents.iter().map(move |one| (job, one)));
        all.filter(|(_, one)| self.installable != Some(false) || one.agent_id.is_some()).filter(|(_, one)| roles.insert(one.role_key.as_str())).collect()
    }
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Installed {
    #[serde(default)]
    pub installed: Vec<Added>,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Added {
    pub agent_id: String,
}

/// A number of tokens as he reads it: « ≈ 12,400 », an estimate from a thousand on.
pub fn tokens(count: u64, language: Language) -> String {
    let count = if count < 1000 { count } else { (count + 50) / 100 * 100 };
    let digits = count.to_string();
    let mark = match language {
        Language::French => '\u{202f}',
        Language::English => ',',
    };
    let parted: String = digits.chars().enumerate().flat_map(|(at, digit)| (at > 0 && (digits.len() - at) % 3 == 0).then_some(mark).into_iter().chain([digit])).collect();
    format!("≈ {parted}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_prompt_is_called_in_words() {
        let called = |slug: &str, name| PromptKey { namespace: "p".into(), slug: slug.into() }.called(name);
        assert_eq!([called("user-profile_core", "user-profile-core"), called("mail", "Mail in his name"), called("ui", ""), called("", ""), called("écrit", "a.b")], ["User profile core", "Mail in his name", "Ui", "p", "Écrit"]);
    }

    #[test]
    fn new_words_keep_a_prompts_head_and_all_the_server_said_of_it() {
        let of = |content: &str| -> Prompt { serde_json::from_value(json!({ "key": { "namespace": "n", "slug": "s" }, "name": "N", "digest": "d", "revision": "r", "content": content, "later": [1] })).unwrap() };
        let headed = of("---\nname: x\ndescription: \"Use when: a mail is long\"\n---\n\n# Title\nwords\n");
        assert_eq!((headed.body(), headed.says().as_str()), ("# Title\nwords\n", "a mail is long"));
        let sent = headed.rewritten("  new  ");
        assert_eq!(sent["content"], "---\nname: x\ndescription: \"Use when: a mail is long\"\n---\n\nnew\n");
        assert_eq!((&sent["parent_digest"], &sent["later"], &sent["key"]["slug"]), (&json!("d"), &json!([1]), &json!("s")));
        // The digest of « abc », as every program computes it.
        assert_eq!(of("x").rewritten("abc")["digest"], "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
        assert_eq!([of("# Title\n---\nrest").body(), of("---\nopen").body(), of("").body()], ["# Title\n---\nrest", "---\nopen", ""]);
        assert_eq!([of("").says(), of("---\ndescription: é\n---\nx").says()], ["", "é"]);
    }
}
