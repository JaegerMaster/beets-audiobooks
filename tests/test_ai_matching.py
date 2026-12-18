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
            "source": "audible",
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
    shared_plugin.config["storytel"] = True
    shared_plugin.storytel_books.clear()
    for remembered in (shared_plugin.original_tags, shared_plugin.name_readings, shared_plugin.auto_matches):
        remembered.clear()
    # Nothing here may reach the network: Storytel finds nothing unless a test says otherwise
    monkeypatch.setattr(audible_module, "search_storytel", lambda title, locale="en": [])
    return shared_plugin


def searches_returning(monkeypatch, results: dict, region: str = "us") -> list:
    """
    Stands in for Audible's search. `results` maps a search's title or keywords to its products,
    and only `region` has them: every other region finds nothing.
    """
    made = []

    def fake(search, search_region, num_results=10):
        made.append({**search, "region": search_region} if search_region != "us" else search)
        if search_region != region:
            return {"products": []}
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


def test_an_asin_is_looked_up_in_the_region_that_actually_has_the_book(plugin, monkeypatch):
    # Audible answers for a book it does not sell in a region with a product that is only an ASIN
    searches_returning(monkeypatch, {})
    asked = []

    def product(asin, region):
        asked.append(region)
        return {**WELL, "asin": asin} if region == "uk" else {"asin": asin, "is_vvab": False}

    monkeypatch.setattr(audible_module, "get_audible_product", product)
    evidence = Evidence(folder="woa", album="B002V5GLQ4", duration_sec=1736 * 60)

    verdict = plugin.identify_book(evidence, ["us", "uk", "ca"])

    assert verdict.asin == "B002V5GLQ4"
    assert verdict.candidate.region == "uk"
    assert asked == ["us", "uk"]


def test_a_book_of_another_length_keeps_its_own_length_when_its_tracks_are_taken_from_the_files(plugin):
    from types import SimpleNamespace

    from beets.autotag.hooks import AlbumInfo, TrackInfo

    from beetsplug.book import BookChapters

    item = SimpleNamespace(path=b"/books/x/book.mp3", title="book", length=2153 * 60)

    def info(asin):
        tracks = [TrackInfo(title=f"Chapter {n}", index=n, length=600) for n in (1, 2, 3)]
        return AlbumInfo(tracks=tracks, album="X", album_id=asin)

    plugin.book_chapters["SHORTER"] = BookChapters.unavailable("SHORTER", 1758)
    plugin.book_chapters["SAME"] = BookChapters.unavailable("SAME", 2152)
    shorter, same = info("SHORTER"), info("SAME")

    plugin.maybe_align_tracks_with_items(shorter, [item])
    plugin.maybe_align_tracks_with_items(same, [item])

    # Beets compares a track's length with its file's: only the right book may come out equal
    assert round(shorter.tracks[0].length / 60) == 1758
    assert same.tracks[0].length == item.length


# ------------------------- other regions and other catalogues ------------------------- #

# One entry of Storytel's search results for "Kafan", trimmed
KAFAN = {
    "abook": {
        "description": "A story by Premchand.",
        "isbn": "9789353371913",
        "length": 1179000,
        "narrators": [{"id": 113400, "name": "Vinod Sharma"}],
        "publisher": {"id": 955, "name": "Storyside IN"},
        "releaseDateFormat": "2018-10-12",
    },
    "book": {
        "abridged": 0,
        "authors": [{"id": 56353, "name": "Premchand"}],
        "category": {"id": 9, "title": "Classics"},
        "consumableId": "312751",
        "language": {"isoValue": "hi", "name": "Hindi"},
        "largeCover": "/images/320x320/0000624067.jpg",
        "name": "Kafan",
        "series": [],
        "seriesOrder": 0,
    },
    "shareUrl": "https://www.storytel.com/in/en/books/kafan-312751",
}
KAFAN_FILES = Evidence(folder="Kafan", file_names=["Kafan.mp3"], duration_sec=1179, file_count=1)


def test_a_book_missing_from_the_first_region_is_found_in_the_next(plugin, monkeypatch):
    made = searches_returning(monkeypatch, {"Brandon Sanderson The Well of Ascension": [WELL]}, region="uk")
    evidence = Evidence(folder="Brandon Sanderson - The Well of Ascension", duration_sec=1736 * 60, file_count=2)

    verdict = plugin.identify_book(evidence, ["us", "uk", "ca"])

    assert (verdict.asin, verdict.candidate.region) == ("B002V5GLQ4", "uk")
    assert not any(search.get("region") == "ca" for search in made)


