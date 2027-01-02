//! The style sheet of every look, and the whole page a server sends.

use std::fmt::Write as _;

use galaius_screen::conversation::Part;
use galaius_screen::look::{Along, Colour, Look, Place, Style, OPEN, WIDE};
use galaius_screen::node::Block;
use galaius_screen::sign::Sign;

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

/// The CSS of `style`, in a place `wide` or not.
fn declarations(style: &Style, wide: bool) -> String {
    let mut out = String::new();
    if style.only.is_some_and(|only| only != wide) {
        return "display:none;".into();
    }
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
    if style.centred { say("justify-content", "center".into()) }
    if style.ruled { say("border-bottom", format!("1px solid {}", colour(Colour::Line))) }
    if style.whole { say("width", "100%".into()); say("max-height", "65vh".into()); say("object-fit", "contain".into()) }
    if style.wraps { say("flex-wrap", "wrap".into()) }
    if let Some(high) = style.band { say("width", "100%".into()); say("height", px(high)) }
    if style.scrolls { say("overflow-y", "auto".into()); say("overscroll-behavior-y", "contain".into()); say("min-height", "0".into()) }
    if style.own { say("flex", "none".into()) }
    if style.column { say("flex", if wide { "1 1 0" } else { "0 0 84%" }.into()); say("min-width", if wide { "240px" } else { "0" }.into()); say("scroll-snap-align", "start".into()) }
    if style.lines > 0 {
        say("display", "-webkit-box".into());
        say("-webkit-box-orient", "vertical".into());
        say("-webkit-line-clamp", style.lines.to_string());
        say("overflow", "hidden".into());
    }
    out
}

/// What every painted page needs once: the page's own bones, no screen's look.
const BONES: &str = "*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}html,body{margin:0;height:100%;overflow:hidden}body{font-family:Rubik,'Segoe UI',sans-serif;-webkit-text-size-adjust:100%;text-size-adjust:100%}\
button{appearance:none;border:0;padding:0;margin:0;background:none;color:inherit;font:inherit;text-align:inherit;cursor:pointer}\
textarea::placeholder{color:var(--c4);opacity:1}textarea{appearance:none;border:0;outline:0;background:none;color:inherit;font:inherit;resize:none;width:100%;field-sizing:content;max-height:30vh}\
.signs{display:none}\
@keyframes turn{to{transform:rotate(1turn)}}@media(prefers-reduced-motion:reduce){*{animation:none!important}}:focus-visible{outline:2px solid var(--c6);outline-offset:2px}";

/// What the words and drawings of a row need in whatever page holds them: what, and how. No one of them is stronger than a
/// look: a look says otherwise where it must.
const WORDS: [(&str, &str); 15] = [
    ("p,h2,h3,h4,ul,ol,blockquote,pre", "margin:0;padding:0;font:inherit"),
    ("ul,ol", "list-style-position:outside"),
    ("ul", "list-style-type:disc"),
    ("li", "display:list-item!important"),
    ("span", "white-space:pre-wrap;overflow-wrap:anywhere"),
    ("svg", "fill:currentColor;display:block"),
    (":where(a)", "color:var(--c6)"),
    ("b", "font-weight:600"),
    ("code", "font:.9em ui-monospace,monospace"),
    ("img", "object-fit:cover;display:block"),
    ("table", "border-collapse:collapse"),
    ("table,tr,td,th", "text-align:left;vertical-align:top"),
    ("table", "display:block!important"),
    ("tr", "display:table-row!important"),
    ("td,th", "display:table-cell!important"),
];

/// What holds lines in a page that is not ours, and the name their sheet gives what turns: that page may have its own.
const UNDER: &str = "[data-lines]";
const TURNS: &str = "galaius-lines-turn";

fn palette(out: &mut String, dark: bool) {
    for one in Colour::ALL {
        let _ = write!(out, "--c{}:#{:06x};", *one as usize, one.value(dark));
    }
}

