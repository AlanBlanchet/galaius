//! What is open: a project's conversation in the middle, what waits on him there on its left, what he asked and who works
//! on its right, and the line atop that names it and counts them.

use std::time::Duration;

use chrono::{DateTime, Utc};
use galaius_ui_core::api::{Conversation, ItemKind, Request, Requests, RunState, Worker, Workers};
use galaius_ui_core::client::encode;
use galaius_ui_core::lists::{Listed as _, Named};
use galaius_ui_core::platform::Platform;
use galaius_ui_core::roster;
use galaius_ui_core::state::Live;
use gpui_kit::assets::IconName;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::kit::Drawn;
use crate::room;
use crate::view::{since, state_words, whole_ask, Galaius, Pane, Words};
use crate::words::{fill, Language, Words as _};

/// How often what stands beside a conversation is read again.
const EVERY: Duration = Duration::from_secs(15);
/// The agents at work shown until he asks for every one.
const WORKERS: usize = 3;

/// What stands beside the open conversation.
#[derive(Default)]
pub struct Beside {
    /// What he asked, the newest last; where what he asked before starts.
    asked: Vec<Request>,
    earlier: Option<String>,
    workers: Vec<Worker>,
    /// Its requests are read, its agents too.
    known: bool,
    every_worker: bool,
    pub(crate) every_news: bool,
    reading: Option<Task<()>>,
}

impl Beside {
    fn waiting(&self) -> usize {
        self.workers.iter().filter(|worker| worker.state == Some(RunState::Waiting)).count()
    }
}

/// « 12 agents working · 1 waiting ».
fn at_work_words(many: usize, waiting: usize, language: Language) -> String {
    let working = language.counted(many, language.one_at_work(), language.many_at_work());
    if waiting == 0 { working } else { format!("{working} · {}", fill(language.in_wait(), waiting)) }
}

impl Galaius {
    /// `project` opened: on its conversation, else where its first one starts.
    pub(crate) fn enter(&mut self, project: Named, cx: &mut Context<Self>) {
        self.read = None;
        let main = roster::main(&project.id, &self.state.conversations).map(|row| (row.run_id.clone(), row.title.clone()));
        self.state.project = Some(project.clone());
        if let Some((run, title)) = main {
            let opened = self.state.visit(run, title);
            self.show(crate::view::Screen::Chat, cx);
            return self.receive(opened, cx);
        }
        self.leave(cx);
        self.in_project = true;
        self.show(crate::view::Screen::Chat, cx);
        // Its conversation may be further down than the list is read.
        let (Some(reads), true) = (self.reads.clone(), self.project(&project.id, cx).is_some_and(|project| project.last_activity_at.is_some())) else { return };
        let asked = reads.ask(galaius_ui_core::api::Listing { workspace: reads.workspace().to_owned(), project: Some(project.id.clone()), query: String::new(), before: None });
        cx.spawn(async move |view, cx| {
            let Ok(rows) = asked.await else { return };
            let _ = view.update(cx, |view, cx| {
                let waits = view.in_project && view.state.selected.is_none() && view.state.project.as_ref().is_some_and(|held| held.id == project.id);
                if let Some(row) = roster::main(&project.id, &rows).filter(|_| waits).cloned() {
                    let run = row.run_id.clone();
                    view.state.visiting = Some(row);
                    view.receive(galaius_ui_core::state::Event::Selected(run), cx);
                }
            });
        })
        .detach();
    }

    /// The open conversation left for his projects.
    pub(crate) fn back(&mut self, cx: &mut Context<Self>) {
        self.read = None;
        self.state.project = None;
        self.leave(cx);
        self.list_changed(cx);
        cx.notify();
    }

