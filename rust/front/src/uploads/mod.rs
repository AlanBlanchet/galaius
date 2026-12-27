//! What an agent run uploads, held to a budget every run of the computer shares, so the person's own traffic finds the
//! line free (`agent_upload_kbit`; off by default).
//!
//! `uploads paced` starts beside a run's agent CLI the relay its connections go through (`relay`), named in its
//! environment as any HTTPS proxy, then becomes that CLI: same process, same output.  The relay passes the encrypted bytes
//! on as they come, opening nothing, and ends with the run.  Each asks the shared file (`budget`) when it may send: no
//! process of its own holds the budget, so none has to live for the others.  The person's own conversations go first, the runs
//! their agents start next, a repository or a copy last (`budget::Turn`).

mod budget;
mod relay;

use std::ffi::OsString;
use std::net::{Ipv4Addr, Shutdown, TcpListener, TcpStream};
use std::os::fd::OwnedFd;
use std::os::unix::process::CommandExt;
use std::path::PathBuf;
use std::process::{Command, ExitCode, Stdio};

use crate::agents::ask::fresh_id;
use crate::process::leading;
use crate::resident::{number, Resident};
use budget::{Budget, Turn};
use relay::{reached, up, Relay};

/// The name the CLI signs in to its relay with, by which a galaius process knows such an address (`galaius.host.uploads`).
const USER: &str = "galaius-uploads";
/// A run's relay reads its secret here, never on its command line.
const SECRET: &str = "GALAIUS_UPLOADS_SECRET";
/// Where the CLIs and the tools under them look for a proxy, and for the addresses reached without it.
const PROXY: [&str; 2] = ["HTTPS_PROXY", "https_proxy"];
const DIRECT: [&str; 2] = ["NO_PROXY", "no_proxy"];
const THIS_COMPUTER: &str = "localhost,127.0.0.1,::1";

/// Whose bytes they are, as the command lines here say it.
fn turn(word: &OsString) -> Result<Turn, String> {
    match word.to_str() {
        Some("person") => Ok(Turn::Person),
        Some("agents") => Ok(Turn::Agents),
        Some("last") => Ok(Turn::Last),
        _ => Err(format!("person, agents or last, not {}", word.to_string_lossy())),
    }
}

/// `uploads paced <kbit/s> <person|agents> <the agent's command line>`.
pub struct Paced {
    kbit: u64,
    whose: OsString,
    agent: Vec<OsString>,
}

impl Paced {
    /// The address of a relay just started for this process.
    fn relay(&self) -> std::io::Result<String> {
        let secret = fresh_id().ok_or(std::io::ErrorKind::NotFound)?;
        let door = TcpListener::bind((Ipv4Addr::LOCALHOST, 0))?;
        let port = door.local_addr()?.port();
        let mut relay = Command::new(std::env::current_exe()?);
        // The door is its input: a connection made before it runs waits there.
        relay.args(["uploads", "relay", &self.kbit.to_string()]).arg(&self.whose).arg(std::process::id().to_string()).env(SECRET, &secret);
        leading(&mut relay).stdin(Stdio::from(OwnedFd::from(door))).stdout(Stdio::null()).stderr(Stdio::null()).spawn()?;
        Ok(format!("http://{USER}:{secret}@127.0.0.1:{port}"))
    }
}

