"""Browser-session MCP tools: navigate, run_actions, get_page_state, session, download_asset,
get_logs. Thin surfaces — they resolve the target and delegate to the capture/vlm/dispatch
helpers."""

import base64
import json
from typing import Literal

from mcp.types import CallToolResult, TextContent

from galaius.actions.models import AnyAction
from galaius.browser.manager import BrowserManager
from galaius.config.settings import DEFAULT_LIMIT
from galaius.diagnostics.debug_output import Debug
from galaius.actions.dispatch import _run_actions_browser, _run_actions_desktop
from galaius.server import capture, core, targets, vlm
from galaius.server.core import _AUTO_SESSION, _DBG_ACTIONS, _session_response, config, instrumented, mcp
from galaius.server.pictures import Picture, with_pictures
from galaius.browser.state import format_element_list


def _recovered(mgr: BrowserManager | None, body: str) -> str:
    """Prefix any self-recovery note the session raised while serving this call (#89). A session
    that lost every tab (browser crash, or a concurrent caller closing the last tab on the SHARED
    "default" session) heals itself in BrowserManager — but the heal must never be silent, else
    the agent keeps acting as if its page state survived. Drained here, so it rides out on the
    result."""
    notes = mgr.drain_recovery_notes() if mgr else []
    return "\n".join([*notes, body]) if notes else body


@mcp.tool(category="browser")
@instrumented
async def navigate(
    url: str,
    query: str | None = None,
    scope: str | None = None,
    wait: str | None = None,
    timeout: float | None = None,
    debug_dir: str | None = None,
    session: str = _AUTO_SESSION,
    http_credentials: str | None = None,
) -> str:
    """Navigate to a URL and return page content. Browser-only — requires a session, not a window.

    scope: CSS selector to restrict to a page sub-tree.
    wait: "networkidle", "load", "domcontentloaded", a number of seconds (e.g. "3"), or a CSS
        selector (waits for visibility, 10s timeout). Also accepted per-action in run_actions.
    timeout: max milliseconds to wait for navigation. Default uses the 10s context default; raise it
        for slow dev servers that compile routes on first hit (e.g. 60000 for a cold Next.js route).
    query: when set, returns vision analysis instead of text summary.
    http_credentials: "user:password" for an HTTP Basic-auth site — Playwright authenticates at the
        context level so the browser's native Sign-in dialog never appears (that dialog can't be
        typed into reliably). Persists for the session; pass again to change it.
    debug_dir: when set, dump inputs/outputs/screenshots to this directory for debugging.
    """
    inv = Debug.inv()
    Debug.dump_input(inv, {"tool": "navigate", "url": url, "query": query, "scope": scope,
                           "wait": wait, "timeout": timeout, "session": session},
                     vlm._resolved_config(None, "image"))
    mgr = core._sessions.get(session)
    if http_credentials is not None:
        await mgr.apply_http_credentials(http_credentials)  # (#70) auth before the goto
    page = await mgr.get_page()
    await page.goto(url, **({"timeout": timeout} if timeout is not None else {}))
    await capture._wait(page, wait)
    state = await capture._capture(mgr, scope)
    if state.screenshot_base64:
        Debug.save("page", base64.b64decode(state.screenshot_base64), ext="png", invocation_id=inv)
    if query:
        result = _session_response(session, await vlm._analyze(state, query))
    else:
        result = _session_response(session, state.text_summary())
    return _recovered(mgr, result)


