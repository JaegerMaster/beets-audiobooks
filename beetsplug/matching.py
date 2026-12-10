"""Works out which book a folder of files is, the way a person would.

Everything in here is a pure function over plain values: what is known about the files
(`Evidence`) and what Audible offered for them (`Candidate`). No network and no Beets,
so that the judgement calls can be tested on their own.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher

# Audible's own identifiers, e.g. B07X1MD5ZG. Print ISBN-10s are also valid ASINs,
# but a bare ten digit number in a file name is far more often something else.
ASIN_PATTERN = re.compile(r"(?<![0-9A-Za-z])(B0[0-9A-Z]{8})(?![0-9A-Za-z])")

# Words that describe the files rather than the book
_NOISE_WORDS = (
    r"unabridged|abridged|audiobook|audio\s*book|audible|retail|complete|full\s*cast|"
    r"mp3|m4b|m4a|aac|flac|ogg|opus|aax|vbr|cbr|kbps|kbit|stereo|mono|librivox"
)
_NOISE = re.compile(rf"(?i)\b(?:{_NOISE_WORDS})\b")
_BITRATE = re.compile(r"(?i)\b\d{2,3}\s*k(?:bps|bit|b)?\b|\b\d{2}(?:\.\d)?\s*khz\b")
_DISC = re.compile(r"(?i)\b(?:cd|disc|disk|part|pt)\s*\d+(?:\s*of\s*\d+)?\b")
_YEAR_IN_BRACKETS = re.compile(r"[\[({]\s*(?:19|20)\d{2}\s*[\])}]")
_BRACKETED = re.compile(r"[\[({]([^\[\](){}]*)[\])}]")
_TRACK_NUMBER = re.compile(r"^\s*\d{1,3}\s*(?:[-._)\]]|\s)\s*(?=\S)")
_READ_BY = re.compile(r"(?i)\b(?:read|narrated|performed)\s+by\s+(.+)$")
_ARTICLES = {"a", "an", "the"}
_NAME_SUFFIXES = {"ii", "iii", "iv", "jr", "sr", "phd", "md", "dr", "translator"}

# How far the files' total length may be from Audible's runtime and still be the same recording.
# Audible rounds its runtime to the minute, and rips differ by a few seconds of intro and outro.
# It has to stay tight: a translation or another narrator's reading is often within 2% of the original.
DURATION_MATCH_RATIO = 0.007
DURATION_MATCH_FLOOR_SEC = 150
DURATION_CLOSE_RATIO = 0.06
TITLE_MATCH_THRESHOLD = 0.72


@dataclass
class Evidence:
    """What can be read off a folder of files without knowing what book it is."""

    folder: str = ""
    parent_folder: str = ""
    file_names: list[str] = field(default_factory=list)
    album: str = ""
    artist: str = ""
    titles: list[str] = field(default_factory=list)
    duration_sec: float = 0.0
    file_count: int = 0

    def texts(self) -> list[str]:
        return [
            t for t in [self.album, self.artist, self.folder, self.parent_folder, *self.file_names, *self.titles] if t
        ]


@dataclass
class Candidate:
    """A book a catalogue returned for a search, reduced to what matching needs."""

    asin: str  # the catalogue's id for the book. Only Audible's are real ASINs
    title: str
    subtitle: str = ""
    authors: list[str] = field(default_factory=list)
    narrators: list[str] = field(default_factory=list)
    series: str = ""
    runtime_min: int = 0
    release_date: str = ""
    language: str = ""
    source: str = "audible"
    region: str = ""

    @staticmethod
    def from_audible_product(p: dict, region: str = "") -> "Candidate":
        series = p.get("series") or []
        return Candidate(
            asin=p["asin"],
            title=p.get("title") or "",
            subtitle=p.get("subtitle") or "",
            authors=[a["name"] for a in p.get("authors") or []],
            narrators=[n["name"] for n in p.get("narrators") or []],
            series=", ".join(f"{s.get('title')} {s.get('sequence') or ''}".strip() for s in series if s.get("title")),
            runtime_min=p.get("runtime_length_min") or 0,
            release_date=(p.get("release_date") or "")[:10],
            language=p.get("language") or "",
            region=region,
        )

    @staticmethod
    def from_storytel_book(entry: dict) -> "Candidate":
        """Creates a candidate from one entry of Storytel's search results. The entry must have an audio edition."""
        book, abook = entry["book"], entry["abook"]
        series = book.get("series") or []
        order = book.get("seriesOrder") or ""
        return Candidate(
            asin=storytel_id(entry),
            title=book.get("name") or "",
            authors=[a["name"] for a in book.get("authors") or []],
            narrators=[n["name"] for n in abook.get("narrators") or []],
            series=", ".join(f"{s.get('name')} {order}".strip() for s in series if s.get("name")),
            runtime_min=round((abook.get("length") or 0) / 60000),
            release_date=abook.get("releaseDateFormat") or "",
            language=(book.get("language") or {}).get("name") or "",
            source="storytel",
        )


