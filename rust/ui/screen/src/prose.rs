//! An answer's text, from its markdown to blocks.

use pulldown_cmark::{CodeBlockKind, Event, HeadingLevel, Options, Parser, Tag, TagEnd};

use crate::look::Look;
use crate::node::{block, Block, Node, Role, Run};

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
