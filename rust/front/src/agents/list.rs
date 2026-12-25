//! `agents list`: the runs of a conversation, or of this computer (`cli.commands.agents.runs.agents_list`).

use std::collections::HashSet;
use std::fmt::Write;

use serde_json::Value;

use super::ledger::{Ledger, Run};
use super::{caller, short_id, Computer, Doubt, Options, Short, Sure};
use crate::aside::Aside;
use crate::places::AtWork;
use crate::process::{self, Liveness};
use crate::records::RunRecord;
use crate::rules::RULES;
use crate::wait::{config_folder, configured};

/// `Config.agent_waiting_flag_minutes`, known here at its default only.
const FLAG_SETTING: &str = "agent_waiting_flag_minutes";
const FLAG_SECONDS: f64 = 5.0 * 60.0;
/// `spawn_line.ITS_AGENTS`, `ASIDE`, `RESTING`, `WAITED_NAMED_MAX`.
const ITS_AGENTS: &str = "ses agents";
const ASIDE: &str = "attend ses agents, place rendue";
const RESTING: &str = "dort dans un sleep, place rendue";
const WAITED_NAMED_MAX: usize = 3;
const LIMIT: usize = 100;
/// How much of what a run last said a row shows.
const SAID_CHARS: usize = 60;

#[derive(Debug, PartialEq)]
pub struct List {
    /// The conversation asked, by an id of it; None: the caller's.
    session: Option<String>,
    all: bool,
    /// Only runs that moved this many seconds ago; None: all.
    within: Option<f64>,
    /// How many of the runs not at work; 0: every one.
    limit: usize,
}

/// `run_ledger.parse_since`, for a length of time (`6h`) or `all`; a date is Python's to read.
fn within(text: &str) -> Option<Option<f64>> {
    if text == "all" {
        return Some(None);
    }
    let text = text.trim();
    let unit = match text.chars().next_back()? {
        's' => 1.0,
        'm' => 60.0,
        'h' => 3600.0,
        'd' => 86_400.0,
        'w' => 604_800.0,
        _ => return None,
    };
    let count = text[..text.len() - 1].trim_end();
    let plain = !count.is_empty() && count.split('.').count() <= 2 && count.split('.').all(|part| !part.is_empty() && part.bytes().all(|byte| byte.is_ascii_digit()));
    plain.then(|| count.parse::<f64>().ok().map(|count| Some(count * unit))).flatten()
}

impl Short for List {
    fn parse(words: &[&str]) -> Option<Self> {
        let ["list", words @ ..] = words else { return None };
        let said = Options::read(words, &["--session-id", "--since", "--limit"], &["--all-sessions"])?;
        let (session, all) = (said.value("--session-id"), said.switched("--all-sessions"));
        let limit = said.value("--limit").map_or(Some(LIMIT), |text| text.bytes().all(|byte| byte.is_ascii_digit()).then(|| text.parse().ok()).flatten())?;
        (session.is_none() || !all).then_some(())?;
        Some(Self { session: session.map(str::to_owned), all, within: within(said.value("--since").unwrap_or("24h"))?, limit })
    }

    fn answer(&self, computer: &Computer) -> Sure<String> {
        if configured(&computer.home, &[FLAG_SETTING.to_owned()]) {
            return Err(Doubt("a setting it knows at its default only"));
        }
        let ledger = Ledger::read(&computer.folder, computer.now)?;
        let conversation = match (&self.session, self.all) {
            (_, true) => None,
            (Some(named), _) => Some(ledger.conversation_named(named)?),
            (None, _) => Some(caller::conversation(&ledger)?),
        };
        let since = self.within.map(|seconds| computer.now - seconds);
        let mut rows = Vec::new();
        for run in ledger.runs() {
            if (conversation.is_none() || Some(ledger.conversation_of(run)?) == conversation) && ledger.moved_since(run, since)? {
                rows.push((run, ledger.at_work(run)?));
            }
        }
        rows.sort_by(|(one, _), (other, _)| one.started_at.total_cmp(&other.started_at).then_with(|| one.run_id.cmp(&other.run_id)));
        let others = rows.iter().filter(|(_, at_work)| !at_work).count();
        let mut older = if self.limit == 0 { 0 } else { others.saturating_sub(self.limit) };
        let hidden = older;
        let shown: Vec<&Run> = rows.into_iter().filter(|(_, at_work)| *at_work || older == 0 || { older -= 1; false }).map(|(run, _)| run).collect();
        if shown.is_empty() {
            return Err(Doubt("no run to show"));
        }
        nothing_in_line(computer, conversation.as_deref(), &shown)?;
        let waiting = Waiting::look(computer, &ledger, &shown)?;
        let mut out = conversation.map_or_else(|| "All sessions (including unknown owners)\n".to_owned(), |conversation| format!("Session: {conversation}\n"));
        for run in shown {
            if run.foreign {
                return Err(Doubt("a run galaius did not start"));
            }
            let standing = ledger.standing(run)?;
            let cost = standing.cost.map_or_else(|| "—".to_owned(), |cost| format!("~${cost:.4}"));
            let said = waiting.said(run)?.unwrap_or_else(|| standing.last.to_owned());
            let said: String = said.chars().take(SAID_CHARS).collect();
            writeln!(out, "  {:8} {}  {:7} {:16} {cost:>10}  {said}", standing.status, short_id(&run.run_id), run.provider, run.name).map_err(|_| Doubt("no room"))?;
        }
        if hidden > 0 {
            writeln!(out, "\n… {hidden} older runs not shown: --limit 0 for all, or `galaius conversation recent --since 7d`.").map_err(|_| Doubt("no room"))?;
        }
        Ok(out)
    }
}

