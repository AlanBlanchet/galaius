import asyncio
from contextlib import asynccontextmanager
import base64
import inspect
import json
import logging
import re
import time
from typing import Callable, NamedTuple

from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

from galaius.desktop.accessibility import cdp as _cdp
from galaius.desktop.accessibility.atspi import AtSpi
from galaius.browser.settle import settle_animations
from galaius.actions.models import (
    AnyAction,
    AnnotateAction,
    BROWSER_ONLY_ACTIONS,
    DESKTOP_ONLY_ACTIONS,
    ClickAction,
    ClickElementAction,
    CloseTabAction,
    CompareAction,
    EmulateDeviceAction,
    EvaluateJsAction,
    HandleDialogAction,
    HoverAction,
    NewTabAction,
    PressAction,
    ScreenshotAction,
    SwitchTabAction,
    TypeTextAction,
    WaitForAction,
)
from galaius.browser.manager import BrowserManager
from galaius.diagnostics.debug_output import Debug
from galaius.desktop.window import DesktopWindow
from galaius.desktop import host as desktop_host
from galaius.desktop import ocr as desktop_ocr
from galaius.desktop.frames import Framing
from galaius.desktop.waits import until_text, until_window
from galaius.vision.detect import _desktop_context
from galaius.browser.state import DesktopState, PageState, StateChange, ref_locator
from galaius.desktop.accessibility.element import DesktopElement
from galaius.desktop.cursor import Cursor
from galaius.desktop.nested import NestedBackend

_log = logging.getLogger("galaius")


def _show(pictures: "list[Picture] | None", wanted: bool, raw: bytes, framing: Framing = Framing()) -> str:
    """Hands the batch's reply this capture (`pictures`, what the calling model is shown); the step report's mention of
    it, empty when the step keeps its text alone."""
    if pictures is None or not wanted:
        return ""
    from galaius.server.pictures import Picture  # noqa: PLC0415 — circular: server imports dispatch

    pictures.append(Picture(raw=raw, framing=framing))
    return f"  [picture {len(pictures)}]"


async def _finalize_step(
    action, i, step_idx, invocation_id, step_reports, record_frames, snapshots,
    *, capture_fn, context,
):
    """The per-step tail shared by the desktop and browser runners: save the step report, capture a
    record frame if recording, and run an `observe` VLM query if the action asked for one. Only the
    per-surface capture (`win.capture()` sync vs `page.screenshot()` async) and the observe context
    string differ, so both are injected; ``capture_fn`` may return bytes or an awaitable."""
    from galaius.server.vlm import _run_observe  # noqa: PLC0415 — circular: server imports dispatch

    async def _grab() -> bytes:
        frame = capture_fn()
        return await frame if inspect.isawaitable(frame) else frame

    if step_reports:
        Debug.step_save(invocation_id, i, action.type, "report", step_reports[-1])
    if record_frames is not None:  # one frame per step → captures every action's result
        record_frames.append(await _grab())
    if action.observe:
        obs_bytes = await _grab()
        snapshots[step_idx] = obs_bytes
        Debug.step_save(invocation_id, i, action.type, "observe", obs_bytes, ext="png")
        obs_result = await _run_observe(obs_bytes, action.observe, context)
        step_reports[-1] += f"\n  observation: {obs_result}"

# Typing into a toolkit field after the focusing click: Flutter (GTK) under XTEST doesn't have
# its text-input connection wired up the instant a field focuses, so keystrokes sent into that
# window are silently dropped until it is — non-deterministically, worse under software GL/debug
# builds. Field shows its focus ring (click landed) yet stays empty (#59). So: settle after the
# focusing click, verify the keystrokes registered (a band-scoped pixel diff at the focus point),
# re-type if they didn't.
_TYPE_FOCUS_SETTLE = 0.5   # seconds to let the toolkit wire up text input before the first keys
_TYPE_RENDER = 0.6         # seconds to let the field repaint before judging whether text appeared
_TYPE_RETRIES = 2          # extra type attempts when the keystrokes didn't register
_TYPE_BAND = (230, 30)     # half-(width, height) of the field band the diff inspects, in px
_TYPE_CHANGE_FRAC = 0.012  # min changed fraction of that band that counts as "text appeared"


def _field_changed(before: bytes, after: bytes, cx: int, cy: int) -> bool:
    """Did the field band around the focus point (cx, cy) gain glyphs between two window captures?
    Scoping the diff to the field makes even short typed text a large fraction of the band while
    a caret blink stays tiny — reliably tells "text landed" from "nothing happened" without ever
    mistaking a caret for input (which would double-type). Any error → True (assume it
    registered, so the retry loop can't spin forever)."""
    try:
        import io  # noqa: PLC0415

        from PIL import Image, ImageChops  # noqa: PLC0415

        a = Image.open(io.BytesIO(before)).convert("L")
        b = Image.open(io.BytesIO(after)).convert("L")
        if a.size != b.size:
            return True
        hw, hh = _TYPE_BAND
        box = (max(0, cx - hw), max(0, cy - hh), min(a.size[0], cx + hw), min(a.size[1], cy + hh))
        a, b = a.crop(box), b.crop(box)
        diff = ImageChops.difference(a, b)
        changed = sum(c for v, c in enumerate(diff.histogram()) if v > 20)
        return changed > a.size[0] * a.size[1] * _TYPE_CHANGE_FRAC
    except Exception:
        return True


async def _type_desktop(
    win: "DesktopWindow", text: str, fx: int | None, fy: int | None
) -> str | None:
    """Type ``text`` into a desktop field, re-typing if the keystrokes were dropped during the
    toolkit's post-focus input-connection setup (#59). Only the sandbox/desktop backend path with a
    known focus point (fx, fy) is verified-and-retried — the diff needs both. Safe against
    double-typing: a real type changes the field band far past the threshold, so a landed type is
    detected on the first check and never re-sent; before each retry the field is cleared so a
    partial never accumulates.

    Returns a warning when every attempt was verifiably dropped, else None. Reporting the verdict
    is the point: the retries already knew the text never appeared, but the step still read "typed
    N chars", so a caller drove two Flutter TextFields with three different methods, believed each
    had worked, and only found out by screenshotting after each one (#93). A verified failure is
    worth far more than a confident success."""
    backend = win._backend
    if not text.strip() or fx is None or fy is None or backend is None:
        await win.type_text(text)
        return None  # unverifiable (no focus point / no backend) — nothing to claim either way
    before = win.capture()
    await win.type_text(text)
    for _ in range(_TYPE_RETRIES):
        await asyncio.sleep(_TYPE_RENDER)
        if _field_changed(before, win.capture(), fx, fy):
            return None
        await win.press_key("ctrl+a")
        await win.press_key("Delete")
        await asyncio.sleep(_TYPE_FOCUS_SETTLE)
        await win.type_text(text)
    await asyncio.sleep(_TYPE_RENDER)
    if _field_changed(before, win.capture(), fx, fy):
        return None
    return (
        f"WARNING: the text did not appear in the field after {_TYPE_RETRIES + 1} attempts — the "
        f"keystrokes were sent but the widget never rendered them, so treat this step as FAILED. "
        f"Some toolkits (Flutter/GTK) only accept text input while their toplevel is ACTIVE, which "
        f"a WM-less sandbox cannot always signal. Try: click the field first if you typed without a "
        f"target, then key_press single characters to confirm delivery; if nothing lands, drive the "
        f"value another way (the app's own API/deep-link) rather than trusting this step."
    )


