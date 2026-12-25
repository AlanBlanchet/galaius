//! A screen that is one list of cards: his connectors. The list is searched, drawn and answered here, once; a screen is an
//! `impl Card` that says its words and what each card shows.

use std::collections::HashSet;

use galaius_ui_core::client::Error;
use galaius_ui_core::lists::{All, Allow, Connector, Listed, Named, Service, Waiting};
use galaius_ui_core::platform::{Here, Platform};
use gpui_kit::assets::IconName;
use gpui_kit::component::input::{Input, InputEvent, InputState};
use gpui_kit::component::Sizable as _;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::brand::{Logos, Worn};
use crate::feed::{Feed, Over};
use crate::kit::Drawn;
use crate::theme::{Colours, Theme};
use crate::view::error_words;
use crate::words::{fill, Language, Words as _};

/// The least a card is wide, and one that is offered: as many stand side by side as have it.
const LEAST: f32 = 420.0;
const OFFERED: f32 = 320.0;
/// The empty places after the last offer, so it keeps a card's width.
const FILL: usize = 3;
/// The search field at most.
const FIELD: f32 = 512.0;

/// What a press on a card or one of its keys does.
#[derive(Debug, Clone, PartialEq)]
pub enum Press {
    /// The item whole, in the conversation's place.
    Read(Box<Waiting>),
    /// How far agents may go with a connector.
    Allow(Allow),
    Conversation(String),
    Project(Named),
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
            Self::Asks => colour.warning,
            Self::Bad => colour.danger,
        }
    }
}

/// One card as it is drawn.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Line {
    pub tone: Tone,
    pub title: String,
    pub words: Vec<String>,
    /// How it stands.
    pub note: String,
    /// Its settings, shown once it is pressed: each a name and its choices, the one in force marked.
    pub dials: Vec<(String, Vec<(String, Press, bool)>)>,
    /// Its keys, the advised one marked.
    pub keys: Vec<(String, Press, bool)>,
}

/// A list the window shows as a screen.
pub trait Card: Listed {
    fn title(language: Language) -> &'static str;
    fn icon() -> IconName;
    fn about(language: Language) -> &'static str;
    fn find(language: Language) -> &'static str;
    fn empty(language: Language) -> &'static str;
    /// What it is made from, for the ones that are not his yet.
    type Offer: Listed;
    /// The name of those, and the page that has every one.
    fn others(language: Language) -> (&'static str, &'static str);
    /// It is his: shown first, with its settings.
    fn his(&self) -> bool;
    /// It, not his yet.
    fn offered(&self) -> Offered;
    /// Whether `offer` can be made his now, and what it is.
    fn offer(offer: &Self::Offer) -> (bool, Offered);
    /// The key of the one that makes `offer` his.
    fn take(language: Language) -> &'static str;
    /// The key of its own mark.
    fn mark(&self) -> &str;
    fn line(&self, workspace: &str, language: Language) -> Line;
}

/// One that is not his yet: its name, the key of its mark, the words it is found by and the page that makes it his.
#[derive(Debug, Clone, PartialEq)]
pub struct Offered {
    pub name: String,
    pub mark: String,
    pub finds: Vec<String>,
    pub page: String,
}

/// A connector's own page.
fn connector_page(id: &str) -> String {
    format!("#connectors/{}", id.replace(':', "%3A"))
}

impl Card for Connector {
    type Offer = Service;

    fn his(&self) -> bool {
        self.connected || self.account.is_some()
    }

    fn mark(&self) -> &str {
        self.id.rsplit(':').next().unwrap_or(&self.id)
    }

    fn offered(&self) -> Offered {
        Offered { name: self.name.clone(), mark: self.mark().to_owned(), finds: Vec::new(), page: connector_page(&self.id) }
    }

    fn offer(offer: &Service) -> (bool, Offered) {
        (!offer.closed(), Offered { name: offer.name.clone(), mark: offer.key.clone(), finds: offer.finds.clone(), page: connector_page(&format!("service:{}", offer.key)) })
    }

