"""A model a vendor publishes reaches every list by itself, within minutes, with no code or data edit.

Owner 2026-12-21 « i shouldn't have to ask you for it », the fifth time a release of the day was missing from every list:
each earlier round added the one model by hand. Here the vendor list names models no file of this repository ever names
(drawn at random per run), and they must come out the other side: the catalog, the registry every picker and agent
reads, a role's ranking (shown, after every measured model, outside a score bar) and the subscription that runs them.
"""

import json
import threading
import time
import uuid

import pytest

from galaius.agents.providers import ClaudeCodeProvider, CodexProvider
from galaius.catalog import live_sources
from galaius.catalog import models as mc
from galaius.catalog.criteria import Criteria
from galaius.models.registry import Model
from tests.support.models import catalog_of


def _row(model_id: str) -> dict:
    return {"id": model_id, "name": model_id, "context_length": 200_000,
            "pricing": {"prompt": "0.000005", "completion": "0.000025"},
            "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text", "image"] if "image" in model_id else ["text"]},
            "created": int(time.time()) - 3600}


def _serve(monkeypatch, *ids: str) -> list[str]:
    calls: list[str] = []

    class Answer:
        status_code = 200

        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {"data": [_row(model_id) for model_id in ids]}

    def get(url, timeout=None):
        calls.append(url)
        return Answer()

    monkeypatch.setattr(mc.httpx, "get", get)
    return calls


@pytest.fixture
def board(tmp_path, monkeypatch):
    """A benchmark board measuring one model, the way a machine with a board on disk ranks."""
    path = tmp_path / "board.json"
    path.write_text(json.dumps({"source": "artificial_analysis", "fetched_at": time.time(),
                                "scores": [{"name": "Measured One", "intelligence": 50.0}]}))
    monkeypatch.setattr(mc, "leaderboard_path", lambda: path)
    monkeypatch.setattr(mc, "ranked_extras", lambda: {})
    return path


def _never_seen() -> dict[str, str]:
    """One new model per vendor, a version no file names: vendor prefix → the id the vendor list writes."""
    tag = uuid.uuid4().hex[:6]
    major, minor = int(tag[:2], 16) % 80 + 20, int(tag[2:4], 16) % 9 + 1
    return {"anthropic": f"anthropic/claude-opus-{major}.{minor}", "openai": f"openai/gpt-{major}.{minor}-{tag}",
            "google": f"google/gemini-{tag}", "mistralai": f"mistralai/mistral-{major}-{tag}"}


def test_a_release_on_the_vendor_list_reaches_every_list_by_itself(board, monkeypatch):
    new = _never_seen()
    _serve(monkeypatch, "vendor/measured-one")
    with catalog_of():
        Model.load_registry(json.dumps({"providers": {}}))
        assert [model.id for model in Model.catalog()] == ["measured-one"]

        # The vendor publishes; the refresher reads its list again, and the registry follows the file with no call to
        # reload it.
        _serve(monkeypatch, "vendor/measured-one", *new.values(), new["anthropic"] + ":batch", "othervendor/unmeasured-x",
               "google/gemini-image-x")
        assert live_sources.refresh_all([live_sources.SOURCES[0]]) == {"model catalog": None}
        listed = {info.id for info in mc.load_catalog().models}
        assert set(new.values()) <= listed, "the catalog every list reads names each release"
        monkeypatch.setattr(Model, "INPUTS_CHECK_SECONDS", 0.0)
        registry = {model.id: model for model in Model.catalog()}

        providers = {"anthropic": "anthropic", "openai": "openai", "google": "gemini", "mistralai": "mistral"}
        for vendor, vendor_id in new.items():
            model = registry.get(vendor_id.partition("/")[2])
            assert model is not None, f"{vendor_id} is in the registry every picker and agent reads"
            assert model.provider == providers[vendor]
            assert model.intelligence_score is None, "no board measures it yet: no score is invented"
            assert model.input_cost_per_million == 5.0, "the list's own price comes with it"
            assert time.time() - model.listed_at < 7200, "and the day the vendor listed it, what a screen calls new"
        assert not any(":" in model_id for model_id in registry), "a reseller variant is never a model of its own"
        assert "unmeasured-x" not in registry, "an unmeasured model of a vendor no program runs stays out"
        assert "gemini-image-x" not in registry, "an unmeasured image generator is no agent's model"

        # A role's ranking shows it after every measured model; a score bar leaves it out until the board measures it.
        ranked = [model.id for model in Criteria.parse("aa.intelligence").qualifying(available_only=False)]
        opus = new["anthropic"].partition("/")[2]
        assert ranked[0] == "measured-one" and opus in ranked
        assert opus not in [model.id for model in Criteria.parse("aa.intelligence >= 10").qualifying(available_only=False)]

        # His subscriptions run it under the spelling each program takes.
        claude, codex = ClaudeCodeProvider(), CodexProvider()
        assert claude.can_run(registry[opus], {}) and codex.can_run(registry[new["openai"].partition("/")[2]], {})
        assert claude.model_id_for(registry[opus]) == opus.replace(".", "-")


