//! The style sheet of every look, and the whole page a server sends.

use std::fmt::Write as _;

use galaius_screen::conversation::Conversation;
use galaius_screen::look::{Along, Colour, Look, Place, Style, WIDE};
use galaius_screen::node::{Block, Node};

use crate::html;

fn colour(colour: Colour) -> String {
    format!("var(--c{})", colour as usize)
}

fn px(value: f32) -> String {
    if value == 0.0 { "0".into() } else { format!("{value}px") }
}

fn four(sides: [f32; 4]) -> String {
    sides.map(px).join(" ")
}

/// The CSS of `style`.
fn declarations(style: &Style) -> String {
    let mut out = String::new();
    let mut say = |name: &str, value: String| {
        let _ = write!(out, "{name}:{value};");
    };
    match style.along {
        Along::Flow => {}
        Along::Down => say("flex-direction", "column".into()),
        Along::Across => say("flex-direction", "row".into()),
    }
    say("display", if style.along == Along::Flow { "block" } else { "flex" }.into());
    match style.place {
        Place::Fill => {}
        Place::Start => say("align-items", "flex-start".into()),
        Place::Middle => say("align-items", "center".into()),
        Place::End => say("align-items", "flex-end".into()),
    }
    let sides = [0.0; 4];
    if style.gap > 0.0 { say("gap", px(style.gap)) }
    if style.pad != sides { say("padding", four(style.pad)) }
    if style.out != sides { say("margin", four(style.out)) }
    if let Some(ground) = style.ground { say("background", colour(ground)) }
    if let Some(ink) = style.ink { say("color", colour(ink)) }
    if let Some(edge) = style.edge { say("border", format!("1px solid {}", colour(edge))) }
    if style.round != sides { say("border-radius", four(style.round)) }
    let (size, line, weight) = style.letters;
    if size > 0.0 { say("font-size", px(size)) }
    if line > 0.0 { say("line-height", px(line)) }
    if weight > 0 { say("font-weight", weight.to_string()) }
    if style.grows { say("flex", "1 1 0".into()); say("min-width", "0".into()) }
    if style.ends { say("margin-left", "auto".into()) }
    if let Some(widest) = style.widest { say("max-width", px(widest)) }
    if let Some(share) = style.share { say("max-width", format!("{share}%")) }
    if let Some(side) = style.side { say("width", px(side)); say("height", px(side)); say("flex", "none".into()) }
    if let Some(least) = style.least { say("min-height", px(least)) }
    if style.mono { say("font-family", "ui-monospace,monospace".into()) }
    if style.turns { say("animation", "turn 1s linear infinite".into()) }
    if style.slides { say("overflow-x", "auto".into()) }
    out
}

/// What every painted page needs once: the page's own bones, no screen's look.
const BONES: &str = "*{box-sizing:border-box}html,body{margin:0;height:100%}body{font-family:Rubik,'Segoe UI',sans-serif;-webkit-text-size-adjust:100%}\
p,h2,h3,h4,ul,ol,blockquote,pre{margin:0;padding:0;font:inherit}ul,ol{list-style-position:outside}ul{list-style-type:disc}li{display:list-item!important}\
button{appearance:none;border:0;padding:0;margin:0;background:none;color:inherit;font:inherit;text-align:inherit;cursor:pointer}\
textarea::placeholder{color:var(--c4);opacity:1}textarea{appearance:none;border:0;outline:0;background:none;color:inherit;font:inherit;resize:none;width:100%;field-sizing:content;max-height:30vh}\
span{white-space:pre-wrap;overflow-wrap:anywhere}svg{fill:currentColor;display:block}a{color:var(--c6)}b{font-weight:600}code{font:.9em ui-monospace,monospace}\
table{border-collapse:collapse}table,tr,td,th{text-align:left;vertical-align:top}table{display:block!important}tr{display:table-row!important}td,th{display:table-cell!important}\
@keyframes turn{to{transform:rotate(1turn)}}@media(prefers-reduced-motion:reduce){*{animation:none!important}}:focus-visible{outline:2px solid var(--c6);outline-offset:2px}";

