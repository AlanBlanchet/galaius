//! What is open: a project's conversation in the middle, what waits on him there on its left, what he asked and who works
//! on its right, and the line atop that names it and counts them.

use std::collections::hash_map::DefaultHasher;
use std::hash::{Hash as _, Hasher as _};
use std::time::Duration;

use chrono::{DateTime, Utc};
use futures_util::stream::FuturesUnordered;
use futures_util::{FutureExt as _, StreamExt as _};
use galaius_ui_core::api::{Conversation, Crew, ItemKind, Request, RequestPage, Requests, RunState, RunWhole, RunsOn, Teammate, Told, Turn, TurnAsked, Whose, Worker, Workers};
use galaius_ui_core::client::{encode, Error};
use galaius_ui_core::lists::{Listed as _, Named, Waiting, WaitingPage};
use galaius_ui_core::platform::Pending;
use galaius_ui_core::roster;
use galaius_ui_core::state::Live;
use gpui_kit::assets::IconName;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::aboard::Aboard;
use crate::about::Card;
use crate::board::{Leads, Press};
use crate::kit::{Drawn, Pressed as _};
use crate::places::on_web;
use crate::room;
use crate::view::{error_words, HisReads, since, state_words, whole_ask, Galaius, Pane, Words};
use crate::words::{fill, Words as _};

/// How often what stands beside a conversation is read again.
const EVERY: Duration = Duration::from_secs(15);
/// The role of the agent he talks to.
pub(crate) const LEAD: &str = "main";
/// The agents at work shown until he asks for every one.
const WORKERS: usize = 3;
/// The agents asked for one by one when their PC does not name them.
const LEFT_OUT: usize = 6;

/// What stands beside the open conversation.
#[derive(Default)]
pub struct Beside {
    /// The conversation it stands beside.
    of: Option<String>,
    /// What he asked, the newest last; where what he asked before starts.
    pub(crate) asked: Vec<Request>,
    earlier: Option<String>,
    pub(crate) workers: Vec<Worker>,
    /// What is planned for the newest one, and whether each line of it is asked for.
    pub(crate) turn: Option<Turn>,
    pub(crate) every_line: bool,
    /// Its requests are read; its agents too; why the last read of either failed.
    known_asked: bool,
    /// What its agents told him, the oldest first.
    told: Vec<Waiting>,
    known: bool,
    unread: Option<Error>,
    every_worker: bool,
    pub(crate) every_news: bool,
    reading: Option<Task<()>>,
    /// Its project's team, what its next turn runs on, and the read of both.
    pub(crate) team: Vec<Teammate>,
    pub(crate) reads_team: Option<Task<()>>,
    pub(crate) runs_on: Option<RunsOn>,
    /// What it runs on is still asked, and nothing of it is kept.
    pub(crate) naming: bool,
    pub(crate) about: Option<Task<()>>,
    /// Where his next message goes, and the read of it.
    pub(crate) aboard: Aboard,
    pub(crate) reads_aboard: Option<Task<()>>,
    /// The card open over the page.
    pub(crate) card: Option<Card>,
}

/// One answer about what stands beside a conversation.
enum Heard {
    Requests(Result<RequestPage, Error>),
    Turn(Result<Turn, Error>),
    Workers(Result<Vec<Worker>, Error>),
    Told(Result<WaitingPage, Error>),
}

/// What stands beside a conversation, asked: his requests, its plan, who works on it, what he was told.
type Asked = [Pending<Heard>; 4];

/// An id as a row's key.
fn key_of(id: &str) -> usize {
    let mut hasher = DefaultHasher::new();
    id.hash(&mut hasher);
    hasher.finish() as usize
}

impl Beside {
    /// The agent he talks to is done: it is none of the ones at work.
    pub(crate) fn rests(&mut self) {
        self.workers.retain(|worker| worker.role.as_deref() != Some(LEAD));
    }

    /// A page's first request by its place, counted from the oldest: what `next` says.
    fn start(next: Option<&str>) -> usize {
        next.and_then(|next| next.parse().ok()).unwrap_or(0)
    }

    /// Its last requests, read again: they join the held ones by their places (the time of one changes between two reads).
    fn asks(&mut self, page: RequestPage) {
        let (held, start) = (Self::start(self.earlier.as_deref()), Self::start(page.next.as_deref()));
        match start.checked_sub(held).filter(|kept| *kept <= self.asked.len() && !page.items.is_empty()) {
            Some(kept) => self.asked.truncate(kept),
            // Others stand between the two: « Earlier » reads them.
            None => {
                self.asked.clear();
                self.earlier = page.next;
            }
        }
        self.asked.extend(page.items.into_iter().rev());
    }

