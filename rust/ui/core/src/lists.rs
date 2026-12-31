//! The lists the server keeps for him (what waits on him, his projects, his connectors): each a row type that says where
//! its list is read (`Listed`). One question asks for any of them (`All`), so a new list is a struct and four lines.

use std::marker::PhantomData;

use chrono::{DateTime, Utc};
use serde::de::DeserializeOwned;
use serde::Serialize;

use crate::client::{decode, encode, said_of, Ask, Body, Error, Server};
use crate::file::{ending, Shown};
use crate::places::reach::Standing;
use crate::platform::Reply;
use crate::read::Read;

/// A thing the server lists whole.
pub trait Listed: Clone + PartialEq + 'static {
    /// The answer that holds the rows.
    type Page: DeserializeOwned + Send + Into<Vec<Self>> + 'static;
    /// Its address under the workspace's.
    const PATH: &'static str;

    fn id(&self) -> &str;

    /// Whether it waits on him: what a screen's badge counts.
    fn waits(&self) -> bool {
        false
    }
}

/// Every `T` of a workspace.
pub struct All<T> {
    workspace: String,
    of: PhantomData<T>,
}

impl<T> All<T> {
    pub fn of(workspace: &str) -> Self {
        Self { workspace: workspace.to_owned(), of: PhantomData }
    }
}

impl<T: Listed> Ask for All<T> {
    type Answer = T::Page;

    fn path(&self) -> String {
        format!("/workspaces/{}/{}", encode(&self.workspace), T::PATH)
    }

    fn keeps(&self) -> bool {
        true
    }
}

/// An answer that names its rows' field, as the rows.
macro_rules! page {
    ($page:ident { $field:ident } of $row:ty) => {
        #[derive(Debug, Clone, Read)]
        pub struct $page {
            pub $field: Vec<$row>,
        }

        impl From<$page> for Vec<$row> {
            fn from(page: $page) -> Self {
                page.$field
            }
        }
    };
}

/// Something with an id and a name, as an answer points at it.
#[derive(Debug, Clone, PartialEq, Eq, Read)]
pub struct Named {
    pub id: String,
    pub name: String,
}

/// One ready answer of an item.
#[derive(Debug, Clone, PartialEq, Eq, Read)]
pub struct Choice {
    pub key: String,
    pub label: String,
    /// What taking it does, as its agent wrote it.
    #[serde(default)]
    pub detail: String,
}

/// A file an item comes with, and the address it is read at.
#[derive(Debug, Clone, PartialEq, Eq, Read)]
pub struct Joined {
    pub name: String,
    pub url: String,
    #[serde(default)]
    pub size: Option<u64>,
}

impl Joined {
    /// The file a link of `server`'s leads to, where its address ends on the name of one that is shown. A page is no file.
    fn linked(link: &str, server: &Server) -> Option<Self> {
        let place = link.strip_prefix(server.origin()).unwrap_or(link);
        let path = place.split('?').next()?;
        let name = said_of(place, "name").unwrap_or_else(|| decode(path.rsplit('/').next().unwrap_or_default()));
        let ending = ending(&name);
        let file = place.starts_with('/') && !place.starts_with("//") && !place.contains('#') && (1..=5).contains(&ending.len()) && ending.chars().all(|letter| letter.is_ascii_alphanumeric());
        (file && Shown::of(&name).anywhere()).then(|| Self { name, url: place.to_owned(), size: None })
    }
}

/// Where an item stands in its conversation.
#[derive(Debug, Clone, PartialEq, Read)]
pub struct Anchor {
    pub run: String,
    /// When it was told, on the conversation's clock (s).
    #[serde(default)]
    pub at: Option<f64>,
}

