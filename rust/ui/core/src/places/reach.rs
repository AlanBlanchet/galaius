//! His connectors as rows: what the server lets agents do (`Connector`), joined with where each one stands: the accounts he
//! signed in with, the places he saved, and whether a mail waits on one that may not send.

use chrono::{DateTime, Utc};
use serde::Deserialize;

use crate::client::{encode, said_of, Body};
use crate::lists::{Connector, Listed, Source};
use crate::signing::web;

/// How one of his stands.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Stands {
    #[default]
    Connected,
    /// Saved, and nothing says yet that it works.
    Untested,
    /// His account is linked, and this product of it was never allowed.
    Unallowed,
    /// Its provider refuses it now.
    Ended,
    /// Allowed, for less than it needs today.
    Partial,
    Failed,
    Offline,
}

impl Stands {
    /// A press of his repairs it, or it failed.
    pub fn asks(self) -> bool {
        matches!(self, Self::Unallowed | Self::Ended | Self::Partial | Self::Failed)
    }
}

/// What the rows say beside the server's permissions.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Standing {
    pub stands: Stands,
    /// The day its provider ends the access.
    pub ends: Option<DateTime<Utc>>,
    /// A mailbox that reads and may not send.
    pub mute: bool,
    /// A mail waits on it.
    pub holds: bool,
    /// The sign-in that repairs it.
    pub way: Option<Way>,
}

/// A sign-in of his, at a connector's own site.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Way {
    /// A product of a provider's (Google, Microsoft), asked for `rights`. `account`: that one of his again; None: any.
    Provider { kind: String, rights: Vec<String>, account: Option<String> },
    /// A service, by its key.
    Service(String),
}

/// Where a window waits for a service's answer: a port of this computer, and the word the answer carries there.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct At {
    pub port: u16,
    pub back: String,
}

/// A service's answer as it reached the window: whose round trip it is said to be, and its code (with who says it gave it), or
/// why there is none.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Answer {
    pub state: String,
    pub gave: Result<(String, Option<String>), Fell>,
}

impl Way {
    /// Where it is begun, and with what: pressed in a window that stays, its page shown in his browser. `at`: where a
    /// service's answer is waited for (None: a window that cannot, a browser's own).
    pub fn begins(&self, workspace: &str, at: Option<&At>) -> (String, Body) {
        let under = format!("/workspaces/{}", encode(workspace));
        match self {
            Self::Provider { kind, rights, account } => (format!("{under}/data/sources/{}/connect", encode(kind)), Body::Json(serde_json::json!({ "rights": rights, "account": account, "app": true }))),
            Self::Service(key) => (format!("{under}/services/{}/sign-in", encode(key)), at.map_or(Body::Empty, |at| Body::Json(serde_json::json!({ "app": { "port": at.port, "back": at.back } })))),
        }
    }

    /// Whether its answer is taken in the browser's own session of his: the server ends one by itself only for an account
    /// that is his already, which the provider names in its answer. A service names nobody.
    pub fn needs_session(&self) -> bool {
        !matches!(self, Self::Provider { account: Some(_), .. })
    }
}

/// A sign-in begun: the page to answer on, and what its end is asked with.
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize)]
pub struct Begun {
    #[serde(default)]
    authorization_url: Option<String>,
    #[serde(default)]
    pub consent: Option<String>,
    /// « app »: the service's answer comes to the window that pressed, which finishes the sign-in itself.
    #[serde(default)]
    returns: Option<String>,
}

impl Begun {
    /// Whether its answer comes back to the window.
    pub fn comes_back(&self) -> bool {
        self.returns.as_deref() == Some("app")
    }

    /// What finishes it with `answer`, in the window's own session (its address, its body); why there is nothing to finish. The
    /// round trip is the one the window began: an answer to any other is none.
    pub fn finished(&self, workspace: &str, answer: Answer) -> Result<(String, Body), Fell> {
        let (code, iss) = answer.gave?;
        let state = self.page().and_then(|page| said_of(page, "state")).filter(|state| *state == answer.state).ok_or(Fell::Failed)?;
        let mut body = serde_json::json!({ "state": state, "code": code });
        if let Some(iss) = iss {
            body["iss"] = iss.into();
        }
        Ok((format!("/workspaces/{}/mcp-sign-ins/finish", encode(workspace)), Body::Json(body)))
    }

    /// None: he was signed in already.
    pub fn page(&self) -> Option<&str> {
        self.authorization_url.as_deref().filter(|page| web(page))
    }
}

