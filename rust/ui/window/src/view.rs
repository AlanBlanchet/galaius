//! The window's one view: his conversations on the left, the open one's live stream on the right. It draws `State` and
//! turns clicks and network news into its events; the network runs on threads of its own, never on the drawing thread.

use std::collections::HashSet;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use chrono::{DateTime, Utc};
use galaius_ui_core::api::{Conversation, ItemKind, RunState, TranscriptItem};
use galaius_ui_core::client::{Client, Error, Server, Session};
use galaius_ui_core::signin;
use galaius_ui_core::state::{Effect, Event, Live, Phase, State};
use galaius_ui_core::stream::{self, Update};
use gpui_kit::component::input::{Input, InputEvent, InputState};
use gpui_kit::component::menu::{ContextMenuExt, PopupMenuItem};
use gpui_kit::component::scroll::Scrollbar;
use gpui_kit::component::text::TextView;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::brand;
use crate::meter::Meter;
use crate::theme::Theme;

/// How often the list is read again (the open conversation is live; the list follows at this pace).
const LIST_EVERY: Duration = Duration::from_secs(5);
/// The rows a list read asks for.
const LIST_LIMIT: u32 = 100;
const ROW_HEIGHT: f32 = 64.0;
const SIDEBAR_WIDTH: f32 = 320.0;
/// How narrow and wide he can drag the list.
const SIDEBAR_RANGE: (f32, f32) = (240.0, 520.0);
/// How long the list keeps its order after an arrow press: the next press walks the rows he sees.
const WALK_HOLD: Duration = Duration::from_secs(8);
/// A step's card is at most this wide (less in a narrow window).
const CARD_WIDTH: f32 = 640.0;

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

/// What the network threads hand the view.
pub enum Message {
    Core(Event),
    Client(Client),
    /// The page the browser was asked to open for the sign-in (shown, and opened again on demand).
    SignInPage(String),
}

/// `GALAIUS_WINDOW_BENCH=<file>`: once a conversation is open, the stream scrolls up and down on every frame for
/// `Bench::LENGTH`, and the frame times are written there (and to stderr).
pub struct Bench {
    out: PathBuf,
    meter: Meter,
    render: Vec<Duration>,
    started: Option<Instant>,
    done: bool,
}

impl Bench {
    const LENGTH: Duration = Duration::from_secs(6);

