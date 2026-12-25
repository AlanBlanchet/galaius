//! The computer his next message goes to: the one his conversation is on, another he picks (the conversation moves there), or
//! the best one for a new conversation. A conversation held in his editor goes on in a copy there, once its computer allows it.

use galaius_ui_core::api::{Continue, Conversation, Crew, Placed, Placement, Placements};
use galaius_ui_core::client;
use galaius_ui_core::pcs::AgentSettings;
use gpui_kit::assets::IconName;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::about::Card;
use crate::kit::Drawn;
use crate::launch::{Launch, Started};
use crate::tour::Spot;
use crate::view::{error_words, Galaius, Words, EDITOR};
use crate::words::{fill, Language, Words as _};

/// Where his computers are looked after.
const COMPUTERS: &str = "#data";

#[derive(Default)]
pub struct Aboard {
    places: Vec<Placement>,
    /// The one he picked for his next message.
    pub(crate) picked: Option<String>,
    /// Whether the conversation's computer lets it go on from here; None until read.
    allows: Option<bool>,
    /// What a message to it costs, in the server's words.
    cost: Option<String>,
}

/// The editor's session in a conversation's id: `session:<id>`, or one of its waves `session:<id>@<when>`.
pub(crate) fn session(run: &str) -> Option<&str> {
    run.strip_prefix(EDITOR).map(|own| own.split('@').next().unwrap_or(own))
}

fn stands(state: Placed, online: bool, language: Language) -> &'static str {
    match state {
        _ if !online => language.place_off(),
        Placed::Ready => language.place_ready(),
        Placed::Outdated => language.place_old(),
        Placed::NoFolder => language.place_without(),
        Placed::AgentsOff => language.place_no_agents(),
        Placed::NoPrograms => language.place_no_program(),
        Placed::SignedOut => language.place_signed_out(),
        Placed::Offline | Placed::Other => language.place_off(),
    }
}

impl Galaius {
    /// The computers his next message can go to, what the open conversation's allows, and what a message costs.
    pub(crate) fn read_aboard(&mut self, cx: &mut Context<Self>) {
        self.read_voice(cx);
        let Some(reads) = self.reads.clone() else { return };
        let open = self.state.selected_conversation().cloned();
        let workspace = reads.workspace().to_owned();
        let project = self.its_project(open.as_ref(), cx);
        let places = project.map(|project| reads.ask(Placements { workspace: workspace.clone(), project: project.id }));
        let machine = open.as_ref().and_then(|open| open.host_id.clone().or(open.machine_id.clone()));
        let settings = open.as_ref().filter(|open| session(open.open_as()).is_some()).and(machine).map(|machine| reads.get::<AgentSettings>(&["machines", &machine, "agent-settings"], ""));
        let crew = open.as_ref().map(|open| reads.ask(Crew { workspace, run: open.open_as().to_owned() }));
        self.beside.reads_aboard = Some(cx.spawn(async move |view, cx| {
            if let Some(places) = places {
                if let Ok(places) = places.await {
                    let _ = view.update(cx, |view, cx| {
                        view.beside.aboard.places = places;
                        cx.notify();
                    });
                }
            }
            if let Some(settings) = settings {
                if let Ok(settings) = settings.await {
                    let _ = view.update(cx, |view, cx| {
                        view.beside.aboard.allows = settings.state.map(|state| state.settings.continue_conversations);
                        cx.notify();
                    });
                }
            }
            let (Some(crew), Some(open)) = (crew, open) else { return };
            if let Ok(crew) = crew.await {
                let uses = crew.into_iter().find(|agent| open.is(&agent.run_id)).and_then(|agent| agent.uses);
                let _ = view.update(cx, |view, cx| {
                    view.beside.aboard.cost = uses.and_then(|uses| cost_words(&uses.charge, if view.language == Language::French { &uses.charge_words_fr } else { &uses.charge_words }, view.language));
                    cx.notify();
                });
            }
        }));
    }

    /// The open conversation, when its next message goes on in a copy of it.
    fn copied(&self) -> Option<&Conversation> {
        self.state.selected_conversation().filter(|open| session(open.open_as()).is_some() && self.beside.aboard.picked.is_none())
    }

    /// Whether his press first lets its computer go on with it.
    pub(crate) fn allows_first(&self) -> bool {
        self.copied().is_some() && self.beside.aboard.allows == Some(false)
    }

