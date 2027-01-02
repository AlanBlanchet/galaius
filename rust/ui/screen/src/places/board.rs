//! A project's board: each thing he asked there is one card, in the column of where it stands; what waits for him first.

use galaius_ui_core::lists::Waiting;

use super::told::{seconds, Card, Lane, Stands};
use super::{ended, lane, Leaves, Places, DELETE};
use crate::look::Look;
use crate::node::{block, words, Block, Press, Role};
use crate::sign::Sign;
use crate::words::{Language, Words as _};

/// The cards of a column before « N more »: the finished ones pile up for months.
const SHOWN: usize = 20;

/// A card: a request of his, what waits for him about it, or both.
#[derive(Debug, Clone, Copy)]
pub struct Slot<'a> {
    pub card: Option<&'a Card>,
    pub item: Option<&'a Waiting>,
}

impl<'a> Slot<'a> {
    pub fn id(&self) -> &'a str {
        self.card.map(|card| card.id.as_str()).or(self.item.map(|item| item.id.as_str())).unwrap_or_default()
    }
}

/// `one` put after those that come `before` it.
fn put<'a>(among: &mut Vec<Slot<'a>>, one: Slot<'a>, before: impl Fn(&Card, &Card) -> bool) {
    let at = among.iter().position(|held| held.item.is_none() && held.card.zip(one.card).is_some_and(|(held, one)| before(one, held))).unwrap_or(among.len());
    among.insert(at, one);
}

impl Places {
    /// He is done with what request `id` waited on: answered here, or set aside.
    fn dealt(&self, id: &str) -> bool {
        self.dealt.contains_key(id) || self.reply(id).is_some() || self.given(id).is_some()
    }

