//! A screen that is one list of cards: « For you », his projects, his connectors. The list is read, kept fresh, drawn and
//! answered here, once; a screen is an `impl Card` that says its words and what each row shows.

use std::collections::HashSet;
use std::time::Duration;

use chrono::{DateTime, Utc};
use galaius_ui_core::client::Error;
use galaius_ui_core::lists::{All, Allow, Connector, Listed, Project, Waiting};
use galaius_ui_core::platform::{Here, Platform};
use gpui_kit::component::scroll::Scrollbar;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::kit::Drawn;
use crate::opened::kind;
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
    /// The item whole, in the conversation's place.
    Read(Box<Waiting>),
    /// How far agents may go with a connector.
    Allow(Allow),
    Conversation(String),
    Project { id: String, name: String },
    /// A page of the platform, in his browser.
    Page(String),
}

/// How a card's mark is lit.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Tone {
    #[default]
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
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Line {
    pub tone: Tone,
    pub title: String,
    pub words: Vec<String>,
    /// Beside the title: when, where.
    pub note: String,
    /// Its settings: each a name and its choices, the one in force marked.
    pub dials: Vec<(String, Vec<(String, Press, bool)>)>,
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

    fn line(&self, _: &str, now: DateTime<Utc>, language: Language) -> Line {
        let place = [Some(kind(self, language).to_owned()), self.project.as_ref().map(|project| project.name.clone()), Some(ago(self.created_at, now, language))];
        Line {
            tone: match self.what.as_str() {
                "news" => Tone::Quiet,
                "failure" | "money" | "pc" => Tone::Bad,
                _ => Tone::Asks,
            },
            title: self.name().to_owned(),
            words: vec![place.into_iter().flatten().collect::<Vec<_>>().join(" · ")],
            press: Some(Press::Read(Box::new(self.clone()))),
            ..Line::default()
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
            press: Some(Press::Project { id: self.id.clone(), name: self.name.clone() }),
            ..Line::default()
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

    fn line(&self, workspace: &str, _: DateTime<Utc>, language: Language) -> Line {
        let words = |level: &str| match level {
            "allowed" => language.allowed(),
            "tap" => language.asks_you(),
            _ => language.off(),
        };
        let dials = self.kinds.iter().map(|kind| {
            let name = kind.label_fr.as_ref().filter(|_| language == Language::French).unwrap_or(&kind.label);
            let choice = |level: &String| (words(level).to_owned(), Press::Allow(Allow { workspace: workspace.to_owned(), connector: self.id.clone(), kind: kind.kind.clone(), level: level.clone() }), *level == kind.level);
            (name.clone(), kind.choices.iter().map(choice).collect())
        });
        let projects = self.used_in.iter().map(|project| project.name.clone()).collect::<Vec<_>>().join(", ");
        // Its own page: where he signs in to it, and gives it to a project or an agent.
        let page = Press::Page(format!("#connectors/{}", self.id.replace(':', "%3A")));
        Line {
            tone: if self.connected { Tone::Good } else { Tone::Quiet },
            title: self.name.clone(),
            words: [self.account.clone().unwrap_or_default(), if projects.is_empty() { projects } else { fill(language.used_in(), projects) }].into_iter().filter(|words| !words.is_empty()).collect(),
            note: if self.connected { language.connected() } else { language.not_connected() }.into(),
            dials: dials.collect(),
            keys: vec![if self.connected { (language.settings().to_owned(), page, false) } else { (language.connect().to_owned(), page, true) }],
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
    /// The row whose last change the server refused, and why: said on it until the next one.
    refused: Option<(String, Error)>,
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
        Self { here, theme, language, reads: None, rows: None, error: None, answering: HashSet::new(), refused: None, list: ListState::new(0, ListAlignment::Top, px(400.0)), reading: Task::ready(()) }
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

    /// Row `id` waits no more: gone at once, the list read again.
    pub fn settled(&mut self, id: &str, cx: &mut Context<Self>) {
        let left = self.rows.iter().flatten().filter(|row| row.id() != id).cloned().collect();
        self.show(Some(left));
        self.follow(self.reads.clone(), cx);
        cx.notify();
    }

    fn press(&mut self, press: Press, title: &str, cx: &mut Context<Self>) {
        match press {
            Press::Allow(allow) => {
                let Some(reads) = self.reads.clone() else { return };
                // One press at a time: its row's keys are out until the server has it.
                if !self.answering.insert(allow.connector.clone()) {
                    return;
                }
                self.refused = None;
                let (id, sent) = (allow.connector.clone(), reads.ask(allow));
                cx.spawn(async move |view, cx| {
                    let sent = sent.await;
                    // Read again either way: the list shows what is in force.
                    let rows = reads.ask(All::<T>::of(reads.workspace())).await;
                    let _ = view.update(cx, |view, cx| {
                        view.answering.remove(&id);
                        view.read(rows.map(Into::into), cx);
                        view.refused = sent.err().map(|error| (id, error));
                        // Its height changed.
                        let rows = view.rows.take();
                        view.show(rows);
                    });
                })
                .detach();
            }
            Press::Page(place) => self.here.open(&self.here.server().page(&place)),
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
        let mut dialled = 0;
        let dials = line.dials.into_iter().map(|(name, choices)| {
            let choices = choices.into_iter().map(|(words, press, chosen)| {
                dialled += 1;
                div()
                    .id(("dial", at * 256 + dialled))
                    .px(size.s12)
                    .py(size.s4)
                    .rounded(size.radius_control)
                    .text_size(size.caption)
                    .line_height(size.caption_line)
                    .when(chosen, |key| key.bg(colour.primary_ground).text_color(colour.text_strong).font_weight(FontWeight::BOLD))
                    .when(!chosen, |key| {
                        key.text_color(colour.text_weak).cursor_pointer().hover(move |style| style.bg(colour.hover)).on_click(cx.listener(move |view, _: &ClickEvent, _, cx| view.press(press.clone(), "", cx)))
                    })
                    .child(words)
            });
            div().flex().flex_wrap().items_center().gap(size.s8).child(div().flex_1().min_w(px(160.0)).text_color(colour.text).child(name)).child(div().flex().rounded(size.radius_control).border_1().border_color(colour.border).children(choices))
        });
        let dials: Vec<_> = dials.collect();
        let refused = self.refused.as_ref().filter(|(id, _)| id == row.id()).map(|(_, error)| fill(self.language.not_changed(), error_words(error, false, self.language)));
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
                    .when(!dials.is_empty(), |card| card.child(div().pt(size.s8).flex().flex_col().gap(size.s8).when(answering, |dials| dials.opacity(0.5)).children(dials)))
                    .children(refused.map(|why| div().text_color(colour.danger).child(why)))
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
    use super::{Allow, Card, Connector, Listed, Press, Tone, Utc, Waiting};
    use crate::words::Language::{English, French};

    fn rows<T: Listed>(answer: serde_json::Value) -> Vec<T> {
        serde_json::from_value::<T::Page>(answer).unwrap().into()
    }

    #[test]
    fn an_item_is_one_line_that_opens_whole() {
        let items: Vec<Waiting> = rows(serde_json::json!({"items": [
            {"id": "a", "text": "Which folder?\nThe first or the other.", "answers": [{"key": "0", "label": "This one"}], "created_at": "2026-12-24T10:00:00Z", "anchor": {"run": "r1"}, "what": "question", "press": "here", "project": {"id": "p", "name": "Site"}},
            {"id": "b", "text": "It is done.", "title": "The page", "created_at": "2026-12-24T10:00:00Z", "what": "news", "press": "here"}]}));
        let now = "2026-12-24T12:00:00Z".parse().unwrap();
        let asked = items[0].line("w", now, English);
        assert_eq!((asked.title.as_str(), asked.words, asked.tone, asked.keys.len()), ("Which folder?", vec!["To do · Site · 2 h".to_owned()], Tone::Asks, 0));
        assert_eq!(asked.press, Some(Press::Read(Box::new(items[0].clone()))));
        let told = items[1].line("w", now, French);
        assert_eq!((told.title.as_str(), told.words[0].as_str(), told.tone), ("The page", "Nouvelle · 2 h", Tone::Quiet));
    }

    #[test]
    fn a_connector_says_and_changes_what_agents_may_do_in_his_language() {
        let found: Vec<Connector> = rows(serde_json::json!({"connectors": [{"id": "service:x", "name": "Mail", "account": "a@example.com", "connected": true, "kinds": [{"kind": "send", "label": "Send", "label_fr": "Envoyer", "level": "tap", "choices": ["tap", "off"]}], "used_in": [{"id": "p", "name": "Site"}]}]}));
        let line = |language| found[0].line("w", Utc::now(), language);
        assert_eq!(line(English).words, ["a@example.com", "Used in Site"]);
        let (name, choices) = line(French).dials.remove(0);
        assert_eq!((name.as_str(), choices.iter().map(|(words, _, chosen)| (words.as_str(), *chosen)).collect::<Vec<_>>()), ("Envoyer", vec![("Vous demande", true), ("Désactivé", false)]));
        assert_eq!(choices[1].1, Press::Allow(Allow { workspace: "w".into(), connector: "service:x".into(), kind: "send".into(), level: "off".into() }));
        assert_eq!(line(English).keys, [("Settings".to_owned(), Press::Page("#connectors/service%3Ax".into()), false)]);
    }
}