/// The looks and the grounds `blocks` use, each by its number.
fn used(blocks: &[Block], looks: &mut [bool], tints: &mut [bool]) {
    use galaius_screen::node::Node;
    for block in blocks {
        looks[block.look as usize] = true;
        if let Some(tint) = block.tint {
            tints[tint as usize] = true;
        }
        for kid in &block.kids {
            match kid {
                Node::Block(kid) => used(std::slice::from_ref(kid), looks, tints),
                Node::Sign(_, look) => looks[*look as usize] = true,
                Node::Picture(picture) => looks[picture.look as usize] = true,
                Node::Words(_) | Node::Field(_) => {}
            }
        }
    }
}

/// The sheet of `rows` written as lines (`html::lines`) for a page that is not ours: the looks they use and no other, every
/// rule under the section that holds them, so nothing of that page changes and nothing of it is needed. It is made of looks
/// and colours alone: no word of a conversation is in it.
pub fn lines(rows: &[Block]) -> String {
    let (mut looks, mut tints) = (vec![false; Look::ALL.len()], vec![false; Colour::ALL.len()]);
    used(rows, &mut looks, &mut tints);
    let mut out = String::new();
    for (theme, scheme, dark) in [("", "light", false), ("[data-theme=dark]", "dark", true)] {
        let _ = write!(out, "{UNDER}{theme}{{color-scheme:{scheme};");
        palette(&mut out, dark);
        out.push('}');
    }
    // It stands as the rows of a screen do, in that screen's letters; its room and its ground are the page's.
    let screen = Look::Screen.style(false);
    let (size, line, weight) = screen.letters;
    let _ = write!(
        out,
        "{UNDER}{{display:flex;flex-direction:column;color:var(--c{});font-size:{size}px;line-height:{line}px;font-weight:{weight};text-align:left}}\
        {UNDER},{UNDER} *{{box-sizing:border-box}}{UNDER}>*{{flex:none}}@keyframes {TURNS}{{to{{transform:rotate(1turn)}}}}@media(prefers-reduced-motion:reduce){{{UNDER} *{{animation:none!important}}}}",
        screen.ink.unwrap_or(Colour::Text) as usize,
    );
    for (what, how) in WORDS {
        let _ = write!(out, "{UNDER} :is({what}){{{how}}}");
    }
    // The drawings of its signs stand at its head, unseen.
    let _ = write!(out, "{UNDER} .signs{{display:none}}");
    let turns = |said: String| said.replace("animation:turn ", &format!("animation:{TURNS} "));
    let mut wide = String::new();
    for look in Look::ALL.iter().filter(|look| **look != Look::Plain && looks[**look as usize]) {
        let (narrow, large) = (turns(declarations(&look.style(false), false)), turns(declarations(&look.style(true), true)));
        let _ = write!(out, "{UNDER} .l{}{{{narrow}}}", *look as usize);
        if large != narrow {
            let _ = write!(wide, "{UNDER} .l{}{{{large}}}", *look as usize);
        }
    }
    for tint in Colour::ALL.iter().filter(|tint| tints[**tint as usize]) {
        let _ = write!(out, "{UNDER} .t{0}{{background:var(--c{0})!important}}", *tint as usize);
    }
    if !wide.is_empty() {
        let _ = write!(out, "@media(min-width:{WIDE}px){{{wide}}}");
    }
    out
}

