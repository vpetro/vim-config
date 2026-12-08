#!/usr/bin/env python3
import argparse
import array
import bisect
import hashlib
import html
import itertools
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote

ASSETS = os.path.dirname(os.path.realpath(__file__))
MOUNTS = {
    "notes": ("Notes", "~/notes"),
    "reviews": ("Reviews", "~/.local/state/pi-pr-review"),
}
CONFIG = "~/.config/mdpreview/mounts.json"
PORT = 8765
MARKDOWN = (".md", ".markdown")
IMAGES = {
    ".avif": "image/avif",
    ".gif": "image/gif",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
}
TEXT = "text/plain; charset=utf-8"
NOFOLLOW = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
INERT = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
PAGE = (
    "default-src 'none'; script-src 'nonce-{nonce}'; "
    "style-src 'unsafe-inline'; img-src 'self' data:; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
MARKERS = {b"TODO", b"NOTE", b"FIXME", b"HACK", b"XXX", b"BUG", b"TBD", b"WIP", b"NB", b"PS"}
FENCE = re.compile(rb"`{3,}|~{3,}")
ITEM = re.compile(rb"(?:[-+*]|[0-9]{1,9}[.)])(?=[ \t]|\r?$)")
PLAIN = re.compile(rb"\s*(```+(?=[^`]*$)|~~~+)")
RULE = re.compile(rb"(?:(?:-[ \t]*){3,}|(?:_[ \t]*){3,}|(?:\*[ \t]*){3,})\r?$")
HEADING = re.compile(rb"#{1,6}(?:[ \t]|\r?$)")
BLOCK = re.compile(
    rb"</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir"
    rb"|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend"
    rb"|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td"
    rb"|tfoot|th|thead|title|tr|track|ul)(?:[ \t]|/?>|\r?$)",
    re.I,
)
ALONE = re.compile(rb"(?:<[a-z][a-z0-9-]*(?:[ \t][^<>]*)?/?>|</[a-z][a-z0-9-]*[ \t]*>)[ \t\r]*$", re.I)
OPAQUE = (
    (re.compile(rb"<(?:script|pre|style|textarea)(?:[ \t>]|\r?$)", re.I), (b"</script>", b"</pre>", b"</style>", b"</textarea>")),
    (re.compile(rb"<\?"), (b"?>",)),
    (re.compile(rb"<!\[CDATA\["), (b"]]>",)),
    (re.compile(rb"<![a-z]", re.I), (b">",)),
)
TOKEN = re.compile(rb"\\[!-/:-@\[-`{-~]|`+|<!--")
RUN = re.compile(rb"`+")
NESTING = 32
TAG = re.compile(rb"(?:[ \t\r\f\v]*>)*[ \t\r\f\v]*([A-Z]+):")
RECENT = 30
ENTRIES = 20000
DEPTH = 24
SIZE = 4 << 20
KEPT = 64
REFRESH = 0.5
LOAD = 20


def plain(name):
    return name != "" and not name.startswith(".") and "/" not in name and "\0" not in name


def shown(path):
    return os.fsencode(path).decode(errors="replace")


def digest(value):
    return hashlib.sha256(repr(value).encode("utf-8", "surrogateescape")).hexdigest()[:16]


def links(mounts):
    home = os.path.expanduser("~")
    pairs = []
    for name, (_, root) in mounts.items():
        for path in sorted({root, os.path.realpath(root)}):
            pairs.append(["/" + quote(name), path])
            if path.startswith(home + os.sep):
                pairs.append(["/" + quote(name), "~" + path[len(home):]])
    return json.dumps(pairs)


def margin(text, col=0):
    rest = text.lstrip(b" \t")
    for byte in text[:len(text) - len(rest)]:
        col += 4 - col % 4 if byte == 9 else 1
    return col, rest


def marker(rest, col):
    col, rest = col + 1, rest[1:]
    if rest[:1] in (b" ", b"\t"):
        col, rest = col + (1 if rest[:1] == b" " else 4 - col % 4), rest[1:]
    return (col,) + margin(rest, col)


def rows(text, start, stop):
    while True:
        end = text.find(b"\n", start, stop)
        if end < 0:
            yield start, text[start:stop]
            return
        yield start, text[start:end]
        start = end + 1


def feed(thread, line):
    if thread[2] or (not thread[0] and not line.strip()):
        return
    tagged = TAG.match(line)
    tag = tagged.group(1) if tagged else b""
    if 0 < len(tag) <= 8 and tag not in MARKERS:
        thread[0] += 1
        thread[1] = tag
    elif not thread[0]:
        thread[2] = True


def done(thread, tally):
    if thread[0]:
        tally[0] += thread[1] == b"PV"
        tally[1] += thread[0]


def spans(text, tally):
    if b"<!--" not in text:
        return
    runs = {}
    for run in RUN.finditer(text):
        runs.setdefault(run.end() - run.start(), array.array("I")).append(run.start())
    at = 0
    while True:
        token = TOKEN.search(text, at)
        if token is None:
            return
        at = token.end()
        if token.group() == b"<!--":
            if text.startswith((b">", b"->"), at):
                continue
            end = text.find(b"-->", at)
            if end < 0:
                return
            thread = [0, b"", False]
            for _, line in rows(text, at, end):
                feed(thread, line)
            done(thread, tally)
            at = end + 3
        elif token.group().startswith(b"`"):
            same = runs.get(at - token.start(), ())
            after = bisect.bisect_left(same, at)
            if after < len(same):
                at = same[after] + at - token.start()


def scan(text, front):
    tally, para, offsets = [0, 0], bytearray(), []
    note = fence = html = bare = block = None
    quoted = inside = shift = 0
    until, closes = -1, True

    def flush():
        if para:
            spans(bytes(para), tally)
            del para[:]

    def kept():
        live = []
        for d, n in offsets:
            if d > depth or n > (col if d == depth else marks[d]):
                break
            live.append((d, n))
        return live

    for at, line in rows(text, 0, len(text)):
        padded = at <= until
        if not padded:
            run = PLAIN.match(line)
            if block:
                if run and run.group(1).startswith(block) and not line.strip().strip(b"`~"):
                    block = None
            elif run:
                block = run.group(1)
            elif closes and line.lstrip().startswith(b"<!--") and b"-->" not in line:
                close = text.find(b"-->", at + len(line))
                closes = close >= 0
                if closes:
                    until = text.find(b"\n", close)
                    until = len(text) if until < 0 else until
                    least = shift = margin(line)[0]
                    for _, later in rows(text, at + len(line) + 1, until):
                        if later.strip():
                            least = min(least, margin(later)[0])
                            if not least:
                                break
                    shift -= least
        if front:
            if front == 1 and line.rstrip() == b"---":
                front = 2
                continue
            front = 0 if front == 1 or (front == 2 and not line.strip()) else 3
            if front:
                if line.rstrip() in (b"---", b"...") and not (padded and shift):
                    front = 0
                continue
        col, rest = margin(line)
        if padded:
            col += shift
        marks, origin = [], 0
        while rest.startswith(b">") and len(marks) < NESTING:
            if col - max([n for d, n in offsets if d == len(marks) and n <= col], default=origin) > 3:
                break
            marks.append(col)
            origin, col, rest = marker(rest, col)
        depth = len(marks)
        blank = not rest.strip()
        raw = note or fence or html
        if raw and (depth == raw[1] and (blank or col >= raw[2]) or depth > raw[1] and marks[raw[1]] >= raw[2]):
            if note:
                body = rest if raw[1] else line
                end = body.rfind(b"-->")
                if end < 0:
                    feed(raw[0], body)
                    continue
                if not body[end + 3:].strip():
                    feed(raw[0], body[:end])
                    done(raw[0], tally)
                note = None
            elif fence:
                if depth == raw[1] and col - raw[2] < 4 and rest.startswith(raw[0]) and not rest.strip().strip(raw[0][:1]):
                    fence = None
            elif any(end in line.lower() for end in raw[0]) or (blank and depth == raw[1] and not raw[0]):
                html = None
            continue
        note = fence = html = None
        if blank:
            flush()
            quoted = depth
            if bare is not None:
                del offsets[bare:]
            while offsets and offsets[-1][0] > depth:
                offsets.pop()
            continue
        live = kept()
        if depth > (inside if para else quoted) or (len(live) < len(offsets) and offsets[len(live)][0] < depth):
            flush()
            offsets = live
        quoted, bare = depth, None
        while True:
            live = kept()
            base = live[-1][1] if live and live[-1][0] == depth else origin
            matched = para and len(live) == len(offsets) and depth >= inside
            if col - base >= 4:
                if para:
                    para += rest + b"\n"
                else:
                    offsets = live
                break
            if rest.startswith(b">") and depth < NESTING:
                marks.append(col)
                origin, col, rest = marker(rest, col)
                depth += 1
                flush()
                offsets, quoted = live, depth
                if not rest.strip():
                    break
                continue
            if RULE.match(rest) or (matched and rest[:1] in b"=-" and not rest.strip().strip(rest[:1])):
                flush()
                offsets = live
                break
            opened = FENCE.match(rest)
            if opened and not (opened.group().startswith(b"`") and b"`" in rest[opened.end():]):
                flush()
                offsets, fence = live, (opened.group(), depth, base)
                break
            if rest.startswith(b"<!--"):
                flush()
                offsets = live
                end = rest.rfind(b"-->", 4)
                thread = [0, b"", False]
                if end < 0:
                    feed(thread, rest[4:])
                    note = (thread, depth, base)
                elif not rest[end + 3:].strip():
                    feed(thread, rest[4:end])
                    done(thread, tally)
                break
            opaque = [ends for start, ends in OPAQUE if start.match(rest)]
            if opaque or BLOCK.match(rest) or (not matched and ALONE.match(rest)):
                flush()
                offsets = live
                if not opaque or not any(end in rest.lower() for end in opaque[0]):
                    html = (opaque[0] if opaque else (), depth, base)
                break
            if HEADING.match(rest):
                flush()
                offsets = live
                spans(rest, tally)
                break
            item = ITEM.match(rest)
            if item and len(live) < NESTING:
                start = col + item.end()
                after, body = margin(rest[item.end():], start)
                first = item.group() in (b"-", b"+", b"*", b"1.", b"1)")
                if not matched or (first and body.strip()):
                    flush()
                    offsets = live + [(depth, after if start < after <= start + 4 and body.strip() else start + 1)]
                    if not body.strip():
                        bare = len(live)
                        break
                    col, rest = after, body
                    continue
            if not para:
                offsets, inside = live, depth
            para += rest + b"\n"
            break
    flush()
    return None if front == 3 else tally


def review(text):
    text = text[3:] if text.startswith(b"\xef\xbb\xbf") else text
    return tuple(scan(text, 1) or scan(text, 0))


class Cache:
    def __init__(self):
        self.lock = threading.Lock()
        self.held = {}

    def get(self, key, build, fresh=False):
        with self.lock:
            started = time.monotonic()
            held = self.held.get(key)
            if fresh or held is None or started >= held[0]:
                value = build()
                ended = time.monotonic()
                if len(self.held) >= KEPT:
                    self.held.clear()
                held = self.held[key] = (ended + max(REFRESH, LOAD * (ended - started)), value)
            return held[1]


class Index:
    def __init__(self, mounts):
        self.mounts = mounts
        self.cache = Cache()
        self.counts = {}

    def get(self):
        return self.cache.get(None, self.scan)

    def scan(self):
        counts, files, mounts = {}, [], []
        for name, (label, root) in self.mounts.items():
            try:
                fd = os.open(os.path.realpath(root), os.O_RDONLY | os.O_DIRECTORY)
            except OSError:
                continue
            mounts.append((name, label))
            try:
                self.walk(fd, name, 0, [ENTRIES], counts, files)
            finally:
                os.close(fd)
        self.counts = counts
        files.sort(key=lambda found: (-found[1], found[0]))
        pending = [found for found in files if found[2]]
        recent = files[:RECENT]
        return digest((mounts, pending, recent)), mounts, pending, recent

    def walk(self, fd, path, depth, budget, counts, files):
        try:
            with os.scandir(fd) as found:
                entries = sorted(itertools.islice(found, budget[0]), key=lambda entry: entry.name)
        except OSError:
            return
        budget[0] -= len(entries)
        for entry in entries:
            name = entry.name
            if not plain(name):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    if depth < DEPTH and budget[0] > 0:
                        child = os.open(name, NOFOLLOW | os.O_DIRECTORY, dir_fd=fd)
                        try:
                            self.walk(child, path + "/" + name, depth + 1, budget, counts, files)
                        finally:
                            os.close(child)
                elif name.lower().endswith(MARKDOWN):
                    st = entry.stat(follow_symlinks=False)
                    if stat.S_ISREG(st.st_mode):
                        key = path + "/" + name
                        mark = (st.st_mtime_ns, st.st_size)
                        known = self.counts.get(key)
                        counts[key] = known if known and known[0] == mark else (mark, self.count(fd, name))
                        files.append((key, st.st_mtime_ns) + counts[key][1])
            except OSError:
                continue

    def count(self, parent, name):
        try:
            fd = os.open(name, NOFOLLOW, dir_fd=parent)
        except OSError:
            return 0, 0
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > SIZE:
                return 0, 0
            with open(fd, "rb", closefd=False) as f:
                text = f.read(SIZE)
        finally:
            os.close(fd)
        return review(text) if b"<!--" in text else (0, 0)


class Handler(BaseHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        super().end_headers()

    def log_request(self, code="-", size="-"):
        if not getattr(self, "path", "").startswith("/-/stamp/"):
            super().log_request(code, size)

    def reply(self, status, content_type, body, policy=INERT, headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", policy)
        self.end_headers()
        self.wfile.write(body)

    def fail(self, status, text=None):
        self.reply(status, TEXT, (text or status.phrase).encode() + b"\n")

    def stamp(self, mark, headers=()):
        self.reply(
            HTTPStatus.OK, "text/javascript", 'window.__mdvStamp = "{}";\n'.format(mark).encode(), headers=headers
        )

    def page(self, source, reader, title, variables=()):
        nonce = secrets.token_urlsafe(16)
        cmd = [
            "pandoc",
            "--from", reader,
            "--to", "html5",
            "--standalone",
            "--template", os.path.join(ASSETS, "preview.html"),
            "--lua-filter", os.path.join(ASSETS, "pv.lua"),
            "--metadata", "pagetitle=" + title,
            "--variable", "mounts=" + self.server.links,
            "--variable", "mermaid=/-/mermaid.min.js",
            "--variable", "nonce=" + nonce,
        ]
        for variable in variables:
            cmd += ["--variable", variable]
        try:
            res = subprocess.run(cmd, input=source, capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as err:
            res = subprocess.CompletedProcess(cmd, 1, b"", str(err).encode())
        if res.returncode != 0:
            sys.stderr.write(res.stderr.decode(errors="replace") + "\n")
            return self.fail(HTTPStatus.INTERNAL_SERVER_ERROR, "Unable to render this document.")
        self.reply(HTTPStatus.OK, "text/html; charset=utf-8", res.stdout, PAGE.format(nonce=nonce))

    def home(self):
        mark, mounts, pending, recent = self.server.index.get()

        def link(path, text):
            return '<a href="./{}">{}</a>'.format(quote(os.fsencode(path)), html.escape(shown(text)))

        def table(heads, files, cells, empty):
            if not files:
                return "<p>{}</p>".format(empty)
            rows = "".join(
                "<tr>{}</tr>".format("".join("<td>{}</td>".format(cell) for cell in cells(*found))) for found in files
            )
            return "<table><thead><tr>{}</tr></thead><tbody>{}</tbody></table>".format(
                "".join("<th>{}</th>".format(head) for head in heads), rows
            )

        def when(mtime):
            try:
                return time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime / 1e9))
            except (OverflowError, OSError, ValueError):
                return ""

        body = (
            "<h1>Markdown server</h1><h2>Pending review notes</h2>{}"
            "<h2>Recently updated</h2>{}<h2>Mounts</h2><ul>{}</ul>"
        ).format(
            table(
                ("Document", "Pending", "Notes", "Updated"),
                pending,
                lambda path, mtime, waiting, total: (link(path, path), waiting, total, when(mtime)),
                "No pending review notes.",
            ),
            table(
                ("Document", "Updated"),
                recent,
                lambda path, mtime, waiting, total: (link(path, path), when(mtime)),
                "No Markdown files found.",
            ),
            "".join("<li>{}</li>".format(link(name + "/", label)) for name, label in mounts),
        )
        self.page(body.encode(), "html", "Markdown server", ["stamp=" + mark, "stampfile=/-/stamp/"])

    def locate(self, names):
        mount = self.server.mounts.get(names[0])
        if mount is None or not all(map(plain, names)):
            return None
        try:
            root = os.path.realpath(mount[1])
            real = os.path.realpath(os.path.join(root, *names[1:]))
            parts = [] if real == root else os.path.relpath(real, root).split(os.sep)
            if not all(map(plain, parts)):
                return None
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            for part in parts:
                parent = fd
                try:
                    fd = os.open(part, NOFOLLOW, dir_fd=parent)
                finally:
                    os.close(parent)
        except OSError:
            return None
        return fd

    def entries(self, names, fd, limit=None):
        dirs, files, polled = [], [], None
        with os.scandir(fd) as found:
            for n, entry in enumerate(itertools.islice(found, limit)):
                if n == ENTRIES:
                    polled = len(dirs), len(files)
                name = entry.name
                if not plain(name):
                    continue
                try:
                    if entry.is_symlink():
                        child = self.locate(names + [name])
                        if child is None:
                            continue
                        try:
                            st = os.fstat(child)
                        finally:
                            os.close(child)
                    else:
                        st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISDIR(st.st_mode):
                    dirs.append(name)
                elif stat.S_ISREG(st.st_mode) and name.lower().endswith(MARKDOWN):
                    files.append((name, st.st_mtime_ns, st.st_size))
        polled = polled or (len(dirs), len(files))
        mark = digest((sorted(dirs[:polled[0]]), sorted(files[:polled[1]])))
        return sorted(dirs, key=str.lower), sorted(files, key=lambda found: found[0].lower()), mark

    def directory(self, names, dirs, files, mark):
        title = self.server.mounts[names[0]][0] if len(names) == 1 else names[-1]
        items = [("Parent directory", "../")]
        items += [(name + "/", "./" + quote(os.fsencode(name)) + "/") for name in dirs]
        items += [(name, "./" + quote(os.fsencode(name))) for name, _, _ in files]
        rows = "".join(
            '<li><a href="{}">{}</a></li>'.format(href, html.escape(shown(text))) for text, href in items
        )
        self.page(
            "<h1>{}</h1><ul>{}</ul>".format(html.escape(shown(title)), rows).encode(),
            "html",
            shown(title),
            ["stamp=" + mark, "stampfile=/-/stamp/" + quote(os.fsencode("/".join(names)))],
        )

    def route(self):
        path = self.path.partition("?")[0]
        names = [unquote(part, errors="surrogateescape") for part in path.split("/")[1:]]
        if names and names[-1] == "":
            names.pop()
        if not names:
            return self.home()
        if names == ["-", "mermaid.min.js"]:
            with open(os.path.join(ASSETS, "mermaid.min.js"), "rb") as f:
                return self.reply(HTTPStatus.OK, "text/javascript", f.read())
        stamped = names[:2] == ["-", "stamp"]
        if stamped:
            names = names[2:]
            if not names:
                return self.stamp(self.server.index.get()[0])
        fd = self.locate(names)
        if fd is None:
            return self.fail(HTTPStatus.NOT_FOUND, "Not found")
        try:
            st = os.fstat(fd)
            if stat.S_ISDIR(st.st_mode):
                if not stamped and not path.endswith("/"):
                    self.send_response(HTTPStatus.MOVED_PERMANENTLY)
                    self.send_header("Location", path + "/")
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                key = (names[0], st.st_dev, st.st_ino)
                if stamped:
                    return self.stamp(self.server.listings.get(key, lambda: self.entries(names, fd, ENTRIES)[2]))
                dirs, files, mark = self.entries(names, fd)
                self.server.listings.get(key, lambda: mark, True)
                return self.directory(names, dirs, files, mark)
            if not stat.S_ISREG(st.st_mode) or path.endswith("/"):
                return self.fail(HTTPStatus.NOT_FOUND, "Not found")
            mark = "{}-{}".format(st.st_mtime_ns, st.st_size)
            if stamped:
                return self.stamp(mark, [("X-Mdpreview-File", "{}-{}".format(st.st_dev, st.st_ino))])
            with open(fd, "rb", closefd=False) as f:
                body = f.read()
        finally:
            os.close(fd)
        if names[-1].lower().endswith(MARKDOWN):
            return self.page(
                body,
                os.path.join(ASSETS, "reader.lua"),
                shown(names[-1]),
                ["stamp=" + mark, "stampfile=/-/stamp/" + quote(os.fsencode("/".join(names)))],
            )
        self.reply(HTTPStatus.OK, IMAGES.get(os.path.splitext(names[-1])[1].lower(), TEXT), body)

    def do_GET(self):
        if self.headers.get("Host") not in self.server.hosts:
            return self.fail(HTTPStatus.FORBIDDEN)
        site = self.headers.get("Sec-Fetch-Site")
        if site not in (None, "same-origin", "none") and self.headers.get("Sec-Fetch-Mode") != "navigate":
            return self.fail(HTTPStatus.FORBIDDEN)
        try:
            self.route()
        except (FileNotFoundError, PermissionError):
            self.fail(HTTPStatus.NOT_FOUND, "Not found")


def mount(name, label, path, base=None):
    for value in (name, label, path):
        if not isinstance(value, str) or value == "" or not value.isprintable():
            raise ValueError("invalid mount {!r}: {!r}".format(name, value))
    if not plain(name) or name == "-":
        raise ValueError("invalid mount name: {!r}".format(name))
    path = os.path.expanduser(path)
    if base is not None:
        path = os.path.join(base, path)
    if not os.path.isabs(path):
        raise ValueError("path for mount {} must be absolute or start with ~: {!r}".format(name, path))
    return label, os.path.normpath(path)


def listen(value):
    number = value
    if isinstance(value, str) and value.isdecimal():
        number = int(value)
    if type(number) is not int or not 0 <= number <= 65535:
        raise ValueError("invalid port: {!r}".format(value))
    return number


def load(path, required):
    try:
        with open(path, "rb") as f:
            data = json.load(f)
    except FileNotFoundError:
        if required:
            raise ValueError("config file not found: {}".format(path))
        return {}
    except (OSError, ValueError) as err:
        raise ValueError("cannot read config file {}: {}".format(path, err))
    if not isinstance(data, dict) or not isinstance(data.get("mounts", {}), dict):
        raise ValueError("config file {} must be an object with a mounts object".format(path))
    return data


def options(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--port")
    parser.add_argument("--config")
    parser.add_argument("--mount", action="append", default=[], metavar="NAME[:LABEL]=PATH")
    args = parser.parse_args(argv)
    chosen = args.config or os.environ.get("MDPREVIEW_CONFIG")
    try:
        data = load(os.path.expanduser(chosen or CONFIG), bool(chosen))
        mounts = {name: mount(name, label, path) for name, (label, path) in MOUNTS.items()}
        for name, entry in data.get("mounts", {}).items():
            if isinstance(entry, dict):
                mounts[name] = mount(name, entry.get("label", name), entry.get("path"))
            else:
                mounts[name] = mount(name, name, entry)
        for spec in args.mount:
            target, _, path = spec.partition("=")
            name, _, label = target.partition(":")
            mounts[name] = mount(name, label or name, path, os.getcwd())
        return listen(args.port or os.environ.get("MDPREVIEW_PORT") or data.get("port", PORT)), mounts
    except ValueError as err:
        parser.error(str(err))


def create(port=PORT, mounts=None):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.mounts = mounts or {
        name: (label, os.path.expanduser(path)) for name, (label, path) in MOUNTS.items()
    }
    server.links = links(server.mounts)
    server.index = Index(server.mounts)
    server.listings = Cache()
    server.hosts = {"{}:{}".format(host, server.server_address[1]) for host in ("127.0.0.1", "localhost")}
    return server


def main():
    server = create(*options())
    print("http://127.0.0.1:{}/".format(server.server_address[1]), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
