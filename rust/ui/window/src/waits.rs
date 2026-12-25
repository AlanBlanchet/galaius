//! What waits on him: every project's on one page, one project's beside its conversation. An item is one line that opens
//! whole; its round key throws it away.

use chrono::Utc;
use galaius_ui_core::api::Conversation;
use galaius_ui_core::lists::{Answered, Listed as _, Named, Waiting};
use gpui_kit::assets::IconName;
use gpui_kit::prelude::*;
use gpui_kit::*;

use crate::board::Press;
use crate::kit::{Drawn, Pressed as _};
use crate::opened::{kind, DELETE};
use crate::view::{ago, error_words, plain, Galaius};
use crate::words::{fill, Words as _};

/// The news beside a conversation, until he asks for every one.
const NEWS: usize = 3;
/// The widest a line is on the page, and its kind's column.
const LINE: f32 = 680.0;
const KIND: f32 = 144.0;

/// The mark of an item's kind.
pub(crate) fn sign(item: &Waiting) -> IconName {
    match item.what.as_str() {
        "mail" | "send" => IconName::Mail,
        "signature" => IconName::SquarePen,
        "failure" | "pc" | "money" => IconName::TriangleAlert,
        "news" => IconName::Info,
        "access" => IconName::KeyRound,
        _ if item.asks() => IconName::CircleQuestionMark,
        _ => IconName::Check,
    }
}