    /// The cards by column, each in its order: what waits for him, then what he asked most, the finished last ended first; one
    /// whose reply waits before them. Those he saw keep their places, those that came since stand last.
    pub fn lanes(&self) -> [Vec<Slot<'_>>; 4] {
        let mut lanes: [Vec<Slot<'_>>; 4] = Default::default();
        let mut taken = Vec::new();
        for item in self.waits.iter().flatten() {
            let card = item.ask.as_deref().and_then(|ask| self.card(ask)).filter(|card| !taken.contains(&card.id.as_str()));
            taken.extend(card.map(|card| card.id.as_str()));
            lanes[Lane::Yours as usize].push(Slot { card, item: Some(item) });
        }
        let waits = |card: &Card| self.waiting_reply(&card.id).is_some();
        let wanted = |one: &Card, other: &Card| (waits(one), one.times, one.last_asked) > (waits(other), other.times, other.last_asked);
        let newest = |one: &Card, other: &Card| (waits(one), one.since.unwrap_or(one.last_asked)) > (waits(other), other.since.unwrap_or(other.last_asked));
        for card in self.cards.iter().flatten().filter(|card| !taken.contains(&card.id.as_str())) {
            // What an agent waits on him for is his until he dealt with it; dealt with from here, it stays where he did.
            let was_his = self.stood[Lane::Yours as usize].contains(&card.id);
            let at = if card.state == Stands::Blocked && self.dealt(&card.id) && !was_his { Lane::Todo } else { card.state.lane() };
            let slot = Slot { card: Some(card), item: None };
            if at == Lane::Done { put(&mut lanes[at as usize], slot, newest) } else { put(&mut lanes[at as usize], slot, wanted) }
        }
        let [a, b, c, d] = &self.stood;
        for (lane, stood) in lanes.iter_mut().zip([a, b, c, d]) {
            if stood.is_empty() {
                continue;
            }
            let mut kept: Vec<Slot<'_>> = Vec::with_capacity(lane.len());
            for id in stood {
                if let Some(at) = lane.iter().position(|slot| slot.id() == id) {
                    kept.push(lane.remove(at));
                }
            }
            kept.append(lane);
            *lane = kept;
        }
        lanes
    }

    /// What he did about a card, in words; None: nothing.
    fn did(&self, slot: Slot<'_>) -> Option<String> {
        let language = self.language();
        if let Some(given) = slot.item.and_then(|item| self.given(&item.id)) {
            return Some(self.became(given));
        }
        let card = slot.card.filter(|card| slot.item.is_none() && card.state == Stands::Blocked)?;
        if self.reply(&card.id).is_some_and(|reply| reply.pressed.as_deref() == Some(DELETE)) {
            return Some(language.deleted().into());
        }
        let dealt = self.dealt.get(&card.id).map(|at| language.dealt_with().replace("{}", &self.clock().short(seconds(*at))));
        dealt.or_else(|| self.reply(&card.id).and_then(|reply| reply.left_at).map(|_| language.you_answered().into()))
    }

    pub(super) fn board(&self) -> Block {
        let language = self.language();
        let lanes = self.lanes();
        let bare = lanes.iter().all(Vec::is_empty);
        let columns = lanes.into_iter().enumerate().map(|(at, slots)| {
            let name = [language.for_you(), language.todo(), language.doing(), language.done()][at];
            let count = slots.iter().filter(|slot| lane(at) != Lane::Yours || (self.did(**slot).is_none() && slot.card.is_none_or(|card| slot.item.is_some() || self.waiting_reply(&card.id).is_none()))).count();
            let head = block(Look::LaneHead).role(Role::Heading(3)).key(format!("lane-{at}-head")).with(words(name)).with(block(Look::LaneCount).with(words(count.to_string())));
            // The column that says what a board is for keeps its room.
            let look = if slots.is_empty() && !(bare && at == 0) { Look::LaneBare } else { Look::Lane };
            let shown = if self.whole.contains(&at) { slots.len() } else { SHOWN };
            let left = slots.len().saturating_sub(shown);
            let mut cards: Vec<Block> = slots.into_iter().take(shown).map(|slot| self.slot(slot, lane(at))).collect();
            if left > 0 {
                cards.push(block(Look::LaneMore).key(format!("lane-{at}-more")).press(Press::Whole(at.to_string())).with(words(language.others().replace("{}", &left.to_string()))));
            }
            if cards.is_empty() && (!bare || at == 0) {
                cards.push(block(Look::LaneNone).key(format!("lane-{at}-none")).with(words(if bare { language.board_bare() } else { language.nothing() })));
            }
            block(look).key(format!("lane-{at}")).with(head).with(block(Look::LaneCards).key(format!("lane-{at}-cards")).all(cards.into_iter().map(Into::into))).into()
        });
        block(Look::Lanes).key("lanes").all(columns)
    }

    fn slot(&self, slot: Slot<'_>, at: Lane) -> Block {
        let (language, clock) = (self.language(), self.clock());
        let Slot { card, item } = slot;
        let asks = item.map(|item| item.line());
        let kind = item.filter(|item| item.what != "demand").map(|item| super::waits::kind(item, language));
        let did = self.did(slot);
        let reply = card.and_then(|card| self.waiting_reply(&card.id));
        let said = match (card, asks) {
            (None, _) => String::new(),
            (Some(_), Some(asks)) => asks.into(),
            (Some(card), None) if at == Lane::Done => card.done.clone(),
            (Some(card), None) if at == Lane::Doing => makers(card, language),
            (Some(card), None) if card.state == Stands::Blocked && at == Lane::Yours && did.is_none() && reply.is_none() => card.blocked_on.clone(),
            (Some(card), None) if card.state == Stands::NotShipped => language.not_live().into(),
            _ => String::new(),
        };
        let paused = card.filter(|_| at == Lane::Doing).and_then(|card| self.paused(card));
        let foot = match (paused, card, item) {
            (Some(paused), ..) => paused,
            (None, Some(card), _) if at == Lane::Done => format!("{} · {}", ended(card, language), clock.stamp(seconds(card.since.unwrap_or(card.last_asked)))),
            (None, Some(card), _) => clock.short(seconds(card.since.unwrap_or(card.last_asked))),
            (None, None, item) => item.map(|item| clock.ago(seconds(item.created_at))).unwrap_or_default(),
        };
        let times = card.map_or(0, |card| card.times);
        let gone = self.given(slot.id()).is_some_and(|given| given.stands == Leaves::Left && given.key.is_none()) && reply.is_none();
        let answered = match reply {
            Some(reply) => Some(self.line(Look::CardReply, Sign::Later, self.reply_waits(reply))),
            None => did.filter(|_| !gone).map(|did| self.line(Look::CardReply, Sign::Check, did)),
        };
        block(Look::Card)
            .key(format!("card-{}", slot.id()))
            .press(Press::Open(slot.id().into()))
            .all(kind.map(|(sign, says)| self.line(Look::CardKind, sign, says).into()))
            .with(block(Look::CardTitle).with(words(card.map_or_else(|| asks.unwrap_or_default().to_owned(), |card| card.title.clone()))))
            .all((!said.is_empty()).then(|| block(Look::CardSaid).with(words(said)).into()))
            .all(answered.map(Into::into))
            .with(block(if at == Lane::Doing { Look::CardFootHeld } else { Look::CardFoot }).with(block(Look::CardWhen).with(words(foot))).all((times > 1).then(|| words(format!("×{times}")))))
    }

    /// What his reply that waits says.
    pub(super) fn reply_waits(&self, reply: &super::Reply) -> String {
        let language = self.language();
        if reply.pressed.as_deref() == Some(DELETE) { language.delete_waits().into() } else { language.reply_waits().replace("{}", &reply.answer) }
    }

    /// What stops an agent of this request, by its name when another of them works; None: nothing does.
    pub(super) fn paused(&self, card: &Card) -> Option<String> {
        let language = self.language();
        let held = |maker: &super::told::Maker| {
            let pause = maker.paused.as_ref()?;
            let since = pause.asked_at.map(seconds);
            // Agents wait some seconds for their turn all day.
            if since.is_some_and(|since| self.now - since < 60.0) {
                return None;
            }
            let since = since.map(|since| format!(" {} {}", language.since(), self.clock().short(since))).unwrap_or_default();
            Some(match pause.cause.as_deref()? {
                "place" => format!("{}{since}. {}", language.place_pc(), language.goes_alone()),
                "memory" => format!("{}{since}. {}", language.place_memory(), language.goes_alone()),
                "usage_limit" => format!("{}{since}. {}", language.place_limit(), language.goes_alone()),
                "login_lost" => language.place_login().into(),
                "no_model" => language.place_model().into(),
                _ => return None,
            })
        };
        let (at, says) = card.by.iter().enumerate().find_map(|(at, maker)| Some((at, held(maker)?)))?;
        Some(if card.by.iter().any(|maker| held(maker).is_none()) { format!("{} · {says}", called(&card.by[at], language)) } else { says })
    }
}

fn called(maker: &super::told::Maker, language: Language) -> &str {
    if language == Language::French && !maker.label_fr.is_empty() { &maker.label_fr } else { &maker.label }
}

/// Who works on it, each once.
pub(super) fn makers(card: &Card, language: Language) -> String {
    let mut names: Vec<&str> = Vec::new();
    for maker in &card.by {
        let name = called(maker, language);
        if !names.contains(&name) {
            names.push(name);
        }
    }
    names.join(", ")
}
