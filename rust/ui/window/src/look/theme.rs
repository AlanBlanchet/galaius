//! The window's theme, read once from the design tokens: every colour, gap, radius and type size it draws with.

use std::collections::HashMap;
use std::sync::Arc;

use galaius_ui_core::roster::Tint;
use galaius_ui_core::tokens::{oklch, Missing, Theme as Mode, Tokens};
use gpui_kit::{linear_color_stop, linear_gradient, px, rgb, Background, Pixels, Rgba};

/// One colour per role, both themes from the same names.
macro_rules! colours {
    ($($field:ident = $group:literal $key:literal),* $(,)?) => {
        #[derive(Debug, Clone, Copy)]
        pub struct Colours { $(pub $field: Rgba,)* }
        impl Colours {
            fn read(tokens: &Tokens, mode: Mode) -> Result<Self, Missing> {
                Ok(Self { $($field: rgb(tokens.rgb(mode, $group, $key)?),)* })
            }
        }
    };
}

colours! {
    page = "surface" "page",
    panel = "color" "neutral-background",
    raised = "color" "neutral-background-weak",
    hover = "color" "neutral-background-hover",
    strong = "color" "neutral-background-strong",
    text = "color" "neutral-text",
    text_weak = "color" "neutral-text-weak",
    text_strong = "color" "neutral-text-strong",
    border = "color" "neutral-border",
    border_weak = "color" "neutral-border-weak",
    border_strong = "color" "neutral-border-strong",
    primary = "color" "primary-background-strong",
    primary_hover = "color" "primary-background-strong-hover",
    primary_ground = "color" "primary-background",
    primary_border = "color" "primary-border",
    primary_text = "color" "primary-text",
    on_primary = "color" "primary-text-strong",
    danger = "color" "danger-text",
    danger_ground = "color" "danger-background",
    success = "color" "success-text",
    success_ground = "color" "success-background",
    success_strong = "color" "success-background-strong",
    on_success = "color" "success-text-strong",
    warning = "color" "warning-text",
    warning_ground = "color" "warning-background",
    warning_strong = "color" "warning-background-strong",
    on_warning = "color" "warning-text-strong",
    info = "color" "info-text",
}

/// Sizes in px, by their token names.
macro_rules! sizes {
    ($($field:ident = $group:literal $key:literal),* $(,)?) => {
        #[derive(Debug, Clone, Copy)]
        pub struct Sizes { $(pub $field: Pixels,)* }
        impl Sizes {
            fn read(tokens: &Tokens) -> Result<Self, Missing> {
                Ok(Self { $($field: px(tokens.number(Mode::Dark, $group, $key)?),)* })
            }
        }
    };
}

sizes! {
    s4 = "space" "0-5", s8 = "space" "1", s12 = "space" "1-5", s16 = "space" "2", s24 = "space" "3", s32 = "space" "4",
    radius_control = "radius" "2", radius_container = "radius" "3", radius_shell = "radius" "4",
    rail = "frame" "rail", rail_key = "frame" "rail-key", bar = "frame" "bar", list = "frame" "list", head = "frame" "head",
    side = "frame" "side", side_least = "frame" "side-least", side_gap = "frame" "side-gap", reading = "frame" "reading", page = "frame" "page", phone = "frame" "phone",
    tile = "size" "tile", mark_large = "size" "mark-large",
    caption = "typography" "caption-font-size", caption_line = "typography" "caption-line-height",
    small = "typography" "body-small-font-size", small_line = "typography" "body-small-line-height",
    body = "typography" "body-font-size", body_line = "typography" "body-line-height",
    title = "typography" "heading-large-font-size", title_line = "typography" "heading-large-line-height",
    heading = "typography" "heading-small-font-size", heading_line = "typography" "heading-small-line-height",
}

/// How far a tile's hue, and a face's, turns from one corner to the other.
const TURN: f32 = 16.0;
const FACE_TURN: f32 = 18.0;

#[derive(Debug, Clone)]
pub struct Theme {
    pub mode: Mode,
    pub colour: Colours,
    pub size: Sizes,
    pub body_font: String,
    pub heading_font: String,
    pub code_font: String,
    /// The accents a project's tile takes, by the name the server keeps, and the hue each is drawn in.
    accents: Vec<(String, f32)>,
    /// The colours of his agents' faces, by what they are known by.
    pub tints: Arc<HashMap<String, Tint>>,
}

