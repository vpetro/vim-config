# pandoc/ markdown preview: notes for agents

Read `README.md` first for what the preview does. This file has the reasons
behind the design, the constraints that must survive an edit, the approaches
that were tried and failed, and the commands that verify a change. The code
files have no comments by Petro's rule, so the rationale lives here. Keep this
file current when you change a rule it describes.

## Pipeline

1. `init.lua`, the `mdpreview` block. `:MarkdownPreview` / `<leader>mp` calls
   `mdpreview.open`. When the file is inside a server mount and the local
   server answers for it, `open` opens the server URL and stops; see
   "Neovim opens the server URL". Otherwise it calls
   `render(bufnr, vim.ui.open)`. `render` calls the shared `pandoc()` helper,
   which pipes the buffer lines to pandoc on stdin and passes:
   `--from pandoc/reader.lua --to html5 --standalone
   --template pandoc/preview.html
   --lua-filter pandoc/pv.lua --metadata pagetitle=<file name>
   --metadata srcdir=<file dir>
   --variable mermaid=file://<abs path to mermaid.min.js>
   --output ~/.cache/nvim/mdpreview/<name>-<sha256(path)[1..8]>.html`, plus
   the caller's variables: `render` adds `stamp=<time>-<counter>` and
   `stampfile=file://<abs path>`. `reader.lua` is a pandoc custom reader:
   it re-indents the lines of a multi-line comment that opens inside a list
   item, so the comment stays in the item, and then calls
   `pandoc.read(text, "gfm")`. Both callers use this reader. After a
   successful editor render, `render` writes `<same>.stamp.js` containing
   `window.__mdvStamp = "<stamp>";`, after the HTML exists. This path also
   registers a buffer-local `BufWritePost` autocmd that calls `render(bufnr)`
   with no opener.
   `:MarkdownPdf [path]` calls `mdpreview.pdf`, which renders the same way to
   `<same>.print.html` with `theme=light` and no stamp variables (so no
   poller), then runs the first Chrome-based browser found in `/Applications`
   with `--headless=new --disable-gpu --no-pdf-header-footer
   --generate-pdf-document-outline --virtual-time-budget=6000
   --print-to-pdf=<pdf> file://<print html>`,
   and opens the PDF with `vim.ui.open`. The default output is
   `~/Downloads/<name>.pdf`.
2. `pv.lua` builds contents and separates the title in a final document pass.
   Before that it runs three filter passes, in order: `Meta` (captures `srcdir`),
   the element pass (`RawBlock`, `RawInline`, `CodeBlock`, `Image`, `Link`),
   then `Blocks` (`annotate`). The split is required: `annotate` must see the
   `Div.pv` elements the element pass produced. Both passes traverse
   `topdown`. For the element pass that is what makes participant colors
   follow document order and lets links and images inside a note body get
   the same treatment as the rest of the page (the returned `Div` is
   traversed). For the `Blocks` pass it is what allows `skip_note` to return
   `false` for a `Div.pv`, so `annotate` never runs inside a note, where a
   reply `Div` after a paragraph would otherwise be wrapped as a note on that
   paragraph.
3. `preview.html` is a pandoc template. `$pagetitle$` and `$body$` come from
   pandoc; `$mermaid$`, `$stamp$`, `$stampfile$`, and `$nonce$` come from
   `--variable` and are inserted raw. `$mermaid$` and `$stampfile$` are
   complete URLs: `file://` URLs from Neovim, HTTP paths from the server.
   `--metadata` values are HTML-escaped and YAML-parsed; `--variable` values
   are neither. Keep paths in variables and titles in metadata.
4. In the browser: an inline `<head>` script sets `data-theme` before paint;
   the main script wires the toolbar, adds the reply toggles to threads,
   renders Mermaid, and navigates notes; the poller script reloads the page
   when the stamp changes.
5. Two markdown mappings in `init.lua` write notes: `<leader>c`
   (`md_insert_pv_comment`) opens a root note under the cursor line, adding
   the list marker's width to the indent when the line starts a list item so
   the note stays inside the item; `<leader>r` (`md_insert_pv_reply`) finds
   the enclosing comment by scanning up for `<!--` (a `-->` above the cursor
   means there is none), takes the depth of the nearest tag line at or above
   the cursor, splits `-->` onto its own line if it shares a line with text,
   and inserts `> PV: ` with depth + 1 markers before the first later tag
   line of depth <= that depth, or before `-->`. On the `-->` line the depth
   is 0, so the reply answers the root. Outside a comment it falls through
   to `md_insert_pv_comment`.

## Constraints that must survive an edit

### Offline, always

Petro writes without network access. No CDN, no web fonts, no fetches at render
or view time. Mermaid is vendored (`mermaid.min.js`, 3.4 MB, from the `mermaid`
npm package, `dist/mermaid.min.js`). Icons are inlined data URIs. Fonts are
system-installed with fallbacks. A change that adds a network dependency is
wrong even if it works on the first try.

Vendoring lives in the repo, not in a setup step. The plugin this replaced broke
because its build output sat outside git and vanished on a fresh clone. Anything
the template needs must arrive with `git clone`.

### The reload protocol

A `file://` page cannot `fetch()` a local file (Chrome blocks it), but it can
load a local `<script src="file://...">`. The page therefore polls by appending
a script tag for `<name>.stamp.js?t=<now>` once a second and calls
`location.reload()` when `window.__mdvStamp` differs from the stamp baked into
the page. Verified in headless Chrome. Write the stamp file only after the HTML
is complete; the reverse order can reload a stale page. The stamp is
`os.time() .. "-" .. renders`; do not use `vim.uv.hrtime()`, which `tostring`
formats in scientific notation.

