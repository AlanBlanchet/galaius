//! The one view that draws a place (`Place`): it reads what the place asks for, keeps what he writes in its fields, does what
//! a press says, and draws the page the place makes of all that.

use std::collections::{HashMap, HashSet};
use std::rc::Rc;
use std::sync::Arc;

use chrono::Utc;
use futures_util::FutureExt as _;
use galaius_ui_core::client::Error;
use galaius_ui_core::platform::{Here, Platform};
use galaius_ui_core::roster;
use gpui_kit::assets::IconName;
use gpui_kit::component::chart::AreaChart;
use gpui_kit::component::input::{Input, InputEvent, InputState, Textarea, TextareaState};
use gpui_kit::component::text::TextView;
use gpui_kit::component::Sizable as _;
use gpui_kit::prelude::*;
use gpui_kit::*;

use super::{Act, Chart, Deed, Errand, Face, Field, Item, Key, Line, Meter, On, Over, Page, Part, Place, Put, Shape, Tone, Word, Writing};
use crate::board::{Leads, Press};
use crate::brand::{Logos, Worn};
use crate::kit::{Drawn, Pressed as _};
use crate::reader::{fenced, File, Reader, With};
use crate::shell::{self, Shell as _};
use crate::theme::Theme;
use crate::view::{error_words, faithful, HisReads, Words as Said, LATE};
use crate::words::{fill, Language, Words as _};

/// The list beside a place's parts, a line's face, and how wide a meter is.
const ASIDE: f32 = 320.0;
/// A key with more letters than this goes under its line on a phone.
const LONG: usize = 14;
const FACE: f32 = 24.0;
/// A tile, the face in it, and the small faces of a line: past this many, how many more.
const TILE: f32 = 108.0;
const TILE_FACE: f32 = 48.0;
const MARK: f32 = 20.0;
const MARKS: usize = 5;
const METER: f32 = 88.0;
const CHART: f32 = 200.0;
/// The question he answers first.
const QUESTION: f32 = 460.0;
/// What stands over the page.
const OVER: f32 = 640.0;

/// What the window gives each of its places.
#[derive(Clone)]
pub struct Ground {
    pub here: Here,
    pub theme: Theme,
    pub worn: Worn,
    pub language: Language,
    pub reads: Option<HisReads>,
    /// Who signed in.
    pub me: String,
    /// His name, where he gave one.
    pub called: String,
    /// The pictures people and organisations gave themselves, by their ids.
    pub portraits: Portraits,
}

pub type Portraits = Arc<HashMap<String, Arc<Image>>>;

enum Written {
    Line(Entity<InputState>),
    Text(Entity<TextareaState>),
}

impl Written {
    fn words(&self, cx: &App) -> String {
        match self {
            Self::Line(field) => field.read(cx).value().to_string(),
            Self::Text(field) => field.read(cx).value().to_string(),
        }
    }

    fn write(&self, words: &str, window: &mut Window, cx: &mut App) {
        match self {
            Self::Line(field) => field.update(cx, |field, cx| field.set_value(words.to_owned(), window, cx)),
            Self::Text(field) => field.update(cx, |field, cx| field.set_value(words.to_owned(), window, cx)),
        }
    }
}

pub struct Sheet<P: Place> {
    ground: Ground,
    address: String,
    data: P::Data,
    reading: HashMap<String, Task<()>>,
    errors: HashMap<String, Error>,
    /// The reads that answered; true: with what is kept from an earlier time, the server not having said yet what is so now.
    answered: HashMap<String, bool>,
    /// What stands from an earlier time is said to be so: the server takes its time.
    late: bool,
    waking: Task<()>,
    written: HashMap<String, Written>,
    /// What closes what stands over the page, as last drawn.
    close: Act<P::Data>,
    /// What Enter does in each field, as last drawn.
    /// What Enter does in each of its fields, and whether leaving it does too.
    enters: HashMap<String, (Act<P::Data>, bool)>,
    busy: HashSet<String>,
    /// The deed the server refused, and why: said beside its key until his next press.
    refused: Option<(String, String)>,
    question: Option<Rc<Deed<P::Data>>>,
    /// The parts shown whole.
    whole: HashSet<String>,
    copied: Option<String>,
    /// Where he was on each page of it.
    scrolls: HashMap<String, ScrollHandle>,
    /// The files it shows, and the draw each was last seen in.
    readers: Vec<(File, Entity<Reader>, usize)>,
    draws: usize,
    logos: Entity<Logos>,
    /// The window is a phone's.
    narrow: bool,
    /// Numbers what is drawn.
    drawn: usize,
}

impl<P: Place> EventEmitter<Leads> for Sheet<P> {}

impl<P: Place> Drawn for Sheet<P> {
    fn theme(&self) -> &Theme {
        &self.ground.theme
    }
}

impl<P: Place> Sheet<P> {
    pub fn new(ground: Ground, cx: &mut Context<Self>) -> Self {
        let logos = cx.new(|_| Logos::default());
        cx.observe(&logos, |_, _, cx| cx.notify()).detach();
        Self {
            ground,
            address: String::new(),
            data: P::Data::default(),
            reading: HashMap::new(),
            errors: HashMap::new(),
            answered: HashMap::new(),
            late: false,
            waking: Task::ready(()),
            written: HashMap::new(),
            close: Act::Rest,
            enters: HashMap::new(),
            busy: HashSet::new(),
            refused: None,
            question: None,
            whole: HashSet::new(),
            copied: None,
            scrolls: HashMap::new(),
            readers: Vec::new(),
            draws: 0,
            logos,
            narrow: false,
            drawn: 0,
        }
    }

    /// To its page at `address`.
    fn go(&mut self, address: String, cx: &mut Context<Self>) {
        self.address = address;
        (self.refused, self.question, self.copied) = (None, None, None);
        self.settle(cx);
        cx.notify();
    }

    fn on<R>(&self, narrow: bool, cx: &App, of: impl FnOnce(&On<P::Data>) -> R) -> R {
        let fields = self.fields(cx);
        of(&On { data: &self.data, address: &self.address, language: self.ground.language, now: Utc::now(), narrow, fields: &fields, busy: &self.busy, errors: &self.errors, me: &self.ground.me, called: &self.ground.called, workspace: self.ground.reads.as_ref().map_or("", HisReads::workspace) })
    }

    fn fields(&self, cx: &App) -> HashMap<String, String> {
        self.written.iter().map(|(name, field)| (name.clone(), field.words(cx))).collect()
    }

