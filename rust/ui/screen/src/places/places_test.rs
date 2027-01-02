use serde_json::{from_value, json};

use super::told::{Cards, Replies, Requests};
use super::*;

/// 31 December 2026, 12:28 in Paris.
const NOW: f64 = 1_798_716_480.0;

fn ask(id: &str, state: &str, times: usize, day: u32) -> serde_json::Value {
    json!({"id": id, "title": format!("Request {id}"), "state": state, "last_asked": format!("2026-12-{day:02}T09:00:00Z"), "times": times})
}

fn wait(id: &str, what: &str, day: u32) -> serde_json::Value {
    json!({"id": id, "text": format!("Thing {id}"), "created_at": format!("2026-12-{day:02}T09:00:00Z"), "what": what, "project": {"id": "p", "name": "Garden"}, "press": "here"})
}

fn board(asks: &[serde_json::Value], waits: &[serde_json::Value]) -> Places {
    let mut places = Places { spot: Spot { project: Some(Project { id: "p".into(), name: "Garden".into() }), workspace: "w".into(), from: "run".into(), clock: 60, ..Spot::default() }, now: NOW, ..Places::default() };
    places.cards = Some(from_value::<Cards>(json!({ "asks": asks })).unwrap().asks);
    places.waits(from_value(json!(waits)).unwrap());
    places
}

fn stand(places: &Places) -> [Vec<&str>; 4] {
    places.lanes().map(|lane| lane.iter().map(Slot::id).collect())
}

fn text(node: &Node) -> String {
    match node {
        Node::Block(block) => said(block),
        Node::Words(runs) => runs.iter().map(|run| run.text.as_str()).collect(),
        _ => String::new(),
    }
}

fn said(block: &Block) -> String {
    block.kids.iter().map(text).filter(|text| !text.is_empty()).collect::<Vec<_>>().join(" | ")
}

fn part(places: &Places, part: Part) -> String {
    places.part(part).iter().map(said).collect::<Vec<_>>().join("\n")
}

#[test]
fn each_request_stands_in_its_column_the_most_asked_first_and_the_last_done_first() {
    let all = [ask("a", "not_started", 2, 20), ask("b", "not_shipped", 9, 3), ask("c", "building", 1, 4), ask("d", "live", 1, 5), ask("e", "closed", 7, 6), ask("f", "blocked", 1, 7), ask("g", "not_started", 2, 21), ask("h", "a_new_one", 1, 1)];
    let mut places = board(&all, &[wait("n", "news", 30), json!({"id": "q", "text": "Sign it", "ask": "a", "what": "question", "created_at": "2026-12-31T09:00:00Z", "project": {"id": "p", "name": "Garden"}}), json!({"id": "other", "text": "x", "created_at": "2026-12-31T09:00:00Z", "project": {"id": "o", "name": "Other"}})]);
    // A thing that serves a request stands as that request's card; another project's stands nowhere here.
    assert_eq!(stand(&places), [vec!["n", "a", "f"], vec!["b", "g", "h"], vec!["c"], vec!["e", "d"]]);
    // Dealt with, it is his agents' again; from here, it stays where he dealt with it.
    let dealt: Replies = from_value(json!({"replies": [], "dealt": {"f": "2026-12-30T10:00:00Z"}})).unwrap();
    places.dealt = dealt.dealt.clone();
    assert_eq!(stand(&places)[1], ["b", "g", "f", "h"]);
    places.dealt.clear();
    places.settles();
    places.dealt = dealt.dealt;
    assert_eq!(stand(&places)[0], ["n", "a", "f"]);
}

#[test]
fn no_card_moves_while_the_board_is_open_and_one_that_comes_stands_last() {
    let mut places = board(&[ask("a", "not_started", 1, 1), ask("b", "not_started", 2, 2)], &[]);
    assert_eq!(stand(&places)[1], ["b", "a"]);
    places.settles();
    places.cards = Some(from_value::<Cards>(json!({"asks": [ask("a", "not_started", 5, 9), ask("b", "building", 2, 2), ask("c", "not_started", 9, 9), ask("d", "not_started", 1, 1)]})).unwrap().asks);
    assert_eq!(stand(&places), [vec![], vec!["a", "c", "d"], vec!["b"], vec![]]);
}

