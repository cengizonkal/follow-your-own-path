# Follow Your Own Path

A visual editor for choose-your-path books (gamebooks). Lay the pages out on a map, link the choices by dragging, read the story as you write it, and compile it into an EPUB for your e-reader.

*Türkçe kitap yazacaklar için: [Türkçe](#türkçe).*

![The editor: the map of pages on the left, the selected page on the right](docs/editor.png)

- **A map of your book.** Every page is a card; every choice is an arrow. Drag the dot of a choice onto a page to link it, or drop it on an empty spot to create the next page.
- **Plain text underneath.** The whole book is one `.txt` file that you can read, diff and edit in any text editor. The editor saves as you type, keeps backups, has undo and redo, and notices when the file was changed somewhere else.
- **Checks as you go.** Pages that cannot be reached, dead ends, choices that lead nowhere, empty pages and stray straight quotes are listed and marked on the map.
- **Read mode.** Play through the book from the start or from any page.
- **Pictures and a cover.** Drop a picture on a card. The cover gets the title, series and author printed on it.
- **EPUB 3 output.** Only the title page and the first page are in the reading order; the reader reaches every other page through the choices, as in a printed gamebook. Each EPUB is checked before it is written. It can be copied straight to an Android device over adb.
- **Small and local.** Three files, the Python standard library, no build step. The server listens only on `127.0.0.1`.

## Requirements

- Python 3.8 or newer
- A current browser (Firefox, Chrome, Edge or Safari)
- Optional: [ImageMagick](https://imagemagick.org/) (`magick`, or `convert` from version 6) for pictures and the cover
- Optional: [adb](https://developer.android.com/tools/adb) to send books to an Android device

Developed and tested on Linux. Nothing in it is Linux-specific, but macOS and Windows are untested.

## Quick start

```sh
git clone https://github.com/cengizonkal/follow-your-own-path.git
cd follow-your-own-path

python3 editor.py examples     # open the example book
python3 editor.py              # your own books, kept in ./books
python3 editor.py ~/Books      # or in any folder you like
```

The editor opens in your browser at <http://127.0.0.1:8765/>. Press Ctrl+C in the terminal to stop it.

| Option | |
| --- | --- |
| `--port N` | listen on another port (default 8765) |
| `--no-browser` | do not open the browser |
| `--device-dir DIR` | where “Send to device” puts the EPUB on the device (default `/sdcard/Books`) |

To start a book, click the book's name in the top left and fill in **New book**. The `books/` folder is ignored by git, so your own books stay out of this repository.

## How a book is stored

Every subfolder of the books folder is a book:

```
the-lantern-room/
├── The Lantern Room.txt        the book: metadata and every page
├── The Lantern Room.map.json   where the cards sit on the map (written by the editor)
├── images/
│   ├── cover.jpg               the cover
│   ├── tower.jpg               the picture at the top of the page with the id "tower"
│   └── captions.txt            "tower: A lighthouse at night" (alt text for the pictures)
├── output/
│   └── The Lantern Room.epub   the compiled book
└── backups/
    ├── editor/                 the text as it was before each editing session
    └── images/                 pictures that were replaced or removed
```

Only the `.txt` file and `images/` go into the book. Everything else is made by the editor and can be deleted: without the map file, the pages are laid out again automatically.

## The text format

```
# Lines starting with "#" are comments.
@title The Lantern Room
@author Your Name
@language en

@@ start The light goes out
Aunt Mara took the last boat to the mainland this afternoon.
Now it is midnight, and the beam of the lighthouse has stopped.

-> Climb the tower => tower
-> Run to the radio shed => radio

@@ tower The lantern room
There are one hundred and twelve steps to the top of the tower.
***
Much later, you wake up at the top of the stairs.

The End
```

| Line | Meaning |
| --- | --- |
| `@@ id Label` | starts a page. The id is one word; choices point to it, and the page's picture in `images/` has the same name. The label is optional and only shown on the map. The first page is where the book starts. |
| any other line | a paragraph. Blank lines are ignored. ` ¶ ` splits a line into two paragraphs. |
| `-> Choice text => id` | a choice that leads to the page `id`. Without `=> id` it is not linked yet; it then appears in the book as plain text. |
| `The End` | on its own line: the page is an ending. |
| `***` | on its own line: a gap before the next paragraph (a scene break). |
| `<i>…</i>` | italics; the only markup. `&` and `<` are written as they are. |
| `# …` | a comment; left out of the book. |

The `@` lines before the first page are the book's metadata:

| Key | |
| --- | --- |
| `@title` | the title (required) |
| `@author` | the author, printed on the title page and the cover |
| `@language` | a language code such as `en`, `tr` or `pt-BR` (default `en`); see below |
| `@series`, `@series-index` | the series, printed above the title on the cover, and the book's number in it |
| `@note` | an italic line under the author on the title page |
| `@description` | the blurb; every `@description` line is a paragraph |
| `@date`, `@publisher`, `@rights`, `@source` | copied into the EPUB's metadata |

You can edit the metadata in the editor too: click an empty spot on the map and open **Book details**.

### Languages

The editor's interface is in English, but books can be in any language. `@language` sets the spell-checking language in the editor and the word printed under an ending: *The End*, *Son* (Turkish), *Ende*, *Fin*, *Fine*, *Fim* or *Einde*; other languages fall back to *The End*. For Turkish and Azerbaijani, the series name on the cover is capitalized with a dotted İ. Page ids are turned into plain ASCII (`şato` becomes `sato`) because they are also file names.

## Türkçe

Bu program Türkçe kitaplar yazılırken doğdu. Arayüzü İngilizce, ama kitabınızı baştan sona Türkçe yazabilirsiniz.

- Yeni kitap açarken (**New book**) dil alanına `tr` yazın; ya da kitabın künyesine `@language tr` satırını ekleyin.
- Böylece düzenleyicide yazım denetimi Türkçe olur, son sayfaların altına kitapta “Son” yazılır, kapaktaki dizi adı Türkçe kurala göre büyük harfe çevrilir (i → İ).
- Biçimin anahtar sözcükleri her dilde aynıdır: künyede `@title`, `@author`; sayfada `-> Seçim yazısı => kimlik`; sayfayı son yapan satır `The End`.
- Sayfa kimlikleri aynı zamanda dosya adı olduğu için Türkçe harfler sadeleşir: `şato` kimliği `sato` olur. Sayfa metinleri ve seçimler olduğu gibi kalır.

```
@title Fenerdeki Işık
@author Adınız
@language tr

@@ giris Işık söndü
Gece yarısı fenerin ışığı birden söndü. Uzakta bir geminin düdüğü duyuluyor.

-> Kuleye tırman => kule
-> Telsizle yardım iste => telsiz

@@ kule Fener odası
Yüz on iki basamağı tek tek sayarak çıkıyorsun. Lamba bozuk değil, yalnızca sönmüş.

The End

@@ telsiz Telsiz
Telsizden yalnızca hışırtı geliyor. Sabaha kadar bekliyorsun.

The End
```

## Using the editor

| | |
| --- | --- |
| New page | double-click an empty spot, or **+ Page** |
| Edit a page | click it; its text, picture and choices appear on the right |
| Link a choice | drag the dot to the right of the choice onto a page; drop it on an empty spot to create a new page |
| Unlink | click the arrow and press Delete |
| Move pages | drag them; Shift-click or Shift-drag to select several |
| Look around | drag an empty spot; the mouse wheel zooms |
| Delete | select pages and press Delete |
| Undo / redo | Ctrl+Z / Ctrl+Shift+Z (or Ctrl+Y) |
| Search | Ctrl+F, then Enter to go from one match to the next |
| Pictures | drop an image file on a card, or on the picture field on the right. PNG, JPEG and WebP are stored as they are; other formats the browser can open are converted to PNG. |
| Cover | click an empty spot on the map and use the **Cover** field. Use a picture without text and with a calm upper part: the title is printed there. |
| Read | **▶ Read** plays the book from the start; the page panel has its own **▶ Read** button |
| Compile | **Compile** writes `output/<title>.epub` and lists any warnings |

Every change is written to the text file within a second. Before the first change of each session, a copy of the file goes to `backups/editor/`. If the file changes on disk while the editor is open (because you edited it in another program), the editor reloads it, or asks which version to keep if you have unsaved changes.

## Compiling from the command line

```sh
python3 compile.py examples/the-lantern-room
python3 compile.py ~/Books/my-book --send                                 # then copy it to the device
python3 compile.py ~/Books/my-book --send --device-dir /storage/XXXX-XXXX/Books   # an SD card, for example
```

An unfinished book still compiles: unlinked choices become plain text and every problem is listed as a warning. Only an error that would break the book stops the build: a missing `@title`, no pages, two pages with the same id, or `<i>` without `</i>`. When a build fails, the previous EPUB stays as it was.

`--send` copies the EPUB with `adb push` and compares checksums to make sure the copy on the device is identical. Turn on USB debugging on the device first.

The EPUB's identifier is derived from the book's folder and file name, so it stays the same from one build to the next and reader apps can recognize a new build as the same book.

## Safety

- The server listens on `127.0.0.1` only and refuses requests that come from other web sites.
- Files are written to a temporary file first and then moved into place, so an interrupted write cannot damage your book.
- The editor never deletes your pictures: replaced or removed ones go to `backups/images/`.
- Texts that do not start with an `@title` line are listed but never opened or written.

## Versions

Releases follow [Semantic Versioning](https://semver.org), counted from what your books depend on: the text format, the layout of a book folder and the command-line options. Within one major version, every book keeps opening and compiling as it did. A new major version means books need changes, and [CHANGELOG.md](CHANGELOG.md) says exactly which. `python3 editor.py --version` shows the version you have.

## Development

| File | |
| --- | --- |
| `editor.py` | the local web server. It does not parse the text: it reads and writes files and calls the compiler. |
| `editor.html` | the whole interface. Its first script (`id="core"`) parses, writes, checks and lays out books without touching the page, so it can be loaded in Node for testing. |
| `compile.py` | reads a book and writes the EPUB; also a command-line tool. |
| `examples/` | an example book. |

The text format is read in two places, `parse` in `editor.html` and `parse_text` in `compile.py`, and the two must agree. There is no test suite yet; compiling the example book with `python3 compile.py examples/the-lantern-room` is the quickest check. See [CLAUDE.md](CLAUDE.md) for more notes on how the pieces fit together.

## License

[MIT](LICENSE). The example book and its pictures are covered by the same license.
