//! A screen that is one list of cards: his connectors. The list is searched, drawn and answered here, once; a screen is an
//! `impl Card` that says its words and what each card shows.

use std::collections::HashSet;
use std::time::Duration;

use chrono::{Local, Utc};
use galaius_ui_core::client::Error;
use galaius_ui_core::api::ChannelsAsked;
use galaius_ui_core::lists::{sort_of, All, Allow, Channel, Connector, Listed, Named, Service, Source, Waiting, SORTS};
use galaius_ui_core::reach::{self, Begun, Consent, Saved, Sources, Standing, Stands, Way};
use gpui_kit::assets::IconName;
use gpui_kit::component::input::{Input, InputEvent, InputState};
use gpui_kit::component::Sizable as _;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::brand::{Logos, Worn};
use crate::feed::{Feed, Over};
use crate::kit::{Drawn, Pressed as _};
use crate::places::OPENED;
use crate::theme::{Colours, Theme};
use crate::view::{day, error_words, HisReads};
use crate::words::{fill, Language, Words as _};

/// The least a card is wide, and one that is offered: as many stand side by side as have it.
const LEAST: f32 = 420.0;
const OFFERED: f32 = 320.0;
/// The empty places after the last offer, so it keeps a card's width.
const FILL: usize = 3;
/// The search field at most.
const FIELD: f32 = 512.0;

/// Between two looks at a sign-in he answers in his browser, and how many looks it is given.
const ANSWERS: Duration = Duration::from_secs(3);
const LOOKS: usize = 300;

/// What a press on a card or one of its keys does.
#[derive(Debug, Clone, PartialEq)]
pub enum Press {
    /// The item whole, in the conversation's place.
    Read(Box<Waiting>),
    /// How far agents may go with a connector.
    Allow(Allow),
    /// The sign-in at its own site, in his browser.
    SignIn(Way),
    Conversation(String),
    Project(Named),
    /// A page of the platform, in his browser.
    Page(String),
    /// A page, wherever it is drawn.
    Go(String),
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
    /// How it stands: its icon and its word.
    pub mark: Option<IconName>,
    pub note: String,
    /// Its settings, shown once it is pressed: each a name and its choices, the one in force marked.
    pub dials: Vec<(String, Vec<(String, Press, bool)>)>,
    /// Its keys, the advised one marked.
    pub keys: Vec<(String, Press, bool)>,
    /// What it says once it is pressed, and its own page.
    pub more: String,
    pub page: String,
}

/// A list the window shows as a screen.
pub trait Card: Listed {
    fn title(language: Language) -> &'static str;
    fn icon() -> IconName;
    fn about(language: Language) -> &'static str;
    fn find(language: Language) -> &'static str;
    fn empty(language: Language) -> &'static str;
    /// What the « ? » beside its title says.
    fn help(language: Language) -> &'static str;
    /// The key at the end of its head: its icon, its words and the page it opens.
    fn record(language: Language) -> (IconName, &'static str, &'static str);
    /// The two lists of what is not his yet.
    type Offer: Listed;
    type Place: Listed;
    /// What he saved of them with its address.
    type Kept: Listed;
    /// His, each with how it stands. `mail`: one waits to be sent.
    fn his(rows: &[Self], places: &[Self::Place], kept: &[Self::Kept], mail: bool, language: Language) -> Vec<Self>;
    /// The name of those, and the page that has every one.
    fn others(language: Language) -> (&'static str, &'static str);
    /// Every one of those two lists, each once.
    fn offered(places: &[Self::Place], offers: &[Self::Offer], channels: &[Channel], language: Language) -> Vec<Offered>;
    /// The sorts they are shown by, each its id and name.
    fn sorts(language: Language) -> Vec<(&'static str, &'static str)>;
    /// The icon of a mark that has no picture.
    fn drawn(mark: &str) -> Option<IconName>;
    /// The key of its own mark.
    fn mark(&self) -> &str;
    fn line(&self, workspace: &str, language: Language) -> Line;
}

/// One that is not his yet.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Offered {
    pub name: String,
    /// The key of its mark.
    pub mark: String,
    /// The words it is found by.
    pub finds: Vec<String>,
    pub sort: &'static str,
    /// The page that makes it his, and the sign-in that does it at once.
    pub page: String,
    pub way: Option<Way>,
    /// What it waits for, where he cannot take it.
    pub note: Option<&'static str>,
    /// Its key's words.
    pub key: Option<&'static str>,
    /// It asks something of him: shown with his.
    pub his: bool,
}

/// A connector's own page.
fn connector_page(id: &str) -> String {
    format!("#connectors/{}", id.replace(':', "%3A"))
}

