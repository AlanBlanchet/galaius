//! The /v1 answers a galaius UI reads, as their wire shapes (galaius-core's `Bootstrap`, `TranscriptItem`; the
//! conversation list and stream windows). Only the fields a view draws are modelled; every other field is passed over,
//! and a word this client does not know yet reads as `Other` instead of failing the whole answer.

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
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
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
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
#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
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
    /// The PC it ran on (a PC conversation): its stream is read there when the by-id read no longer finds it.
    #[serde(default)]
    pub machine_id: Option<String>,
    /// Its PC was removed from galaius (its lines are read nowhere now), or is not connected.
    #[serde(default)]
    pub pc_removed: bool,
    #[serde(default)]
    pub pc_off: bool,
    #[serde(default)]
    pub agents: Option<u32>,
    /// Why it ended, when it says (`usage_limit`, `capped`, `stopped`…): a row says that, never the vendor's status line.
    #[serde(default)]
    pub ended_why: Option<String>,
}

impl Conversation {
    /// When it last moved: its last line, else its record.
    pub fn moved_at(&self) -> DateTime<Utc> {
        self.last_at.unwrap_or(self.updated_at)
    }
}

/// galaius-core `TranscriptItem` kinds.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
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
#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
pub struct TranscriptItem {
    pub at: f64,
    pub kind: ItemKind,
    pub text: String,
    #[serde(default)]
    pub tool: Option<String>,
    #[serde(default)]
    pub input: String,
    /// His message's own id (a `sent` line): the same message read again is known by it, whatever its clock says.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub message_id: Option<String>,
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
    /// A cold read from inside a long run: the byte its first line starts at, the older page just before it (a PC says
    /// `before`, the mirror `transcript_before`); absent: the run's start is in the window.
    #[serde(default)]
    pub before: Option<i64>,
    #[serde(default)]
    pub transcript_before: Option<i64>,
}

impl StreamWindow {
    /// Where its older lines are asked from (None: it holds the run's start).
    pub fn older(&self) -> Option<i64> {
        self.before.or(self.transcript_before)
    }

    /// Its lines: a cold mirror read says them as `transcript`, every other read as `items`.
    pub fn lines(self) -> Vec<TranscriptItem> {
        if self.items.is_empty() { self.transcript } else { self.items }
    }
}

/// `GET …/{run}/transcript?before=`: the lines just older than a byte, oldest first, and the byte to ask next (None: the
/// run's start).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct TranscriptPage {
    #[serde(default)]
    pub items: Vec<TranscriptItem>,
    #[serde(default)]
    pub before: Option<i64>,
}

/// `GET …/project-conversations/count`: how many rows the list holds in all (its search the same).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
pub struct ConversationCount {
    pub count: u64,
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

    #[test]
    fn a_long_runs_cold_read_says_where_its_older_lines_start_on_either_channel() {
        let pc: StreamWindow = serde_json::from_value(serde_json::json!({"cursor": 247371, "truncated": true, "items": [], "before": 198505})).unwrap();
        let mirror: StreamWindow = serde_json::from_value(serde_json::json!({"cursor": 9, "transcript": [], "transcript_before": 4096})).unwrap();
        let whole: StreamWindow = serde_json::from_value(serde_json::json!({"cursor": 9, "items": [], "before": null})).unwrap();
        assert_eq!((pc.older(), mirror.older(), whole.older()), (Some(198505), Some(4096), None));
        let page: TranscriptPage = serde_json::from_value(serde_json::json!({"items": [{"at": 1.0, "kind": "said", "text": "Appel 25"}], "before": 100346, "selections": {}})).unwrap();
        assert_eq!((page.items.len(), page.before), (1, Some(100346)));
        let first: TranscriptPage = serde_json::from_value(serde_json::json!({"items": [], "before": null})).unwrap();
        assert_eq!(first.before, None);

    }
}
