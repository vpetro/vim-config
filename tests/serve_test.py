import http.client
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
spec = importlib.util.spec_from_file_location("serve", os.path.join(HERE, "..", "pandoc", "serve.py"))
serve = importlib.util.module_from_spec(spec)
spec.loader.exec_module(serve)

DOC = """---
title: "Fixture <script>window.pwned = 1</script>"
theme: 'x"; window.pwned = 2; //'
stampfile: https://example.invalid/x
mounts: field-notes
---

See [relative](sub/other.md), [absolute]({notes}/sub/other.md) and
[file url](file://{reviews}/report.md#top).

- item
  <!-- PV: list note
  > FABLE: reply
  -->

<script>window.pwned = 3</script>

<img src="x" onerror="window.pwned = 4">

<iframe src="/notes/sub/other.md"></iframe>

<meta http-equiv="refresh" content="0;url=https://example.invalid/">

```mermaid
flowchart LR
  A --> B
```
"""


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


class ServeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = os.path.realpath(cls.tmp.name)
        cls.notes = os.path.join(base, "notes")
        cls.secret = os.path.join(base, "outside", "secret.md")
        reviews = os.path.join(base, "reviews")
        write(os.path.join(cls.notes, "doc.md"), DOC.format(notes=cls.notes, reviews=reviews))
        write(os.path.join(cls.notes, "sub", "other.md"), "# Other\n")
        write(os.path.join(cls.notes, "page.html"), "<script>window.pwned = 5</script>\n")
        write(os.path.join(cls.notes, ".hidden.md"), "hidden\n")
        write(os.path.join(cls.notes, ".git", "config"), "hidden\n")
        write(os.path.join(reviews, "report.md"), "# Report\n")
        write(os.path.join(base, "outside", "secret.md"), "secret\n")
        os.symlink(os.path.join(base, "outside", "secret.md"), os.path.join(cls.notes, "escape.md"))
        os.symlink(os.path.join(base, "outside"), os.path.join(cls.notes, "escape"))
        cls.server = serve.create(0, {"notes": ("Notes", cls.notes), "reviews": ("Reviews", reviews)})
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def get(self, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.request("GET", path, headers=headers or {})
        res = conn.getresponse()
        body = res.read().decode()
        conn.close()
        return res, body

    def test_renders_markdown_without_active_content(self):
        res, body = self.get("/notes/doc.md")
        self.assertEqual(res.status, 200)
        policy = res.getheader("Content-Security-Policy")
        nonce = re.search(r"script-src 'nonce-([\w-]+)';", policy).group(1)
        scripts = re.findall(r"<script[^>]*>", body)
        self.assertEqual(len(scripts), 4)
        for tag in scripts:
            self.assertIn('nonce="{}"'.format(nonce), tag)
        self.assertNotIn("pwned = 2", body)
        self.assertNotIn("example.invalid/x", body)
        self.assertIn("&lt;script&gt;window.pwned = 1", body)
        for tag in ("<img", "<iframe", "<meta http-equiv"):
            self.assertNotIn(tag, body)
        self.assertRegex(body, r'(?s)<li>.*data-tag="PV".*data-tag="FABLE".*</li>')
        self.assertIn('<pre class="mermaid">', body)
        self.assertIn('href="sub/other.md"', body)
        self.assertIn('href="/notes/sub/other.md"', body)
        self.assertIn('href="/reviews/report.md#top"', body)

    def test_rejects_requests_outside_the_mounts(self):
        self.assertEqual(self.get("/notes/doc.md", {"Host": "example.com"})[0].status, 403)
        cross = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"}
        self.assertEqual(self.get("/-/stamp/notes/doc.md", cross)[0].status, 403)
        for path in (
            "/notes/../outside/secret.md",
            "/notes/%2e%2e/outside/secret.md",
            "/notes/..%2Foutside%2Fsecret.md",
            "/notes/escape.md",
            "/notes/escape/secret.md",
            "/-/stamp/notes/escape.md",
            "/notes/.hidden.md",
            "/notes/.git/config",
            "/outside/secret.md",
        ):
            res, body = self.get(path)
            self.assertEqual(res.status, 404, path)
            self.assertNotIn("secret", body)
        listing = self.get("/notes/")[1]
        self.assertEqual(re.findall(r'<li><a href="([^"]*)"', listing), ["../", "./sub/", "./doc.md"])
        res, body = self.get("/notes/page.html")
        self.assertEqual(res.getheader("Content-Type"), "text/plain; charset=utf-8")
        self.assertIn("sandbox", res.getheader("Content-Security-Policy"))
        self.assertEqual(res.getheader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(res.getheader("Cross-Origin-Resource-Policy"), "same-origin")

    def test_reads_stay_inside_while_a_file_becomes_a_symlink(self):
        target = os.path.join(self.notes, "race.txt")
        spare = os.path.join(self.notes, ".race")
        stop = threading.Event()

        def flip():
            while not stop.is_set():
                os.symlink(self.secret, spare)
                os.replace(spare, target)
                write(spare, "inside\n")
                os.replace(spare, target)

        write(target, "inside\n")
        flipper = threading.Thread(target=flip)
        flipper.start()
        try:
            bodies = {self.get("/notes/race.txt")[1] for _ in range(400)}
        finally:
            stop.set()
            flipper.join()
        self.assertEqual(bodies, {"inside\n", "Not found\n"})

    def test_frontmatter_does_not_select_server_rendering(self):
        assets = os.path.join(HERE, "..", "pandoc")
        res = subprocess.run(
            [
                "pandoc",
                "--from", os.path.join(assets, "reader.lua"),
                "--to", "html5",
                "--lua-filter", os.path.join(assets, "pv.lua"),
                "--metadata", "srcdir=/tmp/example",
            ],
            input=b"---\nmounts: field-notes\n---\n\n![map](map.png)\n",
            capture_output=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(b'src="file:///tmp/example/map.png"', res.stdout)

    def test_follows_changes_on_disk(self):
        path = os.path.join(self.notes, "sub", "other.md")
        before = self.get("/-/stamp/notes/sub/other.md")[1]
        self.assertIn(re.search(r'"(.+)"', before).group(1), self.get("/notes/sub/other.md")[1])
        write(path, "# Other\n\nEdited.\n")
        write(os.path.join(self.notes, "sub", "new.md"), "# New\n")
        self.assertNotEqual(self.get("/-/stamp/notes/sub/other.md")[1], before)
        self.assertIn("Edited.", self.get("/notes/sub/other.md")[1])
        self.assertIn('href="./new.md"', self.get("/notes/sub/")[1])


if __name__ == "__main__":
    unittest.main()
