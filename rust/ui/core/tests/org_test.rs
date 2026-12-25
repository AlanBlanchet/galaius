use galaius_ui_core::org::{amount, Chart, Usage};
use serde_json::{from_value, json};

/// The company, its owners, its admins, a group and the one inside it, which takes back a right given above.
fn chart() -> Chart {
    let right = |key: &str, family: &str| json!({ "key": key, "label": key, "description": "", "label_fr": key, "description_fr": "", "group": family, "scopes": ["company"] });
    let group = |id: &str, name: &str, kind: &str, parent: Option<&str>, rank: Option<u8>, gives: &[&str], withheld: &[&str]| json!({ "id": id, "name": name, "kind": kind, "parent_id": parent, "seed_rank": rank, "permissions": gives, "withheld": withheld, "people": [], "agents": [], "given": [], "drives": [], "description": "", "may": { "edit": true } });
    from_value(json!({
        "catalog": [right("see", "agents"), right("run", "agents"), right("pay", "billing")],
        "viewer": { "account_id": "a", "may_create_groups": true, "may_manage_members": true },
        "people": [], "agents": [],
        "groups": [
            group("north", "North", "department", Some("sales"), None, &["pay"], &["run"]),
            group("sales", "Sales", "department", None, None, &["run"], &[]),
            group("root", "Atelier", "company", None, None, &["see"], &[]),
            group("admins", "Admins", "department", None, Some(1), &["see", "run", "pay"], &[]),
            group("owners", "Owners", "group", None, Some(0), &[], &[]),
        ] }))
    .unwrap()
}

#[test]
fn groups_stand_under_the_one_they_are_in() {
    let chart = chart();
    let tree: Vec<_> = chart.tree().into_iter().map(|(deep, group)| (deep, group.id.as_str())).collect();
    assert_eq!(tree, [(0, "owners"), (0, "admins"), (0, "sales"), (1, "north")]);
    assert_eq!(chart.root().unwrap().id, "root");
    assert_eq!(chart.above("north").iter().map(|group| group.id.as_str()).collect::<Vec<_>>(), ["sales"]);
    // What is under it cannot hold it.
    assert!(chart.under("sales", "north") && chart.under("sales", "sales") && !chart.under("north", "sales"));
}

#[test]
fn two_groups_each_inside_the_other_are_still_listed() {
    let mut chart = chart();
    chart.groups.iter_mut().find(|group| group.id == "sales").unwrap().parent_id = Some("north".into());
    let ids: std::collections::BTreeSet<_> = chart.tree().into_iter().map(|(_, group)| group.id.as_str()).collect();
    assert_eq!(ids.len(), 4);
    assert!(chart.above("north").len() <= 2);
}

#[test]
fn a_group_gives_what_reaches_it_and_what_it_adds() {
    let chart = chart();
    let north = chart.group("north").unwrap();
    // « run » comes from above and is taken back here.
    assert_eq!(chart.gives(north).iter().map(|right| right.key.as_str()).collect::<Vec<_>>(), ["see", "pay"]);
    let from: Vec<_> = chart.received(north).into_iter().map(|(key, from)| (key, from.id.as_str())).collect();
    assert_eq!(from, [("see", "root")]);
    assert_eq!(chart.gives(chart.group("owners").unwrap()).len(), 3);
}

#[test]
fn someone_new_sits_in_a_group_that_gives_no_more_than_the_reader_holds() {
    let chart = chart();
    let seats = chart.seats(&["see".into(), "run".into()]);
    let said: Vec<_> = seats.iter().map(|seat| (seat.group.id.as_str(), seat.beyond.len())).collect();
    assert_eq!(said, [("admins", 1), ("north", 1), ("sales", 0)]);
}

#[test]
fn the_ceiling_that_stops_first_is_the_one_with_the_least_room() {
    let usage: Usage = from_value(json!({ "company_usd": 90.0, "nodes": [
        { "node": { "id": "sales", "name": "Sales" }, "spent_usd": 10.0, "monthly_cap_usd": 50.0 },
        { "node": { "id": "north", "name": "North" }, "spent_usd": 5.0, "monthly_cap_usd": 20.0 }], "people": [] }))
    .unwrap();
    let chart = chart();
    let company = usage.company("Atelier", Some(100.0)).unwrap();
    assert_eq!((company.spent_usd, company.left_usd()), (90.0, Some(10.0)));
    let north = usage.group(&chart, "north", &company).unwrap();
    assert_eq!(north.own.as_ref().unwrap().cap_usd, 20.0);
    assert_eq!(north.inherited.iter().map(|one| one.name.as_str()).collect::<Vec<_>>(), ["Sales", "Atelier"]);
    assert_eq!((north.binding().unwrap().name.as_str(), north.left_usd()), ("Atelier", Some(10.0)));
    assert!(usage.group(&chart, "admins", &company).is_none());
    let free = usage.company("Atelier", None).unwrap();
    assert_eq!((free.left_usd(), free.part()), (None, None));
}

#[test]
fn an_amount_reads_as_it_is_typed() {
    assert_eq!(amount(""), Some(None));
    assert_eq!(amount(" 1 045,50 "), Some(Some(1045.5)));
    assert_eq!(amount("0"), Some(Some(0.0)));
    assert!(["-1", "ten", "inf"].iter().all(|typed| amount(typed).is_none()));
}
