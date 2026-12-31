//! What the state asks for (`Effect`), read to its end and said back as events. Whoever draws runs `run` as a task and
//! drops the task to end it: nothing here holds a thread, on a computer or in a tab.

use std::rc::Rc;
use std::time::Duration;

use futures_util::FutureExt as _;
use web_time::Instant;

use crate::ahead::{Ahead, Read};
use crate::api::{Before, Counting, HeldLaunch, Launch, Launched, Listing, BY_AGENTS};
use crate::client::{address, Answer, Ask, Body, Client, Error, Plain};
use crate::platform::{Clock, Pending, Platform};
use crate::state::{Effect, Event};
use crate::stream;

/// How often the list is read again (the open conversation is live; the list follows at this pace; a send reads it at
/// once). Every 5 s with its count, it doubled the server's answer to an open (visual-critic 02b78485: 490-750 ms with the
/// window running, 186-277 ms without).
const LIST_EVERY: Duration = Duration::from_secs(15);
/// The count read again at least this often, else only when the list's top row moved.
const COUNT_EVERY: Duration = Duration::from_secs(60);
/// The longest a list read waits for an open's read still out, and how often it looks.
const LIST_HOLD: Duration = Duration::from_secs(4);
const LIST_LOOK: Duration = Duration::from_millis(100);
/// How long the search's words rest before the server is asked (each key press asks nothing).
const SEARCH_REST: Duration = Duration::from_millis(250);

/// How often a start its server holds is asked about.
const HELD_AGAIN: Duration = Duration::from_secs(2);

/// Why a conversation did not start.
#[derive(Debug, Clone, PartialEq)]
pub enum NoStart {
    /// The server's own words, when it has some.
    Said(Option<String>),
    Failed(Error),
}

/// The reads of one signed-in person's workspace.
#[derive(Clone)]
pub struct Reads<P, C> {
    client: Client<P>,
    clock: C,
    workspace: String,
    /// The account they are of, as it was known when they began.
    owner: Option<String>,
    ahead: Rc<Ahead>,
}

impl<P: Platform, C: Clock> Reads<P, C> {
    pub fn new(client: Client<P>, clock: C, workspace: String) -> Self {
        Self { owner: client.owner(), client, clock, workspace, ahead: Rc::default() }
    }

    /// The same reads, answered at once by what is kept of his: what a screen opens on before the server's answer.
    pub fn kept(&self) -> Self {
        Self { client: self.client.kept(), ..self.clone() }
    }

    /// Whether what `other` read may stand here: the same account's, of the same workspace.
    pub fn is_as(&self, other: &Self) -> bool {
        (&self.owner, &self.workspace) == (&other.owner, &other.workspace)
    }

    /// The session its server last answered (`Session::mark`).
    pub fn mark(&self) -> Option<String> {
        self.client.mark()
    }

    /// The one signed in, for a screen that reads by itself.
    pub fn client(&self) -> Client<P> {
        self.client.clone()
    }

    pub fn workspace(&self) -> &str {
        &self.workspace
    }

