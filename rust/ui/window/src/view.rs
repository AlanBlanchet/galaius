//! The window's one view: his conversations on the left, the open one's live stream on the right. It draws `State` and
//! turns clicks and network news into its events; what the state asks for runs as tasks (`Reads`), dropped to end them.

use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;
use std::sync::Arc;
use std::time::Duration;

use chrono::{DateTime, Datelike as _, Utc};
use galaius_ui_core::api::{self, Conversation, ItemKind, RunState, TranscriptItem};
use galaius_ui_core::client::{self, Client, Error, Refusal, Server};
use galaius_ui_core::library::{Agent, Prompt};
use galaius_ui_core::pcs;
use galaius_ui_core::lists::{Connector, Listed, Machine, Named, Project, Waiting};
use galaius_ui_core::platform::{Clock, Here, Kept, Pending, Platform};
use galaius_ui_core::reads::Reads;
use galaius_ui_core::roster;
use galaius_ui_core::runs::Run;
use galaius_ui_core::state::{Effect, Event, History, Lane, Live, Phase, Snapshot, State};
use galaius_ui_core::stream::Update;
use galaius_ui_core::tokens::Theme as Mode;
use gpui_kit::component::input::{InputEvent, InputState, Textarea, TextareaState};
use gpui_kit::component::menu::{ContextMenuExt, PopupMenuItem};
use gpui_kit::component::scroll::Scrollbar;
use gpui_kit::component::text::{TextView, TextViewState};
use gpui_kit::component::Sizable as _;
use gpui_kit::assets::IconName;
use gpui_kit::prelude::*;
use gpui_kit::*;
use web_time::Instant;

use crate::bench::{self, Bench};
use crate::board::{Board, Leads, Press, Tone};
use crate::brand::{Logos, Worn};
use crate::feed::{Feed, Over};
use crate::files::{self, Attachment, Picture};
use crate::kinds::{self, Facts};
use crate::kit::{Drawn, Pressed as _};
use crate::launch::Launch;
use crate::opened::{Did, Opened};
use crate::output::Output;
use crate::project::Beside;
use crate::room::{self, Room as Share};
use crate::sheet::view::{Portraits, Room};
use crate::shown::{self, Row};
use crate::step;
use crate::texts::Texts;
use crate::theme::Theme;
use crate::viewer::Viewer;
use crate::tour::{Spot, Spots};
use crate::voice::Voice;
use crate::words::{fill, Language, Words as _};

/// How close to an end of what is read a page is asked: the list's last row, the conversation's first one.
pub(crate) const PAGE_AHEAD: usize = 30;
/// The keys beside the lines, with the space between.
const BESIDE: f32 = 44.0;
const ROWS_AHEAD: usize = 6;
/// How often what the window shows is kept for the next start, when it changed.
const SNAPSHOT_EVERY: Duration = Duration::from_secs(3);
/// How often the look is asked again.
const WORN_EVERY: Duration = Duration::from_secs(600);
/// What stands from an earlier start is said to be so once the server takes longer than this.
pub(crate) const LATE: Duration = Duration::from_millis(700);
/// How long his first screen has the line to itself at most, and how often it is looked at.
const FIRST_ALONE: Duration = Duration::from_secs(5);
const FIRST_LOOK: Duration = Duration::from_millis(50);
/// A line that brings his lists within this is a quick one.
const QUICK: Duration = Duration::from_secs(2);
/// The session's check that got no answer is made again after this.
const CHECK_AGAIN: Duration = Duration::from_secs(10);
/// How narrow and wide he can drag the list.
const LIST_RANGE: (f32, f32) = (240.0, 520.0);
/// Between the box he writes in and the edges of a pane without a reading column.
const GUTTER: f32 = 16.0;
const PHONE_GUTTER: f32 = 12.0;
/// How the id of a conversation held in his editor starts.
pub(crate) const EDITOR: &str = "session:";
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
/// The lines of an answer, one from the next.
const ANSWER_LINE: f32 = 28.0;
/// How long a key says its words are copied.
const SAID_COPIED: Duration = Duration::from_secs(2);
/// How long a line arriving live takes to fade in.
const FADE: Duration = Duration::from_millis(180);
/// A conversation's content comes in over `ENTER`, rising `TRAVEL` px as it fades in.
const ENTER: Duration = Duration::from_millis(200);
const TRAVEL: f32 = 16.0;
/// The most the view's motion clock moves in one frame: a slow frame delays a motion instead of skipping it.
const FRAME_STEP: Duration = Duration::from_millis(33);

/// Fast start, gentle landing; spread enough that a 60 Hz capture sees ten steps of its 200 ms (a quint's lands in three).
fn ease_out_cubic(delta: f32) -> f32 {
    1.0 - (1.0 - delta).powi(3)
}

gpui_kit::actions!(galaius_window, [NextConversation, PreviousConversation, Search, ClearSearch, FollowEnd, PasteHere]);