    fn take(language: Language) -> &'static str {
        language.connect()
    }

    fn title(language: Language) -> &'static str {
        language.connectors()
    }

    fn icon() -> IconName {
        IconName::Link
    }

    fn about(language: Language) -> &'static str {
        language.your_agents_may()
    }

    fn find(language: Language) -> &'static str {
        language.find_connector()
    }

    fn empty(language: Language) -> &'static str {
        language.no_connector()
    }

    fn others(language: Language) -> (&'static str, &'static str) {
        (language.every_other(), "#connectors")
    }

    fn line(&self, workspace: &str, language: Language) -> Line {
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
        let page = Press::Page(connector_page(&self.id));
        Line {
            tone: if self.connected { Tone::Good } else if self.waits() { Tone::Asks } else { Tone::Quiet },
            title: self.name.clone(),
            words: [self.account.clone().unwrap_or_default(), if projects.is_empty() { projects } else { fill(language.used_in(), projects) }].into_iter().filter(|words| !words.is_empty()).collect(),
            note: if self.connected { language.connected() } else { language.not_connected() }.into(),
            dials: dials.collect(),
            keys: vec![if self.connected { (language.settings().to_owned(), page, false) } else { (language.connect().to_owned(), page, true) }],
        }
    }
}

/// Where a press leads outside its screen.
pub enum Leads {
    /// A conversation, or an item, and its name.
    To(Press, String),
    /// The page at an address, wherever it is drawn.
    Go(String),
    /// Something was made, changed or taken away: the window's own lists are read again.
    Changed,
    SignedOut,
}

/// The screen of every `T`.
pub struct Board<T: Card> {
    here: Here,
    pub theme: Theme,
    language: Language,
    feed: Entity<Feed<T>>,
    offers: Entity<Feed<T::Offer>>,
    logos: Entity<Logos>,
    pub worn: Worn,
    /// The rows whose answer is on its way.
    answering: HashSet<String>,
    /// The row whose last change the server refused, and why: said on it until the next one.
    refused: Option<(String, Error)>,
    /// The card whose settings are shown.
    open: Option<String>,
    search: Entity<InputState>,
}

impl<T: Card> EventEmitter<Leads> for Board<T> {}

impl<T: Card> Drawn for Board<T> {
    fn theme(&self) -> &Theme {
        &self.theme
    }
}

impl<T: Card> Board<T> {
    pub fn new(here: Here, worn: Worn, theme: Theme, language: Language, window: &mut Window, cx: &mut Context<Self>) -> Self {
        let feed = cx.new(|_| Feed::new());
        cx.observe(&feed, |_, _, cx| cx.notify()).detach();
        cx.subscribe(&feed, |_, _, _: &Over, cx| cx.emit(Leads::SignedOut)).detach();
        let (offers, logos) = (cx.new(|_| Feed::new()), cx.new(|_| Logos::default()));
        cx.observe(&offers, |_, _, cx| cx.notify()).detach();
        cx.observe(&logos, |_, _, cx| cx.notify()).detach();
        let search = cx.new(|cx| InputState::new(window, cx).placeholder(T::find(language)));
        cx.subscribe(&search, |_, _, event: &InputEvent, cx| {
            if matches!(event, InputEvent::Change) {
                cx.notify();
            }
        })
        .detach();
        Self { here, worn, theme, language, feed, offers, logos, answering: HashSet::new(), open: None, search, refused: None }
    }

    /// Its list, which the window follows.
    pub fn feed(&self) -> &Entity<Feed<T>> {
        &self.feed
    }

    /// What he could add, read once.
    pub fn offers(&self) -> &Entity<Feed<T::Offer>> {
        &self.offers
    }

    /// The round mark of a service: its own, else its letters.
    fn mark_of(&self, key: &str, name: &str, cx: &mut Context<Self>) -> Div {
        let reads = self.feed.read(cx).reads().cloned();
        let logo = self.logos.update(cx, |logos, cx| logos.of(key, &self.worn, reads.as_ref(), cx));
        match logo {
            Some(logo) => self.disc(rgb(0xffffff).into(), 24.0).border_1().border_color(self.theme.colour.border_weak).child(img(logo).flex_none().size(px(16.0)).object_fit(ObjectFit::Contain)),
            None => self.tile(galaius_ui_core::roster::letters([(key, name)]).into_values().next().unwrap_or_default(), None, 24.0),
        }
    }

