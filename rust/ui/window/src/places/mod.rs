//! The places drawn here as data (`sheet::Place`), each one entry of `SHEETS`, and the way to any page by its address: here
//! where one of them draws it, else the platform's own page.

use std::rc::Rc;

use galaius_ui_core::client::{encode, said_of};
use galaius_ui_core::lists::Named;
use galaius_ui_core::platform::Platform as _;
use gpui_kit::assets::IconName;
use gpui_kit::*;

use crate::board::{Leads, Press};
use crate::sheet::view::{Ground, Room, Sheet};
use crate::sheet::{Act, Key, Place};
use crate::view::{Galaius, Screen};
use crate::words::{Language, Words as _};

mod actions;
pub(crate) mod billing;
mod community;
mod company;
mod crew;
mod files;
mod library;
mod making;
mod opened;
mod organisation;
mod overview;
mod pcs;
mod people;
mod roster;
mod run;
mod settings;
mod sharing;
mod teams;
mod workflows;

pub use billing::SUBSCRIPTIONS;
pub use making::NEW;
pub use opened::OPENED;
pub(crate) use run::page as run_page;

/// A place drawn here.
pub struct Made {
    draws: fn(&str) -> bool,
    make: fn(Ground, &mut Window, &mut Context<Galaius>) -> Rc<dyn Room>,
    /// The one of his places it stands under, by its address.
    pub under: &'static str,
}

const fn made<P: Place>(under: &'static str) -> Made {
    Made {
        draws: P::draws,
        make: |ground, window, cx| {
            let sheet = cx.new(|cx| Sheet::<P>::new(ground, cx));
            // Where he is, is the window's to say.
            let mut told = String::new();
            cx.observe(&sheet, move |_, sheet, cx| {
                let now = sheet.address(cx);
                if now != told {
                    told = now;
                    cx.notify();
                }
            })
            .detach();
            cx.subscribe_in(&sheet, window, |view, _, leads: &Leads, window, cx| view.led(leads, window, cx)).detach();
            Rc::new(sheet)
        },
        under,
    }
}

/// His conversations' address.
pub const CHAT: &str = "#chat";
/// Every project of his.
pub const PROJECTS: &str = "#chat?project=*";
/// What waits on him, alone on its page.
const FOR_YOU: &str = "#for-you";
/// The page his logo opens.
pub const OVERVIEW: &str = "#home";
/// The services his agents act on.
const CONNECTORS: &str = "#connectors";

/// Every place drawn as data; a new one is a line.
pub const SHEETS: [Made; 18] = [made::<making::Making>(CHAT), made::<pcs::Pcs>(pcs::PCS), made::<billing::Billing>(billing::SUBSCRIPTIONS), made::<library::Library>(library::PROMPTS), made::<crew::Crew>(CHAT), made::<settings::Settings>(CHAT), made::<files::Files>(CHAT), made::<organisation::Organisation>(organisation::COMPANY), made::<people::People>(organisation::COMPANY), made::<community::Community>(library::PROMPTS), made::<actions::Actions>(library::PROMPTS), made::<workflows::Workflows>(library::PROMPTS), made::<company::Filed>(organisation::COMPANY), made::<company::integrations::Integrations>(organisation::COMPANY), made::<company::tokens::Tokens>(organisation::COMPANY), made::<run::Runs>(CHAT), made::<opened::Opened>(CONNECTORS), made::<overview::Overview>(OVERVIEW)];

/// Whether a page that is data is still the platform's own to draw: its key says so.
pub fn on_web(address: &str) -> bool {
    !SHEETS.iter().any(|made| (made.draws)(address))
}

/// A project's own pages drawn here, the one at `address` lit: each opens from the others.
fn pages_of<D: 'static>(project: &str, address: &str, language: Language) -> Vec<Key<D>> {
    let pages = [("files", "files=", IconName::Folder, language.files()), ("team", "team=1", IconName::ContactRound, language.team()), ("settings", "settings=1", IconName::Settings, language.settings())];
    pages.map(|(page, said, icon, words)| Key::new(words, Act::go(format!("{CHAT}?project={}&{said}", encode(project)))).icon(icon).lit(said_of(address, page).is_some())).into()
}

/// The page of `address` without what follows it.
pub fn page_of(address: &str) -> &str {
    address.split('?').next().unwrap_or_default()
}

impl Galaius {
    /// What the window gives its places.
    fn ground(&self) -> Ground {
        let (me, called) = self.state.account.as_ref().map(|account| (account.account_id.clone(), account.display_name.clone().unwrap_or_default())).unwrap_or_default();
        Ground { here: self.here, theme: self.theme.clone(), worn: self.worn.clone(), language: self.language, reads: self.reads.clone(), me, called, portraits: self.portraits.clone() }
    }

    /// Its theme, its language and what reads his workspace, given to each of its places.
    pub(crate) fn dress_rooms(&self, cx: &mut Context<Self>) {
        for (at, room) in &self.rooms {
            room.dress(self.ground(), self.screen == Screen::Sheet(*at), cx);
        }
    }

