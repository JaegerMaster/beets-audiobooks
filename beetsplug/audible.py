import copy
import datetime
import itertools
import logging
import os
import pathlib
import re
import urllib.error
import urllib.parse
from contextlib import suppress
from tempfile import NamedTemporaryFile

import mediafile
import yaml
from beets import config as beets_config
from beets import importer, library, metadata_plugins, ui, util
from beets.autotag.distance import distance
from beets.autotag.hooks import AlbumInfo, TrackInfo
from beets.metadata_plugins import MetadataSourcePlugin
from beets.util import PromptChoice, get_most_common_tags
from beets.util.color import colorize
from natsort import os_sorted

from . import asis
from . import chapters as chapter_marks
from . import gather as gathering
from .ai import DEFAULT_MODEL, BookIdentifier
from .api import (
    AUDIBLE_REGIONS,
    METADATA_SOURCES,
    STORYTEL_SITE,
    get_audible_album_region,
    get_audible_album_url,
    get_audible_product,
    get_book_info,
    make_request,
    search_audible,
    search_audible_products,
    search_storytel,
)
from .book import BookChapters, book_from_storytel
from .goodreads import get_original_date
from .matching import (
    Candidate,
    Evidence,
    Verdict,
    accept_ai_choice,
    build_queries,
    duration_fit,
    find_asin,
    judge,
    read_names,
    storytel_id,
)

# Fields of the files that an automatic match fills in ahead of Beets' own comparison
AUTO_MATCH_FIELDS = ("album", "artist", "albumartist", "year", "title", "track")
# The most Audible searches made for one folder before giving up or asking the model
MAX_SEARCHES = 6
# The same, for each catalogue tried after the first
MAX_FALLBACK_SEARCHES = 3
STORYTEL = ("storytel", "")
# What Beets shows as the source of a book that did not come from Audible
STORYTEL_DATA_SOURCE = "Storytel"
OTHER_DATA_SOURCES = (STORYTEL_DATA_SOURCE,)
# Books described by a metadata.yml in their folder
YAML_DATA_SOURCE = "YAML"
# A book no catalogue has, tagged with the title and author its own names give
NAMES_DATA_SOURCE = "File names"
# Every source whose books are joined and given chapter marks
BOOK_DATA_SOURCES = ("Audible", *OTHER_DATA_SOURCES, YAML_DATA_SOURCE, NAMES_DATA_SOURCE)
WORK_DIRECTORY_NAME = ".beets-audiobooks-work"
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif")
# How far one file may be from the chapter it is taken for, in seconds or as a share of the chapter
CHAPTER_ALIGNMENT_GRACE_SEC = 5
CHAPTER_ALIGNMENT_RATIO = 0.03