    /// One he could add: its mark, its name and the key that adds it.
    fn offered(&self, at: usize, offered: &Offered, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let page = offered.page.clone();
        div()
            .flex_1()
            .flex_basis(px(OFFERED))
            .min_w_0()
            .h(px(60.0))
            .px(size.s12)
            .flex()
            .items_center()
            .gap(size.s8)
            .rounded(size.radius_control)
            .bg(colour.panel)
            .border_1()
            .border_color(colour.border)
            .child(self.mark_of(&offered.mark, &offered.name, cx))
            .child(div().flex_1().min_w_0().truncate().font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(offered.name.clone()))
            .child(self.button(("offer", at), T::take(self.language), false).flex_none().h(size.s32).px(size.s8).text_color(colour.text).on_click(cx.listener(move |view, _: &ClickEvent, _, cx| view.press(Press::Page(page.clone()), "", cx))))
    }

    pub fn speak(&mut self, language: Language, window: &mut Window, cx: &mut Context<Self>) {
        self.language = language;
        self.search.update(cx, |search, cx| search.set_placeholder(T::find(language), window, cx));
        cx.notify();
    }

    fn press(&mut self, press: Press, title: &str, cx: &mut Context<Self>) {
        match press {
            Press::Allow(allow) => {
                let Some(reads) = self.feed.read(cx).reads().cloned() else { return };
                // One press at a time: its row's keys are out until the server has it.
                if !self.answering.insert(allow.connector.clone()) {
                    return;
                }
                self.refused = None;
                let (id, sent) = (allow.connector.clone(), reads.ask(allow));
                cx.spawn(async move |view, cx| {
                    let sent: Result<(), Error> = sent.await;
                    // Read again either way: the list shows what is in force.
                    let rows = reads.ask(All::<T>::of(reads.workspace())).await;
                    let _ = view.update(cx, |view, cx| {
                        view.answering.remove(&id);
                        view.feed.update(cx, |feed, cx| feed.read(rows.map(Into::into), cx));
                        view.refused = sent.err().map(|error| (id, error));
                        cx.notify();
                    });
                })
                .detach();
            }
            Press::Page(place) => self.here.open(&self.here.server().page(&place)),
            other => cx.emit(Leads::To(other, title.to_owned())),
        }
        cx.notify();
    }

    fn card(&self, at: usize, row: &T, workspace: &str, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let line = row.line(workspace, self.language);
        let answering = self.answering.contains(row.id());
        let open = self.open.as_deref() == Some(row.id()) && !line.dials.is_empty();
        let mut dialled = 0;
        let dials = line.dials.iter().filter(|_| open).map(|(name, choices)| {
            let choices = choices.iter().map(|(words, press, chosen)| {
                dialled += 1;
                let press = press.clone();
                div()
                    .id(("dial", at * 256 + dialled))
                    .px(size.s12)
                    .py(size.s4)
                    .rounded(size.radius_control)
                    .text_size(size.caption)
                    .line_height(size.caption_line)
                    .when(*chosen, |key| key.bg(colour.primary_ground).text_color(colour.text_strong).font_weight(FontWeight::BOLD))
                    .when(!chosen, |key| {
                        key.text_color(colour.text_weak).cursor_pointer().hover(move |style| style.bg(colour.hover)).on_click(cx.listener(move |view, _: &ClickEvent, _, cx| {
                            cx.stop_propagation();
                            view.press(press.clone(), "", cx);
                        }))
                    })
                    .child(words.clone())
            });
            div().flex().flex_wrap().items_center().gap(size.s8).child(div().flex_1().min_w(px(160.0)).text_color(colour.text).child(name.clone())).child(div().flex().rounded(size.radius_control).border_1().border_color(colour.border).children(choices))
        });
        let dials: Vec<_> = dials.collect();
        let refused = self.refused.as_ref().filter(|(id, _)| id == row.id()).map(|(_, error)| fill(self.language.not_changed(), error_words(error, false, self.language)));
        let title = line.title.clone();
        let keys = line.keys.into_iter().enumerate().map(|(key, (words, press, advised))| {
            let title = title.clone();
            self.button(("key", at * 16 + key), words, advised).h(px(34.0)).px(size.s8).when(answering, |button| button.opacity(0.4)).on_click(cx.listener(move |view, _: &ClickEvent, _, cx| {
                // Its key alone: the card under it is not pressed too.
                cx.stop_propagation();
                view.press(press.clone(), &title, cx);
            }))
        });
        let keys: Vec<_> = keys.collect();
        let tint = line.tone.tint(&colour);
        let ground = match line.tone {
            Tone::Good => colour.success_ground,
            Tone::Asks | Tone::Bad => colour.warning_ground,
            Tone::Quiet => colour.panel,
        };
        let (id, mark) = (row.id().to_owned(), self.mark_of(row.mark(), &line.title, cx));
        div()
            .id(("card", at))
            .flex_1()
            .flex_basis(px(LEAST))
            .min_w_0()
            .px(size.s12)
            .py(size.s12)
            .flex()
            .flex_col()
            .justify_center()
            .gap(size.s12)
            .rounded(size.radius_control)
            .bg(colour.panel)
            .border_1()
            .border_color(colour.border)
            .when(!line.dials.is_empty(), |card| {
                card.cursor_pointer().hover(move |style| style.border_color(colour.border_strong)).on_click(cx.listener(move |view, _: &ClickEvent, _, cx| {
                    view.open = if view.open.as_deref() == Some(id.as_str()) { None } else { Some(id.clone()) };
                    cx.notify();
                }))
            })
            .child(
                div()
                    .min_h(px(50.0))
                    .flex()
                    .items_center()
                    .gap(size.s8)
                    .child(mark)
                    .child(
                        div()
                            .flex_1()
                            .min_w_0()
                            .child(div().truncate().font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(title))
                            .children(line.words.into_iter().map(|words| div().truncate().line_height(px(18.0)).text_color(colour.text).child(words))),
                    )
                    .child(div().flex_none().h(px(24.0)).px(size.s8).flex().items_center().gap(size.s4).rounded(size.radius_control).border_1().border_color(tint).bg(ground).text_size(size.caption).text_color(tint).when(line.tone == Tone::Good, |chip| chip.child(self.icon(IconName::Check, 14.0, tint))).when(line.tone != Tone::Good, |chip| chip.child(line.note)))
                    .children(keys),
            )
            .when(open, |card| card.child(div().flex().flex_col().gap(size.s8).when(answering, |dials| dials.opacity(0.5)).children(dials)))
            .children(refused.map(|why| div().text_color(colour.danger).child(why)))
    }
}

