"""Tests for working out which book a folder of files is."""

import pytest

from beetsplug.matching import (
    Candidate,
    Evidence,
    accept_ai_choice,
    build_queries,
    clean_name,
    duration_fit,
    find_asin,
    judge,
    read_names,
    title_similarity,
)

NOISE_OF_WAR = Candidate(
    asin="B07X1MD5ZG",
    title="The Noise of War (A Tale of Ancient Rome)",
    subtitle="The Sertorius Scrolls, Book 2",
    authors=["Vincent B. Davis II"],
    narrators=["Joshua Saxon"],
    runtime_min=525,
)
NOISE_WAR = Candidate(asin="B0GQCN2TXH", title="The Noise War", authors=["JJ Green"], runtime_min=107)


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    [
        (
            "Brandon_Sanderson.-.The.Well.of.Ascension.(Unabridged).[64kbps].mp3",
            "Brandon Sanderson - The Well of Ascension",
        ),
        ("vincent_b_davis.noise.of.war.64k", "vincent b davis noise of war"),
        ("Mistborn 02 - The Well of Ascension (2009) {mp3 128k}", "Mistborn 02 - The Well of Ascension"),
        ("The Hobbit (Unabridged) CD 3", "The Hobbit"),
        ("Dune.Book.8.5.m4b", "Dune Book 8.5"),
        ("Project Hail Mary [Audiobook] [VBR]", "Project Hail Mary"),
        ("Equal Rites (Discworld)", "Equal Rites Discworld"),
        ("  __The__Martian__  ", "The Martian"),
    ],
)
def test_names_are_cleaned_to_the_words_a_person_would_read(raw, cleaned):
    assert clean_name(raw) == cleaned


def test_an_asin_is_found_in_a_folder_name():
    assert find_asin(["The Noise of War [B07X1MD5ZG]", "01.mp3"]) == "B07X1MD5ZG"


def test_no_asin_is_reported_when_two_different_ones_appear():
    assert find_asin(["B07X1MD5ZG", "B002V5GLQ4"]) is None


def test_a_longer_word_that_merely_contains_an_asin_shape_is_ignored():
    assert find_asin(["XB07X1MD5ZG9", "track01"]) is None


@pytest.mark.parametrize(
    ("local_min", "runtime_min", "fit"),
    [(525, 525, "match"), (523, 525, "match"), (1700, 1736, "close"), (300, 525, "mismatch"), (0, 525, "unknown")],
)
def test_duration_fit(local_min, runtime_min, fit):
    assert duration_fit(local_min * 60, runtime_min) == fit


def test_a_title_inside_a_longer_folder_name_is_a_full_match():
    assert title_similarity("The Noise of War", "vincent b davis noise of war") == 1.0


def test_a_different_title_is_not_a_match():
    assert title_similarity("The Well of Ascension", "vincent b davis noise of war") < 0.6


def test_tags_are_searched_as_title_and_author_before_anything_else():
    queries = build_queries(
        Evidence(album="The_Well_of_Ascension (Unabridged)", artist="Brandon Sanderson", folder="x")
    )

    assert queries[0] == {"title": "The Well of Ascension", "author": "Brandon Sanderson"}


def test_an_author_dash_title_folder_is_tried_both_ways_round():
    queries = build_queries(Evidence(folder="Brandon Sanderson - The Well of Ascension", file_count=3))

    assert queries[0] == {"keywords": "Brandon Sanderson The Well of Ascension"}
    assert {"title": "The Well of Ascension", "author": "Brandon Sanderson"} in queries
    assert {"title": "Brandon Sanderson", "author": "The Well of Ascension"} in queries


def test_a_single_file_is_searched_by_its_own_name_too():
    queries = build_queries(Evidence(folder="incoming", file_names=["01 - Project.Hail.Mary.m4b"], file_count=1))

    assert {"keywords": "Project Hail Mary"} in queries


def test_untagged_files_are_matched_on_folder_name_and_length():
    evidence = Evidence(folder="vincent_b_davis.noise.of.war.64k", file_names=["01.mp3"], duration_sec=524.7 * 60)

    verdict = judge([NOISE_WAR, NOISE_OF_WAR], evidence)

    assert verdict.asin == "B07X1MD5ZG"


def test_the_right_title_at_the_wrong_length_is_not_matched():
    # An abridgement, or one part of several
    evidence = Evidence(folder="The Noise of War", duration_sec=200 * 60)

    assert not judge([NOISE_OF_WAR], evidence).confident


def test_the_right_length_under_the_wrong_title_is_not_matched():
    evidence = Evidence(folder="brndn_sndrsn.mb02.woa", duration_sec=525 * 60)

    assert not judge([NOISE_OF_WAR], evidence).confident


def test_files_of_unknown_length_are_not_matched_on_the_title_alone():
    assert not judge([NOISE_OF_WAR], Evidence(folder="The Noise of War")).confident


