# Changelog

Every release of Follow Your Own Path is listed here. Versions follow [Semantic Versioning](https://semver.org): a new **major** version means books written for the previous one need changes (the notes say which), a **minor** version adds features and every existing book keeps working, a **patch** version only fixes bugs.

## [Unreleased]

## [1.0.0] - 2026-12-05

The first public release.

- A visual editor that runs in the browser: the pages of a book as cards on a map, choices as arrows, linking by drag and drop, undo and redo, search, and a reading mode.
- The whole book in one plain text file, saved as you type, with a backup before each editing session and a warning when the file changes on disk.
- Checks for pages that cannot be reached, dead ends, unlinked choices, empty pages and stray straight quotes.
- Pictures for pages and a cover with the title, series and author printed on it (needs ImageMagick).
- Compiling to EPUB 3, from the editor or with `compile.py`, where only the title page and the first page are in the reading order.
- Sending the EPUB to an Android device with adb, checked by checksum.
- Book languages through `@language`: spell-checking, the ending text (English, Turkish, German, French, Spanish, Italian, Portuguese, Dutch) and Turkish capitals on the cover.
- An example book, *The Lantern Room*.

[Unreleased]: https://github.com/cengizonkal/follow-your-own-path/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/cengizonkal/follow-your-own-path/releases/tag/v1.0.0
