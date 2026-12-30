//! The page's own process ended (a crash, the memory or the open files it may hold used up): the window never stays empty.
//! WebKitGTK draws nothing more in a view whose process ended, and starts no other by itself.

use std::time::{Duration, Instant};

/// Within how long the ends of the page's process are counted together.
const TOGETHER: Duration = Duration::from_secs(60);
/// How many of them bring the page back by itself; past it the app's own card says so, with a press to try again.
const AGAIN: usize = 3;
/// How many times that card itself may end before the app ends too, rather than stay empty.
const CARDS: usize = 3;
/// How long a page has to answer nothing before its process is ended as one that ended by itself is, and the page comes
/// back. A busy computer makes a page many seconds late without it being stuck (2026-12-29: a load of 46 on 12 processors).
pub const HUNG: Duration = Duration::from_secs(60);
/// How often a page whose web view says nothing of it is asked whether it still answers (Linux), while its window shows.
#[cfg(any(target_os = "linux", test))]
pub const ASKS: Duration = Duration::from_secs(5);
/// How late a look may come and still count: later, this program's own loop was not served either, and its look says
/// nothing of the page.
#[cfg(any(target_os = "linux", test))]
const LATE: Duration = Duration::from_secs(1);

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

/// What a look at the page finds (`Stuck::look`).
#[cfg(any(target_os = "linux", test))]
#[derive(Debug, PartialEq, Eq)]
pub enum Look {
    /// The page is asked whether it answers.
    Ask,
    Wait,
    /// It is stuck: its process is ended.
    End,
    /// It is stuck over words he typed that the page does not keep: he is asked, and it is never ended by itself.
    Question,
}

/// Why a stuck page is not ended.
#[cfg(any(target_os = "linux", test))]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Held {
    /// A window of the page's own waits on him (its question, a file to choose): the page waits with it.
    Window,
    /// A box of the page holds words he typed that the page does not keep.
    Words,
}

/// The question the page was asked and has not answered yet: when it was last looked at, how long each of its
/// processes had been at work by then (`worked`), and for how long it has counted as stuck.
#[cfg(any(target_os = "linux", test))]
#[derive(Debug)]
struct Asked {
    looked: Instant,
    worked: Vec<(u32, Duration)>,
    stuck: Duration,
}

/// A page stuck in a script of its own, told from one that is only slow. The time between two looks counts as stuck
/// only when the look came on time (this program's loop was served: the computer was not the one late) and the page's
/// main thread was at work for three quarters of it: running, or waiting for a processor, which on a busy computer is
/// most of a stuck script's time. A page waiting for the disk, the network or another program is not at work; one that
/// is only late answers between two looks, and is counted from none.
#[cfg(any(target_os = "linux", test))]
#[derive(Debug, Default)]
pub struct Stuck(Option<Asked>);

#[cfg(any(target_os = "linux", test))]
impl Stuck {
    /// One look, every `ASKS`. `shows`: its window is on screen; `held`: why it would not be ended now; `worked`: how
    /// long each page process has been at work so far, read only while a question is left without answer. Stuck over
    /// his words, he is asked, and again only after as long of the same.
    pub fn look(&mut self, now: Instant, shows: bool, held: Option<Held>, worked: impl FnOnce() -> Vec<(u32, Duration)>) -> Look {
        let Some(asked) = &mut self.0 else {
            if shows {
                self.0 = Some(Asked { looked: now, worked: Vec::new(), stuck: Duration::ZERO });
                return Look::Ask;
            }
            return Look::Wait;
        };
        let (since, before) = (now.duration_since(asked.looked), std::mem::replace(&mut asked.worked, worked()));
        asked.looked = now;
        let at_work = asked.worked.iter().filter_map(|(page, now)| Some(now.saturating_sub(before.iter().find(|(was, _)| was == page)?.1))).max().unwrap_or_default();
        if since <= ASKS + LATE && at_work * 4 >= since * 3 {
            asked.stuck += since;
        }
        match held {
            _ if asked.stuck < HUNG => Look::Wait,
            Some(Held::Window) => Look::Wait,
            Some(Held::Words) => {
                asked.stuck = Duration::ZERO;
                Look::Question
            }
            None => {
                self.0 = None;
                Look::End
            }
        }
    }

