//! An answer's text, from its markdown to blocks.

use pulldown_cmark::{CodeBlockKind, Event, HeadingLevel, Options, Parser, Tag, TagEnd};

use crate::look::Look;
use crate::node::{block, Block, Node, Press, Role, Run};
use crate::sign::Sign;

/// Blocks one inside another, at most: what an agent writes deeper stays words of the last one.
const DEEP: usize = 64;

/// What is open while the text is read: a block and the words gathered for it.
#[derive(Default)]
struct Open {
    block: Block,
    runs: Vec<Run>,
}

impl Open {
    /// The words gathered become a kid: a paragraph's own words, or, beside other blocks (an item of a list), words of theirs.
    fn settle(&mut self) {
        // The end of a code's last line opens no other.
        if let Some(last) = self.runs.last_mut().filter(|last| self.block.look == Look::Code && last.text.ends_with('\n')) {
            last.text.pop();
        }
        if !self.runs.is_empty() {
            self.block.kids.push(Node::Words(std::mem::take(&mut self.runs)));
        }
    }
}

fn opened(tag: &Tag<'_>, in_head: bool) -> Option<Block> {
    let (look, role) = match tag {
        Tag::Paragraph => (Look::Paragraph, Role::Paragraph),
        Tag::Heading { level, .. } => (Look::Heading, Role::Heading(if *level == HeadingLevel::H1 { 2 } else { *level as u8 })),
        Tag::BlockQuote(_) => (Look::Quote, Role::Quote),
        Tag::CodeBlock(CodeBlockKind::Fenced(_) | CodeBlockKind::Indented) => (Look::Code, Role::Code),
        Tag::List(None) => (Look::List, Role::List),
        Tag::List(Some(_)) => (Look::List, Role::Numbered),
        Tag::Item => (Look::Item, Role::Item),
        Tag::Table(_) => (Look::Table, Role::Table),
        Tag::TableHead | Tag::TableRow => (Look::Line, Role::Line),
        Tag::TableCell if in_head => (Look::HeadCell, Role::HeadCell),
        Tag::TableCell => (Look::Cell, Role::Cell),
        _ => return None,
    };
    Some(block(look).role(role))
}

/// Only an address a page may safely go to.
fn safe(address: &str) -> Option<String> {
    let scheme = address.split_once(':').map(|(scheme, _)| scheme.to_ascii_lowercase());
    matches!(scheme.as_deref(), Some("http" | "https" | "mailto")).then(|| address.to_owned())
}

/// `text` as blocks. HTML inside it is words, never elements. `keeps`: each line he typed stays a line.
pub fn read(text: &str, keeps: bool) -> Vec<Node> {
    let mut open = vec![Open::default()];
    let (mut bold, mut slanted, mut struck, mut links, mut head) = (0, 0, 0, Vec::<Option<String>>::new(), false);
    let mut deeper = 0;
    for event in Parser::new_ext(text, Options::ENABLE_TABLES | Options::ENABLE_STRIKETHROUGH | Options::ENABLE_TASKLISTS) {
        let mut say = |text: &str, code: bool, links: &[Option<String>]| {
            let run = Run { text: text.to_owned(), bold: bold > 0, slanted: slanted > 0, struck: struck > 0, code, link: links.last().cloned().flatten() };
            let Some(top) = open.last_mut() else { return };
            match top.runs.last_mut() {
                Some(last) if (last.bold, last.slanted, last.struck, last.code, &last.link) == (run.bold, run.slanted, run.struck, run.code, &run.link) => last.text.push_str(&run.text),
                _ => top.runs.push(run),
            }
        };
        match event {
            Event::Text(words) | Event::Html(words) | Event::InlineHtml(words) => say(&words, false, &links),
            Event::Code(words) => say(&words, true, &links),
            Event::SoftBreak if !keeps => say(" ", false, &links),
            Event::SoftBreak | Event::HardBreak => say("\n", false, &links),
            Event::TaskListMarker(done) => say(if done { "☑ " } else { "☐ " }, false, &links),
            Event::Start(Tag::Strong) => bold += 1,
            Event::End(TagEnd::Strong) => bold -= 1,
            Event::Start(Tag::Emphasis) => slanted += 1,
            Event::End(TagEnd::Emphasis) => slanted -= 1,
            Event::Start(Tag::Strikethrough) => struck += 1,
            Event::End(TagEnd::Strikethrough) => struck -= 1,
            Event::Start(Tag::Link { dest_url, .. } | Tag::Image { dest_url, .. }) => links.push(safe(&dest_url)),
            Event::End(TagEnd::Link | TagEnd::Image) => drop(links.pop()),
            Event::Start(tag) => {
                head |= matches!(tag, Tag::TableHead);
                if let Some(block) = opened(&tag, head) {
                    if open.len() > DEEP {
                        deeper += 1;
                        continue;
                    }
                    if let Some(top) = open.last_mut() {
                        top.settle();
                    }
                    open.push(Open { block, runs: Vec::new() });
                }
            }
            Event::End(end) => {
                head &= !matches!(end, TagEnd::TableHead);
                let closes = matches!(end, TagEnd::Paragraph | TagEnd::Heading(_) | TagEnd::BlockQuote(_) | TagEnd::CodeBlock | TagEnd::List(_) | TagEnd::Item | TagEnd::Table | TagEnd::TableHead | TagEnd::TableRow | TagEnd::TableCell);
                if closes && deeper > 0 {
                    deeper -= 1;
                } else if closes && open.len() > 1 {
                    if let Some(mut done) = open.pop() {
                        done.settle();
                        if let Some(top) = open.last_mut() {
                            top.block.kids.push(done.block.into());
                        }
                    }
                }
            }
            _ => {}
        }
    }
    let mut whole = open.swap_remove(0);
    whole.settle();
    whole.block.kids
}