@mcp.tool(category="browser", fenced=True)
@instrumented
async def run_actions(
    actions: list[AnyAction],
    query: str | None = None,
    scope: str | None = None,
    wait: str | None = None,
    debug_dir: str | None = None,
    target: str | None = None,
    session: str = _AUTO_SESSION,
    record: bool = False,
    allow_self: bool = False,
) -> str:
    """Execute a sequence of actions on a browser session or desktop window.

    TARGET — the `target` param picks ONE surface:
    - A web page (the common case): leave `target` unset (or "browser"); actions run on browser
      your own session (or the named `session`). This is the default for all web automation.
    - A NATIVE desktop app (not a web page — e.g. a terminal, editor, Electron/GTK/Qt window):
      set `target=<window title substring>`. Call list_desktop_windows FIRST to discover titles.
      While the person works on this computer such an act is refused (it would take their front window,
      pointer and keyboard): start the app with launch_app and use `nested:<title>`. Only when they
      asked for it on their own screen: `target="screen:window:<title>"`.
    - The whole desktop: `target="screen"` (all monitors combined) or `target="screen:<index>"`
      for one monitor (list_desktop_windows shows the monitor indexes) — Linux, Windows, macOS.
      key_press / type_text there go to the desktop itself (the focused window, the OS launcher;
      "super" is the Windows key / Linux launcher, "cmd+space" Spotlight on macOS):
      [{"type":"key_press","key":"super"}, {"type":"type_text","text":"settings","clear_first":false},
       {"type":"wait_for","text":"Settings"}, {"type":"key_press","key":"Return"},
       {"type":"wait_for","window":"Settings"}].
    A desktop `target` and a `session` you named are mutually exclusive. For a website, leave
    `target` unset.

    TARGETING a click/type_text/hover/drag/scroll — any of: `ref` (browser, from
    get_interactive_elements / get_page_state / screenshot — unique, survives re-renders),
    `element` index (desktop), `selector` (CSS), `name`(+`role`) (accessible name), or `x`,`y`
    coordinates. Use whichever fits; a `ref` avoids the "N elements match" ambiguity a bare
    name/selector can hit. A scroll's anchor picks WHICH widget receives the wheel (the one
    under the pointer) — anchor it on the scrollable area (unanchored = window center on
    desktop, current pointer in the browser).

    Each action needs a 'type' key to select the action model.

    Mutating: click, double_click, type_text, scroll, drag, navigate, evaluate_js, upload_file, key_press, click_element, resize, press
      - type_text with NO ref/selector types into whatever is focused — after a click on a field,
        just type; you don't need to name the field twice.
      - press (browser): HOLD the pointer on a target for `hold` seconds (<= 30), then release — the
        only way to observe a `:active` depth cue or a long-press, since a click's down+up is
        instantaneous and a JS-dispatched PointerEvent is untrusted. On a touch context
        (emulate_device phone profile) it is a real finger (Chromium only; Firefox / WebKit only
        tap, so it errors): touchstart / touchend, and at 0.5 s without moving > 10 px the
        trusted right-button `contextmenu` a phone raises there, the touch ending cancelled (no
        click) — `long_press=false` keeps the bare touch sequence. On a mouse context: mousedown,
        wait, mouseup. `move_to` [x, y] (+ `move_at` s into the hold) drags while held or cancels
        the long press; `capture` (+ `path`, `query`) takes a frame at the end of the hold, before
        the release. Desktop (native window) targets do not support it. Read a pressed effect via
        computed style (`matches(':active')` under-reports).
      - `wait` accepts a duration on ANY action ("3", "8s", "1500ms", "1m"), a load state
        ("networkidle"/"load"/"domcontentloaded"), or a CSS selector to wait for.
      - click: `button` picks which mouse button — "left" (default), "right", or "middle". A
        right-click is the ONLY way to open a context menu gated on Qt.RightButton / contextmenu;
        works on both desktop and browser targets.
      - resize (DESKTOP/nested only): set the window to an exact width+height after launch — check
        a layout at a narrower size without relaunching. Browser targets use emulate_device instead.
      - double_click: a real dblclick on browser AND desktop/nested targets — select a word, fire
        a dblclick handler (two clicks don't coalesce); takes `button` like click.
      - select_text (browser): make a real DOM text selection in an element — for a selection-gated
        control like a Lexical inline toolbar (drag dispatches drag-and-drop, not a selection).
    Observations: screenshot, wait_for, http_request, hover, annotate
      - Each screenshot step's picture comes back with this reply (`[picture N]` in its report) and your own model
        reads it, sized like the `screenshot` tool's (`return_image: false` keeps the text alone; at most 12 per
        reply; a model with no image input is told so). Add `query` only to also have the vision model read it.
    Dialogs: handle_dialog — arm how the NEXT native JS dialog (confirm/alert/prompt) is answered:
      {"type":"handle_dialog","action":"accept"|"dismiss","prompt_text":"..."} placed BEFORE the
      step that triggers it (one-shot). Unarmed dialogs are dismissed (a confirm()-gated click
      then no-ops) — every dialog is reported in the step output with its message.
    Tab control: new_tab, switch_tab, close_tab
    Media: emulate_device also forces CSS media features — `reduced_motion:"reduce"` (verify a
      site's `@media (prefers-reduced-motion)` branch live), `color_scheme:"dark"`,
      `forced_colors:"active"`; `"null"` clears one. They can be set ALONE (no viewport needed,
      no page reload) and persist across new tabs and viewport changes.
    Viewport: emulate_device — set the session to a device profile (a Playwright `device` name like
      "iPhone 13", or explicit width+height (+ device_scale_factor/is_mobile/has_touch), or
      reset=true) to verify responsive/mobile layouts at true device metrics. Run it before
      navigating; the return value of an evaluate_js step is surfaced JSON-serialised as that step's
      output (use `return <expr>` or an arrow that returns).
    Timing: sleep — a FIXED pause (max 30s). Use ONLY for genuine fixed delays (e.g. an
      animation). To wait on something concrete, do NOT sleep-and-guess: attach `wait` to the
      preceding action, or add a `wait_for` step — both block exactly until the condition holds.
    Comparison: compare — VLM comparison of snapshots from earlier steps (by 1-based index).

    Browser-only actions (navigate, evaluate_js, wait_for, upload_file, new_tab, switch_tab, close_tab, emulate_device, select_text) error when used with a desktop target.

    Any action can include 'wait' to wait after execution (networkidle, load, domcontentloaded, or a CSS selector — browser only).
    wait_for blocks until ONE condition holds — prefer it over `sleep`. Browser: a `selector`
      reaches `state`, or a `text` substring appears. Desktop (any OS): `window="<title substring>"`
      appears (state "visible") or is gone ("hidden"); `text="<words>"` is READ on screen (OCR, this
      OS's own engine) until it appears / is gone, as whole words, never counting the echo of text
      galaius typed there. What is read: `region="window"` (default: the ACTIVE window of a screen
      target), `"screen"`, or `[x,y,w,h]`. No condition = a pause of `timeout` ms.
    Any action can include 'observe' (a VLM query string) to capture a screenshot after execution and analyze it. The snapshot is stored by step index for later compare actions.

    scope: CSS selector to restrict the final capture to a page sub-tree (browser only).
    wait: after all actions, wait for a condition (browser only).
    query: when set, returns vision analysis of the final state (or, with record, of the recording).
    record: when True, capture one frame per step and have a video model read them in order — so
        it understands what each action produced (the flow), not just the end state. Works on
        browser and desktop targets, on the live session (no context reset). Cost is bounded: the
        frames are sampled to config.video_max_frames, so a short interaction keeps every step and
        a long one is evenly down-sampled.
    debug_dir: when set, dump inputs/outputs/screenshots to this directory for debugging.
    allow_self: permit driving the editor window hosting THIS session. Refused by default,
        because a command typed there (a reload, a close) can kill the agent mid-task. Prefer
        opening a separate window — a fresh one also picks up a rebuilt extension.
    """
    inv = Debug.inv()
    Debug.dump_input(inv, {"tool": "run_actions", "actions": [a.model_dump() for a in actions],
                           "query": query, "scope": scope, "wait": wait, "target": target,
                           "session": session}, vlm._resolved_config(None, "component"))
    win, mgr, err = targets._resolve_target(target, session)
    if err:
        return err
    # The blast radius of an action must never include the actor: typing into the editor hosting
    # this session can end the session issuing the command (a reload or close kills the agent
    # mid-task, nothing left to notice or repair it). Observation stays allowed — this guards
    # INPUT, not looking.
    from galaius.desktop.selfguard import refusal_for

    refusal = refusal_for(win.name if win is not None else None, actions, allow_self=allow_self)
    if refusal:
        return refusal
    # When recording, capture a frame per step and let the video model read the sequence; the
    # action run itself returns its normal step report, so the query goes to the frames, not the
    # final state, avoiding a duplicate analysis.
    frames: list[bytes] | None = [] if record else None
    dispatch_query = None if record else query
    pictures: list[Picture] = []  # what the screenshot steps captured, for the calling model to see
    if win:
        result = await _run_actions_desktop(
            win, actions, dispatch_query, invocation_id=inv, record_frames=frames, wait=wait, pictures=pictures
        )
    else:
        result = await _run_actions_browser(
            mgr, actions, dispatch_query, scope, wait, session, invocation_id=inv, record_frames=frames, pictures=pictures
        )
    if frames:
        result += await vlm._analyze_interaction_frames(frames, query)
    # a browser session may have self-recovered mid-run (#89)
    text, images = await with_pictures(_recovered(mgr, result), pictures)
    if not images:
        return text
    # The declared `{"result": …}` shape stays; Claude Code and Codex both hand the model the images beside it.
    return CallToolResult(
        content=[TextContent(type="text", text=text), *(image.to_image_content() for image in images)],
        structuredContent={"result": text},
    )


