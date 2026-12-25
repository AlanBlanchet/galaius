//! What an open conversation is on: the program, model and effort of its next turn, its team's faces, its details, the
//! question it waits on, and how he deletes it.

use std::time::Duration;

use chrono::Local;
use futures_util::FutureExt as _;
use galaius_ui_core::api::{model_name, Conversation, Effort, Forget, RunsOn, RunsOnAsked, Team, Teammate, EFFORTS};
use galaius_ui_core::runs::Uses;
use galaius_ui_core::lists::{Listed as _, Named, Waiting};
use galaius_ui_core::state::Effect;
use gpui_kit::assets::IconName;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::aboard::session;
use crate::board::{Press, Tone};
use crate::kit::{Drawn, Pressed as _};
use crate::project::LEAD;
use crate::view::{error_words, state_words, Galaius};
use crate::words::{fill, Language, Words as _};

/// How long a deletion can be taken back.
const TAKEN_BACK: Duration = Duration::from_secs(6);
/// The places the team's faces take, whatever the team.
const SEATS: usize = 3;
const FACE: f32 = 24.0;

/// The card open over the page.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Card {
    Details,
    Model,
    Computer,
}

/// The levels of `EFFORTS` a press gives, by name.
pub(crate) fn levels(language: Language) -> [(&'static str, &'static str); 4] {
    [("low", language.effort_low()), ("medium", language.effort_medium()), ("high", language.effort_high()), ("max", language.effort_max())]
}

pub(crate) fn effort_words(effort: &str, language: Language) -> String {
    levels(language).into_iter().find(|(level, _)| *level == effort).map_or_else(|| model_name(effort), |(_, words)| words.into())
}

/// A program's name as he knows it.
pub(crate) fn program(provider: &str) -> String {
    match provider {
        "claude" => "Claude Code".into(),
        "codex" => "Codex".into(),
        other => model_name(other),
    }
}

impl Galaius {
    /// Who works in its project and what its next turn runs on, read as it opens.
    pub(crate) fn read_about(&mut self, cx: &mut Context<Self>) {
        let (Some(reads), Some(open)) = (self.reads.clone(), self.state.selected_conversation().cloned()) else { return };
        self.read_team(cx);
        // One his editor holds goes on under the id Galaius knows it by: its computer says of that one what its next turn takes.
        let run = [open.open_as(), &open.run_id].into_iter().find(|run| session(run).is_none());
        let (Some(machine), Some(run)) = (open.host_id.clone().or(open.machine_id.clone()), run) else { return };
        let asked = RunsOnAsked { workspace: reads.workspace().to_owned(), machine, run: run.to_owned() };
        if self.beside.runs_on.is_none() {
            self.beside.runs_on = reads.kept().ask(asked.clone()).now_or_never().and_then(Result::ok);
        }
        self.beside.naming = self.beside.runs_on.is_none();
        let asked = reads.ask(asked);
        self.beside.about = Some(cx.spawn(async move |view, cx| {
            let runs_on = asked.await;
            let _ = view.update(cx, |view, cx| {
                view.beside.naming = false;
                if let Ok(runs_on) = runs_on {
                    view.beside.runs_on = Some(runs_on);
                }
                cx.notify();
            });
        }));
    }

    /// Who works on what is open: read as it opens, and as he comes back to it.
    pub(crate) fn read_team(&mut self, cx: &mut Context<Self>) {
        let (Some(reads), Some(project)) = (self.reads.clone(), self.its_project(self.state.page(), cx)) else { return };
        let asked = Team { workspace: reads.workspace().to_owned(), project: project.id };
        if let Some(Ok(team)) = reads.kept().ask(asked.clone()).now_or_never() {
            self.beside.team = team.agents;
        }
        let team = reads.ask(asked);
        self.beside.reads_team = Some(cx.spawn(async move |view, cx| {
            if let Ok(team) = team.await {
                let _ = view.update(cx, |view, cx| {
                    view.beside.team = team.agents;
                    cx.notify();
                });
            }
        }));
    }

    pub(crate) fn toggle(&mut self, card: Card, cx: &mut Context<Self>) {
        self.beside.card = if self.beside.card == Some(card) { None } else { Some(card) };
        cx.notify();
    }

    /// A card over the page, gone at a press outside it.
    pub(crate) fn over(&self, card: Div, cx: &mut Context<Self>) -> Stateful<Div> {
        let (size, colour) = (self.theme.size, self.theme.colour);
        card.id("over").occlude().p(size.s16).flex().flex_col().gap(size.s12).rounded(size.radius_container).bg(colour.panel).border_1().border_color(colour.border).shadow_lg().on_mouse_down_out(cx.listener(|view, _: &MouseDownEvent, _, cx| {
            if view.beside.card.take().is_some() {
                cx.notify();
            }
        }))
    }

