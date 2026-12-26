//! When the runs' relays may send, together: one file they each read and write under its lock.
//!
//! What is sent is spread at `rate`, which follows the line: it falls while bytes wait in it (their round trip grows over the
//! shortest known to the same place) and climbs back to the budget once they no longer do.  So the runs give way to whatever
//! else the computer uploads, which no fixed share would.
//!
//! Who goes first is a `Turn`: a piece waits while one of an earlier turn does, and among those of one turn while a connection
//! silent for longer does.  Nothing is reserved ahead, so what the person sends waits for one piece at most, however many the
//! agents have ready.
//!
//! No connection is left silent (`LONGEST`), and what opens one or begins a request never waits (`OPENS`): a server gives up a
//! connection whose handshake or first lines do not come.  2026-12-26: a model vendor's closes after 15 s, and behind ten runs on
//! a phone's line that was most of them.

use std::collections::HashMap;
use std::fs::File;
use std::io::{Read, Seek, Write};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use rustix::fs::{flock, FlockOperation};
use rustix::time::{clock_gettime, ClockId};
use serde::{Deserialize, Serialize};

const MILLI: u64 = 1_000_000;
/// What may leave at once after a silence, in time at the current rate.
const BURST: u64 = 100 * MILLI;
/// How often the rate moves, whoever looks.
const LOOK: u64 = 250 * MILLI;
/// Bytes waiting longer than this in the line, or than its own shortest trip where that is longer, are too many.
const WAITS_US: u64 = 60_000;
/// The runs keep this part of the budget whatever the line says: enough for ten at once to each be heard every few seconds.
const FLOOR: u64 = 2;
/// A place's shortest round trip is learnt anew after this long: routes change.
const KNOWN: u64 = 3_600_000 * MILLI;
/// No honest file is this far ahead: it is another boot's.
const AHEAD: u64 = 600_000 * MILLI;
const PLACES: usize = 64;
/// How long the shared file is waited for.
const HELD: Duration = Duration::from_secs(1);
/// A piece told when to ask again is waited for this long after; those of a later turn hold until then.
const LATE: u64 = 20 * MILLI;
/// What waits behind others still sends one piece this often: a connection that sends nothing is given up by its server.
const AT_LEAST: u64 = 2_000 * MILLI;
/// Held or not, what can wait takes no more than this part of the rate from those it waits behind: its pieces are large, and one
/// every two seconds was the whole of a phone's line (2026-12-26).
const SHARE: u64 = 5;
/// A connection silent this long goes with the first, by a `CRUMB`: enough to be heard, too little to take the others' line.
const LONGEST: u64 = 5_000 * MILLI;
const CRUMB: usize = 1_400;
/// What a connection sends as it opens, or once its program was silent this long (a request begins), leaves at once: a handshake,
/// the first lines of a request.
const OPENS: usize = 8 * 1024;
const BEGINS: Duration = Duration::from_secs(1);
/// Those who wait at once; beyond, one is only not known to the others.
const WAITING: usize = 512;

/// Whose bytes go first.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Turn {
    /// The person's own conversations.
    Person,
    /// The runs their agents started.
    Agents,
    /// What can wait: a repository going up, a copy kept elsewhere.
    Last,
}

const TURNS: usize = 3;

/// One connection's place among those that send.
#[derive(Debug, Clone)]
pub struct Sender {
    turn: Turn,
    id: u64,
    /// When it last sent, nanoseconds since the computer started; what it may still send as an opening.
    sent: u64,
    opens: usize,
}

impl Sender {
    pub fn new(turn: Turn) -> Self {
        static MADE: AtomicU64 = AtomicU64::new(0);
        Self { turn, id: u64::from(std::process::id()) << 32 | MADE.fetch_add(1, Ordering::Relaxed) & 0xffff_ffff, sent: now(), opens: OPENS }
    }

    /// Its program said nothing for `silence`, then something.
    pub fn spoke(&mut self, silence: Duration) {
        if silence >= BEGINS {
            (self.opens, self.sent) = (OPENS, now());
        }
    }
}

/// Who waits for the line: since when it is silent, and until when it is waited for.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
struct Waiter {
    id: u64,
    turn: usize,
    sent: u64,
    until: u64,
}