def test_a_thread_ranking_while_another_loads_the_registry_reads_the_whole_of_it(board, monkeypatch):
    """A process resuming many runs ranks in one thread while another loads the registry again (a list changed on disk).
    The load empties it, then fills it source by source: read meanwhile it held nothing, then only the models shipped with
    the package, and a rule every listed model cleared was answered « nobody passes »."""
    new = _never_seen()["anthropic"]
    _serve(monkeypatch, "vendor/measured-one", new)
    shipped = json.dumps({"providers": {}})
    ranked = lambda: [model.id for model in Criteria.parse("aa.intelligence").qualifying(available_only=False)]  # noqa: E731
    with catalog_of():
        Model.load_registry(shipped)
        whole = ranked()
        assert whole[0] == "measured-one" and new.partition("/")[2] in whole

        merge, filling, go = Model.merge_ranked.__func__, threading.Event(), threading.Event()

        def held(cls, scores, rows):
            """The load, stopped where it has emptied the registry and merged no live model yet."""
            filling.set()
            assert go.wait(60)
            return merge(cls, scores, rows)

        monkeypatch.setattr(Model, "merge_ranked", classmethod(held))
        seen: list[list[str]] = []
        loading = threading.Thread(target=Model.load_registry, args=(shipped,))
        ranking = threading.Thread(target=lambda: seen.append(ranked()))
        loading.start()
        try:
            assert filling.wait(60), "the load is under way"
            ranking.start()
            ranking.join(1.0)   # time to answer from the half-filled registry, were it readable
        finally:
            go.set()
            loading.join(60)
        ranking.join(60)
        assert seen == [whole], "it waited for the load and ranked the whole registry"


def test_the_vendor_list_is_read_again_within_minutes_not_at_the_ttl(monkeypatch):
    """The 12 h TTL was the delay: a model published at 19:22 reached no list before the next morning's read. The list is
    read again every `CATALOG_REFRESH_SECONDS` by the refresher and by any reader, while a copy that old still counts as
    live for a panel (its TTL) and the benchmark board keeps its own half-day cadence."""
    from galaius.catalog import source as benchmark_source

    assert mc.CATALOG_REFRESH_SECONDS <= 15 * 60
    calls = _serve(monkeypatch, "anthropic/claude-sonnet-x")
    first = mc.load_catalog()
    assert mc.CACHE.due_at() == pytest.approx(first.fetched_at + mc.CATALOG_REFRESH_SECONDS)
    assert benchmark_source.CACHE.refresh_every == benchmark_source.CACHE.ttl_seconds

    later = time.time() + mc.CATALOG_REFRESH_SECONDS + 1
    monkeypatch.setattr(time, "time", lambda: later)
    assert mc.load_catalog().is_live, "a copy past the refresh cadence is still inside its TTL"
    assert len(calls) == 2, "a reader past the cadence reads the vendor list again"