The server uses the same poller with an HTTP stamp URL. See the next
section.

### The local server

`serve.py` renders files on disk through the shared reader, filter and
template. It serves `~/notes` at `/notes/` and
`~/.local/state/pi-pr-review` at `/reviews/`, plus the mounts added in
local configuration. It runs Pandoc per request without a cache. Keep it
local and read-only. Network exposure and editing require a separate
request.

The caller selects HTTP rendering with `--variable mounts=<json>`.
The JSON lists URL prefixes and their filesystem roots. The filter reads
this value from `PANDOC_WRITER_OPTIONS.variables`, not document metadata.
Frontmatter must not select a rendering mode. The `Meta` pass reads
`srcdir` for the editor path.

In HTTP mode, relative links and images stay relative to the document URL.
Absolute local paths and `file://` URLs within a configured root become
HTTP paths. Other local links are not made accessible. The caller includes
the configured and resolved root paths and their `~/` forms.

The server provides Mermaid at `/-/mermaid.min.js` and reload stamps at
`/-/stamp/<mount>/<path>`. The stamp combines modification time in
nanoseconds and file size. Read it before the contents: an edit during
rendering should trigger another reload, not leave stale HTML in the tab.
The home page and directory pages use the same poller with their own
stamps; see "Home page, directory pages and their stamps".

Treat document content as untrusted, including review reports that quote
pull requests. Preserve these boundaries:

- Bind only to `127.0.0.1`. Accept only the expected localhost Host values.
  The Host check prevents DNS rebinding. Reject cross-site subresource
  requests using Fetch Metadata, and retain the same-origin resource
  policy and frame restrictions. External links may open documents as
  top-level navigations.
- Decode and validate path segments before access. Reject hidden names,
  traversal, embedded separators and NUL. Resolve symlinks only to derive
  a candidate path inside the mount. Then open each component relative to
  the mount directory descriptor with `O_NOFOLLOW`. Use descriptors for
  listing, type checks, stamps and reads. A pathname validation followed
  by a separate pathname open permits a symlink-swap race.
- Apply the same access checks to directory entries. Serve only regular
  files and directories. Use nonblocking opens so a FIFO cannot stall a
  request. Symlinks whose resolved targets remain inside the root work;
  escapes and hidden targets do not. This is not a sandbox for a hostile
  process with write access to the roots: hard links and moves of already
  opened directories are outside this protection.
- In HTTP mode, render raw HTML blocks as code and inline tags as text.
  Keep the existing treatment of review notes, ordinary comments and
  line breaks. Apply the rule inside review-note bodies too. This avoids
  maintaining an HTML sanitizer. Renderer-generated Mermaid markup must
  continue to work.
- Retain only displayed document metadata: `pagetitle`, `title`, `id`,
  `status` and `date`. Template variables enter scripts without HTML
  escaping, so document metadata must not supply those variables. Supply
  renderer-owned values from the caller.
- Give each response a fresh script nonce. Apply it to the template's
  scripts and the poller's script element. Keep scripts nonce-only and
  omit `strict-dynamic`: Mermaid creates DOM from document content, and
  the policy should not extend script permission to that content.
  Inline styles are needed for the template and Mermaid. Permit local
  and data images, but no remote images. Deny base URLs, forms and frames.
- Serve other files as plain text or a recognized image type. Retain
  `nosniff` and the sandbox policy so opening HTML or SVG directly cannot
  execute scripts in the viewer's origin.

#### Mounts

A mount is a URL name, a label and a directory. This repository is public.
The two built-in mounts are the only paths it names; work and project paths
belong in the local mounts file or on the command line, never in code,
tests or docs.

The mount table is built from three sources. A later source replaces an
earlier mount with the same name:

1. `MOUNTS` in `serve.py`.
2. The mounts file: `--config <path>`, else `MDPREVIEW_CONFIG`, else
   `~/.config/mdpreview/mounts.json`. A missing default file is ignored.
   A missing file named by the flag or the variable, unreadable JSON, a
   wrong shape, or an invalid entry stops startup with a message. A
   skipped entry would look the same as a missing directory, so the
   server fails instead.
3. `--mount name=path` or `--mount name:label=path`, repeatable.

The file is a JSON object. A mount value is a path, or an object with
`path` and an optional `label`. The label defaults to the name.

```json
{
  "port": 8765,
  "mounts": {
    "plans": "~/code/project/.local/plans",
    "wiki": { "label": "Project wiki", "path": "~/code/project-wiki" }
  }
}
```

The port is `--port`, else `MDPREVIEW_PORT`, else `port` in the file, else
8765.

A mount name follows the path-segment rule (`plain()`) and cannot be `-`,
the prefix of the server's own URLs (`/-/stamp/`, `/-/mermaid.min.js`).
Paths in the file must be absolute or start with `~`. A relative `--mount`
path resolves against the working directory.

The hidden-name rule applies to segments below the mount root, not to the
root's own path. `~/project/.local/plans` is a valid root; a `.drafts`
directory inside it is not served. `locate()` opens the resolved root by
path and applies `plain()` only to the parts relative to it.

A mount whose directory does not exist does not stop the server. Its URLs
return 404 and the home page omits it until the directory appears.

`links()` builds the `mounts` variable from the same table, so absolute
local links resolve across every configured mount. When one mount root is
inside another (`project` and `project/.local/plans`), `mounted()` in
`pv.lua` uses the longest root that contains the path, whatever the order
of the table. The first match would send a link to a plan through
`/project/.local/plans/...`, which the hidden-name rule rejects. A link
that only the outer mount contains still gets the outer URL, and the
server still returns 404 for a hidden segment in it. `init.lua` has its
own copy of the built-in list (`defaults`); change both together.

