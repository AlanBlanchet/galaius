use super::*;

fn told(input: &str) -> Vec<(usize, Option<String>, String, String)> {
    arguments(input).unwrap().into_iter().map(|line| (line.depth, line.mark, line.name, line.words)).collect()
}

fn line(depth: usize, mark: Option<&str>, name: &str, words: &str) -> (usize, Option<String>, String, String) {
    (depth, mark.map(str::to_owned), name.into(), words.into())
}

#[test]
fn a_call_reads_line_by_line_whichever_way_it_was_written() {
    for input in [r"command='ls -la' description='List files'", r#"{"command": "ls -la", "description": "List files", "cwd": ""}"#] {
        assert_eq!(told(input), [line(0, None, "command", "ls -la"), line(0, None, "description", "List files")]);
    }
    assert_eq!(told(r#"file_path="/tmp/a b.txt" limit=40"#), [line(0, None, "file_path", "/tmp/a b.txt"), line(0, None, "limit", "40")]);
    assert!(says_why("description") && !says_why("command"));
}

#[test]
fn quotes_inside_values_and_lists_that_do_not_read_stay_whole() {
    assert_eq!(told(r"command='echo \'hi\' && grep x=1 f' timeout=120000")[0].3, "echo 'hi' && grep x=1 f");
    assert_eq!(told("todos=[{'a': 1}, <b>] merge=True"), [line(0, None, "todos", "[{'a': 1}, <b>]"), line(0, None, "merge", "True")]);
}

#[test]
fn a_list_is_numbered_and_what_an_item_holds_stands_under_its_first_line() {
    let asked = r#"{"questions": [{"question": "Which one?", "options": [{"label": "A"}, {"label": "B"}]}]}"#;
    let written = r#"questions=[{'question': "Which one?", 'options': [{'label': 'A'}, {'label': 'B'}]}]"#;
    for input in [asked, written] {
        assert_eq!(told(input), [line(0, Some("1."), "question", "Which one?"), line(0, Some(""), "options", ""), line(1, Some("1."), "label", "A"), line(1, Some("2."), "label", "B")]);
    }
    assert_eq!(told(r#"{"paths": ["a", "b"], "deep": {"x": 1}}"#)[..3], [line(0, None, "paths", ""), line(1, Some("1."), "", "a"), line(1, Some("2."), "", "b")]);
}

#[test]
fn anything_else_names_no_field() {
    for input in ["just some words", "a = b", "command='unclosed", ""] {
        assert_eq!(arguments(input), None, "{input}");
    }
}

#[test]
fn a_step_is_named_by_its_question_or_its_reason() {
    let step = |text: &str, input: &str| TranscriptItem { text: text.into(), input: input.into(), ..serde_json::from_str(r#"{"at": 1, "kind": "step", "text": ""}"#).unwrap() };
    assert_eq!(titled(&step("", r#"questions=[{'question': "Which one's best?", 'options': []}]"#)).as_deref(), Some("Which one's best?"));
    assert_eq!(titled(&step("\nRun the tests\n", "command='x'")).as_deref(), Some("Run the tests"));
    assert_eq!(titled(&step("", "command='x'")), None);
}
