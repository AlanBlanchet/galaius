// What a device keeps of a page belongs to one person, and goes when they do: worker.js and foot.js, run on a browser made of
// plain objects. `node --test kept.test.mjs`, or with FROM=<folder> on the scripts of that folder.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const script = (name) => readFileSync(`${process.env.FROM ?? fileURLToPath(new URL("src", import.meta.url))}/${name}`, "utf8");
const ORIGIN = "https://app.example", PAGE = `${ORIGIN}/app/c/one`, FILE = `${ORIGIN}/app/page/0123456789abcdef/page.js`;
const LASTING = { "cache-control": "public, max-age=31536000, immutable" };
const DRAWN = '<main data-script="/app/page/0123456789abcdef/page.js" data-program="/app/page/0123456789abcdef/page_bg.wasm" data-version="v">';

/** The device's cache: what stands in each of its folders. */
const device = () => {
  const folders = new Map(), named = (asked) => new URL(asked.url ?? asked, ORIGIN).href;
  const open = async (folder) => {
    if (!folders.has(folder)) folders.set(folder, new Map());
    const held = folders.get(folder);
    return { put: async (at, answer) => void held.set(named(at), answer), delete: async (at) => held.delete(named(at)), keys: async () => [...held.keys()], match: async (at) => held.get(named(at))?.clone() };
  };
  return { open, match: async (at, { cacheName }) => (await open(cacheName)).match(at), delete: async (folder) => folders.delete(folder), held: (folder) => [...(folders.get(folder)?.keys() ?? [])] };
};

/** Node's own keeps the test alive as long as a port is open. */
class Channel {
  port1 = {};
  port2 = { postMessage: (data) => this.port1.onmessage({ data }) };
}

const worker = (fetch) => {
  const hears = {}, caches = device();
  vm.runInNewContext(script("worker.js"), { caches, fetch, URL, Response, MessageChannel: Channel, setTimeout, location: new URL(ORIGIN), registration: { scope: `${ORIGIN}/app/c/` }, clients: {}, skipWaiting() {}, addEventListener: (what, does) => { hears[what] = does; } });
  const event = async (what, given) => {
    const waits = [];
    hears[what]({ ...given, waitUntil: (work) => waits.push(work), respondWith: (work) => waits.push(work) });
    return (await Promise.allSettled(waits)).at(-1);
  };
  return {
    caches,
    opens: () => event("fetch", { request: { url: PAGE, method: "GET", mode: "navigate" } }),
    asks: (url) => event("fetch", { request: { url, method: "GET", mode: "cors" } }),
    /** The page says who is signed in, each time it is asked. */
    keeps: (tag) => event("message", { data: { kind: "keep", tag, version: "v" }, source: { url: PAGE, postMessage: (said, ports) => ports?.[0].postMessage(tag) } }),
  };
};

test("a page is kept with its files, and goes once the server no longer gives it as his", async () => {
  let page = () => new Response(DRAWN, { headers: { "x-galaius-keep": "his" } });
  const { caches, opens, keeps } = worker(async (asked) => ((asked.url ?? asked) === PAGE ? page() : new Response("file", { headers: LASTING })));
  const again = async () => { await opens(); await keeps("his"); };
  await again();
  assert.deepEqual([caches.held("galaius-pages"), caches.held("galaius-files").length], [[PAGE], 2]);
  page = () => new Response("in trouble", { status: 503 });
  await opens();
  assert.deepEqual(caches.held("galaius-pages"), [PAGE], "a server in trouble says nothing of who he is");
  for (const [why, answer] of [["the sign-in page", new Response("<form>")], ["refused", new Response("", { status: 403 })], ["another place", { status: 0, type: "opaqueredirect", headers: new Headers(), clone() { return this; } }]]) {
    page = () => new Response(DRAWN, { headers: { "x-galaius-keep": "his" } });
    await again();
    page = () => answer;
    await opens();
    assert.deepEqual(caches.held("galaius-pages"), [], why);
  }
});

test("the sign-in page is never kept for the program, nor a page without its program", async () => {
  const { caches, opens, asks, keeps } = worker(async (asked) => ((asked.url ?? asked) === PAGE ? new Response(DRAWN, { headers: { "x-galaius-keep": "his" } }) : new Response("<form>")));
  await asks(FILE);
  await opens();
  await keeps("his");
  assert.deepEqual([caches.held("galaius-files"), caches.held("galaius-pages")], [[], []]);
});

/** A page of `his`, open; `starts`: whether its program does. */
const opened = async ({ starts }) => {
  const caches = device(), hears = {}, ticks = [], went = [], cookie = { now: "his" };
  for (const folder of ["galaius-pages", "galaius-files"]) await (await caches.open(folder)).put(PAGE, new Response("kept"));
  const on = { addEventListener: (what, does) => { (hears[what] ??= []).push(does); }, removeEventListener() {}, querySelector: () => null };
  const screen = { ...on, dataset: { keep: "his", version: "v", script: "s", program: "p", today: "/app/", facts: "{}" } }, page = { style: { setProperty() {} }, hidden: false };
  const document = { ...on, documentElement: page, getElementById: (id) => (id === "screen" ? screen : { firstChild: null }), get cookie() { return `galaius_copies=${cookie.now}`; } };
  const window = { ...on, document, caches, navigator: {}, CSS: { supports: () => true }, URL, console: { error() {} }, performance: { mark() {} }, localStorage: { setItem() {} }, sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} }, fetch: async () => new Response(""), location: { reload: () => went.push("reload"), replace: (to) => went.push(to) }, requestAnimationFrame: (does) => does(), setTimeout: (does) => setTimeout(does, 0), setInterval: (does) => ticks.push(does) };
  window.window = window;
  window.starts = async () => { if (!starts) throw new Error("not a program"); return { default: async () => {} }; };
  vm.runInNewContext(script("foot.js").replace("import(script)", "starts()"), window);
  const rests = () => new Promise((done) => setTimeout(done, 40));
  await rests();
  return { caches, page, went, cookie, says: async (what) => { (what ? (hears[what] ?? []) : ticks).forEach((does) => does({ target: {} })); await rests(); } };
};

test("an open page goes as soon as someone else is signed in, or no one", async () => {
  for (const now of ["another", ""]) {
    for (const what of [null, "focus", "pageshow", "visibilitychange"]) {
      const { caches, page, went, cookie, says } = await opened({ starts: true });
      await says(what);
      assert.deepEqual([page.hidden, went], [false, []], "his own page stays");
      cookie.now = now;
      await says(what);
      assert.deepEqual([page.hidden, went, caches.held("galaius-pages")], [true, ["reload"], []], `${what} ${now}`);
    }
  }
});

test("a program that does not start is asked again of the server, not of the device", async () => {
  const { caches, went } = await opened({ starts: false });
  assert.deepEqual([went, caches.held("galaius-files"), caches.held("galaius-pages")], [["reload"], [], []]);
});
