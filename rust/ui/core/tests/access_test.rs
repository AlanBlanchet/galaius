use galaius_ui_core::access::{email, Audience, Mail, May, ProjectAccess, Right, Source, Take, To};
use galaius_ui_core::org::Chart;
use serde_json::{from_value, json};

fn read(audience: &str, rows: serde_json::Value, waiting: serde_json::Value) -> ProjectAccess {
    from_value(json!({
        "access": { "resource_kind": "project", "resource_id": "p", "audience": audience, "rows": rows, "my_verbs": ["see", "write"], "may": { "share": true, "change_audience": true, "transfer": false }, "admin_view": false },
        "people": [{ "account_id": "a", "name": "Ada", "verb": "manage" }], "waiting": waiting, "waiting_count": 0, "revocable": ["g1"], "may_withdraw": true, "sign_in_link": "https://example.com/" }))
    .unwrap()
}

#[test]
fn a_verb_reads_as_the_word_that_covers_it() {
    let words: Vec<_> = ["see", "read", "use", "write_on_review", "write", "manage", "later"].map(Right::of).into_iter().collect();
    assert_eq!(words, [Right::See, Right::Use, Right::Use, Right::Edit, Right::Edit, Right::Manage, Right::See]);
    // What is picked is sent as the verb it stands for, and reads back as itself.
    assert!(Right::ALL.iter().all(|right| Right::of(right.verb()) == *right));
}

#[test]
fn who_sees_it_is_what_its_rows_say() {
    let owner = json!({ "grantee": { "kind": "account", "id": "a", "name": "Ada", "mark": "" }, "verb": "manage", "source": "owner" });
    let grant = json!({ "grant_id": "g1", "grantee": { "kind": "account", "id": "b", "name": "Bo", "mark": "" }, "verb": "use", "source": "grant", "source_name": "Ada" });
    let invited = json!({ "invitation_id": "i", "email": "c@example.com", "verb": "use", "invited_by": "Ada", "expires_at": "2027-01-04T00:00:00Z", "mail": "failed" });
    assert_eq!(read("private", json!([owner]), json!([])).seen_by(), Audience::Me);
    assert_eq!(read("private", json!([owner, grant]), json!([])).seen_by(), Audience::Some);
    assert_eq!(read("private", json!([owner]), json!([invited])).seen_by(), Audience::Some);
    assert_eq!(read("company", json!([owner]), json!([])).seen_by(), Audience::Everyone);

    let shared = read("private", json!([owner, grant]), json!([invited]));
    assert_eq!(shared.takes(&shared.access.rows[0]), None);
    assert_eq!(shared.takes(&shared.access.rows[1]), Some(Take::Grant("g1".into())));
    assert_eq!((shared.access.rows[1].source(), shared.waiting[0].mail.owed()), (Source::Grant, true));
    assert!(!Mail::Sent.owed() && !Mail::Later.owed());
    // « Only me » takes away every grant and every invitation that waits.
    assert_eq!(shared.undone(), [Take::Grant("g1".into()), Take::Invitation("i".into())]);
    assert!(shared.access.may.share && shared.may_change());
    assert_eq!(May::default(), May { share: false, change_audience: false });
}

#[test]
fn who_can_be_added_is_who_is_not_there_yet() {
    let chart: Chart = from_value(json!({
        "groups": [{ "id": "root", "name": "Acme", "kind": "company" }, { "id": "d", "name": "Design", "kind": "department" }],
        "people": [{ "id": "a", "email": "ada@example.com", "name": "Ada" }, { "id": "b", "email": "bo@example.com", "name": null }],
        "agents": [{ "id": "t", "name": "Tester", "name_fr": "Testeur", "role_key": "tester" }] }))
    .unwrap();
    let access = read("private", json!([{ "grantee": { "kind": "account", "id": "a", "name": "Ada", "mark": "" }, "verb": "manage", "source": "owner" }]), json!([]));
    let names = |typed: &str| access.addable(&chart, typed).iter().map(|to| match to {
        To::Person(person) => person.called().to_owned(),
        To::Group(group) => group.name.clone(),
        To::Agent(agent) => agent.name.clone(),
        To::Email(email) => format!("+{email}"),
    }).collect::<Vec<_>>();
    assert_eq!(names(""), ["bo@example.com", "Design", "Tester"]);
    assert_eq!(names("des"), ["Design"]);
    // An address of nobody here is invited; one of someone here is them.
    assert_eq!(names("new@example.com"), ["+new@example.com"]);
    assert_eq!(names("BO@example.com"), ["bo@example.com"]);
    for (typed, is) in [("a@b.c", true), ("a@b", false), ("a b@c.d", false), ("@b.c", false), ("a@.c", false)] {
        assert_eq!(email(typed).is_some(), is, "{typed}");
    }
}