/// The marks no picture is given of: the generic kinds, and the names whose logo waits for its owner's leave.
const DRAWN: [(&str, IconName); 27] = [
    ("object_storage.azure_blob", IconName::Database),
    ("object_storage.s3_compatible", IconName::Archive),
    ("mail_server", IconName::Inbox),
    ("ssh_server", IconName::SquareTerminal),
    ("workspace_storage", IconName::HardDrive),
    ("onedrive", IconName::Cloud),
    ("sharepoint", IconName::Building),
    ("microsoft", IconName::Building),
    ("gitlab", IconName::GitBranch),
    ("hubspot", IconName::Users),
    ("asana", IconName::ListChecks),
    ("calendly", IconName::CalendarClock),
    ("canva", IconName::Palette),
    ("clickup", IconName::ListChecks),
    ("cloudflare", IconName::ShieldCheck),
    ("docusign", IconName::Signature),
    ("figma", IconName::Shapes),
    ("intercom", IconName::MessageSquare),
    ("make", IconName::Workflow),
    ("monday", IconName::SquareKanban),
    ("paypal", IconName::Wallet),
    ("pennylane", IconName::Receipt),
    ("pipedrive", IconName::Funnel),
    ("qonto", IconName::Landmark),
    ("sentry", IconName::Bug),
    ("stripe", IconName::CreditCard),
    ("vercel", IconName::Globe),
];

/// A place's name; the ones that are no one's product, in his language.
fn place_name(place: &Source, language: Language) -> &str {
    match place.id.as_str() {
        "object_storage.s3_compatible" => language.s3_storage(),
        "object_storage.azure_blob" => language.azure_storage(),
        "ssh_server" => language.ssh_server(),
        "mail_server" => language.mail_server(),
        "workspace_storage" => language.storage_folder(),
        _ => &place.name,
    }
}

impl Card for Connector {
    type Offer = Service;
    type Place = Sources;
    type Kept = Saved;

    fn his(rows: &[Self], places: &[Sources], kept: &[Saved], mail: bool, language: Language) -> Vec<Self> {
        match places.first() {
            Some(places) => reach::his(rows, places, kept, |entry| place_name(entry, language).to_owned(), mail, Utc::now()),
            // Not read, or refused: what its permissions say.
            None => rows.iter().filter(|row| row.connected || row.account.is_some()).cloned().collect(),
        }
    }

    fn mark(&self) -> &str {
        if self.service.is_empty() { self.id.rsplit(':').next().unwrap_or(&self.id) } else { &self.service }
    }

    fn offered(places: &[Sources], services: &[Service], channels: &[Channel], language: Language) -> Vec<Offered> {
        let of = |key: &str| services.iter().find(|service| service.key == key);
        let made = |key: &str, name: &str, category: Option<&str>, lacks: bool, service: Option<&Service>, joins: Option<Way>| {
            let finds = service.map(|service| service.finds.clone()).unwrap_or_default();
            let closed = service.filter(|service| service.closed());
            // Where registering at it stands is told to who may do it.
            let steps = closed.and_then(|service| service.setup.as_deref());
            let channel = channels.iter().find(|channel| channel.kind == key);
            let lacks = lacks || channel.is_some_and(|channel| !channel.available);
            let (note, take) = match steps {
                Some("not_set_up") => (Some(language.not_set_up()), Some(language.set_up())),
                Some("in_progress") => (Some(language.being_set_up()), None),
                Some(_) => (Some(language.setup_refused()), None),
                None if channel.is_some_and(|channel| channel.paired) => (Some(language.connected()), None),
                None if lacks || closed.is_some() => (Some(language.not_available()), None),
                None => (None, Some(language.connect())),
            };
            Offered { name: name.to_owned(), mark: key.to_owned(), sort: sort_of(category, &finds), finds, page: connector_page(key), way: service.filter(|service| service.opens()).map(|service| Way::Service(service.key.clone())).or(joins), note, key: take, his: steps.is_some() }
        };
        // His computers have their own place.
        let places = places.iter().flat_map(|places| places.catalog.iter().map(move |place| (place, places.joins(place)))).filter(|(place, _)| place.kind != "machine");
        let mut all: Vec<Offered> = places.map(|(place, joins)| made(place.key(), place_name(place, language), place.category.as_deref(), place.setup.is_some(), of(place.key()), joins)).collect();
        let held: HashSet<String> = all.iter().map(|offer| offer.mark.clone()).collect();
        all.extend(services.iter().filter(|service| !held.contains(&service.key)).map(|service| made(&service.key, &service.name, None, false, Some(service), None)));
        all.sort_by_cached_key(|offer| (offer.key.is_none(), offer.name.to_lowercase()));
        all
    }

