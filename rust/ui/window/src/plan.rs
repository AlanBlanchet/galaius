//! His newest request while it is worked on: what is planned for it as a card over the work, what its agent does now at the
//! conversation's end, and his message held over the lines that answer it.

use chrono::{DateTime, Local, Utc};
use galaius_ui_core::api::{ItemKind, Planned, Standing, TranscriptItem};
use gpui_kit::assets::IconName;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::board::Press;
use crate::kinds;
use crate::kit::Drawn;
use crate::ring;
use crate::shown::Row;
use crate::view::{day, lasted, plain, since, step_words, Galaius, Words as Said};
use crate::words::{fill, Language, Words as _};

/// The lines at rest, and how many of them are kept for the ones done.
const REST: usize = 3;
const TICKS: usize = 1;
/// A line's words at rest, and where a cut at a clause still says enough.
const SHORT: usize = 48;
const CLAUSE: usize = 30;
/// Nothing new for this long (s): since when is said.
const STILL: f64 = 60.0;
/// How long one phrase stays (s).
const PHRASE: f64 = 3.2;
/// The room of the message held over the lines, and of the next one that takes its place.
/// Who does a line, on a wide screen; where it stands, by how much it says.
const WHO: f32 = 160.0;
const STATES: (f32, f32) = (72.0, 256.0);
const GLYPH: f32 = 7.4;
const PINNED: f32 = 56.0;
const PIN_ROOM: f32 = 64.0;
/// What an agent that thinks does, in our voice; in French, then in English.
const PHRASES: [(&str, &str); 12] = [
    ("Réfléchit…", "Thinking…"),
    ("Relie les points…", "Connecting the dots…"),
    ("Regarde de plus près…", "Looking closer…"),
    ("Pèse le pour et le contre…", "Weighing it up…"),
    ("Esquisse un plan…", "Sketching a plan…"),
    ("Démêle tout ça…", "Untangling it…"),
    ("Assemble les morceaux…", "Piecing it together…"),
    ("Affûte l’idée…", "Sharpening the idea…"),
    ("Cherche le fil…", "Finding the thread…"),
    ("Mijote une réponse…", "Brewing an answer…"),
    ("Rassemble ses idées…", "Gathering its thoughts…"),
    ("Jongle avec les idées…", "Juggling ideas…"),
];

fn now() -> f64 {
    Utc::now().timestamp_millis() as f64 / 1e3
}

/// The lines shown at rest, in the plan's order: what waits, what is done now, what is to come, and the last one done.
fn at_rest(lines: &[&Planned]) -> Vec<usize> {
    let rank = |line: &Planned| match line.state {
        Standing::Waiting => 0,
        Standing::Doing => 1,
        Standing::Todo => 2,
        Standing::Done => 3,
        _ => 4,
    };
    let mut ranked: Vec<usize> = (0..lines.len()).collect();
    ranked.sort_by(|one, other| {
        let (a, b) = (lines[*one], lines[*other]);
        rank(a).cmp(&rank(b)).then(if rank(a) < 3 { one.cmp(other) } else { b.since.unwrap_or(0.0).total_cmp(&a.since.unwrap_or(0.0)) })
    });
    let (done, others): (Vec<usize>, Vec<usize>) = ranked.into_iter().partition(|at| lines[*at].state == Standing::Done);
    let ticks = done.len().min(TICKS);
    // One of each before a second of any.
    let mut seen = Vec::new();
    let (first, more): (Vec<usize>, Vec<usize>) = others.into_iter().partition(|at| {
        let state = lines[*at].state;
        let new = !seen.contains(&state);
        seen.push(state);
        new
    });
    let mut kept: Vec<usize> = done[..ticks].iter().chain(&first).chain(&more).chain(&done[ticks..]).copied().take(REST).collect();
    kept.sort_unstable();
    kept
}

/// A line's words as short as the card at rest has room for: ended at a clause, else on a whole word.
fn short(words: &str) -> &str {
    let Some((cut, _)) = words.char_indices().nth(SHORT + 1) else { return words };
    let head = &words[..cut];
    let clause = head.match_indices([',', ';', ':', '(', '—', '–']).map(|(at, _)| at).rfind(|at| head[..*at].chars().count() >= CLAUSE);
    let end = clause.or_else(|| head.rfind(' ')).unwrap_or(cut);
    head[..end].trim_end_matches([' ', ',', ';', ':', '.', '—', '–', '-'])
}

