// The device keeps the last page of each conversation and the files it is made of. A page kept is shown at once and read again
// behind; the files a new page names are fetched then, so a release costs nothing on opening. Signing out empties `PAGES`.
const PAGES = "galaius-pages", FILES = "galaius-files", KEPT = 30;
const isPage = (request) => request.mode === "navigate" && request.method === "GET";
const isFile = (url) => url.origin === location.origin && /\/page[^/]*\.(js|wasm)$|\.woff2$/.test(url.pathname);

const file = async (request) => {
  const kept = await caches.match(request.url, { cacheName: FILES });
  if (kept) return kept;
  const got = await fetch(request);
  if (got.ok) await (await caches.open(FILES)).put(request.url, got.clone());
  return got;
};

const readAgain = async (request) => {
  const got = await fetch(request.url, { credentials: "same-origin" }), pages = await caches.open(PAGES), key = new URL(request.url).pathname;
  // Signed out, or no longer his: what was kept goes.
  if (got.redirected || got.status === 401 || got.status === 403 || got.status === 404) await pages.delete(key);
  if (!got.ok || got.redirected) return got;
  const text = await got.clone().text();
  await pages.delete(key);
  await pages.put(key, got.clone());
  for (const old of (await pages.keys()).slice(0, -KEPT)) await pages.delete(old);
  const names = [...text.matchAll(/["'(](\/[^"'()\s]+\.(?:js|wasm|woff2))["')]/g)].map((found) => found[1]);
  await Promise.all([...new Set(names)].map((name) => file(new Request(name)).catch(() => {})));
  return got;
};

addEventListener("install", () => skipWaiting());
addEventListener("activate", (event) => event.waitUntil(clients.claim()));
addEventListener("fetch", (event) => {
  const { request } = event, url = new URL(request.url);
  if (isFile(url)) return event.respondWith(file(request));
  if (!isPage(request) || !url.pathname.includes("/c/")) return;
  const fresh = readAgain(request);
  event.waitUntil(fresh.catch(() => {}));
  event.respondWith(caches.match(url.pathname, { cacheName: PAGES }).then((kept) => kept ?? fresh));
});
