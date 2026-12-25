//! A command that writes, asked of the computer's tool server (`galaius.server.shared`), which holds the code that decides
//! what may be sent and started, and runs it as this process (`galaius.agents.turns.commands`): one connection in place of
//! a Python process.  No server listening: the command is Python's.
//!
//! The server does nothing before it is told to go on, so until then the whole command can still be Python's.

use std::io::{BufRead, BufReader, Read, Write};
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::time::Duration;

use serde::Deserialize;
use serde_json::{json, Value};

use super::{Computer, Doubt, Printed, Sure};
use crate::mcp::relay::{own_caller, private, HELLO};
use crate::runtime::Runtime;

/// Longest a server may take to say whether it takes the command.
const TAKES_WITHIN: Duration = Duration::from_secs(10);
/// `SharedEndpoint.SWITCH_VARIABLE`, and what configures galaius through a process's environment (`CONFIGURING`), which a
/// shared server cannot honour.
const SWITCH: &str = "GALAIUS_SHARED_MCP";
const CONFIGURING: [&str; 4] = ["GALAIUS_MODELS_JSON", "GALAIUS_CONFIGURED_PROVIDERS", "GALAIUS_SCRATCH", "GALAIUS_MEDIA_RELAY"];

/// What becomes of a command whose server went away, or stayed silent, once it had been told to go on.
pub enum Lost {
    /// Asked again of Python, which does it once; also when nothing came within the time given.
    Again(Duration),
    /// Said, and left there: asked again, it could be done twice.
    Said(&'static str),
}

/// Where the Python server of this program's runtime listens (`SharedEndpoint.python_of`).
fn socket(computer: &Computer) -> Sure<PathBuf> {
    let runtime = Runtime::here().map_err(|_| Doubt("no runtime of its own"))?;
    let named = format!("{}\0{}", runtime.root().display(), computer.folder.path.display());
    let key: String = ring::digest::digest(&ring::digest::SHA256, named.as_bytes()).as_ref()[..8].iter().map(|byte| format!("{byte:02x}")).collect();
    let folder = std::env::var_os("XDG_RUNTIME_DIR").filter(|folder| !folder.is_empty());
    Ok(folder.map_or_else(|| computer.home.join(".galaius/run"), |folder| PathBuf::from(folder).join("galaius")).join(format!("mcp-{key}.sock")))
}

/// What `command` (`turns.commands.COMMAND`) prints, done by the server.
pub fn asked(computer: &Computer, command: &Value, lost: Lost) -> Sure<Printed> {
    if std::env::var_os(SWITCH).is_some_and(|value| value == "0") || CONFIGURING.iter().any(|name| std::env::var_os(name).is_some_and(|value| !value.is_empty())) {
        return Err(Doubt("a caller the shared server does not serve"));
    }
    let path = socket(computer)?;
    private(path.parent().ok_or(Doubt("no folder for the server's socket"))?)?;
    let link = UnixStream::connect(&path).map_err(|_| Doubt("no tool server listens"))?;
    let (mut link, mut lines) = (link.try_clone()?, BufReader::new(link));
    link.set_read_timeout(Some(TAKES_WITHIN))?;
    let mut caller = own_caller();
    caller["command"] = command.clone();
    link.write_all(format!("{}\n", json!({"jsonrpc": "2.0", "method": HELLO, "params": caller})).as_bytes())?;
    let mut line = String::new();
    lines.read_line(&mut line)?;
    if line.trim_end() != "true" {
        return Err(Doubt("a command the tool server does not take"));
    }
    let wait = match lost {
        Lost::Again(wait) => Some(wait),
        Lost::Said(_) => {
            // The hook set (`Short::answered`) would ask it again of Python.
            drop(std::panic::take_hook());
            None
        }
    };
    link.set_read_timeout(wait)?;
    link.write_all(b"go\n")?;
    match (printed(&mut lines), lost) {
        (Some(printed), _) => Ok(printed),
        (None, Lost::Again(_)) => Err(Doubt("the tool server went away")),
        (None, Lost::Said(said)) => Ok(Printed { out: String::new(), err: format!("ERROR: {said}\n"), code: 1 }),
    }
}

fn printed(lines: &mut impl BufRead) -> Option<Printed> {
    /// `turns.commands.Printed`.
    #[derive(Deserialize)]
    struct Said {
        out: String,
        err: String,
        code: u8,
    }
    let mut line = String::new();
    lines.read_line(&mut line).ok()?;
    let Said { out, err, code } = serde_json::from_str(&line).ok()?;
    Some(Printed { out, err, code })
}

/// 32 hexadecimal digits, as a command's own messages carry (`secrets.token_hex`).
pub fn fresh_id() -> Option<String> {
    let mut bytes = [0u8; 16];
    std::fs::File::open("/dev/urandom").ok()?.read_exact(&mut bytes).ok()?;
    Some(bytes.iter().map(|byte| format!("{byte:02x}")).collect())
}