/// « waits for its agents », « waits to be put online »; the words that already say what comes stand as they are.
fn waits_words(line: &Planned, language: Language) -> String {
    let caption = line.caption.trim().trim_end_matches(['.', '…', ':', ';', ',', ' ']);
    if !caption.is_empty() {
        let (verb, own) = caption.split_once(' ').unwrap_or((caption, ""));
        if ["wait", "waits", "waiting", "attend", "attendre"].contains(&verb.to_lowercase().as_str()) && !own.is_empty() {
            return fill(language.waits_to(), own);
        }
        return fill(language.waits_thus(), caption);
    }
    let on = line.waits_on.as_str();
    match on {
        "" => language.in_wait().replace("{} ", ""),
        _ if on.starts_with("starts again") || on.starts_with("reprend") => on.to_owned(),
        _ if on.starts_with("to ") => fill(language.waits_to(), on),
        _ => fill(language.waits_for(), on),
    }
}

/// « 08:52 PM », « 20:52 ».
fn clock(at: DateTime<Local>, language: Language) -> String {
    at.format(if language == Language::French { "%H:%M" } else { "%I:%M %p" }).to_string()
}

/// A past moment as he says it today: its hour, yesterday and its hour, else its day.
fn moment(at: f64, language: Language) -> String {
    let Some(at) = DateTime::<Utc>::from_timestamp(at as i64, 0).map(|at| at.with_timezone(&Local)) else { return String::new() };
    match Local::now().date_naive().signed_duration_since(at.date_naive()).num_days() {
        ..=0 => clock(at, language),
        1 => fill(language.yesterday_at(), clock(at, language)),
        _ => day(at.date_naive(), language),
    }
}

/// « 40 s of work », « 4 min 12 s of work », « 7 h 12 of work ».
fn worked(seconds: f64, language: Language) -> String {
    let whole = seconds.max(0.0) as i64;
    let long = match whole {
        0..=59 => fill(language.seconds(), whole),
        60..=3599 => fill(&fill(language.minutes_seconds(), whole / 60), format!("{:02}", whole % 60)),
        _ => format!("{} {:02}", fill(language.hours(), whole / 3600), whole / 60 % 60),
    };
    fill(language.of_work(), long)
}

/// What an agent does, its last line at `last`: its step, how long nothing new came, else a phrase of ours.
fn doing(last: Option<&TranscriptItem>, seed: usize, now: f64, language: Language) -> String {
    let still = last.map(|last| now - last.at).filter(|gone| *gone >= STILL).map(|gone| lasted(gone as i64, language));
    if let Some(step) = last.filter(|last| last.kind == ItemKind::Step) {
        let own = plain(&step_words(step));
        let words = if step.text.trim().is_empty() || own.is_empty() { kinds::words(step.tool.as_deref(), language) } else { own };
        let words = words.trim_end_matches(['…', '.']);
        return match still {
            Some(still) => fill(&fill(language.step_for(), words), still),
            None => format!("{words}…"),
        };
    }
    if let Some(still) = still {
        return fill(language.no_new_step(), still);
    }
    let stretch = last.map_or(0.0, |last| (now - last.at).max(0.0)) / PHRASE;
    let (french, english) = PHRASES[(seed + last.map_or(0, |last| last.at as usize) + stretch as usize) % PHRASES.len()];
    if language == Language::French { french } else { english }.to_owned()
}

impl Galaius {
    /// Whether something works on his newest request: the open conversation's agent, else one it started.
    pub(crate) fn goes_on(&self) -> bool {
        self.open_at_work() || self.state.selected.is_some() && !self.beside.workers.is_empty()
    }

    /// Where the agents of the conversation stand, counted.
    pub(crate) fn tally(&self) -> String {
        let (all, waiting) = (self.beside.workers.len(), self.beside.waiting());
        let language = self.language;
        match (all - waiting, waiting) {
            (0, 0) => String::new(),
            (0, waiting) => language.counted(waiting, language.one_in_wait(), language.many_in_wait()),
            (many, 0) => language.counted(many, language.one_at_work(), language.many_at_work()),
            (many, waiting) => format!("{} · {}", language.counted(many, language.one_at_work(), language.many_at_work()), fill(language.in_wait(), waiting)),
        }
    }

