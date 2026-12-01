/** A refresh asked after a burst of writes is never held back past its cap, one run read serves a whole synchronous turn, and the
 *  run folder is followed by its watch: a read sees a file once the watch named it, never by listing the folder again. */
import { strict as assert } from "node:assert";
import { createRequire } from "node:module";
import * as fs from "node:fs";
import * as path from "node:path";
import { test } from "node:test";
import { outOf, TEST_OUT } from "../testPaths.ts";

const require_ = createRequire(import.meta.url);
const built = path.join(outOf(import.meta.url), "agents.js");

/** Resolves when the watch reports `name` (subscribed before the write that causes it), fails after 5 s. Its timer also keeps
 *  the test alive meanwhile: the watch itself never holds a process open. */
function reported(reader: { onRegistryChange(f: (name?: string) => void): { dispose(): void } }, name: string): Promise<void> {
  return new Promise((done, fail) => {
    const late = setTimeout(() => fail(new Error(`the watch never reported ${name}`)), 5000);
    const following = reader.onRegistryChange((moved) => {
      if (moved !== name) return;
      clearTimeout(late);
      following.dispose();
      done();
    });
  });
}

test("writes faster than the wait still refresh within the cap, and a quiet burst refreshes after the wait", async (t) => {
  if (!fs.existsSync(built)) return t.skip("run npm run compile first");
  const { refreshLater } = require_(built);
  const started = Date.now();
  let ranAt: number[] = [];
  let timer: ReturnType<typeof setTimeout> | undefined;
  for (let write = 0; write < 30; write++) {   // a write every 60 ms for 1.8 s, wait 200 ms, cap 500 ms
    timer = refreshLater(timer, () => ranAt.push(Date.now() - started), 200, 500);
    await new Promise((resolve) => setTimeout(resolve, 60));
  }
  assert.ok(ranAt.length >= 2 && ranAt[0] < 700, `first refresh at ${ranAt[0]} ms: ${ranAt}`);
  await new Promise((resolve) => setTimeout(resolve, 400));
  const before = ranAt.length;
  ranAt = [];
  const quiet = Date.now();
  timer = refreshLater(timer, () => ranAt.push(Date.now() - quiet), 100, 500);
  timer = refreshLater(timer, () => ranAt.push(Date.now() - quiet), 100, 500);
  await new Promise((resolve) => setTimeout(resolve, 300));
  assert.equal(ranAt.length, 1, `a burst of two runs once (${before} earlier): ${ranAt}`);
  assert.ok(ranAt[0] >= 90 && ranAt[0] < 250, String(ranAt[0]));
});

