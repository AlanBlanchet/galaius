//! A description written as HTML.

use galaius_screen::look::Look;
use galaius_screen::node::{Block, Node, Role, Run};
use galaius_screen::sign::Sign;

/// `text` where words stand, or inside a quoted attribute.
pub(crate) fn escape(out: &mut String, text: &str) {
    for letter in text.chars() {
        match letter {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            _ => out.push(letter),
        }
    }
}

pub(crate) fn attribute(out: &mut String, name: &str, value: &str) {
    out.push(' ');
    out.push_str(name);
    out.push_str("=\"");
    escape(out, value);
    out.push('"');
}

/// The class of `look`, its place in the table (`sheet`).
fn class(out: &mut String, look: Look) {
    if look != Look::Plain {
        out.push_str(" class=l");
        number(out, look as usize);
    }
}

pub(crate) fn number(out: &mut String, number: usize) {
    if number > 9 {
        self::number(out, number / 10);
    }
    out.push(char::from(b'0' + (number % 10) as u8));
}

/// How a description is written.
#[derive(Clone, Copy, PartialEq, Eq)]
enum As {
    /// For a page of ours; `marked`: with the number of what it shows, for the page to know it again.
    Page { marked: bool },
    /// As lines placed in a page that is not ours, read there until that page draws its own: nothing in them is named,
    /// pressed or leads anywhere, and each sign brings its own drawing. They name nothing of the page they stand in.
    Lines,
}

fn element(block: &Block, lines: bool) -> &'static str {
    match block.role {
        _ if block.press.is_some() && !lines => "button",
        _ if block.goes.is_some() && !lines => "a",
        Role::Plain => "div",
        Role::Paragraph => "p",
        Role::Heading(0..=2) => "h2",
        Role::Heading(3) => "h3",
        Role::Heading(_) => "h4",
        Role::List => "ul",
        Role::Numbered => "ol",
        Role::Item => "li",
        Role::Quote => "blockquote",
        Role::Code => "pre",
        Role::Table => "table",
        Role::Line => "tr",
        Role::HeadCell => "th",
        Role::Cell => "td",
    }
}

fn run(out: &mut String, run: &Run, lines: bool) {
    let marks = [(run.bold, "b"), (run.slanted, "i"), (run.struck, "s"), (run.code, "code")];
    match &run.link {
        // Written as a link, with no address.
        Some(_) if lines => out.push_str("<a>"),
        Some(link) => {
            out.push_str("<a target=_blank rel=noopener");
            attribute(out, "href", link);
            out.push('>');
        }
        None => {}
    }
    for (_, mark) in marks.iter().filter(|(on, _)| *on) {
        out.extend(["<", mark, ">"]);
    }
    escape(out, &run.text);
    for (_, mark) in marks.iter().rev().filter(|(on, _)| *on) {
        out.extend(["</", mark, ">"]);
    }
    if run.link.is_some() {
        out.push_str("</a>");
    }
}

/// The name of a sign's drawing in a page of ours, and among lines: the page they stand in may name its own things.
const SIGN: &str = "s";
const LINES_SIGN: &str = "lines-s";

/// The drawing itself stands once beside what shows it: in the page (`sheet`), or at the head of the lines.
fn sign(out: &mut String, sign: Sign, look: Look, lines: bool) {
    out.push_str("<svg aria-hidden=true");
    class(out, look);
    out.extend(["><use href=\"#", if lines { LINES_SIGN } else { SIGN }]);
    number(out, sign as usize);
    out.push_str("\"/></svg>");
}

/// Whether a part of the path of `address` climbs out of where it stands, or stays there (`..`, `.`, however written).
fn climbs(address: &str) -> bool {
    let path = address.split(['?', '#']).next().unwrap_or_default();
    path.split(['/', '\\']).any(|part| matches!(part.to_ascii_lowercase().replace("%2e", ".").as_str(), "." | ".."))
}

/// Whether `address` is a file of ours, named whole: on this server, under `/v1/`, no part climbing.
fn ours(address: &str) -> bool {
    address.starts_with('/') && !address.starts_with("//") && address.contains("/v1/") && !climbs(address)
}

pub fn write(out: &mut String, node: &Node) {
    node_as(out, node, As::Page { marked: false });
}

