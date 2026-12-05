#!/usr/bin/env python3
"""Compiles a book's text and images into an EPUB.

The editor's "Compile" button uses this module (editor.py -> compile.compile_book). It also works
without the browser:

    ./compile.py <book folder>           writes <book folder>/output/<text name>.epub
    ./compile.py <book folder> --send    compiles, then copies the EPUB to an Android device with adb

Everything in the book comes from two places:

  The text file (the .txt at the root of the book folder; editor.html reads and writes the same format)
      The "@key value" lines before the first page are the book's metadata:
        @title          the book's title (required)
        @author         the author; also printed on the title page and the cover
        @language       language code such as "en" or "tr" (default "en"); used for the ending text,
                        the cover lettering and spell-checking in the editor
        @series         name of the series; also printed at the top of the cover
        @series-index   the book's number in the series
        @note           an italic line under the author on the title page
        @description    the blurb; every "@description" line is a paragraph
        @date, @publisher, @rights, @source   copied into the EPUB metadata as they are
      "@@ id Label" starts a page; the first page is where the book starts.
      Inside a page every line is a paragraph. Blank lines and "#" lines are left out,
      " ¶ " splits a paragraph, a line with only "***" leaves a gap before the next paragraph
      (a scene break), a line with only "The End" makes the page an ending, "-> text => id" is a choice.
      Italics: <i>...</i>

  The images/ folder
      cover.*        the cover; the title, the series and the author are printed on it
      <id>.*         goes at the top of that page (.png .jpg .jpeg .webp)
      captions.txt   image captions (alt text), one per line: "id: caption" ("cover" works too)

An unfinished book still compiles: an unlinked choice becomes plain text, and what is missing is
returned as warnings. Only problems that would break the book (two pages with the same id, an
unclosed <i> ...) stop the build.
"""
import argparse
import concurrent.futures
import datetime
import hashlib
import html
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
import xml.etree.ElementTree as ET

# The version of Follow Your Own Path (https://semver.org); editor.py shows the same number.
# Major: existing books need changes. Minor: new features, books keep working. Patch: fixes only.
__version__ = "1.0.0"

# Fonts for the lettering on the cover; the first one that exists is used, otherwise ImageMagick's default.
COVER_FONTS = (
    "/usr/share/fonts/noto/NotoSerif-Bold.ttf",                  # Arch
    "/usr/share/fonts/truetype/noto/NotoSerif-Bold.ttf",         # Debian, Ubuntu
    "/usr/share/fonts/TTF/DejaVuSerif-Bold.ttf",                 # Arch
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",     # Debian, Ubuntu
    "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",       # macOS
    "C:/Windows/Fonts/georgiab.ttf",                             # Windows
)
DEVICE_DIR = "/sdcard/Books"   # where "send" puts the EPUB on the device; --device-dir changes it
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
CAPTIONS = "captions.txt"
COVER = "cover"
END_MARK = "The End"
SAFE_NAME = re.compile(r"[A-Za-z0-9_-]+")

# What an ending page says under its text, by the book's @language. Other languages get English.
# editor.html has the same table (END_TEXTS) for its reading view.
END_TEXTS = {"en": "The End", "tr": "Son", "de": "Ende", "fr": "Fin", "es": "Fin", "it": "Fine",
             "pt": "Fim", "nl": "Einde"}

STYLE = """body {font-family: serif; text-align: justify;}
h1 {border-bottom: 1px inset; font-family: serif; font-weight: bold; margin-top: 200px;}
p {margin-top: 0; margin-bottom: 0; text-indent: 1.25em;}
div#titlepage {text-align: center;}
div#titlepage > h1 {text-transform: none;}
div#titlepage > p {font-family: serif; font-weight: bold; font-size: x-large; text-indent: 0;}
div#titlepage > p.note {font-size: medium; font-weight: normal; font-style: italic; margin-top: 2em;}
footer {border-top: 1px inset; font-style: italic; text-align: right;}
footer > ul {list-style-type: none;}
footer > ul > li {margin-bottom: 0.5em;}
footer > ul > li.unlinked {opacity: 0.6;}
main {margin-bottom: 2em;}
div.pic {text-align: center; text-indent: 0; margin: 0 0 1em 0;}
div.pic img {max-width: 100%; height: auto;}
p.newsect {margin-top: 2em;}
p.end {font-weight: bold; margin-top: 1.12em; text-align: center; text-indent: 0;}
"""


