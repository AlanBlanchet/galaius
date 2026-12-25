//! A sign-in at a connector's own site: its page opens in his browser, the window stays, follows it and says how it ended,
//! where he pressed. The server finishes it as it does for the platform's own screens in the installed app.

use std::time::Duration;

use galaius_ui_core::client::Error;
use galaius_ui_core::lists::{All, Service};
use galaius_ui_core::reach::{Answer, At, Begun, Consent, Fell, Way};
use gpui_kit::prelude::*;
use gpui_kit::*;
use web_time::Instant;

use crate::kit::{Drawn, Pressed as _};
use crate::theme::Theme;
use crate::view::{error_words, HisReads};
use crate::words::{fill, Language, Words as _};

/// Between two looks at whether he answered, and how many it is given: the server keeps a sign-in ten minutes.
const LOOK: Duration = Duration::from_secs(3);
const LOOKS: usize = 200;
/// Between two looks at whether he is back at the window, and how long he is back before one that has not ended is said.
const GLANCE: Duration = Duration::from_secs(1);
const GRACE: Duration = Duration::from_secs(30);

/// What the window does about it.
pub enum Came {
    /// This page opens in his browser.
    Page(String),
    /// He is signed in: what it gave is read.
    Gave,
    SignedOut,
}

/// How it goes.
#[derive(Debug, Clone, PartialEq, Eq)]
enum Stands {
    /// Its page is open, or about to.
    Open,
    /// He is back and it has not ended: it still may.
    Late,
    /// It ended with nothing, or did not begin.
    Ended(String),
}

pub struct Away {
    way: Way,
    stands: Stands,
    /// The service's answer comes back to this window: no session of his browser counts.
    comes_back: bool,
    theme: Theme,
    language: Language,
    reads: HisReads,
    /// The look at its end, and the one at whether he is back.
    tasks: Vec<Task<()>>,
}

impl EventEmitter<Came> for Away {}

/// The port of this computer a service's answer comes back to, while its press lasts.
struct Port {
    at: At,
    came: async_channel::Receiver<Answer>,
    #[cfg(not(target_family = "wasm"))]
    _open: galaius_ui_core::comeback::Waiting,
}

impl Port {
    /// The answer, waited for by the port as a whole: a task holding its receiver alone would close it at once.
    async fn answer(self) -> Result<Answer, Fell> {
        self.came.recv().await.map_err(|_| Fell::Failed)
    }
}

impl Drawn for Away {
    fn theme(&self) -> &Theme {
        &self.theme
    }
}

/// Since when he is back at the window, at a glance made `now`.
fn back(since: Option<Instant>, front: bool, now: Instant) -> Option<Instant> {
    front.then(|| since.unwrap_or(now))
}

/// Whether he has been back long enough for a sign-in that has not ended to be said.
fn late(since: Option<Instant>, now: Instant) -> bool {
    since.is_some_and(|since| now.duration_since(since) >= GRACE)
}

/// Whether the service `key` is his now, as the server says it.
async fn joined(reads: &HisReads, key: &str) -> bool {
    reads.ask(All::<Service>::of(reads.workspace())).await.is_ok_and(|services| services.iter().any(|service| service.key == key && service.state == "connected"))
}

fn fell(why: Fell, language: Language) -> &'static str {
    match why {
        Fell::Denied => language.sign_in_denied(),
        Fell::OtherAccount => language.sign_in_other(),
        Fell::NotGranted => language.sign_in_unticked(),
        Fell::Failed => language.sign_in_undone(),
    }
}

impl Away {
    pub fn new(way: Way, reads: HisReads, theme: Theme, language: Language, cx: &mut Context<Self>) -> Self {
        let mut away = Self { way, stands: Stands::Open, comes_back: false, theme, language, reads, tasks: Vec::new() };
        away.begin(cx);
        away
    }

    pub fn dress(&mut self, theme: Theme, language: Language, cx: &mut Context<Self>) {
        (self.theme, self.language) = (theme, language);
        cx.notify();
    }

    /// Begun, or begun again: the one before is followed no more.
    fn begin(&mut self, cx: &mut Context<Self>) {
        (self.stands, self.comes_back) = (Stands::Open, false);
        let port = self.port();
        let (address, body) = self.way.begins(self.reads.workspace(), port.as_ref().map(|port| &port.at));
        let begun = self.reads.send::<Begun>(address, body);
        self.tasks = vec![cx.spawn(async move |away, cx| {
            let begun = begun.await;
            let _ = away.update(cx, |away, cx| away.began(begun, port, cx));
        })];
        cx.notify();
    }

    /// Where a service's answer is waited for. None: the provider's own way, or a window with no port to open.
    #[cfg(not(target_family = "wasm"))]
    fn port(&self) -> Option<Port> {
        let Way::Service(_) = self.way else { return None };
        let door = galaius_ui_core::comeback::Door::open().ok()?;
        let (tell, came) = async_channel::bounded(1);
        let at = door.at().clone();
        Some(Port { at, came, _open: door.wait(self.theme.mode, self.language, move |answer| drop(tell.try_send(answer))) })
    }

    /// A browser's tab has none.
    #[cfg(target_family = "wasm")]
    fn port(&self) -> Option<Port> {
        None
    }

    fn began(&mut self, begun: Result<Begun, Error>, port: Option<Port>, cx: &mut Context<Self>) {
        match begun {
            Ok(begun) => match begun.page() {
                Some(page) => {
                    cx.emit(Came::Page(page.to_owned()));
                    let followed = match port.filter(|_| begun.comes_back()) {
                        Some(port) => {
                            self.comes_back = true;
                            self.finish(begun, port, cx)
                        }
                        None => self.look(begun.consent.clone(), cx),
                    };
                    self.tasks = vec![followed, self.glance(cx)];
                }
                // Signed in already, on another screen of his.
                None => cx.emit(Came::Gave),
            },
            Err(Error::SignedOut) => cx.emit(Came::SignedOut),
            Err(error) => self.ends(fill(self.language.sign_in_not_open(), error_words(&error, false, self.language)), cx),
        }
    }

