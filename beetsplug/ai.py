"""Asks an AI model which book a folder of files is, for the folders that plain matching cannot settle.

The model only ever sees file and folder names, tags, a duration and the books Audible returned.
It is asked for one of two things: a pick among those books, or better words to search with.
Whatever it answers is checked by `matching.accept_ai_choice` before anything is tagged.
"""

import hashlib
import json
import os
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from .matching import Candidate, Evidence

DEFAULT_MODEL = "claude-haiku-5-5"
MAX_FILE_NAMES = 25
MAX_CANDIDATES = 15

SYSTEM_PROMPT = """\
You identify audiobooks for a tagging tool. A user has a folder of audio files whose names and tags \
are often incomplete, abbreviated or mangled: underscores and dots instead of spaces, vowels dropped, \
scene-release style names, initials for the author, a series code and number instead of a title, \
track numbers, bitrates. Your job is to work out which book it is, as a knowledgeable person would.

You are given what is known about the files and a list of candidate books that catalogue searches \
returned (possibly empty). Most come from Audible, in one or more of its regions; some may come from \
Storytel, and their asin starts with "storytel-". Reply with:

- title, author: your best reading of which book the files are, in their usual published form. \
Leave a field empty if you genuinely cannot tell.
- chosen_asin: the ASIN of the candidate that is this book, copied exactly from the list, or an empty \
string if none of them is. Never write an ASIN that is not in the list.
- confidence: "high" only if you would tag the files with that candidate without asking anyone. \
Use "medium" or "low" when the names are too thin, when two candidates are different recordings of \
the same book and nothing in the files says which one, or when the candidate's runtime is far from \
the files' total duration.
- search_queries: when no candidate is the book, up to three short search phrases for Audible's \
catalogue that are likely to find it, such as the full title with the author's surname. Otherwise empty.
- reason: one sentence saying what convinced you.

The total duration of the files is strong evidence. The same book exists abridged and unabridged, in \
several languages and read by different narrators, and the runtime usually tells them apart: prefer the \
candidate whose runtime is within a couple of percent of the files' duration. If the folder holds one \
part of a multi-part release, its duration will be shorter than the whole book; say so in the reason \
and do not claim high confidence."""


class Identification:
    """What the model said about a folder."""

    def __init__(self, title="", author="", chosen_asin="", confidence="low", search_queries=None, reason=""):
        self.title = title
        self.author = author
        self.chosen_asin = chosen_asin or None
        self.confidence = confidence
        self.search_queries = [q for q in (search_queries or []) if q and q.strip()][:3]
        self.reason = reason

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "author": self.author,
            "chosen_asin": self.chosen_asin or "",
            "confidence": self.confidence,
            "search_queries": self.search_queries,
            "reason": self.reason,
        }


def build_request(evidence: Evidence, candidates: list[Candidate]) -> dict:
    """The facts sent to the model, as a plain dict. Also what the cache is keyed on."""
    return {
        "files": {
            "folder": evidence.folder,
            "parent_folder": evidence.parent_folder,
            "file_count": evidence.file_count,
            "file_names": evidence.file_names[:MAX_FILE_NAMES],
            "album_tag": evidence.album,
            "artist_tag": evidence.artist,
            "title_tags": evidence.titles[:MAX_FILE_NAMES],
            "total_duration_minutes": round(evidence.duration_sec / 60) if evidence.duration_sec else None,
        },
        "candidates": [
            {k: v for k, v in asdict(c).items() if v not in ("", [], 0)} for c in candidates[:MAX_CANDIDATES]
        ],
    }