def _element_at(wid: int, x: int, y: int):
    """The smallest already-detected element whose box contains (x, y), or None. Smallest-area
    wins so a click inside a button-within-a-panel snaps to the button, not the panel."""
    hits = [
        el
        for el in (DesktopElement.cached(wid) or [])
        if el.x <= x <= el.x + el.w and el.y <= y <= el.y + el.h
    ]
    return min(hits, key=lambda el: el.w * el.h) if hits else None


class _Resolved(NamedTuple):
    """What a desktop action resolved to: where to act, the element it named (None for a literal
    coordinate action), a fatal error, and a `note` appended to the step report — the hedged
    cached-detection annotation or the stale-detection warning (#81, #88)."""

    x: int
    y: int
    el: object | None
    err: str | None
    note: str = ""


def _coord_note(wid: int, win: DesktopWindow, x: int, y: int) -> str:
    """The hedged annotation for a LITERAL coordinate action. What is believed to sit at (x,y) is
    genuinely useful context — but only as an annotation, never as a relabelling, and never at all
    when the detection predates a layout change (a stale guess is worse than none, #88)."""
    stale = DesktopElement.detection_stale(wid, win)
    if stale:
        return f" (WARNING: {stale} — cached refs may name the wrong widget)"
    el = _element_at(wid, x, y)
    return f" (cached detection says: {el.role} {el.name!r})" if el else ""


def _element_note(wid: int, win: DesktopWindow) -> str:
    """#88 item 1: an action resolved BY REF/element/selector against a detection taken under a
    different window geometry is clicking a box that may now hold a different widget. Say so in
    the step report instead of silently acting on it."""
    stale = DesktopElement.detection_stale(wid, win)
    return f" (WARNING: {stale} — re-run get_interactive_elements)" if stale else ""


def _resolve_action_coords(action, wid: int, win: DesktopWindow) -> _Resolved:
    # circular: server imports dispatch
    from galaius.server.core import _not_found  # noqa: PLC0415
    from galaius.server.targets import _name_not_found_msg, _resolve_desktop_el  # noqa: PLC0415

    x = getattr(action, "x", None)
    y = getattr(action, "y", None)
    if x is not None and y is not None:
        # A raw x,y is LITERAL — the caller asked for THAT pixel. This used to SNAP the point onto
        # any cached element whose box contained it, replacing the coordinates with that element's
        # centre and reporting the step as that element; once the layout had changed under a stale
        # cache the click landed elsewhere and was labelled with an unrelated widget (#81, #88).
        return _Resolved(x, y, None, None, _coord_note(wid, win, x, y))
    name = getattr(action, "name", None)
    if name:
        role = getattr(action, "role", None)
        el = AtSpi.find_element(win.name, name=name, role=role)
        if not el:
            return _Resolved(0, 0, None, _name_not_found_msg(win.name, name))
        return _Resolved(el.center_x, el.center_y, el, None)  # live AT-SPI lookup: never stale
    note = _element_note(wid, win)
    element = getattr(action, "element", None)
    if element is not None:
        el = _resolve_desktop_el(wid, win.name, element=element)
        if not el:
            return _Resolved(0, 0, None, _not_found(f"Element {element}"))
        return _Resolved(el.center_x, el.center_y, el, None, note)
    ref = getattr(action, "ref", None)
    if ref:
        el = _resolve_desktop_el(wid, win.name, ref=ref)
        if not el:
            return _Resolved(0, 0, None, _not_found(f"Element ref={ref!r}"))
        return _Resolved(el.center_x, el.center_y, el, None, note)
    selector = getattr(action, "selector", None)
    if selector:
        el = _resolve_desktop_el(wid, win.name, selector=selector)
        if not el:
            return _Resolved(0, 0, None, f"No desktop element matching '{selector}'")
        return _Resolved(el.center_x, el.center_y, el, None, note)
    return _Resolved(0, 0, None, "Provide x,y, name, ref, selector, or element for desktop action")


# Actions that target a DOM element — the ones where "use a stable ref instead" is the right
# advice on a timeout / ambiguous-selector failure. navigate/evaluate_js/etc. are NOT here:
# a ref means nothing for them, so their errors pass through with only the dump trimmed.
_TARGETING_TYPES = frozenset({"click", "hover", "type_text", "drag", "double_click", "select_text"})


def _selector_of(action):
    """The selector an action targeted, if any — for a precise timeout message."""
    return getattr(action, "selector", None)


# Navigate failures split into two causes the agent must react to differently: the TARGET is
# unreachable (DNS/refused/TLS/timeout — nothing galaius can do about it, name it and move on)
# vs a galaius-side failure (worth retrying or reporting). A generic ValueError collapsed both
# into the same shrug (#149).
_NAVIGATE_UNREACHABLE_CODES = {
    "ERR_NAME_NOT_RESOLVED": "DNS lookup failed",
    "ERR_CONNECTION_REFUSED": "connection refused",
    "ERR_CONNECTION_RESET": "connection reset",
    "ERR_CONNECTION_CLOSED": "connection closed",
    "ERR_CONNECTION_TIMED_OUT": "connection timed out",
    "ERR_ADDRESS_UNREACHABLE": "address unreachable",
    "ERR_INTERNET_DISCONNECTED": "no network route",
    "ERR_NETWORK_CHANGED": "network changed mid-request",
    "ERR_TIMED_OUT": "connection timed out",
}
_NAVIGATE_TLS_CODES = ("ERR_CERT_", "ERR_SSL_", "ERR_TLS_")


def _classify_navigate_failure(url: str, msg: str, *, timed_out: bool) -> str:
    for code, label in _NAVIGATE_UNREACHABLE_CODES.items():
        if code in msg:
            return (
                f"navigate: {url!r} is unreachable ({label}) — the target failed to connect, "
                "not galaius."
            )
    if any(code in msg for code in _NAVIGATE_TLS_CODES):
        return (
            f"navigate: {url!r} is unreachable (TLS/certificate error) — the target's "
            "certificate failed, not galaius."
        )
    if timed_out:
        return (
            f"navigate: {url!r} is unreachable (timed out loading) — the target never finished "
            "responding, not galaius."
        )
    first = msg.splitlines()[0] if msg else "no further detail"
    return f"navigate: {url!r} failed on galaius's side: {first}"


async def _final_state_digest(page) -> str:
    """A short snapshot of the page at the moment a wait gave up — the SAME page, so the agent
    doesn't need one more round-trip to see why (#147)."""
    try:
        url = page.url
        title = await page.title()
        text = await page.evaluate(
            "() => (document.body ? document.body.innerText : '').replace(/\\s+/g, ' ').trim()"
        )
        digest = text[:200] + ("…" if len(text) > 200 else "")
        return f"Page state: {title!r} @ {url} — {digest!r}"
    except Exception as e:
        return f"(could not read page state: {e})"


