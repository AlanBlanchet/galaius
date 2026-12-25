//! What each step of an agent is: one word, what its size counts, and the tools it stands for. Another kind of step is a row
//! of `KINDS`. How a step went and its size come from its run's record, read once the conversation is on screen.

use std::collections::HashMap;
use std::time::Duration;

use galaius_ui_core::api::{ItemKind, StepFact, StepFacts, TranscriptItem};
use galaius_ui_core::client::Error;
use gpui_kit::*;

use crate::shown::Row;
use crate::view::Galaius;
use crate::words::{fill, Language, Words as _};

/// The conversation's lines are drawn before their sizes are asked.
const AFTER_LINES: Duration = Duration::from_millis(600);
/// While its agent works, the steps that came are asked together, not one by one.
const AT_WORK: Duration = Duration::from_secs(3);
/// Reads after which a step its record says nothing of is left without a size: the record is written a moment after the
/// conversation.
const TRIES: u8 = 4;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Size {
    /// The lines it returned or wrote.
    Lines,
    /// The lines it put in and took out.
    Change,
}

pub struct Kind {
    words: fn(Language) -> &'static str,
    pub size: Option<Size>,
    /// The calls it stands for, by their own name; a `*` stands for any end or start.
    tools: &'static [&'static str],
}

/// The first whose `tools` names the call; the last is any other tool.
static KINDS: [Kind; 13] = [
    Kind { words: |l| l.command(), size: Some(Size::Lines), tools: &["Bash", "Shell", "shell", "exec_command", "commandExecution"] },
    Kind { words: |l| l.file_read(), size: Some(Size::Lines), tools: &["Read", "NotebookRead", "LS", "read_file"] },
    Kind { words: |l| l.edit(), size: Some(Size::Change), tools: &["Edit", "MultiEdit", "NotebookEdit", "fileChange", "Edit files", "apply_patch"] },
    Kind { words: |l| l.file_written(), size: Some(Size::Lines), tools: &["Write"] },
    Kind { words: |l| l.looked_up(), size: Some(Size::Lines), tools: &["Grep", "Glob"] },
    Kind { words: |l| l.web(), size: None, tools: &["WebSearch", "WebFetch"] },
    Kind { words: |l| l.agent(), size: None, tools: &["Agent", "Task", "SendMessage", "message", "received", "ListAgents", "agent_*", "agents_*"] },
    Kind {
        words: |l| l.browser(),
        size: None,
        tools: &["navigate", "run_actions", "get_page_state", "get_interactive_elements", "measure_ui", "verify_ui", "review_ui", "record", "*screenshot*"],
    },
    Kind { words: |l| l.file(), size: None, tools: &["create_file", "draft_save"] },
    Kind { words: |l| l.question(), size: None, tools: &["AskUserQuestion"] },
    Kind { words: |l| l.thinking(), size: None, tools: &["thinking"] },
    Kind { words: |l| l.plan(), size: None, tools: &["TodoWrite", "TaskCreate", "TaskUpdate", "TaskList", "TaskGet"] },
    Kind { words: |l| l.tool(), size: Some(Size::Lines), tools: &["*"] },
];

fn names(pattern: &str, call: &str) -> bool {
    match (pattern.strip_prefix('*'), pattern.strip_suffix('*')) {
        (Some(""), _) => true,
        (Some(end), None) => call.ends_with(end),
        (Some(_), Some(_)) => call.contains(pattern.trim_matches('*')),
        (None, Some(start)) => call.starts_with(start),
        (None, None) => call == pattern,
    }
}

/// The server a call was made to and the call's own name (`mcp__<server>__<call>`; a service of his reached through a server
/// is that service: `mcp__<server>__ext__<service>__<call>`).
fn call(tool: &str) -> (Option<&str>, &str) {
    tool.strip_prefix("mcp__").and_then(|named| named.split_once("__")).map_or((None, tool), |(server, call)| {
        let service = call.strip_prefix("ext__").and_then(|named| named.split_once("__")).map_or(server, |(service, _)| service);
        (Some(service), call.rsplit("__").next().unwrap_or(call))
    })
}

fn place(tool: Option<&str>) -> usize {
    let (_, call) = call(tool.unwrap_or(""));
    KINDS.iter().position(|kind| kind.tools.iter().any(|pattern| names(pattern, call))).unwrap_or(KINDS.len() - 1)
}