class Audible(MetadataSourcePlugin):
    data_source = "Audible"

    def __init__(self):
        super().__init__()
        _share_penalty_with(self, OTHER_DATA_SOURCES)

        self.config.add(
            {
                "fetch_art": True,
                "match_chapters": True,
                "data_source_mismatch_penalty": 0.0,
                "write_description_file": True,
                "write_reader_file": True,
                "include_narrator_in_artists": True,
                "keep_series_reference_in_title": True,
                "keep_series_reference_in_subtitle": True,
                "goodreads_apikey": None,
                "region": "us",
                "source": "audible",
                "fallback_regions": ["uk", "ca", "in", "au"],
                "storytel": True,
                "storytel_locale": "en",
                "auto_match": True,
                "tag_from_names": True,
                "ai_match": True,
                "ai_api_key": None,
                "ai_model": DEFAULT_MODEL,
                "chapter_marks": True,
                "merge_files": True,
                "replace_chapter_marks": False,
                "ffmpeg": "ffmpeg",
            }
        )
        self.config["goodreads_apikey"].redact = True
        self.config["ai_api_key"].redact = True
        # Check that a 'region' value in the config is one of the provided choices
        self.config["region"].as_choice(AUDIBLE_REGIONS)
        self.config["source"].as_choice(METADATA_SOURCES)
        # Mapping of asin to cover art urls
        self.cover_art_urls = {}
        # stores paths of downloaded cover art to be used during import
        self.cover_art = {}
        # The chapters each catalogue gave for the books looked at in this run, by book id
        self.book_chapters = {}
        self.name_readings = {}  # title and author read from the names, by import task
        self.last_answer = None  # what the model last made of a folder
        self.early_merges = {}  # by import task, until the book is in the library
        self.joined_albums = {}  # then by album id
        self.join_numbers = itertools.count(1)

        # Books identified before Beets' own lookup, by the paths of their files
        self.auto_matches = {}
        # Storytel's search results for the books it was asked about, by the id given to them here
        self.storytel_books = {}
        # What the files' tags were before an automatic match filled them in
        self.original_tags = {}
        self.asis_filled = set()  # import tasks whose as-is tags were filled in, to be written to their files
        self._identifier = None

        self.register_listener("import_task_start", self.on_import_task_start)
        self.register_listener("import_task_choice", self.on_import_task_choice)
        self.register_listener("write", self.on_write)
        self.register_listener("import_task_files", self.on_import_task_files)
        self.register_listener("album_matched", self.on_album_matched)
        # After import_task_files, where other plugins (scrub) may still strip a file's tags
        self.register_listener("album_imported", self.on_album_imported)
        self.register_listener("import", self.on_import_end)
        self.register_listener("before_choose_candidate", self.before_choose_candidate_event)

        if self.config["fetch_art"]:
            self.import_stages = [self.fetch_art]

        # see the following:
        # Beet's internal mapping to tags: https://github.com/beetbox/mediafile/blob/master/mediafile.py
        # Mp3tag's mapping: https://docs.mp3tag.de/mapping/
        # Tag Mapping from the Hydrogenaudio Knowledgebase: https://wiki.hydrogenaud.io/index.php?title=Tag_Mapping
        # List of M4b tags: https://mutagen.readthedocs.io/en/latest/api/mp4.html
        album_sort = mediafile.MediaField(
            mediafile.MP3StorageStyle("TSOA"),
            mediafile.MP4StorageStyle("soal"),
            mediafile.StorageStyle("TSOA"),
            mediafile.ASFStorageStyle("WM/AlbumSortOrder"),
        )
        self.add_media_field("album_sort", album_sort)
        desc = mediafile.MediaField(mediafile.MP4StorageStyle("desc"))
        self.add_media_field("desc", desc)
        itunes_media_type = mediafile.MediaField(
            mediafile.MP4StorageStyle("stik", as_type=int),
        )
        self.add_media_field("itunes_media_type", itunes_media_type)
        show_movement = mediafile.MediaField(
            mediafile.MP4StorageStyle("shwm", as_type=int),
        )
        self.add_media_field("show_movement", show_movement)

        series_name = mediafile.MediaField(
            mediafile.MP3StorageStyle("MVNM"),
            mediafile.MP3DescStorageStyle("SERIES"),
            mediafile.MP4StorageStyle("\xa9mvn"),
            mediafile.MP4StorageStyle("----:com.apple.iTunes:SERIES"),
            mediafile.StorageStyle("MVNM"),
        )
        self.add_media_field("series_name", series_name)
        series_position = mediafile.MediaField(
            mediafile.MP3StorageStyle("MVIN"),
            mediafile.MP3DescStorageStyle("SERIES-PART"),
            # Using the "mvi" tag for M4b wouldn't work when the value can't be converted to an integer
            # For instance, an m4b containing multiple books has series position "1-3"
            # Trying to do so would cause an exception, hence why this is commented out here
            # and handled below separately
            # mediafile.MP4StorageStyle('\xa9mvi'),
            mediafile.MP4StorageStyle("----:com.apple.iTunes:SERIES-PART"),
            mediafile.StorageStyle("MVIN"),
        )
        self.add_media_field("series_position", series_position)
        mvi = mediafile.MediaField(
            mediafile.MP4StorageStyle("\xa9mvi", as_type=int),
        )
        self.add_media_field("mvi", mvi)

        album_url = mediafile.MediaField(
            # disable reading / writing of WOAF for mp3, see https://github.com/Neurrone/beets-audible/issues/71
            # mediafile.MP3StorageStyle("WOAF"),
            mediafile.MP4StorageStyle("----:com.apple.iTunes:WWWAUDIOFILE"),
            mediafile.StorageStyle("WOAF"),
            mediafile.ASFStorageStyle("WM/AudioFileURL"),
        )
        self.add_media_field("album_url", album_url)

        region = mediafile.MediaField()
        self.add_media_field("region", region)

    def candidates(self, items, artist, album, va_likely) -> list[AlbumInfo]:
        """Returns a list of AlbumInfo objects for Audible search results
        matching an album and artist (if not various).
        """
        folder_path = pathlib.Path(items[0].path.decode()).parent
        yml_metadata_file_path = folder_path / "metadata.yml"
        if yml_metadata_file_path.is_file():
            self._log.debug("Reading data from metadata.yml")
            try:
                with open(str(yml_metadata_file_path), encoding="utf-8") as f:
                    data = yaml.load(f, Loader=yaml.SafeLoader)
                    return [self.get_album_from_yaml_metadata(data, items)]
            except Exception:
                self._log.error("Error while reading data from metadata.yml", exc_info=True)
                return []

        auto_match = self.auto_matches.get(_task_key(items))
        if auto_match is not None and (album, artist) == (auto_match.album, auto_match.artist):
            # The book was identified before the lookup and nobody has asked for a different search
            return [auto_match]

        if not album and not artist:
            folder_name = folder_path.name
            self._log.warning(
                f"Files missing album and artist tags. Attempting query based on folder name {folder_name}"
            )
            query = folder_name
        else:
            query = album if va_likely else f"{album} {artist}"

        # Strip medium information from query, Things like "CD1" and "disk 1"
        # can also negate an otherwise positive result.
        query = re.sub(r"(?i)\b(CD|disc)\s*\d+", "", query)
        # Strip "(unabridged)" or "(abridged)"
        abridged_indicator = r"(?i)\((unabridged|abridged)\)"
        query = re.sub(abridged_indicator, "", query)

        # The book level region has a higher priority than the config level.
        region = get_item_region(items[0])
        if region is None:
            region = self.config["region"].get()

        self._log.debug(f"Searching Audible for {query} in the '{region}' region")
        albums = self.get_albums(query, region)
        if not albums:
            for other_region in self.regions_for(items[0])[1:]:
                self._log.debug(f"Nothing in '{region}', searching Audible for {query} in '{other_region}'")
                albums = self.get_albums(query, other_region)
                if albums:
                    break
        reading = self.name_readings.get(_task_key(items))
        if not albums and reading and self.config["tag_from_names"]:
            self._log.info("No catalogue has this book. Offering '{}' by {}, as its names read", *reading)
            return [self.album_from_names(*reading, items)]
        for a in albums:
            is_chapter_data_accurate = a.is_chapter_data_accurate
            punctuation = r"[^\w\s\d]"
            # normalize by removing punctuation, converting to lowercase,
            # as well as changing multiple consecutive spaces in the string to a single space
            normalized_book_title = re.sub(punctuation, "", a.album.strip().lower())
            normalized_book_title = " ".join(normalized_book_title.split())
            normalized_album_name = re.sub(abridged_indicator, "", album.strip().lower())
            normalized_album_name = re.sub(punctuation, "", normalized_album_name)

            normalized_album_name = " ".join(normalized_album_name.split())
            self._log.debug(f"Matching album name {normalized_album_name} with book title {normalized_book_title}")
            # account for different length strings
            is_likely_match = (
                normalized_album_name in normalized_book_title or normalized_book_title in normalized_album_name
            )
            is_chapterized = len(a.tracks) == len(items)
            # matching doesn't work well if the number of files in the album doesn't match the number of chapters
            # As a workaround, return the same number of tracks as the number of files.
            # This white lie is a workaround but works extraordinarily well
            if self.config["match_chapters"] and is_likely_match and is_chapterized and not is_chapter_data_accurate:
                # Logging this for now because this situation
                # is technically possible (based on the API) but unsure how often it happens
                self._log.warning(f"Chapter data for {a.album} could be inaccurate.")

            chapter_count_from_audible = self.maybe_align_tracks_with_items(a, items, is_likely_match=is_likely_match)
            if chapter_count_from_audible is not None:
                self._log.debug(
                    f"Attempting to match book: album {album} with {len(items)} files"
                    f" to book {a.album} with {chapter_count_from_audible} chapters."
                )
        return albums

    def maybe_align_tracks_with_items(self, album_info, items, *, is_likely_match=True, force=False) -> int | None:
        """Override chapter data from Audible with the current file list when needed."""
        if not is_likely_match or not items or not album_info.tracks:
            return None

        is_chapterized = len(album_info.tracks) == len(items)
        if self.config["match_chapters"] and is_chapterized and not force:
            return None

        chapter_count_from_audible = len(album_info.tracks)

        common_track_attributes = dict(album_info.tracks[0])
        del common_track_attributes["index"]
        del common_track_attributes["length"]
        del common_track_attributes["title"]

        # Ignore existing track numbers, and instead sort based on file path
        # Use natural sorting instead of lexigraphical to avoid this order:
        # chapter 1, 10, 12, ..., 19, 2, etc
        # This does work correctly when the album has multiple disks
        naturally_sorted_items = os_sorted(items, key=_path_text)
        length_scale = self.length_scale(album_info, items)
        album_info.tracks = [
            TrackInfo(
                **common_track_attributes,
                # Untagged files have no title of their own: the file name is the best there is
                title=item.title or pathlib.Path(item.path.decode(errors="replace")).stem,
                length=item.length * length_scale if item.length else item.length,
                index=i + 1,
            )
            for i, item in enumerate(naturally_sorted_items)
        ]
        return chapter_count_from_audible

    def length_scale(self, album_info, items) -> float:
        """
        What to multiply the files' lengths by to get the lengths this book's tracks should have.

        Tracks rebuilt from the files would otherwise always be exactly as long as the files, and
        a recording hours longer or shorter than them would score as well as the right one. When
        the catalogue's runtime is clearly not the files', the tracks keep the catalogue's total,
        so Beets sees the difference, scores it and shows it.
        """
        book = self.book_chapters.get(album_info.album_id)
        total_sec = sum(i.length or 0 for i in items)
        if not book or not book.runtime_length_ms or not total_sec:
            return 1.0
        if duration_fit(total_sec, round(book.runtime_length_ms / 60000)) != "mismatch":
            return 1.0
        return book.runtime_length_ms / 1000 / total_sec

    # ------------------------------ automatic matching ------------------------------ #

    def on_import_task_start(self, session, task) -> None:
        """
        Works out which book a folder is before Beets looks anything up.

        Beets scores a candidate by how much it differs from the files' current tags, so a folder
        with empty or mangled tags never scores well, whatever is found for it. When the book can
        be identified with confidence from other evidence (the names, the total length), the tags
        Beets compares on are filled in first, in memory only. The match then scores as what it is:
        the same book. Nothing is written to the files unless the match is applied.
        """
        if not self.config["auto_match"] or not getattr(task, "is_album", False) or not task.items:
            return
        items = task.items
        if (pathlib.Path(items[0].path.decode()).parent / "metadata.yml").is_file():
            return
        try:
            evidence = gather_evidence(items)
            verdict = self.identify_book(evidence, self.regions_for(items[0]))
            if not verdict.confident:
                self._log.info(f"Could not identify '{evidence.folder}' automatically: {verdict.reason}")
                answer = self.last_answer
                model_reading = (answer.title, answer.author) if answer and answer.title and answer.author else None
                # The folder's own "Author - Title" is trusted over the model's guess at it
                reading = read_names(evidence) or model_reading
                self.name_readings[_task_key(items)] = reading
                if reading and not evidence.album:
                    self.apply_name_reading(items, *reading)
                return
            album_info = self.get_album_info(verdict.asin, verdict.candidate.region)
        except Exception:
            self._log.warning("Automatic matching failed, falling back to a normal search", exc_info=True)
            return
        self._log.info(
            f"Identified '{evidence.folder}' as '{album_info.album}' by {album_info.artist} "
            f"[{describe_origin(verdict.candidate)}]: {verdict.reason}"
        )
        self.apply_auto_match(items, album_info)

    def regions_for(self, item) -> list[str]:
        """The Audible regions to look in for a book, in order. A region set on the book itself is the only one."""
        own = get_item_region(item)
        if own:
            return [own]
        regions = [self.config["region"].get(), *self.config["fallback_regions"].as_str_seq()]
        return [r for r in dict.fromkeys(regions) if r in AUDIBLE_REGIONS]

    def identify_book(self, evidence: Evidence, regions: list[str] | str) -> Verdict:
        """
        Finds the one book a folder is, or says why it could not be settled.

        Catalogues are tried in order and the first to hold a clear match wins: Audible in each
        region, then Storytel. Later ones are only asked when the earlier ones settled nothing.
        """
        self.last_answer = None
        regions = [regions] if isinstance(regions, str) else regions
        places = [("audible", r) for r in regions]
        if self.config["storytel"]:
            places.append(STORYTEL)
        candidates: dict[str, Candidate] = {}

        asin = find_asin(evidence.texts())
        if asin:
            for region in regions:
                with suppress(Exception):
                    product = get_audible_product(asin, region)
                    if not product.get("title"):
                        # A region that does not sell the book still answers, with a product that
                        # has nothing in it but the ASIN
                        continue
                    book = Candidate.from_audible_product(product, region)
                    candidates[book.asin] = book
                    fit = duration_fit(evidence.duration_sec, book.runtime_min)
                    if fit != "mismatch":
                        return Verdict(candidate=book, reason=f"the ASIN is in the file names or tags (length: {fit})")
                    break

        verdict = Verdict(reason="no catalogue returned anything for the file names or tags")
        searches = build_queries(evidence)
        for index, place in enumerate(places):
            limit = MAX_SEARCHES if index == 0 else MAX_FALLBACK_SEARCHES
            if self.search_place(searches[:limit], place, candidates):
                verdict = judge(list(candidates.values()), evidence)
                if verdict.confident:
                    return verdict

        identifier = self.get_identifier()
        if identifier is None:
            return verdict
        ranked = rank_by_duration(candidates.values(), evidence)
        answer = identifier.identify(evidence, ranked)
        if answer is None:
            return verdict
        self.last_answer = answer
        self._log.debug(f"Model's reading of '{evidence.folder}': {answer.to_dict()}")
        verdict = accept_ai_choice(answer.chosen_asin, answer.confidence, ranked, evidence)
        if verdict.confident:
            return verdict

        # The model could not pick, but it may have read the name well enough to search with
        searches = []
        if answer.title:
            searches.append(
                {"title": answer.title, "author": answer.author} if answer.author else {"title": answer.title}
            )
        searches += [{"keywords": q} for q in answer.search_queries]
        deciphered = Evidence(album=answer.title, artist=answer.author, duration_sec=evidence.duration_sec)
        found_more = False
        for place in places:
            if not self.search_place(searches[:MAX_FALLBACK_SEARCHES], place, candidates):
                continue
            found_more = True
            if answer.title:
                # The deciphered title can be checked against the new results like any tag
                checked = judge(list(candidates.values()), deciphered)
                if checked.confident:
                    return Verdict(
                        candidate=checked.candidate,
                        reason=f"the model read the name as '{answer.title}'; {checked.reason}",
                    )
        if not found_more:
            return verdict
        ranked = rank_by_duration(candidates.values(), evidence)
        answer = identifier.identify(evidence, ranked)
        if answer is None:
            return verdict
        return accept_ai_choice(answer.chosen_asin, answer.confidence, ranked, evidence)

    def search_place(self, searches: list[dict], place: tuple[str, str], candidates: dict) -> bool:
        """Runs the searches against one catalogue, adding its books to `candidates`. Returns whether any were new."""
        source, region = place
        added = False
        if source == "storytel":
            # Storytel matches a query against titles, so the author must stay out of it
            titles = dict.fromkeys(s.get("title") or s.get("keywords") for s in searches)
            for title in titles:
                added = self.search_storytel_candidates(title, candidates) or added
            return added
        for search in searches:
            added = self.search_candidates(search, region, candidates) or added
        return added

    def search_candidates(self, search: dict, region: str, candidates: dict) -> bool:
        """Runs one Audible search and adds its released books to `candidates`. Returns whether any were new."""
        try:
            products = search_audible_products(search, region).get("products") or []
        except Exception:
            self._log.debug("Audible search failed for {} in '{}'", search, region, exc_info=True)
            return False
        today = datetime.datetime.now().strftime("%Y-%m-%d")
        added = False
        for product in products:
            if (product.get("release_date") or "") > today or not product.get("title"):
                continue
            if product["asin"] not in candidates:
                candidates[product["asin"]] = Candidate.from_audible_product(product, region)
                added = True
        self._log.debug("Audible search {} in '{}' returned {} books", search, region, len(products))
        return added

    def search_storytel_candidates(self, title: str, candidates: dict) -> bool:
        """Runs one Storytel search and adds its audiobooks to `candidates`. Returns whether any were new."""
        try:
            entries = search_storytel(title, self.config["storytel_locale"].as_str())
        except Exception:
            self._log.debug(f"Storytel search failed for {title!r}", exc_info=True)
            return False
        added = False
        for entry in entries:
            book_id = storytel_id(entry)
            if book_id not in candidates:
                self.storytel_books[book_id] = entry
                candidates[book_id] = Candidate.from_storytel_book(entry)
                added = True
        self._log.debug(f"Storytel search {title!r} returned {len(entries)} audiobooks")
        return added

    def get_identifier(self) -> BookIdentifier | None:
        """The AI identifier, or None when it is switched off or cannot run."""
        if not self.config["ai_match"]:
            return None
        if self._identifier is None:
            self._identifier = BookIdentifier(
                api_key=self.config["ai_api_key"].get(),
                model=self.config["ai_model"].as_str(),
                cache_path=os.path.join(beets_config.config_dir(), "audible_ai_cache.json"),
                log=self._log,
            )
        return self._identifier if self._identifier.available else None

    def apply_auto_match(self, items, album_info) -> None:
        """Fills in the tags Beets compares on, so that an identified book scores as a match."""
        ordered = os_sorted(items, key=_path_text)
        tracks = album_info.tracks
        chapterized = (
            self.config["match_chapters"]
            and len(tracks) == len(ordered)
            and all(
                # A track without a length stands for a whole book with no chapter data
                track.length is None
                or abs(item.length - track.length)
                <= max(CHAPTER_ALIGNMENT_GRACE_SEC, track.length * CHAPTER_ALIGNMENT_RATIO)
                for item, track in zip(ordered, tracks, strict=True)
            )
        )
        if not chapterized:
            # One file per chapter only by coincidence, or not at all: the files are the tracks
            self.maybe_align_tracks_with_items(album_info, items, force=True)

        for index, item in enumerate(ordered, start=1):
            self.original_tags[item.path] = {f: item[f] for f in AUTO_MATCH_FIELDS}
            item.album = album_info.album
            item.artist = album_info.artist
            item.albumartist = album_info.artist
            if album_info.year:
                item.year = album_info.year
            item.track = index
            # Either the chapter this file is, or the file's own title (its name, if it had none)
            item.title = album_info.tracks[index - 1].title
        self.auto_matches[_task_key(items)] = album_info

    def apply_name_reading(self, items, title: str, author: str) -> None:
        """
        Fills in the tags Beets searches with from the title and author the names give, for a
        book that could not be identified and whose files have no album tag.

        Without this Beets searches with whatever the files hold, which for untagged files is
        the `fromfilename` plugin's guess from a file name ("This-is-Ikigai-365.mp3" gives the
        artist "This") rather than the folder's "Author - Title". Only empty tags are filled,
        in memory only; on_import_task_choice puts them back unless a match is applied.
        """
        self._log.info("Searching for '{}' by {}, as the names read", title, author)
        for item in items:
            self.original_tags.setdefault(item.path, {f: item[f] for f in AUTO_MATCH_FIELDS})
            item.album = title
            if not item.artist:
                item.artist = author
            if not item.albumartist:
                item.albumartist = author
            if len(items) == 1 and not item.title:
                item.title = title

    def on_import_task_choice(self, session, task) -> None:
        """Puts the files' own tags back if the identified book was not applied after all."""
        if not getattr(task, "is_album", False):
            return
        self.auto_matches.pop(_task_key(task.items), None)
        self.name_readings.pop(_task_key(task.items), None)
        applied = task.choice_flag is importer.Action.APPLY
        for item in task.items:
            original = self.original_tags.pop(item.path, None)
            if original and not applied:
                item.update(original)
        if task.choice_flag is importer.Action.ASIS:
            try:
                self.fill_asis_tags(task)
            except Exception:
                self._log.warning("Could not fill in the empty tags of a book imported as it is", exc_info=True)
        if applied:
            try:
                self.merge_before_import(session, task)
            except Exception as e:
                detail = e if isinstance(e, chapter_marks.ChapterError) else repr(e)
                self._log.warning(
                    "The files of '{}' could not be joined before the import: {}", task.match.info.album, detail
                )
                self._log.debug("Joining failed", exc_info=True)

    def fill_asis_tags(self, task) -> None:
        """
        Fills in the tags Beets could not read for a book imported as it is. Tags it did read are left alone.

        The file's container is asked first (ffprobe sees QuickTime-style M4B tags that Beets
        does not), then the names of the file and folder.
        """
        items = task.items
        ffprobe = chapter_marks.find_tool(chapter_marks.find_tool(self.config["ffmpeg"].as_str()) or "", "ffprobe")
        filled = set()
        guesses = {id(item): asis.drop_file_name_guesses(item) for item in items}
        for item in items:
            if asis.has_placeholder_title(item) or not (item.album and item.artist and item.albumartist and item.year):
                filled.update(asis.fill_from_container(item, asis.read_container_tags(os.fsdecode(item.path), ffprobe)))
        if any(not (i.album and i.albumartist) for i in items):
            reading = read_names(gather_evidence(items)) or asis.single_file_reading(items)
            if reading:
                filled.update(asis.fill_from_names(items, *reading))
        for item in items:
            asis.restore_guesses(item, guesses[id(item)])
        if filled:
            self._log.info(
                "Filled in the empty {} of '{}', imported as it is", ", ".join(sorted(filled)), items[0].album or "?"
            )
            self.asis_filled.add(task)

    @staticmethod
    def album_from_names(title: str, author: str, items) -> AlbumInfo:
        """A book known only by the title and author its names give. Everything else is left as the files have it."""
        ordered = os_sorted(items, key=_path_text)
        tracks = [
            TrackInfo(
                title=title if len(ordered) == 1 else item.title or pathlib.Path(os.fsdecode(item.path)).stem,
                track_id=None,
                artist=author,
                index=index,
                medium=1,
                length=item.length,
                data_source=NAMES_DATA_SOURCE,
            )
            for index, item in enumerate(ordered, start=1)
        ]
        return AlbumInfo(
            tracks=tracks,
            album=title,
            album_id=None,
            albumtype="audiobook",
            mediums=1,
            artist=author,
            album_sort=title,
            data_source=NAMES_DATA_SOURCE,
        )

    def get_album_from_yaml_metadata(self, data, items) -> AlbumInfo:
        """Returns an `AlbumInfo` object by populating it with details from metadata.yml"""
        title = data["title"]
        subtitle = data.get("subtitle")
        release_date = data["releaseDate"]
        series_name = data.get("series")
        series_position = data.get("seriesPosition")
        content_group_description = None
        if series_name:
            if series_position:
                album_sort = f"{series_name} {series_position} - {title}"
                content_group_description = f"{series_name}, Book #{series_position}"
            else:
                album_sort = f"{series_name} - {title}"
        elif subtitle:
            album_sort = f"{title} - {subtitle}"
        else:
            album_sort = title

        authors = ", ".join(data["authors"])
        narrators = ", ".join(data["narrators"])
        authors_and_narrators = ", ".join([authors, narrators])
        artists = authors_and_narrators if self.config["include_narrator_in_artists"] else authors

        description = data["description"]
        genres = data["genres"]

        common_attributes = {
            "artist_id": None,
            "album_sort": album_sort,
            "grouping": content_group_description,
            "genres": genres,
            "series_name": series_name,
            "series_position": series_position,
            "comments": description,
            "data_source": YAML_DATA_SOURCE,
            "subtitle": subtitle,
            "album_url": None,
            "region": None,
        }
        track_attributes = {**common_attributes, "composers": data["narrators"]}

        naturally_sorted_items = os_sorted(items, key=_path_text)
        # populate tracks by using some of the info from the files being imported
        tracks = [
            TrackInfo(
                **track_attributes,
                track_id=None,
                artist=artists,
                index=i + 1,
                length=item.length,
                title=item.title,
                medium=1,
            )
            for i, item in enumerate(naturally_sorted_items)
        ]

        year = release_date.year
        month = release_date.month
        day = release_date.day
        language = data.get("language", "English")
        publisher = data["publisher"]

        return AlbumInfo(
            tracks=tracks,
            album=title,
            album_id=None,
            albumtype="audiobook",
            mediums=1,
            artist=authors,
            year=year,
            month=month,
            day=day,
            original_year=year,
            original_month=month,
            original_day=day,
            language=language,
            label=publisher,
            **common_attributes,
        )

    def album_for_id(self, album_id) -> AlbumInfo | None:
        """
        Fetches book info by its asin and returns an AlbumInfo object
        or None if the book was not found.
        """
        asin = album_id
        self._log.debug(f"Searching for book {asin}")
        try:
            return self.get_album_info(asin, self.config["region"].get())
        except Exception:
            # TODO: handle errors properly and distinguish between general errors and 404s
            self._log.debug(f"Exception while getting book {asin}", exc_info=True)
            return None

    def get_albums(self, query, region) -> list[AlbumInfo]:
        """Returns a list of AlbumInfo objects for an Audible search query."""

        try:
            results = search_audible(query, region)
        except Exception:
            self._log.warning("Could not connect to Audible API while searching for {0!r}", query, exc_info=True)
            return []

        try:
            products = results["products"]
            today = datetime.datetime.now().strftime("%Y-%m-%d")
            products_without_unreleased_entries = [p for p in products if (p.get("release_date") or "") <= today]
            if len(products_without_unreleased_entries) < len(products):
                # see https://github.com/laxamentumtech/audnexus/issues/239
                self._log.info(
                    f"Excluded {len(products) - len(products_without_unreleased_entries)} books which have"
                    f" not been released from consideration."
                )
            out = []
            for p in products_without_unreleased_entries:
                try:
                    out.append(self.get_album_info(p["asin"], region))
                except urllib.error.HTTPError:
                    self._log.debug("Error while fetching book information", exc_info=True)
            return out
        except Exception:
            self._log.warning("Error while fetching book information", exc_info=True)
            return []

    def get_album_info(self, asin, region) -> AlbumInfo:
        """Returns an AlbumInfo object for a book given its asin."""

        if asin in self.storytel_books:
            book = book_from_storytel(self.storytel_books[asin], STORYTEL_SITE)
            chapters = BookChapters.unavailable(asin, book.runtime_length_min)
        else:
            (book, chapters) = get_book_info(asin, region, self.config["source"].as_choice(METADATA_SOURCES))
        # Only Audible's ids go in the ASIN tag: players look books up by it
        audible_asin = asin if book.url is None else None

        title = book.title
        subtitle = book.subtitle

        release_date = book.release_date
        series = book.series

        if series:
            series_name = series.name
            series_position = series.position

            title_cruft = f", Book {series_position}"
            if not self.config["keep_series_reference_in_title"] and title.endswith(title_cruft):
                # check if ', Book X' is in title, remove it
                self._log.debug(f"Title contains '{title_cruft}'. Removing it.")
                title = title.removesuffix(title_cruft)

            if series_position:
                album_sort = f"{series_name} {series_position} - {title}"
                content_group_description = f"{series_name}, Book #{series_position}"
            else:
                album_sort = f"{series_name} - {title}"
                content_group_description = None

            # clean up subtitle
            if (
                not self.config["keep_series_reference_in_subtitle"]
                and subtitle
                and series_name.lower() in subtitle.lower()
                and "book" in subtitle.lower()
            ):
                # subtitle contains both the series name and the word "book"
                # so it is likely just "Series, Book X" or "Book X in Series"
                # don't include subtitle
                subtitle = None
                self._log.debug(f"Subtitle of '{subtitle}' is mostly just the series name. Removing it.")

        elif subtitle:
            album_sort = f"{title} - {subtitle}"
        else:
            album_sort = title

        if not series:
            series_name = None
            series_position = None
            content_group_description = None

        authors = ", ".join([a.name for a in book.authors])
        narrators = ", ".join([n.name for n in book.narrators])
        authors_and_narrators = ", ".join([authors, narrators])
        artists = authors_and_narrators if self.config["include_narrator_in_artists"] else authors

        description = book.summary_markdown
        cover_url = book.image_url
        genres = [g.name for g in book.genres]

        album_url = book.url or get_audible_album_url(asin, book.region)
        region = book.region

        common_attributes = {
            "artist_id": None,
            "asin": audible_asin,
            "album_sort": album_sort,
            "grouping": content_group_description,
            "genres": genres,
            "series_name": series_name,
            "series_position": series_position,
            "comments": description,
            "data_source": self.data_source if book.url is None else STORYTEL_DATA_SOURCE,
            "subtitle": subtitle,
            "catalognum": audible_asin,
            "album_url": album_url,
            "region": region,
        }
        track_attributes = {**common_attributes, "composers": [n.name for n in book.narrators]}

        tracks = [
            TrackInfo(
                track_id=None,
                index=i + 1,
                title=c.title,
                medium=1,
                artist=artists,
                length=c.length_ms / 1000,
                **track_attributes,
            )
            for i, c in enumerate(chapters.chapters)
        ]
        if not tracks:
            # No chapter data. A single track for the whole book keeps the candidate usable:
            # it is replaced by the file list whenever there is more than one file.
            tracks = [
                TrackInfo(
                    track_id=None,
                    index=1,
                    title=title,
                    medium=1,
                    artist=artists,
                    # The runtime is only known to the minute, too coarse to compare a file against
                    length=None,
                    **track_attributes,
                )
            ]
        is_chapter_data_accurate = chapters.is_accurate

        # release_date is in in yyyy-mm-dd format
        year = int(release_date[:4]) if release_date[:4].isdigit() else None
        month = int(release_date[5:7]) if release_date[5:7].isdigit() else None
        day = int(release_date[8:10]) if release_date[8:10].isdigit() else None

        self.cover_art_urls[asin] = cover_url
        self.book_chapters[asin] = chapters

        original_year = year
        original_month = month
        original_day = day

        if self.config["goodreads_apikey"]:
            original_date = get_original_date(self, asin, authors, title)
            if original_date.get("year") is not None:
                original_year = original_date.get("year")
                original_month = original_date.get("month")
                original_day = original_date.get("day")

        return AlbumInfo(
            tracks=tracks,
            album=title,
            album_id=asin,
            albumtype="audiobook",
            mediums=1,
            artist=authors,
            year=year,
            month=month,
            day=day,
            original_year=original_year,
            original_month=original_month,
            original_day=original_day,
            cover_url=cover_url,
            summary_html=book.summary_html,
            is_chapter_data_accurate=is_chapter_data_accurate,
            language=book.language,
            label=book.publisher,
            **common_attributes,
        )

    # ------------------------------ chapter marks ------------------------------ #

    def on_album_imported(self, lib, album) -> None:
        """Leaves an imported book as one file with its chapter marks in it."""
        if not self.config["chapter_marks"] or not beets_config["import"]["write"].get(bool):
            return
        try:
            self.add_chapter_marks(lib, album)
        except chapter_marks.ChapterError as e:
            self._log.warning(f"No chapter marks written for '{album.album}': {e}")
        except Exception:
            self._log.warning(f"No chapter marks written for '{album.album}'", exc_info=True)

    def merge_before_import(self, session, task) -> None:
        """
        Joins the files of a book that is about to be imported, so that it reaches the library as one file.

        The joined file is written beside the files it is made from and takes their place in the
        import. Nothing has been moved or copied at this point, so the library never holds the
        separate files, which matters when another program picks up whatever appears there.
        """
        match = task.match
        wanted = self.config["chapter_marks"] and self.config["merge_files"] and session.config["write"].get(bool)
        moving = session.config["move"].get(bool)
        if not wanted or not (moving or session.config["copy"].get(bool)):
            return
        if match.info.data_source not in BOOK_DATA_SOURCES:
            return
        if len(match.mapping) < 2 or match.extra_items or match.extra_tracks:
            return
        items = os_sorted(match.mapping, key=_path_text)
        items.sort(key=lambda i: (match.mapping[i].medium or 0, match.mapping[i].index or 0))
        paths = [os.fsdecode(i.path) for i in items]
        extensions = {chapter_marks.extension(path) for path in paths}
        if len(extensions) != 1 or next(iter(extensions)) not in chapter_marks.SUPPORTED_EXTENSIONS:
            return
        library_dir = os.path.join(os.fsdecode(session.lib.directory), "")
        ffmpeg = chapter_marks.find_tool(self.config["ffmpeg"].as_str())
        if not ffmpeg or any(path.startswith(library_dir) for path in paths):
            return  # left to add_chapter_marks, which joins a book that is already in the library

        folder = os.path.dirname(paths[0])
        if not os.access(folder, os.W_OK):
            folder = self.work_directory(session.lib)
            if not folder:
                return
        merged = os.path.join(folder, f".beets-joined-{os.getpid()}-{next(self.join_numbers)}{extensions.pop()}")

        lengths_ms = [round((i.length or 0) * 1000) for i in items]
        titles = [i.title or pathlib.Path(path).stem for i, path in zip(items, paths, strict=True)]
        book = self.book_chapters.get(match.info.album_id)
        marks, how = chapter_marks.choose_marks(
            book.chapters if book else [], lengths_ms, titles, book.runtime_length_ms if book else 0
        )
        self._log.info("Joining the {} files of '{}' into one", len(items), match.info.album)
        try:
            merged_ms = self.join_files(ffmpeg, paths, merged, sum(lengths_ms))
            if marks:
                try:
                    chapter_marks.write_marks(merged, marks, merged_ms, ffmpeg)
                except Exception:
                    # The book is still joined; the marks are tried again, and reported on, once it is imported
                    self._log.debug("Could not write chapter marks into the joined file yet", exc_info=True)
            self.write_tags(items[0], merged)
            images = mediafile.MediaFile(paths[0]).images
            if images:
                merged_file = mediafile.MediaFile(merged)
                merged_file.images = images
                merged_file.save()
            merged_item = library.Item.from_path(util.bytestring_path(merged))
        except Exception:
            with suppress(OSError):
                os.remove(merged)
            raise

        track = copy.copy(match.mapping[items[0]])
        track.title = match.info.album
        track.index = track.medium = track.medium_index = track.medium_total = 1
        track.length = merged_ms / 1000
        match.mapping = {merged_item: track}
        match.info.tracks = [track]
        task.items = [merged_item]
        self.early_merges[task] = {
            "merged": merged,
            "sources": paths,
            "remove_sources": moving or session.config["delete"].get(bool),
            "toppath": task.toppath,
            "marks": marks,
            "how": how,
        }

    @staticmethod
    def join_files(ffmpeg: str, paths: list[str], merged: str, total_ms: int) -> int:
        """Joins files into `merged` and returns its length, refusing a result that is not as long as its parts."""
        chapter_marks.merge_files(ffmpeg, paths, merged)
        merged_ms = round(mediafile.MediaFile(merged).length * 1000)
        if not chapter_marks.lengths_agree(
            merged_ms, total_ms, chapter_marks.MERGE_TOLERANCE_RATIO, chapter_marks.MERGE_TOLERANCE_FLOOR_MS
        ):
            raise chapter_marks.ChapterError(
                f"joining its {len(paths)} files gave {merged_ms / 60000:.1f} min of audio instead of "
                f"{total_ms / 60000:.1f} min, so they were left as they are"
            )
        return merged_ms

    def finish_early_merge(self, lib, album, item, merge) -> None:
        """Clears up after a book that was joined before its import, and makes sure its marks are still there."""
        with suppress(OSError):
            os.remove(merge["merged"])  # still there if the import copied it
        if merge["remove_sources"]:
            for path in merge["sources"]:
                with suppress(OSError):
                    os.remove(path)
            if merge["toppath"]:
                with suppress(OSError):
                    util.prune_dirs(
                        os.path.dirname(merge["sources"][0]),
                        merge["toppath"],
                        clutter=beets_config["clutter"].as_str_seq(),
                    )

        marks = merge["marks"]
        if not marks:
            self._log.info(f"No chapter marks written for '{album.album}': {merge['how']}")
            return
        path = os.fsdecode(item.path)
        if not os.path.isfile(path):
            self._log.warning(
                f"The chapter marks of '{album.album}' could not be checked: {path} is no longer where it was "
                "imported to"
            )
            return
        ffmpeg = chapter_marks.find_tool(self.config["ffmpeg"].as_str())
        if chapter_marks.count_marks(path, chapter_marks.find_tool(ffmpeg or "", "ffprobe")) != len(marks):
            # Something that rewrites tags during the import, such as the scrub plugin, took them out again
            self.mark_file(item, marks, ffmpeg, self.work_directory(lib))
        self._log.info(f"Wrote {len(marks)} chapter marks into '{album.album}' ({merge['how']})")

    def on_import_end(self, lib, paths) -> None:
        """Removes what is left of the books that were joined but not imported after all."""
        for merge in (*self.early_merges.values(), *self.joined_albums.values()):
            with suppress(OSError):
                os.remove(merge["merged"])
        self.early_merges.clear()
        self.joined_albums.clear()
        with suppress(OSError):
            os.rmdir(self.work_directory_path(lib))

    def add_chapter_marks(self, lib, album) -> None:
        items = os_sorted(album.items(), key=_path_text)
        items.sort(key=lambda i: (i.disc or 0, i.track or 0))
        if not items or items[0].get("data_source") not in BOOK_DATA_SOURCES:
            return

        early = self.joined_albums.pop(album.id, None)
        if early and len(items) == 1:
            self.finish_early_merge(lib, album, items[0], early)
            return

        extensions = {chapter_marks.extension(i.path) for i in items}
        if len(extensions) != 1 or extensions.pop() not in chapter_marks.SUPPORTED_EXTENSIONS:
            self._log.info(f"No chapter marks written for '{album.album}': its files are not all MP3, Opus or M4B")
            return

        gone = [i for i in items if not os.path.isfile(util.syspath(i.path))]
        if gone:
            self._log.warning(
                f"No chapter marks written for '{album.album}': {util.displayable_path(gone[0].path)} is no longer "
                "where it was imported to. Is something else moving files out of the library folder?"
            )
            return

        ffmpeg = chapter_marks.find_tool(self.config["ffmpeg"].as_str())
        if len(items) == 1 and not self.config["replace_chapter_marks"]:
            existing = chapter_marks.count_marks(
                os.fsdecode(items[0].path), chapter_marks.find_tool(ffmpeg or "", "ffprobe")
            )
            if existing and existing > 1:
                self._log.info(f"'{album.album}' already has {existing} chapter marks, which were kept")
                return

        book = self.chapters_for(album, items[0])
        lengths_ms = [round((i.length or 0) * 1000) for i in items]
        titles = [i.title or pathlib.Path(os.fsdecode(i.path)).stem for i in items]
        marks, how = chapter_marks.choose_marks(
            book.chapters if book else [], lengths_ms, titles, book.runtime_length_ms if book else 0
        )
        self.write_chapter_marks(lib, album, items, marks, how, sum(lengths_ms), ffmpeg, self.work_directory(lib))

    def work_directory(self, lib) -> str | None:
        """
        A folder beside the library for files that are still being written, or None if there cannot be one.

        Half-written files are kept out of the library folder because a program watching that
        folder may move them away before they are finished.
        """
        library_dir = os.path.abspath(os.fsdecode(lib.directory))
        workdir = self.work_directory_path(lib)
        try:
            os.makedirs(workdir, mode=0o700, exist_ok=True)
            if os.path.islink(workdir):
                return None  # never write through a link someone else may have put there
            # A finished file is renamed into the library, which only works within one filesystem
            if os.stat(workdir).st_dev != os.stat(library_dir).st_dev or not os.access(workdir, os.W_OK):
                os.rmdir(workdir)
                return None
        except OSError:
            return None
        return workdir

    @staticmethod
    def work_directory_path(lib) -> str:
        return os.path.join(os.path.dirname(os.path.abspath(os.fsdecode(lib.directory))), WORK_DIRECTORY_NAME)

    def write_chapter_marks(self, lib, album, items, marks, how, total_ms, ffmpeg, workdir) -> None:
        if len(items) > 1:
            if not self.config["merge_files"]:
                return
            library_dir = os.path.join(os.fsdecode(lib.directory), "")
            if not all(os.fsdecode(i.path).startswith(library_dir) for i in items):
                self._log.info(f"'{album.album}' was imported in place, so its files were not joined into one")
                return
            if not ffmpeg:
                self._log.warning(f"ffmpeg was not found, so the files of '{album.album}' were not joined into one")
                return
            # The marks go into the joined file before it takes its place in the library
            self.merge_book(album, items, total_ms, ffmpeg, marks, workdir)
        elif marks:
            self.mark_file(items[0], marks, ffmpeg, workdir)

        if marks:
            self._log.info(f"Wrote {len(marks)} chapter marks into '{album.album}' ({how})")
        else:
            self._log.info(f"No chapter marks written for '{album.album}': {how}")

    def mark_file(self, item, marks, ffmpeg, workdir=None) -> None:
        """Writes chapter marks into the file of `item`."""
        path = os.fsdecode(item.path)
        images = None
        finish = None
        if chapter_marks.extension(path) in chapter_marks.MP4_EXTENSIONS:
            images = mediafile.MediaFile(path).images

            def finish(rewritten: str) -> None:
                # Rewriting an MP4 keeps only the tags ffmpeg knows about. The rest are put back
                # before the rewritten file takes the place of the original, so that the file in
                # the library changes once and is complete when it does.
                self.write_tags(item, rewritten)
                copy = mediafile.MediaFile(rewritten)
                if images and not copy.images:
                    copy.images = images
                    copy.save()

        chapter_marks.write_marks(
            path, marks, round((item.length or 0) * 1000), ffmpeg, before_replace=finish, workdir=workdir
        )
        with suppress(OSError):
            item.mtime = item.current_mtime()
        item.store()

    def write_tags(self, item, path: str | None = None) -> None:
        """Writes an item's tags, to another file than its own if `path` is given, from inside an event handler."""
        # Beets raises this plugin's log level while a handler runs and refuses to start another
        # of its handlers ("write") in that state
        level = self._log.level
        self._log.setLevel(logging.NOTSET)
        try:
            item.write(path=util.bytestring_path(path) if path else None)
        finally:
            self._log.setLevel(level)

    def chapters_for(self, album, item) -> BookChapters | None:
        """The catalogue's chapters for an imported book, fetched again if this run has not seen them."""
        if album.mb_albumid in self.book_chapters:
            return self.book_chapters[album.mb_albumid]
        asin = album.get("asin") or item.get("asin")
        if not asin:
            return None
        try:
            region = item.get("region") or self.config["region"].get()
            return get_book_info(asin, region, self.config["source"].as_choice(METADATA_SOURCES))[1]
        except Exception:
            self._log.debug(f"Could not fetch chapters for {asin}", exc_info=True)
            return None

    def merge_book(self, album, items, total_ms: int, ffmpeg: str, marks, workdir) -> None:
        """Joins a book's files in the library into one, which replaces them."""
        first = items[0]
        first_path = os.fsdecode(first.path)
        merged = os.path.join(
            workdir or os.path.dirname(first_path), f".merged-{os.getpid()}{chapter_marks.extension(first_path)}"
        )
        try:
            self.join_files(ffmpeg, [os.fsdecode(i.path) for i in items], merged, total_ms)
            images = mediafile.MediaFile(first_path).images
            if not images and album.artpath and os.path.isfile(album.artpath):
                with open(album.artpath, "rb") as art:
                    images = [mediafile.Image(art.read(), type=mediafile.ImageType.front)]

            old_paths = [i.path for i in items]
            first.path = util.bytestring_path(merged)
            first.title = album.album
            first.track = 1
            first.tracktotal = 1
            self.write_tags(first)
            merged_file = mediafile.MediaFile(merged)
            if images:
                merged_file.images = images
                merged_file.save()
            for field in ("length", "bitrate", "samplerate", "bitdepth", "channels", "format"):
                first[field] = getattr(merged_file, field, None) or first.get(field)
            if marks:
                self.mark_file(first, marks, ffmpeg, workdir)
            first.mtime = first.current_mtime()
            first.store()
        except Exception:
            with suppress(OSError):
                os.remove(merged)
            raise

        # The joined file is in the library from here on; the files it was made from go
        for item in items[1:]:
            item.remove(delete=True, with_album=False)
        with suppress(OSError):
            os.remove(old_paths[0])
        first.move()
        self._log.info(f"Joined the {len(items)} files of '{album.album}' into one")

    def track_for_id(self, track_id: str) -> None:
        self._log.debug("Searching for track {}", track_id)
        return None

    def item_candidates(self, item, artist, title) -> list[TrackInfo]:
        """Returns a list of TrackInfo objects for individual track search.

        Audiobooks are not searched by individual tracks, so this returns an empty list.
        """
        self._log.warning(
            "item_candidates returning empty list since searching for specific tracks in audiobooks doesn't make sense"
        )
        return []

    @staticmethod
    def on_write(item, path, tags) -> None:
        # Strip unwanted tags that Beets automatically adds
        tags["mb_albumid"] = None
        tags["mb_trackid"] = None
        tags["lyrics"] = None
        tags["bpm"] = None
        if path.endswith(b"m4b"):
            # audiobook media type, see https://exiftool.org/TagNames/QuickTime.html
            tags["desc"] = tags.get("comments")
            tags["itunes_media_type"] = 2
            if tags.get("series_name"):
                tags["show_movement"] = 1
            with suppress(Exception):
                # The "mvi" tag for m4b files only accepts integers
                tags["mvi"] = int(tags.get("series_position"))

    def fetch_art(self, session, task) -> None:
        # Only fetch art for albums
        if task.is_album:
            if task.album.artpath and os.path.isfile(task.album.artpath):
                # Album already has art (probably a re-import); skip it.
                return

            if task.choice_flag not in (importer.Action.APPLY, importer.Action.RETAG):
                return

            cover_url = self.cover_art_urls.get(task.album.asin) or self.cover_art_urls.get(
                getattr(task.match.info, "album_id", None) if getattr(task, "match", None) else None
            )
            author = task.album.albumartist
            title = task.album.album
            if not cover_url:
                self._log.debug(f"No cover art found for {title} by {author}.")
                return

            try:
                cover_path = self.fetch_image(cover_url)
                self.cover_art[task] = cover_path
            except Exception:
                self._log.warning(
                    f"Error while downloading cover art for {title} by {author} from {cover_url}", exc_info=True
                )

    def fetch_image(self, url) -> bytes:
        """Downloads an image from a URL and returns a path to the downloaded image."""
        image = make_request(url)
        # The URL comes out of an API response, so only a known image extension is taken from it
        ext = os.path.splitext(urllib.parse.urlsplit(url).path)[1].lower()
        with NamedTemporaryFile(suffix=ext if ext in IMAGE_EXTENSIONS else ".jpg", delete=False) as fh:
            fh.write(image)
        self._log.debug("downloaded art to: {0}", util.displayable_path(fh.name))
        return util.bytestring_path(fh.name)

    def on_import_task_files(self, task, session) -> None:
        if task in self.early_merges:
            self.joined_albums[task.album.id] = self.early_merges.pop(task)
        if task in self.asis_filled:
            self.asis_filled.discard(task)
            if beets_config["import"]["write"].get(bool):
                for item in task.imported_items():
                    self.write_tags(item)
        self.write_book_description_and_narrator(task.imported_items())
        if self.config["fetch_art"] and task in self.cover_art:
            cover_path = self.cover_art.pop(task)
            try:
                task.album.set_art(cover_path, True)
                task.album.store()
            finally:
                with suppress(OSError):
                    os.remove(cover_path)  # the album has its own copy

    def write_book_description_and_narrator(self, items) -> None:
        """Write description.txt, reader.txt and cover art"""
        if len(items) == 0:
            return

        item = items[0]
        destination = os.path.dirname(item.path)

        # A book known only by its names has neither, and an empty file tells nobody anything
        if self.config["write_description_file"] and item.comments:
            description = item.comments
            with open(os.path.join(destination, b"desc.txt"), "w", encoding="utf-8") as f:
                f.write(description)

        if self.config["write_reader_file"] and item.composers:
            narrator = ", ".join(item.composers)
            with open(os.path.join(destination, b"reader.txt"), "w", encoding="utf-8") as f:
                f.write(narrator)

    def on_album_matched(self, match) -> None:
        """Adjust final album matches to align tracks with imported files where needed."""
        if match.info.data_source not in (self.data_source, *OTHER_DATA_SOURCES):
            return

        # AlbumMatch carries matched and unmatched items separately; use both so
        # manual ASIN matches can align against the full import task.
        all_items = match.items + match.extra_items
        # Tracks become the files themselves, unless there is one file per chapter of the catalogue
        self.maybe_align_tracks_with_items(match.info, all_items, is_likely_match=True)
        self.keep_file_order(match)

    # ------------------------------ gathering scattered parts ------------------------------ #

    def commands(self):
        command = ui.Subcommand(
            "audible-gather",
            help="gather books whose parts each sit in a folder of their own, ready to import",
        )
        command.parser.usage = "%prog audible-gather [options] FOLDER..."
        command.parser.add_option(
            "-p", "--pretend", action="store_true", help="show what would be gathered, move nothing"
        )
        command.parser.add_option("-y", "--yes", action="store_true", help="gather every book found without asking")
        command.func = self.gather_command
        return [command]

    def gather_command(self, lib, opts, args) -> None:
        if not args:
            raise ui.UserError(
                "name the folder that holds the scattered parts, e.g. beet audible-gather ~/Downloads/review"
            )
        for directory in args:
            directory = os.path.abspath(os.path.expanduser(directory))
            if not os.path.isdir(directory):
                raise ui.UserError(f"not a folder: {directory}")
            books = gathering.find_books(gathering.part_folders(directory), gathering.gathered_parts(directory))
            if not books:
                ui.print_(f"{directory}: no book found in parts here")
                continue
            for book in books:
                self.offer_to_gather(directory, book, opts)

    def offer_to_gather(self, directory: str, book, opts) -> None:
        """Shows one book found in parts and, unless told otherwise, asks before gathering it."""
        seconds = 0.0
        for part in book.parts:
            for entry in os.scandir(os.path.join(directory, part)):
                if entry.name.lower().endswith(gathering.AUDIO_EXTENSIONS):
                    with suppress(Exception):
                        seconds += mediafile.MediaFile(entry.path).length or 0
        hours, minutes = divmod(round(seconds / 60), 60)
        count = f"{len(book.parts)} part{'s' if len(book.parts) > 1 else ''}"
        joining = os.path.isdir(os.path.join(directory, book.name))
        notes = [f"{count} to add to the folder already there" if joining else count, f"{hours}h {minutes:02d}m"]
        if book.missing:
            notes.append(colorize("text_warning", gathering.describe_missing(book.missing)))
        if seconds / len(book.parts) > gathering.LONG_PART_SEC:
            notes.append(colorize("text_warning", "long parts: these may be separate books"))
        ui.print_(f"{book.name} ({', '.join(notes)})")
        ui.print_(f"    {book.parts[0]}  ...  {book.parts[-1]}")
        if opts.pretend or not (opts.yes or ui.input_yn("    Gather into one folder (Y/n)?")):
            return
        left = gathering.gather(directory, book)
        for path in left:
            ui.print_(f"    left in place, a file of that name is already there: {path}")
        ui.print_(f"    gathered into {os.path.join(directory, book.name)}")

    def keep_file_order(self, match) -> None:
        """
        Pairs a book's files with its tracks in the order of the files' names.

        Beets pairs them by likeness, which suits an album of songs with different titles. A book's
        parts are all called much the same, and their lengths differ from the catalogue's whenever
        the recording does, so likeness shuffles them: the 33rd file becomes the 4th track, and the
        book would be joined in that order. The names are the only order a book's files have.
        """
        all_items = match.items + match.extra_items
        tracks = match.info.tracks
        if len(all_items) < 2 or len(all_items) != len(tracks):
            return
        pairs = in_file_order(all_items, tracks)
        match.mapping = dict(pairs)
        match.extra_items = []
        match.extra_tracks = []
        match.distance = distance(get_most_common_tags(all_items), match.info, pairs, 0)

    def before_choose_candidate_event(self, session, task) -> list[PromptChoice]:
        return [PromptChoice("n", "regioN switch", self.book_level_region_switch)]

    def book_level_region_switch(self, session, task) -> None:
        """Prompts the book level region value"""
        available_region_codes = ", ".join(colorize("text_diff_added", reg) for reg in AUDIBLE_REGIONS)

        # config level region code
        current_config_region_code = self.config["region"].get()

        # book level region code
        book_region_code = get_item_region(task.items[0])
        if book_region_code is None:
            current_book_region_code = "--"
            ui_current_config_region_code = colorize("text_highlight_minor", current_config_region_code)
            ui_current_book_region_code = colorize("text_highlight_minor", current_book_region_code)
        else:
            current_book_region_code = book_region_code
            ui_current_config_region_code = colorize("text_faint", current_config_region_code)
            ui_current_book_region_code = colorize("text_highlight_minor", current_book_region_code)

        message = (
            f"Enter region code "
            f"({available_region_codes}) "
            f"[{ui_current_config_region_code}]"
            f"[{ui_current_book_region_code}]: "
        )

        color_name = "text_highlight_minor"
        region_code = ui.input_(message)

        if region_code in AUDIBLE_REGIONS:
            task.items[0]["region"] = region_code
            if current_book_region_code != region_code:
                color_name = "changed"
                current_book_region_code = region_code

        ui.print_("Current book region code:", colorize(color_name, current_book_region_code))

        task.lookup_candidates()


