//! The page's own process ended (a crash, the memory or the open files it may hold used up): the window never stays empty.
//! WebKitGTK draws nothing more in a view whose process ended, and starts no other by itself.

use std::time::{Duration, Instant};

/// Within how long the ends of the page's process are counted together.
const TOGETHER: Duration = Duration::from_secs(60);
/// How many of them bring the page back by itself; past it the app's own card says so, with a press to try again.
const AGAIN: usize = 3;
/// How many times that card itself may end before the app ends too, rather than stay empty.
const CARDS: usize = 3;

#[derive(Debug, PartialEq, Eq)]
pub enum Next {
    /// The page again, where he was.
    Page,
    /// The app's own card.
    Card,
    /// The app ends.
    Quit,
}

/// When the page's process ended lately.
#[derive(Debug, Default)]
pub struct Ended(Vec<Instant>);

impl Ended {
    /// It ended at `now`: what the window shows next.
    pub fn next(&mut self, now: Instant) -> Next {
        self.0.retain(|at| now.duration_since(*at) < TOGETHER);
        self.0.push(now);
        match self.0.len() {
            ..=AGAIN => Next::Page,
            count if count <= AGAIN + CARDS => Next::Card,
            _ => Next::Quit,
        }
    }

    /// He pressed to try again: counted from none.
    pub fn forget(&mut self) {
        self.0.clear();
    }
}

/// The open files this program and the web view's processes, its children, may hold: the system's usual 1,024 are used up by a
/// page left open for days, and its process then ends (2026-12-29, after 41 h: « Creating pipes for GWakeup: Too many open files »).
#[cfg(target_os = "linux")]
pub fn more_files() {
    const FILES: libc::rlim_t = 65_536;
    let mut limit = libc::rlimit { rlim_cur: 0, rlim_max: 0 };
    // SAFETY: both calls read or write `limit` alone, which outlives them.
    unsafe {
        if libc::getrlimit(libc::RLIMIT_NOFILE, &mut limit) == 0 && limit.rlim_cur < FILES.min(limit.rlim_max) {
            limit.rlim_cur = FILES.min(limit.rlim_max);
            if libc::setrlimit(libc::RLIMIT_NOFILE, &limit) != 0 {
                eprintln!("galaius-desktop: the open files stay at the system's own limit");
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_page_that_ends_comes_back_and_one_that_keeps_ending_is_said_never_left_empty() {
        let (mut ended, start) = (Ended::default(), Instant::now());
        let at = |seconds| start + Duration::from_secs(seconds);
        assert_eq!([0, 1, 2].map(|second| ended.next(at(second))), [Next::Page, Next::Page, Next::Page]);
        assert_eq!([3, 4, 5].map(|second| ended.next(at(second))), [Next::Card, Next::Card, Next::Card]);
        assert_eq!(ended.next(at(6)), Next::Quit);
        ended.forget();
        assert_eq!(ended.next(at(7)), Next::Page);
        // Hours apart, each one brings the page back.
        assert_eq!([4_000, 8_000, 12_000, 16_000].map(|second| ended.next(at(second))), [Next::Page, Next::Page, Next::Page, Next::Page]);
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn the_open_files_are_raised_as_far_as_the_system_lets() {
        more_files();
        let mut limit = libc::rlimit { rlim_cur: 0, rlim_max: 0 };
        // SAFETY: writes `limit` alone.
        assert_eq!(unsafe { libc::getrlimit(libc::RLIMIT_NOFILE, &mut limit) }, 0);
        assert!(limit.rlim_cur >= limit.rlim_max.min(65_536));
    }
}
