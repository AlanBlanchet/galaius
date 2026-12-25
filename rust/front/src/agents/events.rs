//! `agents events`: what a run has been doing, read from the end of the copy of its stream every reader shares
//! (`registry.StreamMirror`), which its keeper brings up to date as the run writes.

use std::fmt::Write;

use serde::Deserialize;

use super::ledger::{Ledger, Run};
use super::{caller, short_id, stream, Computer, Doubt, Options, Printed, Short, Sure};
use crate::folder::Stamp;
use crate::records::{valid_id, RunRecord};
use crate::rules::RULES;

const LIMIT: usize = 30;
/// How far behind its stream the copy of a run at work may be: its keeper looks several times a second.
const BEHIND_SECONDS: f64 = 1.0;
/// Longest a keeper takes to see what was written last.
const SETTLED_SECONDS: f64 = 3.0;
/// How much of a copy's end is read first; as much again each time that is too little.
const END: u64 = 256 * 1024;
/// `events.PERSON_SENDER`, `events.SESSION_SENDER_PREFIX`.
const PERSON: &str = "operator";
const SESSION: &str = "session:";

#[derive(Debug, PartialEq)]
pub struct Events {
    run: String,
    limit: usize,
}

/// `transport.events.AgentEvent`: what its line says.
#[derive(Debug, Deserialize)]
struct Event {
    kind: String,
    #[serde(default)]
    text: Option<String>,
    #[serde(default)]
    tool: Option<String>,
    #[serde(default)]
    quiet: bool,
    #[serde(default)]
    to_run: Option<String>,
    #[serde(default)]
    from_run: Option<String>,
}

fn first(text: &str, chars: usize) -> String {
    text.chars().take(chars).collect()
}

/// `text` on one line, as Python's `split` cuts it (which also cuts at the four separators below a space).
fn flat(text: &str) -> String {
    text.split(|letter: char| letter.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&letter)).filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" ")
}

impl Event {
    fn ends(&self) -> bool {
        matches!(self.kind.as_str(), "done" | "error")
    }

    fn text(&self) -> &str {
        self.text.as_deref().unwrap_or("")
    }

    fn or<'a>(&'a self, other: &'a str) -> String {
        if self.text().is_empty() { other.to_owned() } else { self.text().to_owned() }
    }

    /// `AgentEvent.summary`, for the reader of run `viewer`; `who` names the runs of a message.
    fn summary(&self, viewer: &str, who: &mut dyn FnMut(Option<&str>) -> Sure<String>) -> Sure<String> {
        if self.quiet {
            return Ok(if self.kind == "done" { "done" } else { "" }.to_owned());
        }
        Ok(match self.kind.as_str() {
            "tool" => self.tool.as_ref().filter(|tool| !tool.is_empty()).map_or_else(|| "using a tool".to_owned(), |tool| format!("using {tool}")),
            "rate_limit" => self.or("rate limited"),
            "message" => {
                let body = first(self.text(), 80);
                let (from, to) = (self.from_run.as_deref(), self.to_run.as_deref().filter(|to| !to.is_empty()));
                match to {
                    None => body,
                    Some(to) if to == viewer => format!("← {}: {body}", who(from)?),
                    Some(to) if from == Some(viewer) => format!("→ {}: {body}", who(Some(to))?),
                    Some(to) => format!("{} → {}: {body}", who(from)?, who(Some(to))?),
                }
            }
            "interaction" => "waiting for input".to_owned(),
            "interaction_resolved" => "input answered".to_owned(),
            "cancelled" => "cancelled".to_owned(),
            "compacted" => "context compacted".to_owned(),
            "done" => "done".to_owned(),
            "check" => "end-of-turn check".to_owned(),
            "injected" => String::new(),
            "error" => self.or("failed"),
            _ => first(&flat(self.text()), 120),
        })
    }
}

impl Short for Events {
    fn parse(words: &[&str]) -> Option<Self> {
        let ["events", run, words @ ..] = words else { return None };
        let limit = Options::read(words, &["--limit"], &[])?.value("--limit").map_or(Some(LIMIT), |text| text.bytes().all(|byte| byte.is_ascii_digit()).then(|| text.parse().ok()).flatten())?;
        valid_id(run).then(|| Self { run: (*run).to_owned(), limit: limit.max(1) }).filter(|asked| !asked.run.starts_with('-'))
    }

