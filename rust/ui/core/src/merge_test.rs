//! `merge`'s tests: the live cases visual-critic 7595fe80 saw doubled or cut (round 3), and each rule on its own.

use super::{append, prepend, tidy};
use crate::api::{ItemKind, TranscriptItem};

fn item(at: f64, kind: ItemKind, text: &str) -> TranscriptItem {
    TranscriptItem { at, kind, text: text.into(), tool: None, input: String::new(), message_id: None, media: Vec::new() }
}

fn texts(lines: &[TranscriptItem]) -> Vec<(ItemKind, &str)> {
    lines.iter().map(|line| (line.kind, line.text.as_str())).collect()
}

#[test]
fn words_still_being_written_grow_one_line_never_stack() {
    // A cut draft, then its whole words at the same instant, arriving in two reads.
    let mut held = vec![item(1.0, ItemKind::Said, "Troisième test."), item(2.0, ItemKind::Said, "Appel 1 sur 14, dans le dossier `son")];
    append(&mut held, vec![item(2.0, ItemKind::Said, "Appel 1 sur 14, dans le dossier `sonde`.")]);
    assert_eq!(texts(&held), [(ItemKind::Said, "Troisième test."), (ItemKind::Said, "Appel 1 sur 14, dans le dossier `sonde`.")]);
    // The draft and its whole words in one read, and in a cold page.
    let mut held = vec![item(1.0, ItemKind::Sent, "Va")];
    append(&mut held, vec![item(2.0, ItemKind::Said, "Troisième"), item(2.0, ItemKind::Said, "Troisième test : 14 appels."), item(3.0, ItemKind::Step, "ls")]);
    assert_eq!(texts(&held), [(ItemKind::Sent, "Va"), (ItemKind::Said, "Troisième test : 14 appels."), (ItemKind::Step, "ls")]);
    let page = tidy(vec![item(2.0, ItemKind::Said, "Troisième"), item(2.0, ItemKind::Said, "Troisième test : 14 appels.")]);
    assert_eq!(texts(&page), [(ItemKind::Said, "Troisième test : 14 appels.")]);
    // The whole words come back as the agent's headline (`stated`): its draft folds into it too (the critic's run).
    let page = tidy(vec![item(2.0, ItemKind::Said, "Troisième test"), item(2.0, ItemKind::Stated, "Troisième test d'affichage.")]);
    assert_eq!(texts(&page), [(ItemKind::Stated, "Troisième test d'affichage.")]);
    // Two different lines at one instant both stay; a later line starting with an earlier one's words too.
    let page = tidy(vec![item(2.0, ItemKind::Said, "Un"), item(2.0, ItemKind::Said, "Deux"), item(3.0, ItemKind::Said, "Deux et trois")]);
    assert_eq!(page.len(), 3);
}

#[test]
fn an_answer_said_then_ended_on_is_said_once_as_the_answer() {
    let mut held = vec![item(5.0, ItemKind::Said, "FIN3")];
    append(&mut held, vec![item(6.0, ItemKind::Final, "FIN3")]);
    assert_eq!(texts(&held), [(ItemKind::Final, "FIN3")]);
    // In one read, or a cold page.
    assert_eq!(texts(&tidy(vec![item(5.0, ItemKind::Said, "FIN3"), item(6.0, ItemKind::Final, "FIN3")])), [(ItemKind::Final, "FIN3")]);
    // A different last word stays beside the answer.
    assert_eq!(tidy(vec![item(5.0, ItemKind::Said, "Presque"), item(6.0, ItemKind::Final, "FIN3")]).len(), 2);
}

#[test]
fn a_line_read_again_is_left_out() {
    let mut held = vec![item(1.0, ItemKind::Said, "Un"), item(2.0, ItemKind::Step, "ls")];
    // The boundary line handed back with a new one; an older line read again.
    append(&mut held, vec![item(1.0, ItemKind::Said, "Un"), item(2.0, ItemKind::Step, "ls"), item(3.0, ItemKind::Said, "Trois")]);
    assert_eq!(texts(&held), [(ItemKind::Said, "Un"), (ItemKind::Step, "ls"), (ItemKind::Said, "Trois")]);
    // His message read again, even restamped, by its id and words; the same words sent again with another id stay.
    let mut sent = item(4.0, ItemKind::Sent, "Encore");
    sent.message_id = Some("m1".into());
    let mut held = vec![sent.clone()];
    let mut again = sent.clone();
    again.at = 9.0;
    let mut other = sent.clone();
    other.message_id = Some("m2".into());
    append(&mut held, vec![again, other]);
    assert_eq!(held.len(), 2);
    // A step its PC stamped a few ms before the line held last, read in the next read: kept (the critic's 25-call run).
    let mut held = vec![item(5.793, ItemKind::Said, "Appel 25 sur 25.")];
    append(&mut held, vec![item(5.785, ItemKind::Step, "ls"), item(9.0, ItemKind::Final, "Fait.")]);
    assert_eq!(held.len(), 3);
    // Nothing new: nothing changes.
    let before = held.clone();
    append(&mut held, Vec::new());
    assert_eq!(held, before);
}

