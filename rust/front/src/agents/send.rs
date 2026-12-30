//! `agents send`: the message has an id before anything is asked, so one whose server went away before it answered is asked
//! again of Python under that id, under which it is recorded once.

use std::time::Duration;

use serde_json::json;

use super::ask::{asked, fresh_id, Lost};
use super::{Computer, Options, Printed, Short, Sure};

/// Longest the server may take: past it Python asks too, under the same id.
const ANSWERS_WITHIN: Duration = Duration::from_secs(90);

#[derive(Debug, PartialEq)]
pub struct Send {
    run: String,
    message: String,
    fyi: bool,
    title: Option<String>,
    id: String,
}

impl Short for Send {
    fn parse(words: &[&str]) -> Option<Self> {
        let ["send", words @ ..] = words else { return None };
        let (said, options) = Options::among(words, &["--message-id", "--title"], &["--fyi"])?;
        let [run, message] = said.as_slice() else { return None };
        let id = options.value("--message-id").map_or_else(fresh_id, |id| Some(id.to_owned())).filter(|id| !id.is_empty())?;
        let title = options.value("--title").map(str::to_owned);
        (!run.is_empty()).then(|| Self { run: (*run).to_owned(), message: (*message).to_owned(), fyi: options.switched("--fyi"), title, id })
    }

    fn python(&self) -> Option<Vec<String>> {
        let fyi = self.fyi.then(|| "--fyi".to_owned());
        let title = self.title.as_ref().map(|title| format!("--title={title}"));
        Some(["agents", "send", &self.run, &self.message, "--message-id", &self.id].into_iter().map(str::to_owned).chain(fyi).chain(title).collect())
    }

    fn answer(&self, computer: &Computer) -> Sure<Printed> {
        let mut said = json!({"command": "agents send", "run_id": self.run, "message": self.message, "fyi": self.fyi, "message_id": self.id});
        if let Some(title) = &self.title {
            said["title"] = title.as_str().into();
        }
        asked(computer, &said, Lost::Again(ANSWERS_WITHIN))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_message_has_an_id_before_it_is_sent_and_python_is_given_the_same() {
        let sent = Send::parse(&["send", "abc", "two words", "--fyi"]).unwrap();
        assert!(sent.fyi && sent.id.len() == 32 && sent.id != Send::parse(&["send", "abc", "two words"]).unwrap().id);
        assert_eq!(sent.python().unwrap(), ["agents", "send", "abc", "two words", "--message-id", &sent.id, "--fyi"]);
        let titled = Send::parse(&["send", "abc", "x", "--title", "its title"]).unwrap();
        assert_eq!(titled.python().unwrap()[6..], ["--title=its title"]);
        let given = Send::parse(&["send", "--message-id", "row-1", "abc", ""]).unwrap();
        assert_eq!((given.id.as_str(), given.message.as_str(), given.fyi), ("row-1", "", false));
        for left in [&["send", "abc"][..], &["send", "abc", "x", "y"], &["send", "abc", "-x"], &["send", "abc", "x", "--image", "p"], &["send", "abc", "x", "--cross-project"], &["send", "abc", "x", "--message-id"], &["send", "--help"]] {
            assert_eq!(Send::parse(left), None, "{left:?}");
        }
    }
}
