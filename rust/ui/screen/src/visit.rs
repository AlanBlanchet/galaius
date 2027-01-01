//! The lists of a project at work: read, read again as long as he has them before him, answered; whichever painter shows
//! them. The painter's place does only what no description can (`Place`).

use std::cell::{Cell, RefCell};
use std::rc::Rc;
use std::time::Duration;

use galaius_ui_core::client::{encode, Body, Client, Done, Error, Plain};
use galaius_ui_core::lists::{All, Answered, Waiting};
use galaius_ui_core::api::Bytes;
use galaius_ui_core::platform::{Clock as _, Pending, Platform};
use galaius_ui_core::tokens::Theme;
use serde_json::json;

use crate::conversation::Part;
use crate::node::Press;
use crate::places::told::{Cards, Line, Replies, Requests, Row};
use crate::places::{Given, Leaves, List, Places};
use crate::talk::Place;

/// The lists are read again this often, while he has them before him (s).
const EVERY: u64 = 30;
/// An answer waits this long before it leaves: he may take it back.
const UNDO: Duration = Duration::from_secs(6);
/// The longest name the server keeps of what he replied about.
const NAMED: usize = 400;

struct Held<P, H> {
    place: H,
    platform: P,
    shown: RefCell<Places>,
    client: RefCell<Option<Client<P>>>,
    reading: Cell<bool>,
    /// It is asked again once this reading is over: something changed since it began.
    again: Cell<bool>,
    /// What he pressed before the list was read: done once it is.
    early: RefCell<Option<Press>>,
}

pub struct Visit<P, H>(Rc<Held<P, H>>);

impl<P, H> Clone for Visit<P, H> {
    fn clone(&self) -> Self {
        Self(self.0.clone())
    }
}

/// What the address says is open: a card by its id, or the menu.
fn named(query: &str) -> (Option<String>, bool) {
    let mut open = None;
    let mut more = false;
    for pair in query.trim_start_matches('?').split('&') {
        match pair.split_once('=') {
            Some(("card", id)) => open = Some(galaius_ui_core::client::decode(id)),
            Some(("more", _)) => more = true,
            _ => {}
        }
    }
    (open, more)
}

impl<P: Platform, H: Place> Visit<P, H> {
    pub fn new(platform: P, place: H, mut shown: Places) -> Self {
        let lines = std::mem::take(&mut shown.spot.lines);
        if !lines.is_empty() {
            shown.opened_on = lines.iter().filter_map(|line| Some((line.id.clone(), place.kept(&format!("galaius-opens {}", line.id))?))).collect();
            shown.projects = Some(lines);
        }
        Self(Rc::new(Held { place, platform, shown: RefCell::new(shown), client: RefCell::default(), reading: Cell::default(), again: Cell::default(), early: RefCell::default() }))
    }

    /// Reads it, and again as long as the place lives, as `client` where he is signed in already.
    pub fn begins(&self, client: Option<Client<P>>) {
        let visit = self.clone();
        // His projects as they were drawn, each on the conversation it opened on before: his conversations are long to read.
        if !self.0.shown.borrow().opened_on.is_empty() {
            self.draws();
        }
        self.0.place.runs(Box::pin(async move {
            let held = &visit.0;
            let client = match client {
                Some(client) => client,
                None => match Client::enter(held.platform.clone(), held.platform.server(), Theme::Light, false, None, |_| {}).await {
                    Ok((client, _)) => client,
                    Err(_) => return,
                },
            };
            held.client.replace(Some(client));
            visit.writes_draft();
            visit.reads_open();
            loop {
                visit.reads().await;
                held.place.clock().rest(Duration::from_secs(EVERY)).await;
                while !held.place.seen() {
                    held.place.clock().rest(Duration::from_secs(1)).await;
                }
            }
        }));
    }

    /// The bytes of a picture it shows; None: not signed in yet, or no address of its server.
    pub fn bytes(&self, address: &str) -> Option<Pending<Result<Vec<u8>, Error>>> {
        let client = self.0.client.borrow().clone()?;
        let place = address.strip_prefix(&self.0.shown.borrow().spot.root).unwrap_or(address);
        Some(client.ask(Bytes::of(place, &self.0.platform.server())?))
    }

    /// What it shows now, read by what paints it.
    pub fn shown<R>(&self, read: impl FnOnce(&Places) -> R) -> R {
        read(&self.0.shown.borrow())
    }