    /// The page at `address`, wherever it is drawn.
    pub(crate) fn go_to(&mut self, address: &str, window: &mut Window, cx: &mut Context<Self>) {
        if !self.reach(address, window, cx) {
            self.here.open(&self.here.server().page(address));
        }
    }

    /// The page at `address` on the web, in the app's own web page where there is one.
    pub(crate) fn on_web(&self, address: &str) {
        self.here.open(&self.here.server().page(address));
    }

    /// The page at `address`, when this window draws it: whether it does.
    pub(crate) fn reach(&mut self, address: &str, window: &mut Window, cx: &mut Context<Self>) -> bool {
        if self.lent() {
            return self.shares(address, window, cx);
        }
        if let Some(at) = SHEETS.iter().position(|made| (made.draws)(address)) {
            self.come(at, Some(address.to_owned()), window, cx);
        } else if address == CONNECTORS {
            self.show(Screen::Connectors, cx);
        } else if address == FOR_YOU {
            self.show(Screen::Home, cx);
        } else if page_of(address) != CHAT || ["files", "team", "settings", "meet"].iter().any(|page| said_of(address, page).is_some()) {
            return false;
        } else if let Some(run) = said_of(address, "run") {
            self.lead(Press::Conversation(run), String::new(), window, cx);
        } else if let Some(id) = said_of(address, "project").filter(|project| project != "*") {
            let name = self.project(&id, cx).map(|project| project.name).unwrap_or_default();
            self.enter(Named { id, name }, cx);
            // Words he began elsewhere, in the box he writes in here.
            if let Some(words) = said_of(address, "say") {
                self.write_in(&self.writes_at(), words, window, cx);
            }
        } else {
            if address.starts_with(PROJECTS) {
                self.back(cx);
            }
            self.show(Screen::Chat, cx);
            if let Some(pc) = said_of(address, "pc") {
                self.beside.aboard.picked = Some(pc);
            }
        }
        true
    }

    /// Place `at` in the window (`address` None: where he left it).
    pub(crate) fn come(&mut self, at: usize, address: Option<String>, window: &mut Window, cx: &mut Context<Self>) {
        if !self.rooms.contains_key(&at) {
            let room = (SHEETS[at].make)(self.ground(), window, cx);
            self.rooms.insert(at, room);
        }
        self.show(Screen::Sheet(at), cx);
        self.rooms[&at].come(address, cx);
    }
}

#[cfg(test)]
mod tests {
    use gpui_kit::AssetSource as _;

    use super::SHEETS;

    /// An icon that is not built in draws nothing, and nothing else says so.
    #[test]
    fn every_icon_drawn_is_built_in() {
        fn named(at: &std::path::Path, found: &mut std::collections::BTreeSet<String>) {
            for file in std::fs::read_dir(at).unwrap().map(|file| file.unwrap().path()) {
                if file.is_dir() {
                    named(&file, found);
                } else {
                    let words = std::fs::read_to_string(&file).unwrap();
                    found.extend(words.split("IconName::").skip(1).map(|rest| rest.chars().take_while(char::is_ascii_alphanumeric).collect::<String>()).filter(|name| name.starts_with(|first: char| first.is_ascii_uppercase())));
                }
            }
        }
        let mut found = std::collections::BTreeSet::new();
        named(&std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("src"), &mut found);
        let file = |name: &str| name.chars().enumerate().fold(String::new(), |file, (at, letter)| if at > 0 && (letter.is_ascii_uppercase() || letter.is_ascii_digit()) { format!("{file}-{}", letter.to_ascii_lowercase()) } else { format!("{file}{}", letter.to_ascii_lowercase()) });
        let missing: Vec<_> = found.iter().filter(|name| crate::brand::Icons.load(&format!("icons/{}.svg", file(name))).ok().flatten().is_none()).collect();
        assert!(found.len() > 20 && missing.is_empty(), "{missing:?}");
    }

    #[test]
    fn no_two_places_draw_the_same_page() {
        let pages = ["#chat", "#chat?new=1", "#chat?project=p&settings=1", "#chat?project=p&files=", "#chat?project=p&team=1", "#data", "#data?pc=m", "#company", "#company?org=g:x", "#company/people", "#company/people?invite", "#company/details", "#company/subscriptions", "#company/subscriptions?add=", "#credits", "#prompts", "#agents", "#agents/new", "#prompts/community", "#prompts?open=community:1", "#prompts?prompt=a/b&edit=1", "#tools?give=x", "#company/integrations", "#company/integrations/http", "#company/models", "#company/keys", "#workflows", "#connectors", "#connectors?opened=1", "#run/r", "#run/r?show=tools"];
        for page in pages {
            assert!(SHEETS.iter().filter(|made| (made.draws)(page)).count() <= 1, "{page}");
        }
        assert!(!SHEETS.iter().any(|made| (made.draws)("#chat") || (made.draws)("#connectors")));
    }
}
