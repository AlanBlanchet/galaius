use std::path::{Path, PathBuf};

/// Every source of the window but `Pressed`'s own.
fn sources(folder: &Path, found: &mut Vec<PathBuf>) {
    for entry in std::fs::read_dir(folder).unwrap() {
        let path = entry.unwrap().path();
        if path.is_dir() {
            sources(&path, found);
        } else if path.extension().is_some_and(|end| end == "rs") && !path.file_stem().is_some_and(|name| name == "kit" || name == "kit_test") {
            found.push(path);
        }
    }
}

#[test]
fn what_can_be_pressed_shows_the_hand() {
    // A menu's lines take their press from the component, and their pointer from what is drawn in them.
    let menu = |line: &str| line.contains("PopupMenuItem::element(") && line.contains("cursor_pointer()");
    let own = |line: &str| line.contains(".on_click(") || line.contains("cursor_pointer()") || line.contains("cleanable(true)");
    let mut found = Vec::new();
    sources(&Path::new(env!("CARGO_MANIFEST_DIR")).join("src"), &mut found);
    assert!(found.len() > 30, "the window's sources are read");
    let mut missing = Vec::new();
    for path in found {
        let source = std::fs::read_to_string(&path).unwrap();
        missing.extend(source.lines().enumerate().filter(|(_, line)| own(line) && !menu(line)).map(|(at, _)| format!("{}:{}", path.display(), at + 1)));
    }
    assert!(missing.is_empty(), "a press is given by `Pressed::on_press`, which puts the hand over it: {missing:#?}");
}
