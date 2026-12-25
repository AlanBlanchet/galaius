//! His places: down the left of a wide window, along the foot of a phone. A place is one entry of `PLACES`; one whose screen
//! is not drawn here yet opens the platform's page of it.

use galaius_ui_core::lists::{Listed as _, Machine};
use galaius_ui_core::platform::Platform as _;
use galaius_ui_core::state::Phase;
use galaius_ui_core::tokens::Theme as Mode;
use gpui_kit::assets::IconName;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::board::Tone;
use crate::kit::{Drawn, Mark, Pressed as _};
use crate::places::{CHAT, OVERVIEW, SHEETS};
use crate::view::{Galaius, Screen};
use crate::words::{Language, Words as _};

/// Where a place leads.
#[derive(Clone, Copy)]
pub enum Goes {
    Here(Screen),
    /// The page at an address, drawn here or the platform's.
    To(&'static str),
}

pub struct Place {
    icon: IconName,
    name: fn(Language) -> &'static str,
    goes: Goes,
    /// What stands at its corner.
    mark: fn(&Galaius, &App) -> Option<Mark>,
    /// On a wide window's side; along a phone's foot (else among what his face opens there).
    wide: bool,
    phone: bool,
}

const PLACES: [Place; 7] = [
    Place { icon: IconName::House, name: |language| language.home(), goes: Goes::Here(Screen::Home), mark: |_, _| None, wide: false, phone: true },
    Place { icon: IconName::MessageSquareText, name: |language| language.chat(), goes: Goes::Here(Screen::Chat), mark: |_, _| None, wide: true, phone: true },
    Place { icon: IconName::Link, name: |language| language.connectors(), goes: Goes::Here(Screen::Connectors), mark: connectors, wide: true, phone: false },
    Place { icon: IconName::LibraryBig, name: |language| language.library(), goes: Goes::To("#prompts"), mark: |_, _| None, wide: true, phone: true },
    Place { icon: IconName::Monitor, name: |language| language.computers(), goes: Goes::To("#data"), mark: |view, cx| computers(view.machines.read(cx).rows()), wide: true, phone: true },
    Place { icon: IconName::Building, name: |language| language.organisation(), goes: Goes::To("#company"), mark: |_, _| None, wide: true, phone: false },
    Place { icon: IconName::Wallet, name: |language| language.billing(), goes: Goes::To("#company/subscriptions"), mark: |_, _| None, wide: true, phone: false },
];

/// The platform's name, beside its mark.
/// The margin the mark's file keeps around it, by its height.
const MARGIN: f32 = 10.0 / 54.0;
const PLATFORM: &str = "galaius";
/// His account, on the platform.
const ACCOUNT: &str = "#account";

fn connectors(view: &Galaius, cx: &App) -> Option<Mark> {
    let count = view.connectors.read(cx).waiting(cx);
    (count > 0).then_some(Mark { tone: Tone::Asks, count })
}

/// The computers that need him first; none: how many answer; none: that they are all off.
fn computers(machines: &[Machine]) -> Option<Mark> {
    let count = |of: fn(&Machine) -> bool| machines.iter().filter(|machine| of(machine)).count();
    match (count(|machine| machine.waits()), count(Machine::answers)) {
        _ if machines.is_empty() => None,
        (0, 0) => Some(Mark { tone: Tone::Quiet, count: 0 }),
        (0, count) => Some(Mark { tone: Tone::Good, count }),
        (count, _) => Some(Mark { tone: Tone::Asks, count }),
    }
}

impl Galaius {
    /// The place he is on is the one that leads to `goes`.
    fn is_at(&self, goes: Goes) -> bool {
        match (goes, self.screen) {
            (Goes::To(address), Screen::Sheet(at)) => SHEETS[at].under == address,
            (Goes::Here(Screen::Chat), Screen::Sheet(at)) => SHEETS[at].under == CHAT,
            (Goes::Here(screen), now) => screen == now,
            (Goes::To(_), _) => false,
        }
    }

    fn go(&mut self, goes: Goes, window: &mut Window, cx: &mut Context<Self>) {
        self.menu = false;
        match goes {
            // Pressed again, the chat leaves the conversation for his projects.
            Goes::Here(Screen::Chat) if self.screen == Screen::Chat => self.back(cx),
            Goes::Here(screen) => self.show(screen, cx),
            // Back where he left it; pressed again, its first page.
            Goes::To(address) => match (0..SHEETS.len()).filter(|at| SHEETS[*at].under == address).find(|at| self.rooms.contains_key(at)) {
                Some(at) if !self.is_at(goes) => self.come(at, None, window, cx),
                _ => self.go_to(address, window, cx),
            },
        }
        cx.notify();
    }

