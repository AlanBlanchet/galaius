import functools
import glob
import json
import re
from datetime import datetime
from pathlib import Path
from collections.abc import Sequence
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ByteSize, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode
from galaius.account.caller import Caller
from galaius_core.tools.settings import VLM_MIN_DIM_DEFAULT, VLM_MAX_DIM_DEFAULT

from galaius.agents.providers import MEDIA_PROVIDERS
from galaius.config.place_rules import PLACE_RULES
from galaius.models.breaker import CircuitBreaker
from galaius.models.spec import ModelRole
from galaius.lazy import deferred

if TYPE_CHECKING:
    from galaius.catalog.criteria import Criteria
    from galaius.models.registry import Model

#: Loaded at its first use: the criteria and the model registry they rank stay out of every CLI start.
criteria = deferred("galaius.catalog.criteria")

DEFAULT_LIMIT = 50
LOG_MAXLEN = 1000


def _safe_dir_name(name: str) -> str:
    """Filesystem-safe directory name; chars outside [A-Za-z0-9._-] become '_'."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_-. ") or "default"


def _session_custom_title(session_id: str, home: str) -> str | None:
    """User-set title of a Claude Code session, from its transcript under
    ``~/.claude/projects`` (same store ``client_errors.py`` reads). Session id is unique
    so glob finds the file regardless of slug. Only ``custom-title`` lines are parsed (cheap
    pre-filter); LAST one wins (renames)."""
    matches = glob.glob(str(Path(home) / ".claude" / "projects" / "*" / f"{session_id}.jsonl"))
    if not matches:
        return None
    custom = None
    try:
        with open(matches[0], encoding="utf-8") as f:
            for line in f:
                if '"custom-title"' in line:
                    try:
                        custom = json.loads(line).get("customTitle") or custom
                    except ValueError:
                        pass
    except OSError:
        return None
    return custom


@functools.lru_cache(maxsize=16)
def _resolve_session_name(session_id: str, project_dir: str, cwd: str, home: str) -> str:
    """Calling session's log-folder name: custom-title, else project/cwd basename, else
    'default'. Pure function of inputs (lru_cache safe). Cached — title lookup re-reads a
    large transcript."""
    title = _session_custom_title(session_id, home) if session_id else None
    base = Path(project_dir or cwd).name if (project_dir or cwd) else ""
    return _safe_dir_name(title or base or "default")


def caller_session_name() -> str:
    """Claude Code session name driving galaius, for per-session logs: custom-title
    (e.g. 'Kite') if resolvable, else CLAUDE_PROJECT_DIR / cwd basename, else 'default'.
    Title wins over basename — it's what the user set and sees."""
    caller = Caller.current()
    return _resolve_session_name(
        caller.environment.get("CLAUDE_CODE_SESSION_ID", ""),
        caller.environment.get("CLAUDE_PROJECT_DIR", ""),
        str(caller.cwd),
        str(Path.home()),
    )

# Quality tiers for review_ui/verify_ui quality=. Agent picks by STAKES not model name: low =
# quick glance, critical = final pre-ship sign-off. Maps to a model (sovereign for low/medium,
# best-available frontier for high/critical) + extra rigor.
QUALITY_TIERS = ("low", "medium", "high", "critical")

# Every role galaius resolves a model for gets its OWN requirement, per
# ``galaius_core.tools.settings.PortableToolSettingsValues``. An unset field falls back to the
# bare capability that made the role usable at all — never a literal model id (a criterion
# replaces the pin, it does not hide behind one). "Sovereign" names the cheap/self-hostable tier
# (review_ui/verify_ui low/medium) rather than a specific vendor; cheapest-clearing is the whole
# point, so the default criterion carries no price bar of its own — a person who wants one writes
# ``cap.vlm and price.in < 1`` themselves.
#
# ``video`` defaults to the loosest bar, ``cap.vlm``, not ``cap.video``: galaius frame-samples a
# recording for any VLM, native video is a nicer path (fewer round trips) but never a hard
# requirement — defaulting to ``cap.video`` would leave an OpenAI-only user with no video model
# at all. A person who wants native video specifically writes ``video.criteria = "cap.video"``.
_ROLE_DEFAULT_CRITERIA: dict[ModelRole, str] = {
    "image": "cap.vlm",
    "component": "cap.gui_grounding",
    "video": "cap.vlm",
    "audio": "cap.audio",
}
_CLAUDE_MEDIA_DEFAULT_CRITERIA = "cap.vlm"
_TIER_SOVEREIGN_DEFAULT_CRITERIA = "cap.vlm"


class CriticCap(BaseModel):
    """The roles that judge another run's work and how many rounds one of them may take on one slice: the branch its maker
    works on, whoever makes it; where no branch is known, the maker and the runs it handed off to. A critic loop past three
    rounds finds nothing new and spends the subscription (274 visual-critic runs in 71 subjects reviewed again and again
    over a week). A round older than `kept_days` no longer counts: work reviewed again weeks later is new work."""

    model_config = ConfigDict(frozen=True)

    roles: frozenset[str] = frozenset({"visual-critic", "ux-critic", "product-critic", "code-reviewer", "generalizer", "tester",
                                       "audio-critic", "perf-critic", "pii-critic", "threat-modeler"})
    rounds: int = Field(default=3, ge=1)
    #: Rounds whose run ended with no verdict (killed, timed out, BLOCKED): counted apart, never in `rounds`, and refused
    #: past this many, so a venue that keeps dying does not start critics for ever.
    unjudged: int = Field(default=3, ge=1)
    kept_days: float = Field(default=14.0, gt=0)


