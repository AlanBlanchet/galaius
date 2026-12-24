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

    pub fn say(&self, said: &Said) {
        let _ = tell(&mut io::stdout().lock(), said);
    }

    /// Each `Open` the app asks, on a thread of its own; None once the app is gone: the window closes.
    pub fn attend(&'static self, opened: impl Fn(Option<Asked>) + Send + 'static) {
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

/// The place `url` names when it is the platform's own page at `server` (`https://host/#chat?run=…`).
pub fn place_at(server: &Server, url: &str) -> Option<String> {
    let page = url.strip_prefix(server.origin())?;
    let (path, place) = page.split_once('#')?;
    (matches!(path, "" | "/") || path.starts_with("/plateform")).then(|| place.to_owned()).filter(|place| !place.is_empty())
}

/// The conversation `place` names, when it is one of `workspace`'s (a link says its workspace only when it is another
/// than the one shown).
pub fn conversation_at(place: &str, workspace: Option<&str>) -> Option<String> {
    let asked = place.strip_prefix("chat?")?;
    let named = |name: &str| form_urlencoded::parse(asked.as_bytes()).find(|(key, _)| key == name).map(|(_, value)| value.into_owned());
    let here = named("workspace").is_none_or(|named| workspace == Some(named.as_str()));
    named("run").filter(|run| here && !run.is_empty())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_side_reads_what_the_other_wrote_and_passes_over_what_it_does_not_know() {
        let (asked, said) = (
            [Asked::Open { place: Some("chat?run=1".into()) }, Asked::Open { place: None }, Asked::SignedIn],
            [Said::Drawn, Said::Front { front: true }, Said::At { place: "chat?run=1".into() }, Said::Elsewhere { place: "data".into() }, Said::SignIn],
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
    fn a_link_names_a_conversation_of_the_workspace_shown() {
        assert_eq!(conversation_at("chat?run=1b-2c&at=17", Some("w")).as_deref(), Some("1b-2c"));
        assert_eq!(conversation_at("chat?run=1b-2c&workspace=w", Some("w")).as_deref(), Some("1b-2c"));
        assert_eq!(conversation_at("chat?run=1b-2c&workspace=other", Some("w")), None);
        for none in ["chat", "chat?run=", "chat?project=p", "data?run=1"] {
            assert_eq!(conversation_at(none, Some("w")), None, "{none}");
        }
    }
}