    pub(crate) fn moves_to(&self) -> Option<&Placement> {
        let aboard = &self.beside.aboard;
        aboard.places.iter().find(|place| Some(&place.machine_id) == aboard.picked.as_ref())
    }

    /// What his press does that its name does not say, under the box.
    pub(crate) fn press_words(&self) -> Option<String> {
        let language = self.language;
        if self.allows_first() {
            return Some(fill(language.allow_means(), language.allow_and_send()));
        }
        let (to, open) = (self.moves_to()?, self.state.selected_conversation()?);
        let from = open.machine_name.as_deref().unwrap_or_default();
        Some(if self.open_at_work() { fill(&fill(language.moves_after(), from), &to.name) } else { fill(language.moves_there(), &to.name) })
    }

    /// Where his message goes on, and what it costs: a mark each, its sentence on hover.
    pub(crate) fn sending_marks(&self) -> Vec<AnyElement> {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let copy = self.copied().filter(|_| !self.allows_first()).and_then(|open| open.machine_name.as_ref()).map(|name| fill(language.goes_on_in_copy(), name));
        let marks = [(IconName::Copy, copy), (IconName::Landmark, self.beside.aboard.cost.clone())];
        let marks = marks.into_iter().enumerate().filter_map(|(at, (icon, words))| {
            let words = words?;
            Some(div().id(("sending", at)).flex_none().size(size.s32).flex().items_center().justify_center().child(self.icon(icon, 16.0, colour.text)).tooltip(move |_, cx| cx.new(|_| Words(words.clone(), px(0.0))).into()).into_any_element())
        });
        marks.collect()
    }

