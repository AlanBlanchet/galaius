"""Model metadata that is CURRENT, and that says how current it is.

``data/models.json`` is a snapshot: context/prices age silently, unreadable as stale. Fetches
OpenRouter's public catalog (unauthenticated GET, no signup/key); falls back to LiteLLM's MIT
static file, already a dependency.

Not Artificial Analysis: free tier needs a per-user key, terms are "internal use only, no
redistribution" — an open-source tool can't bundle a key or ship its scores. Nothing here needs
a credential.

Invariant: **the catalog always carries its source and its age.** Stale data is fine when the
network is down; serving it AS live is the bug being fixed.
"""

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import get_args

import httpx
from galaius_core import ReasoningLevel

from galaius.catalog.published import PublishedTable
from galaius.catalog.ttl_cache import TTL_SECONDS, RefreshFailed, TTLCache, age_of, describe_age

_log = logging.getLogger(__name__)

_OPENROUTER_URL = "https://openrouter.ai/api/v1/models"
_FETCH_TIMEOUT = 6.0


@dataclass(frozen=True)
class ModelInfo:
    """What a caller actually needs to choose or price a model."""

    id: str
    name: str = ""
    context_length: int | None = None
    input_cost_per_token: float | None = None
    output_cost_per_token: float | None = None
    input_modalities: tuple[str, ...] = ()
    #: What it answers with as the list states it (`text`, `image`, `audio`); empty: the list does not say.
    output_modalities: tuple[str, ...] = ()
    #: Artificial Analysis capability score, when the registry knows one. Carried here so a
    #: picker row can show measured competence, not just name.
    intelligence_score: float | None = None
    #: When the vendor list first named it (epoch seconds, OpenRouter's `created`): what makes a release of the week
    #: "new" on a screen before any board measures it. None: the list does not say.
    created: float | None = None


@dataclass(frozen=True)
class Catalog:
    """Models plus the provenance a UI must show alongside them."""

    models: list[ModelInfo]
    source: str  # "openrouter" | "litellm" | "bundled"
    fetched_at: float

    @property
    def age_seconds(self) -> float:
        return age_of(self.fetched_at)

    @property
    def is_live(self) -> bool:
        """True only for network data within its TTL. A UI showing a price should show this
        too — else it repeats the problem this module exists to fix."""
        return self.source == "openrouter" and self.age_seconds <= TTL_SECONDS

    def describe(self) -> str:
        return f"{len(self.models)} models · {self.source} · {describe_age(self.age_seconds)}"


#: How often the vendor list is read again. A release enters it the minute it ships (owner 2026-12-21 « i shouldn't have to ask
#: you for it »): a 12 h TTL kept one out of every list for up to half a day. One unauthenticated
#: GET of ~0.5 MB, with no quota to spend, unlike the benchmark board's 100 calls a day.
CATALOG_REFRESH_SECONDS = 10 * 60
#: Beside the agent registry, fixed path — CLI and extension both read it, must not move with
#: ``GALAIUS_DEBUG_DIR``. Its TTL stays what a panel may call live; `CATALOG_REFRESH_SECONDS` is how soon it is read again.
CACHE = TTLCache("model_catalog.json", TTL_SECONDS, refresh_seconds=CATALOG_REFRESH_SECONDS)
#: The live list's vendor prefix (`anthropic/claude-…`, `google/gemini-…`) → the provider galaius and its programs call it
#: by. A listed model of one of these enters the registry with no score yet (`Model.load_registry`); another vendor's only
#: once the board measures it, as no program here runs it by its own name.
VENDOR_PROVIDERS: dict[str, str] = {"anthropic": "anthropic", "openai": "openai", "google": "gemini", "mistralai": "mistral"}


def cache_path() -> Path:
    return CACHE.path


def _num(value) -> float | None:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _from_openrouter(payload: dict) -> list[ModelInfo]:
    out: list[ModelInfo] = []
    for raw in payload.get("data") or []:
        if not isinstance(raw, dict) or not raw.get("id"):
            continue  # a malformed entry must not lose the rest of the catalog
        pricing = raw.get("pricing") or {}
        arch = raw.get("architecture") or {}
        out.append(ModelInfo(
            id=str(raw["id"]),
            name=str(raw.get("name") or raw["id"]),
            context_length=raw.get("context_length") if isinstance(raw.get("context_length"), int) else None,
            input_cost_per_token=_num(pricing.get("prompt")),
            output_cost_per_token=_num(pricing.get("completion")),
            input_modalities=tuple(arch.get("input_modalities") or ()),
            output_modalities=tuple(arch.get("output_modalities") or ()),
            created=_num(raw.get("created")),
        ))
    return out


