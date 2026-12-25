use galaius_ui_core::members::{Change, Members, Standing};
use serde_json::{from_value, json, to_value};

fn members() -> Members {
    let right = |key: &str, held: bool, may: bool| json!({ "key": key, "held": held, "source": if held { "self" } else { "none" }, "may_change": may });
    from_value(json!({
        "personal": false, "may_invite": true, "may_manage": true, "sign_in_link": "", "invitations": [],
        "catalog": [{ "key": "see", "label": "See", "description": "", "label_fr": "Voir", "description_fr": "", "group": "agents", "scopes": ["company"] }],
        "presets": { "admin": ["see", "run", "pay"], "member": ["see", "run"], "viewer": ["see"] },
        "people": [{ "account_id": "a", "name": "Ada", "email": "ada@example.com", "sign_in": "password", "guest": false, "you": false, "last_seen_at": null, "revision": "r1",
            "rights": [right("see", true, true), right("run", true, true), right("pay", false, true), right("fixed", false, false)],
            "pcs": [{ "machine_id": "m", "name": "desk", "owner_name": "Bo", "granted": false, "owner": false, "may_change": true }],
            "projects": [{ "project_id": "p", "name": "Yard", "verb": "use", "may_change": true }],
            "agents": [{ "agent_id": "g", "name": "Helper", "verb": "use", "granted": null, "may_change": true }],
            "may_edit": true, "may_remove": true, "owner": false, "rights_fixed": null, "removal_ends_access": false }] }))
    .unwrap()
}

#[test]
fn a_set_of_rights_reads_as_the_ready_made_one_it_is() {
    let members = members();
    let ada = &members.people[0];
    assert_eq!(members.stands(ada), Standing::Preset("member"));
    assert_eq!(members.preset_of(&["see"]), Some("viewer"));
    assert_eq!(members.preset_of(&["pay"]), None);
}

#[test]
fn a_change_holds_only_what_moves() {
    let members = members();
    let ada = &members.people[0];
    let mut change = Change::default();
    change.right(ada, "pay", true);
    change.right(ada, "fixed", true);
    change.pc(ada, "m", true);
    change.project(ada, "p", Some("manage"));
    change.agent(ada, "g", Some("manage"));
    assert_eq!(change.len(), 4);
    assert_eq!(to_value(&change).unwrap(), json!({ "rights": { "pay": true }, "pcs": { "m": true }, "projects": { "p": "manage" }, "agents": { "g": "manage" } }));
    // Put back to what it was, it is no change.
    change.right(ada, "pay", false);
    change.pc(ada, "m", false);
    change.project(ada, "p", Some("use"));
    change.agent(ada, "g", None);
    assert!(change.is_empty());
}

#[test]
fn a_ready_made_set_moves_only_the_rights_that_differ() {
    let members = members();
    let ada = &members.people[0];
    let mut change = Change::default();
    change.preset(ada, &members.presets["viewer"]);
    assert_eq!(to_value(&change).unwrap()["rights"], json!({ "run": false }));
    assert!(change.holds(ada, "see") && !change.holds(ada, "run"));
}

#[test]
fn an_invitation_says_what_is_left_to_do() {
    let one = |state: &str, mail: &str, may_resend: bool| {
        from_value::<galaius_ui_core::members::Invited>(json!({ "invitation_id": "i", "email": "c@example.com", "invited_by": "Ada", "state": state, "sent_at": "2026-12-20T10:00:00Z", "sends": 1, "opened_at": null, "accepted_at": null,
            "expires_at": "2027-01-04T00:00:00Z", "mail": mail, "mail_held": false, "link": "https://example.com/i", "may_resend": may_resend, "resend_after": null, "may_cancel": true }))
        .unwrap()
    };
    assert!(one("sent", "failed", true).owes_link() && !one("sent", "sent", true).owes_link() && !one("expired", "failed", true).owes_link());
    assert!(one("sent", "sent", false).spent() && !one("accepted", "sent", false).spent());
    assert!(one("cancelled", "sent", false).past() && !one("opened", "sent", false).past());
}