fn node_as(out: &mut String, node: &Node, how: As) {
    let lines = how == As::Lines;
    match node {
        Node::Block(block) => block_as(out, block, how),
        Node::Words(runs) => {
            out.push_str("<span>");
            runs.iter().for_each(|one| run(out, one, lines));
            out.push_str("</span>");
        }
        Node::Sign(what, look) => sign(out, *what, *look, lines),
        // The box he writes in is no line.
        Node::Field(_) if lines => {}
        Node::Field(field) => {
            out.push_str("<textarea rows=1");
            class(out, field.look);
            attribute(out, "placeholder", &field.hint);
            attribute(out, "aria-label", &field.hint);
            out.push_str("></textarea>");
        }
        // Its room is its look's: it moves nothing when it comes.
        Node::Picture(picture) => {
            out.push_str("<img loading=lazy decoding=async");
            class(out, picture.look);
            attribute(out, "alt", &picture.name);
            // Among lines only a file of ours is asked for; in a page of ours, none of this server that climbs. Its
            // room stays either way.
            let asked = if lines { ours(&picture.address) } else { !(picture.address.starts_with('/') && climbs(&picture.address)) };
            if asked {
                attribute(out, "src", &picture.address);
            }
            out.push('>');
        }
    }
}

/// The page's name for the row of `key`: never one of its own parts', whatever a line is called.
pub fn id(key: &str) -> String {
    format!("r-{key}")
}

/// `marked`: with the number of what it shows, for the page to know it again.
pub fn write_block(out: &mut String, block: &Block, marked: bool) {
    block_as(out, block, As::Page { marked });
}

fn block_as(out: &mut String, block: &Block, how: As) {
    let (lines, marked) = (how == As::Lines, how == As::Page { marked: true });
    let name = element(block, lines);
    out.extend(["<", name]);
    match block.tint {
        None => class(out, block.look),
        Some(tint) => {
            out.push_str(" class=\"l");
            number(out, block.look as usize);
            out.push_str(" t");
            number(out, tint as usize);
            out.push('"');
        }
    }
    if let Some(key) = block.key.as_ref().filter(|_| !lines) {
        attribute(out, "id", &id(key));
    }
    if marked {
        attribute(out, "data-v", &shown(block));
    }
    if let Some(press) = block.press.as_ref().filter(|_| !lines) {
        attribute(out, "data-p", &press.word());
    }
    // An address of this server that climbs leads nowhere.
    if let Some(address) = block.goes.as_ref().filter(|address| name == "a" && !(address.starts_with('/') && climbs(address))) {
        attribute(out, "href", address);
        // A file and another site open beside the page, another screen in its place.
        if address.contains("/v1/") || address.starts_with("http") {
            out.push_str(" target=_blank rel=noopener");
        }
    }
    if let Some(called) = block.name {
        attribute(out, "aria-label", called);
    }
    out.push('>');
    // Each thing in it is known by its own mark, where each has a name.
    let own = marked && block.opens();
    for kid in &block.kids {
        match kid {
            Node::Block(kid) if own => block_as(out, kid, As::Page { marked: true }),
            kid if lines => node_as(out, kid, As::Lines),
            kid => write(out, kid),
        }
    }
    out.extend(["</", name, ">"]);
}

/// What `block` shows, in a few letters.
pub fn shown(block: &Block) -> String {
    let (mut mark, mut word) = (block.mark(), String::new());
    while mark > 0 {
        word.push(char::from(b"0123456789abcdefghijklmnopqrstuv"[(mark & 31) as usize]));
        mark >>= 5;
    }
    word
}

/// Blocks, each marked.
pub fn rows<'a>(rows: impl IntoIterator<Item = &'a Block>) -> String {
    let mut out = String::new();
    rows.into_iter().for_each(|row| write_block(&mut out, row, true));
    out
}

/// The signs `block` shows, each once.
fn signs(block: &Block, found: &mut Vec<Sign>) {
    for kid in &block.kids {
        match kid {
            Node::Block(kid) => signs(kid, found),
            Node::Sign(sign, _) if !found.contains(sign) => found.push(*sign),
            _ => {}
        }
    }
}

/// Blocks as lines for a page that is not ours (`As::Lines`), the drawings of their signs first.
pub fn lines(rows: &[Block]) -> String {
    let mut found = Vec::new();
    rows.iter().for_each(|row| signs(row, &mut found));
    let mut out = String::from("<svg aria-hidden=true class=signs>");
    for sign in found {
        out.extend(["<symbol id=\"", LINES_SIGN]);
        number(&mut out, sign as usize);
        out.push_str("\" viewBox=\"0 0 24 24\">");
        for (path, opaque) in sign.paths() {
            out.push_str("<path opacity=\"");
            number(&mut out, usize::from(*opaque) / 100);
            out.push('.');
            number(&mut out, usize::from(*opaque) % 100 / 10);
            number(&mut out, usize::from(*opaque) % 10);
            out.extend(["\" d=\"", path, "\"/>"]);
        }
        out.push_str("</symbol>");
    }
    out.push_str("</svg>");
    rows.iter().for_each(|row| block_as(&mut out, row, As::Lines));
    out
}

#[cfg(test)]
#[path = "html_test.rs"]
mod tests;
