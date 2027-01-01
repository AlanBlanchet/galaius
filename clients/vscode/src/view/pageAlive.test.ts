import assert from "node:assert/strict";
import test from "node:test";
import { ALIVE, LOOKS_MS, saysAlive, Silence, SILENT_MS } from "./pageAlive.ts";

/** Looks every `every` ms from `from`, `looks` times: the times at which the page was made again. */
function again(silence: Silence, from: number, every: number, looks: number, watched = true): number[] {
  const made: number[] = [];
  for (let look = 1; look <= looks; look++) if (silence.look(from + look * every, watched) === "again") made.push(from + look * every);
  return made;
}

test("a page that stopped in front of him is made again, and one only slow or unseen is left alone", () => {
  const silence = new Silence();
  // It never said it is alive (its lines did not run): nothing is known of it.
  assert.deepEqual(again(silence, 0, LOOKS_MS, 100), []);
  // Alive, then silent in front of him: made again a minute later, and each minute it stays silent after that.
  silence.heard(false);
  assert.deepEqual(again(silence, 1_000_000, LOOKS_MS, 30), [1_000_000 + SILENT_MS + LOOKS_MS, 1_000_000 + 2 * SILENT_MS + LOOKS_MS]);
  // Late by a few seconds each time, on a busy computer: it says it is alive between looks.
  silence.heard(false);
  for (let at = 2_000_000; at < 2_600_000; at += 20_000) {
    assert.deepEqual(again(silence, at, LOOKS_MS, 4), []);
    silence.heard(false);
  }
  // Silent, but the extension's own looks come late: the computer is the one late.
  assert.deepEqual(again(silence, 3_000_000, 9_000, 60), []);
  // Silent while he looks elsewhere (hidden, or another window): counted only once it is in front of him again.
  silence.heard(false);
  assert.deepEqual(again(silence, 4_000_000, LOOKS_MS, 60, false), []);
  assert.deepEqual(again(silence, 4_300_000, LOOKS_MS, 20), [4_300_000 + SILENT_MS]);
  // Words he is writing that the page does not keep: never made again over them. He is asked after the same minute,
  // and again only after another minute of the same; while he is asked nothing counts.
  silence.heard(true);
  const asks: number[] = [];
  for (let look = 1; look <= 30; look++) if (silence.look(5_000_000 + look * LOOKS_MS, true) === "ask") asks.push(look * LOOKS_MS);
  assert.deepEqual(asks, [SILENT_MS + LOOKS_MS, 2 * SILENT_MS + LOOKS_MS]);
  for (let at = 5_150_000; at <= 5_900_000; at += LOOKS_MS) silence.asking(at);
  assert.deepEqual(again(silence, 5_900_000, LOOKS_MS, 11), []);
  assert.equal(silence.look(5_900_000 + 12 * LOOKS_MS, true), "ask");
});

test("a page's document says it is alive before any script of its own, under its own nonce", () => {
  const html = `<html><head><meta http-equiv="Content-Security-Policy" content="script-src 'nonce-abc123'"></head><body><p>x</p><script nonce="abc123">const vscode = acquireVsCodeApi();</script></body></html>`;
  const says = saysAlive(html);
  const [before, after] = [says.indexOf(ALIVE), says.indexOf("const vscode = acquireVsCodeApi()")];
  assert.ok(before > 0 && before < after, "its lines come first");
  assert.match(says, /<p>x<\/p><script nonce="abc123">\(\(\)=>\{const api=acquireVsCodeApi\(\);window\.acquireVsCodeApi=\(\)=>api;/);
  // The page's script takes the same door, handed out once by VS Code.
  let taken = 0;
  const posted: unknown[] = [];
  const window: Record<string, unknown> = {};
  const scope = {
    window, acquireVsCodeApi: () => { taken += 1; return { postMessage: (said: unknown) => posted.push(said), getState: () => ({ draft: "kept words" }) }; },
    addEventListener: () => {}, setInterval: () => 0, HTMLTextAreaElement: class {},
  };
  const lines = /<script nonce="abc123">([\s\S]*?)<\/script>/.exec(says)![1];
  new Function(...Object.keys(scope), lines)(...Object.values(scope));
  assert.equal(taken, 1);
  assert.equal(typeof window.acquireVsCodeApi, "function");
  assert.deepEqual(posted, [{ type: ALIVE, writing: false }]);
  // A document without a script cannot stop in one, and says nothing.
  assert.equal(saysAlive("<html><body>plain</body></html>"), "<html><body>plain</body></html>");
});
