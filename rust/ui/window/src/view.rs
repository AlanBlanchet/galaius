//! The window's one view: his conversations on the left, the open one's live stream on the right. It draws `State` and
//! turns clicks and network news into its events; what the state asks for runs as tasks (`Reads`), dropped to end them.

use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::sync::Arc;
use std::time::Duration;

use chrono::{DateTime, Utc};
use galaius_ui_core::api::{self, Conversation, ItemKind, RunState, TranscriptItem};
use galaius_ui_core::client::{self, Client, Error, Refusal, Server};
use galaius_ui_core::lists::{Connector, Named, Project, Waiting};
use galaius_ui_core::platform::{Clock, Here, Kept, Pending, Platform};
use galaius_ui_core::reads::Reads;
use galaius_ui_core::state::{Effect, Event, History, Lane, Live, Phase, Snapshot, State, LINE_BASE};
use galaius_ui_core::stream::Update;
use galaius_ui_core::tokens::Theme as Mode;
use gpui_kit::component::input::{Input, InputEvent, InputState, Textarea, TextareaState};
use gpui_kit::component::menu::{ContextMenuExt, PopupMenuItem};
use gpui_kit::component::scroll::Scrollbar;
use gpui_kit::component::text::TextView;
use gpui_kit::component::Sizable as _;
use gpui_kit::assets::IconName;
use gpui_kit::prelude::*;
use gpui_kit::*;
use web_time::Instant;

use crate::bench::{self, Bench};
use crate::board::{Board, Card, Leads, Press, Tone};
use crate::brand::Worn;
use crate::files::{Attachment, Picture};
use crate::kit::Drawn;
use crate::launch::Launch;
use crate::opened::{Did, Opened};
use crate::room::{self, Room};
use crate::shown::{self, Row};
use crate::step::{self, Fields};
use crate::theme::Theme;
use crate::words::{fill, Language, Words as _};

/// How close to an end of what is read a page is asked: the list's last row, the conversation's first one.
const PAGE_AHEAD: usize = 30;
const ROWS_AHEAD: usize = 6;
/// How often what the window shows is kept for the next start, when it changed.
const SNAPSHOT_EVERY: Duration = Duration::from_secs(3);
/// How often the look is asked again.
const WORN_EVERY: Duration = Duration::from_secs(600);
const ROW_HEIGHT: f32 = 64.0;
const SIDEBAR_WIDTH: f32 = 320.0;
/// The column of the window's screens, on its left.
const RAIL_WIDTH: f32 = 84.0;
/// How narrow and wide he can drag the list.
const SIDEBAR_RANGE: (f32, f32) = (240.0, 520.0);
/// How long the list keeps its order after an arrow press: the next press walks the rows he sees.
const WALK_HOLD: Duration = Duration::from_secs(8);
/// Read ahead, as the platform's page (its `openAhead`): a row pointed at this long, and the list's first rows a step apart.
const AHEAD_DWELL: Duration = Duration::from_millis(80);
const AHEAD_FIRST: usize = 3;
/// How long the header says a sent message is being taken up, at most.
const RESUME_WAIT: Duration = Duration::from_secs(90);
const AHEAD_STEP: Duration = Duration::from_millis(150);
/// A step's card is at most this wide (less in a narrow window).
const CARD_WIDTH: f32 = 640.0;
/// How long a key says its words are copied.
const SAID_COPIED: Duration = Duration::from_secs(2);
/// How long a line arriving live takes to fade in.
const FADE: Duration = Duration::from_millis(180);
/// A conversation's content and the steps drawer come in over `ENTER` (rising or sliding `TRAVEL` px as they fade in), and
/// the drawer goes over `EXIT` (visual-critic 7595fe80: both were one-frame cuts).
const ENTER: Duration = Duration::from_millis(200);
const EXIT: Duration = Duration::from_millis(140);
const TRAVEL: f32 = 16.0;
/// The most the view's motion clock moves in one frame: a slow frame (a first drawer measuring its rows) delays a motion
/// instead of skipping it (visual-critic 02b78485: the first drawer open in one frame, the column jumping 190 px).
const FRAME_STEP: Duration = Duration::from_millis(33);

/// Fast start, gentle landing; spread enough that a 60 Hz capture sees ten steps of its 200 ms (a quint's lands in three).
fn ease_out_cubic(delta: f32) -> f32 {
    1.0 - (1.0 - delta).powi(3)
}

/// The steps drawer: the steps it shows (its first line's key and lines' range), its own scrolled list, and its
/// animation's number (each opening and closing plays once).
struct Drawer {
    key: usize,
    range: (usize, usize),
    list: ListState,
    motion: usize,
    closing: bool,
    /// When it began opening or closing, on the view's clock.
    since: Duration,
}

gpui_kit::actions!(galaius_window, [NextConversation, PreviousConversation, Search, ClearSearch, FollowEnd]);

/// The window's keys: the arrows walk the list, Ctrl+F searches it, End goes back to the stream's newest line.
pub fn bind_keys(cx: &mut App) {
    cx.bind_keys([
        KeyBinding::new("down", NextConversation, Some("GalaiusWindow")),
        KeyBinding::new("up", PreviousConversation, Some("GalaiusWindow")),
        KeyBinding::new("ctrl-f", Search, Some("GalaiusWindow")),
        KeyBinding::new("end", FollowEnd, Some("GalaiusWindow")),
        KeyBinding::new("escape", ClearSearch, Some("GalaiusWindow")),
    ]);
}

/// The list's edge being dragged.
#[derive(Clone)]
struct EdgeDrag;

impl Render for EdgeDrag {
    fn render(&mut self, _: &mut Window, _: &mut Context<Self>) -> impl IntoElement {
        Empty
    }
}

/// A part of the window drawn as a view of its own: its last frame is reused while nothing it shows changed. The list is
/// told (`Galaius::list_changed`); the stream follows every change of the window. So the list scrolled or pointed at, a
/// caret blinking, his words typed draw nothing of the conversation, and the conversation scrolled nothing of the list.
struct Pane {
    of: WeakEntity<Galaius>,
    draw: fn(&mut Galaius, &mut Window, &mut Context<Galaius>) -> AnyElement,
}

impl Pane {
    fn cached(pane: &Entity<Self>, style: StyleRefinement) -> impl IntoElement {
        AnyView::from(pane.clone()).cached(style)
    }
}

impl Render for Pane {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let draw = self.draw;
        self.of.update(cx, |view, cx| draw(view, window, cx)).unwrap_or_else(|_| Empty.into_any_element())
    }
}

/// GPUI's timer, the clock of every read on both platforms.
#[derive(Clone)]
pub struct Timer(pub BackgroundExecutor);

/// What reads a signed-in person's workspace, here.
pub type HisReads = Reads<Here, Timer>;

impl Clock for Timer {
    fn rest(&self, time: Duration) -> Pending<()> {
        Box::pin(self.0.timer(time))
    }
}

/// The window's screens, in his order.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Screen {
    Conversations,
    ForYou,
    Projects,
    Connectors,
}

pub struct Galaius {
    screen: Screen,
    for_you: Entity<Board<Waiting>>,
    /// The one of them he reads, in the conversation's place.
    read: Option<Entity<Opened>>,
    projects: Entity<Board<Project>>,
    connectors: Entity<Board<Connector>>,
    pub(crate) state: State,
    /// The look its server gave, and how it draws in his theme.
    worn: Worn,
    wearing: Task<()>,
    pub(crate) theme: Theme,
    /// The language it speaks: his, once he is known.
    pub(crate) language: Language,
    /// The platform's mark, drawn for this theme.
    pub(crate) mark: Arc<Image>,
    pub(crate) here: Here,
    server: Server,
    /// What reads his workspace, once he is signed in.
    pub(crate) reads: Option<HisReads>,
    /// The sign-in under way.
    entering: Task<()>,
    /// The reads under way, one per lane: a new one there ends the one before it.
    pub(crate) lanes: HashMap<Lane, Task<()>>,
    /// The conversation he is starting, and the one he told to stop.
    pub(crate) launch: Option<Launch>,
    pub(crate) stopping: Option<String>,
    /// What the window shows changed since it was last kept for the next start.
    snapshot_due: bool,
    /// Its first frame (the shell) is drawn, and its content.
    drawn: bool,
    filled: bool,
    pub(crate) lines: ListState,
    rows: UniformListScrollHandle,
    opened: Instant,
    listed_after: Option<Duration>,
    /// When the open conversation was chosen, until its lines are read: its log line says how long the read took.
    chosen_at: Option<Instant>,
    pub(crate) bench: Option<Bench>,
    sign_in_page: Option<String>,
    /// When the sign-in page's address was last copied.
    copied_at: Option<Instant>,
    /// The steps whose whole input is shown (indexes in `state.lines`).
    open_steps: HashSet<usize>,
    /// The conversation's rows as drawn (`shown`) and their identities.
    rows_shown: Vec<Row>,
    /// The works he opened or folded himself.
    folds: shown::Folds,
    /// The answer just copied (its line's key): its key says so for `SAID_COPIED`.
    copied_line: Option<usize>,
    row_ids: Vec<shown::Identity>,
    drawer: Option<Drawer>,
    /// How the pane is shared as shown at the last frame (a new column width measures the stream's rows again), and the
    /// column's slide under way (from where, to where, since when), and the pane's width at the last frame (a resize
    /// moves the column at once, never slides it).
    room: Room,
    slide: Option<(f32, f32, Duration)>,
    pane_was: f32,
    /// Numbers the motions: the conversation's content coming in (`entered`), each drawer's.
    motions: usize,
    entered: usize,
    /// When the content began coming in, on the motion clock.
    entered_since: Duration,
    /// His last message: to which run, when, and how many lines the stream held then (the header says the agent is taking it
    /// up until the list read after the agent's first line answers: visual-critic 02b78485, « Arrêtée » for 25 s after a send;
    /// `None` once that read is out).
    sent_at: Option<(String, Instant, Option<usize>)>,
    /// His message on its way: to which run, its words, how many lines the stream held when he pressed. Shown at once under
    /// the stream until the server's copy of it is read (visual-critic 7c0953a5: his words vanished for 6.4 s).
    pending: Option<(String, String, usize)>,
    /// The stream gliding to its end after a live block came below (for how many frames): the block
    /// eases into view instead of the column jumping its height in one frame (visual-critic 7c0953a5: 106-168 px).
    glide: Option<u8>,
    /// The motion clock: wall time, moving at most `FRAME_STEP` a frame; and when it last moved.
    clock: Duration,
    clock_at: Option<Instant>,
    /// The step a press outside its card just closed: that press's click on the step's own row does not open it again.
    closed_step: Option<(usize, Instant)>,
    /// The pointer is over the list.
    pointing: bool,
    /// The row under the pointer.
    hovered: Option<String>,
    /// When an arrow last walked the list.
    walked_at: Option<Instant>,
    /// The conversation pane's width at the last frame.
    pub(crate) pane_width: Pixels,
    /// Lines that arrived while he read above the end.
    unseen: usize,
    /// The first line that arrived live (the ones before it were there when the conversation opened): those fade in.
    arrived_from: usize,
    search: Entity<InputState>,
    query: String,
    list_pane: Entity<Pane>,
    stream_pane: Entity<Pane>,
    /// His message to the open conversation, being written.
    pub(crate) composer: Entity<TextareaState>,
    /// A message is on its way.
    sending: bool,
    /// The pictures of the open conversation's lines, by their key.
    pub(crate) pictures: HashMap<String, Picture>,
    /// The files he gave for his next message, and how many he ever gave.
    pub(crate) attached: Vec<Attachment>,
    pub(crate) given: usize,
    /// What came of his last press, over the box, until the next one.
    pub(crate) said: Option<(Tone, String)>,
    /// The last message the server refused: its words and idempotency key (the same words sent again are the same message,
    /// never a second one), and why, in his words.
    pub(crate) refused: Option<(String, String, String)>,
    focus: FocusHandle,
    sidebar_width: Pixels,
    /// When « Réessayer » was last pressed: the failure card says the try happened.
    tried_at: Option<DateTime<chrono::Local>>,
}

impl Galaius {
    pub fn new(window: &mut Window, cx: &mut Context<Self>, here: Here, worn: Worn, theme: Theme, bench: Option<Bench>) -> Self {
        let server = here.server();
        // A kept session draws the window at once: what it showed last time (its reads refresh it), never a sign-in card.
        let state = if here.session(&server).is_some() { State::starting(Snapshot::load(&here, &server)) } else { State::default() };
        let language = language_of(&state).unwrap_or_else(|| here.language());
        let search = cx.new(|cx| InputState::new(window, cx).placeholder(language.search()));
        cx.subscribe(&search, |view, search, event: &InputEvent, cx| {
            if matches!(event, InputEvent::Change) {
                view.list_changed(cx);
                view.query = search.read(cx).value().to_string();
                let effect = view.state.search(&view.query);
                view.run(effect, cx);
                cx.notify();
            }
        })
        .detach();
        let composer = cx.new(|cx| TextareaState::new(window, cx).auto_grow(1, 8).submit_on_enter(true).placeholder(language.write()));
        cx.subscribe_in(&composer, window, |view, _, event: &InputEvent, window, cx| {
            match event {
                InputEvent::PressEnter { shift: false, .. } => view.send(window, cx),
                _ => {}
            }
        })
        .detach();
        let me = cx.weak_entity();
        let list_pane = cx.new(|_| Pane { of: me.clone(), draw: |view, window, cx| view.sidebar(window, cx).into_any_element() });
        let stream_pane = cx.new(|_| Pane { of: me, draw: |view, window, cx| view.stream(window, cx).into_any_element() });
        cx.observe_self(|view, cx| view.stream_pane.update(cx, |_, cx| cx.notify())).detach();
        let focus = cx.focus_handle();
        // The open row's ring says whether the keys walk the list: drawn again when the keyboard comes or goes.
        cx.on_focus(&focus, window, |view, _, cx| view.list_changed(cx)).detach();
        cx.on_blur(&focus, window, |view, _, cx| view.list_changed(cx)).detach();
        window.focus(&focus, cx);
        // Top-aligned (a short conversation starts at the top), following the end as lines arrive.
        let lines = ListState::new(state.lines.len(), ListAlignment::Top, px(800.0));
        lines.set_follow_mode(FollowMode::Tail);
        // What it shows is kept for the next start, off the drawing thread, while it changes.
        cx.spawn(async move |this, cx| loop {
            cx.background_executor().timer(SNAPSHOT_EVERY).await;
            let kept = this.update(cx, |view, _| {
                let due = std::mem::take(&mut view.snapshot_due) && view.state.phase == Phase::Ready && view.state.project.is_none();
                due.then(|| (view.state.snapshot(), view.here, view.server.clone()))
            });
            match kept {
                Ok(Some((snapshot, here, server))) => cx.background_executor().spawn(async move { drop(snapshot.save(&here, &server)) }).detach(),
                Ok(None) => {}
                Err(_) => break,
            }
        })
        .detach();
        let mut view = Self {
            screen: Screen::Conversations,
            for_you: Self::board(here, &theme, language, window, cx),
            read: None,
            projects: Self::board(here, &theme, language, window, cx),
            connectors: Self::board(here, &theme, language, window, cx),
            state,
            mark: worn.mark(theme.mode),
            worn,
            wearing: Task::ready(()),
            theme,
            language,
            here,
            server,
            reads: None,
            entering: Task::ready(()),
            lanes: HashMap::new(),
            launch: None,
            stopping: None,
            snapshot_due: false,
            drawn: false,
            filled: false,
            lines,
            rows: UniformListScrollHandle::new(),
            opened: Instant::now(),
            listed_after: None,
            chosen_at: None,
            bench,
            sign_in_page: None,
            copied_at: None,
            open_steps: HashSet::new(),
            rows_shown: Vec::new(),
            folds: shown::Folds::new(),
            copied_line: None,
            row_ids: Vec::new(),
            drawer: None,
            room: room::share(CARD_WIDTH, false),
            slide: None,
            pane_was: 0.0,
            motions: 0,
            entered: 0,
            entered_since: Duration::ZERO,
            sent_at: None,
            pending: None,
            glide: None,
            clock: Duration::ZERO,
            clock_at: None,
            closed_step: None,
            pointing: false,
            hovered: None,
            walked_at: None,
            pane_width: px(CARD_WIDTH),
            unseen: 0,
            arrived_from: usize::MAX,
            search,
            query: String::new(),
            list_pane,
            stream_pane,
            composer,
            sending: false,
            pictures: HashMap::new(),
            attached: Vec::new(),
            given: 0,
            said: None,
            refused: None,
            focus,
            sidebar_width: px(SIDEBAR_WIDTH),
            tried_at: None,
        };
        view.rows_changed(true);
        #[cfg(not(target_family = "wasm"))]
        view.attend(window, cx);
        view.sign_in(false, cx);
        Self::hear_files(cx);
        if view.bench.is_some() {
            bench::play(cx.weak_entity(), window);
        }
        view
    }

