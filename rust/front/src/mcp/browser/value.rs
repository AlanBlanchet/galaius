//! Values that cross a page's boundary (Playwright's own form of them), and their texts as Python writes them: a step reads
//! the same whichever server ran it.

use std::collections::HashMap;

use serde_json::{json, Map, Number, Value};

/// `value` as the driver takes it (`_js_handle.serialize_argument`).
pub fn argument(value: &Value) -> Value {
    json!({"value": sent(value, &mut 0), "handles": []})
}

fn sent(value: &Value, ids: &mut u64) -> Value {
    match value {
        Value::Null => json!({"v": "null"}),
        Value::Bool(said) => json!({"b": said}),
        Value::Number(number) => json!({"n": number}),
        Value::String(text) => json!({"s": text}),
        Value::Array(items) => {
            *ids += 1;
            let id = *ids;
            json!({"a": items.iter().map(|item| sent(item, ids)).collect::<Vec<_>>(), "id": id})
        }
        Value::Object(fields) => {
            *ids += 1;
            let id = *ids;
            json!({"o": fields.iter().map(|(key, value)| json!({"k": key, "v": sent(value, ids)})).collect::<Vec<_>>(), "id": id})
        }
    }
}

/// The plain value of an answer made of texts, numbers, lists and objects; anything else reads as null.
pub fn plain(answer: &Value) -> Value {
    if let Some(items) = answer["a"].as_array() {
        return items.iter().map(plain).collect();
    }
    if let Some(fields) = answer["o"].as_array() {
        return fields.iter().filter_map(|field| Some((field["k"].as_str()?.to_owned(), plain(&field["v"])))).collect::<Map<_, _>>().into();
    }
    ["s", "n", "b"].iter().find_map(|key| answer.get(key)).cloned().unwrap_or(Value::Null)
}

/// What a script answered as JSON, written as Python's `json.dumps(value, ensure_ascii=False, default=str)`; None: nothing.
pub fn rendered(answer: &Value) -> Option<String> {
    if matches!(answer["v"].as_str(), Some("undefined" | "null")) || answer.is_null() {
        return None;
    }
    let mut writer = Writer { text: String::new(), known: HashMap::new(), open: Vec::new() };
    writer.write(answer);
    Some(writer.text)
}

struct Writer<'a> {
    text: String,
    /// The lists and objects read so far, by their number: a later mention names one of them.
    known: HashMap<u64, &'a Value>,
    /// Those being written: a mention of one of them would never end.
    open: Vec<u64>,
}

impl<'a> Writer<'a> {
    fn write(&mut self, value: &'a Value) {
        if let Some(id) = value["ref"].as_u64() {
            match self.known.get(&id).copied().filter(|_| !self.open.contains(&id)) {
                Some(known) => self.write(known),
                None => self.text.push_str("\"[Circular]\""),
            }
        } else if let Some(special) = value["v"].as_str() {
            self.text.push_str(match special {
                "undefined" | "null" => "null",
                "-0" => "-0.0",
                other => other, // NaN, Infinity, -Infinity: as `json.dumps` writes them
            });
        } else if let Some(items) = value["a"].as_array() {
            self.within(value, '[', ']', |writer| {
                for (index, item) in items.iter().enumerate() {
                    writer.text.push_str(if index > 0 { ", " } else { "" });
                    writer.write(item);
                }
            });
        } else if let Some(fields) = value["o"].as_array() {
            self.within(value, '{', '}', |writer| {
                for (index, field) in fields.iter().enumerate() {
                    writer.text.push_str(if index > 0 { ", " } else { "" });
                    writer.quoted(field["k"].as_str().unwrap_or_default());
                    writer.text.push_str(": ");
                    writer.write(&field["v"]);
                }
            });
        } else if let Some(Value::Number(number)) = value.get("n") {
            self.text.push_str(&number_text(number));
        } else if let Some(said) = value["b"].as_bool() {
            self.text.push_str(if said { "true" } else { "false" });
        } else if let Some(date) = value["d"].as_str() {
            self.quoted(&date_text(date));
        } else if let Some(big) = value["bi"].as_str() {
            self.text.push_str(big);
        } else if let Some(error) = value["e"]["m"].as_str() {
            self.quoted(error);
        } else {
            self.quoted(["s", "u"].iter().find_map(|key| value[key].as_str()).unwrap_or_default());
        }
    }

    fn within(&mut self, value: &'a Value, first: char, last: char, inside: impl FnOnce(&mut Self)) {
        let id = value["id"].as_u64().unwrap_or_default();
        self.known.insert(id, value);
        self.open.push(id);
        self.text.push(first);
        inside(self);
        self.text.push(last);
        self.open.pop();
    }

    fn quoted(&mut self, text: &str) {
        self.text.push_str(&Value::from(text).to_string());
    }
}

/// A date as Python's `str(datetime)` in UTC: `2026-12-25T04:05:06.700Z` is `2026-12-25 04:05:06.700000+00:00`.
fn date_text(date: &str) -> String {
    let date = date.trim_end_matches('Z').replacen('T', " ", 1);
    match date.split_once('.') {
        Some((whole, part)) if part.bytes().any(|digit| digit != b'0') => format!("{whole}.{part:0<6}+00:00"),
        Some((whole, _)) => format!("{whole}+00:00"),
        None => format!("{date}+00:00"),
    }
}

