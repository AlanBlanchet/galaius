//! A place as data: what it reads, and the page those reads make (its title, its parts, their lines, fields and keys, and
//! what each press does). One view draws every place (`view::Sheet`), so a place is a `Place` and nothing else. Its position
//! is the platform's own address of it: what no place here draws opens there, at that very address.

use std::collections::{HashMap, HashSet};
use std::rc::Rc;
use std::time::Duration;

use chrono::{DateTime, Utc};
use galaius_ui_core::client::{said_of, Error};
use galaius_ui_core::lists::Named;
use galaius_ui_core::platform::Pending;
use gpui_kit::assets::IconName;

pub use crate::board::Tone;
use crate::reader::File;
use crate::view::HisReads;
use crate::words::Language;

pub mod view;

/// A change of what a place holds.
pub type Put<D> = Box<dyn FnOnce(&mut D)>;

pub trait Place: 'static {
    /// What it holds: its answers, and what he chose on it.
    type Data: Default + 'static;

    /// Whether it draws the page at `address`.
    fn draws(address: &str) -> bool;

    /// What it reads where he is, as far as it is known now.
    fn reads(on: &On<Self::Data>) -> Vec<Read<Self::Data>>;

    fn page(on: &On<Self::Data>) -> Page<Self::Data>;

    /// He went to another place: what only held for this visit goes.
    fn left(_data: &mut Self::Data) {}
}

/// Where he is on a place, and what it knows.
pub struct On<'a, D> {
    pub data: &'a D,
    pub address: &'a str,
    pub language: Language,
    pub now: DateTime<Utc>,
    pub narrow: bool,
    /// What its fields hold, by name.
    pub fields: &'a HashMap<String, String>,
    /// The presses on their way, by key.
    pub busy: &'a HashSet<String>,
    /// The reads that failed, by key.
    pub errors: &'a HashMap<String, Error>,
    /// Who signed in, and the workspace he is in.
    pub me: &'a str,
    /// His name, where he gave one.
    pub called: &'a str,
    pub workspace: &'a str,
}

impl<D> On<'_, D> {
    /// What the address says of `name`.
    pub fn said(&self, name: &str) -> Option<String> {
        said_of(self.address, name)
    }

    /// The words in field `name`.
    pub fn field(&self, name: &str) -> &str {
        self.fields.get(name).map_or("", |words| words.trim())
    }

    pub fn going(&self, key: &str) -> bool {
        self.busy.contains(key)
    }
}

/// One thing read, and where its answer goes.
pub struct Read<D> {
    pub key: String,
    /// Read again this often; None: once.
    pub every: Option<Duration>,
    pub ask: Rc<dyn Fn(HisReads) -> Pending<Result<Put<D>, Error>>>,
}

impl<D: 'static> Read<D> {
    pub fn of<A: 'static>(key: impl Into<String>, ask: impl Fn(HisReads) -> Pending<Result<A, Error>> + 'static, put: impl Fn(&mut D, A) + 'static) -> Self {
        let put = Rc::new(put);
        let ask = move |reads| -> Pending<Result<Put<D>, Error>> {
            let (asked, put) = (ask(reads), put.clone());
            Box::pin(async move { asked.await.map(|answer| Box::new(move |data: &mut D| put(data, answer)) as Put<D>) })
        };
        Self { key: key.into(), every: None, ask: Rc::new(ask) }
    }

    /// The same where a server without it is no failure: it says nothing then.
    pub fn maybe<A: Default + 'static>(key: impl Into<String>, ask: impl Fn(HisReads) -> Pending<Result<A, Error>> + 'static, put: impl Fn(&mut D, A) + 'static) -> Self {
        let asked = move |reads| -> Pending<Result<A, Error>> {
            let asked = ask(reads);
            Box::pin(async move { asked.await.or_else(|error| if matches!(error.status(), Some(403 | 404)) { Ok(A::default()) } else { Err(error) }) })
        };
        Self::of(key, asked, put)
    }

    pub fn every(self, seconds: u64) -> Self {
        Self { every: Some(Duration::from_secs(seconds)), ..self }
    }
}

/// What a press does.
pub enum Act<D> {
    Rest,
    /// To the page at an address, drawn here or the platform's.
    Go(String),
    /// To the platform's own page at an address, whatever is drawn here.
    Web(String),
    /// Something elsewhere, in his browser.
    Out(String),
    Project(Named),
    Conversation(String, String),
    Copy(String),
    /// Something he chose, held by the place.
    Set(Rc<dyn Fn(&mut D)>),
    Send(Rc<Deed<D>>),
}