@mcp.tool(category="browser", fenced=True)
async def get_page_state(
    scope: str | None = None, tab: int | None = None, session: str = _AUTO_SESSION
) -> str:
    """Get current page URL, title, accessibility tree, focused element, visible text, and the
    page's interactive elements as a numbered `ref` list — so you can act by `ref` in run_actions
    immediately, no separate get_interactive_elements call needed. Refs come from a pure DOM scan
    (no VLM, works with any model). scope: CSS selector to restrict to a page sub-tree.
    tab: read a specific tab by index (like get_interactive_elements); unset = the active tab (#74)."""
    config.refresh()
    mgr = core._sessions.get(session)
    state = await capture._capture(mgr, scope, tab)
    elements = await capture._scan_elements(mgr, tab, scope=scope)
    refs = (
        f"Interactive elements (act by ref in run_actions):\n{format_element_list(elements)}"
        if elements
        else "Interactive elements: none detected"
    )
    return _recovered(
        mgr,
        _session_response(
            session,
            f"URL: {state.url}\n"
            f"Title: {state.title}\n"
            f"Focused: {state.focused_element}\n\n"
            f"Accessibility Tree:\n{state.accessibility_tree}\n\n"
            f"Visible Text:\n{state.visible_text}\n\n"
            f"{refs}",
        ),
    )