    /// A screen of every `T`, where its presses lead.
    fn board<T: Card>(here: Here, theme: &Theme, language: Language, window: &mut Window, cx: &mut Context<Self>) -> Entity<Board<T>> {
        let board = cx.new(|_| Board::new(here, theme.clone(), language));
        cx.subscribe_in(&board, window, |view, _, leads: &Leads, window, cx| view.led(leads, window, cx)).detach();
        // The rail counts what waits.
        cx.observe(&board, |_, _, cx| cx.notify()).detach();
        board
    }

    fn led(&mut self, leads: &Leads, window: &mut Window, cx: &mut Context<Self>) {
        match leads {
            Leads::To(press, title) => self.lead(press.clone(), title.clone(), window, cx),
            Leads::SignedOut => self.sign_in(true, cx),
        }
    }

    /// Where a press on another screen leads: its conversation, or its project's.
    fn lead(&mut self, press: Press, title: String, window: &mut Window, cx: &mut Context<Self>) {
        match press {
            Press::Read(item) => {
                let Some(reads) = self.reads.clone() else { return };
                let (here, theme, language) = (self.here, self.theme.clone(), self.language);
                let opened = cx.new(|cx| Opened::new(*item, here, theme, language, reads, window, cx));
                cx.subscribe_in(&opened, window, |view, _, leads: &Leads, window, cx| view.led(leads, window, cx)).detach();
                cx.subscribe(&opened, |view, _, did: &Did, cx| {
                    view.read = None;
                    if let Did::Settled(id) = did {
                        view.for_you.update(cx, |board, cx| board.settled(id, cx));
                    }
                    cx.notify();
                })
                .detach();
                self.read = Some(opened);
                cx.notify();
            }
            Press::Conversation(run) => {
                let opened = self.state.visit(run, title);
                self.show(Screen::Conversations, cx);
                self.receive(opened, cx);
            }
            Press::Project { id, name } => {
                self.show(Screen::Conversations, cx);
                self.list_of(Some(Named { id, name }), cx);
            }
            Press::Allow(_) | Press::Page(_) => {}
        }
    }

    /// The list becomes one project's conversations, or all of his again.
    fn list_of(&mut self, project: Option<Named>, cx: &mut Context<Self>) {
        self.reads = self.reads.take().map(|reads| reads.within(project.as_ref().map(|project| project.id.clone())));
        self.query.clear();
        self.lanes.remove(&Lane::Search);
        self.listed_after = None;
        let effect = self.state.list_of(project);
        self.run(effect, cx);
        self.list_changed(cx);
        cx.notify();
    }

    /// `screen` in the window. A hidden list rests, what waits on him excepted (the rail counts it).
    pub(crate) fn show(&mut self, screen: Screen, cx: &mut Context<Self>) {
        self.screen = screen;
        let reads = self.reads.clone().map(|reads| reads.within(None));
        self.for_you.update(cx, |board, cx| board.follow(reads.clone(), cx));
        self.projects.update(cx, |board, cx| board.follow(reads.clone().filter(|_| screen == Screen::Projects), cx));
        self.connectors.update(cx, |board, cx| board.follow(reads.filter(|_| screen == Screen::Connectors), cx));
        cx.notify();
    }

    /// The window's screens, one key each, and how much waits on him.
    fn rail(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let waiting = self.for_you.read(cx).waiting();
        let screens = [
            (Screen::Conversations, IconName::MessageCircle, language.conversations()),
            (Screen::ForYou, IconName::Inbox, language.for_you()),
            (Screen::Projects, IconName::Folder, language.projects()),
            (Screen::Connectors, IconName::Plug, language.connectors()),
        ];
        div().flex_none().w(px(RAIL_WIDTH)).h_full().py(size.s12).flex().flex_col().gap(size.s4).bg(colour.page).border_r_1().border_color(colour.border_weak).children(screens.into_iter().map(|(screen, icon, words)| {
            let shown = self.screen == screen;
            div()
                .id(words)
                .relative()
                .mx(size.s4)
                .py(size.s8)
                .flex()
                .flex_col()
                .items_center()
                .gap(size.s4)
                .rounded(size.radius_control)
                .text_size(px(10.5))
                .text_color(if shown { colour.text_strong } else { colour.text_weak })
                .cursor_pointer()
                .when(shown, |key| key.bg(colour.primary_ground))
                .when(!shown, |key| key.hover(move |style| style.bg(colour.hover)))
                .on_click(cx.listener(move |view, _: &ClickEvent, _, cx| view.show(screen, cx)))
                .child(svg().path(icon.path()).size(px(20.0)).text_color(if shown { colour.text_strong } else { colour.text_weak }))
                .child(words)
                .when(screen == Screen::ForYou && waiting > 0, |key| {
                    key.child(div().absolute().top(px(3.0)).right(px(14.0)).px(px(5.0)).rounded_full().bg(colour.primary).text_color(colour.on_primary).text_size(px(10.0)).font_weight(FontWeight::BOLD).child(waiting.to_string()))
                })
        }))
    }

    /// Signs in: the kept session, else (or when `again`) a new one. Every read under way ends with the old one.
    fn sign_in(&mut self, again: bool, cx: &mut Context<Self>) {
        self.lanes.clear();
        self.sign_in_page = None;
        // The page that asks him, shown and opened again on demand.
        let (page, asked) = async_channel::unbounded();
        cx.spawn(async move |view, cx| {
            while let Ok(page) = asked.recv().await {
                let _ = view.update(cx, |view, cx| {
                    view.sign_in_page = Some(page);
                    cx.notify();
                });
            }
        })
        .detach();
        let entered = Client::enter(self.here, self.server.clone(), self.theme.mode, again, move |url| drop(page.try_send(url.to_owned())));
        self.entering = cx.spawn(async move |view, cx| {
            let entered = entered.await;
            let _ = view.update(cx, |view, cx| match entered {
                Ok((client, bootstrap)) => {
                    view.reads = Some(Reads::new(client, Timer(cx.background_executor().clone()), bootstrap.current_workspace_id.clone()));
                    view.state.project = None;
                    view.receive(Event::SignedIn(bootstrap), cx);
                    view.show(view.screen, cx);
                    view.wear(cx);
                }
                Err(error) => view.receive(Event::SignInFailed(error), cx),
            });
        });
    }

    /// The look his server gives, now and as it changes.
    fn wear(&mut self, cx: &mut Context<Self>) {
        self.wearing = cx.spawn(async move |view, cx| loop {
            let Ok(Some((worn, reads, here, server))) = view.read_with(cx, |view, _| Some((view.worn.clone(), view.reads.clone()?, view.here, view.server.clone()))) else { return };
            if let Some(worn) = worn.now(&reads, &here, &server).await {
                if view.update(cx, |view, cx| view.dress(worn, view.theme.mode, cx)).is_err() {
                    return;
                }
            }
            cx.background_executor().timer(WORN_EVERY).await;
        });
    }

    /// Everything drawn in `worn`, light or dark.
    fn dress(&mut self, worn: Worn, mode: Mode, cx: &mut Context<Self>) {
        let Ok(theme) = worn.theme(mode) else { return };
        worn.load(cx);
        theme.apply(cx);
        self.mark = worn.mark(mode);
        (self.worn, self.theme) = (worn, theme);
        self.manner(cx);
    }

    /// Its theme and its language given to each of its parts.
    fn manner(&mut self, cx: &mut Context<Self>) {
        let (theme, language) = (self.theme.clone(), self.language);
        self.for_you.update(cx, |board, _| (board.theme, board.language) = (theme.clone(), language));
        self.projects.update(cx, |board, _| (board.theme, board.language) = (theme.clone(), language));
        self.connectors.update(cx, |board, _| (board.theme, board.language) = (theme.clone(), language));
        if let Some(read) = &self.read {
            read.update(cx, |read, _| (read.theme, read.language) = (theme.clone(), language));
        }
        self.list_changed(cx);
        cx.refresh_windows();
    }

    /// An event into the state, and what the window shows of it.
    pub(crate) fn receive(&mut self, event: Event, cx: &mut Context<Self>) {
        // The stream's news changes the conversation alone; every other event may change the list.
        if !matches!(event, Event::Stream(_) | Event::Older { .. }) {
            self.list_changed(cx);
        }
        let selected = matches!(event, Event::Selected(_));
        let fresh = selected || matches!(event, Event::Stream(Update::Opened { .. }));
        let listed = matches!(event, Event::Listed(Ok(_)));
        let first_list = listed && self.listed_after.is_none();
        let (before, prepended) = (self.state.lines.len(), self.state.prepended);
        let tail = self.state.lines.last().map(|line| (line.kind, line.text.len()));
        // An older page goes above what he reads: the line at the top of his view, and how far into its row.
        // Following the end, there is nothing to keep: the end is where he reads.
        let follows = self.lines.is_following_tail() || self.glide.is_some();
        let reading = (matches!(event, Event::Older { .. }) && !follows).then(|| self.reading_at()).flatten();
        // The same conversation read whole again (its agent taken up again): the line he reads, known by its moment.
        let read = matches!(event, Event::Stream(Update::Opened { .. })).then(|| if follows { None } else { self.reading_at() }).flatten();
        let read = read.and_then(|(key, offset)| Some((self.state.lines.get((key + prepended).checked_sub(LINE_BASE)?)?.at, offset)));
        self.state.hold_order = holds_order(self.pointing, self.walked_at, Instant::now());
        let stood = self.state.open_state(Utc::now());
        let effect = self.state.apply(event);
        if first_list {
            let after = self.opened.elapsed();
            self.listed_after = Some(after);
            log::info!("{} conversations shown {} ms after the window opened", self.state.conversations.len(), after.as_millis());
            self.read_first_ahead(cx);
        }
        let after = self.state.lines.len();
        let above = self.state.prepended.saturating_sub(prepended);
        // His message read back from the server: the stream holds it now.
        let copied = self.pending.as_ref().is_some_and(|(run, _, held)| {
            self.state.selected.as_deref() != Some(run.as_str()) || self.state.lines.iter().skip(*held).any(|line| line.kind == ItemKind::Sent)
        });
        if copied {
            self.pending = None;
        }
        // The agent's first line after his message: the list read now, so the header's state follows the stream.
        // Held (`None`) until that list read answers: the header never says the run ended in between.
        if self.sent_at.as_ref().is_some_and(|(_, _, held)| held.is_none()) && listed {
            self.sent_at = None;
        }
        let answered = self.sent_at.as_ref().is_some_and(|(run, _, held)| {
            self.state.selected.as_deref() == Some(run.as_str()) && held.is_some_and(|held| self.state.lines.iter().skip(held).any(|line| line.kind != ItemKind::Sent))
        });
        if answered {
            if let Some((_, _, held)) = self.sent_at.as_mut() {
                *held = None;
            }
            self.run(Effect::List { follow: None }, cx);
        }
        // Its row says so too (the list is a view of its own).
        if self.state.open_state(Utc::now()) != stood {
            self.list_changed(cx);
        }
        if selected {
            self.chosen_at = Some(Instant::now());
        } else if fresh {
            if let Some(chosen) = self.chosen_at.take() {
                log::info!("conversation opened, {after} lines read {} ms after it was chosen ({before} kept lines shown at once)", chosen.elapsed().as_millis());
            }
        }
        // Its content comes in: opened with kept lines, or its first lines read (never twice for one opening, the
        // kept lines being replaced by the read ones in place).
        if selected || (before == 0 && after > 0) {
            self.motions += 1;
            self.entered = self.motions;
            self.entered_since = self.clock;
        }
        if selected {
            self.pictures.clear();
            // Given for the conversation he left.
            self.attached.clear();
            self.said = None;
            self.launch = None;
        }
        if fresh || after < before {
            self.open_steps.clear();
            if selected {
                self.folds.clear();
            }
            if selected || after < before {
                self.drawer = None;
            }
            self.unseen = 0;
            self.arrived_from = after;
            self.rows_changed(true);
            self.glide = None;
            match read.and_then(|(at, offset)| Some((self.state.lines.iter().rposition(|line| line.at == at)?, offset))) {
                Some((line, offset)) => self.keep_reading(self.state.line_key(line), offset),
                None if follows || selected => self.lines.set_follow_mode(FollowMode::Tail),
                None => {}
            }
        } else {
            // His next message folds the work above it, whatever he had opened.
            if self.state.lines.get(before + above..).is_some_and(|arrived| arrived.iter().any(|line| line.kind == ItemKind::Sent)) {
                self.folds.clear();
            }
            if above > 0 {
                // An older page above: the line he reads stays where it is (its rows keep their identity).
                self.arrived_from = self.arrived_from.saturating_add(above);
                self.open_steps = self.open_steps.drain().map(|index| index + above).collect();
            } else if after > before && !self.lines.is_following_tail() {
                self.unseen += after - before;
            } else if after > before && self.glide.is_none() {
                // Following the end: the new block goes in below where he reads, then the view glides to it.
                self.lines.pause_following_tail();
                self.glide = Some(0);
            }
            self.rows_changed(false);
            if let Some((key, offset)) = reading.filter(|_| above > 0) {
                self.keep_reading(key, offset);
                let top = self.lines.logical_scroll_top();
                log::info!("{above} older lines put above; the row read stays {} px into row {}", f32::from(top.offset_in_item), top.item_ix);
            }
            // The last line held grew in place (words still being written, an answer said then ended on): its
            // row measured again, in the stream and the drawer.
            let grown = before.checked_sub(1).filter(|at| self.state.lines.get(*at).map(|line| (line.kind, line.text.len())) != tail);
            if let Some(at) = grown {
                self.line_grew(at);
            }
        }
        self.snapshot_due = true;
        self.run(effect, cx);
        cx.notify();
    }