/// How a consent begun here stands (`GET …/data/consents/{id}`).
#[derive(Debug, Clone, Default, PartialEq, Eq, Deserialize)]
pub struct Consent {
    #[serde(default)]
    state: String,
    #[serde(default)]
    address: Option<String>,
}

/// Why a consent gave nothing.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Fell {
    /// He refused, or its provider did.
    Denied,
    /// It was answered for another account than the one asked.
    OtherAccount,
    /// Accepted, the right asked left unticked.
    NotGranted,
    Failed,
}

impl Consent {
    /// None: its provider has not answered. Else whether it gave what was asked, or why not.
    pub fn ended(&self) -> Option<Result<(), Fell>> {
        let why = self.address.as_deref().and_then(|address| said_of(address.split('#').next().unwrap_or_default(), "google_link_error"));
        match (self.state.as_str(), why.as_deref()) {
            ("waiting", _) => None,
            ("ended", None) => Some(Ok(())),
            (_, Some("denied")) => Some(Err(Fell::Denied)),
            (_, Some("other_account")) => Some(Err(Fell::OtherAccount)),
            (_, Some("not_granted")) => Some(Err(Fell::NotGranted)),
            _ => Some(Err(Fell::Failed)),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
struct Right {
    id: String,
    #[serde(default)]
    provider: String,
    #[serde(default)]
    effect: String,
    #[serde(default)]
    scopes: Vec<String>,
    /// The one it stands for, asked alone.
    #[serde(default)]
    instead_of: Option<String>,
}

/// The scope of the files he chooses himself.
const PICKED: &str = "https://www.googleapis.com/auth/drive.file";

#[derive(Debug, Clone, PartialEq, Deserialize)]
struct Account {
    provider: String,
    account: String,
    /// The rights he gave, and the ones its provider still accepts.
    #[serde(default)]
    chosen: Vec<String>,
    #[serde(default)]
    available: Vec<String>,
    #[serde(default)]
    ends_at: Option<DateTime<Utc>>,
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
struct Trouble {
    #[serde(default)]
    kind: String,
}

/// A place read today: a mailbox of an account, a folder of this server.
#[derive(Debug, Clone, PartialEq, Deserialize)]
struct Read {
    id: String,
    #[serde(default)]
    kind: String,
    name: String,
    #[serde(default)]
    provider: String,
    #[serde(default)]
    account: String,
    #[serde(default)]
    state: String,
    #[serde(default)]
    entry: String,
    #[serde(default)]
    problem: Option<Trouble>,
}

/// Every place his agents read and could read (`GET /v1/workspaces/{w}/data/sources`): one row, whole.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Sources {
    pub catalog: Vec<Source>,
    #[serde(default)]
    sources: Vec<Read>,
    #[serde(default)]
    accounts: Vec<Account>,
    #[serde(default)]
    rights: Vec<Right>,
}

impl From<Sources> for Vec<Sources> {
    fn from(whole: Sources) -> Self {
        vec![whole]
    }
}

impl Listed for Sources {
    type Page = Self;
    const PATH: &'static str = "data/sources";

    fn id(&self) -> &str {
        "sources"
    }
}

/// One he saved with its address or its code (`GET /v1/workspaces/{w}/connections`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Saved {
    pub id: String,
    pub kind: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub provider: Option<String>,
    #[serde(default)]
    credential_expires_at: Option<DateTime<Utc>>,
    #[serde(default)]
    host_key_fingerprint: Option<String>,
}

impl Listed for Saved {
    type Page = Vec<Self>;
    const PATH: &'static str = "connections";

    fn id(&self) -> &str {
        &self.id
    }
}

impl Saved {
    /// Its settings alone never say that it works: only a server met once, by its fingerprint, does.
    fn stands(&self, now: DateTime<Utc>) -> Stands {
        match self.kind.as_str() {
            "ssh_server" | "object_storage" | "mail_server" if self.credential_expires_at.is_some_and(|end| end <= now) => Stands::Failed,
            "ssh_server" if self.host_key_fingerprint.as_ref().is_some_and(|print| !print.is_empty()) => Stands::Connected,
            "ssh_server" | "object_storage" | "mail_server" => Stands::Untested,
            _ => Stands::Connected,
        }
    }
}

impl Sources {
    /// The rights `entry` is asked first: a drive's writing, a mailbox's reading and sending, else its plain reading.
    fn first(&self, entry: &Source) -> Vec<&Right> {
        let own: Vec<&Right> = self.rights.iter().filter(|right| right.provider == entry.provider && entry.rights.contains(&right.id)).collect();
        let wanted: Vec<&Right> = own.iter().copied().filter(|right| match right.effect.as_str() {
            _ if right.scopes.iter().any(|scope| scope == PICKED) => true,
            // His agents save there first; reading is one more press.
            _ if entry.kind == "google_drive" => right.effect == "write",
            "read" => right.instead_of.is_none(),
            "send" => entry.category.as_deref() == Some("mail"),
            _ => false,
        }).collect();
        if wanted.is_empty() { own.into_iter().take(1).collect() } else { wanted }
    }

    /// The sign-in that links an account of his to `entry`, when its provider is signed in to.
    pub fn joins(&self, entry: &Source) -> Option<Way> {
        let rights: Vec<String> = self.first(entry).into_iter().map(|right| right.id.clone()).collect();
        (entry.connection.is_none() && entry.setup.is_none() && !rights.is_empty()).then(|| Way::Provider { kind: entry.kind.clone(), rights, account: None })
    }

    /// The send rights `entry`'s mailbox on `account` lacks.
    fn lacks(&self, entry: &Source, account: &Account) -> Vec<String> {
        self.first(entry).into_iter().filter(|right| right.effect == "send" && !account.chosen.contains(&right.id)).map(|right| right.id.clone()).collect()
    }

    /// The sign-in that repairs `entry` on `account`: what it never had, all it had again, or its sending alone.
    fn repairs(&self, entry: &Source, account: &Account, stands: Stands) -> Option<Way> {
        let first = || self.first(entry).into_iter().map(|right| right.id.clone()).collect::<Vec<_>>();
        let lacks = self.lacks(entry, account);
        let rights = match stands {
            Stands::Unallowed => first(),
            Stands::Ended | Stands::Partial => {
                let had = if account.chosen.is_empty() { first() } else { account.chosen.clone() };
                let more: Vec<String> = lacks.into_iter().filter(|right| !had.contains(right)).collect();
                [had, more].concat()
            }
            Stands::Connected => lacks,
            _ => Vec::new(),
        };
        (entry.connection.is_none() && !rights.is_empty()).then(|| Way::Provider { kind: entry.kind.clone(), rights, account: Some(account.account.clone()) })
    }

    fn standing(&self, read: &Read, entry: &Source, saved: Option<&Saved>, now: DateTime<Utc>) -> Standing {
        let account = self.accounts.iter().find(|account| account.provider == read.provider && account.account == read.account);
        let problem = read.problem.as_ref().map(|problem| problem.kind.as_str());
        let given: Vec<&String> = entry.rights.iter().filter(|right| account.is_some_and(|account| account.chosen.contains(right))).collect();
        let unasked = read.state == "needs_consent";
        // Never allowed there is not refused: nothing ended.
        let refused = problem.filter(|problem| if unasked { !given.is_empty() } else { *problem == "reconnect" });
        let past = account.and_then(|account| account.ends_at).is_some_and(|end| end <= now);
        let stands = match (refused, problem) {
            (Some("reconnect"), _) if !past && given.iter().any(|right| account.is_some_and(|account| !account.available.contains(right))) => Stands::Partial,
            (Some(_), _) => Stands::Ended,
            _ if unasked => Stands::Unallowed,
            (None, Some(_)) => Stands::Failed,
            _ if read.state == "offline" => Stands::Offline,
            _ => saved.map_or(Stands::Connected, |saved| saved.stands(now)),
        };
        let works = stands == Stands::Connected;
        Standing { stands, ends: account.and_then(|account| account.ends_at).filter(|end| works && *end > now), mute: works && account.is_some_and(|account| !self.lacks(entry, account).is_empty()), holds: false, way: account.and_then(|account| self.repairs(entry, account, stands)) }
    }
}

/// His connectors in the order they are shown, each once: what a mail waits on, what needs him, then what works. `allowed` is
/// what the server's permissions say of them; `name` says a catalog entry's name; `mail`: one waits to be sent.
pub fn his(allowed: &[Connector], places: &Sources, saved: &[Saved], name: impl Fn(&Source) -> String, mail: bool, now: DateTime<Utc>) -> Vec<Connector> {
    let mut left: Vec<&Connector> = allowed.iter().collect();
    let mut rows: Vec<Connector> = Vec::new();
    // The boxes a waiting mail may leave by: that they read, and that they lack the right to send.
    let mut boxes = Vec::new();
    let mut add = |id: String, others: &[String], entry: &Source, account: Option<String>, standing: Standing| {
        let at = left.iter().position(|row| row.id == id || others.contains(&row.id));
        let said = at.map(|at| left.remove(at));
        if entry.category.as_deref() == Some("mail") && entry.connection.is_none() {
            boxes.push((rows.len(), standing.stands, standing.mute));
        }
        rows.push(Connector {
            id: said.map_or(id, |said| said.id.clone()),
            service: entry.key().to_owned(),
            name: name(entry),
            account,
            connected: standing.stands == Stands::Connected,
            kinds: said.map(|said| said.kinds.clone()).unwrap_or_default(),
            used_in: said.map(|said| said.used_in.clone()).unwrap_or_default(),
            standing: Some(standing),
        });
    };
    // His computers have their own place.
    for entry in places.catalog.iter().filter(|entry| entry.kind != "machine") {
        let mut kept: Vec<&Saved> = saved.iter().filter(|one| entry.connection.as_ref().is_some_and(|by| by.kind == one.kind && (by.provider.is_none() || by.provider == one.provider))).collect();
        for read in places.sources.iter().filter(|read| read.entry == entry.id && read.kind != "machine") {
            // Its id stands in the place's.
            let at = kept.iter().position(|one| read.id == one.id || read.id.contains(&one.id.replace('-', "")));
            let one = at.map(|at| kept.remove(at));
            let account = if one.is_some() { &read.name } else { &read.account };
            add(format!("account:{}", read.id), &one.map(|one| format!("connection:{}", one.id)).into_iter().collect::<Vec<_>>(), entry, Some(account.clone()), places.standing(read, entry, one, now));
        }
        for one in kept {
            add(format!("connection:{}", one.id), &[], entry, Some(one.name.clone()), Standing { stands: one.stands(now), ..Standing::default() });
        }
    }
    if mail {
        let reads = |stands: Stands| stands == Stands::Connected;
        let any = boxes.iter().any(|(_, stands, _)| reads(*stands));
        // One of them may send it: it waits on none.
        if !boxes.iter().any(|(_, stands, mute)| reads(*stands) && !mute) {
            for (at, ..) in boxes.iter().filter(|(_, stands, _)| if any { reads(*stands) } else { stands.asks() }) {
                if let Some(standing) = &mut rows[*at].standing {
                    standing.holds = true;
                }
            }
        }
    }
    // A service he signed in to by its name. An address his agents call is his organisation's, and shown there.
    // The tools it brought are the same one, named again.
    let services: Vec<&str> = left.iter().filter(|row| row.id.starts_with("service:")).map(|row| row.name.as_str()).collect();
    let again = |row: &Connector| row.id.starts_with("member:") && services.contains(&row.name.as_str());
    rows.extend(left.iter().filter(|row| !row.id.starts_with("api:") && !again(row) && (row.connected || row.account.is_some())).map(|row| (*row).clone()));
    rows.sort_by_key(|row| (!row.standing.as_ref().is_some_and(|standing| standing.holds), !row.waits()));
    rows
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn read<T: serde::de::DeserializeOwned>(said: serde_json::Value) -> T {
        serde_json::from_value(said).unwrap()
    }

    /// One provider's mailbox and drive on two accounts, a folder and a bucket he saved, and his computer.
    fn places(chosen: &[&str], drive: serde_json::Value) -> Sources {
        read(json!({
            "catalog": [
                {"id": "gmail", "kind": "gmail", "name": "Gmail", "provider": "google", "category": "mail", "rights": ["read", "send"]},
                {"id": "drive", "kind": "drive", "name": "Drive", "provider": "google", "category": "files", "rights": ["drive"]},
                {"id": "storage", "kind": "storage_folder", "name": "Folder", "connection": {"kind": "workspace_storage"}},
                {"id": "s3", "kind": "object_storage", "name": "Bucket", "connection": {"kind": "object_storage", "provider": "s3_compatible"}},
                {"id": "machine", "kind": "machine", "name": "PC"},
            ],
            "sources": [
                {"id": "g.1.drive", "entry": "drive", "name": "Drive", "provider": "google", "account": "a@example.com", "state": drive["state"], "problem": drive["problem"]},
                {"id": "g.1.gmail", "entry": "gmail", "name": "Gmail", "provider": "google", "account": "a@example.com", "state": "ready"},
                {"id": "workspace.0a0b.storage_folder", "entry": "storage", "name": "Samples", "provider": "workspace", "account": "Folder", "state": "ready"},
                {"id": "workspace.0c.machine", "entry": "machine", "kind": "machine", "name": "PC", "provider": "machine", "account": "Yours", "state": "ready"},
            ],
            "accounts": [{"provider": "google", "account": "a@example.com", "chosen": chosen, "available": ["read"], "ends_at": "2026-12-28T12:00:00Z"}],
            "rights": [{"id": "read", "provider": "google", "effect": "read"}, {"id": "send", "provider": "google", "effect": "send"}, {"id": "drive", "provider": "google", "effect": "read"}],
        }))
    }

    fn shown(places: &Sources, mail: bool) -> Vec<(String, String, Stands, bool, bool)> {
        let allowed: Vec<Connector> = read(json!([
            {"id": "api:9", "name": "Pages", "connected": true},
            {"id": "account:g.1.gmail", "name": "Gmail", "account": "a@example.com", "connected": true, "kinds": [{"kind": "read", "label": "Read", "level": "allowed", "choices": []}]},
            {"id": "service:sign", "service": "sign", "name": "Sign", "account": null, "connected": true},
            {"id": "member:lib:1", "service": "service", "name": "Sign", "account": null, "connected": true},
            {"id": "service:never", "service": "never", "name": "Never", "account": null, "connected": false},
        ]));
        let saved: Vec<Saved> = read(json!([
            {"id": "0a-0b", "kind": "workspace_storage", "name": "Samples"},
            {"id": "0d", "kind": "object_storage", "provider": "s3_compatible", "name": "Archive"},
            {"id": "0e", "kind": "provider_api", "provider": "openai", "name": "Key"},
        ]));
        let rows = his(&allowed, places, &saved, |entry| entry.name.clone(), mail, "2026-12-25T12:00:00Z".parse().unwrap());
        assert_eq!(rows.iter().find(|row| row.name == "Gmail").unwrap().kinds.len(), 1);
        rows.into_iter().map(|row| { let standing = row.standing.unwrap_or_default(); (row.name, row.account.unwrap_or_default(), standing.stands, standing.mute, standing.holds) }).collect()
    }

    #[test]
    fn a_press_asks_its_provider_for_what_it_lacks_and_nothing_else() {
        let refused = json!({"state": "ready", "problem": {"kind": "reconnect"}});
        let way = |places: &Sources, entry: usize, read: usize| places.standing(&places.sources[read], &places.catalog[entry], None, "2026-12-25T12:00:00Z".parse().unwrap()).way;
        let asks = |kind: &str, rights: &[&str], account: Option<&str>| Some(Way::Provider { kind: kind.into(), rights: rights.iter().map(|right| (*right).to_owned()).collect(), account: account.map(str::to_owned) });
        let (his, mail, drive) = (Some("a@example.com"), (0, 1), (1, 0));
        let of = |places: Sources, (entry, read): (usize, usize)| way(&places, entry, read);
        // It reads and may not send: sending alone. It may: nothing. Never allowed: its first rights. Refused: all it had.
        assert_eq!(of(places(&["read"], json!({"state": "ready"})), mail), asks("gmail", &["send"], his));
        assert_eq!(of(places(&["read", "send"], json!({"state": "ready"})), mail), None);
        assert_eq!(of(places(&["read"], json!({"state": "needs_consent"})), drive), asks("drive", &["drive"], his));
        assert_eq!(of(places(&["read", "drive"], refused), drive), asks("drive", &["read", "drive"], his));
        // Not his yet: its first rights, whichever account he takes. One he saves with its address has no sign-in.
        let whole = places(&[], json!({"state": "ready"}));
        assert_eq!((whole.joins(&whole.catalog[0]), whole.joins(&whole.catalog[3])), (asks("gmail", &["read", "send"], None), None));
        assert_eq!(Way::Service("sign".into()).begins("w", None), ("/workspaces/w/services/sign/sign-in".into(), Body::Empty));
    }

    #[test]
    fn only_an_account_of_his_named_by_its_provider_ends_with_no_session_in_the_browser() {
        let provider = |account: Option<&str>| Way::Provider { kind: "gmail".into(), rights: vec!["send".into()], account: account.map(str::to_owned) };
        assert_eq!([provider(Some("a@example.com")), provider(None), Way::Service("sign".into())].map(|way| way.needs_session()), [false, true, true]);
        // Pressed in a window that stays: the server is told so.
        assert_eq!(provider(Some("a@example.com")).begins("w", None).1, Body::Json(json!({"rights": ["send"], "account": "a@example.com", "app": true})));
    }

    #[test]
    fn a_service_answers_the_window_that_began_and_no_other_round_trip() {
        let at = At { port: 41234, back: "word".into() };
        assert_eq!(Way::Service("sign".into()).begins("w", Some(&at)).1, Body::Json(json!({"app": {"port": 41234, "back": "word"}})));
        let begun = read::<Begun>(json!({"authorization_url": "https://sign.example/authorize?client_id=c&state=his%2Done&x=1", "returns": "app"}));
        let answered = |state: &str, gave| begun.finished("w", Answer { state: state.into(), gave });
        let gave = |iss: Option<&str>| Ok(("c0de".to_owned(), iss.map(str::to_owned)));
        assert_eq!(answered("his-one", gave(Some("https://sign.example"))), Ok(("/workspaces/w/mcp-sign-ins/finish".into(), Body::Json(json!({"state": "his-one", "code": "c0de", "iss": "https://sign.example"})))));
        assert_eq!(answered("his-one", gave(None)), Ok(("/workspaces/w/mcp-sign-ins/finish".into(), Body::Json(json!({"state": "his-one", "code": "c0de"})))));
        assert_eq!((answered("another", gave(None)), answered("his-one", Err(Fell::Denied))), (Err(Fell::Failed), Err(Fell::Denied)));
        // An older server says nothing of it: followed as before.
        assert_eq!([begun.comes_back(), read::<Begun>(json!({"authorization_url": "https://sign.example"})).comes_back()], [true, false]);
    }

    #[test]
    fn a_consent_ends_with_what_its_provider_gave() {
        let end = |state: &str, address: Option<&str>| read::<Consent>(json!({"state": state, "address": address})).ended();
        assert_eq!([end("waiting", None), end("over", None), end("ended", Some("https://app.example/?consent_kind=gmail#data"))], [None, Some(Err(Fell::Failed)), Some(Ok(()))]);
        let told = ["denied", "other_account", "not_granted", "signed_out"].map(|why| end("ended", Some(&format!("https://app.example/?google_link_error={why}#data"))));
        assert_eq!(told, [Fell::Denied, Fell::OtherAccount, Fell::NotGranted, Fell::Failed].map(|why| Some(Err(why))));
        assert_eq!((read::<Begun>(json!({"state": "connected"})).page(), read::<Begun>(json!({"authorization_url": "https://sign.example"})).page()), (None, Some("https://sign.example")));
    }

    #[test]
    fn each_of_his_stands_once_with_what_it_needs() {
        let row = |name: &str, account: &str, stands, mute, holds| (name.to_owned(), account.to_owned(), stands, mute, holds);
        let rest = [row("Folder", "Samples", Stands::Connected, false, false), row("Bucket", "Archive", Stands::Untested, false, false), row("Sign", "", Stands::Connected, false, false)];
        let never = json!({"state": "needs_consent"});
        let with = |first: [_; 2]| first.into_iter().chain(rest.clone()).collect::<Vec<_>>();
        let (gmail, drive) = (|mute, holds| row("Gmail", "a@example.com", Stands::Connected, mute, holds), |stands| row("Drive", "a@example.com", stands, false, false));
        // A mail waits on the box that may not send it, and on none once it may.
        assert_eq!(shown(&places(&["read"], never.clone()), true), with([gmail(true, true), drive(Stands::Unallowed)]));
        assert_eq!(shown(&places(&["read", "send"], never.clone()), true), with([drive(Stands::Unallowed), gmail(false, false)]));
        assert_eq!(shown(&places(&["read"], never), false), with([drive(Stands::Unallowed), gmail(true, false)]));
        // Refused today: for less than it needs, or withdrawn.
        assert_eq!(shown(&places(&["read", "send", "drive"], json!({"state": "ready", "problem": {"kind": "reconnect"}})), false)[0], drive(Stands::Partial));
        assert_eq!(shown(&places(&["read", "send"], json!({"state": "ready", "problem": {"kind": "reconnect"}})), false)[0], drive(Stands::Ended));
        assert_eq!(shown(&places(&["read", "send"], json!({"state": "ready", "problem": {"kind": "provider"}})), false)[0], drive(Stands::Failed));
    }
}
