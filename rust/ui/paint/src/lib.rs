//! Paints a described screen with GPUI. It knows the kinds of `Node` and the fields of `Style`, never a screen.

use std::ops::Range;
use std::rc::Rc;
use std::sync::Arc;

use galaius_screen::look::{Along, Colour, Look, Place, Style};
use galaius_screen::node::{Block, Field, Node, Picture, Press, Role, Run};
use galaius_screen::sign::Sign;
use gpui_kit::prelude::*;
use gpui_kit::*;

pub mod talking;

/// The face of what is written in fixed-width letters (`letters/code`): the drawing side knows a face by its own name alone.
const CODE: &str = "JetBrains Mono";

type Pressed = Rc<dyn Fn(&Press, &mut Window, &mut App)>;
type Written = Rc<dyn Fn(&Field) -> AnyElement>;
type Gone = Rc<dyn Fn(&str, &mut Window, &mut App)>;
type Pictured = Rc<dyn Fn(&Picture) -> Option<Arc<RenderImage>>>;

/// What a painted screen answers with: a press, an address, the box he writes in (it holds his words from one frame to the
/// next), and a picture once it is read.
#[derive(Clone)]
pub struct Painter {
    /// As wide as a computer's.
    pub wide: bool,
    /// How high the window is: a picture seen whole takes a share of it.
    pub high: f32,
    pub dark: bool,
    pub pressed: Pressed,
    pub goes: Gone,
    pub field: Written,
    pub picture: Pictured,
}

/// `sign` as the file its drawing is read from.
fn drawn(sign: Sign) -> Vec<u8> {
    let paths: String = sign.paths().iter().map(|(path, opaque)| format!("<path d=\"{path}\" opacity=\"{}\"/>", f32::from(*opaque) / 100.0)).collect();
    format!("<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\">{paths}</svg>").into_bytes()
}

impl Painter {
    pub fn tint(&self, colour: Colour) -> Rgba {
        rgb(colour.value(self.dark))
    }

    /// `style` laid on `on`.
    pub fn dressed(&self, on: Div, style: &Style) -> Div {
        let (size, line, weight) = style.letters;
        let ([top, right, bottom, left], [above, after, under, before], [a, b, c, d]) = (style.pad, style.out, style.round);
        let on = match style.along {
            Along::Flow => on,
            Along::Down => on.flex().flex_col(),
            Along::Across => on.flex().flex_row(),
        };
        let on = match style.place {
            Place::Fill => on,
            Place::Start => on.items_start(),
            Place::Middle => on.items_center(),
            Place::End => on.items_end(),
        };
        on.min_w_0()
            .gap(px(style.gap))
            .pt(px(top)).pr(px(right)).pb(px(bottom)).pl(px(left))
            .mt(px(above)).mr(px(after)).mb(px(under)).ml(px(before))
            .rounded_tl(px(a)).rounded_tr(px(b)).rounded_br(px(c)).rounded_bl(px(d))
            .when_some(style.ground, |on, ground| on.bg(self.tint(ground)))
            .when_some(style.ink, |on, ink| on.text_color(self.tint(ink)))
            .when_some(style.edge, |on, edge| on.border_1().border_color(self.tint(edge)))
            .when(style.ruled, |on| on.border_b_1().border_color(self.tint(Colour::Line)))
            .when(style.centred, |on| on.justify_center())
            .when(size > 0.0, |on| on.text_size(px(size)))
            .when(line > 0.0, |on| on.line_height(px(line)))
            .when(weight > 0, |on| on.font_weight(FontWeight(f32::from(weight))))
            .when(style.grows, |on| on.flex_1())
            .when(style.ends, |on| on.ml_auto())
            .when_some(style.widest, |on, widest| on.max_w(px(widest)))
            .when_some(style.share, |on, share| on.max_w(relative(share / 100.0)))
            .when_some(style.side, |on, side| on.size(px(side)).flex_none())
            .when_some(style.least, |on, least| on.min_h(px(least)))
            .when(style.wraps, |on| on.flex_wrap())
            .when(style.lines > 0, |on| on.line_clamp(usize::from(style.lines)))
            .when(style.mono, |on| on.font_family(CODE))
    }

