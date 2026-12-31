//! A conversation at work: read, followed, written to, whichever painter shows it. The painter's place does only what no
//! description can (`Place`).

use std::cell::{Cell, RefCell};
use std::rc::Rc;

use galaius_ui_core::api::{Before, Channel, Message, Upload, FILE_BYTES};
use galaius_ui_core::client::{encode, random, Client, Error, Plain};
use galaius_ui_core::platform::{Clock, Pending, Platform};
use galaius_ui_core::stream::{follow, Update};
use galaius_ui_core::tokens::Theme;

use crate::conversation::{Called, Conversation, Crew, Joined, Leaving, Older, Over, Part, Record};
use crate::node::{Block, Press};

/// Its record is asked again at most this often (s), as its lines come.
const RECORD: f64 = 5.0;
/// A read tried again after this long: he is told the server does not answer.
const AWAY: u64 = 4;

/// What a painter's place does for a screen.
pub trait Place: 'static {
    type Clock: Clock;

    fn clock(&self) -> Self::Clock;
    /// Seconds since the epoch.
    fn now(&self) -> f64;
    /// Runs `work` beside what is drawn.
    fn runs(&self, work: Pending<()>);
    /// Shows `blocks` as `part`, in their order; what he reads and selected stays under his eyes.
    fn draws(&self, part: Part, blocks: &[Block]);
    /// What stands over the conversation is `over` now: its address says so, and the way back leaves it.
    fn stands(&self, over: Over);
    /// The files he picks, each its name and its bytes.
    fn picks(&self) -> Pending<Vec<(String, Vec<u8>)>>;
    /// It is not his to read any more: nothing of it stays, here or kept.
    fn gone(&self);
    /// Whether the first row is near what he reads.
    fn near_top(&self) -> bool;
    fn to_end(&self);
    fn copies(&self, words: &str);
    /// The words in the box he writes in.
    fn written(&self) -> String;
    fn writes(&self, words: &str);
    /// The words he had not sent, kept on this device under `name` (None: none).
    fn kept(&self, name: &str) -> Option<String>;
    fn keeps(&self, name: &str, words: Option<&str>);
}

struct Held<P, H> {
    place: H,
    platform: P,
    workspace: String,
    /// The run it is read and written in.
    run: String,
    shown: RefCell<Conversation>,
    client: RefCell<Option<Client<P>>>,
    /// Where its stream is read and written to, once its first page answered; then the byte its older lines are asked from.
    channel: RefCell<Option<Channel>>,
    /// What he pressed before the conversation was read: done once it is.
    early: RefCell<Option<Press>>,
    before: Cell<Option<i64>>,
    reading: Cell<bool>,
    /// When its record was last asked.
    known: Cell<f64>,
}

pub struct Talk<P, H>(Rc<Held<P, H>>);

impl<P, H> Clone for Talk<P, H> {
    fn clone(&self) -> Self {
        Self(self.0.clone())
    }
}

impl<P: Platform, H: Place> Talk<P, H> {
    pub fn new(platform: P, place: H, shown: Conversation) -> Self {
        let (workspace, run) = (shown.facts.workspace.clone(), shown.facts.run.clone());
        Self(Rc::new(Held {
            place, platform, workspace, run,
            shown: RefCell::new(shown), client: RefCell::default(), channel: RefCell::default(), early: RefCell::default(), before: Cell::default(), reading: Cell::default(), known: Cell::default(),
        }))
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
            if held.shown.borrow().over == Over::Agents {
                talk.reads_crew();
            }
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
        if let Update::Failed { error: Error::SignedOut, .. } = &update {
            return held.place.gone();
        }
        if let Update::Failed { error: Error::Refused(said), .. } = &update {
            if matches!(said.status, 403 | 404) {
                return held.place.gone();
            }
        }
        let away = matches!(&update, Update::Failed { retry: Some(retry), .. } if retry.as_secs() >= AWAY);
        let was = std::mem::replace(&mut held.shown.borrow_mut().away, away);
        // A read that brought nothing changes nothing.
        let quiet = was == away && (matches!(&update, Update::More { lines, .. } if lines.is_empty()) || matches!(update, Update::Failed { .. }));
        let failed = matches!(update, Update::Failed { .. });
        held.shown.borrow_mut().hears(update);
        if !quiet {
            self.draws();
            self.moved();
        }
        if !failed {
            self.knows();
        }
        let early = held.channel.borrow().is_some().then(|| held.early.take()).flatten();
        if let Some(press) = early {
            self.pressed(&press);
        }
    }

    fn path(&self, more: &str) -> String {
        format!("/workspaces/{}/project-conversations/{}{more}", encode(&self.0.workspace), encode(&self.0.run))
    }

    /// Its record read again: at work or not, how many of its agents are.
    fn knows(&self) {
        let held = &self.0;
        let now = held.place.now();
        let Some(client) = held.client.borrow().clone().filter(|_| now - held.known.get() >= RECORD) else { return };
        held.known.set(now);
        let answer = client.ask(Plain::<Record>::read(self.path("")));
        let talk = self.clone();
        held.place.runs(Box::pin(async move {
            let Ok(row) = answer.await else { return };
            let held = &talk.0;
            let before = held.shown.borrow().facts.clone();
            held.shown.borrow_mut().facts.knows(row);
            if held.shown.borrow().facts != before {
                talk.draws();
            }
            if held.shown.borrow().over == Over::Agents {
                talk.reads_crew();
            }
        }));
    }

