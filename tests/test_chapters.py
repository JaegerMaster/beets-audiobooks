import pathlib
import shutil
import socket
import subprocess
from contextlib import suppress
from types import SimpleNamespace

import pytest
from mutagen.id3 import ID3, TALB
from mutagen.oggopus import OggOpus

from beetsplug import chapters
from beetsplug.chapters import Mark, choose_marks, marks_from_files, marks_from_offsets

FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg is not installed")

MINUTE = 60_000


def chapter(start_min: float, title: str) -> SimpleNamespace:
    return SimpleNamespace(start_offset_ms=int(start_min * MINUTE), title=title)


THREE_CHAPTERS = [chapter(0, "Opening Credits"), chapter(1, "Chapter 1"), chapter(31, "Chapter 2")]


# ------------------------------ where the marks go ------------------------------ #


def test_a_single_file_of_the_catalogues_length_gets_the_catalogues_chapters():
    marks, how = choose_marks(THREE_CHAPTERS, [60 * MINUTE], ["book"], 60 * MINUTE + 4000)

    assert marks == [Mark(0, "Opening Credits"), Mark(MINUTE, "Chapter 1"), Mark(31 * MINUTE, "Chapter 2")]
    assert "catalogue" in how


def test_a_single_file_of_another_length_is_left_alone_because_the_positions_would_be_wrong():
    marks, how = choose_marks(THREE_CHAPTERS, [50 * MINUTE], ["book"], 60 * MINUTE)

    assert marks == []
    assert "50 min" in how
    assert "60 min" in how


def test_one_file_per_chapter_puts_the_marks_where_the_files_begin_with_the_catalogues_titles():
    # The files are a little off the catalogue's offsets, as a different encoding is
    lengths = [MINUTE + 300, 30 * MINUTE - 200, 29 * MINUTE]
    marks, how = choose_marks(THREE_CHAPTERS, lengths, ["01", "02", "03"], 60 * MINUTE)

    assert marks == [Mark(0, "Opening Credits"), Mark(MINUTE + 300, "Chapter 1"), Mark(31 * MINUTE + 100, "Chapter 2")]
    assert how == "one file per chapter"


def test_files_that_do_not_follow_the_chapters_use_the_catalogues_positions_when_the_length_agrees():
    marks, _ = choose_marks(THREE_CHAPTERS, [20 * MINUTE] * 3, ["a", "b", "c"], 60 * MINUTE)
    assert [m.title for m in marks] == ["Opening Credits", "Chapter 1", "Chapter 2"]

    marks, _ = choose_marks(THREE_CHAPTERS, [15 * MINUTE] * 4, ["a", "b", "c", "d"], 60 * MINUTE)
    assert [m.start_ms for m in marks] == [0, MINUTE, 31 * MINUTE]


def test_a_book_with_no_catalogue_chapters_gets_one_chapter_per_file():
    marks, how = choose_marks([], [10 * MINUTE, 12 * MINUTE], ["Part One", ""], 22 * MINUTE)

    assert marks == [Mark(0, "Part One"), Mark(10 * MINUTE, "Chapter 2")]
    assert "one chapter per file" in how


def test_several_files_of_another_edition_get_one_chapter_per_file_named_after_the_files():
    marks, _ = choose_marks(THREE_CHAPTERS, [25 * MINUTE, 25 * MINUTE], ["Side A", "Side B"], 60 * MINUTE)

    assert marks == [Mark(0, "Side A"), Mark(25 * MINUTE, "Side B")]


def test_a_single_file_with_no_catalogue_chapters_gets_none():
    marks, how = choose_marks([], [60 * MINUTE], ["book"], 60 * MINUTE)

    assert marks == []
    assert "only one file" in how


def test_chapters_starting_past_the_end_of_the_audio_are_dropped():
    marks = marks_from_offsets([*THREE_CHAPTERS, chapter(61, "Chapter 3")], 60 * MINUTE)

    assert [m.title for m in marks] == ["Opening Credits", "Chapter 1", "Chapter 2"]


