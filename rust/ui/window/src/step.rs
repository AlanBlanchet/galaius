//! A step's input read as fields (its JSON object, or the `key='value' other=…` words some PCs send): what its card shows,
//! line by line, never as the raw call.

use galaius_ui_core::api::TranscriptItem;
use serde_json::Value;

/// The fields that say, in words, why the step runs.
const WHY: [&str; 2] = ["description", "reason"];

/// One line of what a step was given: how deep it stands, its number in a list (« » under one), its name and its words.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Argument {
    pub depth: usize,
    pub mark: Option<String>,
    pub name: String,
    pub words: String,
}

pub fn says_why(name: &str) -> bool {
    WHY.contains(&name)
}

/// What a step was given, line by line; None: words that name no field.
pub fn arguments(input: &str) -> Option<Vec<Argument>> {
    let mut pairs = json(input).or_else(|| keywords(input))?;
    pairs.retain(|(_, value)| !value.trim().is_empty());
    let alone = pairs.len() == 1;
    let mut lines = Vec::new();
    for (name, words) in pairs {
        let held = serde_json::from_str::<Value>(&words).ok().or_else(|| literal(&words)).filter(|value| value.is_array() || value.is_object());
        let value = held.unwrap_or(Value::String(words));
        // A list alone needs no name over it.
        let name = if alone && !value.is_string() { String::new() } else { name };
        outline(&value, 0, None, name, &mut lines);
    }
    Some(lines)
}

/// `[{'question': 'Which?', 'many': True}]`, a list as a program writes it, read as the same list in JSON.
fn literal(text: &str) -> Option<Value> {
    let mut json = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(letter) = rest.chars().next() {
        if matches!(letter, '\'' | '"') {
            let (words, after) = quoted(&rest[1..], letter)?;
            json += &Value::String(words).to_string();
            rest = after;
        } else if letter.is_alphabetic() {
            let end = rest.find(|letter: char| !letter.is_alphanumeric()).unwrap_or(rest.len());
            json += match &rest[..end] {
                "True" => "true",
                "False" => "false",
                "None" => "null",
                _ => return None,
            };
            rest = &rest[end..];
        } else {
            json.push(letter);
            rest = &rest[letter.len_utf8()..];
        }
    }
    serde_json::from_str(&json).ok()
}

fn outline(value: &Value, depth: usize, mark: Option<String>, name: String, lines: &mut Vec<Argument>) {
    let words = match value {
        Value::Array(items) if !items.is_empty() => {
            let bare = name.is_empty() && mark.is_none();
            if !bare {
                lines.push(Argument { depth, mark, name, words: String::new() });
            }
            for (at, item) in items.iter().enumerate() {
                outline(item, depth + usize::from(!bare), Some(format!("{}.", at + 1)), String::new(), lines);
            }
            return;
        }
        Value::Object(members) if !members.is_empty() => {
            let bare = name.is_empty();
            let mut mark = mark;
            if !bare {
                lines.push(Argument { depth, mark: mark.take(), name, words: String::new() });
            }
            for (name, member) in members {
                outline(member, depth + usize::from(!bare), mark.clone(), name.clone(), lines);
                // Under a number, the others stand under the first.
                mark = mark.map(|_| String::new());
            }
            return;
        }
        Value::String(words) => words.clone(),
        other => other.to_string(),
    };
    lines.push(Argument { depth, mark, name, words });
}

/// A step's own sentence: the question it asks, else why it runs; None when it says neither.
pub fn titled(item: &TranscriptItem) -> Option<String> {
    let asked = [&item.text, &item.input].into_iter().filter(|said| said.contains("[{")).find_map(|said| question(said));
    asked.or_else(|| item.text.lines().find(|line| !line.trim().is_empty()).map(|line| line.trim().to_owned()))
}

/// The first question of a list of them, in its own words.
pub fn question(list: &str) -> Option<String> {
    let (_, after) = list.split_once("question\"").or_else(|| list.split_once("question'"))?;
    let after = after.trim_start().strip_prefix(':')?.trim_start();
    let quote = after.chars().next().filter(|quote| matches!(quote, '\'' | '"'))?;
    quoted(&after[1..], quote).map(|(words, _)| words)
}

fn json(input: &str) -> Option<Vec<(String, String)>> {
    let Value::Object(map) = serde_json::from_str::<Value>(input.trim()).ok()? else { return None };
    Some(map.into_iter().map(|(name, value)| (name, value.as_str().map_or_else(|| value.to_string(), str::to_owned))).collect())
}

/// `key='value' other="v" n=3 items=[…]`: each name and its value (quoted ones unescaped); None when the words do not
/// start as `name=`.
fn keywords(input: &str) -> Option<Vec<(String, String)>> {
    let mut pairs = Vec::new();
    let mut rest = input.trim();
    while !rest.is_empty() {
        let (name, after) = rest.split_once('=')?;
        if name.is_empty() || !name.chars().all(|letter| letter.is_alphanumeric() || letter == '_') {
            return None;
        }
        let (value, after) = match after.chars().next() {
            Some(quote @ ('\'' | '"')) => quoted(&after[1..], quote)?,
            _ => {
                // Unquoted: up to the next ` name=` (a list, a number, a word).
                let end = next_name(after).unwrap_or(after.len());
                (after[..end].trim().to_owned(), &after[end..])
            }
        };
        pairs.push((name.to_owned(), value));
        rest = after.trim_start();
    }
    (!pairs.is_empty()).then_some(pairs)
}

/// The quoted value starting after its opening `quote`, unescaped, and what follows its closing one.
fn quoted(text: &str, quote: char) -> Option<(String, &str)> {
    let mut value = String::new();
    let mut chars = text.char_indices();
    while let Some((at, letter)) = chars.next() {
        match letter {
            '\\' => match chars.next()?.1 {
                'n' => value.push('\n'),
                't' => value.push('\t'),
                other => value.push(other),
            },
            letter if letter == quote => return Some((value, &text[at + 1..])),
            letter => value.push(letter),
        }
    }
    None
}

/// Where the next ` name=` starts in `text` (its space), if any.
fn next_name(text: &str) -> Option<usize> {
    let bytes = text.as_bytes();
    (0..bytes.len()).find(|&at| {
        bytes[at] == b' ' && {
            let word: String = text[at + 1..].chars().take_while(|letter| letter.is_alphanumeric() || *letter == '_').collect();
            !word.is_empty() && text[at + 1 + word.len()..].starts_with('=')
        }
    })
}

#[cfg(test)]
#[path = "step_test.rs"]
mod tests;
