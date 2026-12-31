//! Paints a described screen with GPUI. It knows the kinds of `Node` and the fields of `Style`, never a screen.

use std::ops::Range;
use std::rc::Rc;

use galaius_screen::look::{Along, Colour, Look, Place, Style};
use galaius_screen::node::{Block, Field, Node, Press, Role, Run};
use galaius_screen::sign::Sign;
use gpui_kit::prelude::*;
use gpui_kit::*;

type Pressed = Rc<dyn Fn(&Press, &mut Window, &mut App)>;
type Written = Rc<dyn Fn(&Field) -> AnyElement>;

/// What a painted screen answers with: a press, and the box he writes in (it holds his words from one frame to the next).
#[derive(Clone)]
pub struct Painter {
    /// As wide as a computer's.
    pub wide: bool,
    pub pressed: Pressed,
    pub field: Written,
}

fn tint(colour: Colour) -> Rgba {
    rgb(colour.value(false))
}

/// `sign` as the file its drawing is read from.
fn drawn(sign: Sign) -> Vec<u8> {
    let paths: String = sign.paths().iter().map(|(path, opaque)| format!("<path d=\"{path}\" opacity=\"{}\"/>", f32::from(*opaque) / 100.0)).collect();
    format!("<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\">{paths}</svg>").into_bytes()
}

/// `style` laid on `on`.
fn dressed(on: Div, style: &Style) -> Div {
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
        .when_some(style.ground, |on, ground| on.bg(tint(ground)))
        .when_some(style.ink, |on, ink| on.text_color(tint(ink)))
        .when_some(style.edge, |on, edge| on.border_1().border_color(tint(edge)))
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
        .when(style.mono, |on| on.font_family("monospace"))
}

/// The words of `runs`, and how each stretch of them is written.
fn said(runs: &[Run]) -> (String, Vec<(Range<usize>, HighlightStyle)>, Vec<(Range<usize>, SharedString)>) {
    let (mut text, mut styles, mut faces) = (String::new(), Vec::new(), Vec::new());
    for run in runs {
        let from = text.len();
        text.push_str(&run.text);
        let at = from..text.len();
        if run.code {
            faces.push((at.clone(), "monospace".into()));
        }
        styles.push((
            at,
            HighlightStyle {
                font_weight: run.bold.then_some(FontWeight::SEMIBOLD),
                font_style: run.slanted.then_some(FontStyle::Italic),
                strikethrough: run.struck.then(|| StrikethroughStyle { thickness: px(1.0), color: None }),
                underline: run.link.is_some().then(|| UnderlineStyle { thickness: px(1.0), ..UnderlineStyle::default() }),
                color: run.link.is_some().then(|| tint(Colour::Accent).into()),
                ..HighlightStyle::default()
            },
        ));
    }
    (text, styles, faces)
}

impl Painter {
    pub fn paint(&self, node: &Node) -> AnyElement {
        match node {
            Node::Block(block) => self.block(block),
            Node::Words(runs) => {
                let (text, styles, faces) = said(runs);
                div().min_w_0().child(StyledText::new(text).with_highlights(styles).with_font_family_overrides(faces)).into_any_element()
            }
            Node::Sign(sign, look) => {
                let style = look.style(self.wide);
                svg().data(&drawn(*sign)).flex_none().size(px(style.side.unwrap_or(16.0))).text_color(tint(style.ink.unwrap_or(Colour::Text))).into_any_element()
            }
            Node::Picture(picture) => {
                let style = picture.look.style(self.wide);
                let drawn = img(SharedString::from(picture.address.clone()));
                if style.whole { drawn.w_full().object_fit(ObjectFit::Contain).into_any_element() } else { drawn.size(px(style.side.unwrap_or(156.0))).object_fit(ObjectFit::Cover).into_any_element() }
            }
            Node::Field(field) => dressed(div(), &field.look.style(self.wide)).child((self.field)(field)).into_any_element(),
        }
    }

    pub fn block(&self, block: &Block) -> AnyElement {
        let style = block.look.style(self.wide);
        if style.only.is_some_and(|only| only != self.wide) {
            return div().into_any_element();
        }
        let on = dressed(div(), &style);
        let on = match block.role {
            Role::List | Role::Numbered => on.children(block.kids.iter().enumerate().map(|(at, kid)| {
                let mark = if block.role == Role::Numbered { format!("{}.", at + 1) } else { "•".into() };
                div().relative().child(div().absolute().left(px(-18.0)).child(mark)).child(self.paint(kid))
            })),
            Role::Line => on.flex_row().children(block.kids.iter().map(|kid| div().flex_1().min_w_0().child(self.paint(kid)))),
            _ => on.children(block.kids.iter().map(|kid| self.paint(kid))),
        };
        let name = block.press.as_ref().map(Press::word).or_else(|| block.key.clone());
        let Some(name) = name else { return on.into_any_element() };
        let on = on.id(SharedString::from(name));
        match block.press.clone() {
            Some(press) => {
                let pressed = self.pressed.clone();
                on.cursor_pointer().on_click(move |_, window, cx| pressed(&press, window, cx)).into_any_element()
            }
            None => on.into_any_element(),
        }
    }

    /// The part of a screen that holds the others.
    pub fn holds(&self, look: Look) -> Div {
        dressed(div(), &look.style(self.wide))
    }
}