#[test]
fn a_card_says_where_it_stands_who_works_what_stops_them_and_how_often_he_asked() {
    let mut works = ask("c", "building", 18, 30);
    works["by"] = json!([{"label": "App engineer", "label_fr": "Ingénieur appli"}, {"label": "Backend engineer", "label_fr": "Ingénieur backend"}, {"label": "App engineer", "label_fr": "Ingénieur appli"}]);
    let mut ended = ask("d", "live", 1, 5);
    ended["since"] = json!("2026-12-31T10:20:00Z");
    ended["done"] = json!("It is there.");
    let mut places = board(&[works.clone(), ended], &[]);
    let read = part(&places, Part::Rows);
    for held in ["Tableau", "Pour vous | 0", "Pas commencé | 0", "En cours | 1", "Fait | 1", "Rien", "Request c | Ingénieur appli, Ingénieur backend | 30 déc. | ×18", "Request d | It is there. | Livré · 11:20"] {
        assert!(read.contains(held), "{held}\n{read}");
    }
    works["by"][1]["paused"] = json!({"what": "place", "cause": "place", "asked_at": "2026-12-31T10:00:00Z"});
    places.cards = Some(from_value::<Cards>(json!({ "asks": [works] })).unwrap().asks);
    assert!(part(&places, Part::Rows).contains("Ingénieur backend · Attend une place sur le PC depuis 11:00. Reprend seul. Rien à faire."));
    let bare = part(&board(&[], &[]), Part::Rows);
    assert!(bare.contains("Chaque demande devient une carte ici.") && !bare.contains("Rien"), "{bare}");
    // A column that holds nothing takes its title's room alone on a phone; the one that says what a board is for keeps its own.
    let lanes = |places: &Places| places.board().kids.iter().map(|lane| matches!(lane, Node::Block(lane) if lane.look == Look::LaneBare)).collect::<Vec<_>>();
    assert_eq!((lanes(&places), lanes(&board(&[], &[]))), (vec![true, true, false, true], vec![false, true, true, true]));
    assert_eq!((Look::LaneBare.style(false).own, Look::LaneBare.style(false).column, Look::LaneBare.style(true)), (true, false, Look::Lane.style(true)));
}

#[test]
fn a_column_shows_its_first_cards_then_all_of_them_when_he_asks() {
    let many: Vec<_> = (0..25).map(|at| ask(&format!("a{at}"), "closed", 1, 1 + at % 28)).collect();
    let mut places = board(&many, &[]);
    let cards = |places: &Places| part(places, Part::Rows).matches("Request").count();
    assert!(cards(&places) == 20 && part(&places, Part::Rows).contains("5 autres"));
    places.whole.push(3);
    assert!(cards(&places) == 25 && !part(&places, Part::Rows).contains("autres"));
}

#[test]
fn an_opened_request_says_his_words_where_it_stands_and_his_reply_that_waits() {
    let mut places = board(&[ask("a", "blocked", 2, 7)], &[]);
    places.open = Some("a".into());
    assert!(part(&places, Part::Over).contains("Vos mots arrivent"));
    assert_eq!((places.answers(), places.part(Part::Dock).len()), (Some("a"), 2));
    places.request = from_value::<Requests>(json!({"asks": [{"id": "a", "title": "Request a", "raised": [{"at": "2026-12-01T09:00:00Z", "words": "First words"}, {"at": "2026-12-31T09:00:00Z", "words": "Last **words**", "conversation": "session:x"}]}]})).unwrap().asks.pop();
    let read = part(&places, Part::Over);
    assert!(read.contains("Last words") && read.contains("10:00") && read.contains("déjà demandé une fois") && !read.contains("First"), "{read}");
    assert!(places.part(Part::Over).iter().flat_map(|row| &row.kids).any(|kid| matches!(kid, Node::Block(key) if key.goes.as_deref() == Some("/c/session%3Ax"))));
    places.past = true;
    assert!(part(&places, Part::Over).contains("First words"));
    // His reply waits: no box until he changes it.
    places.replies = from_value::<Replies>(json!({"replies": [{"ask": "a", "answer": "Do it", "left_at": null}]})).unwrap().replies;
    assert!(part(&places, Part::Over).contains("Do it") && places.answers().is_none() && part(&places, Part::Rows).contains("attend votre prochain message : Do it"));
    places.changes = true;
    assert_eq!(places.answers(), Some("a"));
}

