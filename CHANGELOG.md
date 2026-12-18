# Changelog

## v2.3.4 (2026-12-18)

### Fix

- "Use as-is" no longer keeps what the fromfilename plugin guessed from a download's file name (`tmp - 52187` became artist `tmp`, title `52187`) over the tags ffprobe finds in the file or the book's folder name. A guess is kept only for a field nothing better is found for.
- A lone file whose title is just "Title by Author", with the author confirmed by the folder name, is titled "Title".

## v2.3.3 (2026-12-18)

### Fix

- A book that could not be identified automatically, with files that have no album tag, is now searched for by the title and author its folder name gives ("Author - Title"), instead of by whatever the files held. Before, Beets searched with the `fromfilename` plugin's guess from the file name, so `Akihiro Hasegawa - This is Ikigai 365/This-is-Ikigai-365.mp3` was searched for as "This" and offered ten unrelated books. The folder name is trusted over the AI step's reading of it; the AI's reading is used when the folder does not split into author and title. Only empty tags are filled, in memory, and they are put back when the book is skipped or imported as-is.

## v2.3.2 (2026-12-18)

### Fix

- A book imported with "Use as-is" (U) whose tags Beets could not read reached the library named after its file, with no author or album. This happens with M4B files written in QuickTime style, whose tags ffprobe and Audiobookshelf see but Beets does not. On U the plugin now fills in only the empty title, author, album artist, album, year, narrator, genre and description: first from the tags ffprobe finds in the file, then from the file and folder names (`Author - Title`, or `Title by Author` for a lone file in a folder of the same name). A tag Beets did read is never changed. With `import: write: yes` the filled tags are written to the file.

## v2.3.1 (2026-12-14)

### Fix

- `beet audible-gather` left a part in its own folder when the rest of its book had already been gathered, since one folder alone is not a group. Such a part is now recognised by the files already together and added to their folder.

## v2.3.0 (2026-12-14)

### Feat

- New command `beet audible-gather FOLDER` for downloads that put every part of a book in a folder of its own (`01 Title/01 Title.mp3`, `Title-Part02/...`). It groups the folders whose names differ only in a number, reports the parts, total length and any numbers the run skips, and after asking moves each book's parts into one folder that can be imported as a book. `--pretend` moves nothing; `--yes` does not ask.

## v2.2.1 (2026-12-13)

### Fix

- A book's files are paired with its tracks in the order of their names. Beets pairs them by likeness, which shuffled the parts of a book whose files all carry the same title or differ in length from the catalogue's edition, and the book was then joined in that shuffled order.
- Natural sorting of file names now works: files numbered without leading zeros (`1`, `2`, ... `10`) were ordered `1, 10, 2`.
- When every file of a joined book has the same title, its chapter marks are named "Part 1", "Part 2" and so on.

## v2.2.0 (2026-12-10)

### Feat

