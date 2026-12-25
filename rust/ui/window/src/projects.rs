//! His projects beside what is open: one line each, the conversations of none, and what his search finds.

use chrono::{DateTime, Utc};
use galaius_ui_core::api::{Conversation, RunState, BY_AGENTS};
use galaius_ui_core::lists::{Listed as _, Named, Project};
use galaius_ui_core::roster;
use galaius_ui_core::state::Effect;
use gpui_kit::assets::IconName;
use gpui_kit::component::input::Input;
use gpui_kit::component::scroll::Scrollbar;
use gpui_kit::component::Sizable as _;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::kit::{Drawn, Pressed as _};
use crate::places::NEW;
use crate::ring;
use crate::tour::Spot;
use crate::view::{ago, error_words, stands, Galaius, Words, LATE, PAGE_AHEAD};
use crate::words::{fill, Words as _};

/// A line's height.
pub(crate) const LINE: f32 = 60.0;

impl Galaius {
    /// The projects as the server lists them, else none.
    pub(crate) fn project(&self, id: &str, cx: &App) -> Option<Project> {
        self.projects.read(cx).rows().iter().find(|project| project.id == id).cloned()
    }

    /// The letters of each project's tile.
    pub(crate) fn letters(&self, id: &str, cx: &App) -> String {
        let rows = self.projects.read(cx).rows();
        roster::letters(rows.iter().map(|project| (project.id.as_str(), project.name.as_str()))).remove(id).unwrap_or_default()
    }

