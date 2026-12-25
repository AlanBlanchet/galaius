//! The design tokens: the layout's (`rust/ui/tokens.toml`) under those of the look worn (`identity`), read into groups, looked
//! up by their CSS name, written as the CSS custom properties a web app reads (`Tokens::css`).

use std::collections::BTreeMap;
use std::fmt::Write as _;

use serde::{Deserialize, Serialize};

use crate::identity::Look;

/// The layout itself, built into every program that draws galaius.
const SOURCE: &str = include_str!("../../tokens.toml");

/// One token: a size in px (or a weight), or a word (a font family, a colour).
#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
#[serde(untagged)]
pub enum Value {
    Number(f64),
    Text(String),
}

/// A group of tokens: one table, or one table per named variant (`[variants]` says where each applies).
#[derive(Debug, Clone, PartialEq, Deserialize, Serialize)]
#[serde(untagged)]
pub enum Group {
    Plain(BTreeMap<String, Value>),
    Variants(BTreeMap<String, BTreeMap<String, Value>>),
}

/// Where a variant group's variants apply on the web: `selector` with `{}` its variant's name; `default` also on `:root`.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct Variants {
    pub selector: String,
    pub default: String,
}

impl Group {
    /// `other` laid over it: its tokens take the place of those of the same name, the others stay.
    fn lay(&mut self, other: &Self) {
        match (self, other) {
            (Self::Plain(under), Self::Plain(over)) => under.extend(over.clone()),
            (Self::Variants(under), Self::Variants(over)) => {
                for (variant, tokens) in over {
                    under.entry(variant.clone()).or_default().extend(tokens.clone());
                }
            }
            (under, over) => *under = over.clone(),
        }
    }
}

/// The sRGB colour `0xRRGGBB` of an oklch one (hue in degrees), each part held in range.
pub fn oklch(lightness: f32, chroma: f32, hue: f32) -> u32 {
    let (a, b) = (chroma * hue.to_radians().cos(), chroma * hue.to_radians().sin());
    let cube = |part: f32| part * part * part;
    let l = cube(lightness + 0.396_337_78 * a + 0.215_803_76 * b);
    let m = cube(lightness - 0.105_561_346 * a - 0.063_854_17 * b);
    let s = cube(lightness - 0.089_484_18 * a - 1.291_485_5 * b);
    let linear = [4.076_741_7 * l - 3.307_711_6 * m + 0.230_969_94 * s, -1.268_438 * l + 2.609_757_4 * m - 0.341_319_4 * s, -0.004_196_086_3 * l - 0.703_418_6 * m + 1.707_614_7 * s];
    linear.into_iter().fold(0, |colour, part| {
        let part = part.clamp(0.0, 1.0);
        let part = if part <= 0.003_130_8 { 12.92 * part } else { 1.055 * part.powf(1.0 / 2.4) - 0.055 };
        colour << 8 | (part * 255.0).round() as u32
    })
}

/// The theme a program draws: the `dark` / `light` variant of the colour groups.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Theme {
    Dark,
    Light,
}

impl Theme {
    pub fn name(self) -> &'static str {
        match self {
            Self::Dark => "dark",
            Self::Light => "light",
        }
    }

    pub fn named(name: &str) -> Option<Self> {
        [Self::Dark, Self::Light].into_iter().find(|theme| theme.name() == name)
    }

    pub fn other(self) -> Self {
        match self {
            Self::Dark => Self::Light,
            Self::Light => Self::Dark,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct Tokens {
    /// How the web writes each group's numbers (`rem`, `px`); a group not named keeps plain numbers.
    #[serde(default)]
    pub units: BTreeMap<String, String>,
    #[serde(default)]
    pub variants: BTreeMap<String, Variants>,
    #[serde(flatten)]
    pub groups: BTreeMap<String, Group>,
}

/// A token asked for that the file does not hold: a typo in a caller, or a token renamed in the file.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Missing(pub String);

impl std::fmt::Display for Missing {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "no design token {}", self.0)
    }
}

impl std::error::Error for Missing {}

impl Tokens {
    /// The built-in layout in the built-in look (their tests prove they parse).
    pub fn built_in() -> Self {
        Self::parse(SOURCE).expect("tokens.toml is checked by its test").wearing(&Look::built_in())
    }

    pub fn wearing(mut self, look: &Look) -> Self {
        for (name, group) in &look.tokens {
            self.groups.entry(name.clone()).and_modify(|held| held.lay(group)).or_insert_with(|| group.clone());
        }
        self
    }

    pub fn parse(source: &str) -> Result<Self, toml::de::Error> {
        toml::from_str(source)
    }