/// The line holds nothing this listing would say (`SpawnLine.session`, `waiting_said`): no spawn not started of the
/// conversation, no held turn of a run shown.  What a place there says is Python's.
fn nothing_in_line(computer: &Computer, conversation: Option<&str>, shown: &[&Run]) -> Sure<()> {
    let raw = computer.folder.read(&format!("#{}.state", RULES.line.state))?.unwrap_or_default();
    if raw.is_empty() {
        return Ok(());
    }
    let Ok(Value::Array(places)) = serde_json::from_slice(&raw) else { return Err(Doubt("a line it cannot read")) };
    let shown: HashSet<&str> = shown.iter().map(|run| run.run_id.as_str()).collect();
    let apart = |place: &Value| {
        let session = place.pointer("/spawn/session_id").and_then(Value::as_str);
        conversation.is_some_and(|conversation| session != Some(conversation)) && place.get("run_id").and_then(Value::as_str).is_some_and(|run| !shown.contains(run))
    };
    if places.iter().all(apart) { Ok(()) } else { Err(Doubt("a run in line")) }
}

/// What the runs waiting on their agents say in place of their last activity (`SpawnLine.waiting_said`).
struct Waiting<'a> {
    ledger: &'a Ledger<'a>,
    at_work: AtWork,
    now: f64,
}

impl<'a> Waiting<'a> {
    fn look(computer: &'a Computer, ledger: &'a Ledger<'a>, shown: &[&Run]) -> Sure<Self> {
        let running = |run: &Run| -> Option<RunRecord> {
            if run.kind != "process" || process::liveness(run.pid, None) != Liveness::Running {
                return None;
            }
            RunRecord::own(&computer.folder, &run.run_id).filter(|record| record.may_run() && record.process_running())
        };
        // Whose place counts is asked of the whole computer only once a run shown is at work here.
        let any = shown.iter().any(|run| running(run).is_some());
        let running: Vec<RunRecord> = if any { ledger.runs().filter_map(running).collect() } else { Vec::new() };
        let web_runs = config_folder(&computer.home).join("machine-agent-runs.json");
        Ok(Self { ledger, at_work: AtWork::look(&computer.folder, &running.iter().collect::<Vec<_>>(), &[], &web_runs, computer.now), now: computer.now })
    }

    fn said(&self, run: &Run) -> Sure<Option<String>> {
        let Some(away) = self.at_work.aside(&run.run_id) else { return Ok(None) };
        Ok(match away.entry {
            None => away.free.then(|| RESTING.to_owned()),
            Some(entry) if self.now - entry.carried_start() >= FLAG_SECONDS => Some(self.flagged(entry)?),
            Some(_) => away.free.then(|| ASIDE.to_owned()),
        })
    }

    /// `Aside.said`.
    fn flagged(&self, entry: &Aside) -> Sure<String> {
        let mut pending = Vec::new();
        for run_id in &entry.waits_on {
            if self.ledger.pending(run_id)? {
                pending.push(short_id(run_id));
            }
        }
        let named = pending[..pending.len().min(WAITED_NAMED_MAX)].join(", ");
        let more = if pending.len() > WAITED_NAMED_MAX { format!(" +{}", pending.len() - WAITED_NAMED_MAX) } else { String::new() };
        let whom = if named.is_empty() { ITS_AGENTS.to_owned() } else { named + &more };
        Ok(format!("attend {whom} depuis {:.0} min", (self.now - entry.carried_start()) / 60.0))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_forms_taken_here() {
        let parse = |words: &[&str]| List::parse(words);
        let own = |within, limit| Some(List { session: None, all: false, within, limit });
        assert_eq!(parse(&["list"]), own(Some(86_400.0), 100));
        assert_eq!(parse(&["list", "--since", "all", "--limit=0"]), own(None, 0));
        assert_eq!(parse(&["list", "--since", "1.5h"]), own(Some(5400.0), 100));
        assert_eq!(parse(&["list", "--session-id", "x"]), Some(List { session: Some("x".to_owned()), all: false, within: Some(86_400.0), limit: 100 }));
        for left in [&["list", "x"][..], &["list", "--foreign"], &["list", "--since", "2026-12-24"], &["list", "--since", "1..5h"], &["list", "--limit", "x"], &["list", "--all-sessions", "--session-id", "x"], &["list", "--help"], &["lists"]] {
            assert_eq!(parse(left), None, "{left:?}");
        }
    }
}
