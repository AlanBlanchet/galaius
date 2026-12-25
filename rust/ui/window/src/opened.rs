//! What waits on him, open in the conversation's place: what it is, its agent's whole message, why, what it comes with, and
//! his answer. An answer pressed is taken, « Send my answer » alone sends it; his own words answer too.

mod signing;

use std::cell::Cell;
use std::rc::Rc;

use chrono::Utc;
use galaius_ui_core::api::Bytes;
use galaius_ui_core::client::Error;
use galaius_ui_core::lists::{Answered, Joined, Listed as _, Waiting};
use galaius_ui_core::platform::{Here, Platform};
use gpui_kit::assets::IconName;
use gpui_kit::component::input::{Textarea, TextareaState};
use gpui_kit::component::text::TextView;
use gpui_kit::component::Sizable as _;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::board::{Leads, Press};
use crate::kit::{Drawn, Pressed as _};
use crate::reader::{icon, pinned, File, Reader, With};
use crate::theme::Theme;
use crate::view::{ago, error_words, faithful, HisReads};
use crate::waits::sign;
use crate::words::{fill, Language, Words as _};

/// The key that deletes an item, on every device of his.
pub(crate) const DELETE: &str = "delete";
/// The key that says he has read a news.
const SEEN: &str = "seen";

/// How wide it is at most, and an answer.
const WIDE: f32 = 960.0;
const ANSWER: f32 = 416.0;

/// What came of it.
pub enum Did {
    /// He goes back to the list.
    Back,
    /// It was answered: it waits no more.
    Settled(String),
    /// He throws it away.
    Thrown(String),
}

/// An item's kind, as his app names it.
pub fn kind(item: &Waiting, language: Language) -> &'static str {
    match item.what.as_str() {
        "mail" | "send" => language.mail_to_send(),
        "signature" => language.to_sign(),
        "failure" | "pc" | "money" => language.problem(),
        "news" => language.news(),
        "access" => language.access(),
        _ if item.asks() => language.question(),
        _ => language.to_do(),
    }
}

/// Where its key leads, and its words; None: it is answered here alone. `read`: the page it links to is a file, read here.
fn place(item: &Waiting, read: bool, language: Language) -> Option<(String, Press)> {
    if let Some(page) = item.opens.as_ref().filter(|_| !read) {
        // A page of Galaius, else another site by its name.
        let site = page.split("://").nth(1).and_then(|rest| rest.split('/').next()).map(|host| host.trim_start_matches("www."));
        return Some((site.map_or_else(|| language.open_the_page().to_owned(), |site| fill(language.open_site(), site)), Press::Page(page.clone())));
    }
    let conversation = item.anchor.as_ref().map(|anchor| Press::Conversation(anchor.run.clone()));
    let press = match item.press.as_str() {
        "page" => item.link.clone().map(Press::Page).or(conversation),
        "conversation" | "card" => conversation,
        _ => None,
    };
    let words = match item.what.as_str() {
        "mail" => language.open_the_mail().to_owned(),
        // Signed here (`signing`): its agent's conversation is only where it came from.
        "signature" => language.open_talk().to_owned(),
        _ => item.link_label.clone().unwrap_or_else(|| language.open().to_owned()),
    };
    press.map(|press| (words, press))
}

pub struct Opened {
    here: Here,
    pub(crate) theme: Theme,
    pub(crate) language: Language,
    reads: HisReads,
    item: Waiting,
    /// It stands over a conversation, which its « Back » shows again.
    pub(crate) within: bool,
    /// The answer he took.
    taken: Option<usize>,
    words: Entity<TextareaState>,
    /// The box for his own words is there: at once where no answer is offered, else at his press.
    writing: bool,
    sending: bool,
    failed: Option<String>,
    /// What it comes with, read under its words: the one he chose, else the first.
    files: Vec<Joined>,
    chosen: usize,
    reader: Option<Entity<Reader>>,
    /// The document it asks him to sign.
    signing: Option<signing::Signing>,
    scroll: ScrollHandle,
    /// Where the file begins in what is in sight, and how tall the keys are that stay over it.
    begins: Rc<Cell<f32>>,
    over: Rc<Cell<f32>>,
}