def test_marks_from_files_run_end_to_end():
    assert marks_from_files([1000, 2000, 3000], ["a", "b", "c"]) == [Mark(0, "a"), Mark(1000, "b"), Mark(3000, "c")]


# ------------------------------ real files ------------------------------ #

MARKS = [Mark(0, "Opening = Credits"), Mark(2000, "Chapter 1; The Start"), Mark(5000, "Chapter 2")]


def make_audio(path, seconds: int, codec: list[str], tags: dict | None = None) -> str:
    metadata = [arg for key, value in (tags or {}).items() for arg in ("-metadata", f"{key}={value}")]
    source = ["-f", "lavfi", "-i", f"sine=frequency=220:sample_rate=48000:duration={seconds}"]
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", *source, *codec, *metadata, str(path)], check=True)
    return str(path)


def read_chapters(path: str) -> list[tuple[int, str]]:
    probe = [shutil.which("ffprobe"), "-v", "error", "-show_entries", "chapter=start_time:chapter_tags=title"]
    out = subprocess.run([*probe, "-of", "csv=p=0", path], stdout=subprocess.PIPE, check=True).stdout.decode()
    return [(round(float(line.split(",", 1)[0]) * 1000), line.split(",", 1)[1]) for line in out.splitlines() if line]


@needs_ffmpeg
def test_mp3_marks_are_written_into_the_tags_and_other_tags_survive(tmp_path):
    path = make_audio(tmp_path / "book.mp3", 8, ["-c:a", "libmp3lame", "-b:a", "32k"], {"title": "A Book"})

    chapters.write_marks(path, MARKS, 8000, FFMPEG)

    assert read_chapters(path) == [(m.start_ms, m.title) for m in MARKS]
    assert ID3(path)["TIT2"].text == ["A Book"]
    assert [frame.end_time for frame in sorted(ID3(path).getall("CHAP"), key=lambda f: f.start_time)] == [
        2000,
        5000,
        8000,
    ]


@needs_ffmpeg
def test_mp3_chapters_stay_in_order_when_the_tags_are_rewritten(tmp_path):
    # Mutagen stores frames shortest first; titles of every length must still come out in playing order
    path = make_audio(tmp_path / "book.mp3", 8, ["-c:a", "libmp3lame", "-b:a", "32k"])
    marks = [
        Mark(0, "A Very Long Opening Title"),
        Mark(1000, "\u0915\u092b\u0928"),
        Mark(2000, "II"),
        Mark(3000, "Chapter 4"),
    ]
    chapters.write_marks(path, marks, 8000, FFMPEG)

    for version in (4, 3, 4):
        tags = ID3(path)
        tags["TALB"] = TALB(encoding=3, text=["Rewritten"])
        tags.save(path, v2_version=version)

    assert read_chapters(path) == [(m.start_ms, m.title) for m in marks]


@needs_ffmpeg
def test_writing_marks_again_replaces_the_old_ones(tmp_path):
    path = make_audio(tmp_path / "book.mp3", 8, ["-c:a", "libmp3lame", "-b:a", "32k"])
    chapters.write_marks(path, MARKS, 8000, FFMPEG)

    chapters.write_marks(path, MARKS[:2], 8000, FFMPEG)

    assert chapters.count_marks(path) == 2


@needs_ffmpeg
def test_opus_marks_replace_the_ones_a_downloader_left_behind(tmp_path):
    path = make_audio(tmp_path / "book.opus", 8, ["-c:a", "libopus", "-b:a", "24k"], {"title": "A Book"})
    stale = OggOpus(path)
    stale["CHAPTER000"] = ["00:00:00.000"]
    stale["CHAPTER000NAME"] = ["001"]
    stale["CHAPTER007"] = ["00:00:07.000"]
    stale["CHAPTER007NAME"] = ["008"]
    stale.save()

    chapters.write_marks(path, MARKS, 8000, FFMPEG)

    opus = OggOpus(path)
    assert opus["CHAPTER001"] == ["00:00:02.000"]
    assert opus["CHAPTER001NAME"] == ["Chapter 1; The Start"]
    assert "chapter007" not in opus
    assert chapters.count_marks(path) == 3
    assert opus["title"] == ["A Book"]


