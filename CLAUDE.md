# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

A visual editor for choose-your-path books (gamebooks) that compiles them into EPUB. The README describes it for users; this file is about how the pieces fit together.

## Commands

- `python3 editor.py [BOOKS_DIR] [--port N] [--no-browser] [--device-dir DIR]` — starts the server and opens the browser (`http://127.0.0.1:8765/`). Without `BOOKS_DIR` it uses `books/` next to `editor.py` (gitignored). Ctrl+C stops it.
- `python3 compile.py BOOK_DIR [--send] [--device-dir DIR]` — the same build as the "Compile" button, without the browser; `--send` copies the EPUB to an Android device with adb.
- There is no test suite or linter. Compiling the example is the quickest check: `python3 compile.py examples/the-lantern-room` must print `10 pages, 5 endings, 1076 words; reachable from the start: 10/10`, `1 page pictures, with cover` and no warnings. The core script of `editor.html` (`<script id="core">`) touches no DOM and can be extracted and loaded in Node to test `parse`, `serialize`, `analyze` and `autoLayout`.
- `editor.html` is read from disk on every page load; after changing `editor.py` or `compile.py`, restart the server. When the page talks to an older server, it says so.
- Never send a book to a device (`--send`, "Send to device") unless the user asks.
- Requirements: `python3` (standard library only); ImageMagick (`magick`, or `convert` from version 6) for pictures; `adb` for devices. The cover lettering uses the first font in `COVER_FONTS` (`compile.py`) that exists.

## Versions

- Semantic Versioning, counted from what books depend on: the text format, the book folder layout and the command-line options. **Major** when an existing book needs changes (a renamed key, a moved folder, a removed option); **minor** for anything new that leaves every existing book working (a new metadata key, a new language in `END_TEXTS`, a new option); **patch** for fixes only.
- The number lives in one place, `__version__` in `compile.py`; `editor.py` reads it from there. A release bumps it, moves the `[Unreleased]` notes in `CHANGELOG.md` under the new version (with the date and, for a major version, what books need), tags `vX.Y.Z` and publishes a GitHub release. Add to `[Unreleased]` as you change things.

## Files

- `editor.py` — the server. It never parses the text: it serves the file as it is and writes it as it is. It imports `compile.py` as `compiler`.
- `editor.html` — the whole interface: CSS, the core script, then the app script.
- `compile.py` — parser, checks, image processing, EPUB writer and adb sender.
- `examples/the-lantern-room/` — the example book; its cover and page picture were drawn with ImageMagick. `output/`, `backups/` and `*.map.json` under `examples/` are gitignored.
- Keep the repository free of anyone's private books: `books/` is gitignored, and nothing outside `examples/` should hold book content.

## The text format

- The part before the first page is the metadata (`@key value` lines and `#` comments). `@title` is required. Other keys: `@author`, `@language` (default `en`), `@series`, `@series-index`, `@note`, `@description` (one paragraph per line), `@date`, `@publisher`, `@rights`, `@source`.
- `@@ id Label` starts a page (the label only shows on the map); the first page is the start. Every line is a paragraph, ` ¶ ` splits one, a lone `***` puts a gap before the next paragraph, a lone `The End` makes the page an ending, `-> Choice text => id` is a choice (without `=> id` it is unlinked). Blank lines and `#` lines stay out of the book. Italics are `<i>…</i>`; there is no other markup and `&` and `<` are written as they are.
- The format is read in two places that must give the same result: `parse` / `paraBlocks` in the core script of `editor.html`, and `parse_text` in `compile.py`. A new rule goes into both, into `NEW_BOOK_TEXT` in `editor.py` (the comment at the top of every new book), into the README and here.
- What an ending prints under its text depends on `@language`: `END_TEXTS` exists in both `compile.py` and `editor.html` (for the reading view); keep them equal.

## Editor behaviour

- Only texts that start with an `@title` line are opened, written or compiled; others are listed and left alone. The interface does not write metadata whose `@title` line was deleted.
- Every change is saved automatically and the whole file is rewritten: blank lines are normalized and a page's choices are gathered at its end; no other line changes. Moving cards does not touch the text file.
- Card positions live in `<book>/<text name>.map.json` (`{"positions": {"id": [x, y]}}`), not in the text. Without that file the map is laid out automatically.
- Pictures are not part of the text either. A file dropped on a card or on the panel's picture field is written as `images/<id>.<ext>` (the type is detected from the bytes), the cover as `images/cover.*`, captions go into `images/captions.txt` (`id: caption`). These are written at once and are not covered by undo; a replaced or removed picture is not deleted but moved into `backups/images/`.
- A picture belongs to its page by file name. When an id changes in the editor (undo and redo included: `followRename`), the file and caption follow. When an id is changed by hand in the text, rename the file and the caption line by hand. A deleted page's picture stays; the build warns that it did not go into the book. `cover` is reserved; a page with the id `cover` cannot have a picture.
- The editor and the compiler find pictures with the same function, `image_files` in `compile.py`, so the picture on screen is the one that gets compiled. Card thumbnails are made by the server with ImageMagick and kept in memory only.
- Safety nets: before the first write of a session the text is copied into `<book>/backups/editor/` with a time stamp; if the text changed on disk, the editor does not overwrite it but asks which version to keep; files are written to a temporary file and moved into place; the server listens on 127.0.0.1 only and refuses requests from other sites (Host and Origin checks; writes must be JSON with an Origin).
- Card sizes (`W`, `HEAD`, `PIC`, `SNIP`, `ROW`, `FOOT`) are written both in the core script and in the CSS (`.node`, `.n-head`, `.n-pic`, `.n-snip`, `.n-ch`, `.n-foot`). Change one and change the other, or the arrows will miss the choice dots. A card with a picture is `PIC` taller: `nodeH` in the core asks `hasPic`, which the app replaces with a lookup in its picture list.

## Compiling

- Everything in the EPUB comes from the text and `images/`; nothing in `compile.py` is specific to one book. "Compile" saves pending changes first and then compiles the file on disk.
- `images/cover.*` becomes the cover: cropped to 1000×1500, with the series, the title and the author printed on it (a long title is split into two lines and shrunk to fit). `images/<id>.*` (`.png`, `.jpg`, `.jpeg`, `.webp`) goes at the top of that page (at most 1100 pixels, JPEG); one picture per page. Other picture files are skipped and listed in a warning.
- The title page and the first page are in the reading order; every other page is taken out of it (`linear="no"`) and reached only through choices. A page's file name is its id; an id with anything but letters, digits, `-` and `_` becomes `page-N`.
- Unfinished books compile: an unlinked choice, or one pointing at a missing page, becomes plain text; unreachable, empty or choiceless pages and straight quotes in a book that uses curly ones become warnings. Only these stop the build: no `@title`, no pages, two pages with the same id, unbalanced `<i>`. A failed build leaves the old EPUB in place.
- The EPUB identifier is a UUID derived from the book's folder and file name (seeded with `"kitaplar/"` so that books compiled by earlier versions keep theirs). It changes if those names change.
- `epubcheck` is not used. If the EPUB's structure or style changes (`STYLE`, `package`, `page_document` in `compile.py`), the result needs trying in a real reader app.