    /// One reading of everything the list needs: asked together, shown together, so no card changes column because one came
    /// after another.
    async fn reads(&self) {
        let held = &self.0;
        if held.reading.replace(true) {
            held.again.set(true);
            return;
        }
        loop {
            self.reads_once().await;
            if !held.again.take() {
                break;
            }
        }
        held.reading.set(false);
    }

    async fn reads_once(&self) {
        let held = &self.0;
        let Some(client) = held.client.borrow().clone() else { return };
        let (workspace, list, project) = {
            let spot = &held.shown.borrow().spot;
            (spot.workspace.clone(), spot.list, spot.project.as_ref().map(|project| project.id.clone()))
        };
        let projects = (list == List::Projects).then(|| {
            let lines = client.ask(Plain::<Vec<Line>>::read(format!("/workspaces/{}/projects", encode(&workspace))));
            (lines, client.ask(Plain::<Vec<Row>>::read(format!("/workspaces/{}/project-conversations?limit=50", encode(&workspace)))))
        });
        let board = project.filter(|_| list == List::Board).map(|project| {
            let cards = client.ask(Plain::<Cards>::read(format!("/workspaces/{}/projects/{}/asks?cards=1", encode(&workspace), encode(&project))));
            (cards, client.ask(Plain::<Replies>::read(format!("/news/replies?workspace={}", encode(&workspace)))))
        });
        let waits = client.ask(All::<Waiting>::of(&workspace)).await;
        let (cards, replies) = match board {
            Some((cards, replies)) => (Some(cards.await), Some(replies.await)),
            None => (None, None),
        };
        let (lines, rows) = match projects {
            Some((lines, rows)) => (Some(lines.await), Some(rows.await)),
            None => (None, None),
        };
        // The read this list cannot do without.
        let first = match list {
            List::Board => cards.as_ref().and_then(|cards| cards.as_ref().err()),
            List::Waits => waits.as_ref().err(),
            List::Projects => lines.as_ref().and_then(|lines| lines.as_ref().err()),
        };
        if let Some(Error::SignedOut) = first {
            return held.place.gone();
        }
        if let Some(Error::Refused(said)) = first {
            if matches!(said.status, 403 | 404) {
                return held.place.gone();
            }
        }
        let answered = self.draft();
        {
            let shown = &mut held.shown.borrow_mut();
            shown.now = held.place.now();
            shown.failed = first.is_some() || (list == List::Board && waits.is_err());
            if let Some(Ok(lines)) = lines {
                shown.projects = Some(lines);
            }
            if let Some(Ok(rows)) = rows {
                shown.rows = Some(rows);
                for (project, run) in shown.opens_on() {
                    held.place.keeps(&format!("galaius-opens {project}"), Some(&run));
                }
            }
            // What was read before stays.
            if let Some(Ok(cards)) = cards {
                shown.cards = Some(cards.asks);
            }
            if let Ok(waits) = waits {
                shown.waits(waits.into());
            }
            if let Some(Ok(replies)) = replies {
                (shown.replies, shown.dealt) = (replies.replies, replies.dealt);
                // What he replied here is told by the server from now on.
                let told: Vec<String> = shown.replies.iter().map(|reply| reply.ask.clone()).collect();
                shown.given.retain(|given| given.stands != Leaves::Left || !told.contains(&given.id));
            }
            if shown.ready() {
                shown.settles();
            }
        }
        self.draws();
        // What the box answers is known only now: what he typed meanwhile stays, else what he had typed before is back.
        if answered.is_none() {
            if held.place.written().is_empty() {
                self.writes_draft();
            } else {
                self.keeps_draft();
            }
        }
        if held.shown.borrow().ready() {
            let early = held.early.take();
            if let Some(press) = early {
                self.pressed(&press);
            }
            self.saw();
        }
    }

    fn reads_soon(&self) {
        let visit = self.clone();
        self.0.place.runs(Box::pin(async move { visit.reads().await }));
    }

    /// The request that is open, or that what is open serves, read whole.
    fn reads_open(&self) {
        let held = &self.0;
        let (id, path) = {
            let shown = held.shown.borrow();
            let Some(id) = shown.open.as_deref() else { return };
            let id = shown.item(id).map_or(Some(id), |item| item.ask.as_deref()).map(str::to_owned);
            let Some(id) = id.filter(|id| shown.request.as_ref().is_none_or(|request| request.id != *id)) else { return };
            let path = shown.asked_at(&id);
            (id, path)
        };
        let Some(client) = held.client.borrow().clone() else { return };
        let (answer, visit) = (client.ask(Plain::<Requests>::read(path)), self.clone());
        held.place.runs(Box::pin(async move {
            // Read again with the next opening when it fails: his words are on its card's page alone.
            let Some(request) = answer.await.ok().and_then(|mut read| read.asks.pop()) else { return };
            if request.id == id {
                visit.0.shown.borrow_mut().request = Some(request);
                visit.draws();
            }
        }));
    }

