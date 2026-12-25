//! Where the app stands on the screen: one place for its web page and its Rust screens, each taking the other's, kept
//! between starts.

use galaius_ui_core::host::Stand;
use tao::dpi::{PhysicalPosition, PhysicalSize};
use tao::window::Window;

use crate::remembered::data_folder;

const FILE: &str = "stand";

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Stood {
    stand: Option<Stand>,
    /// From the corner of a window's frame to what it draws, where `Stand` counts from the second.
    border: (i32, i32),
}

impl Stood {
    /// As the last start left it; a place on a screen that is not there any more is none.
    pub fn recalled(window: &Window) -> Self {
        let kept = data_folder().and_then(|folder| std::fs::read_to_string(folder.join(FILE)).ok()).map(|word| Self::of(&word)).unwrap_or_default();
        let screens = window.available_monitors().map(|screen| (screen.position(), screen.size())).collect::<Vec<_>>();
        Self { stand: kept.stand.filter(|stand| screens.iter().any(|(corner, size)| seen(stand, *corner, *size))), ..kept }
    }

    fn of(word: &str) -> Self {
        let mut lines = word.lines();
        let stand = lines.next().and_then(Stand::of);
        let border = lines.next().and_then(|line| line.split_once(' ')).and_then(|(x, y)| Some((x.parse().ok()?, y.parse().ok()?)));
        Self { stand, border: border.unwrap_or_default() }
    }

    fn word(&self) -> String {
        format!("{}\n{} {}\n", self.stand.map_or_else(String::new, |stand| stand.word()), self.border.0, self.border.1)
    }

    fn is(&mut self, now: Self) {
        if *self != now {
            *self = now;
            if let Some(folder) = data_folder() {
                let _ = std::fs::write(folder.join(FILE), self.word());
            }
        }
    }

    pub fn stand(&self) -> Option<Stand> {
        self.stand
    }

    /// The Rust screens' window stands on `now`.
    pub fn moved(&mut self, now: Stand) {
        self.is(Self { stand: Some(self.stand.map_or(now, |stand| stand.moved(now))), ..*self });
    }

    /// Where the web page's window stands, while it is shown.
    pub fn note(&mut self, window: &Window) {
        if !window.is_visible() || window.is_minimized() {
            return;
        }
        let (Ok(frame), Ok(drawn)) = (window.outer_position(), window.inner_position()) else { return };
        let (corner, border) = if cfg!(target_os = "linux") { (drawn, (drawn.x - frame.x, drawn.y - frame.y)) } else { (frame, (0, 0)) };
        let size = window.inner_size();
        let scale = (window.scale_factor() * 1000.0).round() as u32;
        let now = Stand { x: corner.x, y: corner.y, width: size.width, height: size.height, scale, filled: window.is_maximized() };
        // A window filling the screen may have no border.
        let border = if now.filled { self.border } else { border };
        self.is(Self { stand: Some(self.stand.map_or(now, |stand| stand.moved(now))), border });
    }

    /// The web page's window put there, before it is shown.
    pub fn put(&self, window: &Window) {
        let Some(stand) = self.stand else { return };
        if window.is_maximized() != stand.filled {
            window.set_maximized(stand.filled);
        }
        window.set_inner_size(PhysicalSize::new(stand.width, stand.height));
        window.set_outer_position(PhysicalPosition::new(stand.x - self.border.0, stand.y - self.border.1));
    }
}

/// Whether the top of a window standing there can be taken hold of on the screen at `corner`.
fn seen(stand: &Stand, corner: PhysicalPosition<i32>, size: PhysicalSize<u32>) -> bool {
    /// How much of the screen's side the window shows, at least.
    const HOLD: i64 = 60;
    let (left, right) = (i64::from(stand.x), i64::from(stand.x) + i64::from(stand.width));
    let (from, to) = (i64::from(corner.x), i64::from(corner.x) + i64::from(size.width));
    let (top, bottom) = (i64::from(corner.y), i64::from(corner.y) + i64::from(size.height));
    right.min(to) - left.max(from) >= HOLD && (top..bottom - HOLD).contains(&i64::from(stand.y))
}

#[cfg(test)]
mod tests {
    use super::*;

    const STAND: Stand = Stand { x: 100, y: 80, width: 1200, height: 800, scale: 1000, filled: false };

    #[test]
    fn a_kept_place_reads_back_and_nothing_kept_is_none() {
        for stood in [Stood { stand: Some(STAND), border: (0, 37) }, Stood { stand: None, border: (1, 2) }, Stood::default()] {
            assert_eq!(Stood::of(&stood.word()), stood);
        }
        for word in ["", "web", "{}\n0", "\n\n"] {
            assert_eq!(Stood::of(word), Stood::default(), "{word:?}");
        }
    }

    #[test]
    fn a_window_no_screen_shows_the_top_of_is_not_put_back_there() {
        let (corner, size) = (PhysicalPosition::new(0, 0), PhysicalSize::new(1920, 1080));
        for (x, y, on) in [(100, 80, true), (-1100, 80, true), (-1150, 80, false), (1850, 0, true), (1900, 0, false), (100, -5, false), (100, 1030, false), (2500, 80, false)] {
            assert_eq!(seen(&Stand { x, y, ..STAND }, corner, size), on, "{x} {y}");
        }
        assert!(seen(&Stand { x: -1800, ..STAND }, PhysicalPosition::new(-1920, 0), size));
    }
}
