use super::*;

#[test]
fn keyword_words_read_as_why_main_and_rest() {
    let fields = Fields::read("command='ls -la' description='List files in current directory'").unwrap();
    assert_eq!(fields, Fields { why: Some("List files in current directory".into()), main: Some("ls -la".into()), rest: vec![] });
    let fields = Fields::read(r#"file_path="/tmp/a b.txt" limit=40 offset=10"#).unwrap();
    assert_eq!(fields.main.as_deref(), Some("/tmp/a b.txt"));
    assert_eq!(fields.rest, vec![("limit".into(), "40".into()), ("offset".into(), "10".into())]);
}

#[test]
fn quotes_inside_values_and_lists_stay_whole() {
    let fields = Fields::read(r"command='echo \'hi\' && grep x=1 f' timeout=120000").unwrap();
    assert_eq!(fields.main.as_deref(), Some("echo 'hi' && grep x=1 f"));
    let fields = Fields::read("todos=[{'a': 1}, {'b': 2}] merge=True").unwrap();
    assert_eq!(fields.main.as_deref(), Some("[{'a': 1}, {'b': 2}]"));
    assert_eq!(fields.rest, vec![("merge".into(), "True".into())]);
}

#[test]
fn a_question_reads_in_its_own_words() {
    for input in [r#"questions=[{'question': "Which one's best?", 'options': [{'label': 'A'}]}]"#, r#"{"questions": [{"question": "Which one's best?", "options": []}]}"#] {
        let fields = Fields::read(input).unwrap();
        assert_eq!((fields.why.as_deref(), fields.main), (Some("Which one's best?"), None));
    }
}

#[test]
fn json_inputs_read_the_same_and_anything_else_is_no_fields() {
    let fields = Fields::read(r#"{"pattern": "TODO", "path": "src", "output_mode": "content"}"#).unwrap();
    assert_eq!((fields.main.as_deref(), fields.rest.len()), (Some("TODO"), 2));
    assert_eq!(Fields::read("just some words"), None);
    assert_eq!(Fields::read("a = b"), None);
    assert_eq!(Fields::read("command='unclosed"), None);
    assert_eq!(name_words("file_path"), "file path");
}