    /// The list beside what is open: his projects, else every conversation, or the ones his search finds.
    pub(crate) fn list(&mut self, window: &mut Window, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let searching = !self.query.trim().is_empty();
        let every = self.every || searching;
        // His agents' alone: said on a chip in the search, whose press puts it away.
        let only = |cx: &mut Context<Self>| {
            self.every.then(|| {
                div()
                    .id("only-agents")
                    .flex_none()
                    .h(px(26.0))
                    .pl(size.s8)
                    .pr(size.s4)
                    .flex()
                    .items_center()
                    .gap(size.s4)
                    .rounded_full()
                    .bg(colour.primary_ground)
                    .border_1()
                    .border_color(colour.primary_border)
                    .text_size(size.caption)
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(colour.primary_text)
                    .child(language.by_agents())
                    .child(self.icon(IconName::X, 14.0, colour.primary_text))
                    .tooltip(move |_, cx| cx.new(|_| Words(language.all_projects().into(), px(0.0))).into())
                    .on_press(cx.listener(|view, _: &ClickEvent, _, cx| view.whose(false, cx)))
            })
        };
        let error = self.state.list_error.as_ref().or(self.projects.read(cx).error()).map(|error| fill(language.not_updated(), error_words(error, false, language)));
        let by_name = self.by_name;
        let find = |cx: &mut Context<Self>| self.glyph("find", IconName::Search, language.search()).on_press(cx.listener(|view, _: &ClickEvent, window, cx| view.find(window, cx)));
        let order = |cx: &mut Context<Self>| {
            self.glyph("order", IconName::ArrowDownUp, if by_name { language.by_activity() } else { language.by_name() }).on_press(cx.listener(|view, _: &ClickEvent, _, cx| {
                view.by_name = !view.by_name;
                view.list_changed(cx);
            }))
        };
        let bins = |cx: &mut Context<Self>| {
            let (icon, words) = if self.clearing { (IconName::X, language.bins_away()) } else { (IconName::Trash, language.bins()) };
            self.glyph("bins", icon, words).when(self.clearing, |key| key.rounded_full().bg(colour.primary_ground)).on_press(cx.listener(|view, _: &ClickEvent, _, cx| {
                view.clearing = !view.clearing;
                view.list_changed(cx);
                cx.notify();
            }))
        };
        // A phone's list has no line for them: a key of its head.
        let started = |cx: &mut Context<Self>| {
            div()
                .id("started")
                .flex_none()
                .h(px(44.0))
                .px(size.s4)
                .flex()
                .flex_col()
                .items_center()
                .justify_center()
                .text_size(size.caption)
                .line_height(size.caption_line)
                .font_weight(FontWeight::SEMIBOLD)
                .text_color(colour.text_strong)
                .child(self.icon(IconName::Bot, 18.0, colour.text_strong))
                .child(language.started_by_agents())
                .on_press(cx.listener(|view, _: &ClickEvent, _, cx| view.whose(true, cx)))
        };
        let guide = |cx: &mut Context<Self>| {
            let key = self.glyph_of("guide", IconName::CircleQuestionMark, 16.0, colour.text_weak, language.what_is_this()).size(px(24.0)).on_press(cx.listener(|view, _: &ClickEvent, _, cx| {
                view.guiding = !view.guiding;
                cx.notify();
            }));
            div().relative().flex_none().child(key).children(self.guiding.then(|| self.guide(cx)))
        };
        div()
            .size_full()
            .flex()
            .flex_col()
            .bg(colour.panel)
            .when(!self.phone, |list| list.border_r_1().border_color(colour.border_weak))
            .child(
                div()
                    .flex_none()
                    .h(if self.phone { px(48.0) } else { px(56.0) })
                    .pl(if self.phone { size.s12 } else { size.s16 })
                    .pr(size.s8)
                    .flex()
                    .items_center()
                    .gap(size.s4)
                    .child(div().min_w_0().truncate().text_color(colour.text_strong).map(|name| if self.phone { name.text_size(size.heading).line_height(size.heading_line).font_family(self.theme.heading_font.clone()) } else { name.flex_1().text_size(size.body).font_weight(FontWeight::SEMIBOLD) }).child(language.all_projects()))
                    .children(self.late(cx).then(|| self.updating("list-updating", language)))
                    .child(self.glyph("new", IconName::Plus, language.new_project()).on_press(cx.listener(|view, _: &ClickEvent, window, cx| view.go_to(NEW, window, cx))))
                    // A phone's head holds its keys too.
                    .when(self.phone, |head| head.child(div().flex_1()).when(!self.every, |head| head.child(started(cx))).child(find(cx)).child(if self.every { bins(cx) } else { order(cx) })),
            )
            .when(self.phone && (self.finding || every), |list| list.child(div().flex_none().px(size.s12).pb(size.s8).flex().items_center().gap(size.s4).children(only(cx)).child(self.emptied(Input::new(&self.search).large(), &self.search, language, cx))))
            .when(!self.phone, |list| list.child(
                div()
                    .flex_none()
                    .h(px(52.0))
                    .px(size.s8)
                    .flex()
                    .items_center()
                    .gap(size.s4)
                    .children(only(cx))
                    .child(if self.finding || every {
                        div().flex_1().min_w_0().pl(size.s4).child(self.emptied(Input::new(&self.search).large(), &self.search, language, cx)).into_any_element()
                    } else {
                        div().flex_1().pl(px(40.0)).flex().child(div().relative().child(find(cx)).child(self.spots.at(Spot::Search))).into_any_element()
                    })
                    .when(!self.every, |keys| keys.child(order(cx)))
                    .child(bins(cx))
                    .child(guide(cx)),
            ))
            // A failed read is said on this one line: the rows keep their place.
            .children(error.map(|words| {
                self.unread("list-error", words, language, cx.listener(|view, _: &ClickEvent, _, cx| view.ask_again(cx))).flex_none().px(size.s16).pb(size.s8).text_size(size.caption)
            }))
            .child(if every { self.conversations(window, cx) } else { self.project_lines(cx) })
            .into_any_element()
    }

    /// What he sees of his lists is still what was kept of them, and that lasts.
    pub(crate) fn late(&self, cx: &App) -> bool {
        let kept = self.listed_after.is_none() && self.state.list_error.is_none() && !self.state.conversations.is_empty();
        let feeds = [(self.projects.read(cx).aged(), self.projects.read(cx).error()), (self.waiting.read(cx).aged(), self.waiting.read(cx).error())];
        self.reads.is_some() && self.opened.elapsed() > LATE && (kept || feeds.iter().any(|(aged, error)| *aged && error.is_none()))
    }

    /// His lists read again, at his press.
    pub(crate) fn ask_again(&mut self, cx: &mut Context<Self>) {
        self.state.list_error = None;
        self.run(Effect::List { follow: None }, cx);
        self.follow(cx);
        self.list_changed(cx);
        cx.notify();
    }