def _from_litellm() -> list[ModelInfo]:
    """LiteLLM ships the same facts as a static MIT map, already a dependency — offline path
    needs no vendored copy of our own."""
    try:
        import litellm

        data = getattr(litellm, "model_cost", None) or {}
    except Exception:
        return []
    out: list[ModelInfo] = []
    for model_id, raw in data.items():
        if not isinstance(raw, dict):
            continue
        modalities = ["text"]
        if raw.get("supports_vision"):
            modalities.append("image")
        if raw.get("supports_audio_input"):
            modalities.append("audio")
        out.append(ModelInfo(
            id=str(model_id),
            name=str(model_id),
            context_length=raw.get("max_input_tokens") if isinstance(raw.get("max_input_tokens"), int) else None,
            input_cost_per_token=_num(raw.get("input_cost_per_token")),
            output_cost_per_token=_num(raw.get("output_cost_per_token")),
            input_modalities=tuple(modalities),
        ))
    return out


#: Everything a RESELLER or release process appends, any order — applied to a fixpoint by
#: `bare_model_name` so stacking them in any sequence still collapses to one name.
_SUFFIXES = (
    r"@.*$",                                  # revision pin: @default, @20251001
    r"[-@:]?20\d{6}$",                        # release date: -20250929
    r"[-@:]?20\d{2}-\d{2}-\d{2}$",            # ...spelled with dashes
    r":[a-z0-9][a-z0-9._-]*$",                # hosting tag: :cloud :free :0
    r"-v\d+$",                                # Bedrock-style revision: -v1
    r"-(?:0[1-9]|1[0-2])\d{2}$",               # trailing MMDD revision: -0309
    r"-0\d{2}$",                              # Google-style revision: -002
    r"-(?:latest|preview|exp)$",              # pointer / maturity suffix
)


#: Mistral's API names a release by its month (or `-latest`), the boards by its version: the version each id is
#: (docs.mistral.ai/models, read 2026-12-21). Without it `mistral-large-2512` (Large 3) took Large 2411's score.
VERSION_OF = {
    "mistral-large-4-0": "mistral-large-4",
    "mistral-large-2512": "mistral-large-3",
    "mistral-medium-latest": "mistral-medium-3-5",
    "mistral-small-latest": "mistral-small-4",
    "mistral-small-2603": "mistral-small-4",
}


def bare_model_name(model_id: str) -> str:
    """The model's own name, without whoever resells it. `azure/gpt-5.5`,
    `us.anthropic.claude-opus-4-7`, `vertex_ai/claude-opus-4-7@default` and
    `openrouter/anthropic/claude-opus-4.7` are one model wearing four resellers' clothes; a
    version written `4.7` or `4-7` is the same version."""
    if model_id.startswith("ft:"):
        # A fine-tune IS its own model: stripping its `:`-separated parts left every one as
        # "ft", collapsing unrelated fine-tunes onto one row.
        return model_id.lower().replace(".", "-")
    name = model_id.rsplit("/", 1)[-1].lower()
    if name in VERSION_OF:
        return VERSION_OF[name]
    return _bare(name)


@lru_cache(maxsize=8192)
def _bare(name: str) -> str:
    """`name` without what a reseller, a date or a maturity label adds to it (`bare_model_name`)."""
    name = re.sub(r"\s*\[[^\]]*\]\s*$", "", name)             # context variant: [1m]
    name = re.sub(r"^[a-z]{2,6}\.(?=[a-z])", "", name)          # region: us. eu. apac. global.
    vendorless = re.sub(r"^[a-z0-9_-]+\.(?=[a-z])", "", name)   # vendor: anthropic. meta.
    # ...unless what's left is a bare version — that prefix WAS the name (`deepseek.v3.2` is
    # not `v3.2`; `mistral.v3.2` would collide with it).
    if not re.match(r"^v?\d", vendorless):
        name = vendorless
    # Maturity label sits mid-id as often as it ends one (`grok-4.20-beta-0309-reasoning`); what
    # genuinely names a different model — `reasoning`, `non-reasoning`, `multi-agent`, `image` —
    # is never touched.
    name = re.sub(r"-(?:beta|preview|exp|rc)(?=-|$)", "", name)
    # Mid-id MMDD revision (`grok-4.20-0309-reasoning`), month-checked so a plain four-digit run
    # (`qwen-3-4096-instruct`) keeps its meaning.
    name = re.sub(r"-(?:0[1-9]|1[0-2])\d{2}(?=-[a-z])", "", name)
    # Every SUFFIX rule in one fixpoint, so ORDER can't matter. Used to run once each in fixed
    # sequence — a date behind a hosting tag (`...-20250929-v1:0`) was never reached: 74 real
    # litellm ids kept their date, invisible to every score lookup.
    while True:
        shorter = name
        for pattern in _SUFFIXES:
            shorter = re.sub(pattern, "", shorter)
        if shorter == name or not shorter:
            break
        name = shorter
    return name.replace(".", "-")