class BuildError(Exception):
    """Problems that stop the build; .errors are the lines to show the user."""

    def __init__(self, errors):
        super().__init__("; ".join(errors))
        self.errors = list(errors)


def primary_language(lang):
    return (lang or "").split("-")[0].lower()


def end_text(lang):
    return END_TEXTS.get(primary_language(lang), END_TEXTS["en"])


# ---------- reading the text (same rules as parse in editor.html) ----------

def split_choice(rest):
    rest = rest.strip()
    k = rest.rfind("=>")
    if k >= 0:
        target = rest[k + 2:].strip()
        if not re.search(r"\s", target):
            return rest[:k].strip(), target
    return rest, ""


def parse_text(text):
    """-> (metadata: key -> [values], pages: [{id, label, paragraphs, end, choices}])"""
    lines = text.lstrip("\ufeff").replace("\r\n", "\n").split("\n")
    meta, pages, page = {}, [], None
    for line in lines:
        if line.startswith("@@"):
            head = line[2:].split(None, 1)
            page = {"id": head[0] if head else "", "label": head[1].strip() if len(head) > 1 else "",
                    "body": [], "choices": []}
            pages.append(page)
        elif page is None:
            m = re.fullmatch(r"@([\w-]+)[ \t]+(.+)", line.strip())
            if m:
                meta.setdefault(m.group(1), []).append(m.group(2).strip())
        elif line.startswith("->"):
            page["choices"].append(split_choice(line[2:]))
        else:
            page["body"].append(line)
    for page in pages:
        paragraphs, end, gap = [], False, False
        for line in page.pop("body"):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s == END_MARK:
                end = True
            elif s == "***":
                gap = True
            else:
                for part in s.split("¶"):
                    if part.strip():
                        paragraphs.append(("newsect" if gap else "", part.strip()))
                        gap = False
        page["paragraphs"], page["end"] = paragraphs, end
    return meta, pages


def markup(text):
    """Text for the XHTML: everything is escaped, only <i>...</i> stays a tag."""
    return html.escape(text, quote=False).replace("&lt;i&gt;", "<i>").replace("&lt;/i&gt;", "</i>")


def italics_balanced(text):
    depth = 0
    for tag in re.findall(r"</?i>", text):
        depth += 1 if tag == "<i>" else -1
        if depth not in (0, 1):
            return False
    return depth == 0


def count_words(pages):
    return sum(len(re.sub(r"</?i>", "", t).split()) for p in pages for _, t in p["paragraphs"])


# ---------- checks ----------

