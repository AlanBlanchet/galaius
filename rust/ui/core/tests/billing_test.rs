//! What a billing page may say of the server's figures.

use std::collections::HashSet;

use chrono::{DateTime, Duration, TimeZone as _, Utc};
use galaius_ui_core::billing::{agent_keys, cards, on_plan, percent, signed_in, stands, stop, Account, HeldKey, Login, PaidUse, Policy, Stands, Subscription, Tried, Why};
use serde_json::{json, Value};

fn now() -> DateTime<Utc> {
    Utc.with_ymd_and_hms(2026, 12, 25, 12, 0, 0).unwrap()
}

fn account(email: &str, windows: Value) -> Account {
    serde_json::from_value(json!({ "provider": "claude", "email": email, "subscriptions": [email], "pcs": [], "connected": true, "usage": windows })).unwrap()
}

fn subscription(email: &str, more: Value) -> Subscription {
    let mut all = json!({ "id": email, "provider": "claude", "email": email });
    all.as_object_mut().unwrap().extend(more.as_object().unwrap().clone());
    serde_json::from_value(all).unwrap()
}

fn week(used: f64) -> Value {
    json!([{ "window": "weekly", "used_percent": used, "resets_at": now() + Duration::days(2), "observed_at": now() }])
}

#[test]
fn a_row_says_one_state() {
    let policy = Policy { auto: true, session_pct: 95.0, weekly_pct: 95.0, monthly_pct: 95.0 };
    let past = (now() - Duration::days(1)).to_rfc3339();
    let row = |usage: Value, more: Value| {
        let accounts = [account("a", usage), account("b", week(1.0))];
        let all = cards(Some(&accounts), &[subscription("a", more), subscription("b", json!({ "position": 1 }))], &[]);
        stands(&all[0], &all, Some(&policy), &[], true, now())
    };
    let family = json!([{ "window": "weekly", "used_percent": 60.0 }, { "window": "weekly_fable", "used_percent": 100.0 }]);
    let ended = json!([{ "window": "weekly", "used_percent": 100.0, "resets_at": now() - Duration::hours(1) }]);
    let answered = Stands::Works(Some(1.4), Some(now() - Duration::days(1)));
    let cases = [
        (week(5.0), json!({}), Stands::Ready, "nothing said of it"),
        (week(5.0), json!({ "tried": { "outcome": "works", "seconds": 1.4, "at": past } }), answered, "its last call"),
        (week(100.0), json!({ "tried": { "outcome": "works", "at": past } }), Stands::Limit(Some("weekly".into()), Some(now() + Duration::days(2))), "full since"),
        (week(96.0), json!({}), Stands::Aside, "past his rule, another one has room"),
        (week(50.0), json!({ "limits": { "weekly_percent": 40.0 } }), Stands::Held, "his own stop"),
        (family, json!({}), Stands::Limit(Some("weekly_fable".into()), None), "a family's end is said"),
        (json!([{ "window": "weekly", "used_percent": 60.0, "observed_at": now() }, { "window": "weekly_fable", "used_percent": 100.0 }]), json!({ "tried": { "outcome": "limit_reached", "at": past } }), Stands::Limit(Some("weekly_fable".into()), None), "the limit it met is over, a family's is not"),
        (week(5.0), json!({ "tried": { "outcome": "limit_reached", "at": past } }), Stands::Ready, "read since, under its limit"),
        (week(5.0), json!({ "tried": { "outcome": "failed", "detail": "402 payment", "at": past } }), Stands::Refused(Why::PlanNeeded), "its vendor's answer"),
        (week(5.0), json!({ "tried": { "outcome": "failed", "detail": "tool intent: no tools", "at": past } }), Stands::Ready, "never sent"),
        (week(5.0), json!({ "tried": { "outcome": "works", "machine_id": "m", "at": past }, "pcs": [{ "machine_id": "m", "pc": "One", "online": false }] }), Stands::Ready, "it worked on a computer off since"),
        (week(5.0), json!({ "unusable": "pc_off", "unusable_pcs": ["One"] }), Stands::PcsOff(vec!["One".into()]), "no computer on can run it"),
        (ended, json!({}), Stands::Ready, "a period that ended"),
    ];
    for (usage, more, expected, why) in cases {
        assert_eq!(row(usage, more), expected, "{why}");
    }
}