def leaderboard_path() -> Path | None:
    """Where the live Artificial Analysis fetch lands. VS Code panel's Benchmarks tab reads
    this exact file; so must anything printing an `aa.` number, or the two disagree in public.

    `BENCHMARK_SCORES` overrides it; EMPTY means "no board" — registry loads at import time, so
    a dev box's real fetch would otherwise give tests different scores than CI. Not
    `GALAIUS_`-prefixed, same reason as `OLLAMA_DISCOVERY`: a config refresh drops every
    `GALAIUS_*` the config file doesn't define.
    """
    override = os.environ.get("BENCHMARK_SCORES")
    if override is not None:
        return Path(override) if override else None
    return Path.home() / ".galaius" / "out" / "benchmark_scores.json"


def _leaderboard_key(name: str) -> str:
    """A board row's display name reduced to the model it names. The board dresses each model
    in its effort level — `GPT-5.5 (xhigh)`, `Claude Fable 5.1 (Adaptive Reasoning, Max
    Effort)` — a setting, not a different model, so the parenthetical goes.

    A SLUG, not the final key: `live_scores` then runs `bare_model_name` over this, which puts
    a board NAME and a catalog ID in one space. Naming a function that no longer exists
    (`_bare_model_name`) hid that second step; the join drifted apart over a maturity word
    until "Gemini 3.1 Pro Preview" and `gemini/gemini-3.1-pro-preview` stopped meeting."""
    stem = re.sub(r"\s*\(.*$", "", name).strip().lower()
    return re.sub(r"[\s.]+", "-", stem)


#: What litellm charges for models the BOARD ranks. Third file beside prices/scores, same TTL,
#: same reason — also keeps a ~2.5s litellm import off every CLI command's path
#: (`galaius.models` loads on all of them).
RANKED_CACHE = TTLCache("ranked_models.json")
#: How long an EMPTY answer stands. Short on purpose — empty means a source was missing, not
#: nothing to find; a day of silence made the old cache version dangerous.
_EMPTY_RETRY_SECONDS = 15 * 60
#: litellm's `mode` for the models an agent can actually be pointed at.
_CONVERSATIONAL = {"chat", "responses"}


def ranked_extras() -> dict[str, dict]:
    """litellm's price row for every model the live board ranks, keyed by canonical id.

    The catalog a criterion chooses from is a bundled snapshot; the board it's measured against
    is live. Gap isn't cosmetic — snapshot covered 86 of the board's 450 models, so a criterion
    evaluated a fifth of the field and answered with last year's best.

    Nothing invented: litellm already ships these prices, and a ranked model it can't price is
    simply absent, never entering a cheapest-first ordering as though free. Never raises — no
    litellm, no board, or a broken cache all read as "nothing extra": the bundled snapshot alone.
    """
    cached = RANKED_CACHE.read()
    if cached is not None:
        stored = cached.get("models") or {}
        fresh = RANKED_CACHE.is_fresh(cached)
        # An EMPTY answer is never cached for a day. Writing one meant a cold start with no
        # board yet, or a failed litellm import, silently pinned every criterion to the
        # 86-model snapshot until tomorrow — the exact failure this mechanism removes. Empty
        # retries within the hour instead.
        if stored and fresh:
            return stored
        if not stored and age_of(float(cached.get("fetched_at") or 0)) <= _EMPTY_RETRY_SECONDS:
            return {}
    scores = live_scores()
    if not scores:
        _log.info("no benchmark board on disk: model criteria see only the bundled snapshot")
        RANKED_CACHE.write({"fetched_at": time.time(), "models": {}})
        return {}
    try:
        import litellm  # lazy on purpose: see the cache note above

        cost = dict(getattr(litellm, "model_cost", None) or {})
    except Exception:
        _log.warning("litellm is unavailable: the board's models cannot be priced, so a criterion "
                     "chooses from the bundled snapshot only")
        cost = {}
    rows: dict[str, dict] = {}
    for model_id, row in cost.items():
        if not isinstance(row, dict):
            continue
        # A model that can't hold a conversation isn't a candidate for an agent, however well
        # the board scores it: embeddings, image generators and rerankers were all eligible.
        if row.get("mode") not in _CONVERSATIONAL:
            continue
        key = bare_model_name(model_id)
        if key not in scores:
            continue
        # Canonical spelling is the one nobody had to qualify: `claude-opus-5` not
        # `au.anthropic.claude-opus-5` — also the vendor's own base price.
        rank = (model_id.count("/") + model_id.count("."), len(model_id))
        keep = rows.get(key)
        if keep is None or rank < (keep["id"].count("/") + keep["id"].count("."), len(keep["id"])):
            rows[key] = dict(row) | {"id": model_id}
    priced = {row["id"]: {k: v for k, v in row.items() if k != "id"} for row in rows.values()}
    RANKED_CACHE.write({"fetched_at": time.time(), "models": priced})
    return priced


