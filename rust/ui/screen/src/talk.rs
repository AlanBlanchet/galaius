//! A conversation at work: read, followed, written to, whichever painter shows it. The painter's place does only what no
//! description can (`Place`).

use std::cell::{Cell, RefCell};
use std::rc::Rc;

use galaius_ui_core::api::{Before, Channel, Message};
use galaius_ui_core::client::{random, Client};
use galaius_ui_core::platform::{Clock, Pending, Platform};
use galaius_ui_core::stream::{follow, Update};
use galaius_ui_core::tokens::Theme;

use crate::conversation::{Conversation, Leaving, Older};
use crate::node::{Block, Press};

/// What a painter's place does for a screen.
pub trait Place: 'static {
    type Clock: Clock;

    fn clock(&self) -> Self::Clock;
    /// Seconds since the epoch.
    fn now(&self) -> f64;
    /// Runs `work` beside what is drawn.
    fn runs(&self, work: Pending<()>);
    /// Shows `rows`, in their order; what he reads and selected stays under his eyes.
    fn draws(&self, rows: &[Block]);
    /// Whether the first row is near what he reads.
    fn near_top(&self) -> bool;
    fn to_end(&self);
    fn copies(&self, words: &str);
    /// The words in the box he writes in.
    fn written(&self) -> String;
    fn writes(&self, words: &str);
    /// Words kept on this device under `name` (None: forgotten).
    fn kept(&self, name: &str) -> Option<String>;
    fn keeps(&self, name: &str, words: Option<&str>);
}

struct Held<P, H> {
    place: H,
    platform: P,
    workspace: String,
    run: String,
    shown: RefCell<Conversation>,
    client: RefCell<Option<Client<P>>>,
    /// Where its stream is read and written to, once its first page answered; then the byte its older lines are asked from.
    channel: RefCell<Option<Channel>>,
    before: Cell<Option<i64>>,
    reading: Cell<bool>,
}

pub struct Talk<P, H>(Rc<Held<P, H>>);

impl<P, H> Clone for Talk<P, H> {
    fn clone(&self) -> Self {
        Self(self.0.clone())
    }
}

impl<P: Platform, H: Place> Talk<P, H> {
    pub fn new(platform: P, place: H, workspace: String, run: String, shown: Conversation) -> Self {
        Self(Rc::new(Held { place, platform, workspace, run, shown: RefCell::new(shown), client: RefCell::default(), channel: RefCell::default(), before: Cell::default(), reading: Cell::default() }))
    }

    /// Reads it and follows it as long as the place lives. The words he had not sent are back in the box.
    pub fn begins(&self) {
        let held = &self.0;
        if held.place.written().is_empty() {
            if let Some(words) = held.place.kept(&self.draft()) {
                held.place.writes(&words);
            }
        }
        let talk = self.clone();
        held.place.runs(Box::pin(async move {
            let held = &talk.0;
            let Ok((client, _)) = Client::enter(held.platform.clone(), held.platform.server(), Theme::Light, false, None, |_| {}).await else { return };
            held.client.replace(Some(client.clone()));
            let hears = talk.clone();
            follow(client, held.place.clock(), held.workspace.clone(), held.run.clone(), None, None, move |update| {
                hears.hears(update);
                true
            })
            .await;
        }));
    }

    fn hears(&self, update: Update) {
        let held = &self.0;
        if let Update::Opened { channel, older, .. } = &update {
            held.channel.replace(Some(channel.clone()));
            if held.shown.borrow().items.is_empty() {
                held.before.set(*older);
            }
        }
        // A read that brought nothing changes nothing.
        let quiet = matches!(&update, Update::More { lines, .. } if lines.is_empty()) || matches!(update, Update::Failed { .. });
        held.shown.borrow_mut().hears(update);
        if !quiet {
            self.draws();
            self.moved();
        }
    }

    fn draws(&self) {
        let rows = self.0.shown.borrow().rows();
        self.0.place.draws(&rows);
    }

    /// He moved, or rows came: the older page is asked when the first row is near.
    pub fn moved(&self) {
        if self.0.place.near_top() {
            self.older(false);
        }
    }

    /// The older page, when there is one and none is read now; one that failed only when he asks (`again`).
    fn older(&self, again: bool) {
        let held = &self.0;
        if held.reading.get() || !(again || held.shown.borrow().older == Older::More) {
            return;
        }
        let Some(((client, channel), before)) = held.client.borrow().clone().zip(held.channel.borrow().clone()).zip(held.before.get()) else { return };
        held.reading.set(true);
        let answer = client.ask(Before { workspace: held.workspace.clone(), channel, run: held.run.clone(), before });
        let talk = self.clone();
        held.place.runs(Box::pin(async move {
            let (got, held) = (answer.await, &talk.0);
            held.reading.set(false);
            match got {
                Ok(got) => {
                    held.before.set(got.before);
                    let more = got.before.is_some();
                    held.shown.borrow_mut().grows(got.lines(), more);
                }
                Err(_) => held.shown.borrow_mut().older = Older::Failed,
            }
            talk.draws();
            talk.moved();
        }));
    }

    fn draft(&self) -> String {
        format!("galaius-draft {}", self.0.run)
    }

    /// The words in the box changed: they are kept until they are sent.
    pub fn typed(&self) {
        let words = self.0.place.written();
        self.0.place.keeps(&self.draft(), Some(&words).filter(|words| !words.is_empty()).map(String::as_str));
    }

    pub fn pressed(&self, press: &Press) {
        let held = &self.0;
        match press {
            Press::Older => self.older(true),
            Press::Copy(key) => {
                if let Some(words) = held.shown.borrow().words(key) {
                    held.place.copies(words);
                }
            }
            Press::Again(key) => {
                let mine = held.shown.borrow_mut().leaves(key, false);
                mine.into_iter().for_each(|mine| self.leaves(mine));
            }
            Press::Send => {
                // Not read yet: his words stay in the box.
                if held.channel.borrow().is_none() {
                    return;
                }
                let mine = held.shown.borrow_mut().sends(&held.place.written(), random(16), held.place.now());
                let Some(mine) = mine else { return };
                held.place.writes("");
                held.place.keeps(&self.draft(), None);
                held.place.to_end();
                self.leaves(mine);
            }
            // Its page is not described yet.
            Press::Work(_) => {}
        }
    }

    /// `mine` to the server, again as often as he asks: its key makes it one message.
    fn leaves(&self, mine: Leaving) {
        let held = &self.0;
        self.draws();
        let answer = held.client.borrow().clone().zip(held.channel.borrow().clone()).map(|(client, channel)| {
            client.ask(Message { workspace: held.workspace.clone(), channel, run: held.run.clone(), text: mine.text.clone(), files: Vec::new(), key: mine.key.clone() })
        });
        let talk = self.clone();
        held.place.runs(Box::pin(async move {
            let left = match answer {
                Some(answer) => answer.await.is_ok(),
                None => false,
            };
            if left {
                return;
            }
            talk.0.shown.borrow_mut().leaves(&mine.key, true);
            // Its row is this window's alone: opened again, the words are in the box.
            if talk.0.place.kept(&talk.draft()).is_none() {
                talk.0.place.keeps(&talk.draft(), Some(&mine.text));
            }
            talk.draws();
        }));
    }
}

#[cfg(test)]
#[path = "talk_test.rs"]
mod tests;
