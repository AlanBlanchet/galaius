//! A document to sign, open where it waits: its PDF under the keys that sign it, send it or take its signed file back.

use std::time::Duration;

use galaius_ui_core::api::Bytes;
use galaius_ui_core::client::Error;
use galaius_ui_core::lists::{All, Listed as _};
use galaius_ui_core::platform::Platform as _;
use galaius_ui_core::reach::Way;
use galaius_ui_core::signing::{web, Deed, Signature, Step, Went};
use gpui_kit::prelude::*;
use gpui_kit::*;

use super::{Did, Opened};
use crate::away::{Away, Came};
use crate::board::Leads;
use crate::kit::{Drawn as _, Pressed as _};
use crate::shell::{Here as Around, Shell as _};
use crate::view::error_words;
use crate::words::{fill, Language, Words as _};

/// Between two reads of its record while it is open: he signs elsewhere, and it comes back by itself.
const EVERY: Duration = Duration::from_secs(10);

#[derive(Default)]
pub(super) struct Signing {
    /// None: not read yet; Some(None): the server holds none of his by that name.
    record: Option<Option<Signature>>,
    /// A press whose answer is on its way.
    going: bool,
    /// What the last press, or the last read, could not do.
    said: Option<String>,
    /// The PDF he gave, whose words are not the document's: his to give all the same.
    unproven: Option<Vec<u8>>,
    reading: Option<Task<()>>,
    /// His sign-in at the service, once he began it.
    joining: Option<Entity<Away>>,
}

/// Why the signed file he gave was not taken.
fn not_taken(error: &Error, name: &str, language: Language) -> String {
    let code = match error {
        Error::Refused(refusal) => refusal.code.as_str(),
        _ => "",
    };
    match (code, error.status()) {
        ("another_document", _) => fill(language.sign_another(), name),
        ("same_as_original", _) => language.sign_original().into(),
        ("mail_sent" | "mail_leaving", _) => language.sign_mail_left().into(),
        ("mail_gone", _) => language.sign_mail_gone().into(),
        ("not_a_pdf", _) | (_, Some(400)) => language.sign_no_pdf().into(),
        (_, Some(409)) => language.sign_ended().into(),
        _ => fill(language.not_changed(), error_words(error, false, language)),
    }
}

/// What the record says went otherwise.
fn noted(record: &Signature, language: Language) -> Option<String> {
    let words = match record.note.as_deref()? {
        "send_refused" => language.sign_refused_send(),
        "send_unreached" => language.sign_unreached(),
        "send_unknown" => language.sign_unknown(),
        "document_gone" => return Some(language.sign_file_gone().into()),
        "signs_first" => return Some(language.sign_others_after().into()),
        "taken_by_hand" => return Some(language.sign_unproven().into()),
        _ => language.sign_give_it(),
    };
    Some(fill(words, &record.service))
}

/// Where it stands (none before it left: the item's own kind says it), and what his press does.
fn stands(record: &Signature, language: Language) -> (String, Option<String>) {
    let service = record.service.as_str();
    let named = |words: &str| Some(fill(words, service));
    match record.step() {
        Step::Yours => (
            record.mail_waits().map_or_else(|| language.sign_yours().to_owned(), |mail| fill(language.sign_before_mail(), &mail.to)),
            named(language.sign_yours_how()),
        ),
        Step::Joins => (String::new(), Some(language.sign_once_joined().into())),
        Step::Opens => (String::new(), named(language.sign_drop_there())),
        Step::Sends => (String::new(), named(language.sign_leaves_here())),
        Step::YoursFirst => (language.sign_waits_you().into(), None),
        Step::Others => (language.sign_waits().into(), None),
        Step::FileMissing => (language.sign_waits_file().into(), None),
        Step::Signed => (language.sign_done().into(), None),
        Step::Taken => (language.sign_given_by_you().into(), None),
        Step::Refused => (language.sign_was_refused().into(), None),
        Step::Expired => (language.sign_expired().into(), None),
        Step::Stopped => (language.stopped().into(), None),
    }
}