#: Last board read, keyed by file's path/size/mtime. `live_scores` is now asked once per
#: CANDIDATE by percentile criteria, so a re-read per model turned one `explain()` into 19
#: SECONDS. Keyed by file identity so an edited board is picked up next call, not cached for a run.
_BOARD_MEMO: dict[tuple[str, int, float], dict[tuple[str, str], float]] = {}

#: The efforts a model is measured and run at, lowest first (core `ReasoningLevel`'s own order).
EFFORTS: tuple[str, ...] = get_args(ReasoningLevel)


#: The published table of Artificial Analysis's model pages (`galaius/data/published_scores.json`): every effort a model
#: was measured at, each row naming its page and the day it was read.
INTELLIGENCE_PAGES = "intelligence_index"


def _effort(name: str) -> str:
    """The effort a board row names in its parenthetical (`Claude Fable 5.2 (Medium, Default Fallback)` → `medium`); ""
    when it names none."""
    found = re.search(r"\(([^,)]*)", name)
    return found.group(1).strip().lower() if found else ""


def _measured(path: Path | None = None) -> dict[tuple[str, str], float]:
    """Every (model, effort) Artificial Analysis measured, as `live_scores` describes; a row naming no effort is keyed ""."""
    global _BOARD_MEMO
    board = path or leaderboard_path()
    if board is None:
        return {}
    try:
        stat = board.stat()
    except OSError:
        return {}
    key = (str(board), stat.st_size, stat.st_mtime)
    if (memo := _BOARD_MEMO.get(key)) is not None:
        return memo
    try:
        raw = json.loads(board.read_text())
    except (OSError, ValueError):
        # There, and unreadable: the same board as last read stands until it is written again (no board read yet: none).
        last = next((memo for (path, _size, _mtime), memo in _BOARD_MEMO.items() if path == str(board)), None)
        if last is None:
            return {}
        _log.warning("%s is there and cannot be read: the board last read stands until it is written again", board)
        _BOARD_MEMO = {key: last}
        return last
    measured: dict[tuple[str, str], float] = {}
    for row in raw.get("scores") or []:
        name, value = row.get("name"), row.get("intelligence")
        if not isinstance(name, str) or not name.strip() or not isinstance(value, (int, float)):
            continue
        # ONE normalizer on BOTH sides of the join. `_leaderboard_key` turns a display name
        # into a slug; `bare_model_name` puts that slug in the same space as a model id, what
        # every caller looks up with. Keying by slug alone meant the two never met over a
        # maturity word — "Gemini 3.1 Pro Preview" indexed as `gemini-3-1-pro-preview`, sought
        # as `gemini-3-1-pro` — so that model kept the SNAPSHOT's stale 57.2 while the live
        # board said 30.4, and a top-of-board criterion chose it on a number no board has
        # printed since.
        row_key = bare_model_name(_leaderboard_key(name))
        if row_key:
            measured[(row_key, _effort(name))] = max(float(value), measured.get((row_key, _effort(name)), float("-inf")))
    listed = {row_key for row_key, _effort_name in measured}
    if listed and (pages := PublishedTable.load(INTELLIGENCE_PAGES)) is not None:
        for entry in pages.entries:
            row_key = bare_model_name(entry.model_id or _leaderboard_key(entry.model_name))
            if row_key in listed and entry.status == "eligible":
                measured.setdefault((row_key, (entry.effort or "").lower()), entry.score)
    # One entry: a changed board gets a new key, old one not worth keeping. Bound whole: a thread reading meanwhile finds
    # the last board or this one, never none.
    _BOARD_MEMO = {key: measured}
    return measured