    /// What is planned: how many work on it and for how long, its lines, and the key that shows everything done.
    pub(crate) fn plan(&self, first: usize, end: usize, open: bool, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let now = now();
        let turn = self.beside.turn.as_ref();
        let lines: Vec<&Planned> = turn.into_iter().flat_map(|turn| &turn.lines).filter(|line| line.state != Standing::Stopped).collect();
        let rest = at_rest(&lines);
        let (whole, hidden) = (self.beside.every_line || rest.len() == lines.len(), lines.len() - rest.len());
        let count = |state: Standing| lines.iter().filter(|line| line.state == state).count();
        // An agent of the header's is counted there: only what waits for its start is counted here.
        let queued = lines.iter().filter(|line| line.state == Standing::Waiting && !line.run.as_ref().is_some_and(|run| self.beside.workers.iter().any(|worker| worker.run_id == *run))).count();
        let tally = Some(self.tally()).filter(|tally| !tally.is_empty()).or_else(|| (count(Standing::Doing) > 0).then(|| fill(language.tasks_going(), count(Standing::Doing))));
        let parts = [tally, (queued > 0).then(|| fill(language.queued(), queued)), (count(Standing::Todo) > 0).then(|| fill(language.to_come(), count(Standing::Todo)))];
        let counts = parts.into_iter().flatten().collect::<Vec<_>>().join(" · ");
        let counts = if counts.is_empty() && !lines.is_empty() { language.counted(lines.len(), language.plan_line(), language.plan_lines()) } else { counts };
        let seconds = turn.and_then(|turn| turn.worked(now));
        let from = turn.and_then(|turn| turn.request.as_ref()).map(|request| request.entry.at).filter(|_| self.beside.every_line || seconds.is_none());
        let key = |id: &'static str| div().id(id).h(px(32.0)).px(size.s8).flex().items_center().gap(size.s4).rounded(size.radius_control).cursor_pointer().hover(move |style| style.bg(colour.hover));
        let more = hidden > 0;
        let meta = div()
            .w_full()
            .flex()
            .items_center()
            .gap(size.s12)
            .text_size(size.small)
            .line_height(size.small_line)
            .text_color(colour.text)
            .when(!counts.is_empty(), |meta| {
                let counts = div().font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(counts);
                let counts = if more {
                    let icon = if whole { IconName::ChevronDown } else { IconName::ChevronRight };
                    key("plan-lines").child(counts).child(self.icon(icon, 16.0, colour.text)).tooltip(move |_, cx| cx.new(|_| Said(language.each_line().into(), px(0.0))).into()).on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.each_line(cx))).into_any_element()
                } else {
                    counts.into_any_element()
                };
                meta.child(div().flex_1().min_w_0().flex().child(counts))
            })
            .children(seconds.map(|seconds| div().flex_none().child(worked(seconds, language))))
            .children(from.map(|from| div().flex_none().child(fill(language.since(), moment(from, language)))))
            .when(end > first, |meta| {
                meta.child(
                    key("plan-details")
                        .flex_none()
                        .border_1()
                        .border_color(colour.border)
                        .text_color(colour.text_strong)
                        .child(language.details())
                        .child(self.icon(if open { IconName::ChevronDown } else { IconName::ChevronRight }, 16.0, colour.text_strong))
                        .tooltip(move |_, cx| cx.new(|_| Said(language.everything_done().into(), px(0.0))).into())
                        .on_click(cx.listener(move |view, _: &ClickEvent, _, cx| view.fold(first, open, cx))),
                )
            });
        let shown: Vec<_> = if whole { (0..lines.len()).collect() } else { rest };
        let states: Vec<Option<String>> = shown.iter().map(|at| self.standing_words(lines[*at], now)).collect();
        // One column for where they stand, as wide as the longest says.
        let wide = states.iter().flatten().map(|state| state.chars().count() as f32 * GLYPH).fold(0.0, f32::max).clamp(STATES.0, STATES.1);
        let rows: Vec<_> = shown.into_iter().zip(states).map(|(at, state)| self.plan_line(at, lines[at], whole, state, wide, cx)).collect();
        let (left, right) = self.column();
        div()
            .w_full()
            .pl(left)
            .pr(right)
            .py(size.s8)
            .child(
                div()
                    .w_full()
                    .flex()
                    .flex_col()
                    .gap(size.s4)
                    .when(!lines.is_empty(), |card| card.p(size.s12).rounded(size.radius_container).border_1().border_color(colour.border).bg(colour.panel))
                    .child(meta)
                    .children(rows)
                    .when(more && !whole, |card| {
                        let words = language.counted(hidden, language.one_more_line(), language.more_lines());
                        card.child(
                            self.plan_row("plan-more")
                                .cursor_pointer()
                                .hover(move |style| style.bg(colour.hover))
                                .on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.each_line(cx)))
                                .child(self.standing_mark(Standing::Todo))
                                .child(div().flex_1().min_w_0().truncate().text_color(colour.text).child(words))
                                .child(self.icon(IconName::ChevronRight, 16.0, colour.text)),
                        )
                    }),
            )
            .into_any_element()
    }

    /// Every line of the plan, or the few at rest.
    fn each_line(&mut self, cx: &mut Context<Self>) {
        self.beside.every_line = !self.beside.every_line;
        cx.notify();
    }

    fn plan_row(&self, id: impl Into<ElementId>) -> Stateful<Div> {
        let size = self.theme.size;
        div().id(id).w_full().min_h(px(if self.phone { 44.0 } else { 32.0 })).px(size.s8).py(size.s4).flex().items_center().gap(size.s12).rounded(size.radius_control).text_size(size.body).line_height(size.body_line)
    }

    /// How a line stands, by the shape of its mark first.
    fn standing_mark(&self, state: Standing) -> Div {
        let colour = self.theme.colour;
        let round = |edge: f32| div().size(px(edge)).rounded_full();
        let mark = match state {
            Standing::Doing => self.turning(16.0, colour.primary),
            Standing::Waiting => ring::waiting(16.0, colour.warning).into_any_element(),
            Standing::Done => self.icon(IconName::CircleCheck, 18.0, colour.success).into_any_element(),
            Standing::Ended => round(8.0).bg(colour.text_weak).into_any_element(),
            Standing::Stopped => self.icon(IconName::CircleStop, 18.0, colour.text_weak).into_any_element(),
            Standing::Todo | Standing::Other => round(14.0).border_2().border_color(colour.border_strong).into_any_element(),
        };
        div().flex_none().size(px(20.0)).flex().items_center().justify_center().child(mark)
    }

    /// Where a line stands: since when it goes, what it waits for, when it ended.
    fn standing_words(&self, line: &Planned, now: f64) -> Option<String> {
        let language = self.language;
        match line.state {
            Standing::Done => line.since.map(|at| fill(language.done_at(), moment(at, language))),
            Standing::Ended => Some(language.ended_line().to_owned()),
            Standing::Stopped => Some(language.nobody_on_it().to_owned()),
            Standing::Waiting => Some(waits_words(line, language)),
            Standing::Doing => match self.beside.workers.iter().find(|worker| Some(&worker.run_id) == line.run.as_ref()).and_then(|worker| worker.last_at) {
                Some(wrote) => DateTime::<Utc>::from_timestamp(wrote.min(now) as i64, 0).map(|wrote| since(wrote, Utc::now(), language)),
                None => line.since.map(|at| fill(language.since(), moment(at, language))),
            },
            Standing::Todo | Standing::Other => None,
        }
    }

    /// One line: its mark, its task, who does it and where it stands; a press opens the conversation it is done in.
    fn plan_line(&self, at: usize, line: &Planned, whole: bool, state: Option<String>, wide: f32, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let own = plain(&line.words);
        let title = if own.is_empty() { &line.who } else { &own };
        let worker = line.run.as_ref().and_then(|run| self.beside.workers.iter().find(|worker| worker.run_id == *run));
        let waits = line.state == Standing::Waiting;
        let state = state.map(|state| div().flex_none().max_w(px(STATES.1)).text_size(size.small).line_height(size.small_line).text_color(if waits { colour.warning } else { colour.text }).when(waits, |state| state.font_weight(FontWeight::SEMIBOLD)).child(state));
        let who = (!line.who.is_empty()).then(|| {
            let role = worker.and_then(|worker| worker.role.clone()).unwrap_or_else(|| line.who.to_lowercase().replace(' ', "-"));
            div()
                .flex_none()
                .max_w(px(WHO))
                .flex()
                .items_center()
                .gap(size.s8)
                .text_size(size.small)
                .line_height(size.small_line)
                .text_color(colour.text)
                .child(self.role_face(&role, &line.who, 20.0))
                .when(!own.is_empty(), |who| who.child(div().min_w_0().truncate().child(line.who.clone())))
        });
        let task = div().text_color(if line.state == Standing::Done { colour.text } else { colour.text_strong }).child(if whole { title.clone() } else { short(title).to_owned() });
        let run = line.run.clone();
        let row = self.plan_row(("plan", at)).child(self.standing_mark(line.state)).map(|row| {
            if self.phone {
                // Its title whole on two lines, who does it and where it stands under it.
                row.child(div().flex_1().min_w_0().flex().flex_col().child(task.line_clamp(2)).child(div().w_full().flex().items_center().justify_between().gap(size.s8).children(who.map(|who| who.flex_shrink_1().min_w_0())).children(state)))
            } else {
                row.child(task.flex_1().min_w_0().truncate()).children(who.map(|who| who.w(px(WHO)))).children(state.map(|state| state.w(px(wide)).text_right()))
            }
        });
        let Some(run) = run else { return row.into_any_element() };
        let (named, name) = (line.who.clone(), line.who.clone());
        row.cursor_pointer()
            .hover(move |style| style.bg(colour.hover))
            .tooltip(move |_, cx| cx.new(|_| Said(name.clone(), px(0.0))).into())
            .child(self.icon(IconName::ChevronRight, 16.0, colour.text))
            .on_click(cx.listener(move |view, _: &ClickEvent, window, cx| view.lead(Press::Conversation(run.clone()), named.clone(), window, cx)))
            .into_any_element()
    }

    /// Who works and at what, at the conversation's end.
    pub(crate) fn voice(&self) -> AnyElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let words = if self.open_at_work() {
            let seed = self.state.selected.as_ref().map_or(0, |run| run.bytes().fold(0usize, |hash, byte| hash.wrapping_mul(31).wrapping_add(byte.into())));
            doing(self.state.lines.last(), seed, now(), language)
        } else {
            language.counted(self.beside.workers.len(), language.one_agent_going(), language.agents_going())
        };
        let (left, right) = self.column();
        div()
            .w_full()
            .pl(left)
            .pr(right)
            .pt(size.s8)
            .flex()
            .child(
                div()
                    .max_w_full()
                    .pl(size.s4)
                    .pr(size.s12)
                    .py(size.s4)
                    .flex()
                    .items_center()
                    .gap(size.s8)
                    .rounded_full()
                    .bg(colour.primary_ground)
                    .text_size(size.small)
                    .line_height(size.small_line)
                    .text_color(colour.primary_text)
                    .child(img(self.mark.clone()).flex_none().size(px(24.0)))
                    .child(div().flex_none().font_weight(FontWeight::SEMIBOLD).child(language.lead()))
                    .child("·")
                    .child(div().min_w_0().child(words)),
            )
            .into_any_element()
    }

    /// His message the lines in view answer, held over them once it is out of view; a press goes back to it.
    pub(crate) fn pinned(&self, cx: &mut Context<Self>) -> Option<AnyElement> {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let top = self.lines.logical_scroll_top();
        let sent = |row: &Row| matches!(*row, Row::Line(at) if self.state.lines.get(at).is_some_and(|line| line.kind == ItemKind::Sent));
        let pane = self.lines.viewport_bounds();
        let his = self.rows_shown.iter().take(top.item_ix + 1).rposition(sent)?;
        let within = |row: usize| self.lines.bounds_for_item(row).map(|bounds| (bounds.top() - pane.top(), bounds.bottom() - pane.top()));
        // Still in view itself, or the next one is about to take its place.
        if his == top.item_ix && (top.offset_in_item <= px(0.0) || within(his).is_none_or(|(_, bottom)| bottom > px(PIN_ROOM))) {
            return None;
        }
        let next = self.rows_shown.iter().enumerate().skip(his + 1).take(top.item_ix + 8 - his.min(top.item_ix)).find(|(_, row)| sent(row));
        if next.and_then(|(row, _)| within(row)).is_some_and(|(top, _)| top < px(PIN_ROOM)) {
            return None;
        }
        let Row::Line(line) = self.rows_shown[his] else { return None };
        let words: String = self.state.lines[line].text.split_whitespace().map(plain).filter(|word| !word.is_empty()).take(60).collect::<Vec<_>>().join(" ");
        let (left, right) = self.column();
        Some(
            div()
                .absolute()
                .top_0()
                .left(left)
                .right(right)
                .child(
                    div()
                        .id("pinned")
                        .w_full()
                        .h(px(PINNED))
                        .px(size.s12)
                        .flex()
                        .items_center()
                        .gap(size.s8)
                        .rounded_b(size.radius_container)
                        .border_1()
                        .border_color(colour.primary_ground)
                        .bg(colour.primary_ground)
                        .shadow_md()
                        .text_size(size.small)
                        .line_height(relative(1.4))
                        .text_color(colour.text_strong)
                        .cursor_pointer()
                        .occlude()
                        .child(div().flex_1().min_w_0().line_clamp(2).child(words))
                        .child(self.icon(IconName::ArrowUp, 16.0, colour.primary_text))
                        .tooltip(move |_, cx| cx.new(|_| Said(language.back_to_request().into(), px(0.0))).into())
                        .on_click(cx.listener(move |view, _: &ClickEvent, _, cx| {
                            view.lines.pause_following_tail();
                            view.lines.scroll_to(ListOffset { item_ix: his, offset_in_item: px(0.0) });
                            cx.notify();
                        })),
                )
                .into_any_element(),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::{at_rest, doing, short, waits_words, worked};
    use crate::words::Language::{English, French};
    use galaius_ui_core::api::{ItemKind, Planned, Standing, TranscriptItem};

    fn line(state: Standing, since: f64) -> Planned {
        Planned { words: "words".into(), state, waits_on: String::new(), caption: String::new(), since: Some(since), who: String::new(), run: None }
    }

    #[test]
    fn at_rest_one_of_each_stands_before_a_second_of_any_and_the_last_done_keeps_its_place() {
        use Standing::{Doing, Done, Todo, Waiting};
        let kept = |states: &[Standing]| {
            let lines: Vec<Planned> = states.iter().enumerate().map(|(at, state)| line(*state, at as f64)).collect();
            at_rest(&lines.iter().collect::<Vec<_>>())
        };
        assert_eq!(kept(&[]), Vec::<usize>::new());
        assert_eq!(kept(&[Done, Done]), [0, 1]);
        assert_eq!(kept(&[Done, Done, Doing, Doing, Doing]), [1, 2, 3]);
        assert_eq!(kept(&[Doing, Doing, Waiting, Todo, Done]), [0, 2, 4]);
        assert_eq!(kept(&[Doing, Doing, Doing, Doing]), [0, 1, 2]);
    }

    #[test]
    fn a_title_is_cut_at_a_clause_else_on_a_whole_word() {
        assert_eq!(short("Draw the plan"), "Draw the plan");
        assert_eq!(short("Compare the three suppliers of oak, then write what each of them asks"), "Compare the three suppliers of oak");
        assert_eq!(short("Compare the three suppliers of oak boards and write what each of them asks"), "Compare the three suppliers of oak boards and");
        assert_eq!(short(&"é".repeat(60)), "é".repeat(49));
    }

    #[test]
    fn a_wait_reads_as_a_sentence_whatever_told_it() {
        let told = |waits_on: &str, caption: &str| waits_words(&Planned { waits_on: waits_on.into(), caption: caption.into(), ..line(Standing::Waiting, 0.0) }, English);
        assert_eq!(told("its agents", ""), "waits for its agents");
        assert_eq!(told("to be put online", ""), "waits to be put online");
        assert_eq!(told("starts again on a new message", ""), "starts again on a new message");
        assert_eq!(told("its agents", "Wait for both groups."), "waits for both groups");
        assert_eq!(told("", "Poll the build"), "waits: Poll the build");
        assert_eq!(told("", ""), "waiting");
    }

    #[test]
    fn the_time_worked_and_what_its_agent_does() {
        assert_eq!([40.0, 252.0, 25_920.0].map(|seconds| worked(seconds, English)), ["40 s of work", "4 min 12 s of work", "7 h 12 of work"]);
        let said = |kind, text: &str, tool: Option<&str>| TranscriptItem { at: 100.0, kind, text: text.into(), tool: tool.map(str::to_owned), input: String::new(), message_id: None, media: Vec::new() };
        let step = said(ItemKind::Step, "Draw the window", Some("Bash"));
        assert_eq!(doing(Some(&step), 0, 110.0, English), "Draw the window…");
        assert_eq!(doing(Some(&step), 0, 340.0, English), "Draw the window for 4 min…");
        assert_eq!(doing(Some(&said(ItemKind::Step, "", Some("Bash"))), 0, 110.0, English), "Command…");
        let words = said(ItemKind::Said, "I look at it", None);
        assert_eq!(doing(Some(&words), 0, 100.0 + 8.0 * 3600.0, English), "No new step for 8 h");
        assert_ne!(doing(Some(&words), 0, 100.0, French), doing(Some(&words), 0, 104.0, French));
    }
}
