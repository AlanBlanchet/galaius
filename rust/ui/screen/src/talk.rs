//! A conversation at work: read, followed, written to, whichever painter shows it. The painter's place does only what no
//! description can (`Place`).

use std::cell::{Cell, RefCell};
use std::rc::Rc;
use std::time::Duration;

use galaius_ui_core::api::{Bytes, Before, Channel, ItemKind, Message, Retract, Transcribe, Upload, FILE_BYTES};
use galaius_ui_core::client::{encode, random, Body, Client, Done, Error, Plain};
use galaius_ui_core::lists::Answered;
use galaius_ui_core::platform::{Clock, Pending, Platform};
use galaius_ui_core::stream::{follow, Update};
use galaius_ui_core::tokens::Theme;

use crate::conversation::{Called, Conversation, Crew, Joined, Leaving, Older, Opened, Over, Part, Project, Record, Resume, Stands, Stopped, Told, Voice, Waits};
use crate::node::{Block, Press};

/// Its record is asked again at most this often (s), as its lines come.
const RECORD: f64 = 5.0;
/// What waits on him is read again at most that often (s).
const ASKS: f64 = 20.0;
/// A read tried again after this long: he is told the server does not answer.
const AWAY: u64 = 4;

/// A copy key says it did for this long (ms).
const COPIED: u64 = 1500;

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
    /// What stands over the screen is `over` now (« » : nothing), as an address names it: its own says so, and the way back
    /// leaves it.
    fn stands(&self, over: &str);
    /// The files he picks, each its name and its bytes.
    fn picks(&self) -> Pending<Vec<(String, Vec<u8>)>>;
    /// It is not his to read any more: nothing of it stays, here or kept.
    fn gone(&self);
    /// Whether the first row is near what he reads.
    fn near_top(&self) -> bool;
    fn to_end(&self);
    /// Whether its first line, then its last one, is what he reads.
    fn ends(&self) -> (bool, bool);
    /// The key of the first row he sees; that row brought to the top.
    fn first_seen(&self) -> Option<String>;
    fn shows(&self, key: &str);
    /// His voice from now to `heard`, as a WAV; None: this place gives no microphone.
    fn hears(&self) -> Pending<Option<Vec<u8>>> {
        Box::pin(std::future::ready(None))
    }
    fn heard(&self) {}
    fn copies(&self, words: &str);
    /// The words in the box he writes in.
    fn written(&self) -> String;
    fn writes(&self, words: &str);
    /// The box takes what he types next.
    fn listens(&self) {}
    /// Whether he has the screen before him.
    fn seen(&self) -> bool {
        true
    }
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
    /// It is asked again once that time is over.
    due: Cell<bool>,
    asked: Cell<f64>,
    /// What he said that is not written yet, and the key that makes it one use.
    said: RefCell<Option<(Vec<u8>, String)>>,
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
            shown: RefCell::new(shown), client: RefCell::default(), channel: RefCell::default(), early: RefCell::default(), before: Cell::default(), reading: Cell::default(), known: Cell::default(), due: Cell::default(), asked: Cell::new(f64::NEG_INFINITY), said: RefCell::default(),
        }))
    }

    /// Reads it and follows it as long as the place lives, as `client` where he is signed in already. The words he had not
    /// sent are back in the box.
    pub fn begins(&self, client: Option<Client<P>>) {
        let held = &self.0;
        if held.place.written().is_empty() {
            if let Some(words) = held.place.kept(&self.draft()) {
                held.place.writes(&words);
            }
        }
        let talk = self.clone();
        held.place.runs(Box::pin(async move {
            let held = &talk.0;
            let client = match client {
                Some(client) => client,
                None => match Client::enter(held.platform.clone(), held.platform.server(), Theme::Light, false, None, |_| {}).await {
                    Ok((client, _)) => client,
                    Err(_) => return,
                },
            };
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

    /// What it shows now, read by what paints it.
    pub fn shown<R>(&self, read: impl FnOnce(&Conversation) -> R) -> R {
        read(&self.0.shown.borrow())
    }

    /// The bytes of a picture it shows; None: not signed in yet, or no address of its server.
    pub fn bytes(&self, address: &str) -> Option<Pending<Result<Vec<u8>, Error>>> {
        let client = self.0.client.borrow().clone()?;
        let place = address.strip_prefix(&self.0.shown.borrow().facts.root).unwrap_or(address);
        Some(client.ask(Bytes::of(place, &self.0.platform.server())?))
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
        held.shown.borrow_mut().now = held.place.now();
        let stages = held.shown.borrow().stages.clone();
        let away = matches!(&update, Update::Failed { retry: Some(retry), .. } if retry.as_secs() >= AWAY);
        let was = std::mem::replace(&mut held.shown.borrow_mut().away, away);
        // A read that brought nothing changes nothing.
        let quiet = was == away && (matches!(&update, Update::More { lines, .. } if lines.is_empty()) || matches!(update, Update::Failed { .. }));
        let failed = matches!(update, Update::Failed { .. });
        held.shown.borrow_mut().hears(update);
        if !quiet || held.shown.borrow().stages != stages {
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
        let Some(client) = held.client.borrow().clone() else { return };
        let left = held.known.get() + RECORD - now;
        if left > 0.0 {
            // What just changed is known a little later, never lost.
            if !held.due.replace(true) {
                let (rest, talk) = (held.place.clock().rest(Duration::from_secs_f64(left)), self.clone());
                held.place.runs(Box::pin(async move {
                    rest.await;
                    talk.0.due.set(false);
                    talk.knows();
                }));
            }
            return;
        }
        held.known.set(now);
        self.reads_asks(false);
        let answer = client.ask(Plain::<Record>::read(self.path("")));
        let talk = self.clone();
        held.place.runs(Box::pin(async move {
            let Ok(row) = answer.await else { return };
            let held = &talk.0;
            let before = held.shown.borrow().facts.clone();
            {
                let shown = &mut held.shown.borrow_mut();
                shown.facts.knows(row);
                if shown.facts.works {
                    (shown.resume, shown.stop_left) = (Resume::Quiet, false);
                } else {
                    shown.stopping = None;
                }
            }
            if held.shown.borrow().facts != before {
                talk.draws();
            }
            if held.shown.borrow().over == Over::Agents {
                talk.reads_crew();
            }
        }));
    }

    /// What waits on him, whatever the project (it is as quick to read as one's, and counted on its key); `now`: he answered, or one may have changed.
    fn reads_asks(&self, now: bool) {
        let held = &self.0;
        let clock = held.place.now();
        let Some(client) = held.client.borrow().clone().filter(|_| now || clock - held.asked.get() >= ASKS) else { return };
        held.asked.set(clock);
        let answer = client.ask(Plain::<Waits>::read(format!("/workspaces/{}/for-you", encode(&held.workspace))));
        let talk = self.clone();
        held.place.runs(Box::pin(async move {
            // Read later when it fails: what is shown stays.
            let Ok(read) = answer.await else { return };
            let before = (talk.0.shown.borrow().asks.clone(), talk.0.shown.borrow().waiting);
            talk.0.shown.borrow_mut().waits(read);
            if (&talk.0.shown.borrow().asks, talk.0.shown.borrow().waiting) != (&before.0, before.1) {
                talk.draws();
            }
        }));
    }

    /// His answer to question `id`, to the agent that waits for it.
    fn answers(&self, id: &str, key: Option<&str>, text: Option<&str>) -> bool {
        let held = &self.0;
        let Some(mine) = held.shown.borrow_mut().answers(id, key, text) else { return false };
        self.draws();
        let answer = held.client.borrow().clone().map(|client| {
            client.ask(Answered { id: mine.id.clone(), key: key.map(str::to_owned), text: key.is_none().then(|| mine.says.clone()), workspace: held.workspace.clone() })
        });
        let (talk, own) = (self.clone(), key.is_none());
        held.place.runs(Box::pin(async move {
            let left = match answer {
                Some(answer) => answer.await.is_ok(),
                None => false,
            };
            let held = &talk.0;
            held.shown.borrow_mut().answer_stands(&mine.id, if left { Stands::Left } else { Stands::Failed });
            // Not one of his words is lost: they are back in the box, still for that question.
            if own && !left && held.place.written().is_empty() {
                held.place.writes(&mine.says);
                held.shown.borrow_mut().own = Some(mine.id.clone());
                held.place.keeps(&talk.draft(), Some(&mine.says));
            }
            talk.draws();
            talk.reads_asks(true);
        }));
        true
    }

    /// He speaks, or ends; or what he said is written again.
    fn speaks(&self) {
        let held = &self.0;
        let voice = held.shown.borrow().voice;
        match voice {
            Voice::Heard => return held.place.heard(),
            Voice::Writes => return,
            Voice::Failed => return self.writes_voice(),
            Voice::Quiet | Voice::Refused => {}
        }
        held.shown.borrow_mut().voice = Voice::Heard;
        self.draws();
        let (sound, talk) = (held.place.hears(), self.clone());
        held.place.runs(Box::pin(async move {
            match sound.await {
                Some(sound) => {
                    talk.0.said.replace(Some((sound, random(16))));
                    talk.writes_voice();
                }
                None => {
                    talk.0.shown.borrow_mut().voice = Voice::Refused;
                    talk.draws();
                }
            }
        }));
    }

    fn writes_voice(&self) {
        let held = &self.0;
        let Some((sound, key)) = held.said.borrow().clone() else { return };
        held.shown.borrow_mut().voice = Voice::Writes;
        self.draws();
        let answer = held.client.borrow().clone().map(|client| client.ask(Transcribe { workspace: held.workspace.clone(), sound, key }));
        let talk = self.clone();
        held.place.runs(Box::pin(async move {
            let said = match answer {
                Some(answer) => answer.await.ok(),
                None => None,
            };
            let held = &talk.0;
            held.shown.borrow_mut().voice = if said.is_some() { Voice::Quiet } else { Voice::Failed };
            if let Some(said) = said {
                held.said.take();
                let (was, says) = (held.place.written(), said.text.trim().to_owned());
                if !says.is_empty() {
                    held.place.writes(&if was.trim().is_empty() { says } else { format!("{} {says}", was.trim_end()) });
                    talk.typed();
                }
            }
            talk.draws();
        }));
    }

    fn stops(&self) {
        let held = &self.0;
        let Some(client) = held.client.borrow().clone() else { return };
        {
            let shown = &mut held.shown.borrow_mut();
            (shown.facts.works, shown.stopping, shown.stop_left) = (false, None, false);
        }
        self.draws();
        let (answer, talk) = (client.ask(Plain::<Stopped>::write(self.path("/stop"), Body::Json(serde_json::json!({})))), self.clone());
        held.place.runs(Box::pin(async move {
            // Its record says whether it did: the key is back when it did not.
            let left = answer.await.map_or(true, |stopped| stopped.unreachable.as_object().is_some_and(|left| !left.is_empty()));
            talk.0.shown.borrow_mut().stop_left = left;
            talk.draws();
            talk.0.known.set(0.0);
            talk.knows();
        }));
    }

    /// The conversation that stopped goes on where it was.
    fn goes_on(&self) {
        let held = &self.0;
        let Some(client) = held.client.borrow().clone() else { return };
        held.shown.borrow_mut().resume = Resume::Asked;
        self.draws();
        let (answer, talk) = (client.ask(Plain::<Done>::write(format!("/agent-runs/{}/resume", encode(&held.run)), Body::Json(serde_json::json!({})))), self.clone());
        held.place.runs(Box::pin(async move {
            if answer.await.is_err() {
                talk.0.shown.borrow_mut().resume = Resume::Failed;
                talk.draws();
            }
            talk.0.known.set(0.0);
            talk.knows();
        }));
    }

    /// The line he opened, read whole.
    fn reads_line(&self) {
        let held = &self.0;
        let asked = held.shown.borrow().line().filter(|line| line.kind == ItemKind::Step && line.tool.as_deref() != Some("thinking")).map(|line| (line.id.clone(), line.at));
        let Some(((id, at), client)) = asked.zip(held.client.borrow().clone()) else { return };
        if held.shown.borrow().opened == Opened::Failed {
            held.shown.borrow_mut().opened = Opened::Unread;
            self.draws();
        }
        let path = format!("/workspaces/{}/agent-runs/{}/step?line={}&at={}&whole=1", encode(&held.workspace), encode(&held.run), encode(&id), serde_json::to_string(&at).unwrap_or_default());
        let (answer, talk, over) = (client.ask(Plain::<Told>::read(path)), self.clone(), held.shown.borrow().over);
        held.place.runs(Box::pin(async move {
            let got = answer.await.map_or(Opened::Failed, Opened::Read);
            // Another one stands there since.
            if talk.0.shown.borrow().over == over {
                talk.0.shown.borrow_mut().opened = got;
                talk.draws();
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
        for part in [Part::Head, Part::Rows, Part::Over, Part::Joined, Part::Bar, Part::Keys, Part::Mic] {
            self.0.place.draws(part, &shown.part(part));
        }
    }

    /// Its project, known after it was opened (None: still unknown, what it has stays).
    pub fn belongs(&self, project: Option<Project>) {
        if project.is_none() || self.0.shown.borrow().facts.project == project {
            return;
        }
        self.0.shown.borrow_mut().facts.project = project;
        self.draws();
    }

    /// `over` stands over the conversation: his press, or the address he came to (`said`: it says so already).
    pub fn stands(&self, over: Over, said: bool) {
        let held = &self.0;
        if std::mem::replace(&mut held.shown.borrow_mut().over, over) == over {
            return;
        }
        held.shown.borrow_mut().opened = Opened::Unread;
        if !said {
            held.place.stands(&over.word());
        }
        self.draws();
        self.reads_over();
    }

    /// What stands over it, read where it is not known yet.
    fn reads_over(&self) {
        let (over, opened) = (self.0.shown.borrow().over, self.0.shown.borrow().opened == Opened::Unread);
        match over {
            Over::Agents => self.reads_crew(),
            Over::Line(..) if opened => self.reads_line(),
            _ => {}
        }
    }

    /// `files` join what he writes, each by its name and its bytes (None: they cannot be read): each goes to the server at
    /// once, a message then names it.
    pub fn joins(&self, files: impl IntoIterator<Item = (String, Option<Vec<u8>>)>) {
        let held = &self.0;
        for (name, bytes) in files {
            let key = random(8);
            let bytes = bytes.filter(|bytes| bytes.len() as u64 <= FILE_BYTES);
            held.shown.borrow_mut().joined.push(Joined { key: key.clone(), name: name.clone(), held: None, failed: bytes.is_none() });
            let answer = held.client.borrow().clone().zip(bytes).map(|(client, bytes)| client.ask(Upload { workspace: held.workspace.clone(), name, bytes }));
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
        let (top, end) = self.0.place.ends();
        let shown = &self.0.shown;
        let now = (!end, !top || shown.borrow().older != Older::Whole);
        if (shown.borrow().far, shown.borrow().more_above) != now {
            (shown.borrow_mut().far, shown.borrow_mut().more_above) = now;
            shown.borrow_mut().new_below &= !end;
            self.0.place.draws(Part::Keys, &shown.borrow().part(Part::Keys));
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
        if held.channel.borrow().is_none() && matches!(press, Press::Send | Press::Work(_) | Press::Copy(_) | Press::Code(_) | Press::Line(_)) {
            held.early.replace(Some(press.clone()));
            return;
        }
        match press {
            Press::Older => self.older(true),
            Press::Copy(_) | Press::Code(_) => {
                let said = held.shown.borrow().words(press);
                let Some(said) = said else { return };
                held.place.copies(&said);
                held.shown.borrow_mut().copied = Some(press.clone());
                self.draws();
                let (rest, talk, mine) = (held.place.clock().rest(Duration::from_millis(COPIED)), self.clone(), press.clone());
                held.place.runs(Box::pin(async move {
                    rest.await;
                    if talk.0.shown.borrow().copied.as_ref() == Some(&mine) {
                        talk.0.shown.borrow_mut().copied = None;
                        talk.draws();
                    }
                }));
            }
            Press::Again(key) => {
                let mine = held.shown.borrow_mut().again(key, random(16));
                mine.into_iter().for_each(|mine| self.leaves(mine));
            }
            Press::Retract(key) => self.takes_back(key),
            Press::Last => {
                held.place.to_end();
                self.moved();
            }
            Press::Before => {
                let seen = held.place.first_seen().unwrap_or_default();
                let to = held.shown.borrow().before(&seen).map(str::to_owned);
                match to.or_else(|| held.shown.borrow().part(Part::Rows).first().and_then(|row| row.key.clone())) {
                    Some(key) => held.place.shows(&key),
                    None => return,
                }
                self.moved();
            }
            // One alone stops at once; with agents at work, he is asked first, and the same press takes the question back.
            Press::Stop => {
                let agents = held.shown.borrow().facts.at_work;
                if agents == 0 {
                    return self.stops();
                }
                let asked = held.shown.borrow().stopping.is_some();
                held.shown.borrow_mut().stopping = (!asked).then_some(agents);
                self.draws();
            }
            Press::StopAll => self.stops(),
            Press::GoOn => self.goes_on(),
            Press::Line(at) => self.stands(Over::of(&format!("line={at}")), false),
            Press::Speak => self.speaks(),
            Press::Answer(id, key) => {
                self.answers(id, Some(key), None);
            }
            Press::Own(id) => {
                let own = Some(id.clone()).filter(|id| held.shown.borrow().own.as_ref() != Some(id));
                let writes = own.is_some();
                held.shown.borrow_mut().own = own;
                self.draws();
                if writes {
                    held.place.listens();
                }
            }
            Press::Send => {
                let own = held.shown.borrow().own.clone();
                if let Some(own) = own {
                    if self.answers(&own, None, Some(&held.place.written())) {
                        held.place.writes("");
                        held.place.keeps(&self.draft(), None);
                    }
                    return;
                }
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
            Press::See(at) => self.stands(Over::of(&format!("picture={at}")), false),
            Press::Agents => self.stands(Over::Agents, false),
            Press::More => self.stands(Over::More, false),
            Press::Shut => {
                let under = held.shown.borrow().under();
                self.stands(under, false);
            }
            Press::Reread if held.shown.borrow().over == Over::Agents => self.reads_crew(),
            Press::Reread => self.reads_line(),
            Press::Attach => {
                let (picked, talk) = (held.place.picks(), self.clone());
                held.place.runs(Box::pin(async move { talk.joins(picked.await.into_iter().map(|(name, bytes)| (name, Some(bytes)))) }));
            }
            Press::Detach(key) => {
                held.shown.borrow_mut().joined.retain(|one| one.key != *key);
                self.draws();
            }
            // What the lists alone hold.
            Press::Open(_) | Press::Whole(_) | Press::Past | Press::Undo(_) | Press::Change | Press::Drop(_) => {}
        }
    }

    /// Message `key` is not for his agent any more, where it did not read it yet.
    fn takes_back(&self, key: &str) {
        let held = &self.0;
        let Some((client, channel)) = held.client.borrow().clone().zip(held.channel.borrow().clone()) else { return };
        let (answer, talk, key) = (client.ask(Retract { workspace: held.workspace.clone(), channel, run: held.run.clone(), message: key.into() }), self.clone(), key.to_owned());
        held.place.runs(Box::pin(async move {
            let got = answer.await;
            {
                let shown = &mut talk.0.shown.borrow_mut();
                match got {
                    Ok(stage) => shown.stands(stage),
                    Err(_) => shown.kept_on = Some(key),
                }
            }
            talk.draws();
        }));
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
                talk.0.shown.borrow_mut().leaving.iter_mut().filter(|one| one.key == mine.key).for_each(|one| (one.waits, one.kept) = (kept.waits == "offline", true));
                talk.draws();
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
