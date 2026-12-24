//! The lists the server keeps for him (what waits on him, his projects, his connectors): each a row type that says where
//! its list is read (`Listed`). One question asks for any of them (`All`), so a new list is a struct and four lines.

use std::marker::PhantomData;

use chrono::{DateTime, Utc};
use serde::de::DeserializeOwned;
use serde::Deserialize;

use crate::client::{encode, Ask, Body, Error};
use crate::platform::Reply;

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
}

/// An answer that names its rows' field, as the rows.
macro_rules! page {
    ($page:ident { $field:ident } of $row:ty) => {
        #[derive(Debug, Clone, Deserialize)]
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
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Named {
    pub id: String,
    pub name: String,
}

/// One ready answer of an item.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Choice {
    pub key: String,
    pub label: String,
}

/// Where an item stands in its conversation.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Anchor {
    pub run: String,
}

/// What waits on him, or that an agent wants him to see (`GET /v1/workspaces/{w}/for-you`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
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

/// His answer to an item, one press (`POST /v1/news/answer`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Answered {
    pub id: String,
    pub key: String,
    pub workspace: String,
}

impl Ask for Answered {
    type Answer = ();

    fn path(&self) -> String {
        "/news/answer".into()
    }

    fn body(&self) -> Option<Body> {
        Some(Body::Json(serde_json::json!({ "id": self.id, "key": self.key, "workspace": self.workspace })))
    }

    fn read(_: Reply) -> Result<(), Error> {
        Ok(())
    }
}

/// What puts a run in a project: a folder of his, or one thing by its id.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Rule {
    #[serde(default)]
    pub path: Option<String>,
}

/// A project he sees (`GET /v1/workspaces/{w}/projects`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Project {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub rules: Vec<Rule>,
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

/// One kind of action of a connector, and how far agents may take it (`allowed`, `tap`: he is asked first, `off`).
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Reach {
    pub label: String,
    #[serde(default)]
    pub label_fr: Option<String>,
    pub level: String,
}

/// A service his agents may use (`GET /v1/workspaces/{w}/connector-permissions`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Connector {
    pub id: String,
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
}

page!(ConnectorPage { connectors } of Connector);

impl Listed for Connector {
    type Page = ConnectorPage;
    const PATH: &'static str = "connector-permissions";

    fn id(&self) -> &str {
        &self.id
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rows<T: Listed>(answer: serde_json::Value) -> Vec<T> {
        serde_json::from_value::<T::Page>(answer).unwrap().into()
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
        let answer = Answered { id: "a".into(), key: "0".into(), workspace: "w".into() };
        assert_eq!((answer.path().as_str(), answer.body()), ("/news/answer", Some(Body::Json(serde_json::json!({"id": "a", "key": "0", "workspace": "w"})))));
    }
}