    /// The ones before them.
    fn asked_earlier(&mut self, page: RequestPage, before: usize) {
        let missing = before.saturating_sub(Self::start(page.next.as_deref()));
        self.asked.splice(0..0, page.items.into_iter().rev().take(missing));
        self.earlier = page.next;
    }

    /// Each news told in `run` and when, for its place among the lines.
    pub(crate) fn told_places(&self, run: Option<&str>) -> Vec<(usize, f64)> {
        if self.of.as_deref() != run { Vec::new() } else { self.told.iter().map(|news| (key_of(&news.id), news.told_at())).collect() }
    }

    pub(crate) fn waiting(&self) -> usize {
        self.workers.iter().filter(|worker| worker.stands() == Some(RunState::Waiting)).count()
    }
}

impl Galaius {
    /// `project` opened: on its conversation, else where its first one starts.
    pub(crate) fn enter(&mut self, project: Named, cx: &mut Context<Self>) {
        self.read = None;
        let main = roster::main(&project.id, &self.state.conversations).map(|row| (row.open_as().to_owned(), row.title.clone()));
        self.state.project = Some(project.clone());
        if let Some((run, title)) = main {
            let opened = self.state.visit(run, title);
            self.show(crate::view::Screen::Chat, cx);
            return self.receive(opened, cx);
        }
        self.leave(cx);
        self.in_project = true;
        self.read_aboard(cx);
        self.show(crate::view::Screen::Chat, cx);
        self.seek_main(project, cx);
    }

    /// The list came once he had opened `project`: on its conversation, if he is still there and it has one.
    pub(crate) fn found(&mut self, project: Named, cx: &mut Context<Self>) {
        let there = self.in_project && self.state.selected.is_none() && self.state.project.as_ref() == Some(&project);
        if there && roster::main(&project.id, &self.state.conversations).is_some() {
            self.enter(project, cx);
        }
    }

    /// The conversation of `project`, further down than the list is read: opened when it is found.
    fn seek_main(&mut self, project: Named, cx: &mut Context<Self>) {
        self.seeking = None;
        let (Some(reads), true) = (self.reads.clone(), self.project(&project.id, cx).is_some_and(|project| project.last_activity_at.is_some())) else { return };
        let asked = reads.ask(galaius_ui_core::api::Listing { workspace: reads.workspace().to_owned(), project: Some(project.id.clone()), query: String::new(), before: None });
        self.seeking = Some(None);
        cx.notify();
        cx.spawn(async move |view, cx| {
            let rows = asked.await;
            let _ = view.update(cx, |view, cx| {
                let waits = view.in_project && view.state.selected.is_none() && view.state.project.as_ref().is_some_and(|held| held.id == project.id);
                if !waits {
                    return;
                }
                cx.notify();
                let rows = match rows {
                    Ok(rows) => rows,
                    Err(error) => return view.seeking = Some(Some(error)),
                };
                view.seeking = None;
                if let Some(row) = roster::main(&project.id, &rows).cloned() {
                    let run = row.open_as().to_owned();
                    view.state.visiting = Some(row);
                    view.receive(galaius_ui_core::state::Event::Selected(run), cx);
                }
            });
        })
        .detach();
    }

