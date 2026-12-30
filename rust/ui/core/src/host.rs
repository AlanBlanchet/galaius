//! What the window stands in (`Opener`): the installed app, or a browser's tab (`platform::web::Bar`).
//!
//! The installed app and the window it opens: the same program started a second time, drawing its own screens. The app
//! keeps the tray, the notifications, the updates and the one session; the window draws. Each tells the other one JSON
//! line at a time (`Asked`: the app to the window, on its standard input; `Said`: the window to the app, on its standard
//! output). The app gone, the window's input closes and the window ends with it.

use std::io::{self, BufRead, BufReader, Read, Write};
use std::sync::{LazyLock, Mutex, PoisonError};
use std::time::Duration;

use futures_channel::oneshot;
use futures_util::FutureExt;
use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};

use crate::client::{Error, Server};
use crate::platform::Pending;

/// The word, after the server's address, that starts the program as the app's window. A link the system hands the program
/// is one word alone: it never says this.
pub const WORD: &str = "--screens";

/// Where a window of the app stands on the screen, in the screen's own pixels. The web page and the Rust screens take each
/// other's place: the app gives it to the window it opens (`Stand::GIVEN`), and the window says each one it is moved to.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct Stand {
    /// The corner of what it draws on Linux, of its frame elsewhere.
    pub x: i32,
    pub y: i32,
    pub width: u32,
    pub height: u32,
    /// Thousandths of a screen pixel to one of the window's own.
    pub scale: u32,
    /// It fills the screen: the rest is where it stood before.
    pub filled: bool,
}

impl Stand {
    /// The setting of the window's start that holds it.
    pub const GIVEN: &'static str = "GALAIUS_WINDOW_STAND";
    /// The least a window is drawn at.
    const LEAST: u32 = 200;

    pub fn word(&self) -> String {
        serde_json::to_string(self).unwrap_or_default()
    }

    /// As `word` wrote it; None: it is no place a window can stand on.
    pub fn of(word: &str) -> Option<Self> {
        serde_json::from_str(word).ok().filter(|stand: &Self| stand.width.min(stand.height) >= Self::LEAST && (250..=8000).contains(&stand.scale))
    }

    /// The one the app gave this window.
    pub fn given() -> Option<Self> {
        Self::of(&std::env::var(Self::GIVEN).ok()?)
    }

    /// `pixels` of the screen, in the window's own.
    pub fn own(&self, pixels: f64) -> f64 {
        pixels * 1000.0 / f64::from(self.scale)
    }

    /// Now at `now`: filling the screen, it keeps where it stood.
    #[must_use]
    pub fn moved(self, now: Self) -> Self {
        if now.filled { Self { filled: true, ..self } } else { now }
    }
}

/// What the app tells its window.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Asked {
    /// To the front, on this place if any.
    Open { place: Option<String> },
    /// He is signed in: the session kept is his.
    SignedIn,
}

/// What the window tells the app.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Said {
    /// It stands, its first frame drawn.
    Drawn,
    /// Whether it is the window he is in.
    Front { front: bool },
    /// He is on this place now.
    At { place: String },
    /// It was moved here, or resized.
    Stands { stand: Stand },
    /// A place asked for that these screens do not have: the web page's.
    Elsewhere { place: String },
    /// No session, or one that is over: the app signs him in.
    SignIn,
}

/// `word` as its line.
pub fn tell(to: &mut impl Write, word: &impl Serialize) -> io::Result<()> {
    writeln!(to, "{}", serde_json::to_string(word)?)?;
    to.flush()
}

/// Every word that comes, until the other side ends. A line this version does not know is passed over.
pub fn listen<T: DeserializeOwned>(from: impl Read, mut heard: impl FnMut(T)) {
    for line in BufReader::new(from).lines().map_while(Result::ok) {
        if let Ok(word) = serde_json::from_str(&line) {
            heard(word);
        }
    }
}

/// What the window stands in: it says which place he is on, and asks for others.
pub trait Opener {
    fn say(&self, said: &Said);

    /// Each `Open` it asks, from the first; None once it is gone: the window closes.
    fn attend(&'static self, opened: impl Fn(Option<Asked>) + Send + 'static);
}

/// The app, as its window reaches it.
#[derive(Default)]
pub struct App {
    signing: Mutex<Vec<oneshot::Sender<()>>>,
}

/// The app that opened this window; None: the window stands alone.
pub fn app() -> Option<&'static App> {
    static APP: LazyLock<Option<App>> = LazyLock::new(|| (std::env::args().nth(2).as_deref() == Some(WORD)).then(App::default));
    APP.as_ref()
}

impl App {
    /// How long a window whose app is gone may take to close by itself.
    const LAST: Duration = Duration::from_secs(2);

