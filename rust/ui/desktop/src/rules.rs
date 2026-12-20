//! What the app decides without a window: where an address goes, what a page may tell it, which version is newer.

use serde::Deserialize;

/// Where an address the web view was asked for goes.
#[derive(Debug, PartialEq, Eq)]
pub enum Goes {
    /// The platform's own: shown in the app.
    Stay,
    /// The platform's Google sign-in: the system browser signs in (Google refuses web views), the app waits for it.
    SignIn,
    /// Anyone else's page, or a mail address: the system browser.
    Browser,
    /// Nothing the app or a browser opens.
    Nowhere,
}

/// `scheme://host[:port]` of `url`, lower case; None for an address with no host.
pub fn origin(url: &str) -> Option<String> {
    let (scheme, rest) = url.split_once("://")?;
    let host = rest.split(['/', '?', '#']).next()?.rsplit('@').next()?;
    (!host.is_empty() && scheme.chars().all(|c| c.is_ascii_alphanumeric() || c == '+' || c == '-' || c == '.'))
        .then(|| format!("{}://{}", scheme.to_ascii_lowercase(), host.to_ascii_lowercase()))
}

/// The path of `url` (no query, no fragment).
fn path(url: &str) -> &str {
    let after = url.split_once("://").map_or(url, |(_, rest)| rest);
    let from = after.find('/').map_or("", |at| &after[at..]);
    from.split(['?', '#']).next().unwrap_or("")
}

/// Where `url` goes for an app opened on the server whose origin is `server`.
pub fn goes(server: &str, url: &str) -> Goes {
    // The app's own pages (sign-in, no answer) are written into the view: they have no address of their own.
    if url.starts_with("about:") {
        return Goes::Stay;
    }
    let inner = url.strip_prefix("blob:").unwrap_or(url);
    match origin(inner) {
        Some(found) if found == server.to_ascii_lowercase() => {
            if path(inner).ends_with("/auth/google/start") {
                Goes::SignIn
            } else {
                Goes::Stay
            }
        }
        Some(found) if found.starts_with("http://") || found.starts_with("https://") => Goes::Browser,
        None if url.starts_with("mailto:") => Goes::Browser,
        _ => Goes::Nowhere,
    }
}

/// What a page tells the app (`window.ipc.postMessage`, one JSON object).
#[derive(Debug, PartialEq, Eq, Deserialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Said {
    /// A platform page is drawn; `gate`: it is the server's sign-in card; `theme`: the one it is drawn in.
    Page {
        #[serde(default)]
        gate: bool,
        #[serde(default)]
        theme: Option<String>,
    },
    /// Something for him while the window is not in front: its title, its words, and the place it opens (`#…`).
    Notify {
        title: String,
        #[serde(default)]
        body: String,
        #[serde(default)]
        link: Option<String>,
    },
    /// The app's own page: open the sign-in page again.
    Reopen,
    /// The app's own page: the server's sign-in card instead (a password account).
    Password,
    /// The app's own page: try the server again.
    Retry,
}

/// Who may say what: a platform page reports itself and notifies; the app's own pages ask for its acts.
pub fn said(server: &str, from: &str, message: &str) -> Option<Said> {
    let said: Said = serde_json::from_str(message).ok()?;
    let platform = origin(from).is_some_and(|found| found == server.to_ascii_lowercase());
    match said {
        Said::Page { .. } | Said::Notify { .. } => platform.then_some(said),
        Said::Reopen | Said::Password | Said::Retry => from.starts_with("about:").then_some(said),
    }
}

/// A link kept only when it is a place of the platform (`#chat?run=…`): never an address, never a script.
pub fn place(link: Option<&str>) -> Option<String> {
    let link = link?.trim();
    let place = link.strip_prefix('#').unwrap_or(link);
    let starts_as_a_place = place.chars().next().is_some_and(|first| first.is_ascii_alphabetic());
    let named = place.split(['?', '/']).next().unwrap_or("");
    (starts_as_a_place
        && named.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
        && place.len() <= 512
        && place.chars().all(|c| c.is_ascii_alphanumeric() || "/-_.=&%~?".contains(c)))
    .then(|| place.to_owned())
}

/// The place a start's word asks for: `galaius://open#chat?run=…` (the menu entry and a plain `galaius://open` ask for none).
pub fn word_place(word: &str) -> Option<String> {
    place(Some(word.strip_prefix("galaius://open")?.strip_prefix('#')?))
}

/// A version as the installers name it: `0.2.0+20261220120000` → ([0, 2, 0], 20261220120000). None when not one.
pub fn version(written: &str) -> Option<([u64; 3], u64)> {
    let (numbers, stamp) = written.split_once('+').unwrap_or((written, "0"));
    let mut parts = numbers.split('.').map(|part| part.parse::<u64>().ok());
    let triple = [parts.next()??, parts.next()??, parts.next()??];
    parts.next().is_none().then_some(())?;
    Some((triple, stamp.parse().ok()?))
}

/// Whether `offered` is a later version than `held` (an unreadable one never is).
pub fn newer(offered: &str, held: &str) -> bool {
    match (version(offered), version(held)) {
        (Some(offered), Some(held)) => offered > held,
        (Some(_), None) => true,
        _ => false,
    }
}