    /// What this page is for.
    fn guide(&self, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let close = |view: &mut Self, cx: &mut Context<Self>| {
            view.guiding = false;
            cx.notify();
        };
        let card = div()
            .id("guide-card")
            .occlude()
            .w(px(if self.phone { 320.0 } else { 382.0 }))
            .p(size.s16)
            .flex()
            .flex_col()
            .gap(size.s8)
            .rounded(size.radius_container)
            .bg(colour.panel)
            .border_1()
            .border_color(colour.border)
            .shadow_lg()
            .child(div().text_size(size.heading).line_height(size.heading_line).text_color(colour.text_strong).child(language.chat()))
            .child(div().text_color(colour.text).child(language.about_chat()))
            .child(
                div()
                    .flex()
                    .gap(size.s8)
                    .child(self.button("guide-tour", language.show_around(), true).h(px(36.0)).on_press(cx.listener(|view, _: &ClickEvent, _, cx| view.show_around(cx))))
                    .child(self.button("guide-close", language.close_it(), false).h(px(36.0)).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| close(view, cx)))),
            )
            .on_mouse_down_out(cx.listener(move |view, _: &MouseDownEvent, _, cx| close(view, cx)));
        // Beside the list, over what is open; a phone has no beside.
        let at = div().absolute().top(px(-4.0));
        if self.phone { at.top(px(32.0)).right_0() } else { at.left(px(36.0)) }.child(deferred(card).with_priority(2)).into_any_element()
    }

    /// The search's field shown and ready, or gone when it holds nothing.
    pub(crate) fn find(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.finding = !self.finding || !self.query.is_empty();
        if self.finding {
            self.search.update(cx, |search, cx| search.focus(window, cx));
        }
        self.list_changed(cx);
    }

    /// The list of what his agents started, or his projects again.
    pub(crate) fn whose(&mut self, agents: bool, cx: &mut Context<Self>) {
        self.every = agents;
        self.seek(cx);
    }

    /// The rows of the search's words, among his agents' while their list is shown.
    pub(crate) fn seek(&mut self, cx: &mut Context<Self>) {
        let words = if self.every { format!("{BY_AGENTS} {}", self.query) } else { self.query.clone() };
        let effect = self.state.search(words.trim());
        self.run(effect, cx);
        self.list_changed(cx);
        cx.notify();
    }

    fn project_lines(&mut self, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let now = Utc::now();
        let (projects, waiting) = (self.projects.read(cx).rows().to_vec(), self.waiting.read(cx).rows().to_vec());
        if !self.projects.read(cx).known() {
            // Failed: said over them, never drawn as on its way.
            return if self.projects.read(cx).error().is_some() { div().flex_1().into_any_element() } else { self.places(LINE).into_any_element() };
        }
        let mut lines = roster::lines(&projects, &self.state.conversations, &waiting);
        if self.by_name {
            lines.sort_by_key(|line| line.project.name.to_lowercase());
        }
        let letters = roster::letters(projects.iter().map(|project| (project.id.as_str(), project.name.as_str())));
        let rows: Vec<_> = lines.iter().map(|line| self.project_line(line, letters.get(line.project.id.as_str()).cloned().unwrap_or_default(), now, cx)).collect();
        let loose: Vec<Conversation> = self.state.conversations.iter().filter(|row| row.projects.is_empty() && !row.by_agents).cloned().collect();
        let loose_waits = roster::waits(None, &waiting);
        let at_work = loose.iter().any(|row| self.state.state_of(row, now) == RunState::Working).then_some(RunState::Working);
        let folder = div().flex_none().size(px(24.0)).rounded_full().border_1().border_color(colour.border_strong).flex().items_center().justify_center().child(self.icon(IconName::Folder, 14.0, colour.text));
        let open = self.loose;
        let without = (!loose.is_empty() || loose_waits > 0).then(|| {
            self.line_box("loose", false)
                .mt(size.s8)
                .on_press(cx.listener(|view, _: &ClickEvent, _, cx| {
                    view.loose = !view.loose;
                    view.list_changed(cx);
                }))
                .child(div().flex_none().w(px(32.0)).flex().justify_center().child(self.ringed(folder, 34.0, at_work).mx(px(-1.0))))
                .child(self.line_words(language.without_project().into(), String::new().into_any_element(), if loose_waits > 0 { self.line_note(loose_waits, None, None) } else { Some(language.counted(loose.len(), language.one_conversation(), language.many_conversations()).into_any_element()) }))
                .child(self.icon(if open { IconName::ChevronDown } else { IconName::ChevronRight }, 16.0, colour.text_strong))
        });
        let tasks = self.state.total;
        let list = div()
            .id("projects")
            .flex_1()
            .min_h_0()
            .overflow_y_scroll()
            .track_scroll(&self.projects_at)
            .pb(size.s8)
            .children(rows)
            .children(without)
            .when(open, |list| list.children(loose.iter().enumerate().map(|(at, row)| self.row(at, row, now, false, cx).into_any_element()).collect::<Vec<_>>()))
            // Not counted yet: its line stands with « … », so its count moves nothing.
            .children((tasks != Some(0) && !self.phone).then(|| {
                let count = tasks.map_or("…".into(), |tasks| language.counted(tasks as usize, language.one_task(), language.many_tasks()));
                self.line_box("every", false)
                    .relative()
                    .child(self.spots.at(Spot::Agents))
                    .on_press(cx.listener(|view, _: &ClickEvent, _, cx| view.whose(true, cx)))
                    .mt(size.s4)
                    .pl(size.s16)
                    .gap(size.s8)
                    .text_color(colour.text_weak)
                    .child(self.icon(IconName::Bot, 14.0, colour.text_weak))
                    .child(div().min_w_0().child(div().truncate().line_height(px(18.0)).font_weight(FontWeight::MEDIUM).child(language.launched_by_agents())).child(div().text_size(size.caption).line_height(px(18.0)).child(count)))
            }));
        div().relative().flex_1().min_h_0().flex().flex_col().child(self.spots.at(Spot::Projects)).child(list).into_any_element()
    }

    /// The ground of a line of the list.
    fn line_box(&self, id: impl Into<ElementId>, lit: bool) -> Stateful<Div> {
        let (size, colour) = (self.theme.size, self.theme.colour);
        div().id(id).mx(size.s12).pl(size.s12).pr(size.s16).h(px(LINE)).flex().items_center().gap(size.s16).rounded(size.radius_control).when(lit, |line| line.bg(colour.primary_ground)).hover(move |style| style.bg(colour.hover))
    }

    /// A line's name, when it moved, and what stands under them.
    fn line_words(&self, name: SharedString, when: AnyElement, note: Option<AnyElement>) -> Div {
        let (size, colour) = (self.theme.size, self.theme.colour);
        div()
            .flex_1()
            .min_w_0()
            .flex()
            .flex_col()
            .gap(px(2.0))
            .child(div().flex().items_center().gap(size.s8).child(div().flex_1().min_w_0().truncate().font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(name)).child(div().flex_none().text_size(size.caption).text_color(colour.text_weak).child(when)))
            .children(note.map(|note| div().flex().items_center().text_size(size.caption).line_height(size.caption_line).text_color(colour.text_weak).child(note)))
    }

    /// What ends a line: when it moved, or its bin while he clears the list.
    fn line_end(&self, conversation: Option<&Conversation>, when: String, cx: &mut Context<Self>) -> AnyElement {
        let bin = conversation.filter(|row| !row.read_only && (self.clearing || self.deleting.contains_key(&row.run_id)));
        // As high as the date it stands for: no line moves.
        bin.map_or_else(|| when.into_any_element(), |row| div().h(self.theme.size.body_line).flex().items_center().child(self.delete_key(row, cx)).into_any_element())
    }

    /// Under a line's name: how much waits on him, where it works, else how it stands.
    fn line_note(&self, waits: usize, stands: Option<(RunState, &'static str)>, computer: Option<String>) -> Option<AnyElement> {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let working = stands.is_some_and(|(state, _)| state == RunState::Working);
        let words = match stands {
            Some((_, words)) if waits == 0 || working => Some(words),
            None if waits == 0 => Some(language.nothing_asked()),
            _ => None,
        };
        let note = div()
            .min_w_0()
            .flex()
            .items_center()
            .gap(size.s8)
            .when(waits > 0, |note| note.child(self.waits(waits, language)))
            .children(computer.filter(|_| working).map(|name| div().min_w_0().flex().items_center().gap(size.s4).child(self.icon(IconName::Monitor, 14.0, colour.text_weak)).child(div().min_w_0().truncate().child(name))))
            .children(words.map(|words| div().flex_none().child(words)));
        Some(note.into_any_element())
    }

    /// A tile, ringed by how its conversation stands.
    pub(crate) fn ringed(&self, tile: Div, edge: f32, state: Option<RunState>) -> Div {
        let colour = self.theme.colour;
        let held = |ring: Div| ring.flex().items_center().justify_center().child(tile);
        match state {
            Some(RunState::Working) => held(ring::working(edge, colour.primary)),
            Some(RunState::Waiting) => held(ring::waiting(edge, colour.warning)).child(div().absolute().top(px(-1.0)).right(px(-1.0)).size(px(12.0)).rounded_full().border_2().border_color(colour.panel).bg(colour.warning_strong)),
            _ => held(div().relative().flex_none().size(px(edge))),
        }
    }

    fn project_line(&self, line: &roster::Line, letters: String, now: DateTime<Utc>, cx: &mut Context<Self>) -> AnyElement {
        let state = line.main.map(|row| self.state.state_of(row, now));
        let moved = line.main.map(Conversation::moved_at).or(line.project.last_activity_at);
        // Its conversation is further down the list than what is read: its date alone.
        let unread = line.main.is_none() && moved.is_some();
        let note = if unread && line.waiting == 0 { None } else { self.line_note(line.waiting, line.main.zip(state).map(|(row, state)| (state, stands(row, state, self.language))), line.main.and_then(|row| row.machine_name.clone())) };
        let project = Named { id: line.project.id.clone(), name: line.project.name.clone() };
        self.line_box(SharedString::from(format!("project-{}", project.id)), false)
            .when(self.phone, |line| line.rounded_none().border_b_1().border_color(self.theme.colour.border_weak))
            .on_press(cx.listener(move |view, _: &ClickEvent, _, cx| view.enter(project.clone(), cx)))
            .child(div().flex_none().w(px(32.0)).flex().justify_center().child(self.ringed(self.tile(letters, line.project.colour.as_deref(), 24.0), 34.0, state).mx(px(-1.0))))
            .child(self.line_words(line.project.name.clone().into(), self.line_end(line.main, moved.map(|at| ago(at, now, self.language)).unwrap_or_default(), cx), note))
            .into_any_element()
    }

    /// One conversation of the list.
    pub(crate) fn conversation_line(&self, id: impl Into<ElementId>, conversation: &Conversation, now: DateTime<Utc>, focused: bool, cx: &mut Context<Self>) -> Stateful<Div> {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let selected = self.state.selected.as_deref() == Some(conversation.run_id.as_str());
        let state = self.state.state_of(conversation, now);
        let waits = self.waiting.read(cx).rows().iter().filter(|item| item.waits() && item.anchor.as_ref().is_some_and(|anchor| conversation.is(&anchor.run))).count();
        self.line_box(id, selected)
            .when(selected && focused, |row| row.border_2().border_color(colour.primary_border))
            .gap(size.s12)
            .child(self.dot(state))
            .child(self.line_words(conversation.title.clone().into(), self.line_end(Some(conversation), ago(conversation.moved_at(), now, self.language), cx), self.line_note(waits, Some((state, stands(conversation, state, self.language))), conversation.machine_name.clone())))
    }

    /// Every conversation of his, or the ones his search finds: read page by page as he scrolls.
    fn conversations(&mut self, window: &mut Window, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let (count, now) = (self.state.shown().len(), Utc::now());
        let searching = self.every || !self.query.trim().is_empty();
        let focused = self.focus.is_focused(window);
        div()
            .relative()
            .flex_1()
            .min_h_0()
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
                        let found = view.state.found.as_ref().filter(|found| found.query == view.state.query).map(|found| found.query.clone());
                        rows.iter()
                            .zip(range)
                            .map(|(row, index)| {
                                let drawn = div().w(view.sidebar_width - px(1.0)).child(view.row(index, row, now, focused, cx));
                                match &found {
                                    Some(query) => view.arriving(format!("found-{query}-{}", row.run_id), drawn),
                                    None => drawn.into_any_element(),
                                }
                            })
                            .collect::<Vec<_>>()
                    }),
                )
                .track_scroll(&self.rows)
                .size_full()
                .pb(size.s8),
            )
            .child(Scrollbar::vertical(&self.rows))
            // Nothing read yet: the rows' places, so the list never opens blank.
            .when(count == 0 && !searching && self.listed_after.is_none(), |pane| pane.child(self.places(LINE).absolute().top_0()))
            // The server is asked: said, never an empty list.
            .when(self.state.searching(), |pane| pane.child(div().absolute().top(size.s16).w_full().flex().justify_center().child(self.arriving("pill-search", self.pill(self.language.searching())))))
            .when(count == 0 && searching && self.state.found.is_some(), |pane| {
                pane.child(div().absolute().top(size.s16).w_full().px(size.s16).text_color(colour.text_weak).child(if self.query.trim().is_empty() { self.language.nothing_requested().to_owned() } else { fill(self.language.none_found(), self.query.trim()) }))
            })
            // The page under the read rows, on its way.
            .when(self.state.reading_more, |pane| pane.child(div().absolute().bottom(size.s8).w_full().flex().justify_center().child(self.arriving("pill-more", self.pill(self.language.loading_more())))))
            // While he points at the list, its rows stay where they are.
            .id("list-pane")
            .on_hover(cx.listener(|view, hovered: &bool, _, _| view.pointing = *hovered))
            .into_any_element()
    }
}
