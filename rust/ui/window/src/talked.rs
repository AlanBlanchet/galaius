//! The open conversation and the lists of its project, as the screens every front shares describe them and do them
//! (`galaius-screen`): the window opens them, and gives them what a window has. What those screens do not have yet is on the
//! window's own page of the same place.

use std::rc::Rc;

use galaius_paint::talking::{Gives, Talking};
use galaius_paint::visiting::Visiting;
use galaius_screen::conversation::{Conversation, Facts, Project};
use galaius_screen::places::{List, Places, Spot};
use galaius_ui_core::api::Bytes;
use galaius_ui_core::client::{decode, encode, said_of};
use galaius_ui_core::platform::Pending;
use gpui_kit::*;

use galaius_ui_core::tokens::Theme as Mode;
use crate::board::Press;
use crate::reader::File;
use crate::shell::{self, Coming, Shell as _};
use crate::view::{Galaius, Screen};
use crate::words::Language;

pub(crate) struct Talked {
    run: String,
    pub(crate) view: Entity<Talking>,
}

/// A list of his open in the conversation's place.
pub(crate) struct Visited {
    /// The conversation it stands over: he opens another, it is gone.
    over: Option<String>,
    pub(crate) view: Entity<Visiting>,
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
    /// A conversation by its own address, and what that says stands over it.
    Talk(String, String),
    /// A list of his, drawn as the screen every front shares.
    List(String),
    /// A place this window may draw.
    Place(String),
    /// One it does not: the app's web page.
    Web(String),
}

