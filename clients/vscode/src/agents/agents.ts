/** Reading the agent-run registry that the Python side writes.
 *
 *  This process only ever READS: galaius agents (or an agent calling the MCP tools) owns
 *  spawning and stopping. The panel is a window onto that, which is why a run's status here is
 *  whatever Python derived from the live pid — the extension never guesses liveness itself.
 *
 *  Mirrors galaius.agents.registry (galaius/agents/registry.py);
 *  tests/config/test_paths.py binds the directory the two agree on.
 */
import * as fs from "fs";
import * as path from "path";

import { agentsDir } from "../paths";
import { readForeignActivity } from "./foreignSession";
import { livenessOf, runStatusOf, type RunStatus } from "./runStatus";
import type {
  AgentEvent as GeneratedAgentEvent,
  AgentRun as GeneratedAgentRun,
} from "../generated/types";
import { decodeAgentEvent, decodeAgentRun } from "../generated/types";
import { olderWritten } from "../billing/tokenCounts.ts";

/** Python owns every persisted field. The panel adds only the required display status, including
 * its synthetic declared roster row; no second wire contract lives here. */
export type AgentRun = Omit<GeneratedAgentRun, "status"> & { status: RunStatus };

const SAFE_RUN_ID = /^[A-Za-z0-9._:@+-]{1,160}$/;

/** Mirrors Python registry _safe_run_id; no persisted/provider id may become a path segment. */
function agentFile(runId: string, suffix: string): string | null {
  if (runId === "." || runId === ".." || !SAFE_RUN_ID.test(runId)) return null;
  return path.join(agentsDir(), `${runId}${suffix}`);
}

/** Did this run's own stream reach an end? Read from the normalised mirror, so it costs one small
 *  read and needs no knowledge of any vendor's dialect. */
function streamEnded(runId: string): boolean {
  if (!agentFile(runId, ".jsonl")) return false;
  return panelActivity.read(runId).events.slice(-4)
    .some((a) => a.kind === "done" || a.kind === "error");
}

/** Is that pid still there?
 *
 *  Node documents signal 0 as an existence probe that sends nothing — the check the Python side
 *  makes with the same intent. It only ever DOWNGRADES a claim: a record saying "running" whose
 *  process is gone is reported crashed. It never promotes anything, so a permission error (EPERM
 *  — the process exists but belongs to another user) correctly counts as alive.
 */
function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return (err as NodeJS.ErrnoException).code === "EPERM";
  }
}

/** A registry file readers care about: never a hidden one (a mirror's own state files, tens of MB rewritten as it works;
 *  a file still being written). */
export const isRegistryFile = (name: string): boolean => !name.startsWith(".");

/** A registry file a panel shows: a run's record, its normalised mirror, its messages. Never the provider's raw stream, the
 *  step log, stderr or locks, which take most of the folder's writes (845 of 936 in 30 s, 2026-11-30) and change nothing
 *  on screen. */
export const isShownFile = (name: string): boolean =>
  isRegistryFile(name)
  && ((name.endsWith(".json") && !name.endsWith(".queue.json"))
    || (name.endsWith(".jsonl") && !name.endsWith(".raw.jsonl") && !name.endsWith(".steps.jsonl")));

/** How long one slice of a full read may hold the extension host before it lets everyone else run. */
const SLICE_MS = 8;
/** The most of an appended file read in one go. */
const APPEND_CHUNK = 512 * 1024;
/** Files stamped at once while a full read orders them, newest first. */
const STAT_BATCH = 64;

/** The ONE watch on the run folder, shared by every reader and panel. A reader gets each file name the system reports, and
 *  no name when which files moved is unknown (events dropped, the folder gone or moved); a panel gets the same, and no name
 *  when a reader's full read ended. */
class FolderWatch {
  private dir: string | undefined;
  private watcher: fs.FSWatcher | undefined;
  readonly readers = new Set<(name: string | undefined) => void>();
  readonly panels = new Set<(name: string | undefined) => void>();