    /// A project he opened whose conversation is looked for, or could not be.
    pub(crate) fn sought(&self, cx: &mut Context<Self>) -> Option<AnyElement> {
        let (language, seeking) = (self.language, self.seeking.as_ref().filter(|_| self.in_project && self.state.selected.is_none())?);
        let Some(error) = seeking else { return Some(self.skeleton().into_any_element()) };
        let why = fill(language.not_updated(), error_words(error, false, language));
        let again = cx.listener(|view, _: &ClickEvent, _, cx| {
            if let Some(project) = view.state.project.clone() {
                view.seek_main(project, cx);
            }
        });
        Some(div().absolute().inset_0().p(self.theme.size.s16).flex().items_center().justify_center().child(self.unread("project-unread", why, language, again)).into_any_element())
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
    /// (`again`: whatever stands there). An agent's work opened within it leaves it as it stands.
    pub(crate) fn read_beside(&mut self, again: bool, cx: &mut Context<Self>) {
        let Some(run) = self.state.page().map(|page| page.open_as().to_owned()).or_else(|| self.state.selected.clone()) else { return };
        if !again && self.beside.of.as_ref() == Some(&run) {
            (self.beside.runs_on, self.beside.card) = (None, None);
            return self.read_about(cx);
        }
        self.beside = Beside { of: Some(run.clone()), ..Beside::default() };
        self.read_about(cx);
        self.read_aboard(cx);
        // Its last answers first, then each of the server's as it comes: one that is slow holds back none of the others.
        if let Some(reads) = self.reads.clone() {
            for heard in self.ask_beside(&reads.kept(), &run).into_iter().filter_map(|heard| heard.now_or_never()) {
                self.hears(heard, true, cx);
            }
        }
        self.beside.reading = Some(cx.spawn(async move |view, cx| loop {
            let Ok(asked) = view.read_with(cx, |view, _| Some(view.ask_beside(view.reads.as_ref()?, &run))) else { return };
            if let Some(asked) = asked {
                let mut answers: FuturesUnordered<_> = asked.into_iter().collect();
                while let Some(heard) = answers.next().await {
                    if view.update(cx, |view, cx| view.hears(heard, false, cx)).is_err() {
                        return;
                    }
                }
            }
            cx.background_executor().timer(EVERY).await;
        }));
    }

    fn ask_beside(&self, reads: &HisReads, run: &str) -> Asked {
        let (workspace, run) = (reads.workspace().to_owned(), run.to_owned());
        let open = self.state.page();
        let at_work = open.map(|open| open.at_work.clone()).unwrap_or_default();
        let machine = open.and_then(|open| open.machine_id.clone().or(open.host_id.clone()));
        let requests = reads.ask(Requests { workspace: workspace.clone(), run: run.clone(), before: None });
        let turn = reads.ask(TurnAsked { workspace: workspace.clone(), run: run.clone() });
        let told = reads.ask(Told { workspace: workspace.clone(), run: run.clone() });
        let reads = reads.clone();
        let workers = async move {
            if at_work.is_empty() {
                return Ok(Vec::new());
            }
            // Its PC says who works; one that does not answer: what the server keeps of them.
            let from_pc = match machine {
                Some(machine) => reads.ask(Workers { workspace: workspace.clone(), machine, runs: at_work.clone() }).await.ok(),
                None => None,
            };
            let mut workers = match from_pc {
                Some(workers) => workers,
                None => reads.ask(Crew { workspace: workspace.clone(), run }).await?,
            };
            // One the server has at work and its PC left out: as its own page says it.
            let left_out = at_work.into_iter().filter(|run| !workers.iter().any(|worker| worker.run_id == *run)).take(LEFT_OUT);
            let left_out = left_out.map(|run| reads.ask(RunWhole { workspace: workspace.clone(), run, from: 0, limit: 1 })).collect::<Vec<_>>();
            workers.extend(futures_util::future::join_all(left_out).await.into_iter().flatten().map(|run| run.worker()));
            Ok(workers)
        };
        [requests.map(Heard::Requests).boxed_local(), turn.map(Heard::Turn).boxed_local(), workers.map(Heard::Workers).boxed_local(), told.map(Heard::Told).boxed_local()]
    }

    /// `kept`: from an earlier time, so nothing kept is no failure.
    fn hears(&mut self, heard: Heard, kept: bool, cx: &mut Context<Self>) {
        let beside = &mut self.beside;
        match heard {
            Heard::Requests(Ok(page)) => {
                (beside.known_asked, beside.unread) = (true, None);
                beside.asks(page);
                let task = beside.asked.last().map(|asked| asked.words.clone());
                if let Some(lead) = beside.workers.first_mut().filter(|worker| worker.role.as_deref() == Some(LEAD)) {
                    lead.task = task;
                }
            }
            Heard::Turn(Ok(turn)) => beside.turn = Some(turn),
            Heard::Told(Ok(page)) => {
                let told: Vec<Waiting> = page.items.into_iter().rev().collect();
                if beside.told == told {
                    return;
                }
                beside.told = told;
                self.rows_changed(false);
            }
            Heard::Workers(Ok(workers)) => self.at_work(workers),
            Heard::Requests(Err(error)) | Heard::Workers(Err(error)) if !kept => beside.unread = Some(error),
            _ => return,
        }
        // What goes on has its rows at the conversation's end and over its work.
        self.rows_changed(false);
        self.keep_time(cx);
        cx.notify();
    }

    fn at_work(&mut self, mut workers: Vec<Worker>) {
        self.beside.known = true;
        workers.retain(|worker| worker.stands().is_some_and(|state| !state.ended()));
        // The agent he talks to first, then the others in the order they began.
        let open = self.state.page().cloned();
        let leads = |worker: &Worker| open.as_ref().is_some_and(|open| open.is(&worker.run_id));
        let going = open.as_ref().is_some_and(|open| !self.state.state_of(open, Utc::now()).ended());
        workers.retain(|worker| !leads(worker));
        workers.sort_by(|one, other| one.started_at.unwrap_or(0.0).total_cmp(&other.started_at.unwrap_or(0.0)).then_with(|| one.run_id.cmp(&other.run_id)));
        if let Some(open) = open.filter(|_| going) {
            workers.insert(0, Worker { run_id: open.open_as().to_owned(), name: String::new(), role: Some(LEAD.into()), task: self.beside.asked.last().map(|asked| asked.words.clone()), state: Some(RunState::Working), status: None, started_at: None, last_at: Some(open.moved_at().timestamp() as f64), label: None, uses: None });
        }
        self.beside.workers = workers;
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
                    Ok(page) => view.beside.asked_earlier(page, Beside::start(Some(&before))),
                    // Asked again at his next press.
                    Err(_) => view.beside.earlier = Some(before),
                }
                cx.notify();
            });
        })
        .detach();
    }

    /// The conversation at what he asked at `at`: its line, or the first one read when it is older.
    pub(crate) fn to_request(&mut self, at: f64, cx: &mut Context<Self>) {
        self.read = None;
        let line = self.state.lines.iter().position(|line| line.kind == ItemKind::Sent && line.at >= at - 1.0);
        let older = self.state.lines.first().is_some_and(|first| first.at > at + 1.0);
        let row = line.filter(|_| !older).and_then(|line| self.rows_shown.iter().rposition(|row| row.lines().contains(&line))).unwrap_or(0);
        self.lines.pause_following_tail();
        self.lines.scroll_to(ListOffset { item_ix: row, offset_in_item: px(0.0) });
        cx.notify();
    }

    /// A news where it was told: its kind, what it says and the files it comes with; pressed, it opens whole.
    pub(crate) fn news(&self, key: usize, cx: &mut Context<Self>) -> AnyElement {
        const NAMED: usize = 2;
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let Some(news) = self.beside.told.iter().find(|news| key_of(&news.id) == key).cloned() else { return Empty.into_any_element() };
        let (left, right) = self.column();
        let names = news.files.iter().take(NAMED).map(|file| file.name.clone()).collect::<Vec<_>>().join(", ");
        let more = news.files.len().saturating_sub(NAMED);
        let files = news.files.first().map(|first| {
            let more = (more > 0).then(|| div().flex_none().text_color(colour.text_weak).child(fill(language.and_more(), more)));
            div().w_full().pl(size.s24).flex().items_center().gap(size.s8).text_size(size.caption).child(self.icon(crate::reader::icon(&first.name), 16.0, colour.text_weak)).child(div().min_w_0().truncate().child(names)).children(more)
        });
        let head = div()
            .w_full()
            .flex()
            .items_center()
            .gap(size.s8)
            .child(self.icon(crate::waits::sign(&news), 16.0, colour.primary_text))
            .child(div().flex_none().text_size(size.caption).font_weight(FontWeight::SEMIBOLD).text_color(colour.primary_text).child(crate::opened::kind(&news, language)))
            .child(div().flex_1().min_w_0().truncate().text_color(colour.text_strong).when(!news.read, |title| title.font_weight(FontWeight::SEMIBOLD)).child(news.told_line()))
            .child(self.icon(IconName::ChevronRight, 16.0, colour.text_weak));
        let line = div().id(("told", key)).w_full().px(size.s12).py(size.s8).flex().flex_col().gap(size.s4).rounded(size.radius_control).border_1().border_color(colour.border).bg(colour.panel).hover(move |style| style.bg(colour.hover));
        let line = line.child(head).children(files).on_press(cx.listener(move |view, _: &ClickEvent, window, cx| view.led(&Leads::To(Press::Read(Box::new(news.clone())), String::new()), window, cx)));
        div().w_full().pl(left).pr(right).py(size.s4).child(line).into_any_element()
    }

    /// The project what is open belongs to.
    pub(crate) fn its_project(&self, open: Option<&Conversation>, cx: &App) -> Option<Named> {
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
    pub(crate) fn page(&mut self, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let open = self.state.page().cloned();
        let project = self.its_project(open.as_ref(), cx);
        let head = self.page_head(open.as_ref(), project.as_ref(), cx);
        let side = self.side;
        let id = project.as_ref().map(|project| project.id.clone());
        let left = (side > px(0.0)).then(|| div().flex_none().w(side).h_full().pl(size.s24).child(div().w(side - size.s16).h_full().child(self.waits_side(id.as_deref(), open.as_ref(), cx))));
        let right = (side > px(0.0)).then(|| div().flex_none().relative().left(-size.s16).w(side).h_full().pr(size.s16).child(self.asked_side(cx)));
        let middle = match (&self.read, &open, project) {
            (Some(read), ..) => read.clone().into_any_element(),
            (None, Some(_), _) => self.talk(cx),
            (None, None, Some(project)) => self.starting(&project.name, cx),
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

    /// The agent whose work is open within a conversation's page.
    pub(crate) fn agent(&self) -> Option<&Conversation> {
        self.state.under.as_ref().and_then(|_| self.state.selected_conversation())
    }

    /// The work of an agent of the open conversation, within its page.
    pub(crate) fn open_agent(&mut self, run: String, name: String, cx: &mut Context<Self>) {
        self.read = None;
        let opened = self.state.visit_agent(run, name);
        self.receive(opened, cx);
    }

    /// What is open is no row of his list: the server says whose it is, and where an agent's work stands, until it ended.
    pub(crate) fn place_open(&mut self, cx: &mut Context<Self>) {
        (self.placing, self.agent_run) = (None, None);
        let (Some(reads), Some(run)) = (self.reads.clone(), self.state.selected.clone()) else { return };
        if self.state.conversations.iter().any(|row| row.is(&run)) {
            return;
        }
        let asked = run.clone();
        let asks = move |reads: &HisReads| {
            let (workspace, run) = (reads.workspace().to_owned(), asked.clone());
            let whose = reads.ask(Whose { workspace: workspace.clone(), run: run.clone() });
            futures_util::future::join(whose, reads.ask(RunWhole { workspace, run, from: 0, limit: 1 }))
        };
        if let Some((Ok(whose), Ok(whole))) = asks(&reads.kept()).now_or_never() {
            self.state.placed(&run, whose, Some(whole.row()));
            self.agent_run = Some(whole);
        }
        self.placing = Some(cx.spawn(async move |view, cx| loop {
            let (whose, whole) = asks(&reads).await;
            let ended = view.update(cx, |view, cx| {
                let row = whole.as_ref().ok().map(|whole| whole.row());
                view.agent_run = whole.ok().or_else(|| view.agent_run.take());
                let ended = row.as_ref().is_some_and(|row| row.state.ended());
                if let Ok(whose) = whose {
                    let own = whose.is(&run);
                    let page = view.state.page().map(|page| page.run_id.clone());
                    view.state.placed(&run, whose, row);
                    // The page is another conversation's: what stands beside it is that one's.
                    if page != view.state.page().map(|page| page.run_id.clone()) {
                        view.read_beside(false, cx);
                    }
                    view.rows_changed(false);
                    cx.notify();
                    return own || ended;
                }
                ended
            });
            if !matches!(ended, Ok(false)) {
                return;
            }
            cx.background_executor().timer(EVERY).await;
        }));
    }

    /// Over an agent's work: the way back to the conversation it is part of, who it is, what it was asked and where it stands.
    fn agent_head(&self, cx: &mut Context<Self>) -> Option<AnyElement> {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let agent = self.agent()?;
        let page = self.state.page()?.open_as().to_owned();
        let state = Some(self.state.state_of(agent, Utc::now())).filter(|state| *state != RunState::Other);
        let (left, right) = self.column();
        let role = self.agent_run.as_ref().and_then(|run| run.role.clone());
        let back = self.link("to-conversation", language.lead()).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| view.receive(galaius_ui_core::state::Event::Selected(page.clone()), cx)));
        let task = agent.last.lines().next().unwrap_or_default().to_owned();
        Some(
            div()
                .flex_none()
                .pl(left)
                .pr(right)
                .pb(size.s8)
                .flex()
                .items_center()
                .gap(size.s12)
                .child(div().flex_none().flex().items_center().gap(size.s4).child(self.icon(IconName::ArrowLeft, 16.0, colour.primary_text)).child(back))
                .child(self.role_face(role.as_deref().unwrap_or(&agent.title), &agent.title, 24.0))
                .child(div().flex_none().font_weight(FontWeight::BOLD).text_color(colour.text_strong).child(agent.title.clone()))
                .child(div().flex_1().min_w_0().truncate().text_color(colour.text).child(task))
                .children(state.map(|state| div().flex_none().flex().items_center().gap(size.s4).text_size(size.small).text_color(colour.text).child(div().size(px(8.0)).rounded_full().bg(self.state_colour(state))).child(state_words(state, language))))
                .into_any_element(),
        )
    }

    /// The conversation's lines and the box under them.
    fn talk(&mut self, cx: &mut Context<Self>) -> AnyElement {
        if self.lines.is_following_tail() {
            self.unseen = 0;
        }
        let pane = f32::from(self.pane_width);
        self.shown_room(pane);
        div()
            .relative()
            .flex_1()
            .min_h_0()
            .w_full()
            .flex()
            .flex_col()
            .children(self.agent_head(cx))
            .child(Pane::cached(&self.stream_pane, StyleRefinement::default().flex_1().w_full().min_h_0()))
            .children(self.pending_bubble())
            .children(self.open_question(cx))
            .child(self.composer_bar(cx))
            .into_any_element()
    }

    /// The other pages of project `id`: each its name for a test, its icon, its word and its address.
    fn pages(&self, id: &str) -> [(&'static str, IconName, &'static str, String); 4] {
        let language = self.language;
        let page = |rest: &str| format!("#chat?project={}&{rest}", encode(id));
        [
            ("meeting", IconName::Users, language.meeting(), page("meet=1")),
            ("files", IconName::Folder, language.files(), page("files=")),
            ("team", IconName::ContactRound, language.team(), page("team=1")),
            ("settings", IconName::Settings, language.settings(), page("settings=1")),
        ]
    }

    /// On a phone, over the box he writes in: the way back, what waits on him, and the project's other pages.
    pub(crate) fn phone_keys(&self, project: Option<&Named>, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let waits = self.waiting.read(cx).waiting() > 0;
        let tile = |key: Stateful<Div>| key.bg(colour.panel).border_1().border_color(colour.border_weak);
        let pages = project.map(|project| self.pages(&project.id)).into_iter().flatten().map(|(id, icon, words, page)| self.glyph(id, icon, if on_web(&page) { language.on_the_web() } else { words }).on_press(cx.listener(move |view, _: &ClickEvent, window, cx| view.go_to(&page, window, cx))));
        let pages: Vec<_> = pages.collect();
        div()
            .flex_none()
            .w_full()
            .flex()
            .items_center()
            .gap(size.s8)
            .child(tile(self.glyph("back", IconName::ArrowLeft, language.back())).on_press(cx.listener(|view, _: &ClickEvent, _, cx| view.back(cx))))
            .child(
                tile(div().id("for-you").h(px(36.0)).px(size.s8).flex().items_center().gap(size.s4).rounded(size.radius_control))
                    .text_size(size.body)
                    .font_weight(FontWeight::MEDIUM)
                    .text_color(colour.text_strong)
                    .child(self.icon(IconName::Inbox, 16.0, colour.text_strong))
                    .child(language.for_you())
                    .when(waits, |key| key.child(div().size(px(8.0)).rounded_full().bg(colour.warning_strong)))
                    .on_press(cx.listener(|view, _: &ClickEvent, _, cx| view.show(crate::view::Screen::Home, cx))),
            )
            .child(div().flex_1())
            .children(pages)
    }

    /// The line atop: the way back, whose conversation it is, its other pages, and what is happening in it.
    fn page_head(&self, open: Option<&Conversation>, project: Option<&Named>, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let state = open.map(|open| self.state.state_of(open, Utc::now()));
        let name = project.map(|project| project.name.clone()).or_else(|| open.map(|open| open.title.clone())).unwrap_or_default();
        // A conversation's own name is its ask's first words: the whole ask on hover.
        let asked = open.and_then(|open| Some(open).filter(|_| self.state.under.is_none()).and_then(|open| whole_ask(&open.title, &self.state.lines)).or_else(|| project.map(|_| open.title.clone())));
        let tile = project.map(|project| self.tile(self.letters(&project.id, cx), self.project(&project.id, cx).and_then(|project| project.colour).as_deref(), 24.0));
        let waits = self.waiting.read(cx).rows().iter().filter(|item| item.waits() && item.project.as_ref().map(|named| &named.id) == project.map(|project| &project.id)).filter(|item| project.is_some() || open.is_some_and(|open| item.anchor.as_ref().is_some_and(|anchor| open.is(&anchor.run)))).cloned().collect::<Vec<_>>();
        let working = if self.beside.known { self.beside.workers.len() } else { open.map_or(0, |open| open.at_work.len()) };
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
        let words = |many: usize| match self.tally() {
            tally if !self.phone && !tally.is_empty() => tally,
            _ if self.phone => fill(language.so_many_working(), many),
            _ => language.counted(many, language.one_at_work(), language.many_at_work()),
        };
        div()
            .flex_none()
            .w_full()
            .h(if self.phone { px(52.0) } else { size.head })
            .px(px(10.0))
            .flex()
            .items_center()
            .gap(size.s4)
            .when(!self.phone, |head| head.child(self.glyph("back", IconName::ArrowLeft, language.back()).on_press(cx.listener(|view, _: &ClickEvent, _, cx| view.back(cx)))))
            .child(
                div()
                    .id("name")
                    .min_w_0()
                    .px(size.s4)
                    .flex()
                    .items_center()
                    .gap(size.s12)
                    .children(tile.filter(|_| !self.phone))
                    .child(div().min_w_0().truncate().text_color(colour.text_strong).map(|words| if self.phone { words.text_size(size.heading).line_height(size.heading_line).font_family(self.theme.heading_font.clone()) } else { words.text_size(size.body).line_height(size.body_line).font_weight(FontWeight::SEMIBOLD) }).child(name))
                    .when_some(asked, |title, asked| title.tooltip(move |_, cx| cx.new(|_| Words(asked.clone(), px(0.0))).into())),
            )
            .when_some(project.filter(|_| !self.phone), |head, project| {
                let [led @ .., (settings, icon, words, page)] = self.pages(&project.id);
                head.children(led.map(|(id, icon, words, page)| {
                    let mark = if id == "team" { self.seats().into_any_element() } else { self.icon(icon, 20.0, colour.text_strong).into_any_element() };
                    div().id(id).flex_none().h(px(36.0)).px(size.s8).flex().items_center().gap(size.s8).rounded(size.radius_control).hover(move |style| style.bg(colour.strong)).font_weight(FontWeight::BOLD).text_color(colour.text_strong).child(mark).child(words).when(on_web(&page), |key| key.child(self.icon(IconName::ExternalLink, 12.0, colour.text_weak)).tooltip(move |_, cx| cx.new(|_| Words(language.on_the_web().into(), px(0.0))).into())).on_press(cx.listener(
                        move |view, _: &ClickEvent, window, cx| view.go_to(&page, window, cx),
                    ))
                }))
                .child(self.glyph("share", IconName::UserPlus, language.share()).on_press(cx.listener({
                    let page = page.clone();
                    move |view, _: &ClickEvent, window, cx| view.go_to(&page, window, cx)
                })))
                .child(self.glyph(settings, icon, words).on_press(cx.listener(move |view, _: &ClickEvent, window, cx| view.go_to(&page, window, cx))))
            })
            .child(if self.phone { div().flex_1() } else { div().w(size.s16).flex_none() })
            .children(first.filter(|_| waits > 0).map(|first| {
                chip("waits", colour.primary, language.counted(waits, language.one_waits(), language.many_wait())).hover(move |style| style.bg(colour.hover)).on_press(cx.listener(move |view, _: &ClickEvent, window, cx| {
                    view.lead(crate::board::Press::Read(Box::new(first.clone())), String::new(), window, cx);
                }))
            }))
            .when(working > 0, |head| head.child(chip("at-work", colour.primary, words(working))))
            .children(stands.map(|(tint, words)| chip("stands", tint, words)))
            .children(open.map(|open| self.details_key(open, project, cx)))
            .when(cut, |head| head.child(chip("live", live_tint, live).when_some(why, |chip, why| chip.tooltip(move |_, cx| cx.new(|_| Words(why.clone(), px(0.0))).into()))))
            .children(open.filter(|open| !self.phone && !open.read_only).map(|open| div().flex_1().flex().justify_end().child(self.delete_key(open, cx))))
    }

    /// The face of an agent of `role`: its role's picture, else its letters.
    pub(crate) fn role_face(&self, role: &str, name: &str, edge: f32) -> Div {
        let role = self.roles.get(role).map_or(role, String::as_str);
        let Some(picture) = self.worn.role(role) else {
            return self.face(role, roster::letters([(role, name)]).into_values().next().unwrap_or_default(), edge);
        };
        self.face(role, "", edge).child(img(picture).flex_none().size(px((edge * 0.62).round())))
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
                // The last one asked is the one on screen.
                let shown = at + 1 == beside.asked.len();
                let (icon, tint) = match request.state.as_deref() {
                    Some("answered") => (IconName::Check, colour.text_weak),
                    Some("working") => (IconName::RefreshCw, colour.text_weak),
                    Some("not_sent") => (IconName::TriangleAlert, colour.warning),
                    _ => (IconName::Minus, colour.text_weak),
                };
                let moment = request.entry.at;
                let whole = request.words.clone();
                div()
                    .id(("asked", at))
                    .h(px(28.0))
                    .flex_none()
                    .flex()
                    .items_center()
                    .gap(size.s4)
                    .text_color(if shown { colour.primary_text } else { colour.text })
                    .hover(|style| style.underline())
                    .tooltip(move |_, cx| cx.new(|_| Words(whole.clone(), px(0.0))).into())
                    .on_press(cx.listener(move |view, _: &ClickEvent, _, cx| view.to_request(moment, cx)))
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
                let role = worker.role.as_deref().unwrap_or(&worker.name);
                let name = if role == LEAD { language.lead().to_owned() } else { worker.called() };
                let task = worker.does().lines().next().unwrap_or_default().to_owned();
                let moved = worker.last_at.and_then(|at| DateTime::<Utc>::from_timestamp(at as i64, 0)).map(|at| since(at, now, language)).unwrap_or_default();
                let opened = name.clone();
                div()
                    .id(("worker", at))
                    .h(px(67.0))
                    .flex_none()
                    .flex()
                    .gap(size.s4)
                    .hover(|style| style.underline())
                    .on_press(cx.listener(move |view, _: &ClickEvent, _, cx| view.open_agent(run.clone(), opened.clone(), cx)))
                    .child(self.ringed(self.role_face(role, &name, 20.0), 30.0, worker.stands()).mr(px(-2.0)))
                    .child(
                        div()
                            .flex_1()
                            .min_w_0()
                            .child(div().flex().gap(size.s8).child(div().flex_1().min_w_0().truncate().font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(name)).child(div().flex_none().text_size(size.caption).text_color(colour.text_weak).child(moved)))
                            .child(div().truncate().text_color(colour.text).child(task)),
                    )
            })
            .collect();
        let (many, waiting) = (beside.workers.len(), beside.waiting());
        let count = (many > 0).then(|| if waiting > 0 { format!("{many} · {}", fill(language.in_wait(), waiting)) } else { many.to_string() });
        let (known_asked, known, failed) = (beside.known_asked, beside.known, beside.unread.is_some());
        let unread = beside.unread.as_ref().map(|error| fill(language.not_updated(), error_words(error, false, language)));
        let unread = unread.map(|why| self.unread("side-unread", why, language, cx.listener(|view, _: &ClickEvent, _, cx| {
            view.read_beside(true, cx);
            cx.notify();
        })));
        div()
            .id("side-asked")
            .size_full()
            .overflow_y_scroll()
            .flex()
            .flex_col()
            .child(self.side_title(language.your_requests(), None).pb(size.s4))
            .children(unread)
            .when(!known_asked && !failed, |side| side.child(div().w_full().h(px(76.0)).overflow_hidden().child(self.places(32.0))))
            .when(known_asked && asked.is_empty(), |side| side.child(div().text_color(colour.text_weak).child(language.nothing_requested())))
            .children(asked)
            .when(beside.earlier.is_some(), |side| side.child(div().flex().pl(px(20.0)).pt(size.s4).child(self.link("earlier", language.earlier()).on_press(cx.listener(|view, _: &ClickEvent, _, cx| view.read_earlier(cx))))))
            .child(self.side_title(language.at_work(), count).pt(size.s16).pb(size.s8))
            .when(!known && !failed, |side| side.child(div().w_full().h(px(76.0)).overflow_hidden().child(self.places(32.0))))
            .when(known && many == 0, |side| side.child(div().text_color(colour.text_weak).child(language.nobody())))
            .children(workers)
            .when(many > shown, |side| {
                side.child(div().flex().pl(px(32.0)).child(self.link("more-workers", fill(language.more(), many - shown)).on_press(cx.listener(|view, _: &ClickEvent, _, cx| {
                    view.beside.every_worker = true;
                    cx.notify();
                }))))
            })
    }

}

