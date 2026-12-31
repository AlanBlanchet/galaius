//! A server's answer read into its type with little code. `#[derive(Read)]` stands where `#[derive(Deserialize)]` would, with the
//! same attributes: the answer is read once, by one reader, and each type then asks it for its fields. What `serde` writes is a
//! reader for each type, a fifth of what a phone downloaded before it could be written in.
//!
//! It differs from `serde` where a server's answer does: a record is its named fields, never a bare list, and what is written
//! `null` is what is not written.

use std::collections::BTreeMap;

use chrono::{DateTime, Utc};
use serde::de::{Error, IgnoredAny};
use serde::{Deserialize, Deserializer};

pub use galaius_ui_read::Read;
pub use serde_json::Value;

/// Whether a field could not be read, and which was asked last.
#[derive(Default)]
pub struct Bad {
    at: &'static str,
    failed: bool,
}

impl Bad {
    pub fn fail(&mut self) {
        self.failed = true;
    }
}

/// What an answer is read into. What cannot be read of it is said to `bad`, and a stand-in given: the answer is then an error
/// as a whole (`whole`), so nobody sees it.
pub trait Read: Sized {
    fn read(from: &Value, bad: &mut Bad) -> Self;
}

/// `T` read from the whole of an answer.
pub fn whole<'de, D: Deserializer<'de>, T: Read>(from: D) -> Result<T, D::Error> {
    let (from, mut bad) = (Value::deserialize(from)?, Bad::default());
    let read = T::read(&from, &mut bad);
    if bad.failed { Err(D::Error::custom(bad.at)) } else { Ok(read) }
}

type Fields = serde_json::Map<String, Value>;

/// The fields of a record; None: it is not one.
pub fn fields<'a>(from: &'a Value, bad: &mut Bad) -> Option<&'a Fields> {
    let fields = from.as_object();
    if fields.is_none() {
        bad.fail();
    }
    fields
}

/// What a record says of `name`, nothing when it does not.
pub fn one<'a>(of: Option<&'a Fields>, name: &'static str, bad: &mut Bad) -> &'a Value {
    if !bad.failed {
        bad.at = name;
    }
    of.and_then(|of| of.get(name)).unwrap_or(&Value::Null)
}

pub fn or_default<T: Read + Default>(from: &Value, bad: &mut Bad) -> T {
    or(from, bad, T::default)
}

pub fn or<T: Read>(from: &Value, bad: &mut Bad, other: fn() -> T) -> T {
    if from.is_null() { other() } else { T::read(from, bad) }
}

/// The place of the word `from` in `among`; past its end when it is another.
pub fn word(from: &Value, among: &[&str], bad: &mut Bad) -> usize {
    match from.as_str() {
        Some(said) => among.iter().position(|word| *word == said).unwrap_or(among.len()),
        None => {
            bad.fail();
            among.len()
        }
    }
}

/// What was read, else that it could not be.
fn sure<T: Default>(read: Option<T>, bad: &mut Bad) -> T {
    read.unwrap_or_else(|| {
        bad.fail();
        T::default()
    })
}

impl Read for String {
    fn read(from: &Value, bad: &mut Bad) -> Self {
        sure(from.as_str().map(str::to_owned), bad)
    }
}

impl Read for bool {
    fn read(from: &Value, bad: &mut Bad) -> Self {
        sure(from.as_bool(), bad)
    }
}

impl Read for f64 {
    fn read(from: &Value, bad: &mut Bad) -> Self {
        sure(from.as_f64(), bad)
    }
}

/// A whole number of any size: one too large for its type could not be read.
macro_rules! whole_numbers {
    ($($kind:ty),*) => {$(
        impl Read for $kind {
            fn read(from: &Value, bad: &mut Bad) -> Self {
                sure(number(from).and_then(|number| number.try_into().ok()), bad)
            }
        }
    )*};
}