class Repeats(BaseModel):
    """When a message raises again an ask made earlier: it refers back to it (one of `cues`, case-insensitive: shared
    words alone are a follow-up on the same subject) and shares at least `shared` content words (`letters` letters or more)
    with one earlier message of the person in the conversation, those making at least `share` of the shorter one's; a
    word in more than `common` of his messages there (a name of the project, a greeting) counts for none."""

    model_config = ConfigDict(frozen=True)

    shared: int = Field(default=2, ge=1)
    share: float = Field(default=0.6, gt=0, le=1)
    letters: int = Field(default=4, ge=1)
    common: float = Field(default=0.5, gt=0, le=1)
    cues: tuple[str, ...] = ("asked", "said", "told", "again", "still", "yesterday", "already",
                             "demandé", "dit", "déjà", "encore", "toujours", "hier")

    #: Words every message holds (4+ letters, so `letters` keeps them): sharing « have still » or « good what » with an earlier message is no ask raised again.
    ignored: frozenset[str] = frozenset({
        "have", "still", "what", "good", "this", "that", "with", "also", "please", "could", "would", "should", "there", "their", "about", "these", "those", "which",
        "where", "when", "they", "been", "from", "your", "just", "really", "very", "does", "into", "more", "some", "than", "then", "them", "only", "even", "like",
        "everything", "always", "before", "otherwise", "something", "anything", "want", "need", "make", "know", "think", "much", "many", "will", "were", "here", "thing", "things", "normal", "again", "avec", "pour", "dans", "mais", "plus",
        "tout", "tous", "cette", "comme", "faire", "peut", "veux", "dont", "sont", "être", "aussi", "alors"})

    def words(self, text: str) -> frozenset[str]:
        return frozenset(word for word in (found.lower() for found in re.findall(rf"[^\W\d_]{{{self.letters},}}", text)) if word not in self.ignored)

    def matched(self, text: str, earlier: Sequence[str]) -> str | None:
        """The words `text` shares with the earlier message it raises again, quoted; None when it raises none."""
        if not re.search(rf"\b({'|'.join(map(re.escape, self.cues))})\b", text, re.I):
            return None
        said = [self.words(other) for other in earlier]
        frequent = {word for word in set().union(*said) if sum(word in other for other in said) > self.common * len(said)} if len(said) >= 4 else set()
        mine = self.words(text) - frequent
        for other in said:
            shared = mine & (other - frequent)
            if len(shared) >= self.shared and len(shared) >= self.share * min(len(mine), len(other - frequent)):
                return "raised again: « " + " ".join(sorted(shared)) + " »"
        return None


#: What the voice input adds to a message (`Dictated by voice: words may be misheard…`): his words are not in it, and its words (« asked », « said », « infer »)
#: made every dictated message read as an ask raised again.
_DICTATED = re.compile(r"Dict(?:ated by voice|é (?:par|à) la voix)[^\n]*", re.I)
#: A line he pasted rather than wrote: a trace, a log line with its time, a diff, a shell prompt, JSON. « terrible state » in an exception is no complaint of his.
_PASTED = re.compile(r"^(?:[ ]{4,}|\t|[ \t]*>).*$|^[ \t]*(?:Traceback \(|File \".*\", line \d+|at [\w.$<>]+ \(|[\w.]*(?:Error|Exception|Warning)\b.*:|\d{4}-\d\d-\d\d[ T]\d\d:\d\d|\[?\d\d:\d\d:\d\d|[+-]{3} |@@ |\$ |>>> |\{\"|[\w.-]+@[\w.-]+:[~/]).*$", re.M)


#: A unified diff's own markers: once one is in the message, its `+` / `-` body lines are pasted too (a bullet list of his has no such marker).
_DIFF = re.compile(r"^(?:diff --git |@@ |\+\+\+ |--- )", re.M)
_DIFF_BODY = re.compile(r"^[+-](?![+-]).*$", re.M)


def own_words(text: str) -> str:
    """`text` without code, what dictation appended and the lines he pasted (traces, logs, indented blocks, quotes, a diff): what he wrote."""
    prose = _DICTATED.sub(" ", re.sub(r"```.*?```|`[^`\n]*`", " ", text, flags=re.S))
    if _DIFF.search(prose):
        prose = _DIFF_BODY.sub(" ", prose)
    return _PASTED.sub(" ", prose)


class MessageSignal(BaseModel):
    """What in the person's message calls for a review (`TurnReview.signal`): any of `patterns` (regular expressions,
    case-insensitive), at least `exclamations` « ! » in his own words (never inside code, nor `!=` or `![`), or an ask
    raised again (`repeats`); None: not looked for."""

    model_config = ConfigDict(frozen=True)

    patterns: tuple[str, ...] = ()
    exclamations: int | None = Field(default=None, ge=1)
    repeats: Repeats | None = None

    @field_validator("patterns")
    @classmethod
    def _compiles(cls, patterns: tuple[str, ...]) -> tuple[str, ...]:
        for pattern in patterns:
            re.compile(pattern)
        return patterns

    def matched(self, text: str, earlier: Sequence[str] = ()) -> str | None:
        """What in `text` calls for the review, quoted (the brief names it), `earlier` being what the person said before
        in the conversation; None when nothing does."""
        prose = own_words(text)
        earlier = [own_words(other) for other in earlier]
        for pattern in self.patterns:
            if (found := re.search(pattern, prose, re.I)) is not None:
                return f"« {found.group(0)} »"
        if self.exclamations is not None and (count := len(re.findall(r"!(?![=\[])", prose))) >= self.exclamations:
            return f"{count} « ! »"
        return self.repeats.matched(prose, earlier) if self.repeats is not None else None


class TurnReview(BaseModel):
    """One review the runtime asks of a coordinator's answer to the person (`galaius.agents.turns.reviews`): an instance
    of `role` in its conversation, asked `ask` (`{signal}`: what in his message called for it), after every answer, or
    only after one to a message `signal` matches."""

    model_config = ConfigDict(frozen=True)

    role: str
    ask: str
    signal: MessageSignal | None = None


