//! How each part of a screen looks: one table of plain numbers and named colours. A page writes it once as its style sheet, so
//! a browser's program carries only the names; the installed app reads the numbers.

/// A colour by what it is for: its value on light grounds, then on dark ones (0xRRGGBB).
macro_rules! colours {
    ($($(#[$doc:meta])* $name:ident $light:literal $dark:literal;)*) => {
        #[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
        pub enum Colour { $($(#[$doc])* $name),* }

        impl Colour {
            pub const ALL: &'static [Self] = &[$(Self::$name),*];

            pub const fn value(self, dark: bool) -> u32 {
                match self { $(Self::$name => if dark { $dark } else { $light }),* }
            }
        }
    };
}

colours! {
    Page 0xf3_f4_fc 0x17_10_24;
    Card 0xff_ff_ff 0x24_1a_36;
    Mine 0xe8_e1_fe 0x43_30_70;
    Text 0x20_13_2f 0xf6_f2_fd;
    Quiet 0x5e_54_75 0xb9_ae_d0;
    Good 0x00_71_8a 0x5a_d5_f0;
    Accent 0x63_30_e8 0xa7_8b_ff;
    Edge 0x6f_63_87 0x8b_7d_a6;
    Faint 0xe6_e8_f5 0x0e_08_18;
    Line 0xd9_dc_ee 0x3b_2e_52;
    Bad 0xb8_0f_43 0xff_86_a3;
    Inset 0xf3_f4_fa 0x19_11_27;
    /// How much waits on him in a project, and its words.
    Call 0xff_6f_5b 0xff_6f_5b;
    CallInk 0x20_13_2f 0x20_13_2f;
    White 0xff_ff_ff 0xff_ff_ff;
    /// The accents of a project's tile, by the names the server keeps them under (`Colour::accent`).
    Pink 0xb9_47_6a 0xa4_43_60;
    Cyan 0x00_89_a6 0x00_7b_93;
    Mint 0x00_8f_68 0x00_80_5f;
    Azure 0x00_7f_bf 0x00_72_a9;
    Red 0xbc_49_43 0xa7_45_40;
    Teal 0x00_8e_8e 0x00_7f_7f;
    Blue 0x30_74_ca 0x30_69_b2;
    Magenta 0xb0_4a_87 0x9c_45_79;
    Green 0x1d_8b_3d 0x25_7c_3a;
    Sky 0x00_86_b0 0x00_78_9c;
}

impl Colour {
    /// The accent called `name`, where there is one.
    pub fn accent(name: &str) -> Option<Self> {
        Some(match name {
            "pink" => Self::Pink,
            "cyan" => Self::Cyan,
            "mint" => Self::Mint,
            "azure" => Self::Azure,
            "red" => Self::Red,
            "teal" => Self::Teal,
            "blue" => Self::Blue,
            "magenta" => Self::Magenta,
            "green" => Self::Green,
            "sky" => Self::Sky,
            _ => return None,
        })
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
    /// Its kids that do not fit go to the next line.
    pub wraps: bool,
    /// At most that many lines of words, the end cut (0: all of them).
    pub lines: u8,
    /// Only where a place is wide, or only where it is not.
    pub only: Option<bool>,
    /// A picture as large as its room, all of it seen.
    pub whole: bool,
    /// What it holds stands in its middle, along it.
    pub centred: bool,
    /// A thin line under it.
    pub ruled: bool,
    /// A band as wide as its room, this high.
    pub band: Option<f32>,
    /// Higher than its room, it scrolls alone.
    pub scrolls: bool,
    /// One of the columns of a line that slides: on a phone most of its room, the next one at its edge; else as wide as the
    /// others.
    pub column: bool,
    /// As wide as what it holds, whatever room its line has left.
    pub own: bool,
}

const PLAIN: Style = Style {
    along: Along::Down, place: Place::Fill, gap: 0.0, pad: [0.0; 4], out: [0.0; 4], ground: None, ink: None, edge: None, round: [0.0; 4], letters: (0.0, 0.0, 0),
    grows: false, ends: false, widest: None, share: None, side: None, least: None, mono: false, slides: false, turns: false, wraps: false, lines: 0, only: None, whole: false, centred: false, ruled: false, band: None, scrolls: false, column: false, own: false,
};

/// As wide as this, a place is a computer's; under it, a phone's.
pub const WIDE: f32 = 700.0;
/// The widest what is open over a list is read.
pub const OPEN: f32 = 670.0;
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
    /// The line at the top: the way back, whose conversation it is, where it stands, and on a computer the other places.
    Head Style { along: Along::Across, place: Place::Middle, gap: 8.0, pad: [4.0, 12.0, 4.0, 12.0], least: Some(52.0), ..PLAIN }, wide Style { along: Along::Across, place: Place::Middle, gap: 8.0, pad: [6.0, 24.0, 6.0, 24.0], least: Some(56.0), ..PLAIN };
    HeadBack Style { along: Along::Across, place: Place::Middle, pad: [12.0; 4], round: [14.0; 4], only: Some(true), ..PLAIN };
    HeadName Style { along: Along::Across, place: Place::Middle, gap: 8.0, pad: [6.0, 12.0, 6.0, 12.0], round: [14.0; 4], ground: Some(Colour::Card), edge: Some(Colour::Line), letters: (17.0, 24.0, 700), least: Some(44.0), ..PLAIN };
    HeadWords Style { along: Along::Flow, lines: 1, ..PLAIN };
    HeadState Style { along: Along::Across, place: Place::Middle, gap: 8.0, letters: (13.0, 20.0, 600), ends: true, ..PLAIN };
    HeadKey Style { along: Along::Across, place: Place::Middle, gap: 8.0, pad: [4.0, 12.0, 4.0, 12.0], round: [14.0; 4], letters: (14.0, 20.0, 600), least: Some(44.0), only: Some(true), ..PLAIN };
    HeadKeyLit Style { along: Along::Across, place: Place::Middle, gap: 8.0, pad: [4.0, 12.0, 4.0, 12.0], round: [14.0; 4], letters: (14.0, 20.0, 600), least: Some(44.0), only: Some(true), ink: Some(Colour::Accent), ground: Some(Colour::Card), ..PLAIN };
    KeySign Style { side: Some(20.0), ..PLAIN };
    SmallSign Style { side: Some(14.0), ..PLAIN };
    Count Style { ground: Some(Colour::Mine), round: [10.0; 4], pad: [1.0, 7.0, 1.0, 7.0], letters: (12.0, 18.0, 700), ..PLAIN };
    /// The bar at the very bottom of a phone.
    Bar Style { along: Along::Across, place: Place::Fill, ground: Some(Colour::Card), only: Some(false), ..PLAIN };
    BarKey Style { place: Place::Middle, gap: 2.0, pad: [8.0, 2.0, 6.0, 2.0], letters: (12.0, 16.0, 600), grows: true, least: Some(56.0), ..PLAIN };
    BarKeyLit Style { place: Place::Middle, gap: 2.0, pad: [8.0, 2.0, 6.0, 2.0], letters: (12.0, 16.0, 600), grows: true, least: Some(56.0), ink: Some(Colour::Accent), ..PLAIN };
    BarSigns Style { along: Along::Across, place: Place::Middle, gap: 4.0, ..PLAIN };
    /// What stands over the conversation: a request's work, the agents, what is seldom asked.
    Over Style { ground: Some(Colour::Page), pad: [8.0, 12.0, 24.0, 12.0], ..PLAIN }, wide Style { ground: Some(Colour::Page), pad: [8.0, 24.0, 24.0, 24.0], widest: Some(1134.0), ..PLAIN };
    OverTitle Style { along: Along::Flow, letters: (20.0, 28.0, 700), pad: [8.0, 0.0, 8.0, 0.0], ..PLAIN };
    Asked Style { along: Along::Flow, ground: Some(Colour::Mine), round: [14.0; 4], pad: [12.0, 16.0, 12.0, 16.0], out: [0.0, 0.0, 12.0, 0.0], letters: (16.0, 24.8, 400), ..PLAIN };
    AskedWords Style { along: Along::Flow, lines: 3, ..PLAIN };
    Step Style { along: Along::Across, place: Place::Middle, gap: 8.0, pad: [4.0, 0.0, 4.0, 0.0], least: Some(44.0), ..PLAIN };
    /// What of a line is read whole: its head, then each of its two sides.
    StepSide Style { along: Along::Flow, ink: Some(Colour::Quiet), letters: (14.0, 20.0, 600), pad: [8.0, 0.0, 4.0, 0.0], ..PLAIN };
    StepHour Style { along: Along::Flow, ink: Some(Colour::Quiet), letters: (12.0, 20.0, 400), ..PLAIN };
    StepWords Style { along: Along::Flow, grows: true, ..PLAIN };
    Said Style { pad: [8.0, 0.0, 0.0, 0.0], letters: (16.0, 25.0, 400), ..PLAIN };
    /// One line of a list, pressed.
    ListKey Style { along: Along::Across, place: Place::Middle, gap: 12.0, pad: [8.0, 12.0, 8.0, 12.0], out: [0.0, 0.0, 4.0, 0.0], round: [14.0; 4], ground: Some(Colour::Card), least: Some(52.0), ..PLAIN };
    ListWords Style { grows: true, ..PLAIN };
    ListName Style { along: Along::Flow, letters: (15.0, 22.0, 600), ..PLAIN };
    ListAbout Style { along: Along::Flow, ink: Some(Colour::Quiet), letters: (14.0, 20.0, 400), lines: 2, ..PLAIN };
    WaitSign Style { ink: Some(Colour::Quiet), side: Some(18.0), ..PLAIN };
    BadSign Style { ink: Some(Colour::Bad), side: Some(18.0), ..PLAIN };
    /// His message, and what is under it.
    Mine Style { place: Place::End, gap: 4.0, out: [32.0, 0.0, 8.0, 0.0], ..PLAIN };
    Bubble Style { gap: 12.0, pad: [12.0, 16.0, 12.0, 16.0], ground: Some(Colour::Mine), round: [22.0, 22.0, 4.0, 22.0], letters: (16.0, 24.8, 400), share: Some(80.0), ..PLAIN };
    When Style { ink: Some(Colour::Quiet), letters: (12.0, 16.0, 400), pad: [4.0, 0.0, 4.0, 0.0], ..PLAIN };
    /// The same place with a key beside it.
    Under Style { along: Along::Across, place: Place::Middle, ..PLAIN };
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
    /// The pictures and the files of a message or an answer.
    Shelf Style { along: Along::Across, place: Place::Start, gap: 8.0, wraps: true, out: [4.0, 0.0, 8.0, 0.0], ..PLAIN };
    PictureKey Style { round: [14.0; 4], ..PLAIN };
    Picture Style { side: Some(156.0), round: [14.0; 4], ground: Some(Colour::Faint), ..PLAIN };
    FileKey Style { along: Along::Across, place: Place::Middle, gap: 8.0, pad: [8.0, 12.0, 8.0, 12.0], ground: Some(Colour::Card), edge: Some(Colour::Line), round: [14.0; 4], ink: Some(Colour::Text), letters: (14.0, 20.0, 600), least: Some(44.0), widest: Some(320.0), ..PLAIN };
    FileName Style { along: Along::Flow, lines: 1, grows: true, ..PLAIN };
    FileSize Style { along: Along::Flow, ink: Some(Colour::Quiet), letters: (12.0, 20.0, 400), ..PLAIN };
    /// What an answer's text is made of.
    /// A paragraph of his own words: what holds it says the room between two.
    HisWords Style { along: Along::Flow, ..PLAIN };
    Paragraph Style { along: Along::Flow, out: [0.0, 0.0, 12.0, 0.0], widest: Some(MEASURE), ..PLAIN };
    Tight Style { along: Along::Flow, widest: Some(MEASURE), ..PLAIN };
    Heading Style { along: Along::Flow, out: [12.0, 0.0, 8.0, 0.0], letters: (19.0, 28.0, 600), widest: Some(MEASURE), ..PLAIN };
    List Style { pad: [0.0, 0.0, 0.0, 16.0], out: [0.0, 0.0, 8.0, 0.0], widest: Some(MEASURE), ..PLAIN };
    Item Style { out: [0.0, 0.0, 4.0, 0.0], ..PLAIN };
    Quote Style { pad: [0.0, 0.0, 0.0, 16.0], out: [0.0, 0.0, 12.0, 0.0], ink: Some(Colour::Quiet), ..PLAIN };
    Code Style { pad: [12.0, 16.0, 12.0, 16.0], out: [0.0, 0.0, 12.0, 0.0], ground: Some(Colour::Card), round: [14.0; 4], letters: (14.0, 21.0, 400), mono: true, slides: true, ..PLAIN };
    /// Code or a quote with its copy key at its side.
    Kept Style { along: Along::Across, place: Place::Start, ground: Some(Colour::Card), round: [14.0; 4], out: [0.0, 0.0, 12.0, 0.0], widest: Some(MEASURE), ..PLAIN };
    KeptCode Style { pad: [12.0, 0.0, 12.0, 16.0], letters: (14.0, 21.0, 400), mono: true, slides: true, grows: true, ..PLAIN };
    KeptQuote Style { pad: [12.0, 0.0, 0.0, 16.0], grows: true, ..PLAIN };
    KeptKey Style { along: Along::Across, place: Place::Middle, pad: [12.0; 4], ink: Some(Colour::Quiet), least: Some(44.0), ..PLAIN };
    Table Style { out: [0.0, 0.0, 12.0, 0.0], letters: (15.0, 22.0, 400), slides: true, ..PLAIN };
    Line PLAIN;
    HeadCell Style { along: Along::Flow, pad: [6.0, 12.0, 6.0, 0.0], letters: (0.0, 0.0, 600), ..PLAIN };
    Cell Style { along: Along::Flow, pad: [6.0, 12.0, 6.0, 0.0], ..PLAIN };
    /// A quiet line: the older words on their way, their read failed.
    Quiet Style { along: Along::Across, place: Place::Middle, ink: Some(Colour::Quiet), least: Some(44.0), ..PLAIN };
    /// The box he writes in.
    Dock Style { pad: [0.0, 12.0, 4.0, 12.0], ..PLAIN }, wide Style { pad: [0.0, 24.0, 12.0, 24.0], widest: Some(1134.0), ..PLAIN };
    Box Style { pad: [4.0, 8.0, 4.0, 8.0], ground: Some(Colour::Card), edge: Some(Colour::Edge), round: [22.0; 4], ..PLAIN };
    Field Style { pad: [12.0, 8.0, 12.0, 8.0], letters: (16.0, 24.0, 400), grows: true, ..PLAIN };
    AttachKey Style { along: Along::Across, place: Place::Middle, pad: [12.0; 4], round: [14.0; 4], least: Some(44.0), out: [2.0, 0.0, 2.0, 0.0], ..PLAIN };
    SendKey Style { along: Along::Across, place: Place::Middle, pad: [12.0, 12.0, 12.0, 12.0], ground: Some(Colour::Faint), round: [14.0; 4], least: Some(44.0), out: [2.0, 0.0, 2.0, 0.0], ..PLAIN };
    SendSign Style { side: Some(20.0), ..PLAIN };
    /// A question put to him: what it is, its words, why it is asked, its answers one press each, what he answered.
    Asks Style { gap: 8.0, pad: [12.0, 12.0, 12.0, 12.0], out: [16.0, 0.0, 8.0, 0.0], ground: Some(Colour::Card), edge: Some(Colour::Edge), round: [22.0; 4], widest: Some(MEASURE), ..PLAIN };
    AsksHead Style { along: Along::Across, place: Place::Middle, gap: 8.0, ink: Some(Colour::Accent), letters: (14.0, 20.0, 600), ..PLAIN };
    AsksWords Style { letters: (17.0, 26.0, 400), ..PLAIN };
    AsksWhy Style { ink: Some(Colour::Quiet), letters: (14.0, 20.0, 400), ..PLAIN };
    AnswerKey Style { along: Along::Across, place: Place::Middle, gap: 12.0, pad: [8.0, 12.0, 8.0, 12.0], round: [14.0; 4], ground: Some(Colour::Page), least: Some(48.0), ..PLAIN };
    AnswerSays Style { along: Along::Flow, ink: Some(Colour::Quiet), letters: (14.0, 20.0, 400), ..PLAIN };
    Advised Style { ground: Some(Colour::Mine), round: [10.0; 4], pad: [1.0, 8.0, 1.0, 8.0], letters: (12.0, 18.0, 700), ..PLAIN };
    OwnKey Style { along: Along::Across, place: Place::Middle, pad: [4.0, 12.0, 4.0, 12.0], ink: Some(Colour::Accent), letters: (14.0, 20.0, 600), least: Some(44.0), ..PLAIN };
    /// The box's own line: where it runs, the last line, the message before, stop; then where he writes.
    BoxKeys Style { along: Along::Across, place: Place::Middle, gap: 4.0, ..PLAIN };
    BoxLine Style { along: Along::Across, place: Place::End, gap: 4.0, ..PLAIN };
    BoxPc Style { along: Along::Across, place: Place::Middle, gap: 8.0, pad: [0.0, 8.0, 0.0, 12.0], letters: (14.0, 20.0, 600), least: Some(44.0), grows: true, ..PLAIN };
    BoxPcName Style { along: Along::Flow, lines: 1, ..PLAIN };
    Dot Style { side: Some(8.0), round: [4.0; 4], ground: Some(Colour::Good), ..PLAIN };
    DotOff Style { side: Some(8.0), round: [4.0; 4], ground: Some(Colour::Quiet), ..PLAIN };
    BoxKey Style { along: Along::Across, place: Place::Middle, pad: [12.0; 4], round: [14.0; 4], least: Some(44.0), ..PLAIN };
    BoxKeyOff Style { along: Along::Across, place: Place::Middle, pad: [12.0; 4], ink: Some(Colour::Line), least: Some(44.0), ..PLAIN };
    /// As high as the keys beside it: the box keeps its height when it comes and goes.
    StopKey Style { along: Along::Across, place: Place::Middle, pad: [12.0; 4], ground: Some(Colour::Faint), round: [14.0; 4], least: Some(44.0), ..PLAIN };
    BoxKeyLit Style { along: Along::Across, place: Place::Middle, pad: [12.0; 4], round: [14.0; 4], ink: Some(Colour::Bad), ground: Some(Colour::Faint), least: Some(44.0), ..PLAIN };
    BoxKeyNew Style { along: Along::Across, place: Place::Middle, gap: 6.0, pad: [4.0, 12.0, 4.0, 12.0], round: [14.0; 4], ink: Some(Colour::Accent), ground: Some(Colour::Mine), letters: (14.0, 20.0, 600), least: Some(44.0), ..PLAIN };
    /// A turn that ended badly, what it says and its keys; the question before everything stops.
    Failed Style { along: Along::Across, place: Place::Middle, gap: 8.0, pad: [0.0, 8.0, 0.0, 8.0], least: Some(44.0), out: [8.0, 0.0, 0.0, 0.0], letters: (15.0, 22.0, 400), ..PLAIN };
    GoOn Style { along: Along::Across, place: Place::Middle, pad: [4.0, 16.0, 4.0, 16.0], round: [14.0; 4], ground: Some(Colour::Accent), ink: Some(Colour::Card), letters: (14.0, 20.0, 600), least: Some(44.0), ..PLAIN };
    StopAsk Style { along: Along::Across, place: Place::Middle, gap: 8.0, wraps: true, pad: [8.0, 12.0, 8.0, 12.0], round: [14.0; 4], ground: Some(Colour::Card), edge: Some(Colour::Line), letters: (15.0, 22.0, 400), ..PLAIN };
    StopYes Style { along: Along::Across, place: Place::Middle, pad: [4.0, 16.0, 4.0, 16.0], round: [14.0; 4], ground: Some(Colour::Bad), ink: Some(Colour::Card), letters: (14.0, 20.0, 600), least: Some(44.0), ..PLAIN };
    /// A picture seen large, and the keys under it.
    Large Style { whole: true, round: [14.0; 4], ..PLAIN };
    LargeKeys Style { along: Along::Across, place: Place::Middle, gap: 8.0, wraps: true, out: [12.0, 0.0, 0.0, 0.0], ..PLAIN };
    Answered Style { along: Along::Across, place: Place::Middle, gap: 8.0, letters: (15.0, 22.0, 600), least: Some(44.0), ..PLAIN };
    /// A list of a project: its title, then a line of columns that fills the rest.
    Board Style { pad: [16.0, 16.0, 16.0, 16.0], gap: 16.0, ..PLAIN }, wide Style { pad: [24.0, 32.0, 24.0, 32.0], gap: 24.0, ..PLAIN };
    ListRows Style { pad: [16.0, 12.0, 24.0, 12.0], ..PLAIN }, wide Style { pad: [24.0, 24.0, 24.0, 24.0], widest: Some(717.0), ..PLAIN };
    BoardHead Style { along: Along::Across, place: Place::Middle, gap: 16.0, wraps: true, ..PLAIN };
    BoardTitle Style { along: Along::Flow, letters: (24.0, 32.0, 700), ..PLAIN };
    BoardLeaves Style { along: Along::Across, place: Place::Middle, gap: 8.0, ink: Some(Colour::Accent), letters: (14.0, 20.0, 400), ..PLAIN };
    Lanes Style { along: Along::Across, place: Place::Fill, gap: 24.0, grows: true, slides: true, ..PLAIN };
    Lane Style { gap: 16.0, pad: [24.0, 24.0, 0.0, 24.0], round: [22.0; 4], ground: Some(Colour::Inset), column: true, ..PLAIN };
    /// One that holds nothing: on a phone its title's room alone, so the next one is what he sees.
    LaneBare Style { gap: 16.0, pad: [24.0, 24.0, 0.0, 24.0], round: [22.0; 4], ground: Some(Colour::Inset), own: true, ..PLAIN }, wide Style { gap: 16.0, pad: [24.0, 24.0, 0.0, 24.0], round: [22.0; 4], ground: Some(Colour::Inset), column: true, ..PLAIN };
    LaneHead Style { along: Along::Across, gap: 4.0, letters: (14.0, 20.0, 600), ..PLAIN };
    LaneCount Style { ink: Some(Colour::Quiet), letters: (14.0, 20.0, 400), ..PLAIN };
    LaneCards Style { gap: 16.0, pad: [0.0, 0.0, 24.0, 0.0], grows: true, scrolls: true, ..PLAIN };
    LaneNone Style { ink: Some(Colour::Quiet), letters: (14.0, 20.0, 400), ..PLAIN };
    LaneMore Style { along: Along::Across, place: Place::Middle, pad: [4.0, 8.0, 4.0, 8.0], letters: (14.0, 20.0, 600), least: Some(44.0), ..PLAIN };
    /// A card: what it is, its title, what is said of it, what he replied, when.
    Card Style { gap: 8.0, pad: [24.0; 4], round: [22.0; 4], ground: Some(Colour::Card), edge: Some(Colour::Line), letters: (14.0, 20.0, 400), ..PLAIN };
    CardKind Style { along: Along::Across, place: Place::Middle, gap: 8.0, ink: Some(Colour::Accent), ..PLAIN };
    CardTitle Style { along: Along::Flow, letters: (14.0, 20.0, 600), ..PLAIN };
    CardSaid Style { along: Along::Flow, ..PLAIN };
    CardReply Style { along: Along::Across, place: Place::Start, gap: 8.0, ink: Some(Colour::Accent), letters: (14.0, 20.0, 400), ..PLAIN };
    CardFoot Style { along: Along::Across, place: Place::Start, gap: 8.0, ink: Some(Colour::Quiet), ..PLAIN };
    /// The same with room for what may stop its agents: no card moves when it is said.
    CardFootHeld Style { along: Along::Across, place: Place::Start, gap: 8.0, ink: Some(Colour::Quiet), least: Some(48.0), ..PLAIN };
    CardWhen Style { along: Along::Flow, grows: true, ..PLAIN };
    /// What is open over a list.
    OpenHead Style { along: Along::Across, place: Place::Middle, gap: 8.0, pad: [8.0, 0.0, 0.0, 0.0], ink: Some(Colour::Quiet), letters: (14.0, 20.0, 400), widest: Some(MEASURE), ..PLAIN };
    OpenTitle Style { along: Along::Flow, letters: (24.0, 30.0, 700), pad: [8.0, 0.0, 12.0, 0.0], widest: Some(MEASURE), ..PLAIN };
    OpenSaid Style { pad: [0.0, 0.0, 12.0, 0.0], letters: (16.0, 25.0, 400), widest: Some(MEASURE), ..PLAIN };
    OpenFile Style { pad: [0.0, 0.0, 12.0, 0.0], widest: Some(MEASURE), ..PLAIN };
    HisSaid Style { gap: 8.0, pad: [16.0; 4], out: [0.0, 0.0, 12.0, 0.0], round: [22.0; 4], ground: Some(Colour::Faint), widest: Some(MEASURE), ..PLAIN };
    HisWordsAt Style { gap: 12.0, letters: (16.0, 25.0, 400), ..PLAIN };
    Replied Style { gap: 8.0, pad: [16.0; 4], out: [0.0, 0.0, 12.0, 0.0], round: [22.0; 4], ground: Some(Colour::Mine), widest: Some(MEASURE), ..PLAIN };
    OpenKeys Style { along: Along::Across, place: Place::Middle, gap: 8.0, wraps: true, pad: [0.0, 0.0, 12.0, 0.0], ..PLAIN };
    OpenKey Style { along: Along::Across, place: Place::Middle, pad: [4.0, 12.0, 4.0, 12.0], round: [14.0; 4], ground: Some(Colour::Card), edge: Some(Colour::Line), letters: (14.0, 20.0, 600), least: Some(44.0), ..PLAIN };
    OpenKeyBare Style { along: Along::Across, place: Place::Middle, pad: [4.0, 12.0, 4.0, 12.0], round: [14.0; 4], letters: (14.0, 20.0, 600), least: Some(44.0), ..PLAIN };
    DeleteKey Style { along: Along::Across, place: Place::Middle, pad: [12.0; 4], round: [14.0; 4], ink: Some(Colour::Quiet), least: Some(44.0), ends: true, ..PLAIN };
    BoxSays Style { along: Along::Flow, ink: Some(Colour::Quiet), letters: (14.0, 20.0, 400), pad: [4.0, 12.0, 4.0, 12.0], ..PLAIN };
    /// A thing that waits, in its list.
    ItemCard Style { out: [16.0, 0.0, 0.0, 0.0], round: [22.0; 4], ground: Some(Colour::Card), edge: Some(Colour::Line), ..PLAIN };
    ItemOpens Style { gap: 8.0, pad: [16.0, 16.0, 8.0, 16.0], ..PLAIN };
    ItemPicture Style { band: Some(120.0), round: [14.0; 4], ground: Some(Colour::Faint), ..PLAIN };
    ItemHead Style { along: Along::Across, place: Place::Middle, gap: 8.0, ink: Some(Colour::Quiet), letters: (14.0, 20.0, 400), widest: Some(MEASURE), ..PLAIN };
    ItemWhose Style { along: Along::Flow, grows: true, lines: 1, ..PLAIN };
    ItemWhen Style { along: Along::Flow, ..PLAIN };
    ItemTitle Style { along: Along::Flow, letters: (16.0, 22.0, 600), ..PLAIN };
    ItemLine Style { along: Along::Flow, letters: (14.0, 20.0, 400), lines: 2, ..PLAIN };
    /// His projects: the page's own ground, one line each, what stands under its name.
    Lines Style { pad: [0.0, 12.0, 24.0, 12.0], ground: Some(Colour::Card), ..PLAIN }, wide Style { pad: [8.0, 24.0, 24.0, 24.0], ground: Some(Colour::Card), round: [22.0; 4], widest: Some(717.0), ..PLAIN };
    ListTitle Style { along: Along::Flow, lines: 1, grows: true, letters: (24.0, 32.0, 700), ..PLAIN };
    ListKeyBare Style { along: Along::Across, place: Place::Middle, pad: [12.0, 10.0, 12.0, 10.0], round: [14.0; 4], least: Some(44.0), ..PLAIN };
    LineKey Style { along: Along::Across, place: Place::Middle, gap: 20.0, pad: [6.0, 8.0, 6.0, 16.0], least: Some(60.0), ruled: true, ..PLAIN };
    LineWords Style { gap: 4.0, grows: true, ..PLAIN };
    LineHead Style { along: Along::Across, place: Place::Middle, gap: 8.0, ..PLAIN };
    LineName Style { along: Along::Flow, lines: 1, grows: true, letters: (14.0, 20.0, 600), ..PLAIN };
    LineNote Style { along: Along::Across, place: Place::Middle, gap: 8.0, letters: (12.0, 18.0, 400), ..PLAIN };
    LinePc Style { along: Along::Flow, lines: 1, ..PLAIN };
    LineStrong Style { letters: (12.0, 18.0, 600), ..PLAIN };
    LineCalls Style { ground: Some(Colour::Call), ink: Some(Colour::CallInk), round: [9.0; 4], pad: [0.0, 5.0, 0.0, 5.0], letters: (12.0, 18.0, 600), ..PLAIN };
    LineSign Style { side: Some(16.0), ..PLAIN };
    Tile Style { along: Along::Across, place: Place::Middle, side: Some(24.0), round: [12.0; 4], centred: true, ink: Some(Colour::White), ground: Some(Colour::Quiet), letters: (11.0, 24.0, 700), ..PLAIN };
    TileBare Style { along: Along::Across, place: Place::Middle, side: Some(24.0), round: [12.0; 4], centred: true, edge: Some(Colour::Edge), ..PLAIN };
    BoxHint Style { along: Along::Flow, pad: [12.0, 8.0, 12.0, 8.0], ink: Some(Colour::Quiet), letters: (16.0, 24.0, 400), grows: true, ..PLAIN };
    ItemKeys Style { along: Along::Across, place: Place::Middle, gap: 8.0, wraps: true, pad: [0.0, 16.0, 12.0, 16.0], ..PLAIN };
}