def storytel_id(entry: dict) -> str:
    return f"storytel-{entry['book']['consumableId']}"


@dataclass
class Verdict:
    """The outcome of weighing the candidates against the evidence."""

    candidate: Candidate | None = None
    reason: str = ""

    @property
    def confident(self) -> bool:
        return self.candidate is not None

    @property
    def asin(self) -> str | None:
        return self.candidate.asin if self.candidate else None


def find_asin(texts: list[str]) -> str | None:
    """Returns the Audible ASIN mentioned in any of the texts, if exactly one is."""
    found = {m for t in texts for m in ASIN_PATTERN.findall(t or "")}
    return found.pop() if len(found) == 1 else None


def clean_name(text: str) -> str:
    """
    Turns a file, folder or tag name into the words a person would read in it.

    >>> clean_name("Brandon_Sanderson.-.The.Well.of.Ascension.(Unabridged).[64kbps].mp3")
    'Brandon Sanderson - The Well of Ascension'
    """
    text = unicodedata.normalize("NFKC", text or "")
    text = re.sub(r"(?i)\.(mp3|m4b|m4a|aac|flac|ogg|opus|wma|wav|aax)$", "", text.strip())
    text = _YEAR_IN_BRACKETS.sub(" ", text)
    # Drop a bracketed group when it only holds words about the files, e.g. "(Unabridged)" or "[64kbps MP3]"
    text = _BRACKETED.sub(lambda m: " " if not _strip_noise(m.group(1)).strip() else f" {m.group(1)} ", text)
    # Underscores and dots stand in for spaces, except the dot inside a number ("Book 8.5") or after an initial
    text = text.replace("_", " ")
    text = re.sub(r"(?<!\d)\.(?!\d)|(?<=\d)\.(?!\d)|(?<!\d)\.(?=\d)", " ", text)
    text = _strip_noise(text)
    text = _DISC.sub(" ", text)
    text = re.sub(r"\s*-\s*(?:-\s*)+", " - ", text)
    text = re.sub(r"\s+", " ", text).strip(" -,;:")
    return text


def read_names(evidence: Evidence) -> tuple[str, str] | None:
    """
    The title and author a folder's own names and tags give, or None if they do not give both.

    Used for a book no catalogue has: nothing here is looked up, so nothing can be wrong that
    the names themselves did not get wrong.

    >>> read_names(
    ...     Evidence(folder="Sara Sheffield - a soft place to heal", titles=["a soft place to heal by Sara Sheffield"])
    ... )
    ('a soft place to heal', 'Sara Sheffield')
    """
    if evidence.album and evidence.artist:
        return clean_name(evidence.album), evidence.artist.strip()
    folder = clean_name(evidence.folder)
    for text in [evidence.album, *evidence.titles[:1]] if evidence.file_count <= 1 else [evidence.album]:
        # "Title by Author", as a single file's title tag often reads
        title, by, author = clean_name(text).rpartition(" by ")
        # The author has to be a part of the folder's name too: plenty of titles have a "by" of their own
        if by and title and author.casefold() in [part.strip().casefold() for part in folder.split(" - ")]:
            return title, author
    author, dash, title = folder.partition(" - ")
    if dash and author and title and not re.search(r"\d", author):
        return title, author
    return None


