use galaius_ui_core::folder::{child, crumbs, folder_of, is_folder, laid_out, name_of, FileView, FolderView, Kind, Mark, Text};
use serde_json::{from_value, json};

#[test]
fn a_path_says_the_folder_it_is_in_and_the_way_to_it() {
    for (path, folder, file) in [("", "", false), ("a/", "a", false), ("a/b.rs", "a", true), ("b.rs", "", true), ("a/b/", "a/b", false)] {
        assert_eq!((folder_of(path), !is_folder(path)), (folder, file), "{path}");
    }
    assert_eq!((name_of("a/b/"), name_of("a/c.md"), name_of("")), ("b", "c.md", ""));
    assert_eq!(crumbs("a/b/c.rs"), [("a", "a/".to_owned()), ("b", "a/b/".to_owned()), ("c.rs", "a/b/c.rs".to_owned())]);
    assert!(crumbs("").is_empty());
    assert_eq!((child("", "src", Kind::Folder), child("src", "a.rs", Kind::File)), ("src/".to_owned(), "src/a.rs".to_owned()));
}

#[test]
fn a_folder_is_read_whatever_its_computer_answers() {
    let away: FolderView = from_value(json!({ "state": "absent", "said": "None of your PCs holds this project's folder.", "pc": null, "pcs": [], "folder": "", "path": "", "entries": [], "truncated": false, "hidden": 0 })).unwrap();
    assert!(!away.ready() && away.only().is_none());
    let one: FolderView = from_value(json!({ "state": "ready", "said": "", "pc": { "id": "m", "name": "desk", "online": true, "last_seen_at": null }, "pcs": [], "folder": "work", "path": "", "hidden": 2, "truncated": false,
        "entries": [{ "name": "app", "kind": "folder", "size": null, "modified_at": null, "git": "modified" }] })).unwrap();
    assert_eq!((one.only(), one.entries[0].git), (Some("app"), Some(Mark::Modified)));
    let two: FolderView = from_value(json!({ "state": "ready", "entries": [{ "name": "README.md", "kind": "file", "size": 4, "modified_at": "2026-12-25T00:00:00Z", "git": "later", "versions": [{ "name": "README (1).md", "kind": "file", "size": 3 }] }] })).unwrap();
    assert_eq!((two.only(), two.entries[0].git, two.entries[0].versions.len(), two.readme().map(|entry| entry.name.as_str())), (None, None, 1, Some("README.md")));
}

#[test]
fn a_file_shows_as_what_it_is() {
    let file = |file: serde_json::Value| from_value::<FileView>(json!({ "state": "ready", "path": "a", "language": "rust", "file": file })).unwrap();
    let text = file(json!({ "path": "a", "size": 10, "kind": "text", "text": "ab", "truncated": true, "offset": 0, "end": 2, "content_type": "text/plain", "data": null }));
    assert_eq!(text.text(), Some(Text { words: "ab".into(), from: 0, to: 2, more: true }));
    let picture = file(json!({ "path": "a", "size": 3, "kind": "image", "text": null, "truncated": false, "content_type": "image/png", "data": "aGV5" }));
    assert_eq!((picture.text(), picture.picture()), (None, Some(b"hey".to_vec())));
    let other = file(json!({ "path": "a", "size": 3, "kind": "later", "text": null, "truncated": false }));
    assert_eq!((other.text(), other.picture()), (None, None));
}

#[test]
fn json_on_one_line_is_laid_out_and_keeps_every_token() {
    let packed = format!(r#"{{"a":0.0,"b":[],"c":[1,"x{{,:"],"d":{{"e":null}},"f":"{}"}}"#, "y".repeat(120));
    let laid = laid_out("a.json", &packed);
    assert!(laid.contains("\n  \"a\": 0.0,\n  \"b\": [],\n  \"c\": [\n    1,\n    \"x{,:\"\n  ],"), "{laid}");
    assert_eq!(serde_json::from_str::<serde_json::Value>(&laid).unwrap(), serde_json::from_str::<serde_json::Value>(&packed).unwrap());
    for (name, words) in [("a.txt", packed.as_str()), ("a.json", "{\"a\":1}"), ("a.json", &format!("{{{}", "x".repeat(130)))] {
        assert_eq!(laid_out(name, words), words);
    }
}