pub fn kind(tool: Option<&str>) -> &'static Kind {
    &KINDS[place(tool)]
}

/// Whether a step runs a command.
pub fn runs(tool: Option<&str>) -> bool {
    place(tool) == 0
}

/// Whether two steps read as one line: the same kind, and for a tool of no kind the same words.
pub fn alike(one: Option<&str>, other: Option<&str>) -> bool {
    let (a, b) = (place(one), place(other));
    a == b && (a + 1 < KINDS.len() || words(one, Language::English) == words(other, Language::English))
}

/// The words that name a step's tool: its kind's; a tool of no kind, its server's.
pub fn words(tool: Option<&str>, language: Language) -> String {
    let kind = kind(tool);
    match call(tool.unwrap_or("")).0 {
        Some(server) if std::ptr::eq(kind, &KINDS[KINDS.len() - 1]) => {
            let named = server.split('_').map(|word| {
                let mut letters = word.chars();
                letters.next().map(|first| first.to_uppercase().chain(letters).collect::<String>()).unwrap_or_default()
            });
            named.collect::<Vec<_>>().join(" ")
        }
        _ => (kind.words)(language).to_owned(),
    }
}

/// Whether `words` are only a name a machine gave something (« f:1cctHJjqah2FEnDHnkbACwll »): nothing to read.
pub fn machine_name(words: &str) -> bool {
    let of = |is: fn(&char) -> bool| words.chars().any(|letter| is(&letter));
    words.len() >= 20 && words.chars().all(|letter| letter.is_ascii_alphanumeric() || "-_:".contains(letter)) && of(char::is_ascii_digit) && of(char::is_ascii_uppercase) && of(char::is_ascii_lowercase)
}

/// `1284` → « 1,284 » (« 1 284 » in French).
fn grouped(count: u64, language: Language) -> String {
    let digits = count.to_string();
    let mut out = String::new();
    for (at, digit) in digits.chars().enumerate() {
        if at > 0 && (digits.len() - at) % 3 == 0 {
            out.push(if language == Language::French { '\u{202f}' } else { ',' });
        }
        out.push(digit);
    }
    out
}

/// How the steps of one line went and what they count together.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Told {
    pub failed: usize,
    pub refused: usize,
    /// Every one of them went through.
    pub done: bool,
    /// The record holds one of them without its end.
    pub open: bool,
    lines: u64,
    added: u64,
    removed: u64,
}

impl Told {
    fn of<'a>(facts: impl Iterator<Item = Option<&'a StepFact>>) -> Self {
        let mut told = Self { done: true, ..Self::default() };
        for fact in facts {
            let ok = fact.and_then(|fact| fact.ok);
            told.done &= ok == Some(true);
            let Some(fact) = fact else { continue };
            told.open |= ok.is_none();
            told.refused += usize::from(ok == Some(false) && fact.refused);
            told.failed += usize::from(ok == Some(false) && !fact.refused);
            told.lines += fact.lines.unwrap_or(0);
            told.added += fact.added.unwrap_or(0);
            told.removed += fact.removed.unwrap_or(0);
        }
        told
    }

    /// Its size at the end of its line: the parts, `Some(true)` for lines put in, `Some(false)` for lines taken out.
    pub fn size(&self, size: Option<Size>, language: Language) -> Vec<(Option<bool>, String)> {
        match size {
            Some(Size::Lines) if self.lines > 0 => vec![(None, fill(if self.lines > 1 { language.lines() } else { language.one_line() }, grouped(self.lines, language)))],
            Some(Size::Change) => [(true, '+', self.added), (false, '−', self.removed)]
                .into_iter()
                .filter(|(_, _, count)| *count > 0)
                .map(|(put_in, sign, count)| (Some(put_in), format!("{sign}{}", grouped(count, language))))
                .collect(),
            _ => Vec::new(),
        }
    }
}

/// A step among its run's: its moment, its tool, and its place among the calls sharing both.
pub type Which = (u64, String, usize);

/// What the open conversation's record says of its steps.
#[derive(Default)]
pub struct Facts {
    held: HashMap<Which, StepFact>,
    /// How many reads said nothing final of a step.
    asked: HashMap<Which, u8>,
    reading: Option<Task<()>>,
    clock: Option<Task<()>>,
}

