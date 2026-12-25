//! The user's session bus (D-Bus), as little of it as an icon in the panel takes: calls and signals sent, calls answered,
//! each on the one connection the caller reads.

use std::io::{self, Read, Write};
use std::os::linux::net::SocketAddrExt;
use std::os::unix::net::{SocketAddr, UnixStream};
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, Instant};

/// A message larger than this is none this program is sent.
const LARGEST: usize = 1 << 24;
/// How long the bus itself may take to answer.
const WITHIN: Duration = Duration::from_secs(10);

pub type Pictures = Vec<(i32, Arc<Vec<u8>>)>;

/// A value under the name of its type: what a property holds.
#[derive(Debug, Clone, PartialEq)]
pub enum Value {
    Text(String),
    Path(&'static str),
    Flag(bool),
    Int(i32),
    Count(u32),
    Texts(Vec<String>),
    /// Square pictures: a side, and its ARGB bytes.
    Pictures(Pictures),
    /// A title, and what is said under it.
    ToolTip(&'static str, String),
}

impl Value {
    fn signature(&self) -> &'static str {
        match self {
            Self::Text(_) => "s",
            Self::Path(_) => "o",
            Self::Flag(_) => "b",
            Self::Int(_) => "i",
            Self::Count(_) => "u",
            Self::Texts(_) => "as",
            Self::Pictures(_) => "a(iiay)",
            Self::ToolTip(..) => "(sa(iiay)ss)",
        }
    }
}

pub type Properties = Vec<(&'static str, Value)>;

/// A body or a header as it goes on the wire: every value on its own alignment, counted from the start of the message.
#[derive(Default)]
pub struct Wire(Vec<u8>);

impl Wire {
    fn align(&mut self, to: usize) {
        self.0.resize(self.0.len().next_multiple_of(to), 0);
    }

    pub fn count(&mut self, value: u32) -> &mut Self {
        self.align(4);
        self.0.extend(value.to_le_bytes());
        self
    }

    pub fn int(&mut self, value: i32) -> &mut Self {
        self.count(value.cast_unsigned())
    }

    pub fn flag(&mut self, value: bool) -> &mut Self {
        self.count(value.into())
    }

    pub fn text(&mut self, value: &str) -> &mut Self {
        self.count(u32::try_from(value.len()).unwrap_or(0));
        self.0.extend(value.as_bytes());
        self.0.push(0);
        self
    }

    fn bytes(&mut self, value: &[u8]) -> &mut Self {
        self.0.extend(value);
        self
    }

    fn signature(&mut self, value: &str) -> &mut Self {
        self.0.push(u8::try_from(value.len()).unwrap_or(0));
        self.0.extend(value.as_bytes());
        self.0.push(0);
        self
    }

    /// An array whose elements start on `to`: `each` writes them all.
    pub fn array(&mut self, to: usize, each: impl FnOnce(&mut Self) -> &mut Self) -> &mut Self {
        let at = self.count(0).0.len();
        self.align(to);
        let first = self.0.len();
        each(self);
        let length = u32::try_from(self.0.len() - first).unwrap_or(0);
        self.0[at - 4..at].copy_from_slice(&length.to_le_bytes());
        self
    }

    /// A structure, or an entry of a dictionary.
    pub fn structure(&mut self, each: impl FnOnce(&mut Self) -> &mut Self) -> &mut Self {
        self.align(8);
        each(self);
        self
    }

    fn pictures(&mut self, pictures: &[(i32, Arc<Vec<u8>>)]) -> &mut Self {
        self.array(8, |wire| {
            for (side, bytes) in pictures {
                wire.structure(|wire| wire.int(*side).int(*side).array(1, |wire| wire.bytes(bytes)));
            }
            wire
        })
    }

    /// The type of the value written next, in an array of values of any type.
    pub fn typed(&mut self, signature: &str) -> &mut Self {
        self.signature(signature)
    }

    pub fn variant(&mut self, value: &Value) -> &mut Self {
        self.signature(value.signature());
        match value {
            Value::Text(text) => self.text(text),
            Value::Path(path) => self.text(path),
            Value::Flag(flag) => self.flag(*flag),
            Value::Int(value) => self.int(*value),
            Value::Count(value) => self.count(*value),
            Value::Texts(texts) => self.array(4, |wire| texts.iter().fold(wire, |wire, text| wire.text(text))),
            Value::Pictures(pictures) => self.pictures(pictures),
            Value::ToolTip(title, said) => self.structure(|wire| wire.text("").pictures(&[]).text(title).text(said)),
        }
    }

    pub fn properties(&mut self, properties: &Properties) -> &mut Self {
        self.array(8, |wire| properties.iter().fold(wire, |wire, (name, value)| wire.structure(|wire| wire.text(name).variant(value))))
    }
}

/// What a message holds, read in order; None past its end or where it is not what was asked for.
pub struct Reader<'a> {
    bytes: &'a [u8],
    at: usize,
}

impl<'a> Reader<'a> {
    fn align(&mut self, to: usize) {
        self.at = self.at.next_multiple_of(to);
    }