def check_book(meta, pages):
    """-> (errors, warnings, ids reachable from the start)"""
    errors, warnings = [], []
    if not meta.get("title"):
        errors.append("The text has no “@title” line at the top.")
    if not pages:
        errors.append("The book has no pages.")
    seen = set()
    for p in pages:
        if not p["id"]:
            errors.append("A page has no id (an “@@” line without an id).")
        elif p["id"] in seen:
            errors.append(f"Two pages have the same id: {p['id']}")
        seen.add(p["id"])
        for text in [t for _, t in p["paragraphs"]] + [t for t, _ in p["choices"]]:
            if not italics_balanced(text):
                errors.append(f"{p['id']}: <i> and </i> do not match: {text[:50]}")
    for value in meta.get("description", []):
        if not italics_balanced(value):
            errors.append(f"@description: <i> and </i> do not match: {value[:50]}")
    if errors:
        return errors, warnings, set()

    by_id = {p["id"]: p for p in pages}
    reached, stack = set(), [pages[0]["id"]]
    while stack:
        k = stack.pop()
        if k in reached:
            continue
        reached.add(k)
        stack.extend(t for _, t in by_id[k]["choices"] if t in by_id and t not in reached)
    for p in pages:
        k = p["id"]
        if k not in reached:
            warnings.append(f"{k}: cannot be reached from the start.")
        if not p["paragraphs"]:
            warnings.append(f"{k}: the page is empty.")
        if not p["choices"] and not p["end"]:
            warnings.append(f"{k}: no choices, and not marked as an ending.")
        if p["choices"] and p["end"]:
            warnings.append(f"{k}: marked as an ending but has choices.")
        for n, (text, target) in enumerate(p["choices"], 1):
            name = f"“{text}”" if text else f"choice {n}"
            if not text:
                warnings.append(f"{k}: choice {n} has no text.")
            if not target:
                warnings.append(f"{k}: {name} is not linked to a page; it appears in the book as plain text.")
            elif target not in by_id:
                warnings.append(f"{k}: {name} points to a page that does not exist ({target}); "
                                "it appears in the book as plain text.")
    # If the book uses curly quotes, report the straight quotes left among them.
    texts = [(p["id"], t) for p in pages for t in [x for _, x in p["paragraphs"]] + [x for x, _ in p["choices"]]]
    if any(re.search("[“”‘’]", t) for _, t in texts):
        order = [p["id"] for p in pages]
        straight = sorted({k for k, t in texts if re.search("[\"']", t)}, key=order.index)
        if straight:
            warnings.append("The book uses curly quotes (“ ” ’) but straight quotes are left on these pages: "
                            + ", ".join(straight))
    return errors, warnings, reached


# ---------- images ----------

def imagemagick():
    """The ImageMagick command: "magick" (version 7) or "convert" (version 6; not on Windows, where
    convert.exe is a different program). -> list, or None if ImageMagick is not installed."""
    if shutil.which("magick"):
        return ["magick"]
    if os.name != "nt" and shutil.which("convert"):
        return ["convert"]
    return None


def magick(args, stdin=None):
    command = imagemagick()
    if command is None:
        raise BuildError(["ImageMagick (magick) is needed for images but was not found."])
    try:
        return subprocess.run(command + args, input=stdin, capture_output=True, check=True, timeout=180).stdout
    except FileNotFoundError:
        raise BuildError(["ImageMagick (magick) is needed for images but was not found."])
    except subprocess.CalledProcessError as e:
        raise BuildError(["Could not process an image: " + e.stderr.decode("utf-8", "replace").strip()[:300]])
    except subprocess.TimeoutExpired:
        raise BuildError(["Image processing took too long and was stopped."])


def magick_text(text):
    """Neutralizes the characters that ImageMagick treats as special in -annotate text."""
    text = text.replace("\\", "\\\\").replace("%", "%%")
    return "\\" + text if text.startswith("@") else text


def cover_upper(text, lang):
    """Capitals for the cover. Turkish and Azerbaijani write the capital of i as İ."""
    if primary_language(lang) in ("tr", "az"):
        text = text.replace("i", "İ")
    return text.upper()


def title_lines(title):
    """Splits a long title into two balanced lines for the cover and the title page."""
    words = title.split()
    if len(words) < 2 or len(title) <= 10:
        return [title]
    k = min(range(1, len(words)), key=lambda n: max(len(" ".join(words[:n])), len(" ".join(words[n:]))))
    return [" ".join(words[:k]), " ".join(words[k:])]


