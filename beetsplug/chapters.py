"""
Chapter marks: working out where a book's chapters fall in its audio, joining a book's files
into one, and writing the marks into that file.

Nothing here re-encodes audio. Files are joined and rewritten by stream copy, and where the
format allows it (MP3, Opus) only the tags are touched.
"""

import os
import re
import shutil
import subprocess
import tempfile
import threading
from contextlib import contextmanager, suppress
from dataclasses import dataclass

from mutagen.id3 import CHAP, CTOC, ID3, TIT2, CTOCFlags, ID3NoHeaderError
from mutagen.mp4 import MP4
from mutagen.oggopus import OggOpus

MP3_EXTENSIONS = (".mp3",)
OPUS_EXTENSIONS = (".opus",)
MP4_EXTENSIONS = (".m4b", ".m4a", ".mp4")
SUPPORTED_EXTENSIONS = MP3_EXTENSIONS + OPUS_EXTENSIONS + MP4_EXTENSIONS

# Audible's chapter offsets are only used when the audio is the length Audible says it is:
# a different edition has its chapters somewhere else.
OFFSET_TOLERANCE_RATIO = 0.007
OFFSET_TOLERANCE_FLOOR_MS = 150_000
# Joined files may differ from the sum of their parts by this much (encoder padding, rounding)
MERGE_TOLERANCE_RATIO = 0.005
MERGE_TOLERANCE_FLOOR_MS = 5_000

_OPUS_CHAPTER_KEY = re.compile(r"chapter\d{3}(name|url)?", re.IGNORECASE)
_ID3_NO_OFFSET = 0xFFFFFFFF
# Valid in every ID3v2 version, so a rewrite never re-encodes a title and changes its length
_ID3_UTF16 = 1
# How many chapters one ID3 table of contents can list
_ID3_TOC_LIMIT = 255
# The files are whatever was downloaded. One that is really a playlist must not be able to make
# ffmpeg fetch something from the network
_LOCAL_FILES_ONLY = ("-protocol_whitelist", "file")
_CHAPTER_STARTS_AS_CSV = ("-show_entries", "chapter=start_time", "-of", "csv=p=0")


class ChapterError(Exception):
    """A book's files could not be joined, or its chapter marks could not be written."""


@dataclass(frozen=True)
class Mark:
    start_ms: int
    title: str


def extension(path) -> str:
    return os.path.splitext(os.fsdecode(path))[1].lower()


def lengths_agree(actual_ms: int, expected_ms: int, ratio: float, floor_ms: int) -> bool:
    if not actual_ms or not expected_ms:
        return False
    return abs(actual_ms - expected_ms) <= max(floor_ms, expected_ms * ratio)


def marks_from_offsets(chapters, total_ms: int) -> list[Mark]:
    """Marks at the offsets a catalogue gives, dropping any that start beyond the end of the audio."""
    marks = []
    for index, chapter in enumerate(sorted(chapters, key=lambda c: c.start_offset_ms)):
        start = int(chapter.start_offset_ms)
        if total_ms and start >= total_ms:
            break
        if marks and start <= marks[-1].start_ms:
            continue
        marks.append(Mark(start, (chapter.title or "").strip() or f"Chapter {index + 1}"))
    return marks


def marks_from_files(lengths_ms: list[int], titles: list[str]) -> list[Mark]:
    """One mark where each of a book's files begins."""
    marks = []
    start = 0
    for index, (length, title) in enumerate(zip(lengths_ms, titles, strict=True)):
        marks.append(Mark(start, (title or "").strip() or f"Chapter {index + 1}"))
        start += int(length)
    return marks


def choose_marks(chapters, file_lengths_ms: list[int], file_titles: list[str], runtime_ms: int) -> tuple[list, str]:
    """
    Decides where a book's chapter marks go, and says how it decided.

    `chapters` are the catalogue's chapters (possibly none), `file_lengths_ms` and `file_titles`
    describe the book's files in playing order, and `runtime_ms` is the catalogue's length for it.
    """
    total_ms = sum(file_lengths_ms)
    several_files = len(file_lengths_ms) > 1

    if chapters and several_files and len(chapters) == len(file_lengths_ms):
        # One file per chapter: where the files begin is exact, which a catalogue's offsets
        # for a possibly different encoding are not.
        titles = [c.title for c in sorted(chapters, key=lambda c: c.start_offset_ms)]
        return marks_from_files(file_lengths_ms, titles), "one file per chapter"

    if chapters and lengths_agree(total_ms, runtime_ms, OFFSET_TOLERANCE_RATIO, OFFSET_TOLERANCE_FLOOR_MS):
        return marks_from_offsets(chapters, total_ms), "chapter positions from the catalogue"

    if several_files:
        reason = "the catalogue has no chapters for it" if not chapters else "the audio is not the catalogue's length"
        if len(set(file_titles)) == 1:
            # Every file carries the book's title: thirty chapters of one name tell a listener nothing
            file_titles = [f"Part {n}" for n in range(1, len(file_titles) + 1)]
        return marks_from_files(file_lengths_ms, file_titles), f"one chapter per file, since {reason}"

    if not chapters:
        return [], "the catalogue has no chapters for it and there is only one file"
    return [], (
        f"the audio is {total_ms / 60000:.0f} min and the catalogue's edition {runtime_ms / 60000:.0f} min, "
        "so its chapter positions would be wrong"
    )