  /** Whether the run folder is watched now; tries again each call while it is not (no folder yet, no watch left). */
  follow(): boolean {
    const dir = agentsDir();
    if (dir !== this.dir) {
      this.watcher?.close();
      this.watcher = undefined;
      this.dir = dir;
    }
    if (this.watcher) return true;
    try {
      this.watcher = fs.watch(dir, (_event, name) => this.moved(name ? String(name) : undefined));
      this.watcher.unref(); // following the folder never keeps a process alive on its own
      this.watcher.on("error", () => {
        this.watcher?.close();
        this.watcher = undefined;
        this.moved(undefined);
      });
      return true;
    } catch {
      return false;
    }
  }

  private moved(name: string | undefined): void {
    for (const reader of [...this.readers]) reader(name);
    this.tellPanels(name);
  }

  tellPanels(name: string | undefined): void {
    for (const panel of [...this.panels]) panel(name);
  }
}

const folderWatch = new FolderWatch();

/** Every registry file of one kind (`wanted`), as the panels read it.
 *
 *  The folder holds tens of thousands of files (40,029 on 2026-11-30, 7,593 of them run records): listing it and stamping
 *  every record took 150 to 230 ms on each panel refresh, once a second while a run streams, in the extension host every
 *  extension shares. Each file is parsed once per change of it (inode, size, mtime); a read stamps again only the files
 *  the watch named since the last one. A full read (the first; again when events were lost) runs in slices of `SLICE_MS`,
 *  newest files first, off the caller's turn: 2.2 s of parsing at that size, once. A read meanwhile serves what is read so
 *  far, and the panels are told when it ends. Without a watch (no folder yet, or none left) each read lists the folder. */
class RegistryFiles<T> {
  private dir: string | undefined;
  private held = new Map<string, { stamp: string; value?: T; ino?: number; read?: number }>();
  /** Files the watch named since the last read. */
  private dirty = new Set<string>();
  private scanning = false;
  private scanAgain = false;
  private watched = false;
  private moved = 0;
  /** The held names in order, kept until one comes or goes: a file changing in place leaves it as it is. */
  private names: string[] | undefined;
  private listed: { generation: number; values: T[] } | undefined;
  private readonly settled: (() => void)[] = [];

  private readonly follower = (name: string | undefined): void => {
    if (name === undefined) this.rescan();
    else if (this.wanted(name)) this.dirty.add(name);
  };

  /** `append`, for files only ever appended to: what the lines added since the last read add to what they held. Such a file
   *  is read from where the last read stopped, at most `APPEND_CHUNK` bytes at a time. */
  constructor(
    private readonly wanted: (name: string) => boolean,
    private readonly parse: (text: string) => T,
    private readonly append?: (held: T, text: string) => T,
  ) {}

  /** Every parsed file, in name order. The array is shared: a caller copies it before changing it. */
  values(): T[] {
    this.follow();
    for (const name of this.dirty) while (this.refresh(name));
    this.dirty.clear();
    if (this.listed?.generation === this.moved) return this.listed.values;
    this.names ??= [...this.held.keys()].sort();
    const values: T[] = [];
    for (const name of this.names) {
      const value = this.held.get(name)!.value;
      if (value !== undefined) values.push(value);
    }
    this.listed = { generation: this.moved, values };
    return values;
  }

  /** Moves each time a file came, changed or went: what a caller's own derived result is kept against. */
  generation(): number {
    return this.moved;
  }

  /** Resolves once no full read is in progress. */
  ready(): Promise<void> {
    return this.scanning ? new Promise((done) => this.settled.push(done)) : Promise.resolve();
  }

  private follow(): void {
    const dir = agentsDir();
    if (dir !== this.dir) {
      this.dir = dir;
      this.dropAllBut(new Set());
      this.dirty.clear();
      this.watched = false;
    }
    if (!folderWatch.follow()) {
      this.watched = false;
      this.listAll();
      return;
    }
    if (this.watched) return;
    // Followed before the folder is listed: nothing written in between is missed. One callback per reader, however often
    // the watch is lost and found again (a Set keeps it once).
    this.watched = true;
    folderWatch.readers.add(this.follower);
    this.rescan();
  }