    /// The computer his next message goes to and whether it is connected; pressed, the others.
    pub(crate) fn computer_key(&self, cx: &mut Context<Self>) -> Option<AnyElement> {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let open = self.state.selected_conversation();
        let aboard = &self.beside.aboard;
        let own = open.and_then(|open| {
            let machine = open.host_id.as_deref().or(open.machine_id.as_deref());
            let on = self.machines.read(cx).rows().iter().find(|row| machine == Some(&row.id)).map(|row| row.connected());
            Some((open.machine_name.clone()?, on.or(aboard.places.iter().find(|place| machine == Some(&place.machine_id)).map(|place| place.online)).unwrap_or(false), machine.map(str::to_owned)))
        });
        // A new conversation: the best one, chosen for him.
        let best = aboard.places.iter().find(|place| place.best);
        let auto_name = |best: Option<&Placement>| best.map_or_else(|| language.auto().to_owned(), |best| format!("{} · {}", language.auto(), best.name));
        let (name, on, auto) = match (self.moves_to(), &own) {
            (Some(picked), _) => (picked.name.clone(), picked.online, false),
            (None, Some((name, on, _))) => (name.clone(), *on, false),
            (None, None) if open.is_none() && !aboard.places.is_empty() => (auto_name(best), best.is_some(), true),
            _ => return None,
        };
        let others: Vec<&Placement> = aboard.places.iter().filter(|place| own.as_ref().is_none_or(|(_, _, machine)| machine.as_ref() != Some(&place.machine_id))).collect();
        // One held in his editor goes on where it is.
        let chooses = !others.is_empty() && open.is_none_or(|open| session(open.open_as()).is_none());
        let words = if on { fill(language.connected_there(), &name) } else { fill(language.away_there(), &name) };
        let mark = |icon: IconName, on: bool| {
            let dot = div().absolute().bottom(px(-1.0)).right(px(-2.0)).size(px(8.0)).rounded_full().border_1().border_color(colour.panel).bg(if on { colour.success } else { colour.text_weak });
            div().relative().flex_none().child(self.icon(icon, 16.0, colour.text)).child(dot)
        };
        let open_card = self.beside.card == Some(Card::Computer);
        let list = (chooses && open_card).then(|| {
            let row = |id: usize, face: AnyElement, name: String, said: Option<String>, lit: bool, picked: Option<String>| {
                div()
                    .id(("aboard", id))
                    .w_full()
                    .min_h(px(40.0))
                    .px(size.s8)
                    .py(size.s4)
                    .flex()
                    .items_center()
                    .gap(size.s8)
                    .rounded(size.radius_control)
                    .cursor_pointer()
                    .hover(move |style| style.bg(colour.hover))
                    .child(face)
                    .child(div().flex_1().min_w_0().truncate().text_color(colour.text_strong).child(name))
                    .children(said.map(|said| div().flex_none().text_size(size.small).text_color(colour.text).child(said)))
                    .child(div().flex_none().size(px(16.0)).when(lit, |mark| mark.child(self.icon(IconName::Check, 16.0, colour.primary_text))))
                    .on_click(cx.listener(move |view, _: &ClickEvent, _, cx| {
                        cx.stop_propagation();
                        view.beside.aboard.picked = picked.clone();
                        view.beside.card = None;
                        cx.notify();
                    }))
            };
            let head = match &own {
                Some((name, on, _)) => (mark(IconName::Cpu, *on).into_any_element(), name.clone()),
                None => (self.icon(IconName::Sparkles, 16.0, colour.text).into_any_element(), auto_name(best)),
            };
            let picked = aboard.picked.as_ref();
            let first = row(0, head.0, head.1, own.is_some().then(|| language.where_it_is().to_owned()), picked.is_none(), None);
            let rows = others.iter().enumerate().map(|(at, place)| {
                let reason = place.reason.clone();
                row(at + 1, mark(IconName::Cpu, place.online).into_any_element(), place.name.clone(), Some(stands(place.state, place.online, language).to_owned()), picked == Some(&place.machine_id), Some(place.machine_id.clone()))
                    .when(!reason.is_empty(), |row| row.tooltip(move |_, cx| cx.new(|_| Words(reason.clone(), px(0.0))).into()))
            });
            let list = div().id("aboard-list").max_h(px(320.0)).overflow_y_scroll().flex().flex_col().child(first).children(rows.collect::<Vec<_>>());
            let manage = self.link("computers", language.manage_computers()).on_click(cx.listener(|view, _: &ClickEvent, window, cx| {
                view.beside.card = None;
                view.go_to(COMPUTERS, window, cx);
            }));
            let title = if own.is_some() { language.which_moves() } else { language.which_runs() };
            div().flex().flex_col().gap(size.s8).child(div().font_weight(FontWeight::BOLD).text_color(colour.text_strong).child(title)).child(list).child(div().flex().child(manage))
        });
        // A phone has one key for where it runs and on what.
        let model = if self.phone { open.and_then(|open| self.runs_on_words(open)).map(|(name, _)| name) } else { None };
        let opens = chooses || model.is_some();
        let card = (opens && open_card).then(|| {
            let model = if self.phone { self.model_card(cx) } else { None };
            let card = div().w(px(340.0)).text_size(size.body).flex().flex_col().gap(size.s16).children(list).children(model);
            div().absolute().left_0().bottom(px(36.0)).child(deferred(self.over(card, cx)).with_priority(2))
        });
        if self.phone && open.is_some() {
            let dot = div().flex_none().size(px(8.0)).rounded_full().bg(if on { colour.success } else { colour.text_weak });
            let words = div().flex_1().min_w_0().flex().whitespace_nowrap().overflow_hidden().child(div().font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(name)).children(model.map(|model| format!("\u{a0}· {model}")));
            let key = div().id("computer").relative().flex_1().min_w_0().h(px(44.0)).flex().items_center().gap(size.s4).text_color(colour.text).child(dot).child(words);
            return Some(key.when(opens, |key| key.child(self.icon(IconName::ChevronRight, 20.0, colour.text)).cursor_pointer().on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.toggle(Card::Computer, cx)))).children(card).into_any_element());
        }
        let key = div()
            .id("computer")
            .relative()
            .child(self.spots.at(Spot::Computer))
            .min_w_0()
            .h(size.s32)
            .px(size.s12)
            .flex()
            .items_center()
            .gap(size.s4)
            .rounded_full()
            .border_1()
            .border_color(if self.moves_to().is_some() { colour.primary_border } else { colour.border_strong })
            .text_color(colour.text_strong)
            .child(if auto { self.icon(IconName::Sparkles, 16.0, colour.text).into_any_element() } else { mark(IconName::Cpu, on).into_any_element() })
            .child(div().min_w_0().truncate().child(name))
            .when(chooses, |key| key.child(self.icon(IconName::ChevronRight, 16.0, colour.text)).cursor_pointer().hover(move |style| style.bg(colour.hover)).on_click(cx.listener(|view, _: &ClickEvent, _, cx| view.toggle(Card::Computer, cx))))
            .when(self.beside.card != Some(Card::Computer), |key| key.tooltip(move |_, cx| cx.new(|_| Words(words.clone(), px(0.0))).into()))
            .children(card);
        Some(key.into_any_element())
    }

    /// His message goes on in a copy of the conversation his editor holds, its computer allowed to first.
    pub(crate) fn go_on(&mut self, window: &mut Window, cx: &mut Context<Self>) -> bool {
        let Some(open) = self.copied().cloned() else { return false };
        let (Some(reads), Some(machine), Some(own)) = (self.reads.clone(), open.host_id.clone().or(open.machine_id.clone()), session(open.open_as())) else { return false };
        let text = self.composer.read(cx).value().trim().to_owned();
        if (text.is_empty() && self.attached.is_empty()) || matches!(self.launch, Some(Launch::Going(_))) || !self.files_ready() {
            return true;
        }
        let first = self.allows_first();
        let asked = Continue { workspace: reads.workspace().to_owned(), machine: machine.clone(), session: own.to_owned(), from: open.open_as().to_owned(), text: text.clone(), files: self.files_sent(), request: self.request_for(&text) };
        self.launch = Some(Launch::Going(None));
        let from = self.writes_at();
        cx.notify();
        cx.spawn_in(window, async move |view, cx| {
            let name = open.machine_name.clone().unwrap_or_default();
            let allowed = match first {
                false => Ok(true),
                true => reads.set_agents(&machine, |agents| agents.continue_conversations = true).await.map(|after| after.state.is_some_and(|state| state.settings.continue_conversations)),
            };
            let answer = match allowed {
                Ok(true) => {
                    let _ = view.update(cx, |view, _| view.beside.aboard.allows = Some(true));
                    reads.ask(asked).await.map(Some)
                }
                Ok(false) => Ok(None),
                Err(error) => Err(error),
            };
            let _ = view.update_in(cx, |view, window, cx| {
                let language = view.language;
                let started = match answer {
                    // The editor holds the conversation: his words stand in it, read at its next step.
                    Ok(Some(sent)) if sent.kept_message.is_some() => Started::Kept(language.kept_for_editor().to_owned()),
                    Ok(Some(sent)) => match sent.run_id {
                        Some(run) => Started::Runs(run),
                        None if client_over(&sent.state) => Started::Refused(sent.said),
                        None => Started::Kept(sent.said.unwrap_or_else(|| language.starting().to_owned())),
                    },
                    Ok(None) => Started::Refused(Some(fill(language.not_taken_yet(), name))),
                    Err(error) => Started::Refused(Some(error_words(&error, false, language))),
                };
                view.started(started, &from, text, window, cx);
            });
        })
        .detach();
        true
    }

    /// The name of his next send: the same words sent again keep it, so they are sent once.
    pub(crate) fn request_for(&mut self, text: &str) -> String {
        let held = self.request.take().filter(|(words, _)| words == text).map(|(_, request)| request);
        let request = held.unwrap_or_else(client::uuid);
        self.request = Some((text.to_owned(), request.clone()));
        request
    }
}

fn client_over(state: &str) -> bool {
    galaius_ui_core::api::Launched::over(state)
}

/// « On your Claude subscription: no API charge ».
fn cost_words(charge: &str, words: &str, language: Language) -> Option<String> {
    match charge {
        "" => None,
        "subscription" => Some(fill(language.on_subscription(), words)),
        "local" => Some(language.on_own_hardware().to_owned()),
        _ => Some(fill(language.on_a_bill(), words)),
    }
}

#[cfg(test)]
mod tests {
    use super::{cost_words, session};
    use crate::words::Language::English;

    #[test]
    fn a_conversation_of_the_editor_names_its_session_and_any_other_none() {
        assert_eq!(session("session:0b1c@1766700000"), Some("0b1c"));
        assert_eq!(session("session:0b1c"), Some("0b1c"));
        assert_eq!(session("0b1c"), None);
    }

    #[test]
    fn a_cost_is_said_only_once_known() {
        assert_eq!(cost_words("", "", English), None);
        assert_eq!(cost_words("subscription", "Claude subscription", English).as_deref(), Some("On your Claude subscription: no API charge"));
        assert_eq!(cost_words("metered_api", "API key", English).as_deref(), Some("API key: each message is billed"));
    }
}
