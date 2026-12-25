//! The command lines galaius starts itself and nobody types (`line wait`, `hub serve`): each a process that stays.

use std::ffi::OsString;
use std::process::ExitCode;

use serde::de::DeserializeOwned;

pub trait Resident: Sized {
    /// The two words that name it.
    const CALL: [&'static str; 2];
    /// What follows them.
    const TAKES: &'static str;

    /// What it was started with; Err says what this build cannot read of it.
    fn read(words: &[OsString]) -> Result<Self, String>;

    fn run(self) -> ExitCode;

    fn usage() -> String {
        format!("usage: {} {}", Self::CALL.join(" "), Self::TAKES)
    }

    /// Its exit code when `argv` is its command line; None for every other one.
    fn answer(argv: &[OsString]) -> Option<ExitCode> {
        let [first, second, words @ ..] = argv else { return None };
        (Self::CALL[0] == first && Self::CALL[1] == second).then(|| match Self::read(words) {
            Ok(asked) => asked.run(),
            Err(why) => {
                eprintln!("ERROR: galaius-front: {why}");
                ExitCode::from(2)
            }
        })
    }
}

/// `word`, a JSON value galaius wrote on the command line; `what` names it.
pub fn json<T: DeserializeOwned>(word: &OsString, what: &str) -> Result<T, String> {
    let text = word.to_str().ok_or_else(|| format!("unreadable {what}: not text"))?;
    serde_json::from_str(text).map_err(|error| format!("unreadable {what}: {error}"))
}

pub fn number<T: std::str::FromStr>(word: &OsString) -> Result<T, String> {
    word.to_str().and_then(|text| text.parse().ok()).ok_or_else(|| format!("not a number: {}", word.to_string_lossy()))
}

/// The first resident `argv` is the command line of answers it.
macro_rules! residents {
    ($argv:expr; $($resident:ty),+ $(,)?) => {
        None$(.or_else(|| <$resident as $crate::resident::Resident>::answer($argv)))+
    };
}
pub(crate) use residents;