/// What waits on him, or that an agent wants him to see (`GET /v1/workspaces/{w}/for-you`).
#[derive(Debug, Clone, PartialEq, Read)]
pub struct Waiting {
    pub id: String,
    pub text: String,
    #[serde(default)]
    pub act: Option<String>,
    #[serde(default)]
    pub title: Option<String>,
    #[serde(default)]
    pub why: Option<String>,
    #[serde(default)]
    pub cause: Option<String>,
    #[serde(default)]
    pub answers: Vec<Choice>,
    #[serde(default)]
    pub advised: Option<usize>,
    pub created_at: DateTime<Utc>,
    #[serde(default)]
    pub anchor: Option<Anchor>,
    #[serde(default)]
    pub what: String,
    #[serde(default)]
    pub project: Option<Named>,
    /// Where it is answered: `here`, on its card in the `conversation`, on the `card` it carries, on the `page` it opens.
    #[serde(default)]
    pub press: String,
    #[serde(default)]
    pub link: Option<String>,
    #[serde(default)]
    pub link_label: Option<String>,
    /// What a question is about, and its agent's whole message.
    #[serde(default)]
    pub about: String,
    #[serde(default)]
    pub asked: Option<String>,
    /// What a news tells at length.
    #[serde(default)]
    pub explanation: Option<String>,
    /// How far a yes goes (an access asked for).
    #[serde(default)]
    pub reach: Option<String>,
    /// The page a news links to, and the files it comes with.
    #[serde(default)]
    pub opens: Option<String>,
    #[serde(default)]
    pub files: Vec<Joined>,
    /// His own words answer it too.
    #[serde(default)]
    pub own_words: bool,
    /// He opened it already: his conversation keeps it where it was told.
    #[serde(default)]
    pub read: bool,
    /// What answers it: `act` (he does something), `choice`, `words`.
    #[serde(default)]
    pub expects: String,
    /// The conversation it was said in, and the request of his it serves.
    #[serde(default)]
    pub conversation: Option<String>,
    #[serde(default)]
    pub ask: Option<String>,
    /// It is a `draft` or a `signature`, on a card of its own.
    #[serde(default)]
    pub target: Option<String>,
    /// What its agent took in his place.
    #[serde(default)]
    pub decided: Option<String>,
}

/// The words of a short line, and the fewest that still say something.
const SHORT: usize = 8;
const FEWEST: usize = 3;

fn words(text: &str) -> usize {
    text.split_whitespace().filter(|word| word.chars().any(char::is_alphanumeric)).count()
}

fn before_colon(text: &str) -> Option<&str> {
    text.match_indices(':').find(|(at, _)| text[at + 1..].starts_with(char::is_whitespace)).map(|(at, _)| text[..at].trim())
}

/// Its first sentence, its end mark included; None: it is one alone.
fn first_sentence(text: &str) -> Option<&str> {
    text.char_indices().map(|(at, letter)| (at + letter.len_utf8(), letter)).find(|(end, letter)| matches!(letter, '.' | '?' | '!' | '…') && text[*end..].starts_with(char::is_whitespace)).map(|(end, _)| &text[..end])
}

fn side_line(text: &str) -> String {
    let whole = text.trim();
    if words(whole) <= SHORT {
        return whole.to_owned();
    }
    // A question told after what led to it: the question.
    let (mut rest, mut led) = (whole, false);
    while let Some(sentence) = first_sentence(rest).or((!rest.is_empty()).then_some(rest)) {
        if sentence.trim_end_matches(['»', '”', '"', '\'', ')', ']', ' ', '\u{a0}']).ends_with(['?', '？']) {
            if led {
                return side_line(sentence);
            }
            break;
        }
        (rest, led) = (rest[sentence.len()..].trim_start(), true);
    }
    if let Some(cut) = [first_sentence(whole), before_colon(whole)].into_iter().flatten().find(|cut| (FEWEST..=SHORT).contains(&words(cut))) {
        return cut.to_owned();
    }
    let mut held = 0;
    let kept: Vec<&str> = whole.split_whitespace().take_while(|word| { held += usize::from(word.chars().any(char::is_alphanumeric)); held <= SHORT }).collect();
    format!("{}…", kept.join(" ").trim_end_matches([' ', ',', ';', ':', '.', '…']))
}

impl Waiting {
    /// What its line says: what it asks him to do, else what it is about, else its first line.
    pub fn name(&self) -> &str {
        let first = self.text.lines().find(|line| !line.trim().is_empty()).unwrap_or(&self.text);
        self.act.as_deref().or(self.title.as_deref()).filter(|words| !words.trim().is_empty()).unwrap_or(first)
    }

