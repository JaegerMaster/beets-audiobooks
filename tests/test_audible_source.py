"""Tests for reading book metadata straight from Audible's API.

The payloads are trimmed copies of real responses from api.audible.com.
"""

import json
from urllib.error import HTTPError

import pytest

from beetsplug import api
from beetsplug.book import Book, BookChapters

# GET /1.0/catalog/products/B002V5GLQ4
WELL_OF_ASCENSION = {
    "asin": "B002V5GLQ4",
    "title": "The Well of Ascension",
    "subtitle": "Book Two of Mistborn",
    "authors": [{"asin": "B001IGFHW6", "name": "Brandon Sanderson"}],
    "narrators": [{"name": "Michael Kramer"}],
    "publisher_name": "Macmillan Audio",
    "release_date": "2009-03-09",
    "issue_date": "2009-03-09",
    "runtime_length_min": 1736,
    "format_type": "unabridged",
    "language": "english",
    # The shared universe is listed first and has no position
    "series": [
        {"asin": "B0DMXTJ8WH", "sequence": "", "title": "The Cosmere", "url": "/pd/The-Cosmere-Audiobook/B0DMXTJ8WH"},
        {
            "asin": "B006K1P698",
            "sequence": "2",
            "title": "The Mistborn Saga",
            "url": "/pd/The-Mistborn-Saga-Audiobook/B006K1P698",
        },
    ],
    "publication_name": "The Mistborn Saga",
    "product_images": {
        "1024": "https://m.media-amazon.com/images/I/91TsNrk0iQL._SL1024_.jpg",
        "500": "https://m.media-amazon.com/images/I/51dIuQBEZLL._SL500_.jpg",
    },
    # Two ladders sharing their first two rungs
    "category_ladders": [
        {
            "ladder": [
                {"id": "18580606011", "name": "Science Fiction & Fantasy"},
                {"id": "18580607011", "name": "Fantasy"},
                {"id": "18580608011", "name": "Action & Adventure"},
            ],
            "root": "Genres",
        },
        {
            "ladder": [
                {"id": "18580606011", "name": "Science Fiction & Fantasy"},
                {"id": "18580607011", "name": "Fantasy"},
                {"id": "18580615011", "name": "Epic"},
            ],
            "root": "Genres",
        },
    ],
    "merchandising_summary": "<p>The impossible has been accomplished. The Lord Ruler &amp; his empire...</p>",
    "publisher_summary": "<p><b>From #1 <i>New York Times</i> bestselling author</b><br /><br />The impossible.</p>",
}

# GET /1.0/content/B08G9PRS1K/metadata?response_groups=chapter_info
CHAPTER_INFO = {
    "content_metadata": {
        "chapter_info": {
            "brandIntroDurationMs": 0,
            "brandOutroDurationMs": 0,
            "chapters": [
                {"length_ms": 11264, "start_offset_ms": 0, "start_offset_sec": 0, "title": "Opening Credits"},
                {"length_ms": 5909, "start_offset_ms": 11264, "start_offset_sec": 11, "title": "Dedication"},
                {"length_ms": 2203908, "start_offset_ms": 17173, "start_offset_sec": 17, "title": "Chapter 1"},
            ],
            "is_accurate": True,
            "runtime_length_ms": 2221081,
            "runtime_length_sec": 2221,
        }
    }
}


def test_book_fields_are_read_from_an_audible_product():
    book = Book.from_audible_product(WELL_OF_ASCENSION, "us")

    assert book.asin == "B002V5GLQ4"
    assert book.title == "The Well of Ascension"
    assert book.subtitle == "Book Two of Mistborn"
    assert [(a.asin, a.name) for a in book.authors] == [("B001IGFHW6", "Brandon Sanderson")]
    assert [n.name for n in book.narrators] == ["Michael Kramer"]
    assert book.publisher == "Macmillan Audio"
    assert book.release_date == "2009-03-09"
    assert book.runtime_length_min == 1736
    assert book.format_type == "unabridged"
    assert book.language == "English"
    assert book.region == "us"
    assert book.description == "The impossible has been accomplished. The Lord Ruler & his empire..."
    assert book.summary_html == WELL_OF_ASCENSION["publisher_summary"]
    assert "**From #1 *New York Times* bestselling author**" in book.summary_markdown


def test_series_named_by_publication_name_wins_over_the_first_one_listed():
    series = Book.from_audible_product(WELL_OF_ASCENSION, "us").series

    assert (series.asin, series.name, series.position) == ("B006K1P698", "The Mistborn Saga", "2")


def test_series_with_a_position_wins_when_there_is_no_publication_name():
    product = {**WELL_OF_ASCENSION, "publication_name": None}

    series = Book.from_audible_product(product, "us").series

    assert (series.name, series.position) == ("The Mistborn Saga", "2")


def test_series_without_any_position_is_still_reported():
    product = {**WELL_OF_ASCENSION, "publication_name": None, "series": WELL_OF_ASCENSION["series"][:1]}

    series = Book.from_audible_product(product, "us").series

    assert (series.name, series.position) == ("The Cosmere", None)