    fn sorts(language: Language) -> Vec<(&'static str, &'static str)> {
        let words = [language.sort_mail(), language.sort_files(), language.sort_signature(), language.sort_messaging(), language.sort_money(), language.sort_sales(), language.sort_code(), language.sort_tasks(), language.sort_notes(), language.sort_design(), language.sort_automation()];
        SORTS.iter().map(|sort| sort.id).zip(words).collect()
    }

    fn drawn(mark: &str) -> Option<IconName> {
        DRAWN.iter().find(|(key, _)| *key == mark).map(|(_, icon)| icon.clone())
    }

    fn help(language: Language) -> &'static str {
        language.about_connectors()
    }

    fn record(language: Language) -> (IconName, &'static str, &'static str) {
        (IconName::ShieldCheck, language.who_opened(), OPENED)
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
        let page = connector_page(&self.id);
        let standing = self.standing.clone().unwrap_or_else(|| Standing { stands: if self.connected { Stands::Connected } else { Stands::Ended }, ..Standing::default() });
        let service = || self.id.strip_prefix("service:").filter(|_| !self.connected).map(|key| Way::Service(key.to_owned()));
        let press = standing.way.clone().or_else(service).map_or_else(|| Press::Page(page.clone()), Press::SignIn);
        let (tone, mark, note, key) = match standing.stands {
            Stands::Connected => (Tone::Good, IconName::CircleCheck, language.connected(), standing.mute.then(|| language.allow_sending())),
            Stands::Untested => (Tone::Quiet, IconName::CircleDashed, language.not_tested(), None),
            Stands::Unallowed => (Tone::Asks, IconName::CirclePause, language.needs_access(), Some(language.allow_it())),
            Stands::Ended => (Tone::Asks, IconName::CirclePause, language.access_ended(), Some(language.reconnect())),
            Stands::Partial => (Tone::Asks, IconName::CirclePause, language.access_partial(), Some(language.reconnect())),
            Stands::Failed => (Tone::Bad, IconName::TriangleAlert, language.has_failed(), None),
            Stands::Offline => (Tone::Quiet, IconName::CircleDashed, language.place_off(), None),
        };
        // The date first: a narrow card cuts what its key says again.
        let ends = standing.ends.map(|ends| fill(language.ends_on(), day(ends.with_timezone(&Local).date_naive(), language)));
        let says: Vec<String> = ends.into_iter().chain(standing.holds.then(|| language.mail_waits().to_owned())).chain(standing.mute.then(|| language.cannot_send().to_owned())).collect();
        Line {
            tone,
            mark: Some(mark),
            title: self.name.clone(),
            words: [self.account.clone().unwrap_or_default(), says.join(" · ")].into_iter().filter(|words| !words.is_empty()).collect(),
            note: note.into(),
            dials: dials.collect(),
            keys: key.map(|words| (words.to_owned(), press.clone(), true)).into_iter().collect(),
            more: if projects.is_empty() { projects } else { fill(language.used_in(), projects) },
            page,
        }
    }
}

/// Where a press leads outside its screen.
pub enum Leads {
    /// A conversation, or an item, and its name.
    To(Press, String),
    /// The page at an address, wherever it is drawn.
    Go(String),
    /// Another site's page, in his browser.
    Out(String),
    /// Something was made, changed or taken away: the window's own lists are read again.
    Changed,
    SignedOut,
}

/// A sign-in he began here: at which row, and how it goes.
struct Away {
    row: String,
    stands: Result<(), String>,
    asking: Task<()>,
}

/// The screen of every `T`.
pub struct Board<T: Card> {
    pub theme: Theme,
    language: Language,
    feed: Entity<Feed<T>>,
    offers: Entity<Feed<T::Offer>>,
    places: Entity<Feed<T::Place>>,
    kept: Entity<Feed<T::Kept>>,
    /// A mail waits to be sent.
    mail: bool,
    /// The sort of the others that is shown (None: every one).
    sort: Option<&'static str>,
    channels: Vec<Channel>,
    /// The « ? » is open.
    helping: bool,
    logos: Entity<Logos>,
    pub worn: Worn,
    /// The rows whose answer is on its way.
    answering: HashSet<String>,
    /// The row whose last change the server refused, and why: said on it until the next one.
    refused: Option<(String, Error)>,
    /// The sign-in he last began.
    away: Option<Away>,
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
    pub fn new(worn: Worn, theme: Theme, language: Language, window: &mut Window, cx: &mut Context<Self>) -> Self {
        let feed = cx.new(|_| Feed::new());
        cx.observe(&feed, |_, _, cx| cx.notify()).detach();
        cx.subscribe(&feed, |_, _, _: &Over, cx| cx.emit(Leads::SignedOut)).detach();
        let (offers, places, kept, logos) = (cx.new(|_| Feed::new()), cx.new(|_| Feed::new()), cx.new(|_| Feed::new()), cx.new(|_| Logos::default()));
        cx.observe(&offers, |_, _, cx| cx.notify()).detach();
        cx.observe(&places, |_, _, cx| cx.notify()).detach();
        cx.observe(&kept, |_, _, cx| cx.notify()).detach();
        cx.observe(&logos, |_, _, cx| cx.notify()).detach();
        let search = cx.new(|cx| InputState::new(window, cx).placeholder(T::find(language)));
        cx.subscribe(&search, |view, _, event: &InputEvent, cx| {
            if matches!(event, InputEvent::Change) {
                view.sort = None;
                cx.notify();
            }
        })
        .detach();
        Self { worn, theme, language, feed, offers, places, kept, mail: false, channels: Vec::new(), sort: None, helping: false, logos, answering: HashSet::new(), open: None, search, refused: None, away: None }
    }