    /// What the state asks for, started: a task in its lane, its events received as they come.
    pub(crate) fn run(&mut self, effect: Effect, cx: &mut Context<Self>) {
        if effect == Effect::SignIn {
            return self.sign_in(true, cx);
        }
        let Some(reads) = self.reads.clone() else {
            // Before the session is read (a start drawn from its snapshot): nothing is asked, and a page asked is asked again later.
            match effect {
                Effect::ListMore(_) => self.state.reading_more = false,
                Effect::Older { before, .. } => self.state.history = History::From(before),
                _ => {}
            }
            return;
        };
        let (lane, machine, follow) = match &effect {
            Effect::None => return,
            Effect::Follow(run) => (Lane::Follow, self.machine_of(run), None),
            Effect::List { follow } => (Lane::List, None, follow.clone()),
            other => (other.lane(), None, None),
        };
        let task = cx.spawn(async move |view, cx| {
            let cx = RefCell::new(cx);
            reads.run(effect, machine, |event| view.update(*cx.borrow_mut(), |view, cx| view.receive(event, cx)).is_ok()).await;
        });
        match lane {
            Lane::Beside => task.detach(),
            lane => drop(self.lanes.insert(lane, task)),
        }
        if let Some(run) = follow {
            self.run(Effect::Follow(run), cx);
        }
    }

    /// His words to the open conversation: kept by the server (the stream then shows them), the box emptied; a refusal is
    /// said above the box and the words stay in it.
    fn send(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let text = self.composer.read(cx).value().trim().to_owned();
        if self.state.selected.is_none() {
            return self.start(window, cx);
        }
        let (Some(reads), Some(run), Some(channel)) = (self.reads.clone(), self.state.selected.clone(), self.state.channel.clone()) else { return };
        if (text.is_empty() && self.attached.is_empty()) || self.sending || !self.files_ready() {
            return;
        }
        self.said = None;
        let files = self.files_sent();
        // Kept beside the message until the server has it: a refusal gives them back with his words.
        let given = std::mem::take(&mut self.attached);
        let key = self.refused.take().filter(|(words, _, _)| *words == text).map_or_else(|| client::random(18), |(_, key, _)| key);
        let sent_to = run.clone();
        self.sending = true;
        // His words leave the box at the press and stand under the stream until its copy comes (back in the box if refused).
        let words = given.iter().map(|file| file.name.as_str()).fold(text.clone(), |words, name| if words.is_empty() { name.to_owned() } else { format!("{words}\n\n{name}") });
        self.pending = Some((run.clone(), words, self.state.lines.len()));
        self.composer.update(cx, |composer, cx| composer.set_value("", window, cx));
        self.lines.scroll_to_end();
        self.lines.set_follow_mode(FollowMode::Tail);
        cx.notify();
        let sent = reads.ask(api::Message { workspace: reads.workspace().to_owned(), channel, run, text: text.clone(), files, key: key.clone() });
        cx.spawn_in(window, async move |view, cx| {
            let result = sent.await;
            let _ = view.update_in(cx, |view, window, cx| {
                view.sending = false;
                match result {
                    Ok(kept) => {
                        // Kept for a computer that is away: said, or his words would wait there unexplained.
                        view.said = (kept.waits == "offline").then(|| (Tone::Quiet, view.language.waits_offline().into()));
                        view.sent_at = Some((sent_to.clone(), Instant::now(), Some(view.state.lines.len())));
                        // The list read again now: its state says the run took it up.
                        view.run(Effect::List { follow: None }, cx);
                    }
                    Err(error) => {
                        view.pending = None;
                        view.attached.splice(0..0, given);
                        view.composer.update(cx, |composer, cx| composer.set_value(text.clone(), window, cx));
                        view.refused = Some((text, key, fill(view.language.not_sent(), error_words(&error, false, view.language))));
                    }
                }
                cx.notify();
            });
        })
        .detach();
    }

    /// The open conversation left for none: nothing of it stays drawn.
    pub(crate) fn closed(&mut self) {
        self.pictures.clear();
        self.attached.clear();
        self.open_steps.clear();
        (self.said, self.drawer, self.unseen, self.arrived_from) = (None, None, 0, 0);
        self.rows_changed(true);
    }

    /// The conversation's rows after its lines or opened groups changed: the list told the smallest change (`fresh`: all
    /// of it, a conversation opened).
    fn rows_changed(&mut self, fresh: bool) {
        let state = &self.state;
        let rows = shown::rows(&state.lines, &self.folds, |at| state.line_key(at));
        let ids: Vec<shown::Identity> = rows.iter().map(|row| shown::identity(*row, |at| state.line_key(at))).collect();
        if fresh {
            self.lines.reset(rows.len());
        } else if let Some((range, count)) = shown::change(&self.row_ids, &ids) {
            self.lines.splice(range, count);
        }
        (self.rows_shown, self.row_ids) = (rows, ids);
        self.drawer_follows();
    }

    /// The top of his view: the key of the last line of the row there (older lines join a steps row from its start, never
    /// its end) and how far into that row the view begins.
    fn reading_at(&self) -> Option<(usize, Pixels)> {
        let top = self.lines.logical_scroll_top();
        let line = self.rows_shown.get(top.item_ix)?.lines().end.checked_sub(1)?;
        Some((self.state.line_key(line), top.offset_in_item))
    }

    /// The view back on the row holding the line `key` names, as far into it as before: an older page put above, or
    /// joining the steps row he reads, moves nothing under his pointer (visual-critic e2b7f56c: +48 px, his click missed).
    fn keep_reading(&mut self, key: usize, offset: Pixels) {
        let Some(line) = (key + self.state.prepended).checked_sub(LINE_BASE) else { return };
        // The row itself, not the head of the work around it.
        if let Some(item_ix) = self.rows_shown.iter().rposition(|row| row.lines().contains(&line)) {
            self.lines.scroll_to(ListOffset { item_ix, offset_in_item: offset });
        }
    }

    /// The drawer after the rows changed: its group's steps as they now are (a step arriving at its end is added to its
    /// list), closed when its group is gone (its conversation read again otherwise).
    fn drawer_follows(&mut self) {
        let Some(drawer) = self.drawer.as_mut() else { return };
        let first = (drawer.key + self.state.prepended).checked_sub(LINE_BASE);
        let Some((first, end)) = first.and_then(|first| shown::group(&self.rows_shown, first)) else {
            self.drawer = None;
            return;
        };
        let (was, now) = (drawer.range.1 - drawer.range.0, end - first);
        if now > was {
            drawer.list.splice(was..was, now - was);
        } else if now < was {
            drawer.list.reset(now);
        }
        drawer.range = (first, end);
    }

    /// Line `at` changed in place: the row drawing it is measured again.
    fn line_grew(&mut self, at: usize) {
        for row in 0..self.rows_shown.len() {
            if self.rows_shown[row].lines().contains(&at) {
                self.lines.remeasure_items(row..row + 1);
            }
        }
        if let Some(drawer) = self.drawer.as_ref().filter(|drawer| (drawer.range.0..drawer.range.1).contains(&at)) {
            let inside = at - drawer.range.0;
            drawer.list.remeasure_items(inside..inside + 1);
        }
    }

    /// The drawer shows the group starting at line `first`, or closes when it showed it.
    fn toggle_drawer(&mut self, first: usize, end: usize, cx: &mut Context<Self>) {
        let key = self.state.line_key(first);
        if self.drawer.as_ref().is_some_and(|drawer| drawer.key == key && !drawer.closing) {
            return self.close_drawer(cx);
        }
        let at_work = end == self.state.lines.len() && self.open_at_work();
        let list = ListState::new(end - first, ListAlignment::Top, px(400.0));
        // A group at work shows its newest step and follows the next ones; a finished one reads from its first.
        if at_work {
            list.set_follow_mode(FollowMode::Tail);
            list.scroll_to_end();
        }
        self.motions += 1;
        self.open_steps.clear();
        self.drawer = Some(Drawer { key, range: (first, end), list, motion: self.motions, closing: false, since: self.clock });
        cx.notify();
    }

    /// The drawer slides out, then is gone.
    fn close_drawer(&mut self, cx: &mut Context<Self>) {
        let Some(drawer) = self.drawer.as_mut().filter(|drawer| !drawer.closing) else { return };
        self.motions += 1;
        (drawer.closing, drawer.motion, drawer.since) = (true, self.motions, self.clock);
        self.open_steps.clear();
        cx.notify();
    }

    /// The list draws again at the next frame (it is otherwise reused as it was).
    fn list_changed(&self, cx: &mut Context<Self>) {
        self.list_pane.update(cx, |_, cx| cx.notify());
    }

    /// The PC `run` ran on, as its row says: an older run is read there when the by-id read no longer finds it.
    fn machine_of(&self, run: &str) -> Option<String> {
        self.state.conversation(run).and_then(|row| row.machine_id.clone())
    }

    /// `run`'s first page read now, ahead of its open (none for the one already open).
    fn read_ahead(&self, run: &str, cx: &mut Context<Self>) {
        if self.state.selected.as_deref() == Some(run) {
            return;
        }
        if let Some(read) = self.reads.as_ref().and_then(|reads| reads.ahead(run, self.machine_of(run))) {
            cx.spawn(async move |_, _| drop(read.await)).detach();
        }
    }

    /// The list's first rows read ahead, a step apart once it shows (the page's own reads first), as the platform's page.
    fn read_first_ahead(&self, cx: &mut Context<Self>) {
        let first: Vec<String> = self.state.shown().iter().take(AHEAD_FIRST).map(|row| row.run_id.clone()).collect();
        cx.spawn(async move |view, cx| {
            for run in first {
                cx.background_executor().timer(AHEAD_STEP).await;
                if view.update(cx, |view, cx| view.read_ahead(&run, cx)).is_err() {
                    return;
                }
            }
        })
        .detach();
    }

    fn select(&mut self, run: String, cx: &mut Context<Self>) {
        self.receive(Event::Selected(run), cx);
    }

    /// The arrows: the next shown conversation opens, and its row comes into view.
    fn walk(&mut self, step: isize, cx: &mut Context<Self>) {
        self.walked_at = Some(Instant::now());
        let shown = self.state.shown();
        if let Some(run) = self.state.neighbour(&shown, step) {
            if let Some(row) = shown.iter().position(|row| row.run_id == run) {
                self.rows.scroll_to_item(row, ScrollStrategy::Center);
            }
            self.select(run, cx);
            // The next one the arrow goes to, read while he reads this one.
            if let Some(next) = self.state.neighbour(&self.state.shown(), step) {
                self.read_ahead(&next, cx);
            }
        }
    }

    // ---- drawing ------------------------------------------------------------------------------------------------

    /// Whether the open conversation's agent is at work now.
    fn open_at_work(&self) -> bool {
        self.state.open_state(Utc::now()).is_some_and(|state| !state.ended())
    }

    fn state_colour(&self, state: RunState) -> Rgba {
        let colour = &self.theme.colour;
        match state {
            RunState::Working => colour.success,
            RunState::Waiting => colour.warning,
            RunState::Failed | RunState::Lost => colour.danger,
            RunState::Done | RunState::Stopped | RunState::Other => colour.text_weak,
        }
    }

    /// A run's state as a mark of its own shape (never its colour alone): a lit ring at work, a pause, a tick, a cross, a
    /// square, a question.
    fn dot(&self, state: RunState) -> Div {
        let colour = self.state_colour(state);
        let mark = div().size(px(20.0)).flex_none().flex().items_center().justify_center().rounded_full();
        match state {
            RunState::Working => mark.bg(colour.alpha(0.18)).child(div().size(px(8.0)).rounded_full().bg(colour)),
            other => mark.border_1().border_color(colour.alpha(0.5)).map(|mark| match other {
                RunState::Waiting => mark.child(self.icon(IconName::Pause, 11.0, colour)),
                RunState::Done => mark.child(self.icon(IconName::Check, 12.0, colour)),
                RunState::Failed => mark.child(self.icon(IconName::Close, 12.0, colour)),
                RunState::Stopped => mark.child(self.icon(IconName::Square, 10.0, colour)),
                RunState::Lost => mark.text_color(colour).text_size(px(11.0)).font_weight(FontWeight::BOLD).child("?"),
                _ => mark.child(div().size(px(4.0)).rounded_full().bg(colour)),
            }),
        }
    }