/// The whole style sheet.
pub fn css() -> String {
    let mut out = String::new();
    for (root, dark) in [(":root{color-scheme:light;", false), (":root[data-theme=dark]{color-scheme:dark;", true)] {
        out.push_str(root);
        palette(&mut out, dark);
        out.push('}');
    }
    out.push_str(BONES);
    for (what, how) in WORDS {
        let _ = write!(out, "{what}{{{how}}}");
    }
    // A thing pressed that leads somewhere is written in its own colour, whatever a link's is.
    out.push_str(":where(a[class]){color:inherit;text-decoration:none}");
    let _ = write!(out, "textarea:focus-visible{{outline:0}}.l{}:focus-within{{border-color:var(--c6)!important}}", Look::Box as usize);
    let mut wide = String::new();
    for look in Look::ALL.iter().filter(|look| **look != Look::Plain) {
        let (narrow, large) = (declarations(&look.style(false), false), declarations(&look.style(true), true));
        let _ = write!(out, ".l{}{{{narrow}}}", *look as usize);
        if large != narrow {
            let _ = write!(wide, ".l{}{{{large}}}", *look as usize);
        }
    }
    // A block's own ground, over its look's.
    for tint in Colour::ALL.iter().skip(Colour::White as usize + 1) {
        let _ = write!(out, ".t{0}{{background:var(--c{0})!important}}", *tint as usize);
    }
    // The rows open at their end and stay there with no program; one out of sight is not laid out. What stands over them
    // covers them, and they keep their place under it.
    let _ = write!(
        out,
        "@media(min-width:{WIDE}px){{{wide}}}\
        #screen{{position:fixed;inset:0 0 auto;height:var(--high,100dvh)}}#middle{{flex:1 1 0;min-height:0;position:relative}}\
        #scroll,#over{{position:absolute;inset:0;overflow-y:auto;overflow-x:hidden;overscroll-behavior:contain;overflow-anchor:none}}\
        #scroll{{display:flex;flex-direction:column-reverse}}#scroll[class]{{flex-direction:column}}#over:empty,#joined:empty,#dock:empty{{display:none}}#over{{padding-inline:max({0}px,50% - {1}px)!important;max-width:none!important}}\
        #over.come{{animation:come .16s ease-out}}@keyframes come{{from{{opacity:0;transform:translateY(8px)}}}}\
        #rows>*,#over>*{{content-visibility:auto;contain-intrinsic-size:auto 160px;flex:none}}#over>*{{contain-intrinsic-size:auto 44px}}\
        #dock{{max-width:694px}}#rows,.dock{{width:100%;margin-inline:auto;flex:none}}#bar{{border-top:1px solid var(--c{2});padding-bottom:env(safe-area-inset-bottom)}}\
        #scroll[class]~#over{{padding-inline:max(16px,50% - {3}px)!important}}#scroll.still{{overflow:hidden}}.still>#rows,.still>#rows>#r-lanes{{flex:1 1 0!important;min-height:0}}.still>#rows>*{{content-visibility:visible!important;contain-intrinsic-size:none!important}}\
        #r-lanes{{scroll-snap-type:x proximity;overscroll-behavior-x:contain;scrollbar-width:none}}#rows.l{4}{{min-height:100%}}",
        12,
        1134 / 2 - 24,
        Colour::Line as usize,
        OPEN as u32 / 2,
        Look::Lines as usize,
    );
    out
}

/// Every sign once, by its number: a drawing in the page names it.
fn signs() -> String {
    let mut out = String::from("<svg class=signs>");
    for sign in Sign::ALL {
        let _ = write!(out, "<symbol id=s{} viewBox=\"0 0 24 24\">", sign as usize);
        for (path, opaque) in sign.paths() {
            let _ = write!(out, "<path opacity={} d=\"{path}\"/>", f32::from(*opaque) / 100.0);
        }
        out.push_str("</symbol>");
    }
    out + "</svg>"
}

/// The files a page asks for, as one build of the program names them.
#[derive(Debug, Clone, Default, galaius_ui_core::read::Read)]
#[serde(default)]
pub struct Files {
    pub version: String,
    pub script: String,
    pub program: String,
    pub letters: String,
    pub worker: String,
    /// The addresses the worker answers for.
    pub scope: String,
}

/// What the server says of one answer.
#[derive(Debug, Clone, Default)]
pub struct Answer {
    /// The proof each script and style of the page carries, fresh each time.
    pub nonce: String,
    /// Tells this sign-in from every other; empty: nothing of it is kept on the device.
    pub keep: String,
}

fn escaped(value: &str) -> String {
    let mut out = String::new();
    html::escape(&mut out, value);
    out
}