pub fn which<'a>(steps: impl Iterator<Item = (f64, Option<&'a str>)>) -> Vec<Which> {
    let mut seen = HashMap::<(u64, String), usize>::new();
    steps
        .map(|(at, tool)| {
            let call = (at.to_bits(), tool.unwrap_or("").to_owned());
            let place = seen.entry(call.clone()).or_default();
            *place += 1;
            (call.0, call.1, *place - 1)
        })
        .collect()
}

/// The steps `lines[first..end]`, each known by its place among the ones of its moment.
pub fn steps_of(lines: &[TranscriptItem], first: usize, end: usize) -> Vec<Which> {
    let Some(at) = lines.get(first).map(|line| line.at) else { return Vec::new() };
    let from = lines[..first].iter().rposition(|line| line.at != at).map_or(0, |line| line + 1);
    let steps = which(lines[from..end].iter().filter(|line| line.kind == ItemKind::Step).map(|line| (line.at, line.tool.as_deref())));
    let before = lines[from..first].iter().filter(|line| line.kind == ItemKind::Step).count();
    steps.into_iter().skip(before).collect()
}

impl Facts {
    pub fn told(&self, lines: &[TranscriptItem], first: usize, end: usize) -> Told {
        Told::of(steps_of(lines, first, end).iter().map(|step| self.held.get(step)))
    }
}

impl Galaius {
    /// The steps shown whose record is not known, or said them still at work.
    fn facts_due(&self) -> Vec<Which> {
        let steps = self.rows_shown.iter().filter_map(|row| if let Row::Steps { first, end } = *row { Some(steps_of(&self.state.lines, first, end)) } else { None });
        steps.flatten().filter(|step| self.facts.asked.get(step).is_none_or(|tries| *tries < TRIES) && self.facts.held.get(step).is_none_or(|fact| fact.ok.is_none())).collect()
    }

    /// Asks how the steps shown went and their sizes, the ones not known yet, one read at a time.
    pub(crate) fn read_facts(&mut self, cx: &mut Context<Self>) {
        let (Some(reads), Some(run)) = (self.reads.clone(), self.state.selected.clone()) else { return };
        let due = self.facts_due();
        let Some(since) = due.iter().map(|(at, ..)| f64::from_bits(*at)).min_by(f64::total_cmp) else { return };
        if self.facts.reading.is_some() {
            return;
        }
        // Each read that found nothing waits longer for the next.
        let tries = due.iter().filter_map(|step| self.facts.asked.get(step)).max().copied().unwrap_or(0);
        let wait = if self.open_at_work() { AT_WORK } else { AFTER_LINES * 3u32.pow(tries.into()) };
        self.facts.reading = Some(cx.spawn(async move |view, cx| {
            cx.background_executor().timer(wait).await;
            let read = reads.ask(StepFacts { workspace: reads.workspace().to_owned(), run, since }).await;
            let _ = view.update(cx, |view, cx| view.facts_read(due, read, cx));
        }));
    }

    fn facts_read(&mut self, due: Vec<Which>, read: Result<Vec<StepFact>, Error>, cx: &mut Context<Self>) {
        self.facts.reading = None;
        let known = read.is_ok();
        // Not known to this server, or not its to say: the steps read without a size.
        let refused = matches!(read, Err(Error::Refused(_)));
        let calls: Vec<StepFact> = read.unwrap_or_default().into_iter().filter(|fact| fact.kind == "tool").collect();
        for (step, fact) in which(calls.iter().map(|fact| (fact.at, fact.tool.as_deref()))).into_iter().zip(&calls) {
            self.facts.held.insert(step, fact.clone());
        }
        // A step its record does not hold, or left without an end once the run is over, is not asked for ever.
        let over = !self.open_at_work();
        for step in &due {
            if refused {
                self.facts.asked.insert(step.clone(), TRIES);
            } else if known && (over || !self.facts.held.contains_key(step)) {
                *self.facts.asked.entry(step.clone()).or_default() += 1;
            }
        }
        cx.notify();
        // Steps that came during the read, or not written yet.
        if known && self.facts_due().iter().any(|step| over || !due.contains(step)) {
            self.read_facts(cx);
        }
    }