#: What in his message reads as frustration (owner 2026-10-21: « why are you putting these shit limits everywhere ? »):
#: an ask raised again (`Repeats`, the same in every language), several « ! », and the clear cases in the two languages
#: he writes.
FRUSTRATION = MessageSignal(exclamations=2, repeats=Repeats(), patterns=(
    r"\bwhy (are|is) (you|it)\b|\bwhy (aren'?t|isn'?t|don'?t|doesn'?t|didn'?t|won'?t|can'?t) (you|it)\b",
    r"\bstill (broken|failing|wrong|not working|doesn'?t work)\b|\btoujours pas\b|\bça (ne )?marche (toujours|encore) pas\b",
    r"\b(wtf|bullshit|shit|shitty|merde|putain|bordel|connard\w*|fuck\w*|f\*+k\w*|damn|crap)\b",
    # What he writes when it is not a clear case (2026-11-24: « big problem UX wise », « No further errors would be tolerated », « Fuck you, it should always be
    # working », « I'm fed up » read as none): exasperation, fatigue, fear, a problem named big, a demand that it never happens again, a slow feel.
    r"\bjesus( christ)?\b|\bwhat the (hell|heck)\b|\bfreaking\b|\bfed up\b|\b(sick|tired) of\b|\bi (really )?hate (it|this|that|when|how|the way|having|seeing|to|being|everything)\b|\bannoy\w+|\bfrustrating\b|\bi['’]?m (so |really |very )?frustrated\b|\b(so|very|really|too) frustrated\b|\bunacceptable\b|\b(is|are|so|too|really|that['’]?s|it['’]?s|you['’]?re) (terrible|awful|stupid|ridiculous|pathetic)\b",
    r"\bj['’]en ai (marre|assez)\b|\bras[- ]le[- ]bol\b|\bça (me )?saoule\b|\binadmissible\b|\bn['’]importe quoi\b|\bpas normal\b|\bc['’]est (nul|pourri)\b",
    r"\b(should|must) never (be able to|happen|have happened)\b|\bnever again\b|\b(no further|no more) (errors?|bugs?|issues?|failures?|crash\w*)\b|\bnot be tolerated\b|\bwould be tolerated\b|\bshould always be working\b",
    r"\bi['’]?m (so |really |very )?(scared|worried|afraid|sad|angry|upset|disappointed)\b",
    r"\b(big|huge|major|serious|critical)\s+(problem|issue|bug|mess)s?(?! (for|with|in|of|on) the)\b|\bi(['’]| a)m having (a )?(problem|issue)\b",
    r"\b(laggy|sluggish|(so|too|very|really) slow)\b|\bfeels? (laggy|slow|bad|wrong|broken)\b|\b(isn['’]?t|is not|not) well thought\b",
    r"\bi (already|just|literally) (asked|said|told|mentioned)\b|\bhow many times\b|\bagain and again\b|\b(keep|keeps|kept) (asking|telling|saying|having|failing|crashing|breaking|doing|giving)\b|\bplease just\b|\bjust make (it|things)\b",
    r"\bpf+f+\b|\bugh+\b|\bargh+\b|\?{3,}|\b\d+ times\b|\bplz\b|\b(i don['’]?t think you|you (didn['’]?t|don['’]?t|did not)) (understand|understood|get|listen|read)\b|\bstop (fixing|doing|putting|adding|asking|changing)\b|\binfinite(ly)?\b",
    r"\bmerdier\b|\bfoutu\b|\bred flag\b|\bi (really |still )?(do not|don['’]?t)( very much| really)? like\b|\bje (te |t['’])?(l['’])?ai (pas |déjà )?(demand|dit)\w*|\bje t['’]ai pas demand\w+|\bplease get\b.{0,12}\bworking\b|\bget (it )?working\b|\bvery very\b|\bi still (do not|don['’]?t|can['’]?t|cannot)\b|\bstill (ask|say|show)\w*\b|\bstill (very )?(long|slow|laggy)\b",
))


class TurnReviews(BaseModel):
    """The reviews the runtime asks once a root run of a `coordinators` role has ended its answer to the person (its
    agents back too); the rows of their reports naming a durable change go to `librarian` (the prompts' owner) in the
    same conversation. 2026-10-21: both steps lived only as prompt text, skipped on nearly every turn."""

    model_config = ConfigDict(frozen=True)

    enabled: bool = True
    coordinators: frozenset[str] = frozenset({"main"})
    librarian: str = "librarian"
    reviews: tuple[TurnReview, ...] = (
        TurnReview(role="reflection", ask="Reflect on it as your role says: done right, done wrong, could upgrade."),
        TurnReview(role="frustration-analyzer", signal=FRUSTRATION,
                   ask="His message reads as frustration or an ask he raises again ({signal}): find, as your role says, what "
                       "made it so and the change to the process that stops it."),
    )

    def of(self, role: str | None) -> TurnReview | None:
        return next((review for review in self.reviews if review.role == role), None)


class RecordRecall(BaseModel):
    """What a coordinator's card quotes from the project's record of what the person said (`record`, a path from the
    root of the conversation's project; entries `## <date> — <title>` with « SAID: » lines) when a turn carries his words:
    the entries sharing at least `shared` content words (`letters` letters or more, plurals folded) with them, weighed by
    how rare each word is in the record (1: in one entry only), scoring `score` or more, best first, at most `shown`. Context, never a status:
    the record says what he said, not what is done. 2026-10-22: an ask recorded days before was answered as new."""

    model_config = ConfigDict(frozen=True)

    enabled: bool = True
    record: str = ".github/memory/decisions.md"
    shown: int = Field(default=3, ge=1)
    shared: int = Field(default=2, ge=1)
    letters: int = Field(default=4, ge=1)
    score: float = Field(default=2.5, ge=0)


class TurnFacts(BaseModel):
    """What a coordinator's card states as read at the turn the person's words start (`galaius.agents.turns.facts`): the
    build the app runs and this PC's own state, each read within `seconds`, a value not read in time said so, never a
    remembered one shown as current. 2026-10-22: three answers in a row quoted a PC's state from memory."""

    model_config = ConfigDict(frozen=True)

    enabled: bool = True
    seconds: float = Field(default=8.0, gt=0)


def _default_media_provider_order() -> tuple[str, ...]:
    """Registry order is the one default; adding a real provider makes it configurable at once."""
    return tuple(MEDIA_PROVIDERS)