impl Resident for Paced {
    const CALL: [&'static str; 2] = ["uploads", "paced"];
    const TAKES: &'static str = "<kbit/s> <person|agents> <command> [arguments]";

    fn read(words: &[OsString]) -> Result<Self, String> {
        match words {
            [kbit, whose, agent @ ..] if !agent.is_empty() => Ok(Self { kbit: number(kbit)?, whose: turn(whose).map(|_| whose.clone())?, agent: agent.to_vec() }),
            _ => Err(Self::usage()),
        }
    }

    fn run(self) -> ExitCode {
        let mut agent = Command::new(&self.agent[0]);
        agent.args(&self.agent[1..]);
        // The person's own proxy is the way out of his network: the run keeps it, unpaced.  So does one whose relay cannot start.
        if !PROXY.iter().any(|name| std::env::var_os(name).is_some_and(|value| !value.is_empty())) {
            match self.relay() {
                Ok(address) => {
                    agent.envs(PROXY.map(|name| (name, address.clone())));
                    for name in DIRECT {
                        let own = std::env::var(name).ok().filter(|own| !own.is_empty());
                        agent.env(name, own.map_or_else(|| THIS_COMPUTER.to_owned(), |own| format!("{own},{THIS_COMPUTER}")));
                    }
                }
                Err(why) => eprintln!("galaius-front: this run's uploads are not paced: {why}"),
            }
        }
        let why = agent.exec();
        eprintln!("ERROR: galaius-front: {}: {why}", self.agent[0].to_string_lossy());
        ExitCode::from(127)
    }
}

/// The runs' own folder, where their budget is.
fn budget(kbit: u64) -> Budget {
    Budget::new(&std::env::var_os("XDG_RUNTIME_DIR").map_or_else(std::env::temp_dir, PathBuf::from).join("galaius"), kbit)
}

/// `uploads turn <kbit/s> <person|agents|last> <bytes>`: ends once a program of galaius's own may send so many.
pub struct Awaited {
    kbit: u64,
    turn: Turn,
    bytes: usize,
}

impl Resident for Awaited {
    const CALL: [&'static str; 2] = ["uploads", "turn"];
    const TAKES: &'static str = "<kbit/s> <person|agents|last> <bytes>";

    fn read(words: &[OsString]) -> Result<Self, String> {
        let [kbit, whose, bytes] = words else { return Err(Self::usage()) };
        Ok(Self { kbit: number(kbit)?, turn: turn(whose)?, bytes: number(bytes)? })
    }

    fn run(self) -> ExitCode {
        budget(self.kbit).await_turn(self.turn, self.bytes);
        ExitCode::SUCCESS
    }
}

/// `uploads through <kbit/s> <person|agents|last> <host:port>`: its input to that place and what comes back to its output, as
/// `ssh -o ProxyCommand` asks: what a program sends over ssh takes its turn too.
pub struct Through {
    kbit: u64,
    turn: Turn,
    place: String,
}

impl Resident for Through {
    const CALL: [&'static str; 2] = ["uploads", "through"];
    const TAKES: &'static str = "<kbit/s> <person|agents|last> <host:port>";

    fn read(words: &[OsString]) -> Result<Self, String> {
        let [kbit, whose, place] = words else { return Err(Self::usage()) };
        Ok(Self { kbit: number(kbit)?, turn: turn(whose)?, place: place.to_str().ok_or_else(Self::usage)?.to_owned() })
    }

    fn run(self) -> ExitCode {
        let Some(mut server) = reached(&self.place) else {
            eprintln!("ERROR: galaius-front: {} does not answer", self.place);
            return ExitCode::FAILURE;
        };
        let _ = server.set_nodelay(true);
        resends_steadily(&server);
        let Ok(mut back) = server.try_clone() else { return ExitCode::FAILURE };
        std::thread::spawn(move || {
            let _ = up(&budget(self.kbit), self.turn, &[], &mut std::io::stdin().lock(), &mut server, &self.place, || true);
            let _ = server.shutdown(Shutdown::Write);
        });
        // Not `io::stdout`: it holds a line back until its end.
        let mut out = std::fs::File::from(match rustix::io::fcntl_dupfd_cloexec(std::io::stdout(), 3) {
            Ok(out) => out,
            Err(_) => return ExitCode::FAILURE,
        });
        // Read as `dyn`, so it is copied by hand: from a socket to a pipe `copy` splices, and a splice that waits for the socket holds
        // the pipe, whose reader then waits with it for good.
        let back: &mut dyn std::io::Read = &mut back;
        ExitCode::from(u8::from(std::io::copy(back, &mut out).is_err()))
    }
}

/// `uploads relay <kbit/s> <person|agents> <the agent's pid>`, started by `Paced` with its door as input.
pub struct Relayed {
    kbit: u64,
    turn: Turn,
    agent: i32,
}

impl Resident for Relayed {
    const CALL: [&'static str; 2] = ["uploads", "relay"];
    const TAKES: &'static str = "<kbit/s> <person|agents> <pid>";

    fn read(words: &[OsString]) -> Result<Self, String> {
        let [kbit, whose, agent] = words else { return Err(Self::usage()) };
        Ok(Self { kbit: number(kbit)?, turn: turn(whose)?, agent: number(agent)? })
    }

    fn run(self) -> ExitCode {
        let door = rustix::io::fcntl_dupfd_cloexec(std::io::stdin(), 3).map(TcpListener::from);
        let (Ok(door), Some(secret)) = (door, std::env::var(SECRET).ok()) else { return ExitCode::from(2) };
        let relay = Relay::new(USER, &secret, budget(self.kbit), self.turn);
        ExitCode::from(u8::from(relay.serve(&door, self.agent).is_err()))
    }
}

/// The bytes written to `link` that its other end has not said it received.
fn unanswered(link: &TcpStream) -> Option<u64> {
    use std::os::fd::AsRawFd;
    let mut waits: libc::c_int = 0;
    // SAFETY: SIOCOUTQ (`TIOCOUTQ`) writes one int, into a live one, of a live descriptor.  Neither std nor rustix reads it of a socket.
    let asked = unsafe { libc::ioctl(link.as_raw_fd(), libc::TIOCOUTQ, std::ptr::from_mut(&mut waits)) };
    (asked == 0).then(|| u64::try_from(waits).ok())?
}

/// The longest a lost packet waits to be sent again, in milliseconds, and how the kernel names it (6.15 and later; `libc` has no name yet).
const RESENT_WITHIN_MS: libc::c_int = 3_000;
const TCP_RTO_MAX_MS: libc::c_int = 44;

/// What `link` loses is sent again at a steady pace, not each time after twice as long: paced, it has too few packets under way for
/// their answers to tell a loss, and on a line that loses a quarter four in a row leave its server 15 s without a word.  An older
/// kernel does so only of a link with less than four packets under way.
fn resends_steadily(link: &TcpStream) {
    use std::os::fd::AsRawFd;
    for (named, value) in [(libc::TCP_THIN_LINEAR_TIMEOUTS, 1), (TCP_RTO_MAX_MS, RESENT_WITHIN_MS)] {
        let size = std::mem::size_of_val(&value) as libc::socklen_t;
        // SAFETY: the kernel reads one int, a live one, for a live descriptor.  Neither std nor rustix sets these two.  Refused, the link is as
        // any other.
        unsafe { libc::setsockopt(link.as_raw_fd(), libc::IPPROTO_TCP, named, std::ptr::from_ref(&value).cast(), size) };
    }
}

/// The round trip of `link`'s last bytes as the kernel measures it, in microseconds.
fn round_trip(link: &TcpStream) -> Option<u64> {
    use std::os::fd::AsRawFd;
    let mut read = libc::socklen_t::try_from(std::mem::size_of::<libc::tcp_info>()).ok()?;
    // SAFETY: `tcp_info` is plain numbers, for which all zeros is a value; the kernel writes at most `read` bytes, the size of
    // the struct it is given, into a live descriptor's answer.  Neither std nor rustix reads TCP_INFO.
    let info = unsafe {
        let mut info: libc::tcp_info = std::mem::zeroed();
        let asked = libc::getsockopt(link.as_raw_fd(), libc::IPPROTO_TCP, libc::TCP_INFO, std::ptr::from_mut(&mut info).cast(), &mut read);
        (asked == 0).then_some(info)?
    };
    (info.tcpi_rtt > 0).then_some(u64::from(info.tcpi_rtt))
}