def _strip_noise(text: str) -> str:
    return _NOISE.sub(" ", _BITRATE.sub(" ", text))


def normalize(text: str) -> str:
    """Lower case, no accents, no punctuation: for comparing, never for showing."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"[^\w\s]", " ", text).replace("_", " ")
    return " ".join(text.split())


def _significant_words(text: str) -> list[str]:
    return [w for w in normalize(text).split() if w not in _ARTICLES]


def title_similarity(book_title: str, text: str) -> float:
    """
    How well a book's title is represented in a piece of text, from 0 to 1.

    A title found whole inside the text scores 1 however much else the text holds
    (the author, the series, a track number), since a folder name usually carries all of them.
    """
    title_words = _significant_words(book_title)
    text_words = _significant_words(text)
    if not title_words or not text_words:
        return 0.0
    title, haystack = " ".join(title_words), " ".join(text_words)
    if re.search(rf"(?<!\w){re.escape(title)}(?!\w)", haystack):
        return 1.0
    return SequenceMatcher(None, title, haystack).ratio()


def name_in_text(name: str, text: str) -> bool:
    """Whether a person's name appears in the text, judged by the surname and one more part of the name."""
    # "Vincent B. Davis II": neither the initial nor the suffix is what people write in a file name
    parts = [w for w in normalize(name).split() if len(w) > 1 and w not in _NAME_SUFFIXES]
    words = set(normalize(text).split())
    if not parts:
        return False
    if len(parts) == 1:
        return parts[0] in words
    return parts[-1] in words and any(p in words for p in parts[:-1])


def duration_fit(local_sec: float, runtime_min: int) -> str:
    """Compares the files' total length with Audible's runtime: 'match', 'close', 'mismatch' or 'unknown'."""
    if not local_sec or not runtime_min:
        return "unknown"
    difference = abs(local_sec - runtime_min * 60)
    if difference <= max(DURATION_MATCH_FLOOR_SEC, runtime_min * 60 * DURATION_MATCH_RATIO):
        return "match"
    if difference <= runtime_min * 60 * DURATION_CLOSE_RATIO:
        return "close"
    return "mismatch"


def book_title_variants(candidate: Candidate) -> list[str]:
    """
    The forms of a book's title worth looking for.

    Audible decorates titles ("The Noise of War (A Tale of Ancient Rome)", "Dune: Book One"),
    and nobody names their files that way.
    """
    title = candidate.title
    variants = [title, _BRACKETED.sub(" ", title), re.split(r"\s*[:\u2013\u2014]\s*|\s+-\s+", title)[0]]
    if candidate.subtitle:
        variants.append(f"{title} {candidate.subtitle}")
    return list(dict.fromkeys(v.strip() for v in variants if v and v.strip()))


def title_score(candidate: Candidate, evidence: Evidence) -> float:
    texts = [
        clean_name(t) for t in [evidence.album, evidence.folder, *evidence.file_names[:3], *evidence.titles[:3]] if t
    ]
    return max((title_similarity(v, t) for v in book_title_variants(candidate) for t in texts), default=0.0)


def people_in_evidence(names: list[str], evidence: Evidence) -> bool:
    text = " ".join(clean_name(t) for t in evidence.texts())
    return any(name_in_text(n, text) for n in names)