    /// What stands beside `run`, read now and again while it is open.
    pub(crate) fn read_beside(&mut self, run: String, cx: &mut Context<Self>) {
        self.beside = Beside::default();
        self.beside.reading = Some(cx.spawn(async move |view, cx| loop {
            let Ok(asked) = view.read_with(cx, |view, _| {
                let reads = view.reads.clone()?;
                let open = view.state.selected_conversation();
                let at_work = open.map(|open| open.at_work.clone()).unwrap_or_default();
                let machine = open.and_then(|open| open.machine_id.clone()).filter(|_| !at_work.is_empty());
                let workspace = reads.workspace().to_owned();
                let requests = reads.ask(Requests { workspace: workspace.clone(), run: run.clone(), before: None });
                Some((requests, machine.map(|machine| reads.ask(Workers { workspace, machine, runs: at_work }))))
            }) else {
                return;
            };
            if let Some((requests, workers)) = asked {
                let requests = requests.await;
                let workers = match workers {
                    Some(workers) => workers.await,
                    None => Ok(Vec::new()),
                };
                let told = view.update(cx, |view, cx| {
                    let beside = &mut view.beside;
                    beside.known = true;
                    if let Ok(page) = requests {
                        // The ones read before these stay above them.
                        let first = page.items.first().map(|request| request.entry.at);
                        let kept = beside.asked.iter().take_while(|request| first.is_some_and(|first| request.entry.at < first)).cloned().collect::<Vec<_>>();
                        if kept.is_empty() {
                            beside.earlier = page.next;
                        }
                        beside.asked = kept.into_iter().chain(page.items).collect();
                    }
                    if let Ok(mut workers) = workers {
                        workers.retain(|worker| worker.state.is_some_and(|state| !state.ended()));
                        workers.sort_by_key(|worker| worker.state == Some(RunState::Waiting));
                        beside.workers = workers;
                    }
                    cx.notify();
                });
                if told.is_err() {
                    return;
                }
            }
            cx.background_executor().timer(EVERY).await;
        }));
    }

    fn read_earlier(&mut self, cx: &mut Context<Self>) {
        let (Some(reads), Some(run), Some(before)) = (self.reads.clone(), self.state.selected.clone(), self.beside.earlier.take()) else { return };
        let asked = reads.ask(Requests { workspace: reads.workspace().to_owned(), run: run.clone(), before: Some(before.clone()) });
        cx.spawn(async move |view, cx| {
            let asked = asked.await;
            let _ = view.update(cx, |view, cx| {
                if view.state.selected.as_deref() != Some(run.as_str()) {
                    return;
                }
                match asked {
                    Ok(page) => {
                        view.beside.earlier = page.next;
                        view.beside.asked.splice(0..0, page.items);
                    }
                    // Asked again at his next press.
                    Err(_) => view.beside.earlier = Some(before),
                }
                cx.notify();
            });
        })
        .detach();
    }

    /// The conversation at what he asked at `at`: its line, or the first one read when it is older.
    fn to_request(&mut self, at: f64, cx: &mut Context<Self>) {
        self.read = None;
        let line = self.state.lines.iter().position(|line| line.kind == ItemKind::Sent && line.at >= at - 1.0);
        let older = self.state.lines.first().is_some_and(|first| first.at > at + 1.0);
        let row = line.filter(|_| !older).and_then(|line| self.rows_shown.iter().rposition(|row| row.lines().contains(&line))).unwrap_or(0);
        self.lines.pause_following_tail();
        self.lines.scroll_to(ListOffset { item_ix: row, offset_in_item: px(0.0) });
        cx.notify();
    }

    /// The project what is open belongs to.
    fn its_project(&self, open: Option<&Conversation>, cx: &App) -> Option<Named> {
        let named = |id: &String| self.project(id, cx).map(|project| Named { id: project.id, name: project.name });
        match open {
            Some(open) if !open.projects.is_empty() => open.projects.iter().find_map(named),
            Some(open) => self.state.project.clone().filter(|project| roster::main(&project.id, &self.state.conversations).is_some_and(|main| main.run_id == open.run_id)),
            None => self.state.project.clone(),
        }
    }