    /// The team's faces, each over the one before; a dashed seat where nobody is.
    pub(crate) fn seats(&self) -> Div {
        let colour = self.theme.colour;
        let team = &self.beside.team;
        let shown = if team.len() > SEATS { SEATS - 1 } else { team.len() };
        let face = |mate: &Teammate| self.role_face(if mate.main { LEAD } else { &mate.id }, &mate.name, FACE);
        let more = (team.len() > shown).then(|| self.disc(colour.strong.into(), FACE).text_size(self.theme.size.caption).font_weight(FontWeight::BOLD).text_color(colour.text_strong).child(format!("+{}", team.len() - shown)));
        let empty = (team.len()..SEATS).map(|_| div().flex_none().size(px(FACE)).rounded_full().border_1().border_dashed().border_color(colour.border_strong));
        let all = team[..shown].iter().map(face).chain(more).chain(empty).enumerate();
        div().flex().flex_none().children(all.map(|(at, face)| face.when(at > 0, |face| face.ml(px(-4.0)))).collect::<Vec<_>>())
    }

    /// The page's « i »: what the conversation is, in a card under it.
    pub(crate) fn details_key(&self, open: &Conversation, project: Option<&Named>, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let state = self.state.state_of(open, chrono::Utc::now());
        let card = (self.beside.card == Some(Card::Details)).then(|| {
            let runs_on = self.runs_on_words(open).map(|(name, _)| name);
            let facts = [
                (language.detail_title(), Some(open.title.clone())),
                (language.detail_state(), Some(state_words(state, language).to_owned())),
                (language.detail_project(), project.map(|project| project.name.clone())),
                (language.detail_computer(), open.machine_name.clone()),
                (language.detail_runs_on(), runs_on),
                (language.detail_started(), Some(open.started_at.with_timezone(&Local).format("%d/%m/%Y %H:%M").to_string())),
            ];
            let lines = facts.into_iter().filter_map(|(name, said)| said.map(|said| div().flex().gap(size.s16).child(div().flex_none().w(px(96.0)).text_color(colour.text_weak).child(name)).child(div().flex_1().min_w_0().text_color(colour.text_strong).child(said))));
            let card = self.over(div().w(px(360.0)).text_size(size.body).child(div().font_weight(FontWeight::BOLD).text_color(colour.text_strong).child(language.details())).children(lines.collect::<Vec<_>>()), cx);
            div().absolute().right_0().top(px(32.0)).child(deferred(card).with_priority(2))
        });
        div()
            .id("details")
            .relative()
            .flex_none()
            .h(px(24.0))
            .px(size.s8)
            .flex()
            .items_center()
            .rounded(size.radius_control)
            .bg(colour.panel)
            .border_1()
            .border_color(colour.border_weak)
            .hover(move |style| style.bg(colour.hover))
            .child(self.icon(IconName::Info, 16.0, colour.text_strong))
            .on_press(cx.listener(|view, _: &ClickEvent, _, cx| view.toggle(Card::Details, cx)))
            .children(card)
    }

    /// The page's bin; while a deletion can be taken back, the key that does.
    pub(crate) fn delete_key(&self, open: &Conversation, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let run = open.run_id.clone();
        let key = |does: &str| SharedString::from(format!("{does}-{run}"));
        if self.deleting.contains_key(&run) {
            let back = self.button(key("undelete"), language.undo(), false).h(size.s32).px(size.s8);
            return div()
                .flex()
                .flex_none()
                .items_center()
                .gap(size.s8)
                .text_color(colour.text)
                .child(language.deleting())
                .child(back.on_press(cx.listener(move |view, _: &ClickEvent, _, cx| {
                    cx.stop_propagation();
                    view.deleting.remove(&run);
                    cx.notify();
                })))
                .into_any_element();
        }
        self.glyph(key("delete"), IconName::Trash, language.delete())
            .on_press(cx.listener(move |view, _: &ClickEvent, _, cx| {
                cx.stop_propagation();
                view.delete(run.clone(), cx);
            }))
            .into_any_element()
    }

