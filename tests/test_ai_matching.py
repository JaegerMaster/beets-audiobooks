"""Tests for the AI fallback and for how the plugin combines it with plain matching.

No test here talks to the network: the model client and Audible's search are both stand-ins.
"""

import json
from types import SimpleNamespace

import pytest

from beetsplug import audible as audible_module
from beetsplug.ai import DEFAULT_MODEL, BookIdentifier, Identification, build_request
from beetsplug.audible import Audible
from beetsplug.matching import Candidate, Evidence

WELL = {
    "asin": "B002V5GLQ4",
    "title": "The Well of Ascension",
    "authors": [{"name": "Brandon Sanderson"}],
    "narrators": [{"name": "Michael Kramer"}],
    "runtime_length_min": 1736,
    "release_date": "2009-03-09",
    "language": "english",
}
WELL_SPANISH = {**WELL, "asin": "841734764X", "title": "El Pozo de la Ascensión", "runtime_length_min": 1706}
CRYPTIC = Evidence(folder="brndn_sndrsn.mb02.woa", file_names=["woa_pt1.mp3", "woa_pt2.mp3"], duration_sec=1735.7 * 60)


class FakeMessages:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        parsed = kwargs["output_format"](**answer) if answer else None
        return SimpleNamespace(parsed_output=parsed, stop_reason="end_turn" if answer else "refusal")


def identifier_answering(*answers, cache_path=None) -> BookIdentifier:
    identifier = BookIdentifier(api_key="test-key", cache_path=cache_path)
    identifier._client = SimpleNamespace(messages=FakeMessages(answers))
    return identifier


def answer(**overrides) -> dict:
    return {
        "title": "The Well of Ascension",
        "author": "Brandon Sanderson",
        "chosen_asin": "",
        "confidence": "low",
        "search_queries": [],
        "reason": "mb02 is Mistborn book 2",
        **overrides,
    }


def test_the_request_holds_the_files_and_the_candidates_and_nothing_else():
    candidate = Candidate.from_audible_product(WELL)

    request = build_request(CRYPTIC, [candidate])

    assert request["files"]["folder"] == "brndn_sndrsn.mb02.woa"
    assert request["files"]["file_names"] == ["woa_pt1.mp3", "woa_pt2.mp3"]
    assert request["files"]["total_duration_minutes"] == 1736
    assert request["candidates"] == [
        {
            "asin": "B002V5GLQ4",
            "title": "The Well of Ascension",
            "authors": ["Brandon Sanderson"],
            "narrators": ["Michael Kramer"],
            "runtime_min": 1736,
            "release_date": "2009-03-09",
            "language": "english",
        }
    ]


def test_the_model_is_asked_once_with_the_configured_model_and_a_schema():
    identifier = identifier_answering(answer(chosen_asin="B002V5GLQ4", confidence="high"))

    result = identifier.identify(CRYPTIC, [Candidate.from_audible_product(WELL)])

    call = identifier._client.messages.calls[0]
    assert call["model"] == DEFAULT_MODEL
    assert json.loads(call["messages"][0]["content"])["files"]["folder"] == "brndn_sndrsn.mb02.woa"
    assert "output_format" in call
    assert (result.chosen_asin, result.confidence) == ("B002V5GLQ4", "high")


def test_an_answer_is_remembered_so_the_same_folder_is_never_paid_for_twice(tmp_path):
    cache = tmp_path / "cache.json"
    first = identifier_answering(answer(chosen_asin="B002V5GLQ4", confidence="high"), cache_path=str(cache))
    first.identify(CRYPTIC, [Candidate.from_audible_product(WELL)])

    second = identifier_answering(cache_path=str(cache))  # would fail if asked: it has no answers
    result = second.identify(CRYPTIC, [Candidate.from_audible_product(WELL)])

    assert result.chosen_asin == "B002V5GLQ4"
    assert second._client.messages.calls == []


def test_a_refusal_or_empty_answer_is_no_answer():
    identifier = identifier_answering(None)

    assert identifier.identify(CRYPTIC, []) is None