    /// The words of `runs`, and how each stretch of them is written.
    fn said(&self, runs: &[Run]) -> (String, Vec<(Range<usize>, HighlightStyle)>, Vec<(Range<usize>, SharedString)>) {
        let (mut text, mut styles, mut faces) = (String::new(), Vec::new(), Vec::new());
        for run in runs {
            let from = text.len();
            text.push_str(&run.text);
            let at = from..text.len();
            if run.code {
                faces.push((at.clone(), CODE.into()));
            }
            styles.push((
                at,
                HighlightStyle {
                    font_weight: run.bold.then_some(FontWeight::SEMIBOLD),
                    font_style: run.slanted.then_some(FontStyle::Italic),
                    strikethrough: run.struck.then(|| StrikethroughStyle { thickness: px(1.0), color: None }),
                    underline: run.link.is_some().then(|| UnderlineStyle { thickness: px(1.0), ..UnderlineStyle::default() }),
                    color: run.link.is_some().then(|| self.tint(Colour::Accent).into()),
                    ..HighlightStyle::default()
                },
            ));
        }
        (text, styles, faces)
    }

    /// `node` in a block written in `ink`: a sign takes the colour of the words beside it.
    fn node(&self, node: &Node, ink: Colour) -> AnyElement {
        match node {
            Node::Block(block) => self.inked(block, ink),
            Node::Words(runs) => {
                let (text, styles, faces) = self.said(runs);
                let text = StyledText::new(text).with_highlights(styles).with_font_family_overrides(faces);
                let (links, at): (Vec<_>, Vec<_>) = runs.iter().scan(0, |from, run| { let at = *from..*from + run.text.len(); *from = at.end; Some((run.link.clone(), at)) }).filter_map(|(link, at)| Some((link?, at))).unzip();
                if links.is_empty() {
                    return div().min_w_0().child(text).into_any_element();
                }
                let goes = self.goes.clone();
                // Two alike in one row go to the same places.
                let name = SharedString::from(links.join(" "));
                div().min_w_0().child(InteractiveText::new(name, text).on_click(at, move |pressed, window, cx| goes(&links[pressed], window, cx))).into_any_element()
            }
            Node::Sign(sign, look) => {
                let style = look.style(self.wide);
                svg().data(&drawn(*sign)).flex_none().size(px(style.side.unwrap_or(16.0))).text_color(self.tint(style.ink.unwrap_or(ink))).into_any_element()
            }
            Node::Picture(picture) => {
                let style = picture.look.style(self.wide);
                let on = |on: Div| if style.whole { on.w_full().h(px(self.high * 0.65)) } else { on.size(px(style.side.unwrap_or(156.0))) };
                let fit = if style.whole { ObjectFit::Contain } else { ObjectFit::Cover };
                // Its room is there before it is read: nothing under it moves when it comes.
                on(div()).relative().flex_none().overflow_hidden().bg(self.tint(Colour::Card)).children((self.picture)(picture).map(|read| img(read).absolute().top_0().left_0().size_full().object_fit(fit))).into_any_element()
            }
            Node::Field(field) => self.dressed(div(), &field.look.style(self.wide)).child((self.field)(field)).into_any_element(),
        }
    }

    pub fn block(&self, block: &Block) -> AnyElement {
        self.inked(block, Colour::Text)
    }

    fn inked(&self, block: &Block, ink: Colour) -> AnyElement {
        let style = block.look.style(self.wide);
        let ink = style.ink.unwrap_or(ink);
        if style.only.is_some_and(|only| only != self.wide) {
            return div().into_any_element();
        }
        let on = self.dressed(div(), &style).when_some(block.tint, |on, tint| on.bg(self.tint(tint)));
        let on = match block.role {
            Role::List | Role::Numbered => on.children(block.kids.iter().enumerate().map(|(at, kid)| {
                let mark = if block.role == Role::Numbered { format!("{}.", at + 1) } else { "•".into() };
                div().relative().child(div().absolute().left(px(-18.0)).child(mark)).child(self.node(kid, ink))
            })),
            Role::Line => on.flex_row().children(block.kids.iter().map(|kid| div().flex_1().min_w_0().child(self.node(kid, ink)))),
            _ => on.children(block.kids.iter().map(|kid| self.node(kid, ink))),
        };
        let name = block.press.as_ref().map(Press::word).or_else(|| block.goes.clone()).or_else(|| block.key.clone());
        let Some(name) = name else { return on.into_any_element() };
        let on = on.id(SharedString::from(name));
        match (block.press.clone(), block.goes.clone()) {
            (Some(press), _) => {
                let pressed = self.pressed.clone();
                on.cursor_pointer().on_click(move |_, window, cx| pressed(&press, window, cx)).into_any_element()
            }
            (None, Some(address)) => {
                let goes = self.goes.clone();
                on.cursor_pointer().on_click(move |_, window, cx| goes(&address, window, cx)).into_any_element()
            }
            (None, None) => on.into_any_element(),
        }
    }

    /// The part of a screen that holds the others.
    pub fn holds(&self, look: Look) -> Div {
        self.dressed(div(), &look.style(self.wide))
    }
}
