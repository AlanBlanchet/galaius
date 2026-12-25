//! What an organisation is, as it filed it, and the services outside it calls: its own addresses and its tool connections.

use std::collections::HashMap;

use chrono::{DateTime, Utc};
use serde::Deserialize;
use serde_json::{json, Map, Value};

use crate::client::uuid;

/// What is filed of a company, in the order it is read.
pub const FILED: [&str; 7] = ["siret", "legal_name", "address", "postal_code", "city", "country_code", "activity_code"];

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Company {
    #[serde(default)]
    pub revision: u64,
    #[serde(flatten)]
    said: Map<String, Value>,
}

impl Company {
    pub fn of(&self, field: &str) -> &str {
        self.said.get(field).and_then(Value::as_str).unwrap_or_default()
    }

    /// The same with other words; an empty one is none.
    pub fn with(&self, words: impl Fn(&str) -> String) -> Value {
        let mut sent = json!({ "expected_revision": self.revision });
        for field in FILED {
            let word = words(field).trim().to_owned();
            sent[field] = if word.is_empty() { Value::Null } else { word.into() };
        }
        sent
    }

    /// Its name, its number and its town, on one line.
    pub fn line(&self) -> String {
        let siret = self.of("siret");
        let siret = if siret.len() == 14 && siret.is_ascii() { format!("SIRET {} {} {} {}", &siret[..3], &siret[3..6], &siret[6..9], &siret[9..]) } else { siret.to_owned() };
        [self.of("legal_name"), &siret, self.of("city")].into_iter().filter(|words| !words.is_empty()).collect::<Vec<_>>().join(" · ")
    }
}

/// Whether `words`, their spaces aside, are a SIRET: its 14 digits.
pub fn siret(words: &str) -> Option<String> {
    let digits: String = words.chars().filter(|one| !one.is_whitespace()).collect();
    (digits.len() == 14 && digits.bytes().all(|one| one.is_ascii_digit())).then_some(digits)
}

/// A company the public register knows.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Known {
    pub company: Company,
}

/// The pictures there are, by the digest of each.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Pictures {
    #[serde(default)]
    pub workspace: HashMap<String, String>,
    #[serde(default)]
    pub account: HashMap<String, String>,
    #[serde(default)]
    pub renditions: Vec<u32>,
}

impl Pictures {
    /// The size asked for one drawn `edge` wide: the first that is not smaller.
    pub fn size(&self, edge: u32) -> Option<u32> {
        self.renditions.iter().copied().find(|size| *size >= edge).or(self.renditions.last().copied())
    }
}

/// A service outside reached at its own address.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
pub struct Link {
    pub id: String,
    pub kind: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub endpoint: Option<String>,
    #[serde(default)]
    pub provider: Option<String>,
    #[serde(default)]
    credential: Option<Value>,
}

/// The two that are an organisation's own addresses: one its agents call, one they post to.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Address {
    Api,
    Webhook,
}

/// The shapes a webhook may have: what the server says for each (empty: any).
pub const SHAPES: [&str; 3] = ["", "discord_webhook", "teams_webhook"];

impl Address {
    pub const ALL: [Self; 2] = [Self::Api, Self::Webhook];

    pub fn tag(self) -> &'static str {
        match self {
            Self::Api => "http",
            Self::Webhook => "webhook",
        }
    }

    pub fn of(link: &Link) -> Option<Self> {
        match link.kind.as_str() {
            "http_server" => Some(Self::Api),
            "webhook" => Some(Self::Webhook),
            _ => None,
        }
    }

    /// What is sent to save one: `was` is the one it changes. `sealed`: a secret goes with it, on its own.
    pub fn saved(self, was: Option<&Link>, name: &str, endpoint: &str, shape: &str, sealed: bool) -> Value {
        let (kind, can) = match self {
            Self::Api => ("http_server", "http"),
            Self::Webhook => ("webhook", "write"),
        };
        let endpoint = if self == Self::Api { endpoint.trim().trim_end_matches('/') } else { endpoint.trim() };
        let held = was.and_then(|was| was.credential.clone());
        let credential = if self == Self::Webhook && (sealed || held.is_some()) { held.unwrap_or_else(|| json!({ "id": uuid() })) } else { Value::Null };
        json!({
            "id": was.map_or_else(uuid, |was| was.id.clone()), "revision": uuid(), "kind": kind, "root": null, "models": [], "credential_expires_at": null, "credential": credential,
            "name": name.trim(), "endpoint": endpoint, "provider": Some(shape).filter(|shape| !shape.is_empty()), "username": null, "capabilities": [can], "region": null, "host_key_fingerprint": null,
        })
    }
}