@pytest.mark.parametrize(
    ("sequence", "position"),
    [("8.5", "8.5"), ("1-5", "1-5"), ("Book 3", "3"), ("\uff11", "1"), ("上", None), ("", None)],
)
def test_series_position_is_reduced_to_its_number(sequence, position):
    product = {
        **WELL_OF_ASCENSION,
        "publication_name": None,
        "series": [{"asin": "X", "title": "S", "sequence": sequence}],
    }

    assert Book.from_audible_product(product, "jp").series.position == position


def test_first_rung_of_each_category_ladder_is_a_genre_and_the_rest_are_tags():
    book = Book.from_audible_product(WELL_OF_ASCENSION, "us")

    assert [g.name for g in book.genres] == ["Science Fiction & Fantasy"]
    assert [t.name for t in book.tags] == ["Fantasy", "Action & Adventure", "Epic"]


def test_cover_is_the_largest_image_with_its_size_suffix_removed():
    book = Book.from_audible_product(WELL_OF_ASCENSION, "us")

    assert book.image_url == "https://m.media-amazon.com/images/I/91TsNrk0iQL.jpg"


def test_a_product_with_only_an_asin_and_title_still_parses():
    # What Audible sends for a podcast: most keys are null or missing altogether
    book = Book.from_audible_product({"asin": "B08JKMHBDM", "title": "A Podcast", "publisher_name": None}, "in")

    assert book.authors == []
    assert book.narrators == []
    assert book.genres == []
    assert book.series is None
    assert book.image_url is None
    assert book.publisher == ""
    assert book.release_date == ""
    assert book.runtime_length_min == 0
    assert book.summary_markdown == ""


def test_chapters_are_read_from_audible_chapter_info():
    chapters = BookChapters.from_audible_chapter_info("B08G9PRS1K", CHAPTER_INFO)

    assert chapters.asin == "B08G9PRS1K"
    assert chapters.is_accurate is True
    assert chapters.runtime_length_ms == 2221081
    assert [(c.title, c.start_offset_ms, c.length_ms) for c in chapters.chapters] == [
        ("Opening Credits", 0, 11264),
        ("Dedication", 11264, 5909),
        ("Chapter 1", 17173, 2203908),
    ]


def _fake_requests(monkeypatch, handler):
    urls = []

    def fake(url):
        urls.append(url)
        return handler(url)

    monkeypatch.setattr(api, "make_request", fake)
    return urls


def test_get_book_info_asks_audible_and_never_audnex_by_default(monkeypatch):
    def handler(url):
        if "/content/" in url:
            return json.dumps(CHAPTER_INFO).encode()
        return json.dumps({"product": WELL_OF_ASCENSION}).encode()

    urls = _fake_requests(monkeypatch, handler)

    book, chapters = api.get_book_info("B002V5GLQ4", "uk")

    assert book.title == "The Well of Ascension"
    assert book.region == "uk"
    assert len(chapters.chapters) == 3
    assert urls[0].startswith("https://api.audible.co.uk/1.0/catalog/products/B002V5GLQ4?")
    assert urls[1] == "https://api.audible.co.uk/1.0/content/B002V5GLQ4/metadata?response_groups=chapter_info"
    assert not any("audnex" in u for u in urls)


def test_a_book_without_chapter_data_is_kept(monkeypatch):
    def handler(url):
        if "/content/" in url:
            # Audible's answer for a podcast
            raise HTTPError(url, 400, "Bad Request", None, None)
        return json.dumps({"product": WELL_OF_ASCENSION}).encode()

    _fake_requests(monkeypatch, handler)

    book, chapters = api.get_book_info("B002V5GLQ4", "us")

    assert book.title == "The Well of Ascension"
    assert chapters.chapters == []
    assert chapters.is_accurate is False
    assert chapters.runtime_length_sec == 1736 * 60


def test_a_book_audible_does_not_know_still_raises(monkeypatch):
    def handler(url):
        raise HTTPError(url, 404, "Not Found", None, None)

    _fake_requests(monkeypatch, handler)

    with pytest.raises(HTTPError):
        api.get_book_info("B000000000", "us")


def test_audnex_is_still_available_as_a_source(monkeypatch):
    urls = _fake_requests(monkeypatch, lambda url: (_ for _ in ()).throw(HTTPError(url, 404, "Not Found", None, None)))

    with pytest.raises(HTTPError):
        api.get_book_info("B002V5GLQ4", "us", source="audnex")

    assert urls == ["https://api.audnex.us/books/B002V5GLQ4?region=us&update=1"]


def test_only_https_urls_are_fetched():
    # Cover URLs come out of API responses, and urllib would open a local file just as readily
    with pytest.raises(ValueError, match="only https"):
        api.make_request("file:///etc/passwd")
    with pytest.raises(ValueError, match="only https"):
        api.make_request("http://example.com/cover.jpg")


def test_a_refused_url_is_shown_without_its_query_which_can_hold_an_api_key():
    with pytest.raises(ValueError, match="only https") as error:
        api.make_request("ftp://example.com/search?key=SECRET")
    assert "SECRET" not in str(error.value)


def test_a_book_id_cannot_change_where_a_request_goes():
    # Ids are read from file tags, which anyone may have written
    assert api._path_part("B07X1MD5ZG") == "B07X1MD5ZG"
    assert api._path_part("../../other?x=1#y") == "..%2F..%2Fother%3Fx%3D1%23y"