    /// He is being asked about it: nothing counts until he has answered, and it is counted from none after.
    pub fn asking(&mut self, now: Instant) {
        if let Some(asked) = &mut self.0 {
            (asked.looked, asked.stuck) = (now, Duration::ZERO);
            asked.worked.clear();
        }
    }

    /// The page answered: it is asked again at the next look.
    pub fn answered(&mut self) {
        self.0 = None;
    }
}

/// How long the main thread (where a page's scripts run) of each of this program's page processes has been at work: on a
/// processor, or waiting for one. A system that does not say it gives none, and no page is ended there.
#[cfg(target_os = "linux")]
pub fn worked() -> Vec<(u32, Duration)> {
    // Its name and its parent.
    let stat = |pid: u32| {
        let stat = std::fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
        let (name, rest) = stat.split_once('(')?.1.rsplit_once(')')?;
        Some((name.starts_with("WebKitWebProces"), rest.split_whitespace().nth(1)?.parse::<u32>().ok()?))
    };
    // Started by this program, straight or through the web view's own sandbox.
    let ours = |mut pid: u32| {
        for _ in 0..8 {
            match stat(pid) {
                Some((_, parent)) if parent == std::process::id() => return true,
                Some((_, parent)) if parent > 1 => pid = parent,
                _ => return false,
            }
        }
        false
    };
    // The system's own count for one thread: nanoseconds on a processor, then nanoseconds waiting for one.
    let at_work = |pid: u32| {
        let said = std::fs::read_to_string(format!("/proc/{pid}/task/{pid}/schedstat")).ok()?;
        let mut said = said.split_whitespace().map(|count| count.parse::<u64>().ok());
        Some(Duration::from_nanos(said.next()?? + said.next()??))
    };
    let Ok(running) = std::fs::read_dir("/proc") else { return Vec::new() };
    running
        .filter_map(|entry| entry.ok()?.file_name().to_str()?.parse::<u32>().ok())
        .filter(|pid| stat(*pid).is_some_and(|(page, _)| page) && ours(*pid))
        .filter_map(|pid| Some((pid, at_work(pid)?)))
        .collect()
}

/// A page that answers nothing more, where the web view only says so again and again for as long as it lasts (WebView2).
#[cfg(any(windows, test))]
#[derive(Debug, Default)]
pub struct Hung(Option<(Instant, Instant)>);