    /// Its line where it has the page's width: what a long one asks, without what follows its first colon. What failed reads
    /// whole.
    pub fn line(&self) -> &str {
        const LONG: usize = 60;
        let whole = self.name();
        if self.what == "failure" || whole.chars().count() <= LONG {
            return whole;
        }
        before_colon(whole).filter(|asked| words(asked) >= FEWEST).unwrap_or(whole)
    }

    /// Its line beside a conversation: its question, else its first sentence, else what stands before its first colon, else
    /// its first words.
    pub fn side_line(&self) -> String {
        if self.what == "failure" { self.name().to_owned() } else { side_line(self.name()) }
    }

    /// When it was told (s).
    pub fn told_at(&self) -> f64 {
        self.anchor.as_ref().and_then(|anchor| anchor.at).unwrap_or_else(|| self.created_at.timestamp_millis() as f64 / 1000.0)
    }

    /// Its line in the conversation it was told in.
    pub fn told_line(&self) -> String {
        self.title.clone().filter(|title| !title.trim().is_empty()).unwrap_or_else(|| side_line(self.act.as_deref().unwrap_or(&self.text)))
    }

    /// What it is about, where its words do not begin with it.
    pub fn about(&self) -> Option<&str> {
        Some(self.about.as_str()).filter(|about| !about.trim().is_empty()).or(self.title.as_deref()).filter(|about| *about != self.text)
    }

    /// What it comes with, read here: its files, then its link when that is one.
    pub fn joined(&self, server: &Server) -> Vec<Joined> {
        let link = self.opens.as_deref().and_then(|link| Joined::linked(link, server)).filter(|link| !self.files.iter().any(|file| file.url == link.url));
        self.files.iter().cloned().chain(link).collect()
    }

    /// Whether one of its sentences is a question.
    pub fn asks(&self) -> bool {
        self.text.split_whitespace().any(|word| word.trim_end_matches(['»', '”', '"', '\'', ')', ']']).ends_with(['?', '？']))
    }

    /// Whether he chooses among its answers here: a mail and a signature are answered on their own card.
    pub fn choices(&self) -> bool {
        self.waits() && !self.answers.is_empty() && !matches!(self.what.as_str(), "mail" | "signature")
    }

    /// One thing to do, one key: its press does it at once.
    pub fn direct(&self) -> bool {
        self.choices() && self.expects == "act" && self.answers.len() == 1
    }
}

page!(WaitingPage { items } of Waiting);

impl Listed for Waiting {
    type Page = WaitingPage;
    const PATH: &'static str = "for-you";

    fn id(&self) -> &str {
        &self.id
    }

    /// An agent's news is listed, never counted: it asks nothing of him.
    fn waits(&self) -> bool {
        self.what != "news"
    }
}

/// His answer to an item: the one he took (`key`), his own words (`text`), or both (`POST /v1/news/answer`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct Answered {
    pub id: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub key: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub text: Option<String>,
    pub workspace: String,
}

impl Ask for Answered {
    type Answer = ();

    fn path(&self) -> String {
        "/news/answer".into()
    }

    fn body(&self) -> Option<Body> {
        Some(Body::Json(serde_json::json!(self)))
    }

    fn read(_: Reply) -> Result<(), Error> {
        Ok(())
    }
}

/// What puts a run in a project, whole: a folder of his, or one thing by its id. Written back as it was read.
#[derive(Debug, Clone, Default, PartialEq, Eq, Read, Serialize)]
pub struct Rule {
    #[serde(default)]
    pub kind: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub path: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub id: Option<String>,
}

/// A project he sees (`GET /v1/workspaces/{w}/projects`).
#[derive(Debug, Clone, PartialEq, Read)]
pub struct Project {
    pub id: String,
    pub name: String,
    /// The accent he gave its tile, by name.
    #[serde(default)]
    pub colour: Option<String>,
    #[serde(default)]
    pub rules: Vec<Rule>,
    /// Where its code is kept, read from its folder.
    #[serde(default)]
    pub repository: Option<String>,
    #[serde(default)]
    pub last_activity_at: Option<DateTime<Utc>>,
}