#### Home page, directory pages and their stamps

`/` lists the documents with pending review threads, the 30 most recently
modified Markdown files, and the mounts whose directories exist. `Index`
produces all three from one scan shared by every request.

The scan walks each mount by descriptor: `scandir` on the open directory,
children opened relative to it with `O_NOFOLLOW`. It skips hidden names
and every symlink. A symlink that stays inside the mount points at a file
the walk reaches by its real path, so the lists lose nothing; skipping
symlinks removes cycles and a `realpath` call per entry. Directory pages
still list in-mount symlinks through `locate()`.

Bounds:

- The walk reads at most 20,000 directory entries per mount, to a depth
  of 24. The limit is applied while reading a directory, not after: the
  walk takes the entries `scandir` returns until the budget is spent and
  sorts only those. A directory larger than the remaining budget is
  truncated in directory order, which does not change while the
  directory is unchanged, so the subset and the stamp stay the same
  between polls. Subdirectories are not opened once the budget is spent.
- A directory page lists every eligible entry, whatever the size of the
  directory. It is read once per page load, as before the stamps
  existed. Only the stamp poll is bounded: `/-/stamp/<mount>/<dir>`
  reads the first 20,000 entries `scandir` returns and hashes the
  eligible ones among them. The page computes the same hash from the
  first 20,000 entries of its own full read, so the two agree while the
  directory is unchanged. A change to an entry beyond the first 20,000
  does not reload the tab. Do not cap the page to make the two agree: a
  capped page drops files with no sign that it did.
- Note counts are cached per file by modification time and size. Only
  changed files are read again. Files over 4 MB are listed but not
  parsed.
- `Cache` holds a scan result for at least 0.5 seconds and for 20 times
  the duration of the scan that produced it. The index has one entry;
  directory stamps have one per directory, keyed by mount, device and
  inode, and the table is emptied when it reaches 64 directories.
  Polling therefore costs at most about 5% of one core per polled page
  for any tree size. A stamp request that finds a fresh entry does no
  directory reads beyond `locate()`.
- Measured on the development Mac: a warm index scan of 5,000 files took
  25 ms and the first scan, which reads every file, 0.8 s. The stamp of
  a directory with 60,000 files took 50 ms to compute and 4 ms from the
  cache.

Stamps:

- `/-/stamp/` is a hash of what the home page shows: the mounts, the
  pending rows and the recent rows. A change that does not alter the
  page does not reload it.
- `/-/stamp/<mount>/<dir>` is a hash of the directory's entries with
  each listed file's modification time and size, over the bounded read
  described above.
- `/-/stamp/<mount>/<file>` has the same body as before. Its response
  also has an `X-Mdpreview-File: <device>-<inode>` header, taken from the
  descriptor the server opened. Neovim uses it; see "Neovim opens the
  server URL". Do not put a filesystem path in any response.

A stamp request never runs Pandoc. The home page and `/-/stamp/` read the
same cached scan, so the page embeds the stamp of the data it shows; a
home page opened within the hold time of an earlier scan can show that
scan, and the next poll reloads it. A directory page reads the directory
itself and stores the stamp it embeds in the cache, so the next polls
return the same value.

The home and directory pages are HTML built in Python and parsed by
pandoc's `html` reader. Escape text with `html.escape` and URLs with
`quote`. Keep the links relative (`./<mount>/...`): the filter rewrites
absolute local paths that fall inside a mount root (`mounted()`), and a
relative link cannot match. Names reach `quote` as bytes (`os.fsencode`)
so a name that is not valid UTF-8 cannot raise during a scan. The stamp
values are hex digests because the template inserts them into a script
unescaped.

#### Pending review detection

The index does not run Pandoc, so `review()` in `serve.py` repeats the
note rules of `pv.lua` on the raw bytes. Keep the two in step: the tag
pattern, the eight-letter limit, the `markers` denylist and the `>` depth
markers (see "Review note rules").

Documents that describe the convention quote notes in code, and a quoted
note must not be counted. `scan()` therefore follows the same two steps
as the renderer:

1. The first part of its line loop is a port of `indent_comments` in
   `reader.lua`. The padding that function adds can move a line into a
   paragraph or a list item, so the scan has to apply it. Change the two
   together. The port does not build the padded lines: it records where
   the padded range ends and how many columns the padding adds, and adds
   that to the column of each line in the range. It measures indentation
   in columns, with tabs at stops of four, where `reader.lua` counts
   characters: Pandoc replaces tabs with spaces and removes carriage
   returns before a reader sees the text.
2. The rest of the loop follows the block structure that decides where
   CommonMark sees a comment: block quotes, list items and their content
   columns, fenced and indented code blocks, HTML blocks, thematic breaks
   and setext underlines, headings, and paragraphs with lazy continuation
   lines. A comment that starts a line is a block comment and runs to the
   first later line with `-->`, or to the end of its container. Paragraph
   and heading text is scanned as a whole, so a code span can cross
   lines; backslash escapes are honored.

The scanner was checked against Pandoc's output, not against the
specification. Two results of that check are easy to undo by accident.
Pandoc looks for the closing `-->` of a block comment only after the
opening `<!--`, so `<!-->` opens a comment that continues on the
following lines. `parse_thread` in `pv.lua` rejects a block comment that
has text after `-->` on its last line.