impl EventEmitter<Did> for Opened {}
impl EventEmitter<Leads> for Opened {}

impl Drawn for Opened {
    fn theme(&self) -> &Theme {
        &self.theme
    }
}

impl Opened {
    pub fn new(item: Waiting, here: Here, theme: Theme, language: Language, reads: HisReads, window: &mut Window, cx: &mut Context<Self>) -> Self {
        let write = if item.answers.is_empty() { language.your_answer() } else { language.other_answer() };
        let words = cx.new(|cx| TextareaState::new(window, cx).auto_grow(1, 8).placeholder(write));
        // Opened: read, on every device of his.
        if !item.waits() && !item.read {
            let read = reads.ask(Answered { id: item.id.clone(), key: Some(SEEN.into()), text: None, workspace: reads.workspace().to_owned() });
            cx.spawn(async move |_, _| drop(read.await)).detach();
        }
        let writing = item.own_words && !item.choices();
        let files = item.joined(&here.server());
        let mut opened = Self {
            here,
            theme,
            language,
            reads,
            item,
            within: false,
            taken: None,
            words,
            writing,
            sending: false,
            failed: None,
            files,
            chosen: 0,
            reader: None,
            signing: None,
            scroll: ScrollHandle::new(),
            begins: Rc::default(),
            over: Rc::default(),
        };
        if opened.item.what == "signature" {
            opened.signing = Some(signing::Signing::default());
            opened.follow_signing(window, cx);
        } else {
            opened.read(window, cx);
        }
        opened
    }

    /// Whether it is item `id`.
    pub(crate) fn holds(&self, id: &str) -> bool {
        self.item.id == id
    }

    /// Whether he began an answer that is not sent.
    pub(crate) fn begun(&self, cx: &App) -> bool {
        self.taken.is_some() || self.written(cx).is_some()
    }

    pub fn dress(&mut self, theme: Theme, language: Language, cx: &mut Context<Self>) {
        (self.theme, self.language) = (theme.clone(), language);
        if let Some(reader) = &self.reader {
            reader.update(cx, |reader, cx| reader.dress(theme, language, cx));
        }
        self.dress_joining(cx);
        cx.notify();
    }

    /// The file he chose, read where the server keeps it; None: another site does.
    fn read(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let file = self.files.get(self.chosen).and_then(|file| Some(File { name: file.name.clone(), bytes: Bytes::of(&file.url, &self.here.server())?, size: file.size, at: None, drawn: None }));
        self.reader = file.map(|file| {
            let with = With { here: self.here, theme: self.theme.clone(), language: self.language, reads: self.reads.clone() };
            let (scroll, over) = (self.scroll.clone(), self.over.clone());
            cx.new(|cx| Reader::new(file, with, scroll, over, window, cx))
        });
        if let Some(reader) = &self.reader {
            cx.observe(reader, |_, _, cx| cx.notify()).detach();
        }
    }

    /// File `at` right under the keys that name them.
    fn choose(&mut self, at: usize, window: &mut Window, cx: &mut Context<Self>) {
        if self.chosen != at || self.reader.is_none() {
            self.chosen = at;
            self.read(window, cx);
        }
        if self.reader.is_none() {
            return self.go(Press::Page(self.files[at].url.clone()), cx);
        }
        let offset = self.scroll.offset();
        self.scroll.set_offset(point(offset.x, offset.y - px(self.begins.get() - self.over.get())));
        cx.notify();
    }

