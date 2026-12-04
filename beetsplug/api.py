import json
import xml.etree.ElementTree as ET
from time import sleep
from urllib import parse, request
from urllib.error import HTTPError

import tldextract

from .book import Book, BookChapters

AUDIBLE_ENDPOINTS = {
    "au": "https://api.audible.com.au/1.0/catalog/products",
    "ca": "https://api.audible.ca/1.0/catalog/products",
    "de": "https://api.audible.de/1.0/catalog/products",
    "es": "https://api.audible.es/1.0/catalog/products",
    "fr": "https://api.audible.fr/1.0/catalog/products",
    "in": "https://api.audible.in/1.0/catalog/products",
    "it": "https://api.audible.it/1.0/catalog/products",
    "jp": "https://api.audible.co.jp/1.0/catalog/products",
    "us": "https://api.audible.com/1.0/catalog/products",
    "uk": "https://api.audible.co.uk/1.0/catalog/products",
}
AUDIBLE_REGIONS = tuple(AUDIBLE_ENDPOINTS)
# Root of the same API, for the routes that do not live under /catalog/products
AUDIBLE_API_ROOTS = {k: v.removesuffix("/catalog/products") for k, v in AUDIBLE_ENDPOINTS.items()}
# Everything `Book.from_audible_product()` reads. `media` carries the cover art and `category_ladders` the genres.
AUDIBLE_BOOK_RESPONSE_GROUPS = (
    "category_ladders,contributors,media,product_attrs,product_desc,product_extended_attrs,series"
)
METADATA_SOURCES = ("audible", "audnex")
AUDIBLE_REGIONS_SUFFIXES = {k: tldextract.extract(v).suffix for k, v in AUDIBLE_ENDPOINTS.items()}
AUDIBLE_SUFFIXES_REGIONS = {v: k for k, v in AUDIBLE_REGIONS_SUFFIXES.items()}
AUDNEX_ENDPOINT = "https://api.audnex.us"
STORYTEL_SEARCH_ENDPOINT = "https://www.storytel.com/api/search.action"
STORYTEL_SITE = "https://www.storytel.com"
GOODREADS_ENDPOINT = "https://www.goodreads.com/search/index.xml"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_9_3) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/"
    "35.0.1916.47 Safari/537.36"
)


SEARCH_RESPONSE_GROUPS = "contributors,product_attrs,product_desc,product_extended_attrs,series,media"


def search_audible(keywords: str, region: str) -> dict:
    return search_audible_products({"keywords": keywords}, region)


def search_audible_products(search: dict, region: str, num_results: int = 10) -> dict:
    """
    Searches Audible's catalogue. `search` holds any of `keywords`, `title`, `author` and `narrator`.

    Every product comes back with its runtime, which is what lets a search result
    be weighed against a folder of files without fetching the book first.
    """
    params = {
        "response_groups": SEARCH_RESPONSE_GROUPS,
        "num_results": num_results,
        "products_sort_by": "Relevance",
        **search,
    }
    query = parse.urlencode(params)
    return json.loads(make_request(f"{AUDIBLE_ENDPOINTS[region]}?{query}"))


def get_audible_product(asin: str, region: str) -> dict:
    """Fetches one product in the same shape a search returns it."""
    query = parse.urlencode({"response_groups": SEARCH_RESPONSE_GROUPS})
    return json.loads(make_request(f"{AUDIBLE_ENDPOINTS[region]}/{asin}?{query}"))["product"]


def search_storytel(title: str, locale: str = "en") -> list[dict]:
    """
    Searches Storytel's catalogue and returns the entries that have an audio edition.

    This is the search behind Storytel's own site, not a documented API. It matches on the
    title or on the author, not on both in one query, so search it by title. Which catalogue
    answers depends on `locale`: without one, the Swedish catalogue does.
    """
    query = parse.urlencode({"q": title, "request_locale": locale})
    response = json.loads(make_request(f"{STORYTEL_SEARCH_ENDPOINT}?{query}"))
    return [b for b in response.get("books") or [] if b.get("abook") and b.get("book")]


