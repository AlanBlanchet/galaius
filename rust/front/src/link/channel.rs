//! One websocket to the server, on a thread of its own: what the server says goes to the link as it comes, what is handed to
//! `Channel` goes out in order.  It ends once: refused, unreachable, or closed.

use std::fs::File;
use std::io::{self, Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::sync::mpsc::{channel, Receiver, Sender, TryRecvError};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use rustix::event::{poll, PollFd, PollFlags, Timespec};
use rustls::pki_types::{pem::PemObject, CertificateDer, ServerName};
use rustls::{ClientConfig, ClientConnection, RootCertStore, StreamOwned};
use serde::Deserialize;
use tungstenite::client::IntoClientRequest;
use tungstenite::error::ProtocolError;
use tungstenite::http::{HeaderValue, Uri};
use tungstenite::protocol::{frame::coding::CloseCode, CloseFrame, WebSocketConfig};
use tungstenite::{Error, Message, WebSocket};

use crate::mcp::serve::held;

/// A ping proves the connection this often, and its answer is waited this long (`websockets`' `ping_interval` as the Python link
/// sets it, and its `ping_timeout`).
const PING_EVERY: Duration = Duration::from_secs(15);
const PONG_WITHIN: Duration = Duration::from_secs(20);
/// How long a close waits for the server's own.
const CLOSE_WITHIN: Duration = Duration::from_secs(3);
/// Bytes on their way out past which whoever hands more waits.
const FULL: usize = 8 << 20;

/// Where the link goes, said by its worker: the address and token of this computer's enrollment as they stand.
#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct To {
    pub endpoint: String,
    /// Where each beat is posted, and how often.
    pub beat: String,
    pub every: f64,
    pub token: String,
    /// Seconds for the name, the socket and its handshake, each.
    pub open_within: f64,
    /// Bytes of the largest message the server may send.
    pub largest: usize,
}

/// What the server's certificates are checked against, and who asks.
pub struct Trust {
    pub tls: Arc<ClientConfig>,
    pub roots: Vec<CertificateDer<'static>>,
    pub agent: String,
}

impl Trust {
    pub fn read(bundle: &Path, agent: String) -> Result<Self, String> {
        let unread = |error: &dyn std::fmt::Display| format!("the trusted certificates at {} cannot be read: {error}", bundle.display());
        let mut read = Vec::new();
        File::open(bundle).and_then(|mut file| file.read_to_end(&mut read)).map_err(|error| unread(&error))?;
        let roots = CertificateDer::pem_slice_iter(&read).collect::<Result<Vec<_>, _>>().map_err(|error| unread(&error))?;
        let mut store = RootCertStore::empty();
        store.add_parsable_certificates(roots.iter().cloned());
        #[expect(deprecated, reason = "its successor needs a C toolchain this program is not built with; it lacks post-quantum exchanges alone")]
        let provider = Arc::new(rustls::crypto::ring::default_provider());
        let tls = ClientConfig::builder_with_provider(provider)
            .with_safe_default_protocol_versions()
            .map_err(|error| unread(&error))?
            .with_root_certificates(store)
            .with_no_client_auth();
        Ok(Self { tls: Arc::new(tls), roots, agent })
    }
}

#[derive(Debug)]
pub enum Heard {
    Open,
    Text(String),
    /// The answer of ping `n` (`Out::Ping`).
    Pong(u64),
    /// It opened, and is over.
    Closed { code: u16, why: String },
    /// The server answered the handshake with this status.
    Refused(u16),
    Unreachable(String),
}

pub enum Out {
    Text(String),
    Ping(u64),
    /// Say this last, if anything, then close.
    Close(Option<String>),
}

/// Bytes handed over and not yet given to the system.
#[derive(Default)]
pub struct Pending {
    bytes: Mutex<usize>,
    less: Condvar,
}

impl Pending {
    pub fn add(&self, bytes: usize) {
        *held(&self.bytes) += bytes;
    }

    fn sent(&self, bytes: usize) {
        let mut pending = held(&self.bytes);
        *pending = pending.saturating_sub(bytes);
        self.less.notify_all();
    }

    /// Returns once there is room for more, or nothing takes it any more.
    pub fn room(&self) {
        let mut pending = held(&self.bytes);
        while *pending > FULL {
            pending = self.less.wait_timeout(pending, Duration::from_secs(1)).map_or_else(|poisoned| poisoned.into_inner().0, |(pending, _)| pending);
        }
    }
}

/// The link's end of one.
pub struct Channel {
    out: Sender<Out>,
    wake: UnixStream,
    pending: Arc<Pending>,
}