whole_numbers!(i32, i64, u32, u64, usize);

fn number(from: &Value) -> Option<i128> {
    from.as_i64().map(i128::from).or_else(|| from.as_u64().map(i128::from))
}

impl Read for Value {
    fn read(from: &Value, _: &mut Bad) -> Self {
        from.clone()
    }
}

impl Read for IgnoredAny {
    fn read(_: &Value, _: &mut Bad) -> Self {
        Self
    }
}

impl Read for DateTime<Utc> {
    fn read(from: &Value, bad: &mut Bad) -> Self {
        sure(from.as_str().and_then(date), bad)
    }
}

impl<T: Read> Read for Option<T> {
    fn read(from: &Value, bad: &mut Bad) -> Self {
        (!from.is_null()).then(|| T::read(from, bad))
    }
}

impl<T: Read> Read for Box<T> {
    fn read(from: &Value, bad: &mut Bad) -> Self {
        Self::new(T::read(from, bad))
    }
}

impl<T: Read> Read for Vec<T> {
    fn read(from: &Value, bad: &mut Bad) -> Self {
        sure(from.as_array().map(Vec::as_slice), bad).iter().map(|one| T::read(one, bad)).collect()
    }
}

impl<T: Read> Read for BTreeMap<String, T> {
    fn read(from: &Value, bad: &mut Bad) -> Self {
        fields(from, bad).into_iter().flatten().map(|(name, one)| (name.clone(), T::read(one, bad))).collect()
    }
}

/// A date as the server writes it (« 2026-12-31T01:45:00.5Z », « …+01:00 »), read by its digits: a page carries no other reader of
/// dates for the one it needs.
fn date(said: &str) -> Option<DateTime<Utc>> {
    // « +262142-12-31 »: a year of more than four digits (the last date there is) carries its sign.
    let (year, said) = match said.strip_prefix('+') {
        Some(long) => long.split_at_checked(long.find('-')?)?,
        None => said.split_at_checked(4)?,
    };
    let year = Some(year).filter(|year| year.bytes().all(|one| one.is_ascii_digit()))?.parse().ok()?;
    let number = |from: usize, to: usize| said.get(from..to).filter(|digits| digits.bytes().all(|one| one.is_ascii_digit()))?.parse::<u32>().ok();
    let marks = said.as_bytes();
    if marks.len() < 16 || (marks[0], marks[3], marks[9], marks[12]) != (b'-', b'-', b':', b':') || !matches!(marks[6], b'T' | b't' | b' ') {
        return None;
    }
    let day = chrono::NaiveDate::from_ymd_opt(year, number(1, 3)?, number(4, 6)?)?;
    let rest = said.get(15..)?;
    let zone = rest.trim_start_matches(|one: char| one == '.' || one.is_ascii_digit());
    let digits = rest[..rest.len() - zone.len()].trim_start_matches('.');
    let nanos = digits.bytes().chain(std::iter::repeat(b'0')).take(9).fold(0, |held, digit| held * 10 + u32::from(digit - b'0'));
    let at = day.and_hms_nano_opt(number(7, 9)?, number(10, 12)?, number(13, 15)?, nanos)?.and_utc();
    let ahead = match (zone, zone.as_bytes()) {
        ("Z" | "z", _) => 0,
        (_, [sign @ (b'+' | b'-'), _, _, b':', _, _]) => {
            let from = said.len() - 5;
            let minutes = i64::from(number(from, from + 2)? * 60 + number(from + 3, from + 5)?);
            if *sign == b'+' { minutes } else { -minutes }
        }
        _ => return None,
    };
    at.checked_sub_signed(chrono::Duration::try_minutes(ahead)?)
}

#[cfg(test)]
mod tests {
    use serde_json::{from_str, json, to_value};

    use super::*;

    #[derive(Debug, PartialEq, Read)]
    #[serde(rename_all = "snake_case")]
    enum Stands {
        AtWork,
        #[serde(rename = "over", alias = "ended")]
        Done,
        #[serde(other)]
        Other,
    }