def live_scores(path: Path | None = None) -> dict[str, float]:
    """What Artificial Analysis measures, keyed by model name, best effort per model.

    Scores baked into this package are a snapshot that ages the day it ships, and the panel
    already fetches the real board: ranking on the snapshot while calling the number
    `aa.intelligence` put two tabs of one window in open disagreement about which model leads.
    Missing/unreadable board reads as "nothing live", never "nothing scores".

    The board as fetched may list a model at some efforts only (2026-11-16: Fable 5.2 at Medium alone, 56.4, while its
    page reads 65 at Max): the model pages' table (`INTELLIGENCE_PAGES`) fills the efforts it lacks for a model the board
    lists, a board row for the same model and effort winning over the page's rounded number. The board stays the
    population: a page adds no model, and without a board nothing is read ("no board here" keeps its meaning).
    """
    return _best(_measured(path), "")


def live_scores_at(effort: str, path: Path | None = None) -> dict[str, float]:
    """`live_scores` at ONE effort (`EFFORTS`): what each model was measured at when it thinks no harder than `effort` — its
    best row at that effort or below, and its rows that name no effort (a model with no such setting). A model measured only
    above `effort` reads its lowest row: the nearest number there is. An effort that is none of `EFFORTS`: the best effort,
    as `live_scores`.

    A run thinks at one effort, and a model's best number is the one of its highest (2026-12-22: at Max, Sonnet 5.6 59 against
    Fable 5.2 65 put Sonnet first by one point of value; at High, the effort his conversations run at, 54 against 62)."""
    return _best(_measured(path), effort if effort in EFFORTS else "")


#: Per effort asked ("": the best), the board it was read off (`_measured`, one value per state of it) and what it says: a ranking asks per model.
_BEST: dict[str, tuple[dict[tuple[str, str], float], dict[str, float]]] = {}


def _best(measured: dict[tuple[str, str], float], effort: str) -> dict[str, float]:
    """One number per model off `measured`, as `live_scores_at` describes ("": as `live_scores`). Shared by its readers: never mutate it."""
    if (held := _BEST.get(effort)) is None or held[0] is not measured:
        held = _BEST[effort] = measured, _read_best(measured, effort)
    return held[1]


def _read_best(measured: dict[tuple[str, str], float], effort: str) -> dict[str, float]:
    if not effort:
        best: dict[str, float] = {}
        for (row_key, _effort_name), value in measured.items():
            best[row_key] = max(value, best.get(row_key, float("-inf")))
        return best
    reach = set(EFFORTS[: EFFORTS.index(effort) + 1])
    within: dict[str, float] = {}
    above: dict[str, float] = {}
    for (row_key, measured_at), value in measured.items():
        if measured_at in reach or measured_at not in EFFORTS:
            within[row_key] = max(value, within.get(row_key, float("-inf")))
        else:
            above[row_key] = min(value, above.get(row_key, float("inf")))
    return above | within


#: The rows `context_window_of` last read, and what they state (`_windows`): a turn waiting in line asks it of every candidate at each look.
_windows_held: tuple[list[ModelInfo], dict[str, int], dict[str, int]] | None = None


def context_window_of(model_id: str) -> int | None:
    """The context window the catalog states for `model_id` (the registry's spelling, `provider/id` or bare): the row that
    carries that exact id, else the first row of the same model under another reseller's spelling (`bare_model_name`) that
    states one. None when the catalog does not know the model or states no window for it: a missing fact, never an error."""
    global _windows_held
    models = load_catalog().models
    held = _windows_held
    if held is None or held[0] is not models:
        held = _windows_held = models, *_windows(models)
    _, exact, bare = held
    return exact.get(model_id) or bare.get(bare_model_name(model_id))


def reads_images(model_id: str) -> bool | None:
    """Whether the cached provider catalog says `model_id` takes image input: True when a row of that model (under any
    reseller's spelling, `bare_model_name`) states it, False when every row that states its inputs leaves it out. None:
    no such row, or the cached copy is not the provider's own list (LiteLLM's map states images only where flagged).
    Read from the cache at any age and never fetched here: a screenshot waits on no network for it."""
    raw = CACHE.read() or {}
    if raw.get("source") != "openrouter":
        return None
    bare = bare_model_name(model_id)
    stated = [row["input_modalities"] for row in raw.get("models") or []
              if isinstance(row, dict) and row.get("input_modalities") and bare_model_name(str(row.get("id", ""))) == bare]
    return any("image" in inputs for inputs in stated) if stated else None