    /// The keys of its files, the one he reads lit.
    fn keys(&self, cx: &mut Context<Self>) -> Div {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let keys = self.files.iter().enumerate().map(|(at, file)| {
            let lit = at == self.chosen && self.reader.is_some();
            self.button(("file", at), "", false)
                .h(px(36.0))
                .px(size.s12)
                .max_w_full()
                .font_weight(FontWeight::SEMIBOLD)
                .when(lit, |key| key.bg(colour.primary_ground).border_color(colour.primary_border))
                .child(self.icon(icon(&file.name), 16.0, if lit { colour.primary_text } else { colour.text }).mr(size.s8))
                .child(div().min_w_0().truncate().child(file.name.clone()))
                .on_press(cx.listener(move |view, _: &ClickEvent, window, cx| view.choose(at, window, cx)))
        });
        div().w_full().py(size.s8).flex().flex_wrap().gap(size.s8).bg(colour.page).children(keys)
    }

    /// The keys over what he reads: the ones that sign it, else its files' when they are `keyed`.
    fn bar(&self, keyed: bool, cx: &mut Context<Self>) -> Option<Div> {
        self.signing_bar(cx).or_else(|| keyed.then(|| self.keys(cx)))
    }

    fn written(&self, cx: &App) -> Option<String> {
        Some(self.words.read(cx).value().trim().to_owned()).filter(|words| !words.is_empty())
    }

    /// His answer on its way: the one he took (`key`), his own words, or both.
    fn answer(&mut self, key: Option<String>, text: Option<String>, cx: &mut Context<Self>) {
        if self.sending || (key.is_none() && text.is_none()) {
            return;
        }
        (self.sending, self.failed) = (true, None);
        let sent = self.reads.ask(Answered { id: self.item.id.clone(), key, text, workspace: self.reads.workspace().to_owned() });
        cx.spawn(async move |view, cx| {
            let sent = sent.await;
            let _ = view.update(cx, |view, cx| {
                view.sending = false;
                match sent {
                    // Gone meanwhile (answered elsewhere): it waits no more either.
                    Ok(()) => cx.emit(Did::Settled(view.item.id.clone())),
                    Err(error) if error.status() == Some(404) => cx.emit(Did::Settled(view.item.id.clone())),
                    Err(Error::SignedOut) => cx.emit(Leads::SignedOut),
                    Err(error) => view.failed = Some(fill(view.language.not_answered(), error_words(&error, false, view.language))),
                }
                cx.notify();
            });
        })
        .detach();
        cx.notify();
    }

    fn go(&mut self, press: Press, cx: &mut Context<Self>) {
        match press {
            Press::Page(page) => cx.emit(Leads::Go(page)),
            other => cx.emit(Leads::To(other, self.item.name().to_owned())),
        }
    }

    /// Words of an agent, whole, as it wrote them.
    fn prose(&self, part: &'static str, words: &str) -> impl IntoElement {
        TextView::markdown(SharedString::from(format!("{part}-{}", self.item.id)), faithful(words)).selectable(true)
    }

    /// One answer: its words, what taking it does, and that its agent would take it; pressed, it is the one taken.
    fn choice(&self, at: usize, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let (choice, taken) = (&self.item.answers[at], self.taken == Some(at));
        let advised = self.item.advised == Some(at) && self.item.answers.len() > 1;
        div()
            .id(("choice", at))
            .w_full()
            .max_w(px(ANSWER))
            .min_h(size.s32)
            .px(size.s8)
            .py(size.s4)
            .flex()
            .items_center()
            .gap(size.s8)
            .rounded(size.radius_control)
            .border_1()
            .border_color(if taken { colour.primary } else { colour.border_strong })
            .when(taken, |row| row.bg(colour.primary_ground))
            .when(!taken, |row| row.hover(move |style| style.bg(colour.hover)))
            .when(self.sending, |row| row.opacity(0.5))
            .on_press(cx.listener(move |view, _: &ClickEvent, _, cx| {
                view.taken = if view.taken == Some(at) { None } else { Some(at) };
                cx.notify();
            }))
            .child(
                div().flex_1().min_w_0().flex().flex_col().gap(size.s4)
                    .child(div().font_weight(FontWeight::BOLD).text_color(if taken { colour.primary_text } else { colour.text }).child(choice.label.clone()))
                    .when(!choice.detail.is_empty(), |words| words.child(div().text_color(colour.text).child(choice.detail.clone()))),
            )
            .when(advised, |row| row.child(div().flex_none().text_size(size.caption).text_color(colour.primary_text).child(self.language.suggested())))
    }

