//! What every screen of the window draws alike, from the theme alone: a word over a pane, a key, how something arrives.

use std::time::Duration;

use gpui_kit::assets::IconName;
use gpui_kit::component::input::{Input, InputState};
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::board::Tone;
use crate::ring;
use crate::theme::Theme;
use crate::view::Words as Said;
use crate::words::{Language, Words as _};

/// What stands at a place's corner: how many, else (0) a point.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Mark {
    pub tone: Tone,
    pub count: usize,
}

/// What a press on an element does. Every press is given here, so the pointer says what can be pressed.
pub trait Pressed: StatefulInteractiveElement + Styled {
    /// He presses it: the hand stands over it.
    fn on_press(self, press: impl Fn(&ClickEvent, &mut Window, &mut App) + 'static) -> Self {
        self.cursor_pointer().on_click(press)
    }

    /// It lies under something open, which a press beside closes: the plain arrow, as over any page.
    fn on_press_beside(self, close: impl Fn(&ClickEvent, &mut Window, &mut App) + 'static) -> Self {
        self.cursor_default().on_click(close)
    }

    /// A press on it goes no further: what is behind does not take it.
    fn keeps_presses(self) -> Self {
        self.cursor_default().on_click(|_, _, cx| cx.stop_propagation())
    }
}

impl<E: StatefulInteractiveElement + Styled> Pressed for E {}

/// A view that draws with the window's theme.
pub trait Drawn {
    fn theme(&self) -> &Theme;

    /// A small rounded word over a pane: what is on its way.
    fn pill(&self, words: impl Into<SharedString>) -> Div {
        let (size, colour) = (&self.theme().size, &self.theme().colour);
        div().px(size.s12).py(size.s4).rounded_full().bg(colour.raised).border_1().border_color(colour.border_weak).text_size(size.caption).text_color(colour.text_weak).child(words.into())
    }

    /// `element` easing in (and up by a few pixels) the first frames it is drawn: what comes on its way never pops.
    fn arriving(&self, key: impl Into<SharedString>, element: impl IntoElement) -> AnyElement {
        div()
            .child(element)
            .with_animation(key.into(), Animation::new(Duration::from_millis(220)).with_easing(ease_out_quint()), |arriving, delta| arriving.opacity(delta).mt(px(6.0 * (1.0 - delta))))
            .into_any_element()
    }

    /// An icon, `size` px, in one colour.
    fn icon(&self, icon: IconName, size: f32, tint: Rgba) -> Svg {
        svg().path(icon.path()).flex_none().size(px(size)).text_color(tint)
    }

    /// What is at work: a ring that turns.
    fn turning(&self, edge: f32, tint: Rgba) -> AnyElement {
        ring::working(edge, tint).into_any_element()
    }

    /// Beside a name: what stands under it is what was kept, the server is being asked.
    fn updating(&self, id: impl Into<ElementId>, language: Language) -> Stateful<Div> {
        let (size, colour) = (&self.theme().size, self.theme().colour);
        let words = div().text_size(size.caption).line_height(size.caption_line).font_weight(FontWeight::NORMAL).text_color(colour.text_weak).child(language.updating());
        div().id(id).flex_none().flex().items_center().gap(size.s4).child(self.turning(14.0, colour.text_weak)).child(words).tooltip(move |_, cx| cx.new(|_| Said(language.kept_shown().into(), px(0.0))).into())
    }

    /// A read that did not come, and the key that asks it again (`again`: what its press does).
    fn unread(&self, id: &'static str, why: String, language: Language, again: impl Fn(&ClickEvent, &mut Window, &mut App) + 'static) -> Div {
        let (size, colour) = (&self.theme().size, self.theme().colour);
        let whole = why.clone();
        let words = div().id((id, 0usize)).min_w_0().truncate().text_color(colour.warning).child(why).tooltip(move |_, cx| cx.new(|_| Said(whole.clone(), px(0.0))).into());
        div().min_w_0().flex().items_center().gap(size.s12).child(words).child(self.link((id, 1usize), language.retry()).flex_none().on_press(again))
    }

    /// A key: `strong`, the one to press.
    fn button(&self, id: impl Into<ElementId>, words: impl Into<SharedString>, strong: bool) -> Stateful<Div> {
        let (size, colour) = (&self.theme().size, self.theme().colour);
        div()
            .id(id)
            .h(px(40.0))
            .px(size.s16)
            .flex()
            .items_center()
            .justify_center()
            .rounded(size.radius_control)
            .font_weight(FontWeight::BOLD)
            .when(strong, |button| {
                let lip = Rgba { r: colour.primary.r * 0.62, g: colour.primary.g * 0.62, b: colour.primary.b * 0.62, a: 1.0 };
                button.bg(colour.primary).text_color(colour.on_primary).shadow(vec![BoxShadow { color: lip.into(), offset: point(px(0.0), px(3.0)), blur_radius: px(0.0), spread_radius: px(0.0), inset: false }]).hover(move |style| style.bg(colour.primary_hover))
            })
            .when(!strong, |button| button.bg(colour.panel).border_1().border_color(colour.border_strong).text_color(colour.text_strong).hover(move |style| style.bg(colour.hover)))
            .child(words.into())
    }

    /// A key that is its icon alone, `words` said on hover.
    fn glyph(&self, id: impl Into<ElementId>, icon: IconName, words: &'static str) -> Stateful<Div> {
        self.glyph_of(id, icon, 20.0, self.theme().colour.text_strong, words)
    }

