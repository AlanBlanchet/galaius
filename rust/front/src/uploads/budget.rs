//! When the runs' relays may send, together: one file they each read and write under its lock.
//!
//! What is sent is spread at `rate`, which follows the line: once it delivers less than it is given, or even its quickest round trip of
//! the last second is far over the shortest known to the same place, the rate falls under what was delivered, so what waits drains; it
//! climbs, to the budget at most, while trips are near the shortest, and stays between the two: a phone's vary by themselves.  So the runs give way to whatever else the computer uploads, which no fixed share would,
//! and a line slower than the budget is never filled.  But each keeps what its request needs (`NEEDS`), up to half of all the computer
//! sends: on a line others keep full, giving way without end is losing every request.  Another line (its way out changed) is learnt anew.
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
use std::hash::{Hash, Hasher};
use std::io::{Read, Seek, Write};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use rustix::fs::{flock, FlockOperation};
use rustix::time::{clock_gettime, ClockId};
use serde::{Deserialize, Serialize};

use super::relay::PIECE;

const MILLI: u64 = 1_000_000;
/// What may leave at once after a silence, in time at the current rate.
const BURST: u64 = 100 * MILLI;
/// How long the line is looked at before the rate moves: what it delivered meanwhile, its quickest round trip.
const LOOK: u64 = 1_000 * MILLI;
/// Trips this much over the shortest, or that shortest again where it is longer, may be bytes waiting in the line: no more than now.
/// `FAR` times that, or a second where that is less, they are.
const WAITS_US: u64 = 60_000;
/// Bytes a second the runs keep whatever the line says: a few words each, not to be given up.
const LEAST: u64 = 8_000;
/// Bytes a second each connection that waits keeps, up to half of what the computer sends, however full the line: a request of 900 kB
/// is there in three minutes, its CLI's shortest wait for an answer.
const NEEDS: u64 = 6_000;
const FAR: u64 = 4;
const FAR_US: u64 = 1_000_000;
/// What the line carried when it was last full is come back to at once and passed slowly, for as long as that says something of it.
const REMEMBERED: u64 = 60_000 * MILLI;
/// How many looks the line's deliveries are weighed over, against what it was given: what is under way at each look is neither.
const WEIGHED: u64 = 4;
/// Bytes a second a line not known yet is begun at: what a phone's carries, doubled every three seconds until it is first full.
const BEGUN: u64 = 20_000;
/// A place's shortest round trip is learnt anew after this long: routes change.
const KNOWN: u64 = 600_000 * MILLI;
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
/// Silent this long, that crumb leaves whatever was let go before it: many that open together book the line for longer.
const TOO_LONG: u64 = 2 * LONGEST;
/// What a connection sends as it opens, or once its program was silent this long (a request begins), leaves at once: a handshake,
/// and the whole first record of a request, 16 kB, for its server reads no line of it before its last byte (2026-12-27: with 8 kB
/// of it let go, the rest came too late to the vendor, which closed).
const OPENS: usize = 20 * 1024;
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
    /// The line it is the rate of (`line`).
    line: u64,
    /// The bytes the line was given and those it delivered, each look before the last one counting less, the time they took, and the
    /// least a round trip was over its place's shortest since `looked`, with that shortest.
    given: u64,
    delivered: u64,
    took: u64,
    /// The bytes the whole computer sent on that line in that time, weighed as they are, and its count of them at `looked`.
    whole: u64,
    sent: u64,
    /// What the line carried when it was last found full, and when.
    top: u64,
    full: u64,
    over: Option<(u64, u64)>,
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
            let too_long = if sender.turn == Turn::Last { u64::MAX } else { sender.sent + TOO_LONG };
            if now >= too_long && self.next > now {
                granted = bytes.min(CRUMB);
            } else if self.next > now || ahead {
                let from = self.next.max(now + if ahead { LATE / 2 } else { 0 }).min(too_long.max(now + LATE / 2));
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
    /// `LONGEST`; then the longest silent.  Never more to the one begun first: the others fell silent for longer than their server waits.
    fn place(&self, turn: usize, sent: u64, now: u64) -> (usize, u64) {
        let last = turn == Turn::Last as usize;
        let after = if last { AT_LEAST.max(self.last * SHARE * 1_000 * MILLI / self.rate.max(1)) } else { AT_LEAST };
        let held = now.saturating_sub(self.left[turn]) >= after || !last && now.saturating_sub(sent) >= LONGEST;
        (if held { 0 } else { turn }, sent)
    }

    fn settle(&mut self, budget: u64, now: u64) {
        if self.next > now + AHEAD || self.looked > now {
            *self = Self { line: self.line, ..Self::default() };
        }
        self.rate = if self.rate == 0 { BEGUN } else { self.rate }.clamp(LEAST.min(budget), budget);
    }

    /// The computer is on `line`: another than the last one is learnt anew.
    fn on(&mut self, line: u64) {
        if self.line != line {
            *self = Self { line, waiting: std::mem::take(&mut self.waiting), left: self.left, last: self.last, ..Self::default() };
        }
    }

    /// Bytes to `place` came back after `trip` microseconds: `given` more left, `delivered` more arrived.  The computer has sent `sent`
    /// on the line since it was up, 0 where that is not known.
    fn heard(&mut self, place: &str, trip: u64, (given, delivered): (u64, u64), sent: u64, budget: u64, now: u64) {
        self.settle(budget, now);
        let known = self.shortest.get(place).filter(|(_, read)| now.saturating_sub(*read) < KNOWN).map(|(shortest, _)| *shortest);
        if known.is_none_or(|shortest| trip < shortest) {
            if self.shortest.len() >= PLACES {
                self.shortest.clear();
            }
            self.shortest.insert(place.to_owned(), (trip, now));
        }
        let shortest = known.map_or(trip, |known| known.min(trip));
        self.given += given;
        self.delivered += delivered;
        self.over = Some(self.over.map_or((trip - shortest, shortest), |over| over.min((trip - shortest, shortest))));
        let looked = now.saturating_sub(self.looked);
        if looked < LOOK {
            return;
        }
        if looked > WEIGHED * LOOK {   // a silence says nothing of the line
            (self.given, self.delivered, self.whole, self.took) = (0, 0, 0, 0);
        } else {
            self.took += looked;
            self.whole += if self.sent == 0 { 0 } else { sent.saturating_sub(self.sent) };
            let carries = self.delivered * 1_000 * MILLI / self.took.max(1);
            let (over, shortest) = self.over.unwrap_or_default();
            // A piece of theirs is itself that long on a line of this rate: on a slow one, more than all a quick line may hold.
            let (own, waits) = (PIECE as u64 * 1_000_000 / self.rate, WAITS_US.max(shortest));
            let (near, far) = (waits + own, (FAR * waits).min(FAR_US.max(waits)) + own);
            if over > far || over > near && self.took > 2 * LOOK && self.delivered * 4 < self.given * 3 {
                // Looked at for too short a time, it delivered little only because nothing was under way before.
                let carries = if self.took < 3 * LOOK { carries.max(self.rate * 8 / 10) } else { carries };
                let same = now.saturating_sub(self.full) <= WEIGHED * LOOK;
                self.top = if same { self.top.min(carries.max(self.top * 9 / 10)) } else { carries };   // as it drains, a little less each time
                self.full = now;
                self.rate = self.rate.min(self.top * 7 / 10);   // under what it carries: what waits drains
            } else if over <= near {
                let known = self.top > 0 && now.saturating_sub(self.full) < REMEMBERED;
                self.rate += (self.rate / if self.top == 0 { 4 } else if !known { 12 } else if self.rate < self.top * 9 / 10 { 6 } else { 60 }).max(1);
            }
            let runs = 1 + self.waiting.iter().filter(|waiter| waiter.until >= now && waiter.turn != Turn::Last as usize).count() as u64;
            let kept = (runs * NEEDS).min(self.whole * 1_000 * MILLI / self.took.max(1) / 2).max(LEAST);
            self.rate = self.rate.clamp(kept.min(budget), budget);
            let less = |whole: u64| whole * (WEIGHED - 1) / WEIGHED;
            (self.given, self.delivered, self.whole, self.took) = (less(self.given), less(self.delivered), less(self.whole), less(self.took));
        }
        (self.looked, self.sent, self.over) = (now, sent, None);
    }
}