def test_two_recordings_of_one_book_are_left_undecided():
    other = Candidate(asin="B000000001", title="The Noise of War", narrators=["Someone Else"], runtime_min=527)
    evidence = Evidence(folder="The Noise of War", duration_sec=526 * 60)

    verdict = judge([NOISE_OF_WAR, other], evidence)

    assert not verdict.confident
    assert "several candidates" in verdict.reason


def test_a_narrator_named_in_the_files_settles_two_recordings():
    other = Candidate(asin="B000000001", title="The Noise of War", narrators=["Someone Else"], runtime_min=527)
    evidence = Evidence(folder="The Noise of War - read by Joshua Saxon", duration_sec=526 * 60)

    assert judge([NOISE_OF_WAR, other], evidence).asin == "B07X1MD5ZG"


def test_a_model_pick_is_accepted_when_it_is_sure_and_the_length_agrees():
    evidence = Evidence(folder="vbd.ss02", duration_sec=525 * 60)

    assert accept_ai_choice("B07X1MD5ZG", "high", [NOISE_OF_WAR], evidence).asin == "B07X1MD5ZG"


@pytest.mark.parametrize(
    ("asin", "confidence", "minutes"),
    [
        ("B07X1MD5ZG", "medium", 525),  # not sure
        ("B07X1MD5ZG", "high", 300),  # length disagrees
        ("B07X1MD5ZG", "high", 0),  # length unknown
        ("B0INVENTED", "high", 525),  # not a book Audible returned
        (None, "high", 525),  # no pick
    ],
)
def test_a_model_pick_is_refused_otherwise(asin, confidence, minutes):
    evidence = Evidence(folder="vbd.ss02", duration_sec=minutes * 60)

    assert not accept_ai_choice(asin, confidence, [NOISE_OF_WAR], evidence).confident


def test_without_a_length_the_title_author_and_narrator_together_are_enough():
    evidence = Evidence(folder="The Noise of War - Vincent Davis - read by Joshua Saxon")

    verdict = judge([NOISE_OF_WAR], evidence)

    assert verdict.asin == "B07X1MD5ZG"
    assert "author and narrator" in verdict.reason


@pytest.mark.parametrize("folder", ["The Noise of War - Vincent Davis", "The Noise of War - read by Joshua Saxon"])
def test_without_a_length_a_missing_author_or_narrator_leaves_it_undecided(folder):
    assert not judge([NOISE_OF_WAR], Evidence(folder=folder)).confident


def test_names_never_outweigh_a_length_that_disagrees():
    evidence = Evidence(folder="The Noise of War - Vincent Davis - read by Joshua Saxon", duration_sec=200 * 60)

    assert not judge([NOISE_OF_WAR], evidence).confident


@pytest.mark.parametrize(
    ("evidence", "names"),
    [
        # A single file whose only tag is "Title by Author", in an "Author - Title" folder
        (
            Evidence(folder="Sara Sheffield - a soft place to heal", titles=["a soft place to heal by Sara Sheffield"]),
            ("a soft place to heal", "Sara Sheffield"),
        ),
        # The tag is believed over the folder's first dash, which would cut this title in two
        (
            Evidence(
                folder="Hermon Tesfay - 50 Cent - 50 Laws of Petty",
                titles=["50 Cent - 50 Laws of Petty by Hermon Tesfay"],
            ),
            ("50 Cent - 50 Laws of Petty", "Hermon Tesfay"),
        ),
        (Evidence(folder="anything", album="Wretch", artist="Jeremy Wagner"), ("Wretch", "Jeremy Wagner")),
        (Evidence(folder="Jeremy_Wagner__-__Wretch_"), ("Wretch", "Jeremy Wagner")),
        # A "by" inside a title is not an author unless the folder names that author too
        (Evidence(folder="Stand by Me", titles=["Stand by Me"]), None),
        (Evidence(folder="wavdJKNncLjoIX7_1796676298"), None),
        # A leading track or series number is not an author
        (Evidence(folder="04 - No Tomorrow"), None),
    ],
)
def test_title_and_author_are_read_from_the_names_alone(evidence, names):
    assert read_names(evidence) == names


def test_files_are_paired_with_tracks_by_name_not_by_likeness():
    from types import SimpleNamespace

    from beetsplug.audible import in_file_order

    files = [SimpleNamespace(path=f"/b/{n} Seeds of Murder.mp3".encode()) for n in ("10", "2", "33", "1", "8")]
    tracks = [SimpleNamespace(medium=1, index=i) for i in (3, 1, 5, 2, 4)]
    pairs = in_file_order(files, tracks)
    assert [(f.path.decode()[3:5].strip(), t.index) for f, t in pairs] == [
        ("1", 1),
        ("2", 2),
        ("8", 3),
        ("10", 4),
        ("33", 5),
    ]