    fn answer(&self, computer: &Computer) -> Sure<Printed> {
        let run_id = RunRecord::resolve_all(&computer.folder, std::slice::from_ref(&self.run)).and_then(|mut found| found.pop()).ok_or(Doubt("an id that names no one run"))?;
        let ledger = Ledger::one(&computer.folder, computer.now, &run_id)?;
        let run = ledger.get(&run_id)?.ok_or(Doubt("a run not on record"))?;
        if run.kind != "process" || run.community() || run.foreign {
            return Err(Doubt("a run it does not read"));
        }
        let copied = |suffix: &str| Stamp::at(&computer.folder.path.join(format!("{run_id}{suffix}"))).map(|stamp| stamp.modified());
        let copy = copied(".jsonl").ok_or(Doubt("a run with no copy of its stream"))?;
        let written = copied(".raw.jsonl").ok_or(Doubt("a run with no stream"))?.max(copied(".messages.jsonl").unwrap_or(0.0));
        let current = if run.process_running() { copy + BEHIND_SECONDS >= written } else { copy >= written && computer.now - written > SETTLED_SECONDS };
        if !current {
            return Err(Doubt("a copy behind its stream"));
        }
        let shown = newest(computer, &run_id, self.limit)?;
        if shown.is_empty() {
            return Err(Doubt("a run with no events"));
        }
        if shown.iter().any(Event::ends) && !(run.process_running() && run.finished_at.is_none() && stream::mid_turn(&computer.folder, &run_id, &run.provider)) {
            owed_nothing(&ledger, run)?;
        }
        let mut who = |id: Option<&str>| -> Sure<String> {
            match id.filter(|id| !id.is_empty()) {
                None => Ok("?".to_owned()),
                Some(PERSON) => Ok(PERSON.to_owned()),
                Some(id) => match id.strip_prefix(SESSION) {
                    Some(session) => Ok(format!("session {}", short_id(session))),
                    None if RULES.system_senders.contains_key(id) => Ok(RULES.system_senders[id].clone()),
                    None => Ledger::one(&computer.folder, computer.now, id)?.get(id)?.map(|run| run.name.clone()).ok_or(Doubt("a sender not on record")),
                },
            }
        };
        let mut out = String::new();
        for event in shown {
            writeln!(out, "  {:11} {}", event.kind, event.summary(&run_id, &mut who)?).map_err(|_| Doubt("no room"))?;
        }
        Ok(out.into())
    }
}

/// The run asking is none that `run`, which ended, may owe its report (`handback.read_inline`): the one it is owed to reads
/// it here, and is noted as told.
fn owed_nothing(ledger: &Ledger, run: &Run) -> Sure<()> {
    let asker = caller::scope_run(ledger)?.ok_or(Doubt("an ending read from no run"))?;
    let alone = |id: &str| -> Sure<bool> { Ok(Ledger::one(ledger.folder, ledger.now, id)?.get(id)?.is_none_or(|run| !run.followed())) };
    for other in run.askers() {
        if *other == asker || !alone(other)? {
            return Err(Doubt("an ending its asker may be owed"));
        }
    }
    if alone(&asker)? { Ok(()) } else { Err(Doubt("an ending its asker may be owed")) }
}

/// The last `limit` events of run `run_id`'s copy.
fn newest(computer: &Computer, run_id: &str, limit: usize) -> Sure<Vec<Event>> {
    let name = format!("{run_id}.jsonl");
    let mut most = END;
    loop {
        let (bytes, cut) = computer.folder.tail(&name, most)?.ok_or(Doubt("a run with no copy of its stream"))?;
        let whole = bytes.ends_with(b"\n");
        let lines: Vec<&[u8]> = bytes.split(|byte| *byte == b'\n').skip(usize::from(cut)).filter(|line| !line.is_empty()).collect();
        if !whole {
            return Err(Doubt("a copy being written"));
        }
        if cut && lines.len() < limit {
            most *= 4;
            continue;
        }
        return lines[lines.len().saturating_sub(limit)..].iter().map(|line| serde_json::from_slice(line).map_err(|_| Doubt("an event it cannot read"))).collect();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_kind_says_its_line() {
        let said = |event: &str| serde_json::from_str::<Event>(event).unwrap().summary("me", &mut |id| Ok(id.unwrap_or("?").to_uppercase())).unwrap();
        for (event, line) in [
            (r#"{"kind":"tool","tool":"Bash"}"#, "using Bash"),
            (r#"{"kind":"tool"}"#, "using a tool"),
            ("{\"kind\":\"text\",\"text\":\" a\\n b\\u001cc\\u00a0d \"}", "a b c d"),
            (r#"{"kind":"message","text":"hi","from_run":"you","to_run":"me"}"#, "← YOU: hi"),
            (r#"{"kind":"message","text":"hi","from_run":"me","to_run":"you"}"#, "→ YOU: hi"),
            (r#"{"kind":"message","text":"hi","from_run":"a","to_run":"b"}"#, "A → B: hi"),
            (r#"{"kind":"message","text":"hi"}"#, "hi"),
            (r#"{"kind":"text","text":"x","quiet":true}"#, ""),
            (r#"{"kind":"done","text":"x","quiet":true}"#, "done"),
            (r#"{"kind":"error","text":""}"#, "failed"),
        ] {
            assert_eq!(said(event), line, "{event}");
        }
        assert_eq!(said(&format!(r#"{{"kind":"text","text":"{}"}}"#, "é".repeat(200))).chars().count(), 120);
    }

    #[test]
    fn the_forms_taken_here() {
        assert_eq!(Events::parse(&["events", "a"]), Some(Events { run: "a".to_owned(), limit: 30 }));
        assert_eq!(Events::parse(&["events", "a", "--limit", "0"]), Some(Events { run: "a".to_owned(), limit: 1 }));
        for left in [&["events"][..], &["events", "a", "4"], &["events", "a", "--machine", "x"], &["events", "--help"], &["events", "--limit", "4"]] {
            assert_eq!(Events::parse(left), None, "{left:?}");
        }
    }
}