    fn take(&mut self, length: usize) -> Option<&'a [u8]> {
        let found = self.bytes.get(self.at..self.at.checked_add(length)?)?;
        self.at += length;
        Some(found)
    }

    pub fn count(&mut self) -> Option<u32> {
        self.align(4);
        Some(u32::from_le_bytes(self.take(4)?.try_into().ok()?))
    }

    pub fn int(&mut self) -> Option<i32> {
        self.count().map(u32::cast_signed)
    }

    fn string(&mut self, length: usize) -> Option<&'a str> {
        let text = std::str::from_utf8(self.take(length)?).ok()?;
        self.take(1).map(|_| text)
    }

    pub fn text(&mut self) -> Option<&'a str> {
        let length = self.count()?;
        self.string(length as usize)
    }

    fn signature(&mut self) -> Option<&'a str> {
        let length = self.take(1)?[0];
        self.string(length.into())
    }

    /// Each element of an array whose elements start on `to`, as `each` reads it.
    pub fn array<T>(&mut self, to: usize, mut each: impl FnMut(&mut Self) -> Option<T>) -> Option<Vec<T>> {
        let length = self.count()? as usize;
        self.align(to);
        let end = self.at.checked_add(length).filter(|end| *end <= self.bytes.len())?;
        let mut found = Vec::new();
        while self.at < end {
            found.push(each(self)?);
        }
        Some(found)
    }

    pub fn structure<T>(&mut self, each: impl FnOnce(&mut Self) -> Option<T>) -> Option<T> {
        self.align(8);
        each(self)
    }

    /// Past one value nobody here reads, of the simple types a click carries.
    pub fn skip_variant(&mut self) -> Option<()> {
        match self.signature()? {
            "s" | "o" => self.text().map(drop),
            "g" => self.signature().map(drop),
            "y" => self.take(1).map(drop),
            "n" | "q" => {
                self.align(2);
                self.take(2).map(drop)
            }
            "i" | "u" | "b" | "h" => self.count().map(drop),
            "x" | "t" | "d" => {
                self.align(8);
                self.take(8).map(drop)
            }
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Call = 1,
    Return = 2,
    Error = 3,
    Signal = 4,
}

/// One message received.
#[derive(Debug)]
pub struct Message {
    pub kind: Kind,
    serial: u32,
    answers: u32,
    /// Its sender wants no answer.
    silent: bool,
    pub path: String,
    pub member: String,
    sender: String,
    signature: String,
    body: Vec<u8>,
}

impl Message {
    /// Its body as `read` takes it, when it is of the type `signature`.
    pub fn read<T>(&self, signature: &str, read: impl FnOnce(&mut Reader) -> Option<T>) -> Option<T> {
        (self.signature == signature).then(|| read(&mut Reader { bytes: &self.body, at: 0 }))?
    }

    /// How long the message `bytes` start with is, once enough of it is there.
    fn length(bytes: &[u8]) -> io::Result<Option<usize>> {
        let Some(head) = bytes.get(..16) else { return Ok(None) };
        if head[0] != b'l' {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "a message in another byte order"));
        }
        let word = |at: usize| u32::from_le_bytes([head[at], head[at + 1], head[at + 2], head[at + 3]]) as usize;
        let length = (16usize.saturating_add(word(12))).next_multiple_of(8).saturating_add(word(4));
        if length > LARGEST {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "a message too large"));
        }
        Ok(Some(length))
    }

    /// None: one no reader here knows, which the bus lets a reader pass over.
    fn parse(bytes: &[u8]) -> Option<Self> {
        let mut reader = Reader { bytes, at: 4 };
        let kind = [Kind::Call, Kind::Return, Kind::Error, Kind::Signal].into_iter().find(|kind| *kind as u8 == bytes[1])?;
        let body = reader.count()? as usize;
        let serial = reader.count()?;
        let mut message = Self {
            kind,
            serial,
            answers: 0,
            silent: bytes[2] & 1 == 1,
            path: String::new(),
            member: String::new(),
            sender: String::new(),
            signature: String::new(),
            body: Vec::new(),
        };
        reader.array(8, |reader| {
            reader.structure(|reader| {
                let field = reader.take(1)?[0];
                match (field, reader.signature()?) {
                    (1, "o") => reader.text()?.clone_into(&mut message.path),
                    (3, "s") => reader.text()?.clone_into(&mut message.member),
                    (7, "s") => reader.text()?.clone_into(&mut message.sender),
                    (8, "g") => reader.signature()?.clone_into(&mut message.signature),
                    (5, "u") => message.answers = reader.count()?,
                    (_, "s" | "o") => drop(reader.text()?),
                    (_, "g") => drop(reader.signature()?),
                    (_, "u") => drop(reader.count()?),
                    _ => return None,
                }
                Some(())
            })
        })?;
        message.body = bytes.get(bytes.len().checked_sub(body)?..)?.to_vec();
        Some(message)
    }
}