async def _execute_browser_action(action, page):
    """Run a browser action, converting Playwright's opaque 30s "Timeout exceeded" / strict-mode
    dumps into a short message. For element-targeting actions a dead/ambiguous selector is the
    single most common run_actions failure and the recovery is almost always a stable `ref`, so
    we say so; other actions get the same trim without the (irrelevant) ref nudge."""
    targets_element = action.type in _TARGETING_TYPES or bool(_selector_of(action))
    try:
        return await action.execute(page)
    except PlaywrightTimeout:
        if action.type == "navigate":
            raise ValueError(
                _classify_navigate_failure(action.url, "", timed_out=True)
            ) from None
        sel = _selector_of(action)
        if not targets_element:
            state = await _final_state_digest(page)
            raise ValueError(
                f"{action.type} timed out after the configured wait. {state}"
            ) from None
        where = f" for selector {sel!r}" if sel else ""
        raise ValueError(
            f"{action.type} timed out{where}: the target never became actionable. "
            "get_interactive_elements / get_page_state return the page's current elements as refs."
        ) from None
    except PlaywrightError as e:
        msg = str(e)
        first = msg.splitlines()[0]  # trim Playwright's multi-line call-log dump
        if action.type == "navigate":
            raise ValueError(
                _classify_navigate_failure(action.url, msg, timed_out=False)
            ) from None
        if "strict mode violation" in msg:
            # A selector (often :has-text) matched several nodes — duplicated link text
            # (breadcrumb mirrors sidebar) or a generic button label. Say so precisely instead of
            # dumping every match, and point at the unambiguous recoveries (#29).
            sel = _selector_of(action)
            target = f"selector {sel!r}" if sel else "the locator"
            raise ValueError(
                f"{action.type}: {target} matched multiple elements — narrow it (add :visible, a "
                "parent scope, or `>> nth=0`) or use a unique `ref` from get_interactive_elements."
            ) from None
        if "Execution context was destroyed" in msg:
            # Accurate and useless on its own: it names a browser internal rather than what the
            # caller did or should do. It means the page navigated while the script was running —
            # a redirect, a router push, a form submit — so the script never finished. Seen 12
            # times in client logs, always from evaluate_js reading a page as it moved.
            raise ValueError(
                f"{action.type}: the page navigated while the script was running, so it never "
                "finished. Let the navigation settle first — add a `wait_for` step (a selector "
                "that only exists on the destination) before this one, and re-read the page after."
            ) from None
        if not targets_element:
            raise ValueError(f"{action.type} failed: {first}") from None
        sel = _selector_of(action)
        where = f" (selector {sel!r})" if sel else ""
        raise ValueError(
            f"{action.type} failed{where}: {first}. "
            "get_interactive_elements lists the page's elements as refs."
        ) from None


async def _named_locator(page, action):
    """Resolve a name/role/text target to a *single* locator, or fail with an actionable,
    ref-nudging message. Playwright's ``get_by_role``/``get_by_text`` are strict: when the name
    matches many elements they raise an opaque "strict mode violation" dumping every match (the
    real run hit 17). galaius pre-checks the count and instead tells the agent how to recover —
    the stable fix is a unique ``ref`` from ``get_interactive_elements``, which can't be
    ambiguous by construction (raw text/role can)."""
    def _by_name(exact: bool):
        return (
            page.get_by_role(action.role, name=action.name, exact=exact)
            if action.role
            else page.get_by_text(action.name, exact=exact)
        )

    locator = _by_name(exact=False)
    target = f"name={action.name!r}" + (f" role={action.role!r}" if action.role else "")
    count = await locator.count()
    if count == 0:
        raise ValueError(
            f"No element matches {target}. Check the name/role, or use a `ref` from "
            "get_interactive_elements."
        )
    if count == 1:
        return locator
    # Several substring matches. Agents name what they SEE, so resolve the common cases before
    # giving up: (1) exactly one EXACT-text match ('Connexion' vs 'Connexion aide'); (2) exactly
    # one VISIBLE match (the same label hidden in a closed menu/template elsewhere).
    exact = _by_name(exact=True)
    if await exact.count() == 1:
        return exact
    visible_idx = [i for i in range(count) if await locator.nth(i).is_visible()]
    if len(visible_idx) == 1:
        return locator.nth(visible_idx[0])
    # Genuinely ambiguous — describe the matches so the agent can refine without a scan round-trip.
    lines = []
    for i in range(min(count, 5)):
        nth = locator.nth(i)
        try:
            tag = await nth.evaluate("e => e.tagName.toLowerCase()")
            text = re.sub(r"\s+", " ", (await nth.inner_text(timeout=500)).strip())[:50]
            shown = "" if i in visible_idx else " (hidden)"
            lines.append(f"  [{i}] <{tag}> {text!r}{shown}")
        except Exception:
            lines.append(f"  [{i}] (could not inspect)")
    more = f"\n  … and {count - 5} more" if count > 5 else ""
    raise ValueError(
        f"{count} elements match {target} — ambiguous. Matches:\n" + "\n".join(lines) + more +
        "\nUse a `ref` from get_interactive_elements, or a more specific `name`/`selector`."
    )


async def _click_element(
    page, mgr, element: int, tab: int, button: str = "left", click_count: int = 1
) -> bool:
    """Click the numbered ``element`` on ``page``. Prefers the stored element map (its ref →
    locator, or center coordinates); if the map has no entry — it was cleared, or the ref came
    from a scan in a separate call — falls back to the live ``data-galaius-ref="e{N}"`` attribute,
    which persists on the DOM across tool calls until the next scan. So a ref from an earlier
    get_interactive_elements still clicks even when the server-side map is stale (#34). Returns
    False only when the element resolves by neither route (a genuinely stale ref). ``click_count``
    is Playwright's own — 2 is a dblclick, the shape a double_click by ref takes here (#116)."""
    el = mgr.get_element(element, tab)
    if el is not None:
        if el.ref:
            await page.locator(el.playwright_ref).click(button=button, click_count=click_count)
        else:
            await page.mouse.click(el.center_x, el.center_y, button=button, click_count=click_count)
        return True
    locator = page.locator(ref_locator(f"e{element}"))
    if await locator.count() == 1:  # the badge is still on the live DOM — resolve it directly
        await locator.click(button=button, click_count=click_count)
        return True
    return False


def _element_miss(element: int) -> str:
    return (
        f"Element {element} not found on the active tab — re-run get_interactive_elements "
        "(or switch_tab first if it is on another tab)."
    )


def _step(i: int, action_type: str, msg: str) -> str:
    return f"Step {i + 1} ({action_type}): {msg}"


_JS_RESULT_CAP = 4000  # the return value is the point of evaluate_js, so cap generously


def _render_js_result(value) -> str:
    """The evaluate_js return value, JSON-serialised (devtools-style) so dicts / lists / numbers /
    strings all read back unambiguously — this IS the step's output. undefined/null → an explicit
    nudge, since the usual cause is a script that computed a value without ``return``ing it."""
    if value is None:
        return (
            "→ returned undefined/null. To read a value back, `return` it "
            "(e.g. `return document.title`) or use an arrow that returns one."
        )
    try:
        rendered = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        rendered = str(value)
    if len(rendered) > _JS_RESULT_CAP:
        rendered = rendered[:_JS_RESULT_CAP] + f"… (+{len(rendered) - _JS_RESULT_CAP} chars)"
    return rendered