  private rescan(): void {
    if (this.scanning) {
      this.scanAgain = true;
      return;
    }
    this.scanning = true;
    void this.scan(this.dir!).finally(() => {
      this.scanning = false;
      for (const done of this.settled.splice(0)) done();
      folderWatch.tellPanels(undefined);
    });
  }

  private async scan(dir: string): Promise<void> {
    do {
      this.scanAgain = false;
      let names: string[];
      try {
        names = (await fs.promises.readdir(dir)).filter(this.wanted);
      } catch {
        names = [];
      }
      if (dir !== this.dir) return;
      this.dropAllBut(new Set(names));
      // Newest first: the runs a person opens are the recent ones, and they are there before the old ones are read.
      const stamped: { name: string; at: number }[] = [];
      for (let at = 0; at < names.length; at += STAT_BATCH) {
        const batch = names.slice(at, at + STAT_BATCH);
        const infos = await Promise.all(batch.map((name) => fs.promises.stat(path.join(dir, name)).catch(() => undefined)));
        infos.forEach((info, index) => stamped.push({ name: batch[index], at: info?.mtimeMs ?? 0 }));
        if (dir !== this.dir) return;
      }
      stamped.sort((a, b) => b.at - a.at);
      let since = performance.now();
      for (const { name } of stamped) {
        if (dir !== this.dir) return;
        while (this.refresh(name)) {
          if (performance.now() - since <= SLICE_MS) continue;
          await new Promise((resume) => setTimeout(resume, 0));
          since = performance.now();
          if (dir !== this.dir) return;
        }
        if (performance.now() - since > SLICE_MS) {
          // A timer, not setImmediate: what follows an immediate runs before the loop's timers, two slices as one block.
          await new Promise((resume) => setTimeout(resume, 0));
          since = performance.now();
        }
      }
    } while (this.scanAgain);
  }

  /** A read without a watch: the folder listed, every file stamped. */
  private listAll(): void {
    let names: string[];
    try {
      names = fs.readdirSync(this.dir!).filter(this.wanted);
    } catch {
      names = [];
    }
    this.dropAllBut(new Set(names));
    for (const name of names) while (this.refresh(name));
  }

  private dropAllBut(present: Set<string>): void {
    for (const name of this.held.keys()) {
      if (present.has(name)) continue;
      this.held.delete(name);
      this.names = undefined;
      this.moved += 1;
    }
  }

  /** One file read again if its stamp moved; one `parse` refuses is left out until it changes. True when an appended file has
   *  more to read than this call took. */
  private refresh(name: string): boolean {
    const file = path.join(this.dir!, name);
    const known = this.held.get(name);
    try {
      // Taken before the read: a write landing in between leaves an older stamp, so it is read again next time.
      const info = fs.statSync(file);
      const stamp = `${info.ino}:${info.size}:${info.mtimeMs}`;
      if (known?.stamp === stamp) return false;
      if (this.append) return this.readOn(name, file, info, known);
      const text = fs.readFileSync(file, "utf8");
      let value: T | undefined;
      try {
        value = this.parse(text);
      } catch {
        value = undefined;
      }
      this.held.set(name, { stamp, value });
      if (!known) this.names = undefined;
    } catch {
      if (!known) return false; // gone or unreadable now: looked at again when it next moves
      this.held.delete(name);
      this.names = undefined;
    }
    this.moved += 1;
    return false;
  }

