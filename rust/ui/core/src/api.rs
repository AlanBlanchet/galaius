//! The /v1 answers a galaius UI reads, as their wire shapes (galaius-core's `Bootstrap`, `TranscriptItem`; the
//! conversation list and stream windows). Only the fields a view draws are modelled; every other field is passed over,
//! and a word this client does not know yet reads as `Other` instead of failing the whole answer.

use chrono::{DateTime, Utc};
use serde::Deserialize;

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Account {
    pub account_id: String,
    pub email: String,
    #[serde(default)]
    pub display_name: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Workspace {
    pub workspace_id: String,
    pub name: String,
}

/// `GET /v1/bootstrap`.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Bootstrap {
    pub account: Account,
    pub workspaces: Vec<Workspace>,
    pub current_workspace_id: String,
    pub csrf_token: String,
    pub session_expires_at: DateTime<Utc>,
}

/// galaius-core `RunState`: how every reader says where a run stands.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum RunState {
    Working,
    Waiting,
    Done,
    Failed,
    Stopped,
    Lost,
    #[serde(other)]
    Other,
}

impl RunState {
    pub fn ended(self) -> bool {
        matches!(self, Self::Done | Self::Failed | Self::Stopped | Self::Lost)
    }
}

/// One row of `GET /v1/workspaces/{w}/project-conversations`.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Conversation {
    pub run_id: String,
    pub title: String,
    pub state: RunState,
    pub started_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
    #[serde(default)]
    pub last: String,
    #[serde(default)]
    pub last_at: Option<DateTime<Utc>>,
    #[serde(default)]
    pub machine_name: Option<String>,
    #[serde(default)]
    pub agents: Option<u32>,
}

impl Conversation {
    /// When it last moved: its last line, else its record.
    pub fn moved_at(&self) -> DateTime<Utc> {
        self.last_at.unwrap_or(self.updated_at)
    }
}

/// galaius-core `TranscriptItem` kinds.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ItemKind {
    Said,
    Final,
    Stated,
    Step,
    Sent,
    Check,
    Error,
    Compacted,
    #[serde(other)]
    Other,
}

/// galaius-core `TranscriptItem`: one line of a run as a person reads it.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct TranscriptItem {
    pub at: f64,
    pub kind: ItemKind,
    pub text: String,
    #[serde(default)]
    pub tool: Option<String>,
    #[serde(default)]
    pub input: String,
}

/// A window of a run's stream: a PC's, or the mirror's (whose cold read says its lines as `transcript`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct StreamWindow {
    #[serde(default)]
    pub cursor: Option<i64>,
    #[serde(default)]
    pub items: Vec<TranscriptItem>,
    #[serde(default)]
    pub transcript: Vec<TranscriptItem>,
    #[serde(default)]
    pub seen: Option<String>,
}

impl StreamWindow {
    /// Its lines: a cold mirror read says them as `transcript`, every other read as `items`.
    pub fn lines(self) -> Vec<TranscriptItem> {
        if self.items.is_empty() { self.transcript } else { self.items }
    }
}

/// `GET /v1/workspaces/{w}/project-conversations/{run}/events?page=`: the first window, and the channel that answered it
/// (`machine_id`: one of his PCs; null: the server's mirror).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct StreamPage {
    #[serde(default)]
    pub machine_id: Option<String>,
    pub events: StreamWindow,
}

/// Where a run's stream is read on after its first window.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Channel {
    Pc(String),
    Mirror,
}

impl From<Option<String>> for Channel {
    fn from(machine: Option<String>) -> Self {
        machine.map_or(Self::Mirror, Self::Pc)
    }
}

/// `POST /v1/auth/window/token`.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct WindowSession {
    pub token: String,
    pub cookie: String,
    pub csrf_token: String,
    pub session_expires_at: DateTime<Utc>,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_conversation_row_reads_with_unknown_fields_and_a_new_state_word() {
        let row: Conversation = serde_json::from_value(serde_json::json!({
            "run_id": "r1", "kind": "pc", "title": "T", "status": "working", "state": "paused-later", "started_at": "2026-12-01T10:00:00Z",
            "updated_at": "2026-12-01T10:05:00+00:00", "projects": [], "author": null, "agents": 3
        }))
        .unwrap();
        assert_eq!(row.state, RunState::Other);
        assert_eq!(row.moved_at().to_rfc3339(), "2026-12-01T10:05:00+00:00");
        assert_eq!(row.agents, Some(3));
    }

    #[test]
    fn a_cold_mirror_window_reads_its_transcript_and_a_pc_window_its_items() {
        let item = serde_json::json!({"at": 1.0, "kind": "said", "text": "hello"});
        let mirror: StreamPage = serde_json::from_value(serde_json::json!({"machine_id": null, "held_at": null,
            "events": {"run_id": "r", "cursor": 10, "transcript": [item], "items": [], "messages": [], "seen": ""}})).unwrap();
        assert_eq!(Channel::from(mirror.machine_id.clone()), Channel::Mirror);
        assert_eq!(mirror.events.lines().len(), 1);
        let pc: StreamPage = serde_json::from_value(serde_json::json!({"machine_id": "m1", "held_at": null,
            "events": {"run_id": "r", "cursor": 3, "truncated": false, "items": [item, {"at": 2.0, "kind": "step", "text": "", "tool": "Bash", "input": "ls"}]}})).unwrap();
        assert_eq!(Channel::from(pc.machine_id.clone()), Channel::Pc("m1".into()));
        let lines = pc.events.lines();
        assert_eq!((lines.len(), lines[1].kind, lines[1].tool.as_deref()), (2, ItemKind::Step, Some("Bash")));
    }
}
