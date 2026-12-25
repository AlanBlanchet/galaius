//! When the runs' relays may send, together: one file they each read and write under its lock.
//!
//! What is sent is spread at `rate`, which follows the line: it falls while bytes wait in it (their round trip grows over the
//! shortest known to the same place) and climbs back to the budget once they no longer do.  So the runs give way to whatever
//! else the computer uploads, which no fixed share would.

use std::collections::HashMap;
use std::fs::File;
use std::io::{Read, Seek, Write};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::time::Duration;

use rustix::fs::{flock, FlockOperation};
use rustix::time::{clock_gettime, ClockId};
use serde::{Deserialize, Serialize};

const MILLI: u64 = 1_000_000;
/// What may leave at once after a silence, in time at the current rate.
const BURST: u64 = 100 * MILLI;
/// How often the rate moves, whoever looks.
const LOOK: u64 = 250 * MILLI;
/// Bytes waiting longer than this in the line are too many.
const WAITS_US: u64 = 60_000;
/// The runs keep this part of the budget whatever the line says: a turn always goes on.
const FLOOR: u64 = 4;
/// A place's shortest round trip is learnt anew after this long: routes change.
const KNOWN: u64 = 3_600_000 * MILLI;
/// No honest file is this far ahead: it is another boot's.
const AHEAD: u64 = 600_000 * MILLI;
const PLACES: usize = 64;

#[derive(Debug, Default, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
struct State {
    /// When the next byte may leave, and when the rate was last looked at (nanoseconds since the computer started).
    next: u64,
    looked: u64,
    /// Bytes a second.
    rate: u64,
    /// The shortest round trip to each place, in microseconds, and when it was read.
    shortest: HashMap<String, (u64, u64)>,
}

impl State {
    /// How long `bytes` asked for at `now` wait; their time is theirs from here on.
    fn take(&mut self, bytes: usize, budget: u64, now: u64) -> Duration {
        self.settle(budget, now);
        let starts = self.next.max(now.saturating_sub(BURST));
        self.next = starts + bytes as u64 * 1_000 * MILLI / self.rate;
        Duration::from_nanos(starts.saturating_sub(now))
    }

    fn settle(&mut self, budget: u64, now: u64) {
        if self.next > now + AHEAD || self.looked > now {
            *self = Self::default();
        }
        self.rate = if self.rate == 0 { budget } else { self.rate.clamp((budget / FLOOR).max(1), budget) };
    }

    /// Bytes to `place` came back after `trip` microseconds.
    fn heard(&mut self, place: &str, trip: u64, budget: u64, now: u64) {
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
        let waits = trip.saturating_sub(known.unwrap_or(trip)) > WAITS_US;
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

    /// Waits until `bytes` may leave.  A budget nobody can read holds nobody back.
    pub fn take(&self, bytes: usize) {
        if let Ok(wait) = self.with(|state| state.take(bytes, self.limit, now())) {
            std::thread::sleep(wait);
        }
    }

    pub fn heard(&self, place: &str, trip: u64) {
        let _ = self.with(|state| state.heard(place, trip, self.limit, now()));
    }

    fn with<T>(&self, act: impl FnOnce(&mut State) -> T) -> std::io::Result<T> {
        let open = || File::options().read(true).write(true).create(true).truncate(false).mode(0o600).open(&self.path);
        let mut file = open().or_else(|_| {
            std::fs::DirBuilder::new().recursive(true).mode(0o700).create(self.path.parent().unwrap_or(Path::new("/")))?;
            open()
        })?;
        flock(&file, FlockOperation::LockExclusive)?;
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

    #[test]
    fn what_is_asked_together_leaves_at_the_rate() {
        let (mut state, start) = (State::default(), 1_000 * SECOND);
        let waits: Vec<u128> = (0..4).map(|_| state.take(10_000, LIMIT, start).as_millis()).collect();
        assert_eq!(waits, [0, 0, 100, 200]);
        // A silence is not saved up beyond a burst.
        assert_eq!([state.take(10_000, LIMIT, start + 60 * SECOND), state.take(10_000, LIMIT, start + 60 * SECOND)].map(|wait| wait.as_millis()), [0, 0]);
        assert!(state.take(10_000, LIMIT, start + 60 * SECOND).as_millis() == 100);
    }

    #[test]
    fn it_gives_way_while_the_line_is_full_and_comes_back() {
        let (mut state, mut now) = (State::default(), 1_000 * SECOND);
        let mut hear = |state: &mut State, trip: u64, times: usize| {
            for _ in 0..times {
                now += LOOK;
                state.heard("vendor", trip, LIMIT, now);
            }
            state.rate
        };
        assert_eq!(hear(&mut state, 20_000, 1), LIMIT);
        assert!(hear(&mut state, 300_000, 3) < LIMIT * 7 / 10);
        assert_eq!(hear(&mut state, 300_000, 100), LIMIT / FLOOR);
        assert!(hear(&mut state, 30_000, 4) > LIMIT / FLOOR);
        assert_eq!(hear(&mut state, 30_000, 100), LIMIT);
        // Looked at by many at once, it moves once.
        let looked = state.looked;
        for _ in 0..10 {
            state.heard("vendor", 300_000, LIMIT, looked + LOOK);
        }
        assert_eq!(state.rate, LIMIT * 17 / 20);
    }

    #[test]
    fn a_file_of_another_boot_or_torn_starts_again() {
        let folder = tempfile::tempdir().unwrap();
        let budget = Budget::new(folder.path(), 800);
        for text in ["{\"next\": 18446744073709551000, \"rate\": 1}", "{\"next\": 1", "", "[]"] {
            std::fs::write(&budget.path, text).unwrap();
            assert_eq!(budget.with(|state| state.take(1_000, budget.limit, now())).unwrap(), Duration::ZERO, "{text}");
        }
    }

    #[test]
    fn two_relays_share_it() {
        let folder = tempfile::tempdir().unwrap();
        let budget = Budget::new(&folder.path().join("made"), 800);
        let started = std::time::Instant::now();
        std::thread::scope(|threads| {
            for _ in 0..2 {
                threads.spawn(|| (0..5).for_each(|_| budget.take(5_000)));
            }
        });
        // 50 kB at 100 kB/s, less the burst and the last piece, whose time is after it left; a busy computer takes longer.
        assert!((Duration::from_millis(330)..Duration::from_secs(10)).contains(&started.elapsed()), "{:?}", started.elapsed());
    }
}
