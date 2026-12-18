# Beets-audiobooks: Organize Your Audiobook Collection With Beets

This is a plugin that lets [Beets](https://beets.io) manage an audiobook collection. Point it at a folder of audiobooks and it will:

- **work out which book each folder is**, even when the files are untagged or badly named, from their names, tags and total length;
- **fetch the book's details** directly from Audible, looking in other Audible regions and then on Storytel when a book is missing;
- **write the tags** players expect (author, narrator, series, description, cover and more);
- **leave each book as one file with chapter marks in it**, joining multi-file books without re-encoding;
- **file it** in a folder layout that Plex, Audiobookshelf and Booksonic understand.

This project began as a fork of [Neurrone/beets-audible](https://github.com/Neurrone/beets-audible) and is now developed separately as `beets-audiobooks`. It differs from the original in four ways: book details come from Audible's own API instead of the [Audnex API](https://github.com/laxamentumtech/audnexus) (still available with `source: audnex`), books are identified automatically, other Audible regions and Storytel are searched as fallbacks, and chapter marks are written into the files.

Inside Beets the plugin is still called `audible`, so a config written for the original keeps working. For the same reason the two cannot be installed together: run `pip uninstall beets-audible` before installing this one.

## Contents

- [Installation](#installation)
- [Configuration](#configuration)
- [Usage](#usage)
- [Books that arrive in scattered parts](#books-that-arrive-in-scattered-parts)
- [Automatic matching](#automatic-matching)
- [Chapter marks](#chapter-marks)
- [Importing non-Audible content](#importing-non-audible-content)
- [Goodreads for original work first published date](#goodreads-for-original-work-first-published-date)
- [Folder structure](#folder-structure)
- [Tags written](#tags-written)
- [Known limitations](#known-limitations)
- [Privacy and safety](#privacy-and-safety)
- [Plex integration](#plex-integration)

## Installation

You need Python 3.10 or newer, Beets 2.14, and `ffmpeg` on your PATH (used to join multi-file books and to write chapter marks into M4B/M4A files). To run from source instead, see [development setup](development.md).

1. Install the latest release. Each release on the [releases page](https://github.com/JaegerMaster/beets-audiobooks/releases) has a `.whl` file attached; give its address to pip:

   ```sh
   pip install "https://github.com/JaegerMaster/beets-audiobooks/releases/download/v2.3.3/beets_audiobooks-2.3.3-py3-none-any.whl"
   ```

   Or install the current state of the `main` branch:

   ```sh
   pip install "git+https://github.com/JaegerMaster/beets-audiobooks.git"
   ```

   To also use the optional AI step of automatic matching, add the `ai` extra:

   ```sh
   pip install "beets-audiobooks[ai] @ git+https://github.com/JaegerMaster/beets-audiobooks.git"
   ```

   If the original `beets-audible`, or an earlier install of this project under that name, is present, remove it first with `pip uninstall beets-audible`.

2. Set up a Beets config for audiobooks, separate from any music library. Copy [`config.yaml.example`](config.yaml.example) to your Beets config location (`beet config -p` prints it) and change the paths. See [Configuration](#configuration).

3. Run `beet version` and check that `audible` appears in the list of plugins.

### With Docker

Running Beets in Docker makes it easy to keep an installation dedicated to audiobooks.

1. Create the following folder structure:

   ```
   beets
     config/
     scripts/
       install-deps.sh # see step 3
     docker-compose.yml # see step 2
   ```

2. Save the following as the docker-compose file:

   ```yaml
   ---
   services:
     beets:
       # pinning because of breaking changes in the lscr.io images even on the same minor version
       image: lscr.io/linuxserver/beets:2.14.0-ls352
       container_name: beets-audiobooks
       environment:
         # Update as needed
         - PUID=1000
         - PGID=1000
         - TZ=Asia/Singapore
         # - ANTHROPIC_API_KEY=sk-ant-... # only for the optional AI step
       volumes:
         - ./config:/config
         - ./scripts:/custom-cont-init.d
         - /path/to/audiobooks:/audiobooks
         - /path/to/import/books/from:/input
       restart: unless-stopped
   ```

3. Save the following under `scripts/install-deps.sh`:

   ```sh
   #!/bin/bash
   echo "Installing dependencies..."
   pip install --no-cache-dir "git+https://github.com/JaegerMaster/beets-audiobooks.git"
   ```

   If `pip` reports that `git` is missing, install from the archive instead: `pip install --no-cache-dir "https://github.com/JaegerMaster/beets-audiobooks/archive/refs/heads/main.zip"`.

4. Spin up the container: `docker compose up -d`
5. Copy [`config.yaml.example`](config.yaml.example) to `config/config.yaml`, add `web` to its `plugins` line, and adjust it.
6. In the container, run `beet version` and check that `audible` appears in the list of plugins, and `ffmpeg -version` to check that ffmpeg is present.

## Configuration

[`config.yaml.example`](config.yaml.example) is a complete, commented Beets config with every option of this plugin at its default value. The options most worth knowing:

| Option | Default | What it does |
| --- | --- | --- |
| `region` | `us` | The Audible region searched first. One of `au`, `ca`, `de`, `es`, `fr`, `in`, `it`, `jp`, `us`, `uk` |
| `fallback_regions` | `[uk, ca, in, au]` | Other Audible regions to try, in order, when `region` does not have the book |
| `storytel` | `true` | Look on Storytel for a book no Audible region has |
| `source` | `audible` | `audible` asks Audible directly; `audnex` uses the Audnex API |
| `auto_match` | `true` | Identify books before Beets compares anything, so they are tagged without a prompt |
| `tag_from_names` | `true` | When no catalogue has a book, offer its title and author as the file and folder names give them |
| `ai_match` | `true` | Let an AI model read names plain matching cannot. Inactive until an API key is set |
| `ai_api_key` | none | Anthropic API key. The `ANTHROPIC_API_KEY` environment variable works too |
| `chapter_marks` | `true` | Write chapter marks into every imported book |
| `merge_files` | `true` | Join a book that came as several files into one file |
| `replace_chapter_marks` | `false` | Replace the chapter marks a single-file book already has with the catalogue's |
| `ffmpeg` | `ffmpeg` | The ffmpeg to use, as a name on your PATH or a full path |
| `match_chapters` | `true` | When a book has as many files as chapters, title each file after its chapter |
| `fetch_art` | `true` | Download the cover |
| `data_source_mismatch_penalty` | set it to `0.0` | Keeps a re-import from being penalised when a book's source changed |

Three settings outside the plugin's own section matter as well:

- `import: write: yes` must be on. Tags and chapter marks are only written when it is.
- `import: copy: yes` (or `move: yes`) puts books into your library. Multi-file books are only joined there, never in the folder you import from.
- `musicbrainz: enabled: no` stops Beets looking audiobooks up as music.

## Usage

Put each book in its own folder, even if it is a single file, and do not mix files from several books in one folder. Beets treats a folder as one album, and the plugin treats an album as one book.

```sh
beet import /path/to/audiobooks
```

For each folder, the plugin identifies the book ([Automatic matching](#automatic-matching)), Beets applies the tags and files it, and the plugin then joins the files and writes the chapter marks ([Chapter marks](#chapter-marks)). A book that was identified with confidence is applied without asking; for anything else Beets shows its usual prompt.

Useful variations:

```sh
beet import -q /path/to/audiobooks
```

Quiet mode: tag everything that is certain and skip the rest, without prompting. Set `import: log:` in the config to get a list of what was skipped.

```sh
beet -v import /path/to/audiobooks
```

Verbose mode: shows why each folder was or was not identified, and what was done about its chapter marks. Note that `-v` goes before `import`.

The book's details are looked for in this order:

1. A `metadata.yml` file in the folder (see [Importing non-Audible content](#importing-non-audible-content)). When present, nothing is looked up online.
2. Automatic matching, from the names, tags and length of the files.
3. A search on the album and artist tags. When automatic matching did not settle the book and the files have no album tag, the title and author are taken from a folder named `Author - Title` first (or from the AI step's reading when the folder does not split that way), so the `fromfilename` plugin's guess from a file name is not what gets searched.
4. A search on the folder name.

If a book is not matched, or is matched to the wrong one:

1. Put the book's ASIN in the folder name, for example `The Noise of War [B07X1MD5ZG]`. It is then looked up directly. The ASIN is the ten-character code in the book's Audible address.
2. Press `E` at the prompt to type the author and title yourself. To pick one of several similar books, give the ASIN as the artist and the title as the album.
3. Press `N` at the prompt to search a different Audible region for this book, or change `region` in the config.
4. If the book is on neither Audible nor Storytel, the plugin offers one match made of the title and author it read from the file and folder names, shown as coming from "File names". Accept it to file the book under that author and title; its own tags, cover and chapter marks are kept, and nothing else is filled in. In quiet mode (`-q`) such a book follows your `quiet_fallback` setting instead. For full details (narrator, description, series), describe the book in a `metadata.yml`.

When a book has exactly as many files as Audible has chapters, each file is given its chapter's title. If the files do not actually follow the chapters, set `match_chapters: false` for that import.

## Books that arrive in scattered parts

Some downloads put every part of a book in a folder of its own:

```text
01 A Nose for Mischief/01 A Nose for Mischief.mp3
02 A Nose for Mischief/02 A Nose for Mischief.mp3
A Crimson Warning-Part01/A Crimson Warning-Part01.mp3
A Crimson Warning-Part02/A Crimson Warning-Part02.mp3
```

Beets imports a folder as a book, so each part would be taken for a book a few minutes long. Gather them first:

```bash
beet audible-gather ~/Downloads/review
```

The command looks at the folders that hold exactly one audio file and groups the ones whose names differ only in a number. For each book it finds, it shows the name, the number of parts, the total length and any part numbers the run skips, and asks before it moves anything. The parts are moved into one folder named after the book, keeping their own file names, and the emptied folders are removed. Nothing is looked up online and no file is ever overwritten.

A part that turns up after the rest were gathered is found on the next run and added to the folder its book is already in.

- `-p` / `--pretend` shows what would be gathered and moves nothing.
- `-y` / `--yes` gathers every book found without asking.

Check what it reports before you say yes. A book shown with missing parts is incomplete, or has parts somewhere else. Two whole books whose names differ only in a number ("Dune 1", "Dune 2") look like two parts of one book; they are flagged as "long parts", and you answer no.

## Automatic matching

Beets decides whether to tag a book without asking by comparing the files' existing tags with what it found. Audiobook files are often untagged or badly tagged, so a correct match scores poorly and you get asked about every book.

With `auto_match` on (the default), the plugin works out which book a folder is before Beets compares anything:

1. **An ASIN in a file name, folder name or tag** (`The Noise of War [B07X1MD5ZG]`) is looked up directly.
2. **Names are cleaned up and searched several ways.** Underscores and dots become spaces, and bitrates, years, `(Unabridged)`, disc numbers and the like are dropped. Tags are searched as title and author; a folder name is searched whole and as `Author - Title` both ways round.
3. **The total length of the files is compared with Audible's runtime.** A book is only accepted when its title is in the names or tags *and* its length is within about 0.7% (at least two and a half minutes) of the files. This is what tells an abridgement, a translation or another narrator's recording apart.
4. **If that settles nothing and an Anthropic API key is set, an AI model is asked.** It is sent the file and folder names, the tags, the total length and the books Audible returned, and nothing else. It either picks one of those books or suggests what to search for. Its pick is only used if it is a book Audible returned, it is sure, and the length matches.

These steps run against each catalogue in turn until one holds a clear match: Audible in your `region`, then Audible in each of `fallback_regions`, then Storytel. A later catalogue is only asked when the earlier ones settled nothing, so a book that is on Audible US costs no extra requests.

Books tagged from Storytel get the same tags apart from the ASIN, which is left empty because it is not an Audible book, and the chapter list, which comes from your files. Their `album_url` points at the Storytel page. Storytel's search is the one behind its website and is not a documented API, so it may stop working without notice; set `storytel: false` to leave it out.

Where the files' length is unknown, a book is accepted only when its title, an author and a narrator are all named in the files.

A book identified this way is applied without a prompt, exactly as a strong match normally is. Anything left undecided goes through Beets' usual flow, so `beet import -q` tags what is certain and skips the rest for later. Run with `-v` to see why each folder was or was not identified.

One part of a book split across several folders is never matched automatically.

### Setting up the AI step

```sh
pip install "beets-audiobooks[ai] @ git+https://github.com/JaegerMaster/beets-audiobooks.git"
```

Then set `ai_api_key` in the plugin's config or export `ANTHROPIC_API_KEY`. Without a key, or with `ai_match: false`, steps 1 to 3 still run.

Only folders that steps 1 to 3 could not settle are sent, each at most twice, and every answer is remembered in `audible_ai_cache.json` next to your Beets config, so importing the same folder again costs nothing. The default model is the smallest current model; change it with `ai_model`.

## Chapter marks

Every book imported through this plugin ends up as one file with its chapter marks inside it, so any player can list and jump between chapters. This happens after Beets has copied or moved the book into your library; the folder you imported from is not changed beyond what Beets itself does to it.

- **A book that came as several files is joined into one**, without re-encoding, before Beets moves or copies anything, so the library only ever receives the one finished file. The joined file is written as a hidden temporary file beside the files it is made from, and takes the book's title. When you import with `move`, the separate files are deleted once the book is in the library; with `copy` they are left as they were. Set `merge_files: false` to keep the files apart, in which case no marks are written for that book.
- **Where the marks go** depends on what is known:
  - one file per chapter: each mark sits exactly where a file began and carries Audible's chapter title;
  - otherwise, when the audio is the length Audible gives for the book: Audible's chapter positions and titles;
  - otherwise, for a book that came as several files (a Storytel book, a podcast, a different edition): one chapter where each file began, named after the file;
  - a single file with no chapter data, or of a different length from Audible's edition, is left as it is and the import log says so. Marks at the wrong positions are worse than none.
- **A single file that already has chapter marks keeps them** and is not rewritten. Set `replace_chapter_marks: true` to have them replaced with the catalogue's whenever the lengths agree. Files that are joined always get new marks, because their own do not survive the join.
- MP3, Opus and M4B/M4A are supported. `ffmpeg` is needed for joining files and for M4B/M4A; MP3 and Opus marks are written straight into the tags.

Books imported in place (with neither `copy` nor `move`) are not joined, since their files are yours rather than the library's. Set `chapter_marks: false` to turn all of this off.

If another program watches your library folder and moves books on from it, give it a delay of a minute or more before it acts on a file, or point Beets' `directory` at the final destination instead. The plugin works on a book for a few seconds after Beets has put it in the library, longer for a large M4B or a book in many files. Files that are still being written (the joined file, and the marked copy of an M4B) are kept in a `.beets-audiobooks-work` folder beside the library folder, which is removed afterwards, and the plugin keeps the modification times of the files it is reading fresh, which is enough for watchers that wait for files to settle, but a watcher that acts the moment a file appears will take the book before its chapter marks are written. The import log then says the file was moved away; re-import the book from where it went.

If you use the `scrub` plugin, note that `beet scrub` run by hand removes the chapter marks of MP3 and Opus files along with every other tag. Scrubbing during import is fine: the marks are written after it.

## Importing non-Audible content

The plugin looks for a file called `metadata.yml` in each book's folder during import. If this file is present, it exclusively uses the info in it for tagging and skips the Audible lookup.

This is meant for audio that is on neither Audible nor Storytel. A book tagged this way gets chapter marks too: one per file when it came as several files.

Here's an example of what `metadata.yml` should look like:

```yaml
---
# These are all required fields
title: The Lord of the Rings (BBC Dramatization)
authors: ["J. R. R. Tolkien", "Brian Sibley", "Michael Bakewell"]
narrators:
  - "Ian Holm (as Frodo)"
  - "Sir Michael Hordern (as Gandalf)"
  - "Robert Stephens (as Aragorn)"
  - "John Le Mesurier"
description: |
  This audio set includes: The Fellowship of the Ring; The Two Towers; and The Return of the King.

  Undertaking the adaptation of J.R.R. Tolkien's best-known work was an enormous task, but with its first broadcast on BBC Radio 4 on March 8, 1981, this dramatized tale of Middle Earth became an instant global classic. Thrilling dramatization by Brian Sibley and Michael Bakewell it boasts a truly outstanding cast including Ian Holm (as Frodo), Sir Michael Hordern (as Gandalf), Robert Stephens (as Aragorn), and John Le Mesurier. Tolkiens tale relates the perilous attempt by Frodo Baggins and company to defeat the evil Saruman and dispose of the Ruling Ring. Brian Sibley wrote the opening and closing narration for the character of Frodo, played by Ian Holm, who now stars as Bilbo in the feature films based on The Lord of the Rings.
genres: ["fantasy"]
releaseDate: 2008-08-19
publisher: BBC Audiobooks

# optional fields
language: English # defaults to "English" if not specified
subtitle: "some subtitle"
series: The Lord Of The Rings
seriesPosition: "1-3"
```

## Goodreads for original work first published date

The plugin can search Goodreads to find the original publication date of the work the audiobook is based on by searching on the ASIN. To enable this option you need a Goodreads API key and you must set that key in the audible plugin config

```
   audible:
     goodreads_apikey: [APIKEYHERE] #optional
```

If you want this date used as the release date for the audiobook, you must set [original_date](https://beets.readthedocs.io/en/stable/reference/config.html#original-date) to yes in your beets config

## Folder structure

The example config places books like this, which can be changed by editing its `paths` section. Each book is a single file with its chapters marked inside it.

```
Terry Goodkind/
  Sword of Truth/
    1 - Wizards First Rule/
      01 - Wizards First Rule.m4b
      cover.jpg
      desc.txt
      reader.txt
George Orwell/
  Animal Farm/
    01 - Animal Farm.mp3
    cover.jpg
    desc.txt
    reader.txt
```

`desc.txt` and `reader.txt` hold the book's description and narrator.

## Tags written

The plugin writes the following tags:

| ID3 Tag                                  | Audible.com Value                                                                                                                   |
| ---------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| `TIT1` (CONTENTGROUP)                    | Series, Book #                                                                                                                      |
| `TALB` (ALBUM)                           | Title                                                                                                                               |
| `TIT3` (SUBTITLE)                        | Subtitle                                                                                                                            |
| `TPE1` (ARTIST)                          | Author, Narrator                                                                                                                    |
| `TPE2` (ALBUMARTIST)                     | Author                                                                                                                              |
| `TCOM` (COMPOSER)                        | Narrator                                                                                                                            |
| `TCON` (GENRE)                           | Genre1/Genre2                                                                                                                       |
| `TDRC` and `TDRL` (release date)         | audio publication date                                                                                                              |
| `COMM` or `desc` for m4b files (COMMENT) | Publisher's Summary                                                                                                                 |
| `TSOA` (ALBUMSORT)                       | If ALBUM only, then %Title%<br>If ALBUM and SUBTITLE, then %Title% - %Subtitle%<br>If Series, then %Series% %Series-part% - %Title% |
| `TPUB` (PUBLISHER)                       | Publisher                                                                                                                           |
| `ASIN` (ASIN)                            | Amazon Standard Identification Number                                                                                               |
| `WOAF` (WWWAUDIOFILE)                    | Audible Album URL                                                                                                                   |
| `stik` (media type), m4b only            | 2 (audiobook)                                                                                                                       |
| `shwm` (show movement), m4b only         | 1 if part of a series                                                                                                               |
| `MVNM` (MOVEMENTNAME)                    | Series                                                                                                                              |
| `MVIN` / `MVI` for m4b files (MOVEMENT)  | Series Book #                                                                                                                       |
| `TXXX_SERIES` (SERIES)                   | Series                                                                                                                              |
| `TXXX_SERIES-PART`                       | Series position                                                                                                                     |

Chapter marks are stored as `CHAP` and `CTOC` frames in MP3 files, as `CHAPTERnnn` and `CHAPTERnnnNAME` comments in Opus files, and as a chapter list in M4B/M4A files.

A book tagged from Storytel gets the same tags with two differences: the `ASIN` tag is left empty, since it is not an Audible book, and `WOAF` holds its Storytel address. Beets records `Storytel` rather than `Audible` as its `data_source`.

## Known limitations

1. A book that is a single file gets no chapter marks when there is no chapter data for it (a Storytel book, a podcast) or when its length differs from Audible's edition. See [Chapter marks](#chapter-marks).
2. `beet scrub` run by hand removes the chapter marks of MP3 and Opus files. Scrubbing during import does not.
3. A multi-file book reaches the library as one joined file. With `import: move: yes` the separate files are deleted from the folder you imported from once the import has succeeded; keep `import: copy: yes` if you want them to stay.
4. Storytel's search is not a documented API and may stop working without notice. Storytel books also carry less detail than Audible ones (no chapter list).
5. Anything that makes Beets move data (changing the path format and running an update, for example) moves the audio and the cover but leaves `desc.txt` and `reader.txt` behind, because Beets does not associate them with the album. Move them by hand.
6. One part of a book that is split across several folders is never matched automatically.

## Privacy and safety

What leaves your machine:

- **Audible** (always): search words taken from your files' names and tags, and book ids. No account or login is used.
- **Storytel** (when Audible has no match and `storytel` is on): the book's title.
- **Anthropic** (only when an API key is set): file and folder names, tags, the total length and the candidate books. No audio and no file contents.
- **Audnex** (only with `source: audnex`) and **Goodreads** (only with a Goodreads key): book ids and search words.

Every request goes over https. API keys are read from your config or the environment, are never written to the log, and are hidden by `beet config`.

What is changed on disk:

- Files are tagged, renamed and moved or copied by Beets as usual.
- A book in several files is joined into one. With `import: move: yes` the separate files are **deleted** from the folder you imported from once the import has succeeded. Use `import: copy: yes` to keep them.
- Audio is never re-encoded.

ffmpeg and ffprobe are run on your files with fixed arguments and without a shell, and are restricted to local files, so a download that is not what it claims to be cannot make them fetch anything from the network. As with any tool that opens downloaded media, keep ffmpeg up to date.

To report a security problem, please use [GitHub's private vulnerability reporting](https://github.com/JaegerMaster/beets-audiobooks/security/advisories/new) rather than a public issue.

## Plex integration

If the directory where Beets imports audiobooks to is also where you've set Plex to serve content from, you can enable the [plexupdate plugin](https://beets.readthedocs.io/en/stable/plugins/plexupdate.html) to notify Plex when new books are imported.
