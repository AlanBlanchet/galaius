use super::draw;

fn asked(more: &str) -> String {
    format!(r#"{{"screen":"conversation","root":"/app","workspace":"w","run":"old","lang":"fr","clock":60,"nonce":"n","keep":"k1","today":"/app/#chat?project=p&run=old",
        "files":{{"version":"v","script":"/app/page/v/page.js","program":"/app/page/v/page_bg.wasm","letters":"/app/page/v/letters.woff2","worker":"/app/page/worker.js","scope":"/app/c/"}},
        "project":{{"id":"p","name":"Mon projet"}},"later":[1],
        "page":{{"run_id":"new","machine_id":null,"held_at":null,"events":{{"cursor":1,"transcript_before":5,"transcript":[{{"id":"a","at":5,"kind":"sent","text":"Bonjour"}},{{"id":"s","at":6,"kind":"step","tool":"Bash","text":"Runs it"}},{{"id":"b","at":7,"kind":"final","text":"Voilà"}}]}}}}{more}}}"#)
}

#[test]
fn the_words_the_part_and_the_places_of_a_conversation_are_in_its_page() {
    let page = draw(asked("").as_bytes()).unwrap();
    for held in ["<html lang=fr>", "Bonjour", "01:00", "Voilà", "Voir le travail", "Mon projet", "&quot;run&quot;:&quot;new&quot;", "&quot;address&quot;:&quot;old&quot;", "data-keep=\"k1\"", "<meta name=app-base content=\"/app\" data-back=\"/app/#chat?project=p&amp;run=old\">", "import(script)"] {
        assert!(page.contains(held), "{held}\n{page}");
    }
    assert!(!page.contains("Runs it"));
    let english = draw(asked("").replace(r#""lang":"fr""#, r#""lang":"en""#).as_bytes()).unwrap();
    assert!(english.contains("<html lang=en>") && english.contains("See the work"));
}

#[test]
fn an_address_that_names_a_work_shows_it_and_a_record_it_cannot_read_stops_nothing() {
    let page = draw(asked(r#","work":5.2,"row":{"state":3}"#).as_bytes()).unwrap();
    assert!(page.contains("Commande · Runs it"));
    let row = r#","row":{"run_id":"old","title":"T","state":"working","started_at":"2026-12-01T00:00:00Z","updated_at":"2026-12-01T00:00:00Z","at_work":["x","new"],"read_only":true}"#;
    let page = draw(asked(row).as_bytes()).unwrap();
    assert!(page.contains("Au travail") && page.contains("sans y écrire") && !page.contains("<textarea"));
}

#[test]
fn another_screen_or_broken_words_are_a_failure_never_a_page() {
    assert!(draw(asked("").replace("conversation", "board").as_bytes()).is_err());
    assert!(draw(b"{").is_err() && draw(b"").is_err());
}

#[test]
fn what_an_agent_nests_without_end_is_drawn_and_a_line_never_takes_a_part_of_the_page() {
    for deep in ["> ".repeat(40_000), "- ".repeat(40_000)] {
        let page = draw(asked("").replace("Voilà", &format!("{deep}the end")).as_bytes()).unwrap();
        assert!(page.contains("the end") && page.matches("<blockquote").count() + page.matches("<ul").count() <= 64);
    }
    let page = draw(asked("").replace(r#""id":"b""#, r#""id":"over""#).as_bytes()).unwrap();
    assert_eq!(page.matches("id=over").count() + page.matches("id=\"over\"").count(), 1);
}