@mcp.tool(category="browser", fenced=True)
async def session(
    action: Literal["list", "save", "load", "close"],
    name: str = _AUTO_SESSION,
    path: str | None = None,
) -> str:
    """Manage browser sessions — one tool for the whole lifecycle.

    action:
      - "list"  — active sessions + how long each has been idle (ignores name/path).
      - "save"  — export `name`'s cookies + localStorage to `path` (path required).
      - "load"  — restore `name` from a previously saved `path` (path required).
      - "close" — close `name` and free its browser/resources.

    name: the session to act on — omit it for YOUR OWN session (the one every reply names in
        its `[session: …]` prefix); "default" is the shared one.
        A read-only run's server is its own: it lists and closes that run's sessions alone, and
        they close when the run ends.
    path: the session-state file for save/load. A relative path lands under ~/.galaius/out
        (galaius's output dir), never the server's cwd; "~" expands. The reply names the
        absolute file.
    """
    if action == "list":
        sessions = core._sessions.active()
        if not sessions:
            return "No active sessions."
        lines = []
        for s in sessions:
            idle = core._sessions.idle_seconds(s)
            mine = " (yours)" if s == name else ""  # `name` resolved to THIS caller's own session
            lines.append(
                f"  {s}{mine}" + (f" — idle {idle:.0f}s" if idle is not None else " — no browser open")
            )
        ttl = config.session_idle_ttl
        if ttl > 0:
            lines.append(f"(idle sessions auto-close after {ttl}s; set GALAIUS_SESSION_IDLE_TTL=0 to disable)")
        return "\n".join(lines)
    if action == "close":
        return core._closed_response(name, await core._sessions.close(name))
    if not path:
        return f"ERROR: action={action!r} requires `path` (the session-state file)"
    dest = core._resolve_save_path(path)  # a path it may not use is refused before any browser starts
    mgr = core._sessions.get(name)
    if action == "save":
        core._save_to_path(str(dest), json.dumps(await mgr.save_state()).encode())
        return _session_response(name, f"Session '{name}' saved to {dest}.")
    await mgr.load_state(json.loads(dest.read_text()))
    return _session_response(name, f"Session '{name}' restored from {dest}.")


@mcp.tool(category="browser")
async def download_asset(url: str, path: str, session: str = _AUTO_SESSION) -> str:
    """Download a URL to a local file. Uses the browser session's cookies for authenticated
    downloads.

    path: where to save it. A relative path lands under ~/.galaius/out (galaius's output dir),
        never the server's cwd; "~" expands. The reply names the absolute file written.
    """
    mgr = core._sessions.get(session)
    page = await mgr.get_page()
    response = await page.context.request.get(url)
    data = await response.body()
    dest = core._save_to_path(path, data)
    body = f"Downloaded {url}\n{core._saved_note(dest, data)}"
    return _recovered(mgr, _session_response(session, body))


@mcp.tool(category="browser", fenced=True)
async def get_logs(
    source: Literal["network", "console"],
    clear: bool = False,
    limit: int = DEFAULT_LIMIT,
    session: str = _AUTO_SESSION,
) -> str:
    """Return captured browser logs (last `limit` entries). source="network" → requests
    (method/status/url), source="console" → console messages + errors. clear=True flushes after reading."""
    mgr = core._sessions.get(session)
    if source == "network":
        entries = mgr.drain_network_log(clear)[-limit:]
        if not entries:
            return _session_response(session, "No network requests captured.")
        lines = []
        for e in entries:
            status = e.get("status", "pending")
            ctype = e.get("content_type", "")
            lines.append(f"{e['method']} {status} {e['url']}" + (f" ({ctype})" if ctype else ""))
        return _session_response(session, "\n".join(lines))
    entries = mgr.drain_console_log(clear)[-limit:]
    if not entries:
        return _session_response(session, "No console messages captured.")
    lines = [f"[{e['level']}] {e['text']}" for e in entries]
    return _session_response(session, "\n".join(lines))
