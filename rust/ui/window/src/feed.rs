//! A list the server keeps for him, read again and again and held here: the screens draw it, the places count it.

use std::time::Duration;

use futures_util::FutureExt as _;
use galaius_ui_core::client::Error;
use galaius_ui_core::lists::{All, Listed};
use gpui_kit::*;

use crate::view::HisReads;

/// How often a list is read again.
const EVERY: Duration = Duration::from_secs(20);

/// The session it read with is over.
pub struct Over;

pub struct Feed<T> {
    reads: Option<HisReads>,
    /// None: not read yet.
    rows: Option<Vec<T>>,
    error: Option<Error>,
    /// Its rows are the ones kept from an earlier start: the server has not said yet what they are now.
    aged: bool,
    /// The rows he sent away and where they stood, until the server says so too: a read meanwhile still holds them.
    leaving: Vec<(usize, T)>,
    reading: Task<()>,
}

impl<T: Listed> EventEmitter<Over> for Feed<T> {}

impl<T: Listed> Feed<T> {
    pub fn new() -> Self {
        Self { reads: None, rows: None, error: None, aged: false, leaving: Vec::new(), reading: Task::ready(()) }
    }

    pub fn rows(&self) -> &[T] {
        self.rows.as_deref().unwrap_or_default()
    }

    pub fn known(&self) -> bool {
        self.rows.is_some()
    }

    pub fn aged(&self) -> bool {
        self.aged
    }

    pub fn error(&self) -> Option<&Error> {
        self.error.as_ref()
    }

    pub fn reads(&self) -> Option<&HisReads> {
        self.reads.as_ref()
    }

    /// How many of its rows wait on him.
    pub fn waiting(&self) -> usize {
        self.rows().iter().filter(|row| row.waits()).count()
    }

    /// Not read yet: the rows its server said last stand meanwhile, when they are kept.
    pub fn stand(&mut self, reads: &HisReads, cx: &mut Context<Self>) {
        if self.rows.is_some() {
            return;
        }
        if let Some(Ok(rows)) = reads.kept().ask(All::<T>::of(reads.workspace())).now_or_never() {
            (self.rows, self.aged) = (Some(rows.into()), true);
            cx.notify();
        }
    }

    /// Read now, and `again` and again (else that once). Another person's rows are gone at once.
    pub fn follow(&mut self, reads: HisReads, again: bool, cx: &mut Context<Self>) {
        if self.reads.as_ref().is_some_and(|held| held.workspace() != reads.workspace()) {
            self.rows = None;
        }
        self.stand(&reads, cx);
        self.reads = Some(reads.clone());
        self.reading = cx.spawn(async move |feed, cx| loop {
            let read = reads.ask(All::<T>::of(reads.workspace())).await;
            let over = matches!(read, Err(Error::SignedOut));
            if feed.update(cx, |feed, cx| feed.read(read.map(Into::into), cx)).is_err() || over || !again {
                return;
            }
            cx.background_executor().timer(EVERY).await;
        });
    }

    pub fn read(&mut self, read: Result<Vec<T>, Error>, cx: &mut Context<Self>) {
        match read {
            Ok(mut rows) => {
                let aged = std::mem::take(&mut self.aged);
                rows.retain(|row| self.leaving.iter().all(|(_, left)| left.id() != row.id()));
                if self.error.take().is_none() && self.rows.as_ref() == Some(&rows) && !aged {
                    return;
                }
                self.rows = Some(rows);
            }
            Err(Error::SignedOut) => return cx.emit(Over),
            // The rows it had stay.
            Err(error) => self.error = Some(error),
        }
        cx.notify();
    }

    /// Row `id` is gone from here at his press, before the server's answer (`settled`, or `stays`).
    pub fn leaves(&mut self, id: &str, cx: &mut Context<Self>) {
        let Some(rows) = self.rows.as_mut() else { return };
        if let Some(at) = rows.iter().position(|row| row.id() == id) {
            self.leaving.push((at, rows.remove(at)));
            cx.notify();
        }
    }

    /// The server kept row `id`: back where it stood, and why is said.
    pub fn stays(&mut self, id: &str, error: Error, cx: &mut Context<Self>) {
        if let Some((at, row)) = self.leaving.iter().position(|(_, row)| row.id() == id).map(|at| self.leaving.remove(at)) {
            let rows = self.rows.get_or_insert_default();
            rows.insert(at.min(rows.len()), row);
        }
        self.error = Some(error);
        cx.notify();
    }

    /// Row `id` waits no more: gone at once, the list read again.
    pub fn settled(&mut self, id: &str, cx: &mut Context<Self>) {
        self.leaving.retain(|(_, row)| row.id() != id);
        self.rows.iter_mut().for_each(|rows| rows.retain(|row| row.id() != id));
        if let Some(reads) = self.reads.clone() {
            self.follow(reads, true, cx);
        }
        cx.notify();
    }
}