#[test]
fn a_thing_that_waits_is_answered_once_and_says_so_where_it_stood() {
    let mut first = wait("q", "question", 30);
    first["answers"] = json!([{"key": "yes", "label": "Yes"}, {"key": "no", "label": "No"}]);
    first["own_words"] = json!(true);
    let mut places = board(&[], &[first, wait("n", "news", 29)]);
    places.spot.list = List::Waits;
    let list = part(&places, Part::Rows);
    assert!(list.contains("Garden · À faire") && list.contains("Yes | No"), "{list}");
    assert!(places.gives("q", Some("maybe"), None).is_none() && places.gives("gone", Some("yes"), None).is_none() && places.gives("q", None, Some("  ")).is_none());
    places.open = Some("q".into());
    assert_eq!(places.answers(), Some("q"));
    assert_eq!(places.gives("q", Some("yes"), None).map(|given| given.stands), Some(Leaves::Soon));
    assert!(places.gives("q", Some("no"), None).is_none() && places.answers().is_none());
    assert!(part(&places, Part::Rows).contains("Vous avez répondu : Yes | Annuler"));
    // Read again without it, it stays where it stood; one that did not leave is asked again.
    places.waits(from_value(json!([wait("n", "news", 29)])).unwrap());
    assert_eq!(places.waits.iter().flatten().map(|one| one.id.as_str()).collect::<Vec<_>>(), ["n", "q"]);
    places.given_stands("q", Leaves::Failed);
    assert!(part(&places, Part::Over).contains("Yes") && part(&places, Part::Dock).contains("n’est pas partie"));
}

#[test]
fn a_link_goes_where_this_app_or_a_site_is_never_elsewhere() {
    let mut places = board(&[], &[]);
    places.spot.root = "/app".into();
    for (link, goes) in [("#chat?run=1", Some("/app/#chat?run=1")), ("/v1/a.png", Some("/app/v1/a.png")), ("https://example.org/x", Some("https://example.org/x")), ("//example.org/x", None), ("javascript:alert(1)", None), ("data:text/html,x", None)] {
        assert_eq!(places.address(link).as_deref(), goes, "{link}");
    }
}