def make_cover(path, title, author, series, lang):
    """Crops the cover picture to 1000x1500, darkens its top and prints the series, the title and the author."""
    font = next((["-font", f] for f in COVER_FONTS if os.path.isfile(f)), [])
    lines = title_lines(title)
    size = 128
    for line in lines:   # shrink until the longest line fits on the cover
        width = int(magick(font + ["-pointsize", "128", "label:" + magick_text(line), "-format", "%w", "info:"]) or 0)
        if width > 860:
            size = min(size, int(128 * 860 / width))
    y_title = 128
    y_author = y_title + len(lines) * round(size * 1.25)
    args = [path, "-auto-orient", "-resize", "1000x1500^", "-gravity", "center", "-extent", "1000x1500",
            "(", "-size", f"1000x{y_author + 192}", "gradient:rgba(10,8,18,0.82)-rgba(10,8,18,0)", ")",
            "-gravity", "north", "-composite"] + font + ["-gravity", "north"]
    if series:
        args += ["-fill", "#f0d9a8", "-pointsize", "30", "-kerning", "4", "-annotate", "+0+52",
                 magick_text(cover_upper(series, lang))]
    args += ["-kerning", "0", "-fill", "#fff6e0", "-pointsize", str(size),
             "-interline-spacing", str(-round(size * 0.1875)), "-annotate", f"+0+{y_title}",
             "\n".join(magick_text(s) for s in lines)]
    if author:
        args += ["-pointsize", "46", "-interline-spacing", "0", "-annotate", f"+0+{y_author}", magick_text(author)]
    return magick(args + ["-strip", "-quality", "86", "jpg:-"])


def page_image(path):
    return magick([path, "-auto-orient", "-resize", "1100x1100>", "-strip", "-quality", "82", "jpg:-"])


def image_files(folder):
    """The pictures in images/. -> ({name: file name}, extra file names)
    The name is the file name without its extension: a page id, or "cover" (in any letter case).
    When several files have the same name, the first in order counts and the others are extra.
    The editor (editor.py) finds pictures with this too: the one on screen is the one compiled."""
    found, extra = {}, []
    if not os.path.isdir(folder):
        return found, extra
    for file in sorted(os.listdir(folder)):
        name, ext = os.path.splitext(file)
        if file.startswith(".") or ext.lower() not in IMAGE_EXTENSIONS:
            continue
        if name.lower() == COVER:
            name = COVER
        if name in found:
            extra.append(file)
        else:
            found[name] = file
    return found, extra


def read_captions(folder):
    """images/captions.txt -> {name: caption}. Every line is "name: caption"; "#" lines are comments."""
    captions, path = {}, os.path.join(folder, CAPTIONS)
    if os.path.isfile(path):
        with open(path, encoding="utf-8-sig") as fh:
            for line in fh:
                name, colon, text = line.strip().partition(":")
                if colon and not name.startswith("#"):
                    captions[name.strip()] = text.strip()
    return captions


def prepare_images(folder, meta, ids):
    """-> (cover JPEG or None, {id: JPEG}, {name: caption}, skipped file names)"""
    found, skipped = image_files(folder)
    captions = read_captions(folder)
    cover_path, paths = None, {}
    for name, file in found.items():
        path = os.path.abspath(os.path.join(folder, file))
        if name == COVER:
            cover_path = path
        elif name in ids:
            paths[name] = path
        else:
            skipped.append(file)
    skipped.sort()
    first = lambda key: meta.get(key, [""])[0]
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 2)) as pool:
        cover_job = (pool.submit(make_cover, cover_path, first("title"), first("author"), first("series"),
                                 first("language")) if cover_path else None)
        jobs = {k: pool.submit(page_image, p) for k, p in paths.items()}
        cover = cover_job.result() if cover_job else None
        images = {k: job.result() for k, job in jobs.items()}
    return cover, images, captions, skipped


# ---------- EPUB ----------

def x(text):
    return html.escape(text, quote=True)