  /** An appended file read on from where the last read stopped (from the start when it was replaced or cut), up to its last
   *  whole line and at most `APPEND_CHUNK` bytes: a message log of 4 MB took 60 ms to parse whole, at each new message. */
  private readOn(name: string, file: string, info: fs.Stats, known: { value?: T; ino?: number; read?: number } | undefined): boolean {
    const from = known?.ino === info.ino && known.read !== undefined && known.read <= info.size && known.value !== undefined
      ? known.read : 0;
    const readFrom = (length: number): Buffer => {
      const bytes = Buffer.alloc(length);
      const fd = fs.openSync(file, "r");
      try {
        return bytes.subarray(0, fs.readSync(fd, bytes, 0, length, from));
      } finally {
        fs.closeSync(fd);
      }
    };
    let bytes = readFrom(Math.min(info.size - from, APPEND_CHUNK));
    // One line longer than a chunk: read to the end rather than never past it.
    if (bytes.lastIndexOf(10) < 0 && bytes.length === APPEND_CHUNK) bytes = readFrom(info.size - from);
    const end = bytes.lastIndexOf(10) + 1;  // through the last newline: a line being written waits
    const text = bytes.subarray(0, end).toString("utf8");
    let value: T | undefined;
    try {
      value = from > 0 && known?.value !== undefined ? this.append!(known.value, text) : this.parse(text);
    } catch {
      value = known?.value;
    }
    const read = from + end;
    // Stamped only once the file is read to its end: a file left part-read is not taken as current.
    const whole = read >= info.size || end === 0;
    this.held.set(name, { stamp: whole ? `${info.ino}:${info.size}:${info.mtimeMs}` : "", value, ino: info.ino, read });
    if (!known) this.names = undefined;
    if (end > 0 || !known) this.moved += 1;
    return !whole;
  }
}

function parseRun(text: string): AgentRun {
  const parsed = JSON.parse(text) as Record<string, unknown> | null;
  // The folder's other JSON files (an origins map of 1.4 MB, receipts, briefs) are no run: refused before the schema walk,
  // which took up to 80 ms on one of them.
  if (typeof parsed?.run_id !== "string") throw new Error("not a run record");
  const raw = decodeAgentRun(olderWritten(parsed));
  if (!agentFile(raw.run_id, ".json")) throw new Error("unsafe run id");
  return { ...raw, run_id: raw.run_id, provider: raw.provider, name: raw.name, status: runStatusOf(raw.status) };
}

const runRecords = new RegistryFiles(
  (name) => isRegistryFile(name) && name.endsWith(".json") && !name.endsWith(".queue.json"), parseRun);
const messageFiles = new RegistryFiles(
  (name) => isRegistryFile(name) && name.endsWith(".messages.jsonl"), parseMessages,
  (held, text) => [...held, ...parseMessages(text)]);

/** Follow the run folder: `follower` is called with each file name the one watch reports, and with none when a full read
 *  ended or which files moved is unknown. The panels refresh from this instead of each watching the folder. */
export function onRegistryChange(follower: (name: string | undefined) => void): { dispose(): void } {
  folderWatch.follow();
  folderWatch.panels.add(follower);
  return { dispose: () => { folderWatch.panels.delete(follower); } };
}

/** Resolves once the full reads in progress (a reader's first, or one after lost events) have ended. */
export async function registryReady(): Promise<void> {
  await Promise.all([runRecords.ready(), messageFiles.ready()]);
}

/** The status to show for a record. Liveness is the one field the file cannot vouch for, so a record saying it works is
 *  probed on every read. The agent's own stream is consulted too: a detached run's exit code is written by nobody, so the
 *  probe alone called every finished agent a crash at the moment it succeeded. */
function shownStatus(run: AgentRun): RunStatus {
  if (run.status !== "starting" && run.status !== "running") return run.status;
  return livenessOf(
    run.status,
    run.pid,
    typeof run.pid === "number" ? alive(run.pid) : false,
    run.status === "running" ? streamEnded(run.run_id) : false,
    // Did it ever say anything? A vanished run that wrote a transcript finished; one that
    // wrote nothing is what a crash looks like. Only consulted when the stream cannot tell.
    Boolean(run.last) || Boolean(run.usage?.output),
  );
}

/** Per timer `refreshLater` returned: when its burst began, or, once it fired, when that refresh started. */
const burst = new WeakMap<object, { first: number; fired: boolean }>();

/** A refresh asked `wait` ms after the latest of a burst of writes, and never later than `maxWait` after the start of the
 *  previous refresh (or after the burst's first write when none came lately): a run writing faster than `wait` kept a panel
 *  from refreshing until it stopped (8 s measured), then, counted from the first write, refreshed every 1 s plus its own
 *  render (0.69 a second; perf-critic 2026-11-28). `previous` is the timer this returned last; the new one replaces it. */
