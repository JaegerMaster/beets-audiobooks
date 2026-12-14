"""
Gathers a book whose parts each sit in a folder of their own into one folder.

Some downloads arrive as `01 Title/01 Title.mp3`, `02 Title/02 Title.mp3` and so on. Beets
imports a folder as a book, so each part is taken for a book a few minutes long, matches nothing,
and can never be joined with the others. Nothing here looks anything up: the folders' names are
compared with each other, and the ones that differ only in a number are parts of one book.
"""

import os
import re
import shutil
from dataclasses import dataclass, field

from natsort import natsorted

AUDIO_EXTENSIONS = (".mp3", ".m4b", ".m4a", ".mp4", ".aac", ".opus", ".ogg", ".oga", ".flac", ".wma", ".wav")

# A number as it appears in a name, with the letter of "00a" and "00b" when one follows
_NUMBER = re.compile(r"\d+(?:[A-Za-z](?![A-Za-z0-9]))?")
# What stands before a part's number without being part of the book's name: "Title-Part01"
_PART_WORD = r"(?:part|pt|chapter|chap|ch|track|disc|disk|cd)"
_BEFORE_NUMBER = re.compile(rf"(?i)(?:[\s\-_.#(\[]+|^){_PART_WORD}?[\s\-_.#]*$")
# "01 of 02"
_OF_TOTAL = re.compile(r"(?i)^\s*of\s*\d+")
# Parts longer than this on average are more likely whole books that share a name: "Dune 1", "Dune 2"
LONG_PART_SEC = 3 * 3600
# The most numbers a missing-parts report spells out
_MOST_MISSING_SHOWN = 12


@dataclass
class Book:
    """One book found in parts: the folder it should be in, and the folders its parts are in now."""

    name: str
    parts: list[str]  # folder names, in playing order
    missing: list[int] = field(default_factory=list)  # part numbers the run skips


def _book_name(name: str, number: re.Match) -> str:
    """A part folder's name without the part's number."""
    before, after = name[: number.start()], name[number.end() :]
    after = _OF_TOTAL.sub("", after)
    if " " not in before.strip() and not re.search(r"[\s\-_]", before):
        # The number is in the first word, which is a code and no part of the title: "TASV01-50 Author - Title"
        after = re.sub(r"^\S*", "", after) if before else after
        before = ""
    else:
        before = _BEFORE_NUMBER.sub("", before)
    joined = f"{before} {after}" if before and after.strip(" -_.") else before + after
    return re.sub(r"\s+", " ", joined).strip(" -_.,")


def find_books(names: list[str], gathered: dict[str, str] | None = None) -> list[Book]:
    """
    Sorts folder names into books, where several names differ only in one number.

    `gathered` maps the names of parts that are already together in a folder to that folder
    (see `gathered_parts`), so that a part which turns up later joins the rest of its book.

    A name can hold more than one number ("03 - Series 02 - Title"). The part's number is the
    one that, taken away, leaves the fewest different names: taking away the series number
    instead would make every chapter a book of its own.
    """
    gathered = {part: folder for part, folder in (gathered or {}).items() if part not in names}
    alike: dict[str, list[str]] = {}
    for name in [*names, *gathered]:
        alike.setdefault(_NUMBER.sub("\0", name).casefold(), []).append(name)

    books = []
    for group in alike.values():
        numbers = {name: list(_NUMBER.finditer(name)) for name in group}
        count = len(next(iter(numbers.values())))
        if len(group) < 2 or not count:
            continue
        best = None
        for position in range(count):
            shelves: dict[tuple, list[str]] = {}
            for name in group:
                rest = tuple(m.group().casefold() for i, m in enumerate(numbers[name]) if i != position)
                shelves.setdefault(rest, []).append(name)
            values = [[numbers[n][position].group().casefold() for n in shelf] for shelf in shelves.values()]
            if any(len(set(v)) != len(v) for v in values):
                continue  # two parts with the same number: this is not the number that counts the parts
            if best is None or len(shelves) < len(best[1]):
                best = (position, shelves)
        if best is None:
            continue
        position, shelves = best
        for shelf in shelves.values():
            if len(shelf) < 2:
                continue
            parts = natsorted(n for n in shelf if n not in gathered)
            homes = {gathered[n] for n in shelf if n in gathered}
            if not parts or len(homes) > 1:
                continue
            # Parts already together decide where the rest go, whatever that folder is called
            name = homes.pop() if homes else _book_name(parts[0], numbers[parts[0]][position])
            if not name or name.startswith("."):
                continue
            present = {int(re.match(r"\d+", numbers[n][position].group()).group()) for n in shelf}
            run = range(min(present), max(present) + 1)
            missing = [n for n in run if n not in present] if len(run) < 10000 else []
            books.append(Book(name=name, parts=parts, missing=missing))
    return natsorted(books, key=lambda b: b.name)


def part_folders(directory: str) -> list[str]:
    """The folders in `directory` that hold exactly one audio file, no folders, and are no links."""
    found = []
    for entry in os.scandir(directory):
        if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
            continue
        inside = list(os.scandir(entry.path))
        if any(e.is_dir(follow_symlinks=False) for e in inside):
            continue
        if sum(e.name.lower().endswith(AUDIO_EXTENSIONS) for e in inside) == 1:
            found.append(entry.name)
    return found


def gathered_parts(directory: str) -> dict[str, str]:
    """The audio files of folders that already hold several, by name without extension, with their folder."""
    found = {}
    for entry in os.scandir(directory):
        if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=False):
            continue
        inside = list(os.scandir(entry.path))
        audio = [e.name for e in inside if e.name.lower().endswith(AUDIO_EXTENSIONS)]
        if len(audio) > 1 and not any(e.is_dir(follow_symlinks=False) for e in inside):
            found.update({os.path.splitext(name)[0]: entry.name for name in audio})
    return found


def describe_missing(missing: list[int]) -> str:
    if not missing:
        return ""
    shown = ", ".join(str(n) for n in missing[:_MOST_MISSING_SHOWN])
    more = f" and {len(missing) - _MOST_MISSING_SHOWN} more" if len(missing) > _MOST_MISSING_SHOWN else ""
    return f"no part {shown}{more}"


def gather(directory: str, book: Book) -> list[str]:
    """
    Moves the files of a book's part folders into one folder named after the book.

    Nothing is ever overwritten: a file whose name is already taken stays where it is, and so
    does its folder. Returns the paths that were left behind for that reason.
    """
    target = os.path.join(directory, book.name)
    os.makedirs(target, exist_ok=True)
    left = []
    for part in book.parts:
        folder = os.path.join(directory, part)
        if os.path.realpath(folder) == os.path.realpath(target):
            continue
        for entry in list(os.scandir(folder)):
            destination = os.path.join(target, entry.name)
            if os.path.lexists(destination):
                left.append(entry.path)
                continue
            shutil.move(entry.path, destination)
        if not os.listdir(folder):
            os.rmdir(folder)
    return left