# ------------------------------ joining files ------------------------------ #

# How often a file being worked on is touched, in seconds
KEEP_FRESH_INTERVAL_SEC = 1.0


@contextmanager
def kept_fresh(paths: list[str]):
    """
    Keeps touching files for as long as the block runs.

    Joining or rewriting a long book takes a while, and all that time the files it is made from
    sit in the library unchanged. To a folder watcher that waits for files to stop changing they
    look finished, and it may move them away mid-way. A fresh modification time says they are not.
    """
    done = threading.Event()

    def touch():
        while not done.wait(KEEP_FRESH_INTERVAL_SEC):
            for path in paths:
                with suppress(OSError):
                    os.utime(path)

    thread = threading.Thread(target=touch, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


def find_tool(configured: str, name: str = "ffmpeg") -> str | None:
    """The path of ffmpeg (or a tool installed beside it), or None if it is not installed."""
    ffmpeg = shutil.which(os.path.expanduser(configured or "ffmpeg"))
    if ffmpeg is None or name == "ffmpeg":
        return ffmpeg
    beside = os.path.join(os.path.dirname(ffmpeg), name)
    return beside if os.access(beside, os.X_OK) else shutil.which(name)


def _run(command: list[str]) -> None:
    result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
    if result.returncode != 0:
        tail = result.stderr.decode(errors="replace").strip().splitlines()[-3:]
        raise ChapterError(f"{os.path.basename(command[0])} failed: {' | '.join(tail)}")


def merge_files(ffmpeg: str, paths: list[str], destination: str) -> None:
    """Joins audio files of one format end to end into `destination`, without re-encoding."""
    paths = [os.path.abspath(path) for path in paths]
    if any("\n" in path or "\r" in path for path in paths):
        # The list ffmpeg reads holds one file per line, so such a name would add lines of its own to it
        raise ChapterError("a file name contains a line break, so the files were not joined")
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as listing:
        for path in paths:
            escaped = path.replace("'", "'\\''")
            listing.write(f"file '{escaped}'\n")
    try:
        source = [*_LOCAL_FILES_ONLY, "-f", "concat", "-safe", "0", "-i", listing.name]
        output = ["-map", "0:a", "-c", "copy", "-map_metadata", "-1", destination]
        with kept_fresh(paths):
            _run([ffmpeg, "-y", "-nostdin", "-loglevel", "error", *source, *output])
    finally:
        os.remove(listing.name)


# ------------------------------ writing marks ------------------------------ #


def write_marks(
    path: str,
    marks: list[Mark],
    total_ms: int,
    ffmpeg: str | None = None,
    before_replace=None,
    workdir: str | None = None,
) -> None:
    """
    Replaces whatever chapter marks `path` has with `marks`.

    An MP4 cannot be marked in place: a marked copy is written in `workdir`, or beside the file
    if none is given, and takes its place. `workdir` has to be on the same filesystem as the file.
    `before_replace`, if given, is called with that copy's path first, so that everything else
    the file needs can be done to the copy. The file at `path` then changes once, and is
    complete when it does, which matters when something else is watching the folder.
    """
    ext = extension(path)
    ffprobe = find_tool(ffmpeg or "", "ffprobe")
    if ext in MP3_EXTENSIONS:
        _write_mp3(path, marks, total_ms)
        _check_written(path, marks, ffprobe)
    elif ext in OPUS_EXTENSIONS:
        _write_opus(path, marks)
        _check_written(path, marks, ffprobe)
    elif ext in MP4_EXTENSIONS:
        if not ffmpeg:
            raise ChapterError("ffmpeg is needed to write chapter marks into this format")
        _write_mp4(path, marks, total_ms, ffmpeg, ffprobe, before_replace, workdir)
    else:
        raise ChapterError(f"chapter marks are not supported for {ext or 'this'} files")


def _check_written(path: str, marks: list[Mark], ffprobe: str | None) -> None:
    written = count_marks(path, ffprobe)
    if written is not None and written != len(marks):
        raise ChapterError(f"wrote {len(marks)} chapter marks but the file reports {written}")


def _ends(marks: list[Mark], total_ms: int) -> list[int]:
    starts = [m.start_ms for m in marks]
    return [*starts[1:], max(total_ms, starts[-1] + 1)] if starts else []


def _write_mp3(path: str, marks: list[Mark], total_ms: int) -> None:
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()
    tags.delall("CHAP")
    tags.delall("CTOC")
    ids = _mp3_chapter_ids(marks)
    if len(ids) > _ID3_TOC_LIMIT:
        # A table of contents holds 255 entries at most, so a longer book gets one per 255
        # chapters and a top-level table that lists those
        groups = [ids[i : i + _ID3_TOC_LIMIT] for i in range(0, len(ids), _ID3_TOC_LIMIT)]
        names = [f"toc{number}" for number in range(1, len(groups) + 1)]
        tags.add(CTOC(element_id="toc", flags=CTOCFlags.TOP_LEVEL | CTOCFlags.ORDERED, child_element_ids=names))
        for name, group in zip(names, groups, strict=True):
            tags.add(CTOC(element_id=name, flags=CTOCFlags.ORDERED, child_element_ids=group))
    elif marks:
        tags.add(CTOC(element_id="toc", flags=CTOCFlags.TOP_LEVEL | CTOCFlags.ORDERED, child_element_ids=ids))
    for element_id, mark, end in zip(ids, marks, _ends(marks, total_ms), strict=True):
        tags.add(
            CHAP(
                element_id=element_id,
                start_time=mark.start_ms,
                end_time=end,
                start_offset=_ID3_NO_OFFSET,
                end_offset=_ID3_NO_OFFSET,
                sub_frames=[TIT2(encoding=_ID3_UTF16, text=[mark.title])],
            )
        )
    tags.save(path, v2_version=3 if tags.version[1] == 3 else 4)


def _mp3_chapter_ids(marks: list[Mark]) -> list[str]:
    """
    Ids that keep an MP3's chapters in order however often its tags are rewritten.

    Mutagen, which Beets writes tags with, stores frames shortest first and then by id, and
    players list chapters in the order they are stored. A chapter frame's length depends on
    its title, so each id is padded until every frame is the same length. The numbered ids
    then decide the order.
    """
    title_sizes = [len(mark.title.encode("utf-16")) for mark in marks]
    longest = max(title_sizes, default=0)
    return [f"ch{index:04d}" + "_" * (longest - size) for index, size in enumerate(title_sizes)]


def _timestamp(ms: int) -> str:
    hours, rest = divmod(max(0, int(ms)), 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def _write_opus(path: str, marks: list[Mark]) -> None:
    opus = OggOpus(path)
    for key in [k for k in opus if _OPUS_CHAPTER_KEY.fullmatch(k)]:
        del opus[key]
    for index, mark in enumerate(marks):
        opus[f"CHAPTER{index:03d}"] = [_timestamp(mark.start_ms)]
        opus[f"CHAPTER{index:03d}NAME"] = [mark.title]
    opus.save()


def _escape_ffmetadata(value: str) -> str:
    return re.sub(r"([=;#\\\n])", r"\\\1", value)


def _write_mp4(
    path: str, marks: list[Mark], total_ms: int, ffmpeg: str, ffprobe: str | None, before_replace, workdir=None
) -> None:
    lines = [";FFMETADATA1"]
    for mark, end in zip(marks, _ends(marks, total_ms), strict=True):
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={mark.start_ms}", f"END={end}"]
        lines.append(f"title={_escape_ffmetadata(mark.title)}")

    path = os.path.abspath(path)
    directory, name = os.path.split(path)
    if workdir and os.stat(workdir).st_dev != os.stat(directory).st_dev:
        workdir = None  # the marked copy is renamed over the original, which needs one filesystem
    rewritten = os.path.join(workdir or directory, f".chapters-{os.getpid()}-{name}")
    with tempfile.NamedTemporaryFile("w", suffix=".ffmeta", delete=False, encoding="utf-8") as metadata:
        metadata.write("\n".join(lines) + "\n")
    try:
        # Audio and cover only: an existing chapter track would otherwise be copied alongside the new one
        streams = ["-map", "0:a", "-map", "0:v?", "-map_metadata", "0", "-map_chapters", "1", "-c", "copy"]
        inputs = [*_LOCAL_FILES_ONLY, "-i", path, *_LOCAL_FILES_ONLY, "-i", metadata.name]
        command = [ffmpeg, "-y", "-nostdin", "-loglevel", "error", *inputs, *streams]
        with kept_fresh([path]):
            _run([*command, "-movflags", "+faststart", rewritten])
            _check_written(rewritten, marks, ffprobe)
            if before_replace:
                before_replace(rewritten)
        if not os.path.exists(path):
            # Putting the marked copy there now would leave two copies of the book in two places
            raise ChapterError(f"{path} was moved away while its chapter marks were being written")
        os.replace(rewritten, path)
    finally:
        os.remove(metadata.name)
        if os.path.exists(rewritten):
            os.remove(rewritten)


def count_marks(path: str, ffprobe: str | None = None) -> int | None:
    """How many chapter marks can be read back from a file, or None if that cannot be told."""
    ext = extension(path)
    try:
        if ext in MP3_EXTENSIONS:
            return len(ID3(path).getall("CHAP"))
        if ext in OPUS_EXTENSIONS:
            return sum(1 for key in OggOpus(path) if re.fullmatch(r"chapter\d{3}", key, re.IGNORECASE))
        if ext in MP4_EXTENSIONS:
            if ffprobe:
                result = subprocess.run(
                    [ffprobe, "-v", "error", *_LOCAL_FILES_ONLY, *_CHAPTER_STARTS_AS_CSV, os.path.abspath(path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    check=True,
                )
                return len(result.stdout.decode().split())
            return len(MP4(path).chapters or [])
    except Exception:
        return None
    return None
