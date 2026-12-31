//! What a step of an agent's work says: its kind in a word, then what it acted on. A kind of step is a row of `KINDS`.
//! What the agent wrote for itself in its own language is kept for commands alone, where it says what the command is for.

use galaius_ui_core::api::TranscriptItem;

use crate::words::{Language, Words as _};

/// The longest a line says of a command, and of anything else (characters).
const COMMAND: usize = 140;
const OTHER: usize = 90;

/// What a kind of step acts on, found in what the call was given.
#[derive(Clone, Copy)]
enum On {
    /// The agent's words for it, else the command.
    Command,
    /// A file, by its last name.
    File,
    /// The first of these the call names, else all it was given.
    Named(&'static [&'static str]),
    /// An address, without its scheme.
    Address,
    /// What it said.
    Words,
    Nothing,
    /// The call's own name: nothing else is known of it.
    Itself,
}

type Kind = (fn(Language) -> &'static str, On, &'static [&'static str]);

/// The first that names the call; the last is any other. A `*` stands for any start or end.
static KINDS: [Kind; 13] = [
    (|l| l.command(), On::Command, &["Bash", "Shell", "shell", "exec_command", "commandExecution"]),
    (|l| l.file_read(), On::File, &["Read", "NotebookRead", "LS", "read_file"]),
    (|l| l.edit(), On::File, &["Edit", "MultiEdit", "NotebookEdit", "fileChange", "Edit files", "apply_patch"]),
    (|l| l.file_written(), On::File, &["Write", "create_file", "keep_file"]),
    (|l| l.looked_up(), On::Named(&["pattern", "query"]), &["Grep", "Glob"]),
    (|l| l.web(), On::Named(&["query"]), &["WebSearch", "web_search"]),
    (|l| l.web(), On::Address, &["WebFetch"]),
    (|l| l.browser(), On::Nothing, &["navigate", "run_actions", "get_page_state", "get_interactive_elements", "measure_ui", "verify_ui", "review_ui", "record", "*screenshot"]),
    (|l| l.draft(), On::Named(&["title"]), &["draft_save"]),
    (|l| l.asks_him(), On::Words, &["AskUserQuestion"]),
    (|l| l.thinking(), On::Words, &["thinking"]),
    (|l| l.plan(), On::Nothing, &["TodoWrite", "TaskCreate", "TaskUpdate", "TaskList", "TaskGet"]),
    (|l| l.tool(), On::Itself, &["*"]),
];

/// Never a line of the work: a word between agents (they stand in their own list), and what a program does to run itself.
const LEFT_OUT: [&str; 13] = ["Agent", "Task", "SendMessage", "message", "received", "ListAgents", "agent_*", "agents_*", "ToolSearch", "TaskStop", "TaskOutput", "BashOutput", "KillShell"];

fn names(pattern: &str, call: &str) -> bool {
    match (pattern.strip_prefix('*'), pattern.strip_suffix('*')) {
        (Some(end), _) => call.ends_with(end),
        (None, Some(start)) => call.starts_with(start),
        (None, None) => call == pattern,
    }
}

/// The server a call was made to, and its own name (`mcp__<server>__<call>`, `mcp__<server>__ext__<service>__<call>`).
fn call(tool: &str) -> (&str, &str) {
    let Some((server, call)) = tool.strip_prefix("mcp__").and_then(|named| named.split_once("__")) else { return ("", tool) };
    match call.strip_prefix("ext__").and_then(|named| named.split_once("__")) {
        Some((service, call)) => (service, call),
        None => (server, call),
    }
}

/// `text` on one line, `most` characters at most.
fn clipped(text: &str, most: usize) -> String {
    let flat = text.split_whitespace().collect::<Vec<_>>().join(" ");
    match flat.char_indices().nth(most) {
        Some(_) => flat.chars().take(most - 1).chain(['…']).collect(),
        None => flat,
    }
}

/// What a call was given as `name`, in any of the shapes its record writes (`name='…'`, `"name": "…"`, `name=…`); its record
/// may have cut it.
fn given(input: &str, name: &str) -> Option<String> {
    let mut from = 0;
    while let Some(at) = input[from..].find(name).map(|at| from + at) {
        from = at + name.len();
        let whole = !input[..at].ends_with(|letter: char| letter.is_alphanumeric() || letter == '_');
        let after = input[from..].trim_start_matches(['"', '\'']).trim_start();
        let Some(value) = after.strip_prefix(['=', ':']).filter(|_| whole).map(str::trim_start) else { continue };
        let Some(quote) = value.chars().next().filter(|first| matches!(first, '"' | '\'')) else {
            return value.split(|letter: char| letter.is_whitespace() || letter == ',' || letter == ')').next().map(str::to_owned).filter(|value| !value.is_empty());
        };
        let (mut said, mut letters) = (String::new(), value[1..].chars());
        while let Some(letter) = letters.next().filter(|letter| *letter != quote) {
            said.push(match letter {
                '\\' => match letters.next() {
                    Some('n') => ' ',
                    Some(other) => other,
                    None => break,
                },
                other => other,
            });
        }
        return Some(said);
    }
    None
}

/// A command without the folder it runs in.
fn command(input: &str) -> String {
    let whole = given(input, "command").unwrap_or_else(|| input.to_owned());
    let mut shown = whole.trim();
    while let Some(rest) = shown.strip_prefix("cd ").and_then(|rest| rest.find(['&', ';', '\n']).map(|at| rest[at..].trim_start_matches(['&', ';', '\n', ' ']))).filter(|rest| !rest.is_empty()) {
        shown = rest;
    }
    shown.to_owned()
}

fn on(item: &TranscriptItem, on: On, itself: &str) -> String {
    let (input, text) = (item.input.as_str(), item.text.trim());
    match on {
        On::Command if text.is_empty() => clipped(&command(input), COMMAND),
        On::Command => clipped(text, COMMAND),
        On::Words => clipped(text.lines().next().unwrap_or_default(), COMMAND),
        On::File => {
            let path = ["file_path", "path", "notebook_path"].iter().find_map(|name| given(input, name)).unwrap_or_default();
            clipped(path.trim_end_matches(['/', '\\']).rsplit(['/', '\\']).next().unwrap_or_default(), OTHER)
        }
        On::Named(names) => clipped(&names.iter().find_map(|name| given(input, name)).unwrap_or_default(), OTHER),
        On::Address => {
            let address = given(input, "url").unwrap_or_else(|| input.to_owned());
            clipped(address.split_once("://").map_or(address.as_str(), |(_, rest)| rest).trim_end_matches('/'), OTHER)
        }
        On::Nothing => String::new(),
        On::Itself if itself.is_empty() => clipped(text, OTHER),
        On::Itself => itself.replace('_', " "),
    }
}

/// Its kind in a word (an outside tool: the server it is of), and what it acted on; None: no line of the work.
pub fn said(item: &TranscriptItem, language: Language) -> Option<(String, String)> {
    let (server, call) = call(item.tool.as_deref().unwrap_or_default());
    if LEFT_OUT.iter().any(|pattern| names(pattern, call)) {
        return None;
    }
    let (words, acts, _) = KINDS.iter().find(|(_, _, tools)| tools.iter().any(|pattern| names(pattern, call))).unwrap_or(&KINDS[KINDS.len() - 1]);
    let kind = match acts {
        On::Itself if !server.is_empty() => {
            let mut letters = server.chars();
            letters.next().map(|first| first.to_uppercase().chain(letters).collect::<String>()).unwrap_or_default().replace('_', " ")
        }
        _ => words(language).to_owned(),
    };
    Some((kind, on(item, *acts, call)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_step_says_its_kind_and_what_it_acted_on_never_what_the_program_does_to_run() {
        let step = |tool: &str, text: &str, input: &str| said(&TranscriptItem { tool: Some(tool.into()), text: text.into(), input: input.into(), ..TranscriptItem::default() }, Language::French).map(|(kind, on)| format!("{kind} · {on}"));
        for (tool, text, input, says) in [
            ("Bash", "Read the notes", "command='x'", "Commande · Read the notes"),
            ("Bash", "", "command='cd /a/b && cd c; ls -la\\n | head'", "Commande · ls -la | head"),
            ("Bash", "", "cd /a/b", "Commande · cd /a/b"),
            ("Read", "", "file_path='/tmp/s/it\\'s é.diff'", "Lecture · it's é.diff"),
            ("Read", "", "{\"file_path\": \"C:\\\\a\\\\b.rs\"}", "Lecture · b.rs"),
            ("Write", "", "file_path='/tmp/a.py' content='path=1'", "Écriture · a.py"),
            ("Grep", "", "glob='*.rs' pattern=\"fn main\"", "Recherche · fn main"),
            ("WebFetch", "", "url='https://a.io/docs/' prompt='x'", "Web · a.io/docs"),
            ("mcp__galaius__run_actions", "Look at the page", "[{'type': 'click'}]", "Navigateur · "),
            ("mcp__galaius__ext__galaius__draft_save", "", "kind='text' title='Pour Claire'", "Brouillon · Pour Claire"),
            ("mcp__galaius__conversation_search", "", "query='x'", "Galaius · conversation search"),
            ("mcp__galaius__ext__google_drive__list", "", "", "Google drive · list"),
            ("Skill", "", "", "Outil · Skill"),
        ] {
            assert_eq!(step(tool, text, input).as_deref(), Some(says), "{tool} {input}");
        }
        for tool in ["ToolSearch", "TaskStop", "SendMessage", "mcp__galaius__agent_send", "Agent", "received"] {
            assert_eq!(step(tool, "x", "y"), None, "{tool}");
        }
        assert_eq!(clipped(&"é".repeat(200), 5), "éééé…");
        assert_eq!((given("a_path='x'", "path"), given("path=", "path"), given("path='cut", "path")), (None, None, Some("cut".into())));
    }
}