#[derive(Debug, Default, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
struct State {
    /// When the next byte may leave, and when the rate was last looked at (nanoseconds since the computer started).
    next: u64,
    looked: u64,
    /// Bytes a second.
    rate: u64,
    /// Who waits, and when a piece of each turn last left.
    waiting: Vec<Waiter>,
    left: [u64; TURNS],
    /// The bytes of the last piece that can wait.
    last: u64,
    /// The shortest round trip to each place, in microseconds, and when it was read.
    shortest: HashMap<String, (u64, u64)>,
}

impl State {
    /// How many of the `bytes` `sender` has leave `now`, or how long until it asks again.
    fn take(&mut self, sender: &mut Sender, bytes: usize, budget: u64, now: u64) -> Result<usize, Duration> {
        self.settle(budget, now);
        self.waiting.retain(|waiter| waiter.until >= now && waiter.id != sender.id);
        let turn = sender.turn as usize;
        let mut granted = bytes;
        if sender.opens > 0 {
            granted = bytes.min(sender.opens);
            sender.opens -= granted;
        } else {
            let mine = self.place(turn, sender.sent, now);
            let ahead = self.waiting.iter().any(|waiter| self.place(waiter.turn, waiter.sent, now) < mine);
            if self.next > now || ahead {
                let from = self.next.max(now + if ahead { LATE / 2 } else { 0 });
                if self.waiting.len() < WAITING {
                    self.waiting.push(Waiter { id: sender.id, turn, sent: sender.sent, until: from + LATE });
                }
                return Err(Duration::from_nanos(from - now));
            }
            if turn == Turn::Agents as usize && self.waiting.iter().any(|waiter| waiter.turn < turn) && now.saturating_sub(sender.sent) >= LONGEST {
                granted = bytes.min(CRUMB);
            }
        }
        (self.left[turn], sender.sent) = (now, now);
        if turn == Turn::Last as usize {
            self.last = granted as u64;
        }
        self.next = self.next.max(now.saturating_sub(BURST)) + granted as u64 * 1_000 * MILLI / self.rate;
        Ok(granted)
    }

    /// Where who last sent at `sent` stands: its turn, the first when nothing of its turn left for `AT_LEAST` or it is silent for
    /// `LONGEST`; then the longest silent.
    fn place(&self, turn: usize, sent: u64, now: u64) -> (usize, u64) {
        let last = turn == Turn::Last as usize;
        let after = if last { AT_LEAST.max(self.last * SHARE * 1_000 * MILLI / self.rate.max(1)) } else { AT_LEAST };
        let held = now.saturating_sub(self.left[turn]) >= after || !last && now.saturating_sub(sent) >= LONGEST;
        (if held { 0 } else { turn }, sent)
    }

    fn settle(&mut self, budget: u64, now: u64) {
        if self.next > now + AHEAD || self.looked > now {
            *self = Self::default();
        }
        self.rate = if self.rate == 0 { budget } else { self.rate.clamp((budget / FLOOR).max(1), budget) };
    }

    /// Bytes to `place` came back after `trip` microseconds, give or take `sway`: a line whose trips vary by themselves (a phone's)
    /// is not a full one.
    fn heard(&mut self, place: &str, (trip, sway): (u64, u64), budget: u64, now: u64) {
        self.settle(budget, now);
        let known = self.shortest.get(place).filter(|(_, read)| now.saturating_sub(*read) < KNOWN).map(|(shortest, _)| *shortest);
        if known.is_none_or(|shortest| trip < shortest) {
            if self.shortest.len() >= PLACES {
                self.shortest.clear();
            }
            self.shortest.insert(place.to_owned(), (trip, now));
        }
        if now.saturating_sub(self.looked) < LOOK {
            return;
        }
        self.looked = now;
        let waits = trip.saturating_sub(known.unwrap_or(trip)) > WAITS_US.max(known.unwrap_or(0)) + 2 * sway;
        self.rate = if waits { self.rate * 17 / 20 } else { self.rate + budget / 40 }.clamp((budget / FLOOR).max(1), budget);
    }
}

fn now() -> u64 {
    let since = clock_gettime(ClockId::Boottime);
    since.tv_sec as u64 * 1_000 * MILLI + since.tv_nsec as u64
}

