//! A screen that is one list of cards: « For you », his projects, his connectors. The list is read, kept fresh, drawn and
//! answered here, once; a screen is an `impl Card` that says its words and what each row shows.

use std::collections::HashSet;
use std::time::Duration;

use chrono::{DateTime, Utc};
use galaius_ui_core::client::Error;
use galaius_ui_core::lists::{All, Answered, Connector, Listed, Project, Waiting};
use galaius_ui_core::platform::{Here, Platform};
use gpui_kit::component::scroll::Scrollbar;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::kit::Drawn;
use crate::theme::{Colours, Theme};
use crate::view::{ago, error_words, HisReads};
use crate::words::{fill, Language, Words as _};

/// How often a list is read again.
const EVERY: Duration = Duration::from_secs(20);
/// The widest a card is.
const WIDTH: f32 = 860.0;

/// What a press on a card or one of its keys does.
#[derive(Debug, Clone, PartialEq)]
pub enum Press {
    Answer(Answered),
    Conversation(String),
    Project { id: String, name: String },
    /// A page of the platform, in his browser.
    Page(String),
}

/// How a card's mark is lit.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Tone {
    Quiet,
    Good,
    Asks,
    Bad,
}

impl Tone {
    pub fn tint(self, colour: &Colours) -> Rgba {
        match self {
            Self::Quiet => colour.text_weak,
            Self::Good => colour.success,
            Self::Asks => colour.primary,
            Self::Bad => colour.danger,
        }
    }
}

/// One row as it is drawn.
#[derive(Debug, Clone, PartialEq)]
pub struct Line {
    pub tone: Tone,
    pub title: String,
    pub words: Vec<String>,
    /// Beside the title: when, where.
    pub note: String,
    /// Its keys, the advised one marked.
    pub keys: Vec<(String, Press, bool)>,
    /// What a press on the card itself does.
    pub press: Option<Press>,
}

/// A list the window shows as a screen.
pub trait Card: Listed {
    fn title(language: Language) -> &'static str;
    fn empty(language: Language) -> &'static str;
    fn line(&self, workspace: &str, now: DateTime<Utc>, language: Language) -> Line;
}

impl Card for Waiting {
    fn title(language: Language) -> &'static str {
        language.for_you()
    }

    fn empty(language: Language) -> &'static str {
        language.nothing_waits()
    }

    fn line(&self, workspace: &str, now: DateTime<Utc>, language: Language) -> Line {
        let conversation = self.anchor.as_ref().map(|anchor| Press::Conversation(anchor.run.clone()));
        let place = || self.link.clone().map(Press::Page).or_else(|| conversation.clone());
        let mut keys: Vec<(String, Press, bool)> = Vec::new();
        if self.press == "here" {
            let answer = |choice: &galaius_ui_core::lists::Choice| Press::Answer(Answered { id: self.id.clone(), key: choice.key.clone(), workspace: workspace.to_owned() });
            keys.extend(self.answers.iter().enumerate().map(|(at, choice)| (choice.label.clone(), answer(choice), self.advised == Some(at))));
        } else {
            // Answered on its own card: the key goes there.
            let press = if self.press == "page" { place() } else { conversation.clone() };
            keys.extend(press.map(|press| (self.link_label.clone().unwrap_or_else(|| language.open().into()), press, true)));
        }
        let title = self.title.clone().or_else(|| self.act.clone());
        let words = title.iter().map(|_| self.text.clone()).chain(self.cause.clone()).chain(self.why.clone()).filter(|words| title.as_ref() != Some(words)).collect();
        Line {
            tone: match self.what.as_str() {
                "news" => Tone::Quiet,
                "failure" | "money" => Tone::Bad,
                _ => Tone::Asks,
            },
            title: title.unwrap_or_else(|| self.text.clone()),
            words,
            note: self.project.iter().map(|project| project.name.clone()).chain([ago(self.created_at, now, language)]).collect::<Vec<_>>().join(" · "),
            keys,
            press: conversation,
        }
    }
}

