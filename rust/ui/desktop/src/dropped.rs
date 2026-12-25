//! Files let go on the window, handed to the platform's page as the browser would have: the same `dragover` and `drop`
//! at the same place, carrying real files. The page needs no word of the app: whatever takes a file there takes these.
//! Files copied in his folders and pasted are handed the same way, by a `paste` where he writes.
use std::path::{Path, PathBuf};

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use galaius_ui_core::api::FILE_BYTES;
use serde_json::json;

/// Lets `type` go at (`x`, `y`) of the page with `files` (name, kind, content) and what is `left` out (name, why), which
/// the page says in its box (`LEFT`, core/attach/dropAnywhere.ts).
const LET_GO: &str = r#"((type,x,y,files,left)=>{const data=new DataTransfer();if(left.length)data.setData("application/x-galaius-left",JSON.stringify(left));for(const [name,kind,body] of files)data.items.add(new File([Uint8Array.from(atob(body),c=>c.charCodeAt(0))],name,{type:kind}));(document.elementFromPoint(x,y)||document.body).dispatchEvent(new DragEvent(type,{bubbles:true,cancelable:true,composed:true,clientX:x,clientY:y,dataTransfer:data}))})"#;

/// Pastes `files` where he writes; what no box of the page takes stays what it was: their places (`text`), as words.
const PASTE: &str = r#"((text,files)=>{const data=new DataTransfer();for(const [name,kind,body] of files)data.items.add(new File([Uint8Array.from(atob(body),c=>c.charCodeAt(0))],name,{type:kind}));if((document.activeElement||document.body).dispatchEvent(new ClipboardEvent("paste",{bubbles:true,cancelable:true,composed:true,clipboardData:data})))document.execCommand("insertText",false,text)})"#;

fn kind(path: &Path) -> &'static str {
    match path.extension().and_then(|end| end.to_str()).unwrap_or("").to_ascii_lowercase().as_str() {
        "pdf" => "application/pdf",
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "webp" => "image/webp",
        "gif" => "image/gif",
        "svg" => "image/svg+xml",
        "txt" | "md" => "text/plain",
        "csv" => "text/csv",
        "json" => "application/json",
        "mp3" => "audio/mpeg",
        "wav" => "audio/wav",
        "mp4" => "video/mp4",
        "zip" => "application/zip",
        "docx" => "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xlsx" => "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pptx" => "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        _ => "",
    }
}

fn script(event: &str, (x, y): (i32, i32), files: &[(String, &str, String)], left: &[(String, &str)]) -> String {
    format!("{LET_GO}({},{x},{y},{},{})", json!(event), json!(files), json!(left))
}

fn named(path: &Path) -> String {
    path.file_name().map(|name| name.to_string_lossy().into_owned()).unwrap_or_default()
}

/// They are held over the page: it shows where they would go. Their names alone, nothing is read yet.
pub fn over(paths: &[PathBuf], at: (i32, i32)) -> String {
    script("dragover", at, &paths.iter().map(|path| (named(path), kind(path), String::new())).collect::<Vec<_>>(), &[])
}

/// Why the file at `path` cannot go into a message, in the page's word for it; else its content.
fn content(path: &Path) -> Result<Vec<u8>, &'static str> {
    let about = std::fs::metadata(path).map_err(|_| "unread")?;
    if about.is_dir() {
        return Err("folder");
    }
    if about.len() > FILE_BYTES {
        return Err("large");
    }
    // A pipe or a device never ends: a plain file alone is read.
    about.is_file().then(|| std::fs::read(path).ok()).flatten().ok_or("unread")
}

/// Each file with its content, and each one left out with why.
#[allow(clippy::type_complexity)]
fn read(paths: &[PathBuf]) -> (Vec<(String, &'static str, String)>, Vec<(String, &'static str)>) {
    let (mut files, mut left) = (Vec::new(), Vec::new());
    for path in paths {
        match content(path) {
            Ok(body) => files.push((named(path), kind(path), STANDARD.encode(body))),
            Err(why) => left.push((named(path), why)),
        }
    }
    (files, left)
}

/// They were let go on the page.
pub fn drop(paths: &[PathBuf], at: (i32, i32)) -> String {
    let (files, left) = read(paths);
    script("drop", at, &files, &left)
}

/// They were copied in his folders and pasted in the page. None can be read: their places go in as words.
pub fn paste(paths: &[PathBuf]) -> String {
    let text = paths.iter().map(|path| path.to_string_lossy()).collect::<Vec<_>>().join("\n");
    let (files, _) = read(paths);
    if files.is_empty() {
        return format!("document.execCommand(\"insertText\",false,{})", json!(text));
    }
    format!("{PASTE}({},{})", json!(text), json!(files))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_file_let_go_is_handed_whole_under_its_name_and_what_is_left_out_says_why() {
        let folder = std::env::temp_dir().join(format!("galaius-dropped-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let file = folder.join("l'été \"1\".pdf");
        std::fs::write(&file, b"%PDF").unwrap();
        let big = folder.join("big.bin");
        std::fs::File::create(&big).unwrap().set_len(FILE_BYTES + 1).unwrap();
        let read = json!([["l'été \"1\".pdf", "application/pdf", STANDARD.encode(b"%PDF")]]);
        let said = drop(&[file.clone(), folder.clone(), big, folder.join("gone.txt")], (3, 4));
        assert!(said.ends_with(&format!("(\"drop\",3,4,{read},{})", json!([[named(&folder), "folder"], ["big.bin", "large"], ["gone.txt", "unread"]]))), "{said}");
        assert!(over(&[file.clone()], (3, 4)).contains("\"dragover\",3,4"));
        let pasted = paste(&[file.clone(), folder.clone()]);
        let places = format!("{}\n{}", file.display(), folder.display());
        assert!(pasted.ends_with(&format!("({},{read})", json!(places))), "{pasted}");
        assert_eq!(paste(&[folder.clone()]), format!("document.execCommand(\"insertText\",false,{})", json!(folder.display().to_string())));
        std::fs::remove_dir_all(&folder).unwrap();
    }
}