def test_later_regions_are_not_asked_once_the_first_has_the_book(plugin, monkeypatch):
    made = searches_returning(monkeypatch, {"Brandon Sanderson The Well of Ascension": [WELL]})
    evidence = Evidence(folder="Brandon Sanderson - The Well of Ascension", duration_sec=1736 * 60, file_count=2)

    verdict = plugin.identify_book(evidence, ["us", "uk"])

    assert verdict.candidate.region == "us"
    assert not any("region" in search for search in made)


def test_regions_are_the_configured_one_then_the_fallbacks_without_repeats(plugin):
    plugin.config["region"] = "us"
    plugin.config["fallback_regions"] = ["uk", "us", "ca", "nowhere"]
    item = SimpleNamespace(keys=lambda computed=True: [], album_url=None)

    assert plugin.regions_for(item) == ["us", "uk", "ca"]


def test_a_book_on_no_audible_region_is_found_on_storytel(plugin, monkeypatch):
    searches_returning(monkeypatch, {})
    monkeypatch.setattr(
        audible_module, "search_storytel", lambda title, locale="en": [KAFAN] if title == "Kafan" else []
    )

    verdict = plugin.identify_book(KAFAN_FILES, ["us", "uk"])

    assert verdict.asin == "storytel-312751"
    assert verdict.candidate.source == "storytel"


def test_a_storytel_book_is_tagged_from_storytel_without_an_asin(plugin, monkeypatch):
    searches_returning(monkeypatch, {})
    monkeypatch.setattr(audible_module, "search_storytel", lambda title, locale="en": [KAFAN])
    verdict = plugin.identify_book(KAFAN_FILES, ["us"])

    info = plugin.get_album_info(verdict.asin, verdict.candidate.region)

    assert (info.album, info.artist, info.label, info.year) == ("Kafan", "Premchand", "Storyside IN", 2018)
    assert info.asin is None
    assert info.album_url == "https://www.storytel.com/in/en/books/kafan-312751"
    assert info.cover_url == "https://www.storytel.com/images/320x320/0000624067.jpg"
    assert info.genres == ["Classics"]
    assert info.tracks[0].composers == ["Vinod Sharma"]


def test_a_storytel_book_is_shown_as_coming_from_storytel_at_no_cost_to_its_score(plugin, monkeypatch):
    from beets import metadata_plugins

    searches_returning(monkeypatch, {})
    monkeypatch.setattr(audible_module, "search_storytel", lambda title, locale="en": [KAFAN])
    verdict = plugin.identify_book(KAFAN_FILES, ["us"])

    info = plugin.get_album_info(verdict.asin, "us")

    assert info.data_source == "Storytel"
    assert all(track.data_source == "Storytel" for track in info.tracks)
    # A name no plugin answers to costs Beets' default penalty, which would stop the match applying itself,
    # so Storytel is charged whatever the user set for this plugin (the readme's 0.0)
    monkeypatch.setitem(plugin.__dict__, "data_source_mismatch_penalty", 0.0)
    assert metadata_plugins.get_penalty("Storytel") == 0.0
    assert metadata_plugins.get_penalty("Somewhere Else") == 0.5


def test_storytel_is_not_asked_when_switched_off(plugin, monkeypatch):
    searches_returning(monkeypatch, {})
    asked = []
    monkeypatch.setattr(audible_module, "search_storytel", lambda title, locale="en": asked.append(title) or [KAFAN])
    plugin.config["storytel"] = False

    assert not plugin.identify_book(KAFAN_FILES, ["us"]).confident
    assert asked == []


def test_storytel_entries_without_an_audio_edition_are_ignored(monkeypatch):
    from beetsplug import api

    response = {"books": [KAFAN, {**KAFAN, "abook": None}]}
    monkeypatch.setattr(api, "make_request", lambda url: json.dumps(response).encode())

    assert len(api.search_storytel("Kafan")) == 1


# ------------------- a book that could not be identified is searched for by its names ------------------- #

IKIGAI_FOLDER = "/books/Akihiro Hasegawa - This is Ikigai 365"


def untagged_task(*file_names, **tags):
    from beets.library import Item

    items = [
        Item(path=f"{IKIGAI_FOLDER}/{name}".encode(), length=3600.0, title="", artist="", album="", **tags)
        for name in file_names
    ]
    return SimpleNamespace(is_album=True, items=items)


