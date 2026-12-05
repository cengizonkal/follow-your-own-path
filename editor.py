#!/usr/bin/env python3
"""Server of the visual editor for choose-your-path books.

    ./editor.py                   serves the books in books/ (next to this file) and opens the browser
    ./editor.py ~/my-books        serves the books in another folder
    ./editor.py --port 9000       uses another port (default 8765)
    ./editor.py --no-browser      does not open the browser
    ./editor.py --device-dir DIR  where "Send to device" puts the EPUB on the device (default /sdcard/Books)

Only this computer (127.0.0.1) can connect. Every subfolder of the books folder is a book, and the
.txt file at its root is the book's text. The editor only opens texts that start with an "@title" line;
the format is described in compile.py, in the README and at the top of every new book.

The server does not parse the text: it serves the file as it is and writes it as it is. Where the
pages sit on the map is not part of the text; it is kept in "<text name>.map.json" next to the text.
Before the first write of a session, the text's current version is copied into backups/editor/.

"Compile" turns the book into an EPUB (compile.py); "Send to device" copies the compiled EPUB to an
Android device with adb.

Pictures live in the book's images/ folder; a file is named after its page's id, the cover is "cover".
A picture added in the editor is written there under that name; a picture that is replaced or removed
is not deleted but moved into backups/images/.
"""
import argparse
import base64
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unicodedata
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.dont_write_bytecode = True   # leave no __pycache__ in the folder
import compile as compiler  # noqa: E402

HERE = os.path.dirname(os.path.realpath(__file__))
PAGE = os.path.join(HERE, "editor.html")
BOOKS = os.path.join(HERE, "books")   # the books folder; main() may change it
MAX_IMAGE = 40 * 1024 * 1024
MAX_BODY = 60 * 1024 * 1024   # an image arrives as base64 inside the request (a third bigger)
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
COVER = compiler.COVER

backed_up = set()   # text files backed up in this session
lock = threading.Lock()
build_lock = threading.Lock()
thumbnails = {}     # (path, mtime, size) -> small JPEG for the cards on the map


class Error(Exception):
    def __init__(self, status, message, **extra):
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def preamble(text: str) -> str:
    """The part before the first page heading ("@@ ...")."""
    lines = []
    for line in text.splitlines():
        if line.startswith("@@"):
            break
        lines.append(line)
    return "\n".join(lines)


def find_title(text: str):
    for line in preamble(text).splitlines():
        m = re.match(r"@title\s+(.+)", line.strip())
        if m:
            return m.group(1).strip()
    return None


def is_book_folder(path):
    """A folder of the books folder that may hold a book: not hidden, not a link, not this program."""
    name = os.path.basename(path)
    return (not name.startswith(".") and os.path.isdir(path) and not os.path.islink(path)
            and os.path.realpath(path) != HERE)


def book_dir(folder: str) -> str:
    if not isinstance(folder, str) or not folder or folder != os.path.basename(folder) or folder.startswith("."):
        raise Error(400, "Invalid book folder.")
    path = os.path.join(BOOKS, folder)
    if not is_book_folder(path):
        raise Error(404, f"There is no book folder named “{folder}”.")
    return path


def text_path(folder: str, file: str) -> str:
    bdir = book_dir(folder)
    if (not isinstance(file, str) or not file or file != os.path.basename(file) or file.startswith(".")
            or not file.endswith(".txt")):
        raise Error(400, "Invalid text file.")
    path = os.path.join(bdir, file)
    if not os.path.isfile(path) or os.path.islink(path):
        raise Error(404, f"“{folder}/{file}” was not found.")
    return path


def map_path(folder: str, file: str) -> str:
    return os.path.join(BOOKS, folder, file[:-len(".txt")] + ".map.json")