def document(lang, title, css, body):
    return (f'<!DOCTYPE html>\n<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{x(lang)}" lang="{x(lang)}">\n'
            f'\t<head>\n\t\t<title>{x(title)}</title>\n'
            f'\t\t<link rel="stylesheet" type="text/css" href="{css}" />\n\t</head>\n'
            f'\t<body>\n{body}\t</body>\n</html>\n')


def page_document(page, lang, title, file_names, has_image, caption):
    g = "\t\t<main>\n"
    if has_image:
        g += (f'\t\t\t<div class="pic">\n\t\t\t\t<img src="../Images/{file_names[page["id"]]}.jpg" '
              f'alt="{x(caption)}" />\n\t\t\t</div>\n\n')
    parts = []
    for cls, text in page["paragraphs"]:
        opening = f'<p class="{cls}">' if cls else "<p>"
        parts.append(f"\t\t\t{opening}\n\t\t\t\t{markup(text)}\n\t\t\t</p>\n")
    if page["end"]:
        parts.append(f'\t\t\t<p class="end">\n\t\t\t\t{x(end_text(lang))}\n\t\t\t</p>\n')
    g += "\n".join(parts) + "\t\t</main>\n"
    if page["choices"]:
        items = []
        for text, target in page["choices"]:
            if target in file_names:
                items.append(f'\t\t\t\t<li>\n\t\t\t\t\t<a href="{file_names[target]}.xhtml">{markup(text)}</a>\n\t\t\t\t</li>\n')
            else:
                items.append(f'\t\t\t\t<li class="unlinked">\n\t\t\t\t\t{markup(text)}\n\t\t\t\t</li>\n')
        g += "\n\t\t<footer>\n\t\t\t<ul>\n" + "\n".join(items) + "\t\t\t</ul>\n\t\t</footer>\n"
    return document(lang, title, "../Styles/book.css", g)


def last_name_first(name):
    parts = name.split()
    return f"{parts[-1]}, {' '.join(parts[:-1])}" if len(parts) > 1 else name


