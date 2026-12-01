//! The window's one view: his conversations on the left, the open one's live stream on the right. It draws `State` and
//! turns clicks and network news into its events; the network runs on threads of its own, never on the drawing thread.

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
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::meter::Meter;
use crate::theme::Theme;

/// How often the list is read again (the open conversation is live; the list follows at this pace).
const LIST_EVERY: Duration = Duration::from_secs(5);
/// The rows a list read asks for.
const LIST_LIMIT: u32 = 100;
const ROW_HEIGHT: f32 = 64.0;
const SIDEBAR_WIDTH: f32 = 320.0;

/// What the network threads hand the view.
pub enum Message {
    Core(Event),
    Client(Client),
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
}

impl Galaius {
    pub fn new(cx: &mut Context<Self>, server: Server, theme: Theme, bench: Option<Bench>) -> Self {
        let (tx, rx) = async_channel::unbounded::<Message>();
        cx.spawn(async move |this, cx| {
            while let Ok(message) = rx.recv().await {
                if this.update(cx, |view, cx| view.receive(message, cx)).is_err() {
                    break;
                }
            }
        })
        .detach();
        let lines = ListState::new(0, ListAlignment::Bottom, px(800.0));
        lines.set_follow_mode(FollowMode::Tail);
        let mut view = Self {
            state: State::default(),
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
        };
        view.sign_in(false);
        view
    }