def _fmt_cursor(win=None) -> str:
    # A nested target runs on its own display; reading the process $DISPLAY reports the host's
    # cursor, which never moves while the agent drives the sandbox (#131). Ask the window's own
    # backend when it can answer.
    backend = getattr(win, "_backend", None)
    reader = getattr(backend, "cursor_type", None)
    ct = reader() if callable(reader) else Cursor.current_type()
    return f"{ct} ({Cursor.label(ct)})"


def _click_verb(action) -> str:
    """"clicked" / "right-clicked" / "double-clicked" — the report must NAME a non-left button so
    the agent can see WHICH click it made; a right-click that opened no context menu is otherwise
    indistinguishable from a left-click in the transcript (#91). A double-click is named the same
    way, for the same reason (#116)."""
    button = getattr(action, "button", "left")
    verb = "double-clicked" if getattr(action, "click_count", 1) == 2 else "clicked"
    return verb if button == "left" else f"{button}-{verb}"


def _button_prefix(action) -> str:
    """A non-left BROWSER click, prefixed onto the step's change description: the browser reports a
    click as a before/after state diff, which alone never reveals which button was pressed (#91)."""
    return "" if getattr(action, "button", "left") == "left" else f"{_click_verb(action)}: "


def _el_report(verb: str, el, note: str = "", win=None) -> str:
    # Reference elements by ref/index + role/name — never pixel coordinates. The agent
    # acts via refs; resolved coords are a dispatch implementation detail it must not see.
    return f"{verb} [{el.index}] {el.role}: {el.name!r} cursor={_fmt_cursor(win)}{note}"


def _xy_report(verb: str, x: int, y: int, note: str = "", win=None) -> str:
    # A raw-coordinate action reports the ACTUAL coordinates it acted on: this said only "at
    # coordinates", which — combined with the old snap — left the agent unable to tell where the
    # click actually landed (#81). `note` carries the hedged cached-detection annotation.
    return f"{verb} at ({x},{y}) cursor={_fmt_cursor(win)}{note}"


def _report_with_change(win_name: str, before: DesktopState, report: str) -> str:
    after = DesktopState.capture(win_name)
    change = DesktopState.compute_change(before, after)
    if change:
        report += f"\n  \u2192 {change}"
    return report


async def _settle_and_diff(mgr, page, action, tab: int, before: PageState):
    """The tail every mutating BROWSER branch repeats: honour the action's own ``wait``, recapture,
    and diff against ``before``. Returns ``(final_state, description)`` — the state is handed back
    rather than set here because the batch's closing summary reads it (#71/#65).

    The desktop twin is :func:`_mutating_step`; a browser step can't use a context manager for the
    same job because ``final`` has to reach the enclosing runner."""
    from galaius.server.capture import _capture, _wait as _wait_fn  # noqa: PLC0415 — circular

    if action.wait:
        await _wait_fn(page, action.wait)
    final = await _capture(mgr, tab=tab)
    return final, StateChange.compute(before, final).description


class _StepReport:
    """What a mutating desktop step produces, set inside :func:`_mutating_step`: ``text`` is the
    verb line (annotated with the window change), ``suffix`` is appended AFTER that annotation —
    for a warning that must not read as part of the change, e.g. a verified-dropped type (#93)."""

    __slots__ = ("text", "suffix")

    def __init__(self) -> None:
        self.text = ""
        self.suffix = ""


@asynccontextmanager
async def _mutating_step(win: DesktopWindow, i: int, action, step_reports: list[str]):
    """The shape EVERY mutating desktop branch repeats: snapshot the window, act, then append the
    step's report annotated with what changed. Each branch had its own hand-written copy of these
    four lines, so a change to how a desktop mutation reports had to be made six times and
    drifted (#71). The branch now contributes only its own action and verb:

        async with _mutating_step(win, i, action, step_reports) as step:
            await win.press_key(action.key)
            step.text = f"pressed {action.key}"
    """
    before = DesktopState.capture(win.name)
    step = _StepReport()
    yield step
    report = _report_with_change(win.name, before, step.text) + step.suffix
    step_reports.append(_step(i, action.type, report))


_UNSET = object()  # "not resolved yet", distinct from a resolved None (no port found)


class _CdpSlot:
    """The CDP bridge for ONE ``run_actions`` desktop batch — #126/#143/#174's DOM-level path.

    Opened lazily on the first action that needs it, reused by every later action in the SAME
    batch (one port lookup, one websocket handshake), and closed by the batch's own ``finally`` —
    never cached beyond one ``run_actions`` call, so a relaunched app between two calls never
    inherits a stale connection. A window not bound to a :class:`NestedBackend`, or a launch that
    named no ``--remote-debugging-port``, resolves to "unavailable" once and stays that way for
    the rest of the batch (no repeated polling)."""

    def __init__(self, win: DesktopWindow):
        self._win = win
        self._port: int | None = _UNSET
        self._bridge: "_cdp.CDPBridge | None" = None
        self._error: str | None = None

    async def _port_once(self) -> int | None:
        if self._port is _UNSET:
            backend = getattr(self._win, "_backend", None)
            if isinstance(backend, NestedBackend) and self._win.wid:
                self._port = await asyncio.to_thread(backend.debug_port_for_wid, self._win.wid)
            else:
                self._port = None
        return self._port

    async def available(self) -> bool:
        return await self._port_once() is not None

    async def ensure(self) -> "tuple[_cdp.CDPBridge | None, str | None]":
        """The connected bridge for this batch, connecting on first call. Later calls (this
        action, or a later one) get the SAME bridge — or the SAME cached error, never retried
        mid-batch against a port that already refused once."""
        if self._bridge is not None:
            return self._bridge, None
        if self._error is not None:
            return None, self._error
        port = await self._port_once()
        if port is None:
            self._error = (
                "no --remote-debugging-port on this launch — relaunch with it "
                "(e.g. --remote-debugging-port=0) for DOM-accurate click/type_text/evaluate_js"
            )
            return None, self._error
        try:
            targets = await _cdp.list_targets(port)
            target = _cdp.pick_target(targets)
            if target is None:
                self._error = f"CDP port {port} is up but exposes no page target"
                return None, self._error
            bridge = _cdp.CDPBridge(port, target)
            await bridge.connect()
        except Exception as exc:  # noqa: BLE001 — any failure here means "use the fallback"
            self._error = f"CDP connect to port {port} failed ({exc}) — using synthetic input"
            return None, self._error
        self._bridge = bridge
        return bridge, None

    async def aclose(self) -> None:
        if self._bridge is not None:
            await self._bridge.close()
            self._bridge = None


class _DesktopCtx(NamedTuple):
    """Everything a desktop action handler needs. Passed instead of closing over the runner's
    locals, so each handler is an independent function rather than a branch of one long ladder."""

    win: DesktopWindow
    wid: int
    i: int
    action: object
    step_reports: list[str]
    snapshots: dict[int, bytes]
    step_idx: int
    invocation_id: str | None
    cdp: _CdpSlot | None = None
    pictures: "list[Picture] | None" = None

    def say(self, report: str) -> None:
        self.step_reports.append(_step(self.i, self.action.type, report))

    def skip(self, why: str) -> None:
        self.say(f"SKIPPED: {why}")


