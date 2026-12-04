import re
import unicodedata
from html import unescape

from markdownify import markdownify as md

# This would be much less verbose with dataclasses, only available in Python 3.7+
# Beets has a minimum Python version requirement of 3.6, hence I'm not using dataclasses here


class Author:
    asin: str | None
    name: str

    def __init__(self, asin, name):
        self.asin = asin
        self.name = name


class Genre:
    asin: str
    name: str

    def __init__(self, asin, name):
        self.asin = asin
        self.name = name


class Tag:
    """
    Tags associated with the book, e.g "Action & Adventure", "Epic"
    """

    asin: str
    name: str

    def __init__(self, asin, name):
        self.asin = asin
        self.name = name


class Narrator:
    name: str

    def __init__(self, name):
        self.name = name


class Series:
    asin: str
    name: str
    # Yes, sadly its possible for series to not have a position
    position: str | None  # e.g, "2", "8.5", "1-5"

    def __init__(self, asin, name, position):
        self.asin = asin
        self.name = name
        self.position = position


class Book:
    asin: str
    authors: list[Author]
    description: str
    format_type: str  # e.g, "unabridged"
    genres: list[Genre]  # may be an empty list
    image_url: str
    language: str
    narrators: list[Narrator]
    publisher: str
    release_date: str  # yyyy-mm-dd format
    runtime_length_min: int
    series: Series | None
    subtitle: str | None
    summary_html: str
    summary_markdown: str
    tags: list[Tag]  # may be an empty list
    title: str
    region: str | None
    # Where the book can be found, for books that are not on Audible
    url: str | None = None

    def __init__(
        self,
        asin,
        authors,
        description,
        format_type,
        genres,
        image_url,
        language,
        narrators,
        publisher,
        release_date,
        runtime_length_min,
        series,
        subtitle,
        summary_html,
        summary_markdown,
        tags,
        title,
        region,
    ):
        self.asin = asin
        self.authors = authors
        self.description = description
        self.format_type = format_type
        self.genres = genres
        self.image_url = image_url
        self.language = language.capitalize()
        self.narrators = narrators
        self.publisher = publisher
        self.release_date = release_date
        self.runtime_length_min = runtime_length_min
        self.series = series
        self.subtitle = subtitle
        self.summary_html = summary_html
        self.summary_markdown = summary_markdown
        self.tags = tags
        self.title = title
        self.region = region

    @staticmethod
    def from_audnex_book(b: dict) -> "Book":
        """
        Creates a `Book` from an Audnex book result
        """
        series_primary = b.get("seriesPrimary")
        if series_primary:
            pos = series_primary.get("position")
            if pos:
                match = re.search(r"[\d.\-]+", pos)
                series_position = match.group(0) if match else None
            else:
                series_position = None
            series = Series(asin=series_primary["asin"], name=series_primary["name"], position=series_position)
        else:
            series = None
        summary_html = b["summary"]
        summary_markdown = md(summary_html)
        # Remove blank lines from the start and end, as well as whitespace from each line
        normalized_summary_markdown = "\n".join([line.strip() for line in summary_markdown.strip().splitlines()])
        return Book(
            asin=b["asin"],
            authors=[Author(asin=a.get("asin"), name=a["name"]) for a in b["authors"]],
            description=b["description"],
            format_type=b["formatType"],
            genres=[
                # API response may not contain genre info
                Genre(asin=g["asin"], name=g["name"])
                for g in b.get("genres", [])
                if g["type"] == "genre"
            ],
            image_url=b["image"],
            language=b["language"],
            narrators=[Narrator(name=n["name"]) for n in b["narrators"]],
            publisher=b["publisherName"],
            release_date=b["releaseDate"][:10],  # ignore timestamp from iso8601 string
            runtime_length_min=b["runtimeLengthMin"],
            series=series,
            subtitle=b.get("subtitle"),
            summary_html=summary_html,
            summary_markdown=normalized_summary_markdown,
            tags=[
                # API response may not contain tag info
                Tag(asin=g["asin"], name=g["name"])
                for g in b.get("genres", [])
                if g["type"] == "tag"
            ],
            title=b["title"],
            region=b["region"],
        )

    @staticmethod
    def from_audible_product(p: dict, region: str) -> "Book":
        """
        Creates a `Book` from the `product` object of Audible's /catalog/products/{asin} endpoint

        Audible omits a key, or sends `null`, for anything a product does not have,
        so nothing other than the asin and title is assumed to be present.
        """
        summary_html = p.get("publisher_summary") or ""
        genres = []
        tags = []
        seen = set()
        for ladder in p.get("category_ladders") or []:
            # A ladder runs from the broadest category to the narrowest, e.g.
            # "Science Fiction & Fantasy" > "Science Fiction" > "Space Opera".
            # The first rung is the genre and the rest are tags, which is the split Audnex makes.
            for depth, category in enumerate(ladder.get("ladder") or []):
                if category["id"] in seen:
                    continue
                seen.add(category["id"])
                if depth == 0:
                    genres.append(Genre(asin=category["id"], name=category["name"]))
                else:
                    tags.append(Tag(asin=category["id"], name=category["name"]))
        return Book(
            asin=p["asin"],
            authors=[Author(asin=a.get("asin"), name=a["name"]) for a in p.get("authors") or []],
            description=_html_to_text(p.get("merchandising_summary") or ""),
            format_type=p.get("format_type") or "",
            genres=genres,
            image_url=_pick_image_url(p.get("product_images") or {}),
            language=p.get("language") or "",
            narrators=[Narrator(name=n["name"]) for n in p.get("narrators") or []],
            publisher=p.get("publisher_name") or "",
            release_date=(p.get("release_date") or p.get("issue_date") or "")[:10],
            runtime_length_min=p.get("runtime_length_min") or 0,
            series=_pick_series(p.get("series") or [], p.get("publication_name")),
            subtitle=p.get("subtitle"),
            summary_html=summary_html,
            summary_markdown=_normalize_markdown(md(summary_html)),
            tags=tags,
            title=p["title"],
            region=region,
        )