    /// It gave nothing, and `why`.
    fn ends(&mut self, why: String, cx: &mut Context<Self>) {
        self.stands = Stands::Ended(why);
        cx.notify();
    }

    /// The service's answer waited for at this press's `port`, then finished here, in the window's own session.
    fn finish(&self, begun: Begun, port: Port, cx: &mut Context<Self>) -> Task<()> {
        let (reads, way) = (self.reads.clone(), self.way.clone());
        cx.spawn(async move |away, cx| {
            let answer = port.answer().await;
            // He answered: the window he pressed in is the one he looks at next.
            let _ = cx.update(|cx| cx.activate(true));
            let ended = match answer.and_then(|answer| begun.finished(reads.workspace(), answer)) {
                Err(why) => Err(why),
                Ok((address, body)) => match reads.send::<serde::de::IgnoredAny>(address, body).await {
                    Ok(_) => Ok(()),
                    Err(Error::SignedOut) => return drop(away.update(cx, |_, cx| cx.emit(Came::SignedOut))),
                    // Its answer may be lost and the sign-in done: the server says which.
                    Err(_) => match &way {
                        Way::Service(key) if joined(&reads, key).await => Ok(()),
                        _ => Err(Fell::Failed),
                    },
                },
            };
            let _ = away.update(cx, |away, cx| away.over(ended, cx));
        })
    }

    fn over(&mut self, ended: Result<(), Fell>, cx: &mut Context<Self>) {
        match ended {
            Ok(()) => cx.emit(Came::Gave),
            Err(why) => self.ends(fell(why, self.language).to_owned(), cx),
        }
    }

    /// Looked at until it ends: by what the server says of the consent, else by the service being his.
    fn look(&self, consent: Option<String>, cx: &mut Context<Self>) -> Task<()> {
        let (reads, way) = (self.reads.clone(), self.way.clone());
        cx.spawn(async move |away, cx| {
            for _ in 0..LOOKS {
                cx.background_executor().timer(LOOK).await;
                let ended = match (&consent, &way) {
                    (Some(consent), _) => reads.get::<Consent>(&["data", "consents", consent], "").await.ok().and_then(|consent| consent.ended()),
                    (None, Way::Service(key)) => joined(&reads, key).await.then_some(Ok(())),
                    (None, Way::Provider { .. }) => None,
                };
                let Some(ended) = ended else { continue };
                let _ = away.update(cx, |away, cx| away.over(ended, cx));
                return;
            }
            let _ = away.update(cx, |away, cx| away.ends(away.language.sign_in_undone().to_owned(), cx));
        })
    }

    /// Looked at apart from the server, however slow it is: he is back, and nothing ended.
    fn glance(&self, cx: &mut Context<Self>) -> Task<()> {
        cx.spawn(async move |away, cx| {
            let mut since = None;
            loop {
                cx.background_executor().timer(GLANCE).await;
                let over = away.update(cx, |away, cx| {
                    let now = Instant::now();
                    since = back(since, cx.active_window().is_some(), now);
                    if away.stands != Stands::Open {
                        return true;
                    }
                    if late(since, now) {
                        away.stands = Stands::Late;
                        cx.notify();
                    }
                    false
                });
                if over.unwrap_or(true) {
                    return;
                }
            }
        })
    }

    /// What is said of it, and whether it is over or late: begun again at a press.
    fn says(&self) -> (String, bool) {
        let language = self.language;
        match &self.stands {
            Stands::Open => (language.answer_there().to_owned(), false),
            // Its answer is taken in the browser's own session of his.
            Stands::Late if self.way.needs_session() && !self.comes_back => (language.sign_in_late_there().to_owned(), true),
            Stands::Late => (language.sign_in_late().to_owned(), true),
            Stands::Ended(why) => (why.clone(), true),
        }
    }
}

impl Render for Away {
    fn render(&mut self, _: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let (words, again) = self.says();
        div()
            .w_full()
            // A press beside its key is not one on the card under it.
            .block_mouse_except_scroll()
            .flex()
            .flex_col()
            .gap(size.s4)
            .text_size(size.caption)
            .line_height(size.caption_line)
            .text_color(if again { colour.danger } else { colour.text })
            .child(words)
            .when(again, |said| {
                said.child(div().flex().child(self.button("again", self.language.retry(), false).h(size.s32).px(size.s12).on_press(cx.listener(|away, _: &ClickEvent, _, cx| {
                    cx.stop_propagation();
                    away.begin(cx);
                }))))
            })
    }
}

#[cfg(test)]
mod tests {
    use super::{back, late, Instant, GRACE};
    use std::time::Duration;

    #[test]
    fn a_sign_in_is_late_only_once_he_is_back_and_within_the_minute() {
        let start = Instant::now();
        let at = |seconds: u64| start + Duration::from_secs(seconds);
        // Away the whole time: never late. Back at 100 s: said by 130 s; gone again before, counted from his next return.
        assert!(!late(back(None, false, at(500)), at(500)));
        let since = back(None, true, at(100));
        assert_eq!([110, 129, 130].map(|now| late(back(since, true, at(now)), at(now))), [false, false, true]);
        let gone = back(since, false, at(120));
        assert_eq!([(140, false), (170, true)].map(|(now, _)| late(back(gone, true, at(140)), at(now))), [false, true]);
        assert!(GRACE < Duration::from_secs(60));
    }
}