impl Opened {
    fn record(&self) -> Option<&Signature> {
        self.signing.as_ref()?.record.as_ref()?.as_ref()
    }

    /// Its record read now, and again until it ends; its document read once it is known, the signed one once it is there.
    pub(super) fn follow_signing(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let (reads, id) = (self.reads.clone(), self.item.id.clone());
        let reading = cx.spawn_in(window, async move |view, cx| loop {
            let read = reads.ask(All::<Signature>::of(reads.workspace())).await;
            let over = view.update_in(cx, |view, window, cx| {
                let language = view.language;
                let Some(signing) = &mut view.signing else { return true };
                match read {
                    Ok(rows) => signing.record = Some(rows.into_iter().find(|row| row.id() == id)),
                    Err(Error::SignedOut) => {
                        cx.emit(Leads::SignedOut);
                        return true;
                    }
                    // What it said stands.
                    Err(_) if signing.record.is_some() => {}
                    Err(error) => signing.said = Some(error_words(&error, false, language)),
                }
                cx.notify();
                let Some(record) = view.record() else { return false };
                let (file, over) = (record.file().clone(), record.step().over());
                if view.files.first() != Some(&file) {
                    (view.files, view.chosen) = (vec![file], 0);
                    view.read(window, cx);
                }
                over
            });
            if over.unwrap_or(true) {
                return;
            }
            cx.background_executor().timer(EVERY).await;
        });
        if let Some(signing) = &mut self.signing {
            signing.reading = Some(reading);
        }
    }

    /// A press begins: false while another is on its way.
    fn begins(&mut self) -> bool {
        let Some(signing) = self.signing.as_mut().filter(|signing| !signing.going) else { return false };
        (signing.going, signing.said) = (true, None);
        true
    }

    /// The press is over, `why` it did nothing: its record says the rest.
    fn ends(&mut self, why: Option<String>, window: &mut Window, cx: &mut Context<Self>) {
        if let Some(signing) = &mut self.signing {
            (signing.going, signing.said) = (false, why);
        }
        self.follow_signing(window, cx);
        cx.notify();
    }

    /// His press on a key that sends it, signs it or stops it.
    fn sign(&mut self, deed: Deed, window: &mut Window, cx: &mut Context<Self>) {
        let Some(record) = self.record().cloned() else { return };
        if !self.begins() {
            return;
        }
        let (address, body) = record.deed(self.reads.workspace(), deed);
        let asked = self.reads.send::<Went>(address, body);
        cx.spawn_in(window, async move |view, cx| {
            let went = asked.await;
            let _ = view.update_in(cx, |view, window, cx| {
                let language = view.language;
                let why = match &went {
                    Ok(_) if deed == Deed::Stop => return cx.emit(Did::Settled(view.item.id.clone())),
                    // Nothing left: its record says why.
                    Ok(went) if went.state == "to_send" => None,
                    Ok(went) => match went.page() {
                        Some(page) => {
                            cx.emit(Leads::Out(page.to_owned()));
                            None
                        }
                        None if deed == Deed::Send || went.note.as_deref() == Some("send_unknown") => None,
                        None => Some(fill(language.sign_no_page(), &record.service)),
                    },
                    Err(error) if deed == Deed::SignNow && error.status() == Some(409) => Some(fill(language.sign_no_page(), &record.service)),
                    Err(error) => Some(fill(language.not_changed(), error_words(error, false, language))),
                };
                view.ends(why, window, cx);
            });
        })
        .detach();
        cx.notify();
    }