#[cfg(test)]
mod tests {
    use super::Beside;
    use galaius_ui_core::api::{Entry, Request, RequestPage};

    /// A page as it is read: the newest first, at times that changed since the last read.
    fn page(places: std::ops::Range<usize>, read: f64) -> RequestPage {
        let next = (places.start > 0).then(|| places.start.to_string());
        RequestPage { items: places.rev().map(|at| Request { words: at.to_string(), state: None, entry: Entry { run: "run".into(), at: at as f64 + read } }).collect(), next }
    }

    fn shown(beside: &Beside) -> Vec<usize> {
        beside.asked.iter().map(|request| request.words.parse().unwrap()).collect()
    }

    #[test]
    fn each_request_stands_once_the_newest_last_however_often_they_are_read() {
        let mut beside = Beside::default();
        beside.asks(page(5..9, 0.0));
        beside.asks(page(5..9, 0.7));
        assert_eq!(shown(&beside), [5, 6, 7, 8]);
        beside.asked_earlier(page(2..5, 0.0), 5);
        beside.asks(page(6..10, 1.4));
        beside.asks(page(7..11, 2.1));
        assert_eq!((shown(&beside), beside.earlier.as_deref()), ((2..11).collect(), Some("2")));
        beside.asks(page(20..24, 0.0));
        assert_eq!((shown(&beside), beside.earlier.as_deref()), (vec![20, 21, 22, 23], Some("20")));
        beside.asks(page(0..0, 0.0));
        assert!(shown(&beside).is_empty() && beside.earlier.is_none());
    }
}
