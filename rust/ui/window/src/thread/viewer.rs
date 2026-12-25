//! A step opened over the page: its tool, what went in and what came back, and the steps of its work before and after it.

use std::ops::Range;
use std::time::Duration;

use galaius_ui_core::api::{ItemKind, LatestSteps, StepRead, StepText, WholeStep};
use galaius_ui_core::client::Error;
use galaius_ui_core::secrets::masked;
use galaius_ui_core::state::LINE_BASE;
use gpui_kit::assets::IconName;
use gpui_kit::component::scroll::Scrollbar;
use gpui_kit::component::text::{TextView, TextViewStyle};
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::aboard::session;
use crate::kinds::{self, steps_of};
use crate::kit::Drawn as _;
use crate::output::{placed, readable};
use crate::places::run_page;
use crate::shown::Row;
use crate::step::{self, Argument};
use crate::view::{error_words, Galaius};
use crate::words::{fill, Words as _};

/// The card at most, and how far it stands under the window's top.
const CARD: (f32, f32) = (896.0, 704.0);
const TOP: f32 = 56.0;
/// The steps read around the one opened, how often one at work is read again, and the lines drawn as one piece.
const NEAR: usize = 20;
const EVERY: Duration = Duration::from_secs(2);
const PIECE: usize = 60;

/// The step open over the page.
pub struct Viewer {
    /// Its line's key.
    key: usize,
    read: Read,
    /// What came back, in pieces of a few lines.
    pieces: Vec<String>,
    list: ListState,
    _reading: Task<()>,
}

enum Read {
    Going,
    Failed(Error),
    /// None: its record holds no such step.
    Done(Option<StepRead>),
}

/// Words cut in pieces of `PIECE` lines.
fn pieces(words: &str) -> Vec<String> {
    let lines: Vec<&str> = words.trim_end().lines().collect();
    lines.chunks(PIECE).map(|piece| piece.join("\n")).collect()
}

/// `words` as a block of code of no language, whatever fences they hold themselves.
fn verbatim(words: &str) -> String {
    format!("~~~~~~~~\n{words}\n~~~~~~~~")
}

impl Galaius {
    /// The steps of the work line `at` is in.
    fn beside_step(&self, at: usize) -> Vec<usize> {
        let work = self.rows_shown.iter().find_map(|row| match *row {
            Row::Work { first, end, .. } | Row::Plan { first, end, .. } if (first..end).contains(&at) => Some(first..end),
            _ => None,
        });
        let steps = |work: Range<usize>| work.filter(|line| self.state.lines[*line].kind == ItemKind::Step).collect();
        steps(work.unwrap_or(at..at + 1))
    }

    /// The step of line `at` over the page, read again while it is at work.
    pub(crate) fn open_step(&mut self, at: usize, cx: &mut Context<Self>) {
        let (Some(reads), Some(run), Some(line)) = (self.reads.clone(), self.state.selected.clone(), self.state.lines.get(at)) else { return };
        let (key, since, own) = (self.state.line_key(at), line.at, steps_of(&self.state.lines, at, at + 1).pop());
        let workspace = reads.workspace().to_owned();
        let reading = cx.spawn(async move |view, cx| loop {
            let near = reads.ask(LatestSteps { workspace: workspace.clone(), run: run.clone(), since, limit: NEAR }).await;
            let mut read = near.map(|near| placed(near).find(|(which, _)| Some(which) == own.as_ref()).map(|(_, step)| step));
            if let Ok(Some(step)) = &read {
                if [&step.input, &step.output].into_iter().flatten().any(|text| text.clipped) {
                    read = reads.ask(WholeStep { workspace: workspace.clone(), run: run.clone(), index: step.index }).await.map(Some);
                }
            }
            let going = matches!(&read, Ok(Some(step)) if step.ok.is_none());
            let told = view.update(cx, |view, cx| {
                let Some(viewer) = view.viewer.as_mut() else { return };
                viewer.pieces = match &read {
                    Ok(Some(StepRead { output: Some(output), .. })) => pieces(&masked(&readable(&output.text))),
                    _ => Vec::new(),
                };
                viewer.list.splice(1..viewer.list.item_count(), viewer.pieces.len().max(1));
                viewer.list.remeasure_items(0..1);
                viewer.read = read.map_or_else(Read::Failed, Read::Done);
                cx.notify();
            });
            if told.is_err() || !going {
                return;
            }
            cx.background_executor().timer(EVERY).await;
        });
        self.viewer = Some(Viewer { key, read: Read::Going, pieces: Vec::new(), list: ListState::new(2, ListAlignment::Top, px(400.0)), _reading: reading });
        self.read_pictures(at, cx);
        cx.notify();
    }

