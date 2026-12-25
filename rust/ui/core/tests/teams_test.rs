use galaius_ui_core::teams::{called, free_name, levels_once, off_above, places_said, plain_line, purpose, ActionRow, Changed, Held, Here, Level, Listed, MAIN};
use galaius_ui_core::words::Language::{English, French};
use serde_json::{from_value, json};

fn row(kind: &str, level: &str, choices: &[&str]) -> ActionRow {
    from_value(json!({ "kind": kind, "label": kind, "label_fr": kind, "level": level, "choices": choices })).unwrap()
}

#[test]
fn a_change_saves_only_what_is_stricter_than_what_stands_above() {
    let rows = [row("read", "allowed", &["allowed", "tap", "off"]), row("write", "tap", &["allowed", "tap", "off"]), row("send", "tap", &["tap", "off"]), row("delete", "off", &["off"])];
    assert_eq!(serde_json::to_value(levels_once(&rows, None)).unwrap(), json!({ "write": "tap" }));
    assert_eq!(serde_json::to_value(levels_once(&rows, Some(("write", Level::Allowed)))).unwrap(), json!({}));
    assert_eq!(serde_json::to_value(levels_once(&rows, Some(("send", Level::Off)))).unwrap(), json!({ "write": "tap", "send": "off" }));
    assert!(off_above(&rows[3]) && !off_above(&rows[0]));
}

#[test]
fn a_team_takes_a_name_no_other_has() {
    assert_eq!(free_name("Marketing", &["marketing ", "Marketing 2"]), "Marketing 3");
    assert_eq!(free_name("Team", &[]), "Team");
}

#[test]
fn an_agent_is_named_by_its_role() {
    assert_eq!(called("Main thread — session coordinator", None, Some(MAIN), English), "Galaius");
    assert_eq!(called("Coordinator", None, Some(MAIN), French), "Galaius");
    assert_eq!(called("Ada", None, Some(MAIN), English), "Ada", "one he named himself");
    assert_eq!(called("Galaius", None, Some("galaius"), French), "Lanceur de workflows");
    assert_eq!(called("Tester", Some("Testeur"), Some("tester"), French), "Testeur");
    assert_eq!(called("Tester", Some(" "), Some("tester"), French), "Tester");
}

#[test]
fn an_agent_says_what_it_does_without_its_routing_words() {
    let said = "Use when: a SERVICE needs an expert (e.g. an API) — anything, else. Builds services. Tests them.";
    assert_eq!(plain_line(said), "When a service needs an expert.");
    assert_eq!(purpose(said), "Builds services. Tests them.");
    assert_eq!(purpose("Use when: asked"), "Asked");
    assert_eq!((plain_line(""), purpose("")), (String::new(), String::new()));
}

#[test]
fn a_team_and_a_project_are_read_as_the_server_says_them() {
    let listed: Listed = from_value(json!({ "teams": [{ "id": "t", "name": "Marketing", "agents": [{ "id": "a", "name": "Galaius", "main": true }], "connectors": [{ "id": "account:1", "service": "gmail", "name": "Gmail", "account": null, "connected": true, "folders": false }],
        "answers": [{ "agent": "a", "connector": "account:1", "used": true, "levels": { "send": "off" } }], "projects": [{ "id": "p", "name": "Site" }] }], "agents": [], "starts": [] })).unwrap();
    let team = &listed.teams[0];
    assert!(team.answer("a", "account:1").used && team.answer("a", "account:1").levels.len() == 1);
    assert!(!team.answer("a", "other").used, "the main agent holds nothing by itself");
    assert!(team.has("account:1") && team.works_on("p") && !team.works_on("q"));

    let here: Here = from_value(json!({ "project": { "id": "p", "name": "Site" }, "team": null, "all_agents": null, "away": [],
        "connectors": [{ "id": "drive", "service": "google_drive", "name": "Google Drive", "account": null, "connected": true, "folders": true, "in_team": false, "folder": null, "whole": false, "chosen": false, "kinds": [] },
            { "id": "idle", "service": "slack", "name": "Slack", "account": null, "connected": true, "folders": false, "in_team": false, "folder": null, "whole": false, "chosen": true, "kinds": [] }],
        "agents": [{ "id": "b", "name": "Tester", "main": false, "from": "project", "uses": [{ "connector": "drive", "used": true, "by": "own", "reaches": true, "why": null, "folder": null }] }] })).unwrap();
    assert_eq!(here.in_play().iter().map(|one| one.id.as_str()).collect::<Vec<_>>(), ["drive"]);
    assert!(here.whole(&here.connectors[0]) && here.staffed());
    assert!(matches!(Held::of(&here.agents[0].uses, "drive"), Some(held) if held.used));

    let changed: Changed = from_value(json!({ "undo": "u", "reached": [{ "id": "p", "name": "Site" }], "replaced": null, "teams": [], "project": null })).unwrap();
    assert_eq!(changed.undo.as_deref(), Some("u"));
}

#[test]
fn places_are_said_by_name_until_there_are_too_many() {
    assert_eq!(places_said(&["Site"], English), "Site");
    assert_eq!(places_said(&["Site", "Shop", "Garden"], French), "Site, Shop et Garden");
    assert_eq!(places_said(&["a", "b", "c", "d"], English), "4 projects");
}

#[test]
fn an_agent_never_gets_more_than_its_connector() {
    use galaius_ui_core::teams::Givables;
    let read: Givables = from_value(json!({ "connectors": [
        { "id": "a", "service": "gmail", "name": "Gmail", "connected": true, "needs_grant": true, "kinds": [{ "kind": "send", "label": "Send", "level": "tap", "choices": ["allowed", "tap", "off"] }] },
        { "id": "b", "service": "slack", "name": "Slack", "connected": false, "needs_grant": true, "kinds": [] },
        { "id": "c", "service": "github", "name": "GitHub", "connected": true, "needs_grant": false, "kinds": [] }] })).unwrap();
    let ready = read.ready();
    assert_eq!(ready.len(), 1);
    let level = |levels| ready[0].within(&from_value(levels).unwrap())[0].clone();
    assert_eq!((level(json!({ "send": "allowed" })).level, level(json!({ "send": "off" })).level), (Level::Tap, Level::Off));
    assert_eq!(level(json!({})).choices, [Level::Tap, Level::Off]);
}