    /// What it reads where he is: the ones not under way begin, the ones of another page end.
    fn settle(&mut self, cx: &mut Context<Self>) {
        let Some(reads) = self.ground.reads.clone() else { return };
        // What a read said last stands until its server answers; what stands may lead to more reads.
        let wanted = loop {
            let wanted = self.on(self.narrow, cx, P::reads);
            let kept: Vec<_> = wanted.iter().filter(|read| !self.answered.contains_key(&read.key)).filter_map(|read| Some((read.key.clone(), (read.ask)(reads.kept()).now_or_never()?.ok()?))).collect();
            if kept.is_empty() {
                break wanted;
            }
            for (key, put) in kept {
                self.answered.insert(key, true);
                put(&mut self.data);
            }
        };
        self.reading.retain(|key, _| wanted.iter().any(|read| read.key == *key));
        self.errors.retain(|key, _| wanted.iter().any(|read| read.key == *key));
        for read in wanted {
            if self.reading.contains_key(&read.key) {
                continue;
            }
            let (key, reads) = (read.key.clone(), reads.clone());
            let task = cx.spawn(async move |sheet, cx| loop {
                let answer = (read.ask)(reads.clone()).await;
                // What came may say it changes no more.
                let every = sheet.update(cx, |sheet, cx| {
                    sheet.take(&key, answer, cx);
                    sheet.on(sheet.narrow, cx, P::reads).into_iter().find(|read| read.key == key).and_then(|read| read.every)
                });
                let Ok(Some(every)) = every else { return };
                cx.background_executor().timer(every).await;
            });
            self.reading.insert(read.key, task);
        }
    }

    fn take(&mut self, key: &str, answer: Result<Put<P::Data>, Error>, cx: &mut Context<Self>) {
        match answer {
            Ok(put) => {
                self.errors.remove(key);
                self.answered.insert(key.to_owned(), false);
                put(&mut self.data);
                self.settle(cx);
            }
            Err(Error::SignedOut) => cx.emit(Leads::SignedOut),
            // What it had stays.
            Err(error) => {
                // Which read it was: the page says only why.
                log::warn!("not read: {} ({:?})", key.split('|').next().unwrap_or_default(), error.status());
                self.errors.insert(key.to_owned(), error);
            }
        }
        cx.notify();
    }

    /// Something it asked for has neither come nor failed.
    fn comes(&self) -> bool {
        self.errors.is_empty() || self.reading.keys().any(|key| !self.answered.contains_key(key) && !self.errors.contains_key(key))
    }

    /// What it shows is from an earlier time, and the server has been asked for a while.
    fn updates(&self) -> bool {
        self.late && self.reading.keys().any(|key| self.answered.get(key) == Some(&true) && !self.errors.contains_key(key))
    }

    /// Why what he looks at is not what the server says now, with a way to ask again.
    fn failed(&self, id: &'static str, cx: &mut Context<Self>) -> Option<Div> {
        let language = self.ground.language;
        let why = fill(language.not_updated(), error_words(self.errors.values().next()?, false, language));
        Some(self.unread(id, why, language, cx.listener(|sheet, _: &ClickEvent, _, cx| {
            sheet.errors.clear();
            sheet.again(cx);
            cx.notify();
        })))
    }

    fn again(&mut self, cx: &mut Context<Self>) {
        self.reading.clear();
        self.settle(cx);
    }

    fn press(&mut self, act: &Act<P::Data>, window: &mut Window, cx: &mut Context<Self>) {
        self.refused = None;
        match act {
            Act::Rest => {}
            Act::Go(address) if P::draws(address) => {
                P::left(&mut self.data);
                self.go(address.clone(), cx);
            }
            Act::Go(address) => cx.emit(Leads::Go(address.clone())),
            Act::Web(address) => self.ground.here.open(&self.ground.here.server().page(address)),
            Act::Out(address) => self.ground.here.open(address),
            Act::Project(project) => cx.emit(Leads::To(Press::Project(project.clone()), String::new())),
            Act::Conversation(run, title) => cx.emit(Leads::To(Press::Conversation(run.clone()), title.clone())),
            Act::Copy(words) => {
                cx.write_to_clipboard(ClipboardItem::new_string(words.clone()));
                self.copied = Some(words.clone());
            }
            Act::Set(set) => {
                set(&mut self.data);
                self.settle(cx);
            }
            Act::Send(deed) if deed.question.is_some() => self.question = Some(deed.clone()),
            Act::Send(deed) => self.send(deed.clone(), window, cx),
        }
        cx.notify();
    }

    fn send(&mut self, deed: Rc<Deed<P::Data>>, window: &mut Window, cx: &mut Context<Self>) {
        let Some(reads) = self.ground.reads.clone() else { return };
        if !self.busy.insert(deed.key.clone()) {
            return;
        }
        let (news, told) = async_channel::unbounded::<Put<P::Data>>();
        // Asked during his press: a browser opens its chooser at no other time.
        let picked = deed.given.then(|| shell::Here::pick(cx));
        let fields = self.fields(cx);
        cx.spawn(async move |sheet, cx| {
            while let Ok(put) = told.recv().await {
                let heard = sheet.update(cx, |sheet, cx| {
                    put(&mut sheet.data);
                    cx.notify();
                });
                if heard.is_err() {
                    return;
                }
            }
        })
        .detach();
        cx.spawn_in(window, async move |sheet, cx| {
            let given = match picked {
                Some(picked) => picked.await.into_iter().next(),
                None => None,
            };
            let (left, given) = match given {
                Some(given) => match given.bytes.await {
                    Ok(bytes) => (None, Some(bytes)),
                    Err(why) => (Some((given.name, why)), None),
                },
                None => (None, None),
            };
            if deed.given && given.is_none() {
                let _ = sheet.update(cx, |sheet, cx| {
                    sheet.busy.remove(&deed.key);
                    // Picked, and not read; a chooser he closed says nothing.
                    sheet.refused = left.map(|(name, why)| (deed.key.clone(), why.said(&name, sheet.ground.language)));
                    cx.notify();
                });
                return;
            }
            let sent = (deed.send)(Errand { reads, fields, given, news }).await;
            let _ = sheet.update_in(cx, |sheet, window, cx| {
                sheet.busy.remove(&deed.key);
                match sent {
                    Ok(after) => {
                        for name in &after.clears {
                            if let Some(field) = sheet.written.get(name) {
                                field.write("", window, cx);
                            }
                        }
                        after.put.into_iter().for_each(|put| put(&mut sheet.data));
                        if let Some(Err(error)) = after.hand.map(|(name, bytes)| sheet.ground.here.hand(&name, bytes)) {
                            sheet.refused = Some((deed.key.clone(), error_words(&error, false, sheet.ground.language)));
                            return cx.notify();
                        }
                        // What is shown is what is in force now, here and in the window's own lists.
                        sheet.again(cx);
                        cx.emit(Leads::Changed);
                        sheet.press(&after.act, window, cx);
                    }
                    Err(Error::SignedOut) => cx.emit(Leads::SignedOut),
                    Err(error) => {
                        sheet.refused = Some((deed.key.clone(), error_words(&error, false, sheet.ground.language)));
                        sheet.again(cx);
                    }
                }
                cx.notify();
            });
        })
        .detach();
    }

    // ---- drawing ------------------------------------------------------------------------------------------------