impl Channel {
    /// Opens it to `to`; `tell` hears of it, `Heard::Open` first when it opens.
    pub fn open(to: To, trust: Arc<Trust>, pending: Arc<Pending>, tell: impl Fn(Heard) + Send + 'static) -> io::Result<Self> {
        let (out, orders) = channel();
        let (wake, woken) = UnixStream::pair()?;
        woken.set_nonblocking(true)?;
        let within = pending.clone();
        std::thread::Builder::new().name("channel".to_owned()).spawn(move || {
            let last = match opened(&to, &trust) {
                Ok(socket) => {
                    tell(Heard::Open);
                    Live { socket, orders: &orders, woken, pending: &within, unsent: 0 }.run(&tell)
                }
                Err(refused) => refused,
            };
            // What nobody sends any more leaves room for the next connection's.
            let left: usize = orders.try_iter().map(|out| if let Out::Text(text) = out { text.len() } else { 0 }).sum();
            within.sent(left);
            tell(last);
        })?;
        Ok(Self { out, wake, pending })
    }

    pub fn say(&self, out: Out) {
        let bytes = if let Out::Text(text) = &out { text.len() } else { 0 };
        if self.out.send(out).is_err() {
            self.pending.sent(bytes); // over: its end is on its way to the link
        }
        let _ = (&self.wake).write_all(b".");
    }
}

/// The bytes under the websocket.
enum Wire {
    Plain(TcpStream),
    Tls(Box<StreamOwned<ClientConnection, TcpStream>>),
}

impl Wire {
    fn tcp(&self) -> &TcpStream {
        match self {
            Self::Plain(tcp) => tcp,
            Self::Tls(tls) => &tls.sock,
        }
    }
}

impl Read for Wire {
    fn read(&mut self, into: &mut [u8]) -> io::Result<usize> {
        match self {
            Self::Plain(tcp) => tcp.read(into),
            Self::Tls(tls) => tls.read(into),
        }
    }
}

impl Write for Wire {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        match self {
            Self::Plain(tcp) => tcp.write(bytes),
            Self::Tls(tls) => tls.write(bytes),
        }
    }

    fn flush(&mut self) -> io::Result<()> {
        match self {
            Self::Plain(tcp) => tcp.flush(),
            Self::Tls(tls) => tls.flush(),
        }
    }
}

fn opened(to: &To, trust: &Trust) -> Result<WebSocket<Wire>, Heard> {
    let failed = |error: &dyn std::fmt::Display| Heard::Unreachable(format!("{} unreachable: {error}", to.endpoint));
    let within = Duration::try_from_secs_f64(to.open_within).map_err(|error| failed(&error))?;
    let uri: Uri = to.endpoint.parse().map_err(|error| failed(&error))?;
    let secure = uri.scheme_str() == Some("wss");
    let host = uri.host().ok_or_else(|| failed(&"no host in its address"))?.trim_matches(['[', ']']).to_owned();
    let port = uri.port_u16().unwrap_or(if secure { 443 } else { 80 });
    let mut request = to.endpoint.as_str().into_client_request().map_err(|error| failed(&error))?;
    let bearer = HeaderValue::from_str(&format!("Bearer {}", to.token)).map_err(|_| failed(&"its token is no header value"))?;
    let agent = HeaderValue::from_str(&trust.agent).map_err(|error| failed(&error))?;
    request.headers_mut().insert("Authorization", bearer);
    request.headers_mut().insert("User-Agent", agent);

    let mut last = io::Error::new(io::ErrorKind::NotFound, "its name says no address");
    let mut tcp = None;
    for address in (host.as_str(), port).to_socket_addrs().map_err(|error| failed(&error))? {
        match TcpStream::connect_timeout(&address, within) {
            Ok(opened) => {
                tcp = Some(opened);
                break;
            }
            Err(error) => last = error,
        }
    }
    let tcp = tcp.ok_or_else(|| failed(&last))?;
    let ready = tcp.set_nodelay(true).and_then(|()| tcp.set_read_timeout(Some(within))).and_then(|()| tcp.set_write_timeout(Some(within)));
    ready.map_err(|error| failed(&error))?;
    let wire = if secure {
        let name = ServerName::try_from(host).map_err(|error| failed(&error))?;
        let tls = ClientConnection::new(trust.tls.clone(), name).map_err(|error| failed(&error))?;
        Wire::Tls(Box::new(StreamOwned::new(tls, tcp)))
    } else {
        Wire::Plain(tcp)
    };
    let mut config = WebSocketConfig::default();
    config.max_message_size = Some(to.largest);
    config.max_frame_size = Some(to.largest);
    let socket = match tungstenite::client::client_with_config(request, wire, Some(config)) {
        Ok((socket, _)) => socket,
        Err(tungstenite::HandshakeError::Failure(Error::Http(answer))) => return Err(Heard::Refused(answer.status().as_u16())),
        Err(tungstenite::HandshakeError::Failure(error)) => return Err(failed(&error)),
        Err(tungstenite::HandshakeError::Interrupted(_)) => return Err(failed(&"no answer in time")),
    };
    socket.get_ref().tcp().set_nonblocking(true).map_err(|error| failed(&error))?;
    Ok(socket)
}

struct Live<'a> {
    socket: WebSocket<Wire>,
    orders: &'a Receiver<Out>,
    woken: UnixStream,
    pending: &'a Pending,
    /// Bytes written to the socket and not yet flushed.
    unsent: usize,
}