pub fn number_text(number: &Number) -> String {
    match number.as_f64().filter(|_| number.is_f64()) {
        Some(float) => float_text(float),
        None => number.to_string(),
    }
}

/// `repr` of a Python float.
pub fn float_text(float: f64) -> String {
    let shortest = format!("{float:e}");
    let Some((digits, exponent)) = shortest.split_once('e').and_then(|(digits, exponent)| Some((digits, exponent.parse::<i32>().ok()?))) else {
        return shortest;
    };
    if (-4..16).contains(&exponent) {
        let fixed = float.to_string();
        return if fixed.contains('.') { fixed } else { format!("{fixed}.0") };
    }
    format!("{digits}e{}{:02}", if exponent < 0 { '-' } else { '+' }, exponent.abs())
}

/// `format(value, "g")`, for the size of a scale: between 0.0001 and a million.
pub fn short_text(value: f64) -> String {
    let whole = value.abs().log10().floor().max(-4.0) as i32;
    let fixed = format!("{value:.*}", (5 - whole).max(0) as usize);
    if fixed.contains('.') { fixed.trim_end_matches('0').trim_end_matches('.').to_owned() } else { fixed }
}

/// `repr` of a Python text.
pub fn quoted(text: &str) -> String {
    let quote = if text.contains('\'') && !text.contains('"') { '"' } else { '\'' };
    let mut said = String::with_capacity(text.len() + 2);
    said.push(quote);
    for letter in text.chars() {
        let code = letter as u32;
        match letter {
            '\n' => said.push_str("\\n"),
            '\r' => said.push_str("\\r"),
            '\t' => said.push_str("\\t"),
            '\\' => said.push_str("\\\\"),
            _ if letter == quote => said.extend(['\\', quote]),
            _ if printable(letter) => said.push(letter),
            _ if code <= 0xff => said.push_str(&format!("\\x{code:02x}")),
            _ if code <= 0xffff => said.push_str(&format!("\\u{code:04x}")),
            _ => said.push_str(&format!("\\U{code:08x}")),
        }
    }
    said.push(quote);
    said
}

fn printable(letter: char) -> bool {
    letter == ' '
        || !(letter.is_control()
            || letter.is_whitespace()
            || matches!(letter as u32, 0xad | 0x600..=0x605 | 0x200b..=0x200f | 0x202a..=0x202e | 0x2060..=0x206f | 0xe000..=0xf8ff | 0xfeff))
}

/// The first `most` characters of `text`.
pub fn first(text: &str, most: usize) -> &str {
    text.char_indices().nth(most).map_or(text, |(end, _)| &text[..end])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_answer_reads_as_python_writes_it() {
        let answer = json!({"o": [
            {"k": "a", "v": {"a": [{"n": 1}, {"n": 2.5}, {"v": "null"}, {"s": "é\n\"x"}, {"b": true}], "id": 2}},
            {"k": "n", "v": {"v": "NaN"}},
            {"k": "d", "v": {"d": "1970-01-01T00:00:00.000Z"}},
            {"k": "t", "v": {"d": "1970-01-01T00:00:00.120Z"}},
            {"k": "again", "v": {"ref": 2}},
            {"k": "self", "v": {"ref": 1}},
            {"k": "big", "v": {"n": 1e21}},
            {"k": "small", "v": {"n": 1e-7}},
            {"k": "none", "v": {"a": [], "id": 3}},
        ], "id": 1});
        let list = r#"[1, 2.5, null, "é\n\"x", true]"#;
        let expected = format!(
            r#"{{"a": {list}, "n": NaN, "d": "1970-01-01 00:00:00+00:00", "t": "1970-01-01 00:00:00.120000+00:00", "again": {list}, "self": "[Circular]", "big": 1e+21, "small": 1e-07, "none": []}}"#
        );
        assert_eq!(rendered(&answer).as_deref(), Some(expected.as_str()));
        assert_eq!(rendered(&json!({"v": "undefined"})), None);
        assert_eq!(rendered(&json!({"v": "-0"})).as_deref(), Some("-0.0"));
    }

    #[test]
    fn numbers_and_texts_read_as_python_writes_them() {
        for (float, text) in [(0.1, "0.1"), (2.0, "2.0"), (1e16, "1e+16"), (123456789.5, "123456789.5"), (0.0001, "0.0001"), (0.00001, "1e-05"), (0.0, "0.0")] {
            assert_eq!(float_text(float), text);
        }
        for (float, text) in [(4.266_666_7, "4.26667"), (1.0, "1"), (1.5, "1.5"), (12.345_678, "12.3457"), (100_000.4, "100000")] {
            assert_eq!(short_text(float), text);
        }
        for (said, text) in [("it's", "\"it's\""), ("a'\"b", "'a\\'\"b'"), ("a\u{a0}\u{1}\n’", "'a\\xa0\\x01\\n’'")] {
            assert_eq!(quoted(said), text);
        }
        assert_eq!(first("éàü", 2), "éà");
    }

    #[test]
    fn an_argument_goes_and_comes_back() {
        let value = json!({"k": [1, "é", null, true, 1.5], "o": {}});
        assert_eq!(plain(&argument(&value)["value"]), value);
    }
}
