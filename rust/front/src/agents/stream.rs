//! What the end of a run's raw stream says, read without reading it whole.

use serde_json::Value;

use crate::folder::AgentsFolder;

/// How much of a stream's end is read (`registry._WROTE_TAIL`).
const TAIL: u64 = 32 * 1024;

/// The stream file of run `run_id`.
pub fn raw(run_id: &str) -> String {
    format!("{run_id}.raw.jsonl")
}

/// The whole lines of the last `TAIL` bytes, the newest first; none for a stream that is not there.
fn newest_lines(folder: &AgentsFolder, run_id: &str) -> Vec<Vec<u8>> {
    let Ok(Some((bytes, cut))) = folder.tail(&raw(run_id), TAIL) else { return Vec::new() };
    let mut lines: Vec<&[u8]> = bytes.split(|byte| *byte == b'\n').collect();
    if lines.last().is_some_and(|last| last.is_empty()) {
        lines.pop();
    }
    // The first of a cut tail is a line's end.
    lines.into_iter().skip(usize::from(cut)).rev().map(<[u8]>::to_vec).collect()
}

/// `ClaudeCodeProvider.call_began`: when the tool call began that `line` only says is still running.
fn call_began(line: &Value) -> Option<f64> {
    if line.get("type")? != "tool_progress" || line.get("heartbeat")? != &Value::Bool(true) {
        return None;
    }
    let written = match line.get("written_at")? {
        Value::Number(number) => number.as_f64().filter(|at| *at > 1e9)?,
        Value::String(text) => instant(text)?,
        _ => return None,
    };
    Some(written - line.get("elapsed_time_seconds")?.as_f64()?)
}

/// `registry.agent_wrote_at`: when the run's agent last wrote, the lines its CLI writes by itself while a call runs apart.
pub fn agent_wrote_at(folder: &AgentsFolder, run_id: &str, provider: &str, finished_at: Option<f64>) -> Option<f64> {
    let said = folder.modified(&raw(run_id)).ok().flatten().or(finished_at)?;
    if provider != "claude" {
        return Some(said);
    }
    let began = newest_lines(folder, run_id).iter().map_while(|line| call_began(&serde_json::from_slice(line).ok()?)).fold(None, |newest: Option<f64>, at| Some(newest.map_or(at, |newest| newest.max(at))));
    Some(began.map_or(said, |began| said.min(began)))
}

/// Whether the run is in the middle of a turn for certain: its agent wrote, or read a tool's answer, since its last ending.
pub fn mid_turn(folder: &AgentsFolder, run_id: &str, provider: &str) -> bool {
    if provider != "claude" {
        return false;
    }
    for line in newest_lines(folder, run_id) {
        let Ok(line) = serde_json::from_slice::<Value>(&line) else { return false };
        let content = line.pointer("/message/content").and_then(Value::as_array);
        match line.get("type").and_then(Value::as_str) {
            Some("result") | None => return false,
            Some("assistant" | "user")
                if line.get("parent_tool_use_id").is_none_or(Value::is_null)
                    && content.is_some_and(|content| {
                        content.iter().any(|part| matches!(part.get("type").and_then(Value::as_str), Some("tool_use" | "tool_result" | "text")))
                    }) =>
            {
                return true
            }
            Some(_) => {}
        }
    }
    false
}