/// Where a call goes, or whom a signal is from.
#[derive(Clone, Copy)]
pub struct Address {
    /// Empty for a signal, which goes to whoever asked for it.
    pub to: &'static str,
    pub path: &'static str,
    pub interface: &'static str,
}

const BUS: Address = Address { to: "org.freedesktop.DBus", path: "/org/freedesktop/DBus", interface: "org.freedesktop.DBus" };

pub struct Bus {
    stream: UnixStream,
    read: Vec<u8>,
    serial: u32,
    /// Received while the answer to a call was waited for.
    kept: Vec<Message>,
}

impl Bus {
    /// The user's own bus, where his panel is.
    pub fn session() -> io::Result<Self> {
        let named = std::env::var("DBUS_SESSION_BUS_ADDRESS").unwrap_or_default();
        let uid = rustix::process::getuid().as_raw();
        let default = [SocketAddr::from_pathname(PathBuf::from(format!("/run/user/{uid}/bus")))];
        let mut last = io::Error::new(io::ErrorKind::NotFound, "no session bus");
        for address in named.split(';').filter_map(address).chain(default) {
            match address.and_then(|address| UnixStream::connect_addr(&address)).and_then(|stream| Self::greet(stream, uid)) {
                Ok(bus) => return Ok(bus),
                Err(error) => last = error,
            }
        }
        Err(last)
    }

    fn greet(mut stream: UnixStream, uid: u32) -> io::Result<Self> {
        use std::fmt::Write as _;
        let mut identity = String::new();
        for digit in uid.to_string().bytes() {
            let _ = write!(identity, "{digit:02x}");
        }
        stream.set_read_timeout(Some(WITHIN))?;
        stream.write_all(format!("\0AUTH EXTERNAL {identity}\r\n").as_bytes())?;
        let mut said = Vec::new();
        while !said.ends_with(b"\r\n") {
            let mut byte = [0];
            stream.read_exact(&mut byte)?;
            said.push(byte[0]);
        }
        if !said.starts_with(b"OK ") {
            return Err(io::Error::new(io::ErrorKind::PermissionDenied, "the session bus refused this user"));
        }
        stream.write_all(b"BEGIN\r\n")?;
        let mut bus = Self { stream, read: Vec::new(), serial: 0, kept: Vec::new() };
        bus.ask(BUS, "Hello", "", |wire| wire)?;
        Ok(bus)
    }

