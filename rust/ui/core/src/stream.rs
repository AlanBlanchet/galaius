//! A conversation followed live: its newest page, then every line past it as the server holds each read until there is
//! news. One thread per followed conversation; it ends when its receiver says so (`deliver` answers false) — the view
//! moved to another conversation, or closed.

use std::time::Duration;

use crate::api::{Channel, TranscriptItem};
use crate::client::{Client, Error};

/// What a follower tells its view, each naming the run it is about (a view that moved on drops the stale ones).
#[derive(Debug, Clone, PartialEq)]
pub enum Update {
    /// Its newest page, the channel it is read on and where its older lines start (None: the page holds its start).
    Opened { run: String, lines: Vec<TranscriptItem>, channel: Channel, older: Option<i64> },
    /// Lines past what it had.
    More { run: String, lines: Vec<TranscriptItem> },
    /// A read failed; the follower tries again after `retry` (None: it stopped).
    Failed { run: String, error: Error, retry: Option<Duration> },
}

/// The wait after the `failures`-th failure in a row: 1, 2, 4 … up to 30 s.
pub fn backoff(failures: u32) -> Duration {
    Duration::from_secs(1u64 << failures.saturating_sub(1).min(5)).min(Duration::from_secs(30))
}

/// Follows `run` until `deliver` answers false or the session ends. Blocking: run it on its own thread.
pub fn follow(client: &Client, workspace: &str, run: &str, mut deliver: impl FnMut(Update) -> bool) {
    let mut failures = 0u32;
    let (channel, mut cursor, mut seen) = loop {
        match client.stream_page(workspace, run) {
            Ok(page) => {
                let channel = Channel::from(page.machine_id);
                let (cursor, seen, older) = (page.events.cursor.unwrap_or(0), page.events.seen.clone(), page.events.older());
                if !deliver(Update::Opened { run: run.into(), lines: page.events.lines(), channel: channel.clone(), older }) {
                    return;
                }
                break (channel, cursor, seen);
            }
            Err(error) => {
                failures += 1;
                let retry = retries(&error).then_some(backoff(failures));
                if !deliver(Update::Failed { run: run.into(), error, retry }) || retry.is_none() {
                    return;
                }
                std::thread::sleep(retry.expect("checked"));
            }
        }
    };
    failures = 0;
    loop {
        match client.stream_after(workspace, &channel, run, cursor, seen.as_deref()) {
            Ok(window) => {
                failures = 0;
                cursor = window.cursor.unwrap_or(cursor);
                seen = window.seen.clone().or(seen);
                let lines = window.lines();
                // An empty answer (the hold ran out) still asks whether the view is there.
                if !deliver(Update::More { run: run.into(), lines }) {
                    return;
                }
            }
            Err(error) => {
                failures += 1;
                let retry = retries(&error).then_some(backoff(failures));
                if !deliver(Update::Failed { run: run.into(), error, retry }) || retry.is_none() {
                    return;
                }
                std::thread::sleep(retry.expect("checked"));
            }
        }
    }
}

/// Whether a failure is worth trying again: a dropped line or a busy server is; a lost session or a gone run is not.
fn retries(error: &Error) -> bool {
    !matches!(error, Error::SignedOut | Error::Refused(400..=404) | Error::Unreadable(_))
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
    fn a_lost_session_or_run_is_not_tried_again() {
        assert!(!retries(&Error::SignedOut));
        assert!(!retries(&Error::Refused(404)));
        assert!(retries(&Error::Refused(502)));
        assert!(retries(&Error::Network("reset".into())));
    }
}
