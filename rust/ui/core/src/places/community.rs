//! What others made and he may take: agents, abilities, prompts, tool connections and workflows, a page at a time.

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::client::encode;

/// How many he compares at once.
pub const COMPARED: usize = 3;

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Kind {
    Agent,
    Skill,
    Prompt,
    Mcp,
    Pipeline,
    #[default]
    #[serde(other)]
    Other,
}

impl Kind {
    pub const ALL: [Self; 5] = [Self::Agent, Self::Skill, Self::Prompt, Self::Mcp, Self::Pipeline];

    fn tag(self) -> &'static str {
        match self {
            Self::Agent => "agent",
            Self::Skill => "skill",
            Self::Prompt => "prompt",
            Self::Mcp => "mcp",
            Self::Pipeline => "pipeline",
            Self::Other => "",
        }
    }
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Sort {
    #[default]
    Popular,
    /// The ones that ran here and ended done.
    Tested,
    Recent,
}

impl Sort {
    pub const ALL: [Self; 3] = [Self::Popular, Self::Tested, Self::Recent];

    fn tag(self) -> &'static str {
        match self {
            Self::Popular => "popularity",
            Self::Tested => "track_record",
            Self::Recent => "recent",
        }
    }
}

/// What he asked for; the server pages it.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Asked {
    pub sought: String,
    pub kind: Option<Kind>,
    pub sort: Sort,
}