def test_a_rejected_key_switches_ai_matching_off_for_the_run():
    anthropic = pytest.importorskip("anthropic")
    error = anthropic.AuthenticationError.__new__(anthropic.AuthenticationError)
    identifier = identifier_answering(error)

    assert identifier.identify(CRYPTIC, []) is None
    assert identifier.available is False


def test_without_a_key_ai_matching_is_unavailable(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    assert BookIdentifier().available is False


def test_blank_and_surplus_search_queries_are_dropped():
    result = Identification(search_queries=["a", " ", "b", "c", "d"])

    assert result.search_queries == ["a", "b", "c"]


# ------------------------- the plugin's use of both tiers ------------------------- #


@pytest.fixture(scope="module")
def shared_plugin():
    # The plugin registers its tag fields on a Beets class when it is created, which can only happen once
    return Audible()


@pytest.fixture
def plugin(shared_plugin, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    shared_plugin._identifier = None
    shared_plugin.config["ai_match"] = True
    return shared_plugin


def searches_returning(monkeypatch, results: dict) -> list:
    """Stands in for Audible's search. `results` maps a search's title or keywords to its products."""
    made = []

    def fake(search, region, num_results=10):
        made.append(search)
        return {"products": results.get(search.get("title") or search.get("keywords"), [])}

    monkeypatch.setattr(audible_module, "search_audible_products", fake)
    return made


def test_a_readable_folder_name_is_settled_without_the_model(plugin, monkeypatch):
    searches_returning(monkeypatch, {"Brandon Sanderson The Well of Ascension": [WELL_SPANISH, WELL]})
    plugin._identifier = identifier_answering()  # no answers: asking it would fail
    evidence = Evidence(folder="Brandon_Sanderson.-.The.Well.of.Ascension.[64k]", duration_sec=1736 * 60, file_count=2)

    verdict = plugin.identify_book(evidence, "us")

    assert verdict.asin == "B002V5GLQ4"
    assert plugin._identifier._client.messages.calls == []


def test_a_cryptic_name_is_deciphered_by_the_model_then_checked_against_audible(plugin, monkeypatch):
    made = searches_returning(monkeypatch, {"The Well of Ascension": [WELL_SPANISH, WELL]})
    plugin._identifier = identifier_answering(answer())

    verdict = plugin.identify_book(CRYPTIC, "us")

    assert verdict.asin == "B002V5GLQ4"
    assert "the model read the name as 'The Well of Ascension'" in verdict.reason
    assert {"title": "The Well of Ascension", "author": "Brandon Sanderson"} in made
    assert len(plugin._identifier._client.messages.calls) == 1


def test_the_model_picks_between_candidates_the_names_cannot_separate(plugin, monkeypatch):
    searches_returning(monkeypatch, {"brndn sndrsn mb02 woa": [WELL_SPANISH, WELL]})
    plugin._identifier = identifier_answering(answer(chosen_asin="B002V5GLQ4", confidence="high"))

    verdict = plugin.identify_book(CRYPTIC, "us")

    assert verdict.asin == "B002V5GLQ4"
    assert "picked by the model" in verdict.reason


def test_a_confident_model_pick_of_the_wrong_length_is_not_applied(plugin, monkeypatch):
    searches_returning(monkeypatch, {"brndn sndrsn mb02 woa": [WELL_SPANISH, WELL]})
    plugin._identifier = identifier_answering(answer(chosen_asin="841734764X", confidence="high", title=""))

    verdict = plugin.identify_book(CRYPTIC, "us")

    assert not verdict.confident
    assert "length" in verdict.reason


def test_with_ai_matching_off_a_cryptic_name_is_left_for_the_user(plugin, monkeypatch):
    searches_returning(monkeypatch, {})
    plugin.config["ai_match"] = False

    verdict = plugin.identify_book(CRYPTIC, "us")

    assert not verdict.confident


def test_an_asin_in_the_folder_name_is_looked_up_directly(plugin, monkeypatch):
    made = searches_returning(monkeypatch, {})
    monkeypatch.setattr(audible_module, "get_audible_product", lambda asin, region: {**WELL, "asin": asin})
    evidence = Evidence(folder="woa [B002V5GLQ4]", duration_sec=1736 * 60)

    verdict = plugin.identify_book(evidence, "us")

    assert verdict.asin == "B002V5GLQ4"
    assert made == []