/// Whether `words` are an address such a service may have.
pub fn secure(words: &str) -> bool {
    words.trim().strip_prefix("https://").is_some_and(|rest| !rest.is_empty() && !rest.contains(char::is_whitespace))
}

/// What lets a script act in his workspace (`GET …/api-keys`), known by its first letters.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Token {
    pub id: String,
    pub prefix: String,
    #[serde(default)]
    pub scopes: Vec<String>,
    #[serde(default)]
    pub last_used_at: Option<DateTime<Utc>>,
    #[serde(default)]
    pub revoked_at: Option<DateTime<Utc>>,
}

impl Token {
    /// What a token may be given, by name.
    pub const SCOPES: [&'static str; 3] = ["read", "write", "execute"];
}

/// One just made: the only time its whole is said. It has no `Debug`, so that no log can hold it.
#[derive(Clone, Deserialize)]
pub struct NewToken {
    pub key: Token,
    pub secret: String,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_company_is_sent_whole_and_an_empty_word_is_none() {
        let company: Company = serde_json::from_value(json!({ "revision": 3, "legal_name": "ACME", "siret": "12345678900011", "city": null, "workspace_id": "w" })).unwrap();
        assert_eq!(company.line(), "ACME · SIRET 123 456 789 00011");
        let sent = company.with(|field| if field == "city" { " Lyon ".into() } else if field == "siret" { " ".into() } else { company.of(field).to_owned() });
        assert_eq!((&sent["expected_revision"], &sent["city"], &sent["siret"], &sent["legal_name"], sent.get("workspace_id")), (&json!(3), &json!("Lyon"), &Value::Null, &json!("ACME"), None));
        assert_eq!([siret(" 123 456 789 00011"), siret("1234"), siret("1234567890001a")], [Some("12345678900011".into()), None, None]);
        assert_eq!((Company::default().line(), Company { said: serde_json::from_value(json!({ "siret": "éééééééé" })).unwrap(), revision: 0 }.line()), (String::new(), "éééééééé".into()));
    }

    #[test]
    fn a_picture_is_asked_no_smaller_than_it_is_drawn() {
        let pictures = Pictures { renditions: vec![64, 256], ..Pictures::default() };
        assert_eq!([pictures.size(32), pictures.size(65), pictures.size(999), Pictures::default().size(1)], [Some(64), Some(256), Some(256), None]);
    }

    #[test]
    fn an_address_keeps_what_it_was_and_only_a_webhook_has_a_secret() {
        let was: Link = serde_json::from_value(json!({ "id": "a", "kind": "webhook", "name": "N", "credential": { "id": "c" } })).unwrap();
        let sent = Address::Webhook.saved(Some(&was), " New ", " https://x.y/z ", "", false);
        assert_eq!((&sent["id"], &sent["credential"], &sent["name"], &sent["endpoint"], &sent["provider"]), (&json!("a"), &json!({ "id": "c" }), &json!("New"), &json!("https://x.y/z"), &Value::Null));
        assert_eq!(Address::Webhook.saved(None, "n", "https://x", "discord_webhook", false)["credential"], Value::Null);
        assert!(Address::Webhook.saved(None, "n", "https://x", "", true)["credential"]["id"].is_string());
        let api = Address::Api.saved(None, "n", "https://x.y/", "", true);
        assert_eq!((&api["endpoint"], &api["credential"]), (&json!("https://x.y"), &Value::Null));
        assert_eq!([secure("https://a"), secure("http://a"), secure("https://"), secure("https://a b")], [true, false, false, false]);
    }
}