export function refreshLater(previous: ReturnType<typeof setTimeout> | undefined, run: () => void, wait: number, maxWait = 1000): ReturnType<typeof setTimeout> {
  const now = Date.now();
  let first = now;
  const before = previous ? burst.get(previous) : undefined;
  if (previous) clearTimeout(previous);
  if (before !== undefined && (!before.fired || now - before.first < maxWait)) first = before.first;
  const timer: ReturnType<typeof setTimeout> = setTimeout(() => {
    burst.set(timer, { first: Date.now(), fired: true });
    run();
  }, Math.max(0, Math.min(wait, first + maxWait - now)));
  burst.set(timer, { first, fired: false });
  return timer;
}

let readThisTurn: AgentRun[] | undefined;

/** Every run record on disk, oldest first. A corrupt record is skipped rather than hiding the
 *  rest — a half-written file during a crash must not blank the whole panel. One read serves every caller of the same
 *  synchronous turn (a chat refresh asked for it 4 to 8 times, 0.5 s of CPU each, perf-critic 2026-11-28); the next turn reads again. */
export function readAgentRuns(): AgentRun[] {
  if (readThisTurn === undefined) {
    readThisTurn = readAllRuns();
    setImmediate(() => { readThisTurn = undefined; });
  }
  return [...readThisTurn];
}

/** The records in start order, kept while none came, changed or went. */
let sorted: { generation: number; runs: AgentRun[] } | undefined;

function readAllRuns(): AgentRun[] {
  const records = runRecords.values();
  const generation = runRecords.generation();
  if (sorted?.generation !== generation) {
    // Each start read once: the records come in many shapes, and a comparator reading them took 9 ms of a 15 ms read.
    const started = records.map((record) => record.started_at ?? 0);
    const order = records.map((_, index) => index).sort((a, b) => started[a] - started[b] || a - b);
    sorted = { generation, runs: order.map((index) => records[index]) };
  }
  // Only a record claiming to work is probed again: every other status is the file's own word.
  const runs: AgentRun[] = [];
  for (const record of sorted.runs) {
    if (record.status !== "starting" && record.status !== "running") {
      runs.push(record);
      continue;
    }
    try {
      runs.push({ ...record, status: shownStatus(record) });
    } catch {
      continue;
    }
  }
  return runs;
}

/** Totals for the status line: how many are live, and the API-equivalent value consumed. */
export function summarise(runs: AgentRun[]): { live: number; cost: number } {
  return {
    live: runs.filter((r) => r.status === "running").length,
    cost: runs.reduce((sum, r) => sum + (r.cost_usd ?? 0), 0),
  };
}

/** Indent each run under the one that spawned it, so a cross-provider team reads as a tree.
 *  Depth is capped so a cycle in malformed data can't loop forever. */
export function withDepth(runs: AgentRun[]): { run: AgentRun; depth: number }[] {
  const byId = new Map(runs.map((r) => [r.run_id, r]));
  return runs.map((run) => {
    let depth = 0;
    let cursor = run.parent_run_id;
    const seen = new Set<string>([run.run_id]);
    while (cursor && byId.has(cursor) && !seen.has(cursor) && depth < 8) {
      seen.add(cursor);
      depth += 1;
      cursor = byId.get(cursor)!.parent_run_id;
    }
    return { run, depth };
  });
}

/** The generated normalized event, with the display body default Python has always written. */
export type AgentActivity = GeneratedAgentEvent & Required<Pick<GeneratedAgentEvent, "text">>;

function decodeActivity(line: string): AgentActivity | null {
  try {
    const event = decodeAgentEvent(olderWritten(JSON.parse(line)));
    return { ...event, text: event.text ?? "" };
  } catch {
    return null;
  }
}

/** Whether a mirror line holds the words so far of a text block still being written (galaius `partial`: several per answer, the
 *  closing `text` line holds the whole). Dropped before any window of lines is cut: they would fill it, and the panel reads the answer once. */