def book_from_storytel(entry: dict, site: str) -> Book:
    """
    Creates a `Book` from one entry of Storytel's search results that has an audio edition.

    `asin` holds Storytel's own id for the book, prefixed so it can never be taken for an Audible one.
    """
    book, abook = entry["book"], entry["abook"]
    series = book.get("series") or []
    order = book.get("seriesOrder")
    category = book.get("category") or {}
    description = abook.get("description") or ""
    cover = book.get("largeCover") or book.get("cover") or ""
    result = Book(
        asin=f"storytel-{book['consumableId']}",
        authors=[Author(asin=None, name=a["name"]) for a in book.get("authors") or []],
        description=description,
        format_type="abridged" if book.get("abridged") else "unabridged",
        genres=[Genre(asin=str(category.get("id")), name=category["title"])] if category.get("title") else [],
        image_url=f"{site}{cover}" if cover and "nocover" not in cover else None,
        language=(book.get("language") or {}).get("name") or "",
        narrators=[Narrator(name=n["name"]) for n in abook.get("narrators") or []],
        publisher=(abook.get("publisher") or {}).get("name") or "",
        release_date=abook.get("releaseDateFormat") or "",
        runtime_length_min=round((abook.get("length") or 0) / 60000),
        series=Series(asin=None, name=series[0]["name"], position=str(order) if order else None)
        if series and series[0].get("name")
        else None,
        subtitle=None,
        summary_html=description,
        summary_markdown=_normalize_markdown(description),
        tags=[],
        title=book.get("name") or "",
        region=None,
    )
    result.url = entry.get("shareUrl")
    return result


def _normalize_markdown(markdown: str) -> str:
    """Removes blank lines from the start and end, as well as whitespace from each line"""
    return "\n".join([line.strip() for line in markdown.strip().splitlines()])


def _html_to_text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", unescape(html)).split())


def _pick_image_url(images: dict) -> str | None:
    """
    Returns the full size cover, given Audible's mapping of pixel size to url.

    Audible only hands out covers at the sizes asked for, but the size is just a suffix
    on the file name (`81Nzlrfud+L._SL1024_.jpg`), and dropping it gives the original.
    """
    if not images:
        return None
    largest = max(images, key=lambda size: int(size) if str(size).isdigit() else 0)
    return re.sub(r"\._SL\d+_(?=\.\w+$)", "", images[largest])


