// The device keeps the last pages opened and the files they are made of. One kept is shown at once and asked again of the
// server behind it. Nothing is written before the page itself says who is signed in: a page that is another's is not kept.
const PAGES = "galaius-pages", FILES = "galaius-files", KEPT = 30, FILES_KEPT = 12;
/** What the server answered to a page's address, until that page says it may be kept. */
const answers = new Map();
const isFile = (url) => url.origin === location.origin && /\/page\/[0-9a-f]+\/[\w.]+$/.test(url.pathname);
/** A page by its address and its workspace: what stands over it is not another page. */
const keyOf = (address) => { const url = new URL(address), w = url.searchParams.get("w"); return url.origin + url.pathname + (w ? `?w=${w}` : ""); };

const file = async (address) => {
  const kept = await caches.match(address, { cacheName: FILES });
  if (kept) return kept;
  const got = await fetch(address), files = await caches.open(FILES);
  // The sign-in page may answer in its place: only what the server says never changes is that file.
  if (got.ok && /immutable/.test(got.headers.get("cache-control"))) await files.put(address, got.clone());
  for (const old of (await files.keys()).slice(0, -FILES_KEPT)) await files.delete(old);
  return got;
};

/** `asked`: the page's own request, so the browser follows where it is sent; else its address. */
const asks = async (asked) => {
  const got = await fetch(asked, { credentials: "same-origin" });
  // Signed out (a sign-in page answers in its place), or not his any more: what was kept goes. A server in trouble says nothing of it.
  if (got.status < 500 && (got.redirected || !got.headers.get("x-galaius-keep"))) await (await caches.open(PAGES)).delete(keyOf(asked.url ?? asked));
  return got;
};

/** Whether that page still says `tag` is signed in: asked now, no answer is no. */
const still = (page, tag) => new Promise((said) => {
  const { port1, port2 } = new MessageChannel();
  port1.onmessage = ({ data }) => said(data === tag);
  setTimeout(said, 1000, false);
  page.postMessage({ kind: "still" }, [port2]);
});

const keeps = async (page, { tag, version }) => {
  const key = keyOf(page.url), answer = answers.get(key) ?? asks(page.url);
  answers.delete(key);
  const got = await answer;
  if (!got.ok || got.redirected || !tag || got.headers.get("x-galaius-keep") !== tag) return;
  const text = await got.clone().text(), named = (name) => (text.match(new RegExp(`data-${name}="([^"]*)"`)) || [])[1];
  // The files first: a page kept opens with all it needs.
  const files = [named("script"), named("program"), ...[...text.matchAll(/href="([^"]+\.woff2)"/g)].map((found) => found[1])].filter(Boolean).map((name) => new URL(name, page.url).href);
  await Promise.all(files.map(file));
  if ((await Promise.all(files.map((name) => caches.match(name, { cacheName: FILES })))).includes(undefined)) return;
  // He may have signed out since: asked before it is written, and after, so that a sign-out either finds it written and
  // deletes it, or is seen here.
  if (!(await still(page, tag))) return;
  const pages = await caches.open(PAGES);
  await pages.delete(key);
  await pages.put(key, new Response(text, { headers: got.headers }));
  if (!(await still(page, tag))) return void (await pages.delete(key));
  for (const old of (await pages.keys()).slice(0, -KEPT)) await pages.delete(old);
  if (named("version") !== version) page.postMessage({ kind: "version", version: named("version") });
};

addEventListener("install", () => skipWaiting());
addEventListener("activate", (event) => event.waitUntil(clients.claim()));
addEventListener("message", (event) => { if (event.data?.kind === "keep" && event.source) event.waitUntil(keeps(event.source, event.data)); });
addEventListener("fetch", (event) => {
  const { request } = event, url = new URL(request.url);
  if (request.method === "GET" && isFile(url)) return event.respondWith(file(request.url));
  if (request.method !== "GET" || request.mode !== "navigate" || !request.url.startsWith(registration.scope)) return;
  const key = keyOf(request.url), fresh = asks(request);
  answers.set(key, fresh.then((got) => got.clone()));
  event.waitUntil(answers.get(key).catch(() => answers.delete(key)));
  event.respondWith(caches.match(key, { cacheName: PAGES }).then((kept) => kept ?? fresh));
});