    /// The clock of the step at work goes on while nothing else is drawn.
    pub(crate) fn keep_time(&mut self, cx: &mut Context<Self>) {
        if self.facts.clock.is_some() || !self.goes_on() {
            return;
        }
        self.facts.clock = Some(cx.spawn(async move |view, cx| loop {
            cx.background_executor().timer(Duration::from_secs(1)).await;
            let goes_on = view.update(cx, |view, cx| {
                cx.notify();
                if !view.goes_on() {
                    view.facts.clock = None;
                }
                view.facts.clock.is_some()
            });
            if !goes_on.unwrap_or(false) {
                return;
            }
        }));
    }
}

#[cfg(test)]
mod tests {
    use galaius_ui_core::api::{StepFact, TranscriptItem};

    use super::{alike, steps_of, machine_name, words, Language, Size, Told};
    use Language::{English, French};

    fn step(at: f64, tool: &str) -> TranscriptItem {
        serde_json::from_value(serde_json::json!({"at": at, "kind": "step", "text": "", "tool": tool})).unwrap()
    }

    #[test]
    fn every_tool_is_one_kind_in_his_language() {
        let named = |tool: &str| (words(Some(tool), English), words(Some(tool), French));
        for (tool, english, french) in [
            ("Bash", "Command", "Commande"),
            ("NotebookRead", "Read", "Lecture"),
            ("MultiEdit", "Edit", "Modification"),
            ("mcp__galaius__take_screenshot", "Browser", "Navigateur"),
            ("mcp__galaius__agent_spawn", "Agent", "Agent"),
            ("TaskUpdate", "Plan", "Plan"),
            ("mcp__google_drive__list", "Google Drive", "Google Drive"),
            ("mcp__galaius__ext__google_drive__me_example_com_read", "Google Drive", "Google Drive"),
            ("mcp__galaius__ext__galaius__note_save", "Galaius", "Galaius"),
            ("Odd", "Tool", "Outil"),
        ] {
            assert_eq!(named(tool), (english.to_owned(), french.to_owned()), "{tool}");
        }
        assert!(machine_name("f:1cctHJjqah2FEnDHnkbACwll-jmwopeRp"));
        assert!(!machine_name("src/places/overview_of_December2026.rs") && !machine_name("https://example.com/A1b2c3d4e5") && !machine_name("overview_of_the_month_2026") && !machine_name("Invoices"));
        assert!(alike(Some("Grep"), Some("Glob")) && !alike(Some("Read"), Some("Write")));
        assert!(!alike(Some("mcp__notion__find"), Some("mcp__drive__find")));
    }

    #[test]
    fn a_line_of_steps_says_how_they_went_and_their_size_together() {
        let fact = |ok: Option<bool>, lines: u64, refused: bool| StepFact { ok, refused, lines: Some(lines), added: Some(12), removed: Some(0), ..StepFact::default() };
        let two = [fact(Some(true), 1_200, false), fact(Some(true), 84, false)];
        let told = Told::of(two.iter().map(Some));
        assert!(told.done && told.failed == 0);
        assert_eq!(told.size(Some(Size::Lines), English), [(None, "1,284 lines".to_owned())]);
        assert_eq!(told.size(Some(Size::Change), French), [(Some(true), "+24".to_owned())]);
        assert!(told.size(None, English).is_empty());
        assert_eq!(Told::of([Some(&fact(Some(true), 1, false))].into_iter()).size(Some(Size::Lines), French), [(None, "1 ligne".to_owned())]);
        assert_eq!(Told::of([Some(&fact(Some(false), 0, true))].into_iter()).refused, 1);
        assert!(!Told::of([Some(&two[0]), None].into_iter()).done);
        let open = |ok| Told::of([Some(&fact(ok, 0, false)), None].into_iter()).open;
        assert_eq!((open(None), open(Some(true))), (true, false));
    }

    #[test]
    fn calls_of_one_moment_keep_their_place_from_wherever_they_are_read() {
        let lines = [step(1.0, "Read"), step(2.0, "Read"), step(2.0, "Bash"), step(2.0, "Read"), step(3.0, "Read")];
        let whole = steps_of(&lines, 0, 5);
        assert_eq!(whole.iter().map(|step| step.2).collect::<Vec<_>>(), [0, 0, 0, 1, 0]);
        assert_eq!(steps_of(&lines, 3, 5), whole[3..]);
        assert!(steps_of(&lines, 5, 5).is_empty());
    }
}