    /// `ask`'s answer; asked now, whenever it is awaited.
    pub fn ask<A: Ask + 'static>(&self, ask: A) -> Pending<Result<A::Answer, Error>> {
        self.client.ask(ask)
    }

    /// What stands under the workspace at `parts`, `query` after it (empty: none).
    pub fn get<A: Answer>(&self, parts: &[&str], query: &str) -> Pending<Result<A, Error>> {
        self.ask(Plain::read(format!("{}{query}", self.under(parts))))
    }

    /// `body` written there.
    pub fn write<A: Answer>(&self, parts: &[&str], body: Body) -> Pending<Result<A, Error>> {
        self.send(self.under(parts), body)
    }

    /// `body` written at an address already made (`under`, with what is asked after it).
    pub fn send<A: Answer>(&self, address: String, body: Body) -> Pending<Result<A, Error>> {
        self.ask(Plain::write(address, body))
    }

    /// The address of what stands under the workspace at `parts`.
    pub fn under(&self, parts: &[&str]) -> String {
        address(&[&["workspaces", self.workspace.as_str()], parts].concat())
    }

    /// What stands at `parts`, under no workspace.
    pub fn look<A: Answer>(&self, parts: &[&str]) -> Pending<Result<A, Error>> {
        self.ask(Plain::read(address(parts)))
    }

    /// `body` written at `parts`, which stand under no workspace.
    pub fn shared<A: Answer>(&self, parts: &[&str], body: Body) -> Pending<Result<A, Error>> {
        self.send(address(parts), body)
    }

    /// `launch` until its run is there: one the server holds (its project put on a computer first, that computer away) is
    /// followed, `told` what is happening meanwhile, until told that nobody listens.
    pub async fn start(&self, launch: Launch, told: impl Fn(Option<String>) -> bool) -> Result<String, NoStart> {
        let (workspace, project) = (launch.workspace.clone(), launch.project.clone());
        let mut answer = self.ask(launch).await;
        loop {
            let (held, state) = match answer.map_err(NoStart::Failed)? {
                Launched { run_id: Some(run), .. } => return Ok(run),
                Launched { launch_id: Some(held), state, said, .. } if !Launched::over(&state) => {
                    if !told(said) {
                        return Err(NoStart::Said(None));
                    }
                    (held, state)
                }
                Launched { said, .. } => return Err(NoStart::Said(said)),
            };
            self.clock.rest(HELD_AGAIN).await;
            answer = match self.ask(HeldLaunch { workspace: workspace.clone(), project: project.clone(), launch: held.clone() }).await {
                // A read that did not come is asked again: the start goes on without it.
                Err(Error::Network(_)) => Ok(Launched { launch_id: Some(held), state, ..Launched::default() }),
                other => other,
            };
        }
    }

    pub fn rest(&self, time: Duration) -> Pending<()> {
        self.clock.rest(time)
    }

    /// `run`'s first page asked ahead of its open: the read to run (None: a fresh one is there or out).
    pub fn ahead(&self, run: &str, machine: Option<String>) -> Option<Read> {
        let page = || self.client.clone().first_page(self.workspace.clone(), run.to_owned(), machine);
        self.ahead.start(run, || {
            let page = page();
            async move { page.await.ok() }
        })
    }

    /// What `effect` asks, until it is all read (or `say` answers false: nobody listens). `machine`: the PC a followed run
    /// ran on, as its row says.
    pub async fn run(self, effect: Effect, machine: Option<String>, say: impl Fn(Event) -> bool) {
        let list = |query: &str, before| Listing { workspace: self.workspace.clone(), project: None, query: query.to_owned(), before };
        match effect {
            Effect::None | Effect::SignIn => {}
            Effect::List { .. } => self.list(say).await,
            Effect::ListMore { query, before } => {
                let page = self.ask(list(&query, Some(before))).await;
                say(Event::ListedMore { query, page });
            }
            Effect::Search(query) => {
                // He may type on: this task then ends here.
                self.clock.rest(SEARCH_REST).await;
                // Asked together (the server answers each in 1-4 s): the rows never wait for the count.
                let (rows, count) = (self.ask(list(&query, None)), self.count(&query));
                say(Event::Found { query: query.clone(), rows: rows.await, total: None });
                if let Ok(counted) = count.await {
                    say(Event::FoundTotal { query, total: counted.count });
                }
            }
            Effect::Follow(run) => {
                if let Some(Ok(page)) = self.client.kept().first_page(self.workspace.clone(), run.clone(), None).now_or_never() {
                    if !say(Event::Stream(stream::Update::Kept { run: run.clone(), lines: page.events.lines(true) })) {
                        return;
                    }
                }
                let first = self.ahead.take(&run).await;
                stream::follow(self.client, self.clock, self.workspace, run, machine, first, |update| say(Event::Stream(update))).await;
            }
            Effect::Older { run, channel, before } => {
                let page = self.ask(Before { workspace: self.workspace.clone(), channel, run: run.clone(), before }).await;
                say(Event::Older { run, page });
            }
        }
    }

    fn count(&self, query: &str) -> Pending<Result<<Counting as Ask>::Answer, Error>> {
        self.ask(Counting { workspace: self.workspace.clone(), project: None, query: query.to_owned() })
    }

    /// The list's top page, again and again.
    async fn list(&self, say: impl Fn(Event) -> bool) {
        let (mut top, mut counted) = (None, None::<Instant>);
        loop {
            // An open's read goes first (bounded).
            let held = Instant::now();
            while self.ahead.out() && held.elapsed() < LIST_HOLD {
                self.clock.rest(LIST_LOOK).await;
            }
            let read = self.ask(Listing { workspace: self.workspace.clone(), project: None, query: String::new(), before: None }).await;
            let signed_out = matches!(read, Err(Error::SignedOut));
            let now_top = read.as_ref().ok().and_then(|rows| rows.first()).map(|row| (row.run_id.clone(), row.updated_at));
            if !say(Event::Listed(read)) || signed_out {
                return;
            }
            // The count after the rows (the rows draw first): when the top row moved, or once in a while.
            if std::mem::replace(&mut top, now_top.clone()) != now_top || counted.is_none_or(|at| at.elapsed() >= COUNT_EVERY) {
                if let Ok(total) = self.count(BY_AGENTS).await {
                    say(Event::Counted(total.count));
                    counted = Some(Instant::now());
                }
            }
            self.clock.rest(LIST_EVERY).await;
        }
    }
}
