//! The open conversation, as the screen every front shares describes it and does it (`galaius-screen`): the window opens it,
//! and gives it what a window has. What that screen does not have yet is on the window's own page of the same conversation.

use std::rc::Rc;

use galaius_paint::talking::{Gives, Talking};
use galaius_screen::conversation::{Conversation, Facts, Project};
use galaius_ui_core::api::Bytes;
use galaius_ui_core::client::{decode, encode, said_of};
use galaius_ui_core::platform::Pending;
use gpui_kit::*;

use galaius_ui_core::tokens::Theme as Mode;
use crate::reader::File;
use crate::shell::{self, Coming, Shell as _};
use crate::view::{Galaius, Screen};
use crate::words::Language;

pub(crate) struct Talked {
    run: String,
    pub(crate) view: Entity<Talking>,
}

/// The address of `run`'s own page in this window.
fn usual(run: &str, project: Option<&str>) -> String {
    format!("#chat?project={}&run={}", project.map(encode).unwrap_or_default(), encode(run))
}

/// Where a press on an address of the screen leads.
#[derive(Debug, PartialEq, Eq)]
enum Leads {
    /// This conversation on the window's own page.
    Usual,
    Agent(String),
    File(Bytes),
    /// A place this window may draw.
    Place(String),
    /// One it does not: the app's web page.
    Web(String),
}

fn leads(address: &str, run: &str) -> Leads {
    let place = address.trim_start_matches('/');
    if let Some(file) = address.strip_prefix("/v1").filter(|path| path.starts_with('/')) {
        return Leads::File(Bytes::at(file.to_owned()));
    }
    // The lists have a page of their own; the window draws one of them.
    if place.starts_with("y/") {
        return Leads::Place("#chat?project=*&news=1".into());
    }
    if place.starts_with("p/") {
        return Leads::Place("#chat?project=*".into());
    }
    if place.starts_with("b/") {
        return Leads::Web(place.to_owned());
    }
    if said_of(place, "run").as_deref() != Some(run) {
        return Leads::Place(place.to_owned());
    }
    match said_of(place, "agent") {
        Some(agent) => Leads::Agent(agent),
        None => Leads::Usual,
    }
}

async fn read(files: Vec<Coming>) -> Vec<(String, Option<Vec<u8>>)> {
    let mut all = Vec::with_capacity(files.len());
    for file in files {
        all.push((file.name, file.bytes.await.ok()));
    }
    all
}

struct Lent {
    view: WeakEntity<Galaius>,
    run: String,
}

impl Gives for Lent {
    fn goes(&self, address: &str, window: &mut Window, cx: &mut App) {
        let (led, run) = (leads(address, &self.run), self.run.clone());
        let name = decode(address.rsplit('/').next().unwrap_or_default());
        let _ = self.view.update(cx, |view, cx| match led {
            Leads::Usual => {
                view.usual = Some(run);
                cx.notify();
            }
            Leads::Agent(agent) => view.open_agent(agent, String::new(), cx),
            Leads::File(bytes) => view.read_file(File { name, bytes, size: None, at: None, drawn: None }, window, cx),
            Leads::Place(place) => view.go_to(&place, window, cx),
            Leads::Web(place) => view.on_web(&place),
        });
    }

    fn picks(&self, cx: &mut App) -> Pending<Vec<(String, Vec<u8>)>> {
        let picked = shell::Here::pick(cx);
        Box::pin(async move { read(picked.await).await.into_iter().map(|(name, bytes)| (name, bytes.unwrap_or_default())).collect() })
    }

    /// Not his any more, or signed out: the window's own page says which.
    fn gone(&self, _: &mut Window, cx: &mut App) {
        let run = self.run.clone();
        let _ = self.view.update(cx, |view, cx| {
            view.usual = Some(run);
            cx.notify();
        });
    }

    fn hears(&self, cx: &mut App) -> Pending<Option<Vec<u8>>> {
        let sound = self.view.update(cx, |view, cx| view.lends_voice(cx));
        Box::pin(async move { sound.ok()?.recv().await.ok() })
    }