    /// The same, its icon `edge` px in `tint`.
    fn glyph_of(&self, id: impl Into<ElementId>, icon: IconName, edge: f32, tint: Rgba, words: &'static str) -> Stateful<Div> {
        let (size, colour) = (&self.theme().size, self.theme().colour);
        div()
            .id(id)
            .flex_none()
            .size(px(36.0))
            .flex()
            .items_center()
            .justify_center()
            .rounded(size.radius_control)
            .hover(move |style| style.bg(colour.strong))
            .tooltip(move |_, cx| cx.new(|_| Said(words.into(), px(0.0))).into())
            .child(self.icon(icon, edge, tint))
    }

    /// `field` drawn, with the key that empties it once something is written in it.
    fn emptied(&self, field: Input, of: &Entity<InputState>, language: Language, cx: &App) -> Input {
        if of.read(cx).value().is_empty() {
            return field;
        }
        let state = of.clone();
        let key = self.glyph_of(("empty", of.entity_id()), IconName::X, 16.0, self.theme().colour.text_weak, language.empty_it()).size(px(28.0));
        field.suffix(key.on_press(move |_, window, cx| state.update(cx, |state, cx| state.clean(window, cx))))
    }

    /// The round key that throws a row away.
    fn bin(&self, id: impl Into<ElementId>, words: &'static str) -> Stateful<Div> {
        let colour = self.theme().colour;
        div()
            .id(id)
            .flex_none()
            .size(px(32.0))
            .flex()
            .items_center()
            .justify_center()
            .rounded_full()
            .hover(move |style| style.bg(colour.danger_ground))
            .tooltip(move |_, cx| cx.new(|_| Said(words.into(), px(0.0))).into())
            .child(self.icon(IconName::Trash, 18.0, colour.text_weak))
    }

    /// Words that lead somewhere, in a line.
    fn link(&self, id: impl Into<ElementId>, words: impl Into<SharedString>) -> Stateful<Div> {
        let colour = self.theme().colour;
        div().id(id).flex_none().text_color(colour.primary_text).hover(|style| style.underline()).child(words.into())
    }

    /// The round tile of a project: its letters on its accent.
    fn tile(&self, letters: impl Into<SharedString>, accent: Option<&str>, edge: f32) -> Div {
        let (theme, colour) = (self.theme(), self.theme().colour);
        let ground = accent.and_then(|name| theme.accent(name));
        let tint = if ground.is_some() { rgb(0xffffff) } else { colour.text };
        self.disc(ground.unwrap_or_else(|| colour.strong.into()), edge).text_color(tint).child(letters.into())
    }

    /// The round face of someone known by `key`.
    fn face(&self, key: &str, letters: impl Into<SharedString>, edge: f32) -> Div {
        self.disc(self.theme().face(key), edge).text_color(rgb(0xffffff)).child(letters.into())
    }

    fn disc(&self, ground: Background, edge: f32) -> Div {
        div().flex_none().size(px(edge)).rounded_full().bg(ground).flex().items_center().justify_center().text_size(px((edge * 0.45).min(16.0))).line_height(px(edge)).font_weight(FontWeight::BOLD)
    }

    /// How many wait on him, in words.
    fn waits(&self, many: usize, language: Language) -> Div {
        let (size, colour) = (&self.theme().size, self.theme().colour);
        let words = language.counted(many, language.one_waits(), language.many_wait());
        div().flex_none().px(px(5.0)).rounded(px(6.0)).bg(colour.primary).text_color(colour.on_primary).text_size(size.caption).line_height(size.caption_line).font_weight(FontWeight::SEMIBOLD).child(words)
    }

    /// What stands at the top right corner of what holds it.
    fn mark(&self, mark: Mark) -> Div {
        let colour = self.theme().colour;
        let (ground, ink) = match mark.tone {
            Tone::Asks | Tone::Bad => (colour.warning_strong, colour.on_warning),
            Tone::Good => (colour.success_strong, colour.on_success),
            Tone::Quiet => (colour.border_strong, colour.text_strong),
        };
        let edge = if mark.count == 0 { 14.0 } else { 20.0 };
        let words = match mark.count {
            0 => String::new(),
            1..=99 => mark.count.to_string(),
            _ => "99+".into(),
        };
        div()
            .absolute()
            .top(px(-6.0))
            .right(px(-6.0))
            .h(px(edge))
            .min_w(px(edge))
            .px(px(if words.is_empty() { 0.0 } else { 4.0 }))
            .flex()
            .items_center()
            .justify_center()
            .rounded_full()
            .border_2()
            .border_color(colour.panel)
            .bg(ground)
            .text_color(ink)
            .text_size(px(11.0))
            .line_height(px(14.0))
            .font_weight(FontWeight::BOLD)
            .child(words)
    }

    /// The places of rows not read yet, `height` each, so a list never opens blank.
    fn places(&self, height: f32) -> Div {
        let (size, colour) = (&self.theme().size, &self.theme().colour);
        div().w_full().flex().flex_col().children((0..8).map(|at| {
            div().h(px(height)).mx(size.s8).px(size.s12).flex().items_center().gap(size.s12)
                .child(div().size(px(20.0)).rounded_full().bg(colour.raised))
                .child(div().flex().flex_col().gap(size.s8).flex_1()
                    .child(div().h(px(10.0)).w(relative(0.75 - 0.05 * (at % 3) as f32)).rounded(px(5.0)).bg(colour.raised))
                    .child(div().h(px(8.0)).w(relative(0.5)).rounded(px(4.0)).bg(colour.raised).opacity(0.6)))
        }))
    }
}

#[cfg(test)]
#[path = "kit_test.rs"]
mod tests;