#[derive(Debug, Clone)]
pub struct Budget {
    path: PathBuf,
    /// Bytes a second.
    limit: u64,
}

impl Budget {
    pub fn new(folder: &Path, kbit: u64) -> Self {
        Self { path: folder.join("uploads.json"), limit: (kbit * 1_000 / 8).max(1) }
    }

    /// Waits until some of `sender`'s `bytes` may leave; how many.  A budget nobody can read holds nobody back.
    pub fn take(&self, sender: &mut Sender, bytes: usize) -> usize {
        loop {
            match self.with(|state| state.take(sender, bytes, self.limit, now())) {
                Ok(Err(wait)) => std::thread::sleep(wait),
                Ok(Ok(granted)) => return granted,
                Err(_) => return bytes,
            }
        }
    }

    /// As one program of the `turn` after another asks, each for a piece it sends whole: no connection of theirs is known here.
    pub fn await_turn(&self, turn: Turn, bytes: usize) {
        let mut sender = Sender { turn, id: turn as u64, sent: 0, opens: 0 };
        while let Ok(Err(wait)) = self.with(|state| {
            sender.sent = state.left[turn as usize].max(now().saturating_sub(LONGEST - 1));
            state.take(&mut sender, bytes, self.limit, now())
        }) {
            std::thread::sleep(wait);
        }
    }

    pub fn heard(&self, place: &str, trip: (u64, u64)) {
        let _ = self.with(|state| state.heard(place, trip, self.limit, now()));
    }