Known differences, all of which count a comment that Pandoc does not
render as a note: a comment inside `$...$` math, inside a footnote that
nothing references, or inside the attributes of an inline HTML tag. A
comment in YAML frontmatter is never counted.

To check a change, generate documents that nest these constructs at
random, count the notes in Pandoc's output (`--to json` with `reader.lua`
and `pv.lua`; a note is a `Div` or `Span` with class `pv`), and compare
with `review()`. The version committed with the scanner agreed with
Pandoc 3.14 on 5,000 generated documents and on `sample.md`,
`README.md` and this file. The generator is not in the repository.

The scanner is linear in the file size, in time and in memory. A regular
expression with lazy matching was rejected: document content is
untrusted, the scan holds the index lock, and a crafted file could hold
it for minutes. List and quote nesting are capped at 32 levels for the
same reason.

Memory stays within a small multiple of the 4 MB input limit. The scan
reads one line at a time from the file's bytes and never holds a list of
lines. A paragraph is collected in one buffer. A thread is three values
(message count, last tag, whether the first line had a tag), updated as
its lines pass, not a list of its lines. The positions of backtick runs
in a paragraph are held in arrays of machine integers. Padding is a
column number, as described above: copying an indentation of n bytes onto
m lines would cost n times m, which a file within the limit can make
many gigabytes. Crafted 4 MB inputs peaked at about 17 MB, four times
the input, and took at most 2.2 s on the development Mac.

A comment is a thread when its first non-blank line has a tag. Every later
tag line is a message, whatever its depth. The thread is pending when its
last message is tagged `PV`: an unanswered root, or a `PV` reply after
someone else's. The `Notes` column is the number of messages, the same
count the document toolbar shows.

The rule reads a thread as flat. In a thread with two branches, a `PV`
reply inside the first branch stops being pending once anyone posts in
the second. The tree rule (pending when a `PV` message has no replies) was
rejected because a flat thread, where everyone uses one `>`, would stay
pending after it was answered.

#### Neovim opens the server URL

`mdpreview.open` resolves the buffer's file with `fs_realpath` and picks
the mount with the longest root that contains it without a hidden segment
below that root. The mount table is `defaults` plus the mounts file
(`MDPREVIEW_CONFIG` or the default path). The port is `MDPREVIEW_PORT`,
else `port` in the file, else 8765. Neovim cannot see flags passed to
`serve.py`; a mount that should route from the editor has to be in the
file.

It then requests `/-/stamp/<mount>/<path>` from `127.0.0.1:<port>` on a
`vim.uv` TCP handle with a 500 ms limit. It opens
`http://127.0.0.1:<port>/<mount>/<path>` only when the response is a 200
and its `X-Mdpreview-File` header equals the device and inode of the
buffer's file (`fs_stat` on the resolved path). The header shows that the
listener is this server and that the URL is this file.

Weaker checks were tried and rejected. A bare connect opens a 404 page
when another program has the port or the server started before the mount
was added. A 200 alone opens the wrong document when the mounts file was
edited after the server started and the same file name exists under the
old root. The modification time and size in the stamp body would also
match a copy of the file. Sending the path to the server for comparison
would give it to whatever program has the port.

A server-backed preview registers no `BufWritePost` autocmd, because the
server reloads the tab when the file changes. It also clears the autocmd
of an earlier static preview of the same buffer. The server shows the
file on disk, so a modified buffer gets a notification that the tab shows
the saved file.

Everything else keeps the `file://` preview and its `BufWritePost` render:
unnamed and special buffers, files not named `.md` or `.markdown`, files
that do not exist on disk, files outside every mount, hidden segments
below the mount root, and a request that fails or names another file.
`:MarkdownPdf` never uses the server.

#### Running under launchd

`local.mdpreview.plist` is an example LaunchAgent. It contains no user
paths: `/bin/sh` expands `$HOME`, runs `~/.config/nvim/pandoc/serve.py`
and appends its output to `~/Library/Logs/mdpreview.log`. launchd does not
read the shell profile, so the plist sets `PATH` for `python3` and
`pandoc`; change it if they are installed elsewhere. `KeepAlive` restarts
the server when it exits, so a configuration error repeats in the log
about every ten seconds until the file is fixed.

```sh
cp ~/.config/nvim/pandoc/local.mdpreview.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.mdpreview.plist
launchctl kickstart -k gui/$(id -u)/local.mdpreview
launchctl bootout gui/$(id -u)/local.mdpreview
```

The first two commands install and start it, the third restarts it, and
the last stops and unloads it. The server reads the mounts file only at
startup; restart it after editing the file. Installing the agent changes
the user's machine. Do not do it as part of an edit to this directory.

### Viewport-responsive screen width

On screen, prose uses about 90% of 900px and 1080px portrait windows, with a
1152px upper limit. `--measure: 1152px` caps `main`'s content width;
`--gutter: clamp(1rem, 5vw, 3rem)` sets its side padding. The type still
scales with the viewport
(`html { font-size: clamp(1rem, 0.75rem + 0.45vw, 1.375rem) }`).

At 1200px and wider, the fixed 16rem contents panel occupies the left side;
the prose is centered in the remaining space. Below that width, a fixed
button opens the contents without changing the prose geometry. Mermaid
bleed must stop before the panel.

Keep these layout variables inside `@media screen`. Print defines its own
5.9in measure and zero gutter. Do not restore a fixed character-count cap on
screen: Petro wants wider prose in portrait windows.

The `ch` unit is the width of the digit zero, which is wider than the average
letter in Centra No2 and SF Pro. Inspect computed content widths and font
sizes with the installed fonts when changing the layout; do not infer
character counts from `ch`. Recheck print separately.