    /// `group`/`key`: a variant group answers its `theme` variant when it has one, else its default.
    pub fn value(&self, theme: Theme, group: &str, key: &str) -> Result<&Value, Missing> {
        let missing = || Missing(format!("{group}.{key}"));
        let table = match self.groups.get(group).ok_or_else(missing)? {
            Group::Plain(table) => table,
            Group::Variants(variants) => variants
                .get(theme.name())
                .or_else(|| self.variants.get(group).and_then(|placed| variants.get(&placed.default)))
                .ok_or_else(missing)?,
        };
        table.get(key).ok_or_else(missing)
    }

    /// Every number of `group`, by name.
    pub fn numbers(&self, group: &str) -> Vec<(String, f32)> {
        match self.groups.get(group) {
            Some(Group::Plain(table)) => table.iter().filter_map(|(name, value)| match value { Value::Number(value) => Some((name.clone(), *value as f32)), Value::Text(_) => None }).collect(),
            _ => Vec::new(),
        }
    }

    pub fn number(&self, theme: Theme, group: &str, key: &str) -> Result<f32, Missing> {
        match self.value(theme, group, key)? {
            Value::Number(value) => Ok(*value as f32),
            Value::Text(_) => Err(Missing(format!("{group}.{key} as a number"))),
        }
    }

    pub fn text(&self, theme: Theme, group: &str, key: &str) -> Result<&str, Missing> {
        match self.value(theme, group, key)? {
            Value::Text(value) => Ok(value),
            Value::Number(_) => Err(Missing(format!("{group}.{key} as a word"))),
        }
    }

    /// A `#rrggbb` colour as `0xrrggbb`.
    pub fn rgb(&self, theme: Theme, group: &str, key: &str) -> Result<u32, Missing> {
        let word = self.text(theme, group, key)?;
        word.strip_prefix('#')
            .filter(|hex| hex.len() == 6)
            .and_then(|hex| u32::from_str_radix(hex, 16).ok())
            .ok_or_else(|| Missing(format!("{group}.{key} as #rrggbb")))
    }

    /// The CSS custom properties: plain groups and every default variant on `:root`, then each variant under its own
    /// selector (the web app's switches: `data-theme`, `data-density`). A variant group missing from `[variants]` is
    /// named in the answer's error.
    pub fn css(&self) -> Result<String, Missing> {
        let mut blocks: BTreeMap<String, String> = BTreeMap::new();
        let mut root = String::new();
        for (group, values) in &self.groups {
            match values {
                Group::Plain(table) => self.declare(&mut root, group, table),
                Group::Variants(variants) => {
                    let placed = self.variants.get(group).ok_or_else(|| Missing(format!("variants.{group}")))?;
                    let default = variants.get(&placed.default).ok_or_else(|| Missing(format!("{group}.{}", placed.default)))?;
                    self.declare(&mut root, group, default);
                    for (name, table) in variants {
                        self.declare(blocks.entry(placed.selector.replace("{}", name)).or_default(), group, table);
                    }
                }
            }
        }
        let mut css = format!("/* Generated by `galaius-tokens css` from galaius rust/ui/tokens.toml: edit that file, never this one. */\n:root {{\n{root}}}\n");
        for (selector, body) in blocks {
            let _ = write!(css, "{selector} {{\n{body}}}\n");
        }
        Ok(css)
    }