#[test]
fn an_account_is_one_row_however_many_logins_reach_it() {
    let accounts: Vec<Account> = serde_json::from_value(json!([
        { "provider": "claude", "email": "One@x.org", "subscriptions": ["1", "2"], "pcs": ["m"], "connected": true },
        { "provider": "codex", "email": "one@x.org", "subscriptions": [], "pcs": ["m"], "connected": true },
        { "provider": "codex", "email": "two@x.org", "subscriptions": [], "pcs": [], "connected": false },
    ]))
    .unwrap();
    let subscriptions: Vec<Subscription> = serde_json::from_value(json!([
        { "id": "2", "provider": "claude", "position": 1 },
        { "id": "1", "provider": "claude", "position": 0 },
        { "id": "3", "provider": "claude", "position": 2, "attempt": true },
        { "id": "4", "provider": "claude", "position": 3 },
    ]))
    .unwrap();
    let rows = cards(Some(&accounts), &subscriptions, &["codex".into(), "claude".into()]);
    let shown: Vec<(&str, &str, usize)> = rows.iter().map(|row| (row.provider.as_str(), row.email.as_str(), row.held.len())).collect();
    assert_eq!(shown, [("codex", "one@x.org", 0), ("claude", "One@x.org", 2), ("claude", "", 1)]);
    assert_eq!(rows[1].lead().unwrap().id, "1");
    assert_eq!(stands(&rows[2], &rows, None, &[], true, now()), Stands::NotConnected);
    assert_eq!(stands(&rows[0], &rows, None, &["codex".into()], true, now()), Stands::ProgramOff);
    let unread = cards(None, &subscriptions, &[]);
    assert_eq!(stands(&unread[0], &unread, None, &[], true, now()), Stands::Reading);
}

#[test]
fn a_vendor_reached_by_key_has_no_sign_in_row_and_covers_nothing() {
    let logins: Vec<Login> = serde_json::from_value(json!([
        { "provider": { "id": "anthropic", "program": { "provider": "claude", "sign_in": { "flow": "paste_code" } } }, "keys": [] },
        { "provider": { "id": "gemini", "program": null, "api": { "plan": false } }, "keys": [] },
        { "provider": { "id": "mistral", "program": null, "api": { "plan": true } }, "keys": [] },
    ]))
    .unwrap();
    let held = |provider: &str| serde_json::from_value::<Subscription>(json!({ "id": provider, "provider": provider, "email": "a@x.org" })).unwrap();
    let rows = signed_in(cards(None, &[held("claude"), held("gemini"), held("mistral")], &[]), &logins);
    assert_eq!(rows.iter().map(|row| row.provider.as_str()).collect::<Vec<_>>(), ["claude"]);
    // A gemini program on a computer is no plan: his key there is still paid per use.
    assert_eq!(on_plan(["claude", "gemini", "mistral"], &logins), ["claude", "mistral"]);
}

#[test]
fn a_key_paid_per_use_waits_for_its_switch() {
    let paid: PaidUse = serde_json::from_value(json!({
        "policy": { "providers": [{ "provider": "gemini" }] },
        "spend": { "spent_usd": 0, "cap_usd": 10 },
        "providers": [{ "provider": "gemini", "charge": "metered_api" }, { "provider": "openai", "charge": "subscription" }, { "provider": "mistral", "charge": "subscription" }],
    }))
    .unwrap();
    assert_eq!([paid.off("gemini"), paid.off("Open-AI"), paid.off("mistral"), paid.off("unknown")], [false, true, false, false]);
    let key = HeldKey { tried: Some(Tried { outcome: "paid_off".into(), ..Tried::default() }), ..HeldKey::default() };
    assert_eq!([key.stands(None), key.stands(Some(true)), key.stands(Some(false))], [Stands::Reading, Stands::PaidOff, Stands::Ready]);
}

#[test]
fn a_percent_is_whole_and_between_one_and_a_hundred() {
    assert_eq!(["95", " 80 % ", "0", "101", "9.5", "x"].map(percent), [Some(95.0), Some(80.0), None, None, None, None]);
    assert_eq!([stop(" "), stop("40"), stop("x")], [Some(None), Some(Some(40.0)), None]);
}

#[test]
fn what_costs_is_asked_with_the_plans_that_cover() {
    let logins: Vec<Login> = serde_json::from_value(json!([
        { "provider": { "id": "one", "label": "One", "program": { "provider": "one", "name": "One Code", "sign_in": { "flow": "paste_code" }, "held": { "online": {} } } } },
        { "provider": { "id": "keyed", "label": "Keyed", "program": { "provider": "keyed", "name": "Keyed", "sign_in": { "flow": "api_key" } }, "api": { "console": "" } }, "keys": [
            { "connection": { "id": "plan" }, "reading": { "kind": "subscription" } },
            { "connection": { "id": "call" }, "reading": { "kind": "api_key" } },
        ] },
    ]))
    .unwrap();
    assert_eq!(on_plan(["keyed", "one", "one"], &logins), ["one"]);
    assert_eq!(agent_keys(&logins), HashSet::from(["plan".to_owned()]));
    assert!(logins[0].provider.online() && !logins[1].provider.online());
}