    /// By his own hands: the PDF saved where his downloads go, then the service's page in his browser.
    fn sign_there(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(record) = self.record().cloned() else { return };
        let Some(bytes) = Bytes::of(&record.document.url, &self.here.server()) else { return };
        if !self.begins() {
            return;
        }
        let (asked, here, reads) = (self.reads.ask(bytes), self.here, self.reads.clone());
        cx.spawn_in(window, async move |view, cx| {
            let handed = match asked.await {
                Ok(bytes) => crate::kept::keep(here, record.document.name.clone(), bytes, cx).await,
                Err(error) => Err(error),
            };
            let his = matches!(handed, Ok(Some(_)));
            // Only once he holds the file is it said to be at the service.
            if his && record.unsent() {
                let (address, body) = record.deed(reads.workspace(), Deed::Send);
                let _ = reads.send::<Went>(address, body).await;
            }
            let _ = view.update_in(cx, |view, window, cx| {
                if let Some(page) = record.open_url.as_ref().filter(|page| his && web(page)) {
                    cx.emit(Leads::Out(page.clone()));
                }
                let language = view.language;
                view.ends(handed.err().map(|error| fill(language.sign_no_file(), error_words(&error, false, language))), window, cx);
            });
        })
        .detach();
        cx.notify();
    }

    /// His sign-in at the service: followed under the keys, and the record read again once it gave.
    fn join_service(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(join) = self.record().and_then(|record| record.connect.clone()) else { return };
        let (reads, theme, language) = (self.reads.clone(), self.theme.clone(), self.language);
        let joining = cx.new(|cx| Away::new(Way::Service(join.key), reads, theme, language, cx));
        cx.subscribe_in(&joining, window, |view, _, came: &Came, window, cx| match came {
            Came::Page(page) => cx.emit(Leads::Out(page.clone())),
            Came::SignedOut => cx.emit(Leads::SignedOut),
            Came::Gave => {
                if let Some(signing) = &mut view.signing {
                    signing.joining = None;
                }
                view.follow_signing(window, cx);
                cx.notify();
            }
        })
        .detach();
        if let Some(signing) = &mut self.signing {
            (signing.said, signing.joining) = (None, Some(joining));
        }
        cx.notify();
    }

    /// Its sign-in drawn as the rest is.
    pub(super) fn dress_joining(&self, cx: &mut Context<Self>) {
        if let Some(joining) = self.signing.as_ref().and_then(|signing| signing.joining.clone()) {
            joining.update(cx, |joining, cx| joining.dress(self.theme.clone(), self.language, cx));
        }
    }

    /// He chooses the signed file.
    fn pick_signed(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let picked = Around::pick(cx);
        cx.spawn_in(window, async move |view, cx| {
            let Some(file) = picked.await.into_iter().next() else { return };
            let (name, bytes) = (file.name, file.bytes.await);
            let _ = view.update_in(cx, |view, window, cx| match bytes {
                Ok(pdf) => view.give(pdf, false, window, cx),
                Err(why) => view.ends(Some(why.said(&name, view.language)), window, cx),
            });
        })
        .detach();
    }

    /// The signed file `pdf` given; `anyway`: though the document's words were not found in it.
    fn give(&mut self, pdf: Vec<u8>, anyway: bool, window: &mut Window, cx: &mut Context<Self>) {
        let Some(record) = self.record().cloned() else { return };
        if !self.begins() {
            return;
        }
        let (address, body) = record.given(self.reads.workspace(), pdf.clone(), anyway);
        let asked = self.reads.send::<Signature>(address, body);
        cx.spawn_in(window, async move |view, cx| {
            let given = asked.await;
            let _ = view.update_in(cx, |view, window, cx| {
                let language = view.language;
                let unproven = given.as_ref().err().is_some_and(|error| matches!(error, Error::Refused(refusal) if refusal.code == "another_document"));
                if let Some(signing) = &mut view.signing {
                    signing.unproven = unproven.then_some(pdf);
                }
                if given.is_ok() {
                    // It waits no more in his lists.
                    cx.emit(Leads::Changed);
                }
                view.ends(given.err().map(|error| not_taken(&error, &record.document.name, language)), window, cx);
            });
        })
        .detach();
        cx.notify();
    }

