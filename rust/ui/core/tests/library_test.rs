use galaius_ui_core::library::{Agent, Asked, Item, Jobs, Page, Size, Sort, Source};
use galaius_ui_core::words::Language::{English, French};
use serde_json::{from_value, json};

#[test]
fn a_question_names_only_what_narrows_it() {
    assert_eq!(Asked { sources: vec![Source::Mine, Source::Company], ..Asked::default() }.query(None), "source=mine&source=company&sort=popular&limit=50");
    let sought = Asked { sought: " l’étude & co ".into(), sort: Sort::Size, ..Asked::default() };
    assert_eq!(sought.query(Some("Mg==")), "q=l%E2%80%99%C3%A9tude+%26+co&sort=size&limit=50&cursor=Mg%3D%3D");
}

#[test]
fn a_page_says_how_many_of_each_source() {
    let page: Page = from_value(json!({ "items": [{ "id": "ws:agents/one", "source": "mine", "scope": "personal", "name": "One", "line": "", "tags": [], "author": { "name": "Me", "kind": "person" }, "chars": 4, "tokens": 1, "kind": ["agent"], "used_by": ["a", "b"], "updated_at": "2026-12-25T02:59:36+01:00", "copies_total": 0, "key": { "namespace": "agents", "slug": "one" } }],
        "next": "Mg==", "total": 3, "facets": { "source": { "official": 23, "mine": 1, "company": 2, "community": 11011 }, "kind": {}, "tag": {}, "author": {} } })).unwrap();
    assert_eq!((page.of(Source::Mine), page.of(Source::Official)), (1, 23));
    let item = &page.items[0];
    assert_eq!((item.address().as_deref(), item.used_by.len()), (Some("#prompts?prompt=agents%2Fone"), 2));
    let community: Item = from_value(json!({ "id": "community:9", "source": "community", "name": "Two", "community_id": "9" })).unwrap();
    assert_eq!(community.address().as_deref(), Some("#prompts?open=community:9"));
}

#[test]
fn an_agent_and_what_it_carries() {
    let agent: Agent = from_value(json!({ "id": "a", "revision": "r", "name": "Tester", "name_fr": "Testeur", "role_key": "tester", "summary": "Checks what was made.", "description": "", "reports_to": null, "model": null, "prompt": { "key": { "namespace": "agents", "slug": "tester" } }, "paradigms": [], "skill_paradigms": [] })).unwrap();
    assert_eq!((agent.called(French), agent.says(English)), ("Testeur".to_owned(), "Checks what was made.".to_owned()));
    assert!(!agent.trial() && !agent.main());
    let trial: Agent = from_value(json!({ "id": "a", "name": "x", "role_key": "tester-ab12cd34" })).unwrap();
    assert_eq!(trial.called(English), "x");
    let size: Size = from_value(json!({ "agent_id": "a", "model": null, "parts": [{ "slot": "own", "key": { "namespace": "agents", "slug": "tester" }, "name": "Tester", "chars": 10, "tokens": 12449, "digest": "d", "reason": null }], "on_demand": [], "total_chars": 10, "total_tokens": 12449, "runtimes": [{ "runtime": "codex", "blocks": [], "always_tokens": 22700, "unsized": 2 }] })).unwrap();
    assert_eq!(size.parts[0].tokens, 12449);
    assert_eq!(size.runtimes[0].left_out, 2);
}

#[test]
fn a_ready_made_agent_is_offered_once() {
    let jobs: Jobs = from_value(json!({ "installable": true, "jobs": [{ "key": "a", "name": "Sales", "name_fr": "Vente", "agents": [{ "role_key": "brief", "agent_id": null, "name": "Brief", "name_fr": "Fiche", "summary": "s", "summary_fr": "" }] }, { "key": "b", "name": "Office", "name_fr": "", "agents": [{ "role_key": "brief", "agent_id": null, "name": "Brief" }, { "role_key": "notes", "agent_id": "n", "name": "Notes" }] }] })).unwrap();
    let offered = jobs.offered();
    assert_eq!(offered.iter().map(|(job, one)| (job.name(French), one.name(French))).collect::<Vec<_>>(), [("Vente", "Fiche"), ("Office", "Notes")]);
    let closed: Jobs = from_value(json!({ "installable": false, "jobs": [{ "key": "b", "name": "Office", "agents": [{ "role_key": "brief", "name": "Brief" }, { "role_key": "notes", "agent_id": "n", "name": "Notes" }] }] })).unwrap();
    assert_eq!(closed.offered().len(), 1, "only the ones he has");
}

#[test]
fn tokens_read_as_an_estimate() {
    use galaius_ui_core::library::tokens;
    assert_eq!((tokens(186, English), tokens(12449, English), tokens(1234567, French)), ("≈ 186".into(), "≈ 12,400".into(), "≈ 1\u{202f}234\u{202f}600".into()));
}