impl<T: Card> Render for Board<T> {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let narrow = window.viewport_size().width <= size.phone;
        let feed = self.feed.read(cx);
        let (known, workspace) = (feed.known(), feed.reads().map(|reads| reads.workspace().to_owned()).unwrap_or_default());
        let error = feed.error().map(|error| fill(language.not_updated(), error_words(error, false, language)));
        let sought = self.search.read(cx).value().trim().to_lowercase();
        let found = |name: &str, finds: &[String]| sought.is_empty() || name.to_lowercase().contains(&sought) || finds.iter().any(|word| word.to_lowercase().contains(&sought));
        let (rows, not_his): (Vec<T>, Vec<T>) = feed.rows().iter().cloned().partition(T::his);
        let has: HashSet<&str> = rows.iter().map(T::mark).collect();
        let (open, closed): (Vec<_>, Vec<_>) = self.offers.read(cx).rows().iter().map(T::offer).partition(|(open, _)| *open);
        let closed: HashSet<&str> = closed.iter().map(|(_, offer)| offer.mark.as_str()).collect();
        let listed = not_his.iter().map(T::offered).filter(|offer| !closed.contains(offer.mark.as_str()));
        let mut offers: Vec<Offered> = open.into_iter().map(|(_, offer)| offer).chain(listed).filter(|offer| !has.contains(offer.mark.as_str()) && found(&offer.name, &offer.finds)).collect();
        offers.sort_by_key(|offer| offer.name.to_lowercase());
        offers.dedup_by(|one, other| one.mark == other.mark);
        let none = rows.is_empty();
        let rows: Vec<T> = rows.into_iter().filter(|row| found(&row.line(&workspace, language).title, &[])).collect();
        let offered: Vec<_> = offers.iter().enumerate().map(|(at, offer)| self.offered(at, offer, cx).into_any_element()).collect();
        let cards: Vec<_> = rows.iter().enumerate().map(|(at, row)| self.card(at, row, &workspace, cx).into_any_element()).collect();
        // The last one alone in its line keeps a card's width.
        let odd = !narrow && cards.len() % 2 == 1;
        let (others, page) = T::others(language);
        let title = |words: &'static str| div().pt(size.s4).text_size(size.body).line_height(size.body_line).font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(words);
        let edge = if narrow { size.s16 } else { size.s24 * 2.0 };
        div().id("board").flex_1().min_w_0().h_full().overflow_y_scroll().child(
            div()
                .w_full()
                .max_w(size.page + edge * 2.0)
                .px(edge)
                .py(if narrow { size.s16 } else { size.s32 })
                .flex()
                .flex_col()
                .gap(size.s12)
                .child(
                    div()
                        .flex()
                        .items_center()
                        .gap(size.s24)
                        .pb(if narrow { size.s8 } else { size.s32 })
                        .child(div().flex_none().size(size.tile).rounded_full().flex().items_center().justify_center().bg(colour.primary_ground).border_1().border_color(colour.border).child(self.icon(T::icon(), 20.0, colour.primary_text)))
                        .child(
                            div()
                                .min_w_0()
                                .child(div().font_family(self.theme.heading_font.clone()).text_size(size.title).line_height(size.title_line).text_color(colour.text_strong).child(T::title(language)))
                                .child(div().text_color(colour.text).child(T::about(language))),
                        ),
                )
                .child(div().w_full().max_w(px(FIELD)).h(px(42.0)).flex().items_center().rounded(size.radius_control).border_1().border_color(colour.border).bg(colour.panel).child(Input::new(&self.search).large().appearance(false).cleanable(true).prefix(div().pl(size.s4).pr(size.s8).child(self.icon(IconName::Search, 16.0, colour.text_weak)))))
                // A failed read is said here; the rows it had stay.
                .children(error.map(|words| div().text_color(colour.warning).child(words)))
                .when(!none || !known, |page| page.child(title(language.yours())))
                .map(|page| match (known, cards.is_empty()) {
                    (false, _) => page.child(self.places(76.0)),
                    (true, true) if none => page,
                    (true, true) => page.child(div().text_color(colour.text_weak).child(T::empty(language))),
                    _ => page.child(div().w_full().flex().flex_wrap().gap(size.s8).children(cards).when(odd, |cards| cards.child(div().flex_1().flex_basis(px(LEAST))))),
                })
                .when(!offered.is_empty(), |list| list.child(title(others)).child(div().w_full().flex().flex_wrap().gap(size.s8).children(offered).children((0..FILL).map(|_| div().flex_1().flex_basis(px(OFFERED))))))
                .child(div().pt(size.s8).flex().child(self.link("others", language.all_connectors()).on_click(cx.listener(move |view, _: &ClickEvent, _, cx| view.press(Press::Page(page.into()), "", cx))))),
        )
    }
}

