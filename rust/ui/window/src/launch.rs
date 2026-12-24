//! What he starts and what he stops: a new conversation in one of his projects, and the run of an open one.

use std::time::Duration;

use galaius_ui_core::api::{self, Launched};
use galaius_ui_core::client::{self, Error};
use galaius_ui_core::platform::Clock as _;
use galaius_ui_core::state::{Effect, Lane};
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::board::Tone;
use crate::view::{error_words, Galaius, Screen, Timer};
use crate::words::{fill, Words as _};

/// How often a start its server holds (its project being put on a computer, that computer away) is asked about.
const HELD_AGAIN: Duration = Duration::from_secs(2);

/// Where the conversation he is starting stands.
#[derive(Debug, Clone, PartialEq)]
pub enum Launch {
    /// On its way; what the server says is happening meanwhile.
    Going(Option<String>),
    Refused(String),
}

impl Galaius {
    /// A new conversation: its box in the pane, in the project his list shows; without one, his projects to choose from.
    pub fn begin(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.launch = None;
        if self.state.project.is_none() {
            return self.show(Screen::Projects, cx);
        }
        self.state.leave();
        self.lanes.remove(&Lane::Follow);
        self.closed();
        self.composer.update(cx, |composer, cx| composer.focus(window, cx));
        cx.notify();
    }

    /// His first words sent: the conversation opens once its agent has started.
    pub fn start(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let text = self.composer.read(cx).value().trim().to_owned();
        let (Some(reads), Some(project)) = (self.reads.clone(), self.state.project.clone()) else { return };
        if (text.is_empty() && self.attached.is_empty()) || matches!(self.launch, Some(Launch::Going(_))) || !self.files_ready() {
            return;
        }
        let files = self.files_sent();
        self.launch = Some(Launch::Going(None));
        let (workspace, timer) = (reads.workspace().to_owned(), Timer(cx.background_executor().clone()));
        let asked = reads.ask(api::Launch { workspace: workspace.clone(), project: project.id.clone(), text: text.clone(), files, request: client::uuid() });
        cx.spawn_in(window, async move |view, cx| {
            let mut answer = asked.await;
            // Held by the server: followed until its run is there, or it says why it will not be.
            let started = loop {
                match answer {
                    Ok(Launched { run_id: Some(run), .. }) => break Ok(run),
                    Ok(Launched { launch_id: Some(launch), state, said, .. }) if !Launched::over(&state) => {
                        let told = view.update(cx, |view, cx| {
                            view.launch = Some(Launch::Going(said));
                            cx.notify();
                        });
                        if told.is_err() {
                            return;
                        }
                        timer.rest(HELD_AGAIN).await;
                        let held = reads.ask(api::HeldLaunch { workspace: workspace.clone(), project: project.id.clone(), launch: launch.clone() }).await;
                        // A read that did not come is asked again: the start goes on without it.
                        answer = match held {
                            Err(Error::Network(_)) => Ok(Launched { run_id: None, launch_id: Some(launch), state, said: None }),
                            other => other,
                        };
                    }
                    Ok(Launched { said, .. }) => break Err(said),
                    Err(error) => match view.read_with(cx, |view, _| error_words(&error, false, view.language)) {
                        Ok(words) => break Err(Some(words)),
                        Err(_) => return,
                    },
                }
            };
            let _ = view.update_in(cx, |view, window, cx| {
                match started {
                    Ok(run) => {
                        view.launch = None;
                        view.composer.update(cx, |composer, cx| composer.set_value("", window, cx));
                        view.attached.clear();
                        let opened = view.state.visit(run, text.lines().next().unwrap_or_default().to_owned());
                        view.receive(opened, cx);
                        view.run(Effect::List { follow: None }, cx);
                    }
                    Err(why) => {
                        let why = why.unwrap_or_else(|| view.language.not_started().to_owned());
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
            .on_drop(cx.listener(|view, dropped: &ExternalPaths, _, cx| view.drop_files(dropped, cx)))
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
