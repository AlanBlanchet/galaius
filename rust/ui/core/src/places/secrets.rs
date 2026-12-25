//! What a person never reads in what an agent ran: the value of a password, a session, a token or a key. The name before it
//! stays.

use std::borrow::Cow;
use std::sync::LazyLock;

use regex::Regex;

/// A value is masked only where it is one: a password from 4 characters, a session, token, key or cookie from 16 (a
/// session's name is no secret), an authorization's credential after its scheme word, a key by its maker's own beginning.
static SECRETS: LazyLock<Vec<Regex>> = LazyLock::new(|| {
    [
        r#"(?i)\b((?:[\w-]*(?:password|passwd)[\w-]*)["']?\s*[=:]\s*["']?)[^"'\s;,&)\]]{4,}"#,
        r#"(?i)\b((?:[\w-]*(?:session|token|secret|api[_-]?key|apikey|cookie)[\w-]*)["']?\s*[=:]\s*["']?)[^"'\s;,&)\]]{16,}"#,
        r#"(?i)\b(authorization["']?\s*[=:]\s*["']?(?:Bearer|Basic|Token)?\s*)[^"'\s;,&)\]]{8,}"#,
        r"\b(Bearer\s+)[\w.~+/=-]{8,}",
        r"\b()(?:(?:sk|pk|rk)-[\w-]{16,}|gh[pousr]_\w{20,}|xox[abp]-[\w-]{10,})",
    ]
    .into_iter()
    .filter_map(|pattern| Regex::new(pattern).ok())
    .collect()
});

/// `text`, each secret's value masked.
pub fn masked(text: &str) -> Cow<'_, str> {
    SECRETS.iter().fold(Cow::Borrowed(text), |text, secret| match secret.replace_all(&text, "${1}••••••") {
        Cow::Borrowed(_) => text,
        Cow::Owned(masked) => Cow::Owned(masked),
    })
}

#[cfg(test)]
mod tests {
    use super::{masked, SECRETS};

    #[test]
    fn a_secrets_value_is_never_read_and_its_name_is() {
        assert_eq!(SECRETS.len(), 5, "every pattern is one this reader knows");
        // Written before its value, and what stays of it.
        let value = |long: usize| "x1".repeat(long);
        for (before, value, after) in [
            ("PASSWORD=", value(4), " ls"),
            ("app_session: ", value(10), ""),
            ("curl -H 'Authorization: Basic ", value(6), "'"),
            ("use ", format!("sk-{}", value(10)), " now"),
        ] {
            assert_eq!(masked(&format!("{before}{value}{after}")), format!("{before}••••••{after}"));
        }
        for plain in ["[session: caller-3a62]", "12 tests passed"] {
            assert_eq!(masked(plain), plain);
        }
    }
}
