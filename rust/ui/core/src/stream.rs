//! A conversation followed live: its newest page, then every line past it as the server holds each read until there is
//! news. It ends with the task that runs it (the view moved to another conversation), or when `deliver` answers false (the
//! view closed).

use std::time::Duration;

use crate::api::{Channel, Next, Stage, StreamPage, StreamWindow, TranscriptItem};
use crate::client::{Client, Error};
use crate::platform::{Clock, Platform};

/// What a follower tells its view, each naming the run it is about (a view that moved on drops the stale ones).
#[derive(Debug, Clone, PartialEq)]
pub enum Update {
    /// Its newest page, the channel it is read on and where its older lines start (None: the page holds its start).
    Opened { run: String, lines: Vec<TranscriptItem>, messages: Vec<Stage>, channel: Channel, older: Option<i64> },
    /// Its newest page as an earlier read left it: shown while the server is asked.
    Kept { run: String, lines: Vec<TranscriptItem> },
    /// Lines past what it had, and where his messages stand.
    More { run: String, lines: Vec<TranscriptItem>, messages: Vec<Stage> },
    /// A read failed; the follower tries again after `retry` (None: it stopped).
    Failed { run: String, error: Error, retry: Option<Duration> },
}

/// The wait after the `failures`-th failure in a row: 1, 2, 4 … up to 30 s.
pub fn backoff(failures: u32) -> Duration {
    Duration::from_secs(1u64 << failures.saturating_sub(1).min(5)).min(Duration::from_secs(30))
}

/// Follows `run` until `deliver` answers false or the session ends. `first`: its first page, when it was read ahead of the
/// press (`ahead`).
pub async fn follow<P: Platform>(client: Client<P>, clock: impl Clock, workspace: String, run: String, machine: Option<String>, first: Option<StreamPage>, deliver: impl Fn(Update) -> bool) {
    let mut failures = 0u32;
    let mut first = first;
    // The channel it is read on, once its first page answered, and what the next read is asked from.
    let mut place: Option<(Channel, i64, Option<String>)> = None;
    loop {
        let read = match (&place, first.take()) {
            (None, Some(page)) => Ok(Update::opened(&run, page, &mut place)),
            (None, None) => client.clone().first_page(workspace.clone(), run.clone(), machine.clone()).await.map(|page| Update::opened(&run, page, &mut place)),
            (Some((channel, cursor, seen)), _) => {
                let ask = Next { workspace: workspace.clone(), channel: channel.clone(), run: run.clone(), cursor: *cursor, seen: seen.clone() };
                client.ask(ask).await.map(|window| Update::next(&run, window, &mut place))
            }
        };
        let (update, rest) = match read {
            // An empty answer (the hold ran out) still asks whether the view is there.
            Ok(update) => {
                failures = 0;
                (update, None)
            }
            Err(error) => {
                failures += 1;
                let retry = retries(&error).then_some(backoff(failures));
                (Update::Failed { run: run.clone(), error, retry }, Some(retry))
            }
        };
        if !deliver(update) {
            return;
        }
        match rest {
            None => {}
            Some(Some(retry)) => clock.rest(retry).await,
            Some(None) => return,
        }
    }
}

impl Update {
    /// `run`'s newest page, its next read asked from `place` on.
    fn opened(run: &str, mut page: StreamPage, place: &mut Option<(Channel, i64, Option<String>)>) -> Self {
        let channel = Channel::from(page.machine_id);
        *place = Some((channel.clone(), page.events.cursor.unwrap_or(0), page.events.seen.clone()));
        Self::Opened { run: run.into(), older: page.events.older(), messages: std::mem::take(&mut page.events.messages), lines: page.events.lines(true), channel }
    }

    /// The lines a held read brought. A cursor that moved back: the run's record was written again shorter (a resumed run)
    /// and the PC read it from its start, with no word of it (visual-critic 7595fe80: « 150 nouvelles lignes » of 135).
    /// Those lines are the whole stream again, never lines past what is shown.
    fn next(run: &str, mut window: StreamWindow, place: &mut Option<(Channel, i64, Option<String>)>) -> Self {
        let messages = std::mem::take(&mut window.messages);
        let Some((channel, cursor, seen)) = place.as_mut() else { return Self::More { run: run.into(), lines: window.lines(false), messages } };
        let restarted = restarted(*cursor, window.cursor);
        *cursor = window.cursor.unwrap_or(*cursor);
        *seen = window.seen.clone().or(seen.take());
        if restarted {
            Self::Opened { run: run.into(), older: window.older(), lines: window.lines(true), messages, channel: channel.clone() }
        } else {
            Self::More { run: run.into(), lines: window.lines(false), messages }
        }
    }
}

/// Whether a held read started the stream over: its cursor is behind the one it was asked from.
fn restarted(asked: i64, read: Option<i64>) -> bool {
    read.is_some_and(|read| read < asked)
}

/// Whether a failure is worth trying again: a dropped line or a busy server is; a lost session or a gone run is not.
fn retries(error: &Error) -> bool {
    !matches!((error.status(), error), (Some(400..=404), _) | (_, Error::Unreadable(_)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn backoff_doubles_up_to_thirty_seconds() {
        let waits: Vec<u64> = (1..=8).map(|failures| backoff(failures).as_secs()).collect();
        assert_eq!(waits, [1, 2, 4, 8, 16, 30, 30, 30]);
    }

    #[test]
    fn a_cursor_moving_back_starts_the_stream_over() {
        assert!(restarted(247_371, Some(11_799)));
        assert!(!restarted(247_371, Some(247_371)) && !restarted(247_371, Some(250_000)) && !restarted(247_371, None));
    }

    #[test]
    fn a_followed_run_asks_on_from_where_its_last_answer_ended() {
        let window = |cursor: i64, seen: Option<&str>| StreamWindow { cursor: Some(cursor), items: vec![], transcript: vec![], seen: seen.map(str::to_owned), messages: vec![], before: None, transcript_before: None };
        let mut place = None;
        assert!(matches!(Update::opened("r", StreamPage { run_id: String::new(), machine_id: Some("m".into()), events: window(9, Some("s1")) }, &mut place), Update::Opened { .. }));
        assert_eq!(place, Some((Channel::Pc("m".into()), 9, Some("s1".into()))));
        assert!(matches!(Update::next("r", window(12, None), &mut place), Update::More { .. }));
        assert_eq!(place, Some((Channel::Pc("m".into()), 12, Some("s1".into()))), "a read without a mark keeps the last one");
        assert!(matches!(Update::next("r", window(3, Some("s2")), &mut place), Update::Opened { .. }), "read again from its start");
        assert_eq!(place, Some((Channel::Pc("m".into()), 3, Some("s2".into()))));
    }

    #[test]
    fn a_lost_session_or_run_is_not_tried_again() {
        assert!(!retries(&Error::SignedOut));
        assert!(!retries(&Error::Refused(404.into())));
        assert!(retries(&Error::Refused(502.into())));
        assert!(retries(&Error::Network("reset".into())));
    }
}