    /// How wide what stands on each side of the conversation is, in a pane `pane` px wide (0: too narrow for them).
    pub(crate) fn sides(&self, pane: Pixels) -> Pixels {
        let size = self.theme.size;
        let free = (pane - size.reading - px(room::EDGE * 2.0)) / 2.0;
        let (least, most) = (size.side_least + size.side_gap, size.side + size.side_gap);
        if free < least || self.phone { px(0.0) } else { free.min(most) }
    }

    /// What is open, whole: its head, and under it what waits, the conversation, what he asked and who works.
    pub(crate) fn page(&mut self, window: &mut Window, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let open = self.state.selected_conversation().cloned();
        let project = self.its_project(open.as_ref(), cx);
        let head = self.page_head(open.as_ref(), project.as_ref(), cx);
        let side = self.side;
        let id = project.as_ref().map(|project| project.id.clone());
        let left = (side > px(0.0)).then(|| div().flex_none().w(side).h_full().pt(size.s16).pl(size.s24).child(self.waits_side(id.as_deref(), open.as_ref(), cx)));
        let right = (side > px(0.0)).then(|| div().flex_none().w(side).h_full().pt(size.s16).pr(size.s24).child(self.asked_side(cx)));
        let middle = match (&self.read, &open, project) {
            (Some(read), ..) => read.clone().into_any_element(),
            (None, Some(_), _) => self.talk(window, cx),
            (None, None, Some(project)) => self.starting(&project.name, window, cx),
            (None, None, None) => div().flex_1().flex().items_center().justify_center().text_color(colour.text_weak).child(self.pill(self.language.reading())).into_any_element(),
        };
        div()
            .size_full()
            .flex()
            .flex_col()
            .child(head)
            .child(div().flex_1().min_h_0().w_full().flex().children(left).child(div().flex_1().min_w_0().h_full().flex().flex_col().child(middle)).children(right))
            .into_any_element()
    }

    /// The conversation's lines and the box under them; a group's steps beside both.
    fn talk(&mut self, window: &mut Window, cx: &mut Context<Self>) -> AnyElement {
        if self.lines.is_following_tail() {
            self.unseen = 0;
        }
        let pane = f32::from(self.pane_width);
        let room = self.shown_room(pane, window);
        let drawer = self.drawer(px(room.drawer.max(room::DRAWER.0.min(pane))), room.over, cx);
        div()
            .relative()
            .flex_1()
            .min_h_0()
            .w_full()
            .flex()
            .flex_col()
            .child(Pane::cached(&self.stream_pane, StyleRefinement::default().flex_1().w_full().min_h_0()))
            .children(self.pending_bubble())
            .child(self.composer_bar(cx))
            .children(drawer)
            .into_any_element()
    }