def _pick_series(series: list, publication_name: str | None) -> Series | None:
    """
    Picks the one series a book is tagged with.

    Audible lists every series a book belongs to, which may include a shared universe
    alongside the series proper, e.g. "The Cosmere" (no position) and "The Mistborn Saga" (book 2).
    `publication_name` is Audible's own statement of the main one. Failing that,
    a series the book has a position in is preferred over one where it has none.
    """
    series = [s for s in series if s.get("title")]
    if not series:
        return None
    chosen = next((s for s in series if publication_name and s["title"] == publication_name), None)
    if chosen is None:
        chosen = next((s for s in series if _series_position(s.get("sequence"))), series[0])
    return Series(asin=chosen.get("asin"), name=chosen["title"], position=_series_position(chosen.get("sequence")))


def _series_position(sequence: str | None) -> str | None:
    if not sequence:
        return None
    # Audible Japan writes positions in full width digits (U+FF11 for 1), which NFKC folds to plain ones
    match = re.search(r"[\d.\-]+", unicodedata.normalize("NFKC", sequence))
    return match.group(0) if match else None


class Chapter:
    length_ms: int
    start_offset_ms: int
    start_offset_sec: int
    title: str

    def __init__(self, length_ms, start_offset_ms, start_offset_sec, title):
        self.length_ms = length_ms
        self.start_offset_ms = start_offset_ms
        self.start_offset_sec = start_offset_sec
        self.title = title


class BookChapters:
    asin: str
    bran_intro_duration_ms: int
    brand_outro_duration_ms: int
    chapters: list[Chapter]
    is_accurate: bool
    runtime_length_ms: int
    runtime_length_sec: int

    def __init__(
        self,
        asin,
        bran_intro_duration_ms,
        brand_outro_duration_ms,
        chapters,
        is_accurate,
        runtime_length_ms,
        runtime_length_sec,
    ):
        self.asin = asin
        self.bran_intro_duration_ms = bran_intro_duration_ms
        self.brand_outro_duration_ms = brand_outro_duration_ms
        self.chapters = chapters
        self.is_accurate = is_accurate
        self.runtime_length_ms = runtime_length_ms
        self.runtime_length_sec = runtime_length_sec

    @staticmethod
    def from_audnex_chapter_info(c: dict) -> "BookChapters":
        """
        Creates a `BookChapters` instance from audnex's /book/{asin}/chapters endpoint
        """
        return BookChapters(
            asin=c["asin"],
            bran_intro_duration_ms=c["brandIntroDurationMs"],
            brand_outro_duration_ms=c["brandOutroDurationMs"],
            chapters=[
                Chapter(
                    length_ms=c["lengthMs"],
                    start_offset_ms=c["startOffsetMs"],
                    start_offset_sec=c["startOffsetSec"],
                    title=c["title"],
                )
                for c in c["chapters"]
            ],
            is_accurate=c["isAccurate"],
            runtime_length_ms=c["runtimeLengthMs"],
            runtime_length_sec=c["runtimeLengthSec"],
        )

    @staticmethod
    def from_audible_chapter_info(asin: str, response: dict) -> "BookChapters":
        """
        Creates a `BookChapters` instance from Audible's /content/{asin}/metadata?response_groups=chapter_info endpoint
        """
        c = response["content_metadata"]["chapter_info"]
        return BookChapters(
            asin=asin,
            bran_intro_duration_ms=c.get("brandIntroDurationMs", 0),
            brand_outro_duration_ms=c.get("brandOutroDurationMs", 0),
            chapters=[
                Chapter(
                    length_ms=ch["length_ms"],
                    start_offset_ms=ch["start_offset_ms"],
                    start_offset_sec=ch["start_offset_sec"],
                    title=ch["title"],
                )
                for ch in c["chapters"]
            ],
            is_accurate=c.get("is_accurate", False),
            runtime_length_ms=c.get("runtime_length_ms", 0),
            runtime_length_sec=c.get("runtime_length_sec", 0),
        )

    @staticmethod
    def unavailable(asin: str, runtime_length_min: int) -> "BookChapters":
        """Stands in for a book whose chapters could not be fetched"""
        runtime_length_sec = runtime_length_min * 60
        return BookChapters(
            asin=asin,
            bran_intro_duration_ms=0,
            brand_outro_duration_ms=0,
            chapters=[],
            is_accurate=False,
            runtime_length_ms=runtime_length_sec * 1000,
            runtime_length_sec=runtime_length_sec,
        )