# type string -> handler. Replaces the isinstance ladder the desktop runner used to be: adding an
# action is now one registration next to its behaviour, not an edit to a 200-line chain, and each
# handler is reachable (and testable) on its own (#71).
_DESKTOP_HANDLERS: dict[str, "Callable"] = {}


def _handles(*types: str):
    def register(fn):
        for t in types:
            _DESKTOP_HANDLERS[t] = fn
        return fn

    return register


@_handles("sleep")
async def _d_sleep(c: _DesktopCtx) -> None:
    await asyncio.sleep(c.action.duration)
    c.say(f"waited {c.action.duration}s")


# What galaius itself typed into each target lately, newest first: its echo in the focused field
# must never satisfy a text wait (typing "calculator" is not Spotlight finding Calculator).
_TYPED: dict[str, list[tuple[float, str]]] = {}
_TYPED_TTL_S = 300.0


def _remember_typed(win: DesktopWindow, text: str) -> None:
    now = time.monotonic()
    fresh = [(t, s) for t, s in _TYPED.get(win.name, []) if now - t < _TYPED_TTL_S]
    _TYPED[win.name] = [(now, text), *fresh][:3]


def _typed_into(win: DesktopWindow) -> list[str]:
    now = time.monotonic()
    return [s for t, s in _TYPED.get(win.name, []) if now - t < _TYPED_TTL_S]


def _text_region(win: DesktopWindow, region) -> tuple[str, Framing]:
    """What a text wait reads, as a description and the crop of ``win.capture()`` that gives it.

    ``"window"`` on a screen target = the host's ACTIVE window (the launcher that just opened, not
    the editor beside it), clipped to the capture; with no active window it falls back to the whole
    target and says so. On a window target the capture already IS the window."""
    if isinstance(region, tuple):
        return f"region {region[2]}x{region[3]}+{region[0]}+{region[1]}", Framing(region=region)
    if region == "screen" or not win.is_screen:
        return f"{win.name} {win.w}x{win.h}", Framing()
    try:
        active = win.backend.active_window()
    except NotImplementedError:
        active = None
    if active is None:
        return f"{win.name} {win.w}x{win.h} (no active window found)", Framing()
    x0, y0 = max(active.x - win.x, 0), max(active.y - win.y, 0)
    x1, y1 = min(active.x + active.w - win.x, win.w), min(active.y + active.h - win.y, win.h)
    if x1 <= x0 or y1 <= y0:
        return f"{win.name} {win.w}x{win.h} (active window off this target)", Framing()
    return (
        f"active window {active.title!r} {x1 - x0}x{y1 - y0}+{x0}+{y0}",
        Framing(region=(x0, y0, x1 - x0, y1 - y0)),
    )


def _desktop_windows(win: DesktopWindow):
    """The window lister for the desktop ``win`` lives on: its bound backend (the sandbox, or the
    host desktop behind a screen target), else the host desktop."""
    backend = win.backend if win.backend is not None else desktop_host.host_desktop()
    return backend.windows


@_handles("wait_for")
async def _d_wait_for(c: _DesktopCtx) -> None:
    # A `selector` wait never gets here: it needs a DOM (the runner's browser-only guard).
    action, seconds = c.action, c.action.timeout / 1000
    present = action.state == "visible"
    if action.window is not None:
        c.say(await until_window(
            _desktop_windows(c.win), action.window, present=present, timeout_s=seconds,
        ))
    elif action.text is not None:
        reader = desktop_ocr.text_reader()
        area, framing = await asyncio.to_thread(_text_region, c.win, action.region)
        found = await until_text(
            lambda: reader.read(framing.apply(c.win.capture())[0]), action.text,
            present=present, timeout_s=seconds, typed=_typed_into(c.win),
        )
        c.say(f"{found} (read {area})")
    else:
        c.say(await action.execute(None))


@_handles("resize")
async def _d_resize(c: _DesktopCtx) -> None:
    # #84: resize the native window in-band, instead of the reporter's `xdotool windowsize`
    # workaround. The window's own geometry is re-read by resize(), so before→after is the
    # honest report — and a WM that clamps the request shows up as a mismatch.
    action, win = c.action, c.win
    before = f"{win.w}x{win.h}"
    if not await win.resize(action.width, action.height):
        c.skip(
            f"this target cannot be resized (still {before}) — a screen target has no window "
            "to resize; relaunch the app at the wanted size"
        )
        return
    after = f"{win.w}x{win.h}"
    report = f"resized {before} -> {after}"
    if after != f"{action.width}x{action.height}":
        report += f" (requested {action.width}x{action.height}; the WM adjusted it)"
    # Every cached box describes the OLD layout now — say so rather than let the next
    # ref-targeted step click a widget that moved (#88).
    c.say(report + ". Element refs are now stale — re-run get_interactive_elements")


async def _dispatch_click(c: _DesktopCtx, x: float, y: float, button_code: int = 1, count: int = 1) -> str:
    """Click at (x, y) via the window's CDP bridge when it has one — a REAL Chromium
    ``Input.dispatchMouseEvent``, which moves DOM focus the way a trusted click always does
    (#174), unlike a JS-dispatched event. Falls back to the existing synthetic-X path when no
    bridge is available. Returns which path ran, appended to the step report so the agent knows
    (never silently one or the other)."""
    if c.cdp is not None:
        bridge, err = await c.cdp.ensure()
        if bridge is not None:
            button = c.win._BUTTON_NAMES.get(button_code, "left")
            await bridge.page.mouse.click(x, y, button=button, click_count=count)
            return "via CDP"
        if err:
            _log.info("desktop click at (%s,%s) falling back to synthetic input: %s", x, y, err)
    await c.win.click(x, y, button_code, count=count)
    return "via synthetic input"


@_handles("click", "click_element", "double_click")
async def _d_click(c: _DesktopCtx) -> None:
    x, y, el, err, note = _resolve_action_coords(c.action, c.wid, c.win)
    if err:
        c.skip(err)
        return
    async with _mutating_step(c.win, c.i, c.action, c.step_reports) as step:
        # click_element carries no `button` (nor count), so default left, single, for it (#91). A
        # double_click is this same primitive with count=2 — never two separate clicks, which don't
        # coalesce into a toolkit-level dblclick (#116).
        path = await _dispatch_click(
            c, x, y, getattr(c.action, "button_code", 1), count=getattr(c.action, "click_count", 1)
        )
        await asyncio.sleep(0.05)
        verb = _click_verb(c.action)
        base = _el_report(verb, el, note, c.win) if el else _xy_report(verb, x, y, note, c.win)
        step.text = f"{base} ({path})"


@_handles("hover")
async def _d_hover(c: _DesktopCtx) -> None:
    x, y, el, err, note = _resolve_action_coords(c.action, c.wid, c.win)
    if err:
        c.skip(err)
        return
    await c.win.hover(x, y)
    await asyncio.sleep(0.05)
    c.say(_el_report("hovered", el, note, c.win) if el else _xy_report("hovered", x, y, note, c.win))