    /// One place: its tile, lit where he is, and its word.
    fn place_key(&self, at: usize, phone: bool, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        let (place, name) = (&PLACES[at], (PLACES[at].name)(self.language));
        let here = self.is_at(place.goes);
        let tint = if here { colour.on_primary } else { colour.text_strong };
        let goes = place.goes;
        div()
            .id(("place", at))
            .flex_none()
            .flex()
            .flex_col()
            .items_center()
            .text_size(size.caption)
            .line_height(size.caption_line)
            .font_weight(FontWeight::MEDIUM)
            .text_color(if here { colour.text_strong } else { colour.text_weak })
            .group("place")
            .map(|key| if phone { key.flex_1().gap(px(2.0)) } else { key.w_full().h(size.rail_key).gap(px(2.0)) })
            .on_press(cx.listener(move |view, _: &ClickEvent, window, cx| view.go(goes, window, cx)))
            .child(
                div()
                    .relative()
                    .w(if phone { px(56.0) } else { size.tile })
                    .h(if phone { px(32.0) } else { size.tile })
                    .rounded_full()
                    .flex()
                    .items_center()
                    .justify_center()
                    .when(here, |tile| tile.bg(colour.primary))
                    .when(!here && !phone, |tile| tile.bg(colour.hover).group_hover("place", move |style| style.bg(colour.strong)))
                    .child(self.icon(place.icon, 20.0, tint))
                    .children((place.mark)(self, cx).map(|mark| self.mark(mark))),
            )
            .child(div().whitespace_nowrap().child(name))
    }

    /// His own face: his photo, else his letters.
    pub(crate) fn me(&self, edge: f32) -> AnyElement {
        if let Some(photo) = self.state.account.as_ref().and_then(|account| self.portraits.get(&account.account_id)) {
            return img(photo.clone()).flex_none().size(px(edge)).rounded_full().object_fit(ObjectFit::Cover).into_any_element();
        }
        let (id, name) = self.state.account.as_ref().map(|account| (account.account_id.as_str(), account.name())).unwrap_or_default();
        let letters = galaius_ui_core::roster::letters([(id, name)]).into_values().next().unwrap_or_default();
        self.disc(self.theme.colour.primary.into(), edge).text_color(self.theme.colour.on_primary).font_weight(FontWeight::MEDIUM).child(letters).into_any_element()
    }

    fn own_logo(&self) -> Option<std::sync::Arc<Image>> {
        self.reads.as_ref().and_then(|reads| self.portraits.get(reads.workspace())).cloned()
    }

    /// His organisation's logo, else the platform's mark.
    fn logo(&self, wide: f32, high: f32) -> impl IntoElement {
        let own = self.own_logo();
        // The mark's file keeps a margin around it: drawn past its box by as much.
        let past = if own.is_some() { 0.0 } else { high * MARGIN };
        div().flex_none().w(px(wide)).h(px(high)).flex().items_center().justify_center().child(img(own.unwrap_or_else(|| self.mark.clone())).flex_none().h(px(high + past)).max_w(px(wide + past)).object_fit(ObjectFit::Contain))
    }

    /// The logo is the way to his Overview.
    fn home_key(&self, cx: &mut Context<Self>) -> Stateful<Div> {
        div().id("overview").on_press(cx.listener(|view, _: &ClickEvent, window, cx| view.go(Goes::To(OVERVIEW), window, cx)))
    }

    /// His face with, on its corner, that he is signed in.
    fn me_here(&self, edge: f32) -> Div {
        let colour = self.theme.colour;
        let here = matches!(self.state.phase, Phase::Ready);
        div().relative().flex_none().size(px(edge)).child(self.me(edge)).when(here, |face| face.child(div().absolute().right(px(-2.0)).bottom(px(-2.0)).size(px(16.0)).rounded_full().border_2().border_color(colour.raised).bg(colour.success_strong)))
    }

    fn me_key(&self, cx: &mut Context<Self>) -> Stateful<Div> {
        div().id("me").on_press(cx.listener(|view, _: &ClickEvent, _, cx| {
            view.menu = !view.menu;
            cx.notify();
        }))
    }

    /// His places down the left, the logo over them and his face under them.
    pub(crate) fn rail(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        div()
            .relative()
            .flex_none()
            .w(size.rail)
            .h_full()
            .flex()
            .flex_col()
            .items_center()
            .pl(px(1.0))
            .bg(colour.panel)
            .border_r_1()
            .border_color(colour.border_weak)
            // The logo, then the first place: its tile is centred at the page's own head.
            .child(div().h(px(76.0)).pt(px(15.0)).child(self.home_key(cx).child(self.logo(48.0, 34.0))))
            .children((0..PLACES.len()).filter(|at| PLACES[*at].wide).map(|at| self.place_key(at, false, cx)).collect::<Vec<_>>())
            .child(div().flex_1())
            .child(self.me_key(cx).pb(size.s16).child(self.me_here(40.0)))
            .children(self.menu.then(|| self.account_menu(false, cx)))
    }

    /// A phone's head: the logo alone.
    pub(crate) fn phone_head(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        div().flex_none().h(px(48.0)).w_full().px(size.s12).flex().items_center().gap(size.s8).bg(colour.panel).border_b_1().border_color(colour.border_weak).child(self.home_key(cx).child(self.logo(if self.own_logo().is_some() { 34.0 } else { 24.0 }, 24.0))).when(self.own_logo().is_none(), |head| head.child(div().font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(PLATFORM)))
    }