    /// Its lists read from now on: his again and again, what he could add once.
    pub fn follow(&self, reads: &HisReads, cx: &mut Context<Self>) {
        let channels = reads.ask(ChannelsAsked {});
        cx.spawn(async move |board, cx| {
            let Ok(page) = channels.await else { return };
            let _ = board.update(cx, |board, cx| {
                board.channels = page.channels;
                cx.notify();
            });
        })
        .detach();
        self.feed.update(cx, |feed, cx| feed.follow(reads.clone(), true, cx));
        self.offers.update(cx, |feed, cx| feed.follow(reads.clone(), false, cx));
        self.places.update(cx, |feed, cx| feed.follow(reads.clone(), true, cx));
        self.kept.update(cx, |feed, cx| feed.follow(reads.clone(), true, cx));
    }

    /// What was kept of them stands until they are read.
    pub fn stand(&self, reads: &HisReads, cx: &mut Context<Self>) {
        self.feed.update(cx, |feed, cx| feed.stand(reads, cx));
        self.places.update(cx, |feed, cx| feed.stand(reads, cx));
        self.kept.update(cx, |feed, cx| feed.stand(reads, cx));
    }

    /// Whether a mail waits to be sent: a mailbox that may not send is only his to repair then.
    pub fn mail_waits(&mut self, waits: bool, cx: &mut Context<Self>) {
        if self.mail != waits {
            self.mail = waits;
            cx.notify();
        }
    }

    /// His, in the order they are shown; None: not all read yet. One that cannot be read holds the others back no more.
    fn his(&self, cx: &App) -> Option<Vec<T>> {
        let (feed, places, kept) = (self.feed.read(cx), self.places.read(cx), self.kept.read(cx));
        let read = feed.known() && (places.known() || places.error().is_some()) && (kept.known() || kept.error().is_some());
        read.then(|| T::his(feed.rows(), places.rows(), kept.rows(), self.mail, self.language))
    }

    /// How many of them need him.
    pub fn waiting(&self, cx: &App) -> usize {
        self.his(cx).map_or(0, |rows| rows.iter().filter(|row| row.waits()).count())
    }

    /// The round mark of a service: its own, else its letters.
    fn mark_of(&self, key: &str, name: &str, cx: &mut Context<Self>) -> Div {
        let reads = self.feed.read(cx).reads().cloned();
        let logo = self.logos.update(cx, |logos, cx| logos.of(key, &self.worn, reads.as_ref(), cx));
        match logo {
            Some(logo) => self.disc(rgb(0xffffff).into(), 24.0).border_1().border_color(self.theme.colour.border_weak).child(img(logo).flex_none().size(px(16.0)).object_fit(ObjectFit::Contain)),
            None if T::drawn(key).is_some() => self.disc(self.theme.colour.strong.into(), 24.0).children(T::drawn(key).map(|icon| self.icon(icon, 16.0, self.theme.colour.text))),
            None => self.tile(galaius_ui_core::roster::letters([(key, name)]).into_values().next().unwrap_or_default(), None, 24.0),
        }
    }