### The layout model

`main` is a centered `flow-root` block with `max-width: var(--measure)`.
Everything renders in that column. `pre.mermaid` is the one exception: at
the top level, or inside an `.annotated` wrapper, it gets a symmetric
negative `margin-inline` (`--bleed`) capped at 40% of the measure per side
and at the viewport edge. Code blocks and tables stay in the column and
scroll.

Review notes render under the block they follow. `annotate` wraps
`[block, .notes]` in a `Div.annotated`; the wrapper zeroes the block's
bottom margin so the notes sit close under it and then supplies the
paragraph spacing itself. Inside `li` the wrapper has no bottom margin
because list items space themselves.

Until 2026-09-03 notes floated in a right-hand margin column, with the
wrapper in `[.notes, block]` order and wide content breaking out into the
margin when no note was beside it. That was dropped when notes became
threads: a reply is a paragraph or more, and a column of `clamp(16rem, 22vw,
24rem)` cannot hold a thread. Petro asked for threads under the text. If a
margin ever comes back, the failure modes that shaped the old version were:
a CSS grid leaves gaps in the prose under short paragraphs with long notes;
a float reaching the margin through a negative right margin is ignored by
Chrome's float avoidance, so wide blocks overlap it; a margin made of `main`
padding puts the float outside the containing block of the breakout
elements, with the same overlap. The margin has to be inside `main`'s
content box and the breakout elements need `width: auto`.

### Review note rules

A comment is a note when its first non-blank line, after `unquote`, matches
`^%s*(%u+):%s?(.*)$` with a tag of one to eight uppercase letters that is
not in the `markers` denylist (`TODO`, `NOTE`, `FIXME`, `HACK`, `XXX`,
`BUG`, `TBD`, `WIP`, `NB`, `PS`). The old rule was one to three letters,
which excluded the markers by length; it also excluded `FABLE`, which is how
the agent's replies went missing from the preview. The denylist is the
replacement for the length rule. The `RawBlock` text from the `gfm` reader
ends with a newline, which is why the outer pattern allows trailing
whitespace.

`parse_thread` turns one comment into a tree. `unquote` strips leading
`>` markers from a line (whitespace between them allowed) and one space
after the last one, returning the count as the line's depth. A line whose
unquoted text matches the tag pattern starts a reply at that depth,
attached through a stack: pop while the top's depth is greater than or
equal to the new depth, then attach to the top. The root is depth 0 and is
never popped, so an unmarked tag line attaches to the root, and a reply
that skips a level attaches to the nearest shallower node. Lines without a
tag are continuation lines of the most recent node, markers stripped
whatever their count. `body_of` then removes the common leading whitespace
of a node's continuation lines, so a nested markdown list inside a reply
keeps its relative indentation. The body is parsed with
`pandoc.read(body, "gfm")`.

Markers replaced indentation on 2026-09-03, after one round of use. Petro
found counting spaces to reply at depth impractical, and indentation was
fragile: a formatter or a stray re-indent changes the tree, and four
leading spaces are a code block to markdown. `>` was chosen over other
glyphs because everyone reads nested `>` as a thread, nvim already treats
`>` as a markdown comment leader (`comments=...,n:>`, so `gq` keeps the
markers when re-wrapping), and a flat Google Docs style thread falls out
by everyone using one `>`. Two accepted costs: a blockquote inside a note
body is impossible, and the count runs opposite to mail, where more `>`
means older text.

A continuation line that begins with an all-caps word and a colon (`URL:`)
will be read as a reply. The denylist covers the common code markers; for
anything else, rewrap the line. This is accepted: the alternative, a
registry of known participants, would break the "anyone can reply" property.

Block notes become `Div.pv[data-tag][data-who]`, inline notes `Span.pv`, and
replies are nested `Div.pv` (or `Span.pv`) inside their parent's content,
after the body blocks. `data-who` is the participant's index in order of
first appearance in the document, modulo 4, assigned in `note_attrs` before
the replies are built so the root's author gets the first color. The CSS
maps index 1 to 3 onto the heading ramp (`--h2`, `--h4`, `--h1`) by
redefining `--note-accent` on the element; index 0 keeps the note gold.
Order of appearance was chosen over a per-tag color table so that any tag
works and the author who comments first (Petro, in practice) is always gold.

`annotate` wraps each non-note block followed by one or more notes into
`Div.annotated{ block, Div.notes{...} }`; a note with no preceding block is
left alone and renders as a standalone callout. Threads render as nested
callouts: the root has the note background and a 3px accent stripe; each
reply is indented with its own 2px stripe and no background of its own.
Note text is 0.88rem at line-height 1.5; the threads are long and this is
the smallest size that still reads as body text rather than a caption.

### Collapsed threads and hidden notes

Long threads can overwhelm the text they refer to. In an early render, a
35-line thread followed an 8-line paragraph, making the section mostly
commentary. The margin never had that problem because the text
stayed continuous. The answer is not a return to the margin (a thread does
not fit one) but control over what shows.

The main script finds every thread (a `div.pv` with no `.pv` ancestor and
at least one `.pv` descendant), inserts a `button.replies` before its first
reply, and toggles `collapsed` on the root; `div.pv.collapsed > div.pv` is
`display: none`, so the whole subtree folds with the root. The default is
collapsed. A thread that has been opened stays open across the reload on
save: `setOpen` records the set of open threads in `sessionStorage` under
`mdv-open:<pathname>`, keyed by tag plus the first 80 characters of the
root's own text (children and the button excluded), which survives edits
elsewhere in the document and re-collapses only when the root text itself
changes. `sessionStorage` rather than `localStorage` because this is a
viewing state for one tab, and it should reset when the tab closes;
`file://` pages get it in Chrome and Safari like any other origin. Note
navigation (`goTo`) opens the thread a reply sits in before scrolling to
it, and shows the notes if they are hidden.