    fn signing(&self) -> std::sync::MutexGuard<'_, Vec<oneshot::Sender<()>>> {
        self.signing.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// The app asked to sign him in, awaited until it has.
    pub fn sign_in(&self) -> Pending<Result<(), Error>> {
        let (done, signed) = oneshot::channel();
        self.signing().push(done);
        self.say(&Said::SignIn);
        async move { signed.await.map_err(|_| Error::SignedOut) }.boxed_local()
    }
}

impl Opener for App {
    fn say(&self, said: &Said) {
        let _ = tell(&mut io::stdout().lock(), said);
    }

    /// On a thread of its own.
    fn attend(&'static self, opened: impl Fn(Option<Asked>) + Send + 'static) {
        std::thread::spawn(move || {
            listen(io::stdin().lock(), |asked| match asked {
                Asked::SignedIn => {
                    for waiting in self.signing().drain(..) {
                        let _ = waiting.send(());
                    }
                }
                open => opened(Some(open)),
            });
            opened(None);
            std::thread::sleep(Self::LAST);
            std::process::exit(0);
        });
    }
}

/// The place `url` names when it is the platform's own page at `server` (`https://host/#chat?run=…`).
pub fn place_at(server: &Server, url: &str) -> Option<String> {
    let page = url.strip_prefix(server.origin())?;
    let (path, place) = page.split_once('#')?;
    (matches!(path, "" | "/") || path.starts_with("/plateform")).then(|| place.to_owned()).filter(|place| !place.is_empty())
}

/// Whether `place` is one of `workspace`'s: a link says its workspace only when it is another than the one shown.
pub fn within(place: &str, workspace: Option<&str>) -> bool {
    let asked = place.split_once('?').map_or("", |(_, asked)| asked);
    form_urlencoded::parse(asked.as_bytes()).find(|(key, _)| key == "workspace").is_none_or(|(_, named)| workspace == Some(named.as_ref()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_side_reads_what_the_other_wrote_and_passes_over_what_it_does_not_know() {
        let (asked, said) = (
            [Asked::Open { place: Some("chat?run=1".into()) }, Asked::Open { place: None }, Asked::SignedIn],
            [Said::Drawn, Said::Front { front: true }, Said::At { place: "chat?run=1".into() }, Said::Elsewhere { place: "data".into() }, Said::Stands { stand: STAND }, Said::SignIn],
        );
        fn over<T: Serialize + DeserializeOwned>(words: &[T]) -> Vec<T> {
            let mut wire = Vec::new();
            for word in words {
                tell(&mut wire, word).unwrap();
                wire.extend(b"{\"kind\":\"later\"}\nnot json\n");
            }
            let mut heard = Vec::new();
            listen(wire.as_slice(), |word| heard.push(word));
            heard
        }
        assert_eq!(over(&asked), asked);
        assert_eq!(over(&said), said);
    }

    const STAND: Stand = Stand { x: -1900, y: 40, width: 1200, height: 800, scale: 1250, filled: false };

    #[test]
    fn a_stand_reads_back_and_one_that_fills_the_screen_keeps_where_it_stood() {
        let filling = Stand { x: 0, y: 0, width: 1920, height: 1080, filled: true, ..STAND };
        for stand in [STAND, filling] {
            assert_eq!(Stand::of(&stand.word()), Some(stand));
        }
        for bad in [Stand { width: 0, ..STAND }, Stand { height: 199, ..STAND }, Stand { scale: 0, ..STAND }] {
            assert_eq!(Stand::of(&bad.word()), None, "{bad:?}");
        }
        assert_eq!((Stand::of(""), Stand::of("{}"), Stand::of("web")), (None, None, None));
        assert_eq!(STAND.own(1250.0), 1000.0);
        assert_eq!(STAND.moved(filling), Stand { filled: true, ..STAND });
        assert_eq!(STAND.moved(filling).moved(Stand { x: 5, ..STAND }), Stand { x: 5, ..STAND });
    }

    #[test]
    fn only_the_servers_own_page_is_a_place() {
        let server = Server::from("https://galaius.example");
        assert_eq!(place_at(&server, "https://galaius.example/#connectors/mail").as_deref(), Some("connectors/mail"));
        assert_eq!(place_at(&server, "https://galaius.example/plateform/#data").as_deref(), Some("data"));
        for other in ["https://galaius.example/", "https://galaius.example/#", "https://galaius.example.evil.test/#data", "https://evil.test/#data", "https://galaius.example/v1/x#y"] {
            assert_eq!(place_at(&server, other), None, "{other}");
        }
    }

    #[test]
    fn a_link_says_the_workspace_it_is_of() {
        for (place, here) in [("chat?run=1b-2c&at=17", true), ("chat?run=1b-2c&workspace=w", true), ("data", true), ("chat?run=1b-2c&workspace=other", false), ("data?workspace=other", false)] {
            assert_eq!(within(place, Some("w")), here, "{place}");
        }
        assert!(!within("data?workspace=w", None) && within("data", None));
    }
}
