//! Files let go on the window, handed to the platform's page as the browser would have: the same `dragover` and `drop`
//! at the same place, carrying real files. The page needs no word of the app: whatever takes a file there takes these.
//! Files copied in his folders and pasted are handed the same way, by a `paste` where he writes.
use std::path::{Path, PathBuf};

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use serde_json::json;

/// The most one file may weigh, as the page's own box says it (`FILE_BYTES`, core/attach/attachFiles.ts).
const FILE_BYTES: u64 = 100 * 1024 * 1024;

/// Lets `type` go at (`x`, `y`) of the page with `files`: name, kind, content.
const LET_GO: &str = r#"((type,x,y,files)=>{const data=new DataTransfer();for(const [name,kind,body] of files)data.items.add(new File([Uint8Array.from(atob(body),c=>c.charCodeAt(0))],name,{type:kind}));(document.elementFromPoint(x,y)||document.body).dispatchEvent(new DragEvent(type,{bubbles:true,cancelable:true,composed:true,clientX:x,clientY:y,dataTransfer:data}))})"#;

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

fn script(event: &str, (x, y): (i32, i32), files: &[(String, &str, String)]) -> String {
    format!("{LET_GO}({},{x},{y},{})", json!(event), json!(files))
}

fn named(path: &Path) -> String {
    path.file_name().map(|name| name.to_string_lossy().into_owned()).unwrap_or_default()
}

/// They are held over the page: it shows where they would go. Their names alone, nothing is read yet.
pub fn over(paths: &[PathBuf], at: (i32, i32)) -> String {
    script("dragover", at, &paths.iter().map(|path| (named(path), kind(path), String::new())).collect::<Vec<_>>())
}

/// Each file with its content. A folder, a file past `FILE_BYTES` or one that cannot be read is left out.
fn read(paths: &[PathBuf]) -> Vec<(String, &'static str, String)> {
    let one = |path: &PathBuf| {
        let about = std::fs::metadata(path).ok().filter(|about| about.is_file() && about.len() <= FILE_BYTES);
        let body = about.and_then(|_| std::fs::read(path).ok());
        if body.is_none() {
            eprintln!("galaius-desktop: a file given to the window was not read (a folder, too big, or not readable)");
        }
        body.map(|body| (named(path), kind(path), STANDARD.encode(body)))
    };
    paths.iter().filter_map(one).collect()
}

/// They were let go on the page.
pub fn drop(paths: &[PathBuf], at: (i32, i32)) -> String {
    script("drop", at, &read(paths))
}

/// They were copied in his folders and pasted in the page. None can be read: their places go in as words.
pub fn paste(paths: &[PathBuf]) -> String {
    let text = paths.iter().map(|path| path.to_string_lossy()).collect::<Vec<_>>().join("\n");
    let files = read(paths);
    if files.is_empty() {
        return format!("document.execCommand(\"insertText\",false,{})", json!(text));
    }
    format!("{PASTE}({},{})", json!(text), json!(files))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_file_let_go_is_handed_whole_under_its_name_and_a_folder_is_not() {
        let folder = std::env::temp_dir().join(format!("galaius-dropped-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let file = folder.join("l'été \"1\".pdf");
        std::fs::write(&file, b"%PDF").unwrap();
        let said = drop(&[file.clone(), folder.clone()], (3, 4));
        assert!(said.ends_with(&format!("(\"drop\",3,4,{})", json!([["l'été \"1\".pdf", "application/pdf", STANDARD.encode(b"%PDF")]]))), "{said}");
        assert!(over(&[file.clone()], (3, 4)).contains("\"dragover\",3,4"));
        let pasted = paste(&[file.clone(), folder.clone()]);
        let places = format!("{}\n{}", file.display(), folder.display());
        assert!(pasted.ends_with(&format!("({},{})", json!(places), json!([["l'été \"1\".pdf", "application/pdf", STANDARD.encode(b"%PDF")]]))), "{pasted}");
        assert_eq!(paste(&[folder.clone()]), format!("document.execCommand(\"insertText\",false,{})", json!(folder.display().to_string())));
        std::fs::remove_dir_all(&folder).unwrap();
    }
}
