//! What a file is by its name: how it is shown, and a table's rows. One table, whoever holds the file.

use serde::Deserialize;

/// How a file is shown.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Shown {
    /// Written words, as a document.
    Prose,
    /// Words as they are.
    Words,
    /// Rows, their columns parted by this letter.
    Table(char),
    Picture,
    Pdf,
    Sound,
    Video,
    /// Drawn by the server, from a project's own file.
    Office,
    /// Its name and its size: nothing here draws it.
    Facts,
}

/// Each way of being shown, and the endings of the names shown so. A name of no row is read as words.
const SHOWN: &[(Shown, &[&str])] = &[
    (Shown::Prose, &["md", "markdown", "mdx"]),
    (Shown::Table(','), &["csv"]),
    (Shown::Table('\t'), &["tsv"]),
    (Shown::Picture, &["png", "jpg", "jpeg", "gif", "webp", "avif", "bmp", "ico", "svg"]),
    (Shown::Video, &["mp4", "m4v", "webm", "mov", "mkv", "ogv", "avi"]),
    (Shown::Sound, &["wav", "mp3", "ogg", "oga", "opus", "flac", "m4a", "aac"]),
    (Shown::Pdf, &["pdf"]),
    (Shown::Office, &["docx", "xlsx", "xlsm"]),
    (
        Shown::Facts,
        &[
            "glb", "gltf", "obj", "stl", "fbx", "ply", "zip", "tar", "gz", "tgz", "bz2", "xz", "7z", "rar", "zst", "exe", "dll", "so", "dylib", "bin", "o", "a", "class", "jar", "pyc", "whl", "wasm", "onnx", "pt", "pth", "safetensors",
            "ckpt", "npy", "npz", "pkl", "parquet", "arrow", "feather", "h5", "hdf5", "sqlite", "sqlite3", "db", "xls", "pptx", "odt", "ods", "heic", "tif", "tiff", "psd", "ttf", "otf", "woff", "woff2", "eot", "iso", "dmg", "msg",
        ],
    ),
];

/// The end of a file's name, after its last point; "" for one without.
pub fn ending(name: &str) -> String {
    let name = name.rsplit('/').next().unwrap_or_default();
    name.rsplit_once('.').filter(|(before, _)| !before.is_empty()).map(|(_, ending)| ending.to_lowercase()).unwrap_or_default()
}

impl Shown {
    pub fn of(name: &str) -> Self {
        let ending = ending(name);
        SHOWN.iter().find(|(_, endings)| endings.contains(&&*ending)).map_or(Self::Words, |(shown, _)| *shown)
    }

    /// Whether a file known by its address alone is shown, whatever holds it.
    pub fn anywhere(self) -> bool {
        !matches!(self, Self::Facts | Self::Office)
    }

    /// Whether it is read as text.
    pub fn text(self) -> bool {
        matches!(self, Self::Prose | Self::Words | Self::Table(_))
    }
}

/// A project's office file as the server drew it (`…/files/view`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Drawing {
    pub state: String,
    /// Why there is none.
    #[serde(default)]
    pub said: String,
    #[serde(default)]
    pub body: Option<Body>,
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Body {
    /// A document, as a page's own marks.
    Document {
        html: String,
        #[serde(default)]
        truncated: bool,
    },
    #[serde(rename = "sheet")]
    Book { sheets: Vec<Leaf> },
    None { reason: String },
    #[serde(other)]
    Later,
}

/// One sheet of a workbook.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Leaf {
    pub name: String,
    pub rows: Vec<Vec<String>>,
    #[serde(default)]
    pub truncated: bool,
}

/// The rows of a table written as text (RFC 4180: a quoted field holds separators, line ends and doubled quotes).
pub fn rows(text: &str, separator: char) -> Vec<Vec<String>> {
    let (mut rows, mut row, mut field, mut quoted) = (Vec::new(), Vec::new(), String::new(), false);
    let mut letters = text.strip_prefix('\u{feff}').unwrap_or(text).chars().peekable();
    while let Some(letter) = letters.next() {
        match letter {
            '"' if quoted => {
                if letters.next_if_eq(&'"').is_some() { field.push('"') } else { quoted = false }
            }
            _ if quoted => field.push(letter),
            '"' if field.is_empty() => quoted = true,
            '\n' | '\r' => {
                if letter == '\r' {
                    letters.next_if_eq(&'\n');
                }
                row.push(std::mem::take(&mut field));
                rows.push(std::mem::take(&mut row));
            }
            _ if letter == separator => row.push(std::mem::take(&mut field)),
            _ => field.push(letter),
        }
    }
    if !field.is_empty() || !row.is_empty() {
        row.push(field);
        rows.push(row);
    }
    rows
}

#[cfg(test)]
mod tests {
    use super::{ending, rows, Body, Drawing, Shown};

    #[test]
    fn an_office_file_is_what_its_server_drew() {
        let read = |words: &str| serde_json::from_str::<Drawing>(words).unwrap().body;
        assert_eq!(read(r#"{"state":"ready","body":{"kind":"document","html":"<p>a</p>","blocked_images":1}}"#), Some(Body::Document { html: "<p>a</p>".into(), truncated: false }));
        assert!(matches!(read(r#"{"state":"ready","body":{"kind":"sheet","sheets":[{"name":"One","rows":[["a","b"]],"columns":2}]}}"#), Some(Body::Book { sheets }) if sheets[0].rows == [["a", "b"]]));
        assert_eq!([read(r#"{"state":"ready","body":{"kind":"none","reason":"too_large"}}"#), read(r#"{"state":"ready","body":{"kind":"mail"}}"#), read(r#"{"state":"pc_off","said":"Off"}"#)], [Some(Body::None { reason: "too_large".into() }), Some(Body::Later), None]);
    }

    #[test]
    fn a_name_says_how_its_file_is_shown() {
        let shown = |name| Shown::of(name);
        assert_eq!([shown("a/b/Report.PDF"), shown("t.csv"), shown("t.tsv"), shown("x.svg"), shown("notes.md")], [Shown::Pdf, Shown::Table(','), Shown::Table('\t'), Shown::Picture, Shown::Prose]);
        // No ending, one nobody named, a hidden file: words.
        assert_eq!([shown("Makefile"), shown("a.rs"), shown(".csv"), shown("")], [Shown::Words; 4]);
        assert_eq!((ending("a.b/c"), ending("x.tar.gz")), (String::new(), "gz".into()));
        assert!(!shown("a.docx").anywhere() && !shown("a.zip").anywhere() && shown("a.pdf").anywhere());
    }

    #[test]
    fn a_table_is_read_as_it_was_written() {
        assert_eq!(rows("a,b\r\n1,\"x, \"\"y\"\"\nz\"\n", ','), [vec!["a".to_owned(), "b".into()], vec!["1".into(), "x, \"y\"\nz".into()]]);
        assert_eq!(rows("\u{feff}a\tb\n\nc", '\t'), [vec!["a".to_owned(), "b".into()], vec![String::new()], vec!["c".into()]]);
        assert_eq!(rows("a,\n", ','), [["a", ""]]);
        assert!(rows("", ',').is_empty());
        // Never closed: read to its end.
        assert_eq!(rows("\"a,b", ','), [["a,b"]]);
    }
}