def package(meta, book_id, lang, page_files, picture_files, has_cover):
    """content.opf: metadata, list of files and reading order."""
    first = lambda key: meta.get(key, [""])[0]
    title, author, series, index = first("title"), first("author"), first("series"), first("series-index")
    m = [f'\t\t<dc:identifier id="uuid">urn:uuid:{book_id}</dc:identifier>',
         f'\t\t<dc:title id="main">{x(title)}</dc:title>',
         f'\t\t<dc:language>{x(lang)}</dc:language>',
         '\t\t<meta refines="#main" property="title-type">main</meta>',
         '\t\t<meta property="dcterms:modified">'
         + datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") + '</meta>']
    if author:
        m += [f'\t\t<dc:creator id="author">{x(author)}</dc:creator>',
              f'\t\t<meta refines="#author" property="file-as">{x(last_name_first(author))}</meta>',
              '\t\t<meta refines="#author" property="role" scheme="marc:relators">aut</meta>']
    if series:
        m += [f'\t\t<dc:title id="series">{x(series)}</dc:title>',
              '\t\t<meta refines="#series" property="title-type">collection</meta>',
              f'\t\t<meta name="calibre:series" content="{x(series)}"/>']
        if index:
            try:
                number = str(float(index))
            except ValueError:
                raise BuildError([f"@series-index must be a number: {index}"])
            m += [f'\t\t<meta refines="#series" property="group-position">{x(index)}</meta>',
                  f'\t\t<meta name="calibre:series_index" content="{number}"/>']
    for key in ("date", "publisher", "rights", "source"):
        if first(key):
            m.append(f"\t\t<dc:{key}>{x(first(key))}</dc:{key}>")
    if meta.get("description"):
        description = "\n\n".join(f"<p>{markup(p)}</p>" for p in meta["description"])
        m.append(f"\t\t<dc:description>\n{x(description)}\n\t\t</dc:description>")
    if has_cover:
        m.append('\t\t<meta name="cover" content="cover"/>')

    d = ['\t\t<item href="nav.xhtml" id="nav" media-type="application/xhtml+xml" properties="nav"/>',
         '\t\t<item href="Styles/book.css" id="css" media-type="text/css"/>',
         '\t\t<item href="title.xhtml" id="tp" media-type="application/xhtml+xml"/>']
    if has_cover:
        d.append('\t\t<item href="Images/cover.jpg" id="cover" media-type="image/jpeg" properties="cover-image"/>')
    d += [f'\t\t<item href="Text/{name}.xhtml" id="s{n}" media-type="application/xhtml+xml"/>'
          for n, name in enumerate(page_files, 1)]
    d += [f'\t\t<item href="Images/{name}.jpg" id="i{n}" media-type="image/jpeg"/>'
          for n, name in enumerate(picture_files, 1)]
    # The pages of a choose-your-path book are not read one after another: all but the title page and
    # the first page are taken out of the reading order (linear="no"); the reader reaches them only
    # through choices.
    s = ['\t\t<itemref idref="tp"/>'] + [
        f'\t\t<itemref idref="s{n}"' + ('' if n == 1 else ' linear="no"') + '/>'
        for n in range(1, len(page_files) + 1)]
    return ('<?xml version="1.0" encoding="utf-8"?>\n'
            '<package version="3.0" unique-identifier="uuid" xmlns="http://www.idpf.org/2007/opf">\n'
            '\t<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n' + "\n".join(m) + '\n\t</metadata>\n\n'
            '\t<manifest>\n' + "\n".join(d) + '\n\t</manifest>\n\n'
            '\t<spine>\n' + "\n".join(s) + '\n\t</spine>\n\n'
            '\t<guide>\n\t\t<reference type="text" title="Start" href="title.xhtml"/>\n\t</guide>\n'
            '</package>\n')


CONTAINER = ('<?xml version="1.0" encoding="UTF-8"?>\n'
             '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
             '\t<rootfiles>\n\t\t<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
             '\t</rootfiles>\n</container>\n')


def epub_files(meta, pages, cover, images, captions, book_id):
    """-> [(path in the archive, bytes)], in the order to write them."""
    lang = meta.get("language", ["en"])[0]
    title = meta["title"][0]
    # An id that is not a safe file name (no spaces, but "mağara" for example) becomes its page number.
    file_names, used = {}, set()
    for n, p in enumerate(pages, 1):
        name = p["id"] if SAFE_NAME.fullmatch(p["id"]) else f"page-{n}"
        while name.lower() in used:
            name += "-x"
        used.add(name.lower())
        file_names[p["id"]] = name

    lines = title_lines(title)
    tp = ('\t\t<div id="titlepage">\n\t\t\t<h1>\n\t\t\t\t' + "<br />\n\t\t\t\t".join(x(s) for s in lines)
          + '\n\t\t\t</h1>\n')
    if meta.get("author"):
        tp += f'\n\t\t\t<p>\n\t\t\t\t{x(meta["author"][0])}\n\t\t\t</p>\n'
    if meta.get("note"):
        tp += f'\n\t\t\t<p class="note">\n\t\t\t\t{x(meta["note"][0])}\n\t\t\t</p>\n'
    tp += '\t\t</div>\n'
    nav = (f'<!DOCTYPE html>\n<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
           f'xml:lang="{x(lang)}">\n\t<head>\n\t\t<meta charset="utf-8"/>\n\t\t<title>{x(title)}</title>\n\t</head>\n'
           f'\t<body>\n\t\t<nav epub:type="toc">\n\t\t\t<ol>\n\t\t\t\t<li>\n'
           f'\t\t\t\t\t<a href="title.xhtml">{x(title)}</a>\n\t\t\t\t</li>\n\t\t\t</ol>\n\t\t</nav>\n\t</body>\n</html>\n')
    pictured = [p["id"] for p in pages if p["id"] in images]
    out = [("META-INF/container.xml", CONTAINER.encode()),
           ("OEBPS/content.opf", package(meta, book_id, lang, [file_names[p["id"]] for p in pages],
                                         [file_names[k] for k in pictured], cover is not None).encode()),
           ("OEBPS/nav.xhtml", nav.encode()),
           ("OEBPS/Styles/book.css", STYLE.encode()),
           ("OEBPS/title.xhtml", document(lang, title, "Styles/book.css", tp).encode())]
    for p in pages:
        k = p["id"]
        out.append((f"OEBPS/Text/{file_names[k]}.xhtml",
                    page_document(p, lang, title, file_names, k in images, captions.get(k, "")).encode()))
    if cover is not None:
        out.append(("OEBPS/Images/cover.jpg", cover))
    out += [(f"OEBPS/Images/{file_names[k]}.jpg", images[k]) for k in pictured]
    return out


def verify_epub(path):
    """Opens the written file and checks it: zip, XML, list of files, links."""
    opf = "{http://www.idpf.org/2007/opf}"
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        assert names[0] == "mimetype" and z.getinfo("mimetype").compress_type == zipfile.ZIP_STORED, \
            "mimetype is not the first entry"
        assert z.testzip() is None, "the zip is damaged"
        for name in names:
            if name.endswith((".xhtml", ".opf", ".xml")):
                ET.fromstring(z.read(name))
        root = ET.fromstring(z.read("OEBPS/content.opf"))
        listed = {"OEBPS/" + i.get("href") for i in root.iter(opf + "item")}
        inside = {a for a in names if a.startswith("OEBPS/") and not a.endswith(".opf")}
        assert listed == inside, f"the list of files does not match: {sorted(listed ^ inside)}"
        for name in names:
            if name.startswith("OEBPS/Text/"):
                for target in re.findall(r'<a href="([^"]+)"', z.read(name).decode()):
                    assert "OEBPS/Text/" + target in inside, f"{name}: link to a missing page: {target}"
                for picture in re.findall(r'<img src="\.\./([^"]+)"', z.read(name).decode()):
                    assert "OEBPS/" + picture in inside, f"{name}: missing image: {picture}"
    return len(names)


def find_text_file(book_dir):
    candidates = []
    for file in sorted(os.listdir(book_dir)):
        path = os.path.join(book_dir, file)
        if file.endswith(".txt") and not file.startswith(".") and os.path.isfile(path):
            with open(path, encoding="utf-8-sig", errors="replace") as fh:
                if parse_text(fh.read())[0].get("title"):
                    candidates.append(file)
    if len(candidates) != 1:
        raise BuildError([f"Expected exactly one .txt starting with “@title” in {book_dir}; "
                          f"found: {', '.join(candidates) or 'none'}"])
    return candidates[0]


def output_path(book_dir, file):
    return os.path.join(book_dir, "output", file[:-len(".txt")] + ".epub")


def compile_book(book_dir, file):
    """Compiles the book and writes <book>/output/<text name>.epub. -> dict of results.
    Raises BuildError if the book cannot be compiled; the old EPUB then stays as it was."""
    book_dir = os.path.abspath(book_dir)
    with open(os.path.join(book_dir, file), encoding="utf-8-sig") as fh:
        meta, pages = parse_text(fh.read())
    errors, warnings, reached = check_book(meta, pages)
    if errors:
        raise BuildError(errors)
    ids = {p["id"] for p in pages}
    cover, images, captions, skipped = prepare_images(os.path.join(book_dir, "images"), meta, ids)
    if skipped:
        warnings.append("These files in images/ did not go into the book (the name is not a page id, "
                        "or that page has another picture): " + ", ".join(skipped))
    # The identifier is derived from the folder and file name, so it stays the same between builds.
    # (The "kitaplar/" seed comes from the first version and keeps the identifiers of older books.)
    book_id = uuid.uuid5(uuid.NAMESPACE_URL, "kitaplar/" + os.path.basename(book_dir) + "/" + file)
    files = epub_files(meta, pages, cover, images, captions, book_id)

    path = output_path(book_dir, file)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".compiling-", suffix=".epub")
    os.close(fd)
    try:
        with zipfile.ZipFile(temp, "w") as z:
            z.writestr(zipfile.ZipInfo("mimetype"), b"application/epub+zip", zipfile.ZIP_STORED)
            for name, data in files:
                z.writestr(name, data, zipfile.ZIP_STORED if name.endswith(".jpg") else zipfile.ZIP_DEFLATED)
        entries = verify_epub(temp)
        os.chmod(temp, 0o644)
        os.replace(temp, path)
    except AssertionError as e:
        raise BuildError([f"The written EPUB failed its check: {e}"])
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return {
        "file": path,
        "pages": len(pages),
        "endings": sum(1 for p in pages if p["end"]),
        "words": count_words(pages),
        "reached": len(reached),
        "images": len(images),
        "cover": cover is not None,
        "size": os.path.getsize(path),
        "entries": entries,
        "warnings": warnings,
    }


