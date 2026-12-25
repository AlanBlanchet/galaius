//! `GALAIUS_WINDOW_BENCH=<file>` (a tab: `?window_bench=1`): once a long conversation, or a file, is open, the window plays what he does
//! in it, as events of a mouse, and measures its own work for each frame it draws: from its first word built to its last
//! element painted. The copy to the screen is left out (a private display makes it the larger part), and so is the time other
//! programs held the processor. Written to the file and to the log.

use std::path::PathBuf;
use std::time::Duration;

use gpui_kit::*;
use web_time::Instant;

mod meter;

use crate::view::Galaius;
use meter::percentile;

/// How long each part plays, and the budget of a frame (60 a second).
const LENGTH: Duration = Duration::from_secs(6);
const BUDGET: Duration = Duration::from_millis(16);
/// Between two openings or closings of the last work.
const TICK: Duration = Duration::from_millis(500);
/// How far one event of the wheel goes, in a conversation and in a file (through all of its pages), and one of a wheel thrown (px).
const TURNS: (f32, f32) = (48.0, 160.0);
const THROW: f32 = 240.0;
/// The slow frames a part names.
const NAMED: usize = 4;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Part {
    /// Nothing done: what turns by itself is the only thing that moves.
    Rest,
    /// The wheel turned up, then down, over the conversation.
    Wheel,
    /// Thrown up through its older lines.
    Up,
    /// Nothing done there, above the lines that arrive.
    Read,
    /// Thrown back down.
    Down,
    /// The pointer moved over its lines.
    Pointer,
    /// Its last work opened and closed.
    Work,
    /// Words written in the box.
    Write,
}

const PARTS: [Part; 8] = [Part::Rest, Part::Wheel, Part::Up, Part::Read, Part::Down, Part::Pointer, Part::Work, Part::Write];

/// This thread's own time, where the computer says it (Linux).
#[derive(Debug, Clone, Copy, Default)]
struct Spent {
    /// On a processor, and waiting for one other programs held.
    ran: Duration,
    waited: Duration,
}

impl Spent {
    fn now() -> Self {
        let said = std::fs::read_to_string("/proc/thread-self/schedstat").unwrap_or_default();
        let mut times = said.split(' ').map(|time| time.parse().map_or(Duration::ZERO, Duration::from_nanos));
        Self { ran: times.next().unwrap_or_default(), waited: times.next().unwrap_or_default() }
    }
}

/// One frame, or what was done with one piece of news.
#[derive(Debug, Clone, Copy)]
struct Took {
    /// When, since its part began.
    at: Duration,
    /// All of it but the wait for a processor, and what it ran of that: the rest it was held by something else.
    own: Duration,
    ran: Duration,
}

/// A measure begun.
#[derive(Debug, Clone, Copy)]
pub struct Begun(Instant, Spent);

impl Begun {
    pub fn now() -> Self {
        Self(Instant::now(), Spent::now())
    }

    fn took(self, since: Instant) -> Took {
        let spent = Spent::now();
        Took { at: self.0 - since, own: self.0.elapsed().saturating_sub(spent.waited - self.1.waited), ran: spent.ran - self.1.ran }
    }
}

pub struct Bench {
    out: PathBuf,
    /// The part playing and when it began.
    playing: Option<(usize, Instant)>,
    ticks: u32,
    built: Option<Begun>,
    frames: Vec<Took>,
    news: Vec<Took>,
    /// The line he reads and how far into it the view begins, and how often either changed.
    place: Option<(usize, Pixels)>,
    moved: u32,
    report: String,
}

impl Bench {
    pub fn new(out: PathBuf) -> Self {
        Self { out, playing: None, ticks: 0, built: None, frames: Vec::new(), news: Vec::new(), place: None, moved: 0, report: String::new() }
    }

    /// A frame begins to be built.
    pub fn begin(&mut self) {
        self.built = Some(Begun::now());
    }

    /// Its last element is painted.
    pub fn end(&mut self) {
        if let Some((built, (_, since))) = self.built.take().zip(self.playing) {
            self.frames.push(built.took(since));
        }
    }

    /// What arrived is taken in: it holds the next frame up as its own work does.
    pub fn took_in(&mut self, begun: Begun) {
        if let Some((_, since)) = self.playing {
            self.news.push(begun.took(since));
        }
    }

    fn reads(&mut self, place: Option<(usize, Pixels)>) {
        if std::mem::replace(&mut self.place, place).is_some_and(|held| Some(held) != place) {
            self.moved += 1;
        }
    }