    fn id(&mut self, of: &'static str) -> ElementId {
        self.drawn += 1;
        (of, self.drawn).into()
    }

    /// An element that does `act` when pressed.
    fn pressed(&self, element: Stateful<Div>, act: &Act<P::Data>, cx: &mut Context<Self>) -> Stateful<Div> {
        element.on_press(Self::does(act, cx))
    }

    fn does(act: &Act<P::Data>, cx: &mut Context<Self>) -> Box<dyn Fn(&ClickEvent, &mut Window, &mut App)> {
        let act = act.clone();
        Box::new(cx.listener(move |sheet, _: &ClickEvent, window, cx| {
            cx.stop_propagation();
            sheet.press(&act, window, cx);
        }))
    }

    fn going(&self, act: &Act<P::Data>) -> bool {
        act.deed().is_some_and(|deed| self.busy.contains(&deed.key))
    }

    fn key(&mut self, key: &Key<P::Data>, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour) = (self.ground.theme.size, self.ground.theme.colour);
        let (id, off) = (self.id("key"), key.off || self.going(&key.act));
        let copied = matches!(&key.act, Act::Copy(words) if self.copied.as_ref() == Some(words));
        let words: SharedString = if copied { self.ground.language.copied_answer().into() } else { key.words.clone().into() };
        let tint = if key.danger { colour.danger } else if key.lit { colour.primary_text } else { colour.text_strong };
        let icon = if copied { Some(IconName::Check) } else { key.icon };
        let drawn = if let Some(on) = key.switch {
            let ground = if on { colour.primary } else { colour.border_strong };
            let track = div().flex_none().w(px(40.0)).h(px(20.0)).p(px(2.0)).rounded_full().bg(ground).flex().when(on, |track| track.justify_end()).child(div().size(px(16.0)).rounded_full().bg(colour.panel));
            div().id(id).flex_none().h(px(36.0)).px(size.s8).flex().items_center().gap(size.s8).rounded(size.radius_control).hover(move |style| style.bg(colour.hover)).child(track).child(div().font_weight(FontWeight::SEMIBOLD).text_color(colour.text).child(words))
        } else if let Some(icon) = icon.filter(|_| key.small) {
            let mark = if self.going(&key.act) { self.turning(18.0, tint) } else { self.icon(icon, 18.0, tint).into_any_element() };
            div().id(id).flex_none().size(px(36.0)).flex().items_center().justify_center().rounded(size.radius_control).when(key.lit, |key| key.bg(colour.primary_ground)).hover(move |style| style.bg(colour.strong)).child(mark).tooltip(move |_, cx| cx.new(|_| Said(words.to_string(), px(0.0))).into())
        } else {
            let ink = if key.strong && !off { colour.on_primary } else { tint };
            // One that does nothing now stays still under the pointer.
            let ground = if off { div().id(id).flex().items_center().justify_center().rounded(size.radius_control).border_1().border_color(colour.border).bg(colour.panel).text_color(colour.text_strong) } else { self.button(id, "", key.strong) };
            ground
                .flex_none()
                .h(px(36.0))
                .px(size.s12)
                .font_weight(FontWeight::SEMIBOLD)
                .when(key.lit && !key.strong, |key| key.bg(colour.primary_ground).border_color(colour.primary_border))
                .when(key.danger && !key.strong, |key| key.border_color(colour.danger).text_color(colour.danger))
                .when(key.strong && off, |key| key.bg(colour.primary_ground).border_0().text_color(colour.text_weak))
                .children(icon.map(|icon| self.icon(icon, 16.0, ink).mr(size.s8)))
                .child(words)
        };
        let drawn = drawn.when(off, |key| key.opacity(0.6).cursor_default());
        if off { drawn.into_any_element() } else { self.pressed(drawn, &key.act, cx).into_any_element() }
    }

    fn keys(&mut self, keys: &[Key<P::Data>], cx: &mut Context<Self>) -> Vec<AnyElement> {
        keys.iter().map(|key| self.key(key, cx)).collect()
    }

    /// Why the last of `acts` was refused.
    fn refusal<'a>(&self, acts: impl IntoIterator<Item = &'a Act<P::Data>>) -> Option<Div> {
        let (key, why) = self.refused.as_ref()?;
        acts.into_iter().any(|act| act.deed().is_some_and(|deed| deed.key == *key)).then(|| div().text_color(self.ground.theme.colour.danger).child(why.clone()))
    }

    fn word(&self, word: &Word) -> Div {
        let (size, colour) = (self.ground.theme.size, self.ground.theme.colour);
        let tint = word.tone.tint(&colour);
        let ground = match word.tone {
            Tone::Good => colour.success_ground,
            Tone::Asks => colour.warning_ground,
            Tone::Bad => colour.danger_ground,
            Tone::Quiet => colour.panel,
        };
        let words = div().min_w_0().text_color(tint).when(word.framed && word.tone == Tone::Good, |word| word.child(self.icon(IconName::CircleCheck, 14.0, tint).mr(size.s4))).child(word.words.clone());
        if word.framed { words.flex_none().h(px(24.0)).px(size.s8).flex().items_center().rounded(size.radius_control).border_1().border_color(if word.tone == Tone::Quiet { colour.border } else { tint }).bg(ground).text_size(size.caption).line_height(size.caption_line) } else { words }
    }

    fn words(&self, words: &[Word]) -> Vec<Div> {
        words.iter().filter(|word| !word.words.is_empty()).map(|word| self.word(word)).collect()
    }

    fn chart(&mut self, chart: &Chart) -> Div {
        let (size, colour) = (self.ground.theme.size, self.ground.theme.colour);
        let id = self.id("chart");
        let drawn = AreaChart::new(chart.points.clone()).id(id).x(|(name, _)| SharedString::from(name.clone())).y(|(_, many)| *many).stroke(colour.primary).fill(colour.primary_ground).linear().x_axis(false).y_axis(true).y_tick_count(3).appear(false);
        div()
            .w_full()
            .child(div().w_full().h(px(CHART)).child(drawn))
            .child(div().w_full().flex().justify_between().text_size(size.caption).text_color(colour.text_weak).child(chart.from.clone()).child(chart.to.clone()))
    }

    fn meter(&self, meter: &Meter) -> Div {
        let (size, colour) = (self.ground.theme.size, self.ground.theme.colour);
        let tint = if meter.tone == Tone::Quiet { colour.primary } else { meter.tone.tint(&colour) };
        div()
            .flex()
            .flex_wrap()
            .items_center()
            .gap_x(size.s8)
            .text_size(size.caption)
            .child(div().max_w_full().truncate().text_color(colour.text).child(meter.name.clone()))
            .child(div().flex_none().w(px(METER)).h(px(6.0)).rounded_full().bg(colour.strong).child(div().h_full().rounded_full().bg(tint).w(relative(meter.part.clamp(0.0, 1.0)))))
            .child(div().text_color(colour.text_weak).child(meter.words.clone()))
    }

    fn face_of(&self, face: &Face, edge: f32, cx: &mut Context<Self>) -> Option<AnyElement> {
        let colour = self.ground.theme.colour;
        let letters = |key: &str, name: &str| roster::letters([(key, name)]).into_values().next().unwrap_or_default();
        Some(match face {
            Face::None => return None,
            Face::Icon(icon) => div().flex_none().w(px(edge)).flex().justify_center().child(self.icon(*icon, edge * 0.75, colour.text)).into_any_element(),
            Face::Own(id, icon) => match self.ground.portraits.get(id) {
                Some(picture) => img(picture.clone()).flex_none().size(px(edge)).rounded(px(6.0)).bg(rgb(0xffffff)).border_1().border_color(colour.border).object_fit(ObjectFit::Contain).into_any_element(),
                None => self.icon(*icon, edge * 0.75, colour.text).into_any_element(),
            },
            Face::Tile(name, accent) => self.tile(letters(name, name), accent.as_deref(), edge).into_any_element(),
            Face::Person(key, _) if self.ground.portraits.contains_key(key) => img(self.ground.portraits[key].clone()).flex_none().size(px(edge)).rounded_full().object_fit(ObjectFit::Cover).into_any_element(),
            Face::Person(key, name) => self.face(key, letters(key, name), edge).into_any_element(),
            Face::Role(role, name) => match self.ground.worn.role(role) {
                Some(picture) => self.face(role, "", edge).child(img(picture).flex_none().size(px((edge * 0.62).round()))).into_any_element(),
                None => self.face(role, letters(role, name), edge).into_any_element(),
            },
            Face::Service(key, name) => {
                let logo = self.logos.update(cx, |logos, cx| logos.of(key, &self.ground.worn, self.ground.reads.as_ref(), cx));
                match logo {
                    Some(logo) => self.disc(rgb(0xffffff).into(), edge).border_1().border_color(colour.border_weak).child(img(logo).flex_none().size(px(edge * 0.66)).object_fit(ObjectFit::Contain)).into_any_element(),
                    None => self.tile(letters(key, name), None, edge).into_any_element(),
                }
            }
        })
    }

    fn marks(&self, marks: &[Face], cx: &mut Context<Self>) -> Option<Div> {
        let shown = if marks.len() > MARKS { MARKS - 1 } else { marks.len() };
        let (size, colour) = (self.ground.theme.size, self.ground.theme.colour);
        let more = (marks.len() > shown).then(|| div().text_size(size.caption).text_color(colour.text_weak).child(format!("+{}", marks.len() - shown)));
        (!marks.is_empty()).then(|| div().flex().items_center().gap(size.s4).children(marks[..shown].iter().filter_map(|mark| self.face_of(mark, MARK, cx))).children(more))
    }

    /// Someone or something by its face, its name under it.
    fn face_card(&mut self, line: &Line<P::Data>, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour) = (self.ground.theme.size, self.ground.theme.colour);
        let (face, marks, going) = (self.face_of(&line.face, TILE_FACE, cx), self.marks(&line.marks, cx), self.going(&line.act));
        let refusal = self.refusal([&line.act]);
        let card = div()
            .id(self.id("tile"))
            .relative()
            .w_full()
            .h(px(152.0))
            .p(size.s8)
            .pt(size.s12)
            .flex()
            .flex_col()
            .items_center()
            .gap(size.s4)
            .rounded(size.radius_control)
            .border_1()
            .border_color(if line.lit { colour.primary_border } else { colour.border_weak })
            .bg(if line.lit { colour.primary_ground } else { colour.panel })
            .when(going, |card| card.opacity(0.6))
            .children(face)
            .child(div().w_full().h(size.body_line * 2.0).text_center().line_height(size.body_line).overflow_hidden().font_weight(FontWeight::MEDIUM).text_color(colour.text_strong).child(line.title.clone()))
            .children(marks)
            .when(line.lit, |card| card.child(div().absolute().top(size.s8).right(size.s8).child(self.icon(IconName::Check, 16.0, colour.primary_text))));
        let card = if matches!(line.act, Act::Rest) { card } else { self.pressed(card.hover(move |style| style.border_color(colour.border_strong)), &line.act, cx) };
        div().w_full().child(card).children(refusal).into_any_element()
    }

    fn line(&mut self, line: &Line<P::Data>, card: bool, window: &mut Window, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour) = (self.ground.theme.size, self.ground.theme.colour);
        let narrow = window.viewport_size().width <= size.phone;
        let leads = !matches!(line.act, Act::Rest);
        let face = self.face_of(&line.face, FACE, cx);
        let keys = self.keys(&line.keys, cx);
        let marks = self.marks(&line.marks, cx);
        let refusal = self.refusal(line.keys.iter().map(|key| &key.act).chain([&line.act]));
        let going = self.going(&line.act);
        let said = line.aside.iter().any(|word| !word.words.is_empty());
        let wraps = narrow && (!line.meters.is_empty() || said && line.keys.iter().any(|key| !key.small) || line.keys.iter().any(|key| !key.small && key.words.chars().count() > LONG));
        let row = div()
            .id(self.id("line"))
            .w_full()
            .min_h(px(44.0))
            .px(size.s12)
            .py(size.s8)
            .flex()
            .when(wraps, |row| row.flex_wrap())
            .items_center()
            .gap(size.s12)
            .rounded(size.radius_control)
            .when(line.lit, |row| row.bg(colour.primary_ground))
            .when(going, |row| row.opacity(0.6))
            .when(!line.about.is_empty(), |row| {
                let about = line.about.clone();
                row.tooltip(move |_, cx| cx.new(|_| Said(about.clone(), px(0.0))).into())
            })
            .children(face)
            .child(
                div()
                    .flex_1()
                    .min_w(px(if narrow { 120.0 } else { 0.0 }))
                    .child(div().truncate().font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(line.title.clone()))
                    .when(!line.words.is_empty(), |words| words.child(div().flex().flex_wrap().items_center().gap_x(size.s8).text_size(size.caption).line_height(size.caption_line).children(self.words(&line.words))))
                    .children(marks.map(|marks| marks.pt(size.s4))),
            )
            .when(!line.meters.is_empty(), |row| row.child(div().flex_none().flex().flex_col().items_end().children(line.meters.iter().map(|meter| self.meter(meter)))))
            .children(self.words(&line.aside).into_iter().map(|word| word.flex_none().max_w(px(if narrow && !wraps { 160.0 } else { 320.0 })).truncate()))
            .children(keys);
        let row = if leads { self.pressed(row.when(!line.lit, |row| row.hover(move |style| style.bg(colour.hover))), &line.act, cx) } else { row };
        let under: Vec<_> = self.items(&line.under, window, cx);
        div()
            .w_full()
            .when(card, |line| line.h_full())
            .child(row)
            .children(refusal.map(|why| why.px(size.s12).pb(size.s8)))
            .when(!under.is_empty(), |line| line.child(div().w_full().pl(px(if narrow { 12.0 } else { 48.0 })).pr(size.s12).pb(size.s12).flex().flex_col().gap(size.s12).children(under)))
            .into_any_element()
    }

    fn field(&mut self, field: &Field<P::Data>, window: &mut Window, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour) = (self.ground.theme.size, self.ground.theme.colour);
        self.enters.insert(field.name.clone(), (field.enter.clone(), field.leaves));
        if !self.written.contains_key(&field.name) {
            let (hint, first, secret) = (field.hint.clone(), field.first.clone(), field.writing == Writing::Secret);
            let written = if field.writing == Writing::Text {
                let text = cx.new(|cx| TextareaState::new(window, cx).auto_grow(3, 16).placeholder(hint).default_value(first));
                cx.subscribe(&text, |_, _, event: &InputEvent, cx| if matches!(event, InputEvent::Change) { cx.notify() }).detach();
                Written::Text(text)
            } else {
                let line = cx.new(|cx| InputState::new(window, cx).placeholder(hint).default_value(first).masked(secret));
                let name = field.name.clone();
                cx.subscribe_in(&line, window, move |sheet, _, event: &InputEvent, window, cx| match event {
                    InputEvent::Change => {
                        // What it reads may be what he looks for.
                        sheet.settle(cx);
                        cx.notify();
                    }
                    InputEvent::PressEnter { .. } | InputEvent::Blur => {
                        let left = matches!(event, InputEvent::Blur);
                        if let Some((enter, _)) = sheet.enters.get(&name).filter(|(enter, leaves)| !left || *leaves && enter.deed().is_some()).cloned() {
                            sheet.press(&enter, window, cx);
                        }
                    }
                    _ => {}
                })
                .detach();
                Written::Line(line)
            };
            self.written.insert(field.name.clone(), written);
            // What it holds is known to the page from the next frame.
            let sheet = cx.weak_entity();
            window.defer(cx, move |_, cx| drop(sheet.update(cx, |_, cx| cx.notify())));
        }
        let written = match &self.written[&field.name] {
            Written::Text(text) => Textarea::new(text).large().appearance(false).into_any_element(),
            Written::Line(line) if field.writing == Writing::Search => self.emptied(Input::new(line).large().appearance(false).prefix(div().pl(size.s4).pr(size.s8).child(self.icon(IconName::Search, 16.0, colour.text_weak))), line, self.ground.language, cx).into_any_element(),
            Written::Line(line) => Input::new(line).large().appearance(false).into_any_element(),
        };
        let boxed = div().w_full().rounded(size.radius_control).border_1().border_color(if field.problem.is_empty() { colour.border_strong } else { colour.danger }).bg(colour.panel);
        let boxed = if field.writing == Writing::Text { boxed.py(size.s4) } else { boxed.h(px(40.0)).flex().items_center() }.child(written);
        div()
            .w_full()
            .flex()
            .flex_col()
            .gap(size.s4)
            .when(!field.label.is_empty(), |drawn| drawn.child(div().font_weight(FontWeight::MEDIUM).text_color(colour.text_strong).child(field.label.clone())))
            .child(div().w_full().max_w(px(field.wide)).child(boxed).when(field.leaves && field.enter.deed().is_some(), |boxed| {
                let enter = field.enter.clone();
                // A press on the page's own ground leaves it too.
                boxed.on_mouse_down_out(cx.listener(move |sheet, _: &MouseDownEvent, window, cx| sheet.press(&enter, window, cx)))
            }))
            .when(!field.problem.is_empty(), |drawn| drawn.child(div().text_size(size.caption).text_color(colour.danger).child(field.problem.clone())))
            .children(self.refusal([&field.enter]).filter(|_| field.writing == Writing::Search))
            .into_any_element()
    }

    fn choice(&mut self, name: &str, keys: &[Key<P::Data>], cx: &mut Context<Self>) -> AnyElement {
        let (size, colour) = (self.ground.theme.size, self.ground.theme.colour);
        let chips: Vec<_> = keys
            .iter()
            .map(|key| {
                let (off, tint) = (key.off || self.going(&key.act), if key.lit { colour.primary_text } else { colour.text });
                let icon = if key.lit { Some(IconName::Check) } else { key.icon };
                let chip = div()
                    .id(self.id("chip"))
                    .flex_none()
                    .h(px(32.0))
                    .px(size.s12)
                    .flex()
                    .items_center()
                    .gap(size.s4)
                    .rounded_full()
                    .border_1()
                    .border_color(if key.lit { colour.primary_border } else { colour.border })
                    .bg(if key.lit { colour.primary_ground } else { colour.panel })
                    .text_color(tint)
                    .when(key.lit, |chip| chip.font_weight(FontWeight::SEMIBOLD))
                    .when(off, |chip| chip.opacity(0.6))
                    .children(key.dot.as_ref().map(|accent| div().flex_none().size(px(14.0)).rounded_full().bg(self.ground.theme.accent(accent).unwrap_or(colour.strong.into()))))
                    .children(icon.map(|icon| self.icon(icon, 14.0, tint)))
                    .child(key.words.clone());
                if off || key.lit && matches!(key.act, Act::Rest) { chip.into_any_element() } else { self.pressed(chip.hover(move |style| style.border_color(colour.border_strong)), &key.act, cx).into_any_element() }
            })
            .collect();
        let refusal = self.refusal(keys.iter().map(|key| &key.act));
        div()
            .flex()
            .flex_col()
            .gap(size.s4)
            .when(!name.is_empty(), |choice| choice.child(div().font_weight(FontWeight::MEDIUM).text_color(colour.text_strong).child(name.to_owned())))
            .child(div().flex().flex_wrap().gap(size.s8).children(chips))
            .children(refusal)
            .into_any_element()
    }

    /// `items`, the ones with nothing to say left out.
    fn items(&mut self, items: &[Item<P::Data>], window: &mut Window, cx: &mut Context<Self>) -> Vec<AnyElement> {
        items.iter().filter(|item| !matches!(item, Item::Words(word) if word.words.is_empty())).map(|item| self.item(item, window, cx)).collect()
    }

    fn item(&mut self, item: &Item<P::Data>, window: &mut Window, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour) = (self.ground.theme.size, self.ground.theme.colour);
        match item {
            Item::Line(line) => self.line(line, false, window, cx),
            Item::Words(word) if word.framed => div().flex().child(self.word(word)).into_any_element(),
            Item::Words(word) => self.word(word).into_any_element(),
            Item::Head(words) => div().pt(size.s8).font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(words.clone()).into_any_element(),
            Item::Prose(words) => div().w_full().min_w_0().text_color(colour.text).child(TextView::markdown(self.id("prose"), faithful(words)).selectable(true)).into_any_element(),
            Item::Code(words, language) => div().w_full().min_w_0().child(TextView::markdown(self.id("code"), fenced(words, language)).selectable(true)).into_any_element(),
            Item::File(file) => self.file(file, window, cx),
            Item::Field(field) => self.field(field, window, cx),
            Item::Choice(name, keys) => self.choice(name, keys, cx),
            Item::Keys(keys) => {
                let refusal = self.refusal(keys.iter().map(|key| &key.act));
                let keys = self.keys(keys, cx);
                div().flex().flex_col().gap(size.s8).child(div().flex().flex_wrap().items_center().gap(size.s8).children(keys)).children(refusal).into_any_element()
            }
            Item::Meter(meter) => self.meter(meter).into_any_element(),
            Item::Chart(chart) => self.chart(chart).into_any_element(),
        }
    }

    /// `file` as it was read when it was first shown here.
    fn file(&mut self, file: &File, window: &mut Window, cx: &mut Context<Self>) -> AnyElement {
        if let Some((_, reader, seen)) = self.readers.iter_mut().find(|(held, ..)| held == file) {
            *seen = self.draws;
            return reader.clone().into_any_element();
        }
        let Some(reads) = self.ground.reads.clone() else { return Empty.into_any_element() };
        let with = With { here: self.ground.here, theme: self.ground.theme.clone(), language: self.ground.language, reads };
        let scroll = self.scrolls.entry(self.address.clone()).or_default().clone();
        let reader = cx.new(|cx| Reader::new(file.clone(), with, scroll, Rc::default(), window, cx));
        self.readers.push((file.clone(), reader.clone(), self.draws));
        reader.into_any_element()
    }

    fn part(&mut self, part: &Part<P::Data>, window: &mut Window, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour, language) = (self.ground.theme.size, self.ground.theme.colour, self.ground.language);
        let fold = format!("{}|{}", self.address, part.title);
        let shown = if part.first == 0 || self.whole.contains(&fold) { part.items.len() } else { part.first.min(part.items.len()) };
        let hidden = part.items.len() - shown;
        let cards = match part.shape {
            Shape::Cards(least) => Some(least),
            Shape::Tiles => Some(TILE),
            _ => None,
        };
        let panel = part.shape == Shape::Panel;
        let mut items = Vec::new();
        // Nothing said takes no room.
        for item in part.items[..shown].iter().filter(|item| !matches!(item, Item::Words(word) if word.words.is_empty())) {
            let boxed = !matches!(item, Item::Line(_));
            let drawn = match (cards, item) {
                (Some(_), Item::Line(line)) if part.shape == Shape::Tiles => self.face_card(line, cx),
                (Some(least), Item::Line(line)) => div().flex_1().flex_basis(px(least)).min_w_0().rounded(size.radius_control).bg(colour.panel).border_1().border_color(if line.lit { colour.primary_border } else { colour.border }).child(self.line(line, true, window, cx)).into_any_element(),
                _ => self.item(item, window, cx),
            };
            let parted = panel && !items.is_empty() && matches!(item, Item::Line(_));
            items.push(div().when(cards.is_none(), |row| row.w_full()).when_some(cards.filter(|_| !boxed), |row, least| row.flex_1().flex_basis(px(least)).min_w_0()).when(cards.is_some() && boxed, |row| row.w_full()).when(boxed && panel, |row| row.px(size.s12).py(size.s4)).when(parted, |row| row.border_t_1().border_color(colour.border_weak)).child(drawn).into_any_element());
        }
        let more = (hidden > 0).then(|| {
            let id = self.id("more");
            div().px(size.s12).py(size.s8).flex().child(self.link(id, fill(language.more(), hidden)).on_press(cx.listener(move |sheet, _: &ClickEvent, _, cx| {
                sheet.whole.insert(fold.clone());
                cx.notify();
            })))
        });
        let refusal = self.refusal(part.keys.iter().map(|key| &key.act));
        let keys = self.keys(&part.keys, cx);
        let headed = !part.title.is_empty() || !keys.is_empty();
        div()
            .w_full()
            .flex()
            .flex_col()
            .when(!panel, |part| part.gap(size.s12))
            .when(panel, |part| part.rounded(size.radius_container).bg(colour.panel).border_1().border_color(colour.border).p(size.s8))
            .when(headed, |drawn| {
                drawn.child(
                    div()
                        .min_h(px(36.0))
                        .when(panel, |head| head.px(size.s8).pb(size.s4))
                        .flex()
                        .when(self.narrow, |head| head.flex_wrap())
                        .items_center()
                        .gap(size.s8)
                        .children(part.icon.map(|icon| self.icon(icon, 18.0, colour.text)))
                        .child(div().min_w_0().when(!self.narrow, |name| name.truncate()).text_size(size.body).line_height(size.body_line).font_weight(FontWeight::MEDIUM).text_color(colour.text_strong).child(part.title.clone()))
                        .children((!part.about.is_empty()).then(|| self.about(&part.about)))
                        .children(part.count.map(|count| div().text_color(colour.text_weak).child(count.to_string())))
                        .child(div().flex_1())
                        .children(keys),
                )
            })
            .children(refusal.map(|why| why.when(panel, |why| why.px(size.s12).pb(size.s8))))
            .when(!part.hint.is_empty(), |drawn| drawn.child(div().when(panel, |hint| hint.px(size.s12).pb(size.s8)).text_color(colour.text_weak).child(part.hint.clone())))
            .when(part.waits && self.comes(), |drawn| drawn.child(div().w_full().h(px(152.0)).overflow_hidden().child(self.places(52.0))))
            .child(if cards.is_some() {
                // The last ones alone in their line keep a card's width.
                let least = cards.unwrap_or_default();
                div().w_full().flex().flex_wrap().gap(size.s8).children(items).children((0..if part.shape == Shape::Tiles { 9 } else { 3 }).map(|_| div().flex_1().flex_basis(px(least)).min_w_0()))
            } else {
                div().w_full().flex().flex_col().when(!panel, |list| list.gap(size.s12)).children(items)
            })
            .children(more)
            .into_any_element()
    }

    /// What `words` say, once he points at it.
    fn about(&mut self, words: &str) -> AnyElement {
        let (colour, words) = (self.ground.theme.colour, SharedString::from(words.to_owned()));
        let id = self.id("about");
        div().id(id).flex_none().child(self.icon(IconName::CircleQuestionMark, 16.0, colour.text_weak)).tooltip(move |_, cx| cx.new(|_| Said(words.to_string(), px(0.0))).into()).into_any_element()
    }

    /// The one he chose in the list, named over its parts.
    fn chosen(&mut self, line: &Line<P::Data>, narrow: bool, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour) = (self.ground.theme.size, self.ground.theme.colour);
        let face = self.face_of(&line.face, 32.0, cx);
        let keys = self.keys(&line.keys, cx);
        let refusal = self.refusal(line.keys.iter().map(|key| &key.act));
        let name = div().when(!narrow, |name| name.truncate()).font_family(self.ground.theme.heading_font.clone()).text_size(size.heading).line_height(size.heading_line).text_color(colour.text_strong).child(line.title.clone());
        let row = div()
            .w_full()
            .flex()
            .when(narrow, |row| row.flex_wrap())
            .items_center()
            .gap(size.s12)
            .children(face)
            .child(div().flex_1().min_w(px(if narrow { 200.0 } else { 0.0 })).child(name).child(div().flex().flex_wrap().gap_x(size.s8).children(self.words(&line.words))))
            .children(self.words(&line.aside))
            .children(keys);
        div().w_full().flex().flex_col().gap(size.s8).child(row).children(refusal).into_any_element()
    }

    /// Its way back, its name, its keys and its tabs.
    fn head(&mut self, page: &Page<P::Data>, narrow: bool, cx: &mut Context<Self>) -> Div {
        let (size, colour) = (self.ground.theme.size, self.ground.theme.colour);
        let above: Vec<_> = page.above.iter().flat_map(|step| {
            let link = self.id("above");
            let link = self.link(link, step.words.clone());
            [self.pressed(link, &step.act, cx).into_any_element(), self.icon(IconName::ChevronRight, 12.0, colour.text_weak).into_any_element()]
        }).collect();
        let trailed = !above.is_empty();
        let refusal = self.refusal(page.keys.iter().map(|key| &key.act));
        let keys = self.keys(&page.keys, cx);
        let face = match &page.face {
            Face::Own(id, _) if self.ground.portraits.contains_key(id) => self.face_of(&page.face, f32::from(size.tile), cx),
            Face::Icon(icon) | Face::Own(_, icon) if !trailed => Some(div().flex_none().size(size.tile).rounded_full().flex().items_center().justify_center().bg(colour.primary_ground).border_1().border_color(colour.border).child(self.icon(*icon, 20.0, colour.primary_text)).into_any_element()),
            face => self.face_of(face, 32.0, cx),
        };
        let tabs: Vec<_> = page
            .tabs
            .iter()
            .map(|tab| {
                let key = div()
                    .id(self.id("tab"))
                    .h(px(40.0))
                    .px(size.s12)
                    .flex()
                    .items_center()
                    .gap(size.s8)
                    .text_size(size.body)
                    .border_b_2()
                    .border_color(if tab.lit { colour.primary } else { gpui_kit::transparent_black().into() })
                    .text_color(if tab.lit { colour.primary_text } else { colour.text })
                    .hover(move |style| style.text_color(colour.text_strong))
                    .children(tab.icon.map(|icon| self.icon(icon, 16.0, if tab.lit { colour.primary_text } else { colour.text })))
                    .child(tab.words.clone());
                self.pressed(key, &tab.act, cx)
            })
            .collect();
        let name = div().min_w_0().when(!narrow, |name| name.truncate()).text_color(colour.text_strong);
        // It takes no room of its own: what is under the title does not move when it goes.
        let mut updating = self.updates().then(|| self.updating("sheet-updating", self.ground.language));
        div()
            .w_full()
            .flex()
            .flex_col()
            .gap(size.s12)
            .when(trailed, |head| head.child(div().flex().items_center().gap(size.s8).children(above).child(div().min_w_0().truncate().font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(page.title.clone()))))
            .when(!trailed || !matches!(page.face, Face::None) || !keys.is_empty() || !page.note.is_empty() || !page.tabs.is_empty(), |head| {
                head.child(
                    div()
                        .flex()
                        .when(narrow, |row| row.flex_wrap())
                        .items_center()
                        .gap(if trailed || narrow { size.s12 } else { size.s24 })
                        .children(face)
                        .child(
                            div()
                                .flex_1()
                                .min_w(px(if narrow { 160.0 } else { 0.0 }))
                                .child(name.font_family(self.ground.theme.heading_font.clone()).map(|name| if trailed { name.text_size(size.heading).line_height(size.heading_line) } else { name.text_size(size.title).line_height(size.title_line) }).child(page.title.clone()))
                                .when(!page.note.is_empty(), |words| words.child(div().flex().flex_wrap().items_center().gap_x(size.s8).children(self.words(&page.note)))),
                        )
                        .children(updating.take())
                        .children(keys),
                )
            })
            .children(updating)
            .children(refusal)
            .when(!tabs.is_empty(), |head| head.child(div().w_full().flex().flex_wrap().border_b_1().border_color(colour.border).children(tabs)))
    }

    /// The question over the page, until he answers it.
    fn asked(&mut self, cx: &mut Context<Self>) -> Option<AnyElement> {
        let deed = self.question.clone()?;
        let question = deed.question.clone()?;
        let (size, colour) = (self.ground.theme.size, self.ground.theme.colour);
        let no = cx.listener(|sheet: &mut Self, _: &ClickEvent, _, cx| {
            sheet.question = None;
            cx.notify();
        });
        let yes = self
            .button("yes", question.yes, true)
            .when(question.danger, |key| key.bg(colour.danger).text_color(colour.page).shadow_none())
            .on_press(cx.listener(move |sheet, _: &ClickEvent, window, cx| {
                sheet.question = None;
                sheet.send(deed.clone(), window, cx);
                cx.notify();
            }));
        let card = div()
            .id("question")
            .occlude()
            .w_full()
            .max_w(px(QUESTION))
            .p(size.s24)
            .flex()
            .flex_col()
            .gap(size.s12)
            .rounded(size.radius_shell)
            .bg(colour.panel)
            .border_1()
            .border_color(colour.border)
            .shadow_lg()
            .child(div().font_family(self.ground.theme.heading_font.clone()).text_size(size.heading).line_height(size.heading_line).text_color(colour.text_strong).child(question.title))
            .children(question.words.into_iter().map(|words| div().text_color(colour.text).child(words)))
            .child(div().pt(size.s8).flex().justify_end().gap(size.s8).child(self.button("no", question.no, false).on_press(no)).child(yes));
        Some(self.layer("asked", Act::Rest, card, cx))
    }

    /// `card` over the page; pressed beside it, `close`.
    fn layer(&self, id: &'static str, close: Act<P::Data>, card: impl IntoElement, cx: &mut Context<Self>) -> AnyElement {
        let ground = div().id(id).occlude().absolute().top_0().left_0().size_full().p(self.ground.theme.size.s16).flex().items_center().justify_center().bg(black().opacity(0.45)).child(card);
        if matches!(close, Act::Rest) { ground.into_any_element() } else { ground.on_press_beside(Self::does(&close, cx)).into_any_element() }
    }

    fn over(&mut self, over: &Over<P::Data>, window: &mut Window, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour) = (self.ground.theme.size, self.ground.theme.colour);
        let close = Key::new(self.ground.language.close(), over.close.clone()).icon(IconName::X).small();
        let close = self.key(&close, cx);
        let items: Vec<_> = self.items(&over.items, window, cx);
        let refusal = self.refusal(over.keys.iter().map(|key| &key.act));
        let keys = self.keys(&over.keys, cx);
        let card = div()
            .id("over")
            .occlude()
            // A press on it stays on it.
            .keeps_presses()
            .w_full()
            .max_w(px(OVER))
            .max_h(window.viewport_size().height - size.s16 * 2.0)
            .p(size.s16)
            .flex()
            .flex_col()
            .gap(size.s12)
            .rounded(size.radius_shell)
            .bg(colour.panel)
            .border_1()
            .border_color(colour.border)
            .shadow_lg()
            .child(div().flex().items_center().gap(size.s12).child(div().flex_1().min_w_0().truncate().font_family(self.ground.theme.heading_font.clone()).text_size(size.heading).line_height(size.heading_line).text_color(colour.text_strong).child(over.title.clone())).child(close))
            .child(div().id("over-items").min_h_0().overflow_y_scroll().flex().flex_col().gap(size.s12).when(over.waits && self.comes(), |list| list.child(div().w_full().h(px(152.0)).overflow_hidden().child(self.places(52.0)))).children(items))
            .children(self.failed("over-unread", cx))
            .children(refusal)
            .when(!keys.is_empty(), |card| card.child(div().flex().flex_wrap().justify_end().gap(size.s8).children(keys)));
        self.layer("over-page", over.close.clone(), card, cx)
    }
}

