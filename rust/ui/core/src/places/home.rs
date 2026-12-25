//! What his Overview says of his month: the messages he sent day by day, and who works for him now.

use std::collections::BTreeMap;

use chrono::{DateTime, NaiveDate, TimeZone};
use serde::Deserialize;

/// `GET …/project-conversations/tally?since=`: counted since the beginning of his month.
#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct Tally {
    /// When he sent each of them (s).
    pub messages_at: Vec<f64>,
    /// Every agent at work, and the conversation it works in.
    pub at_work: BTreeMap<String, String>,
    /// The conversations whose own agent works.
    pub own_at_work: Vec<OwnAtWork>,
}

#[derive(Debug, Clone, Default, PartialEq, Deserialize)]
#[serde(default)]
pub struct OwnAtWork {
    pub run_id: String,
    pub words: String,
    pub conversation: String,
}

impl Tally {
    /// How many each day from `first` to `last`, a day without any said too.
    pub fn days<Z: TimeZone>(&self, first: NaiveDate, last: NaiveDate, zone: &Z) -> Vec<(NaiveDate, usize)> {
        let mut counts = BTreeMap::new();
        for at in &self.messages_at {
            if let Some(at) = DateTime::from_timestamp(*at as i64, 0) {
                *counts.entry(at.with_timezone(zone).date_naive()).or_insert(0) += 1;
            }
        }
        first.iter_days().take_while(|day| *day <= last).map(|day| (day, counts.get(&day).copied().unwrap_or_default())).collect()
    }

    /// Every agent at work, the conversations' own among them, each once, with the conversation it works in.
    pub fn working(&self) -> BTreeMap<&str, &str> {
        self.at_work.iter().chain(self.own_at_work.iter().map(|own| (&own.run_id, &own.conversation))).map(|(run, conversation)| (run.as_str(), conversation.as_str())).collect()
    }
}

#[cfg(test)]
mod tests {
    use chrono::FixedOffset;

    use super::*;

    #[test]
    fn a_month_is_counted_by_his_own_days() {
        let day = |day| NaiveDate::from_ymd_opt(2026, 12, day).unwrap();
        let at = |stamp: &str| DateTime::parse_from_rfc3339(stamp).unwrap().timestamp() as f64;
        let paris = FixedOffset::east_opt(3600).unwrap();
        // 23:30 UTC is the next day where he is; one of another month counts nowhere.
        let tally = Tally { messages_at: vec![at("2026-12-01T08:00:00Z"), at("2026-12-01T23:30:00Z"), at("2026-12-03T10:00:00Z"), at("2026-11-02T10:00:00Z")], ..Tally::default() };
        assert_eq!(tally.days(day(1), day(4), &paris), [(day(1), 1), (day(2), 1), (day(3), 1), (day(4), 0)]);
        assert_eq!(Tally::default().days(day(1), day(1), &paris), [(day(1), 0)]);
    }

    #[test]
    fn who_works_is_counted_once() {
        let tally: Tally = serde_json::from_value(serde_json::json!({"at_work": {"main": "main", "maker": "main"}, "own_at_work": [{"run_id": "main", "words": "x", "conversation": "main"}, {"run_id": "other", "words": "", "conversation": "other"}], "started": 3})).unwrap();
        assert_eq!(tally.working().into_iter().collect::<Vec<_>>(), [("main", "main"), ("maker", "main"), ("other", "other")]);
    }
}
