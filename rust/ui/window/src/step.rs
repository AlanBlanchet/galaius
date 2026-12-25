//! A step's input read as fields (its JSON object, or the `key='value' other=…` words some PCs send): what its card shows as
//! words, never as the raw call (visual-critic e2b7f56c: « command='ls' description='…' »).

/// The fields a card leads with, in this order: what the step does to (its command, file, pattern, address, question).
const MAIN: [&str; 9] = ["command", "cmd", "file_path", "path", "pattern", "url", "query", "prompt", "code"];
/// The field that says, in words, why the step runs.
const WHY: [&str; 2] = ["description", "reason"];

/// A step as its card shows it: why (words), what it acts on (code), and its other fields (name, value).
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Fields {
    pub why: Option<String>,
    pub main: Option<String>,
    pub rest: Vec<(String, String)>,
}

impl Fields {
    pub fn read(input: &str) -> Option<Self> {
        let pairs = json(input).or_else(|| keywords(input))?;
        let mut fields = Self::default();
        for (name, value) in pairs {
            if value.trim().is_empty() {
                continue;
            }
            if name == "questions" {
                fields.why = question(&value).or(Some(value));
            } else if fields.why.is_none() && WHY.contains(&name.as_str()) {
                fields.why = Some(value);
            } else if fields.main.is_none() && MAIN.contains(&name.as_str()) {
                fields.main = Some(value);
            } else {
                fields.rest.push((name, value));
            }
        }
        // No field named as one: the first one is what it acts on.
        if fields.main.is_none() && !fields.rest.is_empty() {
            fields.main = Some(fields.rest.remove(0).1);
        }
        Some(fields)
    }
}

/// The first question of a list of them, in its own words.
pub fn question(list: &str) -> Option<String> {
    let (_, after) = list.split_once("question\"").or_else(|| list.split_once("question'"))?;
    let after = after.trim_start().strip_prefix(':')?.trim_start();
    let quote = after.chars().next().filter(|quote| matches!(quote, '\'' | '"'))?;
    quoted(&after[1..], quote).map(|(words, _)| words)
}

/// A field's name as words: `file_path` → « file path ».
pub fn name_words(name: &str) -> String {
    name.replace('_', " ")
}

fn json(input: &str) -> Option<Vec<(String, String)>> {
    let serde_json::Value::Object(map) = serde_json::from_str::<serde_json::Value>(input.trim()).ok()? else { return None };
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