def search_goodreads(api_key: str, keywords: str) -> ET.Element:
    params = {"key": api_key, "q": keywords}
    query = parse.urlencode(params)
    url = f"{GOODREADS_ENDPOINT}?{query}"
    return ET.fromstring(make_request(url))


def get_book_info(asin: str, region: str, source: str = "audible") -> tuple[Book, BookChapters]:
    """Fetches a book and its chapters, from Audible directly or from Audnex."""
    if source == "audnex":
        return get_book_info_from_audnex(asin, region)
    return get_book_info_from_audible(asin, region)


def get_book_info_from_audible(asin: str, region: str) -> tuple[Book, BookChapters]:
    query = parse.urlencode({"response_groups": AUDIBLE_BOOK_RESPONSE_GROUPS, "image_sizes": "500,1024"})
    book_response = json.loads(make_request(f"{AUDIBLE_ENDPOINTS[region]}/{asin}?{query}"))
    book = Book.from_audible_product(book_response["product"], region)
    try:
        chapter_response = json.loads(
            make_request(f"{AUDIBLE_API_ROOTS[region]}/content/{asin}/metadata?response_groups=chapter_info")
        )
        book_chapters = BookChapters.from_audible_chapter_info(asin, chapter_response)
    except (HTTPError, KeyError, ValueError):
        # Audible has no chapter data for some products (podcasts, for instance, answer with a 400).
        # The book's own metadata is still good, so don't throw it away.
        book_chapters = BookChapters.unavailable(asin, book.runtime_length_min)
    return book, book_chapters


def get_book_info_from_audnex(asin: str, region: str) -> tuple[Book, BookChapters]:
    book_response = json.loads(make_request(f"{AUDNEX_ENDPOINT}/books/{asin}?region={region}&update=1"))
    chapter_response = json.loads(make_request(f"{AUDNEX_ENDPOINT}/books/{asin}/chapters?region={region}&update=1"))
    book = Book.from_audnex_book(book_response)
    book_chapters = BookChapters.from_audnex_chapter_info(chapter_response)
    return book, book_chapters


def get_audible_album_url(asin: str, region: str) -> str:
    return f"https://www.audible.{AUDIBLE_REGIONS_SUFFIXES[region]}/pd/{asin}"


def get_audible_album_region(url: str) -> str | None:
    suffix = tldextract.extract(url).suffix
    if suffix in AUDIBLE_SUFFIXES_REGIONS:
        return AUDIBLE_SUFFIXES_REGIONS[suffix]
    else:
        return None


def make_request(url: str) -> bytes | None:
    """Makes a request to the specified url and returns received response
    The request will be retried up to 3 times in case of failure.
    """
    num_retries = 3
    sleep_time = 2
    for n in range(0, num_retries):
        try:
            req = request.Request(
                url,
                headers={
                    # Circumvent audnex's user-agent blocking
                    "User-Agent": USER_AGENT,
                },
            )
            with request.urlopen(req) as response:
                return response.read()
        except HTTPError as e:
            if 400 <= e.code < 500 and e.code != 429:
                # The request itself was refused, so asking again gets the same answer
                print(f"Error while requesting {url}: status code {e.code}, {e.reason}")
                raise e
            if e.code == 429:
                reset_seconds = e.headers.get("retry-after")
                if reset_seconds:
                    reset_seconds = int(reset_seconds)
                    print(f"got ratelimited, rate limit resets in {reset_seconds}, updating sleep duration")
                    sleep_time = reset_seconds + 1
            print(f"Error while requesting {url}, attempt {n + 1}/{num_retries}: status code {e.code}, {e.reason}")
            if n < num_retries - 1:
                sleep(sleep_time)
                sleep_time *= n
            else:
                raise e