#[cfg(test)]
mod tests {
    // Named one by one: GPUI's own `test` would take the place of Rust's.
    use super::{Allow, Card, Connector, Listed, Press, Tone};
    use crate::words::Language::{English, French};

    fn rows<T: Listed>(answer: serde_json::Value) -> Vec<T> {
        serde_json::from_value::<T::Page>(answer).unwrap().into()
    }

    #[test]
    fn a_connector_says_and_changes_what_agents_may_do_in_his_language() {
        let found: Vec<Connector> = rows(serde_json::json!({"connectors": [{"id": "service:x", "name": "Mail", "account": "a@example.com", "connected": true, "kinds": [{"kind": "send", "label": "Send", "label_fr": "Envoyer", "level": "tap", "choices": ["tap", "off"]}], "used_in": [{"id": "p", "name": "Site"}]}]}));
        let line = |language| found[0].line("w", language);
        assert_eq!(line(English).tone, Tone::Good);
        assert_eq!(line(English).words, ["a@example.com", "Used in Site"]);
        let (name, choices) = line(French).dials.remove(0);
        assert_eq!((name.as_str(), choices.iter().map(|(words, _, chosen)| (words.as_str(), *chosen)).collect::<Vec<_>>()), ("Envoyer", vec![("Vous demande", true), ("Désactivé", false)]));
        assert_eq!(choices[1].1, Press::Allow(Allow { workspace: "w".into(), connector: "service:x".into(), kind: "send".into(), level: "off".into() }));
        assert_eq!(line(English).keys, [("Settings".to_owned(), Press::Page("#connectors/service%3Ax".into()), false)]);
    }
}