const PARTIAL_LINE = '"kind":"partial"';
const isPartialLine = (line: string): boolean => line.includes(PARTIAL_LINE);

/** The bytes the first read of a run's mirror takes from its end, then the wider one when partial lines in those may be hiding
 *  lines the panel reads (an answer being written, or a long one just closed, fills the first). */
const COLD_TAIL_BYTES = [127_000, 4_000_000];

/** A run's recent activity, oldest last. Bounded by limit because a long run's transcript is
 *  unbounded and the panel only ever shows a tail — reading it all to display ten lines would
 *  make every refresh scale with the longest-running agent. */
export function readAgentActivity(runId: string, limit = 40): AgentActivity[] {
  const file = agentFile(runId, ".jsonl");
  if (!file) return [];
  let text: string;
  try {
    text = fs.readFileSync(file, "utf8");
  } catch {
    return []; // no normalised stream for this run (yet)
  }
  const out: AgentActivity[] = [];
  for (const line of text.split("\n")) {
    if (!line.trim() || isPartialLine(line)) continue;
    try {
      const event = decodeActivity(line);
      if (event) out.push(event);
    } catch {
      continue;
    }
  }
  return out.slice(-Math.max(1, limit));
}

interface ActivityRead {
  events: AgentActivity[];
  bytesRead: number;
  parseInvocations: number;
}

class AgentActivityReader {
  private readonly states = new Map<string, {
    offset: number;
    device: bigint;
    inode: bigint;
    anchor: Buffer;
    events: AgentActivity[];
  }>();

  constructor(private readonly eventLimit: number, private readonly transcriptLimit: number) {}

  public read(runId: string): ActivityRead {
    const file = agentFile(runId, ".jsonl");
    if (!file) return { events: [], bytesRead: 0, parseInvocations: 0 };
    let descriptor: number;
    try { descriptor = fs.openSync(file, "r"); } catch { return { events: [], bytesRead: 0, parseInvocations: 0 }; }
    try {
      const stat = fs.fstatSync(descriptor, { bigint: true });
      const size = Number(stat.size);
      const prior = this.states.get(runId);
      let continued = false;
      let anchorBytes = 0;
      if (prior !== undefined && prior.device === stat.dev && prior.inode === stat.ino
          && size >= prior.offset) {
        continued = true;
        if (prior.anchor.length) {
          const anchor = Buffer.alloc(prior.anchor.length);
          anchorBytes = fs.readSync(
            descriptor, anchor, 0, anchor.length, prior.offset - prior.anchor.length,
          );
          continued = anchorBytes === prior.anchor.length && anchor.equals(prior.anchor);
        }
      }
      let start = 0;
      let bytesRead = 0;
      let text = "";
      let lastNewline = -1;
      let lines: string[] = [];
      for (const tail of continued ? [0] : COLD_TAIL_BYTES) {
        start = continued ? prior!.offset : Math.max(0, size - tail);
        const buffer = Buffer.alloc(size - start);
        bytesRead = fs.readSync(descriptor, buffer, 0, buffer.length, start);
        text = buffer.subarray(0, bytesRead).toString("utf8");
        lastNewline = text.lastIndexOf("\n");
        const complete = lastNewline < 0 ? "" : text.slice(0, lastNewline);
        let rawLines = complete.split("\n");
        if (start > 0 && !continued) rawLines = rawLines.slice(1);
        lines = rawLines.filter((line) => line.trim() && !isPartialLine(line)).slice(-this.eventLimit);
        // Wider only while partial lines may be hiding lines the window would hold (a tail with none is read once).
        if (lines.length >= this.eventLimit || start === 0 || !rawLines.some(isPartialLine)) break;
      }
      const parsed: AgentActivity[] = [];
      for (const line of lines) {
        const event = decodeActivity(line);
        if (event) parsed.push(event);
      }
      const base = continued ? prior!.events : [];
      const seen = new Set(base.map((event) => event.event_id).filter(Boolean));
      const fresh = parsed.filter((event) => !event.event_id || !seen.has(event.event_id));
      const retained = [...base, ...fresh].slice(-this.transcriptLimit);
      const offset = start + (lastNewline < 0 ? 0 : Buffer.byteLength(text.slice(0, lastNewline + 1)));
      const anchorLength = Math.min(64, offset);
      const anchor = Buffer.alloc(anchorLength);
      const anchorRead = anchorLength
        ? fs.readSync(descriptor, anchor, 0, anchorLength, offset - anchorLength)
        : 0;
      this.states.set(runId, {
        offset,
        device: stat.dev,
        inode: stat.ino,
        anchor: anchor.subarray(0, anchorRead),
        events: retained,
      });
      return {
        events: retained.slice(-this.eventLimit),
        bytesRead: bytesRead + anchorBytes + anchorRead,
        parseInvocations: lines.length,
      };
    } finally {
      fs.closeSync(descriptor);
    }
  }
}

