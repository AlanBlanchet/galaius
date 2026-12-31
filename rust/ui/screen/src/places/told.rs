//! What the server says of what he asked, as the lists of a project show it.

use std::collections::BTreeMap;

use chrono::{DateTime, Utc};
use galaius_ui_core::read::Read;

/// Where a request stands.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Read)]
#[serde(rename_all = "snake_case")]
pub enum Stands {
    #[default]
    NotStarted,
    NotShipped,
    Blocked,
    Building,
    Deploying,
    Live,
    Answered,
    Closed,
    /// One this program does not know yet.
    #[serde(other)]
    Other,
}

/// The columns of a board, in their order.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Lane {
    Yours,
    Todo,
    Doing,
    Done,
}

impl Lane {
    pub const ALL: [Self; 4] = [Self::Yours, Self::Todo, Self::Doing, Self::Done];
}

impl Stands {
    pub fn lane(self) -> Lane {
        match self {
            Self::Blocked => Lane::Yours,
            Self::NotStarted | Self::NotShipped | Self::Other => Lane::Todo,
            Self::Building | Self::Deploying => Lane::Doing,
            Self::Live | Self::Answered | Self::Closed => Lane::Done,
        }
    }
}

/// What holds an agent back.
#[derive(Debug, Clone, Default, PartialEq, Read)]
#[serde(default)]
pub struct Pause {
    pub cause: Option<String>,
    pub asked_at: Option<DateTime<Utc>>,
}

#[derive(Debug, Clone, Default, PartialEq, Read)]
#[serde(default)]
pub struct Maker {
    pub label: String,
    pub label_fr: String,
    pub paused: Option<Pause>,
}

/// A request of his, as its card shows it (`GET …/projects/{p}/asks?cards=1`).
#[derive(Debug, Clone, PartialEq, Read)]
pub struct Card {
    pub id: String,
    pub title: String,
    pub state: Stands,
    /// Since when it stands so; when he asked it last, and how many times he did.
    #[serde(default)]
    pub since: Option<DateTime<Utc>>,
    pub last_asked: DateTime<Utc>,
    #[serde(default)]
    pub times: usize,
    #[serde(default)]
    pub by: Vec<Maker>,
    #[serde(default)]
    pub blocked_on: String,
    #[serde(default)]
    pub done: String,
    #[serde(default)]
    pub dropped: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Read)]
#[serde(default)]
pub struct Cards {
    pub asks: Vec<Card>,
}

/// One time he asked it: when, his words, where.
#[derive(Debug, Clone, PartialEq, Read)]
pub struct Raise {
    pub at: DateTime<Utc>,
    #[serde(default)]
    pub words: String,
    #[serde(default)]
    pub conversation: Option<String>,
}

/// A request, whole (`GET …/asks?ask={id}`).
#[derive(Debug, Clone, PartialEq, Read)]
pub struct Request {
    pub id: String,
    pub title: String,
    #[serde(default)]
    pub raised: Vec<Raise>,
    #[serde(default)]
    pub evidence: Option<Evidence>,
}

/// Where its work shows.
#[derive(Debug, Clone, Default, PartialEq, Read)]
#[serde(default)]
pub struct Evidence {
    pub conversation: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Read)]
#[serde(default)]
pub struct Requests {
    pub asks: Vec<Request>,
}

/// His reply on a card: it leaves with his next message (`GET /v1/news/replies`).
#[derive(Debug, Clone, PartialEq, Read)]
pub struct Reply {
    pub ask: String,
    #[serde(default)]
    pub answer: String,
    /// When a message of his took it; None: it waits.
    #[serde(default)]
    pub left_at: Option<DateTime<Utc>>,
    /// The key he answered with; None: his own words.
    #[serde(default)]
    pub pressed: Option<String>,
}

#[derive(Debug, Clone, Default, PartialEq, Read)]
#[serde(default)]
pub struct Replies {
    pub replies: Vec<Reply>,
    /// The step a request still waits on though he is done with it, and since when.
    pub dealt: BTreeMap<String, DateTime<Utc>>,
}

/// Seconds since 1970.
pub fn seconds(at: DateTime<Utc>) -> f64 {
    at.timestamp_millis() as f64 / 1000.0
}