    pub fn new(out: PathBuf) -> Self {
        Self { out, meter: Meter::default(), render: Vec::new(), started: None, done: false }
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
    /// Each follower and list reader runs while its number is the current one.
    follow: Arc<AtomicU64>,
    listing: Arc<AtomicU64>,
    lines: ListState,
    rows: UniformListScrollHandle,
    opened: Instant,
    listed_after: Option<Duration>,
    bench: Option<Bench>,
    sign_in_page: Option<String>,
    /// The steps whose whole input is shown (indexes in `state.lines`).
    open_steps: HashSet<usize>,
    /// The step a press outside its card just closed: that press's click on the step's own row does not open it again.
    closed_step: Option<(usize, Instant)>,
    /// The pointer is over the list.
    pointing: bool,
    /// When an arrow last walked the list.
    walked_at: Option<Instant>,
    /// The conversation pane's width at the last frame.
    pane_width: Pixels,
    /// Lines that arrived while he read above the end.
    unseen: usize,
    search: Entity<InputState>,
    query: String,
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
                view.query = search.read(cx).value().to_string();
                cx.notify();
            }
        })
        .detach();
        let focus = cx.focus_handle();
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
        // Top-aligned (a short conversation starts at the top), following the end as lines arrive.
        let lines = ListState::new(0, ListAlignment::Top, px(800.0));
        lines.set_follow_mode(FollowMode::Tail);
        let mut view = Self {
            state: State::default(),
            mark: brand::mark(theme.mode),
            theme,
            server,
            client: None,
            tx,
            follow: Arc::default(),
            listing: Arc::default(),
            lines,
            rows: UniformListScrollHandle::new(),
            opened: Instant::now(),
            listed_after: None,
            bench,
            sign_in_page: None,
            open_steps: HashSet::new(),
            closed_step: None,
            pointing: false,
            walked_at: None,
            pane_width: px(CARD_WIDTH),
            unseen: 0,
            search,
            query: String::new(),
            focus,
            sidebar_width: px(SIDEBAR_WIDTH),
            tried_at: None,
        };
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
                let fresh = matches!(event, Event::Selected(_) | Event::Stream(Update::Opened { .. }));
                let first_list = matches!(event, Event::Listed(Ok(_))) && self.listed_after.is_none();
                let before = self.state.lines.len();
                self.state.hold_order = holds_order(self.pointing, self.walked_at, Instant::now());
                let effect = self.state.apply(event);
                if first_list {
                    let after = self.opened.elapsed();
                    self.listed_after = Some(after);
                    eprintln!("galaius-window: {} conversations shown {} ms after the window opened", self.state.conversations.len(), after.as_millis());
                }
                let after = self.state.lines.len();
                if fresh || after < before {
                    self.lines.reset(after);
                    self.open_steps.clear();
                    self.unseen = 0;
                } else if after > before {
                    if !self.lines.is_following_tail() {
                        self.unseen += after - before;
                    }
                    self.lines.splice(before..before, after - before);
                }
                self.run(effect);
                cx.notify();
            }
        }
    }

    fn run(&mut self, effect: Effect) {
        let (Some(client), Some(workspace)) = (self.client.clone(), self.state.workspace.clone()) else {
            if effect == Effect::SignIn {
                self.sign_in(true);
            }
            return;
        };
        match effect {
            Effect::None => {}
            Effect::SignIn => self.sign_in(true),
            Effect::List => {
                let (listing, tx) = (self.listing.clone(), self.tx.clone());
                let mine = listing.fetch_add(1, Ordering::SeqCst) + 1;
                std::thread::spawn(move || {
                    while listing.load(Ordering::SeqCst) == mine {
                        let read = client.conversations(&workspace, LIST_LIMIT);
                        let signed_out = matches!(read, Err(Error::SignedOut));
                        if tx.send_blocking(Message::Core(Event::Listed(read))).is_err() || signed_out {
                            return;
                        }
                        std::thread::sleep(LIST_EVERY);
                    }
                });
            }
            Effect::Follow(run) => {
                let (follow, tx) = (self.follow.clone(), self.tx.clone());
                let mine = follow.fetch_add(1, Ordering::SeqCst) + 1;
                std::thread::spawn(move || {
                    stream::follow(&client, &workspace, &run, |update| {
                        follow.load(Ordering::SeqCst) == mine && tx.send_blocking(Message::Core(Event::Stream(update))).is_ok()
                    })
                });
            }
        }
    }

    fn select(&mut self, run: String, cx: &mut Context<Self>) {
        self.receive(Message::Core(Event::Selected(run)), cx);
    }

    /// The arrows: the next shown conversation opens, and its row comes into view.
    fn walk(&mut self, step: isize, cx: &mut Context<Self>) {
        self.walked_at = Some(Instant::now());
        let shown = self.state.matching(&self.query);
        if let Some(run) = self.state.neighbour(&shown, step) {
            if let Some(row) = shown.iter().position(|&index| self.state.conversations[index].run_id == run) {
                self.rows.scroll_to_item(row, ScrollStrategy::Center);
            }
            self.select(run, cx);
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
        let run = conversation.run_id.clone();
        let last = plain(conversation.last.lines().find(|line| !line.trim().is_empty()).unwrap_or(""));
        // A definite width: the list sizes its items to their content, which would push long titles past the panel.
        div()
            .id(index)
            .w(self.sidebar_width - theme.size.s8 * 2.0 - px(1.0))
            .h(px(ROW_HEIGHT))
            .mx(theme.size.s8)
            .px(theme.size.s12)
            .flex()
            .items_center()
            .gap(theme.size.s12)
            .rounded(theme.size.radius_control)
            .cursor_pointer()
            .when(selected, |row| row.bg(colour.primary_ground))
            // The keys move this row: it carries the focus ring while the list has the keyboard.
            .when(selected && focused, |row| row.border_2().border_color(colour.primary_border))
            .when(!selected, |row| row.hover(|style| style.bg(colour.hover)))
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
                            .child(div().flex_1().min_w_0().truncate().text_color(colour.text_strong).font_weight(FontWeight::MEDIUM).child(conversation.title.clone()))
                            .child(div().flex_none().text_size(theme.size.caption).text_color(colour.text_weak).child(ago(conversation.moved_at(), now))),
                    )
                    .child(div().truncate().text_size(theme.size.caption).line_height(theme.size.caption_line).text_color(colour.text_weak).child(last)),
            )
    }

    fn sidebar(&self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let shown = self.state.matching(&self.query);
        let count = shown.len();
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
                    .child(if self.query.trim().is_empty() { count.to_string() } else { format!("{count} / {}", self.state.conversations.len()) }),
            )
            .child(div().px(theme.size.s16).pb(theme.size.s8).child(Input::new(&self.search).cleanable(true)))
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
                                range
                                    .filter_map(|row| shown.get(row).copied())
                                    .map(|index| view.row(index, &view.state.conversations[index].clone(), now, focused, cx).into_any_element())
                                    .collect::<Vec<_>>()
                            }),
                        )
                        .track_scroll(&self.rows)
                        .size_full()
                        .pb(theme.size.s8),
                    )
                    .child(Scrollbar::vertical(&self.rows))
                    .when(count == 0 && !self.query.trim().is_empty(), |pane| {
                        pane.child(div().absolute().top(theme.size.s16).w_full().px(theme.size.s16).text_color(colour.text_weak).child(format!("Aucune conversation ne contient « {} ».", self.query.trim())))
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

    /// Words that read as a document: markdown drawn (headings, lists, code, links), selectable.
    fn prose(&self, index: usize, text: &str) -> TextView {
        TextView::markdown(("line", index), text.to_owned()).selectable(true)
    }

    fn line(&self, index: usize, cx: &mut Context<Self>) -> AnyElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let Some(item) = self.state.lines.get(index) else { return div().into_any_element() };
        let mine = item.kind == ItemKind::Sent;
        let block = div().w_full().px(theme.size.s24).py(theme.size.s4).flex().flex_col().when(mine, |block| block.items_end()).gap(theme.size.s4);
        let block = match self.turn(index) {
            Some((who, at)) => block.pt(theme.size.s16).child(
                div()
                    .flex()
                    .gap(theme.size.s8)
                    .items_baseline()
                    .child(div().text_color(colour.text_strong).font_weight(FontWeight::SEMIBOLD).child(who))
                    .child(div().text_size(theme.size.caption).text_color(colour.text_weak).child(at)),
            ),
            None => block,
        };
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
            ItemKind::Final => div()
                .w_full()
                .px(theme.size.s16)
                .py(theme.size.s12)
                .rounded(theme.size.radius_container)
                // The panel's ground and a hairline: a card in both themes (the light page and its weak ground are one shade apart).
                .bg(colour.panel)
                .border_1()
                .border_color(colour.border_weak)
                .relative()
                .text_color(colour.text_strong)
                // Its accent: a bar of its own (an element's border is one colour on every side).
                .child(div().absolute().left_0().top_0().bottom_0().w(px(3.0)).rounded_l(theme.size.radius_container).bg(colour.primary))
                .child(self.prose(index, &item.text))
                .into_any_element(),
            ItemKind::Said | ItemKind::Stated => div().w_full().text_color(colour.text).child(self.prose(index, &item.text)).into_any_element(),
            ItemKind::Step => {
                let open = self.open_steps.contains(&index);
                let whole = step_whole(item);
                // Only its row opens and closes it: the card beside the row is no part of it, so a press, a drag or a
                // double-click in the card selects its words (the window's selection sees every press there).
                let row = div()
                    .id(("step", index))
                    .w_full()
                    .flex()
                    .items_center()
                    .gap(theme.size.s8)
                    .cursor_pointer()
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
                    .child(div().flex_none().text_color(colour.text_weak).child(if open { "▾" } else { "▸" }))
                    .child(div().flex_none().text_color(colour.info).font_weight(FontWeight::MEDIUM).child(tool_words(item.tool.as_deref())))
                    .child(div().flex_1().min_w_0().truncate().font_family(theme.code_font.clone()).text_color(colour.text_weak).child(step_words(item)));
                div()
                    .w_full()
                    .text_size(theme.size.caption)
                    .line_height(theme.size.caption_line)
                    .child(row)
                    // Opened, its whole input floats over the stream under it: nothing around it moves (visual-critic 3b65b9a3 N1).
                    .when(open && !whole.is_empty(), |step| {
                        step.child(
                            div().absolute().top_full().left(px(16.0)).h(px(0.0)).child(
                                deferred(
                                    anchored().snap_to_window_with_margin(px(8.0)).child(
                                        div()
                                            .id(("step-whole", index))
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
                                            .child(TextView::markdown(("step-whole-text", index), format!("```\n{whole}\n```")).selectable(true)),
                                    ),
                                )
                                .with_priority(1),
                            ),
                        )
                    })
                    .relative()
                    .into_any_element()
            }
            ItemKind::Error => div().w_full().px(theme.size.s12).py(theme.size.s8).rounded(theme.size.radius_control).bg(colour.danger_ground).text_color(colour.danger).child(self.prose(index, &item.text)).into_any_element(),
            ItemKind::Check | ItemKind::Compacted | ItemKind::Other => div().text_size(theme.size.caption).text_color(colour.text_weak).italic().child(item.text.clone()).into_any_element(),
        };
        // Right-click: its words to the clipboard (a step: its whole input).
        let copied = if item.kind == ItemKind::Step { step_whole(item) } else { item.text.clone() };
        block
            .id(("line", index))
            .child(body)
            .context_menu(move |menu, _, _| {
                let copied = copied.clone();
                menu.item(PopupMenuItem::new("Copier").on_click(move |_, _, cx| cx.write_to_clipboard(ClipboardItem::new_string(copied.clone()))))
            })
            .into_any_element()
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

    fn conversation(&mut self, cx: &mut Context<Self>) -> impl IntoElement {
        if self.lines.is_following_tail() {
            self.unseen = 0;
        }
        let (theme, colour) = (self.theme.clone(), self.theme.colour);
        let Some(open) = self.state.selected_conversation().cloned() else {
            let empty = if self.state.conversations.is_empty() { "Aucune conversation pour l’instant." } else { "Choisissez une conversation." };
            return div().flex_1().flex().items_center().justify_center().text_color(colour.text_weak).child(empty).into_any_element();
        };
        let ended = open.state.ended();
        let (live_colour, live, why) = self.live_words();
        let place = open.machine_name.clone().map(|name| format!(" · {name}")).unwrap_or_default();
        let asked = whole_ask(&open.title, &self.state.lines);
        let title = open.title.clone();
        let unseen = self.unseen;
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
                            .child(div().text_size(theme.size.caption).text_color(colour.text_weak).child(format!("{}{place}", state_words(open.state)))),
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
            .child(
                div()
                    .relative()
                    .flex_1()
                    .w_full()
                    .child(list(self.lines.clone(), cx.processor(|view, index: usize, _window, cx| view.line(index, cx))).size_full().py(theme.size.s12))
                    .child(Scrollbar::vertical(&self.lines))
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
                    }),
            )
            .into_any_element()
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
            .when(strong, |button| button.bg(colour.primary).text_color(colour.on_primary))
            .when(!strong, |button| button.border_1().border_color(colour.border).text_color(colour.text_strong).hover(|style| style.bg(colour.hover)))
            .child(words)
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
                    // The page it asked the browser for: openable again, and copyable when no browser opened.
                    .when_some(page, |card, page| {
                        let again = page.clone();
                        card.child(
                            div()
                                .p(theme.size.s8)
                                .rounded(theme.size.radius_control)
                                .bg(colour.raised)
                                .text_size(theme.size.caption)
                                .font_family(theme.code_font.clone())
                                .child(TextView::markdown("sign-in-page", format!("`{page}`")).selectable(true)),
                        )
                        .child(self.button("reopen", "Rouvrir la page", false).on_click(move |_, _, _| {
                            let _ = signin::open_browser(&again);
                        }))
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
    fn bench_frame(&mut self, window: &mut Window) {
        let ready = self.state.live == Live::Following && self.state.lines.len() > 20;
        let Some(bench) = self.bench.as_mut().filter(|bench| !bench.done) else { return };
        if !ready {
            return;
        }
        let now = Instant::now();
        let started = *bench.started.get_or_insert(now);
        bench.meter.frame(now);
        let elapsed = now - started;
        if elapsed < Bench::LENGTH {
            let up = (elapsed.as_millis() / 1500) % 2 == 0;
            self.lines.scroll_by(px(if up { -24.0 } else { 24.0 }));
            window.request_animation_frame();
            return;
        }
        bench.done = true;
        let mut render: Vec<f64> = bench.render.iter().map(|cost| cost.as_secs_f64() * 1000.0).collect();
        render.sort_by(f64::total_cmp);
        let render_p95 = render.get((render.len() * 95 / 100).min(render.len().saturating_sub(1))).copied().unwrap_or(0.0);
        let report = match bench.meter.summary() {
            Some(summary) => format!(
                "frames {} over {:.1} s scrolling {} lines: frame gap p50 {:.2} ms, p95 {:.2} ms, p99 {:.2} ms, max {:.2} ms; view build p95 {:.3} ms; first list {} ms\n",
                summary.frames,
                elapsed.as_secs_f64(),
                self.state.lines.len(),
                summary.p50_ms,
                summary.p95_ms,
                summary.p99_ms,
                summary.max_ms,
                render_p95,
                self.listed_after.map_or(-1, |after| after.as_millis() as i64)
            ),
            None => "no frames measured\n".into(),
        };
        eprint!("galaius-window bench: {report}");
        let _ = std::fs::write(&bench.out, report);
    }
}

impl Render for Galaius {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let built = Instant::now();
        self.bench_frame(window);
        self.pane_width = window.viewport_size().width - self.sidebar_width;
        let theme = self.theme.clone();
        let body = match self.state.phase.clone() {
            Phase::Ready => div()
                .size_full()
                .flex()
                .child(self.sidebar(window, cx))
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
                .child(self.conversation(cx))
                .on_drag_move(cx.listener(|view, event: &DragMoveEvent<EdgeDrag>, _, cx| {
                    view.sidebar_width = event.event.position.x.clamp(px(SIDEBAR_RANGE.0), px(SIDEBAR_RANGE.1));
                    cx.notify();
                }))
                .into_any_element(),
            Phase::SigningIn => self.notice("Connexion à Galaius", "Autorisez cette fenêtre dans la page Galaius ouverte dans votre navigateur.".into(), None, cx),
            Phase::Failed(why) => self.notice("Connexion impossible", error_words(&why, true), Some(why), cx),
        };
        if let Some(bench) = self.bench.as_mut().filter(|bench| bench.started.is_some() && !bench.done) {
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
                view.search.update(cx, |search, cx| search.set_value("", window, cx));
                view.query.clear();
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
    use super::{ago, holds_order, plain, step_whole, step_words, tool_words, whole_ask, WALK_HOLD};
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
        let item = TranscriptItem { at: 0.0, kind: ItemKind::Step, text: "journalctl -u galaius".into(), tool: Some("Bash".into()), input: "{\"command\":\"journalctl -u galaius\"}".into() };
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
        let sent = |text: &str| TranscriptItem { at: 0.0, kind: ItemKind::Sent, text: text.into(), tool: None, input: String::new() };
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
    fn the_list_holds_its_order_under_the_pointer_and_for_a_while_after_an_arrow() {
        let now = std::time::Instant::now();
        let walked = now - std::time::Duration::from_secs(2);
        assert!(holds_order(true, None, now));
        assert!(holds_order(false, Some(walked), now));
        assert!(!holds_order(false, Some(walked), walked + WALK_HOLD + std::time::Duration::from_millis(1)));
        assert!(!holds_order(false, None, now));
    }
}