impl Card for Project {
    fn title(language: Language) -> &'static str {
        language.projects()
    }

    fn empty(language: Language) -> &'static str {
        language.no_project()
    }

    fn line(&self, _: &str, now: DateTime<Utc>, language: Language) -> Line {
        Line {
            tone: if self.last_activity_at.is_some_and(|at| now - at < chrono::Duration::hours(1)) { Tone::Good } else { Tone::Quiet },
            title: self.name.clone(),
            words: self.rules.iter().filter_map(|rule| rule.path.clone()).take(1).collect(),
            note: self.last_activity_at.map(|at| ago(at, now, language)).unwrap_or_default(),
            keys: Vec::new(),
            press: Some(Press::Project { id: self.id.clone(), name: self.name.clone() }),
        }
    }
}

impl Card for Connector {
    fn title(language: Language) -> &'static str {
        language.connectors()
    }

    fn empty(language: Language) -> &'static str {
        language.no_connector()
    }

    fn line(&self, _: &str, _: DateTime<Utc>, language: Language) -> Line {
        let level = |level: &str| match level {
            "allowed" => language.allowed(),
            "tap" => language.asks_first(),
            _ => language.off(),
        };
        let reach = self.kinds.iter().map(|kind| {
            let label = kind.label_fr.as_ref().filter(|_| language == Language::French).unwrap_or(&kind.label);
            format!("{label} : {}", level(&kind.level)).replace(" :", if language == Language::French { " :" } else { ":" })
        });
        let projects = self.used_in.iter().map(|project| project.name.clone()).collect::<Vec<_>>().join(", ");
        Line {
            tone: if self.connected { Tone::Good } else { Tone::Quiet },
            title: self.name.clone(),
            words: [self.account.clone().unwrap_or_default(), reach.collect::<Vec<_>>().join(" · "), if projects.is_empty() { projects } else { fill(language.used_in(), projects) }].into_iter().filter(|words| !words.is_empty()).collect(),
            note: if self.connected { language.connected() } else { language.not_connected() }.into(),
            keys: Vec::new(),
            press: None,
        }
    }
}

/// Where a press leads outside its screen.
pub enum Leads {
    /// A conversation or a project, and the name the card gives it.
    To(Press, String),
    SignedOut,
}

/// The screen of every `T`.
pub struct Board<T> {
    here: Here,
    theme: Theme,
    pub language: Language,
    reads: Option<HisReads>,
    /// None: not read yet.
    rows: Option<Vec<T>>,
    error: Option<Error>,
    /// The rows whose answer is on its way.
    answering: HashSet<String>,
    list: ListState,
    reading: Task<()>,
}

impl<T: Card> EventEmitter<Leads> for Board<T> {}

impl<T> Drawn for Board<T> {
    fn theme(&self) -> &Theme {
        &self.theme
    }
}

impl<T: Card> Board<T> {
    pub fn new(here: Here, theme: Theme, language: Language) -> Self {
        Self { here, theme, language, reads: None, rows: None, error: None, answering: HashSet::new(), list: ListState::new(0, ListAlignment::Top, px(400.0)), reading: Task::ready(()) }
    }

    /// How many of its rows wait on him.
    pub fn waiting(&self) -> usize {
        self.rows.iter().flatten().filter(|row| row.waits()).count()
    }

    /// Read now and again from `reads` (None: it rests as it is). Another person's rows are gone at once.
    pub fn follow(&mut self, reads: Option<HisReads>, cx: &mut Context<Self>) {
        let Some(reads) = reads else {
            self.reading = Task::ready(());
            return;
        };
        if self.reads.as_ref().is_some_and(|held| held.workspace() != reads.workspace()) {
            self.show(None);
        }
        self.reads = Some(reads.clone());
        self.reading = cx.spawn(async move |view, cx| loop {
            let read = reads.ask(All::<T>::of(reads.workspace())).await;
            let over = matches!(read, Err(Error::SignedOut));
            if view.update(cx, |view, cx| view.read(read.map(Into::into), cx)).is_err() || over {
                return;
            }
            cx.background_executor().timer(EVERY).await;
        });
    }

    fn read(&mut self, read: Result<Vec<T>, Error>, cx: &mut Context<Self>) {
        match read {
            Ok(rows) => {
                self.error = None;
                if self.rows.as_ref() != Some(&rows) {
                    self.show(Some(rows));
                }
            }
            Err(Error::SignedOut) => cx.emit(Leads::SignedOut),
            // The rows it had stay.
            Err(error) => self.error = Some(error),
        }
        cx.notify();
    }