# ---------- device ----------

def send_to_device(epub_path, device_dir=None):
    """Copies the EPUB to an Android device with adb and checks the copy by its checksum. -> path on the device."""
    if not os.path.isfile(epub_path):
        raise BuildError(["Compile the book first: no compiled EPUB was found."])
    target = (device_dir or DEVICE_DIR).rstrip("/") + "/" + os.path.basename(epub_path)

    def adb(*args):
        try:
            r = subprocess.run(["adb", *args], capture_output=True, timeout=180)
        except FileNotFoundError:
            raise BuildError(["adb was not found; it is needed to send the book to a device."])
        except subprocess.TimeoutExpired:
            raise BuildError(["adb did not answer. Is the device connected and unlocked?"])
        if r.returncode != 0:
            reason = (r.stderr or r.stdout).decode("utf-8", "replace").strip()[:300] or "adb reported an error."
            raise BuildError([reason + " — is the device connected, with USB debugging turned on?"])
        return r.stdout.decode("utf-8", "replace")

    adb("push", epub_path, target)
    with open(epub_path, "rb") as fh:
        local = hashlib.sha256(fh.read()).hexdigest()
    remote = adb("shell", "sha256sum " + shlex.quote(target)).split()
    if not remote or remote[0] != local:
        raise BuildError([f"The copy on the device is not the same as the one on the computer: {target}"])
    return target