    #[derive(Debug, PartialEq, Read)]
    enum Sure {
        Yes,
        No,
    }

    #[derive(Debug, PartialEq, Read)]
    struct Row {
        id: String,
        stands: Stands,
        #[serde(default)]
        among: Vec<Row>,
        #[serde(default = "seven")]
        count: u32,
        #[serde(default, rename = "use")]
        uses: Option<f64>,
        sure: Option<Sure>,
        at: Option<DateTime<Utc>>,
    }

    fn seven() -> u32 {
        7
    }

    #[test]
    fn a_record_is_read_by_what_its_fields_say_and_what_is_not_written_is_its_default() {
        let bare = |stands| Row { id: "a".into(), stands, among: vec![], count: 7, uses: None, sure: None, at: None };
        for (said, stands) in [("at_work", Stands::AtWork), ("over", Stands::Done), ("ended", Stands::Done), ("Done", Stands::Other), ("new", Stands::Other)] {
            assert_eq!(from_str::<Row>(&json!({ "id": "a", "stands": said, "count": null, "more": [1] }).to_string()).unwrap(), bare(stands), "{said}");
        }
        let whole = json!({ "id": "a", "stands": "over", "among": [{ "id": "a", "stands": "x" }], "count": 2, "use": 1, "sure": "No", "at": "2026-12-31T01:45:00Z" });
        let read = Row { among: vec![bare(Stands::Other)], count: 2, uses: Some(1.0), sure: Some(Sure::No), at: "2026-12-31T01:45:00Z".parse().ok(), ..bare(Stands::Done) };
        assert_eq!(serde_json::from_value::<Row>(whole).unwrap(), read);
    }

    #[test]
    fn what_cannot_be_read_fails_the_whole_and_is_named() {
        let good = json!({ "id": "a", "stands": "over", "among": [{ "id": "b", "stands": "over" }] });
        assert!(serde_json::from_value::<Row>(good.clone()).is_ok());
        for (field, said) in [("id", json!(null)), ("id", json!(3)), ("stands", json!(null)), ("among", json!({})), ("count", json!(-1)), ("count", json!(5_000_000_000u64)), ("count", json!("2")), ("use", json!("1")), ("sure", json!("Maybe")), ("at", json!("today"))] {
            let mut row = good.clone();
            row[field] = said;
            assert_eq!(serde_json::from_value::<Row>(row).unwrap_err().to_string(), field);
        }
        let mut inside = good.clone();
        inside["among"][0]["id"] = to_value(1).unwrap();
        assert_eq!(serde_json::from_value::<Row>(inside).unwrap_err().to_string(), "id");
        assert!(["[\"a\", \"over\"]", "null", "\"a\"", ""].iter().all(|said| from_str::<Row>(said).is_err()));
    }

    #[test]
    fn a_date_reads_as_the_library_reads_it_and_what_is_none_is_refused() {
        for said in ["2026-12-31T01:45:00Z", "2099-01-01T00:00:00.123456Z", "2026-02-28T23:59:59.5+01:30", "2024-02-29T00:00:00-05:00", "2026-12-31 01:45:00.000000001Z", "+262142-12-31T23:59:59.999999999Z", "+12026-01-02T03:04:05Z"] {
            assert_eq!(date(said), said.parse::<DateTime<Utc>>().ok(), "{said}");
        }
        for none in ["", "2026-12-31", "2026-12-31T01:45:00", "2026-02-30T00:00:00Z", "2026-12-31T25:00:00Z", "2026-12-31T01:45:00é", "20é6-12-31T01:45:00Z", "2026-12-31T01:45:00+0100", "+-12-31T01:45:00Z", "+99999999999-12-31T01:45:00Z", "+2026"] {
            assert_eq!(date(none), None, "{none}");
        }
    }
}
