//! What he starts and what he stops: a new conversation in one of his projects, and the run of an open one.

use galaius_ui_core::api;
use galaius_ui_core::client;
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

impl Galaius {
    /// His first words sent: the conversation opens once its agent has started.
    pub fn start(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let text = self.composer.read(cx).value().trim().to_owned();
        let (Some(reads), Some(project)) = (self.reads.clone(), self.state.project.clone()) else { return };
        if (text.is_empty() && self.attached.is_empty()) || matches!(self.launch, Some(Launch::Going(_))) || !self.files_ready() {
            return;
        }
        let files = self.files_sent();
        self.launch = Some(Launch::Going(None));
        let launch = api::Launch { workspace: reads.workspace().to_owned(), project: project.id, text: text.clone(), files, machine: self.run_on.as_ref().map(|pc| pc.id.clone()), request: client::uuid(), ..api::Launch::default() };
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
                match started {
                    Ok(run) => {
                        (view.launch, view.run_on) = (None, None);
                        view.composer.update(cx, |composer, cx| composer.set_value("", window, cx));
                        view.attached.clear();
                        let opened = view.state.visit(run, text.lines().next().unwrap_or_default().to_owned());
                        view.receive(opened, cx);
                        view.run(Effect::List { follow: None }, cx);
                    }
                    Err(why) => {
                        let why = match why {
                            NoStart::Said(said) => said.unwrap_or_else(|| view.language.not_started().to_owned()),
                            NoStart::Failed(error) => error_words(&error, false, view.language),
                        };
                        view.launch = Some(Launch::Refused(why));
                    }
                }
                cx.notify();
            });
        })
        .detach();
        cx.notify();
    }

    /// The pane where a conversation starts.
    pub fn starting(&mut self, project: &str, window: &mut Window, cx: &mut Context<Self>) -> AnyElement {
        let width = f32::from(self.pane_width);
        self.shown_room(width, window);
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