def build_queries(evidence: Evidence) -> list[dict]:
    """
    The Audible searches worth trying, most specific first.

    Each is a dict of search parameters: `title` and `author` when the tags say which is which,
    otherwise `keywords` built from whatever name the files have.
    """
    queries: list[dict] = []

    def add(**params):
        params = {k: v for k, v in params.items() if v}
        if params and params not in queries:
            queries.append(params)

    album = _strip_narrator(clean_name(evidence.album))
    artist = clean_name(evidence.artist)
    if album and artist:
        add(title=album, author=artist)
        add(keywords=f"{album} {artist}")
    if album:
        add(title=album)
    for name in (evidence.folder, evidence.file_names[0] if evidence.file_count == 1 and evidence.file_names else ""):
        cleaned = _strip_narrator(clean_name(_TRACK_NUMBER.sub("", name)))
        if not cleaned:
            continue
        add(keywords=re.sub(r"\s+-\s+", " ", cleaned))
        # "Author - Title" and "Title - Author" are the two layouts people actually use
        parts = [p.strip() for p in re.split(r"\s+-\s+", cleaned) if p.strip()]
        if len(parts) >= 2:
            add(title=parts[-1], author=parts[0])
            add(title=parts[0], author=parts[-1])
            add(title=parts[-1])
            add(title=parts[0])
    parent = clean_name(evidence.parent_folder)
    folder = clean_name(evidence.folder)
    if parent and folder:
        add(title=_strip_narrator(folder), author=parent)
    return queries


def _strip_narrator(text: str) -> str:
    return _READ_BY.sub("", text).strip(" -,;:")


def judge(candidates: list[Candidate], evidence: Evidence) -> Verdict:
    """
    Decides whether one candidate is clearly the book, from the evidence alone.

    Clear means its length matches the files and its title is in their names or tags,
    and no other candidate can say the same. Where a length is missing on either side,
    the title, an author and a narrator all have to be named in the files instead.
    Anything short of that is left undecided: a wrong tag written without asking is worse than a question.
    """
    passing = []
    by_names_only = False
    for c in candidates:
        fit = duration_fit(evidence.duration_sec, c.runtime_min)
        score = title_score(c, evidence)
        if score < TITLE_MATCH_THRESHOLD:
            continue
        if fit == "match":
            passing.append((c, score))
        elif fit == "unknown" and people_in_evidence(c.authors, evidence) and people_in_evidence(c.narrators, evidence):
            passing.append((c, score))
            by_names_only = True
    if not passing:
        return Verdict(reason="no candidate matched on both title and length")
    if len(passing) > 1:
        # The same book in two recordings of nearly the same length. The people named in the files can settle it.
        named = [(c, s) for c, s in passing if people_in_evidence(c.narrators, evidence)]
        if len(named) != 1:
            named = [(c, s) for c, s in passing if people_in_evidence(c.authors, evidence)]
        if len(named) != 1:
            titles = ", ".join(f"{c.title} ({c.asin})" for c, _ in passing)
            return Verdict(reason=f"several candidates fit equally well: {titles}")
        passing = named
    chosen, score = passing[0]
    if by_names_only and duration_fit(evidence.duration_sec, chosen.runtime_min) == "unknown":
        return Verdict(candidate=chosen, reason=f"title matches ({score:.2f}) and its author and narrator are named")
    minutes = round(evidence.duration_sec / 60)
    return Verdict(
        candidate=chosen,
        reason=(
            f"title matches ({score:.2f}) and length matches "
            f"({minutes} min of files, {chosen.runtime_min} min in the catalogue)"
        ),
    )


def accept_ai_choice(asin: str | None, confidence: str, candidates: list[Candidate], evidence: Evidence) -> Verdict:
    """
    Checks a model's pick before it is trusted.

    The pick has to be a book Audible actually returned, the model has to be sure of it,
    and the length has to back it up. The length is the part the model cannot talk its way around.
    """
    if not asin:
        return Verdict(reason="the model did not pick a book")
    chosen = next((c for c in candidates if c.asin == asin), None)
    if chosen is None:
        return Verdict(reason=f"the model picked {asin}, which no catalogue returned")
    if confidence != "high":
        return Verdict(reason=f"the model picked {chosen.title} ({asin}) but was not sure")
    fit = duration_fit(evidence.duration_sec, chosen.runtime_min)
    if fit != "match":
        return Verdict(
            reason=f"the model picked {chosen.title} ({asin}) but its length does not match the files ({fit})"
        )
    minutes = round(evidence.duration_sec / 60)
    return Verdict(
        candidate=chosen,
        reason=(
            f"picked by the model and length matches "
            f"({minutes} min of files, {chosen.runtime_min} min in the catalogue)"
        ),
    )
