//! The window's theme, read once from the design tokens: every colour, gap, radius and type size it draws with.

use galaius_ui_core::tokens::{Missing, Theme as Mode, Tokens};
use gpui_kit::{px, rgb, Pixels, Rgba};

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
    text = "color" "neutral-text",
    text_weak = "color" "neutral-text-weak",
    text_strong = "color" "neutral-text-strong",
    border_weak = "color" "neutral-border-weak",
    primary = "color" "primary-background-strong",
    primary_ground = "color" "primary-background",
    on_primary = "color" "primary-text-strong",
    danger = "color" "danger-text",
    danger_ground = "color" "danger-background",
    success = "color" "success-text",
    warning = "color" "warning-text",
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
    mark = "size" "mark", mark_large = "size" "mark-large",
    caption = "typography" "caption-font-size", caption_line = "typography" "caption-line-height",
    small = "typography" "body-small-font-size", small_line = "typography" "body-small-line-height",
    body = "typography" "body-font-size",
    heading = "typography" "heading-small-font-size", heading_line = "typography" "heading-small-line-height",
}

#[derive(Debug, Clone)]
pub struct Theme {
    pub colour: Colours,
    pub size: Sizes,
    pub body_font: String,
    pub heading_font: String,
    pub code_font: String,
}

impl Theme {
    pub fn read(tokens: &Tokens, mode: Mode) -> Result<Self, Missing> {
        Ok(Self {
            colour: Colours::read(tokens, mode)?,
            size: Sizes::read(tokens)?,
            body_font: tokens.text(mode, "typography", "body-font-family")?.to_owned(),
            heading_font: tokens.text(mode, "typography", "heading-font-family")?.to_owned(),
            code_font: tokens.text(mode, "typography", "code-font-family")?.to_owned(),
        })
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