    fn draws(&self) {
        self.0.shown.borrow_mut().now = self.0.place.now();
        let shown = self.0.shown.borrow();
        // What the server drew stays until there is something newer to show.
        if !shown.ready() && !shown.failed && shown.open.is_none() && !shown.more {
            return;
        }
        for part in [Part::Head, Part::Rows, Part::Over, Part::Dock, Part::Bar] {
            if part != Part::Rows || shown.ready() || shown.failed {
                self.0.place.draws(part, &shown.part(part));
            }
        }
    }

    /// A news he opened is read, wherever he reads it next; nobody is told and nothing starts.
    fn saw(&self) {
        let held = &self.0;
        let id = {
            let shown = &mut held.shown.borrow_mut();
            let Some(id) = shown.open.clone() else { return };
            let Some(item) = shown.waits.iter_mut().flatten().find(|item| item.id == id && item.what == "news" && !item.read) else { return };
            item.read = true;
            id
        };
        let workspace = held.shown.borrow().spot.workspace.clone();
        if let Some(client) = held.client.borrow().clone() {
            let told = client.ask(Plain::<Done>::write("/news/answer".into(), Body::Json(json!({"id": id, "key": "seen", "opened": true, "workspace": workspace}))));
            held.place.runs(Box::pin(async move { drop(told.await) }));
        }
    }

    /// What stands over the list is what `query` names: his press, or the address he came to (`said`: it says so already).
    pub fn stands(&self, query: &str, said: bool) {
        let held = &self.0;
        let (open, more) = named(query);
        {
            let shown = &mut held.shown.borrow_mut();
            if (&shown.open, shown.more) == (&open, more) {
                return;
            }
            if shown.open != open {
                (shown.past, shown.changes) = (false, false);
            }
            (shown.open, shown.more) = (open, more);
        }
        if !said {
            held.place.stands(query);
        }
        self.draws();
        self.writes_draft();
        self.saw();
        self.reads_open();
    }

    /// Where the words he had not sent to what the box answers are kept.
    fn draft(&self) -> Option<String> {
        self.0.shown.borrow().answers().map(|id| format!("galaius-draft {id}"))
    }

    fn writes_draft(&self) {
        if let Some(name) = self.draft() {
            self.0.place.writes(&self.0.place.kept(&name).unwrap_or_default());
        }
    }

    /// The words in the box changed: they are kept until they are sent.
    pub fn typed(&self) {
        self.0.early.take();
        self.keeps_draft();
    }

    fn keeps_draft(&self) {
        let words = self.0.place.written();
        if let Some(name) = self.draft() {
            self.0.place.keeps(&name, Some(words.as_str()).filter(|words| !words.is_empty()));
        }
    }

    pub fn pressed(&self, press: &Press) {
        let held = &self.0;
        if !held.shown.borrow().ready() && !matches!(press, Press::Shut | Press::More | Press::Reread) {
            held.early.replace(Some(press.clone()));
            return;
        }
        match press {
            Press::Open(id) => self.stands(&format!("card={}", encode(id)), false),
            Press::More => self.stands("more=1", false),
            Press::Shut => self.stands("", false),
            Press::Whole(at) => {
                held.shown.borrow_mut().whole.extend(at.parse::<usize>());
                self.draws();
            }
            Press::Past => {
                let past = held.shown.borrow().past;
                held.shown.borrow_mut().past = !past;
                self.draws();
            }
            Press::Reread => {
                held.shown.borrow_mut().failed = false;
                self.draws();
                self.reads_soon();
            }
            Press::Change => {
                let was = {
                    let shown = &mut held.shown.borrow_mut();
                    shown.changes = true;
                    shown.open.as_deref().and_then(|id| shown.waiting_reply(id)).map(|reply| reply.answer.clone())
                };
                self.draws();
                held.place.writes(&was.unwrap_or_default());
                held.place.listens();
            }
            Press::Drop(ask) => {
                let ask = ask.clone();
                held.shown.borrow_mut().replies.retain(|reply| reply.ask != ask);
                self.draws();
                self.tells(Plain::<Done>::write(format!("/news/replies/{}", encode(&ask)), Body::Delete));
            }
            Press::Answer(id, key) => self.gives(id, Some(key), None),
            Press::Undo(id) => {
                let taken = {
                    let given = &mut held.shown.borrow_mut().given;
                    let at = given.iter().position(|given| given.id == *id && given.stands == Leaves::Soon);
                    at.map(|at| given.remove(at))
                };
                self.draws();
                if let Some(given) = taken.filter(|given| given.key.is_none()) {
                    self.words_back(&given);
                }
            }
            Press::Send => {
                let id = held.shown.borrow().answers().map(str::to_owned);
                if let Some(id) = id {
                    self.gives(&id, None, Some(&held.place.written()));
                }
            }
            _ => {}
        }
    }