/// A step that has to wait for the socket is no failure.
fn waits(error: &Error) -> bool {
    matches!(error, Error::Io(io) if io.kind() == io::ErrorKind::WouldBlock)
}

/// Marks the pings sent here from those of the worker (`Out::Ping`).
const OWN_PING: &[u8] = b"link";

impl Live<'_> {
    fn run(mut self, tell: &impl Fn(Heard)) -> Heard {
        let over = self.serve(tell);
        self.pending.sent(self.unsent);
        over
    }

    fn serve(&mut self, tell: &impl Fn(Heard)) -> Heard {
        let (mut pinged, mut ponged) = (Instant::now(), Instant::now());
        let mut closing: Option<Instant> = None;
        let mut said: Option<CloseFrame> = None;
        loop {
            loop {
                match self.socket.read() {
                    Ok(Message::Text(text)) => tell(Heard::Text(text.as_str().to_owned())),
                    Ok(Message::Pong(answer)) => {
                        ponged = Instant::now();
                        if let Ok(number) = <[u8; 8]>::try_from(&answer[..]) {
                            tell(Heard::Pong(u64::from_be_bytes(number)));
                        }
                    }
                    Ok(Message::Close(frame)) => said = frame,
                    Ok(_) => {}
                    Err(error) if waits(&error) => break,
                    Err(error) => return over(said, &error),
                }
            }
            if closing.is_none() {
                loop {
                    let sent = match self.orders.try_recv() {
                        Ok(Out::Text(text)) => {
                            self.unsent += text.len();
                            self.socket.write(Message::text(text))
                        }
                        Ok(Out::Ping(number)) => self.socket.write(Message::Ping(number.to_be_bytes().to_vec().into())),
                        Ok(Out::Close(last)) => {
                            closing = Some(Instant::now());
                            let last = last.map_or(Ok(()), |text| self.socket.write(Message::text(text)));
                            last.and_then(|()| self.socket.close(None))
                        }
                        Err(TryRecvError::Empty) => break,
                        Err(TryRecvError::Disconnected) => {
                            closing = Some(Instant::now());
                            self.socket.close(None)
                        }
                    };
                    match sent {
                        Err(error) if !waits(&error) => return over(said, &error),
                        _ if closing.is_some() => break,
                        _ => {}
                    }
                }
            }
            let now = Instant::now();
            if closing.is_none() && now - pinged >= PING_EVERY && ponged >= pinged {
                pinged = now;
                if let Err(error) = self.socket.write(Message::Ping(OWN_PING.into())) {
                    if !waits(&error) {
                        return over(said, &error);
                    }
                }
            }
            if ponged < pinged && now - pinged >= PONG_WITHIN {
                return Heard::Closed { code: 1011, why: "keepalive ping timeout".to_owned() };
            }
            if closing.is_some_and(|since| now - since >= CLOSE_WITHIN) {
                return Heard::Closed { code: 1006, why: "closed here".to_owned() };
            }
            let full = match self.socket.flush() {
                Ok(()) => {
                    self.pending.sent(std::mem::take(&mut self.unsent));
                    false
                }
                Err(error) if waits(&error) => true,
                Err(error) => return over(said, &error),
            };
            if let Err(error) = self.wait(full, closing.is_some()) {
                return over(said, &Error::Io(error));
            }
        }
    }

    /// Until the socket or whoever hands something out has news, at most a moment.
    fn wait(&mut self, full: bool, closing: bool) -> io::Result<()> {
        let tcp = self.socket.get_ref().tcp();
        let news = if full { PollFlags::IN | PollFlags::OUT } else { PollFlags::IN };
        let mut looked = [PollFd::new(tcp, news), PollFd::new(&self.woken, PollFlags::IN)];
        let most = if closing { 100_000_000 } else { 999_000_000 };
        match poll(&mut looked, Some(&Timespec { tv_sec: 0, tv_nsec: most })) {
            Ok(_) | Err(rustix::io::Errno::INTR) => {}
            Err(error) => return Err(error.into()),
        }
        let mut heard = [0; 256];
        while matches!((&self.woken).read(&mut heard), Ok(1..)) {}
        Ok(())
    }
}

fn over(said: Option<CloseFrame>, error: &Error) -> Heard {
    let why = match error {
        Error::ConnectionClosed | Error::AlreadyClosed => String::new(),
        Error::Protocol(ProtocolError::ResetWithoutClosingHandshake) => "reset without a closing handshake".to_owned(),
        other => other.to_string(),
    };
    match said {
        Some(frame) => Heard::Closed { code: frame.code.into(), why: frame.reason.as_str().to_owned() },
        // Closed with no status (RFC 6455, 7.1.5), or not closed at all.
        None if why.is_empty() => Heard::Closed { code: CloseCode::Status.into(), why },
        None => Heard::Closed { code: CloseCode::Abnormal.into(), why },
    }
}
