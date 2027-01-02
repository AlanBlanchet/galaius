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
    assert!(draw(asked("").replace("conversation", "another").as_bytes()).is_err());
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

#[test]
fn a_board_and_what_waits_are_drawn_from_their_reads_and_a_late_one_is_said() {
    let asked = |screen: &str, reads: &str| format!(r#"{{"screen":"{screen}","root":"/app","workspace":"w","run":"p","c":"old","lang":"fr","clock":60,"nonce":"n","keep":"k1","today":"/app/#chat?project=p&board=1","project":{{"id":"p","name":"Mon projet"}}{reads}}}"#);
    let board = r#","board":{"asks":[{"id":"a-1","title":"Une <demande>","state":"building","last_asked":"2026-12-01T09:00:00Z","times":3}],"build":null}"#;
    let waits = r#","waits":{"total":1,"items":[{"id":"q","text":"Lequel ?","what":"question","created_at":"2026-12-01T09:00:00Z","project":{"id":"p","name":"Mon projet"},"answers":[{"key":"0","label":"Le premier"}],"own_words":true,"press":"here"}]},"replies":null"#;
    let page = draw(asked("board", &format!("{board}{waits}")).as_bytes()).unwrap();
    for held in ["<title>Tableau · Mon projet</title>", "Une &lt;demande&gt;", "×3", "Lequel ?", "href=\"/app/c/old\"", "href=\"/app/y/all?c=old\"", "id=scroll class=still", "&quot;list&quot;:&quot;board&quot;", "data-p=\"open a-1\"", "<div id=dock class=\"dock"] {
        assert!(page.contains(held), "{held}\n{page}");
    }
    let page = draw(asked("board", &format!(r#"{board}{waits},"card":"q""#)).as_bytes()).unwrap();
    assert!(page.contains("Le premier") && page.contains("<textarea"));
    let page = draw(asked("board", board).as_bytes()).unwrap();
    assert!(page.contains("Le tableau arrive"));
    let page = draw(asked("waits", waits).as_bytes()).unwrap();
    assert!(page.contains("Mon projet · Question") && page.contains("id=scroll class=down"));
}

#[test]
fn his_projects_are_drawn_from_their_own_read_alone_or_with_the_two_others() {
    let asked = |reads: &str| format!(r#"{{"screen":"projects","root":"/app","workspace":"w","lang":"fr","clock":60,"nonce":"n","today":"/app/#chat?project=*","projects":[{{"id":"p","name":"Mon <projet>","colour":"red"}}]{reads}}}"#);
    let page = draw(asked(r#","rows":null,"waits":null"#).as_bytes()).unwrap();
    for held in ["<title>Tous les projets</title>", "Mon &lt;projet&gt;", "href=\"/app/#chat?project=p\"", "href=\"/app/#home\"", "&quot;list&quot;:&quot;projects&quot;"] {
        assert!(page.contains(held), "{held}\n{page}");
    }
    let page = draw(asked(r#","rows":[{"run_id":"r","title":"T","state":"done","listed":"working","projects":["p"],"last_at":"2026-12-01T09:00:00Z"}],"waits":{"items":[]}"#).as_bytes()).unwrap();
    assert!(page.contains("href=\"/app/c/r\"") && page.contains("En cours"));
}

/// The answer for a page that is not ours: `said` is what the agent wrote last, `more` other lines before his last message.
fn lines_of(said: &str, more: &str) -> String {
    let said = serde_json::to_string(said).unwrap();
    let asked = format!(
        r#"{{"screen":"lines","root":"/app","workspace":"w","run":"r\"><b>x","lang":"fr","clock":60,"today":"/app/#chat?project=*&run=r","files":{{"version":"v1"}},
        "page":{{"run_id":"r","events":{{"cursor":1,"transcript":[{{"id":"a","at":1,"kind":"sent","text":"avant"}},{{"id":"b","at":2,"kind":"final","text":"vieux"}}{more},
        {{"id":"d","at":4,"kind":"final","text":{said},"media":[{{"name":"k","label":"L\"><i>","src":"/v1/agent-runs/r/media/a.png"}},{{"name":"up","label":"U","src":"/v1/../../out"}},{{"name":"up2","label":"U","src":"/v1/%2E%2e/out"}},{{"name":"up3","label":"U","src":"/v1/./out"}},{{"name":"far","label":"F","src":"https://other.example/a.png"}}]}}]}}}}}}"#
    );
    draw(asked.as_bytes()).unwrap()
}

/// Every element of `html` with its attributes' names: a quote inside a value is always written `&quot;`, so one that
/// stands there ends the value.
fn elements(html: &str) -> Vec<(String, Vec<String>)> {
    let mut found = Vec::new();
    let mut rest = html;
    while let Some(at) = rest.find('<') {
        rest = &rest[at + 1..];
        let mut end = 0;
        let mut quoted = false;
        for (at, letter) in rest.char_indices() {
            match letter {
                '"' => quoted = !quoted,
                '>' if !quoted => {
                    end = at;
                    break;
                }
                _ => {}
            }
        }
        let tag = &rest[..end];
        rest = &rest[end..];
        if tag.starts_with('/') {
            continue;
        }
        let mut names = Vec::new();
        let mut parts = tag.trim_end_matches('/').split('"');
        let mut first = parts.next().unwrap_or_default().split_whitespace();
        let name = first.next().unwrap_or_default().to_owned();
        names.extend(first.map(str::to_owned));
        // Past each value, the names until the next one.
        while let (Some(_), Some(after)) = (parts.next(), parts.next()) {
            names.extend(after.split_whitespace().map(str::to_owned));
        }
        found.push((name, names.into_iter().map(|name| name.split('=').next().unwrap_or_default().to_owned()).filter(|name| !name.is_empty()).collect()));
    }
    found
}

#[test]
fn lines_for_another_page_are_his_last_message_and_what_followed_and_nothing_an_agent_wrote_is_markup_there() {
    let hostile = "<script>alert(1)</script> <img src=x onerror=alert(2)> \"><svg onload=alert(3)> [lien](javascript:alert(4)) [ok](https://example.com/a\"onmouseover=\"x) <style>*{display:none}</style> <!-- c -->\n\n```html\n</section><script>alert(5)</script>\n```\n\n| a | <b onclick=x>b</b> |\n|---|---|\n| 1 | 2 |";
    let mine = r#",{"id":"c","at":3,"kind":"sent","text":"<b>moi</b> </section>"}"#;
    let answer = lines_of(hostile, mine);
    // One sheet, then one section, and nothing else.
    let (sheet, section) = answer.strip_prefix("<style data-lines-sheet>").and_then(|rest| rest.split_once("</style>")).expect("a sheet first");
    assert!(section.starts_with("<section data-lines data-run=\"r&quot;&gt;&lt;b&gt;x\" data-version=\"v1\" inert>") && section.ends_with("</section>"), "{section}");
    assert_eq!((answer.matches("<style").count(), answer.matches("<section").count(), answer.matches("</section>").count()), (1, 1, 1));
    // From his last message on: what stood before it is not there; his words and the agent's are text.
    assert!(!section.contains("avant") && !section.contains("vieux"));
    for held in ["&lt;b&gt;moi&lt;/b&gt; &lt;/section&gt;", "&lt;script&gt;alert(1)&lt;/script&gt;", "&lt;/section&gt;&lt;script&gt;alert(5)", "&lt;b onclick=x&gt;"] {
        assert!(section.contains(held), "{held}\n{section}");
    }
    // Nothing is written but these, whatever was said: no script, no address to go to, no name, nothing that acts.
    let elements = elements(section);
    let anywhere = ["class", "aria-label", "aria-hidden"];
    let own = |name: &str| -> Option<&[&str]> {
        Some(match name {
            "section" => &["data-lines", "data-run", "data-version", "inert"],
            "img" => &["alt", "src", "loading", "decoding"],
            "use" => &["href"],
            "symbol" => &["id", "viewBox"],
            "path" => &["d", "opacity"],
            "div" | "span" | "p" | "a" | "svg" | "ul" | "ol" | "li" | "h2" | "h3" | "h4" | "blockquote" | "pre" | "code" | "table" | "tr" | "td" | "th" | "b" | "i" | "s" => &[],
            _ => return None,
        })
    };
    assert!(elements.len() > 10, "{section}");
    for (name, attributes) in &elements {
        let own = own(name).unwrap_or_else(|| panic!("<{name}>\n{section}"));
        for attribute in attributes {
            assert!(own.contains(&attribute.as_str()) || (name != "section" && anywhere.contains(&attribute.as_str())), "<{name} {attribute}>\n{section}");
        }
    }
    // A sign names its drawing among the lines' own, and that drawing stands in the section.
    for named in section.split("href=\"").skip(1).map(|rest| rest.split('"').next().unwrap_or_default()) {
        assert!(named.starts_with("#lines-s") && section.contains(&format!("<symbol id=\"{}\"", &named[1..])), "{named}");
    }
    // A picture is asked of our own address, never of one that climbs out of it.
    let asked: Vec<&str> = section.split("src=\"").skip(1).map(|rest| rest.split('"').next().unwrap_or_default()).collect();
    assert_eq!(asked, ["/app/v1/agent-runs/r/media/a.png"]);
    // The sheet is made of looks alone, each rule under the section: nothing of the page it stands in changes.
    assert!(!sheet.contains('<') && !sheet.contains("animation:turn "), "{sheet}");
    let under = |rule: &str| {
        let (mut depth, mut from, mut parts) = (0, 0, Vec::new());
        for (at, letter) in rule.char_indices() {
            match letter {
                '(' => depth += 1,
                ')' => depth -= 1,
                ',' if depth == 0 => {
                    parts.push(&rule[from..at]);
                    from = at + 1;
                }
                _ => {}
            }
        }
        parts.push(&rule[from..]);
        parts.iter().all(|part| part.starts_with("[data-lines]"))
    };
    let (mut depth, mut rule) = (0, String::new());
    for letter in sheet.chars() {
        match letter {
            '{' => {
                let named = (depth == 0 && (rule.starts_with("@media") || rule == "@keyframes galaius-lines-turn")) || (depth == 1 && rule == "to");
                assert!(named || under(&rule), "{rule:?} at {depth}\n{sheet}");
                depth += 1;
                rule.clear();
            }
            '}' => {
                depth -= 1;
                rule.clear();
            }
            _ => rule.push(letter),
        }
    }
    assert!(sheet.len() < 12_000, "{}", sheet.len());
}

#[test]
fn lines_with_none_of_his_are_the_last_answer_alone_and_with_nothing_said_nothing_is_written() {
    let alone = draw(br#"{"screen":"lines","root":"/app","run":"r","page":{"run_id":"r","events":{"cursor":1,"transcript":[{"id":"a","at":1,"kind":"final","text":"un"},{"id":"b","at":2,"kind":"step","tool":"Bash","text":"Runs it"},{"id":"c","at":3,"kind":"final","text":"deux"}]}}}"#).unwrap();
    assert!(alone.contains("deux") && !alone.contains(">un<"), "{alone}");
    for nothing in [r#"{"screen":"lines","root":"/app","run":"r"}"#, r#"{"screen":"lines","root":"/app","run":"r","page":{"run_id":"r","events":{"cursor":1,"transcript":[{"id":"b","at":2,"kind":"step","tool":"Bash","text":"Runs it"}]}}}"#] {
        assert_eq!(draw(nothing.as_bytes()).unwrap(), "");
    }
}

/// A conversation at work is read as a window of its newest lines: `lines` are the rows of such a window, `held` the
/// messages of his the server holds.
fn window(lines: &str, held: &str) -> String {
    draw(format!(r#"{{"screen":"lines","root":"/app","run":"r","page":{{"run_id":"r","events":{{"cursor":9,"before":4,"items":[{lines}],"messages":[{held}]}}}}}}"#).as_bytes()).unwrap()
}

#[test]
fn lines_of_a_conversation_at_work_begin_with_his_last_message_and_are_never_work_alone() {
    let (step, note) = (r#"{"id":"s","at":12,"kind":"step","tool":"Bash","text":"Runs it"}"#, r#"{"id":"n","at":14,"kind":"said","text":"je regarde"}"#);
    let (reply, end) = (r#"{"id":"f","at":11,"kind":"final","text":"la reponse"}"#, r#"{"id":"e","at":15,"kind":"final","text":""}"#);
    let asked = |id: &str, at: f64, state: &str, took: &str| format!(r#"{{"id":"{id}","at":{at},"state":"{state}","action":"send","withdrawal":"{took}","text":"question {id}"}}"#);
    let held = [asked("old", 1.0, "read", ""), asked("last", 5.0, "read", ""), asked("back", 6.0, "read", "asked"), asked("lost", 7.0, "failed", "")].join(",");
    // His message is older than every line read: it comes first, then the reply, then the work.
    let drawn = window(&[reply, step, note, end].join(","), &held);
    let at = |words: &str| drawn.find(words).unwrap_or_else(|| panic!("{words} in {drawn}"));
    assert!(at("question last") < at("la reponse") && !drawn.contains("question old") && !drawn.contains("question back") && !drawn.contains("question lost"), "{drawn}");
    // Just sent, nothing said since: his message, with the work begun.
    let begun = window(step, &held);
    assert!(begun.contains("question last") && begun.contains("Voir le travail"), "{begun}");
    // His message is among the lines read: from there, said once.
    let mine = r#"{"id":"m","at":5,"kind":"sent","text":"question last","message_id":"last"}"#;
    let read = window(&[r#"{"id":"o","at":3,"kind":"final","text":"avant"}"#, mine, reply].join(","), &held);
    assert!(read.matches("question last").count() == 1 && !read.contains("avant") && read.contains("la reponse"), "{read}");
    // A newer one of his that no line says yet comes first, alone.
    let newer = window(&[mine, reply].join(","), &asked("newer", 20.0, "received", ""));
    assert!(newer.contains("question newer") && !newer.contains("la reponse") && !newer.contains("question last"), "{newer}");
    // None of his anywhere: the last answer that says something, and what followed; only work: nothing is written.
    let none = window(&[r#"{"id":"o","at":3,"kind":"final","text":"avant"}"#, reply, step, note, end].join(","), "");
    assert!(none.contains("la reponse") && !none.contains("avant") && none.contains("Voir le travail"), "{none}");
    assert_eq!((window(&[step, note, end].join(","), ""), window(&[step, note].join(","), &asked("lost", 7.0, "failed", ""))), (String::new(), String::new()));
}