export function createAgentActivityReader(
  limits: { eventLimit: number; transcriptLimit: number },
): AgentActivityReader {
  return new AgentActivityReader(limits.eventLimit, limits.transcriptLimit);
}

const panelActivity = createAgentActivityReader({ eventLimit: 40, transcriptLimit: 300 });

/** A galaius run's last `limit` events (at most the reader's 40): the end of its mirror read once, then only what was appended
 *  since. `readAgentActivity` reads and parses the whole file, which a panel asking for every run on screen cannot afford. */
export function recentActivity(runId: string, limit = 40): AgentActivity[] {
  return panelActivity.read(runId).events.slice(-Math.max(1, limit));
}

/** A run's activity, whichever kind of run it is: galaius's own normalised stream, or — for a
 *  session galaius did not start — the provider's transcript, mapped. One call site, one rule. */
export function activityOf(run: AgentRun, limit = 40): AgentActivity[] {
  return run.status === "foreign"
    ? readForeignActivity(run, limit)
    : panelActivity.read(run.run_id).events.slice(-Math.max(1, limit));
}

/** Where the child wrote its OWN stream, verbatim — full tool inputs and outputs live here.
 *  Mirrors Python's raw_events_path. */
export function rawEventsPath(runId: string): string | null {
  return agentFile(runId, ".raw.jsonl");
}

/** One agent addressing another. Written by Python to <run_id>.messages.jsonl on BOTH sides,
 *  so this dedupes — the same exchange appears in the sender's file and the recipient's. */
export interface AgentMessage {
  from_run: string;
  to_run: string;
  text: string;
  /** When the exchange was recorded. Absent on messages written before it was stamped. */
  at?: number | null;
}

function parseMessages(text: string): AgentMessage[] {
  const messages: AgentMessage[] = [];
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    try {
      const raw = JSON.parse(line);
      if (!raw?.from_run || !raw?.to_run) continue;
      messages.push({ from_run: raw.from_run, to_run: raw.to_run, text: String(raw.text ?? "") });
    } catch {
      continue;
    }
  }
  return messages;
}

/** Every recorded exchange, in file order. These are the edges a sequence view draws; without
 *  them the panel can only show monologues side by side. */
let messages: { generation: number; value: AgentMessage[] } | undefined;

export function readAgentMessages(): AgentMessage[] {
  const files = messageFiles.values();
  const generation = messageFiles.generation();
  // 50 MB of messages (9,222 of them) were deduplicated again on every read: 180 ms of the 267 (perf-critic 2026-11-28).
  if (messages !== undefined && messages.generation === generation) return [...messages.value];
  // Keyed by who, to whom and how long; the words compared only between messages sharing that key. A key holding the whole
  // text built megabytes of strings on each change: 25 to 40 ms of a Team frame while the logs were first read (2026-12-01).
  const seen = new Map<string, string[]>();
  const out: AgentMessage[] = [];
  for (const file of files) {
    for (const message of file) {
      const key = `${message.from_run}\u0000${message.to_run}\u0000${message.text.length}`;
      const texts = seen.get(key);
      if (texts?.includes(message.text)) continue;
      if (texts) texts.push(message.text);
      else seen.set(key, [message.text]);
      out.push({ ...message });
    }
  }
  messages = { generation, value: out };
  return [...out];
}