class BookIdentifier:
    """Calls the model's API, remembering every answer so that a re-import costs nothing."""

    def __init__(self, api_key: str | None = None, model: str = DEFAULT_MODEL, cache_path: str | None = None, log=None):
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        self.model = model
        self.cache_path = Path(cache_path) if cache_path else None
        self.log = log
        self._client = None
        self._disabled_reason = None
        self._cache = None

    @property
    def available(self) -> bool:
        """Whether a call can be attempted: a key is set and the `anthropic` package is installed."""
        if self._disabled_reason:
            return False
        if not self.api_key:
            return False
        return self._get_client() is not None

    def _get_client(self):
        if self._client is None and not self._disabled_reason:
            try:
                import anthropic
            except ImportError:
                self._disable(
                    "an API key is set but the 'anthropic' package is not installed. "
                    "Install it with: pip install 'beets-audiobooks[ai]'"
                )
                return None
            # Brotli is left out of what the API may answer in: with an older `brotli` package
            # installed, the SDK's HTTP library fails to decode every such response, which
            # surfaces as "Connection error."
            self._client = anthropic.Anthropic(
                api_key=self.api_key, timeout=60.0, default_headers={"Accept-Encoding": "gzip, deflate"}
            )
        return self._client

    def _disable(self, reason: str) -> None:
        self._disabled_reason = reason
        if self.log:
            self.log.warning(f"AI matching is off: {reason}")

    def identify(self, evidence: Evidence, candidates: list[Candidate]) -> Identification | None:
        """Returns the model's reading of the files, or None if it could not be asked."""
        request = build_request(evidence, candidates)
        key = hashlib.sha256(json.dumps([self.model, request], sort_keys=True).encode()).hexdigest()
        cached = self._load_cache().get(key)
        if isinstance(cached, dict):
            with suppress(TypeError):  # an entry from a cache file that is not this plugin's own
                return Identification(**cached)
        client = self._get_client()
        if client is None:
            return None
        result = self._ask(client, request)
        if result is not None:
            self._load_cache()[key] = result.to_dict()
            self._save_cache()
        return result

    def _ask(self, client, request: dict) -> Identification | None:
        import anthropic
        from pydantic import BaseModel

        class Answer(BaseModel):
            title: str
            author: str
            chosen_asin: str
            confidence: Literal["high", "medium", "low"]
            search_queries: list[str]
            reason: str

        try:
            response = client.messages.parse(
                model=self.model,
                max_tokens=4000,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": json.dumps(request, ensure_ascii=False, indent=1)}],
                output_format=Answer,
            )
        except anthropic.AuthenticationError:
            self._disable("the API key was rejected")
            return None
        except anthropic.PermissionDeniedError as e:
            self._disable(f"the API key may not use {self.model} ({e.message})")
            return None
        except anthropic.NotFoundError:
            self._disable(f"the model {self.model!r} does not exist")
            return None
        except anthropic.APIConnectionError as e:
            # The SDK only says "Connection error."; what stopped the connection is in the cause
            cause = e.__cause__
            while cause is not None and cause.__cause__ is not None:
                cause = cause.__cause__
            if self.log:
                self.log.warning(
                    "AI matching failed for this book: api.anthropic.com could not be reached ({})",
                    f"{type(cause).__name__}: {cause}" if cause else e,
                )
            return None
        except anthropic.APIError as e:
            # Rate limits, overload and network trouble have already been retried by the SDK
            if self.log:
                self.log.warning(f"AI matching failed for this book: {e}")
            return None
        answer = response.parsed_output
        if response.stop_reason != "end_turn" or answer is None:
            if self.log:
                self.log.debug(f"AI matching gave no usable answer (stop reason: {response.stop_reason})")
            return None
        return Identification(**answer.model_dump())

    def _load_cache(self) -> dict:
        if self._cache is None:
            self._cache = {}
            if self.cache_path and self.cache_path.is_file():
                try:
                    cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
                    self._cache = cache if isinstance(cache, dict) else {}
                except (OSError, ValueError):
                    self._cache = {}
        return self._cache

    def _save_cache(self) -> None:
        if not self.cache_path:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(self._cache, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            if self.log:
                self.log.debug("Could not write the AI matching cache", exc_info=True)