/// The whole style sheet.
pub fn css() -> String {
    let mut out = String::from(":root{");
    for one in Colour::ALL {
        let _ = write!(out, "--c{}:#{:06x};", one as usize, one.light());
    }
    let _ = write!(out, "}}{BONES}");
    let mut wide = String::new();
    for look in Look::ALL.iter().filter(|look| **look != Look::Plain) {
        let (narrow, large) = (declarations(&look.style(false)), declarations(&look.style(true)));
        let _ = write!(out, ".l{}{{{narrow}}}", *look as usize);
        if large != narrow {
            let _ = write!(wide, ".l{}{{{large}}}", *look as usize);
        }
    }
    // The rows: they open at their end and stay there with no program; a row out of sight is not laid out.
    let _ = write!(out, "@media(min-width:{WIDE}px){{{wide}}}\
        #screen{{height:100dvh}}#scroll{{flex:1 1 0;min-height:0;overflow-y:auto;overflow-x:hidden;display:flex;flex-direction:column-reverse;overscroll-behavior:contain;overflow-anchor:none}}\
        #rows>*{{content-visibility:auto;contain-intrinsic-size:auto 160px}}#rows,.dock{{width:100%;margin-inline:auto;flex:none}}");
    out
}

/// Where the page reads on, for the program that takes it over.
#[derive(Debug, Clone, Default)]
pub struct Facts {
    /// Whose workspace it is in, and the run it is.
    pub workspace: String,
    pub run: String,
}

/// The files the page asks for.
#[derive(Debug, Clone, Default)]
pub struct Files {
    pub script: String,
    pub program: String,
    pub letters: String,
}

fn text(node: impl Into<Node>) -> String {
    let mut out = String::new();
    html::write(&mut out, &node.into());
    out
}

fn escaped(value: &str) -> String {
    let mut out = String::new();
    html::escape(&mut out, value);
    out
}

/// The page: its words first, its program after them.
pub fn page(shown: &Conversation, facts: &Facts, files: &Files) -> String {
    let rows: Vec<Block> = shown.rows();
    let title = escaped(&shown.title);
    let mut out = format!("<!doctype html><html lang=fr><meta charset=utf-8><meta name=viewport content=\"width=device-width,initial-scale=1,interactive-widget=resizes-content\"><title>{title}</title>");
    if !files.letters.is_empty() {
        let _ = write!(out, "<link rel=preload as=font type=font/woff2 crossorigin href=\"{0}\"><style>@font-face{{font-family:Rubik;src:url({0}) format('woff2');font-weight:300 900;font-display:swap}}</style>", files.letters);
    }
    let _ = write!(
        out,
        "<style>{}</style><body><main id=screen class=l{} data-title=\"{}\" data-agent=\"{}\" data-clock={} data-works={} data-workspace=\"{}\" data-run=\"{}\">{}<div id=scroll><div id=rows class=l{}>{}</div></div><div class=\"dock l{}\">{}</div></main>",
        css(),
        Look::Screen as usize,
        escaped(&shown.title),
        escaped(&shown.agent),
        shown.clock,
        shown.works,
        escaped(&facts.workspace),
        escaped(&facts.run),
        text(shown.head()),
        Look::Rows as usize,
        html::rows(&rows),
        Look::Dock as usize,
        shown.dock().kids.into_iter().map(text).collect::<String>(),
    );
    // Once the words are shown, never before: the program takes no time from the first picture.
    if !files.script.is_empty() {
        let _ = write!(out, "<script>requestAnimationFrame(()=>setTimeout(async()=>{{const page=await import(\"{0}\");await page.default({{module_or_path:\"{1}\"}});performance.mark(\"ready\");navigator.serviceWorker?.register(\"/sw.js\")}}))</script>", files.script, files.program);
    }
    out
}
