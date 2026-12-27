"""What Codex does besides words and commands, read as the steps every other agent program's are (`tool`, then `tool_result`): what it does on
the web (a search, a page opened, a word looked for in it) and a call to an MCP server. One reading for both ways it runs: `codex exec --json`
spells an item in snake case, its app-server in camel case.

On the web Codex says what it did only once done: its item starts with an empty query. `codex exec` prints neither the links found nor, for a
page, which act it was (`other`); its own session file holds the whole item under the same id, written as the line is printed (`KeptItems`;
0.155.1: within 3 ms, on six acts timed 2026-12-27)."""

import json
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Self

WEB_TOOLS = SEARCH, PAGE = "WebSearch", "WebFetch"
#: The camel case of the app-server and of a session file, as `codex exec` spells it.
_ACTS = {"openPage": "open_page", "findInPage": "find_in_page"}
#: How a session file marks a web item, by version (`WebSearch` until 0.154, `web.search` since 0.155).
_KEPT_MARKS = (b'"WebSearch"', b'"web.search"')
#: How recently a session file was written for an item missing there to be on its way, and how long it is then waited for.
_JUST_WRITTEN, _ON_ITS_WAY = 2.0, 0.1


def _said(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _web(address: str) -> bool:
    return address.startswith(("http://", "https://"))


@dataclass(frozen=True)
class ItemStep:
    """One item as a step: the tool as every program's record names it, what it was given, what it answered."""

    tool: str
    given: dict[str, object] = field(default_factory=dict)
    answer: str = ""
    failed: bool = False

    @classmethod
    def web(cls, item: dict) -> Self | None:
        """A web item, done. None: it says nothing of what it did. Its links are those Codex gives, each address once, and an answer that
        names none (`answer` "") is one whose links are not known: never « 0 found », which is `Links: []`."""
        action = item.get("action") if isinstance(item.get("action"), dict) else {}
        act, query = _ACTS.get(str(action.get("type")), str(action.get("type") or "other")), _said(item.get("query"))
        results = [one for one in item["results"] if isinstance(one, dict)] if isinstance(item.get("results"), list) else None
        links: dict[str, str] = {}
        for one in results or ():
            if _web(url := _said(one.get("url"))):
                links.setdefault(url, _said(one.get("title")))
        # A page that would not open answers one result with no address (« Internal Error »).
        failed, why = bool(results) and not links, _said(results[0].get("title")) if results else ""
        looked_for = query[1:-1] if len(query) > 2 and query[0] == query[-1] == "'" else ""
        if act == "other":
            act = "open_page" if _web(query) else "find_in_page" if looked_for else "search" if len(links) > 1 else "open_page" if links else act
        if act == "search":
            queries = [text for one in (action.get("queries") or ()) if (text := _said(one))] or [_said(action.get("query")) or query]
            asked = " · ".join(filter(None, queries))
            if not asked and not links:
                return None
            found = json.dumps([{"title": title, "url": url} for url, title in links.items()], ensure_ascii=False, separators=(",", ":"))
            return cls(tool=SEARCH, given={"query": asked}, failed=failed,
                       answer=why if failed else "" if results is None else f'Web search results for query: "{asked}"\n\nLinks: {found}')
        if act not in ("open_page", "find_in_page"):
            return None
        page = next((url for url in (_said(action.get("url")), query, *links) if _web(url)), "")
        pattern = (_said(action.get("pattern")) or looked_for) if act == "find_in_page" else ""
        if not page and not pattern:
            return None
        return cls(tool=PAGE, given={**({"url": page} if page else {}), **({"prompt": f"find: {pattern}"} if pattern else {})}, failed=failed,
                   answer=why if failed else "\n".join(f"{title}\n{url}".strip() for url, title in links.items()))

    @classmethod
    def server_call(cls, item: dict) -> Self:
        """A call to an MCP server, begun or done."""
        result, error = item.get("result"), item.get("error")
        blocks = result.get("content") if isinstance(result, dict) else None
        said = " ".join(text for block in (blocks if isinstance(blocks, list) else ()) if isinstance(block, dict) and (text := _said(block.get("text"))))
        if not said and isinstance(result, dict) and (whole := result.get("structured_content", result.get("structuredContent"))) is not None:
            said = json.dumps(whole, ensure_ascii=False)
        given = item.get("arguments")
        return cls(tool=f"mcp__{_said(item.get('server'))}__{_said(item.get('tool'))}", given=given if isinstance(given, dict) else {"input": given} if given else {},
                   answer=said or (_said(error.get("message")) if isinstance(error, dict) else ""), failed=item.get("status") == "failed" or bool(error))


class KeptItems:
    """The web items one Codex session file holds, by id, read as the file grows (130 MB are real): only what a step shows of each."""

    def __init__(self, path: Path) -> None:
        self.path, self._offset, self._items, self._lock = path, 0, {}, threading.Lock()

    def _read(self) -> None:
        with self.path.open("rb") as stream:
            if stream.seek(0, 2) < self._offset:   # written again from its start
                self._offset, self._items = 0, {}
            stream.seek(self._offset)
            for line in stream:
                if not line.endswith(b"\n"):
                    return   # still being written
                self._offset += len(line)
                if any(mark in line for mark in _KEPT_MARKS):
                    self._keep(line)

    def _keep(self, line: bytes) -> None:
        try:
            payload = json.loads(line).get("payload")
        except (ValueError, AttributeError):
            return
        item = payload.get("item") if isinstance(payload, dict) else None
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not (item.get("type") == "WebSearch" or item.get("kind") == "web.search"):
            return
        results = item.get("results")
        self._items[item["id"]] = {"query": item.get("query"), "action": item.get("action"), "results": [
            {"title": one.get("title"), "url": one.get("url")} for one in results if isinstance(one, dict)] if isinstance(results, list) else None}

    def item(self, item_id: str) -> dict | None:
        """The item `item_id`; one missing from a file being written now is waited for an instant: printed first, kept right after."""
        with self._lock:
            until = time.monotonic() + _ON_ITS_WAY
            while item_id not in self._items:
                try:
                    self._read()
                    recent = time.time() - self.path.stat().st_mtime < _JUST_WRITTEN
                except OSError:
                    return None
                if item_id in self._items or not recent or time.monotonic() >= until:
                    break
                time.sleep(0.01)
            return self._items.get(item_id)


@lru_cache(maxsize=16)
def _kept(path: Path) -> KeptItems:
    return KeptItems(path)


def kept_item(files: Sequence[Path], item_id: str) -> dict | None:
    """The web item `item_id` as a session's own files hold it, the newest file first; None when none does."""
    return next((item for path in reversed(files) if (item := _kept(path).item(item_id)) is not None), None)
