//! The short commands agents ask of the registry (`galaius agents …`), answered from its files without a Python process.
//!
//! Each one reads what the Python command reads and says the same bytes.  Whatever it cannot tell for certain (an option
//! it does not take, a record it cannot read, a run Python would settle) is a `Doubt`: nothing was written yet, and the
//! Python CLI answers the whole command.

pub mod ask;
pub mod caller;
pub mod events;
pub mod ledger;
pub mod list;
pub mod send;
pub mod spawn;
pub mod stream;

use std::ffi::OsString;
use std::io::Write;
use std::path::PathBuf;
use std::process::ExitCode;

use crate::folder::{agents_path, AgentsFolder};
use crate::runtime::Runtime;

/// Set to anything, a command handed to Python says why on stderr.
const WHY: &str = "GALAIUS_FRONT_WHY";

/// Why Python is asked instead.
#[derive(Debug, PartialEq, Eq)]
pub struct Doubt(pub &'static str);

impl From<std::io::Error> for Doubt {
    fn from(_: std::io::Error) -> Self {
        Self("a file it cannot read")
    }
}

pub type Sure<T> = Result<T, Doubt>;

/// This computer as one command sees it: one look, one moment.
pub struct Computer {
    pub home: PathBuf,
    pub folder: AgentsFolder,
    pub now: f64,
}

impl Computer {
    fn here() -> Option<Self> {
        let home = PathBuf::from(std::env::var_os("HOME")?);
        let folder = AgentsFolder::open(&home, &agents_path(&home)).ok()?;
        Some(Self { home, folder, now: std::time::UNIX_EPOCH.elapsed().ok()?.as_secs_f64() })
    }
}

/// What a command prints on its output, and its exit code.
#[derive(Debug, PartialEq, Eq)]
pub struct Printed {
    pub out: String,
    pub err: String,
    pub code: u8,
}

impl From<String> for Printed {
    fn from(out: String) -> Self {
        Self { out, err: String::new(), code: 0 }
    }
}

/// A command line answered whole here (by its files, or by the tool server: `ask`), or left to Python.
pub trait Short: Sized {
    /// Its words after `galaius agents`; None for every form this build does not take.
    fn parse(words: &[&str]) -> Option<Self>;

    /// What it prints.
    fn answer(&self, computer: &Computer) -> Sure<Printed>;

    /// The command line Python is given in place of the one typed, for a command that may have been done when in doubt.
    fn python(&self) -> Option<Vec<String>> {
        None
    }

    /// Its exit code when `argv` is its command line; None for every other one, and for one in doubt left as typed.
    fn answered(argv: &[OsString], runtime: &Runtime) -> Option<ExitCode> {
        let words: Vec<&str> = argv.iter().map(|word| word.to_str()).collect::<Option<_>>()?;
        let ["agents", words @ ..] = words.as_slice() else { return None };
        let asked = Self::parse(words)?;
        let instead: Option<Vec<OsString>> = asked.python().map(|words| words.into_iter().map(OsString::from).collect());
        // A fault of this program (`panic = "abort"`) is one more doubt: nothing was printed yet.
        let (python, left) = (runtime.clone(), instead.clone().unwrap_or_else(|| argv.to_vec()));
        std::panic::set_hook(Box::new(move |_| {
            let _ = python.exec_python(&left, &[]);
        }));
        let answer = Computer::here().ok_or(Doubt("no agents folder to read")).and_then(|computer| asked.answer(&computer));
        drop(std::panic::take_hook());
        match answer {
            Ok(said) => {
                let mut out = std::io::stdout().lock();
                // A reader gone (`| head`) or a full disk: Python ends with this code too.
                eprint!("{}", said.err);
                let written = out.write_all(said.out.as_bytes()).and_then(|()| out.flush()).is_ok();
                Some(ExitCode::from(if written { said.code } else { 120 }))
            }
            Err(Doubt(why)) => {
                if std::env::var_os(WHY).is_some() {
                    eprintln!("galaius-front: left to Python: {why}");
                }
                instead.map(|argv| runtime.exec_python(&argv, &[]))
            }
        }
    }
}

/// The first short command `argv` is the command line of answers it.
macro_rules! shorts {
    ($argv:expr, $runtime:expr; $($short:ty),+ $(,)?) => {
        None$(.or_else(|| <$short as $crate::agents::Short>::answered($argv, $runtime)))+
    };
}
pub(crate) use shorts;

/// The options of a command, each said once at most: `--name value`, `--name=value`, or `--name` alone for a switch.
#[derive(Debug, Default)]
pub struct Options<'a> {
    said: Vec<(&'a str, Option<&'a str>)>,
}

impl<'a> Options<'a> {
    /// None as soon as a word is no option of `takes_value` or `switches`, or one is said twice.
    pub fn read(words: &[&'a str], takes_value: &[&str], switches: &[&str]) -> Option<Self> {
        Self::among(words, takes_value, switches).filter(|(others, _)| others.is_empty()).map(|(_, options)| options)
    }

    /// The words that are no option, in their order, and the options among them.
    pub fn among(words: &[&'a str], takes_value: &[&str], switches: &[&str]) -> Option<(Vec<&'a str>, Self)> {
        let (mut others, mut said): (Vec<&str>, Vec<(&str, Option<&str>)>) = Default::default();
        let mut words = words.iter();
        while let Some(word) = words.next() {
            let (name, value) = match word.split_once('=') {
                _ if !word.starts_with('-') => {
                    others.push(*word);
                    continue;
                }
                Some((name, value)) if takes_value.contains(&name) => (name, Some(value)),
                None if switches.contains(word) => (*word, None),
                // A value that looks like an option is Python's to judge.
                None if takes_value.contains(word) => (*word, Some(*words.next().filter(|value| !value.starts_with('-'))?)),
                _ => return None,
            };
            if said.iter().any(|(other, _)| *other == name) {
                return None;
            }
            said.push((name, value));
        }
        Some((others, Self { said }))
    }

    pub fn value(&self, name: &str) -> Option<&'a str> {
        self.said.iter().find(|(said, _)| *said == name).and_then(|(_, value)| *value)
    }

    pub fn switched(&self, name: &str) -> bool {
        self.said.iter().any(|(said, _)| *said == name)
    }
}

/// `registry.short_id`.
pub fn short_id(run_id: &str) -> &str {
    run_id.get(..8).unwrap_or(run_id)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn options_are_read_once_each_in_the_forms_known() {
        let read = |words: &[&'static str]| Options::read(words, &["--since", "--limit"], &["--all"]);
        let options = read(&["--since", "6h", "--limit=3", "--all"]).unwrap();
        assert_eq!((options.value("--since"), options.value("--limit"), options.switched("--all")), (Some("6h"), Some("3"), true));
        assert!(!read(&[]).unwrap().switched("--all"));
        for left in [&["--since"][..], &["--since", "--all"], &["--all", "--all"], &["--all=true"], &["--no-all"], &["x"], &["--limit", "-1"], &["--help"]] {
            assert!(read(left).is_none(), "{left:?}");
        }
    }
}
