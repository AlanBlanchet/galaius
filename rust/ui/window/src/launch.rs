//! What he starts and what he stops: a new conversation in one of his projects, and the run of an open one.

use galaius_ui_core::api;
use galaius_ui_core::reads::NoStart;
use galaius_ui_core::state::Effect;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::board::Tone;
use crate::view::{error_words, Galaius};
use crate::words::{fill, Words as _};

/// Where the conversation he is starting stands.
#[derive(Debug, Clone, PartialEq)]
pub enum Launch {
    /// On its way; what the server says is happening meanwhile.
    Going(Option<String>),
    Refused(String),
}

/// How a start ended.
pub enum Started {
    Runs(String),
    /// Kept by its server, which sends it by itself: said in its words.
    Kept(String),
    Refused(Option<String>),
}

impl Galaius {
    /// His words sent to a computer: a new conversation opens once its agent has started, the open one once it moved there.
    pub fn start(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let text = self.composer.read(cx).value().trim().to_owned();
        let open = self.state.selected_conversation().cloned();
        let (Some(reads), Some(project)) = (self.reads.clone(), self.its_project(open.as_ref(), cx)) else { return };
        if (text.is_empty() && self.attached.is_empty()) || matches!(self.launch, Some(Launch::Going(_))) || !self.files_ready() {
            return;
        }
        let files = self.files_sent();
        self.launch = Some(Launch::Going(None));
        let from = self.writes_at();
        let launch = api::Launch { workspace: reads.workspace().to_owned(), project: project.id.clone(), text: text.clone(), files, request: self.request_for(&text), machine: self.beside.aboard.picked.clone(), moves: open.map(|open| open.open_as().to_owned()), ..api::Launch::default() };
        cx.spawn_in(window, async move |view, cx| {
            let (told, mut teller) = (view.clone(), cx.clone());
            let teller = std::cell::RefCell::new(&mut teller);
            let tell = |said: Option<String>| {
                let shown = told.update(*teller.borrow_mut(), |view, cx| {
                    view.launch = Some(Launch::Going(said));
                    cx.notify();
                });
                shown.is_ok()
            };
            let started = reads.start(launch, tell).await;
            let _ = view.update_in(cx, |view, window, cx| {
                let started = match started {
                    Ok(run) => Started::Runs(run),
                    Err(NoStart::Said(why)) => Started::Refused(why),
                    Err(NoStart::Failed(error)) => Started::Refused(Some(error_words(&error, false, view.language))),
                };
                view.started(started, &from, text, window, cx);
            });
        })
        .detach();
        cx.notify();
    }

    /// What his start came to: its conversation open, or his words back in the box with why.
    pub(crate) fn started(&mut self, started: Started, from: &str, text: String, window: &mut Window, cx: &mut Context<Self>) {
        self.launch = None;
        if let Started::Refused(why) = started {
            self.launch = Some(Launch::Refused(why.unwrap_or_else(|| self.language.not_started().to_owned())));
            return cx.notify();
        }
        self.request = None;
        self.beside.aboard.picked = None;
        let here = self.writes_at() == from;
        self.write_in(from, String::new(), window, cx);
        if here {
            self.attached.clear();
        }
        match started {
            Started::Runs(run) if here && !self.state.selected_conversation().is_some_and(|open| open.is(&run)) => {
                let opened = self.state.visit(run, text.lines().next().unwrap_or_default().to_owned());
                self.receive(opened, cx);
            }
            Started::Kept(said) => self.said = Some((Tone::Quiet, said)),
            _ => {}
        }
        self.run(Effect::List { follow: None }, cx);
        cx.notify();
    }

    /// The pane where a conversation starts.
    pub fn starting(&mut self, project: &str, cx: &mut Context<Self>) -> AnyElement {
        let width = f32::from(self.pane_width);
        self.shown_room(width);
        let (size, colour) = (self.theme.size, self.theme.colour);
        let (said, tint) = match &self.launch {
            Some(Launch::Going(said)) => (Some(said.clone().unwrap_or_else(|| self.language.starting().to_owned())), colour.text_weak),
            Some(Launch::Refused(why)) => (Some(why.clone()), colour.danger),
            None => (None, colour.text_weak),
        };
        div()
            .flex_1()
            .min_w_0()
            .h_full()
            .flex()
            .flex_col()
            .child(
                div().flex_1().flex().flex_col().items_center().justify_center().gap(size.s12).px(size.s24)
                    .child(img(self.mark.clone()).size(size.mark_large))
                    .child(div().font_family(self.theme.heading_font.clone()).text_size(size.heading).line_height(size.heading_line).text_color(colour.text_strong).child(fill(self.language.start_in(), project)))
                    .children(said.map(|said| div().max_w(px(560.0)).text_center().text_color(tint).child(said))),
            )
            .child(self.composer_bar(cx))
            .into_any_element()
    }

    /// The open conversation's agent told to stop.
    pub fn stop(&mut self, cx: &mut Context<Self>) {
        let (Some(reads), Some(run), Some(channel)) = (self.reads.clone(), self.state.selected.clone(), self.state.channel.clone()) else { return };
        if self.stopping.replace(run.clone()).is_some_and(|stopping| stopping == run) {
            return;
        }
        let stopped = reads.ask(api::Stop { workspace: reads.workspace().to_owned(), channel, run });
        cx.spawn(async move |view, cx| {
            let stopped = stopped.await;
            let _ = view.update(cx, |view, cx| {
                view.stopping = None;
                if let Err(error) = stopped {
                    view.said = Some((Tone::Bad, fill(view.language.not_stopped(), error_words(&error, false, view.language))));
                }
                view.run(Effect::List { follow: None }, cx);
                cx.notify();
            });
        })
        .detach();
        cx.notify();
    }
}