/// The window's keys: the arrows walk the list, Ctrl+F searches it, End goes back to the stream's newest line.
pub fn bind_keys(cx: &mut App) {
    cx.bind_keys([
        KeyBinding::new("down", NextConversation, Some("GalaiusWindow")),
        KeyBinding::new("up", PreviousConversation, Some("GalaiusWindow")),
        KeyBinding::new("ctrl-f", Search, Some("GalaiusWindow")),
        KeyBinding::new("end", FollowEnd, Some("GalaiusWindow")),
        KeyBinding::new("escape", ClearSearch, Some("GalaiusWindow")),
    ]);
    // A picture pasted while he writes nowhere is for his next message; a text field's own paste comes first.
    #[cfg(not(target_family = "wasm"))]
    cx.bind_keys(["ctrl-v", "cmd-v", "shift-insert"].map(|keys| KeyBinding::new(keys, PasteHere, Some("GalaiusWindow"))));
    // A browser pastes by itself, words and pictures; its page asking for the clipboard would need his permission first.
    #[cfg(target_family = "wasm")]
    cx.bind_keys(["ctrl-v", "shift-insert"].map(|keys| KeyBinding::new(keys, NoAction, Some("Input"))));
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
pub(crate) struct Pane {
    of: WeakEntity<Galaius>,
    draw: fn(&mut Galaius, &mut Window, &mut Context<Galaius>) -> AnyElement,
}

impl Pane {
    pub(crate) fn cached(pane: &Entity<Self>, style: StyleRefinement) -> impl IntoElement {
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

/// The window's own screens.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Screen {
    /// What waits on him, alone: a phone's first place.
    Home,
    /// His projects, and what is open.
    #[default]
    Chat,
    Connectors,
    /// One of the places drawn from data (`places::SHEETS`), by its number.
    Sheet(usize),
}

pub struct Galaius {
    pub(crate) screen: Screen,
    pub(crate) waiting: Entity<Feed<Waiting>>,
    /// The one of them he reads, in the conversation's place.
    pub(crate) read: Option<Entity<Opened>>,
    /// The one he was answering when files he let go showed the box: opened again, his words are still in it.
    pub(crate) laid: Option<Entity<Opened>>,
    /// The file he reads over the page.
    pub(crate) file: Option<Entity<crate::reader::Over>>,
    pub(crate) projects: Entity<Feed<Project>>,
    pub(crate) machines: Entity<Feed<Machine>>,
    pub(crate) connectors: Entity<Board<Connector>>,
    /// The places he has been on, each where he left it.
    pub(crate) rooms: HashMap<usize, Rc<dyn Room>>,
    /// Where he is in his projects' list.
    pub(crate) projects_at: ScrollHandle,
    /// The project's page is open, its first conversation not started yet.
    pub(crate) in_project: bool,
    /// Its conversation is being looked for on the server; or why it could not be.
    pub(crate) seeking: Option<Option<Error>>,
    pub(crate) beside: Beside,
    /// Whose the open run is, read when no list row says it.
    pub(crate) placing: Option<Task<()>>,
    /// The open agent's work, as its own page knows it.
    pub(crate) agent_run: Option<Run>,
    /// The conversation being deleted, while he can take it back.
    pub(crate) deleting: HashMap<String, Task<()>>,
    /// A bin stands on each row of his list.
    pub(crate) clearing: bool,
    /// What the page he is on is for, said over it.
    pub(crate) guiding: bool,
    pub(crate) logos: Entity<Logos>,
    /// The list holds every conversation; its lines are ordered by name; the conversations of no project are shown in it.
    pub(crate) every: bool,
    pub(crate) by_name: bool,
    pub(crate) loose: bool,
    /// The list's search is open; the projects his next conversation may go to; what his face opens.
    pub(crate) finding: bool,
    pub(crate) choosing: bool,
    pub(crate) menu: bool,
    /// The pictures his organisations and people have.
    pub(crate) portraits: Portraits,
    /// As narrow as a phone; where the conversation's pane begins, and how wide what stands on each side of it is.
    pub(crate) phone: bool,
    pane_left: Pixels,
    pub(crate) side: Pixels,
    /// What the box he writes in says before he does.
    hint: SharedString,
    pub(crate) state: State,
    /// The look its server gave, and how it draws in his theme.
    pub(crate) worn: Worn,
    wearing: Task<()>,
    pub(crate) theme: Theme,
    /// The language it speaks: his, once he is known.
    pub(crate) language: Language,
    /// The platform's mark, drawn for this theme.
    pub(crate) mark: Arc<Image>,
    pub(crate) here: Here,
    pub(crate) server: Server,
    /// What reads his workspace, once he is signed in.
    pub(crate) reads: Option<HisReads>,
    /// The sign-in under way.
    entering: Task<()>,
    /// The kept session is being checked; whether a read of his meanwhile found it over.
    checking: Option<bool>,
    /// What waits for his first screen to be read.
    beyond: Task<()>,
    /// The reads under way, one per lane: a new one there ends the one before it.
    pub(crate) lanes: HashMap<Lane, Task<()>>,
    /// The conversation he is starting, and the one he told to stop.
    pub(crate) launch: Option<Launch>,
    /// The words of his last start and the name it was sent under.
    pub(crate) request: Option<(String, String)>,
    pub(crate) stopping: Option<String>,
    /// What the window shows changed since it was last kept for the next start.
    snapshot_due: bool,
    /// Its first frame (the shell) is drawn, and its content.
    drawn: bool,
    filled: bool,
    pub(crate) lines: ListState,
    pub(crate) rows: UniformListScrollHandle,
    pub(crate) opened: Instant,
    pub(crate) listed_after: Option<Duration>,
    /// When the open conversation was chosen, until its lines are read: its log line says how long the read took.
    chosen_at: Option<Instant>,
    pub(crate) bench: Option<Bench>,
    sign_in_page: Option<String>,
    /// When the sign-in page's address was last copied.
    copied_at: Option<Instant>,
    /// The conversation's rows as drawn (`shown`) and their identities.
    pub(crate) rows_shown: Vec<Row>,
    /// The works he opened or folded himself.
    folds: shown::Folds,
    pub(crate) texts: Texts,
    /// The place of the page he is being shown, and where each stands.
    pub(crate) touring: Option<usize>,
    pub(crate) spots: Spots,
    pub(crate) facts: Facts,
    pub(crate) output: Output,
    /// The answer just copied (its line's key): its key says so for `SAID_COPIED`.
    copied_line: Option<usize>,
    row_ids: Vec<shown::Identity>,
    pub(crate) viewer: Option<Viewer>,
    /// The role each of his agents holds, by its id.
    pub(crate) roles: HashMap<String, String>,
    /// The column as shown at the last frame: a new width measures the conversation's rows again.
    room: Share,
    /// Numbers the conversation's content coming in.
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
    /// The pointer is over the list.
    pub(crate) pointing: bool,
    /// The row under the pointer.
    hovered: Option<String>,
    /// When an arrow last walked the list.
    walked_at: Option<Instant>,
    /// The conversation pane's width at the last frame.
    pub(crate) pane_width: Pixels,
    /// Lines that arrived while he read above the end.
    pub(crate) unseen: usize,
    /// The first line that arrived live (the ones before it were there when the conversation opened): those fade in.
    arrived_from: usize,
    pub(crate) search: Entity<InputState>,
    pub(crate) query: String,
    list_pane: Entity<Pane>,
    pub(crate) stream_pane: Entity<Pane>,
    /// His message to the open conversation, being written.
    pub(crate) composer: Entity<TextareaState>,
    /// The open conversation on the screen every front shares; the one he asked the window's own page of.
    pub(crate) talked: Option<crate::talked::Talked>,
    /// A list of his open in that conversation's place, on the screen every front shares.
    pub(crate) visited: Option<crate::talked::Visited>,
    pub(crate) usual: Option<String>,
    /// The app asked for a place he is not on yet.
    pub(crate) asked: bool,
    /// The words not sent yet of each place he writes in, and the place the box holds the words of.
    pub(crate) drafts: HashMap<String, String>,
    pub(crate) voice: Voice,
    /// Words he said, written down, on their way to the box.
    pub(crate) said_aloud: Option<String>,
    writing: String,
    /// A message is on its way.
    sending: bool,
    /// The pictures of the open conversation's lines, by their key.
    pub(crate) pictures: HashMap<String, Picture>,
    /// The files he gave for his next message, and how many he ever gave.
    pub(crate) attached: Vec<Attachment>,
    pub(crate) given: usize,
    /// What came of his last press, over the box, until the next one.
    pub(crate) said: Option<(Tone, String)>,
    /// Files are held over the window, as long as something is dragged at all.
    pub(crate) held: bool,
    /// The last message the server refused: its words and idempotency key (the same words sent again are the same message,
    /// never a second one), and why, in his words.
    pub(crate) refused: Option<(String, String, String)>,
    pub(crate) focus: FocusHandle,
    pub(crate) sidebar_width: Pixels,
    /// When « Réessayer » was last pressed: the failure card says the try happened.
    tried_at: Option<DateTime<chrono::Local>>,
}

impl Galaius {
    pub fn new(window: &mut Window, cx: &mut Context<Self>, here: Here, worn: Worn, theme: Theme, bench: Option<Bench>) -> Self {
        let server = here.server();
        // A kept session draws the window at once: what it showed last time (its reads refresh it), never a sign-in card.
        let state = here.session(&server).map_or_else(State::default, |session| State::starting(Snapshot::of_session(&here, &server, &session)));
        let language = language_of(&state).unwrap_or_else(|| here.language());
        let search = cx.new(|cx| InputState::new(window, cx).placeholder(language.search()));
        cx.subscribe(&search, |view, search, event: &InputEvent, cx| {
            if matches!(event, InputEvent::Change) {
                view.query = search.read(cx).value().to_string();
                view.seek(cx);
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
        let list_pane = cx.new(|_| Pane { of: me.clone(), draw: |view, window, cx| view.list(window, cx) });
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
        let me = cx.weak_entity();
        lines.set_item_measurement_readiness(move |row, cx| me.upgrade().is_none_or(|view| view.read(cx).stands_still(row, cx)));
        // What it shows is kept for the next start, off the drawing thread, while it changes.
        cx.spawn(async move |this, cx| loop {
            cx.background_executor().timer(SNAPSHOT_EVERY).await;
            let kept = this.update(cx, |view, _| {
                let due = std::mem::take(&mut view.snapshot_due) && view.state.phase == Phase::Ready;
                due.then(|| (Snapshot { session: view.reads.as_ref().and_then(HisReads::mark), ..view.state.snapshot() }, view.here, view.server.clone()))
            });
            match kept {
                Ok(Some((snapshot, here, server))) => cx.background_executor().spawn(async move { drop(snapshot.save(&here, &server)) }).detach(),
                Ok(None) => {}
                Err(_) => break,
            }
        })
        .detach();
        let connectors = cx.new(|cx| Board::new(worn.clone(), theme.clone(), language, window, cx));
        cx.subscribe_in(&connectors, window, |view, _, leads: &Leads, window, cx| view.led(leads, window, cx)).detach();
        // Its place counts the ones that need him.
        cx.observe(&connectors, |_, _, cx| cx.notify()).detach();
        let list = theme.size.list;
        let mut view = Self {
            screen: Screen::default(),
            waiting: Self::feed(cx),
            read: None,
            laid: None,
            file: None,
            projects: Self::feed(cx),
            machines: Self::feed(cx),
            connectors,
            rooms: HashMap::new(),
            projects_at: ScrollHandle::new(),
            in_project: false,
            seeking: None,
            beside: Beside::default(),
            placing: None,
            agent_run: None,
            deleting: HashMap::new(),
            clearing: false,
            guiding: false,
            logos: cx.new(|_| Logos::default()),
            every: false,
            by_name: false,
            loose: false,
            finding: false,
            choosing: false,
            menu: false,
            portraits: Portraits::default(),
            phone: false,
            pane_left: px(0.0),
            side: px(0.0),
            hint: language.write().into(),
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
            checking: None,
            beyond: Task::ready(()),
            lanes: HashMap::new(),
            launch: None,
            request: None,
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
            rows_shown: Vec::new(),
            folds: shown::Folds::new(),
            texts: Texts::default(),
            touring: None,
            spots: Spots::default(),
            facts: Facts::default(),
            output: Output::default(),
            copied_line: None,
            row_ids: Vec::new(),
            viewer: None,
            talked: None,
            visited: None,
            usual: None,
            asked: false,
            roles: HashMap::new(),
            room: room::share(CARD_WIDTH),
            entered: 0,
            entered_since: Duration::ZERO,
            sent_at: None,
            pending: None,
            glide: None,
            clock: Duration::ZERO,
            clock_at: None,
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
            drafts: HashMap::new(),
            voice: Voice::new(cx),
            said_aloud: None,
            writing: String::new(),
            sending: false,
            pictures: HashMap::new(),
            attached: Vec::new(),
            given: 0,
            said: None,
            held: false,
            refused: None,
            focus,
            sidebar_width: list,
            tried_at: None,
        };
        view.rows_changed(true);
        view.recall_microphone();
        cx.observe(&view.waiting, |view, waiting, cx| {
            let mail = waiting.read(cx).rows().iter().any(|item| matches!(item.what.as_str(), "mail" | "send"));
            view.connectors.update(cx, |board, cx| board.mail_waits(mail, cx));
        })
        .detach();
        view.attend(window, cx);
        view.sign_in(false, cx);
        Self::hear_files(cx);
        if view.bench.is_some() {
            bench::play(cx.weak_entity(), window);
        }
        view
    }

    /// A list the window follows: what draws or counts it is drawn again when it changes.
    fn feed<T: Listed>(cx: &mut Context<Self>) -> Entity<Feed<T>> {
        let feed = cx.new(|_| Feed::new());
        cx.observe(&feed, |view, _, cx| {
            view.list_changed(cx);
            // What is open was named by no project yet.
            if view.beside.reads_team.is_none() {
                view.read_team(cx);
            }
            cx.notify();
        })
        .detach();
        cx.subscribe(&feed, |view, _, _: &Over, cx| view.sign_in(true, cx)).detach();
        feed
    }

    pub(crate) fn led(&mut self, leads: &Leads, window: &mut Window, cx: &mut Context<Self>) {
        match leads {
            Leads::To(press, title) => self.lead(press.clone(), title.clone(), window, cx),
            Leads::SignedOut => self.sign_in(true, cx),
            Leads::Go(address) => self.go_to(address, window, cx),
            Leads::Out(page) => self.here.open(page),
            Leads::Changed => self.follow(cx),
        }
    }

    /// Where a press on another screen leads: its conversation, or its project's.
    pub(crate) fn lead(&mut self, press: Press, title: String, window: &mut Window, cx: &mut Context<Self>) {
        match press {
            Press::Read(item) => {
                let Some(reads) = self.reads.clone() else { return };
                let (here, theme, language) = (self.here, self.theme.clone(), self.language);
                let within = self.state.selected.is_some();
                if let Some(laid) = self.laid.take_if(|laid| laid.read(cx).holds(&item.id)) {
                    laid.update(cx, |laid, cx| {
                        laid.within = within;
                        laid.dress(theme, language, cx);
                    });
                    self.read = Some(laid);
                    return cx.notify();
                }
                let opened = cx.new(|cx| {
                    let mut opened = Opened::new(*item, here, theme, language, reads, window, cx);
                    opened.within = within;
                    opened
                });
                cx.subscribe_in(&opened, window, |view, _, leads: &Leads, window, cx| view.led(leads, window, cx)).detach();
                cx.subscribe(&opened, |view, _, did: &Did, cx| {
                    view.read = None;
                    match did {
                        Did::Back => {}
                        Did::Settled(id) => view.waiting.update(cx, |waiting, cx| waiting.settled(id, cx)),
                        Did::Thrown(id) => view.throw(id.clone(), cx),
                    }
                    cx.notify();
                })
                .detach();
                self.read = Some(opened);
                cx.notify();
            }
            Press::Conversation(run) => {
                self.read = None;
                let opened = self.state.visit(run, title);
                self.show(Screen::Chat, cx);
                self.receive(opened, cx);
            }
            Press::Project(project) => self.enter(project, cx),
            Press::Go(address) => self.go_to(&address, window, cx),
            Press::Allow(_) | Press::Page(_) | Press::SignIn(_) => {}
        }
    }

    /// `screen` in the window.
    pub(crate) fn show(&mut self, screen: Screen, cx: &mut Context<Self>) {
        if let Screen::Sheet(at) = self.screen {
            if screen != self.screen {
                self.rooms.get(&at).into_iter().for_each(|room| room.leave(cx));
            }
        }
        self.screen = screen;
        // He went somewhere: the list he had open over a conversation is left.
        self.visited = None;
        if screen == Screen::Chat {
            self.read_team(cx);
        }
        self.menu = false;
        cx.notify();
    }

    /// Every list of his, read from now on; his connectors now, and again and again while he is on them.
    pub(crate) fn follow(&mut self, cx: &mut Context<Self>) {
        let Some(reads) = self.reads.clone() else { return };
        self.follow_lists(&reads, cx);
        self.connectors.update(cx, |board, cx| board.follow(&reads, cx));
    }

    /// The ones his first screen is made of.
    fn follow_lists(&mut self, reads: &HisReads, cx: &mut Context<Self>) {
        self.projects.update(cx, |feed, cx| feed.follow(reads.clone(), true, cx));
        self.waiting.update(cx, |feed, cx| feed.follow(reads.clone(), true, cx));
        self.machines.update(cx, |feed, cx| feed.follow(reads.clone(), true, cx));
    }

    /// The open conversation left: none is.
    pub(crate) fn leave(&mut self, cx: &mut Context<Self>) {
        if self.state.selected.is_some() {
            self.state.leave();
            self.lanes.remove(&Lane::Follow);
            self.closed();
        }
        (self.in_project, self.seeking, self.launch, self.beside) = (false, None, None, Beside::default());
        (self.placing, self.agent_run) = (None, None);
        cx.notify();
    }

    /// The pictures of his organisations and people, where they have one.
    fn read_images(&mut self, reads: HisReads, cx: &mut Context<Self>) {
        let Some(account) = self.state.account.as_ref().map(|account| account.account_id.clone()) else { return };
        cx.spawn(async move |view, cx| {
            let Ok(images) = reads.ask(api::AllImages {}).await else { return };
            // His organisation's and his own first: the menu shows them.
            let mut every = images.every();
            every.sort_by_key(|(id, _)| id != reads.workspace() && *id != account);
            let mut pictures = HashMap::new();
            for (at, (id, picture)) in every.into_iter().enumerate() {
                let read = reads.ask(picture).await.ok().and_then(|bytes| Some(Arc::new(Image::from_bytes(files::format(&bytes)?, bytes))));
                pictures.extend(read.map(|picture| (id, picture)));
                if at == 1 {
                    let _ = view.update(cx, |view, cx| view.pictured(pictures.clone(), cx));
                }
            }
            let _ = view.update(cx, |view, cx| view.pictured(pictures, cx));
        })
        .detach();
    }

    fn pictured(&mut self, pictures: HashMap<String, Arc<Image>>, cx: &mut Context<Self>) {
        if *self.portraits != pictures {
            self.portraits = Arc::new(pictures);
            self.dress_rooms(cx);
            cx.notify();
        }
    }

    /// The colours his agents' faces are told apart by.
    fn read_tints(&mut self, reads: HisReads, cx: &mut Context<Self>) {
        cx.spawn(async move |view, cx| {
            let Ok(agents) = reads.get::<Vec<Agent>>(&["agents"], "").await else { return };
            let told = view.update(cx, |view, cx| {
                view.theme.tints = Arc::new(roster::tints(&agents, &[]));
                view.roles = agents.iter().filter_map(|agent| Some((agent.id.clone(), agent.role_key.clone()?))).collect();
                view.manner(cx);
            });
            // Their texts are many and long: the faces do not wait for them.
            let (Ok(()), Ok(prompts)) = (told, reads.get::<Vec<Prompt>>(&["prompts"], "").await) else { return };
            let _ = view.update(cx, |view, cx| {
                view.theme.tints = Arc::new(roster::tints(&agents, &prompts));
                view.manner(cx);
            });
        })
        .detach();
    }

    /// Signs in: the kept session, else (or when `again`) a new one. Every read under way ends with the old one.
    fn sign_in(&mut self, again: bool, cx: &mut Context<Self>) {
        // A read that found the session over while it is being checked: what the check says decides.
        if let Some(lost) = &mut self.checking {
            *lost |= again;
            return;
        }
        self.lanes.clear();
        self.sign_in_page = None;
        if again {
            // Whoever signs in next: nothing of this one stands meanwhile.
            self.state.phase = Phase::SigningIn;
        }
        // Known here: his reads leave now, beside the check, and not one round trip after it.
        let his = self.state.workspace.clone().zip(self.state.account.as_ref().map(|account| account.account_id.clone())).filter(|_| !again);
        let resumed = his.and_then(|(workspace, account)| {
            let client = Client::resume(self.here, &self.server, &account, self.language)?;
            self.reads = Some(Reads::new(client.clone(), Timer(cx.background_executor().clone()), workspace));
            Some(client)
        });
        if resumed.is_some() {
            let follow = self.state.selected.clone();
            self.run(Effect::List { follow }, cx);
            self.begin(cx);
        }
        self.check(again, resumed, cx);
    }

    /// Whether the session kept is another than the one of `mark`, which this window reads with.
    fn changed(&self, mark: Option<String>) -> bool {
        mark.is_some_and(|mark| self.here.session(&self.server).and_then(|kept| kept.mark()).is_some_and(|kept| kept != mark))
    }

    /// He comes back to this window.
    pub(crate) fn comes_back(&mut self, cx: &mut Context<Self>) {
        if self.checking.is_none() && self.changed(self.reads.as_ref().and_then(HisReads::mark)) {
            self.lanes.clear();
            self.check(false, None, cx);
            cx.notify();
        }
    }

    /// Whether the session holds, and whose it is. `resumed`: what already reads with it.
    fn check(&mut self, again: bool, resumed: Option<Client<Here>>, cx: &mut Context<Self>) {
        self.checking = Some(false);
        // The session was changed beside this window (the web page has one too): what stands may be another account's, so
        // nothing does until the server says who he is.
        let resumed = resumed.filter(|client| !self.changed(client.mark()));
        if self.changed(self.reads.as_ref().and_then(HisReads::mark)) {
            self.state.phase = Phase::SigningIn;
        }
        // The page that asks him, shown and opened again on demand.
        let (page, asked) = async_channel::unbounded();
        cx.spawn(async move |view, cx| {
            while let Ok(page) = asked.recv().await {
                let _ = view.update(cx, |view, cx| {
                    // A session the server refused: he is asked, where the window waited for his lists.
                    view.state.phase = Phase::SigningIn;
                    view.sign_in_page = Some(page).filter(|page: &String| !page.is_empty());
                    cx.notify();
                });
            }
        })
        .detach();
        let entered = Client::enter(self.here, self.server.clone(), self.theme.mode, again, resumed.clone(), move |url| drop(page.try_send(url.to_owned())));
        self.entering = cx.spawn(async move |view, cx| {
            let entered = entered.await;
            let _ = view.update(cx, |view, cx| {
                let lost = view.checking.take() == Some(true);
                match entered {
                    Ok((client, bootstrap)) => {
                        let known = resumed.is_some() && !lost;
                        let same = view.state.workspace.as_deref() == Some(bootstrap.current_workspace_id.as_str()) && view.state.account.as_ref().is_some_and(|account| account.account_id == bootstrap.account.account_id);
                        if known && same {
                            // Every read already goes on: only who he is was still to be heard.
                            drop(view.state.apply(Event::SignedIn(bootstrap)));
                            view.list_changed(cx);
                            return cx.notify();
                        }
                        // Nothing stands yet: what was shown to the one the server now names may.
                        if view.state.account.is_none() {
                            if let Some(shown) = Snapshot::of_person(&view.here, &view.server, &bootstrap) {
                                view.state.recall(shown);
                            }
                        }
                        view.reads = Some(Reads::new(client, Timer(cx.background_executor().clone()), bootstrap.current_workspace_id.clone()));
                        view.receive(Event::SignedIn(bootstrap), cx);
                        view.begin(cx);
                    }
                    // What stands stays, its own reads saying what does not come: asked again in a while.
                    Err(error) if resumed.is_some() && !lost && error != Error::SignedOut => {
                        view.entering = cx.spawn(async move |view, cx| {
                            cx.background_executor().timer(CHECK_AGAIN).await;
                            let _ = view.update(cx, |view, cx| view.check(false, resumed, cx));
                        });
                    }
                    Err(error) => view.receive(Event::SignInFailed(error), cx),
                }
            });
        });
    }

    /// His screens begin to read: what he looks at first, alone on the line; the rest once that is there, or is late.
    fn begin(&mut self, cx: &mut Context<Self>) {
        let Some(reads) = self.reads.clone() else { return };
        self.follow_lists(&reads, cx);
        self.dress_rooms(cx);
        // What an earlier start left open may be no row of his list.
        self.place_open(cx);
        // Drawn with what is kept of them until they are read.
        self.connectors.update(cx, |board, cx| board.stand(&reads, cx));
        self.read_images(reads.kept(), cx);
        self.read_tints(reads.kept(), cx);
        cx.spawn(async move |view, cx| {
            cx.background_executor().timer(LATE).await;
            let _ = view.update(cx, |view, cx| {
                view.list_changed(cx);
                cx.notify();
            });
        })
        .detach();
        self.beyond = cx.spawn(async move |view, cx| {
            let begun = Instant::now();
            while begun.elapsed() < FIRST_ALONE {
                cx.background_executor().timer(FIRST_LOOK).await;
                let there = view.read_with(cx, |view, cx| {
                    let read = view.state.selected.is_none() || view.state.live != Live::Opening;
                    view.listed_after.is_some() && read && !view.projects.read(cx).aged() && !view.waiting.read(cx).aged()
                });
                match there {
                    Ok(false) => {}
                    Ok(true) => break,
                    Err(_) => return,
                }
            }
            let _ = view.update(cx, |view, cx| {
                view.read_beside(true, cx);
                view.connectors.update(cx, |board, cx| board.follow(&reads, cx));
                view.wear(cx);
                view.read_images(reads.clone(), cx);
                view.read_tints(reads, cx);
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
    pub(crate) fn dress(&mut self, worn: Worn, mode: Mode, cx: &mut Context<Self>) {
        let Ok(mut theme) = worn.theme(mode) else { return };
        theme.tints = self.theme.tints.clone();
        worn.load(cx);
        crate::warm_faces(&theme, cx);
        theme.apply(cx);
        self.mark = worn.mark(mode);
        (self.worn, self.theme) = (worn, theme);
        self.manner(cx);
    }

    /// Its theme and its language given to each of its parts.
    fn manner(&mut self, cx: &mut Context<Self>) {
        let (theme, language) = (self.theme.clone(), self.language);
        let worn = self.worn.clone();
        self.connectors.update(cx, |board, cx| board.dress(theme.clone(), worn, cx));
        if let Some(read) = &self.read {
            read.update(cx, |read, cx| read.dress(theme.clone(), language, cx));
        }
        if let Some(file) = &self.file {
            file.update(cx, |file, cx| file.dress(theme.clone(), language, cx));
        }
        self.dress_rooms(cx);
        self.list_changed(cx);
        cx.refresh_windows();
    }

    /// An event into the state, and what the window shows of it.
    pub(crate) fn receive(&mut self, event: Event, cx: &mut Context<Self>) {
        let begun = self.bench.is_some().then(bench::Begun::now);
        self.take_in(event, cx);
        if let Some((bench, begun)) = self.bench.as_mut().zip(begun) {
            bench.took_in(begun);
        }
    }

    fn take_in(&mut self, event: Event, cx: &mut Context<Self>) {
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
        // The same conversation read whole again (its agent taken up again): the line he reads.
        let read = matches!(event, Event::Stream(Update::Opened { .. })).then(|| if follows { None } else { self.reading_at() }).flatten();
        self.state.hold_order = holds_order(self.pointing, self.walked_at, Instant::now());
        let stood = self.state.open_state(Utc::now());
        let effect = self.state.apply(event);
        if first_list {
            let after = self.opened.elapsed();
            self.listed_after = Some(after);
            log::info!("{} conversations shown {} ms after the window opened", self.state.conversations.len(), after.as_millis());
            // He opened a project before its conversations were known: the one it has, not a new one.
            if let Some(project) = self.state.project.clone().filter(|_| self.in_project && self.state.selected.is_none()) {
                cx.spawn(async move |view, cx| view.update(cx, |view, cx| view.found(project, cx))).detach();
            }
            // On a slow line nothing is read that he has not asked for.
            if after < QUICK {
                self.read_first_ahead(cx);
            }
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
            if !self.open_at_work() {
                self.beside.rests();
            }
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
            self.entered += 1;
            self.entered_since = self.clock;
        }
        if selected {
            self.pictures.clear();
            // Given for the conversation he left.
            self.attached.clear();
            self.said = None;
            self.launch = None;
            (self.facts, self.output, self.texts) = (Facts::default(), Output::default(), Texts::default());
            self.in_project = false;
            self.place_open(cx);
            self.read_beside(false, cx);
        }
        if fresh || after < before {
            if selected {
                self.folds.clear();
            }
            if selected || after < before {
                self.viewer = None;
            }
            self.unseen = 0;
            self.arrived_from = after;
            self.rows_changed(true);
            self.glide = None;
            match read.filter(|(key, _)| self.state.line_of(*key).is_some()) {
                Some((key, offset)) => self.keep_reading(key, offset),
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
            // row measured again.
            let grown = before.checked_sub(1).filter(|at| self.state.lines.get(*at).map(|line| (line.kind, line.text.len())) != tail);
            if let Some(at) = grown {
                self.line_grew(at);
            }
        }
        self.snapshot_due = true;
        self.read_facts(cx);
        self.read_output(cx);
        self.keep_time(cx);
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
                Effect::ListMore { .. } => self.state.reading_more = false,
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
        if self.moves_to().is_some() {
            return self.start(window, cx);
        }
        if self.go_on(window, cx) {
            return;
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
                        view.write_in(&sent_to, text.clone(), window, cx);
                        view.refused = Some((text, key, fill(view.language.not_sent(), error_words(&error, false, view.language))));
                    }
                }
                cx.notify();
            });
        })
        .detach();
    }

    /// Where he writes: a conversation, a new one in a project, or his home page.
    pub(crate) fn writes_at(&self) -> String {
        match (&self.state.selected, &self.state.project) {
            (Some(run), _) => run.clone(),
            (None, Some(project)) if self.in_project => format!("project:{}", project.id),
            _ => String::new(),
        }
    }

    /// The words of place `at`, in the box when it is there he writes.
    pub(crate) fn write_in(&mut self, at: &str, words: String, window: &mut Window, cx: &mut Context<Self>) {
        if self.writing == at {
            self.composer.update(cx, |composer, cx| composer.set_value(words, window, cx));
        } else {
            self.drafts.insert(at.to_owned(), words);
        }
    }

    /// Another place's words in the box, the ones he leaves kept.
    fn turn_page(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let place = self.writes_at();
        if place == self.writing {
            return;
        }
        self.hush(cx);
        let held = self.composer.read(cx).value().to_string();
        let left = std::mem::replace(&mut self.writing, place.clone());
        if held.trim().is_empty() {
            self.drafts.remove(&left);
        } else {
            self.drafts.insert(left, held);
        }
        let words = self.drafts.remove(&place).unwrap_or_default();
        self.composer.update(cx, |composer, cx| composer.set_value(words, window, cx));
    }

    /// The open conversation left for none: nothing of it stays drawn.
    pub(crate) fn closed(&mut self) {
        self.pictures.clear();
        self.attached.clear();
        (self.said, self.viewer, self.unseen, self.arrived_from) = (None, None, 0, 0);
        self.rows_changed(true);
    }

    /// The conversation's rows after its lines or opened groups changed: the list told the smallest change (`fresh`: all
    /// of it, a conversation opened).
    pub(crate) fn rows_changed(&mut self, fresh: bool) {
        let state = &self.state;
        let mut rows = shown::rows(&state.lines, &self.folds, self.open_at_work(), |at| state.line_key(at));
        if state.under.is_none() {
            shown::told(&mut rows, &state.lines, &self.beside.told_places(state.page().map(|page| page.open_as()).or(state.selected.as_deref())), state.history == History::Whole);
        }
        if self.goes_on() {
            // What is planned is the conversation's own.
            if state.under.is_none() {
                shown::planned(&mut rows, &state.lines);
            }
            rows.push(Row::Voice { end: state.lines.len() });
        }
        let ids: Vec<shown::Identity> = rows.iter().map(|row| shown::identity(*row, |at| state.line_key(at))).collect();
        if fresh {
            self.lines.reset(rows.len());
        } else if let Some((range, count)) = shown::change(&self.row_ids, &ids) {
            self.lines.splice(range, count);
        }
        (self.rows_shown, self.row_ids) = (rows, ids);
    }

    /// The top of his view: the key of the last line of the row there (older lines join a steps row from its start, never
    /// its end) and how far into that row the view begins.
    pub(crate) fn reading_at(&self) -> Option<(usize, Pixels)> {
        let top = self.lines.logical_scroll_top();
        let line = self.rows_shown.get(top.item_ix)?.lines().end.checked_sub(1)?;
        Some((self.state.line_key(line), top.offset_in_item))
    }

    /// The view back on the row holding the line `key` names, as far into it as before: an older page put above, or
    /// joining the steps row he reads, moves nothing under his pointer (visual-critic e2b7f56c: +48 px, his click missed).
    fn keep_reading(&mut self, key: usize, offset: Pixels) {
        let Some(line) = self.state.line_of(key) else { return };
        // The row itself, not the head of the work around it.
        if let Some(item_ix) = self.rows_shown.iter().rposition(|row| row.lines().contains(&line)) {
            self.lines.scroll_to(ListOffset { item_ix, offset_in_item: offset });
        }
    }

    /// Line `at` changed in place: the row drawing it is measured again.
    fn line_grew(&mut self, at: usize) {
        for row in 0..self.rows_shown.len() {
            if self.rows_shown[row].lines().contains(&at) {
                self.lines.remeasure_items(row..row + 1);
            }
        }
    }

    /// The list draws again at the next frame (it is otherwise reused as it was).
    pub(crate) fn list_changed(&self, cx: &mut Context<Self>) {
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
    pub(crate) fn open_at_work(&self) -> bool {
        self.state.open_state(Utc::now()).is_some_and(|state| matches!(state, RunState::Working | RunState::Waiting))
    }

    pub(crate) fn state_colour(&self, state: RunState) -> Rgba {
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
    pub(crate) fn dot(&self, state: RunState) -> Div {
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

    /// One conversation in the list: read ahead as he points at it, opened as he presses it.
    pub(crate) fn row(&self, index: usize, conversation: &Conversation, now: DateTime<Utc>, focused: bool, cx: &mut Context<Self>) -> impl IntoElement {
        let (run, pointed, pressed) = (conversation.run_id.clone(), conversation.run_id.clone(), conversation.run_id.clone());
        let title = conversation.title.clone();
        self.conversation_line(("row", index), conversation, now, focused, cx)
            .on_hover(cx.listener(move |view, inside: &bool, _, cx| {
                let now = inside.then(|| pointed.clone());
                if *inside || view.hovered.as_deref() == Some(pointed.as_str()) {
                    view.hovered = now;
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
            .on_press(cx.listener(move |view, _: &ClickEvent, window, cx| view.lead(Press::Conversation(run.clone()), title.clone(), window, cx)))
    }

    /// Words that read as a document: markdown drawn (headings, lists, code, links), each line where it was written,
    /// selectable.
    fn prose(&self, index: usize) -> Option<TextView> {
        Some(TextView::new(self.texts.of(self.state.line_key(index))?).selectable(true))
    }

    /// The words of line `index` ready to be drawn.
    fn read_words(&mut self, index: usize, cx: &mut Context<Self>) {
        let Some(line) = self.state.lines.get(index).filter(|line| line.reads()) else { return };
        let words = |said: &str| faithful(&reader_text(said));
        let cx = RefCell::new(cx);
        self.texts.ready(
            self.state.line_key(index),
            &line.text,
            |said| cx.borrow_mut().new(|cx| TextViewState::markdown(&words(said), cx)),
            |text, said| text.update(*cx.borrow_mut(), |text, cx| text.set_text(&words(said), cx)),
        );
    }

    /// Whether row `index` is as high as it will be: a long message is read beside the drawing.
    fn stands_still(&self, index: usize, cx: &App) -> bool {
        let Some(Row::Line(at)) = self.rows_shown.get(index).copied() else { return true };
        self.texts.of(self.state.line_key(at)).is_none_or(|text| !text.read(cx).is_parsing())
    }

    /// The column in a pane `pane` px wide: a new width measures the conversation's rows again.
    pub(crate) fn shown_room(&mut self, pane: f32) {
        let was = std::mem::replace(&mut self.room, room::share(pane));
        if self.room != was {
            self.lines.remeasure_items(0..self.lines.item_count());
        }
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
    pub(crate) fn column(&self) -> (Pixels, Pixels) {
        (px(self.room.left), px(self.room.right))
    }

    /// The work starting at line `first` folded, or opened.
    pub(crate) fn fold(&mut self, first: usize, open: bool, cx: &mut Context<Self>) {
        self.folds.insert(self.state.line_key(first), !open);
        self.rows_changed(false);
        self.read_facts(cx);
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
        block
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
                    .hover(|style| style.text_color(colour.text_strong))
                    .on_press(cx.listener(move |view, _: &ClickEvent, _, cx| view.fold(first, open, cx)))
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
    /// own words; a press opens the first of them whole.
    fn steps(&self, first: usize, end: usize, cx: &mut Context<Self>) -> AnyElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let steps = &self.state.lines[first..end];
        let Some(last) = steps.last() else { return Empty.into_any_element() };
        let key = self.state.line_key(first);
        let shown = self.viewed().is_some_and(|at| (first..end).contains(&at));
        let (left, right) = self.column();
        let told = self.facts.told(&self.state.lines, first, end);
        let at_work = self.open_at_work() && (told.open || end == self.state.lines.len());
        // At its right, how long it has been at work, that it did not go through, or its size.
        let (mark, said) = if at_work {
            let since = (Utc::now().timestamp_millis() as f64 / 1e3 - last.at).max(0.0);
            (colour.primary_text, vec![(colour.text_weak, lasted(since as i64, self.language))])
        } else if told.failed > 0 {
            let words = if steps.len() > 1 { fill(self.language.some_failed(), told.failed) } else { self.language.step_failed().to_owned() };
            (colour.danger, vec![(colour.danger, words)])
        } else if told.refused > 0 {
            let words = if steps.len() > 1 { fill(self.language.some_refused(), told.refused) } else { self.language.step_refused().to_owned() };
            (colour.warning, vec![(colour.warning, words)])
        } else {
            let size = told.size(kinds::kind(last.tool.as_deref()).size, self.language);
            let tint = |put_in: Option<bool>| put_in.map_or(colour.text_weak, |put_in| if put_in { colour.success } else { colour.danger });
            (if told.done { colour.success } else { colour.border_strong }, size.into_iter().map(|(put_in, words)| (tint(put_in), words)).collect())
        };
        div()
            .w_full()
            .pl(left + theme.size.s24)
            .pr(right)
            .pb(theme.size.s8)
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
                    .px(theme.size.s8)
                    .py(theme.size.s4)
                    // A thumb's height on a phone.
                    .when(self.phone, |row| row.min_h(px(52.0)).px(theme.size.s12))
                    .rounded(theme.size.radius_control)
                    .text_size(theme.size.small)
                    .line_height(theme.size.small_line)
                    .bg(if shown { colour.primary_ground } else { colour.raised })
                    .hover(|style| style.bg(colour.hover))
                    .on_press(cx.listener(move |view, _: &ClickEvent, _, cx| view.open_step(first, cx)))
                    .child(div().flex_none().size(px(8.0)).rounded_full().bg(mark))
                    .child(div().flex_none().font_weight(FontWeight::BOLD).text_color(colour.text).child(kinds::words(last.tool.as_deref(), self.language)))
                    .when(steps.len() > 1, |row| row.child(div().flex_none().text_color(colour.text_weak).child(format!("×{}", steps.len()))))
                    .child(div().flex_1().min_w_0().truncate().text_color(colour.text).child(step_words(last)))
                    .children(said.into_iter().map(|(tint, words)| div().flex_none().text_size(theme.size.caption).text_color(tint).child(words))),
            )
            .children(self.media(steps.iter().flat_map(|step| &step.media).filter(|media| media.kind == api::MediaKind::File), cx))
            .into_any_element()
    }

    /// The key that copies an answer, on its first line; pressed, it says so.
    /// What an answer leaves at its right for its copy key; words on their way to be one leave it too, so they never wrap again.
    fn copy_room(&self) -> Pixels {
        px(if self.phone { 32.0 } else { 72.0 })
    }

    fn copy_key(&self, index: usize, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let key = self.state.line_key(index);
        let copied = self.copied_line == Some(key);
        let (icon, words) = if copied { (IconName::Check, self.language.copied_answer()) } else { (IconName::Copy, self.language.copy()) };
        let whole = self.language.copy_answer();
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
            .hover(move |style| style.bg(colour.hover).text_color(colour.text_strong))
            .child(self.icon(icon, 14.0, if copied { colour.success } else { colour.text_weak }))
            .when(!self.phone, |key| key.child(words))
            .tooltip(move |_, cx| cx.new(|_| Words(whole.into(), px(0.0))).into())
            .on_press(cx.listener(move |view, _: &ClickEvent, _, cx| {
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

    /// His words as he sent them: when, over them.
    /// Over his own words: to whom, when, and from where; over what an agent asked of this one: that an agent did.
    fn asked_on(&self, at: f64, his: bool) -> String {
        if !his {
            return format!("{} · {}", self.language.an_agent_asked(), moment(at, self.language));
        }
        let agent = self.agent().map(|agent| fill(self.language.you_to(), &agent.title));
        let editor = self.state.selected.as_deref().is_some_and(|run| run.starts_with(EDITOR));
        [Some(agent.as_deref().unwrap_or(self.language.you_to_lead())), Some(&moment(at, self.language)), editor.then(|| self.language.in_your_editor())].into_iter().flatten().collect::<Vec<_>>().join(" · ")
    }

    fn bubble(&self, when: String, words: impl IntoElement) -> Div {
        let (size, colour) = (self.theme.size, self.theme.colour);
        div()
            .max_w(relative(0.8))
            .px(size.s16)
            .py(size.s12)
            .rounded(size.radius_container)
            .bg(colour.primary_ground)
            .border_1()
            .border_color(colour.primary_border.alpha(0.25))
            .text_size(size.body)
            .line_height(size.body_line)
            .text_color(colour.text_strong)
            .child(div().pb(size.s4).text_size(size.caption).line_height(size.caption_line).font_weight(FontWeight::SEMIBOLD).text_color(colour.primary_text).child(when))
            .child(words)
    }

    /// Line `index`; `within` an open work, it reads as one of its rows: smaller, and named by the work's head.
    fn line(&self, index: usize, within: bool, cx: &mut Context<Self>) -> AnyElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let Some(item) = self.state.lines.get(index) else { return div().into_any_element() };
        let mine = item.kind == ItemKind::Sent;
        let (left, right) = self.column();
        let block = div().w_full().pl(left).pr(right).py(theme.size.s4).flex().flex_col().when(mine, |block| block.items_end()).gap(theme.size.s4);
        let body = match item.kind {
            ItemKind::Sent => self.bubble(self.asked_on(item.at, item.by_person()), self.prose(index).map_or_else(|| Empty.into_any_element(), IntoElement::into_any_element)).into_any_element(),
            // The turn's answer, its copy key at the right of its first line.
            ItemKind::Final => div()
                .relative()
                .w_full()
                .pr(self.copy_room())
                .text_size(theme.size.body)
                .line_height(px(ANSWER_LINE))
                .text_color(colour.text_strong)
                .children(self.prose(index))
                .child(div().absolute().top_0().right_0().child(self.copy_key(index, cx)))
                .into_any_element(),
            ItemKind::Said | ItemKind::Stated if within => div().w_full().pl(theme.size.s24).text_size(theme.size.body).line_height(px(ANSWER_LINE)).text_color(colour.text_strong).children(self.prose(index)).into_any_element(),
            // At the answer's size: a live one becoming the answer never re-wraps (visual-critic 02b78485 #4).
            ItemKind::Said | ItemKind::Stated => div().w_full().pr(self.copy_room()).text_size(theme.size.body).line_height(px(ANSWER_LINE)).text_color(colour.text_strong).children(self.prose(index)).into_any_element(),
            ItemKind::Step => return self.steps(index, index + 1, cx),
            ItemKind::Error => div().w_full().px(theme.size.s12).py(theme.size.s8).rounded(theme.size.radius_control).bg(colour.danger_ground).text_color(colour.danger).children(self.prose(index)).into_any_element(),
            ItemKind::Check => div().text_size(theme.size.caption).text_color(colour.text_weak).child(check_words(&item.text, self.language)).into_any_element(),
            ItemKind::Notice => div().text_size(theme.size.caption).text_color(colour.text_weak).child(notice_words(item, self.language)).into_any_element(),
            ItemKind::Compacted | ItemKind::Other => div().text_size(theme.size.caption).text_color(colour.text_weak).italic().child(item.text.clone()).into_any_element(),
        };
        // Right-click: its words to the clipboard.
        let copied = item.text.clone();
        let key = self.state.line_key(index);
        let copy = self.language.copy();
        let block = block.id(("line", key)).child(body).children(self.media(item.media.iter(), cx)).context_menu(move |menu, _, _| {
            let copied = copied.clone();
            menu.item(PopupMenuItem::element(move |_, _| div().flex_1().cursor_pointer().child(copy)).on_click(move |_, _, cx| cx.write_to_clipboard(ClipboardItem::new_string(copied.clone()))))
        });
        // A line arriving live fades in (once: its key keeps the animation's state); the ones there at opening are just there.
        if index >= self.arrived_from {
            block.with_animation(("arrive", key), Animation::new(FADE).with_easing(ease_out_quint()), |block, delta| block.opacity(delta)).into_any_element()
        } else {
            block.into_any_element()
        }
    }

    pub(crate) fn live_words(&self) -> (Rgba, String, Option<String>) {
        let (colour, language) = (&self.theme.colour, self.language);
        match &self.state.live {
            Live::Opening => (colour.text_weak, language.opening().into(), None),
            Live::Following => (colour.success, language.live().into(), None),
            Live::Retrying(why) => (colour.warning, language.reconnecting().into(), Some(error_words(why, false, language))),
            Live::Stopped(why) => (colour.danger, language.cut().into(), Some(error_words(why, false, language))),
        }
    }

    /// Just sent to a run that had ended: taken up, until the agent's first line or the list says so.
    pub(crate) fn resuming(&self, open: &Conversation) -> bool {
        let ended = self.state.state_of(open, Utc::now()).ended();
        ended
            && (self.sending
                || self.sent_at.as_ref().is_some_and(|(run, at, held)| *run == open.run_id && at.elapsed() < RESUME_WAIT && held.is_none_or(|held| self.state.lines.iter().skip(held).all(|line| line.kind == ItemKind::Sent))))
    }

    /// What is open, whole; else his projects beside what waits on him, and the box that starts a conversation.
    fn chat(&mut self, cx: &mut Context<Self>) -> AnyElement {
        if let Some(view) = self.visiting() {
            return div().size_full().child(view.clone()).into_any_element();
        }
        if let Some(view) = self.talking() {
            return div().size_full().child(view.clone()).into_any_element();
        }
        // The app's window has no page of its own: a file he opened, or its ground until his screen is read.
        if self.lent() {
            return div().size_full().bg(self.theme.colour.page).children(self.read.clone()).into_any_element();
        }
        if self.state.selected.is_some() || self.in_project {
            return self.page(cx);
        }
        let theme = self.theme.clone();
        let list = |width: StyleRefinement| Pane::cached(&self.list_pane, width);
        let main = match &self.read {
            Some(read) => div().flex_1().min_h_0().child(read.clone()).into_any_element(),
            None => div()
                .flex_1()
                .min_h_0()
                .flex()
                .flex_col()
                .child(if self.phone { list(StyleRefinement::default().flex_1().w_full().min_h_0()).into_any_element() } else { self.waits_page(cx) })
                .child(self.composer_bar(cx))
                .into_any_element(),
        };
        let main = div().flex_1().min_w_0().h_full().flex().flex_col().child(main);
        if self.phone {
            return main.into_any_element();
        }
        div()
            .size_full()
            .flex()
            .child(list(StyleRefinement::default().w(self.sidebar_width).h_full().flex_none()))
            // The list's edge: dragged, it sets the list's width.
            .child(
                div()
                    .id("list-edge")
                    .w(px(6.0))
                    .mx(px(-3.0))
                    .h_full()
                    .flex_none()
                    .cursor(CursorStyle::ResizeColumn)
                    .hover(|style| style.bg(theme.colour.border_weak))
                    .on_drag(EdgeDrag, |drag, _, _, cx| cx.new(|_| drag.clone())),
            )
            .child(main)
            .on_drag_move(cx.listener(|view, event: &DragMoveEvent<EdgeDrag>, _, cx| {
                view.sidebar_width = (event.event.position.x - view.theme.size.rail).clamp(px(LIST_RANGE.0), px(LIST_RANGE.1));
                view.list_changed(cx);
                cx.notify();
            }))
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
        let sought = self.sought(cx);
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
                    // Nothing of it stands over the places its lines will take.
                    .opacity(if opening && empty { 0.0 } else { entering }).top(px(TRAVEL * (1.0 - entering)))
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
                                    view.read_words(at, cx);
                                }
                                match row {
                                    Row::Line(at) => view.line(at, shown::within(&view.rows_shown, index), cx),
                                    Row::Work { first, end, open } => view.work(first, end, open, cx),
                                    Row::Steps { first, end } => view.steps(first, end, cx),
                                    Row::Output { .. } => view.output_room(),
                                    Row::Plan { first, end, open } => view.plan(first, end, open, cx),
                                    Row::Voice { .. } => view.voice(),
                                    Row::Told { key, .. } => view.news(key, cx),
                                }
                            }),
                        )
                        .size_full()
                        .py(theme.size.s12),
                    ),
            )
            .children(self.pinned(cx))
            .child(Scrollbar::vertical(&self.lines))
            // Opening with nothing kept: its lines' places drawn at once, pulsing until they come (the header's chip
            // says « Ouverture… »), never a blank pane.
            .when(opening && empty, |pane| pane.child(self.skeleton()))
            .children(sought)
            // Its lines could not be read: said, with a way to try again (never an empty pane without words).
            .when_some(unread, |pane, (run, why)| {
                                pane.child(
                    div().absolute().top_0().bottom_0().w_full().flex().flex_col().items_center().justify_center().gap(theme.size.s12)
                        .child(div().max_w(px(520.0)).text_color(colour.text).child(why))
                        .child(self.button("read-again", self.language.retry(), false).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| {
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
                        self.pill(self.language.older_unread()).id("older-again").on_press(cx.listener(|view, _: &ClickEvent, _, cx| {
                            let older = view.state.ask_older_again();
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
                            .child(self.language.counted(unseen, self.language.one_new(), self.language.new()))
                            .on_press(cx.listener(|view, _: &ClickEvent, _, cx| view.to_end(cx))),
                    ),
                )
            })
            // Beside the lines: his messages one by one, and the end.
            .when(!self.phone && !empty, |pane| {
                let keys = [("his-before", IconName::ArrowUp, self.language.his_before(), Some(false)), ("his-after", IconName::ArrowDown, self.language.his_after(), Some(true)), ("the-end", IconName::ArrowDownToLine, self.language.to_the_end(), None)];
                let keys = keys.map(|(id, icon, words, way)| {
                    self.glyph(id, icon, words).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| match way {
                        Some(after) => view.to_his(after, cx),
                        None => view.to_end(cx),
                    }))
                });
                pane.child(div().absolute().bottom(theme.size.s8).right(px((self.room.right - BESIDE).max(0.0))).flex().flex_col().children(keys))
            })
    }

    /// The conversation at its end, followed from there.
    fn to_end(&mut self, cx: &mut Context<Self>) {
        self.lines.scroll_to_end();
        self.lines.set_follow_mode(FollowMode::Tail);
        self.unseen = 0;
        cx.notify();
    }

    /// The conversation at his message before what is shown, or the one after it; past the last one, its end.
    fn to_his(&mut self, after: bool, cx: &mut Context<Self>) {
        let top = self.lines.logical_scroll_top();
        // Into a message's own lines, the one before is that message.
        let at = top.item_ix + usize::from(!after && top.offset_in_item > px(1.0));
        match shown::his_nearest(&self.rows_shown, &self.state.lines, at, after) {
            None if after => return self.to_end(cx),
            row => {
                self.glide = None;
                self.lines.pause_following_tail();
                self.lines.scroll_to(ListOffset { item_ix: row.unwrap_or(0), offset_in_item: px(0.0) });
            }
        }
        cx.notify();
    }

    /// The box he writes to the open conversation in, under its stream: open once its stream answered (its channel known).
    /// His message on its way, as his messages are drawn, under the stream: « Envoi… » until the server has it.
    pub(crate) fn pending_bubble(&self) -> Option<impl IntoElement> {
        let (_, words, _) = self.pending.as_ref().filter(|(run, _, _)| self.state.selected.as_deref() == Some(run.as_str()))?;
        let theme = &self.theme;
        let (left, right) = self.column();
        Some(
            div().flex_none().w_full().pl(left).pr(right).pt(theme.size.s8).flex().flex_col().items_end().gap(theme.size.s4)
                .child(self.bubble(format!("{} · {}", self.language.you(), if self.sending { self.language.sending() } else { self.language.sent() }), words.clone()))
                .with_animation("pending", Animation::new(FADE).with_easing(ease_out_quint()), |bubble, delta| bubble.opacity(delta)),
        )
    }

    pub(crate) fn composer_bar(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        // A new conversation needs no channel: its start makes one.
        let starting = self.state.selected.is_none();
        // Under no conversation and in no project: he says which one it is for.
        let apart = starting && !self.in_project;
        let going = matches!(self.launch, Some(Launch::Going(_)));
        let first = self.allows_first();
        let ready = if starting { self.state.project.is_some() } else { self.state.channel.is_some() || first };
        let empty = self.attached.is_empty() && self.composer.read(cx).value().trim().is_empty();
        let open = ready && !self.sending && !going && self.files_ready() && !empty;
        let words = match () {
            () if self.sending || going && !starting => language.sending(),
            () if starting => language.start(),
            () if first => language.allow_and_send(),
            () => language.send(),
        };
        let send = if self.phone { self.button("send", "", open).w(px(44.0)).px(px(0.0)).rounded_full().child(self.icon(IconName::ArrowUp, 20.0, if open { colour.on_primary } else { colour.text_weak })) } else { self.button("send", words, open).min_w(px(112.0)) };
        let send = send.flex_none().when(!open, |key| key.border_0().bg(colour.primary_ground).text_color(colour.text_weak)).on_press(cx.listener(|view, _: &ClickEvent, window, cx| view.send(window, cx))).when(!open, |key| key.cursor_default());
        let field = div().flex_1().min_w_0().child(Textarea::new(&self.composer).appearance(false).large().on_paste({
            let view = cx.weak_entity();
            move |item, _, cx| view.update(cx, |view, cx| view.paste(item, cx)).unwrap_or(false)
        }));
        let row = div().flex().items_center().gap(size.s8);
        let at_work = self.open_at_work();
        let computer = self.computer_key(cx);
        let marks = self.sending_marks();
        let note = self.press_words().map(|note| div().px(size.s4).text_size(size.small).line_height(size.small_line).text_color(colour.text).child(note));
        let model = self.model_key(cx);
        let (voice, spoken) = (self.voice_key(cx), self.voice_said(cx));
        let what = self.said.clone().or_else(|| self.refused.as_ref().map(|(_, _, why)| (Tone::Bad, why.clone())));
        let what = what.or_else(|| match &self.launch {
            Some(Launch::Refused(why)) if apart || !starting => Some((Tone::Bad, why.clone())),
            Some(Launch::Going(said)) if apart || (!starting && said.is_some()) => Some((Tone::Quiet, said.clone().unwrap_or_else(|| language.starting().to_owned()))),
            _ => None,
        });
        // Under the column.
        let (left, right) = if apart { (px(if self.phone { PHONE_GUTTER } else { GUTTER }), px(if self.phone { PHONE_GUTTER } else { GUTTER })) } else { self.column() };
        div()
            .flex_none()
            .pl(left)
            .pr(right)
            .pt(size.s8)
            .pb(size.s12)
            .flex()
            .flex_col()
            .gap(size.s8)
            .when(self.phone && !apart, |bar| bar.child(self.phone_keys(self.its_project(self.state.page(), cx).as_ref(), cx)))
            .children(what.map(|(tone, words)| div().text_size(size.caption).text_color(tone.tint(&colour)).child(words)))
            .child(
                div()
                    .relative()
                    .child(self.spots.at(Spot::Box))
                    .children(spoken)
                    .w_full()
                    .p(size.s12)
                    .flex()
                    .flex_col()
                    .gap(size.s8)
                    .rounded(size.radius_shell)
                    .bg(colour.panel)
                    .border_1()
                    .border_color(colour.text_weak)
                    .children(self.attachments(cx))
                    .map(|card| {
                        if apart {
                            return card.when(!self.phone || self.state.project.is_some(), |card| card.child(div().flex().gap(size.s8).child(self.choose_key(cx)).children(computer.filter(|_| !self.phone)))).child(row.map(|row| if self.phone { row.child(self.attach_key(cx)).child(field) } else { row.child(field).child(self.attach_key(cx)) }).children(voice).child(send));
                        }
                        if self.phone {
                            // Where it runs and what moves in it, then the box on one line with its keys.
                            let asked = self.beside.asked.last().map(|asked| asked.entry.at);
                            let up = asked.map(|at| self.glyph("to-request", IconName::ArrowUp, language.back_to_request()).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| view.to_request(at, cx))));
                            let stop = at_work.then(|| self.stop_key(cx));
                            let line = div().h(px(44.0)).flex().items_center().gap(size.s8);
                            return card
                                .gap(size.s4)
                                .child(line.children(computer).children(up).children(stop))
                                .child(row.child(self.attach_key(cx)).children(voice).child(field).child(send))
                                .children(note);
                        }
                        card.child(field).child(
                            row.children(computer)
                                .child(self.attach_key(cx))
                                .children(voice)
                                .child(div().flex_1())
                                .children(marks)
                                .children(model)
                                .when(at_work, |row| row.child(self.stop_key(cx)))
                                .child(send),
                        )
                        .children(note)
                    }),
            )
    }

    /// A round-ended word with its icon, in the box he writes in.
    fn chip_of(&self, icon: IconName, words: impl Into<SharedString>) -> Div {
        let (size, colour) = (self.theme.size, self.theme.colour);
        div().min_w_0().h(px(32.0)).px(size.s12).flex().items_center().gap(size.s4).rounded_full().border_1().border_color(colour.border_strong).text_color(colour.text_strong).child(self.icon(icon, 16.0, colour.text)).child(div().min_w_0().truncate().child(words.into()))
    }

    /// Which project his next conversation is for, and the ones to choose among.
    fn choose_key(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let words = self.state.project.as_ref().map_or_else(|| self.language.choose_project().to_owned(), |project| project.name.clone());
        let choices = self.choosing.then(|| {
            let projects: Vec<Named> = self.projects.read(cx).rows().iter().map(|project| Named { id: project.id.clone(), name: project.name.clone() }).collect();
            let lines = projects.into_iter().enumerate().map(|(at, project)| {
                let tile = self.tile(self.letters(&project.id, cx), self.project(&project.id, cx).and_then(|project| project.colour).as_deref(), 24.0);
                div().id(("choose", at)).h(px(36.0)).px(size.s8).flex().items_center().gap(size.s8).rounded(size.radius_control).text_color(colour.text_strong).hover(move |style| style.bg(colour.hover)).child(tile).child(div().min_w_0().truncate().child(project.name.clone())).on_press(cx.listener(
                    move |view, _: &ClickEvent, window, cx| {
                        cx.stop_propagation();
                        view.state.project = Some(project.clone());
                        view.choosing = false;
                        // The computer he came from to write on it stays his choice.
                        let picked = view.beside.aboard.picked.take();
                        view.beside = Beside::default();
                        view.beside.aboard.picked = picked;
                        view.read_aboard(cx);
                        view.composer.update(cx, |composer, cx| composer.focus(window, cx));
                        cx.notify();
                    },
                ))
            });
            let card = div().id("choices").occlude().w(px(280.0)).max_h(px(360.0)).overflow_y_scroll().p(size.s8).flex().flex_col().rounded(size.radius_container).bg(colour.panel).border_1().border_color(colour.border).shadow_lg().children(lines.collect::<Vec<_>>());
            div().absolute().left_0().bottom(px(36.0)).child(deferred(card).with_priority(2))
        });
        div()
            .id("choose")
            .relative()
            .on_press(cx.listener(|view, _: &ClickEvent, _, cx| {
                view.choosing = !view.choosing;
                cx.notify();
            }))
            .on_mouse_down_out(cx.listener(|view, _: &MouseDownEvent, _, cx| {
                if std::mem::take(&mut view.choosing) {
                    cx.notify();
                }
            }))
            .child(self.chip_of(IconName::Folder, words).child(self.icon(IconName::ChevronRight, 14.0, colour.text)))
            .children(choices)
    }

    /// The round key that stops the agent at work.
    fn stop_key(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let colour = self.theme.colour;
        let stopping = self.stopping.is_some() && self.stopping == self.state.selected;
        if stopping {
            return div().id("stop").flex_none().h(px(40.0)).px(self.theme.size.s8).flex().items_center().gap(self.theme.size.s8).text_color(colour.danger).child(self.turning(20.0, colour.danger)).child(self.language.stopping());
        }
        self.glyph_of("stop", IconName::CircleStop, 22.0, colour.danger, self.language.stop()).size(px(40.0)).rounded_full().border_1().border_color(colour.danger).when(self.state.channel.is_none(), |key| key.opacity(0.4)).on_press(cx.listener(|view, _: &ClickEvent, _, cx| view.stop(cx)))
    }

    /// Where a conversation's lines will be, while they are read: a speaker and lines of words, in the reading column.
    pub(crate) fn skeleton(&self) -> impl IntoElement {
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

    /// The window's first frame: its grounds, nothing to lay out or shape.
    fn shell(&self) -> impl IntoElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let ground = |width: Pixels| div().flex_none().w(width).h_full().bg(colour.panel).border_r_1().border_color(colour.border_weak);
        div().size_full().flex().bg(colour.page).when(!self.phone && !self.lent(), |shell| shell.child(ground(size.rail)).when(self.state.selected.is_none(), |shell| shell.child(ground(self.sidebar_width))))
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
                                .child(self.button("reopen", self.language.reopen(), true).flex_1().on_press(move |_, _, _| here.open(&again)))
                                .child(self.button("copy-page", if copied { self.language.copied() } else { self.language.copy_link() }, false).flex_1().on_press(cx.listener(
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
                        .child(self.button("retry", if again { self.language.sign_in() } else { self.language.retry() }, true).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| {
                            view.state.phase = Phase::SigningIn;
                            view.tried_at = Some(chrono::Local::now());
                            view.sign_in(again, cx);
                            cx.notify();
                        })))
                    }),
            )
            .into_any_element()
    }

    /// How the window is shared `width` wide: his places, the list or what stands on each side, and the conversation's pane.
    fn share(&mut self, width: Pixels) {
        let size = self.theme.size;
        self.phone = width <= size.phone;
        let left = if self.phone { px(0.0) } else { size.rail };
        let open = self.state.selected.is_some() || self.in_project;
        self.side = if open { self.sides(width - left) } else { px(0.0) };
        let beside = if open || self.phone { self.side } else { self.sidebar_width };
        self.pane_left = left + beside;
        self.pane_width = width - self.pane_left - self.side;
    }

    /// Whether the open conversation is long and read: the bench plays on it.
    pub(crate) fn settled(&self) -> bool {
        self.state.live == Live::Following && self.state.lines.len() > 10
    }

    /// Whether something he reads is open in the conversation's place.
    pub(crate) fn reads(&self) -> bool {
        self.read.is_some()
    }

    /// The middle of the conversation's lines in the window.
    pub(crate) fn pane_middle(&self, window: &Window) -> Point<Pixels> {
        point(self.pane_left + self.pane_width / 2.0, window.viewport_size().height / 2.0)
    }

    /// `words` typed at the end of the box.
    pub(crate) fn play_words(&mut self, words: &'static str, window: &mut Window, cx: &mut Context<Self>) {
        self.composer.update(cx, |composer, cx| composer.insert(words, window, cx));
    }

    /// The last work of the conversation opened, or closed when it is open.
    pub(crate) fn play_work(&mut self, cx: &mut Context<Self>) {
        let last = self.rows_shown.iter().rev().find_map(|row| match *row {
            Row::Work { first, open, .. } | Row::Plan { first, open, .. } => Some((first, open)),
            _ => None,
        });
        if let Some((first, open)) = last {
            self.fold(first, open, cx);
        }
    }
}

impl Galaius {
    /// What became of the file he last saved.
    #[cfg(not(target_family = "wasm"))]
    fn kept(&self, window: &Window, cx: &App) -> Option<AnyElement> {
        crate::kept::line(self, self.language, window, cx)
    }

    /// The browser says it.
    #[cfg(target_family = "wasm")]
    fn kept(&self, _: &Window, _: &App) -> Option<AnyElement> {
        None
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
        self.share(window.viewport_size().width);
        self.turn_page(window, cx);
        self.talks(window, cx);
        self.put_said(window, cx);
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
        if self.progress(self.entered_since, ENTER) < 1.0 {
            window.request_animation_frame();
        }
        // His language, once he is known.
        if let Some(language) = language_of(&self.state).filter(|language| *language != self.language) {
            self.language = language;
            self.search.update(cx, |search, cx| search.set_placeholder(language.search(), window, cx));
            self.connectors.update(cx, |board, cx| board.speak(language, window, cx));
            self.manner(cx);
        }
        let agent = self.agent().map(|agent| fill(self.language.write_to(), &agent.title));
        let hint = if self.state.selected.is_none() && self.state.project.is_none() { if self.phone { self.language.choose_first() } else { self.language.choose_then_ask() } } else { self.language.write() };
        let hint = agent.map_or(SharedString::from(hint), SharedString::from);
        if std::mem::replace(&mut self.hint, hint.clone()) != hint {
            self.composer.update(cx, |composer, cx| composer.set_placeholder(hint, window, cx));
        }
        let theme = self.theme.clone();
        let body = match self.state.phase.clone() {
            // A kept session draws the window from its first frame: its rows come as they are read.
            Phase::Ready | Phase::Starting => {
                let screen = match self.screen {
                    _ if self.lent() => self.chat(cx),
                    Screen::Chat => self.chat(cx),
                    Screen::Home => match &self.read {
                        Some(read) => read.clone().into_any_element(),
                        None => div().size_full().flex().flex_col().child(self.waits_page(cx)).into_any_element(),
                    },
                    Screen::Connectors => self.connectors.clone().into_any_element(),
                    Screen::Sheet(at) => self.rooms.get(&at).map(|room| room.view().into_any_element()).unwrap_or_else(|| Empty.into_any_element()),
                };
                let screen = div().flex_1().min_w_0().min_h_0().child(screen);
                if self.lent() {
                    div().size_full().flex().child(screen.h_full()).into_any_element()
                } else if self.phone {
                    // What is open has a head of its own.
                    let open = self.screen == Screen::Chat && (self.state.selected.is_some() || self.in_project || self.visited.is_some());
                    div().size_full().flex().flex_col().when(!open, |body| body.child(self.phone_head(cx))).child(screen.w_full()).when(!open, |body| body.child(self.phone_bar(cx))).into_any_element()
                } else {
                    div().size_full().flex().child(self.rail(cx)).child(screen.h_full()).into_any_element()
                }
            }
            Phase::SigningIn => self.notice(self.language.signing_in(), self.language.allow().into(), None, cx),
            Phase::Failed(why) => self.notice(self.language.not_signed_in(), error_words(&why, true, self.language), Some(why), cx),
        };
        div()
            .size_full()
            .key_context("GalaiusWindow")
            .track_focus(&self.focus)
            // A file let go anywhere in the window is for his next message.
            .on_drop(cx.listener(|view, dropped: &ExternalPaths, _, cx| view.drop_files(dropped, cx)))
            // After keys, the toolkit takes no element for pointed at until the pointer moves, and a file dragged in
            // is no such move: without this one, a file let go right after typing is ignored.
            .on_drag_move::<ExternalPaths>(cx.listener(|view, drag: &DragMoveEvent<ExternalPaths>, window, cx| {
                if !std::mem::replace(&mut view.held, true) {
                    cx.notify();
                }
                if window.last_input_was_keyboard() {
                    let moved = PlatformInput::MouseMove(drag.event.clone());
                    window.defer(cx, move |window, cx| {
                        window.dispatch_event(moved, cx);
                    });
                }
            }))
            .on_action(cx.listener(|view, _: &PasteHere, _, cx| {
                if let Some(item) = cx.read_from_clipboard() {
                    view.paste(&item, cx);
                }
            }))
            .on_action(cx.listener(|view, _: &NextConversation, _, cx| view.walk(1, cx)))
            .on_action(cx.listener(|view, _: &PreviousConversation, _, cx| view.walk(-1, cx)))
            .on_action(cx.listener(|view, _: &Search, window, cx| {
                view.finding = false;
                view.find(window, cx);
            }))
            .on_action(cx.listener(|view, _: &ClearSearch, window, cx| {
                if view.file.take().is_some() {
                    return cx.notify();
                }
                if view.viewer.is_some() {
                    return view.close_step(cx);
                }
                if let Screen::Sheet(at) = view.screen {
                    let room = view.rooms[&at].clone();
                    room.close(window, cx);
                    return;
                }
                if std::mem::take(&mut view.menu) || view.touring.take().is_some() || std::mem::take(&mut view.guiding) || std::mem::take(&mut view.choosing) || view.read.take().is_some() {
                    return cx.notify();
                }
                view.search.update(cx, |search, cx| search.set_value("", window, cx));
                view.query.clear();
                view.finding = false;
                // The whole list again (visual-critic 7595fe80: Escape emptied the field and kept the results).
                view.seek(cx);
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
            .children(self.file.clone())
            .children(self.viewer(window, cx))
            .children(self.held_files(cx))
            .children(Some(()).filter(|()| !self.lent()).and_then(|()| self.tour(window, cx)))
            .children(self.kept(window, cx))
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
        "key_refused" => language.key_refused(),
        "provider_refused" => language.key_unchecked(),
        pcs::HOLDS_EVERYTHING => language.holds_everything(),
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

pub(crate) fn state_words(state: RunState, language: Language) -> &'static str {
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

/// A step as one line: the words the stream gives it, else what it acts on (its first argument's value: the path, the
/// pattern, the address), else its input's first line.
pub(crate) fn step_words(item: &TranscriptItem) -> String {
    let said = reader_text(&item.text);
    let asked = [&item.text, &item.input].into_iter().filter(|said| said.contains("[{")).find_map(|said| step::question(said));
    if let Some(asked) = asked {
        return asked;
    }
    if let Some(line) = said.lines().find(|line| !line.trim().is_empty()) {
        return line.trim().to_owned();
    }
    let input = item.input.trim();
    // A message to another agent: what it is about, never the address it goes to.
    if let Some(about) = argument(input, "summary").or_else(|| argument(input, "message")) {
        return about.lines().next().unwrap_or("").to_owned();
    }
    if let Ok(serde_json::Value::Object(arguments)) = serde_json::from_str::<serde_json::Value>(input) {
        let said: Vec<_> = arguments.values().filter_map(serde_json::Value::as_str).collect();
        if !said.is_empty() {
            let read = said.into_iter().find(|value| !kinds::machine_name(value)).unwrap_or("");
            return read.lines().next().unwrap_or("").to_owned();
        }
    }
    // `key='value' other='…'`: the first value; unquoted (`actions=[…]`): what follows the `=`, on one line.
    if let Some((_, rest)) = input.split_once("='") {
        if let Some((value, _)) = rest.split_once('\'') {
            return if kinds::machine_name(value) { String::new() } else { value.to_owned() };
        }
    }
    if let Some((key, rest)) = input.split_once('=') {
        if !key.is_empty() && key.chars().all(|letter| letter.is_alphanumeric() || letter == '_') {
            return rest.lines().next().unwrap_or("").trim().to_owned();
        }
    }
    input.lines().find(|line| !line.trim().is_empty()).unwrap_or("").trim().to_owned()
}

/// What `name='…'` (or `"…"`) holds in a step's arguments as they are written.
fn argument(input: &str, name: &str) -> Option<String> {
    ['\'', '"'].into_iter().find_map(|quote| {
        let (_, rest) = input.split_once(&format!("{name}={quote}")).filter(|(before, _)| before.is_empty() || before.ends_with(' '))?;
        let end = rest.find(&format!("{quote} ")).or_else(|| rest.rfind(quote)).unwrap_or(rest.len());
        Some(rest[..end].replace("\\n", "\n")).filter(|value| !value.trim().is_empty())
    })
}

/// What the machinery of a conversation told it, in one line of ours.
fn notice_words(item: &TranscriptItem, language: Language) -> String {
    let said = reader_text(&item.text);
    let first = said.lines().next().unwrap_or("").trim();
    if let Some(end) = item.input.strip_prefix(api::TASK_NOTICE) {
        let words = match end {
            "completed" => language.task_done(),
            "failed" => language.task_failed(),
            "killed" => language.task_timed_out(),
            _ => language.task_stopped(),
        };
        return if first.is_empty() { words.into() } else { format!("{words} · {first}") };
    }
    match item.input.as_str() {
        "limit-resume" => language.resumed_after_limit().into(),
        "login-resume" => language.resumed_after_login().into(),
        "cut-resume" => language.resumed_after_cut().into(),
        "folder-restored" => language.folder_back().into(),
        "spawn-line" => language.agent_not_started().into(),
        "silence-watch" => language.agent_silent().into(),
        "hand-over" => first.rsplit_once(" — suite sur ").map_or_else(|| first.to_owned(), |(_, on)| fill(language.went_on_on(), on)),
        "" | "operator" => language.you_resumed().into(),
        // « Resume », pressed by an agent.
        _ if first.starts_with(api::RESUMED) => language.resumed_after_cut().into(),
        _ => first.to_owned(),
    }
}

/// The command a step runs; empty for a step that runs none.
pub(crate) fn step_command(item: &TranscriptItem) -> String {
    if !kinds::runs(item.tool.as_deref()) {
        return String::new();
    }
    let input = item.input.trim();
    let whole = serde_json::from_str::<serde_json::Value>(input).ok().and_then(|input| input["command"].as_str().map(str::to_owned));
    // `command='…' timeout=…`: what the quotes hold.
    whole.or_else(|| input.strip_prefix("command='").map(|rest| rest.split_once("' ").map_or(rest.trim_end_matches('\''), |(command, _)| command).to_owned())).unwrap_or_else(|| input.to_owned())
}

/// How a conversation stands, in a word: a limit it stopped on before that it stopped.
pub(crate) fn stands(row: &Conversation, state: RunState, language: Language) -> &'static str {
    match row.ended_why.as_deref().filter(|_| state.ended()) {
        Some("usage_limit") => language.usage_limit(),
        Some("capped") => language.capped(),
        _ => state_words(state, language),
    }
}

/// Tags its harness wraps around what it adds to a message, dropped whole with what they hold (the platform's page never
/// shows them either).
const HARNESS_TAGS: [&str; 2] = ["reasoning_effort", "system-reminder"];

/// A line's words as he reads them, as the platform's page reads them (`readerText`): its provenance line, the
/// `[Agent content]` marks and the harness's own tags left out.
fn reader_text(text: &str) -> String {
    // Its line, and the record it opens written on the next one.
    let mut opened = false;
    let mut words: String = text
        .lines()
        .filter(|line| {
            let record = std::mem::take(&mut opened) && line.trim_start().starts_with('{');
            let stamp = line.trim_start().starts_with('[') && line.contains(" agent provenance]");
            opened = stamp && line.trim_end().ends_with(']');
            !(stamp || record)
        })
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
pub(crate) fn plain(line: &str) -> String {
    let line = line.trim_start_matches(|letter: char| letter == '#' || letter == '>' || letter == ' ');
    let line = line.strip_prefix("- ").or_else(|| line.strip_prefix("* ")).unwrap_or(line);
    line.replace("**", "").replace("__", "").replace('`', "").trim().to_owned()
}

/// The words a conversation was started with, when its name (`title`) says less: its first message, up to `ASK_SHOWN` characters.
pub(crate) fn whole_ask(title: &str, lines: &[TranscriptItem]) -> Option<String> {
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
pub(crate) struct Words(pub(crate) String, pub(crate) Pixels);

impl Render for Words {
    fn render(&mut self, _: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let theme = gpui_kit::component::theme::Theme::global(cx);
        div().pt(self.1).child(div().max_w(px(420.0)).px(px(8.0)).py(px(4.0)).rounded(px(6.0)).bg(theme.colors.popover).border_1().border_color(theme.colors.border).text_color(theme.colors.popover_foreground).font_family(theme.font_family.clone()).text_size(px(12.0)).child(self.0.clone()))
    }
}

/// How long something took, in his words: « 42 s », « 3 h », « 5 d ».
pub(crate) fn lasted(seconds: i64, language: Language) -> String {
    match seconds {
        0..=59 => fill(language.seconds(), seconds),
        60..=3599 => fill(language.minutes(), seconds / 60),
        3600..=172_799 => fill(language.hours(), seconds / 3600),
        _ => fill(language.days(), seconds / 86_400),
    }
}

/// When, in his words, as short as a list has room for: the minutes, today's hour, yesterday, else the day.
pub fn ago(at: DateTime<Utc>, now: DateTime<Utc>, language: Language) -> String {
    let (there, here) = (at.with_timezone(&chrono::Local), now.with_timezone(&chrono::Local));
    match ((now - at).num_seconds().max(0), here.date_naive().signed_duration_since(there.date_naive()).num_days()) {
        (0..=59, _) => language.now().into(),
        (seconds @ 60..=3599, _) => fill(language.minutes(), seconds / 60),
        (_, ..=0) => there.format("%H:%M").to_string(),
        (_, 1) => language.yesterday().into(),
        _ => day(there.date_naive(), language),
    }
}

/// « Dec 23 », « 23 déc. ».
pub(crate) fn day(date: chrono::NaiveDate, language: Language) -> String {
    let month = language.months().split(' ').nth(date.month0() as usize).unwrap_or_default();
    match language {
        Language::French => format!("{} {month}", date.day()),
        Language::English => format!("{month} {}", date.day()),
    }
}

/// When a line was written (s since 1970): « 24 Dec 2026, 18:39 ».
pub(crate) fn moment(at: f64, language: Language) -> String {
    let Some(at) = DateTime::<Utc>::from_timestamp(at as i64, 0).map(|at| at.with_timezone(&chrono::Local)) else { return String::new() };
    let month = language.months().split(' ').nth(at.month0() as usize).unwrap_or_default();
    format!("{} {month} {}, {}", at.day(), at.year(), at.format("%H:%M"))
}

/// How long since, in his words: what is at work now.
pub(crate) fn since(at: DateTime<Utc>, now: DateTime<Utc>, language: Language) -> String {
    fill(language.some_ago(), lasted((now - at).num_seconds().max(0), language))
}

#[cfg(test)]
mod tests {
    use super::{ago, check_words, faithful, holds_order, reader_text, plain, since, stands, step_words, whole_ask, WALK_HOLD};
    use web_time::Instant;
    use crate::words::Language::{English, French};
    use chrono::{TimeZone, Utc};
    use galaius_ui_core::api::{ItemKind, TranscriptItem};

    #[test]
    fn ago_says_minutes_the_hour_yesterday_then_the_day() {
        let now = chrono::Local.with_ymd_and_hms(2026, 12, 23, 12, 0, 0).unwrap().with_timezone(&Utc);
        let said = |language| [5, 120, 7200, 90_000, 400_000, -30].map(|back| ago(now - chrono::Duration::seconds(back), now, language));
        assert_eq!(said(French), ["à l’instant", "2 min", "10:00", "hier", "18 déc.", "à l’instant"]);
        assert_eq!(said(English), ["just now", "2 min", "10:00", "yesterday", "Dec 18", "just now"]);
    }

    #[test]
    fn how_long_it_has_been_says_days_past_the_second() {
        let now = Utc::now();
        let said = |language| [0, 90, 7200, 172_799, 172_800].map(|back| since(now - chrono::Duration::seconds(back), now, language));
        assert_eq!(said(French), ["il y a 0 s", "il y a 1 min", "il y a 2 h", "il y a 47 h", "il y a 2 j"]);
        assert_eq!(said(English), ["0 s ago", "1 min ago", "2 h ago", "47 h ago", "2 d ago"]);
    }

    #[test]
    fn a_step_reads_its_words_first_and_opens_on_its_whole_input() {
        let item = TranscriptItem { at: 0.0, kind: ItemKind::Step, text: "journalctl -u galaius".into(), tool: Some("Bash".into()), input: "{\"command\":\"journalctl -u galaius\"}".into(), message_id: None, media: Vec::new(), ..Default::default() };
        assert_eq!(step_words(&item), "journalctl -u galaius");
        assert_eq!(step_words(&TranscriptItem { text: String::new(), input: "\n  ls -la\nmore".into(), ..item.clone() }), "ls -la");
        assert_eq!(step_words(&TranscriptItem { text: String::new(), input: "file_path='/srv/app/main.rs' limit='40'".into(), ..item.clone() }), "/srv/app/main.rs");
        for only_an_id in ["{\"file\":\"1cctHJjqah2FEnDHnkbACwll\"}", "file_id='f:1cctHJjqah2FEnDHnkbACwll' page='2'"] {
            assert_eq!(step_words(&TranscriptItem { text: String::new(), input: only_an_id.into(), ..item.clone() }), "");
        }
        assert_eq!(step_words(&TranscriptItem { text: String::new(), input: "{\"pattern\":\"TODO\",\"path\":\"src\"}".into(), ..item.clone() }), "TODO");
        assert_eq!(step_words(&TranscriptItem { text: String::new(), input: "questions=[{'question': 'Which door?', 'options': []}]".into(), ..item.clone() }), "Which door?");
        assert_eq!(plain("## Cause : **4,1 s** dans `door`"), "Cause : 4,1 s dans door");
        assert_eq!(plain("- une étape"), "une étape");
        assert_eq!(step_words(&TranscriptItem { text: String::new(), input: "to='uds:/run/1.sock' summary=\"The line's traffic\" message='Long'".into(), ..item.clone() }), "The line's traffic");
        assert_eq!(step_words(&TranscriptItem { text: "[Galaius agent provenance]\n{\"agent\": \"main\"}\nThe build is up".into(), ..item.clone() }), "The build is up");
        assert_eq!(step_words(&TranscriptItem { text: String::new(), input: "actions=[{'type': 'click'}]".into(), ..item.clone() }), "[{'type': 'click'}]");
    }

    #[test]
    fn the_title_hover_gives_the_whole_ask_only_when_the_name_says_less() {
        let sent = |text: &str| TranscriptItem { at: 0.0, kind: ItemKind::Sent, text: text.into(), tool: None, input: String::new(), message_id: None, media: Vec::new(), ..Default::default() };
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
    fn a_conversation_stopped_by_a_limit_says_the_limit() {
        use galaius_ui_core::api::{Conversation, RunState};
        let row = |why: &str| Conversation { ended_why: Some(why.into()), ..Conversation::named("r".into(), "t".into()) };
        assert_eq!((stands(&row("usage_limit"), RunState::Failed, French), stands(&row("usage_limit"), RunState::Working, French), stands(&row("stopped"), RunState::Stopped, French)), ("Limite d’usage atteinte", "En cours", "Arrêtée"));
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