impl Listed for Project {
    type Page = Vec<Self>;
    const PATH: &'static str = "projects";

    fn id(&self) -> &str {
        &self.id
    }
}

/// A computer of his (`GET /v1/workspaces/{w}/machines`).
#[derive(Debug, Clone, PartialEq, Eq, Read)]
pub struct Machine {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub state: String,
    /// Connected, and starts no agent; answers nothing; its Galaius is too old.
    #[serde(default)]
    pub runs_nothing: bool,
    #[serde(default)]
    pub not_answering: bool,
    #[serde(default)]
    pub outdated: bool,
}

impl Machine {
    pub fn connected(&self) -> bool {
        self.state == "online"
    }

    pub fn answers(&self) -> bool {
        self.connected() && !self.waits()
    }
}

impl Listed for Machine {
    type Page = Vec<Self>;
    const PATH: &'static str = "machines";

    fn id(&self) -> &str {
        &self.id
    }

    /// Connected, and he has something to set right on it.
    fn waits(&self) -> bool {
        self.connected() && (self.runs_nothing || self.not_answering || self.outdated)
    }
}

/// One kind of action of a connector, and how far agents may take it (`allowed`, `tap`: he is asked first, `off`).
#[derive(Debug, Clone, PartialEq, Eq, Read)]
pub struct Reach {
    #[serde(default)]
    pub kind: String,
    pub label: String,
    #[serde(default)]
    pub label_fr: Option<String>,
    pub level: String,
    /// The levels he may give it.
    #[serde(default)]
    pub choices: Vec<String>,
}

/// A service his agents may use (`GET /v1/workspaces/{w}/connector-permissions`).
#[derive(Debug, Clone, PartialEq, Read)]
pub struct Connector {
    pub id: String,
    /// The service's key, for its mark.
    #[serde(default)]
    pub service: String,
    pub name: String,
    #[serde(default)]
    pub account: Option<String>,
    #[serde(default)]
    pub connected: bool,
    #[serde(default)]
    pub kinds: Vec<Reach>,
    /// The projects it is used in.
    #[serde(default)]
    pub used_in: Vec<Named>,
    /// How it stands, once its account or its settings are read too (`reach::his`).
    #[serde(skip)]
    pub standing: Option<Standing>,
}

page!(ConnectorPage { connectors } of Connector);

impl Listed for Connector {
    type Page = ConnectorPage;
    const PATH: &'static str = "connector-permissions";

    fn id(&self) -> &str {
        &self.id
    }

    /// It needs a press of his; before its account is read: connected once, and no more.
    fn waits(&self) -> bool {
        self.standing.as_ref().map_or(!self.connected && self.account.is_some(), |standing| standing.holds || standing.stands.asks())
    }
}

/// A service he may connect.
#[derive(Debug, Clone, PartialEq, Read)]
pub struct Service {
    pub key: String,
    pub name: String,
    /// The words it is found by, beside its name.
    #[serde(default)]
    pub finds: Vec<String>,
    #[serde(default)]
    pub state: String,
    /// Where registering at it stands, told to who may do it: `not_set_up`, `in_progress`, `refused`.
    #[serde(default)]
    pub setup: Option<String>,
    /// What he does at the service before signing in to it: its page tells it.
    #[serde(default, rename = "first_en")]
    pub first: Option<String>,
}

impl Service {
    /// His sign-in may be opened at once.
    pub fn opens(&self) -> bool {
        self.first.as_ref().is_none_or(String::is_empty) && matches!(self.state.as_str(), "sign_in" | "sign_in_again")
    }

    /// The server has no way to sign in to it yet.
    pub fn closed(&self) -> bool {
        self.state == "registration_required"
    }
}

/// Where Galaius can write to him outside its own window (`GET /v1/account/channels`).
#[derive(Debug, Clone, PartialEq, Eq, Read)]
pub struct Channel {
    pub kind: String,
    /// His server has a way into it.
    pub available: bool,
    #[serde(default)]
    pub paired: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Read)]
pub struct Channels {
    pub channels: Vec<Channel>,
}

impl Listed for Service {
    type Page = Vec<Self>;
    const PATH: &'static str = "services";