impl<D> Clone for Act<D> {
    fn clone(&self) -> Self {
        match self {
            Self::Rest => Self::Rest,
            Self::Go(address) => Self::Go(address.clone()),
            Self::Web(address) => Self::Web(address.clone()),
            Self::Out(address) => Self::Out(address.clone()),
            Self::Project(project) => Self::Project(project.clone()),
            Self::Conversation(run, title) => Self::Conversation(run.clone(), title.clone()),
            Self::Copy(words) => Self::Copy(words.clone()),
            Self::Set(set) => Self::Set(set.clone()),
            Self::Send(deed) => Self::Send(deed.clone()),
        }
    }
}

impl<D: 'static> Act<D> {
    pub fn go(address: impl Into<String>) -> Self {
        Self::Go(address.into())
    }

    pub fn web(address: impl Into<String>) -> Self {
        Self::Web(address.into())
    }

    pub fn set(set: impl Fn(&mut D) + 'static) -> Self {
        Self::Set(Rc::new(set))
    }

    /// `send` under `key`: one at a time, its refusal said beside the key that was pressed, and everything read again after it.
    pub fn send(key: impl Into<String>, send: impl Fn(Errand<D>) -> Pending<Result<After<D>, Error>> + 'static) -> Self {
        Self::Send(Rc::new(Deed { key: key.into(), question: None, given: false, send: Box::new(send) }))
    }

    /// The same with a file he picks first (`Errand::given`): none picked, nothing is sent.
    pub fn given(key: impl Into<String>, send: impl Fn(Errand<D>) -> Pending<Result<After<D>, Error>> + 'static) -> Self {
        Self::Send(Rc::new(Deed { key: key.into(), question: None, given: true, send: Box::new(send) }))
    }

    /// The same, once he said yes to `question`.
    pub fn ask(key: impl Into<String>, question: Question, send: impl Fn(Errand<D>) -> Pending<Result<After<D>, Error>> + 'static) -> Self {
        Self::Send(Rc::new(Deed { key: key.into(), question: Some(question), given: false, send: Box::new(send) }))
    }

    /// `deed` done only once he said yes to `question`.
    pub fn asked(deed: Rc<Deed<D>>, question: Question) -> Self {
        Self::Send(Rc::new(Deed { key: deed.key.clone(), question: Some(question), given: deed.given, send: Box::new(move |errand| (deed.send)(errand)) }))
    }

    fn deed(&self) -> Option<&Rc<Deed<D>>> {
        match self {
            Self::Send(deed) => Some(deed),
            _ => None,
        }
    }
}

/// Something sent to the server.
pub struct Deed<D> {
    pub key: String,
    pub question: Option<Question>,
    /// It goes with a file he picks.
    given: bool,
    send: Sends<D>,
}

type Sends<D> = Box<dyn Fn(Errand<D>) -> Pending<Result<After<D>, Error>>>;

/// What he is asked first.
#[derive(Debug, Clone, Default)]
pub struct Question {
    pub title: String,
    pub words: Vec<String>,
    pub yes: String,
    pub no: String,
    /// It takes something away.
    pub danger: bool,
}

/// What a deed goes with.
pub struct Errand<D> {
    pub reads: HisReads,
    pub fields: HashMap<String, String>,
    /// The file he picked for it, read.
    pub given: Option<Vec<u8>>,
    news: async_channel::Sender<Put<D>>,
}

impl<D> Errand<D> {
    pub fn field(&self, name: &str) -> String {
        self.fields.get(name).map(|words| words.trim().to_owned()).unwrap_or_default()
    }

    /// What the place holds changed on the way.
    pub fn tell(&self, put: impl FnOnce(&mut D) + 'static) {
        let _ = self.news.try_send(Box::new(put));
    }
}

/// What comes after a deed is done.
pub struct After<D> {
    pub put: Option<Put<D>>,
    pub act: Act<D>,
    /// The fields emptied.
    pub clears: Vec<String>,
    /// A file handed over to him: its name, its bytes.
    pub hand: Option<(String, Vec<u8>)>,
}

impl<D> Default for After<D> {
    fn default() -> Self {
        Self { put: None, act: Act::Rest, clears: Vec::new(), hand: None }
    }
}

impl<D> After<D> {
    pub fn act(act: Act<D>) -> Self {
        Self { act, ..Self::default() }
    }

    pub fn put(put: impl FnOnce(&mut D) + 'static) -> Self {
        Self { put: Some(Box::new(put)), ..Self::default() }
    }