#[test]
fn a_block_its_pc_read_back_is_shown_once() {
    // Two lines or more at one instant repeating the block before them word for word: a read-back.
    let block = [item(7.0, ItemKind::Said, "Repris"), item(7.0, ItemKind::Step, "ls")];
    let mut held = vec![item(1.0, ItemKind::Sent, "Va"), block[0].clone(), block[1].clone()];
    let mut back = block.to_vec();
    back.iter_mut().for_each(|line| line.at = 8.0);
    // Past the dedupe by instant (later), caught as a block.
    held.extend(back.clone());
    let held = tidy(held);
    assert_eq!(held.len(), 3);
    // His message between them: kept (an answer repeated after his message is a new answer).
    let lines = vec![block[0].clone(), block[1].clone(), item(7.5, ItemKind::Sent, "Encore"), back[0].clone(), back[1].clone()];
    assert_eq!(tidy(lines).len(), 5);
}

#[test]
fn an_older_page_put_above_folds_its_drafts_and_its_seam() {
    // Its own draft, and a draft whose whole words open what is held (the critic's stray « Troisième test » line).
    let mut held = vec![item(3.0, ItemKind::Said, "Troisième test : 14 appels."), item(4.0, ItemKind::Step, "ls")];
    let older = vec![item(1.0, ItemKind::Said, "Appel"), item(1.0, ItemKind::Said, "Appel 1."), item(3.0, ItemKind::Said, "Troisième")];
    assert_eq!(prepend(&mut held, older), 1);
    assert_eq!(texts(&held), [(ItemKind::Said, "Appel 1."), (ItemKind::Said, "Troisième test : 14 appels."), (ItemKind::Step, "ls")]);
    // The draft at the page's end, its whole words held as the headline (a draft of a headline is one too).
    for draft in [ItemKind::Said, ItemKind::Stated] {
        let mut held = vec![item(3.0, ItemKind::Stated, "Troisième test d'affichage.")];
        assert_eq!(prepend(&mut held, vec![item(3.0, draft, "Troisième test")]), 0);
    }
    // An answer said at the page's end and held as the answer: said once, the held line untouched.
    let mut held = vec![item(6.0, ItemKind::Final, "FIN")];
    assert_eq!(prepend(&mut held, vec![item(5.0, ItemKind::Sent, "Va"), item(5.5, ItemKind::Said, "FIN")]), 1);
    assert_eq!(texts(&held), [(ItemKind::Sent, "Va"), (ItemKind::Final, "FIN")]);
    // An empty page, or nothing held.
    assert_eq!(prepend(&mut held, Vec::new()), 0);
    let mut empty = Vec::new();
    assert_eq!(prepend(&mut empty, vec![item(1.0, ItemKind::Said, "Un")]), 1);
}

#[test]
fn a_cut_draft_of_the_answer_is_left_out_when_the_answer_comes() {
    // visual-critic 7c0953a5: « Aucun ` » streamed, then the whole answer as its card, the fragment staying above it.
    let mut held = vec![item(1.0, ItemKind::Sent, "Liste le dossier"), item(2.0, ItemKind::Said, "Aucun `")];
    append(&mut held, vec![item(3.0, ItemKind::Final, "Aucun `ls` à faire : le dossier est vide.")]);
    assert_eq!(texts(&held), vec![(ItemKind::Sent, "Liste le dossier"), (ItemKind::Final, "Aucun `ls` à faire : le dossier est vide.")]);
    // A whole earlier sentence the answer does not merely continue stays.
    let mut held = vec![item(2.0, ItemKind::Said, "Je regarde.")];
    append(&mut held, vec![item(3.0, ItemKind::Final, "Le dossier est vide.")]);
    assert_eq!(held.len(), 2);
}
