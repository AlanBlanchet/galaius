//! The window opened by the installed app (`galaius_ui_core::host`): it goes where the app asks, says where he is, and
//! hands back what these screens do not have.

use std::time::Duration;

use galaius_ui_core::host::{self, App as Opener, Asked, Said};
use gpui_kit::*;

use crate::view::{Galaius, Screen};

/// How often a place asked before he is signed in is looked at again.
const SIGNED_LOOK: Duration = Duration::from_millis(50);

impl Galaius {
    /// From the window's first moment to its last, when the app opened it; nothing for a window that stands alone.
    pub(crate) fn attend(&self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(app) = host::app() else { return };
        // The second frame begins once the first is drawn.
        window.on_next_frame(move |window, _| window.on_next_frame(move |_, _| app.say(&Said::Drawn)));
        cx.observe_window_activation(window, move |_, window, _| app.say(&Said::Front { front: window.is_window_active() })).detach();
        crate::shell::stand::say(app, window, cx);
        let mut place = None;
        cx.observe(&cx.entity(), move |view, _, cx| {
            let now = view.place(cx);
            if now != place {
                place.clone_from(&now);
                now.into_iter().for_each(|place| app.say(&Said::At { place }));
            }
        })
        .detach();
        let (asked, asks) = async_channel::unbounded();
        app.attend(move |open| drop(asked.try_send(open)));
        cx.spawn_in(window, async move |view, cx| {
            while let Ok(Some(open)) = asks.recv().await {
                let _ = cx.update(|window, _| window.activate_window());
                let _ = view.update(cx, |view, cx| view.comes_back(cx));
                let Asked::Open { place: Some(place) } = open else { continue };
                // Which workspace is his is known once he is signed in.
                while view.read_with(cx, |view, _| view.reads.is_none()).unwrap_or(false) {
                    cx.background_executor().timer(SIGNED_LOOK).await;
                }
                let _ = view.update_in(cx, |view, window, cx| view.open_place(app, place, window, cx));
            }
            // The app is gone: so is its window.
            let _ = cx.update(|_, cx| cx.quit());
        })
        .detach();
    }

    /// The place he is on, as the platform names it.
    fn place(&self, cx: &App) -> Option<String> {
        match self.screen {
            Screen::Home | Screen::Chat => match (&self.state.selected, &self.state.project) {
                (Some(run), _) => Some(format!("chat?run={run}")),
                (None, Some(project)) if self.in_project => Some(format!("chat?project={}", project.id)),
                _ => Some("chat".into()),
            },
            Screen::Connectors => Some("connectors".into()),
            Screen::Sheet(at) => self.rooms.get(&at).map(|room| room.address(cx).trim_start_matches('#').to_owned()),
        }
    }

    fn open_place(&mut self, app: &Opener, place: String, window: &mut Window, cx: &mut Context<Self>) {
        if !host::within(&place, self.state.workspace.as_deref()) || !self.reach(&format!("#{place}"), window, cx) {
            app.say(&Said::Elsewhere { place });
        }
    }
}