    /// `write`, then everything read again: the server says what became of it.
    fn tells(&self, write: Plain<Done>) {
        let Some(client) = self.0.client.borrow().clone() else { return };
        let (told, visit) = (client.ask(write), self.clone());
        self.0.place.runs(Box::pin(async move {
            drop(told.await);
            visit.reads().await;
        }));
    }

    /// Not one of his words is lost: they are back in the box where they can be sent again.
    fn words_back(&self, given: &Given) {
        let name = format!("galaius-draft {}", given.id);
        self.0.place.keeps(&name, Some(&given.says));
        if self.0.shown.borrow().answers() == Some(given.id.as_str()) {
            self.0.place.writes(&given.says);
        }
    }

    /// His answer to `id`. What waits is answered a moment later: until then he can take it back.
    fn gives(&self, id: &str, key: Option<&str>, text: Option<&str>) {
        let held = &self.0;
        let name = self.draft().filter(|_| key.is_none());
        let Some(given) = held.shown.borrow_mut().gives(id, key, text) else { return };
        if let Some(name) = name {
            held.place.writes("");
            held.place.keeps(&name, None);
        }
        self.draws();
        if given.stands != Leaves::Soon {
            return self.replies(given);
        }
        let (rest, visit) = (held.place.clock().rest(UNDO), self.clone());
        held.place.runs(Box::pin(async move {
            rest.await;
            let still = visit.0.shown.borrow().given.contains(&given);
            if still {
                visit.answers(given);
            }
        }));
    }

    /// He leaves: what still waited for him to take it back leaves now.
    pub fn leaves(&self) {
        let soon: Vec<Given> = self.0.shown.borrow().given.iter().filter(|given| given.stands == Leaves::Soon).cloned().collect();
        soon.into_iter().for_each(|given| self.answers(given));
    }

    fn answers(&self, given: Given) {
        let held = &self.0;
        held.shown.borrow_mut().given_stands(&given.id, Leaves::Leaves);
        self.draws();
        let workspace = held.shown.borrow().spot.workspace.clone();
        let told = held.client.borrow().clone().map(|client| client.ask(Answered { id: given.id.clone(), key: given.key.clone(), text: given.key.is_none().then(|| given.says.clone()), workspace }));
        self.ends(given, told);
    }

    /// His reply to a request: it waits on its card for his next message to its conversation.
    fn replies(&self, given: Given) {
        let held = &self.0;
        let put = {
            let shown = held.shown.borrow();
            let title: String = shown.cards.iter().flatten().find(|card| card.id == given.id).map(|card| card.title.chars().take(NAMED).collect()).unwrap_or_default();
            let said = shown.request.as_ref().filter(|request| request.id == given.id).and_then(|request| request.raised.iter().rev().find_map(|raise| raise.conversation.clone()));
            let run = Some(shown.spot.from.clone()).filter(|from| !from.is_empty()).or(said).unwrap_or_default();
            Body::Put(json!({"workspace": shown.spot.workspace, "ask": given.id, "title": title, "run": run, "text": given.says}))
        };
        held.shown.borrow_mut().changes = false;
        let told = held.client.borrow().clone().map(|client| client.ask(Plain::<Done>::write("/news/replies".into(), put)));
        self.ends(given, told);
    }

    /// Whether it left, once the server says it.
    fn ends<A: 'static>(&self, given: Given, told: Option<Pending<Result<A, Error>>>) {
        let visit = self.clone();
        self.0.place.runs(Box::pin(async move {
            let left = match told {
                Some(told) => told.await.is_ok(),
                None => false,
            };
            visit.0.shown.borrow_mut().given_stands(&given.id, if left { Leaves::Left } else { Leaves::Failed });
            visit.draws();
            if left {
                visit.reads().await;
            } else if given.key.is_none() {
                visit.words_back(&given);
            }
        }));
    }
}

#[cfg(test)]
#[path = "visit_test.rs"]
mod tests;
