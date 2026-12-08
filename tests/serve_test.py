import contextlib
import html
import http.client
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
from unittest import mock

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

See [relative](sub/other.md), [absolute]({notes}/sub/other.md),
[file url](file://{reviews}/report.md#top) and [plan]({plans}/followup.md).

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


FOLLOWUP = """# Follow-up

First paragraph.

<!-- PV: is this right?
> FABLE: Yes, because of the schedule.
>> PV: then say so in the text.
-->

- item
  <!-- PV: and this one?
  > FABLE: Fixed.
  -->
"""

ANSWERED = """# Answered

Text.

<!-- PV: unclear.
> FABLE: Reworded.
-->

<!-- TODO: PV: not a note -->

Write `<!-- PV: inline example -->` or:

```markdown
<!-- PV: fenced example -->
```
"""


EXAMPLES = """# Examples

A code span that crosses lines: `<!-- PV: span
example -->` ends here.

    <!-- PV: indented example -->

> ```markdown
> <!-- PV: quoted fence example -->
> ```

<!-- PV: the only real note -->
"""


def write(path, text, mtime=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    if mtime:
        os.utime(path, (mtime, mtime))


class ServeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = os.path.realpath(cls.tmp.name)
        cls.notes = os.path.join(base, "notes")
        cls.secret = os.path.join(base, "outside", "secret.md")
        reviews = os.path.join(base, "reviews")
        cls.plans = os.path.join(base, "repo", ".local", "plans")
        later = time.time() + 3600
        write(os.path.join(cls.plans, "followup.md"), FOLLOWUP, later + 30)
        write(os.path.join(cls.plans, "open <img src=x onerror=alert(1)>.md"), "<!-- PV: first note -->\n", later + 20)
        write(os.path.join(cls.plans, "answered.md"), ANSWERED, later + 10)
        write(os.path.join(cls.plans, "examples.md"), EXAMPLES, later + 5)
        write(os.path.join(cls.plans, "bom.md"), "\ufeff```markdown\n<!-- PV: example -->\n```\n")
        write(os.path.join(cls.plans, ".hidden.md"), "<!-- PV: hidden -->\n", later + 40)
        write(os.path.join(cls.plans, ".secret", "inside.md"), "<!-- PV: hidden -->\n", later + 40)
        write(os.path.join(cls.plans, "live", "start.md"), "# Start\n")
        write(
            os.path.join(base, ".config", "mdpreview", "mounts.json"),
            json.dumps({"mounts": {"reviews": reviews, "wiki": {"label": "Wiki", "path": "~/wiki"}}}),
        )
        cls.env = mock.patch.dict(os.environ, {"HOME": base})
        cls.env.start()
        os.environ.pop("MDPREVIEW_CONFIG", None)
        os.environ.pop("MDPREVIEW_PORT", None)
        write(os.path.join(cls.notes, "doc.md"), DOC.format(notes=cls.notes, reviews=reviews, plans=cls.plans))
        write(os.path.join(cls.notes, "sub", "other.md"), "# Other\n")
        write(os.path.join(cls.notes, "page.html"), "<script>window.pwned = 5</script>\n")
        write(os.path.join(cls.notes, ".hidden.md"), "hidden\n")
        write(os.path.join(cls.notes, ".git", "config"), "hidden\n")
        write(os.path.join(reviews, "report.md"), "# Report\n")
        write(os.path.join(base, "outside", "secret.md"), "secret\n")
        os.symlink(os.path.join(base, "outside", "secret.md"), os.path.join(cls.notes, "escape.md"))
        os.symlink(os.path.join(base, "outside"), os.path.join(cls.notes, "escape"))
        cls.server = serve.create(
            *serve.options(
                ["--port", "0", "--mount", "project=" + os.path.join(base, "repo"), "--mount", "plans:Plans <b>=" + cls.plans]
            )
        )
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.env.stop()
        cls.tmp.cleanup()

    def get(self, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.request("GET", path, headers=headers or {})
        res = conn.getresponse()
        body = res.read().decode()
        conn.close()
        return res, body

    def scripted(self, path):
        res, body = self.get(path)
        self.assertEqual(res.status, 200)
        policy = res.getheader("Content-Security-Policy")
        nonce = re.search(r"script-src 'nonce-([\w-]+)';", policy).group(1)
        scripts = re.findall(r"<script[^>]*>", body)
        self.assertEqual(len(scripts), 4)
        for tag in scripts:
            self.assertIn('nonce="{}"'.format(nonce), tag)
        return body

    def stamp(self, path, previous=None):
        deadline = time.monotonic() + 5
        while True:
            res, body = self.get(path)
            self.assertEqual(res.status, 200)
            mark = re.fullmatch(r'window\.__mdvStamp = "([\w-]+)";\n', body).group(1)
            if mark != previous or time.monotonic() > deadline:
                self.assertNotEqual(mark, previous, path)
                return mark
            time.sleep(0.05)

    def rows(self, body, heading):
        section = body.split(">{}</h2>".format(heading))[1].split("<h2")[0]
        return [
            [" ".join(html.unescape(re.sub(r"<[^>]+>", "", cell)).split()) for cell in re.findall(r"(?s)<td[^>]*>(.*?)</td>", row)]
            for row in re.findall(r"(?s)<tr[^>]*>(.*?)</tr>", section.partition("<tbody>")[2])
        ]

    def test_renders_markdown_without_active_content(self):
        body = self.scripted("/notes/doc.md")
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
        self.assertIn('href="/plans/followup.md"', body)

    def test_reads_mounts_from_the_config_file_and_flags(self):
        mounts = self.server.mounts
        self.assertEqual(list(mounts), ["notes", "reviews", "wiki", "project", "plans"])
        self.assertEqual(mounts["notes"], ("Notes", self.notes))
        self.assertEqual(mounts["reviews"], ("reviews", os.path.join(os.path.dirname(self.notes), "reviews")))
        self.assertEqual(mounts["wiki"], ("Wiki", os.path.join(os.path.dirname(self.notes), "wiki")))
        self.assertEqual(mounts["plans"], ("Plans <b>", self.plans))
        self.assertEqual(self.get("/plans/followup.md")[0].status, 200)
        self.assertEqual(self.get("/wiki/")[0].status, 404)
        other = os.path.join(os.path.dirname(self.notes), "other.json")
        write(other, json.dumps({"port": 9001, "mounts": {"wiki": "/srv/wiki"}}))
        port, mounts = serve.options(["--config", other, "--mount", "wiki=/srv/other"])
        self.assertEqual((port, mounts["wiki"], "plans" in mounts), (9001, ("wiki", "/srv/other"), False))
        with mock.patch.dict(os.environ, {"MDPREVIEW_CONFIG": other, "MDPREVIEW_PORT": "9002"}):
            self.assertEqual(serve.options([])[0], 9002)
            self.assertEqual(serve.options(["--port", "9003"]), (9003, dict(mounts, wiki=("wiki", "/srv/wiki"))))
        write(other, json.dumps({"mounts": {".git": "/srv/wiki"}}))
        for args in (
            ["--config", other],
            ["--config", other + ".missing"],
            ["--mount", "-=/srv/wiki"],
            ["--mount", ".local=/srv/wiki"],
            ["--mount", "a/b=/srv/wiki"],
            ["--mount", "wiki"],
        ):
            with self.assertRaises(SystemExit, msg=args), contextlib.redirect_stderr(io.StringIO()):
                serve.options(args)

    def test_home_lists_pending_threads_and_recent_files(self):
        body = self.scripted("/")
        self.assertIn("<title>Markdown server</title>", body)
        pending = {row[0]: row[1:3] for row in self.rows(body, "Pending review notes")}
        self.assertEqual(pending["plans/followup.md"], ["1", "5"])
        self.assertEqual(pending["plans/open <img src=x onerror=alert(1)>.md"], ["1", "1"])
        self.assertNotIn("plans/answered.md", pending)
        self.assertNotIn("plans/bom.md", pending)
        self.assertEqual(pending["plans/examples.md"], ["1", "1"])
        self.assertNotIn("notes/doc.md", pending)
        recent = [row[0] for row in self.rows(body, "Recently updated")]
        self.assertEqual(
            recent[:3], ["plans/followup.md", "plans/open <img src=x onerror=alert(1)>.md", "plans/answered.md"]
        )
        self.assertIn("notes/sub/other.md", recent)
        self.assertIn('href="./plans/open%20%3Cimg%20src%3Dx%20onerror%3Dalert%281%29%3E.md"', body)
        self.assertEqual(
            re.findall(r'<li><a href="([^"]*)"', body.split(">Mounts</h2>")[1]),
            ["./notes/", "./reviews/", "./project/", "./plans/"],
        )
        main = body.split("<main>")[1].split("</main>")[0]
        for text in ("<img", "<b>", "hidden", "secret", "escape", "wiki"):
            self.assertNotIn(text, main)
        self.assertIn("Plans &lt;b&gt;", main)
        folder = self.scripted("/plans/")
        self.assertIn("<title>Plans &lt;b&gt;</title>", folder)
        for text in ("<img", "<b>", "hidden", "secret"):
            self.assertNotIn(text, folder.split("<main>")[1].split("</main>")[0])

    def test_home_and_directory_stamps_follow_changes_without_rendering(self):
        path = os.path.join(self.plans, "live", "topic.md")
        with mock.patch.object(serve.subprocess, "run", side_effect=AssertionError) as run:
            home = self.stamp("/-/stamp/")
            folder = self.stamp("/-/stamp/plans/live")
            write(path, "# Topic\n")
            home = self.stamp("/-/stamp/", home)
            folder = self.stamp("/-/stamp/plans/live", folder)
            write(path, "# Topic\n\nText.\n\n<!-- PV: why? -->\n")
            home = self.stamp("/-/stamp/", home)
            folder = self.stamp("/-/stamp/plans/live", folder)
            self.assertFalse(run.called)
        body = self.get("/")[1]
        self.assertIn('var current = "{}";'.format(home), body)
        self.assertIn('s.src = "/-/stamp/?t="', body)
        self.assertIn(["plans/live/topic.md", "1", "1"], [row[:3] for row in self.rows(body, "Pending review notes")])
        body = self.get("/plans/live/")[1]
        self.assertIn('var current = "{}";'.format(folder), body)
        self.assertIn('s.src = "/-/stamp/plans/live?t="', body)
        write(path, "# Topic\n\nText.\n\n<!-- PV: why?\n> FABLE: Because.\n-->\n")
        self.stamp("/-/stamp/", home)
        self.assertNotIn("plans/live/topic.md", [row[0] for row in self.rows(self.get("/")[1], "Pending review notes")])

    def test_directory_pages_list_every_entry_while_stamp_polls_stay_bounded(self):
        names = ["a.md", "b.md", "c.md", "d.md", "e.md"]
        for name in names:
            write(os.path.join(self.plans, "many", name), "# Entry\n")
        read = []

        class Counted:
            def __init__(self, found):
                self.found = found

            def __enter__(self):
                self.found.__enter__()
                return self

            def __exit__(self, *failure):
                return self.found.__exit__(*failure)

            def __iter__(self):
                return self

            def __next__(self):
                entry = next(self.found)
                read.append(entry.name)
                return entry

        scandir = os.scandir
        with mock.patch.multiple(serve, ENTRIES=3, REFRESH=0, LOAD=0):
            body = self.get("/plans/many/")[1]
            with mock.patch.object(serve.os, "scandir", lambda fd: Counted(scandir(fd))):
                mark = self.stamp("/-/stamp/plans/many")
        self.assertEqual(re.findall(r'<li><a href="\./([^"]*)"', body), names)
        self.assertEqual(len(read), 3)
        self.assertIn('var current = "{}";'.format(mark), body)

    def test_note_scan_memory_stays_near_the_input_size(self):
        text = b"text\n" + b" " * 100000 + b"<!-- PV: why?\n" + b"> FABLE: because\n" * 5000 + b"-->\n"
        tracemalloc.start()
        try:
            counts = serve.review(text)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual(counts, (0, 5001))
        self.assertLess(peak, 4 * len(text))

    def test_rejects_requests_outside_the_mounts(self):
        cross = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"}
        for path in ("/notes/doc.md", "/", "/-/stamp/", "/-/stamp/plans/live"):
            self.assertEqual(self.get(path, {"Host": "example.com"})[0].status, 403, path)
        for path in ("/-/stamp/notes/doc.md", "/-/stamp/", "/-/stamp/plans/live"):
            self.assertEqual(self.get(path, cross)[0].status, 403, path)
        for path in (
            "/plans/.hidden.md",
            "/project/.local/plans/followup.md",
            "/plans/.secret/inside.md",
            "/-/stamp/plans/.secret",
            "/-/stamp/notes/escape",
            "/-/stamp/outside",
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