/// What tells the line this computer is on from another, the way out its kernel uses first, its interface and its next hop; and the
/// bytes sent on that interface, 0 where none is read.
fn line() -> (u64, u64) {
    let routes = std::fs::read_to_string("/proc/net/route").unwrap_or_default();
    let out = routes.lines().map(|line| line.split_whitespace().collect::<Vec<_>>()).filter(|line| line.get(1) == Some(&"00000000"));
    let first = out.min_by_key(|line| line.get(6).and_then(|metric| metric.parse::<u64>().ok()));
    let mut told = std::hash::DefaultHasher::new();
    first.as_ref().map(|line| (line[0].to_owned(), line[2].to_owned())).hash(&mut told);
    let sent = first.and_then(|line| {
        let counts = std::fs::read_to_string("/proc/net/dev").ok()?;
        let of = counts.lines().find_map(|counted| counted.trim_start().strip_prefix(line[0])?.strip_prefix(':'))?;
        of.split_whitespace().nth(8)?.parse().ok()
    });
    (told.finish(), sent.unwrap_or(0))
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

    /// Waits until some of `sender`'s `bytes` may leave; how many, none once nobody `wants` them.  A budget nobody can read holds nobody back.
    pub fn take(&self, sender: &mut Sender, bytes: usize, wants: impl Fn() -> bool) -> usize {
        loop {
            if !wants() {
                return 0;
            }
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

    pub fn heard(&self, place: &str, trip: u64, moved: (u64, u64)) {
        let (line, sent) = line();
        let _ = self.with(|state| {
            state.on(line);
            state.heard(place, trip, moved, sent, self.limit, now());
        });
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

    /// A line known to carry `rate`.
    fn known(rate: u64) -> State {
        State { rate, ..State::default() }
    }

    fn sender(turn: Turn, id: u64, sent: u64) -> Sender {
        Sender { turn, id, sent, opens: 0 }
    }

    /// Pieces of 10 kB, a tenth of a second each: when each of `asked`, a connection each, leaves, in tenths since the start, each asking
    /// again as told.
    fn sent(asked: &[(Turn, usize)], within: u64) -> Vec<(Turn, u64)> {
        let (mut state, start, mut sent) = (known(LIMIT), 1_000 * SECOND, Vec::new());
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
        let (mut state, start) = (known(LIMIT), 1_000 * SECOND);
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
        let (mut state, start) = (known(rate), 1_000 * SECOND);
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
        assert_eq!([1_800, 80, 30_000].map(|bytes| state.take(&mut new, bytes, 12_500, now)), [Ok(1_800), Ok(80), Ok(OPENS - 1_880)]);
        assert!(state.take(&mut new, 100, 12_500, now).is_err());
        new.spoke(Duration::from_millis(900));
        assert!(state.take(&mut new, 100, 12_500, now).is_err(), "a request going on is not one that begins");
        new.spoke(BEGINS);
        new.sent = now;
        assert_eq!(state.take(&mut new, 100, 12_500, now), Ok(100));
    }

    #[test]
    fn the_head_of_a_request_never_waits_for_the_runs_beside_it() {
        // What the CLI sends before its server can read the head: a handshake, then a whole record, the head at its start (read of
        // 2.1.358: 1,488 + 6 + 74 + 16,406 bytes).  2026-12-27: closed after 15 s with 17,963 of them there.
        let (mut state, now) = (State::default(), 1_000 * SECOND);
        state.settle(100_000, now);
        state.next = now + 60 * SECOND;
        for (silence, head) in [(Duration::ZERO, 17_974), (BEGINS, 16_406)] {
            let mut run = Sender { opens: OPENS, ..sender(Turn::Agents, 7, now) };
            run.spoke(silence);
            let mut left: usize = head;
            while left > 0 {
                left -= state.take(&mut run, left.min(8 * 1024), 100_000, now).unwrap_or_else(|wait| panic!("{left} bytes wait {wait:?}"));
            }
        }
    }

    #[test]
    fn runs_that_open_together_silence_none_under_way() {
        let (mut state, start) = (known(LEAST), 1_000 * SECOND);
        let mut run = sender(Turn::Agents, 1, start);
        for id in 0..20 {
            state.take(&mut Sender { opens: OPENS, ..sender(Turn::Agents, 10 + id, start) }, OPENS, LIMIT, start).unwrap();
        }
        let mut at = start;
        while let Err(wait) = state.take(&mut run, 8 * 1024, LIMIT, at) {
            at += wait.as_nanos() as u64;
        }
        assert!(at - start < 12 * SECOND, "silent for {} s", (at - start) / SECOND);
    }

    #[test]
    fn others_that_fill_the_line_leave_each_run_what_its_request_needs() {
        // Trips of a second and a half whatever the runs send: another program's bytes wait in a line that carries `whole`.
        for (runs, whole, kept) in [(8, 100_000, 8 * NEEDS), (3, 100_000, 3 * NEEDS), (8, 30_000, 15_000), (8, 4_000, LEAST)] {
            let (mut state, mut at) = (known(LIMIT), 1_000 * SECOND);
            state.heard("vendor", 16_000, (0, 0), 1, LIMIT, at);
            for tenths in 1..1_200 {
                at += SECOND / 10;
                state.waiting = (1..runs).map(|id| Waiter { id, turn: Turn::Agents as usize, sent: at, until: at + SECOND }).collect();
                let given = state.rate / 10;
                // Some of what they send arrives late, as on any line that loses.
                state.heard("vendor", 1_500_000, (given, given * (tenths % 3) / 2), 1 + whole / 10 * tenths, LIMIT, at);
            }
            assert!((kept * 9 / 10..=kept * 11 / 10).contains(&state.rate), "{runs} runs on {whole}: {} bytes a second", state.rate);
        }
    }

    /// A line of `carries` bytes a second whose trips take `trip` microseconds and vary by `sway`, sent what the state lets go for
    /// `seconds`: the bytes that waited in it at the most over the last half, and the rate then.
    fn lined(state: &mut State, from: &mut u64, budget: u64, carries: u64, (trip, sway): (u64, u64), seconds: u64) -> (u64, u64) {
        let (mut waits, mut most) = (0u64, 0u64);
        state.settle(budget, *from);
        for at in 0..seconds * 10 {
            *from += SECOND / 10;
            let given = state.rate / 10;
            let there = waits + given;
            let left = there.min(carries / 10);
            waits = there - left;
            state.heard("vendor", trip + at % 7 * sway / 6 + waits * 1_000_000 / carries, (given, left), *from / SECOND * carries, budget, *from);
            if at > seconds * 5 {
                most = most.max(waits);
            }
        }
        (most, state.rate)
    }

    #[test]
    fn it_follows_what_the_line_carries_whatever_the_budget() {
        for (carries, trip) in [(75_000, (200_000, 400_000)), (30_000, (250_000, 300_000)), (12_000, (300_000, 0)), (100_000, (20_000, 10_000))] {
            let (mut state, mut at) = (State::default(), 1_000 * SECOND);
            let (waits, rate) = lined(&mut state, &mut at, 250_000, carries, trip, 240);
            assert!(rate * 10 > carries * 6 && rate * 10 < carries * 14, "{carries}: {rate}");
            assert!(waits < carries * 2, "{carries}: {waits} bytes wait, a handshake behind them comes too late");
        }
        // Under the budget, that is all it sends; the line slower meanwhile, it follows.
        let (mut state, mut at) = (State::default(), 1_000 * SECOND);
        assert_eq!(lined(&mut state, &mut at, 50_000, 1_000_000, (20_000, 10_000), 60), (0, 50_000));
        let (waits, rate) = lined(&mut state, &mut at, 50_000, 25_000, (20_000, 10_000), 60);
        assert!(rate < 32_000 && waits < 50_000, "{rate} {waits}");
    }

    #[test]
    fn a_slow_line_is_not_full_of_one_piece() {
        // 150 kbit/s, 16 ms away when idle: each piece of 8 kB is 0.44 s on it, and the last one is always under way.
        let (mut state, mut at, carries) = (known(LEAST), 1_000 * SECOND, 18_750);
        state.heard("vendor", 16_000, (0, 0), 0, LIMIT, at);
        let mut waits = 0;
        for _ in 0..600 {
            at += SECOND / 10;
            let there = waits + state.rate / 10;
            let left = there.min(carries / 10);
            waits = there - left;
            state.heard("vendor", 16_000 + (waits + 8_192) * 1_000_000 / carries, (state.rate / 10, left), 0, LIMIT, at);
        }
        assert!(state.rate > carries * 6 / 10 && waits < carries * 2, "{} bytes a second, {waits} wait", state.rate);
    }

    #[test]
    fn a_line_whose_delay_wanders_by_itself_is_not_a_full_one() {
        let (mut state, mut at, mut least) = (State::default(), 1_000 * SECOND, u64::MAX);
        for step in 0..200 {
            let trip = 200_000 + [0, 500_000, 250_000, 400_000, 100_000][step % 5];
            for _ in 0..15 {
                at += SECOND / 10;
                let given = state.rate.max(1) / 10;
                state.heard("vendor", trip, (given, given), 0, 50_000, at);
            }
            if step > 100 {
                least = least.min(state.rate);
            }
        }
        assert!(least > 35_000, "{least}");
    }

    #[test]
    fn another_line_is_learnt_anew() {
        let (mut state, mut at) = (State::default(), 1_000 * SECOND);
        state.on(1);
        lined(&mut state, &mut at, 100_000, 1_000_000, (16_000, 0), 60);
        state.on(1);
        assert_eq!(state.rate, 100_000);
        state.on(2);
        let (_, rate) = lined(&mut state, &mut at, 100_000, 60_000, (300_000, 200_000), 120);
        assert!(rate > 36_000, "a phone's trips are not the last line's, full: {rate}");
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
        assert_eq!(budget.take(&mut who, 5_000, || true), 5_000);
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
