//! What a galaius view shows, changed only by `State::apply`: whoever draws it (the GPU window, a web canvas later) reads
//! it and sends it events, never edits it.

use crate::api::{Account, Bootstrap, Conversation, TranscriptItem};
use crate::client::Error;
use crate::stream::Update;

#[derive(Debug, Clone, PartialEq)]
pub enum Phase {
    /// Waiting for the browser's answer (or a kept session's first read).
    SigningIn,
    /// Signed in: the list and the conversation show.
    Ready,
    /// Signed in nowhere, and why.
    Failed(Error),
}

/// The followed conversation's stream as last heard.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Live {
    Opening,
    Following,
    Retrying(Error),
    Stopped(Error),
}

#[derive(Debug, Clone, PartialEq)]
pub struct State {
    pub phase: Phase,
    pub account: Option<Account>,
    pub workspace: Option<String>,
    pub conversations: Vec<Conversation>,
    pub selected: Option<String>,
    pub lines: Vec<TranscriptItem>,
    pub live: Live,
    /// The list's last read failure, shown beside it while the rows it had stay.
    pub list_error: Option<Error>,
    /// While he points at the list, a new read keeps the rows where they are (new ones on top) instead of re-sorting
    /// them under the pointer.
    pub hold_order: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Event {
    SignedIn(Bootstrap),
    SignInFailed(Error),
    Listed(Result<Vec<Conversation>, Error>),
    Selected(String),
    Stream(Update),
}

/// What the view must start after an event (the state never runs anything itself).
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Effect {
    None,
    /// Read the list (now, and on from there).
    List,
    /// Follow this run (any follower of another one ends).
    Follow(String),
    /// The session is gone: sign in again.
    SignIn,
}

impl Default for State {
    fn default() -> Self {
        Self { phase: Phase::SigningIn, account: None, workspace: None, conversations: Vec::new(), selected: None, lines: Vec::new(), live: Live::Opening, list_error: None, hold_order: false }
    }
}

impl State {
    pub fn apply(&mut self, event: Event) -> Effect {
        match event {
            Event::SignedIn(bootstrap) => {
                self.phase = Phase::Ready;
                self.workspace = Some(bootstrap.current_workspace_id);
                self.account = Some(bootstrap.account);
                Effect::List
            }
            Event::SignInFailed(error) => {
                self.phase = Phase::Failed(error);
                Effect::None
            }
            Event::Listed(Err(Error::SignedOut)) | Event::Stream(Update::Failed { error: Error::SignedOut, .. }) => {
                self.phase = Phase::SigningIn;
                Effect::SignIn
            }
            Event::Listed(Err(error)) => {
                self.list_error = Some(error);
                Effect::None
            }
            Event::Listed(Ok(mut conversations)) => {
                self.list_error = None;
                conversations.sort_by_key(|conversation| std::cmp::Reverse(conversation.moved_at()));
                if self.hold_order {
                    let place = |run: &str| self.conversations.iter().position(|kept| kept.run_id == run);
                    // Stable: the new ones (no place yet) stay first, newest first; the kept ones keep their order.
                    conversations.sort_by_key(|conversation| place(&conversation.run_id).map_or(0, |at| at + 1));
                }
                self.conversations = conversations;
                // A first list opens the conversation at work, else the newest.
                match &self.selected {
                    Some(_) => Effect::None,
                    None => {
                        let first = self.conversations.iter().find(|conversation| !conversation.state.ended()).or(self.conversations.first());
                        first.map(|conversation| conversation.run_id.clone()).map_or(Effect::None, |run| self.apply(Event::Selected(run)))
                    }
                }
            }
            Event::Selected(run) => {
                if self.selected.as_deref() == Some(run.as_str()) {
                    return Effect::None;
                }
                self.selected = Some(run.clone());
                self.lines.clear();
                self.live = Live::Opening;
                Effect::Follow(run)
            }
            Event::Stream(update) => {
                let about = match &update {
                    Update::Opened { run, .. } | Update::More { run, .. } | Update::Failed { run, .. } => run,
                };
                if self.selected.as_deref() != Some(about.as_str()) {
                    return Effect::None; // a follower of a conversation he left
                }
                match update {
                    Update::Opened { lines, .. } => {
                        self.lines = lines;
                        self.live = Live::Following;
                    }
                    Update::More { lines, .. } => {
                        self.lines.extend(lines);
                        self.live = Live::Following;
                    }
                    Update::Failed { error, retry: Some(_), .. } => self.live = Live::Retrying(error),
                    Update::Failed { error, retry: None, .. } => self.live = Live::Stopped(error),
                }
                Effect::None
            }
        }
    }

