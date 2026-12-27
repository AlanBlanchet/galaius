# Native front

`front/` builds `galaius-front`, a native program put in front of the Python CLI. It answers a command line only when
its answer is the one Python would give; every other command line, and every doubt, is handed to the Python CLI with
`exec`, unchanged.

| Command line | Answered by |
|---|---|
| `--version`, `-v` | the front, as Python says it (`galaius client X`; Python when the output cannot be written) |
| `agents wait ID… [--timeout S]` | the front while it waits, then Python (same process) says the result |
| `agents list [--session-id ID \| --all-sessions] [--since 6h\|all] [--limit N]` | the front, below |
| `agents events ID [--limit N]` | the front, below |
| `agents send ID MSG [--fyi] [--message-id M]` | this computer's tool server, below |
| `agents spawn [TASK \| --task TASK] …` (a role by `--agent` or `--delegate`, on this computer) | this computer's tool server, below |
| `uploads paced KBIT COMMAND…` (galaius's own) | the agent's command, its uploads within the runs' budget, below |
| `line wait RUN_ID GATES PYTHON` (galaius's own) | the waiter holding a queued spawn's place, below |
| `line gate RUN_ID GATES` (diagnostic) | what the line's gates answer now: `starts`, `places` or `memory` |
| `hub serve TOKEN GATES PYTHON [OOM_SCORE]` (galaius's own) | this computer's dispatcher where asked for, below |
| `mcp relay ENDPOINT [CARRIED]` (galaius's own) | one MCP client's side of the shared server where asked for, below |
| `hub park STATE GATES PYTHON` (galaius's own) | the Python dispatcher while it only waits, below |
| everything else | Python |

## The short commands

`agents list` and `agents events` read the registry's files and print what the Python command prints, byte for byte
(`agents::Short`). `galaius` typed or run by an agent is this program where `native_commands` is on (off by default) and
the program starts: the launcher is pointed at it as at a runtime, at each update check and as the setting changes. What
the front cannot prove is a `Doubt`, and the whole command is Python's: a run cut short or still to settle (Python writes
what it finds), a spawn in line, a run galaius did not start, a date for `--since`, an empty listing, an ending whose
report the asking run may be owed, a setting it knows at its default only. `GALAIUS_FRONT_WHY=1` says why on stderr. A
fault of the program itself hands the command over too.

Differences that remain: a run's ending read by an older release's reader is shown as that reader said it until a Python
listing reads it again; `agents events` reads the copy of a run's stream its keeper brings up to date several times a
second, so for a run at work it may be a second behind; the scope a run's command lives in is not noted on its record.

`agents send` and `agents spawn` are decided in one place, `galaius.agents.turns.commands`, by a Python process that is
there already: the tool server (`galaius.server.shared`), asked over its socket to run the command as this process and say
what it prints (`agents::ask`). It does nothing before it is told to go on, so with no server listening, or one that does
not take the command, Python runs it as before. A message has its id before it is asked, so one whose server went away is
asked again of Python and recorded once; a start whose server went away is said and left, never started twice.

## The runs' uploads

`uploads paced` stands before an agent's CLI where `agent_upload_kbit` is set (0, no limit, by default): it starts that
run's relay, an HTTPS proxy on this computer's own address that only the run can sign in to, names it in the CLI's
environment, and becomes the CLI. The relay passes the encrypted bytes on as they come. All the runs' relays share one
file (`uploads::budget`), which says when the next bytes may leave; its rate follows what the line carries, falling while
bytes wait in it and climbing back once they no longer do. Each connection that waits keeps 48 kbit/s all the same, up to
half of what the computer sends. What opens a connection or begins a request never waits, for 20 kB: a server reads the
head of a request only once the 16 kB record it is in has come whole, and one that waits 15 s for it closes. The person's own conversations go first, the runs
their agents or a session in an editor start next, what `git` sends over https last, with the copies galaius keeps of a
conversation (`uploads turn`, asked before each piece); each of those behind still sends a piece every two seconds. The
relay ends with its run. A run in a fence, or behind a proxy of the person's own, is not
paced; what an agent starts through ssh is not either, unless it goes `uploads through`
(an ssh `ProxyCommand`), which any program that uploads over ssh can name
(`galaius.host.uploads.ssh_options`). `agent_upload_for` names the conversations, runs and folders to hold: the other
runs then send as if there were no budget, and so do the copies of conversations unless it names `copies`.

## The line

`line wait` stands for the Python lean waiter (`galaius.agents.spawn_wait`) where the active runtime holds this program
beside its interpreter (Linux; `GALAIUS_FRONT=off` turns it off). It looks at the same files at the same pace; where the
Python one would start a full Python waiter, it first asks the line's gates (`gate::Gate`: the agents' memory, then the
places) and starts the full waiter only when they let the run start. The full waiter still decides, starts the run, or
hands the place back at once (`--once`). Two bounds keep a difference between the two from doing harm: held by its own
gates, it has the full waiter look anyway every `native_recheck_seconds`; refused by the full waiter, its next looks
grow apart up to `native_backoff_max_seconds`. Held for a lost login or a usage limit, it behaves as the lean one.

## The dispatcher

Two programs can be the process every message to an agent goes through; `agent_native_dispatcher` (off by default) says
which one starts, and a running dispatcher stays what it is until the runs it holds are done.

Off, the Python one (`galaius.agents.agent_queue --serve`). It execs `hub park` in its own process once, for 30 s, every
thread of it has only waited: on a running turn, or between two looks for a place (`galaius.agents.turns.parking`). The pid,
its start time and the turns' children stay. The program collects no child; when one ends, a run is handed to the
dispatcher, or the line's gates let a waiting run start, it execs the dispatcher back (`--resume`), which waits on the
same children and settles them. A message handed to a parked dispatcher therefore waits for one Python start.

On, `hub serve`, for as long as runs are handed to it. It starts each turn's child, keeps the end of its error output,
collects it, and waits: for the turn's end, for a place in line, for a run at work elsewhere, for an instant
(`dispatch::rest::Waits`). What a run needs next is asked of a decider (`dispatch::decider::Decide`), a Python process that answers one ask at a
time (`galaius.agents.turns.deciding`), four at most, gone `decider_idle_seconds` after its last one. A decider that dies is
replaced and asked again, each time later.

Both read and write the same files; a run's queue names the one it last went through (`dispatcher_kind`).

`native_for` names the project folders and the runs that use this dispatcher and the MCP programs below while their settings are off
(`galaius.config.switches.native_here`): the dispatchers' state then holds two, `current` and `native`, each taking the messages of its own
runs. A native dispatcher found gone with runs handed to it is set aside for `agent_queue.NATIVE_ASIDE_SECONDS`: the Python one takes its runs, from their own queue files, and
the ones to come.

## The MCP relay

Each MCP client of a computer (an agent CLI, an editor) runs a relay to the one shared galaius server
(`galaius.server.shared`). `native_mcp_relay` (off by default) says which: off, the Python one (`galaius.mcp_relay`);
on, `mcp relay`. Either answers the handshake and the lists from the announcement written for it while the server it woke
starts, and stays connected for as long as its client lives, so a call finds a server up. With the setting on, a server past
`SharedServerSettings.retire_mb` starts a fresh one beside it, and tells each quiet client to move once that one listens
(`galaius/switch`, as at an upgrade).

With it on, a relay's server is `mcp serve`, one per runtime, in front of the Python one: it starts that one at the first call it does not answer
itself, and lets it go once it holds nothing of a client's (`mcp/serve.rs`). It answers itself what a caller does in a browser session,
its own or one it names (`mcp/browser`): `run_actions` whose every step and argument it knows, `navigate`, listing and closing sessions. It speaks to Playwright's driver
(`driver.rs`) as Playwright's Python client does, and runs in the page the scripts the Python modules hold.

- **Who may.** At a session's first call `python -m galaius.mcp.own_browser` reads the caller's hello and prints what its browser opens with, or `null`:
  a community run, a read-only or fenced run's connection, another engine than Chromium, a profile kept on disk. `null`, a failure, an answer it
  cannot read: the Python server gets the call. A tool the client was not told of is never answered here.
- **Where a session is.** One place per name for every connection (`own::Sessions`): here, with its thread, or with the Python server. A name nobody
  gave here is opened here only while the Python server sleeps, which may hold it otherwise. A named session outlives the callers that used it.
- **Handing over.** At the first call on that session it does not know, the Python server is told of it before the call (`galaius/browser`), connects to
  the socket the session's thread opened for it, hears the driver's objects as they stand (`Driver::replayed`), and drives the same browser from there
  (`galaius.browser.handover`), its pages and their scripts' state as they were.

It hands everything to Python when `GALAIUS_FRONT=off`, when the runtime it sits in is not the active one (a pin made
with `galaius upgrade use` included), off Linux, and, for a wait, when this computer sets
`GALAIUS_AGENT_RUNS_UNQUEUED_ROLES` or `GALAIUS_AGENT_WAITING_GAP_SECONDS`.

A wait it began goes on in the runtime it began in, through an upgrade or a pin made meanwhile, as a Python wait does.
Interrupted (Ctrl-C) while the front waits, it ends as the Python wait does. Where it differs from Python:

- the ids are resolved when the wait begins: a second run sharing a prefix, made meanwhile, is refused when the wait
  hands over, not within its next look;
- interrupted while Python starts to take the wait over, Python dies with a traceback, as when interrupted while
  starting, and the place entry stays until that process is gone;
- a record written by hand that Python's model refuses but the front reads is waited on, then refused.

## The link

`galaius-front machine link <json>` holds a computer's connection to its server, where the setting `native_machine_link`
is on (Linux, no proxy on the way). `galaius machine connect` becomes it (`NativeLink.take_over`, the same process id)
and is started again by it as its worker, on a socket pair at the worker's input:

- one JSON text per line; the server's messages both ways are passed on word for word, unread. What the two say to each
  other starts with `{"type":"link"`: where to connect, the connection up or down, a ping, the token refused;
- the native side connects with the computer's own token, beats, tries again with the same waits as the Python runner, and
  sees to a pause and to the computer's sleep. Everything else (runs, messages, files, terminals) is the worker's;
- a worker that ends with 0, 2, 75 or 76 ends the link with the same code. Any other end starts it again, the connection
  kept when nothing asked of it was left unanswered; five short lives in a row end the link;
- a native link that ends without an orderly word leaves `machine-link.json` beside the machine file: the link is then held
  by Python for an hour. A restart of the computer is no such end;
- the switch is looked at every ten seconds, while nothing asked over the link is being answered: the worker leaves with 76
  (`StartAgain`) and is started again as the setting now says. Agents at work are not its children to end, and go on.

The icon in the panel goes with the link: `python -m galaius.machine.tray` becomes `galaius-front machine tray <json>`, which draws
the same item and menu on the session bus and reads the same three files, and becomes the Python program again once a newer
runtime is active or the settings file changed.

Not as the Python link: messages are not compressed, and a proxy is not gone through.

The public `native` workflow (started by hand until its attest step has passed once) builds it as one platform wheel per
system (Linux x86_64, Windows x86_64, macOS arm64; `front/pyproject.toml`, maturin) and attests each with GitHub build
provenance. A release's builder
takes the wheels that workflow built for the released commit, fetched with a GitHub login (GitHub refuses artifact
downloads without one), into its `native` files (`scripts/release.py build --native-dir`); the release signer signs
them only when their attestation names that workflow and commit. An upgrade
installs the wheel made for its computer beside the runtime's interpreter, and passes over it elsewhere. Only Linux uses
the program today. The Linux wheel needs the C library of the workflow's image or newer.

A release that carries no wheel still gets the program on a Linux computer with cargo and a C compiler: the unattended
release check (`galaius upgrade check --background`, `galaius.upgrade.native`) fetches the commit the active release
names from the public repository, builds it with `--locked` at the lowest priority, and puts it beside that runtime's
interpreter. Nothing compiled travels in the release. A commit whose build failed is not tried again; the computer keeps
the Python path. Off: `native_build` false, or `GALAIUS_FRONT=off`.

```bash
cd rust && cargo test && cargo build --release        # the program: target/release/galaius-front
GALAIUS_FRONT_CLI=$PWD/../.venv/bin/galaius target/release/galaius-front agents wait <id>
pytest tests/agents/test_front.py                     # the front against the Python CLI (skips without the program)
```

Without `GALAIUS_FRONT_CLI` the Python CLI is the `galaius` file beside the program. `GALAIUS_FRONT_CLI` names the
program the front runs: for development, to be limited before a release ships the front.

The rules both programs apply (the tools that take no place, the roles never set aside, the statuses at work and ended,
when a run rests, the wait's and the line's intervals) are in one file, `galaius/data/place_rules.json`: Python reads
it, the front builds it in.