impl<P: Place> Render for Sheet<P> {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let size = self.ground.theme.size;
        let narrow = window.viewport_size().width <= size.phone;
        if self.narrow != narrow {
            self.narrow = narrow;
            self.settle(cx);
        }
        self.drawn = 0;
        // A file no longer shown is let go.
        self.readers.retain(|(.., seen)| *seen == self.draws);
        self.draws += 1;
        self.enters.clear();
        let page = self.on(narrow, cx, P::page);
        let edge = if narrow { size.s16 } else { size.s24 * 2.0 };
        let failed = self.failed("unread", cx);
        let head = self.head(&page, narrow, cx);
        // On a phone the list, or the one he chose in it.
        let alone = page.chosen.is_none() && page.parts.is_empty();
        let aside = page.aside.as_ref().filter(|_| !narrow || alone).map(|aside| self.part(aside, window, cx));
        let parts: Vec<_> = page.parts.iter().map(|part| self.part(part, window, cx)).collect();
        let chosen = page.chosen.as_ref().map(|line| self.chosen(line, narrow, cx));
        let side: Vec<_> = page.side.iter().map(|part| self.part(part, window, cx)).collect();
        let side = (!side.is_empty()).then(|| div().flex_none().w(if narrow { relative(1.0).into() } else { DefiniteLength::from(px(ASIDE)) }).flex().flex_col().gap(size.s16).children(side));
        let parts = div().flex_1().min_w_0().flex().flex_col().gap(size.s16).children(chosen).children(parts);
        let parts = if narrow { parts.children(side) } else { div().flex_1().min_w_0().flex().items_start().gap(size.s16).child(parts).children(side) };
        self.close = page.over.as_ref().map_or(Act::Rest, |over| over.close.clone());
        let over = page.over.as_ref().map(|over| self.over(over, window, cx));
        let scroll = self.scrolls.entry(self.address.clone()).or_default().clone();
        let question = self.asked(cx);
        div()
            .relative()
            .size_full()
            .child(
                div().id("sheet").size_full().overflow_y_scroll().track_scroll(&scroll).child(
                    div()
                        .w_full()
                        .max_w(size.page + edge * 2.0)
                        .px(edge)
                        .pt(if narrow { size.s16 } else { size.s32 })
                        .pb(size.s32)
                        .flex()
                        .flex_col()
                        .gap(size.s24)
                        .child(head)
                        .children(failed)
                        .child(div().w_full().flex().gap(size.s16).children(aside.map(|aside| div().flex_none().w(if narrow { relative(1.0).into() } else { DefiniteLength::from(px(ASIDE)) }).child(aside))).when(!narrow || !alone, |row| row.child(parts))),
                ),
            )
            .children(over)
            .children(question)
    }
}