    fn show(&mut self, rows: Option<Vec<T>>) {
        let (was, now) = (self.list.item_count(), rows.as_ref().map_or(0, Vec::len));
        self.list.splice(0..was, now);
        self.rows = rows;
    }

    fn press(&mut self, press: Press, title: &str, cx: &mut Context<Self>) {
        match press {
            Press::Answer(answer) => {
                let Some(reads) = self.reads.clone() else { return };
                // One press, one answer: its keys are out until the server has it.
                if !self.answering.insert(answer.id.clone()) {
                    return;
                }
                let id = answer.id.clone();
                let sent = reads.ask(answer);
                cx.spawn(async move |view, cx| {
                    let sent = sent.await;
                    let _ = view.update(cx, |view, cx| {
                        view.answering.remove(&id);
                        match sent {
                            Ok(()) => {
                                let left = view.rows.iter().flatten().filter(|row| row.id() != id).cloned().collect();
                                view.show(Some(left));
                                view.follow(Some(reads), cx);
                            }
                            Err(error) => view.error = Some(error),
                        }
                        cx.notify();
                    });
                })
                .detach();
            }
            Press::Page(place) => {
                let page = if place.starts_with('/') { format!("{}{place}", self.here.server().origin()) } else { place };
                self.here.open(&page);
            }
            other => cx.emit(Leads::To(other, title.to_owned())),
        }
        cx.notify();
    }

    fn card(&self, at: usize, cx: &mut Context<Self>) -> AnyElement {
        let (Some(row), Some(reads)) = (self.rows.as_ref().and_then(|rows| rows.get(at)), self.reads.as_ref()) else { return Empty.into_any_element() };
        let (size, colour) = (self.theme.size, self.theme.colour);
        let line = row.line(reads.workspace(), Utc::now(), self.language);
        let answering = self.answering.contains(row.id());
        let mark = line.tone.tint(&colour);
        let keys = line.keys.into_iter().enumerate().map(|(key, (words, press, advised))| {
            let title = line.title.clone();
            self.button(("key", at * 16 + key), words, advised).when(answering, |button| button.opacity(0.4)).on_click(cx.listener(move |view, _: &ClickEvent, _, cx| {
                // Its key alone: the card under it is not pressed too.
                cx.stop_propagation();
                view.press(press.clone(), &title, cx);
            }))
        });
        let keys: Vec<_> = keys.collect();
        let card = div()
            .id(("card", at))
            .w_full()
            .max_w(px(WIDTH))
            .p(size.s16)
            .flex()
            .gap(size.s12)
            .rounded(size.radius_container)
            .bg(colour.panel)
            .border_1()
            .border_color(colour.border_weak)
            .child(div().flex_none().mt(px(7.0)).size(px(8.0)).rounded_full().bg(mark))
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .flex()
                    .flex_col()
                    .gap(size.s4)
                    .child(
                        div()
                            .flex()
                            .items_baseline()
                            .gap(size.s12)
                            .child(div().flex_1().min_w_0().font_family(self.theme.heading_font.clone()).font_weight(FontWeight::BOLD).text_size(size.body).line_height(size.body_line).text_color(colour.text_strong).child(line.title.clone()))
                            .child(div().flex_none().text_size(size.caption).text_color(colour.text_weak).child(line.note)),
                    )
                    .children(line.words.into_iter().map(|words| div().text_color(colour.text).child(words)))
                    .when(!keys.is_empty(), |card| card.child(div().pt(size.s8).flex().flex_wrap().gap(size.s8).children(keys))),
            )
            .when_some(line.press, |card, press| {
                card.cursor_pointer().hover(move |style| style.bg(colour.hover)).on_click(cx.listener(move |view, _: &ClickEvent, _, cx| view.press(press.clone(), &line.title, cx)))
            });
        div().w_full().px(size.s24).pb(size.s8).flex().flex_col().items_center().child(card).into_any_element()
    }
}