/// Whether it is taken whole to be put elsewhere: code, or a quote (a mail, a message to send).
fn taken(block: &Block) -> bool {
    matches!(block.role, Role::Code | Role::Quote)
}

/// `text` as `read` gives it, each code and quote with a key that copies it (`name`: what the key is called). `of`: the key of
/// the row it stands in; `copied`: the one just copied.
pub fn keyed(text: &str, of: &str, name: &'static str, copied: Option<usize>) -> Vec<Node> {
    fn keys(nodes: &mut [Node], place: &mut usize, key: &dyn Fn(usize) -> Block) {
        for node in nodes {
            let Node::Block(one) = node else { continue };
            if taken(one) {
                let look = if one.role == Role::Code { Look::KeptCode } else { Look::KeptQuote };
                let held = Block { look, ..std::mem::take(one) };
                *one = block(Look::Kept).with(held).with(key(*place));
                *place += 1;
            } else {
                keys(&mut one.kids, place, key);
            }
        }
    }
    let mut nodes = read(text, false);
    keys(&mut nodes, &mut 0, &|place| {
        let sign = if copied == Some(place) { Sign::Done } else { Sign::Copy };
        block(Look::KeptKey).press(Press::Code(format!("{place} {of}"))).named(name).with(Node::Sign(sign, Look::CopySign))
    });
    nodes
}

/// The words of the code or quote at `place` in `text`, as he would write them himself.
pub fn copied(text: &str, place: usize) -> Option<String> {
    fn find<'a>(nodes: &'a [Node], left: &mut usize) -> Option<&'a Block> {
        nodes.iter().find_map(|node| {
            let Node::Block(one) = node else { return None };
            if !taken(one) {
                return find(&one.kids, left);
            }
            let here = *left == 0;
            *left = left.wrapping_sub(1);
            here.then_some(one)
        })
    }
    fn says(block: &Block, out: &mut String) {
        for kid in &block.kids {
            match kid {
                Node::Words(runs) => runs.iter().for_each(|run| out.push_str(&run.text)),
                Node::Block(one) => {
                    says(one, out);
                    out.push_str(match one.role {
                        Role::Item | Role::Line => "\n",
                        Role::Cell | Role::HeadCell => "\t",
                        _ => "\n\n",
                    });
                }
                _ => {}
            }
        }
    }
    let nodes = read(text, false);
    let mut left = place;
    let one = find(&nodes, &mut left)?;
    let mut out = String::new();
    says(one, &mut out);
    // Code is what was written, its lines and all; a shell reads a no-break space as a letter.
    Some(out.trim_end().replace(['\u{a0}', '\u{2007}', '\u{202f}'], " "))
}