def failing_identification(plugin, monkeypatch, model_answer=None):
    from beetsplug.matching import Verdict

    def identify(evidence, regions):
        plugin.last_answer = model_answer
        return Verdict(reason="the model did not pick a book")

    monkeypatch.setattr(plugin, "identify_book", identify)


def test_an_unidentified_untagged_book_is_searched_for_by_its_folder_name(plugin, monkeypatch):
    failing_identification(plugin, monkeypatch)
    task = untagged_task("This-is-Ikigai-365.mp3")

    plugin.on_import_task_start(None, task)

    item = task.items[0]
    assert (item.album, item.artist, item.albumartist, item.title) == (
        "This is Ikigai 365",
        "Akihiro Hasegawa",
        "Akihiro Hasegawa",
        "This is Ikigai 365",
    )


def test_the_fromfilename_plugin_no_longer_guesses_over_the_folder_name(plugin, monkeypatch):
    from beetsplug.fromfilename import FromFilenamePlugin

    failing_identification(plugin, monkeypatch)
    task = untagged_task("This-is-Ikigai-365.mp3")

    plugin.on_import_task_start(None, task)
    FromFilenamePlugin().filename_task(task, None)

    assert (task.items[0].artist, task.items[0].title) == ("Akihiro Hasegawa", "This is Ikigai 365")


def test_the_search_uses_the_folder_name_once_the_tags_are_filled(plugin, monkeypatch):
    failing_identification(plugin, monkeypatch)
    task = untagged_task("This-is-Ikigai-365.mp3")
    plugin.on_import_task_start(None, task)
    queries = []
    monkeypatch.setattr(plugin, "get_albums", lambda query, region: queries.append(query) or [])
    plugin.config["tag_from_names"] = True

    item = task.items[0]
    offered = plugin.candidates(task.items, item.artist, item.album, False)

    assert queries[0] == "This is Ikigai 365 Akihiro Hasegawa"
    assert [(a.album, a.artist) for a in offered] == [("This is Ikigai 365", "Akihiro Hasegawa")]


def test_the_folder_name_is_trusted_over_the_models_reading(plugin, monkeypatch):
    from beetsplug.ai import Identification

    failing_identification(plugin, monkeypatch, Identification(title="Ikigai", author="Hector Garcia"))
    task = untagged_task("This-is-Ikigai-365.mp3")

    plugin.on_import_task_start(None, task)

    assert (task.items[0].album, task.items[0].artist) == ("This is Ikigai 365", "Akihiro Hasegawa")


def test_the_models_reading_is_used_when_the_folder_name_gives_no_author(plugin, monkeypatch):
    from beetsplug.ai import Identification

    failing_identification(plugin, monkeypatch, Identification(title="This is Ikigai 365", author="Akihiro Hasegawa"))
    task = untagged_task("This-is-Ikigai-365.mp3")
    for item in task.items:
        item.path = b"/books/ikigai365/This-is-Ikigai-365.mp3"

    plugin.on_import_task_start(None, task)

    assert (task.items[0].album, task.items[0].artist) == ("This is Ikigai 365", "Akihiro Hasegawa")


def test_files_with_an_album_tag_keep_their_own_tags(plugin, monkeypatch):
    failing_identification(plugin, monkeypatch)
    task = untagged_task("01.mp3", "02.mp3")
    for item in task.items:
        item.album, item.artist = "Ikigai Daily", "Someone Else"

    plugin.on_import_task_start(None, task)

    assert {(i.album, i.artist) for i in task.items} == {("Ikigai Daily", "Someone Else")}


def test_only_empty_tags_are_filled_and_titles_of_several_files_are_left_alone(plugin, monkeypatch):
    failing_identification(plugin, monkeypatch)
    task = untagged_task("01.mp3", "02.mp3")
    task.items[0].artist = task.items[1].artist = "A. Hasegawa"

    plugin.on_import_task_start(None, task)

    assert [(i.album, i.artist, i.title) for i in task.items] == [("This is Ikigai 365", "A. Hasegawa", "")] * 2


def test_the_files_own_tags_come_back_when_the_book_is_skipped(plugin, monkeypatch):
    from beets import importer

    failing_identification(plugin, monkeypatch)
    task = untagged_task("This-is-Ikigai-365.mp3")
    plugin.on_import_task_start(None, task)

    task.choice_flag = importer.Action.SKIP
    plugin.on_import_task_choice(None, task)

    item = task.items[0]
    assert (item.album, item.artist, item.albumartist, item.title) == ("", "", "", "")