def get_item_region(item) -> str | None:
    """Get the value of the 'region' field, if it is available, or can be extracted from 'album_url'."""
    available_field_names = item.keys()
    album_url = None
    region = None

    if "album_url" in available_field_names:
        album_url = item["album_url"]

    if "region" in available_field_names:
        region = item["region"]

    # The current value of the 'region' field takes precedence over the value extracted from the 'album_url' field.
    if (region is not None) and (region in AUDIBLE_REGIONS):
        result = region
    elif album_url is not None:
        result = get_audible_album_region(album_url)
    else:
        result = None
    return result


def _path_text(item) -> str:
    """An item's path as text. Natural sorting only reads numbers in text: bytes sort as "1, 10, 2"."""
    return os.fsdecode(item.path)


def in_file_order(items, tracks) -> list[tuple]:
    """Each file with the track it is, going by the natural order of the files' paths ("2" before "10")."""
    ordered = os_sorted(items, key=_path_text)
    return list(zip(ordered, sorted(tracks, key=lambda t: (t.medium or 0, t.index or 0)), strict=True))


def _task_key(items) -> frozenset:
    return frozenset(i.path for i in items)


def gather_evidence(items) -> Evidence:
    """Collects everything about a folder of files that hints at which book it is."""
    paths = [pathlib.Path(i.path.decode(errors="replace")) for i in items]
    folder = paths[0].parent
    # "Book/CD1/01.mp3": the folder that names the book is one level up
    if re.fullmatch(r"(?i)(cd|disc|disk|part)\s*\d+", folder.name.strip()):
        folder = folder.parent
    likelies = get_most_common_tags(items)
    return Evidence(
        folder=folder.name,
        parent_folder=folder.parent.name,
        file_names=[p.name for p in os_sorted(paths)],
        album=likelies.get("album") or "",
        artist=likelies.get("artist") or "",
        titles=list(dict.fromkeys(i.title for i in items if i.title)),
        duration_sec=sum(i.length or 0 for i in items),
        file_count=len(items),
    )