`hide` adds `no-notes` to `body`: `.pv` and `.notes` become `display:
none`, and `.annotated` becomes `display: contents` so the wrapped block
returns to `main`'s flow with its own margins. The rule that zeroes a
block's bottom margin inside `.annotated` is scoped to `body:not(.no-notes)`
for the same reason. Hidden state is remembered the same way as open
threads (`mdv-notes-hidden:<pathname>`). The toolbar hides the counter,
the arrows, and the fold button while notes are hidden, leaving only
`show notes`. Keys: `e` for fold, `h` for hide, next to the existing `n`
and `p`.

### Mermaid

- `theme: "base"` with every `themeVariables` color read from the `--dg-*` and
  page CSS variables at render time (`diagramConfig()`), so diagrams follow the
  theme toggle. Mermaid accepts hex colors only. `color-mix()`, `rgb()`, and
  named colors break the theme silently. Keep the `--dg-*` values as 6-digit
  hex.
- Re-rendering works by restoring each `pre.mermaid` from `data-src` and
  clearing `data-processed`, then `mermaid.initialize` and `mermaid.run`. The
  source is stashed once at load.
- `withCurve()` prepends `%%{init: {"flowchart": {"curve": ...}}}%%` per
  diagram: `bumpX` for `LR`/`RL`, `bumpY` otherwise. Mermaid sets the curve
  at the diagram level. This directive selects the curve for each diagram's
  direction. Sources that begin with `---` (frontmatter) or `%%{` are left
  untouched. `basis` was
  rejected for its overshoot, `stepAfter` for the jogs dagre produces.
- `look: "neo"` was tried and rejected: it adds drop shadows to every node and
  cluster (glow in dark mode), which is decoration without information.
  Rounded corners come from CSS `rx`/`ry` on `.node rect.basic` and
  `.cluster rect` instead.
- Mermaid injects its own stylesheet scoped by the SVG's id, so page CSS that
  overrides it needs `!important`. That is why the edge label and cluster label
  rules use it. Edge labels are HTML (`.edgeLabel p` inside a `foreignObject`);
  their plate is `color-mix(in srgb, var(--bg) 88%, transparent)` with
  symmetric `padding` and negative `margin`, which also fixes the label box
  that was a few pixels narrower than its text.
- `fitDiagrams()` runs after `mermaid.run` resolves. If the SVG's natural width
  exceeds the box by more than 30% it sets `max-width: none` and the natural
  width, so the `pre` scrolls instead of shrinking the text below legibility.
- `pre.mermaid` sets `font-family: var(--sans)` and the config passes the same
  family, so label measurement and rendering agree.
- Known and accepted: edges are drawn after cluster titles, so an edge entering
  a subgraph from above crosses its title. The title plate keeps it legible.
  Nothing in CSS reorders SVG paint.

### Link icons

`pv.lua` maps the link host to a service name and sets `data-svc`. The table is
ordered; `docs.google.com` must precede `google.com`. Matching is exact host or
subdomain. `docs.google.com` and `atlassian.net` dispatch on path. The
template has one CSS rule per service that sets `--svc` to a data URI, and one
generic rule that draws it with `mask` and `background-color: currentColor` so
the icon takes the link color in both themes.

Icons are from Simple Icons (CC0). Slack, Yahoo, and LinkedIn are not in that
set (brand takedowns), so Slack is a hand-drawn rounded hash and Yahoo a
hand-drawn "Y!", both as plain SVG shapes; LinkedIn has no icon. Data URIs
percent-encode `<`, `>`, `#`, and spaces and use single quotes inside the SVG so
the CSS `url("...")` stays valid.

To add a service:

1. Add `{ "<domain>", "<name>" }` to `services` in `pv.lua`, above any broader
   domain it shares a suffix with.
2. Get the icon path (`npm pack simple-icons@latest`, then
   `package/icons/<slug>.svg`) and generate the rule:

```python
import re, pathlib
d = re.search(r'<path d="([^"]+)"', pathlib.Path("icons/<slug>.svg").read_text()).group(1)
body = f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'><path d='{d}'/></svg>"
enc = body.replace("<", "%3C").replace(">", "%3E").replace("#", "%23").replace(" ", "%20")
print(f'a[data-svc="<name>"] {{ --svc: url("data:image/svg+xml,{enc}"); }}')
```

3. Paste the rule next to the other `a[data-svc=...]` rules in `preview.html`
   and add a link to `sample.md`.

### Fonts

Body is `"Centra No2"`, a font Petro installed himself. macOS registers its
weights under legacy names (`Centra No2 Book`, `Centra No2 Medium`), but the
family name `Centra No2` resolves in Chrome with 400 mapping to Book, 500 to
Medium, and 700 to Bold (verified by measuring text widths per weight). Headings
and `strong` use 700. Fallbacks are Avenir Next, then `system-ui`. Do not
introduce a web font; see the offline rule.

### Print and PDF

The print stylesheet is the last block in the template so it wins ties.
Decisions in it:

- The dark palette lives inside `@media screen`, so print always gets the
  light palette without duplicating forty variables. The page background is
  forced to white in print; the off-white `--bg` printed as a visible box
  inside the page margins.
