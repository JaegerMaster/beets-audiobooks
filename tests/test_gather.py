"""Books whose parts each sit in a folder of their own are found from the folders' names and gathered."""

import pytest

from beetsplug.gather import Book, describe_missing, find_books, gather, part_folders


@pytest.mark.parametrize(
    ("parts", "book"),
    [
        (["01 A Nose for Mischief", "02 A Nose for Mischief"], "A Nose for Mischief"),
        (["01 - Dales of the Unexpected", "02 - Dales of the Unexpected"], "Dales of the Unexpected"),
        (["All Out of Leeds - 01", "All Out of Leeds - 02"], "All Out of Leeds"),
        (["A Crimson Warning-Part01", "A Crimson Warning-Part02"], "A Crimson Warning"),
        (
            ["Tears of Pearl--A Novel of Suspense-Part01", "Tears of Pearl--A Novel of Suspense-Part03"],
            "Tears of Pearl--A Novel of Suspense",
        ),
        # The total after "of" is not a part number, and a code inside the name stays
        (
            ["Tasha Alexander - LE03 A Fatal Waltz 01 of 02", "Tasha Alexander - LE03 A Fatal Waltz 02 of 02"],
            "Tasha Alexander - LE03 A Fatal Waltz",
        ),
        # A code holding the number at the very start is dropped whole
        (
            [
                "TASV01-50 Tasha Alexander - In the Shadow of Vesuvius",
                "TASV02-50 Tasha Alexander - In the Shadow of Vesuvius",
            ],
            "Tasha Alexander - In the Shadow of Vesuvius",
        ),
        (
            ["00a A Whisker of Suspicion", "00b A Whisker of Suspicion", "01 A Whisker of Suspicion"],
            "A Whisker of Suspicion",
        ),
    ],
)
def test_a_book_is_named_by_what_its_part_folders_share(parts, book):
    (found,) = find_books(parts)
    assert found.name == book
    assert found.parts == parts


def test_a_series_number_does_not_merge_two_books_or_split_one():
    names = [
        f"{part:02d} - Kim M. Watt - Gobbelino London PI {book:02d} - Title" for book in (1, 2) for part in (1, 2, 3)
    ]
    books = find_books(names)
    assert [(b.name, len(b.parts)) for b in books] == [
        ("Kim M. Watt - Gobbelino London PI 01 - Title", 3),
        ("Kim M. Watt - Gobbelino London PI 02 - Title", 3),
    ]


def test_parts_are_listed_in_playing_order_and_gaps_are_reported():
    (book,) = find_books([f"All Out of Leeds - {n}" for n in (10, 2, 1, 4)])
    assert book.parts == [
        "All Out of Leeds - 1",
        "All Out of Leeds - 2",
        "All Out of Leeds - 4",
        "All Out of Leeds - 10",
    ]
    assert book.missing == [3, 5, 6, 7, 8, 9]
    assert describe_missing(book.missing) == "no part 3, 5, 6, 7, 8, 9"


def test_folders_that_are_not_parts_are_left_out():
    assert (
        find_books(["Beverly Jenkins - A Christmas to Remember", "Jenny Colgan - The Christmas Bookshop", "1984"]) == []
    )


def _tree(root, layout):
    for folder, files in layout.items():
        (root / folder).mkdir(parents=True)
        for name in files:
            (root / folder / name).write_bytes(b"x")


def test_only_folders_holding_one_audio_file_count_as_parts(tmp_path):
    _tree(
        tmp_path,
        {
            "01 Book": ["01 Book.mp3"],
            "02 Book": ["02 Book.mp3", "cover.jpg"],
            "03 Book": [],  # an empty folder is a gap, not a part
            "04 Book": ["a.mp3", "b.mp3"],  # already a book of its own
            "05 Book/inner": ["x.mp3"],
            ".hidden 06 Book": ["06.mp3"],
        },
    )
    assert sorted(part_folders(str(tmp_path))) == ["01 Book", "02 Book"]


def test_gathering_moves_the_files_and_removes_the_emptied_folders(tmp_path):
    _tree(tmp_path, {"01 Book": ["01 Book.mp3"], "02 Book": ["02 Book.mp3", "cover.jpg"]})
    left = gather(str(tmp_path), Book(name="Book", parts=["01 Book", "02 Book"]))
    assert left == []
    assert sorted(p.name for p in (tmp_path / "Book").iterdir()) == ["01 Book.mp3", "02 Book.mp3", "cover.jpg"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Book"]


def test_gathering_never_overwrites_a_file(tmp_path):
    _tree(tmp_path, {"Book": ["cover.jpg"], "01 Book": ["01 Book.mp3", "cover.jpg"]})
    (tmp_path / "Book" / "cover.jpg").write_bytes(b"kept")
    left = gather(str(tmp_path), Book(name="Book", parts=["01 Book"]))
    assert left == [str(tmp_path / "01 Book" / "cover.jpg")]
    assert (tmp_path / "Book" / "cover.jpg").read_bytes() == b"kept"
    assert (tmp_path / "Book" / "01 Book.mp3").exists()
    assert (tmp_path / "01 Book" / "cover.jpg").exists()