    /// This connection known under `name` too.
    pub fn name(&mut self, name: &str) -> io::Result<()> {
        self.ask(BUS, "RequestName", "su", |wire| wire.text(name).count(0))?;
        Ok(())
    }

    /// From now on this connection hears who takes or leaves the name `name`.
    pub fn watch(&mut self, name: &str) -> io::Result<()> {
        let rule = format!("type='signal',sender='org.freedesktop.DBus',interface='org.freedesktop.DBus',member='NameOwnerChanged',arg0='{name}'");
        self.ask(BUS, "AddMatch", "s", |wire| wire.text(&rule))?;
        Ok(())
    }

    fn send(
        &mut self,
        kind: Kind,
        fields: &[(u8, &str, &str)],
        answers: Option<u32>,
        signature: &str,
        body: impl FnOnce(&mut Wire) -> &mut Wire,
    ) -> io::Result<u32> {
        let mut said = Wire::default();
        body(&mut said);
        self.serial += 1;
        let mut wire = Wire(vec![b'l', kind as u8, 0, 1]);
        wire.count(u32::try_from(said.0.len()).unwrap_or(0)).count(self.serial).array(8, |wire| {
            for (number, kind, value) in fields {
                wire.structure(|wire| wire.bytes(&[*number]).signature(kind).text(value));
            }
            if let Some(answers) = answers {
                wire.structure(|wire| wire.bytes(&[5]).signature("u").count(answers));
            }
            if !signature.is_empty() {
                wire.structure(|wire| wire.bytes(&[8]).signature("g").signature(signature));
            }
            wire
        });
        wire.align(8);
        wire.0.extend(said.0);
        self.stream.write_all(&wire.0)?;
        Ok(self.serial)
    }

    /// A call whose answer arrives as any message does.
    pub fn call(&mut self, to: Address, member: &str, signature: &str, body: impl FnOnce(&mut Wire) -> &mut Wire) -> io::Result<u32> {
        self.send(Kind::Call, &[(1, "o", to.path), (2, "s", to.interface), (3, "s", member), (6, "s", to.to)], None, signature, body)
    }

    /// A call, once answered; an answer that is an error is one here.
    pub fn ask(&mut self, to: Address, member: &str, signature: &str, body: impl FnOnce(&mut Wire) -> &mut Wire) -> io::Result<Message> {
        let asked = self.call(to, member, signature, body)?;
        let until = Instant::now() + WITHIN;
        loop {
            let Some(message) = self.next(until)? else { return Err(io::Error::new(io::ErrorKind::TimedOut, format!("no answer to {member}"))) };
            match message.kind {
                Kind::Return if message.answers == asked => return Ok(message),
                Kind::Error if message.answers == asked => {
                    let why = message.read("s", |reader| reader.text().map(str::to_owned)).unwrap_or_default();
                    return Err(io::Error::other(format!("{member}: {why}")));
                }
                _ => self.kept.push(message),
            }
        }
    }

    pub fn signal(&mut self, from: Address, member: &str, signature: &str, body: impl FnOnce(&mut Wire) -> &mut Wire) -> io::Result<()> {
        self.send(Kind::Signal, &[(1, "o", from.path), (2, "s", from.interface), (3, "s", member)], None, signature, body).map(drop)
    }

    pub fn answer(&mut self, asked: &Message, signature: &str, body: impl FnOnce(&mut Wire) -> &mut Wire) -> io::Result<()> {
        if asked.silent {
            return Ok(());
        }
        self.send(Kind::Return, &[(6, "s", &asked.sender)], Some(asked.serial), signature, body).map(drop)
    }

    /// `asked` refused, for the reason the bus's own errors name `why` (`UnknownMethod`).
    pub fn refuse(&mut self, asked: &Message, why: &str) -> io::Result<()> {
        if asked.silent {
            return Ok(());
        }
        let name = format!("org.freedesktop.DBus.Error.{why}");
        self.send(Kind::Error, &[(4, "s", &name), (6, "s", &asked.sender)], Some(asked.serial), "", |wire| wire).map(drop)
    }

