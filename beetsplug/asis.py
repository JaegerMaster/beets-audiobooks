"""
Filling in the empty tags of a book that is imported as it is ("Use as-is").

Beets reads a file's tags with mediafile, which does not see every way a tag can be stored:
an M4B written in QuickTime style keeps its title, author and album where ffprobe and
Audiobookshelf find them but mediafile does not. Such a book reaches the library named after
its file, with no author or album. Here the tags Beets missed are taken from ffprobe, and
whatever is still missing from the names of the file and folder. A tag Beets did read is never
changed.
"""

import json
import os
import pathlib
import re
import subprocess

import mediafile

from .chapters import _LOCAL_FILES_ONLY
from .matching import clean_name

# Container tag names, as ffprobe reports them in lower case, for each Beets field, best first
CONTAINER_TAGS = {
    "title": ("title",),
    "artist": ("artist", "album_artist"),
    "albumartist": ("album_artist", "artist"),
    "album": ("album",),
    "composer": ("composer",),
    "genre": ("genre",),
    "comments": ("description", "comment"),
}
# Fields fromfilename may fill from a file's name
GUESSABLE_FIELDS = ("title", "artist")


def read_container_tags(path: str, ffprobe: str | None) -> dict[str, str]:
    """The tags ffprobe sees in a file's container, keyed in lower case, or nothing if it cannot tell."""
    if not ffprobe:
        return {}
    try:
        result = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                *_LOCAL_FILES_ONLY,
                "-show_entries",
                "format_tags",
                "-of",
                "json",
                os.path.abspath(path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=60,
        )
        tags = json.loads(result.stdout.decode(errors="replace")).get("format", {}).get("tags", {})
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    return {str(k).lower(): str(v).strip() for k, v in tags.items() if str(v).strip()}


def has_placeholder_title(item) -> bool:
    """True when an item has no title of its own: none at all, or only its file name (as fromfilename gives)."""
    return not item.title or item.title == pathlib.Path(os.fsdecode(item.path)).stem


def fill_from_container(item, tags: dict[str, str]) -> list[str]:
    """Fills the empty fields of `item` from its container tags. Returns the fields filled."""
    filled = []
    for field, names in CONTAINER_TAGS.items():
        value = next((tags[name] for name in names if tags.get(name)), None)
        if not value:
            continue
        empty = has_placeholder_title(item) if field == "title" else not item.get(field)
        if empty:
            item[field] = value
            filled.append(field)
    if not item.year:
        year = re.match(r"\s*(\d{4})", tags.get("date") or tags.get("year") or "")
        if year and int(year.group(1)) > 0:
            item.year = int(year.group(1))
            filled.append("year")
    return filled


def single_file_reading(items) -> tuple[str, str] | None:
    """
    "Title by Author" read from a lone file whose folder bears the same name, or None.

    A title can have a "by" of its own ("Stand by Me"), so this is only trusted when the folder
    was named after the file, which is how a download of one file usually arrives.
    """
    if len(items) != 1:
        return None
    path = pathlib.Path(os.fsdecode(items[0].path))
    stem = clean_name(path.stem)
    if clean_name(path.parent.name).casefold() != stem.casefold():
        return None
    title, by, author = stem.rpartition(" by ")
    return (title.strip(), author.strip()) if by and title.strip() and author.strip() else None


def names_title_and_author(text: str, title: str, author: str) -> bool:
    """True when `text` is just "Title by Author" for this book, as a lone file's title tag often reads."""
    return clean_name(text or "").casefold() == clean_name(f"{title} by {author}").casefold()


def drop_file_name_guesses(item) -> dict[str, str]:
    """
    Empties the fields the file itself does not hold, and returns what they held.

    The fromfilename plugin fills an empty title (and artist) from the file's name before this
    plugin sees the book; a download's name such as "tmp - 52187" is not worth keeping over the
    tags ffprobe finds or the book's folder name. The guesses are put back with `restore_guesses`
    for whatever nothing better is found for.
    """
    try:
        held = mediafile.MediaFile(os.fsdecode(item.path))
    except Exception:
        return {}
    guesses = {}
    for field in GUESSABLE_FIELDS:
        if item.get(field) and not getattr(held, field, None):
            guesses[field] = item[field]
            item[field] = ""
    return guesses


def restore_guesses(item, guesses: dict[str, str]) -> None:
    """Puts back the file-name guesses for the fields that are still empty."""
    for field, value in guesses.items():
        if not item.get(field):
            item[field] = value


def fill_from_names(items, title: str, author: str) -> list[str]:
    """Fills an untagged book's empty album and author from the names it was read from. Returns the fields filled."""
    filled = set()
    for item in items:
        if not item.album:
            item.album = title
            filled.add("album")
        for field in ("albumartist", "artist"):
            if not item.get(field):
                item[field] = author
                filled.add(field)
        if len(items) == 1 and (has_placeholder_title(item) or names_title_and_author(item.title, title, author)):
            item.title = title
            filled.add("title")
    return sorted(filled)