    fn record_key(&self, icon: IconName, words: &'static str, page: &'static str, cx: &mut Context<Self>) -> Stateful<Div> {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let key = div().id("record").flex_none().h(px(34.0)).px(size.s8).flex().items_center().gap(size.s8).rounded(size.radius_control).hover(move |style| style.bg(colour.hover));
        key.font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(self.icon(icon, 20.0, colour.text_strong)).child(words).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| view.press(Press::Go(page.into()), "", "", cx)))
    }

    /// How one stands, in a word.
    fn chip(&self, words: impl IntoElement, tint: Rgba, ground: Rgba) -> Div {
        let size = self.theme.size;
        div().flex_none().h(px(24.0)).px(size.s8).flex().items_center().gap(size.s4).rounded(size.radius_control).border_1().border_color(tint).bg(ground).text_size(size.caption).text_color(tint).child(words)
    }

    /// The sorts of what he could add, the one shown lit.
    fn sorts(&self, sorts: Vec<(&'static str, &'static str)>, cx: &mut Context<Self>) -> Div {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let every = std::iter::once((None, self.language.every_sort()));
        div().flex().flex_wrap().gap(size.s8).children(every.chain(sorts.into_iter().map(|(id, name)| (Some(id), name))).enumerate().map(|(at, (id, name))| {
            let lit = self.sort == id;
            self.button(("sort", at), name, false)
                .h(size.s32)
                .px(size.s12)
                .text_color(if lit { colour.text_strong } else { colour.text })
                .font_weight(if lit { FontWeight::BOLD } else { FontWeight::MEDIUM })
                .when(lit, |key| key.bg(colour.primary_ground).border_color(colour.primary_border))
                .on_press(cx.listener(move |view, _: &ClickEvent, _, cx| {
                    view.sort = id;
                    cx.notify();
                }))
        }))
    }

    /// One he could add: its mark, its name and the key that adds it.
    fn offered(&self, at: usize, offered: &Offered, cx: &mut Context<Self>) -> Div {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let press = offered.way.clone().map_or_else(|| Press::Page(offered.page.clone()), Press::SignIn);
        let (away, row) = (self.away_words(&offered.mark), offered.mark.clone());
        div()
            .flex_1()
            .flex_basis(px(OFFERED))
            .min_w_0()
            .min_h(px(60.0))
            .px(size.s12)
            .py(size.s8)
            .flex()
            .items_center()
            .gap(size.s8)
            .rounded(size.radius_control)
            .bg(colour.panel)
            .border_1()
            .border_color(colour.border)
            .child(self.mark_of(&offered.mark, &offered.name, cx))
            .child(div().flex_1().min_w_0().child(div().truncate().font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(offered.name.clone())).children(away))
            .children(offered.note.map(|note| self.chip(note, colour.text_weak, colour.panel)))
            .children(offered.key.map(|words| self.button(("offer", at), words, false).flex_none().h(size.s32).px(size.s8).text_color(colour.text).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| view.press(press.clone(), &row, "", cx)))))
    }

    pub fn speak(&mut self, language: Language, window: &mut Window, cx: &mut Context<Self>) {
        self.language = language;
        self.search.update(cx, |search, cx| search.set_placeholder(T::find(language), window, cx));
        cx.notify();
    }

    /// How the sign-in he began at `row` goes, said there.
    fn away_words(&self, row: &str) -> Option<Div> {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let away = self.away.as_ref().filter(|away| away.row == row)?;
        let (tint, words) = match &away.stands {
            Ok(()) => (colour.text, self.language.answer_there().to_owned()),
            Err(why) => (colour.danger, why.clone()),
        };
        Some(div().text_size(size.caption).line_height(size.caption_line).text_color(tint).child(words))
    }

    /// The sign-in `way` of `row` begun: its page opens in his browser, this one stays and is read again once he answered.
    fn sign_in(&mut self, way: Way, row: String, cx: &mut Context<Self>) {
        let Some(reads) = self.feed.read(cx).reads().cloned() else { return };
        let (address, body) = way.begins(reads.workspace());
        let begun = reads.send::<Begun>(address, body);
        let asking = cx.spawn(async move |view, cx| {
            let begun = begun.await;
            let consent = begun.as_ref().ok().and_then(|begun| begun.consent.clone());
            let open = view.update(cx, |view, cx| {
                let language = view.language;
                let page = match &begun {
                    Ok(begun) => begun.page().map(str::to_owned),
                    Err(Error::SignedOut) => {
                        cx.emit(Leads::SignedOut);
                        None
                    }
                    Err(error) => {
                        view.away_ends(Some(fill(language.sign_in_not_open(), error_words(error, false, language))), cx);
                        return false;
                    }
                };
                match page {
                    Some(page) => cx.emit(Leads::Out(page)),
                    // Signed in already, on another screen of his.
                    None => {
                        view.away_ends(None, cx);
                        return false;
                    }
                }
                true
            });
            if !matches!(open, Ok(true)) {
                return;
            }
            for _ in 0..LOOKS {
                cx.background_executor().timer(ANSWERS).await;
                let ended = match (&consent, &way) {
                    (Some(consent), _) => reads.get::<Consent>(&["data", "consents", consent], "").await.ok().and_then(|consent| consent.ended()),
                    (None, Way::Service(key)) => reads.ask(All::<Service>::of(reads.workspace())).await.ok().and_then(|services| services.iter().any(|service| service.key == *key && service.state == "connected").then_some(true)),
                    (None, Way::Provider { .. }) => return,
                };
                let Some(gave) = ended else { continue };
                let _ = view.update(cx, |view, cx| view.away_ends((!gave).then(|| view.language.sign_in_undone().to_owned()), cx));
                return;
            }
            let _ = view.update(cx, |view, cx| view.away_ends(Some(view.language.sign_in_undone().to_owned()), cx));
        });
        self.away = Some(Away { row, stands: Ok(()), asking });
    }

    /// The sign-in he began is over: `why` it gave nothing stays said at its row; else the lists say what it gave.
    fn away_ends(&mut self, why: Option<String>, cx: &mut Context<Self>) {
        match (why, &mut self.away) {
            // Its own task runs this: left to end by itself.
            (Some(why), Some(away)) => away.stands = Err(why),
            _ => {
                self.away.take().into_iter().for_each(|away| away.asking.detach());
                if let Some(reads) = self.feed.read(cx).reads().cloned() {
                    self.follow(&reads, cx);
                }
            }
        }
        cx.notify();
    }

    fn press(&mut self, press: Press, row: &str, title: &str, cx: &mut Context<Self>) {
        match press {
            Press::SignIn(way) => self.sign_in(way, row.to_owned(), cx),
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
            Press::Page(place) | Press::Go(place) => cx.emit(Leads::Go(place)),
            other => cx.emit(Leads::To(other, title.to_owned())),
        }
        cx.notify();
    }

    fn card(&self, at: usize, row: &T, workspace: &str, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let line = row.line(workspace, self.language);
        let answering = self.answering.contains(row.id());
        let open = self.open.as_deref() == Some(row.id());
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
                        key.text_color(colour.text_weak).hover(move |style| style.bg(colour.hover)).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| {
                            cx.stop_propagation();
                            view.press(press.clone(), "", "", cx);
                        }))
                    })
                    .child(words.clone())
            });
            div().flex().flex_wrap().items_center().gap(size.s8).child(div().flex_1().min_w(px(160.0)).text_color(colour.text).child(name.clone())).child(div().flex().rounded(size.radius_control).border_1().border_color(colour.border).children(choices))
        });
        let dials: Vec<_> = dials.collect();
        let refused = self.refused.as_ref().filter(|(id, _)| id == row.id()).map(|(_, error)| fill(self.language.not_changed(), error_words(error, false, self.language)));
        let (title, away) = (line.title.clone(), self.away_words(row.id()));
        let its = row.id().to_owned();
        let keys = line.keys.into_iter().enumerate().map(|(key, (words, press, advised))| {
            let (title, row) = (title.clone(), its.clone());
            self.button(("key", at * 16 + key), words, advised).h(px(34.0)).px(size.s8).when(answering, |button| button.opacity(0.4)).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| {
                // Its key alone: the card under it is not pressed too.
                cx.stop_propagation();
                view.press(press.clone(), &row, &title, cx);
            }))
        });
        let keys: Vec<_> = keys.collect();
        let own = line.page.clone();
        let settings = self.button(("own", at), self.language.settings(), false).flex_none().h(px(34.0)).px(size.s8).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| {
            cx.stop_propagation();
            view.press(Press::Page(own.clone()), "", "", cx);
        }));
        let tint = line.tone.tint(&colour);
        let ground = match line.tone {
            Tone::Good => colour.success_ground,
            Tone::Asks | Tone::Bad => colour.warning_ground,
            Tone::Quiet => colour.panel,
        };
        let (more, page, dialless) = (line.more.clone(), line.page.clone(), line.dials.is_empty());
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
            .hover(move |style| style.border_color(colour.border_strong))
            // Nothing to set here: its own page.
            .on_press(cx.listener(move |view, _: &ClickEvent, _, cx| {
                if dialless {
                    return view.press(Press::Page(page.clone()), "", "", cx);
                }
                view.open = if view.open.as_deref() == Some(id.as_str()) { None } else { Some(id.clone()) };
                cx.notify();
            }))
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
                    .child(
                        div().flex_none().h(px(24.0)).px(size.s8).flex().items_center().gap(size.s4).rounded(size.radius_control).border_1().border_color(if line.tone == Tone::Quiet { colour.border_strong } else { tint }).when(line.tone == Tone::Quiet, |chip| chip.border_dashed()).bg(ground).text_size(size.caption).text_color(tint).children(line.mark.map(|mark| self.icon(mark, 14.0, tint))).child(line.note),
                    )
                    .children(keys),
            )
            .when(open, |card| card.child(div().flex().flex_col().gap(size.s8).when(answering, |dials| dials.opacity(0.5)).children(dials).child(div().flex().items_center().gap(size.s8).child(div().flex_1().min_w_0().truncate().text_color(colour.text_weak).child(more)).child(settings))))
            .children(refused.map(|why| div().text_color(colour.danger).child(why)))
            .children(away)
    }
}

