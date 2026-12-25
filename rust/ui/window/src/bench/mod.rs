//! `GALAIUS_WINDOW_BENCH=<file>` (a tab: `?window_bench=1`): once a long conversation, or a file, is open, the window plays what he does
//! in it, as events of a mouse, and measures its own work for each frame it draws: from its first word built to its last
//! element painted. The copy to the screen is left out (a private display makes it the larger part). Written to the file and to the log.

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
/// How far one turn of the wheel goes, in a conversation and in a file: through all of its pages.
const TURNS: (f32, f32) = (48.0, 160.0);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Part {
    /// Nothing done: what turns by itself is the only thing that moves.
    Rest,
    /// The wheel turned up, then down, over the conversation.
    Wheel,
    /// The pointer moved over its lines.
    Pointer,
    /// Its last work opened and closed.
    Work,
}

const PARTS: [Part; 4] = [Part::Rest, Part::Wheel, Part::Pointer, Part::Work];

pub struct Bench {
    out: PathBuf,
    /// The part playing and when it began.
    playing: Option<(usize, Instant)>,
    ticks: u32,
    built: Option<(Instant, Duration)>,
    frames: Vec<Duration>,
    report: String,
}

/// How long this thread has waited for a processor other programs held, where the computer says it (Linux): no work of its own.
fn kept_waiting() -> Duration {
    let said = std::fs::read_to_string("/proc/thread-self/schedstat").ok();
    said.and_then(|said| said.split(' ').nth(1)?.parse().ok()).map_or(Duration::ZERO, Duration::from_nanos)
}

impl Bench {
    pub fn new(out: PathBuf) -> Self {
        Self { out, playing: None, ticks: 0, built: None, frames: Vec::new(), report: String::new() }
    }

    /// A frame begins to be built.
    pub fn begin(&mut self) {
        self.built = Some((Instant::now(), kept_waiting()));
    }

    /// Its last element is painted.
    pub fn end(&mut self) {
        if let Some((built, waited)) = self.built.take().filter(|_| self.playing.is_some()) {
            self.frames.push(built.elapsed().saturating_sub(kept_waiting() - waited));
        }
    }

    /// The part to play now, and how many times it has been.
    fn turn(&mut self, now: Instant) -> Option<(Part, u32)> {
        let (at, since) = *self.playing.get_or_insert((0, now));
        if now - since < LENGTH {
            self.ticks += 1;
            return PARTS.get(at).map(|part| (*part, self.ticks));
        }
        let frames = std::mem::take(&mut self.frames);
        if let Some(part) = PARTS.get(at) {
            let over = frames.iter().filter(|frame| **frame > BUDGET).count();
            self.report += &format!(
                "{part:?}: {} frames drawn for {} events; own work per frame p50 {:.2} ms, p95 {:.2} ms, max {:.2} ms; {over} over {} ms\n",
                frames.len(),
                self.ticks,
                percentile(&frames, 0.5),
                percentile(&frames, 0.95),
                percentile(&frames, 1.0),
                BUDGET.as_millis(),
            );
        }
        (self.playing, self.ticks) = (Some((at + 1, now)), 1);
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
            let (ready, lines) = (view.settled() || view.reads(), view.state.lines.len());
            let bench = view.bench.as_mut()?;
            if !ready {
                return Some(None);
            }
            let turn = bench.turn(Instant::now());
            if turn.is_none() {
                bench.write(lines);
            }
            turn.map(Some)
        });
        let Some(turn) = turn else { return };
        let pane = held.read(cx).pane_middle(window);
        match turn {
            Some((Part::Wheel, tick)) => {
                let file = held.read(cx).reads();
                // A conversation opens at its end, a file at its start.
                let (up, turn) = if file { (tick >= 280, TURNS.1) } else { ((tick / 90) % 2 == 0, TURNS.0) };
                let delta = ScrollDelta::Pixels(point(px(0.0), px(if up { turn } else { -turn })));
                window.dispatch_event(PlatformInput::Scroll(ScrollEvent { position: pane, delta, ..Default::default() }), cx);
            }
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
            Some((Part::Rest, _)) | None => {}
        }
        play(view, window);
    });
}