    fn declare(&self, into: &mut String, group: &str, table: &BTreeMap<String, Value>) {
        let unit = self.units.get(group).map(String::as_str);
        for (key, value) in table {
            let written = match value {
                Value::Text(word) if word.contains(' ') && !word.starts_with('#') => format!("\"{word}\""),
                Value::Text(word) => word.clone(),
                Value::Number(number) if key.ends_with("weight") => format!("{number}"),
                Value::Number(number) => match unit {
                    Some("rem") => format!("{}rem", number / 16.0),
                    Some(unit) => format!("{number}{unit}"),
                    None => format!("{number}"),
                },
            };
            let _ = writeln!(into, "  --{group}-{key}: {written};");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_built_in_file_parses_and_answers_both_themes() {
        let tokens = Tokens::built_in();
        assert_eq!(tokens.number(Theme::Dark, "space", "1").unwrap(), 8.0);
        assert_eq!(tokens.rgb(Theme::Dark, "color", "neutral-background").unwrap(), 0x17_1b22);
        assert_eq!(tokens.rgb(Theme::Light, "color", "neutral-background").unwrap(), 0xff_ffff);
        assert_eq!(tokens.text(Theme::Light, "typography", "body-font-family").unwrap(), "Manrope");
    }

    #[test]
    fn the_spacing_scale_is_the_agreed_one() {
        let tokens = Tokens::built_in();
        let Some(Group::Plain(space)) = tokens.groups.get("space") else { panic!("space is a plain group") };
        let mut scale: Vec<f64> = space.values().map(|value| match value { Value::Number(px) => *px, Value::Text(_) => f64::NAN }).collect();
        scale.sort_by(f64::total_cmp);
        assert_eq!(scale, [4.0, 8.0, 12.0, 16.0, 24.0, 32.0, 48.0]);
    }

    #[test]
    fn every_variant_of_a_group_names_the_same_tokens_and_is_placed() {
        let tokens = Tokens::built_in();
        for (group, values) in &tokens.groups {
            if let Group::Variants(variants) = values {
                let placed = tokens.variants.get(group).unwrap_or_else(|| panic!("[variants] {group}"));
                assert!(variants.contains_key(&placed.default) && placed.selector.contains("{}"), "{group}");
                let names: Vec<Vec<&String>> = variants.values().map(|table| table.keys().collect()).collect();
                assert!(names.windows(2).all(|pair| pair[0] == pair[1]), "{group}");
                for (key, value) in variants.values().flatten() {
                    if group == "color" || group == "surface" {
                        assert!(matches!(value, Value::Text(hex) if hex.len() == 7 && hex.starts_with('#')), "{group}.{key}");
                    }
                }
            }
        }
    }

    #[test]
    fn css_writes_units_weights_families_and_the_dark_theme_apart() {
        let css = Tokens::built_in().css().unwrap();
        for line in ["--space-0-5: 0.25rem;", "--space-6: 3rem;", "--radius-2: 8px;", "--frame-rail: 80px;",
            "--typography-heading-small-font-size: 1.3125rem;", "--typography-heading-font-family: Manrope;", "--typography-code-font-family: \"JetBrains Mono\";", "--surface-page: #e8ebf0;", "--size-tile: 40px;",
            "html[data-density=compact] {\n  --density-list-gap: 0px;\n  --density-row-pad: 4px;\n}"] {
            assert!(css.contains(line), "{line}");
        }
        let (root, rest) = css.split_once("}\n").unwrap();
        assert!(root.contains("--color-neutral-background: #ffffff;") && root.contains("--density-row-pad: 8px;"));
        let dark = rest.split(":root[data-theme=dark] {").nth(1).unwrap().split('}').next().unwrap();
        assert!(dark.contains("--color-neutral-background: #171b22;") && !dark.contains("--space-"));
    }

    /// WCAG 2 contrast of two `0xrrggbb` colours.
    fn contrast(a: u32, b: u32) -> f64 {
        let luminance = |rgb: u32| {
            let channel = |shift: u32| {
                let value = f64::from((rgb >> shift) & 0xff) / 255.0;
                if value <= 0.039_28 { value / 12.92 } else { ((value + 0.055) / 1.055).powf(2.4) }
            };
            0.2126 * channel(16) + 0.7152 * channel(8) + 0.0722 * channel(0)
        };
        let (a, b) = (luminance(a), luminance(b));
        (a.max(b) + 0.05) / (a.min(b) + 0.05)
    }

    #[test]
    fn every_text_colour_reads_at_4_5_on_every_ground_in_both_themes() {
        let tokens = Tokens::built_in();
        let texts = ["neutral-text", "neutral-text-weak", "neutral-text-strong", "primary-text", "danger-text", "success-text", "warning-text", "info-text"];
        let grounds = [("surface", "page"), ("color", "neutral-background"), ("color", "neutral-background-weak"), ("color", "neutral-background-hover"), ("color", "primary-background")];
        for theme in [Theme::Dark, Theme::Light] {
            for text in texts {
                for (group, ground) in grounds {
                    let ratio = contrast(tokens.rgb(theme, "color", text).unwrap(), tokens.rgb(theme, group, ground).unwrap());
                    assert!(ratio >= 4.5, "{} {text} on {ground}: {ratio:.2}", theme.name());
                }
            }
            let on_primary = contrast(tokens.rgb(theme, "color", "primary-text-strong").unwrap(), tokens.rgb(theme, "color", "primary-background-strong").unwrap());
            assert!(on_primary >= 4.5, "{} on the accent: {on_primary:.2}", theme.name());
        }
        // The rule itself, on the colours a critic measured under it: the old light weak text on the old page.
        assert!(contrast(0x727683, 0xeff0f1) < 4.5);
    }

    #[test]
    fn a_missing_or_mistyped_token_is_named() {
        let tokens = Tokens::built_in();
        assert_eq!(tokens.number(Theme::Dark, "space", "7").unwrap_err().0, "space.7");
        assert!(tokens.rgb(Theme::Dark, "space", "1").is_err());
        assert!(tokens.number(Theme::Dark, "nothing", "1").is_err());
        assert_eq!(tokens.number(Theme::Dark, "density", "row-pad").unwrap(), 8.0); // no dark density: the default
        let unplaced = Tokens::parse("[shade.a]\nx = 1\n").unwrap();
        assert_eq!(unplaced.css().unwrap_err().0, "variants.shade");
    }

    #[test]
    fn oklch_reads_as_the_browser_draws_it() {
        assert_eq!([oklch(1.0, 0.0, 0.0), oklch(0.0, 0.0, 0.0), oklch(0.627_96, 0.257_68, 29.234)], [0xffffff, 0x000000, 0xff0000]);
    }
}