    /// Conversation `run` deleted, unless he takes it back in the next seconds.
    fn delete(&mut self, run: String, cx: &mut Context<Self>) {
        let Some(reads) = self.reads.clone() else { return };
        let forgotten = run.clone();
        let wait = cx.background_executor().timer(TAKEN_BACK);
        let task = cx.spawn(async move |view, cx| {
            wait.await;
            let gone = reads.ask(Forget { workspace: reads.workspace().to_owned(), run: forgotten.clone() }).await;
            let _ = view.update(cx, |view, cx| {
                match gone {
                    Ok(()) => {
                        if view.state.selected_conversation().is_some_and(|open| open.is(&forgotten)) {
                            view.back(cx);
                        }
                        view.state.forget(&forgotten);
                    }
                    Err(error) => view.said = Some((Tone::Bad, fill(view.language.not_deleted(), error_words(&error, false, view.language)))),
                }
                view.run(Effect::List { follow: None }, cx);
                cx.notify();
                // Last: it is the one running.
                if let Some(task) = view.deleting.remove(&forgotten) {
                    task.detach();
                }
            });
        });
        self.deleting.insert(run, task);
        cx.notify();
    }

    /// What the open agent's work ran with, when nothing says what its next turn takes.
    fn ran_with(&self) -> Option<&Uses> {
        self.agent_run.as_ref().and_then(|run| run.uses.as_ref())
    }

    /// Its program or model by name, and the key of its mark.
    pub(crate) fn runs_on_words(&self, open: &Conversation) -> Option<(String, String)> {
        let runs_on = self.beside.runs_on.as_ref();
        let provider = runs_on.and_then(|on| on.provider.clone()).or_else(|| open.provider.clone())?;
        let model = runs_on.and_then(|on| on.next_model.as_deref()).or_else(|| self.ran_with()?.model.as_deref()).map(model_name);
        Some((model.unwrap_or_else(|| program(&provider)), provider))
    }

    /// The strength it thinks at, as bars.
    fn effort_bars(&self, effort: &str) -> Div {
        let colour = self.theme.colour;
        let lit = EFFORTS.iter().position(|level| *level == effort).map_or(0, |at| at + 1);
        let many = EFFORTS.len();
        div().flex().flex_none().items_end().gap(px(1.0)).h(px(12.0)).children((0..many).map(|at| div().w(px(2.0)).h(px(12.0 * (at + 2) as f32 / (many + 1) as f32)).rounded(px(1.0)).bg(if at < lit { colour.text_strong } else { colour.border })))
    }

    /// What its next turn runs on, in the box he writes in: pressed, the strength he may give it.
    pub(crate) fn model_key(&self, cx: &mut Context<Self>) -> Option<AnyElement> {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let open = self.state.selected_conversation()?;
        let (name, provider) = self.runs_on_words(open)?;
        let reads = self.reads.clone();
        let mark = self.logos.update(cx, |logos, cx| logos.of(&provider, &self.worn, reads.as_ref(), cx));
        let mark = match mark {
            Some(mark) => img(mark).flex_none().size(px(16.0)).object_fit(ObjectFit::Contain).into_any_element(),
            None => self.icon(IconName::Bot, 16.0, colour.text).into_any_element(),
        };
        let effort = self.beside.runs_on.as_ref().and_then(|on| on.effort.clone()).or_else(|| self.ran_with()?.reasoning.clone());
        let card = (self.beside.card == Some(Card::Model)).then(|| {
            let card = div().w(px(320.0)).text_size(size.body).children(self.model_card(cx));
            div().absolute().right_0().bottom(px(36.0)).child(deferred(self.over(card, cx)).with_priority(2))
        });
        Some(
            div()
                .id("model")
                .relative()
                .min_w_0()
                .h(size.s32)
                .px(size.s8)
                .flex()
                .items_center()
                .gap(size.s8)
                .rounded(size.radius_control)
                .border_1()
                .border_color(colour.border)
                .hover(move |style| style.bg(colour.hover))
                .child(mark)
                // Its model not said yet: a grey line stands for the name, never the program's as if it were one.
                .map(|key| if self.beside.naming { key.child(div().w(px(72.0)).h(px(10.0)).rounded(px(4.0)).bg(colour.strong)) } else { key.child(div().min_w_0().truncate().font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(name)) })
                .children(effort.as_deref().map(|effort| self.effort_bars(effort)))
                .on_press(cx.listener(|view, _: &ClickEvent, _, cx| view.toggle(Card::Model, cx)))
                .children(card)
                .into_any_element(),
        )
    }