    /// Signs in on its own thread: the kept session, else (or when `again`) the browser.
    fn sign_in(&mut self, again: bool) {
        self.follow.fetch_add(1, Ordering::SeqCst);
        self.listing.fetch_add(1, Ordering::SeqCst);
        let (tx, server) = (self.tx.clone(), self.server.clone());
        std::thread::spawn(move || {
            if again {
                Session::forget(&server);
            }
            let fresh = |server: &Server| -> Result<(Client, _), Error> {
                let client = Client::new(signin::sign_in(server, signin::open_browser)?);
                let bootstrap = client.bootstrap()?;
                Ok((client, bootstrap))
            };
            let signed = signin::session(&server, signin::open_browser).and_then(|session| {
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
            Message::Core(event) => {
                let fresh = matches!(event, Event::Selected(_) | Event::Stream(Update::Opened { .. }));
                let first_list = matches!(event, Event::Listed(Ok(_))) && self.listed_after.is_none();
                let before = self.state.lines.len();
                let effect = self.state.apply(event);
                if first_list {
                    let after = self.opened.elapsed();
                    self.listed_after = Some(after);
                    eprintln!("galaius-window: {} conversations shown {} ms after the window opened", self.state.conversations.len(), after.as_millis());
                }
                let after = self.state.lines.len();
                if fresh || after < before {
                    self.lines.reset(after);
                } else if after > before {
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

    fn dot(&self, state: RunState) -> Div {
        let colour = self.state_colour(state);
        let ring = div().size(px(10.0)).rounded_full().bg(colour);
        if state == RunState::Working {
            div().size(px(18.0)).flex().items_center().justify_center().rounded_full().bg(colour.alpha(0.18)).child(ring)
        } else {
            div().size(px(18.0)).flex().items_center().justify_center().child(ring)
        }
    }

    fn row(&self, index: usize, conversation: &Conversation, now: DateTime<Utc>, cx: &mut Context<Self>) -> impl IntoElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let selected = self.state.selected.as_deref() == Some(conversation.run_id.as_str());
        let run = conversation.run_id.clone();
        let last = conversation.last.lines().find(|line| !line.trim().is_empty()).unwrap_or("").to_owned();
        // A definite width: the list sizes its items to their content, which would push long titles past the panel.
        div()
            .id(index)
            .w(px(SIDEBAR_WIDTH) - theme.size.s8 * 2.0 - px(1.0))
            .h(px(ROW_HEIGHT))
            .mx(theme.size.s8)
            .px(theme.size.s12)
            .flex()
            .items_center()
            .gap(theme.size.s12)
            .rounded(theme.size.radius_control)
            .cursor_pointer()
            .when(selected, |row| row.bg(colour.primary_ground))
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

    fn sidebar(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let count = self.state.conversations.len();
        let who = self.state.account.as_ref().map(|account| account.display_name.clone().unwrap_or_else(|| account.email.clone())).unwrap_or_default();
        let now = Utc::now();
        div()
            .w(px(SIDEBAR_WIDTH))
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
                    .child(div().size(theme.size.mark).rounded_full().bg(colour.primary).flex().items_center().justify_center().text_color(colour.on_primary).font_weight(FontWeight::BOLD).child("G"))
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
                    .justify_between()
                    .text_size(theme.size.caption)
                    .text_color(colour.text_weak)
                    .child("Conversations")
                    .child(count.to_string()),
            )
            .when_some(self.state.list_error.as_ref().map(error_words), |sidebar, error| {
                sidebar.child(div().mx(theme.size.s16).mb(theme.size.s8).p(theme.size.s8).rounded(theme.size.radius_control).bg(colour.danger_ground).text_color(colour.danger).text_size(theme.size.caption).child(error))
            })
            .child(
                uniform_list(
                    "conversations",
                    count,
                    cx.processor(move |view, range: std::ops::Range<usize>, _window, cx| {
                        range.map(|index| view.row(index, &view.state.conversations[index].clone(), now, cx).into_any_element()).collect::<Vec<_>>()
                    }),
                )
                .track_scroll(&self.rows)
                .flex_1()
                .pb(theme.size.s8),
            )
    }

    fn line(&self, index: usize) -> AnyElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let Some(item) = self.state.lines.get(index) else { return div().into_any_element() };
        let block = div().w_full().px(theme.size.s24).py(theme.size.s4);
        match item.kind {
            ItemKind::Sent => block
                .flex()
                .justify_end()
                .child(
                    div()
                        .max_w(px(640.0))
                        .px(theme.size.s12)
                        .py(theme.size.s8)
                        .rounded(theme.size.radius_container)
                        .bg(colour.primary_ground)
                        .text_color(colour.text_strong)
                        .text_size(theme.size.small)
                        .line_height(theme.size.small_line)
                        .child(item.text.clone()),
                )
                .into_any_element(),
            ItemKind::Said | ItemKind::Final | ItemKind::Stated => block
                .child(
                    div()
                        .pl(theme.size.s12)
                        .border_l_2()
                        .border_color(if item.kind == ItemKind::Final { colour.primary } else { colour.border_weak })
                        .text_color(if item.kind == ItemKind::Final { colour.text_strong } else { colour.text })
                        .text_size(theme.size.small)
                        .line_height(theme.size.small_line)
                        .child(item.text.clone()),
                )
                .into_any_element(),
            ItemKind::Step => block
                .flex()
                .items_center()
                .gap(theme.size.s8)
                .text_size(theme.size.caption)
                .line_height(theme.size.caption_line)
                .child(div().flex_none().size(px(6.0)).rounded_full().bg(colour.info))
                .child(div().flex_none().text_color(colour.info).font_weight(FontWeight::MEDIUM).child(item.tool.clone().unwrap_or_else(|| "étape".into())))
                .child(div().flex_1().min_w_0().truncate().font_family(theme.code_font.clone()).text_color(colour.text_weak).child(step_words(item)))
                .into_any_element(),
            ItemKind::Error => block
                .child(div().px(theme.size.s12).py(theme.size.s8).rounded(theme.size.radius_control).bg(colour.danger_ground).text_color(colour.danger).text_size(theme.size.small).child(item.text.clone()))
                .into_any_element(),
            ItemKind::Check | ItemKind::Compacted | ItemKind::Other => {
                block.text_size(theme.size.caption).text_color(colour.text_weak).italic().child(item.text.clone()).into_any_element()
            }
        }
    }

    fn live_words(&self) -> (Rgba, String) {
        let colour = &self.theme.colour;
        match &self.state.live {
            Live::Opening => (colour.text_weak, "Ouverture…".into()),
            Live::Following => (colour.success, "En direct".into()),
            Live::Retrying(why) => (colour.warning, format!("Reconnexion… {}", error_words(why))),
            Live::Stopped(why) => (colour.danger, format!("Arrêté : {}", error_words(why))),
        }
    }

    fn conversation(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        let Some(open) = self.state.selected_conversation().cloned() else {
            let empty = if self.state.conversations.is_empty() { "Aucune conversation pour l’instant." } else { "Choisissez une conversation." };
            return div().flex_1().flex().items_center().justify_center().text_color(colour.text_weak).child(empty).into_any_element();
        };
        let (live_colour, live) = self.live_words();
        let place = open.machine_name.clone().map(|name| format!(" · {name}")).unwrap_or_default();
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
                            .child(div().truncate().font_family(theme.heading_font.clone()).text_size(theme.size.heading).line_height(theme.size.heading_line).text_color(colour.text_strong).child(open.title.clone()))
                            .child(div().text_size(theme.size.caption).text_color(colour.text_weak).child(format!("{}{place}", state_words(open.state)))),
                    )
                    .child(
                        div()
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
                            .child(live),
                    ),
            )
            .child(list(self.lines.clone(), cx.processor(|view, index: usize, _window, _cx| view.line(index))).flex_1().w_full().py(theme.size.s12))
            .into_any_element()
    }

    fn notice(&self, title: &str, words: String, retry: bool, cx: &mut Context<Self>) -> AnyElement {
        let (theme, colour) = (&self.theme, &self.theme.colour);
        div()
            .size_full()
            .flex()
            .items_center()
            .justify_center()
            .child(
                div()
                    .w(px(420.0))
                    .p(theme.size.s32)
                    .flex()
                    .flex_col()
                    .gap(theme.size.s16)
                    .rounded(theme.size.radius_shell)
                    .bg(colour.panel)
                    .border_1()
                    .border_color(colour.border_weak)
                    .child(div().size(theme.size.mark_large).rounded_full().bg(colour.primary).flex().items_center().justify_center().text_color(colour.on_primary).text_size(theme.size.heading).font_weight(FontWeight::BOLD).child("G"))
                    .child(div().font_family(theme.heading_font.clone()).text_size(theme.size.heading).line_height(theme.size.heading_line).text_color(colour.text_strong).child(title.to_owned()))
                    .child(div().text_color(colour.text).line_height(theme.size.small_line).child(words))
                    .when(retry, |card| {
                        card.child(
                            div()
                                .id("retry")
                                .px(theme.size.s16)
                                .py(theme.size.s8)
                                .rounded(theme.size.radius_control)
                                .bg(colour.primary)
                                .text_color(colour.on_primary)
                                .font_weight(FontWeight::MEDIUM)
                                .cursor_pointer()
                                .flex()
                                .justify_center()
                                .child("Se connecter")
                                .on_click(cx.listener(|view, _: &ClickEvent, _, cx| {
                                    view.state.phase = Phase::SigningIn;
                                    view.sign_in(true);
                                    cx.notify();
                                })),
                        )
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
        let theme = self.theme.clone();
        let body = match self.state.phase.clone() {
            Phase::Ready => div().size_full().flex().child(self.sidebar(cx)).child(self.conversation(cx)).into_any_element(),
            Phase::SigningIn => self.notice(
                "Connexion à Galaius",
                format!("Autorisez cette fenêtre dans la page qui vient de s’ouvrir dans votre navigateur ({}).", self.server.origin()),
                false,
                cx,
            ),
            Phase::Failed(why) => self.notice("Connexion impossible", error_words(&why), true, cx),
        };
        if let Some(bench) = self.bench.as_mut().filter(|bench| bench.started.is_some() && !bench.done) {
            bench.render.push(built.elapsed());
        }
        div()
            .size_full()
            .bg(theme.colour.page)
            .text_color(theme.colour.text)
            .font_family(theme.body_font.clone())
            .text_size(theme.size.small)
            .line_height(theme.size.small_line)
            .child(body)
    }
}

/// A failure in his words.
fn error_words(error: &Error) -> String {
    match error {
        Error::SignedOut => "la session est terminée, reconnectez-vous.".into(),
        Error::Refused(status) => format!("le serveur a refusé (HTTP {status})."),
        Error::Network(_) => "pas de réponse du serveur ou du navigateur.".into(),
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

/// A step as one line: its input's first line, else its text.
fn step_words(item: &TranscriptItem) -> String {
    let words = if item.input.trim().is_empty() { &item.text } else { &item.input };
    words.lines().find(|line| !line.trim().is_empty()).unwrap_or("").to_owned()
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
    use super::{ago, step_words};
    use chrono::{TimeZone, Utc};
    use galaius_ui_core::api::{ItemKind, TranscriptItem};

    #[test]
    fn ago_says_minutes_hours_yesterday_days() {
        let now = Utc.with_ymd_and_hms(2026, 12, 1, 12, 0, 0).unwrap();
        let said: Vec<String> = [5, 120, 7200, 90_000, 400_000, -30].iter().map(|back| ago(now - chrono::Duration::seconds(*back), now)).collect();
        assert_eq!(said, ["à l’instant", "2 min", "2 h", "hier", "4 j", "à l’instant"]);
    }

    #[test]
    fn a_step_reads_its_input_first_line() {
        let item = TranscriptItem { at: 0.0, kind: ItemKind::Step, text: "ran".into(), tool: Some("Bash".into()), input: "\n  ls -la\nmore".into() };
        assert_eq!(step_words(&item), "  ls -la");
        assert_eq!(step_words(&TranscriptItem { input: String::new(), ..item }), "ran");
    }
}