impl Theme {
    pub fn read(tokens: &Tokens, mode: Mode) -> Result<Self, Missing> {
        Ok(Self {
            mode,
            colour: Colours::read(tokens, mode)?,
            size: Sizes::read(tokens)?,
            body_font: tokens.text(mode, "typography", "body-font-family")?.to_owned(),
            heading_font: tokens.text(mode, "typography", "heading-font-family")?.to_owned(),
            code_font: tokens.text(mode, "typography", "code-font-family")?.to_owned(),
            accents: tokens.numbers("accent"),
            tints: Arc::default(),
        })
    }
}

impl Theme {
    /// The ground of a tile in accent `name` (None: no accent of that name).
    pub fn accent(&self, name: &str) -> Option<Background> {
        self.accents.iter().find(|(accent, _)| accent == name).map(|(_, hue)| self.hued(*hue))
    }

    /// The ground of the face of someone known by `key`: the same one every time.
    pub fn face(&self, key: &str) -> Background {
        let Tint { hue, dark } = self.tints.get(key).copied().unwrap_or_else(|| Tint::of(key));
        let (hue, chroma) = (f32::from(hue), if self.mode == Mode::Dark { 0.12 } else { 0.13 });
        let (from, to) = if dark { (0.36, 0.29) } else { (0.50, 0.41) };
        linear_gradient(145.0, linear_color_stop(rgb(oklch(from, chroma, hue)), 0.0), linear_color_stop(rgb(oklch(to, chroma, hue + FACE_TURN)), 1.0))
    }

    fn hued(&self, hue: f32) -> Background {
        let ((from, to), chroma) = if self.mode == Mode::Dark { ((0.58, 0.46), 0.13) } else { ((0.62, 0.50), 0.15) };
        linear_gradient(150.0, linear_color_stop(rgb(oklch(from, chroma, hue)), 0.0), linear_color_stop(rgb(oklch(to, chroma, hue + TURN)), 1.0))
    }

    /// gpui-component's own theme (its text views, scrollbars, inputs) drawn from the same tokens.
    pub fn apply(&self, cx: &mut gpui_kit::App) {
        use gpui_kit::component::theme::{Theme as Kit, ThemeMode};
        Kit::change(if self.mode == Mode::Dark { ThemeMode::Dark } else { ThemeMode::Light }, None, cx);
        let (colour, size) = (self.colour, self.size);
        let (body, code) = (self.body_font.clone(), self.code_font.clone());
        Kit::update(cx, move |kit| {
            macro_rules! roles {
                ($($kit:ident = $ours:ident),* $(,)?) => { $(kit.colors.$kit = colour.$ours.into();)* };
            }
            roles! {
                background = page, foreground = text, muted = raised, muted_foreground = text_weak, border = border_weak, input = border,
                accent = hover, accent_foreground = text_strong, primary = primary, primary_hover = primary_hover, primary_active = primary,
                primary_foreground = on_primary, link = primary_text, link_hover = primary_text, link_active = primary_text,
                selection = primary_ground, ring = primary_border, caret = text_strong, popover = panel, popover_foreground = text,
                danger = danger, success = success, warning = warning, info = info, list = panel, list_hover = hover,
                list_active = primary_ground, scrollbar = page, scrollbar_thumb = border_weak, scrollbar_thumb_hover = border,
                table_head = raised, table_head_foreground = text_strong, sidebar = panel, sidebar_border = border_weak, sidebar_foreground = text, title_bar = panel, title_bar_border = border_weak,
            }
            kit.font_family = body.into();
            kit.mono_font_family = code.into();
            kit.font_size = size.small;
            kit.radius = size.radius_control;
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn both_themes_read_every_role_from_the_built_in_tokens() {
        let tokens = Tokens::built_in();
        let dark = Theme::read(&tokens, Mode::Dark).unwrap();
        let light = Theme::read(&tokens, Mode::Light).unwrap();
        assert_eq!(dark.size.s8, px(8.0));
        assert_ne!(dark.colour.panel, light.colour.panel);
    }
}
