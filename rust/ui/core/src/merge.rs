//! A run's lines, however its reads handed them over: each once, by its name (`TranscriptItem::id`), its newest writing in
//! its place; an answer given again takes the place of the one it `replaces`, once whole. Names alone are compared, never a
//! time, a length or words: the server names every line from the run's record. Pure: tested apart from any read.

use std::collections::{HashMap, HashSet};

use crate::api::TranscriptItem;

/// Where a page stands against the lines held.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Side {
    /// What was written since, or the newest page read again.
    Below,
    /// An older page.
    Above,
}

/// `incoming`, a read past what is held, put into `held`.
pub fn append(held: &mut Vec<TranscriptItem>, incoming: Vec<TranscriptItem>) {
    if !incoming.is_empty() {
        put(held, incoming, Side::Below);
    }
}

/// A whole page read cold: the same rules within it.
pub fn tidy(lines: Vec<TranscriptItem>) -> Vec<TranscriptItem> {
    let mut held = Vec::new();
    append(&mut held, lines);
    held
}

/// `older`, the page just before what is held, put above it; how many lines now stand above the first one held.
pub fn prepend(held: &mut Vec<TranscriptItem>, older: Vec<TranscriptItem>) -> usize {
    if older.is_empty() {
        return 0;
    }
    let first = held.first().map(|line| line.id.clone());
    put(held, older, Side::Above);
    first.map_or(held.len(), |first| held.iter().position(|line| line.id == first).unwrap_or(0))
}

/// `page` put into `held` in the record's order: a line held keeps its place, one not held follows the held line it follows
/// in the page.
fn put(held: &mut Vec<TranscriptItem>, page: Vec<TranscriptItem>, side: Side) {
    let own: Vec<String> = held.iter().map(|line| line.id.clone()).collect();
    let known: HashSet<String> = own.iter().cloned().collect();
    let mut lines: HashMap<String, TranscriptItem> = held.drain(..).map(|line| (line.id.clone(), line)).collect();
    let (mut leading, mut news) = (Vec::new(), HashMap::<String, Vec<String>>::new());
    let (mut follows, mut meeting) = (None::<String>, None::<String>);
    let mut met = Vec::new();
    for line in page.into_iter().map(TranscriptItem::named) {
        let id = line.id.clone();
        let was = lines.get(&id).map(|was| was.version);
        if was.is_none_or(|was| line.version > was) {
            lines.insert(id.clone(), line);
        }
        if known.contains(&id) {
            meeting.get_or_insert_with(|| id.clone());
            met.push(id.clone());
            follows = Some(id);
        } else if was.is_none() {
            match &follows {
                Some(before) => news.entry(before.clone()).or_default().push(id),
                None => leading.push(id),
            }
        }
    }
    let mut order = Vec::with_capacity(lines.len());
    let opens = side == Side::Above || meeting.is_some() && meeting.as_ref() == own.first();
    if opens {
        order.append(&mut leading);
    }
    if side == Side::Above {
        for id in own {
            let after = news.remove(&id).unwrap_or_default();
            order.push(id);
            order.extend(after);
        }
    } else {
        order.extend(own);
        order.append(&mut leading);
        for id in met {
            order.extend(news.remove(&id).unwrap_or_default());
        }
    }
    *held = standing(order.into_iter().filter_map(|id| lines.remove(&id)).collect());
}

/// The lines that stand: of all those giving one answer (`replaces`), the last; none still being written, the answer sent
/// back standing until then.
fn standing(lines: Vec<TranscriptItem>) -> Vec<TranscriptItem> {
    let mut shown: Vec<TranscriptItem> = lines.into_iter().filter(|line| line.replaces.is_empty() || !line.writing).collect();
    let given: HashMap<String, String> = shown.iter().filter(|line| !line.replaces.is_empty()).map(|line| (line.id.clone(), line.replaces.clone())).collect();
    if given.is_empty() {
        return shown;
    }
    let root = |id: &str| {
        let (mut at, mut met) = (id, HashSet::new());
        while let Some(first) = given.get(at).filter(|_| met.insert(at)) {
            at = first;
        }
        at.to_owned()
    };
    let (mut last, mut gone) = (HashMap::<String, String>::new(), HashSet::new());
    for line in shown.iter_mut().filter(|line| !line.replaces.is_empty()) {
        // Each names the first of them, so one read later (a page above) gives way too.
        line.replaces = root(&line.id);
        gone.insert(line.replaces.clone());
        gone.extend(last.insert(line.replaces.clone(), line.id.clone()));
    }
    shown.retain(|line| !gone.contains(&line.id));
    shown
}

#[cfg(test)]
#[path = "merge_test.rs"]
mod tests;
