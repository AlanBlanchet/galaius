//! The last answer of each read, kept where the session is: a screen opens on it at once while the server is asked again,
//! and an answer that has not changed is not sent twice (its version is named, the server says « unchanged »). It is his
//! alone: under his account and his language, gone with his session (`Session::end`).

use std::collections::hash_map::DefaultHasher;
use std::collections::HashMap;
use std::hash::{Hash, Hasher};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use crate::client::{Error, Server};
use crate::platform::{Reply, Store, UNCHANGED};
use crate::words::Language;

/// The largest answer kept.
const LARGEST: usize = 2 << 20;
/// An answer nothing asked again for this long is forgotten.
const LASTS: Duration = Duration::from_secs(14 * 24 * 3600);

/// What was last kept of a read: the version its server gave it, and its bytes, told apart by their sum.
#[derive(Clone, Default)]
struct Last {
    version: Option<String>,
    sum: u64,
}

/// One person's answers.
#[derive(Clone)]
pub struct Shelf<S> {
    store: S,
    folder: String,
    owner: String,
    /// Says whose the kept answers are. Gone with the session: an answer still on its way is not kept after it.
    mark: String,
    last: Arc<Mutex<HashMap<String, Last>>>,
}

/// The place of one read's answer on it.
pub struct Slot<S> {
    shelf: Shelf<S>,
    key: String,
}

fn sum(of: impl Hash) -> u64 {
    let mut hasher = DefaultHasher::new();
    of.hash(&mut hasher);
    hasher.finish()
}

fn folder(server: &Server) -> String {
    format!("window/{}.kept/", server.file_name())
}

impl<S: Store> Shelf<S> {
    /// `owner`'s: what is of anyone else, or too old, taken away.
    pub fn of(store: S, server: &Server, owner: &str) -> Self {
        let folder = folder(server);
        let shelf = Self { mark: format!("{:016x}", sum(owner)), store, folder, owner: owner.to_owned(), last: Arc::default() };
        shelf.store.clear(&shelf.folder, if shelf.is_his() { LASTS } else { Duration::ZERO });
        let _ = shelf.store.write(&shelf.marked(), shelf.mark.as_bytes());
        shelf
    }

    fn marked(&self) -> String {
        format!("{}owner", self.folder)
    }

    fn is_his(&self) -> bool {
        self.store.read(&self.marked()).is_some_and(|mark| mark == self.mark.as_bytes())
    }

    /// Everything kept from `server`, whoever it is of, gone.
    pub fn end(store: &S, server: &Server) {
        store.clear(&folder(server), Duration::ZERO);
    }

    pub fn owner(&self) -> &str {
        &self.owner
    }

    pub fn slot(&self, path: &str, language: Language) -> Slot<S> {
        Slot { key: format!("{}{:016x}", self.folder, sum((&self.owner, language.tag(), path))), shelf: self.clone() }
    }
}

impl<S: Store> Slot<S> {
    fn last(&self) -> Option<Last> {
        self.shelf.last.lock().unwrap_or_else(PoisonError::into_inner).get(&self.key).cloned()
    }

    fn note(&self, last: Last) {
        self.shelf.last.lock().unwrap_or_else(PoisonError::into_inner).insert(self.key.clone(), last);
    }

    /// Its answer as last kept.
    pub fn held(&self) -> Option<Reply> {
        let kept = self.shelf.store.read(&self.key)?;
        let line = kept.iter().position(|byte| *byte == b'\n')?;
        let version = std::str::from_utf8(&kept[..line]).ok().filter(|version| !version.is_empty()).map(str::to_owned);
        let body = kept[line + 1..].to_vec();
        self.note(Last { version: version.clone(), sum: sum(&body) });
        Some(Reply { status: 200, body, cookies: None, version })
    }

    /// The version to name when it is asked again: the one of what is kept.
    pub fn version(&self) -> Option<String> {
        self.last().or_else(|| self.held().and_then(|_| self.last()))?.version
    }

    /// `reply` as its reader takes it: the kept answer when it has not changed, else itself, kept from now on.
    pub fn taken(&self, reply: Reply) -> Result<Reply, Error> {
        if reply.status == UNCHANGED {
            return self.held().ok_or_else(|| {
                self.note(Last::default());
                Error::Network("the kept answer is gone".into())
            });
        }
        let reply = reply.taken()?;
        let now = Last { version: reply.version.clone(), sum: sum(&reply.body) };
        // The same again: nothing is written.
        if reply.body.len() <= LARGEST && self.last().is_none_or(|last| (last.sum, &last.version) != (now.sum, &now.version)) && self.shelf.is_his() {
            let line = now.version.as_deref().filter(|version| !version.contains('\n')).unwrap_or_default();
            if self.shelf.store.write(&self.key, &[line.as_bytes(), b"\n", &reply.body].concat()).is_ok() {
                self.note(now);
            }
        }
        Ok(reply)
    }
}

#[cfg(test)]
#[path = "shelf_test.rs"]
mod tests;