def main():
    global DEVICE_DIR
    ap = argparse.ArgumentParser(description="Compile a choose-your-path book into an EPUB.")
    ap.add_argument("book", help="the book's folder")
    ap.add_argument("--version", action="version", version=f"Follow Your Own Path {__version__}")
    ap.add_argument("--send", action="store_true", help="copy the EPUB to an Android device with adb afterwards")
    ap.add_argument("--device-dir", default=DEVICE_DIR,
                    help=f"folder on the device to copy the EPUB into (default: {DEVICE_DIR})")
    args = ap.parse_args()
    DEVICE_DIR = args.device_dir
    try:
        r = compile_book(args.book, find_text_file(args.book))
        print(f"{r['pages']} pages, {r['endings']} endings, {r['words']} words; "
              f"reachable from the start: {r['reached']}/{r['pages']}")
        print(f"{r['images']} page pictures, {'with' if r['cover'] else 'no'} cover")
        print(f"{r['file']}: {r['size']} bytes, {r['entries']} files")
        for w in r["warnings"]:
            print("WARNING:", w)
        if args.send:
            print("device:", send_to_device(r["file"]), "— the copy is identical")
    except BuildError as e:
        sys.exit("NOT COMPILED:\n" + "\n".join("  " + err for err in e.errors))


if __name__ == "__main__":
    main()