    /// Where it stands and its keys; None: nothing here is signed.
    pub(super) fn signing_bar(&self, cx: &mut Context<Self>) -> Option<Div> {
        let signing = self.signing.as_ref()?;
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let bar = div().w_full().py(size.s8).flex().flex_col().gap(size.s8).bg(colour.page);
        let quiet = |words: String| div().text_color(colour.text).child(words);
        let wrong = signing.said.clone().map(|why| div().text_color(colour.danger).child(why));
        let Some(record) = &signing.record else {
            let waits = signing.said.is_none().then(|| self.turning(16.0, colour.text_weak));
            return Some(bar.children(waits).children(wrong));
        };
        let Some(record) = record else { return Some(bar.child(quiet(language.gone().into()))) };
        let (step, service) = (record.step(), record.service.as_str());
        let going = signing.going;
        let key = |id: &'static str, words: String, strong: bool| self.button(id, words, strong).h(px(36.0)).px(size.s12).when(going, |key| key.opacity(0.5));
        let deed = |id: &'static str, words: &'static str, strong: bool, deed: Deed, cx: &mut Context<Self>| key(id, words.into(), strong).on_press(cx.listener(move |view, _: &ClickEvent, window, cx| view.sign(deed, window, cx)));
        let mut keys: Vec<Stateful<Div>> = Vec::new();
        match step {
            Step::Yours | Step::Opens | Step::Joins => {
                if let Some(join) = &record.connect {
                    keys.push(key("join", fill(language.sign_join(), &join.name), true).on_press(cx.listener(|view, _: &ClickEvent, window, cx| view.join_service(window, cx))));
                }
                let words = if step == Step::Yours { language.sign_there() } else { language.open_site() };
                keys.push(key("there", fill(words, service), step != Step::Joins).on_press(cx.listener(|view, _: &ClickEvent, window, cx| view.sign_there(window, cx))));
            }
            Step::Sends => {
                keys.push(deed("send", language.sign_send(), true, Deed::Send, cx));
                keys.push(deed("first", language.sign_first(), false, Deed::SignFirst, cx));
                keys.push(deed("place-it", language.sign_place(), false, Deed::Place, cx));
            }
            Step::YoursFirst => keys.push(deed("now", language.sign_now(), true, Deed::SignNow, cx)),
            _ => {}
        }
        if step.takes_file() {
            keys.push(key("give", language.sign_give().into(), step == Step::FileMissing).on_press(cx.listener(|view, _: &ClickEvent, window, cx| view.pick_signed(window, cx))));
        }
        if signing.unproven.is_some() {
            keys.push(key("anyway", language.sign_anyway().into(), false).on_press(cx.listener(|view, _: &ClickEvent, window, cx| {
                if let Some(pdf) = view.signing.as_mut().and_then(|signing| signing.unproven.take()) {
                    view.give(pdf, true, window, cx);
                }
            })));
        }
        if matches!(step, Step::Yours | Step::YoursFirst | Step::Others) {
            keys.push(deed("stop", if step == Step::Yours { language.sign_not_needed() } else { language.stop() }, false, Deed::Stop, cx));
        }
        let (title, how) = stands(record, language);
        let title = [title, record.test.then(|| language.sign_test().to_owned()).unwrap_or_default()].into_iter().filter(|part| !part.is_empty()).collect::<Vec<_>>().join(" · ");
        let signers = record.signers.iter().map(|signer| if signer.email.is_empty() { signer.name.clone() } else { format!("{} ({})", signer.name, signer.email) }).collect::<Vec<_>>().join(", ");
        let tint = if step == Step::Signed { colour.success } else { colour.text_strong };
        Some(
            bar.when(!title.is_empty(), |bar| bar.child(div().font_weight(FontWeight::BOLD).text_color(tint).child(title)))
                .when(!signers.is_empty(), |bar| bar.child(quiet(fill(language.sign_who(), signers))))
                .when(!keys.is_empty(), |bar| bar.child(div().flex().flex_wrap().gap(size.s8).children(keys)))
                .children(how.map(quiet))
                .children(signing.joining.clone().filter(|_| step == Step::Joins))
                .children(noted(record, language).map(quiet))
                .children(wrong),
        )
    }
}