    /// The conversations every word of `query` is found in (its title or last line, any case), in list order: their
    /// indexes. An empty query keeps every one.
    pub fn matching(&self, query: &str) -> Vec<usize> {
        let words: Vec<String> = query.split_whitespace().map(folded).collect();
        (0..self.conversations.len())
            .filter(|&index| {
                let row = &self.conversations[index];
                let said = folded(&format!("{}\n{}", row.title, row.last));
                words.iter().all(|word| said.contains(word.as_str()))
            })
            .collect()
    }

    /// The conversation `step` rows below (or above) the open one among `shown`, the first when none is open.
    pub fn neighbour(&self, shown: &[usize], step: isize) -> Option<String> {
        let at = self.selected.as_deref().and_then(|run| shown.iter().position(|&index| self.conversations[index].run_id == run));
        let next = match at {
            Some(at) => (at as isize + step).clamp(0, shown.len() as isize - 1) as usize,
            None => 0,
        };
        shown.get(next).map(|&index| self.conversations[index].run_id.clone())
    }

    pub fn selected_conversation(&self) -> Option<&Conversation> {
        let run = self.selected.as_deref()?;
        self.conversations.iter().find(|conversation| conversation.run_id == run)
    }
}

/// Words as search compares them: lower case, accents dropped (« Déploiement » is found by « deploiement »).
pub fn folded(words: &str) -> String {
    words
        .to_lowercase()
        .chars()
        .map(|letter| match letter {
            'à' | 'â' | 'ä' | 'á' | 'ã' => 'a',
            'é' | 'è' | 'ê' | 'ë' => 'e',
            'î' | 'ï' | 'í' | 'ì' => 'i',
            'ô' | 'ö' | 'ó' | 'ò' | 'õ' => 'o',
            'ù' | 'û' | 'ü' | 'ú' => 'u',
            'ç' => 'c',
            'ÿ' => 'y',
            'ñ' => 'n',
            other => other,
        })
        .collect::<String>()
        .replace('œ', "oe")
        .replace('æ', "ae")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::api::{ItemKind, RunState};
    use chrono::{TimeZone, Utc};

    fn row(run: &str, state: RunState, minute: u32) -> Conversation {
        let at = Utc.with_ymd_and_hms(2026, 12, 1, 10, minute, 0).unwrap();
        Conversation { run_id: run.into(), title: run.into(), state, started_at: at, updated_at: at, last: String::new(), last_at: None, machine_name: None, agents: None }
    }

    fn line(text: &str) -> TranscriptItem {
        TranscriptItem { at: 0.0, kind: ItemKind::Said, text: text.into(), tool: None, input: String::new() }
    }

    #[test]
    fn the_first_list_opens_the_conversation_at_work_newest_first() {
        let mut state = State::default();
        let effect = state.apply(Event::Listed(Ok(vec![row("old-working", RunState::Working, 1), row("new-done", RunState::Done, 9)])));
        assert_eq!(effect, Effect::Follow("old-working".into()));
        assert_eq!(state.conversations[0].run_id, "new-done");
        assert_eq!(state.apply(Event::Listed(Ok(vec![row("x", RunState::Working, 5)]))), Effect::None);
    }

    #[test]
    fn search_keeps_rows_holding_every_word_and_the_arrows_walk_them() {
        let mut state = State::default();
        let mut deploy = row("a", RunState::Done, 3);
        deploy.title = "Déploie la release".into();
        let mut logs = row("b", RunState::Done, 2);
        logs.last = "Lu les LOGS du serveur".into();
        state.apply(Event::Listed(Ok(vec![deploy, logs, row("c", RunState::Done, 1)])));
        assert_eq!(state.matching(""), [0, 1, 2]);
        assert_eq!(state.matching("logs SERVEUR"), [1]);
        assert_eq!(state.matching("déploie logs"), Vec::<usize>::new());
        assert_eq!(state.matching("DEPLOIE"), [0]);
        let all = state.matching("");
        assert_eq!(state.selected.as_deref(), Some("a"));
        assert_eq!(state.neighbour(&all, 1).as_deref(), Some("b"));
        assert_eq!(state.neighbour(&all, -1).as_deref(), Some("a"));
        assert_eq!(state.neighbour(&all, 9).as_deref(), Some("c"));
        assert_eq!(state.neighbour(&[], 1), None);
        assert_eq!(state.neighbour(&state.matching("logs"), 1).as_deref(), Some("b")); // the open one filtered out: the first shown
    }

    #[test]
    fn a_held_list_keeps_its_rows_in_place_and_puts_new_ones_first() {
        let mut state = State::default();
        state.apply(Event::Listed(Ok(vec![row("a", RunState::Done, 3), row("b", RunState::Done, 2)])));
        state.hold_order = true;
        state.apply(Event::Listed(Ok(vec![row("a", RunState::Done, 3), row("b", RunState::Working, 9), row("new", RunState::Working, 8)])));
        assert_eq!(state.conversations.iter().map(|row| row.run_id.as_str()).collect::<Vec<_>>(), ["new", "a", "b"]);
        assert_eq!(state.conversations[2].state, RunState::Working); // its news is taken, its place kept
        state.hold_order = false;
        state.apply(Event::Listed(Ok(vec![row("a", RunState::Done, 3), row("b", RunState::Working, 9), row("new", RunState::Working, 8)])));
        assert_eq!(state.conversations[0].run_id, "b");
    }

    #[test]
    fn an_empty_list_opens_nothing() {
        let mut state = State::default();
        assert_eq!(state.apply(Event::Listed(Ok(vec![]))), Effect::None);
        assert_eq!(state.selected, None);
    }

    #[test]
    fn stream_lines_of_a_left_conversation_are_dropped() {
        let mut state = State::default();
        state.apply(Event::Selected("a".into()));
        state.apply(Event::Stream(Update::Opened { run: "a".into(), lines: vec![line("1")] }));
        assert_eq!(state.apply(Event::Selected("b".into())), Effect::Follow("b".into()));
        state.apply(Event::Stream(Update::More { run: "a".into(), lines: vec![line("late")] }));
        assert!(state.lines.is_empty());
        state.apply(Event::Stream(Update::Opened { run: "b".into(), lines: vec![line("b1")] }));
        state.apply(Event::Stream(Update::More { run: "b".into(), lines: vec![line("b2")] }));
        assert_eq!(state.lines.iter().map(|item| item.text.as_str()).collect::<Vec<_>>(), ["b1", "b2"]);
        assert_eq!(state.apply(Event::Selected("b".into())), Effect::None);
    }

    #[test]
    fn a_lost_session_asks_for_a_sign_in_and_a_failed_list_keeps_its_rows() {
        let mut state = State::default();
        state.apply(Event::Listed(Ok(vec![row("a", RunState::Done, 1)])));
        assert_eq!(state.apply(Event::Listed(Err(Error::Refused(502)))), Effect::None);
        assert_eq!((state.conversations.len(), state.list_error.is_some()), (1, true));
        assert_eq!(state.apply(Event::Listed(Err(Error::SignedOut))), Effect::SignIn);
        assert_eq!(state.phase, Phase::SigningIn);
    }

    #[test]
    fn a_retrying_then_stopped_stream_says_so() {
        let mut state = State::default();
        state.apply(Event::Selected("a".into()));
        state.apply(Event::Stream(Update::Failed { run: "a".into(), error: Error::Network("x".into()), retry: Some(std::time::Duration::from_secs(1)) }));
        assert!(matches!(state.live, Live::Retrying(_)));
        state.apply(Event::Stream(Update::Failed { run: "a".into(), error: Error::Refused(404), retry: None }));
        assert!(matches!(state.live, Live::Stopped(_)));
    }
}
