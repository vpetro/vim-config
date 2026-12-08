#!/usr/bin/env python3
import argparse
import bisect
import hashlib
import html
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
FENCE = re.compile(rb"[ \t]*(`{3,}|~{3,})")
TOKEN = re.compile(rb"`+|<!--")
TAG = re.compile(rb"(?:[ \t\r\f\v]*>)*[ \t\r\f\v]*([A-Z]+):")
RECENT = 30
ENTRIES = 20000
DEPTH = 24
SIZE = 4 << 20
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


def comments(text):
    found, fence, note = [], None, None
    for line in text.split(b"\n"):
        start = 0
        if note is not None:
            end = line.find(b"-->")
            if end < 0:
                note.append(line)
                continue
            note.append(line[:end])
            found.append(note)
            note, start = None, end + 3
        elif fence:
            rest = line.strip()
            if rest.startswith(fence) and not rest.strip(fence[:1]):
                fence = None
            continue
        else:
            opened = FENCE.match(line)
            if opened and not (opened.group(1).startswith(b"`") and b"`" in line[opened.end():]):
                fence = opened.group(1)
                continue
        tokens = list(TOKEN.finditer(line, start))
        ticks = {}
        for n, token in enumerate(tokens):
            if token.group() != b"<!--":
                ticks.setdefault(len(token.group()), []).append(n)
        n = 0
        while n < len(tokens):
            token = tokens[n]
            if token.group() == b"<!--":
                end = line.find(b"-->", token.end())
                if end < 0:
                    note = [line[token.end():]]
                    break
                found.append([line[token.end():end]])
                while n < len(tokens) and tokens[n].start() < end + 3:
                    n += 1
            else:
                same = ticks[len(token.group())]
                after = bisect.bisect_right(same, n)
                n = same[after] + 1 if after < len(same) else n + 1
    return found


def review(text):
    pending = total = 0
    for lines in comments(text):
        tags = []
        for line in lines:
            if not tags and not line.strip():
                continue
            tagged = TAG.match(line)
            tag = tagged.group(1) if tagged else b""
            if 0 < len(tag) <= 8 and tag not in MARKERS:
                tags.append(tag)
            elif not tags:
                break
        if tags:
            total += len(tags)
            pending += tags[-1] == b"PV"
    return pending, total


class Index:
    def __init__(self, mounts):
        self.mounts = mounts
        self.lock = threading.Lock()
        self.counts = {}
        self.view = None
        self.due = 0

    def get(self):
        with self.lock:
            started = time.monotonic()
            if self.view is None or started >= self.due:
                self.view = self.scan()
                ended = time.monotonic()
                self.due = ended + max(REFRESH, LOAD * (ended - started))
            return self.view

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
                entries = sorted(found, key=lambda entry: entry.name)
        except OSError:
            return
        for entry in entries:
            if budget[0] <= 0:
                return
            budget[0] -= 1
            name = entry.name
            if not plain(name):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    if depth < DEPTH:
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

    def reply(self, status, content_type, body, policy=INERT):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", policy)
        self.end_headers()
        self.wfile.write(body)

    def fail(self, status, text=None):
        self.reply(status, TEXT, (text or status.phrase).encode() + b"\n")

    def stamp(self, mark):
        self.reply(HTTPStatus.OK, "text/javascript", 'window.__mdvStamp = "{}";\n'.format(mark).encode())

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

    def entries(self, names, fd):
        dirs, files = [], []
        with os.scandir(fd) as found:
            for entry in found:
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
        return sorted(dirs, key=str.lower), sorted(files, key=lambda found: found[0].lower())

    def directory(self, names, dirs, files):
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
            ["stamp=" + digest((dirs, files)), "stampfile=/-/stamp/" + quote(os.fsencode("/".join(names)))],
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
                dirs, files = self.entries(names, fd)
                if stamped:
                    return self.stamp(digest((dirs, files)))
                return self.directory(names, dirs, files)
            if not stat.S_ISREG(st.st_mode) or path.endswith("/"):
                return self.fail(HTTPStatus.NOT_FOUND, "Not found")
            mark = "{}-{}".format(st.st_mtime_ns, st.st_size)
            if stamped:
                return self.stamp(mark)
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