@_handles("type_text")
async def _d_type_text(c: _DesktopCtx) -> None:
    action, win = c.action, c.win
    fx = fy = None
    if action.name or action.ref or action.selector:
        x, y, _, err, _ = _resolve_action_coords(action, c.wid, win)
        if err:
            c.skip(err)
            return
        await _dispatch_click(c, x, y)
        await asyncio.sleep(_TYPE_FOCUS_SETTLE)  # let the toolkit wire up text input (#59)
        fx, fy = x, y
    async with _mutating_step(win, c.i, action, c.step_reports) as step:
        bridge, err = await c.cdp.ensure() if c.cdp is not None else (None, None)
        if bridge is not None:
            # CDP dispatches the real Unicode `text` field per keystroke (#126) — xdotool's
            # per-character XKB keysym lookup is what dropped/garbled characters outside the
            # active keymap.
            if action.clear_first:
                await bridge.page.keyboard.press("Control+A")
                await bridge.page.keyboard.press("Delete")
            await bridge.page.keyboard.type(action.text)
            _remember_typed(win, action.text)
            step.text = f"typed {len(action.text)} chars (via CDP)"
            return
        if err:
            _log.info("desktop type_text falling back to synthetic input: %s", err)
        if action.clear_first:
            await win.press_key("ctrl+a")
            await win.press_key("Delete")
        undelivered = await _type_desktop(win, action.text, fx, fy)
        _remember_typed(win, action.text)
        step.text = f"typed {len(action.text)} chars (via synthetic input)"
        if undelivered:  # a verified drop must not read as a success (#93)
            step.suffix = f"\n  {undelivered}"


@_handles("key_press")
async def _d_key_press(c: _DesktopCtx) -> None:
    async with _mutating_step(c.win, c.i, c.action, c.step_reports) as step:
        await c.win.press_key(c.action.key)
        step.text = f"pressed {c.action.key}"


@_handles("scroll")
async def _d_scroll(c: _DesktopCtx) -> None:
    # The wheel goes to the widget UNDER the pointer, so position IS the target: honor the
    # action's anchor (x,y / ref / selector / name) like click does — the hardcoded window center
    # used to zoom an app's canvas instead of scrolling the dock the caller aimed at (#76).
    action, win = c.action, c.win
    if any(getattr(action, a, None) is not None for a in ("x", "ref", "selector", "name")):
        sx, sy, el, err, _ = _resolve_action_coords(action, c.wid, win)
        if err:
            c.skip(err)
            return
    else:
        sx, sy, el = win.w // 2, win.h // 2, None
    async with _mutating_step(win, c.i, action, c.step_reports) as step:
        await win.scroll(sx, sy, action.direction, action.amount)
        at = f" at {el.name!r}" if el is not None and el.name else f" at ({sx},{sy})"
        step.text = f"scrolled {action.direction} x{action.amount}{at}"


@_handles("drag")
async def _d_drag(c: _DesktopCtx) -> None:
    from galaius.server.targets import _resolve_desktop_el  # noqa: PLC0415 — circular

    action, win = c.action, c.win
    fx, fy = action.from_x, action.from_y
    tx, ty = action.to_x, action.to_y
    for ref_attr, label in (("from_ref", "from_ref"), ("to_ref", "to_ref")):
        ref = getattr(action, ref_attr)
        if not ref:
            continue
        el = _resolve_desktop_el(c.wid, win.name, ref=ref)
        if el is None:
            c.skip(f"{label} element {ref!r} not found")
            return
        if ref_attr == "from_ref":
            fx, fy = el.center_x, el.center_y
        else:
            tx, ty = el.center_x, el.center_y
    async with _mutating_step(win, c.i, action, c.step_reports) as step:
        await win.drag(fx, fy, tx, ty, action.steps)
        step.text = f"dragged ({fx},{fy})->({tx},{ty})"


@_handles("evaluate_js")
async def _d_evaluate_js(c: _DesktopCtx) -> None:
    """The desktop side of #143: run against the window's own DOM via CDP. Only reachable at all
    when the runner's browser-only guard already confirmed a bridge is available for this
    window — a plain nested target (no debug port) never gets here, still errors upstream."""
    bridge, err = await c.cdp.ensure() if c.cdp is not None else (None, "no CDP bridge for this window")
    if bridge is None:
        c.skip(f"evaluate_js needs a CDP bridge ({err})")
        return
    async with _mutating_step(c.win, c.i, c.action, c.step_reports) as step:
        result = await _execute_browser_action(c.action, bridge.page)
        step.text = f"(via CDP) {_render_js_result(result)}"


@_handles("screenshot")
async def _d_screenshot(c: _DesktopCtx) -> None:
    from galaius.server.capture import _capture_desktop  # noqa: PLC0415 — circular

    framing = Framing(region=c.action.region, max_width=c.action.max_width)
    raw, screenshot_bytes, report = await _capture_desktop(c.win, c.action.query, c.action.path, framing=framing)
    c.snapshots[c.step_idx] = screenshot_bytes
    Debug.step_save(
        c.invocation_id, c.i, c.action.type, "screenshot", screenshot_bytes, ext="png"
    )
    c.say(report + _show(c.pictures, c.action.return_image, raw, framing))


@_handles("annotate")
async def _d_annotate(c: _DesktopCtx) -> None:
    from galaius.server.capture import _annotate_desktop  # noqa: PLC0415 — circular

    _, report = await _annotate_desktop(c.win, c.action.query, invocation_id=c.invocation_id)
    c.snapshots[c.step_idx] = c.win.capture()
    c.say(report)


@_handles("http_request")
async def _d_http_request(c: _DesktopCtx) -> None:
    c.say(str(await c.action.execute(None)))