    fn row(&self, index: usize, conversation: &Conversation, now: DateTime<Utc>, focused: bool, cx: &mut Context<Self>) -> impl IntoElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let selected = self.state.selected.as_deref() == Some(conversation.run_id.as_str());
        let hovered = !selected && self.hovered.as_deref() == Some(conversation.run_id.as_str());
        let state = self.state.state_of(conversation, now);
        let at_work = !state.ended();
        let (run, pointed, pressed) = (conversation.run_id.clone(), conversation.run_id.clone(), conversation.run_id.clone());
        let last = preview(conversation, self.language);
        let radius = theme.size.radius_control;
        // The row's ground eases in under the pointer and on the open one (each ground keyed by its row: it plays once
        // per arrival), never a one-frame swap (visual-critic 7595fe80).
        let ground = |name: &'static str, fill: Rgba, ms: u64| {
            div().absolute().top_0().left_0().size_full().rounded(radius).bg(fill).with_animation(
                SharedString::from(format!("{name}-{}", conversation.run_id)),
                Animation::new(Duration::from_millis(ms)).with_easing(ease_out_quint()),
                |ground, delta| ground.opacity(delta),
            )
        };
        // A definite width: the list sizes its items to their content, which would push long titles past the panel.
        div()
            .id(index)
            .relative()
            .w(self.sidebar_width - theme.size.s8 * 2.0 - px(1.0))
            .h(px(ROW_HEIGHT))
            .mx(theme.size.s8)
            .px(theme.size.s12)
            .flex()
            .items_center()
            .gap(theme.size.s12)
            .rounded(radius)
            .cursor_pointer()
            .when(hovered, |row| row.child(ground("hover", colour.hover, 140)))
            .when(selected, |row| row.child(ground("open", colour.primary_ground, 220)))
            // The keys move this row: it carries the focus ring while the list has the keyboard.
            .when(selected && focused, |row| row.border_2().border_color(colour.primary_border))
            .on_hover(cx.listener(move |view, inside: &bool, _, cx| {
                let now = inside.then(|| pointed.clone());
                if view.hovered != now && (*inside || view.hovered.as_deref() == Some(pointed.as_str())) {
                    view.hovered = now;
                    view.list_changed(cx);
                }
                // Resting on it `AHEAD_DWELL`: read ahead (a pass over the list reads nothing).
                if *inside {
                    let pointed = pointed.clone();
                    cx.spawn(async move |view, cx| {
                        cx.background_executor().timer(AHEAD_DWELL).await;
                        let _ = view.update(cx, |view, cx| {
                            if view.hovered.as_deref() == Some(pointed.as_str()) {
                                view.read_ahead(&pointed, cx);
                            }
                        });
                    })
                    .detach();
                }
            }))
            // Pressed: read now, before the press ends.
            .on_mouse_down(MouseButton::Left, cx.listener(move |view, _: &MouseDownEvent, _, cx| view.read_ahead(&pressed, cx)))
            .on_click(cx.listener(move |view, _: &ClickEvent, _, cx| view.select(run.clone(), cx)))
            .child(self.dot(state))
            .child(
                div()
                    .flex()
                    .flex_col()
                    .flex_1()
                    .min_w_0()
                    .gap(px(2.0))
                    .child(
                        div()
                            .flex()
                            .items_center()
                            .gap(theme.size.s8)
                            // At work: its name strong; ended: quieter, so the list reads what is moving first.
                            .child(
                                div()
                                    .flex_1()
                                    .min_w_0()
                                    .truncate()
                                    .font_family(theme.heading_font.clone())
                                    .text_color(if at_work || selected { colour.text_strong } else { colour.text })
                                    .font_weight(if at_work { FontWeight::BOLD } else { FontWeight::SEMIBOLD })
                                    .child(conversation.title.clone()),
                            )
                            .child(div().flex_none().text_size(theme.size.caption).text_color(if at_work { colour.success } else { colour.text_weak }).child(ago(conversation.moved_at(), now, self.language))),
                    )
                    .when(!last.is_empty(), |words| words.child(div().truncate().text_size(theme.size.caption).line_height(theme.size.caption_line).text_color(colour.text_weak).child(last))),
            )
    }

    fn sidebar(&self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let count = self.state.shown().len();
        let total = self.state.shown_total();
        let searching = !self.query.trim().is_empty();
        let focused = self.focus.is_focused(window);
        let who = self.state.account.as_ref().map(|account| account.name().to_owned()).unwrap_or_default();
        let now = Utc::now();
        div()
            .w(self.sidebar_width)
            .h_full()
            .flex_none()
            .flex()
            .flex_col()
            .bg(colour.panel)
            .border_r_1()
            .border_color(colour.border_weak)
            .child(
                div()
                    .px(theme.size.s16)
                    .pt(theme.size.s16)
                    .pb(theme.size.s12)
                    .flex()
                    .items_center()
                    .gap(theme.size.s12)
                    .child(img(self.mark.clone()).flex_none().size(theme.size.mark))
                    .child(
                        div()
                            .flex()
                            .flex_col()
                            .min_w_0()
                            .child(div().font_family(theme.heading_font.clone()).text_size(theme.size.body).text_color(colour.text_strong).font_weight(FontWeight::SEMIBOLD).child("Galaius"))
                            .child(div().truncate().text_size(theme.size.caption).text_color(colour.text_weak).child(who)),
                    )
                    .child(div().flex_1())
                    .child({
                        let words = self.language.new_conversation();
                        self.button("new", "", false).px(px(12.0)).child(self.icon(IconName::Plus, 18.0, colour.text)).tooltip(move |_, cx| cx.new(|_| Words(words.into(), px(0.0))).into()).on_click(cx.listener(|view, _: &ClickEvent, window, cx| view.begin(window, cx)))
                    }),
            )
            .child(
                div()
                    .px(theme.size.s16)
                    .pb(theme.size.s8)
                    .flex()
                    .gap(theme.size.s8)
                    .text_size(theme.size.caption)
                    .text_color(colour.text_weak)
                    .children(self.state.project.as_ref().map(|project| {
                        // One project's: its name, and the way back to all of his.
                        let every = self.language.every_conversation();
                        div().id("every").flex().items_center().gap(theme.size.s4).cursor_pointer().text_color(colour.primary_text).child(self.icon(IconName::ChevronLeft, 12.0, colour.primary_text)).child(project.name.clone())
                            .tooltip(move |_, cx| cx.new(|_| Words(every.into(), px(0.0))).into())
                            .on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.list_of(None, cx)))
                    }))
                    .when(self.state.project.is_none(), |line| line.child(self.language.conversations()))
                    // A failed read is said on this one line (the rows keep their place), its full words on hover.
                    .when_some(self.state.list_error.as_ref(), |line, error| {
                        let words = fill(self.language.not_updated(), error_words(error, false, self.language));
                        line.child(div().id("list-error").flex_1().min_w_0().truncate().text_color(colour.warning).child(words.clone()).tooltip(move |_, cx| cx.new(|_| Words(words.clone(), px(0.0))).into()))
                    })
                    .when(self.state.list_error.is_none(), |line| line.child(div().flex_1()))
                    // Under a search: what it found of the whole list; else every row he has (read or not yet).
                    // No number before the server's: never « 0 », then the rows read, then the whole count (visual-critic e2b7f56c).
                    .child(match (searching, total) {
                        (_, Some(total)) => total.to_string(),
                        (true, None) => "…".into(),
                        (false, None) => String::new(),
                    }),
            )
            .child(div().px(theme.size.s16).pb(theme.size.s8).child(Input::new(&self.search).large().min_h(px(44.0)).cleanable(true)))
            .child(
                div()
                    .relative()
                    .flex_1()
                    .w_full()
                    .child(
                        uniform_list(
                            "conversations",
                            count,
                            cx.processor(move |view, range: std::ops::Range<usize>, _window, cx| {
                                // Near the last row read, the page under it is asked.
                                if range.end + PAGE_AHEAD >= count {
                                    let more = view.state.want_more();
                                    view.run(more, cx);
                                }
                                let rows: Vec<Conversation> = view.state.shown().get(range.clone()).unwrap_or_default().iter().map(|row| (*row).clone()).collect();
                                // A search's rows ease in as the server's answer comes (keyed by its words: each answer plays once).
                                let found = view.state.found.as_ref().filter(|(query, _, _)| *query == view.state.query).map(|(query, _, _)| query.clone());
                                rows.iter()
                                    .zip(range)
                                    .map(|(row, index)| match &found {
                                        Some(query) => {
                                            let key = format!("found-{query}-{}", row.run_id);
                                            let drawn = view.row(index, row, now, focused, cx);
                                            view.arriving(key, drawn).into_any_element()
                                        }
                                        None => view.row(index, row, now, focused, cx).into_any_element(),
                                    })
                                    .collect::<Vec<_>>()
                            }),
                        )
                        .track_scroll(&self.rows)
                        .size_full()
                        .pb(theme.size.s8),
                    )
                    .child(Scrollbar::vertical(&self.rows))
                    // Nothing read yet: the rows' places, so the list never opens blank.
                    .when(count == 0 && !searching && self.listed_after.is_none() && self.state.conversations.is_empty(), |pane| {
                        pane.child(self.places(ROW_HEIGHT).absolute().top_0())
                    })
                    // The server is asked: said, never an empty list with a count of 0.
                    .when(self.state.searching(), |pane| {
                        pane.child(div().absolute().top(theme.size.s16).w_full().flex().justify_center().child(self.arriving("pill-search", self.pill(self.language.searching()))))
                    })
                    .when(count == 0 && searching && self.state.found.is_some(), |pane| {
                        pane.child(div().absolute().top(theme.size.s16).w_full().px(theme.size.s16).text_color(colour.text_weak).child(fill(self.language.none_found(), self.query.trim())))
                    })
                    // The page under the read rows, on its way.
                    .when(self.state.reading_more, |pane| {
                        pane.child(div().absolute().bottom(theme.size.s8).w_full().flex().justify_center().child(self.arriving("pill-more", self.pill(self.language.loading_more()))))
                    })
                    // While he points at the list, its rows stay where they are.
                    .id("list-pane")
                    .on_hover(cx.listener(|view, hovered: &bool, _, _| view.pointing = *hovered)),
            )
    }

    /// Who speaks at `index` when the speaker changes there: « Vous » or « Agent », and the time.
    fn turn(&self, index: usize) -> Option<(bool, String)> {
        let item = self.state.lines.get(index)?;
        let mine = item.kind == ItemKind::Sent;
        let previous = index.checked_sub(1).and_then(|before| self.state.lines.get(before));
        if previous.is_some_and(|before| (before.kind == ItemKind::Sent) == mine) {
            return None;
        }
        let at = DateTime::<Utc>::from_timestamp(item.at as i64, 0).map(|at| at.with_timezone(&chrono::Local).format("%H:%M").to_string()).unwrap_or_default();
        Some((mine, at))
    }

    /// Words that read as a document: markdown drawn (headings, lists, code, links), each line where it was written,
    /// selectable.
    fn prose(&self, index: usize, text: &str) -> TextView {
        TextView::markdown(("line", self.state.line_key(index)), faithful(&reader_text(text))).selectable(true)
    }

    /// How the pane is shared at this frame: the drawer's room, the column sliding to its place beside it over `ENTER`
    /// (its width never changes with the drawer: `room::share`), at once when the pane itself was resized.
    pub(crate) fn shown_room(&mut self, pane: f32, window: &mut Window) -> Room {
        let target = room::share(pane, self.drawer.as_ref().is_some_and(|drawer| !drawer.closing));
        let width = |room: &Room| pane - room.left - room.right;
        let resized = std::mem::replace(&mut self.pane_was, pane) != pane;
        if (width(&target) - width(&self.room)).abs() > 0.5 {
            // A new column width (the pane resized): every row measured again.
            self.lines.remeasure_items(0..self.lines.item_count());
        }
        if resized {
            self.slide = None;
        } else if (target.left - self.room.left).abs() > 0.5 && self.slide.is_none_or(|(_, to, _)| to != target.left) {
            self.slide = Some((self.room.left, target.left, self.clock));
        }
        let room = match self.slide {
            Some((from, to, since)) if self.progress(since, ENTER) < 1.0 => {
                window.request_animation_frame();
                let left = from + (to - from) * ease_out_cubic(self.progress(since, ENTER));
                Room { left, right: pane - left - width(&target), ..target }
            }
            _ => {
                self.slide = None;
                target
            }
        };
        self.room = room;
        room
    }

    /// One frame of the glide to the stream's end: a quarter of the way left (3 px at least), then following the end again;
    /// his own scroll up ends it where he put it.
    fn glide_on(&mut self, window: &mut Window) {
        let Some(frames) = self.glide else { return };
        let at = -self.lines.scroll_px_offset_for_scrollbar().y;
        let left = self.lines.max_offset_for_scrollbar().y - at;
        // The new block is measured at the layout after it came: never ended before that.
        if left <= px(0.5) && frames >= 2 {
            self.glide = None;
            self.lines.set_follow_mode(FollowMode::Tail);
            return;
        }
        let step = (left * 0.25).max(px(3.0)).min(left.max(px(0.0)));
        self.lines.scroll_by(step);
        self.glide = Some(frames.saturating_add(1));
        window.request_animation_frame();
    }

    /// How far a motion begun at `since` (the view's clock) is through `length`, 0 to 1.
    fn progress(&self, since: Duration, length: Duration) -> f32 {
        (self.clock.saturating_sub(since).as_secs_f32() / length.as_secs_f32()).min(1.0)
    }

    /// The column's insets as the pane is shared at this frame.
    fn column(&self) -> (Pixels, Pixels) {
        (px(self.room.left), px(self.room.right))
    }

    /// A speaker's face: his initials on the primary colour, the agent's the platform's mark (who speaks reads before the
    /// name does, as in a chat app).
    fn avatar(&self, mine: bool) -> Div {
        let colour = &self.theme.colour;
        let face = div().flex_none().size(px(24.0)).rounded_full().flex().items_center().justify_center();
        if !mine {
            return face.bg(colour.raised).border_1().border_color(colour.border_weak).child(img(self.mark.clone()).size(px(16.0)));
        }
        let name = self.state.account.as_ref().map(|account| account.name().to_owned()).unwrap_or_default();
        let initials: String = name.split(|letter: char| !letter.is_alphanumeric()).filter(|part| !part.is_empty()).take(2).filter_map(|part| part.chars().next()).flat_map(char::to_uppercase).collect();
        face.bg(colour.primary).text_color(colour.on_primary).text_size(px(10.0)).font_weight(FontWeight::BOLD).child(if initials.is_empty() { "V".to_owned() } else { initials })
    }

    /// Who speaks, over a turn's first row.
    fn speaker(&self, index: usize, block: Div) -> Div {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        match self.turn(index) {
            Some((mine, at)) => block.pt(theme.size.s16).child(
                div()
                    .flex()
                    .gap(theme.size.s8)
                    .items_center()
                    .child(self.avatar(mine))
                    .child(div().font_family(theme.heading_font.clone()).text_color(colour.text_strong).font_weight(FontWeight::BOLD).child(if mine { self.language.you() } else { self.language.agent() }))
                    .child(div().text_size(theme.size.caption).text_color(colour.text_weak).child(at)),
            ),
            None => block,
        }
    }

    /// The work starting at line `first` folded, or opened.
    fn fold(&mut self, first: usize, open: bool, cx: &mut Context<Self>) {
        self.folds.insert(self.state.line_key(first), !open);
        self.rows_changed(false);
        cx.notify();
    }

    /// The head of an answer's work: how many steps and how long, or what the agent does now; a press opens it in place.
    fn work(&self, first: usize, end: usize, open: bool, cx: &mut Context<Self>) -> AnyElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let lines = &self.state.lines[first..end];
        let count = lines.iter().filter(|line| line.kind == ItemKind::Step).count();
        let going = self.open_at_work() && !self.state.lines[end..].iter().any(|line| line.kind != ItemKind::Said);
        let span = lines.last().map_or(0.0, |last| last.at - lines[0].at);
        let head = [Some(self.language.work().to_owned()), Some(self.language.counted(count, self.language.one_step(), self.language.steps())), (!going && span >= 1.0).then(|| lasted(span as i64, self.language))];
        // Folded while it goes on: its latest words say where it stands (open, its last line does).
        let now = (going && !open).then(|| lines.iter().rev().map(step_words).find(|words| !words.is_empty()).unwrap_or_default());
        let (left, right) = self.column();
        let block = div().w_full().pl(left).pr(right).py(theme.size.s4).flex().flex_col().gap(theme.size.s4);
        self.speaker(first, block)
            .child(
                div()
                    .id(("work", self.state.line_key(first)))
                    .w_full()
                    .flex()
                    .items_center()
                    .gap(theme.size.s8)
                    .py(theme.size.s4)
                    .text_size(theme.size.caption)
                    .line_height(theme.size.caption_line)
                    .text_color(colour.text_weak)
                    .cursor_pointer()
                    .hover(|style| style.text_color(colour.text_strong))
                    .on_click(cx.listener(move |view, _: &ClickEvent, _, cx| view.fold(first, open, cx)))
                    .child(self.icon(if open { IconName::ChevronDown } else { IconName::ChevronRight }, 14.0, colour.text_weak))
                    .child(div().flex_none().font_weight(FontWeight::MEDIUM).child(head.into_iter().flatten().collect::<Vec<_>>().join(" · ")))
                    .when(going, |row| row.child(div().flex_none().size(px(7.0)).rounded_full().bg(colour.success)))
                    .children(now.map(|now| div().flex_1().min_w_0().truncate().child(plain(&now)))),
            )
            // Folded, the files its steps made stay in sight.
            .when(!open, |block| block.children(self.media(lines.iter().flat_map(|step| &step.media).filter(|media| media.kind == api::MediaKind::File), cx)))
            .into_any_element()
    }

    /// The steps of one kind in a row, inside an open work: the tool, how many, and what the last one is for, in the agent's
    /// own words; a press shows each of them whole in the drawer beside the stream.
    fn steps(&self, first: usize, end: usize, cx: &mut Context<Self>) -> AnyElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let steps = &self.state.lines[first..end];
        let Some(last) = steps.last() else { return Empty.into_any_element() };
        let key = self.state.line_key(first);
        let shown = self.drawer.as_ref().is_some_and(|drawer| drawer.key == key && !drawer.closing);
        let at_work = end == self.state.lines.len() && self.open_at_work();
        let (left, right) = self.column();
        let worded = !last.text.trim().is_empty();
        div()
            .w_full()
            .pl(left)
            .pr(right)
            .flex()
            .flex_col()
            .gap(theme.size.s4)
            .child(
                div()
                    .id(("steps", key))
                    .w_full()
                    .flex()
                    .items_center()
                    .gap(theme.size.s8)
                    .px(theme.size.s4)
                    .py(theme.size.s4)
                    .rounded(theme.size.radius_control)
                    .text_size(theme.size.caption)
                    .line_height(theme.size.caption_line)
                    .cursor_pointer()
                    .when(shown, |row| row.bg(colour.primary_ground))
                    .hover(|style| style.bg(colour.hover))
                    .on_click(cx.listener(move |view, _: &ClickEvent, _, cx| view.toggle_drawer(first, end, cx)))
                    .child(div().flex_none().size(px(7.0)).rounded_full().bg(if at_work { colour.success } else { colour.border }))
                    .child(div().flex_none().font_weight(FontWeight::BOLD).text_color(colour.text).child(tool_words(last.tool.as_deref(), self.language)))
                    .when(steps.len() > 1, |row| row.child(div().flex_none().text_color(colour.text_weak).child(format!("×{}", steps.len()))))
                    // The agent's sentence in the reading face; what a silent step acts on in the code face.
                    .child(div().flex_1().min_w_0().truncate().font_family(if worded { theme.body_font.clone() } else { theme.code_font.clone() }).text_color(colour.text_weak).child(step_words(last))),
            )
            .children(self.media(steps.iter().flat_map(|step| &step.media).filter(|media| media.kind == api::MediaKind::File), cx))
            .into_any_element()
    }

    /// The key that copies an answer, on its first line; pressed, it says so.
    fn copy_key(&self, index: usize, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let key = self.state.line_key(index);
        let copied = self.copied_line == Some(key);
        let (icon, words) = if copied { (IconName::Check, self.language.copied_answer()) } else { (IconName::Copy, self.language.copy_answer()) };
        div()
            .id(("copy", key))
            .flex()
            .items_center()
            .gap(size.s4)
            .px(size.s8)
            .py(size.s4)
            .rounded(size.radius_control)
            .text_size(size.caption)
            .text_color(colour.text_weak)
            .cursor_pointer()
            .hover(move |style| style.bg(colour.hover).text_color(colour.text_strong))
            .child(self.icon(icon, 14.0, if copied { colour.success } else { colour.text_weak }))
            .child(words)
            .on_click(cx.listener(move |view, _: &ClickEvent, _, cx| {
                let Some(line) = view.state.lines.get(index) else { return };
                cx.write_to_clipboard(ClipboardItem::new_string(line.text.clone()));
                view.copied_line = Some(key);
                cx.notify();
                cx.spawn(async move |view, cx| {
                    cx.background_executor().timer(SAID_COPIED).await;
                    let _ = view.update(cx, |view, cx| {
                        view.copied_line = view.copied_line.filter(|held| *held != key);
                        cx.notify();
                    });
                })
                .detach();
            }))
    }

    /// A step: its tool and words on one row; a press floats its whole input under it (nothing around it moves).
    fn step(&self, index: usize, item: &TranscriptItem, cx: &mut Context<Self>) -> Div {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let open = self.open_steps.contains(&index);
        let whole = step_whole(item);
        // Only its row opens and closes it: the card beside the row is no part of it, so a press, a drag or a
        // double-click in the card selects its words (the window's selection sees every press there).
        let row = div()
            .id(("step", self.state.line_key(index)))
            .w_full()
            .flex()
            .items_center()
            .gap(theme.size.s8)
            .px(theme.size.s4)
            .rounded(theme.size.radius_control)
            .cursor_pointer()
            .hover(|style| style.bg(colour.hover))
            .on_click(cx.listener(move |view, _: &ClickEvent, _, cx| {
                if view.closed_step.take().is_some_and(|(closed, at)| closed == index && at.elapsed() < Duration::from_millis(800)) {
                    return;
                }
                if !view.open_steps.remove(&index) {
                    view.open_steps.clear();
                    view.open_steps.insert(index);
                }
                cx.notify();
            }))
            .child(div().flex_none().text_color(colour.info).font_weight(FontWeight::MEDIUM).child(tool_words(item.tool.as_deref(), self.language)))
            // What the step is for (its own words) reads as prose; only its raw input reads as code.
            .child(div().flex_1().min_w_0().truncate().font_family(if item.text.trim().is_empty() { theme.code_font.clone() } else { theme.body_font.clone() }).text_color(colour.text_weak).child(step_words(item)));
        div()
            .w_full()
            .text_size(theme.size.caption)
            .line_height(theme.size.caption_line)
            .child(row)
            // Opened, its whole input floats over what is under it: nothing around it moves (visual-critic 3b65b9a3 N1).
            .when(open && !whole.is_empty(), |step| {
                step.child(
                    div().absolute().top_full().left(px(16.0)).h(px(0.0)).child(
                        deferred(
                            anchored().snap_to_window_with_margin(px(8.0)).child(
                                div()
                                    .id(("step-whole", self.state.line_key(index)))
                                    .occlude()
                                    .mt(theme.size.s4)
                                    // Held to the conversation's pane: at the narrowest window it never spreads over the list.
                                    .max_w(self.card_width())
                                    .max_h(px(360.0))
                                    .overflow_y_scroll()
                                    .p(theme.size.s12)
                                    .rounded(theme.size.radius_container)
                                    .bg(colour.panel)
                                    .border_1()
                                    .border_color(colour.border)
                                    .shadow_lg()
                                    .text_size(theme.size.caption)
                                    .on_mouse_down_out(cx.listener(move |view, _: &MouseDownEvent, _, cx| {
                                        view.open_steps.remove(&index);
                                        view.closed_step = Some((index, Instant::now()));
                                        cx.notify();
                                    }))
                                    .child(self.step_card(index, item, &whole)),
                            ),
                        )
                        .with_priority(1),
                    ),
                )
            })
            .relative()
    }

    /// A step's card: why it runs in words, what it acts on as code, its other fields named; an input that reads as no
    /// fields stays whole as code (visual-critic e2b7f56c: the raw call was shown).
    fn step_card(&self, index: usize, item: &TranscriptItem, whole: &str) -> AnyElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let key = self.state.line_key(index);
        let Some(fields) = Fields::read(&item.input) else {
            return TextView::markdown(("step-whole-text", key), format!("```\n{whole}\n```")).selectable(true).into_any_element();
        };
        div()
            .flex()
            .flex_col()
            .gap(theme.size.s8)
            .child(div().flex().gap(theme.size.s8).items_baseline().child(div().font_weight(FontWeight::BOLD).text_color(colour.info).child(tool_words(item.tool.as_deref(), self.language))).when_some(
                fields.why.clone(),
                |head, why| head.child(div().text_size(theme.size.body).text_color(colour.text_strong).child(why)),
            ))
            .when_some(fields.main.clone(), |card, main| card.child(TextView::markdown(("step-main", key), format!("```\n{main}\n```")).selectable(true)))
            .children(fields.rest.iter().enumerate().map(|(at, (name, value))| {
                div()
                    .flex()
                    .gap(theme.size.s8)
                    .child(div().flex_none().w(px(96.0)).text_color(colour.text_weak).child(step::name_words(name)))
                    .child(div().flex_1().min_w_0().font_family(theme.code_font.clone()).text_color(colour.text).child(TextView::markdown(("step-field", key * 64 + at), faithful(value)).selectable(true)))
            }))
            .into_any_element()
    }

    /// One row of the drawer: a step on the rail (its dot), or the agent's words between steps, read in full.
    fn drawer_row(&self, index: usize, cx: &mut Context<Self>) -> AnyElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let Some(item) = self.state.lines.get(index) else { return Empty.into_any_element() };
        let is_step = item.kind == ItemKind::Step;
        let rail = div().absolute().top_0().bottom_0().left(px(15.0)).w(px(1.0)).bg(colour.border_weak);
        let row = div().id(("drawer-line", self.state.line_key(index))).relative().w_full().pl(px(32.0)).pr(theme.size.s16).child(rail);
        let row = if is_step {
            row.py(px(3.0)).child(div().absolute().top(px(9.0)).left(px(12.0)).size(px(7.0)).rounded_full().bg(colour.info)).child(self.step(index, item, cx)).children(self.media(item.media.iter(), cx))
        } else {
            row.py(theme.size.s8).text_color(colour.text).child(self.prose(index, &item.text))
        };
        // A step arriving live fades in, as in the stream.
        if index >= self.arrived_from {
            row.with_animation(("drawer-arrive", self.state.line_key(index)), Animation::new(FADE).with_easing(ease_out_cubic), |row, delta| row.opacity(delta)).into_any_element()
        } else {
            row.into_any_element()
        }
    }

    /// The drawer beside the stream: the group's count and tools, a way to close it, and each of its steps and the agent's
    /// words between them in a list of its own. It slides in from the right as it fades in, and back out.
    fn drawer(&self, width: Pixels, over: bool, cx: &mut Context<Self>) -> Option<AnyElement> {
        let drawer = self.drawer.as_ref()?;
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let (first, end) = drawer.range;
        let steps = self.state.lines.get(first..end)?;
        let (count, tools) = shown::summary(steps, |tool| tool_words(tool, self.language));
        let at_work = end == self.state.lines.len() && self.open_at_work();
        let said = steps.len() - count;
        let messages = (said > 0).then(|| self.language.counted(said, self.language.one_message(), self.language.messages()));
        let caption = [Some(tools), messages, at_work.then(|| self.language.going_on().to_owned())].into_iter().flatten().collect::<Vec<_>>().join(" · ");
        let panel = div()
            .id("drawer")
            .occlude()
            .absolute()
            .top_0()
            .bottom_0()
            .right_0()
            .w(width)
            .flex()
            .flex_col()
            .bg(colour.panel)
            .border_l_1()
            .border_color(colour.border_weak)
            .when(!over, |panel| panel.rounded_tl(theme.size.radius_shell))
            .shadow_lg()
            .child(
                div()
                    .flex_none()
                    .flex()
                    .items_center()
                    .gap(theme.size.s12)
                    .pl(theme.size.s16)
                    .pr(theme.size.s8)
                    .py(theme.size.s12)
                    .border_b_1()
                    .border_color(colour.border_weak)
                    .child(
                        div()
                            .flex_1()
                            .min_w_0()
                            .flex()
                            .flex_col()
                            .child(div().font_family(theme.heading_font.clone()).font_weight(FontWeight::BOLD).text_color(colour.text_strong).child(self.language.counted(count, self.language.one_step(), self.language.steps())))
                            .child(div().truncate().text_size(theme.size.caption).text_color(if at_work { colour.primary_text } else { colour.text_weak }).child(caption)),
                    )
                    .child(
                        div()
                            .id("drawer-close")
                            .flex_none()
                            .size(px(44.0))
                            .flex()
                            .items_center()
                            .justify_center()
                            .rounded(theme.size.radius_control)
                            .text_color(colour.text_weak)
                            .cursor_pointer()
                            .hover(|style| style.bg(colour.hover).text_color(colour.text_strong))
                            .tooltip({
                                let close = self.language.close();
                                move |_, cx| cx.new(|_| Words(close.into(), px(0.0))).into()
                            })
                            .on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.close_drawer(cx)))
                            .child(self.icon(IconName::Close, 16.0, colour.text_weak)),
                    ),
            )
            .child(
                div()
                    .relative()
                    .flex_1()
                    .min_h_0()
                    .child(
                        list(
                            drawer.list.clone(),
                            cx.processor(|view, at: usize, _window, cx| match view.drawer.as_ref() {
                                Some(drawer) => {
                                    let line = drawer.range.0 + at;
                                    view.read_pictures(line, cx);
                                    view.drawer_row(line, cx)
                                }
                                None => Empty.into_any_element(),
                            }),
                        )
                        .size_full()
                        .py(theme.size.s8),
                    )
                    .child(Scrollbar::vertical(&drawer.list)),
            );
        let slide = TRAVEL * 1.5;
        // Shown as far as its motion is on the view's clock (closing: from shown to gone).
        let delta = ease_out_cubic(self.progress(drawer.since, if drawer.closing { EXIT } else { ENTER }));
        let shown = if drawer.closing { 1.0 - delta } else { delta };
        Some(panel.opacity(shown).right(px(-slide * (1.0 - shown))).into_any_element())
    }

    /// Line `index`; `within` an open work, it reads as one of its rows: smaller, and named by the work's head.
    fn line(&self, index: usize, within: bool, cx: &mut Context<Self>) -> AnyElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let Some(item) = self.state.lines.get(index) else { return div().into_any_element() };
        let mine = item.kind == ItemKind::Sent;
        let (left, right) = self.column();
        let block = div().w_full().pl(left).pr(right).py(theme.size.s4).flex().flex_col().when(mine, |block| block.items_end()).gap(theme.size.s4);
        let block = if within { block } else { self.speaker(index, block) };
        let body = match item.kind {
            ItemKind::Sent => div()
                .max_w(px(640.0))
                .px(theme.size.s12)
                .py(theme.size.s8)
                .rounded(theme.size.radius_container)
                .bg(colour.primary_ground)
                .border_1()
                .border_color(colour.primary_border)
                .text_color(colour.text_strong)
                .child(self.prose(index, &item.text))
                .into_any_element(),
            // The last word of a turn is its anchor: drawn as the answer it is.
            // The turn's answer is its anchor: a card of its own, larger words, named (visual-critic 7595fe80: nothing stood out).
            ItemKind::Final => div()
                .w_full()
                .mt(theme.size.s8)
                .px(theme.size.s24)
                .py(theme.size.s16)
                .rounded(theme.size.radius_shell)
                .bg(colour.panel)
                .border_1()
                .border_color(colour.primary_border)
                .shadow_md()
                .flex()
                .flex_col()
                .gap(theme.size.s8)
                .child(
                    div()
                        .flex()
                        .items_center()
                        .gap(theme.size.s8)
                        .child(div().size(px(8.0)).rounded_full().bg(colour.primary))
                        .child(div().font_family(theme.heading_font.clone()).font_weight(FontWeight::BOLD).text_size(theme.size.caption).text_color(colour.primary_text).child(self.language.answer()))
                        .child(div().flex_1())
                        .child(self.copy_key(index, cx)),
                )
                .child(div().text_size(theme.size.body).line_height(theme.size.body_line).text_color(colour.text_strong).child(self.prose(index, &item.text)))
                // Its frame eases in (once per answer): words seen streaming become the card without a cut.
                .with_animation(("final", self.state.line_key(index)), Animation::new(ENTER).with_easing(ease_out_cubic), |card, delta| card.opacity(0.5 + 0.5 * delta))
                .into_any_element(),
            // At the answer card's size: a live answer becoming the card never re-wraps (visual-critic 02b78485 #4).
            ItemKind::Said | ItemKind::Stated if within => div().w_full().pl(theme.size.s4).text_color(colour.text).child(self.prose(index, &item.text)).into_any_element(),
            ItemKind::Said | ItemKind::Stated => div().w_full().text_size(theme.size.body).line_height(theme.size.body_line).text_color(colour.text).child(self.prose(index, &item.text)).into_any_element(),
            ItemKind::Step => self.step(index, item, cx).into_any_element(),
            ItemKind::Error => div().w_full().px(theme.size.s12).py(theme.size.s8).rounded(theme.size.radius_control).bg(colour.danger_ground).text_color(colour.danger).child(self.prose(index, &item.text)).into_any_element(),
            ItemKind::Check => div().text_size(theme.size.caption).text_color(colour.text_weak).child(check_words(&item.text, self.language)).into_any_element(),
            ItemKind::Compacted | ItemKind::Other => div().text_size(theme.size.caption).text_color(colour.text_weak).italic().child(item.text.clone()).into_any_element(),
        };
        // Right-click: its words to the clipboard (a step: its whole input).
        let copied = if item.kind == ItemKind::Step { step_whole(item) } else { item.text.clone() };
        let key = self.state.line_key(index);
        let copy = self.language.copy();
        let block = block.id(("line", key)).child(body).children(self.media(item.media.iter(), cx)).context_menu(move |menu, _, _| {
            let copied = copied.clone();
            menu.item(PopupMenuItem::new(copy).on_click(move |_, _, cx| cx.write_to_clipboard(ClipboardItem::new_string(copied.clone()))))
        });
        // A line arriving live fades in (once: its key keeps the animation's state); the ones there at opening are just there.
        if index >= self.arrived_from {
            block.with_animation(("arrive", key), Animation::new(FADE).with_easing(ease_out_quint()), |block, delta| block.opacity(delta)).into_any_element()
        } else {
            block.into_any_element()
        }
    }

    fn live_words(&self) -> (Rgba, String, Option<String>) {
        let (colour, language) = (&self.theme.colour, self.language);
        match &self.state.live {
            Live::Opening => (colour.text_weak, language.opening().into(), None),
            Live::Following => (colour.success, language.live().into(), None),
            Live::Retrying(why) => (colour.warning, language.reconnecting().into(), Some(error_words(why, false, language))),
            Live::Stopped(why) => (colour.danger, language.cut().into(), Some(error_words(why, false, language))),
        }
    }

    /// The first screen: his conversations beside the open one.
    fn conversations(&mut self, body: Div, window: &mut Window, cx: &mut Context<Self>) -> Div {
        let theme = self.theme.clone();
        body
            .child(Pane::cached(&self.list_pane, StyleRefinement::default().w(self.sidebar_width).h_full().flex_none()))
            // The list's edge: dragged, it sets the list's width.
            .child(
                div()
                    .id("list-edge")
                    .w(px(6.0))
                    .ml(px(-3.0))
                    .h_full()
                    .flex_none()
                    .cursor(CursorStyle::ResizeColumn)
                    .hover(|style| style.bg(theme.colour.border_weak))
                    .on_drag(EdgeDrag, |drag, _, _, cx| cx.new(|_| drag.clone())),
            )
            .child(self.conversation(window, cx))
            .on_drag_move(cx.listener(|view, event: &DragMoveEvent<EdgeDrag>, _, cx| {
                view.sidebar_width = (event.event.position.x - px(RAIL_WIDTH)).clamp(px(SIDEBAR_RANGE.0), px(SIDEBAR_RANGE.1));
                cx.notify();
            }))
    }

    /// What waits on him, and the one he reads beside it, in the conversation's place.
    fn waiting_beside(&self, body: Div) -> Div {
        let colour = self.theme.colour;
        let read = match &self.read {
            Some(opened) => opened.clone().into_any_element(),
            None => div().size_full().flex().items_center().justify_center().text_color(colour.text_weak).child(self.language.choose_item()).into_any_element(),
        };
        body.child(div().flex_none().w(self.sidebar_width).h_full().flex().bg(colour.panel).border_r_1().border_color(colour.border_weak).child(self.for_you.clone())).child(div().flex_1().min_w_0().h_full().child(read))
    }

    fn conversation(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        if self.lines.is_following_tail() {
            self.unseen = 0;
        }
        let (theme, colour) = (self.theme.clone(), self.theme.colour);
        if let (None, Some(project)) = (&self.state.selected, self.state.project.clone()) {
            return self.starting(&project.name, window, cx);
        }
        let Some(open) = self.state.selected_conversation().cloned() else {
            let pane = div().flex_1().flex().items_center().justify_center().text_color(colour.text_weak);
            return match (&self.state.phase, self.state.conversations.is_empty()) {
                (Phase::Starting, _) => pane.child(self.pill(self.language.connecting())),
                (_, true) if self.listed_after.is_none() => pane.child(self.pill(self.language.reading())),
                (_, true) => pane.child(self.language.no_conversation()),
                (_, false) => pane.flex_col().gap(theme.size.s16).child(self.language.choose()).child(self.button("begin", self.language.new_conversation(), true).on_click(cx.listener(|view, _: &ClickEvent, window, cx| view.begin(window, cx)))),
            }
            .into_any_element();
        };
        let state = self.state.state_of(&open, Utc::now());
        let ended = state.ended();
        let (live_colour, live, why) = self.live_words();
        let place = open.machine_name.clone().map(|name| format!(" · {name}")).unwrap_or_default();
        let asked = whole_ask(&open.title, &self.state.lines);
        let title = open.title.clone();
        // The pane's share: the reading column, and the drawer beside it (its rows measured again when the column moves).
        let pane = f32::from(self.pane_width);
        let room = self.shown_room(pane, window);
        let drawer = self.drawer(px(room.drawer.max(room::DRAWER.0.min(pane))), room.over, cx);
        let title_key = SharedString::from(format!("title-{}", open.run_id));
        div()
            .flex_1()
            .min_w_0()
            .h_full()
            .flex()
            .flex_col()
            .child(
                div()
                    .px(theme.size.s24)
                    .py(theme.size.s16)
                    .flex()
                    .items_center()
                    .gap(theme.size.s12)
                    .border_b_1()
                    .border_color(colour.border_weak)
                    .child(self.dot(state))
                    .child(
                        div()
                            .flex()
                            .flex_col()
                            .flex_1()
                            .min_w_0()
                            // The title is known from its row: there from the press's frame, easing to full strength (from
                            // nothing, the pane read as titleless: visual-critic e2b7f56c).
                            .with_animation(title_key, Animation::new(ENTER).with_easing(ease_out_cubic), |title, delta| title.opacity(0.6 + 0.4 * delta))
                            .child(
                                div()
                                    .id("title")
                                    .truncate()
                                    .font_family(theme.heading_font.clone())
                                    .text_size(theme.size.heading)
                                    .line_height(theme.size.heading_line)
                                    .text_color(colour.text_strong)
                                    .child(title)
                                    // A name is its ask's first words (the platform's rule: 48 characters, whole words); the whole ask
                                    // on hover, opened under the title (visual-critic 3b65b9a3 #10).
                                    .when_some(asked, |title, asked| {
                                        let below = theme.size.heading_line + theme.size.caption_line;
                                        title.tooltip(move |_, cx| cx.new(|_| Words(asked.clone(), below)).into())
                                    }),
                            )
                            .child({
                                // Just sent to an ended run: taken up, until the agent's first line or the list says so.
                                let resuming = (self.sending && ended) || self.sent_at.as_ref().is_some_and(|(run, at, held)| {
                                    *run == open.run_id && at.elapsed() < RESUME_WAIT && ended && held.is_none_or(|held| self.state.lines.iter().skip(held).all(|line| line.kind == ItemKind::Sent))
                                });
                                let (tint, word) = if resuming { (colour.success, self.language.resuming()) } else { (colour.text_weak, state_words(state, self.language)) };
                                div().text_size(theme.size.caption).text_color(tint).child(format!("{word}{place}"))
                            }),
                    )
                    .when(!ended, |header| header.child(
                        div()
                            .id("live")
                            .flex_none()
                            .flex()
                            .items_center()
                            .gap(theme.size.s8)
                            .px(theme.size.s12)
                            .py(theme.size.s4)
                            .rounded_full()
                            .bg(colour.raised)
                            .text_size(theme.size.caption)
                            .text_color(live_colour)
                            .child(div().size(px(8.0)).rounded_full().bg(live_colour))
                            .child(live)
                            .when_some(why, |chip, why| chip.tooltip(move |_, cx| cx.new(|_| Words(why.clone(), px(0.0))).into())),
                    )
                    .child({
                        let stopping = self.stopping.as_deref() == Some(open.run_id.as_str());
                        let words = if stopping { self.language.stopping() } else { self.language.stop() };
                        self.button("stop", words, false).when(stopping || self.state.channel.is_none(), |key| key.opacity(0.4)).on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.stop(cx)))
                    })),
            )
            // The stream and the box under it; the drawer beside both, down to the window's edge (visual-critic e2b7f56c:
            // it stopped 60 px above it, over the box's band).
            .child(
                div().relative().flex_1().min_h_0().w_full().flex().flex_col().child(
                    Pane::cached(&self.stream_pane, StyleRefinement::default().flex_1().w_full().min_h_0()),
                )
                .children(self.pending_bubble())
                .child(self.composer_bar(cx))
                // The group's steps, beside the stream (over it only in a pane too narrow for both).
                .children(drawer),
            )
            .into_any_element()
    }

    /// The open conversation's lines, and what is said over them.
    fn stream(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        self.glide_on(window);
        let (theme, colour) = (self.theme.clone(), self.theme.colour);
        // Its content coming in, rising as it fades (on the view's clock: a slow frame never skips it).
        let entering = ease_out_cubic(self.progress(self.entered_since, ENTER));
        let unseen = self.unseen;
        let opening = self.state.live == Live::Opening;
        let empty = self.state.lines.is_empty();
        // Its lines unread (stopped, or tried again meanwhile): said, never an empty pane (visual-critic 7595fe80).
        let unread = match (&self.state.live, self.state.selected_conversation()) {
            (Live::Stopped(why) | Live::Retrying(why), Some(open)) if empty => Some((open.run_id.clone(), unread_words(open, why, self.language))),
            _ => None,
        };
        let history = self.state.history.clone();
        div()
            .relative()
            .size_full()
            .overflow_hidden()
            // His own scroll ends a glide where he put it.
            .on_scroll(cx.listener(|view, _: &ScrollEvent, _, _| view.glide = None))
            .child(
                // Its content comes in rising as it fades in (keyed by each coming in: it plays once; visual-critic
                // 7595fe80: keyed by the conversation, it had played out before lines read later arrived).
                div()
                    .size_full()
                    .opacity(entering).top(px(TRAVEL * (1.0 - entering)))
                    .child(
                        list(
                            self.lines.clone(),
                            cx.processor(|view, index: usize, _window, cx| {
                                let Some(row) = view.rows_shown.get(index).copied() else { return Empty.into_any_element() };
                                // Near its first row read, the page above is asked.
                                if index < ROWS_AHEAD {
                                    let older = view.state.want_older();
                                    view.run(older, cx);
                                }
                                if let Row::Line(at) = row {
                                    view.read_pictures(at, cx);
                                }
                                match row {
                                    Row::Line(at) => view.line(at, shown::within(&view.rows_shown, index), cx),
                                    Row::Work { first, end, open } => view.work(first, end, open, cx),
                                    Row::Steps { first, end } => view.steps(first, end, cx),
                                }
                            }),
                        )
                        .size_full()
                        .py(theme.size.s12),
                    ),
            )
            .child(Scrollbar::vertical(&self.lines))
            // Opening with nothing kept: its lines' places drawn at once, pulsing until they come (the header's chip
            // says « Ouverture… »), never a blank pane.
            .when(opening && empty, |pane| pane.child(self.skeleton()))
            // Its lines could not be read: said, with a way to try again (never an empty pane without words).
            .when_some(unread, |pane, (run, why)| {
                                pane.child(
                    div().absolute().top_0().bottom_0().w_full().flex().flex_col().items_center().justify_center().gap(theme.size.s12)
                        .child(div().max_w(px(520.0)).text_color(colour.text).child(why))
                        .child(self.button("read-again", self.language.retry(), false).on_click(cx.listener(move |view, _: &ClickEvent, _, cx| {
                            view.state.live = Live::Opening;
                            view.run(Effect::Follow(run.clone()), cx);
                            cx.notify();
                        }))),
                )
            })
            // Its older lines: on their way, or their read failed (a press asks again).
            .when(matches!(history, History::Reading(_)), |pane| {
                pane.child(div().absolute().top(theme.size.s8).w_full().flex().justify_center().child(self.arriving("pill-older", self.pill(self.language.reading_older()))))
            })
            .when(matches!(history, History::Failed(..)), |pane| {
                pane.child(
                    div().absolute().top(theme.size.s8).w_full().flex().justify_center().child(
                        self.pill(self.language.older_unread()).id("older-again").cursor_pointer().on_click(cx.listener(|view, _: &ClickEvent, _, cx| {
                            let older = view.state.want_older();
                            view.run(older, cx);
                            cx.notify();
                        })),
                    ),
                )
            })
            .when(unseen > 0, |pane| {
                pane.child(
                    div().absolute().bottom(theme.size.s16).w_full().flex().justify_center().child(
                        div()
                            .id("unseen")
                            .px(theme.size.s12)
                            .py(theme.size.s4)
                            .rounded_full()
                            .bg(colour.primary)
                            .text_color(colour.on_primary)
                            .text_size(theme.size.caption)
                            .font_weight(FontWeight::MEDIUM)
                            .cursor_pointer()
                            .child(self.language.counted(unseen, self.language.one_new(), self.language.new()))
                            .on_click(cx.listener(|view, _: &ClickEvent, _, cx| {
                                view.lines.scroll_to_end();
                                view.lines.set_follow_mode(FollowMode::Tail);
                                view.unseen = 0;
                                cx.notify();
                            })),
                    ),
                )
            })
    }

    /// The box he writes to the open conversation in, under its stream: open once its stream answered (its channel known).
    /// His message on its way, as his messages are drawn, under the stream: « Envoi… » until the server has it.
    fn pending_bubble(&self) -> Option<impl IntoElement> {
        let (_, words, _) = self.pending.as_ref().filter(|(run, _, _)| self.state.selected.as_deref() == Some(run.as_str()))?;
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let (left, right) = self.column();
        Some(
            div().flex_none().w_full().pl(left).pr(right).pt(theme.size.s8).flex().flex_col().items_end().gap(theme.size.s4)
                .child(div().text_size(theme.size.caption).text_color(colour.text_weak).child(if self.sending { self.language.sending() } else { self.language.sent() }))
                .child(
                    div().max_w(px(640.0)).px(theme.size.s12).py(theme.size.s8).rounded(theme.size.radius_container).bg(colour.primary_ground)
                        .border_1().border_color(colour.primary_border).text_color(colour.text_strong).child(words.clone()),
                )
                .with_animation("pending", Animation::new(FADE).with_easing(ease_out_quint()), |bubble, delta| bubble.opacity(delta)),
        )
    }

    pub(crate) fn composer_bar(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        // A new conversation needs no channel: its start makes one.
        let starting = self.state.selected.is_none();
        let going = matches!(self.launch, Some(Launch::Going(_)));
        let ready = starting || self.state.channel.is_some();
        // Under the reading column, where it stands with the drawer closed (the drawer opening never moves the box).
        // Under the column wherever it stands (it slides beside the drawer: the box goes with it).
        let room = self.room;
        div()
            .flex_none()
            .pl(px(room.left))
            .pr(px(room.right))
            .pt(theme.size.s8)
            .pb(theme.size.s16)
            .flex()
            .flex_col()
            .gap(theme.size.s8)
            .children(self.attachments(cx))
            .when_some(self.said.clone().or_else(|| self.refused.as_ref().map(|(_, _, why)| (Tone::Bad, why.clone()))), |bar, (tone, words)| bar.child(div().text_size(theme.size.caption).text_color(tone.tint(colour)).child(words)))
            .child(
                // The box draws its own field (one border): the button beside it, on its last line.
                div().flex().items_end().gap(theme.size.s8).child(self.attach_key(cx)).child(div().flex_1().min_w_0().child(Textarea::new(&self.composer).large().min_h(px(44.0)).on_paste({
                    let view = cx.weak_entity();
                    move |item, _, cx| view.update(cx, |view, cx| view.paste(item, cx)).unwrap_or(false)
                })))
                    .child(
                        // 44 px: the box's first line, a target a finger or a quick pointer hits (visual-critic e2b7f56c: 32).
                        self.button("send", if self.sending { self.language.sending() } else if starting { self.language.start() } else { self.language.send() }, true)
                            .when(!ready || self.sending || going || !self.files_ready() || (self.attached.is_empty() && self.composer.read(cx).value().trim().is_empty()), |button| button.opacity(0.4))
                            .on_click(cx.listener(|view, _: &ClickEvent, window, cx| view.send(window, cx))),
                    ),
            )
    }

    /// A step card's width: `CARD_WIDTH`, less where the pane is narrower (its padding and the card's offset kept clear).
    fn card_width(&self) -> Pixels {
        let room = self.pane_width - self.theme.size.s24 * 2.0 - px(24.0);
        if room < px(CARD_WIDTH) { room.max(px(160.0)) } else { px(CARD_WIDTH) }
    }

    /// Where a conversation's lines will be, while they are read: a speaker and lines of words, in the reading column.
    fn skeleton(&self) -> impl IntoElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let (left, right) = self.column();
        let bar = |width: f32, height: f32| div().h(px(height)).w(relative(width)).rounded(px(height / 2.0)).bg(colour.raised);
        let turn = |widths: &[f32]| {
            div().flex().flex_col().gap(theme.size.s8).child(bar(0.18, 14.0)).children(widths.iter().map(|width| bar(*width, 12.0)))
        };
        div()
            .absolute()
            .top_0()
            .left_0()
            .size_full()
            .pl(left)
            .pr(right)
            .pt(theme.size.s24)
            .flex()
            .flex_col()
            .gap(theme.size.s32)
            .child(turn(&[0.62]))
            .child(turn(&[0.94, 0.88, 0.71]))
            .child(turn(&[0.9, 0.56]))
            .with_animation(
                "skeleton",
                Animation::new(Duration::from_millis(1400)).repeat().with_easing(ease_in_out),
                // In and out: a breath, never a blink.
                |skeleton, delta| skeleton.opacity(0.45 + 0.55 * (1.0 - (2.0 * delta - 1.0).abs())),
            )
    }

    /// The window's first frame: its grounds, the list's panel with the mark, nothing to lay out or shape.
    fn shell(&self) -> impl IntoElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        div().size_full().flex().bg(colour.page).child(div().flex_none().w(px(RAIL_WIDTH)).h_full().border_r_1().border_color(colour.border_weak)).child(
            div()
                .w(self.sidebar_width)
                .h_full()
                .flex_none()
                .bg(colour.panel)
                .border_r_1()
                .border_color(colour.border_weak)
                .px(theme.size.s16)
                .pt(theme.size.s16)
                .child(img(self.mark.clone()).size(theme.size.mark)),
        )
    }

    /// The card shown while signing in, or when it failed: what happens, and what he can do about it.
    fn notice(&self, title: &str, words: String, failed: Option<Error>, cx: &mut Context<Self>) -> AnyElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let page = self.sign_in_page.clone().filter(|_| failed.is_none());
        div()
            .size_full()
            .flex()
            .items_center()
            .justify_center()
            .child(
                div()
                    .w(px(440.0))
                    .p(theme.size.s32)
                    .flex()
                    .flex_col()
                    .gap(theme.size.s16)
                    .rounded(theme.size.radius_shell)
                    .bg(colour.panel)
                    .border_1()
                    .border_color(colour.border_weak)
                    .child(img(self.mark.clone()).size(theme.size.mark_large))
                    .child(div().font_family(theme.heading_font.clone()).text_size(theme.size.heading).line_height(theme.size.heading_line).text_color(colour.text_strong).child(title.to_owned()))
                    .child(div().text_color(colour.text).line_height(theme.size.small_line).child(words))
                    // The page it asked the browser for: opened again, or its address copied for a browser that did not open
                    // (never printed: 200 characters of secrets read as a prototype, visual-critic e2b7f56c).
                    .when_some(page, |card, page| {
                        let (here, again) = (self.here, page.clone());
                        let copied = self.copied_at.is_some_and(|at| at.elapsed() < Duration::from_secs(3));
                        card.child(
                            div()
                                .flex()
                                .gap(theme.size.s8)
                                .child(self.button("reopen", self.language.reopen(), true).flex_1().on_click(move |_, _, _| here.open(&again)))
                                .child(self.button("copy-page", if copied { self.language.copied() } else { self.language.copy_link() }, false).flex_1().on_click(cx.listener(
                                    move |view, _: &ClickEvent, _, cx| {
                                        cx.write_to_clipboard(ClipboardItem::new_string(page.clone()));
                                        view.copied_at = Some(Instant::now());
                                        cx.notify();
                                        // « Lien copié » goes back to its action once read.
                                        cx.spawn(async move |view, cx| {
                                            cx.background_executor().timer(Duration::from_secs(3)).await;
                                            let _ = view.update(cx, |_, cx| cx.notify());
                                        })
                                        .detach();
                                    },
                                ))),
                        )
                    })
                    .when_some(failed, |card, failed| {
                        // Only a lost session asks for a new sign-in; any other failure tries the kept one again.
                        let again = failed == Error::SignedOut;
                        // Its line is there at rest too (empty): the first press never moves the button (visual-critic 3b65b9a3 N2).
                        let tried = self.tried_at.map(|at| fill(self.language.tried_at(), at.format("%H:%M:%S"))).unwrap_or_default();
                        card.child(div().h(theme.size.caption_line).text_size(theme.size.caption).line_height(theme.size.caption_line).text_color(colour.text_weak).child(tried))
                        .child(self.button("retry", if again { self.language.sign_in() } else { self.language.retry() }, true).on_click(cx.listener(move |view, _: &ClickEvent, _, cx| {
                            view.state.phase = Phase::SigningIn;
                            view.tried_at = Some(chrono::Local::now());
                            view.sign_in(again, cx);
                            cx.notify();
                        })))
                    }),
            )
            .into_any_element()
    }

    /// Whether the open conversation is long and read: the bench plays on it.
    pub(crate) fn settled(&self) -> bool {
        self.state.live == Live::Following && self.state.lines.len() > 20
    }

    /// The middle of the conversation's lines in the window.
    pub(crate) fn pane_middle(&self, window: &Window) -> Point<Pixels> {
        point(px(RAIL_WIDTH) + self.sidebar_width + self.pane_width / 2.0, window.viewport_size().height / 2.0)
    }

    /// The last work of the conversation opened, or closed when it is open.
    pub(crate) fn play_work(&mut self, cx: &mut Context<Self>) {
        let last = self.rows_shown.iter().rev().find_map(|row| match *row {
            Row::Work { first, open, .. } => Some((first, open)),
            _ => None,
        });
        if let Some((first, open)) = last {
            self.fold(first, open, cx);
        }
    }
}