    pub fn clears(self, clears: &[&str]) -> Self {
        Self { clears: clears.iter().map(|name| (*name).to_owned()).collect(), ..self }
    }
}

/// `asked` as a deed whose answer changes nothing by itself.
pub fn done<D: 'static, A: 'static>(asked: Pending<Result<A, Error>>) -> Pending<Result<After<D>, Error>> {
    Box::pin(async move { asked.await.map(|_| After::default()) })
}

pub struct Page<D> {
    /// The way back: the pages above it, the nearest last.
    pub above: Vec<Key<D>>,
    pub face: Face,
    pub title: String,
    pub note: Vec<Word>,
    pub keys: Vec<Key<D>>,
    pub tabs: Vec<Key<D>>,
    /// A list beside its parts: the ones to choose among.
    pub aside: Option<Part<D>>,
    /// The one he chose there, over its parts.
    pub chosen: Option<Line<D>>,
    pub parts: Vec<Part<D>>,
    /// What stands at the right of its parts, under them on a phone.
    pub side: Vec<Part<D>>,
    /// What stands over the page until he closes it.
    pub over: Option<Over<D>>,
}

pub struct Over<D> {
    pub title: String,
    pub items: Vec<Item<D>>,
    /// Its last line.
    pub keys: Vec<Key<D>>,
    pub close: Act<D>,
    pub waits: bool,
}

impl<D> Default for Over<D> {
    fn default() -> Self {
        Self { title: String::new(), items: Vec::new(), keys: Vec::new(), close: Act::Rest, waits: false }
    }
}

impl<D> Default for Page<D> {
    fn default() -> Self {
        Self { above: Vec::new(), face: Face::None, title: String::new(), note: Vec::new(), keys: Vec::new(), tabs: Vec::new(), aside: None, chosen: None, parts: Vec::new(), side: Vec::new(), over: None }
    }
}

/// How a part holds its items.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub enum Shape {
    /// One panel, a line between two items.
    #[default]
    Panel,
    /// On the page's own ground.
    Plain,
    /// Cards side by side, each at least this wide.
    Cards(f32),
    /// Faces side by side, each over its name.
    Tiles,
}

pub struct Part<D> {
    pub icon: Option<IconName>,
    pub title: String,
    pub count: Option<usize>,
    pub hint: String,
    /// Said when he asks what it is.
    pub about: String,
    pub keys: Vec<Key<D>>,
    pub items: Vec<Item<D>>,
    pub shape: Shape,
    /// Its answer is on its way.
    pub waits: bool,
    /// The items shown until he asks for every one (0: all).
    pub first: usize,
}

impl<D> Default for Part<D> {
    fn default() -> Self {
        Self { icon: None, title: String::new(), count: None, hint: String::new(), about: String::new(), keys: Vec::new(), items: Vec::new(), shape: Shape::Panel, waits: false, first: 0 }
    }
}

pub enum Item<D> {
    Line(Line<D>),
    Words(Word),
    /// A small title over what follows.
    Head(String),
    /// Written words, as a document.
    Prose(String),
    /// Words to take as they are, and what they are written in.
    Code(String, String),
    /// A file, read here whatever it is.
    File(File),
    Field(Field<D>),
    /// One of several: its name, then each, the one in force lit.
    Choice(String, Vec<Key<D>>),
    Keys(Vec<Key<D>>),
    Meter(Meter),
    Chart(Chart),
}

/// Words, how they are lit, and whether they stand in a frame of their own.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Word {
    pub tone: Tone,
    pub words: String,
    pub framed: bool,
}

impl Word {
    pub fn quiet(words: impl Into<String>) -> Self {
        Self { words: words.into(), ..Self::default() }
    }

    pub fn of(tone: Tone, words: impl Into<String>) -> Self {
        Self { tone, words: words.into(), framed: false }
    }

    pub fn framed(tone: Tone, words: impl Into<String>) -> Self {
        Self { tone, words: words.into(), framed: true }
    }
}

/// What stands before a name.
#[derive(Debug, Clone, Default, PartialEq)]
pub enum Face {
    #[default]
    None,
    Icon(IconName),
    /// A project's letters on its accent.
    Tile(String, Option<String>),
    /// Someone's photo, else their letters on the ground their key gives.
    Person(String, String),
    /// The picture an organisation gave itself, else the icon.
    Own(String, IconName),
    /// An agent's role.
    Role(String, String),
    /// A service's own mark, else its name's letters.
    Service(String, String),
}