def _windows(models: list[ModelInfo]) -> tuple[dict[str, int], dict[str, int]]:
    """The window each row states: by its exact id, and by its model's own name (its first row stating one)."""
    exact: dict[str, int] = {}
    bare: dict[str, int] = {}
    for info in models:
        if info.context_length:
            exact.setdefault(info.id, info.context_length)
            bare.setdefault(bare_model_name(info.id), info.context_length)
    return exact, bare


def _with_scores(models: list[ModelInfo]) -> list[ModelInfo]:
    """Same models, each carrying its capability score from the model registry (None if
    nobody measured it). Registry is the one place a score lives; catalog only ferries it."""
    by_id = _scores()
    return [replace(m, intelligence_score=by_id.get(m.id)) for m in models]


def _scores() -> dict[str, float | None]:
    from galaius.models.registry import Model

    return {m.id: m.intelligence_score for m in Model.catalog()}


def _stored(raw: dict | None) -> Catalog | None:
    """The cached list as its file states it, its models without a score."""
    if raw is None:
        return None
    try:
        models = [ModelInfo(
            id=m["id"], name=m.get("name", ""),
            context_length=m.get("context_length"),
            input_cost_per_token=m.get("input_cost_per_token"),
            output_cost_per_token=m.get("output_cost_per_token"),
            input_modalities=tuple(m.get("input_modalities") or ()),
            output_modalities=tuple(m.get("output_modalities") or ()),
            created=m.get("created"),
        ) for m in raw["models"]]
    except Exception:
        return None  # a truncated or hand-edited cache is not worth a crash
    if not models:
        return None
    return Catalog(models=models, source=raw.get("source", "openrouter"), fetched_at=float(raw.get("fetched_at", 0)))


#: The list last read, the scores it was given, and the two together.
_scored: tuple[Catalog, dict[str, float | None], Catalog] | None = None


def _read_cache() -> Catalog | None:
    """The cached list, scored; the same value until its file or a score moves (never mutate it)."""
    global _scored
    stored = CACHE.derived(_stored)[1]
    if stored is None:
        return None
    # Scored on READ too: cache written before registry knew a score still shows it.
    scores, held = _scores(), _scored
    if held is None or held[0] is not stored or held[1] != scores:
        held = _scored = stored, scores, replace(stored, models=[replace(m, intelligence_score=scores.get(m.id)) for m in stored.models])
    return held[2]


def _write_cache(catalog: Catalog) -> None:
    CACHE.write({
        "source": catalog.source,
        "fetched_at": catalog.fetched_at,
        "models": [vars(m) | {"input_modalities": list(m.input_modalities), "output_modalities": list(m.output_modalities)}
                   for m in catalog.models],
    })


def load_catalog(*, refresh: bool = False) -> Catalog:
    """The freshest catalog available, never raising.

    Order: cache read inside `CATALOG_REFRESH_SECONDS`, then live fetch, then the older cache (still
    live inside its TTL, else not), then LiteLLM's static map (not live), so a caller can say so
    rather than presenting aged numbers as current.

    ``refresh`` skips the TTL and re-fetches — what the periodic refresher passes, so a
    long-lived server doesn't keep serving what it read at startup — and raises
    :class:`RefreshFailed` instead of quietly returning the old copy. (Used to be
    ``@lru_cache``d, making any refresher a silent no-op after its first call.)
    """
    cached = _read_cache()
    if not refresh and cached is not None and cached.age_seconds <= CACHE.refresh_every:
        return cached
    try:
        fresh = CACHE.refetch("OpenRouter", _fetch, asked=refresh)
    except RefreshFailed:
        if refresh:
            raise  # an asked-for refresh that did not happen is said, never passed off as done
        if cached is not None:
            return cached  # stale beats nothing; `is_live` already says it's stale
        return Catalog(models=_with_scores(_from_litellm()), source="litellm", fetched_at=0.0)
    _write_cache(fresh)
    return fresh


def _fetch() -> Catalog:
    response = httpx.get(_OPENROUTER_URL, timeout=_FETCH_TIMEOUT)
    response.raise_for_status()
    models = _from_openrouter(response.json())
    if not models:
        raise RefreshFailed("OpenRouter returned nothing usable")
    return Catalog(models=_with_scores(models), source="openrouter", fetched_at=time.time())