    fn with<T>(&self, act: impl FnOnce(&mut State) -> T) -> std::io::Result<T> {
        let open = || File::options().read(true).write(true).create(true).truncate(false).mode(0o600).open(&self.path);
        let mut file = open().or_else(|_| {
            std::fs::DirBuilder::new().recursive(true).mode(0o700).create(self.path.parent().unwrap_or(Path::new("/")))?;
            open()
        })?;
        // Whoever holds it does for microseconds; one stopped as it did would silence every run: past `HELD` this one goes without.
        let until = Instant::now() + HELD;
        while let Err(busy) = flock(&file, FlockOperation::NonBlockingLockExclusive) {
            if busy != rustix::io::Errno::WOULDBLOCK && busy != rustix::io::Errno::INTR || Instant::now() > until {
                return Err(busy.into());
            }
            std::thread::sleep(Duration::from_millis(1));
        }
        let mut text = String::new();
        // One written halfway by a process that was killed, or by another version: begun again.
        let mut state: State = file.read_to_string(&mut text).ok().and_then(|_| serde_json::from_str(&text).ok()).unwrap_or_default();
        let said = act(&mut state);
        file.rewind()?;
        file.set_len(0)?;
        file.write_all(&serde_json::to_vec(&state)?)?;
        Ok(said)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const SECOND: u64 = 1_000 * MILLI;
    const LIMIT: u64 = 100_000;

    fn sender(turn: Turn, id: u64, sent: u64) -> Sender {
        Sender { turn, id, sent, opens: 0 }
    }

    /// Pieces of 10 kB, a tenth of a second each: when each of `asked`, a connection each, leaves, in tenths since the start, each asking
    /// again as told.
    fn sent(asked: &[(Turn, usize)], within: u64) -> Vec<(Turn, u64)> {
        let (mut state, start, mut sent) = (State::default(), 1_000 * SECOND, Vec::new());
        state.left = [start; TURNS];
        let mut waiting: Vec<(u64, Sender, usize)> = asked.iter().enumerate().rev().map(|(id, (turn, pieces))| (start, sender(*turn, id as u64, start), *pieces * 10_000)).collect();
        // Whoever asks again first goes first; at the same moment, the last named: the worst order for the first.
        while let Some(at) = (0..waiting.len()).min_by_key(|at| waiting[*at].0).filter(|at| waiting[*at].0 < start + within) {
            let (now, who, bytes) = &mut waiting[at];
            match state.take(who, 10_000.min(*bytes), LIMIT, *now) {
                Err(wait) => *now += wait.as_nanos() as u64,
                Ok(granted) => {
                    sent.push((who.turn, (*now - start) / (SECOND / 10)));
                    *bytes -= granted;
                    waiting.retain(|(.., left)| *left > 0);
                }
            }
        }
        sent
    }

    #[test]
    fn what_is_asked_together_leaves_at_the_rate() {
        assert_eq!(sent(&[(Turn::Agents, 1); 4], SECOND).iter().map(|(_, at)| *at).collect::<Vec<_>>(), [0, 0, 1, 2]);
        // A silence is not saved up beyond a burst.
        let (mut state, start) = (State::default(), 1_000 * SECOND);
        let mut take = |at: u64| state.take(&mut sender(Turn::Agents, 1, at), 10_000, LIMIT, at).map_err(|wait| wait.as_millis());
        assert_eq!([take(start), take(start + 60 * SECOND), take(start + 60 * SECOND), take(start + 60 * SECOND)], [Ok(10_000), Ok(10_000), Ok(10_000), Err(100)]);
    }

    #[test]
    fn the_person_goes_first_then_the_agents_and_none_stops() {
        let asked = [(Turn::Person, 30), (Turn::Agents, 100), (Turn::Agents, 100), (Turn::Last, 100)];
        let sent = sent(&asked, 8 * SECOND);
        let of = |turn: Turn, from: u64, to: u64| sent.iter().filter(|(whose, at)| *whose == turn && (from..to).contains(at)).count();
        // All three seconds are the person's, but the pieces that left before it asked and one of each other turn every two seconds.
        assert!(of(Turn::Person, 0, 36) == 30, "{sent:?}");
        assert!((1..=3).contains(&of(Turn::Agents, 1, 30)) && (1..=2).contains(&of(Turn::Last, 1, 30)), "{sent:?}");
        assert!(of(Turn::Agents, 40, 80) >= 36 && (1..=3).contains(&of(Turn::Last, 40, 80)), "{sent:?}");
    }

    /// `asks`: who asks, for how much, how late after it was told.  At `rate`, for `seconds`: the bytes each sent and its longest silence.
    fn over(rate: u64, seconds: u64, asks: &[(Turn, usize, u64)]) -> Vec<(u64, u64)> {
        let (mut state, start) = (State::default(), 1_000 * SECOND);
        let mut asks: Vec<_> = asks.iter().enumerate().map(|(id, (turn, bytes, late))| (start, sender(*turn, id as u64, start), *bytes, *late)).collect();
        let mut said = vec![(0, 0); asks.len()];
        while let Some((at, who, bytes, late)) = asks.iter_mut().min_by_key(|(at, ..)| *at).filter(|(at, ..)| *at < start + seconds * SECOND) {
            let before = who.sent;
            let told = state.take(who, *bytes, rate, *at);
            if let Ok(granted) = told {
                let (sent, silent) = &mut said[who.id as usize];
                (*sent, *silent) = (*sent + granted as u64, (*silent).max(*at - before));
            }
            *at += *late + told.map_or_else(|wait| wait.as_nanos() as u64, |_| 0);
        }
        said
    }

    #[test]
    fn on_a_slow_line_no_run_falls_silent_and_a_copy_takes_little_from_them() {
        // The least a budget of 400 kbit/s falls to, ten runs that never stop and a copy of 24 kB pieces asked for by a program each.
        let mut asks = vec![(Turn::Agents, 8 * 1024, MILLI); 10];
        asks.push((Turn::Last, 24 * 1024, 15 * MILLI));
        let said = over(25_000, 600, &asks);
        let (copy, runs) = said.split_last().unwrap();
        assert!(runs.iter().all(|(_, silent)| *silent < 6 * SECOND), "{said:?}");
        let (least, most) = (runs.iter().min().unwrap().0, runs.iter().max().unwrap().0);
        assert!(least * 10 > most * 9, "each its share: {said:?}");
        assert!((1..=runs.iter().map(|(sent, _)| sent).sum::<u64>() / 3).contains(&copy.0), "{said:?}");
    }

    #[test]
    fn what_can_wait_has_the_line_once_nobody_else_does() {
        let said = over(100_000, 60, &[(Turn::Last, 24 * 1024, 15 * MILLI)]);
        assert!(said[0].0 > 5_000_000, "{said:?}");
    }

    #[test]
    fn what_opens_a_connection_or_begins_a_request_never_waits() {
        let (mut state, now) = (State::default(), 1_000 * SECOND);
        state.settle(12_500, now);
        state.next = now + 60 * SECOND;
        let mut new = Sender { opens: OPENS, ..sender(Turn::Agents, 7, now) };
        assert_eq!([1_800, 80, 10_000].map(|bytes| state.take(&mut new, bytes, 12_500, now)), [Ok(1_800), Ok(80), Ok(OPENS - 1_880)]);
        assert!(state.take(&mut new, 100, 12_500, now).is_err());
        new.spoke(Duration::from_millis(900));
        assert!(state.take(&mut new, 100, 12_500, now).is_err(), "a request going on is not one that begins");
        new.spoke(BEGINS);
        new.sent = now;
        assert_eq!(state.take(&mut new, 100, 12_500, now), Ok(100));
    }

    #[test]
    fn it_gives_way_while_the_line_is_full_and_comes_back() {
        let (mut state, mut now) = (State::default(), 1_000 * SECOND);
        let mut hear = |state: &mut State, trip: u64, times: usize| {
            for _ in 0..times {
                now += LOOK;
                state.heard("vendor", (trip, 0), LIMIT, now);
            }
            state.rate
        };
        assert_eq!(hear(&mut state, 20_000, 1), LIMIT);
        assert!(hear(&mut state, 300_000, 3) < LIMIT * 8 / 10);
        assert_eq!(hear(&mut state, 300_000, 100), LIMIT / FLOOR);
        assert!(hear(&mut state, 30_000, 4) > LIMIT / FLOOR);
        assert_eq!(hear(&mut state, 30_000, 100), LIMIT);
        // Looked at by many at once, it moves once.
        let looked = state.looked;
        for _ in 0..10 {
            state.heard("vendor", (300_000, 0), LIMIT, looked + LOOK);
        }
        assert_eq!(state.rate, LIMIT * 17 / 20);
        // A phone's line: its trips vary by themselves, it is full only once they grow beyond that.
        let mut phone = State::default();
        for at in 0..100 {
            phone.heard("vendor", (200_000 + at % 5 * 90_000, 170_000), LIMIT, 2_000 * SECOND + at * LOOK);
        }
        assert_eq!(phone.rate, LIMIT);
        phone.heard("vendor", (900_000, 170_000), LIMIT, 3_000 * SECOND);
        assert!(phone.rate < LIMIT);
    }

    #[test]
    fn a_file_of_another_boot_or_torn_starts_again() {
        let folder = tempfile::tempdir().unwrap();
        let budget = Budget::new(folder.path(), 800);
        for text in ["{\"next\": 18446744073709551000, \"rate\": 1}", "{\"next\": 1", "", "[]"] {
            std::fs::write(&budget.path, text).unwrap();
            assert_eq!(budget.with(|state| state.take(&mut sender(Turn::Last, 1, now()), 1_000, budget.limit, now())).unwrap(), Ok(1_000), "{text}");
        }
    }

    #[test]
    fn a_process_stopped_as_it_held_the_file_silences_nobody() {
        let folder = tempfile::tempdir().unwrap();
        let budget = Budget::new(folder.path(), 800);
        budget.await_turn(Turn::Agents, 1);
        let held = File::open(&budget.path).unwrap();
        flock(&held, FlockOperation::LockExclusive).unwrap();
        let (started, mut who) = (Instant::now(), sender(Turn::Agents, 1, now()));
        assert_eq!(budget.take(&mut who, 5_000), 5_000);
        assert!((HELD..HELD * 5).contains(&started.elapsed()), "{:?}", started.elapsed());
    }

    #[test]
    fn two_relays_share_it() {
        let folder = tempfile::tempdir().unwrap();
        let budget = Budget::new(&folder.path().join("made"), 800);
        let started = Instant::now();
        std::thread::scope(|threads| {
            for _ in 0..2 {
                threads.spawn(|| (0..5).for_each(|_| budget.await_turn(Turn::Agents, 5_000)));
            }
        });
        // 50 kB at 100 kB/s, less the burst and the last piece, whose time is after it left; a busy computer takes longer.
        assert!((Duration::from_millis(330)..Duration::from_secs(10)).contains(&started.elapsed()), "{:?}", started.elapsed());
    }
}