    fn told(what: &str, took: &[Took]) -> String {
        let own: Vec<Duration> = took.iter().map(|took| took.own).collect();
        let mut slow: Vec<&Took> = took.iter().filter(|took| took.own > BUDGET).collect();
        slow.sort_by_key(|took| std::cmp::Reverse(took.own));
        let over = slow.len();
        let ms = |time: Duration| time.as_secs_f64() * 1e3;
        let named: Vec<String> = slow.iter().take(NAMED).map(|took| format!("{:.1} (ran {:.1}) at {:.2} s", ms(took.own), ms(took.ran), took.at.as_secs_f64())).collect();
        format!(
            "{} {what}: p50 {:.2} ms, p95 {:.2} ms, max {:.2} ms; {over} over {} ms{}{}\n",
            took.len(),
            percentile(&own, 0.5),
            percentile(&own, 0.95),
            percentile(&own, 1.0),
            BUDGET.as_millis(),
            if over > 0 { ": " } else { "" },
            named.join(", "),
        )
    }

    /// The part to play now, and how many times it has been.
    fn turn(&mut self, now: Instant) -> Option<(Part, u32)> {
        let (at, since) = *self.playing.get_or_insert((0, now));
        if now - since < LENGTH {
            self.ticks += 1;
            return PARTS.get(at).map(|part| (*part, self.ticks));
        }
        let (frames, news) = (std::mem::take(&mut self.frames), std::mem::take(&mut self.news));
        if let Some(part) = PARTS.get(at) {
            self.report += &format!("{part:?}: {} events; {}", self.ticks, Self::told("frames", &frames));
            if !news.is_empty() {
                self.report += &format!("  {}", Self::told("news", &news));
            }
            if *part == Part::Read {
                self.report += &format!("  what he read moved {} times\n", self.moved);
            }
        }
        (self.playing, self.ticks, self.place, self.moved) = (Some((at + 1, now)), 1, None, 0);
        PARTS.get(at + 1).map(|part| (*part, 1))
    }

    fn write(&self, lines: usize) {
        let report = format!("{lines} lines\n{}", self.report);
        log::info!("bench: {report}");
        let _ = std::fs::write(&self.out, report);
    }
}

/// Plays the bench of `view`, an event a frame, until every part is played.
pub fn play(view: WeakEntity<Galaius>, window: &mut Window) {
    window.on_next_frame(move |window, cx| {
        let Some(held) = view.upgrade() else { return };
        let turn = held.update(cx, |view, _| {
            let (ready, lines, place) = (view.settled() || view.reads(), view.state.lines.len(), view.reading_at());
            let bench = view.bench.as_mut()?;
            if !ready {
                return Some(None);
            }
            let turn = bench.turn(Instant::now());
            match turn {
                Some((Part::Read, _)) => bench.reads(place),
                None => bench.write(lines),
                Some(_) => {}
            }
            turn.map(Some)
        });
        let Some(turn) = turn else { return };
        let pane = held.read(cx).pane_middle(window);
        let wheel = |by: f32| PlatformInput::Scroll(ScrollEvent { position: pane, delta: ScrollDelta::Pixels(point(px(0.0), px(by))), ..Default::default() });
        match turn {
            Some((Part::Wheel, tick)) => {
                let file = held.read(cx).reads();
                // A conversation opens at its end, a file at its start.
                let (up, turn) = if file { (tick >= 280, TURNS.1) } else { ((tick / 90) % 2 == 0, TURNS.0) };
                window.dispatch_event(wheel(if up { turn } else { -turn }), cx);
            }
            Some((Part::Up, _)) => drop(window.dispatch_event(wheel(THROW), cx)),
            Some((Part::Down, _)) => drop(window.dispatch_event(wheel(-THROW), cx)),
            Some((Part::Pointer, tick)) => {
                let across = (tick % 80) as f32 * 7.0 - 280.0;
                let position = pane + point(px(across), px(across));
                window.dispatch_event(PlatformInput::MouseMove(MouseMoveEvent { position, pressed_button: None, modifiers: Modifiers::default() }), cx);
            }
            Some((Part::Work, tick)) => {
                let every = (TICK.as_millis() / BUDGET.as_millis()) as u32;
                if tick % every == 1 {
                    held.update(cx, |view, cx| view.play_work(cx));
                }
            }
            Some((Part::Write, tick)) => held.update(cx, |view, cx| view.play_words(if tick % 6 == 0 { " " } else { "a" }, window, cx)),
            Some((Part::Rest | Part::Read, _)) | None => {}
        }
        play(view, window);
    });
}
