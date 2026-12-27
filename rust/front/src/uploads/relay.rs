//! One run's way out: a proxy on this computer's own address that only `CONNECT`s, for the holder of the run's secret, and
//! passes both ways the bytes it cannot read.  What goes up leaves when the budget lets it.

use std::io::{self, Read, Write};
use std::net::{Shutdown, TcpListener, TcpStream, ToSocketAddrs};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use base64::prelude::{Engine, BASE64_STANDARD};
use rustix::event::{poll, PollFd, PollFlags};
use rustix::process::{getppid, pidfd_open, Pid, PidfdFlags};

use super::budget::{Budget, Sender, Turn};
use super::{resends_steadily, round_trip, unanswered};

/// A request to connect is this long at most, and this quick.
const ASKED: usize = 16 * 1024;
const ASKED_WITHIN: Duration = Duration::from_secs(30);
/// How a program that sends a repository names itself as it asks (`git`, over https).
const REPOSITORY: &str = "git/";
/// An address is given this long to answer before the next of its place is tried, the last one as long as a program would wait by
/// itself: on a line that loses a quarter, ten seconds are four asks.
const REACHED_WITHIN: Duration = Duration::from_secs(10);
const LAST_WITHIN: Duration = Duration::from_secs(60);
/// What goes up at once: a sixth of a second of a line of 400 kbit/s.
pub const PIECE: usize = 8 * 1024;
/// Beyond this many connections at once, the next waits at the door.
const AT_ONCE: usize = 256;
/// How often a relay whose agent ended looks whether anything it left behind still runs, and how long one is kept that nothing
/// calls while something does.
const LEFT_BEHIND: Duration = Duration::from_millis(300);
const UNCALLED: Duration = Duration::from_secs(60);

pub struct Relay {
    signed: String,
    budget: Budget,
    turn: Turn,
    open: AtomicUsize,
    /// Those of them that carry something: a program that looks at every port of the computer opens one too, now and then.
    carrying: AtomicUsize,
}

impl Relay {
    pub fn new(user: &str, secret: &str, budget: Budget, turn: Turn) -> Arc<Self> {
        Arc::new(Self { signed: format!("Basic {}", BASE64_STANDARD.encode(format!("{user}:{secret}"))), budget, turn, open: AtomicUsize::new(0), carrying: AtomicUsize::new(0) })
    }

    /// Serves until the agent `pid`, its parent, has ended and nothing it left behind calls any more.
    pub fn serve(self: Arc<Self>, door: &TcpListener, pid: i32) -> io::Result<()> {
        let agent = pidfd_open(Pid::from_raw(pid).ok_or(io::ErrorKind::InvalidInput)?, PidfdFlags::empty())?;
        if getppid().map(|parent| parent.as_raw_nonzero().get()) != Some(pid) {
            return Ok(());   // it ended already: the number may be another's
        }
        door.set_nonblocking(true)?;
        let (mut ended, mut called) = (false, Instant::now());
        loop {
            let mut looked = [PollFd::new(door, PollFlags::IN), PollFd::new(&agent, PollFlags::IN)];
            let watched = if ended { &mut looked[..1] } else { &mut looked[..] };
            let wait = ended.then(|| LEFT_BEHIND.try_into().unwrap_or_default());
            let heard = match poll(watched, wait.as_ref()) {
                Err(rustix::io::Errno::INTR) => continue,
                heard => heard?,
            };
            if !ended || self.carrying.load(Ordering::Relaxed) > 0 {
                called = Instant::now();
            } else if heard == 0 && (called.elapsed() > UNCALLED || alone()) {
                return Ok(());
            }
            ended = ended || !looked[1].revents().is_empty();
            while self.open.load(Ordering::Relaxed) < AT_ONCE {
                let Ok((client, _)) = door.accept() else { break };
                self.clone().carry(client);
            }
            if self.open.load(Ordering::Relaxed) >= AT_ONCE {
                std::thread::sleep(LEFT_BEHIND);
            }
        }
    }