#[test]
fn his_projects_stand_by_day_then_name_each_on_its_conversation_and_what_is_in_none_opens_over_them() {
    let mut places = Places { spot: Spot { list: List::Projects, root: "/app".into(), clock: 60, ..Spot::default() }, now: NOW, ..Places::default() };
    assert_eq!((places.ready(), part(&places, Part::Rows).as_str()), (false, "Vos projets arrivent"));
    places.projects = Some(from_value(json!([
        {"id": "a", "name": "Shop", "colour": "red", "last_activity_at": "2026-12-31T08:00:00Z"},
        {"id": "b", "name": "Garden", "colour": "of tomorrow", "last_activity_at": "2026-12-31T11:28:00Z"},
        {"id": "c", "name": "New"},
        {"id": "d", "name": "Old", "last_activity_at": "2026-12-07T10:00:00Z"},
    ])).unwrap());
    // Without his conversations yet, each opens on the page that knows them.
    let goes = |places: &Places| places.part(Part::Rows).iter().filter_map(|row| row.goes.clone()).collect::<Vec<_>>();
    assert_eq!(goes(&places), ["b", "a", "d", "c"].map(|id| format!("/app/#chat?project={id}")));
    assert_eq!(part(&places, Part::Rows).lines().last(), Some("NW | New | Rien demandé pour l’instant"));
    let row = |run: &str, projects: serde_json::Value, more: serde_json::Value| {
        let mut row = json!({"run_id": run, "title": format!("Talk {run}"), "state": "done", "updated_at": "2026-12-31T11:28:00Z", "projects": projects});
        row.as_object_mut().unwrap().extend(more.as_object().unwrap().clone());
        row
    };
    places.rows = Some(from_value(json!([
        row("s/1", json!(["a"]), json!({"listed": "working", "agents": 3, "machine_name": "desk"})),
        row("asked", json!(["a"]), json!({"by_agents": true, "updated_at": "2026-12-31T11:29:00Z"})),
        row("later", json!(["b"]), json!({"updated_at": "2026-12-31T11:29:00Z"})),
        row("ongoing", json!(["b"]), json!({"state": "lost", "listed": "a new one", "parts": [{"run_id": "later"}]})),
        row("alone", json!([]), json!({"ended_why": "usage_limit"})),
        row("theirs", json!([]), json!({"by_agents": true})),
    ])).unwrap());
    places.waits(from_value(json!([{"id": "q", "text": "Which?", "what": "question", "created_at": "2026-12-31T09:00:00Z", "project": {"id": "d", "name": "Old"}}, {"id": "n", "text": "Told", "what": "news", "created_at": "2026-12-31T09:00:00Z", "project": {"id": "a", "name": "Shop"}}])).unwrap());
    assert_eq!(goes(&places), ["/app/c/ongoing", "/app/c/s%2F1", "/app/#chat?project=d", "/app/#chat?project=c"]);
    let rows = part(&places, Part::Rows);
    assert_eq!(rows.lines().collect::<Vec<_>>(), [
        "GR | Garden | à l’instant", "SH | Shop | à l’instant | 3 tâches | desk | En cours", "OL | Old | 7 déc. | 1 à faire", "NW | New | Rien demandé pour l’instant", "Sans projet | 1 conversation",
    ]);
    assert!(places.part(Part::Over).is_empty() && places.answers().is_none());
    places.open = Some("loose".into());
    assert_eq!(part(&places, Part::Over), "Sans projet\nTalk alone | à l’instant | Limite d’usage atteinte");
    let bar = places.part(Part::Bar);
    assert_eq!((bar.len(), said(&bar[0]).as_str(), bar[0].press.clone()), (5, "Retour", Some(Press::Shut)));
}

#[test]
fn the_address_a_list_gives_names_that_list_again() {
    let spot = Spot { project: Some(Project { id: "p/1é".into(), name: "Garden".into() }), from: "session:a/b".into(), ..Spot::default() };
    assert_eq!(Spot::named(spot.list(List::Board).trim_start_matches('/')), Some((List::Board, Some("p/1é".into()), "session:a/b".into())));
    assert_eq!(Spot::named(spot.list(List::Waits).trim_start_matches('/')), Some((List::Waits, None, "session:a/b".into())));
    assert_eq!(Spot::named(spot.list(List::Projects).trim_start_matches('/')), Some((List::Projects, None, String::new())));
    assert_eq!(Spot::named("y/p"), Some((List::Waits, Some("p".into()), String::new())));
    // No list: the board of every project, a longer address, another page.
    for place in ["b/all", "b/", "y/", "p/x", "b/p/more", "c/run", "#chat?project=*", ""] {
        assert_eq!(Spot::named(place), None, "{place}");
    }
}

#[test]
fn what_holds_the_list_of_projects_draws_the_places_of_the_app_in_its_stead() {
    let places = |held| Places { spot: Spot { list: List::Projects, held, ..Spot::default() }, now: NOW, ..Places::default() };
    let keys = |places: &Places| places.part(Part::Head)[0].kids.iter().filter(|kid| matches!(kid, Node::Block(block) if block.look == Look::HeadKey || block.look == Look::HeadKeyLit)).count();
    assert_eq!((keys(&places(false)), keys(&places(true))), (5, 0));
    // On a phone its keys are the list's own, as everywhere.
    assert_eq!(places(true).part(Part::Bar).len(), 5);
}
