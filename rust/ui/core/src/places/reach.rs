//! His connectors as rows: what the server lets agents do (`Connector`), joined with where each one stands: the accounts he
//! signed in with, the places he saved, and whether a mail waits on one that may not send.

use chrono::{DateTime, Utc};
use serde::Deserialize;

use crate::lists::{Connector, Listed, Source};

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
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
struct Right {
    id: String,
    #[serde(default)]
    provider: String,
    #[serde(default)]
    effect: String,
}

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
    /// The send rights `entry`'s mailbox on `account` lacks.
    fn mute(&self, entry: &Source, account: &Account) -> bool {
        entry.category.as_deref() == Some("mail") && self.rights.iter().any(|right| right.effect == "send" && right.provider == account.provider && entry.rights.contains(&right.id) && !account.chosen.contains(&right.id))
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
        Standing { stands, ends: account.and_then(|account| account.ends_at).filter(|end| works && *end > now), mute: works && account.is_some_and(|account| self.mute(entry, account)), holds: false }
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
    rows.extend(left.into_iter().filter(|row| !row.id.starts_with("api:") && (row.connected || row.account.is_some())).cloned());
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