impl Drawn for Galaius {
    fn theme(&self) -> &Theme {
        &self.theme
    }
}

impl Render for Galaius {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        if let Some(bench) = self.bench.as_mut() {
            bench.begin();
        }
        let since = self.here.since_start().as_millis();
        if !std::mem::replace(&mut self.drawn, true) {
            log::info!("first frame {since} ms after the program started (the window's shell)");
            // The window's shell first, a light frame the GPU shows at once; its content the frame after (visual-critic
            // e2b7f56c: 3.4 s of black while the whole first frame was laid out).
            window.request_animation_frame();
            return self.shell().into_any_element();
        }
        if !std::mem::replace(&mut self.filled, true) {
            log::info!("content drawn {since} ms after the program started ({} conversations kept from the last start)", self.state.conversations.len());
        }
        let now = Instant::now();
        if let Some(last) = self.clock_at.replace(now) {
            self.clock += (now - last).min(FRAME_STEP);
        }
        if self.drawer.as_ref().is_some_and(|drawer| drawer.closing && self.progress(drawer.since, EXIT) >= 1.0) {
            self.drawer = None;
        }
        let drawer_moving = self.drawer.as_ref().is_some_and(|drawer| self.progress(drawer.since, if drawer.closing { EXIT } else { ENTER }) < 1.0);
        if drawer_moving || self.progress(self.entered_since, ENTER) < 1.0 {
            window.request_animation_frame();
        }
        self.pane_width = window.viewport_size().width - self.sidebar_width - px(RAIL_WIDTH);
        // His language, once he is known.
        if let Some(language) = language_of(&self.state).filter(|language| *language != self.language) {
            self.language = language;
            self.search.update(cx, |search, cx| search.set_placeholder(language.search(), window, cx));
            self.composer.update(cx, |composer, cx| composer.set_placeholder(language.write(), window, cx));
            self.manner(cx);
        }
        let theme = self.theme.clone();
        let body = match self.state.phase.clone() {
            // A kept session draws the window from its first frame: its rows come as they are read.
            Phase::Ready | Phase::Starting => div()
                .size_full()
                .flex()
                .child(self.rail(cx))
                .map(|body| match self.screen {
                    Screen::Conversations => self.conversations(body, window, cx),
                    Screen::ForYou => self.waiting_beside(body),
                    Screen::Projects => body.child(self.projects.clone()),
                    Screen::Connectors => body.child(self.connectors.clone()),
                })
                .into_any_element(),
            Phase::SigningIn => self.notice(self.language.signing_in(), self.language.allow().into(), None, cx),
            Phase::Failed(why) => self.notice(self.language.not_signed_in(), error_words(&why, true, self.language), Some(why), cx),
        };
        div()
            .size_full()
            .key_context("GalaiusWindow")
            .track_focus(&self.focus)
            // A file let go anywhere in the window is for his next message.
            .on_drop(cx.listener(|view, dropped: &ExternalPaths, _, cx| view.drop_files(dropped, cx)))
            .drag_over::<ExternalPaths>(|window, _, _, _| window.opacity(0.7))
            // After keys, the toolkit takes no element for pointed at until the pointer moves, and a file dragged in
            // is no such move: without this one, a file let go right after typing is ignored.
            .on_drag_move::<ExternalPaths>(|drag, window, cx| {
                if window.last_input_was_keyboard() {
                    let moved = PlatformInput::MouseMove(drag.event.clone());
                    window.defer(cx, move |window, cx| {
                        window.dispatch_event(moved, cx);
                    });
                }
            })
            .on_action(cx.listener(|view, _: &NextConversation, _, cx| view.walk(1, cx)))
            .on_action(cx.listener(|view, _: &PreviousConversation, _, cx| view.walk(-1, cx)))
            .on_action(cx.listener(|view, _: &Search, window, cx| view.search.update(cx, |search, cx| search.focus(window, cx))))
            .on_action(cx.listener(|view, _: &ClearSearch, window, cx| {
                // A step's floated input closes first; then the drawer; then the search.
                if !view.open_steps.is_empty() {
                    view.open_steps.clear();
                    return cx.notify();
                }
                if view.screen == Screen::ForYou && view.read.take().is_some() {
                    return cx.notify();
                }
                // The drawer next (its ✕ says « Fermer (Échap) »: visual-critic 02b78485), then the search.
                if view.drawer.as_ref().is_some_and(|drawer| !drawer.closing) {
                    return view.close_drawer(cx);
                }
                view.list_changed(cx);
                view.search.update(cx, |search, cx| search.set_value("", window, cx));
                view.query.clear();
                // The whole list again (visual-critic 7595fe80: Escape emptied the field and kept the results).
                let effect = view.state.search("");
                view.run(effect, cx);
                view.open_steps.clear();
                window.focus(&view.focus, cx);
                cx.notify();
            }))
            .on_action(cx.listener(|view, _: &FollowEnd, _, cx| {
                view.lines.scroll_to_end();
                view.lines.set_follow_mode(FollowMode::Tail);
                view.unseen = 0;
                cx.notify();
            }))
            .bg(theme.colour.page)
            .text_color(theme.colour.text)
            .font_family(theme.body_font.clone())
            .text_size(theme.size.small)
            .line_height(theme.size.small_line)
            .child(body)
            .when(self.bench.is_some(), |window| {
                // Painted last: the frame's work is done.
                let view = cx.entity();
                window.child(canvas(|_, _, _| {}, move |_, _, _, cx| view.update(cx, |view, _| view.bench.iter_mut().for_each(Bench::end))).absolute().size_0())
            })
            .into_any_element()
    }
}