/// A place as the window holds it, whatever it is.
pub trait Room {
    fn view(&self) -> AnyView;
    /// Where he is on it.
    fn address(&self, cx: &App) -> String;
    /// He is on it, at `address` (None: where he left it).
    fn come(&self, address: Option<String>, cx: &mut App);
    /// He is elsewhere: it reads nothing.
    fn leave(&self, cx: &mut App);
    /// `shown`: he is on it.
    fn dress(&self, ground: Ground, shown: bool, cx: &mut App);
    /// What stands over it goes: whether something did.
    fn close(&self, window: &mut Window, cx: &mut App) -> bool;
}

impl<P: Place> Room for Entity<Sheet<P>> {
    fn view(&self) -> AnyView {
        self.clone().into()
    }

    fn address(&self, cx: &App) -> String {
        self.read(cx).address.clone()
    }

    fn come(&self, address: Option<String>, cx: &mut App) {
        self.update(cx, |sheet, cx| {
            let address = address.unwrap_or_else(|| sheet.address.clone());
            sheet.reading.clear();
            sheet.late = false;
            sheet.waking = cx.spawn(async move |sheet, cx| {
                cx.background_executor().timer(LATE).await;
                let _ = sheet.update(cx, |sheet, cx| {
                    sheet.late = true;
                    cx.notify();
                });
            });
            sheet.go(address, cx);
        });
    }