async def _run_actions_desktop(
    win: DesktopWindow,
    actions: list[AnyAction],
    query: str | None,
    invocation_id: str | None = None,
    record_frames: list[bytes] | None = None,
    wait: str | None = None,
    pictures: "list[Picture] | None" = None,
) -> str:
    # circular: server imports dispatch
    from galaius.server.capture import _capture_desktop  # noqa: PLC0415
    from galaius.server.core import _desktop_label  # noqa: PLC0415
    from galaius.server.vlm import _run_compare  # noqa: PLC0415

    wid = win.wid
    label = _desktop_label(win)
    step_reports: list[str] = []
    snapshots: dict[int, bytes] = {}
    # One CDP bridge for this whole batch (#126/#143/#174) — opened on first use, closed in the
    # `finally` below regardless of how the loop ends, never carried into a later run_actions call.
    cdp_slot = _CdpSlot(win)

    from galaius.server.capture import _parse_wait_seconds  # noqa: PLC0415 — circular: server imports dispatch

    def seconds_for(condition: str) -> float:
        seconds = _parse_wait_seconds(condition)
        if seconds is None:
            raise ValueError("Desktop wait takes a duration like '2s'; selectors/load states need a browser")
        return seconds

    # Reject invalid batch waits before any input is sent.
    try:
        batch_seconds = seconds_for(wait) if wait else None
    except ValueError as exc:
        return f"{label}\nERROR: {exc}"

    try:
        for i, action in enumerate(actions):
            step_idx = i + 1
            _log.info("desktop action %d: %s", step_idx, action.type)

            try:
                step_seconds = seconds_for(action.wait) if action.wait else None
            except ValueError as exc:
                step_reports.append(_step(i, action.type, f"ERROR: {exc}"))
                continue
            capture_step = isinstance(action, (ScreenshotAction, AnnotateAction))
            if capture_step and step_seconds is not None:
                await asyncio.sleep(step_seconds)

            if isinstance(action, CompareAction):
                result = await _run_compare(
                    snapshots, action.steps, action.query, _desktop_context(win)
                )
                step_reports.append(_step(i, action.type, result))
                if step_seconds is not None:
                    await asyncio.sleep(step_seconds)
                continue

            # A BARE `wait_for` (timeout only) is a plain pause, meaningful on any surface, so it
            # is not rejected here even though `wait_for` is otherwise browser-only; its
            # selector/text forms need a DOM and say so precisely. `evaluate_js` is carved out the
            # same way when THIS window's launch actually exposes a CDP port (#143) — otherwise it
            # keeps the old browser-only rejection, since there is truly no DOM to reach.
            is_bridged_js = action.type == "evaluate_js" and await cdp_slot.available()
            if (
                action.type in BROWSER_ONLY_ACTIONS
                and not getattr(action, "runs_on_desktop", False)
                and not is_bridged_js
            ):
                hint = (
                    "a selector wait needs a DOM — on a desktop target wait on "
                    "window=\"<title>\" or text=\"<words on screen>\" instead"
                    if isinstance(action, WaitForAction)
                    else "use a session instead of window (or relaunch with "
                         "--remote-debugging-port for a nested Electron/VS Code target)"
                )
                step_reports.append(
                    _step(i, action.type, f"Action '{action.type}' is browser-only — {hint}")
                )
                continue

            try:
                handler = _DESKTOP_HANDLERS.get(action.type)
                if handler is None:
                    step_reports.append(
                        _step(i, action.type, f"Action '{action.type}' not supported on desktop")
                    )
                else:
                    await handler(
                        _DesktopCtx(
                            win, wid, i, action, step_reports, snapshots, step_idx,
                            invocation_id, cdp_slot, pictures,
                        )
                    )

                if not capture_step and step_seconds is not None:
                    await asyncio.sleep(step_seconds)
                await asyncio.sleep(0.1)

                await _finalize_step(
                    action, i, step_idx, invocation_id, step_reports, record_frames, snapshots,
                    capture_fn=win.capture, context=_desktop_context(win),
                )
            except Exception as exc:
                # Sibling of the browser loop's guard (#138, #139): a handler failure must not
                # discard the steps already run or abort the ones still queued.
                _log.warning("desktop action %d (%s) failed: %s", step_idx, action.type, exc)
                step_reports.append(_step(i, action.type, f"ERROR: {exc}"))
                continue

        if batch_seconds is not None:
            await asyncio.sleep(batch_seconds)
        if query:
            _, _, final_summary = await _capture_desktop(win, query)
        else:
            final_summary = f"{win.name} ({win.w}x{win.h})"

        report = (
            f"{label}\n"
            + "\n".join(step_reports)
            + f"\n\n---\nFinal state: {final_summary}"
        )

        Debug.save("desktop_final", report, invocation_id=invocation_id)
        return report
    finally:
        await cdp_slot.aclose()