/// The language of the person signed in, when the server says it.
fn language_of(state: &State) -> Option<Language> {
    state.account.as_ref()?.locale.as_deref().map(Language::of)
}

/// A failure in his words; `signing_in`: the browser had its part in it.
pub fn error_words(error: &Error, signing_in: bool, language: Language) -> String {
    match error {
        Error::SignedOut => language.signed_out().into(),
        Error::Refused(refusal) => refusal_words(refusal, language),
        Error::Network(_) if signing_in => language.no_browser().into(),
        Error::Network(_) => language.no_answer().into(),
        Error::Unreadable(_) => language.unreadable().into(),
    }
}

/// Why the server said no: what its code means here, else its own sentence, else what its status means.
fn refusal_words(refusal: &Refusal, language: Language) -> String {
    let known = match refusal.code.as_str() {
        "machine_offline" => language.computer_off(),
        "machine_outdated" => language.computer_old(),
        "machine_timeout" => language.computer_silent(),
        "permission_denied" => language.not_yours(),
        "rate_limited" => language.too_often(),
        "file_not_found" => language.file_gone(),
        _ => match (&refusal.said, refusal.status) {
            (Some(said), _) => return said.clone(),
            (None, 403) => language.not_allowed(),
            (None, 404 | 410) => language.gone(),
            (None, 413) => language.too_large(),
            (None, 429) => language.too_often(),
            (None, 502..=504) => language.server_away(),
            (None, 500..) => language.server_failed(),
            (None, _) => language.refused(),
        },
    };
    known.into()
}