def read(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def write(path: str, data: bytes):
    """Writes a temporary file first, then puts it in place: a write cut short cannot damage the text."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".editor-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if os.path.exists(path):
            shutil.copymode(path, temp)
        else:
            os.chmod(temp, 0o644)
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise


def list_books():
    books = []
    for folder in sorted(os.listdir(BOOKS), key=str.casefold):
        bdir = os.path.join(BOOKS, folder)
        if not is_book_folder(bdir):
            continue
        for file in sorted(os.listdir(bdir), key=str.casefold):
            path = os.path.join(bdir, file)
            if not file.endswith(".txt") or file.startswith(".") or not os.path.isfile(path):
                continue
            text = read(path).decode("utf-8-sig", errors="replace")
            title = find_title(text)
            books.append({
                "folder": folder,
                "file": file,
                "title": title or file[:-len(".txt")],
                "editable": title is not None,
                "pages": sum(1 for line in text.splitlines() if line.startswith("@@")),
            })
    return books


def get_book(folder, file):
    path = text_path(folder, file)
    raw = read(path)
    text = raw.decode("utf-8-sig")
    if find_title(text) is None:
        raise Error(409, "This text does not start with an “@title” line; the editor does not open it.")
    layout = {}
    mpath = map_path(folder, file)
    if os.path.isfile(mpath):
        try:
            layout = json.loads(read(mpath).decode("utf-8"))
        except ValueError:
            layout = {}
    return {"text": text, "version": digest(raw), "layout": layout}


def save(body):
    folder, file = body.get("folder"), body.get("file")
    text, layout = body.get("text"), body.get("layout")
    path = text_path(folder, file)
    # With text None only the map (where the pages sit) is written; the text file is left alone.
    if text is not None and (not isinstance(text, str) or find_title(text) is None):
        raise Error(400, "The text that was sent has no “@title” line; it was not written.")
    backup = None
    with lock:
        old = read(path)
        if find_title(old.decode("utf-8-sig", errors="replace")) is None:
            raise Error(409, "The text on disk has no “@title” line; the editor does not overwrite it.")
        new = old if text is None else text.encode("utf-8")
        if text is not None and digest(old) != body.get("version") and not body.get("force"):
            raise Error(409, "The text file was changed outside the editor.", reason="changed", version=digest(old))
        written = new != old
        if written:
            if path not in backed_up:
                stamp = datetime.datetime.now().strftime("%Y-%m-%d %H.%M.%S")
                backup = os.path.join(BOOKS, folder, "backups", "editor", f"{file[:-len('.txt')]} ({stamp}).txt")
                os.makedirs(os.path.dirname(backup), exist_ok=True)
                shutil.copy2(path, backup)
                backed_up.add(path)
            write(path, new)
        if isinstance(layout, dict) and isinstance(layout.get("positions"), dict):
            mpath = map_path(folder, file)
            mdata = map_text(layout["positions"]).encode("utf-8")
            if not os.path.isfile(mpath) or read(mpath) != mdata:
                write(mpath, mdata)
    return {"version": digest(new), "written": written,
            "backup": os.path.relpath(backup, BOOKS) if backup else None}


def map_text(positions: dict) -> str:
    """Where the pages sit on the map; one page per line: "id": [x, y]."""
    lines = [
        f' {json.dumps(page_id, ensure_ascii=False)}: [{round(at[0])}, {round(at[1])}]'
        for page_id, at in sorted(positions.items())
        if isinstance(at, list) and len(at) == 2
        and all(isinstance(n, (int, float)) and not isinstance(n, bool) and abs(n) < 1e9 for n in at)
    ]
    return '{"positions": {\n' + ",\n".join(lines) + "\n}}\n"


def slug(title):
    """A folder name from a title: "Le Château d'Ève" -> "le-chateau-d-eve"."""
    s = unicodedata.normalize("NFKD", title.replace("ı", "i").replace("ß", "ss"))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


NEW_BOOK_TEXT = """# {title} — the text of the book. The EPUB is compiled from this file and the images/ folder.
# The editor reads and writes this file; you can also edit it by hand.
#
# - The "@" lines below are the book's metadata: @title, @author, @language, @series, @series-index
#   (number in the series), @note (a line under the author on the title page), @description (the
#   blurb; every line is a paragraph).
# - "@@ id Label" starts a page. The id is a single word; choices point to it, and the page's picture
#   in images/ carries the same name. The label is optional and only shown on the map, not in the book.
#   The first page is where the book starts.
# - Every line is a paragraph. Blank lines and lines starting with "#" are left out of the book.
# - A  ¶  inside a line splits it into two paragraphs.
# - A line with only "***" leaves a gap before the next paragraph (a scene break).
# - "-> Choice text => id" is a choice; without "=> id" the choice is not linked to a page yet.
# - A line with only "The End" makes the page an ending.
# - Italics are written like this: <i>Titanic</i>

{meta}
@@ start Beginning
Your story begins here. Delete this text and write your first page.

-> The first path => s001
-> The second path => s002


@@ s001 The first path


@@ s002 The second path
"""


def new_book(body):
    title = " ".join(str(body.get("title") or "").split())
    author = " ".join(str(body.get("author") or "").split())
    language = str(body.get("language") or "").strip() or "en"
    if not title:
        raise Error(400, "The title cannot be empty.")
    if not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*", language):
        raise Error(400, f"“{language}” is not a language code; write something like en, tr or pt-BR.")
    folder = slug(title) or "book"
    file = re.sub(r'[/\\:*?"<>|\x00-\x1f]', " ", title).strip(" .") + ".txt"
    if file == ".txt":
        file = folder + ".txt"
    bdir = os.path.join(BOOKS, folder)
    with lock:
        if os.path.exists(bdir):
            raise Error(409, f"A folder named “{folder}” already exists.")
        os.makedirs(bdir)
        for sub in ("images", "output"):
            os.makedirs(os.path.join(bdir, sub))
        meta = f"@title {title}\n" + (f"@author {author}\n" if author else "") + f"@language {language}\n"
        text = NEW_BOOK_TEXT.replace("{title}", title).replace("{meta}", meta)
        write(os.path.join(bdir, file), text.encode("utf-8"))
    return {"folder": folder, "file": file}


# ---------- pictures ----------

def images_dir(folder):
    return os.path.join(book_dir(folder), "images")


def image_name(name):
    """Can the picture's name (a page id, or "cover") be a file name?"""
    if (not isinstance(name, str) or not name or len(name.encode("utf-8")) > 150 or name.startswith(".")
            or re.search(r"[\s/\\:\x00-\x1f]", name)):
        raise Error(400, "This page's id cannot be a file name; change the id and try again.")
    return COVER if name.lower() == COVER else name


def same_named(idir, name):
    """Every picture file in images/ with this name, whatever its extension."""
    if not os.path.isdir(idir):
        return []
    return [f for f in sorted(os.listdir(idir))
            if not f.startswith(".") and os.path.splitext(f)[1].lower() in IMAGE_TYPES
            and (os.path.splitext(f)[0] == name or (name == COVER and os.path.splitext(f)[0].lower() == COVER))]


def image_state(folder):
    idir = images_dir(folder)
    found, _ = compiler.image_files(idir)
    images = {}
    for name, file in found.items():
        st = os.stat(os.path.join(idir, file))
        images[name] = {"file": file, "version": f"{st.st_mtime_ns:x}-{st.st_size:x}"}
    return {"images": images, "captions": compiler.read_captions(idir)}


def get_image(folder, name, thumb):
    """-> (bytes, type). thumb: a small version for the card on the map (the picture itself without ImageMagick)."""
    idir = images_dir(folder)
    file = compiler.image_files(idir)[0].get(name or "")
    path = os.path.join(idir, file) if file else ""
    if not file or not os.path.isfile(path) or os.path.islink(path):
        raise Error(404, "There is no such picture.")
    command = compiler.imagemagick()
    if thumb and command:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
        data = thumbnails.get(key)
        if data is None:
            try:
                data = subprocess.run(command + [path, "-auto-orient", "-thumbnail", "520x520>", "-strip",
                                                 "-quality", "82", "jpg:-"],
                                      capture_output=True, check=True, timeout=60).stdout
            except (OSError, subprocess.SubprocessError):
                data = b""
            with lock:
                if len(thumbnails) > 2000:
                    thumbnails.clear()
                thumbnails[key] = data
        if data:
            return data, "image/jpeg"
    return read(path), IMAGE_TYPES[os.path.splitext(file)[1].lower()]


def image_type(data: bytes):
    """Decides the type by looking inside the file, not at its name. -> extension or None"""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def move_to_backup(folder, path):
    """A picture that is replaced or removed is not deleted; it is moved into backups/images/."""
    stem, ext = os.path.splitext(os.path.basename(path))
    target_dir = os.path.join(BOOKS, folder, "backups", "images")
    os.makedirs(target_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H.%M.%S")
    target, n = os.path.join(target_dir, f"{stem} ({stamp}){ext}"), 1
    while os.path.exists(target):
        n += 1
        target = os.path.join(target_dir, f"{stem} ({stamp}) {n}{ext}")
    shutil.move(path, target)


def write_caption(idir, name, caption):
    """Writes this picture's line in images/captions.txt; an empty caption removes the line. Other lines stay."""
    caption = " ".join(str(caption or "").split())
    path = os.path.join(idir, compiler.CAPTIONS)
    if os.path.isfile(path):
        lines = read(path).decode("utf-8-sig").splitlines()
    elif not caption:
        return
    else:
        lines = ["# Picture captions. One per line: the picture's name (without extension), a colon, the caption.", ""]
    new, done = [], False
    for line in lines:
        key, colon, _ = line.strip().partition(":")
        if colon and not key.startswith("#") and key.strip() == name:
            if caption and not done:
                new.append(f"{name}: {caption}")
                done = True
        else:
            new.append(line)
    if caption and not done:
        new.append(f"{name}: {caption}")
    data = ("\n".join(new).rstrip("\n") + "\n").encode("utf-8")
    if not os.path.isfile(path) or read(path) != data:
        write(path, data)


def image_op(body):
    """put: adds or replaces the picture · remove: takes it out · rename: follows a page whose id changed ·
    caption: writes its caption. Each returns the new state of the images/ folder."""
    folder = body.get("folder")
    text_path(folder, body.get("file"))
    idir = images_dir(folder)
    op, name = body.get("op"), image_name(body.get("name"))
    with lock:
        if op == "put":
            try:
                data = base64.b64decode(body.get("data") or "", validate=True)
            except (ValueError, TypeError):
                raise Error(400, "The picture could not be read.")
            ext = image_type(data)
            if ext is None:
                raise Error(400, "This file is not a PNG, JPEG or WebP picture.")
            if len(data) > MAX_IMAGE:
                raise Error(413, "The picture is too big (40 MB at most).")
            os.makedirs(idir, exist_ok=True)
            for file in same_named(idir, name):
                move_to_backup(folder, os.path.join(idir, file))
            write(os.path.join(idir, name + ext), data)
        elif op == "remove":
            for file in same_named(idir, name):
                move_to_backup(folder, os.path.join(idir, file))
            write_caption(idir, name, "")
        elif op == "rename":
            to = image_name(body.get("to"))
            if COVER in (name, to):
                raise Error(400, "The name “cover” is reserved for the book’s cover.")
            if same_named(idir, to):
                raise Error(409, f"A picture named “{to}” already exists; the page’s picture kept its old name.")
            for file in same_named(idir, name):
                os.rename(os.path.join(idir, file), os.path.join(idir, to + os.path.splitext(file)[1]))
            old_caption = compiler.read_captions(idir).get(name)
            if old_caption is not None:
                write_caption(idir, name, "")
                write_caption(idir, to, old_caption)
        elif op == "caption":
            write_caption(idir, name, body.get("caption"))
        else:
            raise Error(400, "Unknown picture operation.")
    return image_state(folder)


def compile_book(body):
    folder, file = body.get("folder"), body.get("file")
    path = text_path(folder, file)
    if find_title(read(path).decode("utf-8-sig", errors="replace")) is None:
        raise Error(409, "This text does not start with an “@title” line; it cannot be compiled.")
    with build_lock:
        try:
            result = compiler.compile_book(os.path.join(BOOKS, folder), file)
        except compiler.BuildError as e:
            return {"ok": False, "errors": e.errors}
    result["file"] = os.path.relpath(result["file"], BOOKS)
    return {"ok": True, **result}


def send_to_device(body):
    folder, file = body.get("folder"), body.get("file")
    text_path(folder, file)
    with build_lock:
        try:
            target = compiler.send_to_device(compiler.output_path(os.path.join(BOOKS, folder), file))
        except compiler.BuildError as e:
            return {"ok": False, "errors": e.errors}
    return {"ok": True, "target": target}


class Handler(BaseHTTPRequestHandler):
    server_version = "follow-your-own-path/" + compiler.__version__
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        if os.environ.get("FYOP_LOG"):
            super().log_message(format, *args)

    def send(self, status, data: bytes, ctype, cache=False):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        # cache: pictures whose address carries their version; when the file changes, so does the address.
        self.send_header("Cache-Control", "private, max-age=31536000, immutable" if cache else "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def json(self, data, status=200):
        self.send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def from_here(self, writing):
        """Keeps other web sites from sending requests to this server through the browser."""
        port = self.server.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host") not in allowed:
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin not in {f"http://{h}" for h in allowed}:
            return False
        if writing and (origin is None or not self.headers.get("Content-Type", "").startswith("application/json")):
            return False
        return True

    def handle_request(self, writing):
        try:
            if not self.from_here(writing):
                raise Error(403, "This request does not come from the editor’s own page.")
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            if writing:
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    raise Error(413, "The request is too big.")
                try:
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                except ValueError:
                    raise Error(400, "The request could not be read.")
                if not isinstance(body, dict):
                    raise Error(400, "The request could not be read.")
                if url.path == "/api/save":
                    return self.json(save(body))
                if url.path == "/api/new":
                    return self.json(new_book(body))
                if url.path == "/api/compile":
                    return self.json(compile_book(body))
                if url.path == "/api/send":
                    return self.json(send_to_device(body))
                if url.path == "/api/image":
                    return self.json(image_op(body))
            else:
                if url.path in ("/", "/index.html"):
                    return self.send(200, read(PAGE), "text/html; charset=utf-8")
                if url.path == "/api/books":
                    return self.json({"books": list_books(), "root": BOOKS})
                if url.path == "/api/book":
                    return self.json(get_book(q.get("folder"), q.get("file")))
                if url.path == "/api/images":
                    return self.json(image_state(q.get("folder")))
                if url.path == "/image":
                    data, ctype = get_image(q.get("folder"), q.get("name"), q.get("thumb") == "1")
                    return self.send(200, data, ctype, cache="v" in q)
                if url.path == "/api/version":
                    return self.json({"version": digest(read(text_path(q.get("folder"), q.get("file"))))})
            raise Error(404, "There is no such address.")
        except Error as e:
            self.json({"error": e.message, **e.extra}, e.status)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # keep the server running; let the page show the error
            self.json({"error": f"Server error: {type(e).__name__}: {e}"}, 500)

    def do_GET(self):
        self.handle_request(False)

    def do_POST(self):
        self.handle_request(True)


def main():
    global BOOKS
    ap = argparse.ArgumentParser(description="Visual editor for choose-your-path books.")
    ap.add_argument("books", nargs="?", help="the folder that holds the books (default: books/ next to editor.py)")
    ap.add_argument("--version", action="version", version=f"Follow Your Own Path {compiler.__version__}")
    ap.add_argument("--port", type=int, default=8765, help="port to listen on (default: 8765)")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser")
    ap.add_argument("--device-dir", default=compiler.DEVICE_DIR,
                    help=f"folder on the device that “Send to device” copies into (default: {compiler.DEVICE_DIR})")
    args = ap.parse_args()
    compiler.DEVICE_DIR = args.device_dir
    if args.books:
        BOOKS = os.path.realpath(os.path.expanduser(args.books))
        if not os.path.isdir(BOOKS):
            sys.exit(f"There is no folder {BOOKS}. Create it first, or leave the folder out to use {os.path.join(HERE, 'books')}.")
    else:
        os.makedirs(BOOKS, exist_ok=True)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as e:
        sys.exit(f"Port {args.port} could not be opened ({e.strerror}). The editor may already be running: "
                 f"http://127.0.0.1:{args.port}/ — otherwise try another port: ./editor.py --port {args.port + 1}")
    server.daemon_threads = True
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Editor running: {url}\nBooks folder: {BOOKS}\nPress Ctrl+C to stop.", flush=True)
    if not args.no_browser:
        threading.Timer(0.3, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