/// `run`: the conversation the press was made on (None: a list).
fn leads(address: &str, run: Option<&str>) -> Leads {
    let place = address.trim_start_matches('/');
    if let Some(file) = address.strip_prefix("/v1").filter(|path| path.starts_with('/')) {
        return Leads::File(Bytes::at(file.to_owned()));
    }
    if Spot::named(place).is_some() {
        return Leads::List(place.to_owned());
    }
    if let Some(talk) = place.strip_prefix("c/") {
        let (id, over) = talk.split_once('?').unwrap_or((talk, ""));
        return Leads::Talk(decode(id), over.to_owned());
    }
    // A project's board on the page this window has none of.
    if said_of(place, "board").is_some() {
        return Leads::Web(place.to_owned());
    }
    if run.is_none() || said_of(place, "run").as_deref() != run {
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
        let (led, run) = (leads(address, Some(&self.run)), self.run.clone());
        let _ = self.view.update(cx, |view, cx| view.led(led, Some(run), address, window, cx));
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

/// What the window lends a list of his.
struct Listed {
    view: WeakEntity<Galaius>,
}

impl Gives for Listed {
    fn goes(&self, address: &str, window: &mut Window, cx: &mut App) {
        let led = leads(address, None);
        let _ = self.view.update(cx, |view, cx| view.led(led, None, address, window, cx));
    }

    /// A list takes no file.
    fn picks(&self, _: &mut App) -> Pending<Vec<(String, Vec<u8>)>> {
        Box::pin(std::future::ready(Vec::new()))
    }

    /// Not his any more, or signed out: the window's own page says which.
    fn gone(&self, _: &mut Window, cx: &mut App) {
        let _ = self.view.update(cx, |view, cx| {
            view.visited = None;
            cx.notify();
        });
    }
}

impl Galaius {
    /// Where a press on one of these screens led: `run` is the conversation it was made on, `address` what was pressed.
    fn led(&mut self, led: Leads, run: Option<String>, address: &str, window: &mut Window, cx: &mut Context<Self>) {
        match led {
            Leads::Usual => {
                self.usual = run;
                cx.notify();
            }
            Leads::Agent(agent) => self.open_agent(agent, String::new(), cx),
            Leads::File(bytes) => {
                let name = decode(address.rsplit('/').next().unwrap_or_default());
                self.read_file(File { name, bytes, size: None, at: None, drawn: None }, window, cx);
            }
            Leads::Talk(to, over) => {
                self.visited = None;
                if self.state.selected.as_ref() != Some(&to) {
                    return self.lead(Press::Conversation(to), String::new(), window, cx);
                }
                // The one under the list: it is there as he left it, with what the address says over it.
                if let Some(view) = self.talking().filter(|_| !over.is_empty()) {
                    view.update(cx, |view, _| view.stands(&over));
                }
                cx.notify();
            }
            Leads::List(place) => self.visits(&place, window, cx),
            Leads::Place(place) => {
                self.visited = None;
                self.go_to(&place, window, cx);
            }
            Leads::Web(place) => self.on_web(&place),
        }
    }

    /// The list at `place` in the conversation's place, until he goes elsewhere.
    fn visits(&mut self, place: &str, window: &mut Window, cx: &mut Context<Self>) {
        let (Some((list, project, from)), Some(reads)) = (Spot::named(place), self.reads.clone()) else { return };
        let project = project.map(|id| Project { name: self.project(&id, cx).map(|project| project.name).unwrap_or_default(), id });
        let of = project.as_ref().map_or_else(|| "*".to_owned(), |project| encode(&project.id));
        let today = format!("/#chat?project={of}{}", match list { List::Board => "&board=1", List::Waits => "&news=1", List::Projects => "" });
        let spot = Spot {
            list,
            today,
            workspace: reads.workspace().to_owned(),
            project,
            from,
            english: self.language != Language::French,
            clock: chrono::Local::now().offset().local_minus_utc() / 60,
            held: true,
            ..Spot::default()
        };
        let gives = Rc::new(Listed { view: cx.weak_entity() });
        let (here, client, dark) = (self.here, reads.client(), self.theme.mode == Mode::Dark);
        let view = cx.new(|cx| Visiting::new(Places { spot, ..Places::default() }, here, Some(client), gives, dark, window, cx));
        self.visited = Some(Visited { over: self.state.selected.clone(), view });
        cx.notify();
    }

    /// The list drawn now in the conversation's place.
    pub(crate) fn visiting(&self) -> Option<&Entity<Visiting>> {
        self.visited.as_ref().filter(|_| self.read.is_none() && self.screen == Screen::Chat).map(|visited| &visited.view)
    }

    /// The open conversation's screen, made the first time it is drawn, and gone with it.
    pub(crate) fn talks(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        // Left, it opens on this screen again.
        self.usual.take_if(|usual| Some(&*usual) != self.state.selected.as_ref());
        let run = self.state.selected.clone().filter(|run| self.state.under.is_none() && self.usual.as_ref() != Some(run));
        let dark = self.theme.mode == Mode::Dark;
        self.visited.take_if(|visited| visited.over != self.state.selected);
        if let Some(visited) = &self.visited {
            visited.view.update(cx, |view, cx| {
                if std::mem::replace(&mut view.dark, dark) != dark {
                    cx.notify();
                }
            });
        }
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
        self.talked.as_ref().filter(|_| self.read.is_none() && self.screen == Screen::Chat && self.visited.is_none()).map(|talked| &talked.view)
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
        let run = Some("session:a b");
        let today = format!("/{}", usual("session:a b", Some("p")));
        assert_eq!(leads(&today, run), Leads::Usual);
        assert_eq!(leads(&format!("{today}&agent=x"), run), Leads::Agent("x".into()));
        assert_eq!(leads("/#chat?project=*", run), Leads::Place("#chat?project=*".into()));
        assert_eq!(leads("/v1/files/a.pdf", run), Leads::File(Bytes::at("/files/a.pdf".into())));
        // From a conversation as from a list: his lists are drawn here, a conversation opens by its own address.
        for run in [run, None] {
            assert_eq!((leads("/b/p?c=x", run), leads("/y/all?c=x", run), leads("/p/all", run)), (Leads::List("b/p?c=x".into()), Leads::List("y/all?c=x".into()), Leads::List("p/all".into())));
            assert_eq!((leads("/c/session%3Aa%20b?agents=1", run), leads("/c/r", run)), (Leads::Talk("session:a b".into(), "agents=1".into()), Leads::Talk("r".into(), String::new())));
            assert_eq!(leads("/#chat?project=p&board=1", run), Leads::Web("#chat?project=p&board=1".into()));
        }
        // A list is no conversation: its own page of today is a place as any other.
        assert_eq!((leads(&today, None), leads("/#chat?project=p&files=", None)), (Leads::Place(today[1..].to_owned()), Leads::Place("#chat?project=p&files=".into())));
    }
}