async def _run_actions_browser(
    mgr: BrowserManager,
    actions: list[AnyAction],
    query: str | None,
    scope: str | None,
    wait: str | None,
    session: str,
    invocation_id: str | None = None,
    record_frames: list[bytes] | None = None,
    pictures: "list[Picture] | None" = None,
) -> str:
    # circular: server imports dispatch
    from galaius.server.capture import _annotate_and_describe, _capture, _element_screenshot, _wait as _wait_fn  # noqa: PLC0415
    from galaius.server.core import _save_to_path, _saved_note, _session_response  # noqa: PLC0415
    from galaius.server.vlm import _analyze, _run_compare, _run_observe  # noqa: PLC0415

    current_tab = mgr.active_tab  # the tab the prior tab-less scan acted on, so its refs resolve (#34)
    page = None
    step_reports: list[str] = []
    final: PageState | None = None
    snapshots: dict[int, bytes] = {}

    for i, action in enumerate(actions):
        try:
            step_idx = i + 1
            _log.info("browser action %d: %s", step_idx, action.type)

            # The mirror of the desktop runner's browser-only guard: a native-window action has no
            # browser meaning, so name the browser-side equivalent instead of failing obscurely (#84).
            if action.type in DESKTOP_ONLY_ACTIONS:
                step_reports.append(
                    _step(
                        i,
                        action.type,
                        f"Action '{action.type}' is desktop-only (it resizes a native window) — for a "
                        "browser viewport use emulate_device (width+height, or a device name like "
                        "'iPhone 13'), which sets true device metrics",
                    )
                )
                continue

            # Tab controls resolve their destination below. Looking up the old page first
            # would prevent leaving a crashed tab (#280).
            if page is None and not isinstance(action, (NewTabAction, SwitchTabAction, CloseTabAction)):
                page = await mgr.get_page(current_tab)

            capture_step = isinstance(action, (ScreenshotAction, AnnotateAction))
            wait_consumed = capture_step
            if capture_step and action.wait:
                await _wait_fn(page, action.wait)

            if isinstance(action, CompareAction):
                ctx = f"Browser session comparison of steps {action.steps}"
                result = await _run_compare(snapshots, action.steps, action.query, ctx)
                step_reports.append(_step(i, action.type, result))
                if action.wait:
                    await _wait_fn(page, action.wait)
                continue

            if isinstance(action, HandleDialogAction):
                mgr.arm_dialog(action.action, action.prompt_text)
                answer = f" answering {action.prompt_text!r}" if action.prompt_text else ""
                step_reports.append(
                    _step(i, action.type, f"armed: the next dialog will be {action.action}ed{answer}")
                )
                if action.wait:
                    await _wait_fn(page, action.wait)
                continue

            if isinstance(action, NewTabAction):
                idx = await mgr.new_tab(action.url)
                current_tab = idx
                page = await mgr.get_page(current_tab)
                step_reports.append(_step(i, action.type, f"opened tab {idx}"))

            elif isinstance(action, SwitchTabAction):
                page = await mgr.switch_tab(action.index)  # persists the active tab on the session (#30)
                current_tab = action.index
                step_reports.append(
                    _step(i, action.type, f"switched to tab {action.index}")
                )

            elif isinstance(action, CloseTabAction):
                idx = action.index if action.index is not None else mgr.tab_count - 1
                await mgr.close_tab(idx)  # adjusts the session's active tab to stay valid
                current_tab = mgr.active_tab
                page = await mgr.get_page(current_tab)
                step_reports.append(_step(i, action.type, f"closed tab {idx}"))

            elif isinstance(action, AnnotateAction):
                report = await _annotate_and_describe(
                    mgr, current_tab, action.scope, action.query, action.limit
                )
                step_reports.append(_step(i, action.type, report))
                final = await _capture(mgr, scope=action.scope, tab=current_tab)
                snapshots[step_idx] = base64.b64decode(final.screenshot_base64)

            elif isinstance(action, ClickElementAction):
                before = await _capture(mgr, tab=current_tab)
                if not await _click_element(page, mgr, action.element, current_tab):
                    step_reports.append(_step(i, action.type, _element_miss(action.element)))
                    continue
                final, desc = await _settle_and_diff(mgr, page, action, current_tab, before)
                wait_consumed = True
                step_reports.append(_step(i, action.type, desc))

            elif isinstance(action, ClickAction) and (
                action.name or action.element is not None
            ):
                before = await _capture(mgr, tab=current_tab)
                if action.name:
                    locator = await _named_locator(page, action)
                    await locator.click(button=action.button, click_count=action.click_count)
                elif not await _click_element(
                    page, mgr, action.element, current_tab, action.button, action.click_count
                ):
                    step_reports.append(_step(i, action.type, _element_miss(action.element)))
                    continue
                final, desc = await _settle_and_diff(mgr, page, action, current_tab, before)
                wait_consumed = True
                step_reports.append(_step(i, action.type, _button_prefix(action) + desc))

            elif isinstance(action, HoverAction) and action.name:
                locator = await _named_locator(page, action)
                await locator.hover()
                await settle_animations(page)  # final hovered state for the next capture (#49)
                step_reports.append(_step(i, action.type, "hovered"))

            elif isinstance(action, TypeTextAction) and action.name:
                locator = await _named_locator(page, action)
                await locator.click()
                before = await _capture(mgr, tab=current_tab)
                if action.clear_first:
                    await locator.fill(action.text)
                else:
                    await locator.type(action.text)
                final, desc = await _settle_and_diff(mgr, page, action, current_tab, before)
                wait_consumed = True
                step_reports.append(_step(i, action.type, desc))

            elif isinstance(action, ScreenshotAction):
                if action.element is not None or action.selector is not None:
                    report, element_png = await _element_screenshot(
                        mgr, current_tab, action.selector, action.element, action.query, action.path
                    )
                    if element_png is not None:
                        report += _show(pictures, action.return_image, element_png)
                else:
                    state = await _capture(mgr, action.scope, current_tab)
                    raw = snapshots[step_idx] = base64.b64decode(state.screenshot_base64)
                    framing, framed = Framing(region=action.region, max_width=action.max_width), ""
                    if action.region or action.max_width:
                        snapshots[step_idx], framed = framing.apply(raw)
                        state = state.model_copy(update={"screenshot_base64": base64.b64encode(snapshots[step_idx]).decode()})
                    Debug.step_save(
                        invocation_id,
                        i,
                        action.type,
                        "screenshot",
                        snapshots[step_idx],
                        ext="png",
                    )
                    if action.path:  # honour an inline screenshot's path, like the standalone tool (#27)
                        dest = _save_to_path(action.path, snapshots[step_idx])
                    if action.query:
                        report = await _analyze(state, action.query)
                    else:
                        report = f"{state.title} — {state.visible_text[:300]}"
                    if action.path:
                        report += f"  ({_saved_note(dest, snapshots[step_idx])})"
                    report += _show(pictures, action.return_image, raw, framing)
                    report += f"\n{framed}" if framed else ""
                    final = state
                step_reports.append(_step(i, action.type, report))

            elif isinstance(action, EvaluateJsAction):
                # The return value IS the output — surface it JSON-serialised as the step's primary
                # text (never bury it under a change description). Any DOM mutation the script caused
                # shows in the final state / the next observation.
                result = await _execute_browser_action(action, page)
                if action.wait:
                    await _wait_fn(page, action.wait)
                wait_consumed = True
                step_reports.append(_step(i, action.type, _render_js_result(result)))

            elif isinstance(action, EmulateDeviceAction):
                try:
                    # Media features alone need no context rebuild, so a bare reduced_motion call
                    # doesn't disturb the viewport or reload the page (#107).
                    media_desc = await mgr.apply_media(**action._media())
                    if not (action.device or action.width or action.reset):
                        step_reports.append(_step(i, action.type, media_desc))
                        if action.wait:
                            await _wait_fn(page, action.wait)
                        continue
                    desc = await mgr.emulate_device(
                        device=action.device,
                        width=action.width,
                        height=action.height,
                        device_scale_factor=action.device_scale_factor,
                        is_mobile=action.is_mobile,
                        has_touch=action.has_touch,
                        user_agent=action.user_agent,
                        reset=action.reset,
                    )
                    current_tab = 0
                    page = await mgr.get_page(current_tab)  # context rebuilt → refresh the handle
                    await mgr.reapply_media()  # the rebuild dropped the media overrides with it
                    if media_desc:
                        desc = f"{desc}; {media_desc}"
                except ValueError as e:
                    desc = f"SKIPPED: {e}"
                step_reports.append(_step(i, action.type, desc))

            elif not action.mutates:
                result = await _execute_browser_action(action, page)
                step_reports.append(_step(i, action.type, str(result)))

            else:
                before = await _capture(mgr, tab=current_tab)
                result = await _execute_browser_action(action, page)
                final, desc = await _settle_and_diff(mgr, page, action, current_tab, before)
                wait_consumed = True
                entry = _step(i, action.type, _button_prefix(action) + desc)
                if result is not None:
                    entry += f"\n  result: {result}"
                if isinstance(action, PressAction) and action._frame is not None:
                    # The frame taken while the pointer was still down: kept for `compare`, saved
                    # to `path`, described by `query` — the settled capture above is after release.
                    snapshots[step_idx] = action._frame
                    entry += _show(pictures, True, action._frame)
                    if action.path:
                        entry += f"\n  held frame: {_saved_note(_save_to_path(action.path, action._frame), action._frame)}"
                    if action.query:
                        entry += f"\n  held frame: {await _run_observe(action._frame, action.query, 'the page at the end of the hold')}"
                step_reports.append(entry)

            if action.wait and not wait_consumed:
                await _wait_fn(page, action.wait)

            # Surface any native dialog this step triggered — an auto-dismissed confirm() used to
            # no-op a click with zero trace, the worst default for admin UIs (#77).
            for msg in mgr.drain_dialog_log():
                step_reports.append(_step(i, "dialog", msg))

            await _finalize_step(
                action, i, step_idx, invocation_id, step_reports, record_frames, snapshots,
                capture_fn=lambda: page.screenshot(type="png"), context=f"Browser step {step_idx}",
            )
        except Exception as exc:
            # One step's failure must not discard every earlier step's report, and must not
            # abort steps still queued after it (#138, #139) — record it and move on; the
            # caller sees the partial batch plus exactly which step broke it.
            _log.warning("browser action %d (%s) failed: %s", step_idx, action.type, exc)
            step_reports.append(_step(i, action.type, f"ERROR: {exc}"))
            continue

    try:
        if wait:
            await _wait_fn(await mgr.get_page(current_tab), wait)
        # Always recapture at the END of the batch: a `final` kept from a mid-batch action's
        # before/after diff misses everything later actions changed (a login redirect, an
        # evaluate_js mutation, a render settling) — the "Final state" summary lagged reality (#65).
        final = await _capture(mgr, scope, current_tab)
        if query:
            final_summary = await _analyze(final, query)
        else:
            final_summary = f"{final.title} — {final.url}\n{final.visible_text[:500]}"
    except Exception as exc:
        # The final-state capture is best-effort commentary on top of the batch, never the reason
        # to discard every step already run (#139) — report the failure and still return them.
        _log.warning("browser final-state capture failed: %s", exc)
        final_summary = f"ERROR capturing final state: {exc}"

    result = _session_response(
        session, "\n".join(step_reports) + f"\n\n---\nFinal state: {final_summary}"
    )
    Debug.save("browser_final", result, invocation_id=invocation_id)
    return result