impl Asked {
    pub fn query(&self, from: usize) -> String {
        let sought = Some(self.sought.trim()).filter(|sought| !sought.is_empty()).map(|sought| format!("&q={}", encode(sought))).unwrap_or_default();
        let kind = self.kind.map(|kind| format!("&kind={}", kind.tag())).unwrap_or_default();
        let from = if from > 0 { format!("&offset={from}") } else { String::new() };
        format!("?sort={}{sought}{kind}{from}", self.sort.tag())
    }
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Source {
    #[serde(default)]
    pub url: Option<String>,
    #[serde(default)]
    pub path: Option<String>,
    #[serde(default)]
    pub commit: Option<String>,
    #[serde(default)]
    pub licence: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Popularity {
    #[serde(default)]
    pub stars: Option<u64>,
    #[serde(default)]
    pub forks: Option<u64>,
    #[serde(default)]
    pub downloads: Option<u64>,
    #[serde(default)]
    pub last_push: Option<DateTime<Utc>>,
    #[serde(default)]
    pub installs_here: u64,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Track {
    #[serde(default)]
    pub built_with: Vec<String>,
    #[serde(default)]
    pub runs_here: u64,
    #[serde(default)]
    pub success_rate: Option<f64>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Action {
    pub name: String,
    #[serde(default)]
    pub summary: String,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Checked {
    #[default]
    Unscreened,
    Safe,
    Refused,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
struct Screened {
    #[serde(default)]
    state: Checked,
    #[serde(default)]
    reason: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
struct Starts {
    #[serde(default)]
    runnable: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Entry {
    pub id: String,
    #[serde(default)]
    pub kind: Kind,
    pub name: String,
    #[serde(default)]
    summary: String,
    #[serde(default)]
    pub author: String,
    #[serde(default)]
    listed: bool,
    #[serde(default)]
    pub source: Source,
    #[serde(default)]
    pub popularity: Popularity,
    #[serde(default)]
    pub track_record: Track,
    #[serde(default)]
    pub actions: Vec<Action>,
    #[serde(default)]
    launch: Starts,
    #[serde(default)]
    screened: Screened,
    /// Its newest run here that ended done.
    #[serde(default)]
    proof: Option<Value>,
}

/// What he may do with an entry from here.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Can {
    Start,
    /// A prompt: a copy of it is his.
    Copy,
    /// The safety check refused it, and why.
    Refused(String),
    /// Its files are not read yet.
    Unread,
    /// It waits for its safety check.
    Unchecked,
    /// Its source says how to run it.
    NotHere,
}

impl Entry {
    pub fn can(&self) -> Can {
        match (self.launch.runnable, self.screened.state, self.kind) {
            (true, ..) => Can::Start,
            (_, Checked::Refused, _) => Can::Refused(self.screened.reason.clone().unwrap_or_default().trim().to_owned()),
            (_, _, Kind::Prompt) => Can::Copy,
            (_, _, Kind::Mcp | Kind::Pipeline | Kind::Other) => Can::NotHere,
            _ if self.listed => Can::Unread,
            _ => Can::Unchecked,
        }
    }

    pub fn safe(&self) -> bool {
        self.screened.state == Checked::Safe
    }

    /// Whether it ran here for real.
    pub fn proven(&self) -> bool {
        self.proof.is_some()
    }

    /// What it says it does; the server cuts it at 120 letters, in the middle of a word.
    pub fn says(&self) -> String {
        let said = self.summary.trim();
        if said.chars().count() >= 118 && !said.ends_with(['.', '!', '?', '…']) { format!("{said}…") } else { said.to_owned() }
    }

    /// The task a start hands over: the action he chose, else what it says it does.
    pub fn task(&self, action: Option<&Action>) -> String {
        match action {
            Some(action) if action.summary.trim().is_empty() => format!("{} — {}", self.name, action.name),
            Some(action) => format!("{} — {}: {}", self.name, action.name, action.summary.trim()),
            None => format!("{}: {}", self.name, self.summary.trim()),
        }
    }

    pub fn start(&self, run: &str, machine: Option<&str>, action: Option<&Action>) -> Value {
        json!({ "conversation_id": run, "machine_id": machine, "task": self.task(action) })
    }

    /// What tells two apart: how many stars, how recent, how many built with it, its runs here, how many of them ended done.
    pub fn measures(&self) -> [Option<f64>; 5] {
        let push = self.popularity.last_push.map(|at| at.timestamp() as f64);
        let runs = self.track_record.runs_here;
        [self.popularity.stars.or(self.popularity.downloads).map(|count| count as f64), push, Some(self.track_record.built_with.len() as f64), Some(runs as f64), self.track_record.success_rate.filter(|_| runs > 0)]
    }
}

/// Which of `entries` leads each measure: none where nobody has any.
pub fn leaders(entries: &[&Entry]) -> [Vec<usize>; 5] {
    let all: Vec<_> = entries.iter().map(|entry| entry.measures()).collect();
    std::array::from_fn(|axis| {
        let best = all.iter().filter_map(|one| one[axis]).fold(0.0, f64::max);
        all.iter().enumerate().filter(|(_, one)| best > 0.0 && one[axis] == Some(best)).map(|(at, _)| at).collect()
    })
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct SourceFile {
    pub path: String,
    #[serde(default)]
    pub text: String,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Detail {
    pub entry: Entry,
    #[serde(default)]
    pub files: Vec<SourceFile>,
}

/// The conversation an entry was started in.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Began {
    pub conversation_id: String,
}

/// How old what is listed is, and how many wait for their safety check.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Index {
    #[serde(default)]
    last: Option<Refresh>,
    #[serde(default)]
    pub stale: bool,
    #[serde(default)]
    pub entries: u64,
    #[serde(default)]
    screening: Option<Screening>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
struct Refresh {
    #[serde(default)]
    ended_at: Option<DateTime<Utc>>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
struct Screening {
    #[serde(default)]
    pending: u64,
}

impl Index {
    pub fn refreshed(&self) -> Option<DateTime<Utc>> {
        self.last.as_ref().and_then(|last| last.ended_at)
    }

    pub fn waiting(&self) -> u64 {
        self.screening.as_ref().map(|one| one.pending).unwrap_or_default()
    }
}

/// A prompt of his that is public.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Published {
    pub id: String,
    pub namespace: String,
    pub slug: String,
    pub digest: String,
    pub published_at: DateTime<Utc>,
    #[serde(default)]
    pub copies_total: u64,
}

/// What makes a prompt public: the words shown to him, by their digest.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Publish {
    pub digest: String,
    pub title: String,
    pub summary: String,
    pub tags: Vec<String>,
}

/// A count in a few letters (« 41.2k »).
pub fn compact(count: u64, french: bool) -> String {
    let (by, unit) = match count {
        1_000_000.. => (1e6, "M"),
        1_000.. => (1e3, "k"),
        _ => return count.to_string(),
    };
    let part = count as f64 / by;
    let said = if part >= 100.0 { format!("{part:.0}") } else { format!("{part:.1}") };
    let said = said.strip_suffix(".0").unwrap_or(&said);
    format!("{}{unit}", if french { said.replace('.', ",") } else { said.to_owned() })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entry(more: Value) -> Entry {
        let mut all = json!({ "id": "e", "name": "One", "kind": "skill", "summary": "It does." });
        for (field, value) in more.as_object().unwrap() {
            all[field] = value.clone();
        }
        serde_json::from_value(all).unwrap()
    }

    #[test]
    fn a_question_says_only_what_he_chose() {
        assert_eq!(Asked::default().query(0), "?sort=popularity");
        assert_eq!(Asked { sought: " a b ".into(), kind: Some(Kind::Mcp), sort: Sort::Recent }.query(24), "?sort=recent&q=a+b&kind=mcp&offset=24");
    }

    #[test]
    fn what_he_can_do_with_each_is_said() {
        let runs = json!({ "launch": { "runnable": true }, "screened": { "state": "safe" } });
        assert_eq!(entry(runs).can(), Can::Start);
        assert_eq!(entry(json!({ "kind": "prompt" })).can(), Can::Copy);
        assert_eq!(entry(json!({ "kind": "prompt", "screened": { "state": "refused", "reason": " it steals " } })).can(), Can::Refused("it steals".into()));
        assert_eq!([entry(json!({ "listed": true })).can(), entry(json!({})).can(), entry(json!({ "kind": "mcp" })).can(), entry(json!({ "kind": "later" })).can()], [Can::Unread, Can::Unchecked, Can::NotHere, Can::NotHere]);
    }

    #[test]
    fn a_start_hands_over_what_he_chose() {
        let (one, action) = (entry(json!({})), Action { name: "Read".into(), summary: " all of it ".into() });
        assert_eq!([one.task(None), one.task(Some(&action)), one.task(Some(&Action { name: "Read".into(), ..Action::default() }))], ["One: It does.", "One — Read: all of it", "One — Read"]);
        assert_eq!(entry(json!({ "summary": "x".repeat(120) })).says(), format!("{}…", "x".repeat(120)));
    }

    #[test]
    fn nobody_leads_where_nobody_has_any() {
        let (one, two) = (entry(json!({ "popularity": { "stars": 3 } })), entry(json!({ "popularity": { "stars": 9 }, "track_record": { "success_rate": 1.0 } })));
        assert_eq!(leaders(&[&one, &two]), [vec![1], vec![], vec![], vec![], vec![]]);
        assert_eq!(leaders(&[&two, &two])[0], [0, 1]);
    }

    #[test]
    fn a_count_takes_a_few_letters() {
        assert_eq!([compact(7, false), compact(1000, false), compact(41_234, true), compact(113_540, false), compact(20_831_295, false)], ["7", "1k", "41,2k", "114k", "20.8M"]);
    }
}