def rank_by_duration(candidates, evidence: Evidence) -> list[Candidate]:
    """Orders candidates by how close their runtime is to the files, closest first."""
    if not evidence.duration_sec:
        return list(candidates)
    return sorted(candidates, key=lambda c: abs(c.runtime_min * 60 - evidence.duration_sec) if c.runtime_min else 1e12)


def _share_penalty_with(plugin, data_sources) -> None:
    """Has Beets treat these source names as this plugin's own when it scores a match.

    Beets looks the penalty for a change of source up by name and charges its default, which is enough
    to stop a match being applied by itself, for a name no plugin answers to.
    """
    lookup = metadata_plugins.get_penalty
    if getattr(lookup, "audible_sources", None) == tuple(data_sources):
        return

    def get_penalty(data_source):
        if data_source in data_sources:
            return plugin.data_source_mismatch_penalty
        return lookup(data_source)

    get_penalty.audible_sources = tuple(data_sources)
    metadata_plugins.get_penalty = get_penalty


def describe_origin(candidate: Candidate) -> str:
    """Says where an identified book was found, for the log."""
    if candidate.source == "storytel":
        return f"Storytel {candidate.asin.removeprefix('storytel-')}"
    return f"{candidate.asin}, Audible {candidate.region}".rstrip(", ")
