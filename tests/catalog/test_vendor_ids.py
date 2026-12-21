"""A catalog id is the one its vendor's API takes, and finds its own board score (2026-12-20: Mistral refused
`mistral-large-3`, « Invalid model », and `mistral-large-2512`, the same model, carried Large 2411's score)."""

import json

import pytest

from galaius.catalog.models import bare_model_name
from galaius.data import PackageData


def test_the_catalog_names_no_mistral_model_its_api_refuses():
    ids = set(json.loads(PackageData.models_raw())["providers"]["mistral"]["models"])
    refused = {"mistral/mistral-large-3", "mistral/mistral-medium-3-1-2508", "mistral/mistral-small-3-2-2506", "mistral/ministral-3-14b-2512"}
    assert not ids & refused and {"mistral/mistral-large-2512", "mistral/mistral-large-4-0"} <= ids


@pytest.mark.parametrize(("model", "board"), [
    ("mistral/mistral-large-2512", "mistral-large-3"), ("mistral/mistral-large-4-0", "mistral-large-4"),
    ("mistral/mistral-medium-latest", "mistral-medium-3-5"),
])
def test_a_mistral_id_joins_its_own_versions_score(model, board):
    assert bare_model_name(model) == board


def test_large_3_ranks_on_large_3s_votes():
    from galaius.models.registry import Model

    model = next(model for model in Model.catalog() if model.id == "mistral/mistral-large-2512")
    assert model.published_id_key == Model.published_key("Mistral Large 3")
