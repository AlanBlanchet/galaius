//! How each part of a screen looks: one table of plain numbers and named colours. A page writes it once as its style sheet, so
//! a browser's program carries only the names; the installed app reads the numbers.

/// A colour by what it is for; its value is the theme's.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Colour {
    Page,
    Card,
    Mine,
    Text,
    Quiet,
    Good,
    Accent,
    Edge,
    Faint,
}

impl Colour {
    pub const ALL: [Self; 9] = [Self::Page, Self::Card, Self::Mine, Self::Text, Self::Quiet, Self::Good, Self::Accent, Self::Edge, Self::Faint];

    /// On light grounds (0xRRGGBB).
    pub const fn light(self) -> u32 {
        match self {
            Self::Page => 0xf5_f5_ff,
            Self::Card => 0xff_ff_ff,
            Self::Mine => 0xe8_e1_fe,
            Self::Text => 0x20_13_2f,
            Self::Quiet => 0x5e_54_75,
            Self::Good => 0x00_71_8a,
            Self::Accent => 0x63_30_e8,
            Self::Edge => 0x6f_63_87,
            Self::Faint => 0xe6_e8_f5,
        }
    }
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Along {
    #[default]
    Down,
    Across,
    /// Its kids are words and stretches of words, flowing in lines.
    Flow,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Place {
    #[default]
    Start,
    Middle,
    End,
    /// Its kids as wide as it.
    Fill,
}

/// How one part looks. Sizes are px; `pad` and `out` are top, right, bottom, left.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Style {
    pub along: Along,
    pub place: Place,
    pub gap: f32,
    pub pad: [f32; 4],
    pub out: [f32; 4],
    pub ground: Option<Colour>,
    pub ink: Option<Colour>,
    pub edge: Option<Colour>,
    /// Top left, top right, bottom right, bottom left.
    pub round: [f32; 4],
    /// Letters: size, line, weight (0: those of what holds it).
    pub letters: (f32, f32, u16),
    /// Takes what is left of its line.
    pub grows: bool,
    /// Stands at the end of its line.
    pub ends: bool,
    pub widest: Option<f32>,
    /// At most this share of what holds it, in hundredths.
    pub share: Option<f32>,
    /// A side of a square (a sign), or the least height of a thing pressed.
    pub side: Option<f32>,
    pub least: Option<f32>,
    pub mono: bool,
    /// Wider than its room, it scrolls alone.
    pub slides: bool,
    /// It turns on itself.
    pub turns: bool,
}

const PLAIN: Style = Style {
    along: Along::Down, place: Place::Fill, gap: 0.0, pad: [0.0; 4], out: [0.0; 4], ground: None, ink: None, edge: None, round: [0.0; 4], letters: (0.0, 0.0, 0),
    grows: false, ends: false, widest: None, share: None, side: None, least: None, mono: false, slides: false, turns: false,
};

/// As wide as this, a place is a computer's; under it, a phone's.
pub const WIDE: f32 = 700.0;
/// The longest line that reads well.
const MEASURE: f32 = 669.0;

macro_rules! looks {
    ($($(#[$said:meta])* $name:ident $style:expr $(, wide $wide:expr)?;)*) => {
        #[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
        pub enum Look { $($(#[$said])* $name),* }

        impl Default for Look {
            fn default() -> Self {
                Self::Plain
            }
        }

        impl Look {
            pub const ALL: &'static [Self] = &[$(Self::$name),*];

            /// How it looks in a place `wide` or not.
            pub fn style(self, wide: bool) -> Style {
                match self { $(Self::$name => { $(if wide { return $wide; })? let _ = wide; $style })* }
            }
        }
    };
}

looks! {
    Plain PLAIN;
    /// The whole screen, the scrolling part, the rows in it.
    Screen Style { ground: Some(Colour::Page), ink: Some(Colour::Text), letters: (14.0, 20.0, 400), ..PLAIN };
    Rows Style { pad: [0.0, 12.0, 24.0, 12.0], ..PLAIN }, wide Style { pad: [0.0, 24.0, 24.0, 24.0], widest: Some(1134.0), ..PLAIN };
    Row Style { pad: [0.0, 0.0, 8.0, 0.0], ..PLAIN };
    Head Style { along: Along::Across, place: Place::Middle, gap: 8.0, pad: [4.0, 12.0, 4.0, 12.0], least: Some(52.0), ..PLAIN };
    Title Style { letters: (24.0, 24.0, 700), grows: true, ..PLAIN };
    /// His message, and what is under it.
    Mine Style { place: Place::End, gap: 4.0, out: [32.0, 0.0, 8.0, 0.0], ..PLAIN };
    Bubble Style { gap: 8.0, pad: [12.0, 16.0, 12.0, 16.0], ground: Some(Colour::Mine), round: [22.0, 22.0, 4.0, 22.0], letters: (16.0, 24.8, 400), share: Some(80.0), ..PLAIN };
    When Style { ink: Some(Colour::Quiet), letters: (12.0, 16.0, 400), pad: [4.0, 0.0, 4.0, 0.0], ..PLAIN };
    /// The same place, when it is a key.
    Again Style { ink: Some(Colour::Accent), letters: (14.0, 20.0, 600), pad: [12.0, 8.0, 12.0, 8.0], least: Some(44.0), ..PLAIN };
    /// The one line of a request's work.
    Work Style { along: Along::Across, place: Place::Middle, gap: 8.0, pad: [0.0, 8.0, 0.0, 8.0], round: [14.0; 4], least: Some(44.0), ..PLAIN };
    WorkSign Style { ink: Some(Colour::Good), side: Some(18.0), ..PLAIN };
    WorkingSign Style { ink: Some(Colour::Accent), side: Some(18.0), turns: true, ..PLAIN };
    WorkWords Style { grows: true, ..PLAIN };
    WorkMore Style { along: Along::Across, place: Place::Middle, gap: 4.0, ..PLAIN };
    MoreSign Style { side: Some(16.0), ..PLAIN };
    /// An answer: who, its copy key, its words.
    AnswerHead Style { along: Along::Across, place: Place::Middle, gap: 12.0, out: [16.0, 0.0, 0.0, 0.0], least: Some(44.0), ..PLAIN };
    AnswerFace Style { ink: Some(Colour::Accent), side: Some(32.0), ..PLAIN };
    AnswerName Style { letters: (16.0, 20.0, 600), grows: true, ..PLAIN };
    CopyKey Style { along: Along::Across, place: Place::Middle, gap: 8.0, pad: [4.0, 8.0, 4.0, 8.0], round: [14.0; 4], letters: (14.0, 20.0, 600), least: Some(44.0), ..PLAIN };
    CopySign Style { side: Some(20.0), ..PLAIN };
    Answer Style { out: [8.0, 0.0, 0.0, 0.0], letters: (17.0, 28.05, 400), ..PLAIN }, wide Style { out: [8.0, 0.0, 0.0, 44.0], letters: (17.0, 28.05, 400), ..PLAIN };
    /// What an answer's text is made of.
    Paragraph Style { along: Along::Flow, out: [0.0, 0.0, 12.0, 0.0], widest: Some(MEASURE), ..PLAIN };
    Tight Style { along: Along::Flow, widest: Some(MEASURE), ..PLAIN };
    Heading Style { along: Along::Flow, out: [12.0, 0.0, 8.0, 0.0], letters: (19.0, 28.0, 600), widest: Some(MEASURE), ..PLAIN };
    List Style { pad: [0.0, 0.0, 0.0, 20.0], out: [0.0, 0.0, 8.0, 0.0], widest: Some(MEASURE), ..PLAIN };
    Item Style { out: [0.0, 0.0, 4.0, 0.0], ..PLAIN };
    Quote Style { pad: [0.0, 0.0, 0.0, 16.0], out: [0.0, 0.0, 12.0, 0.0], ink: Some(Colour::Quiet), ..PLAIN };
    Code Style { pad: [12.0, 16.0, 12.0, 16.0], out: [0.0, 0.0, 12.0, 0.0], ground: Some(Colour::Card), round: [14.0; 4], letters: (14.0, 21.0, 400), mono: true, slides: true, ..PLAIN };
    Table Style { out: [0.0, 0.0, 12.0, 0.0], letters: (15.0, 22.0, 400), slides: true, ..PLAIN };
    Line PLAIN;
    HeadCell Style { along: Along::Flow, pad: [6.0, 12.0, 6.0, 0.0], letters: (0.0, 0.0, 600), ..PLAIN };
    Cell Style { along: Along::Flow, pad: [6.0, 12.0, 6.0, 0.0], ..PLAIN };
    /// A quiet line: the older words on their way, their read failed.
    Quiet Style { along: Along::Across, place: Place::Middle, ink: Some(Colour::Quiet), least: Some(44.0), ..PLAIN };
    /// The box he writes in.
    Dock Style { pad: [0.0, 12.0, 4.0, 12.0], ..PLAIN }, wide Style { pad: [0.0, 24.0, 12.0, 24.0], widest: Some(1134.0), ..PLAIN };
    Box Style { along: Along::Across, place: Place::End, gap: 4.0, pad: [4.0, 8.0, 4.0, 8.0], ground: Some(Colour::Card), edge: Some(Colour::Edge), round: [22.0; 4], ..PLAIN };
    Field Style { pad: [12.0, 8.0, 12.0, 8.0], letters: (16.0, 24.0, 400), grows: true, ..PLAIN };
    SendKey Style { along: Along::Across, place: Place::Middle, pad: [12.0, 12.0, 12.0, 12.0], ground: Some(Colour::Faint), round: [14.0; 4], least: Some(44.0), out: [2.0, 0.0, 2.0, 0.0], ..PLAIN };
    SendSign Style { side: Some(20.0), ..PLAIN };
}
