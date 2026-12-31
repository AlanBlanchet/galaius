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

fn element(block: &Block) -> &'static str {
    match block.role {
        _ if block.press.is_some() => "button",
        _ if block.goes.is_some() => "a",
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

fn run(out: &mut String, run: &Run) {
    let marks = [(run.bold, "b"), (run.slanted, "i"), (run.struck, "s"), (run.code, "code")];
    if let Some(link) = &run.link {
        out.push_str("<a target=_blank rel=noopener");
        attribute(out, "href", link);
        out.push('>');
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

/// The drawing itself stands once in the page (`sheet`).
fn sign(out: &mut String, sign: Sign, look: Look) {
    out.push_str("<svg aria-hidden=true");
    class(out, look);
    out.push_str("><use href=\"#s");
    number(out, sign as usize);
    out.push_str("\"/></svg>");
}

pub fn write(out: &mut String, node: &Node) {
    match node {
        Node::Block(block) => write_block(out, block, false),
        Node::Words(runs) => {
            out.push_str("<span>");
            runs.iter().for_each(|one| run(out, one));
            out.push_str("</span>");
        }
        Node::Sign(what, look) => sign(out, *what, *look),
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
            attribute(out, "src", &picture.address);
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
    let name = element(block);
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
    if let Some(key) = &block.key {
        attribute(out, "id", &id(key));
    }
    if marked {
        attribute(out, "data-v", &shown(block));
    }
    if let Some(press) = &block.press {
        attribute(out, "data-p", &press.word());
    }
    if let Some(address) = block.goes.as_ref().filter(|_| name == "a") {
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
            Node::Block(kid) if own => write_block(out, kid, true),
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

#[cfg(test)]
#[path = "html_test.rs"]
mod tests;