test("writes every 100 ms refresh once a second, counted from the previous refresh's start, render included", async (t) => {
  if (!fs.existsSync(built)) return t.skip("run npm run compile first");
  const { refreshLater } = require_(built);
  const started = Date.now();
  const ranAt: number[] = [];
  let timer: ReturnType<typeof setTimeout> | undefined;
  const render = () => {   // 300 ms of work, as a panel's render takes
    ranAt.push(Date.now() - started);
    const until = Date.now() + 300;
    while (Date.now() < until);
  };
  for (let write = 0; write < 50; write++) {   // a write every 100 ms for 5 s
    timer = refreshLater(timer, render, 250, 1000);
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  const gaps = ranAt.slice(1).map((at, index) => at - ranAt[index]);
  assert.ok(ranAt.length >= 5 && gaps.every((gap) => gap <= 1150), `refreshes at ${ranAt}, gaps ${gaps}`);
});

test("one registry read serves every caller of a turn, the next turn reads again", async (t) => {
  if (!fs.existsSync(built)) return t.skip("run npm run compile first");
  const root = path.join(TEST_OUT, `refresh-later-${process.pid}-${Date.now()}`);
  const directory = path.join(root, ".galaius", "out", "agents");
  fs.mkdirSync(directory, { recursive: true });
  const previousHome = process.env.HOME;
  process.env.HOME = root;
  try {
    delete require_.cache[require_.resolve(built)];
    const reader = require_(built);
    const { readAgentRuns } = reader;
    const write = (id: string) => fs.writeFileSync(path.join(directory, `${id}.json`), JSON.stringify({
      run_id: id, kind: "conversation", provider: "p", name: id, status: "done", root_run_id: id, connection: "local_session",
      cataloged_at: 1, charge_path: "subscription_quota", cost_certainty: "unknown", capabilities: [], tools: [],
    }));
    write("a");
    readAgentRuns();
    await reader.registryReady();
    await new Promise((resolve) => setImmediate(resolve));
    const first = readAgentRuns();
    assert.equal(first.length, 1, "the first full read ended");
    const seen = reported(reader, "b.json");
    write("b");
    assert.equal(readAgentRuns().length, first.length, "the same turn: the same read");
    assert.notEqual(readAgentRuns(), readAgentRuns(), "callers get their own array");
    await seen;
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(readAgentRuns().length, first.length + 1, "the next turn reads again");
  } finally {
    if (previousHome === undefined) delete process.env.HOME;
    else process.env.HOME = previousHome;
    fs.rmSync(root, { recursive: true });
  }
});

test("the deduplicated messages are kept while no message file changed and follow every change", async (t) => {
  if (!fs.existsSync(built)) return t.skip("run npm run compile first");
  const root = path.join(TEST_OUT, `messages-memo-${process.pid}-${Date.now()}`);
  const directory = path.join(root, ".galaius", "out", "agents");
  fs.mkdirSync(directory, { recursive: true });
  const previousHome = process.env.HOME;
  process.env.HOME = root;
  try {
    delete require_.cache[require_.resolve(built)];
    const reader = require_(built);
    const { readAgentMessages } = reader;
    const line = (text: string) => JSON.stringify({ from_run: "a", to_run: "b", text }) + "\n";
    const file = path.join(directory, "b.messages.jsonl");
    fs.writeFileSync(file, line("one") + line("one"));
    readAgentMessages();
    await reader.registryReady();
    const first = readAgentMessages();
    assert.deepEqual(first.map((m: { text: string }) => m.text), ["one"], "a repeated exchange once");
    first.pop();
    assert.equal(readAgentMessages().length, 1, "a caller's change never reaches the kept result");
    let seen = reported(reader, "b.messages.jsonl");
    fs.appendFileSync(file, line("two"));
    await seen;
    assert.deepEqual(readAgentMessages().map((m: { text: string }) => m.text), ["one", "two"]);
    seen = reported(reader, "b.messages.jsonl");
    fs.unlinkSync(file);
    await seen;
    assert.deepEqual(readAgentMessages(), []);
    seen = reported(reader, "b.messages.jsonl");
    fs.writeFileSync(file, line("three"));
    await seen;
    assert.equal(readAgentMessages().length, 1);
    seen = reported(reader, "b.messages.jsonl");
    fs.rmSync(directory, { recursive: true });   // the run folder gone: nothing is kept of it
    await seen;
    assert.deepEqual(readAgentMessages(), []);
  } finally {
    if (previousHome === undefined) delete process.env.HOME;
    else process.env.HOME = previousHome;
    fs.rmSync(root, { recursive: true });
  }
});

test("a read after the first full read never lists the folder: it stamps only the files the watch named", async (t) => {
  if (!fs.existsSync(built)) return t.skip("run npm run compile first");
  const root = path.join(TEST_OUT, `watched-reads-${process.pid}-${Date.now()}`);
  const directory = path.join(root, ".galaius", "out", "agents");
  fs.mkdirSync(directory, { recursive: true });
  const previousHome = process.env.HOME;
  process.env.HOME = root;
  // Counted on the module object the built reader copies at load, so installed before it loads.
  const calls = { readdirSync: 0, statSync: 0 };
  const original = { readdirSync: fs.readdirSync, statSync: fs.statSync };
  const nodeFs = require_("fs");
  nodeFs.readdirSync = (...args: unknown[]) => { calls.readdirSync += 1; return (original.readdirSync as Function)(...args); };
  nodeFs.statSync = (...args: unknown[]) => { calls.statSync += 1; return (original.statSync as Function)(...args); };
  try {
    delete require_.cache[require_.resolve(built)];
    const reader = require_(built);
    const write = (id: string, status: string) => fs.writeFileSync(path.join(directory, `${id}.json`), JSON.stringify({
      run_id: id, kind: "conversation", provider: "p", name: id, status, root_run_id: id, connection: "local_session",
      cataloged_at: 1, charge_path: "subscription_quota", cost_certainty: "unknown", capabilities: [], tools: [],
    }));
    for (let index = 0; index < 200; index++) write(`run-${index}`, "done");
    for (let index = 0; index < 200; index++) fs.writeFileSync(path.join(directory, `run-${index}.stderr`), "");
    reader.readAgentRuns();
    await reader.registryReady();
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(reader.readAgentRuns().length, 200);
    calls.readdirSync = calls.statSync = 0;
    const seen = reported(reader, "run-7.json");
    write("run-7", "failed");
    await seen;
    await new Promise((resolve) => setImmediate(resolve));
    const runs = reader.readAgentRuns();
    assert.equal(runs.find((run: { run_id: string }) => run.run_id === "run-7").status, "failed", "the named file was read again");
    assert.deepEqual(calls, { readdirSync: 0, statSync: 1 }, "one stamp for the one file the watch named, no listing");
  } finally {
    Object.assign(nodeFs, original);
    if (previousHome === undefined) delete process.env.HOME;
    else process.env.HOME = previousHome;
    fs.rmSync(root, { recursive: true });
  }
});

test("an appended message log is read on from where the last read stopped, and read whole again once replaced", async (t) => {
  if (!fs.existsSync(built)) return t.skip("run npm run compile first");
  const root = path.join(TEST_OUT, `messages-append-${process.pid}-${Date.now()}`);
  const directory = path.join(root, ".galaius", "out", "agents");
  fs.mkdirSync(directory, { recursive: true });
  const previousHome = process.env.HOME;
  process.env.HOME = root;
  const reads: number[] = [];
  const nodeFs = require_("fs");
  const original = nodeFs.readSync;
  nodeFs.readSync = (...args: unknown[]) => { const got = (original as Function)(...args); reads.push(got); return got; };
  try {
    delete require_.cache[require_.resolve(built)];
    const reader = require_(built);
    const line = (text: string) => JSON.stringify({ from_run: "a", to_run: "b", text }) + "\n";
    const file = path.join(directory, "b.messages.jsonl");
    fs.writeFileSync(file, Array.from({ length: 2000 }, (_, index) => line(`old ${index}`)).join(""));
    reader.readAgentMessages();
    await reader.registryReady();
    assert.equal(reader.readAgentMessages().length, 2000);
    reads.length = 0;
    let seen = reported(reader, "b.messages.jsonl");
    fs.appendFileSync(file, line("new") + '{"from_run":"a","to_run":"b","text":"half');
    await seen;
    assert.deepEqual(reader.readAgentMessages().slice(-1).map((m: { text: string }) => m.text), ["new"], "the half-written line waits");
    assert.ok(reads.reduce((sum, got) => sum + got, 0) < 200, `only the added bytes were read: ${reads}`);
    seen = reported(reader, "b.messages.jsonl");
    fs.appendFileSync(file, ' done"}\n');
    await seen;
    assert.deepEqual(reader.readAgentMessages().slice(-2).map((m: { text: string }) => m.text), ["new", "half done"]);
    const replacement = `${file}.next`;
    fs.writeFileSync(replacement, line("fresh"));
    seen = reported(reader, "b.messages.jsonl");
    fs.renameSync(replacement, file);
    await seen;
    assert.deepEqual(reader.readAgentMessages().map((m: { text: string }) => m.text), ["fresh"], "a replaced log is read whole");
  } finally {
    nodeFs.readSync = original;
    if (previousHome === undefined) delete process.env.HOME;
    else process.env.HOME = previousHome;
    fs.rmSync(root, { recursive: true });
  }
});