/// Why a conversation's lines are not shown, in his words: its PC removed or away (the server keeps no copy of it), else
/// the read's failure.
fn unread_words(row: &Conversation, why: &Error, language: Language) -> String {
    match why {
        _ if row.pc_removed => language.pc_removed().into(),
        why if why.status() == Some(409) || (why.status() == Some(404) && row.pc_off) => language.pc_away().into(),
        other => fill(language.not_read(), error_words(other, false, language)),
    }
}

fn state_words(state: RunState, language: Language) -> &'static str {
    match state {
        RunState::Working => language.working(),
        RunState::Waiting => language.waiting(),
        RunState::Done => language.done(),
        RunState::Failed => language.failed(),
        RunState::Stopped => language.stopped(),
        RunState::Lost => language.lost(),
        RunState::Other => "—",
    }
}

/// A tool as he would name what it does.
fn tool_words(tool: Option<&str>, language: Language) -> String {
    let named = match tool.unwrap_or("") {
        "" => language.step(),
        "Bash" | "shell" | "exec_command" => language.terminal(),
        "thinking" => language.thinking(),
        "Read" | "read_file" => language.file_read(),
        "Edit" | "Write" | "MultiEdit" | "apply_patch" => language.file_written(),
        "Grep" | "Glob" => language.looked_up(),
        "WebSearch" | "WebFetch" => language.web(),
        "Task" | "Agent" => language.agent(),
        "ToolSearch" => language.tools(),
        "TodoWrite" => language.tasks(),
        other => return other.trim_start_matches("mcp__").replace("__", " · "),
    };
    named.into()
}

/// A step as one line: the words the stream gives it, else what it acts on (its first argument's value: the path, the
/// pattern, the address), else its input's first line.
fn step_words(item: &TranscriptItem) -> String {
    if !item.text.trim().is_empty() {
        return item.text.lines().find(|line| !line.trim().is_empty()).unwrap_or("").trim().to_owned();
    }
    let input = item.input.trim();
    if let Ok(serde_json::Value::Object(arguments)) = serde_json::from_str::<serde_json::Value>(input) {
        if let Some(value) = arguments.values().find_map(serde_json::Value::as_str) {
            return value.lines().next().unwrap_or("").to_owned();
        }
    }
    // `key='value' other='…'`: the first value; unquoted (`actions=[…]`): what follows the `=`, on one line.
    if let Some((_, rest)) = input.split_once("='") {
        if let Some((value, _)) = rest.split_once('\'') {
            return value.to_owned();
        }
    }
    if let Some((key, rest)) = input.split_once('=') {
        if !key.is_empty() && key.chars().all(|letter| letter.is_alphanumeric() || letter == '_') {
            return rest.lines().next().unwrap_or("").trim().to_owned();
        }
    }
    input.lines().find(|line| !line.trim().is_empty()).unwrap_or("").trim().to_owned()
}