/// Seconds since the epoch of `2026-12-22T08:00:00.123Z` (or `+01:00`); None for every other form.
pub fn instant(text: &str) -> Option<f64> {
    let (date, clock) = text.trim().split_once('T')?;
    let digits = |text: &str, length: usize| (text.len() == length && text.bytes().all(|byte| byte.is_ascii_digit())).then(|| text.parse::<i64>().ok()).flatten();
    let [year, month, day] = date.split('-').collect::<Vec<_>>()[..] else { return None };
    let (year, month, day) = (digits(year, 4)?, digits(month, 2)?, digits(day, 2)?);
    let zone = clock.find(['Z', '+', '-'])?;
    let (clock, zone) = clock.split_at(zone);
    let offset = match zone.strip_prefix('Z') {
        Some("") => 0,
        Some(_) => return None,
        None => {
            let (hours, minutes) = zone[1..].split_once(':')?;
            let seconds = digits(hours, 2)? * 3600 + digits(minutes, 2)? * 60;
            if zone.starts_with('-') { -seconds } else { seconds }
        }
    };
    let (clock, fraction) = clock.split_once('.').unwrap_or((clock, "0"));
    let [hour, minute, second] = clock.split(':').collect::<Vec<_>>()[..] else { return None };
    let (hour, minute, second) = (digits(hour, 2)?, digits(minute, 2)?, digits(second, 2)?);
    if !(1..=12).contains(&month) || !(1..=31).contains(&day) || hour > 23 || minute > 59 || second > 59 || !fraction.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    // Days since the epoch of a civil date, the year starting in March.
    let (year, month) = if month <= 2 { (year - 1, month + 9) } else { (year, month - 3) };
    let era = year.div_euclid(400);
    let of_era = year.rem_euclid(400);
    let days = era * 146_097 + of_era * 365 + of_era / 4 - of_era / 100 + (153 * month + 2) / 5 + day - 1 - 719_468;
    Some((days * 86_400 + hour * 3600 + minute * 60 + second - offset) as f64 + format!("0.{fraction}").parse::<f64>().ok()?)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::records::tests::folder;

    #[test]
    fn an_instant_is_read_in_the_two_zones_vendors_write() {
        assert_eq!(instant("1970-01-01T00:00:00Z"), Some(0.0));
        assert_eq!(instant("2026-12-22T08:30:15.250Z"), Some(1_797_928_215.25));
        assert_eq!(instant("2026-12-22T09:30:15.25+01:00"), Some(1_797_928_215.25));
        assert_eq!(instant("2024-02-29T00:00:00Z"), Some(1_709_164_800.0));
        for other in ["", "2026-12-22", "2026-12-22T08:30:15", "2026-13-22T08:30:15Z", "2026-12-22T8:30:15Z", "x"] {
            assert_eq!(instant(other), None, "{other}");
        }
    }

    #[test]
    fn the_lines_a_cli_writes_by_itself_are_not_its_agent_writing() {
        let (_home, folder) = folder();
        let work = r#"{"type":"assistant","message":{"content":[{"type":"tool_use"}]}}"#;
        let beat = |at: f64, ran: f64| format!(r#"{{"type":"tool_progress","heartbeat":true,"written_at":{at},"elapsed_time_seconds":{ran}}}"#);
        let write = |lines: &[&str]| std::fs::write(folder.path.join(raw("r")), lines.join("\n") + "\n").unwrap();
        write(&[work, &beat(1_700_000_030.0, 30.0), &beat(1_700_000_060.0, 60.0)]);
        assert_eq!(agent_wrote_at(&folder, "r", "claude", None), Some(1_700_000_000.0));
        assert!(agent_wrote_at(&folder, "r", "codex", None).unwrap() > 1_700_000_100.0);
        assert!(mid_turn(&folder, "r", "claude") && !mid_turn(&folder, "r", "codex"));
        write(&[work, r#"{"type":"result"}"#, r#"{"type":"system"}"#]);
        assert!(agent_wrote_at(&folder, "r", "claude", None).unwrap() > 1_700_000_100.0);
        assert!(!mid_turn(&folder, "r", "claude"));
        assert_eq!(agent_wrote_at(&folder, "none", "claude", Some(4.0)), Some(4.0));
        // A tail cut inside a line reads no half of it.
        let long = format!(r#"{{"type":"assistant","message":{{"content":[{{"type":"text","text":"{}"}}]}}}}"#, "x".repeat(40_000));
        write(&[&long, &beat(1_700_000_030.0, 30.0)]);
        assert_eq!(agent_wrote_at(&folder, "r", "claude", None), Some(1_700_000_000.0));
        assert!(!mid_turn(&folder, "r", "claude"), "what it wrote is out of sight");
    }
}
