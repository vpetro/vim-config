#!/usr/bin/env python3
import argparse
import html
import json
import os
import secrets
import stat
import subprocess
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote

ASSETS = os.path.dirname(os.path.realpath(__file__))
MOUNTS = {
    "notes": ("Notes", "~/notes"),
    "reviews": ("Reviews", "~/.local/state/pi-pr-review"),
}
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


def plain(name):
    return name != "" and not name.startswith(".") and "/" not in name and "\0" not in name


def links(mounts):
    home = os.path.expanduser("~")
    pairs = []
    for name, (_, root) in mounts.items():
        for path in sorted({root, os.path.realpath(root)}):
            pairs.append(["/" + name, path])
            if path.startswith(home + os.sep):
                pairs.append(["/" + name, "~" + path[len(home):]])
    return json.dumps(pairs)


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

    def listing(self, title, items):
        rows = "".join(
            '<li><a href="{}">{}</a></li>'.format(html.escape(href), html.escape(text)) for text, href in items
        )
        self.page("<h1>{}</h1><ul>{}</ul>".format(html.escape(title), rows).encode(), "html", title)

    def locate(self, names):
        mount = self.server.mounts.get(names[0])
        if mount is None or not all(map(plain, names)):
            return None
        root = os.path.realpath(mount[1])
        real = os.path.realpath(os.path.join(root, *names[1:]))
        parts = [] if real == root else os.path.relpath(real, root).split(os.sep)
        if not all(map(plain, parts)):
            return None
        try:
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

    def directory(self, names, fd):
        dirs, files = [], []
        for name in os.listdir(fd):
            child = self.locate(names + [name])
            if child is None:
                continue
            try:
                mode = os.fstat(child).st_mode
            finally:
                os.close(child)
            if stat.S_ISDIR(mode):
                dirs.append(name + "/")
            elif stat.S_ISREG(mode) and name.lower().endswith(MARKDOWN):
                files.append(name)
        items = [("Parent directory", "../")]
        for name in sorted(dirs, key=str.lower) + sorted(files, key=str.lower):
            items.append((name, "./" + quote(name)))
        self.listing(self.server.mounts[names[0]][0] if len(names) == 1 else names[-1], items)

    def route(self):
        path = self.path.partition("?")[0]
        names = [unquote(part) for part in path.split("/")[1:]]
        if names and names[-1] == "":
            names.pop()
        if not names:
            return self.listing(
                "Markdown server",
                [(label, "/" + name + "/") for name, (label, _) in self.server.mounts.items()],
            )
        if names == ["-", "mermaid.min.js"]:
            with open(os.path.join(ASSETS, "mermaid.min.js"), "rb") as f:
                return self.reply(HTTPStatus.OK, "text/javascript", f.read())
        stamped = names[:2] == ["-", "stamp"]
        if stamped:
            names = names[2:]
        fd = self.locate(names) if names else None
        if fd is None:
            return self.fail(HTTPStatus.NOT_FOUND, "Not found")
        try:
            st = os.fstat(fd)
            if stat.S_ISDIR(st.st_mode) and not stamped:
                if not path.endswith("/"):
                    self.send_response(HTTPStatus.MOVED_PERMANENTLY)
                    self.send_header("Location", path + "/")
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                return self.directory(names, fd)
            if not stat.S_ISREG(st.st_mode) or path.endswith("/"):
                return self.fail(HTTPStatus.NOT_FOUND, "Not found")
            mark = "{}-{}".format(st.st_mtime_ns, st.st_size)
            if stamped:
                return self.reply(
                    HTTPStatus.OK, "text/javascript", 'window.__mdvStamp = "{}";\n'.format(mark).encode()
                )
            with open(fd, "rb", closefd=False) as f:
                body = f.read()
        finally:
            os.close(fd)
        if names[-1].lower().endswith(MARKDOWN):
            return self.page(
                body,
                os.path.join(ASSETS, "reader.lua"),
                names[-1],
                ["stamp=" + mark, "stampfile=/-/stamp/" + quote("/".join(names))],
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


def create(port=8765, mounts=None):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.mounts = mounts or {
        name: (label, os.path.expanduser(path)) for name, (label, path) in MOUNTS.items()
    }
    server.links = links(server.mounts)
    server.hosts = {"{}:{}".format(host, server.server_address[1]) for host in ("127.0.0.1", "localhost")}
    return server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    server = create(parser.parse_args().port)
    print("http://127.0.0.1:{}/".format(server.server_address[1]), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
