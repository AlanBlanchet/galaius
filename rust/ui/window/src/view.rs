//! The window's one view: his conversations on the left, the open one's live stream on the right. It draws `State` and
//! turns clicks and network news into its events; the network runs on threads of its own, never on the drawing thread.

use std::collections::HashSet;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use chrono::{DateTime, Utc};
use galaius_ui_core::ahead::Ahead;
use galaius_ui_core::api::{Conversation, ItemKind, RunState, TranscriptItem};
use galaius_ui_core::client::{Client, Error, Server, Session};
use galaius_ui_core::signin;
use galaius_ui_core::state::{Effect, Event, History, Live, Phase, Snapshot, State};
use galaius_ui_core::stream::{self, Update};
use gpui_kit::component::input::{Input, InputEvent, InputState, Textarea, TextareaState};
use gpui_kit::component::menu::{ContextMenuExt, PopupMenuItem};
use gpui_kit::component::scroll::Scrollbar;
use gpui_kit::component::text::TextView;
use gpui_kit::component::Sizable as _;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::brand;
use crate::meter::Meter;
use crate::room::{self, Room};
use crate::shown::{self, Row};
use crate::step::{self, Fields};
use crate::theme::Theme;

/// How often the list is read again (the open conversation is live; the list follows at this pace; a send reads it at
/// once). Every 5 s with its count, it doubled the server's answer to an open (visual-critic 02b78485: 490-750 ms with the
/// window running, 186-277 ms without).
const LIST_EVERY: Duration = Duration::from_secs(15);
/// The count read again at least this often, else only when the list's top row moved.
const COUNT_EVERY: Duration = Duration::from_secs(60);
/// The longest a list read waits for an open's read still out.
const LIST_HOLD: Duration = Duration::from_secs(4);
/// How long the search's words rest before the server is asked (each key press asks nothing).
const SEARCH_REST: Duration = Duration::from_millis(250);
/// How close to an end of what is read a page is asked: the list's last row, the conversation's first line.
const PAGE_AHEAD: usize = 30;
/// How often what the window shows is kept for the next start, when it changed.
const SNAPSHOT_EVERY: Duration = Duration::from_secs(3);
const ROW_HEIGHT: f32 = 64.0;
const SIDEBAR_WIDTH: f32 = 320.0;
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

/// The steps drawer: the group it shows (its first line's key and lines' range), its own scrolled list, and its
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

/// The list drawn as a view of its own: its last frame is reused while nothing it shows changed (`Galaius::list_changed`),
/// so the stream scrolling or streaming redraws the conversation alone.
struct ListPane(WeakEntity<Galaius>);

impl Render for ListPane {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        self.0.update(cx, |view, cx| view.sidebar(window, cx).into_any_element()).unwrap_or_else(|_| Empty.into_any_element())
    }
}

/// What the network threads hand the view.
pub enum Message {
    Core(Event),
    Client(Client),
    /// The page the browser was asked to open for the sign-in (shown, and opened again on demand).
    SignInPage(String),
}

/// `GALAIUS_WINDOW_BENCH=<file>`: once a conversation is open, the stream scrolls up and down on every frame for
/// `Bench::LENGTH`; then, for as long, its last steps' drawer opens and closes and its content comes in again every
/// `Bench::TICK`, the gaps between the frames drawn while one of those plays measured apart. Both are written there (and
/// to stderr).
pub struct Bench {
    out: PathBuf,
    meter: Meter,
    render: Vec<Duration>,
    started: Option<Instant>,
    done: bool,
    /// The transitions played, the last one's start, and the gaps between the frames drawn while one played.
    played: usize,
    playing: Option<Instant>,
    motion: Vec<Duration>,
    motion_last: Option<Instant>,
}

impl Bench {
    const LENGTH: Duration = Duration::from_secs(6);
    const TICK: Duration = Duration::from_millis(500);

    pub fn new(out: PathBuf) -> Self {
        Self { out, meter: Meter::default(), render: Vec::new(), started: None, done: false, played: 0, playing: None, motion: Vec::new(), motion_last: None }
    }
}

pub struct Galaius {
    state: State,
    theme: Theme,
    /// The platform's mark, drawn for this theme.
    mark: Arc<Image>,
    server: Server,
    client: Option<Client>,
    tx: async_channel::Sender<Message>,
    /// Each follower, list reader and search runs while its number is the current one.
    follow: Arc<AtomicU64>,
    /// Conversations read ahead of the press (`Ahead`): the open starts from what is there.
    ahead: Arc<Ahead>,
    listing: Arc<AtomicU64>,
    searching: Arc<AtomicU64>,
    /// What the window shows changed since it was last kept for the next start.
    snapshot_due: bool,
    /// Its first frame (the shell) is drawn, and its content.
    drawn: bool,
    filled: bool,
    lines: ListState,
    rows: UniformListScrollHandle,
    opened: Instant,
    listed_after: Option<Duration>,
    /// When the open conversation was chosen, until its lines are read: its log line says how long the read took.
    chosen_at: Option<Instant>,
    bench: Option<Bench>,
    sign_in_page: Option<String>,
    /// When the sign-in page's address was last copied.
    copied_at: Option<Instant>,
    /// The steps whose whole input is shown (indexes in `state.lines`).
    open_steps: HashSet<usize>,
    /// The conversation's rows as drawn (`shown`) and their identities.
    rows_shown: Vec<Row>,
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
    /// The stream gliding to its end after a live block came below (where its offset was at the last frame): the block
    /// eases into view instead of the column jumping its height in one frame (visual-critic 7c0953a5: 106-168 px).
    glide: Option<(Pixels, u8)>,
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
    pane_width: Pixels,
    /// Lines that arrived while he read above the end.
    unseen: usize,
    /// The first line that arrived live (the ones before it were there when the conversation opened): those fade in.
    arrived_from: usize,
    search: Entity<InputState>,
    query: String,
    list_pane: Entity<ListPane>,
    /// His message to the open conversation, being written.
    composer: Entity<TextareaState>,
    /// A message is on its way.
    sending: bool,
    /// The last message the server refused: its words and idempotency key (the same words sent again are the same message,
    /// never a second one), and why, in his words.
    refused: Option<(String, String, String)>,
    focus: FocusHandle,
    sidebar_width: Pixels,
    /// When « Réessayer » was last pressed: the failure card says the try happened.
    tried_at: Option<DateTime<chrono::Local>>,
}

impl Galaius {
    pub fn new(window: &mut Window, cx: &mut Context<Self>, server: Server, theme: Theme, bench: Option<Bench>) -> Self {
        let search = cx.new(|cx| InputState::new(window, cx).placeholder("Rechercher une conversation"));
        cx.subscribe(&search, |view, search, event: &InputEvent, cx| {
            if matches!(event, InputEvent::Change) {
                view.list_changed(cx);
                view.query = search.read(cx).value().to_string();
                let effect = view.state.search(&view.query);
                view.run(effect);
                cx.notify();
            }
        })
        .detach();
        let composer = cx.new(|cx| TextareaState::new(window, cx).auto_grow(1, 8).submit_on_enter(true).placeholder("Écrire à l’agent…"));
        cx.subscribe_in(&composer, window, |view, _, event: &InputEvent, window, cx| {
            match event {
                InputEvent::PressEnter { shift: false, .. } => view.send(window, cx),
                // « Envoyer » says whether there is something to send.
                InputEvent::Change => cx.notify(),
                _ => {}
            }
        })
        .detach();
        let me = cx.weak_entity();
        let list_pane = cx.new(|_| ListPane(me));
        let focus = cx.focus_handle();
        // The open row's ring says whether the keys walk the list: drawn again when the keyboard comes or goes.
        cx.on_focus(&focus, window, |view, _, cx| view.list_changed(cx)).detach();
        cx.on_blur(&focus, window, |view, _, cx| view.list_changed(cx)).detach();
        window.focus(&focus, cx);
        let (tx, rx) = async_channel::unbounded::<Message>();
        cx.spawn(async move |this, cx| {
            while let Ok(message) = rx.recv().await {
                if this.update(cx, |view, cx| view.receive(message, cx)).is_err() {
                    break;
                }
            }
        })
        .detach();
        // A kept session draws the window at once: what it showed last time (its reads refresh it), never a sign-in card.
        let state = if Session::load(&server).is_some() { State::starting(Snapshot::load(&server)) } else { State::default() };
        // Top-aligned (a short conversation starts at the top), following the end as lines arrive.
        let lines = ListState::new(state.lines.len(), ListAlignment::Top, px(800.0));
        lines.set_follow_mode(FollowMode::Tail);
        // What it shows is kept for the next start, off the drawing thread, while it changes.
        cx.spawn(async move |this, cx| loop {
            cx.background_executor().timer(SNAPSHOT_EVERY).await;
            let kept = this.update(cx, |view, _| {
                let due = std::mem::take(&mut view.snapshot_due) && view.state.phase == Phase::Ready;
                due.then(|| (view.state.snapshot(), view.server.clone()))
            });
            match kept {
                Ok(Some((snapshot, server))) => drop(std::thread::spawn(move || snapshot.save(&server))),
                Ok(None) => {}
                Err(_) => break,
            }
        })
        .detach();
        let mut view = Self {
            state,
            mark: brand::mark(theme.mode),
            theme,
            server,
            client: None,
            tx,
            follow: Arc::default(),
            ahead: Arc::default(),
            listing: Arc::default(),
            searching: Arc::default(),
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
            composer,
            sending: false,
            refused: None,
            focus,
            sidebar_width: px(SIDEBAR_WIDTH),
            tried_at: None,
        };
        view.rows_changed(true);
        view.sign_in(false);
        view
    }