impl<T: Card> Render for Board<T> {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let narrow = window.viewport_size().width <= size.phone;
        let feed = self.feed.read(cx);
        let his = self.his(cx);
        let (known, workspace) = (his.is_some(), feed.reads().map(|reads| reads.workspace().to_owned()).unwrap_or_default());
        let (offers, places) = (self.offers.read(cx), self.places.read(cx));
        let error = feed.error().or(offers.error()).or(places.error()).or(self.kept.read(cx).error()).map(|error| fill(language.not_updated(), error_words(error, false, language)));
        // What he could add comes too: said while it does.
        let coming = feed.reads().is_some() && error.is_none() && (feed.aged() || known && !(offers.known() && places.known()));
        let sought = self.search.read(cx).value().trim().to_lowercase();
        let found = |name: &str, finds: &[String]| sought.is_empty() || name.to_lowercase().contains(&sought) || finds.iter().any(|word| word.to_lowercase().contains(&sought));
        // The ones he never had stand among the others.
        let rows: Vec<T> = his.unwrap_or_default();
        let has: HashSet<&str> = rows.iter().map(T::mark).collect();
        let every = T::offered(self.places.read(cx).rows(), self.offers.read(cx).rows(), &self.channels, language).into_iter().filter(|offer| !has.contains(offer.mark.as_str()));
        let (asks, others): (Vec<Offered>, Vec<Offered>) = every.partition(|offer| offer.his);
        let sorts: Vec<_> = T::sorts(language).into_iter().filter(|(id, _)| others.iter().any(|offer| offer.sort == *id)).collect();
        let none = rows.is_empty() && asks.is_empty();
        let more = !others.is_empty();
        let rows: Vec<T> = rows.into_iter().filter(|row| { let line = row.line(&workspace, language); found(&line.title, &line.words) }).collect();
        let asks = asks.iter().filter(|offer| found(&offer.name, &offer.finds)).enumerate().map(|(at, offer)| self.offered(at, offer, cx).h(px(76.0)).flex_basis(px(LEAST)).into_any_element()).collect::<Vec<_>>();
        let others: Vec<_> = others.iter().filter(|offer| self.sort.is_none_or(|sort| offer.sort == sort) && found(&offer.name, &offer.finds)).enumerate().map(|(at, offer)| self.offered(asks.len() + at, offer, cx).into_any_element()).collect();
        let cards: Vec<_> = rows.iter().enumerate().map(|(at, row)| self.card(at, row, &workspace, cx).into_any_element()).chain(asks).collect();
        // The last one alone in its line keeps a card's width.
        let odd = !narrow && cards.len() % 2 == 1;
        let (others_title, page) = T::others(language);
        let (icon, record, kept) = T::record(language);
        let title = |words: &'static str| div().pt(size.s4).text_size(size.body).line_height(size.body_line).font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(words);
        let edge = if narrow { size.s16 } else { size.s24 * 2.0 };
        let missed = error.is_some();
        let failed = error.map(|why| self.unread("board-unread", why, language, cx.listener(|board, _: &ClickEvent, _, cx| {
            if let Some(reads) = board.feed.read(cx).reads().cloned() {
                board.follow(&reads, cx);
            }
        })));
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
                                .flex_1()
                                .min_w_0()
                                .child(div().flex().items_center().gap(size.s12).child(div().font_family(self.theme.heading_font.clone()).text_size(size.title).line_height(size.title_line).text_color(colour.text_strong).child(T::title(language))).child(self.glyph_of("help", IconName::CircleQuestionMark, 16.0, colour.text_weak, language.what_is_this()).on_press(cx.listener(|view, _: &ClickEvent, _, cx| {
                                    view.helping = !view.helping;
                                    cx.notify();
                                }))))
                                .child(div().text_color(colour.text).child(if self.helping { T::help(language) } else { T::about(language) })),
                        )
                        .children(coming.then(|| self.updating("board-updating", language)))
                        .when(!narrow, |head| head.child(self.record_key(icon.clone(), record, kept, cx))),
                )
                .child(div().w_full().max_w(px(FIELD)).h(px(42.0)).flex().items_center().rounded(size.radius_control).border_1().border_color(colour.border).bg(colour.panel).child(self.emptied(Input::new(&self.search).large().appearance(false).prefix(div().pl(size.s4).pr(size.s8).child(self.icon(IconName::Search, 16.0, colour.text_weak))), &self.search, language, cx)))
                .when(narrow, |page| page.child(div().flex().child(self.record_key(icon, record, kept, cx))))
                // A failed read is said here; the rows it had stay.
                .children(failed)
                .when(!none || !known, |page| page.child(title(language.yours())))
                .map(|page| match (known, cards.is_empty()) {
                    (false, _) => page.when(!missed, |page| page.child(self.places(76.0))),
                    (true, true) if none => page,
                    (true, true) => page.child(div().text_color(colour.text_weak).child(T::empty(language))),
                    _ => page.child(div().w_full().flex().flex_wrap().gap(size.s8).children(cards).when(odd, |cards| cards.child(div().flex_1().flex_basis(px(LEAST))))),
                })
                .when(more, |list| list.child(title(others_title)).child(self.sorts(sorts, cx)))
                .when(more && others.is_empty(), |list| list.child(div().text_color(colour.text_weak).child(language.none_of_sort())))
                .when(!others.is_empty(), |list| list.child(div().w_full().flex().flex_wrap().gap(size.s8).children(others).children((0..FILL).map(|_| div().flex_1().flex_basis(px(OFFERED))))))
                .child(div().pt(size.s8).flex().child(self.link("others", language.all_connectors()).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| view.press(Press::Page(page.into()), "", "", cx))))),
        )
    }
}