    /// His places along a phone's foot, his face the last.
    pub(crate) fn phone_bar(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour) = (self.theme.size, self.theme.colour);
        div()
            .relative()
            .flex_none()
            .w_full()
            .h(size.bar)
            .flex()
            .items_center()
            .bg(colour.panel)
            .border_t_1()
            .border_color(colour.border_weak)
            .children((0..PLACES.len()).filter(|at| PLACES[*at].phone).map(|at| self.place_key(at, true, cx)).collect::<Vec<_>>())
            .child(self.me_key(cx).flex_1().flex().flex_col().items_center().gap(px(2.0)).text_size(size.caption).line_height(size.caption_line).font_weight(FontWeight::MEDIUM).text_color(colour.text_weak).child(div().h(px(32.0)).flex().items_center().child(self.me_here(28.0))).child(self.language.me()))
            .children(self.menu.then(|| self.account_menu(true, cx)))
    }

    /// What his face opens: who he is, light or dark, his account, and on a phone the places its foot does not hold.
    fn account_menu(&self, phone: bool, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let account = self.state.account.as_ref();
        let line = |id: ElementId| div().id(id).w_full().h(px(40.0)).px(size.s12).flex().items_center().gap(size.s12).rounded(size.radius_control).text_color(colour.text_strong).hover(move |style| style.bg(colour.hover));
        let modes = [(Mode::Light, IconName::Sun, language.light()), (Mode::Dark, IconName::Moon, language.dark())].map(|(mode, icon, words)| {
            let chosen = self.theme.mode == mode;
            div()
                .id(words)
                .flex_1()
                .h(px(36.0))
                .flex()
                .items_center()
                .justify_center()
                .gap(size.s8)
                .rounded(size.radius_control)
                .text_color(if chosen { colour.primary_text } else { colour.text })
                .when(chosen, |key| key.bg(colour.primary_ground).font_weight(FontWeight::SEMIBOLD))
                .when(!chosen, |key| key.hover(move |style| style.bg(colour.hover)))
                .on_press(cx.listener(move |view, _: &ClickEvent, _, cx| view.light(mode, cx)))
                .child(self.icon(icon, 16.0, if chosen { colour.primary_text } else { colour.text }))
                .child(words)
        });
        let beyond: Vec<_> = PLACES
            .iter()
            .enumerate()
            .filter(|(_, place)| phone && !place.phone)
            .map(|(at, place)| {
                let goes = place.goes;
                line(("beyond", at).into()).child(self.icon(place.icon, 18.0, colour.text)).child((place.name)(language)).on_press(cx.listener(move |view, _: &ClickEvent, window, cx| view.go(goes, window, cx))).into_any_element()
            })
            .collect();
        let card = div()
            .id("account")
            .occlude()
            .w(px(280.0))
            .p(size.s8)
            .flex()
            .flex_col()
            .gap(size.s4)
            .rounded(size.radius_container)
            .bg(colour.panel)
            .border_1()
            .border_color(colour.border)
            .shadow_lg()
            .on_mouse_down_out(cx.listener(|view, _: &MouseDownEvent, _, cx| {
                view.menu = false;
                cx.notify();
            }))
            .child(
                div().px(size.s12).py(size.s8).min_w_0().children(account.map(|account| div().truncate().font_weight(FontWeight::SEMIBOLD).text_color(colour.text_strong).child(account.name().to_owned()))).children(
                    account.filter(|account| account.display_name.is_some()).map(|account| div().truncate().text_size(size.caption).text_color(colour.text_weak).child(account.email.clone())),
                ),
            )
            .children(beyond)
            .child(div().flex().gap(size.s4).children(modes))
            .child(line("my-account".into()).child(self.icon(IconName::UserRound, 18.0, colour.text)).child(language.my_account()).on_press(cx.listener(|view, _: &ClickEvent, window, cx| view.go(Goes::To(ACCOUNT), window, cx))));
        let held = div().absolute().map(|held| if phone { held.right(size.s8).bottom(size.bar) } else { held.left(size.rail - size.s8).bottom(size.s16) });
        held.child(deferred(card).with_priority(2))
    }

    /// Light or dark, from now on.
    fn light(&mut self, mode: Mode, cx: &mut Context<Self>) {
        self.here.keep_theme(mode);
        self.dress(self.worn.clone(), mode, cx);
    }
}

#[cfg(test)]
mod tests {
    use super::{computers, Machine, Mark, Tone};

    #[test]
    fn computers_that_need_him_are_said_before_the_ones_that_answer() {
        let machine = |state: &str, silent: bool| Machine { id: "m".into(), name: "m".into(), state: state.into(), runs_nothing: false, not_answering: silent, outdated: false };
        let mark = |tone, count| Some(Mark { tone, count });
        assert_eq!(computers(&[]), None);
        assert_eq!(computers(&[machine("offline", true)]), mark(Tone::Quiet, 0));
        assert_eq!(computers(&[machine("online", false), machine("offline", false)]), mark(Tone::Good, 1));
        assert_eq!(computers(&[machine("online", false), machine("online", true)]), mark(Tone::Asks, 1));
    }
}