    fn carry(self: Arc<Self>, client: TcpStream) {
        self.open.fetch_add(1, Ordering::Relaxed);
        let relay = self.clone();
        let started = std::thread::Builder::new().stack_size(128 * 1024).spawn(move || {
            let _ = relay.carried(client);
            relay.open.fetch_sub(1, Ordering::Relaxed);
        });
        if started.is_err() {
            self.open.fetch_sub(1, Ordering::Relaxed);
        }
    }

    fn carried(&self, mut client: TcpStream) -> io::Result<()> {
        client.set_nonblocking(false)?;
        client.set_read_timeout(Some(ASKED_WITHIN))?;
        let mut asked = Vec::new();
        let ends = loop {
            if let Some(at) = asked.windows(4).position(|end| end == b"\r\n\r\n") {
                break at + 4;
            }
            let mut piece = [0; 2048];
            match client.read(&mut piece)? {
                0 => return Ok(()),
                _ if asked.len() > ASKED => return answer(&mut client, "431 Request Header Fields Too Large"),
                read => asked.extend_from_slice(&piece[..read]),
            }
        };
        let (place, turn) = match self.asked(&asked[..ends]) {
            Ok(asked) => asked,
            Err(refused) => return answer(&mut client, refused),
        };
        let Some(mut server) = reached(&place) else { return answer(&mut client, "502 Bad Gateway") };
        client.set_read_timeout(None)?;
        for link in [&client, &server] {
            link.set_nodelay(true)?;
        }
        resends_steadily(&server);
        client.write_all(b"HTTP/1.1 200 Connection established\r\n\r\n")?;
        let (mut from, mut back, caller) = (client.try_clone()?, server.try_clone()?, client.try_clone()?);
        self.carrying.fetch_add(1, Ordering::Relaxed);
        std::thread::scope(|threads| {
            threads.spawn(move || {
                let _ = io::copy(&mut back, &mut client);
                let _ = client.shutdown(Shutdown::Write);
            });
            let _ = up(&self.budget, turn, &asked[ends..], &mut from, &mut server, &place, || !ended(&caller));
            let _ = server.shutdown(Shutdown::Write);
        });
        self.carrying.fetch_sub(1, Ordering::Relaxed);
        Ok(())
    }

    /// The `host:port` a request asks to be connected to and when what goes there leaves, or how it is refused.
    fn asked(&self, request: &[u8]) -> Result<(String, Turn), &'static str> {
        let request = std::str::from_utf8(request).map_err(|_| "400 Bad Request")?;
        let mut lines = request.split("\r\n");
        let mut first = lines.next().unwrap_or("").split(' ');
        let (method, place) = (first.next(), first.next());
        let said: Vec<(&str, &str)> = lines.filter_map(|line| line.split_once(':')).map(|(name, value)| (name, value.trim())).collect();
        let says = |name: &str, how: &dyn Fn(&str) -> bool| said.iter().any(|(named, value)| named.eq_ignore_ascii_case(name) && how(value));
        let signed = says("proxy-authorization", &|value| value == self.signed);
        let turn = if says("user-agent", &|value| value.starts_with(REPOSITORY)) { Turn::Last } else { self.turn };
        match (signed, method, place) {
            (false, ..) => Err("407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm=\"galaius\""),
            (_, Some("CONNECT"), Some(place)) if place.contains(':') => Ok((place.to_owned(), turn)),
            _ => Err("405 Method Not Allowed"),
        }
    }
}

