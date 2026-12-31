//! Why a turn ended on an error, in the words of who reads it. What the program, its vendor or its computer wrote stays one
//! press away, whole.

use crate::words::{Language, Words as _};

/// What an error line of a run says to him.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Failure {
    pub says: String,
    /// The vendor's own sentence; None: `says` is it, or it says nothing.
    pub own: Option<String>,
    /// A use limit: a pause, not a failure.
    pub limit: bool,
    /// Going on may work: the same conversation, tried again.
    pub again: bool,
}

/// What stands in an error line (small letters, one of them is enough), what it says, and whether trying again may work. The
/// first that matches speaks: the precise ones stand over the wide ones.
type Known = (&'static [&'static str], fn(Language) -> &'static str, bool);

const KNOWN: [Known; 13] = [
    (&["model is not supported when using", "issue with the selected model", "invalid model:"], |of| of.no_model(), true),
    (&["prompt is too long"], |of| of.too_long(), false),
    (&[" cannot rebuild"], |of| of.history_lost(), false),
    (&["no conversation found with session id", "login folders"], |of| of.history_back(), true),
    (&["catalog access refused (http 40", "no longer linked to its galaius server"], |of| of.pc_unlinked(), true),
    (&["not inside a trusted directory"], |of| of.needs_git(), false),
    (&["machine is offline"], |of| of.pc_away(), true),
    (&["galaius service is not answering", "cannot be reached by the agent catalog", "catalog unreachable", "all connection attempts failed", "name resolution", "name or service not known", "network is unreachable", "connection refused", "reset by peer"], |of| of.pc_alone(), true),
    (&["your message was not delivered"], |of| of.not_delivered(), true),
    (&["no response from", "request timed out", "connection to the api was lost", "stream idle timeout", "idle timeout waiting", "before response.completed", "stream disconnected before completion", "model produced no output"], |of| of.no_answer(), true),
    (&["resumed turn ended in an error", "without a reply", "its turn was cut "], |of| of.cut_before(), true),
    (&["resume refused", "the resumed turn did not start", "resumed provider exited", "automatic resume after the usage limit failed"], |of| of.not_resumed(), true),
    (&[], |of| of.failed(), true),
];

/// A vendor's words for a use limit.
const LIMITS: [&str; 10] = ["usage limit", "quota exceeded", "exceeded your current quota", "exceeded its current quota", "rate limit", "rate_limit", "in quota cooldown", "out of credits", "no prepaid credits remaining", "you've hit your"];
/// The models a limit of their own may shut, the others still running.
const POOLS: [&str; 4] = ["Fable", "Opus", "Sonnet", "Haiku"];
/// How a folder its computer could not put back is said, by that computer, in his words already.
const FOLDER: &str = "Dossier introuvable";

/// The vendor's sentence of an error line: the innermost `message` of its JSON, else the line itself.
fn sentence(text: &str) -> String {
    let mut said = text.trim().to_owned();
    for _ in 0..4 {
        let Ok(serde_json::Value::Object(read)) = serde_json::from_slice(said.as_bytes()) else { break };
        let inner = match read.get("error") {
            Some(serde_json::Value::String(error)) => Some(error.as_str()),
            Some(error) if error.is_object() => error.get("message").and_then(serde_json::Value::as_str),
            _ => read.get("message").and_then(serde_json::Value::as_str),
        };
        let Some(inner) = inner.map(str::trim).filter(|inner| !inner.is_empty()) else { break };
        said = inner.to_owned();
    }
    said
}

pub fn read(text: &str, language: Language) -> Failure {
    let own = sentence(text);
    let low = own.to_ascii_lowercase().replace('\u{2019}', "'");
    let pool = POOLS.into_iter().find(|pool| low.contains(&format!("reached your {} limit", pool.to_ascii_lowercase())));
    if pool.is_some() || LIMITS.iter().any(|limit| low.contains(limit)) || low.contains("reached your ") && low.contains(" limit") {
        let says = pool.map_or_else(|| language.limit().to_owned(), |pool| language.limit_of().replace("{}", pool));
        return Failure { says, own: Some(own), limit: true, again: true };
    }
    if let Some(at) = own.find(FOLDER) {
        return Failure { says: own[at..].to_owned(), own: None, limit: false, again: false };
    }
    // The last one says it for every other.
    let (_, says, again) = KNOWN.iter().find(|(marks, ..)| marks.is_empty() || marks.iter().any(|mark| low.contains(mark))).unwrap_or(&KNOWN[KNOWN.len() - 1]);
    Failure { says: says(language).to_owned(), own: (!own.is_empty()).then_some(own), limit: false, again: *again }
}

#[cfg(test)]
mod tests {
    use super::{read, Language};

    #[test]
    fn an_error_is_said_in_his_words_and_its_own_are_kept() {
        let says = |text: &str| read(text, Language::French);
        let refused = says(r#"{"type":"error","message":"{\"type\":\"error\",\"status\":400,\"error\":{\"message\":\"The 'x-1' model is not supported when using Codex with a ChatGPT account.\"}}"}"#);
        assert_eq!((refused.own.as_deref(), refused.again), (Some("The 'x-1' model is not supported when using Codex with a ChatGPT account."), true));
        assert!(refused.says.contains("modèle"));
        for limit in ["You’ve hit your weekly limit · resets 3pm", "You've reached your Fable limit. Switch to another model", "API Error: Rate limit reached", "Claude usage limit reached"] {
            assert!(says(limit).limit, "{limit}");
        }
        assert!(says("You've reached your Fable limit.").says.contains("Fable"));
        assert!(!says("Prompt is too long · automatic compaction failed").again);
        assert_ne!(says("resume refused: catalog unreachable").says, says("resume refused: no idea").says);
        assert_eq!(says("resume refused: Dossier introuvable : ~/x").says, "Dossier introuvable : ~/x");
        // Nothing known: said as a failure, its words kept; nothing written: nothing to show.
        assert_eq!((says("zzz").own.as_deref(), says(" ").own), (Some("zzz"), None));
        assert_eq!(says("{}").own.as_deref(), Some("{}"));
        assert_eq!(says("zzz").says, says("").says);
    }
}