/// The version an installer's file name carries (`galaius-desktop_<v>_amd64.deb`, `galaius-desktop-setup-<v>.exe`).
pub fn installer_version(file: &str) -> Option<&str> {
    let named = file
        .strip_prefix("galaius-desktop_")
        .and_then(|rest| rest.strip_suffix("_amd64.deb"))
        .or_else(|| file.strip_prefix("galaius-desktop-setup-").and_then(|rest| rest.strip_suffix(".exe")))?;
    version(named).map(|_| named)
}

#[cfg(test)]
mod tests {
    use super::*;

    const SERVER: &str = "https://galaius.example";

    #[test]
    fn the_platform_stays_google_signs_in_through_the_browser_and_the_rest_leaves() {
        assert_eq!(goes(SERVER, "https://galaius.example/plateform/#chat"), Goes::Stay);
        assert_eq!(goes(SERVER, "https://GALAIUS.example/v1/auth/window/enter"), Goes::Stay);
        assert_eq!(goes(SERVER, "blob:https://galaius.example/1b2c"), Goes::Stay);
        assert_eq!(goes(SERVER, "about:blank"), Goes::Stay);
        assert_eq!(goes(SERVER, "https://galaius.example/plateform/api/auth/google/start?next=/"), Goes::SignIn);
        assert_eq!(goes(SERVER, "https://accounts.google.com/o/oauth2/v2/auth?client_id=1"), Goes::Browser);
        assert_eq!(goes(SERVER, "mailto:someone@example.org"), Goes::Browser);
        // A look-alike host, the same host on another port, a user-info trick: none is the platform.
        assert_eq!(goes(SERVER, "https://galaius.example.evil.test/"), Goes::Browser);
        assert_eq!(goes(SERVER, "https://galaius.example:8443/"), Goes::Browser);
        assert_eq!(goes(SERVER, "https://galaius.example@evil.test/"), Goes::Browser);
        assert_eq!(goes(SERVER, "javascript:alert(1)"), Goes::Nowhere);
        assert_eq!(goes(SERVER, "file:///etc/passwd"), Goes::Nowhere);
    }

    #[test]
    fn a_page_says_only_what_its_kind_may() {
        let page = "https://galaius.example/plateform/";
        assert_eq!(said(SERVER, page, r#"{"kind":"page","gate":true,"theme":"dark"}"#), Some(Said::Page { gate: true, theme: Some("dark".into()) }));
        assert_eq!(
            said(SERVER, page, r##"{"kind":"notify","title":"Fini","link":"#chat/abc"}"##),
            Some(Said::Notify { title: "Fini".into(), body: String::new(), link: Some("#chat/abc".into()) })
        );
        // The app's acts are its own pages' alone; a page of the platform, or anyone else's, never asks for them.
        assert_eq!(said(SERVER, page, r#"{"kind":"password"}"#), None);
        assert_eq!(said(SERVER, "about:blank", r#"{"kind":"retry"}"#), Some(Said::Retry));
        assert_eq!(said(SERVER, "about:blank", r#"{"kind":"notify","title":"x"}"#), None);
        assert_eq!(said(SERVER, "https://evil.test/", r#"{"kind":"page"}"#), None);
        assert_eq!(said(SERVER, page, "not json"), None);
    }

    #[test]
    fn a_notification_opens_a_place_never_an_address() {
        assert_eq!(place(Some("#chat?run=1b2c-3d")).as_deref(), Some("chat?run=1b2c-3d"));
        assert_eq!(place(Some("workflows?workflow=a&workspace=b")).as_deref(), Some("workflows?workflow=a&workspace=b"));
        assert_eq!(place(Some("#javascript:alert(1)")), None);
        assert_eq!(place(Some("#//evil.test/x")), None);
        assert_eq!(place(Some("#chat\"onload=")), None);
        assert_eq!(place(Some("#")), None);
        assert_eq!(place(None), None);
    }

    #[test]
    fn a_starts_word_may_name_a_place() {
        assert_eq!(word_place("galaius://open#chat?run=1b2c").as_deref(), Some("chat?run=1b2c"));
        assert_eq!(word_place("galaius://open"), None);
        assert_eq!(word_place("galaius://elsewhere#chat"), None);
        assert_eq!(word_place("https://galaius.example"), None);
        assert_eq!(word_place(""), None);
    }

    #[test]
    fn a_later_commit_of_the_same_numbers_is_newer() {
        assert!(newer("0.2.0+20261220120000", "0.1.0+20261210014804"));
        assert!(newer("0.2.0+20261221000000", "0.2.0+20261220120000"));
        assert!(!newer("0.2.0+20261220120000", "0.2.0+20261220120000"));
        assert!(!newer("0.1.0+20270101000000", "0.2.0"));
        assert!(!newer("latest", "0.2.0"));
        assert!(newer("0.2.0", "built by hand"));
    }

    #[test]
    fn an_installers_name_carries_its_version() {
        assert_eq!(installer_version("galaius-desktop_0.2.0+20261220120000_amd64.deb"), Some("0.2.0+20261220120000"));
        assert_eq!(installer_version("galaius-desktop-setup-0.2.0+20261220120000.exe"), Some("0.2.0+20261220120000"));
        assert_eq!(installer_version("galaius-desktop_latest_amd64.deb"), None);
        assert_eq!(installer_version("other_0.2.0_amd64.deb"), None);
    }
}
