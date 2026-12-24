# Native front

`front/` builds `galaius-front`, a native program put in front of the Python CLI. It answers a command line only when
its answer is the one Python would give; every other command line, and every doubt, is handed to the Python CLI with
`exec`, unchanged.

| Command line | Answered by |
|---|---|
| `--version`, `-v` | the front, as Python says it (`galaius client X`; Python when the output cannot be written) |
| `agents wait ID… [--timeout S]` | the front while it waits, then Python (same process) says the result |
| `line wait RUN_ID GATES PYTHON` (galaius's own) | the waiter holding a queued spawn's place, below |
| `line gate RUN_ID GATES` (diagnostic) | what the line's gates answer now: `starts`, `places` or `memory` |
| `hub serve TOKEN GATES PYTHON [OOM_SCORE]` (galaius's own) | this computer's dispatcher where asked for, below |
| `mcp relay ENDPOINT [CARRIED]` (galaius's own) | one MCP client's side of the shared server where asked for, below |
| `hub park STATE GATES PYTHON` (galaius's own) | the Python dispatcher while it only waits, below |
| everything else | Python |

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
(`rest::Waits`). What a run needs next is asked of a decider (`decider::Decide`), a Python process that answers one ask at a
time (`galaius.agents.turns.deciding`), four at most, gone `decider_idle_seconds` after its last one. A decider that dies is
replaced and asked again, each time later.

Both read and write the same files; a run's queue names the one it last went through (`dispatcher_kind`).

## The MCP relay

Each MCP client of a computer (an agent CLI, an editor) runs a relay to the one shared galaius server
(`galaius.server.shared`). `native_mcp_relay` (off by default) says which: off, the Python one (`galaius.mcp_relay`),
connected for as long as its client lives; on, `mcp relay`. It answers the handshake and the lists from the announcement
written for it, and connects only when a request needs the server. A connection with nothing asked for
`SharedServerSettings.rest_seconds` and no browser session of its own is let go (`galaius/rest`); the relay keeps the client's
session, replays its handshake on the next connection and says so only if the tool list changed. With every client
resting and no browser session open, the server leaves after `rested_seconds`; one past `retire_mb` stops listening, and the
next request starts a fresh one. A server is Python whenever a tool works.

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
