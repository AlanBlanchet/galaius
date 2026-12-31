//! Conversations read ahead of the press, as the platform's page does (its `openAhead`): a row pressed, pointed at, walked
//! to, or among the list's first. The open then starts from the page already read, or joins the read still out, never
//! asking the server twice (visual-critic 02b78485: the window read only once released, 3-4x the page's open).

use std::cell::RefCell;
use std::collections::HashMap;
use std::future::Future;
use std::time::Duration;

use futures_util::future::{FutureExt, LocalBoxFuture, Shared};
use web_time::Instant;

use crate::api::StreamPage;

/// Pages kept at most: a new read past it drops the oldest.
const KEPT: usize = 8;
/// How long a page read ahead opens its conversation. Older, it is read again: the stream follows on from the page's
/// cursor either way, so this bounds only how stale the first frame may be.
const FRESH: Duration = Duration::from_secs(60);

/// One read, awaited by whoever opens its conversation as by the task that runs it: its page, when the server gave one.
pub type Read = Shared<LocalBoxFuture<'static, Option<StreamPage>>>;

#[derive(Default)]
pub struct Ahead {
    reads: RefCell<HashMap<String, (Instant, Read)>>,
}

impl Ahead {
    /// `run`'s first page, read by `read` unless a fresh one is kept or already out: the read to run, if it is a new one.
    pub fn start<F: Future<Output = Option<StreamPage>> + 'static>(&self, run: &str, read: impl FnOnce() -> F) -> Option<Read> {
        self.start_at(run, Instant::now(), read)
    }

    fn start_at<F: Future<Output = Option<StreamPage>> + 'static>(&self, run: &str, now: Instant, read: impl FnOnce() -> F) -> Option<Read> {
        let mut reads = self.reads.borrow_mut();
        if reads.get(run).is_some_and(|(at, _)| now.duration_since(*at) < FRESH) {
            return None;
        }
        if reads.len() >= KEPT {
            if let Some(oldest) = reads.iter().min_by_key(|(_, (at, _))| *at).map(|(run, _)| run.clone()) {
                reads.remove(&oldest);
            }
        }
        let read = read().boxed_local().shared();
        reads.insert(run.to_owned(), (now, read.clone()));
        Some(read)
    }

    /// The page read ahead for `run` (waiting for it while it is out), taken: each read opens its conversation once.
    pub async fn take(&self, run: &str) -> Option<StreamPage> {
        let read = self.reads.borrow_mut().remove(run).filter(|(at, _)| at.elapsed() < FRESH).map(|(_, read)| read)?;
        read.await
    }

    /// Whether a read is still out: the list's own reads wait for it (an open's words first, as the platform's page holds
    /// its other reads until a conversation's words show).
    pub fn out(&self) -> bool {
        self.reads.borrow().values().any(|(_, read)| read.peek().is_none())
    }
}

#[cfg(test)]
#[path = "ahead_test.rs"]
mod tests;