- A book that neither Audible nor Storytel has is no longer left with "No matching release found". The plugin offers one candidate made of the title and author it read from the file and folder names (or the AI step's reading of them, if that is set up), marked as coming from "File names". Nothing else is filled in and nothing is looked up, so the book is filed under its author and title and keeps the tags, cover and chapter marks it already has. Turn it off with `tag_from_names: false`.

### Fix

- Empty `desc.txt` and `reader.txt` files are no longer written for a book without a description or narrator.

## v2.1.0 (2026-12-04)

A review of the code before wider use. No change in behaviour for a normal import.

### Fix

- Only https URLs are fetched. A cover URL out of an API response can no longer name a local file.
- Book ids, which are read from file tags and folder names, are escaped before they go into a request URL.
- Requests time out after 30 seconds instead of waiting forever, responses are limited in size, and a server can make an import wait at most a minute before a retry.
- A Goodreads API key is no longer printed when a request fails.
- ffmpeg and ffprobe are restricted to local files, and a file name containing a line break is refused instead of being written into the list ffmpeg reads.
- The folder for half-written files is private to the user, and a symbolic link in its place is not followed.
- Downloaded covers are removed from the temporary folder once the album has its copy.
- `desc.txt`, `reader.txt` and `metadata.yml` are read and written as UTF-8 whatever the system's locale is.
- A damaged AI matching cache is ignored instead of stopping the import.

## v2.0.6 (2026-12-04)

### Fix

- AI matching no longer fails with "Connection error." on machines that have an older `brotli` package installed. The API answered in Brotli, which the SDK's HTTP library could not decode with that package (`process() takes no keyword arguments`); the plugin now asks for gzip instead.
- When the AI model's API cannot be reached, the import log now says what stopped the connection (name lookup, timeout, certificate, proxy) instead of only "Connection error."

## v2.0.5 (2026-12-04)

### Fix

- An MP3 book with more than 255 chapters can now be marked. An ID3 table of contents holds 255 entries at most, which made writing the marks fail with `ValueError: bytes must be in range(0, 256)` and left the book unjoined. Such a book now gets one table per 255 chapters under a top-level one.
- A book whose chapter marks cannot be written is still joined into one file before the import.

## v2.0.4 (2026-12-04)

### Fix

- A book in several files is now joined before Beets moves or copies it, instead of afterwards. The library used to receive the separate files first and the joined file later, so a program watching the library folder ended up with both. It now only ever receives the one finished file. When importing with `move`, the separate files are deleted from the source folder once the import has succeeded.

## v2.0.3 (2026-12-04)

### Feat

- A single-file book that already has chapter marks now keeps them and is not rewritten. The new `replace_chapter_marks` option brings back the old behaviour of replacing them with the catalogue's.

### Fix

- Files that are still being written are kept in a `.beets-audiobooks-work` folder beside the library instead of inside it, so a program watching the library folder cannot move a half-written file away. This is what made ffmpeg fail with "Unable to re-open ... output file for shifting data".

## v2.0.2 (2026-12-04)

### Fix

- Chapter marks and folder watchers: a book in the library now changes once and is complete when it does. An M4B's tags are restored on the marked copy before it replaces the original, a joined book gets its marks before it takes its place, and files being joined or rewritten are touched every second so that a watcher waiting for them to stop changing leaves them alone. A file that is moved away mid-way is reported as such, and no second copy is left behind.

## v2.0.1 (2026-12-04)

### Fix

- A book whose ASIN is in its tags or file names is now looked up in the region that actually sells it. Audible answers for a book it does not sell in a region with an empty product, which was taken for the book and made automatic matching fail with `KeyError: 'title'`.
- A candidate whose runtime is clearly not the length of the files is no longer scored as if it were. Its tracks keep the catalogue's length, so Beets penalises the difference and shows it at the prompt, instead of ranking a shorter or longer edition first on the strength of its title.
- A debug log line about searches could raise a logging error instead of being printed.

## v2.0.0 (2026-12-04)

First release as `beets-audiobooks`. The project was forked from `beets-audible` 1.7.1 and is now developed and versioned separately. Inside Beets the plugin is still called `audible`, so existing configs keep working, but the two packages cannot be installed together: run `pip uninstall beets-audible` first.

### Feat

- Chapter marks: every imported book is left as one file with its chapters marked inside it (MP3, Opus, M4B/M4A). A book that came as several files is joined into one without re-encoding. See "Chapter marks" in the readme; turn it off with `chapter_marks: false`, or keep files apart with `merge_files: false`.
- Books described by a `metadata.yml` get chapter marks too.
- `config.yaml.example`: a complete, commented Beets config with every option at its default. The readme is reorganised around it and now gives the install command for this fork.
- Automatic matching: books are identified from file and folder names, tags and the total length of the files before Beets compares anything, so untagged or badly tagged books can be applied without a prompt. See "Automatic matching" in the readme. Turn it off with `auto_match: false`.
- Books missing from the configured Audible region are looked for in `fallback_regions` (default `uk`, `ca`, `in`, `au`), both by automatic matching and by the ordinary search.
- Books on no Audible region are looked for on Storytel and tagged from it. Turn it off with `storytel: false`. Such a book is shown and stored with `Storytel` as its source rather than `Audible`.
- Optional AI step for names that plain matching cannot read. Install `beets-audible[ai]` and set `ai_api_key` or `ANTHROPIC_API_KEY`.
- Book details and chapters are now fetched directly from Audible's API instead of through Audnex, which was failing for a noticeable share of books. Set `source: audnex` to get the previous behaviour.
- A book whose chapter data is unavailable (a podcast, for example) is no longer discarded as a candidate. It is tagged from its book details, with tracks taken from the files.

### Fix

- Requests refused with a 4xx status other than 429 are no longer retried.
- A search result without a release date no longer discards every result of that search.
- Tracks built from untagged files take the file name as their title instead of an empty one.

## v1.7.1 (2026-09-16)

### Fix

- Change the import prompt shortcut for switching a book's region from `R` to `N`. Beets 2.14.0 added a built-in `R` (Rescan directory) choice, which caused the plugin's choice to be dropped with a conflict warning on every import.

## v1.7.0 (2026-09-14)

### Breaking Changes

- Update to require Beets 2.14.0

### Other

- Build with `uv_build>=0.12.0,<0.13.0`, fixes #87

## v1.6.0 (2026-06-26)

### Breaking Changes

- Update to require Beets 2.12.0

## v1.5.0 (2026-06-03)

### Breaking Changes

- Update to Beets 2.11.0
- Stop registering a custom `subtitle` media field and rely on Beets 2.11's built-in subtitle field. As a result, M4B freeform subtitle tag writes are no longer added by this plugin.

## v1.4.0 (2026-03-22)

### Breaking Changes

- Require Beets `>=2.7.1,<2.8`

### Fix

- Update Confuse to v2.2.0 to match the version Beets uses. Fixes #84

## v1.3.1 (2026-02-08)

### Fix

- Require `confuse<2.2` to work around error when running in Docker, see #84
- Require `mediafile<0.14.0` to work around error when running in Docker, see #83

## v1.3.0 (2026-02-08)

### Breaking Changes

- Require Beets `>=2.6.1,<2.7`
- Require Python `>=3.10`

### Fix

- Use the newly introduced `album_matched` event to align tracks for manual ASIN matches instead of relying on import-task state
- Update use of deprecated Beets APIs (`PromptChoice` import path and logger warnings)

## v1.2.1 (2025-11-16)

### Fix

- Syntax error which broke the plugin when importing audiobooks

## v1.2.0 (2025-11-16)

### Fix

- Entering an asin manually dring import now runs the chapter detection logic, preventing chapter mismatches from appearing

### Internal

- Switch to using the uv build backend
- Use Ruff for formatting and linting

## v1.1.0 (2025-10-14)

### Breaking Changes

- Bump Beets version requirement to v2.5.x instead of 2.x, since Beets makes breaking changes even for minor releases
- Bump minimum Python requirement to 3.9 to match Beets

### Fix

- Account for breaking changes in Beets 2.5.0

## v1.0.2 (2025-05-19)

### Fix

- Disable reading and writing of the `WOAF` tag for MP3 files to work around an [upstream bug in Beets](https://github.com/Neurrone/beets-audible/issues/71)

### Dependencies

- Bumped markdownify from 0.14 to be compatible with v1.x

## v1.0.1 (2024-12-19)

### Fix

- Loosen version constraints so that things like non-major Beets updates won't conflict with Beet-audible's dependency requirements

## v1.0.0 (2024-11-03)

### Breaking Changes

- Bump Beets version requirement to v2.0.0
- Bump minimum support Python version to 3.8

### Feature

- Add ability to remove series-related info from title and subtitle
- Add support for other Audible regions besides the US, which is the default

### Fix

- When rate-limited by Audible, use `retry-after` response header to wait the appropriate amount of time before retrying

## v0.1.0 (2022-11-27)

- Initial release