- Mermaid reads its colors from the CSS variables at render time and bakes
  them into the SVG, so CSS cannot recolor a diagram for print. The PDF path
  passes `--variable theme=light`, which the `<head>` script uses instead of
  storage or the OS setting, so the page renders light before Mermaid runs.
  The browser's print dialog on a dark tab prints dark diagrams; documented,
  not fixed. A `beforeprint` re-render was rejected because Mermaid renders
  asynchronously and Chrome takes the print snapshot before it finishes.
- Letter, 10pt, `--measure: 5.9in`, `line-height: 1.45`. The physical
  measure preserves the earlier column position while reducing type.
  Page numbers come from an `@bottom-center` margin box, which Chrome
  supports from 131. The font stack there is literal because margin boxes
  do not reliably see custom properties.
- `print-color-adjust: exact` on everything so note callouts, code panels,
  and zebra rows keep their backgrounds whatever the print setting.
- Threads are force-expanded (`div.pv.collapsed > div.pv { display: block }`)
  and the reply buttons hidden, because a collapsed thread on paper is
  useless. `body.no-notes` is left alone so hiding the notes is the way to
  print a clean document.
- Breaks: headings `break-after: avoid`; `pre`, tables, figures, diagrams
  `break-inside: avoid`; a block's notes `break-before: avoid`; and
  `div.pv > :first-child { break-before: avoid }`, which keeps a note's
  label (the `::before`) with its first lines. Without the last rule a label
  sat alone at the bottom of a page. The cost of these rules is occasional
  white space and an empty stretch of a thread's yellow box at a page
  bottom when a reply moves to the next page; accepted over split labels.
- `pre { white-space: pre-wrap }` in print because paper does not scroll;
  `pre.mermaid svg { max-width: 100% !important }` overrides the inline
  width `fitDiagrams()` sets for oversized diagrams.
- `--virtual-time-budget=6000` is what lets Mermaid finish before Chrome
  prints; without it the diagram area is empty. `--no-pdf-header-footer` is
  the current flag name (it replaced `--print-to-pdf-no-header`).
- The output path is built with `fnamemodify(path, ":p")`, never
  `expand()`: Petro's `wildignore` contains `*.pdf`, and `expand()` honors
  it, returning an empty string for any `.pdf` path. That produced
  `--print-to-pdf=/private/tmp/` on the first try.

### Contents and PDF bookmarks

The filter generates the contents from top-level document headings, normally
through h3, excluding the leading title and headings inside review notes,
lists and block quotes. Documents starting below h3 use their two shallowest
levels. Existing heading identifiers remain on the heading itself, including
annotated headings: an identifier on a `display: contents` wrapper has no
PDF destination. Note-body headings have no identifier to avoid collisions.
The filter reserves the metadata keys `contents` and `lead`.

The screen list marks the current section and keeps it visible. Its narrow
window control supports keyboard use, Escape, and outside clicks. Open state
uses session storage and survives the reload-on-save protocol.

In print, the same list follows the title. Chrome exposes paginated root
rectangles to the print media listener; the script uses those to assign final
page numbers. Reserve space for numbers before pagination. Adding numbers
must not change layout: Chrome can otherwise omit the last page. The script
drops numbers if geometry is unavailable or pagination does not settle.
Firefox and single-page documents therefore print links without numbers.
Do not estimate missing numbers or replace this fallback with guessed values.

The headless Chrome outline flag supplies PDF bookmarks at all heading
levels. The outline includes the title and headings inside lists and block
quotes, so it is broader than the printed contents. Browser print dialogs
do not write the outline. Inline note text and footnote marks in a heading
also appear in its bookmark title.

Three details prevent Chrome 157 outline defects:

- Print `main` clips vertical overflow. Without this, some headings at the
  start of a page produce doubled bookmark titles. Clipping headings
  themselves cuts link underlines and inline notes; do not use that instead.
- Print headings preserve whitespace. A script collapses source whitespace
  first and moves spaces after hard breaks before those breaks. Otherwise
  wrapped bookmark titles join words, or pandoc's source wrapping becomes
  visible line breaks. The script also runs on screen.
- The printed contents heading and note-body headings have `role="none"`.
  They must not become outline items or parents of document sections.
  This also removes the heading role from note headings for screen readers.

After changing pagination or upgrading Chrome, check the actual PDF outline,
link destinations, contents numbers, and final document text. Include wrapped
headings, headings at page starts, and a contents list longer than one page.
The local verification tools and installation results are under
`.local/plans/artifacts/mdpreview-toc/`; they are not part of a fresh clone.

### pandoc template gotchas

`$` is the template delimiter. A literal dollar sign must be written `$$`. The
CSS and JS in the template contain none, and the generated icon CSS is checked
for it. Search the output for `\$[a-z-]+\$` after a template edit to catch an
unresolved variable.

## Verifying a change

Render the fixture directly:

```sh
A=~/code/petro/vim-config/pandoc
pandoc --from "$A/reader.lua" --to html5 --standalone --template "$A/preview.html" --lua-filter "$A/pv.lua" --metadata pagetitle=sample.md --metadata "srcdir=$A" --variable "mermaid=file://$A/mermaid.min.js" --output /tmp/sample.html "$A/sample.md"
rg -n '\$[a-z-]+\$' /tmp/sample.html || echo "template variables resolved"
```

Screenshot it without a display:

```sh
CH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
"$CH" --headless=new --disable-gpu --hide-scrollbars --window-size=1728,2400 --virtual-time-budget=6000 --screenshot=/tmp/sample.png file:///tmp/sample.html
```

