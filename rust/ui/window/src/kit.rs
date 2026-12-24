//! What every screen of the window draws alike, from the theme alone: a word over a pane, a key, how something arrives.

use std::time::Duration;

use gpui_kit::assets::IconName;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::theme::Theme;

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

    /// A key: `strong`, the one to press.
    fn button(&self, id: impl Into<ElementId>, words: impl Into<SharedString>, strong: bool) -> Stateful<Div> {
        let (size, colour) = (&self.theme().size, self.theme().colour);
        div()
            .id(id)
            .h(px(44.0))
            .px(size.s16)
            .flex()
            .items_center()
            .justify_center()
            .rounded(size.radius_control)
            .font_weight(FontWeight::MEDIUM)
            .cursor_pointer()
            .when(strong, |button| button.bg(colour.primary).text_color(colour.on_primary).hover(|style| style.opacity(0.88)))
            .when(!strong, |button| button.border_1().border_color(colour.border).text_color(colour.text_strong).hover(move |style| style.bg(colour.hover)))
            .child(words.into())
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
