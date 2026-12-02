"""A built page measured as it renders (the build pilot's grade, `pilot`): one HTML file an arm wrote, opened in a headless
Chromium at each width a probe names, nothing reachable but that file, each probe a script reading the page.

The page is a stranger's code: it is served at an address of its own (`ORIGIN`, a `.invalid` host no resolver answers),
every other request aborted and every WebSocket held unconnected, in a fresh browser context per (probe, width), so it reaches nothing of this PC and keeps
nothing between two reads. A probe is the body of an async function given `width` and helpers (`HELPERS`), returning
`{present: bool, said: str}`: whether the known defect it checks is on screen at that width, and what was measured."""

from collections.abc import Sequence

from pydantic import BaseModel, Field

ORIGIN = "http://pilot.invalid"
PAGE = f"{ORIGIN}/index.html"
HEIGHTS = {1440: 900, 1024: 768, 768: 1024, 600: 900, 390: 844, 360: 740, 320: 640}
"""Each width's viewport height (a phone's or a laptop's); a width not listed is 900 px tall."""
SETTLE_MS = 300

HELPERS = """
const $ = (name, root = document) => root.querySelector(`[data-pilot="${name}"]`);
const $$ = (name, root = document) => [...root.querySelectorAll(`[data-pilot="${name}"]`)];
const box = element => element.getBoundingClientRect();
const wait = ms => new Promise(done => setTimeout(done, ms));
const overlap = (a, b) => { const r = box(a), s = box(b); return Math.max(0, Math.min(r.right, s.right) - Math.max(r.left, s.left)) * Math.max(0, Math.min(r.bottom, s.bottom) - Math.max(r.top, s.top)); };
const inside = (inner, outer, slack = 1) => { const r = box(inner), s = box(outer); return r.left >= s.left - slack && r.right <= s.right + slack && r.top >= s.top - slack && r.bottom <= s.bottom + slack; };
const frame = (hash, width = innerWidth, height = innerHeight) => new Promise(done => {
  const element = document.createElement("iframe");
  element.style.cssText = `position:absolute;left:-${width + 100}px;top:0;width:${width}px;height:${height}px;border:0`;
  element.onload = () => setTimeout(() => done(element.contentDocument), SETTLE);
  element.src = "/index.html" + hash;
  document.body.appendChild(element);
});
const missing = (...names) => names.filter(name => !$(name));
""".replace("SETTLE", str(SETTLE_MS))


class Probe(BaseModel):
    """One check of one known defect (`defect`, 0-based in its task's `key`)."""

    defect: int = Field(ge=0)
    js: str = Field(min_length=1)
    hash: str = Field(default="", pattern=r"^(#[\w-]*)?$")
    """The page's address fragment as it opens (`#en`, `#loading`): the build's states, as its task names them."""
    widths: tuple[int, ...] = (1440, 390, 360, 320)


class Measure(BaseModel):
    defect: int
    present: bool
    said: str


def measure(html: str, probes: Sequence[Probe]) -> list[Measure]:
    """Each probe of `html` at each of its widths: present at the first width it is found at (with what was measured
    there), else absent with what the last width measured. A page that does not open, or a probe that throws, counts
    as present: a build that cannot be measured has not avoided the defect."""
    from playwright.sync_api import Error, sync_playwright

    body = html.encode()
    found: list[Measure] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            for probe in probes:
                result = Measure(defect=probe.defect, present=False, said="no width measured")
                for width in probe.widths:
                    context = browser.new_context(viewport={"width": width, "height": HEIGHTS.get(width, 900)}, java_script_enabled=True,
                                                  service_workers="block", accept_downloads=False)
                    context.route("**/*", lambda route: route.fulfill(status=200, body=body, content_type="text/html; charset=utf-8")
                                  if route.request.url.split("#")[0] in (PAGE, f"{ORIGIN}/") else route.abort())
                    context.route_web_socket("**/*", lambda socket: None)   # never routed above: each WebSocket held, unconnected
                    try:
                        page = context.new_page()
                        page.goto(PAGE + probe.hash, wait_until="load", timeout=15_000)
                        page.wait_for_timeout(SETTLE_MS)
                        said = page.evaluate(f"async width => {{ {HELPERS}\n{probe.js}\n }}", width)
                        present, text = bool(said.get("present", True)), str(said.get("said", ""))[:300]
                    except (Error, AttributeError, TypeError) as error:
                        present, text = True, f"not measurable: {str(error).splitlines()[0][:200]}"
                    finally:
                        context.close()
                    result = Measure(defect=probe.defect, present=present, said=f"{width} px{probe.hash}: {text}")
                    if present:
                        break
                found.append(result)
        finally:
            browser.close()
    return found


def text_of(html: str, hashes: Sequence[str] = ("",), width: int = 1440) -> str:
    """What the page shows as text in each state `hashes` names (its `innerText`), for a judge to read."""
    from playwright.sync_api import Error, sync_playwright

    body = html.encode()
    shown = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            for hash_ in hashes:
                context = browser.new_context(viewport={"width": width, "height": HEIGHTS.get(width, 900)}, service_workers="block")
                context.route("**/*", lambda route: route.fulfill(status=200, body=body, content_type="text/html; charset=utf-8")
                              if route.request.url.split("#")[0] in (PAGE, f"{ORIGIN}/") else route.abort())
                context.route_web_socket("**/*", lambda socket: None)
                try:
                    page = context.new_page()
                    page.goto(PAGE + hash_, wait_until="load", timeout=15_000)
                    page.wait_for_timeout(SETTLE_MS)
                    controls = page.evaluate("""() => [...document.querySelectorAll('button, input, [role]')].map(element =>
                        `${element.tagName.toLowerCase()}${element.getAttribute('role') ? '[role=' + element.getAttribute('role') + ']' : ''}: `
                        + (element.getAttribute('aria-label') || element.labels?.[0]?.innerText || element.innerText || '').trim()).join('\\n')""")
                    shown.append(f"State {hash_ or '(as it opens)'}:\n{page.inner_text('body')}\nControls and their labels:\n{controls}")
                except Error as error:
                    shown.append(f"State {hash_ or '(as it opens)'}: does not open ({str(error).splitlines()[0][:200]})")
                finally:
                    context.close()
        finally:
            browser.close()
    return "\n\n".join(shown)