The page follows the OS theme when nothing is saved, so on a Mac in dark mode
both themes screenshot dark. To force light, edit a copy:
`sed 's/matches ? "dark" : "light"/matches ? "light" : "light"/'`. Use
`--dump-dom` instead of `--screenshot` to inspect the rendered DOM (Mermaid
output, computed widths via an injected script).

Run the real Neovim path with the opener stubbed:

```sh
nvim --headless -c 'lua vim.ui.open = function(p) _G.opened = p end' ~/code/petro/vim-config/pandoc/sample.md -c 'MarkdownPreview' -c 'lua vim.wait(5000, function() return _G.opened ~= nil end); print(_G.opened)' -c 'qa!'
```

After a layout change, check both themes at 900px and 1728px, the "Threads"
section of `sample.md` (three participants, depth two, a sibling reply, a
two-paragraph reply) both collapsed and expanded, the page with notes
hidden, the list-item thread under "Notes on other block types", an `LR`
and a `TB` flowchart, and the "Wide content" section, where notes sit under
a code block and under a bleeding diagram: the notes must stay in the text
column and the diagram must keep its bleed. Add new test cases to
`sample.md`, the shared fixture. Headless Chrome starts with empty
`sessionStorage`, so every thread is collapsed in the initial screenshot;
to see them open, inject a click on `.toolbar .fold` with `--dump-dom` or
temporarily set the default in `setOpen`.

Check the PDF path the same way, with the opener stubbed, then render the
pages to PNG with the JXA helper (PDFKit through the ObjC bridge; nothing to
install) and read them:

```sh
nvim --headless -c 'lua vim.ui.open = function(p) _G.opened = p end' "$A/sample.md" -c 'MarkdownPdf /tmp/sample.pdf' -c 'lua vim.wait(30000, function() return _G.opened ~= nil end)' -c 'qa!'
osascript -l JavaScript "$A/pdfpages.js" /tmp/sample.pdf /tmp/sample-page 1.6
```

The second argument is the output prefix (`/tmp/sample-page-1.png`, ...),
the third the scale (1.6 gives about 980px wide pages). Check: title block
when the source has frontmatter, page number on every page, the fixture's
thread expanded across a page break with no orphaned label, code wrapped, the
diagram rendered in light colors.

The reply mapping has a headless harness: extract `md_insert_pv_comment`
through `md_insert_pv_reply` from `init.lua` into a file, `luafile` it under
`nvim --headless --clean -u NONE` on a fixture, call the function on a line,
and write the buffer out. Cases that must hold: reply on a depth-1 tag line
lands after that note's existing replies with two markers; on a wrapped
continuation line, same as its tag line; on `-->`, one marker before `-->`;
on a single-line note, the note splits and `-->` moves down; inside a list
item, the base indent is the item's; below a single-line note or outside a
comment, a fresh root note.

After changing `serve.py`, or anything in `pv.lua`, `reader.lua`, or the
template that the server relies on, run its tests. They start the server on
a free port with temporary directories and cover rendering, the request
boundary, mount configuration, the home page, and changes on disk:

```sh
python3 ~/code/petro/vim-config/tests/serve_test.py
```

After changing the server routing in `init.lua`, run its headless check.
Run it from the checkout. It loads the `mdpreview` block from `init.lua`,
starts `serve.py` on a free port, and uses a temporary `HOME`, config and
cache:

```sh
nvim --clean --headless -l tests/mdpreview_test.lua
```

The tests cannot run a browser. After a change to the page policy, the
nonce, or the poller, also load a page with a diagram and a thread in
Chrome, check the console for policy violations, and edit the file to see
the tab reload. Do the same for `/` and a directory page: add a file and
see one reload, then no further reloads while nothing changes.

Check the parser directly when touching `parse_thread`:

```sh
pandoc --from gfm --to html5 --lua-filter "$A/pv.lua" "$A/sample.md" | rg -o 'class="pv"[^>]*' | sort | uniq -c
```

Every `.pv` must have a `data-tag`, and the counts per tag must match the
fixture.

## Things that look wrong but are not

- Mermaid edge-label boxes were a few pixels narrow before the plate CSS, and
  Mermaid renders them the same way with its own default fonts. Not caused by
  the page font.
- `rg -c 'data-svc="'` on a rendered page counts the 28 CSS rules as well as
  the links.
- Two screenshots of "light" and "dark" that are identical mean the OS theme
  won, not a broken toggle. See the sed above.
- Headless Chrome hides scrollbars, so a scrolling diagram box looks clipped in
  a screenshot.
- Headless Chrome prints two `task_policy_set ... invalid argument` lines and
  sometimes `CVDisplayLinkCreateWithCGDisplay failed` on macOS. Noise; the
  PDF is fine.

## Open decisions

- Position of a note within a paragraph is lost: the render attaches the
  thread to the whole block. The direction, if wanted, is anchoring: keep a
  mid-paragraph note where it is, render a highlight on the preceding
  sentence, and put the thread under the paragraph. That needs a pre-pass
  over the raw text before pandoc, because pandoc splits the paragraph at
  the comment before any filter runs.
- Follow Petro's global `AGENTS.md` and `voice.md` for link labels: name the
  target rather than repeating its URL.
- The mono stack is the system default. PragmataPro and JetBrains Mono are
  installed if a change is wanted.

## Editing rules

No comments in the Lua, CSS, or JS; put reasons here. ASCII quotes only. Match
the existing structure of `preview.html`: variables at the top, layout, then
components, then the diagram rules, then the toolbar, then the icon rules.
Update `README.md` when behavior changes and this file when a reason or
constraint changes.
