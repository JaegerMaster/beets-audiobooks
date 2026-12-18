"""Tests for filling in the empty tags of a book imported as it is."""

import shutil
import subprocess

import pytest
from beets.library import Item

from beetsplug import asis

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def make_quicktime_m4b(path, tags: dict) -> str:
    """An M4B written in QuickTime style: ffprobe sees its tags, Beets' mediafile does not."""
    metadata = [arg for key, value in tags.items() for arg in ("-metadata", f"{key}={value}")]
    command = ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=2", "-c:a", "aac", *metadata]
    subprocess.run([*command, "-f", "mov", str(path)], check=True)
    return str(path)


def item_at(path, **fields) -> Item:
    return Item(path=str(path).encode(), **fields)


@needs_ffmpeg
def test_quicktime_tags_beets_cannot_read_are_found_with_ffprobe(tmp_path):
    path = make_quicktime_m4b(
        tmp_path / "book.m4b",
        {"title": "The Art of Christmas", "artist": "Jane Lovering", "album": "The Art of Christmas", "date": "2019"},
    )
    assert Item.from_path(path).artist == ""  # what Beets reads by itself

    tags = asis.read_container_tags(path, shutil.which("ffprobe"))

    assert tags["artist"] == "Jane Lovering"
    assert tags["album"] == "The Art of Christmas"


@needs_ffmpeg
def test_empty_fields_are_filled_from_the_container_and_a_file_name_title_is_replaced(tmp_path):
    path = make_quicktime_m4b(
        tmp_path / "The Art of Christmas by Jane Lovering.m4b",
        {"title": "The Art of Christmas", "artist": "Jane Lovering", "album": "The Art of Christmas", "date": "2019"},
    )
    # What fromfilename leaves: the file's name as its title, nothing else
    item = item_at(path, title="The Art of Christmas by Jane Lovering")

    filled = asis.fill_from_container(item, asis.read_container_tags(path, shutil.which("ffprobe")))

    assert (item.title, item.artist, item.albumartist, item.album, item.year) == (
        "The Art of Christmas",
        "Jane Lovering",
        "Jane Lovering",
        "The Art of Christmas",
        2019,
    )
    assert set(filled) == {"title", "artist", "albumartist", "album", "year"}


def test_tags_beets_did_read_are_never_changed(tmp_path):
    item = item_at(tmp_path / "01.m4b", title="Chapter 1", artist="Real Author", album="Real Book", year=2001)

    asis.fill_from_container(
        item, {"title": "Other", "artist": "Someone Else", "album": "Other Book", "date": "1999", "genre": "Romance"}
    )

    assert (item.title, item.artist, item.album, item.year) == ("Chapter 1", "Real Author", "Real Book", 2001)
    assert item.genre == "Romance"  # it was empty


def test_no_ffprobe_means_no_container_tags(tmp_path):
    assert asis.read_container_tags(str(tmp_path / "missing.m4b"), None) == {}
    assert asis.read_container_tags(str(tmp_path / "missing.m4b"), shutil.which("ffprobe") or "/bin/false") == {}


def test_a_lone_file_named_title_by_author_in_a_folder_of_the_same_name_gives_both(tmp_path):
    folder = tmp_path / "The Art of Christmas by Jane Lovering"
    item = item_at(folder / "The Art of Christmas by Jane Lovering.m4b", title="The Art of Christmas by Jane Lovering")

    reading = asis.single_file_reading([item])
    filled = asis.fill_from_names([item], *reading)

    assert (item.title, item.album, item.artist, item.albumartist) == (
        "The Art of Christmas",
        "The Art of Christmas",
        "Jane Lovering",
        "Jane Lovering",
    )
    assert filled == ["album", "albumartist", "artist", "title"]


def test_a_by_in_a_file_name_is_not_trusted_when_the_folder_says_something_else(tmp_path):
    item = item_at(tmp_path / "Oldies" / "Stand by Me.mp3", title="Stand by Me")

    assert asis.single_file_reading([item]) is None


def test_names_only_fill_what_is_empty_and_leave_the_titles_of_several_files(tmp_path):
    items = [
        item_at(tmp_path / "Book" / "01.mp3", title="Part 1", artist="Known Author"),
        item_at(tmp_path / "Book" / "02.mp3", title="Part 2", artist="Known Author"),
    ]

    asis.fill_from_names(items, "The Book", "Name Author")

    assert [(i.title, i.album, i.artist, i.albumartist) for i in items] == [
        ("Part 1", "The Book", "Known Author", "Name Author"),
        ("Part 2", "The Book", "Known Author", "Name Author"),
    ]


def test_a_title_that_is_just_title_by_author_becomes_the_title(tmp_path):
    folder = tmp_path / "Jane Lovering - The Art of Christmas"
    item = item_at(folder / "nb2myEgUVJ0UchU_1797554102.m4b", title="The Art of Christmas by Jane Lovering")

    asis.fill_from_names([item], "The Art of Christmas", "Jane Lovering")

    assert (item.title, item.album, item.albumartist) == (
        "The Art of Christmas",
        "The Art of Christmas",
        "Jane Lovering",
    )


def test_a_title_of_its_own_is_kept_when_the_names_give_another_book(tmp_path):
    item = item_at(tmp_path / "Book" / "01.m4b", title="Stand by Me")

    asis.fill_from_names([item], "Stand", "Me Myself")

    assert item.title == "Stand by Me"


@needs_ffmpeg
def test_guesses_from_the_file_name_give_way_and_come_back_only_where_nothing_better_is_found(tmp_path):
    path = make_quicktime_m4b(tmp_path / "tmp - 52187.m4b", {"title": "The Art of Christmas by Jane Lovering"})
    # What fromfilename makes of "tmp - 52187"
    item = item_at(path, title="52187", artist="tmp", genre="Romance")

    guesses = asis.drop_file_name_guesses(item)
    assert (item.title, item.artist, item.genre) == ("", "", "Romance")

    asis.fill_from_container(item, asis.read_container_tags(path, shutil.which("ffprobe")))
    asis.restore_guesses(item, guesses)

    assert (item.title, item.artist) == ("The Art of Christmas by Jane Lovering", "tmp")


@needs_ffmpeg
def test_tags_the_file_holds_are_not_taken_for_guesses(tmp_path):
    path = tmp_path / "01.m4b"
    tags = ["-metadata", "title=Chapter 1", "-metadata", "artist=Real Author"]
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=2", "-c:a", "aac", *tags, str(path)],
        check=True,
    )
    item = item_at(path, title="Chapter 1", artist="Real Author")

    assert asis.drop_file_name_guesses(item) == {}
    assert (item.title, item.artist) == ("Chapter 1", "Real Author")
