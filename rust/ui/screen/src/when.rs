//! When something was, as a list has room for: today's hour, else its day.

use galaius_ui_core::words::Language;

use crate::words::Words as _;

const DAY: i64 = 86_400;

/// The day of `at` (s) on a clock `minutes` from UTC, from 1970.
pub fn day_of(at: f64, minutes: i32) -> i64 {
    (at as i64 + i64::from(minutes) * 60).div_euclid(DAY)
}

/// « 14:05 ».
pub fn hour(at: f64, minutes: i32) -> String {
    let whole = (at as i64).div_euclid(60) + i64::from(minutes);
    format!("{:02}:{:02}", whole.div_euclid(60).rem_euclid(24), whole.rem_euclid(60))
}

/// « 30 déc. »: that day's number and its month.
fn day(at: f64, minutes: i32, language: Language) -> String {
    // The days of a year that begins in March, so that its odd one is the last (Howard Hinnant's civil dates).
    let days = day_of(at, minutes) + 719_468;
    let era = days.rem_euclid(146_097);
    let year = (era - era / 1460 + era / 36_524 - era / 146_096) / 365;
    let left = era - (365 * year + year / 4 - year / 100);
    let month = (5 * left + 2) / 153;
    let number = left - (153 * month + 2) / 5 + 1;
    let name = language.months().split(' ').nth(((month + 2) % 12) as usize).unwrap_or_default();
    format!("{number} {name}")
}

/// A clock he reads: the time it is (s), how far from UTC, his language.
#[derive(Debug, Clone, Copy)]
pub struct Clock {
    pub now: f64,
    pub minutes: i32,
    pub language: Language,
}

impl Clock {
    fn today(self, at: f64) -> bool {
        day_of(at, self.minutes) == day_of(self.now, self.minutes)
    }

    /// Its hour today, else its day.
    pub fn short(self, at: f64) -> String {
        if self.today(at) { hour(at, self.minutes) } else { day(at, self.minutes, self.language) }
    }

    /// Its hour, after its day when that is not today.
    pub fn stamp(self, at: f64) -> String {
        if self.today(at) { hour(at, self.minutes) } else { format!("{} · {}", day(at, self.minutes, self.language), hour(at, self.minutes)) }
    }

    /// How long ago within the hour, today's hour, yesterday, else its day.
    pub fn ago(self, at: f64) -> String {
        let minutes = ((self.now - at) / 60.0).round() as i64;
        if minutes < 1 {
            return self.language.just_now().into();
        }
        if minutes < 60 {
            return format!("{minutes} min");
        }
        if day_of(self.now, self.minutes) - day_of(at, self.minutes) == 1 { self.language.yesterday().into() } else { self.short(at) }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_time_is_told_as_a_list_has_room_for() {
        // 31 December 2026, 12:28 in Paris.
        let french = Clock { now: 1_798_716_480.0, minutes: 60, language: Language::French };
        let english = Clock { language: Language::English, ..french };
        for (ago, short, stamp, told) in [(20.0, "12:27", "12:27", "à l’instant"), (600.0, "12:18", "12:18", "10 min"), (7200.0, "10:28", "10:28", "10:28"), (86_400.0, "30 déc.", "30 déc. · 12:28", "hier"), (306.0 * 86_400.0, "28 févr.", "28 févr. · 12:28", "28 févr."), (1037.0 * 86_400.0, "28 févr.", "28 févr. · 12:28", "28 févr."), (1036.0 * 86_400.0, "29 févr.", "29 févr. · 12:28", "29 févr.")] {
            let at = french.now - ago;
            assert_eq!((french.short(at).as_str(), french.stamp(at).as_str(), french.ago(at).as_str()), (short, stamp, told), "{ago}");
        }
        assert_eq!((english.short(0.0).as_str(), english.ago(english.now - 90_000.0).as_str()), ("1 Jan", "yesterday"));
        // Past midnight in Paris, not yet in London.
        let late = Clock { now: 1_798_759_800.0, ..french };
        assert_eq!((late.short(1_798_756_200.0).as_str(), Clock { minutes: 0, ..late }.short(1_798_756_200.0).as_str()), ("31 déc.", "22:30"));
    }
}