    fn id(&self) -> &str {
        &self.key
    }
}

/// What a catalog entry is saved as.
#[derive(Debug, Clone, PartialEq, Eq, Read)]
pub struct SavedAs {
    pub kind: String,
    #[serde(default)]
    pub provider: Option<String>,
}

/// A place his agents may read once he connects it: a mailbox, a drive, a bucket.
#[derive(Debug, Clone, PartialEq, Eq, Read)]
pub struct Source {
    pub id: String,
    pub kind: String,
    pub name: String,
    #[serde(default)]
    pub provider: String,
    #[serde(default)]
    pub connection: Option<SavedAs>,
    /// What this server lacks to sign in to it.
    #[serde(default)]
    pub setup: Option<String>,
    #[serde(default)]
    pub category: Option<String>,
    /// The rights it is read and written with.
    #[serde(default)]
    pub rights: Vec<String>,
}

impl Source {
    /// Its short name: the service's own where one signs in to it.
    pub fn key(&self) -> &str {
        self.connection.as_ref().filter(|saved| saved.kind == "service_connector").and_then(|saved| saved.provider.as_deref()).unwrap_or(&self.id)
    }
}

/// What a connector is for.
#[derive(Debug, PartialEq, Eq)]
pub struct Sort {
    pub id: &'static str,
    /// The words a service of it is found by.
    finds: &'static [&'static str],
}

pub const SORTS: [Sort; 11] = [
    Sort { id: "mail", finds: &["mail"] },
    Sort { id: "files", finds: &["files"] },
    Sort { id: "signature", finds: &["signature"] },
    Sort { id: "messaging", finds: &["chat", "messages"] },
    Sort { id: "money", finds: &["invoice", "bank", "accounting", "payment"] },
    Sort { id: "sales", finds: &["crm", "support"] },
    Sort { id: "code", finds: &["code", "hosting", "errors", "database"] },
    Sort { id: "tasks", finds: &["tasks", "calendar"] },
    Sort { id: "notes", finds: &["wiki", "spreadsheet"] },
    Sort { id: "design", finds: &["design", "web"] },
    Sort { id: "automation", finds: &["automation"] },
];

/// The sort of a connector: the one its catalog entry says, else the first one of whose words it is found by.
pub fn sort_of(category: Option<&str>, finds: &[String]) -> &'static str {
    let said = SORTS.iter().find(|sort| Some(sort.id) == category);
    let found = || SORTS.iter().find(|sort| sort.finds.iter().any(|word| finds.iter().any(|found| found.strip_prefix(word).is_some_and(|rest| matches!(rest, "" | "s")))));
    said.or_else(found).map_or("notes", |sort| sort.id)
}

/// How far agents may take one kind of action of a connector, as he sets it (`PUT …/connector-permissions/{id}`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Allow {
    pub workspace: String,
    pub connector: String,
    pub kind: String,
    pub level: String,
}

impl Ask for Allow {
    type Answer = ();

    fn path(&self) -> String {
        format!("/workspaces/{}/{}/{}", encode(&self.workspace), Connector::PATH, encode(&self.connector))
    }

    fn body(&self) -> Option<Body> {
        Some(Body::Put(serde_json::json!({ "kind": self.kind, "level": self.level })))
    }