class Config(BaseSettings):
    model_config = {"env_prefix": "GALAIUS_"}

    # One requirement per role — never a pinned model id, never a separate fallback list: a
    # criterion's own ranking already gives every clearing model in order, so the second-ranked
    # entry IS the fallback (galaius_core.tools.settings). Mirrors
    # ``PortableToolSettingsValues`` field-for-field so a server-synced value round-trips.
    image_criteria: str = ""
    video_criteria: str = ""
    component_criteria: str = ""
    audio_criteria: str = ""
    # Backend selects transport; billing decides if galaius may call a metered API. Vendor
    # CLIs can consume account credits past plan allowance; a provider missing from the
    # confirmation list still runs, with one warning per process.
    media_backend: Literal["auto", "session", "api"] = "auto"
    media_billing: Literal["session_only", "api_allowed"] = "session_only"
    media_session_no_extra_usage_confirmed_for: Annotated[tuple[str, ...], NoDecode] = ()
    media_provider_order: Annotated[tuple[str, ...], NoDecode] = Field(
        default_factory=_default_media_provider_order
    )
    media_timeout: int = 120
    media_max_items: int = 16
    media_max_total_bytes: int = 50 * 1024 * 1024
    media_max_context_chars: int = 32 * 1024
    prompt_endpoint: str = ""
    prompt_account: str = ""
    prompt_token: str = ""
    prompt_token_file: Path | None = None
    prompt_cache: Path = Path.home() / ".galaius" / "prompts.sqlite3"
    claude_media_criteria: str = ""
    # `agent_reuse_context_max`: a run of a role holding more context than this is never
    # handed a new task by a spawn; a fresh run of the role takes it (`spawn_line.Spawn._misfit`).
    # `claude_bash_output_chars`: characters a Claude Code command's output may put in the conversation; the rest goes to
    # a file the agent is pointed at.
    # Overrides: GALAIUS_AGENT_REUSE_CONTEXT_MAX, GALAIUS_CLAUDE_BASH_OUTPUT_CHARS.
    agent_reuse_context_max: Annotated[int, Field(gt=0)] = 150_000
    claude_bash_output_chars: Annotated[int, Field(gt=0)] = 15_000
    # Sovereign-tier requirement (see QUALITY_TIERS); empty → cheapest VLM (self-hosted models
    # sort first on price with no key needed). Override: GALAIUS_TIER_SOVEREIGN_CRITERIA.
    tier_sovereign_criteria: str = ""
    #: Shared across every role above — a weight names a benchmark VARIABLE (``aa.intelligence``),
    #: not a role, so a role-specific copy would only ever hold the same text.
    criteria_weights: str = ""
    headless: bool = True
    slow_mo: int = 0
    #: Most memory one session's browser (every process it forks) may hold before its page is killed, so a hostile
    #: or runaway page never starves its neighbours; None: uncapped. Only where a systemd user manager runs (Linux).
    #: Override: GALAIUS_BROWSER_MEMORY_MAX (e.g. "2GiB").
    browser_memory_max: Annotated[ByteSize, Field(ge=256 * 2**20)] | None = ByteSize(4 * 2**30)
    #: How much of one session's browser memory stays out of reclaim while its slice is short of memory, so the page
    #: keeps answering and systemd-oomd (which kills what reclaim scans most) passes it over; None: unprotected. Measured
    #: 2026-12-07 over 306 session browsers: peak p50 492 MB, p90 749 MB; 19 of one evening's 53 oomd kills in the agents'
    #: slice were browsers at about 500 MB. Only where a systemd user manager runs (Linux). Override: GALAIUS_BROWSER_MEMORY_LOW.
    browser_memory_low: ByteSize | None = ByteSize(512 * 2**20)
    browser_type: Literal["chromium", "firefox", "webkit"] = "chromium"
    viewport_width: Annotated[int, Field(ge=1)] = 1280
    viewport_height: Annotated[int, Field(ge=1)] = 720
    # Widest picture a capture hands the calling model (its own `max_width` on a call wins): about 1,200 image
    # tokens at 1280x720. The saved file and the vision model get the full capture. Override: GALAIUS_SCREENSHOT_MAX_WIDTH.
    screenshot_max_width: Annotated[int, Field(gt=0)] = 1280
    # Set: browser sessions persist profile (cookies, localStorage, login) under
    # <browser_profile_dir>/<session>, instead of the default ephemeral context (logs out every
    # launch). Lets an authenticated flow use the reliable DOM-ref path instead of the flaky
    # desktop-window VLM path (#43). Own subdir per session — Playwright locks a user-data-dir
    # to one running context. Override: GALAIUS_BROWSER_PROFILE_DIR.
    browser_profile_dir: Path | None = None
    screenshot_dump_dir: Path | None = None  # explicit per-run override of the dump base
    # Base dir for local output: usage log (debug_dir/usage.jsonl), per-session dumps
    # (debug_dir/sessions/…). Default ~/.galaius/out, kept under out/ so root stays clean.
    # Override: GALAIUS_DEBUG_DIR. screenshot_dump_dir wins if set.
    debug_dir: Path = Field(default_factory=lambda: Path.home() / ".galaius" / "out")
    # A read-only run's output folder, set by its runner in the env of the server it starts inside the run's
    # fence (GALAIUS_SCRATCH, `mesh_config`): every output path a caller names lands there or is refused, and
    # only its `fenced` tools are served. None: a server serving whoever starts it.
    scratch: Path | None = None
    # The socket of the media relay outside the fence this server runs in (GALAIUS_MEDIA_RELAY, `mesh_config`,
    # `galaius.vision.relay`): every media analysis is asked of it, this side holding no model key. None: analysed here.
    media_relay: Path | None = None
    video_fps: int = 5
    video_duration: float = 3.0
    # Cost cap: recording sampled to at most this many evenly-spaced frames before the VLM, so
    # spend bounds by frame count not clip length — enough to follow UI flow without per-second cost.
    video_max_frames: int = 12
    max_tokens: int | None = None
    wait_timeout: int = 10000
    # Auto-close a browser idle this many seconds (no tool call), freeing Chromium + driver;
    # reopens lazily on next use (non-default session loses cookies/login on close). 0 disables.
    # Override: GALAIUS_SESSION_IDLE_TTL.
    session_idle_ttl: int = 900
    # Same for the nested sandbox — its Xephyr is a VISIBLE desktop window (annoys per idle-
    # minute unlike a headless browser), so a shorter default. Abandoned sandbox auto-closes
    # (launch_app respawns); a live recording blocks reaping. 0 disables. Override:
    # GALAIUS_SANDBOX_IDLE_TTL.
    sandbox_idle_ttl: int = 300
    # Refresh live model catalog (OpenRouter) + benchmark scores (Artificial Analysis) in the
    # background on server start, so the dashboard shows current data, not stale cache. False:
    # never reach those APIs; panels serve last cache and say how old. Override:
    # GALAIUS_REFRESH_LIVE_DATA.
    refresh_live_data: bool = True
    # Automatic upgrades (`galaius upgrade`): a signed release from the Galaius server this
    # computer signed in to is installed beside the running one, and every long-lived process moves
    # to it at its next quiet moment. Local to this computer: never synced from a server (a server
    # must not be able to turn upgrades back on or hold a computer on an old build).
    auto_upgrade: bool = True
    # Hold this computer on the build with this commit (7+ hex characters of it): installed when
    # the server offers it, otherwise the running build stays. Empty: the newest signed release. A
    # commit, not a version: one version number spans many releases. Checked where it is used
    # (`UpgradeCheck`): a bad value is reported there, never stops a process from starting.
    upgrade_pin: str = ""
    upgrade_check_seconds: Annotated[int, Field(ge=30)] = 300
    # Fall back to GitHub releases when no Galaius server is set up (never on a server error).
    upgrade_github: bool = False
    # Compile the native program (`rust/front`) on this computer for the active release, from the public commit it names, at
    # the lowest priority; Linux with cargo and a C compiler only (`galaius.upgrade.native`). Off: the Python path.
    native_build: bool = True
    # The process every message to an agent goes through is the native program (`galaius-front hub serve`), where the active
    # runtime holds it; off: the Python one (`agent_queue.serve`). Read when a dispatcher starts: one already running keeps its
    # runs to their end, and new ones go to a dispatcher of the kind asked for. The config file's word wins over a variable's
    # (`agent_queue.native_wanted`): every galaius process of the computer has to read the same one.
    agent_native_dispatcher: bool = False
    # Each MCP client of this computer talks to galaius through the native program (`galaius-front mcp relay`), a few MB, to the
    # native server (`mcp serve`), which starts the Python one at the first call it does not answer itself. Off: the Python
    # relay (`galaius.mcp_relay`). Read when a relay starts.
    native_mcp_relay: bool = False
    # Where both native programs above are used while their own setting is off: project folders (each with what lies below it,
    # worktrees included) and run ids, comma-separated. A run's messages go by the folder it works in, a client by the one it
    # starts in. Empty: nowhere. The two settings on: everywhere, whatever this says.
    native_for: str = ""
    # This computer's link to its server is held by the native program (`galaius-front machine link`), with the Python one behind it for what
    # comes over it. Read as the link starts; a native link that died is left aside for an hour (`galaius.machine.connection.link.behind`).
    native_machine_link: bool = False
    # `galaius` typed or run by an agent is the native program (`rust/front`) of the active runtime: it answers the short commands it can
    # prove it answers alike (`agents list`, `events`) or has this computer's tool server do (`agents send`, `spawn`), and hands every other command line to the Python one. Read as the launcher is pointed at a runtime
    # (`RuntimeStore.follow`): at each update check, and as this setting changes.
    native_commands: bool = False
    # The most this computer's agent runs upload together, in kilobits a second (0: not held at all). Under it they follow what the line
    # carries, learnt as they send and again on another line, and give way as it fills: a high number leaves it to the line. It holds a run and every command it starts, from its next turn on; not a
    # fenced run, nor one behind a proxy of the person's own. Linux, with the native program (`galaius.host.uploads`).
    agent_upload_kbit: int = Field(default=0, ge=0)
    # Which runs it holds: conversations (each with every run started in it), run ids and folders, comma-separated, and `copies` for
    # the copies galaius keeps of a conversation. Empty: all of them.
    agent_upload_for: str = ""
    vlm_max_dim: int = VLM_MAX_DIM_DEFAULT
    vlm_min_dim: int = VLM_MIN_DIM_DEFAULT
    detection_max_retries: int = 3  # judge-driven re-detection passes to recover missed elements
    # Every agent galaius starts, with everything it runs (MCP servers, browsers, test workers,
    # dev servers), shares ONE systemd user slice capped at these shares of the machine, so agents
    # together can never starve the desktop, and each run sits in its own scope under its own cap,
    # so one run's memory cannot kill another (`galaius.agents.limits.ceiling`). Linux with a systemd user
    # manager; elsewhere the agent runs uncapped. Percent of physical RAM / of all CPU cores.
    agent_ceiling: bool = True
    # A run at work whose vendor wrote nothing for this many seconds is silent: the run waiting on it names it so
    # (`agents wait`), and the run that asked it is told once per silence (`galaius.agents.turns.handback.SilenceWatch`).
    silent_seconds: Annotated[float, Field(gt=0)] = 600.0
    # How long each agent turn waits for its MCP servers to connect (galaius's own tools among them) before it starts
    # without the ones still connecting; 0: it never waits (`AgentProvider.mcp_wait_variable`). Every turn pays it while a
    # server is still connecting, so it stays near the slowest real start: measured 2026-10-20 over 405 connects of
    # galaius's server, p95 1.6 s, max 5.6 s, a cold server 3.1-3.3 s.
    agent_mcp_startup_wait_seconds: Annotated[float, Field(ge=0)] = 10.0
    # The same for a turn of an agent holding a tool its person gave it, whose program starts with the message when its list
    # changed: 2026-12-28, galaius's server cold on a loaded computer connected in 6.5-11.4 s, and past ten the turn went without any tool.
    agent_mcp_given_wait_seconds: Annotated[float, Field(ge=0)] = 45.0
    # How long an agent run lets an MCP server (galaius's own) take to connect before dropping it for the whole run; 0:
    # the CLI's own limit (Claude Code: 30 s). Measured 2026-12-07 while the agents' slice thrashed (memory pressure
    # 80-92 %): galaius's server, 1.2 s warm, connected in up to 78.6 s and one run lost it at 30 s.
    agent_mcp_connect_seconds: Annotated[float, Field(ge=0)] = 180.0
    # A run whose last word is one command it started (a build, a test suite) is silent only after this many seconds.
    silent_command_seconds: Annotated[float, Field(gt=0)] = 3600.0
    # How many agent runs may work on this computer at once, every conversation's; one more spawn waits
    # in line until one ends (`galaius.agents.spawn_line`). The owner's own conversations are not counted.
    agent_runs_max: Annotated[int, Field(ge=1)] = 6
    # Roles whose runs never wait for a place (spawned or resumed): they are counted, never held. The deploy owner behind builders
    # waited 50 min twice (2026-11-24) while the slices it ships waited on it; a deployer's own memory is the memory hold's to refuse.
    agent_runs_unqueued_roles: tuple[str, ...] = PLACE_RULES.unqueued_roles
    # Roles a spawn waiting here starts as on another PC of its owner with a free place (`galaius.machine.peer.overflow`): those
    # working from their brief alone, needing neither this PC's unpushed work nor its test venue. Empty: every spawn waits here.
    agent_runs_elsewhere_roles: tuple[str, ...] = ("web-researcher", "research-scientist", "research-engineer", "bs-detector", "devils-advocate",
                                                   "advocate", "generalizer", "teacher", "threat-modeler")
    # Projects whose runs go last in the line of this computer, comma-separated folder names (a run works for one when its folder has
    # that name or is inside one that has): every other project's waiting run starts first, for a free place and when memory frees
    # (`galaius.agents.spawn_line.SpawnLine._ordered`). A turn the person's own message opens never goes last. Empty: one line for all.
    agent_runs_last_projects: Annotated[tuple[str, ...], NoDecode] = ()
    # How long a run of those projects may wait before it takes back the rank it would have had without them.
    agent_runs_last_max_minutes: Annotated[float, Field(gt=0)] = 120.0
    # How long any run waits for a place before it goes ahead of every rank and priority, the longest waiting first; only a turn the person's own
    # message opens goes before it (`SpawnLine._overdue`).
    agent_wait_max_minutes: Annotated[float, Field(gt=0)] = 45.0
    # Minutes a run's only activity may be waiting on other runs (`galaius agents wait`) before the run list flags it
    # (« attend 83da9bab depuis 14 min »): waiting on another agent, a run ends its turn and the reply resumes it.
    agent_waiting_flag_minutes: Annotated[float, Field(gt=0)] = PLACE_RULES.waiting_flag_minutes
    # Seconds between two such waits of a run within which the second carries on the first's start (a loop of short waits).
    agent_waiting_gap_seconds: Annotated[float, Field(ge=0)] = PLACE_RULES.waiting_gap_seconds
    # How old a message may be for the sweep that hands a message pending behind a dispatcher a power-off took to a dispatcher again
    # (`galaius.agents.agent_queue.revive_orphans`): an older one is told expired and wakes nothing, since an ended run never starts by itself.
    agent_message_expiry_hours: Annotated[float, Field(gt=0)] = 2.0
    # How long what a run concluded from its agents' reports waits for its other agents still at work, before its report goes to the run
    # that asked it without them (`galaius.agents.turns.handback.Asked.goes_at`). Shorter: sooner told, and more turns of that run.
    agent_report_hold_minutes: Annotated[float, Field(ge=0)] = 30.0
    # Tool calls that are process bookkeeping rather than the task, beyond the built-in ones (`galaius.agents.run_slowness.BOOKKEEPING`):
    # label to a regular expression matched against the call's input. `galaius conversation slow` and `doctor` count them per run.
    bookkeeping_calls: dict[str, str] = Field(default_factory=dict)
    # How many rounds a critic role may take on one slice before an agent asking for another is refused
    # (`galaius.agents.turns.critic_rounds`). The person is never refused.
    agent_critic_cap: CriticCap = Field(default_factory=lambda: CriticCap())
    # The reviews asked after a coordinator answered the person (`galaius.agents.turns.reviews`).
    agent_turn_reviews: TurnReviews = Field(default_factory=lambda: TurnReviews())
    # What a coordinator's card recalls of what the person said before (`galaius.agents.turns.record_recall`).
    agent_record_recall: RecordRecall = Field(default_factory=lambda: RecordRecall())
    # What a coordinator's card reads at the turn his words start (`galaius.agents.turns.facts`).
    agent_turn_facts: TurnFacts = Field(default_factory=lambda: TurnFacts())
    # Gigabytes the files runs made may weigh together beside their records (`registry.RunFiles`). Past it a picture found in a run's work
    # after it ended is not kept (`RunFiles.weigh`); what an agent hands its person always is. Nothing is erased for room: `galaius doctor` says it.
    agent_made_files_max_gb: Annotated[float, Field(gt=0)] = 20.0
    # How long a run may wait in the spawn line, held by a pause (memory, usage limit), before the run that asked it is told once,
    # with the holders named (`galaius.agents.spawn_line.SpawnLine.report_slow`).
    agent_pause_notice_minutes: Annotated[float, Field(gt=0)] = 10.0
    # How long the agents of a conversation may wait there before the person whose conversation it is gets one card about it
    # (`galaius.agents.turns.held_card`), whether or not an agent of it is at work; at once where a usage limit is known to last longer. 0: never.
    owner_pause_notice_minutes: Annotated[float, Field(ge=0)] = 45.0
    agent_memory_max_percent: Annotated[int, Field(ge=1, le=100)] = 45
    agent_run_memory_max_percent: Annotated[int, Field(ge=1, le=100)] = 20
    # The agents' kernel soft limit (`MemoryHigh`), a share of RAM: past it their pages are reclaimed and they slow down,
    # the person's apps kept. 0: none (`galaius.agents.limits.ceiling` says why that is the default).
    agent_memory_high_percent: Annotated[int, Field(ge=0, le=100)] = 0
    # The agents' soft memory limit, a share of that slice's cap: past it no agent turn starts here (a spawn, a resumed
    # turn) until the slice is back under the release share (`galaius.agents.limits.admission.SoftMemory`). Never a kernel
    # MemoryHigh: that throttle stalls every agent on reclaim (`galaius.agents.limits.ceiling`).
    agent_memory_soft_percent: Annotated[int, Field(ge=1, le=100)] = 85
    agent_memory_release_percent: Annotated[int, Field(ge=1, le=100)] = 80
    # The share a small turn waits past instead (a role that only gives work out, a run served no shell and no browser: they take no
    # place): what it adds is one program's 0.2 GB, and what it was held for is the builds and browsers of the others.
    agent_memory_small_percent: Annotated[int, Field(ge=1, le=100)] = 92
    # The PC's free memory (`MemAvailable`) as a share of its RAM under which no agent turn starts, and the share it
    # waits for: the slice's own share misses what other programs hold (a container stack, the browser). 0: off.
    agent_pc_available_min_percent: Annotated[int, Field(ge=0, le=100)] = 15
    agent_pc_available_release_percent: Annotated[int, Field(ge=0, le=100)] = 20
    # The share of time every task of the PC stalls on memory (`/proc/pressure/memory` full, last 10 s) at which no agent
    # turn starts, and the share over the last minute it waits under: free memory alone missed his browser stalling
    # with 3 GB still free and the swap full (2026-11-16). 0: off.
    agent_pc_memory_stall_percent: Annotated[float, Field(ge=0, le=100)] = 5.0
    agent_pc_memory_stall_release_percent: Annotated[float, Field(ge=0, le=100)] = 1.0
    # systemd-oomd acts on the agents' slice when it stalls this share of the time on memory.
    agent_oomd_pressure_percent: Annotated[int, Field(ge=1, le=100)] = 80
    agent_cpu_percent: Annotated[int, Field(ge=1, le=100)] = 75
    # Relative to the desktop's default 100: under contention the editor gets 5x the CPU.
    agent_cpu_weight: Annotated[int, Field(ge=1, le=10000)] = 20
    # Each agent run's `oom_score_adj`: the PC out of memory loses an agent's process before a browser tab (300).
    agent_oom_score_adjust: Annotated[int, Field(ge=0, le=1000)] = 500
    # The `oom_score_adj` a process every run depends on takes for itself (the shared tool server, the message dispatcher;
    # 0: the one it was started with): under every agent's and under a user service's 200, so memory running out ends an agent's own
    # process first. 100 is the lowest a user's process may take under systemd (its user manager's own).
    agent_shared_oom_score_adjust: Annotated[int, Field(ge=0, le=1000)] = 100
    # "local": drives the real session (uinput, system-wide). "nested": isolated Xephyr display
    # (xdotool) — sandbox that never touches the user's real windows or cursor.
    desktop_target: Literal["local", "nested"] = "local"
    nested_display: int = 99
    nested_size: Annotated[str, Field(pattern=r"^[1-9]\d*x[1-9]\d*$")] = "1280x800"
    # For "nested" target: visible X server (Xephyr, default — watch the agent) or headless
    # (Xvfb, for CI/servers, no window).
    nested_headless: bool = True

    @field_validator(
        "debug_dir", "screenshot_dump_dir", "browser_profile_dir", "prompt_cache", "scratch",
        "prompt_token_file", mode="after"
    )
    @classmethod
    def _expand_user(cls, value: Path | None) -> Path | None:
        """Expand ``~`` once, at the boundary where the value enters.

        These fields are free text everywhere they're set — config TUI, VS Code settings UI,
        a hand-edited ``config.env`` — and their descriptions advertise ``~/.galaius/out``, so
        users type a tilde. Without this, ``GALAIUS_DEBUG_DIR=~/.galaius`` becomes a literal
        ``Path("~/.galaius")`` and every write lands in ``./~/.galaius`` relative to wherever
        the server happened to start.
        """
        if value is None:
            return value
        try:
            return value.expanduser()
        except RuntimeError as exc:  # "~nosuchuser/out" — pydantic only wraps ValueError
            raise ValueError(f"cannot expand '~' in {value}: {exc}") from exc

    @field_validator("agent_runs_last_projects", mode="before")
    @classmethod
    def _parse_names(cls, value: object) -> object:
        return tuple(name.strip() for name in value.split(",") if name.strip()) if isinstance(value, str) else value

    @field_validator(
        "media_provider_order", "media_session_no_extra_usage_confirmed_for", mode="before"
    )
    @classmethod
    def _parse_media_provider_list(cls, value, info) -> tuple[str, ...]:
        if isinstance(value, str):
            providers = tuple(part.strip() for part in value.split(",") if part.strip())
        elif isinstance(value, (tuple, list)):
            providers = tuple(str(part).strip() for part in value if str(part).strip())
        else:
            raise ValueError("media provider order must be a comma-separated list")
        if not providers and info.field_name == "media_provider_order":
            raise ValueError("media provider order cannot be empty")
        if len(set(providers)) != len(providers):
            raise ValueError(f"{info.field_name} contains a duplicate")
        unknown = [name for name in providers if name not in MEDIA_PROVIDERS]
        if unknown:
            raise ValueError(f"unsupported media provider: {', '.join(unknown)}")
        return providers

    @field_validator(
        "media_timeout", "media_max_items", "media_max_total_bytes", "media_max_context_chars"
    )
    @classmethod
    def _positive_media_limit(cls, value: int, info) -> int:
        if value <= 0:
            raise ValueError(f"{info.field_name} must be greater than zero")
        return value

    @model_validator(mode="after")
    def _check_dim_bounds(self):
        if self.vlm_min_dim > self.vlm_max_dim:
            raise ValueError(
                f"vlm_min_dim ({self.vlm_min_dim}) must be <= vlm_max_dim ({self.vlm_max_dim})"
            )
        if self.media_backend == "api" and self.media_billing == "session_only":
            raise ValueError("media backend 'api' conflicts with session_only billing")
        return self

    @property
    def usage_log(self) -> Path:
        """The one global VLM-usage log, at ``<debug_dir>/usage.jsonl`` (relocates with debug_dir)."""
        return self.debug_dir / "usage.jsonl"

    def session_log_dir(self) -> Path:
        """Per-caller output root: ``<debug_dir>/sessions/<session>/<date>`` — organised BY
        SESSION, not a flat 'logs' pile. ``<session>`` from ``caller_session_name()``;
        ``<date>`` is today. Every dump galaius writes for a run lands here."""
        return self.debug_dir / "sessions" / caller_session_name() / datetime.now().strftime("%Y-%m-%d")

    def media_workspace_root(self) -> Path:
        """User-owned root for temporary artifacts shared by every media transport."""
        return self.session_log_dir()

    def media_model_for(self, provider: str) -> str:
        """The best model THIS session provider can actually run for its criterion, or blank
        when nothing qualifies — never the criterion text itself handed to a vendor CLI's
        ``--model`` flag, which expects a real id."""
        try:
            field = MEDIA_PROVIDERS[provider].media_model_field
        except KeyError:
            raise ValueError(f"unknown media provider: {provider}") from None
        text = (getattr(self, field, "") or _CLAUDE_MEDIA_DEFAULT_CRITERIA).strip()
        try:
            criterion = criteria.Criteria.parse(text)
        except criteria.CriteriaError:
            return ""
        chosen = criterion.choose(
            available_only=False,
            runnable=lambda model: MEDIA_PROVIDERS[provider].can_run(model, {}),
            weights=self.criteria_weights,
        )
        return MEDIA_PROVIDERS[provider].model_id_for(chosen) if chosen else ""

    def media_sessions_enabled(self) -> bool:
        return self.media_backend != "api"

    def media_api_enabled(self) -> bool:
        return self.media_backend != "session" and self.media_billing == "api_allowed"

    def extra_usage_warning(self, provider: str) -> str | None:
        """Why running ``provider``'s session may bill past the plan, or None once the operator
        confirmed its account-side extra usage off. Advisory only: galaius cannot read that
        account state, so it warns instead of refusing."""
        if provider in self.media_session_no_extra_usage_confirmed_for:
            return None
        return (
            f"extra usage not confirmed off — {MEDIA_PROVIDERS[provider].no_extra_usage_guidance}; "
            f"add {provider} to media.noExtraUsageConfirmedFor to silence this warning"
        )

    def criteria_for(self, role: ModelRole) -> str:
        """This role's own requirement, falling back to the bare capability that made it usable
        at all when the user configured nothing — never blank, so a criterion is always
        resolvable and a role never silently means "no requirement"."""
        return (getattr(self, f"{role}_criteria") or _ROLE_DEFAULT_CRITERIA[role]).strip()

    def _role_criterion(self, role: ModelRole) -> "Criteria":
        criterion = criteria.Criteria.parse(self.criteria_for(role))
        criterion.validate_weights(self.criteria_weights)
        return criterion

    def ranked_models(
        self, role: ModelRole, breaker: CircuitBreaker | None = None
    ) -> "list[Model]":
        """Every model this role's criterion clears, best/cheapest first. The FULL ranking, not
        just the top pick — the second entry already IS the fallback a separate stored chain
        used to duplicate (galaius_core.tools.settings)."""
        criterion = self._role_criterion(role)
        runnable = (
            (lambda model: model.is_available() and not breaker.tripped(model.id))
            if breaker is not None else None
        )
        return criterion.ranked(available_only=True, runnable=runnable, weights=self.criteria_weights)

    def resolve_model(
        self, role: ModelRole, override: str = "", breaker: CircuitBreaker | None = None
    ) -> str:
        """Single resolution site for a role's model id — nothing downstream ever runs with an
        empty id. Precedence:

        1. explicit per-call ``override`` (the agent's ``model=`` argument),
        2. else the best model that clears this role's criterion right now (available key,
           circuit not tripped).

        A criterion that clears nothing REFUSES loudly, naming the closest miss (``explain``) —
        never a substitute id nobody asked for, and never a silent empty string flowing on into
        the VLM call (the old "[Vision not configured]" bug).
        """
        if override:
            return override
        ranked = self.ranked_models(role, breaker)
        if ranked:
            return ranked[0].id
        criterion = self._role_criterion(role)
        raise RuntimeError(
            f"no model available for role {role!r} against {criterion!s}: "
            f"{criterion.explain(available_only=True)}"
        )

    def explain_model(self, role: ModelRole) -> str:
        """Why this role resolves the way it does — which term excluded everyone, how close
        anyone got. Read by ``galaius doctor`` beside the resolved id; a chosen model alone
        can't answer "are we using the best we have"."""
        return self._role_criterion(role).explain(available_only=True)

    def resolve_quality_model(self, quality: str) -> str:
        """Map a quality tier to a model PREFERENCE. low/medium prefer the sovereign tier's
        cheapest clearing model (self-hosted sorts first at zero cost); high/critical fall
        through to normal best-available resolution. Returns "" when the tier is normal or
        nothing clears the sovereign criterion — a graceful preference layered on
        ``resolve_model``, never a hard pin erroring on a missing key. Pass the result as the
        per-call override.
        """
        if quality not in ("low", "medium"):
            return ""
        text = (self.tier_sovereign_criteria or _TIER_SOVEREIGN_DEFAULT_CRITERIA).strip()
        try:
            criterion = criteria.Criteria.parse(text)
        except criteria.CriteriaError:
            return ""
        chosen = criterion.choose(available_only=True, weights=self.criteria_weights)
        return chosen.id if chosen else ""