#[cfg(any(windows, test))]
impl Hung {
    /// The web view said at `now` that the page does not answer: whether it has not for `HUNG` on end. Said again only
    /// after `HUNG`, it had answered in between.
    pub fn said(&mut self, now: Instant) -> bool {
        let since = self.0.filter(|(_, last)| now.duration_since(*last) < HUNG).map_or(now, |(since, _)| since);
        self.0 = (now.duration_since(since) < HUNG).then_some((since, now));
        self.0.is_none()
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

    #[test]
    fn a_page_that_answers_nothing_more_is_ended_once_it_has_lasted_and_one_that_answered_in_between_is_left() {
        let (mut hung, start) = (Hung::default(), Instant::now());
        let at = |seconds| start + Duration::from_secs(seconds);
        // Said every few seconds while it lasts: ended once, at `HUNG`, then counted from none.
        let said: Vec<u64> = (0..=14).map(|look| look * 5).filter(|second| hung.said(at(*second))).collect();
        assert_eq!(said, [60]);
        // It answered for longer than `HUNG` in between: each of these is a first word.
        assert_eq!([200, 300, 400].map(|second| hung.said(at(second))), [false, false, false]);
        let said: Vec<u64> = (0..=12).map(|look| 400 + look * 5).filter(|second| hung.said(at(*second))).collect();
        assert_eq!(said, [460]);
    }

    /// Looks every `every` seconds from `from`, `looks` times, the page's process having been at work for `at_work` of
    /// each second: the seconds at which something was done about the page, and what.
    fn ends(stuck: &mut Stuck, start: Instant, from: u64, every: u64, looks: u64, at_work: f64, held: Option<Held>) -> Vec<(u64, Look)> {
        (1..=looks)
            .map(|look| from + look * every)
            .map(|second| (second, stuck.look(start + Duration::from_secs(second), true, held, || vec![(7, Duration::from_secs_f64(second as f64 * at_work))])))
            .filter(|(_, look)| *look != Look::Wait)
            .collect()
    }

    #[test]
    fn a_page_slowed_but_not_stuck_is_left_alone_and_one_stuck_in_a_script_is_ended() {
        let (mut stuck, start) = (Stuck::default(), Instant::now());
        // Asked only while its window shows; answered, it is asked again.
        assert_eq!(stuck.look(start, false, None, Vec::new), Look::Wait);
        assert_eq!(stuck.look(start, true, None, Vec::new), Look::Ask);
        // Slowed, on a busy computer: at work all the time, and each answer comes 45 s late, for ten minutes.
        for late in 0..12 {
            assert!(ends(&mut stuck, start, late * 50, 5, 9, 1.0, None).is_empty());
            stuck.answered();
            assert_eq!(stuck.look(start + Duration::from_secs(late * 50 + 50), true, None, Vec::new), Look::Ask);
        }
        // Ten minutes without an answer, waiting on something else than a processor (the disk, the network): left alone.
        assert!(ends(&mut stuck, start, 600, 5, 120, 0.25, None).is_empty());
        // At work, but this program's own looks come late: the computer is the one late.
        assert!(ends(&mut stuck, start, 1200, 9, 60, 1.0, None).is_empty());
        stuck.answered();
        // Stuck in a script: the first look after the question only reads how long it had worked, twelve more count 60 s.
        assert_eq!(stuck.look(start + Duration::from_secs(2000), true, None, Vec::new), Look::Ask);
        assert_eq!(ends(&mut stuck, start, 2000, 5, 13, 1.0, None), [(2065, Look::End)]);
        // A window of the page's own waits on him: the page waits with it, and is ended once it has closed.
        assert_eq!(stuck.look(start + Duration::from_secs(3000), true, None, Vec::new), Look::Ask);
        assert!(ends(&mut stuck, start, 3000, 5, 60, 1.0, Some(Held::Window)).is_empty());
        assert_eq!(ends(&mut stuck, start, 3300, 5, 1, 1.0, None), [(3305, Look::End)]);
    }

    #[test]
    fn a_page_stuck_over_words_it_does_not_keep_is_never_ended_by_itself_and_he_is_asked() {
        let (mut stuck, start) = (Stuck::default(), Instant::now());
        assert_eq!(stuck.look(start, true, Some(Held::Words), Vec::new), Look::Ask);
        // Asked after the same 60 s, then only after another 60 s of the same, for as long as it lasts: never ended.
        assert_eq!(ends(&mut stuck, start, 0, 5, 40, 1.0, Some(Held::Words)), [(65, Look::Question), (125, Look::Question), (185, Look::Question)]);
        // While the question is open nothing counts, however long he takes; « wait » answered, 60 s more ask again.
        (201..=500).for_each(|second| stuck.asking(start + Duration::from_secs(second)));
        assert_eq!(ends(&mut stuck, start, 500, 5, 13, 1.0, Some(Held::Words)), [(565, Look::Question)]);
        // The words are gone (sent, or kept since): the page is ended as any stuck one.
        assert_eq!(ends(&mut stuck, start, 565, 5, 12, 1.0, None), [(625, Look::End)]);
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