pub struct Line<D> {
    pub face: Face,
    pub title: String,
    pub words: Vec<Word>,
    /// Said on hover: what it means.
    pub about: String,
    /// At its right: how it stands.
    pub aside: Vec<Word>,
    pub meters: Vec<Meter>,
    /// The small faces under its name: who is in it, what it uses.
    pub marks: Vec<Face>,
    pub keys: Vec<Key<D>>,
    pub act: Act<D>,
    pub lit: bool,
    /// What it opens on.
    pub under: Vec<Item<D>>,
}

impl<D> Default for Line<D> {
    fn default() -> Self {
        Self { face: Face::None, title: String::new(), words: Vec::new(), about: String::new(), aside: Vec::new(), meters: Vec::new(), marks: Vec::new(), keys: Vec::new(), act: Act::Rest, lit: false, under: Vec::new() }
    }
}

impl<D> Line<D> {
    /// `page` as this one's own: its name, its words, its keys at the head.
    pub fn headed(self, page: Page<D>) -> Page<D> {
        Page { face: self.face, title: self.title, note: self.words, keys: self.keys, ..page }
    }
}

/// How much of something is used, as its server says it.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Meter {
    pub name: String,
    /// 0 to 1.
    pub part: f32,
    pub words: String,
    pub tone: Tone,
}

/// How many, one after the other.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Chart {
    /// Each by its name.
    pub points: Vec<(String, f64)>,
    /// Said under its two ends.
    pub from: String,
    pub to: String,
}

impl<D> Clone for Key<D> {
    fn clone(&self) -> Self {
        Self { words: self.words.clone(), dot: self.dot.clone(), act: self.act.clone(), ..*self }
    }
}

pub struct Key<D> {
    pub words: String,
    pub icon: Option<IconName>,
    /// Its icon alone, its words said on hover.
    pub small: bool,
    pub strong: bool,
    pub danger: bool,
    /// It is the one in force.
    pub lit: bool,
    pub off: bool,
    /// It turns something on or off: which it is now.
    pub switch: Option<bool>,
    /// Among a choice: the accent it stands for, by its name.
    pub dot: Option<String>,
    pub act: Act<D>,
}

impl<D: 'static> Key<D> {
    pub fn new(words: impl Into<String>, act: Act<D>) -> Self {
        Self { words: words.into(), icon: None, small: false, strong: false, danger: false, lit: false, off: false, switch: None, dot: None, act }
    }

    pub fn switch(words: impl Into<String>, on: bool, act: Act<D>) -> Self {
        Self { switch: Some(on), ..Self::new(words, act) }
    }

    pub fn icon(self, icon: IconName) -> Self {
        Self { icon: Some(icon), ..self }
    }

    pub fn small(self) -> Self {
        Self { small: true, ..self }
    }

    pub fn strong(self) -> Self {
        Self { strong: true, ..self }
    }

    pub fn danger(self) -> Self {
        Self { danger: true, ..self }
    }

    pub fn dot(self, accent: impl Into<String>) -> Self {
        Self { dot: Some(accent.into()), ..self }
    }

    pub fn lit(self, lit: bool) -> Self {
        Self { lit, ..self }
    }

    pub fn off(self, off: bool) -> Self {
        Self { off, ..self }
    }
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Writing {
    #[default]
    Line,
    Search,
    Secret,
    /// Several lines.
    Text,
}

pub struct Field<D> {
    /// Its own: the same name is the same field, with what he wrote in it.
    pub name: String,
    pub label: String,
    pub hint: String,
    /// What it holds before he writes.
    pub first: String,
    pub writing: Writing,
    /// Why what it holds will not do.
    pub problem: String,
    pub wide: f32,
    /// Enter pressed in it.
    pub enter: Act<D>,
    /// Leaving it is as good as Enter.
    pub leaves: bool,
}

impl<D> Field<D> {
    pub fn new(name: impl Into<String>, label: impl Into<String>, hint: impl Into<String>) -> Self {
        Self { name: name.into(), label: label.into(), hint: hint.into(), first: String::new(), writing: Writing::Line, problem: String::new(), wide: 480.0, enter: Act::Rest, leaves: false }
    }
}

/// Words as he types them and as they are found: case and accents aside.
pub fn finds(sought: &str, words: &[&str]) -> bool {
    let sought = galaius_ui_core::words::plain(sought.trim());
    sought.is_empty() || words.iter().any(|words| galaius_ui_core::words::plain(words).contains(&sought))
}
