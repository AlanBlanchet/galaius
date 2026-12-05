//! Conversations read ahead of the press, as the platform's page does (its `openAhead`): a row pressed, pointed at, walked
//! to, or among the list's first. The open then starts from the page already read, or joins the read still out, never
//! asking the server twice (visual-critic 02b78485: the window read only once released, 3-4x the page's open).

use std::collections::HashMap;
use std::sync::{Arc, Condvar, Mutex, PoisonError};
use std::time::{Duration, Instant};

use crate::api::StreamPage;
use crate::client::Client;

/// Pages kept at most: a new read past it drops the oldest.
const KEPT: usize = 8;
/// How long a page read ahead opens its conversation. Older, it is read again: the stream follows on from the page's
/// cursor either way, so this bounds only how stale the first frame may be.
const FRESH: Duration = Duration::from_secs(60);

/// One read: out (`None`) or answered (`Some`, its page when the server gave one).
struct Read {
    at: Instant,
    page: Mutex<Option<Option<StreamPage>>>,
    answered: Condvar,
}

impl Read {
    fn answer(&self, page: Option<StreamPage>) {
        *self.page.lock().unwrap_or_else(PoisonError::into_inner) = Some(page);
        self.answered.notify_all();
    }

    /// Its page, once answered (the read's own timeout bounds the wait).
    fn wait(&self) -> Option<StreamPage> {
        let mut page = self.page.lock().unwrap_or_else(PoisonError::into_inner);
        while page.is_none() {
            page = self.answered.wait(page).unwrap_or_else(PoisonError::into_inner);
        }
        page.take().flatten()
    }
}

#[derive(Default)]
pub struct Ahead {
    reads: Mutex<HashMap<String, Arc<Read>>>,
}

impl Ahead {
    /// `run`'s first page read on a thread of its own, unless a fresh one is kept or already out.
    pub fn start(&self, client: &Client, workspace: &str, run: &str, machine: Option<&str>) {
        let read = {
            let mut reads = self.reads.lock().unwrap_or_else(PoisonError::into_inner);
            if reads.get(run).is_some_and(|read| read.at.elapsed() < FRESH) {
                return;
            }
            if reads.len() >= KEPT {
                if let Some(oldest) = reads.iter().min_by_key(|(_, read)| read.at).map(|(run, _)| run.clone()) {
                    reads.remove(&oldest);
                }
            }
            let read = Arc::new(Read { at: Instant::now(), page: Mutex::new(None), answered: Condvar::new() });
            reads.insert(run.to_owned(), read.clone());
            read
        };
        let (client, workspace, run, machine) = (client.clone(), workspace.to_owned(), run.to_owned(), machine.map(str::to_owned));
        std::thread::spawn(move || {
            // Answered whatever happens: an open joining this read waits for its answer.
            let page = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| client.stream_page(&workspace, &run, machine.as_deref()).ok()));
            read.answer(page.ok().flatten());
        });
    }

    /// The page read ahead for `run` (waiting for it while it is out), taken: each read opens its conversation once.
    pub fn take(&self, run: &str) -> Option<StreamPage> {
        let read = self.reads.lock().unwrap_or_else(PoisonError::into_inner).remove(run)?;
        if read.at.elapsed() >= FRESH {
            return None;
        }
        read.wait()
    }

    /// Whether a read is still out: the list's own reads wait for it (an open's words first, as the platform's page holds
    /// its other reads until a conversation's words show).
    pub fn out(&self) -> bool {
        self.reads.lock().unwrap_or_else(PoisonError::into_inner).values().any(|read| read.page.lock().unwrap_or_else(PoisonError::into_inner).is_none())
    }

    /// A page as if read ahead (tests).
    #[cfg(test)]
    fn keep(&self, run: &str, page: Option<StreamPage>, at: Instant) {
        let read = Arc::new(Read { at, page: Mutex::new(Some(page)), answered: Condvar::new() });
        self.reads.lock().unwrap().insert(run.to_owned(), read);
    }
}

#[cfg(test)]
#[path = "ahead_test.rs"]
mod tests;