#[cfg(test)]
mod tests {
    // Named one by one: GPUI's own `test` would take the place of Rust's.
    use super::{Allow, Card, Connector, Listed, Press, Service, Sources, Tone, Way};
    use crate::words::Language::{English, French};

    fn rows<T: Listed>(answer: serde_json::Value) -> Vec<T> {
        serde_json::from_value::<T::Page>(answer).unwrap().into()
    }

    #[test]
    fn a_connector_says_and_changes_what_agents_may_do_in_his_language() {
        let found: Vec<Connector> = rows(serde_json::json!({"connectors": [{"id": "service:x", "name": "Mail", "account": "a@example.com", "connected": true, "kinds": [{"kind": "send", "label": "Send", "label_fr": "Envoyer", "level": "tap", "choices": ["tap", "off"]}], "used_in": [{"id": "p", "name": "Site"}]}]}));
        let line = |language| found[0].line("w", language);
        assert_eq!(line(English).tone, Tone::Good);
        assert_eq!((line(English).words, line(English).more), (vec!["a@example.com".to_owned()], "Used in Site".to_owned()));
        let (name, choices) = line(French).dials.remove(0);
        assert_eq!((name.as_str(), choices.iter().map(|(words, _, chosen)| (words.as_str(), *chosen)).collect::<Vec<_>>()), ("Envoyer", vec![("Vous demande", true), ("Désactivé", false)]));
        assert_eq!(choices[1].1, Press::Allow(Allow { workspace: "w".into(), connector: "service:x".into(), kind: "send".into(), level: "off".into() }));
        assert_eq!((line(English).keys, line(English).page), (vec![], "#connectors/service%3Ax".to_owned()));
        // Its access ended: his press opens the sign-in itself, never its page.
        let ended = Connector { connected: false, ..found[0].clone() };
        assert_eq!(ended.line("w", English).keys, vec![("Reconnect".to_owned(), Press::SignIn(Way::Service("x".into())), true)]);
    }