/// Everything `from` says goes to `server`, at `place`, `first` ahead of it, each piece when the budget lets `turn` send it, while its
/// program `wants` it sent.
pub fn up(budget: &Budget, turn: Turn, first: &[u8], from: &mut impl Read, server: &mut TcpStream, place: &str, wants: impl Fn() -> bool) -> io::Result<()> {
    let (mut piece, mut sender, mut written, mut told, mut arrived) = (vec![0; PIECE], Sender::new(turn), 0u64, 0u64, 0u64);
    let mut send = |sender: &mut Sender, mut bytes: &[u8]| {
        while !bytes.is_empty() {
            let (now, later) = bytes.split_at(budget.take(sender, bytes.len(), &wants));
            if now.is_empty() {
                return Err(io::ErrorKind::ConnectionAborted.into());
            }
            server.write_all(now)?;
            written += now.len() as u64;
            if let (Some(trip), Some(waits)) = (round_trip(server), unanswered(server)) {
                let there = written.saturating_sub(waits).max(arrived);
                budget.heard(place, trip, (written - told, there - arrived));
                (told, arrived) = (written, there);
            }
            bytes = later;
        }
        Ok::<(), io::Error>(())
    };
    send(&mut sender, first)?;
    loop {
        let asked = Instant::now();
        match from.read(&mut piece) {
            Ok(0) => return Ok(()),
            Ok(read) => {
                sender.spoke(asked.elapsed());
                send(&mut sender, &piece[..read])?;
            }
            Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
            Err(error) => return Err(error),
        }
    }
}

/// Whether `link` is over both ways: its server closed, then its program did, or it was reset.  What that program had yet to send is
/// for nobody, and would take the turns of those who still talk.
fn ended(link: &TcpStream) -> bool {
    let mut looked = [PollFd::new(link, PollFlags::empty())];
    poll(&mut looked, Some(&Duration::ZERO.try_into().unwrap_or_default())).is_ok() && looked[0].revents().intersects(PollFlags::HUP | PollFlags::ERR)
}

fn answer(client: &mut TcpStream, said: &str) -> io::Result<()> {
    client.write_all(format!("HTTP/1.1 {said}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").as_bytes())
}

/// Each address of the place in its order, the first that answers.
pub fn reached(place: &str) -> Option<TcpStream> {
    let mut addresses = place.to_socket_addrs().ok()?.peekable();
    while let Some(address) = addresses.next() {
        let within = if addresses.peek().is_some() { REACHED_WITHIN } else { LAST_WITHIN };
        if let Ok(link) = TcpStream::connect_timeout(&address, within) {
            return Some(link);
        }
    }
    None
}