impl Galaius {
    /// Everything that waits on him: a group per project, those of none after them, and the news of all of them last.
    pub(crate) fn waits_page(&self, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let feed = self.waiting.read(cx);
        let (known, aged, items, error) = (feed.known(), feed.aged(), feed.rows().to_vec(), feed.error().cloned());
        let (asked, news): (Vec<Waiting>, Vec<Waiting>) = items.into_iter().partition(|item| item.waits());
        let mut groups: Vec<(Option<Named>, Vec<Waiting>)> = Vec::new();
        for item in asked {
            match groups.iter_mut().find(|(project, _)| project.as_ref().map(|project| &project.id) == item.project.as_ref().map(|project| &project.id)) {
                Some((_, held)) => held.push(item),
                None => groups.push((item.project.clone(), vec![item])),
            }
        }
        groups.sort_by_key(|(project, _)| project.is_none());
        let empty = groups.is_empty() && news.is_empty();
        let head = |words: String| div().line_height(size.small_line).font_weight(FontWeight::SEMIBOLD).text_color(colour.text_weak).child(words);
        let mut at = 0;
        let groups: Vec<_> = groups
            .into_iter()
            .map(|(project, items)| {
                let count = items.len();
                let name = head(project.as_ref().map_or_else(|| language.without_project().to_owned(), |project| project.name.clone()));
                let named = div().id(SharedString::from(format!("group-{}", project.as_ref().map(|project| project.id.as_str()).unwrap_or_default()))).child(name);
                let named = match project {
                    Some(project) => named.hover(move |style| style.text_color(colour.text_strong)).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| view.enter(project.clone(), cx))),
                    None => named,
                };
                let chip = div().h(px(24.0)).min_w(px(24.0)).px(size.s8).rounded(size.radius_control).flex().items_center().justify_center().bg(colour.primary).text_color(colour.on_primary).font_weight(FontWeight::SEMIBOLD).child(count.to_string());
                div().flex().flex_col().child(div().pb(px(4.0)).flex().items_center().gap(size.s8).child(named).child(chip)).children(items.iter().map(|item| {
                    at += 1;
                    self.wait_line(at, item, kind(item, language).to_owned(), cx)
                }))
            })
            .collect();
        let told = (!news.is_empty()).then(|| {
            div().flex().flex_col().child(div().pb(size.s8).child(head(language.news_of_all().into()))).children(news.iter().map(|item| {
                at += 1;
                let from = item.project.as_ref().map_or_else(|| language.without_project().to_owned(), |project| project.name.clone());
                self.wait_line(at, item, from, cx)
            }))
        });
        let edge = size.s16;
        div()
            .id("waits")
            .flex_1()
            .min_h_0()
            .overflow_y_scroll()
            .child(
                div()
                    .w_full()
                    .max_w(px(LINE) + edge * 2.0)
                    .px(edge)
                    .pt(size.s24)
                    .pb(size.s24)
                    .flex()
                    .flex_col()
                    .gap(size.s16)
                    .child(div().font_family(self.theme.heading_font.clone()).text_size(size.heading).line_height(size.heading_line).font_weight(FontWeight::MEDIUM).text_color(colour.text_strong).flex().items_center().gap(size.s12).child(language.for_you()).children((aged && error.is_none() && self.late(cx)).then(|| self.updating("waits-updating", language))))
                    .children(error.as_ref().map(|error| self.unread("waits-error", fill(language.not_updated(), error_words(error, false, language)), language, cx.listener(|view, _: &ClickEvent, _, cx| view.ask_again(cx)))))
                    .when(!known && error.is_none(), |page| page.child(self.places(36.0)))
                    .when(known && empty, |page| page.child(div().text_color(colour.text_weak).child(language.nothing_waits())))
                    .children(groups)
                    .children(told),
            )
            .into_any_element()
    }

    /// One item: its kind, what it says, since when, and the key that throws it away.
    fn wait_line(&self, at: usize, item: &Waiting, first: String, cx: &mut Context<Self>) -> impl IntoElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let (opened, thrown) = (item.clone(), item.id.clone());
        let when = ago(item.created_at, Utc::now(), language);
        let sign = div().flex().items_center().gap(size.s4).text_size(size.caption).line_height(px(18.0)).font_weight(FontWeight::SEMIBOLD).text_color(colour.primary_text).child(self.icon(sign(item), 16.0, colour.primary_text)).child(div().min_w_0().truncate().child(first));
        let words = div().text_color(colour.text_strong).line_height(px(18.0)).line_clamp(2).text_ellipsis().child(plain(item.line()));
        let when = div().flex_none().text_size(size.caption).line_height(px(18.0)).text_color(colour.text_weak).child(when);
        div()
            .id(("wait", at))
            .group("wait")
            .w_full()
            .min_h(size.s32)
            .py(px(3.0))
            .flex()
            .items_center()
            .gap(size.s4)
            .on_press(cx.listener(move |view, _: &ClickEvent, window, cx| view.lead(Press::Read(Box::new(opened.clone())), String::new(), window, cx)))
            .child(if self.phone {
                div().flex_1().min_w_0().flex().flex_col().gap(px(2.0)).child(div().flex().child(sign.flex_1().min_w_0()).child(when)).child(words.group_hover("wait", |style| style.underline()))
            } else {
                div().flex_1().min_w_0().flex().items_start().child(sign.flex_none().w(px(KIND)).pr(size.s8)).child(words.flex_1().min_w_0().group_hover("wait", |style| style.underline())).child(when.pl(size.s16))
            })
            .child(self.bin(("throw", at), language.delete()).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| {
                cx.stop_propagation();
                view.throw(thrown.clone(), cx);
            })))
    }

    /// What waits on him in what is open, beside it.
    pub(crate) fn waits_side(&self, project: Option<&str>, open: Option<&Conversation>, cx: &mut Context<Self>) -> AnyElement {
        let (size, colour, language) = (self.theme.size, self.theme.colour, self.language);
        let feed = self.waiting.read(cx);
        let its = |item: &&Waiting| match (project, &item.project) {
            (Some(id), Some(named)) => named.id == id,
            (None, None) => open.is_some_and(|open| item.anchor.as_ref().is_some_and(|anchor| open.is(&anchor.run))),
            _ => false,
        };
        let (asked, news): (Vec<Waiting>, Vec<Waiting>) = feed.rows().iter().filter(its).cloned().partition(|item| item.waits());
        let known = feed.known();
        let hidden = if self.beside.every_news { 0 } else { news.len().saturating_sub(NEWS) };
        let empty = asked.is_empty() && news.is_empty();
        let items: Vec<Waiting> = asked.into_iter().chain(news.into_iter().rev().skip(hidden).rev()).collect();
        let lines: Vec<_> = items
            .iter()
            .enumerate()
            .map(|(at, item)| {
                let (opened, thrown) = (item.clone(), item.id.clone());
                div()
                    .id(("side-wait", at))
                    .group("side-wait")
                    .w_full()
                    .flex()
                    .items_center()
                    .on_press(cx.listener(move |view, _: &ClickEvent, window, cx| view.lead(Press::Read(Box::new(opened.clone())), String::new(), window, cx)))
                    .child(
                        div()
                            .flex_1()
                            .min_w_0()
                            .line_height(px(18.0))
                            .child(
                                div()
                                    .flex()
                                    .items_center()
                                    .gap(size.s4)
                                    .text_size(size.caption)
                                    .child(self.icon(sign(item), 16.0, colour.primary_text))
                                    .child(div().flex_1().min_w_0().truncate().font_weight(FontWeight::SEMIBOLD).text_color(colour.primary_text).child(kind(item, language)))
                                    .child(div().flex_none().text_color(colour.text_weak).child(ago(item.created_at, Utc::now(), language))),
                            )
                            .child(div().text_color(colour.text_strong).line_clamp(2).text_ellipsis().group_hover("side-wait", |style| style.underline()).child(plain(&item.side_line()))),
                    )
                    .child(self.bin(("side-throw", at), language.delete()).on_press(cx.listener(move |view, _: &ClickEvent, _, cx| {
                        cx.stop_propagation();
                        view.throw(thrown.clone(), cx);
                    })))
            })
            .collect();
        div()
            .id("side-waits")
            .size_full()
            .overflow_y_scroll()
            .flex()
            .flex_col()
            .gap(size.s16)
            .child(self.side_title(language.for_you(), None))
            .when(known && empty, |side| side.child(div().text_color(colour.text_weak).child(language.nothing_waits())))
            .children(lines)
            .when(hidden > 0, |side| {
                side.child(div().flex().child(self.link("more-news", fill(language.more(), hidden)).on_press(cx.listener(|view, _: &ClickEvent, _, cx| {
                    view.beside.every_news = true;
                    cx.notify();
                }))))
            })
            .into_any_element()
    }

    /// The title of what stands beside a conversation.
    pub(crate) fn side_title(&self, words: &'static str, note: Option<String>) -> Div {
        let (size, colour) = (self.theme.size, self.theme.colour);
        div().flex_none().flex().items_center().text_color(colour.text_weak).line_height(size.small_line).child(div().flex_1().child(words)).children(note)
    }

    /// Item `id` thrown away, on every device of his.
    pub(crate) fn throw(&mut self, id: String, cx: &mut Context<Self>) {
        let Some(reads) = self.reads.clone() else { return };
        let sent = reads.ask(Answered { id: id.clone(), key: Some(DELETE.into()), text: None, workspace: reads.workspace().to_owned() });
        let waiting = self.waiting.clone();
        waiting.update(cx, |waiting, cx| waiting.leaves(&id, cx));
        cx.spawn(async move |_, cx| {
            let sent = sent.await;
            waiting.update(cx, |waiting, cx| match sent {
                Err(error) if error.status() != Some(404) => waiting.stays(&id, error, cx),
                _ => waiting.settled(&id, cx),
            });
        })
        .detach();
    }
}