    /// Signs in on its own thread: the kept session, else (or when `again`) the browser.
    fn sign_in(&mut self, again: bool) {
        self.follow.fetch_add(1, Ordering::SeqCst);
        self.listing.fetch_add(1, Ordering::SeqCst);
        let (tx, server, mode) = (self.tx.clone(), self.server.clone(), self.theme.mode);
        self.sign_in_page = None;
        std::thread::spawn(move || {
            if again {
                Session::forget(&server);
            }
            let opener = {
                let tx = tx.clone();
                move |url: &str| {
                    let _ = tx.send_blocking(Message::SignInPage(url.to_owned()));
                    signin::open_browser(url)
                }
            };
            let fresh = |server: &Server| -> Result<(Client, _), Error> {
                let client = Client::new(signin::sign_in(server, mode, opener.clone())?);
                let bootstrap = client.bootstrap()?;
                Ok((client, bootstrap))
            };
            let signed = signin::session(&server, mode, opener.clone()).and_then(|session| {
                let mut client = Client::new(session);
                match client.renew_if_due().and_then(|()| client.bootstrap()) {
                    Ok(bootstrap) => Ok((client, bootstrap)),
                    Err(Error::SignedOut) => {
                        Session::forget(&server);
                        fresh(&server)
                    }
                    Err(error) => Err(error),
                }
            });
            let _ = match signed {
                Ok((client, bootstrap)) => tx.send_blocking(Message::Client(client)).and_then(|()| tx.send_blocking(Message::Core(Event::SignedIn(bootstrap)))),
                Err(error) => tx.send_blocking(Message::Core(Event::SignInFailed(error))),
            };
        });
    }

    fn receive(&mut self, message: Message, cx: &mut Context<Self>) {
        match message {
            Message::Client(client) => self.client = Some(client),
            Message::SignInPage(url) => {
                self.sign_in_page = Some(url);
                cx.notify();
            }
            Message::Core(event) => {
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
                let reading = matches!(event, Event::Older { .. }).then(|| self.reading_at()).flatten();
                self.state.hold_order = holds_order(self.pointing, self.walked_at, Instant::now());
                let effect = self.state.apply(event);
                if first_list {
                    let after = self.opened.elapsed();
                    self.listed_after = Some(after);
                    eprintln!("galaius-window: {} conversations shown {} ms after the window opened", self.state.conversations.len(), after.as_millis());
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
                    self.run(Effect::List { follow: None });
                }
                if selected {
                    self.chosen_at = Some(Instant::now());
                } else if fresh {
                    if let Some(chosen) = self.chosen_at.take() {
                        eprintln!("galaius-window: conversation opened, {after} lines read {} ms after it was chosen ({before} kept lines shown at once)", chosen.elapsed().as_millis());
                    }
                }
                // Its content comes in: opened with kept lines, or its first lines read (never twice for one opening, the
                // kept lines being replaced by the read ones in place).
                if selected || (before == 0 && after > 0) {
                    self.motions += 1;
                    self.entered = self.motions;
                    self.entered_since = self.clock;
                }
                if fresh || after < before {
                    self.open_steps.clear();
                    if selected || after < before {
                        self.drawer = None;
                    }
                    self.unseen = 0;
                    self.arrived_from = after;
                    self.rows_changed(true);
                } else {
                    if above > 0 {
                        // An older page above: the line he reads stays where it is (its rows keep their identity).
                        self.arrived_from = self.arrived_from.saturating_add(above);
                        self.open_steps = self.open_steps.drain().map(|index| index + above).collect();
                    } else if after > before && !self.lines.is_following_tail() {
                        self.unseen += after - before;
                    } else if after > before && self.glide.is_none() {
                        // Following the end: the new block goes in below where he reads, then the view glides to it.
                        self.lines.pause_following_tail();
                        self.glide = Some((-self.lines.scroll_px_offset_for_scrollbar().y, 0));
                    }
                    self.rows_changed(false);
                    if let Some((key, offset)) = reading.filter(|_| above > 0) {
                        self.keep_reading(key, offset);
                        let top = self.lines.logical_scroll_top();
                        eprintln!("galaius-window: {above} older lines put above; the row read stays {} px into row {}", f32::from(top.offset_in_item), top.item_ix);
                    }
                    // The last line held grew in place (words still being written, an answer said then ended on): its
                    // row measured again, in the stream and the drawer.
                    let grown = before.checked_sub(1).filter(|at| self.state.lines.get(*at).map(|line| (line.kind, line.text.len())) != tail);
                    if let Some(at) = grown {
                        self.line_grew(at);
                    }
                }
                self.snapshot_due = true;
                self.run(effect);
                cx.notify();
            }
        }
    }

    fn run(&mut self, effect: Effect) {
        let (Some(client), Some(workspace)) = (self.client.clone(), self.state.workspace.clone()) else {
            // Before the session is read (a start drawn from its snapshot): nothing is asked, and a page asked is asked again later.
            match effect {
                Effect::SignIn => self.sign_in(true),
                Effect::ListMore(_) => self.state.reading_more = false,
                Effect::Older { before, .. } => self.state.history = History::From(before),
                _ => {}
            }
            return;
        };
        let tx = self.tx.clone();
        let send = move |event: Event| tx.send_blocking(Message::Core(event)).is_ok();
        match effect {
            Effect::None => {}
            Effect::SignIn => self.sign_in(true),
            Effect::List { follow } => {
                let listing = self.listing.clone();
                let mine = listing.fetch_add(1, Ordering::SeqCst) + 1;
                let (client, workspace, send, ahead) = (client.clone(), workspace.clone(), send.clone(), self.ahead.clone());
                std::thread::spawn(move || {
                    let (mut top, mut counted): (Option<(String, DateTime<Utc>)>, Option<Instant>) = (None, None);
                    while listing.load(Ordering::SeqCst) == mine {
                        // An open's read goes first (bounded).
                        let held = Instant::now();
                        while ahead.out() && held.elapsed() < LIST_HOLD {
                            std::thread::sleep(Duration::from_millis(100));
                        }
                        let read = client.conversations(&workspace, "", None);
                        let signed_out = matches!(read, Err(Error::SignedOut));
                        let now_top = read.as_ref().ok().and_then(|rows| rows.first()).map(|row| (row.run_id.clone(), row.updated_at));
                        if !send(Event::Listed(read)) || signed_out {
                            return;
                        }
                        // The count after the rows (the rows draw first): when the top row moved, or once in a while.
                        if std::mem::replace(&mut top, now_top.clone()) != now_top || counted.is_none_or(|at| at.elapsed() >= COUNT_EVERY) {
                            if let Ok(total) = client.conversation_count(&workspace, "") {
                                send(Event::Counted(total));
                                counted = Some(Instant::now());
                            }
                        }
                        std::thread::sleep(LIST_EVERY);
                    }
                });
                if let Some(run) = follow {
                    self.run(Effect::Follow(run));
                }
            }
            Effect::ListMore(before) => drop(std::thread::spawn(move || send(Event::ListedMore(client.conversations(&workspace, "", Some(before)))))),
            Effect::Search(query) => {
                let searching = self.searching.clone();
                let mine = searching.fetch_add(1, Ordering::SeqCst) + 1;
                std::thread::spawn(move || {
                    std::thread::sleep(SEARCH_REST);
                    if searching.load(Ordering::SeqCst) != mine {
                        return; // he typed on
                    }
                    // The count beside the rows (the server answers each in 1-4 s): the rows never wait for it.
                    let counting = {
                        let (client, workspace, query, send) = (client.clone(), workspace.clone(), query.clone(), send.clone());
                        std::thread::spawn(move || {
                            if let Ok(total) = client.conversation_count(&workspace, &query) {
                                send(Event::FoundTotal { query, total });
                            }
                        })
                    };
                    let rows = client.conversations(&workspace, &query, None);
                    send(Event::Found { query, rows, total: None });
                    drop(counting);
                });
            }
            Effect::Follow(run) => {
                let follow = self.follow.clone();
                let mine = follow.fetch_add(1, Ordering::SeqCst) + 1;
                // The PC it ran on, as its row says: an older run is read there when the by-id read no longer finds it.
                let machine = self.machine_of(&run);
                let ahead = self.ahead.clone();
                std::thread::spawn(move || {
                    let first = ahead.take(&run);
                    stream::follow(&client, &workspace, &run, machine.as_deref(), first, |update| follow.load(Ordering::SeqCst) == mine && send(Event::Stream(update)))
                });
            }
            Effect::Older { run, channel, before } => {
                drop(std::thread::spawn(move || {
                    let page = client.older(&workspace, &channel, &run, before);
                    send(Event::Older { run, page })
                }))
            }
        }
    }