    /// The line atop: the way back, whose conversation it is, its other pages, and what is happening in it.
    fn page_head(&self, open: Option<&Conversation>, project: Option<&Named>, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let state = open.map(|open| self.state.state_of(open, Utc::now()));
        let name = project.map(|project| project.name.clone()).or_else(|| open.map(|open| open.title.clone())).unwrap_or_default();
        // A conversation's own name is its ask's first words: the whole ask on hover.
        let asked = open.and_then(|open| whole_ask(&open.title, &self.state.lines).or_else(|| project.map(|_| open.title.clone())));
        let tile = project.map(|project| self.tile(self.letters(&project.id, cx), self.project(&project.id, cx).and_then(|project| project.colour).as_deref(), 26.0));
        let waits = self.waiting.read(cx).rows().iter().filter(|item| item.waits() && item.project.as_ref().map(|named| &named.id) == project.map(|project| &project.id)).filter(|item| project.is_some() || open.is_some_and(|open| item.anchor.as_ref().is_some_and(|anchor| open.is(&anchor.run)))).cloned().collect::<Vec<_>>();
        let working = open.map_or(0, |open| open.at_work.len());
        let chip = |id: &'static str, tint: Rgba, words: String| {
            div().id(id).flex_none().h(px(24.0)).px(size.s8).flex().items_center().gap(size.s4).rounded_full().bg(colour.panel).border_1().border_color(colour.border_weak).text_size(size.caption).font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(div().size(px(8.0)).rounded_full().bg(tint)).child(words)
        };
        // What it is not doing as it should, or is about to do.
        let (live_tint, live, why) = self.live_words();
        let cut = matches!(self.state.live, Live::Retrying(_) | Live::Stopped(_)) && open.is_some();
        let stands = match state {
            _ if open.is_some_and(|open| self.resuming(open)) => Some((colour.success, language.resuming().to_owned())),
            Some(state @ (RunState::Failed | RunState::Lost | RunState::Stopped)) => Some((self.state_colour(state), state_words(state, language).to_owned())),
            _ => None,
        };
        let first = waits.first().cloned();
        let waits = waits.len();
        div()
            .flex_none()
            .w_full()
            .h(if self.phone { px(56.0) } else { size.head })
            .px(size.s12)
            .flex()
            .items_center()
            .gap(size.s4)
            .when(self.phone, |head| head.bg(colour.panel).border_b_1().border_color(colour.border_weak))
            .child(self.glyph("back", IconName::ArrowLeft, language.back()).on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.back(cx))))
            .child(
                div()
                    .id("name")
                    .min_w_0()
                    .px(size.s4)
                    .flex()
                    .items_center()
                    .gap(size.s12)
                    .children(tile)
                    .child(div().min_w_0().truncate().text_size(size.body).line_height(size.body_line).font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(name))
                    .when_some(asked, |title, asked| title.tooltip(move |_, cx| cx.new(|_| Words(asked.clone(), px(0.0))).into())),
            )
            .when_some(project.filter(|_| !self.phone), |head, project| {
                let page = |rest: &str| format!("#chat?project={}&{rest}", encode(&project.id));
                let led = [("meeting", IconName::Users, language.meeting(), page("meet=1")), ("files", IconName::Folder, language.files(), page("files=")), ("team", IconName::Bot, language.team(), page("team=1"))];
                head.children(led.map(|(id, icon, words, page)| {
                    div().id(id).flex_none().h(px(36.0)).px(size.s8).flex().items_center().gap(size.s8).rounded(size.radius_control).cursor_pointer().hover(move |style| style.bg(colour.strong)).font_weight(FontWeight::BOLD).text_color(colour.text_strong).child(self.icon(icon, 20.0, colour.text_strong)).child(words).on_click(cx.listener(
                        move |view, _: &ClickEvent, _, _| view.here.open(&view.here.server().page(&page)),
                    ))
                }))
                .child(self.glyph("settings", IconName::Settings, language.settings()).on_click({
                    let page = page("settings=1");
                    cx.listener(move |view, _: &ClickEvent, _, _| view.here.open(&view.here.server().page(&page)))
                }))
            })
            .child(div().w(size.s16).flex_none())
            .children(first.filter(|_| waits > 0).map(|first| {
                chip("waits", colour.primary, language.counted(waits, language.one_waits(), language.many_wait())).cursor_pointer().hover(move |style| style.bg(colour.hover)).on_click(cx.listener(move |view, _: &ClickEvent, window, cx| {
                    view.lead(crate::board::Press::Read(Box::new(first.clone())), String::new(), window, cx);
                }))
            }))
            .when(working > 0, |head| head.child(chip("at-work", colour.primary, at_work_words(working, self.beside.waiting(), language))))
            .children(stands.map(|(tint, words)| chip("stands", tint, words)))
            .when(cut, |head| head.child(chip("live", live_tint, live).when_some(why, |chip, why| chip.tooltip(move |_, cx| cx.new(|_| Words(why.clone(), px(0.0))).into()))))
    }

    /// What he asked here, and who works on it now.
    fn asked_side(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let beside = &self.beside;
        let now = Utc::now();
        let asked: Vec<_> = beside
            .asked
            .iter()
            .enumerate()
            .map(|(at, request)| {
                let going = request.state.as_deref() == Some("working");
                let (icon, tint) = match request.state.as_deref() {
                    Some("answered") => (IconName::Check, colour.text_weak),
                    Some("working") => (IconName::RefreshCw, colour.primary_text),
                    Some("not_sent") => (IconName::TriangleAlert, colour.warning),
                    _ => (IconName::Minus, colour.text_weak),
                };
                let moment = request.entry.at;
                let whole = request.words.clone();
                div()
                    .id(("asked", at))
                    .h(px(28.0))
                    .flex()
                    .items_center()
                    .gap(size.s4)
                    .cursor_pointer()
                    .text_color(if going { colour.primary_text } else { colour.text })
                    .hover(|style| style.underline())
                    .tooltip(move |_, cx| cx.new(|_| Words(whole.clone(), px(0.0))).into())
                    .on_click(cx.listener(move |view, _: &ClickEvent, _, cx| view.to_request(moment, cx)))
                    .child(self.icon(icon, 16.0, tint))
                    .child(div().flex_1().min_w_0().truncate().child(request.words.lines().next().unwrap_or_default().to_owned()))
            })
            .collect();
        let shown = if beside.every_worker { beside.workers.len() } else { WORKERS };
        let workers: Vec<_> = beside
            .workers
            .iter()
            .take(shown)
            .enumerate()
            .map(|(at, worker)| {
                let run = worker.run_id.clone();
                let task = worker.task.clone().unwrap_or_default();
                let letters = roster::letters([(worker.run_id.as_str(), worker.name.as_str())]).into_values().next().unwrap_or_default();
                let moved = worker.last_at.or(worker.started_at).and_then(|at| DateTime::<Utc>::from_timestamp(at as i64, 0)).map(|at| since(at, now, language)).unwrap_or_default();
                let opened = worker.name.clone();
                div()
                    .id(("worker", at))
                    .pb(size.s16)
                    .flex()
                    .gap(size.s8)
                    .cursor_pointer()
                    .hover(|style| style.underline())
                    .on_click(cx.listener(move |view, _: &ClickEvent, window, cx| view.lead(crate::board::Press::Conversation(run.clone()), opened.clone(), window, cx)))
                    .child(self.ringed(self.face(worker.role.as_deref().unwrap_or(&worker.name), letters, 24.0), None).size(px(24.0)).m_0())
                    .child(
                        div()
                            .flex_1()
                            .min_w_0()
                            .child(div().flex().gap(size.s8).child(div().flex_1().min_w_0().truncate().font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(worker.name.clone())).child(div().flex_none().text_size(size.caption).text_color(colour.text_weak).child(moved)))
                            .child(div().truncate().text_color(colour.text).child(task.lines().next().unwrap_or_default().to_owned())),
                    )
            })
            .collect();
        let (many, waiting) = (beside.workers.len(), beside.waiting());
        let count = (many > 0).then(|| if waiting > 0 { format!("{many} · {}", fill(language.in_wait(), waiting)) } else { many.to_string() });
        let known = beside.known;
        div()
            .id("side-asked")
            .size_full()
            .overflow_y_scroll()
            .flex()
            .flex_col()
            .child(self.side_title(language.your_requests(), None).pb(size.s4))
            .when(known && asked.is_empty(), |side| side.child(div().text_color(colour.text_weak).child(language.nothing_requested())))
            .children(asked)
            .when(beside.earlier.is_some(), |side| side.child(div().flex().pl(px(20.0)).pt(size.s4).child(self.link("earlier", language.earlier()).on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.read_earlier(cx))))))
            .child(self.side_title(language.at_work(), count).pt(size.s16).pb(size.s8))
            .when(known && many == 0, |side| side.child(div().text_color(colour.text_weak).child(language.nobody())))
            .children(workers)
            .when(many > shown, |side| {
                side.child(div().flex().pl(px(32.0)).child(self.link("more-workers", fill(language.more(), many - shown)).on_click(cx.listener(|view, _: &ClickEvent, _, cx| {
                    view.beside.every_worker = true;
                    cx.notify();
                }))))
            })
    }

}