@needs_ffmpeg
def test_m4b_marks_are_written_without_losing_tags_and_old_marks_are_replaced(tmp_path):
    path = make_audio(tmp_path / "book.m4b", 8, ["-c:a", "aac", "-b:a", "32k"], {"title": "A Book"})
    chapters.write_marks(path, [Mark(0, "001"), Mark(4000, "002")], 8000, FFMPEG)

    chapters.write_marks(path, MARKS, 8000, FFMPEG)

    assert read_chapters(path) == [(m.start_ms, m.title) for m in MARKS]
    tags = subprocess.run(
        [shutil.which("ffprobe"), "-v", "error", "-show_entries", "format_tags=title", "-of", "csv=p=0", path],
        stdout=subprocess.PIPE,
        check=True,
    )
    assert tags.stdout.decode().strip() == "A Book"


@needs_ffmpeg
@pytest.mark.parametrize(("name", "codec"), [("mp3", ["-c:a", "libmp3lame", "-b:a", "32k"]), ("m4b", ["-c:a", "aac"])])
def test_files_are_joined_end_to_end_without_their_old_tags(tmp_path, name, codec):
    parts = [make_audio(tmp_path / f"it's part {n}.{name}", 3, codec, {"title": f"Part {n}"}) for n in (1, 2, 3)]
    merged = str(tmp_path / f"merged.{name}")

    chapters.merge_files(FFMPEG, parts, merged)

    out = subprocess.run(
        [
            shutil.which("ffprobe"),
            "-v",
            "error",
            "-show_entries",
            "format=duration:format_tags=title",
            "-of",
            "csv=p=0",
            merged,
        ],
        stdout=subprocess.PIPE,
        check=True,
    )
    duration, *title = out.stdout.decode().strip().split(",")
    assert 8.8 < float(duration) < 9.3
    assert not any(title)


@needs_ffmpeg
def test_an_m4b_is_finished_as_a_copy_and_only_then_takes_the_originals_place(tmp_path):
    # Something watching the folder must never find the file marked but not yet finished
    path = make_audio(tmp_path / "book.m4b", 8, ["-c:a", "aac", "-b:a", "32k"])
    seen = {}

    def finish(copy):
        seen["copy_marks"] = chapters.count_marks(copy, shutil.which("ffprobe"))
        seen["original_marks"] = chapters.count_marks(path, shutil.which("ffprobe"))
        seen["copy_is_separate"] = copy != path

    chapters.write_marks(path, MARKS, 8000, FFMPEG, before_replace=finish)

    assert seen == {"copy_marks": 3, "original_marks": 0, "copy_is_separate": True}
    assert chapters.count_marks(path, shutil.which("ffprobe")) == 3
    assert [p.name for p in tmp_path.iterdir()] == ["book.m4b"]


@needs_ffmpeg
def test_an_m4b_moved_away_mid_way_is_not_put_back_as_a_second_copy(tmp_path):
    path = make_audio(tmp_path / "book.m4b", 8, ["-c:a", "aac", "-b:a", "32k"])
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    def watcher_takes_the_file(copy):
        shutil.move(path, elsewhere / "book.m4b")

    with pytest.raises(chapters.ChapterError, match="moved away"):
        chapters.write_marks(path, MARKS, 8000, FFMPEG, before_replace=watcher_takes_the_file)

    assert [p.name for p in tmp_path.iterdir()] == ["elsewhere"]