/// A script as it is sent: without its comments and its margins.
fn script(written: &str) -> String {
    written.lines().map(str::trim).filter(|line| !line.starts_with("//")).collect::<Vec<_>>().join("\n")
}

/// A screen on its way to a page.
pub struct Drawn<'a> {
    pub english: bool,
    pub root: &'a str,
    /// The page this one takes the place of.
    pub today: &'a str,
    pub title: &'a str,
    /// What its program is told of it.
    pub facts: String,
    pub rows: Look,
    /// It opens at its end and grows from there, as a conversation; else it is read from its top, as a whole or, `still`, column
    /// by column.
    pub up: bool,
    pub still: bool,
    pub part: &'a dyn Fn(Part) -> Vec<Block>,
    /// The box that never leaves.
    pub dock: Option<Block>,
}

/// The page: its words first, its program after them.
pub fn page(shown: &Drawn<'_>, files: &Files, answer: &Answer) -> String {
    let (nonce, root) = (escaped(&answer.nonce), escaped(shown.root));
    let part = |part: Part| html::rows(&(shown.part)(part));
    // The app's own name of where it stands, read by every program of its pages.
    let mut out = format!(
        "<!doctype html><html lang={}><meta charset=utf-8><script nonce=\"{nonce}\" data-keep=\"{}\">{}</script>\
         <meta name=viewport content=\"width=device-width,initial-scale=1,viewport-fit=cover,interactive-widget=resizes-content\"><meta name=app-base content=\"{root}\" data-back=\"{}\"><link rel=icon type=image/png href=\"{root}/icons/icon-192.png\"><title>{}</title>",
        if shown.english { "en" } else { "fr" },
        escaped(&answer.keep),
        script(include_str!("head.js")),
        escaped(shown.today),
        escaped(shown.title),
    );
    if !files.letters.is_empty() {
        let letters = escaped(&files.letters);
        let _ = write!(out, "<link rel=preload as=font type=font/woff2 crossorigin href=\"{letters}\"><style nonce=\"{nonce}\">@font-face{{font-family:Rubik;src:url(\"{letters}\") format('woff2');font-weight:300 900;font-display:swap}}</style>");
    }
    let mut kept = String::new();
    html::attribute(&mut kept, "data-facts", &shown.facts);
    for (name, value) in [("data-keep", answer.keep.as_str()), ("data-version", &files.version), ("data-script", &files.script), ("data-program", &files.program), ("data-worker", &files.worker), ("data-scope", &files.scope), ("data-today", shown.today)] {
        html::attribute(&mut kept, name, value);
    }
    // The box he writes in: always there, with what he joined over it; or here only while something is answered in it.
    let dock = match &shown.dock {
        Some(dock) => {
            let mut held = format!("<div class=\"dock l{}\"><div id=joined class=l{}>{}</div>", Look::Dock as usize, Look::Shelf as usize, part(Part::Joined));
            html::write(&mut held, &dock.clone().into());
            held + "</div>"
        }
        None => format!("<div id=dock class=\"dock l{}\">{}</div>", Look::Dock as usize, part(Part::Dock)),
    };
    let reads = if shown.up { "" } else if shown.still { " class=still" } else { " class=down" };
    let _ = write!(
        out,
        "<style nonce=\"{nonce}\">{}</style><body>{}<main id=screen class=l{}{kept}><header id=head>{}</header>\
         <div id=middle><div id=scroll{reads}><div id=rows class=l{}>{}</div></div><div id=over class=l{}>{}</div></div>\
         {dock}<nav id=bar class=l{}>{}</nav></main>",
        css(),
        signs(),
        Look::Screen as usize,
        part(Part::Head),
        shown.rows as usize,
        part(Part::Rows),
        Look::Over as usize,
        part(Part::Over),
        Look::Bar as usize,
        part(Part::Bar),
    );
    // Once the words are shown, never before: the program takes no time from the first picture.
    if !files.script.is_empty() {
        let _ = write!(out, "<script nonce=\"{nonce}\">{}</script>", script(include_str!("foot.js")));
    }
    out
}