    fn reads_crew(&self) {
        let held = &self.0;
        let Some(client) = held.client.borrow().clone() else { return };
        let answer = client.ask(Plain::<Vec<Called>>::read(self.path("/agents")));
        let talk = self.clone();
        held.place.runs(Box::pin(async move {
            let (got, held) = (answer.await, &talk.0);
            {
                let crew = &mut held.shown.borrow_mut().crew;
                match got {
                    Ok(read) => *crew = Crew::Read(read),
                    // What was read before stays.
                    Err(_) if matches!(crew, Crew::Read(_)) => {}
                    Err(_) => *crew = Crew::Failed,
                }
            }
            talk.draws();
        }));
    }

    fn draws(&self) {
        let shown = self.0.shown.borrow();
        for part in [Part::Head, Part::Rows, Part::Over, Part::Joined, Part::Bar] {
            self.0.place.draws(part, &shown.part(part));
        }
    }

    /// `over` stands over the conversation: his press, or the address he came to (`said`: it says so already).
    pub fn stands(&self, over: Over, said: bool) {
        let held = &self.0;
        if std::mem::replace(&mut held.shown.borrow_mut().over, over) == over {
            return;
        }
        if !said {
            held.place.stands(over);
        }
        self.draws();
        if over == Over::Agents {
            self.reads_crew();
        }
    }

    /// `files` join what he writes: each goes to the server at once, a message then names it.
    fn joins(&self, files: Vec<(String, Vec<u8>)>) {
        let held = &self.0;
        for (name, bytes) in files {
            let key = random(8);
            let fits = bytes.len() as u64 <= FILE_BYTES;
            held.shown.borrow_mut().joined.push(Joined { key: key.clone(), name: name.clone(), held: None, failed: !fits });
            let answer = held.client.borrow().clone().filter(|_| fits).map(|client| client.ask(Upload { workspace: held.workspace.clone(), name, bytes }));
            let talk = self.clone();
            held.place.runs(Box::pin(async move {
                let got = match answer {
                    Some(answer) => answer.await.ok(),
                    None => None,
                };
                if let Some(one) = talk.0.shown.borrow_mut().joined.iter_mut().find(|one| one.key == key) {
                    one.failed = got.is_none();
                    one.held = got;
                }
                talk.draws();
            }));
        }
        self.draws();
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
        // He goes on writing: what he pressed too early does not leave half of it.
        self.0.early.take();
        let words = self.0.place.written();
        self.0.place.keeps(&self.draft(), Some(&words).filter(|words| !words.is_empty()).map(String::as_str));
    }

    pub fn pressed(&self, press: &Press) {
        let held = &self.0;
        if held.channel.borrow().is_none() && matches!(press, Press::Send | Press::Work(_) | Press::Copy(_)) {
            held.early.replace(Some(press.clone()));
            return;
        }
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
                let mine = held.shown.borrow_mut().sends(&held.place.written(), random(16), held.place.now());
                let Some(mine) = mine else { return };
                held.place.writes("");
                held.place.keeps(&self.draft(), None);
                self.stands(Over::Nothing, false);
                held.place.to_end();
                self.leaves(mine);
            }
            Press::Work(key) => {
                let asked = held.shown.borrow().asked(key);
                self.stands(asked.map_or(Over::Nothing, Over::Work), false);
            }
            Press::Agents => self.stands(Over::Agents, false),
            Press::More => self.stands(Over::More, false),
            Press::Shut => self.stands(Over::Nothing, false),
            Press::Reread => self.reads_crew(),
            Press::Attach => {
                let (picked, talk) = (held.place.picks(), self.clone());
                held.place.runs(Box::pin(async move { talk.joins(picked.await) }));
            }
            Press::Detach(key) => {
                held.shown.borrow_mut().joined.retain(|one| one.key != *key);
                self.draws();
            }
        }
    }

    /// `mine` to the server, again as often as he asks: its key makes it one message.
    fn leaves(&self, mine: Leaving) {
        let held = &self.0;
        self.draws();
        let answer = held.client.borrow().clone().zip(held.channel.borrow().clone()).map(|(client, channel)| {
            client.ask(Message { workspace: held.workspace.clone(), channel, run: held.run.clone(), text: mine.text.clone(), files: mine.files.clone(), key: mine.key.clone() })
        });
        let talk = self.clone();
        held.place.runs(Box::pin(async move {
            let left = match answer {
                Some(answer) => answer.await.ok(),
                None => None,
            };
            if let Some(kept) = left {
                if kept.waits == "offline" {
                    talk.0.shown.borrow_mut().leaving.iter_mut().filter(|one| one.key == mine.key).for_each(|one| one.waits = true);
                    talk.draws();
                }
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