    fn leave(&self, cx: &mut App) {
        self.update(cx, |sheet, _| {
            sheet.reading.clear();
            sheet.readers.clear();
            sheet.question = None;
            // What stood over the page does not wait for his return.
            match std::mem::replace(&mut sheet.close, Act::Rest) {
                Act::Set(set) => set(&mut sheet.data),
                Act::Go(address) if P::draws(&address) => sheet.address = address,
                _ => {}
            }
            P::left(&mut sheet.data);
        });
    }

    fn dress(&self, ground: Ground, shown: bool, cx: &mut App) {
        self.update(cx, |sheet, cx| {
            // Another person holds nothing of the one before.
            if sheet.ground.reads.as_ref().zip(ground.reads.as_ref()).is_some_and(|(held, now)| !held.is_as(now)) {
                (sheet.data, sheet.errors, sheet.answered) = (P::Data::default(), HashMap::new(), HashMap::new());
                sheet.readers.clear();
            }
            if sheet.ground.language != ground.language {
                sheet.written.clear();
            }
            for (_, reader, _) in &sheet.readers {
                reader.update(cx, |reader, cx| reader.dress(ground.theme.clone(), ground.language, cx));
            }
            sheet.ground = ground;
            // Read with the session of now.
            if shown {
                sheet.again(cx);
            }
            cx.notify();
        });
    }

    fn close(&self, window: &mut Window, cx: &mut App) -> bool {
        self.update(cx, |sheet, cx| {
            cx.notify();
            if sheet.question.take().is_some() {
                return true;
            }
            let close = std::mem::replace(&mut sheet.close, Act::Rest);
            sheet.press(&close, window, cx);
            !matches!(close, Act::Rest)
        })
    }
}