def test_files_being_worked_on_are_kept_looking_unfinished(tmp_path, monkeypatch):
    import os
    import time

    monkeypatch.setattr(chapters, "KEEP_FRESH_INTERVAL_SEC", 0.02)
    book = tmp_path / "book.mp3"
    book.write_bytes(b"audio")
    os.utime(book, (1_000_000, 1_000_000))

    with chapters.kept_fresh([str(book), str(tmp_path / "already gone.mp3")]):
        time.sleep(0.2)

    assert book.stat().st_mtime > 1_000_000
    assert book.read_bytes() == b"audio"


def test_an_unsupported_format_is_refused(tmp_path):
    with pytest.raises(chapters.ChapterError):
        chapters.write_marks(str(tmp_path / "book.flac"), MARKS, 8000, FFMPEG)


@needs_ffmpeg
def test_an_m4b_can_be_rewritten_outside_the_folder_it_lives_in(tmp_path):
    # A program watching the library folder then never sees the half-written copy
    library, work = tmp_path / "library", tmp_path / "work"
    library.mkdir()
    work.mkdir()
    path = make_audio(library / "book.m4b", 8, ["-c:a", "aac", "-b:a", "32k"])
    seen = {}

    def finish(copy):
        seen["copy_folder"] = str(pathlib.Path(copy).parent)
        seen["library"] = [p.name for p in library.iterdir()]

    chapters.write_marks(path, MARKS, 8000, FFMPEG, before_replace=finish, workdir=str(work))

    assert seen == {"copy_folder": str(work), "library": ["book.m4b"]}
    assert chapters.count_marks(path, shutil.which("ffprobe")) == 3
    assert list(work.iterdir()) == []


@needs_ffmpeg
def test_an_mp3_with_more_chapters_than_one_table_of_contents_holds_keeps_them_all(tmp_path):
    # An ID3 table of contents lists 255 chapters at most, and some books have more
    path = make_audio(tmp_path / "book.mp3", 30, ["-c:a", "libmp3lame", "-b:a", "32k"])
    marks = [Mark(index * 100, f"Chapter {index + 1}") for index in range(271)]

    chapters.write_marks(path, marks, 30000, FFMPEG)

    written = read_chapters(path)
    assert len(written) == 271
    assert [title for _, title in written] == [mark.title for mark in marks]
    tables = {frame.element_id: frame.child_element_ids for frame in ID3(path).getall("CTOC")}
    assert tables["toc"] == ["toc1", "toc2"]
    assert (len(tables["toc1"]), len(tables["toc2"])) == (255, 16)


def test_a_file_name_with_a_line_break_is_not_written_into_the_list_ffmpeg_reads(tmp_path):
    # Each line of that list is an instruction to ffmpeg, so such a name could add its own
    with pytest.raises(chapters.ChapterError, match="line break"):
        chapters.merge_files(
            "ffmpeg", [str(tmp_path / "one.mp3"), str(tmp_path / "two\nfile '/etc/passwd'.mp3")], "out"
        )


@needs_ffmpeg
def test_a_playlist_posing_as_an_audio_file_cannot_make_ffmpeg_use_the_network(tmp_path):
    # A downloaded "book" may hold anything. ffmpeg goes by content, and would follow a playlist's links
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(1.5)
        address = f"http://127.0.0.1:{server.getsockname()[1]}/part.ts"
        fake = tmp_path / "book.mp3"
        fake.write_text(f"#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:10,\n{address}\n#EXT-X-ENDLIST\n")
        real = make_audio(tmp_path / "real.mp3", 2, ["-c:a", "libmp3lame", "-b:a", "32k"])

        with suppress(chapters.ChapterError):  # ffmpeg may also just leave the file out
            chapters.merge_files(FFMPEG, [real, str(fake)], str(tmp_path / "joined.mp3"))

        with pytest.raises(TimeoutError):
            server.accept()


def test_files_that_all_share_one_title_are_numbered():
    marks, _ = chapters.choose_marks([], [1000, 2000, 3000], ["Seeds of Murder"] * 3, 0)
    assert [m.title for m in marks] == ["Part 1", "Part 2", "Part 3"]