    fn heard(&self, cx: &mut App) {
        let _ = self.view.update(cx, |view, cx| view.ends_voice(cx));
    }

    fn pastes(&self, item: &ClipboardItem, cx: &mut App) -> bool {
        self.view.update(cx, |view, cx| view.paste(item, cx)).unwrap_or(false)
    }
}

impl Galaius {
    /// The open conversation's screen, made the first time it is drawn, and gone with it.
    pub(crate) fn talks(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        // Left, it opens on this screen again.
        self.usual.take_if(|usual| Some(&*usual) != self.state.selected.as_ref());
        let run = self.state.selected.clone().filter(|run| self.state.under.is_none() && self.usual.as_ref() != Some(run));
        let dark = self.theme.mode == Mode::Dark;
        if let Some(talked) = self.talked.as_ref().filter(|talked| Some(&talked.run) == run.as_ref()) {
            talked.view.update(cx, |view, cx| {
                if std::mem::replace(&mut view.dark, dark) != dark {
                    cx.notify();
                }
            });
            return;
        }
        self.talked = None;
        let (Some(run), Some(reads)) = (run, self.reads.clone()) else { return };
        let open = self.state.page().cloned();
        let project = self.its_project(open.as_ref(), cx).map(|project| Project { id: project.id, name: project.name });
        let facts = Facts {
            today: format!("/{}", usual(&run, project.as_ref().map(|project| project.id.as_str()))),
            workspace: reads.workspace().to_owned(),
            address: run.clone(),
            run: run.clone(),
            english: self.language != Language::French,
            clock: chrono::Local::now().offset().local_minus_utc() / 60,
            title: open.as_ref().map(|open| open.title.clone()).unwrap_or_default(),
            project,
            read_only: open.as_ref().is_some_and(|open| open.read_only),
            pc: open.as_ref().and_then(|open| open.machine_name.clone()).unwrap_or_default(),
            pc_off: open.as_ref().is_some_and(|open| open.pc_off),
            ..Facts::default()
        };
        let gives = Rc::new(Lent { view: cx.weak_entity(), run: run.clone() });
        let (here, client) = (self.here, reads.client());
        let view = cx.new(|cx| Talking::new(Conversation { facts, ..Conversation::default() }, here, Some(client), gives, dark, window, cx));
        self.talked = Some(Talked { run, view });
    }

    /// The screen drawn now in the conversation's place.
    pub(crate) fn talking(&self) -> Option<&Entity<Talking>> {
        self.talked.as_ref().filter(|_| self.read.is_none() && self.screen == Screen::Chat).map(|talked| &talked.view)
    }

    /// `files`, for the message he writes there.
    pub(crate) fn hands(&self, files: Vec<Coming>, cx: &mut Context<Self>) {
        let Some(view) = self.talking().cloned() else { return };
        cx.spawn(async move |_, cx| {
            let files = read(files).await;
            view.update(cx, |view, _| view.adds(files));
        })
        .detach();
    }
}

#[cfg(test)]
mod tests {
    use galaius_ui_core::api::Bytes;

    use super::{leads, usual, Leads};

    #[test]
    fn no_press_on_the_screen_leads_back_to_where_he_is() {
        let run = "session:a b";
        let today = format!("/{}", usual(run, Some("p")));
        assert_eq!(leads(&today, run), Leads::Usual);
        assert_eq!(leads(&format!("{today}&agent=x"), run), Leads::Agent("x".into()));
        assert_eq!((leads("/b/p?c=x", run), leads("/y/all?c=x", run), leads("/p/all", run)), (Leads::Web("b/p?c=x".into()), Leads::Place("#chat?project=*&news=1".into()), Leads::Place("#chat?project=*".into())));
        assert_eq!(leads("/#chat?project=*", run), Leads::Place("#chat?project=*".into()));
        assert_eq!(leads("/v1/files/a.pdf", run), Leads::File(Bytes::at("/files/a.pdf".into())));
    }
}