impl<T: Card> Render for Board<T> {
    fn render(&mut self, _: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let count = self.rows.as_ref().map(Vec::len);
        div()
            .flex_1()
            .min_w_0()
            .h_full()
            .flex()
            .flex_col()
            .child(
                div().w_full().px(size.s24).pt(size.s24).pb(size.s16).flex().flex_col().items_center().child(
                    div()
                        .w_full()
                        .max_w(px(WIDTH))
                        .flex()
                        .items_center()
                        .gap(size.s12)
                        .child(div().font_family(self.theme.heading_font.clone()).text_size(size.heading).line_height(size.heading_line).font_weight(FontWeight::BOLD).text_color(colour.text_strong).child(T::title(self.language)))
                        .children(count.filter(|count| *count > 0).map(|count| div().text_color(colour.text_weak).child(count.to_string())))
                        // A failed read is said here; the rows it had stay.
                        .children(self.error.as_ref().map(|error| div().flex_1().min_w_0().truncate().text_color(colour.warning).child(fill(self.language.not_updated(), error_words(error, false, self.language))))),
                ),
            )
            .child(
                div()
                    .relative()
                    .flex_1()
                    .min_h_0()
                    .map(|pane| match count {
                        None => pane.child(self.places(88.0)),
                        Some(0) => pane.child(div().w_full().pt(size.s32).flex().justify_center().text_color(colour.text_weak).child(T::empty(self.language))),
                        Some(_) => pane.child(list(self.list.clone(), cx.processor(|view, at: usize, _, cx| view.card(at, cx))).size_full()).child(Scrollbar::vertical(&self.list)),
                    }),
            )
    }
}

#[cfg(test)]
mod tests {
    // Named one by one: GPUI's own `test` would take the place of Rust's.
    use super::{Answered, Card, Connector, Listed, Press, Tone, Utc, Waiting};
    use crate::words::Language::{English, French};

    fn rows<T: Listed>(answer: serde_json::Value) -> Vec<T> {
        serde_json::from_value::<T::Page>(answer).unwrap().into()
    }

    #[test]
    fn a_question_is_answered_in_the_list_and_a_mail_on_its_card() {
        let items: Vec<Waiting> = rows(serde_json::json!({"items": [
            {"id": "a", "text": "Which folder?", "answers": [{"key": "0", "label": "This one"}, {"key": "1", "label": "The other"}], "advised": 1, "created_at": "2026-12-24T10:00:00Z", "anchor": {"run": "r1"}, "what": "question", "press": "here", "project": {"id": "p", "name": "Site"}},
            {"id": "b", "text": "A mail is ready", "title": "Mail", "created_at": "2026-12-24T10:00:00Z", "anchor": {"run": "r2"}, "what": "mail", "press": "conversation", "link": "/x", "link_label": "Read it"}]}));
        let now = "2026-12-24T12:00:00Z".parse().unwrap();
        let asked = items[0].line("w", now, English);
        assert_eq!((asked.title.as_str(), asked.words.len(), asked.note.as_str(), asked.tone), ("Which folder?", 0, "Site · 2 h", Tone::Asks));
        assert_eq!(asked.keys.iter().map(|(words, _, advised)| (words.as_str(), *advised)).collect::<Vec<_>>(), [("This one", false), ("The other", true)]);
        assert_eq!(asked.keys[0].1, Press::Answer(Answered { id: "a".into(), key: "0".into(), workspace: "w".into() }));
        let mail = items[1].line("w", now, English);
        assert_eq!((mail.title.as_str(), mail.words, mail.keys), ("Mail", vec!["A mail is ready".to_owned()], vec![("Read it".to_owned(), Press::Conversation("r2".into()), true)]));
    }

    #[test]
    fn a_connector_says_what_agents_may_do_in_his_language() {
        let found: Vec<Connector> = rows(serde_json::json!({"connectors": [{"id": "x", "name": "Mail", "account": "a@example.com", "connected": true, "kinds": [{"label": "Read", "label_fr": "Lire", "level": "allowed"}, {"label": "Send", "label_fr": "Envoyer", "level": "tap"}], "used_in": [{"id": "p", "name": "Site"}]}]}));
        let said = |language| found[0].line("w", Utc::now(), language).words;
        assert_eq!(said(English), ["a@example.com", "Read: allowed · Send: asks you first", "Used in Site"]);
        assert_eq!(said(French)[1], "Lire : autorisé · Envoyer : vous demande d’abord");
    }
}