/// Whether this is the last process of its scope, the run's (`ceiling.contained`).  True where none can be read.
fn alone() -> bool {
    let listed = std::fs::read_to_string("/proc/self/cgroup").unwrap_or_default();
    let Some(group) = listed.lines().find_map(|line| line.strip_prefix("0::")).filter(|group| group.ends_with(".scope")) else { return true };
    std::fs::read_to_string(format!("/sys/fs/cgroup{group}/cgroup.procs")).map_or(true, |inside| inside.lines().count() <= 1)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A relay's door, and a server behind it that says back what it is sent once its client is done.
    fn scene(kbit: u64) -> (tempfile::TempDir, String, String) {
        let folder = tempfile::tempdir().unwrap();
        let relay = Relay::new("u", "s", Budget::new(folder.path(), kbit), Turn::Person);
        let (door, server) = (TcpListener::bind("127.0.0.1:0").unwrap(), TcpListener::bind("127.0.0.1:0").unwrap());
        let names = [&door, &server].map(|listener| listener.local_addr().unwrap().to_string());
        std::thread::spawn(move || door.incoming().for_each(|client| relay.clone().carry(client.unwrap())));
        std::thread::spawn(move || {
            for link in server.incoming() {
                let (mut link, mut said) = (link.unwrap(), Vec::new());
                link.read_to_end(&mut said).unwrap();
                link.write_all(&said).unwrap();
            }
        });
        let [door, server] = names;
        (folder, door, server)
    }

    fn call(door: &str, request: &str, body: &[u8]) -> Vec<u8> {
        let mut link = TcpStream::connect(door).unwrap();
        link.write_all(&[request.as_bytes(), body].concat()).unwrap();
        link.shutdown(Shutdown::Write).unwrap();
        let mut said = Vec::new();
        link.read_to_end(&mut said).unwrap();
        said
    }

    #[test]
    fn it_passes_the_bytes_as_they_are_and_no_faster_than_the_budget() {
        let (_folder, door, server) = scene(800);
        let body: Vec<u8> = (0..60_000u32).map(|n| (n % 251) as u8).collect();
        let started = std::time::Instant::now();
        let said = call(&door, &format!("CONNECT {server} HTTP/1.1\r\nHost: x\r\nproxy-authorization: Basic dTpz\r\n\r\n"), &body);
        assert_eq!(said, [b"HTTP/1.1 200 Connection established\r\n\r\n", body.as_slice()].concat());
        assert!(started.elapsed() > Duration::from_millis(350), "{:?}", started.elapsed());
    }

    #[test]
    fn what_a_program_that_left_had_to_say_takes_no_turn() {
        // 60 kB said at 8 kbit/s, a minute's worth; its server closes, then the program: the relay lets go of the server at once.
        let folder = tempfile::tempdir().unwrap();
        let relay = Relay::new("u", "s", Budget::new(folder.path(), 8), Turn::Person);
        let (door, server) = (TcpListener::bind("127.0.0.1:0").unwrap(), TcpListener::bind("127.0.0.1:0").unwrap());
        let mut program = TcpStream::connect(door.local_addr().unwrap()).unwrap();
        relay.clone().carry(door.accept().unwrap().0);
        let place = server.local_addr().unwrap();
        program.write_all(format!("CONNECT {place} HTTP/1.1\r\nProxy-Authorization: Basic dTpz\r\n\r\n").as_bytes()).unwrap();
        let (link, _) = server.accept().unwrap();
        program.write_all(&[7; 60_000]).unwrap();
        link.shutdown(Shutdown::Write).unwrap();
        program.read_to_end(&mut Vec::new()).unwrap();
        assert_eq!(relay.open.load(Ordering::Relaxed), 1, "a program that still talks is heard to its end");
        drop(program);
        let left = Instant::now();
        while relay.open.load(Ordering::Relaxed) > 0 {
            assert!(left.elapsed() < Duration::from_secs(20), "it still sends for a program that left");
            std::thread::sleep(Duration::from_millis(20));
        }
    }

    #[test]
    fn a_repository_goes_last_whoever_sends_it() {
        let relay = Relay::new("u", "s", Budget::new(std::path::Path::new("/none"), 800), Turn::Person);
        for (agent, turn) in [("git/2.43.0", Turn::Last), ("claude-cli/2.1 (git/none)", Turn::Person)] {
            let asked = relay.asked(format!("CONNECT a:443 HTTP/1.1\r\nUser-Agent: {agent}\r\nProxy-Authorization: Basic dTpz\r\n\r\n").as_bytes());
            assert_eq!(asked, Ok(("a:443".to_owned(), turn)));
        }
    }

    #[test]
    fn only_the_run_connects_through_it() {
        let (_folder, door, server) = scene(800);
        for (request, code) in [
            (format!("CONNECT {server} HTTP/1.1\r\n\r\n"), "407"),
            (format!("CONNECT {server} HTTP/1.1\r\nProxy-Authorization: Basic dTpx\r\n\r\n"), "407"),
            ("GET http://example.com/ HTTP/1.1\r\nProxy-Authorization: Basic dTpz\r\n\r\n".to_owned(), "405"),
            ("CONNECT 127.0.0.1:1 HTTP/1.1\r\nProxy-Authorization: Basic dTpz\r\n\r\n".to_owned(), "502"),
        ] {
            let said = String::from_utf8(call(&door, &request, b"")).unwrap();
            assert_eq!(said.split(' ').nth(1), Some(code), "{request}");
        }
    }
}