    /// A part of the page with its name over it.
    fn part(&self, name: &'static str, words: &str) -> impl IntoElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        div().flex().flex_col().gap(size.s4)
            .child(div().text_size(size.caption).font_weight(FontWeight::BOLD).text_color(colour.text_weak).child(name))
            .child(div().p(size.s12).rounded(size.radius_container).bg(colour.panel).border_1().border_color(colour.border_weak).child(self.prose(name, words)))
    }
}

impl Render for Opened {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let edge = if window.viewport_size().width <= self.theme.size.phone { self.theme.size.s24 } else { self.theme.size.s24 + self.theme.size.s32 };
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let item = &self.item;
        let (news, choices) = (!item.waits(), item.choices());
        let head = div()
            .flex()
            .items_center()
            .gap(size.s4)
            .text_size(size.caption)
            .child(self.icon(sign(item), 16.0, colour.primary_text))
            .child(div().flex_1().font_weight(FontWeight::SEMIBOLD).text_color(colour.primary_text).child(kind(item, language)))
            .child(div().text_color(colour.text_weak).child(ago(item.created_at, Utc::now(), language)));
        let key = |id: &'static str, icon: IconName, words: &'static str| div().id(id).h(size.s32).px(size.s8).flex().items_center().gap(size.s8).rounded(size.radius_control).hover(move |style| style.bg(colour.strong)).font_weight(FontWeight::BOLD).text_color(colour.text_strong).child(self.icon(icon, 20.0, colour.text_strong)).child(words);
        let written = self.written(cx);
        // One key sends: the answer he took, his words with it, or his words alone.
        let ready = self.taken.is_some() || written.is_some();
        let writes = item.own_words;
        let linked = item.opens.as_ref().is_some_and(|link| self.files.len() > item.files.len() || self.files.iter().any(|file| file.url == *link));
        let place = place(item, linked, language).map(|(words, press)| {
            let strong = !choices && !writes;
            self.button("place", words, (strong || item.press != "here") && self.signing.is_none()).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| view.go(press.clone(), cx)))
        });
        // One file alone stands under a short message by itself.
        let keyed = !self.files.is_empty() && (self.reader.is_none() || self.files.len() > usize::from(item.explanation.is_none()));
        let reader = self.reader.clone().map(|reader| {
            let (name, save, begins, scroll) = (reader.read(cx).file().name.clone(), reader.update(cx, |reader, cx| reader.save_key(cx)), self.begins.clone(), self.scroll.clone());
            div()
                .w_full()
                .min_h(window.viewport_size().height)
                .flex()
                .flex_col()
                .gap(size.s8)
                .child(canvas(move |at, _, _| begins.set((at.top() - scroll.bounds().top()).into()), |_, (), _, _| {}).w_full().h(px(0.0)))
                .child(div().flex().items_center().gap(size.s12).child(div().flex_1().min_w_0().truncate().font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(name)).child(save))
                .child(reader)
        });
        // Its keys keep their place here; the ones he sees stay on top while he reads.
        let kept = self.bar(keyed, cx);
        let over = kept.is_some().then(|| {
            let (keys, over) = (cx.entity(), self.over.clone());
            let bar = move |_: &mut Window, cx: &mut App| keys.update(cx, |view, cx| view.bar(keyed, cx)).unwrap_or_else(div).block_mouse_except_scroll().into_any_element();
            pinned(0.0, bar, move |tall| over.set(tall))
        });
        div()
            .size_full()
            .flex()
            .flex_col()
            .child(
                div()
                    .flex_none()
                    .w_full()
                    .max_w(px(WIDE) + edge * 2.0)
                    .px(edge - size.s8)
                    .pt(size.s8)
                    .flex()
                    .items_center()
                    .child(key("back", IconName::ArrowLeft, if self.within { language.back_to_it() } else { language.back_to_for_you() }).on_press(cx.listener(|_, _: &ClickEvent, _, cx| cx.emit(Did::Back))))
                    .child(div().flex_1())
                    .child(key("delete", IconName::Trash, language.delete()).on_press(cx.listener(|view, _: &ClickEvent, _, cx| cx.emit(Did::Thrown(view.item.id.clone()))))),
            )
            .child(
                div().id("opened").flex_1().min_h_0().overflow_y_scroll().track_scroll(&self.scroll).px(edge).pt(size.s4).pb(size.s24).child(
                    div()
                        .w_full()
                        .max_w(px(WIDE))
                        .flex()
                        .flex_col()
                        .gap(size.s16)
                        .child(head)
                        .children(item.about().map(|about| div().font_family(self.theme.heading_font.clone()).text_size(size.heading).line_height(size.heading_line).font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(about.to_owned())))
                        .child(div().text_size(size.body).line_height(size.body_line).text_color(colour.text_strong).child(self.prose("said", &item.text)))
                        .children(item.asked.as_ref().map(|asked| self.part(language.agents_message(), asked)))
                        .child(
                            div()
                                .relative()
                                .w_full()
                                .flex()
                                .flex_col()
                                .gap(size.s16)
                                .children(kept.map(Styled::invisible))
                                .children([&item.why, &item.reach, &item.cause].into_iter().flatten().map(|words| div().text_color(colour.text).child(words.clone())))
                                .children(item.explanation.as_ref().map(|told| div().text_color(colour.text).child(self.prose("told", told))))
                                .children(place.map(|key| div().flex().child(key)))
                                .when(choices && !item.direct(), |page| page.child(div().flex().flex_col().gap(size.s8).children((0..item.answers.len()).map(|at| self.choice(at, cx)))))
                                // One thing to do is a key, not a choice to take first.
                                .children(item.answers.first().filter(|_| item.direct()).map(|done| {
                                    let key = done.key.clone();
                                    div().flex().child(self.button("done", done.label.clone(), true).when(self.sending, |key| key.opacity(0.4)).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| view.answer(Some(key.clone()), None, cx))))
                                }))
                                .when(self.writing, |page| page.child(div().max_w(px(ANSWER)).rounded(size.radius_control).bg(colour.panel).child(Textarea::new(&self.words).large().min_h(px(44.0)))))
                                .when(writes || (choices && !item.direct()), |page| {
                                    let words = if self.sending { language.sending() } else if news { language.reply() } else { language.send_my_answer() };
                                    let other = (writes && !self.writing).then(|| {
                                        self.button("other-answer", language.other_answer().trim_end_matches('…'), false).h(size.s32).px(size.s8).border_0().bg(gpui_kit::transparent_black()).text_color(colour.text_strong).on_press(cx.listener(|view, _: &ClickEvent, window, cx| {
                                            view.writing = true;
                                            view.words.update(cx, |words, cx| words.focus(window, cx));
                                            cx.notify();
                                        }))
                                    });
                                    page.child(div().w_full().max_w(px(ANSWER)).flex().justify_between().child(self.button("answer", words, ready).when(!ready || self.sending, |key| key.h(size.s32).px(size.s8).bg(gpui_kit::transparent_black()).border_dashed().text_color(colour.text_weak)).on_press(cx.listener(|view, _: &ClickEvent, _, cx| {
                                        let key = view.taken.map(|at| view.item.answers[at].key.clone());
                                        let text = view.written(cx);
                                        view.answer(key, text, cx);
                                    }))).children(other))
                                })
                                .children(self.failed.clone().map(|why| div().text_color(colour.danger).child(why)))
                                .children(reader)
                                .children(over),
                        ),
                ),
            )
    }
}