    fn read(_: Reply) -> Result<(), Error> {
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rows<T: Listed>(answer: serde_json::Value) -> Vec<T> {
        serde_json::from_value::<T::Page>(answer).unwrap().into()
    }

    #[test]
    fn a_line_says_what_is_asked_and_stops_there() {
        let item = |text: &str, what: &str| serde_json::from_value::<Waiting>(serde_json::json!({ "id": "a", "text": text, "what": what, "created_at": "2026-12-24T10:00:00Z" })).unwrap();
        let long = "Create a prepaid access for your site : kept to the site's chat, no refill by itself ; say so in the chat";
        let told = "The site and the server give no answer. The old one still shows details. Should the new site replace it now?";
        for (text, line, side) in [
            ("Listen to the six clips : say if they sound like you", "Listen to the six clips : say if they sound like you", "Listen to the six clips"),
            (long, "Create a prepaid access for your site", "Create a prepaid access for your site"),
            (told, told, "Should the new site replace it now?"),
            ("Drop the app file in the store console today, please, before noon", "Drop the app file in the store console today, please, before noon", "Drop the app file in the store console…"),
            ("Go", "Go", "Go"),
        ] {
            let item = item(text, "action");
            assert_eq!((item.line(), item.side_line().as_str()), (line, side));
        }
        let failed = item(long, "failure");
        assert_eq!((failed.line(), failed.side_line().as_str()), (long, long));
    }

    #[test]
    fn each_list_is_asked_at_its_place_and_reads_the_servers_answer() {
        assert_eq!(All::<Waiting>::of("w 1").path(), "/workspaces/w+1/for-you");
        assert_eq!(All::<Connector>::of("w").path(), "/workspaces/w/connector-permissions");
        let waiting: Vec<Waiting> = rows(serde_json::json!({"total": 1, "items": [
            {"id": "a", "kind": "question", "text": "Which folder?", "answers": [{"key": "0", "label": "This one"}], "advised": 0, "created_at": "2026-12-24T10:00:00Z",
             "anchor": {"run": "r1", "at": 3.5}, "what": "question", "project": {"id": "p", "name": "Site"}, "press": "here"},
            {"id": "b", "kind": "message", "text": "Done.", "created_at": "2026-12-24T09:00:00Z", "anchor": null, "what": "news", "press": "here"}]}));
        assert_eq!((waiting.len(), waiting.iter().filter(|item| item.waits()).count()), (2, 1));
        assert_eq!((waiting[0].answers[0].label.as_str(), waiting[1].project.is_none()), ("This one", true));
        let projects: Vec<Project> = rows(serde_json::json!([{"id": "p", "name": "Site", "colour": "accent", "rules": [{"kind": "folder", "path": "/srv/site"}, {"kind": "agent", "id": "x"}], "last_activity_at": null}]));
        assert_eq!(projects[0].rules.iter().filter_map(|rule| rule.path.as_deref()).collect::<Vec<_>>(), ["/srv/site"]);
        let connectors: Vec<Connector> = rows(serde_json::json!({"connectors": [{"id": "service:x", "name": "X", "account": null, "connected": true, "kinds": [{"kind": "read", "label": "Read", "label_fr": "Lire", "level": "allowed", "choices": []}], "used_in": []}]}));
        assert!(connectors[0].connected && connectors[0].kinds[0].level == "allowed");
    }

    #[test]
    fn an_answer_names_its_item_its_key_and_the_workspace() {
        let answer = Answered { id: "a".into(), key: Some("0".into()), text: None, workspace: "w".into() };
        assert_eq!((answer.path().as_str(), answer.body()), ("/news/answer", Some(Body::Json(serde_json::json!({"id": "a", "key": "0", "workspace": "w"})))));
    }

    #[test]
    fn a_news_comes_with_its_files_and_the_file_it_links_to() {
        let server = Server::from("https://galaius.example/plateform");
        let news = |opens: Option<&str>| Waiting { opens: opens.map(str::to_owned), ..serde_json::from_value(serde_json::json!({"id": "n", "text": "Done.", "created_at": "2026-01-02T03:04:05Z", "what": "news", "files": [{"name": "a.pdf", "url": "/v1/x/a.pdf"}]})).unwrap() };
        let names = |opens| news(opens).joined(&server).into_iter().map(|file| file.name).collect::<Vec<_>>();
        assert_eq!(names(None), ["a.pdf"]);
        assert_eq!(names(Some("https://galaius.example/v1/y/The%20plan+1.md?kept=1")), ["a.pdf", "The plan+1.md"]);
        assert_eq!(names(Some("/v1/media/k3?name=b%20c.csv")), ["a.pdf", "b c.csv"]);
        // The same file twice, a page of the app, another site, a kind nothing here draws.
        for none in ["/v1/x/a.pdf", "#chat?project=p.md", "/plateform/#a.md", "https://example.org/b.pdf", "//example.org/b.pdf", "/v1/x/b.zip", "/v1/x/b"] {
            assert_eq!(names(Some(none)), ["a.pdf"], "{none}");
        }
    }
}