    /// The next message, waited for until `until`; None when none came.
    pub fn receive(&mut self, until: Instant) -> io::Result<Option<Message>> {
        if self.kept.is_empty() {
            self.next(until)
        } else {
            Ok(Some(self.kept.remove(0)))
        }
    }

    fn next(&mut self, until: Instant) -> io::Result<Option<Message>> {
        loop {
            while let Some(length) = Message::length(&self.read)?.filter(|length| *length <= self.read.len()) {
                let message = Message::parse(&self.read[..length]);
                self.read.drain(..length);
                if message.is_some() {
                    return Ok(message);
                }
            }
            let left = until.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Ok(None);
            }
            self.stream.set_read_timeout(Some(left))?;
            let mut part = [0; 4096];
            match self.stream.read(&mut part) {
                Ok(0) => return Err(io::ErrorKind::UnexpectedEof.into()),
                Ok(length) => self.read.extend_from_slice(&part[..length]),
                Err(error) if matches!(error.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut) => return Ok(None),
                Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
                Err(error) => return Err(error),
            }
        }
    }
}

/// One address of a list like `unix:path=/run/user/1000/bus,guid=…`; None for a transport this program does not speak.
fn address(said: &str) -> Option<io::Result<SocketAddr>> {
    said.strip_prefix("unix:")?.split(',').find_map(|part| {
        let (key, value) = part.split_once('=')?;
        let value = unescaped(value);
        match key {
            "path" => Some(SocketAddr::from_pathname(<std::ffi::OsStr as std::os::unix::ffi::OsStrExt>::from_bytes(&value))),
            "abstract" => Some(SocketAddr::from_abstract_name(value)),
            _ => None,
        }
    })
}

/// `%2f` and the like as the bytes they stand for.
fn unescaped(value: &str) -> Vec<u8> {
    let (mut found, mut rest) = (Vec::new(), value.as_bytes());
    while let [first, after @ ..] = rest {
        let byte = (*first == b'%').then(|| after.get(..2)).flatten().and_then(|digits| u8::from_str_radix(std::str::from_utf8(digits).ok()?, 16).ok());
        found.push(byte.unwrap_or(*first));
        rest = if byte.is_some() { &after[2..] } else { after };
    }
    found
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_address_is_read_as_the_bus_writes_it() {
        let path = |said| address(said).unwrap().unwrap().as_pathname().unwrap().to_str().unwrap().to_owned();
        assert_eq!(path("unix:path=/run/user/1000/bus"), "/run/user/1000/bus");
        assert_eq!(path("unix:guid=ab,path=/tmp/a%20b%2cc"), "/tmp/a b,c");
        assert_eq!(address("unix:abstract=/tmp/dbus-x,guid=1").unwrap().unwrap().as_abstract_name().unwrap(), b"/tmp/dbus-x");
        assert!(address("tcp:host=localhost").is_none() && address("").is_none());
    }

    #[test]
    fn a_message_cut_anywhere_is_none_and_never_a_panic() {
        let mut wire = Wire(vec![b'l', 1, 0, 1]);
        wire.count(0).count(7).array(8, |wire| wire.structure(|wire| wire.bytes(&[1]).signature("o").text("/MenuBar")));
        wire.align(8);
        let whole = Message::parse(&wire.0).unwrap();
        assert_eq!((whole.path.as_str(), whole.serial, whole.kind), ("/MenuBar", 7, Kind::Call));
        assert_eq!(Message::length(&wire.0).unwrap(), Some(wire.0.len()));
        for end in 16..wire.0.len() - 8 {
            assert!(Message::parse(&wire.0[..end]).is_none(), "{end}");
        }
        let mut lies = wire.0.clone();
        lies[12..16].copy_from_slice(&u32::MAX.to_le_bytes());
        assert!(Message::length(&lies).is_err() && Message::parse(&lies).is_none());
    }
}
