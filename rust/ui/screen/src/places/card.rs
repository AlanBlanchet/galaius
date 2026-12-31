//! One request of his, open over its board: what he asked, in his words, where it stands, and his reply. The reply waits
//! there for his next message: it starts nobody.

use galaius_ui_core::client::encode;

use super::told::{seconds, Card, Lane, Raise, Request, Stands};
use super::{ended, Places, DELETE};
use crate::look::Look;
use crate::node::{block, words, Block, Node, Press, Role};
use crate::prose;
use crate::sign::Sign;
use crate::words::Words as _;

impl Places {
    /// The request open, once it is read whole.
    fn whole(&self, id: &str) -> Option<&Request> {
        self.request.as_ref().filter(|request| request.id == id)
    }

    /// One time he asked it: his words, and when.
    fn raise(&self, at: usize, raise: &Raise) -> Block {
        block(Look::HisSaid).key(format!("raise-{at}")).with(block(Look::HisWordsAt).all(prose::read(&raise.words, true))).with(block(Look::When).with(words(self.clock().stamp(seconds(raise.at)))))
    }

    /// Where a request is seen at work, else where he said it last.
    fn seen_at(&self, request: &Request) -> Option<String> {
        let said = request.raised.iter().rev().find_map(|raise| raise.conversation.as_deref());
        request.evidence.as_ref().and_then(|evidence| evidence.conversation.as_deref()).or(said).map(|run| self.spot.conversation(run))
    }

    pub(super) fn card_open(&self, card: &Card) -> Vec<Block> {
        let (language, id) = (self.language(), card.id.as_str());
        let lane = [language.for_you(), language.todo(), language.doing(), language.done()][card.state.lane() as usize];
        let over = card.state.lane() == Lane::Done;
        let end = over.then(|| words(format!("{} · {}", ended(card, language), self.clock().stamp(seconds(card.since.unwrap_or(card.last_asked))))));
        let mut rows = vec![
            block(Look::OpenHead).key("where").with(block(Look::CardTitle).with(words(lane))).all(end),
            block(Look::OpenTitle).role(Role::Heading(2)).key("title").with(words(&card.title)),
        ];
        let who = super::board::makers(card, language);
        let stands = if card.state == Stands::Blocked { &card.blocked_on } else if card.done.is_empty() { &who } else { &card.done };
        if !stands.is_empty() {
            rows.push(block(Look::OpenSaid).key("stands").all(prose::read(stands, false)));
        }
        if let Some(paused) = self.paused(card).filter(|_| card.state == Stands::Building) {
            rows.push(block(Look::OpenSaid).key("paused").with(words(paused)));
        }
        let reply = self.reply(id);
        if let Some(at) = self.dealt.get(id).filter(|_| card.state == Stands::Blocked && reply.is_none_or(|reply| reply.pressed.as_deref() != Some(DELETE))) {
            rows.push(self.line(Look::CardReply, Sign::Check, language.dealt_with().replace("{}", &self.clock().short(seconds(*at)))).key("dealt"));
        }
        // His words, last asked; their room is there before they come.
        let whole = self.whole(id);
        match whole.map(|request| request.raised.last()) {
            None => rows.push(block(Look::Quiet).key("raise-0").with(words(language.your_words_come()))),
            Some(Some(last)) if last.words.trim() != card.title.trim() => rows.push(self.raise(0, last)),
            _ => {}
        }
        if let Some(reply) = reply.filter(|_| !self.changes) {
            rows.push(self.replied(id, reply));
        }
        if let Some(request) = whole {
            let before = request.raised.len().saturating_sub(1);
            let see = self.seen_at(request).map(|address| block(Look::OpenKey).goes(address).with(words(language.in_conversation())).into());
            let past = (before > 0).then(|| block(Look::OpenKeyBare).press(Press::Past).with(words(if before == 1 { language.asked_once().to_owned() } else { language.asked_often().replace("{}", &before.to_string()) })).into());
            rows.push(block(Look::OpenKeys).key("keys").all(see).all(past));
            if self.past {
                rows.extend(request.raised[..before].iter().rev().enumerate().map(|(at, raise)| self.raise(at + 1, raise)));
            }
        }
        rows
    }

    fn replied(&self, id: &str, reply: &super::Reply) -> Block {
        let language = self.language();
        let deletes = reply.pressed.as_deref() == Some(DELETE);
        let says = if deletes { language.deleted() } else { reply.answer.as_str() };
        let (sign, stands) = match reply.left_at {
            None => (Sign::Later, language.reply_reads().to_owned()),
            Some(at) => (Sign::Check, language.reply_left().replace("{}", &self.clock().stamp(seconds(at)))),
        };
        let keys = reply.left_at.is_none().then(|| {
            block(Look::OpenKeys)
                .all((!deletes).then(|| block(Look::OpenKey).press(Press::Change).with(words(language.reply_change())).into()))
                .with(block(Look::OpenKeyBare).press(Press::Drop(id.into())).with(words(language.take_back())))
                .into()
        });
        block(Look::Replied).key("reply").all((!says.is_empty()).then(|| block(Look::HisWordsAt).all(prose::read(says, true)).into())).with(self.line(Look::CardReply, sign, stands)).all(keys)
    }

    /// The address of a file or a page an item names: this app's own from its root, another site's whole.
    pub(super) fn address(&self, link: &str) -> Option<String> {
        if link.starts_with("https://") || link.starts_with("http://") {
            return Some(link.into());
        }
        // « #… » is a page of the app; « /v1/… » a file of its server.
        (link.starts_with('#') || (link.starts_with('/') && !link.starts_with("//"))).then(|| format!("{}{}{link}", self.spot.root, if link.starts_with('#') { "/" } else { "" }))
    }

    /// The conversation an item was said in.
    pub(super) fn said_in(&self, run: &str) -> Node {
        block(Look::OpenKey).goes(self.spot.conversation(run)).with(words(self.language().in_conversation())).into()
    }

    /// Where request `id` is read whole.
    pub fn asked_at(&self, id: &str) -> String {
        format!("/workspaces/{}/asks?ask={}", encode(&self.spot.workspace), encode(id))
    }
}