    /// His words to the open conversation: kept by the server (the stream then shows them), the box emptied; a refusal is
    /// said above the box and the words stay in it.
    fn send(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let text = self.composer.read(cx).value().trim().to_owned();
        let (Some(client), Some(workspace), Some(run), Some(channel)) = (self.client.clone(), self.state.workspace.clone(), self.state.selected.clone(), self.state.channel.clone()) else { return };
        if text.is_empty() || self.sending {
            return;
        }
        let key = self.refused.take().filter(|(words, _, _)| *words == text).map_or_else(|| signin::random(18), |(_, key, _)| key);
        let sent_to = run.clone();
        self.sending = true;
        // His words leave the box at the press and stand under the stream until its copy comes (back in the box if refused).
        self.pending = Some((run.clone(), text.clone(), self.state.lines.len()));
        self.composer.update(cx, |composer, cx| composer.set_value("", window, cx));
        self.lines.scroll_to_end();
        self.lines.set_follow_mode(FollowMode::Tail);
        cx.notify();
        let sent = {
            let (text, key) = (text.clone(), key.clone());
            cx.background_executor().spawn(async move { client.send(&workspace, &channel, &run, &text, &key) })
        };
        cx.spawn_in(window, async move |view, cx| {
            let result = sent.await;
            let _ = view.update_in(cx, |view, window, cx| {
                view.sending = false;
                match result {
                    Ok(()) => {
                        view.sent_at = Some((sent_to.clone(), Instant::now(), Some(view.state.lines.len())));
                        // The list read again now: its state says the run took it up.
                        view.run(Effect::List { follow: None });
                    }
                    Err(error) => {
                        view.pending = None;
                        view.composer.update(cx, |composer, cx| composer.set_value(text.clone(), window, cx));
                        view.refused = Some((text, key, format!("Message non envoyé : {}", error_words(&error, false))));
                    }
                }
                cx.notify();
            });
        })
        .detach();
    }

    /// The conversation's rows after its lines or opened groups changed: the list told the smallest change (`fresh`: all
    /// of it, a conversation opened).
    fn rows_changed(&mut self, fresh: bool) {
        let state = &self.state;
        let rows = shown::rows(&state.lines);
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
        let line = match *self.rows_shown.get(top.item_ix)? {
            Row::Line(line) => line,
            Row::Steps { end, .. } => end.checked_sub(1)?,
        };
        Some((self.state.line_key(line), top.offset_in_item))
    }

    /// The view back on the row holding the line `key` names, as far into it as before: an older page put above, or
    /// joining the steps row he reads, moves nothing under his pointer (visual-critic e2b7f56c: +48 px, his click missed).
    fn keep_reading(&mut self, key: usize, offset: Pixels) {
        let Some(line) = (key + self.state.prepended).checked_sub(1 << 40) else { return };
        let row = self.rows_shown.iter().position(|row| match *row {
            Row::Line(at) => at == line,
            Row::Steps { first, end } => (first..end).contains(&line),
        });
        if let Some(item_ix) = row {
            self.lines.scroll_to(ListOffset { item_ix, offset_in_item: offset });
        }
    }