    #[test]
    fn what_he_may_sign_in_to_opens_its_sign_in_and_the_rest_its_page() {
        let services: Vec<Service> = rows(serde_json::json!([
            {"key": "notes", "name": "Notes", "state": "sign_in"},
            {"key": "steps", "name": "Steps", "state": "sign_in", "first_en": "Turn it on there first."},
            {"key": "closed", "name": "Closed", "state": "registration_required"},
        ]));
        let places: Vec<Sources> = rows(serde_json::json!({
            "catalog": [{"id": "gmail", "kind": "gmail", "name": "Gmail", "provider": "google", "category": "mail", "rights": ["read"]}, {"id": "ssh_server", "kind": "ssh_server", "name": "Server", "connection": {"kind": "ssh_server"}}],
            "rights": [{"id": "read", "provider": "google", "effect": "read"}],
        }));
        let ways: Vec<_> = Connector::offered(&places, &services, &[], English).into_iter().map(|offer| (offer.mark, offer.way)).collect();
        let gmail = Way::Provider { kind: "gmail".into(), rights: vec!["read".into()], account: None };
        assert_eq!(ways, [("gmail", Some(gmail)), ("notes", Some(Way::Service("notes".into()))), ("ssh_server", None), ("steps", None), ("closed", None)].map(|(mark, way)| (mark.to_owned(), way)));
    }
}