/// A row's second line: its last words, or how it ended when its last line is no words of the agent (a vendor's quota
/// line such as « seven_day limit: allowed_warning »: visual-critic 6d12db26).
fn preview(row: &Conversation, language: Language) -> String {
    let last = row.last.lines().find(|line| !line.trim().is_empty()).unwrap_or("");
    if !status_line(last) {
        return plain(last);
    }
    // Its mark says it stopped (never the same word beside it: visual-critic 7595fe80); a limit is what the mark cannot say.
    match row.ended_why.as_deref() {
        Some("usage_limit") => language.usage_limit().into(),
        Some("capped") => language.capped().into(),
        _ => String::new(),
    }
}

/// A PC's status line about a vendor window (« five_hour limit: allowed », « seven_day limit: rejected; resets … »).
fn status_line(line: &str) -> bool {
    let word = |part: &str| !part.is_empty() && part.chars().all(|letter| letter.is_ascii_lowercase() || letter.is_ascii_digit() || letter == '_');
    line.trim().split_once(" limit: ").is_some_and(|(window, said)| word(window) && word(said.split(';').next().unwrap_or("").trim()))
}

/// Tags its harness wraps around what it adds to a message, dropped whole with what they hold (the platform's page never
/// shows them either).
const HARNESS_TAGS: [&str; 2] = ["reasoning_effort", "system-reminder"];

/// A line's words as he reads them, as the platform's page reads them (`readerText`): its provenance line, the
/// `[Agent content]` marks and the harness's own tags left out.
fn reader_text(text: &str) -> String {
    let mut words: String = text
        .lines()
        .filter(|line| !(line.trim_start().starts_with('[') && line.contains(" agent provenance]")))
        .collect::<Vec<_>>()
        .join("\n")
        .replace("[Agent content]", "")
        .replace("[/Agent content]", "");
    for tag in HARNESS_TAGS {
        let (open, close) = (format!("<{tag}>"), format!("</{tag}>"));
        while let Some(start) = words.find(&open) {
            let Some(end) = words[start..].find(&close).map(|end| start + end + close.len()) else { break };
            words.replace_range(start..end, "");
        }
    }
    words.trim().to_owned()
}

/// An end-of-turn check (a Stop hook block) as one quiet line: what it is, and what it found (after its rule's closing
/// `]: `), never its rule's thousands of lines (the platform's page: « Contrôle automatique de fin de tour »).
fn check_words(text: &str, language: Language) -> String {
    let body = reader_text(text);
    let body = body.strip_prefix("Stop hook feedback:").unwrap_or(&body).trim();
    let verdict = body.rfind("]: ").map(|cut| body[cut + 3..].trim()).filter(|verdict| !verdict.is_empty());
    match verdict {
        Some(verdict) => format!("{} · {}", language.check(), verdict.chars().take(160).collect::<String>()),
        None => language.check().into(),
    }
}

/// Markdown whose every written line break stays one (as the platform's page draws it): a line followed by another of the
/// same paragraph ends in a hard break; fenced code is left as written.
pub fn faithful(text: &str) -> String {
    let lines: Vec<&str> = text.lines().collect();
    let mut fenced = false;
    let mut out = String::with_capacity(text.len() + lines.len() * 2);
    for (at, line) in lines.iter().enumerate() {
        let fence = line.trim_start().starts_with("```") || line.trim_start().starts_with("~~~");
        out.push_str(line);
        let next_is_words = lines.get(at + 1).is_some_and(|next| !next.trim().is_empty());
        if fence {
            fenced = !fenced;
        } else if !fenced && !line.trim().is_empty() && next_is_words && !line.ends_with("  ") && !line.ends_with('\\') {
            out.push_str("  ");
        }
        if at + 1 < lines.len() {
            out.push('\n');
        }
    }
    out
}

/// A line of markdown as plain words (a list preview): no heading marks, emphasis, code ticks or quote marks.
fn plain(line: &str) -> String {
    let line = line.trim_start_matches(|letter: char| letter == '#' || letter == '>' || letter == ' ');
    let line = line.strip_prefix("- ").or_else(|| line.strip_prefix("* ")).unwrap_or(line);
    line.replace("**", "").replace("__", "").replace('`', "").trim().to_owned()
}

/// A step whole, when opened: its input (a JSON input pretty-printed), else its text.
fn step_whole(item: &TranscriptItem) -> String {
    let words = if item.input.trim().is_empty() { &item.text } else { &item.input };
    serde_json::from_str::<serde_json::Value>(words).ok().and_then(|value| serde_json::to_string_pretty(&value).ok()).unwrap_or_else(|| words.clone())
}

/// The words a conversation was started with, when its name (`title`) says less: its first message, up to `ASK_SHOWN` characters.
fn whole_ask(title: &str, lines: &[TranscriptItem]) -> Option<String> {
    const ASK_SHOWN: usize = 600;
    let asked = lines.iter().find(|item| item.kind == ItemKind::Sent)?.text.trim();
    let shown: String = asked.chars().take(ASK_SHOWN).collect();
    let shown = if shown.len() < asked.len() { format!("{}…", shown.trim_end()) } else { shown };
    (!asked.is_empty() && asked != title.trim()).then_some(shown)
}

/// Whether a new list read keeps the rows where they are: while he points at the list, and for `WALK_HOLD` after an arrow.
fn holds_order(pointing: bool, walked_at: Option<Instant>, now: Instant) -> bool {
    pointing || walked_at.is_some_and(|at| now.duration_since(at) < WALK_HOLD)
}

/// A tooltip of words, opened `below` the pointer (a title's hover opens under the title, never over it).
struct Words(String, Pixels);

impl Render for Words {
    fn render(&mut self, _: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let theme = gpui_kit::component::theme::Theme::global(cx);
        div().pt(self.1).child(div().max_w(px(420.0)).px(px(8.0)).py(px(4.0)).rounded(px(6.0)).bg(theme.colors.popover).border_1().border_color(theme.colors.border).text_color(theme.colors.popover_foreground).font_family(theme.font_family.clone()).text_size(px(12.0)).child(self.0.clone()))
    }
}

/// How long something took, in his words.
fn lasted(seconds: i64, language: Language) -> String {
    match seconds {
        0..=59 => fill(language.seconds(), seconds),
        60..=3599 => fill(language.minutes(), seconds / 60),
        _ => fill(language.hours(), seconds / 3600),
    }
}

/// How long ago, in his words.
pub fn ago(at: DateTime<Utc>, now: DateTime<Utc>, language: Language) -> String {
    let seconds = (now - at).num_seconds().max(0);
    match seconds {
        0..=59 => language.now().into(),
        60..=3599 => fill(language.minutes(), seconds / 60),
        3600..=86_399 => fill(language.hours(), seconds / 3600),
        86_400..=172_799 => language.yesterday().into(),
        _ => fill(language.days(), seconds / 86_400),
    }
}

#[cfg(test)]
mod tests {
    use super::{ago, check_words, faithful, holds_order, reader_text, plain, preview, status_line, step_whole, step_words, tool_words, unread_words, whole_ask, WALK_HOLD};
    use web_time::Instant;
    use crate::words::Language::French;
    use chrono::{TimeZone, Utc};
    use galaius_ui_core::api::{ItemKind, TranscriptItem};

    #[test]
    fn ago_says_minutes_hours_yesterday_days() {
        let now = Utc.with_ymd_and_hms(2026, 12, 1, 12, 0, 0).unwrap();
        let said: Vec<String> = [5, 120, 7200, 90_000, 400_000, -30].iter().map(|back| ago(now - chrono::Duration::seconds(*back), now, French)).collect();
        assert_eq!(said, ["à l’instant", "2 min", "2 h", "hier", "4 j", "à l’instant"]);
    }

    #[test]
    fn a_step_reads_its_words_first_and_opens_on_its_whole_input() {
        let item = TranscriptItem { at: 0.0, kind: ItemKind::Step, text: "journalctl -u galaius".into(), tool: Some("Bash".into()), input: "{\"command\":\"journalctl -u galaius\"}".into(), message_id: None, media: Vec::new() };
        assert_eq!(step_words(&item), "journalctl -u galaius");
        assert!(step_whole(&item).contains("\n  \"command\": "));
        assert_eq!(step_words(&TranscriptItem { text: String::new(), input: "\n  ls -la\nmore".into(), ..item.clone() }), "ls -la");
        assert_eq!(step_words(&TranscriptItem { text: String::new(), input: "file_path='/srv/app/main.rs' limit='40'".into(), ..item.clone() }), "/srv/app/main.rs");
        assert_eq!(step_words(&TranscriptItem { text: String::new(), input: "{\"pattern\":\"TODO\",\"path\":\"src\"}".into(), ..item.clone() }), "TODO");
        assert_eq!(plain("## Cause : **4,1 s** dans `door`"), "Cause : 4,1 s dans door");
        assert_eq!(plain("- une étape"), "une étape");
        assert_eq!(step_words(&TranscriptItem { text: String::new(), input: "actions=[{'type': 'click'}]".into(), ..item.clone() }), "[{'type': 'click'}]");
        assert_eq!((tool_words(Some("Bash"), French).as_str(), tool_words(Some("thinking"), French).as_str(), tool_words(Some("mcp__galaius__screenshot"), French).as_str()), ("Terminal", "Réflexion", "galaius · screenshot"));
    }

    #[test]
    fn the_title_hover_gives_the_whole_ask_only_when_the_name_says_less() {
        let sent = |text: &str| TranscriptItem { at: 0.0, kind: ItemKind::Sent, text: text.into(), tool: None, input: String::new(), message_id: None, media: Vec::new() };
        let said = TranscriptItem { kind: ItemKind::Said, ..sent("Je regarde.") };
        let ask = "Le déploiement de ce matin a échoué deux fois de suite. Regarde les journaux.";
        assert_eq!(whole_ask("Le déploiement de ce matin a échoué deux fois de", &[said.clone(), sent(ask), sent("ok")]).as_deref(), Some(ask));
        assert_eq!(whole_ask("Bonjour", &[sent("Bonjour")]), None);
        assert_eq!(whole_ask("Bonjour", &[said]), None);
        let long = "é".repeat(700);
        let shown = whole_ask("é", &[sent(&long)]).unwrap();
        assert_eq!((shown.chars().count(), shown.ends_with('…')), (601, true));
    }

    #[test]
    fn each_written_line_stays_a_line_and_code_stays_as_written() {
        let numbers: String = (1..=4).map(|n| n.to_string()).collect::<Vec<_>>().join("\n");
        assert_eq!(faithful(&numbers), "1  \n2  \n3  \n4");
        assert_eq!(faithful("Titre\n\nUn\ndeux"), "Titre\n\nUn  \ndeux");
        assert_eq!(faithful("```\nls\npwd\n```\nfin"), "```\nls\npwd\n```\nfin");
        assert_eq!(faithful("déjà  \nfin"), "déjà  \nfin");
        assert_eq!((faithful(""), faithful("seul")), (String::new(), "seul".into()));
    }

    #[test]
    fn the_harness_words_never_reach_the_reader() {
        // visual-critic 7c0953a5: `<reasoning_effort>5</reasoning_effort>` and the hook's English block in the stream.
        assert_eq!(reader_text("<reasoning_effort>5</reasoning_effort>\nRéponds seulement: OK"), "Réponds seulement: OK");
        assert_eq!(reader_text("[Claude agent provenance] {\"run\": \"x\"}\n[Agent content]Bonjour[/Agent content]"), "Bonjour");
        assert_eq!(reader_text("avant <system-reminder>rappel\nsur deux lignes</system-reminder> après"), "avant  après");
        assert_eq!(reader_text("un <balise> écrite par lui"), "un <balise> écrite par lui", "only the harness's own tags go");
        assert_eq!(check_words("Stop hook feedback:\n[python3 ~/.claude/hooks/x.py]: Report lacks a status line.", French), "Contrôle automatique de fin de tour · Report lacks a status line.");
        assert_eq!(check_words("Stop hook feedback:\n[rule only", French), "Contrôle automatique de fin de tour");
    }

    #[test]
    fn a_rows_preview_is_never_a_vendors_status_line() {
        use galaius_ui_core::api::{Conversation, RunState};
        assert!(status_line("seven_day limit: allowed_warning") && status_line("five_hour limit: rejected; resets 2026-10-04T19:00:00+00:00"));
        assert!(!status_line("La limite: 3 appels") && !status_line("PRET"));
        let at = Utc.with_ymd_and_hms(2026, 12, 1, 12, 0, 0).unwrap();
        let row = |last: &str, ended_why: Option<&str>| Conversation { state: RunState::Stopped, started_at: at, updated_at: at, last: last.into(), ended_why: ended_why.map(str::to_owned), ..Conversation::named("r".into(), "t".into()) };
        assert_eq!(preview(&row("seven_day limit: allowed_warning", None), French), "");
        assert_eq!(preview(&row("seven_day limit: rejected", Some("usage_limit")), French), "Limite d’usage atteinte");
        assert_eq!(preview(&row("## **Fait** : 3 fichiers", None), French), "Fait : 3 fichiers");
        // Unread lines say why: its PC removed, away, or the read's own failure.
        use galaius_ui_core::client::Error;
        let removed = Conversation { pc_removed: true, ..row("", None) };
        assert!(unread_words(&removed, &Error::Refused(404.into()), French).starts_with("Son ordinateur a été retiré"));
        assert!(unread_words(&row("", None), &Error::Refused(409.into()), French).starts_with("Son ordinateur n’est pas connecté"));
        assert!(unread_words(&Conversation { pc_off: true, ..row("", None) }, &Error::Refused(404.into()), French).starts_with("Son ordinateur n’est pas connecté"));
        assert!(unread_words(&row("", None), &Error::Refused(502.into()), French).contains("le serveur ne répond pas"));
    }

    #[test]
    fn a_refusal_says_why_in_his_words_and_never_its_status() {
        use galaius_ui_core::client::Error;
        let said = |status, body: &str| super::error_words(&Error::refusal(status, body.as_bytes()), false, crate::words::Language::English);
        assert!(said(409, r#"{"detail":{"code":"machine_offline","message":"x"}}"#).starts_with("its computer is off"));
        assert_eq!(said(409, r#"{"code":"refused","said":"This computer is full."}"#), "This computer is full.");
        for status in [400, 403, 404, 409, 413, 429, 500, 503] {
            let words = said(status, "");
            assert!(!words.contains("HTTP") && !words.contains(&status.to_string()) && words.ends_with('.'), "{words}");
        }
    }

    #[test]
    fn the_list_holds_its_order_under_the_pointer_and_for_a_while_after_an_arrow() {
        let now = Instant::now();
        let walked = now - std::time::Duration::from_secs(2);
        assert!(holds_order(true, None, now));
        assert!(holds_order(false, Some(walked), now));
        assert!(!holds_order(false, Some(walked), walked + WALK_HOLD + std::time::Duration::from_millis(1)));
        assert!(!holds_order(false, None, now));
    }
}
