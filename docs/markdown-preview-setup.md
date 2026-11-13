# Restore the Markdown preview on another Mac

The preview is part of [vim-config](https://github.com/vpetro/vim-config),
not a separately installed plugin. The repository includes the HTML template,
Lua filter, vendored Mermaid and its license notices, PDF inspection helper,
and sample document. The render and export commands are in `init.lua`.

## Install requirements

- Install Neovim 0.13 nightly (verification used 0.13.0-dev). The complete
  configuration uses `vim.pack`, and Mentat requires `vim.async` from
  Neovim 0.13. The preview alone needs Neovim 0.10 APIs, but that is not
  enough for this complete configuration.
- Install pandoc 3.x on `PATH`. Verification used pandoc 3.13.
- Install Google Chrome in `/Applications` for `:MarkdownPdf`. Contents
  page numbers and PDF bookmarks were verified with Chrome 157. Other
  supported Chromium browsers may export a PDF, but their bookmark behavior
  has not been verified.
- Clone the `overhaul` branch of [Mentat](https://github.com/vpetro/mentat)
  to `~/code/petro/mentat` and follow that branch's setup instructions.
  Its default `main` branch does not contain the current implementation.
  This configuration requires Mentat before registering the Markdown
  preview commands; a missing clone stops startup.
- Allow network access for the first plugin installation and install the
  compiler/build prerequisites required by those plugins. Once installed,
  the Markdown preview itself works offline.

Clone vim-config into a stable directory, such as `~/code/petro/vim-config`,
and make `~/.config/nvim` point to that checkout. Preserve any existing
Neovim configuration before replacing it. Do not point the configuration at
a temporary worktree.

Centra No2 is not bundled. If it is unavailable on the new Mac, the preview
uses Avenir Next or the system font. Different fonts can change pagination;
the contents numbers are calculated when the PDF is generated.

## Check the installation

1. Start a new Neovim session and let its plugins finish installing. Check
   `:messages` for startup errors.
2. Open `pandoc/sample.md` and run `:MarkdownPreview` or `<leader>mp`.
   A wide window shows the contents panel; a narrow window has a fixed
   `Contents` button. Save the buffer and check that the browser reloads.
3. Run `:MarkdownPdf`. By default this writes `~/Downloads/sample.pdf`.
   Check its printed contents, page numbers, diagrams, and smaller type.
4. Open the PDF in Skim or Preview and inspect its document outline.
   Expand the title to see the sections and click an entry to check its
   destination. Generate through `:MarkdownPdf`, not a browser print dialog,
   to include bookmarks.

After a configuration update, restart existing Neovim sessions to load a
changed PDF command. Template and filter updates take effect on the next
render without restarting.

## What the repository does not back up

Your Markdown notes, browser settings, installed fonts, external executables,
plugin caches, credentials, and local review state are separate from this
repository. Keep private notes and review state in an appropriate private
backup. The public repository excludes `.local/` task artifacts and internal
work examples.

This setup was verified on the original Mac, not through a clean installation
on a second computer. The checks above are the restoration checklist.