    /// The line the open step is at now: older ones may have come above it.
    pub(crate) fn viewed(&self) -> Option<usize> {
        let line = (self.viewer.as_ref()?.key + self.state.prepended).checked_sub(LINE_BASE)?;
        self.state.lines.get(line).is_some_and(|line| line.kind == ItemKind::Step).then_some(line)
    }

    pub(crate) fn close_step(&mut self, cx: &mut Context<Self>) {
        self.viewer = None;
        cx.notify();
    }

    /// The open step's card, over everything.
    pub(crate) fn viewer(&self, window: &Window, cx: &mut Context<Self>) -> Option<AnyElement> {
        let (viewer, at) = (self.viewer.as_ref()?, self.viewed()?);
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let item = &self.state.lines[at];
        let title = step::titled(item).unwrap_or_else(|| kinds::words(item.tool.as_deref(), language).to_owned());
        let steps = self.beside_step(at);
        let place = steps.iter().position(|step| *step == at).unwrap_or(0);
        let turn = |id, icon, words, to: Option<usize>| {
            let key = self.glyph_of(id, icon, 16.0, if to.is_some() { colour.text_strong } else { colour.text_weak }, words);
            match to {
                Some(to) => key.on_click(cx.listener(move |view, _: &ClickEvent, _, cx| view.open_step(to, cx))),
                None => key.opacity(0.6).cursor_default(),
            }
        };
        let before = turn("step-before", IconName::ChevronLeft, language.previous_step(), place.checked_sub(1).map(|at| steps[at]));
        let after = turn("step-after", IconName::ChevronRight, language.next_step(), steps.get(place + 1).copied());
        let heading = div().flex_1().min_w_0().truncate().font_family(self.theme.heading_font.clone()).text_color(colour.text_strong);
        let heading = if self.phone { heading.text_size(size.body).line_height(size.body_line) } else { heading.text_size(size.heading).line_height(size.heading_line) };
        let close = self.glyph("step-close", IconName::X, language.close()).on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.close_step(cx)));
        let room = window.viewport_size();
        let height = if self.phone { room.height - px(TOP + 8.0) } else { px(CARD.1).min(room.height - px(TOP) - size.s16) };
        let card = div()
            .id("step-card")
            .occlude()
            // A press on it stays on it.
            .on_click(|_, _, cx| cx.stop_propagation())
            .w_full()
            .max_w(px(CARD.0))
            .h(height)
            .flex()
            .flex_col()
            .map(|card| if self.phone { card.rounded_t(size.radius_shell) } else { card.rounded(size.radius_shell) })
            .bg(colour.panel)
            .shadow_lg()
            .overflow_hidden()
            .child(div().flex_none().min_h(px(if self.phone { 60.0 } else { 49.0 })).pl(size.s16).pr(size.s8).flex().items_center().gap(size.s12).border_b_1().border_color(colour.border_weak).child(heading.child(title.clone())).child(close))
            .child(
                div()
                    .relative()
                    .flex_1()
                    .min_h_0()
                    .child(
                        list(
                            viewer.list.clone(),
                            cx.processor(move |view, row: usize, _window, cx| match row {
                                0 => view.step_input(&title, cx),
                                row => view.step_output(row - 1, cx),
                            }),
                        )
                        .size_full()
                        .py(size.s12),
                    )
                    .child(Scrollbar::vertical(&viewer.list)),
            )
            .when(steps.len() > 1, |card| {
                let place = fill(&fill(language.step_of(), place + 1), steps.len());
                card.child(div().flex_none().h(px(if self.phone { 60.0 } else { 49.0 })).px(size.s16).flex().items_center().gap(size.s24).border_t_1().border_color(colour.border_weak).child(before).child(div().text_size(size.small).child(place)).child(after))
            });
        let ground = div()
            .id("step-page")
            .occlude()
            .absolute()
            .top_0()
            .left_0()
            .size_full()
            .flex()
            .justify_center()
            .bg(black().opacity(0.45))
            .on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.close_step(cx)));
        Some(if self.phone { ground.items_end() } else { ground.items_start().pt(px(TOP)).px(size.s16) }.child(card).into_any_element())
    }

    /// Words of the step as they were written, to select.
    fn written(&self, key: impl Into<SharedString>, words: &str) -> impl IntoElement {
        let plain = TextViewStyle::default().code_block(StyleRefinement::default().p_0().m_0().bg(transparent_black()).border_0().rounded_none());
        div().flex_1().min_w_0().font_family(self.theme.code_font.clone()).text_color(self.theme.colour.text_strong).child(TextView::markdown(key.into(), verbatim(words)).style(plain).selectable(true))
    }

    /// One part's name, over what it holds.
    fn part_head(&self, name: &str) -> Div {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let name = div().flex_1().text_size(size.caption).font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(name.to_uppercase());
        div().w_full().px(size.s8).flex().items_center().border_b_1().border_color(colour.border_weak).child(name)
    }

    /// What a step was given, from line `first` of all of it: what a name holds stands beside it, under it on a phone.
    fn told(&self, told: &[Argument], first: usize, named: bool) -> Vec<Div> {
        let (size, key) = (self.theme.size, self.viewer.as_ref().map_or(0, |viewer| viewer.key));
        let (mut lines, mut at) = (Vec::new(), 0);
        while let Some(argument) = told.get(at) {
            let held = told[at + 1..].iter().take_while(|under| under.depth > argument.depth).count();
            let row = first + at;
            let words = if argument.words.is_empty() {
                (held > 0).then(|| div().flex_1().min_w_0().flex().flex_col().gap(size.s4).children(self.told(&told[at + 1..=at + held], row + 1, named)).into_any_element())
            } else {
                Some(self.written(format!("step-in-{key}-{row}"), &argument.words).into_any_element())
            };
            let mark = argument.mark.clone().map(|mark| div().flex_none().w(px(20.0)).child(mark));
            let name = (named && !argument.name.is_empty()).then(|| div().flex_none().when(argument.depth == 0 && argument.mark.is_none() && !self.phone, |name| name.min_w(px(96.0))).font_family(self.theme.code_font.clone()).text_size(size.caption).child(argument.name.clone()));
            let line = div().w_full().flex().children(mark);
            lines.push(if self.phone {
                line.child(div().flex_1().min_w_0().flex().flex_col().children(name).children(words.map(|words| div().flex().child(words))))
            } else {
                line.items_baseline().gap(size.s8).children(name).children(words)
            });
            at += 1 + held;
        }
        lines
    }

    /// Its tool, and what went in.
    fn step_input(&self, title: &str, cx: &mut Context<Self>) -> AnyElement {
        let (Some(viewer), Some(at)) = (self.viewer.as_ref(), self.viewed()) else { return Empty.into_any_element() };
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let item = &self.state.lines[at];
        let given = match &viewer.read {
            Read::Done(Some(StepRead { input: Some(StepText { text, .. }), .. })) => text,
            _ => &item.input,
        };
        let given = masked(given).into_owned();
        // What the title already says is not said again.
        let mut told = step::arguments(&given).unwrap_or_else(|| vec![Argument { words: given.clone(), ..Argument::default() }]);
        told.retain(|argument| !(step::says_why(&argument.name) && argument.words.trim() == title));
        let alone = told.len() == 1 && !told[0].words.is_empty();
        let copied = if alone { told[0].words.clone() } else { given };
        let words = self.told(&told, 0, !alone);
        let copy = self.link("step-copy", language.copy()).px(size.s16).py(size.s8).text_size(size.small).font_weight(FontWeight::BOLD).text_color(colour.text_strong).on_click(move |_, _, cx| cx.write_to_clipboard(ClipboardItem::new_string(copied.clone())));
        let run = self.state.selected.clone().unwrap_or_default();
        // His editor's own conversation is no run.
        let page = session(&run).is_none().then(|| {
            self.link("step-run", language.run_page()).text_decoration_1().on_click(cx.listener(move |view, _: &ClickEvent, window, cx| {
                view.close_step(cx);
                view.go_to(&run_page(&run), window, cx);
            }))
        });
        let tool = item.tool.clone().unwrap_or_default();
        let head = div().w_full().flex().items_center().text_size(size.small).child(div().flex_1().min_w_0().truncate().flex().gap(size.s4).child(language.tool()).child(div().font_family(self.theme.code_font.clone()).font_weight(FontWeight::BOLD).text_color(colour.text_strong).child(tool))).children(page);
        let input = div()
            .w_full()
            .rounded(size.radius_container)
            .border_1()
            .border_color(colour.border_weak)
            .overflow_hidden()
            .text_size(size.small)
            .child(self.part_head(language.input()).child(copy))
            .child(div().w_full().p(size.s8).bg(colour.raised).flex().flex_col().gap(size.s4).children(words));
        div().w_full().px(size.s16).pb(size.s12).flex().flex_col().gap(size.s12).child(head).children(self.media(item.media.iter(), cx)).when(!told.is_empty(), |parts| parts.child(input)).into_any_element()
    }

    /// Piece `at` of what came back: the parts of one card.
    fn step_output(&self, at: usize, _cx: &mut Context<Self>) -> AnyElement {
        let Some(viewer) = self.viewer.as_ref() else { return Empty.into_any_element() };
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let (first, last) = (at == 0, at + 1 >= viewer.pieces.len());
        let said = match (&viewer.read, viewer.pieces.get(at)) {
            (_, Some(words)) => self.written(format!("step-out-{}-{at}", viewer.key), words).into_any_element(),
            (Read::Going, _) => language.reading_step().into_any_element(),
            (Read::Failed(why), _) => error_words(why, false, language).into_any_element(),
            (Read::Done(None), _) => language.step_unknown().into_any_element(),
            (Read::Done(Some(step)), _) => if step.ok.is_none() { language.no_answer_yet() } else { language.none_recorded() }.into_any_element(),
        };
        let lines = viewer.pieces.len().saturating_sub(1) * PIECE + viewer.pieces.last().map_or(0, |last| last.lines().count());
        let head = first.then(|| self.part_head(language.output()).py(size.s4).when(lines > 1, |head| head.child(div().text_size(size.caption).child(fill(language.lines(), lines)))));
        let card = div().w_full().border_l_1().border_r_1().border_color(colour.border_weak).overflow_hidden().text_size(size.small);
        let card = card.when(first, |card| card.border_t_1().rounded_t(size.radius_container)).when(last, |card| card.border_b_1().rounded_b(size.radius_container));
        div().w_full().px(size.s16).child(card.children(head).child(div().w_full().px(size.s8).when(first, |words| words.pt(size.s8)).when(last, |words| words.pb(size.s8)).child(said))).into_any_element()
    }
}

#[cfg(test)]
mod tests {
    use super::{pieces, verbatim, PIECE};

    #[test]
    fn what_came_back_is_cut_in_pieces_that_hold_every_line() {
        assert!(pieces("").is_empty() && pieces("\n\n").is_empty());
        assert_eq!(pieces("one\n  two\n"), ["one\n  two"]);
        let long = (0..PIECE * 2 + 1).map(|line| line.to_string()).collect::<Vec<_>>().join("\n");
        let cut = pieces(&long);
        assert_eq!((cut.len(), cut.join("\n")), (3, long));
    }

    #[test]
    fn a_fence_in_the_words_does_not_end_them() {
        assert_eq!(verbatim("```\na\n```"), "~~~~~~~~\n```\na\n```\n~~~~~~~~");
    }
}