    /// The drawer after the rows changed: its group's steps as they now are (a step arriving at its end is added to its
    /// list), closed when its group is gone (its conversation read again otherwise).
    fn drawer_follows(&mut self) {
        let Some(drawer) = self.drawer.as_mut() else { return };
        let first = (drawer.key + self.state.prepended).checked_sub(1 << 40);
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
        let row = self.rows_shown.iter().position(|row| match *row {
            Row::Line(line) => line == at,
            Row::Steps { first, end } => (first..end).contains(&at),
        });
        if let Some(row) = row {
            self.lines.remeasure_items(row..row + 1);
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
        let at_work = end == self.state.lines.len() && self.state.selected_conversation().is_some_and(|open| !open.state.ended());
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
        self.state.conversations.iter().chain(self.state.found.iter().flat_map(|(_, rows, _)| rows.iter())).find(|row| row.run_id == run).and_then(|row| row.machine_id.clone())
    }

    /// `run`'s first page read now, ahead of its open (none for the one already open).
    fn read_ahead(&self, run: &str) {
        let (Some(client), Some(workspace)) = (self.client.as_ref(), self.state.workspace.as_deref()) else { return };
        if self.state.selected.as_deref() != Some(run) {
            self.ahead.start(client, workspace, run, self.machine_of(run).as_deref());
        }
    }

    /// The list's first rows read ahead, a step apart once it shows (the page's own reads first), as the platform's page.
    fn read_first_ahead(&self, cx: &mut Context<Self>) {
        let first: Vec<String> = self.state.shown().iter().take(AHEAD_FIRST).map(|row| row.run_id.clone()).collect();
        cx.spawn(async move |view, cx| {
            for run in first {
                cx.background_executor().timer(AHEAD_STEP).await;
                if view.update(cx, |view, _| view.read_ahead(&run)).is_err() {
                    return;
                }
            }
        })
        .detach();
    }

    fn select(&mut self, run: String, cx: &mut Context<Self>) {
        self.receive(Message::Core(Event::Selected(run)), cx);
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
                self.read_ahead(&next);
            }
        }
    }

    // ---- drawing ------------------------------------------------------------------------------------------------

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
            other => mark.border_1().border_color(colour.alpha(0.5)).text_color(colour).text_size(px(11.0)).font_weight(FontWeight::BOLD).child(match other {
                RunState::Waiting => "‖",
                RunState::Done => "✓",
                RunState::Failed => "✕",
                RunState::Stopped => "■",
                RunState::Lost => "?",
                _ => "·",
            }),
        }
    }

    fn row(&self, index: usize, conversation: &Conversation, now: DateTime<Utc>, focused: bool, cx: &mut Context<Self>) -> impl IntoElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let selected = self.state.selected.as_deref() == Some(conversation.run_id.as_str());
        let hovered = !selected && self.hovered.as_deref() == Some(conversation.run_id.as_str());
        let at_work = !conversation.state.ended();
        let (run, pointed, pressed) = (conversation.run_id.clone(), conversation.run_id.clone(), conversation.run_id.clone());
        let last = preview(conversation);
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
                        let _ = view.update(cx, |view, _| {
                            if view.hovered.as_deref() == Some(pointed.as_str()) {
                                view.read_ahead(&pointed);
                            }
                        });
                    })
                    .detach();
                }
            }))
            // Pressed: read now, before the press ends.
            .on_mouse_down(MouseButton::Left, cx.listener(move |view, _: &MouseDownEvent, _, _| view.read_ahead(&pressed)))
            .on_click(cx.listener(move |view, _: &ClickEvent, _, cx| view.select(run.clone(), cx)))
            .child(self.dot(conversation.state))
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
                            .child(div().flex_none().text_size(theme.size.caption).text_color(if at_work { colour.success } else { colour.text_weak }).child(ago(conversation.moved_at(), now))),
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
        let who = self.state.account.as_ref().map(|account| account.display_name.clone().unwrap_or_else(|| account.email.clone())).unwrap_or_default();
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
                    ),
            )
            .child(
                div()
                    .px(theme.size.s16)
                    .pb(theme.size.s8)
                    .flex()
                    .gap(theme.size.s8)
                    .text_size(theme.size.caption)
                    .text_color(colour.text_weak)
                    .child("Conversations")
                    // A failed read is said on this one line (the rows keep their place), its full words on hover.
                    .when_some(self.state.list_error.as_ref(), |line, error| {
                        let words = format!("Liste non mise à jour : {}", error_words(error, false));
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
                                    view.run(more);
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
                        pane.child(div().absolute().top_0().w_full().flex().flex_col().children((0..8).map(|at| {
                            div().h(px(ROW_HEIGHT)).mx(theme.size.s8).px(theme.size.s12).flex().items_center().gap(theme.size.s12)
                                .child(div().size(px(20.0)).rounded_full().bg(colour.raised))
                                .child(div().flex().flex_col().gap(theme.size.s8).flex_1()
                                    .child(div().h(px(10.0)).w(relative(0.75 - 0.05 * (at % 3) as f32)).rounded(px(5.0)).bg(colour.raised))
                                    .child(div().h(px(8.0)).w(relative(0.5)).rounded(px(4.0)).bg(colour.raised).opacity(0.6)))
                        })))
                    })
                    // The server is asked: said, never an empty list with a count of 0.
                    .when(self.state.searching(), |pane| {
                        pane.child(div().absolute().top(theme.size.s16).w_full().flex().justify_center().child(self.arriving("pill-search", self.pill("Recherche dans toutes les conversations…"))))
                    })
                    .when(count == 0 && searching && self.state.found.is_some(), |pane| {
                        pane.child(div().absolute().top(theme.size.s16).w_full().px(theme.size.s16).text_color(colour.text_weak).child(format!("Aucune conversation ne contient « {} ».", self.query.trim())))
                    })
                    // The page under the read rows, on its way.
                    .when(self.state.reading_more, |pane| {
                        pane.child(div().absolute().bottom(theme.size.s8).w_full().flex().justify_center().child(self.arriving("pill-more", self.pill("Chargement des conversations…"))))
                    })
                    // While he points at the list, its rows stay where they are.
                    .id("list-pane")
                    .on_hover(cx.listener(|view, hovered: &bool, _, _| view.pointing = *hovered)),
            )
    }

    /// Who speaks at `index` when the speaker changes there: « Vous » or « Agent », and the time.
    fn turn(&self, index: usize) -> Option<(&'static str, String)> {
        let item = self.state.lines.get(index)?;
        let mine = item.kind == ItemKind::Sent;
        let previous = index.checked_sub(1).and_then(|before| self.state.lines.get(before));
        if previous.is_some_and(|before| (before.kind == ItemKind::Sent) == mine) {
            return None;
        }
        let at = DateTime::<Utc>::from_timestamp(item.at as i64, 0).map(|at| at.with_timezone(&chrono::Local).format("%H:%M").to_string()).unwrap_or_default();
        Some((if mine { "Vous" } else { "Agent" }, at))
    }

    /// Words that read as a document: markdown drawn (headings, lists, code, links), each line where it was written,
    /// selectable.
    fn prose(&self, index: usize, text: &str) -> TextView {
        TextView::markdown(("line", self.state.line_key(index)), faithful(&reader_text(text))).selectable(true)
    }

    /// A small rounded word over a pane: what is on its way.
    fn pill(&self, words: impl Into<SharedString>) -> Div {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        div().px(theme.size.s12).py(theme.size.s4).rounded_full().bg(colour.raised).border_1().border_color(colour.border_weak).text_size(theme.size.caption).text_color(colour.text_weak).child(words.into())
    }

    /// `element` easing in (and up by a few pixels) the first frames it is drawn: what comes on its way never pops.
    fn arriving(&self, key: impl Into<SharedString>, element: impl IntoElement) -> impl IntoElement {
        div().child(element).with_animation(key.into(), Animation::new(Duration::from_millis(220)).with_easing(ease_out_quint()), |arriving, delta| arriving.opacity(delta).mt(px(6.0 * (1.0 - delta))))
    }

    /// How the pane is shared at this frame: the drawer's room, the column sliding to its place beside it over `ENTER`
    /// (its width never changes with the drawer: `room::share`), at once when the pane itself was resized.
    fn shown_room(&mut self, pane: f32, window: &mut Window) -> Room {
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
        let Some((was, frames)) = self.glide else { return };
        let at = -self.lines.scroll_px_offset_for_scrollbar().y;
        if at < was - px(1.0) {
            self.glide = None;
            return;
        }
        let left = self.lines.max_offset_for_scrollbar().y - at;
        // The new block is measured at the layout after it came: never ended before that.
        if left <= px(0.5) && frames >= 2 {
            self.glide = None;
            self.lines.set_follow_mode(FollowMode::Tail);
            return;
        }
        let step = (left * 0.25).max(px(3.0)).min(left.max(px(0.0)));
        self.lines.scroll_by(step);
        self.glide = Some((at + step, frames.saturating_add(1)));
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
        let name = self.state.account.as_ref().map(|account| account.display_name.clone().unwrap_or_else(|| account.email.clone())).unwrap_or_default();
        let initials: String = name.split(|letter: char| letter.is_whitespace() || letter == '.' || letter == '@').filter(|part| !part.is_empty()).take(2).filter_map(|part| part.chars().next()).flat_map(char::to_uppercase).collect();
        face.bg(colour.primary).text_color(colour.on_primary).text_size(px(10.0)).font_weight(FontWeight::BOLD).child(if initials.is_empty() { "V".to_owned() } else { initials })
    }

    /// Who speaks, over a turn's first row.
    fn speaker(&self, index: usize, block: Div) -> Div {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        match self.turn(index) {
            Some((who, at)) => block.pt(theme.size.s16).child(
                div()
                    .flex()
                    .gap(theme.size.s8)
                    .items_center()
                    .child(self.avatar(who == "Vous"))
                    .child(div().font_family(theme.heading_font.clone()).text_color(colour.text_strong).font_weight(FontWeight::BOLD).child(who))
                    .child(div().text_size(theme.size.caption).text_color(colour.text_weak).child(at)),
            ),
            None => block,
        }
    }

    /// A run of steps as one row: how many, its tools, and the agent's latest words; a press shows them in the drawer
    /// beside the stream, which never moves (visual-critic 7595fe80).
    fn steps(&self, first: usize, end: usize, cx: &mut Context<Self>) -> AnyElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let steps = &self.state.lines[first..end];
        let (count, tools) = shown::summary(steps, tool_words);
        // What the agent last said while working, else what its last step acts on.
        let (latest, said) = match shown::latest(steps) {
            Some(words) => (plain(words), true),
            None => (steps.iter().rev().find(|line| line.kind == ItemKind::Step).map(step_words).unwrap_or_default(), false),
        };
        let key = self.state.line_key(first);
        let shown = self.drawer.as_ref().is_some_and(|drawer| drawer.key == key && !drawer.closing);
        // The newest steps of a run at work: its row says the run is in them.
        let at_work = end == self.state.lines.len() && self.state.selected_conversation().is_some_and(|open| !open.state.ended());
        let (left, right) = self.column();
        let block = div().w_full().pl(left).pr(right).py(theme.size.s4).flex().flex_col().gap(theme.size.s4);
        self.speaker(first, block)
            .child(
                div()
                    .id(("steps", key))
                    .relative()
                    .w_full()
                    .flex()
                    .items_center()
                    .gap(theme.size.s12)
                    .px(theme.size.s12)
                    .py(theme.size.s8)
                    .rounded(theme.size.radius_container)
                    .bg(colour.raised)
                    .border_1()
                    .border_color(if shown || at_work { colour.primary_border } else { colour.border_weak })
                    .text_size(theme.size.caption)
                    .line_height(theme.size.caption_line)
                    .cursor_pointer()
                    .hover(|style| style.bg(colour.hover))
                    .on_click(cx.listener(move |view, _: &ClickEvent, _, cx| view.toggle_drawer(first, end, cx)))
                    // Shown in the drawer: its ground eases to the open one's colour.
                    .when(shown, |row| {
                        row.child(div().absolute().top_0().left_0().size_full().rounded(theme.size.radius_container).bg(colour.primary_ground).with_animation(
                            ("steps-shown", key),
                            Animation::new(ENTER).with_easing(ease_out_cubic),
                            |ground, delta| ground.opacity(delta),
                        ))
                    })
                    .child(div().flex_none().font_family(theme.heading_font.clone()).font_weight(FontWeight::BOLD).text_color(colour.text_strong).child(format!("{count} étapes")))
                    .child(div().flex_none().text_color(colour.info).child(tools))
                    // The agent's words in the reading face; a command's in the code face.
                    .child(div().flex_1().min_w_0().truncate().font_family(if said { theme.body_font.clone() } else { theme.code_font.clone() }).text_color(colour.text_weak).child(latest))
                    // Where they open: to the side.
                    .child(div().flex_none().text_size(theme.size.small).text_color(if shown { colour.primary_text } else { colour.text_weak }).child(if shown { "‹" } else { "›" })),
            )
            .into_any_element()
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
            .child(div().flex_none().text_color(colour.info).font_weight(FontWeight::MEDIUM).child(tool_words(item.tool.as_deref())))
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
            .child(div().flex().gap(theme.size.s8).items_baseline().child(div().font_weight(FontWeight::BOLD).text_color(colour.info).child(tool_words(item.tool.as_deref()))).when_some(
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
            row.py(px(3.0)).child(div().absolute().top(px(9.0)).left(px(12.0)).size(px(7.0)).rounded_full().bg(colour.info)).child(self.step(index, item, cx))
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
        let (count, tools) = shown::summary(steps, tool_words);
        let at_work = end == self.state.lines.len() && self.state.selected_conversation().is_some_and(|open| !open.state.ended());
        let said = steps.len() - count;
        let caption = match (said, at_work) {
            (0, false) => tools,
            (0, true) => format!("{tools} · en cours"),
            (said, false) => format!("{tools} · {said} messages"),
            (said, true) => format!("{tools} · {said} messages · en cours"),
        };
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
                            .child(div().font_family(theme.heading_font.clone()).font_weight(FontWeight::BOLD).text_color(colour.text_strong).child(format!("{count} étapes")))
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
                            .tooltip(|_, cx| cx.new(|_| Words("Fermer (Échap)".into(), px(0.0))).into())
                            .on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.close_drawer(cx)))
                            .child("✕"),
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
                                Some(drawer) => view.drawer_row(drawer.range.0 + at, cx),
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

    fn line(&self, index: usize, cx: &mut Context<Self>) -> AnyElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let Some(item) = self.state.lines.get(index) else { return div().into_any_element() };
        let mine = item.kind == ItemKind::Sent;
        let (left, right) = self.column();
        // A faint ground under the pointer, the whole row's width: the line he points at (and right-clicks to copy).
        let pointed = Rgba { a: colour.hover.a * 0.5, ..colour.hover };
        let block = div().w_full().pl(left).pr(right).py(theme.size.s4).flex().flex_col().when(mine, |block| block.items_end()).gap(theme.size.s4).hover(move |style| style.bg(pointed));
        let block = self.speaker(index, block);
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
                        .child(div().font_family(theme.heading_font.clone()).font_weight(FontWeight::BOLD).text_size(theme.size.caption).text_color(colour.primary_text).child("Réponse")),
                )
                .child(div().text_size(theme.size.body).line_height(theme.size.body_line).text_color(colour.text_strong).child(self.prose(index, &item.text)))
                // Its frame eases in (once per answer): words seen streaming become the card without a cut.
                .with_animation(("final", self.state.line_key(index)), Animation::new(ENTER).with_easing(ease_out_cubic), |card, delta| card.opacity(0.5 + 0.5 * delta))
                .into_any_element(),
            // At the answer card's size: a live answer becoming the card never re-wraps (visual-critic 02b78485 #4).
            ItemKind::Said | ItemKind::Stated => div().w_full().text_size(theme.size.body).line_height(theme.size.body_line).text_color(colour.text).child(self.prose(index, &item.text)).into_any_element(),
            ItemKind::Step => self.step(index, item, cx).into_any_element(),
            ItemKind::Error => div().w_full().px(theme.size.s12).py(theme.size.s8).rounded(theme.size.radius_control).bg(colour.danger_ground).text_color(colour.danger).child(self.prose(index, &item.text)).into_any_element(),
            ItemKind::Check => div().text_size(theme.size.caption).text_color(colour.text_weak).child(check_words(&item.text)).into_any_element(),
            ItemKind::Compacted | ItemKind::Other => div().text_size(theme.size.caption).text_color(colour.text_weak).italic().child(item.text.clone()).into_any_element(),
        };
        // Right-click: its words to the clipboard (a step: its whole input).
        let copied = if item.kind == ItemKind::Step { step_whole(item) } else { item.text.clone() };
        let key = self.state.line_key(index);
        let block = block.id(("line", key)).child(body).context_menu(move |menu, _, _| {
            let copied = copied.clone();
            menu.item(PopupMenuItem::new("Copier").on_click(move |_, _, cx| cx.write_to_clipboard(ClipboardItem::new_string(copied.clone()))))
        });
        // A line arriving live fades in (once: its key keeps the animation's state); the ones there at opening are just there.
        if index >= self.arrived_from {
            block.with_animation(("arrive", key), Animation::new(FADE).with_easing(ease_out_quint()), |block, delta| block.opacity(delta)).into_any_element()
        } else {
            block.into_any_element()
        }
    }

    fn live_words(&self) -> (Rgba, String, Option<String>) {
        let colour = &self.theme.colour;
        match &self.state.live {
            Live::Opening => (colour.text_weak, "Ouverture…".into(), None),
            Live::Following => (colour.success, "En direct".into(), None),
            Live::Retrying(why) => (colour.warning, "Reconnexion…".into(), Some(error_words(why, false))),
            Live::Stopped(why) => (colour.danger, "Arrêté".into(), Some(error_words(why, false))),
        }
    }

    fn conversation(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        if self.lines.is_following_tail() {
            self.unseen = 0;
        }
        let (theme, colour) = (self.theme.clone(), self.theme.colour);
        // Its content coming in, rising as it fades (on the view's clock: a slow frame never skips it).
        let entering = ease_out_cubic(self.progress(self.entered_since, ENTER));
        let Some(open) = self.state.selected_conversation().cloned() else {
            let pane = div().flex_1().flex().items_center().justify_center().text_color(colour.text_weak);
            return match (&self.state.phase, self.state.conversations.is_empty()) {
                (Phase::Starting, _) => pane.child(self.pill("Connexion à Galaius…")),
                (_, true) if self.listed_after.is_none() => pane.child(self.pill("Lecture de vos conversations…")),
                (_, true) => pane.child("Aucune conversation pour l’instant."),
                (_, false) => pane.child("Choisissez une conversation."),
            }
            .into_any_element();
        };
        let ended = open.state.ended();
        let (live_colour, live, why) = self.live_words();
        let place = open.machine_name.clone().map(|name| format!(" · {name}")).unwrap_or_default();
        let asked = whole_ask(&open.title, &self.state.lines);
        let title = open.title.clone();
        let unseen = self.unseen;
        let opening = self.state.live == Live::Opening;
        let empty = self.state.lines.is_empty();
        // Its lines unread (stopped, or tried again meanwhile): said, never an empty pane (visual-critic 7595fe80).
        let unread = match &self.state.live {
            Live::Stopped(why) | Live::Retrying(why) if empty => Some(unread_words(&open, why)),
            _ => None,
        };
        let history = self.state.history.clone();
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
                    .child(self.dot(open.state))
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
                                let resuming = (self.sending && open.state.ended()) || self.sent_at.as_ref().is_some_and(|(run, at, held)| {
                                    *run == open.run_id && at.elapsed() < RESUME_WAIT && open.state.ended() && held.is_none_or(|held| self.state.lines.iter().skip(held).all(|line| line.kind == ItemKind::Sent))
                                });
                                let (tint, word) = if resuming { (colour.success, "Message envoyé · l’agent reprend…") } else { (colour.text_weak, state_words(open.state)) };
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
                    )),
            )
            // The stream and the box under it; the drawer beside both, down to the window's edge (visual-critic e2b7f56c:
            // it stopped 60 px above it, over the box's band).
            .child(
                div().relative().flex_1().min_h_0().w_full().flex().flex_col().child(
                div()
                    .relative()
                    .flex_1()
                    .w_full()
                    .overflow_hidden()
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
                                        let first = match row {
                                            Row::Line(at) | Row::Steps { first: at, .. } => at,
                                        };
                                        // Near its first line read, the page above is asked.
                                        if first < PAGE_AHEAD {
                                            let older = view.state.want_older();
                                            view.run(older);
                                        }
                                        match row {
                                            Row::Line(at) => view.line(at, cx),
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
                    .when_some(unread, |pane, why| {
                        let run = open.run_id.clone();
                        pane.child(
                            div().absolute().top_0().bottom_0().w_full().flex().flex_col().items_center().justify_center().gap(theme.size.s12)
                                .child(div().max_w(px(520.0)).text_color(colour.text).child(why))
                                .child(self.button("read-again", "Réessayer", false).on_click(cx.listener(move |view, _: &ClickEvent, _, cx| {
                                    view.state.live = Live::Opening;
                                    view.run(Effect::Follow(run.clone()));
                                    cx.notify();
                                }))),
                        )
                    })
                    // Its older lines: on their way, or their read failed (a press asks again).
                    .when(matches!(history, History::Reading(_)), |pane| {
                        pane.child(div().absolute().top(theme.size.s8).w_full().flex().justify_center().child(self.arriving("pill-older", self.pill("Lecture des messages précédents…"))))
                    })
                    .when(matches!(history, History::Failed(..)), |pane| {
                        pane.child(
                            div().absolute().top(theme.size.s8).w_full().flex().justify_center().child(
                                self.pill("Messages précédents non lus · Réessayer").id("older-again").cursor_pointer().on_click(cx.listener(|view, _: &ClickEvent, _, cx| {
                                    let older = view.state.want_older();
                                    view.run(older);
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
                                    .child(format!("{unseen} nouvelle{} ↓", if unseen > 1 { "s lignes" } else { " ligne" }))
                                    .on_click(cx.listener(|view, _: &ClickEvent, _, cx| {
                                        view.lines.scroll_to_end();
                                        view.lines.set_follow_mode(FollowMode::Tail);
                                        view.unseen = 0;
                                        cx.notify();
                                    })),
                            ),
                        )
                    })
                )
                .children(self.pending_bubble())
                .child(self.composer_bar(cx))
                // The group's steps, beside the stream (over it only in a pane too narrow for both).
                .children(drawer),
            )
            .into_any_element()
    }

    /// The box he writes to the open conversation in, under its stream: open once its stream answered (its channel known).
    /// His message on its way, as his messages are drawn, under the stream: « Envoi… » until the server has it.
    fn pending_bubble(&self) -> Option<impl IntoElement> {
        let (_, words, _) = self.pending.as_ref().filter(|(run, _, _)| self.state.selected.as_deref() == Some(run.as_str()))?;
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let (left, right) = self.column();
        Some(
            div().flex_none().w_full().pl(left).pr(right).pt(theme.size.s8).flex().flex_col().items_end().gap(theme.size.s4)
                .child(div().text_size(theme.size.caption).text_color(colour.text_weak).child(if self.sending { "Envoi…" } else { "Envoyé" }))
                .child(
                    div().max_w(px(640.0)).px(theme.size.s12).py(theme.size.s8).rounded(theme.size.radius_container).bg(colour.primary_ground)
                        .border_1().border_color(colour.primary_border).text_color(colour.text_strong).child(words.clone()),
                )
                .with_animation("pending", Animation::new(FADE).with_easing(ease_out_quint()), |bubble, delta| bubble.opacity(delta)),
        )
    }

    fn composer_bar(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let ready = self.state.channel.is_some();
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
            .when_some(self.refused.as_ref().map(|(_, _, why)| why.clone()), |bar, why| bar.child(div().text_size(theme.size.caption).text_color(colour.danger).child(why)))
            .child(
                // The box draws its own field (one border): the button beside it, on its last line.
                div().flex().items_end().gap(theme.size.s8).child(div().flex_1().min_w_0().child(Textarea::new(&self.composer).large().min_h(px(44.0))))
                    .child(
                        // 44 px: the box's first line, a target a finger or a quick pointer hits (visual-critic e2b7f56c: 32).
                        self.button("send", if self.sending { "Envoi…" } else { "Envoyer" }, true)
                            .when(!ready || self.sending || self.composer.read(cx).value().trim().is_empty(), |button| button.opacity(0.4))
                            .on_click(cx.listener(|view, _: &ClickEvent, window, cx| view.send(window, cx))),
                    ),
            )
    }

    /// A step card's width: `CARD_WIDTH`, less where the pane is narrower (its padding and the card's offset kept clear).
    fn card_width(&self) -> Pixels {
        let room = self.pane_width - self.theme.size.s24 * 2.0 - px(24.0);
        if room < px(CARD_WIDTH) { room.max(px(160.0)) } else { px(CARD_WIDTH) }
    }

    fn button(&self, id: &'static str, words: &'static str, strong: bool) -> Stateful<Div> {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        div()
            .id(id)
            .h(px(44.0))
            .px(theme.size.s16)
            .flex()
            .items_center()
            .justify_center()
            .rounded(theme.size.radius_control)
            .font_weight(FontWeight::MEDIUM)
            .cursor_pointer()
            .when(strong, |button| button.bg(colour.primary).text_color(colour.on_primary).hover(|style| style.opacity(0.88)))
            .when(!strong, |button| button.border_1().border_color(colour.border).text_color(colour.text_strong).hover(|style| style.bg(colour.hover)))
            .child(words)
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
        div().size_full().flex().bg(colour.page).child(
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
                        let again = page.clone();
                        let copied = self.copied_at.is_some_and(|at| at.elapsed() < Duration::from_secs(3));
                        card.child(
                            div()
                                .flex()
                                .gap(theme.size.s8)
                                .child(self.button("reopen", "Rouvrir la page", true).flex_1().on_click(move |_, _, _| {
                                    let _ = signin::open_browser(&again);
                                }))
                                .child(self.button("copy-page", if copied { "Lien copié" } else { "Copier le lien" }, false).flex_1().on_click(cx.listener(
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
                        let tried = self.tried_at.map(|at| format!("Dernier essai à {}", at.format("%H:%M:%S"))).unwrap_or_default();
                        card.child(div().h(theme.size.caption_line).text_size(theme.size.caption).line_height(theme.size.caption_line).text_color(colour.text_weak).child(tried))
                        .child(self.button("retry", if again { "Se connecter" } else { "Réessayer" }, true).on_click(cx.listener(move |view, _: &ClickEvent, _, cx| {
                            view.state.phase = Phase::SigningIn;
                            view.tried_at = Some(chrono::Local::now());
                            view.sign_in(again);
                            cx.notify();
                        })))
                    }),
            )
            .into_any_element()
    }

    /// The bench's frame: scrolls, asks for the next frame, and writes the times once it is over.
    fn bench_frame(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let ready = self.state.live == Live::Following && self.state.lines.len() > 20;
        let Some(bench) = self.bench.as_mut().filter(|bench| !bench.done) else { return };
        if !ready {
            return;
        }
        let now = Instant::now();
        let started = *bench.started.get_or_insert(now);
        let elapsed = now - started;
        if elapsed < Bench::LENGTH {
            bench.meter.frame(now);
            let up = (elapsed.as_millis() / 1500) % 2 == 0;
            self.lines.scroll_by(px(if up { -24.0 } else { 24.0 }));
            window.request_animation_frame();
            return;
        }
        if elapsed < Bench::LENGTH * 2 {
            // A frame drawn while a transition plays: its gap counted.
            if bench.playing.is_some_and(|at| now - at <= ENTER) {
                if let Some(last) = bench.motion_last.replace(now) {
                    bench.motion.push(now - last);
                }
            }
            let tick = ((elapsed - Bench::LENGTH).as_millis() / Bench::TICK.as_millis()) as usize;
            if tick >= bench.played {
                (bench.played, bench.playing, bench.motion_last) = (tick + 1, Some(now), Some(now));
                // In, out, in, out, … the newest steps' drawer; every other opening, the content comes in again with it.
                let group = self.rows_shown.iter().rev().find_map(|row| match *row {
                    Row::Steps { first, end } => Some((first, end)),
                    Row::Line(_) => None,
                });
                match (group, tick % 2) {
                    (Some((first, end)), 0) => {
                        if tick % 4 == 0 {
                            self.motions += 1;
                            self.entered = self.motions;
                    self.entered_since = self.clock;
                        }
                        self.toggle_drawer(first, end, cx);
                    }
                    (Some(_), _) => self.close_drawer(cx),
                    (None, _) => {
                        self.motions += 1;
                        self.entered = self.motions;
                    self.entered_since = self.clock;
                    }
                }
            }
            window.request_animation_frame();
            return;
        }
        bench.done = true;
        let mut render: Vec<f64> = bench.render.iter().map(|cost| cost.as_secs_f64() * 1000.0).collect();
        render.sort_by(f64::total_cmp);
        let render_p95 = render.get((render.len() * 95 / 100).min(render.len().saturating_sub(1))).copied().unwrap_or(0.0);
        let report = match bench.meter.summary() {
            Some(summary) => format!(
                "frames {} over {:.1} s scrolling {} lines: frame gap p50 {:.2} ms, p95 {:.2} ms, p99 {:.2} ms, max {:.2} ms; view build p95 {:.3} ms; drawing thread per frame on CPU p50 {:.2} p95 {:.2} ms, waiting for a CPU p95 {:.2} max {:.2} ms; first list {} ms\n",
                summary.frames,
                Bench::LENGTH.as_secs_f64(),
                self.state.lines.len(),
                summary.p50_ms,
                summary.p95_ms,
                summary.p99_ms,
                summary.max_ms,
                render_p95,
                crate::meter::percentile(&bench.meter.on_cpu, 0.5),
                crate::meter::percentile(&bench.meter.on_cpu, 0.95),
                crate::meter::percentile(&bench.meter.queued, 0.95),
                crate::meter::percentile(&bench.meter.queued, 1.0),
                self.listed_after.map_or(-1, |after| after.as_millis() as i64)
            ),
            None => "no frames measured\n".into(),
        };
        let report = format!(
            "{report}transitions {} (steps drawer in and out, content coming in every other opening): {} frames drawn while one played, gap p50 {:.2} ms, p95 {:.2} ms, max {:.2} ms\n",
            bench.played,
            bench.motion.len(),
            crate::meter::percentile(&bench.motion, 0.5),
            crate::meter::percentile(&bench.motion, 0.95),
            crate::meter::percentile(&bench.motion, 1.0),
        );
        eprint!("galaius-window bench: {report}");
        let _ = std::fs::write(&bench.out, report);
    }
}

impl Render for Galaius {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let built = Instant::now();
        let since = crate::STARTED.get().map_or(0, |started| started.elapsed().as_millis());
        if !std::mem::replace(&mut self.drawn, true) {
            eprintln!("galaius-window: first frame {since} ms after the program started (the window's shell)");
            // The window's shell first, a light frame the GPU shows at once; its content the frame after (visual-critic
            // e2b7f56c: 3.4 s of black while the whole first frame was laid out).
            window.request_animation_frame();
            return self.shell().into_any_element();
        }
        if !std::mem::replace(&mut self.filled, true) {
            eprintln!("galaius-window: content drawn {since} ms after the program started ({} conversations kept from the last start)", self.state.conversations.len());
        }
        let now = Instant::now();
        if let Some(last) = self.clock_at.replace(now) {
            self.clock += (now - last).min(FRAME_STEP);
        }
        if self.drawer.as_ref().is_some_and(|drawer| drawer.closing && self.progress(drawer.since, EXIT) >= 1.0) {
            self.drawer = None;
        }
        self.glide_on(window);
        let drawer_moving = self.drawer.as_ref().is_some_and(|drawer| self.progress(drawer.since, if drawer.closing { EXIT } else { ENTER }) < 1.0);
        if drawer_moving || self.progress(self.entered_since, ENTER) < 1.0 {
            window.request_animation_frame();
        }
        self.bench_frame(window, cx);
        self.pane_width = window.viewport_size().width - self.sidebar_width;
        let theme = self.theme.clone();
        let body = match self.state.phase.clone() {
            // A kept session draws the window from its first frame: its rows come as they are read.
            Phase::Ready | Phase::Starting => div()
                .size_full()
                .flex()
                .child(AnyView::from(self.list_pane.clone()).cached(StyleRefinement::default().w(self.sidebar_width).h_full().flex_none()))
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
                    view.sidebar_width = event.event.position.x.clamp(px(SIDEBAR_RANGE.0), px(SIDEBAR_RANGE.1));
                    cx.notify();
                }))
                .into_any_element(),
            Phase::SigningIn => self.notice("Connexion à Galaius", "Autorisez cette fenêtre dans la page Galaius ouverte dans votre navigateur.".into(), None, cx),
            Phase::Failed(why) => self.notice("Connexion impossible", error_words(&why, true), Some(why), cx),
        };
        if let Some(bench) = self.bench.as_mut().filter(|bench| bench.started.is_some_and(|started| started.elapsed() < Bench::LENGTH)) {
            bench.render.push(built.elapsed());
        }
        div()
            .size_full()
            .key_context("GalaiusWindow")
            .track_focus(&self.focus)
            .on_action(cx.listener(|view, _: &NextConversation, _, cx| view.walk(1, cx)))
            .on_action(cx.listener(|view, _: &PreviousConversation, _, cx| view.walk(-1, cx)))
            .on_action(cx.listener(|view, _: &Search, window, cx| view.search.update(cx, |search, cx| search.focus(window, cx))))
            .on_action(cx.listener(|view, _: &ClearSearch, window, cx| {
                // A step's floated input closes first; then the drawer; then the search.
                if !view.open_steps.is_empty() {
                    view.open_steps.clear();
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
                view.run(effect);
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
            .into_any_element()
    }
}

/// A failure in his words; `signing_in`: the browser had its part in it.
fn error_words(error: &Error, signing_in: bool) -> String {
    match error {
        Error::SignedOut => "la session est terminée, reconnectez-vous.".into(),
        Error::Refused(status) => format!("le serveur a refusé (HTTP {status})."),
        Error::Network(_) if signing_in => "pas de réponse du serveur ou du navigateur.".into(),
        Error::Network(_) => "pas de réponse du serveur.".into(),
        Error::Unreadable(_) => "une réponse que cette fenêtre ne sait pas lire : mettez Galaius à jour.".into(),
    }
}

/// Why a conversation's lines are not shown, in his words: its PC removed or away (the server keeps no copy of it), else
/// the read's failure.
fn unread_words(row: &Conversation, why: &Error) -> String {
    match why {
        _ if row.pc_removed => "Son ordinateur a été retiré de Galaius : les messages de cette conversation ne sont plus lisibles.".into(),
        Error::Refused(409) => "Son ordinateur n’est pas connecté : cette conversation se lit quand il revient.".into(),
        Error::Refused(404) if row.pc_off => "Son ordinateur n’est pas connecté : cette conversation se lit quand il revient.".into(),
        other => format!("Cette conversation n’a pas pu être lue : {}", error_words(other, false)),
    }
}

fn state_words(state: RunState) -> &'static str {
    match state {
        RunState::Working => "En cours",
        RunState::Waiting => "En attente",
        RunState::Done => "Terminée",
        RunState::Failed => "Échouée",
        RunState::Stopped => "Arrêtée",
        RunState::Lost => "Perdue",
        RunState::Other => "—",
    }
}

/// A tool as he would name what it does.
fn tool_words(tool: Option<&str>) -> String {
    match tool.unwrap_or("") {
        "" => "Étape".into(),
        "Bash" | "shell" | "exec_command" => "Terminal".into(),
        "thinking" => "Réflexion".into(),
        "Read" | "read_file" => "Lecture".into(),
        "Edit" | "Write" | "MultiEdit" | "apply_patch" => "Écriture".into(),
        "Grep" | "Glob" => "Recherche".into(),
        "WebSearch" | "WebFetch" => "Web".into(),
        "Task" | "Agent" => "Agent".into(),
        "ToolSearch" => "Outils".into(),
        "TodoWrite" => "Tâches".into(),
        other => other.trim_start_matches("mcp__").replace("__", " · "),
    }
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
fn preview(row: &Conversation) -> String {
    let last = row.last.lines().find(|line| !line.trim().is_empty()).unwrap_or("");
    if !status_line(last) {
        return plain(last);
    }
    // Its mark says it stopped (never the same word beside it: visual-critic 7595fe80); a limit is what the mark cannot say.
    match row.ended_why.as_deref() {
        Some("usage_limit") => "Limite d’usage atteinte".into(),
        Some("capped") => "Votre plafond atteint".into(),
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
fn check_words(text: &str) -> String {
    let body = reader_text(text);
    let body = body.strip_prefix("Stop hook feedback:").unwrap_or(&body).trim();
    let verdict = body.rfind("]: ").map(|cut| body[cut + 3..].trim()).filter(|verdict| !verdict.is_empty());
    match verdict {
        Some(verdict) => format!("Contrôle automatique de fin de tour · {}", verdict.chars().take(160).collect::<String>()),
        None => "Contrôle automatique de fin de tour".into(),
    }
}

/// Markdown whose every written line break stays one (as the platform's page draws it): a line followed by another of the
/// same paragraph ends in a hard break; fenced code is left as written.
fn faithful(text: &str) -> String {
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
        div().pt(self.1).child(div().max_w(px(420.0)).px(px(8.0)).py(px(4.0)).rounded(px(6.0)).bg(theme.colors.popover).border_1().border_color(theme.colors.border).text_color(theme.colors.popover_foreground).text_size(px(12.0)).child(self.0.clone()))
    }
}

/// How long ago, in his words.
pub fn ago(at: DateTime<Utc>, now: DateTime<Utc>) -> String {
    let seconds = (now - at).num_seconds().max(0);
    match seconds {
        0..=59 => "à l’instant".into(),
        60..=3599 => format!("{} min", seconds / 60),
        3600..=86_399 => format!("{} h", seconds / 3600),
        86_400..=172_799 => "hier".into(),
        _ => format!("{} j", seconds / 86_400),
    }
}

#[cfg(test)]
mod tests {
    use super::{ago, check_words, faithful, holds_order, reader_text, plain, preview, status_line, step_whole, step_words, tool_words, unread_words, whole_ask, WALK_HOLD};
    use chrono::{TimeZone, Utc};
    use galaius_ui_core::api::{ItemKind, TranscriptItem};

    #[test]
    fn ago_says_minutes_hours_yesterday_days() {
        let now = Utc.with_ymd_and_hms(2026, 12, 1, 12, 0, 0).unwrap();
        let said: Vec<String> = [5, 120, 7200, 90_000, 400_000, -30].iter().map(|back| ago(now - chrono::Duration::seconds(*back), now)).collect();
        assert_eq!(said, ["à l’instant", "2 min", "2 h", "hier", "4 j", "à l’instant"]);
    }

    #[test]
    fn a_step_reads_its_words_first_and_opens_on_its_whole_input() {
        let item = TranscriptItem { at: 0.0, kind: ItemKind::Step, text: "journalctl -u galaius".into(), tool: Some("Bash".into()), input: "{\"command\":\"journalctl -u galaius\"}".into(), message_id: None };
        assert_eq!(step_words(&item), "journalctl -u galaius");
        assert!(step_whole(&item).contains("\n  \"command\": "));
        assert_eq!(step_words(&TranscriptItem { text: String::new(), input: "\n  ls -la\nmore".into(), ..item.clone() }), "ls -la");
        assert_eq!(step_words(&TranscriptItem { text: String::new(), input: "file_path='/srv/app/main.rs' limit='40'".into(), ..item.clone() }), "/srv/app/main.rs");
        assert_eq!(step_words(&TranscriptItem { text: String::new(), input: "{\"pattern\":\"TODO\",\"path\":\"src\"}".into(), ..item.clone() }), "TODO");
        assert_eq!(plain("## Cause : **4,1 s** dans `door`"), "Cause : 4,1 s dans door");
        assert_eq!(plain("- une étape"), "une étape");
        assert_eq!(step_words(&TranscriptItem { text: String::new(), input: "actions=[{'type': 'click'}]".into(), ..item.clone() }), "[{'type': 'click'}]");
        assert_eq!((tool_words(Some("Bash")).as_str(), tool_words(Some("thinking")).as_str(), tool_words(Some("mcp__galaius__screenshot")).as_str()), ("Terminal", "Réflexion", "galaius · screenshot"));
    }

    #[test]
    fn the_title_hover_gives_the_whole_ask_only_when_the_name_says_less() {
        let sent = |text: &str| TranscriptItem { at: 0.0, kind: ItemKind::Sent, text: text.into(), tool: None, input: String::new(), message_id: None };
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
        assert_eq!(check_words("Stop hook feedback:\n[python3 ~/.claude/hooks/x.py]: Report lacks a status line."), "Contrôle automatique de fin de tour · Report lacks a status line.");
        assert_eq!(check_words("Stop hook feedback:\n[rule only"), "Contrôle automatique de fin de tour");
    }

    #[test]
    fn a_rows_preview_is_never_a_vendors_status_line() {
        use galaius_ui_core::api::{Conversation, RunState};
        assert!(status_line("seven_day limit: allowed_warning") && status_line("five_hour limit: rejected; resets 2026-10-04T19:00:00+00:00"));
        assert!(!status_line("La limite: 3 appels") && !status_line("PRET"));
        let at = Utc.with_ymd_and_hms(2026, 12, 1, 12, 0, 0).unwrap();
        let row = |last: &str, ended_why: Option<&str>| Conversation { run_id: "r".into(), title: "t".into(), state: RunState::Stopped, started_at: at, updated_at: at, last: last.into(), last_at: None, machine_name: None, machine_id: None, pc_removed: false, pc_off: false, agents: None, ended_why: ended_why.map(str::to_owned) };
        assert_eq!(preview(&row("seven_day limit: allowed_warning", None)), "");
        assert_eq!(preview(&row("seven_day limit: rejected", Some("usage_limit"))), "Limite d’usage atteinte");
        assert_eq!(preview(&row("## **Fait** : 3 fichiers", None)), "Fait : 3 fichiers");
        // Unread lines say why: its PC removed, away, or the read's own failure.
        use galaius_ui_core::client::Error;
        let removed = Conversation { pc_removed: true, ..row("", None) };
        assert!(unread_words(&removed, &Error::Refused(404)).starts_with("Son ordinateur a été retiré"));
        assert!(unread_words(&row("", None), &Error::Refused(409)).starts_with("Son ordinateur n’est pas connecté"));
        assert!(unread_words(&Conversation { pc_off: true, ..row("", None) }, &Error::Refused(404)).starts_with("Son ordinateur n’est pas connecté"));
        assert!(unread_words(&row("", None), &Error::Refused(502)).contains("HTTP 502"));
    }

    #[test]
    fn the_list_holds_its_order_under_the_pointer_and_for_a_while_after_an_arrow() {
        let now = std::time::Instant::now();
        let walked = now - std::time::Duration::from_secs(2);
        assert!(holds_order(true, None, now));
        assert!(holds_order(false, Some(walked), now));
        assert!(!holds_order(false, Some(walked), walked + WALK_HOLD + std::time::Duration::from_millis(1)));
        assert!(!holds_order(false, None, now));
    }
}