    /// What its next turn runs on by name, on which account, and the strength he may give it.
    pub(crate) fn model_card(&self, cx: &mut Context<Self>) -> Option<Div> {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let open = self.state.selected_conversation()?;
        let (name, _) = self.runs_on_words(open)?;
        let runs_on = self.beside.runs_on.as_ref();
        let effort = runs_on.and_then(|on| on.effort.clone());
        let account = runs_on.map(|on| on.label.clone().unwrap_or_else(|| on.account.clone())).filter(|account| !account.is_empty());
        // His editor's own runs as his editor set it.
        let locked = session(open.open_as()).is_some();
        let keys = levels(language).into_iter().enumerate().map(|(at, (level, words))| {
            let lit = effort.as_deref() == Some(level);
            self.button(("effort", at), words, false).flex_1().h(size.s32).px(size.s4).when(lit, |key| key.bg(colour.primary_ground).border_color(colour.primary_border).text_color(colour.text_strong)).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| {
                cx.stop_propagation();
                view.think(level, cx);
            }))
        });
        let keys: Vec<_> = keys.collect();
        let subscriptions = self.link("subscriptions", language.manage_subscriptions()).on_press(cx.listener(|view, _: &ClickEvent, window, cx| view.go_to(crate::places::SUBSCRIPTIONS, window, cx)));
        Some(
            div()
                .flex()
                .flex_col()
                .gap(size.s8)
                .child(div().font_weight(FontWeight::BOLD).text_color(colour.text_strong).child(name))
                .children(account.map(|account| div().text_color(colour.text).child(account)))
                .map(|card| if locked { card.child(div().text_color(colour.text).child(language.set_in_editor())) } else { card.child(div().text_color(colour.text_weak).child(language.effort())).child(div().flex().gap(size.s4).children(keys)) })
                .child(div().flex().child(subscriptions)),
        )
    }

    /// Its next turn thinks at `level`.
    fn think(&mut self, level: &'static str, cx: &mut Context<Self>) {
        let (Some(reads), Some(open)) = (self.reads.clone(), self.state.selected_conversation().cloned()) else { return };
        let run = open.open_as().to_owned();
        let Some(machine) = open.host_id.or(open.machine_id) else { return };
        // Lit at the press; as it was, if its computer refuses.
        let was = self.beside.runs_on.clone();
        self.beside.runs_on.iter_mut().for_each(|on| on.effort = Some(level.to_owned()));
        cx.notify();
        let asked = reads.ask(Effort { workspace: reads.workspace().to_owned(), machine, run, level: level.to_owned() });
        self.beside.about = Some(cx.spawn(async move |view, cx| {
            let set: Result<RunsOn, _> = asked.await;
            let _ = view.update(cx, |view, cx| {
                match set {
                    Ok(runs_on) => view.beside.runs_on = Some(runs_on),
                    Err(error) => {
                        view.beside.runs_on = was;
                        view.said = Some((Tone::Bad, fill(view.language.not_changed(), error_words(&error, false, view.language))));
                    }
                }
                cx.notify();
            });
        }));
    }

    /// The question this conversation waits on, its answers lettered: a press opens it, where he answers. One his editor asks is
    /// answered there.
    pub(crate) fn open_question(&self, cx: &mut Context<Self>) -> Option<AnyElement> {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let open = self.state.selected_conversation()?;
        let asked = self.waiting.read(cx).rows().iter().find(|item: &&Waiting| item.what == "question" && item.waits() && item.anchor.as_ref().is_some_and(|anchor| open.is(&anchor.run)))?.clone();
        let answers = asked.answers.iter().zip('A'..).map(|(answer, letter)| div().flex().gap(size.s12).pl(size.s8).child(div().flex_none().w(px(16.0)).child(letter.to_string())).child(div().min_w_0().child(answer.label.clone()).when(!answer.detail.is_empty(), |words| words.child(div().font_weight(FontWeight::NORMAL).text_color(colour.text).child(answer.detail.clone())))));
        let answers: Vec<_> = answers.collect();
        let editor = session(open.open_as()).is_some();
        let (left, right) = self.column();
        Some(
            div()
                .flex_none()
                .pl(left)
                .pr(right)
                .pt(size.s8)
                .child(
                    div()
                        .id("asked-here")
                        .w_full()
                        .p(size.s12)
                        .flex()
                        .flex_col()
                        .gap(size.s12)
                        .rounded(size.radius_shell)
                        .border_1()
                        .border_color(colour.border_strong)
                        .bg(colour.raised)
                        .font_weight(FontWeight::MEDIUM)
                        .text_color(colour.text_strong)
                        .child(div().flex().items_center().gap(size.s8).child(self.icon(IconName::CircleQuestionMark, 16.0, colour.primary_text)).child(div().min_w_0().font_weight(FontWeight::SEMIBOLD).child(asked.name().to_owned())))
                        .children(answers)
                        .map(|card| {
                            if editor {
                                return card.child(div().font_weight(FontWeight::BOLD).child(self.language.answer_in_editor()));
                            }
                            card.child(div().text_color(colour.primary_text).child(self.language.answer_it()))
                                .hover(move |style| style.border_color(colour.primary_border))
                                .on_press(cx.listener(move |view, _: &ClickEvent, window, cx| view.lead(Press::Read(Box::new(asked.clone())), String::new(), window, cx)))
                        }),
                )
                .into_any_element(),
        )
    }
}
